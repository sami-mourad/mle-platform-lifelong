"""Fixture responses below exercise import paths only. They are not reviewer observations."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import pytest

from mle_platform.loop.evidence import Record
from mle_platform.projects.operating_study.advice import compare, packet


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    module = import_module("field_trial")
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def test_compatible_blind_packet(client: ModuleType, tmp_path: Path) -> None:
    cases: list[Record] = [
        dict(
            upper=-0.1,
            lower=-0.1,
            as_of=1,
            decision="RECOMMEND",
            pending=i,
            n=10,
            policy=dict(capacity=4, margin=0, minimum_per_class=1, threshold=0.5),
            referrals=2,
            support=[5, 5 - i],
            score_digest="a",
            outcome_digest="b",
            parent=1,
            release="c",
        )
        for i in range(3)
    ]
    data = packet(cases)
    assert all("decision" not in q and "proposal" not in q for q in data["questions"])
    (tmp_path / "review-packet.json").write_text(json.dumps(data))
    with (
        patch.object(client, "check_files"),
        patch("builtins.input", side_effect=["wrong", "1", "1", "1"]),
    ):
        result = client.delegation()
    path = tmp_path / "fixture.json"
    path.write_text(json.dumps(result))
    summary = compare(cases, path)
    assert summary["active"] == "manual" and summary["comparison"]["n"] == 3
    result[0]["id"] = "foreign"
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="stale"):
        compare(cases, path)


def test_span_client_handles_repeated_unicode_and_absence(client: ModuleType) -> None:
    with patch("builtins.input", side_effect=["bad", "π", "2", "-", "?"]):
        assert client.select_span("🌧π, π") == ("span", 4, 5)
        assert client.select_span("text") == ("absent", None, None)
        assert client.select_span("text") == ("unsure", None, None)


def test_corruption_refused_before_demo(client: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "kit.json").write_text(
        json.dumps(dict(format="field-kit/v1", files={"x": "0" * 64}))
    )
    (tmp_path / "x").write_bytes(b"not the pinned content")
    with patch.object(subprocess, "Popen") as run:
        result = client.probe(show=False)
        assert result["stage"] == "integrity" and result["verified"] is False
        run.assert_not_called()


def test_first_time_counts_separate_failures_and_repeats(client: ModuleType) -> None:
    summary = import_module("field_trial_summary")
    probe = dict(
        verified=True,
        stage="complete",
        kit="a" * 64,
        trace="b" * 64,
        probe_seconds=2,
        to_first_hold_seconds=1,
    )
    machine = dict(study="machine-only/v1", probe=probe)
    record = dict(
        study="first-use/v1",
        prior_use="no",
        help="no",
        adapted="no",
        probe=probe,
        answers=["HOLD", "REJECT", "Generation 3"],
        elapsed_seconds=22,
    )
    error = dict(record, probe=dict(verified=False, stage="integrity"))
    del error["answers"]
    count = summary.summarize(
        machine, [record, error, dict(record, prior_use="yes"), dict(record, help="yes")]
    )
    assert count["failures"] == {"integrity": 1}
    assert count["reported_unaided_first_completions"] == count["all_three_correct_unaided"] == 1
    with pytest.raises(ValueError, match="duplicate"):
        summary.summarize(machine, [record, record])
    with pytest.raises(ValueError, match="invalid"):
        summary.summarize(machine, [machine])
    with pytest.raises(ValueError, match="wrong trace"):
        summary.summarize(machine, [dict(record, probe=dict(probe, trace="wrong"))])


@pytest.mark.skipif(not os.getenv("FIELD_REVIEW_KIT"), reason="requires built offline subset")
def test_real_kit_machine_probe(tmp_path: Path) -> None:
    root = Path(os.environ["FIELD_REVIEW_KIT"])
    result = subprocess.run(
        [sys.executable, "-IS", str(root / "field_trial.py"), "check"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=40,
    )
    report = json.loads(result.stdout)
    assert report["study"] == "machine-only/v1" and report["probe"]["verified"]
    assert report["probe"]["attempts"] == 5
    assert not list(tmp_path.iterdir())
    assert b"case_id" not in result.stdout and b"/home/" not in result.stdout
