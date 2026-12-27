"""Offline guardrails only. Never load kubeconfig or launch Docker."""

import pytest

from mle_platform.loop.pod import command, specification, validate_plan
from tools.live_worker import options

IMAGE = "sha256:" + "e" * 64
MANIFEST = "a" * 64


@pytest.mark.parametrize(
    "change", ["namespace", "image", "gpu", "credentials", "network", "mount", "extra", "quota"]
)
def test_offline_fixture_denies_drift(change):
    plan = specification(IMAGE, MANIFEST)
    validate_plan(plan, image=IMAGE, manifest=MANIFEST)
    policy, quota, pod = plan["items"]
    worker = pod["spec"]["containers"][0]
    assert worker["args"] == command(IMAGE, MANIFEST)
    assert pod["spec"]["automountServiceAccountToken"] is False
    assert pod["spec"]["restartPolicy"] == "Never"
    match change:
        case "namespace":
            pod["metadata"]["namespace"] = "default"
        case "image":
            worker["image"] = "worker:latest"
        case "gpu":
            worker["resources"]["limits"]["nvidia.com/gpu"] = "1"
        case "credentials":
            pod["spec"]["automountServiceAccountToken"] = True
        case "network":
            policy["spec"]["egress"] = [{}]
        case "mount":
            worker["volumeMounts"][0]["readOnly"] = False
        case "extra":
            pod["spec"]["containers"].append({"name": "sidecar"})
        case "quota":
            quota["spec"]["hard"]["pods"] = "2"
    with pytest.raises(ValueError, match="unapproved"):
        validate_plan(plan, image=IMAGE, manifest=MANIFEST)


def test_docker_scope(tmp_path, monkeypatch):
    monkeypatch.setattr("os.getuid", lambda: 1000, raising=False)
    monkeypatch.setattr("os.getgid", lambda: 1000, raising=False)
    args = options(tmp_path, IMAGE, MANIFEST)
    assert args[-4:] == [IMAGE, "train", "--manifest", MANIFEST]
    assert {
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--pids-limit=32",
        "--cpus=0.5",
        "--memory=128m",
        "--pull=never",
        "--user=1000:1000",
    } <= set(args)
    mounts = [a.split("dst=")[1] for a in args if a.startswith("type=bind")]
    assert mounts == [
        "/opt/ml/input,readonly",
        "/opt/ml/checkpoints",
        "/opt/ml/model",
        "/opt/ml/output",
    ]
    with pytest.raises(ValueError, match="immutable"):
        options(tmp_path, "test:latest", MANIFEST)
    with pytest.raises(ValueError, match="manifest"):
        options(tmp_path, IMAGE, "bad")
