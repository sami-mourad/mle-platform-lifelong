"""Single-host day-level recovery of two independent signed-edge count models."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from contextlib import closing
from itertools import pairwise
from pathlib import Path

from .evidence import Record, binary, digest, encode, instant, require

CUTOFF = 1376971200
Day = tuple[int, list[list[int]]]
Hook = Callable[[str], None]
SCHEMA = """
CREATE TABLE IF NOT EXISTS cuts(epoch INTEGER PRIMARY KEY, stop INTEGER, prefix TEXT, inventory TEXT);
CREATE TABLE IF NOT EXISTS parts(epoch INTEGER, rank INTEGER, payload BLOB, PRIMARY KEY(epoch,rank));
"""


def days(rows: list[Record], cutoff: int = CUTOFF) -> list[Day]:
    """Two streams. Count pair disclosures and label arrivals on their own UTC days."""
    grouped: dict[int, list[list[int]]] = defaultdict(lambda: [[0, 0, 0], [0, 0, 0]])
    seen = set()
    for row in rows:
        event = instant(row["prediction_time"]).timestamp()
        if event > cutoff:
            continue
        key = row["case_id"]
        require(key not in seen, "duplicate pair")
        seen.add(key)
        rank = int(key.split("/")[0]) % 2
        grouped[int(event // 86400)][rank][0] += 1
        if row["label_time"] is None:
            continue
        observed = instant(row["label_time"]).timestamp()
        require(observed >= event, "feedback before disclosure")
        if observed <= cutoff:
            binary(row["label"])
            state = grouped[int(observed // 86400)][rank]
            state[1] += 1
            state[2] += row["label"]
    return sorted(grouped.items())


def _prefix(history: list[Day], stop: int) -> str:
    return digest(["signed-days/v1", "source-parity", history[:stop]])


def _update(state: list[int], new: list[int]) -> list[int]:
    require(len(new) == 3 and all(type(v) is int and v >= 0 for v in new), "invalid daily count")
    totals = [a + b for a, b in zip(state, new, strict=True)]
    require(new[1] >= new[2] and totals[0] >= totals[1], "ineligible feedback")
    return totals


def _head(db: sqlite3.Connection) -> int:
    return int(db.execute("SELECT coalesce(max(epoch),0) FROM cuts").fetchone()[0])


def save(
    path: Path, history: list[Day], stop: int, *, parent: int, hook: Hook | None = None
) -> None:
    require(type(stop) is int and 0 < stop <= len(history), "invalid cut")
    require(type(parent) is int and parent >= 0, "invalid parent")
    require(
        all(len(shards) == 2 for _, shards in history[:stop])
        and all(a[0] < b[0] for a, b in pairwise(history[:stop])),
        "invalid history",
    )
    prefix = _prefix(history, stop)
    epoch = parent + 1
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        require(_head(db) == parent, "stale writer")
        inventory = []
        for rank in range(2):
            totals = [0, 0, 0]
            for _, shards in history[:stop]:
                totals = _update(totals, shards[rank])
            payload = [epoch, rank, prefix, stop, totals]
            db.execute("INSERT INTO parts VALUES(?,?,?)", (epoch, rank, encode(payload)))
            inventory.append(digest(payload))
            if hook and rank == 0:
                hook("staging")
        db.execute("INSERT INTO cuts VALUES(?,?,?,?)", (epoch, stop, prefix, digest(inventory)))
    if hook:
        hook("committed")


def restore(path: Path, history: list[Day], *, floor: int, hook: Hook | None = None) -> Record:
    """The external floor rejects a stale database before choosing an eligible prefix."""
    require(type(floor) is int and floor >= 0, "invalid epoch floor")
    require(
        history and all(a[0] < b[0] for a, b in pairwise(history)),
        "invalid day order",
    )
    rejected = []
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN")
        require(_head(db) >= floor, "stale backup")
        for epoch, stop, prefix, inventory in db.execute(
            "SELECT * FROM cuts ORDER BY stop DESC,epoch DESC"
        ):
            try:
                require(
                    0 < stop <= len(history) and prefix == _prefix(history, stop), "changed prefix"
                )
                parts = db.execute(
                    "SELECT rank,payload FROM parts WHERE epoch=? ORDER BY rank", (epoch,)
                ).fetchall()
                require([r for r, _ in parts] == [0, 1], "incomplete inventory")
                hashes = []
                state = []
                for rank, raw in parts:
                    payload = json.loads(raw)
                    require(payload[:4] == [epoch, rank, prefix, stop], "mixed cut")
                    state.append(_update([0, 0, 0], payload[4]))
                    hashes.append(digest(payload))
                    if hook and rank == 0:
                        hook("restoring")
                require(digest(hashes) == inventory, "damaged inventory")
            except (ValueError, TypeError, IndexError, KeyError) as exc:
                rejected.append([epoch, str(exc)])
                continue
            break
        else:
            epoch, stop, state = 0, 0, [[0, 0, 0], [0, 0, 0]]
    for _, increments in history[stop:]:
        state = [_update(s, inc) for s, inc in zip(state, increments, strict=True)]
    return {
        "epoch": epoch,
        "replayed_days": len(history) - stop,
        "rejected": rejected,
        "state": state,
    }


def predict(state: list[list[int]]) -> Record:
    probabilities = [(negative + 1) / (observed + 2) for _, observed, negative in state]
    return {"probabilities": probabilities, "review_at_0.1": [x >= 0.1 for x in probabilities]}
