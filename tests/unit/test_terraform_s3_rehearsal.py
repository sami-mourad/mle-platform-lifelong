"""Exercise the one-key backend policy and optional real S3 lifecycle."""

from __future__ import annotations

import json
import os
import subprocess
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
BUCKET = "lifelong-" + "4" * 20


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(TOOLS))
    return import_module("terraform_s3_rehearsal")


def test_only_lock_deletion_is_granted(driver: ModuleType) -> None:
    statements = driver.policy(BUCKET)["Statement"]
    state = f"arn:aws:s3:::{BUCKET}/state/terraform.tfstate"
    grants = []
    for stmt in statements:
        if stmt["Effect"] == "Allow":
            for action in stmt["Action"]:
                if "Delete" in action:
                    grants.append((action, stmt["Resource"]))
    assert grants == [("s3:DeleteObject", [state + ".tflock"])]
    assert {
        "Effect": "Deny",
        "Action": ["s3:DeleteObject", "s3:DeleteObjectVersion"],
        "Resource": [state],
    } in statements
    assert "*" not in json.dumps(statements)


def test_loopback_and_fixed_resource(driver: ModuleType) -> None:
    backend = driver.config(BUCKET, 11922)
    assert backend["use_lockfile"] and backend["use_path_style"]
    assert backend["endpoints"] == {"s3": "http://127.0.0.1:11922", "sts": "http://127.0.0.1:11922"}
    assert backend["key"] == "state/terraform.tfstate"
    for port in [True, "8080", 0, 80, 65536]:
        with pytest.raises(ValueError, match="invalid local port"):
            driver.config(BUCKET, port)
    for bucket in ["production", BUCKET + "/*", BUCKET + "/.."]:
        with pytest.raises(ValueError, match="invalid test bucket"):
            driver.policy(bucket)
        with pytest.raises(ValueError, match="invalid test bucket"):
            driver.config(bucket, 11922)


def test_move_detects_cross_reader_or_state_drift(driver: ModuleType) -> None:
    local = {"lineage": "one", "serial": 1, "resources": [{"key": "sample"}], "outputs": {}}
    moved = dict(local, lineage="two")
    assert driver.verify_transfer(local, local, local)
    assert not driver.verify_transfer(local, moved, moved)
    for bad in [
        dict(moved, serial=True),
        dict(moved, serial=2),
        dict(moved, resources=[]),
        dict(moved, lineage=""),
        dict(moved, outputs={"x": 2}),
    ]:
        with pytest.raises(ValueError, match="migration"):
            driver.verify_transfer(local, bad, bad)
    with pytest.raises(ValueError, match="migration"):
        driver.verify_transfer(local, moved, local)


@pytest.mark.skipif(
    not os.getenv("LOCAL_TERRAFORM_S3_PYTHON"),
    reason="opt-in RustFS backend with Docker and Terraform",
)
def test_local_s3_lifecycle() -> None:
    result = subprocess.check_output(
        [os.environ["LOCAL_TERRAFORM_S3_PYTHON"], "-B", str(TOOLS / "terraform_s3_rehearsal.py")],
        env=dict(PATH=os.environ["PATH"], PYTHONPATH=str(ROOT / "src"), HOME=os.environ["HOME"]),
        timeout=170,
    )
    report = json.loads(result)
    assert report["backend"] == "s3"
    assert report["use_lockfile"] and report["competing_plan_reported_holder"]
    assert report["owner_canceled"] and report["lock_removed"]
    assert report["noop_plan_created_and_removed_lock"] and report["noop_state_version_unchanged"]
    assert (
        report["migration_preserved_resources_and_serial"]
        and report["post_migration_lineage_stable"]
    )
    assert report["created"] == report["destroyed"] == 1
    assert report["remaining_resources"] == report["second_plan_exit"] == 0
    assert report["prior_state_reread"] and report["final_serial"] > report["initial_serial"]
    assert report["denials"] == dict.fromkeys(
        ("delete_state", "delete_version", "write_foreign"), "403 AccessDenied"
    )
    assert b"Token" not in result and b"AccessKey" not in result
