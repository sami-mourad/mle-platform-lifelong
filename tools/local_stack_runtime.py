"""Private Terraform/MinIO control process. Children receive only their own settings."""

from __future__ import annotations

import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path[:0] = [
        str(Path(__file__).resolve().parent),
        os.environ["STACK_SRC"],
        os.environ["STACK_TEMPORAL"],
    ]

from local_stack import ROOT, checksum
from local_stack_controls import pinned, protected
from local_stack_extension import compare, recent, standalone

from mle_platform.loop.demo import verify, verify_predictions
from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.versioned_s3 import VersionedStore, client
from mle_platform.orchestration.cycles import read, write

TARGET = "terraform_data.evidence"


def check_plan(plan: Record, action: str) -> None:
    changes = [(item["address"], item["change"]["actions"]) for item in plan["resource_changes"]]
    require(
        action in ("create", "delete") and changes == [(TARGET, [action])],
        "unexpected Terraform plan",
    )


def terraform(work: Path, env: dict[str, str], stage: str) -> None:
    def call(*args: str) -> bytes:
        result = subprocess.run(
            [env["STACK_TF"], *args], env=env, cwd=work, timeout=90, capture_output=True
        )
        if result.returncode:
            raise RuntimeError(f"Terraform {args[0]} failed: " + result.stderr.decode()[-2200:])
        return result.stdout

    if stage == "create":
        for name, source in (
            ("main.tf", ROOT / "infra/local_stack/main.tf"),
            ("local_stack_controls.py", ROOT / "tools/local_stack_controls.py"),
            ("versioned_s3.py", ROOT / "src/mle_platform/loop/versioned_s3.py"),
        ):
            (work / name).write_bytes(source.read_bytes())
        (work / "server.sha256").write_text(checksum(Path(env["STACK_MINIO"])))
        call("init", "-input=false", "-no-color")
    args = ["-destroy"] if stage == "delete" else []
    call("plan", "-no-color", "-input=false", "-out=plan", *args)
    check_plan(json.loads(call("show", "-json", "plan")), stage)
    call("apply", "-input=false", "-no-color", "plan")
    if stage == "create":
        call("plan", "-detailed-exitcode", "-no-color", "-input=false")
    else:
        require(not call("state", "list").strip(), "residual Terraform resources")


@contextmanager
def process(
    work: Path, name: str, cmd: list[str], env: dict[str, str]
) -> Iterator[subprocess.Popen[bytes]]:
    with (work / f"{name}.log").open("xb") as log:
        child = subprocess.Popen(
            cmd, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            yield child
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
                try:
                    child.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGTERM)
                    child.wait(timeout=20)


def wait_store(proc: subprocess.Popen[bytes], s3: Any) -> None:
    errors = import_module("botocore.exceptions")
    for _ in range(100):
        require(proc.poll() is None, "local MinIO failed to start")
        try:
            s3.list_buckets()
            return
        except (errors.ConnectionClosedError, errors.EndpointConnectionError):
            pass
        except errors.ClientError as exc:
            response = exc.response
            if response["ResponseMetadata"]["HTTPStatusCode"] != 503 or response["Error"][
                "Code"
            ] not in {
                "XMinioServerNotInitialized",
                "XMinioIAMNotInitialized",
                "XMinioBucketMetadataNotInitialized",
            }:
                raise
        time.sleep(0.2)
    raise TimeoutError("MinIO did not become ready")


def await_job(instance: Any, work: Path, daemon: subprocess.Popen[bytes]) -> str:
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        require(daemon.poll() is None, "daemon exited")
        runs = instance.get_runs()
        require(len(runs) <= 1, "duplicate dispatch")
        if runs and runs[0].is_finished:
            run = runs[0]
            require(
                run.status.value == "SUCCESS" and run.job_name == "local_fixture", "seed job failed"
            )
            require(run.tags.get("dagster/sensor_name") == "on_start", "missing sensor attribution")
            require(
                run.tags.get("dagster/run_key")
                == (os.environ.get("STACK_RETURN") or read(work / "policy.json")["input"]),
                "changed run key",
            )
            return str(run.run_id)
        time.sleep(1)
    raise TimeoutError("sensor failed to settle")


def audit(work: Path, s3: Any, bucket: str, run_id: str) -> tuple[Record, str]:
    result = read(work / "done.json")
    approved = read(work / "approved.json")
    require(approved == read(work / "fixture.json"), "unexpected fixture")
    report = read(work / "replay/trace.json")
    if "STACK_RETURN" in os.environ:
        request = read(work / "return.json")
        require(
            digest(request) == os.environ["STACK_RETURN"]
            and request["replay"] == digest(report)
            and report["format"] == "returned-candidate/v1"
            and report["simulated"] is True
            and request["receipt"] == report["worker_receipt"]
            and digest(request["model"]) == report["journal"]["releases"][1][1],
            "changed return binding",
        )
        replay = verify_predictions(report)
        result["return_pin"] = os.environ["STACK_RETURN"]
    else:
        replay = verify(report)
    require(
        result["replay"]["digest"] == replay["digest"]
        and replay["attempts"] == 5
        and replay["epochs"] == [1, 2, 3],
        "invalid replay",
    )
    require(
        result["parity"] == read(work / "parity.json") and result["parity"]["comparisons"] == 96,
        "missing parity evidence",
    )
    journal = VersionedStore(s3, bucket, "day")
    payload = encode(report)
    token = journal.put("release", payload)
    result["trace_lock"] = protected(s3, pinned(token))
    require(journal.read("release", token) == payload, "release changed")
    result["release_version"] = digest(token)
    result["third_task"] = compare(journal, recent, "recent-v1")
    require(result["third_task"] == standalone(), "session adapters disagree")
    result["run"] = run_id
    result["storage"] = read(work / "policy.json")
    return result, token


def recheck(work: Path, instance: Any, s3: Any, bucket: str, token: str, report: Record) -> None:
    subprocess.run(
        [os.environ["STACK_FEATURES"], "-IB", ROOT / "tools/local_stack_features.py", "verify"],
        cwd=work,
        check=True,
        timeout=90,
    )
    require(read(work / "rechecked.json") == report["parity"], "Feast evidence changed")
    payload = VersionedStore(s3, bucket, "day").read("release", token)
    require(
        digest(token) == report["release_version"]
        and digest(json.loads(payload)) == report["replay"]["digest"],
        "protected release changed",
    )
    runs = instance.get_runs()
    require(
        len(runs) == 1 and runs[0].run_id == report["run"] and runs[0].status.value == "SUCCESS",
        "changed dispatch",
    )
    report["readbacks"] += 1


def exercise(work: Path, hold: bool) -> Record:
    from dagster import DagsterInstance
    from temporal_reference import demo_snapshot

    started = time.monotonic()
    require(
        work == Path.cwd() and work.parent == ROOT / ".artifacts/local-stack",
        "unexpected working directory",
    )
    owner = os.getppid()
    fixture = demo_snapshot()
    write(work / "fixture.json", fixture)
    dag = work / "dagster"
    dag.mkdir()
    (dag / "dagster.yaml").write_text(
        "telemetry:\n  enabled: false\nrun_queue:\n  max_concurrent_runs: 1\n"
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    keys = dict(AccessKeyId=secrets.token_hex(9), SecretAccessKey=secrets.token_hex(20))
    control = dict(
        os.environ,
        STACK_PORT=str(port),
        MINIO_ROOT_USER=keys["AccessKeyId"],
        MINIO_ROOT_PASSWORD=keys["SecretAccessKey"],
        MINIO_BROWSER="off",
        MINIO_UPDATE="off",
        MINIO_CALLHOME_ENABLE="off",
        GOMAXPROCS="2",
    )
    server = [
        control["STACK_MINIO"],
        "server",
        "--quiet",
        "--address",
        f"127.0.0.1:{port}",
        str(work / "objects"),
    ]
    daemon = [
        str(Path(sys.executable).with_name("dagster-daemon")),
        "run",
        "-f",
        str(ROOT / "tools/local_stack_job.py"),
        "-a",
        "defs",
        "--log-level",
        "warning",
    ]
    with process(work, "minio", server, control) as backend, closing(client(port, keys)) as s3:
        wait_store(backend, s3)
        terraform(work, control, "create")
        try:
            bucket = read(work / "grant.json")["bucket"]
            with (
                DagsterInstance.get() as instance,
                process(work, "daemon", daemon, dict(os.environ)) as scheduler,
            ):
                run_id = await_job(instance, work, scheduler)
                report, token = audit(work, s3, bucket, run_id)
                report.update(
                    scope="Synthetic Temporal fixture, real local services, simulated approvals, no live authority.",
                    terraform="1.13.5",
                    minio=control["STACK_MODULE"],
                    minio_sha256=(work / "server.sha256").read_text(),
                    scheduler=version("dagster"),
                    boto3=version("boto3"),
                    sensor="on_start",
                    readbacks=0,
                    second_plan_exit=0,
                    terraform_sha256=checksum(Path(control["STACK_TF"])),
                    terraform_template=checksum(work / "main.tf"),
                    scheduler_requirements=checksum(ROOT / "infra/local_stack/scheduler.txt"),
                    features_requirements=checksum(ROOT / "infra/local_stack/features.txt"),
                    ready_seconds=round(time.monotonic() - started, 3),
                )
                print(
                    "Ready. One sensor run, 96 matching feature values, five verified prediction receipts and three simulated release generations.",
                    flush=True,
                )
                if not hold:
                    recheck(work, instance, s3, bucket, token, report)
                if hold:
                    (work.parent / "ready").touch()
                    print(
                        "Use make down in a second terminal to stop. Private run directory:",
                        work,
                        flush=True,
                    )
                while hold and os.getppid() == owner and not (work.parent / "stop").exists():
                    require(
                        backend.poll() is None and scheduler.poll() is None,
                        "service stopped unexpectedly",
                    )
                    request = work.parent / "request"
                    if request.is_file():
                        nonce = request.read_text()
                        request.unlink()
                        recheck(work, instance, s3, bucket, token, report)
                        write(work.parent / "response.json", dict(nonce=nonce, report=report))
                    time.sleep(1)
            require(len(instance_runs(dag)) == 1, "duplicate job")
        finally:
            terraform(work, control, "delete")
    report["teardown"] = dict(resources=0, services_stopped=True)
    return report


def instance_runs(dag: Path) -> list[Any]:
    from dagster import DagsterInstance

    require(str(dag) == os.environ["DAGSTER_HOME"], "unexpected daemon home")
    with DagsterInstance.get() as instance:
        return list(instance.get_runs())


if __name__ == "__main__":
    directory = Path(os.environ["STACK_HOME"])
    write(directory / "final.json", exercise(directory, sys.argv[1] == "up"))
