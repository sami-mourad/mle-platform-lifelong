"""Strict serving feature retrieval; missing values are never silently zero-filled."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from mle_platform.contracts.evidence import finite_number
from mle_platform.feature_store.interface import FeatureStorePort, OnlineFeatureRequest


class FeatureContractViolation(ValueError):
    pass


@dataclass(frozen=True)
class RetrievedFeatureVector:
    entity_id: int | str
    feature_schema_version: str
    values: dict[str, float | int | bool]


class OnlineFreshness(BaseModel):
    """Maximum age at both the requested instant and service admission."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    # A store may floor the true event timestamp to a whole second.
    truncated_seconds: bool = False
    max_age_seconds: int = Field(default=300, ge=1, le=86400)

    def verify(self, epochs: list[int], evaluation: datetime | None, observed: datetime) -> None:
        if evaluation is None or evaluation.utcoffset() is None or observed.utcoffset() is None:
            raise FeatureContractViolation("missing evaluation or service clock")
        if len(set(epochs)) != 1:
            raise FeatureContractViolation("inconsistent online snapshot")
        event = datetime.fromtimestamp(epochs[0], UTC)
        # Do not admit a snapshot until its entire possible event interval is in the past.
        available = event + timedelta(seconds=1) if self.truncated_seconds else event
        if (
            not available
            <= evaluation
            <= observed
            <= event + timedelta(seconds=self.max_age_seconds)
        ):
            raise FeatureContractViolation("stale or future online features")


def _now() -> datetime:
    return datetime.now(UTC)


class FeatureRetrievalService:
    def __init__(
        self,
        *,
        store: FeatureStorePort,
        feature_service_name: str,
        feature_schema_version: str,
        feature_columns: Sequence[str],
        entity_join_key: str = "AlertID",
        freshness: OnlineFreshness | None = None,
        feature_view_name: str | None = None,
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.store = store
        self.freshness = freshness
        self.feature_view_name = feature_view_name
        self._now = now
        self.feature_service_name = feature_service_name
        self.feature_schema_version = feature_schema_version
        self.feature_columns = tuple(feature_columns)
        self.entity_join_key = entity_join_key
        if not self.feature_columns or len(set(self.feature_columns)) != len(self.feature_columns):
            raise ValueError("feature_columns must be non-empty and unique")

    @staticmethod
    def _resolve_name(payload: Mapping[str, Sequence[Any]], feature: str) -> str | None:
        matches = [
            name
            for name in payload
            if name == feature or name.endswith(f":{feature}") or name.endswith(f"__{feature}")
        ]
        if len(matches) > 1:
            raise FeatureContractViolation(
                f"online feature name is ambiguous for {feature}: {sorted(matches)}"
            )
        return matches[0] if matches else None

    def retrieve(
        self, *, entity_id: int | str, evaluation_timestamp: datetime | None = None
    ) -> RetrievedFeatureVector:
        payload = self.store.online_features(
            OnlineFeatureRequest(
                entity_rows=({self.entity_join_key: entity_id},),
                feature_service_name=self.feature_service_name,
                full_feature_names=True,
                include_event_timestamps=self.freshness is not None,
            )
        )
        epochs: list[int] = []
        if self.freshness is not None and self.entity_join_key not in payload:
            raise FeatureContractViolation("missing online identity")
        if self.entity_join_key in payload and (
            list(payload[self.entity_join_key]) != [entity_id]
            or type(payload[self.entity_join_key][0]) is not type(entity_id)
        ):
            raise FeatureContractViolation("online entity mismatch")
        values: dict[str, float | int | bool] = {}
        for feature in self.feature_columns:
            actual_name = self._resolve_name(payload, feature)
            if actual_name is None:
                raise FeatureContractViolation(f"online feature is missing: {feature}")
            if (
                self.feature_view_name is not None
                and actual_name != f"{self.feature_view_name}__{feature}"
            ):
                raise FeatureContractViolation(f"unexpected online view for {feature}")
            series = list(payload[actual_name])
            if len(series) != 1:
                raise FeatureContractViolation(
                    f"feature {feature} returned {len(series)} rows for one entity"
                )
            value = series[0]
            if value is None:
                raise FeatureContractViolation(f"online feature is null: {feature}")
            if not finite_number(value):
                raise FeatureContractViolation(
                    f"feature {feature} is nonfinite or has unsupported serving type {type(value).__name__}"
                )
            if self.freshness is not None:
                times = payload.get(actual_name + "__ts", ())
                if len(times) != 1 or type(times[0]) is not int or not 0 < times[0] < 253402300800:
                    raise FeatureContractViolation(f"missing or invalid online clock for {feature}")
                epochs.append(times[0])
            values[feature] = value
        if self.freshness is not None:
            self.freshness.verify(epochs, evaluation_timestamp, self._now())
        return RetrievedFeatureVector(
            entity_id=entity_id,
            feature_schema_version=self.feature_schema_version,
            values=values,
        )
