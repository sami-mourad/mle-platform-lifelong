"""Measure one pinned historical challenger and rank actions without serving traffic."""

from __future__ import annotations

import json
import math
import os
import random
import resource
import shutil
import sqlite3
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns
from typing import Any

import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression

from mle_platform.loop.benchmark import percentiles
from mle_platform.loop.evidence import Record, digest, encode, require
from mle_platform.projects.edge_sign.features import Parity
from mle_platform.projects.edge_sign.lab_handoff import source
from mle_platform.projects.edge_sign.policy import (
    BOOT,
    DAY,
    END,
    FIT,
    REVIEW,
    assess,
    finish,
    period,
)
from mle_platform.projects.edge_sign.registry import load, scores
from mle_platform.projects.edge_sign.serving import load_state


@dataclass(frozen=True)
class Budget:
    warm_p95_ms: float = 100
    cold_ms: float = 3000
    learner_ms: float = 3000
    review_seconds: float = 300
    seconds_price: float = 0.00001
    missed_negative: float = 5
    false_alarm: float = 1

    def __post_init__(self) -> None:
        require(
            all(
                type(v) in (float, int) and math.isfinite(v) and v > 0
                for v in asdict(self).values()
            ),
            "invalid budget",
        )


def refit(frame: pd.DataFrame, labels: list[int]) -> Any:
    return HistGradientBoostingClassifier(
        max_iter=60, max_leaf_nodes=12, l2_regularization=1, early_stopping=False, random_state=7
    ).fit(frame, labels)


def bytes_used(root: Path) -> int:
    return sum(f.stat().st_size for f in root.rglob("*") if f.is_file())


def run_trial(
    directory: Path,
    inputs: list[tuple[Record, float]],
    bundle: Record,
    frame: pd.DataFrame,
    labels: list[int],
    combined: bool,
    number: int,
) -> Record:
    """One FIFO serving worker taking bursts of four. A second worker may train."""
    gate = Event()
    stop = Event()
    model_store = directory / "feast"

    def learner() -> list[float]:
        times = []
        for _ in range(6):
            if stop.is_set():
                break
            gate.set()
            before = perf_counter_ns()
            refit(frame, labels)
            times.append((perf_counter_ns() - before) / 1e6)
        return times

    with closing(sqlite3.connect(directory / "bench.db", check_same_thread=False)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS trial (id INTEGER, sample INTEGER, receipt BLOB, PRIMARY KEY(id,sample))"
        )
        with (
            ThreadPoolExecutor(max_workers=1) as trainer,
            ThreadPoolExecutor(max_workers=1) as fifo,
        ):
            learning = trainer.submit(learner) if combined else None
            if learning:
                require(gate.wait(10), "learner startup")
            vectors: list[tuple[int, int, int, int, int]] = []

            def predict(index: int, enqueued: int) -> tuple[int, int, int, int, int]:
                start = perf_counter_ns()
                active = int(learning is not None and not learning.done())
                row, expected = inputs[index]
                features = port.online([row])
                ready = perf_counter_ns()
                p = scores(model, features)[0]
                computed = perf_counter_ns()
                require(math.isclose(p, expected, abs_tol=1e-12, rel_tol=0), "offline parity")
                receipt = encode(
                    dict(
                        case_id=row["case_id"],
                        vector=row["vector"],
                        timestamp=row["prediction_time"],
                        artifact=bundle["artifact"],
                        score=p,
                        refer=p >= 0.5,
                    )
                )
                with db:
                    db.execute("INSERT INTO trial VALUES(?,?,?)", (number, index, receipt))
                end = perf_counter_ns()
                return start - enqueued, computed - ready, end - computed, end - enqueued, active

            try:
                cold = perf_counter_ns()
                model = load(bundle)
                port = Parity(model_store, list(frame.columns))
                first = fifo.submit(predict, 0, perf_counter_ns()).result()
                cold_ms = (perf_counter_ns() - cold) / 1e6
                clock = perf_counter_ns()
                for start in range(1, len(inputs), 4):
                    tasks = [
                        fifo.submit(predict, i, perf_counter_ns())
                        for i in range(start, min(start + 4, len(inputs)))
                    ]
                    vectors.extend(task.result() for task in tasks)
                wall = perf_counter_ns() - clock
            finally:
                stop.set()
            fits = learning.result() if learning else []
        count = db.execute("SELECT count(*) FROM trial WHERE id=?", (number,)).fetchone()[0]
        require(count == len(inputs), "missing receipts")
    return dict(
        mode="combined" if combined else "service",
        warm_n=len(vectors),
        cold_to_first_ms=cold_ms,
        cold_overlap=first[-1],
        warm_overlap=sum(v[-1] for v in vectors),
        fits_ms=fits,
        queue=percentiles([v[0] for v in vectors]),
        model=percentiles([v[1] for v in vectors]),
        receipt=percentiles([v[2] for v in vectors]),
        end_to_end=percentiles([v[3] for v in vectors]),
        warm_rps=len(vectors) * 1e9 / wall,
        peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        receipt_db_bytes=(directory / "bench.db").stat().st_size,
    )


def veto(trial: Record, budget: Budget) -> list[str]:
    reasons = []
    if (
        trial["end_to_end"]["p95_ms"] > budget.warm_p95_ms
        or trial["cold_to_first_ms"] > budget.cold_ms
    ):
        reasons.append("foreground limit")
    if trial["mode"] == "combined":
        if not trial["cold_overlap"] or 2 * trial["warm_overlap"] < trial["warm_n"]:
            reasons.append("insufficient overlap")
        if not trial["fits_ms"] or max(trial["fits_ms"]) > budget.learner_ms:
            reasons.append("learner limit")
    return reasons


def rank(measurements: Record, budget: Budget, *, back_off: bool, incident: bool) -> list[Record]:
    """Rank observed retrospective cost, not a future-period release decision."""
    options = []
    for action in ("wait", "review", "recalibrate", "refit", "rollback"):
        stats = measurements[action]
        expected_human = 0 if action == "wait" else budget.review_seconds
        seconds = stats["compute_ms"] / 1000 + expected_human
        reasons = []
        if action == "rollback" and not incident:
            reasons.append("no withdrawal")
        if action != "rollback" and incident:
            reasons.append("withdrawn incumbent")
        if action in ("refit", "recalibrate") and (
            back_off or stats["compute_ms"] > budget.learner_ms
        ):
            reasons.append("learning paused")
        cost = (budget.missed_negative * stats["fn"] + budget.false_alarm * stats["fp"]) / stats[
            "n"
        ] + budget.seconds_price * seconds
        options.append(
            dict(
                action=action,
                blocked=reasons,
                assumed_human_seconds=expected_human,
                cost=cost,
                **stats,
            )
        )
    return sorted(options, key=lambda a: (bool(a["blocked"]), a["cost"], a["action"]))


def measure_plans(
    state: Record,
    training: pd.DataFrame,
    labels: list[int],
    future: list[Record],
    scores_by_id: dict[str, float],
    budget: Budget,
    back_off: bool,
) -> Record:
    """Use only pre-monitoring training data. Label-dependent grading happens last."""
    names = state["feature_names"]
    calibration = period(state["evaluation"], BOOT, REVIEW - 7 * DAY)
    base, challenger = state["bundles"]
    cal_model = load(challenger)
    before = scores(cal_model, pd.DataFrame([r["vector"] for r in calibration], columns=names))
    inputs = pd.DataFrame([r["vector"] for r in future], columns=names)
    current = [scores_by_id[r["case_id"]] for r in future]
    times = {"wait": 0.0}
    predictions = {"wait": current, "review": current}
    start = perf_counter_ns()
    # Machine-side recomputation of the review comparison. No person is timed.
    old = scores(load(base), pd.DataFrame([r["vector"] for r in calibration], columns=names))
    review = assess(calibration, old, before, REVIEW)
    require(review["decision"] == "RECOMMEND", "changed review result")
    times["review"] = (perf_counter_ns() - start) / 1e6
    start = perf_counter_ns()
    calibrator = LogisticRegression().fit([[p] for p in before], [r["label"] for r in calibration])
    times["recalibrate"] = (perf_counter_ns() - start) / 1e6
    predictions["recalibrate"] = list(calibrator.predict_proba([[p] for p in current])[:, 1])
    start = perf_counter_ns()
    adapted = refit(training, labels)
    times["refit"] = (perf_counter_ns() - start) / 1e6
    predictions["refit"] = list(adapted.predict_proba(inputs)[:, 1])
    start = perf_counter_ns()
    fallback = load(base)
    times["rollback"] = (perf_counter_ns() - start) / 1e6
    predictions["rollback"] = scores(fallback, inputs)

    observed = finish(future, state["outcomes"])
    evidence = {}
    for action, values in predictions.items():
        pairs = list(zip([r["label"] for r in observed], values, strict=True))
        evidence[action] = dict(
            n=len(pairs),
            compute_ms=times[action],
            fn=sum(int(y == 1 and p < 0.5) for y, p in pairs),
            fp=sum(int(y == 0 and p >= 0.5) for y, p in pairs),
            brier=float(sum((p - y) ** 2 for y, p in pairs) / len(pairs)),
        )
    return dict(
        ordinary=rank(evidence, budget, back_off=back_off, incident=False),
        injected_withdrawal=rank(evidence, budget, back_off=back_off, incident=True),
        pressure_control=rank(evidence, budget, back_off=True, incident=False),
        review_decision=review["decision"],
    )


@contextmanager
def private_stores(tmp: str) -> Iterator[None]:
    settings = dict(
        HOME=tmp,
        TZ="UTC",
        BENTOML_HOME=str(Path(tmp) / "bento"),
        MLFLOW_TRACKING_URI="sqlite:///:memory:",
        MLFLOW_REGISTRY_URI="sqlite:///:memory:",
        BENTOML_DO_NOT_TRACK="true",
        MLFLOW_DISABLE_TELEMETRY="true",
        FEAST_USAGE="False",
        EVIDENTLY_DISABLE_TELEMETRY="1",
    )
    previous = {k: os.getenv(k) for k in settings}
    try:
        os.environ.update(settings)
        time.tzset()
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        time.tzset()


def run(root: Path, archive: Path, budget: Budget) -> Record:
    """Dedicated CLI process with private temporary model, Feast and receipt stores."""
    from temporal_reference.edges import load_edges

    root = root.resolve()
    _, logged = source(root)
    state = load_state(root)
    dataset = load_edges(archive, train_cutoff=FIT)
    require(
        dataset["input_digest"] == state["input_digest"]
        and dataset["evaluation"] == state["evaluation"]
        and dataset["outcomes"] == state["outcomes"],
        "different snapshot",
    )
    future = period(dataset["evaluation"], REVIEW, END)
    reference = {r["case_id"]: r["score"] for r in logged if r["epoch"] == 2}
    require(set(reference) == {r["case_id"] for r in future}, "missing scores")
    approved = load_edges(archive, train_cutoff=REVIEW)["train"]
    frame = pd.DataFrame([r["vector"] for r in approved], columns=state["feature_names"])
    y = [r["label"] for r in approved]
    bundle = state["bundles"][1]
    require(
        digest(bundle)
        == json.loads((root / "report.json").read_bytes())["releases"][1]["evidence"]["bundle"],
        "wrong challenger",
    )
    with TemporaryDirectory() as tmp, private_stores(tmp):
        folder = Path(tmp)
        for name in ("bento", "feast"):
            shutil.copytree(root / name, folder / name)
        # Separate one-time SDK initialization from each fresh model and Feast handle.
        started = perf_counter_ns()
        point = future[0]
        check = scores(load(bundle), Parity(folder / "feast", list(frame.columns)).online([point]))[
            0
        ]
        require(
            math.isclose(check, reference[point["case_id"]], abs_tol=1e-12, rel_tol=0),
            "startup parity",
        )
        init_ms = (perf_counter_ns() - started) / 1e6
        runs: list[Record] = []
        rng = random.Random(82)
        blocked: list[str] = []
        costs = measure_plans(state, frame, y, future, reference, budget, False)
        for _ in range(3):
            probes = [(r, reference[r["case_id"]]) for r in rng.sample(future, 65)]
            for combined in rng.sample([True, False], 2):
                result = run_trial(folder, probes, bundle, frame, y, combined, len(runs))
                runs.append(result)
                blocked = veto(result, budget)
                if blocked:
                    break
            if blocked:
                break
        if blocked:
            costs["ordinary"] = costs["pressure_control"]
        return dict(
            study="signed-queue/v1",
            scope="historical estimates only, private stores, assumed review seconds",
            artifact=bundle["artifact"],
            input_digest=state["input_digest"],
            initial_sdk_to_first_ms=init_ms,
            disk_bytes=bytes_used(folder),
            budget=asdict(budget),
            back_off=blocked,
            cold_summary={
                mode: dict(n=len(times), **percentiles(times))
                for mode in ("combined", "service")
                if (times := [int(r["cold_to_first_ms"] * 1e6) for r in runs if r["mode"] == mode])
            },
            measurements=runs,
            plans=costs,
        )
