"""Trusted local version store. SQLite serializes conditional writes across processes."""

from __future__ import annotations

import sqlite3
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from .evidence import digest, require


class Storage(Protocol):
    def put(self, key: str, payload: bytes, *, expected: str | None = None) -> str: ...
    def read(self, key: str, version: str) -> bytes: ...
    def inventory(self) -> list[tuple[str, str]]: ...


class LocalStore:
    """Create by default. To append another version, supply the latest version token."""

    def __init__(self, path: Path, *, domain: str) -> None:
        require(domain.strip(), "domain required")
        self.domain = domain
        self.db = sqlite3.connect(path)
        self.db.execute("""CREATE TABLE IF NOT EXISTS objects(
            seq INTEGER PRIMARY KEY, domain TEXT, name TEXT, version TEXT UNIQUE,
            previous TEXT, payload BLOB)""")

    def close(self) -> None:
        self.db.close()

    def _version(self, key: str, previous: str | None, payload: bytes) -> str:
        return digest([self.domain, key, previous, sha256(payload).hexdigest()])

    def put(self, key: str, payload: bytes, *, expected: str | None = None) -> str:
        require(key.strip() and isinstance(payload, bytes), "invalid object")
        version = self._version(key, expected, payload)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute(
                "SELECT version FROM objects WHERE domain=? AND name=? ORDER BY seq DESC LIMIT 1",
                (self.domain, key),
            ).fetchone()
            require((row[0] if row else None) == expected, "precondition failed")
            self.db.execute(
                "INSERT INTO objects(domain,name,version,previous,payload) VALUES (?,?,?,?,?)",
                (self.domain, key, version, expected, payload),
            )
        return version

    def read(self, key: str, version: str) -> bytes:
        row = self.db.execute(
            "SELECT previous,payload FROM objects WHERE domain=? AND name=? AND version=?",
            (self.domain, key, version),
        ).fetchone()
        require(row and self._version(key, row[0], row[1]) == version, "missing or damaged object")
        return bytes(row[1])

    def inventory(self) -> list[tuple[str, str]]:
        return list(
            self.db.execute(
                "SELECT name,version FROM objects WHERE domain=? ORDER BY seq", (self.domain,)
            )
        )
