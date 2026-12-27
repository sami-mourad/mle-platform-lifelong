"""Render Airflow's worker pod offline and replay only its approved arguments on the host."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from contextlib import redirect_stdout
from copy import deepcopy
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

from mle_platform.loop import pod, worker
from mle_platform.loop.evidence import Record, digest, encode, require, scores
from mle_platform.loop.journal import POLICY
from mle_platform.loop.planner import Intent

SDK = {
    "apache-airflow": "3.4.1",
    "apache-airflow-providers-cncf-kubernetes": "10.25.0",
    "kubernetes": "36.0.3",
}
BASE = Path(__file__).resolve().parents[1]
OFFLINE_API = "https://127.0.0.1:1"


def expected(image: str, manifest: str) -> Record:
    """Pin the actual provider's complete wire defaults, including empty fields."""
    result = pod.specification(image, manifest)
    request = result["items"][2]
    request["metadata"]["annotations"] = {}
    # The plan shares its base label with the policy selector. Only the Pod gets this tag.
    request["metadata"]["labels"] = {
        **request["metadata"]["labels"],
        "airflow_version": SDK["apache-airflow"],
    }
    spec = request["spec"]
    spec.update(
        affinity={},
        hostNetwork=False,
        imagePullSecrets=[],
        initContainers=[],
        nodeSelector={},
        tolerations=[],
    )
    spec["containers"][0].update(
        command=[], env=[], envFrom=[], ports=[], terminationMessagePolicy="File"
    )
    return result


def validate(rendered: Record, image: str, manifest: str) -> None:
    require(
        encode(rendered) == encode(expected(image, manifest)), "unapproved Airflow pod or policy"
    )


def admit(rendered: Record, image: str, manifest: str, *, occupied: int) -> str:
    """One local arithmetic check against the approved quota. No scheduler claims."""
    validate(rendered, image, manifest)
    quota = rendered["items"][1]["spec"]["hard"]
    require(type(occupied) is int and occupied >= 0, "invalid current pod count")
    return "wait" if occupied >= int(quota["pods"]) else "eligible"


def controls(rendered: Record, image: str, manifest: str) -> list[str]:
    require(
        admit(rendered, image, manifest, occupied=0) == "eligible"
        and admit(rendered, image, manifest, occupied=1) == "wait",
        "quota simulation failed",
    )
    refusals: list[str] = []
    for key in (
        "gpu",
        "namespace",
        "token",
        "cpu",
        "quota",
        "egress",
        "image",
        "args",
        "mount",
        "secrets",
        "retry",
        "sidecar",
    ):
        altered = deepcopy(rendered)
        policy, quota, request = altered["items"]
        spec = request["spec"]
        container = spec["containers"][0]
        match key:
            case "gpu":
                container["resources"]["requests"]["nvidia.com/gpu"] = "1"
                container["resources"]["limits"]["nvidia.com/gpu"] = "1"
            case "namespace":
                request["metadata"]["namespace"] = "default"
            case "token":
                spec["automountServiceAccountToken"] = True
            case "cpu":
                container["resources"]["limits"]["cpu"] = "2"
            case "quota":
                quota["spec"]["hard"]["pods"] = "2"
            case "egress":
                policy["spec"]["egress"] = [{}]
            case "image":
                container["image"] = "offline.invalid/file-fit:latest"
            case "args":
                container["args"][-1] = "new"
            case "mount":
                container["volumeMounts"][0]["readOnly"] = False
            case "secrets":
                container["envFrom"] = [{"secretRef": {"name": "unapproved"}}]
            case "retry":
                spec["restartPolicy"] = "Always"
            case "sidecar":
                spec["containers"].append({"name": "other"})
        try:
            validate(altered, image, manifest)
        except ValueError:
            refusals.append(key)
        else:
            raise ValueError(f"accepted {key} drift")
    return refusals


def render(image: str, manifest: str, path: Path) -> Record:
    """Call KPO's dry-run builder. Do not instantiate or use a cluster-facing hook."""
    require(
        all(version(package) == wanted for package, wanted in SDK.items()), "unreviewed SDK version"
    )
    client = import_module("kubernetes.client")
    config = import_module("kubernetes.config")
    operator_type = import_module(
        "airflow.providers.cncf.kubernetes.operators.pod"
    ).KubernetesPodOperator
    configuration = client.Configuration()
    config.load_kube_config(
        config_file=str(path),
        client_configuration=configuration,
        persist_config=False,
        context="offline",
    )
    require(
        configuration.host == OFFLINE_API and not configuration.api_key,
        "unexpected API target or identity",
    )
    result = pod.specification(image, manifest)
    source = deepcopy(result["items"][2])
    operator = operator_type(
        task_id="file_fit",
        kubernetes_conn_id=None,
        config_file=str(path),
        in_cluster=False,
        pod_template_dict=source,
        namespace=pod.NAMESPACE,
        random_name_suffix=False,
        base_container_name="worker",
        automount_service_account_token=False,
        retries=0,
        reattach_on_restart=True,
        do_xcom_push=False,
    )
    require(
        operator.retries == 0 and operator.reattach_on_restart and not operator.do_xcom_push,
        "unexpected operator retry policy",
    )
    with client.ApiClient(configuration=configuration) as api:
        result["items"][2] = api.sanitize_for_serialization(
            operator.build_pod_request_obj(dry_run=True)
        )
    validate(result, image, manifest)
    return result


def isolated(home: Path) -> Path:
    """Process-wide, CLI only. Pin fresh local homes before loading optional packages."""
    path = home / "offline-config.json"
    context = dict(cluster="offline", user="offline", namespace=pod.NAMESPACE)
    path.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [dict(name="offline", cluster=dict(server=OFFLINE_API))],
                "contexts": [dict(name="offline", context=context)],
                "users": [dict(name="offline", user={})],
                "current-context": "offline",
            }
        )
    )
    os.environ.clear()
    os.environ.update(
        HOME=str(home),
        PATH=os.defpath,
        KUBECONFIG=str(path),
        AIRFLOW_HOME=str(home / "airflow"),
        AIRFLOW__CORE__LOAD_EXAMPLES="False",
        AIRFLOW__LOGGING__LOGGING_LEVEL="ERROR",
        LANG="C.UTF-8",
    )
    os.chdir(home)

    def deny(event: str, args: tuple[Any, ...]) -> None:
        if event in {
            "socket.connect",
            "socket.bind",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.sendto",
        }:
            raise RuntimeError(f"offline render refused {event}")

    sys.addaudithook(deny)
    return path


def reference(home: Path, root: Path, manifest: str, interpreter: Path) -> str:
    """Dagster stays in a separate environment with its own temporary instance."""
    dag = home / "dagster"
    dag.mkdir()
    (dag / "dagster.yaml").write_text("telemetry:\n  enabled: false\n")
    code = """import sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
from live_worker import reference
print(reference(Path(sys.argv[3]),sys.argv[4],True))
"""
    return subprocess.check_output(
        [
            str(interpreter),
            "-IB",
            "-c",
            code,
            str(BASE / "src"),
            str(BASE / "tools"),
            str(root),
            manifest,
        ],
        cwd=home,
        text=True,
        timeout=80,
        env=dict(PATH=os.defpath, HOME=str(home), DAGSTER_HOME=str(dag), LANG="C.UTF-8"),
    ).strip()


def interrupt(home: Path, root: Path, args: list[str]) -> None:
    """Terminate only the child before linking its model, after its durable checkpoint."""
    code = """import os, signal, sys
from pathlib import Path
from mle_platform.loop import worker
root = Path(sys.argv[sys.argv.index("--root") + 1])
def fault(event, args):
    if event == "os.link" and Path(args[1]) == root / worker.MODEL:
        os.kill(os.getpid(), signal.SIGKILL)
sys.addaudithook(fault)
worker.main()
"""
    child = subprocess.run(
        [sys.executable, "-BS", "-c", code, *args, "--root", str(root)],
        cwd=home,
        text=True,
        capture_output=True,
        timeout=30,
        env=dict(PATH=os.defpath, HOME=str(home), PYTHONPATH=str(BASE / "src")),
    )
    require(
        child.returncode == -signal.SIGKILL
        and (root / worker.CHECKPOINT).is_file()
        and not (root / worker.MODEL).exists()
        and not (root / worker.RECEIPT).exists(),
        "missed the checkpoint interruption",
    )


def expect_refusal(
    root: Path, home: Path, data: Record, job: Record, receipt: str, reason: str
) -> None:
    try:
        worker.collect(root, home / "accepted", data, **job, cost=1, trusted_receipt_digest=receipt)
    except ValueError as error:
        require(reason in str(error), "unexpected collection refusal")
    else:
        raise ValueError("collected an interrupted or duplicate result")


def exercise(home: Path, config: Path, proof: Record, image: str, dagster: Path | None) -> Record:
    data = import_module("temporal_reference").demo_snapshot()
    trial = Intent(
        data["input_digest"],
        0,
        len(data["train"]),
        data["train_cutoff"],
        0,
        1,
        task=f"local-fit/{image}",
    )
    job: Record = dict(trial=trial.key, attempt=1, job_id=digest([trial.key, 1]), ceiling=1)
    root = home / "rendered"
    manifest = worker.prepare(root, data, **job, export_authorized=True)
    plan = pod.specification(image, manifest)
    for key, wanted in {
        "reference": "dagster",
        "image": image,
        "manifest": manifest,
        "intent": trial.key,
        "input_digest": trial.snapshot,
        "attempt": 1,
        "accepted": 1,
        "control_bytes_match": True,
        "ceiling": 1,
        "settled_fixture_credits": 1,
        "missing_input_refused": True,
        "partial_upload_refused": True,
        "stale_snapshot_refused": True,
        "ambiguous_ack_reconciled": True,
        "job_id": job["job_id"],
        "offline_pod_plan_digest": digest(plan),
    }.items():
        require(encode(proof.get(key)) == encode(wanted), f"stale or mismatched {key}")
    start = perf_counter()
    wire = render(image, manifest, config)
    render_ms = (perf_counter() - start) * 1000
    denied = controls(wire, image, manifest)
    args = wire["items"][2]["spec"]["containers"][0]["args"]
    require(args == pod.command(image, manifest), "changed training CLI")
    # These are validated arguments only. No imported image, shell or user command.
    interrupt(home, root, args)
    expect_refusal(root, home, data, job, proof["receipt"], "missing regular file receipt.json")
    receipt = subprocess.check_output(
        [sys.executable, "-BS", "-m", "mle_platform.loop.worker", *args, "--root", str(root)],
        cwd=home,
        text=True,
        timeout=30,
        env=dict(PATH=os.defpath, HOME=str(home), PYTHONPATH=str(BASE / "src")),
    ).strip()
    require(receipt == proof["receipt"], "receipt mismatch")
    model = worker.collect(
        root, home / "accepted", data, **job, cost=1, trusted_receipt_digest=receipt
    )
    require(
        digest(model) == proof["model"]
        and worker.evaluate(model, data["evaluation"]) == proof["evaluation"],
        "model or evaluation mismatch",
    )

    def decisions(candidate: Record) -> str:
        return digest(
            {
                k: [score, score >= POLICY["threshold"]]
                for k, score in scores(candidate, data["evaluation"]).items()
            }
        )

    if dagster:
        other = home / "dagster-fit"
        require(
            worker.prepare(other, data, **job, export_authorized=True) == manifest,
            "different input",
        )
        require(reference(home, other, manifest, dagster) == receipt, "different Dagster receipt")
        for file in (worker.MODEL, worker.CHECKPOINT, worker.RECEIPT):
            require(
                (root / file).read_bytes() == (other / file).read_bytes(), "different worker bytes"
            )
        require(
            decisions(model) == decisions(json.loads((other / worker.MODEL).read_bytes())),
            "decisions differ",
        )
    expect_refusal(root, home, data, job, receipt, "duplicate or conflicting publication")
    accepted = len(list((home / "accepted").iterdir()))
    require(accepted == 1, "unexpected number of collected results")
    return dict(
        scope="Offline KubernetesPodOperator render and local synthetic File CLI replay",
        sdk=SDK,
        render_ms=round(render_ms, 3),
        render_digest=digest(wire),
        wire=wire,
        image=image,
        manifest=manifest,
        intent=trial.key,
        job_id=job["job_id"],
        attempt=job["attempt"],
        evaluation=worker.evaluate(model, data["evaluation"]),
        offline_pod_plan_digest=digest(plan),
        input_digest=trial.snapshot,
        receipt=receipt,
        model=digest(model),
        decision_digest=decisions(model),
        threshold=POLICY["threshold"],
        scored=len(data["evaluation"]),
        historical_dagster_proof_matched=True,
        fresh_dagster_replay=bool(dagster),
        accepted=accepted,
        local_checkpoint_sigkill=True,
        partial_collection_refused=True,
        duplicate_collection_refused=True,
        denied=denied,
        simulated_quota=dict(
            idle=admit(wire, image, manifest, occupied=0),
            occupied=admit(wire, image, manifest, occupied=1),
        ),
        cluster_contacted=False,
        pod_execution=False,
        airflow_scheduler=False,
        provider_cost=None,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proof", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--dagster-python", type=Path)
    args = parser.parse_args()
    dagster = args.dagster_python.absolute() if args.dagster_python else None
    with args.proof.open("rb") as src:
        data = src.read(65537)
        require(len(data) <= 65536, "oversized proof")
    proof = json.loads(data)
    initial = Path.cwd()
    os.umask(0o077)
    with TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
        try:
            home = Path(tmp)
            config = isolated(home)
            result = exercise(home, config, proof, args.image, dagster)
        finally:
            os.chdir(initial)
    print(json.dumps(result, sort_keys=True, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
