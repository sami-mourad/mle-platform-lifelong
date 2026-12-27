"""Test one synthetic identity and a full 900-second local STS session on loopback."""

from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path[:0] = [
        str(Path(__file__).resolve().parent),
        str(Path(__file__).resolve().parents[1] / "src"),
    ]

import federation_rehearsal as identity
import live_storage

from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.loop.versioned_s3 import VersionedStore, client, session_policy

DURATION = 900


def issue(
    sts: Any, assertion: str, key: Any, resource: Record, used: set[str]
) -> tuple[Record, str]:
    """Only the local controller holds issuer and store authority. No hosted exchange."""
    claims = identity.verify(assertion, key, identity.trust_requirements(identity.fixture()))
    owner = identity.principal(claims)
    require(claims["jti"] not in used, "replayed local assertion")
    used.add(claims["jti"])
    credentials = sts.assume_role(
        RoleArn="arn:aws:iam::123456789012:role/local-reader",
        RoleSessionName="review-" + owner[:20],
        DurationSeconds=DURATION,
        Policy=encode(
            session_policy(resource["bucket"], resource["name"], resource["version"])
        ).decode(),
    )["Credentials"]
    remaining = (credentials["Expiration"] - datetime.now(UTC)).total_seconds()
    require(
        credentials["SessionToken"] and DURATION - 10 <= remaining <= DURATION + 5,
        "wrong session duration",
    )
    return credentials, owner


def expired_read(store: VersionedStore, token: str) -> str:
    errors = import_module("botocore.exceptions")
    try:
        store.read("sample", token)
    except errors.ClientError as exc:
        code = exc.response["Error"]["Code"]
        status = exc.response["ResponseMetadata"]["HTTPStatusCode"]
        require(
            (status, code)
            in {
                (403, "AccessDenied"),
                (400, "ExpiredToken"),
                (403, "ExpiredToken"),
                (403, "InvalidAccessKeyId"),
                (403, "InvalidToken"),
            },
            "unexpected expiry response",
        )
        return f"{status} {code}"
    raise ValueError("expired session retained access")


def run() -> Record:
    private = identity.keys.Ed25519PrivateKey.generate()
    key = private.public_key()
    used: set[str] = set()
    bucket = "lifelong-" + secrets.token_hex(10)
    with live_storage.disposable() as (port, s3, sts):
        s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
        root = VersionedStore(s3, bucket, "ratings")
        payload = b"synthetic scoped fixture"
        pin = root.put("sample", payload)
        resource = json.loads(pin)
        denials = {}
        for case, overrides in (
            ("fork", dict(repository="fork/app")),
            ("branch", dict(ref="refs/heads/unreviewed")),
            (
                "expired",
                dict(
                    iat=int(time.time()) - 30, nbf=int(time.time()) - 30, exp=int(time.time()) - 1
                ),
            ),
        ):
            try:
                issue(sts, identity.sign(private, **overrides), key, resource, used)
            except (ValueError, identity.jwt.InvalidTokenError) as exc:
                denials[case] = type(exc).__name__
            else:
                raise ValueError("accepted disallowed identity")
        require(not used, "untrusted exchange attempted")
        assertion = identity.sign(private)
        creds, owner = issue(sts, assertion, key, resource, used)
        live_storage.refused(
            lambda: issue(sts, assertion, key, resource, used), "replayed local assertion"
        )
        deadline = creds["Expiration"]
        start = time.monotonic()
        with closing(client(port, creds)) as scoped:
            reader = VersionedStore(scoped, bucket, "ratings")
            require(reader.read("sample", pin) == payload, "missing positive control")
            refusals = dict(
                unversioned=live_storage.denied(
                    scoped.get_object, Bucket=bucket, Key=resource["name"]
                ),
                list=live_storage.denied(scoped.list_objects_v2, Bucket=bucket),
                approval=live_storage.denied(
                    scoped.put_object, Bucket=bucket, Key="approval/current", Body=b"no"
                ),
                head=live_storage.denied(
                    scoped.put_object, Bucket=bucket, Key="head/current", Body=b"no"
                ),
            )
            print(
                "Scoped positive control passed. Waiting for local expiration at "
                + deadline.isoformat(),
                file=sys.stderr,
                flush=True,
            )
            delay = (deadline - datetime.now(UTC)).total_seconds()
            require(0 < delay <= DURATION + 5, "invalid deadline")
            time.sleep(delay + 2)
            require(datetime.now(UTC) > deadline, "expiration not reached")
            observed = expired_read(reader, pin)
            require(root.read("sample", pin) == payload, "control object changed")
            fresh, same = issue(sts, identity.sign(private), key, resource, used)
            require(same == owner and fresh["AccessKeyId"] != creds["AccessKeyId"], "wrong reissue")
            with closing(client(port, fresh)) as replacement:
                require(
                    VersionedStore(replacement, bucket, "ratings").read("sample", pin) == payload,
                    "renewal failed",
                )
            return dict(
                scope="Synthetic assertions checked by a local controller. Loopback RustFS AssumeRole. No hosted issuer or AWS call.",
                principal=owner,
                resource=digest(resource),
                rejected_before_issue=denials,
                replayed_assertion_refused=True,
                scope_denials=refusals,
                issued_seconds=DURATION,
                elapsed_seconds=round(time.monotonic() - start, 3),
                expiry_utc=deadline.isoformat(),
                expired_read=observed,
                original_read=True,
                control_read=True,
                reissued_read=True,
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-local-session", required=True, action="store_true")
    parser.parse_args()
    print(json.dumps(run(), indent=2))
