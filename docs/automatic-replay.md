# Run the daily historical replay on WSL2

This is an opt-in user service for a trusted local checkout. It runs an end-to-end historical deployment rehearsal with real SDKs and disposable private stores. A separate rolling comparison advances once per completed date. All approvals inside the rehearsal are scripted, the withdrawal is injected and the disclosure lag is simulated. No production model, external account, incoming prediction service, remote job or real decision is changed.

Use the [release watch](release-watch.md) to monitor one model and dataset, choose the number of days to review and optionally stop new daily rehearsals. A [continuing operator run](operator-handoff.md) also enables a background comparison after staging. The steps below describe the daily mode.

## Check an existing installation

From Lifelong under Ubuntu, use system Python 3.12 or 3.13. The first two commands show whether the supervisor is active, what it is doing, and whether it can read its inputs and reach Docker. The last two commands test the current Windows connection. For proof that a new sign-in launched it, see [Windows continuity](windows-continuity.md). A complete check requires a settled UTC day.

```bash
python3 -I operations.py status
python3 -I operations.py doctor
python3 -I operations.py audit
python3 -I operations.py check
python3 -I operations.py windows-status
python3 -I operations.py check --windows
```

A healthy idle service shows `enabled` and `active` as true, `paused` as false and a recent `wake.observed` with reason `settled`. An active Windows task keeps a WSL connection open. Its result code 267009 while running means that it has not exited. A stale wake timestamp, including one with an old settled result, needs investigation. For full evidence use `status --full`. Open the local `brief` path from the status output. Never serve, edit or move a sealed day in place. For interactive scoring use a separate [signed-rating run](signed-rating-loop.md).

### Prove an upgrade without advancing research

`audit` checks the last sealed day. `check` also requires an enabled and active service, fresh sensor observation within 180 seconds, the prerequisites for another run, a settled current date and verified storage controls. Use `check --windows` to require the limited sign-in task to be running and the WSL session lock to be held. Authentication, power and scheduling are distinct. A running task alone cannot prove a particular trigger fired.

When upgrading a settled day marked `legacy, IAM unverified`, first cache the [new image](guarded-storage.md) and restart the idle daemon. Then run

```bash
python3 -I operations.py qualify
python3 -I operations.py status
python3 -I operations.py check --windows
```

Allow a sensor interval and several minutes of work before expecting success. For Linux without the Windows task use `check` alone. Repeating `qualify` for the same sealed result and image returns the same request. A second sensor on the same daemon dispatches the check into the shared single-job queue with its own directory under `.artifacts/automation/checks/`, separate ledgers and a fresh research window zero. It compares the input, fixed release decisions, score digests and current monitoring metrics. It does not require identical rolling windows. A new date supersedes an unstarted check. A successful qualification leaves the older daily storage label and cursor unchanged. It consumes CPU and approximately another day's disk space.

Use `python3 -I operations.py history` to correlate the latest date with its unique dispatch, preceding digest when retained, and one reservation and settlement. This reads the pinned Dagster instance's SQLite tick history. The most recent 5,000 ticks may omit an older run. Use [Windows launch and resume evidence](windows-continuity.md) for the independent trigger check and timing from an explicit wake. No event-log settings are changed.

## First installation

For a quick, dependency-free demonstration start with `python3 -IS run_loop.py demo`. For one SDK exercise skip the service and follow [the one-run guide](signed-rating-loop.md).

For automatic operation keep the Lifelong, Temporal and `applied-ml-systems-lab` repositories in sibling directories on the Linux filesystem. The [lab interface](cutover.md) is needed to inspect a cutover. A sibling `batchscope/batchscope.py` enables the checksum-pinned external profile. Absent that file, the Temporal profiler is used. An explicit `--batchscope /absolute/path/to/batchscope.py` on `doctor` or `install` selects a reviewed script elsewhere. Installation saves this setting. A missing configured script blocks daily readiness. New studies bind profiler identity. The data guide in the Temporal checkout explains the source pin.

The Linux user manager must be available. Give the user access to a trusted Docker Unix socket at `/var/run/docker.sock`. Have the four images below cached in Docker. Containers are launched with local image lookup only. Check the sources of both code and images before use. Run these commands from Lifelong, with Python 3.12 or 3.13.

```bash
systemctl --user is-system-running
docker --host unix:///var/run/docker.sock image inspect --format '{{.Id}}' \
  postgres:16-alpine redis:7-alpine python:3.13-slim \
  rustfs/rustfs@sha256:2b7ab5b97481d4670de29826b09999ec809ad94e1825cec39642023477742620
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[synthaml-sdk]' -e '../temporal-mle-data-contract[platform,postgres]'
.venv/bin/python -m pip check
.venv/bin/python tools/fetch_replay.py snap
.venv/bin/python tools/fetch_replay.py gas
python3 -I operations.py doctor --sdk "$PWD/.venv/bin/python"
python3 -I operations.py install --sdk "$PWD/.venv/bin/python"
```

The installer creates a private environment with Dagster 1.13.35 and boto3 1.45.8, records the SDK interpreter, enables `lifelong-loop.service` for this user and starts it. Supply `--no-start` to enable a new installation without running it immediately. The installer does not fetch a dataset or Docker image. Use an existing SDK interpreter by passing its absolute executable path. [Inspect package versions](replay-environment.md) before upgrading. After edits to the orchestration sources restart the service when idle. Rerun install after a change to the generated unit.

For Windows sign-in also run the following from the intended WSL account. Registration and the immediate start are separate actions.

```bash
python3 -I operations.py windows-install
python3 -I operations.py windows-start
python3 -I operations.py windows-status
```

The task is named `Lifelong-<distribution>-<Linux user>`. It calls the installed distribution's `/usr/bin/python3` through `wsl.exe`. It uses the current Windows account's interactive logon at limited privileges and stores no password. Duplicate starts are ignored. The foreground WSL client stays connected while the service runs. The configuration allows execution on battery. It does not start Docker Desktop, wake a sleeping machine or provide before-login operation. Docker Desktop must be running with WSL integration for daily work. After an intentional WSL shutdown, launch the task again or wait for the next sign-in. Disable both startup entries before moving the checkout or running code from an untrusted branch.

## What happens at a wake

The daily Dagster sensor checks about once per minute. Midnight UTC is an eligibility boundary. If the machine was unavailable, the next wake first retries an admitted unfinished date. Otherwise missed empty days coalesce into one current date. A backwards wall clock, missing archive or SDK, unavailable Docker, missing image or less than 1 GiB free prevents a new admission. A clock regression waits for the recorded UTC high-water mark. A lock and a single-run queue limit work on this host. The service records due, observed, actual start and completion separately.

1. Build as-known SNAP features and check historical and online Feast retrieval. Fit two candidates and verify the MLflow and BentoML artifacts. The release journal records the baseline, challenger and reapproved baseline in three generations. Evidently reports feature drift and mature performance. A loopback request tests fallback and an unknown case.
2. Materialize all 1,420 monitored cases with the exact recorded scores and decisions in PostgreSQL and Redis. The fault test checks rollback, cursor recovery and an outdated writer. Run the [S3 isolation and concurrent write tests](guarded-storage.md) before storing the aggregate transport receipt. Refuse an incomplete matrix or inconsistent digest. The separate [read-only mount test](domain-mounts.md) checks local workers only.
3. Exercise the [isolated migration and HTTP canary](cutover.md) with the lab runner. Stop at eight treatment exposures, reject the ninth, and match the restored bytes. Keep randomized exposure at zero on interference.
4. Compare five feature approaches over 15 shadow trials and replay 13,465 later gas observations. Train an [isolated File worker](edge-worker.md) and interrupt it after its checkpoint. The [attended handoff](attended-edge.md) stays outside the scheduler. Independently compare [two CPU ranks](learning-recovery.md) against uninterrupted learning across three failure points.
5. Advance one historical interval. The rolling experiment compares a fixed-origin logistic regression to a fresh logistic fit on then-available signs. Each 31-day interval is open on the left and closed on the right. Review first at its end, then after seven more days of simulated feedback. The final interval is shorter. On exhaustion the report says `source exhausted`. Subsequent dates continue the fixed SDK regression. These comparisons never promote a model.
6. Cold-verify the release, check independent receipts, validate the worker and research charge, settle the daily reservation and atomically publish `latest.json`. The two release credits, one worker credit and 15 research trials have separate local ledgers. These are simulated limits. Interrupted computations can consume additional CPU seconds.

## Operate and investigate

```bash
python3 -I operations.py pause
python3 -I operations.py resume
journalctl --user-unit lifelong-loop.service -n 60 --no-pager
```

Pause prevents subsequent admissions. It lets running work finish. Use `stop` to interrupt the service now. Use `start` to restart it from WSL or `windows-start` to reconnect the Windows session after the earlier task has exited. A stop leaves future startup enabled.

Private data lives under `.artifacts/automation/`. A completed date used roughly 53 MiB in the first WSL run, excluding environments, Docker images and scheduler logs. Allow about 1.6 GiB per month at that rate. There is no automatic deletion. Back up the directory before changing its retention. Keep the latest and any pending day in place. Archive prior closed dates with their original absolute paths if replay is required.

Inspect `wake.json`, `pending.json` and `cycles/YYYY-MM-DD/step.json`, then the corresponding stage log. A missing prerequisite waits without consuming an attempt. A sign-in session tolerates two brief failed status checks during a restart. A sustained stop ends the session. A failed qualification is limited to three attempts and has separate logs under `checks/`. After three failed daily attempts the sensor requests review. Fix the cause and use `python3 -I operations.py retry` for a fresh attempt allowance on the held date. It preserves the original reservation and existing evidence. Do not delete a marker to bypass a refusal. A damaged committed run requires restoration from a trusted copy. The digest checks depend on a trusted local operator and disk. A writer able to replace every file can replace the evidence.

To remove both startup entries without deleting any evidence run these commands from this checkout.

```bash
python3 -I operations.py windows-remove
python3 -I operations.py disable
```
