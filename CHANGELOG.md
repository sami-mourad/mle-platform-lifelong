# Changelog

All notable public changes to this project are documented here.

## [0.2.0]

Compare candidates as outcomes mature, require a separate approval and rehearse recovery. Training only stages a candidate. See [changed callers](docs/policy.md). The local SDK exercise pairs with Temporal 4.0.0.

The optional [BatchScope audit](docs/public-commands.md) checks available labels before fitting. The [local rehearsal](docs/release-drill.md) verifies five prediction receipts through a release change and recovery. The installed `mle-audit` command now accepts a checkout path.

## [0.1.1]

The [previous release](RELEASE_NOTES.md) separated the optional Dagster integration from the core checks.

## [0.1.0] — 2026-07-26

### Added

- Contract-first SynthAML project adapter and cross-repository validation.
- Dependency-light release and serving lifecycle.
- Feast, MLflow, BentoML, and Evidently integration boundaries.
- Immutable release manifests, promotion policy, compensation, and rollback.
- Fail-closed feature retrieval and append-only prediction traces.
- Isolated minimum-integration gates for constrained local environments.
- Public architecture, validation, operations, and release documentation.
