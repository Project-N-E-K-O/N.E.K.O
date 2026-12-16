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
"""Small durable history used to diversify startup greetings.

This is intentionally separate from :mod:`memory.anti_repeat`.  The normal
anti-repeat foreground expires after ten minutes, while a startup greeting is
not eligible until the conversation has already been idle for fifteen minutes.
Keeping a short, feature-specific history gives the startup path a real
same-day avoidance window without changing the scoring semantics of ordinary
replies or scheduled proactive chats.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional
from uuid import uuid4

from memory.sidecar_store import (
    CharacterSidecarStoreBase,
    SidecarSingletonController,
)
from utils.character_memory import register_character_sidecar_lifecycle
from utils.config_manager import get_config_manager
from utils.file_utils import atomic_write_json, read_bytes_tolerating_replace
from utils.logger_config import get_module_logger


logger = get_module_logger(__name__, "Memory")

_SCHEMA_VERSION = 1
_DEFAULT_KEY = "default"
# The recall window is three days, so capacity must hold the whole window or the earliest day is
# evicted while still relevant. Size for the 15-minute trigger threshold rather than the 30-minute burst gate:
# user speech since the previous greeting bypasses the burst gate, allowing committed greetings 15 minutes apart.
# Three days / 15 minutes = 288; use 320 for headroom.
#
# Intentionally cap by count, not time: this module explicitly avoids wall-clock sorting (see
# _read_records_from_disk), so timestamps cannot decide eviction after a clock rollback.
_MAX_RECORDS = 320
_MAX_STORED_TEXT_CHARS = 160


# One name, used by the write path AND by the cloud-save fence target.
# They were separate literals and two of the three stores had already
# drifted, so a fenced write reported a file that does not exist.
_SIDECAR_FILENAME = "startup_greetings.json"

@dataclass(frozen=True, slots=True)

class StartupGreetingRecord:
    """One startup greeting that was actually committed to the client."""

    ts: float
    text: str
    variant_key: str
    topic_key: str | None = None


StageHandle = tuple[str, dict[str, Any], int]


class _CorruptStartupGreetingHistory(ValueError):
    """The file was read successfully, but its persisted content is unusable."""

    def __init__(self, message: str, persisted_bytes: bytes) -> None:
        super().__init__(message)
        self.persisted_bytes = persisted_bytes


def _resolve_name(name: Optional[str]) -> str:
    return str(name or _DEFAULT_KEY)


def _clean_text(value: Any) -> str:
    text = " ".join(str(value or "").split())
    if len(text) > _MAX_STORED_TEXT_CHARS:
        text = text[:_MAX_STORED_TEXT_CHARS].rstrip()
    return text


def _clean_key(value: Any, *, limit: int = 160) -> str:
    key = str(value or "").strip()
    if not key:
        return ""
    return key[:limit]


def _normalize_record(raw: Any) -> StartupGreetingRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        text = _clean_text(raw.get("text"))
        variant_key = _clean_key(raw.get("variant_key"), limit=64)
        if not text or not variant_key:
            return None
        topic_key = _clean_key(raw.get("topic_key")) or None
        ts = float(raw.get("ts") or 0.0)
        if not math.isfinite(ts) or ts <= 0.0:
            return None
        return StartupGreetingRecord(
            ts=ts,
            text=text,
            variant_key=variant_key,
            topic_key=topic_key,
        )
    except (TypeError, ValueError, OverflowError):
        return None


def _record_payload(record: StartupGreetingRecord) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ts": record.ts,
        "text": record.text,
        "variant_key": record.variant_key,
    }
    if record.topic_key:
        payload["topic_key"] = record.topic_key
    return payload


class StartupGreetingHistory(CharacterSidecarStoreBase):
    """Per-character rolling history with commit-before-terminal staging."""

    _sidecar_filename = _SIDECAR_FILENAME

    def __init__(self, config_manager=None) -> None:
        super().__init__(
            filename=_SIDECAR_FILENAME,
            config_manager=config_manager or get_config_manager(),
            log_prefix="[StartupGreetingHistory]",
            logger_instance=logger,
            pending_retirements_getter=lambda: _PENDING_RETIREMENTS,
            writer=lambda p, d: atomic_write_json(
                p, d, indent=2, ensure_ascii=False,
            ),
            name_resolver=_resolve_name,
            asyncio_getter=lambda: asyncio,
            detached_sync_fallback=False,
            pop_cache_on_write_fence=False,
            log_error_type_only=False,
        )
        self._reservations: dict[str, tuple[str, float]] = {}

    def _read_records_from_disk(self, name: str) -> list[StartupGreetingRecord]:
        path = self._file_path(name)
        try:
            os.stat(path)
        except FileNotFoundError:
            return []
        persisted_bytes = read_bytes_tolerating_replace(path)
        try:
            raw = json.loads(persisted_bytes.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise _CorruptStartupGreetingHistory(
                "startup greeting history is not valid UTF-8 JSON",
                persisted_bytes,
            ) from exc
        if not isinstance(raw, dict):
            raise _CorruptStartupGreetingHistory(
                "startup greeting history root must be an object",
                persisted_bytes,
            )
        items = raw.get("records")
        if not isinstance(items, list):
            raise _CorruptStartupGreetingHistory(
                "startup greeting history has an invalid records field",
                persisted_bytes,
            )
        records: list[StartupGreetingRecord] = []
        for index, item in enumerate(items):
            record = _normalize_record(item)
            if record is None:
                raise _CorruptStartupGreetingHistory(
                    f"startup greeting history has an invalid record at index {index}",
                    persisted_bytes,
                )
            records.append(record)
        # JSON list order is commit order.  Do not sort by wall clock: an NTP
        # correction can move time backwards, but the latest commit must remain
        # the latest record and must not be pruned as if it were old.
        return records[-_MAX_RECORDS:]

    def _backup_corrupt_file(
        self,
        name: str,
        persisted_bytes: bytes,
    ) -> str | None:
        """Best-effort, non-destructive backup of invalid persisted bytes.

        The content-derived suffix reuses one backup when the same malformed
        bytes are encountered repeatedly, while keeping later, distinct
        corruptions separate from older recovery artifacts.
        """

        from utils.character_memory import is_character_write_fenced

        # The only write in this store that does not go through
        # ``_write_file_path``, so the fence has to be asked here too --
        # measured: while a rename held the fence up, a corrupt reload still
        # dropped a .bak beside the sidecar and seeded an empty cache for a
        # name that is supposed to be untouchable.
        if is_character_write_fenced(name):
            return None

        path = self._file_path(name)
        digest = hashlib.sha256(persisted_bytes).hexdigest()[:16]
        backup_path = f"{path}.corrupt.{digest}.bak"
        created_backup = False
        try:
            with open(backup_path, "xb") as target:
                created_backup = True
                target.write(persisted_bytes)
                target.flush()
                os.fsync(target.fileno())
        except FileExistsError:
            try:
                with open(backup_path, "rb") as existing:
                    if existing.read() == persisted_bytes:
                        return backup_path
            except OSError:
                pass
            return None
        except OSError:
            if created_backup:
                try:
                    os.unlink(backup_path)
                except OSError:
                    pass
            return None
        return backup_path

    def _load_unlocked(self, name: str) -> list[StartupGreetingRecord]:
        if name not in self._cache:
            self._cache[name] = self._read_records_from_disk(name)
        return self._cache[name]

    def _stage_snapshot_unlocked(self, name: str) -> StageHandle:
        seq = self._next_stage_seq_unlocked(name)
        payload = {
            "version": _SCHEMA_VERSION,
            "records": [
                _record_payload(record) for record in self._cache.get(name, [])
            ],
        }
        return name, payload, seq

    async def apreload(self, name: str) -> None:
        """Warm the disk-backed history before synchronous commit-point reads."""

        resolved = _resolve_name(name)
        with self._get_lock(resolved):
            if resolved in self._cache:
                return
        try:
            records = await asyncio.to_thread(self._read_records_from_disk, resolved)
        except _CorruptStartupGreetingHistory as exc:
            backup_path = await asyncio.to_thread(
                self._backup_corrupt_file,
                resolved,
                exc.persisted_bytes,
            )
            if backup_path is None:
                logger.warning(
                    "[StartupGreetingHistory] invalid persisted data for %s; "
                    "backup failed, leaving history unavailable",
                    resolved,
                )
                # Never install an empty cache unless the malformed source was
                # preserved.  Without a cache, try_reserve fails closed and no
                # later greeting can overwrite the only recoverable copy.
                return
            try:
                current_bytes = await asyncio.to_thread(
                    read_bytes_tolerating_replace,
                    self._file_path(resolved),
                )
            except OSError:
                logger.warning(
                    "[StartupGreetingHistory] invalid persisted data for %s; "
                    "source changed or became unavailable during recovery",
                    resolved,
                )
                return
            if current_bytes != exc.persisted_bytes:
                logger.warning(
                    "[StartupGreetingHistory] persisted data changed during "
                    "recovery for %s; leaving history unavailable for retry",
                    resolved,
                )
                return
            logger.warning(
                "[StartupGreetingHistory] invalid persisted data for %s; "
                "starting with empty history (backup_saved=True)",
                resolved,
            )
            # Content/schema/encoding damage is deterministic: keeping the
            # cache absent would disable greetings forever.  Start from a
            # known empty in-memory history so the next committed greeting can
            # atomically replace the bad file.  The original bytes remain in
            # the best-effort sibling backup above.
            records = []
        except OSError as exc:
            logger.warning(
                "[StartupGreetingHistory] preload I/O failed for %s: %s",
                resolved,
                exc,
            )
            # A permission/share/replace failure may be temporary.  Do not
            # install an empty cache: try_reserve must fail closed, and a later
            # preload may recover the last-known-good file without overwriting
            # it.
            return
        except Exception as exc:
            logger.warning(
                "[StartupGreetingHistory] preload failed for %s: %s",
                resolved,
                exc,
            )
            # Unknown failures remain conservative as well.
            return
        with self._get_lock(resolved):
            self._cache.setdefault(resolved, records)

    def recent(
        self,
        name: str,
        *,
        now: float | None = None,
        max_age_seconds: float = 24 * 60 * 60,
        limit: int = _MAX_RECORDS,
    ) -> list[StartupGreetingRecord]:
        """Return newest-first committed greetings inside ``max_age_seconds``."""

        if limit <= 0:
            return []
        resolved = _resolve_name(name)
        ref = float(time.time() if now is None else now)
        if not math.isfinite(ref):
            return []
        lower_bound = ref - max(0.0, float(max_age_seconds))
        with self._get_lock(resolved):
            # Production callers explicitly ``apreload``.  If it failed, return
            # an empty view without repeating filesystem I/O on the event loop.
            records = list(self._cache.get(resolved, ()))
        return [
            record for record in reversed(records) if lower_bound < record.ts <= ref
        ][:limit]

    def try_reserve(
        self,
        name: str,
        *,
        now: float | None = None,
        burst_seconds: float = 30 * 60,
        lease_seconds: float = 15 * 60,
        last_user_engagement_at: float | None = None,
    ) -> str | None:
        """Atomically reserve one startup delivery for a character.

        The lease uses ``monotonic`` so wall-clock corrections cannot open a
        second concurrent delivery.  Returning ``None`` means either another
        trigger owns the lease, a committed greeting is still in the burst
        window, or preload did not produce a safe last-known-good cache.
        """

        resolved = _resolve_name(name)
        wall_now = float(time.time() if now is None else now)
        if not math.isfinite(wall_now):
            return None
        monotonic_now = time.monotonic()
        with self._get_lock(resolved):
            if resolved not in self._cache:
                return None
            active = self._reservations.get(resolved)
            if active is not None:
                _active_token, expires_at = active
                if monotonic_now < expires_at:
                    return None
                self._reservations.pop(resolved, None)
            records = self._cache[resolved]
            if records:
                # A future epoch can result from a wall-clock rollback.  Treat it
                # as recent (fail closed) instead of reopening a duplicate burst.
                age = wall_now - records[-1].ts
                user_engaged_after = (
                    last_user_engagement_at is not None
                    and float(last_user_engagement_at) > records[-1].ts
                )
                if not user_engaged_after and age <= max(0.0, float(burst_seconds)):
                    return None
            token = uuid4().hex
            self._reservations[resolved] = (
                token,
                monotonic_now + max(1.0, float(lease_seconds)),
            )
            return token

    def release_reservation(self, name: str, token: str | None) -> None:
        if not token:
            return
        resolved = _resolve_name(name)
        with self._get_lock(resolved):
            active = self._reservations.get(resolved)
            if active is not None and active[0] == token:
                self._reservations.pop(resolved, None)

    def stage_committed(
        self,
        name: str,
        text: str,
        *,
        variant_key: str,
        topic_key: str | None = None,
        committed_at: float | None = None,
        reservation_token: str | None = None,
    ) -> StageHandle | None:
        """Record a visible greeting in memory and return its disk snapshot."""

        cleaned_text = _clean_text(text)
        cleaned_variant = _clean_key(variant_key, limit=64)
        if not cleaned_text or not cleaned_variant:
            return None
        timestamp = float(time.time() if committed_at is None else committed_at)
        if not math.isfinite(timestamp) or timestamp <= 0.0:
            return None
        record = StartupGreetingRecord(
            ts=timestamp,
            text=cleaned_text,
            variant_key=cleaned_variant,
            topic_key=_clean_key(topic_key) or None,
        )
        resolved = _resolve_name(name)
        with self._get_lock(resolved):
            if reservation_token is not None:
                active = self._reservations.get(resolved)
                if active is None or active[0] != reservation_token:
                    return None
                self._reservations.pop(resolved, None)
            records = self._load_unlocked(resolved)
            records.append(record)
            if len(records) > _MAX_RECORDS:
                del records[: len(records) - _MAX_RECORDS]
            self._cache[resolved] = records
            return self._stage_snapshot_unlocked(resolved)

    def _evict_unlocked(self, resolved: str) -> None:
        self._reservations.pop(resolved, None)
        super()._evict_unlocked(resolved)


# A retirement recorded BEFORE the singleton exists must not be lost. Delete
# and rename retire the identity and only then remove the tree, while the
# singleton is built lazily on the first runtime event.
_PENDING_RETIREMENTS: set[str] = set()
_GLOBAL_HISTORY: StartupGreetingHistory | None = None
_GLOBAL_HISTORY_LOCK = threading.Lock()


def _set_global_history(instance: StartupGreetingHistory) -> None:
    global _GLOBAL_HISTORY
    _GLOBAL_HISTORY = instance


_SINGLETON = SidecarSingletonController(
    factory=StartupGreetingHistory,
    instance_getter=lambda: _GLOBAL_HISTORY,
    instance_setter=_set_global_history,
    pending_retirements_getter=lambda: _PENDING_RETIREMENTS,
    lock_getter=lambda: _GLOBAL_HISTORY_LOCK,
)


def _record_pending_retirement(character_names, *, retired: bool):
    """Update the pending set and return the singleton, under ONE lock."""
    return _SINGLETON.record_pending_retirement(character_names, retired=retired)


def evict_cached_startup_greeting_history(*character_names: str) -> None:
    """Evict loaded identities without creating the global history."""
    _SINGLETON.evict(*character_names)


def revive_cached_startup_greeting_history(*character_names: str) -> None:
    """Lift retirement for live identities without touching their caches."""
    _SINGLETON.revive(*character_names)


def retire_cached_startup_greeting_history(*character_names: str) -> None:
    """Retire removed identities without creating the global history."""
    _SINGLETON.retire(*character_names)


def get_startup_greeting_history() -> StartupGreetingHistory:
    return _SINGLETON.get_instance()


register_character_sidecar_lifecycle(
    __name__,
    evict=lambda *names: evict_cached_startup_greeting_history(*names),
    retire=lambda *names: retire_cached_startup_greeting_history(*names),
    revive=lambda *names: revive_cached_startup_greeting_history(*names),
)
