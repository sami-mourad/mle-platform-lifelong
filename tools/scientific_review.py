"""Offline sensitivity checks for two pinned historical datasets. No release authority."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from importlib.metadata import version
from math import fsum
from pathlib import Path
from time import perf_counter
from typing import Any

from mle_platform.loop.evidence import Record, digest, instant, paired, require, validate
from mle_platform.projects.edge_sign.forward import SPAN, window
from mle_platform.projects.edge_sign.policy import DAY, END, FIT, REVIEW, keyed, known, period


def deletion_range(groups: list[list[int]], changes: list[float]) -> Record:
    """Drop each group from evaluation in turn. Training and predictions remain fixed."""
    total = fsum(changes)
    require(len(groups) > 1, "need multiple groups")
    remaining = []
    for group in groups:
        require(
            0 < len(set(group)) == len(group) < len(changes)
            and all(type(i) is int and 0 <= i < len(changes) for i in group),
            "invalid deletion",
        )
        remaining.append((total - fsum(changes[k] for k in group)) / (len(changes) - len(group)))
    return dict(
        groups=len(groups),
        max_removed=max(map(len, groups)),
        low=min(remaining),
        high=max(remaining),
        negative_after_deletion=sum(x < 0 for x in remaining),
    )


def fit(rows: list[Record]) -> Any:
    from sklearn.linear_model import LogisticRegression

    return LogisticRegression(max_iter=500, random_state=7).fit(
        [r["vector"] for r in rows], [r["label"] for r in rows]
    )


def training_content(data: Record) -> str:
    # This diagnostic compares already sorted rows under a single pinned feature contract.
    return digest([data["feature_names"], data["train"]])


def sensitivity(path: Path) -> Record:
    """Reconstruct all cohorts with two historical reads. For evaluation only."""
    from temporal_reference.edges import CSV_SHA256, load_edges

    count = (END - REVIEW + SPAN - 1) // SPAN
    final_start, _ = window(count - 1)
    start_timer = perf_counter()
    # The first view supplies every held-out case. The second includes late-maturing
    # pre-FIT rows, absent from the first, needed for subsequent refits.
    fixed = load_edges(path, train_cutoff=FIT, evaluation_cutoff=END + 7 * DAY)
    history = load_edges(path, train_cutoff=final_start, evaluation_cutoff=END + 7 * DAY)
    validate(fixed)
    validate(history)
    arrivals = [(instant(r["label_time"]).timestamp(), r) for r in history["train"]]
    require([r for at, r in arrivals if at <= FIT] == fixed["train"], "fixed-origin drift")
    baseline = fit(fixed["train"])
    schedules = (1, 2, 3, 6)
    costs: dict[int, list[float]] = {step: [] for step in schedules}
    held: dict[int, Any] = {}
    old_loss: list[float] = []
    deltas: list[float] = []
    windows = []
    blocks = []
    nodes: dict[str, list[int]] = {}
    seen: set[str] = set()
    for i in range(count):
        start, end = window(i)
        cohort = period(fixed["evaluation"], start, end)
        require(cohort, "empty review interval")
        training = [r for at, r in arrivals if at <= start]
        content = digest([fixed["feature_names"], training])
        require(content not in seen, "unchanged training view")
        seen.add(content)
        candidate = fit(training)
        features = [r["vector"] for r in cohort]
        a = keyed(cohort, baseline.predict_proba(features)[:, 1].tolist())
        b = keyed(cohort, candidate.predict_proba(features)[:, 1].tolist())
        early = known(cohort, end)
        mature = known(cohort, end + 7 * DAY)
        require(len(mature) == len(cohort) and None not in mature.values(), "incomplete labels")
        policy: Record = dict(capacity=(len(cohort) + 3) // 4, minimum_per_class=5)
        initial = paired(a, b, early, **policy)
        final = paired(a, b, mature, **policy)
        require(initial["lower"] <= final["lower"] <= initial["upper"], "bounds violated")
        labels = {k: v for k, v in mature.items() if v is not None}
        blocks.append(list(range(len(deltas), len(deltas) + len(cohort))))
        for k, y in labels.items():
            for node in set(k.split("/")):
                nodes.setdefault(node, []).append(len(deltas))
            old_loss.append((a[k] - y) ** 2)
            deltas.append((b[k] - y) ** 2 - old_loss[-1])
        for step in schedules:
            if i % step == 0:
                held[step] = candidate
                scores = b
            else:
                scores = keyed(cohort, held[step].predict_proba(features)[:, 1].tolist())
            costs[step].extend((scores[k] - y) ** 2 for k, y in labels.items())
        windows.append(
            dict(
                index=i,
                training=len(training),
                input=content,
                cohort=digest([a, b]),
                labels=digest(labels),
                early=initial["decision"],
                mature=final["decision"],
                n=len(cohort),
                delta=final["lower"],
                pending=initial["pending"],
            )
        )
    elapsed = perf_counter() - start_timer
    n = len(deltas)
    baseline_loss = fsum(old_loss) / n
    results = [
        dict(
            step=step,
            refits=(count - 1) // step + 1,
            brier=fsum(losses) / n,
            delta=fsum(losses) / n - baseline_loss,
        )
        for step, losses in costs.items()
    ]
    require(abs(results[0]["delta"] - fsum(deltas) / n) < 1e-12, "unpaired losses")
    short = load_edges(path, train_cutoff=FIT, evaluation_cutoff=END)
    validate(short)
    require(
        fixed["input_digest"] != short["input_digest"] and fixed["train"] == short["train"],
        "clock control changed",
    )
    return dict(
        source_sha256=CSV_SHA256,
        scope="Offline replay only. Later labels enter fits only after simulated disclosure.",
        equal_training_counterexample=dict(
            evaluation_cutoffs=[END, END + 7 * DAY],
            snapshot_ids=[short["input_digest"], fixed["input_digest"]],
            training=training_content(fixed),
            eligible=len(fixed["train"]),
            pending_evaluation=[s["audit"]["pending_evaluation"] for s in (short, fixed)],
        ),
        windows=windows,
        observations=n,
        sklearn=version("scikit-learn"),
        replay_seconds=elapsed,
        fixed_brier=baseline_loss,
        fit_every_n_windows=results,
        every_window=dict(
            row_weighted_delta=fsum(deltas) / n,
            equally_weighted_window_delta=fsum(w["delta"] for w in windows) / count,
            exclude_one_window=deletion_range(blocks, deltas),
            exclude_one_endpoint=deletion_range(list(nodes.values()), deltas),
            early=Counter(w["early"] for w in windows),
            mature=Counter(w["mature"] for w in windows),
            changes_with_pending_labels=sum(
                w["early"] != w["mature"] and w["pending"] > 0 for w in windows
            ),
        ),
    )


def compare_receipts(result: Record, prior: list[Record]) -> int:
    require(
        prior
        and prior[-1] == dict(index=len(result["windows"]), status="source exhausted", through=END),
        "missing terminal event",
    )
    for now, old in zip(result["windows"], prior[:-1], strict=True):
        require(
            all(now[k] == old[k] for k in ("index", "input", "training", "cohort", "labels")),
            "different replay",
        )
        require(
            now["pending"] == old["early"]["pending"]
            and now["n"] == old["mature"]["n"]
            and now["delta"] == old["mature"]["lower"]
            and all(now[k] == old[k]["decision"] for k in ("early", "mature")),
            "different decision",
        )
    return len(prior) - 1


def recency(items: list[int], popular: list[int]) -> list[int]:
    """Keep six distinct prefix items, then use frozen population popularity."""
    recent = list(dict.fromkeys(reversed(items)))[:6]
    return list(dict.fromkeys([*recent, *popular]))[: len(popular)]


def cold_start(directory: Path) -> Record:
    from temporal_reference.domains import ACTIONS
    from temporal_reference.otto import audit

    from mle_platform.projects.otto import Index, queries

    source = audit(directory)
    index = Index.build(directory)
    questions = queries(directory, index, "test")
    cold = [q for q in questions if q.cold]
    require(cold and all(q.candidates == index.top for q in cold), "cold retrieval changed")
    proposed = [set(recency([e.aid for e in q.prefix.events], index.top)) for q in cold]
    actions = {}
    for action in ACTIONS:
        truth = [q.y[action] for q in cold]
        actions[action] = dict(
            positive_sessions=sum(bool(t) for t in truth),
            targets=sum(map(len, truth)),
            frozen_hits=sum(len(t.intersection(index.top)) for t in truth),
            recency_hits=sum(len(t.intersection(r)) for t, r in zip(truth, proposed, strict=True)),
        )
    return dict(
        scope="Post-hoc recency diagnostic only. Product eligibility is unknown. No exposure.",
        source=source,
        sessions=len(questions),
        cold=len(cold),
        k=len(index.top),
        distinct_cold_candidate_sets=len({frozenset(q.candidates) for q in cold}),
        actions=actions,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--otto", type=Path)
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args()
    report = dict(ratings=sensitivity(args.source))
    if args.compare:
        report["ratings"]["matching_receipts"] = compare_receipts(
            report["ratings"], json.loads(args.compare.read_bytes())
        )
    if args.otto:
        report["otto"] = cold_start(args.otto)
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
