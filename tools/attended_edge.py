"""Local attended signed-rating handoff. No network client, provider submission or activation."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from hashlib import sha256
from pathlib import Path

# Support the isolated, standard-library-only operator command from a trusted checkout.
TOOLS = Path(__file__).resolve().parent
sys.path[:0] = [str(TOOLS), str(TOOLS.parent / "src")]

import edge_worker_job as job  # noqa: E402

from mle_platform.loop.evidence import Record, digest, encode, require  # noqa: E402
from mle_platform.loop.worker import _publish, _read  # noqa: E402

MODE = "local-attended/v1"


def revision() -> str:
    return digest(
        dict(worker=job.revision(), interface=sha256(Path(__file__).read_bytes()).hexdigest())
    )


def read(root: Path, name: str) -> bytes:
    path = job.location(root, Path(name))
    raw = _read(path)
    require(path.stat().st_nlink == 1, "unexpected link")
    return raw


def record(root: Path, name: str) -> Record:
    raw = read(root, name)
    obj: Record = json.loads(raw)
    require(isinstance(obj, dict) and encode(obj) == raw, "invalid control record")
    return obj


def save(root: Path, name: str, value: Record, *, retry: bool = True) -> None:
    _publish(job.location(root, Path(name)), encode(value), retry=retry)


def snapshot(source: Path) -> Record:
    from temporal_reference.edges import CUTS, load_edges

    require(source == source.resolve() and source.is_file(), "unsafe source")
    data: Record = load_edges(source, train_cutoff=CUTS[0])
    return data


def payload(data: Record, trial: str) -> tuple[Record, list[list[float]]]:
    from edge_worker import project

    training, evaluation = project(data)
    require(re.fullmatch("[0-9a-f]{32}", trial), "bad trial id")
    return dict(
        mode=MODE,
        trial=trial,
        attempt=1,
        revision=revision(),
        snapshot=data["input_digest"],
        features=job.FEATURES,
        target="negative_rating",
        rows=training,
        ceiling=1,
    ), evaluation


def prepare(root: Path, data: Record, *, allow_local_stage: bool = False) -> Record:
    require(allow_local_stage is True, "explicit local staging consent required")
    require(root.resolve() == root, "unsafe workspace")
    request, _ = payload(data, secrets.token_hex(16))
    plan = dict(
        status="await_operator",
        trial=request["trial"],
        snapshot=request["snapshot"],
        manifest=digest(request),
        revision=revision(),
        rows=len(request["rows"]),
        ceiling=1,
    )
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    save(root, "stage/job.json", request)
    save(root, "plan.json", plan)
    return plan


def provider(name: str) -> str:
    require(re.fullmatch(r"local-[a-zA-Z0-9_-]{8,60}", name), "invalid local provider identity")
    return digest(name)


def register(root: Path, name: str, manifest: str) -> Record:
    plan = record(root, "plan.json")
    require(plan["manifest"] == manifest and plan["revision"] == revision(), "unexpected plan")
    require(not (root / "returned").exists(), "record provider before accepting any output")
    binding = dict(status="await_receipt", trial=plan["trial"], manifest=manifest, provider=name)
    identity = provider(name)
    save(root, "assignment.json", binding)
    return dict(status=binding["status"], provider_digest=identity, trial=plan["trial"])


def evidence(request: Record, name: str, model: Record) -> Record:
    return dict(
        mode=MODE,
        trial=request["trial"],
        attempt=1,
        provider_digest=provider(name),
        revision=revision(),
        manifest=digest(request),
        snapshot=request["snapshot"],
        ceiling=1,
        credits=1,
        rows=len(request["rows"]),
        candidate=digest(model),
    )


def operate(stage: Path, returned: Path, name: str, manifest: str) -> Record:
    """Run independently with only the projected training file and the operator's controls."""
    require(
        stage.resolve() == stage
        and returned.resolve() == returned
        and not returned.is_relative_to(stage),
        "unsafe operator path",
    )
    require({p.name for p in stage.iterdir()} == {"job.json"}, "unexpected staged files")
    raw = read(stage, "job.json")
    require(sha256(raw).hexdigest() == manifest, "untrusted manifest")
    request = json.loads(raw)
    require(
        encode(request) == raw
        and request["revision"] == revision()
        and request["mode"] == MODE
        and request["features"] == job.FEATURES
        and request["target"] == "negative_rating"
        and request["ceiling"] == request["attempt"] == 1
        and 1 < len(request["rows"]) <= 30000,
        "wrong operator contract",
    )
    model = job.train(request["rows"])
    proof = evidence(request, name, model)
    returned.mkdir(mode=0o700, exist_ok=True)
    save(returned, "model.json", model)
    save(returned, "receipt.json", proof)
    return dict(
        provider_digest=proof["provider_digest"], receipt=digest(proof), credits=proof["credits"]
    )


def observe(root: Path, name: str, receipt: str, credits: int) -> Record:
    """The operator supplies the console receipt separately from the writable result files."""
    assignment = record(root, "assignment.json")
    require(assignment["provider"] == name, "wrong provider")
    require(type(credits) is int and credits == 1, "unexpected resource charge")
    require(re.fullmatch("[0-9a-f]{64}", receipt), "invalid receipt digest")
    actual = read(root, "returned/receipt.json")
    require(sha256(actual).hexdigest() == receipt, "untrusted result")
    proof = record(root, "returned/receipt.json")
    require(
        proof["trial"] == assignment["trial"]
        and proof["manifest"] == assignment["manifest"]
        and proof["provider_digest"] == provider(name)
        and proof["credits"] == credits,
        "unbound receipt",
    )
    trust = dict(
        status="await_validation", assignment=digest(assignment), receipt=receipt, credits=credits
    )
    save(root, "observed.json", trust)
    return trust


def verify(root: Path, data: Record, *, collect: bool = False) -> Record:
    plan = record(root, "plan.json")
    assignment = record(root, "assignment.json")
    trust = record(root, "observed.json")
    require(plan["snapshot"] == data["input_digest"], "stale snapshot")
    request, evaluation = payload(data, plan["trial"])
    require(
        plan["revision"] == revision()
        and assignment["trial"] == plan["trial"]
        and digest(request) == assignment["manifest"] == plan["manifest"]
        and plan["ceiling"] == trust["credits"] == 1
        and plan["rows"] == len(request["rows"])
        and trust["assignment"] == digest(assignment)
        and read(root, "stage/job.json") == encode(request),
        "stale manifest or assignment",
    )
    model = job.train(request["rows"])
    expected = evidence(request, assignment["provider"], model)
    require(
        digest(expected) == trust["receipt"]
        and read(root, "returned/receipt.json") == encode(expected),
        "wrong receipt bytes",
    )
    require(read(root, "returned/model.json") == encode(model), "incompatible model bytes")
    require(
        {p.name for p in (root / "returned").iterdir()} == {"receipt.json", "model.json"},
        "unexpected returned payload",
    )
    report = dict(
        **expected,
        receipt=digest(expected),
        evaluation=job.evaluate(evaluation, model),
        scope="local attended candidate only",
        status="validated",
        activated=False,
    )
    if collect:
        save(root, "accepted.json", dict(report=report, model=model), retry=False)
        report["status"] = "collected"
    return report


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    for name in ("prepare", "register", "operate", "observe", "validate", "collect"):
        cmd = commands.add_parser(name)
        if name in {"prepare", "validate", "collect"}:
            cmd.add_argument("source", type=Path)
        if name == "operate":
            cmd.add_argument("stage", type=Path)
            cmd.add_argument("returned", type=Path)
        else:
            cmd.add_argument("workspace", type=Path)
        if name == "prepare":
            cmd.add_argument("--allow-local-stage", action="store_true", required=True)
        if name in {"register", "operate", "observe"}:
            cmd.add_argument("--provider-id", required=True)
        if name in {"register", "operate"}:
            cmd.add_argument("--manifest", required=True)
        if name == "observe":
            cmd.add_argument("--receipt", required=True)
            cmd.add_argument("--credits", required=True, type=int)
    args = parser.parse_args()
    if args.op == "operate":
        output = operate(
            args.stage.absolute(), args.returned.absolute(), args.provider_id, args.manifest
        )
    else:
        root = args.workspace.absolute()
        if args.op == "prepare":
            output = prepare(
                root, snapshot(args.source.absolute()), allow_local_stage=args.allow_local_stage
            )
        elif args.op == "register":
            output = register(root, args.provider_id, args.manifest)
        elif args.op == "observe":
            output = observe(root, args.provider_id, args.receipt, args.credits)
        else:
            output = verify(root, snapshot(args.source.absolute()), collect=args.op == "collect")
    print(json.dumps(output, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
