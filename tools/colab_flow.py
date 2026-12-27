"""One attended trial, one durable assignment, then a private synthetic release drill."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import colab_job as worker  # noqa: E402

from mle_platform.loop.demo import replay_return, verify_predictions  # noqa: E402
from mle_platform.loop.evidence import Record, digest, encode, fit, require  # noqa: E402
from mle_platform.loop.planner import Intent, Ledger  # noqa: E402
from mle_platform.loop.worker import _publish, _read  # noqa: E402


def seal(path: Path, value: Record) -> None:
    _publish(path, encode(value), retry=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stamp(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def budget(plan: Record, provider: str, started: int, accepted: Record | None = None) -> Record:
    """Replay the one local credit from immutable events. It is not provider currency."""
    require(type(started) is int and plan["created"] <= started < plan["expires"], "invalid start")
    require(re.fullmatch(plan["mode"] + "-[0-9a-f]{64}", provider), "wrong provider")
    now = stamp(started)
    intent = Intent(digest(plan), 0, len(plan["rows"]), now, 0, 1, "attended-fit")
    with TemporaryDirectory() as tmp, closing(Ledger(Path(tmp) / "ledger", 1)) as ledger:
        state, fence = ledger.wake(intent, now, head=0)
        require(state == "reserve" and fence == 1, "invalid reservation")
        ledger.transition(intent, fence, now, phase="submitting")
        ledger.transition(intent, fence, now, phase="submitted", provider=provider)
        if accepted is not None:
            end = stamp(accepted["accepted_at"])
            ledger.transition(
                intent,
                fence,
                end,
                phase="settled",
                provider=provider,
                cost=1,
                result=accepted["report"]["candidate"],
            )
        events = [list(r) for r in ledger.db.execute("SELECT * FROM events ORDER BY rowid")]
        if accepted is not None:
            # A subsequent wake is a query, not a second charge.
            state, _ = ledger.wake(intent, end, head=0)
            require(state == "settled", "repeated dispatch")
        return dict(
            manifest=digest(plan),
            provider_job_id=provider,
            started=started,
            credits=1,
            events=events,
            repeat_wake=state if accepted else None,
        )


def bind(root: Path, provider: str, mode: str) -> str:
    plan, _ = worker.current(root, mode)
    dispatch = root / "dispatch.json"
    if not dispatch.exists():
        require(not (root / "assignment.json").exists(), "untracked assignment")
        seal(dispatch, budget(plan, provider, int(time.time())))
    saved = worker.read(dispatch)
    require(
        encode(saved) == encode(budget(plan, provider, saved["started"])), "conflicting dispatch"
    )
    expected = dict(manifest=digest(plan), provider_job_id=provider)
    assignment = root / "assignment.json"
    if not assignment.exists():
        worker.register(root, provider, digest(plan), mode)
    require(worker.read(assignment) == expected, "assignment mismatch")
    return digest(expected)


def observation(device: str, usd: str, mode: str = "colab") -> Record:
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()+/-]{0,59}", device), "invalid device name")
    require(
        re.fullmatch(r"unknown|(?:0|[1-9][0-9]{0,5})(?:\.[0-9]{1,6})?", usd), "invalid USD amount"
    )
    if mode == "cpu":
        require((device, usd) == ("local CPU", "0"), "wrong CPU evidence")
    return dict(
        device=device,
        charge_usd=usd,
        source="operator" if mode == "colab" else "local",
        provider_attested=False,
    )


def checked(root: Path, mode: str) -> tuple[Record, Record, Record]:
    accepted = worker.read(root / "accepted.json")
    require(set(accepted) == {"accepted_at", "result", "report"}, "unexpected acceptance record")
    plan, data = worker.check_plan(root, mode, accepted["accepted_at"])
    receipt = accepted["report"]["receipt"]
    report = worker.validate_return(root, plan, data, accepted["result"], receipt, mode)
    require(encode(report) == encode(accepted["report"]), "changed acceptance")
    submitted = worker.read(root / "dispatch.json")
    provider = report["provider_job_id"]
    require(
        encode(submitted) == encode(budget(plan, provider, submitted["started"])),
        "changed dispatch",
    )
    require(submitted["started"] <= accepted["accepted_at"], "return precedes dispatch")
    return plan, data, accepted


def rebuild(root: Path, mode: str) -> Record:
    plan, data, accepted = checked(root, mode)
    usage = worker.read(root / "observation.json")
    require(
        encode(usage) == encode(observation(usage["device"], usage["charge_usd"], mode)),
        "changed observation",
    )
    report = accepted["report"]
    dispatch = worker.read(root / "dispatch.json")
    paid = budget(plan, report["provider_job_id"], dispatch["started"], accepted)
    # The returned sufficient statistics define the rates. Journal.stage checks a cold fit.
    model = fit(data["train"], data["feature_names"], split_feature="signal_rate")
    model["rates"] = [
        (positive + 1) / (total + 2) for positive, total in accepted["result"]["bins"]
    ]
    with TemporaryDirectory() as tmp:
        replay = replay_return(Path(tmp) / "drill", data, model, report["receipt"])
    releases = replay["journal"]["releases"]
    require(
        [r[0] for r in releases] == [1, 2, 3]
        and releases[1][1] == digest(model)
        and releases[0][1] == releases[2][1] != digest(model),
        "wrong restored release",
    )
    require(
        report["review"]["early"]["decision"] == replay["hold"]["decision"] == "HOLD"
        and report["review"]["mature"]["decision"] == "RECOMMEND",
        "review gate",
    )
    return dict(
        version="attended-loop/v1",
        mode=mode,
        accepted=digest(accepted),
        usage=usage,
        ledger=paid,
        model=digest(model),
        replay=replay,
        activated=False,
    )


def verify(root: Path, mode: str) -> Record:
    trace = rebuild(root, mode)
    require(encode(trace) == _read(root / "trace.json"), "cold replay mismatch")
    proof = verify_predictions(trace["replay"])
    accepted = worker.read(root / "accepted.json")
    report = accepted["report"]
    return dict(
        mode=mode,
        simulation=True,
        activated=False,
        manifest=report["manifest"],
        provider_job_id=report["provider_job_id"],
        receipt=report["receipt"],
        model=trace["model"],
        accepted_at=stamp(accepted["accepted_at"]),
        trace=digest(trace),
        usage=report["usage"],
        observation=trace["usage"],
        events=[event[-1] for event in trace["ledger"]["events"]],
        repeat_wake=trace["ledger"]["repeat_wake"],
        review=report["review"],
        restored_baseline=True,
        verification=proof,
    )


def finish(root: Path, mode: str) -> Record:
    path = root / "trace.json"
    if not path.exists():
        seal(path, rebuild(root, mode))
    return verify(root, mode)


def run(root: Path, mode: str) -> Record:
    if not (root / "accepted.json").exists():
        plan, _ = worker.current(root, mode)
        if mode == "colab" and not (root / "dispatch.json").exists():
            print("Upload only", root / "synthetic.ipynb", "to a fresh private GPU runtime.")
            print("Use cell one once. Original manifest SHA-256", digest(plan), flush=True)
        if (root / "dispatch.json").exists():
            provider = worker.read(root / "dispatch.json")["provider_job_id"]
            print("Resume only the same runtime", provider)
        elif mode == "cpu":
            provider = "cpu-" + digest(plan)
        else:
            provider = input("Paste the colab- ID from cell one > ").strip()
        assignment = bind(root, provider, mode)
        if mode == "cpu":
            pending = root / "result.json"
            if pending.exists():
                worker.collect(root, pending, digest(worker.read(pending)), mode)
            else:
                worker.cpu_return(root, import_module("torch"), plan, assignment)
        else:
            print("Cell two assignment SHA-256", assignment, flush=True)
            print(
                "If the fit already ran, reuse its receipt. Only the download cell can be repeated."
            )
            console = input("SHA-256 printed by cell two > ").strip()
            path = Path(input("Run cell three. Absolute WSL path to downloaded JSON > ").strip())
            require(path.is_absolute(), "absolute WSL path required")
            worker.collect(root, path, console)
            print(
                "Stored the result. Release the Colab runtime before recording usage.", flush=True
            )
    checked(root, mode)
    if not (root / "observation.json").exists():
        if mode == "cpu":
            usage = observation("local CPU", "0", "cpu")
        else:
            device = input("GPU model shown by the provider > ").strip()
            charge = input(
                "Observed USD charge (0 for confirmed free, unknown if unavailable) > "
            ).strip()
            usage = observation(device, charge)
        seal(root / "observation.json", usage)
    return finish(root, mode)


def stack_request(root: Path, proof: Record) -> Record:
    trace = json.loads(_read(root / "trace.json"))
    require(digest(trace) == proof["trace"], "changed return")
    model = dict(trace["replay"]["journal"]["models"])[proof["model"]]
    require(digest(model) == proof["model"], "changed candidate")
    return dict(
        mode=proof["mode"],
        trace=proof["trace"],
        receipt=proof["receipt"],
        model=model,
        replay=proof["verification"]["digest"],
    )


def stack_check(root: Path, proof: Record, launch: bool) -> Record:
    request = stack_request(root, proof)
    pin = digest(request)
    path = root / "stack.json"
    receipts = TOOLS.parent / ".artifacts/local-stack/receipts"
    if not path.exists():
        require(launch, "stack has no saved receipt")
        # Only validated model data goes to the isolated synthetic stack.
        command = [sys.executable, "-ISB", str(TOOLS / "local_stack.py"), "check", "--replay", pin]
        print("Starting the isolated stack. No GPU resubmission.", file=sys.stderr, flush=True)
        proc = subprocess.run(command, input=encode(request), stdout=subprocess.PIPE, check=False)
        if proc.returncode:
            raise ValueError(
                "stack failed. Check the prerequisites and retry with the same workspace"
            )
        response = proc.stdout.decode().splitlines()
        require(response, "no stack response")
        run = response[-1]
        require(re.fullmatch("[a-f0-9-]{36}", run), "invalid stack run")
        saved = json.loads(_read(receipts / (run + ".json")))
    else:
        saved = worker.read(path)
        run = saved["run"]
        require(re.fullmatch("[a-f0-9-]{36}", run), "invalid saved run")
        require(
            encode(saved) == encode(json.loads(_read(receipts / (run + ".json")))),
            "changed stack receipt",
        )
    require(
        saved["run"] == run
        and saved["return_pin"] == pin
        and saved["replay"]["digest"] == request["replay"]
        and saved["replay"]["verified"]
        and saved["parity"]["comparisons"] == 96
        and saved["parity"]["parity"]
        and saved["readbacks"] == 1
        and saved["second_plan_exit"] == 0
        and saved["storage"]["retention"] == "COMPLIANCE"
        and saved["trace_lock"] == saved["storage"]["root_delete"] == "400 InvalidRequest"
        and saved["storage"]["scoped_read"]
        and set(saved["storage"]["denied"])
        == {
            "head",
            "delete",
            "overwrite",
            "list_bucket",
            "other_version",
            "other_domain",
            "unversioned",
        }
        and set(saved["storage"]["denied"].values()) == {"403 AccessDenied"}
        and saved["sensor"] == "on_start"
        and saved["teardown"] == dict(resources=0, services_stopped=True),
        "stack proof failed",
    )
    if not path.exists():
        seal(path, saved)
    return dict(run=run, return_pin=pin, verified=True, digest=digest(saved))


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["run", "verify", "cpu", "verify-cpu", "status"])
    parser.add_argument("workspace", type=Path)
    parser.add_argument(
        "--stack",
        action="store_true",
        help="Check the candidate through the local sensor, Feast and locked MinIO version",
    )
    args = parser.parse_args()
    root = args.workspace.absolute()
    mode = "cpu" if args.command.endswith("cpu") else "colab"
    if args.command == "cpu" and not root.exists():
        worker.prepare(root, mode)
    require(root.is_dir() and root.resolve() == root, "use a private canonical workspace")
    if args.command == "status":
        require(not args.stack, "use verify --stack to check completion")
        if (root / "accepted.json").exists():
            checked(root, "colab")
            print(json.dumps({"next": "verify the saved return and stack"}))
        else:
            plan, _ = worker.current(root, "colab")
            next_step = "awaiting Colab ID"
            if (root / "dispatch.json").exists():
                saved = worker.read(root / "dispatch.json")
                require(
                    encode(saved)
                    == encode(budget(plan, saved["provider_job_id"], saved["started"])),
                    "invalid dispatch",
                )
                next_step = "resume the bound Colab runtime"
            print(
                json.dumps(
                    {"next": next_step, "manifest": digest(plan), "expires": stamp(plan["expires"])}
                )
            )
        return
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        audit = args.command.startswith("verify")
        result = verify(root, mode) if audit else run(root, mode)
        if args.stack:
            result["stack"] = stack_check(root, result, not audit)
    finally:
        os.close(fd)
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, EOFError, ImportError) as exc:
        raise SystemExit(
            f"Stopped. Retain this workspace and use the same command to resume. {exc}"
        ) from exc
