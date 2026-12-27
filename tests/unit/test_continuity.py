"""Synthetic Windows metadata only. Neither Windows nor Dagster is required here."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mle_platform.loop.evidence import Record, digest
from mle_platform.orchestration.continuity import (
    after_logon,
    observe,
    read_ticks,
    sign_in,
    startup_receipt,
    startup_records,
    transitions,
    wake_cycles,
)


def at(clock: str) -> str:
    return f"2026-12-27T{clock}Z"


def tick(clock: str, reason: str = "settled") -> Record:
    return dict(at=at(clock), state="SKIPPED", reason=reason)


@pytest.fixture
def windows() -> Record:
    return dict(
        sessionLogon=at("08:00:00.5000000"),
        task=dict(
            registered=True,
            enabled=True,
            triggerEnabled=True,
            currentUser=True,
            state="Running",
            privileges="Limited",
            trigger="MSFT_TaskLogonTrigger",
            instances="IgnoreNew",
            lastLaunch=at("08:00:02"),
        ),
        session=dict(started=at("08:00:05"), connected=True),
        schedulerHistory=True,
        activeInstances=1,
        activeInstance=1,
        activeLaunch=at("08:00:02"),
        taskEvents=[
            dict(event=119, instance=1, at=at("08:00:02.1000000")),
            dict(event=100, instance=1, at=at("08:00:02.4000000")),
        ],
    )


def test_verified_logon_needs_the_task_instance_and_healthy_tick(windows: Record) -> None:
    ticks = [tick("08:00:02"), tick("08:00:22", "waiting-for-prerequisites")]
    assert sign_in(ticks, windows)["status"] == "pending"
    ticks.append(tick("08:01:06"))
    outcome = sign_in(ticks, windows)
    assert outcome["verified"] and outcome["trigger"] == "logon"
    assert outcome["first_healthy_tick"] == "2026-12-27T08:01:06+00:00"
    windows["session"]["connected"] = False
    assert not sign_in(ticks, windows)["verified"]


@pytest.mark.parametrize(
    "reason",
    ["paused", "clock-regressed", "review-required", "waiting-for-prerequisites", "unexpected"],
)
def test_blocked_skip_is_not_healthy(windows: Record, reason: str) -> None:
    result = sign_in([tick("08:00:45", reason)], windows)
    assert result["first_healthy_tick"] is None and result["verified"] is False


@pytest.mark.parametrize(
    "cause",
    ["manual", "different_instance", "ambiguous", "unavailable", "delayed", "clock", "operator"],
)
def test_running_task_alone_does_not_verify_a_logon(windows: Record, cause: str) -> None:
    expected = "correlated"
    if cause == "manual":
        windows["taskEvents"][0]["event"] = 110
        expected = "manual"
    elif cause == "different_instance":
        windows["taskEvents"][0]["instance"] = 2
    elif cause == "ambiguous":
        windows["taskEvents"].append(dict(event=110, instance=2, at=at("08:00:02")))
    elif cause == "unavailable":
        windows["schedulerHistory"] = False
    elif cause == "delayed":
        windows["sessionLogon"] = at("07:00:00")
        expected = "unrelated"
    elif cause == "clock":
        windows["session"]["started"] = at("07:59:59")
        expected = "unrelated"
    else:
        windows["manualLaunch"] = windows["task"]["lastLaunch"]
        expected = "manual"
    outcome = sign_in([tick("08:00:45")], windows)
    assert outcome["status"] == expected and outcome["verified"] is False


def test_exact_wake_overrides_early_kernel_marker() -> None:
    # A single Windows sleep can span a Modern Standby boundary and a hibernation.
    power = dict(
        powerEvents=[
            dict(event=506, at=at("01:03:23")),
            dict(event=507, at=at("08:06:36.5001058")),
            dict(event=42, at=at("08:06:41")),
            dict(event=107, at=at("08:06:45")),
        ],
        wakeCycles=[dict(entered=at("08:06:36.4991075"), resumed=at("08:47:03.8288417"))],
    )
    ticks = [
        tick("01:02:54"),
        dict(at=at("08:06:37"), state="FAILURE"),
        tick("08:47:03.553980"),
        tick("08:48:03.609757"),
    ]
    kernel = transitions(ticks, power)
    result = wake_cycles(ticks, power, kernel)[0]
    assert result["recovered"] is True
    assert result["failures_during_power_span"] == 1
    assert result["elapsed_to_observation_seconds"] == 59.781
    assert not wake_cycles(ticks[:-1], power, kernel)[0]["recovered"]
    assert not wake_cycles(ticks, power, [])[0]["recovered"]


def test_resleep_cannot_be_counted_as_a_successful_first_resume() -> None:
    power = dict(
        wakeCycles=[
            dict(entered=at("00:00:05"), resumed=at("00:00:30")),
            dict(entered=at("00:00:32"), resumed=at("00:00:45")),
        ]
    )
    results = wake_cycles([tick("00:00:01"), tick("00:00:55")], power, [])
    assert not results[0]["recovered"] and results[0]["next_healthy_observation"] is None
    assert results[1]["recovered"]


def test_no_data_no_success_or_implicit_db_creation(tmp_path: Path, windows: Record) -> None:
    result = observe(tmp_path, windows)
    assert result["tick_count"] == 0 and not result["sign_in"]["verified"]
    assert not list(tmp_path.iterdir())
    windows["sessionLogon"] = "2026-12-27T08:00:00"
    with pytest.raises(ValueError, match="ambiguous Windows"):
        observe(tmp_path, windows)


def test_read_ticks_preserves_offsets_and_filters_unrelated_jobs(
    tmp_path: Path, windows: Record
) -> None:
    path = tmp_path / "dagster/schedules/schedules.db"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE job_ticks (id INTEGER PRIMARY KEY, timestamp, status, tick_body)")
        for job, reason in [
            ("qualification_wake", "settled"),
            ("daily_wake", "paused"),
            ("daily_wake", "settled"),
        ]:
            db.execute(
                "INSERT INTO job_ticks (timestamp,status,tick_body) VALUES (?,?,?)",
                (
                    "2026-12-27 09:00:12+01:00",
                    "SKIPPED",
                    json.dumps(
                        dict(job_name=job, skip_reason=reason, run_ids=[], log_key="private")
                    ),
                ),
            )
        db.commit()
    ticks = read_ticks(path)
    assert len(ticks) == 2 and ticks[0]["at"] == "2026-12-27T08:00:12+00:00"
    result = observe(tmp_path, windows)
    assert result["sign_in"]["verified"] and "private" not in json.dumps(result)


def test_startup_receipt_survives_retry_without_false_trigger(
    tmp_path: Path, windows: Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib.util import module_from_spec, spec_from_file_location

    spec = spec_from_file_location("operations", Path(__file__).parents[2] / "operations.py")
    assert spec and spec.loader
    ops = module_from_spec(spec)
    spec.loader.exec_module(ops)
    monkeypatch.setattr(ops, "HOME", tmp_path)
    monkeypatch.setattr(ops, "power_events", lambda: windows)
    windows.update(schedulerHistory=False, taskEvents=[])
    assert not ops.capture_startup()
    (receipt,) = (tmp_path / "startups").glob("*.json")
    assert json.loads(receipt.read_text())["sign_in"]["status"] == "pending"
    monkeypatch.setattr(
        "mle_platform.orchestration.continuity.read_ticks", lambda _: [tick("08:01:35")]
    )
    path = tmp_path / "dagster/schedules/schedules.db"
    path.parent.mkdir(parents=True)
    path.touch()
    assert ops.capture_startup()
    evidence = json.loads(receipt.read_text())["sign_in"]
    assert evidence["status"] == "correlated" and not evidence["verified"]
    assert list((tmp_path / "startups").glob("*.json")) == [receipt]


@pytest.mark.parametrize(
    "field,bad",
    [
        ("activeInstance", 2),
        ("activeInstance", True),
        ("activeInstance", None),
        ("activeInstances", 0),
        ("activeInstances", 2),
        ("activeInstances", True),
        ("activeLaunch", at("08:00:00")),
        ("activeLaunch", None),
    ],
)
def test_only_live_instance_can_verify_login(windows: Record, field: str, bad: object) -> None:
    windows[field] = bad
    outcome = sign_in([tick("08:00:30")], windows)
    assert not outcome["verified"] and outcome["trigger"] == "unconfirmed"


@pytest.mark.parametrize("field", ["triggerEnabled", "enabled"])
def test_disabled_task_does_not_verify_login(windows: Record, field: str) -> None:
    windows["task"][field] = False
    assert sign_in([tick("08:00:30")], windows)["status"] == "unconfirmed"


def test_receipt_only_replays_original_startup(
    tmp_path: Path, windows: Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mle_platform.orchestration import continuity

    ticks = [tick("08:00:00"), tick("08:00:41")]
    monkeypatch.setattr(continuity, "_ticks", lambda _: ticks)
    monkeypatch.setattr(continuity, "now", lambda: at("08:00:43"))
    windows["task"]["name"] = "private"
    windows["session"]["pid"] = 999876
    windows["taskEvents"][1]["session"] = "private"
    ticks[-1]["details"] = "private"
    result = startup_receipt(tmp_path, windows)
    assert result["sign_in"]["verified"]
    assert "private" not in json.dumps(result) and "999876" not in json.dumps(result)
    event = result["sign_in"]
    path = tmp_path / "startups" / (digest([event["launch"], event["session_started"]]) + ".json")
    path.parent.mkdir()
    path.write_text(json.dumps(result))
    ticks.clear()
    assert startup_records(tmp_path)["records"][0]["status"] == "verified"
    assert not observe(tmp_path, windows)["sign_in"]["verified"]
    result["evidence"]["activeInstance"] = 2
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError, match="changed"):
        startup_records(tmp_path)
    result.pop("checksum")
    path.write_text(json.dumps(dict(result, checksum=digest(result))))
    with pytest.raises(ValueError, match="inconsistent"):
        startup_records(tmp_path)


@pytest.mark.parametrize(
    "scenario",
    [
        "ok",
        "prelaunch",
        "pending-watch",
        "new-session",
        "old-day",
        "delayed",
        "regressed",
        "manual",
        "no-history",
    ],
)
def test_after_logon_joins_fresh_observations_and_strict_trigger(
    windows: Record, scenario: str
) -> None:
    if scenario == "manual":
        windows["manualLaunch"] = at("08:00:02")
    if scenario == "no-history":
        windows["schedulerHistory"] = False
    history = dict(
        sign_in=sign_in([tick("08:00:20")], windows),
        scheduler_history_enabled=windows["schedulerHistory"],
        audit=dict(day="2026-12-27"),
        scheduled=at("07:53:00"),
        completed=at("07:56:01"),
        events=["reserve", "submitting", "submitted", "settled"],
    )
    info = dict(
        session=windows["session"],
        wake=dict(day="2026-12-27", observed=at("08:00:20"), reason="settled"),
        watch=dict(enabled=True, observation=dict(action="waiting", observed=at("08:00:19"))),
    )
    moment = at("08:01:00")
    if scenario == "prelaunch":
        info["wake"]["observed"] = at("08:00:04")
    if scenario == "pending-watch":
        info["watch"]["observation"]["observed"] = at("08:00:04")
    if scenario == "new-session":
        info["session"]["started"] = at("08:00:06")
    if scenario == "old-day":
        history["audit"]["day"] = "2026-12-26"
    if scenario == "delayed":
        moment = at("08:05:00")
    if scenario == "regressed":
        moment = at("08:00:18")
    report = after_logon(history, info, moment)
    assert report["verified"] is (scenario == "ok")
    if scenario == "ok":
        assert report["day_progress"] == "already-settled"
        history.update(completed=at("08:00:50"))
        assert after_logon(history, info, moment)["day_progress"] == "in-progress-at-launch"
        history.update(scheduled=at("08:00:34"))
        assert after_logon(history, info, moment)["day_progress"] == "dispatched-after-launch"


@pytest.mark.parametrize("scheduler", [True, False])
def test_after_logon_cli_requires_both_health_and_trigger(
    windows: Record,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scheduler: bool,
) -> None:
    import sys

    from mle_platform.loop.versioned_s3 import SCHEMA
    from mle_platform.orchestration import continuity
    from mle_platform.orchestration.cycles import write

    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    import operations

    windows["schedulerHistory"] = scheduler
    windows["task"]["name"] = "private"
    wake = dict(day="2026-12-27", observed=at("08:00:37"), reason="settled")
    info = dict(
        installed=True,
        enabled=True,
        active=True,
        paused=False,
        session=windows["session"],
        wake=wake,
        health=dict(dispatch_healthy=True),
    )
    history = dict(
        sign_in=sign_in([tick("08:00:26")], windows),
        scheduler_history_enabled=scheduler,
        audit=dict(day=wake["day"], storage_profile=SCHEMA),
        scheduled=at("07:50:00"),
        completed=at("07:53:00"),
        events=["reserve", "submitting", "submitted", "settled"],
    )
    monkeypatch.setattr(operations, "HOME", tmp_path)
    monkeypatch.setattr(operations, "CONF", tmp_path / "settings.json")
    write(tmp_path / "wake.json", wake)
    write(tmp_path / "settings.json", dict(sdk=sys.executable))
    monkeypatch.setattr(operations, "now", lambda: at("08:00:39"))
    monkeypatch.setattr(operations, "status", lambda: info)
    monkeypatch.setattr(operations, "prerequisites", lambda *_: [])
    monkeypatch.setattr(operations, "windows", lambda _: windows["task"])
    monkeypatch.setattr(operations, "power_events", lambda _: windows)
    monkeypatch.setattr(operations.os, "umask", lambda _: None)
    monkeypatch.setattr(continuity, "inspect", lambda *_: history)
    monkeypatch.setattr(sys, "argv", ["operations.py", "check", "--after-logon"])
    if scheduler:
        operations.main()
    else:
        with pytest.raises(SystemExit) as exit_info:
            operations.main()
        assert exit_info.value.code == 2
    result = json.loads(capsys.readouterr().out)
    assert "private" not in json.dumps(result)
    assert result["after_logon"]["verified"] is scheduler
    assert result["status"] == ("verified" if scheduler else "unconfirmed")
    assert result["dispatch_healthy"] and result["session_connected"]


@pytest.mark.parametrize("qualified", [True, False])
def test_automatic_settlement_replays_after_rotation(
    tmp_path: Path,
    windows: Record,
    monkeypatch: pytest.MonkeyPatch,
    qualified: bool,
) -> None:
    import sys

    from mle_platform.loop.versioned_s3 import SCHEMA
    from mle_platform.orchestration import continuity
    from mle_platform.orchestration.cycles import write

    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    import operations as ops

    ticks = [tick("08:00:34", "in-progress")]
    wake = dict(observed=at("08:00:34"), day="2026-12-27", reason="in-progress")
    watch = dict(
        enabled=True, sensor_fresh=True, observation=dict(action="waiting", observed=at("08:00:01"))
    )
    info = dict(
        installed=True,
        enabled=True,
        active=True,
        paused=False,
        session=windows["session"],
        wake=wake,
        watch=watch,
        health=dict(dispatch_healthy=True),
    )
    daily = dict(
        day=wake["day"],
        status="verified",
        result=digest("day"),
        run="daily",
        storage_profile="legacy, IAM unverified" if qualified else SCHEMA,
    )
    history = dict(
        sign_in=sign_in(ticks, windows),
        scheduler_history_enabled=True,
        audit=daily,
        scheduled=at("08:00:20"),
        completed=at("08:04:40"),
        events=["reserve", "submitting", "submitted", "settled"],
    )
    monkeypatch.setattr(ops, "HOME", tmp_path)
    monkeypatch.setattr(ops, "CONF", tmp_path / "settings.json")
    write(tmp_path / "settings.json", dict(sdk=sys.executable))
    monkeypatch.setattr(ops, "status", lambda: info)
    monkeypatch.setattr(ops, "windows", lambda _: windows["task"])
    monkeypatch.setattr(ops, "power_events", lambda *_: windows)
    monkeypatch.setattr(ops, "prerequisites", lambda *_: [])
    monkeypatch.setattr(ops, "now", lambda: at("08:05:01"))
    monkeypatch.setattr(continuity, "now", lambda: at("08:00:35"))
    monkeypatch.setattr(continuity, "_ticks", lambda _: ticks)
    monkeypatch.setattr(continuity, "inspect", lambda *_: history)
    path = ops.capture_startup()
    assert path and startup_records(tmp_path)["records"][0]["settlement"] is None
    write(tmp_path / "wake.json", wake)
    assert not ops.complete_startup(path)
    wake.update(reason="settled", observed=at("08:04:50"))
    write(tmp_path / "wake.json", wake)
    if qualified:
        from mle_platform.orchestration import qualification

        validation = dict(daily, storage_profile=SCHEMA, run="other", result=digest("other"))
        write(tmp_path / qualification.REQUEST, dict(day=wake["day"], key=digest("qualification")))
        monkeypatch.setattr(qualification, "workspace", lambda *_: tmp_path / "qualified")
        with pytest.raises(SystemExit, match="incomplete"):
            ops.complete_startup(path)
        write(tmp_path / "qualified/latest.json", {})
        monkeypatch.setattr(
            qualification,
            "verify",
            lambda *_: dict(
                status="verified", daily=daily, check=validation, proof=digest("equivalent")
            ),
        )
    assert not ops.complete_startup(path)
    watch["observation"]["observed"] = at("08:04:55")
    assert ops.complete_startup(path)
    contents = path.read_bytes()
    ticks.clear()
    assert ops.complete_startup(path) and path.read_bytes() == contents
    observed = startup_records(tmp_path)["records"][0]["settlement"]
    assert observed["verified"] and observed["day_progress"] == "dispatched-after-launch"
    assert observed["run"] == "daily" and observed["storage"] == SCHEMA
    for key, value in [
        ("events", history["events"] + ["settled"]),
        ("checked", at("08:00:21")),
        ("wake", dict(wake, reason="paused")),
        ("watch", dict(enabled=True, observation=dict(action="waiting", observed=at("08:00:01")))),
    ]:
        row = json.loads(contents)
        row.pop("checksum")
        row["settlement"][key] = value
        write(path, dict(row, checksum=digest(row)))
        with pytest.raises(ValueError, match="settlement"):
            startup_records(tmp_path)


def test_manual_launch_cannot_gain_settlement(
    tmp_path: Path, windows: Record, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mle_platform.orchestration import continuity

    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    import operations as ops

    windows["manualLaunch"] = windows["task"]["lastLaunch"]
    monkeypatch.setattr(ops, "HOME", tmp_path)
    monkeypatch.setattr(ops, "power_events", lambda *_: windows)
    monkeypatch.setattr(continuity, "_ticks", lambda _: [tick("08:00:26")])
    path = ops.capture_startup()
    assert path and ops.complete_startup(path)
    record = startup_records(tmp_path)["records"][0]
    assert record["status"] == "manual" and record["settlement"] is None


def test_diagnostic_refusal_never_stops_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    import operations as ops

    calls = []

    def audit(path: Path) -> bool:
        calls.append(path)
        if len(calls) == 1:
            raise SystemExit("qualification incomplete")
        return True

    states = iter(["active"] * 4 + ["inactive"] * 3)
    monkeypatch.setattr(ops, "HOME", tmp_path)
    monkeypatch.setattr(ops, "capture_startup", lambda: tmp_path / "launch")
    monkeypatch.setattr(ops, "complete_startup", audit)
    monkeypatch.setattr(ops, "systemd", lambda *args, **kwargs: 0)
    monkeypatch.setattr(
        ops,
        "subprocess",
        SimpleNamespace(run=lambda *a, **kw: SimpleNamespace(stdout=next(states))),
    )
    monkeypatch.setattr(ops, "time", SimpleNamespace(sleep=lambda _: None))
    for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.setenv(name, "test")
    ops.session()
    assert calls == [tmp_path / "launch"] * 2


@pytest.mark.parametrize(
    "triggered,expected",
    [("08:00:02.499999", False), ("08:00:02.800000", True), ("08:00:05.000001", False)],
)
def test_whole_second_scheduler_launch_uses_precise_trigger(
    windows: Record, triggered: str, expected: bool
) -> None:
    windows["sessionLogon"] = at("08:00:02.500000")
    windows["taskEvents"][0]["at"] = at(triggered)
    windows["taskEvents"][1]["at"] = at("08:00:02.900000")
    assert sign_in([tick("08:01:00")], windows)["verified"] is expected


def test_late_sign_in_retains_midnight_dispatch_among_other_sensors(tmp_path: Path) -> None:
    path = tmp_path / "schedule.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE job_ticks (id INTEGER PRIMARY KEY, timestamp,status,tick_body)")
        stmt = "INSERT INTO job_ticks(timestamp,status,tick_body) VALUES (?,?,?)"
        db.execute(
            stmt,
            (at("00:00:03"), "SUCCESS", json.dumps(dict(job_name="daily_wake", run_ids=["first"]))),
        )
        db.executemany(
            stmt,
            [(at("12:00:00"), "SKIPPED", json.dumps(dict(job_name="review_wake", run_ids=[])))]
            * 5001,
        )
        db.commit()
    observations = read_ticks(path)
    assert len(observations) == 1 and observations[0]["runs"] == ["first"]


@pytest.mark.parametrize("qualified", [True, False])
def test_automatic_evidence_requires_current_launch_and_ledger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    windows: Record,
    qualified: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import sys

    from mle_platform.loop.versioned_s3 import SCHEMA
    from mle_platform.orchestration import continuity
    from mle_platform.orchestration.cycles import write

    monkeypatch.syspath_prepend(str(Path(__file__).parents[2]))
    import operations as ops

    monkeypatch.setattr(ops, "HOME", tmp_path)
    monkeypatch.setattr(ops, "CONF", tmp_path / "settings.json")
    monkeypatch.setattr(ops, "power_events", lambda: windows)
    monkeypatch.setattr(ops.os, "umask", lambda _: None)
    ticks = [tick("08:00:21")]
    monkeypatch.setattr(continuity, "_ticks", lambda _: ticks)
    monkeypatch.setattr(continuity, "now", lambda: at("08:00:24"))
    daily = dict(
        day="2026-12-27",
        run="first",
        result=digest("first"),
        status="verified",
        storage_profile="legacy" if qualified else SCHEMA,
    )
    history = dict(
        sign_in=sign_in(ticks, windows),
        scheduler_history_enabled=True,
        events=["reserve", "submitting", "submitted", "settled"],
        scheduled=at("00:00:01"),
        completed=at("00:03:05"),
        audit=daily,
    )
    info = dict(
        session=windows["session"],
        wake=dict(reason="settled", day=daily["day"], observed=at("08:00:25")),
    )
    checked = at("08:00:26")
    live = dict(status="verified", daily=daily, after_logon=after_logon(history, info, checked))
    if qualified:
        live.update(
            check=dict(daily, run="validation", result=digest("check"), storage_profile=SCHEMA),
            proof=digest("equivalent"),
        )
    monkeypatch.setattr(
        ops,
        "check_health",
        lambda *, windows_required, after_login: live if windows_required and after_login else {},
    )
    monkeypatch.setattr(sys, "argv", ["operations.py", "windows-acceptance"])

    def cli(reason: str | None) -> Record:
        if reason is None:
            ops.main()
        else:
            with pytest.raises(SystemExit) as failure:
                ops.main()
            assert failure.value.code == 2
        report: Record = json.loads(capsys.readouterr().out)
        assert report["verified"] is (reason is None) and report["reason"] == reason
        return report

    assert cli("missing-launch-record")["automatic"] is None
    receipt = ops.capture_startup()
    assert receipt
    cli("awaiting-automatic-settlement")
    continuity.seal_settlement(receipt, history, info, live, checked)
    contents = receipt.read_bytes()
    cli("future-settlement")
    monkeypatch.setattr(continuity, "now", lambda: at("08:00:30"))
    assert cli(None)["same_day"] is True
    with monkeypatch.context() as other:
        other.setitem(live["daily"], "run", "wrong")
        cli("settlement-mismatch")
    if qualified:
        with monkeypatch.context() as other:
            other.setitem(live, "proof", digest("unrelated"))
            cli("settlement-mismatch")
    with monkeypatch.context() as other:
        other.setitem(live["after_logon"]["sign_in"], "session_started", at("08:00:08"))
        cli("missing-launch-record")
    with monkeypatch.context() as other:
        other.setitem(live["after_logon"]["sign_in"], "logon", at("08:00:01"))
        cli("launch-record-mismatch")
    with monkeypatch.context() as other:
        other.setitem(live["after_logon"], "verified", False)
        cli("live-check-incomplete")
    assert receipt.read_bytes() == contents
    later = "2026-12-28T00:09:31Z"
    monkeypatch.setattr(continuity, "now", lambda: later)
    history.update(scheduled="2026-12-28T00:01:01Z", completed="2026-12-28T00:05:00Z")
    daily.update(day=later[:10], storage_profile=SCHEMA)
    info["wake"].update(day=daily["day"], observed="2026-12-28T00:09:15Z")
    live.clear()
    live.update(status="verified", daily=daily, after_logon=after_logon(history, info, later))
    cli("reused-settlement")
    daily.update(run="next", result=digest("next"))
    assert cli(None)["same_day"] is False
    assert receipt.read_bytes() == contents
    damaged = json.loads(contents)
    damaged["settlement"]["daily"]["run"] = "modified"
    write(receipt, damaged)
    with pytest.raises(ValueError, match="changed"):
        ops.main()
