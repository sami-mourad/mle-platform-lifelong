# Documentation Map

Start with [the local stack](local-stack.md), [acceptance checks](acceptance.md), [load measurement](serving-load.md), [shadow evaluation](edge-ideation.md) and [the attended GPU protocol](colab-job.md).

Start with the workflow that matches your question. The SDK integration guides cover SynthAML. The signed-rating walkthrough and service guides cover the repeatable local deployment exercise.

## Start here

| Question | Authoritative document |
|---|---|
| What does the platform do? | [`../README.md`](../README.md) |
| How is it structured? | [`architecture/OVERVIEW.md`](architecture/OVERVIEW.md) |
| Which examples work with my version? | [Check local commands and tags](public-commands.md) |
| How does a burst of work drain? | [Six evaluation steps](queue-surge.md) |
| How do I run the signed-rating SDK workflow? | [Operator walkthrough](signed-rating-loop.md) |
| What runs unattended? | [Daily exercise](automatic-replay.md) and [Windows continuity](windows-continuity.md) |
| When does one model need attention? | [Review deadline and training eligibility](release-watch.md) |
| How do I review a staged model? | [Compare and publish](operator-handoff.md) |
| How do I check a returned model? | [Recover an interrupted transfer](file-return.md) |
| How do I collect an independent review? | [Blinded exercise](review-cohort.md) |
| Does periodic training improve the scores? | [Paired comparison](scientific_review.md) |
| What can LocalStack establish here? | [Action conditions](local-actions.md) and [storage tests](guarded-storage.md) |
| How does Pod recovery compare with Dagster? | [Kubernetes rehearsal](kind-rehearsal.md) |
| Which package notices were found? | [Environment inventory](license-inventory.md) |
| How do the SynthAML repositories integrate? | [`architecture/SYNTHAML_INTEGRATION.md`](architecture/SYNTHAML_INTEGRATION.md) |
| How does release activation work? | [`architecture/RELEASE_LIFECYCLE.md`](architecture/RELEASE_LIFECYCLE.md) |
| How do I run the SynthAML demo? | [`guides/SYNTHAML_DEMO.md`](guides/SYNTHAML_DEMO.md) |
| What has actually been validated? | [`../VALIDATION.md`](../VALIDATION.md) |
| What is intentionally unfinished? | [`ROADMAP.md`](ROADMAP.md) |

## Architecture

- [`architecture/OVERVIEW.md`](architecture/OVERVIEW.md) — layers, control plane, data plane, and extension points.
- [`architecture/BOUNDARIES.md`](architecture/BOUNDARIES.md) — payload and authority boundaries.
- [`architecture/CAPABILITY_MAP.md`](architecture/CAPABILITY_MAP.md) — reusable capabilities versus current adapters.
- [`architecture/FAILURE_MODES.md`](architecture/FAILURE_MODES.md) — expected behavior and recovery.
- [`architecture/RELEASE_LIFECYCLE.md`](architecture/RELEASE_LIFECYCLE.md) — promotion, activation, compensation, and rollback.
- [`architecture/ADRs/`](architecture/ADRs/) — accepted architectural decisions.

## Operations and evidence

- [`operations/RUNBOOK.md`](operations/RUNBOOK.md) — local service and recovery procedures.
- [`DATASET.md`](DATASET.md) — dataset provenance and redistribution boundaries.
- [`../evidence/README.md`](../evidence/README.md) — release-evidence policy.
- [`reviews/PLATFORM_READINESS.md`](reviews/PLATFORM_READINESS.md) — high-leverage findings from the consolidation review.

## Engineering principles

- [`engineering/REVIEW_PRINCIPLES.md`](engineering/REVIEW_PRINCIPLES.md) — the repository-review method used to distinguish scaffolding from capability.

Documents under this tree describe the current repository. Keep temporary working notes and generated evidence outside version control.
