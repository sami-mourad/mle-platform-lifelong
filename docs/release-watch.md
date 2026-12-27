# Review an aging model on WSL2

The watch runs on the [installed Dagster service](automatic-replay.md). Its only implemented pair is `edge-sign` with `bitcoin-alpha`. The policy checks elapsed UTC time and available training data separately. A late model gets a local review request. A new training revision makes it eligible for one isolated fit after the deadline. Serving still requires a separate decision.

## Operate the watch

From the Lifelong checkout on Linux or WSL2, inspect current state first.

```bash
python3 -I operations.py watch
python3 -I operations.py status
```

Enroll the signed-ratings pair for 30 days. You can update the number later with `watch --days 14` or another integer between 1 and 3650. Changing the interval recalculates the deadline from the same anchor. A shorter interval can make a review immediately due.

```bash
python3 -I operations.py watch --model edge-sign --dataset bitcoin-alpha --days 30 --mode alongside
```

| Desired behavior | Command | What continues |
| --- | --- | --- |
| Only check this model and dataset | `python3 -I operations.py watch --mode focused` | Finish any reserved daily work. Suppress new historical days and qualification jobs. |
| Keep daily demonstrations too | `python3 -I operations.py watch --mode alongside` | The daily historical exercise repeats its own software checks and fits, even on unchanged historical inputs. |
| Disable release monitoring | `python3 -I operations.py watch --mode off` | Daily operation resumes. The watch retains its anchor, history and training revisions. |
| Prevent new admissions in both paths | `python3 -I operations.py pause` | Running work can finish. A candidate completing while paused stays isolated. Use `resume` to continue. |

Allow at least one sensor interval after each edit. The daily, release and comparison sensors poll independently at minimum 60-second intervals. `check --windows` also checks the limited Windows task and connected client. In focused mode its scope is monitor health only. It makes no assertion about readiness for a full daily run. On Linux without the task use `check`. Use [Windows evidence](windows-continuity.md) to distinguish a live connection from a verified logon launch.

## Which event starts the interval?

Before there is a trusted operator history, the clock starts on enrollment. `anchor_source` is then `enrollment` and `last_upgrade` is null. This explicitly records the absence of a confirmed upgrade. A scripted run, an evaluation result, an alert, a new model version, a bootstrap or a recovery cannot reset it.

To follow staged models into publication use a [continuing operator run](operator-handoff.md) started with `prepare --baseline-only`. The fixed [three-step walkthrough](signed-rating-loop.md) can supply clock history only. After reviewing the run and its first confirmed publication, bind that run directory once. Only use trusted local files controlled by the same operator. Here `run` is the absolute path from the walkthrough.

```bash
python3 -I operations.py watch --authority "$run"
```

The authority must have a local `authority.db` with confirmation times recorded by this version of the writer. Older records without those times need independent review. Never invent times or point the watch at the daily demonstration. Each tick rechecks the predecessor chain, issuer role, training identity, mirror confirmations and their order. An upgrade needs a distinct challenger version and artifact, a matching incumbent and a confirmed MLflow alias. The latest valid promotion starts the next interval. Changing the bound directory in place is refused. Failures become visible as sensor errors or a stale observation. This is a single trusted user's ledger. A digest alone cannot authenticate another writer.

## What happens at the deadline?

Inspect `observation.action`, `reviews` and `candidates` in `operations.py watch`. The request is durable local state, with no email or external issue created.

| State | Interpretation and action |
| --- | --- |
| `waiting` | Earlier than the deadline. A revision can be offered now and evaluated when due. |
| `request-new-data` | One review for this interval. Wait for a later cutoff with previously unseen training content. |
| `stage-candidate` | The sensor may enqueue the pinned refit when the queue permits. |
| `awaiting-review` | Inspect `observation.comparison`. A bound continuing run can compare automatically. A vote is always manual. |
| `failed-review` | For a failed comparison inspect `compare.log` and rerun `handoff` without a vote. For a failed fit, three failed or cancelled attempts exhausted the retry allowance. Inspect the Dagster run and attempt logs. After diagnosis use `python3 -I operations.py watch --retry-refit "$failed_run"` with the exact failed run ID shown by the watch. |
| `clock-regressed`, `paused` or `off` | No new refit. Check the UTC clock, pause state or mode. |

Time alone never authorizes new training in this path. An unchanged offer, an advanced evaluation horizon, a different profile, an edited document or a later cutoff with identical eligible cases is insufficient. The [scientific review](scientific_review.md) shows why this matters.

## Offer a training revision

This historical example changes the eligible population from 19,413 to 21,287 rows. The archive is fixed. The later cutoff reveals additional historical outcomes under the simulated delay rule. It is an example of a publication by the data owner. Use the final command only when you intend to advance the installed watch, as the cutoff is monotone.

```bash
revision_dir=$(mktemp -d)
PYTHONPATH=../temporal-mle-data-contract/src python3 -S -m temporal_reference.training \
  .data/soc-sign-bitcoinalpha.csv.gz --cutoff 1391144400 > "$revision_dir/revision.json"
cat "$revision_dir/revision.json"
python3 -I operations.py watch --snapshot "$revision_dir/revision.json"
```

The CLI independently recomputes the receipt from the pinned SNAP bytes. The epoch must increase for a changed offer. The feature order, protocol, dataset and target are fixed. The content digest binds case IDs, vectors and disclosed labels. The exact training digest also binds the cutoff and serialized training rows. The job checks the requested identity again before fitting and checks the current intent before accepting the result. Equal snapshots and repeated wakes are idempotent. A new source adapter would need a versioned publication interface and its own validity checks.

## Inspect the result and its limits

The private root is `.artifacts/automation/`. The watch writes `release-watch.json`, then uses `candidates/<intent>/` for each admitted fit. Follow `staged.json` to the selected attempt, its `candidate.json`, training log and isolated Feast, MLflow and BentoML stores. A retry can reuse an already sealed result. An interrupted fit may consume compute again. At most one candidate is accepted for a given training content. Inspect orphaned attempts separately.

The candidate worker fits the challenger and verifies registry and import parity. It leaves the alias unset. With a continuing operator run, [compare and vote](operator-handoff.md) in that registry. The staged registry stays isolated. A decline, failed check, recovery or exhausted evaluation window cannot reset the upgrade timer. Today's demo archive has no ongoing external feed. The AWS [conditional-write simulation](local-actions.md) is separate from this local ledger. It cannot grant model permissions.
