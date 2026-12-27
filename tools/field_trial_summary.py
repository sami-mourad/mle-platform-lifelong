"""Compare first-use reports with a trusted machine run. No scoring inside the issued kit."""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

Row = dict[str, Any]


def read(path: Path) -> Row:
    with path.open("rb") as source:
        content = source.read(16385)
    if len(content) > 16384:
        raise ValueError("response too large")
    data = json.loads(content)
    if not isinstance(data, dict):
        raise ValueError("expected response")
    return data


def seconds(value: Any) -> bool:
    return type(value) in (int, float) and 0 < value <= 86400 and math.isfinite(value)


def summarize(machine: Row, reports: list[Row]) -> Row:
    proof = machine.get("probe", {})
    if (
        machine.get("study") != "machine-only/v1"
        or not isinstance(proof, dict)
        or proof.get("verified") is not True
        or proof.get("stage") != "complete"
        or any(not re.fullmatch("[0-9a-f]{64}", str(proof.get(k))) for k in ("kit", "trace"))
    ):
        raise ValueError("need a successful machine check")
    failures: Counter[str] = Counter()
    measured = []
    attempted = 0
    unaided = 0
    correct = 0
    adapted = 0
    seen = set()
    for report in reports:
        fingerprint = sha256(
            json.dumps(report, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        if fingerprint in seen:
            raise ValueError("duplicate response")
        seen.add(fingerprint)
        if (
            report.get("study") != "first-use/v1"
            or report.get("prior_use") not in ("yes", "no")
            or report.get("help") not in ("yes", "no")
            or report.get("adapted") not in ("yes", "no", "prefer not to say")
            or not seconds(report.get("elapsed_seconds"))
            or not isinstance(report.get("probe"), dict)
        ):
            raise ValueError("invalid first-use report")
        probe = report["probe"]
        novice = report["prior_use"] == "no"
        attempted += int(novice)
        adapted += int(report["adapted"] == "yes")
        if probe.get("verified") is False and probe.get("stage") in ("integrity", "demo", "verify"):
            if "answers" in report or (
                probe["stage"] != "integrity" and probe.get("kit") != proof["kit"]
            ):
                raise ValueError("conflicting failure")
            failures[probe["stage"]] += 1
            continue
        if (
            probe.get("verified") is not True
            or probe.get("stage") != "complete"
            or probe.get("trace") != proof["trace"]
            or probe.get("kit") != proof["kit"]
            or not seconds(probe.get("probe_seconds"))
            or not seconds(probe.get("to_first_hold_seconds"))
            or not probe["to_first_hold_seconds"]
            <= probe["probe_seconds"]
            <= report["elapsed_seconds"]
        ):
            raise ValueError("wrong trace, kit or timing")
        answers = report.get("answers")
        if (
            not isinstance(answers, list)
            or len(answers) != 3
            or any(x not in ("HOLD", "REJECT", "RECOVER", "Unsure") for x in answers[:2])
            or answers[2] not in ("Generation 1", "Generation 2", "Generation 3", "Unsure")
        ):
            raise ValueError("missing response or invalid choices")
        if novice and report["help"] == "no":
            unaided += 1
            correct += int(answers == ["HOLD", "REJECT", "Generation 3"])
            measured.append(
                dict(
                    to_first_hold_seconds=probe["to_first_hold_seconds"],
                    completion_seconds=report["elapsed_seconds"],
                )
            )
    return dict(
        study="first-use-summary/v1",
        kit=proof["kit"],
        responses=len(reports),
        failures=dict(failures),
        reported_first_attempts=attempted,
        reported_unaided_first_completions=unaided,
        all_three_correct_unaided=correct,
        reported_external_adaptations=adapted,
        unaided_timings=measured,
        scope="Unverified self-reports. Unique respondents, circumstances and external adaptations require independent confirmation.",
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("machine", type=Path)
    cli.add_argument("reports", type=Path, nargs="+")
    args = cli.parse_args()
    print(
        json.dumps(
            summarize(read(args.machine), [read(p) for p in args.reports]),
            indent=2,
            allow_nan=False,
        )
    )
