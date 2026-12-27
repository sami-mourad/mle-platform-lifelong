"""Run one bounded historical study in a fresh process, without downloads."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    studies = parser.add_subparsers(dest="study", required=True)
    for name in ["service", "retention", "groups", "packet", "advice"]:
        task = studies.add_parser(name)
        task.add_argument(
            "source", type=Path, help="local archive or verified replay for packet/advice"
        )
        task.add_argument("output", type=Path, help="fresh JSON path")
        if name == "service":
            task.add_argument("--replay", type=Path, required=True)
            task.add_argument("--warm-p95-ms", type=float, default=100.0)
            task.add_argument("--review-seconds", type=float, default=300.0)
        if name == "advice":
            task.add_argument("--responses", type=Path)
    args = parser.parse_args()
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("output must be a new file in an existing directory")
    if args.study in {"packet", "advice", "service"}:
        replay = args.replay if args.study == "service" else args.source
        if args.output.resolve().is_relative_to(replay.resolve()):
            parser.error("write outside the replay")
    os.environ.update(
        OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1", POLARS_MAX_THREADS="2"
    )
    if args.study == "service":
        from .service import Budget, run

        result = run(
            args.replay,
            args.source,
            Budget(warm_p95_ms=args.warm_p95_ms, review_seconds=args.review_seconds),
        )
    elif args.study == "retention":
        from .retention import run as retention

        result = retention(args.source)
    elif args.study == "groups":
        from .groups import run as groups

        result = groups(args.source)
    else:
        from .advice import compare, packet, reviews

        cases = reviews(args.source)
        result = packet(cases) if args.study == "packet" else compare(cases, args.responses)
    code = json.dumps(result, sort_keys=True, allow_nan=False, indent=2) + "\n"
    with args.output.open("x", encoding="utf-8") as out:
        out.write(code)
    print(f"{result['study']} -> {args.output}")


if __name__ == "__main__":
    main()
