"""One-command, unprivileged, loopback-only bootstrap for a trusted Linux checkout."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".artifacts/local-stack"
CACHE = HOME / "tools"
INFRA = ROOT / "infra/local_stack"
GO = "go1.26.12"
GO_ARCHIVE = "625e6b3f7170876645a980a9c5813c1bba8b3182ba2d06f002b8dcbb599b9f1f"
TF_ARCHIVE = "0dbe3fcc268eb670801af6a6456799d1ae26e72e73797f6c6167e18aafd1fd9a"
TF = "34e179e4f26fbb683af8a70567ea2154fcccad7c8d4dd120fce1673223cf7253"
MINIO_SHA = "655496164b270146e210dd5026c5fa55d0f6898ed473d2693d054d17a9f80ef4"
MODULE = "github.com/minio/minio@v0.0.0-20251015172955-9e49d5e7a648"
OFFLINE = os.environ.get("LOCAL_STACK_OFFLINE") == "1"


def checksum(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def ensure(ok: object, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def download(url: str, expected: str, target: Path) -> None:
    ensure(not OFFLINE, "Offline mode requires the local tool cache. Run make up online once.")
    print("Fetching", url, flush=True)
    with urllib.request.urlopen(url, timeout=120) as response, target.open("xb") as output:
        ensure(response.url.startswith("https://"), "refused insecure redirect")
        shutil.copyfileobj(response, output)
    ensure(checksum(target) == expected, "unexpected tool archive")


def terraform() -> Path:
    target = CACHE / "terraform"
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
            archive = Path(tmp) / "terraform.zip"
            download(
                "https://releases.hashicorp.com/terraform/1.13.5/terraform_1.13.5_linux_amd64.zip",
                TF_ARCHIVE,
                archive,
            )
            with zipfile.ZipFile(archive) as package:
                binary = Path(package.extract("terraform", tmp))
            ensure(checksum(binary) == TF, "wrong Terraform executable")
            binary.chmod(0o700)
            binary.replace(target)
    ensure(checksum(target) == TF, "unexpected Terraform cache")
    return target


def minio() -> Path:
    folder = CACHE / "minio-9e49d5e7a648"
    target = folder / "bin/minio"
    if not target.exists():
        folder.mkdir(exist_ok=True)
        compiler = folder / "go/bin/go"
        if not compiler.exists():
            with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
                archive = Path(tmp) / "compiler.tar.gz"
                download("https://go.dev/dl/" + GO + ".linux-amd64.tar.gz", GO_ARCHIVE, archive)
                with tarfile.open(archive) as package:
                    package.extractall(tmp, filter="data")
                (Path(tmp) / "go").replace(folder / "go")
        ensure(not OFFLINE, "MinIO requires a first build online")
        print(
            "Building",
            MODULE,
            "in the isolated cache. The first build takes several minutes.",
            flush=True,
        )
        env = dict(
            HOME=str(folder),
            PATH=os.defpath,
            GOPATH=str(folder / "modules"),
            GOBIN=str(folder / "bin"),
            GOCACHE=str(folder / "cache"),
            GOMAXPROCS="4",
            CGO_ENABLED="0",
            GOMEMLIMIT="1600MiB",
            GOENV="off",
            GOTOOLCHAIN="local",
            GOPROXY="https://proxy.golang.org",
            GOSUMDB="sum.golang.org",
        )
        subprocess.run(
            [compiler, "install", "-trimpath", "-ldflags=-s -w", MODULE],
            env=env,
            cwd=folder,
            check=True,
        )
    ensure(checksum(target) == MINIO_SHA, "changed local MinIO build")
    return target


def environment(name: str) -> Path:
    requirements = INFRA / f"{name}.txt"
    env = (
        CACHE / f"{name}-{sys.version_info[0]}.{sys.version_info[1]}-{checksum(requirements)[:12]}"
    )
    python = env / "bin/python"
    if not (env / "ready").is_file():
        ensure(not OFFLINE, f"Offline mode missing {name} environment")
        print("Installing", name, "in a private virtual environment", flush=True)
        subprocess.run([sys.executable, "-I", "-m", "venv", env], check=True)
        subprocess.run(
            [
                python,
                "-Im",
                "pip",
                "--isolated",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "-r",
                requirements,
            ],
            check=True,
        )
        subprocess.run([python, "-Im", "pip", "check"], check=True)
        (env / "ready").touch()
    return python


def status() -> None:
    """Ask the owning process for fresh evidence. Never accept a saved response."""
    ensure((HOME / "ready").is_file() and not (HOME / "stop").exists(), "stack not ready")
    with (HOME / "status.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        nonce = secrets.token_hex(16)
        request = HOME / "request"
        temporary = HOME / "next-request"
        temporary.write_text(nonce)
        temporary.replace(request)
        deadline = time.monotonic() + 120
        response = HOME / "response.json"
        while time.monotonic() < deadline:
            if response.exists():
                result = json.loads(response.read_bytes())
                if result["nonce"] == nonce:
                    print(json.dumps(result["report"], indent=2))
                    return
            ensure((HOME / "ready").exists(), "stack is shutting down")
            time.sleep(0.25)
    raise SystemExit("No live response from the local stack")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("up", "check", "down", "status"))
    parser.add_argument("--temporal", type=Path, default=ROOT.parent / "temporal-mle-data-contract")
    parser.add_argument("--replay", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.replay is not None:
        ensure(args.command == "check", "returned candidates require a single check")
        candidate = sys.stdin.buffer.read(8193)
        ensure(
            0 < len(candidate) <= 8192 and hashlib.sha256(candidate).hexdigest() == args.replay,
            "wrong returned candidate",
        )
    ensure(platform.system() == "Linux" and platform.machine() == "x86_64", "Linux x86-64 required")
    ensure((3, 12) <= sys.version_info[:2] <= (3, 13), "use Python 3.12 or 3.13")
    ensure(os.getuid() != 0, "run as a normal account")
    os.umask(0o077)
    ensure(HOME.resolve() == HOME, "refusing symlink at stack root")
    HOME.mkdir(parents=True, exist_ok=True)
    ensure(
        HOME.stat().st_uid == os.getuid() and HOME.stat().st_mode & 0o077 == 0,
        "expected private stack root",
    )
    with (HOME / "owner.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if args.command == "status":
                status()
                return
            if args.command != "down":
                raise SystemExit("Stack already starting or running. Use make down.") from None
            (HOME / "stop").touch()
            print("Shutdown requested. Wait for the foreground command to exit.")
            return
        if args.command == "status":
            raise SystemExit("No active stack.")
        if args.command == "down":
            print("No active stack.")
            return
        temporal = args.temporal.resolve() / "src"
        ensure(
            (temporal / "temporal_reference/__init__.py").is_file(),
            "supply REPO1 with the Temporal checkout",
        )
        for name in ("stop", "ready", "response.json", "request"):
            (HOME / name).unlink(missing_ok=True)
        CACHE.mkdir(exist_ok=True)
        tf = terraform()
        server = minio()
        scheduler = environment("scheduler")
        features = environment("features")
        with tempfile.TemporaryDirectory(dir=HOME) as tmp:
            env = dict(
                HOME=tmp,
                STACK_HOME=tmp,
                PATH=str(scheduler.parent) + ":" + os.defpath,
                STACK_SRC=str(ROOT / "src"),
                STACK_TEMPORAL=str(temporal),
                STACK_FEATURES=str(features),
                STACK_MINIO=str(server),
                STACK_TF=str(tf),
                STACK_MODULE=MODULE,
                PYTHONPATH=str(ROOT / "src"),
                PYTHONDONTWRITEBYTECODE="1",
                DAGSTER_HOME=str(Path(tmp) / "dagster"),
                FEAST_USAGE="False",
                TZ="UTC",
                OMP_NUM_THREADS="2",
                POLARS_MAX_THREADS="2",
                OPENBLAS_NUM_THREADS="2",
                AWS_EC2_METADATA_DISABLED="true",
                CHECKPOINT_DISABLE="1",
            )

            if args.replay is not None:
                (Path(tmp) / "return.json").write_bytes(candidate)
                env["STACK_RETURN"] = args.replay

            def stop(_signum: int, _frame: object) -> None:
                (HOME / "stop").touch()

            # The runtime owns both services and completes Terraform teardown.
            # Avoid delivering an interrupt inside its cleanup sequence.
            signal.signal(signal.SIGINT, stop)
            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGHUP, stop)
            if (HOME / "stop").exists():
                raise SystemExit("Stopped before launching services.")
            started = time.monotonic()
            result = subprocess.run(
                [scheduler, "-IB", ROOT / "tools/local_stack_runtime.py", args.command],
                env=env,
                cwd=tmp,
                start_new_session=True,
            )
            (HOME / "ready").unlink(missing_ok=True)
            if result.returncode:
                raise SystemExit(
                    f"Stack check failed ({result.returncode}). Inspect the preceding error."
                )
            report = json.loads((Path(tmp) / "final.json").read_bytes())
            report["elapsed_including_uptime"] = round(time.monotonic() - started, 3)
            path = HOME / "receipts"
            path.mkdir(exist_ok=True)
            with (path / f"{report['run']}.json").open("x") as out:
                json.dump(report, out, indent=2)
            print(json.dumps(report, indent=2), flush=True)
            print("Stopped. Retained aggregate receipt at", out.name)
            if args.replay is not None:
                print(report["run"])


if __name__ == "__main__":
    main()
