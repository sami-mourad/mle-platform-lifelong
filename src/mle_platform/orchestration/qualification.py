"""An operator can request one isolated end-to-end check per head and storage profile."""

from __future__ import annotations

from pathlib import Path

from mle_platform.loop.evidence import Record, digest, instant, require
from mle_platform.loop.versioned_s3 import IMAGE, SCHEMA

from .cycles import now, read, write
from .execute import audit

REQUEST = "qualification.json"


def fingerprint(head: Record) -> str:
    return digest([head["intent"], digest(head), SCHEMA, IMAGE])


def enqueue(home: Path) -> Record:
    prior = audit(home)
    head = read(home / "latest.json")
    require(digest(head) == prior["result"], "changed daily result")
    require(
        not (home / "paused").exists() and not (home / "pending.json").exists(),
        "wait for idle service",
    )
    epoch = fingerprint(head)
    req = home / REQUEST
    if req.exists():
        old = read(req)
        if old["key"] == epoch:
            return old
    request = dict(key=epoch, day=head["day"], daily=prior["result"], requested=now())
    write(req, request)
    return request


def workspace(home: Path, request: Record) -> Path:
    head = read(home / "latest.json")
    require(
        fingerprint(head) == request["key"]
        and head["day"] == request["day"]
        and digest(head) == request["daily"],
        "stale qualification",
    )
    return home / "checks" / fingerprint(head)


def verify(home: Path, request: Record) -> Record:
    folder = workspace(home, request)
    source = audit(home)
    validation = audit(folder)
    require(
        read(folder / "latest.json").get("validation") == request["key"],
        "wrong qualification identity",
    )
    require(
        source["result"] == request["daily"] and validation["storage_profile"] == SCHEMA,
        "qualification does not match daily result",
    )

    def replay(root: Path) -> str:
        result = read(root / "cycles" / request["day"] / "release/report.json")
        return digest(
            dict(
                input=result["input_digest"],
                decisions=[r["evidence"]["decision"] for r in result["releases"]],
                scores=[r["evidence"]["score_digest"] for r in result["releases"]],
                metrics=result["monitor"]["current"],
            )
        )

    proof = replay(home)
    require(proof == replay(folder), "release decisions do not match")
    return dict(status="verified", daily=source, check=validation, proof=proof)


def health(wake: Record, at: str) -> Record:
    age = (instant(at) - instant(wake["observed"])).total_seconds()
    return dict(
        sensor_age_seconds=round(age, 2),
        sensor_fresh=0 <= age <= 180,
        dispatch_healthy=0 <= age <= 180
        and wake["reason"] in ("due", "in-progress", "recover", "settled", "focused"),
    )
