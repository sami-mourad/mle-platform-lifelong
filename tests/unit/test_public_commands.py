"""Refuse incomplete or conflicting checkout evidence without running code from Git tags."""

import subprocess
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("check_public_commands")


def test_missing_companion(commands: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="temporal_reference"):
        commands.inspect(tmp_path, None, scan_tags=False)


def test_tag_scan_only_lists_files(
    commands: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".git").mkdir()
    calls = []

    def fake(command: list[str], *, text: bool) -> str:
        assert text
        calls.append(command[3])
        return {"tag": "v0.0\n", "rev-parse": "a" * 40, "ls-tree": "run_loop.py\n"}[command[3]]

    monkeypatch.setattr(subprocess, "check_output", fake)
    result = commands.revisions(tmp_path, ["run_loop.py", "run_real.py"])
    assert result["local_tags"]["v0.0"]["missing"] == ["run_real.py"]
    assert calls == ["tag", "rev-parse", "ls-tree", "rev-parse"]


def test_missing_history_reported(commands: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="checkout"):
        commands.revisions(tmp_path, ["run_loop.py"])


def test_incomplete_trace_refused(
    commands: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch = tmp_path / "src/temporal_reference/__main__.py"
    launch.parent.mkdir(parents=True)
    launch.touch()
    results = iter(
        [
            '{"audit":{"eligible_train":32,"evaluation":16,"pending_evaluation":4}}',
            '{"decision":"HOLD","pending":1}',
            "HOLD RECOMMEND REJECT RECOVER VERIFIED",
            '{"verified":true,"epochs":[1,2,3],"attempts":4,"remedies":4}',
        ]
    )

    def fake(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, next(results))

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(ValueError, match="cold replay"):
        commands.inspect(tmp_path, None, scan_tags=False)
