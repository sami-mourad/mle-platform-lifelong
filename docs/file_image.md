# One local image for training and validation

To test interrupted publication, follow the [File return procedure](file-return.md) after building this image.

This optional WSL2 check replays an accepted [signed-ratings File job](edge-worker.md) from the same Temporal snapshot. The trainer and evaluator share one immutable image ID. The Python runtime and worker code live inside the image. Only the four SageMaker-style File directories under `/opt/ml` are mounted. Training gets its own temporary directory and never sees validation rows.

## Reproduce a candidate

Start in Lifelong using the same Python environment and adjacent Temporal checkout as the daily loop. Use a non-root Linux account, the local Docker socket, the default local BuildKit builder and the reviewed cached Linux amd64 `python:3.13-slim` image. The tool checks the exact base image ID listed in `tools/file_image.py` and refuses a missing or different base. Use only a trusted local report and an image you built yourself.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
source_file="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
day=$(python -c 'import json; print(json.load(open(".artifacts/automation/latest.json"))["day"])')
ref=".artifacts/automation/cycles/$day/worker.json"
out=$(mktemp -d)
python -B tools/file_image.py "$source_file" "$ref" > "$out/build.json"
image=$(python -c 'import json,sys; print(json.load(sys.stdin)["image"])' < "$out/build.json")
python -B tools/file_image.py "$source_file" "$ref" --image "$image" > "$out/replay.json"
FILE_IMAGE_ID="$image" FILE_IMAGE_SOURCE="$source_file" FILE_IMAGE_REFERENCE="$ref" \
  python -B -m pytest tests/unit/test_file_image.py
```

If there is no scheduled report yet, first run the [local worker](edge-worker.md) and save its stdout JSON as `$ref` in a private temporary directory. Both runs check the snapshot, worker revision, accepted status, candidate digest and evaluation against that reference. The image, trial, candidate and both receipt digests should match across runs. The container IDs change. A fresh build records a unique local tag in `build_ref` and retains the image. Reusing the ID skips the build.

## What the check exercises

* The build sends a deterministic tar with only the Dockerfile and the three worker sources. It disables pulls and build networking. There are no install steps. Container creation uses the full ID with pulls disabled.
* The controller checks the image base layers, entrypoint, revision label, read-only root, non-root UID, dropped capabilities, resource limits, disabled networking and exact mount set. Input is read-only. A missing input channel must fail before publication.
* The controller checks the prefix checkpoint, kills its own trainer and verifies exit 137 with no completed model or receipt. It restarts the trainer and verifies the resumed output against an uninterrupted fit. A separate container receives the verified candidate and validation rows. The host verifies the evaluation independently.
* The Bitcoin Alpha run trained on 19,413 rows and resumed after 9,706. The Brier score was 0.1036871140 on 4,705 resolved outcomes. Three pending outcomes stayed outside the score.

This check removes its own containers and temporary channels on normal exit. It leaves the daily controller, its durable ledger and the active model untouched. It exercises local CPU execution only. Remote image publication, hosted submission and GPU execution remain untested.
