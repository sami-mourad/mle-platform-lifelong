"""Offline controls for the separate fifteen-minute local credential check."""

import json
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock

import pytest


@pytest.fixture
def tool(monkeypatch):
    pytest.importorskip("jwt", minversion="2.10")
    pytest.importorskip("cryptography")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("session_expiry")


def test_only_one_scoped_session_is_issued_for_a_local_assertion(tool):
    key = tool.identity.keys.Ed25519PrivateKey.generate()
    role = Mock()
    role.assume_role.return_value = {
        "Credentials": dict(
            SessionToken="test", Expiration=datetime.now(UTC) + timedelta(seconds=900)
        )
    }
    target = dict(bucket="lifelong-" + "f" * 20, name="ratings/sample", version="version-001")
    seen = set()
    token = tool.identity.sign(key)
    denied = tool.identity.sign(key, ref="refs/heads/unreviewed")
    with pytest.raises(ValueError, match="context"):
        tool.issue(role, denied, key.public_key(), target, seen)
    assert not seen
    role.assume_role.assert_not_called()
    creds, identity = tool.issue(role, token, key.public_key(), target, seen)
    assert len(identity) == 64 and creds["SessionToken"] == "test"
    with pytest.raises(ValueError, match="replayed"):
        tool.issue(role, token, key.public_key(), target, seen)
    role.assume_role.assert_called_once()
    kwargs = role.assume_role.call_args.kwargs
    assert kwargs["DurationSeconds"] == 900 and token not in str(kwargs)
    statements = json.loads(kwargs["Policy"])["Statement"]
    assert len([r for r in statements if r["Effect"] == "Allow"]) == 1
    assert statements[0]["Action"] == ["s3:GetObjectVersion"]
    assert statements[0]["Condition"] == {"StringEquals": {"s3:VersionId": target["version"]}}


def test_outage_and_missing_object_do_not_prove_expiry(tool, monkeypatch):
    class ClientError(Exception):
        def __init__(self, code, status):
            self.response = dict(
                Error=dict(Code=code), ResponseMetadata=dict(HTTPStatusCode=status)
            )

    store = Mock()
    monkeypatch.setattr(tool, "import_module", lambda name: Mock(ClientError=ClientError))
    for reason, status in (("NoSuchKey", 404), ("InternalError", 500), ("ExpiredToken", 500)):
        store.read.side_effect = ClientError(reason, status)
        with pytest.raises(ValueError, match="unexpected"):
            tool.expired_read(store, "pin")
    store.read.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        tool.expired_read(store, "pin")
    store.read.side_effect = None
    with pytest.raises(ValueError, match="retained"):
        tool.expired_read(store, "pin")
    store.read.side_effect = ClientError("ExpiredToken", 403)
    assert tool.expired_read(store, "pin") == "403 ExpiredToken"
