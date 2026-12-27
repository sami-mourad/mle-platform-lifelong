"""Transport-neutral serving request and response contracts."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator

from mle_platform.contracts.synthaml import Clock


class ServingStatus(StrEnum):
    SCORED = "scored"
    MANUAL_REVIEW = "manual_review"


class ScoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entity_id: StrictInt | str
    evaluation_timestamp: Clock
    expected_feature_schema_version: str | None = None

    @field_validator("evaluation_timestamp")
    @classmethod
    def no_future_evaluation(cls, value: datetime) -> datetime:
        if value > datetime.now(UTC):
            raise ValueError("evaluation_timestamp cannot be in the future")
        return value

    @property
    def case_id(self) -> str:
        # SynthAML grain is one entity at one evaluation instant.
        grain = [self.entity_id, self.evaluation_timestamp.astimezone(UTC).isoformat()]
        return hashlib.sha256(json.dumps(grain).encode()).hexdigest()

    @field_validator("entity_id")
    @classmethod
    def require_entity(cls, value: int | str) -> int | str:
        if isinstance(value, str) and not value.strip():
            raise ValueError("empty entity")
        return value


class ScoreResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str | None = None
    request_id: str = Field(min_length=1)
    entity_id: StrictInt | str
    evaluation_timestamp: Clock
    prediction_timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: ServingStatus
    release_id: str | None = None
    model_version: int | None = Field(default=None, ge=1)
    feature_schema_version: str | None = None
    fraud_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    decision_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    predicted_positive: bool | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def validate_status(self) -> ScoreResponse:
        if self.prediction_timestamp < self.evaluation_timestamp:
            raise ValueError("prediction_timestamp cannot precede evaluation_timestamp")
        if self.status is ServingStatus.SCORED:
            probability = self.fraud_probability
            threshold = self.decision_threshold
            predicted_positive = self.predicted_positive
            if (
                self.release_id is None
                or self.model_version is None
                or self.feature_schema_version is None
                or probability is None
                or threshold is None
                or predicted_positive is None
            ):
                raise ValueError("scored responses require complete release and decision identity")
            expected = probability >= threshold
            if predicted_positive is not expected:
                raise ValueError("predicted_positive must match release threshold")
            if self.reason is not None:
                raise ValueError("scored responses cannot include a failure reason")
        elif not self.reason:
            raise ValueError("manual-review responses require a reason")
        return self
