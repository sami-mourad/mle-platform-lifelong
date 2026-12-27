"""Aggregate-only purchase replay. Persist no source rows, per-buyer scores, or models."""

from __future__ import annotations

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import date, timedelta
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter, perf_counter_ns
from typing import Any

import numpy as np
import pandas as pd

from mle_platform.loop.benchmark import percentiles
from mle_platform.loop.evidence import Record, require

from .retrieval import DOMAIN, FEATURES, TARGETS, Catalog, Policy, Query, fit, quality, queries

SERVICE = "purchase_candidates"


def online(store: Any, domain: str, ids: list[int]) -> pd.DataFrame:
    if domain != DOMAIN:
        raise PermissionError("purchase read denied")
    values = store.online_features(
        feature_service_name=SERVICE,
        full_feature_names=False,
        entity_rows=[{"row_number": i} for i in ids],
    )
    return (
        pd.DataFrame(values).set_index("row_number", verify_integrity=True).loc[ids, list(FEATURES)]
    )


def publish(
    root: Path, train: list[Query], test: list[Query], dates: list[date]
) -> tuple[Any, pd.DataFrame, int]:
    from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
    from feast.types import Int64
    from temporal_mle import FeastPointInTimeMaterializer

    (root / "feature_store.yaml").write_text(
        "project: hm_purchase\nregistry: registry.db\nprovider: local\n"
        "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n"
        "  path: online.db\nentity_key_serialization_version: 3\n"
    )
    store = FeastPointInTimeMaterializer(str(root))
    # Only opaque row ordinals, cutoffs and aggregate numeric features enter Feast.
    frame = pd.DataFrame([v for q in train + test for v in q.vectors], columns=FEATURES)
    n = sum(len(q.items) for q in train)
    frame["row_number"] = np.arange(len(frame), dtype=np.int64)
    times = pd.to_datetime(dates, utc=True).astype("datetime64[ns, UTC]")
    frame["ts"] = times[0]
    frame.loc[n:, "ts"] = times[1]
    path = root / "features.parquet"
    frame.to_parquet(path, index=False)
    entity = Entity(name="candidate", join_keys=["row_number"], value_type=ValueType.INT64)
    source = FileSource(path=str(path), timestamp_field="ts")
    view = FeatureView(
        name="past_purchases",
        entities=[entity],
        ttl=timedelta(days=1),
        schema=[Field(name=f, dtype=Int64) for f in FEATURES],
        source=source,
        online=True,
    )
    store.apply([entity, source, view, FeatureService(name=SERVICE, features=[view])])
    request = frame[["row_number", "ts"]].rename(columns={"ts": "event_timestamp"})
    result = store.build_training_set(
        entity_dataframe=request, feature_service_name=SERVICE, full_feature_names=False
    )
    data = (
        result.to_pandas()
        .set_index("row_number", verify_integrity=True)
        .sort_index()[list(FEATURES)]
    )
    np.testing.assert_array_equal(data.index, frame.index)
    np.testing.assert_array_equal(data.values, frame[list(FEATURES)].values)
    at = times[1].to_pydatetime()
    store.materialize(start=at - timedelta(seconds=1), end=at + timedelta(seconds=1))
    return store, data, n


def concurrent_reads(root: Path, probes: list[list[int]], data: pd.DataFrame) -> Record:
    from temporal_mle import FeastPointInTimeMaterializer

    ready = Barrier(2, timeout=30)

    def reader(part: int) -> list[int]:
        local = FeastPointInTimeMaterializer(str(root))
        samples = []
        ready.wait()
        for ids in probes[part::2]:
            start = perf_counter_ns()
            result = online(local, DOMAIN, ids)
            samples.append(perf_counter_ns() - start)
            np.testing.assert_array_equal(result.values, data.loc[ids].values)
        return samples

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(reader, [0, 1])
    return dict(n=len(a) + len(b), workers=2, **percentiles(a + b))


def evaluate(
    root: Path, train: list[Query], test: list[Query], dates: list[date], catalog: Catalog
) -> Record:
    store, data, n = publish(root, train, test, dates)
    models = {}
    contracts = {}
    for target in TARGETS:
        models[target], contracts[target] = fit(train, data.iloc[:n], target, catalog)
    policy = Policy("all_week", contracts["all_week"])
    policy.check(contracts["all_week"])
    for incompatible in (
        contracts["first_purchase_day"],
        replace(contracts["all_week"], catalog="stale"),
    ):
        try:
            policy.check(incompatible)
        except ValueError:
            continue
        raise RuntimeError("incompatible model admitted")
    try:
        online(store, "gas-drift/v1", [n])
    except PermissionError:
        pass
    else:
        raise RuntimeError("unrelated domain admitted")
    predictions: dict[str, list[list[float]]] = {t: [] for t in TARGETS}
    offset = n
    latencies = []
    probes = []
    for q in test:
        ids = list(range(offset, offset + len(q.items)))
        probes.append(ids)
        start = perf_counter_ns()
        values = online(store, DOMAIN, ids)
        for key, model in models.items():
            predictions[key].append(model.predict_proba(values)[:, 1].tolist())
        latencies.append(perf_counter_ns() - start)
        np.testing.assert_array_equal(values.values, data.loc[ids].values)
        offset += len(ids)
    for key, model in models.items():
        np.testing.assert_allclose(
            np.concatenate(predictions[key]),
            model.predict_proba(data.iloc[n:])[:, 1],
            rtol=1e-10,
            atol=1e-12,
        )
    quality_by_target = {k: quality(catalog, test, predictions[k], k) for k in TARGETS}
    readers = concurrent_reads(root, probes[::4], data)
    return dict(
        concurrent_online=readers,
        review=policy.review(quality_by_target[policy.target], len(test), readers["p95_ms"]),
        historical_rows=len(data),
        fit_rows=n,
        online_rows=offset - n,
        online_queries=len(test),
        online_and_two_scores=percentiles(latencies),
        parity=True,
        controls=dict(wrong_target="refused", wrong_catalog="refused", cross_domain="denied"),
        exposure=policy.exposure,
        contracts={k: asdict(c) for k, c in contracts.items()},
        targets=quality_by_target,
    )


def run(archive: Path) -> Record:
    from temporal_reference.purchase_days import ARCHIVE_SHA256, SCHEMA, cutoff, read

    start = perf_counter()
    require(SCHEMA == DOMAIN, "incompatible purchase schema")
    a, b, c = read(archive)
    past = Catalog.build(a, 7)
    train = queries(past, a, b, 512)
    current = Catalog.build(b, 14)
    test = queries(current, b, c, 256)
    dates = [cutoff(1), cutoff(2)]
    with TemporaryDirectory() as tmp:
        report = evaluate(Path(tmp), train, test, dates, current)
    return dict(
        report,
        source_sha256=ARCHIVE_SHA256,
        cutoffs=[d.isoformat() for d in dates],
        transactions_by_week=[sum(map(len, w.values())) for w in (a, b, c)],
        train_catalog=past.version,
        train_articles=len(past.sales),
        evaluation_articles=len(current.sales),
        training_buyers=len(train),
        seconds=perf_counter() - start,
        versions={lib: version(lib) for lib in ("feast", "scikit-learn", "pandas")},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    os.environ["FEAST_USAGE"] = "False"
    if args.report.exists():
        parser.error("choose a new aggregate report path")
    result = run(args.archive)
    with args.report.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")
    print(args.report)
