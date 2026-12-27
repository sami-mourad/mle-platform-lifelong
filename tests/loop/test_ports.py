from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.loop.exposure import Allocation, Delegation, Trial
from mle_platform.loop.storage import LocalStore

NOW = "2026-01-01T00:00:00Z"
END = "2026-01-02T00:00:00Z"


def test_version_race_and_integrity(tmp_path):
    path = tmp_path / "store"
    with closing(LocalStore(path, domain="x")) as store:
        original = store.put("key", b"content")
        with pytest.raises(ValueError, match="precondition"):
            store.put("key", b"overwrite")

        def write(payload):
            with closing(LocalStore(path, domain="x")) as worker:
                try:
                    return worker.put("key", payload, expected=original)
                except ValueError:
                    return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert list(pool.map(write, [b"a", b"b"])).count(None) == 1
        assert len(store.inventory()) == 2
        assert store.read("key", original) == b"content"
        with closing(LocalStore(path, domain="y")) as other, pytest.raises(ValueError):
            other.read("key", original)
        store.db.execute("UPDATE objects SET payload=?", (b"damage",))
        with pytest.raises(ValueError, match="damaged"):
            store.read("key", original)


@pytest.mark.parametrize("mode", ["shadow", "canary", "blue-green"])
def test_record_capped_exposure(tmp_path, mode):
    trial = Trial("trial", "tenant", "sha", mode, 10000, 1, END, "stop on one mismatch")
    with closing(Allocation(tmp_path / "r", trial)) as run:
        args = dict(unit="case", now=NOW, observed="sha")
        with pytest.raises(ValueError, match="tenant"):
            run.record(tenant="other", request="1", **args)
        with pytest.raises(ValueError, match="model"):
            run.record(tenant="tenant", request="1", **{**args, "observed": "bad"})
        for _ in range(2):
            assert run.record(tenant="tenant", request="1", **args) == (
                "shadow" if mode == "shadow" else "treatment"
            )
        with pytest.raises(ValueError, match="cap"):
            run.record(tenant="tenant", request="2", **args)
        run.stop("high latency")
        with pytest.raises(ValueError, match="paused"):
            run.record(tenant="tenant", request="2", **args)
    with pytest.raises(ValueError, match="A/B"):
        replace(trial, mode="ab", basis_points=5000)


def test_delegation_has_no_active_default():
    review = dict(decision="RECOMMEND", parent=3)
    rule = Delegation("fixture-owner", "alerts", END, 4, 10, 3, digest(review))
    args = dict(domain="alerts", now=NOW, cost=4, exposure=10)
    assert rule.advise(review, **args) == "manual"
    assert rule.advise(review, paused=False, **args) == "would-delegate"
    for change in [
        dict(cost=5),
        dict(exposure=11),
        dict(domain="other"),
        dict(now=END),
        dict(revoked=True),
    ]:
        assert rule.advise(review, paused=False, **{**args, **change}) == "manual"
    for change in [dict(parent=4), dict(label=0)]:
        assert rule.advise({**review, **change}, paused=False, **args) == "manual"


def test_dry_review_needs_an_explicit_unpaused_and_unrevoked_issuer():
    review = dict(decision="RECOMMEND", parent=1)
    rule = Delegation("fixture-owner", "alerts", END, 4, 10, 1, digest(review))
    args = dict(domain="alerts", now=NOW, cost=4, exposure=10, paused=False, revoked=False)
    assert rule.advise(review, **args) == "would-delegate"
    for flag in ("paused", "revoked"):
        for value in (None, 0, "", True):
            assert rule.advise(review, **{**args, flag: value}) == "manual"
    assert replace(rule, issuer="other").advise(review, **args) == "manual"
    assert replace(rule, parent=True).advise(review, **args) == "manual"
    for parent in (True, None, 1.0):
        bad = dict(review, parent=parent)
        assert replace(rule, evidence=digest(bad)).advise(bad, **args) == "manual"
