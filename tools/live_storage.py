"""Calibrate a private S3 instance with synthetic data before admitting one local receipt."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from threading import Barrier
from typing import Any

from mle_platform.loop.evidence import Record, digest, require
from mle_platform.loop.localstack import MAX_BYTES
from mle_platform.loop.versioned_s3 import (
    IMAGE,
    SCHEMA,
    SCOPES,
    VersionedStore,
    client,
    reader,
    verify_controls,
)
from mle_platform.orchestration.cycles import DOCKER


@contextmanager
def disposable() -> Iterator[tuple[int, Any, Any]]:
    keys = dict(AccessKeyId=secrets.token_hex(9), SecretAccessKey=secrets.token_hex(20))
    env = dict(
        os.environ, RUSTFS_ACCESS_KEY=keys["AccessKeyId"], RUSTFS_SECRET_KEY=keys["SecretAccessKey"]
    )
    tag = os.environ.get("LIFELONG_CYCLE")
    args = [
        *DOCKER,
        "run",
        "--rm",
        "--pull=never",
        "--cap-drop=ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/data:rw,uid=10001,gid=10001,mode=0700,size=192m",
        "-d",
        "-e",
        "RUSTFS_ACCESS_KEY",
        "-e",
        "RUSTFS_SECRET_KEY",
        "-e",
        "RUSTFS_CONSOLE_ENABLE=false",
        "-p",
        "127.0.0.1::9000",
        *(["--label", "lifelong.cycle=" + tag] if tag else []),
        IMAGE,
    ]
    instance = subprocess.check_output(args, env=env, text=True, timeout=45).strip()
    try:
        address = subprocess.check_output(
            [*DOCKER, "port", instance, "9000/tcp"], text=True, timeout=10
        ).strip()
        ip, mapped = address.split(":")
        require(ip == "127.0.0.1", "nonlocal storage endpoint")
        port = int(mapped)
        errors = import_module("botocore.exceptions")
        with closing(client(port, keys)) as s3, closing(client(port, keys, "sts")) as sts:
            for attempt in range(90):
                try:
                    s3.list_buckets()
                    break
                except (errors.ConnectionClosedError, errors.EndpointConnectionError):
                    if attempt == 89:
                        raise
                    time.sleep(0.25)
            yield port, s3, sts
    finally:
        subprocess.run(
            [*DOCKER, "stop", "-t", "3", instance],
            timeout=20,
            check=True,
            stdout=subprocess.DEVNULL,
        )


def denied(method: Callable[..., Record], **kwargs: Any) -> str:
    """Missing objects, network errors and malformed requests cannot satisfy the gate."""
    errors = import_module("botocore.exceptions")
    try:
        reply = method(**kwargs)
    except errors.ClientError as exc:
        if (
            exc.response["ResponseMetadata"]["HTTPStatusCode"] == 403
            and exc.response["Error"]["Code"] == "AccessDenied"
        ):
            return "403 AccessDenied"
        raise
    if reply.get("Body") is not None:
        reply["Body"].close()
    raise ValueError("storage permitted a forbidden request")


def refused(call: Callable[[], object], expected: str) -> None:
    try:
        call()
    except ValueError as exc:
        require(str(exc) == expected, "wrong storage refusal")
        return
    raise ValueError("storage safety control failed")


def check_scope(
    port: int, s3: Any, sts: Any, bucket: str, scope: str, pins: dict[str, tuple[str, str, bytes]]
) -> Record:
    original, latest, payload = pins[scope]
    key = "receipt"
    name = scope + "/" + key
    version_id = json.loads(original)["version"]
    ref = dict(Bucket=bucket, Key=name)
    pinned = dict(**ref, VersionId=version_id)
    retention = s3.get_object_retention(**pinned)["Retention"]
    require(
        retention["Mode"] == "COMPLIANCE" and retention["RetainUntilDate"] > datetime.now(UTC),
        "retention missing",
    )
    control = denied(s3.delete_object, **pinned, BypassGovernanceRetention=True)
    with closing(reader(port, sts, bucket, name, version_id)) as who:
        store = VersionedStore(who, bucket, scope)
        require(store.read(key, original) == payload, "missing authorized read")
        wrong = {
            peer: denied(
                who.get_object,
                Bucket=bucket,
                Key=peer + "/" + key,
                VersionId=json.loads(v[0])["version"],
            )
            for peer, v in pins.items()
            if peer != scope
        }
        result = dict(
            pinned_read=True,
            foreign=wrong,
            latest=denied(who.get_object, **ref),
            other_version=denied(who.get_object, **ref, VersionId=json.loads(latest)["version"]),
            list_bucket=denied(who.list_objects_v2, Bucket=bucket),
            overwrite=denied(who.put_object, **ref, Body=b"forbidden"),
            write_head=denied(
                who.put_object, Bucket=bucket, Key="authority/head", Body=b"forbidden"
            ),
            delete=denied(who.delete_object, **pinned),
            retention_bypass=control,
        )
        require(store.read(key, original) == payload, "authorized re-read failed")
    return result


def exercise(port: int, s3: Any, sts: Any, payload: bytes) -> Record:
    bucket = "lifelong-" + secrets.token_hex(10)
    s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    require(
        s3.get_bucket_versioning(Bucket=bucket).get("Status") == "Enabled", "versioning missing"
    )
    pins = {}
    for scope in SCOPES:
        store = VersionedStore(s3, bucket, scope)
        sample = secrets.token_bytes(48)
        original = store.put("receipt", sample)
        latest = store.put("receipt", b"later", expected=original)
        pins[scope] = (original, latest, sample)
    checks = {scope: check_scope(port, s3, sts, bucket, scope, pins) for scope in SCOPES}
    journal = VersionedStore(s3, bucket, "ratings")
    key = "challenge"
    first = journal.put(key, b"first")
    refused(lambda: journal.put(key, b"duplicate"), "precondition failed")
    start = Barrier(2, timeout=12)

    def race(value: bytes) -> str | None:
        start.wait()
        try:
            return journal.put(key, value, expected=first)
        except ValueError as exc:
            if str(exc) != "precondition failed":
                raise
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [token for token in pool.map(race, [b"one", b"two"]) if token]
    require(len(winners) == 1, "native CAS lost an update")
    repeated = journal.put(key, b"first", expected=winners[0])
    require(first != repeated, "repeated version")
    refused(lambda: journal.put(key, b"stale", expected=first), "precondition failed")
    inventory = journal.inventory()
    require(
        sorted(v for k, v in inventory if k == key) == sorted([first, winners[0], repeated]),
        "version inventory changed",
    )
    damaged = json.dumps(dict(json.loads(repeated), sha256="0" * 64))
    refused(lambda: journal.read(key, damaged), "damaged S3 payload")
    # All permissions and conditional writes must have passed before the actual bytes enter storage.
    token = journal.put("compaction", payload)
    version_id = json.loads(token)["version"]
    with closing(reader(port, sts, bucket, journal.name("compaction"), version_id)) as principal:
        bound = VersionedStore(principal, bucket, "ratings")
        require(bound.read("compaction", token) == payload, "pinned compaction read failed")
        denied(principal.get_object, Bucket=bucket, Key=journal.name("compaction"))
    return dict(
        schema=SCHEMA,
        image=IMAGE,
        boto3=version("boto3"),
        botocore=version("botocore"),
        scope="Private disposable local S3 with temporary STS sessions, no remote store",
        payload_sha256=sha256(payload).hexdigest(),
        version_token_digest=digest(token),
        cas_authority="native S3",
        race_winners=len(winners),
        versions_in_race=3,
        if_none_match_duplicate_rejected=True,
        native_if_match_stale_rejected=True,
        digest_mismatch_rejected=True,
        pinned_version_read_after_overwrite=True,
        cross_domain_read_rejected=True,
        iam_enforcement="verified",
        retention="COMPLIANCE",
        session_seconds=900,
        unpinned_receipt_denied=True,
        controls=checks,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    payload = b"synthetic"
    if args.receipt:
        with args.receipt.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
    require(0 < len(payload) <= MAX_BYTES, "receipt outside bounds")
    with disposable() as (port, s3, sts):
        report = exercise(port, s3, sts, payload)
    verify_controls(report)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
