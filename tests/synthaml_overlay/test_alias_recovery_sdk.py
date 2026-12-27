"""Exercise real MLflow aliases and a cold restart using only this repository."""

from pathlib import Path

import pytest

from mle_platform.contracts.synthaml import ModelReleaseManifest, TrainingDatasetManifest
from mle_platform.registry.mlflow import MLflowReleaseRegistry
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.release.rollback import ReleaseController

pytestmark = pytest.mark.integration


def test_process_exit_around_pointer_with_sqlite_mlflow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mlflow")
    uri = f"sqlite:///{tmp_path / 'registry.db'}"
    monkeypatch.setenv("MLFLOW_TRACKING_URI", uri)
    registry = MLflowReleaseRegistry(tracking_uri=uri)
    registry.client.create_registered_model("probe")
    rows = []
    for v in (1, 2):
        version = registry.client.create_model_version("probe", source=(tmp_path / str(v)).as_uri())
        assert int(version.version) == v
        rows.append(
            ModelReleaseManifest(
                release_id=f"r{v}",
                registered_model_name="probe",
                model_version=v,
                mlflow_run_id=f"synthetic-{v}",
                mlflow_model_uri=f"models:/probe/{v}",
                feature_service_name="fixture",
                feature_schema_version="v1",
                decision_threshold=0.5,
                training_dataset_manifest=TrainingDatasetManifest(
                    dataset_uri="file:///fixture",
                    row_count=10,
                    feature_count=1,
                    feature_columns=("a",),
                    target_column="y",
                    feature_schema_version="v1",
                    split_policy="time_ordered",
                ),
            )
        )

    class Exit(AtomicReleaseManifestRepository):
        def _publish_locked(self, manifest):
            if manifest.model_version == 2:
                super()._publish_locked(manifest)
            raise SystemExit("fault")

    root = tmp_path / "pointer"
    for v in (1, 2):
        with pytest.raises(SystemExit):
            ReleaseController(registry=registry, manifests=Exit(root)).activate(rows[v - 1])
        observed = AtomicReleaseManifestRepository(root)
        with pytest.raises(RuntimeError, match="recovery"):
            observed.load_active()
        fresh = MLflowReleaseRegistry(tracking_uri=uri)
        driver = ReleaseController(registry=fresh, manifests=observed)
        assert fresh.alias_version(model_name="probe", alias="champion") == v
        active = driver.recover()
        if v == 1:
            assert active is None
            assert fresh.alias_version(model_name="probe", alias="champion") is None
            driver.activate(rows[0])
        else:
            assert active == rows[1]
            assert driver.rollback(release_id="r1") == rows[0]
        assert driver.recover() == rows[0]
        assert fresh.alias_version(model_name="probe", alias="champion") == 1
