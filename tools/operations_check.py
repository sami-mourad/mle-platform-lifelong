"""Read-only cross-check of Windows startup and one attended GPU rehearsal on WSL2."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
type Report = dict[str, Any]


def windows() -> Report:
    check = subprocess.run(
        [sys.executable, "-IB", ROOT / "operations.py", "windows-acceptance"],
        cwd=ROOT,
        capture_output=True,
        timeout=240,
        check=False,
    )
    if check.returncode not in (0, 2) or not check.stdout:
        return dict(verified=False, reason="run operations.py windows-acceptance for details")
    observation = json.loads(check.stdout)
    live = observation["live"]
    sign_in = live["after_logon"]["sign_in"]
    return dict(
        verified=observation["verified"] is True and check.returncode == 0,
        reason=observation["reason"],
        login=sign_in["logon"],
        launch=sign_in["launch"],
        first_healthy_tick=sign_in["first_healthy_tick"],
        day=live["daily"]["day"],
        dispatch_healthy=live["dispatch_healthy"],
        settled=live["after_logon"]["settlement_events"],
        automatic_receipt=bool(observation.get("automatic")),
    )


def attended(root: Path) -> Report:
    if not (root / "job.json").exists():
        return dict(verified=False, reason="missing plan")
    if not (root / "accepted.json").exists():
        check = subprocess.run(
            [sys.executable, "-ISB", ROOT / "tools/colab_flow.py", "status", root],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if check.returncode != 0:
            return dict(verified=False, reason="invalid or expired plan")
        return dict(verified=False, reason=json.loads(check.stdout)["next"])
    check = subprocess.run(
        [sys.executable, "-ISB", ROOT / "tools/colab_flow.py", "verify", root, "--stack"],
        capture_output=True,
        timeout=60,
        check=False,
    )
    if check.returncode != 0:
        return dict(verified=False, reason="missing or inconsistent GPU, review or stack evidence")
    return classify(json.loads(check.stdout))


def classify(proof: Report) -> Report:
    valid = (
        proof["mode"] == "colab"
        and proof["usage"]["device"] == "cuda"
        and proof["usage"]["peak_cuda_bytes"] > 0
        and proof["observation"]["source"] == "operator"
        and proof["review"]["early"]["decision"] == "HOLD"
        and proof["review"]["mature"]["decision"] == "RECOMMEND"
        and proof["events"] == ["reserve", "submitting", "submitted", "settled"]
        and proof["repeat_wake"] == "settled"
        and proof["activated"] is False
        and proof["simulation"] is True
        and proof["restored_baseline"] is True
        and proof["verification"]["verified"] is True
        and proof["verification"]["epochs"] == [1, 2, 3]
        and proof["verification"]["attempts"] == 5
        and proof["stack"]["verified"] is True
    )
    if not valid:
        return dict(verified=False, reason="wrong mode or incomplete rehearsal")
    return dict(
        verified=True,
        trace=proof["trace"],
        device=proof["observation"]["device"],
        charge_usd=proof["observation"]["charge_usd"],
        activated=False,
        cost_recorded=proof["observation"]["charge_usd"] != "unknown",
        provider_attested=False,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    args = parser.parse_args()
    results: Report = {}
    checks: tuple[tuple[str, Callable[[], Report]], ...] = (
        ("colab", lambda: attended(args.workspace.absolute())),
        ("windows", windows),
    )
    for name, read in checks:
        try:
            results[name] = read()
        except (subprocess.TimeoutExpired, OSError, ValueError, TypeError, KeyError) as exc:
            results[name] = dict(verified=False, reason=type(exc).__name__)
    complete = all(row["verified"] for row in results.values())
    print(
        json.dumps(
            dict(
                verified=complete,
                **results,
                scope="Matched Windows launch and attended local pipeline. Provider identity, costs and hosted controls require separate review.",
            ),
            indent=2,
        )
    )
    if not complete:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
