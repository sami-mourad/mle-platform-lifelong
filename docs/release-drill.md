# Operate and verify the release drill

Run from the Lifelong checkout with its Temporal sibling. The standard-library path targets Linux and WSL2 with SQLite and hard links on a local filesystem. It needs neither credentials nor package installation. Both repositories must include the new reference modules. The two published release tags alone do not include them.

## First run

```bash
scratch=$(mktemp -d)
python3 -IS run_loop.py demo --output "$scratch/drill"
python3 -IS run_loop.py verify "$scratch/drill/trace.json"
```

Use a new output directory on every run. The verifier works with Lifelong alone. Keep the original source version for verification. The File receipt binds the worker and evidence module bytes, so an edited trainer will invalidate an older trace. Verification recomputes the scenario in a temporary directory, then checks each vector, model digest, score and action. It detects inconsistency within the replay. A party that can replace all evidence and run arbitrary code can also fabricate a self-consistent scenario. Preserve the digest independently when comparing runs.

| Evidence | Inspect |
| --- | --- |
| `trace.json` | Frozen cohort, paired vectors, reviews, approvals, outbox status, attempts and remedies. This contains case data. |
| `shadow.json` | A separate comparison of one cited feature, a schema-only alternative and a baseline on resolved outcomes. It cannot authorize a release. |
| `jobs.sqlite` | One reservation, submission, acceptance, settlement and a duplicate wake. Credits are simulated. |
| `ml/`, `accepted/` | File-channel training input, checkpoint, model, worker receipt and single-use collection record. |
| `journal.sqlite`, `local-alias` | Local authority and its projection. The greatest committed generation selects new admissions. |
| `evidence.sqlite` | Versioned copy of the trace. Local access checks assume a trusted filesystem. |

## Compare your own data

Use [Temporal's bounded JSONL format](https://github.com/sami-mourad/temporal-mle-data-contract/blob/main/docs/reference.md). Generate the example and review it at two cutoffs.

```bash
scratch=$(mktemp -d)
(cd ../temporal-mle-data-contract && PYTHONPATH=src python3 -S -m temporal_reference --write-fixture "$scratch/alerts.jsonl" --json) > "$scratch/snapshot.json"
python3 -IS run_loop.py validate "$scratch/snapshot.json"
python3 -IS run_loop.py review "$scratch/alerts.jsonl" --capacity 10
python3 -IS run_loop.py review "$scratch/alerts.jsonl" --capacity 10 --as-of 2026-01-03T06:00:00Z
```

`review` fits smoothed prevalence and a median split on the same mature training rows. Its optional `--feature event_count` replaces the default signal share. The first run should hold, the second should recommend, with identical model digests and scores. Lower the capacity to 7 to force a rejection. This is a read-only comparison. The scripted drill additionally reserves the last quarter of training time for bootstrap validation and simulates an incident. Its initial model uses only earlier mature rows.

To use a different learner, supply probabilities keyed by the original case roster as in [paired.json](../examples/paired.json). Keep pending labels as JSON null. The evaluator requires identical nonempty keys. Count a case for review when its score meets the threshold. Positive Brier change favors the incumbent. A hard capacity breach or a lower bound above the permitted regression rejects. Missing outcomes, insufficient support or an exact tie hold. The default margin is zero. Optional shared groups must represent a genuinely common outcome with one consistent observed state. The integral-cost `sensitivity` helper estimates possible width reduction for small adjudicable groups. It cannot make future events arrive sooner.

## Recovery drill

The scripted case is a retrospective replay. Its feature time identifies the original vector, including on later re-scores. A baseline scores the case, then a missing vector triggers referral. The challenger is approved after all outcomes arrive. A fresh handle scores with the challenger while an earlier handle still has the original bytes. An inferior challenge leaves the head unchanged. A deliberate correction opens one remedy per earlier attempt. The test operator revokes the challenger, rechecks the baseline against an absolute Brier ceiling of 0.26 and commits a new generation. Replaying a case never closes an external remedy.

If a commit acknowledgement is lost, retry the same request and approval. Compare the alias before sending any pending update. On unexpected divergence stop and investigate. For a revoked pending head use `cancel_revoked` with the observed local alias before approving recovery. If a target is damaged or revoked, refuse it. If no target qualifies, pause. A new generation alone cannot undo previously delivered actions.

The older MLflow adapter remains a separate, privileged single-writer path. There is no automated migration. Before considering one, freeze old writers, inventory manifest and alias identities, reconcile discrepancies, verify model bytes, import one agreed initial record and exercise cold restart. A backup from the same machine cannot prove the latest acknowledged generation.

## Measure or schedule

```bash
python3 -IS run_loop.py profile --samples 200 --limit-ms 10
```

This Linux microbenchmark reports first request, p50, p95, p99, throughput, peak process RSS and local disk usage. It repeats the recovered service path with a background fit thread and a 1 ms pause between fits. The p95 threshold is an example. Run multiple trials in both orders before interpreting small differences. This measures local durable receipts, excluding network transport.

With Dagster installed through the orchestration extra, run the job in process from this checkout.

```bash
PYTHONPATH=src:../temporal-mle-data-contract/src python -m mle_platform.orchestration.drill
```

The stopped-by-default sensor uses a recorded UTC wake and one run key per fixture intent. A repeated job verifies the prior trace. A partial directory requires inspection and a new `DRILL_HOME` for a separate run. No Windows sign-in hook, before-login daemon, container readiness promise, GPU dispatch or second scheduler is installed. The ledger tests exercise sleep, stale parents, expired reservations and unknown provider acknowledgements. See [worker](worker.md) for the train-only subprocess and [checkpoints](checkpoints.md) for recovery of fitted state.

Run `PYTHONPATH=src python -m pytest tests/loop` with pytest installed. The local exposure recorder checks assignments, caps, stop decisions and observed digests. The delegation evaluator returns advice only. Neither module routes live traffic. For historical SDK callers see [the policy migration](policy.md).
