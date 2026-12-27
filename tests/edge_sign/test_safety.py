"""Release journal safety is testable without a running registry or SDK dependencies."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pandas as pd
import pytest

from mle_platform.loop.evidence import digest
from mle_platform.projects.edge_sign.authority import Authority
from mle_platform.projects.edge_sign.features import aligned
from mle_platform.projects.edge_sign.policy import END, finish
from mle_platform.projects.edge_sign.registry import ALIAS, NAME, tree
from mle_platform.projects.edge_sign.serving import load_state


class Mirror:
    def __init__(self):
        self.writes = []
        self.aliases = {}

    def get_registered_model(self, name):
        assert name == NAME
        return self

    def set_registered_model_alias(self, name, alias, version):
        assert name == NAME and alias == ALIAS
        self.writes.append(version)
        self.aliases[alias] = version


def propose(db, v, kind="promotion", target="sign"):
    model = dict(version=v, contract=dict(target=target))
    return db.proposal(
        model,
        dict(decision="RECOMMEND", bundle=digest(model), kind=kind, incident="test"),
        "scripted-local-review",
    )


def accept(db, item, registry):
    return db.commit(item, digest(item), registry, lambda _: True)


def test_authority(tmp_path):
    registry = Mirror()
    with closing(Authority(tmp_path)) as db:
        initial = propose(db, "1", "bootstrap")
        with pytest.raises(ValueError, match="approval"):
            db.commit(initial, "wrong", registry, lambda _: True)
        with pytest.raises(OSError):
            db.commit(
                initial, digest(initial), registry, lambda _: (_ for _ in ()).throw(OSError())
            )
        assert not db.history()
        assert accept(db, initial, registry) == accept(db, initial, registry) == 1
        with pytest.raises(ValueError, match="unconfirmed"):
            accept(db, propose(db, "2"), registry)
        db.reconcile(registry)
        with pytest.raises(ValueError, match="target"):
            accept(db, propose(db, "2", target="other"), registry)
        stale = propose(db, "4")
        contender = propose(db, "2")
        assert accept(db, contender, registry) == 2

        def lost():
            raise TimeoutError

        with pytest.raises(TimeoutError):
            db.reconcile(registry, after_write=lost)
        assert not db.history()[-1]["mirror"]
        db.reconcile(registry)
        assert registry.writes == ["1", "2"]
        assert accept(db, propose(db, "1", "recovery"), registry) == 3
        db.reconcile(registry)
        with pytest.raises(ValueError, match="stale"):
            accept(db, stale, registry)
        with pytest.raises(ValueError, match="revoked"):
            accept(db, propose(db, "2"), registry)
        late = dict(attempt="admitted-under-two", epoch=2, bundle=digest(contender["bundle"]))
        db.record([late, late])
        assert db.db.execute("select count(*) from remedy").fetchone() == (1,)
        with pytest.raises(ValueError, match="conflicting"):
            db.record([dict(late, attempt="new"), dict(late, score=0.7)])
        assert db.receipts() == [late]
        registry.aliases[ALIAS] = "foreign"
        with pytest.raises(ValueError, match="divergence"):
            db.reconcile(registry)
        assert registry.writes == ["1", "2", "1"]


@pytest.mark.parametrize("after", [False, True])
def test_process_exit(tmp_path, after):
    code = """
import os,sys
from pathlib import Path
from types import SimpleNamespace
from mle_platform.projects.edge_sign.authority import Authority
from mle_platform.loop.evidence import digest
db=Authority(Path(sys.argv[1]))
b=dict(version="1")
e=db.proposal(b,dict(decision="RECOMMEND",bundle=digest(b),kind="bootstrap"),"scripted-local-review")
m=SimpleNamespace(get_registered_model=lambda _:SimpleNamespace(aliases={}))
if sys.argv[2]=="False":
    db.db.create_function("die",0,lambda:os._exit(81))
    db.db.execute("CREATE TEMP TRIGGER halt AFTER INSERT ON release BEGIN SELECT die(); END")
db.commit(e,digest(e),m,lambda _:True)
os._exit(82)
"""
    child = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), str(after)], check=False, timeout=30
    )
    assert child.returncode == (82 if after else 81)
    with closing(Authority(tmp_path)) as db:
        assert len(db.history()) == int(after)
        reg = Mirror()
        db.reconcile(reg)
        db.reconcile(reg)
        assert reg.writes == (["1"] if after else [])


def test_receipt_failure_and_chain(tmp_path):
    reg = Mirror()
    with closing(Authority(tmp_path)) as db:
        event = propose(db, "1", "bootstrap")
        accept(db, event, reg)
        db.db.execute("PRAGMA query_only=ON")
        with pytest.raises(sqlite3.OperationalError):
            db.record([dict(attempt="a", epoch=1, bundle=digest(event["bundle"]))])
        assert db.receipts() == []
        db.db.execute("PRAGMA query_only=OFF")
        db.db.execute("UPDATE release SET approval='changed'")
        with pytest.raises(ValueError, match="chain"):
            db.history()


def test_feast_parity_including_clock():
    row = dict(case_id="a", prediction_time="2016-01-22T05:00:00Z", vector=[0.25])
    frame = pd.DataFrame([dict(case_id="a", feature_epoch=END, v=0.25)])
    assert aligned(frame, [row], ["v"]).iat[0, 0] == 0.25
    for changed in (
        dict(case_id="b"),
        dict(feature_epoch=END + 1),
        dict(v=float("nan")),
        dict(v=0.26),
    ):
        with pytest.raises(ValueError):
            aligned(frame.assign(**changed), [row], ["v"])


def test_feedback_and_trusted_state(tmp_path):
    row = dict(case_id="a", label=None, label_time=None, label_revision=0)
    event = dict(case_id="a", label=1, label_time="2016-01-24T05:00:00Z", revision=1)
    assert finish([row], [event, event])[0]["label"] == 1
    with pytest.raises(ValueError):
        finish([row], [event, dict(event, label=0)])
    (tmp_path / "state.json").write_text(json.dumps(row))
    (tmp_path / "state.sha256").write_text(digest(row))
    assert load_state(tmp_path) == row
    before = tree(tmp_path)
    (tmp_path / "state.json").write_text("{}")
    assert tree(tmp_path) != before
    with pytest.raises(ValueError, match="changed"):
        load_state(tmp_path)


def test_approval_window_is_stable_and_bounded(tmp_path):
    from datetime import UTC, datetime, timedelta

    from mle_platform.projects.edge_sign.workflow import bind_window

    path = tmp_path / "pending.json"
    start = datetime.now(UTC) - timedelta(hours=2)
    with closing(Authority(tmp_path)) as db:
        event = propose(db, "1", "bootstrap")
        event["owner"] = "operator"
        issued = bind_window(path, event, start)
        path.write_text(json.dumps(issued))
        assert bind_window(path, event, start + timedelta(minutes=59)) == issued
        assert bind_window(path, event, start + timedelta(hours=1)) != issued
        with pytest.raises(ValueError, match="expired"):
            accept(db, issued, Mirror())
        assert not db.history()
