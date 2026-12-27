"""Stage a projected signed-ratings job through disposable loopback S3."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import attended_edge as edge
import edge_worker_job as job
import live_storage

from mle_platform.loop.evidence import Record, digest, require
from mle_platform.loop.versioned_s3 import VersionedStore, reader, verify_controls
from mle_platform.loop.worker import _publish, _read


def staged(port: int, s3: Any, sts: Any, payload: bytes) -> tuple[bytes, Record]:
    bucket = "lifelong-" + secrets.token_hex(10)
    s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    store = VersionedStore(s3, bucket, "ratings")
    token = store.put("training", payload)
    later = store.put("training", b"superseded", expected=token)
    version = json.loads(token)["version"]
    later_version = json.loads(later)["version"]
    require(version != later_version, "version reuse")
    name = store.name("training")
    ref = dict(Bucket=bucket, Key=name)
    with closing(reader(port, sts, bucket, name, version)) as scoped:
        bound = VersionedStore(scoped, bucket, "ratings")
        raw = bound.read("training", token)
        require(raw == payload, "authorized read mismatch")
        denied = live_storage.denied
        checks = dict(
            latest=denied(scoped.get_object, **ref),
            other_version=denied(scoped.get_object, **ref, VersionId=later_version),
            overwrite=denied(scoped.put_object, **ref, Body=b"forbidden"),
            delete=denied(scoped.delete_object, **ref, VersionId=version),
            listing=denied(scoped.list_objects_v2, Bucket=bucket),
        )
        require(bound.read("training", token) == raw, "pinned payload changed")
    require(
        store.inventory() == sorted([("training", token), ("training", later)]),
        "unexpected versions",
    )
    return raw, dict(version_digest=digest(token), versions=2, pinned_reads=2, denied=checks)


def operate(root: Path, plan: Record, raw: bytes) -> Record:
    require(sha256(raw).hexdigest() == plan["manifest"], "wrong staged manifest")
    stage = root.parent / "pinned"
    _publish(stage / "job.json", raw, retry=False)
    name = "local-" + secrets.token_hex(12)
    assignment = edge.register(root, name, plan["manifest"])
    stdout = subprocess.check_output(
        [
            sys.executable,
            "-I",
            "-S",
            "-B",
            str(Path(edge.__file__).resolve()),
            "operate",
            str(stage),
            str(root / "returned"),
            "--provider-id",
            name,
            "--manifest",
            plan["manifest"],
        ],
        env={},
        cwd=stage,
        text=True,
        timeout=45,
    )
    observed = json.loads(stdout)
    require(observed["provider_digest"] == assignment["provider_digest"], "wrong operator")
    return edge.observe(root, name, observed["receipt"], observed["credits"])


def match(reference: Record, report: Record) -> None:
    require(
        reference["revision"] == job.revision()
        and reference["input_digest"] == report["snapshot"]
        and reference["rows"] == report["rows"] == 19413
        and reference["candidate"] == report["candidate"]
        and reference["evaluation"] == report["evaluation"]
        and reference["activated"] is report["activated"] is False,
        "File image reference mismatch",
    )


def collect(root: Path, data: Record, reference: Record) -> Record:
    validated = edge.verify(root, data)
    match(reference, validated)
    report = edge.verify(root, data, collect=True)
    require(report == dict(validated, status="collected"), "unexpected accepted result")
    original = edge.read(root, "accepted.json")
    live_storage.refused(
        lambda: edge.verify(root, data, collect=True), "duplicate or conflicting publication"
    )
    require(edge.read(root, "accepted.json") == original, "collection changed")
    return report


def run(source: Path, evidence: Path) -> Record:
    reference = json.loads(_read(evidence))
    data = edge.snapshot(source.absolute())
    require(
        reference["input_digest"] == data["input_digest"]
        and reference["revision"] == job.revision()
        and re.fullmatch("sha256:[0-9a-f]{64}", reference["image"])
        and reference["runtime_bind_mount"] is False
        and reference["activated"] is False,
        "different input or unrecognized reference",
    )
    with TemporaryDirectory() as workspace:
        root = Path(workspace).resolve() / "control"
        with live_storage.disposable() as (port, s3, sts):
            preflight = live_storage.exercise(port, s3, sts, b"synthetic")
            verify_controls(preflight)
            plan = edge.prepare(root, data, allow_local_stage=True)
            payload, storage = staged(port, s3, sts, edge.read(root, "stage/job.json"))
        # The operator starts only after the entire disposable store has stopped.
        observation = operate(root, plan, payload)
        report = collect(root, data, reference)
        require(observation["receipt"] == report["receipt"], "unobserved receipt")
    return dict(
        scope="local projected ratings, disposable loopback S3, automated operator rehearsal",
        preflight=digest(preflight),
        boto3=preflight["boto3"],
        session_seconds=preflight["session_seconds"],
        storage=storage,
        operator="separate process after storage shutdown",
        manifest=plan["manifest"],
        snapshot=report["snapshot"],
        rows=report["rows"],
        receipt=report["receipt"],
        candidate=report["candidate"],
        evaluation=report["evaluation"],
        file_image=reference["image"],
        matched_reference=digest(reference),
        collected=1,
        duplicate="refused",
        activated=False,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("file_report", type=Path)
    parser.add_argument("--allow-local-stage", action="store_true", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(run(args.source, args.file_report), indent=2, allow_nan=False))
