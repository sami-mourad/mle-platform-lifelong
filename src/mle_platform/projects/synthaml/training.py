"""SynthAML training workflow composed from platform and temporal boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pandas as pd

from mle_platform.registry.interface import CandidateRegistryPort
from mle_platform.release.promotion_policy import PromotionDecision, PromotionPolicy

from .feature_contract import SynthAMLFeatureContract


class SynthAMLTrainingService:
    def __init__(
        self,
        *,
        contract: SynthAMLFeatureContract,
        registry: CandidateRegistryPort,
        promotion_policy: PromotionPolicy,
    ) -> None:
        self.contract = contract
        self.registry = registry
        self.promotion_policy = promotion_policy

    def train_candidate(
        self,
        *,
        training_table: pd.DataFrame,
        target_column: str,
        output_directory: str | Path,
        decision_threshold: float,
        label_maturity_cutoff: datetime,
        label_available_timestamp_column: str = "label_available_timestamp",
        incumbent_metrics: Mapping[str, float] | None = None,
        code_revision: str | None = None,
        run_tags: Mapping[str, str] | None = None,
    ) -> tuple[object, PromotionDecision]:
        # A scheduler retry must preserve the first attempt's evidence.
        attempt = uuid4().hex
        result = self.registry.train_register_release(
            training_table=training_table,
            feature_columns=self.contract.feature_columns,
            target_column=target_column,
            feature_schema_version=self.contract.feature_schema_version,
            feature_service_name=self.contract.feature_service_name,
            output_directory=str(Path(output_directory) / attempt),
            decision_threshold=decision_threshold,
            entity_column=self.contract.entity_join_key,
            evaluation_timestamp_column=self.contract.event_timestamp_column,
            label_available_timestamp_column=label_available_timestamp_column,
            label_maturity_cutoff=label_maturity_cutoff,
            code_revision=code_revision,
            run_tags={**(run_tags or {}), "attempt_id": attempt},
        )
        decision = self.promotion_policy.evaluate(
            candidate_metrics=result.release_manifest.metrics,
            incumbent_metrics=incumbent_metrics,
        )
        return result, decision
