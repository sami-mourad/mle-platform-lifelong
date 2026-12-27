"""Coordinator-only analysis of the original three blinded tasks. No model writes."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Any

from field_trial_pack import build
from field_trial_summary import seconds, summarize

from mle_platform.loop.evidence import Record, digest, number, require
from mle_platform.projects.operating_study.advice import compare, packet, reviews

TASKS = ("first", "release", "papers")
MISSING = ("planned", "no-return", "withdrawn", "pre-launch", "excluded")


def distinct(pairs: list[tuple[str, Any]]) -> Record:
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate JSON field")
    return result


def read(path: Path) -> Any:
    require(path.is_file() and not path.is_symlink(), "regular file required")
    with path.open("rb") as source:
        content = source.read(65537)
    require(len(content) <= 65536, "response too large")
    return json.loads(content, object_pairs_hook=distinct)


def binding(machine: Record, replay: Path, sources: Path) -> Record:
    """Rebuild the exact issue before looking at the outcome register."""
    from temporal_reference.paper_qa import CITATION_POLICY, GOLD

    proof = summarize(machine, [])
    cases = reviews(replay)
    with TemporaryDirectory() as tmp:
        issued = build(Path(tmp) / "kit", packet(cases), sources)
    require(proof["kit"] == issued["kit"], "wrong machine report or changed issue")
    dry = compare(cases, None)
    require(dry["active"] == "manual", "unexpected policy state")
    return dict(
        study="review-cohort/v1",
        kit=issued["kit"],
        trace=machine["probe"]["trace"],
        policy=digest(dry),
        proposals={r["id"]: r["proposal"] for r in dry["results"]},
        citation_policy=CITATION_POLICY,
        authored_reference=digest(GOLD),
    )


def prepare(root: Path, bound: Record, sizes: list[int], origin: str) -> str:
    require(all(0 <= n <= 200 for n in sizes) and sum(sizes) > 0, "invalid task sizes")
    slots = [f"{task}-{i + 1:03d}" for task, n in zip(TASKS, sizes, strict=True) for i in range(n)]
    require(origin in ("field", "exercise"), "unknown study origin")
    plan = dict(binding=bound, slots=slots, origin=origin)
    root.mkdir(mode=0o700)
    (root / "returns").mkdir(mode=0o700)
    for file, value in (
        ("plan.json", plan),
        ("outcomes.json", dict.fromkeys(slots, "planned")),
    ):
        with (root / file).open("x") as out:
            json.dump(value, out, sort_keys=True, indent=2, allow_nan=False)
    return digest(plan)


def first_use(machine: Record, reports: list[Record]) -> Record:
    """Limit the new study to resource measurements emitted by the issued client."""
    result = summarize(machine, reports)
    resources: list[Record] = []
    for report in reports:
        probe = report["probe"]
        require(
            set(report)
            == {"study", "prior_use", "help", "adapted", "elapsed_seconds", "probe"}
            | ({"answers"} if probe["verified"] else set()),
            "unexpected return fields",
        )
        common = {"stage", "verified", "python", "probe_seconds"}
        if probe["verified"]:
            require(
                set(probe)
                == common
                | {
                    "kit",
                    "trace",
                    "to_first_hold_seconds",
                    "attempts",
                    "child_cpu_seconds",
                    "child_max_rss_kib",
                    "files_bytes",
                },
                "unexpected probe fields",
            )
        else:
            require(
                set(probe) <= common | {"kit", "to_first_hold_seconds", "error_class"}
                and isinstance(probe.get("error_class"), str),
                "unexpected failure fields",
            )
        python = probe["python"]
        require(
            isinstance(python, list)
            and len(python) == 3
            and all(type(n) is int and n >= 0 for n in python)
            and python[:2] in ([3, 12], [3, 13])
            and seconds(probe["probe_seconds"])
            and probe["probe_seconds"] <= report["elapsed_seconds"],
            "invalid runtime",
        )
        if not probe["verified"]:
            continue
        require(
            type(probe["attempts"]) is int
            and probe["attempts"] == 5
            and all(
                type(probe[k]) is int and probe[k] > 0 for k in ("child_max_rss_kib", "files_bytes")
            )
            and number(probe["child_cpu_seconds"]) >= 0,
            "invalid resources",
        )
        if report["prior_use"] == report["help"] == "no":
            resources.append(probe)
    timings = result.pop("unaided_timings")
    result["median_unaided"] = {
        key: median(row[key] for row in rows) if rows else None
        for keys, rows in (
            (("to_first_hold_seconds", "completion_seconds"), timings),
            (("child_max_rss_kib", "files_bytes", "child_cpu_seconds", "probe_seconds"), resources),
        )
        for key in keys
    }
    return result


def release_reviews(proposals: Record, reports: list[list[Record]]) -> Record:
    views: Record = {
        qid: dict(proposal=v, manual=0, would_delegate=0) for qid, v in proposals.items()
    }
    elapsed = []
    exact = 0
    for answers in reports:
        require(
            isinstance(answers, list)
            and len(answers) == len(views)
            and all(
                isinstance(a, dict)
                and set(a) == {"choice", "id", "seconds"}
                and isinstance(a["id"], str)
                and a["choice"] in ("manual", "would-delegate")
                and seconds(a["seconds"])
                for a in answers
            )
            and {a["id"] for a in answers} == set(views),
            "invalid release response",
        )
        for answer in answers:
            views[answer["id"]][answer["choice"].replace("-", "_")] += 1
        exact += int(all(proposals[a["id"]] == a["choice"] for a in answers))
        elapsed.append(sum(a["seconds"] for a in answers))
    return dict(
        active="manual",
        responses=len(reports),
        all_views_agree_with_draft=exact,
        median_total_seconds=median(elapsed) if elapsed else None,
        views=views,
    )


def passage_reviews(reports: list[Record]) -> Record:
    """Compare selected source positions within each question, excluding 'unsure'."""
    items: Record = {}
    votes: dict[str, Counter[tuple[str, int | None, int | None]]] = {}
    for report in reports:
        for row in report["review"]:
            qid = row["id"]
            counts = items.setdefault(
                qid,
                dict(field=row["field"], uncertain=0, disagreement=0, same_text=0, same_absence=0),
            )
            counts[row["status"]] += 1
            answers = votes.setdefault(qid, Counter())
            if row["choice"] != "unsure":
                answers[row["choice"], row["start"], row["stop"]] += 1
    flagged = []
    for qid, counts in items.items():
        answers = votes[qid]
        n = answers.total()
        counts["decisive_pairs"] = n * (n - 1) // 2
        counts["exact_position_pairs"] = sum(v * (v - 1) // 2 for v in answers.values())
        if n < 2 or len(answers) > 1 or counts["uncertain"] or counts["disagreement"]:
            flagged.append(qid)
    return dict(
        responses=len(reports),
        questions=items,
        needs_discussion=sorted(flagged),
        awaiting_first_review=not reports,
        benchmark_changed=False,
    )


def fingerprint(task: str, data: Any) -> str:
    """Canonicalize answers by ID so reordering a copied return cannot add a vote."""
    if task == "first":
        return digest(data)
    rows: list[Record] = data if task == "release" else data["answers"]
    ordered = sorted(rows, key=lambda a: a["id"])
    return digest([task, [dict(a, seconds=float(a["seconds"])) for a in ordered]])


def evaluate(
    root: Path, pin: str, bound: Record, machine: Record, sources: Path, *, attest: bool = False
) -> Record:
    plan = read(root / "plan.json")
    require(digest(plan) == pin and plan["binding"] == bound, "changed plan or study")
    outcomes = read(root / "outcomes.json")
    require(
        isinstance(outcomes, dict) and sorted(outcomes) == sorted(plan["slots"]), "changed cohort"
    )
    registry = {task: Counter[str]() for task in TASKS}
    reports: dict[str, list[Any]] = {task: [] for task in TASKS}
    folder = root / "returns"
    require(folder.is_dir() and not folder.is_symlink(), "invalid returns folder")
    seen = set()
    for slot, value in outcomes.items():
        task = slot.split("-")[0]
        require(isinstance(value, str), "invalid outcome")
        if value in MISSING:
            registry[task][value] += 1
            continue
        require(re.fullmatch(task + r"-[0-9a-f]{12}\.json", value), "wrong task or filename")
        require(
            plan["origin"] == "exercise" or attest is True,
            "confirm consent and independence before importing field returns",
        )
        data = read(folder / value)
        if task == "papers":
            from temporal_reference.paper_reviewer import assess

            checked = assess(sources, data)
        elif task == "release":
            release_reviews(bound["proposals"], [data])
            checked = data
        else:
            require(isinstance(data, dict), "invalid first-use response")
            first_use(machine, [data])
            checked = data
        identity = fingerprint(task, data)
        require(identity not in seen, "duplicate return")
        seen.add(identity)
        registry[task]["returned"] += 1
        reports[task].append(checked)
    return dict(
        study="cohort-results/v1",
        plan=pin,
        origin=plan["origin"],
        coordinator_attested_returns=len(seen) if plan["origin"] == "field" else 0,
        outcomes=registry,
        first=first_use(machine, reports["first"]),
        release=release_reviews(bound["proposals"], reports["release"]),
        papers=passage_reviews(reports["papers"]),
        scope="Manual release only. Independence and consent require external checks. Self-reported adaptations are unverified. Exercise mode contains no participant evidence.",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("machine", type=Path)
    parser.add_argument("replay", type=Path)
    parser.add_argument("sources", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare")
    setup.add_argument(
        "sizes", nargs=3, type=int, metavar="COUNT", help="first use, release, papers"
    )
    setup.add_argument("--origin", choices=("field", "exercise"), default="exercise")
    analysis = commands.add_parser("evaluate")
    analysis.add_argument("pin")
    analysis.add_argument(
        "--attest-independent",
        action="store_true",
        help="confirm consent, distinct people and independence for every imported return",
    )
    args = parser.parse_args()
    os.umask(0o077)
    machine = read(args.machine)
    bound = binding(machine, args.replay, args.sources)
    if args.command == "prepare":
        print(prepare(args.folder, bound, args.sizes, args.origin))
        return
    report = evaluate(
        args.folder, args.pin, bound, machine, args.sources, attest=args.attest_independent
    )
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
