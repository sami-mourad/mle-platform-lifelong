"""The SDK integration runs in its own opt-in process, never the shared test environment."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop import pod
from mle_platform.loop.evidence import digest

BASE = Path(__file__).resolve().parents[2]
IMAGE = "sha256:" + "2" * 64
MANIFEST = "1" * 64
REFUSED = {
    "gpu",
    "namespace",
    "token",
    "cpu",
    "quota",
    "egress",
    "image",
    "args",
    "mount",
    "secrets",
    "retry",
    "sidecar",
}


@pytest.fixture
def drill(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(BASE / "tools"))
    return import_module("airflow_rehearsal")


def test_airflow_policy_and_occupancy(drill: ModuleType) -> None:
    plan = drill.expected(IMAGE, MANIFEST)
    original = digest(plan)
    policy, quota, request = plan["items"]
    assert policy["spec"]["podSelector"]["matchLabels"] == {"app": "file-fit"}
    assert quota["spec"]["hard"]["requests.nvidia.com/gpu"] == "0"
    assert request["metadata"]["labels"]["airflow_version"] == drill.SDK["apache-airflow"]
    assert request["spec"]["containers"][0]["args"] == pod.command(IMAGE, MANIFEST)
    assert drill.admit(plan, IMAGE, MANIFEST, occupied=0) == "eligible"
    assert drill.admit(plan, IMAGE, MANIFEST, occupied=2) == "wait"
    for invalid in (-1, False, "0"):
        with pytest.raises(ValueError, match="pod count"):
            drill.admit(plan, IMAGE, MANIFEST, occupied=invalid)
    assert set(drill.controls(plan, IMAGE, MANIFEST)) == REFUSED
    assert digest(plan) == original


def test_airflow_rejects_unreviewed_fields_and_changed_identity(drill: ModuleType) -> None:
    plan = drill.expected(IMAGE, MANIFEST)
    for image, manifest in (("sha256:" + "7" * 64, MANIFEST), (IMAGE, "a" * 64)):
        with pytest.raises(ValueError, match="unapproved"):
            drill.validate(plan, image, manifest)
    plan["items"][2]["spec"]["hostPID"] = True
    with pytest.raises(ValueError, match="unapproved"):
        drill.admit(plan, IMAGE, MANIFEST, occupied=0)


def test_airflow_isolation(tmp_path: Path) -> None:
    # sys.audit tests the hook without opening a socket or consulting a DNS server.
    script = """import json, os, sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import airflow_rehearsal as drill
home = Path(sys.argv[3])
path = drill.isolated(home)
assert path.parent == Path.cwd() == home == Path.home()
assert os.environ["KUBECONFIG"] == str(path)
assert "DECOY" not in os.environ
config = json.loads(path.read_bytes())
assert config["users"] == [{"name":"offline", "user":{}}]
assert config["clusters"][0]["cluster"]["server"] == "https://127.0.0.1:1"
for event in ("socket.connect", "socket.bind", "socket.getaddrinfo", "socket.sendto"):
    try:
        sys.audit(event)
    except RuntimeError as err:
        assert "offline render refused" in str(err)
    else:
        raise AssertionError(event)
"""
    subprocess.run(
        [
            sys.executable,
            "-IBS",
            "-c",
            script,
            str(BASE / "src"),
            str(BASE / "tools"),
            str(tmp_path),
        ],
        cwd=tmp_path,
        check=True,
        timeout=15,
        env=dict(HOME=str(tmp_path), PATH=os.defpath, KUBECONFIG="unused", DECOY="test"),
    )


@pytest.mark.integration
@pytest.mark.skipif(
    not all(os.environ.get(k) for k in ("AF_SDK", "AF_DAG", "AF_PROOF", "AF_IMAGE")),
    reason="requires isolated Airflow, Dagster and local Docker evidence",
)
def test_airflow_sdk_against_dagster(tmp_path: Path, drill: ModuleType) -> None:
    evidence = Path(os.environ["AF_PROOF"]).absolute()
    proof = json.loads(evidence.read_bytes())
    image = os.environ["AF_IMAGE"]
    args = [
        str(Path(os.environ["AF_SDK"]).absolute()),
        "-B",
        str(BASE / "tools/airflow_rehearsal.py"),
        str(evidence),
        "--image",
        image,
        "--dagster-python",
        str(Path(os.environ["AF_DAG"]).absolute()),
    ]
    env = dict(
        HOME=str(tmp_path),
        KUBECONFIG="unused",
        PATH=os.defpath,
        PYTHONPATH=os.pathsep.join(
            [str(BASE / "src"), str(BASE.parent / "temporal-mle-data-contract/src")]
        ),
    )
    raw = subprocess.check_output(args, text=True, timeout=150, cwd=tmp_path, env=env)
    result = json.loads(raw)
    assert str(tmp_path) not in raw
    assert result["sdk"] == drill.SDK
    assert result["fresh_dagster_replay"] and result["historical_dagster_proof_matched"]
    assert not any(result[k] for k in ("cluster_contacted", "pod_execution", "airflow_scheduler"))
    assert result["local_checkpoint_sigkill"]
    assert result["partial_collection_refused"] and result["duplicate_collection_refused"]
    assert result["accepted"] == 1 and result["scored"] == 16
    assert set(result["denied"]) == REFUSED
    for k in ("manifest", "model", "receipt", "intent", "image", "evaluation", "job_id"):
        assert result[k] == proof[k]
    assert result["render_digest"] == digest(result["wire"])
    drill.validate(result["wire"], image, proof["manifest"])
    # Changing one bit of evidence should fail before optional SDK import.
    stale = tmp_path / "stale.json"
    stale.write_text(json.dumps({**proof, "manifest": "0" * 64}))
    args[3] = str(stale)
    rejected = subprocess.run(
        args, text=True, timeout=30, cwd=tmp_path, env=env, capture_output=True
    )
    assert rejected.returncode and "stale or mismatched manifest" in rejected.stderr
