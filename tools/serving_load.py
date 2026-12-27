"""Benchmark the actual SynthAML scoring path on an isolated local Redis and BentoML API."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import random
import secrets
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from live_worker import DOCKER, docker

from mle_platform.contracts.synthaml import ModelReleaseManifest, SynthAMLFeatureSnapshotContract
from mle_platform.loop.evidence import Record, digest, encode, number, require
from mle_platform.projects.synthaml.feature_contract import SynthAMLFeatureContract
from mle_platform.registry.mlflow import MLflowRegistryAdapter
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.serving.prediction_log import JsonlPredictionLog

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "redis@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
AS_OF = datetime(2025, 2, 1, tzinfo=UTC)
KEYS = 240
NEGATIVE = ("absent", "partial", "stale", "future", "schema")


@contextmanager
def storage() -> Iterator[tuple[Any, int, str]]:
    redis = import_module("redis")
    key, secret = secrets.token_hex(24), secrets.token_hex(24)
    # Read secrets from stdin into private tmpfs. No host paths, reused database or public ports.
    config = (
        'save ""\nuser default off\n'
        f"user seed on >{key} ~alert:* +set +ping +info\n"
        f"user reader on >{secret} ~alert:* +get\n"
    )
    container = docker(
        "run",
        "--rm",
        "--pull=never",
        "-d",
        "--read-only",
        "--user=redis",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--tmpfs",
        "/data:rw,mode=1777,size=16m",
        "--memory=128m",
        "--pids-limit=32",
        "-p",
        "127.0.0.1::6379",
        IMAGE,
        "sh",
        "-ec",
        "until test -f /data/config; do sleep .1; done; exec redis-server /data/config",
    )
    try:
        subprocess.run(
            [
                *DOCKER,
                "exec",
                "-i",
                container,
                "sh",
                "-ec",
                "umask 077; cat >pending; mv pending config",
            ],
            input=config,
            text=True,
            timeout=10,
            check=True,
        )
        host, port = docker("port", container, "6379/tcp").rsplit(":", 1)
        require(host == "127.0.0.1", "expected a single loopback mapping")
        with redis.Redis(
            host=host, port=int(port), username="seed", password=key, socket_timeout=3
        ) as client:
            for _ in range(50):
                try:
                    if client.ping():
                        break
                except redis.ConnectionError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("private Redis unavailable")
            with redis.Redis(
                host=host, port=int(port), username="reader", password=secret, socket_timeout=3
            ) as reader:
                try:
                    reader.set("alert:0", "unauthorized")
                except redis.exceptions.NoPermissionError:
                    pass
                else:
                    raise ValueError("reader has write access")
            yield client, int(port), secret
    finally:
        docker("stop", "-t", "3", container)


def provision(root: Path) -> tuple[ModelReleaseManifest, list[Record], Record]:
    # This command runs in a fresh process with its own local registry and model store.
    import pandas as pd

    demo = import_module("synthaml_platform_overlay_demo")
    contract = SynthAMLFeatureContract.read_json(
        ROOT / "contracts/synthaml/feature_contract_v4_0_0.json"
    )
    registry = MLflowRegistryAdapter(
        tracking_uri=os.environ["MLFLOW_TRACKING_URI"],
        artifact_root=root / "artifacts",
        experiment_name="load",
        registered_model_name="synthetic-load",
    )
    trained = registry.train_register_release(
        training_table=demo.synthetic_training_table(),
        feature_columns=contract.feature_columns,
        target_column="target",
        feature_schema_version=contract.feature_schema_version,
        feature_service_name=contract.feature_service_name,
        output_directory=str(root / "training"),
        decision_threshold=0.5,
        label_maturity_cutoff=AS_OF,
    )
    manifest = ModelReleaseManifest.model_validate(trained.release_manifest.model_dump())
    AtomicReleaseManifestRepository(root / "private").publish(manifest)
    rng = random.Random(42)
    rows = []
    for _ in range(KEYS):
        count = float(rng.randint(1, 7))
        rows.append(
            dict(
                transaction_count=count,
                absolute_transaction_amount_flow=count * rng.uniform(0, 8),
                interarrival_time_mean_seconds=rng.uniform(60, 180),
            )
        )
    model = import_module("mlflow.sklearn").load_model(manifest.mlflow_model_uri)
    scores = model.predict_proba(pd.DataFrame(rows, columns=contract.feature_columns))[
        :, 1
    ].tolist()
    require(min(scores) < 0.5 <= max(scores), "only one decision in workload")
    reference = dict(release=manifest.release_id, probabilities=scores)
    (root / "reference.json").write_bytes(encode(reference))
    return manifest, rows, reference


def seed(client: Any, manifest: ModelReleaseManifest, rows: list[Record]) -> None:
    with client.pipeline(transaction=False) as batch:
        for entity in range(-len(NEGATIVE), KEYS):
            case = NEGATIVE[-entity - 1] if entity < 0 else "ok"
            if case == "absent":
                continue
            features = rows[entity].copy()
            if case == "partial":
                features.pop("transaction_count")
            stamp = AS_OF + timedelta(seconds={"stale": -301, "future": 1}.get(case, -10))
            snapshot = SynthAMLFeatureSnapshotContract(
                sample_id=str(entity),
                entity_id=entity,
                evaluation_timestamp=AS_OF,
                feature_schema_version="old"
                if case == "schema"
                else manifest.feature_schema_version,
                feature_service_name=manifest.feature_service_name,
                features=features,
                created_timestamp=stamp,
                event_anchor_timestamp=stamp,
            )
            batch.set(f"alert:{entity}", snapshot.model_dump_json(), nx=True)
        require(all(batch.execute()), "duplicate fixture keys")


@contextmanager
def endpoint(root: Path, port: int, secret: str) -> Iterator[int]:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        api_port = int(sock.getsockname()[1])
    env = dict(
        os.environ,
        LOAD_ROOT=str(root),
        LOAD_AS_OF=AS_OF.isoformat(),
        LOAD_REDIS_PORT=str(port),
        LOAD_REDIS_PASSWORD=secret,
    )
    command = [
        sys.executable,
        "-m",
        "bentoml",
        "serve",
        "serving_load_api:service",
        "--working-dir",
        str(ROOT / "tools"),
        "--host",
        "127.0.0.1",
        "--port",
        str(api_port),
        "--quiet",
    ]
    with subprocess.Popen(command, env=env, start_new_session=True) as process:
        try:
            for _ in range(240):
                require(process.poll() is None, "BentoML startup failed")
                http = HTTPConnection("127.0.0.1", api_port, timeout=1)
                try:
                    http.request("GET", "/readyz")
                    if http.getresponse().status == 200:
                        break
                except OSError:
                    pass
                finally:
                    http.close()
                time.sleep(0.5)
            else:
                raise TimeoutError("BentoML did not become ready")
            yield api_port
        finally:
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                import signal

                os.killpg(process.pid, signal.SIGKILL)
                process.wait(5)


def warmup(port: int, reference: Record) -> set[str]:
    requests: set[str] = set()
    client = HTTPConnection("127.0.0.1", port, timeout=90)
    try:
        for i in (0, *range(-len(NEGATIVE), 0), *range(1, 24)):
            client.request(
                "POST", "/predict", encode({"entity_id": i}), {"Content-Type": "application/json"}
            )
            response = client.getresponse()
            require(response.status == 200, f"warmup failed HTTP {response.status}")
            result = json.loads(response.read())
            require(
                result["entity"] == i
                and result["release"] == reference["release"]
                and result["redis_ns"] > 0,
                "wrong route",
            )
            if i < 0:
                require(
                    result["status"] == "manual_review"
                    and result["p"] is result["decision"] is None,
                    NEGATIVE[-i - 1],
                )
            else:
                require(
                    result["status"] == "scored"
                    and abs(result["p"] - reference["probabilities"][i]) < 1e-12,
                    "score mismatch",
                )
            requests.add(result["id"])
    finally:
        client.close()
    require(len(requests) == 24 + len(NEGATIVE), "duplicate warmup receipt")
    return requests


def quantiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(number(v) for v in values)
    require(ordered and ordered[0] > 0, "empty or nonpositive sample")
    return {f"p{p}": round(ordered[math.ceil(p * len(ordered) / 100) - 1], 6) for p in (50, 95, 99)}


def summarize(run: Record, count: int) -> Record:
    users, ns, events = run["users"], run["ns"], run["rows"]
    require(type(users) is int and users > 0 and type(ns) is int and ns > 0, "bad window")
    require(
        len(events) == count and {r["i"] for r in events} == set(range(count)), "incomplete samples"
    )
    require({r["user"] for r in events} == set(range(users)), "missing user")
    require(all(r["error"] is False and r["status"] == 200 for r in events), "failed prediction")
    edges = []
    last: dict[int, int] = {}
    for r in sorted(events, key=lambda e: e["i"]):
        start = r["start_ns"]
        stop = start + round(number(r["http_ms"]) * 1e6)
        require(
            type(r["user"]) is int
            and type(r["i"]) is int
            and type(start) is int
            and type(r["redis_ns"]) is int
            and r["user"] == r["i"] % users
            and last.get(r["user"], 0) <= start < stop <= ns
            and 0 < number(r["redis_ns"]) <= stop - start,
            "invalid interval",
        )
        last[r["user"]] = stop
        edges.extend([(start, 1), (stop, -1)])
    active = peak = 0
    for _, change in sorted(edges):
        active += change
        peak = max(peak, active)
    require(peak == users, "target concurrency not observed")
    return dict(
        users=users,
        observed_overlap=peak,
        requests=count,
        errors=0,
        elapsed_ns=ns,
        requests_per_second=round(count * 1e9 / ns, 3),
        http_ms=quantiles([r["http_ms"] for r in events]),
        redis_get_ms=quantiles([r["redis_ns"] / 1e6 for r in events]),
    )


def audit(
    root: Path, report: Record, warm: set[str], rows: list[Record], reference: Record
) -> None:
    log = JsonlPredictionLog(root / "trace.jsonl")
    stored = log.read_all()
    referrals = [json.loads(x) for x in (root / "trace.referrals.jsonl").read_text().splitlines()]
    require(
        len(referrals) == len(NEGATIVE)
        and {x["entity_id"] for x in referrals} == set(range(-len(NEGATIVE), 0)),
        "missing referral",
    )
    ids = {r.sample_id for r in stored} | {r["request_id"] for r in referrals}
    returned = [r["id"] for run in report["rounds"] for r in run["rows"]]
    require(
        len(ids) == len(stored) + len(referrals) == len(warm) + len(returned)
        and ids == warm.union(returned),
        "lost or duplicated receipt",
    )
    receipt_entity = {r["id"]: r["i"] % KEYS for run in report["rounds"] for r in run["rows"]}
    for trace in stored:
        i = int(trace.entity_id)
        require(
            0 <= i < KEYS
            and (trace.sample_id in warm or receipt_entity[trace.sample_id] == i)
            and trace.evaluation_timestamp == AS_OF
            and trace.release_id == reference["release"]
            and trace.feature_values == rows[i]
            and abs(trace.fraud_probability - reference["probabilities"][i]) < 1e-12,
            "trace mismatch",
        )


def run(root: Path, client: Path, count: int, output: Path) -> None:
    manifest, rows, reference = provision(root)
    with storage() as (redis, port, secret):
        seed(redis, manifest, rows)
        server = redis.info("server")["redis_version"]
        with endpoint(root, port, secret) as api:
            warm = warmup(api, reference)
            before = redis.info("commandstats")["cmdstat_get"]["calls"]
            subprocess.run(
                [
                    str(client),
                    "-IB",
                    str(ROOT / "tools/serving_load_client.py"),
                    str(api),
                    str(count),
                ],
                check=True,
                timeout=900,
            )
            gets = redis.info("commandstats")["cmdstat_get"]["calls"] - before
    report = json.loads((root / "events.json").read_bytes())
    rounds = report["rounds"]
    require([r["users"] for r in rounds] == [1, 8, 24, 24, 8, 1], "wrong load levels")
    require(gets == len(rounds) * count, "wrong Redis GET count")
    summaries = [summarize(r, count) for r in rounds]
    audit(root, report, warm, rows, reference)
    data = encode(report)

    summary = dict(
        study="synthaml-serving/v1",
        scope="Loopback synthetic alerts. One warm BentoML worker, 8 threads, Redis reader, fsync per score. Fixed-count closed-loop Locust HTTP sessions on the same host.",
        captured_utc=datetime.now(UTC).isoformat(),
        redis_image=IMAGE,
        system=dict(
            os=platform.system(),
            architecture=platform.machine(),
            available_cpu_count=len(os.sched_getaffinity(0)),
        ),
        versions=dict(
            python=sys.version.split()[0],
            server=server,
            locust=report["locust"],
            gevent=report["gevent"],
            sdk={k: version(k) for k in ("redis", "bentoml", "mlflow", "scikit-learn", "pandas")},
        ),
        fixture=dict(
            as_of=AS_OF.isoformat(),
            entities=KEYS,
            features=list(manifest.training_dataset_manifest.feature_columns),
            training_rows=int(manifest.metrics["training_rows"]),
            inputs=digest(rows),
            reference=digest(reference["probabilities"]),
        ),
        rejected_write=True,
        manual_review=list(NEGATIVE),
        warmup_scored=24,
        measured_gets=gets,
        receipts_matched=gets + len(warm),
        oracle_tolerance=1e-12,
        quantile="nearest rank, successful HTTP calls in each round",
        rounds=summaries,
        raw_sha256=hashlib.sha256(data).hexdigest(),
    )
    (output / "samples.json").write_bytes(data)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(json.dumps(summaries, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--client", required=True, type=Path, help="Locust venv Python")
    parser.add_argument("--per-round", type=int, default=1200)
    parser.add_argument("--temporal", type=Path, default=ROOT.parent / "temporal-mle-data-contract")
    args = parser.parse_args()
    require(
        120 <= args.per_round <= 12000 and args.per_round % 24 == 0,
        "expected a multiple of 24 in [120,12000]",
    )
    output = args.output.absolute()
    client = args.client.absolute()
    temporal = args.temporal.resolve() / "src"
    require(
        client.is_file() and (temporal / "temporal_mle").is_dir(),
        "missing client or Temporal checkout",
    )
    output.mkdir(mode=0o700)
    with TemporaryDirectory(prefix="lifelong-load-") as scratch:
        root = Path(scratch)
        os.chdir(root)
        paths = [str(ROOT / "src"), str(temporal), str(ROOT / "examples")]
        sys.path[:0] = paths
        for k in tuple(os.environ):
            if k.startswith(("MLFLOW_", "BENTOML_", "BENTO_", "DATABRICKS_")):
                del os.environ[k]
        os.environ.update(
            HOME=scratch,
            PYTHONPATH=os.pathsep.join(paths),
            BENTOML_HOME=str(root / "bento"),
            MLFLOW_TRACKING_URI=f"sqlite:///{root / 'mlflow.db'}",
            MLFLOW_DISABLE_TELEMETRY="true",
            BENTOML_DO_NOT_TRACK="true",
            NO_PROXY="*",
            OMP_NUM_THREADS="1",
            OPENBLAS_NUM_THREADS="1",
            MKL_NUM_THREADS="1",
        )
        run(root, client, args.per_round, output)
