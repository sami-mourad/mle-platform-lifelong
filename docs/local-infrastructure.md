# Isolated Linux and WSL2 integration drills

Run each command from Lifelong on a trusted development machine with a local Docker daemon at `/var/run/docker.sock`. The tools create only disposable containers. They use no external account or cluster. Hard termination of the outer tool may leave a container named `lifelong-drill-…` or `mle-worker-…`. Confirm the full ID belongs to your invocation before cleanup.

## Publish the Temporal receipt

Use the [guarded storage test](guarded-storage.md) for the current daily path. See [Terraform and identity checks](infra-rehearsal.md) for the local infrastructure lifecycle and synthetic federation exercise.

## Reproduce the older LocalStack experiment

With the optional `infra` extra installed and the LocalStack image cached, use the JSON from Temporal's `tools/live_compaction.py`. The receipt is optional. Omit the argument to use a small built-in byte string.

```bash
docker pull localstack/localstack:3
PYTHONPATH=src python tools/live_localstack.py --receipt /path/to/live-compaction.json
sha256sum /path/to/live-compaction.json
```

Check that `payload_sha256` equals the local digest. Use only non-sensitive evidence up to 16 MiB. The runner creates a random bucket on a dedicated loopback server. It uses test credentials, disables proxies and uses no host volume or Docker socket inside the container. Opening the port writes a random capability probe.

| Capability | Local observation | Boundary |
| --- | --- | --- |
| Immutable create | Duplicate If-None-Match must return HTTP 412. | Refuse a missing precondition or disabled versioning. |
| Conditional update | SQLite serializes publication of the verified version locator and digest. Two concurrent writers yield one winner. | Every writer needs the same trusted local database. The tested LocalStack 3 accepted a stale If-Match request. Native compare-and-swap is disabled. |
| Inventory | Two published versions and three unpublished staged objects in the fault drill. | A losing attempt leaves unreferenced bytes. The entire temporary bucket disappears on shutdown. |
| Exact reads | A direct overwrite of the underlying test key leaves the earlier pinned read intact. A wrong digest fails. | A lost database loses the trusted version map. |
| Isolation | Cross-domain reads through the journal fail. | IAM enforcement remains unverified. Retention requests fail. The adapter accepts only loopback ports and disposable bucket names. |

## Build and exercise the worker

The [File-mode protocol](worker.md) uses the Temporal synthetic fixture. Set `PYTHON_DIGEST` to an approved immutable Python 3.13 slim base. The local replay used `sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f`. Supply only the two modules and the Dockerfile to the builder. Run as a non-root Linux user. The optional Dagster comparison requires the orchestration extra.

```bash
docker pull "python:3.13-slim@${PYTHON_DIGEST:?set the base digest}"
IMAGE=$(tar cf - infra/docker/Dockerfile.worker src/mle_platform/loop/{evidence,worker}.py |
  docker build -q --network none --build-arg "PYTHON_DIGEST=$PYTHON_DIGEST" -f infra/docker/Dockerfile.worker -)
export PYTHONPATH=src:../temporal-mle-data-contract/src
python tools/live_worker.py --image "$IMAGE"
python tools/live_worker.py --image "$IMAGE" --dagster
```

Use only an image you built or verified. The tool checks the full local image ID, uses no worker network, drops capabilities and confines writes to checkpoint, model and output channels. The input mount and root filesystem are read-only. Each worker has half a CPU, 128 MiB of memory and at most 32 processes. The host retains the acceptance directory, ledger and evaluation cases.

The host compares each Docker result with an independent CLI run, directly or via a Dagster op. Compare the intent, input, manifest, receipt and model digests. Docker container identifiers vary. A read-only completion channel simulates a failed upload. The retry recomputes the fit and validates existing checkpoint and model bytes. A missing input, partial output, changed snapshot and duplicate collection must fail. A simulated lost acknowledgement requires a Docker name and image lookup before starting the one accepted attempt. One fixture credit settles locally. Negative controls and the reference fit incur real local compute outside this simulated credit. Temporary state is discarded. No remote GPU, provider settlement or release promotion occurs.

## Inspect the Kubernetes proposal offline

`mle_platform.loop.pod.specification(image, manifest)` builds an offline plan for the same CLI. It expects a dedicated namespace, service account and per-attempt volume claims. The placeholder registry is deliberately unusable. The image digest must be reviewed separately for any real cluster. The plan requests a default-deny network policy, disables the API token, sets one CPU-only Pod with a deadline, and limits GPU quota to zero. Drift checks require the independently reviewed image and manifest. They never read kubeconfig.

```bash
PYTHONPATH=src python -m pytest tests/loop/test_localstack.py tests/loop/test_worker.py tests/loop/test_pod.py
```

Airflow scheduling, network enforcement, Pod failure, cluster identity, GPU scaling and provider costs remain unverified. There is no unattended cloud submission path.

## Recover the signed-rating stream on CPU

```bash
PYTHONPATH=src:../temporal-mle-data-contract/src python -S tools/live_rating_recovery.py /path/to/soc-sign-bitcoinalpha.csv.gz
PYTHONPATH=src python -m pytest tests/loop/test_rating_recovery.py
```

The signed-edge adapter verifies the SNAP file. Two streams carry pair disclosures and simulated feedback through Unix second 1376971200 inclusive. For each active UTC day and source-ID parity shard the learner keeps disclosure, observed-sign and negative-sign counts. A smoothed negative probability and a diagnostic review threshold of 0.1 make it possible to compare scores and actions. The prefix binds these daily aggregates. Individual identity corrections that leave them unchanged require separate event-level lineage.

A child process exits after writing the first shard, after the full SQLite commit and during restoration of the first shard. Each recovery reads only a complete eligible inventory and compares the final state to a separate row-wise count. A saved database older than the caller's known minimum generation is refused. A changed prefix or missing shard invalidates that cut and allows replay from the last intact cut. The correction is simulated. The pinned original probability can change after correction even when the review action stays the same.

The JSON separates source aggregation, child lifetime, restore and replay, and cold computation in milliseconds. These are single-run measurements. The pinned baseline already has the original state in memory. Restore assumes pre-aggregated inputs, while the cold calculation scans case-level timestamps. Include aggregation when comparing the work. Both databases share one host. This CPU example has no neural optimiser, stochastic state, independent backup service or distributed barrier.
