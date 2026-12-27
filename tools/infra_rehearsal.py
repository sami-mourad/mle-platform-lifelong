"""Rehearse Terraform lifecycle and local SQL privileges in one disposable database."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
IMAGE = "postgres:16-alpine"
TARGET = "terraform_data.local_controls"
TF = Path(__file__).resolve().parents[1] / "infra/terraform"
ROLES = ("postgres", "fit", "evidence", "backend", "approver")


def require(check: object, message: str) -> None:
    if not check:
        raise RuntimeError(message)


def docker(*args: str) -> str:
    return subprocess.check_output([*DOCKER, *args], text=True, timeout=30).strip()


def verify_server(directory: Path) -> str:
    """Provisioners may target only this driver's isolated, disposable container."""
    scope = (directory / "scope.txt").read_text()
    server = os.environ["REHEARSAL_SERVER"]
    require(
        re.fullmatch("[0-9a-f]{32}", scope) and re.fullmatch("[0-9a-f]{64}", server),
        "unknown scope",
    )
    info = json.loads(docker("inspect", server))[0]
    config, host = info["Config"], info["HostConfig"]
    require(
        info["Id"] == server
        and config["Labels"].get("lifelong.terraform") == scope
        and config["Image"] == IMAGE
        and host["AutoRemove"]
        and host["NetworkMode"] == "none"
        and not host["Binds"]
        and not host["PortBindings"]
        and not host["Privileged"]
        and not any(m["Type"] == "bind" for m in info["Mounts"]),
        "unsafe database",
    )
    return server


def sql(server: str, role: str, statement: str, *, refusal: str | None = None) -> str:
    require(role in ROLES, "unknown role")
    result = subprocess.run(
        [
            *DOCKER,
            "exec",
            "-i",
            server,
            "psql",
            "-XAtq",
            "-v",
            "ON_ERROR_STOP=1",
            "-v",
            "VERBOSITY=verbose",
            "-U",
            role,
            "-d",
            "postgres",
        ],
        input=statement,
        text=True,
        capture_output=True,
        timeout=15,
    )
    if refusal:
        require(
            result.returncode != 0 and f"ERROR:  {refusal}:" in result.stderr,
            f"{role} expected denial {refusal}, got {result.returncode} {result.stderr}",
        )
        return refusal
    require(result.returncode == 0, result.stderr)
    return result.stdout.strip()


@contextmanager
def isolated(work: Path) -> Iterator[str]:
    scope = secrets.token_hex(16)
    (work / "scope.txt").write_text(scope)
    server = docker(
        "run",
        "-d",
        "--rm",
        "--network=none",
        "--pull=never",
        "--label",
        "lifelong.terraform=" + scope,
        "--tmpfs",
        "/var/lib/postgresql/data:rw,size=128m",
        "-e",
        "POSTGRES_HOST_AUTH_METHOD=trust",
        IMAGE,
        "-c",
        "listen_addresses=",
    )
    try:
        for _ in range(70):
            # Wait until the initializer has handed PID 1 to the final postgres.
            if (
                subprocess.run(
                    [
                        *DOCKER,
                        "exec",
                        server,
                        "sh",
                        "-c",
                        'test "$(cat /proc/1/comm)" = postgres && pg_isready -U postgres',
                    ],
                    timeout=5,
                    capture_output=True,
                ).returncode
                == 0
            ):
                break
            time.sleep(0.3)
        else:
            raise TimeoutError("isolated postgres did not start")
        yield server
    finally:
        docker("stop", "-t", "3", server)


def permissions(server: str) -> dict[str, str]:
    for role in ROLES[1:]:
        require(sql(server, role, "SELECT current_user") == role, "identity mismatch")
    require(sql(server, "fit", "SELECT body FROM lab.sources WHERE version=1") == "sample", "input")
    sql(server, "fit", "INSERT INTO lab.candidates VALUES ('one','candidate')")
    sql(server, "approver", "INSERT INTO lab.head VALUES ('alert','one')")
    sql(server, "evidence", "INSERT INTO lab.evidence(key,body) VALUES ('one','proof')")
    sql(
        server,
        "backend",
        "INSERT INTO lab.state VALUES ('live','v1'); UPDATE lab.state SET body='v2'; INSERT INTO lab.lock VALUES ('live','job')",
    )
    denied = {
        "state_delete": ("backend", "DELETE FROM lab.state"),
        "trainer_head": ("fit", "UPDATE lab.head SET chosen=NULL"),
        "trainer_head_insert": ("fit", "INSERT INTO lab.head VALUES ('order','one')"),
        "trainer_lock_delete": ("fit", "DELETE FROM lab.lock"),
        "trainer_state_read": ("fit", "SELECT * FROM lab.state"),
        "trainer_evidence_read": ("fit", "SELECT * FROM lab.evidence"),
        "trainer_candidate_overwrite": ("fit", "UPDATE lab.candidates SET body='swap'"),
        "evidence_delete": ("evidence", "DELETE FROM lab.evidence"),
        "evidence_overwrite": ("evidence", "UPDATE lab.evidence SET body='swap'"),
        "retention_change": ("evidence", "UPDATE lab.evidence SET retain_until=now()"),
        "retention_override": ("evidence", "INSERT INTO lab.evidence VALUES ('two','x',now())"),
        "role_switch": ("fit", "SET ROLE approver"),
        "backend_head": ("backend", "DELETE FROM lab.head"),
    }
    observed = {
        name: sql(server, role, stmt, refusal="42501") for name, (role, stmt) in denied.items()
    }
    observed["duplicate_key"] = sql(
        server,
        "evidence",
        "INSERT INTO lab.evidence(key,body) VALUES ('one','swap')",
        refusal="23505",
    )
    require(
        sql(server, "backend", "DELETE FROM lab.lock RETURNING holder") == "job", "lock release"
    )
    require(sql(server, "backend", "SELECT body FROM lab.state") == "v2", "state changed")
    require(sql(server, "approver", "SELECT chosen FROM lab.head") == "one", "head changed")
    require(
        sql(server, "evidence", "SELECT body FROM lab.evidence WHERE retain_until > now()")
        == "proof",
        "evidence changed",
    )
    return observed


def run(work: Path, server: str, binary: str) -> dict[str, Any]:
    inputs = {
        "infra_rehearsal.py": Path(__file__),
        "protected.tf.txt": TF / "protected_storage/main.tf",
        **{n: TF / "github_candidate" / n for n in ["permissions.json.tftpl", "trust.json.tftpl"]},
        **{n: TF / "local_rehearsal" / n for n in ["rehearsal.tf", "create.sql", "destroy.sql"]},
    }
    for name, path in inputs.items():
        shutil.copyfile(path, work / name)
    env = dict(
        HOME=str(work),
        PATH="/usr/local/bin:/usr/bin:/bin",
        CHECKPOINT_DISABLE="1",
        TF_IN_AUTOMATION="1",
        REHEARSAL_SERVER=server,
    )

    def tf(*args: str, expect: int = 0) -> str:
        result = subprocess.run(
            [binary, *args], cwd=work, env=env, timeout=75, text=True, capture_output=True
        )
        require(
            result.returncode == expect,
            f"{args[0]} {result.returncode}: {result.stderr} {result.stdout[-400:]}",
        )
        return result.stdout

    def plan(name: str, action: str) -> None:
        extra = ["-destroy"] if action == "delete" else []
        tf(
            "plan",
            "-no-color",
            "-input=false",
            "-detailed-exitcode",
            "-out=" + name,
            *extra,
            expect=2,
        )
        saved = json.loads(tf("show", "-json", name))
        require(
            [(c["address"], c["change"]["actions"]) for c in saved["resource_changes"]]
            == [(TARGET, [action])],
            "unexpected plan",
        )
        tf("apply", "-no-color", "-input=false", name)

    version = json.loads(tf("version", "-json"))["terraform_version"]
    tf("init", "-no-color", "-input=false", "-backend-config=path=start.tfstate")
    tf("validate")
    plan("create.tfplan", "create")
    identity = json.loads(tf("state", "pull"))
    pins = json.loads(tf("output", "-json", "controls"))
    require(pins["run"] == (work / "scope.txt").read_text(), "run mismatch")
    tf(
        "init",
        "-no-color",
        "-input=false",
        "-force-copy",
        "-migrate-state",
        "-backend-config=path=moved.tfstate",
    )
    migrated = json.loads(tf("state", "pull"))
    require(
        (work / "moved.tfstate").is_file()
        and migrated["lineage"] == identity["lineage"]
        and migrated["resources"] == identity["resources"],
        "state migration",
    )
    with (work / "moved.tfstate").open("r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check = subprocess.run(
            [binary, "plan", "-input=false", "-no-color", "-lock-timeout=0s"],
            cwd=work,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        require(
            check.returncode == 1 and "Error acquiring the state lock" in check.stderr,
            f"concurrent access {check.returncode}, {check.stderr[:280]}",
        )
    denied = permissions(server)
    tf("plan", "-input=false", "-no-color", "-detailed-exitcode")
    plan("destroy.tfplan", "delete")
    require(not tf("state", "list").strip(), "nonempty state")
    require(
        sql(
            server,
            "postgres",
            "SELECT count(*) FROM pg_roles WHERE rolname IN ('backend','approver','evidence','fit')",
        )
        == "0",
        "roles remain",
    )
    require(
        sql(server, "postgres", "SELECT to_regnamespace('lab') IS NULL") == "t", "schema remains"
    )
    return dict(
        scope="Terraform local backend and disposable PostgreSQL roles, no cloud",
        terraform=version,
        terraform_sha256=hashlib.sha256(Path(binary).read_bytes()).hexdigest(),
        postgres_image=docker("inspect", "--format", "{{.Image}}", server),
        network="none",
        input_sha256={k: v for k, v in pins.items() if k != "run"},
        created=1,
        applied=True,
        local_state_migrated=True,
        simultaneous_plan_refused=True,
        second_plan_exit=0,
        backend_lock_deleted=True,
        backend_state_preserved=True,
        database_logins=list(ROLES[1:]),
        denied_sqlstate=denied,
        destroyed=1,
        remaining_objects=0,
    )


def main() -> None:
    import sys

    if len(sys.argv) > 1:
        verb = sys.argv[1]
        require(verb in ("create", "destroy"), "unknown lifecycle step")
        directory = Path(__file__).parent
        sql(verify_server(directory), "postgres", (directory / f"{verb}.sql").read_text())
        return
    binary = shutil.which("terraform")
    if not binary:
        raise RuntimeError("terraform executable missing")
    with (
        tempfile.TemporaryDirectory(prefix="lifelong-tf-") as folder,
        isolated(Path(folder)) as server,
    ):
        report = run(Path(folder), server, str(Path(binary).absolute()))
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
