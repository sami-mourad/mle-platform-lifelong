"""Disposable kind cluster on an internal Docker network, synthetic fixture only."""

from __future__ import annotations

import argparse
import base64
import json
import re
import secrets
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from airflow_rehearsal import SDK, expect_refusal, reference

from mle_platform.loop import pod, worker
from mle_platform.loop.evidence import Record, digest, encode, require, scores
from mle_platform.loop.journal import POLICY
from mle_platform.loop.planner import Intent

NODE = (
    "kindest/node:v1.34.11@sha256:44e222ee2132dab25ff87301682f89eb82c7880ea3a1bf543bfe9708fd08d67d"
)
KIND = "aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d"
NAME = pod.NAMESPACE
ROOT = "/var/local/file-fit"


def resources(node: str, image: str, manifest: str) -> list[Record]:
    require(re.fullmatch(r"life-[a-f0-9]{12}-control-plane", node), "wrong node")
    net, quota, request = pod.specification(image, manifest)["items"]
    items: list[Record] = [
        dict(
            apiVersion="v1",
            kind="Namespace",
            metadata=dict(name=NAME, labels={"pod-security.kubernetes.io/enforce": "restricted"}),
        ),
        net,
        quota,
    ]
    for label in ("file-fit", "launcher"):
        items.append(
            dict(
                apiVersion="v1",
                kind="ServiceAccount",
                automountServiceAccountToken=False,
                metadata=dict(name=label, namespace=NAME),
            )
        )
    group = "rbac.authorization.k8s.io"
    header = dict(apiVersion=group + "/v1", metadata=dict(name="launch", namespace=NAME))
    items.append(
        dict(
            **header,
            kind="Role",
            rules=[
                dict(
                    apiGroups=[""],
                    resources=["pods"],
                    verbs=["create", "get", "list", "watch", "patch", "delete"],
                ),
                dict(
                    apiGroups=[""], resources=["pods/log", "events"], verbs=["get", "list", "watch"]
                ),
            ],
        )
    )
    items.append(
        dict(
            **header,
            kind="RoleBinding",
            subjects=[dict(kind="ServiceAccount", name="launcher", namespace=NAME)],
            roleRef=dict(apiGroup=group, kind="Role", name="launch"),
        )
    )
    for vol in request["spec"]["volumes"]:
        claim = vol["persistentVolumeClaim"]["claimName"]
        access = dict(accessModes=["ReadWriteOnce"], storageClassName="")
        affinity = dict(
            required=dict(
                nodeSelectorTerms=[
                    dict(
                        matchExpressions=[
                            dict(key="kubernetes.io/hostname", operator="In", values=[node])
                        ]
                    )
                ]
            )
        )
        items.append(
            dict(
                apiVersion="v1",
                kind="PersistentVolume",
                metadata=dict(name=claim),
                spec=dict(
                    **access,
                    capacity=dict(storage="4Mi"),
                    local=dict(path=ROOT + "/" + vol["name"]),
                    nodeAffinity=affinity,
                    persistentVolumeReclaimPolicy="Retain",
                ),
            )
        )
        items.append(
            dict(
                apiVersion="v1",
                kind="PersistentVolumeClaim",
                metadata=dict(name=claim, namespace=NAME),
                spec=dict(**access, volumeName=claim, resources=dict(requests=dict(storage="4Mi"))),
            )
        )
    return items


class Cluster:
    def __init__(self, name: str, home: Path) -> None:
        require(re.fullmatch(r"life-[a-f0-9]{12}", name), "invalid rehearsal")
        self.name = name
        self.node = name + "-control-plane"
        self.home = home
        self.env = dict(
            HOME=str(home),
            PATH="/usr/local/bin:/usr/bin:/bin",
            KUBECONFIG=str(home / "config"),
            DOCKER_HOST="unix:///var/run/docker.sock",
            KIND_EXPERIMENTAL_PROVIDER="docker",
            KIND_EXPERIMENTAL_DOCKER_NETWORK=name,
        )

    def call(self, *argv: str, data: bytes | None = None, timeout: int = 70) -> bytes:
        return subprocess.check_output(
            argv, input=data, env=self.env, cwd=self.home, timeout=timeout
        )

    def inside(self, cmd: str) -> bytes:
        return self.call(
            "docker",
            "exec",
            "-i",
            self.node,
            "sh",
            "-eu",
            data=("export KUBECONFIG=/etc/kubernetes/admin.conf\n" + cmd).encode(),
        )

    def setup(self, channel: bytes, image: str, manifest: str) -> None:
        objects = resources(self.node, image, manifest)
        require(sha256(channel).hexdigest() == manifest, "wrong input bytes")
        creation = encode(dict(apiVersion="v1", kind="List", items=objects)).decode()
        text = self.inside(f"""test "$(hostname)" = "{self.node}"
test "$(kubectl get nodes -o jsonpath='{{.items[0].metadata.name}}')" = "{self.node}"
mkdir -p {ROOT}/input/data/train {ROOT}/checkpoints {ROOT}/model {ROOT}/output/data
chown -R 65532:65532 {ROOT}/checkpoints {ROOT}/model {ROOT}/output
echo '{base64.b64encode(channel).decode()}' | base64 -d >{ROOT}/input/data/train/job.json
chmod 0444 {ROOT}/input/data/train/job.json
kubectl create -f - >/dev/null <<'OBJECTS'
{creation}
OBJECTS
kubectl wait --for=jsonpath='{{.status.phase}}'=Bound --timeout=30s -n {NAME} pvc --all >/dev/null
kubectl auth can-i get secrets --as=system:serviceaccount:{NAME}:launcher -n {NAME} || test $? = 1
kubectl auth can-i create pods --as=system:serviceaccount:{NAME}:file-fit -n {NAME} || test $? = 1
kubectl auth can-i create pods --as=system:serviceaccount:{NAME}:launcher -n {NAME}
kubectl auth can-i create pods --as=system:serviceaccount:{NAME}:launcher -n default || test $? = 1
""")
        require(text.split() == [b"no", b"no", b"yes", b"no"], "RBAC mismatch")

    def operator(self, libs: Path, image: str, manifest: str) -> Record:
        parts = self.inside(f"""base64 -w0 /etc/kubernetes/pki/ca.crt
echo
kubectl -n {NAME} create token launcher --duration=10m
echo
crictl images -o json
""").split(b"\n", 2)
        identity = json.loads(parts[2])["images"]
        refs = [
            ref
            for row in identity
            for ref in row.get("repoDigests") or []
            if ref == "docker.io/library/file-fit@" + image
        ]
        require(len(refs) == 1, "unbound image")
        spec = pod.specification(image, manifest)["items"][2]
        spec["spec"]["containers"][0]["image"] = refs[0]
        code = Path(__file__).with_name("kind_operator.py").resolve()
        require(libs.is_dir() and "," not in str(libs) + str(code), "bad mount")
        packet = dict(
            pod=spec, ca=parts[0].decode(), token=parts[1].decode(), node=self.node, sdk=SDK
        )
        raw = self.call(
            "docker",
            "run",
            "--rm",
            "--cidfile",
            str(self.home / "operator.id"),
            "-i",
            "--pull=never",
            "--network",
            self.name,
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--tmpfs",
            "/tmp:rw,mode=1777,size=256m",
            "--user",
            "65532:65532",
            "--memory=900m",
            "-e",
            "HOME=/tmp",
            "-e",
            "PYTHONPATH=/libs",
            "--mount",
            f"type=bind,src={libs},dst=/libs,readonly",
            "--mount",
            f"type=bind,src={code},dst=/check.py,readonly",
            "--entrypoint",
            "python",
            image,
            "-B",
            "/check.py",
            data=encode(packet),
            timeout=200,
        )
        report: Record = json.loads(raw.splitlines()[-1])
        return report

    def collect(self, root: Path) -> None:
        paths = (worker.CHECKPOINT, worker.MODEL, worker.RECEIPT)
        output = self.inside(
            "".join(
                f"test -f {ROOT}/{p} && test ! -L {ROOT}/{p} && base64 -w0 {ROOT}/{p}\necho\n"
                for p in paths
            )
        )
        for name, row in zip(paths, output.splitlines(), strict=True):
            (root / name).parent.mkdir(exist_ok=True, parents=True)
            (root / name).write_bytes(base64.b64decode(row, validate=True))


def stage(home: Path, image: str) -> tuple[Record, Record, str]:
    data = import_module("temporal_reference").demo_snapshot()
    intent = Intent(
        data["input_digest"],
        0,
        len(data["train"]),
        data["train_cutoff"],
        0,
        1,
        task=f"local-fit/{image}",
    )
    job: Record = dict(trial=intent.key, attempt=1, job_id=digest([intent.key, 1]), ceiling=1)
    manifest = worker.prepare(home / "worker", data, **job, export_authorized=True)
    return data, job, manifest


def compare(home: Path, image: str, operator: Record, dagster: Path, proof: Record) -> Record:
    data, job, manifest = stage(home, image)
    root = home / "worker"
    direct = home / "dagster-fit"
    require(
        worker.prepare(direct, data, **job, export_authorized=True) == manifest, "changed input"
    )
    receipt = reference(home, direct, manifest, dagster)
    require(
        operator["killed_after_checkpoint"]
        and operator["distinct_replacement"]
        and operator["restart_count"] == 0,
        "missing Pod replacement",
    )
    require(
        set(operator["denied"]) == {"gpu", "occupied", "namespace", "cpu"},
        "missing negative control",
    )
    require(
        receipt == proof["receipt"] == operator["receipt"]
        and job["trial"] == proof["intent"]
        and image == proof["image"]
        and proof["manifest"] == manifest,
        "reference mismatch",
    )
    require(
        operator["checkpoint"] == sha256((root / worker.CHECKPOINT).read_bytes()).hexdigest(),
        "lost checkpoint",
    )
    for filename in (worker.MODEL, worker.CHECKPOINT, worker.RECEIPT):
        require(
            (root / filename).read_bytes() == (direct / filename).read_bytes(),
            "worker bytes differ",
        )
    model = worker.collect(
        root, home / "accepted", data, **job, cost=1, trusted_receipt_digest=receipt
    )
    expect_refusal(root, home, data, job, receipt, "duplicate or conflicting publication")
    require(len(list((home / "accepted").iterdir())) == 1, "multiple results")
    require(
        digest(model) == proof["model"]
        and worker.evaluate(model, data["evaluation"]) == proof["evaluation"],
        "candidate mismatch",
    )

    def decisions(candidate: Record) -> str:
        return digest(
            {
                k: [v, v >= POLICY["threshold"]]
                for k, v in scores(candidate, data["evaluation"]).items()
            }
        )

    require(
        decisions(model) == decisions(json.loads((direct / worker.MODEL).read_bytes())),
        "decision mismatch",
    )
    return dict(
        **operator,
        kind="v0.33.0",
        node_image=NODE,
        kind_sha256=KIND,
        worker_image=image,
        intent=job["trial"],
        job_id=job["job_id"],
        input_digest=data["input_digest"],
        manifest=manifest,
        model=digest(model),
        decision_digest=decisions(model),
        threshold=POLICY["threshold"],
        evaluation=worker.evaluate(model, data["evaluation"]),
        scored=len(data["evaluation"]),
        accepted=1,
        duplicate_refused=True,
        dagster_reference=True,
        applicable_data="synthetic only",
        cluster_network="internal Docker bridge",
        policy=dict(
            launcher_cannot_read_secrets=True,
            worker_cannot_create_pods=True,
            restricted_pod_security=True,
        ),
        attempt=1,
        ceiling=1,
        settled_fixture_credits=1,
        per_pod_network_isolation_tested=False,
        cloud=False,
        autoscaling=False,
        provider_cost=None,
    )


def verified_kind(kind: Path) -> str:
    require(kind.is_file() and sha256(kind.read_bytes()).hexdigest() == KIND, "unknown kind binary")
    return str(kind.resolve())


@contextmanager
def provision(cluster: Cluster, kind: Path, image: str) -> Iterator[bool]:
    binary = verified_kind(kind)
    name = cluster.name
    call = cluster.call
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "bad worker image")
    selector = "label=io.x-k8s.kind.cluster=" + name
    require(not call("docker", "ps", "-aq", "--filter", selector).strip(), "cluster name collision")
    require(
        call("docker", "image", "inspect", "--format", "{{.Id}}", image).decode().strip() == image,
        "wrong Docker ID",
    )
    call("docker", "image", "inspect", "--format", "{{.Id}}", NODE)
    network = (
        call(
            "docker",
            "network",
            "create",
            "--driver",
            "bridge",
            "--internal",
            "--label",
            "lifelong.cluster=" + name,
            name,
        )
        .decode()
        .strip()
    )
    try:
        # An internal bridge has no default route. Give the node entrypoint a private DNS target.
        helper = (
            call(
                "docker",
                "run",
                "--pull=never",
                "--rm",
                "-d",
                "--network",
                name,
                "--name",
                name + "-dns",
                "--label",
                "lifelong.cluster=" + name,
                "--network-alias",
                "host.docker.internal",
                "--read-only",
                "--cap-drop=ALL",
                "--user",
                "65532:65532",
                "--entrypoint",
                "sleep",
                image,
                "1200",
            )
            .decode()
            .strip()
        )
        try:
            require(
                call("docker", "network", "inspect", "--format", "{{.Internal}}", network).strip()
                == b"true",
                "network is not private",
            )
            args = ["--name", name, "--kubeconfig", cluster.env["KUBECONFIG"]]
            try:
                result = subprocess.run(
                    [
                        binary,
                        "create",
                        "cluster",
                        *args,
                        "--image",
                        NODE,
                        "--retain",
                        "--wait",
                        "100s",
                    ],
                    capture_output=True,
                    env=cluster.env,
                    cwd=cluster.home,
                    timeout=360,
                    check=False,
                )
                # The Windows Docker bridge omits the API port. Use only the node's internal client.
                require(
                    result.returncode == 0
                    or (
                        b"failed to get api server port" in result.stderr
                        and b"Ready after" in result.stderr
                    ),
                    "kind failed before readiness",
                )
                ports = (
                    json.loads(
                        call(
                            "docker",
                            "inspect",
                            "--format",
                            "{{json .NetworkSettings.Ports}}",
                            cluster.node,
                        )
                    )
                    or {}
                )
                require(not any(ports.values()), "published API port")
                require(
                    cluster.inside("kubectl get --raw=/readyz").strip() == b"ok", "API not ready"
                )
                archive = call("docker", "image", "save", image)
                call(
                    "docker",
                    "exec",
                    "-i",
                    cluster.node,
                    "ctr",
                    "--namespace=k8s.io",
                    "images",
                    "import",
                    "--digests",
                    "-",
                    data=archive,
                )
                # CRI canonicalizes unqualified imports, while containerd keeps their original names.
                cluster.inside(f"""source=$(ctr -n k8s.io images list -q | grep -E '^import-.*@{image}$')
ctr -n k8s.io images tag "$source" docker.io/library/file-fit@{image}
""")
                yield result.returncode == 0
            finally:
                # The Docker client may time out while the daemon still owns the SDK container.
                try:
                    cid = cluster.home / "operator.id"
                    if cid.is_file():
                        client_id = cid.read_text().strip()
                        if (
                            re.fullmatch("[a-f0-9]{64}", client_id)
                            and call("docker", "ps", "-aq", "--filter", "id=" + client_id).strip()
                        ):
                            call("docker", "stop", "--time", "2", client_id)
                finally:
                    call(binary, "delete", "cluster", *args, timeout=130)
                require(
                    not call(
                        "docker", "ps", "-aq", "--filter", "label=io.x-k8s.kind.cluster=" + name
                    ).strip(),
                    "remaining cluster container",
                )
        finally:
            if call("docker", "ps", "-aq", "--filter", "id=" + helper).strip():
                call("docker", "stop", "--time", "2", helper)
    finally:
        call("docker", "network", "rm", network)
        require(
            not call("docker", "network", "ls", "-q", "--filter", "id=" + network).strip(),
            "network remained",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-disposable-kind", action="store_true", required=True)
    parser.add_argument("--kind", type=Path, required=True)
    parser.add_argument("--dagster-python", type=Path, required=True)
    parser.add_argument("--airflow-libs", type=Path, required=True)
    parser.add_argument(
        "--image", required=True, help="independently trusted digest of local worker"
    )
    parser.add_argument("--dagster-proof", type=Path, required=True)
    opts = parser.parse_args()
    proof = json.loads(opts.dagster_proof.read_bytes())
    with TemporaryDirectory(prefix="mle-kind-") as tmp:
        home = Path(tmp).resolve()
        data, job, manifest = stage(home, opts.image)
        require(
            proof.get("reference") == "dagster"
            and proof.get("image") == opts.image
            and proof.get("input_digest") == data["input_digest"]
            and proof.get("manifest") == manifest
            and proof.get("job_id") == job["job_id"],
            "different workload",
        )
        cluster = Cluster("life-" + secrets.token_hex(6), home)
        print("Disposable kind cluster", cluster.name, file=sys.stderr, flush=True)
        with provision(cluster, opts.kind, opts.image) as exported:
            cluster.setup((home / "worker" / worker.CHANNEL).read_bytes(), opts.image, manifest)
            operator = cluster.operator(opts.airflow_libs.resolve(), opts.image, manifest)
            cluster.collect(home / "worker")
        report = compare(home, opts.image, operator, opts.dagster_python.absolute(), proof)
        report.update(
            teardown_verified=True, host_api_published=False, host_kubeconfig_export=exported
        )
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
