"""Portable digest of a frozen local directory, without importing the SDKs."""

from hashlib import sha256
from pathlib import Path

from .evidence import digest, require


def tree(path: Path) -> str:
    require(not path.is_symlink(), "symlink in model store")
    files = {}
    for p in sorted(path.rglob("*")):
        require(not p.is_symlink(), "symlink in model store")
        if p.is_file():
            files[p.relative_to(path).as_posix()] = sha256(p.read_bytes()).hexdigest()
    require(files, "empty model")
    return digest(files)
