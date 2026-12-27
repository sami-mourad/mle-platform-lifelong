"""Manage a user-scoped local replay service on Linux and WSL2. No cloud account needed."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pwd
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from mle_platform.orchestration import release_watch as watch  # noqa: E402
from mle_platform.orchestration.cycles import (  # noqa: E402
    now,
    prerequisites,
    profile_id,
    read,
    write,
)

UNIT = "lifelong-loop.service"
HOME = ROOT / ".artifacts" / "automation"
SCHEDULER = HOME / "scheduler" / "bin"
CONF = HOME / "settings.json"
MODULE = "mle_platform.orchestration.daily"


def systemd(*args: str, check: bool = True) -> int:
    return subprocess.run(["systemctl", "--user", *args], check=check).returncode


def install(python: Path, *, start: bool = True) -> None:
    """Reserve a dedicated runtime, separate from user SDK packages and any other Dagster home."""
    if not (SCHEDULER / "python").is_file():
        subprocess.run([str(python), "-m", "venv", str(SCHEDULER.parent)], check=True)
    scheduler = str(SCHEDULER / "python")
    if subprocess.run(
        [
            scheduler,
            "-c",
            "import dagster, boto3; assert dagster.__version__=='1.13.35' and boto3.__version__=='1.45.8'",
        ],
        capture_output=True,
    ).returncode:
        subprocess.run(
            [
                scheduler,
                "-m",
                "pip",
                "install",
                "--only-binary=:all:",
                "dagster==1.13.35",
                "boto3==1.45.8",
            ],
            check=True,
        )
    subprocess.run([scheduler, "-m", "pip", "check"], check=True)
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import psycopg,redis,feast,mlflow,bentoml,evidently,skops,polars,uvicorn",
        ],
        check=True,
        env={
            **os.environ,
            "HOME": str(HOME),
            "FEAST_USAGE": "False",
            "BENTOML_DO_NOT_TRACK": "true",
            "MLFLOW_DISABLE_TELEMETRY": "true",
        },
    )
    unit = HOME / UNIT
    config = Path.home() / ".config/systemd/user" / UNIT
    if (config.is_symlink() or config.exists()) and config.resolve() != unit.resolve():
        raise RuntimeError("existing user service belongs to another installation")
    if any(c in str(ROOT) for c in '"%$\\\n'):
        raise ValueError("unsupported systemd path")
    profile_id()
    write(CONF, dict(sdk=str(python), batchscope=os.environ.get("BATCHSCOPE_SOURCE")))
    unit.write_text(f"""[Unit]
Description=Local Lifelong ML daily replay and recovery sensor
StartLimitIntervalSec=300
StartLimitBurst=4

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart="{scheduler}" -I "{ROOT}/operations.py" daemon
ExecStopPost=-"{scheduler}" -I "{ROOT}/operations.py" cleanup
KillSignal=SIGINT
KillMode=control-group
TimeoutStopSec=75
Restart=on-failure
RestartSec=15
UMask=0077
Nice=10
NoNewPrivileges=true
Environment=PATH=/usr/local/bin:/usr/bin:/bin

[Install]
WantedBy=default.target
""")
    systemd("daemon-reload")
    systemd("enable", str(unit))
    if start:
        systemd("restart", UNIT)


def daemon() -> None:
    lock = (HOME / "daemon.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("Lifelong daemon already running") from None
    dag = HOME / "dagster"
    dag.mkdir(exist_ok=True)
    settings = dag / "dagster.yaml"
    if not settings.exists():
        settings.write_text("""telemetry:
  enabled: false
run_queue:
  max_concurrent_runs: 1
run_monitoring:
  enabled: true
  max_resume_run_attempts: 0
  start_timeout_seconds: 180
  max_runtime_seconds: 1800
""")
    os.environ.update(
        DAGSTER_HOME=str(dag),
        LIFELONG_HOME=str(HOME),
        EDGE_PYTHON=read(CONF)["sdk"],
        PATH=str(SCHEDULER) + ":/usr/local/bin:/usr/bin:/bin",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(ROOT / "src"),
    )
    from mle_platform.orchestration.daily import reconcile_exit

    reconcile_exit(HOME)
    os.set_inheritable(lock.fileno(), True)
    os.execv(
        SCHEDULER / "dagster-daemon",
        ["dagster-daemon", "run", "-m", MODULE, "-a", "defs", "--log-level", "warning"],
    )


def session() -> None:
    """Hold a WSL client connection while the enabled user service runs."""
    os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = "unix:path=" + os.environ["XDG_RUNTIME_DIR"] + "/bus"
    with (HOME / "session.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        for _ in range(45):
            if (
                systemd("is-enabled", "--quiet", UNIT, check=False) == 0
                and systemd("start", UNIT, check=False) == 0
            ):
                break
            time.sleep(2)
        else:
            raise RuntimeError("WSL user service is unavailable or disabled")
        write(HOME / "session.json", dict(started=now(), pid=os.getpid()))
        missed = 0
        observations = 0
        receipt: Path | None = None
        audits = 0
        while True:
            status = subprocess.run(
                ["systemctl", "--user", "is-active", UNIT], capture_output=True, text=True
            )
            if status.stdout.strip() not in {"active", "activating", "reloading", "deactivating"}:
                # A user service restart can briefly report inactive. Never restart a stopped unit here.
                missed += 1
                if missed == 3:
                    return
                time.sleep(3)
                continue
            missed = 0
            # Only the holding process records evidence. Failure of Windows diagnostics must
            # never drop the connection. Capture an initial pending state even before first wake.
            # Keep checking after the first healthy tick. The day can still be in progress.
            try:
                if receipt is not None and audits < 90:
                    audits += 1
                    if complete_startup(receipt):
                        receipt = None
                elif observations < 11:
                    observations += 1
                    receipt = capture_startup()
                    if receipt is not None:
                        observations = 11
            except (Exception, SystemExit) as exc:
                # A failed diagnostic or an expected check refusal cannot drop the holder.
                with suppress(OSError):
                    write(HOME / "startup-error.json", dict(at=now(), error=type(exc).__name__))
            time.sleep(20)


def windows(cmd: str) -> dict[str, object]:
    """Use the current interactive account. No privilege change, password or shell command in the task."""
    fields = dict(
        LIFELONG_USER=pwd.getpwuid(os.getuid()).pw_name,
        LIFELONG_DISTRO=os.environ["WSL_DISTRO_NAME"],
        LIFELONG_SCRIPT=str(ROOT / "operations.py"),
        LIFELONG_TASK=cmd,
    )
    if cmd == "windows-install" and systemd("is-enabled", "--quiet", UNIT, check=False):
        raise SystemExit("Install the user service first")
    out = subprocess.check_output(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            (ROOT / "tools/windows_session.ps1").read_text(),
        ],
        env={**os.environ, **fields, "WSLENV": ":".join(fields)},
        timeout=60,
    )
    result: dict[str, object] = json.loads(out)
    return result


def check_session(task: dict[str, object], session: object) -> None:
    if not (
        task.get("registered") is True
        and task.get("state") == "Running"
        and task.get("enabled", True) is True
        and task.get("triggerEnabled", True) is True
        and task.get("currentUser") is True
        and task.get("trigger") == "MSFT_TaskLogonTrigger"
        and task.get("privileges") == "Limited"
        and task.get("instances") == "IgnoreNew"
        and isinstance(session, dict)
        and session.get("connected") is True
    ):
        raise SystemExit(
            "Windows task or WSL session unavailable. Check windows-status and status."
        )


def power_events(task: dict[str, object] | None = None) -> dict[str, object]:
    if task is None:
        task = windows("windows-status")
    power: dict[str, object] = json.loads(
        subprocess.check_output(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                (ROOT / "tools/loop_events.ps1").read_text(),
            ],
            env={**os.environ, "LIFELONG_NAME": str(task["name"]), "WSLENV": "LIFELONG_NAME"},
            timeout=50,
        )
    )
    power["task"] = {k: v for k, v in task.items() if k != "name"}
    power["session"] = status().get("session")
    if (HOME / "manual-launch.json").is_file():
        power["manualLaunch"] = read(HOME / "manual-launch.json")["launch"]
    return power


def capture_startup() -> Path | None:
    from mle_platform.loop.evidence import digest
    from mle_platform.orchestration.continuity import startup_receipt

    receipt = startup_receipt(HOME, power_events())
    event = receipt["sign_in"]
    stamp = digest([event["launch"], event["session_started"]])
    path = HOME / "startups" / (stamp + ".json")
    write(path, receipt)
    # When history is available, wait for delayed scheduler events to arrive.
    terminal = event["status"] in {"manual", "verified"}
    if event["status"] == "correlated" and receipt["scheduler_history_enabled"] is False:
        terminal = True
    return path if event["first_healthy_tick"] and terminal else None


def complete_startup(path: Path) -> bool:
    """Avoid repeated Windows queries and expensive audits while daily work is outstanding."""
    from mle_platform.orchestration.continuity import startup_record

    receipt = startup_record(path)
    if receipt["status"] != "verified" or receipt.get("settlement") is not None:
        return True
    if watch.focused(HOME):
        return True
    wake = read(HOME / "wake.json")
    if wake["reason"] != "settled" or wake["day"] != now()[:10]:
        return False
    report = check_health(windows_required=True, after_login=True, startup=path)
    return bool(report["after_logon"]["verified"])


def current_watch() -> dict[str, object]:
    from mle_platform.loop.evidence import instant

    row = watch.state(HOME)
    observation = row.get("observation")
    age = (
        (instant(now()) - instant(observation["observed"])).total_seconds() if observation else None
    )
    return dict(
        enabled=row["mode"] != "off",
        mode=row["mode"],
        days=row["days"],
        sensor_fresh=age is not None and 0 <= age <= 180,
        sensor_age_seconds=round(age, 2) if age is not None else None,
        authority_bound=bool(row["authority"]),
        observation=observation,
    )


def watch_cli(args: argparse.Namespace) -> None:
    if not CONF.exists():
        raise SystemExit("Install the scheduler before configuring the release watch.")
    current = watch.state(HOME) if (HOME / watch.FILE).exists() else {}
    if args.retry_refit is not None:
        if not current or any(
            x is not None for x in (args.days, args.mode, args.authority, args.snapshot)
        ):
            raise SystemExit("Retry the blocked refit separately.")
        result = watch.reopen(HOME, args.retry_refit, now())
    elif args.snapshot:
        if not current or any(x is not None for x in (args.days, args.mode, args.authority)):
            raise SystemExit("Configure the target before offering a training snapshot separately.")
        revision = read(args.snapshot)
        if watch.snapshot(revision["epoch"]) != revision:
            raise SystemExit("Snapshot differs from the pinned Temporal training projection.")
        result = watch.offer(HOME, revision, now())
    elif args.mode is not None or args.days is not None or args.authority:
        from mle_platform.projects.edge_sign.policy import FIT

        initial = None if current else watch.snapshot(FIT)
        if not current and args.days is None:
            raise SystemExit("Specify --days for first enrollment.")
        result = watch.configure(
            HOME,
            now(),
            days=args.days if args.days is not None else current["days"],
            mode=args.mode or current.get("mode", "alongside"),
            initial=initial,
            authority=args.authority,
        )
    elif current:
        candidates = {
            k: {f: v for f, v in item.items() if f != "comparison"}
            for k, item in current["candidates"].items()
        }
        result = dict(**current_watch(), reviews=current["reviews"], candidates=candidates)
    else:
        result = dict(enabled=False)
    print(json.dumps(result, indent=2))


def status(*, full: bool = False) -> dict[str, object]:
    from mle_platform.orchestration.qualification import REQUEST, health

    result: dict[str, object] = {"installed": CONF.is_file(), "paused": (HOME / "paused").exists()}
    if (HOME / watch.FILE).is_file():
        result["watch"] = current_watch()
    if shutil.which("systemctl"):
        result["active"] = systemd("is-active", "--quiet", UNIT, check=False) == 0
        result["enabled"] = systemd("is-enabled", "--quiet", UNIT, check=False) == 0
    for key in ("session", "wake", "pending", "latest"):
        path = HOME / (key + ".json")
        try:
            row = read(path)
        except FileNotFoundError:
            continue
        if key == "wake":
            result["health"] = health(row, now())
        if key == "session":
            with (HOME / "session.lock").open("r") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    row["connected"] = False
                except BlockingIOError:
                    row["connected"] = True
        if key in {"pending", "latest"}:
            if key == "pending":
                step = HOME / "cycles" / row["day"] / "step.json"
                if step.is_file():
                    result["stage"] = read(step)
            if key == "latest":
                result["brief"] = str(HOME / "cycles" / row["day"] / "release/brief.html")
                result["storage_profile"] = row.get("storage_profile", "legacy, IAM unverified")
                if (HOME / REQUEST).exists():
                    request = read(HOME / REQUEST)
                    if request["day"] == row["day"]:
                        from mle_platform.orchestration.qualification import workspace

                        path = workspace(HOME, request)
                        result["qualification"] = (
                            "recorded" if (path / "latest.json").exists() else "requested"
                        )
                        if (path / "pending.json").is_file():
                            step = path / "cycles" / row["day"] / "step.json"
                            if step.is_file():
                                result["check_stage"] = read(step)
                if not full:
                    summary = row["summary"]
                    forward = summary["forward"]
                    row = dict(
                        day=row["day"],
                        started=row["started"],
                        completed=row["completed"],
                        run_id=row["run_id"],
                        joins=summary["joins"],
                        canary_exposures=summary["canary_exposures"],
                        restore_ms=summary["restore_ms"],
                        historical_window=forward["index"],
                        research=forward["status"],
                        early=forward.get("early", {}).get("decision"),
                        mature=forward.get("mature", {}).get("decision"),
                    )
        result[key] = row
    return result


def check_health(
    *, windows_required: bool, after_login: bool, startup: Path | None = None
) -> dict[str, Any]:
    """Use identical prerequisites, storage qualification and dispatch checks for both paths."""
    from mle_platform.loop.versioned_s3 import SCHEMA
    from mle_platform.orchestration.execute import audit
    from mle_platform.orchestration.qualification import REQUEST, verify, workspace

    task = windows("windows-status") if windows_required or after_login else None
    info = status()
    if task is not None:
        check_session(task, info.get("session"))
    if info["paused"]:
        raise SystemExit("Admission is paused")
    wake = info.get("health")
    if (
        not info.get("enabled")
        or not info.get("active")
        or not isinstance(wake, dict)
        or not wake["dispatch_healthy"]
    ):
        raise SystemExit("Inactive service, paused dispatch, blocked or stale sensor. Run status.")
    monitoring = info.get("watch")
    if isinstance(monitoring, dict) and monitoring["enabled"]:
        current = monitoring["observation"]
        if not monitoring["sensor_fresh"] or current["action"] in {
            "clock-regressed",
            "failed-review",
            "paused",
        }:
            raise SystemExit("Watch stale or blocked. Run watch and inspect the job logs.")
    if watch.focused(HOME):
        if after_login:
            raise SystemExit(
                "Daily check unavailable in focused mode. Use windows-proof and check --windows."
            )
        if read(HOME / "wake.json")["reason"] != "focused":
            raise SystemExit("Waiting for focused mode.")
        report: dict[str, object] = {"status": "verified", "scope": "focused monitor only"}
    else:
        problems = prerequisites(HOME, Path(read(CONF)["sdk"]))
        if problems:
            raise SystemExit(f"Daily prerequisites unavailable: {', '.join(problems)}")
        from mle_platform.orchestration.continuity import after_logon, inspect, seal_settlement

        history = inspect(HOME, power_events(task)) if after_login else None
        settled = history["audit"] if history else audit(HOME)
        if not settled["day"] == read(HOME / "wake.json")["day"] == now()[:10]:
            raise SystemExit("Today's daily release has not settled. Check status.")
        if (HOME / REQUEST).exists() and read(HOME / REQUEST)["day"] == settled["day"]:
            req = read(HOME / REQUEST)
            if not (workspace(HOME, req) / "latest.json").exists():
                raise SystemExit("Qualification incomplete. Check status and service logs.")
            report = verify(HOME, req)
        elif settled["storage_profile"] == SCHEMA:
            report = {"status": "verified", "daily": settled}
        else:
            raise SystemExit(
                "Historical storage only. Run qualify against the current daily release."
            )
        if history:
            checked = now()
            evidence = after_logon(history, info, checked)
            launch_verified = evidence["verified"]
            report["after_logon"] = evidence
            if not launch_verified:
                report["status"] = "unconfirmed"
            elif startup is not None:
                seal_settlement(startup, history, info, report, checked)
    if monitoring:
        report["watch"] = monitoring
    if task is not None:
        report["windows"] = {k: v for k, v in task.items() if k != "name"}
        report["session_connected"] = True
    return dict(report, prerequisites_ready=None if report.get("scope") else True, **wake)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "install",
            "status",
            "doctor",
            "audit",
            "qualify",
            "history",
            "windows-history",
            "windows-proof",
            "windows-receipts",
            "windows-acceptance",
            "watch",
            "check",
            "daemon",
            "cleanup",
            "session",
            "pause",
            "resume",
            "stop",
            "start",
            "disable",
            "retry",
            "windows-install",
            "windows-start",
            "windows-status",
            "windows-remove",
        ],
    )
    parser.add_argument("--sdk", type=Path)
    parser.add_argument(
        "--batchscope", type=Path, help="path to reviewed BatchScope script for install or doctor"
    )
    parser.add_argument(
        "--no-start", action="store_true", help="enable at install without starting now"
    )
    parser.add_argument(
        "--full", action="store_true", help="include the complete latest result in status"
    )
    parser.add_argument(
        "--windows",
        action="store_true",
        help="also require the Windows sign-in task and open WSL session",
    )
    parser.add_argument(
        "--after-logon",
        action="store_true",
        help="require the current Windows logon trigger and a healthy daily loop after launch",
    )
    parser.add_argument("--retry-refit", help="acknowledge the failed run ID shown by watch")
    parser.add_argument("--model", choices=[watch.MODEL])
    parser.add_argument("--dataset", choices=[watch.DATASET])
    parser.add_argument("--mode", choices=watch.MODES)
    parser.add_argument("--days", type=int, help="days without a confirmed model upgrade")
    parser.add_argument("--snapshot", type=Path, help="Temporal training revision receipt")
    parser.add_argument(
        "--authority", type=Path, help="trusted, operator-controlled release directory"
    )
    args = parser.parse_args()
    if args.command != "watch" and any(
        x is not None
        for x in (
            args.model,
            args.dataset,
            args.days,
            args.mode,
            args.snapshot,
            args.authority,
            args.retry_refit,
        )
    ):
        parser.error("target options require watch")
    if (args.windows or args.after_logon) and args.command != "check":
        parser.error("--windows and --after-logon require check")
    os.umask(0o077)
    cmd = args.command
    if args.batchscope is not None and cmd not in {"install", "doctor"}:
        parser.error("--batchscope requires install or doctor")
    configured = read(CONF).get("batchscope") if CONF.exists() else None
    if args.batchscope is not None:
        os.environ["BATCHSCOPE_SOURCE"] = str(args.batchscope.resolve())
    elif configured:
        os.environ["BATCHSCOPE_SOURCE"] = configured
    if (args.no_start and cmd != "install") or (args.full and cmd != "status"):
        parser.error("--no-start requires install and --full requires status")
    if cmd == "watch":
        watch_cli(args)
        return
    if cmd == "windows-acceptance":
        from mle_platform.orchestration.continuity import windows_acceptance

        live = check_health(windows_required=True, after_login=True)
        outcome = windows_acceptance(HOME, live)
        print(json.dumps(outcome, indent=2))
        if not outcome["verified"]:
            raise SystemExit(2)
        return
    if cmd == "windows-receipts":
        from mle_platform.orchestration.continuity import startup_records

        print(json.dumps(startup_records(HOME), indent=2))
        return
    if cmd in {"history", "windows-history", "windows-proof"}:
        from mle_platform.orchestration.continuity import inspect, observe

        if cmd == "windows-proof":
            observation = observe(HOME, power_events())
            print(json.dumps(observation, indent=2))
            if not observation["sign_in"]["verified"]:
                raise SystemExit(2)
        else:
            print(
                json.dumps(
                    inspect(HOME, power_events() if cmd == "windows-history" else None), indent=2
                )
            )
        return
    if cmd.startswith("windows-"):
        task_result = windows(cmd)
        if task_result.get("startedHere") and task_result.get("state") == "Running":
            write(HOME / "manual-launch.json", dict(launch=task_result["lastLaunch"]))
        print(json.dumps(task_result))
        return
    if cmd == "qualify":
        from mle_platform.orchestration.qualification import enqueue

        if watch.focused(HOME):
            raise SystemExit("Qualification disabled while focused on one model.")
        if systemd("is-active", "--quiet", UNIT, check=False):
            raise SystemExit("Start the installed user service first")
        print(json.dumps(enqueue(HOME), sort_keys=True))
        return
    if cmd == "check":
        check = check_health(windows_required=args.windows, after_login=args.after_logon)
        print(json.dumps(check, indent=2))
        if args.after_logon and not check["after_logon"]["verified"]:
            raise SystemExit(2)
        return
    if cmd == "audit":
        from mle_platform.orchestration.execute import audit

        print(json.dumps(audit(HOME)))
        return
    if cmd == "status":
        print(json.dumps(status(full=args.full), indent=2))
        return
    HOME.mkdir(exist_ok=True, parents=True)
    if cmd in ("install", "doctor"):
        python = (
            args.sdk or Path(read(CONF)["sdk"] if CONF.exists() else sys.executable)
        ).absolute()
        if cmd == "doctor":
            problems = prerequisites(HOME, python)
            print(
                json.dumps(
                    dict(
                        ready=not problems,
                        problems=problems,
                        profiler=profile_id() if not problems else None,
                    )
                )
            )
            if problems:
                raise SystemExit(1)
        else:
            install(python, start=not args.no_start)
    elif cmd == "cleanup":
        from mle_platform.orchestration.execute import cleanup

        with (HOME / "execution.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            pending = HOME / "pending.json"
            if pending.exists():
                cleanup(read(pending)["scope"])
            for extra in (HOME / "checks").glob("*/pending.json"):
                cleanup(read(extra)["scope"])
    elif cmd == "daemon":
        daemon()
    elif cmd == "session":
        session()
    elif cmd == "retry":
        wake = read(HOME / "wake.json")
        if wake["reason"] != "review-required":
            raise SystemExit("Only a held date can be reopened")
        write(HOME / "retry.json", dict(day=wake["day"], after=now()))
    elif cmd == "pause":
        with watch.locked(HOME):
            (HOME / "paused").touch()
    elif cmd == "resume":
        with watch.locked(HOME):
            (HOME / "paused").unlink(missing_ok=True)
        systemd("start", UNIT)
    elif cmd == "disable":
        systemd("disable", "--now", UNIT)
    else:
        systemd(cmd, UNIT)


if __name__ == "__main__":
    main()
