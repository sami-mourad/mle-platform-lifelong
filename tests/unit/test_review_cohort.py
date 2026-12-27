"""Only synthetic submissions. The participant kit remains unchanged."""

from __future__ import annotations

import json
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import Record

MACHINE = dict(
    study="machine-only/v1",
    probe=dict(verified=True, stage="complete", kit="a" * 64, trace="b" * 64),
)
PROPOSALS = {"a": "would-delegate", "b": "manual", "c": "manual"}
BOUND = dict(proposals=PROPOSALS)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("review_cohort")


def put(path: Path, data: object) -> None:
    path.write_text(json.dumps(data))


def release() -> list[Record]:
    return [dict(id=k, choice=v, seconds=10) for k, v in PROPOSALS.items()]


def first() -> Record:
    return dict(
        study="first-use/v1",
        prior_use="no",
        help="no",
        adapted="yes",
        elapsed_seconds=19,
        probe=dict(
            **MACHINE["probe"],
            python=[3, 12, 3],
            attempts=5,
            child_max_rss_kib=99,
            child_cpu_seconds=0.8,
            files_bytes=277,
            probe_seconds=1,
            to_first_hold_seconds=0.6,
        ),
        answers=["HOLD", "REJECT", "Generation 3"],
    )


def test_full_denominator_and_attestation(tmp_path: Path, api: ModuleType) -> None:
    root = tmp_path / "private"
    pin = api.prepare(root, BOUND, [5, 2, 0], "field")
    out = root / "outcomes.json"
    assert len(api.read(out)) == 7
    rows = api.read(out)
    rows.update(
        {
            "first-001": "first-112233445566.json",
            "first-002": "withdrawn",
            "first-003": "pre-launch",
            "first-004": "no-return",
            "first-005": "excluded",
            "release-001": "release-112233445566.json",
        }
    )
    put(out, rows)
    put(root / "returns" / rows["first-001"], first())
    put(root / "returns" / rows["release-001"], release())
    with pytest.raises(ValueError, match="consent"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path)
    result = api.evaluate(root, pin, BOUND, MACHINE, tmp_path, attest=True)
    assert result["coordinator_attested_returns"] == 2
    assert result["outcomes"]["first"] == {
        k: 1 for k in ("withdrawn", "returned", "pre-launch", "excluded", "no-return")
    }
    assert result["outcomes"]["release"]["planned"] == 1
    assert result["first"]["reported_unaided_first_completions"] == 1
    assert result["first"]["all_three_correct_unaided"] == 1
    assert result["first"]["reported_external_adaptations"] == 1
    assert result["first"]["median_unaided"]["files_bytes"] == 277
    assert result["release"]["all_views_agree_with_draft"] == 1
    assert result["release"]["median_total_seconds"] == 30
    assert result["release"]["active"] == "manual"
    assert result["papers"]["awaiting_first_review"]
    assert "112233445566" not in json.dumps(result)


def test_exercises_cannot_become_observed_by_option(tmp_path: Path, api: ModuleType) -> None:
    root = tmp_path / "private"
    pin = api.prepare(root, BOUND, [1, 0, 0], "exercise")
    name = "first-000000000000.json"
    put(root / "outcomes.json", {"first-001": name})
    put(root / "returns" / name, first())
    result = api.evaluate(root, pin, BOUND, MACHINE, tmp_path, attest=True)
    assert result["origin"] == "exercise" and result["coordinator_attested_returns"] == 0
    with pytest.raises(ValueError, match="changed plan"):
        api.evaluate(root, pin, dict(BOUND, policy="changed"), MACHINE, tmp_path)
    changed = api.read(root / "plan.json")
    changed["origin"] = "field"
    put(root / "plan.json", changed)
    with pytest.raises(ValueError, match="changed plan"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path, attest=True)


def test_exclusion_requires_explicit_row(tmp_path: Path, api: ModuleType) -> None:
    root = tmp_path / "trial"
    pin = api.prepare(root, BOUND, [2, 0, 0], "exercise")
    path = root / "outcomes.json"
    put(path, {"first-001": "withdrawn"})
    with pytest.raises(ValueError, match="changed cohort"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path)
    path.write_text('{"first-001":"excluded","first-001":"withdrawn","first-002":"planned"}')
    with pytest.raises(ValueError, match="duplicate JSON"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path)
    with pytest.raises(FileExistsError):
        api.prepare(root, BOUND, [1, 0, 0], "exercise")


def test_duplicate_after_reordering_and_renaming(tmp_path: Path, api: ModuleType) -> None:
    root = tmp_path / "cohort"
    pin = api.prepare(root, BOUND, [0, 2, 0], "exercise")
    a, b = "release-000000000001.json", "release-000000000002.json"
    put(root / "outcomes.json", {"release-001": a, "release-002": b})
    put(root / "returns" / a, release())
    put(root / "returns" / b, [dict(answer, seconds=10.0) for answer in reversed(release())])
    with pytest.raises(ValueError, match="duplicate return"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path)


@pytest.mark.parametrize(
    "name", ["../release-000000000001.json", "first-000000000001.json", "receipt.json"]
)
def test_no_cross_task_or_traversal(tmp_path: Path, api: ModuleType, name: str) -> None:
    root = tmp_path / "cohort"
    pin = api.prepare(root, BOUND, [0, 1, 0], "exercise")
    put(root / "outcomes.json", {"release-001": name})
    with pytest.raises(ValueError, match="filename"):
        api.evaluate(root, pin, BOUND, MACHINE, tmp_path)


def test_no_symlinks_or_large_files(tmp_path: Path, api: ModuleType) -> None:
    case = tmp_path / "case.json"
    case.write_bytes(b" " * 65536 + b"0")
    link = tmp_path / "link.json"
    link.symlink_to(case)
    with pytest.raises(ValueError, match="regular file"):
        api.read(link)
    with pytest.raises(ValueError, match="large"):
        api.read(case)


def test_failed_probe_and_invalid_resources(api: ModuleType) -> None:
    row = first()
    row.pop("answers")
    row["probe"] = dict(
        stage="integrity",
        verified=False,
        python=[3, 13, 1],
        probe_seconds=0.15,
        error_class="ValueError",
    )
    report = api.first_use(MACHINE, [row])
    assert report["failures"] == {"integrity": 1}
    assert report["median_unaided"]["to_first_hold_seconds"] is None
    for key, value in [
        ("attempts", True),
        ("child_cpu_seconds", -1),
        ("child_max_rss_kib", False),
        ("files_bytes", 0),
    ]:
        row = first()
        row["probe"][key] = value
        with pytest.raises(ValueError, match="resources"):
            api.first_use(MACHINE, [row])
    with pytest.raises(ValueError):
        api.first_use(MACHINE, [MACHINE])


def test_stale_or_missing_views(api: ModuleType) -> None:
    for edit in ({"id": "stale"}, {"choice": "approve"}, {"seconds": True}, {"user": "extra"}):
        answers = release()
        answers[0].update(edit)
        with pytest.raises(ValueError, match="release response"):
            api.release_reviews(PROPOSALS, [answers])


def test_uncertain_and_same_text_at_different_positions(api: ModuleType) -> None:
    common = dict(
        id="q1", field="reported_lift", status="same_text", choice="span", start=4, stop=7
    )
    missing = dict(
        id="q2", field="model", status="same_absence", choice="absent", start=None, stop=None
    )
    rows = [
        dict(review=[common, missing]),
        dict(review=[dict(common, start=14, stop=17, status="disagreement"), missing]),
        dict(
            review=[
                dict(common, choice="unsure", start=None, stop=None, status="uncertain"),
                missing,
            ]
        ),
    ]
    data = api.passage_reviews(rows)
    assert data["needs_discussion"] == ["q1"]
    assert data["questions"]["q1"]["uncertain"] == 1
    assert data["questions"]["q1"]["decisive_pairs"] == 1
    assert data["questions"]["q1"]["exact_position_pairs"] == 0
    assert data["questions"]["q2"]["exact_position_pairs"] == 3
    assert data["benchmark_changed"] is False
    assert "start" not in json.dumps(data)
