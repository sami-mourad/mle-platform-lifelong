"""No MLflow, archive, or Temporal installation required by these checks."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from mle_platform.loop.evidence import Record
from mle_platform.projects.gas_drift.budget import Limits, check_output, plans
from mle_platform.projects.gas_drift.registry import fingerprint
from mle_platform.projects.gas_drift.replay import Batch, metrics, replay, split, support


def test_uniform_six_class_scores_and_invalid_responses() -> None:
    logits = np.zeros((6, 6))
    result = metrics(logits, np.arange(1, 7))
    assert result["log_loss"] == pytest.approx(math.log(6))
    assert result["brier_sum"] == pytest.approx(5 / 6)
    assert result["ece_10"] == pytest.approx(0, abs=1e-12)
    with pytest.raises(ValueError, match="labels"):
        metrics(logits, np.arange(0, 6))
    check_output(np.ones((1, 6)) / 6)
    for p in (np.ones((1, 2)) / 2, np.ones((1, 6)), np.full((1, 6), np.nan)):
        with pytest.raises(ValueError, match="response"):
            check_output(p)


def test_support_counts_never_see_future_values() -> None:
    prior = np.arange(30, dtype=float).reshape(15, 2)
    future = np.array([[1e5, -1e5], [4.0, 5.0]])
    features = support(prior, future)
    np.testing.assert_array_equal(features[0], np.array([1e5, -1e5, 0, 0]))
    np.testing.assert_array_equal(features[:1], support(prior, future[:1]))


def test_future_label_change_can_affect_metrics_but_cannot_change_fit() -> None:
    rng = np.random.default_rng(747)
    cases = [Batch(rng.normal(size=(120, 8)), np.tile(np.arange(1, 7), 20)) for _ in range(3)]
    first, old = split(cases[0])
    a = replay(cases)
    cases[-1] = Batch(cases[-1].x, cases[-1].y % 6 + 1)
    b = replay(cases)
    stages = a.report["stages"]
    assert stages[0]["temperature"] == 1.0
    assert stages[-1]["fit_n"] == len(first.y) + 120
    assert not np.isin(old.x[:, 0], a.train.x[:, 0]).any()
    assert stages[-1]["temperature"] == b.report["stages"][-1]["temperature"]
    assert stages[-1]["next"] != b.report["stages"][-1]["next"]
    np.testing.assert_array_equal(a.challenger[-1].coef_, b.challenger[-1].coef_)


def test_a_drift_alert_needs_labels_retention_and_budget() -> None:
    stage: Record = dict(
        investigate=True,
        class_counts=[10] * 6,
        refit_seconds=0.5,
        recalibrate_seconds=0.01,
        next={
            "unchanged": dict(n=60, log_loss=1.0),
            "recalibrate": dict(n=60, log_loss=0.5),
            "refit": dict(n=60, log_loss=0.6),
        },
        retained={
            "unchanged": dict(accuracy=0.9, log_loss=0.1),
            "recalibrate": dict(accuracy=0.9, log_loss=0.7),
            "refit": dict(accuracy=0.9, log_loss=0.1),
        },
    )
    ok = plans(stage, {"back_off": False}, Limits())
    assert ok[0]["action"] == "refit"
    assert "retention" in next(o["blocked"] for o in ok if o["action"] == "recalibrate")
    assert plans(stage, {"back_off": True}, Limits())[0]["action"] == "wait"
    stage["class_counts"] = [12] * 5 + [0]
    assert plans(stage, {"back_off": False}, Limits())[0]["action"] == "wait"
    with pytest.raises(ValueError, match="limit"):
        Limits(service_p95_ms=math.nan)


def test_fingerprint_binds_manifest_and_model(tmp_path: Path) -> None:
    (tmp_path / "model.skops").write_bytes(b"probe")
    (tmp_path / "MLmodel").write_bytes(b"manifest")
    original = fingerprint(tmp_path)
    (tmp_path / "MLmodel").write_bytes(b"replaced")
    assert fingerprint(tmp_path) != original
