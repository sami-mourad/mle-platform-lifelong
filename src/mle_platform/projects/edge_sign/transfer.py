"""Import one sealed local candidate. Neither training nor alias mutation is allowed here."""

from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any

from mle_platform.loop.evidence import Record, digest, require
from mle_platform.loop.files import tree
from mle_platform.orchestration.cycles import read, write

from .registry import NAME, alias


def local(root: Path, path: Path) -> Path:
    """Reject symlinked components before inspecting or accepting a local model."""
    require(
        path.is_relative_to(root) and path.resolve() == path and ".." not in path.parts,
        "nonlocal or redirected model path",
    )
    return path


def _publish(source: Path, destination: Path, expected: str) -> None:
    require(tree(source) == expected, "staged model changed")
    if not destination.exists():
        destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as parent:
            pending = Path(parent) / "model"
            shutil.copytree(source, pending, symlinks=True)
            require(tree(pending) == expected, "model changed during transfer")
            pending.rename(destination)
    require(tree(destination) == expected, "different destination model")


def _staged(home: Path, entry: Record, revision: Record) -> tuple[Record, Path]:
    key = entry["intent"]
    require(re.fullmatch("[0-9a-f]{64}", key), "invalid candidate intent")
    folder = local(home, home / "candidates" / key)
    seal = read(local(home, folder / "staged.json"))
    require(re.fullmatch("attempt-[0-9a-f]{16}", seal["attempt"]), "invalid attempt")
    root = local(home, folder / seal["attempt"])
    result = read(local(home, root / "candidate.json"))
    require(
        digest(result) == seal["result"] == entry["receipt"]
        and result["alias"] is None
        and result["revision"] == revision == read(local(home, root / "requested.json")),
        "broken candidate receipt",
    )
    bundle = result["bundle"]
    require(
        bundle["role"] == "challenger"
        and bundle["training"] == revision["training"]
        and bundle["version"] == "1"
        and bundle["uri"] == f"models:/{NAME}/1"
        and re.fullmatch(NAME + ":[a-z0-9]+", bundle["tag"]),
        "unexpected staging identity",
    )
    dbpath = local(home, root / "registry.db")
    with closing(sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True)) as db:
        versions = db.execute(
            "SELECT name,version,source,run_id,status FROM model_versions"
        ).fetchall()
        require(
            not db.execute("SELECT 1 FROM registered_model_aliases").fetchone()
            and len(versions) == 1,
            "staging registry is not isolated",
        )
    name, version, uri, run, status = versions[0]
    require(
        (name, version, run, status) == (NAME, 1, bundle["run_id"], "READY")
        and re.fullmatch("models:/m-[0-9a-f]{32}", uri),
        "staged registry changed",
    )
    artifact = local(home, root / "models" / "models" / uri.split("/")[-1] / "artifacts")
    source = local(home, root / "bento" / "models" / NAME / bundle["tag"].split(":")[1])
    require(
        tree(artifact) == tree(source / "mlflow_model") == bundle["artifact"]
        and tree(source) == bundle["store"],
        "staged artifact mismatch",
    )
    return bundle, source


def registry_copy(out: Path, registry: Any, bundle: Record) -> None:
    """Check the destination registry and its local bytes independently of BentoML."""
    mv = registry.get_model_version(NAME, bundle["version"])
    require(mv.status == "READY", "unavailable registry version")
    if "transfer" in bundle:
        key = bundle["transfer"]
        require(re.fullmatch("[0-9a-f]{64}", key), "invalid transfer")
        path = out / "transfers" / key / "payload"
        require(
            mv.tags.get("lifelong.transfer") == key
            and mv.source == str(path)
            and mv.tags.get("lifelong.source_run") == bundle["run_id"],
            "registry transfer mismatch",
        )
    else:
        require(
            mv.run_id == bundle["run_id"] and re.fullmatch("models:/m-[0-9a-f]{32}", mv.source),
            "unexpected local model",
        )
        path = out / "models" / "models" / mv.source.split("/")[-1] / "artifacts"
    require(tree(local(out, path)) == bundle["artifact"], "registry artifact mismatch")


def transfer(
    out: Path, home: Path, registry: Any, entry: Record, revision: Record, incumbent: Record
) -> Record:
    """Use a single local writer and a stable transfer tag to recover a lost create response."""
    staged, source = _staged(home, entry, revision)
    require(
        staged["contract"] == incumbent["contract"] and staged["artifact"] != incumbent["artifact"],
        "same or incompatible model",
    )
    require(alias(registry) == incumbent["version"], "registry divergence")
    key = digest([NAME, entry["intent"], entry["receipt"]])
    directory = local(out, out / "transfers" / key)
    payload = local(out, directory / "payload")
    tag = staged["tag"].split(":")[1]
    store = local(out, out / "bento" / "models" / NAME / tag)
    _publish(source / "mlflow_model", payload, staged["artifact"])
    _publish(source, store, staged["store"])
    marker = local(out, directory / "registered.json")
    if marker.exists():
        version = read(marker)["version"]
    else:
        found: list[Any] = []
        token = None
        while True:
            page = registry.search_model_versions(f"name = '{NAME}'", page_token=token)
            found.extend(
                x
                for x in page
                if x.tags.get("lifelong.transfer") == key or x.source == str(payload)
            )
            token = page.token
            if not token:
                break
        require(len(found) <= 1, "ambiguous transfer")
        mv = (
            found[0]
            if found
            else registry.create_model_version(
                NAME,
                str(payload),
                tags={"lifelong.transfer": key, "lifelong.source_run": staged["run_id"]},
            )
        )
        version = str(mv.version)
    require(
        re.fullmatch("[1-9][0-9]*", version) and version != incumbent["version"],
        "invalid target version",
    )
    bundle = dict(
        staged,
        version=version,
        uri=f"models:/{NAME}/{version}",
        transfer=key,
        origin=digest(staged),
    )
    registry_copy(out, registry, bundle)
    require(alias(registry) == incumbent["version"], "import changed champion")
    if not marker.exists():
        write(marker, dict(version=version, bundle=digest(bundle)))
    require(read(marker) == dict(version=version, bundle=digest(bundle)), "changed transfer")
    return bundle
