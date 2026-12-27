"""Mounted local File channels with the exact module set copied by Dockerfile.worker."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from mle_platform.loop import worker
from mle_platform.loop.evidence import digest, encode, fit

JOB = {"trial": "trial-a", "attempt": 1, "job_id": "attended-41", "ceiling": 1}


@pytest.fixture
def source():
    rows = [
        dict(
            case_id=f"train-{i}",
            vector=[float(i), 1.0],
            prediction_time="2025-01-01T00:00:00Z",
            label_time="2025-01-02T00:00:00Z",
            label=i,
            label_revision=1,
        )
        for i in range(2)
    ]
    data = dict(
        feature_names=["signal_rate", "event_count"],
        train_cutoff="2025-01-03T00:00:00Z",
        evaluation_cutoff="2025-01-05T00:00:00Z",
        train=rows,
        evaluation=[
            dict(
                rows[0],
                case_id="holdout",
                prediction_time="2025-01-04T00:00:00Z",
                label_time=None,
                label=None,
                label_revision=0,
            )
        ],
    )
    return {**data, "input_digest": digest(data), "outcomes": [{"case_id": "holdout"}]}


def prepare(root, data):
    return worker.prepare(root, data, **JOB, export_authorized=True)


def test_file_channels_minimal_worker_cli(tmp_path, source):
    root = tmp_path / "ml"
    manifest = prepare(root, source)
    raw = (root / worker.CHANNEL).read_bytes()
    assert b"holdout" not in raw and b"evaluation" not in raw and b"outcomes" not in raw
    assert json.loads(raw)["train"] == source["train"]
    app = tmp_path / "app"
    package = app / "mle_platform/loop"
    package.mkdir(parents=True)
    for module in ("worker.py", "evidence.py"):
        shutil.copy(Path(worker.__file__).with_name(module), package)
    completed = subprocess.run(
        [
            sys.executable,
            "-B",
            "-S",
            "-m",
            "mle_platform.loop.worker",
            "train",
            "--root",
            str(root),
            "--manifest",
            manifest,
        ],
        cwd=app,
        env={},
        check=True,
        capture_output=True,
        text=True,
    )
    receipt = completed.stdout.strip()
    model = worker.collect(
        root, tmp_path / "accepted", source, **JOB, cost=1, trusted_receipt_digest=receipt
    )
    assert model == fit(source["train"], source["feature_names"], split_feature="signal_rate")
    assert worker.evaluate(model, source["evaluation"]) == {
        "pending": 1,
        "resolved": 0,
        "brier": None,
    }
    assert (root / worker.MODEL).read_bytes() == encode(model)
    with pytest.raises(ValueError, match="duplicate"):
        worker.collect(
            root, tmp_path / "accepted", source, **JOB, cost=1, trusted_receipt_digest=receipt
        )


def test_missing_channel_export_and_field_checks(tmp_path, source):
    with pytest.raises(ValueError, match="missing regular file"):
        worker.run(tmp_path, "unused")
    with pytest.raises(ValueError, match="not authorized"):
        worker.prepare(tmp_path, source, **JOB)
    source["train"][0]["secret"] = "excluded"
    source["input_digest"] = digest(
        {k: v for k, v in source.items() if k not in {"input_digest", "outcomes"}}
    )
    with pytest.raises(ValueError, match="unapproved field"):
        prepare(tmp_path, source)
    assert not (tmp_path / worker.CHANNEL).exists()


def test_mismatched_input_and_stale_result(tmp_path, source):
    manifest = prepare(tmp_path, source)
    with pytest.raises(ValueError, match="untrusted training manifest"):
        worker.run(tmp_path, "untrusted")
    result = worker.run(tmp_path, manifest)
    accepted = tmp_path / "accepted"
    for changes in (
        {"attempt": 2},
        {"job_id": "new"},
        {"trial": "retry"},
        {"ceiling": 2},
        {"cost": 2},
        {"cost": True},
        {"trusted_receipt_digest": "new"},
    ):
        args = {**JOB, "cost": 1, "trusted_receipt_digest": result, **changes}
        with pytest.raises(ValueError):
            worker.collect(tmp_path, accepted, source, **args)
    source["evaluation"][0]["case_id"] = "different-snapshot"
    source["input_digest"] = digest(
        {k: v for k, v in source.items() if k not in {"input_digest", "outcomes"}}
    )
    with pytest.raises(ValueError, match="stale"):
        worker.collect(tmp_path, accepted, source, **JOB, cost=1, trusted_receipt_digest=result)
    assert not accepted.exists()


def test_interrupted_output_and_invalid_checkpoint(tmp_path, source, monkeypatch):
    manifest = prepare(tmp_path, source)
    original = worker._publish

    def fault(path, payload, *, retry):
        if path == tmp_path / worker.RECEIPT:
            raise OSError("failed upload")
        original(path, payload, retry=retry)

    with monkeypatch.context() as patch:
        patch.setattr(worker, "_publish", fault)
        with pytest.raises(OSError, match="failed upload"):
            worker.run(tmp_path, manifest)
    assert (tmp_path / worker.CHECKPOINT).exists()
    assert (tmp_path / worker.MODEL).exists()
    with pytest.raises(ValueError, match="missing regular file"):
        worker.collect(
            tmp_path, tmp_path / "accepted", source, **JOB, cost=1, trusted_receipt_digest="none"
        )
    result = worker.run(tmp_path, manifest)
    assert worker.run(tmp_path, manifest) == result
    (tmp_path / worker.CHECKPOINT).write_bytes(b"{}")
    with pytest.raises(ValueError, match="conflicting"):
        worker.run(tmp_path, manifest)
    (tmp_path / worker.MODEL).write_bytes(b"{}")
    with pytest.raises(ValueError, match="wrong model bytes"):
        worker.collect(
            tmp_path, tmp_path / "accepted", source, **JOB, cost=1, trusted_receipt_digest=result
        )


def test_two_collectors(tmp_path, source):
    result = worker.run(tmp_path, prepare(tmp_path, source))

    def claim():
        try:
            worker.collect(
                tmp_path,
                tmp_path / "accepted",
                source,
                **JOB,
                cost=1,
                trusted_receipt_digest=result,
            )
        except ValueError as exc:
            assert "duplicate" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(claim) for _ in range(2)]
    assert sum(task.result() for task in pending) == 1


def test_over_budget_before_output(tmp_path, source):
    source["train"] = [dict(source["train"][i % 2], case_id=f"case-{i}") for i in range(101)]
    source["input_digest"] = digest(
        {k: v for k, v in source.items() if k not in {"input_digest", "outcomes"}}
    )
    with pytest.raises(ValueError, match="exceeds budget"):
        worker.run(tmp_path, prepare(tmp_path, source))
    assert not (tmp_path / worker.CHECKPOINT).exists()
