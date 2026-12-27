"""Six ready evaluation steps in a private Dagster instance. No deployment or training jobs."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import attended_edge
import edge_worker_job as worker
import file_image
from edge_worker import prepare
from file_return import checkpoint_usage, validate_counters
from live_worker import docker

from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.worker import _publish, _read

COUNT, CAP = 6, 2


def evaluate(index: int) -> None:
    start = time.monotonic_ns()
    root = Path(os.environ["DAGSTER_HOME"]) / f"part_{index}"
    request = json.loads(_read(root / "request.json"))
    require(
        digest(request) == os.environ[f"LIFELONG_EVALUATOR_{index}"], "untrusted evaluation request"
    )

    usage: Record = {}

    def observe(phase: str, provider: str) -> None:
        if phase == "created":
            _publish(root / "provider", provider.encode(), retry=False)
        else:
            require(
                phase == "complete" and provider.encode() == _read(root / "provider"),
                "worker changed",
            )
            counters = docker(
                "exec",
                provider,
                "/usr/bin/cat",
                "/sys/fs/cgroup/cpu.stat",
                "/sys/fs/cgroup/memory.peak",
                "/sys/fs/cgroup/memory.max",
                "/sys/fs/cgroup/pids.max",
                "/sys/fs/cgroup/cpu.max",
            )
            usage.update(checkpoint_usage(counters))

    spec = request["spec"]
    runtime = root / "worker"
    missing = request["missing"]
    provider, result = file_image.execute(
        runtime, request["image"], spec, missing=missing, observe=observe
    )
    if missing:
        # execute has already required an observed exit 2 and the specific missing-file error.
        require(
            not result and not usage and not (runtime / worker.METRICS).exists(),
            "unexpected output",
        )
        _publish(
            root / "failure.json",
            encode(
                dict(
                    provider=digest(provider),
                    receipt=None,
                    start=start,
                    stop=time.monotonic_ns(),
                    exit=2,
                )
            ),
            retry=False,
        )
        raise RuntimeError("missing validation channel")
    validate_counters(usage)
    metrics = _read(runtime / worker.METRICS)
    require(
        metrics == encode(request["expected"])
        and result == dict(receipt=digest(request["expected"])),
        "invalid worker result",
    )
    _publish(
        root / "done.json",
        encode(
            dict(
                provider=digest(provider),
                receipt=result["receipt"],
                resources=usage,
                start=start,
                stop=time.monotonic_ns(),
                scores=json.loads(metrics)["evaluation"],
            )
        ),
        retry=False,
    )


def queue_job() -> Any:
    dag = import_module("dagster")

    def operation(index: int) -> Any:
        def score() -> None:
            evaluate(index)

        return dag.op(name=f"part_{index}")(score)

    def surge() -> None:
        for index in range(COUNT):
            operation(index)()

    return dag.job(executor_def=dag.multiprocess_executor.configured({"max_concurrent": CAP}))(
        surge
    )


def concurrency(entries: list[Record]) -> int:
    require(len(entries) == COUNT, "missing service interval")
    require(len({v["provider"] for v in entries}) == COUNT, "reused worker")
    events = []
    for item in entries:
        require(0 < item["start"] < item["stop"], "invalid service interval")
        events.extend([(item["start"], 1), (item["stop"], -1)])
    active = peak = 0
    for _, delta in sorted(events):
        active += delta
        peak = max(peak, active)
        require(0 <= active <= CAP, "worker limit exceeded")
    return peak


def summary(entries: list[Record], expected: list[str], reference: Record) -> Record:
    require(
        len(entries) == len(expected) == len(set(expected)) == COUNT
        and [v["receipt"] for v in entries] == expected,
        "missing, duplicate or changed result",
    )
    peak = concurrency(entries)
    scores = [v["scores"] for v in entries]
    resolved = sum(v["resolved"] for v in scores)
    pending = sum(v["pending"] for v in scores)
    require(
        resolved == reference["resolved"] > 0 and pending == reference["pending"],
        "incomplete coverage",
    )
    brier = math.fsum(v["brier"] * v["resolved"] for v in scores) / resolved
    require(abs(brier - reference["brier"]) < 1e-12, "Brier mismatch")
    return dict(
        max_active_steps=peak, evaluation=dict(resolved=resolved, pending=pending, brier=brier)
    )


def timings(events: list[Any], entries: list[Record]) -> list[Record]:
    times: dict[str, dict[str, float]] = {}
    for item in events:
        event = item.dagster_event
        if event and event.event_type_value in {
            "PIPELINE_START",
            "STEP_WORKER_STARTING",
            "STEP_START",
            "STEP_SUCCESS",
            "STEP_FAILURE",
        }:
            key = event.step_key or "run"
            stamps = times.setdefault(key, {})
            require(event.event_type_value not in stamps, "unexpected retry")
            stamps[event.event_type_value] = item.timestamp
    started = times["run"]["PIPELINE_START"]
    first = min(v["start"] for v in entries)
    report = []
    for index, entry in enumerate(entries):
        step = f"part_{index}"
        log = times[step]
        dispatch = log["STEP_WORKER_STARTING"]
        ready = log["STEP_START"]
        terminal = "STEP_FAILURE" if entry["receipt"] is None else "STEP_SUCCESS"
        require(
            set(log) == {"STEP_WORKER_STARTING", "STEP_START", terminal}, "wrong terminal event"
        )
        stop = log[terminal]
        require(started <= dispatch <= ready <= stop, "regressed scheduler clock")
        report.append(
            dict(
                step=step,
                queue_ms=round((dispatch - started) * 1000, 3),
                launch_ms=round((ready - dispatch) * 1000, 3),
                service_offset_ms=round((entry["start"] - first) / 1e6, 3),
                service_ms=round((entry["stop"] - entry["start"]) / 1e6, 3),
                completed_ms=round((stop - started) * 1000, 3),
                receipt=entry["receipt"],
                provider=entry["provider"],
                terminal=terminal,
                resources=entry.get("resources"),
            )
        )
    return report


def collect(root: Path, expected: list[Record], missing_channel: bool) -> list[Record]:
    """A missing input is accepted only as a measured failure of the designated step."""
    entries = []
    for i, metrics in enumerate(expected):
        part = root / f"part_{i}"
        failed = missing_channel and i == 0
        success = part / "done.json"
        failure = part / "failure.json"
        require(not (success if failed else failure).exists(), "conflicting outcome")
        entry = json.loads(_read(failure if failed else success))
        if failed:
            require(
                entry["exit"] == 2 and entry["receipt"] is None and "resources" not in entry,
                "wrong failure",
            )
            require(not (part / "worker" / worker.METRICS).exists(), "failed step wrote metrics")
        else:
            require(
                entry["receipt"] == digest(metrics)
                and encode(entry["scores"]) == encode(metrics["evaluation"])
                and _read(part / "worker" / worker.METRICS) == encode(metrics),
                "inconsistent result",
            )
            validate_counters(entry["resources"])
        entries.append(entry)
    return entries


def verify_idle(root: Path, entries: list[Record]) -> None:
    require(len(entries) == COUNT, "missing worker")
    for index, entry in enumerate(entries):
        provider = _read(root / f"part_{index}" / "provider").decode()
        require(
            re.fullmatch("[0-9a-f]{64}", provider) and digest(provider) == entry["provider"],
            "unknown worker",
        )
        require(
            not docker("ps", "-aq", "--no-trunc", "--filter", "id=" + provider), "worker remains"
        )


def exercise(
    root: Path, source: Path, reference: Path, image: str, *, missing_channel: bool = False
) -> Record:
    require(
        str(root) == os.environ.get("DAGSTER_HOME") and not (root / "history").exists(),
        "expected private Dagster home",
    )
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "immutable image required")
    info = file_image.inspect(image)
    require(info["Id"] == image, "image changed")
    file_image.validate_image(file_image.inspect("python:3.13-slim"), info)
    ref = json.loads(_read(reference))
    data = attended_edge.snapshot(source.absolute())
    require(
        ref["image"] == image
        and ref["revision"] == worker.revision()
        and ref["input_digest"] == data["input_digest"],
        "stale reference",
    )
    _, spec, model = prepare(data, image, 1, ref["trial"])
    require(
        ref["candidate"] == digest(model)
        and ref["evaluation"] == worker.evaluate(spec["rows"], model),
        "reference mismatch",
    )
    expected = []
    for index in range(COUNT):
        part = dict(spec, rows=spec["rows"][index::COUNT])
        metrics = dict(
            manifest=digest(part),
            model=digest(model),
            evaluation=worker.evaluate(part["rows"], model),
        )
        expected.append(metrics)
        request = dict(
            image=image, spec=part, expected=metrics, missing=missing_channel and index == 0
        )
        os.environ[f"LIFELONG_EVALUATOR_{index}"] = digest(request)
        _publish(
            root / f"part_{index}" / "request.json",
            encode(request),
            retry=False,
        )
    dag = import_module("dagster")
    with dag.DagsterInstance.get() as instance:
        require(not instance.get_runs(), "expected empty Dagster instance")
        result = dag.execute_job(
            dag.reconstructable(queue_job), instance=instance, raise_on_error=not missing_channel
        )
        require(
            result.success is not missing_channel and len(instance.get_runs()) == 1,
            "unexpected schedule",
        )
        entries = collect(root, expected, missing_channel)
        if missing_channel:
            proof = dict(max_active_steps=concurrency(entries), evaluation=None)
        else:
            proof = summary(entries, [digest(m) for m in expected], ref["evaluation"])
        durations = timings(instance.all_logs(result.run_id), entries)
    verify_idle(root, entries)
    observed = [v["resources"] for v in entries if "resources" in v]
    first_complete = min(d["completed_ms"] for d in durations)
    return dict(
        scope="One local Dagster job, six independent evaluation steps on disconnected Docker workers",
        dagster=dag.__version__,
        image=image,
        run=result.run_id,
        snapshot=data["input_digest"],
        candidate=ref["candidate"],
        ready_steps=COUNT,
        limit=CAP,
        ready_over_capacity=COUNT - CAP,
        dispatched_after_first_completion=sum(v["queue_ms"] >= first_complete for v in durations),
        reference_brier=ref["evaluation"]["brier"],
        workers_remaining=0,
        dagster_success=result.success,
        missing_channel=missing_channel,
        completed_workers=len(observed),
        failure=dict(step="part_0", exit=2, aggregation="blocked") if missing_channel else None,
        completed_cpu_usec=sum(x["cpu_usec"] for x in observed),
        largest_completed_worker_bytes=max(x["peak_memory_bytes"] for x in observed),
        hosted=False,
        activated=False,
        steps=durations,
        **proof,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--allow-local-queue", action="store_true", required=True)
    parser.add_argument(
        "--missing-channel",
        action="store_true",
        help="Require one missing validation input, five successes, no aggregate and no remaining workers.",
    )
    args = parser.parse_args()
    os.umask(0o077)
    with TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        os.environ["DAGSTER_HOME"] = str(base)
        (base / "dagster.yaml").write_text("telemetry:\n  enabled: false\n")
        print(
            json.dumps(
                exercise(
                    base,
                    args.source,
                    args.reference,
                    args.image,
                    missing_channel=args.missing_channel,
                ),
                indent=2,
                allow_nan=False,
            )
        )
