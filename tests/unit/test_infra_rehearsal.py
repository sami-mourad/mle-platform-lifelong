from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"


@pytest.fixture
def driver(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(TOOLS))
    return import_module("infra_rehearsal")


def test_private_container_binding(
    driver: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = "a" * 32
    server = "b" * 64
    (tmp_path / "scope.txt").write_text(scope)
    monkeypatch.setenv("REHEARSAL_SERVER", server)
    host = dict(NetworkMode="none", Privileged=False, AutoRemove=True, PortBindings={}, Binds=[])
    config = dict(Image=driver.IMAGE, Labels={"lifelong.terraform": scope})
    document = dict(Id=server, Config=config, HostConfig=host, Mounts=[])
    monkeypatch.setattr(driver, "docker", lambda *_: json.dumps([document]))
    assert driver.verify_server(tmp_path) == server
    for key, value in (
        ("NetworkMode", "bridge"),
        ("AutoRemove", False),
        ("Binds", ["/tmp:/mnt"]),
        ("Privileged", True),
        ("PortBindings", {"5432": []}),
    ):
        with monkeypatch.context() as patch:
            patch.setitem(host, key, value)
            with pytest.raises(RuntimeError, match="unsafe database"):
                driver.verify_server(tmp_path)
    (tmp_path / "scope.txt").write_text("d" * 32)
    with pytest.raises(RuntimeError, match="unsafe database"):
        driver.verify_server(tmp_path)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (0, ""),
        (1, "ERROR:  42501: unexpected"),
        (1, "ERROR:  42P01: missing table"),
        (1, "daemon unavailable"),
    ],
)
def test_sql_refusal_is_specific(
    driver: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int, message: str
) -> None:
    def reply(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], status, "", message)

    monkeypatch.setattr(subprocess, "run", reply)
    if "42501" in message:
        assert driver.sql("test", "fit", "", refusal="42501") == "42501"
    else:
        with pytest.raises(RuntimeError, match="expected denial"):
            driver.sql("test", "fit", "", refusal="42501")


@pytest.mark.skipif(
    os.getenv("LOCAL_TERRAFORM_REHEARSAL") != "1", reason="opt-in local Terraform and Docker"
)
def test_postgres_role_rehearsal() -> None:
    result = json.loads(
        subprocess.check_output(
            [sys.executable, "-ISB", str(TOOLS / "infra_rehearsal.py")], timeout=200
        )
    )
    assert result["created"] == result["destroyed"] == 1
    assert result["remaining_objects"] == result["second_plan_exit"] == 0
    assert result["simultaneous_plan_refused"] and result["local_state_migrated"]
    assert result["denied_sqlstate"]["retention_override"] == "42501"
    assert result["denied_sqlstate"]["trainer_head"] == "42501"
    assert result["backend_lock_deleted"] and result["backend_state_preserved"]
