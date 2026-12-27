"""Serve immutable case snapshots. A response is released only after a durable receipt."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException

from mle_platform.loop.evidence import Record, digest, instant, require

from .authority import Authority
from .features import Parity
from .registry import load, scores


def load_state(directory: Path) -> Record:
    state: Record = json.loads((directory / "state.json").read_bytes())
    require(digest(state) == (directory / "state.sha256").read_text(), "changed run state")
    return state


@dataclass(frozen=True)
class Handle:
    epoch: int
    bundle: Record
    model: Any
    threshold: float
    after: int | None = None

    @classmethod
    def pin(cls, db: Authority, *, continuing: bool = False) -> Handle:
        event = db.history()[-1]
        require(event["mirror"], "unconfirmed release")
        return cls(
            event["epoch"],
            event["bundle"],
            load(event["bundle"]),
            event["evidence"]["policy"]["threshold"],
            event["evidence"]["as_of"] if continuing or event["evidence"].get("handoff") else None,
        )

    def eligible(self, row: Record) -> bool:
        return self.after is None or instant(row["prediction_time"]).timestamp() > self.after

    def predict(self, db: Authority, port: Parity, rows: list[Record], batch: str) -> list[Record]:
        require(port.names == self.bundle["contract"]["features"], "unexpected feature order")
        require(all(self.eligible(r) for r in rows), "case predates release decision")
        frame = port.online(rows)
        probs = scores(self.model, frame)
        result = []
        stamp = digest(self.bundle)
        for row, vector, p in zip(rows, frame.values.tolist(), probs, strict=True):
            key = row["case_id"]
            result.append(
                dict(
                    attempt=f"{batch}:{key}",
                    case_id=key,
                    epoch=self.epoch,
                    bundle=stamp,
                    feature_time=row["prediction_time"],
                    vector=vector,
                    score=p,
                    refer=p >= self.threshold,
                    artifact=self.bundle["artifact"],
                )
            )
        db.record(result)
        return result


def application(directory: Path, *, probe_id: str | None = None) -> FastAPI:
    """Loopback historical lookup. Only accepts keys in this frozen evaluation set."""
    from uuid import uuid4

    state = load_state(directory)
    cases = {r["case_id"]: r for r in state["evaluation"]}
    api = FastAPI(title="Local signed rating replay")

    @api.get("/health")
    def health() -> Record:
        db = Authority(directory)
        try:
            history = db.history()
            if not history:
                raise HTTPException(503, "no approved release")
            return dict(epoch=len(history), alias_confirmed=history[-1]["mirror"])
        finally:
            db.close()

    @api.post("/predict/{source}/{target}")
    def predict(source: int, target: int) -> Record:
        row = cases.get(f"{source}/{target}")
        if not row:
            raise HTTPException(404, "pair outside the replay")
        db = Authority(directory)
        try:
            handle = Handle.pin(db, continuing=state.get("track") == "watch/v1")
            if not handle.eligible(row):
                raise HTTPException(409, "case predates release decision")
            port = Parity(directory / "feast", state["feature_names"])
            receipt = handle.predict(db, port, [row], "http-" + (probe_id or uuid4().hex))[0]
            return {k: v for k, v in receipt.items() if k != "vector"}
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "scoring or evidence unavailable") from exc
        finally:
            db.close()

    return api


def verify(directory: Path) -> Record:
    """Cold replay without a registry client. Never accepts uploaded or remote models."""
    state = load_state(directory)
    cases = {r["case_id"]: r for r in state["evaluation"]}
    db = Authority(directory)
    try:
        history = db.history()
        receipts = db.receipts()
        continuing = state.get("track") == "watch/v1" or any(
            e["evidence"].get("handoff") for e in history
        )
        if continuing:
            return verify_continuing(directory, state, db, history, receipts)
        expected = json.loads((directory / "observed.json").read_bytes())
        require(
            expected == [r for r in receipts if not r["attempt"].startswith("http-")],
            "independent observation mismatch",
        )
        require(len(history) == 3 and all(r["mirror"] for r in history), "unfinished release")
        a, b = state["bundles"]
        require([event["bundle"] for event in history] == [a, b, a], "changed staging bundle")
        require(
            digest(json.loads((directory / "monitor.json").read_bytes()))
            == history[-1]["evidence"]["monitor"],
            "monitoring receipt mismatch",
        )
        exposures = {r["attempt"] for r in receipts if r["epoch"] == 2}
        require(
            exposures == {r[0] for r in db.db.execute("SELECT attempt FROM remedy")},
            "incomplete remedy set",
        )
        require({r["epoch"] for r in receipts} == {1, 2, 3}, "missing exposure")
        for event in history:
            bundle = event["bundle"]
            batch = [r for r in receipts if r["epoch"] == event["epoch"]]
            for r in batch:
                row = cases[r["case_id"]]
                require(
                    r["bundle"] == digest(bundle)
                    and r["artifact"] == bundle["artifact"]
                    and r["vector"] == row["vector"]
                    and r["feature_time"] == row["prediction_time"],
                    "receipt drift",
                )
            x = pd.DataFrame([r["vector"] for r in batch], columns=bundle["contract"]["features"])
            actual = scores(load(bundle), x)
            require(
                np.allclose(actual, [r["score"] for r in batch], rtol=0, atol=1e-12),
                "score mismatch",
            )
            require(
                all(
                    (p >= event["evidence"]["policy"]["threshold"]) == r["refer"]
                    for p, r in zip(actual, batch, strict=True)
                ),
                "action mismatch",
            )
        return dict(
            status="verified",
            epochs=len(history),
            receipts=len(receipts),
            remedies=len(exposures),
            observed_digest=digest(expected),
        )
    finally:
        db.close()


def verify_continuing(
    directory: Path, state: Record, db: Authority, history: list[Record], receipts: list[Record]
) -> Record:
    """Replay confirmed operator decisions and the cases actually served, without a registry."""
    from .authority import validate_operator_transition
    from .handoff import PROTOCOL, _evidence
    from .policy import BOOT, DAY, FIT, eligible, period

    require(
        state["owner"] == "operator"
        and history
        and all(e["owner"] == "operator" and e["mirror"] for e in history),
        "incomplete operator release",
    )
    clocks = dict(db.db.execute("SELECT epoch,confirmed FROM release_clock"))
    require(set(clocks) == set(range(1, len(history) + 1)), "missing release confirmation")
    cases = {r["case_id"]: r for r in state["evaluation"]}
    previous = None
    stamp = None
    denied = set()
    for event in history:
        bundle = event["bundle"]
        evidence = event["evidence"]
        confirmed = instant(clocks[event["epoch"]])
        require(
            instant(event["issued"]) <= confirmed and (stamp is None or stamp <= confirmed),
            "invalid confirmation time",
        )
        stamp = confirmed
        validate_operator_transition(event, previous and previous["bundle"])
        require(
            evidence["bundle"] == digest(bundle)
            and evidence["decision"] == "RECOMMEND"
            and bundle["version"] not in denied,
            "invalid operator evidence",
        )
        model = load(bundle)
        if previous is None:
            rows = period(state["evaluation"], FIT, BOOT - 7 * DAY)
            frame = Parity(directory / "feast", state["feature_names"]).online(rows)
            expected = eligible(rows, scores(model, frame), BOOT)
            expected.update(kind="bootstrap", bundle=digest(bundle))
            require(
                bundle == state["bundles"][0] and expected == evidence, "bootstrap evidence changed"
            )
        elif "handoff" in evidence:
            info = evidence["handoff"]
            require(
                info["protocol"] == PROTOCOL
                and evidence["revision"]["training"] == bundle["training"],
                "unrecognized release evidence",
            )
            recomputed = _evidence(
                directory,
                state,
                previous,
                bundle,
                evidence["revision"],
                evidence.get("incident"),
                frozen_start=evidence["after"],
            )
            recomputed["handoff"] = info
            require(recomputed == evidence, "comparison changed")
            if evidence["kind"] == "recovery":
                require(
                    event["epoch"] >= 3 and bundle == history[event["epoch"] - 3]["bundle"],
                    "recovery target changed",
                )
                denied.add(previous["bundle"]["version"])
        else:
            raise ValueError("unsupported operator history")
        batch = [r for r in receipts if r["epoch"] == event["epoch"]]
        if batch:
            for r in batch:
                row = cases[r["case_id"]]
                require(
                    r["bundle"] == digest(bundle)
                    and r["artifact"] == bundle["artifact"]
                    and row["vector"] == r["vector"]
                    and row["prediction_time"] == r["feature_time"]
                    and instant(r["feature_time"]).timestamp() > evidence["as_of"],
                    "historical exposure mismatch",
                )
            x = pd.DataFrame([r["vector"] for r in batch], columns=bundle["contract"]["features"])
            actual = scores(model, x)
            require(
                all(
                    abs(p - r["score"]) <= 1e-12
                    and (p >= evidence["policy"]["threshold"]) == r["refer"]
                    for p, r in zip(actual, batch, strict=True)
                ),
                "historical prediction mismatch",
            )
        previous = event
    require(
        denied == {x[0] for x in db.db.execute("SELECT version FROM denied")}, "withdrawal changed"
    )
    require(all(1 <= r["epoch"] <= len(history) for r in receipts), "unknown receipt epoch")
    exposed = {
        r["attempt"] for r in receipts if history[r["epoch"] - 1]["bundle"]["version"] in denied
    }
    require(
        exposed == {x[0] for x in db.db.execute("SELECT attempt FROM remedy")}, "remedies changed"
    )
    return dict(
        status="verified",
        epochs=len(history),
        receipts=len(receipts),
        remedies=len(exposed),
        active=history[-1]["bundle"]["artifact"],
        approval=history[-1]["approval"],
        observed_digest=digest(receipts),
    )
