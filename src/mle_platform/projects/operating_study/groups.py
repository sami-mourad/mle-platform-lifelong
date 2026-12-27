"""Compare shared-label sensitivity on source-disjoint blocks, never send an inquiry."""

from __future__ import annotations

import math
import random
from pathlib import Path
from statistics import fmean
from time import perf_counter_ns

from sklearn.linear_model import SGDClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from mle_platform.loop.evidence import Record, digest, instant, paired, require
from mle_platform.loop.review import sensitivity
from mle_platform.projects.edge_sign.policy import DAY, FIT, REVIEW, known, period

SEEDS = (7, 31, 101)
WINDOW = 28 * DAY


def forecasts(
    train: list[Record], test: list[Record]
) -> tuple[dict[str, float], dict[str, float], dict[str, str]]:
    """One response reveals the same sign to all three forecast comparisons."""
    y = [r["label"] for r in train]
    require(
        set(y) == {0, 1} and all(instant(r["label_time"]).timestamp() <= FIT for r in train),
        "invalid training labels",
    )
    left: dict[str, float] = {}
    right: dict[str, float] = {}
    groups: dict[str, str] = {}
    for seed in SEEDS:
        for target, use_support in [(left, False), (right, True)]:

            def features(rows: list[Record], full: bool = use_support) -> list[list[float]]:
                return [r["vector"] if full else r["vector"][:3] + r["vector"][5:] for r in rows]

            model = make_pipeline(
                StandardScaler(),
                SGDClassifier(
                    loss="log_loss",
                    max_iter=20,
                    tol=None,
                    alpha=0.001,
                    learning_rate="constant",
                    eta0=0.01,
                    average=True,
                    random_state=seed,
                ),
            )
            model.fit(features(train), y)
            for row, prob in zip(test, model.predict_proba(features(test))[:, 1], strict=True):
                g = row["case_id"]
                k = f"{seed}:{g}"
                require(k not in target, "duplicate prediction")
                target[k] = float(prob)
                groups[k] = g
    return left, right, groups


def choose(
    method: str,
    widths: dict[str, float],
    costs: dict[str, int],
    budget: int,
    arrivals: dict[str, str],
    seed: int,
) -> list[str]:
    if method == "exact":
        return list(sensitivity(widths, costs, budget)["groups"])
    if method == "oldest":
        order = sorted(widths, key=lambda k: (arrivals[k], k))
    elif method == "ratio":
        order = sorted(widths, key=lambda k: (-widths[k] / costs[k], k))
    elif method == "uniform":
        order = random.Random(seed).sample(sorted(widths), len(widths))
    else:
        raise ValueError("unknown policy")
    selected = []
    for k in order:
        if costs[k] <= budget:
            budget -= costs[k]
            selected.append(k)
    return selected


def episode(
    rows: list[Record],
    end: int,
    predictions: tuple[dict[str, float], dict[str, float], dict[str, str]],
) -> Record:
    available = known(rows, end)
    left, right, groups = predictions
    group = {k: g for k, g in groups.items() if g in available}
    require(
        len(rows) == len(available)
        and group == {f"{seed}:{g}": g for seed in SEEDS for g in available},
        "duplicate row or missing seed",
    )
    arrivals = {r["case_id"]: r["prediction_time"] for r in rows}

    def assess(labels: dict[str, int | None], *, drop: bool = False) -> Record:
        active = {k: g for k, g in group.items() if not drop or labels[g] is not None}
        if not active:
            return dict(decision="HOLD")
        return paired(
            {k: left[k] for k in active},
            {k: right[k] for k in active},
            {k: labels[g] for k, g in active.items()},
            groups=active,
            capacity=math.ceil(0.30 * len(group)),
            minimum_per_class=1,
        )

    current = assess(available)
    widths = current["width_by_group"]
    costs = {k: 1 + int(digest(["assumed_cost_v1", k])[:2], 16) % 3 for k in widths}
    budget = sum(costs.values()) // 2
    # No later sign or arrival time is passed to the four selection policies.
    selections: Record = {}
    for method in ("exact", "ratio", "oldest", "uniform"):
        started = perf_counter_ns()
        chosen = choose(method, widths, costs, budget, arrivals, end)
        selections[method] = (chosen, perf_counter_ns() - started)
    final = known(rows, end + 7 * DAY)
    require(None not in final.values(), "unresolved audit label")
    oracle = assess(final)["decision"]
    results: Record = {}
    for method, (selected, elapsed) in selections.items():
        checked = {**available, **{g: final[g] for g in selected}}
        result = assess(checked)
        naive = assess(checked, drop=True)["decision"]
        decision = result["decision"]
        results[method] = dict(
            cost=sum(costs[g] for g in selected),
            n_groups=len(selected),
            algorithm_ms=elapsed / 1e6,
            remaining_width=result["upper"] - result["lower"],
            decision=decision,
            harmful=decision not in ("HOLD", oracle),
            naive=naive,
            naive_harmful=naive not in ("HOLD", oracle),
        )
    require(
        all(
            v["remaining_width"] + 1e-12 >= results["exact"]["remaining_width"]
            for v in results.values()
        ),
        "suboptimal exact solution",
    )
    return dict(
        end=end,
        groups=len(available),
        forecasts=len(group),
        pending=len(widths),
        budget=budget,
        width_before=current["upper"] - current["lower"],
        audit_decision=oracle,
        policies=results,
    )


def run(archive: Path) -> Record:
    from temporal_reference.edges import load_edges

    snapshot = load_edges(archive, train_cutoff=FIT, evaluation_cutoff=REVIEW)
    rows = snapshot["evaluation"]
    scores = forecasts(snapshot["train"], rows)
    sources: set[str] = set()
    targets: set[str] = set()
    reports = []
    for end in range(FIT + WINDOW, REVIEW - 7 * DAY, WINDOW):
        batch = period(rows, end - WINDOW, end)
        cohort = [r for r in batch if r["case_id"].split("/")[0] not in sources]
        fresh = {r["case_id"].split("/")[0] for r in cohort}
        observed = {r["case_id"].split("/")[1] for r in cohort}
        require(fresh and fresh.isdisjoint(sources), "source overlap")
        report = episode(cohort, end, scores)
        report.update(
            new_sources=len(fresh),
            repeated_targets=len(observed & targets),
            excluded=len(batch) - len(cohort),
        )
        sources.update(fresh)
        targets.update(observed)
        reports.append(report)
    totals = {}
    for name in reports[0]["policies"]:
        arms = [r["policies"][name] for r in reports]
        totals[name] = dict(
            mean_width=fmean(a["remaining_width"] for a in arms),
            cost=sum(a["cost"] for a in arms),
            harmful=sum(a["harmful"] for a in arms),
            naive_harmful=sum(a["naive_harmful"] for a in arms),
            holds=sum(a["decision"] == "HOLD" for a in arms),
            algorithm_ms=sum(a["algorithm_ms"] for a in arms),
        )
    return dict(
        study="shared-sign-sensitivity/v1",
        input_digest=snapshot["input_digest"],
        seeds=list(SEEDS),
        scope="simulated latency, costs and reveals, no actionable acquisition or human outcome",
        unique_sources=len(sources),
        episodes=reports,
        totals=totals,
    )
