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

"""Free agent daily quota mixin.

Local counting of the free agent model daily quota (requests, non-cached input
tokens, and output tokens; cache-read hits are unlimited) plus the throttled
quota-exceeded frontend notifier.

The quota lock, notifier slot and limits are class attributes on the
assembled ``ConfigManager`` (single owner); methods below resolve them
late through the package facade.
"""
import asyncio
import contextlib
import errno
import inspect
import json
import math
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from utils.file_utils import atomic_write_json

from ._shared import logger

QUOTA_REASON_REQUESTS = "requests"
QUOTA_REASON_INPUT_TOKENS = "input_tokens"
QUOTA_REASON_OUTPUT_TOKENS = "output_tokens"

_AGENT_QUOTA_FILE_LOCK_TIMEOUT_S = 10.0


@contextlib.contextmanager
def _agent_quota_file_lock(quota_path: Path):
    """Cross-process exclusive lock guarding ``agent_quota.json`` read-modify-write.

    Multi-process deployments write ``agent_quota.json`` from both ``main_server``
    (card assist) and ``agent_server`` (NekoPower and plugin model gateway).
    Acquiring this OS lock on a sibling ``.lock`` file inside ``_agent_quota_lock``
    serializes concurrent read-modify-write cycles across processes as well as threads.
    """
    lock_path = quota_path.with_name(f"{quota_path.name}.lock")
    handle = None
    locked = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+b")
        fd = handle.fileno()
        deadline = time.monotonic() + _AGENT_QUOTA_FILE_LOCK_TIMEOUT_S
        sleep_s = 0.005
        if sys.platform == "win32":
            import msvcrt

            retry_errnos = (errno.EACCES, errno.EDEADLK)
        else:
            import fcntl

            retry_errnos = (errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES)
        while True:
            try:
                if sys.platform == "win32":
                    handle.seek(0)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError as exc:
                if exc.errno not in retry_errnos and not isinstance(exc, (BlockingIOError, PermissionError)):
                    raise
                if time.monotonic() >= deadline:
                    logger.warning("Timed out waiting for agent quota file lock %s; proceeding unlocked", lock_path)
                    break
                time.sleep(sleep_s)
                sleep_s = min(0.05, sleep_s * 1.5)
    except Exception as exc:
        logger.warning("Failed to acquire agent quota file lock %s: %s", lock_path, exc)
    try:
        yield
    finally:
        if handle is not None:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except Exception as exc:
                    logger.debug("Failed to release agent quota file lock %s: %s", lock_path, exc)
            try:
                handle.close()
            except Exception:
                # Best-effort handle cleanup after unlocking; never mask the caller's result or error.
                pass


def _safe_nonneg_int(value: Any) -> int:
    """Coerce a finite non-boolean numeric value to a non-negative integer, else 0."""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return 0
        return max(0, int(value))
    if isinstance(value, str):
        try:
            parsed = int(value.strip())
        except ValueError:
            return 0
        return max(0, parsed)
    return 0


def _usage_mapping(usage: Any) -> dict[str, Any] | None:
    """Return a plain dict view of a usage payload without mutating or tokenizing."""
    if usage is None:
        return None
    if isinstance(usage, dict):
        return usage
    data: dict[str, Any] = {}
    if hasattr(usage, "model_dump"):
        try:
            dumped = usage.model_dump()
            if isinstance(dumped, dict):
                data.update(dumped)
        except Exception:
            # Fall back to model_extra / attribute inspection when model_dump fails.
            pass
        extra = getattr(usage, "model_extra", None)
        if isinstance(extra, dict):
            data.update(extra)
    elif hasattr(usage, "__dict__"):
        for k, v in vars(usage).items():
            if not k.startswith("_"):
                data[k] = v
    return data or None


def extract_billable_tokens(usage: Any) -> tuple[int, int]:
    """Extract ``(non_cached_input_tokens, output_tokens)`` from provider usage metadata.

    Reads only upstream-reported integer usage counters (zero local tokenization).
    Cache-read hits are never counted toward the daily input token limit across
    all supported provider shapes:

    - Anthropic native (``input_tokens`` already excludes ``cache_read_input_tokens``
      and ``cache_creation_input_tokens``): bills ``input_tokens + cache_write``
      without subtracting ``cache_read_input_tokens``.
    - OpenAI Chat Completions / Responses / StepFun / DeepSeek / plugin-normalized
      (``prompt_tokens`` or ``input_tokens`` includes cached reads): subtracts
      ``cached_tokens`` / ``prompt_cache_hit_tokens`` from prompt tokens, clamped
      at zero.
    - NekoPower normalized ``UsageEvent`` (``input`` / ``output`` / ``cache_write`` /
      ``cache_read``): bills ``input + cache_write`` and ``output``.
    """
    data = _usage_mapping(usage)
    if not data:
        return 0, 0

    has_input_tokens = data.get("input_tokens") is not None
    has_prompt_tokens = data.get("prompt_tokens") is not None
    has_anthropic_cache_keys = any(
        data.get(k) is not None
        for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "cache_creation")
    )
    has_openai_cache_keys = (
        _usage_mapping(data.get("input_tokens_details")) is not None
        or _usage_mapping(data.get("prompt_tokens_details")) is not None
        or any(
            data.get(k) is not None
            for k in ("cached_tokens", "prompt_cache_hit_tokens", "cached_content_token_count")
        )
    )

    if has_input_tokens and (has_anthropic_cache_keys or not has_openai_cache_keys):
        # Anthropic shape: input_tokens excludes cache reads and cache writes.
        fresh = _safe_nonneg_int(data.get("input_tokens"))
        cache_write = _safe_nonneg_int(data.get("cache_creation_input_tokens"))
        if cache_write <= 0:
            creation = _usage_mapping(data.get("cache_creation"))
            if creation:
                cache_write = (
                    _safe_nonneg_int(creation.get("ephemeral_5m_input_tokens"))
                    + _safe_nonneg_int(creation.get("ephemeral_1h_input_tokens"))
                )
        non_cached_input = fresh + cache_write
        raw_out = data.get("output_tokens") if data.get("output_tokens") is not None else data.get("completion_tokens")
        return non_cached_input, _safe_nonneg_int(raw_out)

    if has_prompt_tokens or has_input_tokens:
        # OpenAI / Responses / StepFun / DeepSeek / plugin-normalized shape:
        # prompt_tokens (or input_tokens) includes cached read tokens.
        raw_prompt = _safe_nonneg_int(
            data.get("prompt_tokens") if has_prompt_tokens else data.get("input_tokens")
        )
        cached = 0
        for details_key in ("prompt_tokens_details", "input_tokens_details"):
            details = _usage_mapping(data.get(details_key))
            if details and details.get("cached_tokens") is not None:
                cached = _safe_nonneg_int(details.get("cached_tokens"))
                break
        if cached == 0:
            fallback_keys = (
                ("cached_tokens", "prompt_cache_hit_tokens", "cached_content_token_count")
                if has_input_tokens
                else (
                    "cached_tokens",
                    "prompt_cache_hit_tokens",
                    "cached_content_token_count",
                    "cache_read_input_tokens",
                )
            )
            for top_key in fallback_keys:
                if data.get(top_key) is not None:
                    cached = _safe_nonneg_int(data.get(top_key))
                    break
        non_cached_input = max(0, raw_prompt - cached)
        raw_out = data.get("completion_tokens") if data.get("completion_tokens") is not None else data.get("output_tokens")
        return non_cached_input, _safe_nonneg_int(raw_out)

    # NekoPower UsageEvent shape: {"input", "output", "cache_read", "cache_write"}.
    if any(k in data for k in ("input", "output", "cache_write")):
        non_cached_input = _safe_nonneg_int(data.get("input")) + _safe_nonneg_int(data.get("cache_write"))
        output = _safe_nonneg_int(data.get("output"))
        return non_cached_input, output

    return 0, 0


def _invoke_quota_notifier(notifier: Any, used: int, limit: int, reason: str) -> None:
    """Invoke a registered quota-exceeded callback while staying compatible with legacy 2-arg signatures.

    Inspects the callback signature first (without calling ``notifier`` inside the
    inspection ``try`` block so exceptions raised by the callback itself never
    trigger a duplicate retry). Passes ``reason`` only when the callback explicitly
    declares a non-varargs ``reason`` parameter (keyword/positional-or-keyword as
    ``reason=...``, positional-only as 3rd positional arg), accepts ``**kwargs``, or
    requires at least 3 positional arguments; legacy callbacks with an optional 3rd
    parameter (such as ``notify(used, limit, schedule=enqueue)``) or a
    ``VAR_POSITIONAL`` parameter named ``*reason`` without ``**kwargs`` receive the
    legacy 2-arg ``(used, limit)`` call.
    """
    call_mode = "pos2"
    try:
        sig = inspect.signature(notifier)
        params = list(sig.parameters.values())
        reason_param = sig.parameters.get("reason")
        has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params)
        if reason_param is not None:
            if reason_param.kind in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                call_mode = "kw"
            elif reason_param.kind is inspect.Parameter.POSITIONAL_ONLY:
                call_mode = "pos3"
            elif has_var_kw:
                call_mode = "kw"
            else:
                call_mode = "pos2"
        elif has_var_kw:
            call_mode = "kw"
        else:
            required_positional = [
                p
                for p in params
                if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
                and p.default is inspect.Parameter.empty
            ]
            if len(required_positional) >= 3:
                call_mode = "pos3"
    except (TypeError, ValueError):
        call_mode = "pos2"

    if call_mode == "kw":
        kw: dict[str, Any] = {"reason": reason}
        notifier(used, limit, **kw)
    elif call_mode == "pos3":
        notifier(used, limit, reason)
    else:
        notifier(used, limit)


def _exceeded_dimension(
    used: int,
    request_limit: int,
    input_tokens: int,
    input_token_limit: int,
    output_tokens: int,
    output_token_limit: int,
) -> tuple[str | None, int | None, int | None]:
    """Return ``(reason, used_value, limit_value)`` for the first reached daily cap, or ``(None, None, None)``."""
    if used >= request_limit:
        return QUOTA_REASON_REQUESTS, used, request_limit
    if input_tokens >= input_token_limit:
        return QUOTA_REASON_INPUT_TOKENS, input_tokens, input_token_limit
    if output_tokens >= output_token_limit:
        return QUOTA_REASON_OUTPUT_TOKENS, output_tokens, output_token_limit
    return None, None, None


class QuotaMixin:
    """Free agent daily quota counting and notification."""

    def _get_agent_quota_path(self) -> Path:
        """Local Agent trial quota counter file path."""
        return self.config_dir / "agent_quota.json"

    def _get_free_agent_limits(self) -> tuple[int, int, int]:
        """Return ``(request_limit, input_token_limit, output_token_limit)``."""
        req_limit = max(0, int(self._free_agent_daily_limit))
        in_limit = max(0, int(self._free_agent_daily_input_token_limit))
        out_limit = max(0, int(self._free_agent_daily_output_token_limit))
        return req_limit, in_limit, out_limit

    @staticmethod
    def _load_daily_quota_state_unlocked(quota_path: Path, today: str) -> tuple[int, int, int]:
        """Read today's ``(used_requests, input_tokens, output_tokens)`` under ``_agent_quota_lock``.

        Compatible with legacy ``agent_quota.json`` files containing only ``date`` + ``used``
        or ``date`` + ``count``. Counters reset to zero on a new date.
        """
        try:
            if quota_path.exists():
                with open(quota_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    loaded_date = str(loaded.get("date") or today)
                    if loaded_date == today:
                        raw_used = loaded.get("used")
                        if raw_used is None:
                            raw_used = loaded.get("count", 0)
                        return (
                            _safe_nonneg_int(raw_used),
                            _safe_nonneg_int(loaded.get("input_tokens")),
                            _safe_nonneg_int(loaded.get("output_tokens")),
                        )
        except Exception:
            # Treat unreadable or corrupted quota files as zeroed counters for today.
            pass
        return 0, 0, 0

    @staticmethod
    def _save_daily_quota_state_unlocked(
        quota_path: Path,
        today: str,
        used: int,
        input_tokens: int,
        output_tokens: int,
    ) -> bool:
        """Persist today's daily quota counters atomically under ``_agent_quota_lock``.

        Returns True when the file was committed to disk, False on write failure.
        """
        try:
            atomic_write_json(
                quota_path,
                {
                    "date": today,
                    "used": used,
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                },
                ensure_ascii=False,
                indent=2,
            )
            return True
        except Exception as e:
            logger.warning("保存 Agent 配额计数失败: %s", e)
            return False

    @staticmethod
    def _build_quota_info(
        *,
        limited: bool,
        today: str,
        source: str,
        used: int = 0,
        request_limit: int | None = None,
        input_tokens: int = 0,
        input_token_limit: int | None = None,
        output_tokens: int = 0,
        output_token_limit: int | None = None,
        exceeded_reason: str | None = None,
        exceeded_used: int | None = None,
        exceeded_limit: int | None = None,
    ) -> dict[str, Any]:
        """Build a backwards-compatible quota info dictionary."""
        if not limited:
            return {
                "limited": False,
                "date": today,
                "used": 0,
                "limit": None,
                "remaining": None,
                "input_tokens": 0,
                "input_token_limit": None,
                "input_token_remaining": None,
                "output_tokens": 0,
                "output_token_limit": None,
                "output_token_remaining": None,
                "exceeded": False,
                "exceeded_reason": None,
                "exceeded_used": None,
                "exceeded_limit": None,
                "source": source or "",
            }
        req_lim = int(request_limit or 0)
        in_lim = int(input_token_limit or 0)
        out_lim = int(output_token_limit or 0)
        return {
            "limited": True,
            "date": today,
            "used": used,
            "limit": req_lim,
            "remaining": max(0, req_lim - used),
            "input_tokens": input_tokens,
            "input_token_limit": in_lim,
            "input_token_remaining": max(0, in_lim - input_tokens),
            "output_tokens": output_tokens,
            "output_token_limit": out_lim,
            "output_token_remaining": max(0, out_lim - output_tokens),
            "exceeded": exceeded_reason is not None,
            "exceeded_reason": exceeded_reason,
            "exceeded_used": exceeded_used,
            "exceeded_limit": exceeded_limit,
            "source": source or "",
        }

    @classmethod
    def register_quota_exceeded_notifier(cls, notifier) -> None:
        """Register the "free Agent quota exhausted" notification callback (process-level, registered by agent_server at startup).

        ``notifier(used: int, limit: int, reason: str = "requests")`` (or legacy
        2-argument ``notifier(used: int, limit: int)``) is invoked when the quota
        is exhausted, **at most once every 10 seconds** (see the throttling in
        ``_maybe_notify_quota_exceeded``). The callback itself must be non-blocking
        — it is invoked synchronously right after releasing ``_agent_quota_lock``
        and the quota file lock, and should normally just do one cross-thread
        schedule.
        """
        cls._quota_exceeded_notifier = notifier

    def _maybe_notify_quota_exceeded(
        self,
        used: int,
        limit: int,
        reason: str = QUOTA_REASON_REQUESTS,
    ) -> None:
        """On quota exhaustion, fire the registered frontend notification callback with throttling (at most once per _quota_notify_interval_s seconds)."""
        # Late-bound: class-level shared state (single owner) lives on the
        # assembled ConfigManager; resolve it through the package facade.
        from utils.config_manager import ConfigManager

        notifier = ConfigManager._quota_exceeded_notifier
        if notifier is None:
            return
        now = time.monotonic()
        with ConfigManager._quota_notify_lock:
            last = ConfigManager._quota_notify_last_monotonic
            if last and (now - last) < ConfigManager._quota_notify_interval_s:
                return
            ConfigManager._quota_notify_last_monotonic = now
        try:
            _invoke_quota_notifier(notifier, used, limit, reason)
        except Exception as e:
            logger.debug("配额耗尽通知回调失败: %s", e)

    def get_agent_quota_status(
        self,
        *,
        metered: bool | None = None,
        notify_if_exceeded: bool = False,
    ) -> dict[str, Any]:
        """Read-only snapshot of today's free Agent daily quota status."""
        from utils.config_manager import ConfigManager

        is_metered = self.is_agent_free() if metered is None else bool(metered)
        if not is_metered:
            return self._build_quota_info(limited=False, today=date.today().isoformat(), source="")

        req_limit, in_limit, out_limit = self._get_free_agent_limits()
        quota_path = self._get_agent_quota_path()
        with ConfigManager._agent_quota_lock:
            if quota_path.exists():
                with _agent_quota_file_lock(quota_path):
                    today = date.today().isoformat()
                    used, input_tokens, output_tokens = self._load_daily_quota_state_unlocked(quota_path, today)
            else:
                today = date.today().isoformat()
                used, input_tokens, output_tokens = 0, 0, 0
        reason, exc_used, exc_limit = _exceeded_dimension(
            used, req_limit, input_tokens, in_limit, output_tokens, out_limit
        )
        if notify_if_exceeded and reason is not None and exc_used is not None and exc_limit is not None:
            self._maybe_notify_quota_exceeded(exc_used, exc_limit, reason=reason)
        return self._build_quota_info(
            limited=True,
            today=today,
            source="",
            used=used,
            request_limit=req_limit,
            input_tokens=input_tokens,
            input_token_limit=in_limit,
            output_tokens=output_tokens,
            output_token_limit=out_limit,
            exceeded_reason=reason,
            exceeded_used=exc_used,
            exceeded_limit=exc_limit,
        )

    async def aget_agent_quota_status(
        self,
        *,
        metered: bool | None = None,
        notify_if_exceeded: bool = False,
    ) -> dict[str, Any]:
        """Async wrapper of ``get_agent_quota_status`` (filesystem I/O off-loop)."""
        return await asyncio.to_thread(
            self.get_agent_quota_status,
            metered=metered,
            notify_if_exceeded=notify_if_exceeded,
        )

    def reserve_agent_daily_quota(
        self,
        source: str = "",
        units: int = 1,
        minimum_units: int = 1,
    ) -> tuple[int, dict]:
        """Atomically reserve up to ``units`` while preserving a required minimum.

        When the preferred amount is unavailable but ``minimum_units`` still fits,
        only the minimum is consumed. This lets optional model work reserve the
        required primary call without a check-then-consume race.

        Metering applies only while the actual Agent model is the free one;
        callers whose own credentials are free-tier (e.g. plugin host-follow
        calls) must use ``reserve_free_daily_quota`` instead.
        """
        return self._reserve_daily_quota(source, units, minimum_units, metered=self.is_agent_free())

    def reserve_free_daily_quota(
        self,
        source: str = "",
        units: int = 1,
        minimum_units: int = 1,
    ) -> tuple[int, dict]:
        """Reserve against the shared free daily allowance unconditionally.

        The caller has already established that the credentials it will use are
        the built-in free tier; the separately configured Agent model must not
        gate that decision. Shares the same counter, lock and limit as
        ``reserve_agent_daily_quota``.
        """
        return self._reserve_daily_quota(source, units, minimum_units, metered=True)

    def _reserve_daily_quota(
        self,
        source: str,
        units: int,
        minimum_units: int,
        *,
        metered: bool,
    ) -> tuple[int, dict]:
        requested_units = max(1, int(units or 1))
        required_units = max(0, min(requested_units, int(minimum_units or 0)))

        from utils.config_manager import ConfigManager

        if not metered:
            return requested_units, self._build_quota_info(
                limited=False, today=date.today().isoformat(), source=source
            )

        req_limit, in_limit, out_limit = self._get_free_agent_limits()
        self.ensure_config_directory()
        quota_path = self._get_agent_quota_path()
        notify_payload: tuple[int, int, str] | None = None
        with ConfigManager._agent_quota_lock, _agent_quota_file_lock(quota_path):
            today = date.today().isoformat()
            used, input_tokens, output_tokens = self._load_daily_quota_state_unlocked(quota_path, today)
            available = max(0, req_limit - used)

            rejection_reason: str | None = None
            rejection_used: int | None = None
            rejection_limit: int | None = None

            if (required_units and available < required_units) or (not required_units and available < requested_units):
                rejection_reason = QUOTA_REASON_REQUESTS
                rejection_used = used
                rejection_limit = req_limit
            elif input_tokens >= in_limit:
                rejection_reason = QUOTA_REASON_INPUT_TOKENS
                rejection_used = input_tokens
                rejection_limit = in_limit
            elif output_tokens >= out_limit:
                rejection_reason = QUOTA_REASON_OUTPUT_TOKENS
                rejection_used = output_tokens
                rejection_limit = out_limit

            if rejection_reason is not None:
                reserved = 0
                if required_units and rejection_used is not None and rejection_limit is not None:
                    notify_payload = (rejection_used, rejection_limit, rejection_reason)
                result_info = self._build_quota_info(
                    limited=True,
                    today=today,
                    source=source,
                    used=used,
                    request_limit=req_limit,
                    input_tokens=input_tokens,
                    input_token_limit=in_limit,
                    output_tokens=output_tokens,
                    output_token_limit=out_limit,
                    exceeded_reason=rejection_reason,
                    exceeded_used=rejection_used,
                    exceeded_limit=rejection_limit,
                )
            else:
                if available >= requested_units:
                    reserved = requested_units
                elif required_units and available >= required_units:
                    reserved = required_units
                else:
                    reserved = 0

                effective_used = used
                if reserved:
                    next_used = used + reserved
                    if self._save_daily_quota_state_unlocked(
                        quota_path, today, next_used, input_tokens, output_tokens
                    ):
                        effective_used = next_used

                post_reason, post_used, post_limit = _exceeded_dimension(
                    effective_used, req_limit, input_tokens, in_limit, output_tokens, out_limit
                )
                result_info = self._build_quota_info(
                    limited=True,
                    today=today,
                    source=source,
                    used=effective_used,
                    request_limit=req_limit,
                    input_tokens=input_tokens,
                    input_token_limit=in_limit,
                    output_tokens=output_tokens,
                    output_token_limit=out_limit,
                    exceeded_reason=post_reason,
                    exceeded_used=post_used,
                    exceeded_limit=post_limit,
                )

        if notify_payload is not None:
            self._maybe_notify_quota_exceeded(notify_payload[0], notify_payload[1], reason=notify_payload[2])
        return reserved, result_info

    def _record_daily_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage: Any = None,
        source: str = "",
        metered: bool,
    ) -> dict[str, Any]:
        """Accumulate billable non-cached input and output tokens into today's quota state."""
        from utils.config_manager import ConfigManager

        if not metered:
            return self._build_quota_info(limited=False, today=date.today().isoformat(), source=source)

        extracted_in, extracted_out = extract_billable_tokens(usage) if usage is not None else (0, 0)
        add_in = _safe_nonneg_int(input_tokens) + extracted_in
        add_out = _safe_nonneg_int(output_tokens) + extracted_out

        req_limit, in_limit, out_limit = self._get_free_agent_limits()
        if add_in == 0 and add_out == 0:
            quota_path = self._get_agent_quota_path()
            with ConfigManager._agent_quota_lock:
                if quota_path.exists():
                    with _agent_quota_file_lock(quota_path):
                        today = date.today().isoformat()
                        used, cur_in, cur_out = self._load_daily_quota_state_unlocked(quota_path, today)
                else:
                    today = date.today().isoformat()
                    used, cur_in, cur_out = 0, 0, 0
            reason, exc_used, exc_limit = _exceeded_dimension(
                used, req_limit, cur_in, in_limit, cur_out, out_limit
            )
            return self._build_quota_info(
                limited=True,
                today=today,
                source=source,
                used=used,
                request_limit=req_limit,
                input_tokens=cur_in,
                input_token_limit=in_limit,
                output_tokens=cur_out,
                output_token_limit=out_limit,
                exceeded_reason=reason,
                exceeded_used=exc_used,
                exceeded_limit=exc_limit,
            )

        self.ensure_config_directory()
        quota_path = self._get_agent_quota_path()
        notify_payload: tuple[int, int, str] | None = None
        with ConfigManager._agent_quota_lock, _agent_quota_file_lock(quota_path):
            today = date.today().isoformat()
            used, prev_in, prev_out = self._load_daily_quota_state_unlocked(quota_path, today)
            new_in = prev_in + add_in
            new_out = prev_out + add_out
            saved = self._save_daily_quota_state_unlocked(quota_path, today, used, new_in, new_out)
            if saved:
                effective_in, effective_out = new_in, new_out
                # Notify once on the edge where this call pushes a token dimension across its cap.
                # Throttling in _maybe_notify_quota_exceeded prevents burst spam across concurrent calls.
                if prev_in < in_limit <= new_in:
                    notify_payload = (new_in, in_limit, QUOTA_REASON_INPUT_TOKENS)
                elif prev_out < out_limit <= new_out:
                    notify_payload = (new_out, out_limit, QUOTA_REASON_OUTPUT_TOKENS)
            else:
                # Disk commit failed: never notify or report uncommitted counters as persisted.
                effective_in, effective_out = prev_in, prev_out

            reason, exc_used, exc_limit = _exceeded_dimension(
                used, req_limit, effective_in, in_limit, effective_out, out_limit
            )
            result_info = self._build_quota_info(
                limited=True,
                today=today,
                source=source,
                used=used,
                request_limit=req_limit,
                input_tokens=effective_in,
                input_token_limit=in_limit,
                output_tokens=effective_out,
                output_token_limit=out_limit,
                exceeded_reason=reason,
                exceeded_used=exc_used,
                exceeded_limit=exc_limit,
            )

        if notify_payload is not None:
            self._maybe_notify_quota_exceeded(notify_payload[0], notify_payload[1], reason=notify_payload[2])
        return result_info

    def record_agent_daily_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage: Any = None,
        source: str = "",
    ) -> dict[str, Any]:
        """Record billable tokens for the free Agent model (gated by ``is_agent_free()``)."""
        return self._record_daily_tokens(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage=usage,
            source=source,
            metered=self.is_agent_free(),
        )

    async def arecord_agent_daily_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage: Any = None,
        source: str = "",
    ) -> dict[str, Any]:
        """Async wrapper of ``record_agent_daily_tokens`` (filesystem I/O off-loop)."""
        return await asyncio.to_thread(
            self.record_agent_daily_tokens,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage=usage,
            source=source,
        )

    def record_free_daily_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage: Any = None,
        source: str = "",
    ) -> dict[str, Any]:
        """Record billable tokens against the shared free daily allowance unconditionally."""
        return self._record_daily_tokens(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage=usage,
            source=source,
            metered=True,
        )

    async def arecord_free_daily_tokens(
        self,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage: Any = None,
        source: str = "",
    ) -> dict[str, Any]:
        """Async wrapper of ``record_free_daily_tokens`` (filesystem I/O off-loop)."""
        return await asyncio.to_thread(
            self.record_free_daily_tokens,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage=usage,
            source=source,
        )

    def consume_agent_daily_quota(self, source: str = "", units: int = 1) -> tuple[bool, dict]:
        """Consume the Agent model daily quota (only effective when the actual Agent model is free-agent-model). The quota is not enforced locally alone; local counting just reduces useless requests and saves network bandwidth.

        Returns:
            (ok, info)
            info:
              - limited: bool
              - date: YYYY-MM-DD
              - used: int
              - limit: int | None
              - remaining: int | None
              - input_tokens: int
              - input_token_limit: int | None
              - input_token_remaining: int | None
              - output_tokens: int
              - output_token_limit: int | None
              - output_token_remaining: int | None
              - exceeded: bool
              - exceeded_reason: str | None
              - exceeded_used: int | None
              - exceeded_limit: int | None
              - source: str
        """
        if units <= 0:
            units = 1
        reserved, info = self.reserve_agent_daily_quota(
            source=source,
            units=units,
            minimum_units=units,
        )
        return reserved == units, info

    async def areserve_agent_daily_quota(
        self,
        source: str = "",
        units: int = 1,
        minimum_units: int = 1,
    ) -> tuple[int, dict]:
        """Async wrapper of ``reserve_agent_daily_quota``."""
        return await asyncio.to_thread(
            self.reserve_agent_daily_quota,
            source,
            units,
            minimum_units,
        )

    async def aconsume_agent_daily_quota(self, source: str = "", units: int = 1) -> tuple[bool, dict]:
        """Async wrapper of ``consume_agent_daily_quota``.

        The sync version must not run directly on the event loop (open+fsync blocks).
        """
        return await asyncio.to_thread(self.consume_agent_daily_quota, source, units)

    def consume_free_daily_quota(self, source: str = "", units: int = 1) -> tuple[bool, dict]:
        """Consume the shared free daily allowance regardless of the Agent model.

        For callers holding built-in free-tier credentials of their own (plugin
        host-follow calls); see ``reserve_free_daily_quota``.
        """
        if units <= 0:
            units = 1
        reserved, info = self.reserve_free_daily_quota(source=source, units=units, minimum_units=units)
        return reserved == units, info

    async def aconsume_free_daily_quota(self, source: str = "", units: int = 1) -> tuple[bool, dict]:
        """Async wrapper of ``consume_free_daily_quota`` (filesystem I/O off-loop)."""
        return await asyncio.to_thread(self.consume_free_daily_quota, source, units)
