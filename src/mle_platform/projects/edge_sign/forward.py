"""Advance one fixed-origin shadow comparison by a calendar block per completed wake."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, instant, paired, require, validate

from .policy import DAY, END, FIT, REVIEW, keyed, known, period

SPAN = 31 * DAY


def window(index: int) -> tuple[int, int]:
    require(type(index) is int and index >= 0, "invalid window")
    start = min(REVIEW + index * SPAN, END)
    return start, min(END, start + SPAN)


def compare(path: Path, index: int) -> Record:
    from sklearn.linear_model import LogisticRegression
    from temporal_reference.edges import load_edges

    start, end = window(index)
    if start == end:
        return dict(index=index, status="source exhausted", through=END)
    source = load_edges(path, train_cutoff=start, evaluation_cutoff=end + 7 * DAY)
    validate(source)
    cohort = period(source["evaluation"], start, end)
    if not cohort:
        return dict(index=index, status="empty interval", start=start, end=end)
    mature = source["train"]
    original = [r for r in mature if instant(r["label_time"]).timestamp() <= FIT]
    inputs = [r["vector"] for r in cohort]

    def fit(train: list[Record]) -> dict[str, float]:
        model = LogisticRegression(max_iter=500, random_state=7)
        model.fit([r["vector"] for r in train], [r["label"] for r in train])
        return keyed(cohort, model.predict_proba(inputs)[:, 1].tolist())

    a, b = fit(original), fit(mature)
    policy: Record = dict(
        capacity=(len(cohort) + 3) // 4, minimum_per_class=5, threshold=0.5, margin=0.0
    )
    early = known(cohort, end)
    labels = known(cohort, end + 7 * DAY)
    require(None not in labels.values(), "unresolved after maturity")

    def review(values: dict[str, int | None]) -> Record:
        result = paired(a, b, values, **policy)
        result.pop("width_by_group")
        return result

    return dict(
        index=index,
        status="shadow only",
        start=start,
        end=end,
        through=end + 7 * DAY,
        training=len(mature),
        original=len(original),
        withheld_at_fit=source["audit"]["pending_train"],
        input=digest([source["feature_names"], mature]),
        cohort=digest([a, b]),
        labels=digest(labels),
        early=review(early),
        mature=review(labels),
        policy=policy,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("index", type=int)
    args = parser.parse_args()
    print(json.dumps(compare(args.source, args.index), allow_nan=False))
