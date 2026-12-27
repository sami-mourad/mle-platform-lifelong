# Rehearse a local release and bounded revert

Use a **trusted, completed, quiescent** signed-ratings replay, the same local SDK environment that produced it, and a sibling Applied ML Systems Lab checkout exposing `amls_lab.runner`. Run from the platform root in a fresh process. The code loads trained models. Source digests detect changes but cannot establish the provenance of an arbitrary download.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src:$PWD/../applied-ml-systems-lab"
export EDGE_CUTOVER_SOURCE="$PWD/.artifacts/signed-ratings-wsl"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
workspace=$(mktemp -d)
python -B -m mle_platform.projects.edge_sign.cutover "$EDGE_CUTOVER_SOURCE" "$workspace/audit"
python -B -m pytest tests/edge_sign/test_cutover.py
```

The CLI requires a new destination outside the replay and lab. It verifies the source tree before and after the drill. It creates two private SQLite backups, copies the model stores, disables SDK telemetry, sets process-local tracking paths and binds only an ephemeral loopback port. A successful run prints the location of `report.json`. Read it alongside `runs/<run_id>/receipts`. On failure, preserve the logs and use a fresh workspace for another attempt. An interrupted run can leave sensitive scratch data under the private destination. Keep that directory local.

## What the five lab phases verify

1. **Inventory** checks the numeric alias, MLflow run and exact version artifact against the approved MLflow and BentoML payloads. Both historical epochs 1 and 3 match the baseline. Rehearsal deliberately starts at epoch 1 so the full sequence can be exercised. An alias alone cannot establish the authorized generation.
2. **Migrate** confirms that the old adapter can write on its disposable copy, freezes alias inserts, updates and deletes there, then verifies the same writer fails. Only the separate destination starts with its copied alias removed. Fresh scripted rehearsal decisions bind the approved bundles. Child processes exit inside a transaction and immediately after commit. The retry must return the same generation. Lost MLflow acknowledgement requires readback without repeating the alias mutation.
3. **Shadow** loads both pinned BentoML handles, replays the entire follow-up cohort and verifies the paired score digest. Each feature vector and timestamp must match the frozen case. No shadow request counts as treatment.
4. **Canary** serves real model scores on historical vectors over loopback HTTP. The caller supplies an index and ephemeral credential. Wrong credentials, tenant, domain or target get HTTP 403. A stable hash assigns 10% of source units to the challenger. The assignment ledger checks each observed model and the eight-response cap independently of the release journal. Repeated requests are idempotent until the stop. A ninth challenger and a post-stop retry must both receive HTTP 409. A separate 50% A/B protocol stays paused. The report shows the source-level ratio diagnostic and how many targets cross arms. Shared targets veto randomized exposure. No causal estimate follows from this replay.
5. **Recover** checks the baseline against the completed cohort after delayed feedback, links the stop receipt to a fresh decision and switches every subsequent request to the baseline. The first response must reproduce its historical artifact and score within five seconds of the eighth challenger commit. Each treated attempt needs a remedy. A stale epoch-1 proposal must remain invalid after the alias returns to the original version.

The runner verifies the receipts and immediately replays the completed plan with zero additional phase executions. Only aggregate evidence and digests survive normal cleanup. The integration test tampers with its own receipt copy and requires rejection.

This is a single-process routing exercise with real SDKs, historical traffic and simulated disclosure delays. The measured revert time is one observation. The SQLite freeze covers the retired alias adapter on the copy. Administrative access, cloud credential rotation, remote traffic controls, distributed caps and hosted tenant isolation remain separate deployment work.
