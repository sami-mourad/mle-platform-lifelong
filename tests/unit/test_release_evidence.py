"""Release summaries stay separate from candidate output and private logs."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def evidence(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("release_evidence")


@pytest.mark.parametrize(
    ("runtime", "tag", "status", "error"),
    [
        ("1.1.0", "v1.1.0", "", None),
        ("1.1.1", "v1.1.0", "", "runtime"),
        ("1.1.0", "v1.1.1", "", "clean"),
        ("1.1.0", "v1.1.0", "?? new.py", "clean"),
    ],
)
def test_tagged_requires_matching_head_and_package(
    evidence, tmp_path, monkeypatch, runtime, tag, status, error
):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="mle-platform-lifelong"\nversion="1.1.0"\n'
    )
    init = tmp_path / "src/mle_platform/__init__.py"
    init.parent.mkdir(parents=True)
    init.write_text(f'__version__ = "{runtime}"\nraise RuntimeError("do not import")')

    def git(cmd, **kwargs):
        return {
            "--show-toplevel": str(tmp_path),
            "HEAD": "a" * 40,
            "--porcelain": status,
            "--points-at": tag,
        }[cmd[4]]

    monkeypatch.setattr(evidence.subprocess, "check_output", git)
    if error:
        with pytest.raises(ValueError, match=error):
            evidence.checkout(tmp_path, platform=True, tagged=True)
    else:
        assert evidence.checkout(tmp_path, platform=True, tagged=True)["matching_tag_at_head"]


def test_reuse_or_snapshot_change_cannot_relabel_old_output(evidence, tmp_path, monkeypatch):
    source = tmp_path / "snapshot"
    source.write_bytes(b"first")
    target = tmp_path / "run"
    monkeypatch.setattr(evidence, "checkout", lambda *a, **k: {"version": "2.0"})
    with pytest.raises(ValueError, match="requested tag"):
        evidence.collect(tmp_path, source, target, "v3.0")
    monkeypatch.setattr(
        evidence.subprocess, "check_output", lambda *a, **kw: b'{"trace":{},"standalone":"HOLD"}'
    )

    def gate(cmd, **kwargs):
        private = Path(cmd[-1])
        private.mkdir()
        (private / "synthaml_all_gate_summary.json").write_text(
            json.dumps(
                {
                    "passes": True,
                    "planned_gate_count": 1,
                    "generated_at": "2026-12-01",
                    "results": [
                        {
                            "name": "probe",
                            "returncode": 0,
                            "log_path": str(tmp_path / "private-log"),
                        }
                    ],
                }
            )
        )
        source.write_bytes(b"second")

    monkeypatch.setattr(evidence.subprocess, "run", gate)
    with pytest.raises(ValueError, match="inputs changed"):
        evidence.collect(tmp_path, source, target, "candidate")
    assert not (target / "review.json").exists()
    with pytest.raises(FileExistsError):
        evidence.collect(tmp_path, source, target, "candidate")
    result = evidence.collect(tmp_path, source, tmp_path / "fresh run", "candidate")
    assert str(tmp_path) not in result.read_text()
    assert json.loads(result.read_text())["mode"] == "candidate"
