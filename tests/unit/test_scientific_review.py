"""End-point dependence, temporal snapshot controls and ranking counterexamples."""

from __future__ import annotations

import os
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def review(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("scientific_review")


def test_overlap_and_denominators(review: ModuleType) -> None:
    # Observational units may share endpoints, so deletions can overlap.
    report = review.deletion_range([[0, 1], [0], [1, 2]], [1.0, 0.5, -0.5])
    assert report == dict(groups=3, max_removed=2, low=-0.5, high=1.0, negative_after_deletion=1)
    for invalid in ([0, 1], [0, 0], [-1], [], [2]):
        with pytest.raises(ValueError):
            review.deletion_range([[1], invalid], [0.0, 1.0])


def test_posthoc_recency_order_and_limit(review: ModuleType) -> None:
    fallback = list(range(20))
    assert review.recency([21, 22, 21], fallback) == [21, 22, *fallback[:-2]]
    assert review.recency([1, 2], fallback) == [2, 1, 0, *fallback[3:]]
    assert review.recency(list(range(20, 29)), fallback) == [28, 27, 26, 25, 24, 23, *fallback[:-6]]


def test_comparison_rejects_substitutions(review: ModuleType) -> None:
    test = dict(
        index=0,
        input="training",
        training=100,
        cohort="scores",
        labels="outcomes",
        early="HOLD",
        mature="REJECT",
        n=3,
        delta=0.05,
        pending=1,
    )
    record = dict(
        test,
        early=dict(decision="HOLD", pending=1),
        mature=dict(decision="REJECT", n=3, lower=0.05),
    )
    end = dict(index=1, status="source exhausted", through=review.END)
    assert review.compare_receipts(dict(windows=[test]), [record, end]) == 1
    for field in ("input", "training", "cohort", "labels", "mature", "pending"):
        with pytest.raises(ValueError):
            review.compare_receipts(dict(windows=[dict(test, **{field: "changed"})]), [record, end])
    with pytest.raises(ValueError):
        review.compare_receipts(dict(windows=[test]), [record])


@pytest.mark.skipif(not os.getenv("EDGE_SNAP_GZ"), reason="requires local SNAP ratings")
def test_real_snapshot_and_loss_controls(review: ModuleType) -> None:
    result = review.sensitivity(Path(os.environ["EDGE_SNAP_GZ"]))
    assert result["observations"] == 1420
    assert len(set(w["input"] for w in result["windows"])) == 18
    assert result["equal_training_counterexample"]["pending_evaluation"] == [3, 0]
    assert result["equal_training_counterexample"]["eligible"] == 19413
    assert result["every_window"]["exclude_one_window"]["low"] > 0
    assert result["every_window"]["exclude_one_endpoint"]["low"] < 0
    assert [r["refits"] for r in result["fit_every_n_windows"]] == [18, 9, 6, 3]
    assert all(r["delta"] > 0 for r in result["fit_every_n_windows"])


@pytest.mark.skipif(not os.getenv("OTTO_SDK_SOURCE"), reason="requires local OTTO ranges")
def test_real_candidate_collapse(review: ModuleType) -> None:
    result = review.cold_start(Path(os.environ["OTTO_SDK_SOURCE"]))
    assert result["cold"] == 818
    assert result["distinct_cold_candidate_sets"] == 1
    for action, expected in (("clicks", 111), ("carts", 53), ("orders", 53)):
        assert result["actions"][action]["frozen_hits"] == 0
        assert result["actions"][action]["recency_hits"] == expected
