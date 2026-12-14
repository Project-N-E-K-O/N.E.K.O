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
"""Model-level tracker and frontend alert delivery for background summary failures.

Background recent-history compression (``app.memory_server.review``) keeps a
per-character, per-fingerprint backoff counter so changing dialogue gets fresh
retries. When the configured ``memory`` model itself is broken (bad API key,
quota exhausted, invalid model/endpoint, or persistent transport failures), a
continuously chatting user keeps changing the tail fingerprint and would never
hit dead-letter.

This module lives in ``utils/`` (L1) so ``memory/``, ``main_logic/``,
``app/memory_server/``, and ``app/main_server/`` can all share it without
violating module layering:

* Tracks a model-level consecutive failure state independent of tail
  fingerprints, keyed to a hash of the active ``memory`` tier config so any
  config change immediately resets stale failure state and cooldowns.
* Classifies summary LLM exceptions and config problems into stable
  machine-readable reason codes.
* Delivers alerts through an in-process notice sink in merged single-process
  mode (mirroring ``utils.legacy_vision.register_notice_sink``), or exposes the
  latest active alert for split-process settlement responses only when no
  in-process sink is registered (avoiding duplicate toasts in merged mode).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from utils.http.url import endpoint_identity

logger = logging.getLogger(__name__)

# Stable machine-readable failure reason codes.
REASON_AUTH_OR_QUOTA = "auth_or_quota"
REASON_MODEL_OR_ENDPOINT = "model_or_endpoint"
REASON_RATE_LIMIT_OR_NETWORK = "rate_limit_or_network"
REASON_INVALID_OUTPUT = "invalid_output"
REASON_PERSIST_FAILED = "persist_failed"

VALID_FAILURE_REASONS = frozenset(
    {
        REASON_AUTH_OR_QUOTA,
        REASON_MODEL_OR_ENDPOINT,
        REASON_RATE_LIMIT_OR_NETWORK,
        REASON_INVALID_OUTPUT,
        REASON_PERSIST_FAILED,
    }
)
NON_RETRYABLE_REASONS = frozenset(
    {
        REASON_AUTH_OR_QUOTA,
        REASON_MODEL_OR_ENDPOINT,
    }
)
TRANSIENT_OR_OUTPUT_REASONS = frozenset(
    {
        REASON_RATE_LIMIT_OR_NETWORK,
        REASON_INVALID_OUTPUT,
        REASON_PERSIST_FAILED,
    }
)

# Status codes translated by static/locales/*.json -> errors.<CODE>.
ALERT_CONFIG_ERROR = "MEMORY_SUMMARY_CONFIG_ERROR"
ALERT_FAILED_REPEATEDLY = "MEMORY_SUMMARY_FAILED_REPEATEDLY"
ALERT_HARD_CAP_TRIMMED = "MEMORY_SUMMARY_HARD_CAP_TRIMMED"

# Single-language English fallbacks for prominent notices when i18n is not ready yet.
ALERT_FALLBACK_MESSAGES: dict[str, str] = {
    ALERT_CONFIG_ERROR: (
        "Background memory summary failed due to an API key, quota, or model configuration issue. "
        "Please check your memory model settings."
    ),
    ALERT_FAILED_REPEATEDLY: (
        "Background memory summary has failed repeatedly. "
        "Older chat history is kept uncompressed for now and will retry later."
    ),
    ALERT_HARD_CAP_TRIMMED: (
        "Background memory summary failed and recent history reached the safety limit, "
        "so the oldest uncompressed messages were trimmed."
    ),
}

REPEATED_FAILURE_THRESHOLD = 3
DEFAULT_ALERT_COOLDOWN_SECONDS = 600.0


class SummaryConfigError(ValueError):
    """Raised when the configured memory model tier is missing required fields."""


# Per-call failure capture channel so callers like review.py can observe
# structured failure reasons without altering compress_history's 3-arg contract.
_SUMMARY_FAILURE_SINK: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "_summary_failure_sink",
    default=None,
)


@contextlib.contextmanager
def capture_summary_failure(target: Optional[dict[str, Any]] = None):
    """Capture structured summary failure metadata within the current async task."""
    bucket: dict[str, Any] = target if target is not None else {}
    token = _SUMMARY_FAILURE_SINK.set(bucket)
    try:
        yield bucket
    finally:
        _SUMMARY_FAILURE_SINK.reset(token)


def record_captured_summary_failure(
    reason: str,
    *,
    stage: Optional[str] = None,
    status_code: Optional[int] = None,
    error_type: Optional[str] = None,
    failure_out: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Write structured failure metadata to explicit ``failure_out`` and active capture context."""
    normalized = reason if reason in VALID_FAILURE_REASONS else REASON_INVALID_OUTPUT
    payload: dict[str, Any] = {"reason": normalized}
    if stage:
        payload["stage"] = stage
    if status_code is not None:
        payload["status_code"] = status_code
    if error_type:
        payload["error_type"] = error_type
    if failure_out is not None:
        failure_out.clear()
        failure_out.update(payload)
    sink = _SUMMARY_FAILURE_SINK.get()
    if sink is not None and sink is not failure_out:
        sink.clear()
        sink.update(payload)
    return payload


def clear_captured_summary_failure(failure_out: Optional[dict[str, Any]] = None) -> None:
    """Clear any captured failure metadata after a summary attempt succeeds."""
    if failure_out is not None:
        failure_out.clear()
    sink = _SUMMARY_FAILURE_SINK.get()
    if sink is not None and sink is not failure_out:
        sink.clear()


_MISSING_CONFIG_FRAGMENTS = (
    "the api_key client option must be set",
    "api_key client option",
    "api_key must be set",
    "missing api key",
    "missing api_key",
    "empty api key",
    "empty api_key",
    "api key is required",
    "api_key is required",
    "no api key",
    "missing model",
    "empty model",
    "model is required",
    "missing base_url",
    "base_url is required",
    "base url is required",
    "missing memory model",
    "invalid url",
    "unsupported protocol",
    "request url is missing",
    "url has no host",
)

_AUTH_OR_QUOTA_FRAGMENTS = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "quota has been exhausted",
    "free allocated quota exceeded",
    "allocationquota",
    "insufficient_balance",
    "insufficient balance",
    "balance is insufficient",
    "credit balance",
    "out of credits",
    "billing",
    "payment required",
    "arrearage",
    "arrears",
    "account overdue",
    "invalid_api_key",
    "invalid api key",
    "incorrect api key",
    "incorect api key",
    "api_key_invalid",
    "api key not valid",
    "authentication_error",
    "authentication failed",
    "unauthorized",
    "permission_denied",
    "permission denied",
    "forbidden",
    "access denied",
    "invalid_token",
    "invalid token",
    "token expired",
    "欠费",
    "余额不足",
    "额度不足",
    "配额不足",
)

_MODEL_OR_ENDPOINT_FRAGMENTS = (
    "model_not_found",
    "model not found",
    "no such model",
    "unknown model",
    "invalid model",
    "invalid_model",
    "does not exist",
    "endpoint not found",
    "deployment not found",
    "deploymentnotfound",
    "not_found_error",
)

_RATE_LIMIT_OR_NETWORK_FRAGMENTS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "timed out",
    "timeout",
    "connection error",
    "connection refused",
    "connection reset",
    "temporarily unavailable",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
)

_AUTH_CLASS_NAMES = frozenset({"AuthenticationError", "PermissionDeniedError"})
_MODEL_ENDPOINT_CLASS_NAMES = frozenset({"NotFoundError", "InvalidURL", "UnsupportedProtocol"})
_NETWORK_CLASS_NAMES = frozenset(
    {
        "RateLimitError",
        "APITimeoutError",
        "APIConnectionError",
        "InternalServerError",
        "ServiceUnavailableError",
        "OverloadedError",
        "ReadTimeout",
        "ConnectTimeout",
        "WriteTimeout",
        "PoolTimeout",
        "ConnectError",
        "NetworkError",
        "RemoteProtocolError",
        "TransportError",
        "TimeoutException",
    }
)


def extract_http_status(exc: BaseException) -> Optional[int]:
    """Return an integer HTTP status code attached to ``exc``, if present."""
    status = getattr(exc, "status_code", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None) if response is not None else None
    if isinstance(status, int) and not isinstance(status, bool):
        return status
    return None


def _extract_error_text(exc: BaseException) -> str:
    parts = [str(exc)]
    for attr in ("code", "type"):
        val = getattr(exc, attr, None)
        if val:
            parts.append(str(val))
    body = getattr(exc, "body", None)
    if body is not None:
        try:
            parts.append(json.dumps(body, ensure_ascii=False))
        except (TypeError, ValueError):
            parts.append(str(body))
    return " ".join(parts).lower()


def classify_summary_config_error(api_config: Optional[dict[str, Any]]) -> Optional[str]:
    """Return an English error message when ``api_config`` is missing required fields."""
    if not isinstance(api_config, dict):
        return "missing memory model config"
    model = str(api_config.get("model") or "").strip()
    base_url = str(api_config.get("base_url") or "").strip()
    api_key = str(api_config.get("api_key") or "").strip()
    provider_type = str(api_config.get("provider_type") or "").strip().lower()
    api_type = str(api_config.get("api_type") or "").strip().lower()
    is_custom = bool(api_config.get("is_custom"))

    if not model:
        return "missing memory model name"
    if provider_type != "chatgpt" and not base_url:
        return "missing memory model base_url"
    if provider_type != "chatgpt" and api_type != "free" and not is_custom and not api_key:
        return "missing memory model api_key"
    return None


def classify_summary_exception(exc: BaseException) -> str:
    """Classify an exception from summary LLM creation or invocation into a stable reason code."""
    if isinstance(exc, SummaryConfigError):
        return REASON_MODEL_OR_ENDPOINT
    if isinstance(exc, KeyError) and exc.args and str(exc.args[0]) in {"model", "base_url", "api_key"}:
        return REASON_MODEL_OR_ENDPOINT

    cls_name = type(exc).__name__
    status = extract_http_status(exc)
    text = _extract_error_text(exc)

    if status in (401, 402, 403) or cls_name in _AUTH_CLASS_NAMES:
        return REASON_AUTH_OR_QUOTA

    if any(fragment in text for fragment in _MISSING_CONFIG_FRAGMENTS):
        return REASON_MODEL_OR_ENDPOINT

    # Check quota/billing/auth fragments before HTTP 429 because some providers
    # (notably OpenAI and DashScope) report quota/billing exhaustion using status 429 or 400.
    if any(fragment in text for fragment in _AUTH_OR_QUOTA_FRAGMENTS):
        return REASON_AUTH_OR_QUOTA

    if status == 404 or cls_name in _MODEL_ENDPOINT_CLASS_NAMES:
        return REASON_MODEL_OR_ENDPOINT

    if any(fragment in text for fragment in _MODEL_OR_ENDPOINT_FRAGMENTS):
        return REASON_MODEL_OR_ENDPOINT

    if status is not None and (status in (408, 429) or 500 <= status < 600):
        return REASON_RATE_LIMIT_OR_NETWORK

    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return REASON_RATE_LIMIT_OR_NETWORK

    try:
        from utils.llm_client.retry import chat_retry_error_types

        retry_types = chat_retry_error_types()
        if retry_types and isinstance(exc, retry_types):
            return REASON_RATE_LIMIT_OR_NETWORK
    except Exception:
        pass

    try:
        import httpx

        if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
            return REASON_MODEL_OR_ENDPOINT
        if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
            return REASON_RATE_LIMIT_OR_NETWORK
    except Exception:
        pass

    if cls_name in _NETWORK_CLASS_NAMES or any(
        fragment in text for fragment in _RATE_LIMIT_OR_NETWORK_FRAGMENTS
    ):
        return REASON_RATE_LIMIT_OR_NETWORK

    if isinstance(exc, (json.JSONDecodeError, ValueError, TypeError)):
        return REASON_INVALID_OUTPUT

    return REASON_RATE_LIMIT_OR_NETWORK


def compute_memory_config_signature(api_config: Optional[dict[str, Any]]) -> str:
    """Compute a non-reversible hash of the current memory tier route."""
    if not isinstance(api_config, dict):
        return ""
    provider_type = str(api_config.get("provider_type") or "").strip().lower()
    api_protocol = str(api_config.get("api_protocol") or "").strip().lower()
    model = str(api_config.get("model") or "").strip()
    base_url = endpoint_identity(str(api_config.get("base_url") or ""))
    api_key = str(api_config.get("api_key") or "")
    payload = json.dumps(
        [provider_type, api_protocol, model, base_url, api_key],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


async def aget_memory_config_signature(config_manager: Any) -> str:
    """Resolve the current memory-tier config signature without blocking the event loop."""
    if config_manager is None:
        return ""
    try:
        aget = getattr(config_manager, "aget_model_api_config", None)
        if callable(aget):
            cfg = await aget("memory")
            return compute_memory_config_signature(cfg if isinstance(cfg, dict) else None)
        get = getattr(config_manager, "get_model_api_config", None)
        if callable(get):
            cfg = await asyncio.to_thread(get, "memory")
            return compute_memory_config_signature(cfg if isinstance(cfg, dict) else None)
    except Exception:
        return ""
    return ""


# ---------------------------------------------------------------------------
# Process-level model failure tracker & notice sink
# ---------------------------------------------------------------------------
_lock = threading.Lock()
_consecutive_failures: int = 0
_reason: Optional[str] = None
_last_error_at: Optional[str] = None
_first_error_at: Optional[str] = None
_affected_characters: set[str] = set()
_dead_letter_characters: set[str] = set()
_hard_cap_trimmed_at: Optional[str] = None
_config_signature: str = ""
_alert_cooldown_seconds: float = DEFAULT_ALERT_COOLDOWN_SECONDS
_last_alert_monotonic: dict[tuple[str, str], float] = {}
_alert_seq: int = 0
_active_alert: Optional[dict[str, Any]] = None
_notice_sink: Optional[Callable[[str], Any]] = None
_pending_notice_tasks: set[asyncio.Task[Any]] = set()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clear_failure_state_locked() -> None:
    global _consecutive_failures, _reason, _last_error_at, _first_error_at
    global _hard_cap_trimmed_at, _active_alert
    _consecutive_failures = 0
    _reason = None
    _last_error_at = None
    _first_error_at = None
    _affected_characters.clear()
    _dead_letter_characters.clear()
    _hard_cap_trimmed_at = None
    _active_alert = None
    _last_alert_monotonic.clear()


def _reconcile_config_locked(config_signature: str) -> bool:
    """Reset failure state and cooldowns immediately when the memory tier config changes."""
    global _config_signature
    sig = str(config_signature or "").strip()
    if not sig:
        return False
    if _config_signature and sig != _config_signature:
        _clear_failure_state_locked()
        _config_signature = sig
        return True
    if not _config_signature:
        _config_signature = sig
    return False


def register_notice_sink(sink: Optional[Callable[[str], Any]]) -> None:
    """Install the in-process callable that delivers summary alerts to the frontend.

    Mirrors ``utils.legacy_vision.register_notice_sink``. ``sink`` receives a
    JSON status string ``{"code": ..., "details": ...}`` and may return an
    awaitable; it is scheduled on the running loop and never awaited by callers.
    When a sink is registered (merged single-process mode), split-process HTTP
    settlement responses omit ``summary_alert`` to avoid duplicate toasts.
    """
    global _notice_sink
    with _lock:
        _notice_sink = sink


def has_notice_sink() -> bool:
    """Return whether an in-process frontend notice sink is currently registered."""
    with _lock:
        return _notice_sink is not None


def _dispatch_to_notice_sink(alert: dict[str, Any]) -> None:
    with _lock:
        sink = _notice_sink
    if sink is None:
        return
    message = json.dumps(
        {"code": alert["code"], "details": alert.get("details") or {}},
        ensure_ascii=False,
    )
    try:
        result = sink(message)
    except Exception as exc:  # noqa: BLE001 - alert delivery must never break summary flow
        logger.debug("memory summary alert notice sink failed: %s", exc)
        return
    if result is not None and hasattr(result, "__await__"):
        try:
            loop = asyncio.get_running_loop()
            task = asyncio.ensure_future(result, loop=loop)
        except RuntimeError:
            close = getattr(result, "close", None)
            if callable(close):
                close()
            return
        _pending_notice_tasks.add(task)

        def _done(finished: asyncio.Task[Any]) -> None:
            _pending_notice_tasks.discard(finished)
            if finished.cancelled():
                return
            exc = finished.exception()
            if exc is not None:
                logger.debug("memory summary alert async sink raised: %s", exc)

        task.add_done_callback(_done)


def _maybe_arm_alert_locked(
    alert_code: str,
    reason_key: str,
    details: dict[str, Any],
    *,
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    global _alert_seq, _active_alert
    mono = time.monotonic() if now_monotonic is None else float(now_monotonic)
    dedupe_key = (alert_code, reason_key)
    last = _last_alert_monotonic.get(dedupe_key)
    if last is not None and (mono - last) < _alert_cooldown_seconds:
        return None
    _last_alert_monotonic[dedupe_key] = mono
    _alert_seq += 1
    alert = {
        "seq": _alert_seq,
        "code": alert_code,
        "details": dict(details),
    }
    _active_alert = alert
    return {
        "seq": alert["seq"],
        "code": alert["code"],
        "details": dict(alert["details"]),
    }


def has_summary_failure_state() -> bool:
    """Fast O(1) check used on healthy success paths to avoid unnecessary config reads."""
    with _lock:
        return bool(
            _consecutive_failures
            or _reason is not None
            or _affected_characters
            or _dead_letter_characters
            or _hard_cap_trimmed_at is not None
            or _active_alert is not None
            or _last_alert_monotonic
        )


def reconcile_config_signature(config_signature: str) -> bool:
    """Reset failure state immediately if the active memory config signature changed."""
    with _lock:
        return _reconcile_config_locked(config_signature)


def record_summary_failure(
    lanlan_name: str,
    reason: str,
    *,
    entered_dead_letter: bool = False,
    config_signature: str = "",
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Record one background summary failure across fingerprints and emit alert if due."""
    global _consecutive_failures, _reason, _last_error_at, _first_error_at

    normalized = reason if reason in VALID_FAILURE_REASONS else REASON_INVALID_OUTPUT
    now_iso = _utc_now_iso()
    emit_payload: Optional[dict[str, Any]] = None

    with _lock:
        _reconcile_config_locked(config_signature)
        _consecutive_failures += 1
        _reason = normalized
        if _first_error_at is None:
            _first_error_at = now_iso
        _last_error_at = now_iso
        if lanlan_name:
            _affected_characters.add(str(lanlan_name))
        if entered_dead_letter and lanlan_name:
            _dead_letter_characters.add(str(lanlan_name))

        alert_code: Optional[str] = None
        if normalized in NON_RETRYABLE_REASONS:
            if _consecutive_failures >= 1:
                alert_code = ALERT_CONFIG_ERROR
        elif _consecutive_failures >= REPEATED_FAILURE_THRESHOLD or entered_dead_letter:
            alert_code = ALERT_FAILED_REPEATEDLY

        if alert_code is not None:
            emit_payload = _maybe_arm_alert_locked(
                alert_code,
                normalized,
                {
                    "reason": normalized,
                    "consecutive_failures": _consecutive_failures,
                },
                now_monotonic=now_monotonic,
            )

    if emit_payload is not None:
        _dispatch_to_notice_sink(emit_payload)
    return emit_payload


def record_hard_cap_trimmed(
    lanlan_name: str,
    *,
    dropped_count: int = 0,
    config_signature: str = "",
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Record that hard-cap fallback dropped uncompressed messages and emit a dedicated alert."""
    global _hard_cap_trimmed_at

    now_iso = _utc_now_iso()
    emit_payload: Optional[dict[str, Any]] = None
    with _lock:
        _reconcile_config_locked(config_signature)
        _hard_cap_trimmed_at = now_iso
        if lanlan_name:
            _affected_characters.add(str(lanlan_name))
        reason_key = _reason or ""
        details: dict[str, Any] = {}
        if reason_key:
            details["reason"] = reason_key
        if dropped_count > 0:
            details["dropped_count"] = int(dropped_count)
        emit_payload = _maybe_arm_alert_locked(
            ALERT_HARD_CAP_TRIMMED,
            reason_key,
            details,
            now_monotonic=now_monotonic,
        )

    if emit_payload is not None:
        _dispatch_to_notice_sink(emit_payload)
    return emit_payload


def record_summary_success(*, config_signature: str = "") -> None:
    """Clear active failure, dead-letter, and cooldown state after any successful summary."""
    global _config_signature
    with _lock:
        _clear_failure_state_locked()
        sig = str(config_signature or "").strip()
        if sig:
            _config_signature = sig


def get_split_process_summary_alert(*, config_signature: str = "") -> Optional[dict[str, Any]]:
    """Return the active alert for HTTP settlement replies only in split-process mode.

    Returns ``None`` whenever an in-process notice sink is registered (merged
    single-process desktop mode) so users never receive duplicate toasts.
    """
    with _lock:
        _reconcile_config_locked(config_signature)
        if _notice_sink is not None or _active_alert is None:
            return None
        return {
            "seq": _active_alert["seq"],
            "code": _active_alert["code"],
            "details": dict(_active_alert.get("details") or {}),
        }


def get_summary_health(*, config_signature: str = "") -> dict[str, Any]:
    """Return a read-only, secret-free summary health snapshot."""
    with _lock:
        _reconcile_config_locked(config_signature)
        active = (
            {
                "seq": _active_alert["seq"],
                "code": _active_alert["code"],
                "details": dict(_active_alert.get("details") or {}),
            }
            if _active_alert is not None
            else None
        )
        dead_letter_count = len(_dead_letter_characters)
        healthy = (
            _consecutive_failures == 0
            and dead_letter_count == 0
            and active is None
        )
        return {
            "healthy": healthy,
            "consecutive_failures": _consecutive_failures,
            "reason": _reason,
            "last_error_at": _last_error_at,
            "first_error_at": _first_error_at,
            "dead_letter_count": dead_letter_count,
            "affected_characters": sorted(_affected_characters),
            "hard_cap_trimmed_at": _hard_cap_trimmed_at,
            "active_alert": active,
        }


def _reset_for_tests(*, cooldown_seconds: float = DEFAULT_ALERT_COOLDOWN_SECONDS) -> None:
    """Reset module state for isolated unit tests."""
    global _config_signature, _alert_cooldown_seconds, _alert_seq, _notice_sink
    with _lock:
        _clear_failure_state_locked()
        _config_signature = ""
        _alert_cooldown_seconds = float(cooldown_seconds)
        _alert_seq = 0
        _notice_sink = None
    _pending_notice_tasks.clear()
