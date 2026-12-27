"""Run two synchronous Airflow operator invocations inside the private kind bridge."""

from __future__ import annotations

import json
import os
import sys
from copy import deepcopy
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any

BARRIER = """
import hashlib,os,sys,time
from pathlib import Path
from mle_platform.loop import worker
def wait_for_deletion(event,args):
    if event == "os.link" and Path(args[1]) == Path("/opt/ml") / worker.MODEL:
        root=Path("/opt/ml")
        if (root/worker.RECEIPT).exists() or (root/worker.MODEL).exists():
            raise ValueError("unclean volume")
        print("checkpoint="+hashlib.sha256((root/worker.CHECKPOINT).read_bytes()).hexdigest(),flush=True)
        time.sleep(110)
        raise TimeoutError("controller did not terminate the pod")
sys.addaudithook(wait_for_deletion)
worker.main()
"""


def check(condition: object, why: str) -> None:
    if not condition:
        raise RuntimeError(why)


def invoke(packet: dict[str, Any]) -> dict[str, Any]:
    os.environ.update(
        AIRFLOW_HOME="/tmp/airflow",
        AIRFLOW__CORE__LOAD_EXAMPLES="False",
        AIRFLOW__LOGGING__LOGGING_LEVEL="ERROR",
        KUBECONFIG="/tmp/launcher.json",
    )
    sdk = packet["sdk"]
    check(all(version(key) == expected for key, expected in sdk.items()), "unreviewed SDK")
    pod = packet["pod"]
    ns = pod["metadata"]["namespace"]
    target = "https://" + packet["node"] + ":6443"
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [
            {
                "name": "local",
                "cluster": {"certificate-authority-data": packet["ca"], "server": target},
            }
        ],
        "users": [dict(name="launcher", user=dict(token=packet["token"]))],
        "contexts": [
            dict(name="local", context=dict(cluster="local", user="launcher", namespace=ns))
        ],
        "current-context": "local",
    }
    path = Path(os.environ["KUBECONFIG"])
    path.write_text(json.dumps(config))
    module = import_module("airflow.providers.cncf.kubernetes.operators.pod")
    client = import_module("kubernetes.client")
    connection = import_module("kubernetes.config").new_client_from_config(
        config_file=str(path), persist_config=False
    )
    check(connection.configuration.host == target, "unexpected endpoint")
    api = client.CoreV1Api(connection)
    denied = []

    def refusal(case: str, body: dict[str, Any], part: str) -> None:
        body["metadata"]["name"] = "probe-" + case
        try:
            api.create_namespaced_pod(body["metadata"]["namespace"], body, dry_run="All")
        except client.exceptions.ApiException as err:
            check(
                err.status == 403 and part in err.body,
                "incorrect refusal for " + case + " " + str(err.status) + " " + str(err.body)[:360],
            )
            denied.append(case)
            return
        raise RuntimeError("cluster admitted " + case)

    foreign = deepcopy(pod)
    foreign["metadata"]["namespace"] = "default"
    refusal("namespace", foreign, "cannot create")
    gpu = deepcopy(pod)
    for key in ("requests", "limits"):
        gpu["spec"]["containers"][0]["resources"][key]["nvidia.com/gpu"] = "1"
    refusal("gpu", gpu, "nvidia.com/gpu")
    big = deepcopy(pod)
    big["spec"]["containers"][0]["resources"]["limits"]["cpu"] = "1"
    refusal("cpu", big, "limits.cpu")
    result: dict[str, Any] = dict(
        denied=denied,
        sdk=sdk,
        operator="KubernetesPodOperator.execute_sync",
        airflow_scheduler=False,
    )

    def operator(body: dict[str, Any]) -> Any:
        return module.KubernetesPodOperator(
            task_id="file_fit",
            kubernetes_conn_id=None,
            config_file=str(path),
            in_cluster=False,
            pod_template_dict=body,
            namespace=ns,
            random_name_suffix=False,
            base_container_name="worker",
            automount_service_account_token=False,
            retries=0,
            reattach_on_restart=False,
            do_xcom_push=False,
            get_logs=False,
            deferrable=False,
            on_finish_action="keep_pod",
            startup_timeout_seconds=45,
            startup_check_interval_seconds=1,
            base_container_status_polling_interval=1,
        )

    task = SimpleNamespace(
        dag_id="file_replay",
        task_id="file_fit",
        map_index=-1,
        try_number=1,
        xcom_push=lambda key, value: None,
    )
    context = dict(ti=task, run_id="local-file", dag=None)
    interrupted = deepcopy(pod)
    interrupted["spec"]["containers"][0]["command"] = ["python", "-B", "-S", "-c", BARRIER]
    first = operator(interrupted)
    started = monotonic()
    planned = first.build_pod_request_obj(context)
    first.get_or_create_pod(planned, context)
    first.await_pod_start(planned)
    name = planned.metadata.name
    remote = api.read_namespaced_pod(name, ns)
    uid = remote.metadata.uid
    check(
        remote.status.phase == "Running"
        and remote.spec.service_account_name == "file-fit"
        and remote.spec.automount_service_account_token is False,
        "wrong worker identity",
    )
    for _ in range(20):
        checkpoint = (
            api.read_namespaced_pod_log(name, ns, container="worker", _preload_content=False)
            .data.decode()
            .strip()
        )
        if checkpoint:
            break
        sleep(0.25)
    check(checkpoint.startswith("checkpoint="), "checkpoint not reached")
    result["first_start_ms"] = round(1000 * (monotonic() - started), 2)
    result["checkpoint"] = checkpoint.split("=")[1]
    refusal("occupied", deepcopy(pod), "exceeded quota")
    api.delete_namespaced_pod(
        name,
        ns,
        body=client.V1DeleteOptions(
            preconditions=client.V1Preconditions(uid=uid), grace_period_seconds=1
        ),
    )
    for _ in range(100):
        try:
            api.read_namespaced_pod(name, ns)
        except client.exceptions.ApiException as exc:
            if exc.status == 404:
                break
            raise
        sleep(0.2)
    else:
        raise RuntimeError("pod still exists")
    result["killed_after_checkpoint"] = True
    sleep(1)
    second = operator(pod)
    started = monotonic()
    second.execute_sync(context)
    complete = api.read_namespaced_pod(name, ns)
    check(
        complete.metadata.uid != uid and complete.status.phase == "Succeeded",
        "missing distinct replacement",
    )
    check(
        complete.spec.containers[0].args == pod["spec"]["containers"][0]["args"],
        "worker CLI changed",
    )
    worker = complete.spec.containers[0]
    check(
        complete.status.container_statuses[0].image_id == pod["spec"]["containers"][0]["image"],
        "runtime image mismatch",
    )
    check(
        complete.spec.automount_service_account_token is False
        and worker.resources.limits == pod["spec"]["containers"][0]["resources"]["limits"]
        and worker.resources.requests == pod["spec"]["containers"][0]["resources"]["requests"],
        "worker limits changed",
    )
    result.update(
        worker_requests=worker.resources.requests,
        worker_limits=worker.resources.limits,
        image_id_verified=True,
    )
    result.update(
        receipt=api.read_namespaced_pod_log(name, ns, container="worker", _preload_content=False)
        .data.decode()
        .strip(),
        restart_count=complete.status.container_statuses[0].restart_count,
        distinct_replacement=True,
        second_elapsed_ms=round(1000 * (monotonic() - started), 2),
        namespace=ns,
        token_mounted=False,
    )
    return result


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(invoke(json.load(sys.stdin))))
