"""Run a fixed, retrospective shadow protocol. No writer or registry client."""

from __future__ import annotations

import argparse
import json
import math
from importlib.metadata import version
from itertools import pairwise
from pathlib import Path

from mle_platform.loop.evidence import Record, binary, digest, instant, require, validate

from .policy import BOOT, DAY, END, FIT, POLICY, REVIEW, assess, period

ORIGINS = (FIT, BOOT, REVIEW, 1422162000, END)
PROTOCOL: Record = {
    "version": "edge-idea-shadow/v1",
    "detection_days": 90,
    "minimum_observations": 50,
    "gap_percentage_points": 4,
    "stable_training_days": 730,
    "shifted_training_days": 180,
    "gate": POLICY,
    "model": "LogisticRegression",
    "max_iter": 500,
    "seed": 7,
}


def adaptation(train: list[Record], at: int) -> Record:
    """Compare two adjacent disclosure windows, strictly as known at the origin."""
    span = PROTOCOL["detection_days"] * DAY
    counts = [0, 0]
    negatives = [0, 0]
    for row in train:
        released = instant(row["label_time"]).timestamp()
        require(
            instant(row["prediction_time"]).timestamp() < released <= at, "immature training row"
        )
        binary(row["label"])
        if released > at - 2 * span:
            index = int(released > at - span)
            counts[index] += 1
            negatives[index] += row["label"]
    sufficient = min(counts) >= PROTOCOL["minimum_observations"]
    # Cross multiply, so exactly four percentage points triggers the shorter fit.
    gap = abs(negatives[1] * counts[0] - negatives[0] * counts[1])
    trigger = sufficient and 100 * gap >= PROTOCOL["gap_percentage_points"] * math.prod(counts)
    return {
        "support": counts,
        "negative": negatives,
        "available": sufficient,
        "shift": trigger,
        "days": PROTOCOL["shifted_training_days" if trigger else "stable_training_days"],
    }


def _score(
    train: list[Record], cases: list[Record], extra: dict[str, list[float]] | None
) -> list[float]:
    from sklearn.linear_model import LogisticRegression

    def design(rows: list[Record]) -> list[list[float]]:
        if extra is None:
            return [row["vector"] for row in rows]
        return [row["vector"] + extra[row["case_id"]] for row in rows]

    labels = [row["label"] for row in train]
    require(set(labels) == {0, 1}, "training lacks both classes")
    model = LogisticRegression(random_state=PROTOCOL["seed"], max_iter=PROTOCOL["max_iter"])
    model.fit(design(train), labels)
    require(max(model.n_iter_) < model.max_iter, "incomplete fit")
    return [float(p) for p in model.predict_proba(design(cases))[:, 1]]


def gate(folds: list[Record]) -> str:
    """All later cohorts must pass against both controls to advance to manual review."""
    require(
        [(f["start"], f["end"]) for f in folds] == list(pairwise(ORIGINS)),
        "missing or reordered shadow cohorts",
    )
    recommend = True
    for fold in folds:
        if fold["adaptation"]["available"] is not True:
            recommend = False
        for name in ("expanding", "adaptive"):
            review = fold[name]["mature"]
            if review["decision"] == "REJECT":
                return "REJECT"
            if (
                review["decision"] != "RECOMMEND"
                or review["pending"]
                or not -1 <= review["lower"] == review["upper"] < 0
                or len(review["support"]) != 2
                or sum(review["support"]) != fold["cases"]
                or not 0 <= review["referrals"] <= POLICY["capacity"]
                or min(review["support"]) < POLICY["minimum_per_class"]
            ):
                recommend = False
    return "REQUEST_MANUAL_REVIEW" if recommend else "HOLD"


def evaluate(path: Path, proposal: Record) -> Record:
    from temporal_reference.edge_windows import audited
    from temporal_reference.edges import CUTS, load_edges

    require(CUTS == ORIGINS, "unexpected origins")
    extra, audit = audited(path, proposal)
    require(
        audit["recipe"] == digest(proposal["recipe"])
        and audit["proposal"] == digest(proposal)
        and audit["vectors"] == digest(extra)
        and audit["rows"] == len(extra)
        and audit["checked_windows"] == 2 * len(extra),
        "unverified feature audit",
    )
    folds: list[Record] = []
    for start, end in pairwise(CUTS):
        # A later view supplies labels for the second review only. The adapter masks
        # training rows by start, and computes features once per prediction instant.
        mature = end + 7 * DAY
        snapshot = load_edges(path, train_cutoff=start, evaluation_cutoff=mature)
        validate(snapshot)
        train = snapshot["train"]
        cases = period(snapshot["evaluation"], start, end)
        plan = adaptation(train, start)
        selected = period(train, start - plan["days"] * DAY, start)
        require(cases and selected, "insufficient temporal support")
        require(all(row["case_id"] in extra for row in train + cases), "missing window")
        candidate = _score(selected, cases, extra)
        fold: Record = {
            "start": start,
            "end": end,
            "adaptation": plan,
            "all_eligible": len(train),
            "selected": len(selected),
            "eligible_digest": digest(train),
            "fit_digest": digest(selected),
            "cases": len(cases),
            "case_digest": digest([row["case_id"] for row in cases]),
            "prediction_digest": digest(candidate),
        }
        for arm, inputs in (("expanding", train), ("adaptive", selected)):
            reference = _score(inputs, cases, None)
            early = assess(cases, reference, candidate, end)
            final = assess(cases, reference, candidate, mature)
            require(
                final["pending"] == 0
                and early["score_digest"] == final["score_digest"]
                and early["lower"] - 1e-12 <= final["upper"] <= early["upper"] + 1e-12,
                "inconsistent paired comparison",
            )
            fold[arm] = {"early": early, "mature": final}
        folds.append(fold)
    total = sum(fold["cases"] for fold in folds)
    return {
        "status": "shadow_only",
        "activated": False,
        "decision": gate(folds),
        "protocol": PROTOCOL,
        "protocol_digest": digest([PROTOCOL, CUTS]),
        "sklearn": version("scikit-learn"),
        "generation": proposal,
        "integrity": audit,
        "folds": folds,
        "cases": total,
        "shifts": sum(fold["adaptation"]["shift"] for fold in folds),
        "candidate_minus_control_brier": {
            arm: math.fsum(fold[arm]["mature"]["upper"] * fold["cases"] for fold in folds) / total
            for arm in ("expanding", "adaptive")
        },
    }


def main() -> None:
    from temporal_reference.edge_ideation import context, generate, unique

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--port", type=int, help="local pinned Ollama port")
    mode.add_argument("--proposal", type=Path, help="reviewed, cached proposal")
    parser.add_argument("--pin", help="independently retained canonical digest of cached proposal")
    args = parser.parse_args()
    if args.proposal:
        with args.proposal.open("rb") as stream:
            data = stream.read(8193)
        require(len(data) <= 8192, "oversized generation evidence")
        item = json.loads(data, object_pairs_hook=unique)
        require(args.pin == digest(item), "wrong or missing proposal pin")
    else:
        require(args.pin is None, "pin is for replay only")
        item = generate(context(args.archive), args.port)
    print(json.dumps(evaluate(args.archive, item), sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
