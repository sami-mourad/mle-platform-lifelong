# Recover a File result when publication is uncertain

This optional local exercise tests what a collector can trust if the model arrives first, the receipt upload is denied, a second transfer stops halfway and a later uploader exits after committing the receipt. It uses the [signed-ratings File image](file_image.md), [versioned input](staged-edge.md) and [guarded temporary storage](guarded-storage.md). The only accepted output is a local candidate. The rehearsal never writes to a serving registry.

## Run the exercise

On Linux or WSL2 with cgroup v2 including `memory.peak`, use the same non-root account, reviewed local Docker socket, cached images, pinned SNAP archive and sibling Temporal checkout as those guides. Start from Lifelong after running the File image walkthrough in this shell. Keep its original `image` variable and trusted `$out/build.json`. The ID must agree with the reviewed image kept locally. The scheduler interpreter provides boto3.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
export STAGED_EDGE_PYTHON="$PWD/.artifacts/automation/scheduler/bin/python"
export STAGED_EDGE_SOURCE="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
export STAGED_EDGE_REFERENCE="$out/build.json"
export FILE_IMAGE_ID="${image:?use the reviewed local File image ID}"
"$STAGED_EDGE_PYTHON" -B tools/file_return.py \
  "$STAGED_EDGE_SOURCE" "$STAGED_EDGE_REFERENCE" \
  --image "$FILE_IMAGE_ID" --control "$out/controller" --allow-local-stage > "$out/return.json"
cat "$out/return.json"
receipt=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["result"]["receipt"])' < "$out/return.json")
"$STAGED_EDGE_PYTHON" -B tools/file_return.py --control "$out/controller" --verify "$receipt"
FILE_RETURN_REHEARSAL=1 python -B -m pytest tests/unit/test_file_return.py
```

The last command repeats the live experiment. Omit `FILE_RETURN_REHEARSAL=1` for offline checks. Each live execution starts new temporary storage and independent workers. Trial, container and object identifiers change. The candidate and evaluation must match the trusted File result.

## Keep the controller record

Use a new private `--control` path on a local Linux filesystem. The directory must be absent on the initial run. Omitting this option uses a temporary ledger and removes it on normal exit. Keep the returned receipt digest separately from the controller database. The verification command above compares the accepted receipt with that trusted digest and checks the bound job and provider records. It uses no Docker container, object store or network. If the original report is missing or untrusted, require independent evidence before accepting a result. Never use a digest taken from the same database under review as a trust anchor.

The ledger contains raw local Docker IDs. Keep it private. Share only the reviewed aggregate report. The database retains the plan, two provider bindings, three resource observations and the accepted receipt. Storage credentials, training rows and the model file stay outside this ledger.

## Check resource use

The normal File image command stays unchanged. This exercise wraps the exact worker command in a small Python observer inside the same immutable image. Docker uses a fixed entry point override and interactive input pipe for these measured jobs. The controller checks the observer, command arguments, image, user, mounts and limits before launch. The plan includes the observer command digest. There are no extra mounts or services.

Each worker start has its own cgroup v2 counters. The controller reads them directly in the container with `docker exec`. It checks the memory ceiling of 128 MiB, half a CPU and up to 32 processes. Each cgroup inode must be distinct to avoid counting an earlier CPU total twice. The observation records contain digests of these identifiers.

| Field under `resources.phases` | Measurement boundary |
| --- | --- |
| `checkpoint` | After the trainer has written its validated halfway checkpoint, before its forced stop. The top-level `checkpoint_usage` repeats this observation for compatibility. |
| `resume` | After the restarted trainer finishes writing the model and receipt and the worker process exits. |
| `evaluate` | After the separate evaluator writes metrics and its process exits. |

For the last two measurements the observer keeps the cgroup alive until the host records the counters and acknowledges them. An absent observation, repeated cgroup identity or unexpected limit blocks acceptance. The controller verifies all three observations against the plan and the trusted receipt again on restart. A legacy ledger without the measurement plan still verifies against its original digest and covers only the checkpoint.

`resources.cpu_usec` sums the three CPU totals in microseconds. `resources.peak_memory_bytes` takes the maximum of the three independent peaks since these starts run sequentially. Both include observer and probe overhead through the counter reads. They cover the complete worker payloads, excluding the acknowledgement, container teardown, controller, object store and Docker host. They do not measure elapsed time or cloud billing.

## Inspect the failure boundaries

1. Run the synthetic storage controls before staging any rows. Reconstruct the eligible 19,413-row training projection. Read only the exact pinned input version through a restricted session after a later marker replaces the latest value.
2. Commit the trusted plan to SQLite before dispatch. The plan binds the input version, trial, worker image, code revision, manifests, independent training and validation receipt digests, candidate and resource limits. Start a disconnected trainer. Kill it at the 9,706-row checkpoint and resume. The controller compares model and receipt bytes with its independent uninterrupted fit. A separate evaluator checks 4,705 resolved outcomes and leaves three pending. Both hooks run from the same immutable image. The host records each actual container ID and its manifest before the corresponding first start. These control files stay outside the worker mounts. The host persists a resource observation for each of the three starts. The return receipt binds the assignment, counters and input version digest.
3. Put the model in a new bucket. Try the receipt upload as a read-only principal. Require HTTP 403 `AccessDenied` and an inventory containing only the model. A partial return must fail collection.
4. Give a child process a 900-second STS identity scoped to writing the receipt. Prove it cannot read or overwrite the model. For the disposable loopback endpoint, take the exact signed boto3 PUT headers and the intended envelope. Require the server’s HTTP 100 Continue before sending half the body and closing the write side of the socket. The child must exit with code 74. A timeout or unrelated error cannot satisfy the test. Confirm the inventory still has only the pinned model, collection still fails and there is no committed candidate.
5. Have a fresh process reuse the scoped writer session to send the full receipt through boto3. Inject exit code 75 at the boto3 response hook, after the server returns HTTP 200 with a version ID and before the caller receives the version token. This simulates loss of the uploader's acknowledgement to the controller.
6. The controller retries with a create-only precondition. A failed precondition alone cannot establish success. Require exactly one model version and one receipt version. Verify the model version and the complete canonical receipt before admitting the result. Reject a competing payload for the same key. Re-read the pinned model and receipt through separate restricted identities, then compare the current SNAP digest and trusted controller assignment.
7. Require refusal of stale input, changed credits and incompatible model bytes. The collector uses a single SQLite transaction to validate the assignment and insert one candidate claim. Force that process to exit with code 76 after commit. A fresh process reads the committed claim, refuses a different trial and rejects duplicate insertion. The original claim must remain byte-identical. The result should show `verified_after_restart=true`, `collected=1`, `model_versions=1`, `receipt_versions=1` and `activated=false`. The conditional retry reuses the completed fit.

A measured local run sent 516 of 1,033 declared bytes, including the 16-byte envelope prefix. The reply before the cut establishes that the server was ready to receive the body. The byte count measures the successful local socket write. The subsequent version inventory checks the storage outcome. See `result.interrupted_put` for both checks. This exercises one HTTP PUT. A multipart transfer would need separate controls for unfinished parts and cleanup.

## Limits

The trusted controller owns the disposable store and reconciles one dedicated namespace with a bounded inventory. An expired identity, unrelated SDK error or network timeout cannot satisfy the successful retry check. The exercise interrupts both the uploader and the accepting process. A surviving test harness retains the trusted digest. The test covers recovery of the completed claim. It does not recreate an interrupted job or perform an independent host recovery. The aggregate report contains digests and the measured evaluation. One credit is a local accounting rule. These results establish no hosted provider identity, cross-account isolation, restart durability of the temporary store, GPU behavior, external export or service bill. A remote deployment still needs its own authorization, provider-backed job records and independent provider measurements.
