"""Kill a disposable CPU checkpoint worker at three real process boundaries."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from functools import partial as bind
from multiprocessing import get_context
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from mle_platform.loop.evidence import Record, digest, instant, require
from mle_platform.loop.rating_recovery import CUTOFF, Day, days, predict, restore, save

EXIT = {"staging": 91, "committed": 92, "restoring": 93}


def fault(path: Path, history: list[Day], stop: int, phase: str) -> None:
    def terminate(current: str) -> None:
        if phase == current:
            os._exit(EXIT[current])

    if phase == "restoring":
        restore(path, history, floor=2, hook=terminate)
    else:
        save(path, history, stop, parent=1, hook=terminate)


def backup(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def timed(fn: Callable[[], Record]) -> Record:
    start = perf_counter()
    value = fn()
    return {**value, "elapsed_ms": round((perf_counter() - start) * 1000, 4)}


def cold(rows: list[Record]) -> Record:
    """Independent case-level oracle, bypassing daily aggregation and checkpoint code."""
    state = [[0, 0, 0], [0, 0, 0]]
    for row in rows:
        if instant(row["prediction_time"]).timestamp() > CUTOFF:
            continue
        counts = state[int(row["case_id"].split("/")[0]) % 2]
        counts[0] += 1
        if row["label_time"] and instant(row["label_time"]).timestamp() <= CUTOFF:
            counts[1] += 1
            counts[2] += row["label"]
    return {"state": state, **predict(state)}


def run(root: Path, rows: list[Record]) -> Record:
    path = root / "cuts.db"
    stale = root / "older.db"
    start = perf_counter()
    history = days(rows)
    aggregation_ms = round((perf_counter() - start) * 1000, 4)
    first = len(history) // 2
    stop = 3 * len(history) // 4
    require(0 < first < stop < len(history), "insufficient days")
    oracle = timed(lambda: cold(rows))
    save(path, history, first, parent=0)
    backup(path, stale)
    faults = {}
    for phase, code in EXIT.items():
        child = get_context("spawn").Process(target=fault, args=(path, history, stop, phase))
        start = perf_counter()
        child.start()
        child.join(30)
        if child.is_alive():
            child.kill()
            child.join()
        require(child.exitcode == code, "fault point not reached")
        elapsed = (perf_counter() - start) * 1000
        floor = 1 if phase == "staging" else 2
        restored = timed(bind(restore, path, history, floor=floor))
        require(
            restored["epoch"] == floor and restored["state"] == oracle["state"], "mixed recovery"
        )
        with closing(sqlite3.connect(path)) as db:
            require(
                db.execute("SELECT count(*) FROM parts").fetchone()[0] == floor * 2, "partial rank"
            )
        faults[phase] = {"worker_exit": code, "spawn_to_exit_ms": round(elapsed, 3), **restored}
    try:
        restore(stale, history, floor=2)
    except ValueError as exc:
        require(str(exc) == "stale backup", "unexpected backup rejection")
    else:
        raise RuntimeError("stale backup accepted")
    # Simulate one corrected feedback event between the two saved prefixes.
    lower, upper = history[first][0], history[stop - 1][0]
    row = next(
        r
        for r in rows
        if r["label_time"] and lower <= instant(r["label_time"]).timestamp() // 86400 <= upper
    )
    revised = [{**r, "label": 1 - r["label"]} if r is row else r for r in rows]
    corrected = days(revised)
    retained = timed(lambda: cold(revised))
    rebuilt = timed(lambda: restore(path, corrected, floor=2))
    require(rebuilt["epoch"] == 1 and rebuilt["state"] == retained["state"], "incorrect replay")
    # Compare the cheap original handle against an independently rebuilt state.
    pinned = timed(lambda: predict(oracle["state"]))
    outcome = predict(rebuilt["state"])
    require(outcome["probabilities"] != pinned["probabilities"], "correction invisible")
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM parts WHERE epoch=2 AND rank=1")
    partial = timed(lambda: restore(path, history, floor=2))
    require(
        partial["epoch"] == 1 and partial["state"] == oracle["state"], "incomplete rank was used"
    )
    return {
        "scope": "WSL CPU process failures, one SQLite host, simulated feedback and correction",
        "cutoff": CUTOFF,
        "history_digest": digest(history),
        "days": len(history),
        "aggregation_ms": aggregation_ms,
        "pending": sum(r[0] - r[1] for r in oracle["state"]),
        "disclosures": sum(r[0] for r in oracle["state"]),
        "feedback": sum(r[1] for r in oracle["state"]),
        "cold": oracle,
        "faults": faults,
        "stale_backup_refused": True,
        "missing_rank": partial,
        "pinned": pinned,
        "corrected_cold": retained,
        "corrected_recovery": {**rebuilt, **outcome},
    }


def main() -> None:
    from temporal_reference.edges import load_edges

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    # The default train cut is later than CUTOFF, so it includes every pair
    # pending at our earlier boundary. Both readers omit later feedback.
    rows = load_edges(args.path)["train"]
    with TemporaryDirectory() as tmp:
        report = run(Path(tmp), rows)
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
