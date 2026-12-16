"""Blocking SQLite checkpoint I/O. Called only on a worker, once per snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path


class CheckpointError(ValueError):
    """Unrecognised, damaged or stale state. Never silently replace it."""


def _digest(role: str, generation: int, data: bytes) -> bytes:
    header = json.dumps([role, generation], ensure_ascii=False).encode()
    return hashlib.sha256(header + data).digest()


def _current(db: sqlite3.Connection, role: str) -> tuple[int, bytes | None]:
    # Check sizes in SQLite before materialising a damaged BLOB in Python.
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024 * 1024)
    row = db.execute(
        "SELECT generation, payload, digest FROM role_sessions WHERE role=?", (role,)
    ).fetchone()
    if row is None:
        return 0, None
    generation, payload, digest = row
    if (
        type(generation) is not int
        or generation < 1
        or type(payload) is not bytes
        or _digest(role, generation, payload) != digest
    ):
        raise CheckpointError("invalid session checkpoint")
    return generation, payload


def load(path: Path, role: str) -> tuple[int, dict | None]:
    if not path.exists():
        return 0, None
    # A hot rollback journal after a process crash requires write access.
    # mode=rw never creates a missing database.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
            # First save still in progress or interrupted before its first commit.
            if db.execute("PRAGMA schema_version").fetchone() == (0,):
                return 0, None
            raise CheckpointError("missing checkpoint schema")
        generation, data = _current(db, role)
    if data is None:
        return generation, None
    try:
        state = json.loads(data)
    except (ValueError, RecursionError):
        raise CheckpointError("invalid session data") from None
    if not isinstance(state, dict):
        raise CheckpointError("invalid session document")
    return generation, state


def save(path: Path, role: str, expected: int, state: dict) -> int:
    data = json.dumps(
        state, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS role_sessions (role TEXT PRIMARY KEY,"
            " generation INTEGER NOT NULL, payload BLOB NOT NULL, digest BLOB NOT NULL)"
        )
        generation, _ = _current(db, role)
        if generation != expected:
            raise CheckpointError("session checkpoint changed, reload before writing")
        generation += 1
        db.execute(
            "INSERT OR REPLACE INTO role_sessions VALUES (?, ?, ?, ?)",
            (role, generation, data, _digest(role, generation, data)),
        )
        if _current(db, role) != (generation, data):
            raise CheckpointError("session checkpoint verification failed")
    return generation
