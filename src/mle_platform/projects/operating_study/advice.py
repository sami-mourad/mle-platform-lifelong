"""Dry delegation exercise on three correlated historical review snapshots."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, number, require
from mle_platform.loop.exposure import Delegation
from mle_platform.projects.edge_sign.lab_handoff import TENANT, source

VISIBLE = ("as_of", "lower", "upper", "pending", "policy", "support", "referrals", "n")


def reviews(root: Path) -> list[Record]:
    """The chronological replay is verified independently from the reviewer exercise."""
    manifest, _ = source(root.resolve())
    release = json.loads((root / "report.json").read_bytes())["releases"][1]
    evidence = release["evidence"]
    require(release["approval"] == manifest["releases"][1]["approval"], "changed approval")
    cases = []
    for row in (evidence["early"], evidence, evidence["reverse"]):
        cases.append(
            dict(
                parent=1,
                release=release["approval"],
                **{k: row[k] for k in (*VISIBLE, "score_digest", "outcome_digest", "decision")},
            )
        )
    return cases


def _question(case: Record) -> Record:
    visible = {k: case[k] for k in VISIBLE}
    # Bind the snapshot without exposing the recorded verdict to the reviewer.
    question = dict(
        domain=TENANT,
        parent=case["parent"],
        snapshot=digest([case["release"], case["score_digest"], case["outcome_digest"]]),
        **visible,
    )
    return dict(id=digest(question), **question)


def packet(cases: list[Record]) -> Record:
    questions = [_question(case) for case in cases]
    questions.sort(key=lambda q: q["id"])
    require(len({q["id"] for q in questions}) == 3 == len(questions), "expected three unique views")
    return dict(
        study="review-packet/v1",
        task="Choose manual or would-delegate for each historical view. Record elapsed seconds per view.",
        loss="Candidate minus incumbent Brier loss, smaller is better",
        unit="One directed pair per rating",
        constraints="All signs must mature. Respect support and referral limits. Require strict improvement.",
        questions=questions,
    )


def simulate(case: Record) -> Record:
    """A proposal expires in one hour of replay time. No call can switch traffic."""
    at = case["as_of"]
    now = datetime.fromtimestamp(at, UTC).isoformat()
    expires = datetime.fromtimestamp(at + 3600, UTC).isoformat()
    cap = case["policy"]["capacity"]
    cost = 300
    draft = Delegation("fixture-owner", TENANT, expires, 300, cap, 1, digest(case))
    inputs: Record = dict(domain=TENANT, now=now, cost=cost, exposure=case["referrals"])
    guards = {"default": draft.advise(case, **inputs)}
    for name, changed in (
        ("expired", {"now": expires}),
        ("revoked", {"revoked": True}),
        ("other_domain", {"domain": "other"}),
        ("over_budget", {"cost": 301}),
        ("over_cap", {"exposure": cap + 1}),
    ):
        guards[name] = draft.advise(case, paused=False, **{**inputs, **changed})
    for name, change in (
        ("different_parent", {"parent": 2}),
        ("stale", {"score_digest": "changed"}),
    ):
        guards[name] = draft.advise({**case, **change}, paused=False, **inputs)
    require(set(guards.values()) == {"manual"}, "dry-run guard failed")
    proposal = draft.advise(case, paused=False, **inputs)
    if (
        case["pending"]
        or min(case["support"]) < case["policy"]["minimum_per_class"]
        or case["upper"] >= -case["policy"]["margin"]
    ):
        proposal = "manual"
    return dict(guards=guards, proposal=proposal, assumed_review_seconds=cost)


def compare(cases: list[Record], responses: Path | None) -> Record:
    packet(cases)
    outcomes = []
    for case in cases:
        question = _question(case)
        outcomes.append(dict(id=question["id"], **simulate(case)))
    summary = None
    if responses is not None:
        answers = json.loads(responses.read_bytes())
        require(isinstance(answers, list) and len(answers) == len(outcomes), "incomplete review")
        for answer in answers:
            require(
                isinstance(answer, dict)
                and set(answer) == {"id", "choice", "seconds"}
                and isinstance(answer["id"], str)
                and answer["choice"] in ("manual", "would-delegate")
                and number(answer["seconds"]) > 0,
                "malformed review",
            )
        indexed = {a["id"]: a for a in answers}
        require(set(indexed) == {x["id"] for x in outcomes}, "duplicate or stale response")
        for outcome in outcomes:
            answer = indexed[outcome["id"]]
            outcome.update(supplied=answer["choice"], seconds=answer["seconds"])
        summary = dict(
            source="supplied choices and elapsed seconds, unverified",
            agreement=sum(x["proposal"] == x["supplied"] for x in outcomes),
            n=len(outcomes),
            seconds=sum(x["seconds"] for x in outcomes),
        )
    return dict(study="dry-delegation/v1", active="manual", results=outcomes, comparison=summary)
