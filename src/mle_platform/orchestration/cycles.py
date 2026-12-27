"""UTC due windows and single-host reservations. No Dagster or model imports."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

from mle_platform.loop.evidence import Record, digest, encode, instant, require
from mle_platform.loop.planner import Intent, Ledger
from mle_platform.loop.versioned_s3 import IMAGE as STORAGE_IMAGE

ROOT = Path(__file__).resolve().parents[3]
TEMPORAL = ROOT.parent / "temporal-mle-data-contract"
SOURCE = ROOT / ".data/soc-sign-bitcoinalpha.csv.gz"
SOURCE_SHA = "3a178611b9c2f39c9a0dc75936f28557317f1733319b49da4838232b3757cd76"
GAS = ROOT / ".data/uci270.zip"
GAS_SHA = "98fe3a30981a222dd4518fbcc3dddd45d5c0ce9b03ef6dc6fe5cf7a04cfbff5e"
IMAGES = ("postgres:16-alpine", "redis:7-alpine", STORAGE_IMAGE, "python:3.13-slim")
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
ATTEMPTS = 3
MIN_FREE = 1024**3


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def write(path: Path, value: object) -> None:
    """Publish one complete file. The scheduler, operator and child never share a temp name."""
    payload = encode(value)
    path.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read(path: Path) -> Record:
    value: Record = json.loads(path.read_bytes())
    require(isinstance(value, dict), "invalid receipt")
    return value


def stamp(day: str, validation: str | None = None) -> Intent:
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=UTC)
    require(day == start.date().isoformat(), "expected YYYY-MM-DD")
    task = "local-sdk-daily/v1"
    if validation is not None:
        require(
            len(validation) == 64 and all(c in "0123456789abcdef" for c in validation),
            "invalid qualification key",
        )
        task = "local-qualification/" + validation
    return Intent(SOURCE_SHA, 0, 24186, start.isoformat(), 0, 2, task)


@dataclass(frozen=True)
class Wake:
    day: str
    observed: str
    reason: str
    attempt: int = 0

    @property
    def key(self) -> str:
        return stamp(self.day).key + f".{self.attempt}"


def decide(
    observed: str,
    *,
    last: str | None,
    completed: str | None,
    unfinished: str | None,
    ready: bool,
    failures: int = 0,
    busy: bool = False,
    paused: bool = False,
) -> Wake:
    """Coalesce missed empty dates. An admitted date has priority over new work."""
    at = instant(observed)
    day = unfinished or at.date().isoformat()
    slot = stamp(day)
    if paused:
        reason = "paused"
    elif (last and instant(last) > at) or (completed and completed > at.date().isoformat()):
        reason = "clock-regressed"
    elif busy:
        reason = "in-progress"
    elif completed and day <= completed:
        reason = "settled"
    elif instant(slot.due) > at:
        reason = "not-due"
    elif failures >= ATTEMPTS:
        reason = "review-required"
    elif not ready:
        reason = "waiting-for-prerequisites"
    else:
        reason = "recover" if unfinished else "due"
    return Wake(day, observed, reason, failures + 1)


def profile_source() -> Path | None:
    explicit = os.environ.get("BATCHSCOPE_SOURCE")
    if explicit is not None:
        path = Path(explicit)
        require(path.is_absolute() and path.is_file(), "missing configured BatchScope file")
        return path
    adjacent = ROOT.parent / "batchscope/batchscope.py"
    return adjacent if adjacent.is_file() else None


def profile_id() -> str:
    source = profile_source()
    if source is None:
        return "temporal:edge-profile/v1"
    probe = """import sys
sys.path.insert(0,sys.argv[1])
from temporal_reference.batchscope_bridge import source_identity
from pathlib import Path
print(source_identity(Path(sys.argv[2])))
"""
    pin = subprocess.check_output(
        [sys.executable, "-ISB", "-c", probe, str(TEMPORAL / "src"), str(source)],
        stderr=subprocess.PIPE,
        timeout=10,
        text=True,
    ).strip()
    return "batchscope:" + pin


def prerequisites(home: Path, python: Path, *, docker: bool = True) -> list[str]:
    problems = []
    try:
        profile_id()
    except (ValueError, OSError, subprocess.SubprocessError):
        problems.append("BatchScope source missing or unreviewed")
    for f, expected in ((SOURCE, SOURCE_SHA), (GAS, GAS_SHA)):
        if not f.is_file() or sha256(f.read_bytes()).hexdigest() != expected:
            problems.append("missing or changed " + f.name)
    if not python.is_file() or not os.access(python, os.X_OK):
        problems.append("SDK interpreter unavailable")
    else:
        probe = """from importlib.util import find_spec
for name in 'psycopg redis feast mlflow bentoml evidently skops polars uvicorn fastapi sklearn sqlalchemy'.split():
    if find_spec(name) is None:
        print(name)
"""
        try:
            packages = subprocess.run(
                [str(python), "-I", "-B", "-c", probe],
                timeout=8,
                capture_output=True,
                text=True,
                check=True,
            )
            problems.extend("missing SDK package " + name for name in packages.stdout.splitlines())
        except (OSError, subprocess.SubprocessError):
            problems.append("SDK interpreter probe failed")
    if not (TEMPORAL / "tools/live_compaction.py").is_file():
        problems.append("Temporal checkout missing")
    if not (ROOT.parent / "applied-ml-systems-lab/amls_lab/runner.py").is_file():
        problems.append("lab checkout missing")
    for filename in (
        "edge_worker.py",
        "edge_worker_job.py",
        "live_learning_recovery.py",
        "live_storage.py",
    ):
        if not (ROOT / "tools" / filename).is_file():
            problems.append("missing " + filename)
    if shutil.disk_usage(home).free < MIN_FREE:
        problems.append("less than 1 GiB available")
    if docker:
        try:
            result = subprocess.run(
                [*DOCKER, "image", "inspect", "--format", "{{.Id}}", *IMAGES],
                capture_output=True,
                timeout=8,
                check=False,
            )
            if result.returncode or len(result.stdout.splitlines()) != len(IMAGES):
                problems.append("Docker unavailable or required local images missing")
        except (OSError, subprocess.TimeoutExpired):
            problems.append("Docker is not ready")
    return problems


def due(
    home: Path,
    observed: str,
    *,
    busy: bool = False,
    failures: int = 0,
    problems: list[str] | None = None,
) -> Wake:
    cursor = home / "wake.json"
    last = read(cursor)["high_water"] if cursor.exists() else None
    head = home / "latest.json"
    completed = read(head)["day"] if head.exists() else None
    pending = home / "pending.json"
    try:
        record = read(pending)
    except FileNotFoundError:
        record = {}
    unfinished = record.get("day")
    if completed and unfinished == completed and not busy:
        # Only an inactive, already committed request can be cleared after a power loss.
        require(record["intent"] == read(head)["intent"], "pending does not match committed result")
        pending.unlink(missing_ok=True)
        unfinished = None
    result = decide(
        observed,
        last=last,
        completed=completed,
        unfinished=unfinished,
        ready=not problems,
        failures=failures,
        busy=busy,
        paused=(home / "paused").exists(),
    )
    from .release_watch import focused

    if (
        focused(home)
        and not busy
        and not unfinished
        and result.reason in {"due", "settled", "review-required", "waiting-for-prerequisites"}
    ):
        result = Wake(result.day, observed, "focused")
    high = last if last and instant(last) > instant(observed) else observed
    write(
        cursor,
        dict(
            day=result.day,
            reason=result.reason,
            observed=observed,
            high_water=high,
            due=stamp(result.day).due,
            next_utc=None
            if result.reason == "focused"
            else (instant(observed).date() + timedelta(days=1)).isoformat() + "T00:00:00Z",
            problems=problems or [],
        ),
    )
    return result


def reserve(ledger: Ledger, item: Intent, at: str) -> tuple[str, int]:
    """One two-credit authorization per date, shared by all retries for that date."""
    # A post-settlement restart should not append a second "settled" event.
    existing = ledger.db.execute(
        "select state,fence,provider from jobs where id=?", (item.key,)
    ).fetchone()
    if existing and existing[0] == "settled":
        require(existing[2] == "local:" + item.key, "provider identity conflict")
        return "settled", existing[1]
    action, fence = ledger.wake(item, at, head=0)
    require(
        action in {"reserve", "reserved", "reconcile", "settled"}, f"reservation refused: {action}"
    )
    if action in ("reserve", "reserved"):
        ledger.transition(item, fence, at, phase="submitting")
    state, provider = ledger.db.execute(
        "SELECT state,provider FROM jobs WHERE id=?", (item.key,)
    ).fetchone()
    job = "local:" + item.key
    if state == "submitting":
        ledger.transition(item, fence, at, phase="submitted", provider=job)
    else:
        require(provider == job, "provider identity conflict")
    return action, fence


def settle(ledger: Ledger, item: Intent, fence: int, result: Record, at: str) -> None:
    prior = ledger.db.execute("select state,result from jobs where id=?", (item.key,)).fetchone()
    if prior[0] == "settled":
        require(prior[1] == digest(result), "settled receipt changed")
        return
    ledger.transition(
        item,
        fence,
        at,
        phase="settled",
        provider="local:" + item.key,
        cost=2,
        result=digest(result),
    )
