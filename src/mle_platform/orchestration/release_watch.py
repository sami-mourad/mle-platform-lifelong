"""One local target. A missed upgrade deadline requests review but cannot approve a release."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, instant, require
from mle_platform.projects.edge_sign.authority import validate_operator_transition

from .cycles import ROOT, SOURCE, TEMPORAL, now, read, write

MODEL = "edge-sign"
DATASET = "bitcoin-alpha"
MODES = ("alongside", "focused", "off")
FILE = "release-watch.json"


def state(home: Path) -> Record:
    row = read(home / FILE)
    require(
        row["model"] == MODEL
        and row["dataset"] == DATASET
        and row["mode"] in MODES
        and type(row["days"]) is int
        and 1 <= row["days"] <= 3650,
        "unknown watch scope",
    )
    return row


def focused(home: Path) -> bool:
    return (home / FILE).exists() and state(home)["mode"] == "focused"


@contextmanager
def locked(home: Path) -> Iterator[None]:
    with (home / "watch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _validate(row: Record) -> None:
    require(
        row["dataset"] == DATASET
        and type(row["epoch"]) is int
        and row["epoch"] > 0
        and type(row["rows"]) is int
        and row["rows"] > 0
        and all(
            isinstance(row[k], str) and re.fullmatch("[0-9a-f]{64}", row[k])
            for k in ("contract", "content", "training")
        ),
        "invalid training revision",
    )


def snapshot(cutoff: int) -> Record:
    """Rebuild the descriptor from the pinned source. Never trust a caller-supplied digest."""
    import sys

    script = """import json, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from temporal_reference.training import signed_revision
print(json.dumps(signed_revision(Path(sys.argv[2]), int(sys.argv[3]))))
"""
    raw = subprocess.check_output(
        [sys.executable, "-ISB", "-c", script, str(TEMPORAL / "src"), str(SOURCE), str(cutoff)],
        timeout=60,
    )
    value: Record = json.loads(raw)
    _validate(value)
    return value


def bind_owner(home: Path, row: Record, *, claim: bool = False) -> None:
    """One local watch controls one continuing registry, even with multiple CLI callers."""
    directory = Path(row["authority"])
    marker = directory / "watch-owner.json"
    identity = digest([str(home.resolve()), row["enrolled"], MODEL, DATASET])
    with (directory / "watch-owner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if claim and not marker.exists():
            write(marker, dict(owner=identity))
        require(
            marker.is_file() and not marker.is_symlink() and read(marker) == dict(owner=identity),
            "authority belongs to another watch",
        )


def configure(
    home: Path,
    at: str,
    *,
    days: int,
    mode: str,
    initial: Record | None = None,
    authority: Path | None = None,
) -> Record:
    require(type(days) is int and 1 <= days <= 3650 and mode in MODES, "invalid interval or mode")
    with locked(home):
        if (home / FILE).exists():
            row = state(home)
            require(instant(at) >= instant(row["high_water"]), "clock regressed")
        else:
            if initial is None:
                raise ValueError("initial training revision required")
            _validate(initial)
            row = dict(
                model=MODEL,
                dataset=DATASET,
                enrolled=at,
                last_upgrade=None,
                available=initial,
                trained=initial,
                seen=[initial["content"]],
                revisions=[initial],
                reviews={},
                candidates={},
                authority=None,
                generation=0,
                approval=None,
            )
        if authority is not None:
            path = str(authority.resolve(strict=True))
            require(row["authority"] in (None, path), "already bound to another release history")
            row["authority"] = path
            _refresh(row, at)
            definition = Path(path) / "state.json"
            row["continuing"] = definition.is_file() and read(definition).get("track") == "watch/v1"
            if row["continuing"]:
                require(row["generation"] > 0, "confirm the bootstrap before binding")
                bind_owner(home, row, claim=True)
        row.update(days=days, mode=mode, high_water=at)
        row.pop("observation", None)
        write(home / FILE, row)
        return describe(row, at)


def offer(home: Path, revision: Record, at: str) -> Record:
    _validate(revision)
    with locked(home):
        row = state(home)
        previous = row.get("latest_offer") or row["available"]
        require(instant(at) >= instant(row["high_water"]), "clock regressed")
        require(revision["contract"] == previous["contract"], "incompatible training contract")
        if previous != revision:
            require(revision["epoch"] > previous["epoch"], "stale or conflicting revision")
            row["latest_offer"] = revision
            if row["available"]["content"] != revision["content"]:
                row["available"] = revision
                row["revisions"].append(revision)
        row["high_water"] = at
        row.pop("observation", None)
        write(home / FILE, row)
        return describe(row, at)


def _refresh(row: Record, at: str, *, pending: str | None = None) -> None:
    """Only a confirmed operator publication can reset the clock. Enrollment is the fallback."""
    if not row["authority"]:
        return
    path = Path(row["authority"]) / "authority.db"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        events = db.execute(
            "SELECT r.epoch,r.approval,r.event,r.mirror,c.confirmed FROM release r "
            "LEFT JOIN release_clock c USING(epoch) ORDER BY r.epoch"
        ).fetchall()
    if pending is not None:
        require(
            len(events) == row["generation"] + 1
            and events[-1][1] == pending
            and events[-1][3:] == (0, None),
            "pending publication changed",
        )
        events.pop()
    require(len(events) >= row["generation"], "release history truncated")
    previous = incumbent = prior_time = clock = upgrade = last_upgrade = None
    observed = instant(at)
    versions = {r["training"]: r for r in row["revisions"]}
    for expected, (epoch, approval, raw, mirror, confirmed) in enumerate(events, 1):
        event = json.loads(raw)
        require(
            epoch == expected
            and event["parent"] == epoch - 1
            and digest(event) == approval
            and event["previous"] == previous,
            "broken operator release chain",
        )
        previous = approval
        require(event["owner"] == "operator", "scripted history is not a release clock")
        bundle = event["bundle"]
        evidence = event["evidence"]
        require(mirror == 1 and confirmed, "unconfirmed release")
        stamp = instant(confirmed)
        require(
            instant(event["issued"]) <= stamp <= observed
            and (prior_time is None or prior_time <= stamp),
            "invalid operator confirmation time",
        )
        prior_time = stamp
        validate_operator_transition(event, incumbent)
        incumbent = bundle
        require(
            bundle["contract"]["target"] == "negative_rating"
            and bundle["contract"]["schema"] == "edge_sign_v1"
            and evidence["bundle"] == digest(bundle)
            and evidence["decision"] == "RECOMMEND",
            "incompatible release",
        )
        require(bundle["training"] in versions, "release refers to an unknown training snapshot")
        # Confirmation happens after approval, so the event hash alone cannot bind its time.
        clock = digest([clock, approval, confirmed])
        if evidence["kind"] == "promotion":
            upgrade, last_upgrade = approval, confirmed
        if epoch == row["generation"]:
            require(
                row["approval"] == approval
                and row.get("upgrade") == upgrade
                and row["last_upgrade"] == last_upgrade
                and row.get("clock_digest") == clock,
                "operator release history changed",
            )
        if epoch > row["generation"] and evidence["kind"] == "promotion":
            version = versions[bundle["training"]]
            if version["content"] not in row["seen"]:
                row["seen"].append(version["content"])
            if version["epoch"] > row["trained"]["epoch"]:
                row["trained"] = version
    row.update(
        generation=len(events),
        approval=previous,
        clock_digest=clock,
        upgrade=upgrade,
        last_upgrade=last_upgrade,
    )


def describe(row: Record, at: str) -> Record:
    """The timer key is stable across wakes, data offers, rollback and configuration edits."""
    anchor = row["last_upgrade"] or row["enrolled"]
    due = instant(anchor) + timedelta(days=row["days"])
    selected = row["available"]
    key = digest([row["dataset"], row["model"], row.get("upgrade"), row["enrolled"]])
    intent = digest([key, row["approval"], selected])
    staged = row["candidates"].get(selected["content"], {})
    parents = {intent}
    if staged and row["generation"] == 1:
        # An unbound candidate may be evaluated against the initial bootstrap only.
        parents.add(digest([key, None, selected]))
    newer = selected["epoch"] > row["trained"]["epoch"] and selected["content"] not in row["seen"]
    if instant(at) < instant(row["high_water"]):
        action = "clock-regressed"
    elif row["mode"] == "off":
        action = "off"
    elif instant(at) < due:
        action = "waiting"
    elif (
        row["trained"] == selected
        and staged.get("review") == key
        and staged.get("intent") in parents
    ):
        action = "awaiting-review"
    elif newer:
        action = "stage-candidate"
    else:
        action = "request-new-data"
    retry = row.get("retries", {}).get(intent, "initial")
    blocked = row.get("blocked") == intent
    if blocked and action == "stage-candidate":
        action = "failed-review"
    comparison = None
    if action == "awaiting-review":
        comparison = row["candidates"][selected["content"]].get("comparison")
        if (
            comparison
            and comparison["status"] == "awaiting operator"
            and instant(at) >= instant(comparison["issued"]) + timedelta(hours=1)
        ):
            comparison = dict(comparison, status="expired", approval=None)
        if comparison and comparison["status"] == "comparison failed":
            action = "failed-review"
    return dict(
        model=row["model"],
        dataset=row["dataset"],
        mode=row["mode"],
        days=row["days"],
        last_upgrade=row["last_upgrade"],
        anchor=anchor,
        anchor_source="operator-promotion" if row["last_upgrade"] else "enrollment",
        due=due.isoformat(),
        observed=at,
        action=action,
        review=key,
        review_requested=key in row["reviews"],
        training=selected,
        latest_offered_cutoff=(row.get("latest_offer") or selected)["epoch"],
        newer_training_data=newer,
        intent=intent,
        retry=retry,
        failed_run=row.get("failed_run") if blocked else None,
        staged_candidates=len(row["candidates"]),
        comparison=comparison,
    )


def _evaluate(home: Path, at: str) -> Record:
    row = state(home)
    if instant(at) >= instant(row["high_water"]) and row["mode"] != "off":
        _refresh(row, at)
    report = describe(row, at)
    if (home / "paused").exists():
        report["action"] = "paused"
    if report["action"] in {"stage-candidate", "request-new-data", "awaiting-review"}:
        row["reviews"].setdefault(
            report["review"],
            dict(
                requested=at,
                due=report["due"],
                model=MODEL,
                dataset=DATASET,
                approval=row["approval"],
                training=row["available"],
                reason="No operator upgrade within interval",
                authority="manual",
            ),
        )
        report["review_requested"] = True
    if instant(at) >= instant(row["high_water"]):
        row["high_water"] = at
    row["observation"] = report
    write(home / FILE, row)
    return report


def hold(home: Path, key: str, *, failure: str = "", retry: str = "initial") -> None:
    with locked(home):
        row = state(home)
        current = row.get("observation", {})
        if (
            current.get("intent") == key
            and current.get("retry") == retry
            and current.get("action") == "stage-candidate"
        ):
            row.update(blocked=key, failed_run=failure)
            current.update(action="failed-review", failed_run=failure)
            write(home / FILE, row)


def reopen(home: Path, failure: str, at: str) -> Record:
    """Acknowledge this failed run once. Keep the original intent and sealed result."""
    with locked(home):
        current = _evaluate(home, at)
        require(
            current["action"] == "failed-review" and failure and current["failed_run"] == failure,
            "refit hold changed",
        )
        row = state(home)
        key = row.pop("blocked")
        row.pop("failed_run")
        row.setdefault("retries", {})[key] = failure
        row.setdefault("acknowledgements", []).append(dict(intent=key, failure=failure, at=at))
        row.pop("observation")
        write(home / FILE, row)
        return describe(row, at)


def tick(home: Path, at: str) -> Record:
    with locked(home):
        return _evaluate(home, at)


def fit(folder: Path, python: Path, revision: Record) -> Record:
    """Run one isolated candidate fit. A retry can recover an already sealed result."""
    from .execute import command_env

    marker = folder / "staged.json"
    if not marker.exists():
        folder.mkdir(exist_ok=True, parents=True)
        target = folder / ("attempt-" + os.urandom(8).hex())
        target.mkdir()
        env = command_env(target, os.urandom(16).hex())
        env["BENTOML_HOME"] = str(target / "bento")
        write(target / "requested.json", revision)
        with (target / "fit.log").open("wb") as log:
            subprocess.run(
                [
                    str(python),
                    "-B",
                    "-m",
                    "mle_platform.projects.edge_sign.refit",
                    str(SOURCE),
                    str(target),
                ],
                env=env,
                cwd=ROOT,
                check=True,
                timeout=300,
                stdout=log,
                stderr=log,
            )
        result = read(target / "candidate.json")
        write(marker, dict(attempt=target.name, result=digest(result)))
    receipt = read(marker)
    require(re.fullmatch("attempt-[0-9a-f]{16}", receipt["attempt"]), "invalid attempt")
    result = read(folder / receipt["attempt"] / "candidate.json")
    require(
        receipt["result"] == digest(result)
        and result["revision"] == revision
        and result["bundle"]["training"] == revision["training"]
        and result["alias"] is None,
        "candidate mismatch",
    )
    return result


def stage(home: Path, python: Path, intent: str, at: str) -> Record:
    with locked(home):
        report = _evaluate(home, at)
        require(
            report["intent"] == intent and report["action"] == "stage-candidate", "stale request"
        )
    # A per-intent lock permits pause and snapshot publication while training is in flight.
    folder = home / "candidates" / intent
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "fit.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with locked(home):
            active = _evaluate(home, now())
            require(
                active["intent"] == intent and active["action"] == "stage-candidate",
                "stale request",
            )
        result = fit(folder, python, report["training"])
        with locked(home):
            done = now()
            latest = _evaluate(home, done)
            require(
                latest["intent"] == intent and latest["action"] == "stage-candidate",
                "stale result, candidate isolated",
            )
            row = state(home)
            revision = row["available"]
            row["seen"].append(revision["content"])
            row["trained"] = revision
            row["candidates"][revision["content"]] = dict(
                intent=intent, receipt=digest(result), review=report["review"], completed=done
            )
            row["observation"] = describe(row, done)
            write(home / FILE, row)
            return row["observation"]


def pending_comparison(row: Record) -> str | None:
    """An offer is eligible for one automatic comparison, never a vote."""
    observation = row.get("observation", {})
    if (
        not row["authority"]
        or not row.get("continuing")
        or not row["generation"]
        or observation.get("action") != "awaiting-review"
    ):
        return None
    entry = row["candidates"][row["available"]["content"]]
    if entry.get("comparison"):
        return None
    return str(entry["intent"])


def compare(home: Path, python: Path, expected: str) -> None:
    """Run the SDK adapter with a fixed command. No vote is accepted from Dagster tags."""
    from .execute import command_env

    row = state(home)
    require(
        pending_comparison(row) == expected and re.fullmatch("[0-9a-f]{64}", expected),
        "superseded comparison",
    )
    directory = home / "candidates" / expected
    with (directory / "compare.log").open("ab") as log:
        subprocess.run(
            [
                str(python),
                "-B",
                str(ROOT / "run_real.py"),
                "handoff",
                "--output",
                row["authority"],
                "--watch-home",
                str(home),
                "--expected-intent",
                expected,
            ],
            env=command_env(directory, os.urandom(16).hex()),
            cwd=ROOT,
            stdout=log,
            stderr=log,
            check=True,
            timeout=240,
        )


def comparison_failed(home: Path, key: str) -> None:
    with locked(home):
        row = state(home)
        if pending_comparison(row) == key:
            row["candidates"][row["available"]["content"]]["comparison"] = dict(
                status="comparison failed"
            )
            row["observation"] = describe(row, now())
            write(home / FILE, row)
