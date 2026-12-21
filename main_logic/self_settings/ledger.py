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
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from utils.config_manager import get_config_manager
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

LEDGER_FILENAME = "self_settings_ledger.db"

STATUS_APPLIED = "applied"
STATUS_REVERTED = "reverted"
# Internal states: a row is written as ``in_progress`` before the setting itself is
# written, and promoted to ``applied`` afterwards. Startup reconciliation settles rows
# a crash left behind; ``abandoned`` marks ones whose outcome cannot be determined.
# Neither is ever shown by the console history or offered to undo.
STATUS_IN_PROGRESS = "in_progress"
STATUS_ABANDONED = "abandoned"
PUBLIC_STATUSES = (STATUS_APPLIED, STATUS_REVERTED)

_UNSET: Any = object()

# Identifies this process in rows it writes, so that background reconciliation never
# touches a change this very process is still in the middle of.
_PROCESS_OWNER_ID = f"pid-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def get_process_owner_id() -> str:
    """Return the token stamped on every ledger row this process begins."""
    return _PROCESS_OWNER_ID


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
    created_at TEXT NOT NULL,
    reverts_change_id TEXT,
    pending_recent_clear INTEGER NOT NULL DEFAULT 0,
    owner_id TEXT,
    applied_at TEXT,
    recent_baseline_sha256 TEXT
);
CREATE INDEX IF NOT EXISTS idx_setting_changes_created_at
    ON setting_changes (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_setting_changes_lanlan_status
    ON setting_changes (lanlan_name, status, created_at DESC);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


# Columns added after the first release: older ledger files get them on first open.
_MIGRATED_COLUMNS: tuple[tuple[str, str], ...] = (
    ("metadata_json", "TEXT"),
    ("reverts_change_id", "TEXT"),
    ("pending_recent_clear", "INTEGER NOT NULL DEFAULT 0"),
    ("owner_id", "TEXT"),
    ("applied_at", "TEXT"),
    ("recent_baseline_sha256", "TEXT"),
)

# Partial index: only the rare rows that still need reconciliation are indexed, so the
# startup probe is a single index lookup however long the history is.
_PENDING_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_setting_changes_pending_reconcile "
    "ON setting_changes (created_at ASC) "
    "WHERE status = 'in_progress' OR pending_recent_clear = 1"
)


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


def _row_to_reconcile_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Return the public row plus the bookkeeping columns startup reconciliation needs."""
    data = _row_to_dict(row)
    data["reverts_change_id"] = row["reverts_change_id"]
    data["pending_recent_clear"] = bool(row["pending_recent_clear"])
    data["owner_id"] = row["owner_id"]
    data["applied_at"] = row["applied_at"]
    data["recent_baseline_sha256"] = row["recent_baseline_sha256"]
    return data


def _dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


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
                        for col_name, col_decl in _MIGRATED_COLUMNS:
                            if col_name in cols:
                                continue
                            try:
                                conn.execute(f"ALTER TABLE setting_changes ADD COLUMN {col_name} {col_decl}")
                            except sqlite3.OperationalError as exc:
                                if "duplicate column name" not in str(exc).lower():
                                    raise
                        conn.execute(_PENDING_INDEX_SQL)
                        conn.commit()
                        self._initialized_paths.add(key)
        except BaseException:
            conn.close()
            raise
        return conn

    def _record_change_sync(
        self,
        *,
        character_name: str,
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
                        status, reverted_by_change_id, metadata_json, created_at, applied_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
                    """,
                    (
                        cid,
                        character_name or "",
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
                        created_at if status == STATUS_APPLIED else None,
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
        character_name: str,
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
            character_name=character_name,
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

    # ------------------------------------------------------------------
    # Two-phase lifecycle: begin (in_progress) -> setting written -> finalize (applied)
    # ------------------------------------------------------------------

    def _begin_change_sync(
        self,
        *,
        character_name: str,
        setting_key: str,
        target_scope: str,
        risk: str,
        via: str,
        old_value: Any,
        new_value: Any,
        restarts_session: bool,
        clears_recent_history: bool,
        change_id: str | None,
        reverts_change_id: str | None,
        metadata: dict[str, Any] | None,
        pending_recent_clear: bool,
        owner_id: str | None,
        recent_baseline_sha256: str | None,
    ) -> dict[str, Any]:
        cid = change_id or f"sc-{uuid.uuid4().hex[:12]}"
        with closing(self._connect_sync()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if reverts_change_id:
                    target = conn.execute(
                        "SELECT status FROM setting_changes WHERE change_id = ?",
                        (reverts_change_id,),
                    ).fetchone()
                    competing = conn.execute(
                        "SELECT 1 FROM setting_changes "
                        "WHERE reverts_change_id = ? AND status = 'in_progress' LIMIT 1",
                        (reverts_change_id,),
                    ).fetchone()
                    if target is None or target["status"] != STATUS_APPLIED or competing is not None:
                        raise RuntimeError("revert_target_not_applied")
                conn.execute(
                    """
                    INSERT INTO setting_changes (
                        change_id, lanlan_name, setting_key, target_scope, risk, via,
                        old_value_json, new_value_json, restarts_session, clears_recent_history,
                        status, reverted_by_change_id, metadata_json, created_at,
                        reverts_change_id, pending_recent_clear, owner_id, applied_at,
                        recent_baseline_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'in_progress', NULL, ?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        cid,
                        character_name or "",
                        setting_key,
                        target_scope,
                        risk,
                        via,
                        _dump_json(old_value),
                        _dump_json(new_value),
                        1 if restarts_session else 0,
                        1 if clears_recent_history else 0,
                        _dump_json(metadata) if metadata is not None else None,
                        _utc_now_iso(),
                        reverts_change_id or None,
                        1 if pending_recent_clear else 0,
                        owner_id or get_process_owner_id(),
                        recent_baseline_sha256,
                    ),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            row = conn.execute(
                "SELECT * FROM setting_changes WHERE change_id = ?", (cid,)
            ).fetchone()
            assert row is not None
            return _row_to_dict(row)

    async def begin_change(
        self,
        *,
        character_name: str,
        setting_key: str,
        target_scope: str,
        risk: str,
        via: str,
        old_value: Any,
        new_value: Any,
        restarts_session: bool = False,
        clears_recent_history: bool = False,
        change_id: str | None = None,
        reverts_change_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        pending_recent_clear: bool = False,
        owner_id: str | None = None,
        recent_baseline_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Record an ``in_progress`` row before the setting itself is written.

        Raises ``RuntimeError("revert_target_not_applied")`` when the row to be reverted
        is no longer ``applied`` or another undo of it is already in progress.
        """
        return await asyncio.to_thread(
            self._begin_change_sync,
            character_name=character_name,
            setting_key=setting_key,
            target_scope=target_scope,
            risk=risk,
            via=via,
            old_value=old_value,
            new_value=new_value,
            restarts_session=restarts_session,
            clears_recent_history=clears_recent_history,
            change_id=change_id,
            reverts_change_id=reverts_change_id,
            metadata=metadata,
            pending_recent_clear=pending_recent_clear,
            owner_id=owner_id,
            recent_baseline_sha256=recent_baseline_sha256,
        )

    def _update_in_progress_values_sync(
        self,
        change_id: str,
        *,
        old_value: Any,
        new_value: Any,
        metadata: Any,
        recent_baseline_sha256: Any,
    ) -> bool:
        sets: list[str] = []
        params: list[Any] = []
        if old_value is not _UNSET:
            sets.append("old_value_json = ?")
            params.append(_dump_json(old_value))
        if new_value is not _UNSET:
            sets.append("new_value_json = ?")
            params.append(_dump_json(new_value))
        if metadata is not _UNSET:
            sets.append("metadata_json = ?")
            params.append(_dump_json(metadata) if metadata is not None else None)
        if recent_baseline_sha256 is not _UNSET:
            sets.append("recent_baseline_sha256 = ?")
            params.append(recent_baseline_sha256)
        if not sets:
            return True
        params.append(change_id)
        with closing(self._connect_sync()) as conn:
            cursor = conn.execute(
                f"UPDATE setting_changes SET {', '.join(sets)} "
                "WHERE change_id = ? AND status = 'in_progress'",
                params,
            )
            conn.commit()
            return cursor.rowcount > 0

    async def update_in_progress_values(
        self,
        change_id: str,
        *,
        old_value: Any = _UNSET,
        new_value: Any = _UNSET,
        metadata: Any = _UNSET,
        recent_baseline_sha256: Any = _UNSET,
    ) -> bool:
        """Refresh an ``in_progress`` row's baseline before a CAS retry write."""
        return await asyncio.to_thread(
            self._update_in_progress_values_sync,
            change_id,
            old_value=old_value,
            new_value=new_value,
            metadata=metadata,
            recent_baseline_sha256=recent_baseline_sha256,
        )

    def _finalize_change_sync(
        self,
        change_id: str,
        *,
        old_value: Any,
        new_value: Any,
        metadata: Any,
        restarts_session: bool | None,
        clears_recent_history: bool | None,
        pending_recent_clear: bool | None,
        recent_baseline_sha256: Any,
        stamp_applied_at: bool,
    ) -> dict[str, Any]:
        with closing(self._connect_sync()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM setting_changes WHERE change_id = ? AND status = 'in_progress'",
                    (change_id,),
                ).fetchone()
                if row is None:
                    raise RuntimeError("change_not_in_progress")
                sets = ["status = 'applied'"]
                params: list[Any] = []
                if stamp_applied_at:
                    sets.append("applied_at = ?")
                    params.append(_utc_now_iso())
                if old_value is not _UNSET:
                    sets.append("old_value_json = ?")
                    params.append(_dump_json(old_value))
                if new_value is not _UNSET:
                    sets.append("new_value_json = ?")
                    params.append(_dump_json(new_value))
                if metadata is not _UNSET:
                    sets.append("metadata_json = ?")
                    params.append(_dump_json(metadata) if metadata is not None else None)
                if restarts_session is not None:
                    sets.append("restarts_session = ?")
                    params.append(1 if restarts_session else 0)
                if clears_recent_history is not None:
                    sets.append("clears_recent_history = ?")
                    params.append(1 if clears_recent_history else 0)
                if pending_recent_clear is not None:
                    sets.append("pending_recent_clear = ?")
                    params.append(1 if pending_recent_clear else 0)
                if recent_baseline_sha256 is not _UNSET:
                    sets.append("recent_baseline_sha256 = ?")
                    params.append(recent_baseline_sha256)
                params.append(change_id)
                conn.execute(
                    f"UPDATE setting_changes SET {', '.join(sets)} "
                    "WHERE change_id = ? AND status = 'in_progress'",
                    params,
                )
                target_revert_id = row["reverts_change_id"]
                if target_revert_id:
                    cursor = conn.execute(
                        """
                        UPDATE setting_changes
                        SET status = 'reverted', reverted_by_change_id = ?
                        WHERE change_id = ? AND status = 'applied'
                        """,
                        (change_id, target_revert_id),
                    )
                    if cursor.rowcount == 0:
                        raise RuntimeError("revert_target_not_applied")
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
            updated = conn.execute(
                "SELECT * FROM setting_changes WHERE change_id = ?", (change_id,)
            ).fetchone()
            assert updated is not None
            return _row_to_dict(updated)

    async def finalize_change(
        self,
        change_id: str,
        *,
        old_value: Any = _UNSET,
        new_value: Any = _UNSET,
        metadata: Any = _UNSET,
        restarts_session: bool | None = None,
        clears_recent_history: bool | None = None,
        pending_recent_clear: bool | None = None,
        recent_baseline_sha256: Any = _UNSET,
        stamp_applied_at: bool = True,
    ) -> dict[str, Any]:
        """Promote an ``in_progress`` row to ``applied`` (and mark its undo target reverted)."""
        return await asyncio.to_thread(
            self._finalize_change_sync,
            change_id,
            old_value=old_value,
            new_value=new_value,
            metadata=metadata,
            restarts_session=restarts_session,
            clears_recent_history=clears_recent_history,
            pending_recent_clear=pending_recent_clear,
            recent_baseline_sha256=recent_baseline_sha256,
            stamp_applied_at=stamp_applied_at,
        )

    def _abort_in_progress_sync(self, change_id: str) -> bool:
        with closing(self._connect_sync()) as conn:
            cursor = conn.execute(
                "DELETE FROM setting_changes WHERE change_id = ? AND status = 'in_progress'",
                (change_id,),
            )
            conn.commit()
            return cursor.rowcount > 0

    async def abort_in_progress_change(self, change_id: str) -> bool:
        """Delete an ``in_progress`` row whose setting write never happened (or was undone)."""
        return await asyncio.to_thread(self._abort_in_progress_sync, change_id)

    def _merge_metadata_sync(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        extra: dict[str, Any],
    ) -> str:
        merged: dict[str, Any] = {}
        raw = row["metadata_json"]
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    merged.update(parsed)
            except (ValueError, TypeError) as exc:
                # Ignore corrupt legacy metadata_json and merge new keys onto an empty dict.
                logger.debug("self_settings ledger ignored corrupt metadata_json during merge: %s", exc)
        merged.update(extra)
        return _dump_json(merged)

    def _mark_abandoned_sync(self, change_id: str, reason: str | None) -> bool:
        with closing(self._connect_sync()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM setting_changes WHERE change_id = ? AND status = 'in_progress'",
                    (change_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                meta_json = (
                    self._merge_metadata_sync(conn, row, {"abandoned_reason": reason})
                    if reason
                    else row["metadata_json"]
                )
                conn.execute(
                    "UPDATE setting_changes SET status = 'abandoned', pending_recent_clear = 0, "
                    "metadata_json = ? WHERE change_id = ? AND status = 'in_progress'",
                    (meta_json, change_id),
                )
                conn.commit()
                return True
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise

    async def mark_abandoned(self, change_id: str, *, reason: str | None = None) -> bool:
        """Mark an ``in_progress`` row whose outcome cannot be determined as ``abandoned``."""
        return await asyncio.to_thread(self._mark_abandoned_sync, change_id, reason)

    def _clear_pending_recent_clear_sync(self, change_id: str, reason: str | None) -> bool:
        with closing(self._connect_sync()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM setting_changes WHERE change_id = ? AND pending_recent_clear = 1",
                    (change_id,),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return False
                meta_json = (
                    self._merge_metadata_sync(conn, row, {"recent_clear_recovery": reason})
                    if reason
                    else row["metadata_json"]
                )
                conn.execute(
                    "UPDATE setting_changes SET pending_recent_clear = 0, metadata_json = ? "
                    "WHERE change_id = ? AND pending_recent_clear = 1",
                    (meta_json, change_id),
                )
                conn.commit()
                return True
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise

    async def clear_pending_recent_clear(self, change_id: str, *, reason: str | None = None) -> bool:
        """Record that the recent-history clear a change owed has been done (or given up on)."""
        return await asyncio.to_thread(self._clear_pending_recent_clear_sync, change_id, reason)

    def _has_pending_reconciliation_sync(self, exclude_owner_id: str | None) -> bool:
        # A ledger file that was never created has nothing to settle: do not create it.
        if not self.resolve_db_path().exists():
            return False
        sql = (
            "SELECT 1 FROM setting_changes "
            "WHERE (status = 'in_progress' OR pending_recent_clear = 1)"
        )
        params: list[Any] = []
        if exclude_owner_id:
            sql += " AND (owner_id IS NULL OR owner_id != ?)"
            params.append(exclude_owner_id)
        sql += " LIMIT 1"
        with closing(self._connect_sync()) as conn:
            return conn.execute(sql, params).fetchone() is not None

    async def has_pending_reconciliation(self, exclude_owner_id: str | None = None) -> bool:
        """Cheap probe: is any row left that startup reconciliation has to settle?"""
        return await asyncio.to_thread(self._has_pending_reconciliation_sync, exclude_owner_id)

    def _list_pending_reconciliation_sync(self, exclude_owner_id: str | None) -> list[dict[str, Any]]:
        if not self.resolve_db_path().exists():
            return []
        sql = (
            "SELECT * FROM setting_changes "
            "WHERE (status = 'in_progress' OR pending_recent_clear = 1)"
        )
        params: list[Any] = []
        if exclude_owner_id:
            sql += " AND (owner_id IS NULL OR owner_id != ?)"
            params.append(exclude_owner_id)
        sql += " ORDER BY created_at ASC, rowid ASC"
        with closing(self._connect_sync()) as conn:
            return [_row_to_reconcile_dict(r) for r in conn.execute(sql, params).fetchall()]

    async def list_pending_reconciliation(
        self, exclude_owner_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Return rows still ``in_progress`` or owing a recent-history clear, oldest first."""
        return await asyncio.to_thread(self._list_pending_reconciliation_sync, exclude_owner_id)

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
        character_name: str | None,
        status: str | None,
        include_internal: bool = False,
    ) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if character_name:
            clauses.append("lanlan_name = ?")
            params.append(character_name)
        if not include_internal:
            # In-progress and abandoned rows are internal bookkeeping: never listed.
            if status and status not in PUBLIC_STATUSES:
                return []
            if not status:
                clauses.append("status IN ('applied', 'reverted')")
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
        character_name: str | None = None,
        status: str | None = None,
        include_internal: bool = False,
    ) -> list[dict[str, Any]]:
        """List recent setting change records newest-first (internal states hidden by default)."""
        return await asyncio.to_thread(
            self._list_changes_sync,
            limit=limit,
            character_name=character_name,
            status=status,
            include_internal=include_internal,
        )

    def _latest_revertible_sync(
        self,
        *,
        character_name: str | None,
        setting_key: str | None,
    ) -> dict[str, Any] | None:
        clauses = ["status = 'applied'", "via != 'rollback'"]
        params: list[Any] = []
        if character_name:
            clauses.append("(lanlan_name = ? OR target_scope IN ('global', 'user'))")
            params.append(character_name)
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
        character_name: str | None = None,
        setting_key: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the most recent non-reverted change matching optional filters."""
        return await asyncio.to_thread(
            self._latest_revertible_sync,
            character_name=character_name,
            setting_key=setting_key,
        )

    def _latest_recent_applied_change_sync(
        self,
        *,
        character_name: str,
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
        clauses = [
            "status = 'applied'",
            "setting_key = ?",
            "COALESCE(applied_at, created_at) >= ?",
            "COALESCE(applied_at, created_at) <= ?",
        ]
        params: list[Any] = [setting_key, cutoff, upper]
        if not include_rollbacks:
            clauses.append("via != 'rollback'")
        if character_name:
            clauses.append("(lanlan_name = ? OR target_scope IN ('global', 'user'))")
            params.append(character_name)
        sql = (
            f"SELECT * FROM setting_changes WHERE {' AND '.join(clauses)} "
            "ORDER BY COALESCE(applied_at, created_at) DESC, rowid DESC LIMIT 1"
        )
        with closing(self._connect_sync()) as conn:
            row = conn.execute(sql, params).fetchone()
            return _row_to_dict(row) if row is not None else None

    async def latest_recent_applied_change(
        self,
        character_name: str,
        setting_key: str,
        *,
        within_seconds: float,
        include_rollbacks: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """Return the newest applied ledger row for ``setting_key`` within ``within_seconds``."""
        return await asyncio.to_thread(
            self._latest_recent_applied_change_sync,
            character_name=character_name,
            setting_key=setting_key,
            within_seconds=within_seconds,
            include_rollbacks=include_rollbacks,
            now_ts=now_ts,
        )

    def _has_recent_applied_change_sync(
        self,
        *,
        character_name: str,
        setting_key: str,
        within_seconds: float,
    ) -> bool:
        return (
            self._latest_recent_applied_change_sync(
                character_name=character_name,
                setting_key=setting_key,
                within_seconds=within_seconds,
                include_rollbacks=True,
            )
            is not None
        )

    async def has_recent_applied_change(
        self,
        character_name: str,
        setting_key: str,
        *,
        within_seconds: float,
    ) -> bool:
        """Return whether ``setting_key`` has an applied change (including rollbacks) within ``within_seconds``."""
        return await asyncio.to_thread(
            self._has_recent_applied_change_sync,
            character_name=character_name,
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
