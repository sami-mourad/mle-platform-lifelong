"""Build and verify one local CPU image for both signed-rating File hooks."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import secrets
import selectors
import subprocess
import tarfile
import time
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import edge_worker_job as job
from edge_worker import prepare, verify_training
from live_worker import DOCKER, docker, options

from mle_platform.loop import pod
from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.worker import CHANNEL, CHECKPOINT, MODEL, RECEIPT, _publish, _read

BASE = "sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f"
ENTRY = ["python3", "-B", "-S", "/worker/edge_worker_job.py"]
# Keep the cgroup alive after the exact worker command has exited. The controller
# reads the kernel counters, commits them and only then acknowledges completion.
OBSERVER = """import select, subprocess, sys
job = subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True)
sys.stdout.buffer.write(job.stdout)
sys.stdout.flush()
if not select.select([sys.stdin], [], [], 30)[0] or sys.stdin.buffer.readline() != b'ack\\n':
    raise SystemExit(3)
"""
METER = ["python3", "-ISB", "-c", OBSERVER, *ENTRY]
RECIPE = Path(__file__).resolve().parents[1] / "infra/docker/file_image/Dockerfile"
CODE = {"edge_worker_job.py", "mle_platform/loop/evidence.py", "mle_platform/loop/worker.py"}


def build_context() -> bytes:
    """Transmit only the recipe and three reviewed source files with normalized metadata."""
    code = job.code()
    require(set(code) == CODE, "unexpected runtime source")
    blobs = {
        "Dockerfile": _read(RECIPE),
        **{"worker/" + name: _read(path) for name, path in code.items()},
    }
    memory = io.BytesIO()
    with tarfile.open(mode="w", fileobj=memory) as archive:
        for key, content in sorted(blobs.items()):
            header = tarfile.TarInfo(key)
            header.size = len(content)
            header.mode = 0o444
            archive.addfile(header, io.BytesIO(content))
    return memory.getvalue()


def inspect(image: str) -> Record:
    result: Record = json.loads(docker("image", "inspect", image))[0]
    return result


def validate_image(base: Record, candidate: Record) -> None:
    config = candidate["Config"]
    layers = base["RootFS"]["Layers"]
    require(
        base["Id"] == BASE
        and candidate["RootFS"]["Layers"][:-1] == layers
        and config["Entrypoint"] == ENTRY
        and config["User"] == "65532:65532"
        and config["Labels"]["org.lifelong.file.revision"] == job.revision(),
        "unexpected worker image",
    )


def build(base: Record, context: bytes) -> str:
    require(base["Id"] == BASE, "unreviewed local base image")
    name = "localhost/lifelong-file:" + secrets.token_hex(16)
    require(not docker("image", "ls", "--quiet", name), "image tag already exists")
    subprocess.run(
        [
            *DOCKER,
            "build",
            "--pull=false",
            "--network=none",
            "--provenance=false",
            "--build-arg",
            "SOURCE_DATE_EPOCH=0",
            "--build-arg",
            "REVISION=" + job.revision(),
            "--tag",
            name,
            "-",
        ],
        input=context,
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=120,
    )
    return name


def check_channels(
    info: Record,
    image: str,
    root: Path,
    *,
    missing: bool = False,
    measured: list[str] | None = None,
) -> None:
    host = info["HostConfig"]
    mounts = info["Mounts"]
    expected = {f"/opt/ml/{k}": (str(root / k), k != "input") for k in pod.CHANNELS}
    if missing:
        del expected["/opt/ml/input"]
    config = info["Config"]
    if measured is not None:
        require(
            config["Entrypoint"] == METER[:1]
            and config["Cmd"] == METER[1:] + measured
            and config["OpenStdin"]
            and not config["Tty"],
            "unexpected measurement command",
        )
    else:
        require(config["Entrypoint"] == ENTRY, "unexpected worker command")
    require(
        info["Image"] == image
        and info["Config"]["User"] == f"{os.getuid()}:{os.getgid()}"
        and host["NetworkMode"] == "none"
        and host["ReadonlyRootfs"]
        and not host["Privileged"]
        and host["CapDrop"] == ["ALL"]
        and "no-new-privileges" in host["SecurityOpt"]
        and host["NanoCpus"] == 500000000
        and host["Memory"] == 128 * 1024**2
        and host["PidsLimit"] == 32,
        "unsafe worker configuration",
    )
    require(
        len(mounts) == len(expected)
        and all(m["Type"] == "bind" for m in mounts)
        and {m["Destination"]: (m["Source"], m["RW"]) for m in mounts} == expected,
        "unexpected runtime mount",
    )


def measured_run(provider: str, observe: Callable[[str, str], None]) -> Record:
    """Receive one small result from the observer. Keep waits and response size bounded."""
    with subprocess.Popen(
        [*DOCKER, "start", "-a", "-i", provider], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        try:
            assert proc.stdout is not None and proc.stdin is not None
            deadline = time.monotonic() + 45
            line = b""
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                while not line.endswith(b"\n"):
                    require(ready.select(max(0, deadline - time.monotonic())), "worker timeout")
                    chunk = os.read(proc.stdout.fileno(), 1024)
                    require(chunk and len(line) + len(chunk) <= 1024, "missing or oversized result")
                    line += chunk
            result: Record = json.loads(line)
            require(isinstance(result, dict), "invalid measured result")
            observe("complete", provider)
            tail, _ = proc.communicate(b"ack\n", timeout=15)
            require(
                not tail and proc.returncode == 0 and docker("wait", provider) == "0",
                "worker failed",
            )
            return result
        finally:
            if proc.poll() is None:
                proc.kill()


def execute(
    root: Path,
    image: str,
    spec: Record,
    *,
    missing: bool = False,
    observe: Callable[[str, str], None] | None = None,
) -> tuple[str, Record]:
    training = spec["kind"] == "train"
    manifest = digest(spec)
    if not missing:
        _publish(root / (CHANNEL if training else job.VALIDATION), encode(spec), retry=False)
    args = options(root, image, manifest, failure="missing" if missing else "")
    suffix = [image, *pod.command(image, manifest)]
    require(args[-len(suffix) :] == suffix, "unexpected worker command")
    command = [spec["kind"], "--manifest", manifest]
    if training and not missing:
        command.append("--interrupt")
    args = args[: -len(suffix)]
    measured = observe is not None and not missing
    if measured:
        args.extend(["--interactive", "--entrypoint", METER[0], image, *METER[1:], *command])
    else:
        args.extend([image, *command])
    provider = docker("create", *args)
    try:
        info = json.loads(docker("inspect", provider))[0]
        check_channels(info, image, root, missing=missing, measured=command if measured else None)
        if observe is not None:
            observe("created", provider)
        if training and not missing:
            docker("start", provider)
            deadline = time.monotonic() + 30
            while not (root / CHECKPOINT).exists():
                if (
                    time.monotonic() > deadline
                    or docker("inspect", "--format", "{{.State.Running}}", provider) != "true"
                ):
                    raise RuntimeError("checkpoint unavailable")
                time.sleep(0.05)
            require(
                sha256(_read(root / CHECKPOINT)).hexdigest() == spec["checkpoint"],
                "invalid checkpoint",
            )
            if observe is not None:
                observe("checkpoint", provider)
            docker("kill", "--signal=KILL", provider)
            require(
                docker("wait", provider) == "137"
                and not (root / MODEL).exists()
                and not (root / RECEIPT).exists(),
                "unexpected interrupted result",
            )
        if measured and observe is not None:
            return provider, measured_run(provider, observe)
        result = subprocess.run(
            [*DOCKER, "start", "-a", provider], capture_output=True, text=True, timeout=45
        )
        status = docker("wait", provider)
        if missing:
            require(
                status == "2"
                and "missing regular file" in result.stderr
                and not (root / MODEL).exists()
                and not (root / RECEIPT).exists(),
                "missing input was accepted",
            )
            return provider, {}
        require(result.returncode == 0 and status == "0", "worker failed")
        return provider, json.loads(result.stdout)
    finally:
        docker("rm", "-f", provider)


def verify_reference(reference: Record, data: Record, model: Record, metrics: Record) -> None:
    require(
        reference["input_digest"] == data["input_digest"]
        and reference["candidate"] == digest(model)
        and reference["revision"] == job.revision()
        and reference["evaluation"] == metrics["evaluation"]
        and reference["accepted_once"] is True,
        "different reference candidate",
    )


def exercise(source: Path, reference: Path, image: str | None = None) -> Record:
    from temporal_reference.edges import CUTS, load_edges

    data = load_edges(source, train_cutoff=CUTS[0])
    previous = json.loads(_read(reference))
    require(previous["input_digest"] == data["input_digest"], "stale reference snapshot")
    base = inspect("python:3.13-slim")
    context = build_context()
    if image is not None:
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "supply a local immutable image ID")
    name = image or build(base, context)
    candidate = inspect(name)
    validate_image(base, candidate)
    identity = str(candidate["Id"])
    require(image is None or identity == image, "different image resolved")
    trial = digest([identity, data["input_digest"], job.revision()])
    train, score, model = prepare(data, identity, 1, trial)
    metrics = dict(
        manifest=digest(score), model=digest(model), evaluation=job.evaluate(score["rows"], model)
    )
    verify_reference(previous, data, model, metrics)
    with TemporaryDirectory() as temporary:
        work = Path(temporary).resolve()
        execute(work / "missing", identity, train, missing=True)
        root = work / "fit"
        trainer, fit = execute(root, identity, train)
        verify_training(root, train, model, data["input_digest"])
        require(
            fit
            == dict(receipt=digest(job.result(train, model)), resumed_from=len(train["rows"]) // 2),
            "wrong training receipt",
        )
        # Only hand off independently verified bytes to the second process.
        score["model"] = json.loads(_read(root / MODEL))
        evaluator, evaluation = execute(work / "evaluate", identity, score)
        require(
            evaluator != trainer
            and evaluation == dict(receipt=digest(metrics))
            and _read(work / "evaluate" / job.METRICS) == encode(metrics),
            "invalid evaluation",
        )
    return dict(
        scope="one local image, disconnected CPU File hooks, candidate only",
        base=BASE,
        image=identity,
        build_ref=name,
        revision=job.revision(),
        build_context=sha256(context).hexdigest(),
        input_digest=data["input_digest"],
        trial=trial,
        training_receipt=fit["receipt"],
        rows=len(train["rows"]),
        interrupted_exit=137,
        resumed_from=fit["resumed_from"],
        trainer=digest(trainer),
        evaluator=digest(evaluator),
        candidate=digest(model),
        evaluation=metrics["evaluation"],
        validation_receipt=evaluation["receipt"],
        matched_reference=digest(previous),
        missing_channel="refused",
        runtime_bind_mount=False,
        mounts=list(pod.CHANNELS),
        cpu=0.5,
        memory_mib=128,
        network="none",
        activated=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--image", help="reuse an already verified local image by immutable ID")
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(exercise(args.source, args.reference, args.image), indent=2, allow_nan=False))
