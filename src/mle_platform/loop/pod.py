"""Offline CPU-only worker contract. No cluster discovery or scheduling."""

from __future__ import annotations

import re

from .evidence import Record, encode, require

CHANNELS = ("input", "checkpoints", "model", "output")
NAMESPACE = "mle-drill"


def command(image: str, manifest: str) -> list[str]:
    require(re.fullmatch("sha256:[0-9a-f]{64}", image), "expected immutable image digest")
    require(re.fullmatch("[0-9a-f]{64}", manifest), "expected manifest digest")
    return ["train", "--manifest", manifest]


def specification(image: str, manifest: str) -> Record:
    """Plan one attempt with per-manifest claims. Claims and the namespace must preexist."""
    args = command(image, manifest)
    name = "fit-" + manifest[:24]
    labels = {"app": "file-fit"}
    metadata = {"namespace": NAMESPACE, "name": name}
    container = {
        "name": "worker",
        "image": f"offline.invalid/file-fit@{image}",
        "imagePullPolicy": "Never",
        "args": args,
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "250m", "memory": "64Mi"},
            "limits": {"cpu": "500m", "memory": "128Mi"},
        },
        "volumeMounts": [
            {"name": k, "mountPath": f"/opt/ml/{k}", "readOnly": k == "input"} for k in CHANNELS
        ],
    }
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {**metadata, "labels": labels},
        "spec": {
            "serviceAccountName": "file-fit",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 90,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65532,
                "runAsGroup": 65532,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [container],
            "volumes": [
                {
                    "name": k,
                    "persistentVolumeClaim": {"claimName": f"{name}-{k}", "readOnly": k == "input"},
                }
                for k in CHANNELS
            ],
        },
    }
    policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {"namespace": NAMESPACE, "name": "file-fit-deny"},
        "spec": {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress", "Egress"]},
    }
    quota = {
        "apiVersion": "v1",
        "kind": "ResourceQuota",
        "metadata": {"namespace": NAMESPACE, "name": "file-fit-limit"},
        "spec": {
            "hard": {
                "pods": "1",
                "limits.cpu": "500m",
                "limits.memory": "128Mi",
                "requests.nvidia.com/gpu": "0",
            }
        },
    }
    return {"apiVersion": "v1", "kind": "List", "items": [policy, quota, pod]}


def validate_plan(plan: Record, *, image: str, manifest: str) -> None:
    """Review against independently pinned values, including any unexpected fields."""
    require(encode(plan) == encode(specification(image, manifest)), "unapproved worker plan")
