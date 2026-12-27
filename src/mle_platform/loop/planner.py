"""One due slice per wake. Fixed credit pool, no provider credentials or release methods."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path

from .evidence import digest, encode, instant, require


@dataclass(frozen=True)
class Intent:
    snapshot: str
    start: int
    stop: int
    due: str
    parent: int
    ceiling: int
    task: str = "fit"

    def __post_init__(self) -> None:
        # An offset difference is not a second job. Keep the fixture's UTC Z form.
        object.__setattr__(self, "due", instant(self.due).isoformat().replace("+00:00", "Z"))

    @property
    def key(self) -> str:
        return digest(asdict(self))


def plan(
    intent: Intent,
    *,
    now: str,
    last_wake: str | None,
    available: int,
    head: int,
    state: str | None,
    ready: bool,
) -> str:
    if not ready:
        return "unavailable"
    at = instant(now)
    if last_wake and instant(last_wake) > at:
        return "clock-regressed"
    if state in ("submitted", "submitting"):
        return "reconcile"
    if state == "settled":
        return "settled"
    if head != intent.parent or state == "superseded":
        return "stale-parent"
    if state == "reserved":
        return "reserved"
    require(state in (None, "expired"), "unknown reservation state")
    if at < instant(intent.due):
        return "not-due"
    if available < intent.ceiling:
        return "insufficient-credit"
    return "reserve"


class Ledger:
    """Serialize reservation, fencing and settlement in a local SQLite database."""

    def __init__(self, path: Path, credit: int) -> None:
        require(type(credit) is int and credit >= 0, "invalid budget")
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS account(id INTEGER PRIMARY KEY, credit INTEGER, wake TEXT);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, intent BLOB, fence INTEGER,
                state TEXT, cost INTEGER, expires TEXT, provider TEXT UNIQUE, result TEXT);
            CREATE TABLE IF NOT EXISTS events(id TEXT, fence INTEGER, observed TEXT, detail TEXT);
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO account VALUES(1,?,NULL)", (credit,))
            require(
                self.db.execute("SELECT credit FROM account").fetchone()[0] == credit,
                "budget changed",
            )

    def close(self) -> None:
        self.db.close()

    def _release_unused(self, now: str, head: int) -> None:
        """Expire undispatched work across all slices, keeping the last fence."""
        at = instant(now)
        reserved = self.db.execute(
            "SELECT id,fence,expires,intent FROM jobs WHERE state='reserved'"
        ).fetchall()
        for key, fence, expires, payload in reserved:
            if json.loads(payload)["parent"] < head:
                reason = "superseded"
            elif at >= instant(expires):
                reason = "expired"
            else:
                continue
            self.db.execute("UPDATE jobs SET state=?,cost=0 WHERE id=?", (reason, key))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (key, fence, now, reason))

    def wake(self, intent: Intent, now: str, *, head: int, ready: bool = True) -> tuple[str, int]:
        require(
            all(
                type(n) is int
                for n in (intent.start, intent.stop, intent.ceiling, intent.parent, head)
            )
            and 0 <= intent.start < intent.stop
            and intent.ceiling > 0
            and intent.snapshot.strip()
            and intent.task.strip()
            and intent.parent >= 0
            and head >= 0,
            "invalid intent",
        )
        at = instant(now)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            credit, last = self.db.execute("SELECT credit,wake FROM account").fetchone()
            if last is None or instant(last) <= at:
                self._release_unused(now, head)
            held = self.db.execute("SELECT coalesce(sum(cost),0) FROM jobs").fetchone()[0]
            row = self.db.execute(
                "SELECT state,fence FROM jobs WHERE id=?", (intent.key,)
            ).fetchone()
            state, fence = row or (None, 0)
            result = plan(
                intent,
                now=now,
                last_wake=last,
                available=credit - held,
                head=head,
                state=state,
                ready=ready,
            )
            if result == "reserve":
                fence += 1
                self.db.execute(
                    """INSERT INTO jobs VALUES(?,?,?,'reserved',?,?,NULL,NULL)
                          ON CONFLICT(id) DO UPDATE SET fence=excluded.fence,expires=excluded.expires,
                          state=excluded.state,cost=excluded.cost""",
                    (
                        intent.key,
                        encode(asdict(intent)),
                        fence,
                        intent.ceiling,
                        (at + timedelta(minutes=5)).isoformat(),
                    ),
                )
            if last is None or instant(last) < at:
                self.db.execute("UPDATE account SET wake=?", (now,))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (intent.key, fence, now, result))
            return result, fence

    def transition(
        self,
        intent: Intent,
        fence: int,
        now: str,
        *,
        phase: str,
        provider: str | None = None,
        cost: int | None = None,
        result: str | None = None,
    ) -> None:
        """Mark submitting BEFORE dispatch. Unknown acknowledgement requires provider lookup."""
        require(type(fence) is int and fence > 0, "invalid attempt fence")
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT state,expires,provider FROM jobs WHERE id=? AND fence=?",
                (intent.key, fence),
            ).fetchone()
            require(row, "stale attempt")
            state, expires, job = row
            last = self.db.execute("SELECT wake FROM account").fetchone()[0]
            require(instant(now) >= instant(last), "clock regressed")
            if phase == "submitting":
                require(
                    state == "reserved" and instant(now) < instant(expires),
                    "expired or already dispatched",
                )
            elif phase == "submitted":
                require(
                    state == "submitting" and provider and provider.strip(),
                    "expected provider receipt",
                )
                job = provider
            elif phase == "settled":
                require(
                    state == "submitted"
                    and provider == job
                    and result
                    and type(cost) is int
                    and 0 <= cost <= intent.ceiling,
                    "invalid settlement",
                )
            else:
                raise ValueError("invalid phase")
            self.db.execute(
                "UPDATE jobs SET state=?,provider=?,cost=?,result=? WHERE id=?",
                (
                    phase,
                    job,
                    cost if phase == "settled" else intent.ceiling,
                    result if phase == "settled" else None,
                    intent.key,
                ),
            )
            self.db.execute("UPDATE account SET wake=?", (now,))
            self.db.execute("INSERT INTO events VALUES(?,?,?,?)", (intent.key, fence, now, phase))
