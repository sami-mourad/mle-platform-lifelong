"""Controls for day-level signed-edge recovery and real process exit handling."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from mle_platform.loop.rating_recovery import days, restore, save
from tools.live_rating_recovery import run


def records():
    start = datetime(2012, 1, 1, tzinfo=UTC)
    return [
        {
            "case_id": f"{index + 1}/1",
            "prediction_time": (start + timedelta(days=index)).isoformat(),
            "label_time": (start + timedelta(days=index + 1)).isoformat(),
            "label": int(index % 3 == 0),
        }
        for index in range(10)
    ]


def test_clock_and_pair_boundaries():
    rows = records()[:2]
    boundary = int(datetime.fromisoformat(rows[1]["prediction_time"]).timestamp())
    grouped = days(rows, boundary)
    assert [counts for _, counts in grouped] == [[[0, 0, 0], [1, 0, 0]], [[1, 0, 0], [0, 1, 1]]]
    with pytest.raises(ValueError, match="duplicate"):
        days(rows + rows)
    with pytest.raises(ValueError, match="before disclosure"):
        days([{**rows[1], "label_time": rows[0]["prediction_time"]}])


def test_mixed_or_stale_writer_rejected(tmp_path):
    path = tmp_path / "cuts"
    history = days(records())
    save(path, history, 4, parent=0)
    save(path, history, 7, parent=1)
    with pytest.raises(ValueError, match="stale writer"):
        save(path, history, 8, parent=1)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE parts SET payload=(SELECT payload FROM parts WHERE rank=1 AND epoch=1) WHERE epoch=2 AND rank=1"
        )
    assert restore(path, history, floor=2)["rejected"] == [[2, "mixed cut"]]
    with pytest.raises(ValueError, match="invalid day order"):
        restore(path, history[::-1], floor=2)


def test_worker_exits_and_corrected_replay(tmp_path):
    report = run(tmp_path, records())
    assert [r["worker_exit"] for r in report["faults"].values()] == [91, 92, 93]
    assert report["stale_backup_refused"]
    assert report["corrected_recovery"]["rejected"] == [[2, "changed prefix"]]
    assert report["corrected_recovery"]["state"] == report["corrected_cold"]["state"]
    assert report["missing_rank"]["rejected"] == [[2, "incomplete inventory"]]
