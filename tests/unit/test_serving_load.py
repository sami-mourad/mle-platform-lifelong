"""Offline controls for benchmark aggregation, trace admission and the Redis adapter."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from mle_platform.contracts.synthaml import SynthAMLFeatureSnapshotContract
from mle_platform.loop.evidence import Record
from mle_platform.serving.feature_retrieval import FeatureRetrievalService, OnlineFreshness


@pytest.fixture
def load(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("serving_load")


def round_trip() -> Record:
    return dict(
        users=2,
        ns=10_000_000,
        rows=[
            dict(
                i=i,
                user=i % 2,
                http_ms=i + 1,
                redis_ns=200_000,
                start_ns=i // 2 * 3_000_000,
                error=False,
                status=200,
            )
            for i in range(4)
        ],
    )


def test_nearest_rank_and_measured_concurrency(load: ModuleType) -> None:
    result = load.summarize(round_trip(), 4)
    assert result["http_ms"] == dict(p50=2, p95=4, p99=4)
    assert result["redis_get_ms"] == dict(p50=0.2, p95=0.2, p99=0.2)
    assert result["requests_per_second"] == 400
    assert result["observed_overlap"] == 2
    assert load.quantiles(list(range(1, 101))) == dict(p50=50, p95=95, p99=99)


@pytest.mark.parametrize(
    "change",
    [
        {"http_ms": float("nan")},
        {"redis_ns": -1},
        {"redis_ns": 2_000_000},
        {"error": True},
        {"status": 503},
        {"i": 1},
        {"start_ns": 10_000_000},
        {"user": 1},
    ],
)
def test_no_silent_filtering(load: ModuleType, change: Record) -> None:
    data = round_trip()
    data["rows"][0].update(change)
    with pytest.raises(ValueError):
        load.summarize(data, 4)


def test_sequential_calls_cannot_prove_concurrency(load: ModuleType) -> None:
    data = round_trip()
    for row, start in zip(data["rows"], [0, 1, 3, 6], strict=True):
        row["start_ns"] = start * 1_000_000
    with pytest.raises(ValueError, match="concurrency"):
        load.summarize(data, 4)


def test_redis_vector_at_fixed_clock(load: ModuleType) -> None:
    api = import_module("serving_load_api")
    at = datetime(2025, 2, 1, tzinfo=UTC)
    stamp = at - timedelta(minutes=5)
    row = SynthAMLFeatureSnapshotContract(
        sample_id="4",
        entity_id=4,
        evaluation_timestamp=at,
        feature_schema_version="v1",
        event_anchor_timestamp=stamp,
        created_timestamp=stamp,
        feature_service_name="view",
        features={"x": 2.0},
    )

    def fetch(item: bytes | None) -> Record:
        port = api.RedisSnapshots(SimpleNamespace(get=lambda name: item), at, "v1")
        service = FeatureRetrievalService(
            store=port,
            feature_service_name="view",
            feature_schema_version="v1",
            feature_columns=("x",),
            freshness=OnlineFreshness(),
            now=lambda: at,
        )
        return service.retrieve(entity_id=4, evaluation_timestamp=at).values

    assert fetch(row.model_dump_json().encode()) == {"x": 2.0}
    with pytest.raises(ValueError, match="missing"):
        fetch(None)
    for update in (
        {"created_timestamp": at + timedelta(seconds=1)},
        {"entity_id": 5},
        {"event_anchor_timestamp": stamp - timedelta(microseconds=1)},
        {"feature_service_name": "other"},
        {"feature_schema_version": "bad"},
        {"evaluation_timestamp": stamp},
        {"created_timestamp": None},
    ):
        with pytest.raises(ValueError):
            fetch(row.model_copy(update=update).model_dump_json().encode())


def test_swapping_receipt_ids_between_entities_is_detected(
    load: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mle_platform.contracts.synthaml import PredictionTraceContract
    from mle_platform.serving.prediction_log import JsonlPredictionLog

    monkeypatch.setattr(load, "NEGATIVE", ())
    (tmp_path / "trace.referrals.jsonl").write_text("")
    rows = [{"x": 1.0}, {"x": 2.0}]
    reference = dict(release="test", probabilities=[0.1, 0.7])
    log = JsonlPredictionLog(tmp_path / "trace.jsonl")
    for index, values in enumerate(rows):
        log.append(
            PredictionTraceContract(
                sample_id=str(index),
                entity_id=index,
                evaluation_timestamp=load.AS_OF,
                prediction_timestamp=load.AS_OF,
                release_id="test",
                model_version=1,
                feature_schema_version="v1",
                fraud_probability=reference["probabilities"][index],
                decision_threshold=0.5,
                decision=index == 1,
                feature_values=values,
            )
        )
    events = [dict(i=0, id="0"), dict(i=1, id="1")]
    report = dict(rounds=[dict(rows=events)])
    load.audit(tmp_path, report, set(), rows, reference)
    events[0]["id"], events[1]["id"] = "1", "0"
    with pytest.raises(ValueError, match="trace mismatch"):
        load.audit(tmp_path, report, set(), rows, reference)
    events[1]["id"] = "1"
    with pytest.raises(ValueError, match="lost or duplicated"):
        load.audit(tmp_path, report, set(), rows, reference)
