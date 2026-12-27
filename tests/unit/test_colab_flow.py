"""Synthetic receipts exercise control logic, never provider access or GPU execution."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import digest, encode

ID = "colab-" + "3" * 64


@pytest.fixture
def flow(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    project = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(project / "tools"))
    if not (project.parent / "temporal-mle-data-contract/src/temporal_reference").is_dir():
        pytest.skip("pinned sibling required")
    return import_module("colab_flow")


def receive(flow: ModuleType, root: Path) -> dict:
    worker = flow.worker
    plan = worker.prepare(root)
    binding = flow.bind(root, ID, "colab")
    assert binding == flow.bind(root, ID, "colab")
    with pytest.raises(ValueError, match="conflicting dispatch"):
        flow.bind(root, "colab-" + "4" * 64, "colab")
    item = dict(
        assignment=binding,
        bins=[[0, 16], [16, 16]],
        usage=dict(device="cuda", elapsed_ns=100, peak_cuda_bytes=128, torch="2.5.0"),
    )
    path = root / "simulated.json"
    path.write_bytes(encode(item))
    with pytest.raises(ValueError, match="console"):
        worker.collect(root, path, "0" * 64)
    worker.collect(root, path, digest(item))
    return plan


def test_recovery_after_binding_before_display(tmp_path, flow, monkeypatch):
    root = tmp_path / "job"
    plan = flow.worker.prepare(root)

    def interrupt(*args):
        raise SystemExit

    with monkeypatch.context() as m:
        m.setattr(flow.worker, "register", interrupt)
        with pytest.raises(SystemExit):
            flow.bind(root, ID, "colab")
    assert (root / "dispatch.json").exists() and not (root / "assignment.json").exists()
    assert flow.bind(root, ID, "colab") == digest(
        dict(manifest=plan["manifest"], provider_job_id=ID)
    )


def test_frozen_receipt_no_training_worker(tmp_path, flow, monkeypatch):
    from mle_platform.loop import worker

    root = tmp_path / "job"
    plan = receive(flow, root)

    def nope(*args):
        raise AssertionError("retraining or repeated dispatch")

    monkeypatch.setattr(worker, "run", nope)
    monkeypatch.setattr(flow.worker, "register", nope)
    monkeypatch.setattr(flow.worker, "collect", nope)
    answers = iter(["test GPU", "unknown"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(flow.worker.time, "time", lambda: plan["expires"] + 1)
    r = flow.run(root, "colab")
    assert r == flow.run(root, "colab") == flow.verify(root, "colab")
    assert r["verification"]["epochs"] == [1, 2, 3]
    assert r["verification"]["attempts"] == 5 and r["verification"]["remedies"] == 4
    assert r["events"] == ["reserve", "submitting", "submitted", "settled"]
    assert r["repeat_wake"] == "settled" and not r["activated"]
    assert r["review"]["early"]["pending"] == 4 and r["review"]["mature"]["pending"] == 0
    stack = flow.stack_request(root, r)
    assert digest(stack["model"]) == r["model"]
    assert stack["receipt"] == r["receipt"]
    with pytest.raises(ValueError, match="stack has no"):
        flow.stack_check(root, r, False)
    with pytest.raises(ValueError, match="incompatible"):
        flow.verify(root, "cpu")


@pytest.mark.parametrize(
    "file", ["assignment", "accepted", "dispatch", "trace", "observation", "job"]
)
def test_changed_local_evidence(tmp_path, flow, file):
    root = tmp_path / "job"
    receive(flow, root)
    flow.seal(root / "observation.json", flow.observation("test GPU", "0"))
    flow.finish(root, "colab")
    path = root / (file + ".json")
    data = json.loads(path.read_bytes())
    if file == "accepted":
        data["report"]["activated"] = True
    elif file == "observation":
        data["charge_usd"] = "20"
    else:
        data["foreign"] = 1
    path.write_bytes(encode(data))
    with pytest.raises(ValueError):
        flow.verify(root, "colab")


@pytest.mark.parametrize("invalid", ["-1", "0.00e1", "NaN", "true", "0.0000001"])
def test_invalid_observation(flow, invalid):
    with pytest.raises(ValueError, match="USD"):
        flow.observation("test GPU", invalid)


def test_cpu_plan_cannot_satisfy_operations(tmp_path, flow):
    gate = import_module("operations_check")
    root = tmp_path / "control"
    flow.worker.prepare(root, "cpu")
    assert gate.attended(root)["verified"] is False
    assert gate.classify({"mode": "cpu"})["verified"] is False


def test_no_registration_from_unknown_assignment(tmp_path, flow):
    root = tmp_path / "trial"
    plan = flow.worker.prepare(root)
    flow.worker.register(root, ID, plan["manifest"])
    with pytest.raises(ValueError, match="untracked"):
        flow.bind(root, ID, "colab")
