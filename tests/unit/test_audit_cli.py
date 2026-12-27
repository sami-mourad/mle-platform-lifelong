"""The installed command must audit a path even outside the source checkout."""

import json
import sys
from pathlib import Path

import pytest

from mle_platform.cli import audit_main


def test_audit_cli_uses_packaged_implementation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["mle-audit", str(tmp_path), "--format", "json"])
    with pytest.raises(SystemExit) as stopped:
        audit_main()
    assert stopped.value.code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["passes"] is False
    assert any(check["name"] == "packaging" and not check["passed"] for check in report["checks"])
