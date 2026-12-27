"""A shadow study binds the audit implementation to one reservation."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.loop.planner import Intent, Ledger
from mle_platform.orchestration.cycles import write
from mle_platform.projects.edge_sign.experiments import study

DUE = "2026-12-27T00:00:00Z"
ARCHIVE = Path("fixture.csv")
PIN = "a" * 64


def fixture_report(pin: str | None) -> dict:
    profile: dict = {"version": "edge-profile/v1"}
    if pin:
        profile["batchscope"] = {"version": "batchscope-sign/v1", "sha256": pin}
    return {
        "input_digest": "snapshot",
        "status": "shadow_only",
        "profile": profile,
        "trials": [{"arm": arm} for arm in range(5) for _ in range(3)],
        "counts": {},
    }


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> Mock:
    # Simulate only the Temporal API. Ledger, dispatch and publication stay real.
    monkeypatch.delenv("BATCHSCOPE_SOURCE", raising=False)
    execute = Mock(return_value=fixture_report(None))
    verify = Mock(return_value=PIN)
    data = {"input_digest": "snapshot", "evaluation": [{}], "evaluation_cutoff": DUE}
    for name, api in {
        "edge_study": dict(SEEDS=(7, 31, 101), run_study=execute),
        "edges": dict(load_edges=Mock(return_value=data)),
        "batchscope_bridge": dict(source_identity=verify),
    }.items():
        monkeypatch.setitem(sys.modules, "temporal_reference." + name, SimpleNamespace(**api))
    return execute


def states(out: Path) -> list[tuple[str, int]]:
    with closing(sqlite3.connect(out / "trials.db")) as db:
        return db.execute("select state,cost from jobs").fetchall()


def test_different_location_same_bytes_one_job(
    tmp_path: Path, runner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner.return_value = fixture_report(PIN)
    monkeypatch.setenv("BATCHSCOPE_SOURCE", "first.py")
    first = study(ARCHIVE, tmp_path)
    monkeypatch.setenv("BATCHSCOPE_SOURCE", "relocated fixture.py")
    assert study(ARCHIVE, tmp_path) == first
    assert first["profiler"] == "batchscope:" + PIN
    monkeypatch.delenv("BATCHSCOPE_SOURCE")
    with pytest.raises(ValueError, match="changed study input or profiler"):
        study(ARCHIVE, tmp_path)
    assert states(tmp_path) == [("settled", 15)]
    runner.assert_called_once_with(ARCHIVE, batchscope="first.py")


def test_existing_builtin_never_impersonates_external(
    tmp_path: Path, runner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert study(ARCHIVE, tmp_path)["profiler"] == "temporal:edge-profile/v1"
    monkeypatch.setenv("BATCHSCOPE_SOURCE", "other.py")
    with pytest.raises(ValueError, match="changed study input or profiler"):
        study(ARCHIVE, tmp_path)
    runner.assert_called_once_with(ARCHIVE, batchscope=None)


def test_changed_pin_during_audit_cannot_settle(
    tmp_path: Path, runner: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BATCHSCOPE_SOURCE", "before.py")
    runner.return_value = fixture_report("b" * 64)
    with pytest.raises(ValueError, match="changed profiler"):
        study(ARCHIVE, tmp_path)
    assert states(tmp_path) == [("submitted", 15)]
    assert not (tmp_path / "study.json").exists()
    runner.return_value = fixture_report(PIN)
    assert study(ARCHIVE, tmp_path)["status"] == "shadow_only"
    assert states(tmp_path) == [("settled", 15)]


def test_unbound_receipt_is_not_adopted(tmp_path: Path, runner: Mock) -> None:
    write(tmp_path / "study.json", fixture_report(None))
    with pytest.raises(ValueError, match="unbound study file"):
        study(ARCHIVE, tmp_path)
    runner.assert_not_called()
    assert states(tmp_path) == []


def test_legacy_requires_original_settlement(tmp_path: Path, runner: Mock) -> None:
    intent = Intent("snapshot", 0, 1, DUE, 0, 15, "edge-shadow-v1")
    report = fixture_report(None)
    with closing(Ledger(tmp_path / "trials.db", 15)) as ledger:
        _, fence = ledger.wake(intent, DUE, head=0)
        ledger.transition(intent, fence, DUE, phase="submitting")
        provider = "local-" + intent.key
        ledger.transition(intent, fence, DUE, phase="submitted", provider=provider)
        with pytest.raises(ValueError, match="unbound legacy"):
            study(ARCHIVE, tmp_path)
        write(tmp_path / "study.json", report)
        ledger.transition(
            intent, fence, DUE, phase="settled", provider=provider, cost=15, result=digest(report)
        )
    assert study(ARCHIVE, tmp_path)["profiler"] == "temporal:edge-profile/v1"
    assert json.loads((tmp_path / "study.json").read_bytes()) == report
    write(tmp_path / "study.json", dict(report, counts={"changed": True}))
    with pytest.raises(ValueError, match="unverified legacy"):
        study(ARCHIVE, tmp_path)
    runner.assert_not_called()
