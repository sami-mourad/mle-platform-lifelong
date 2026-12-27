"""Force conflicting publications across repository instances without timing sleeps."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from mle_platform.contracts.synthaml import ModelReleaseManifest, TrainingDatasetManifest
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository as Repository


def manifest(name: str, version: int) -> ModelReleaseManifest:
    return ModelReleaseManifest(
        release_id=name,
        registered_model_name="model",
        model_version=version,
        mlflow_run_id=f"run-{version}",
        mlflow_model_uri=f"models:/model/{version}",
        feature_service_name="service",
        feature_schema_version="v1",
        decision_threshold=0.4,
        training_dataset_manifest=TrainingDatasetManifest(
            dataset_uri="file:///training.parquet",
            row_count=10,
            feature_count=1,
            feature_columns=("a",),
            target_column="target",
            feature_schema_version="v1",
            split_policy="time_ordered",
        ),
    )


@pytest.mark.parametrize("conflict", [False, True])
def test_history_commits_once_after_both_preflights(tmp_path: Path, conflict: bool) -> None:
    gate = Barrier(2, timeout=10)

    class RacingRepository(Repository):
        def preflight(self, item: ModelReleaseManifest) -> bytes:
            payload = super().preflight(item)
            gate.wait()
            return payload

    first = manifest("same", 1)
    other = manifest("same", 2) if conflict else first
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [(m, pool.submit(RacingRepository(tmp_path).publish, m)) for m in (first, other)]
    reader = Repository(tmp_path)
    successful = [m for m, job in jobs if job.exception() is None]
    assert len(successful) == (1 if conflict else 2)
    assert reader.load_active() == reader.load_release("same") == successful[0]
    for item, job in jobs:
        if item == successful[0]:
            assert job.result() == reader.active
        else:
            with pytest.raises(ValueError, match="different content"):
                job.result()
    assert not list(tmp_path.rglob("*.tmp"))


def test_pointer_replacements_have_private_staging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = Repository(tmp_path)
    prior = manifest("old", 1)
    reader.publish(prior)
    candidates = (manifest("a", 2), manifest("b", 3))
    # Stop both writers just before replacing the active pointer.
    gate = Barrier(3, timeout=10)
    replace = os.replace

    def before_replace(source: str, destination: str, **kwargs: Any) -> None:
        if Path(destination).name == reader.active.name:
            gate.wait()
            gate.wait()
        replace(source, destination, **kwargs)

    monkeypatch.setattr(os, "replace", before_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(Repository(tmp_path).publish, m) for m in candidates]
        gate.wait()
        try:
            assert reader.load_active() == prior
            for item in candidates:
                assert reader.load_release(item.release_id) == item
        finally:
            gate.wait()
        assert all(job.result() == reader.active for job in jobs)
    assert reader.load_active() in candidates
    assert not list(tmp_path.rglob("*.tmp"))


def test_interrupted_pointer_is_retryable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = Repository(tmp_path)
    old, new = manifest("old", 1), manifest("new", 2)
    repo.publish(old)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("interrupted replacement")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        with pytest.raises(OSError, match="interrupted"):
            repo.publish(new)
    assert repo.load_active() == old and repo.load_release("new") == new
    assert not list(tmp_path.rglob("*.tmp"))
    repo.publish(new)
    assert repo.load_active() == new


@pytest.mark.parametrize("where", ["pointer", "history", "manifest"])
def test_never_follows_links_even_to_matching_bytes(tmp_path: Path, where: str) -> None:
    repo = Repository(tmp_path / "releases")
    item = manifest("r1", 1)
    repo.publish(item)
    path = {"pointer": repo.active, "history": repo.history, "manifest": repo.history / "r1.json"}[
        where
    ]
    outside = path.rename(tmp_path / "outside")
    path.symlink_to(outside)
    with pytest.raises(ValueError):
        repo.load_active()
    if where != "pointer":
        with pytest.raises(ValueError):
            repo.load_release("r1")
        with pytest.raises(ValueError):
            repo.publish(item)


def test_no_write_through_legacy_temporary_links(tmp_path: Path) -> None:
    repo = Repository(tmp_path / "releases")
    outside = tmp_path / "outside"
    outside.write_bytes(b"unchanged")
    for link in (repo.history / "r1.json.tmp", repo.active.with_suffix(".json.tmp")):
        link.symlink_to(outside)
    item = manifest("r1", 1)
    repo.publish(item)
    assert outside.read_bytes() == b"unchanged"
    assert repo.load_active() == item
