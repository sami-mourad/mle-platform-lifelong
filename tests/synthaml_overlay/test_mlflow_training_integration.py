from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from mle_platform.contracts.synthaml import ModelReleaseManifest
from mle_platform.projects.synthaml import (
    SynthAMLFeatureContract,
    SynthAMLTrainingService,
)
from mle_platform.registry.mlflow import MLflowRegistryAdapter, MLflowReleaseRegistry
from mle_platform.release.promotion_policy import (
    MetricRequirement,
    PromotionPolicy,
)
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.release.rollback import ReleaseController

pytest.importorskip("mlflow")
pytest.importorskip("sklearn")

pytestmark = pytest.mark.integration


def table() -> pd.DataFrame:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    rows: list[dict[str, object]] = []
    for index in range(60):
        feature_a = float(index % 7)
        feature_b = float((index % 5) - 2)
        rows.append(
            {
                "AlertID": index,
                "evaluation_timestamp": start + timedelta(hours=index),
                "label_available_timestamp": start + timedelta(hours=index + 1),
                "a": feature_a,
                "b": feature_b,
                "target": int(feature_a > 4 or feature_b > 1),
            }
        )
    return pd.DataFrame(rows)


def test_candidate_retry_cannot_replace_an_active_release(tmp_path: Path, monkeypatch) -> None:
    from mlflow.tracking import MlflowClient

    writes = []
    original = MlflowClient.set_registered_model_alias

    def record(client, name, alias, version):
        writes.append((name, alias, int(version)))
        return original(client, name, alias, version)

    monkeypatch.setattr(MlflowClient, "set_registered_model_alias", record)
    contract = SynthAMLFeatureContract(
        contract_version="v1",
        temporal_package_version="3.1.1",
        feature_schema_version="temporal_feature_schema_v3_1",
        feature_service_name="service",
        feature_view_name="view",
        entity_name="entity",
        entity_join_key="AlertID",
        event_timestamp_column="evaluation_timestamp",
        feature_columns=("a", "b"),
        feature_dtypes={"a": "FLOAT64", "b": "FLOAT64"},
    )
    registry = MLflowRegistryAdapter(
        tracking_uri=f"sqlite:///{tmp_path / 'mlflow.db'}",
        artifact_root=tmp_path / "artifacts",
        experiment_name="overlay-test",
        registered_model_name="overlay-test-model",
    )
    manifests = AtomicReleaseManifestRepository(tmp_path / "releases")
    service = SynthAMLTrainingService(
        contract=contract,
        registry=registry,
        promotion_policy=PromotionPolicy(
            [
                MetricRequirement("validation_f1", minimum=0.0),
                MetricRequirement("validation_brier_score", maximum=1.0),
            ]
        ),
    )

    def train():
        return service.train_candidate(
            training_table=table(),
            target_column="target",
            output_directory=tmp_path / "training",
            decision_threshold=0.5,
            label_maturity_cutoff=datetime(2025, 2, 1, tzinfo=UTC),
        )

    result, decision = train()
    assert decision.approved
    assert writes == []
    assert not manifests.active.exists()

    # Explicit test operator action. Never pass this registry or controller to the trainer.
    releases = MLflowReleaseRegistry(tracking_uri=f"sqlite:///{tmp_path / 'mlflow.db'}")
    controller = ReleaseController(registry=releases, manifests=manifests)
    release = ModelReleaseManifest.model_validate_json(result.release_manifest_path.read_bytes())
    controller.activate(release)
    before = manifests.active.read_bytes()
    candidate_bytes = result.release_manifest_path.read_bytes()
    retry, decision = train()
    assert result.release_manifest_path != retry.release_manifest_path
    assert result.release_manifest_path.read_bytes() == candidate_bytes
    assert decision.approved and retry.release_manifest.release_id != release.release_id
    assert manifests.active.read_bytes() == before
    assert writes == [("overlay-test-model", "champion", release.model_version)]
    assert (
        releases.model_version(model_name="overlay-test-model", alias="champion")
        == release.model_version
    )
