"""Fit and evaluate a local candidate in separate, disconnected Docker processes."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import edge_worker_job as job
from live_worker import DOCKER, docker, options

from mle_platform.loop import pod
from mle_platform.loop.evidence import Record, digest, encode, require, validate
from mle_platform.loop.planner import Intent, Ledger
from mle_platform.loop.worker import CHANNEL, CHECKPOINT, MODEL, RECEIPT, _publish, _read

FIELDS = {"case_id", "vector", "prediction_time", "label_time", "label", "label_revision"}


def project(data: Record) -> tuple[list[list[float]], list[list[float]]]:
    validate(data)
    require(
        data["schema"] == "signed-edge/v1" and data["protocol"] == "directed-sign/edge-delay-v1",
        "wrong observation contract",
    )
    indices = [data["feature_names"].index(name) for name in job.FEATURES]

    def split(name: str) -> list[list[float]]:
        result = []
        for row in data[name]:
            require(set(row) == FIELDS, "unexpected input fields")
            values = [row["vector"][i] for i in indices]
            job.bucket(*values)
            result.append([*values, row["label"]])
        return result

    return split("train"), split("evaluation")


def prepare(data: Record, image: str, attempt: int, trial: str) -> tuple[Record, Record, Record]:
    training, evaluation = project(data)
    binding = dict(
        trial=trial,
        attempt=attempt,
        snapshot=data["input_digest"],
        image=image,
        ceiling=1,
        revision=job.revision(),
    )
    half = len(training) // 2
    checkpoint = dict(binding=binding, offset=half, state=job.train(training[:half]))
    train = dict(
        binding=binding,
        kind="train",
        revision=job.revision(),
        rows=training,
        checkpoint=digest(checkpoint),
    )
    # Independently recompute the unbroken fit on the host. No candidate code is loaded.
    model = job.train(training)
    score = dict(
        kind="evaluate",
        binding=binding,
        revision=job.revision(),
        rows=evaluation,
        model=model,
        training_receipt=digest(job.result(train, model)),
    )
    return train, score, model


def verify_training(root: Path, train: Record, expected: Record, current: str) -> None:
    require(train["binding"]["snapshot"] == current, "stale snapshot")
    require(
        _read(job.location(root, RECEIPT)) == encode(job.result(train, expected)), "wrong receipt"
    )
    require(_read(job.location(root, MODEL)) == encode(expected), "wrong model bytes")
    checkpoint = _read(job.location(root, CHECKPOINT))
    require(sha256(checkpoint).hexdigest() == train["checkpoint"], "wrong checkpoint")


def denied(action: Callable[[], object], expected: str) -> None:
    try:
        action()
    except ValueError as exc:
        require(expected in str(exc), "wrong refusal")
    else:
        raise RuntimeError("expected refusal")


def launch(
    root: Path,
    image: str,
    spec: Record,
    *,
    failure: str = "",
    reconcile: Callable[[str], None] | None = None,
) -> tuple[str, Record]:
    manifest = digest(spec)
    kind = spec["kind"]
    for dest, path in job.code().items():
        _publish(root / "runtime" / dest, _read(path), retry=True)
    if failure != "missing":
        _publish(root / (CHANNEL if kind == "train" else job.VALIDATION), encode(spec), retry=True)
    args = options(root, image, manifest, failure="interrupted" if failure == "upload" else "")
    suffix = [image, *pod.command(image, manifest)]
    require(args[-len(suffix) :] == suffix, "unrecognized Docker template")
    args = [
        *args[: -len(suffix)],
        "--mount",
        f"type=bind,src={root}/runtime,dst=/worker,readonly",
        "--entrypoint",
        "python3",
        image,
        "-B",
        "-S",
        "/worker/edge_worker_job.py",
        kind,
        "--manifest",
        manifest,
    ]
    if reconcile:
        args.append("--interrupt")
    # This receipt directory is never mounted in Docker. The same plan always
    # resolves the same provider name, even after a lost create response.
    key = digest([str(root), manifest])
    name = "edge-worker-" + key[:24]
    identity = job.location(root, Path("provider.json"))
    provider = lookup(name)
    if not provider:
        require(not identity.exists(), "provider disappeared before settlement")
        docker("create", "--name", name, "--label", f"edge.trial={key}", *args)
        provider = lookup(name)
    require(provider, "provider could not be reconciled")
    info = json.loads(docker("inspect", provider))[0]
    config = info["HostConfig"]
    require(
        info["Id"] == provider
        and info["Image"] == image
        and info["Config"]["Labels"]["edge.trial"] == key
        and config["NetworkMode"] == "none"
        and config["ReadonlyRootfs"]
        and config["NanoCpus"] == 500_000_000
        and config["Memory"] == 128 * 1024**2
        and config["PidsLimit"] == 32,
        "unexpected provider identity or resources",
    )
    _publish(identity, encode(dict(provider=provider, key=key)), retry=True)
    if reconcile:
        reconcile(provider)
    state = info["State"]["Status"]
    require(state in ("created", "running", "exited"), "provider state requires review")
    if state == "created":
        docker("start", provider)
    marker = job.location(root, Path("interrupted.json"))
    if reconcile and not marker.exists():
        if state != "exited":
            deadline = time.monotonic() + 30
            while not (root / CHECKPOINT).exists():
                if time.monotonic() >= deadline:
                    raise TimeoutError("worker did not checkpoint")
                time.sleep(0.05)
            docker("kill", "--signal=KILL", provider)
        require(
            docker("wait", provider) == "137"
            and not (root / MODEL).exists()
            and not (root / RECEIPT).exists(),
            "unexpected interruption",
        )
        _publish(marker, encode(dict(provider=provider, exit=137)), retry=True)
    if reconcile:
        require(_read(marker) == encode(dict(provider=provider, exit=137)), "interruption mismatch")
        if (
            docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", provider)
            == "exited 137"
        ):
            docker("start", provider)
    status = docker("wait", provider)
    process = subprocess.run(
        [*DOCKER, "logs", "--tail", "5", provider],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    if failure:
        reason = "missing regular file" if failure == "missing" else "Read-only file system"
        require(
            status == "2" and reason in process.stderr and not (root / RECEIPT).exists(),
            "wrong failure control",
        )
        return provider, {}
    if status != "0":
        raise RuntimeError(f"container exit {status} {process.stderr[:500]}")
    response: Record = json.loads(process.stdout)
    return provider, response


def lookup(name: str) -> str:
    value = docker(
        "ps", "--all", "--no-trunc", "--filter", f"name=^/{name}$", "--format", "{{.ID}}"
    )
    require(not value or re.fullmatch("[0-9a-f]{64}", value), "ambiguous provider identity")
    return value


def cleanup(root: Path, train: Record, score: Record) -> None:
    if not root.exists():
        return
    for phase in ("missing", "partial", "fit", "evaluate"):
        key = digest([str(root / phase), digest(score if phase == "evaluate" else train)])
        provider = lookup("edge-worker-" + key[:24])
        if provider:
            info = json.loads(docker("inspect", provider))[0]
            require(
                info["Config"]["Labels"]["edge.trial"] == key
                and info["State"]["Status"] == "exited",
                "unexpected cleanup target",
            )
            docker("rm", provider)
    shutil.rmtree(root)


def exercise(source: Path, directory: Path, image: str | None) -> Record:
    require(directory.resolve() == directory and "," not in str(directory), "unsafe directory")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        directory.stat().st_uid == os.getuid() and not directory.stat().st_mode & 0o022,
        "use a private work directory",
    )
    with job.location(directory, Path("run.lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = job.location(directory, Path("plan.json"))
        if plan.exists():
            saved = json.loads(_read(plan))
            image = image or saved["image"]
            token = saved["token"]
        else:
            image = image or docker("image", "inspect", "python:3.13-slim", "--format", "{{.Id}}")
            token = secrets.token_hex(16)
        require(re.fullmatch("[0-9a-f]{32}", token), "invalid staging token")
        return controller(source, directory, str(image), token)


def controller(source: Path, directory: Path, image: str, token: str) -> Record:
    from temporal_reference.edges import CUTS, load_edges

    require(source.resolve() == source and source.is_file(), "unsafe source path")
    data = load_edges(source, train_cutoff=CUTS[0])
    now = data["train_cutoff"]
    intent = Intent(
        data["input_digest"],
        0,
        len(data["train"]),
        now,
        0,
        1,
        task=f"edge-fit/{image}/{job.revision()}",
    )
    pod.command(image, intent.key)
    _publish(
        directory / "plan.json",
        encode(dict(trial=intent.key, image=image, token=token)),
        retry=True,
    )
    root = job.location(directory, Path("staging-" + token))
    ledger_path = job.location(directory, Path("jobs.db"))
    accepted = job.location(directory, Path("accepted.json"))
    with closing(Ledger(ledger_path, 1)) as ledger:
        action, fence = ledger.wake(intent, now, head=0)
        train, score, model = prepare(data, image, fence, intent.key)
        receipt = job.result(train, model)
        metrics = dict(
            manifest=digest(score),
            model=digest(model),
            evaluation=job.evaluate(score["rows"], model),
        )
        if action != "settled":
            require(action in ("reserve", "reserved", "reconcile"), "job not eligible")
            launch(root / "missing", image, train, failure="missing")
            partial = root / "partial"
            launch(partial, image, train, failure="upload")
            require((partial / MODEL).is_file(), "incomplete upload not exercised")
            denied(
                lambda: verify_training(partial, train, model, intent.snapshot),
                "missing regular file",
            )
            if action != "reconcile":
                ledger.transition(intent, fence, now, phase="submitting")

            def attach(provider: str) -> None:
                require(
                    ledger.wake(intent, now, head=0) == ("reconcile", fence),
                    "duplicate dispatch",
                )
                state, existing = ledger.db.execute(
                    "SELECT state,provider FROM jobs WHERE id=?", (intent.key,)
                ).fetchone()
                if state == "submitted":
                    require(provider == existing, "provider identity changed")
                else:
                    ledger.transition(intent, fence, now, phase="submitted", provider=provider)

            fit = root / "fit"
            provider, response = launch(fit, image, train, reconcile=attach)
            require(
                response == dict(receipt=digest(receipt), resumed_from=len(train["rows"]) // 2),
                "resume not verified",
            )
            denied(lambda: verify_training(fit, train, model, "new-snapshot"), "stale snapshot")
            denied(
                lambda: verify_training(fit, train, dict(model, target="other"), intent.snapshot),
                "wrong receipt",
            )
            verify_training(fit, train, model, intent.snapshot)
            evaluation = root / "evaluate"
            evaluator, outcome = launch(evaluation, image, score)
            require(
                outcome == dict(receipt=digest(metrics))
                and _read(job.location(evaluation, job.METRICS)) == encode(metrics),
                "wrong evaluation receipt",
            )
            current = load_edges(source, train_cutoff=CUTS[0])
            verify_training(fit, train, model, current["input_digest"])
            acceptance = dict(
                provider=provider,
                evaluator=evaluator,
                receipt=receipt,
                metrics=metrics,
                candidate=model,
            )
            _publish(accepted, encode(acceptance), retry=True)
            denied(lambda: _publish(accepted, encode(acceptance), retry=False), "duplicate")
            ledger.transition(
                intent,
                fence,
                now,
                phase="settled",
                provider=provider,
                cost=1,
                result=digest(acceptance),
            )
        require(
            ledger.wake(intent, now, head=0) == ("settled", fence),
            "unsettled job requires reconciliation",
        )
        provider, result, cost = ledger.db.execute(
            "SELECT provider,result,cost FROM jobs WHERE id=?", (intent.key,)
        ).fetchone()
        saved = json.loads(_read(accepted))
        require(
            result == digest(saved)
            and cost == 1
            and saved["provider"] == provider
            and saved["candidate"] == model
            and saved["receipt"] == receipt
            and saved["metrics"] == metrics,
            "invalid acceptance",
        )
    cleanup(root, train, score)
    return dict(
        scope="local disconnected CPU worker, candidate only",
        input_digest=intent.snapshot,
        image=image,
        revision=job.revision(),
        trial=intent.key,
        attempt=fence,
        provider_digest=digest(provider),
        evaluator_digest=digest(saved["evaluator"]),
        fit_rows=len(train["rows"]),
        resumed_from=len(train["rows"]) // 2,
        interrupted_exit=137,
        manifest=digest(train),
        candidate=digest(model),
        accepted=result,
        evaluation=metrics["evaluation"],
        validation_manifest=digest(score),
        credits=cost,
        ceiling=1,
        evaluated_separately=True,
        accepted_once=True,
        rejected=[
            "missing channel",
            "partial upload",
            "stale snapshot",
            "wrong model",
            "duplicate admission",
        ],
        resources=dict(network="none", cpu=0.5, memory_mib=128, pids=32),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--image", help="local image ID, default resolves python:3.13-slim once")
    args = parser.parse_args()
    os.umask(0o077)
    print(
        json.dumps(
            exercise(args.source.absolute(), args.directory.absolute(), args.image),
            indent=2,
            sort_keys=True,
        )
    )
