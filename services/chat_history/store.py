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
"""Bounded read-only cursor queries over per-character time_indexed.db archives.

Never creates, migrates, or modifies any SQLite archive.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from memory.timeindex import _assistant_text_from_stored_message

_CONTEXT_ID_RADIUS = 2000
_MAX_SCAN_ROWS = 5000
_MAX_MESSAGE_CHARS = 262144
_QUERY_DEADLINE_SECONDS = 2.0
_TIMESTAMP_PREFIX_RE = re.compile(r"^\[\d{8} [^\]\s]+ \d{2}:\d{2}\] ?")
_SCOPED_METADATA_KEYS = (
    "subject",
    "subjects",
    "memory_subject",
    "memory_subjects",
    "subject_kind",
    "subject_id",
)
_PRIVATE_SCOPES = (None, "", "legacy_private", "private-chat")
_EXCLUDED_SOURCES = ("avatar-drop", "theater_numeric_v2")


class HistoryUnavailable(Exception):
    """Raised when a character archive cannot be read within budget."""


def message(row: tuple[Any, Any, Any, Any]) -> dict[str, Any] | None:
    """Decode one ``time_indexed_original`` row into a visible private chat entry."""
    try:
        item = json.loads(row[2])
        if not isinstance(item, dict):
            return None
        data = item["data"]
        if not isinstance(data, dict):
            return None
        meta = data.get("metadata") or {}
        if not isinstance(meta, dict):
            return None
        if any(meta.get(key) for key in _SCOPED_METADATA_KEYS):
            return None
        if meta.get("scope") not in _PRIVATE_SCOPES:
            return None
        sources = meta.get("sources") or []
        if meta.get("source") in _EXCLUDED_SOURCES or (
            isinstance(sources, (list, tuple, set)) and "avatar-drop" in sources
        ):
            return None
        proof = meta.get("chat_original_source") or {}
        if not isinstance(proof, dict) or proof.get("origin") == "system":
            return None

        role = {"human": "user", "ai": "assistant"}.get(item.get("type"))
        if not role:
            return None
        content = (
            _assistant_text_from_stored_message(item)
            if role == "assistant"
            else data.get("content", "")
        )
        if isinstance(content, list):
            content = "\n".join(
                part["text"]
                for part in content
                if isinstance(part, dict)
                and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            )
        if not isinstance(content, str) or not content.strip():
            return None
        content = _TIMESTAMP_PREFIX_RE.sub("", content)
        if not content.strip():
            return None
        return {
            "id": row[0],
            "session": row[1],
            "text": content,
            "role": role,
            "time": str(row[3] or ""),
        }
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def browse(
    root: str | Path,
    character: str,
    *,
    day: str | None = None,
    query: str = "",
    role: str = "all",
    cursor: int = 0,
    limit: int = 30,
    order: str = "desc",
    anchor: int | None = None,
) -> dict[str, Any]:
    """Browse, filter, search, or fetch same-session context for one character archive."""
    root_path = Path(root).resolve()
    if (
        not character
        or character in (".", "..")
        or any(ch in character for ch in "/\\\0")
    ):
        raise ValueError("invalid_character")

    directory = root_path / character
    path = directory / "time_indexed.db"
    if (
        directory.is_symlink()
        or path.is_symlink()
        or directory.parent != root_path
        or path.resolve().parent != directory
    ):
        raise ValueError("invalid_character")

    if not path.exists():
        return {"messages": [], "nextCursor": None, "scanned": 0, "available": False}

    deadline = time.monotonic() + _QUERY_DEADLINE_SECONDS
    try:
        with closing(
            sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.1)
        ) as db:
            expired = False

            def budget_exhausted() -> int:
                nonlocal expired
                expired = time.monotonic() > deadline
                return int(expired)

            db.set_progress_handler(budget_exhausted, 1000)
            # Hold a read snapshot across anchor/context or paginated reads.
            db.execute("BEGIN")

            if anchor is not None:
                target = db.execute(
                    f"SELECT id,session_id,substr(message,1,{_MAX_MESSAGE_CHARS}),timestamp "
                    "FROM time_indexed_original WHERE id=?",
                    (anchor,),
                ).fetchone()
                if not target or not message(target):
                    raise LookupError("message_not_found")
                # Bound context around the anchor row so sparse sessions never scan the full table.
                lower = max(0, anchor - _CONTEXT_ID_RADIUS)
                upper = min((1 << 63) - 1, anchor + _CONTEXT_ID_RADIUS)
                before_rows = db.execute(
                    f"SELECT id,session_id,substr(message,1,{_MAX_MESSAGE_CHARS}),timestamp "
                    "FROM time_indexed_original "
                    "WHERE session_id=? AND id>=? AND id<=? ORDER BY id DESC LIMIT 11",
                    (target[1], lower, anchor),
                ).fetchall()[::-1]
                after_rows = db.execute(
                    f"SELECT id,session_id,substr(message,1,{_MAX_MESSAGE_CHARS}),timestamp "
                    "FROM time_indexed_original "
                    "WHERE session_id=? AND id>? AND id<=? ORDER BY id LIMIT 10",
                    (target[1], anchor, upper),
                ).fetchall()
                rows = before_rows + after_rows
                return {
                    "messages": [entry for row in rows if (entry := message(row))],
                    "nextCursor": None,
                    "scanned": len(rows),
                    "available": True,
                }

            where: list[str] = []
            args: list[Any] = []
            if day:
                selected = date.fromisoformat(day)
                end = (
                    (selected + timedelta(days=1)).isoformat()
                    if selected < date.max
                    else "9999-12-32"
                )
                where.append("timestamp>=? AND timestamp<?")
                args.extend((day, end))
            if cursor:
                where.append("id" + ("<" if order == "desc" else ">") + "?")
                args.append(cursor)

            direction = "DESC" if order == "desc" else "ASC"
            sql = (
                f"SELECT id,session_id,substr(message,1,{_MAX_MESSAGE_CHARS}),timestamp "
                "FROM time_indexed_original"
            )
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += f" ORDER BY id {direction} LIMIT {_MAX_SCAN_ROWS + 1}"

            rows_iter = iter(db.execute(sql, args))
            hits: list[dict[str, Any]] = []
            scanned = 0
            last_id: int | None = None
            folded_query = query.casefold()

            def _page(has_more: bool) -> dict[str, Any]:
                return {
                    "messages": hits,
                    "nextCursor": last_id if has_more else None,
                    "scanned": min(scanned, _MAX_SCAN_ROWS),
                    "available": True,
                }

            try:
                for row in rows_iter:
                    scanned += 1
                    if scanned > _MAX_SCAN_ROWS:
                        return _page(True)
                    last_id = row[0]
                    entry = message(row)
                    if (
                        entry
                        and (role == "all" or role == entry["role"])
                        and (not folded_query or folded_query in entry["text"].casefold())
                    ):
                        hits.append(entry)
                    if len(hits) == limit:
                        has_more = next(rows_iter, None) is not None
                        return _page(has_more)
            except sqlite3.OperationalError as exc:
                if not (
                    expired
                    and exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT
                    and last_id is not None
                ):
                    raise
                return _page(True)
            return _page(False)
    except sqlite3.Error as exc:
        raise HistoryUnavailable("history_unavailable") from exc
