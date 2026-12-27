from contextlib import closing
from dataclasses import replace

import pytest

from mle_platform.loop.planner import Intent, Ledger


def test_catchup_ambiguous_remote_and_fencing(tmp_path):
    now = "2026-01-01T00:00:00Z"
    later = "2026-01-01T00:15:00Z"
    item = Intent("source", 0, 10, now, 1, 3)
    second = replace(item, start=10, stop=20)
    path = tmp_path / "ledger"
    with closing(Ledger(path, 4)) as ledger:
        assert ledger.wake(item, now, head=1, ready=False)[0] == "unavailable"
        assert ledger.wake(item, now, head=1) == ("reserve", 1)
        assert ledger.wake(item, now, head=1) == ("reserved", 1)
    with closing(Ledger(path, 4)) as ledger:
        assert ledger.wake(item, later, head=1) == ("reserve", 2)
        with pytest.raises(ValueError, match="stale"):
            ledger.transition(item, 1, later, phase="submitting")
        ledger.transition(item, 2, later, phase="submitting")
        assert ledger.wake(second, later, head=1)[0] == "insufficient-credit"
        assert ledger.wake(item, later, head=1)[0] == "reconcile"
        ledger.transition(item, 2, later, phase="submitted", provider="provider-19")
        with pytest.raises(ValueError, match="settlement"):
            ledger.transition(
                item, 2, later, phase="settled", provider="other", cost=1, result="digest"
            )
        ledger.transition(
            item, 2, later, phase="settled", provider="provider-19", cost=1, result="digest"
        )
        assert ledger.wake(second, now, head=1)[0] == "clock-regressed"
        assert ledger.wake(second, later, head=1)[0] == "reserve"
        assert ledger.wake(item, later, head=1)[0] == "settled"


def test_equivalent_instants_have_one_ticket(tmp_path):
    now = "2026-01-01T00:00:00Z"
    first = Intent("source", 0, 2, now, 1, 1)
    equivalent = replace(first, due="2026-01-01T01:00:00.000000+01:00")
    with closing(Ledger(tmp_path / "ledger", 2)) as ledger:
        assert ledger.wake(first, now, head=1) == ("reserve", 1)
        assert ledger.wake(equivalent, now, head=1) == ("reserved", 1)
        assert first.key == equivalent.key
        assert ledger.db.execute("SELECT sum(cost) FROM jobs").fetchone() == (1,)


def test_expiry_releases_credit_to_another_slice_without_reusing_fence(tmp_path):
    now = "2026-01-01T00:00:00Z"
    later = "2026-01-01T00:05:00Z"
    first = Intent("source", 0, 2, now, 1, 1)
    other = replace(first, start=2, stop=4)
    path = tmp_path / "ledger"
    with closing(Ledger(path, 1)) as ledger:
        assert ledger.wake(first, now, head=1) == ("reserve", 1)
    with closing(Ledger(path, 1)) as ledger:
        assert ledger.wake(other, later, head=1) == ("reserve", 1)
        with pytest.raises(ValueError):
            ledger.transition(first, 1, later, phase="submitting")
        assert ledger.wake(first, later, head=1)[0] == "insufficient-credit"
        assert ledger.wake(first, "2026-01-01T00:10:00Z", head=1) == ("reserve", 2)
        assert ledger.db.execute("SELECT sum(cost) FROM jobs").fetchone() == (1,)
        with pytest.raises(ValueError, match="stale"):
            ledger.transition(first, 1, "2026-01-01T00:10:00Z", phase="submitting")


def test_changed_parent_fences_reserved_ticket_and_releases_credit(tmp_path):
    now = "2026-01-01T00:00:00Z"
    item = Intent("source", 0, 2, now, 1, 1)
    with closing(Ledger(tmp_path / "ledger", 1)) as ledger:
        assert ledger.wake(item, now, head=1) == ("reserve", 1)
        assert ledger.wake(item, now, head=2)[0] == "stale-parent"
        with pytest.raises(ValueError):
            ledger.transition(item, 1, now, phase="submitting")
        assert ledger.wake(replace(item, parent=2), now, head=2) == ("reserve", 1)


@pytest.mark.parametrize("acknowledged", [False, True])
def test_dispatched_work_retains_credit_across_expiry_and_parent_change(tmp_path, acknowledged):
    now = "2026-01-01T00:00:00Z"
    later = "2026-01-01T01:00:00Z"
    item = Intent("source", 0, 2, now, 1, 1)
    with closing(Ledger(tmp_path / "ledger", 1)) as ledger:
        assert ledger.wake(item, now, head=1) == ("reserve", 1)
        ledger.transition(item, 1, now, phase="submitting")
        if acknowledged:
            ledger.transition(item, 1, now, phase="submitted", provider="p")
        assert ledger.wake(replace(item, parent=2), later, head=2)[0] == "insufficient-credit"
        assert ledger.wake(item, later, head=2) == ("reconcile", 1)
