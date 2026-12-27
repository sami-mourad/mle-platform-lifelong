"""MLflow implementation of the platform registry seam."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any


class MLflowRegistryAdapter:
    """Own tracking configuration while reusing Repository 1's proven trainer."""

    def __init__(
        self,
        *,
        tracking_uri: str,
        artifact_root: str | Path,
        experiment_name: str,
        registered_model_name: str,
    ) -> None:
        try:
            from temporal_mle.platform_integration import MLflowLocalRegistryTrainer
        except ImportError as error:
            raise RuntimeError(
                "Repository 1 (temporal-mle) is required for the MLflow training slice."
            ) from error
        self.model_name = registered_model_name
        self._trainer = MLflowLocalRegistryTrainer(
            tracking_uri=tracking_uri,
            artifact_root=artifact_root,
            experiment_name=experiment_name,
            registered_model_name=registered_model_name,
        )

    def train_register_release(
        self,
        *,
        training_table: Any,
        feature_columns: Sequence[str],
        target_column: str,
        feature_schema_version: str,
        feature_service_name: str,
        output_directory: str,
        decision_threshold: float = 0.5,
        entity_column: str = "AlertID",
        evaluation_timestamp_column: str = "evaluation_timestamp",
        label_available_timestamp_column: str = "label_available_timestamp",
        label_maturity_cutoff: datetime,
        code_revision: str | None = None,
        run_tags: Mapping[str, str] | None = None,
    ) -> Any:
        return self._trainer.train_register_release(
            training_table=training_table,
            feature_columns=feature_columns,
            target_column=target_column,
            feature_schema_version=feature_schema_version,
            feature_service_name=feature_service_name,
            output_directory=output_directory,
            decision_threshold=decision_threshold,
            entity_column=entity_column,
            evaluation_timestamp_column=evaluation_timestamp_column,
            label_available_timestamp_column=label_available_timestamp_column,
            label_maturity_cutoff=label_maturity_cutoff,
            code_revision=code_revision,
            run_tags=run_tags,
        )


class MLflowReleaseRegistry:
    """Explicit registry control for the legacy release controller only."""

    def __init__(self, *, tracking_uri: str) -> None:
        from mlflow.tracking import MlflowClient

        self.client = MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)

    def alias_version(self, *, model_name: str, alias: str) -> int | None:
        versions = self.client.get_registered_model(model_name).aliases
        return int(versions[alias]) if alias in versions else None

    def clear_alias(self, *, model_name: str, alias: str) -> None:
        self.client.delete_registered_model_alias(model_name, alias)

    def set_alias(self, *, model_name: str, alias: str, model_version: int) -> None:
        self.client.set_registered_model_alias(model_name, alias, str(model_version))

    def load_model(self, *, model_name: str, alias_or_version: str | int) -> Any:
        import mlflow.pyfunc

        if isinstance(alias_or_version, int) or str(alias_or_version).isdigit():
            uri = f"models:/{model_name}/{alias_or_version}"
        else:
            uri = f"models:/{model_name}@{alias_or_version}"
        return mlflow.pyfunc.load_model(uri)

    def model_version(self, *, model_name: str, alias: str) -> int:
        return int(self.client.get_model_version_by_alias(model_name, alias).version)
