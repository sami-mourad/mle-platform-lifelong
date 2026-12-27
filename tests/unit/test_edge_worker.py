from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import Record, digest, encode
from mle_platform.loop.worker import CHANNEL, CHECKPOINT, MODEL, RECEIPT


@pytest.fixture
def controller(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("edge_worker")


def snapshot() -> Record:
    fit = "2022-03-01T00:00:00Z"
    end = "2022-03-02T00:00:00Z"

    def row(i: int, when: str) -> Record:
        return dict(
            case_id=f"private-{i}",
            vector=[0.1 * i, float(i % 2)],
            label=i % 2,
            label_revision=1,
            label_time=when,
            prediction_time=when,
        )

    data: Record = dict(
        train=[row(i, fit) for i in range(6)],
        evaluation=[row(i, end) for i in range(6, 8)],
        schema="signed-edge/v1",
        protocol="directed-sign/edge-delay-v1",
        train_cutoff=fit,
        evaluation_cutoff=end,
        feature_names=["target_negative_rate", "reverse_negative"],
    )
    data["input_digest"] = digest(data)
    return data


def test_project_rejects_unapproved_and_late_fields(controller: ModuleType) -> None:
    data = snapshot()
    training, score, _ = controller.prepare(data, "image", 1, "trial")
    assert b"private-" not in encode(training) and b"private-" not in encode(score)
    assert len(training["rows"]) == 6 and len(score["rows"]) == 2
    data["train"][1]["credentials"] = "disallowed"
    del data["input_digest"]
    data["input_digest"] = digest(data)
    with pytest.raises(ValueError, match="unexpected input"):
        controller.project(data)
    del data["input_digest"], data["train"][1]["credentials"]
    data["train"][1]["label_time"] = data["evaluation_cutoff"]
    data["input_digest"] = digest(data)
    with pytest.raises(ValueError, match="label outside"):
        controller.project(data)


def test_checkpoint_resume_and_exact_collection(controller: ModuleType, tmp_path: Path) -> None:
    data = snapshot()
    job = controller.job
    train, score, expected = controller.prepare(data, "image", 1, "trial")
    root = tmp_path / "fit"
    (root / CHANNEL).parent.mkdir(parents=True)
    (root / CHANNEL).write_bytes(encode(train))
    first = job.run(root, "train", digest(train))
    second = job.run(root, "train", digest(train))
    assert first["receipt"] == second["receipt"] and second["resumed_from"] == 3
    assert json.loads((root / MODEL).read_bytes()) == expected
    assert (root / RECEIPT).is_file()
    current = data["input_digest"]
    controller.verify_training(root, train, expected, current)
    with pytest.raises(ValueError, match="stale"):
        controller.verify_training(root, train, expected, "new")
    (root / MODEL).write_bytes(encode(dict(expected, target="wrong")))
    with pytest.raises(ValueError, match="wrong model"):
        controller.verify_training(root, train, expected, current)
    (root / CHECKPOINT).write_bytes(b"{}")
    with pytest.raises(ValueError, match="wrong checkpoint"):
        job.run(root, "train", digest(train))
    eval_root = tmp_path / "evaluate"
    (eval_root / job.VALIDATION).parent.mkdir(parents=True)
    (eval_root / job.VALIDATION).write_bytes(encode(score))
    job.run(eval_root, "evaluate", digest(score))
    assert json.loads((eval_root / job.METRICS).read_bytes())["evaluation"]["resolved"] == 2
    assert not (eval_root / MODEL).exists()


def test_missing_unsafe_and_untrusted_channels(controller: ModuleType, tmp_path: Path) -> None:
    job = controller.job
    root = tmp_path / "fit"
    with pytest.raises(ValueError, match="missing regular"):
        job.run(root, "train", "0" * 64)
    (root / CHANNEL).parent.mkdir(parents=True)
    (root / CHANNEL).write_bytes(b"{}")
    with pytest.raises(ValueError, match="untrusted manifest"):
        job.run(root, "train", "0" * 64)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "input").symlink_to(root / "input", target_is_directory=True)
    with pytest.raises(ValueError, match="unsafe channel"):
        job.run(linked, "train", "0" * 64)


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("EDGE_WORKER_SOURCE"), reason="requires local Docker and pinned source"
)
def test_controller_crash_reuses_provider(tmp_path: Path) -> None:
    root = tmp_path / "ledger"
    tool = Path(__file__).resolve().parents[2] / "tools/edge_worker.py"
    args = [sys.executable, "-B", str(tool), os.environ["EDGE_WORKER_SOURCE"], str(root)]
    with subprocess.Popen(args) as child:
        try:
            deadline = time.monotonic() + 60
            while not list(root.glob("staging-*/fit/checkpoints/candidate.json")):
                if child.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("no fit checkpoint")
                time.sleep(0.01)
        finally:
            if child.poll() is None:
                child.kill()
        assert child.wait(timeout=5) == -9
    with closing(sqlite3.connect(root / "jobs.db")) as db:
        provider = db.execute("SELECT provider FROM jobs").fetchone()[0]
        assert provider
        first = subprocess.check_output(args, timeout=120)
        assert first == subprocess.check_output(args, timeout=60)
        assert json.loads((root / "accepted.json").read_bytes())["provider"] == provider
        assert db.execute("SELECT state,cost FROM jobs").fetchall() == [("settled", 1)]
    assert not list(root.glob("staging-*"))
    report = json.loads(first)
    assert report["resumed_from"] == report["fit_rows"] // 2
    assert report["interrupted_exit"] == 137
