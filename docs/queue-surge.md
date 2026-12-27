# Measure a queue of local evaluation jobs

This optional experiment submits six evaluation steps together in one private Dagster run. Its multiprocess executor has two slots. The test measures how long the other steps wait and checks that all six Docker containers have been removed. A second mode deliberately omits one validation input and requires the five other steps to finish without producing a pooled result. The daily scheduler, watch, registry and release choices stay unchanged.

## Reproduce

From Lifelong, follow the [File image procedure](file_image.md) first. Keep the reviewed image ID, pinned SNAP input and trusted build report in that shell. Use the scheduler Python from [automatic replay](automatic-replay.md). The tested local stack uses Dagster 1.13.35, a non-root WSL2 account, the adjacent Temporal checkout, cgroup v2 with `memory.peak`, and the local Docker daemon with the immutable CPU image already cached.

```bash
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
.artifacts/automation/scheduler/bin/python -B tools/queue_surge.py \
  "$source_file" "$out/build.json" --image "$image" --allow-local-queue > "$out/queue.json"
cat "$out/queue.json"
.artifacts/automation/scheduler/bin/python -B tools/queue_surge.py \
  "$source_file" "$out/build.json" --image "$image" --allow-local-queue \
  --missing-channel > "$out/queue-missing.json"
cat "$out/queue-missing.json"
python -B -m pytest tests/unit/test_queue_surge.py
```

Both invocations of `queue_surge.py` require Docker and Dagster. The unit tests run offline. Diagnostic logs go to standard error. The command creates a private temporary Dagster home, disables telemetry there and runs the job directly. Use a trusted host and user throughout.

## Expected failure

With `--missing-channel`, the first worker runs without its input mount. The File launcher checks the actual container exit code 2, its missing-file error and absence of model output. The step checks that it wrote no metrics and reports an error to Dagster. The command succeeds only if the Dagster job fails as expected. Require exactly one `STEP_FAILURE` for `part_0`, five verified `STEP_SUCCESS` events, `evaluation: null` and `workers_remaining: 0`. A timeout or unrelated worker failure cannot substitute for the designated failure. Never take the complete-data reference Brier loss as the score of an incomplete run.

The normal run requires six successful steps. For each completed step the collector checks the model, manifest, result bytes and reported scores against its independent reference before combining scores. Neither mode dispatches a release.

## What the measurements mean

The host reproduces the reference model and evaluation from the pinned snapshot. Step number `i` receives every sixth evaluation row starting at `i`. This partition preserves all 4,708 rows and sends no training examples to the evaluators. Each process checks its independently bound request. Successful steps run the [observed File command](file-return.md) and compare the exact result bytes and receipt with the host computation.

- `queue_ms` runs from Dagster run start to subprocess dispatch for this step. Every step is ready at run start. This includes the executor's initial scheduling overhead.
- `launch_ms` measures dispatch to Dagster step start. `completed_ms` measures run start to the terminal event of each step. These three figures come from the local Dagster event clock. A retry or a backwards event sequence invalidates the report.
- `service_offset_ms` and `service_ms` come from the host's monotonic clock. They locate each operation relative to the first operation and measure its service time through Docker creation, execution and removal. On success they also include result checks. On the missing input they include verification of the specific failure. `completed_ms` and the first completion count the failed step as terminal in that experiment. Do not subtract these values from a wall-clock event time.
- `max_active_steps` counts overlapping service intervals. Equal end and start timestamps release the slot first. It bounds simultaneous container work. It cannot tell how many CPUs were busy.
- `resources` comes from the cgroup of each successful container after evaluation, before allowing the observer to exit. The checks require a half-CPU quota, 128 MiB memory ceiling, 32-process limit and positive CPU and peak memory measurements. The missing-channel container exits before the probe and has no resource measurement. `completed_cpu_usec` sums CPU usage for successful workers only, including observer and probe overhead. `largest_completed_worker_bytes` is the largest individual peak. Neither value measures host overhead, total memory usage or billing.
- `workers_remaining` must be zero. Each worker is removed in a cleanup block. After the run, the controller checks the six exact container IDs against both active and stopped containers. The report contains only digests of those IDs. If the host loses power, inspect Docker separately before assuming cleanup succeeded.

## Two WSL2 observations

| Observation | Full evaluation | Missing channel |
| --- | ---: | ---: |
| Peak concurrent steps | 2 | 2 |
| Dispatches after first completion | 4 | 4 |
| Last terminal event from run start | 14.293 s | 11.300 s |
| Successful workers | 6 | 5 |
| CPU time of successful workers | 2.405 s | 2.286 s |
| Largest measured worker peak | 24,866,816 bytes | 27,656,192 bytes |
| Workers remaining | 0 | 0 |

The complete run covered 4,705 resolved outcomes and three pending outcomes. The weighted Brier loss matched the unpartitioned result within 1e-12. The incomplete run produced no aggregate. These were independent private runs on a single host with different amounts of work. No relative speedup follows.

The worker limit is fixed. The exercise covers queue pressure and cleanup on one machine. It leaves cloud billing, Kubernetes network policy, GPU placement, KEDA, node creation and idle node removal unverified. See the separate [Pod recovery exercise](kind-rehearsal.md).
