"""Rehearse a conditional, manual-review request with synthetic DynamoDB state only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from importlib import import_module
from importlib.metadata import version
from pathlib import Path
from threading import Barrier
from typing import Any

IMAGE = "sha256:b279c01f4cfb8f985a482e4014cabc1e2697b9d7a6c8c8db2e40f4d9f93687c7"
TABLE = "fabricated-watch"
KEY = {"pk": {"S": "watch"}}
MODEL, DATASET = "edge-sign", "bitcoin-alpha"
UPGRADE, ENROLLED = "fabricated-operator-upgrade", "2026-01-01T00:00:00Z"
DUE = 1769904000
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
Record = dict[str, Any]


def request(
    model: str = MODEL,
    dataset: str = DATASET,
    upgrade: str = UPGRADE,
    enrolled: str = ENROLLED,
    revision: int = 7,
    observed: int = DUE,
    action: str = "request-review",
) -> Record:
    """The only mutation appends a manual review to this watch and advances its fence."""
    if action != "request-review" or type(revision) is not int or type(observed) is not int:
        raise ValueError("only a manual review can be requested")
    raw = json.dumps([dataset, model, upgrade, enrolled], separators=(",", ":")).encode()
    record = {
        "id": {"S": sha256(raw).hexdigest()},
        "authority": {"S": "manual"},
        "action": {"S": action},
    }
    return dict(
        TableName=TABLE,
        Key=KEY,
        UpdateExpression="SET #review=:review, #rev=#rev+:one",
        ConditionExpression=(
            "#rev=:rev AND #model=:model AND #dataset=:dataset AND #upgrade=:upgrade "
            "AND #enrolled=:enrolled AND #due<=:at AND attribute_not_exists(#review)"
        ),
        ExpressionAttributeNames={
            "#rev": "revision",
            "#review": "review",
            "#model": "model",
            "#dataset": "dataset",
            "#upgrade": "upgrade",
            "#enrolled": "enrolled",
            "#due": "due",
        },
        ExpressionAttributeValues={
            ":rev": {"N": str(revision)},
            ":one": {"N": "1"},
            ":model": {"S": model},
            ":dataset": {"S": dataset},
            ":upgrade": {"S": upgrade},
            ":enrolled": {"S": enrolled},
            ":at": {"N": str(observed)},
            ":review": {"M": record},
        },
    )


def initial() -> Record:
    return dict(
        **KEY,
        model={"S": MODEL},
        dataset={"S": DATASET},
        upgrade={"S": UPGRADE},
        enrolled={"S": ENROLLED},
        due={"N": str(DUE)},
        revision={"N": "7"},
        release={"S": "fixture-v1"},
        approval={"S": "manual-only"},
    )


def write(db: Any, **args: Any) -> str:
    try:
        db.update_item(**request(**args))
    except db.exceptions.ConditionalCheckFailedException as exc:
        if (
            exc.response["Error"]["Code"] != "ConditionalCheckFailedException"
            or exc.response["ResponseMetadata"]["HTTPStatusCode"] != 400
        ):
            raise
        return "condition-refused"
    return "accepted"


def require(test: bool) -> None:
    if not test:
        raise ValueError("conditional action contract unsupported")


def read(db: Any) -> Record:
    result: Record = db.get_item(TableName=TABLE, Key=KEY, ConsistentRead=True)["Item"]
    return result


def first(db: Any) -> Record:
    errors = import_module("botocore.exceptions")
    for attempt in range(36):
        try:
            db.list_tables()
            break
        except (errors.ConnectionClosedError, errors.EndpointConnectionError):
            if attempt == 35:
                raise
            time.sleep(1)
    db.create_table(
        TableName=TABLE,
        AttributeDefinitions=[dict(AttributeName="pk", AttributeType="S")],
        KeySchema=[dict(AttributeName="pk", KeyType="HASH")],
        ProvisionedThroughput=dict(ReadCapacityUnits=5, WriteCapacityUnits=5),
    )
    db.get_waiter("table_exists").wait(TableName=TABLE, WaiterConfig=dict(Delay=1, MaxAttempts=10))
    db.put_item(TableName=TABLE, Item=initial(), ConditionExpression="attribute_not_exists(pk)")
    blocked = []
    for action in ("train", "approve", "release", "delete"):
        try:
            request(action=action)
        except ValueError:
            blocked.append(action)
        else:
            raise ValueError("unexpected action permitted")
    denials = dict(
        stale=write(db, revision=6),
        wrong_model=write(db, model="different"),
        wrong_dataset=write(db, dataset="other"),
        wrong_upgrade=write(db, upgrade="earlier"),
        wrong_enrollment=write(db, enrolled="2025-01-01T00:00:00Z"),
        early=write(db, observed=DUE - 1),
    )
    require(set(denials.values()) == {"condition-refused"} and read(db) == initial())
    gate = Barrier(2, timeout=10)

    def contender() -> str:
        gate.wait()
        return write(db)

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(contender) for _ in range(2)]
        results = Counter(job.result() for job in jobs)
    require(results == {"accepted": 1, "condition-refused": 1})
    return dict(denials=denials, concurrent=results, client_refused=blocked)


def second(db: Any) -> Record:
    # A new process reads the item after the initial client exits.
    review = request()["ExpressionAttributeValues"][":review"]
    expected = dict(initial(), revision={"N": "8"}, review=review)
    require(read(db) == expected)
    retries = dict(lost_ack=write(db), new_revision=write(db, revision=8, observed=DUE + 60))
    require(set(retries.values()) == {"condition-refused"} and read(db) == expected)
    require(db.scan(TableName=TABLE, ConsistentRead=True)["Items"] == [expected])
    return dict(
        retries=retries,
        revision=8,
        review=review["M"]["id"]["S"],
        new_process_verified=True,
        release_unchanged=True,
        approval_unchanged=True,
        requests=1,
    )


def inside(phase: str) -> Record:
    if not Path("/.dockerenv").exists() or os.getenv("LIFELONG_SYNTHETIC") != "yes":
        raise RuntimeError("isolated Docker wrapper required")
    cfg = import_module("botocore.config").Config(
        proxies={},
        retries={"max_attempts": 0},
        connect_timeout=2,
        read_timeout=15,
        ignore_configured_endpoint_urls=True,
    )
    db = import_module("boto3").client(
        "dynamodb",
        endpoint_url="http://127.0.0.1:4566",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
        config=cfg,
    )
    with closing(db):
        return first(db) if phase == "--first" else second(db)


def run() -> Record:
    container = subprocess.check_output(
        [
            *DOCKER,
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--log-driver=none",
            "--cpus=1",
            "--memory=768m",
            "--pids-limit=200",
            "--security-opt=no-new-privileges",
            "-d",
            "-e",
            "SERVICES=dynamodb",
            "-e",
            "DISABLE_EVENTS=1",
            "-e",
            "LIFELONG_SYNTHETIC=yes",
            "-e",
            "AWS_EC2_METADATA_DISABLED=true",
            "-e",
            "JAVA_TOOL_OPTIONS=-XX:ActiveProcessorCount=1 -Xmx192m",
            IMAGE,
        ],
        timeout=30,
        text=True,
    ).strip()
    result: Record = dict(
        image=IMAGE,
        service="DynamoDB",
        network="none",
        iam_verified=False,
        scope="Synthetic local action, two disposable clients. No release authority.",
    )
    try:
        for step in ("--first", "--second"):
            output = subprocess.check_output(
                [
                    *DOCKER,
                    "exec",
                    "-i",
                    container,
                    "/opt/code/localstack/.venv/bin/python",
                    "-B",
                    "-",
                    step,
                ],
                input=Path(__file__).read_bytes(),
                timeout=80,
            )
            observed = json.loads(output)
            result.update(observed)
            if observed["status"] != "pass":
                break
    finally:
        subprocess.run(
            [*DOCKER, "stop", "-t", "2", container],
            timeout=20,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    return result


if __name__ == "__main__":
    if sys.argv[1:] in (["--first"], ["--second"]):
        try:
            print(json.dumps(dict(status="pass", boto3=version("boto3"), **inside(sys.argv[1]))))
        except Exception as exc:
            print(
                json.dumps(
                    dict(status="unsupported", failure=type(exc).__name__, phase=sys.argv[1])
                )
            )
    elif sys.argv[1:]:
        raise SystemExit("no arguments accepted")
    else:
        try:
            outcome = run()
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            outcome = dict(status="unsupported", failure=type(exc).__name__, iam_verified=False)
        print(json.dumps(outcome, sort_keys=True, indent=2))
        raise SystemExit(0 if outcome["status"] == "pass" else 2)
