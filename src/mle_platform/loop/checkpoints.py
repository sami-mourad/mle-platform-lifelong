"""Single-node checkpoint drill for the signal-rate median split.

The learner needs two counts per distinct feature value. A checkpoint can
therefore survive an appended suffix that changes the median. Persisting only
the previous threshold and two rates would discard the required information.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .evidence import Record, digest, encode, instant, number, require, validate

SCHEMA = """
CREATE TABLE IF NOT EXISTS cuts(
    generation INTEGER PRIMARY KEY, stop INTEGER NOT NULL, ranks INTEGER NOT NULL,
    prefix TEXT NOT NULL, inventory TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shards(
    generation INTEGER NOT NULL, rank INTEGER NOT NULL, payload BLOB NOT NULL,
    PRIMARY KEY(generation,rank)
);
"""
FEATURE = "signal_rate"
Counts = Counter[tuple[float, int]]


@dataclass(frozen=True)
class Recovery:
    head_generation: int
    generation: int
    offset: int
    replayed: int
    model: Record
    rejected: tuple[tuple[int, str], ...]


def _input(data: Record) -> tuple[list[Record], int]:
    validate(data)
    rows: list[Record] = data["train"]
    times = [instant(row["prediction_time"]) for row in rows]
    require(times == sorted(times), "training order regressed")
    return rows, data["feature_names"].index(FEATURE)


def _prefix(data: Record, stop: int) -> str:
    # Bind the actual retained training examples, including revisions and clocks.
    # A change strictly after the cut may alter the full snapshot digest.
    return digest(
        ["signal-median/v1", data.get("schema"), data["feature_names"], data["train"][:stop]]
    )


def _counts(rows: list[Record], index: int) -> Counts:
    return Counter((number(row["vector"][index]), row["label"]) for row in rows)


def save_cut(path: Path, data: Record, *, stop: int, ranks: int, expected_generation: int) -> int:
    """Write rank states and a single inventory in one fenced SQLite transaction."""
    rows, index = _input(data)
    require(type(stop) is int and 0 < stop <= len(rows), "invalid cut")
    require(type(ranks) is int and 1 <= ranks <= min(stop, 64), "invalid rank count")
    require(type(expected_generation) is int and expected_generation >= 0, "invalid fence")
    generation = expected_generation + 1
    prefix = _prefix(data, stop)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT coalesce(max(generation),0) FROM cuts").fetchone()[0]
        require(current == expected_generation, "stale checkpoint writer")
        hashes = []
        for rank in range(ranks):
            counts = _counts(rows[rank:stop:ranks], index)
            payload = encode([generation, rank, prefix, sorted(counts.items())])
            db.execute("INSERT INTO shards VALUES (?,?,?)", (generation, rank, payload))
            hashes.append(sha256(payload).hexdigest())
        db.execute(
            "INSERT INTO cuts VALUES (?,?,?,?,?)",
            (generation, stop, ranks, prefix, digest(hashes)),
        )
    return generation


def _restore(
    db: sqlite3.Connection, generation: int, stop: int, ranks: int, prefix: str, inventory: str
) -> Counts:
    require(type(ranks) is int and 1 <= ranks <= min(stop, 64), "invalid rank count")
    shards = db.execute(
        "SELECT rank,payload FROM shards WHERE generation=? ORDER BY rank", (generation,)
    ).fetchall()
    require([r for r, _ in shards] == list(range(ranks)), "incomplete inventory")
    require(all(isinstance(blob, bytes) for _, blob in shards), "invalid shard bytes")
    require(digest([sha256(blob).hexdigest() for _, blob in shards]) == inventory, "damaged shard")
    merged: Counts = Counter()
    for rank, payload in shards:
        epoch, owner, lineage, items = json.loads(payload)
        require([epoch, owner, lineage] == [generation, rank, prefix], "mixed cut")
        size = 0
        for (value, label), count in items:
            require(type(count) is int and count > 0, "invalid count")
            require(type(label) is int and label in (0, 1), "invalid class")
            merged[number(value), label] += count
            size += count
        require(size == len(range(rank, stop, ranks)), "wrong rank offset")
    return merged


def _finish(counts: Counts, data: Record, index: int) -> Record:
    """Rebuild the exact smoothed classifier independently of the row-wise fit."""
    rows = data["train"]
    require({label for _, label in counts} == {0, 1}, "training needs both classes")
    ordered = sorted(counts.items())
    cumulative = 0
    for (value, _), count in ordered:
        cumulative += count
        if cumulative > (len(rows) - 1) // 2:
            cut = value
            break
    else:
        raise ValueError("insufficient support")
    positives, totals = [1, 1], [2, 2]
    for (value, label), count in ordered:
        side = int(value > cut)
        positives[side] += count * label
        totals[side] += count
    return dict(
        contract=dict(
            version=1,
            target="alert_disposition",
            horizon=1,
            unit="case",
            loss="brier",
            features=list(data["feature_names"]),
            output="probability",
        ),
        training=digest(rows),
        index=index,
        cut=cut,
        rates=[positives[i] / totals[i] for i in (0, 1)],
    )


def recover(path: Path, data: Record) -> Recovery:
    """Use the longest verified prefix and replay its suffix, or rebuild from zero."""
    rows, index = _input(data)
    rejected: list[tuple[int, str]] = []
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(SCHEMA)
        db.execute("BEGIN")
        head = db.execute("SELECT coalesce(max(generation),0) FROM cuts").fetchone()[0]
        cuts = db.execute(
            "SELECT generation,stop,ranks,prefix,inventory FROM cuts ORDER BY stop DESC,generation DESC"
        )
        for generation, stop, ranks, prefix, inventory in cuts:
            try:
                require(type(stop) is int and 0 < stop <= len(rows), "cut outside retained data")
                require(prefix == _prefix(data, stop), "prefix changed")
                counts = _restore(db, generation, stop, ranks, prefix, inventory)
            except (ValueError, TypeError) as error:
                rejected.append((generation, str(error)))
                continue
            break
        else:
            generation, stop, counts = 0, 0, Counter()
    counts.update(_counts(rows[stop:], index))
    return Recovery(
        head, generation, stop, len(rows) - stop, _finish(counts, data, index), tuple(rejected)
    )
