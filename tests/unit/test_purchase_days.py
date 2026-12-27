from __future__ import annotations

from dataclasses import replace

import pytest

from mle_platform.projects.purchase_days.__main__ import online
from mle_platform.projects.purchase_days.retrieval import (
    Catalog,
    Contract,
    Policy,
    quality,
    queries,
)


def test_past_catalog_same_day_ties_and_full_miss_denominator() -> None:
    history = {b"a": [(6, 5), (6, 6)]}
    catalog = Catalog.build(history, 7)
    future = {b"a": [(9, 6), (8, 5), (8, 42)], b"b": [(8, 100)]}
    cohort = queries(catalog, history, future, 10)
    assert cohort[0].truth["first_purchase_day"] == {5, 42}
    assert cohort[0].truth["all_week"] == {5, 6, 42}
    assert all(42 not in q.items and 100 not in q.items for q in cohort)
    result = quality(catalog, cohort, [[0.5, 0.5], [0.5, 0.5]], "all_week")
    assert result["returning"]["absent_from_catalog"] == 1
    assert result["returning"]["recall_at_12"] == pytest.approx(2 / 3)
    assert result["cold"]["recall_at_12"] == 0


def test_catalog_cannot_see_cutoff_and_ignores_within_day_order() -> None:
    history = {b"x": [(6, 1), (6, 2), (6, 3)]}
    catalog = Catalog.build(history, 7)
    assert Catalog.build({b"x": history[b"x"][::-1]}, 7).version == catalog.version
    with pytest.raises(ValueError, match="outside history"):
        Catalog.build({b"x": [(7, 2)]}, 7)
    with pytest.raises(ValueError, match="precede cutoff"):
        catalog.retrieve([(7, 2)])


def test_task_compatibility_is_required_even_with_the_same_features() -> None:
    model = Contract("all_week", "index1", "state1")
    policy = Policy("all_week", model)
    policy.check(model)
    for bad in (
        replace(model, target="first_purchase_day"),
        replace(model, state="other"),
        replace(model, catalog="stale"),
        replace(model, horizon_days=8),
    ):
        with pytest.raises(ValueError):
            policy.check(bad)
    with pytest.raises(PermissionError):
        online(object(), "gas-drift/v1", [0])


def test_aggregate_gain_cannot_mask_cold_fallback() -> None:
    policy = Policy("all_week", Contract("all_week", "index1", "state1"))
    metrics = {
        "returning": {"recall_at_12": 0.1, "popular_recall_at_12": 0.02},
        "cold": {"recall_at_12": 0.02, "popular_recall_at_12": 0.02},
    }
    assert policy.review(metrics, 512, 5)["reasons"] == ["insufficient cold gain"]
    assert "cost budget" in policy.review(metrics, 513, 5)["reasons"]
