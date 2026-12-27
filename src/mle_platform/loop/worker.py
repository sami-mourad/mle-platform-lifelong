"""Isolated, bounded File-mode training. Results are candidates only."""

from __future__ import annotations

import argparse
import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .evidence import (
    Record,
    binary,
    digest,
    encode,
    fit,
    instant,
    number,
    predict,
    require,
    validate,
)

CHANNEL = Path("input/data/train/job.json")
CHECKPOINT = Path("checkpoints/candidate.json")
MODEL = Path("model/candidate.json")
RECEIPT = Path("output/data/receipt.json")
MAX_BYTES = 32 * 1024 * 1024
ROW_FIELDS = {"case_id", "prediction_time", "label_time", "label", "vector"}


def _revision() -> str:
    # Match the two source files that the worker image actually contains.
    return digest(
        {
            name: sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in ("worker.py", "evidence.py")
        }
    )


def _publish(path: Path, payload: bytes, *, retry: bool) -> None:
    """Publish complete bytes once, on a local filesystem with hard links."""
    require(len(payload) <= MAX_BYTES, "payload too large")
    path.parent.mkdir(exist_ok=True, parents=True)
    with NamedTemporaryFile(dir=path.parent) as stage:
        stage.write(payload)
        stage.flush()
        os.fsync(stage.fileno())
        try:
            os.link(stage.name, path)
        except FileExistsError:
            require(retry and _read(path) == payload, "duplicate or conflicting publication")


def _read(path: Path) -> bytes:
    require(path.is_file() and not path.is_symlink(), f"missing regular file {path.name}")
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    require(0 < len(raw) <= MAX_BYTES, "empty or oversized payload")
    return raw


def _job(snapshot: Record, trial: str, attempt: int, job_id: str, ceiling: int) -> Record:
    validate(snapshot)
    require(snapshot["feature_names"] == ["signal_rate", "event_count"], "incompatible features")
    require(all(isinstance(x, str) and x.strip() for x in (trial, job_id)), "missing job identity")
    require(type(attempt) is int and attempt > 0, "invalid attempt")
    require(type(ceiling) is int and ceiling > 0, "invalid cost limit")
    for row in snapshot["train"]:
        require(ROW_FIELDS <= row.keys() <= ROW_FIELDS | {"label_revision"}, "unapproved field")
        if "label_revision" in row:
            revision = row["label_revision"]
            require(type(revision) is int and revision > 0, "invalid label revision")
    return dict(
        format="file-fit/v1",
        trial=trial,
        attempt=attempt,
        job_id=job_id,
        ceiling=ceiling,
        revision=_revision(),
        input_digest=snapshot["input_digest"],
        train_cutoff=snapshot["train_cutoff"],
        feature_names=snapshot["feature_names"],
        train=snapshot["train"],
    )


def prepare(
    root: Path,
    snapshot: Record,
    *,
    trial: str,
    attempt: int,
    job_id: str,
    ceiling: int,
    export_authorized: bool = False,
) -> str:
    """Called on the trusted host. Pass the returned digest outside the writable channel."""
    require(export_authorized is True, "training export not authorized")
    job = _job(snapshot, trial, attempt, job_id, ceiling)
    _publish(root / CHANNEL, encode(job), retry=True)
    return digest(job)


def train(job: Record) -> Record:
    """Single deterministic scientist hook. The worker receives only the fit population."""
    require(job["format"] == "file-fit/v1" and job["revision"] == _revision(), "wrong trainer")
    cutoff = instant(job["train_cutoff"])
    for row in job["train"]:
        require(
            instant(row["prediction_time"]) <= instant(row["label_time"]) <= cutoff,
            "ineligible training row",
        )
        rate, count = row["vector"]
        require(
            0 <= number(rate) <= 1 and number(count).is_integer() and count > 0,
            "invalid signal vector",
        )
    return fit(job["train"], job["feature_names"], split_feature="signal_rate")


def evaluate(candidate: Record, rows: list[Record]) -> Record:
    """Report support and Brier on supplied labels. This does not decide a release."""
    losses = []
    for row in rows:
        if row["label"] is not None:
            binary(row["label"])
            losses.append((predict(candidate, row["vector"]) - row["label"]) ** 2)
    return {
        "resolved": len(losses),
        "pending": len(rows) - len(losses),
        "brier": sum(losses) / len(losses) if losses else None,
    }


def _receipt(job: Record, model: Record) -> Record:
    # Fixed local accounting rule. The provider bill remains an independent controller input.
    credits = (len(job["train"]) + 99) // 100
    require(0 < credits <= job["ceiling"], "local work exceeds budget")
    return {
        "format": "file-result/v1",
        "job_digest": digest(job),
        "job_id": job["job_id"],
        "attempt": job["attempt"],
        "model_digest": digest(model),
        "credits": credits,
        "train_diagnostic": evaluate(model, job["train"]),
    }


def run(root: Path, manifest_digest: str) -> str:
    """The worker publishes the receipt last. An identical retry can finish a partial upload."""
    raw = _read(root / CHANNEL)
    require(sha256(raw).hexdigest() == manifest_digest, "untrusted training manifest")
    job = json.loads(raw)
    require(isinstance(job, dict) and encode(job) == raw, "noncanonical job")
    require(0 < len(job["train"]) <= job["ceiling"] * 100, "local work exceeds budget")
    candidate = train(job)
    receipt = _receipt(job, candidate)
    checkpoint = {"job_digest": manifest_digest, "candidate": candidate}
    _publish(root / CHECKPOINT, encode(checkpoint), retry=True)
    _publish(root / MODEL, encode(candidate), retry=True)
    _publish(root / RECEIPT, encode(receipt), retry=True)
    return digest(receipt)


def collect(
    root: Path,
    accepted: Path,
    snapshot: Record,
    *,
    trial: str,
    attempt: int,
    job_id: str,
    ceiling: int,
    cost: int,
    trusted_receipt_digest: str,
) -> Record:
    """Recompute this cheap fit against current controller inputs before one local admission."""
    job = _job(snapshot, trial, attempt, job_id, ceiling)
    raw = _read(root / RECEIPT)
    require(sha256(raw).hexdigest() == trusted_receipt_digest, "untrusted result receipt")
    expected_model = train(job)
    expected = _receipt(job, expected_model)
    require(raw == encode(expected), "stale job, input, attempt or incompatible receipt")
    require(type(cost) is int and cost == expected["credits"] <= ceiling, "cost mismatch")
    require(_read(root / MODEL) == encode(expected_model), "wrong model bytes")
    # Only this directory is the single-use acceptance boundary. Never mount it on a worker.
    _publish(accepted / f"{digest(trial)}.json", raw, retry=False)
    return expected_model


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("train",))
    parser.add_argument("--root", type=Path, default=Path("/opt/ml"))
    parser.add_argument("--manifest", required=True, help="Digest issued by the trusted preparer")
    args = parser.parse_args()
    try:
        print(run(args.root, args.manifest))
    except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
