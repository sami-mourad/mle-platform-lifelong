"""Adverse examples for the local, single-writer watch and release boundary."""

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from mle_platform.loop.evidence import digest, instant
from mle_platform.loop.files import tree
from mle_platform.orchestration import release_watch as watch
from mle_platform.orchestration.cycles import now, read, write
from mle_platform.projects.edge_sign import handoff, transfer
from mle_platform.projects.edge_sign.authority import Authority
from mle_platform.projects.edge_sign.policy import DAY
from mle_platform.projects.edge_sign.serving import Handle

START = "2026-01-01T00:00:00Z"
DUE = "2026-02-01T00:00:00Z"


def revision(epoch: int, letter: str) -> dict:
    return dict(
        dataset=watch.DATASET,
        epoch=epoch,
        rows=18,
        content=digest(letter),
        training=digest([letter, epoch]),
        contract=digest("fixed"),
    )


def staged(home: Path) -> dict:
    watch.configure(home, START, days=30, mode="focused", initial=revision(1, "a"))
    watch.offer(home, revision(2, "b"), DUE)
    before = watch.tick(home, DUE)
    row = watch.state(home)
    row["candidates"][digest("b")] = dict(review=before["review"], intent=before["intent"])
    row["seen"].append(digest("b"))
    row["trained"] = row["available"]
    write(home / watch.FILE, row)
    watch.tick(home, DUE)
    return watch.state(home)


def head() -> dict:
    return dict(
        bundle=dict(training=revision(1, "a")["training"]), epoch=1, evidence=dict(kind="bootstrap")
    )


def test_same_content_keeps_candidate_but_rejects_old_offers(tmp_path: Path) -> None:
    before = staged(tmp_path)
    watch.offer(tmp_path, revision(4, "b"), DUE)
    status = watch.tick(tmp_path, DUE)
    assert status["training"] == before["available"] and status["latest_offered_cutoff"] == 4
    assert (
        handoff.admission(watch.state(tmp_path), head(), DUE)["intent"]
        == before["observation"]["intent"]
    )
    with pytest.raises(ValueError, match="stale"):
        watch.offer(tmp_path, revision(3, "c"), DUE)
    watch.offer(tmp_path, revision(5, "c"), DUE)
    with pytest.raises(ValueError, match="no current candidate"):
        handoff.admission(watch.state(tmp_path), head(), DUE)


def test_reserve_holds_out_next_period_even_on_decline(tmp_path: Path) -> None:
    cuts = tuple(n * DAY for n in (40, 70, 100))
    assert handoff.reserve_window(tmp_path, "one", 10 * DAY, cuts) == 10 * DAY
    assert handoff.reserve_window(tmp_path, "one", 10 * DAY, cuts) == 10 * DAY
    assert handoff.reserve_window(tmp_path, "two", 11 * DAY, cuts) == 40 * DAY
    with pytest.raises(ValueError, match="superseded"):
        handoff.reserve_window(tmp_path, "one", 10 * DAY, cuts)
    with pytest.raises(handoff.InsufficientWindow):
        handoff.bounds(94 * DAY, cuts)


def event(decision: str) -> dict:
    return dict(previous="receipt", parent=1, evidence=dict(decision=decision))


@pytest.mark.parametrize("decision", ["HOLD", "REJECT"])
def test_policy_veto_not_overridable(tmp_path: Path, decision: str) -> None:
    ev = event(decision)
    info, ok = handoff._ticket(tmp_path, ev, approve=None, decline=None)
    assert not ok and info["approval"] is None
    key = digest(read(tmp_path / info["proposal"]))
    with pytest.raises(ValueError, match="did not recommend"):
        handoff._ticket(tmp_path, ev, approve=key, decline=None)


def test_vote_expires_and_decline_survives_reissue(tmp_path: Path) -> None:
    ev = event("RECOMMEND")
    info, _ = handoff._ticket(tmp_path, ev, approve=None, decline=None)
    key = info["approval"]
    head = dict(approval="receipt", epoch=1)
    handoff.preflight_vote(tmp_path, key, head, None, info["issued"])
    original = tree(tmp_path)
    with pytest.raises(ValueError, match="expired"):
        handoff.preflight_vote(
            tmp_path, key, head, None, (instant(info["issued"]) + timedelta(hours=1)).isoformat()
        )
    with pytest.raises(ValueError, match="changed"):
        handoff.preflight_vote(tmp_path, key, head, "other", now())
    with pytest.raises(ValueError, match="changed"):
        handoff.preflight_vote(tmp_path, key, dict(head, epoch=2), None, now())
    assert tree(tmp_path) == original
    verdict, ok = handoff._ticket(tmp_path, ev, approve=None, decline=key)
    assert not ok and verdict["status"] == "declined"
    with pytest.raises(ValueError, match="declined"):
        handoff._ticket(tmp_path, ev, approve=key, decline=None)
    assert handoff._ticket(tmp_path, ev, approve=None, decline=None) == (verdict, False)


def test_failed_comparison_can_be_recomputed_without_refitting(tmp_path: Path) -> None:
    row = staged(tmp_path)
    assert watch.pending_comparison(row) is None
    row.update(continuing=True, authority="local", generation=1)
    write(tmp_path / watch.FILE, row)
    key = watch.pending_comparison(row)
    assert key
    watch.comparison_failed(tmp_path, key)
    row = watch.state(tmp_path)
    assert row["observation"]["action"] == "failed-review"
    assert watch.pending_comparison(row) is None
    assert handoff.admission(row, head(), now())["intent"] == key


def test_expired_key_hidden_on_next_wake(tmp_path: Path) -> None:
    row = staged(tmp_path)
    row["candidates"][digest("b")]["comparison"] = dict(
        status="awaiting operator", approval="old", issued=START
    )
    status = watch.describe(row, DUE)
    assert status["comparison"] == dict(status="expired", approval=None, issued=START)


def test_cannot_borrow_another_operator_binding(tmp_path: Path) -> None:
    row = dict(authority=str(tmp_path), enrolled=START)
    watch.bind_owner(tmp_path / "a", row, claim=True)
    watch.bind_owner(tmp_path / "a", row)
    for other in (tmp_path / "b", tmp_path / "b" / ".." / "c"):
        with pytest.raises(ValueError, match="another watch"):
            watch.bind_owner(other, row, claim=True)


def test_no_receipt_substitution_or_symlink(tmp_path: Path) -> None:
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "model").write_bytes(b"frozen")
    stamp = tree(folder)
    target = tmp_path / "target"
    transfer._publish(folder, target, stamp)
    transfer._publish(folder, target, stamp)
    (target / "model").write_bytes(b"changed")
    with pytest.raises(ValueError, match="destination"):
        transfer._publish(folder, target, stamp)
    (tmp_path / "alias").symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError, match="redirected"):
        transfer.local(tmp_path, tmp_path / "alias" / "model")


def test_changed_seal_fails_before_model_import(tmp_path: Path) -> None:
    key = digest("staged")
    folder = tmp_path / "candidates" / key
    attempt = "attempt-" + "a" * 16
    write(folder / "staged.json", dict(attempt=attempt, result=digest("seal")))
    write(folder / attempt / "candidate.json", dict(changed=True))
    with pytest.raises(ValueError, match="receipt"):
        transfer._staged(tmp_path, dict(intent=key, receipt=digest("seal")), revision(1, "a"))


def test_handle_rejects_predecision_cases_and_an_unconfirmed_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = dict(
        epoch=2,
        owner="operator",
        mirror=True,
        bundle={},
        evidence=dict(
            policy=dict(threshold=0.5),
            as_of=int(instant(DUE).timestamp()),
            handoff={"active": True},
        ),
    )
    authority = SimpleNamespace(history=lambda: [release])
    monkeypatch.setattr("mle_platform.projects.edge_sign.serving.load", lambda _bundle: None)
    handle = Handle.pin(authority)
    assert not handle.eligible(dict(prediction_time=DUE))
    assert handle.eligible(dict(prediction_time="2026-02-01T00:00:01Z"))
    release["mirror"] = False
    with pytest.raises(ValueError, match="unconfirmed"):
        Handle.pin(authority)


def test_background_cannot_publish(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="background"):
        handoff.review(tmp_path, tmp_path, expected=digest("job"), approve=digest("yes"))


def test_wrong_reconcile_cannot_write_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = Authority(tmp_path)
    event = dict(evidence=dict(handoff=dict(protocol="test")), approval="voted")
    monkeypatch.setattr(db, "history", lambda: [event])
    monkeypatch.setattr("mle_platform.projects.edge_sign.registry.alias", lambda _: "1")
    try:
        with pytest.raises(ValueError, match="exact"):
            db.reconcile(None, expected="not-voted")
    finally:
        db.close()


def test_still_valid_vote_cannot_claim_the_next_candidates_window(tmp_path: Path) -> None:
    row = staged(tmp_path)
    prev = digest("old proposal")
    current = digest("new proposal")
    entry = row["candidates"][digest("b")]
    for receipt in (None, current):
        if receipt:
            entry["comparison"] = dict(status="awaiting operator", approval=receipt, issued=DUE)
        with pytest.raises(ValueError, match="different candidate"):
            handoff.admission(row, head(), DUE, vote=prev)
    assert handoff.admission(row, head(), DUE, vote=current) == entry


def test_recovery_hides_obsolete_vote_on_same_clock(tmp_path: Path) -> None:
    row = staged(tmp_path)
    row.update(approval=digest("first"), generation=2, continuing=True, authority="trusted")
    entry = row["candidates"][digest("b")]
    entry.update(
        intent=watch.describe(row, DUE)["intent"],
        comparison=dict(status="awaiting operator", approval=digest("offer"), issued=DUE),
    )
    assert watch.describe(row, DUE)["comparison"] == entry["comparison"]
    row.update(approval=digest("fallback"), generation=3)
    row["observation"] = watch.describe(row, DUE)
    assert row["observation"]["action"] == "request-new-data"
    assert row["observation"]["comparison"] is None
    assert watch.pending_comparison(row) is None
