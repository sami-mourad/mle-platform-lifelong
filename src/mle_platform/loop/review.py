"""Read-only comparisons on a Temporal snapshot. No release capabilities."""

from __future__ import annotations

from .evidence import (
    Record,
    binary,
    digest,
    fit,
    instant,
    number,
    paired,
    require,
    scores,
    validate,
)


def compare(data: Record, *, as_of: str, capacity: int, feature: str) -> Record:
    validate(data)
    limit = instant(as_of)
    require(
        limit >= instant(data["evaluation_cutoff"]), "as-of precedes the frozen evaluation cohort"
    )
    rows = data["evaluation"]
    a = fit(data["train"], data["feature_names"])
    b = fit(data["train"], data["feature_names"], split_feature=feature)
    labels = {row["case_id"]: row["label"] for row in rows}
    revisions = {row["case_id"]: row["label_revision"] for row in rows}
    for event in data["outcomes"]:
        key = event["case_id"]
        if instant(event["label_time"]) <= limit:
            binary(event["label"])
            require(event["revision"] > revisions[key], "ambiguous feedback")
            labels[key] = event["label"]
            revisions[key] = event["revision"]
    inputs: Record = dict(
        incumbent=scores(a, rows),
        candidate=scores(b, rows),
        labels=labels,
        capacity=capacity,
        threshold=0.6,
        minimum_per_class=2,
    )
    return dict(
        snapshot=data["input_digest"],
        as_of=limit.isoformat(),
        models=[digest(a), digest(b)],
        revisions=revisions,
        paired_inputs=inputs,
        result=paired(**inputs),
    )


def sensitivity(widths: dict[str, float], costs: dict[str, int], budget: int) -> Record:
    """Exact integral-cost comparison for small, independently reviewable outcome groups."""
    require(
        type(budget) is int
        and 0 <= budget <= 1000
        and widths.keys() == costs.keys()
        and len(widths) <= 100,
        "invalid or excessive sensitivity problem",
    )
    options: dict[int, tuple[float, tuple[str, ...]]] = {0: (0.0, ())}
    for key in sorted(widths):
        width, cost = number(widths[key]), costs[key]
        require(0 <= width <= 2 and type(cost) is int and cost > 0, "invalid width or cost")
        for spent, (value, plan) in list(options.items()):
            total = spent + cost
            if total <= budget and value + width > options.get(total, (-1, ()))[0]:
                options[total] = (value + width, (*plan, key))
    best = max(options, key=lambda n: (options[n][0], -n))
    gain, selected = options[best]
    return dict(groups=selected, cost=best, width_reduction=gain)
