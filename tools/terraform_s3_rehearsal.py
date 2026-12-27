"""Migrate a fresh Terraform state to a disposable, versioned loopback S3 backend."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from live_storage import denied, disposable

from mle_platform.loop.evidence import Record, encode, require
from mle_platform.loop.versioned_s3 import IMAGE, client

STATE = "state/terraform.tfstate"
LOCK = STATE + ".tflock"
PROTECTED = Path(__file__).resolve().parents[1] / "infra/terraform/protected_storage/main.tf"
TARGET = "terraform_data.controls"


def check_bucket(bucket: str) -> None:
    require(re.fullmatch(r"lifelong-[a-f0-9]{20}", bucket), "invalid test bucket")


def policy(bucket: str) -> Record:
    check_bucket(bucket)
    arn = f"arn:aws:s3:::{bucket}"
    state, lock = f"{arn}/{STATE}", f"{arn}/{LOCK}"
    return dict(
        Version="2012-10-17",
        Statement=[
            dict(Effect="Allow", Action=["s3:ListBucket"], Resource=[arn]),
            dict(Effect="Allow", Action=["s3:GetObject", "s3:PutObject"], Resource=[state, lock]),
            dict(Effect="Allow", Action=["s3:DeleteObject"], Resource=[lock]),
            dict(
                Effect="Deny",
                Action=["s3:DeleteObject", "s3:DeleteObjectVersion"],
                Resource=[state],
            ),
        ],
    )


def config(bucket: str, port: int) -> Record:
    check_bucket(bucket)
    require(type(port) is int and 1024 <= port <= 65535, "invalid local port")
    endpoint = f"http://127.0.0.1:{port}"
    return dict(
        bucket=bucket,
        key=STATE,
        region="us-east-1",
        endpoints={"s3": endpoint, "sts": endpoint},
        use_path_style=True,
        use_lockfile=True,
        skip_credentials_validation=True,
        skip_metadata_api_check=True,
        skip_requesting_account_id=True,
        skip_region_validation=True,
    )


def verify_transfer(before: Record, migrated: Record, pulled: Record) -> bool:
    """Only the backend lineage may differ when moving the same state."""
    require(
        before["lineage"]
        and migrated["lineage"]
        and encode(migrated) == encode(pulled)
        and encode(dict(before, lineage=migrated["lineage"])) == encode(migrated),
        "migration changed resource data",
    )
    return bool(before["lineage"] == migrated["lineage"])


def lock_versions(admin: Any, bucket: str) -> tuple[int, int]:
    listing = admin.list_object_versions(Bucket=bucket, Prefix=LOCK)
    require(not listing["IsTruncated"], "incomplete lock history")
    return len(listing.get("Versions", [])), len(listing.get("DeleteMarkers", []))


def lock_race(binary: str, work: Path, env: dict[str, str], s3: Any, bucket: str) -> None:
    # Pause a genuine second apply for approval and cancel it after observing the lock.
    with subprocess.Popen(
        [binary, "apply", "-input=true", "-no-color", "-var=phase=pending"],
        cwd=work,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as owner:
        try:
            for _ in range(100):
                if owner.poll() is not None:
                    raise ValueError("owner terminated before taking lock")
                if s3.list_objects_v2(Bucket=bucket, Prefix=LOCK)["KeyCount"] == 1:
                    break
                time.sleep(0.1)
            else:
                raise TimeoutError("no native lock")
            ref = dict(Bucket=bucket, Key=LOCK)
            with closing(s3.get_object(**ref)["Body"]) as body:
                lock = json.loads(body.read(10000))
            require(
                lock["Operation"] == "OperationTypeApply" and lock["Path"] == bucket + "/" + STATE,
                "wrong lock",
            )
            blocker = subprocess.run(
                [binary, "plan", "-input=false", "-no-color", "-lock-timeout=0s"],
                cwd=work,
                env=env,
                timeout=20,
                text=True,
                capture_output=True,
            )
            require(
                blocker.returncode == 1
                and "Error acquiring the state lock" in blocker.stderr
                and lock["ID"] in blocker.stderr,
                "contender did not report the live owner",
            )
            with closing(s3.get_object(**ref)["Body"]) as body:
                require(json.loads(body.read(10000)) == lock, "owner lock overwritten")
        finally:
            try:
                out, err = owner.communicate(input="no\n", timeout=15)
            except subprocess.TimeoutExpired:
                owner.kill()
                owner.wait()
                raise
        require(
            owner.returncode == 1 and "Apply cancelled" in out + err,
            "owner failed to cancel cleanly",
        )
    require(s3.list_objects_v2(Bucket=bucket, Prefix=LOCK)["KeyCount"] == 0, "stale lock")


def run(work: Path, binary: str, port: int, admin: Any, sts: Any) -> Record:
    bucket = "lifelong-" + secrets.token_hex(10)
    admin.create_bucket(Bucket=bucket)
    admin.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    require(admin.get_bucket_versioning(Bucket=bucket)["Status"] == "Enabled", "versioning missing")
    issued = sts.assume_role(
        RoleArn="arn:aws:iam::123456789012:role/local-state",
        RoleSessionName="test-" + secrets.token_hex(8),
        DurationSeconds=900,
        Policy=encode(policy(bucket)).decode(),
    )["Credentials"]
    ttl = (issued["Expiration"] - datetime.now(UTC)).total_seconds()
    require(issued["SessionToken"] and 0 < ttl <= 905, "unexpected session")
    env = dict(
        HOME=str(work),
        PATH="/usr/local/bin:/usr/bin:/bin",
        CHECKPOINT_DISABLE="1",
        AWS_EC2_METADATA_DISABLED="true",
        AWS_CONFIG_FILE=os.devnull,
        AWS_SHARED_CREDENTIALS_FILE=os.devnull,
        AWS_ACCESS_KEY_ID=issued["AccessKeyId"],
        AWS_SECRET_ACCESS_KEY=issued["SecretAccessKey"],
        AWS_SESSION_TOKEN=issued["SessionToken"],
    )

    def tf(*args: str, expect: int = 0) -> str:
        result = subprocess.run(
            [binary, *args], env=env, cwd=work, text=True, timeout=35, capture_output=True
        )
        require(
            result.returncode == expect,
            f"Terraform {args[0]} returned {result.returncode}, expected {expect}",
        )
        return result.stdout

    def execute(action: str) -> None:
        extra = ["-destroy"] if action == "delete" else []
        tf(
            "plan",
            "-no-color",
            "-input=false",
            "-detailed-exitcode",
            "-out=saved",
            *extra,
            expect=2,
        )
        changes = json.loads(tf("show", "-json", "saved"))["resource_changes"]
        require(
            [(c["address"], c["change"]["actions"]) for c in changes] == [(TARGET, [action])],
            "unexpected diff",
        )
        tf("apply", "-input=false", "-no-color", "saved")

    pin = sha256(PROTECTED.read_bytes()).hexdigest()
    definition: Record = {
        "terraform": {"required_version": ">=1.10, <2", "backend": {"local": {}}},
        "variable": {"phase": {"default": "active"}},
        "resource": {
            "terraform_data": {
                "controls": {"input": {"protected_sha256": pin, "phase": "${var.phase}"}}
            }
        },
    }
    path = work / "main.tf.json"
    path.write_bytes(encode(definition))
    version = json.loads(tf("version", "-json"))["terraform_version"]
    tf("init", "-no-color", "-input=false")
    execute("create")
    before = json.loads((work / "terraform.tfstate").read_bytes())
    require(before == json.loads(tf("state", "pull")), "local state mismatch")
    require(
        before["resources"][0]["instances"][0]["attributes"]["input"]["value"]["protected_sha256"]
        == pin,
        "pin mismatch",
    )
    definition["terraform"]["backend"] = {"s3": config(bucket, port)}
    path.write_bytes(encode(definition))
    tf("init", "-no-color", "-input=false", "-migrate-state", "-force-copy")
    ref = dict(Bucket=bucket, Key=STATE)
    obj = admin.get_object(**ref)
    with closing(obj["Body"]) as body:
        migrated = json.loads(body.read(100000))
    same_lineage = verify_transfer(before, migrated, json.loads(tf("state", "pull")))
    with closing(client(port, issued)) as scoped:
        denials = dict(
            delete_state=denied(scoped.delete_object, **ref),
            delete_version=denied(scoped.delete_object, **ref, VersionId=obj["VersionId"]),
            write_foreign=denied(
                scoped.put_object, Bucket=bucket, Key="other/state", Body=b"blocked"
            ),
        )
    lock_race(binary, work, env, admin, bucket)
    require(admin.head_object(**ref)["VersionId"] == obj["VersionId"], "concurrent mutation")
    versions, tombstones = lock_versions(admin, bucket)
    tf("plan", "-no-color", "-input=false", "-detailed-exitcode")
    require(
        lock_versions(admin, bucket) == (versions + 1, tombstones + 1),
        "no-op plan did not acquire and release its lock",
    )
    require(admin.head_object(**ref)["VersionId"] == obj["VersionId"], "no-op rewrote state")
    execute("delete")
    last = admin.get_object(**ref)
    with closing(last["Body"]) as body:
        final = json.loads(body.read(100000))
    require(
        not final["resources"]
        and final["lineage"] == migrated["lineage"]
        and final["serial"] > migrated["serial"]
        and last["VersionId"] != obj["VersionId"]
        and not tf("state", "list").strip(),
        "resources remain",
    )
    with closing(admin.get_object(**ref, VersionId=obj["VersionId"])["Body"]) as body:
        require(json.loads(body.read(100000)) == migrated, "lost prior state")
    require(
        [r["Key"] for r in admin.list_objects_v2(Bucket=bucket)["Contents"]] == [STATE],
        "unexpected leftover object",
    )
    return dict(
        scope="Synthetic terraform_data in a private disposable loopback RustFS backend",
        terraform=version,
        binary_sha256=sha256(Path(binary).read_bytes()).hexdigest(),
        image=IMAGE,
        protected_sha256=pin,
        created=1,
        backend="s3",
        versioning=True,
        session_seconds=900,
        migration_preserved_resources_and_serial=True,
        migration_preserved_lineage=same_lineage,
        noop_plan_created_and_removed_lock=True,
        noop_state_version_unchanged=True,
        initial_serial=before["serial"],
        final_serial=final["serial"],
        post_migration_lineage_stable=True,
        use_lockfile=True,
        competing_plan_reported_holder=True,
        owner_canceled=True,
        lock_removed=True,
        denials=denials,
        second_plan_exit=0,
        destroyed=1,
        remaining_resources=0,
        prior_state_reread=True,
    )


def main() -> None:
    binary = shutil.which("terraform")
    if not binary:
        raise RuntimeError("missing terraform")
    with tempfile.TemporaryDirectory(prefix="tf-s3-") as folder, disposable() as (port, s3, sts):
        report = run(Path(folder), str(Path(binary).absolute()), port, s3, sts)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
