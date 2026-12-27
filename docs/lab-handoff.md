# Signed-edge handoff to Applied ML Systems Lab

Use the lab's existing `amls_lab.runner.Phase`, `run` and `inspect_run` interfaces with a trusted, completed Lifelong signed-edge replay. The lab runner receives aggregate evidence and stores its own chained receipts. It requires a separate workspace. Keep both source checkouts and the original replay directory unchanged.

From the Lifelong checkout in the shared environment, point the two environment variables at an existing lab checkout and a verified run directory.

```bash
export PYTHONPATH="$PWD/src:$PWD/../applied-ml-systems-lab"
export LAB_EDGE_REPLAY=/path/to/completed/edge-run
python -B -m mle_platform.projects.edge_sign.lab_handoff "$LAB_EDGE_REPLAY" /tmp/edge-lab-work
python -B -m pytest tests/edge_sign/test_lab_handoff.py
```

The adapter checks the release chain and prediction receipts in read-only SQLite against `report.json` and `observed.json`. It recomputes MLflow artifact digests, BentoML payload digests and complete BentoML store digests. Only the local adapter reads prediction rows. HTTP requests made outside the scripted observation set are excluded. No model deserialization occurs.

1. **Bind** records a digest of three approved generations, deployment artifacts, the input observation digest, counts, tenant and exposure cap. The runner pauses after this phase and resumes using the same run ID.
2. **Canary** applies a 10% deterministic assignment to historical challenger attempts with a hard cap of eight. Treatment attempts must carry the approved observed model digest. Wrong tenant, ninth exposure and requests after stopping are denied.
3. **Revert** verifies the receipt and checks that the subsequent recorded generation restored the original bytes and produced at least one fallback observation. The adapter independently recomputes the simulated allocation after the lab verifies the receipt chain.

The measured replay contained 1, 1,420 and 1 historical observations in generations one through three. The eight simulated exposures are a bounded subset of the 1,420 existing challenger observations. Repeating the command verifies and reuses the lab receipts. The opt-in test modifies a temporary copy of a canary receipt and checks rejection.

The exercise made zero external requests and sent no traffic to the withdrawn challenger. The lab's synthetic linear-model lifecycle is separate from these binary model artifacts. A live deployment, routing isolation in a service mesh, and wall-clock rollback remain unverified.
