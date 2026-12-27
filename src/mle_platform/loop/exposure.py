"""Simulate exposure and narrow delegation on recorded cases. No traffic or release client."""

from __future__ import annotations

import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path

from .evidence import Record, digest, encode, instant, require


@dataclass(frozen=True)
class Trial:
    name: str
    tenant: str
    model: str
    mode: str
    basis_points: int
    cap: int
    expires: str
    stop_rule: str
    protocol: str | None = None

    def __post_init__(self) -> None:
        instant(self.expires)
        require(self.mode in {"shadow", "canary", "blue-green", "ab"}, "unknown mode")
        require(
            self.name.strip()
            and self.tenant.strip()
            and self.model.strip()
            and self.stop_rule.strip(),
            "missing registration",
        )
        require(
            type(self.cap) is int
            and self.cap > 0
            and type(self.basis_points) is int
            and 0 < self.basis_points <= 10000,
            "invalid exposure cap",
        )
        if self.mode == "ab":
            require(
                self.protocol and self.protocol.strip() and self.basis_points < 10000,
                "A/B requires an independent protocol",
            )
        if self.mode == "blue-green":
            require(self.basis_points == 10000, "blue-green requires full switch")


class Allocation:
    """One unit is randomized once. Each confirmed treatment request consumes capacity."""

    def __init__(self, path: Path, trial: Trial) -> None:
        self.trial = trial
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS trial(name TEXT PRIMARY KEY, definition BLOB, stop TEXT);
            CREATE TABLE IF NOT EXISTS receipt(name TEXT, request TEXT, unit TEXT, arm TEXT,
                observed TEXT, PRIMARY KEY(name,request));""")
        with self.db:
            spec = encode(asdict(trial))
            self.db.execute("INSERT OR IGNORE INTO trial VALUES (?,?,NULL)", (trial.name, spec))
            require(
                self.db.execute(
                    "SELECT definition FROM trial WHERE name=?", (trial.name,)
                ).fetchone()
                == (spec,),
                "changed experiment",
            )

    def close(self) -> None:
        self.db.close()

    def stop(self, reason: str) -> None:
        require(reason.strip(), "stop reason required")
        with self.db:
            self.db.execute(
                "UPDATE trial SET stop=? WHERE name=? AND stop IS NULL", (reason, self.trial.name)
            )

    def record(
        self, *, tenant: str, unit: str, request: str, now: str, observed: str | None
    ) -> str:
        t = self.trial
        require(
            tenant == t.tenant and unit.strip() and request.strip(),
            "wrong tenant or missing identity",
        )
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            prior = self.db.execute(
                "SELECT unit,arm,observed FROM receipt WHERE name=? AND request=?",
                (t.name, request),
            ).fetchone()
            if prior:
                require((prior[0], prior[2]) == (unit, observed), "receipt conflict")
                return str(prior[1])
            stopped = self.db.execute("SELECT stop FROM trial WHERE name=?", (t.name,)).fetchone()[
                0
            ]
            require(not stopped and instant(now) < instant(t.expires), "allocation paused")
            count = self.db.execute(
                "SELECT count(*) FROM receipt WHERE name=? AND arm!='control'", (t.name,)
            ).fetchone()[0]
            bucket = int(digest([tenant, t.name, unit])[:16], 16) * 10000 // (1 << 64)
            arm = (
                "control"
                if bucket >= t.basis_points
                else ("shadow" if t.mode == "shadow" else "treatment")
            )
            if arm != "control":
                require(count < t.cap, "exposure cap")
            require(
                observed == (None if arm == "control" else t.model), "unexpected observed model"
            )
            self.db.execute(
                "INSERT INTO receipt VALUES (?,?,?,?,?)", (t.name, request, unit, arm, observed)
            )
            return arm


@dataclass(frozen=True)
class Delegation:
    issuer: str
    domain: str
    expires: str
    budget: int
    cap: int
    parent: int
    evidence: str

    def advise(
        self,
        review: Record,
        *,
        domain: str,
        now: str,
        cost: int,
        exposure: int,
        paused: bool = True,
        revoked: bool = False,
    ) -> str:
        """Dry run only. Paused is the default. This result is never an approval."""
        if (
            paused is not False
            or revoked is not False
            or self.issuer != "fixture-owner"
            or not self.domain
            or self.domain != domain
        ):
            return "manual"
        if (
            instant(now) >= instant(self.expires)
            or type(self.parent) is not int
            or type(review.get("parent")) is not int
            or review["parent"] != self.parent
            or digest(review) != self.evidence
        ):
            return "manual"
        if not all(type(n) is int and n >= 0 for n in (cost, exposure, self.budget, self.cap)):
            return "manual"
        if cost > self.budget or exposure > self.cap or review["decision"] != "RECOMMEND":
            return "manual"
        return "would-delegate"
