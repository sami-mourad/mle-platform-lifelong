"""Convert monitoring evidence into a bounded operational decision."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from math import isclose

from mle_platform.contracts.evidence import fraction


def _count(value: object) -> bool:
    return type(value) is int and value >= 0


class MonitoringDecision(StrEnum):
    HEALTHY = "healthy"
    INVESTIGATE = "investigate"
    NO_DATA = "no_data"


@dataclass(frozen=True)
class MonitoringPolicy:
    minimum_current_rows: int = 20
    maximum_drifted_feature_fraction: float = 0.30
    minimum_matured_fraction: float = 0.10
    minimum_recall: float | None = None

    def __post_init__(self) -> None:
        if not _count(self.minimum_current_rows) or not self.minimum_current_rows:
            raise ValueError("minimum_current_rows must be a positive integer")
        if not fraction(self.maximum_drifted_feature_fraction):
            raise ValueError("maximum_drifted_feature_fraction must be in [0, 1]")
        if not fraction(self.minimum_matured_fraction):
            raise ValueError("minimum_matured_fraction must be in [0, 1]")
        if self.minimum_recall is not None and not fraction(self.minimum_recall):
            raise ValueError("minimum_recall must be in [0, 1]")

    def evaluate(
        self,
        *,
        current_row_count: int,
        drifted_feature_count: int,
        monitored_feature_count: int,
        summary: Mapping[str, float | int | None],
    ) -> tuple[MonitoringDecision, tuple[str, ...]]:
        if not _count(current_row_count):
            return MonitoringDecision.INVESTIGATE, ("invalid current_row_count",)
        if current_row_count < self.minimum_current_rows:
            return MonitoringDecision.NO_DATA, (
                f"current rows {current_row_count} below {self.minimum_current_rows}",
            )
        if (
            not _count(monitored_feature_count)
            or not monitored_feature_count
            or not _count(drifted_feature_count)
            or drifted_feature_count > monitored_feature_count
        ):
            return MonitoringDecision.INVESTIGATE, ("invalid monitored or drifted feature count",)
        if not isinstance(summary, Mapping) or not fraction(summary.get("matured_fraction")):
            return MonitoringDecision.INVESTIGATE, ("matured_fraction is unavailable or invalid",)

        reasons: list[str] = []
        matured = summary["matured_fraction"]
        assert matured is not None
        counts = {"prediction_count", "matured_prediction_count", "pending_prediction_count"}
        if counts.intersection(summary):
            n = summary.get("prediction_count")
            known = summary.get("matured_prediction_count")
            pending = summary.get("pending_prediction_count")
            if (
                n != current_row_count
                or not _count(n)
                or known is None
                or not _count(known)
                or pending is None
                or not _count(pending)
                or known + pending != n
                or not isclose(known / current_row_count, matured)
            ):
                reasons.append("prediction counts do not match current rows and maturity")
        for name, value in summary.items():
            if name not in counts and not fraction(value):
                reasons.append(f"{name} is unavailable or invalid")
        drift_fraction = drifted_feature_count / monitored_feature_count
        if drift_fraction > self.maximum_drifted_feature_fraction:
            reasons.append(f"drifted feature fraction is {drift_fraction:.3f}")
        if not matured or matured < self.minimum_matured_fraction:
            reasons.append(f"matured fraction is only {matured:.3f}")
        if self.minimum_recall is not None:
            recall = summary.get("recall")
            if "recall" not in summary:
                reasons.append("recall is unavailable")
            elif fraction(recall) and recall < self.minimum_recall:
                reasons.append(f"recall {recall:.3f} below {self.minimum_recall:.3f}")
        return (
            MonitoringDecision.INVESTIGATE if reasons else MonitoringDecision.HEALTHY,
            tuple(reasons),
        )
