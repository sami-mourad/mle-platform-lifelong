from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest


@pytest.fixture
def tool(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    pytest.importorskip("jwt", minversion="2.10")
    pytest.importorskip("cryptography")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("federation_rehearsal")


def test_expiry_and_controls(tool: ModuleType) -> None:
    result = tool.audit(wait=2)
    assert result["denials"]["same_assertion_after_expiry"] == "ExpiredSignatureError"
    assert result["denials"]["fork_subject"] == "InvalidSubjectError"
    assert result["denials"]["different_branch_same_environment"] == "ValueError"
    assert result["permissions"]["candidate_create"] == "Allow"
    assert result["permissions"]["head_write"] == "Deny"
    assert all(k not in json.dumps(result) for k in ("PRIVATE KEY", "eyJ", "Bearer ", "jti"))


def test_template_change_fails_closed(tool: ModuleType) -> None:
    source = Mock()
    source.statements.return_value = [{"Effect": "Allow"}]
    with pytest.raises(ValueError, match="wrong trust fixture"):
        tool.trust_requirements(source)


def test_audit_identity_does_not_track_ephemeral_ids(tool: ModuleType) -> None:
    policy = tool.trust_requirements(tool.fixture())
    key = tool.keys.Ed25519PrivateKey.generate()
    a, b = (tool.verify(tool.sign(key), key.public_key(), policy) for _ in range(2))
    assert a["jti"] != b["jti"]
    assert tool.principal(a) == tool.principal(b)
    assert tool.principal(dict(a, repository_id="foreign")) != tool.principal(a)
