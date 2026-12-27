"""Source-checkout launcher. All subcommands work with python -S."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))

from mle_platform.loop.demo import save, verify  # noqa: E402
from mle_platform.loop.evidence import paired, validate  # noqa: E402


def unique(items):
    data = dict(items)
    if len(items) != len(data):
        raise ValueError("duplicate JSON key")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(required=True, dest="command")
    demo = cmds.add_parser("demo", help="run the two-repository fixture with simulated approvals")
    demo.add_argument("--output", type=Path)
    review = cmds.add_parser(
        "review", help="train and compare on an explicit Temporal JSONL partition"
    )
    review.add_argument("source", type=Path)
    review.add_argument("--capacity", type=int, required=True)
    review.add_argument("--as-of")
    review.add_argument("--feature", choices=("signal_rate", "event_count"), default="signal_rate")
    profile = cmds.add_parser(
        "profile", help="measure local Linux receipt latency with and without fitting"
    )
    profile.add_argument("--samples", type=int, default=100)
    profile.add_argument("--limit-ms", type=float, required=True)
    for command in (demo, review, profile):
        command.add_argument(
            "--temporal", type=Path, default=ROOT.parent / "temporal-mle-data-contract"
        )
    for action in ("verify", "evaluate", "validate"):
        cmds.add_parser(action).add_argument("file", type=Path)
    args = parser.parse_args()
    if args.command in {"demo", "review", "profile"}:
        from uuid import uuid4

        package = args.temporal.resolve() / "src"
        if not (package / "temporal_reference" / "__init__.py").is_file():
            parser.error(
                "need the companion checkout with temporal_reference. Supply --temporal PATH"
            )
        sys.path.insert(0, str(package))
        from temporal_reference import demo_snapshot, load_snapshot, shadow_evaluation

        if args.command == "review":
            from mle_platform.loop.review import compare

            data = load_snapshot(args.source)
            result = compare(
                data,
                as_of=args.as_of or data["evaluation_cutoff"],
                capacity=args.capacity,
                feature=args.feature,
            )
            print(json.dumps(result, allow_nan=False, indent=2))
            return
        if args.command == "profile":
            from mle_platform.loop.benchmark import benchmark

            print(
                json.dumps(
                    benchmark(demo_snapshot(), args.samples, args.limit_ms),
                    allow_nan=False,
                    indent=2,
                )
            )
            return

        data = demo_snapshot()
        directory = args.output or ROOT / ".artifacts" / ("loop-" + uuid4().hex[:10])
        result = save(directory, data)
        shadow = shadow_evaluation(data)
        (directory / "shadow.json").write_text(json.dumps(shadow, allow_nan=False, indent=2))
        trace = directory / "trace.json"
        report = json.loads(trace.read_bytes())
        hold = report["hold"]
        print("Synthetic replay | simulated owner and local alias")
        print(
            f"1  BASELINE    {len(data['train'])} eligible training rows, {hold['n']} evaluation cases"
        )
        print(
            f"   HOLD        {hold['pending']} pending, paired Brier change [{hold['lower']:.4f}, {hold['upper']:.4f}]"
        )
        print("2  RECOMMEND   complete feedback, approved challenger, cold restart")
        print("   REJECT      inferior candidate refused, generation unchanged")
        print(f"   CORRECTION  {result['case_id']}, review {result['remedies']} affected attempts")
        print("3  RECOVER     eligible baseline restored under a fresh approval")
        print(f"   VERIFIED    {result['attempts']} receipts | {trace}")
    else:
        value = json.loads(args.file.read_bytes(), object_pairs_hook=unique)
        if args.command == "verify":
            result = verify(value)
        elif args.command == "evaluate":
            result = paired(**value)
        else:
            validate(value)
            result = {"validated": value["input_digest"]}
        print(json.dumps(result, allow_nan=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        OSError,
        sqlite3.Error,
    ) as exc:
        sys.exit(f"INVALID | {exc}")
