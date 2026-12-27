from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.projects.edge_sign.lab_handoff import (
    CAP,
    TENANT,
    canary,
    check_stores,
    revert,
    run,
)
from mle_platform.projects.edge_sign.registry import tree


def test_cap_is_checked_against_observed_digest_and_tenant() -> None:
    rows = [
        dict(epoch=2, feature_time="2016-03-01T00:00:00Z", attempt=str(i), artifact="new")
        for i in range(500)
    ]
    releases = [dict(epoch=i, bundle=a, artifact=a) for i, a in enumerate(("old", "new", "old"), 1)]
    manifest = dict(
        tenant=TENANT, observed_digest=digest(rows), releases=releases, cap=CAP, counts=[1, 500, 1]
    )
    receipt = canary(manifest, rows)
    assert receipt["exposures"] == 8
    assert revert(manifest, receipt)["generation"] == 3
    for key, value in (
        ("tenant", "other"),
        ("observed", "old"),
        ("exposures", 9),
        ("after_stop", "allowed"),
    ):
        with pytest.raises(ValueError, match="invalid deployment"):
            revert(manifest, dict(receipt, **{key: value}))
    with pytest.raises(ValueError, match="wrong input"):
        canary(manifest, rows[:-1])
    releases[2]["bundle"] = "unrelated"
    with pytest.raises(ValueError, match="fallback"):
        revert(manifest, dict(receipt, manifest=digest(manifest)))


def test_both_artifact_stores_are_verified(tmp_path: Path) -> None:
    original = tmp_path / "models/models/m-1/artifacts"
    bento = tmp_path / "bento/models/edge_sign_replay/first"
    for folder in (original, bento / "mlflow_model"):
        folder.mkdir(parents=True)
        (folder / "MLmodel").write_bytes(b"local")
    bundle = dict(tag="edge_sign_replay:first", store=tree(bento), artifact=tree(original))
    check_stores(tmp_path, bundle)
    (original / "MLmodel").write_bytes(b"changed")
    with pytest.raises(ValueError, match="MLflow"):
        check_stores(tmp_path, bundle)
    (bento / "mlflow_model/MLmodel").write_bytes(b"changed")
    with pytest.raises(ValueError, match="BentoML"):
        check_stores(tmp_path, bundle)


@pytest.mark.integration
@pytest.mark.skipif(
    not os.getenv("LAB_EDGE_REPLAY"), reason="requires the lab runner and a completed edge replay"
)
def test_actual_lab_reuses_only_valid_receipts(tmp_path: Path) -> None:
    root = Path(os.environ["LAB_EDGE_REPLAY"])
    first = run(root, tmp_path)
    assert first["historical_counts"] == [1, 1420, 1]
    assert run(root, tmp_path) == first
    receipts = tmp_path / "runs" / first["run_id"] / "receipts"
    path = receipts / "002-canary.json"
    assert "case_id" not in path.read_text()
    envelope = json.loads(path.read_text())
    envelope["record"]["output"]["exposures"] = 100
    path.write_text(json.dumps(envelope))
    with pytest.raises(RuntimeError, match="Invalid record"):
        run(root, tmp_path)
