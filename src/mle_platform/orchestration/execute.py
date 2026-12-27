"""A run is disposable until every independent verification has passed."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, instant, require
from mle_platform.loop.files import tree
from mle_platform.loop.planner import Ledger
from mle_platform.loop.versioned_s3 import (
    IMAGE as STORAGE_IMAGE,
)
from mle_platform.loop.versioned_s3 import (
    SCHEMA as STORAGE_SCHEMA,
)
from mle_platform.loop.versioned_s3 import (
    verify_controls,
)

from .cycles import (
    DOCKER,
    GAS,
    ROOT,
    SOURCE,
    TEMPORAL,
    now,
    prerequisites,
    profile_source,
    read,
    reserve,
    settle,
    stamp,
    write,
)


def command_env(root: Path, cycle: str) -> dict[str, str]:
    private = root / "home"
    private.mkdir(exist_ok=True)
    search = [ROOT / "src", TEMPORAL / "src", ROOT.parent / "applied-ml-systems-lab"]
    env = dict(
        HOME=str(private),
        PATH=os.environ["PATH"],
        TZ="UTC",
        LANG="C.UTF-8",
        PYTHONPATH=os.pathsep.join(map(str, search)),
        PYTHONDONTWRITEBYTECODE="1",
        OMP_NUM_THREADS="2",
        OPENBLAS_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        POLARS_MAX_THREADS="3",
        FEAST_USAGE="False",
        BENTOML_DO_NOT_TRACK="true",
        MLFLOW_DISABLE_TELEMETRY="true",
        EVIDENTLY_DISABLE_TELEMETRY="1",
        MLFLOW_TRACKING_URI=f"sqlite:///{private}/tracking.db",
        LIFELONG_CYCLE=cycle,
    )
    scope = profile_source()
    if scope is not None:
        env["BATCHSCOPE_SOURCE"] = str(scope)
    return env


def cleanup(cycle: str) -> None:
    """Only this deployment's auto-remove containers can have this random label."""
    require(re.fullmatch("[0-9a-f]{32}", cycle), "invalid container scope")
    scoped = "label=lifelong.cycle=" + cycle
    result = subprocess.check_output(
        [*DOCKER, "ps", "--quiet", "--filter", scoped], timeout=15, text=True
    )
    for name in result.split():
        info = json.loads(subprocess.check_output([*DOCKER, "inspect", name], timeout=8))[0]
        config = info["Config"]
        require(
            info["HostConfig"]["AutoRemove"]
            and config["Labels"].get("lifelong.cycle") == cycle
            and config["Image"] in {"postgres:16-alpine", "redis:7-alpine", STORAGE_IMAGE},
            "unexpected container",
        )
        subprocess.run([*DOCKER, "stop", "-t", "3", name], timeout=20, check=True)


def verify_evidence(folder: Path, cut: Record) -> None:
    """Bind all SDK files to the tree that the independent lab originally observed."""
    require(tree(folder / "release") == cut["source_tree"], "release files changed")
    # Load the lab in its own process with the same trusted checkout as the cutover CLI.
    script = """import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from amls_lab.runner import inspect_run
print(json.dumps(inspect_run(Path(sys.argv[2]),sys.argv[3])))
"""
    lab = ROOT.parent / "applied-ml-systems-lab"
    result = json.loads(
        subprocess.check_output(
            [
                sys.executable,
                "-ISB",
                "-c",
                script,
                str(lab),
                str(folder / "cutover"),
                cut["run_id"],
            ],
            timeout=15,
        )
    )
    require(
        result["status"] == "completed" and result["outputs"] == cut["phases"],
        "lab receipts changed",
    )
    request = read(folder / "cutover/runs" / cut["run_id"] / "run.json")["record"]
    require(
        request["revision"] == cut["revision"] and request["inputs"] == cut["protocol"],
        "lab protocol mismatch",
    )


def check_charge(path: Path, cost: int, result: Record) -> None:
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("select state,cost,result from jobs").fetchall()
        require(rows == [("settled", cost, digest(result))], "unsettled or conflicting ledger")


def validate_summary(folder: Path, *, historical: bool = False) -> Record:
    stable = read(folder / "release/report.json")
    model = stable["releases"][1]["artifact"]
    base = stable["releases"][0]["artifact"]
    transport = read(folder / "transport.json")
    storage = read(folder / "storage.json")
    if historical:
        require(
            "schema" not in storage
            and storage.get("cas_authority") == "SQLite"
            and storage.get("iam_enforcement") == "unverified",
            "unsupported legacy storage",
        )
    else:
        verify_controls(storage)
    probe = read(folder / "release/probe.json")
    cut = read(folder / "cutover/report.json")
    verify_evidence(folder, cut)
    forward = read(folder / "forward.json")
    study = read(folder / "research/study.json")
    gas = read(folder / "gas/report.json")
    worker = read(folder / "worker.json")
    learning = read(folder / "learning.json")
    check_charge(folder / "research/trials.db", 15, study)
    accepted = read(folder / "worker/accepted.json")
    check_charge(folder / "worker/jobs.db", 1, accepted)
    require(worker["accepted"] == digest(accepted), "worker settlement mismatch")
    require(
        worker["input_digest"] == stable["input_digest"]
        and worker["credits"] == worker["ceiling"] == 1
        and worker["accepted_once"]
        and worker["evaluated_separately"]
        and worker["fit_rows"] == 19413
        and worker["resources"]["network"] == "none"
        and worker["interrupted_exit"] == 137
        and worker["resumed_from"] == 9706,
        "worker receipt mismatch",
    )
    require(
        learning["training_rows"] == worker["fit_rows"]
        and set(learning["trials"]) == {"staging", "durable", "restoring"}
        and all(
            t["exact_final_state"] and t["exact_predictions"] for t in learning["trials"].values()
        )
        and learning["controls"]["complementary_damage"] == "denied",
        "learning state mismatch",
    )
    require(
        stable["status"] == "verified"
        and probe["model"] == base
        and probe["verified"]["status"] == "verified"
        and probe["verified"]["observed_digest"] == stable["observed_digest"]
        and probe["verified"]["receipts"] > stable["receipts"]
        and probe["unknown"] == 404,
        "HTTP replay mismatch",
    )
    require(
        transport["source"]["model_sha256"] == model
        and transport["source"]["observed_digest"] == stable["observed_digest"]
        and transport["verified_joins"] == stable["monitor"]["completed"]["n"]
        and transport["rollback_verified"]
        and transport["source"]["served_referrals"] == stable["monitor"]["completed"]["referrals"]
        and transport["cursors_at_tail"] == 4,
        "transport mismatch",
    )
    require(
        storage["payload_sha256"] == sha256((folder / "transport.json").read_bytes()).hexdigest()
        and storage["race_winners"] == 1
        and storage["pinned_version_read_after_overwrite"]
        and storage["cross_domain_read_rejected"]
        and storage["digest_mismatch_rejected"],
        "storage mismatch",
    )
    require(
        cut["status"] == "verified"
        and cut["phases"]["recover"]["verified_artifact"] == base
        and cut["source_unchanged"]
        and cut["phases"]["canary"]["observed"] == model
        and cut["phases"]["canary"]["exposures"] == cut["protocol"]["cap"]
        and cut["phases"]["canary"]["ninth"] == 409
        and cut["phases"]["recover"]["remedies"] == cut["protocol"]["cap"]
        and cut["checks"]["randomized_exposures"] == 0,
        "cutover mismatch",
    )
    require(
        study["status"] == "shadow_only"
        and len(study["trials"]) == 15
        and gas["pooled"]["unchanged"]["n"] == 13465,
        "study mismatch",
    )
    return dict(
        snapshot=stable["input_digest"],
        artifact=model,
        recovered=base,
        receipts=stable["receipts"],
        observed=stable["observed_digest"],
        remedies=stable["remedies"],
        http=probe["verified"]["receipts"],
        joins=transport["verified_joins"],
        shadow_trials=len(study["trials"]),
        gas_rows=gas["pooled"]["unchanged"]["n"],
        worker=worker["accepted"],
        recovery=learning["state_digest"],
        canary_requests=cut["phases"]["canary"]["requests"],
        canary_exposures=cut["phases"]["canary"]["exposures"],
        restore_ms=cut["phases"]["recover"]["stop_to_first_verified_ms"],
        stages={
            path: sha256((folder / path).read_bytes()).hexdigest()
            for path in (
                "release/report.json",
                "release/probe.json",
                "transport.json",
                "storage.json",
                "worker.json",
                "learning.json",
                "cutover/report.json",
                "research/study.json",
                "gas/report.json",
                "forward.json",
                "release/brief.html",
            )
        },
        forward=forward,
    )


def stages(folder: Path, python: Path, cycle: str, index: int) -> Record:
    """Run each SDK in a separate interpreter. Independent stages reuse sealed outputs."""
    env = command_env(folder, cycle)
    cli = [str(python), "-I", str(ROOT / "run_real.py")]
    release = folder / "release"
    cleanup(cycle)

    def step(name: str, argv: list[str], target: str, *, output: bool = False) -> None:
        destination = folder / target
        marker = folder / (name + ".done")
        if marker.is_file():
            require(
                read(marker)["sha256"] == sha256(destination.read_bytes()).hexdigest(),
                "changed stage " + name,
            )
            return
        write(folder / "step.json", dict(stage=name, started=now()))
        with (folder / (name + ".log")).open("ab") as log:
            job = subprocess.run(
                argv,
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE if output else log,
                stderr=log,
                timeout=360,
                check=True,
            )
        if output:
            write(destination, json.loads(job.stdout))
        read(destination)
        write(
            marker,
            dict(stage=name, finished=now(), sha256=sha256(destination.read_bytes()).hexdigest()),
        )

    def standalone(name: str, target: str, argv: list[str]) -> None:
        directory = folder / name
        if directory.exists() and not (folder / (name + ".done")).exists():
            # No shared alias or remote job. Retain an interrupted isolated invocation for inspection.
            directory.rename(directory.with_name(name + "-interrupted-" + os.urandom(5).hex()))
        step(name, [*argv, str(directory)], name + "/" + target)

    if not (folder / "release.done").exists():
        marker = release / "state.sha256"
        if release.exists() and (not marker.is_file() or marker.stat().st_size == 0):
            require(not (release / "authority.db").exists(), "unbound activation")
            release.rename(folder / ("unprepared-" + os.urandom(5).hex()))
        mode = "resume" if release.exists() else "demo"
        step(
            "release",
            [*cli, mode, "--source", str(SOURCE), "--output", str(release)],
            "release/report.json",
        )
    else:
        step("release", [], "release/report.json")
    step("http", [*cli, "probe", "--output", str(release)], "release/probe.json")
    step(
        "transport",
        [
            str(python),
            str(TEMPORAL / "tools/live_compaction.py"),
            str(SOURCE),
            "--limit",
            "1420",
            "--replay",
            str(release),
        ],
        "transport.json",
        output=True,
    )
    step(
        "storage",
        [
            sys.executable,
            str(ROOT / "tools/live_storage.py"),
            "--receipt",
            str(folder / "transport.json"),
        ],
        "storage.json",
        output=True,
    )
    standalone(
        "cutover",
        "report.json",
        [str(python), "-B", "-m", "mle_platform.projects.edge_sign.cutover", str(release)],
    )
    if (folder / "research/trials.db").is_file():
        step(
            "research",
            [*cli, "resume-study", "--source", str(SOURCE), "--output", str(folder / "research")],
            "research/study.json",
        )
    else:
        standalone("research", "study.json", [*cli, "study", "--source", str(SOURCE), "--output"])
    standalone(
        "gas", "report.json", [str(python), "-B", "-m", "mle_platform.projects.gas_drift", str(GAS)]
    )
    step(
        "worker",
        [
            str(python),
            "-B",
            str(ROOT / "tools/edge_worker.py"),
            str(SOURCE),
            str(folder / "worker"),
        ],
        "worker.json",
        output=True,
    )
    step(
        "learning",
        [str(python), "-B", str(ROOT / "tools/live_learning_recovery.py"), str(SOURCE)],
        "learning.json",
        output=True,
    )
    step(
        "forward",
        [
            str(python),
            "-B",
            "-m",
            "mle_platform.projects.edge_sign.forward",
            str(SOURCE),
            str(index),
        ],
        "forward.json",
        output=True,
    )
    write(folder / "step.json", dict(stage="cold-verification", started=now()))
    with (folder / "verify.log").open("ab") as log:
        subprocess.run(
            [*cli, "verify", "--output", str(release)],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=log,
            timeout=180,
            check=True,
        )
    return validate_summary(folder)


def audit(home: Path) -> Record:
    """Check the last committed pointer against its settled ledger and sealed outputs."""
    head = read(home / "latest.json")
    item = stamp(head["day"], head.get("validation"))
    folder = home / "cycles" / head["day"]
    require(
        head["intent"] == item.key and read(folder / "result.json") == head,
        "committed result changed",
    )
    profile = head.get("storage_profile")
    require(profile in (None, STORAGE_SCHEMA), "unexpected committed storage profile")
    require(
        head["summary"] == validate_summary(folder, historical=profile is None),
        "committed evidence changed",
    )
    check_charge(folder / "budget.db", item.ceiling, head)
    return dict(
        status="verified",
        day=head["day"],
        storage_profile=profile or "legacy, IAM unverified",
        run=head["run_id"],
        result=digest(head),
        credits=item.ceiling,
        worker_credits=1,
        trials=15,
        index=head["index"],
    )


def execute(
    home: Path, python: Path, day: str, observed: str, run_id: str, *, validation: str | None = None
) -> Record:
    item = stamp(day, validation)
    started = now()
    require(instant(item.due) <= instant(observed) <= instant(started), "future or regressed clock")
    with (home / "execution.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = home / "pending.json"
        head = home / "latest.json"
        last = read(head) if head.exists() else None
        if last:
            audit(home)
        if last and last["day"] >= day:
            require(last["day"] == day and last["intent"] == item.key, "stale date")
            if pending.exists() and read(pending)["day"] == day:
                pending.unlink()
            return last
        require(not (home / "paused").exists(), "paused")
        require(not prerequisites(home, python), "prerequisites unavailable")
        if not pending.exists():
            write(
                pending,
                dict(
                    day=day,
                    validation=validation,
                    observed=observed,
                    started=started,
                    intent=item.key,
                    scope=os.urandom(16).hex(),
                    index=0 if not last else last["index"] + 1,
                    parent=digest(last),
                ),
            )
        request = read(pending)
        require(
            request["intent"] == item.key and request["parent"] == digest(last),
            "stale intent or changed head",
        )
        folder = home / "cycles" / day
        folder.mkdir(exist_ok=True, parents=True)
        with closing(Ledger(folder / "budget.db", 2)) as ledger:
            action, fence = reserve(ledger, item, started)
            result_path = folder / "result.json"
            if result_path.is_file():
                result = read(result_path)
                require(
                    result.get("storage_profile") == STORAGE_SCHEMA
                    and result["summary"] == validate_summary(folder)
                    and result["intent"] == item.key
                    and all(result[k] == v for k, v in request.items()),
                    "invalid completed run",
                )
            else:
                require(action != "settled", "lost result")
                try:
                    summary = stages(folder, python, request["scope"], request["index"])
                finally:
                    cleanup(request["scope"])
                require(summary["forward"]["index"] == request["index"], "wrong slice")
                result = dict(
                    request,
                    summary=summary,
                    storage_profile=STORAGE_SCHEMA,
                    completed=now(),
                    run_id=run_id,
                    due=item.due,
                    credits=2,
                )
                write(result_path, result)
            settle(ledger, item, fence, result, now())
            write(head, result)
            pending.unlink()
            return result
