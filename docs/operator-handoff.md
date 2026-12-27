# Compare a staged model and publish a decision

Use this procedure for the signed-rating watch on a trusted Linux or WSL2 checkout. Temporal defines which ratings can train the model. Lifelong owns the release history, evaluation, votes and serving receipts. BatchScope can profile inputs but has no release permission. A single local owner controls these directories. Anyone able to replace the code and ledger can replace this evidence.

## Choose the right history

| Starting point | Automatic work | Decision boundary |
| --- | --- | --- |
| Daily exercise | Repeats a historical sequence with simulated votes | Its registry is separate. |
| Watch without a bound operator | Requests review when overdue and stages once on a newer training population | Leaves the candidate isolated. |
| Watch with a continuing operator | Also compares the sealed model with the confirmed incumbent | Only a human can publish a recommended proposal. |

Inspect the [installed service](automatic-replay.md) and [watch](release-watch.md) before changing state. Use the SDK Python from the [signed-rating walkthrough](signed-rating-loop.md) for `run_real.py`. Keep the sibling Temporal checkout and pinned SNAP archive in place. Use the CLI, which configures a separate SDK home and UTC before loading Feast. Direct callers using a local timezone with seasonal offsets can fail the event-time parity check.

## Bootstrap once

Use a new private directory. The second command creates a baseline and prints a first proposal. Read the proposal, evidence and artifact identity. Only if you accept the initial release, set `bootstrap_vote` to its full approval digest and run the last command.

```bash
run="$PWD/.artifacts/operator-ongoing"
python run_real.py prepare --baseline-only --output "$run"
cat "$run/proposal-1.json"
python run_real.py advance --output "$run" --approve "${bootstrap_vote:?review the baseline first}"
```

Bind only if this operator history should control the installed watch. This is a persistent choice. A continuing history can belong to only one watch directory. Keep both in place. A plain `prepare` starts the fixed three-event walkthrough and cannot accept staged models. Existing daily demonstrations cannot be converted into operator histories.

```bash
python3 -I operations.py watch --days 30 --mode alongside --authority "$run"
python3 -I operations.py watch
```

Before the first upgrade, enrollment starts the interval. Only confirmation of an approved promotion resets it. Use `--mode focused` to suppress new daily demonstrations. Follow [offer a training revision](release-watch.md#offer-a-training-revision) when the data owner has genuinely added training cases. Expiry alone requests review. A different cutoff with identical training content preserves an existing proposal and cannot trigger a new fit.

## Inspect a comparison

The staging job leaves its alias unset. For a bound watch, Dagster schedules a comparison separately. It can register a verified copy in the operator registry. Registration alone leaves the incumbent serving. Check `observation.comparison` and the named proposal under the operator directory. To reproduce the comparison, refresh an expired proposal or retry after fixing a failed comparison, run

```bash
python run_real.py handoff --output "$run"
```

The default watch is the installed one. For a separate rehearsal add `--watch-home "$private_watch"` to **every** handoff command. The watch must already be bound to this exact operator directory. The background command receives a candidate identifier only. It has no option to cast a vote.

* Check the parent generation, staged receipt, model digest, training cutoff and eligible row count. Import verifies both local MLflow and BentoML copies. The adapter assumes the tested local MLflow SQLite layout.
* Compare both models on the same later directed pairs. The first eligible interval starts after both the incumbent decision and the training cutoff. Seven days are reserved for simulated label delay. Declined or rejected comparisons consume their interval. Replaying one proposal uses the same cases. The archive is finite. Without a fresh window the decision is HOLD.
* Read the early status, final Brier difference, class counts and referral load. A negative paired difference favors the candidate. Bounds cover missing labels only. They do not quantify sampling uncertainty. Simulated feedback and historical ratings cannot establish real intervention effects.
* A HOLD or REJECT cannot be overridden. Inspect a failed comparison under `candidates/<intent>/compare.log` after three unsuccessful attempts. A new comparison needs no additional fit.

## Vote and check the result

Review the full proposal before setting `vote` to the displayed approval digest. Choose **one** command. A vote is tied to the evidence, current head, proposal time and candidate. It expires after one hour. A decline closes that proposal.

```bash
python run_real.py handoff --output "$run" --approve "${vote:?inspect the proposal first}"
```

```bash
python run_real.py handoff --output "$run" --decline "${vote:?inspect the proposal first}"
```

On approval the CLI rebuilds the evidence, commits a local generation, reconciles the MLflow alias and records confirmation time. If interrupted during publication, retry the exact accepted command. An unconfirmed release cannot be pinned. A different alias or changed evidence requires investigation. Never edit the journal or move the alias by hand.

```bash
python run_real.py probe --output "$run"
python run_real.py verify --output "$run"
python3 -I operations.py watch
```

The probe opens a temporary loopback server and writes a prediction receipt. The verifier replays the results in a fresh process. Continuing histories exclude pre-decision examples from service (HTTP 409) and reject unknown keys (404). Use `serve` separately if a persistent foreground endpoint is needed. Restart any existing process as appropriate and recheck the active generation.

## Recover after an incident

After a promotion, set `incident` to a short incident reference. Check the preceding release on the next available interval. Inspect the new recovery proposal before using its **own** approval digest.

```bash
python run_real.py handoff --output "$run" --incident "${incident:?provide the incident reference}"
python run_real.py handoff --output "$run" --incident "$incident" --approve "${recovery_vote:?inspect the recovery proposal first}"
```

Recovery records a new generation, withdraws the affected version and preserves the last upgrade time. Recheck the probe, verifier and outstanding remedies. An earlier decision that affected a user may still need follow-up. This is a local release rehearsal with a trusted writer. Multi-user authorization, remote storage and a continuously refreshed data feed require separate validation.
