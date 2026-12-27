"""One local BentoML worker, private MLflow version, online Redis GET per score."""

from __future__ import annotations

import os
import time
from contextvars import ContextVar
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import Any

from mle_platform.contracts.synthaml import SynthAMLFeatureSnapshotContract
from mle_platform.feature_store.interface import HistoricalFeatureRequest, OnlineFeatureRequest
from mle_platform.loop.evidence import Record, require
from mle_platform.projects.synthaml.serving import SynthAMLServingApplication
from mle_platform.release.release_manifest import AtomicReleaseManifestRepository
from mle_platform.serving.bentoml_runtime import BentoMLReleaseRuntime
from mle_platform.serving.contracts import ScoreRequest
from mle_platform.serving.feature_retrieval import FeatureRetrievalService, OnlineFreshness
from mle_platform.serving.prediction_log import JsonlPredictionLog

GET_NS: ContextVar[int] = ContextVar("get_ns", default=0)


class RedisSnapshots:
    """Read-only view of a single frozen evaluation instant."""

    def __init__(self, client: Any, as_of: datetime, schema: str) -> None:
        self.client, self.as_of, self.schema = client, as_of, schema

    def online_features(self, request: OnlineFeatureRequest) -> dict[str, list[Any]]:
        (entity,) = request.entity_rows
        key = entity["AlertID"]
        start = time.perf_counter_ns()
        raw = self.client.get(f"alert:{key}")
        GET_NS.set(time.perf_counter_ns() - start)
        require(raw is not None, "missing snapshot")
        row = SynthAMLFeatureSnapshotContract.model_validate_json(raw)
        require(
            row.entity_id == key
            and row.feature_schema_version == self.schema
            and row.feature_service_name == request.feature_service_name
            and row.evaluation_timestamp == self.as_of,
            "unmatched snapshot",
        )
        stamp = row.created_timestamp
        anchor = row.event_anchor_timestamp
        if anchor is None or stamp is None or not anchor <= stamp <= self.as_of:
            raise ValueError("invalid snapshot times")
        result: dict[str, list[Any]] = {"AlertID": [key]}
        for name, value in row.features.items():
            result[name] = [value]
            if request.include_event_timestamps:
                result[name + "__ts"] = [int(anchor.timestamp())]
        return result

    def historical_features(self, request: HistoricalFeatureRequest) -> Any:
        raise NotImplementedError("online only")

    def materialize(self, **kwargs: Any) -> None:
        raise NotImplementedError("read only")


class AlertService:
    def __init__(self) -> None:
        root = Path(os.environ["LOAD_ROOT"])
        self.as_of = datetime.fromisoformat(os.environ["LOAD_AS_OF"])
        manifests = AtomicReleaseManifestRepository(root / "private")
        manifest = manifests.load_active()
        redis = import_module("redis").Redis(
            host="127.0.0.1",
            port=int(os.environ["LOAD_REDIS_PORT"]),
            username="reader",
            password=os.environ["LOAD_REDIS_PASSWORD"],
            socket_timeout=3,
        )
        self.app = SynthAMLServingApplication(
            manifests=manifests,
            features=FeatureRetrievalService(
                store=RedisSnapshots(redis, self.as_of, manifest.feature_schema_version),
                freshness=OnlineFreshness(max_age_seconds=300),
                now=lambda: self.as_of,
                feature_service_name=manifest.feature_service_name,
                feature_schema_version=manifest.feature_schema_version,
                feature_columns=manifest.training_dataset_manifest.feature_columns,
            ),
            runtime=BentoMLReleaseRuntime(),
            prediction_log=JsonlPredictionLog(root / "trace.jsonl"),
        )

    def predict(self, entity_id: int) -> Record:
        token = GET_NS.set(0)
        try:
            result = self.app.score(
                ScoreRequest(entity_id=entity_id, evaluation_timestamp=self.as_of)
            )
            # Keep exception details and raw vectors inside the private directory.
            return dict(
                id=result.request_id,
                entity=result.entity_id,
                status=result.status.value,
                release=result.release_id,
                p=result.fraud_probability,
                decision=result.predicted_positive,
                redis_ns=GET_NS.get(),
            )
        finally:
            GET_NS.reset(token)


# Register only in the isolated serving process. Unit tests need no BentoML installation.
if "LOAD_ROOT" in os.environ:
    bento = import_module("bentoml")

    class Benchmark(AlertService):
        predict = bento.api(AlertService.predict)

    service = bento.service(workers=1, threads=8)(Benchmark)
