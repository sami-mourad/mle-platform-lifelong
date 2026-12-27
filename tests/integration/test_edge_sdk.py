"""Opt in using the public checksum-verified SNAP archive and the Temporal checkout."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.integration
@pytest.mark.skipif("EDGE_SNAP_GZ" not in os.environ, reason="set EDGE_SNAP_GZ for the SDK drill")
def test_full_loop_and_cold_registry_outage(tmp_path):
    out = tmp_path / "run"
    cli = [sys.executable, "-I", str(Path(__file__).resolve().parents[2] / "run_real.py")]
    subprocess.run(
        [*cli, "demo", "--source", os.environ["EDGE_SNAP_GZ"], "--output", str(out)],
        check=True,
        timeout=300,
    )
    report = json.loads((out / "report.json").read_bytes())
    assert report["audit"]["cases"] == 24186
    brief = (out / "brief.html").read_text()
    assert "1,420" in brief and "3451/98" not in brief and str(out) not in brief
    assert [r["version"] for r in report["releases"]] == ["1", "2", "1"]
    assert report["monitor"]["current"]["pending_prediction_count"] == 3
    assert report["monitor"]["completed"]["pending"] == 0
    assert report["receipts"] == 1422 and report["remedies"] == 1420
    assert report["monitor"]["shadow"]["shared_targets"] > 0
    registry = out / "registry.db"
    registry.rename(out / "offline.db")
    subprocess.run([*cli, "verify", "--output", str(out)], check=True, timeout=120)
    assert not registry.exists()
    model = next((out / "bento/models").glob("*/*/mlflow_model/model.skops"))
    with model.open("ab") as stream:
        stream.write(b"changed")
    bad = subprocess.run(
        [*cli, "verify", "--output", str(out)], capture_output=True, timeout=120, check=False
    )
    assert bad.returncode and b"BentoML digest mismatch" in bad.stderr
