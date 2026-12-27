"""Opt in by setting GAS_UCI270_ZIP to the original archive path."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mle_platform.projects.gas_drift.__main__ import run
from mle_platform.projects.gas_drift.budget import Limits
from mle_platform.projects.gas_drift.registry import NAME

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.getenv("GAS_UCI270_ZIP"),
        reason="requires local UCI 270 ZIP and the gas SDK dependencies",
    ),
]


def test_real_gas_registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", (tmp_path / "unrelated").as_uri())
    monkeypatch.setenv("MLFLOW_REGISTRY_URI", (tmp_path / "unrelated").as_uri())
    from mlflow import MlflowClient

    archive = Path(os.environ["GAS_UCI270_ZIP"])
    root = tmp_path / "gas"
    report = json.loads(run(archive, root, Limits(service_p95_ms=100)).read_text())
    assert report["pooled"]["unchanged"]["n"] == 13465
    assert report["stages"][-1]["fit_n"] == 10230
    assert sum(report["retained_counts"]) == 80
    assert report["drills"]["before_activation"]["versions"] == ["1", "1"]
    assert report["drills"]["after_activation"]["versions"] == ["1", "2", "1"]
    assert report["drills"]["after_activation"]["restored_parity"]
    assert len(report["costs"]["trials"]) == 6
    uri = "sqlite:///" + str(root / "tracking.db")
    client = MlflowClient(tracking_uri=uri, registry_uri=uri)
    assert client.get_run(report["run_id"]).info.status == "FINISHED"
    for alias in ("refusal", "recovery"):
        assert str(client.get_model_version_by_alias(NAME, alias).version) == "1"
    assert not (tmp_path / "unrelated").exists()
    with pytest.raises(FileExistsError):
        run(archive, root, Limits())
