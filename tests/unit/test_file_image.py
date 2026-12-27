from __future__ import annotations

import io
import os
import tarfile
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from mle_platform.loop.evidence import digest


@pytest.fixture
def image(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("file_image")


def test_source_only_context(image: ModuleType) -> None:
    context = image.build_context()
    assert image.build_context() == context
    with tarfile.open(fileobj=io.BytesIO(context)) as tar:
        assert set(tar.getnames()) == {
            "Dockerfile",
            "worker/edge_worker_job.py",
            "worker/mle_platform/loop/worker.py",
            "worker/mle_platform/loop/evidence.py",
        }
        for item in tar.getmembers():
            assert item.isfile() and item.mtime == 0 and item.mode == 0o444


def test_layer_or_runtime_drift(image: ModuleType) -> None:
    base = {"Id": image.BASE, "RootFS": {"Layers": ["base"]}}
    built: dict[str, Any] = {
        "Config": {
            "Entrypoint": image.ENTRY,
            "User": "65532:65532",
            "Labels": {"org.lifelong.file.revision": image.job.revision()},
        },
        "RootFS": {"Layers": ["base", "worker"]},
    }
    image.validate_image(base, built)
    with pytest.raises(ValueError, match="unexpected worker image"):
        image.validate_image(base, dict(built, RootFS={"Layers": ["other", "worker"]}))
    built["Config"]["Labels"]["org.lifelong.file.revision"] = "stale"
    with pytest.raises(ValueError, match="unexpected worker image"):
        image.validate_image(base, built)


def test_stale_or_changed_reference(image: ModuleType) -> None:
    model = {"format": "local"}
    data = {"input_digest": "fixture"}
    metrics = {"evaluation": {"pending": 3}}
    reference = dict(
        data, **metrics, candidate=digest(model), revision=image.job.revision(), accepted_once=True
    )
    image.verify_reference(reference, data, model, metrics)
    fields: dict[str, Any]
    for fields in (
        {"input_digest": "stale"},
        {"candidate": "bad"},
        {"accepted_once": False},
        {"evaluation": {}},
    ):
        with pytest.raises(ValueError, match="different reference"):
            image.verify_reference({**reference, **fields}, data, model, metrics)


def test_extra_mount_refused(image: ModuleType, tmp_path: Path) -> None:
    config = {"Entrypoint": image.ENTRY, "User": f"{os.getuid()}:{os.getgid()}"}
    host = {
        "NetworkMode": "none",
        "ReadonlyRootfs": True,
        "Privileged": False,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges"],
        "Memory": 128 * 1024**2,
        "NanoCpus": 500_000_000,
        "PidsLimit": 32,
    }
    mounts = [
        {
            "Destination": f"/opt/ml/{k}",
            "Source": str(tmp_path / k),
            "Type": "bind",
            "RW": k != "input",
        }
        for k in ("input", "checkpoints", "model", "output")
    ]
    info = dict(Image="sample", Config=config, HostConfig=host, Mounts=mounts)
    image.check_channels(info, "sample", tmp_path)
    command = ["evaluate", "--manifest", digest("example")]
    controlled = dict(
        config, Entrypoint=image.METER[:1], Cmd=image.METER[1:] + command, OpenStdin=True, Tty=False
    )
    image.check_channels(dict(info, Config=controlled), "sample", tmp_path, measured=command)
    for change in [
        dict(Cmd=command),
        dict(OpenStdin=False),
        dict(Tty=True),
        dict(Entrypoint=image.ENTRY),
    ]:
        with pytest.raises(ValueError, match="measurement command"):
            image.check_channels(
                dict(info, Config=dict(controlled, **change)), "sample", tmp_path, measured=command
            )
    mounts.append(
        {"Destination": "/worker", "Source": "/host/runtime", "Type": "bind", "RW": False}
    )
    with pytest.raises(ValueError, match="mount"):
        image.check_channels(info, "sample", tmp_path)


@pytest.mark.skipif(
    not all(os.getenv(k) for k in ("FILE_IMAGE_ID", "FILE_IMAGE_SOURCE", "FILE_IMAGE_REFERENCE")),
    reason="requires reviewed local image, SNAP and worker report",
)
def test_real_image(image: ModuleType) -> None:
    receipt = image.exercise(
        Path(os.environ["FILE_IMAGE_SOURCE"]),
        Path(os.environ["FILE_IMAGE_REFERENCE"]),
        os.environ["FILE_IMAGE_ID"],
    )
    assert receipt["trainer"] != receipt["evaluator"]
    assert receipt["interrupted_exit"] == 137 and receipt["resumed_from"] == 9706
    assert receipt["evaluation"]["resolved"] == 4705 and receipt["evaluation"]["pending"] == 3
    assert not receipt["runtime_bind_mount"] and not receipt["activated"]
