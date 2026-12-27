# What the local evidence supports

The reference lifecycle consumes small immutable payloads without importing a training SDK. Temporal owns event time, label availability, revisions and feature generation. BatchScope is an optional upstream processor. Lifelong owns model comparisons, approvals, serving, scheduling and recovery. SDKs live behind adapters. The Windows task, user unit, credentials, schedule and local datasets belong to an installation. Their behavior needs separate evidence on each machine.

## Reproduce a claim

| Question | Test or demonstration | Boundary |
| --- | --- | --- |
| Can changes be checked independently? | Run the hook, Ruff, mypy and SDK steps in each repository's CI workflow. The standalone commands use Python with site packages disabled. | Pydantic validates service, configuration and manifest boundaries. The small standard-library payloads use explicit validators. Workflow success in a local checkout does not establish hosted branch protection. |
| Can late labels leak into learning? | In Temporal use `docs/partition-profile.md`. Compare with [Gas Drift](gas-drift.md) across the nine subsequent batches. | Simulated SynthAML disclosure dates and ordered gas batches support different questions. |
| Can a number be reconstructed? | Temporal's generated trajectories and historical moment tests use row-wise references. Run its sample entropy and spectral tests. Exercise the release transitions below. | Tests cover the declared geometry and schedules. They do not prove liveness under arbitrary failures. |
| Can an unsafe score escape? | Run the [serving tests](../tests/synthaml_overlay/test_serving_application.py), [Feast integration](../tests/synthaml_overlay/test_feast_adapter_integration.py) and [MLflow recovery](../tests/synthaml_overlay/test_alias_recovery_sdk.py). | Single-host, cooperative controller and trusted local storage. |
| Can operations be verified? | Run the [stack](local-stack.md), [Windows check](windows-continuity.md), [watch](release-watch.md) and [attended job](colab-job.md). | A synthetic authorization test, actual Windows trigger and collected GPU job are separate observations. |
| What is the measured cost of a request? | [Locust, Redis and BentoML](serving-load.md) provide all six rounds per run. Temporal records high-water memory by partition. | One host, simulated concurrent load, and separate offline timing. |
| Can someone add a dataset? | Run `make up-check` and replace the [session-ranking adapter](local-stack.md#add-a-third-dataset). | Linux x86-64. Hardware portability and external user adoption require separate observations. |
| Can a research idea be rejected? | Reproduce the [four chronological cohorts](edge-ideation.md) from the pinned model proposal. | Retrieval and fitting issue no approval. Existing decisions, processing budgets and serving pointers are untouched. |

## Serving and recovery

The default SynthAML API requires event timestamps from the companion Feast adapter. Every feature must be present and finite, the returned entity and contract must match, and all features must belong to one snapshot. For the default Feast path, require stored second + 1 second ≤ requested evaluation ≤ admission time ≤ stored second + allowed age. The extra second accounts for timestamp truncation and can refer a very fresh vector to review. Check the full view and feature names. Use an immutable versioned view with at most one snapshot per entity per second. The store cannot attest to subsecond revisions or verify its deployment independently of the configured schema. The separate event-time auditors retain their original precision. The initial allowed age is 300 seconds, matching one example bin. Configure `SYNTHAML_MAX_AGE_SECONDS` between 1 and 86,400 according to the feature contract. A missing clock or stale feature produces a durable manual referral. A future evaluation is invalid input. Offline fixtures without the age policy exercise only value and identity checks.

The controller requires an exact versioned MLflow URI matching the model and version. It serializes managed writers on the local Linux filesystem. Before changing an alias it persists the old and proposed identities. Readiness and new manifest admissions close during the transition. An admitted request retains its pinned release. A registry change and a filesystem replacement are separate writes and can temporarily disagree. Only the verified pointer determines recovery. A controller reads both sides, compensates a move without a new pointer, removes a failed first alias, or confirms a completed replacement. Failed recovery leaves the barrier in place. A linked file left by an interrupted publication cannot serve as a rollback target without prior confirmation.

Use the matching trusted registry and release directory with `ReleaseController.recover()` after a failure. Keep MLflow tracking and registry URIs aligned. Preserve the transition and immutable history until reconciliation completes. An unrelated alias version requires operator investigation. Programs writing MLflow outside this protocol and a storage administrator modifying files bypass this local guarantee. The separate signed-ratings authority records recovery as another epoch.

From a matched SDK installation run

```bash
python -m pytest -q tests/unit/test_manifest_concurrency.py tests/synthaml_overlay/test_release_controller.py tests/synthaml_overlay/test_serving_application.py tests/synthaml_overlay/test_fastapi_service.py
python -m pytest -q tests/synthaml_overlay/test_alias_recovery_sdk.py
python -m pytest -q tests/synthaml_overlay/test_feast_adapter_integration.py
```

The synthetic stack is separate from the long-running service. `make clean` removes development caches and build outputs only. It preserves datasets, tracking stores, the scheduler and installed evidence.
