"""The optional emulator rehearsal can run independently of the live watch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from mle_platform.orchestration import release_watch

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "local_actions.py"


@pytest.fixture
def action(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    return import_module("local_actions")


def test_key_matches_real_watch_and_survives_retry(action: ModuleType) -> None:
    snapshot = dict(epoch=1, content="a" * 64)
    observed = datetime.fromtimestamp(action.DUE, UTC).isoformat()
    watch = release_watch.describe(
        dict(
            dataset=release_watch.DATASET,
            model=release_watch.MODEL,
            mode="focused",
            enrolled=action.ENROLLED,
            last_upgrade=action.ENROLLED,
            upgrade=action.UPGRADE,
            high_water=action.ENROLLED,
            approval=action.UPGRADE,
            days=31,
            trained=snapshot,
            available=snapshot,
            seen=[snapshot["content"]],
            candidates={},
            reviews={},
        ),
        observed,
    )
    assert watch["due"] == observed and watch["action"] == "request-new-data"
    for change in ({}, dict(observed=action.DUE + 123, revision=8)):
        request = action.request(**change)
        assert request["ExpressionAttributeValues"][":review"]["M"] == {
            "id": {"S": watch["review"]},
            "action": {"S": "request-review"},
            "authority": {"S": "manual"},
        }
        assert set(request["ExpressionAttributeNames"].values()).isdisjoint({"release", "approval"})


@pytest.mark.parametrize("verb", ["train", "release", "approve", "delete"])
def test_client_only_accepts_review(action: ModuleType, verb: str) -> None:
    db = Mock()
    db.exceptions.ConditionalCheckFailedException = RuntimeError
    with pytest.raises(ValueError, match="manual review"):
        action.write(db, action=verb)
    db.update_item.assert_not_called()


def test_server_failure_is_not_a_rejection(action: ModuleType) -> None:
    class Condition(Exception):
        def __init__(self) -> None:
            self.response = dict(
                Error=dict(Code="ConditionalCheckFailedException"),
                ResponseMetadata=dict(HTTPStatusCode=500),
            )

    db = SimpleNamespace(
        exceptions=SimpleNamespace(ConditionalCheckFailedException=Condition),
        update_item=Mock(side_effect=Condition),
    )
    with pytest.raises(Condition):
        action.write(db)


def test_unexpected_mutation_fails_readback(action: ModuleType) -> None:
    db = Mock()
    db.get_item.return_value = {
        "Item": dict(
            action.initial(),
            revision={"N": "8"},
            review=action.request()["ExpressionAttributeValues"][":review"],
            release={"S": "moved"},
        )
    }
    with pytest.raises(ValueError, match="unsupported"):
        action.second(db)
    db.update_item.assert_not_called()


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("LOCALSTACK_ACTIONS") != "1",
    reason="requires an offline pinned LocalStack image and Docker",
)
def test_emulator_request_replay() -> None:
    probe = subprocess.run(
        [sys.executable, "-ISB", str(SCRIPT)], stdout=subprocess.PIPE, timeout=230, check=False
    )
    outcome = json.loads(probe.stdout)
    assert probe.returncode == 0, (outcome.get("phase"), outcome.get("failure"))
    assert outcome["status"] == "pass" and not outcome["iam_verified"]
    assert outcome["concurrent"] == {"accepted": 1, "condition-refused": 1}
    assert outcome["new_process_verified"] and outcome["requests"] == 1
    assert outcome["release_unchanged"] and outcome["approval_unchanged"]
    assert len(outcome["denials"]) == 6 and len(outcome["retries"]) == 2
    assert (
        set(outcome["denials"].values())
        == set(outcome["retries"].values())
        == {"condition-refused"}
    )
