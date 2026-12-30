# Lifelong MLE platform

Companion versions · [batchscope v0.1.0](https://github.com/sami-mourad/batchscope/tree/v0.1.0) · [temporal-mle-data-contract v4.0.0](https://github.com/sami-mourad/temporal-mle-data-contract/tree/v4.0.0)

[![CI](https://github.com/sami-mourad/mle-platform-lifelong/actions/workflows/ci.yml/badge.svg)](https://github.com/sami-mourad/mle-platform-lifelong/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12–3.13](https://img.shields.io/badge/Python-3.12%E2%80%933.13-blue.svg)](pyproject.toml)

Lifelong evaluates model candidates, records approvals, serves predictions and connects them to delayed outcomes. Run a small offline drill with Python alone or follow public signed ratings through Feast, MLflow and BentoML.

Check the [commands available in your checkout](docs/public-commands.md) before following the examples. Earlier tags lack some of these commands.

## What changed the decision?

These local replays ask different questions. The results below apply to the linked cohorts and protocols. The release policy can keep the incumbent even when an average improves.

| Study | Observed result | Decision or tradeoff |
| --- | --- | --- |
| [Bitcoin Alpha](docs/signed-rating-loop.md) · simulated label delays | On 1,390 fixed cases, Brier loss fell by 0.03727 versus the baseline after disclosure. The challenger referred 42 cases. | **HOLD** with 25 labels pending, then **RECOMMEND**. A separate vote authorizes the change. |
| [UCI Gas Sensor Array Drift](docs/gas-drift.md) | Refitting raised pooled accuracy from 44.4% to 79.5% on 13,465 later readings. | Final accuracy on 80 retained early readings slipped from 93.75% to 90%. |
| [H&M](docs/purchase-days.md) · 21 days | For returning buyers, weekly recall@12 reached 9.32% versus 1.64% for popularity. | **HOLD**. Only 21 of 831 cold buyer–item pairs reached the ranker. |
| [OTTO](docs/otto.md) · session sample | Next-click recall@20 reached 18.48% versus 0.75% for popularity. | **HOLD**. Across 818 cold prefixes, retrieval found no relevant item for any action. |
| [Bitcoin Alpha feature research](docs/edge-ideation.md) | Temporal used paper and schema retrieval with local Qwen via Ollama. Adding two rate features reduced pooled Brier loss by 0.001287 versus expanding history on 4,708 later ratings. | **REJECT**. The candidate lost to that control in two of four periods. |

[SynthAML](https://github.com/sami-mourad/temporal-mle-data-contract/blob/v4.0.0/docs/partition-profile.md) exercises the snapshot contract and a separate full transaction profile. [OpenML mammography](docs/DATASET.md) is an optional integration smoke test.

## What survives a failure?

- **Interrupted learning.** [Three recovery runs](docs/learning-recovery.md) reproduced the uninterrupted trainer’s final state and all 1,847 held-out probabilities exactly.
- **Lost acknowledgement.** The [cutover drill](docs/cutover.md) reads the MLflow alias back before another write. Retrying a committed change must return the same generation.
- **Missing or stale features.** The [BentoML and Redis load test](docs/serving-load.md) requires a durable referral without a score. It also checks for missing and duplicate prediction receipts.

## Verify the three checkouts

With Python 3.12 or 3.13 and the three sibling directories named `batchscope`, `temporal-mle-data-contract` and `mle-platform-lifelong`, run this command from Lifelong. It needs only Python's standard library.

```bash
python3 -ISB tools/check_public_commands.py --batchscope ../batchscope
```

Expect 409 eligible outcomes in the standalone BatchScope example. The separate temporal fixture admits 32 training cases and 16 later cases, four pending. The release drill verifies five prediction receipts across three simulated releases. No live approval is issued.

### Run the local stack

From this checkout with Temporal beside it, use `make up` on Linux x86-64 or WSL2 with GNU Make and Python 3.12 or 3.13 including venv. In a second terminal use `make stack-status` and `make down`. The first run downloads dependencies and builds MinIO. For a single command with automatic teardown use `make up-check`. The [walkthrough](docs/local-stack.md) covers the synthetic fixtures, local Terraform, Dagster, Feast and a third dataset.

For a technical review, start with the [eight acceptance criteria](docs/acceptance.md), [concurrent serving measurements](docs/serving-load.md) and a [feature proposal that failed shadow evaluation](docs/edge-ideation.md). The separate [attended GPU exercise](docs/colab-job.md) starts by generating a notebook locally.

## How a release changes

```mermaid
flowchart TD
    T[Temporal · training snapshot] --> C[Fit candidates]
    T --> E[Compare on the same later cases]
    C --> E
    E -->|Recommend| A{Operator approves?}
    E -->|Hold or reject| K[Keep current release]
    A -->|Yes| L[Record release and reconcile alias]
    A -->|No| K
    L --> S[Serve a pinned version]
    S --> R[Trace and join delayed labels]
    R -->|Incident| D[Reassess recovery candidate]
    D --> A
    L -. Confirmed upgrade .-> W[Check release age]
    W -->|Overdue| V[Request review]
    V -->|Training unchanged| N[Wait for a new snapshot]
    V -->|New training data| I[Stage isolated candidate]
    I -->|Bound operator history| E
    I -->|Unbound| U[Keep isolated]
```

The arrows show the signed-rating workflow. The [release watch](docs/release-watch.md) can stage a new model when the deadline and training data both warrant it. With a [bound operator history](docs/operator-handoff.md), Dagster then compares both models on the same later cases. Publication requires a separate vote on the exact proposal. The [daily replay](docs/automatic-replay.md) exercises the historical lifecycle with scripted approvals. It cannot reset the watch.

## Run the whole loop automatically on WSL2

The automatic HTTP rehearsal also needs a sibling `applied-ml-systems-lab` checkout. The offline drill above runs independently.

The [daily replay guide](docs/automatic-replay.md) covers the opt-in user service, Windows sign-in, pause, recovery and removal. Once installed, run `python3 -I operations.py status` and `python3 -I operations.py check --windows`. After a normal Windows sign-in, the client records the launch and checks daily settlement. Use `python3 -I operations.py windows-receipts` to read the saved evidence and [`check --after-logon`](docs/windows-continuity.md) to verify the launch separately. Omit `--windows` on Linux. New days require [storage isolation and native conditional writes](docs/guarded-storage.md). The historical exercise uses local SDKs, disposable stores, scripted approvals and an injected withdrawal. See the [HTTP release rehearsal](docs/cutover.md), [operating experiments](docs/operating-study.md) and [CPU recovery comparison](docs/learning-recovery.md).

For an independent review, build the [offline kit](docs/field_trial.md). The separate [OTTO retrieval study](docs/otto.md), [File image](docs/file_image.md), [Terraform and identity checks](docs/infra-rehearsal.md), [Airflow request check](docs/airflow-rehearsal.md) and [real Pod recovery](docs/kind-rehearsal.md) run on demand. They require no modification to automatic release authority.

## Run a public dataset through the SDKs

With the SDK environment and the Temporal checkout beside this repository, run

```bash
python tools/fetch_replay.py snap
python run_real.py demo
```

The [signed-rating walkthrough](docs/signed-rating-loop.md) covers installation, optional operator approvals, loopback HTTP, Dagster and cold replay. It uses real ratings with simulated label delays and an injected withdrawal. Training registers two models and leaves the champion unset. Each run has its own Feast, MLflow and BentoML stores. Also see [gas drift](docs/gas-drift.md), [purchase retrieval](docs/purchase-days.md) and [local infrastructure](docs/local-infrastructure.md).

## Run a release drill in one command

Use Python 3.12 or 3.13 on Linux or WSL2. Keep this checkout alongside [temporal-mle-data-contract](https://github.com/sami-mourad/temporal-mle-data-contract), with its `src/temporal_reference` package present. From this checkout run

```bash
python3 -IS run_loop.py demo
```

This works offline with the standard library. Each run creates a new directory under `.artifacts/`. The drill uses synthetic cases, a local File worker, simulated approvals, SQLite and a file standing in for the registry alias. It never touches your SDK registry.

| What you see | What changed |
| --- | --- |
| **HOLD** | Four outcomes are pending. All 16 cases remain in the comparison. |
| **RECOMMEND** | All outcomes arrived. A separate simulated reviewer approves generation 2. |
| **REJECT** | The weaker alternative fails. Generation 2 continues serving. |
| **RECOVER** | A corrected label and an injected incident trigger review. A freshly approved baseline returns as generation 3. Four earlier attempts still need follow-up. |
| **VERIFIED** | A cold replay reproduced all five receipts, including a referral and a request that retained the previous model through a reload. |

**Only have this repository?** Run `python3 -IS run_loop.py evaluate examples/paired.json`. A returned `HOLD` is a valid decision. Invalid evidence exits nonzero. Replace the sample with your two sets of probabilities and case labels.

Use the [operator guide](docs/release-drill.md) to verify receipts, review your own JSONL, profile a learner under load or run the optional Dagster job. The [policy migration](docs/policy.md) covers candidate-only MLflow training. See [checkpoint recovery](docs/checkpoints.md), [File worker](docs/worker.md) and [the design argument](docs/time-evidence-recovery.md) for extension points. For a first contribution, add a counterexample to [the release tests](tests/loop/) and describe the invariant it exercises in your PR. See [CONTRIBUTING](CONTRIBUTING.md).

## Historical v0.1.1 integration evidence

The published integration sequence passed its defined gates at that revision.
Public source-quality and lifecycle checks run through GitHub Actions,
and the committed release summary records the bounded integration evidence.

| Boundary | Status |
|---|---|
| Dependency-light lifecycle core | Passed |
| Temporal snapshot contract | Passed |
| Feast integration | Passed |
| MLflow registration and training | Passed |
| BentoML model artifact/runtime | Passed |
| Evidently monitoring | Passed |
| Synthetic release journey | Passed |
| Full distributed production deployment | Not claimed |

Use the corresponding GitHub Actions run and a reviewed summary from clean tagged checkouts when assessing a published release. Local logs can contain machine-specific paths.

## System boundary

| Project | Owns | What crosses the boundary |
| --- | --- | --- |
| [Temporal](https://github.com/sami-mourad/temporal-mle-data-contract) | Event time, label availability, corrections and feature mathematics | A point-in-time snapshot and a separate identity for its training rows |
| BatchScope, optional | Distribution and support within eligible binary outcomes | A profile checked against Temporal's reconstruction. It carries no deployment permission. |
| Lifelong | Candidate fitting, comparison, approval, serving and trace history | The version used for each request and the evidence for the next decision |

The standalone path uses `temporal_reference`. SDK integration uses `temporal_mle` from the `temporal-mle` distribution. The full historical HTTP exercise also uses a sibling `applied-ml-systems-lab` checkout. Check local dependencies with `python3 -I operations.py doctor`. See the [scientific comparison](docs/scientific_review.md), [AWS API simulation](docs/local-actions.md) and [storage controls](docs/guarded-storage.md).

## SDK and development setup

### 1. Core lifecycle proof

```bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'

mle-audit .
make synthaml-core
```

This compiles the source, audits package boundaries, runs dependency-light tests, activates an immutable local release, retrieves a feature vector in contract order, records a prediction trace, and proves fail-closed behavior for an incomplete vector.

### 2. Real cross-repository bridge

Keep both repositories under one parent directory. Generate a fresh Parquet snapshot with Temporal’s [SDK exercise](https://github.com/sami-mourad/temporal-mle-data-contract/blob/main/docs/policy.md) before running the bridge.

```bash
python -m pip install -e '.[synthaml-core]'
python -m pip install -e ../temporal-mle-data-contract

make synthaml-bridge \
  REPO1=../temporal-mle-data-contract \
  SYNTHAML_SNAPSHOT=../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

The bridge rejects package/schema drift, duplicate feature grain, the wrong schema version, and absent, null, or nonnumeric model inputs.

### 3. SDK boundaries

```bash
python -m pip install -e '.[synthaml-sdk]'

make synthaml-sdk \
  REPO1=../temporal-mle-data-contract
```

Feast, MLflow, BentoML, and Evidently run in isolated subprocesses. A missing dependency fails its requested SDK gate.

### 4. Complete minimum integration

```bash
make synthaml-all \
  REPO1=../temporal-mle-data-contract \
  SYNTHAML_SNAPSHOT=../temporal-mle-data-contract/data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet
```

To record a new local candidate review, run

```bash
make release-evidence
```

The default snapshot is Temporal’s `data/demo/candidate-01/data/13_final_feature_snapshot_table.parquet`. Pass `SYNTHAML_SNAPSHOT` for a different run. Read the new `review.json` and keep the raw gate logs private. The [release guide](evidence/README.md) distinguishes working copies from clean matching tags.

## Architecture

| Layer | Responsibility | Primary paths |
|---|---|---|
| Contracts | feature, release, request, response, and trace schemas | `contracts/`, `src/mle_platform/contracts/` |
| Project adapter | Workload-specific training, serving and monitoring | `src/mle_platform/projects/synthaml/`, `src/mle_platform/projects/edge_sign/` |
| Platform core | promotion, release, retrieval, runtime, decision, trace | `src/mle_platform/{release,serving,monitoring}/` |
| External adapters | Feast, MLflow, BentoML, Evidently | `src/mle_platform/{feature_store,registry,monitoring}/` |
| Orchestration | framework-light functions plus Dagster topology | `src/mle_platform/orchestration/` |
| Verification | isolated gates, audits, examples, release summaries | `tools/`, `tests/`, `examples/`, `evidence/` |
| Infrastructure | local Compose and AWS foundation | `docker-compose*.yml`, `infra/` |

### Release authority

The legacy SDK service resolves one immutable release manifest. A model-registry alias alone cannot deploy a model. Because the MLflow alias and active release pointer cannot share a transaction, activation uses compensation while the active manifest remains the serving authority.

### Fail-closed serving

Missing, ambiguous, or schema-incompatible features are not silently replaced with zeroes. The request returns an explicit degraded/manual-review outcome rather than an invalid probability.

### Monitoring authority

Evidently produces monitoring evidence. A separate platform policy converts drift, label maturity, and performance into bounded operational states such as `healthy`, `investigate`, or `no_data`.

## Dependency profiles

| Extra | Purpose |
|---|---|
| `dev` | tests, linting, typing, pre-commit |
| `synthaml-core` | Parquet snapshot bridge |
| `synthaml-sdk` | Feast, MLflow, BentoML, Evidently |
| `orchestration` | Dagster |
| `mlflow-server` | MLflow in the local Compose services |
| `infra` | PostgreSQL, Redis, and object-store clients |
| `full-platform` | all optional runtime capabilities |

## Reviewer path

1. Read [`docs/architecture/OVERVIEW.md`](docs/architecture/OVERVIEW.md).
2. Inspect [`contracts/synthaml/feature_contract_v4_0_0.json`](contracts/synthaml/feature_contract_v4_0_0.json).
3. Run or read the [SynthAML hosting example](examples/synthaml_hosting_thin_slice.py).
4. Review `release/`, `serving/`, and `monitoring/` before the external SDK adapters.
5. Follow the complete command sequence in [`docs/guides/SYNTHAML_DEMO.md`](docs/guides/SYNTHAML_DEMO.md).
6. Read [`VALIDATION.md`](VALIDATION.md) for claim boundaries and evidence policy.

The documentation authority map is in [`docs/README.md`](docs/README.md).

## Honest scope

The measurements cover individual local environments. Multi-node availability, cloud identities, high concurrency and production cost need separate deployment tests. A local recovery drill measures only its stated failure mode.

## License

Source code and documentation are released under the [MIT License](LICENSE). Demonstration datasets and third-party dependencies retain their own terms. The full SynthAML dataset is excluded.
