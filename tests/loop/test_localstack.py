"""Failure cases that cannot open sockets or require optional SDKs."""

from io import BytesIO
from unittest.mock import Mock

import pytest

from mle_platform.loop import localstack


@pytest.mark.parametrize("port", [False, 0, -1, 65536, "443", "https://example.org/"])
def test_loopback_only(port):
    with pytest.raises(ValueError, match="port"):
        localstack.loopback_client(port)


def test_provider_and_retention_denied(tmp_path):
    with pytest.raises(ValueError, match="bucket"):
        localstack.LocalStackStore(tmp_path, domain="a", port=4566, bucket="production")
    with pytest.raises(ValueError, match="retention"):
        localstack.LocalStackStore(
            tmp_path,
            domain="a",
            port=4566,
            bucket="mle-drill-0000000000000000",
            retention="compliance",
        )


def test_conditional_write_ignored_or_missing_version(monkeypatch, tmp_path):
    client = Mock()
    monkeypatch.setattr(localstack, "loopback_client", lambda _: client)
    client.get_bucket_versioning.return_value = {"Status": "Enabled"}
    journal = tmp_path / "journal.db"
    for token, reason in [("null", "versioned"), ("abc", "create-only")]:
        client.put_object.return_value = {"VersionId": token}
        with pytest.raises(ValueError, match=reason):
            localstack.LocalStackStore(
                journal, domain="a", port=4566, bucket="mle-drill-0000000000000000"
            )
        assert not journal.exists()
    assert client.close.call_count == 2


@pytest.mark.parametrize("token,message", [("a", "damaged"), ("b", "wrong S3 version")])
def test_untrusted_payload_or_wrong_version(token, message):
    body = BytesIO(b"tampered")
    client = Mock()
    client.get_object.return_value = {"VersionId": token, "Body": body}
    with pytest.raises(ValueError, match=message):
        localstack._get(client, "bucket", "key", "a", "0" * 64)
    assert body.closed
