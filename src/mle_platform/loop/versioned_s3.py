"""Local S3 objects with version-pinned reads and native write preconditions."""

from __future__ import annotations

import json
import os
import re
import secrets
from contextlib import closing
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from importlib import import_module
from typing import Any

from .evidence import Record, encode, require
from .localstack import MAX_BYTES, _version

IMAGE = "rustfs/rustfs@sha256:2b7ab5b97481d4670de29826b09999ec809ad94e1825cec39642023477742620"
SCHEMA = "local-s3/2"
SCOPES = ("day", "week", "gas", "ratings")
PREFIX_BYTES = 16


def client(port: int, credentials: Record, service: str = "s3") -> Any:
    """Always use an explicit loopback endpoint, generated keys and no ambient profiles."""
    require(type(port) is int and 0 < port < 65536, "invalid loopback port")
    require(service in ("s3", "sts"), "unexpected service")
    require(
        credentials["AccessKeyId"] and credentials["SecretAccessKey"], "missing local credentials"
    )
    session = import_module("botocore.session").Session()
    for name in ("config_file", "credentials_file"):
        session.set_config_variable(name, os.devnull)
    config = import_module("botocore.config").Config(
        connect_timeout=2,
        read_timeout=10,
        retries={"max_attempts": 0},
        proxies={},
        ignore_configured_endpoint_urls=True,
        s3={"addressing_style": "path"},
        signature_version="s3v4" if service == "s3" else "v4",
    )
    sdk = import_module("boto3").Session(botocore_session=session)
    return sdk.client(
        service,
        region_name="us-east-1",
        endpoint_url=f"http://127.0.0.1:{port}",
        aws_access_key_id=credentials["AccessKeyId"],
        aws_secret_access_key=credentials["SecretAccessKey"],
        aws_session_token=credentials.get("SessionToken"),
        config=config,
    )


def session_policy(bucket: str, name: str, version: str) -> Record:
    require(re.fullmatch(r"lifelong-[0-9a-f]{20}", bucket), "invalid bucket")
    require(re.fullmatch(r"(day|week|gas|ratings)/[a-z0-9-]{1,64}", name), "invalid resource")
    require(re.fullmatch(r"[A-Za-z0-9._-]{6,256}", version), "invalid version")
    return dict(
        Version="2012-10-17",
        Statement=[
            dict(
                Effect="Allow",
                Action=["s3:GetObjectVersion"],
                Resource=[f"arn:aws:s3:::{bucket}/{name}"],
                Condition={"StringEquals": {"s3:VersionId": version}},
            ),
            dict(
                Effect="Deny",
                Action=[
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:DeleteObjectVersion",
                    "s3:BypassGovernanceRetention",
                    "s3:PutObjectRetention",
                ],
                Resource=[f"arn:aws:s3:::{bucket}/*"],
            ),
        ],
    )


def reader(port: int, sts: Any, bucket: str, name: str, version: str) -> Any:
    policy = session_policy(bucket, name, version)
    session = sts.assume_role(
        RoleArn="arn:aws:iam::123456789012:role/local-reader",
        RoleSessionName="read-" + secrets.token_hex(8),
        DurationSeconds=900,
        Policy=encode(policy).decode(),
    )
    credentials = session["Credentials"]
    lifetime = (credentials["Expiration"] - datetime.now(UTC)).total_seconds()
    require(credentials["SessionToken"] and 0 < lifetime <= 905, "unexpected STS lifetime")
    return client(port, credentials)


def checked_response(reply: Record, version: str, checksum: str) -> tuple[bytes, str]:
    with closing(reply["Body"]) as body:
        require(_version(reply) == version, "wrong S3 version")
        raw = body.read(MAX_BYTES + PREFIX_BYTES + 1)
    require(
        PREFIX_BYTES < len(raw) <= MAX_BYTES + PREFIX_BYTES and sha256(raw).hexdigest() == checksum,
        "damaged S3 payload",
    )
    tag = reply["ETag"]
    require(isinstance(tag, str) and re.fullmatch(r'"[0-9a-f]{32}"', tag), "unexpected ETag")
    return raw[PREFIX_BYTES:], tag


class VersionedStore:
    """A Store bound to a single namespace. Supply a scoped STS client for reads."""

    def __init__(self, s3: Any, bucket: str, scope: str):
        require(re.fullmatch(r"lifelong-[0-9a-f]{20}", bucket), "disposable bucket required")
        require(scope in SCOPES, "unknown scope")
        self.s3 = s3
        self.bucket = bucket
        self.prefix = scope + "/"

    def name(self, key: str) -> str:
        require(re.fullmatch(r"[a-z0-9-]{1,64}", key), "invalid key")
        return self.prefix + key

    def _token(self, key: str, version: str, checksum: str) -> str:
        return encode(
            dict(bucket=self.bucket, name=self.name(key), version=version, sha256=checksum)
        ).decode()

    def _get(self, key: str, token: str) -> tuple[bytes, str]:
        info = json.loads(token)
        require(info["name"] == self.name(key) and info["bucket"] == self.bucket, "foreign object")
        reply = self.s3.get_object(Bucket=self.bucket, Key=info["name"], VersionId=info["version"])
        return checked_response(reply, info["version"], info["sha256"])

    def read(self, key: str, version: str) -> bytes:
        return self._get(key, version)[0]

    def put(self, key: str, payload: bytes, *, expected: str | None = None) -> str:
        require(isinstance(payload, bytes) and 0 < len(payload) <= MAX_BYTES, "invalid payload")
        condition = (
            {"IfNoneMatch": "*"} if expected is None else {"IfMatch": self._get(key, expected)[1]}
        )
        # A fresh envelope makes an A -> B -> A write use a different ETag even for equal content.
        raw = secrets.token_bytes(PREFIX_BYTES) + payload
        checksum = sha256(raw).hexdigest()
        try:
            reply = self.s3.put_object(
                Bucket=self.bucket,
                Key=self.name(key),
                Body=raw,
                Metadata={"sha256": checksum},
                ObjectLockMode="COMPLIANCE",
                ObjectLockRetainUntilDate=datetime.now(UTC) + timedelta(hours=1),
                **condition,
            )
        except self.s3.exceptions.ClientError as exc:
            code = exc.response["Error"]["Code"]
            status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
            if (status, code) in {(412, "PreconditionFailed"), (409, "ConditionalRequestConflict")}:
                raise ValueError("precondition failed") from exc
            raise
        result = self._token(key, _version(reply), checksum)
        require(self.read(key, result) == payload, "write verification failed")
        return result

    def inventory(self) -> list[tuple[str, str]]:
        entries = []
        pager = self.s3.get_paginator("list_object_versions")
        for page in pager.paginate(Bucket=self.bucket, Prefix=self.prefix):
            require(not page.get("DeleteMarkers"), "unexpected delete marker")
            for item in page.get("Versions", []):
                key = item["Key"].removeprefix(self.prefix)
                version = _version(item)
                head = self.s3.head_object(
                    Bucket=self.bucket, Key=self.name(key), VersionId=version
                )
                token = self._token(key, version, head["Metadata"]["sha256"])
                self.read(key, token)
                entries.append((key, token))
        return sorted(entries)


def verify_controls(report: Record) -> None:
    """The new path never treats absent, untested or merely application-level checks as IAM."""
    require(
        report.get("schema") == SCHEMA
        and report.get("image") == IMAGE
        and report.get("iam_enforcement") == "verified"
        and report.get("retention") == "COMPLIANCE"
        and report.get("session_seconds") == 900
        and report.get("cas_authority") == "native S3"
        and report.get("race_winners") == 1
        and report.get("versions_in_race") == 3,
        "unexpected storage capability",
    )
    for key in (
        "digest_mismatch_rejected",
        "native_if_match_stale_rejected",
        "if_none_match_duplicate_rejected",
        "cross_domain_read_rejected",
        "pinned_version_read_after_overwrite",
        "unpinned_receipt_denied",
    ):
        require(report.get(key) is True, "missing storage check: " + key)
    checks = report.get("controls", {})
    require(isinstance(checks, dict) and set(checks) == set(SCOPES), "incomplete role checks")
    for name in SCOPES:
        test = checks[name]
        require(test.get("pinned_read") is True, "approved read failed")
        require(
            test.get("foreign") == {peer: "403 AccessDenied" for peer in SCOPES if peer != name},
            "missing cross-domain refusal",
        )
        for case in (
            "latest",
            "other_version",
            "list_bucket",
            "overwrite",
            "write_head",
            "delete",
            "retention_bypass",
        ):
            require(test.get(case) == "403 AccessDenied", "missing S3 refusal: " + case)
