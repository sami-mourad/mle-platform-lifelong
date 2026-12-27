# Contributing

Show which decision changes and add a test for the failure mode you are addressing.

1. Start from a failing test, an explicit invariant, or an accepted ADR.
2. Keep workload-specific assumptions under `src/mle_platform/projects/`.
3. Call reusable computation from orchestration code.
4. Keep external SDK behavior behind adapter boundaries.
5. Add failure-path coverage for schema drift, incomplete vectors, partial writes, fallback, compensation, and rollback.
6. Update the runbook or validation document when operational behavior changes.
7. Do not add infrastructure solely because it appears in common MLOps diagrams.

Run these checks before opening a change.

```bash
make lint
make type
make test
make audit
```

Changes to public contracts require a versioned schema and a migration note.
