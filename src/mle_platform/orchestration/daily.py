"""One daily historical SDK cycle, enabled only in the dedicated operations instance."""

import fcntl
import os
from pathlib import Path
from typing import Any

from dagster import (
    DagsterInstance,
    DagsterRunStatus,
    DefaultSensorStatus,
    Definitions,
    OpExecutionContext,
    RunRequest,
    RunsFilter,
    SkipReason,
    job,
    op,
    sensor,
)

from mle_platform.loop.evidence import instant, require
from mle_platform.orchestration import release_watch as watch
from mle_platform.orchestration.cycles import due, now, prerequisites, read, stamp
from mle_platform.orchestration.execute import execute
from mle_platform.orchestration.qualification import REQUEST, verify, workspace


def settings() -> tuple[Path, Path]:
    return Path(os.environ["LIFELONG_HOME"]), Path(os.environ["EDGE_PYTHON"])


@op
def operational_replay(context: OpExecutionContext) -> str:
    tags = context.dagster_run.tags
    day = tags["lifelong/day"]
    require(tags["lifelong/intent"] == stamp(day).key, "mismatched intent")
    home, python = settings()
    require(not watch.focused(home) or (home / "pending.json").exists(), "focused mode selected")
    receipt = execute(home, python, day, tags["lifelong/observed"], context.run_id)
    return str(receipt["summary"]["observed"])


@job
def daily_lifelong() -> None:
    operational_replay()


@sensor(job=daily_lifelong, minimum_interval_seconds=60, default_status=DefaultSensorStatus.RUNNING)
def daily_wake(context: Any) -> Any:
    home, python = settings()
    observed = now()
    pending = home / "pending.json"
    try:
        day = read(pending)["day"]
    except FileNotFoundError:
        day = observed[:10]
    retry = home / "retry.json"
    reopen = read(retry) if retry.exists() else {}
    after = reopen["after"] if reopen.get("day") == day else None
    runs = context.instance.get_runs(
        filters=RunsFilter(job_name="daily_lifelong", tags={"lifelong/day": day})
    )
    epoch = after or "initial"
    failures = sum(
        r.status in (DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED)
        and r.tags.get("lifelong/retry", "initial") == epoch
        for r in runs
    )
    if after:
        require(instant(after) <= instant(observed), "retry time in future")
    active = any(not r.is_finished for r in runs)
    settled = (home / "latest.json").exists() and read(home / "latest.json")["day"] == day
    problems = [] if settled or active or watch.focused(home) else prerequisites(home, python)
    wake = due(home, observed, busy=active, failures=failures, problems=problems)
    if wake.day != day or wake.reason not in {"recover", "due"}:
        return SkipReason(wake.reason)
    return RunRequest(
        run_key=wake.key + "." + epoch,
        tags={
            "lifelong/day": day,
            "lifelong/retry": epoch,
            "lifelong/intent": stamp(day).key,
            "lifelong/attempt": str(wake.attempt),
            "lifelong/observed": observed,
        },
    )


def reconcile_exit(home: Path) -> None:
    """Only on exclusive daemon startup, after systemd reaped the previous control group."""
    with (home / "execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with DagsterInstance.get() as instance:
            for run in instance.get_runs(
                filters=RunsFilter(
                    statuses=[
                        DagsterRunStatus.STARTED,
                        DagsterRunStatus.STARTING,
                        DagsterRunStatus.CANCELING,
                    ],
                )
            ):
                if run.job_name in {
                    "daily_lifelong",
                    "qualification_job",
                    "stage_refit",
                    "review_candidate",
                } and run.tags.get("lifelong/intent"):
                    instance.report_run_failed(
                        run,
                        message="Local service restarted. Checkpoint retained for reconciliation.",
                    )


@op
def qualify_local(context: OpExecutionContext) -> str:
    home, python = settings()
    request = read(home / REQUEST)
    tags = context.dagster_run.tags
    require(tags["lifelong/intent"] == request["key"], "superseded request")
    directory = workspace(home, request)
    require(
        not watch.focused(home)
        and not (home / "paused").exists()
        and not (home / "pending.json").exists(),
        "daily work takes priority",
    )
    directory.mkdir(parents=True, exist_ok=True)
    execute(
        directory,
        python,
        request["day"],
        tags["lifelong/observed"],
        context.run_id,
        validation=request["key"],
    )
    return str(verify(home, request)["proof"])


@job
def qualification_job() -> None:
    qualify_local()


@sensor(
    job=qualification_job, minimum_interval_seconds=60, default_status=DefaultSensorStatus.RUNNING
)
def qualification_wake(context: Any) -> Any:
    home, python = settings()
    if (
        watch.focused(home)
        or not (home / REQUEST).exists()
        or (home / "paused").exists()
        or (home / "pending.json").exists()
    ):
        return SkipReason("no eligible qualification")
    request = read(home / REQUEST)
    at = now()
    if at[:10] != request["day"] or read(home / "latest.json")["day"] != request["day"]:
        return SkipReason("superseded by new day")
    directory = workspace(home, request)
    if (directory / "latest.json").exists():
        return SkipReason("qualification recorded")
    runs = context.instance.get_runs(
        filters=RunsFilter(job_name="qualification_job", tags={"lifelong/intent": request["key"]})
    )
    if any(not r.is_finished for r in runs) or len(runs) >= 3:
        return SkipReason("qualification busy or attempts exhausted")
    if prerequisites(home, python):
        return SkipReason("waiting for prerequisites")
    return RunRequest(
        run_key=request["key"] + "." + str(len(runs) + 1),
        tags={"lifelong/intent": request["key"], "lifelong/observed": at},
    )


@op
def stage_snapshot(context: OpExecutionContext) -> str:
    home, python = settings()
    observed = watch.stage(home, python, context.dagster_run.tags["lifelong/intent"], now())
    return str(observed["action"])


@job
def stage_refit() -> None:
    stage_snapshot()


@sensor(job=stage_refit, minimum_interval_seconds=60, default_status=DefaultSensorStatus.RUNNING)
def upgrade_watch(context: Any) -> Any:
    home, _ = settings()
    if not (home / watch.FILE).exists():
        return SkipReason("no configured target")
    report = watch.tick(home, now())
    if report["action"] != "stage-candidate":
        return SkipReason(report["action"])
    if (home / "pending.json").exists():
        return SkipReason("finish daily work first")
    key = report["intent"]
    runs = context.instance.get_runs(
        filters=RunsFilter(job_name="stage_refit", tags={"lifelong/intent": key})
    )
    if any(not r.is_finished for r in runs):
        return SkipReason("refit running")
    retry = report["retry"]
    failures = [
        r
        for r in runs
        if r.tags.get("lifelong/retry", "initial") == retry
        and r.status in (DagsterRunStatus.FAILURE, DagsterRunStatus.CANCELED)
    ]
    if len(failures) >= 3:
        watch.hold(home, key, failure=failures[0].run_id, retry=retry)
        return SkipReason("failed refit requires review")
    return RunRequest(
        run_key=key + "." + retry + "." + str(len(runs) + 1),
        tags={
            "lifelong/intent": key,
            "lifelong/retry": retry,
            "lifelong/observed": report["observed"],
        },
    )


@op
def compare_snapshot(context: OpExecutionContext) -> None:
    home, python = settings()
    watch.compare(home, python, context.dagster_run.tags["lifelong/intent"])


@job
def review_candidate() -> None:
    compare_snapshot()


@sensor(
    job=review_candidate, minimum_interval_seconds=60, default_status=DefaultSensorStatus.RUNNING
)
def review_wake(context: Any) -> Any:
    home, _ = settings()
    if (
        not (home / watch.FILE).is_file()
        or (home / "paused").exists()
        or (home / "pending.json").exists()
    ):
        return SkipReason("no eligible comparison")
    row = watch.state(home)
    key = watch.pending_comparison(row)
    if not key:
        return SkipReason("no pending comparison")
    runs = context.instance.get_runs(
        filters=RunsFilter(job_name="review_candidate", tags={"lifelong/intent": key})
    )
    if any(not r.is_finished for r in runs):
        return SkipReason("comparison running")
    if len(runs) >= 3:
        watch.comparison_failed(home, key)
        return SkipReason("inspect compare.log and use handoff to retry")
    return RunRequest(
        run_key="compare." + key + "." + str(len(runs) + 1), tags={"lifelong/intent": key}
    )


defs = Definitions(
    jobs=[daily_lifelong, qualification_job, stage_refit, review_candidate],
    sensors=[daily_wake, qualification_wake, upgrade_watch, review_wake],
)
