"""A review deadline is independent of training eligibility and the daily rehearsal."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.orchestration import release_watch as watch
from mle_platform.orchestration.cycles import now
from mle_platform.projects.edge_sign.authority import Authority

START = "2026-01-01T00:00:00Z"
EARLY = "2026-01-30T23:59:59Z"
DUE = "2026-01-31T00:00:00Z"
LATER = "2026-02-01T00:00:00Z"


def revision(sequence: int, text: str) -> dict:
    return dict(
        epoch=sequence,
        content=digest(text),
        contract=digest("contract"),
        dataset="bitcoin-alpha",
        rows=12,
        training=digest([sequence, text]),
    )


def enroll(home: Path) -> None:
    watch.configure(home, START, days=30, mode="alongside", initial=revision(1, "a"))


def test_one_review_no_same_snapshot_refit(tmp_path: Path) -> None:
    enroll(tmp_path)
    assert watch.tick(tmp_path, EARLY)["action"] == "waiting"
    assert watch.tick(tmp_path, DUE)["action"] == "request-new-data"
    watch.offer(tmp_path, revision(2, "a"), DUE)
    assert watch.tick(tmp_path, LATER)["action"] == "request-new-data"
    assert len(watch.state(tmp_path)["reviews"]) == 1
    assert watch.state(tmp_path)["last_upgrade"] is None


def test_both_conditions_required_and_stale_head_refused(tmp_path: Path) -> None:
    enroll(tmp_path)
    watch.offer(tmp_path, revision(2, "b"), EARLY)
    assert watch.tick(tmp_path, EARLY)["action"] == "waiting"
    current = watch.tick(tmp_path, DUE)
    assert current["action"] == "stage-candidate"
    watch.offer(tmp_path, revision(3, "c"), LATER)
    assert watch.tick(tmp_path, LATER)["intent"] != current["intent"]
    with pytest.raises(ValueError, match="stale"):
        watch.stage(tmp_path, Path("unused"), current["intent"], LATER)


def test_invalid_offer_does_not_advance(tmp_path: Path) -> None:
    enroll(tmp_path)
    before = watch.state(tmp_path)
    for bad in [
        revision(0, "a"),
        revision(1, "b"),
        dict(revision(2, "b"), contract=digest(3)),
        dict(revision(2, "b"), dataset="other"),
        dict(revision(2, "b"), epoch=True),
    ]:
        with pytest.raises(ValueError):
            watch.offer(tmp_path, bad, EARLY)
    assert before == watch.state(tmp_path)
    assert json.dumps(before)


def test_deadline_reconfig_keeps_anchor(tmp_path: Path) -> None:
    enroll(tmp_path)
    watch.configure(tmp_path, EARLY, days=30, mode="focused")
    assert watch.focused(tmp_path)
    assert watch.tick(tmp_path, DUE)["action"] == "request-new-data"
    assert watch.tick(tmp_path, START)["action"] == "clock-regressed"
    for days in [0, False, -1, 1.0, 1000000000]:
        with pytest.raises(ValueError):
            watch.configure(tmp_path, DUE, days=days, mode="focused")
    (tmp_path / "paused").touch()
    assert watch.tick(tmp_path, LATER)["action"] == "paused"


@pytest.fixture
def ledger(tmp_path: Path):
    enroll(tmp_path)
    folder = tmp_path / "trusted"
    folder.mkdir()
    registry = Mock()
    aliases = {}
    registry.get_registered_model.return_value = SimpleNamespace(aliases=aliases)
    registry.set_registered_model_alias.side_effect = lambda _name, alias, version: aliases.update(
        {alias: version}
    )
    db = Authority(folder)

    def propose(kind: str, version: str, *, artifact=None, incumbent=None) -> dict:
        bundle = dict(
            role="challenger" if kind == "promotion" else "baseline",
            version=version,
            artifact=artifact or digest(version),
            training=revision(1, "a")["training"],
            contract=dict(target="negative_rating", schema="edge_sign_v1"),
        )
        evidence = dict(
            kind=kind, decision="RECOMMEND", bundle=digest(bundle), incident="test only"
        )
        if kind == "promotion":
            evidence["incumbent"] = incumbent or digest(db.history()[-1]["bundle"])
        return dict(db.proposal(bundle, evidence, "operator"), issued=now())

    def commit(event: dict) -> int:
        return db.commit(event, digest(event), registry, lambda _: None)

    try:
        commit(propose("bootstrap", "1"))
        db.reconcile(registry)
        initial = watch.configure(tmp_path, now(), days=30, mode="alongside", authority=folder)
        assert initial["anchor_source"] == "enrollment"
        yield db, registry, propose, commit
    finally:
        db.close()


def test_real_ledger_anchor_only_moves_for_confirmed_operator_upgrade(
    tmp_path: Path, ledger
) -> None:
    db, registry, propose, commit = ledger
    event = propose("promotion", "2")
    assert commit(event) == 2
    with pytest.raises(ValueError, match="unconfirmed"):
        watch.tick(tmp_path, now())
    db.reconcile(registry)
    upgrade = watch.tick(tmp_path, now())
    assert upgrade["anchor_source"] == "operator-promotion"
    assert datetime.fromisoformat(upgrade["due"]) - datetime.fromisoformat(
        upgrade["anchor"]
    ) == timedelta(days=30)
    assert datetime.fromisoformat(upgrade["anchor"]) <= datetime.now(UTC)
    assert commit(event) == 2
    commit(propose("recovery", "1"))
    db.reconcile(registry)
    db.reconcile(registry)
    assert watch.tick(tmp_path, now())["anchor"] == upgrade["anchor"]
    assert db.db.execute("select count(*) from release_clock").fetchone()[0] == 3
    db.db.execute("update release set approval='modified' where epoch=2")
    db.db.commit()
    with pytest.raises(ValueError, match="broken operator"):
        watch.tick(tmp_path, now())


@pytest.mark.parametrize(
    ("version", "changed"),
    [
        ("2", {}),
        ("2", {"artifact": digest("different")}),
        ("3", {"artifact": digest("2")}),
        ("3", {"incumbent": digest("unrelated")}),
    ],
)
def test_no_clock_credit_for_invalid_promotion(tmp_path: Path, ledger, version, changed) -> None:
    db, registry, propose, commit = ledger
    commit(propose("promotion", "2"))
    db.reconcile(registry)
    watch.tick(tmp_path, now())
    before = watch.state(tmp_path)
    invalid = propose("promotion", version, **changed)
    with pytest.raises(ValueError, match="invalid operator promotion"):
        commit(invalid)
    assert len(db.history()) == 2
    # Simulate a ledger produced before the publication checks existed.
    with db.db:
        db.db.execute(
            "insert into release values (3,?,?,1)", (digest(invalid), json.dumps(invalid))
        )
        db.db.execute("insert into release_clock values (3,?)", (now(),))
    with pytest.raises(ValueError, match="invalid operator promotion"):
        watch.tick(tmp_path, now())
    assert watch.state(tmp_path) == before


@pytest.mark.parametrize(
    ("mutation", "error"),
    [
        ("delete from release_clock where epoch=2", "unconfirmed"),
        ("update release set mirror=0 where epoch=1", "unconfirmed"),
        ("update release_clock set confirmed='2020-01-01T00:00:00Z' where epoch=2", "confirmation"),
        (
            "update release_clock set confirmed=replace(confirmed,'+00:00','Z') where epoch=2",
            "history changed",
        ),
        (
            "update release_clock set confirmed=replace(confirmed,'+00:00','Z') where epoch=1",
            "history changed",
        ),
    ],
)
def test_replay_checks_prior_confirmations_after_recovery(tmp_path: Path, ledger, mutation, error):
    db, registry, propose, commit = ledger
    commit(propose("promotion", "2"))
    db.reconcile(registry)
    commit(propose("recovery", "1"))
    db.reconcile(registry)
    watch.tick(tmp_path, now())
    before = watch.state(tmp_path)
    with db.db:
        db.db.execute(mutation)
    with pytest.raises(ValueError, match=error):
        watch.tick(tmp_path, now())
    assert watch.state(tmp_path) == before


def test_focused_preserves_pending_day(tmp_path: Path) -> None:
    from mle_platform.orchestration.cycles import due, stamp, write

    enroll(tmp_path)
    watch.configure(tmp_path, START, days=30, mode="focused")
    assert due(tmp_path, START).reason == "focused"
    day = START[:10]
    write(tmp_path / "pending.json", dict(day=day, intent=stamp(day).key))
    assert due(tmp_path, DUE).reason == "recover"


def test_fenced_completion_cannot_move_watch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    enroll(tmp_path)
    watch.offer(tmp_path, revision(2, "b"), EARLY)
    intent = watch.tick(tmp_path, DUE)["intent"]

    def racing_fit(*_args):
        watch.offer(tmp_path, revision(3, "c"), LATER)
        return {"mock": "completed"}

    monkeypatch.setattr(watch, "fit", racing_fit)
    monkeypatch.setattr(watch, "now", lambda: LATER)
    with pytest.raises(ValueError, match="stale result"):
        watch.stage(tmp_path, Path("unused"), intent, DUE)
    assert watch.state(tmp_path)["candidates"] == {}
    assert watch.state(tmp_path)["last_upgrade"] is None
    assert watch.state(tmp_path)["available"] == revision(3, "c")


def test_blocked_attempt_and_disabled_switch(tmp_path: Path) -> None:
    enroll(tmp_path)
    watch.offer(tmp_path, revision(2, "b"), EARLY)
    intent = watch.tick(tmp_path, DUE)["intent"]
    watch.hold(tmp_path, intent)
    assert watch.tick(tmp_path, LATER)["action"] == "failed-review"
    watch.configure(tmp_path, LATER, days=30, mode="off")
    assert watch.tick(tmp_path, LATER)["action"] == "off"
