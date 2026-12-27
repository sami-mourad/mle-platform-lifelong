# Train through a local File channel

This is an optional two-checkout exercise. A trusted caller prepares one bounded partition and keeps the evaluation rows private. A separate process produces a deterministic candidate. The caller independently reconstructs the expected bytes before accepting it. Nothing in this path writes a champion alias, release head or external account.

From the platform repository with the Temporal checkout alongside it, use Python 3.12 or 3.13. The following command uses a throwaway directory and the built-in synthetic data.

```bash
PYTHONPATH=src:../temporal-mle-data-contract/src python -S - <<'PY'
from pathlib import Path
from subprocess import check_output
from sys import executable
from tempfile import TemporaryDirectory

from mle_platform.loop.worker import collect, evaluate, prepare
from temporal_reference import demo_snapshot

data = demo_snapshot()
ticket = dict(trial="trial-a", attempt=1, job_id="local-41", ceiling=1)
with TemporaryDirectory() as directory:
    root = Path(directory) / "ml"
    manifest = prepare(root, data, **ticket, export_authorized=True)
    receipt = check_output([
        executable, "-S", "-m", "mle_platform.loop.worker", "train",
        "--root", str(root), "--manifest", manifest,
    ], text=True).strip()
    candidate = collect(
        root, Path(directory) / "accepted", data, **ticket, cost=1,
        trusted_receipt_digest=receipt,
    )
    print(evaluate(candidate, data["evaluation"]))
PY
```

Expect 12 resolved and four pending alerts. The Brier diagnostic uses only resolved rows. Keep the pending cases in the release comparison. The executable worker uses the same median split on `signal_rate` as the release exercise. The second input is `event_count`. A changed schema requires an explicit new hook.

## Files and responsibilities

| Path under `/opt/ml` or `--root` | Authority |
| --- | --- |
| `input/data/train/job.json` | Trusted preparer writes only approved training columns and job metadata. Mount read-only for training. |
| `checkpoints/candidate.json` | Worker stages the deterministic fit bound to the manifest. |
| `model/candidate.json` | Worker publishes canonical JSON model bytes. |
| `output/data/receipt.json` | Worker writes the completion record last, including the training diagnostic, cost, job and model digests. |

The preparer must explicitly allow the export and supply a trial, attempt fence, job identity and integer limit. The manifest binds the full input digest and the two Python module revisions. A local credit covers up to 100 training rows. The file limit is 32 MiB. On retry this small model is recomputed and every existing file must match exactly. A conflicting artifact or a missing completion record prevents collection. Preserve failed files for diagnosis.

The trusted caller supplies the **current** snapshot, ticket and observed cost to `collect`. It must serialize changes of the active ticket with collection. Keep one persistent acceptance directory per trial namespace outside worker access. The local hard-link operation admits a trial once, even with two collectors. The caller still needs its own settlement and authorization transactions. A crash after acceptance requires checking that record before resubmission.

The example trusts the local child process for the receipt digest. For an attended handoff, verify the provider identity and output digest by an independent trusted channel. A digest copied from the same untrusted upload provides no authorization. Never package credentials, evaluation data, controller state or the acceptance directory. If a submission acknowledgment is ambiguous, reconcile the provider job before retrying. Only local process execution is exercised here. There is no provider API, remote billing, automatic submission or hosted identity enforcement.

## Optional image

`infra/docker/Dockerfile.worker` copies only the worker and evidence modules. Provide an approved Python 3.13 slim base digest including the `sha256:` prefix via `--build-arg PYTHON_DIGEST`. Pin the built image by digest before using it outside a local test. The build needs an available base image.

```bash
docker build -f infra/docker/Dockerfile.worker \
  --build-arg PYTHON_DIGEST="${PYTHON_DIGEST:?set the approved Python base digest}" \
  -t local-file-fit .
```

Run the image as a non-root user with a read-only root, networking disabled and only the four indicated channel directories mounted. Ensure the output directories are writable by that identity. Supply `train --manifest DIGEST` as the arguments. Use `PYTHONPATH=src python -m pytest tests/loop/test_worker.py` to exercise the same two-module package in a clean Python subprocess and run the refusal and retry tests. Those tests use local files and do not require Docker.
