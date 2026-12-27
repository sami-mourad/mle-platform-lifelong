import json
import os
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import pytest

from mle_platform.loop.evidence import digest
from mle_platform.projects.edge_sign.ideation import ORIGINS, adaptation, evaluate, gate
from mle_platform.projects.edge_sign.policy import DAY, FIT

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "edge-ideation.json"


def test_whole_percentage_point_detection_and_release_cutoff():
    def disclosed(ago, label):
        when = FIT - ago * DAY
        return {
            "prediction_time": datetime.fromtimestamp(when - DAY, UTC).isoformat(),
            "label_time": datetime.fromtimestamp(when, UTC).isoformat(),
            "label": label,
        }

    rows = [disclosed(90, 0)] * 50 + [disclosed(0, 0)] * 48 + [disclosed(0, 1)] * 2
    assert adaptation(rows, FIT)["days"] == 180
    assert adaptation(rows[1:], FIT)["available"] is False
    assert adaptation([*rows[:-1], disclosed(0, 0)], FIT)["days"] == 730
    with pytest.raises(ValueError, match="immature"):
        adaptation([*rows, disclosed(-1, 0)], FIT)


def test_requires_both_comparators_on_every_fold():
    good = dict(
        decision="RECOMMEND", pending=0, support=[200, 20], lower=-0.1, upper=-0.1, referrals=3
    )
    folds = [
        dict(
            start=a,
            end=b,
            cases=220,
            adaptation={"available": True},
            adaptive={"mature": good},
            expanding={"mature": good},
        )
        for a, b in pairwise(ORIGINS)
    ]
    assert gate(folds) == "REQUEST_MANUAL_REVIEW"
    with pytest.raises(ValueError, match="shadow cohorts"):
        gate(folds[1:])
    for change in (
        dict(upper=float("nan")),
        dict(pending=1),
        dict(referrals=361),
        dict(support=[220, 0]),
    ):
        folds[2]["adaptive"]["mature"] = {**good, **change}
        assert gate(folds) == "HOLD"
    folds[-1]["expanding"]["mature"] = {**good, "decision": "REJECT"}
    assert gate(folds) == "REJECT"


def test_pinned_local_proposal():
    assert (
        digest(json.loads(EXAMPLE.read_bytes()))
        == "45e5d1343544e7e3774fe58386f44a6f4cbefd8e14c8b1db5ee42d91edc2ea36"
    )


@pytest.mark.skipif(not os.environ.get("EDGE_SNAP_GZ"), reason="requires local ratings")
def test_shadow_replay():
    report = evaluate(Path(os.environ["EDGE_SNAP_GZ"]), json.loads(EXAMPLE.read_bytes()))
    assert report["status"] == "shadow_only" and report["activated"] is False
    assert report["decision"] == "REJECT" and report["cases"] == 4708 and report["shifts"] == 3
    assert report["integrity"]["checked_windows"] == 48372
    assert report["candidate_minus_control_brier"]["adaptive"] < 0
    assert report["folds"][2]["expanding"]["mature"]["lower"] > 0
