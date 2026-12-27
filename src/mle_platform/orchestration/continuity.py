"""Read only the local instance's sensor ticks. Never export log lines, error details or accounts."""

from __future__ import annotations

import json
import re
import sqlite3
from bisect import bisect_left
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, instant, require

from .cycles import now, read, stamp, write
from .execute import audit
from .qualification import health

# Same tolerance as the live sensor health probe. Correlation windows, not an uptime SLA.
WINDOW = timedelta(seconds=180)
TASK_TOLERANCE = timedelta(seconds=5)


def _windows_time(text: str) -> datetime:
    # Round-trip Windows event fields often contain seven subsecond digits.
    value = datetime.fromisoformat(text)
    require(value.tzinfo is not None, "ambiguous Windows timestamp")
    return value.astimezone(UTC)


def _healthy(tick: Record) -> bool:
    return tick["state"] == "SUCCESS" or (
        tick["state"] == "SKIPPED" and tick.get("reason") in {"settled", "in-progress", "focused"}
    )


def read_ticks(path: Path) -> list[Record]:
    # This is the pinned local Dagster SQLite layout. Never create or migrate a missing instance.
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        rows = db.execute(
            "SELECT timestamp,status,tick_body FROM job_ticks "
            "WHERE json_extract(tick_body, '$.job_name') = 'daily_wake' "
            "ORDER BY id DESC LIMIT 5000"
        ).fetchall()
    result = []
    for at, state, raw in reversed(rows):
        tick = json.loads(raw)
        timestamp = datetime.fromisoformat(at)
        utc = (
            timestamp.replace(tzinfo=UTC) if timestamp.tzinfo is None else timestamp.astimezone(UTC)
        ).isoformat()
        error = tick.get("error")
        result.append(
            dict(
                at=utc,
                state=state,
                reason=tick.get("skip_reason"),
                runs=tick["run_ids"],
                error=error.get("cls_name") if error else None,
            )
        )
    return result


def transitions(ticks: list[Record], power: Record) -> list[Record]:
    """Report first sensor observation after each Windows resume without assuming causality."""
    pairs = []
    entered = {}
    available = sorted(instant(t["at"]) for t in ticks if _healthy(t))
    # .NET's round-trip UTC format has seven subsecond digits. Convert to Python precision.
    normalized = []
    for raw in power.get("powerEvents", []):
        at = _windows_time(raw["at"])
        normalized.append(dict(event=raw["event"], at=at.astimezone(UTC).isoformat()))
    for event in sorted(normalized, key=lambda r: instant(r["at"])):
        key = event["event"]
        if key in (42, 506):
            entered[key] = event["at"]
            continue
        prior = {107: 42, 507: 506}.get(key)
        if prior is None or prior not in entered:
            continue
        start = entered.pop(prior)
        moment = instant(event["at"])
        before = bool(available and available[0] <= instant(start))
        index = bisect_left(available, moment)
        after = available[index] if index < len(available) else None
        pairs.append(
            dict(
                events=[prior, key],
                source="kernel markers only",
                entered=start,
                resumed=event["at"],
                before=before,
                next_healthy_observation=after.isoformat() if after else None,
                elapsed_to_observation_seconds=round((after - moment).total_seconds(), 3)
                if after
                else None,
            )
        )
    return pairs


def wake_cycles(ticks: list[Record], power: Record, kernel: list[Record]) -> list[Record]:
    """Anchor on explicit SleepTime and WakeTime. A kernel marker can precede actual wake."""
    intervals = sorted(
        (_windows_time(cycle["entered"]), _windows_time(cycle["resumed"]))
        for cycle in power.get("wakeCycles", [])
    )
    times = sorted(instant(t["at"]) for t in ticks if _healthy(t))
    # Modern standby can precede hibernation. Keep its start separate from SleepTime.
    standby = sorted(
        (instant(row["entered"]), instant(row["resumed"]))
        for row in kernel
        if row["events"] == [506, 507]
    )
    failures = [instant(t["at"]) for t in ticks if t["state"] == "FAILURE"]
    results = []
    for i, (start, end) in enumerate(intervals):
        if end <= start:
            continue
        edge = start
        for left, right in reversed(standby):
            # Join only overlapping or adjacent markers, never invent an awake interval.
            if left < edge and abs(edge - right) <= timedelta(seconds=1):
                edge = left
        before = max((t for t in times if t <= edge), default=None)
        next_sleep = intervals[i + 1][0] if i + 1 < len(intervals) else None
        after = next((t for t in times if t >= end and (not next_sleep or t < next_sleep)), None)
        if not before:
            # Ignore power records that could not have been observed by this installation.
            continue
        results.append(
            dict(
                source="Power-Troubleshooter 1",
                entered=start.isoformat(),
                resumed=end.isoformat(),
                standby_or_sleep_start=edge.isoformat(),
                before=before.isoformat(),
                next_healthy_observation=after.isoformat() if after else None,
                elapsed_to_observation_seconds=round((after - end).total_seconds(), 3)
                if after
                else None,
                failures_during_power_span=sum(edge <= at < end for at in failures),
                recovered=bool(after and edge - before <= WINDOW and after - end <= WINDOW),
            )
        )
    return results


def _active_instance(power: Record, launch: datetime) -> int | None:
    """The current task must have the same launch time in both scheduler queries."""
    active = power.get("activeInstance")
    if (
        type(power.get("activeInstances")) is int
        and power["activeInstances"] == 1
        and type(active) is int
        and active > 0
        and power.get("activeLaunch")
        and _windows_time(power["activeLaunch"]) == launch
    ):
        return active
    return None


def _trigger(power: Record, launch: datetime) -> tuple[str, datetime]:
    # Start (100) and trigger (110 or 119) must refer to the same instance of this task.
    if power.get("manualLaunch") and _windows_time(power["manualLaunch"]) == launch:
        return "manual", launch
    if power.get("schedulerHistory") is not True:
        return "unconfirmed", launch
    nearby = [
        row
        for row in power.get("taskEvents", [])
        if type(row.get("instance")) is int
        and row["instance"] > 0
        and abs(_windows_time(row["at"]) - launch) <= TASK_TOLERANCE
    ]
    if len(nearby) != 2 or len({r["instance"] for r in nearby}) != 1:
        return "unconfirmed", launch
    kinds = {r["event"] for r in nearby}
    if kinds == {100, 119} and nearby[0]["instance"] == _active_instance(power, launch):
        # LastRunTime can be truncated to seconds. Use the matching trigger for ordering.
        at = next(_windows_time(r["at"]) for r in nearby if r["event"] == 119)
        return "logon", at
    return ("manual" if kinds == {100, 110} else "unconfirmed"), launch


def sign_in(ticks: list[Record], power: Record) -> Record:
    """A recent launch is only a correlation until the scheduler identifies its cause."""
    task = power.get("task") or {}
    session = power.get("session") or {}
    logon = _windows_time(power["sessionLogon"]) if power.get("sessionLogon") else None
    launch = _windows_time(task["lastLaunch"]) if task.get("lastLaunch") else None
    started = _windows_time(session["started"]) if session.get("started") else None
    trigger, triggered = _trigger(power, launch) if launch else ("unconfirmed", None)
    after = min(
        (
            instant(t["at"])
            for t in ticks
            if started and instant(t["at"]) >= started and _healthy(t)
        ),
        default=None,
    )
    ready = (
        task.get("registered") is True
        and task.get("currentUser") is True
        and task.get("enabled") is True
        and task.get("triggerEnabled") is True
        and task.get("state") == "Running"
        and task.get("privileges") == "Limited"
        and task.get("trigger") == "MSFT_TaskLogonTrigger"
        and task.get("instances") == "IgnoreNew"
        and session.get("connected") is True
    )
    status = "unconfirmed"
    if trigger == "manual":
        status = "manual"
    elif logon and triggered and started and ready:
        if not (
            timedelta(0) <= triggered - logon <= WINDOW
            and timedelta(0) <= started - triggered <= WINDOW
        ):
            status = "unrelated"
        elif not after:
            status = "pending"
        elif after - started <= WINDOW:
            status = "verified" if trigger == "logon" else "correlated"
    return dict(
        status=status,
        verified=status == "verified",
        trigger=trigger,
        connected_task=ready,
        active_instances=power.get("activeInstances"),
        active_launch_confirmed=bool(launch and _active_instance(power, launch)),
        logon=logon.isoformat() if logon else None,
        launch=launch.isoformat() if launch else None,
        session_started=started.isoformat() if started else None,
        first_healthy_tick=after.isoformat() if after else None,
    )


def _ticks(home: Path) -> list[Record]:
    path = home / "dagster/schedules/schedules.db"
    return read_ticks(path) if path.is_file() else []


def startup_receipt(home: Path, power: Record) -> Record:
    """Keep just the inputs required to replay one launch verdict after log rotation."""
    fields = (
        "activeInstance",
        "activeInstances",
        "activeLaunch",
        "manualLaunch",
        "sessionLogon",
        "schedulerHistory",
    )
    evidence = {k: power.get(k) for k in fields}
    task = power.get("task") or {}
    evidence["task"] = {
        k: task.get(k)
        for k in (
            "registered",
            "currentUser",
            "enabled",
            "triggerEnabled",
            "state",
            "privileges",
            "trigger",
            "instances",
            "lastLaunch",
        )
    }
    session = power.get("session") or {}
    evidence["session"] = {k: session.get(k) for k in ("connected", "started")}
    launch = _windows_time(task["lastLaunch"]) if task.get("lastLaunch") else None
    evidence["taskEvents"] = [
        {k: row[k] for k in ("event", "at", "instance")}
        for row in power.get("taskEvents", [])
        if launch and abs(_windows_time(row["at"]) - launch) <= TASK_TOLERANCE
    ]
    ticks = _ticks(home)
    event = sign_in(ticks, evidence)
    witness = [
        {k: t.get(k) for k in ("at", "state", "reason")}
        for t in ticks
        if event["first_healthy_tick"] == instant(t["at"]).isoformat() and _healthy(t)
    ][:1]
    result = dict(
        observed=now(),
        sign_in=event,
        scheduler_history_enabled=evidence["schedulerHistory"],
        evidence=evidence,
        witness=witness,
    )
    return dict(result, checksum=digest(result))


def _settled(row: Record, event: Record) -> Record:
    """Replay the recorded checks after Dagster or Windows history rotates."""
    from mle_platform.loop.versioned_s3 import SCHEMA

    evidence = row["settlement"]
    checked = evidence["checked"]
    daily = evidence["daily"]
    storage = evidence.get("qualification") or daily
    require(
        event["verified"]
        and instant(row["observed"]) <= instant(checked)
        and daily["status"] == storage["status"] == "verified"
        and daily["day"] == storage["day"]
        and storage["storage_profile"] == SCHEMA
        and all(re.fullmatch("[0-9a-f]{64}", r["result"]) for r in (daily, storage))
        and (
            storage is daily
            or (daily["run"] != storage["run"] and re.fullmatch("[0-9a-f]{64}", evidence["proof"]))
        ),
        "invalid startup settlement",
    )
    history = dict(
        sign_in=event,
        scheduler_history_enabled=row["scheduler_history_enabled"],
        audit=daily,
        scheduled=evidence["scheduled"],
        completed=evidence["completed"],
        events=evidence["events"],
    )
    info = dict(session=row["evidence"]["session"], wake=evidence["wake"], watch=evidence["watch"])
    report = after_logon(history, info, checked)
    require(report["verified"], "startup settlement failed replay")
    return dict(
        checked=checked,
        day=daily["day"],
        run=daily["run"],
        result=daily["result"],
        storage=storage["storage_profile"],
        daily_digest=digest(daily),
        qualification_digest=digest([evidence.get("qualification"), evidence.get("proof")]),
        day_progress=report["day_progress"],
        watch_after_launch=report["watch_after_launch"],
        verified=True,
    )


def startup_record(path: Path) -> Record:
    require(
        not path.is_symlink() and re.fullmatch("[0-9a-f]{64}", path.stem),
        "invalid startup receipt path",
    )
    row = read(path)
    if "checksum" not in row:
        require("settlement" not in row, "unsealed startup settlement")
        return dict(observed=row["observed"], status="legacy-unverified")
    checksum = row.pop("checksum")
    require(digest(row) == checksum, "startup receipt changed")
    event = sign_in(row["witness"], row["evidence"])
    require(
        row["sign_in"] == event
        and path.stem == digest([event["launch"], event["session_started"]])
        and row["scheduler_history_enabled"] == row["evidence"]["schedulerHistory"]
        and (
            not event["first_healthy_tick"]
            or instant(event["first_healthy_tick"]) <= instant(row["observed"])
        ),
        "inconsistent startup receipt",
    )
    return dict(
        observed=row["observed"],
        status=event["status"],
        sign_in=event,
        scheduler_history_enabled=row["scheduler_history_enabled"],
        settlement=_settled(row, event) if "settlement" in row else None,
    )


def seal_settlement(path: Path, history: Record, info: Record, report: Record, at: str) -> None:
    """Only the lock-holding session can extend its launch evidence with a verified day."""
    existing = startup_record(path)
    require(
        existing["status"] == report["status"] == "verified"
        and existing["sign_in"] == history["sign_in"]
        and report["daily"] == history["audit"]
        and info["session"]["connected"] is True
        and instant(info["session"]["started"]) == instant(existing["sign_in"]["session_started"]),
        "daily audit belongs to another startup",
    )
    if existing["settlement"] is not None:
        return
    row = read(path)
    require(row.pop("checksum") == digest(row), "startup receipt changed")
    wake = info["wake"]
    watch = info.get("watch") or {}
    observation = watch.get("observation") or {}
    row["settlement"] = dict(
        checked=at,
        daily=report["daily"],
        qualification=report.get("check"),
        proof=report.get("proof"),
        scheduled=history["scheduled"],
        completed=history["completed"],
        events=history["events"],
        wake={k: wake[k] for k in ("day", "observed", "reason")},
        watch=dict(
            enabled=watch.get("enabled", False),
            observation={k: observation.get(k) for k in ("observed", "action")},
        ),
    )
    _settled(row, existing["sign_in"])
    write(path, dict(row, checksum=digest(row)))


def startup_records(home: Path) -> Record:
    """Verify local receipts without assuming an old record describes the current session."""
    records = [startup_record(path) for path in (home / "startups").glob("*.json")]
    return dict(
        scope="Historical launch checks. A verified launch can still be awaiting daily settlement.",
        records=sorted(records, key=lambda r: instant(r["observed"]), reverse=True),
    )


def windows_acceptance(home: Path, live: Record) -> Record:
    """Join the holder's sealed record to an independent check of the same live launch."""
    current = live["after_logon"]
    event = current["sign_in"]
    key = digest([event["launch"], event["session_started"]])
    path = home / "startups" / (key + ".json")
    receipt = startup_record(path) if path.exists() else {}
    settlement = receipt.get("settlement")
    same_day = settlement["day"] == live["daily"]["day"] if settlement else None
    reason = None
    if not event["verified"]:
        reason = "launch-" + event["status"]
    elif live["status"] != "verified" or not current["verified"]:
        reason = "live-check-incomplete"
    elif not receipt:
        reason = "missing-launch-record"
    elif receipt.get("sign_in") != event:
        reason = "launch-record-mismatch"
    elif not settlement:
        reason = "awaiting-automatic-settlement"
    elif settlement["day"] > live["daily"]["day"] or instant(settlement["checked"]) > instant(
        now()
    ):
        reason = "future-settlement"
    elif same_day and (
        settlement["daily_digest"] != digest(live["daily"])
        or settlement["qualification_digest"] != digest([live.get("check"), live.get("proof")])
        or settlement["watch_after_launch"] != current["watch_after_launch"]
        or settlement["day_progress"] != current["day_progress"]
    ):
        reason = "settlement-mismatch"
    elif not same_day and (
        settlement["run"] == live["daily"]["run"] or settlement["result"] == live["daily"]["result"]
    ):
        reason = "reused-settlement"
    return dict(
        verified=reason is None,
        reason=reason,
        same_day=same_day,
        automatic=receipt or None,
        live=live,
    )


def after_logon(history: Record, info: Record, at: str) -> Record:
    """Join the current login to new observations while keeping already settled days intact."""
    event = history["sign_in"]
    session = info.get("session") or {}
    started = instant(event["session_started"]) if event["session_started"] else None
    wake = info["wake"]
    watch = info.get("watch") or {}
    since_start = (
        started is not None
        and session.get("connected") is True
        and instant(session["started"]) == started
        and started <= instant(wake["observed"]) <= instant(at)
        and health(wake, at)["dispatch_healthy"]
        and wake["reason"] == "settled"
    )
    watch_ok = None
    if watch.get("enabled"):
        observation = watch.get("observation") or {}
        watch_ok = bool(
            started
            and observation.get("observed")
            and started <= instant(observation["observed"]) <= instant(at)
            and instant(at) - instant(observation["observed"]) <= WINDOW
            and observation.get("action")
            in {"waiting", "awaiting-review", "stage-candidate", "request-new-data"}
        )
    same_day = history["audit"]["day"] == wake["day"] == at[:10]
    outcome = "unconfirmed"
    if started and same_day:
        if instant(history["completed"]) < started:
            outcome = "already-settled"
        elif instant(history["scheduled"]) < started:
            outcome = "in-progress-at-launch"
        else:
            outcome = "dispatched-after-launch"
    return dict(
        verified=bool(
            event["verified"]
            and history["scheduler_history_enabled"] is True
            and history["events"].count("reserve") == history["events"].count("settled") == 1
            and history["events"][0] == "reserve"
            and history["events"][-1] == "settled"
            and same_day
            and since_start
            and watch_ok is not False
            and instant(event["first_healthy_tick"]) <= instant(at)
            and instant(history["scheduled"])
            <= instant(history["completed"])
            <= instant(wake["observed"])
        ),
        sign_in=event,
        scheduler_history_enabled=history["scheduler_history_enabled"],
        daily_sensor_after_launch=since_start,
        watch_after_launch=watch_ok,
        day_progress=outcome,
        settlement_events=history["events"],
    )


def _observations(ticks: list[Record], power: Record | None) -> Record:
    markers = transitions(ticks, power) if power else []
    return dict(
        tick_count=len(ticks),
        tick_counts=dict(Counter(t["state"] for t in ticks)),
        first_observation=ticks[0]["at"] if ticks else None,
        last_observation=ticks[-1]["at"] if ticks else None,
        recent_failures=[
            dict(at=t["at"], error=t.get("error")) for t in ticks if t["state"] == "FAILURE"
        ][-10:],
        power_events=[marker for marker in markers if marker["before"]] if power else None,
        wake_cycles=wake_cycles(ticks, power, markers) if power else None,
        sign_in=sign_in(ticks, power) if power else None,
        scheduler_history_enabled=power.get("schedulerHistory") if power else None,
        scope="Last 5000 daily Dagster ticks. A healthy sensor observation alone cannot verify a completed job.",
    )


def observe(home: Path, power: Record) -> Record:
    """Allow sign-in diagnostics even before the first daily settlement."""
    return _observations(_ticks(home), power)


def inspect(home: Path, power: Record | None = None) -> Record:
    current = audit(home)
    day = current["day"]
    ticks = read_ticks(home / "dagster/schedules/schedules.db")
    latest = read(home / "latest.json")
    require(latest["run_id"] == current["run"], "daily pointer changed during audit")
    linked = [r for r in ticks if current["run"] in r["runs"]]
    require(
        len(linked) == 1 and linked[0]["state"] == "SUCCESS", "no unique matching Dagster dispatch"
    )
    folder = home / "cycles" / day
    with closing(
        sqlite3.connect((folder / "budget.db").absolute().as_uri() + "?mode=ro", uri=True)
    ) as db:
        events = [
            row[0]
            for row in db.execute(
                "select detail from events where id=? order by rowid", (stamp(day).key,)
            )
        ]
    require(events.count("reserve") == events.count("settled") == 1, "ambiguous daily settlement")
    days = sorted(
        f for f in (home / "cycles").iterdir() if f.is_dir() and (f / "result.json").is_file()
    )
    previous = None
    if len(days) > 1 and days[-1] == folder:
        parent = read(days[-2] / "result.json")
        if parent["index"] == latest["index"] - 1:
            require(digest(parent) == latest["parent"], "prior daily result changed")
            previous = dict(day=parent["day"], index=parent["index"], digest=latest["parent"])
    return dict(
        audit=current,
        prior=previous,
        scheduled=linked[0]["at"],
        due=latest["due"],
        observed=latest["observed"],
        started=latest["started"],
        completed=latest["completed"],
        index=latest["index"],
        events=events,
        health=health(read(home / "wake.json"), now()),
        **_observations(ticks, power),
    )
