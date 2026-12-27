# Compare an Airflow Pod request with the Dagster worker

Run this optional check from the Lifelong repository on Linux or WSL2. It exercises the actual Airflow provider and Kubernetes client offline. A local CPU process executes the training command from the rendered Pod against Temporal's synthetic fixture. The separate Dagster environment runs the reference operation. The existing service, scheduler and project dependencies stay unchanged.

For the separate live test with an isolated node, follow [Pod interruption and recovery](kind-rehearsal.md). That test requires privileged local Docker access.

## Prepare a trusted reference

Follow [Build and exercise the worker](local-infrastructure.md#build-and-exercise-the-worker) in a shell with the orchestration extra. Keep the independently verified local Docker `IMAGE` ID and save the Dagster JSON. You can reuse a trusted JSON from that exact worker and source revision. Never derive the expected image from the JSON under test.

```bash
mkdir -p .artifacts/checks
export AF_DAG="$(command -v python)"
export AF_IMAGE="${IMAGE:?set the reviewed local Docker image ID}"
export AF_PROOF="$PWD/.artifacts/checks/live-worker-dagster.json"
export PYTHONPATH="$PWD/src:$PWD/../temporal-mle-data-contract/src"
"$AF_DAG" tools/live_worker.py --image "$AF_IMAGE" --dagster > "$AF_PROOF"
```

The command above uses local Docker. If you already have trusted evidence, point `AF_PROOF` at that file and skip the last command. The remaining steps use no Docker daemon.

## Install the optional renderer once

Use a separate Python 3.13 virtual environment. Installation requires a package source or a populated local cache. The version checks cover the three direct SDKs. Transitive packages can vary.

```bash
python3.13 -m venv .artifacts/checks/airflow
export AF_SDK="$PWD/.artifacts/checks/airflow/bin/python"
"$AF_SDK" -m pip install apache-airflow==3.4.1 apache-airflow-providers-cncf-kubernetes==10.25.0 kubernetes==36.0.3
"$AF_SDK" -m pip check
```

## Run offline

```bash
"$AF_SDK" -B tools/airflow_rehearsal.py "$AF_PROOF" --image "$AF_IMAGE" \
  --dagster-python "$AF_DAG" > .artifacts/checks/airflow.json
python -m pytest tests/unit/test_airflow_rehearsal.py -ra
```

Use the project's dev environment for pytest. Three tests need only the regular test dependencies. The fourth requires all four exported `AF_*` values, both source trees side by side and the isolated interpreters. Omitting `--dagster-python` from the CLI skips the fresh comparison and reports `fresh_dagster_replay=false`.

The renderer clears inherited environment variables, sets a disposable home and builds an anonymous kubeconfig targeting loopback port 1. A Python audit hook refuses connection attempts in that process. This is a test guard for trusted software. The child processes use separate minimal environments. The Dagster instance is temporary with telemetry disabled.

## Read the report

* Compare `intent`, `input_digest`, `manifest`, `job_id`, `receipt`, `model` and `evaluation` with the Docker reference. A stale manifest fails before rendering. The fresh Dagster op also checks checkpoint, model and receipt bytes plus the digest of scores and decisions at the local policy threshold.
* `wire` contains the serialized result of `KubernetesPodOperator.build_pod_request_obj(dry_run=True)` alongside the proposed NetworkPolicy and ResourceQuota. Exact comparison allows only the reviewed provider defaults. The policy selector stays independent of the Airflow version label. `render_ms` includes SDK startup.
* A fault hook sends SIGKILL to its own local worker after checkpoint publication and before model publication. Collection must refuse partial output. The ordinary CLI retries the same job, recomputes the deterministic fit and validates checkpoint bytes. A second collection must fail. Expect `accepted=1`.
* `denied` lists twelve mutations rejected locally. The namespace is `mle-drill`, token mounting is disabled, the service account is `file-fit`, retries are zero and the Pod deadline is 90 seconds. Quotas allow one CPU-only Pod capped at 500m CPU, 128 MiB memory and zero GPU requests. The occupancy check reports eligible at zero and wait at one. These are local policy checks.

Do not apply the report to a cluster. The image name uses `offline.invalid` and a local Docker ID. A deployment requires a verified registry manifest, namespace, service account, permissions, claims and networking. This check leaves Airflow scheduling, Pod termination and recovery on kind or Minikube, RBAC, admission enforcement, queue surges, GPU scheduling, idle scale-down, cold starts and costs unverified.
