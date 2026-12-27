"""Small in-process load trials. No listener or background jobs survive the command."""

from __future__ import annotations

import math
import random
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from threading import Event
from time import perf_counter_ns, thread_time_ns

import numpy as np
from sklearn.pipeline import Pipeline

from mle_platform.loop.benchmark import percentiles
from mle_platform.loop.evidence import Record, require

from .replay import CLASSES, Matrix, Result, fit


@dataclass(frozen=True)
class Limits:
    service_p95_ms: float = 5.0
    cold_ms: float = 3000.0
    learner_ms: float = 5000.0
    review_seconds: float = 300.0
    min_gain_nats: float = 0.01
    max_retained_loss_increase: float = 0.50
    max_retained_accuracy_drop: float = 0.05

    def __post_init__(self) -> None:
        for v in asdict(self).values():
            require(type(v) in (int, float) and math.isfinite(v) and v > 0, "bad limit")


def check_output(p: Matrix) -> None:
    require(
        p.shape == (1, 6)
        and np.isfinite(p).all()
        and np.min(p) >= 0
        and np.isclose(p.sum(), 1, rtol=1e-10, atol=1e-12),
        "bad serving response",
    )


def trial(load: Callable[[], Pipeline], data: Result, combined: bool, samples: int) -> Record:
    """Time cold deserialization and warm single-row predict_proba under a real refit."""
    ready = Event()
    start = 0

    def learn() -> Record:
        before, cpu = perf_counter_ns(), thread_time_ns()
        ready.set()
        fit(data.train)
        return dict(
            queue_ms=(before - start) / 1e6,
            thread_cpu_ms=(thread_time_ns() - cpu) / 1e6,
            wall_ms=(perf_counter_ns() - before) / 1e6,
        )

    elapsed = []
    overlap = 0
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = perf_counter_ns()
        learner = pool.submit(learn) if combined else None
        if learner:
            require(ready.wait(5), "learner did not start")
        cold = perf_counter_ns()
        model = load()
        check_output(model.predict_proba(data.test.x[:1]))
        cold_ms = (perf_counter_ns() - cold) / 1e6
        for i in range(samples):
            j = i % len(data.test.y)
            before = perf_counter_ns()
            check_output(model.predict_proba(data.test.x[j : j + 1]))
            elapsed.append(perf_counter_ns() - before)
            overlap += int(learner is not None and not learner.done())
    return dict(
        mode="combined" if combined else "service",
        cold_ms=cold_ms,
        n=samples,
        overlap=overlap,
        warm=percentiles(elapsed),
        learner=learner.result() if learner else None,
    )


def benchmark(load: Callable[[], Pipeline], data: Result, limits: Limits) -> Record:
    rng = random.Random(2026)
    trials: list[Record] = []
    for _ in range(3):
        for combined in rng.sample([False, True], 2):
            row = trial(load, data, combined, 128)
            trials.append(row)
            if (
                row["warm"]["p95_ms"] > limits.service_p95_ms
                or row["cold_ms"] > limits.cold_ms
                or (
                    combined
                    and (row["learner"]["wall_ms"] > limits.learner_ms or row["overlap"] < 64)
                )
            ):
                return dict(limits=asdict(limits), back_off=True, trials=trials)
    return dict(limits=asdict(limits), back_off=False, trials=trials)


def plans(stage: Record, costs: Record, limits: Limits) -> list[Record]:
    """Feasibility first, then log loss and estimated elapsed seconds. Review is manual."""
    options: list[Record] = []
    counts = stage["class_counts"]
    complete = (
        len(counts) == len(CLASSES)
        and all(type(c) is int and c >= 10 for c in counts)
        and all(m["n"] == sum(counts) for m in stage["next"].values())
    )
    for name in ("unchanged", "recalibrate", "refit"):
        current, old = stage["next"], stage["retained"]
        cost = 0.0 if name == "unchanged" else stage[f"{name}_seconds"]
        reasons = []
        if name != "unchanged":
            if not complete:
                reasons.append("insufficient labels")
            if costs["back_off"] or not 0 <= cost * 1000 <= limits.learner_ms:
                reasons.append("budget or overlap")
            if (
                not current["unchanged"]["log_loss"] - current[name]["log_loss"]
                >= limits.min_gain_nats
            ):
                reasons.append("insufficient gain")
            if not (
                old[name]["log_loss"] - old["unchanged"]["log_loss"]
                <= limits.max_retained_loss_increase
                and old["unchanged"]["accuracy"] - old[name]["accuracy"]
                <= limits.max_retained_accuracy_drop
            ):
                reasons.append("retention")
        options.append(
            dict(
                action="wait" if name == "unchanged" else name,
                blocked=reasons,
                loss=current[name]["log_loss"],
                seconds=cost,
            )
        )
    options.append(dict(action="review", blocked=[], seconds=limits.review_seconds, loss=None))
    options.append(dict(action="rollback", blocked=["requires incident"], seconds=None, loss=None))
    return sorted(
        options, key=lambda o: (bool(o["blocked"]), o["loss"] is None, o["loss"], o["seconds"])
    )
