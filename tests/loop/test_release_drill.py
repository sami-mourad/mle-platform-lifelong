"""Failure probes run without an SDK, scheduler or sibling repository."""

import itertools
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from mle_platform.loop.demo import simulate, verify
from mle_platform.loop.evidence import digest, fit, paired, validate
from mle_platform.loop.journal import OWNER, Approval, Journal

ROOT = Path(__file__).resolve().parents[2]
NOW = "2025-02-01T00:00:00Z"
EXPIRY = "2025-02-02T00:00:00Z"


@pytest.fixture
def snapshot():
    train, evaluation, outcomes = [], [], []
    start = datetime(2025, 1, 1, tzinfo=UTC)
    for i in range(48):
        when = start + timedelta(hours=i)
        at = (when + timedelta(minutes=1)).isoformat()
        row = dict(
            case_id=str(i),
            prediction_time=when.isoformat(),
            vector=[float(i % 2), 1.0],
            label=i % 2,
            label_time=at,
            label_revision=int(i < 44),
        )
        if i >= 44:
            row.update(label=None, label_time=None)
            outcomes.append(
                dict(
                    case_id=str(i),
                    label=i % 2,
                    revision=1,
                    label_time=(when + timedelta(hours=5)).isoformat(),
                )
            )
        (train if i < 32 else evaluation).append(row)
    data = dict(
        train=train,
        evaluation=evaluation,
        train_cutoff="2025-01-02T07:30:00Z",
        evaluation_cutoff="2025-01-02T23:30:00Z",
        feature_names=["signal_rate", "event_count"],
    )
    return {**data, "input_digest": digest(data), "outcomes": outcomes}


def test_cold_verified_journey_and_altered_receipt(tmp_path, snapshot):
    trace = simulate(tmp_path / "run", snapshot)
    result = verify(trace)
    assert result["epochs"] == [1, 2, 3] and result["remedies"] == 4
    receipts = trace["journal"]["attempts"]
    assert [epoch for _, epoch, _ in receipts] == [1, 1, 2, 1, 3]
    assert receipts[0][2]["probability"] != receipts[2][2]["probability"]
    assert receipts[0][2]["model"] == receipts[-1][2]["model"]
    assert trace["hold"]["pending"] == 4
    assert trace["reject"]["decision"] == "REJECT"
    receipts[2][2]["vector"] = [0]
    with pytest.raises(ValueError, match="mismatch"):
        verify(trace)


def test_exact_bounds_and_shared_groups():
    a, b = dict.fromkeys("abc", 0.5), dict(a=0.9, b=0.1, c=0.3)
    labels = dict.fromkeys(a)
    for shared in [True, False]:
        groups = dict(a="a", b="a" if shared else "b", c="c")
        result = paired(a, b, labels, capacity=3, groups=groups)
        changes = []
        for x, y, z in itertools.product([0, 1], repeat=3):
            if shared and x != y:
                continue
            changes.append(
                sum(
                    (p - t) ** 2 - (0.5 - t) ** 2
                    for p, t in zip(b.values(), (x, y, z), strict=True)
                )
                / 3
            )
        assert (result["lower"], result["upper"]) == pytest.approx((min(changes), max(changes)))
    assert paired(a, b, dict.fromkeys(a, 0), capacity=0)["decision"] == "REJECT"
    assert paired(a, a, dict.fromkeys(a, 0), capacity=3)["decision"] == "HOLD"


@pytest.mark.parametrize("bad", [True, None, float("nan"), float("inf"), -1, 1.1, "0.5"])
def test_invalid_input_cannot_pass(bad):
    with pytest.raises(ValueError):
        paired({"a": bad}, {"a": 0.1}, {"a": 0}, capacity=1)


def test_split_and_model_identity(tmp_path, snapshot):
    with closing(Journal(tmp_path / "j", snapshot)) as j:
        other = fit(snapshot["train"], snapshot["feature_names"], target="next_click")
        with pytest.raises(ValueError, match="contract"):
            j.stage(other)
        key = j.stage(j.baseline)
        j.db.execute("UPDATE models SET payload=?", (b"{}",))
        with pytest.raises(ValueError, match="damaged"):
            j.review(key, "bootstrap")
    snapshot["train"][0]["label_time"] = NOW
    snapshot["input_digest"] = digest(
        {k: v for k, v in snapshot.items() if k not in ("input_digest", "outcomes")}
    )
    with pytest.raises(ValueError, match="cutoff"):
        validate(snapshot)


def prepared(j):
    key = j.stage(j.baseline)
    review = j.review(key, "bootstrap")
    return review, Approval(digest(review), OWNER, EXPIRY)


def test_expiry_retry_stale_feedback_and_alias_timeout(tmp_path, snapshot):
    with closing(Journal(tmp_path / "j", snapshot)) as j:
        review, approval = prepared(j)
        with pytest.raises(ValueError, match="expired"):
            j.commit("a", review, approval, EXPIRY)
        assert j.commit("a", review, approval, NOW) == j.commit("a", review, approval, NOW) == 1
        alias = []

        def ambiguous(key):
            alias.append(key)
            raise TimeoutError

        with pytest.raises(TimeoutError):
            j.reconcile(lambda: None, ambiguous)
        j.reconcile(lambda: alias[0], ambiguous)
        assert len(alias) == 1
        with pytest.raises(ValueError, match="stale"):
            j.commit("b", review, approval, NOW)
        old = j.review(alias[0], "recover")
        event = snapshot["outcomes"][0]
        j.observe(event, NOW)
        with pytest.raises(ValueError, match="conflict"):
            j.observe({**event, "label": 1 - event["label"]}, NOW)
        with pytest.raises(ValueError, match="stale"):
            j.commit("c", old, Approval(digest(old), OWNER, EXPIRY), NOW)
        old = j.review(alias[0], "recover")
        j.revoke(alias[0], "correction")
        with pytest.raises(ValueError, match="revoked"):
            j.admit()
        with pytest.raises(ValueError, match="revoked"):
            j.commit("d", old, Approval(digest(old), OWNER, EXPIRY), NOW)


def test_racing_writers(tmp_path, snapshot):
    path = tmp_path / "j"
    with closing(Journal(path, snapshot)) as j:
        review, approval = prepared(j)

    def writer(name):
        with closing(Journal(path)) as j:
            try:
                return j.commit(name, review, approval, NOW)
            except ValueError as exc:
                assert str(exc) == "stale review"
                return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(writer, ["a", "b"])) == {1, None}


@pytest.mark.parametrize("before", [True, False])
def test_abrupt_exit_at_transaction_boundary(tmp_path, snapshot, before):
    path = tmp_path / "j"
    with closing(Journal(path, snapshot)) as j:
        review, approval = prepared(j)
    code = """
import sys,os
from pathlib import Path
from mle_platform.loop.journal import Journal, Approval, OWNER, digest
j=Journal(Path(sys.argv[1]))
review=j.review(sys.argv[2],"bootstrap")
if sys.argv[3]=='True':
    def crash(statement):
        if statement == "COMMIT":
            os._exit(71)
    j.db.set_trace_callback(crash)
j.commit("job",review,Approval(digest(review),OWNER,sys.argv[4]),sys.argv[5])
os._exit(72)
"""
    run = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            code,
            str(path),
            review["candidate"],
            str(before),
            EXPIRY,
            NOW,
        ],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        check=False,
    )
    assert run.returncode == (71 if before else 72)
    with closing(Journal(path)) as j:
        assert j.epoch == (0 if before else 1)
        assert j.commit("job", review, approval, NOW) == 1
        assert j.export()["outbox"] == [[1, 0]]


def test_offline_cli_duplicate_keys_and_standalone(tmp_path):
    scores = tmp_path / "scores.json"
    command = [sys.executable, "-IS", str(ROOT / "run_loop.py"), "evaluate", str(scores)]
    scores.write_text('{"a":0,"a":1}')
    assert subprocess.run(command, check=False).returncode != 0
    scores.write_text(
        json.dumps(
            dict(
                incumbent=dict(a=0.5, b=0.5),
                candidate=dict(a=0.9, b=0.2),
                labels=dict(a=1, b=0),
                capacity=2,
            )
        )
    )
    assert json.loads(subprocess.check_output(command))["decision"] == "RECOMMEND"


def test_read_only_review_freezes_scores_across_cuts(snapshot):
    from mle_platform.loop.review import compare, sensitivity

    for row in snapshot["evaluation"]:
        row["label_revision"] = int(row["label"] is not None)
    snapshot["input_digest"] = digest(
        {k: v for k, v in snapshot.items() if k not in ("input_digest", "outcomes")}
    )
    args = dict(capacity=10, feature="signal_rate")
    initial = compare(snapshot, as_of=snapshot["evaluation_cutoff"], **args)
    later = compare(snapshot, as_of=NOW, **args)
    assert initial["result"]["decision"] == "HOLD"
    assert later["result"]["decision"] == "RECOMMEND"
    assert initial["models"] == later["models"]
    assert initial["paired_inputs"]["candidate"] == later["paired_inputs"]["candidate"]
    assert sensitivity({"a": 0.6, "b": 0.4, "c": 0.4}, {"a": 3, "b": 2, "c": 2}, 4)["groups"] == (
        "b",
        "c",
    )


@pytest.mark.parametrize("delivered", [True, False])
def test_revocation_after_commit_can_recover_with_damaged_incumbent(tmp_path, snapshot, delivered):
    with closing(Journal(tmp_path / "j", snapshot)) as j:
        corrupt = j.baseline
        corrupt["rates"][0] = 0.49
        with pytest.raises(ValueError, match="cold fit"):
            j.stage(corrupt)
        review, approval = prepared(j)
        j.commit("a", review, approval, NOW)
        alias = []
        j.reconcile(lambda: alias[-1] if alias else None, alias.append)
        a = alias[0]
        b = j.stage(fit(snapshot["train"], snapshot["feature_names"], split_feature="signal_rate"))
        for event in snapshot["outcomes"]:
            j.observe(event, NOW)
        change = j.review(b)
        j.commit("b", change, Approval(digest(change), OWNER, EXPIRY), NOW)
        if delivered:
            alias.append(b)
        j.db.execute("UPDATE models SET payload=? WHERE id=?", (b"damaged", b))
        j.revoke(b, "unreadable bytes")
        with pytest.raises(ValueError, match="divergence"):
            j.cancel_revoked(2, lambda: "unknown")
        j.cancel_revoked(2, lambda: alias[-1])
        recover = j.review(a, "recover")
        j.commit("c", recover, Approval(digest(recover), OWNER, EXPIRY), NOW)
        j.reconcile(lambda: alias[-1], alias.append)
        assert j.epoch == 3 and j.admit().model_id == alias[-1] == a
        with pytest.raises(ValueError, match="stale"):
            j.commit("b-again", change, Approval(digest(change), OWNER, EXPIRY), NOW)
