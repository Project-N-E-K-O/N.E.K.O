# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Lightweight SQLite audit ledger for self-settings changes and rollbacks.

All synchronous SQLite operations execute inside ``asyncio.to_thread`` to keep
the shared FastAPI event loop non-blocking.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from utils.config_manager import get_config_manager
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

LEDGER_FILENAME = "self_settings_ledger.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS setting_changes (
    change_id TEXT PRIMARY KEY,
    lanlan_name TEXT NOT NULL,
    setting_key TEXT NOT NULL,
    target_scope TEXT NOT NULL,
    risk TEXT NOT NULL,
    via TEXT NOT NULL,
    old_value_json TEXT NOT NULL,
    new_value_json TEXT NOT NULL,
    restarts_session INTEGER NOT NULL DEFAULT 0,
    clears_recent_history INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'applied',
    reverted_by_change_id TEXT,
    metadata_json TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_setting_changes_created_at
    ON setting_changes (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_setting_changes_lanlan_status
    ON setting_changes (lanlan_name, status, created_at DESC);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    raw_meta = row["metadata_json"] if "metadata_json" in row.keys() else None
    metadata: dict[str, Any] | None = None
    if raw_meta:
        try:
            parsed_meta = json.loads(raw_meta)
            metadata = parsed_meta if isinstance(parsed_meta, dict) else {}
        except (ValueError, TypeError) as exc:
            logger.warning(
                "self_settings ledger corrupt metadata_json for change %s: %s",
                row["change_id"],
                exc,
            )
            metadata = {}
    return {
        "change_id": row["change_id"],
        "lanlan_name": row["lanlan_name"],
        "setting_key": row["setting_key"],
        "target_scope": row["target_scope"],
        "risk": row["risk"],
        "via": row["via"],
        "old_value": json.loads(row["old_value_json"]),
        "new_value": json.loads(row["new_value_json"]),
        "restarts_session": bool(row["restarts_session"]),
        "clears_recent_history": bool(row["clears_recent_history"]),
        "status": row["status"],
        "reverted_by_change_id": row["reverted_by_change_id"],
        "metadata": metadata,
        "created_at": row["created_at"],
    }


def default_ledger_path(config_manager: Any = None) -> Path:
    """Resolve the default SQLite ledger path under ``ConfigManager.app_docs_dir``."""
    cm = config_manager if config_manager is not None else get_config_manager()
    return Path(cm.app_docs_dir) / LEDGER_FILENAME


class SelfSettingsLedger:
    """Persistent WAL-mode SQLite ledger storing applied and reverted setting changes."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._explicit_path = Path(db_path) if db_path is not None else None
        self._init_lock = threading.Lock()
        self._initialized_paths: set[str] = set()

    def resolve_db_path(self) -> Path:
        """Resolve the ledger SQLite file path lazily so test isolation redirects take effect."""
        if self._explicit_path is not None:
            return self._explicit_path
        return default_ledger_path()

    def _connect_sync(self) -> sqlite3.Connection:
        path = self.resolve_db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=5.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            key = str(path.resolve())
            if key not in self._initialized_paths:
                with self._init_lock:
                    if key not in self._initialized_paths:
                        conn.executescript(_SCHEMA_SQL)
                        cols = {r["name"] for r in conn.execute("PRAGMA table_info(setting_changes)").fetchall()}
                        if "metadata_json" not in cols:
                            try:
                                conn.execute("ALTER TABLE setting_changes ADD COLUMN metadata_json TEXT")
                            except sqlite3.OperationalError as exc:
                                if "duplicate column name" not in str(exc).lower():
                                    raise
                        conn.commit()
                        self._initialized_paths.add(key)
        except BaseException:
            conn.close()
            raise
        return conn

    def _record_change_sync(
        self,
        *,
        lanlan_name: str,
        setting_key: str,
        target_scope: str,
        risk: str,
        via: str,
        old_value: Any,
        new_value: Any,
        restarts_session: bool,
        clears_recent_history: bool,
        status: str,
        change_id: str | None,
        reverts_change_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        cid = change_id or f"sc-{uuid.uuid4().hex[:12]}"
        created_at = _utc_now_iso()
        old_json = json.dumps(old_value, ensure_ascii=False, sort_keys=True)
        new_json = json.dumps(new_value, ensure_ascii=False, sort_keys=True)
        meta_json = (
            json.dumps(metadata, ensure_ascii=False, sort_keys=True)
            if metadata is not None
            else None
        )
        with closing(self._connect_sync()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO setting_changes (
                        change_id, lanlan_name, setting_key, target_scope, risk, via,
                        old_value_json, new_value_json, restarts_session, clears_recent_history,
                        status, reverted_by_change_id, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        cid,
                        lanlan_name or "",
                        setting_key,
                        target_scope,
                        risk,
                        via,
                        old_json,
                        new_json,
                        1 if restarts_session else 0,
                        1 if clears_recent_history else 0,
                        status,
                        meta_json,
                        created_at,
                    ),
                )
                if reverts_change_id:
                    cursor = conn.execute(
                        """
                        UPDATE setting_changes
                        SET status = 'reverted', reverted_by_change_id = ?
                        WHERE change_id = ? AND status = 'applied'
                        """,
                        (cid, reverts_change_id),
                    )
                    if cursor.rowcount == 0:
                        conn.rollback()
                        raise RuntimeError("revert_target_not_applied")
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            row = conn.execute(
                "SELECT * FROM setting_changes WHERE change_id = ?",
                (cid,),
            ).fetchone()
            assert row is not None
            return _row_to_dict(row)

    async def record_change(
        self,
        *,
        lanlan_name: str,
        setting_key: str,
        target_scope: str,
        risk: str,
        via: str,
        old_value: Any,
        new_value: Any,
        restarts_session: bool = False,
        clears_recent_history: bool = False,
        status: str = "applied",
        change_id: str | None = None,
        reverts_change_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Insert a setting change record (and optionally mark a target reverted) atomically off the event loop."""
        return await asyncio.to_thread(
            self._record_change_sync,
            lanlan_name=lanlan_name,
            setting_key=setting_key,
            target_scope=target_scope,
            risk=risk,
            via=via,
            old_value=old_value,
            new_value=new_value,
            restarts_session=restarts_session,
            clears_recent_history=clears_recent_history,
            status=status,
            change_id=change_id,
            reverts_change_id=reverts_change_id,
            metadata=metadata,
        )

    def _get_change_sync(self, change_id: str) -> dict[str, Any] | None:
        with closing(self._connect_sync()) as conn:
            row = conn.execute(
                "SELECT * FROM setting_changes WHERE change_id = ?",
                (change_id,),
            ).fetchone()
            return _row_to_dict(row) if row is not None else None

    async def get_change(self, change_id: str) -> dict[str, Any] | None:
        """Fetch a single ledger entry by ``change_id``."""
        return await asyncio.to_thread(self._get_change_sync, change_id)

    def _list_changes_sync(
        self,
        *,
        limit: int,
        lanlan_name: str | None,
        status: str | None,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if lanlan_name:
            clauses.append("lanlan_name = ?")
            params.append(lanlan_name)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM setting_changes {where_sql} "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?"
        )
        params.append(safe_limit)
        with closing(self._connect_sync()) as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_row_to_dict(row) for row in rows]

    async def list_changes(
        self,
        *,
        limit: int = 50,
        lanlan_name: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        """List recent setting change records newest-first."""
        return await asyncio.to_thread(
            self._list_changes_sync,
            limit=limit,
            lanlan_name=lanlan_name,
            status=status,
        )

    def _latest_revertible_sync(
        self,
        *,
        lanlan_name: str | None,
        setting_key: str | None,
    ) -> dict[str, Any] | None:
        clauses = ["status = 'applied'", "via != 'rollback'"]
        params: list[Any] = []
        if lanlan_name:
            clauses.append("(lanlan_name = ? OR target_scope IN ('global', 'user'))")
            params.append(lanlan_name)
        if setting_key:
            clauses.append("setting_key = ?")
            params.append(setting_key)
        sql = (
            f"SELECT * FROM setting_changes WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1"
        )
        with closing(self._connect_sync()) as conn:
            row = conn.execute(sql, params).fetchone()
            return _row_to_dict(row) if row is not None else None

    async def latest_revertible_change(
        self,
        *,
        lanlan_name: str | None = None,
        setting_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the most recent non-reverted change matching optional filters."""
        return await asyncio.to_thread(
            self._latest_revertible_sync,
            lanlan_name=lanlan_name,
            setting_key=setting_key,
        )

    def _latest_recent_applied_change_sync(
        self,
        *,
        lanlan_name: str,
        setting_key: str,
        within_seconds: float,
        include_rollbacks: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        if not setting_key or within_seconds <= 0:
            return None
        anchor = float(now_ts) if now_ts is not None else datetime.now(timezone.utc).timestamp()
        upper_dt = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=anchor)
        cutoff_dt = upper_dt - timedelta(seconds=float(within_seconds))
        upper = upper_dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
        cutoff = cutoff_dt.isoformat(timespec="microseconds").replace("+00:00", "Z")
        clauses = ["status = 'applied'", "setting_key = ?", "created_at >= ?", "created_at <= ?"]
        params: list[Any] = [setting_key, cutoff, upper]
        if not include_rollbacks:
            clauses.append("via != 'rollback'")
        if lanlan_name:
            clauses.append("(lanlan_name = ? OR target_scope IN ('global', 'user'))")
            params.append(lanlan_name)
        sql = (
            f"SELECT * FROM setting_changes WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1"
        )
        with closing(self._connect_sync()) as conn:
            row = conn.execute(sql, params).fetchone()
            return _row_to_dict(row) if row is not None else None

    async def latest_recent_applied_change(
        self,
        lanlan_name: str,
        setting_key: str,
        *,
        within_seconds: float,
        include_rollbacks: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """Return the newest applied ledger row for ``setting_key`` within ``within_seconds``."""
        return await asyncio.to_thread(
            self._latest_recent_applied_change_sync,
            lanlan_name=lanlan_name,
            setting_key=setting_key,
            within_seconds=within_seconds,
            include_rollbacks=include_rollbacks,
            now_ts=now_ts,
        )

    def _has_recent_applied_change_sync(
        self,
        *,
        lanlan_name: str,
        setting_key: str,
        within_seconds: float,
    ) -> bool:
        return (
            self._latest_recent_applied_change_sync(
                lanlan_name=lanlan_name,
                setting_key=setting_key,
                within_seconds=within_seconds,
                include_rollbacks=True,
            )
            is not None
        )

    async def has_recent_applied_change(
        self,
        lanlan_name: str,
        setting_key: str,
        *,
        within_seconds: float,
    ) -> bool:
        """Return whether ``setting_key`` has an applied change (including rollbacks) within ``within_seconds``."""
        return await asyncio.to_thread(
            self._has_recent_applied_change_sync,
            lanlan_name=lanlan_name,
            setting_key=setting_key,
            within_seconds=within_seconds,
        )

    def _mark_reverted_sync(self, change_id: str, reverted_by_change_id: str) -> bool:
        with closing(self._connect_sync()) as conn:
            cursor = conn.execute(
                """
                UPDATE setting_changes
                SET status = 'reverted', reverted_by_change_id = ?
                WHERE change_id = ? AND status = 'applied'
                """,
                (reverted_by_change_id, change_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def mark_reverted(self, change_id: str, reverted_by_change_id: str) -> bool:
        """Mark an applied change as reverted by ``reverted_by_change_id``."""
        return await asyncio.to_thread(
            self._mark_reverted_sync,
            change_id,
            reverted_by_change_id,
        )


_default_ledger: SelfSettingsLedger | None = None


def get_default_ledger() -> SelfSettingsLedger:
    """Return the process-wide default ledger instance."""
    global _default_ledger
    if _default_ledger is None:
        _default_ledger = SelfSettingsLedger()
    return _default_ledger


def set_default_ledger(ledger: SelfSettingsLedger | None) -> None:
    """Override the default ledger instance (primarily for tests)."""
    global _default_ledger
    _default_ledger = ledger
