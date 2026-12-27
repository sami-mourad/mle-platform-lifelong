"""Prepare and collect an attended synthetic GPU trial. No remote submission client."""

from __future__ import annotations

import argparse
import inspect
import json
import os
import re
import secrets
import sys
import time
from importlib import import_module
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "temporal-mle-data-contract/src")]

from mle_platform.loop.evidence import (  # noqa: E402
    Record,
    digest,
    encode,
    paired,
    require,
    validate,
)
from mle_platform.loop.worker import _publish, _read  # noqa: E402

FIXTURE = "301056842102a38c47563efa7469fd2dc5b7f2a6013b49a08f1a21fa9057f119"
LIMITS = {"attempts": 1, "rows": 32, "seconds": 60, "tensor_bytes": 64 * 1024**2}
WEEK = 7 * 86400


def tensor_counts(torch: ModuleType, rows: list[list[int]], device: str) -> list[list[int]]:
    """Exact sufficient statistics for two Laplace-smoothed Bernoulli rates."""
    data = torch.tensor(rows, device=device, dtype=torch.int64)
    if data.device.type != device or tuple(data.shape) != (32, 2):
        raise ValueError("unexpected training tensor")
    match = data[:, :1] == torch.arange(2, device=device, dtype=torch.int64)
    positive = (match * data[:, 1:]).sum(dim=0)
    total = match.sum(dim=0)
    bins: list[list[int]] = torch.stack((positive, total), dim=1).cpu().tolist()
    return bins


# These cells contain the entire worker. No package installation, Drive or service tokens.
SETUP = """import hashlib, json, time
from types import ModuleType
from pathlib import Path
import torch
from google.colab import files

def canonical(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()

def fingerprint(item):
    return hashlib.sha256(canonical(item)).hexdigest()

if not torch.cuda.is_available():
    raise RuntimeError("Select a GPU runtime. CPU fallback is disabled.")
if fingerprint(job) != input("Manifest SHA-256 from local prepare: ").strip():
    raise ValueError("Input changed")
if job["mode"] != "colab" or not job["created"] <= time.time() < job["expires"]:
    raise ValueError("Wrong or expired job")
kernel = get_ipython().kernel.ident
if not isinstance(kernel, str) or not kernel:
    raise RuntimeError("Runtime identity unavailable")
binding = {"manifest": fingerprint(job), "provider_job_id": "colab-" + fingerprint([kernel, job["trial"]])}
print("Register this runtime and trial in WSL before the next cell")
print(binding["provider_job_id"])
"""
FIT = """if fingerprint(binding) != input("Assignment SHA-256 from local register: ").strip():
    raise ValueError("Assignment mismatch")
if binding["manifest"] != fingerprint(job) or time.time() >= job["expires"]:
    raise ValueError("Job changed or expired")
if binding["provider_job_id"] != "colab-" + fingerprint([get_ipython().kernel.ident, job["trial"]]):
    raise ValueError("Runtime changed")
Path("started-" + job["trial"]).touch(exist_ok=False)
torch.cuda.synchronize()
torch.cuda.reset_peak_memory_stats()
start = time.perf_counter_ns()
bins = tensor_counts(torch, job["rows"], "cuda")
torch.cuda.synchronize()
usage = {"device": "cuda", "elapsed_ns": time.perf_counter_ns() - start,
         "peak_cuda_bytes": torch.cuda.max_memory_allocated(), "torch": str(torch.__version__)}
if usage["elapsed_ns"] > job["limits"]["seconds"] * 10**9 or usage["peak_cuda_bytes"] > job["limits"]["tensor_bytes"]:
    raise RuntimeError("Resource budget exceeded")
receipt = {"assignment": fingerprint(binding), "bins": bins, "usage": usage}
filename = "result-" + job["trial"] + ".json"
with open(filename, "xb") as output:
    output.write(canonical(receipt))
print("Record this SHA-256 separately in WSL before collecting the file")
print(fingerprint(receipt))
"""
DOWNLOAD = """files.download(filename)
"""


def fixture() -> Record:
    from temporal_reference import demo_snapshot

    data: Record = demo_snapshot()
    validate(data)
    require(digest(data) == FIXTURE, "synthetic fixture changed")
    return data


def manifest(trial: str, created: int, mode: str, data: Record) -> Record:
    require(type(created) is int and re.fullmatch("[0-9a-f]{32}", trial), "invalid job")
    require(mode in {"colab", "cpu"} and digest(data) == FIXTURE, "wrong mode or fixture")
    return dict(
        version="attended-synthetic/v1",
        trial=trial,
        mode=mode,
        created=created,
        expires=created + WEEK,
        fixture=FIXTURE,
        limits=LIMITS,
        worker=digest([SETUP, inspect.getsource(tensor_counts), FIT, DOWNLOAD]),
        fields=["signal_rate", "label"],
        rows=[[int(row["vector"][0]), row["label"]] for row in data["train"]],
    )


def notebook(job: Record) -> Record:
    intro = (
        "# Attended synthetic fit\n\n"
        "Use a fresh private Colab GPU runtime. Run each cell individually. "
        "Only 32 synthetic training pairs leave WSL. Keep your local job directory. "
        "Follow docs/colab-job.md to bind the runtime and retain the console receipt. "
        "If a download fails, rerun only the last cell. Disconnect when done."
    )
    cells: list[Record] = [dict(id="guide", cell_type="markdown", metadata={}, source=intro)]
    setup = "job = " + encode(job).decode() + "\n" + SETUP + "\n" + inspect.getsource(tensor_counts)
    for name, source in (("register", setup), ("fit", FIT), ("download", DOWNLOAD)):
        cells.append(
            dict(
                id=name,
                cell_type="code",
                metadata={},
                source=source,
                execution_count=None,
                outputs=[],
            )
        )
    return dict(nbformat=4, nbformat_minor=5, metadata={"accelerator": "GPU"}, cells=cells)


def prepare(root: Path, mode: str = "colab") -> Record:
    require(root == root.resolve(), "use a fresh canonical directory")
    job = manifest(secrets.token_hex(16), int(time.time()), mode, fixture())
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    _publish(root / "job.json", encode(job), retry=False)
    if mode == "colab":
        _publish(root / "synthetic.ipynb", encode(notebook(job)), retry=False)
    return dict(manifest=digest(job), trial=job["trial"], mode=mode, expires=job["expires"])


def read(path: Path) -> Record:
    require(
        path.resolve() == path and path.is_file() and path.stat().st_nlink == 1,
        "missing or unsafe receipt",
    )
    require(path.stat().st_size <= 8192, "oversized receipt")
    raw = _read(path)
    item: Record = json.loads(raw)
    require(isinstance(item, dict) and encode(item) == raw, "non-canonical receipt")
    return item


def current(root: Path, mode: str) -> tuple[Record, Record]:
    require(not (root / "accepted.json").exists(), "duplicate collection")
    return check_plan(root, mode, int(time.time()))


def check_plan(root: Path, mode: str, at: int) -> tuple[Record, Record]:
    """Cold verification uses the original local acceptance time, never a new dispatch."""
    job, data = read(root / "job.json"), fixture()
    expected = manifest(job["trial"], job["created"], mode, data)
    require(encode(job) == encode(expected), "stale or incompatible job")
    require(type(at) is int and job["created"] <= at < job["expires"], "expired job")
    if mode == "colab":
        require(_read(root / "synthetic.ipynb") == encode(notebook(job)), "changed notebook")
    return job, data


def register(root: Path, provider: str, expected: str, mode: str = "colab") -> Record:
    job, _ = current(root, mode)
    require(
        expected == digest(job) and re.fullmatch(mode + "-[0-9a-f]{64}", provider),
        "wrong manifest or provider",
    )
    binding = dict(manifest=expected, provider_job_id=provider)
    _publish(root / "assignment.json", encode(binding), retry=False)
    return dict(assignment=digest(binding), provider_job_id=provider)


def review(data: Record, bins: list[list[int]]) -> Record:
    train = data["train"]
    baseline = (sum(row["label"] for row in train) + 1) / (len(train) + 2)
    left, right, labels = {}, {}, {}
    for row in data["evaluation"]:
        key = row["case_id"]
        positive, count = bins[int(row["vector"][0])]
        left[key] = baseline
        right[key] = (positive + 1) / (count + 2)
        labels[key] = row["label"]
    early = paired(left, right, labels, capacity=8)
    labels.update({row["case_id"]: row["label"] for row in data["outcomes"]})
    mature = paired(left, right, labels, capacity=8)
    for stage in (early, mature):
        stage.pop("width_by_group")
    return dict(early=early, mature=mature)


def collect(root: Path, path: Path, console: str, mode: str = "colab") -> Record:
    job, data = current(root, mode)
    item = read(path)
    report = validate_return(root, job, data, item, console, mode)
    accepted_at = int(time.time())
    require(job["created"] <= accepted_at < job["expires"], "expired job")
    accepted = dict(report=report, result=item, accepted_at=accepted_at)
    _publish(root / "accepted.json", encode(accepted), retry=False)
    return report


def validate_return(
    root: Path, job: Record, data: Record, item: Record, console: str, mode: str
) -> Record:
    binding = read(root / "assignment.json")
    require(
        set(binding) == {"provider_job_id", "manifest"}
        and binding["manifest"] == digest(job)
        and re.fullmatch(mode + "-[0-9a-f]{64}", binding["provider_job_id"]),
        "stale binding",
    )
    require(
        console == digest(item)
        and set(item) == {"bins", "assignment", "usage"}
        and item["assignment"] == digest(binding),
        "wrong console receipt or assignment",
    )
    usage = item["usage"]
    gpu = mode == "colab"
    require(
        isinstance(usage, dict)
        and set(usage) == {"device", "elapsed_ns", "peak_cuda_bytes", "torch"}
        and usage["device"] == ("cuda" if gpu else "cpu")
        and isinstance(usage["torch"], str)
        and re.fullmatch(r"[0-9][a-zA-Z0-9.+_-]{1,63}", usage["torch"])
        and type(usage["elapsed_ns"]) is int
        and 0 < usage["elapsed_ns"] <= LIMITS["seconds"] * 10**9
        and type(usage["peak_cuda_bytes"]) is int
        and (
            0 < usage["peak_cuda_bytes"] <= LIMITS["tensor_bytes"]
            if gpu
            else usage["peak_cuda_bytes"] == 0
        ),
        "invalid usage or exceeded limits",
    )
    bins = [
        [sum(y for x, y in job["rows"] if x == i), sum(x == i for x, _ in job["rows"])]
        for i in range(2)
    ]
    require(encode(item["bins"]) == encode(bins), "incompatible model")
    report = dict(
        mode=mode,
        provider_job_id=binding["provider_job_id"],
        manifest=digest(job),
        receipt=console,
        candidate=digest(bins),
        usage=usage,
        limits=LIMITS,
        review=review(data, bins),
        activated=False,
    )
    return report


def cpu(root: Path) -> Record:
    torch = import_module("torch")
    plan = prepare(root, "cpu")
    binding = register(root, "cpu-" + digest(plan), plan["manifest"], "cpu")
    job, _ = current(root, "cpu")
    return cpu_return(root, torch, job, binding["assignment"])


def cpu_return(root: Path, torch: ModuleType, job: Record, assignment: str) -> Record:
    start = time.perf_counter_ns()
    bins = tensor_counts(torch, job["rows"], "cpu")
    result = dict(
        assignment=assignment,
        bins=bins,
        usage=dict(
            device="cpu",
            elapsed_ns=time.perf_counter_ns() - start,
            peak_cuda_bytes=0,
            torch=str(torch.__version__),
        ),
    )
    path = root / "result.json"
    _publish(path, encode(result), retry=False)
    return collect(root, path, digest(result), "cpu")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="op", required=True)
    for name in ("prepare", "register", "collect", "cpu"):
        cmd = sub.add_parser(name)
        cmd.add_argument("workspace", type=Path)
        if name == "register":
            cmd.add_argument("provider")
            cmd.add_argument("manifest")
        if name == "collect":
            cmd.add_argument("result", type=Path)
            cmd.add_argument("console")
    args = parser.parse_args()
    root = args.workspace.absolute()
    if args.op == "cpu":
        report = cpu(root)
    elif args.op == "prepare":
        report = prepare(root)
    elif args.op == "register":
        report = register(root, args.provider, args.manifest)
    else:
        report = collect(root, args.result.absolute(), args.console)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
