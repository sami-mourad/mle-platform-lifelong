"""Offline boundary checks. No kubeconfig, Docker socket or optional SDK in CI."""

from __future__ import annotations

import subprocess
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop import pod

IMAGE = "sha256:" + "2" * 64
MANIFEST = "1" * 64
NAME = "life-0123456789ab"


@pytest.fixture
def drill(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("kind_rehearsal")


def test_claim_and_worker_boundaries(drill: ModuleType) -> None:
    objects = drill.resources(NAME + "-control-plane", IMAGE, MANIFEST)
    net, quota, request = pod.specification(IMAGE, MANIFEST)["items"]
    assert [net, quota] == objects[1:3]
    assert objects[0]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    claims = {v["persistentVolumeClaim"]["claimName"] for v in request["spec"]["volumes"]}
    for kind in ("PersistentVolume", "PersistentVolumeClaim"):
        assert {v["metadata"]["name"] for v in objects if v["kind"] == kind} == claims
    bound = {v["spec"]["local"]["path"] for v in objects if v["kind"] == "PersistentVolume"}
    assert bound == {drill.ROOT + "/" + channel for channel in pod.CHANNELS}
    accounts = [v for v in objects if v["kind"] == "ServiceAccount"]
    assert len(accounts) == 2 and all(a["automountServiceAccountToken"] is False for a in accounts)
    (role,) = [v for v in objects if v["kind"] == "Role"]
    assert {k for rule in role["rules"] for k in rule["resources"]} == {
        "pods",
        "pods/log",
        "events",
    }
    (binding,) = [v for v in objects if v["kind"] == "RoleBinding"]
    assert binding["subjects"] == [
        dict(kind="ServiceAccount", name="launcher", namespace=pod.NAMESPACE)
    ]


def test_explicit_local_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill: ModuleType
) -> None:
    monkeypatch.setenv("KUBECONFIG", "decoy")
    monkeypatch.setenv("DOCKER_CONTEXT", "decoy")
    with pytest.raises(ValueError, match="invalid rehearsal"):
        drill.Cluster("kind", tmp_path)
    cluster = drill.Cluster(NAME, tmp_path)
    assert cluster.env["KUBECONFIG"] == str(tmp_path / "config")
    assert cluster.env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
    assert "DOCKER_CONTEXT" not in cluster.env
    bad = tmp_path / "kind"
    bad.write_text("untrusted")
    with (
        pytest.raises(ValueError, match="unknown kind binary"),
        drill.provision(cluster, bad, IMAGE),
    ):
        pytest.fail("untrusted binary")
    with pytest.raises(ValueError, match="wrong input bytes"):
        cluster.setup(b"wrong", IMAGE, MANIFEST)


@pytest.mark.parametrize("api_bound", [False, True])
def test_teardown_on_preflight_or_worker_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drill: ModuleType, api_bound: bool
) -> None:
    cluster = drill.Cluster(NAME, tmp_path)
    seen: list[tuple[str, ...]] = []

    def call(*args: str, data: bytes | None = None, timeout: int = 70) -> bytes:
        seen.append(args)
        if args[:3] == ("docker", "image", "inspect"):
            return IMAGE.encode()
        if args[:3] == ("docker", "network", "create"):
            assert "--internal" in args
            return b"bridge-id"
        if args[:3] == ("docker", "network", "inspect"):
            return b"true"
        if args[:2] == ("docker", "run"):
            return b"helper-id"
        if args[-1] == "id=helper-id":
            return b"helper-id"
        if args[:2] == ("docker", "inspect"):
            return b'{"6443/tcp":[{}]}' if api_bound else b'{"6443/tcp":[]}'
        if data and b"/readyz" in data:
            return b"ok"
        return b""

    monkeypatch.setattr(drill, "verified_kind", lambda _: "verified-kind")
    monkeypatch.setattr(cluster, "call", call)
    # Internal Docker bridges can suppress host port publication after readiness.
    observed = subprocess.CompletedProcess(
        ["kind"], 1, b"", b"Ready after 7s\nfailed to get api server port"
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: observed)
    with (
        pytest.raises(ValueError, match="published API port" if api_bound else "injected"),
        drill.provision(cluster, tmp_path, IMAGE) as exported,
    ):
        assert not api_bound and not exported
        raise ValueError("injected")
    assert (
        "verified-kind",
        "delete",
        "cluster",
        "--name",
        NAME,
        "--kubeconfig",
        str(tmp_path / "config"),
    ) in seen
    assert ("docker", "stop", "--time", "2", "helper-id") in seen
    assert ("docker", "network", "rm", "bridge-id") in seen
