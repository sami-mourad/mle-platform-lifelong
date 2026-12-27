"""Compare interrupted and corrected recovery to the existing row-wise cold fit."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from mle_platform.loop.checkpoints import recover, save_cut
from mle_platform.loop.evidence import digest, encode, fit, scores
from mle_platform.loop.journal import Journal


def history():
    start = datetime(2025, 1, 1, tzinfo=UTC)
    rows = []
    for i in range(20):
        when = start + timedelta(hours=i)
        rows.append(
            dict(
                case_id=str(i),
                prediction_time=when.isoformat(),
                vector=[float(i // 2), float(20 - i)],
                label=int(i >= 9),
                label_revision=1,
                label_time=(when + timedelta(minutes=1)).isoformat(),
            )
        )
    return dict(
        train=rows[:16],
        evaluation=rows[16:],
        feature_names=["signal_rate", "count"],
        train_cutoff="2025-01-01T15:30:00Z",
        evaluation_cutoff="2025-01-01T19:30:00Z",
    )


def snapshot(data):
    return {**data, "input_digest": digest(data)}


def cold(data):
    return fit(data["train"], data["feature_names"], split_feature="signal_rate")


def assert_cold(data, result):
    expected = cold(data)
    assert encode(expected) == encode(result.model)
    actual, reference = [scores(m, data["evaluation"]) for m in (result.model, expected)]
    assert actual == reference
    assert [value >= 0.6 for value in actual.values()] == [
        value >= 0.6 for value in reference.values()
    ]


def test_last_eligible_prefix_under_corrections_and_withdrawal(tmp_path):
    path = tmp_path / "cuts"
    data = history()
    for i, stop in enumerate([4, 10, 16]):
        save_cut(path, snapshot(data), stop=stop, ranks=3, expected_generation=i)
    original = recover(path, snapshot(data))
    assert original.replayed == 0
    assert_cold(data, original)
    corrected = deepcopy(data)
    for row in corrected["train"][10:]:
        row.update(label=0, label_revision=2)
    result = recover(path, snapshot(corrected))
    assert result.rejected == ((3, "prefix changed"),)
    assert (result.generation, result.offset, result.replayed) == (2, 10, 6)
    assert_cold(corrected, result)
    assert result.head_generation == 3
    with closing(Journal(tmp_path / "new-journal", snapshot(corrected))) as journal:
        assert journal.stage(result.model) == digest(result.model)
        assert journal.epoch == 0
    # Reusing only the pinned original rates would change a review decision.
    assert original.model["rates"][1] >= 0.6 > result.model["rates"][1]
    del corrected["train"][0]
    rebuilt = recover(path, snapshot(corrected))
    assert (rebuilt.generation, rebuilt.offset, rebuilt.replayed) == (0, 0, 15)
    assert_cold(corrected, rebuilt)


@pytest.mark.parametrize("failure", ["missing", "mixed", "corrupt"])
def test_damaged_rank_never_combines_cuts(tmp_path, failure):
    path = tmp_path / "cuts"
    data = snapshot(history())
    save_cut(path, data, stop=6, ranks=2, expected_generation=0)
    save_cut(path, data, stop=14, ranks=2, expected_generation=1)
    with closing(sqlite3.connect(path)) as db, db:
        if failure == "missing":
            db.execute("DELETE FROM shards WHERE generation=2 AND rank=1")
        elif failure == "mixed":
            db.execute(
                "UPDATE shards SET payload=(SELECT payload FROM shards WHERE generation=1 AND rank=1) WHERE generation=2 AND rank=1"
            )
        else:
            db.execute("UPDATE shards SET payload=x'ff' WHERE generation=2 AND rank=1")
    recovered = recover(path, data)
    assert (recovered.generation, recovered.offset, recovered.replayed) == (1, 6, 10)
    assert_cold(data, recovered)


def test_failed_stage_and_lost_acknowledgement(tmp_path):
    path = tmp_path / "cuts"
    data = snapshot(history())
    save_cut(path, data, stop=4, ranks=2, expected_generation=0)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TRIGGER fail_stage BEFORE INSERT ON shards WHEN NEW.rank=1 BEGIN SELECT RAISE(ABORT,'worker lost'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="worker lost"):
        save_cut(path, data, stop=12, ranks=2, expected_generation=1)
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM shards WHERE generation=2").fetchone() == (0,)
        db.execute("DROP TRIGGER fail_stage")
    assert recover(path, data).generation == 1
    save_cut(path, data, stop=12, ranks=2, expected_generation=1)
    with pytest.raises(ValueError, match="stale"):
        save_cut(path, data, stop=12, ranks=2, expected_generation=1)
    assert recover(path, data).generation == 2


def test_single_fence_winner_and_stale_backup(tmp_path):
    path, backup = tmp_path / "cuts", tmp_path / "backup"
    data = snapshot(history())
    save_cut(path, data, stop=4, ranks=2, expected_generation=0)
    with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(backup)) as clone:
        db.backup(clone)

    def attempt(stop):
        try:
            return save_cut(path, data, stop=stop, ranks=2, expected_generation=1)
        except ValueError as error:
            assert "stale" in str(error)
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(attempt, [10, 12])) == [0, 2]
    newest, older = recover(path, data), recover(backup, data)
    assert newest.replayed < older.replayed
    assert_cold(data, newest)
    assert_cold(data, older)


def test_untrusted_history_refused_before_restore(tmp_path):
    data = snapshot(history())
    save_cut(tmp_path / "cuts", data, stop=16, ranks=3, expected_generation=0)
    data["train"][1]["vector"][0] = 99
    with pytest.raises(ValueError, match="digest"):
        recover(tmp_path / "cuts", data)
