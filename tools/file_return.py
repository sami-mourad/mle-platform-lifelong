"""Collect a versioned output after a denied upload and a lost commit response, locally."""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import re
import secrets
import socket
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import attended_edge as edge
import edge_worker_job as job
import file_image
import live_storage
import staged_edge
from edge_worker import prepare, verify_training
from live_worker import docker

from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.versioned_s3 import (
    PREFIX_BYTES,
    VersionedStore,
    client,
    reader,
    verify_controls,
)
from mle_platform.loop.worker import MODEL, RECEIPT, _read

INTERRUPTED_BODY = 74
COMMITTED_WITHOUT_ACK = 75
COLLECTED_WITHOUT_ACK = 76
ACCOUNTING = "local-cgroup/v1"


@contextmanager
def ledger(control: Path, *, new: bool = False) -> Iterator[sqlite3.Connection]:
    """One controller-owned database per attempt, never mounted into a worker."""
    if new:
        control.mkdir(mode=0o700, parents=True, exist_ok=False)
    path = job.location(control, Path("controller.db"))
    uri = path.as_uri() + ("?mode=rwc" if new else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if new:
            db.execute("CREATE TABLE records (name TEXT PRIMARY KEY, payload BLOB NOT NULL)")
        yield db


def save(db: sqlite3.Connection, name: str, value: Record) -> None:
    try:
        db.execute("INSERT INTO records VALUES (?,?)", (name, encode(value)))
    except sqlite3.IntegrityError as exc:
        raise ValueError("duplicate or conflicting publication") from exc


def record(db: sqlite3.Connection, name: str) -> Record:
    row = db.execute("SELECT payload FROM records WHERE name=?", (name,)).fetchone()
    require(row, "missing controller record")
    data: Record = json.loads(row[0])
    require(isinstance(data, dict) and row[0] == encode(data), "invalid controller record")
    return data


def assigned(db: sqlite3.Connection) -> Record:
    plan = record(db, "plan")
    train, score = record(db, "train"), record(db, "evaluate")
    require(
        train["manifest"] == plan["train"]
        and score["manifest"] == plan["evaluate"]
        and train["provider"] != score["provider"],
        "changed provider assignment",
    )
    assignment = dict(
        **plan,
        trainer=train["provider"],
        evaluator=score["provider"],
        checkpoint_usage=record(db, "checkpoint"),
    )
    if "accounting" in plan:
        require(
            plan["accounting"] == ACCOUNTING
            and plan["meter"] == digest(file_image.METER)
            and plan["cpu"] == 0.5
            and plan["memory_mib"] == 128
            and plan["pids"] == 32
            and plan["network"] == "none",
            "unexpected resource plan",
        )
        phases = {
            "checkpoint": assignment["checkpoint_usage"],
            "resume": record(db, "resume"),
            "evaluate": record(db, "validation"),
        }
        assignment["resources"] = resource_summary(phases)
    return assignment


def validate_counters(usage: Record) -> None:
    names = (
        "cpu_usec",
        "peak_memory_bytes",
        "memory_limit_bytes",
        "pids_limit",
        "cpu_quota_usec",
        "cpu_period_usec",
    )
    require(
        all(type(usage.get(k)) is int and usage[k] > 0 for k in names)
        and usage["peak_memory_bytes"] <= usage["memory_limit_bytes"] == 128 * 1024**2
        and usage["pids_limit"] == 32
        and usage["cpu_quota_usec"] * 2 == usage["cpu_period_usec"],
        "unexpected worker resources",
    )


def resource_summary(phases: Record) -> Record:
    """Each start must have a fresh cgroup. Never count a cumulative counter twice."""
    require(set(phases) == {"checkpoint", "resume", "evaluate"}, "incomplete accounting")
    for stats in phases.values():
        validate_counters(stats)
        require(re.fullmatch("[0-9a-f]{64}", str(stats.get("cgroup"))), "missing cgroup identity")
    require(len({x["cgroup"] for x in phases.values()}) == len(phases), "reused cgroup")
    return dict(
        phases=phases,
        cpu_usec=sum(x["cpu_usec"] for x in phases.values()),
        peak_memory_bytes=max(x["peak_memory_bytes"] for x in phases.values()),
    )


def checkpoint_usage(counters: str) -> Record:
    """Decode an individual cgroup observation, including the read-only probe."""
    cpu = re.search(r"^usage_usec ([0-9]+)$", counters, re.MULTILINE)
    if cpu is None or len(counters.splitlines()) < 5:
        raise ValueError("missing cgroup v2 counters")
    peak, memory, pids, limits = counters.splitlines()[-4:]
    quota, period = map(int, limits.split())
    usage = dict(
        cpu_usec=int(cpu[1]),
        peak_memory_bytes=int(peak),
        memory_limit_bytes=int(memory),
        pids_limit=int(pids),
        cpu_quota_usec=quota,
        cpu_period_usec=period,
    )
    validate_counters(usage)
    return usage


def observe(control: Path, kind: str, manifest: str, phase: str, provider: str) -> None:
    """Bind each container to its manifest outside the worker mounts before launch."""
    require(
        kind in {"train", "evaluate"} and re.fullmatch(r"[0-9a-f]{64}", provider),
        "invalid provider",
    )
    observed = dict(manifest=manifest, provider=provider)
    with ledger(control) as db:
        plan = record(db, "plan")
        require(plan[kind] == manifest, "changed provider or stage")
        if phase == "created":
            if kind == "evaluate":
                require(record(db, "train")["provider"] != provider, "provider reused")
            save(db, kind, observed)
            return
        require(
            (
                (phase == "checkpoint" and kind == "train")
                or (phase == "complete" and plan.get("accounting") == ACCOUNTING)
            )
            and record(db, kind) == observed,
            "changed provider or stage",
        )
    name = (
        "checkpoint" if phase == "checkpoint" else ("resume" if kind == "train" else "validation")
    )
    identity = None
    if plan.get("accounting") == ACCOUNTING:
        inode = docker("exec", provider, "/usr/bin/stat", "-c", "%i", "/sys/fs/cgroup")
        require(inode.isdigit() and int(inode) > 0, "missing cgroup identity")
        identity = digest(inode)
    counters = docker(
        "exec",
        provider,
        "/usr/bin/cat",
        "/sys/fs/cgroup/cpu.stat",
        "/sys/fs/cgroup/memory.peak",
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/pids.max",
        "/sys/fs/cgroup/cpu.max",
    )
    with ledger(control) as db:
        usage = checkpoint_usage(counters)
        if identity is not None:
            usage["cgroup"] = identity
        require(
            record(db, kind) == observed and record(db, "plan") == plan, "changed provider or stage"
        )
        save(db, name, usage)


def partial_put(request: Any, *, port: int, bucket: str, payload: bytes, **_: Any) -> None:
    """Send only the first half of a prepared create-only PUT to the disposable store."""
    path = f"/{bucket}/ratings/receipt"
    headers = request.headers
    size = PREFIX_BYTES + len(payload)
    require(
        request.method == "PUT"
        and request.url == f"http://127.0.0.1:{port}{path}"
        and headers.get("If-None-Match") == b"*"
        and headers.get("Expect") == b"100-continue"
        and headers.get("Content-Length") == str(size)
        and "Transfer-Encoding" not in headers
        and "Host" not in headers,
        "unexpected receipt upload",
    )
    raw = request.body.read(size + 1)
    require(
        len(raw) == size and raw[PREFIX_BYTES:] == payload and size // 2 > PREFIX_BYTES,
        "unexpected receipt envelope",
    )
    # Reuse boto3's exact signed headers. Require an actual interim response before cutting
    # the upload. Only a completed send of the prefix can produce the expected exit code.
    with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as connection:
        connection.putrequest("PUT", path, skip_accept_encoding=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        sock = connection.sock
        if sock is None:
            raise RuntimeError("no upload socket")
        with sock.makefile("rb") as stream:
            require(
                stream.readline(128) == b"HTTP/1.1 100 Continue\r\n"
                and stream.readline(128) == b"\r\n",
                "store did not invite receipt upload",
            )
            sock.sendall(raw[: size // 2])
            sock.shutdown(socket.SHUT_WR)
    raise SystemExit(INTERRUPTED_BODY)


def partial_upload(port: int, credentials: Record, bucket: str, payload: bytes) -> None:
    with closing(client(port, credentials)) as s3:
        s3.meta.events.register_last(
            "before-send.s3.PutObject",
            partial(partial_put, port=port, bucket=bucket, payload=payload),
        )
        VersionedStore(s3, bucket, "ratings").put("receipt", payload)
        raise RuntimeError("expected partial transfer")


def interrupted_upload(port: int, credentials: Record, bucket: str, payload: bytes) -> None:
    """Fault injection confined to a child process with a one-key temporary identity."""

    def lose_ack(http_response: Any, parsed: Record, **_: Any) -> None:
        require(http_response.status_code == 200 and parsed.get("VersionId"), "no version created")
        raise SystemExit(COMMITTED_WITHOUT_ACK)

    with closing(client(port, credentials)) as s3:
        s3.meta.events.register_last("after-call.s3.PutObject", lose_ack)
        VersionedStore(s3, bucket, "ratings").put("receipt", payload)
        raise RuntimeError("expected uploader to exit before delivery")


def writer_session(port: int, sts: Any, bucket: str) -> Record:
    policy = dict(
        Version="2012-10-17",
        Statement=[
            dict(
                Effect="Allow",
                Action=["s3:PutObject", "s3:PutObjectRetention"],
                Resource=[f"arn:aws:s3:::{bucket}/ratings/receipt"],
            )
        ],
    )
    session = sts.assume_role(
        RoleArn="arn:aws:iam::123456789012:role/local-return",
        RoleSessionName="upload-" + secrets.token_hex(8),
        DurationSeconds=900,
        Policy=encode(policy).decode(),
    )
    credentials: Record = session["Credentials"]
    require(
        credentials["SessionToken"]
        and 0 < (credentials["Expiration"] - datetime.now(UTC)).total_seconds() <= 905,
        "unexpected STS lifetime",
    )
    with closing(client(port, credentials)) as writer:
        live_storage.denied(writer.get_object, Bucket=bucket, Key="ratings/model")
        live_storage.denied(writer.put_object, Bucket=bucket, Key="ratings/model", Body=b"wrong")
    return credentials


def inventory(store: VersionedStore, model_token: str) -> str:
    """The host owns a private single-attempt bucket. Never select an arbitrary latest result."""
    keys = store.inventory()
    require([key for key, _ in keys] == ["model", "receipt"], "missing or ambiguous return")
    require(keys[0][1] == model_token, "model version changed")
    return keys[1][1]


def reconcile(store: VersionedStore, model_token: str, receipt: bytes) -> tuple[str, bool]:
    """Resolve an uncertain write by a conditional create and a verified inventory."""
    try:
        created = store.put("receipt", receipt)
    except ValueError as exc:
        if str(exc) != "precondition failed":
            raise
        created = None
    token = inventory(store, model_token)
    require(created is None or created == token, "unexpected receipt version")
    require(store.read("receipt", token) == receipt, "conflicting receipt")
    return token, created is not None


def pinned(port: int, sts: Any, bucket: str, key: str, token: str) -> bytes:
    name = "ratings/" + key
    with closing(reader(port, sts, bucket, name, json.loads(token)["version"])) as restricted:
        live_storage.denied(restricted.get_object, Bucket=bucket, Key=name)
        return VersionedStore(restricted, bucket, "ratings").read(key, token)


def validate_claim(db: sqlite3.Connection, claim: Record, snapshot: str) -> None:
    assignment = assigned(db)
    require(assignment["snapshot"] == snapshot, "stale snapshot")
    require(digest(assignment) == claim["assignment"], "changed assignment")
    require(
        digest(claim["training"]) == assignment["training_receipt"]
        and digest(claim["validation"]) == assignment["validation_receipt"]
        and claim["format"] == "file-return/v1"
        and type(claim["credits"]) is int
        and claim["credits"] == 1,
        "wrong File job",
    )


def accept(
    control: Path, expected: Record, model: bytes, receipt: bytes, current_snapshot: str
) -> None:
    with ledger(control) as db:
        validate_claim(db, expected, current_snapshot)
        require(receipt == encode(expected), "untrusted receipt")
        require(sha256(model).hexdigest() == expected["training"]["model"], "incompatible model")
        save(db, "accepted", expected)


def verify_claim(control: Path, trusted_digest: str) -> Record:
    """Read back from the committed ledger using the independently retained receipt digest."""
    with ledger(control) as db:
        claim = record(db, "accepted")
        require(digest(claim) == trusted_digest, "unexpected accepted receipt")
        validate_claim(db, claim, record(db, "plan")["snapshot"])
        return dict(
            receipt=trusted_digest,
            assignment=claim["assignment"],
            candidate=claim["training"]["model"],
            status="candidate",
        )


def commit_then_exit(
    control: Path, expected: Record, model: bytes, receipt: bytes, snapshot: str
) -> None:
    accept(control, expected, model, receipt, snapshot)
    os._exit(COLLECTED_WITHOUT_ACK)


def check_recovery(
    control: Path, expected: Record, model: bytes, receipt: bytes, snapshot: str
) -> None:
    original = verify_claim(control, digest(expected))
    wrong = json.loads(receipt)
    wrong["training"]["binding"]["trial"] = "other"
    live_storage.refused(
        lambda: accept(control, wrong, model, encode(wrong), snapshot), "wrong File job"
    )
    live_storage.refused(
        lambda: accept(control, expected, model, receipt, snapshot),
        "duplicate or conflicting publication",
    )
    require(verify_claim(control, digest(expected)) == original, "accepted result changed")


def subprocess_check(target: Callable[..., None], args: tuple[Any, ...], code: int) -> None:
    proc = multiprocessing.get_context("spawn").Process(target=target, args=args)
    proc.start()
    try:
        proc.join(timeout=40)
        require(proc.exitcode == code, "unexpected process exit")
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=5)
        proc.close()


def transport(
    port: int,
    s3: Any,
    sts: Any,
    control: Path,
    expected: Record,
    model: bytes,
    source: Path,
) -> Record:
    bucket = "lifelong-" + secrets.token_hex(10)
    s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    store = VersionedStore(s3, bucket, "ratings")
    token = store.put("model", model)
    expected = dict(expected, model_version=digest(token))
    receipt = encode(expected)
    # A read-only identity attempts the same create-only upload that will later succeed.
    with closing(
        reader(port, sts, bucket, store.name("model"), json.loads(token)["version"])
    ) as ro:
        restricted = VersionedStore(ro, bucket, "ratings")
        denied = live_storage.denied(lambda: dict(token=restricted.put("receipt", receipt)))
    require(store.inventory() == [("model", token)], "failed upload changed the store")
    live_storage.refused(lambda: inventory(store, token), "missing or ambiguous return")
    live_storage.refused(
        lambda: verify_claim(control, digest(expected)), "missing controller record"
    )
    # Pass the one-key session through a child process pipe, never a command line or file.
    upload = (port, writer_session(port, sts, bucket), bucket, receipt)
    subprocess_check(partial_upload, upload, INTERRUPTED_BODY)
    require(store.inventory() == [("model", token)], "partial upload changed the store")
    live_storage.refused(lambda: inventory(store, token), "missing or ambiguous return")
    live_storage.refused(
        lambda: verify_claim(control, digest(expected)), "missing controller record"
    )
    subprocess_check(interrupted_upload, upload, COMMITTED_WITHOUT_ACK)
    # The parent has no receipt token. Retrying a conditional create cannot overwrite a winner.
    commit, created = reconcile(store, token, receipt)
    require(not created, "retry duplicated the receipt")
    live_storage.refused(lambda: reconcile(store, token, b"conflicting"), "conflicting receipt")
    received = pinned(port, sts, bucket, "receipt", commit)
    returned = pinned(port, sts, bucket, "model", token)
    snapshot = edge.snapshot(source.absolute())["input_digest"]
    live_storage.refused(
        lambda: accept(control, expected, returned, received, "stale"), "stale snapshot"
    )
    live_storage.refused(
        lambda: accept(control, expected, returned, encode(dict(expected, credits=2)), snapshot),
        "untrusted receipt",
    )
    live_storage.refused(
        lambda: accept(control, expected, b"{}", received, snapshot), "incompatible model"
    )
    live_storage.refused(
        lambda: verify_claim(control, digest(expected)), "missing controller record"
    )
    require(inventory(store, token) == commit, "version drift before collection")
    args = (control, expected, returned, received, snapshot)
    subprocess_check(commit_then_exit, args, COLLECTED_WITHOUT_ACK)
    subprocess_check(check_recovery, args, 0)
    require(inventory(store, token) == commit, "version drift during collection")
    return dict(
        upload_denied=denied,
        incomplete_collection="refused",
        interrupted_put=dict(
            interim_status=100,
            declared_bytes=PREFIX_BYTES + len(receipt),
            sent_bytes=(PREFIX_BYTES + len(receipt)) // 2,
            child_exit=INTERRUPTED_BODY,
            receipt_versions=0,
            collection="refused",
        ),
        injected_child_exit=COMMITTED_WITHOUT_ACK,
        collector_exit=COLLECTED_WITHOUT_ACK,
        verified_after_restart=True,
        conditional_retry="precondition failed",
        writer_model_read_and_write="403 AccessDenied",
        model_versions=1,
        receipt_versions=1,
        pinned_receipt=digest(commit),
        pinned_model=digest(token),
        receipt=digest(expected),
        refused=[
            "conflicting retry",
            "stale snapshot",
            "changed credits",
            "incompatible model",
            "wrong job after restart",
            "duplicate",
        ],
        collected=1,
    )


def run(source: Path, reference: Path, image: str, control: Path | None = None) -> Record:
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "expected an immutable image ID")
    ref = json.loads(_read(reference))
    data = edge.snapshot(source.absolute())
    require(
        ref["image"] == image
        and ref["input_digest"] == data["input_digest"]
        and ref["revision"] == job.revision()
        and ref["build_context"] == sha256(file_image.build_context()).hexdigest()
        and ref["activated"] is False
        and ref["runtime_bind_mount"] is False,
        "incompatible File report",
    )
    inspected = file_image.inspect(image)
    require(inspected["Id"] == image, "unexpected image")
    file_image.validate_image(file_image.inspect("python:3.13-slim"), inspected)
    trial = secrets.token_hex(16)
    train, score, model = prepare(data, image, 1, trial)
    metrics = dict(
        manifest=digest(score), model=digest(model), evaluation=job.evaluate(score["rows"], model)
    )
    require(
        ref["candidate"] == digest(model)
        and ref["evaluation"] == metrics["evaluation"]
        and ref["rows"] == len(train["rows"]) == 19413,
        "independent fit disagrees",
    )
    persistent = control is not None
    with TemporaryDirectory() as work, live_storage.disposable() as (port, s3, sts):
        preflight = live_storage.exercise(port, s3, sts, b"synthetic")
        verify_controls(preflight)
        raw, storage = staged_edge.staged(port, s3, sts, encode(train))
        require(raw == encode(train), "wrong training manifest")
        base = Path(work).resolve()
        control = control.absolute() if control else base / "control"
        fit, evaluate = base / "fit", base / "evaluate"
        training = job.result(train, model)
        plan = dict(
            accounting=ACCOUNTING,
            meter=digest(file_image.METER),
            training_receipt=digest(training),
            validation_receipt=digest(metrics),
            trial=trial,
            snapshot=data["input_digest"],
            revision=job.revision(),
            image=image,
            input_version=storage["version_digest"],
            train=digest(train),
            evaluate=digest(score),
            candidate=digest(model),
            cpu=0.5,
            memory_mib=128,
            pids=32,
            network="none",
        )
        with ledger(control, new=True) as db:
            save(db, "plan", plan)
        trainer, result = file_image.execute(
            fit, image, json.loads(raw), observe=partial(observe, control, "train", digest(train))
        )
        verify_training(fit, train, model, data["input_digest"])
        require(
            result["receipt"] == digest(training)
            and result["resumed_from"] == len(train["rows"]) // 2,
            "unverified training outcome",
        )
        score["model"] = json.loads(edge.read(fit, str(MODEL)))
        evaluator, validation = file_image.execute(
            evaluate, image, score, observe=partial(observe, control, "evaluate", digest(score))
        )
        require(
            evaluator != trainer
            and validation["receipt"] == digest(metrics)
            and edge.read(evaluate, str(job.METRICS)) == encode(metrics),
            "unverified evaluation outcome",
        )
        with ledger(control) as db:
            assignment = assigned(db)
            usage = assignment["checkpoint_usage"]
            resources = assignment["resources"]
            require(
                encode(assignment)
                == encode(
                    dict(
                        **plan,
                        trainer=trainer,
                        evaluator=evaluator,
                        checkpoint_usage=usage,
                        resources=resources,
                    )
                ),
                "changed provider assignment",
            )
        expected = dict(
            assignment=digest(assignment),
            training=training,
            validation=metrics,
            credits=1,
            format="file-return/v1",
        )
        require(edge.read(fit, str(RECEIPT)) == encode(training), "training receipt changed")
        report = transport(
            port,
            s3,
            sts,
            control,
            expected,
            edge.read(fit, str(MODEL)),
            source,
        )
    return dict(
        scope="local CPU File image and disposable loopback S3, interrupted PUT and injected lost acknowledgement",
        activated=False,
        persistent_control=persistent,
        cloud=False,
        billed_cost=None,
        boto3=preflight["boto3"],
        preflight=digest(preflight),
        session_seconds=900,
        storage=storage,
        image=image,
        reference=digest(ref),
        worker_revision=job.revision(),
        snapshot=data["input_digest"],
        rows=len(train["rows"]),
        resumed_from=result["resumed_from"],
        checkpoint_usage=usage,
        resources=resources,
        meter=plan["meter"],
        trainer=digest(trainer),
        evaluator=digest(evaluator),
        assignment=digest(assignment),
        candidate=digest(model),
        evaluation=metrics["evaluation"],
        training_receipt=digest(training),
        validation_receipt=digest(metrics),
        result=report,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument("reference", type=Path, nargs="?")
    parser.add_argument("--image")
    parser.add_argument("--control", type=Path)
    parser.add_argument("--verify", help="Read the local ledger with a trusted receipt digest")
    parser.add_argument("--allow-local-stage", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if args.verify is not None:
        if (
            args.control is None
            or args.source
            or args.reference
            or args.image
            or args.allow_local_stage
        ):
            parser.error("--verify requires only --control and a trusted receipt digest")
        result = verify_claim(args.control.absolute(), args.verify)
    else:
        if not (args.source and args.reference and args.image and args.allow_local_stage):
            parser.error("supply source, reference, --image and --allow-local-stage")
        result = run(args.source, args.reference, args.image, args.control)
    print(json.dumps(result, indent=2, allow_nan=False))
