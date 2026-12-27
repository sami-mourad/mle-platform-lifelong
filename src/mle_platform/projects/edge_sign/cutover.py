"""Read a trusted completed edge run, rehearse cutover on copies, retain aggregate receipts."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pandas as pd

from mle_platform.loop.evidence import Record, digest, require

from . import canary_http, migration
from .canary_http import CANARY, MAX_REVERT_MS, RATE, Rehearsal, endpoint, preflight, traffic
from .lab_handoff import CAP, TENANT, source
from .migration import inventory, migrate, recover
from .policy import DAY, END, REVIEW, eligible, finish, period
from .registry import scores, tree
from .serving import load_state


def restore(
    service: Rehearsal,
    receipt: Record,
    call: Any,
    state: Record,
    events: list[Record],
    stale: Record,
    previous: Record,
) -> Record:
    old, new = service.bundles
    require(
        receipt["stop"] == service.stop
        and receipt["exposures"] == CAP
        and receipt["observed"] == new["artifact"]
        and receipt["tenant"] == TENANT,
        "invalid canary chain",
    )
    # Check fallback again on the fully disclosed follow-up cohort before committing.
    cohort = finish(period(state["evaluation"], REVIEW, END), state["outcomes"])
    features = pd.DataFrame([r["vector"] for r in cohort], columns=old["contract"]["features"])
    reassessed = eligible(cohort, scores(service.models[0], features), END + 7 * DAY)
    evidence = events[2]["evidence"]
    require(
        reassessed["decision"] == "RECOMMEND"
        and all(evidence[k] == v for k, v in reassessed.items()),
        "fallback no longer meets historical gate",
    )
    result = recover(service.active, old, evidence, stale, digest(receipt))
    service.fallback = True
    index = next(i for i, r in enumerate(service.rows) if r["case_id"] == previous["case_id"])
    status, observed = call(index)
    elapsed = (time.perf_counter() - service.stopped_at) * 1000
    require(
        status == 200
        and observed["epoch"] == 3
        and observed["artifact"] == old["artifact"]
        and observed["score"] == previous["score"]
        and result["remedies"] == CAP,
        "wrong recovered artifact or exposure set",
    )
    require(0 <= elapsed <= MAX_REVERT_MS, "fallback service deadline missed")
    return dict(
        **result,
        switch=vars(service.trial()),
        verified_artifact=observed["artifact"],
        fallback_response=digest(observed),
        stop_to_first_verified_ms=round(elapsed, 3),
        limit_ms=MAX_REVERT_MS,
    )


def _run(root: Path, output: Path) -> Record:
    """CLI only. MLflow and BentoML own process-global configuration."""
    runner = import_module("amls_lab.runner")
    lab = Path(str(runner.__file__)).resolve()
    root, output = root.resolve(), output.resolve()
    require(
        not output.is_relative_to(root) and not output.is_relative_to(lab.parents[1]),
        "use a fresh independent workspace",
    )
    output.mkdir(parents=True, exist_ok=False)
    original = tree(root)
    manifest, observed = source(root)
    report = json.loads((root / "report.json").read_bytes())
    events = report["releases"]
    state = load_state(root)
    a, b = state["bundles"]
    require(
        [digest(a), digest(b), digest(a)] == [r["bundle"] for r in manifest["releases"]]
        and report["input_digest"] == state["input_digest"]
        and digest(report["monitor"]) == events[2]["evidence"]["monitor"],
        "changed bundle or evidence",
    )
    rows = sorted(
        [r for r in observed if r["epoch"] == 2], key=lambda r: (r["feature_time"], r["case_id"])
    )
    prior = next(r for r in observed if r["epoch"] == 3)
    checks = preflight(state, rows, b["artifact"])
    protocol = dict(
        tenant=TENANT,
        name=CANARY,
        unit="source",
        rate_basis_points=RATE,
        cap=CAP,
        stop="pause at cap and recheck baseline",
        limit_ms=MAX_REVERT_MS,
        assignment=checks["canary"]["assignment_digest"],
        randomized=checks["randomized_protocol"],
        randomized_stop=checks["randomized_status"],
        source=digest(manifest),
    )
    revision = digest(
        [
            p.read_text()
            for p in (Path(__file__), Path(migration.__file__), Path(canary_http.__file__), lab)
        ]
    )
    run_id = "cutover-" + digest(protocol)[:20]
    with TemporaryDirectory(dir=output) as temp:
        scratch = Path(temp)
        for k in list(os.environ):
            if k.startswith(("MLFLOW_", "BENTOML_")):
                del os.environ[k]
        os.environ.update(
            HOME=temp,
            BENTOML_HOME=str(scratch / "destination/bento"),
            BENTOML_DO_NOT_TRACK="true",
            MLFLOW_DISABLE_TELEMETRY="true",
            MLFLOW_TRACKING_URI="sqlite:///:memory:",
            MLFLOW_REGISTRY_URI="sqlite:///:memory:",
        )
        service = Rehearsal(scratch / "destination", rows, [a, b])
        # Lab phase locks and the caller's fresh output folder bound this rehearsal to one run.
        outcome: dict[str, Any] = {}

        def migration_phase(inputs: Record, prior_receipts: Record) -> Record:
            result, stale = migrate(scratch, state, events, prior_receipts["inventory"])
            service.register(checks)
            outcome["stale"] = stale
            return dict(**result, protocol=digest(inputs))

        with endpoint(service) as request:
            phases = [
                runner.Phase(
                    "inventory", lambda inputs, _: inventory(root, scratch, state, events)
                ),
                runner.Phase("migrate", migration_phase),
                runner.Phase(
                    "shadow",
                    lambda inputs, _: service.shadow(
                        report["monitor"]["completed"]["score_digest"]
                    ),
                ),
                runner.Phase("canary", lambda inputs, _: traffic(service, request, digest(inputs))),
                runner.Phase(
                    "recover",
                    lambda _, prior_phases: restore(
                        service,
                        prior_phases["canary"],
                        request,
                        state,
                        events,
                        outcome["stale"],
                        prior,
                    ),
                ),
            ]
            runner.run(output, run_id, phases, protocol, revision=revision)
            verified = runner.inspect_run(output, run_id)
            replay = runner.run(output, run_id, phases, protocol, revision=revision)
    receipts = verified["outputs"]
    require(
        verified["status"] == "completed"
        and not replay["executed_phases"]
        and receipts["migrate"]["dry_run"] == digest(receipts["inventory"])
        and receipts["migrate"]["protocol"] == receipts["canary"]["protocol"] == digest(protocol)
        and receipts["recover"]["stop"] == digest(receipts["canary"])
        and receipts["recover"]["verified_artifact"] == a["artifact"]
        and tree(root) == original,
        "cutover verification failed",
    )
    return dict(
        status="verified",
        scope="isolated local replay, simulated assignment on real historical rows",
        mode="loopback HTTP",
        source_unchanged=True,
        source_tree=original,
        protocol=protocol,
        checks=checks,
        run_id=run_id,
        revision=revision,
        phases=receipts,
        phases_reexecuted=0,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    os.umask(0o077)
    result = _run(args.source, args.output)
    path = args.output / "report.json"
    path.write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n")
    print(path)
