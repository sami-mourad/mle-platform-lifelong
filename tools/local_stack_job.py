"""A private Dagster sensor for the local fixture, independent of the daily schedule."""

import json
import os
import subprocess
from contextlib import closing
from pathlib import Path
from typing import Any

from dagster import DefaultSensorStatus, Definitions, RunRequest, SkipReason, job, op, sensor

from mle_platform.loop.demo import replay_return, save, verify_predictions
from mle_platform.loop.evidence import Record, digest, encode, require, validate
from mle_platform.loop.versioned_s3 import VersionedStore, client
from mle_platform.orchestration.cycles import read, write


def seed() -> None:
    directory = Path(os.environ["STACK_HOME"])
    grant = read(directory / "grant.json")
    (directory / "grant.json").unlink()
    policy = read(directory / "policy.json")
    require(digest(grant["token"]) == policy["version"], "wrong fixture receipt")
    with closing(client(grant["port"], grant["credentials"])) as s3:
        data: Record = json.loads(
            VersionedStore(s3, grant["bucket"], "day").read("fixture", grant["token"])
        )
    validate(data)
    require(data["input_digest"] == policy["input"], "unexpected fixture")
    (directory / "approved.json").write_bytes(encode(data))
    subprocess.run(
        [
            os.environ["STACK_FEATURES"],
            "-IB",
            str(Path(__file__).with_name("local_stack_features.py")),
            "seed",
        ],
        cwd=directory,
        check=True,
        timeout=180,
    )
    if "STACK_RETURN" in os.environ:
        request = read(directory / "return.json")
        require(digest(request) == os.environ["STACK_RETURN"], "return pin changed")
        report = replay_return(directory / "replay", data, request["model"], request["receipt"])
        require(digest(report) == request["replay"], "wrong returned replay")
        write(directory / "replay/trace.json", report)
        result = verify_predictions(report)
    else:
        result = save(directory / "replay", data)
    write(
        directory / "done.json",
        dict(
            input=policy["input"],
            parity=read(directory / "parity.json"),
            replay={k: result[k] for k in ("verified", "digest", "epochs", "attempts", "remedies")},
        ),
    )


seed_op = op(seed)


def local_fixture() -> None:
    seed_op()


fixture_job = job(local_fixture)


def on_start(context: Any) -> Any:
    directory = Path(os.environ["STACK_HOME"])
    if (directory / "done.json").exists():
        return SkipReason("settled")
    if context.instance.get_runs(limit=1):
        return SkipReason("already submitted")
    return RunRequest(
        run_key=os.environ.get("STACK_RETURN") or read(directory / "policy.json")["input"]
    )


wake = sensor(
    job=fixture_job, minimum_interval_seconds=10, default_status=DefaultSensorStatus.RUNNING
)(on_start)
defs = Definitions(jobs=[fixture_job], sensors=[wake])
