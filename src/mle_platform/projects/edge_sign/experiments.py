"""Read-only release diagnostics and a separate budgeted Temporal study."""

from __future__ import annotations

import math
import os
import random
from collections import Counter, defaultdict
from dataclasses import replace
from pathlib import Path
from statistics import fmean
from time import perf_counter

from mle_platform.loop.evidence import Record, digest, encode, instant, paired, require
from mle_platform.loop.exposure import Allocation, Trial
from mle_platform.loop.planner import Intent, Ledger
from mle_platform.loop.review import sensitivity

from .policy import BOOT, DAY, FIT, POLICY, REVIEW, keyed, known


def profiler_identity(source: str | None) -> str:
    """Bind retries to the reviewed implementation, independent of its installation path."""
    if source is None:
        return "temporal:edge-profile/v1"
    from temporal_reference.batchscope_bridge import source_identity

    return f"batchscope:{source_identity(Path(source))}"


def _check_profile(report: Record, expected: str, *, legacy: bool = False) -> None:
    profile = report["profile"]
    require(profile.get("version") == "edge-profile/v1", "unexpected study profile")
    actual = "temporal:edge-profile/v1"
    if "batchscope" in profile:
        external = profile["batchscope"]
        require(external.get("version") == "batchscope-sign/v1", "unexpected external profile")
        actual = f"batchscope:{external['sha256']}"
    require(actual == expected, "changed profiler")
    if not legacy:
        require(report.get("profiler") == expected, "changed profiler binding")


def study(source: Path, out: Path) -> Record:
    from temporal_reference.edge_study import SEEDS, run_study
    from temporal_reference.edges import load_edges

    from mle_platform.orchestration.cycles import read, write

    script = os.environ.get("BATCHSCOPE_SOURCE")
    profiler = profiler_identity(script)
    data = load_edges(source, train_cutoff=FIT, evaluation_cutoff=REVIEW)
    budget = 5 * len(SEEDS)
    intent = Intent(
        data["input_digest"],
        0,
        len(data["evaluation"]),
        data["evaluation_cutoff"],
        0,
        budget,
        f"edge-shadow-v2/{profiler}",
    )
    ledger = Ledger(out / "trials.db", budget)
    try:
        path = out / "study.json"
        previous = ledger.db.execute("SELECT id,state,cost,result FROM jobs").fetchall()
        original = replace(intent, task="edge-shadow-v1")
        if previous and previous[0][0] == original.key:
            # The old task identity did not bind the profiler. Read sealed studies
            # only. An interrupted legacy study needs a new output directory.
            require(len(previous) == 1 and path.is_file(), "unbound legacy study")
            legacy = read(path)
            require(
                previous[0][1:] == ("settled", budget, digest(legacy))
                and legacy["input_digest"] == intent.snapshot
                and legacy["status"] == "shadow_only",
                "unverified legacy study",
            )
            _check_profile(legacy, profiler, legacy=True)
            return dict(
                status=legacy["status"],
                trials=Counter(t["arm"] for t in legacy["trials"]),
                observations=legacy["counts"],
                profiler=profiler,
            )
        require(
            not previous or (len(previous) == 1 and previous[0][0] == intent.key),
            "changed study input or profiler",
        )
        require(previous or not path.exists(), "unbound study file")
        action, fence = ledger.wake(intent, intent.due, head=0)
        require(
            action in {"reserve", "reserved", "reconcile", "settled"}, "trial budget unavailable"
        )
        if action in {"reserve", "reserved"}:
            ledger.transition(intent, fence, intent.due, phase="submitting")
        job = f"local-{intent.key}"
        state, provider, outcome = ledger.db.execute(
            "select state,provider,result from jobs where id=?", (intent.key,)
        ).fetchone()
        if state == "submitting":
            ledger.transition(intent, fence, intent.due, phase="submitted", provider=job)
        else:
            require(provider == job, "trial identity changed")
        if path.is_file():
            report = read(path)
            require(state != "settled" or outcome == digest(report), "changed settled study")
        else:
            require(state != "settled", "lost study")
            report = run_study(source, batchscope=script)
            report["profiler"] = profiler
        _check_profile(report, profiler)
        require(
            report["status"] == "shadow_only" and report["input_digest"] == intent.snapshot,
            "changed study",
        )
        arms = Counter(t["arm"] for t in report["trials"])
        require(len(arms) == 5 and set(arms.values()) == {len(SEEDS)}, "unequal trial counts")
        if state != "settled":
            write(path, report)
            ledger.transition(
                intent,
                fence,
                intent.due,
                phase="settled",
                provider=job,
                cost=len(report["trials"]),
                result=digest(report),
            )
        require(ledger.wake(intent, intent.due, head=0)[0] == "settled", "duplicate dispatch")
        return dict(
            status=report["status"], trials=arms, observations=report["counts"], profiler=profiler
        )
    finally:
        ledger.close()


def review_controls(rows: list[Record], a: list[float], b: list[float]) -> Record:
    """Disjoint case blocks. Only the final audit has access to pending values."""
    left, right = keyed(rows, a), keyed(rows, b)
    by_id = {r["case_id"]: r for r in rows}
    reports = []
    for end in range(BOOT + 28 * DAY, REVIEW - 7 * DAY, 28 * DAY):
        cohort = [
            r for r in rows if end - 28 * DAY < instant(r["prediction_time"]).timestamp() <= end
        ]
        current = known(cohort, end)
        unresolved = [k for k, v in current.items() if v is None]
        if not 2 <= len(unresolved) <= 100:
            continue
        x = {k: left[k] for k in current}
        y = {k: right[k] for k in current}
        frozen = paired(x, y, current, **POLICY)
        widths = frozen["width_by_group"]
        costs = {k: 1 + int(digest(["cost", k])[:2], 16) % 3 for k in widths}
        budget = sum(costs.values()) // 2
        started = perf_counter()
        exact = sensitivity(widths, costs, budget)
        elapsed = perf_counter() - started
        alternatives = {
            "exact": exact["groups"],
            "uniform": random.Random(end).sample(unresolved, len(unresolved)),
            "oldest": sorted(widths, key=lambda k: (by_id[k]["prediction_time"], k)),
            "ratio": sorted(widths, key=lambda k: -widths[k] / costs[k]),
        }
        controls = {}
        full = known(cohort, REVIEW)
        oracle = paired(x, y, full, **POLICY)["decision"]
        for method, order in alternatives.items():
            spent = 0
            revealed = current.copy()
            for k in order:
                if spent + costs[k] <= budget:
                    spent += costs[k]
                    revealed[k] = full[k]
            result = paired(x, y, revealed, **POLICY)
            controls[method] = dict(
                cost=spent,
                width=result["upper"] - result["lower"],
                decision=result["decision"],
                wrong_decision=result["decision"] not in ("HOLD", oracle),
            )
        require(
            all(c["width"] + 1e-12 >= controls["exact"]["width"] for c in controls.values()),
            "oracle mismatch",
        )
        reports.append(
            dict(
                end=end,
                pending=len(widths),
                oracle=oracle,
                budget=budget,
                controls=controls,
                seconds=elapsed,
            )
        )
    require(reports, "no review episodes")
    return dict(
        episodes=reports,
        mean_remaining_width={
            k: fmean(r["controls"][k]["width"] for r in reports) for k in reports[0]["controls"]
        },
    )


def audit_shadow(path: Path, rows: list[Record], model: str) -> Record:
    """Replay source-unit assignment, with target overlap as an interference diagnostic."""
    trial = Trial(
        "sign-1",
        "edge",
        model,
        "shadow",
        2000,
        500,
        "2017-01-01T00:00:00Z",
        "pause on shared targets or absolute z > 3",
    )
    # Recreate in memory on repeat. The only persisted result is the aggregate stop record.
    store = Allocation(Path(":memory:"), trial)
    assignments: dict[str, str] = {}
    targets: dict[str, set[str]] = defaultdict(set)
    counts: Counter[str] = Counter()
    try:
        for row in rows:
            source, target = row["case_id"].split("/")
            bucket = int(digest([trial.tenant, trial.name, source])[:16], 16) * 10000 // (1 << 64)
            observed = model if bucket < trial.basis_points else None
            arm = store.record(
                tenant=trial.tenant,
                unit=source,
                request=row["case_id"],
                now=row["prediction_time"],
                observed=observed,
            )
            require(assignments.setdefault(source, arm) == arm, "unstable assignment")
            targets[target].add(arm)
            counts[arm] += 1
        n = len(assignments)
        z = (list(assignments.values()).count("shadow") - 0.2 * n) / math.sqrt(0.16 * n)
        shared = sum(len(group) > 1 for group in targets.values())
        stop = "shared targets" if shared else "sample ratio" if abs(z) > 3 else "fixed horizon"
        store.stop(stop)
        report = dict(
            mode="simulated shadow",
            units=n,
            requests=counts,
            shared_targets=shared,
            unit_z=z,
            stop=stop,
            protocol=digest(vars(trial)),
            artifact=model,
            pending_at_close=sum(v is None for v in known(rows, REVIEW - 7 * DAY).values()),
        )
        path.write_bytes(encode(report))
        return report
    finally:
        store.close()
