"""Bind a fresh local gate run to two checkouts and one exact feature snapshot."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
Record = dict[str, Any]


def fingerprint(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checkout(root: Path, *, platform: bool, tagged: bool) -> Record:
    """Read only trusted local Git metadata. Do not fetch, check out or import a tag."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root.resolve():
        raise ValueError("expected repository root")
    config = tomllib.loads((root / "pyproject.toml").read_text())
    package = config["project"] if platform else config["tool"]["poetry"]
    version = package["version"]
    if package["name"] != ("mle-platform-lifelong" if platform else "temporal-mle"):
        raise ValueError("unexpected package")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9][0-9a-zA-Z.+-]*", version):
        raise ValueError("invalid package version")
    if platform:
        tree = ast.parse((root / "src/mle_platform/__init__.py").read_text())
        values = [
            ast.literal_eval(n.value)
            for n in tree.body
            if isinstance(n, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "__version__" for t in n.targets)
        ]
        if values != [version]:
            raise ValueError("runtime and package versions differ")
    head = git("rev-parse", "HEAD")
    dirty = bool(
        git("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=none")
    )
    tag = f"v{version}"
    matching = tag in git("tag", "--points-at", head).splitlines()
    if tagged and (dirty or not matching):
        raise ValueError(f"expected clean checkout of {tag}")
    return dict(
        package=package["name"],
        version=version,
        head=head,
        dirty=dirty,
        matching_tag_at_head=matching,
    )


def collect(temporal: Path, snapshot: Path, output: Path | None, version: str) -> Path:
    tagged = version != "candidate"

    def pins() -> Record:
        p = checkout(ROOT, platform=True, tagged=tagged)
        t = checkout(temporal, platform=False, tagged=tagged)
        if tagged and version != "v" + p["version"]:
            raise ValueError("requested tag disagrees with platform package")
        return dict(platform=p, temporal=t, snapshot_sha256=fingerprint(snapshot))

    before = pins()
    if output is None:
        parent = ROOT / ".artifacts" / "release-evidence"
        parent.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix=version + "-", dir=parent))
    else:
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(f"Private run directory {output}", flush=True)
    private = output / "private"
    test = subprocess.check_output(
        [
            sys.executable,
            "-ISB",
            str(ROOT / "tools/check_public_commands.py"),
            "--temporal",
            str(temporal),
        ],
        cwd=ROOT,
    )
    public = json.loads(test)
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/run_synthaml_gates.py"),
            "--profile",
            "all",
            "--repository-1",
            str(temporal),
            "--feature-snapshot",
            str(snapshot),
            "--output-directory",
            str(private),
        ],
        check=True,
        cwd=ROOT,
    )
    full = json.loads((private / "synthaml_all_gate_summary.json").read_bytes())
    gates = {s["name"]: s["returncode"] for s in full["results"]}
    if (
        not full["passes"]
        or len(gates) != full["planned_gate_count"]
        or any(gates.values())
        or pins() != before
    ):
        raise ValueError("incomplete gates or inputs changed during review")
    summary = dict(
        mode="tagged" if tagged else "candidate",
        **before,
        generated_at=full["generated_at"],
        gates=gates,
        standalone=public["standalone"],
        trace=public["trace"],
        scope="Trusted local checkout. Working changes are not identified by HEAD. No approval or publication.",
    )
    target = output / "review.json"
    with target.open("x") as stream:
        json.dump(summary, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temporal", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--version", default="candidate")
    args = parser.parse_args()
    print(
        collect(
            args.temporal.resolve(), args.snapshot.resolve(strict=True), args.output, args.version
        )
    )


if __name__ == "__main__":
    main()
