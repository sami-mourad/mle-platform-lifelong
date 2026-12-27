"""Atomic file-system authority for the active immutable release manifest."""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

from mle_platform.contracts.synthaml import ModelReleaseManifest


@contextmanager
def _directory(name: str | Path, parent: int | None = None) -> Iterator[int]:
    """Pin the directory so a replaced history path cannot redirect later operations."""
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ValueError("invalid release directory") from exc
        raise
    try:
        yield fd
    finally:
        os.close(fd)


def _read(directory: int, name: str) -> bytes:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("invalid release file symlink") from exc
        raise
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("expected a regular release file")
        return stream.read()


@contextmanager
def _stage(directory: int, payload: bytes) -> Iterator[str]:
    """Give each publisher its own complete file on the destination filesystem."""
    name = f".release-{secrets.token_hex(16)}.tmp"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    fd = os.open(name, flags, 0o666, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(fd)
        yield name
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=directory)


class AtomicReleaseManifestRepository:
    """Local POSIX repository under a trusted root.

    History is create-only. Concurrent publications of different releases use
    last-replacement-wins semantics for the pointer. The registry is separate.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.history = self.root / "history"
        self.active = self.root / "active_release.json"
        self.root.mkdir(parents=True, exist_ok=True)
        self.history.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _digest(payload: bytes) -> str:
        return hashlib.sha256(payload).hexdigest()

    def _release_path(self, release_id: str) -> Path:
        if not release_id or Path(release_id).name != release_id:
            raise ValueError("release_id must be a safe filename component")
        return self.history / f"{release_id}.json"

    @staticmethod
    def _check_existing(history: int, name: str, payload: bytes) -> None:
        if _read(history, name) != payload:
            raise ValueError("release_id already exists with different content")

    def preflight(self, manifest: ModelReleaseManifest) -> bytes:
        # Frozen Pydantic models can still contain mutable metrics or unchecked copies.
        checked = ModelReleaseManifest.model_validate(manifest.model_dump(mode="python"))
        payload = checked.model_dump_json(indent=2).encode("utf-8")
        if ModelReleaseManifest.model_validate_json(payload) != checked:
            raise ValueError("release metadata changed during serialization")
        path = self._release_path(checked.release_id)
        with (
            _directory(self.root) as root,
            _directory(self.history.name, root) as history,
            suppress(FileNotFoundError),
        ):
            self._check_existing(history, path.name, payload)
        return payload

    @contextmanager
    def writer(self) -> Iterator[None]:
        """Exclude other controllers and standalone fixture writers."""
        with _directory(self.root) as root:
            fcntl.flock(root, fcntl.LOCK_EX)
            yield

    @property
    def pending(self) -> Path:
        return self.root / "alias_transition.json"

    def bind_registry(self, model: str, alias: str) -> None:
        """Permanently distinguish a managed root from a standalone fixture."""
        payload = json.dumps([model, alias]).encode()
        with _directory(self.root) as root, _stage(root, payload) as staged:
            try:
                os.link(
                    staged, "registry.json", src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False
                )
            except FileExistsError:
                if _read(root, "registry.json") != payload:
                    raise RuntimeError("different managed registry scope") from None
            os.fsync(root)

    def confirm(self, manifest: ModelReleaseManifest) -> None:
        """Grant rollback eligibility only to a verified committed pointer."""
        checksum = self._digest(self.preflight(manifest))
        key = f"confirmed-{checksum}"
        payload = manifest.release_id.encode()
        with _directory(self.root) as root, _stage(root, payload) as staged:
            try:
                os.link(staged, key, src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False)
            except FileExistsError:
                if _read(root, key) != payload:
                    raise RuntimeError("invalid release confirmation") from None
            os.fsync(root)

    def confirmed(self, release_id: str) -> ModelReleaseManifest:
        manifest = self.load_release(release_id)
        key = "confirmed-" + self._digest(self.preflight(manifest))
        with _directory(self.root) as root:
            try:
                if _read(root, key) != release_id.encode():
                    raise RuntimeError("invalid release confirmation") from None
            except FileNotFoundError as exc:
                raise ValueError("release was never confirmed") from exc
        return manifest

    def begin_transition(self, payload: bytes) -> None:
        with _directory(self.root) as root, _stage(root, payload) as staged:
            os.link(
                staged, self.pending.name, src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False
            )
            os.fsync(root)

    def transition(self) -> bytes | None:
        with _directory(self.root) as root:
            try:
                return _read(root, self.pending.name)
            except FileNotFoundError:
                return None

    def finish_transition(self) -> None:
        with _directory(self.root) as root:
            os.unlink(self.pending.name, dir_fd=root)
            os.fsync(root)

    def publish(self, manifest: ModelReleaseManifest) -> Path:
        """For standalone fixtures without a registry. Never bypass pending recovery."""
        # Unmanaged writers race at the create-only link and atomic replacement.
        # Sharing the lock preserves that contract while excluding controllers.
        with _directory(self.root) as root:
            fcntl.flock(root, fcntl.LOCK_SH)
            if self.transition() is not None:
                raise RuntimeError("alias recovery required")
            if os.path.lexists(self.root / "registry.json"):
                raise RuntimeError("managed release requires the controller")
            return self._publish_locked(manifest)

    def _publish_locked(self, manifest: ModelReleaseManifest) -> Path:
        payload = self.preflight(manifest)
        release_id = json.loads(payload)["release_id"]
        immutable = self._release_path(release_id)
        with _directory(self.root) as root, _directory(self.history.name, root) as history:
            with _stage(history, payload) as staged:
                try:
                    # Preflight is advisory. Only the link decides ownership of the ID.
                    os.link(
                        staged,
                        immutable.name,
                        src_dir_fd=history,
                        dst_dir_fd=history,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    self._check_existing(history, immutable.name, payload)
            os.fsync(history)
            pointer = {
                "release_id": release_id,
                "manifest_path": str(immutable.relative_to(self.root)),
                "manifest_sha256": self._digest(payload),
                "published_timestamp": datetime.now(UTC).isoformat(),
            }
            with _stage(root, json.dumps(pointer, indent=2).encode()) as staged:
                os.replace(staged, self.active.name, src_dir_fd=root, dst_dir_fd=root)
            os.fsync(root)
        return self.active

    def load_active(self) -> ModelReleaseManifest:
        with _directory(self.root) as root:
            try:
                fcntl.flock(root, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("publication in progress") from exc
            if self.transition() is not None:
                raise RuntimeError("alias recovery required")
            return self._read_pointer()

    def _read_pointer(self) -> ModelReleaseManifest:
        with _directory(self.root) as root:
            try:
                pointer = json.loads(_read(root, self.active.name))
            except FileNotFoundError as exc:
                raise FileNotFoundError("no active release manifest has been published") from exc
            stored = Path(pointer["manifest_path"])
            path = self._release_path(pointer["release_id"])
            if stored != path.relative_to(self.root):
                raise ValueError("invalid active release history path")
            with _directory(self.history.name, root) as history:
                payload = _read(history, path.name)
        if self._digest(payload) != pointer["manifest_sha256"]:
            raise ValueError("active release manifest checksum mismatch")
        manifest = ModelReleaseManifest.model_validate_json(payload)
        if manifest.release_id != pointer["release_id"]:
            raise ValueError("active pointer release_id does not match manifest")
        return manifest

    def load_release(self, release_id: str) -> ModelReleaseManifest:
        path = self._release_path(release_id)
        with _directory(self.root) as root, _directory(self.history.name, root) as history:
            try:
                payload = _read(history, path.name)
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"unknown release_id: {release_id}") from exc
        manifest = ModelReleaseManifest.model_validate_json(payload)
        if manifest.release_id != release_id:
            raise ValueError("history release_id mismatch")
        return manifest
