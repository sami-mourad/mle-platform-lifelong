"""CPU hooks for the isolated signed-ratings File-channel worker."""

from __future__ import annotations

import argparse
import json
import os
import signal
import time
from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path

from mle_platform.loop.evidence import Record, binary, digest, encode, probability, require
from mle_platform.loop.worker import CHANNEL, CHECKPOINT, MODEL, RECEIPT, _publish, _read

VALIDATION = Path("input/data/validation/job.json")
METRICS = Path("output/data/metrics.json")
FEATURES = ["target_negative_rate", "reverse_negative"]
FORMAT = "signed-ratings-risk-table/v1"


def code() -> dict[str, Path]:
    from mle_platform.loop import evidence, worker

    return {
        "edge_worker_job.py": Path(__file__),
        "mle_platform/loop/evidence.py": Path(evidence.__file__),
        "mle_platform/loop/worker.py": Path(worker.__file__),
    }


def revision() -> str:
    return digest({k: sha256(p.read_bytes()).hexdigest() for k, p in code().items()})


def location(root: Path, relative: Path) -> Path:
    target = root / relative
    require(target.resolve() == target, "unsafe channel path")
    return target


def bucket(rate: float, reverse: float) -> int:
    probability(rate)
    require(probability(reverse) in (0, 1), "invalid reverse feature")
    return int(reverse) * 4 + sum(rate >= level for level in (0.05, 0.2, 0.5))


def train(rows: Iterable[list[float]], previous: Record | None = None) -> Record:
    """Update eight Laplace-smoothed risk bins using only eligible training rows."""
    stats = [[0, 0] for _ in range(8)] if previous is None else [list(x) for x in previous["bins"]]
    for rate, reverse, label in rows:
        binary(label)
        counts = stats[bucket(rate, reverse)]
        counts[0] += int(label)
        counts[1] += 1
    return dict(format=FORMAT, target="negative_rating", features=FEATURES, bins=stats)


def evaluate(rows: list[list[float]], model: Record) -> Record:
    require(
        model["format"] == FORMAT
        and model["target"] == "negative_rating"
        and model["features"] == FEATURES
        and len(model["bins"]) == 8,
        "incompatible model",
    )
    loss = 0.0
    resolved = 0
    for rate, reverse, label in rows:
        positive, count = model["bins"][bucket(rate, reverse)]
        if label is not None:
            binary(label)
            loss += ((positive + 1) / (count + 2) - label) ** 2
            resolved += 1
    require(resolved, "no resolved observations")
    return dict(resolved=resolved, pending=len(rows) - resolved, brier=loss / resolved)


def result(job: Record, model: Record) -> Record:
    return dict(
        manifest=digest(job),
        model=digest(model),
        binding=job["binding"],
        rows=len(job["rows"]),
        checkpoint=job["checkpoint"],
    )


def run(root: Path, kind: str, manifest: str, *, interrupt: bool = False) -> Record:
    fitting = kind == "train"
    require(kind in ("train", "evaluate"), "invalid operation")
    raw = _read(location(root, CHANNEL if fitting else VALIDATION))
    require(sha256(raw).hexdigest() == manifest, "untrusted manifest")
    job = json.loads(raw)
    rows = job["rows"]
    require(
        job["kind"] == kind
        and job["revision"] == revision()
        and 1 < len(rows) <= 30000
        and raw == encode(job),
        "wrong worker contract",
    )
    if not fitting:
        metrics = dict(
            manifest=manifest, model=digest(job["model"]), evaluation=evaluate(rows, job["model"])
        )
        _publish(location(root, METRICS), encode(metrics), retry=True)
        return dict(receipt=digest(metrics))
    half = len(rows) // 2
    path = location(root, CHECKPOINT)
    resumed = path.exists()
    if not resumed:
        checkpoint = dict(binding=job["binding"], offset=half, state=train(rows[:half]))
        _publish(path, encode(checkpoint), retry=True)
        if interrupt:
            # The controller kills this first process after observing the durable prefix.
            time.sleep(60)
            os.kill(os.getpid(), signal.SIGKILL)  # controller unavailable
    prefix = _read(path)
    require(sha256(prefix).hexdigest() == job["checkpoint"], "wrong checkpoint")
    saved = json.loads(prefix)
    require(saved["offset"] == half and saved["binding"] == job["binding"], "stale prefix")
    candidate = train(rows[half:], saved["state"])
    receipt = result(job, candidate)
    _publish(location(root, MODEL), encode(candidate), retry=True)
    _publish(location(root, RECEIPT), encode(receipt), retry=True)
    return dict(receipt=digest(receipt), resumed_from=half if resumed else 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("train", "evaluate"))
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--interrupt", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(run(Path("/opt/ml"), args.kind, args.manifest, interrupt=args.interrupt)))
    except (TypeError, KeyError, ValueError, OSError) as error:
        parser.error(str(error))
