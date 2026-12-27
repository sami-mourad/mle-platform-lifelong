from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from email.message import Message
from importlib import import_module
from pathlib import Path

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.projects.edge_sign.canary_http import (
    CANARY,
    DOMAIN,
    RATE,
    TARGET,
    Rehearsal,
    assigned,
    diagnostics,
    preflight,
)
from mle_platform.projects.edge_sign.lab_handoff import TENANT
from mle_platform.projects.edge_sign.migration import freeze_legacy


def test_existing_writer_is_frozen_in_every_direction(tmp_path: Path) -> None:
    path = tmp_path / "copy.db"
    with closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE registered_model_aliases(version INTEGER)")
        old.execute("INSERT INTO registered_model_aliases VALUES (1)")
        old.commit()
        freeze_legacy(path)
        for sql in (
            "INSERT INTO registered_model_aliases VALUES (2)",
            "UPDATE registered_model_aliases SET version=2",
            "DELETE FROM registered_model_aliases",
        ):
            with pytest.raises(sqlite3.IntegrityError, match="retired alias writer"), old:
                old.execute(sql)
        assert old.execute("SELECT version FROM registered_model_aliases").fetchall() == [(1,)]


def test_assignment_and_interference_are_measured_per_unit() -> None:
    cases = [f"{i}/common" for i in range(512)]
    a = diagnostics(cases, CANARY, RATE)
    assert diagnostics([*cases[::-1], "1/other"], CANARY, RATE) == a
    assert a["shared_targets"] == 1 and a["units"] == len(cases)
    selected = [r for r in cases if assigned(CANARY, r.split("/")[0], RATE)]
    assert diagnostics(selected, CANARY, RATE)["ratio_alarm"]


def test_preflight_binds_observation_and_late_outcomes() -> None:
    at = "2015-04-01T10:00:00Z"
    row = dict(case_id="abc/xyz", vector=[1.0], feature_time=at)
    late = dict(case_id=row["case_id"], label=1, label_time="2016-01-23T00:00:00Z", revision=1)
    state = dict(
        evaluation=[dict(**row, prediction_time=at, label=None, label_time=None, label_revision=0)],
        outcomes=[late],
    )
    assert preflight(state, [row], "model")["pending_at_horizon"] == 1
    with pytest.raises(ValueError, match="changed case"):
        preflight(state, [dict(row, vector=[0.0])], "model")
    with pytest.raises(ValueError, match="late feedback"):
        preflight(dict(state, outcomes=[]), [row], "model")
    with pytest.raises(ValueError, match="conflicting feedback"):
        preflight(dict(state, outcomes=[late, dict(late, label=0)]), [row], "model")


def test_ambiguous_identity_and_paused_retries_fail_closed(tmp_path: Path) -> None:
    endpoint = Rehearsal(tmp_path, [{}], [])
    headers = Message()
    headers["Authorization"] = "Bearer " + endpoint.secret
    headers["X-Domain"] = DOMAIN
    headers["X-Tenant"] = TENANT
    headers["X-Target"] = TARGET
    assert endpoint.route(headers, "/score/-1") == (404, {})
    endpoint.responses[0] = {"cached": True}
    assert endpoint.route(headers, "/score/0") == (200, {"cached": True})
    endpoint.stop = {"reason": "test"}
    assert endpoint.route(headers, "/score/0") == (409, {})
    headers["X-Tenant"] = "other"
    assert endpoint.route(headers, "/score/0") == (403, {})
    assert not list(tmp_path.iterdir())


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("EDGE_CUTOVER_SOURCE"), reason="requires lab and trusted SDK replay"
)
def test_real_cutover(tmp_path: Path) -> None:
    out = tmp_path / "rehearsal"
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "mle_platform.projects.edge_sign.cutover",
            os.environ["EDGE_CUTOVER_SOURCE"],
            str(out),
        ],
        timeout=180,
        check=True,
    )
    report = json.loads((out / "report.json").read_bytes())
    assert report["status"] == "verified" and report["source_unchanged"]
    phases = report["phases"]
    assert phases["migrate"]["process_exits"] == [71, 72]
    assert phases["shadow"]["pairs"] == report["checks"]["known_at_followup"]
    assert phases["canary"]["exposures"] == phases["recover"]["remedies"] == 8
    assert phases["recover"]["stop"] == digest(phases["canary"])
    assert phases["recover"]["verified_artifact"] == phases["canary"]["control"]
    assert phases["recover"]["switch"]["mode"] == "blue-green"
    assert report["checks"]["randomized_exposures"] == 0
    assert all("case_id" not in p.read_text() for p in out.rglob("*.json"))
    path = out / "runs" / report["run_id"] / "receipts/004-canary.json"
    record = json.loads(path.read_text())
    record["record"]["output"]["exposures"] = 100
    path.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match="Invalid record"):
        import_module("amls_lab.runner").inspect_run(out, report["run_id"])
