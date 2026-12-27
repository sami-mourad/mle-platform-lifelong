"""Run a synthetic File-channel job in an isolated, pinned Docker worker on Linux."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from copy import deepcopy
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from mle_platform.loop import pod, worker
from mle_platform.loop.evidence import Record, digest, require
from mle_platform.loop.planner import Intent, Ledger

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]


def docker(*args: str) -> str:
    return subprocess.check_output([*DOCKER, *args], text=True, timeout=30).strip()


def options(root: Path, image: str, manifest: str, *, failure: str = "") -> list[str]:
    command = pod.command(image, manifest)
    require(os.getuid() > 0 and os.getgid() > 0, "run as a non-root WSL user")
    args = [
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=128m",
        "--memory-swap=128m",
        "--pids-limit=32",
        "--cpus=0.5",
        f"--user={os.getuid()}:{os.getgid()}",
    ]
    for name in pod.CHANNELS:
        if name == "input" and failure == "missing":
            continue
        source = root / name
        source.mkdir(exist_ok=True, parents=True)
        require(source.resolve() == source and "," not in str(source), "unsafe mount")
        readonly = name == "input" or (name == "output" and failure == "interrupted")
        args.extend(
            [
                "--mount",
                f"type=bind,src={source},dst=/opt/ml/{name}" + (",readonly" if readonly else ""),
            ]
        )
    return [*args, image, *command]


def execute(
    root: Path,
    image: str,
    manifest: str,
    *,
    failure: str = "",
    reconcile: Callable[[str], None] | None = None,
) -> str:
    name = "mle-worker-" + secrets.token_hex(12)
    container = docker("create", "--name", name, *options(root, image, manifest, failure=failure))
    try:
        # Deliberately discard the provider acknowledgement at the controller.
        # A name lookup must identify this exact attempt before starting it.
        found = docker("inspect", "--format", "{{.Id}} {{.Image}} {{.State.Status}}", name)
        require(found == f"{container} {image} created", "unknown or mismatched attempt")
        if reconcile:
            reconcile(container)
        result = subprocess.run(
            [*DOCKER, "start", "-a", container], timeout=45, capture_output=True, text=True
        )
        status = docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", container)
        if failure:
            cause = "missing regular file" if failure == "missing" else "Read-only file system"
            require(status == "exited 2" and cause in result.stderr, "unexpected control result")
            require(not (root / worker.RECEIPT).exists(), "partial receipt")
            return ""
        if status != "exited 0" or result.returncode != 0:
            raise RuntimeError(f"worker failed ({status}) {result.stderr}")
        return result.stdout.strip()
    finally:
        docker("rm", "-f", container)


def reference(root: Path, manifest: str, dagster: bool) -> str:
    def train_cli() -> str:
        return subprocess.check_output(
            [
                sys.executable,
                "-B",
                "-S",
                "-m",
                "mle_platform.loop.worker",
                "train",
                "--root",
                str(root),
                "--manifest",
                manifest,
            ],
            env={"PYTHONPATH": str(Path(worker.__file__).resolve().parents[2])},
            cwd=root,
            text=True,
            timeout=30,
        ).strip()

    if not dagster:
        return train_cli()
    sdk = import_module("dagster")
    operation = sdk.op(train_cli)

    def replay() -> None:
        operation()

    job = sdk.job(replay)
    return str(job.execute_in_process().output_for_node("train_cli"))


def exercise(tmp: Path, image: str, dagster: bool) -> Record:
    from temporal_reference import demo_snapshot, input_digest

    data = demo_snapshot()
    root = tmp / "worker"
    control = tmp / "control"
    accepted = tmp / "accepted"
    now = data["train_cutoff"]
    intent = Intent(
        data["input_digest"], 0, len(data["train"]), now, 0, 1, task=f"local-fit/{image}"
    )
    with closing(Ledger(tmp / "budget.db", 1)) as ledger:
        action, fence = ledger.wake(intent, now, head=0)
        require(action == "reserve", "expected reservation")
        ticket: Record = {
            "trial": intent.key,
            "attempt": fence,
            "job_id": digest([intent.key, fence]),
            "ceiling": 1,
        }
        manifest = worker.prepare(root, data, **ticket, export_authorized=True)
        require(
            worker.prepare(control, data, **ticket, export_authorized=True) == manifest,
            "input mismatch",
        )
        baseline = reference(control, manifest, dagster)
        execute(root, image, manifest, failure="missing")
        execute(root, image, manifest, failure="interrupted")
        require(
            all((root / p).is_file() for p in (worker.MODEL, worker.CHECKPOINT)),
            "checkpoint missing",
        )

        def admit(snapshot: Record) -> Record:
            return worker.collect(
                root, accepted, snapshot, **ticket, cost=1, trusted_receipt_digest=baseline
            )

        def reject(snapshot: Record, reason: str) -> None:
            try:
                admit(snapshot)
            except ValueError as exc:
                require(reason in str(exc), "unexpected rejection")
            else:
                raise RuntimeError(f"expected refusal ({reason})")

        reject(data, "missing regular file")
        ledger.transition(intent, fence, now, phase="submitting")

        def reconcile(provider: str) -> None:
            require(ledger.wake(intent, now, head=0) == ("reconcile", fence), "unsafe resubmission")
            ledger.transition(intent, fence, now, phase="submitted", provider=provider)

        receipt = execute(root, image, manifest, reconcile=reconcile)
        require(receipt == baseline, "receipt mismatch")
        for path in (worker.CHECKPOINT, worker.MODEL, worker.RECEIPT):
            require(
                (root / path).read_bytes() == (control / path).read_bytes(),
                "different worker bytes",
            )
        stale = deepcopy(data)
        stale["evaluation"][0]["case_id"] = "new-snapshot"
        stale["input_digest"] = input_digest(stale)
        reject(stale, "stale")
        candidate = admit(data)
        reject(data, "duplicate")
        provider = ledger.db.execute(
            "SELECT provider FROM jobs WHERE id=?", (intent.key,)
        ).fetchone()[0]
        ledger.transition(
            intent, fence, now, phase="settled", provider=provider, cost=1, result=receipt
        )
        require(ledger.wake(intent, now, head=0) == ("settled", fence), "duplicate dispatch")
        require(len(list(accepted.iterdir())) == 1, "multiple acceptances")
    spec = pod.specification(image, manifest)
    pod.validate_plan(spec, image=image, manifest=manifest)
    return {
        "scope": "synthetic local File-mode replay, no remote dispatch or activation",
        "image": image,
        "intent": intent.key,
        "manifest": manifest,
        "input_digest": intent.snapshot,
        "job_id": ticket["job_id"],
        "provider_identity_digest": digest(provider),
        "attempt": fence,
        "ceiling": 1,
        "settled_fixture_credits": 1,
        "receipt": receipt,
        "model": digest(candidate),
        "reference": "dagster" if dagster else "direct",
        "control_bytes_match": True,
        "missing_input_refused": True,
        "partial_upload_refused": True,
        "stale_snapshot_refused": True,
        "ambiguous_ack_reconciled": True,
        "accepted": 1,
        "evaluation": worker.evaluate(candidate, data["evaluation"]),
        "offline_pod_plan_digest": digest(spec),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image", required=True, help="trusted local sha256 ID from Dockerfile.worker"
    )
    parser.add_argument(
        "--dagster", action="store_true", help="invoke the same reference CLI via Dagster"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        report = exercise(Path(tmp).resolve(), args.image, args.dagster)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
