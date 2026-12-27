"""An unavailable permission service must never turn a failed check into a green one."""

from __future__ import annotations

import json
import os
import subprocess
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

from mle_platform.loop.evidence import Record, digest
from mle_platform.loop.versioned_s3 import (
    IMAGE,
    SCHEMA,
    SCOPES,
    VersionedStore,
    checked_response,
    client,
    session_policy,
    verify_controls,
)
from mle_platform.orchestration import qualification
from mle_platform.orchestration.cycles import stamp, write

ROOT = Path(__file__).resolve().parents[2]
BUCKET = "lifelong-" + "f" * 20


@pytest.fixture
def outcome() -> Record:
    checks = {}
    for name in SCOPES:
        wrong = {s: "403 AccessDenied" for s in SCOPES if s != name}
        checks[name] = dict(
            pinned_read=True,
            foreign=wrong,
            **dict.fromkeys(
                (
                    "other_version",
                    "latest",
                    "list_bucket",
                    "overwrite",
                    "write_head",
                    "delete",
                    "retention_bypass",
                ),
                "403 AccessDenied",
            ),
        )
    return dict(
        schema=SCHEMA,
        image=IMAGE,
        controls=checks,
        iam_enforcement="verified",
        session_seconds=900,
        retention="COMPLIANCE",
        native_if_match_stale_rejected=True,
        if_none_match_duplicate_rejected=True,
        digest_mismatch_rejected=True,
        cross_domain_read_rejected=True,
        pinned_version_read_after_overwrite=True,
        unpinned_receipt_denied=True,
        cas_authority="native S3",
        race_winners=1,
        versions_in_race=3,
    )


@pytest.mark.parametrize(
    "field",
    [
        "image",
        "controls",
        "iam_enforcement",
        "retention",
        "native_if_match_stale_rejected",
        "if_none_match_duplicate_rejected",
        "digest_mismatch_rejected",
        "cross_domain_read_rejected",
        "pinned_version_read_after_overwrite",
        "unpinned_receipt_denied",
        "race_winners",
        "versions_in_race",
    ],
)
def test_missing_controls_fail(outcome: Record, field: str) -> None:
    verify_controls(outcome)
    del outcome[field]
    with pytest.raises(ValueError):
        verify_controls(outcome)


@pytest.mark.parametrize(
    "value", ["404 NoSuchKey", "Connection refused", "read", "403 InvalidAccessKeyId", None]
)
def test_one_failed_denial_is_enough(outcome: Record, value: str | None) -> None:
    outcome["controls"]["day"]["foreign"]["week"] = value
    with pytest.raises(ValueError, match="cross-domain"):
        verify_controls(outcome)


def test_legacy_success_does_not_qualify() -> None:
    with pytest.raises(ValueError):
        verify_controls(
            dict(
                cas_authority="SQLite",
                cross_domain_read_rejected=True,
                race_winners=1,
                iam_enforcement="unverified",
            )
        )


def test_foreign_token_and_unapproved_scope() -> None:
    with pytest.raises(ValueError, match="disposable"):
        VersionedStore(None, "production", "gas")
    with pytest.raises(ValueError, match="foreign"):
        VersionedStore(None, BUCKET, "day").read(
            "item", json.dumps(dict(bucket=BUCKET, name="week/item"))
        )
    for name in ("day/*", "day/item?", "week/../item", "gas/other/item", "other/item"):
        with pytest.raises(ValueError, match="resource"):
            session_policy(BUCKET, name, "sample-v1")
    policy = session_policy(BUCKET, "ratings/receipt", "sample-v1")["Statement"]
    assert policy[0]["Condition"] == {"StringEquals": {"s3:VersionId": "sample-v1"}}
    assert policy[0]["Action"] == ["s3:GetObjectVersion"]
    assert "s3:GetObject" in policy[1]["Action"] and policy[1]["Effect"] == "Deny"
    with pytest.raises(ValueError, match="loopback"):
        client(0, {})


def test_exact_pinned_bytes() -> None:
    raw = b"R" * 16 + b"bound"
    for ver, content in (("a", raw), ("a", raw[:-1]), ("b", raw)):
        body = BytesIO(content)
        response = {"VersionId": ver, "ETag": '"' + "a" * 32 + '"', "Body": body}
        if content == raw and ver == "a":
            assert checked_response(response, "a", sha256(raw).hexdigest())[0] == b"bound"
        else:
            with pytest.raises(ValueError):
                checked_response(response, "a", sha256(raw).hexdigest())
        assert body.closed


def test_stale_or_blocked_sensor() -> None:
    now = "2026-12-27T08:00:00Z"
    tick = {"observed": now, "reason": "settled"}
    assert qualification.health(tick, now)["dispatch_healthy"]
    for at in ("2026-12-27T07:59:59Z", "2026-12-27T08:03:01Z"):
        assert not qualification.health(tick, at)["sensor_fresh"]
    tick["reason"] = "waiting-for-prerequisites"
    assert not qualification.health(tick, now)["dispatch_healthy"]


def test_qualification_reuses_key_not_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = "2026-12-27"
    head = {"intent": stamp(day).key, "day": day}
    write(tmp_path / "latest.json", head)
    monkeypatch.setattr(qualification, "audit", lambda _: dict(result=digest(head)))
    req = qualification.enqueue(tmp_path)
    assert req == qualification.enqueue(tmp_path)
    assert stamp(day, req["key"]).key != head["intent"]
    assert qualification.workspace(tmp_path, req).parent == tmp_path / "checks"
    write(tmp_path / "latest.json", dict(head, index=100))
    with pytest.raises(ValueError, match="stale qualification"):
        qualification.workspace(tmp_path, req)


@pytest.mark.skipif(
    not os.getenv("LIFELONG_STORAGE_PYTHON"),
    reason="optional isolated S3 fixture with Docker and boto3",
)
def test_private_storage_live() -> None:
    result = subprocess.check_output(
        [os.environ["LIFELONG_STORAGE_PYTHON"], "-B", str(ROOT / "tools/live_storage.py")],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        cwd=ROOT,
        timeout=120,
    )
    proof = json.loads(result)
    assert proof["payload_sha256"] == sha256(b"synthetic").hexdigest()
    verify_controls(proof)


def test_sleep_does_not_hide_failed_observation() -> None:
    from mle_platform.orchestration.continuity import transitions

    values = [
        dict(at="2026-12-26T23:59:00Z", state="SKIPPED"),
        dict(at="2026-12-27T08:01:00Z", state="FAILURE"),
        dict(at="2026-12-27T08:03:00Z", state="SUCCESS"),
    ]
    power = dict(
        powerEvents=[
            dict(at="2026-12-27T08:00:00.0000000Z", event=107),
            dict(at="2026-12-27T00:00:00Z", event=42),
        ]
    )
    assert transitions(values, power)[0]["elapsed_to_observation_seconds"] == 180.0
    assert transitions(values[:-1], power)[0]["next_healthy_observation"] is None


def test_windows_check_requires_active_session_and_limited_trigger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(ROOT))
    import operations

    task = {
        "registered": True,
        "state": "Running",
        "currentUser": True,
        "trigger": "MSFT_TaskLogonTrigger",
        "privileges": "Limited",
        "instances": "IgnoreNew",
    }
    connected = {"connected": True}
    operations.check_session(task, connected)
    for field in task:
        with pytest.raises(SystemExit):
            operations.check_session({**task, field: None}, connected)
    for session in (None, {}, {"connected": False}):
        with pytest.raises(SystemExit):
            operations.check_session(task, session)


def test_session_survives_short_service_restart_and_exits_on_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(ROOT))
    import operations

    states = iter(["inactive", "inactive", "active", "inactive", "inactive", "inactive"])
    waits: list[int] = []
    monkeypatch.setattr(operations, "HOME", tmp_path)
    monkeypatch.setattr(operations, "systemd", lambda *args, **kwargs: 0)
    monkeypatch.setattr(operations, "time", SimpleNamespace(sleep=waits.append))
    monkeypatch.setattr(
        operations,
        "subprocess",
        SimpleNamespace(run=lambda *args, **kwargs: SimpleNamespace(stdout=next(states))),
    )
    for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.setenv(name, "test")
    operations.session()
    assert waits == [3, 3, 20, 3, 3]
