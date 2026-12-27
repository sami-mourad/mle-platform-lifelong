"""A bounded OTTO retrieval diagnostic. All stores live in a temporary directory."""

from __future__ import annotations

import argparse
import json
import os
import random
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter, perf_counter_ns
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from temporal_reference.domains import ACTIONS
from temporal_reference.otto import (
    HORIZONS,
    PREFIX,
    PROTOCOL,
    TEST_START,
    TRAIN_CATALOG_END,
    Prefix,
    Truth,
    audit,
    question,
    sessions,
)

from mle_platform.loop.benchmark import percentiles
from mle_platform.loop.evidence import Record, digest, require

K = 20
HOUR = 3600000
SERVICE = "otto_first_minute"
FEATURES = (
    "volume",
    "cart_count",
    "order_count",
    "seen",
    "in_cart",
    "is_last",
    "links",
    "prefix_size",
)
COLUMNS = (*FEATURES, "cutoff_ms")
NEGATIVES = 10
SEED = 42


@dataclass(frozen=True)
class Versions:
    vocabulary: str
    sparse_embeddings: str
    index: str
    backbone: str

    def check(self, observed: Versions) -> None:
        require(self == observed, "incompatible ranking bundle")


@dataclass(frozen=True)
class Query:
    prefix: Prefix
    cold: bool
    candidates: list[int]
    x: list[list[int]]
    y: Truth


@dataclass
class Index:
    popularity: Counter[int]
    carts: Counter[int]
    orders: Counter[int]
    neighbors: dict[int, list[tuple[int, int]]]
    top: list[int]
    versions: Versions
    last_event: int

    @classmethod
    def build(cls, path: Path) -> Index:
        popular: Counter[int] = Counter()
        carts: Counter[int] = Counter()
        orders: Counter[int] = Counter()
        transitions: dict[int, Counter[int]] = defaultdict(Counter)
        latest = 0
        for s in sessions(path, "train"):
            previous = None
            for event in s.events:
                if event.ms >= TRAIN_CATALOG_END:
                    break
                latest = max(latest, event.ms)
                popular[event.aid] += 1
                if event.action == "carts":
                    carts[event.aid] += 1
                if event.action == "orders":
                    orders[event.aid] += 1
                if (
                    previous is not None
                    and previous.aid != event.aid
                    and 0 < event.ms - previous.ms <= HOUR
                ):
                    transitions[previous.aid][event.aid] += 1
                previous = event
        require(len(popular) >= K, "empty OTTO catalog")
        top = sorted(popular, key=lambda item: (-popular[item], item))[:K]
        neighbors = {
            i: sorted(counts.items(), key=lambda p: (-p[1], p[0]))[:10]
            for i, counts in transitions.items()
        }
        embedding = digest(neighbors)
        index = digest(
            [PROTOCOL, TRAIN_CATALOG_END, K, COLUMNS, embedding, top, popular, carts, orders]
        )
        return cls(
            popular,
            carts,
            orders,
            neighbors,
            top,
            Versions(digest(sorted(popular)), embedding, index, "unfitted"),
            latest,
        )

    def measure(self, backbone: str) -> Versions:
        embedding = digest(self.neighbors)
        index = digest(
            [
                PROTOCOL,
                TRAIN_CATALOG_END,
                K,
                COLUMNS,
                embedding,
                self.top,
                self.popularity,
                self.carts,
                self.orders,
            ]
        )
        return Versions(digest(sorted(self.popularity)), embedding, index, backbone)

    def retrieve(self, prefix: Prefix) -> tuple[list[int], list[list[int]]]:
        require(self.last_event < TRAIN_CATALOG_END <= prefix.cutoff - PREFIX, "future catalog")
        counts = Counter(e.aid for e in prefix.events)
        carted = {e.aid for e in prefix.events if e.action == "carts"}
        last = {e.aid for e in prefix.events if e.ms == prefix.events[-1].ms}
        recent = list(
            dict.fromkeys(e.aid for e in reversed(prefix.events) if e.aid in self.popularity)
        )[:6]
        votes: Counter[int] = Counter()
        for item in recent:
            votes.update(dict(self.neighbors.get(item, [])))
        nearby = sorted(votes, key=lambda x: (-votes[x], x))[:10]
        candidates = list(dict.fromkeys([*recent, *nearby, *self.top]))
        vectors = [
            [
                self.popularity[i],
                self.carts[i],
                self.orders[i],
                counts[i],
                int(i in carted),
                int(i in last),
                votes[i],
                len(prefix.events),
                prefix.cutoff,
            ]
            for i in candidates
        ]
        return candidates, vectors


def select(items: list[int], future: Truth, prefix: Prefix, split: str) -> list[int]:
    require(
        split == "train"
        and prefix.cutoff - PREFIX >= TRAIN_CATALOG_END
        and prefix.cutoff + max(HORIZONS.values()) <= TEST_START,
        "training-only negative sampling",
    )
    targets = set.union(*future.values())
    negatives = [i for i, item in enumerate(items) if item not in targets]
    rng = random.Random(digest([SEED, prefix.key, prefix.cutoff]))
    chosen = set(rng.sample(negatives, min(len(negatives), NEGATIVES)))
    return [i for i, item in enumerate(items) if i in chosen or item in targets]


def queries(path: Path, index: Index, split: str) -> list[Query]:
    rows = []
    for s in sessions(path, split):
        pair = question(s, split)
        if pair is None:
            continue
        prefix, truth = pair
        items, vectors = index.retrieve(prefix)
        if split == "train":
            selection = select(items, truth, prefix, split)
            items, vectors = ([items[i] for i in selection], [vectors[i] for i in selection])
        rows.append(
            Query(
                prefix,
                not any(e.aid in index.popularity for e in prefix.events),
                items,
                vectors,
                truth,
            )
        )
    return rows


def publish(root: Path, train: list[Query], test: list[Query]) -> pd.DataFrame:
    from feast import Entity, FeatureService, FeatureView, Field, FileSource, ValueType
    from feast.types import Int64
    from temporal_mle import FeastPointInTimeMaterializer

    (root / "feature_store.yaml").write_text(
        "project: otto_prefix\nregistry: registry.db\nprovider: local\n"
        "offline_store:\n  type: file\nonline_store:\n  type: sqlite\n"
        "  path: online.db\nentity_key_serialization_version: 3\n"
    )
    store = FeastPointInTimeMaterializer(str(root))
    frame = pd.DataFrame([row for q in train + test for row in q.x], columns=COLUMNS)
    frame["row_number"] = np.arange(len(frame), dtype=np.int64)
    frame["ts"] = pd.to_datetime(frame.cutoff_ms, unit="ms", utc=True).astype("datetime64[ns, UTC]")
    data = root / "features.parquet"
    frame.to_parquet(data, index=False)
    entity = Entity(name="otto_candidate", join_keys=["row_number"], value_type=ValueType.INT64)
    source = FileSource(path=str(data), timestamp_field="ts")
    view = FeatureView(
        name="session_prefix",
        entities=[entity],
        ttl=timedelta(days=1),
        schema=[Field(name=name, dtype=Int64) for name in COLUMNS],
        source=source,
        online=True,
    )
    store.apply([entity, source, view, FeatureService(name=SERVICE, features=[view])])
    request = frame[["row_number", "ts"]].rename(columns={"ts": "event_timestamp"})
    result = store.build_training_set(
        entity_dataframe=request, feature_service_name=SERVICE, full_feature_names=False
    )
    selected = (
        result.to_pandas()
        .set_index("row_number", verify_integrity=True)
        .sort_index()[list(COLUMNS)]
    )
    np.testing.assert_array_equal(selected.index, frame.index)
    np.testing.assert_array_equal(selected.values, frame[list(COLUMNS)].values)
    store.materialize(
        start=pd.Timestamp(TEST_START, unit="ms", tz="UTC").to_pydatetime(),
        end=frame.ts.max().to_pydatetime() + timedelta(seconds=1),
    )
    return selected


def fit(train: list[Query], features: pd.DataFrame) -> tuple[dict[str, Any], str]:
    learners = {}
    for action in ACTIONS:
        labels = [int(item in q.y[action]) for q in train for item in q.candidates]
        model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, C=0.5))
        model.fit(features, labels)
        learners[action] = model
    return learners, backbone(learners)


def backbone(models: dict[str, Any]) -> str:
    weights = {}
    for action, model in models.items():
        weights[action] = [
            model[0].mean_.tolist(),
            model[0].scale_.tolist(),
            model[1].coef_.tolist(),
            model[1].intercept_.tolist(),
        ]
    return digest([PROTOCOL, HORIZONS, SEED, NEGATIVES, FEATURES, version("scikit-learn"), weights])


def summarize(index: Index, test: list[Query], ranks: list[list[int]], action: str) -> Record:
    result: Record = {}
    for group in ("all", "cold_prefix", "warm_prefix"):
        n = available = retrieved = hits = baseline = targets = observed = 0
        session_recall = 0.0
        for q, order in zip(test, ranks, strict=True):
            if group != "all" and q.cold != (group == "cold_prefix"):
                continue
            require(
                len(order) == K == len(set(order))
                and set(order) <= set(q.candidates)
                and all(i in index.popularity for i in q.candidates),
                "invalid ranking",
            )
            truth = q.y[action]
            n += 1
            if not truth:
                continue
            observed += 1
            targets += len(truth)
            available += sum(i in index.popularity for i in truth)
            retrieved += len(truth.intersection(q.candidates))
            correct = len(truth.intersection(order))
            hits += correct
            session_recall += correct / len(truth)
            baseline += len(truth.intersection(index.top))
        result[group] = dict(
            sessions=n,
            positive_sessions=observed,
            targets=targets,
            catalog_coverage=available / targets if targets else None,
            candidate_recall=retrieved / targets if targets else None,
            out_of_catalog=targets - available,
            in_catalog_missed=available - retrieved,
            candidate_hits=retrieved,
            hits=hits,
            baseline_hits=baseline,
            recall_at_20=hits / targets if targets else None,
            session_recall_at_20=session_recall / observed if observed else None,
            popularity_recall_at_20=baseline / targets if targets else None,
        )
    return result


def ordered(q: Query, scores: Any) -> list[int]:
    require(bool(np.isfinite(scores).all()), "nonfinite scores")
    return [
        item
        for item, _ in sorted(zip(q.candidates, scores, strict=True), key=lambda p: (-p[1], p[0]))[
            :K
        ]
    ]


def compare(
    root: Path,
    test: list[Query],
    offset: int,
    data: pd.DataFrame,
    index: Index,
    models: dict[str, Any],
) -> Record:
    from temporal_mle import FeastPointInTimeMaterializer

    ranges = []
    start = offset
    for q in test:
        ranges.append(list(range(start, start + len(q.candidates))))
        start += len(q.candidates)
    require(start == len(data), "wrong candidate count")
    offline = {
        a: model.predict_proba(data.iloc[offset:][list(FEATURES)])[:, 1]
        for a, model in models.items()
    }
    barrier = Barrier(2, timeout=45)

    def read(part: int) -> list[int]:
        client = FeastPointInTimeMaterializer(str(root))
        latencies = []
        barrier.wait()
        for i in range(part, len(test), 2):
            q, ids = test[i], ranges[i]
            t0 = perf_counter_ns()
            candidates, replayed = index.retrieve(q.prefix)
            values = client.online_features(
                feature_service_name=SERVICE,
                full_feature_names=False,
                entity_rows=[{"row_number": j} for j in ids],
            )
            online = (
                pd.DataFrame(values)
                .set_index("row_number", verify_integrity=True)
                .loc[ids, list(COLUMNS)]
            )
            x = online[list(FEATURES)]
            scores = {a: model.predict_proba(x)[:, 1] for a, model in models.items()}
            actual = {a: ordered(q, v) for a, v in scores.items()}
            latencies.append(perf_counter_ns() - t0)
            require(candidates == q.candidates, "candidate order drift")
            np.testing.assert_array_equal(online.values, replayed)
            for action in ACTIONS:
                expected = offline[action][ids[0] - offset : ids[-1] + 1 - offset]
                np.testing.assert_allclose(scores[action], expected, rtol=1e-10, atol=1e-12)
                require(actual[action] == ordered(q, expected), "rank drift")
        return latencies

    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(read, (0, 1))
    outcomes: Record = {}
    for action in ACTIONS:
        ranks = [
            ordered(q, offline[action][ids[0] - offset : ids[-1] + 1 - offset])
            for q, ids in zip(test, ranges, strict=True)
        ]
        outcomes[action] = summarize(index, test, ranks, action)
        outcomes[action]["ranking_digest"] = digest(ranks)
    return dict(
        per_action=outcomes,
        parity=True,
        latency_scope="rebuild candidates, online Feast features and three ranked lists",
        online_queries=len(test),
        workers=2,
        latency_ms=percentiles(left + right),
        online_rows=len(data) - offset,
        historical_rows=len(data),
    )


def run(directory: Path) -> Record:
    start = perf_counter()
    evidence = audit(directory)
    index = Index.build(directory)
    train = queries(directory, index, "train")
    test = queries(directory, index, "test")
    require(len(test) == evidence["splits"]["test"]["sessions"], "incomplete test cohort")
    n = sum(len(q.candidates) for q in train)
    with TemporaryDirectory() as temp:
        root = Path(temp)
        features = publish(root, train, test)
        models, weights = fit(train, features.iloc[:n][list(FEATURES)])
        bundle = replace(index.versions, backbone=weights)
        for key in ("index", "backbone", "vocabulary", "sparse_embeddings"):
            try:
                bundle.check(replace(bundle, **{key: "stale"}))
            except ValueError:
                continue
            raise RuntimeError("stale bundle accepted")
        bundle.check(index.measure(backbone(models)))
        evaluation = compare(root, test, n, features, index, models)
    return dict(
        source=evidence,
        scope="OTTO v1, first complete source-order sessions only",
        decision="shadow only",
        cold_gate="hold"
        if any(evaluation["per_action"][a]["cold_prefix"]["hits"] == 0 for a in ACTIONS)
        else "review",
        exposure=0,
        origins_ms=[TRAIN_CATALOG_END, TEST_START],
        prefix_ms=PREFIX,
        horizon_ms=HORIZONS,
        versions=asdict(bundle),
        stale_bundle="refused",
        training_rows=n,
        training_negatives_per_prefix=NEGATIVES,
        training_sample=digest([q.candidates for q in train]),
        catalog_size=len(index.popularity),
        catalog_last_ms=index.last_event,
        catalog_age_ms=[
            min(q.prefix.cutoff for q in test) - index.last_event,
            max(q.prefix.cutoff for q in test) - index.last_event,
        ],
        evaluation=evaluation,
        elapsed_seconds=perf_counter() - start,
        sdk={p: version(p) for p in ("feast", "scikit-learn", "pandas")},
    )


if __name__ == "__main__":
    os.environ["FEAST_USAGE"] = "False"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.report.exists():
        parser.error("choose a fresh output path")
    result = run(args.directory)
    with args.report.open("x") as f:
        json.dump(result, f, indent=2, allow_nan=False)
        f.write("\n")
