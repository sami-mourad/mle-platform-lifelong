"""Loopback-only evidence storage. S3 holds bytes, SQLite serializes publication."""

from __future__ import annotations

import json
import os
import re
from contextlib import closing
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import uuid4

from .evidence import digest, encode, require
from .storage import LocalStore

MAX_BYTES = 16 * 1024 * 1024


def loopback_client(port: int) -> Any:
    """Use the infra extra without discovering ambient profiles, proxies or endpoints."""
    require(type(port) is int and 1 <= port <= 65535, "invalid loopback port")
    session = import_module("botocore.session").Session()
    for name in ("config_file", "credentials_file"):
        session.set_config_variable(name, os.devnull)
    config = import_module("botocore.config").Config(
        connect_timeout=2,
        read_timeout=10,
        retries={"max_attempts": 0},
        proxies={},
        s3={"addressing_style": "path"},
        ignore_configured_endpoint_urls=True,
    )
    sdk = import_module("boto3").Session(botocore_session=session)
    return sdk.client(
        "s3",
        endpoint_url=f"http://127.0.0.1:{port}",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
        config=config,
    )


def _version(response: dict[str, Any]) -> str:
    token = response.get("VersionId")
    if not isinstance(token, str) or token in {"", "null"}:
        raise ValueError("versioned S3 required")
    return token


def _get(client: Any, bucket: str, key: str, version: str, expected: str) -> bytes:
    response = client.get_object(Bucket=bucket, Key=key, VersionId=version)
    with closing(response["Body"]) as body:
        require(_version(response) == version, "wrong S3 version")
        payload = body.read(MAX_BYTES + 1)
    require(
        isinstance(payload, bytes)
        and len(payload) <= MAX_BYTES
        and sha256(payload).hexdigest() == expected,
        "damaged S3 payload",
    )
    return bytes(payload)


def _probe(client: Any, bucket: str) -> None:
    """Destructive capability checks are restricted to a new, random probe key."""
    versioning = client.get_bucket_versioning(Bucket=bucket)
    require(versioning.get("Status") == "Enabled", "versioned S3 required")
    key = f"probes/{uuid4().hex}"
    args = {"Bucket": bucket, "Key": key}
    first = _version(client.put_object(**args, Body=b"one", IfNoneMatch="*"))
    try:
        client.put_object(**args, Body=b"bad", IfNoneMatch="*")
    except client.exceptions.ClientError as exc:
        if (
            exc.response["Error"]["Code"] != "PreconditionFailed"
            or exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412
        ):
            raise
    else:
        raise ValueError("emulator ignored create-only precondition")
    latest = _version(client.put_object(**args, Body=b"two"))
    require(latest != first, "reused S3 version")
    _get(client, bucket, key, first, sha256(b"one").hexdigest())


class LocalStackStore:
    """Trusted single-host Storage port. All writers must share one local journal.

    Only an accepted receipt makes a staged object visible. Losing writes and
    interruptions can leave unreferenced versions in the disposable bucket.
    """

    def __init__(
        self, path: Path, *, domain: str, port: int, bucket: str, retention: str = "none"
    ) -> None:
        require(retention == "none", "retention unsupported")
        require(isinstance(domain, str) and domain.strip(), "domain required")
        require(re.fullmatch(r"mle-drill-[a-f0-9]{16}", bucket), "disposable drill bucket required")
        self.bucket = bucket
        self.client = loopback_client(port)
        self.prefix = f"objects/{digest(domain)}/"
        try:
            _probe(self.client, bucket)
            self.journal = LocalStore(path, domain=digest(["localstack/v1", bucket, domain]))
        except BaseException:
            self.client.close()
            raise

    def put(self, key: str, payload: bytes, *, expected: str | None = None) -> str:
        require(
            isinstance(key, str)
            and key.strip()
            and isinstance(payload, bytes)
            and len(payload) <= MAX_BYTES,
            "invalid object",
        )
        name = f"{self.prefix}{digest(key)}/{uuid4().hex}"
        version = _version(
            self.client.put_object(Bucket=self.bucket, Key=name, Body=payload, IfNoneMatch="*")
        )
        checksum = sha256(payload).hexdigest()
        _get(self.client, self.bucket, name, version, checksum)
        locator = encode({"name": name, "version": version, "sha256": checksum})
        return self.journal.put(key, locator, expected=expected)

    def read(self, key: str, version: str) -> bytes:
        locator = json.loads(self.journal.read(key, version))
        return _get(
            self.client, self.bucket, locator["name"], locator["version"], locator["sha256"]
        )

    def inventory(self) -> list[tuple[str, str]]:
        return self.journal.inventory()

    def close(self) -> None:
        self.journal.close()
        self.client.close()
