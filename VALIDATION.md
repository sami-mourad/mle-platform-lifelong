# Validation and Evidence

See [local acceptance criteria](docs/acceptance.md) for the current working-tree checks, deployment boundaries and remaining provider evidence. The original import record below describes its historical release only.

## Minimum integration status

Before the initial Git import, the maintainer completed the full bounded integration sequence in a Python 3.13 environment:

| Gate | Result |
|---|---|
| `00_environment_core` | Passed |
| `01_compile` | Passed |
| `02_overlay_verify` | Passed |
| `03_repository_audit` | Passed |
| `04_core_tests` | Passed |
| `05_hosting_thin_slice` | Passed |
| `10_environment_bridge` | Passed |
| `11_cross_repository_contract` | Passed |
| `20_environment_sdk` | Passed |
| `21_feast_boundary` | Passed |
| `22_mlflow_boundary` | Passed |
| `23_bentoml_boundary` | Passed |
| `24_evidently_boundary` | Passed |
| `25_sdk_release_demo` | Passed |

This establishes the **minimum local integration claim**: the real Repository 1 contract can cross into Repository 2, and the Feast, MLflow, BentoML, and Evidently adapters execute through their isolated boundaries.

## Reproduce a release check

Follow the [evidence guide](evidence/README.md). From this repository, run `make release-evidence` after generating the Temporal candidate fixture. The command allocates a private directory for every run. No existing release is overwritten. Its default mode evaluates a working candidate. To qualify a tagged pair, request the exact Lifelong tag in `RELEASE_VERSION` and use matching clean local checkouts.

GitHub Actions remains the separate check of the hosted environment. Verify the sibling repository, heavy SDKs and the source snapshot recorded in the local summary. Keep raw gate logs, models, feature tables and registries outside the shared report.

## Evidence levels

| Level | Proof | Claim enabled |
|---|---|---|
| L0 | compile, source verification, repository audit | coherent package and contracts |
| L1 | dependency-light hosting thin slice | release and serving state machine |
| L2 | real Repository 1 snapshot bridge | executable cross-repository contract |
| L3 | isolated SDK integrations | locally hosted SynthAML integration |
| L4 | live HTTP score against a real active release | local service proof |
| L5 | Dagster/Compose and operational drills | deployment evidence |

The minimum release ends at L3. L4 and L5 are useful follow-on evidence but should not delay publication.

## Claim boundary

Passing L0–L3 does not prove cloud deployment, high availability, production IAM, load capacity, multi-writer durability, or disaster recovery. These are separate operational gates and are not implied by importing their supporting SDKs.
