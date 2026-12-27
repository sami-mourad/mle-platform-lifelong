# Run a real-data release review on WSL2

This local application predicts the sign of a disclosed rating in [Stanford SNAP Bitcoin Alpha](https://snap.stanford.edu/data/soc-sign-bitcoin-alpha.html). A negative rating is the positive class. The project simulates label arrival one to seven days later. The source provides no independent disclosure clock. Use this as a retrospective study of release decisions. It cannot establish fraud, user intent or live intervention effects.

To promote a model from the release watch, start a [continuing operator history](operator-handoff.md) instead of using the fixed three decisions below. For a scheduled run use the separate [WSL2 user service](automatic-replay.md). Only the isolated scripted replay can be resumed with `run_real.py resume`. It refuses a manual operator directory.

## Start with one run

Keep the two source checkouts side by side. The commands below run from Lifelong under Python 3.12 or 3.13 on a trusted Linux or WSL2 filesystem. The first three commands create and activate a new environment. Skip them when the SDK environment is ready.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[synthaml-sdk]' -e '../temporal-mle-data-contract[platform]'
source .venv/bin/activate
python tools/fetch_replay.py snap
python run_real.py demo
```

The download command verifies the original archive before publishing it under ignored `.data/`. It refuses to overwrite different content. Alternatively supply `--source /path/to/soc-sign-bitcoinalpha.csv.gz`. The Temporal reader checks the decompressed CSV digest. After the first download the loop runs locally. Each demo creates a private directory under `.artifacts/`. Read the printed RUN path. A fixed `--output` must be a fresh path.

```bash
run=.artifacts/my-first-review
python run_real.py demo --output "$run"
python run_real.py verify --output "$run"
python -m json.tool "$run/report.json"
```

Open `brief.html` for an aggregate walkthrough and inspect `report.json` for exact values. Open `reports/data_and_feature_drift_report.html` and `reports/matured_label_performance_report.html` for feature shifts and class errors. Only load runs you created and trust. MLflow uses skops. For the locally fitted challenger the trainer explicitly allows scikit-learn’s internal TreePredictor. Never use this policy on third-party models. The verifier checks both the BentoML store and the embedded artifact tree before deserialization. Model loading executes local libraries. Hashes detect damage relative to the trusted run. An actor able to rewrite every local file can replace that evidence. The SQLite tracking URI and Feast source use absolute paths. Leave the run in place. Keep individual cases, feature snapshots and registries private.

## Walk through the decision

| Phase | Evidence at this point | Decision |
| --- | --- | --- |
| Build | 24,186 directed pairs. At the fit cut 19,413 labels were mature and 65 were unavailable. Seven numerical features use only previously released signs. | Fit a constant prevalence model and a seeded gradient-boosted classifier on the same rows. Register numeric MLflow versions and verify both BentoML imports. Training leaves the alias unset. |
| Bootstrap | Later 1,775 ratings. The baseline Brier loss was 0.08636. | Approve generation 1 after the absolute gate. |
| Compare | Freeze 1,390 scores per model. With 25 labels pending the paired Brier change ranged from −0.03757 to −0.03616. | **HOLD** until every label arrives. The interval bounds missing outcomes only. |
| Promote | After disclosure, challenger minus baseline Brier was −0.03727. There were 218 negative ratings and 42 referrals. | **RECOMMEND** generation 2. Reversing the same comparison yields **REJECT**. An injected lost acknowledgement tests MLflow readback. |
| Monitor | Score 1,420 subsequent pairs. At the reporting cut 1,417 were mature. Brier was 0.10480, precision 0.671 and recall 0.261. Four of seven features drifted under the installed Evidently configuration. | Investigate the distribution shift and low recall. Join the last three outcomes, including retries, and re-evaluate on the same cases. |
| Recover | With all labels, the challenger still improved Brier by 0.03211. A separate **injected withdrawal** forces a fallback review. The original baseline scores 0.13733 on this later cohort. | Approve baseline version 1 as generation 3. Deny version 2. Record all 1,420 exposed attempts for human follow-up. Recovery does not close them. |
| Replay | Reload each exact BentoML tag. Compare the model tree digest, feature clock, recorded vector, score and action against the independently saved calls. | Reproduce 1,422 receipts including an admission held across promotion and a post-recovery probe. No MLflow registry file is needed. |

Temporal's [edge builder](https://github.com/sami-mourad/temporal-mle-data-contract) defines clocks and vectors. From its root read `docs/edges.md` and `docs/stream-and-cadence.md`. The platform uses UTC seconds 1376971200, 1391144400, 1405828800 and 1453438800 for fit, bootstrap, promotion and monitoring. The last seven days of the two selection windows are maturity buffers. Those 123 pairs still contribute to future history once disclosed. The labels remaining after monitoring enter at their simulated availability by the seven-day follow-up.

Feast uses one immutable key per disclosed pair, Parquet offline and SQLite online. Historical retrieval matches all 24,121 retained feature vectors. Every online read must match both the vector and the feature timestamps. UTC is fixed in the CLI process because the SQLite adapter handles naive timestamps. IPython can override Feast's epoch decoder, so Temporal temporarily uses a decoder for epoch and ISO timestamps during SQLite reads. This preload of frozen cases tests parity and replay. A mutable latest-value entity stream needs separate online progression checks.

The example requires at least 20 cases per class, at most 360 referrals per evaluation cohort and a referral threshold of 0.5. Bootstrap and recovery require Brier below 0.20. Promotion requires strictly lower paired Brier with complete feedback. Thresholds are illustrative and frozen before each decision. Low recall on this run is an important limitation for any application requiring broad coverage.

## Review each change manually

```bash
run=.artifacts/operator-review
python run_real.py prepare --output "$run"
python -m json.tool "$run/proposal-1.json"
python run_real.py advance --output "$run" --approve "$reviewed_digest"
```

Set `reviewed_digest` to the exact printed approval value after inspecting the proposal. Repeat for generation 2 and then 3. Use `advance` without `--approve` to display the next proposal or refresh an expired one. Each pending manual approval lasts one hour and binds the full event, predecessor, policy, bundle and evidence. The CLI recomputes the evidence before committing. Replaying an accepted approval reports its original generation. A digest confirms a local user's choice. It does not authenticate that person. The `demo` mode exercises all three decisions with a scripted local reviewer.

The SQLite journal commits a generation, approval and unconfirmed mirror in one transaction. MLflow is reconciled by reading the current alias before writing. A foreign value blocks activation. The previous model can still finish an admitted request. A new generation records any late exposures to a withdrawn version. This assumes one trusted local writer, an isolated registry and no other alias writer. Do not point it at a legacy deployment or copy approvals between directories. If the operator process dies, inspect the current proposal and use `advance` again. An incomplete initial training attempt requires a new output path.

## Serve and audit one case

```bash
python run_real.py serve --output "$run" --port 8082
# From a second WSL terminal
curl -fsS http://127.0.0.1:8082/health
curl -fsS -X POST http://127.0.0.1:8082/predict/3451/98
```

The loopback FastAPI route accepts only keys in the frozen evaluation roster. Each call pins the current generation, obtains the real online Feast vector and reloads its verified BentoML bundle. The service commits its unique receipt before returning a score. Unavailable evidence fails closed. Unknown pairs return 404. This endpoint demonstrates cold loads and durable recording. Each request is a retrospective re-score under the current head. Stop with Ctrl+C and repeat `verify` to include HTTP attempts.

## Test alternatives separately

* `python run_real.py study` reserves 15 simulated trial credits for five approaches with three seeds each. The Temporal study sees no events after the promotion cut. It retrieves cited local method notes and accepts only typed, feasible transforms. The entropy suggestion did not beat simpler support features. The optional Qdrant exercise lives in Temporal.
* `reviews.json` compares equal-budget simulated label acquisition on five disjoint 28-day blocks. Exact selection minimizes the remaining paired interval width. Costs are synthetic. This measures sensitivity, with no causal or human-effort claim.
* `shadow.json` audits a hypothetical 20% source allocation. Ninety-seven targets were shared across arms, triggering a stop. Shared targets undermine an independent-unit experiment. No randomized treatment was delivered.
* [Gas sensor drift](gas-drift.md) tests six classes, forgetting, constrained service and distinct failure paths. [Purchase retrieval](purchase-days.md) tests target compatibility and cold-start failure. [Local infrastructure](local-infrastructure.md) covers LocalStack, Docker, Kubernetes policy and CPU process recovery. Temporal's `docs/live-compaction.md` describes a separate PostgreSQL and Redis fault test. These exercises use separate state. The [lab handoff](lab-handoff.md) verifies the recorded artifacts and simulates a capped canary.

## Repeat the release on a schedule

Dagster runs the same isolated `demo` and then a separate cold verifier. Its sensor starts disabled. The tested split uses a Dagster environment and the absolute SDK Python path. The sign-in launcher is foreground only. No Task Scheduler registration or before-login guarantee is provided.

```bash
export EDGE_PYTHON="$(command -v python)"
python -m venv .artifacts/dagster-env
.artifacts/dagster-env/bin/python -m pip install dagster==1.13.35
export PATH="$PWD/.artifacts/dagster-env/bin:$PATH"
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export DAGSTER_HOME="$PWD/.artifacts/edge-daemon"
mkdir -p "$DAGSTER_HOME"
# Run once without enabling a sensor
python -m mle_platform.orchestration.edge_replay
# Optional ongoing mode
dagster sensor start edge_due -m mle_platform.orchestration.edge_replay -a defs
bash tools/edge_daemon.sh
# After stopping the foreground daemon
dagster sensor stop edge_due -m mle_platform.orchestration.edge_replay -a defs
```

The job records due, observed and started UTC times. Set `EDGE_DUE` to an offset-aware timestamp for another scheduled replay of the same frozen data. Equivalent instants share a key. `EDGE_RUNS` selects a dedicated state directory. A file lock blocks double launches. Incomplete attempts require investigation. The SDK replay needs no Docker. Set `EDGE_REQUIRE_DOCKER=1` to require local daemon readiness at startup for a combined environment. For a real sign-in task, run the launcher from a WSL shell with these variables already set. Test resumption independently before relying on unattended runs.
