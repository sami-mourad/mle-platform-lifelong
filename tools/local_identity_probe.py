"""Check effective IAM against disposable, network-disabled LocalStack using direct S3 calls."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import closing
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from typing import Any

IMAGE = "localstack/localstack:3"
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
BUCKET = "mle-iam-fabricated-only"
TARGETS = {"day": "purchases/first-day", "week": "purchases/all-week", "gas": "gas/identity"}


def client(service: str, access: str = "test", secret: str = "test") -> Any:
    session = import_module("botocore.session").Session()
    for setting in ("config_file", "credentials_file"):
        session.set_config_variable(setting, os.devnull)
    sdk = import_module("boto3").Session(botocore_session=session)
    config = import_module("botocore.config").Config(
        proxies={},
        s3={"addressing_style": "path"},
        retries={"max_attempts": 0},
        connect_timeout=2,
        read_timeout=10,
        ignore_configured_endpoint_urls=True,
    )
    return sdk.client(
        service,
        endpoint_url="http://127.0.0.1:4566",
        region_name="us-east-1",
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        config=config,
    )


def access_check(s3: Any, key: str, version_id: str | None) -> str:
    params = dict(Bucket=BUCKET, Key=key)
    if version_id:
        params["VersionId"] = version_id
    try:
        answer = s3.get_object(**params)
    except s3.exceptions.ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code == "AccessDenied" and exc.response["ResponseMetadata"]["HTTPStatusCode"] == 403:
            return "denied"
        return f"unexpected-{code}"
    with closing(answer["Body"]) as body:
        expected = key if version_id else "latest"
        if body.read() != expected.encode() or (
            version_id and answer.get("VersionId") != version_id
        ):
            raise RuntimeError("S3 control bytes differ")
    return "read"


def probe() -> dict[str, Any]:
    if os.environ.get("LIFELONG_DISPOSABLE") != "yes" or not Path("/.dockerenv").exists():
        raise RuntimeError("run the isolated Docker wrapper")
    errors = import_module("botocore.exceptions")
    versions = {}
    checks = {}
    with closing(client("s3")) as root, closing(client("iam")) as iam:
        for i in range(60):
            try:
                root.list_buckets()
                iam.list_users()
                break
            except (errors.ConnectionClosedError, errors.EndpointConnectionError):
                if i == 59:
                    raise
                time.sleep(1)
        root.create_bucket(Bucket=BUCKET)
        root.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for name, key in TARGETS.items():
            original = root.put_object(Bucket=BUCKET, Key=key, Body=key.encode())["VersionId"]
            latest = root.put_object(Bucket=BUCKET, Key=key, Body=b"latest")["VersionId"]
            if not original or original == latest or access_check(root, key, original) != "read":
                raise RuntimeError("missing positive root control")
            versions[name] = original
        for name, key in TARGETS.items():
            username = "reader-" + name
            arn = iam.create_user(UserName=username)["User"]["Arn"]

            def resource(k: str) -> str:
                return f"arn:aws:s3:::{BUCKET}/{k}"

            doc = dict(
                Version="2012-10-17",
                Statement=[
                    dict(Effect="Allow", Action="s3:GetObjectVersion", Resource=resource(key)),
                    dict(
                        Effect="Deny",
                        Action="s3:GetObjectVersion",
                        Resource=[resource(k) for k in TARGETS.values() if k != key],
                    ),
                    dict(Effect="Deny", Action="s3:GetObject", Resource=resource("*")),
                ],
            )
            iam.put_user_policy(
                UserName=username,
                PolicyName="read-one-versioned-object",
                PolicyDocument=json.dumps(doc),
            )
            observed = iam.get_user_policy(
                UserName=username, PolicyName="read-one-versioned-object"
            )
            policy_matches = observed["PolicyDocument"] == doc
            time.sleep(1)
            access = iam.create_access_key(UserName=username)["AccessKey"]
            pair = access["AccessKeyId"], access["SecretAccessKey"]
            with closing(client("sts", *pair)) as sts, closing(client("s3", *pair)) as reader:
                matches = sts.get_caller_identity()["Arn"] == arn
                cross = {
                    other: access_check(reader, other_key, versions[other])
                    for other, other_key in TARGETS.items()
                    if other != name
                }
                own = access_check(reader, key, versions[name])
                latest_result = access_check(reader, key, None)
                checks[name] = dict(
                    identity_matches=matches,
                    policy_matches=policy_matches,
                    own_version=own,
                    other_versions=cross,
                    latest=latest_result,
                )
    passed = all(
        c["identity_matches"]
        and c["policy_matches"]
        and c["own_version"] == "read"
        and c["latest"] == "denied"
        and set(c["other_versions"].values()) == {"denied"}
        for c in checks.values()
    )
    return dict(
        scope="isolated emulator, container loopback only, synthetic data",
        enforce_iam_requested=True,
        soft_mode_requested=False,
        iam_effective=passed,
        status="pass" if passed else "unsupported",
        root_pinned_reads=len(versions),
        credentials="disposable IAM users generated by emulator",
        boto3=version("boto3"),
        checks=checks,
    )


def docker(*args: str) -> str:
    return subprocess.check_output([*DOCKER, *args], text=True, timeout=30).strip()


def main() -> int:
    if sys.argv[1:] == ["--inside"]:
        print(json.dumps(probe()))
        return 0
    if sys.argv[1:]:
        raise ValueError("no options accepted")
    image = docker("image", "inspect", IMAGE, "--format", "{{.Id}}")
    container = docker(
        "run",
        "--rm",
        "--pull=never",
        "--network=none",
        "--log-driver=none",
        "-d",
        "-e",
        "SERVICES=s3,iam,sts",
        "-e",
        "DISABLE_EVENTS=1",
        "-e",
        "ENFORCE_IAM=1",
        "-e",
        "IAM_SOFT_MODE=0",
        "-e",
        "LIFELONG_DISPOSABLE=yes",
        "-e",
        "AWS_EC2_METADATA_DISABLED=true",
        image,
    )
    try:
        raw = subprocess.check_output(
            [
                *DOCKER,
                "exec",
                "-i",
                container,
                "/opt/code/localstack/.venv/bin/python",
                "-",
                "--inside",
            ],
            input=Path(__file__).read_bytes(),
            timeout=110,
        )
        result = json.loads(raw)
    finally:
        docker("stop", "-t", "2", container)
    print(json.dumps(dict(image=image, network="none", **result), sort_keys=True, indent=2))
    return 0 if result["iam_effective"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
