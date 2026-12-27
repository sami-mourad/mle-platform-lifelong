"""Check the offline README commands in trusted local checkouts with Python 3.12 or 3.13."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
Record = dict[str, Any]


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def fingerprint(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def revisions(root: Path, entry_points: list[str]) -> Record:
    """Inspect local tag trees. Never check them out or execute their contents."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    require((root / ".git").exists(), "expected a checkout when scanning tags")
    tags: Record = {}
    for tag in git("tag", "--list", "v*").splitlines():
        commit = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        paths = set(git("ls-tree", "-r", "--name-only", commit, "--", *entry_points).splitlines())
        tags[tag] = {"commit": commit, "missing": sorted(set(entry_points) - paths)}
    return {"base": git("rev-parse", "HEAD"), "local_tags": tags}


def inspect(temporal: Path, batchscope: Path | None, *, scan_tags: bool) -> Record:
    result: Record = {"python": sys.version.split()[0]}
    entry_points = {
        ROOT: ["run_loop.py", "run_real.py", "operations.py", "examples/paired.json"],
        temporal: ["src/temporal_reference/__main__.py"],
    }
    if batchscope is not None:
        entry_points[temporal].append("src/temporal_reference/batchscope_bridge.py")
        entry_points[batchscope] = ["batchscope.py", "example.json", "test_batchscope.py"]
    for root, paths in entry_points.items():
        missing = [p for p in paths if not (root / p).is_file()]
        require(not missing, f"checkout is missing {', '.join(missing)}")
    if scan_tags:
        result["revisions"] = {
            role: revisions(root, entry_points[root])
            for role, root in [("platform", ROOT), ("temporal", temporal)]
        }

    with TemporaryDirectory() as scratch:

        def run(root: Path, *args: str, module: bool = False) -> str:
            env = {"HOME": scratch, "PATH": os.defpath, "TZ": "UTC", "PYTHONUTF8": "1"}
            if module:
                env["PYTHONPATH"] = str(temporal / "src")
            command = [sys.executable, "-SB" if module else "-ISB", *args]
            proc = subprocess.run(
                command, cwd=root, env=env, capture_output=True, text=True, timeout=30
            )
            require(proc.returncode == 0, f"failed offline command {args[0]} ({proc.returncode})")
            return proc.stdout

        def payload(root: Path, *args: str, module: bool = False) -> Record:
            data: Record = json.loads(run(root, *args, module=module))
            return data

        snapshot = payload(temporal, "-m", "temporal_reference", module=True)["audit"]
        require(
            (snapshot["eligible_train"], snapshot["evaluation"], snapshot["pending_evaluation"])
            == (32, 16, 4),
            "unexpected temporal fixture",
        )
        result["snapshot"] = snapshot
        pair = payload(ROOT, "run_loop.py", "evaluate", "examples/paired.json")
        require(pair["decision"] == "HOLD" and pair["pending"] == 1, "unexpected standalone vote")
        result["standalone"] = pair["decision"]
        output = Path(scratch) / "run"
        demo = run(
            ROOT, "run_loop.py", "demo", "--temporal", str(temporal), "--output", str(output)
        )
        for decision in ("HOLD", "RECOMMEND", "REJECT", "RECOVER", "VERIFIED"):
            require(decision in demo, f"missing demonstration step {decision}")
        trace = payload(ROOT, "run_loop.py", "verify", str(output / "trace.json"))
        require(
            trace["verified"] is True
            and trace["epochs"] == [1, 2, 3]
            and trace["attempts"] == 5
            and trace["remedies"] == 4,
            "unexpected cold replay",
        )
        result["trace"] = {k: trace[k] for k in ("digest", "attempts", "remedies", "epochs")}
        for file, command in [("operations.py", "watch"), ("run_real.py", "handoff")]:
            require(command in run(ROOT, file, "--help"), f"missing command {command}")
        result["help_only"] = ["watch", "handoff"]
        if batchscope is not None:
            script = batchscope / "batchscope.py"
            observed = payload(batchscope, "batchscope.py")
            require(
                observed == json.loads((batchscope / "example.json").read_bytes()),
                "BatchScope example disagrees",
            )
            bridge = payload(
                batchscope, "-m", "temporal_reference.batchscope_bridge", str(script), module=True
            )["batchscope"]
            require(
                bridge["sha256"] == fingerprint(script)
                and bridge["fit_rows"] == 120
                and bridge["pending"] == 1,
                "unexpected projection",
            )
            result["batchscope"] = {
                "eligible": observed["report"]["n"],
                "retained": observed["retained"],
                "script": bridge["sha256"],
                "bridge": bridge["audit_digest"],
            }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal", type=Path, default=ROOT.parent / "temporal-mle-data-contract")
    parser.add_argument("--batchscope", type=Path, help="trusted BatchScope directory")
    parser.add_argument("--tags", action="store_true", help="inspect existing local Git tags")
    args = parser.parse_args()
    print(
        json.dumps(
            inspect(
                args.temporal.resolve(),
                args.batchscope.resolve() if args.batchscope else None,
                scan_tags=args.tags,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
