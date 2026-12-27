from __future__ import annotations

from pathlib import Path

import pytest

from mle_platform.contracts.synthaml import ModelReleaseManifest, TrainingDatasetManifest
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.release.rollback import ReleaseController


def manifest(release_id: str, version: int) -> ModelReleaseManifest:
    return ModelReleaseManifest(
        release_id=release_id,
        registered_model_name="model",
        model_version=version,
        mlflow_run_id=f"run-{version}",
        mlflow_model_uri=f"models:/model/{version}",
        feature_service_name="service",
        feature_schema_version="temporal_feature_schema_v3_1",
        decision_threshold=0.4,
        training_dataset_manifest=TrainingDatasetManifest(
            dataset_uri="file:///training.parquet",
            row_count=10,
            feature_count=2,
            feature_columns=("a", "b"),
            target_column="target",
            feature_schema_version="temporal_feature_schema_v3_1",
            split_policy="time_ordered",
        ),
    )


class Registry:
    def __init__(self) -> None:
        self.alias_versions: list[int] = []
        self.current = None

    def alias_version(self, **kwargs):
        return self.current

    def clear_alias(self, **kwargs):
        self.current = None

    def set_alias(self, *, model_name: str, alias: str, model_version: int) -> None:
        assert model_name == "model"
        assert alias == "champion"
        self.alias_versions.append(model_version)
        self.current = model_version

    def train_register_release(self, **kwargs):
        raise NotImplementedError

    def load_model(self, **kwargs):
        raise NotImplementedError


class FailingPublishRepository(AtomicReleaseManifestRepository):
    def _publish_locked(self, release):
        if release.release_id == "r2":
            raise OSError("simulated pointer failure")
        return super()._publish_locked(release)


def test_activation_compensates_alias_when_pointer_publish_fails(tmp_path: Path) -> None:
    registry = Registry()
    manifests = FailingPublishRepository(tmp_path)
    controller = ReleaseController(registry=registry, manifests=manifests)
    controller.activate(manifest("r1", 1))

    with pytest.raises(OSError, match="pointer failure"):
        controller.activate(manifest("r2", 2))

    assert registry.alias_versions == [1, 2, 1]
    assert manifests.load_active().release_id == "r1"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf"), True, None])
def test_invalid_evidence_never_moves_alias_or_head(tmp_path, bad):
    registry = Registry()
    manifests = AtomicReleaseManifestRepository(tmp_path)
    controller = ReleaseController(registry=registry, manifests=manifests)
    controller.activate(manifest("r1", 1))
    invalid = manifest("r2", 2).model_copy(update={"metrics": {"brier": bad}})
    with pytest.raises(ValueError):
        controller.activate(invalid)
    assert registry.alias_versions == [1]
    assert manifests.load_active().release_id == "r1"
    assert not (manifests.history / "r2.json").exists()


@pytest.mark.parametrize(("previous", "after"), [(False, False), (True, False), (True, True)])
def test_interruption_fences_serving_and_recovery_follows_pointer(tmp_path, previous, after):
    class Interrupted(AtomicReleaseManifestRepository):
        def _publish_locked(self, release):
            if release.release_id != "r2":
                return super()._publish_locked(release)
            if after:
                super()._publish_locked(release)
            raise SystemExit("lost process")

    reg = Registry()
    repo = Interrupted(tmp_path)
    controller = ReleaseController(registry=reg, manifests=repo)
    if previous:
        controller.activate(manifest("r1", 1))
    with pytest.raises(SystemExit):
        controller.activate(manifest("r2", 2))
    assert reg.current == 2
    clean = AtomicReleaseManifestRepository(tmp_path)
    with pytest.raises(RuntimeError, match="recovery"):
        clean.load_active()
    with pytest.raises(RuntimeError, match="recovery"):
        clean.publish(manifest("r3", 3))
    restarted = ReleaseController(registry=reg, manifests=clean)
    expected = 2 if after else (1 if previous else None)
    head = restarted.recover()
    assert (head.model_version if head else None) == reg.current == expected
    writes = list(reg.alias_versions)
    assert restarted.recover() == head and writes == reg.alias_versions
    if after:
        assert restarted.rollback(release_id="r1").model_version == reg.current == 1
        assert clean.load_release("r2").model_version == 2


def test_unexpected_external_version_does_not_get_overwritten(tmp_path):
    reg = Registry()
    repo = AtomicReleaseManifestRepository(tmp_path)
    controller = ReleaseController(registry=reg, manifests=repo)
    controller.activate(manifest("r1", 1))
    reg.current = 9
    with pytest.raises(RuntimeError, match="unmanaged"):
        controller.activate(manifest("r2", 2))
    assert reg.current == 9 and reg.alias_versions == [1]


def test_failed_compensation_keeps_admission_closed(tmp_path, monkeypatch):
    reg = Registry()
    repo = FailingPublishRepository(tmp_path)
    controller = ReleaseController(registry=reg, manifests=repo)
    controller.activate(manifest("r1", 1))
    original = reg.set_alias

    def broken(**kw):
        if kw["model_version"] == 1:
            raise TimeoutError
        original(**kw)

    with monkeypatch.context() as patch:
        patch.setattr(reg, "set_alias", broken)
        with pytest.raises(TimeoutError):
            controller.activate(manifest("r2", 2))
    with pytest.raises(RuntimeError, match="recovery"):
        repo.load_active()
    assert controller.recover().model_version == reg.current == 1


def test_lost_pointer_cannot_make_failed_history_rollback_eligible(tmp_path, monkeypatch):
    import os

    repo = AtomicReleaseManifestRepository(tmp_path)
    reg = Registry()
    controller = ReleaseController(registry=reg, manifests=repo)
    controller.activate(manifest("r1", 1))
    with pytest.raises(RuntimeError, match="managed"):
        repo.publish(manifest("r2", 2))

    def failed(*args, **kwargs):
        raise OSError("publish fault")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", failed)
        with pytest.raises(OSError, match="publish fault"):
            controller.activate(manifest("r2", 2))
    assert repo.load_release("r2").model_version == 2
    with pytest.raises(ValueError, match="never confirmed"):
        controller.rollback(release_id="r2")
    with repo.writer(), pytest.raises(RuntimeError, match="progress"):
        repo.load_active()
    assert repo.load_active().model_version == reg.current == 1


@pytest.mark.parametrize("uri", ["models:/model/99", "models:/other/2", "models:/model@champion"])
def test_mismatched_registry_uri_never_moves_alias(tmp_path, uri):
    reg = Registry()
    repo = AtomicReleaseManifestRepository(tmp_path)
    controller = ReleaseController(registry=reg, manifests=repo)
    controller.activate(manifest("r1", 1))
    invalid = manifest("r2", 2).model_copy(update={"mlflow_model_uri": uri})
    with pytest.raises(ValueError, match="URI"):
        controller.activate(invalid)
    assert reg.alias_versions == [1]
    assert repo.load_active().model_version == 1 and repo.transition() is None
