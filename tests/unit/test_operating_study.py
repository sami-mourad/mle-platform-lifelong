"""Fixtures exercise counterfactual comparisons. No supplied reviewer observations."""

import json
import os
from itertools import combinations
from pathlib import Path

import numpy as np
import pytest

import mle_platform.projects.operating_study.advice as advice
import mle_platform.projects.operating_study.groups as groups
import mle_platform.projects.operating_study.retention as retention
import mle_platform.projects.operating_study.service as service
from mle_platform.loop.evidence import Record
from mle_platform.projects.gas_drift.replay import Batch


def test_budget_and_withdrawal() -> None:
    with pytest.raises(ValueError):
        service.Budget(warm_p95_ms=float("nan"))
    budget = service.Budget()
    stats = {
        k: dict(compute_ms=1, n=100, fn=int(k != "refit"), fp=0)
        for k in ("wait", "recalibrate", "refit", "review", "rollback")
    }
    ranking = service.rank(stats, budget, back_off=False, incident=False)
    assert ranking[0]["action"] == "refit"
    assert ranking[0]["assumed_human_seconds"] == 300
    assert service.rank(stats, budget, back_off=True, incident=False)[0]["action"] == "wait"
    assert [
        x["action"]
        for x in service.rank(stats, budget, back_off=True, incident=True)
        if not x["blocked"]
    ] == ["rollback"]


def test_backoff() -> None:
    trial: Record = dict(
        mode="combined",
        cold_overlap=1,
        warm_n=64,
        warm_overlap=32,
        fits_ms=[500],
        cold_to_first_ms=100,
        end_to_end={"p95_ms": 100},
    )
    assert not service.veto(trial, service.Budget())
    trial.update(warm_overlap=31, fits_ms=[], cold_to_first_ms=4000)
    assert service.veto(trial, service.Budget()) == [
        "foreground limit",
        "insufficient overlap",
        "learner limit",
    ]


def test_sdk_store_cleanup(tmp_path: Path) -> None:
    previous = dict(os.environ)
    with pytest.raises(RuntimeError), service.private_stores(str(tmp_path)):
        assert os.environ["BENTOML_HOME"] == str(tmp_path / "bento")
        raise RuntimeError
    assert dict(os.environ) == previous


@pytest.mark.parametrize("budget", [0, 1, 2, 3, 4, 5, 10])
def test_exact_matches_exhaustive(budget: int) -> None:
    widths = {"a": 0.4, "b": 0.3, "c": 0.3, "d": 0.0}
    costs = {"a": 3, "b": 2, "c": 2, "d": 1}
    expected = max(
        sum(widths[k] for k in subset)
        for size in range(5)
        for subset in combinations(widths, size)
        if sum(costs[k] for k in subset) <= budget
    )
    for method in ["exact", "oldest", "ratio", "uniform"]:
        selected = groups.choose(method, widths, costs, budget, dict.fromkeys(widths, "2020"), 7)
        assert len(set(selected)) == len(selected)
        assert sum(costs[k] for k in selected) <= budget
        if method == "exact":
            assert sum(widths[k] for k in selected) == pytest.approx(expected)


def test_one_reveal_per_label() -> None:
    early = "1970-01-01T00:00:00Z"
    late = "1970-01-02T00:00:00Z"
    rows: list[Record] = [
        dict(
            case_id=str(i), prediction_time=early, label=i % 2, label_time=early if i < 2 else late
        )
        for i in range(6)
    ]
    shared = {f"{seed}:{i}": str(i) for seed in groups.SEEDS for i in range(6)}
    scores = (dict.fromkeys(shared, 0.3), dict.fromkeys(shared, 0.4), shared)
    result = groups.episode(rows, 100, scores)
    assert result["groups"] == 6 and result["forecasts"] == 18 and result["pending"] == 4
    rows[5]["label"] = 0
    changed = groups.episode(rows, 100, scores)
    for key, old in result["policies"].items():
        assert old["remaining_width"] == pytest.approx(changed["policies"][key]["remaining_width"])
    shared.popitem()
    with pytest.raises(ValueError, match="missing seed"):
        groups.episode(rows, 100, scores)


def test_reservation_and_sampling_are_stable() -> None:
    batch = Batch(np.arange(3600, dtype=float).reshape(600, 6), np.tile(np.arange(1, 7), 100))
    a, b = retention.reserved(batch)
    _, held = retention.reserved(Batch(batch.x[::-1], batch.y))
    assert set(b.x[:, 0]) == set(held.x[:, 0])
    assert set(a.x[:, 0]).isdisjoint(b.x[:, 0])
    first, key = retention.sample(a, 17)
    assert (
        len(first.y) == 256
        and key == retention.sample(a, 17)[1]
        and key != retention.sample(a, 79)[1]
    )


def test_pair_before_resampling() -> None:
    stages: list[Record] = [
        dict(trials=[dict(a=dict(next=5), b=dict(next=2)), dict(a=dict(next=0), b=dict(next=1))])
        for _ in range(4)
    ]
    contrast = retention.contrast(stages, "a", "b", "next")
    assert contrast["block_interval_95"] == [1, 1]
    assert contrast["worse"] == 4


def test_advisory_defaults_and_optional_fixture_comparison(tmp_path: Path) -> None:
    cases: list[Record] = [
        dict(
            upper=-0.1,
            lower=-0.1,
            as_of=1,
            decision="RECOMMEND",
            pending=i,
            n=10,
            policy=dict(capacity=4, margin=0, minimum_per_class=1),
            referrals=2,
            support=[5, 5 - i],
            score_digest="a",
            outcome_digest="b",
            parent=1,
            release="c",
        )
        for i in range(3)
    ]
    questions = advice.packet(cases)["questions"]
    assert all("decision" not in q and "proposal" not in q for q in questions)
    dry = advice.compare(cases, None)
    assert dry["active"] == "manual" and dry["comparison"] is None
    assert all(set(r["guards"].values()) == {"manual"} for r in dry["results"])
    path = tmp_path / "fixture.json"
    fixture = [dict(id=q["id"], choice="manual", seconds=3) for q in questions]
    path.write_text(json.dumps(fixture))
    assert advice.compare(cases, path)["comparison"]["agreement"] == 2
    fixture[1] = fixture[0]
    path.write_text(json.dumps(fixture))
    with pytest.raises(ValueError, match="stale"):
        advice.compare(cases, path)
