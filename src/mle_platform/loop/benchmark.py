"""Bounded local latency experiment. Times include a durable SQLite prediction receipt."""

from __future__ import annotations

import json
import math
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns

from .demo import simulate
from .evidence import Record, fit, predict, require
from .journal import Journal


def percentiles(values: list[int]) -> dict[str, float]:
    ordered = sorted(values)
    return {f"p{q}_ms": ordered[math.ceil(len(values) * q / 100) - 1] / 1e6 for q in (50, 95, 99)}


def benchmark(data: Record, samples: int, limit_ms: float) -> Record:
    require(
        10 <= samples <= 2000 and math.isfinite(limit_ms) and limit_ms > 0,
        "invalid benchmark budget",
    )
    import resource

    def measure(j: Journal, concurrent: bool) -> Record:
        stop = Event()
        started = Event()

        def learn() -> int:
            count = 0
            while not stop.is_set():
                fit(data["train"], data["feature_names"], split_feature="signal_rate")
                count += 1
                started.set()
                stop.wait(0.001)
            return count

        cases = list(j.cases.values())
        total = []
        scoring = []
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker = pool.submit(learn) if concurrent else None
            try:
                if concurrent:
                    require(started.wait(5), "learner startup failed")
                start = perf_counter_ns()
                for i in range(samples):
                    row = cases[i % len(cases)]
                    before = perf_counter_ns()
                    handle = j.admit()
                    j.serve(handle, row["case_id"], f"bench-{concurrent}-{i}", row["vector"])
                    total.append(perf_counter_ns() - before)
                elapsed = perf_counter_ns() - start
                model = json.loads(j.admit().payload)
                for i in range(samples):
                    before = perf_counter_ns()
                    predict(model, cases[i % len(cases)]["vector"])
                    scoring.append(perf_counter_ns() - before)
            finally:
                stop.set()
            fits = worker.result() if worker else 0
        timings = percentiles(total)
        return dict(
            n=samples,
            first_ms=total[0] / 1e6,
            with_receipt=timings,
            model_only=percentiles(scoring),
            requests_per_second=samples * 1e9 / elapsed,
            fits=fits,
            back_off=timings["p95_ms"] > limit_ms,
        )

    with TemporaryDirectory() as tmp:
        root = Path(tmp) / "drill"
        simulate(root, data)
        result: Record = {"p95_limit_ms": limit_ms}
        for name in ("service", "combined"):
            with closing(Journal(root / "journal.sqlite")) as journal:
                result[name] = measure(journal, name == "combined")
        result["disk_bytes"] = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
        result["peak_rss_kib_linux"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return result
