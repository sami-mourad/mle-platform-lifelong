"""Synthetic checks of the same two-rank protocol as the offline rating drill."""

import json
from datetime import UTC, datetime
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import Record, digest


@pytest.fixture
def learning(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    return import_module("live_learning_recovery")


def stream() -> list[Record]:
    return [
        dict(
            case_id=f"{1 + i % 2}/{i}",
            prediction_time="1970-01-01T00:00:00Z",
            label_time=datetime.fromtimestamp(i // 2 + 1, UTC).isoformat(),
            vector=[0.1, 0.2, i % 2, 0.4, 0.5, 0.6, 0.7],
            label=i % 2,
        )
        for i in range(400)
    ]


def test_arrival_ties_and_duplicate_denial(learning: ModuleType) -> None:
    rows = stream()
    a, b = learning.prepare(rows)
    assert [r[0] for r in a] == [r[0] for r in b]
    with pytest.raises(ValueError, match="invalid training history"):
        learning.prepare([*rows, rows[0]])


def test_json_restores_rng_sampler_and_expiry(learning: ModuleType) -> None:
    rows = learning.prepare(stream())[0]
    state = learning.initial(0)
    weights = [0.0] * 8
    for step in range(8):
        learning.gradient(state, rows, step, weights)
    clone = json.loads(json.dumps(state))
    for step in range(8, 15):
        assert learning.gradient(state, rows, step, weights) == learning.gradient(
            clone, rows, step, weights
        )
    assert digest(state) == digest(clone) and state["expired"] > 0
    assert state["max_age"] <= 8
    with pytest.raises(ValueError, match="wrong sampler step"):
        learning.gradient(state, rows, 14, weights)


@pytest.mark.parametrize("wrong", ["step", "offset"])
def test_individually_hashed_but_inconsistent_parts(
    learning: ModuleType, tmp_path: Path, wrong: str
) -> None:
    token = learning.lease(tmp_path)
    model = dict(source="source", step=0, offsets=[0, 0])
    a, b = learning.initial(0), learning.initial(1)
    b[wrong] = 1
    receipts = [learning.stage(tmp_path, token, 1, model, state, "") for state in [a, b]]
    with pytest.raises(ValueError, match="mixed cut"):
        learning.publish(tmp_path, token, 1, receipts, "source")
    with pytest.raises(ValueError, match="stale ledger"):
        learning.restore(tmp_path, "source", 1)


def test_rank_death_rejoins_and_declines_cross_copy_mix(
    learning: ModuleType, tmp_path: Path
) -> None:
    report = learning.run(tmp_path, stream(), [{"vector": [0.1] * 7}])
    trials = report["trials"]
    assert trials["staging"]["reprocessed_arrivals"] > 0
    assert trials["durable"]["reprocessed_arrivals"] == 0
    assert [trials[name]["exit_code"] for name in learning.FAULTS] == [91, 92, 93]
    assert all(t["exact_final_state"] and t["exact_predictions"] for t in trials.values())
    assert report["controls"]["complementary_damage"] == "denied"
    with pytest.raises(ValueError, match="no complete copy"):
        learning.restore(tmp_path / "durable", "other-history", 2)
