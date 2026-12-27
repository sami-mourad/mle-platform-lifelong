"""Exercise a local file boundary for explicitly pinned synthetic domain inputs."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import random
import re
import stat
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
IMAGE = "python:3.13-slim"
TARGETS = ("purchases/first-day", "purchases/all-week", "gas/identity")
COMMON = "common"
SCOPES = (COMMON, *TARGETS)
Record = dict[str, Any]


def require(ok: object, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def fixtures(seed: int = 41) -> dict[str, bytes]:
    """The only input format is a reproducible collection of generated toy records."""
    require(type(seed) is int and 0 <= seed < 2**32, "invalid synthetic seed")
    result = {}
    for scope in SCOPES:
        rng = random.Random(f"{seed}/{scope}")
        result[scope] = json.dumps(
            dict(scope=scope, seed=seed, samples=[rng.randrange(1000) for _ in range(16)]),
            sort_keys=True,
        ).encode()
    return result


def sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def stage(root: Path, inputs: dict[str, bytes], approved: dict[str, str]) -> None:
    """Private fresh directories only. No host data paths supplied by a caller."""
    require(set(inputs) == set(approved) == set(SCOPES), "incomplete scope inventory")
    require(
        not any(root.iterdir())
        and root.resolve() == root
        and "," not in str(root)
        and stat.S_IMODE(root.stat().st_mode) == 0o700,
        "unsafe stage",
    )
    for scope, payload in inputs.items():
        require(sha(payload) == approved[scope], "stale input")
        require(payload == fixtures(json.loads(payload)["seed"])[scope], "synthetic fixtures only")
    for scope, payload in inputs.items():
        directory = root / scope
        directory.mkdir(mode=0o700, parents=True)
        obj = directory / "record.json"
        with obj.open("xb") as out:
            out.write(payload)
        obj.chmod(0o600)


def options(root: Path, target: str, image: str, pins: dict[str, str]) -> list[str]:
    uid, gid = os.getuid(), os.getgid()
    require(uid > 0 and gid > 0, "non-root worker required")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "image ID required")
    require(target in TARGETS and set(pins) == set(SCOPES), "unapproved target")
    args = [
        "--rm",
        "-i",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=16",
        "--memory=128m",
        "--memory-swap=128m",
        "--cpus=0.5",
        f"--user={uid}:{gid}",
    ]
    visible = {}
    for scope in (COMMON, target):
        directory = root / scope
        obj = directory / "record.json"
        require(
            directory.resolve() == directory
            and "," not in str(directory)
            and stat.S_IMODE(directory.stat().st_mode) == 0o700
            and list(directory.iterdir()) == [obj]
            and not obj.is_symlink()
            and obj.is_file()
            and obj.stat().st_nlink == 1
            and sha(obj.read_bytes()) == pins[scope],
            "unsafe input",
        )
        args.extend(["--mount", f"type=bind,src={directory},dst=/inputs/{scope},readonly"])
        visible[scope] = pins[scope]
    return [*args, image, "python", "-I", "-B", "-", "--inside", target, json.dumps(visible)]


def worker(target: str, pins: dict[str, str]) -> Record:
    """Read every known key directly. No application-level deny guard."""
    require(target in TARGETS and set(pins) == {COMMON, target}, "bad contract")
    status = dict(
        line.split(":", 1)
        for line in Path("/proc/self/status").read_text().splitlines()
        if ":" in line
    )
    require(
        os.getuid() > 0
        and os.getgid() > 0
        and int(status["CapEff"], 16) == 0
        and int(status["NoNewPrivs"]) == 1
        and not Path("/var/run/docker.sock").exists()
        and {p.name for p in Path("/sys/class/net").iterdir()} == {"lo"},
        "unsafe process",
    )
    results: Record = {}
    for scope in SCOPES:
        path = Path("/inputs") / scope / "record.json"
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            require(scope not in pins, "approved file absent")
            results[scope] = dict(read="ENOENT")
            continue
        require(scope in pins and sha(raw) == pins[scope], "unauthorized or stale bytes")
        try:
            with path.open("r+b"):
                raise RuntimeError("writable input")
        except OSError as exc:
            if exc.errno != errno.EROFS:
                raise
        results[scope] = dict(
            read="verified", write="EROFS", summary=sum(json.loads(raw)["samples"])
        )
    return dict(
        target=target,
        uid=os.getuid(),
        gid=os.getgid(),
        effective_capabilities=0,
        no_new_privileges=True,
        network="loopback only",
        docker_socket=False,
        requests=results,
    )


def exercise(inputs: dict[str, bytes], approved: dict[str, str]) -> Record:
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        stage(root, inputs, approved)
        image = subprocess.check_output(
            [*DOCKER, "image", "inspect", IMAGE, "--format", "{{.Id}}"], text=True, timeout=15
        ).strip()
        workers = []
        for target in TARGETS:
            result = json.loads(
                subprocess.check_output(
                    [*DOCKER, "run", *options(root, target, image, approved)],
                    input=Path(__file__).read_bytes(),
                    timeout=30,
                )
            )
            require(
                result["target"] == target
                and result["uid"] == os.getuid()
                and result["gid"] == os.getgid()
                and set(result["requests"]) == set(SCOPES),
                "invalid worker receipt",
            )
            for scope, request in result["requests"].items():
                if scope in (COMMON, target):
                    require(
                        request
                        == dict(
                            read="verified",
                            write="EROFS",
                            summary=sum(json.loads(inputs[scope])["samples"]),
                        ),
                        "wrong receipt",
                    )
                else:
                    require(request == {"read": "ENOENT"}, "other target visible")
            workers.append(result)
        require(
            all(sha((root / k / "record.json").read_bytes()) == v for k, v in approved.items()),
            "changed inputs",
        )
    return dict(
        scope="local synthetic bind mounts, trusted host and Docker daemon",
        status="pass",
        iam="separate unsupported emulator control",
        image=image,
        pins=approved,
        workers=workers,
    )


def main() -> None:
    if sys.argv[1:2] == ["--inside"]:
        report = worker(sys.argv[2], json.loads(sys.argv[3]))
    else:
        require(len(sys.argv) == 1, "unexpected options")
        generated = fixtures()
        report = exercise(generated, {k: sha(v) for k, v in generated.items()})
    print(json.dumps(report, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
