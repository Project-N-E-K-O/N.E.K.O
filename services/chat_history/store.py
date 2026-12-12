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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config.session_settings import HABITUAL_PHRASE_SESSION_GAP_SECONDS
from memory.timeindex import _assistant_text_from_stored_message

_CONTEXT_ID_RADIUS = 2000
_CONTEXT_BEFORE_LIMIT = 10
_CONTEXT_AFTER_LIMIT = 10
_CONTEXT_SESSION_GAP_SECONDS = HABITUAL_PHRASE_SESSION_GAP_SECONDS
_MAX_SCAN_ROWS = 5000
_MAX_MESSAGE_CHARS = 262144
_QUERY_DEADLINE_SECONDS = 2.0
_SQLITE_BUSY_TIMEOUT_SECONDS = 1.5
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


def _parse_timestamp(raw: Any) -> datetime | None:
    """Parse an archive timestamp into a UTC-aware instant for gap comparison.

    Offset-aware imported rows convert directly to UTC so DST fall-back
    transitions preserve true elapsed time. Naive rows (written by this process
    in local wall-clock time) are interpreted in the host's local timezone
    before converting to UTC.
    """
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%Y-%m-%d %H:%M:%S.%f")
        except ValueError:
            return None
    try:
        return parsed.astimezone(timezone.utc)
    except (OverflowError, OSError, ValueError):
        # Out of range once shifted (e.g. year 0001 at +14:00), or a naive
        # pre-epoch cell on Windows where local conversion hits the C runtime.
        return None


def _within_sitting(
    curr_entry: dict[str, Any],
    curr_ts: datetime | None,
    prev_entry: dict[str, Any],
    prev_ts: datetime | None,
) -> bool:
    """Return whether two adjacent visible archive entries belong to the same sitting."""
    if curr_ts is not None and prev_ts is not None:
        return abs((curr_ts - prev_ts).total_seconds()) <= _CONTEXT_SESSION_GAP_SECONDS
    return curr_entry["session"] == prev_entry["session"]


def _casefold_match_spans(text: str, folded_query: str) -> list[list[int]]:
    """Return merged [start, end) Unicode code-point spans matching folded_query."""
    if not folded_query or not text:
        return []
    folded_parts: list[str] = []
    folded_to_orig: list[int] = []
    for orig_idx, ch in enumerate(text):
        piece = ch.casefold()
        folded_parts.append(piece)
        folded_to_orig.extend([orig_idx] * len(piece))
    folded_text = "".join(folded_parts)
    spans: list[list[int]] = []
    qlen = len(folded_query)
    start = 0
    while True:
        pos = folded_text.find(folded_query, start)
        if pos < 0:
            break
        orig_start = folded_to_orig[pos]
        orig_end = folded_to_orig[pos + qlen - 1] + 1
        if spans and orig_start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], orig_end)
        else:
            spans.append([orig_start, orig_end])
        start = pos + qlen
    return spans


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
        if len(content) > _MAX_MESSAGE_CHARS:
            content = content[:_MAX_MESSAGE_CHARS]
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
            sqlite3.connect(
                path.as_uri() + "?mode=ro",
                uri=True,
                timeout=_SQLITE_BUSY_TIMEOUT_SECONDS,
            )
        ) as db:
            expired = False

            def budget_exhausted() -> int:
                nonlocal expired
                expired = time.monotonic() > deadline
                return int(expired)

            db.set_progress_handler(budget_exhausted, 1000)
            # Hold a read snapshot across anchor/context or paginated reads.
            db.execute("BEGIN")

            table_exists = db.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='time_indexed_original'"
            ).fetchone()
            if not table_exists:
                if anchor is not None:
                    raise LookupError("message_not_found")
                return {
                    "messages": [],
                    "nextCursor": None,
                    "scanned": 0,
                    "available": False,
                }

            folded_query = query.casefold()

            if anchor is not None:
                target = db.execute(
                    "SELECT id,session_id,message,timestamp "
                    "FROM time_indexed_original WHERE id=?",
                    (anchor,),
                ).fetchone()
                anchor_entry = message(target) if target else None
                if not anchor_entry:
                    raise LookupError("message_not_found")
                anchor_ts = _parse_timestamp(anchor_entry["time"])
                # Bound context around the anchor row and group adjacent turns by
                # sitting gap rather than session_id, because runtime memory writes
                # assign a fresh UUID session_id per turn batch.
                lower = max(0, anchor - _CONTEXT_ID_RADIUS)
                upper = min((1 << 63) - 1, anchor + _CONTEXT_ID_RADIUS)
                scanned_rows = 1

                def _collect_side(
                    sql_stmt: str, params: tuple[int, int], cap: int
                ) -> list[dict[str, Any]]:
                    nonlocal scanned_rows
                    collected: list[dict[str, Any]] = []
                    prev_entry = anchor_entry
                    prev_ts = anchor_ts
                    for row in db.execute(sql_stmt, params):
                        scanned_rows += 1
                        entry = message(row)
                        if not entry:
                            continue
                        curr_ts = _parse_timestamp(entry["time"])
                        if not _within_sitting(entry, curr_ts, prev_entry, prev_ts):
                            break
                        collected.append(entry)
                        prev_entry = entry
                        prev_ts = curr_ts
                        if len(collected) >= cap:
                            break
                    return collected

                before_entries = _collect_side(
                    "SELECT id,session_id,message,timestamp "
                    "FROM time_indexed_original "
                    f"WHERE id>=? AND id<? ORDER BY id DESC LIMIT {_CONTEXT_ID_RADIUS}",
                    (lower, anchor),
                    _CONTEXT_BEFORE_LIMIT,
                )
                after_entries = _collect_side(
                    "SELECT id,session_id,message,timestamp "
                    "FROM time_indexed_original "
                    f"WHERE id>? AND id<=? ORDER BY id ASC LIMIT {_CONTEXT_ID_RADIUS}",
                    (anchor, upper),
                    _CONTEXT_AFTER_LIMIT,
                )
                context_messages = before_entries[::-1] + [anchor_entry] + after_entries
                if folded_query:
                    for entry in context_messages:
                        entry["matches"] = _casefold_match_spans(
                            entry["text"], folded_query
                        )
                return {
                    "messages": context_messages,
                    "nextCursor": None,
                    "scanned": scanned_rows,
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
                "SELECT id,session_id,message,timestamp "
                "FROM time_indexed_original"
            )
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += f" ORDER BY id {direction} LIMIT {_MAX_SCAN_ROWS + 1}"

            rows_iter = iter(db.execute(sql, args))
            hits: list[dict[str, Any]] = []
            scanned = 0
            last_id: int | None = None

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
                        if folded_query:
                            entry["matches"] = _casefold_match_spans(
                                entry["text"], folded_query
                            )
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
