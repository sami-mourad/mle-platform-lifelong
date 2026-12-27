"""Local signed-edge SDK replay. Run from a trusted checkout and trusted outputs only."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT = ROOT / ".data" / "soc-sign-bitcoinalpha.csv.gz"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=[
            "demo",
            "prepare",
            "advance",
            "handoff",
            "verify",
            "serve",
            "study",
            "resume",
            "probe",
            "resume-study",
        ],
    )
    parser.add_argument("--source", type=Path, default=DEFAULT)
    parser.add_argument("--output", type=Path)
    vote = parser.add_mutually_exclusive_group()
    vote.add_argument("--approve")
    vote.add_argument("--decline")
    parser.add_argument(
        "--baseline-only",
        action="store_true",
        help="prepare one initial model for continuing review",
    )
    parser.add_argument("--watch-home", type=Path, help="isolated watch directory for handoff")
    parser.add_argument(
        "--incident", help="review recovery to the preceding release for this incident"
    )
    parser.add_argument("--port", type=int, default=8082)
    parser.add_argument("--expected-intent", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.expected_intent is not None and (
        args.command != "handoff"
        or any(x is not None for x in (args.approve, args.decline, args.incident))
    ):
        parser.error("expected intent requires a comparison without a vote")
    new = args.command in ("demo", "prepare", "study")
    if args.approve is not None and args.command not in {"advance", "handoff"}:
        parser.error("only advance and handoff accept --approve")
    if args.command != "handoff" and any(
        x is not None for x in (args.decline, args.incident, args.watch_home)
    ):
        parser.error("decline, incident and watch-home require handoff")
    if args.baseline_only and args.command != "prepare":
        parser.error("baseline-only requires prepare")
    if args.command == "handoff" and args.source != DEFAULT:
        parser.error("handoff reconstructs the pinned source")
    if args.command == "resume-study":
        if not args.output or not (args.output / "trials.db").is_file():
            parser.error("supply --output for an interrupted study")
    elif not new and (not args.output or not (args.output / "state.json").is_file()):
        parser.error("supply --output with your existing trusted run directory")
    if new and not args.source.is_file():
        parser.error("use --source FILE or run python tools/fetch_replay.py snap")
    os.environ["TZ"] = "UTC"
    time.tzset()
    os.umask(0o077)
    sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "temporal-mle-data-contract" / "src")]
    if args.output:
        out = args.output.resolve()
        if new:
            out.mkdir(parents=True, exist_ok=False)
    else:
        (ROOT / ".artifacts").mkdir(exist_ok=True)
        out = Path(tempfile.mkdtemp(prefix="edge-", dir=ROOT / ".artifacts"))
    print("RUN", out, flush=True)
    for key in list(os.environ):
        if key.startswith(("MLFLOW_", "BENTOML_")):
            del os.environ[key]
    os.environ.update(
        MLFLOW_DISABLE_TELEMETRY="true",
        FEAST_USAGE="False",
        BENTOML_DO_NOT_TRACK="true",
        EVIDENTLY_DISABLE_TELEMETRY="1",
        BENTOML_HOME=str(out / "bento"),
        HOME=str(out),
        MLFLOW_TRACKING_URI=f"sqlite:///{out}/registry.db",
        MLFLOW_REGISTRY_URI=f"sqlite:///{out}/registry.db",
        OMP_NUM_THREADS="2",
        OPENBLAS_NUM_THREADS="2",
        MKL_NUM_THREADS="2",
        POLARS_MAX_THREADS="4",
    )
    if args.command in {"serve", "verify", "probe"}:
        # Disable any implicit registry file initialization during local pyfunc loads.
        os.environ.update(
            MLFLOW_TRACKING_URI="sqlite:///:memory:", MLFLOW_REGISTRY_URI="sqlite:///:memory:"
        )
    if args.command == "handoff":
        from mle_platform.projects.edge_sign.handoff import review

        result = review(
            out,
            (args.watch_home or ROOT / ".artifacts" / "automation").resolve(strict=True),
            approve=args.approve,
            decline=args.decline,
            incident=args.incident,
            expected=args.expected_intent,
        )
    elif args.command == "probe":
        from mle_platform.projects.edge_sign.probe import probe

        result = probe(out)
        (out / "probe.json").write_text(json.dumps(result, allow_nan=False))
    elif args.command == "verify":
        from mle_platform.projects.edge_sign.serving import verify

        result = verify(out)
    elif args.command == "serve":
        import uvicorn

        from mle_platform.projects.edge_sign.serving import application

        uvicorn.run(application(out), host="127.0.0.1", port=args.port)
        return
    elif args.command in {"study", "resume-study"}:
        from mle_platform.projects.edge_sign.experiments import study

        result = study(args.source.resolve(), out)
    else:
        from mle_platform.projects.edge_sign.workflow import advance, prepare

        scripted = args.command in ("demo", "resume")
        if new:
            prepare(args.source.resolve(), out, scripted, baseline_only=args.baseline_only)
        result = advance(out, args.approve, scripted=scripted)
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
