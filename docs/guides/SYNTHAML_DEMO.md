# SynthAML Minimum Integration Runbook

This runbook proves the system in bounded layers. Run each heavy SDK boundary in a fresh process; do not start the full Compose topology merely to prove the platform core.

## 0. Directory layout

```text
workspace/
├── temporal-mle-data-contract/
└── mle-platform-lifelong/
```

Use Temporal’s `bash tools/run_candidate_demo.sh data/demo/candidate-01` from its root with the SDK dependencies installed and a new destination. The expected file is

```text
data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

Confirm it:

```bash
test -f ../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

## 1. Create the environment

```bash
cd ../mle-platform-lifelong
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
```

## 2. L0–L1: platform core

```bash
make synthaml-core
```

Expected gates:

```text
00_environment_core
01_compile
02_overlay_verify
03_repository_audit
04_core_tests
05_hosting_thin_slice
```

The hosting example checks release publication, exact vector ordering, scoring, decision policy, trace persistence, and manual-review behavior without requiring the external SDKs.

## 3. L2: real Repository 1 bridge

```bash
python -m pip install -e '.[synthaml-core]'
python -m pip install -e ../temporal-mle-data-contract

make synthaml-bridge \
  REPO1=../temporal-mle-data-contract \
  SYNTHAML_SNAPSHOT=../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

The bridge checks:

- compatible package and schema identities;
- one row per feature grain;
- required entity and timestamp columns;
- exact model-facing feature availability;
- finite numeric values.

## 4. Inspect supervision columns

Before training from the real snapshot:

```bash
python - <<'PY'
import pandas as pd

path = "../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet"
frame = pd.read_parquet(path)
print(frame.shape)
print(frame.columns.tolist())
for name in ["final_outcome", "label_available_timestamp"]:
    if name in frame:
        print(name, frame[name].value_counts(dropna=False).head())
PY
```

Change target/label arguments only when the actual contract requires it. Do not encode pending labels as negatives.

## 5. L3: external SDK boundaries

```bash
python -m pip install -e '.[synthaml-sdk]'

make synthaml-sdk \
  REPO1=../temporal-mle-data-contract
```

Expected gates:

```text
20_environment_sdk
21_feast_boundary
22_mlflow_boundary
23_bentoml_boundary
24_evidently_boundary
25_sdk_release_demo
```

Each boundary runs in an isolated subprocess. A missing SDK is a failure for this profile.

## 6. Complete minimum release

```bash
make synthaml-all \
  REPO1=../temporal-mle-data-contract \
  SYNTHAML_SNAPSHOT=../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

The run stops at the first failed boundary and writes one log per gate plus `synthaml_all_gate_summary.json`.

## 7. Generate evidence

Run `make release-evidence` to check the offline commands and all gates together. Review the fresh `review.json` printed on success. Use the [release guide](../../evidence/README.md) for matching tagged checkouts and the limits of this record.

## 8. Register a candidate

Run `make synthaml-mlflow-demo` for the synthetic SDK exercise. For a separately supervised snapshot, supply the actual review cutoff and require observed availability timestamps. Do not use the feature-only fixture for this command. See [candidate policy](../policy.md).

```bash
PYTHONPATH=src:. python examples/synthaml_platform_overlay_demo.py \
  --feature-snapshot /path/to/supervised.parquet \
  --target-column final_outcome \
  --positive-label Reported \
  --negative-label Dismissed \
  --label-available-timestamp-column label_available_timestamp \
  --maturity-cutoff 2025-02-01T00:00:00Z \
  --decision-threshold 0.50 \
  --output-directory .artifacts/synthaml/mlflow-release
```

Check `overlay_demo_manifest.json` for the candidate path and recommendation. The training command leaves all aliases and active pointers unchanged.

## 9. Local API

The API requires an independently approved, published release, matching Feast repository and accessible registry. Configure it only after these exist. A training output directory alone cannot serve the model.

```bash
export SYNTHAML_FEATURE_CONTRACT_PATH=contracts/synthaml/feature_contract_v4_0_0.json
export SYNTHAML_FEAST_REPO=../temporal-mle-data-contract/feature_repo
export SYNTHAML_RELEASE_DIR=.artifacts/releases/synthaml
export SYNTHAML_PREDICTION_LOG=.artifacts/synthaml/predictions.jsonl

python -m mle_platform.projects.synthaml.service
```

In a second shell:

```bash
curl -fsS http://localhost:8000/health/live
curl -fsS http://localhost:8000/health/ready
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
curl -fsS -X POST http://localhost:8000/predict \
  -H 'content-type: application/json' \
  -d "{\"entity_id\":\"930\",\"evaluation_timestamp\":\"$NOW\"}"
```

A score is returned only when release identity, feature vector, model artifact, and request time are valid.

## 10. Optional infrastructure

```bash
make compose-core
make dagster-materialize
make compose-observability
```

The optional Compose topology has separate requirements. Its SynthAML override mounts the sibling Temporal source and feature repository read-only. Set `TEMPORAL_ROOT` if that checkout is elsewhere. Prepare the Feast registry and online store first. Any paths recorded in that configuration must resolve inside the container. The service requires the approved release and Bento artifacts in its model volume. Verify readiness separately from liveness.

## Stopping rule

For an integration release, verify the following conditions.

- L0–L3 pass.
- The sanitized gate summary identifies the Git commit.
- The README and release notes link the compatible Temporal version.
- CI passes from a clean checkout.

Distributed deployment, Kubernetes and load tests have separate acceptance criteria.
