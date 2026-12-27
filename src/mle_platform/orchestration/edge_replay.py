"""Stopped-by-default local Dagster sensor. One isolated run per frozen input and slice."""

import fcntl
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dagster import Definitions, OpExecutionContext, RunRequest, SkipReason, job, op, sensor

from mle_platform.loop.evidence import digest, encode, instant, require
from mle_platform.loop.planner import Intent, plan

ROOT = Path(__file__).resolve().parents[3]


def settings() -> tuple[Path, Path, Path]:
    return (
        Path(os.getenv("EDGE_FILE", ROOT / ".data/soc-sign-bitcoinalpha.csv.gz")).resolve(),
        Path(os.getenv("EDGE_RUNS", ROOT / ".artifacts/edge-jobs")).resolve(),
        Path(os.getenv("EDGE_PYTHON", sys.executable)).absolute(),
    )


def work() -> Intent:
    from temporal_reference.edges import CUTS, load_edges

    path, _, _ = settings()
    snapshot = load_edges(path, train_cutoff=CUTS[0])
    return Intent(
        snapshot["input_digest"],
        0,
        len(snapshot["evaluation"]),
        os.getenv("EDGE_DUE", snapshot["evaluation_cutoff"]),
        0,
        2,
        "isolated-edge-replay-v1",
    )


def runnable() -> bool:
    path, _, python = settings()
    return path.is_file() and os.access(python, os.X_OK) and (ROOT / "run_real.py").is_file()


@op
def process_replay(context: OpExecutionContext) -> str:
    source, root, python = settings()
    item = work()
    started = datetime.now(UTC).isoformat()
    require(runnable() and instant(started) >= instant(item.due), "prerequisites or due time")
    tags = context.dagster_run.tags
    require(tags.get("intent", item.key) == item.key, "intent changed after wake")
    root.mkdir(parents=True, exist_ok=True)
    out = root / item.key
    with (root / (item.key + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        command = [str(python), "-I", str(ROOT / "run_real.py")]
        if not out.exists():
            subprocess.run(
                [*command, "demo", "--source", str(source), "--output", str(out)],
                check=True,
                cwd=ROOT,
            )
        require((out / "report.json").is_file(), "incomplete run needs reconciliation")
        result = json.loads((out / "report.json").read_bytes())
        require(
            result["input_digest"] == item.snapshot and result["status"] == "verified",
            "run mismatch",
        )
        subprocess.run([*command, "verify", "--output", str(out)], check=True, cwd=ROOT)
        proof = digest(
            dict(
                input=item.snapshot,
                decisions=[r["evidence"]["decision"] for r in result["releases"]],
                scores=[r["evidence"]["score_digest"] for r in result["releases"]],
                metrics=result["monitor"]["current"],
            )
        )
        receipt = root / (item.key + ".json")
        if not receipt.exists():
            receipt.write_bytes(
                encode(
                    dict(
                        intent=item.key,
                        due=item.due,
                        observed=tags.get("observed", started),
                        started=started,
                        proof=proof,
                    )
                )
            )
        require(json.loads(receipt.read_bytes())["proof"] == proof, "changed job result")
        return proof


@job
def replay_job() -> None:
    process_replay()


@sensor(job=replay_job, minimum_interval_seconds=60)
def edge_due(context: Any) -> Any:
    if not runnable():
        return SkipReason("source or interpreter missing")
    item = work()
    _, root, _ = settings()
    now = datetime.now(UTC).isoformat()
    state = "settled" if (root / (item.key + ".json")).is_file() else None
    reason = plan(
        item, now=now, last_wake=context.cursor, available=2, head=0, state=state, ready=True
    )
    if reason != "clock-regressed":
        context.update_cursor(now)
    if reason != "reserve":
        return SkipReason(reason)
    return RunRequest(run_key=item.key, tags={"intent": item.key, "due": item.due, "observed": now})


defs = Definitions(jobs=[replay_job], sensors=[edge_due])

if __name__ == "__main__":
    print(replay_job.execute_in_process().output_for_node("process_replay"))
