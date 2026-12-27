from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from mle_platform.contracts.synthaml import ModelReleaseManifest, TrainingDatasetManifest
from mle_platform.projects.synthaml.serving import SynthAMLServingApplication
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.serving.contracts import ScoreRequest, ServingStatus
from mle_platform.serving.feature_retrieval import FeatureRetrievalService
from mle_platform.serving.prediction_log import JsonlPredictionLog


class FakeStore:
    def historical_features(self, request):
        raise NotImplementedError

    def materialize(self, **kwargs):
        return None

    def online_features(self, request):
        return {"view:a": [1.0], "view:b": [2.0]}


class FakeRuntime:
    def predict_probability(self, *, manifest, feature_values):
        assert feature_values == {"a": 1.0, "b": 2.0}
        return 0.8


def release() -> ModelReleaseManifest:
    return ModelReleaseManifest(
        release_id="r1",
        registered_model_name="model",
        model_version=1,
        mlflow_run_id="run",
        mlflow_model_uri="models:/model/1",
        feature_service_name="service",
        feature_schema_version="temporal_feature_schema_v3_1",
        decision_threshold=0.6,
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


def test_scored_response_and_prediction_trace(tmp_path: Path) -> None:
    manifests = AtomicReleaseManifestRepository(tmp_path / "releases")
    manifests.publish(release())
    log = JsonlPredictionLog(tmp_path / "predictions.jsonl")
    application = SynthAMLServingApplication(
        manifests=manifests,
        features=FeatureRetrievalService(
            store=FakeStore(),
            feature_service_name="service",
            feature_schema_version="temporal_feature_schema_v3_1",
            feature_columns=("a", "b"),
        ),
        runtime=FakeRuntime(),
        prediction_log=log,
    )
    response = application.score(
        ScoreRequest(
            entity_id=7,
            evaluation_timestamp=datetime(2025, 1, 1, tzinfo=UTC),
        )
    )
    assert response.status is ServingStatus.SCORED
    assert response.predicted_positive is True
    events = log.read_all()
    assert len(events) == 1
    assert events[0].release_id == "r1"


def test_missing_feature_routes_to_explicit_manual_review(tmp_path: Path) -> None:
    manifests = AtomicReleaseManifestRepository(tmp_path / "releases")
    manifests.publish(release())

    class MissingStore(FakeStore):
        def online_features(self, request):
            return {"view:a": [1.0]}

    application = SynthAMLServingApplication(
        manifests=manifests,
        features=FeatureRetrievalService(
            store=MissingStore(),
            feature_service_name="service",
            feature_schema_version="temporal_feature_schema_v3_1",
            feature_columns=("a", "b"),
        ),
        runtime=FakeRuntime(),
        prediction_log=JsonlPredictionLog(tmp_path / "predictions.jsonl"),
    )
    response = application.score(
        ScoreRequest(
            entity_id=7,
            evaluation_timestamp=datetime(2025, 1, 1, tzinfo=UTC),
        )
    )
    assert response.status is ServingStatus.MANUAL_REVIEW
    assert "missing" in response.reason


def test_overlapping_reload_keeps_pinned_model(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from types import SimpleNamespace

    from mle_platform.serving.bentoml_runtime import BentoMLReleaseRuntime

    class Adapter:
        def import_release(self, manifest):
            return SimpleNamespace(tag=manifest.model_version)

        def load_model(self, imported):
            return imported.tag

        def predict_probability(self, model, frame):
            return [model / 10]

    runtime = object.__new__(BentoMLReleaseRuntime)
    runtime.adapter = Adapter()
    runtime._lock = Lock()
    runtime._identity = None
    original = runtime.load
    entered, resume = Event(), Event()

    def overlap(manifest):
        pinned = original(manifest)
        if manifest.model_version == 1:
            entered.set()
            assert resume.wait(5)
        return pinned

    monkeypatch.setattr(runtime, "load", overlap)
    first = release()
    second = first.model_copy(update={"model_version": 2, "release_id": "r2"})

    def predict(manifest):
        return runtime.predict_probability(manifest=manifest, feature_values={"a": 1.0, "b": 2.0})

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(predict, first)
        assert entered.wait(5)
        try:
            assert predict(second) == 0.2
        finally:
            resume.set()
        assert pending.result() == 0.1


def test_stable_case_and_strict_clock():
    import pytest

    first = ScoreRequest(entity_id=7, evaluation_timestamp="2025-01-01T00:00:00Z")
    other = ScoreRequest(entity_id=7, evaluation_timestamp="2025-01-01T01:00:00+01:00")
    assert first.case_id == other.case_id
    for bad in [True, 123456.0, "2025-01-01T00:00:00+02:60"]:
        with pytest.raises(ValueError):
            ScoreRequest(entity_id=7, evaluation_timestamp=bad)
    with pytest.raises(ValueError):
        ScoreRequest(entity_id=True, evaluation_timestamp=first.evaluation_timestamp)


def test_receipt_failure_never_returns_score(tmp_path, monkeypatch):
    import pytest

    manifests = AtomicReleaseManifestRepository(tmp_path / "releases")
    manifests.publish(release())
    log = JsonlPredictionLog(tmp_path / "predictions.jsonl")
    app = SynthAMLServingApplication(
        manifests=manifests,
        features=FeatureRetrievalService(
            store=FakeStore(),
            feature_service_name="service",
            feature_schema_version="temporal_feature_schema_v3_1",
            feature_columns=("a", "b"),
        ),
        runtime=FakeRuntime(),
        prediction_log=log,
    )

    def fail(event):
        raise OSError("disk full")

    monkeypatch.setattr(log, "append", fail)
    with pytest.raises(OSError, match="disk full"):
        app.score(ScoreRequest(entity_id=7, evaluation_timestamp=datetime(2025, 1, 1, tzinfo=UTC)))


def test_online_route_checks_every_feature_and_wall_clock(tmp_path):
    from datetime import timedelta

    from mle_platform.serving.feature_retrieval import OnlineFreshness

    fixed = datetime(2025, 1, 1, tzinfo=UTC)
    stamp = int(fixed.timestamp())
    latest = fixed
    valid = {
        "AlertID": [7],
        "view:a": [1.0],
        "view:b": [2.0],
        "view:a__ts": [stamp],
        "view:b__ts": [stamp],
    }
    current = dict(valid)

    class Online(FakeStore):
        def online_features(self, request):
            assert request.include_event_timestamps
            return dict(current)

    manifests = AtomicReleaseManifestRepository(tmp_path / "releases")
    manifests.publish(release())
    log = JsonlPredictionLog(tmp_path / "predictions.jsonl")
    application = SynthAMLServingApplication(
        manifests=manifests,
        features=FeatureRetrievalService(
            store=Online(),
            feature_service_name="service",
            feature_schema_version="temporal_feature_schema_v3_1",
            feature_columns=("a", "b"),
            freshness=OnlineFreshness(),
            now=lambda: latest,
        ),
        runtime=FakeRuntime(),
        prediction_log=log,
    )

    def request(at):
        return application.score(ScoreRequest(entity_id=7, evaluation_timestamp=at))

    assert request(fixed).status is ServingStatus.SCORED
    for val in ([], [None], [True], [stamp + 1], [stamp - 1], [stamp, stamp], ["1234"], [10**30]):
        current["view:b__ts"] = val
        assert request(fixed).status is ServingStatus.MANUAL_REVIEW
    current = dict(valid)
    del current["AlertID"]
    assert request(fixed).status is ServingStatus.MANUAL_REVIEW
    current = dict(valid)
    for t in (fixed - timedelta(microseconds=1), fixed + timedelta(seconds=1)):
        assert request(t).status is ServingStatus.MANUAL_REVIEW
    latest = fixed + timedelta(seconds=300)
    assert request(latest).status is ServingStatus.SCORED
    latest += timedelta(microseconds=1)
    for t in (fixed, latest):
        result = request(t)
        assert result.status is ServingStatus.MANUAL_REVIEW and result.fraud_probability is None
    assert len(log.read_all()) == 2
    assert len(log.path.with_suffix(".referrals.jsonl").read_text().splitlines()) == 13


def test_same_column_from_different_view_is_refused():
    import pytest

    from mle_platform.serving.feature_retrieval import FeatureContractViolation

    class OtherView(FakeStore):
        def online_features(self, request):
            return {"other__a": [1.0]}

    features = FeatureRetrievalService(
        store=OtherView(),
        feature_service_name="service",
        feature_view_name="expected",
        feature_schema_version="temporal_feature_schema_v3_1",
        feature_columns=("a",),
    )
    with pytest.raises(FeatureContractViolation, match="unexpected online view"):
        features.retrieve(entity_id=7)
