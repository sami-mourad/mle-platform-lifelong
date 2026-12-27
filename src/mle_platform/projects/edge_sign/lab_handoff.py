"""Verify a completed historical replay, then pass aggregate evidence to the lab runner."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from importlib import import_module
from pathlib import Path

from mle_platform.loop import exposure
from mle_platform.loop.evidence import Record, digest, require
from mle_platform.loop.exposure import Allocation, Trial

from .registry import tree

TENANT = "edge-research"
CAP = 8


def check_stores(root: Path, bundle: Record) -> None:
    model, tag = bundle["tag"].split(":")
    require(model == "edge_sign_replay" and tag.isalnum(), "invalid local model reference")
    store = root / "bento" / "models" / model / tag
    require(not store.is_symlink() and tree(store) == bundle["store"], "BentoML store mismatch")
    require(tree(store / "mlflow_model") == bundle["artifact"], "BentoML payload mismatch")
    originals = [
        p
        for p in (root / "models" / "models").glob("m-*/artifacts")
        if not p.is_symlink() and tree(p) == bundle["artifact"]
    ]
    require(len(originals) == 1, "missing or ambiguous MLflow artifact")


def source(root: Path) -> tuple[Record, list[Record]]:
    """Read a trusted, quiescent replay. Never deserialize or activate a model."""
    report = json.loads((root / "report.json").read_bytes())
    rows = json.loads((root / "observed.json").read_bytes())
    require(
        report["status"] == "verified" and report["observed_digest"] == digest(rows),
        "unverified observation set",
    )
    require(
        len(report["releases"]) == 3 and len({r["attempt"] for r in rows}) == len(rows),
        "invalid release or receipt count",
    )
    releases = []
    previous = None
    with closing(sqlite3.connect((root / "authority.db").as_uri() + "?mode=ro", uri=True)) as db:
        records = db.execute(
            "SELECT epoch,approval,event,mirror FROM release ORDER BY epoch"
        ).fetchall()
        for i, (entry, release, kind) in enumerate(
            zip(records, report["releases"], ("bootstrap", "promotion", "recovery"), strict=True), 1
        ):
            epoch, approval, raw, mirror = entry
            event = json.loads(raw)
            bundle = event["bundle"]
            evidence = event["evidence"]
            require(
                epoch == release["epoch"] == i
                and mirror == 1
                and event["parent"] == i - 1
                and event["previous"] == previous
                and digest(event) == approval == release["approval"]
                and release["artifact"] == bundle["artifact"]
                and release["version"] == bundle["version"]
                and evidence == release["evidence"]
                and evidence["kind"] == kind
                and evidence["decision"] == "RECOMMEND"
                and evidence["bundle"] == digest(bundle),
                "unbound release",
            )
            check_stores(root, bundle)
            releases.append(
                dict(
                    epoch=i,
                    approval=approval,
                    bundle=digest(bundle),
                    artifact=bundle["artifact"],
                    store=bundle["store"],
                    contract=digest(bundle["contract"]),
                )
            )
            previous = approval
        logged = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT payload FROM receipt WHERE attempt NOT LIKE 'http-%' ORDER BY attempt"
            )
        ]
        require(logged == rows, "receipt mismatch")
    a, b, c = releases
    require(
        a["bundle"] == c["bundle"]
        and a["artifact"] != b["artifact"]
        and a["contract"] == b["contract"] == c["contract"],
        "incompatible recovery",
    )
    counts: Counter[int] = Counter()
    for r in rows:
        epoch = r["epoch"]
        require(
            type(epoch) is int
            and 1 <= epoch <= 3
            and all(r[k] == releases[epoch - 1][k] for k in ("bundle", "artifact")),
            "wrong observed release",
        )
        counts[epoch] += 1
    require(set(counts) == {1, 2, 3}, "missing observed generation")
    return dict(
        tenant=TENANT,
        mode="historical simulation",
        releases=releases,
        observed_digest=digest(rows),
        counts=[counts[i] for i in (1, 2, 3)],
        cap=CAP,
    ), rows


def canary(manifest: Record, rows: list[Record]) -> Record:
    """Bound a simulation on actual epoch-two observations without serving the withdrawn model."""
    require(
        manifest["tenant"] == TENANT and digest(rows) == manifest["observed_digest"], "wrong input"
    )
    model = manifest["releases"][1]["artifact"]
    trial = Trial(
        "historical-canary", TENANT, model, "canary", 1000, CAP, "2017-01-01T00:00:00Z", "cap"
    )
    ledger = Allocation(Path(":memory:"), trial)

    def denied(reason: str, **request: str) -> None:
        try:
            ledger.record(**request)
        except ValueError as exc:
            if str(exc) != reason:
                raise
        else:
            raise RuntimeError("failed canary control")

    try:
        for row in sorted(rows, key=lambda r: r["feature_time"]):
            if row["epoch"] != 2:
                continue
            unit = digest(row["attempt"])
            bucket = int(digest([TENANT, trial.name, unit])[:16], 16) * 10000 // (1 << 64)
            if bucket >= trial.basis_points:
                continue
            args = dict(
                tenant=TENANT,
                unit=unit,
                request=unit,
                now=row["feature_time"],
                observed=row["artifact"],
            )
            denied("wrong tenant or missing identity", **dict(args, tenant="other"))
            try:
                ledger.record(**args)
            except ValueError as exc:
                if str(exc) != "exposure cap":
                    raise
                ledger.stop("cap")
                denied("allocation paused", **args)
                break
        else:
            raise ValueError("insufficient observations to exercise cap")
        observed = ledger.db.execute(
            "SELECT observed,COUNT(*) FROM receipt GROUP BY observed"
        ).fetchall()
        require(observed == [(model, CAP)], "canary exposure mismatch")
        return dict(
            manifest=digest(manifest),
            tenant=TENANT,
            observed=observed[0][0],
            exposures=observed[0][1],
            basis_points=trial.basis_points,
            cross_tenant="denied",
            overflow="denied",
            after_stop="denied",
        )
    finally:
        ledger.close()


def revert(manifest: Record, receipt: Record) -> Record:
    a, b, c = manifest["releases"]
    require(
        receipt["manifest"] == digest(manifest)
        and receipt["tenant"] == manifest["tenant"] == TENANT
        and receipt["observed"] == b["artifact"]
        and receipt["basis_points"] == 1000
        and type(receipt["exposures"]) is int
        and receipt["exposures"] == manifest["cap"] == CAP
        and all(receipt[k] == "denied" for k in ("cross_tenant", "overflow", "after_stop")),
        "invalid deployment receipt",
    )
    require(
        c["epoch"] == b["epoch"] + 1
        and c["bundle"] == a["bundle"]
        and c["artifact"] == a["artifact"] != b["artifact"]
        and manifest["counts"][2] > 0,
        "unknown fallback",
    )
    return dict(
        receipt=digest(receipt),
        recovered=c["artifact"],
        generation=c["epoch"],
        fallback_observations=manifest["counts"][2],
        external_exposures=0,
    )


def run(root: Path, workspace: Path) -> Record:
    """Use the installed lab protocol in a dedicated workspace, with no edits to the lab."""
    saved = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        runner = import_module("amls_lab.runner")
    finally:
        sys.dont_write_bytecode = saved
    if not runner.__file__:
        raise ValueError("installed lab source is required")
    lab = Path(runner.__file__).resolve()
    root, workspace = root.resolve(), workspace.resolve()
    require(
        not workspace.is_relative_to(lab.parents[1]) and not workspace.is_relative_to(root),
        "workspace must be separate",
    )
    manifest, rows = source(root)
    revision = digest([p.read_text() for p in (Path(__file__), Path(exposure.__file__), lab)])
    phases = [
        runner.Phase("bind", lambda inputs, _: dict(manifest=digest(inputs))),
        runner.Phase("canary", lambda inputs, _: canary(inputs, rows)),
        runner.Phase("revert", lambda inputs, prior: revert(inputs, prior["canary"])),
    ]
    run_id = "edge-" + digest(manifest)[:20]
    runner.run(workspace, run_id, phases, manifest, revision=revision, max_phases=1)
    runner.run(workspace, run_id, phases, manifest, revision=revision)
    verified = runner.inspect_run(workspace, run_id)
    outputs = verified["outputs"]
    require(
        verified["status"] == "completed"
        and outputs["bind"]["manifest"] == digest(manifest)
        and outputs["canary"] == canary(manifest, rows)
        and outputs["revert"] == revert(manifest, outputs["canary"]),
        "unverified handoff",
    )
    return dict(
        run_id=run_id,
        revision=revision,
        mode=manifest["mode"],
        historical_counts=manifest["counts"],
        receipts=outputs,
        status=verified["status"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(run(args.source.resolve(), args.workspace.resolve()), indent=2, allow_nan=False)
    )
