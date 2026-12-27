"""Exercise the S3/SQLite port on an isolated LocalStack instance."""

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
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Any

from mle_platform.loop.evidence import require
from mle_platform.loop.localstack import MAX_BYTES, LocalStackStore, _get, loopback_client


def docker(*args: str) -> str:
    return subprocess.check_output(
        ["docker", "--host", "unix:///var/run/docker.sock", *args], text=True, timeout=45
    ).strip()


@contextmanager
def disposable() -> Iterator[int]:
    container = docker(
        "run",
        "--name",
        "lifelong-drill-" + secrets.token_hex(8),
        "--rm",
        "--pull=never",
        *(
            ["--label", "lifelong.cycle=" + os.environ["LIFELONG_CYCLE"]]
            if os.environ.get("LIFELONG_CYCLE")
            else []
        ),
        "-d",
        "-e",
        "SERVICES=s3",
        "-e",
        "DISABLE_EVENTS=1",
        "-p",
        "127.0.0.1::4566",
        "localstack/localstack:3",
    )
    try:
        ip, mapped = docker("port", container, "4566/tcp").split(":")
        require(ip == "127.0.0.1", "nonlocal port mapping")
        yield int(mapped)
    finally:
        docker("stop", "-t", "2", container)


def refusal(operation: Callable[[], object], message: str) -> None:
    try:
        operation()
    except ValueError as exc:
        require(message in str(exc), "unexpected refusal")
    else:
        raise RuntimeError(f"missing refusal for {message}")


def native_if_match(client: Any, bucket: str) -> bool:
    key = "probes/" + secrets.token_hex(16)
    response = client.put_object(Bucket=bucket, Key=key, Body=b"first")
    client.put_object(Bucket=bucket, Key=key, Body=b"second")
    try:
        client.put_object(Bucket=bucket, Key=key, Body=b"stale", IfMatch=response["ETag"])
    except client.exceptions.ClientError as exc:
        if exc.response["Error"]["Code"] == "PreconditionFailed":
            return True
        raise
    return False


def exercise(path: Path, port: int, payload: bytes) -> dict[str, object]:
    bucket = "mle-drill-" + secrets.token_hex(8)

    def open_store(domain: str = "evidence") -> LocalStackStore:
        return LocalStackStore(path, domain=domain, port=port, bucket=bucket)

    with closing(loopback_client(port)) as client:
        errors = import_module("botocore.exceptions")
        for attempt in range(60):
            try:
                client.list_buckets()
                break
            except (errors.ConnectionClosedError, errors.EndpointConnectionError):
                if attempt == 59:
                    raise
                time.sleep(1)
        client.create_bucket(Bucket=bucket)
        refusal(open_store, "versioned S3 required")
        client.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        stale_rejected = native_if_match(client, bucket)

    key = "compaction"
    with closing(open_store()) as store:
        first = store.put(key, payload)
        refusal(lambda: store.put(key, b"overwrite"), "precondition")
        barrier = Barrier(2, timeout=30)

        def contend(candidate: bytes) -> tuple[str, bytes] | None:
            with closing(open_store()) as other:
                barrier.wait()
                try:
                    return other.put(key, candidate, expected=first), candidate
                except ValueError as exc:
                    require("precondition" in str(exc), "unexpected writer error")
                    return None

        with ThreadPoolExecutor(2) as pool:
            winners = [w for w in pool.map(contend, [b"revision-a", b"revision-b"]) if w]
        require(len(winners) == 1, "expected one winner")
        winner, accepted = winners[0]
        refusal(lambda: store.put(key, b"stale", expected=first), "precondition")
        require(store.inventory() == [(key, first), (key, winner)], "inventory mismatch")
        require(store.read(key, winner) == accepted, "wrong winner")
        with closing(open_store("other")) as other:
            refusal(lambda: other.read(key, first), "missing")
        # Directly overwrite the underlying test object outside the port. The
        # reader must still fetch the pinned version, never the current bytes.
        locator = json.loads(store.journal.read(key, first))
        store.client.put_object(Bucket=bucket, Key=locator["name"], Body=b"external")
        require(store.read(key, first) == payload, "read latest instead of pinned")
        refusal(
            lambda: _get(store.client, bucket, locator["name"], locator["version"], "0" * 64),
            "damaged",
        )
        staged = store.client.list_objects_v2(Bucket=bucket, Prefix=store.prefix)["KeyCount"]
        require(staged == 5, "unexpected staging inventory")
    with closing(open_store()) as restored:
        require(restored.read(key, first) == payload, "reopened read failed")
    return {
        "scope": "single host, trusted SQLite journal and disposable loopback S3",
        "boto3": version("boto3"),
        "botocore": version("botocore"),
        "payload_sha256": sha256(payload).hexdigest(),
        "published_versions": 2,
        "unpublished_staged_keys": staged - 2,
        "race_winners": 1,
        "pinned_version_read_after_overwrite": True,
        "digest_mismatch_rejected": True,
        "cross_domain_read_rejected": True,
        "unversioned_bucket_rejected": True,
        "if_none_match_duplicate_rejected": True,
        "native_if_match_stale_rejected": stale_rejected,
        "cas_authority": "SQLite",
        "iam_enforcement": "unverified",
        "retention": "unsupported",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, help="optional non-sensitive local evidence bytes")
    args = parser.parse_args()
    payload = b"evidence"
    if args.receipt:
        with args.receipt.open("rb") as stream:
            payload = stream.read(MAX_BYTES + 1)
        require(0 < len(payload) <= MAX_BYTES, "receipt must be 1 byte to 16 MiB")
    with TemporaryDirectory() as tmp, disposable() as port:
        report = exercise(Path(tmp) / "journal.db", port, payload)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
