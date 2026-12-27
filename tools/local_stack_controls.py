"""Provision an isolated, versioned MinIO bucket and issue one restricted read."""

import json
import os
import secrets
import sys
from contextlib import closing
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, os.environ["STACK_SRC"])

from mle_platform.loop.evidence import Record, digest, encode, require, validate
from mle_platform.loop.versioned_s3 import VersionedStore, client, session_policy


def refusal(method: Any, *, retention: bool = False, **params: Any) -> str:
    """Reject transport failures, missing versions and unrelated client errors."""
    errors = import_module("botocore.exceptions")
    try:
        result = method(**params)
    except errors.ClientError as error:
        reply = error.response
        status = reply["ResponseMetadata"]["HTTPStatusCode"]
        code = reply["Error"]["Code"]
        if retention:
            require(
                (status, code) == (400, "InvalidRequest")
                and "WORM protected" in reply["Error"]["Message"],
                "expected explicit WORM retention refusal",
            )
        else:
            require((status, code) == (403, "AccessDenied"), "expected explicit IAM refusal")
        return f"{status} {code}"
    if "Body" in result:
        result["Body"].close()
    raise ValueError("MinIO allowed a forbidden operation")


def read_refusal(worker: Any, *, listing: bool = False, **params: Any) -> str:
    """Retry one dropped read connection. Never retry writes or count a disconnect as a denial."""
    errors = import_module("botocore.exceptions")
    method = worker.list_objects_v2 if listing else worker.get_object
    try:
        return refusal(method, **params)
    except errors.ConnectionClosedError:
        print("MinIO closed a read probe. Retrying once.", file=sys.stderr)
        return refusal(method, **params)


def protected(s3: Any, obj: Record) -> str:
    retention = s3.get_object_retention(**obj)["Retention"]
    require(
        retention["Mode"] == "COMPLIANCE" and retention["RetainUntilDate"] > datetime.now(UTC),
        "missing retention",
    )
    return refusal(s3.delete_object, **obj, BypassGovernanceRetention=True, retention=True)


def pinned(token: str) -> Record:
    obj = json.loads(token)
    return dict(Bucket=obj["bucket"], Key=obj["name"], VersionId=obj["version"])


def minio_policy(bucket: str, name: str, version: str) -> Record:
    """The pinned MinIO policy parser requires lowercase versionid."""
    policy = session_policy(bucket, name, version)
    # MinIO routes GET with and without an explicit version through the same
    # action. The only Allow still requires the exact object *and* version.
    allow, deny = policy["Statement"]
    require(allow["Action"] == ["s3:GetObjectVersion"], "unexpected read policy")
    allow["Action"] = ["s3:GetObject"]
    deny["Action"].remove("s3:GetObject")
    condition = allow["Condition"]["StringEquals"]
    condition["s3:versionid"] = condition.pop("s3:VersionId")
    return policy


def provision(s3: Any, sts: Any, port: int, fixture: Record) -> tuple[Record, Record]:
    validate(fixture)
    payload = encode(fixture)
    bucket = "lifelong-" + secrets.token_hex(10)
    s3.create_bucket(Bucket=bucket, ObjectLockEnabledForBucket=True)
    require(s3.get_bucket_versioning(Bucket=bucket)["Status"] == "Enabled", "versioning disabled")
    store = VersionedStore(s3, bucket, "day")
    token = store.put("fixture", payload)
    obj = pinned(token)
    lock = protected(s3, obj)
    alt = store.put("fixture", b"not the approved snapshot", expected=token)
    other = VersionedStore(s3, bucket, "gas").put("fixture", b"separate domain")
    policy = minio_policy(bucket, obj["Key"], obj["VersionId"])
    role = sts.assume_role(
        RoleArn="arn:aws:iam::123456789012:role/local-reader",
        RoleSessionName="replay-" + secrets.token_hex(8),
        DurationSeconds=900,
        Policy=encode(policy).decode(),
    )["Credentials"]
    remaining = (role.pop("Expiration") - datetime.now(UTC)).total_seconds()
    require(role["SessionToken"] and 885 < remaining <= 905, "unexpected read grant")
    with closing(client(port, role)) as worker:
        scoped = VersionedStore(worker, bucket, "day")
        require(scoped.read("fixture", token) == payload, "pinned read failed")
        denied = dict(
            unversioned=read_refusal(worker, Bucket=bucket, Key=obj["Key"]),
            other_version=read_refusal(worker, **pinned(alt)),
            other_domain=read_refusal(worker, **pinned(other)),
            list_bucket=read_refusal(worker, listing=True, Bucket=bucket),
            head=refusal(worker.put_object, Bucket=bucket, Key="authority/head", Body=b"no"),
            overwrite=refusal(worker.put_object, Bucket=bucket, Key=obj["Key"], Body=b"no"),
            delete=refusal(worker.delete_object, **obj),
        )
        require(scoped.read("fixture", token) == payload, "approved bytes changed")
    grant = dict(port=port, bucket=bucket, token=token, credentials=role)
    result = dict(
        input=fixture["input_digest"],
        version=digest(token),
        scope=digest(policy),
        seconds=900,
        versioning=True,
        retention="COMPLIANCE",
        root_delete=lock,
        scoped_read=True,
        denied=denied,
    )
    return grant, result


def create() -> None:
    port = int(os.environ["STACK_PORT"])
    keys = dict(
        AccessKeyId=os.environ["MINIO_ROOT_USER"], SecretAccessKey=os.environ["MINIO_ROOT_PASSWORD"]
    )
    fixture = json.loads(Path("fixture.json").read_bytes())
    with closing(client(port, keys)) as s3, closing(client(port, keys, "sts")) as sts:
        grant, result = provision(s3, sts, port, fixture)
    with Path("grant.json").open("xb") as target:
        target.write(encode(grant))
    Path("policy.json").write_bytes(encode(result))


if __name__ == "__main__":
    require(sys.argv[1:] == ["create"], "internal Terraform provisioner only")
    create()
