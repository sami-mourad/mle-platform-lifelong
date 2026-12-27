"""Model registry behavior required by release management."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class CandidateRegistryPort(Protocol):
    def train_register_release(
        self,
        *,
        training_table: Any,
        feature_columns: Sequence[str],
        target_column: str,
        feature_schema_version: str,
        feature_service_name: str,
        output_directory: str,
        decision_threshold: float,
        entity_column: str,
        evaluation_timestamp_column: str,
        label_available_timestamp_column: str,
        label_maturity_cutoff: datetime,
        code_revision: str | None = None,
        run_tags: Mapping[str, str] | None = None,
    ) -> Any:
        """Train and register one candidate release."""


@runtime_checkable
class ModelRegistryPort(Protocol):
    """Release-only capability kept out of the training interface."""

    def alias_version(self, *, model_name: str, alias: str) -> int | None:
        """Return None only for a confirmed absent alias on an existing model."""

    def clear_alias(self, *, model_name: str, alias: str) -> None:
        """Undo a first publication whose pointer was never installed."""

    def set_alias(self, *, model_name: str, alias: str, model_version: int) -> None:
        """Move one mutable registry alias to an immutable model version."""

    def load_model(self, *, model_name: str, alias_or_version: str | int) -> Any:
        """Load a model through an explicit alias or version."""
