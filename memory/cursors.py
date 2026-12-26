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

"""
CursorStore — persists the cursors of various periodic scan tasks.

Why it exists: cursors like _last_rebuttal_check used to live only in memory; a
shutdown→restart lost them, the default rescan window was just 1 hour, and rebuttal
conversations from the downtime would never get scanned (fatal issue #2).

Design: per-character cursors.json, key-value pairs {cursor_key: ISO8601 timestamp}.
Provides sync/async twin methods, consistent with the facts.py / reflection.py style.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
from datetime import datetime

from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")


# Cursor-key constants keep string magic values from being scattered throughout the code
CURSOR_REBUTTAL_CHECKED_UNTIL = "rebuttal_checked_until"
# Present only while messages from this moment on still wait for fact extraction.
CURSOR_EXTRACTION_UNREAD_SINCE = "extraction_unread_since"
# What the pass over the character's own lines still owes, from and up to, only while it is behind the other one.
CURSOR_EXTRACTION_OWN_UNREAD_SINCE = "extraction_own_unread_since"
CURSOR_EXTRACTION_OWN_UNREAD_UNTIL = "extraction_own_unread_until"

# One lock per cursor file, whichever store instance touches it: a reload builds
# a second store while calls into the first are still running.
_FILE_LOCKS: dict[str, threading.Lock] = {}
_FILE_LOCKS_GUARD = threading.Lock()


class CursorStore:
    """Manages reads/writes of the per-character cursor file cursors.json.

    Cursor semantics: a datetime-typed "processed up to here" marker.
    Values are ISO8601 strings; absence = never processed, the caller decides the
    fallback strategy.

    Concurrency: reads and writes of one file run under one lock, shared by all
    instances. Nothing is cached, so no instance can write back what another one
    changed, nor keep the answer of a read that failed. The file is a few lines
    long and only background loops read it.
    """

    def __init__(self):
        self._config_manager = get_config_manager()

    # ── path / lock ─────────────────────────────────────────────

    def _cursor_path(self, name: str) -> str:
        # Reading must not create the directory: the character can be gone by now.
        return os.path.join(str(self._config_manager.memory_dir), name, 'cursors.json')

    def _get_lock(self, name: str) -> threading.Lock:
        key = os.path.normcase(os.path.abspath(self._cursor_path(name)))
        with _FILE_LOCKS_GUARD:
            return _FILE_LOCKS.setdefault(key, threading.Lock())

    # ── load / save (caller holds the lock) ────────────────────────────

    def _load_unlocked(self, name: str) -> dict[str, datetime]:
        """Read a character's cursors; the caller holds self._get_lock(name).

        Damaged content cannot come back and counts as no cursors. A file that
        could not be read raises ``OSError``: its cursors are still there, and a
        write based on "none" would destroy them.
        """
        try:
            with open(self._cursor_path(name), encoding='utf-8') as f:
                raw = json.load(f)
        except FileNotFoundError:
            return {}
        except ValueError as e:
            logger.warning(f"[CursorStore] {name}: cursors.json 内容损坏，已忽略: {e}")
            return {}
        if not isinstance(raw, dict):
            logger.warning(f"[CursorStore] {name}: cursors.json 非 dict，已忽略")
            return {}
        data: dict[str, datetime] = {}
        for k, v in raw.items():
            if isinstance(v, str):
                try:
                    data[k] = datetime.fromisoformat(v)
                except ValueError:
                    logger.warning(f"[CursorStore] {name}: 忽略无法解析的游标 {k}={v!r}")
        return data

    # ── public API (sync) ───────────────────────────────────────

    def get_cursor(self, name: str, key: str) -> datetime | None:
        """Read the given cursor; None when absent or when the file cannot be read right now."""
        try:
            return self.read_cursors(name).get(key)
        except OSError as e:
            logger.warning(f"[CursorStore] {name}: 读取 cursors.json 失败: {e}")
            return None

    def read_cursors(self, name: str) -> dict[str, datetime]:
        """All cursors of a character at one moment; raises ``OSError`` when they cannot be read."""
        with self._get_lock(name):
            return self._load_unlocked(name)

    def set_cursor(self, name: str, key: str, value: datetime) -> None:
        """Write a cursor and persist atomically. Multiple keys coexist; updating one key
        never clobbers the others.
        """
        self.update_cursors(name, lambda cursors: cursors.update({key: value}))

    def update_cursors(self, name: str, change) -> None:
        """Let ``change`` edit the character's cursors in place, as one step.

        No other reader or writer gets in between, so ``change`` may compare
        before it writes. Nothing is written when nothing changed.
        """
        with self._get_lock(name):
            data = self._load_unlocked(name)
            updated = dict(data)
            change(updated)
            if updated != data:
                # Defer imports to avoid the memory/__init__.py ↔ memory/cursors.py circular dependency
                from memory import ensure_character_dir
                ensure_character_dir(self._config_manager.memory_dir, name)
                atomic_write_json(self._cursor_path(name), {k: v.isoformat() for k, v in updated.items()})

    # ── public API (async) ──────────────────────────────────────

    async def aget_cursor(self, name: str, key: str) -> datetime | None:
        return await asyncio.to_thread(self.get_cursor, name, key)

    async def aset_cursor(self, name: str, key: str, value: datetime) -> None:
        await asyncio.to_thread(self.set_cursor, name, key, value)
