# Check a version-pinned training handoff on WSL2

This optional check automates the [attended operator protocol](attended-edge.md) with disposable loopback storage. It compares the resulting candidate and evaluation with a trusted [File image run](file_image.md). It leaves the scheduled loop and its active model unchanged.

## Run locally

From Lifelong, first run the File image exercise and keep `$out/build.json` from that shell. Use the scheduler interpreter with boto3, an adjacent Temporal checkout, the pinned Bitcoin Alpha file and the cached RustFS image identified in `src/mle_platform/loop/versioned_s3.py`. The Linux user needs local Docker access. Keep the work directory on a private Linux filesystem.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export STAGED_EDGE_PYTHON="$PWD/.artifacts/automation/scheduler/bin/python"
export STAGED_EDGE_SOURCE="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
export STAGED_EDGE_REFERENCE="$out/build.json"
"$STAGED_EDGE_PYTHON" -B tools/staged_edge.py "$STAGED_EDGE_SOURCE" \
  "$STAGED_EDGE_REFERENCE" --allow-local-stage > "$out/staged-edge.json"
python -B -m pytest tests/unit/test_staged_edge.py
```

The test suite runs the live check again when both source and reference variables are set. Without them, the offline tests cover an incomplete preflight, a substituted manifest and an inconsistent candidate.

## What a pass establishes

1. The controller creates a temporary RustFS container on loopback with data in tmpfs. Synthetic reads, cross-domain denials, object retention, version checks and competing conditional writes must all pass before the controller stages real rows.
2. A private, versioned bucket receives the two projected features and the eligible label for each of 19,413 training rows. The controller writes a later marker over the same key. A 900-second local STS session can still read the original version and verify its bytes. Latest, the other version, overwrite, deletion and listing must each return HTTP 403 `AccessDenied`. A second pinned read and a two-version inventory confirm the original remains intact.
3. Storage shuts down. The controller gives only the pinned input, output path, manifest and local job ID to a separate Python operator process with an empty environment. It checks the console receipt independently of the returned files and recomputes the candidate and held-out evaluation locally. The File image reference must agree before collection. A second collection must fail and leave the original acceptance unchanged.
4. The private temporary work directory is removed on normal exit. The aggregate report contains digests, counts and scores. Trial and version digests change with each fresh run. The observed Brier score was 0.1036871140 across 4,705 resolved rows, excluding three pending labels.

The operator runs under the same Linux account. Process separation exercises the handoff protocol and provides no independent user identity or filesystem sandbox. The host controls the local object store and credentials. This check makes no hosted submission, remote transfer or promotion.
