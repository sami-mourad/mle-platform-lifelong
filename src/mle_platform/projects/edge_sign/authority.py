"""One local SQLite writer. MLflow mirrors committed generations, never selects them."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from mle_platform.loop.evidence import Record, digest, encode, require

DDL = """
CREATE TABLE IF NOT EXISTS release (
 epoch INTEGER PRIMARY KEY, approval TEXT UNIQUE, event BLOB, mirror INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS release_clock (
 epoch INTEGER PRIMARY KEY REFERENCES release(epoch), confirmed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipt (
 attempt TEXT PRIMARY KEY, epoch INTEGER REFERENCES release(epoch), payload BLOB
);
CREATE TABLE IF NOT EXISTS remedy (
 attempt TEXT PRIMARY KEY REFERENCES receipt(attempt), owner TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS denied (version TEXT PRIMARY KEY, reason TEXT);
"""


def validate_operator_transition(event: Record, incumbent: Record | None) -> None:
    """Apply the same publication rules before committing and when replaying the clock."""
    evidence, bundle = event["evidence"], event["bundle"]
    kind = evidence["kind"]
    require(
        isinstance(bundle.get("version"), str)
        and re.fullmatch("[1-9][0-9]*", bundle["version"])
        and isinstance(bundle.get("artifact"), str)
        and re.fullmatch("[0-9a-f]{64}", bundle["artifact"]),
        "invalid operator bundle",
    )
    if incumbent is None:
        require(kind == "bootstrap", "first release must be bootstrap")
        return
    require(bundle["contract"] == incumbent["contract"], "incompatible target")
    if kind == "recovery":
        require(bundle["version"] != incumbent["version"], "invalid recovery")
        return
    require(
        kind == "promotion"
        and bundle.get("role") == "challenger"
        and evidence.get("incumbent") == digest(incumbent)
        and bundle["version"] != incumbent["version"]
        and bundle["artifact"] != incumbent["artifact"],
        "invalid operator promotion",
    )


class Authority:
    def __init__(self, directory: Path) -> None:
        self.path = directory / "authority.db"
        self.db = sqlite3.connect(self.path, timeout=15)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(DDL)

    def close(self) -> None:
        self.db.close()

    def history(self) -> list[Record]:
        events: list[Record] = []
        for epoch, approval, raw, mirror in self.db.execute("SELECT * FROM release ORDER BY epoch"):
            event = json.loads(raw)
            require(
                event["parent"] == len(events) == epoch - 1 and digest(event) == approval,
                "broken release chain",
            )
            require(
                event["previous"] == (events[-1]["approval"] if events else None),
                "invalid predecessor",
            )
            events.append(dict(event, epoch=epoch, approval=approval, mirror=bool(mirror)))
        return events

    def proposal(self, bundle: Record, evidence: Record, owner: str) -> Record:
        events = self.history()
        return dict(
            parent=len(events),
            previous=events[-1]["approval"] if events else None,
            bundle=bundle,
            evidence=evidence,
            owner=owner,
        )

    def commit(
        self, event: Record, approval: str, registry: Any, verify: Callable[[Record], Any]
    ) -> int:
        from .registry import alias

        require(
            approval == digest(event) and event["owner"] in {"operator", "scripted-local-review"},
            "approval mismatch",
        )
        bundle = event["bundle"]
        require(
            event["evidence"]["decision"] == "RECOMMEND"
            and event["evidence"]["bundle"] == digest(bundle),
            "insufficient evidence",
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            history = self.history()
            for prior in history:
                if prior["approval"] == approval:
                    return int(prior["epoch"])
            if event["owner"] == "operator":
                issued = datetime.fromisoformat(event["issued"])
                require(
                    issued <= datetime.now(UTC) < issued + timedelta(hours=1), "expired approval"
                )
            last = history[-1] if history else None
            require(
                event["parent"] == len(history)
                and event["previous"] == (last and last["approval"]),
                "stale parent",
            )
            require(not last or last["mirror"], "unconfirmed release")
            require(alias(registry) == (last and last["bundle"]["version"]), "registry divergence")
            require(
                not self.db.execute(
                    "SELECT 1 FROM denied WHERE version=?", (bundle["version"],)
                ).fetchone(),
                "revoked model",
            )
            if event["owner"] == "operator":
                validate_operator_transition(event, last and last["bundle"])
            elif last:
                require(bundle["contract"] == last["bundle"]["contract"], "incompatible target")
            verify(bundle)
            if event["owner"] == "operator":
                require(
                    issued <= datetime.now(UTC) < issued + timedelta(hours=1), "expired approval"
                )
            epoch = len(history) + 1
            self.db.execute(
                "INSERT INTO release(epoch,approval,event) VALUES (?,?,?)",
                (epoch, approval, encode(event)),
            )
            if event["evidence"]["kind"] == "recovery":
                require(last and bundle["version"] != last["bundle"]["version"], "invalid recovery")
                reason = event["evidence"]["incident"]
                self.db.execute(
                    "INSERT INTO denied VALUES (?,?)", (history[-1]["bundle"]["version"], reason)
                )
                self.db.execute(
                    """INSERT INTO remedy SELECT attempt,?,? FROM receipt WHERE epoch=?""",
                    ("local-incident-review", reason, epoch - 1),
                )
            return epoch

    def reconcile(
        self,
        registry: Any,
        *,
        after_write: Callable[[], None] | None = None,
        expected: str | None = None,
    ) -> None:
        from .registry import ALIAS, NAME, alias

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            events = self.history()
            current = alias(registry)
            if not events:
                require(current is None, "unmanaged alias")
                return
            head = events[-1]
            if expected is not None or head["evidence"].get("handoff"):
                require(head["approval"] == expected, "reconcile the exact operator vote")
            expected = head["bundle"]["version"]
            if current != expected:
                prior = events[-2]["bundle"]["version"] if len(events) > 1 else None
                require(not head["mirror"] and current == prior, "registry divergence")
                registry.set_registered_model_alias(NAME, ALIAS, expected)
                if after_write:
                    after_write()
            require(alias(registry) == expected, "alias not confirmed")
            if not head["mirror"] and head["owner"] == "operator":
                self.db.execute(
                    "INSERT INTO release_clock(epoch,confirmed) VALUES(?,?)",
                    (head["epoch"], datetime.now(UTC).isoformat()),
                )
            self.db.execute("UPDATE release SET mirror=1 WHERE epoch=?", (head["epoch"],))

    def record(self, receipts: list[Record]) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            events = self.history()
            for receipt in receipts:
                k, epoch = receipt["attempt"], receipt["epoch"]
                require(
                    1 <= epoch <= len(events)
                    and receipt["bundle"] == digest(events[epoch - 1]["bundle"]),
                    "receipt binding mismatch",
                )
                raw = encode(receipt)
                self.db.execute("INSERT OR IGNORE INTO receipt VALUES(?,?,?)", (k, epoch, raw))
                require(
                    self.db.execute("SELECT payload FROM receipt WHERE attempt=?", (k,)).fetchone()
                    == (raw,),
                    "conflicting receipt",
                )
                denied = self.db.execute(
                    "SELECT reason FROM denied WHERE version=?",
                    (events[epoch - 1]["bundle"]["version"],),
                ).fetchone()
                if denied:
                    self.db.execute(
                        "INSERT OR IGNORE INTO remedy VALUES(?,?,?)",
                        (k, "local-incident-review", denied[0]),
                    )

    def receipts(self) -> list[Record]:
        return [
            json.loads(row[0])
            for row in self.db.execute("SELECT payload FROM receipt ORDER BY attempt")
        ]
