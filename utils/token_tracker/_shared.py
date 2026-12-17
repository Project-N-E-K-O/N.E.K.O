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
"""Shared token-tracker persistence primitives."""

import copy
import os
import time
from contextlib import contextmanager
from pathlib import Path
from utils.logger_config import get_module_logger

logger = get_module_logger("utils.token_tracker")

def _deep_copy_day(day: dict) -> dict:
    """Deep-copy one day's statistics."""
    return copy.deepcopy(day)


def _compute_cache_hit_rate(prompt_tokens: int, cached_tokens: int) -> float:
    """Compute cache hit rate in [0.0, 1.0] for prompt and cached token counts."""
    if prompt_tokens <= 0:
        return 0.0
    clamped = max(0, min(cached_tokens, prompt_tokens))
    return clamped / prompt_tokens


_TASK_AGENT_COMPACT_TYPES = frozenset({
    "task_agent_compact",
    "task_agent_precompact",
    "task_agent_messenger_compact",
})
_TASK_AGENT_SPACE_DECISION_TYPES = frozenset({
    "task_agent_review",
    "task_agent_archive",
    "task_agent_consolidate",
    "task_agent_session_draft",
    "task_agent_orchestrate",
    "task_agent_under_way",
    "task_agent_answer_choice",
    "task_agent_goal_evaluate",
})
_CONVERSATION_TYPES = frozenset({
    "conversation",
    "conversation_realtime",
    "conversation_realtime_gemini",
    "long_response_summary",
    "main",
    "chat",
    "direct_chat",
    "voice",
})
_MEMORY_TYPES = frozenset({
    "memory",
    "summary",
    "emotion",
    "recognition",
    "correction",
    "embedding",
    "rerank",
    "vision",
})
_PROACTIVE_TYPES = frozenset({
    "proactive",
    "greeting",
    "activity_enrichment",
    "topic_deep_search",
})


def classify_call_type_module(call_type: str) -> str:
    """Map a raw ``call_type`` string into a stable top-level module bucket."""
    ct = str(call_type or "").strip().lower()
    if not ct:
        return "other"
    if ct in _TASK_AGENT_COMPACT_TYPES:
        return "task_agent_compact"
    if ct in _TASK_AGENT_SPACE_DECISION_TYPES:
        return "task_agent_space_decision"
    if ct == "task_agent" or ct.startswith("task_agent_") or ct == "agent" or ct.startswith("agent_"):
        return "task_agent"
    if ct in _CONVERSATION_TYPES or ct.startswith("conversation_"):
        return "conversation"
    if ct in _MEMORY_TYPES or ct.startswith("memory_"):
        return "memory"
    if ct in _PROACTIVE_TYPES or ct.startswith(("proactive_", "activity_")):
        return "proactive"
    if ct.startswith(("plugin", "gateway")):
        return "plugin"
    if ct in ("tts", "asr") or ct.startswith(("tts_", "asr_")):
        return "speech"
    if ct == "app_start":
        return "system"
    return "other"


def _empty_enriched_bucket() -> dict:
    return {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "prompt_chars": 0,
        "call_count": 0,
        "cache_hit_rate": 0.0,
    }


def _enrich_day_view(day: dict) -> dict:
    """Return a deep-copied day snapshot augmented with ``cache_hit_rate`` and ``by_module``."""
    view = _deep_copy_day(day)
    view.setdefault("cache_write_tokens", 0)
    view["cache_hit_rate"] = _compute_cache_hit_rate(
        int(view.get("total_prompt_tokens", 0) or 0),
        int(view.get("cached_tokens", 0) or 0),
    )

    for map_key in ("by_model", "by_call_type"):
        buckets = view.get(map_key)
        if not isinstance(buckets, dict):
            view[map_key] = {}
            continue
        for bucket in buckets.values():
            if not isinstance(bucket, dict):
                continue
            bucket.setdefault("cache_write_tokens", 0)
            bucket["cache_hit_rate"] = _compute_cache_hit_rate(
                int(bucket.get("prompt_tokens", 0) or 0),
                int(bucket.get("cached_tokens", 0) or 0),
            )

    by_module: dict[str, dict] = {}
    for ct, bucket in view.get("by_call_type", {}).items():
        if not isinstance(bucket, dict):
            continue
        mod = classify_call_type_module(ct)
        agg = by_module.setdefault(mod, _empty_enriched_bucket())
        for k in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "cached_tokens",
            "cache_write_tokens",
            "prompt_chars",
            "call_count",
        ):
            agg[k] += int(bucket.get(k, 0) or 0)
    for agg in by_module.values():
        agg["cache_hit_rate"] = _compute_cache_hit_rate(agg["prompt_tokens"], agg["cached_tokens"])
    view["by_module"] = by_module
    return view


def _summarize_daily_views(daily: dict[str, dict]) -> dict:
    """Aggregate enriched day views across a requested stats window."""
    totals = {
        "total_prompt_tokens": 0,
        "total_completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "cache_write_tokens": 0,
        "total_prompt_chars": 0,
        "call_count": 0,
        "error_count": 0,
    }
    by_module: dict[str, dict] = {}
    for day in daily.values():
        if not isinstance(day, dict):
            continue
        for k in totals:
            totals[k] += int(day.get(k, 0) or 0)
        for mod, bucket in day.get("by_module", {}).items():
            if not isinstance(bucket, dict):
                continue
            agg = by_module.setdefault(mod, _empty_enriched_bucket())
            for k in (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "cached_tokens",
                "cache_write_tokens",
                "prompt_chars",
                "call_count",
            ):
                agg[k] += int(bucket.get(k, 0) or 0)
    for agg in by_module.values():
        agg["cache_hit_rate"] = _compute_cache_hit_rate(agg["prompt_tokens"], agg["cached_tokens"])
    return {
        **totals,
        "cache_hit_rate": _compute_cache_hit_rate(
            totals["total_prompt_tokens"],
            totals["cached_tokens"],
        ),
        "by_module": by_module,
    }


def _merge_day_stats(target: dict, source: dict):
    """Accumulate source's statistics into target (modifying target in place)."""
    for k in ("total_prompt_tokens", "total_completion_tokens", "total_tokens",
              "cached_tokens", "cache_write_tokens", "total_prompt_chars", "call_count", "error_count"):
        target[k] = target.get(k, 0) + source.get(k, 0)

    # by_model
    t_bm = target.setdefault("by_model", {})
    for model, bucket in source.get("by_model", {}).items():
        if model not in t_bm:
            t_bm[model] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                           "cached_tokens": 0, "cache_write_tokens": 0, "prompt_chars": 0, "call_count": 0}
        for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                  "cached_tokens", "cache_write_tokens", "prompt_chars", "call_count"):
            t_bm[model][k] = t_bm[model].get(k, 0) + bucket.get(k, 0)

    # by_call_type
    t_bt = target.setdefault("by_call_type", {})
    for ct, bucket in source.get("by_call_type", {}).items():
        if ct not in t_bt:
            t_bt[ct] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
                        "cached_tokens": 0, "cache_write_tokens": 0, "prompt_chars": 0, "call_count": 0}
        for k in ("prompt_tokens", "completion_tokens", "total_tokens",
                  "cached_tokens", "cache_write_tokens", "prompt_chars", "call_count"):
            t_bt[ct][k] = t_bt[ct].get(k, 0) + bucket.get(k, 0)

@contextmanager
def _file_lock(lock_path: Path, timeout: float = 10.0):
    """File-system based cross-process mutex.

    Atomically creates the lock file with O_CREAT | O_EXCL, ensuring only one process
    holds the lock at a time. PID + timestamp are written into the lock file for
    stale-lock detection after timeouts.
    """
    fd: int | None = None
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            # Write the PID for debugging.
            os.write(fd, f"{os.getpid()},{time.time()}".encode())
            break
        except (FileExistsError, PermissionError, OSError):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    # Cleanup is best-effort after a failed lock-file write.
                    pass
                fd = None
                try:
                    os.unlink(str(lock_path))
                except OSError:
                    # Another process may already have removed the partial lock.
                    pass
            # Detect stale locks (held over 30 seconds, treated as crash residue).
            try:
                lock_age = time.time() - os.path.getmtime(str(lock_path))
                if lock_age > 30:
                    try:
                        os.unlink(str(lock_path))
                    except OSError:
                        # Concurrent stale-lock cleanup may win this race.
                        pass
                    continue
            except OSError:
                # The lock can disappear while its age is being inspected.
                pass

            if time.monotonic() >= deadline:
                logger.warning("Token tracker: file lock timeout, force removing stale lock")
                try:
                    os.unlink(str(lock_path))
                except OSError:
                    time.sleep(0.1)
                raise TimeoutError(f"file lock timeout after {timeout}s: {lock_path}")

            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                # Releasing the lock file below remains the final cleanup path.
                pass
        for _retry in range(3):
            try:
                os.unlink(str(lock_path))
                break
            except OSError:
                if _retry < 2:
                    time.sleep(0.05)
