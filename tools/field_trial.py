"""Offline first-use and blind review client. Run the copy inside a prepared kit."""

from __future__ import annotations

import argparse
import json
import os
import resource
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parent
Row = dict[str, Any]


def digest(data: object) -> str:
    return sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def choice(prompt: str, *options: str) -> str:
    print(prompt)
    for i, item in enumerate(options, 1):
        print(f"  {i}  {item}")
    while True:
        result = input("Enter a number > ").strip()
        if result in {str(i) for i in range(1, len(options) + 1)}:
            return options[int(result) - 1]


def check_files() -> str:
    files = json.loads((ROOT / "kit.json").read_bytes())
    if files["format"] != "field-kit/v1" or not files["files"]:
        raise ValueError("missing source manifest")
    for name, expected in files["files"].items():
        path = ROOT / name
        if (
            not path.resolve().is_relative_to(ROOT)
            or sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError("changed kit file")
    return digest(files)


def probe(show: bool) -> Row:
    """Cold verify in a separate interpreter. Export no case IDs, paths or stdout."""
    start = time.monotonic()
    result: Row = {"stage": "integrity", "verified": False, "python": list(sys.version_info[:3])}
    try:
        result["kit"] = check_files()
        with TemporaryDirectory() as work:
            path = Path(work) / "fixture"
            cmd = [sys.executable, "-ISBu", str(ROOT / "mle-platform-lifelong/run_loop.py")]
            env = {"HOME": work, "TMPDIR": work, "PATH": os.defpath, "LANG": "C.UTF-8"}
            result["stage"] = "demo"
            with subprocess.Popen(
                [*cmd, "demo", "--output", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=work,
                text=True,
                env=env,
            ) as proc:
                if proc.stdout is None:
                    raise RuntimeError("missing output")
                for line in proc.stdout:
                    if line.strip().startswith("HOLD "):
                        result["to_first_hold_seconds"] = time.monotonic() - start
                    if show:
                        print(
                            line.partition(" | ")[0].rstrip()
                            if "VERIFIED" in line
                            else line.rstrip()
                        )
                if proc.wait() != 0 or "to_first_hold_seconds" not in result:
                    raise ValueError("demo failed")
            result["stage"] = "verify"
            trace = path / "trace.json"
            verified = json.loads(
                subprocess.check_output(
                    [*cmd, "verify", str(trace)],
                    env=env,
                    cwd=work,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                )
            )
            if (
                verified["verified"] is not True
                or verified["epochs"] != [1, 2, 3]
                or verified["attempts"] != 5
                or verified["digest"] != digest(json.loads(trace.read_bytes()))
            ):
                raise ValueError("unexpected trace")
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            result.update(
                verified=True,
                stage="complete",
                trace=verified["digest"],
                attempts=5,
                child_max_rss_kib=usage.ru_maxrss,
                child_cpu_seconds=usage.ru_utime + usage.ru_stime,
                files_bytes=sum(f.stat().st_size for f in path.rglob("*") if f.is_file()),
            )
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
        result["error_class"] = type(err).__name__
    result["probe_seconds"] = time.monotonic() - start
    return result


def first() -> Row:
    result: Row = {
        "study": "first-use/v1",
        "prior_use": choice("Have you run this drill before?", "yes", "no"),
    }
    start = time.monotonic()
    result["probe"] = probe(show=True)
    if result["probe"]["verified"]:
        result["answers"] = [
            choice(
                "\nFour outcomes are still pending. Which decision waited for them?",
                "HOLD",
                "REJECT",
                "RECOVER",
                "Unsure",
            ),
            choice(
                "The weaker candidate was refused. Which decision preserved the active generation?",
                "RECOVER",
                "HOLD",
                "REJECT",
                "Unsure",
            ),
            choice(
                "After the incident the earlier model returned. Which generation served it?",
                "Generation 1",
                "Generation 2",
                "Generation 3",
                "Unsure",
            ),
        ]
    else:
        print(f"Stopped at {result['probe']['stage']}. No trial score will be inferred.")
    result["elapsed_seconds"] = time.monotonic() - start
    result["help"] = choice("Did you need help beyond the supplied guide?", "yes", "no")
    result["adapted"] = choice(
        "Have you already adapted this tool in a separate project?",
        "yes",
        "no",
        "prefer not to say",
    )
    return result


def delegation() -> list[Row]:
    """The host's existing advice importer accepts this exact array schema."""
    check_files()
    packet = json.loads((ROOT / "review-packet.json").read_bytes())
    print("\nThree related historical views. This advisory exercise cannot activate a model.")
    print("Choose manual to require a person or would-delegate to allow the rule to decide.")
    print("Each rating is a directed pair. A negative rating is the positive class.")
    print("Smaller Brier loss is better. Bounds include every pending outcome.")
    print("Require complete feedback, sufficient class counts, capacity and strict improvement.")
    answers = []
    for i, row in enumerate(packet["questions"], 1):
        policy = row["policy"]
        start = time.monotonic()
        print(f"\nView {i} of 3   |   {datetime.fromtimestamp(row['as_of'], UTC).date()} UTC")
        print(
            f"Pairs {row['n']}     Pending {row['pending']}     Class counts {row['support']}     Minimum per class {policy['minimum_per_class']}"
        )
        print(
            f"Referrals {row['referrals']} of {policy['capacity']} allowed at threshold {policy['threshold']}"
        )
        print(
            f"Candidate minus incumbent [{row['lower']:+.8f}, {row['upper']:+.8f}]   Margin {policy['margin']}"
        )
        selected = choice("How should this release be handled?", "manual", "would-delegate")
        answers.append(dict(id=row["id"], choice=selected, seconds=time.monotonic() - start))
    return answers


def select_span(text: str) -> tuple[str, int | None, int | None]:
    while True:
        quote = input("Paste one exact span, - for absent or ? for unsure > ").strip()
        if quote in ("-", "?"):
            return ("absent" if quote == "-" else "unsure", None, None)
        if not quote or quote not in text:
            print("That exact text does not occur in the passage. Try again.")
            continue
        positions = [i for i in range(len(text)) if text.startswith(quote, i)]
        if len(positions) > 1:
            print("Select the occurrence in context.")
            for i, n in enumerate(positions, 1):
                print(
                    f"  {i}  …{text[max(n - 24, 0) : n]}[{quote}]{text[n + len(quote) : n + len(quote) + 24]}…"
                )
            selected = input("Occurrence number > ").strip()
            if selected not in {str(i) for i in range(1, len(positions) + 1)}:
                continue
            start = positions[int(selected) - 1]
        else:
            start = positions[0]
        return "span", start, start + len(quote)


def papers() -> Row:
    check_files()
    issued = json.loads((ROOT / "passages.json").read_bytes())
    print(
        "Use only the shown passage. Select the shortest complete answer. Keep units and any acronym."
    )
    print("Use - when the answer is absent. Use ? when meaning, math or formatting is ambiguous.")
    print("Normalized excerpts from PLOS ONE, CC BY 4.0. Attribution is in SOURCES.md.")
    answers = []
    for i, item in enumerate(issued["questions"], 1):
        cited = item["citation"]
        start = time.monotonic()
        print(
            f"\n{i} of {len(issued['questions'])}   |   {cited['document']}   |   {item['field']}"
        )
        print(item["question"], item["text"], sep="\n\n", end="\n\n")
        kind, left, right = select_span(item["text"])
        answers.append(
            dict(
                id=item["id"],
                choice=kind,
                seconds=time.monotonic() - start,
                start=None if left is None else left + cited["start"],
                stop=None if right is None else right + cited["start"],
            )
        )
    return dict(study="passage-response/v1", packet=digest(issued), answers=answers)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=("check", "first", "release", "papers"))
    args = parser.parse_args()
    if sys.platform != "linux" or sys.version_info[:2] not in {(3, 12), (3, 13)}:
        parser.error("requires Linux or WSL2 with Python 3.12 or 3.13")
    if args.task == "check":
        result = probe(show=False)
        print(json.dumps({"study": "machine-only/v1", "probe": result}, indent=2))
        if not result["verified"]:
            raise SystemExit(1)
        return
    os.umask(0o077)
    print(
        "Local only. Records choices and elapsed times. The first-use task also measures the machine."
    )
    print("Nothing is uploaded. Press Ctrl+C to leave without saving.")
    if choice("Continue and save a JSON file here?", "begin", "quit") == "quit":
        return
    response = {"release": delegation, "papers": papers, "first": first}[args.task]()
    output = Path(f"{args.task}-{secrets.token_hex(6)}.json")
    with output.open("x", encoding="utf-8") as f:
        json.dump(response, f, indent=2, allow_nan=False)
    print(f"Saved {output.name}. Inspect it before deciding whether to share it.")


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\nCancelled.") from None
    except (OSError, KeyError, ValueError) as exc:
        raise SystemExit(
            f"Could not complete the task ({type(exc).__name__}). Check the extracted kit and write access."
        ) from None
