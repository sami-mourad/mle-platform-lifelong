# CPU File-channel rehearsal on signed ratings

The host uses Temporal's checksum-pinned Bitcoin Alpha loader and the same 60% timestamp-group cutoff as the signed-ratings replay. Docker gets two projected columns and the visible label per row. Training and evaluation run in **different containers**. Only the evaluation process sees the held-out cohort. The cumulative risk table is a separate, inexpensive candidate for checking the execution path. It has no promotion method.

## Run on WSL2

Use a non-root Linux account with access to the local Docker socket and a trusted, already cached `python:3.13-slim`. Start in the platform checkout with the two repositories alongside one another. Use a dedicated private directory on the Linux filesystem.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
source_file="$PWD/.data/soc-sign-bitcoinalpha.csv.gz"
workspace="$PWD/.artifacts/edge-worker-local"
python -B tools/edge_worker.py "$source_file" "$workspace"
python -B tools/edge_worker.py "$source_file" "$workspace"
```

The first invocation resolves the local image ID once. Pass `--image sha256:...` with the complete trusted image ID to select it explicitly. No pull or build occurs. The image supplies Python. The manifest separately pins the mounted worker code and dependencies. The local worker has no network, host credentials, Docker socket, budget database, release journal or writable code mount. Its read-only root, half-CPU allocation, 128 MiB memory cap and 32-process limit are checked via Docker inspect. This is a Linux bind-mount exercise with SageMaker-style File paths. A hosted image build, GPU job and remote billing remain outside this check.

## Evidence and recovery

* The controller verifies the input and reserves one local fixture credit. The fit hook uses Laplace-smoothed counts in bins of target negative-rate and reverse negative sign. No case identifiers or delayed outcomes are exported to either worker.
* The two negative controls omit the training channel and deny output writes after a model has been published. Neither incomplete result is eligible.
* The fit process checkpoints the prefix under `/opt/ml/checkpoints`. The controller sends SIGKILL, verifies exit 137 and checks that neither model nor receipt exists. It restarts the same container. The second process checks the checkpoint against the independently computed prefix digest and processes only the suffix. The host verifies exact model and receipt bytes against an uninterrupted fit.
* The validation process receives the verified model and held-out rows under `/opt/ml/input/data/validation`. Its Brier score excludes unresolved labels. The controller checks metrics independently and rereads the input before acceptance.
* The durable ledger and `accepted.json` bind the plan, image, code, snapshot, attempt, provider IDs, cost and output digests. A settled replay checks the accepted result again without submitting another job. The stdout report omits raw provider IDs and individual rows. The credit is a plan limit for this exercise, with no monetary interpretation.
* If the controller exits, rerun **the identical command with the same directory**. The per-directory lock prevents concurrent launch. Each stage has a deterministic Docker name and label under a private run token. The controller looks up the recorded container identity before continuing. An ambiguous identity, a missing recorded provider or changed input fails closed. Preserve the work directory for inspection if a run cannot be reconciled. Stage files can contain projected observations. After verified settlement, cleanup removes the matching exited containers and their private stage directory. Use a new directory for each different plan.

Run `python -B -m pytest tests/unit/test_edge_worker.py` for offline channel and checkpoint checks. The opt-in Docker test sets up its own private workspace and stops only its own child controller. Enable it by setting `EDGE_WORKER_SOURCE` to the absolute path of the pinned CSV or gzip file.
