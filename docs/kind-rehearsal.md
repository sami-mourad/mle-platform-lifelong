# Recover a worker after Pod deletion

Use this optional WSL2 rehearsal to check whether the [Airflow KubernetesPodOperator](https://airflow.apache.org/docs/apache-airflow-providers-cncf-kubernetes/stable/operators.html) and Dagster produce the same accepted result after a crash. It runs a **privileged kind node** with a temporary Kubernetes API, a dedicated internal Docker bridge and synthetic Temporal inputs. The daily service never calls it.

## Prepare

Use Linux amd64 with Docker available at `/var/run/docker.sock`. Only run with a trusted local daemon, worker, SDK environment and scripts. Follow the [Airflow setup](airflow-rehearsal.md) to set `AF_DAG`, `AF_IMAGE`, `AF_PROOF`, `AF_SDK` and `PYTHONPATH`. Run the offline check first. The worker and its read-only SDK mount must agree on the Python ABI, tested with CPython 3.13. This adapter expects Docker’s containerd image store with an OCI digest that survives export. A classic Docker config ID can fail this check.

The following setup uses the [kind v0.33.0 release](https://github.com/kubernetes-sigs/kind/releases/tag/v0.33.0). Download before the rehearsal or use a trusted cache. The CLI checks the kind executable hash and requires both images locally.

```bash
KIND="$PWD/.artifacts/checks/kind"
curl -fLsS https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64 -o "$KIND"
echo "aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d  $KIND" | sha256sum -c - && chmod 700 "$KIND"
docker --host unix:///var/run/docker.sock pull kindest/node:v1.34.11@sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d
```

## Rehearse

```bash
AF_LIBS=$("$AF_SDK" -I -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
python tools/kind_rehearsal.py --allow-disposable-kind --kind "$KIND" \
  --image "$AF_IMAGE" --dagster-proof "$AF_PROOF" \
  --dagster-python "$AF_DAG" --airflow-libs "$AF_LIBS" \
  > .artifacts/checks/kind-parity.json
```

1. A generated name scopes the private bridge, an inert DNS alias and the node. The driver isolates the kubeconfig and uses the node's internal `kubectl` for provisioning. The experimental kind Docker network override can produce a host port export error after readiness. The driver permits that specific outcome only with a ready API and no published port. The Pod runs the original digest through a qualified containerd alias with image pulls disabled.
2. Four local claims bind only to this node. The worker sees read-only training data, checkpoints, model and output. Evaluation labels and the acceptance directory stay on the host. The controller passes its ten-minute namespace token through stdin and stores the temporary configuration on tmpfs. The worker receives no token.
3. Kubernetes must deny four server-side dry runs with HTTP 403. These probe a foreign namespace, one GPU, excessive CPU and a second active Pod. The admitted Pod requests 250m CPU and 64 MiB, with limits of 500m and 128 MiB. RBAC also denies direct launcher access to Secrets and denies Pod creation by the worker account.
4. The first operator builds and launches a Pod with a hook that blocks after the durable checkpoint and before the model link. The controller deletes that exact Pod UID, waits for absence and calls `execute_sync` with the ordinary CLI. A different UID must succeed with zero container restarts. The retry recomputes the small fit and checks the existing checkpoint. Temporary files from interrupted writes vanish with the node.
5. A fresh Dagster operation must reproduce the checkpoint, model and receipt byte for byte. The host checks evaluation and score/decision hashes and admits the receipt once. A duplicate admission must fail. Look for `accepted=1`, `duplicate_refused=true` and `teardown_verified=true`. The timings cover first launch through checkpoint and replacement execution separately, excluding teardown.

Cleanup targets the generated node, helper, client and bridge even on exceptions. Base images remain cached. After host power loss, inspect Docker for the exact generated name printed on stderr before removing any leftovers. The offline tests in `tests/unit/test_kind_rehearsal.py` simulate host-port and worker failures without contacting Docker.

The harness supplies a minimal task context and explicitly requests the retry. It does not test Airflow scheduling, queue scaling, GPU execution, provider billing, node-loss recovery or a production trust boundary. The bridge is internal. Per-Pod enforcement of the submitted NetworkPolicy remains unverified. The single acceptance guarantee applies to the local collection directory, and the worker executes twice.
