"""Rehearse the single-writer transition only on private copies of a replay registry."""

from __future__ import annotations

import os
import shutil
import sqlite3
from contextlib import closing
from multiprocessing import get_context
from pathlib import Path
from typing import Any

from mle_platform.loop.evidence import Record, digest, require
from mle_platform.registry.mlflow import MLflowReleaseRegistry

from .authority import Authority
from .lab_handoff import check_stores
from .registry import ALIAS, NAME, alias, client, tree


def copy_registry(root: Path, directory: Path) -> None:
    directory.mkdir()
    path = (root / "registry.db").as_uri() + "?mode=ro&immutable=1"
    require(not (root / "registry.db-wal").exists(), "stop registry writers before rehearsal")
    with (
        closing(sqlite3.connect(path, uri=True)) as original,
        closing(sqlite3.connect(directory / "registry.db")) as dest,
    ):
        original.backup(dest)


def freeze_legacy(path: Path) -> None:
    """Fence every alias mutation on the retired copy, including an already-open writer."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN EXCLUSIVE")
        for op in ("INSERT", "UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER frozen_{op} BEFORE {op} ON registered_model_aliases
                         BEGIN SELECT RAISE(ABORT,'retired alias writer'); END""")


def verify_version(db: Any, root: Path, bundle: Record) -> None:
    check_stores(root, bundle)
    version = db.get_model_version(NAME, bundle["version"])
    prefix = "models:/"
    model_id = version.source.removeprefix(prefix)
    require(
        version.source.startswith(prefix + "m-")
        and model_id[2:].isalnum()
        and version.run_id == bundle["run_id"]
        and version.status == "READY"
        and bundle["uri"] == f"models:/{NAME}/{version.version}"
        and tree(root / "models" / "models" / model_id / "artifacts") == bundle["artifact"],
        "registry version is not the approved artifact",
    )


def _crash(active: Path, event: Record, before: bool) -> None:
    registry = client(active)
    journal = Authority(active)
    if before:
        journal.db.create_function("terminate_process", 0, lambda: os._exit(71))
        journal.db.execute("""CREATE TEMP TRIGGER crash AFTER INSERT ON release
                          BEGIN SELECT terminate_process(); END""")
    journal.commit(
        event, digest(event), registry, lambda bundle: verify_version(registry, active, bundle)
    )
    os._exit(72)


def _restart(active: Path, event: Record, before: bool) -> int:
    child = get_context("spawn").Process(target=_crash, args=(active, event, before))
    child.start()
    child.join(50)
    if child.is_alive():
        child.kill()
        child.join()
        raise TimeoutError("release rehearsal worker")
    code = child.exitcode
    require(code == (71 if before else 72), "unexpected release worker exit")
    return int(code or 0)


def deployment(db: Authority, bundle: Record, evidence: Record, stage: str) -> Record:
    """A new rehearsal decision, never a reuse of a human approval."""
    return db.proposal(
        bundle, dict(evidence, scope="local-rehearsal", stage=stage), "scripted-local-review"
    )


def inventory(root: Path, scratch: Path, state: Record, events: list[Record]) -> Record:
    """Copy and verify the source without changing any alias."""
    legacy = scratch / "legacy"
    active = scratch / "destination"
    first, second = state["bundles"]
    copy_registry(root, legacy)
    copy_registry(root, active)
    for name in ("models", "bento"):
        shutil.copytree(root / name, active / name, symlinks=True)
    old = client(legacy)
    current = alias(old)
    require(current == first["version"], "unexpected legacy alias")
    for bundle in (first, second):
        verify_version(old, active, bundle)
    matches = [
        r["epoch"] for r in events if r["version"] == current and r["artifact"] == first["artifact"]
    ]
    require(matches == [1, 3], "expected a historical return to baseline")
    return dict(
        alias=current,
        bootstrap=digest(first),
        challenger=digest(second),
        selected_epoch=1,
        matching_historical_epochs=matches,
    )


def migrate(
    scratch: Path, state: Record, events: list[Record], dry: Record
) -> tuple[Record, Record]:
    """Retire the old alias adapter and replay activation with a private destination."""
    legacy = scratch / "legacy"
    active = scratch / "destination"
    first, second = state["bundles"]
    old = client(legacy)
    current = alias(old)
    require(
        current == dry["alias"] == first["version"]
        and digest(first) == dry["bootstrap"]
        and digest(second) == dry["challenger"]
        and dry["selected_epoch"] == 1,
        "inventory changed",
    )
    writer = MLflowReleaseRegistry(tracking_uri=f"sqlite:///{legacy}/registry.db")
    require(
        writer.model_version(model_name=NAME, alias=ALIAS) == int(first["version"]),
        "legacy mismatch",
    )
    writer.set_alias(model_name=NAME, alias=ALIAS, model_version=int(first["version"]))
    freeze_legacy(legacy / "registry.db")
    try:
        writer.set_alias(model_name=NAME, alias=ALIAS, model_version=int(second["version"]))
    except Exception as error:
        if "retired alias writer" not in str(error):
            raise
    else:
        raise RuntimeError("legacy writer was not frozen")
    require(alias(old) == current, "retired alias moved")
    registry = client(active)
    require(alias(registry) == current, "destination changed during freeze")
    # An independent private destination starts empty. No serving pointer is removed.
    registry.delete_registered_model_alias(NAME, ALIAS)
    with closing(Authority(active)) as db:
        bootstrap = deployment(db, first, events[0]["evidence"], "bootstrap")
        db.commit(
            bootstrap, digest(bootstrap), registry, lambda b: verify_version(registry, active, b)
        )
        db.reconcile(registry)
        pending = deployment(db, second, events[1]["evidence"], "canary")
        stale = deployment(db, second, events[1]["evidence"], "obsolete")
        pre = _restart(active, pending, True)
        require(len(db.history()) == 1 and alias(registry) == current, "partial commit")
        post = _restart(active, pending, False)
        history = db.history()
        require(
            len(history) == 2 and not history[-1]["mirror"] and alias(registry) == current,
            "missing outbox",
        )
        require(
            db.commit(
                pending, digest(pending), registry, lambda b: verify_version(registry, active, b)
            )
            == 2,
            "retry was not idempotent",
        )

        def lost() -> None:
            raise TimeoutError("injected lost response")

        try:
            db.reconcile(registry, after_write=lost)
        except TimeoutError as error:
            require(str(error) == "injected lost response", "unplanned timeout")
        else:
            raise RuntimeError("missing alias fault")
        require(
            alias(registry) == second["version"] and not db.history()[-1]["mirror"],
            "ambiguous outcome",
        )
        # A repeated write while reconciling would fail this negative control.
        db.reconcile(registry, after_write=lost)
        require(db.history()[-1]["mirror"] and alias(old) == current, "unconfirmed cutover")
    return dict(
        dry_run=digest(dry),
        retired_writer="denied",
        process_exits=[pre, post],
        idempotent_epoch=2,
        ambiguous_ack="confirmed by readback",
        old_alias=current,
        destination_alias=alias(registry),
    ), stale


def recover(active: Path, baseline: Record, evidence: Record, stale: Record, stop: str) -> Record:
    registry = client(active)
    with closing(Authority(active)) as db:
        event = deployment(
            db, baseline, dict(evidence, incident="canary stopped", stop=stop), "fallback"
        )
        require(
            db.commit(event, digest(event), registry, lambda b: verify_version(registry, active, b))
            == 3,
            "fallback generation",
        )
        db.reconcile(registry)
        try:
            db.commit(stale, digest(stale), registry, lambda b: verify_version(registry, active, b))
        except ValueError as exc:
            if str(exc) != "stale parent":
                raise
        else:
            raise RuntimeError("stale proposal activated")
        require(
            len(db.history()) == 3 and alias(registry) == baseline["version"], "failed to revert"
        )
        remedies = db.db.execute("SELECT COUNT(*) FROM remedy").fetchone()[0]
        return dict(
            stop=stop,
            generation=3,
            restored_alias=alias(registry),
            stale_parent="denied",
            remedies=remedies,
            approval=digest(event),
        )
