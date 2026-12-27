"""Single-node reference authority. Never pointed at the SDK registry or its manifests."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from .evidence import (
    Record,
    binary,
    digest,
    encode,
    fit,
    instant,
    paired,
    predict,
    require,
    scores,
    validate,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS input(snapshot BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS models(id TEXT PRIMARY KEY, payload BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS feedback(seq INTEGER PRIMARY KEY, id TEXT, rev INTEGER,
    observed TEXT, label INTEGER, UNIQUE(id,rev));
CREATE TABLE IF NOT EXISTS releases(epoch INTEGER PRIMARY KEY, model TEXT, request TEXT UNIQUE,
    approval BLOB, evidence BLOB, committed TEXT);
CREATE TABLE IF NOT EXISTS outbox(epoch INTEGER PRIMARY KEY, confirmed INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS denied(model TEXT PRIMARY KEY, reason TEXT);
CREATE TABLE IF NOT EXISTS attempts(id TEXT PRIMARY KEY, epoch INTEGER, receipt BLOB);
CREATE TABLE IF NOT EXISTS remedies(attempt TEXT, seq INTEGER, owner TEXT, PRIMARY KEY(attempt,seq));
"""

# Deliberately frozen for this fixture. Units are cases per evaluation cohort.
POLICY: Record = dict(minimum_per_class=2, capacity=10, threshold=0.6, margin=0.0)
OWNER = "fixture-reviewer"


@dataclass(frozen=True)
class Approval:
    evidence: str
    owner: str
    expires: str


@dataclass(frozen=True)
class Handle:
    epoch: int
    model_id: str
    payload: bytes


class Journal:
    """Trusted local process. Approval models a separate decision, not authentication."""

    def __init__(self, path: Path, snapshot: Record | None = None) -> None:
        if snapshot is not None:
            validate(snapshot)
        elif not path.is_file():
            raise FileNotFoundError(path)
        self.db = sqlite3.connect(path, isolation_level=None, timeout=5)
        try:
            self.db.executescript(SCHEMA)
            with self.transaction():
                row = self.db.execute("SELECT snapshot FROM input").fetchone()
                if snapshot is not None:
                    payload = encode({k: v for k, v in snapshot.items() if k != "outcomes"})
                    if row is None:
                        self.db.execute("INSERT INTO input VALUES (?)", (payload,))
                    else:
                        require(payload == row[0], "journal already bound to another snapshot")
                self.data: Record = json.loads(
                    self.db.execute("SELECT snapshot FROM input").fetchone()[0]
                )
                validate(self.data)
                self.cases = {r["case_id"]: r for r in self.data["evaluation"]}
                # Reserve the last quarter of training time for an independent bootstrap check.
                train = sorted(self.data["train"], key=lambda r: instant(r["prediction_time"]))
                boundary = instant(train[len(train) * 3 // 4]["prediction_time"])
                prefix = [r for r in train if instant(r["label_time"]) < boundary]
                self.warmup = [r for r in train if instant(r["prediction_time"]) >= boundary]
                self._baseline = encode(fit(prefix, self.data["feature_names"]))
        except BaseException:
            self.db.close()
            raise

    @property
    def baseline(self) -> Record:
        return dict(json.loads(self._baseline))

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @property
    def epoch(self) -> int:
        return int(self.db.execute("SELECT coalesce(max(epoch),0) FROM releases").fetchone()[0])

    @property
    def revision(self) -> int:
        return int(self.db.execute("SELECT coalesce(max(seq),0) FROM feedback").fetchone()[0])

    def _check_model(self, model: Record) -> None:
        require(model["contract"] == self.baseline["contract"], "incompatible model contract")
        names = self.data["feature_names"]
        i = model["index"]
        require(i is None or (type(i) is int and 0 <= i < len(names)), "invalid feature index")
        rebuilt = (
            self.baseline if i is None else fit(self.data["train"], names, split_feature=names[i])
        )
        require(encode(rebuilt) == encode(model), "cold fit mismatch")

    def stage(self, model: Record) -> str:
        self._check_model(model)
        key = digest(model)
        self.db.execute("INSERT OR IGNORE INTO models VALUES (?,?)", (key, encode(model)))
        self._read(key)
        return key

    def _read(self, key: str) -> bytes:
        row = self.db.execute("SELECT payload FROM models WHERE id=?", (key,)).fetchone()
        require(row and sha256(row[0]).hexdigest() == key, "missing or damaged model")
        return bytes(row[0])

    def _at(self, epoch: int) -> str:
        row = self.db.execute("SELECT model FROM releases WHERE epoch=?", (epoch,)).fetchone()
        require(row, "missing generation")
        return str(row[0])

    def revoke(self, key: str, reason: str) -> None:
        require(
            self.db.execute("SELECT 1 FROM models WHERE id=?", (key,)).fetchone(), "unknown model"
        )
        require(reason.strip(), "missing revocation reason")
        self.db.execute("INSERT OR IGNORE INTO denied VALUES (?,?)", (key, reason))

    def _eligible(self, key: str) -> None:
        require(
            not self.db.execute("SELECT 1 FROM denied WHERE model=?", (key,)).fetchone(),
            "revoked model",
        )

    def observe(self, event: Record, now: str) -> int:
        key, rev, at, y = (event[k] for k in ("case_id", "revision", "label_time", "label"))
        require(
            key in self.cases and type(rev) is int and rev > 0, "unknown case or invalid revision"
        )
        binary(y)
        when = instant(at)
        require(
            instant(self.data["evaluation_cutoff"]) < when <= instant(now), "unavailable outcome"
        )
        with self.transaction():
            old = self.db.execute(
                "SELECT seq,observed,label FROM feedback WHERE id=? AND rev=?", (key, rev)
            ).fetchone()
            if old:
                require(old[1:] == (when.isoformat(), y), "conflicting label")
                return int(old[0])
            prior = self.db.execute(
                "SELECT rev,observed FROM feedback WHERE id=? ORDER BY rev DESC LIMIT 1", (key,)
            ).fetchone()
            initial = self.cases[key].get(
                "label_revision", int(self.cases[key]["label"] is not None)
            )
            require(rev == (prior[0] if prior else initial) + 1, "stale or skipped revision")
            if prior:
                require(when > instant(prior[1]), "non-increasing observation time")
            self.db.execute(
                "INSERT INTO feedback(id,rev,observed,label) VALUES (?,?,?,?)",
                (key, rev, when.isoformat(), y),
            )
            seq = self.revision
            if rev > 1:
                for attempt, raw in self.db.execute("SELECT id,receipt FROM attempts"):
                    if json.loads(raw)["case_id"] == key:
                        self.db.execute(
                            "INSERT INTO remedies VALUES (?,?,?)", (attempt, seq, OWNER)
                        )
            return seq

    def _evaluate(self, key: str, mode: str, parent: int, seq: int) -> Record:
        require(
            encode(self.data) == self.db.execute("SELECT snapshot FROM input").fetchone()[0],
            "input changed in memory",
        )
        candidate = json.loads(self._read(key))
        self._check_model(candidate)
        labels = {k: v["label"] for k, v in self.cases.items()}
        for case, y in self.db.execute(
            "SELECT id,label FROM feedback WHERE seq<=? ORDER BY seq", (seq,)
        ):
            labels[case] = y
        a = self._at(parent) if parent else None
        b_scores = scores(candidate, self.cases.values())
        a_scores = (
            scores(json.loads(self._read(a)), self.cases.values())
            if a and mode == "challenge"
            else None
        )
        if mode == "challenge":
            require(a_scores, "bootstrap required")
            assert a_scores is not None
            result = paired(a_scores, b_scores, labels, **POLICY)
        else:
            # Baseline bootstrap and emergency recovery have an absolute floor.
            require(
                (mode == "bootstrap" and not parent)
                or (
                    mode == "recover"
                    and parent
                    and self.db.execute(
                        "SELECT 1 FROM releases WHERE model=? AND epoch<=?", (key, parent)
                    ).fetchone()
                ),
                "invalid bootstrap or unknown fallback",
            )
            require(key == digest(self.baseline), "baseline only")
            if mode == "bootstrap":
                labels = {r["case_id"]: r["label"] for r in self.warmup}
                b_scores = scores(candidate, self.warmup)
            result = paired(b_scores, b_scores, labels, **POLICY)
            loss = sum((b_scores[k] - y) ** 2 for k, y in labels.items() if y is not None)
            if not result["pending"] and min(result["support"]) >= POLICY["minimum_per_class"]:
                result["brier"] = loss / len(labels)
                result["decision"] = (
                    "RECOMMEND"
                    if (result["brier"] <= 0.26 and result["referrals"] <= POLICY["capacity"])
                    else "REJECT"
                )
        return dict(
            mode=mode,
            parent=parent,
            revision=seq,
            snapshot=self.data["input_digest"],
            policy={**POLICY, "baseline_max_brier": 0.26},
            incumbent=a,
            candidate=key,
            incumbent_scores=a_scores,
            candidate_scores=b_scores,
            labels=labels,
            **result,
        )

    def review(self, key: str, mode: str = "challenge") -> Record:
        return self._evaluate(key, mode, self.epoch, self.revision)

    def commit(self, request: str, review: Record, approval: Approval, now: str) -> int:
        """The release row is also the idempotency result. The greatest epoch is head."""
        require(request.strip() and approval.evidence == digest(review), "unbound approval")
        with self.transaction():
            prior = self.db.execute(
                "SELECT epoch,approval FROM releases WHERE request=?", (request,)
            ).fetchone()
            if prior:
                require(prior[1] == encode(asdict(approval)), "idempotency conflict")
                return int(prior[0])
            key = review["candidate"]
            require(
                review["parent"] == self.epoch and review["revision"] == self.revision,
                "stale review",
            )
            self._eligible(key)
            require(
                approval.owner == OWNER and instant(now) < instant(approval.expires),
                "unauthorised or expired",
            )
            self._check_time(now, review["mode"])
            require(
                not self.db.execute("SELECT 1 FROM outbox WHERE confirmed=0").fetchone(),
                "reconcile first",
            )
            fresh = self.review(key, review["mode"])
            require(encode(fresh) == encode(review), "stale review")
            require(fresh["decision"] == "RECOMMEND", "not recommended")
            epoch = self.epoch + 1
            self.db.execute(
                "INSERT INTO releases VALUES (?,?,?,?,?,?)",
                (epoch, key, request, encode(asdict(approval)), encode(fresh), now),
            )
            self.db.execute("INSERT INTO outbox(epoch) VALUES (?)", (epoch,))
            return epoch

    def _check_time(self, now: str, mode: str) -> None:
        at = instant(now)
        require(
            at
            >= instant(self.data["train_cutoff" if mode == "bootstrap" else "evaluation_cutoff"]),
            "clock precedes snapshot",
        )
        for (stamp,) in self.db.execute(
            "SELECT observed FROM feedback UNION ALL SELECT committed FROM releases"
        ):
            require(at >= instant(stamp), "clock precedes evidence")

    def cancel_revoked(self, epoch: int, read: Callable[[], str | None]) -> None:
        """Fence an undelivered revoked release after checking the actual local alias.

        Status -1 records a command cancelled before confirmation. If the write already
        arrived, it is confirmed for audit and the next release still needs reconciliation.
        """
        with self.transaction():
            require(epoch == self.epoch and epoch > 1, "unexpected head")
            key = self._at(epoch)
            require(
                self.db.execute("SELECT 1 FROM denied WHERE model=?", (key,)).fetchone(),
                "head has not been revoked",
            )
            actual = read()
            require(actual in (key, self._at(epoch - 1)), "alias divergence")
            changed = self.db.execute(
                "UPDATE outbox SET confirmed=? WHERE epoch=? AND confirmed=0",
                (1 if actual == key else -1, epoch),
            )
            require(changed.rowcount == 1, "no pending command")

    def reconcile(self, read: Callable[[], str | None], write: Callable[[str], object]) -> None:
        """Only one outstanding generation. An ambiguous write is always read back first."""
        with self.transaction():
            epoch = self.epoch
            key = self._at(epoch)
            self._eligible(key)
            self._read(key)
            observed = read()
            if observed != key:
                pending = self.db.execute(
                    "SELECT confirmed FROM outbox WHERE epoch=?", (epoch,)
                ).fetchone()
                last = self.db.execute(
                    "SELECT max(epoch) FROM outbox WHERE confirmed=1 AND epoch<?", (epoch,)
                ).fetchone()[0]
                require(
                    pending == (0,) and observed == (self._at(last) if last else None),
                    "alias divergence",
                )
                write(key)
                require(read() == key, "unconfirmed alias")
            self.db.execute("UPDATE outbox SET confirmed=1 WHERE epoch=?", (epoch,))

    def admit(self) -> Handle:
        with self.transaction():
            epoch = self.epoch
            key = self._at(epoch)
            self._eligible(key)
            return Handle(epoch, key, self._read(key))

    def serve(self, handle: Handle, case: str, attempt: str, vector: list[float] | None) -> Record:
        require(case in self.cases and attempt.strip(), "invalid request")
        require(
            handle.model_id == self._at(handle.epoch)
            and sha256(handle.payload).hexdigest() == handle.model_id,
            "handle mismatch",
        )
        row = self.cases[case]
        require(vector is None or encode(vector) == encode(row["vector"]), "unexpected vector")
        p = predict(json.loads(handle.payload), vector) if vector is not None else None
        receipt = dict(
            case_id=case,
            attempt=attempt,
            epoch=handle.epoch,
            model=handle.model_id,
            prediction_time=row["prediction_time"],
            vector=vector,
            probability=p,
            action="refer" if p is None else ("review" if p >= POLICY["threshold"] else "pass"),
        )
        with self.transaction():
            self.db.execute(
                "INSERT INTO attempts VALUES (?,?,?)", (attempt, handle.epoch, encode(receipt))
            )
        return receipt

    def export(self) -> Record:
        """Portable evidence. Includes vectors, so keep real records private."""

        def rows(table: str) -> list[list[Any]]:
            return [
                [json.loads(x) if isinstance(x, bytes) else x for x in row]
                for row in self.db.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]

        return {
            name: rows(name)
            for name in (
                "input",
                "models",
                "feedback",
                "releases",
                "outbox",
                "denied",
                "attempts",
                "remedies",
            )
        }
