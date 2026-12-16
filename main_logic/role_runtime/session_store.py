"""Blocking SQLite checkpoint I/O. Called only on a worker, once per snapshot."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing, contextmanager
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
        "SELECT role, generation, payload, digest FROM role_sessions WHERE role=?", (role,)
    ).fetchone()
    if row is None:
        return 0, None
    stored_role, generation, payload, digest = row
    if (
        stored_role != role  # A table's collation may equate distinct role IDs.
        or type(generation) is not int
        or generation < 1
        or type(payload) is not bytes
        or _digest(role, generation, payload) != digest
    ):
        raise CheckpointError("invalid session checkpoint")
    return generation, payload


@contextmanager
def _checkpoint(path: Path, *, write: bool):
    # A hot rollback journal after a process crash requires write access.
    # mode=rw never creates a missing database.
    target = path if write else path.resolve().as_uri() + "?mode=rw"
    try:
        with closing(sqlite3.connect(target, uri=not write)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='role_sessions' COLLATE NOCASE"
            ).fetchone()
            if table:
                # Read compatible existing snapshots, but only write to a
                # dedicated store. Check under the same lock as the write.
                if write and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' "
                    "AND NOT (type='table' AND name='role_sessions' COLLATE NOCASE) LIMIT 1"
                ).fetchone():
                    raise CheckpointError("checkpoint requires a dedicated database")
                # Writes use positional VALUES. Require the original order and
                # role as the sole primary key, even when the table is empty.
                layout = [
                    (name.lower(), declared.upper(), pk)
                    for _, name, declared, _, _, pk in db.execute("PRAGMA table_info(role_sessions)")
                ]
                if layout != [
                    ("role", "TEXT", 1),
                    ("generation", "INTEGER", 0),
                    ("payload", "BLOB", 0),
                    ("digest", "BLOB", 0),
                ]:
                    raise CheckpointError("incompatible checkpoint schema")
            else:
                # Only a pristine database can be an interrupted first save.
                if (
                    db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                    or db.execute("PRAGMA schema_version").fetchone() != (0,)
                ):
                    raise CheckpointError("missing checkpoint schema")
                if not write:
                    yield None
                    return
                db.execute(
                    "CREATE TABLE role_sessions (role TEXT PRIMARY KEY,"
                    " generation INTEGER NOT NULL, payload BLOB NOT NULL, digest BLOB NOT NULL)"
                )
            yield db
    except sqlite3.DatabaseError as exc:
        # Extended result codes carry SQLite's primary code in the low byte.
        # Preserve lock, I/O and other operational failures for the caller.
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_CONSTRAINT:
            raise CheckpointError("incompatible checkpoint constraints") from exc
        if code == sqlite3.SQLITE_TOOBIG:
            raise CheckpointError("checkpoint exceeds SQLite size limit") from exc
        if code not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
        raise CheckpointError("invalid checkpoint database") from exc


def load(path: Path, role: str) -> tuple[int, dict | None]:
    if not path.exists():
        return 0, None
    with _checkpoint(path, write=False) as db:
        if db is None:
            return 0, None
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
    with _checkpoint(path, write=True) as db:
        generation, _ = _current(db, role)
        if generation != expected:
            raise CheckpointError("session checkpoint changed, reload before writing")
        generation += 1
        values = (generation, data, _digest(role, generation, data))
        # Override even a table-level conflict policy. A secondary UNIQUE
        # constraint must never evict another role's checkpoint.
        if generation == 1:
            db.execute("INSERT OR ABORT INTO role_sessions VALUES (?, ?, ?, ?)", (role, *values))
        else:
            db.execute(
                "UPDATE OR ABORT role_sessions SET generation=?, payload=?, digest=? "
                "WHERE role COLLATE BINARY=? AND generation=?",
                (*values, role, expected),
            )
        if _current(db, role) != (generation, data):
            raise CheckpointError("session checkpoint verification failed")
    return generation
