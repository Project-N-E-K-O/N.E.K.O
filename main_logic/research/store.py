"""Bounded topic evidence cache, separate from memory and public knowledge."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

from .session import Brief, Finding, Source


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _key(brief: Brief, source: str | None = None) -> str:
    topic = _digest(json.dumps(asdict(brief), sort_keys=True).encode())
    return f"{topic}:{source}" if source else topic


class ResearchStore:
    def __init__(
        self,
        path: Path,
        *,
        max_records: int = 512,
        max_bytes: int = 4 * 1024 * 1024,
        max_record_bytes: int = 32 * 1024,
        ttl_seconds: float = 30 * 86400,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self.max_records = max_records
        self.max_bytes = max_bytes
        self.max_record_bytes = max_record_bytes
        self.ttl = ttl_seconds
        self.clock = clock

    @contextmanager
    def _transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1.0)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS findings (
                    name TEXT, role_id TEXT, topic TEXT, content_hash TEXT,
                    created REAL, body BLOB,
                    UNIQUE(name, role_id, topic, content_hash)
                )
            """)
            db.execute("DELETE FROM findings WHERE created <= ?", (self.clock() - self.ttl,))
            yield db

    def save(
        self, name: str, role_id: str, brief: Brief, finding: Finding, *,
        current: Callable[[], bool], source: str | None = None,
    ) -> bool:
        body = json.dumps(asdict(finding), ensure_ascii=False, sort_keys=True).encode()
        if len(body) > min(self.max_record_bytes, self.max_bytes) or not current():
            return False
        with self._transaction() as db:
            # Explicit cleanup and a late producer serialize on the same transaction.
            if not current():
                return False
            inserted = db.execute(
                "INSERT OR IGNORE INTO findings VALUES (?, ?, ?, ?, ?, ?)",
                (name, role_id, _key(brief, source), _digest(body), self.clock(), body),
            ).rowcount
            db.execute("""
                DELETE FROM findings WHERE rowid IN (
                    SELECT rowid FROM (
                        SELECT rowid, row_number() OVER newest AS rank,
                               sum(length(body)) OVER newest AS bytes
                        FROM findings WINDOW newest AS (ORDER BY created DESC, rowid DESC)
                    ) WHERE rank > ? OR bytes > ?
                )
            """, (self.max_records, self.max_bytes))
            return bool(inserted)

    def read(
        self, name: str, role_id: str, brief: Brief, *, source: str | None = None,
    ) -> Finding | None:
        if not self.path.is_file():
            return None
        # A cache-only host has no selected source. It can read the newest
        # report, including legacy rows. A selected catalog must match exactly.
        key = _key(brief, source)
        with self._transaction() as db:
            row = db.execute(
                "SELECT body, content_hash FROM findings WHERE name = ? AND role_id = ? "
                "AND (topic = ? OR topic GLOB ?) ORDER BY created DESC, rowid DESC LIMIT 1",
                (name, role_id, key, None if source else f"{key}:*"),
            ).fetchone()
        if row is None or _digest(row[0]) != row[1]:
            return None
        data = json.loads(row[0])
        if not data["summary"].strip() or not data["sources"]:
            return None
        return Finding(
            data["summary"], data["online_angle"],
            tuple(Source(**ref) for ref in data["sources"]), tuple(data["media_intent"]),
        )

    def purge(self, name: str | None = None) -> None:
        if not self.path.is_file():
            return
        with self._transaction() as db:
            if name is None:
                db.execute("DELETE FROM findings")
            else:
                db.execute("DELETE FROM findings WHERE name = ?", (name,))
