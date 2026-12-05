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
"""In-memory usage and application-lifecycle recording methods."""

import time
from collections import deque
from datetime import date, timedelta

from ._shared import (
    _deep_copy_day,
    _enrich_day_view,
    _merge_day_stats,
    _summarize_daily_views,
    logger,
)
from .reporting import record_avatar_state, record_settings_state

class RecordingMixin:
    """In-memory usage and application-lifecycle recording methods."""

    @staticmethod
    def _compute_bucket_update(
        bucket: dict,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int,
        cache_write_tokens: int,
        prompt_chars: int,
    ) -> tuple[int, int, int, int, int, int, int]:
        return (
            bucket["prompt_tokens"] + prompt_tokens,
            bucket["completion_tokens"] + completion_tokens,
            bucket["total_tokens"] + total_tokens,
            bucket["cached_tokens"] + cached_tokens,
            bucket.get("cache_write_tokens", 0) + cache_write_tokens,
            bucket["prompt_chars"] + prompt_chars,
            bucket["call_count"] + 1,
        )

    @staticmethod
    def _write_bucket(bucket: dict, values: tuple[int, int, int, int, int, int, int]) -> None:
        (
            bucket["prompt_tokens"],
            bucket["completion_tokens"],
            bucket["total_tokens"],
            bucket["cached_tokens"],
            bucket["cache_write_tokens"],
            bucket["prompt_chars"],
            bucket["call_count"],
        ) = values

    def _apply_record_locked(
        self,
        today: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int,
        call_type: str,
        success: bool,
        rec: dict,
        prompt_chars: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        # Precompute all lookups and arithmetic before mutating shared state so
        # a malformed entry never leaves partial increments in delta stats.
        existing_day = self._delta_daily.get(today)
        day = existing_day if existing_day is not None else self._empty_day()

        new_day_prompt = day["total_prompt_tokens"] + prompt_tokens
        new_day_completion = day["total_completion_tokens"] + completion_tokens
        new_day_total = day["total_tokens"] + total_tokens
        new_day_cached = day["cached_tokens"] + cached_tokens
        new_day_cache_write = day.get("cache_write_tokens", 0) + cache_write_tokens
        new_day_chars = day["total_prompt_chars"] + prompt_chars
        new_day_calls = day["call_count"] + 1
        new_day_errors = day["error_count"] + (0 if success else 1)

        bm = day["by_model"]
        existing_b = bm.get(model)
        b = existing_b if existing_b is not None else self._empty_bucket()
        b_values = self._compute_bucket_update(
            b, prompt_tokens, completion_tokens, total_tokens, cached_tokens, cache_write_tokens, prompt_chars
        )

        bt = day["by_call_type"]
        existing_c = bt.get(call_type)
        c = existing_c if existing_c is not None else self._empty_bucket()
        c_values = self._compute_bucket_update(
            c, prompt_tokens, completion_tokens, total_tokens, cached_tokens, cache_write_tokens, prompt_chars
        )

        if existing_day is None:
            self._delta_daily[today] = day
        day["total_prompt_tokens"] = new_day_prompt
        day["total_completion_tokens"] = new_day_completion
        day["total_tokens"] = new_day_total
        day["cached_tokens"] = new_day_cached
        day["cache_write_tokens"] = new_day_cache_write
        day["total_prompt_chars"] = new_day_chars
        day["call_count"] = new_day_calls
        day["error_count"] = new_day_errors

        if existing_b is None:
            bm[model] = b
        self._write_bucket(b, b_values)

        if existing_c is None:
            bt[call_type] = c
        self._write_bucket(c, c_values)

        self._delta_records.append(rec)
        self._dirty = True

    def _drain_pending_locked(self) -> None:
        """Apply deferred usage records queued while ``self._lock`` was held."""
        pending = getattr(self, "_pending_records", None)
        if not pending:
            return
        while True:
            try:
                entry = pending.popleft()
            except IndexError:
                break
            try:
                self._apply_record_locked(*entry)
            except Exception as exc:
                logger.warning("Token tracker: failed to apply deferred record (dropping entry): %s", exc)

    def _record_impl(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        call_type: str = "unknown",
        source: str = "",
        success: bool = True,
        prompt_chars: int = 0,
        cache_write_tokens: int = 0,
        *,
        defer_if_locked: bool = False,
    ) -> None:
        model = model or "unknown"
        prompt_tokens = prompt_tokens or 0
        completion_tokens = completion_tokens or 0
        total_tokens = total_tokens or 0
        cached_tokens = cached_tokens or 0
        cache_write_tokens = cache_write_tokens or 0
        prompt_chars = prompt_chars or 0

        today = date.today().isoformat()

        rec = {
            "ts": time.time(),
            "model": model,
            "pt": prompt_tokens,
            "ct": completion_tokens,
            "tt": total_tokens,
            "cch": cached_tokens,
            "pch": prompt_chars,
            "type": call_type,
            "src": source,
            "ok": success,
        }
        if cache_write_tokens > 0:
            rec["cwr"] = cache_write_tokens

        entry = (
            today,
            model,
            prompt_tokens,
            completion_tokens,
            total_tokens,
            cached_tokens,
            call_type,
            success,
            rec,
            prompt_chars,
            cache_write_tokens,
        )

        if defer_if_locked:
            pending = getattr(self, "_pending_records", None)
            if pending is None:
                pending = deque()
                self._pending_records = pending
            pending.append(entry)
            # Generator-exit cleanup can run synchronously on a thread already holding
            # ``self._lock``; avoid self-deadlock on the non-reentrant lock and leave
            # the queued entry to be drained by the next lock holder / reader / save.
            if self._lock.acquire(blocking=False):
                try:
                    self._drain_pending_locked()
                finally:
                    self._lock.release()
            return

        with self._lock:
            self._drain_pending_locked()
            self._apply_record_locked(*entry)

    def _record_deferrable(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        call_type: str = "unknown",
        source: str = "",
        success: bool = True,
        prompt_chars: int = 0,
        cache_write_tokens: int = 0,
    ) -> None:
        """Record usage without blocking if ``self._lock`` is already held."""
        self._record_impl(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            call_type=call_type,
            source=source,
            success=success,
            prompt_chars=prompt_chars,
            cache_write_tokens=cache_write_tokens,
            defer_if_locked=True,
        )

    def record(
        self,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cached_tokens: int = 0,
        call_type: str = "unknown",
        source: str = "",
        success: bool = True,
        prompt_chars: int = 0,
        cache_write_tokens: int = 0,
    ):
        """Record token usage of one LLM call. Thread-safe.

        Data first goes into the in-memory delta, persisted by the periodic save.

        Args:
            prompt_tokens: total prompt tokens (including the cached part)
            completion_tokens: generated tokens
            total_tokens: prompt + completion
            cached_tokens: the cache-hit part of the prompt (OpenAI prompt_tokens_details.cached_tokens)
            cache_write_tokens: prompt tokens written into provider KV cache
                (DashScope prompt_tokens_details & Anthropic cache_creation_input_tokens)
            prompt_chars: input characters for char-billed SKUs. Use this for TTS / ASR /
                embedding-by-char endpoints whose pricing unit is characters,
                not tokens — keeps the token aggregates clean.
        """
        self._record_impl(
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            call_type=call_type,
            source=source,
            success=success,
            prompt_chars=prompt_chars,
            cache_write_tokens=cache_write_tokens,
            defer_if_locked=False,
        )

    def get_stats(self, days: int = 7) -> dict:
        """Return usage statistics for the last N days.

        Reads the disk file + merges the in-memory not-yet-persisted delta; modifies nothing.
        """
        # Read disk (atomic_write_json ensures file consistency without a file lock)
        disk_data = self._load_file(self._storage_path)
        if not disk_data:
            disk_data = self._empty_file_data()

        merged_daily = disk_data.get("daily_stats", {})
        all_records = disk_data.get("recent_records", [])

        # Merge in-memory deltas not yet persisted
        with self._lock:
            self._drain_pending_locked()
            for day_key, day_delta in self._delta_daily.items():
                if day_key not in merged_daily:
                    merged_daily[day_key] = _deep_copy_day(day_delta)
                else:
                    _merge_day_stats(merged_daily[day_key], day_delta)
            all_records = all_records + list(self._delta_records)

        # Filter by days and enrich read-only copies with cache hit rates and module rollups
        today = date.today()
        daily = {}
        for i in range(days):
            d = (today - timedelta(days=i)).isoformat()
            if d in merged_daily:
                daily[d] = _enrich_day_view(merged_daily[d])

        # Deduplicate recent_records
        unique_records = self._dedupe_records(all_records)

        return {
            "daily_stats": daily,
            "recent_records": unique_records[-20:],
            "summary": _summarize_daily_views(daily),
        }

    def get_today_stats(self) -> dict:
        """Return today's usage statistics."""
        disk_data = self._load_file(self._storage_path)
        if not disk_data:
            disk_data = self._empty_file_data()

        today = date.today().isoformat()
        raw_day = disk_data.get("daily_stats", {}).get(today)
        merged = _deep_copy_day(raw_day) if raw_day is not None else self._empty_day()

        # Merge in-memory deltas
        with self._lock:
            self._drain_pending_locked()
            if today in self._delta_daily:
                _merge_day_stats(merged, self._delta_daily[today])

        return {"date": today, "stats": _enrich_day_view(merged)}

    def record_app_start(self, process: str = "main_server"):
        """Record the client startup event (app_start).

        Used for DAU statistics, counted separately from LLM calls.
        Guaranteed to report only once per process lifetime (thread-safe).

        Besides the old ``record(call_type='app_start')`` path (the dashboard's
        by_call_type still uses it), also emits an instrument event ``session_start``
        and stashes the start time on self so _atexit_save can compute session_end's
        duration.
        """
        with self._lock:
            if self._has_recorded_app_start:
                return
            self._has_recorded_app_start = True
            self._session_start_ts = time.time()
            self._session_process = process
            self._session_msg_count = 0  # New session starts; reset turn count

        # New instrumentation: sparse events go to local events.jsonl for diagnostics, while counters
        # use remote aggregation (dashboard DAU / total sessions). Events include context fields
        # and are not yet integrated into remote reporting; counters are aggregate numbers sent through the 60s channel.
        try:
            from utils.instrument import event as _instr_event, counter as _instr_counter
            _instr_event("session_start", process=process)
            _instr_counter("session_start", process=process)
        except Exception:
            # Instrumentation failures must not block startup: the existing record() path below has already run,
            # so DAU remains countable through by_call_type='app_start', without losing users.
            pass

        self.record(
            model="app_start",
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            cached_tokens=0,
            call_type="app_start",
            source="",
            success=True,
        )

        # Startup snapshot: current proactive-chat/privacy settings. Record only in main_server to avoid multiple processes
        # (agent/memory_server also call record_app_start) counting the same settings three times.
        # Settings are user-facing, making the main process the natural owner.
        if process == "main_server":
            record_settings_state()
            # Avatar type usage (live2d / vrm / mmd / pngtuber); same main_server-only rule as above.
            record_avatar_state()

    def note_first_user_message(self, input_type: str = "text"):
        """Record the user's first message within this process (a key D1-funnel milestone).

        Recorded once per process lifetime (thread-safe). Distinguishes two kinds of D1 churn:
        - first_message_sent counter: the user actually "spoke" — absence = installed,
          opened, left without speaking (onboarding / configuration obstacles)
        - time_to_first_message_sec histogram: time from app start to first message.
          Stuck on config / character choice / mic permission = long; seconds = smooth onboarding

        input_type: text / voice (low-cardinality)
        """
        with self._lock:
            if self._first_user_message_recorded:
                return
            self._first_user_message_recorded = True
            anchor = self._session_start_ts

        try:
            from utils.instrument import counter as _c, histogram as _h
            _c("first_message_sent", input_type=input_type)
            if anchor > 0:
                _h("time_to_first_message_sec", max(0.0, time.time() - anchor))
        except Exception:
            # Instrumentation failure must not block user-message processing
            pass

    def note_user_message(self, input_type: str = "text"):
        """Called for every user message (unlike note_first_user_message, which records only the first).

        - emits the ``user_message_sent`` counter (input_type dim): sum = total chat
          turns; sliced by input_type = voice/text modality share
        - accumulates this session's turn count ``_session_msg_count``; at session_end
          emits the ``session_turn_count`` histogram (including 0 = zero-message session)

        Callers must ensure each real user message calls this exactly once (see core.py:
        only at the text-side on_user_message entry and the true voice-message point,
        avoiding the openclaw handoff reuse path).
        input_type: text / voice (low-cardinality)
        """
        with self._lock:
            self._session_msg_count += 1
        try:
            from utils.instrument import counter as _c
            _c("user_message_sent", input_type=input_type)
        except Exception:
            # Instrumentation failure must not block user-message processing
            pass

    def note_core_loop_completed(self):
        """The user completed one core-experience loop: send message → get reply → hear speech. Recorded once per process.

        Counted only after the user has sent a message (_first_user_message_recorded=True) —
        purely proactive-triggered speech doesn't count as "the user actively experienced
        the core loop".

        The key distinguishing signal for D1 churn analysis:
        - has first_message_sent but no core_loop_completed = the user spoke but never
          heard a reply (stuck on LLM failure / TTS failure / too slow) →
          first-experience-obstacle churn
        - has core_loop_completed = fully experienced the product core; later churn is
          more likely "tried it, didn't like it" (a product-value problem) — entirely
          different operational responses for the two kinds
        """
        with self._lock:
            if self._core_loop_recorded:
                return
            if not self._first_user_message_recorded:
                return  # The user has not spoken yet, so this is not a user-initiated core loop
            self._core_loop_recorded = True

        try:
            from utils.instrument import counter as _c
            _c("core_loop_completed")
        except Exception:
            # Instrumentation is best-effort; _core_loop_recorded is already set, so losing one count
            # does not break idempotency and must not affect the caller (audio-delivery path).
            pass

    def has_completed_core_loop(self) -> bool:
        """Whether the user has completed a core-experience loop in this process (send → reply → speech).

        For error instrumentation sites to set the ``before_first_loop`` dimension:
        False = the error happened before the user experienced the product core =
        first-experience-obstacle churn (most worth saving); True = an error after
        experiencing the core, where churn is more likely a product-value problem.
        Different operational responses.
        """
        return self._core_loop_recorded
