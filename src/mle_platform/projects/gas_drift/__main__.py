"""Run a fresh, local-only gas experiment."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from time import perf_counter

from .budget import Limits
from .registry import track
from .replay import load_archive, replay


def run(archive: Path, output: Path, limits: Limits) -> Path:
    import resource

    from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

    started = perf_counter()
    root = output.resolve()
    root.mkdir(mode=0o700, exist_ok=False)
    with threadpool_limits(limits=1):
        sha, batches = load_archive(archive)
        data = replay(batches)
        data.report.update(
            archive_sha256=sha, task="gas-drift/v1", dataset="https://doi.org/10.24432/C5MK6M"
        )
        report = {**data.report, **track(root, data, limits)}
    report.update(
        seconds=perf_counter() - started,
        peak_rss_kib_linux=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        tracking_bytes=sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
    )
    path = root / "report.json"
    path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--service-p95-ms", type=float, default=Limits.service_p95_ms)
    args = parser.parse_args()
    os.environ["MLFLOW_DISABLE_TELEMETRY"] = "true"
    print(run(args.archive, args.output, Limits(service_p95_ms=args.service_p95_ms)))
