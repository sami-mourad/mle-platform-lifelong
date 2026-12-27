"""Offline license metadata tests use fabricated distribution directories."""

from __future__ import annotations

import json
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def scan(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("license_inventory")


def fake(site: Path, extra: str, name: str = "demo") -> Path:
    path = site / f"{name}-1.1.dist-info"
    path.mkdir()
    (path / "METADATA").write_text(
        f"Name: {name}\nVersion: 1.1\n{extra}\n\nUnrelated email and path\n"
    )
    return path


@pytest.mark.parametrize("nested", [True, False])
def test_match_both_layouts(scan: ModuleType, tmp_path: Path, nested: bool) -> None:
    package = fake(tmp_path, "License-Expression: MIT OR Apache-2.0\nLicense-File: package/LICENSE")
    root = package / "licenses" if nested else package
    (root / "package").mkdir(parents=True)
    (root / "package/LICENSE").write_bytes(b"reviewed bytes")
    (tmp_path / "demo.py").write_text("raise RuntimeError('should not be imported')")
    data = scan.inventory(tmp_path, "sdk")
    assert data["packages"] == data["expressions"] == data["observed_declared_files"] == 1
    row = data["distributions"][0]
    assert row["declared_sha256"] == [sha256(b"reviewed bytes").hexdigest()]
    assert row["review"] == ["multiple-terms"]
    assert str(tmp_path) not in json.dumps(data)


def test_unresolved_and_legacy(scan: ModuleType, tmp_path: Path) -> None:
    fake(
        tmp_path, "License: private words\nLicense-File: MISSING\nLicense-Expression: /private/file"
    )
    report = scan.inventory(tmp_path, "scheduler")
    assert report["observed_declared_files"] == 0
    assert "private" not in json.dumps(report)
    assert set(report["review_counts"]) == {
        "legacy-free-text",
        "inspect-expression",
        "declared-file-missing",
        "no-file-observed",
    }


def test_undeclared_text_and_classifier(scan: ModuleType, tmp_path: Path) -> None:
    p = fake(tmp_path, "Classifier: License :: OSI Approved")
    (p / "LICENSE.txt").write_bytes(b"vendor terms")
    first = scan.inventory(tmp_path, "sdk")
    assert len(first["distributions"][0]["extra_sha256"]) == 1
    assert set(first["review_counts"]) == {"no-named-declaration", "no-file-declaration"}
    fake(tmp_path, "License-Expression: LGPL-3.0-only", name="second")
    assert scan.inventory(tmp_path, "sdk")["review_counts"]["GPL-or-MPL-token"] == 1


@pytest.mark.parametrize(
    "bad", ["../secret", "/outside", "nested//file", "sub/../../file", "C:\\private"]
)
def test_no_external_file_read(scan: ModuleType, tmp_path: Path, bad: str) -> None:
    fake(tmp_path, "License-File: " + bad)
    with pytest.raises(ValueError, match="unsafe"):
        scan.inventory(tmp_path, "sdk")


def test_block_links(scan: ModuleType, tmp_path: Path) -> None:
    p = fake(tmp_path, "License-File: vendor/LICENSE")
    (p / "vendor").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="linked"):
        scan.inventory(tmp_path, "sdk")


def test_incomplete_or_duplicate_metadata(scan: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        scan.inventory(tmp_path, "sdk")
    for name in ("my-demo", "My_Demo"):
        fake(tmp_path, "License: MIT", name=name)
    with pytest.raises(ValueError, match="duplicate"):
        scan.inventory(tmp_path, "sdk")
