"""Fit one past-week catalog per cutoff. Keep evaluation positives outside retrieval."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline, make_pipeline
from sklearn.preprocessing import StandardScaler

from mle_platform.loop.evidence import Record, digest, require

DOMAIN = "hm-purchase-day/v1"
TARGETS = ("first_purchase_day", "all_week")
FEATURES = ("units", "days_since_sale", "prior_units", "cobasket", "history_size")
K = 12
type Week = dict[bytes, list[tuple[int, int]]]


@dataclass
class Catalog:
    sales: Counter[int]
    last: dict[int, int]
    pairs: dict[int, Counter[int]]
    popular: list[int]
    cutoff: int
    version: str

    @classmethod
    def build(cls, prior: Week, cutoff: int) -> Catalog:
        sales: Counter[int] = Counter()
        last: dict[int, int] = {}
        pairs: dict[int, Counter[int]] = defaultdict(Counter)
        for events in prior.values():
            for day, group in groupby(sorted(events), key=lambda e: e[0]):
                require(cutoff - 7 <= day < cutoff, "event outside history")
                items = [i for _, i in group]
                sales.update(items)
                for i in items:
                    last[i] = max(last.get(i, -1), day)
                # Cap large same-day sets deterministically. There is no within-day order.
                basket = sorted(set(items))[:12]
                for i in basket:
                    pairs[i].update(j for j in basket if i != j)
        popular = sorted(sales, key=lambda i: (-sales[i], i))[:24]
        version = digest([DOMAIN, FEATURES, cutoff, sales, last, pairs])
        return cls(sales, last, pairs, popular, cutoff, version)

    def retrieve(self, history: list[tuple[int, int]]) -> tuple[list[int], list[list[int]]]:
        require(
            all(self.cutoff - 7 <= d < self.cutoff and i in self.sales for d, i in history),
            "history must precede cutoff",
        )
        personal = Counter(i for _, i in history)
        recent = list(dict.fromkeys(i for _, i in sorted(history, key=lambda p: (-p[0], p[1]))))[
            :12
        ]
        votes: Counter[int] = Counter()
        for i in recent:
            votes.update(self.pairs.get(i, {}))
        neighbors = sorted(votes, key=lambda i: (-votes[i], i))[:12]
        candidates = list(dict.fromkeys(self.popular + recent + neighbors))
        return candidates, [
            [self.sales[i], self.cutoff - self.last[i], personal[i], votes[i], len(history)]
            for i in candidates
        ]


@dataclass(frozen=True)
class Query:
    cold: bool
    items: list[int]
    vectors: list[list[int]]
    truth: dict[str, set[int]]


def queries(catalog: Catalog, prior: Week, outcomes: Week, per_group: int) -> list[Query]:
    """A conditional recall study. Sample only buyers, stratified by observed history."""
    result = []
    for cold in (False, True):
        cohort = sorted(k for k in outcomes if (k not in prior) == cold)[:per_group]
        for key in cohort:
            items, x = catalog.retrieve(prior.get(key, []))
            future = outcomes[key]
            require(
                future and all(catalog.cutoff <= d < catalog.cutoff + 7 for d, _ in future),
                "bad outcome window",
            )
            first = min(d for d, _ in future)
            result.append(
                Query(
                    cold,
                    items,
                    x,
                    dict(
                        first_purchase_day={i for d, i in future if d == first},
                        all_week={i for _, i in future},
                    ),
                )
            )
    return result


@dataclass(frozen=True)
class Contract:
    target: str
    catalog: str
    state: str
    domain: str = DOMAIN
    fields: tuple[str, ...] = FEATURES
    horizon_days: int = 7
    unit: str = "buyer-item at day boundary"
    output: str = "probability of inclusion"
    loss: str = "binary log loss"


@dataclass(frozen=True)
class Policy:
    target: str
    approved: Contract
    exposure: int = 0
    max_queries: int = 512
    max_read_p95_ms: float = 50.0
    min_recall_gain: float = 0.01

    def review(self, scores: Record, count: int, p95: float) -> Record:
        reasons = []
        if not 0 < count <= self.max_queries or not 0 <= p95 <= self.max_read_p95_ms:
            reasons.append("cost budget")
        for group in ("cold", "returning"):
            row = scores[group]
            if not row["recall_at_12"] - row["popular_recall_at_12"] >= self.min_recall_gain:
                reasons.append(f"insufficient {group} gain")
        return dict(
            target=self.target,
            decision="hold" if reasons else "manual review",
            reasons=reasons,
            min_recall_gain=self.min_recall_gain,
            max_queries=self.max_queries,
            max_read_p95_ms=self.max_read_p95_ms,
        )

    def check(self, actual: Contract) -> None:
        require(
            self.exposure == 0 and self.target in TARGETS and actual.target == self.target,
            "wrong release target or exposure",
        )
        require(
            actual == self.approved
            and actual == Contract(self.target, actual.catalog, actual.state),
            "incompatible recovery bundle",
        )


def fit(
    train: list[Query], features: Any, target: str, catalog: Catalog
) -> tuple[Pipeline, Contract]:
    require(target in TARGETS, "unknown target")
    labels = [int(i in q.truth[target]) for q in train for i in q.items]
    model = make_pipeline(StandardScaler(), LogisticRegression(C=0.5, max_iter=500))
    model.fit(features, labels)
    state = digest(
        [
            model[0].mean_.tolist(),
            model[0].scale_.tolist(),
            model[1].coef_.tolist(),
            model[1].intercept_.tolist(),
        ]
    )
    return model, Contract(target, catalog.version, state)


def quality(
    catalog: Catalog, queries: list[Query], scores: list[list[float]], target: str
) -> Record:
    answer: Record = {}
    for cold in (False, True):
        hits = baseline = available = retrieved = buyers = total = 0
        for q, values in zip(queries, scores, strict=True):
            if q.cold != cold:
                continue
            require(
                len(values) == len(q.items)
                and np.isfinite(values).all()
                and len(set(q.items)) == len(q.items)
                and all(i in catalog.sales for i in q.items),
                "candidate mismatch",
            )
            truth = q.truth[target]
            buyers += 1
            total += len(truth)
            available += sum(i in catalog.sales for i in truth)
            retrieved += len(truth.intersection(q.items))
            baseline += len(truth.intersection(catalog.popular[:K]))
            order = sorted(zip(q.items, values, strict=True), key=lambda pair: (-pair[1], pair[0]))
            hits += len(truth.intersection(i for i, _ in order[:K]))
        require(total > 0, "empty evaluation stratum")
        answer["cold" if cold else "returning"] = dict(
            buyers=buyers,
            targets=total,
            absent_from_catalog=total - available,
            missed_in_catalog=available - retrieved,
            candidate_recall=retrieved / total,
            popular_recall_at_12=baseline / total,
            hits_at_12=hits,
            recall_at_12=hits / total,
        )
    return answer
