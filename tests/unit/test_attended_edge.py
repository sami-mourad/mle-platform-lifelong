from __future__ import annotations

import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import Record, digest, encode

PROVIDER = "local-fixture-123"


@pytest.fixture
def handoff(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("attended_edge")


def dataset(revision: int = 1) -> Record:
    start = "2024-01-01T00:00:00Z"
    end = "2024-02-01T00:00:00Z"

    def case(k: int, at: str) -> Record:
        return dict(
            case_id=f"restricted-{k}",
            vector=[k / 10, 0.0],
            prediction_time=at,
            label_time=at,
            label=k % 2,
            label_revision=revision,
        )

    data: Record = dict(
        schema="signed-edge/v1",
        protocol="directed-sign/edge-delay-v1",
        feature_names=["target_negative_rate", "reverse_negative"],
        train=[case(i, start) for i in range(4)],
        evaluation=[case(4, end)],
        train_cutoff=start,
        evaluation_cutoff=end,
    )
    data["input_digest"] = digest(data)
    return data


def test_no_implicit_consent_or_submission(handoff: ModuleType, tmp_path: Path) -> None:
    root = tmp_path / "private"
    with pytest.raises(ValueError, match="consent"):
        handoff.prepare(root, dataset())
    assert not root.exists()
    plan = handoff.prepare(root, dataset(), allow_local_stage=True)
    assert plan["status"] == "await_operator"
    assert not (root / "returned").exists()
    staged = (root / "stage/job.json").read_bytes()
    assert b"restricted-" not in staged and b"evaluation" not in staged
    assert len(json.loads(staged)["rows"]) == 4
    with pytest.raises(ValueError, match="unexpected plan"):
        handoff.register(root, PROVIDER, "0" * 64)
    with pytest.raises(ValueError, match="invalid local provider"):
        handoff.register(root, "remote-1234", plan["manifest"])
    handoff.register(root, PROVIDER, plan["manifest"])
    with pytest.raises(ValueError, match="conflicting"):
        handoff.register(root, "local-other-123", plan["manifest"])
    with pytest.raises(ValueError, match="missing regular file"):
        handoff.observe(root, PROVIDER, "0" * 64, 1)


def test_separate_operator_exact_binding_and_collection(
    handoff: ModuleType, tmp_path: Path
) -> None:
    root = tmp_path / "private"
    plan = handoff.prepare(root, dataset(), allow_local_stage=True)
    handoff.register(root, PROVIDER, plan["manifest"])
    command = [
        sys.executable,
        "-I",
        "-S",
        "-B",
        handoff.__file__,
        "operate",
        str(root / "stage"),
        str(root / "returned"),
        "--manifest",
        plan["manifest"],
        "--provider-id",
        PROVIDER,
    ]
    console = json.loads(subprocess.check_output(command, env={}, timeout=15))
    proof = console["receipt"]
    with pytest.raises(ValueError, match="wrong provider"):
        handoff.observe(root, "local-other-123", proof, 1)
    with pytest.raises(ValueError, match="charge"):
        handoff.observe(root, PROVIDER, proof, 2)
    with pytest.raises(ValueError, match="untrusted"):
        handoff.observe(root, PROVIDER, "0" * 64, 1)
    assert not (root / "observed.json").exists()
    handoff.observe(root, PROVIDER, proof, 1)
    with pytest.raises(ValueError, match="stale snapshot"):
        handoff.verify(root, dataset(revision=2), collect=True)
    for name in ("receipt", "model"):
        path = root / f"returned/{name}.json"
        original = path.read_bytes()
        path.write_bytes(original + b" ")
        with pytest.raises(ValueError, match="bytes"):
            handoff.verify(root, dataset(), collect=True)
        path.write_bytes(original)
    extra = root / "returned/extra.py"
    extra.write_text("raise RuntimeError()")
    with pytest.raises(ValueError, match="unexpected returned"):
        handoff.verify(root, dataset(), collect=True)
    extra.rename(root / "quarantined")
    checked = handoff.verify(root, dataset())
    assert not (root / "accepted.json").exists() and checked["activated"] is False
    result = handoff.verify(root, dataset(), collect=True)
    assert result == dict(checked, status="collected")
    assert result["evaluation"]["resolved"] == 1
    with pytest.raises(ValueError, match="duplicate"):
        handoff.verify(root, dataset(), collect=True)


def test_returned_identity_and_stage_cannot_be_swapped(handoff: ModuleType, tmp_path: Path) -> None:
    root = tmp_path / "private"
    plan = handoff.prepare(root, dataset(), allow_local_stage=True)
    handoff.register(root, PROVIDER, plan["manifest"])
    stage = root / "stage/job.json"
    saved = json.loads(stage.read_bytes())
    stage.write_bytes(encode(dict(saved, attempt=2)))
    with pytest.raises(ValueError, match="untrusted manifest"):
        handoff.operate(root / "stage", root / "returned", PROVIDER, plan["manifest"])
    stage.write_bytes(encode(saved))
    wrong = handoff.operate(root / "stage", root / "returned", "local-other-123", plan["manifest"])
    with pytest.raises(ValueError, match="unbound receipt"):
        handoff.observe(root, PROVIDER, wrong["receipt"], 1)
    assert not (root / "observed.json").exists()
