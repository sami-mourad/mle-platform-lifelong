"""Offline admission, timing and collection checks for the optional local surge."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from mle_platform.loop.evidence import Record, digest, encode


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("queue_surge")


def fixture() -> tuple[list[Record], list[str], Record]:
    receipts = [digest(i) for i in range(6)]
    parts = [
        dict(
            provider=digest(["worker", i]),
            receipt=r,
            start=1 + 10 * (i // 2),
            stop=11 + 10 * (i // 2),
            scores=dict(resolved=i + 1, pending=1, brier=i / 10),
        )
        for i, r in enumerate(receipts)
    ]
    return parts, receipts, dict(resolved=21, pending=6, brier=7 / 21)


def test_half_open_service_and_weighted_loss(queue: ModuleType) -> None:
    parts, receipts, report = fixture()
    proof = queue.summary(parts, receipts, report)
    assert proof["max_active_steps"] == 2
    assert proof["evaluation"]["brier"] == pytest.approx(7 / 21)


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("start", 10, "limit"),
        ("stop", 21, "interval"),
        ("provider", digest(["worker", 1]), "reused worker"),
        ("receipt", digest(1), "duplicate"),
        ("scores", dict(resolved=4, pending=0, brier=0.4), "coverage"),
        ("scores", dict(resolved=5, pending=1, brier=0.42), "Brier"),
    ],
)
def test_invalid_return(queue: ModuleType, field: str, value: object, reason: str) -> None:
    parts, receipts, report = fixture()
    parts[4][field] = value
    with pytest.raises(ValueError, match=reason):
        queue.summary(parts, receipts, report)


def test_request_bound_before_launch(
    queue: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "part_2"
    root.mkdir()
    monkeypatch.setenv("DAGSTER_HOME", str(tmp_path))
    monkeypatch.setenv("LIFELONG_EVALUATOR_2", digest("expected"))
    (root / "request.json").write_bytes(encode({"image": "untrusted"}))
    with pytest.raises(ValueError, match="untrusted evaluation"):
        queue.evaluate(2)


def test_time_sources_distinguish_scheduler_and_service(queue: ModuleType) -> None:
    def event(name: str, ts: int, step: str | None = "part_0") -> SimpleNamespace:
        return SimpleNamespace(
            timestamp=ts, dagster_event=SimpleNamespace(event_type_value=name, step_key=step)
        )

    events = [
        event("PIPELINE_START", 1, None),
        event("STEP_WORKER_STARTING", 4),
        event("STEP_START", 6),
        event("STEP_SUCCESS", 8),
    ]
    part = dict(start=1_000_000, stop=3_000_000, provider="p", receipt="r")
    result = queue.timings(events, [part])[0]
    assert result["queue_ms"] == 3000 and result["launch_ms"] == 2000
    assert result["service_ms"] == 2 and result["completed_ms"] == 7000
    with pytest.raises(ValueError, match="unexpected retry"):
        queue.timings([*events, events[-1]], [part])
    with pytest.raises(ValueError, match="regressed"):
        queue.timings([*events[:-1], event("STEP_SUCCESS", 2)], [part])


def test_failure_requires_matching_dagster_event(queue: ModuleType) -> None:
    def event(kind: str, key: str | None) -> SimpleNamespace:
        return SimpleNamespace(
            timestamp=1, dagster_event=SimpleNamespace(event_type_value=kind, step_key=key)
        )

    events = [
        event("PIPELINE_START", None),
        event("STEP_WORKER_STARTING", "part_0"),
        event("STEP_START", "part_0"),
        event("STEP_FAILURE", "part_0"),
    ]
    failed = dict(start=10, stop=11, provider="worker", receipt=None)
    assert queue.timings(events, [failed])[0]["terminal"] == "STEP_FAILURE"
    with pytest.raises(ValueError, match="wrong terminal"):
        queue.timings(events, [{**failed, "receipt": "success"}])
    with pytest.raises(ValueError, match="wrong terminal"):
        queue.timings([*events, event("STEP_SUCCESS", "part_0")], [failed])


def test_controller_verifies_all_worker_identities_before_accepting_idle(
    queue: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    containers = [digest(["container", i]) for i in range(queue.COUNT)]
    entries = []
    for i, cid in enumerate(containers):
        root = tmp_path / f"part_{i}"
        root.mkdir()
        (root / "provider").write_text(cid)
        entries.append(dict(provider=digest(cid)))

    inspected = []

    def idle(*args: str) -> str:
        assert args[:-1] == ("ps", "-aq", "--no-trunc", "--filter")
        inspected.append(args[-1])
        return ""

    monkeypatch.setattr(queue, "docker", idle)
    queue.verify_idle(tmp_path, entries)
    assert inspected == ["id=" + cid for cid in containers]
    with pytest.raises(ValueError, match="missing worker"):
        queue.verify_idle(tmp_path, entries[:-1])
    monkeypatch.setattr(queue, "docker", lambda *args: containers[0])
    with pytest.raises(ValueError, match="worker remains"):
        queue.verify_idle(tmp_path, entries)
    (tmp_path / "part_0" / "provider").write_text(containers[1])
    with pytest.raises(ValueError, match="unknown worker"):
        queue.verify_idle(tmp_path, entries)


def test_only_expected_missing_partition_can_fail(queue: ModuleType, tmp_path: Path) -> None:
    expected = []
    usage = dict(
        cpu_usec=1021,
        peak_memory_bytes=12345,
        memory_limit_bytes=128 * 1024**2,
        pids_limit=32,
        cpu_quota_usec=50000,
        cpu_period_usec=100000,
    )
    for i in range(queue.COUNT):
        root = tmp_path / f"part_{i}"
        root.mkdir()
        item = dict(evaluation=dict(i=i))
        expected.append(item)
        if i == 0:
            (root / "failure.json").write_bytes(encode(dict(exit=2, receipt=None)))
            continue
        metrics = root / "worker" / queue.worker.METRICS
        metrics.parent.mkdir(parents=True)
        metrics.write_bytes(encode(item))
        (root / "done.json").write_bytes(
            encode(dict(receipt=digest(item), scores=item["evaluation"], resources=usage))
        )

    entries = queue.collect(tmp_path, expected, True)
    assert len(entries) == queue.COUNT and entries[0]["receipt"] is None
    with pytest.raises(ValueError, match="conflicting outcome"):
        queue.collect(tmp_path, expected, False)
    path = tmp_path / "part_1" / "done.json"
    for changes, message in [
        (dict(resources=dict(usage, cpu_quota_usec=25000)), "unexpected worker resources"),
        (dict(scores=dict(i=2)), "inconsistent result"),
        (dict(receipt=digest(expected[2])), "inconsistent result"),
    ]:
        path.write_bytes(encode({**entries[1], **changes}))
        with pytest.raises(ValueError, match=message):
            queue.collect(tmp_path, expected, True)
    path.write_bytes(encode(entries[1]))
    metrics = tmp_path / "part_0" / "worker" / queue.worker.METRICS
    metrics.parent.mkdir(parents=True)
    metrics.write_bytes(encode(expected[0]))
    with pytest.raises(ValueError, match="failed step wrote metrics"):
        queue.collect(tmp_path, expected, True)
