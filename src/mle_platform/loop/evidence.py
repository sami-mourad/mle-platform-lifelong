"""Offline, fixed-cohort binary evaluation. All inputs are JSON values."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

Record = dict[str, Any]


def encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value: object) -> str:
    return sha256(encode(value)).hexdigest()


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def instant(text: str) -> datetime:
    require(
        isinstance(text, str)
        and re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", text
        ),
        "expected timestamp with UTC offset",
    )
    return datetime.fromisoformat(text).astimezone(UTC)


def number(value: Any) -> float:
    require(type(value) in (int, float) and math.isfinite(value), "expected finite number")
    return float(value)


def probability(value: Any) -> float:
    result = number(value)
    require(0 <= result <= 1, "probability outside [0, 1]")
    return result


def binary(value: object) -> None:
    require(type(value) is int and value in (0, 1), "expected binary outcome")


def validate(snapshot: Record) -> None:
    """Recompute the Temporal digest without admitting later observations to training."""
    frozen = {k: v for k, v in snapshot.items() if k not in {"input_digest", "outcomes"}}
    require(digest(frozen) == snapshot["input_digest"], "input digest mismatch")
    columns = snapshot["feature_names"]
    require(
        isinstance(columns, list)
        and columns
        and all(isinstance(c, str) and c.strip() for c in columns)
        and len(set(columns)) == len(columns),
        "invalid feature names",
    )
    train = instant(snapshot["train_cutoff"])
    cutoff = instant(snapshot["evaluation_cutoff"])
    require(train < cutoff, "invalid cutoff order")
    seen = set()
    for split in ("train", "evaluation"):
        rows = snapshot[split]
        require(isinstance(rows, list) and rows, "empty cohort")
        for row in rows:
            key = row["case_id"]
            require(
                isinstance(key, str) and key.strip() and key not in seen,
                "duplicate or missing case",
            )
            seen.add(key)
            when = instant(row["prediction_time"])
            fitting = split == "train"
            require(when <= train if fitting else train < when <= cutoff, "case outside split")
            vector = row["vector"]
            require(
                isinstance(vector, list) and len(vector) == len(columns), "vector width mismatch"
            )
            for value in vector:
                number(value)
            if "label_revision" in row:
                revision = row["label_revision"]
                require(
                    type(revision) is int
                    and (revision == 0 if row["label"] is None else revision > 0),
                    "inconsistent label revision",
                )
            if row["label"] is None:
                require(
                    not fitting and row["label_time"] is None,
                    "pending training or inconsistent label",
                )
            else:
                binary(row["label"])
                require(
                    when <= instant(row["label_time"]) <= (train if fitting else cutoff),
                    "label outside cutoff",
                )


def paired(
    incumbent: Mapping[str, float],
    candidate: Mapping[str, float],
    labels: Mapping[str, int | None],
    *,
    capacity: int,
    minimum_per_class: int = 1,
    margin: float = 0.0,
    threshold: float = 0.5,
    groups: Mapping[str, str] | None = None,
) -> Record:
    """Sharp bounds on candidate minus incumbent Brier loss, with optional shared outcomes."""
    require(
        labels and incumbent.keys() == candidate.keys() == labels.keys(),
        "missing scores or empty cohort",
    )
    require(type(capacity) is int and capacity >= 0, "invalid capacity")
    require(type(minimum_per_class) is int and minimum_per_class > 0, "invalid support")
    require(0 <= number(margin) <= 1, "invalid margin")
    probability(threshold)
    if groups is None:
        groups = {key: key for key in labels}
    require(groups.keys() == labels.keys(), "outcome groups do not cover cohort")
    deltas: dict[str, list[float]] = {}
    outcomes: dict[str, int | None] = {}
    referrals = 0
    for key in sorted(labels):
        group = groups[key]
        require(
            isinstance(key, str) and key.strip() and isinstance(group, str) and group.strip(),
            "empty key",
        )
        a, b = probability(incumbent[key]), probability(candidate[key])
        referrals += b >= threshold
        y = labels[key]
        if y is not None:
            binary(y)
        require(outcomes.setdefault(group, y) == y, "conflicting shared outcome")
        changes = deltas.setdefault(group, [0.0, 0.0])
        for label in (0, 1):
            changes[label] += (b - label) ** 2 - (a - label) ** 2
    lower = upper = 0.0
    widths: dict[str, float] = {}
    for group, changes in deltas.items():
        y = outcomes[group]
        if y is None:
            lower += min(changes)
            upper += max(changes)
            widths[group] = abs(changes[0] - changes[1]) / len(labels)
        else:
            lower += changes[y]
            upper += changes[y]
    lower /= len(labels)
    upper /= len(labels)
    support = [sum(y == i for y in labels.values()) for i in (0, 1)]
    if referrals > capacity or lower > margin:
        decision = "REJECT"
    elif widths or min(support) < minimum_per_class or upper == 0:
        decision = "HOLD"
    else:
        decision = "RECOMMEND"
    return dict(
        decision=decision,
        lower=lower,
        upper=upper,
        n=len(labels),
        support=support,
        pending=len(labels) - sum(support),
        referrals=referrals,
        width_by_group=widths,
    )


def fit(
    rows: list[Record],
    names: list[str],
    *,
    split_feature: str | None = None,
    target: str = "alert_disposition",
    horizon: int = 1,
) -> Record:
    """Empirical prevalence or a median split with Laplace smoothing. No release port."""
    require(
        rows and type(horizon) is int and horizon > 0 and target.strip(), "invalid model contract"
    )
    for row in rows:
        binary(row["label"])
    require({r["label"] for r in rows} == {0, 1}, "training needs both classes")
    index = names.index(split_feature) if split_feature is not None else None
    cut = None
    if index is not None:
        values = sorted(number(row["vector"][index]) for row in rows)
        cut = values[(len(values) - 1) // 2]
    bins = [[1, 2], [1, 2]]
    for row in rows:
        right = index is not None and cut is not None and row["vector"][index] > cut
        bins[int(right)][0] += row["label"]
        bins[int(right)][1] += 1
    return dict(
        contract=dict(
            version=1,
            target=target,
            horizon=horizon,
            unit="case",
            loss="brier",
            features=list(names),
            output="probability",
        ),
        training=digest(rows),
        index=index,
        cut=cut,
        rates=[n / d for n, d in bins],
    )


def predict(model: Record, vector: list[float]) -> float:
    require(len(vector) == len(model["contract"]["features"]), "vector width mismatch")
    values = [number(x) for x in vector]
    index = model["index"]
    right = index is not None and values[index] > number(model["cut"])
    return probability(model["rates"][int(right)])


def scores(model: Record, rows: Iterable[Record]) -> dict[str, float]:
    return {row["case_id"]: predict(model, row["vector"]) for row in rows}
