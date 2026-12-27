from __future__ import annotations

import json
import os
import subprocess
import sys
from contextlib import nullcontext
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest


@pytest.fixture
def stage(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("staged_edge")


def test_preflight_before_projection(
    stage: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    report = tmp_path / "reference.json"
    report.write_text(
        json.dumps(
            dict(
                input_digest="fixture",
                revision=stage.job.revision(),
                image="sha256:" + "a" * 64,
                activated=False,
                runtime_bind_mount=False,
            )
        )
    )
    prepare = Mock()
    synthetic = Mock(return_value={})
    monkeypatch.setattr(stage.edge, "snapshot", Mock(return_value={"input_digest": "fixture"}))
    monkeypatch.setattr(stage.edge, "prepare", prepare)
    monkeypatch.setattr(stage.live_storage, "disposable", lambda: nullcontext((10000, None, None)))
    monkeypatch.setattr(stage.live_storage, "exercise", synthetic)
    with pytest.raises(ValueError, match="storage capability"):
        stage.run(tmp_path, report)
    synthetic.assert_called_once_with(10000, None, None, b"synthetic")
    prepare.assert_not_called()


def test_substitution_before_launch(stage: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="wrong staged manifest"):
        stage.operate(tmp_path / "control", {"manifest": "a" * 64}, b"superseded")
    assert list(tmp_path.iterdir()) == []


def test_candidate_mismatch_blocks_collection(
    stage: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    check = Mock(return_value=dict(snapshot="snapshot", rows=19413, candidate="other"))
    monkeypatch.setattr(stage.edge, "verify", check)
    ref = dict(
        revision=stage.job.revision(), input_digest="snapshot", rows=19413, candidate="known"
    )
    with pytest.raises(ValueError, match="File image reference mismatch"):
        stage.collect(tmp_path, {}, ref)
    check.assert_called_once_with(tmp_path, {})


@pytest.mark.skipif(
    not os.getenv("STAGED_EDGE_SOURCE") or not os.getenv("STAGED_EDGE_REFERENCE"),
    reason="requires local storage, signed ratings and File image reference",
)
def test_loopback(stage: ModuleType) -> None:
    result = json.loads(
        subprocess.check_output(
            [
                os.getenv("STAGED_EDGE_PYTHON", sys.executable),
                "-B",
                str(stage.__file__),
                os.environ["STAGED_EDGE_SOURCE"],
                os.environ["STAGED_EDGE_REFERENCE"],
                "--allow-local-stage",
            ],
            timeout=150,
        )
    )
    assert result["rows"] == 19413
    assert result["storage"]["pinned_reads"] == 2 and result["session_seconds"] == 900
    assert result["storage"]["denied"] == dict.fromkeys(
        ["latest", "other_version", "overwrite", "delete", "listing"], "403 AccessDenied"
    )
    assert result["collected"] == 1 and result["duplicate"] == "refused"
    assert result["activated"] is False
