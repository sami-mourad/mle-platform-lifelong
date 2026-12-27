"""Exercise input pinning and directory grant construction without Docker."""

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def mounts(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    module = import_module("domain_mounts")
    monkeypatch.setattr(module.os, "getuid", lambda: 1000)
    monkeypatch.setattr(module.os, "getgid", lambda: 1000)
    return module


def test_two_exact_read_only_mounts(mounts: ModuleType, tmp_path: Path) -> None:
    inputs = mounts.fixtures(15)
    pins = {k: mounts.sha(v) for k, v in inputs.items()}
    mounts.stage(tmp_path, inputs, pins)
    for name in mounts.TARGETS:
        args = mounts.options(tmp_path, name, "sha256:" + "f" * 64, pins)
        assert set(json.loads(args[-1])) == {"common", name}
        grants = [arg for arg in args if arg.startswith("type=bind,")]
        assert len(grants) == 2
        assert set(grants) == {
            f"type=bind,src={tmp_path / key},dst=/inputs/{key},readonly" for key in ["common", name]
        }
        assert {
            "--read-only",
            "--cap-drop=ALL",
            "--network=none",
            "--pull=never",
            "--user=1000:1000",
        } <= set(args)
    with pytest.raises(ValueError, match="image ID"):
        mounts.options(tmp_path, name, "python:latest", pins)
    with pytest.raises(ValueError, match="unapproved"):
        mounts.options(tmp_path, "../", "sha256:" + "f" * 64, pins)


def test_reject_wrong_pin_and_arbitrary_payloads(mounts: ModuleType, tmp_path: Path) -> None:
    inputs = mounts.fixtures()
    pins = {k: mounts.sha(v) for k, v in inputs.items()}
    inputs["common"] = b'{"seed":41,"samples":[]}'
    with pytest.raises(ValueError, match="stale input"):
        mounts.stage(tmp_path, inputs, pins)
    pins["common"] = mounts.sha(inputs["common"])
    with pytest.raises(ValueError, match="synthetic fixtures"):
        mounts.stage(tmp_path, inputs, pins)
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize("damage", ["extra", "substitution", "symlink"])
def test_post_stage_changes_fail_closed(mounts: ModuleType, tmp_path: Path, damage: str) -> None:
    inputs = mounts.fixtures()
    pins = {k: mounts.sha(v) for k, v in inputs.items()}
    mounts.stage(tmp_path, inputs, pins)
    directory = tmp_path / "common"
    record = directory / "record.json"
    if damage == "extra":
        (directory / "other").write_bytes(b"extra")
    elif damage == "symlink":
        original = record.rename(tmp_path / "original")
        record.symlink_to(original)
    else:
        record.write_bytes(b"different")
    with pytest.raises(ValueError, match="unsafe input"):
        mounts.options(tmp_path, "purchases/all-week", "sha256:" + "a" * 64, pins)
