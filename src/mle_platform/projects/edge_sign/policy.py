"""Fixed retrospective intervals in UTC, simulated disclosure lag at most seven days."""

from __future__ import annotations

from collections.abc import Sequence

from mle_platform.loop.evidence import Record, digest, instant, paired, probability, require

DAY = 86400
FIT, BOOT, REVIEW, END = 1376971200, 1391144400, 1405828800, 1453438800
POLICY: Record = dict(threshold=0.5, minimum_per_class=20, capacity=360, margin=0.0)
FLOOR = 0.20


def period(rows: list[Record], start: int, end: int) -> list[Record]:
    return [r for r in rows if start < instant(r["prediction_time"]).timestamp() <= end]


def known(rows: list[Record], at: int) -> dict[str, int | None]:
    return {
        r["case_id"]: r["label"]
        if r["label_time"] and instant(r["label_time"]).timestamp() <= at
        else None
        for r in rows
    }


def keyed(rows: list[Record], scores: Sequence[float]) -> dict[str, float]:
    return {r["case_id"]: probability(s) for r, s in zip(rows, scores, strict=True)}


def assess(rows: list[Record], a: list[float], b: list[float], at: int) -> Record:
    left, right = keyed(rows, a), keyed(rows, b)
    labels = known(rows, at)
    require(len(labels) == len(rows), "duplicate pair")
    result = paired(left, right, labels, **POLICY)
    result.pop("width_by_group")
    result.update(
        as_of=at, policy=POLICY, score_digest=digest([left, right]), outcome_digest=digest(labels)
    )
    return result


def eligible(rows: list[Record], scores: list[float], at: int) -> Record:
    labels = known(rows, at)
    values = keyed(rows, scores)
    require(
        rows and len(labels) == len(rows) and None not in labels.values(),
        "incomplete fallback check",
    )
    support = [sum(y == i for y in labels.values()) for i in (0, 1)]
    loss = sum((values[k] - y) ** 2 for k, y in labels.items() if y is not None) / len(rows)
    referrals = sum(x >= POLICY["threshold"] for x in values.values())
    passed = (
        min(support) >= POLICY["minimum_per_class"]
        and loss < FLOOR
        and referrals <= POLICY["capacity"]
    )
    return dict(
        as_of=at,
        policy=POLICY,
        floor=FLOOR,
        support=support,
        brier=loss,
        referrals=referrals,
        decision="RECOMMEND" if passed else "REJECT",
        score_digest=digest(values),
        outcome_digest=digest(labels),
    )


def finish(rows: list[Record], outcomes: list[Record]) -> list[Record]:
    updated = {r["case_id"]: dict(r) for r in rows}
    for event in outcomes:
        r = updated[event["case_id"]]
        if r["label_revision"] == event["revision"]:
            require(
                r["label_time"] == event["label_time"] and r["label"] == event["label"],
                "conflicting feedback",
            )
            continue
        require(
            r["label"] is None
            and event["revision"] == 1
            and type(event["label"]) is int
            and event["label"] in (0, 1)
            and END < instant(event["label_time"]).timestamp() <= END + 7 * DAY,
            "invalid delayed feedback",
        )
        r.update(label=event["label"], label_revision=1, label_time=event["label_time"])
    return list(updated.values())
