"""Scheduler invariants using real on-disk journals, without SDKs or a system service."""

from __future__ import annotations

import fcntl
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.loop.planner import Ledger
from mle_platform.orchestration import cycles, execute
from mle_platform.projects.edge_sign.forward import SPAN, window
from mle_platform.projects.edge_sign.policy import END, REVIEW

DAY = "2024-01-02"
AT = DAY + "T08:30:13Z"
PY = Path(sys.executable)


def test_daily_policy(tmp_path: Path) -> None:
    first = cycles.due(tmp_path, AT)
    assert first.reason == "due"
    assert cycles.due(tmp_path, AT, busy=True).reason == "in-progress"
    assert (
        cycles.due(tmp_path, AT, problems=["Docker unavailable"]).reason
        == "waiting-for-prerequisites"
    )
    assert not (tmp_path / "pending.json").exists()
    assert cycles.due(tmp_path, AT, failures=3).reason == "review-required"
    (tmp_path / "paused").touch()
    assert cycles.due(tmp_path, AT).reason == "paused"
    (tmp_path / "paused").unlink()
    cycles.write(tmp_path / "latest.json", {"day": DAY})
    assert cycles.due(tmp_path, AT).reason == "settled"
    missed = cycles.due(tmp_path, "2024-01-11T11:00:00+02:00")
    assert (missed.day, missed.reason) == ("2024-01-11", "due")
    assert cycles.stamp(missed.day).snapshot == cycles.stamp(first.day).snapshot
    assert missed.key != first.key
    for when in ("2024-01-10T13:00:00Z", "2024-01-11T08:59:59Z"):
        assert cycles.due(tmp_path, when).reason == "clock-regressed"
    assert cycles.due(tmp_path, "2024-01-11T09:00:01Z").reason == "due"


def test_up_to_date_pending_cursor(tmp_path: Path) -> None:
    request = dict(day=DAY, intent=cycles.stamp(DAY).key)
    cycles.write(tmp_path / "pending.json", request)
    later = "2024-01-03T02:00:00Z"
    assert cycles.due(tmp_path, later).reason == "recover"
    cycles.write(tmp_path / "latest.json", request)
    assert cycles.due(tmp_path, later, busy=True).reason == "in-progress"
    assert (tmp_path / "pending.json").exists()
    assert cycles.due(tmp_path, later).day == "2024-01-03"
    assert not (tmp_path / "pending.json").exists()
    cycles.write(tmp_path / "pending.json", dict(request, intent="foreign"))
    with pytest.raises(ValueError, match="pending"):
        cycles.due(tmp_path, later)


def test_single_execution_lock(tmp_path: Path) -> None:
    with (tmp_path / "execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError):
            execute.execute(tmp_path, PY, DAY, AT, "second")
    assert not (tmp_path / "pending.json").exists()


def test_unavailable_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", Mock(side_effect=FileNotFoundError))
    assert "Docker is not ready" in cycles.prerequisites(tmp_path, PY)
    monkeypatch.setattr(execute, "prerequisites", lambda *_: ["Docker is not ready"])
    with pytest.raises(ValueError, match="unavailable"):
        execute.execute(tmp_path, PY, DAY, AT, "unready")
    assert not (tmp_path / "pending.json").exists()


def test_recover_after_dispatch(tmp_path: Path) -> None:
    item = cycles.stamp(DAY)
    with closing(Ledger(tmp_path / "journal.db", 2)) as ledger:
        _, fence = ledger.wake(item, AT, head=0)
        ledger.transition(item, fence, AT, phase="submitting")
        assert cycles.reserve(ledger, item, AT) == ("reconcile", fence)
        cycles.settle(ledger, item, fence, {"validated": True}, AT)
        assert cycles.reserve(ledger, item, AT) == ("settled", fence)
        with pytest.raises(ValueError, match="changed"):
            cycles.settle(ledger, item, fence, {"validated": False}, AT)


@pytest.mark.parametrize("cut", ["after-reserve", "before-settlement", "before-pointer"])
def test_restart_at_cut(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str) -> None:
    def simulate() -> None:
        raise InterruptedError("cut")

    summary = {"forward": {"index": 0}}
    monkeypatch.setattr(execute, "cleanup", lambda *_: None)
    stages = Mock(return_value=summary)
    monkeypatch.setattr(execute, "prerequisites", lambda *_: [])
    monkeypatch.setattr(execute, "validate_summary", lambda *_: summary)
    monkeypatch.setattr(execute, "stages", stages)
    with monkeypatch.context() as patch:
        if cut == "after-reserve":
            patch.setattr(execute, "stages", lambda *_: simulate())
        if cut == "before-settlement":
            patch.setattr(execute, "settle", lambda *_: simulate())
        if cut == "before-pointer":
            patch.setattr(
                execute,
                "write",
                lambda path, v: simulate() if path.name == "latest.json" else cycles.write(path, v),
            )
        with pytest.raises(InterruptedError):
            execute.execute(tmp_path, PY, DAY, AT, "first")
    assert not (tmp_path / "latest.json").exists()
    pending = cycles.read(tmp_path / "pending.json")
    head = execute.execute(tmp_path, PY, DAY, AT, "retry")
    assert head["scope"] == pending["scope"]
    assert not (tmp_path / "pending.json").exists()
    with closing(sqlite3.connect(tmp_path / "cycles" / DAY / "budget.db")) as db:
        assert db.execute("SELECT state,cost,result,fence FROM jobs").fetchall() == [
            ("settled", 2, digest(head), 1)
        ]
        assert db.execute("SELECT count(*) FROM events WHERE detail='settled'").fetchone() == (1,)
    stages.assert_called_once()
    cycles.write(tmp_path / "latest.json", dict(head, credits=0))
    with pytest.raises(ValueError, match="committed result"):
        execute.execute(tmp_path, PY, DAY, AT, "duplicate")


def test_window_progression() -> None:
    assert window(0) == (REVIEW, REVIEW + SPAN)
    for i in range(25):
        assert window(i)[1] == window(i + 1)[0]
    assert window(25) == (END, END)
    with pytest.raises(ValueError):
        window(-1)
