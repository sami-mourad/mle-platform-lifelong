"""Numeric checks shared by the release gate and monitoring decisions."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TypeGuard

_UNIT_METRICS = {
    "accuracy",
    "precision",
    "recall",
    "average_precision",
    "f1",
    "brier",
    "brier_score",
    "roc_auc",
    "pr_auc",
    "decision_rate",
    "mean_fraud_probability",
    "matured_fraction",
}


def finite_number(value: object) -> TypeGuard[float | int]:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def fraction(value: object) -> TypeGuard[float | int]:
    return finite_number(value) and 0 <= value <= 1


def valid_metric(name: str, value: object) -> bool:
    if not isinstance(name, str) or not name.strip() or not finite_number(value):
        return False
    metric = name.removeprefix("validation_").removeprefix("training_")
    return metric not in _UNIT_METRICS or fraction(value)


def validate_metrics(metrics: Mapping[str, float]) -> None:
    """Accept SDK row counts encoded as integral floats, never empty or one-class splits."""
    for name, value in metrics.items():
        if not valid_metric(name, value):
            raise ValueError(f"{name} is invalid or out of range")
    for phase in ("training", "validation"):
        total, positive = f"{phase}_rows", f"positive_{phase}_rows"
        if total in metrics and (metrics[total] <= 0 or not float(metrics[total]).is_integer()):
            raise ValueError(f"{total} must be a positive count")
        if positive in metrics and (
            total not in metrics
            or not float(metrics[positive]).is_integer()
            or not 0 < metrics[positive] < metrics[total]
        ):
            raise ValueError(f"{positive} must show support for both classes in {total}")
