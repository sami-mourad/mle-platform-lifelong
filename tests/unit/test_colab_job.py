"""Protocol checks use fabricated receipt fields and never claim hardware execution."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

from mle_platform.loop.evidence import digest, encode

PROVIDER = "colab-" + "f" * 64


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    root = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(root / "tools"))
    if not (root.parent / "temporal-mle-data-contract" / "src").is_dir():
        pytest.skip("requires adjacent Temporal checkout for the pinned synthetic snapshot")
    return import_module("colab_job")


def test_isolated_preparation_and_single_runtime(job: ModuleType, tmp_path: Path) -> None:
    root = tmp_path / "trial"
    cmd = [sys.executable, "-ISB", job.__file__, "prepare", str(root)]
    plan = json.loads(subprocess.check_output(cmd))
    book = json.loads((root / "synthetic.ipynb").read_bytes())
    source = "\n".join(cell["source"] for cell in book["cells"][1:])
    assert "alert-" not in source and "evaluation" not in source and "outcomes" not in source
    assert "cuda.is_available()" in source and "tensor_counts(torch, job" in source
    for cell in book["cells"][1:]:
        assert cell["outputs"] == [] and cell["execution_count"] is None
        compile(cell["source"], "notebook", "exec")
    assert len(job.read(root / "job.json")["rows"]) == 32
    with pytest.raises(ValueError, match="provider"):
        job.register(root, "cpu-" + "f" * 64, plan["manifest"])
    with pytest.raises(ValueError, match="manifest"):
        job.register(root, PROVIDER, "0" * 64)
    job.register(root, PROVIDER, plan["manifest"])
    with pytest.raises(ValueError, match="duplicate"):
        job.register(root, PROVIDER, plan["manifest"])


def test_partial_stale_model_and_wrong_receipt(job: ModuleType, tmp_path: Path) -> None:
    root = tmp_path / "trial"
    plan = job.prepare(root)
    binding = job.register(root, PROVIDER, plan["manifest"])
    usage = dict(device="cuda", peak_cuda_bytes=1024, elapsed_ns=120, torch="2.5.0")
    simulated = dict(assignment=binding["assignment"], bins=[[0, 16], [16, 16]], usage=usage)
    path = tmp_path / "return.json"
    with pytest.raises(ValueError, match="missing"):
        job.collect(root, path, digest(simulated))
    path.write_bytes(encode(simulated)[:-1])
    with pytest.raises(ValueError):
        job.collect(root, path, digest(simulated))
    for change in (
        dict(assignment="1" * 64),
        dict(bins=[[0, 16], [16, 17]]),
        dict(bins=[[False, 16], [16, 16]]),
        dict(unknown=1),
        dict(usage={**usage, "device": "cpu"}),
        dict(usage={**usage, "elapsed_ns": True}),
        dict(usage={**usage, "elapsed_ns": 61 * 10**9}),
        dict(usage={**usage, "peak_cuda_bytes": 1 << 30}),
    ):
        result = {**simulated, **change}
        path.write_bytes(encode(result))
        with pytest.raises(ValueError):
            job.collect(root, path, digest(result))
        assert not (root / "accepted.json").exists()
    path.write_bytes(encode(simulated))
    with pytest.raises(ValueError, match="console"):
        job.collect(root, path, "0" * 64)
    reviewed = job.collect(root, path, digest(simulated))
    assert reviewed["review"]["early"]["decision"] == "HOLD"
    assert reviewed["review"]["mature"]["decision"] == "RECOMMEND"
    assert not reviewed["activated"]
    with pytest.raises(ValueError, match="duplicate collection"):
        job.collect(root, path, digest(simulated))


def test_expired_modified_and_wrong_mode(
    job: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "trial"
    plan = job.prepare(root)
    with pytest.raises(ValueError, match="incompatible"):
        job.current(root, "cpu")
    with monkeypatch.context() as guard:
        guard.setattr(job.time, "time", lambda: plan["expires"])
        with pytest.raises(ValueError, match="expired"):
            job.register(root, PROVIDER, plan["manifest"])
    data = job.read(root / "job.json")
    data["rows"][0][0] = 1
    (root / "job.json").write_bytes(encode(data))
    with pytest.raises(ValueError, match="incompatible"):
        job.register(root, PROVIDER, digest(data))
