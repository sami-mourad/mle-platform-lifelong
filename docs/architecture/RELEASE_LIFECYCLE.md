# SynthAML release lifecycle

This page covers the SDK adapters and legacy single-writer file controller. See [candidate policy](../policy.md) for migration and the [README](../../README.md) for the separate transactional replay.

## Candidate

The training service validates the feature snapshot, excludes labels that are not available by the maturity cutoff, trains through the registry adapter, and returns a complete release candidate identity.

## Promotion

`PromotionPolicy` evaluates required metrics using explicit higher-is-better or lower-is-better direction. A candidate is rejected when:

- a required metric is missing or nonfinite;
- an absolute threshold is not met; or
- regression against the incumbent exceeds the configured allowance.

Training returns a recommendation. Passing this gate never changes an alias or serving state.

## Activation

Only a separately authorized operator may invoke the legacy release controller. The caller is responsible for authorization. The controller coordinates two independent control planes.

1. the model-registry alias;
2. the immutable release repository and active pointer.

Activation order:

```text
validate the candidate and serialized bytes
→ remember prior active release
→ move registry alias to approved model version
→ publish immutable release history
→ atomically replace active-release pointer
```

These writes use separate stores. If manifest publication fails after the alias moves, the controller attempts to restore the prior alias when available. At bootstrap or on an ambiguous acknowledgment, inspect both stores before retrying. Serving remains manifest-driven.

## Serving

The serving application loads the active manifest and uses the manifest’s:

- ordered feature list;
- feature-schema version;
- model artifact identity;
- decision threshold;
- release ID.

The prediction trace records the same identity, allowing later monitoring to reconstruct which release made the decision.

## Rollback

Rollback selects an existing immutable release, moves the registry alias to its model version, and republishes that release as active. Rollback creates no new model and does not resolve `latest`.

## Future production store

The local file repository proves immutability, manifest-last publication, compensation, and rollback behavior. A multi-writer deployment should replace it with a transactional metadata service or a versioned object store with compare-and-swap semantics.
