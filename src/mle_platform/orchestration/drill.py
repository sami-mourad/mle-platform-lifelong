"""Opt-in Dagster job and stopped-by-default sensor for the isolated release drill."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dagster import Definitions, RunRequest, SkipReason, job, op, sensor

from mle_platform.loop.demo import verify
from mle_platform.loop.evidence import digest
from mle_platform.loop.planner import Intent, plan

ROOT = Path(__file__).resolve().parents[3]


def readiness() -> bool:
    return (ROOT / "run_loop.py").is_file() and (
        ROOT.parent / "temporal-mle-data-contract/src/temporal_reference/__init__.py"
    ).is_file()


def intent() -> Intent:
    from temporal_reference import demo_snapshot

    data = demo_snapshot()
    return Intent(data["input_digest"], 0, len(data["train"]), data["train_cutoff"], 1, 2)


@op
def run_isolated_drill() -> str:
    if not readiness():
        raise RuntimeError("both source checkouts are required")
    key = intent().key
    root = Path(os.getenv("DRILL_HOME", ROOT / ".artifacts/dagster-drill"))
    out = root / key
    trace = out / "trace.json"
    if not trace.is_file():
        subprocess.run(
            [sys.executable, "-IS", str(ROOT / "run_loop.py"), "demo", "--output", str(out)],
            check=True,
            cwd=ROOT,
        )
    report = json.loads(trace.read_bytes())
    if report["budget"][0][0] != key:
        raise ValueError("unexpected run intent")
    verify(report)
    return digest(report)


@job
def release_drill() -> None:
    run_isolated_drill()


@sensor(job=release_drill, minimum_interval_seconds=60)
def staleness_and_budget_sensor(context: Any) -> Any:
    """One fixture run per input. Dagster persists the run key and wake cursor."""
    if not readiness():
        return SkipReason("missing checkout")
    item = intent()
    now = datetime.now(UTC).isoformat()
    reason = plan(
        item, now=now, last_wake=context.cursor, available=2, head=1, state=None, ready=True
    )
    if reason != "clock-regressed":
        context.update_cursor(now)
    if reason != "reserve":
        return SkipReason(reason)
    return RunRequest(run_key=item.key, tags={"due": item.due, "observed": now})


defs = Definitions(jobs=[release_drill], sensors=[staleness_and_budget_sensor])


if __name__ == "__main__":
    result = release_drill.execute_in_process()
    print(result.output_for_node("run_isolated_drill"))
