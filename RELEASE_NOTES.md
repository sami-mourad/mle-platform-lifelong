# v0.2.0 • Evidence and recovery

The [release watch](docs/operator-handoff.md) can compare a staged model against a confirmed baseline and publish after an explicit vote. New exercises check [File returns](docs/file-return.md) and [blinded reviews](docs/review-cohort.md). The [Windows diagnostic](docs/windows-continuity.md) distinguishes task health from a verified sign-in trigger.

The optional [Kubernetes rehearsal](docs/kind-rehearsal.md) compares a replacement Pod with Dagster. The SynthAML release store now requires local POSIX hard links for create-only history and rejects symlinked history and pointer files.

Added a [per-target release watch](docs/release-watch.md) and separate Windows event checks. Expiry requests manual review. A new training projection is required for candidate staging. New studies record profiler identity. See the [scientific review](docs/scientific_review.md) and [local action simulation](docs/local-actions.md).

The [daily service](docs/automatic-replay.md) now requires the pinned [RustFS image](docs/guarded-storage.md). Cache it before upgrading. Check the current day with `operations.py check` and use `qualify` to compare an older result in isolation. Added OTTO action retrieval, a blinded offline trial, local Terraform and identity tests, and CPU File and Airflow rehearsals.

Added [opt-in WSL2 automation](docs/automatic-replay.md), loopback release and recovery checks, signed-rating File workers and two-rank CPU recovery. The daily sensor uses a new private Dagster instance. Existing operator approvals remain manual. Keep automatic run directories sealed. The SDK and infrastructure extras now include the locally tested cryptography 48 and Redis 6.4 versions. The [local identity probe](docs/local-identity.md) observed forbidden reads succeeding on the tested emulator.

Added an opt-in [real-data SDK replay](docs/signed-rating-loop.md) with operator review, verified cold serving, an isolated Dagster job and cross-domain research trials.

Start with the [release drill](docs/release-drill.md). Training now stages candidates only. Remove automatic promotion parameters and supply a label cutoff. See [breaking API changes](docs/policy.md). Serving now pins the loaded Bento object per admission and records referrals separately. The trusted local SQLite drill has its own state and cannot migrate the older SDK pointer.

# v0.1.1 — Green CI and Optional Dagster Boundary

Patch release of the bounded SynthAML minimum integration.

This release preserves the v0.1.0 feature and lifecycle contracts while:

- satisfying the public Ruff, formatting, mypy, and pytest gates;
- making optional Dagster Definitions loading safe when Dagster is absent or
  exposes an incompatible API; and
- aligning the README validation status with the green main branch.

No feature-schema, model-release-contract, or serving-policy change.

## Validated path

- dependency-light platform lifecycle;
- real Repository 1 schema and snapshot bridge;
- Feast feature-store boundary;
- MLflow training and registry boundary;
- BentoML artifact/runtime boundary;
- Evidently monitoring boundary;
- immutable release activation;
- fail-closed feature retrieval;
- prediction-trace persistence; and
- synthetic SDK release journey.

## Architecture

Repository 1 owns point-in-time feature correctness. Repository 2 owns model promotion, release identity, serving, traceability, and monitoring policy. The boundary is versioned and executable.

## Explicit non-claims

This release does not claim multi-node production deployment, high availability, production IAM, high-concurrency online storage, production-scale throughput, or load-tested HTTP service.

## Unreleased local verification

The Windows client checks daily settlement after a verified launch. See [startup evidence](docs/windows-continuity.md). The [public command checks](docs/public-commands.md) identify older tags missing the new launchers. The [File exercise](docs/file-return.md) measures the interrupted trainer, resumed trainer and evaluator. The [queue check](docs/queue-surge.md) compares six independent results with the original evaluation. The optional [session expiry test](docs/infra-rehearsal.md) exercises a synthetic local identity and a 900-second credential.
