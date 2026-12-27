# Attended local candidate handoff

Use this drill when a person controls the training step. It is separate from the [automatic Docker rehearsal](edge-worker.md). No command submits work, contacts a provider, sends a file outside the local workspace or activates a candidate. The local operator ID and one fixture credit stand in for a provider record and resource limit. They do not establish hosted identity, remote resource consumption or a GPU result.

For the real local S3 version and permission checks, use the [scoped staging exercise](staged-edge.md). It automates the operator step in a separate local process and checks the [File image](file_image.md) result.

## 1. Prepare and stop

Run from the platform checkout in a trusted Linux session. The Temporal repository must be alongside this checkout. Use a fresh private work directory on the Linux filesystem. The flag below authorizes **local staging only**.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
source_file="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
workspace="$(mktemp -d)/handoff"
python -B tools/attended_edge.py prepare "$source_file" "$workspace" --allow-local-stage
```

Expect `await_operator`. The staged `job.json` contains two projected features and one eligible binary label for each training row, plus the trial, schema, code and snapshot bindings. No held-out rows, pending labels, case IDs, raw source files or credentials are staged. Keep the whole workspace private. Only the stage directory is an input to training.

## 2. Identify the job and run it separately

Use the manifest digest printed by the controller in step 1. Choose a new local job ID from the operator's own log before running the fit. Use the prefix `local-` and 8 to 60 letters, digits, underscores or hyphens. Registration binds that ID to the trial. Changing it requires a new workspace.

```bash
read -r -p 'Prepared manifest digest > ' manifest
read -r -p 'Local job ID > ' job_id
python -B tools/attended_edge.py register "$workspace" --provider-id "$job_id" --manifest "$manifest"
```

Expect `await_receipt`. The operator runs the following as a separate process in the same trusted checkout. The empty environment and isolated Python mode limit incidental configuration. This local process shares the user's filesystem permissions. Use the Docker route for process isolation.

```bash
env -i "$(command -v python)" -I -S -B tools/attended_edge.py operate \
  "$workspace/stage" "$workspace/returned" --provider-id "$job_id" --manifest "$manifest"
```

Record the **receipt digest printed in the operator console** and the reported credit. Keep that record separate from the returned files. Taking a digest from the same writable result directory would defeat the independent check. The operator may repeat the same invocation after an interrupted write. Existing publications must match exactly.

## 3. Check the return and collect once

Use the operator log from step 2. The controller checks the registered identity, credit and receipt before it records the observation.

```bash
read -r -p 'Operator console receipt digest > ' proof
python -B tools/attended_edge.py observe "$workspace" --provider-id "$job_id" --receipt "$proof" --credits 1
python -B tools/attended_edge.py validate "$source_file" "$workspace"
python -B tools/attended_edge.py collect "$source_file" "$workspace"
```

Validation rereads the checksum-pinned source, reconstructs the projected input, recomputes the small risk table and compares exact model and receipt bytes. Only the local recomputation is evaluated on the held-out rows. Unexpected files, mismatched snapshots and changed output bytes stop collection. Returned code is never imported.

Validation leaves the workspace unchanged. Collection repeats validation and publishes one `accepted.json` using a no-overwrite operation. A second collection fails. If acknowledgement is lost, compare the saved report with a fresh validation before deciding what happened. Keep the local workspace private. There is no automatic transition into the release service.

Run `python -B -m pytest tests/unit/test_attended_edge.py` to check the operator subprocess, stage restrictions, receipt controls and duplicate rejection with fixtures.
