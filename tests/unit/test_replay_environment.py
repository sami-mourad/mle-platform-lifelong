"""Exercise metadata-only inventory without importing SDK packages."""

from __future__ import annotations

import json
import subprocess
import sys
from email.message import Message
from importlib import import_module
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def inventory(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    return import_module("replay_environment")


def test_only_allowed_metadata(inventory: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    meta = Message()
    meta["Version"] = "1.2.3+internal"
    meta["License"] = "private location"
    meta["License-File"] = "/private/license.txt"
    meta["Home-page"] = "https://private.example"
    meta["Classifier"] = "License :: OSI Approved"
    monkeypatch.setattr(inventory, "metadata", lambda _: meta)
    result = inventory.inspect_package("x")
    assert result["installed"] and result["version"] is None and result["license"] is None
    assert "private" not in json.dumps(result) and result["license_files"] == 1
    meta["Classifier"] = "License :: OSI Approved :: MIT License"
    assert inventory.inspect_package("x")["license"] == "MIT License"
    meta["License-Expression"] = "Apache-2.0"
    assert inventory.inspect_package("x")["license"] == "Apache-2.0"


@pytest.mark.parametrize(
    ("version", "bound", "ok"),
    [
        ("2.3.3", ">=2.2,<3", True),
        ("3.0.0", ">=2.2,<3", False),
        ("3.13.14", ">=3.12,<3.14", True),
        ("48.0.1", ">=45,<48", False),
        ("1.0.0", "==1", True),
    ],
)
def test_numeric_range(inventory: ModuleType, version: str, bound: str, ok: bool) -> None:
    assert inventory.within(version, bound) is ok
    with pytest.raises(ValueError):
        inventory.within(version, "~=1.2")


def test_missing_and_direct_mismatch(
    inventory: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    called = set()

    def fake(name: str) -> Message:
        called.add(name)
        if name != "dagster":
            raise PackageNotFoundError(name)
        msg = Message()
        msg["Version"] = "0.0.1"
        return msg

    monkeypatch.setattr(inventory, "metadata", fake)
    report = inventory.inventory("scheduler")
    assert "numpy" not in called and "mlflow" not in called
    assert "dagster==0.0.1" in report["observed_pins"]
    assert report["selected"]["grpcio"]["installed"] is False
    assert any(issue.startswith("dagster outside") for issue in report["direct_issues"])


def test_without_site_packages_and_without_credentials() -> None:
    process = subprocess.run(
        [sys.executable, "-ISB", str(ROOT / "tools" / "replay_environment.py"), "sdk", "--strict"],
        env={},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert process.returncode == 2
    result = json.loads(process.stdout)
    assert result["observed_pins"] == []
    assert result["direct_issues"] and result["resolver_lock"] is False
    assert str(ROOT) not in process.stdout and "://" not in process.stdout
