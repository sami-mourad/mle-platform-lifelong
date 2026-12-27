# Verify a Windows launch and the first sensor check after wake

From Ubuntu in the trusted Lifelong checkout, use the [installation guide](automatic-replay.md) to see how the limited Windows task holds a WSL2 client open. Both the task and the user service can be active during a manual launch.

## After a normal Windows sign-in

Leave the task alone until you have read its recorded launch time. A manual start replaces that timestamp. Unlocking or reconnecting does not create a normal sign-in. Allow the first daily sensor observation and any due job to settle. In daily mode run this from the installed checkout in WSL.

```bash
python3 -I operations.py windows-acceptance
```

Exit 0 and top-level `verified: true` mean the startup client recorded a completed daily check **and** a live check independently confirmed the same Windows login, WSL client, first healthy observation and current daily health. The command only reads state. It cannot generate the automatic receipt. It selects the record by the launch and client timestamps, so a previous success cannot mask a different launch.

Read `automatic.settlement.day_progress` to distinguish a new dispatch, a run in progress and a date already settled at startup. When `same_day` is true the audited daily result, qualification evidence, watch status and dispatch classification must agree. If the UTC day has advanced, `same_day` is false. The recorded startup remains valid for that same launch while the new day needs its own verified, distinct run and result. Use `live.daily.day` to identify the date of the fresh check. After history rotates, the saved record can still be replayed separately.

| Outcome | Action |
| --- | --- |
| `launch-unrelated` or `launch-manual` | Only a later normal Windows sign-in can supply a new trigger. Leave the current service running. |
| `launch-pending` or `live-check-incomplete` | Allow a sensor interval, inspect service readiness and retry. |
| `launch-correlated` or `launch-unconfirmed` | Check event history and the live instance. Timing alone cannot verify the trigger. |
| `missing-launch-record` or `awaiting-automatic-settlement` | The live check may finish before the holder records it. Wait for the next observation. Inspect startup errors if it remains missing. |
| Any mismatch, future check or reused result | Preserve the records and inspect both days, the qualification and the service clocks. Never copy a different receipt over the expected record. |

An incomplete combined report exits 2. A missing prerequisite, unreadable record, failed integrity check or paused service can stop the command earlier. For the individual observations run

```bash
python3 -I operations.py status
python3 -I operations.py windows-proof
python3 -I operations.py check --after-logon
python3 -I operations.py windows-receipts
```

* `windows-proof` checks the current launch before daily settlement is required. Exit code 2 means the trigger is unconfirmed. A missing Windows adapter or other diagnostic failure may return a different error.
* `check --after-logon` runs the full Windows health and storage checks, verifies one daily dispatch and one ledger settlement, and requires a fresh settled sensor observation after the current WSL client connected. An enabled release watch must also have observed a healthy state since launch. A completed day before sign-in is a valid result. It is checked again without creating another daily run. Look for `after_logon.verified` and exit code 0. If the daily service is healthy but login evidence is insufficient, this returns an unconfirmed report and exit code 2. A paused or incomplete service can fail earlier.
* `after_logon.day_progress` distinguishes a day settled before the WSL client connected, work already in progress, and work dispatched since the client connected. A new login should never force a second run for a completed day.
* In focused mode, the daily job is intentionally disabled. Use `windows-proof` for the launch and `check --windows` for current monitor health. The combined daily check is unavailable.
* `windows-receipts` verifies saved local checksums and recomputes earlier launch statuses using the recorded evidence, even after Windows history or Dagster ticks have rotated. A receipt cannot satisfy a current launch check. Older receipts without a checksum are marked `legacy-unverified`. No Windows connection is required to inspect these records.

### What the next automatic start records

The WSL client captures launch evidence immediately and retries pending observations up to eleven times in total, about 20 seconds apart plus query time. A verified launch and a verified daily result are separate.

After verifying the launch, the client waits up to 90 more checks for the day to settle, sleeping 20 seconds between checks. This lets a daily job finish while the client keeps WSL open. Once settled it runs the same readiness, storage, sensor and dispatch checks as `check --after-logon`. If they pass for the original launch, it records the result automatically. The diagnostic reads the running service and writes local evidence. It never requests retraining or a promotion. An unsuccessful diagnostic leaves the holder running. The next check can succeed when readiness returns.

In `windows-receipts`, read the newest record and confirm it matches the session of interest. The launch status must be `verified` and `settlement.verified` must be true for a stored daily pass. Inspect `settlement.day_progress` for whether the day was already settled, running at launch or newly dispatched. A null settlement means the client did not record a completed daily check. It can be pending, outside the observation window, in focused mode or from an earlier client version. Use the current check when possible. An older receipt cannot substitute for current health.

The stored record binds the launch evidence, a single reservation and settlement, the dispatch and completion times, observed sensor states and the sealed daily result. Historical replay checks their consistency and the storage profile. It does not query today's prerequisites or authenticate the owner. The automatic check uses the actual service and its existing Windows sign-in task. It requires no second task.

The client updates one local file per launch and client under `.artifacts/automation/startups/`. The receipt keeps the times, task flags, event IDs with temporary instance numbers, and first healthy sensor observation. It excludes native Windows IDs, account names, the client PID and full log messages. The checksum can detect accidental edits and assumes a trusted local owner. A client connected before a code update continues executing its original code until the next launch.

### Recovery without overwriting the evidence

1. Run `python3 -I operations.py windows-history` to correlate sleep and the sealed daily ledger. For a new installation without a completed day, start with `windows-proof`. Check `windows-receipts` before any manual task start. If only the diagnostic failed, inspect `.artifacts/automation/startup-error.json` for the last observed error type and timestamp if present.
2. A `pending` launch needs a healthy sensor observation. Inspect `status`, `doctor` and `windows-status`. A waiting Docker prerequisite or paused admission can delay work. The startup collector never changes these settings. If the task is running and the service healthy, do not restart merely to improve a launch verdict.
3. If the task is registered, enabled and idle and the user service is enabled, `python3 -I operations.py windows-start` can restore the connection in the existing session. Confirm recovery with `python3 -I operations.py check --windows` once the day is settled. A manual start leaves a separate marker and cannot prove the logon trigger.
4. If Task Scheduler history was disabled at launch, a close timing match can establish correlation only. That cause cannot be reconstructed by enabling history afterwards. These commands leave logging, startup and power configuration unchanged except for an explicit manual start.

## Which question does each record answer?

| Field | Interpretation |
| --- | --- |
| `sign_in.status` | Did this task start in the current sign-in interval, open a WSL client and reach a healthy daily sensor tick? |
| `wake_cycles` | Did an observed sleep and wake have nearby sensor observations on both sides? |
| `power_events` | Which kernel transitions occurred? Do not use their individual gaps as wake latency. |
| `events` and `audit` | Is the latest committed day linked to one successful dispatch, one reservation and one settlement? The audit also checks the local release evidence. |
| `health` | Is the current daily sensor observation fresh and eligible? |

The Windows adapter exports timestamps and event types. It filters the current account, interactive session and validated task within Windows. It returns no account name, event text or native task instance ID. The probe changes no scheduling, power or event-log settings.

### Trust the launch evidence in layers

1. Read the most recent matching Local Session Manager logon record (event 21). Reconnection and unlock events do not qualify. The limited, running, current-user task and its logon trigger must be enabled. Task Scheduler must ignore duplicate launches.
2. Require the matched logon trigger within 180 seconds after sign-in. Use the precise timestamp on event 119 to compare these times because Windows can round the scheduler launch down to a whole second. Require the live WSL holder to start within another 180 seconds and a healthy Dagster observation within 180 seconds of the holder starting. These are local diagnostic thresholds.
3. Query [running task instances](https://learn.microsoft.com/en-us/windows/win32/taskschd/registeredtask-getinstances) visible to the current user. Require one running instance and matching launch times across the two Windows queries. Its [instance GUID](https://learn.microsoft.com/en-us/windows/win32/taskschd/runningtask-instanceguid) is mapped to an ordinal inside Windows.
4. When history is available, match Task Scheduler's start (100) and logon trigger (119) to that same running instance within five seconds of its recorded launch. A matched manual trigger (110) excludes an automatic start. The [Windows event reference](https://artefacts.help/windows_etw_scheduled_task) describes the trigger events. A configured [logon trigger](https://learn.microsoft.com/en-us/windows/win32/taskschd/logontrigger) alone cannot establish when a launch occurred.

Only `verified` establishes all four layers. `correlated` means the timestamps line up but the triggering event is unavailable or inconclusive. `manual` indicates explicit start evidence. `unrelated` indicates a different time window. `pending` means a sensor observation is missing. `unconfirmed` covers missing, disconnected or stale evidence. A current green health check alone cannot establish a previous trigger.

### Measure recovery from the actual wake

Windows can record several [kernel power transitions](https://learn.microsoft.com/en/defender-endpoint/troubleshoot-mdav-scan-issues) around one sleep. The report uses the paired `SleepTime` and `WakeTime` fields from [Power-Troubleshooter event 1](https://learn.microsoft.com/en-us/answers/questions/4165515/windows10-it-takes-a-lot-of-time-to-wake-up-from-s?forum=windows-all&page=3) when present. Earlier Modern Standby periods may precede sleep. The report walks back through paired 506 and 507 markers whose endpoints meet the next interval within one second. It keeps both that initial boundary and the explicit sleep time.

A recovery requires a healthy daily sensor observation within 180 seconds before the first boundary and another within 180 seconds from wake, before the next recorded sleep. A successful dispatch, a settled date or work already in progress qualifies. Errors, pauses, blocked prerequisites and clock regression do not. The elapsed figure uses sensor tick start timestamps and is an observation interval. It includes polling delay and possible clock skew. It does not measure the duration of WSL startup or prove a catch-up job finished.

The December 27 replay illustrates the distinction. A kernel marker appeared at 08:06:45 UTC, during a sleep ending at 08:47:03.829 UTC. A tick at 08:47:03.554 slightly preceded the reported wake, so the first qualifying tick was 08:48:03.610. The measured interval was 59.781 seconds. One failure remains visible within the power span. The daily job had settled earlier that day.

### Limits

The diagnostic reads up to 96 kernel markers, 48 explicit sleep pairs and 96 task events from the last three days. It also reads the most recent matching sign-in and reads the newest 5,000 daily Dagster observations after filtering by sensor. Ticks from the three other sensors cannot displace the morning dispatch. Missing history, unavailable Windows interoperability, clock skew or a long pause can leave a transition unconfirmed. Do not count missing observations as successful launches. The [PowerShell event query documentation](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.diagnostics/get-winevent?view=powershell-5.1) explains local access and filters.

On systems without Windows, `python3 -I operations.py history` retains the Dagster and daily ledger checks. No Windows event source is required there.
