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
from collections import deque
import contextlib
import contextvars
from dataclasses import dataclass, field
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
import uuid
import weakref
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from utils.http.url import endpoint_identity

logger = logging.getLogger(__name__)

# Stable machine-readable failure reason codes.
REASON_AUTH_OR_QUOTA = "auth_or_quota"
REASON_MODEL_OR_ENDPOINT = "model_or_endpoint"
REASON_RATE_LIMIT_OR_NETWORK = "rate_limit_or_network"
REASON_INVALID_REQUEST = "invalid_request"
REASON_INVALID_OUTPUT = "invalid_output"
REASON_PERSIST_FAILED = "persist_failed"

VALID_FAILURE_REASONS = frozenset(
    {
        REASON_AUTH_OR_QUOTA,
        REASON_MODEL_OR_ENDPOINT,
        REASON_RATE_LIMIT_OR_NETWORK,
        REASON_INVALID_REQUEST,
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
        REASON_INVALID_REQUEST,
        REASON_INVALID_OUTPUT,
        REASON_PERSIST_FAILED,
    }
)

# Status codes translated by static/locales/*.json -> errors.<CODE>.
ALERT_CONFIG_ERROR = "MEMORY_SUMMARY_CONFIG_ERROR"
ALERT_FAILED_REPEATEDLY = "MEMORY_SUMMARY_FAILED_REPEATEDLY"
ALERT_HARD_CAP_TRIMMED = "MEMORY_SUMMARY_HARD_CAP_TRIMMED"

# Recoverable outage alerts that should be withdrawn once summary succeeds again.
# Historical hard-cap trims are intentionally excluded so users still see that
# older uncompressed messages were dropped.
RECOVERABLE_ALERT_CODES = frozenset({ALERT_CONFIG_ERROR, ALERT_FAILED_REPEATEDLY})
RECOVERABLE_PROMINENT_NOTICE_CODES = frozenset(
    f"errors.{code}" for code in RECOVERABLE_ALERT_CODES
)

# Single-language English fallbacks for prominent notices when i18n is not ready yet.
ALERT_FALLBACK_MESSAGES: dict[str, str] = {
    ALERT_CONFIG_ERROR: (
        "Background memory summary failed due to an API key, quota, or model configuration issue. "
        "Please check your memory model settings."
    ),
    ALERT_FAILED_REPEATEDLY: (
        "Background memory summary has failed repeatedly. "
        "Older messages are kept uncompressed and summarization will retry on new conversation "
        "or after updating memory model settings."
    ),
    ALERT_HARD_CAP_TRIMMED: (
        "Background memory summary failed and recent history reached the safety limit, "
        "so the oldest uncompressed messages were trimmed."
    ),
}

REPEATED_FAILURE_THRESHOLD = 3
DEFAULT_ALERT_COOLDOWN_SECONDS = 600.0
_MAX_SPLIT_PROCESS_ALERTS = 16
_PROCESS_INSTANCE_ID: str = uuid.uuid4().hex[:12]


class SummaryConfigError(ValueError):
    """Raised when the configured memory model tier is missing required fields."""


class SummaryConfigReadError(RuntimeError):
    """Raised when strict reading of ``core_config.json`` fails transiently."""


# Per-call capture channels so callers like review.py can observe structured
# failure metadata and the exact config signature used by the summary LLM
# without altering compress_history's 3-arg contract.
_SUMMARY_FAILURE_SINK: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "_summary_failure_sink",
    default=None,
)
_SUMMARY_CONFIG_SIG_SINK: contextvars.ContextVar[Optional[list[str]]] = contextvars.ContextVar(
    "_summary_config_sig_sink",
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


@contextlib.contextmanager
def capture_summary_config_signature():
    """Capture the memory-tier config signature actually used by summary LLM creation."""
    box: list[str] = [""]
    token = _SUMMARY_CONFIG_SIG_SINK.set(box)
    try:
        yield box
    finally:
        _SUMMARY_CONFIG_SIG_SINK.reset(token)


def record_captured_summary_config_signature(config_signature: str) -> None:
    """Record the config signature used when instantiating a summary LLM client."""
    sig = str(config_signature or "").strip()
    if not sig:
        return
    box = _SUMMARY_CONFIG_SIG_SINK.get()
    if box is not None:
        box[0] = sig


def get_captured_summary_config_signature() -> str:
    """Return the memory-tier config signature captured in the current async task, if any."""
    box = _SUMMARY_CONFIG_SIG_SINK.get()
    return box[0] if box else ""


def record_captured_summary_failure(
    reason: str,
    *,
    stage: Optional[str] = None,
    status_code: Optional[int] = None,
    error_type: Optional[str] = None,
    config_signature: Optional[str] = None,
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
    sig = str(config_signature or "").strip()
    if sig:
        payload["config_signature"] = sig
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


_MISSING_API_KEY_FRAGMENTS = (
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
)

_MISSING_CONFIG_FRAGMENTS = (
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

_EXPLICIT_QUOTA_EXHAUSTED_FRAGMENTS = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "quota has been exhausted",
    "free allocated quota exceeded",
    "allocationquota",
    "insufficient_balance",
    "insufficient balance",
    "balance is insufficient",
    "credit balance is too low",
    "out of credits",
    "billing_hard_limit",
    "billing hard limit",
    "billing_not_active",
    "billing not active",
    "billing disabled",
    "billing_disabled",
    "arrearage",
    "arrears",
    "account overdue",
    "欠费",
    "余额不足",
    "额度不足",
    "配额不足",
)

_EXPLICIT_API_KEY_4XX_FRAGMENTS = (
    "invalid_api_key",
    "invalid api key",
    "incorrect api key",
    "incorect api key",
    "api_key_invalid",
    "api key not valid",
)

_EXPLICIT_MODEL_4XX_FRAGMENTS = (
    "model_not_found",
    "model not found",
    "no such model",
    "unknown model",
    "invalid model",
    "invalid_model",
    "endpoint not found",
    "deployment not found",
    "deploymentnotfound",
)

_STRUCTURED_MODEL_OR_ENDPOINT_CODES = frozenset(
    {
        "model_not_found",
        "invalid_model",
        "deploymentnotfound",
    }
)

_AUTH_OR_QUOTA_FRAGMENTS = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "quota has been exhausted",
    "quota exceeded",
    "free allocated quota exceeded",
    "allocationquota",
    "insufficient_balance",
    "insufficient balance",
    "balance is insufficient",
    "credit balance",
    "out of credits",
    "billing_hard_limit",
    "billing hard limit",
    "billing_not_active",
    "billing not active",
    "billing limit",
    "billing disabled",
    "billing_disabled",
    "billing account",
    "check your plan and billing",
    "account is not active",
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

_RATE_LIMIT_429_TEXT_FRAGMENTS = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "requests per minute",
    "tokens per minute",
    "requests per second",
    "tokens per second",
)
_RATE_LIMIT_429_UNIT_RE = re.compile(r"\b(?:rpm|tpm|qps)\b")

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
_INVALID_REQUEST_CLASS_NAMES = frozenset({"BadRequestError", "UnprocessableEntityError"})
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


_STRUCTURED_QUOTA_OR_AUTH_CODES = frozenset(
    {
        "insufficient_quota",
        "billing_hard_limit_reached",
        "billing_not_active",
        "account_deactivated",
        "insufficient_balance",
        "arrearage",
        "throttling.allocationquota",
        "allocationquota",
        "allocationquota.freetieronly",
        "invalid_api_key",
        "authentication_error",
        "permission_error",
        "permission_denied",
    }
)

_STRUCTURED_RATE_LIMIT_CODES = frozenset(
    {
        "rate_limit_exceeded",
        "rate_limit",
        "rate_limit_error",
        "too_many_requests",
        "throttling",
        "throttling.ratequota",
        "throttling.burstrate",
        "requests_per_minute_limit_exceeded",
        "tokens_per_minute_limit_exceeded",
    }
)


def _extract_structured_error_codes(exc: BaseException) -> set[str]:
    codes: set[str] = set()

    def _add(val: Any) -> None:
        if isinstance(val, str):
            norm = val.strip().lower()
            if norm:
                codes.add(norm)

    for attr in ("code", "type"):
        _add(getattr(exc, attr, None))

    body = getattr(exc, "body", None)
    if isinstance(body, str) and body.lstrip().startswith("{"):
        try:
            body = json.loads(body)
        except (TypeError, ValueError):
            body = None
    if isinstance(body, dict):
        for key in ("code", "type", "error_code"):
            _add(body.get(key))
        nested = body.get("error")
        if isinstance(nested, dict):
            for key in ("code", "type", "error_code"):
                _add(nested.get(key))
    return codes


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
    api_type = str(api_config.get("api_type") or "").strip().lower()
    api_protocol = str(api_config.get("api_protocol") or "").strip().lower()
    is_custom = bool(api_config.get("is_custom"))
    is_chatgpt_oauth = _is_chatgpt_oauth_config(api_config)

    if not model:
        return "missing memory model name"
    if not is_chatgpt_oauth and not base_url:
        return "missing memory model base_url"
    if (
        not is_chatgpt_oauth
        and api_type != "free"
        and api_protocol != "free"
        and not is_custom
        and not api_key
    ):
        return "missing memory model api_key"
    return None


TRANSIENT_CHATGPT_AUTH_CODES: frozenset[str] = frozenset(
    {
        "temporarily_unavailable",
        "server_error",
    }
)


def classify_summary_exception(exc: BaseException) -> str:
    """Classify an exception from summary LLM creation or invocation into a stable reason code."""
    if isinstance(exc, SummaryConfigError):
        msg = str(exc).lower()
        if "api_key" in msg or "api key" in msg:
            return REASON_AUTH_OR_QUOTA
        return REASON_MODEL_OR_ENDPOINT
    if isinstance(exc, SummaryConfigReadError):
        return REASON_RATE_LIMIT_OR_NETWORK
    if isinstance(exc, KeyError) and exc.args:
        missing_key = str(exc.args[0])
        if missing_key == "api_key":
            return REASON_AUTH_OR_QUOTA
        if missing_key in {"model", "base_url"}:
            return REASON_MODEL_OR_ENDPOINT

    cls_name = type(exc).__name__
    status = extract_http_status(exc)
    text = _extract_error_text(exc)
    structured_codes = _extract_structured_error_codes(exc)

    # ChatGPT OAuth token_request preserves transient OAuth server error codes
    # ("temporarily_unavailable", "server_error") on ChatGPTAuthError whose
    # default status_code is 401; classify them as retryable network/service
    # failures instead of user credential errors.
    if cls_name == "ChatGPTAuthError":
        auth_code = str(getattr(exc, "code", "") or "").strip().lower()
        if auth_code in TRANSIENT_CHATGPT_AUTH_CODES or bool(
            structured_codes & TRANSIENT_CHATGPT_AUTH_CODES
        ):
            return REASON_RATE_LIMIT_OR_NETWORK

    if status in (401, 402, 403) or cls_name in _AUTH_CLASS_NAMES:
        return REASON_AUTH_OR_QUOTA

    # Explicit HTTP 408 / 5xx responses (e.g. 408 "billing service timed out",
    # 503 "billing service temporarily unavailable", or 503 "missing model")
    # must retain transient retryable semantics instead of matching broad
    # missing-config/billing/model substrings.
    if status == 408 or (status is not None and 500 <= status < 600):
        return REASON_RATE_LIMIT_OR_NETWORK

    # For HTTP 429 (and explicit RateLimitError), prefer structured error codes
    # first; without a structured code, check explicit quota-exhaustion phrasing
    # before rate-limit phrasing so "Rate limit reached: you exceeded your current
    # quota" aborts early, while transient rate-limit messages merely suggesting a
    # billing plan upgrade remain retryable.
    if status == 429 or cls_name == "RateLimitError":
        if cls_name == "ChatGPTResponseError":
            return REASON_AUTH_OR_QUOTA
        if structured_codes & _STRUCTURED_QUOTA_OR_AUTH_CODES:
            return REASON_AUTH_OR_QUOTA
        if structured_codes & _STRUCTURED_RATE_LIMIT_CODES:
            return REASON_RATE_LIMIT_OR_NETWORK
        if any(fragment in text for fragment in _EXPLICIT_QUOTA_EXHAUSTED_FRAGMENTS):
            return REASON_AUTH_OR_QUOTA
        if (
            any(fragment in text for fragment in _RATE_LIMIT_429_TEXT_FRAGMENTS)
            or _RATE_LIMIT_429_UNIT_RE.search(text)
        ):
            return REASON_RATE_LIMIT_OR_NETWORK
        if any(fragment in text for fragment in _AUTH_OR_QUOTA_FRAGMENTS):
            return REASON_AUTH_OR_QUOTA
        return REASON_RATE_LIMIT_OR_NETWORK

    # ChatGPT OAuth auth errors (401/403 with status_code stripped by ChatChatGPT,
    # invalid_grant, not signed in, missing plan scope) are non-retryable auth
    # failures. Placed after 408/5xx/429 so transient 5xx auth-server outages
    # remain retryable as rate_limit_or_network.
    if cls_name == "ChatGPTAuthError":
        return REASON_AUTH_OR_QUOTA

    if cls_name == "ChatGPTResponseError" and (
        "blocked the response" in text
        or "content_filter" in text
        or "content_policy" in text
        or "safety" in text
    ):
        return REASON_INVALID_REQUEST

    # Pure transport/timeout exception types (without an HTTP error status) must
    # precede broad text substring matching so a timeout/connect message mentioning
    # "model" or "quota" is never misclassified as a config error.
    if status is None:
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
            return REASON_RATE_LIMIT_OR_NETWORK
        try:
            import httpx2 as httpx

            if isinstance(exc, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
                return REASON_MODEL_OR_ENDPOINT
            if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
                return REASON_RATE_LIMIT_OR_NETWORK
        except Exception:
            # Optional httpx module unavailable; fall back to class-name and message heuristics.
            logger.debug("httpx lookup failed while classifying summary error", exc_info=True)
        try:
            from utils.llm_client.retry import chat_retry_error_types

            retry_types = chat_retry_error_types()
            if retry_types and isinstance(exc, retry_types):
                return REASON_RATE_LIMIT_OR_NETWORK
        except Exception:
            # Optional retry helper unavailable in stripped/test environments; fall back to class/text heuristics.
            logger.debug("chat_retry_error_types lookup failed while classifying summary error", exc_info=True)

    if status == 404 or cls_name in _MODEL_ENDPOINT_CLASS_NAMES:
        return REASON_MODEL_OR_ENDPOINT

    # For explicit deterministic HTTP 4xx (e.g. 400 / 422), only allow high-confidence
    # billing/key/model signals to override REASON_INVALID_REQUEST so ordinary content
    # moderation or bad-parameter 400s ("forbidden content", "invalid token", "does not exist")
    # never trigger false MEMORY_SUMMARY_CONFIG_ERROR alerts.
    is_explicit_client_4xx = (
        (status is not None and 400 <= status < 500 and status not in (401, 402, 403, 404, 408, 429))
        or (status is None and cls_name in _INVALID_REQUEST_CLASS_NAMES)
    )
    if is_explicit_client_4xx:
        if (
            bool(structured_codes & _STRUCTURED_QUOTA_OR_AUTH_CODES)
            or any(fragment in text for fragment in _MISSING_API_KEY_FRAGMENTS)
            or any(fragment in text for fragment in _EXPLICIT_QUOTA_EXHAUSTED_FRAGMENTS)
            or any(fragment in text for fragment in _EXPLICIT_API_KEY_4XX_FRAGMENTS)
        ):
            return REASON_AUTH_OR_QUOTA
        if (
            bool(structured_codes & _STRUCTURED_MODEL_OR_ENDPOINT_CODES)
            or any(fragment in text for fragment in _MISSING_CONFIG_FRAGMENTS)
            or any(fragment in text for fragment in _EXPLICIT_MODEL_4XX_FRAGMENTS)
        ):
            return REASON_MODEL_OR_ENDPOINT
        return REASON_INVALID_REQUEST

    if any(fragment in text for fragment in _MISSING_API_KEY_FRAGMENTS):
        return REASON_AUTH_OR_QUOTA

    if any(fragment in text for fragment in _MISSING_CONFIG_FRAGMENTS):
        return REASON_MODEL_OR_ENDPOINT

    if any(fragment in text for fragment in _AUTH_OR_QUOTA_FRAGMENTS):
        return REASON_AUTH_OR_QUOTA

    if any(fragment in text for fragment in _MODEL_OR_ENDPOINT_FRAGMENTS):
        return REASON_MODEL_OR_ENDPOINT

    if cls_name in _NETWORK_CLASS_NAMES or any(
        fragment in text for fragment in _RATE_LIMIT_OR_NETWORK_FRAGMENTS
    ):
        return REASON_RATE_LIMIT_OR_NETWORK

    if isinstance(exc, (json.JSONDecodeError, ValueError, TypeError)):
        return REASON_INVALID_OUTPUT

    return REASON_RATE_LIMIT_OR_NETWORK


def compute_memory_config_signature(
    api_config: Optional[dict[str, Any]],
    *,
    auth_revision: str = "",
) -> str:
    """Compute a non-reversible hash of the current memory tier route."""
    if not isinstance(api_config, dict):
        return ""
    provider_type = str(api_config.get("provider_type") or "").strip().lower()
    api_protocol = str(api_config.get("api_protocol") or "").strip().lower()
    model = str(api_config.get("model") or "").strip()
    base_url = endpoint_identity(str(api_config.get("base_url") or ""))
    api_key = str(api_config.get("api_key") or "")
    is_custom = bool(api_config.get("is_custom"))
    items: list[Any] = [provider_type, api_protocol, model, base_url, api_key, is_custom]
    rev = str(auth_revision or "").strip()
    if rev:
        items.append(rev)
    payload = json.dumps(
        items,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _is_chatgpt_oauth_config(api_config: Optional[dict[str, Any]]) -> bool:
    if not isinstance(api_config, dict):
        return False
    return (
        str(api_config.get("provider_type") or "").strip().lower() == "chatgpt"
        or str(api_config.get("api_protocol") or "").strip().lower() == "chatgpt"
        or str(api_config.get("subscription") or "").strip().lower() == "chatgpt"
    )


_CHATGPT_AUTH_REVISION_LOCK_TIMEOUT_SECONDS = 0.5


def _read_chatgpt_auth_revision(config_manager: Any) -> Optional[str]:
    """Read a non-sensitive ChatGPT OAuth revision token, or ``None`` on read failure."""
    local_state_dir = getattr(config_manager, "local_state_dir", None)
    if not isinstance(local_state_dir, (str, os.PathLike)):
        return ""
    oauth_path = Path(local_state_dir) / "chatgpt_oauth.json"
    if not oauth_path.exists():
        return ":0"
    try:
        from filelock import Timeout as LockTimeout
        from utils.chatgpt_auth.store import ChatGPTAuthError, CredentialStore

        store = CredentialStore(oauth_path)
        if _has_explicit_param(store.auth_revision, "lock_timeout"):
            return store.auth_revision(
                lock_timeout=_CHATGPT_AUTH_REVISION_LOCK_TIMEOUT_SECONDS,
            )
        return store.auth_revision()
    except (ChatGPTAuthError, LockTimeout, TimeoutError, OSError) as exc:
        logger.debug(
            "ChatGPT OAuth revision read failed while computing memory config signature: %s",
            exc,
        )
        return None


def compute_memory_config_signature_for_manager(
    api_config: Optional[dict[str, Any]],
    config_manager: Any = None,
) -> str:
    """Compute memory config signature, attaching ChatGPT OAuth revision when applicable."""
    if not isinstance(api_config, dict):
        return ""
    auth_rev = ""
    if _is_chatgpt_oauth_config(api_config) and config_manager is not None:
        rev = _read_chatgpt_auth_revision(config_manager)
        if rev is None:
            return ""
        auth_rev = rev
    return compute_memory_config_signature(api_config, auth_revision=auth_rev)


def _has_explicit_param(fn: Any, param_name: str) -> bool:
    if not callable(fn):
        return False
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    param = sig.parameters.get(param_name)
    return param is not None and param.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def get_strict_memory_api_config(config_manager: Any) -> Any:
    """Resolve the ``memory`` tier using strict core-config reads when supported.

    Prevents transient I/O or JSON parse failures on ``core_config.json`` from
    silently falling back to empty default keys and firing a false
    ``MEMORY_SUMMARY_CONFIG_ERROR`` alert. Missing files still resolve to the
    default config per ``get_core_config(strict=True)``.
    """
    get_core = getattr(config_manager, "get_core_config", None)
    get_model = getattr(config_manager, "get_model_api_config", None)
    if _has_explicit_param(get_core, "strict") and _has_explicit_param(get_model, "_core_config"):
        try:
            strict_core_cfg = get_core(strict=True)
        except Exception as exc:
            raise SummaryConfigReadError(
                f"Failed to read core_config.json strictly: {exc}"
            ) from exc
        if not isinstance(strict_core_cfg, dict):
            raise SummaryConfigReadError("Strict core_config read returned non-dict payload")
        return get_model("memory", _core_config=strict_core_cfg)
    return config_manager.get_model_api_config("memory")


def get_memory_config_signature(config_manager: Any) -> str:
    """Synchronously resolve the current memory-tier config signature using strict reads."""
    if config_manager is None:
        return ""
    try:
        get_core = getattr(config_manager, "get_core_config", None)
        get = getattr(config_manager, "get_model_api_config", None)

        if _has_explicit_param(get_core, "strict"):
            strict_core_cfg = get_core(strict=True)
            if not isinstance(strict_core_cfg, dict):
                return ""
            if _has_explicit_param(get, "_core_config"):
                cfg = get("memory", _core_config=strict_core_cfg)
                return compute_memory_config_signature_for_manager(
                    cfg if isinstance(cfg, dict) else None,
                    config_manager,
                )

        if callable(get):
            cfg = get("memory")
            return compute_memory_config_signature_for_manager(
                cfg if isinstance(cfg, dict) else None,
                config_manager,
            )
    except Exception:
        return ""
    return ""


async def _acompute_memory_config_signature(cfg: Any, config_manager: Any) -> str:
    if not isinstance(cfg, dict):
        return ""
    if _is_chatgpt_oauth_config(cfg) and config_manager is not None:
        return await asyncio.to_thread(
            compute_memory_config_signature_for_manager,
            cfg,
            config_manager,
        )
    return compute_memory_config_signature(cfg)


async def aget_memory_config_signature(config_manager: Any) -> str:
    """Resolve the current memory-tier config signature without blocking the event loop.

    When ``config_manager`` exposes ``get_core_config(strict=True)``, reads
    ``core_config.json`` strictly first so a transient JSON/IO read failure
    returns ``""`` instead of hashing fallback defaults and clearing an active
    failure state. When the resolved ``memory`` tier uses ChatGPT OAuth, also
    folds in the non-sensitive OAuth credential revision via a worker thread.
    """
    if config_manager is None:
        return ""
    try:
        get_core = getattr(config_manager, "get_core_config", None)
        aget = getattr(config_manager, "aget_model_api_config", None)
        get = getattr(config_manager, "get_model_api_config", None)

        if _has_explicit_param(get_core, "strict"):
            strict_core_cfg = await asyncio.to_thread(get_core, strict=True)
            if not isinstance(strict_core_cfg, dict):
                return ""
            if _has_explicit_param(aget, "core_config"):
                cfg = await aget("memory", core_config=strict_core_cfg)
                return await _acompute_memory_config_signature(cfg, config_manager)
            if _has_explicit_param(get, "_core_config"):
                cfg = await asyncio.to_thread(get, "memory", _core_config=strict_core_cfg)
                return await _acompute_memory_config_signature(cfg, config_manager)

        if callable(aget):
            cfg = await aget("memory")
            return await _acompute_memory_config_signature(cfg, config_manager)
        if callable(get):
            cfg = await asyncio.to_thread(get, "memory")
            return await _acompute_memory_config_signature(cfg, config_manager)
    except Exception:
        return ""
    return ""


# ---------------------------------------------------------------------------
# Process-level model failure tracker & notice sink
# ---------------------------------------------------------------------------


@dataclass
class _SummaryAlertState:
    consecutive_failures: int = 0
    reason: Optional[str] = None
    last_error_at: Optional[str] = None
    first_error_at: Optional[str] = None
    affected_characters: set[str] = field(default_factory=set)
    dead_letter_characters: set[str] = field(default_factory=set)
    hard_cap_trimmed_at: Optional[str] = None
    config_signature: str = ""
    config_generation: int = 0
    alert_cooldown_seconds: float = DEFAULT_ALERT_COOLDOWN_SECONDS
    last_alert_monotonic: dict[tuple[str, str], float] = field(default_factory=dict)
    alert_seq: int = 0
    clear_epoch: int = 0
    instance_id: str = field(default_factory=lambda: _PROCESS_INSTANCE_ID)
    active_alert: Optional[dict[str, Any]] = None
    split_process_alerts: deque[dict[str, Any]] = field(
        default_factory=lambda: deque(maxlen=_MAX_SPLIT_PROCESS_ALERTS)
    )
    notice_sink: Optional[Callable[[str], Any]] = None
    clear_notice_sink: Optional[Callable[[], Any]] = None


_lock = threading.Lock()
_state = _SummaryAlertState()
_pending_notice_tasks: set[asyncio.Task[Any]] = set()
_reconcile_locks: weakref.WeakValueDictionary[
    weakref.ReferenceType[asyncio.AbstractEventLoop], asyncio.Lock
] = weakref.WeakValueDictionary()
_reconcile_locks_guard = threading.Lock()


def _get_reconcile_lock() -> asyncio.Lock:
    """Return a per-event-loop lock that evicts itself once unheld so closed loops GC cleanly."""
    loop = asyncio.get_running_loop()
    loop_key = weakref.ref(loop)
    with _reconcile_locks_guard:
        lock = _reconcile_locks.get(loop_key)
        if lock is None:
            lock = asyncio.Lock()
            _reconcile_locks[loop_key] = lock
        return lock


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _copy_alert(alert: dict[str, Any]) -> dict[str, Any]:
    return {
        "instance_id": alert["instance_id"],
        "seq": alert["seq"],
        "code": alert["code"],
        "details": dict(alert.get("details") or {}),
    }


def _prune_expired_split_process_alerts_locked(
    *, now_monotonic: Optional[float] = None,
) -> None:
    """Evict expired historical hard-cap trim entries so split-process fast-path recovers."""
    if not _state.split_process_alerts:
        return
    mono = time.monotonic() if now_monotonic is None else float(now_monotonic)
    ttl = max(0.0, float(_state.alert_cooldown_seconds))
    kept: list[dict[str, Any]] = []
    changed = False
    for item in _state.split_process_alerts:
        if item.get("code") in RECOVERABLE_ALERT_CODES:
            kept.append(item)
            continue
        is_synthetic = bool(item.get("_synthetic_clock"))
        recorded_at = item.get("_recorded_at")
        if (
            isinstance(recorded_at, (int, float))
            and (now_monotonic is not None or not is_synthetic)
            and (mono - float(recorded_at)) >= ttl
        ):
            changed = True
            continue
        kept.append(item)
    if changed:
        _state.split_process_alerts.clear()
        _state.split_process_alerts.extend(kept)


def _clear_failure_state_locked(*, keep_historical_trims: bool = True) -> Optional[Callable[[], Any]]:
    _state.clear_epoch += 1
    _state.consecutive_failures = 0
    _state.reason = None
    _state.last_error_at = None
    _state.first_error_at = None
    _state.affected_characters.clear()
    _state.dead_letter_characters.clear()
    _state.hard_cap_trimmed_at = None
    _state.active_alert = None
    _state.last_alert_monotonic.clear()
    if keep_historical_trims:
        _prune_expired_split_process_alerts_locked()
        preserved = [
            item for item in _state.split_process_alerts
            if item.get("code") not in RECOVERABLE_ALERT_CODES
        ]
        _state.split_process_alerts.clear()
        _state.split_process_alerts.extend(preserved)
    else:
        _state.split_process_alerts.clear()
    return _state.clear_notice_sink


def _set_config_signature_locked(config_signature: str) -> None:
    sig = str(config_signature or "").strip()
    if sig and sig != _state.config_signature:
        _state.config_signature = sig
        _state.config_generation += 1


def _is_observation_stale_locked(
    observed_clear_epoch: Optional[int],
    observed_config_generation: Optional[int],
) -> bool:
    return (
        (observed_clear_epoch is not None and _state.clear_epoch != observed_clear_epoch)
        or (
            observed_config_generation is not None
            and _state.config_generation != observed_config_generation
        )
    )


def _reconcile_config_locked(
    config_signature: str,
    *,
    clear_if_unknown: bool = False,
) -> tuple[bool, Optional[Callable[[], Any]]]:
    """Reset failure state and cooldowns immediately when the memory tier config changes."""
    sig = str(config_signature or "").strip()
    if not sig:
        return False, None
    if _state.config_signature and sig != _state.config_signature:
        clear_cb = _clear_failure_state_locked()
        _set_config_signature_locked(sig)
        return True, clear_cb
    if not _state.config_signature:
        has_active_failure = bool(
            _state.consecutive_failures > 0
            or _state.active_alert is not None
            or _state.affected_characters
            or _state.dead_letter_characters
        )
        if has_active_failure:
            if not clear_if_unknown:
                return False, None
            clear_cb = _clear_failure_state_locked()
            _set_config_signature_locked(sig)
            return True, clear_cb
        _set_config_signature_locked(sig)
    return False, None


def register_notice_sink(
    sink: Optional[Callable[[str], Any]],
    *,
    on_clear: Optional[Callable[[], Any]] = None,
) -> None:
    """Install the in-process callable that delivers summary alerts to the frontend.

    Mirrors ``utils.legacy_vision.register_notice_sink``. ``sink`` receives a
    JSON status string ``{"code": ..., "details": ...}`` and may return an
    awaitable; it is scheduled on the running loop and never awaited by callers.
    Optional ``on_clear`` withdraws queued stale recoverable notices once
    summarization recovers or config changes. When a sink is registered (merged
    single-process mode), split-process HTTP settlement responses omit
    ``summary_alerts`` / ``summary_alert`` to avoid duplicate toasts.
    """
    with _lock:
        _state.notice_sink = sink
        _state.clear_notice_sink = on_clear


def has_notice_sink() -> bool:
    """Return whether an in-process frontend notice sink is currently registered."""
    with _lock:
        return _state.notice_sink is not None


def get_clear_epoch() -> int:
    """Return the monotonic epoch incremented whenever failure state is cleared."""
    with _lock:
        return _state.clear_epoch


def get_config_generation() -> int:
    """Return the monotonic generation incremented whenever the tracked config signature changes."""
    with _lock:
        return _state.config_generation


def get_config_observation() -> tuple[int, int]:
    """Atomically capture ``(clear_epoch, config_generation)`` before an async config read."""
    with _lock:
        return _state.clear_epoch, _state.config_generation


def get_known_config_state() -> tuple[str, int]:
    """Atomically return ``(config_signature, config_generation)`` under ``_lock``."""
    with _lock:
        return _state.config_signature, _state.config_generation


async def aread_memory_config_signature_with_observation(
    config_manager: Any,
) -> tuple[str, int, int]:
    """Capture ``(clear_epoch, config_generation)`` before reading the active memory-tier signature."""
    observed_epoch, observed_gen = get_config_observation()
    config_sig = await aget_memory_config_signature(config_manager)
    return config_sig, observed_epoch, observed_gen


async def areconcile_memory_config_signature(
    config_manager: Any,
    *,
    max_attempts: int = 3,
    clear_if_unknown: bool = False,
) -> tuple[str, bool, str, int, int]:
    """Serialize and monotonically reconcile the active memory-tier config signature.

    Retries a bounded number of times if a concurrent state transition
    invalidates the pre-read observation so an explicit save always wins without
    rolling back a fresher active config.
    Returns ``(effective_signature, changed, instance_id, clear_epoch, config_generation)``.
    """
    attempts = max(1, int(max_attempts))
    async with _get_reconcile_lock():
        for _ in range(attempts):
            observed_epoch, observed_gen = get_config_observation()
            sig = await aget_memory_config_signature(config_manager)
            if not sig:
                with _lock:
                    return "", False, _state.instance_id, _state.clear_epoch, _state.config_generation
            with _lock:
                if _is_observation_stale_locked(observed_epoch, observed_gen):
                    continue
                changed, clear_cb = _reconcile_config_locked(
                    sig,
                    clear_if_unknown=clear_if_unknown,
                )
                instance_id = _state.instance_id
                clear_epoch = _state.clear_epoch
                config_gen = _state.config_generation
            if changed:
                _invoke_clear_notice_sink(clear_cb)
            return sig, changed, instance_id, clear_epoch, config_gen
        with _lock:
            return (
                _state.config_signature,
                False,
                _state.instance_id,
                _state.clear_epoch,
                _state.config_generation,
            )


async def aconfirm_summary_config_unchanged(
    config_manager: Any,
    expected_signature: str,
    *,
    max_attempts: int = 3,
) -> bool:
    """Confirm that live on-disk memory config still matches ``expected_signature``.

    Used before destructive hard-cap trims:
    - Re-reads up to ``max_attempts`` times when a concurrent recovery or config
      change invalidates the pre-read observation, never treating an unchanged
      tracked ``_state.config_signature`` as proof that disk still matches.
    - Reconciles immediately and returns ``False`` when disk moved to another
      signature.
    - Fails safe (returns ``False``) when a strict read fails with a real
      ``config_manager`` or retries are exhausted without a fresh confirming read.
    """
    expected_sig = str(expected_signature or "").strip()
    if not expected_sig:
        return True
    attempts = max(1, int(max_attempts))
    for _ in range(attempts):
        if config_manager is not None:
            from utils.config_manager import read_cache

            read_cache.invalidate()
        live_sig, observed_epoch, observed_gen = (
            await aread_memory_config_signature_with_observation(config_manager)
        )
        clear_cb: Optional[Callable[[], Any]] = None
        reconciled_changed = False
        decision: Optional[bool] = None
        with _lock:
            if _is_observation_stale_locked(observed_epoch, observed_gen):
                if _state.config_signature and expected_sig != _state.config_signature:
                    return False
                continue
            if not live_sig:
                if _state.config_signature and expected_sig != _state.config_signature:
                    return False
                return config_manager is None
            if live_sig != expected_sig:
                reconciled_changed, clear_cb = _reconcile_config_locked(live_sig)
                decision = False
            else:
                if _state.config_signature and _state.config_signature != live_sig:
                    reconciled_changed, clear_cb = _reconcile_config_locked(live_sig)
                decision = True
        if reconciled_changed:
            _invoke_clear_notice_sink(clear_cb)
        if decision is not None:
            return decision
    return False


def is_stale_summary_config_observation(
    *,
    config_signature: str,
    current_config_signature: str,
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
) -> bool:
    """Return whether ``config_signature`` is stale relative to a live config observation.

    Matches ``record_summary_failure`` without mutating tracker state:
    - Empty ``config_signature`` returns ``False``.
    - When ``current_config_signature`` is non-empty and the observation is fresh,
      compares ``config_signature != current_config_signature`` so a fresh
      external config switch (``req == cur == B`` while tracked is ``A``) is not
      treated as stale.
    - When a strict read failed (``""``) or the observation became stale while
      awaiting, compares ``config_signature`` against the active tracked
      ``_state.config_signature``.
    """
    req_sig = str(config_signature or "").strip()
    if not req_sig:
        return False
    cur_sig = str(current_config_signature or "").strip()
    with _lock:
        observation_stale = _is_observation_stale_locked(
            observed_clear_epoch, observed_config_generation,
        )
        if cur_sig and not observation_stale:
            return bool(req_sig != cur_sig)
        return bool(_state.config_signature and req_sig != _state.config_signature)


def get_known_config_signature() -> str:
    """Return the last reconciled memory model config signature, or ``""`` if unknown."""
    with _lock:
        return _state.config_signature


def get_instance_id() -> str:
    """Return the stable process instance identifier for split-process alert dedup."""
    with _lock:
        return _state.instance_id


def _schedule_sink_result(
    result: Any, *, label: str, loop: Optional[asyncio.AbstractEventLoop] = None,
) -> None:
    if result is not None and hasattr(result, "__await__"):
        try:
            target_loop = asyncio.get_running_loop() if loop is None else loop
            task = asyncio.ensure_future(result, loop=target_loop)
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
                logger.debug("%s async callback raised: %s", label, exc)

        task.add_done_callback(_done)


def _dispatch_to_notice_sink(
    alert: dict[str, Any], *, scheduled_epoch: Optional[int] = None,
) -> None:
    with _lock:
        sink = _state.notice_sink
        epoch = _state.clear_epoch if scheduled_epoch is None else scheduled_epoch
    if sink is None:
        return
    is_recoverable = alert["code"] in RECOVERABLE_ALERT_CODES
    if is_recoverable and get_clear_epoch() != epoch:
        return
    message = json.dumps(
        {"code": alert["code"], "details": alert.get("details") or {}},
        ensure_ascii=False,
    )
    if inspect.iscoroutinefunction(sink):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def _guarded_deliver() -> None:
            if is_recoverable and get_clear_epoch() != epoch:
                return
            await sink(message)

        _schedule_sink_result(_guarded_deliver(), label="memory summary alert", loop=loop)
        return
    try:
        result = sink(message)
    except Exception as exc:  # noqa: BLE001 - alert delivery must never break summary flow
        logger.debug("memory summary alert notice sink failed: %s", exc)
        return
    if result is not None and hasattr(result, "__await__"):
        if is_recoverable:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                close = getattr(result, "close", None)
                if callable(close):
                    close()
                return

            async def _guarded_await() -> None:
                if get_clear_epoch() != epoch:
                    close = getattr(result, "close", None)
                    if callable(close):
                        close()
                    return
                await result

            _schedule_sink_result(_guarded_await(), label="memory summary alert", loop=loop)
        else:
            _schedule_sink_result(result, label="memory summary alert")


def _invoke_clear_notice_sink(clear_cb: Optional[Callable[[], Any]]) -> None:
    if clear_cb is None:
        return
    try:
        result = clear_cb()
    except Exception as exc:  # noqa: BLE001 - notice cleanup must never break summary flow
        logger.debug("memory summary alert clear callback failed: %s", exc)
        return
    _schedule_sink_result(result, label="memory summary alert clear")


def _maybe_arm_alert_locked(
    alert_code: str,
    reason_key: str,
    details: dict[str, Any],
    *,
    now_monotonic: Optional[float] = None,
    update_active_alert: bool = True,
) -> Optional[dict[str, Any]]:
    mono = time.monotonic() if now_monotonic is None else float(now_monotonic)
    dedupe_key = (alert_code, reason_key)
    last = _state.last_alert_monotonic.get(dedupe_key)
    if last is not None and (mono - last) < _state.alert_cooldown_seconds:
        return None
    _state.last_alert_monotonic[dedupe_key] = mono
    _state.alert_seq += 1
    alert = {
        "instance_id": _state.instance_id,
        "seq": _state.alert_seq,
        "code": alert_code,
        "details": dict(details),
    }
    if update_active_alert:
        _state.active_alert = alert
    stored = _copy_alert(alert)
    stored["_recorded_at"] = mono
    stored["_synthetic_clock"] = now_monotonic is not None
    _state.split_process_alerts.append(stored)
    return _copy_alert(alert)


def has_summary_failure_state() -> bool:
    """Fast O(1) check used on healthy success paths to avoid unnecessary config reads."""
    with _lock:
        return bool(
            _state.consecutive_failures
            or _state.reason is not None
            or _state.affected_characters
            or _state.dead_letter_characters
            or _state.hard_cap_trimmed_at is not None
            or _state.active_alert is not None
            or _state.last_alert_monotonic
        )


def has_split_process_summary_alerts(*, now_monotonic: Optional[float] = None) -> bool:
    """Fast O(1) check used by HTTP settlement routes in split-process mode."""
    with _lock:
        if _state.notice_sink is not None:
            return False
        _prune_expired_split_process_alerts_locked(now_monotonic=now_monotonic)
        return bool(_state.split_process_alerts)


def reconcile_config_signature(
    config_signature: str,
    *,
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
    clear_if_unknown: bool = False,
) -> bool:
    """Reset failure state immediately if the active memory config signature changed."""
    with _lock:
        if _is_observation_stale_locked(observed_clear_epoch, observed_config_generation):
            return False
        changed, clear_cb = _reconcile_config_locked(
            config_signature,
            clear_if_unknown=clear_if_unknown,
        )
    if changed:
        _invoke_clear_notice_sink(clear_cb)
    return changed


def record_summary_failure(
    character_name: str,
    reason: str,
    *,
    entered_dead_letter: bool = False,
    config_signature: str = "",
    current_config_signature: Optional[str] = None,
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Record one background summary failure across fingerprints and emit alert if due.

    When ``current_config_signature`` is provided alongside ``config_signature``
    (the config actually used by the failed LLM call), a stale failure from an
    older config is ignored instead of blaming the newly saved config. When a
    strict live config read failed (``current_config_signature == ""``) or the
    caller's ``observed_clear_epoch`` / ``observed_config_generation`` became
    stale before acquiring the lock, mismatched late requests are rejected
    against the newer active config without rolling it back.
    """
    normalized = reason if reason in VALID_FAILURE_REASONS else REASON_INVALID_OUTPUT
    req_sig = str(config_signature or "").strip()
    has_current_check = current_config_signature is not None
    cur_sig = str(current_config_signature or "").strip() if has_current_check else ""
    now_iso = _utc_now_iso()
    emit_payload: Optional[dict[str, Any]] = None
    clear_cb: Optional[Callable[[], Any]] = None
    reconciled_changed = False
    scheduled_epoch = 0

    with _lock:
        observation_stale = _is_observation_stale_locked(
            observed_clear_epoch, observed_config_generation,
        )
        if cur_sig and not observation_stale:
            reconciled_changed, clear_cb = _reconcile_config_locked(cur_sig)
            stale_request = bool(
                req_sig and (req_sig != cur_sig or (_state.config_signature and req_sig != _state.config_signature))
            )
            if not stale_request:
                if not _state.config_signature and req_sig:
                    _set_config_signature_locked(req_sig)
                emit_payload = _record_summary_failure_body_locked(
                    character_name,
                    normalized,
                    entered_dead_letter=entered_dead_letter,
                    now_iso=now_iso,
                    now_monotonic=now_monotonic,
                )
        elif has_current_check:
            # Strict current-config read failed (returned "") or the caller's
            # current_config_signature observation became stale while awaiting:
            # never reconcile back to the stale observation; compare directly
            # against the active tracked config signature instead.
            effective_req_sig = req_sig or (cur_sig if observation_stale else "")
            stale_request = bool(
                _state.config_signature
                and (
                    (effective_req_sig and effective_req_sig != _state.config_signature)
                    or (observation_stale and not effective_req_sig)
                )
            )
            if not stale_request:
                if not _state.config_signature and req_sig:
                    _set_config_signature_locked(req_sig)
                emit_payload = _record_summary_failure_body_locked(
                    character_name,
                    normalized,
                    entered_dead_letter=entered_dead_letter,
                    now_iso=now_iso,
                    now_monotonic=now_monotonic,
                )
        else:
            reconciled_changed, clear_cb = _reconcile_config_locked(req_sig)
            if not _state.config_signature and req_sig:
                _set_config_signature_locked(req_sig)
            emit_payload = _record_summary_failure_body_locked(
                character_name,
                normalized,
                entered_dead_letter=entered_dead_letter,
                now_iso=now_iso,
                now_monotonic=now_monotonic,
            )
        scheduled_epoch = _state.clear_epoch

    if reconciled_changed:
        _invoke_clear_notice_sink(clear_cb)
    if emit_payload is not None:
        _dispatch_to_notice_sink(emit_payload, scheduled_epoch=scheduled_epoch)
    return emit_payload


def _record_summary_failure_body_locked(
    character_name: str,
    normalized: str,
    *,
    entered_dead_letter: bool,
    now_iso: str,
    now_monotonic: Optional[float],
) -> Optional[dict[str, Any]]:
    _state.consecutive_failures += 1
    _state.reason = normalized
    if _state.first_error_at is None:
        _state.first_error_at = now_iso
    _state.last_error_at = now_iso
    if character_name:
        _state.affected_characters.add(str(character_name))
    if entered_dead_letter and character_name:
        _state.dead_letter_characters.add(str(character_name))

    alert_code: Optional[str] = None
    if normalized in NON_RETRYABLE_REASONS:
        if _state.consecutive_failures >= 1:
            alert_code = ALERT_CONFIG_ERROR
    elif _state.consecutive_failures >= REPEATED_FAILURE_THRESHOLD or entered_dead_letter:
        alert_code = ALERT_FAILED_REPEATEDLY

    if alert_code is None:
        return None
    return _maybe_arm_alert_locked(
        alert_code,
        normalized,
        {
            "reason": normalized,
            "consecutive_failures": _state.consecutive_failures,
        },
        now_monotonic=now_monotonic,
    )


def record_hard_cap_trimmed(
    character_name: str,
    *,
    dropped_count: int = 0,
    config_signature: str = "",
    source_unknown: bool = False,
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Record that hard-cap fallback dropped uncompressed messages and emit a dedicated alert.

    Decoupled from active-config reconciliation so a committed trim carrying an
    older ``config_signature`` still reports the historical data loss without
    clearing, replacing, or marking unhealthy a newer config's health state.
    """
    now_iso = _utc_now_iso()
    sig = str(config_signature or "").strip()
    emit_payload: Optional[dict[str, Any]] = None
    with _lock:
        is_stale_sig = bool(sig and _state.config_signature and sig != _state.config_signature)
        historical_only = is_stale_sig or bool(source_unknown)
        _state.hard_cap_trimmed_at = now_iso
        if character_name and not historical_only:
            _state.affected_characters.add(str(character_name))
        reason_key = "" if historical_only else (_state.reason or "")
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
            update_active_alert=not historical_only,
        )

    if emit_payload is not None:
        _dispatch_to_notice_sink(emit_payload)
    return emit_payload


def record_summary_success(
    *,
    config_signature: str = "",
    current_config_signature: Optional[str] = None,
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
) -> bool:
    """Clear active failure, dead-letter, and cooldown state after a matching-config summary succeeds.

    Returns ``True`` when the active failure state was cleared for the current
    config (or when config changed), and ``False`` when a stale success from an
    older config was ignored to protect a newer config's active outage state
    (including when a strict live config read failed and returned ``""`` or when
    ``observed_clear_epoch`` / ``observed_config_generation`` became stale).
    """
    req_sig = str(config_signature or "").strip()
    has_current_check = current_config_signature is not None
    cur_sig = str(current_config_signature or "").strip() if has_current_check else ""
    clear_cb: Optional[Callable[[], Any]] = None
    cleared = False
    with _lock:
        observation_stale = _is_observation_stale_locked(
            observed_clear_epoch, observed_config_generation,
        )
        if cur_sig and not observation_stale:
            reconciled_changed, reconcile_clear_cb = _reconcile_config_locked(cur_sig)
            stale_success = bool(
                req_sig and (req_sig != cur_sig or (_state.config_signature and req_sig != _state.config_signature))
            )
            if stale_success:
                clear_cb = reconcile_clear_cb if reconciled_changed else None
                cleared = False
            else:
                clear_cb = _clear_failure_state_locked()
                _set_config_signature_locked(cur_sig)
                cleared = True
        elif has_current_check:
            # Strict current-config read failed ("") or the caller's observation
            # became stale while awaiting: reject mismatched late successes
            # against a known active config while letting matching successes recover.
            effective_req_sig = req_sig or (cur_sig if observation_stale else "")
            stale_success = bool(
                _state.config_signature
                and (
                    (effective_req_sig and effective_req_sig != _state.config_signature)
                    or (observation_stale and not effective_req_sig)
                )
            )
            if stale_success:
                clear_cb = None
                cleared = False
            else:
                clear_cb = _clear_failure_state_locked()
                if not _state.config_signature and req_sig:
                    _set_config_signature_locked(req_sig)
                cleared = True
        else:
            clear_cb = _clear_failure_state_locked()
            if req_sig:
                _set_config_signature_locked(req_sig)
            cleared = True

    _invoke_clear_notice_sink(clear_cb)
    return cleared


def peek_split_process_alert_state(
    *, now_monotonic: Optional[float] = None,
) -> tuple[bool, bool, str, int]:
    """Atomically inspect split-process fast-path state under a single lock.

    Returns ``(has_notice_sink, has_split_process_alerts, instance_id, clear_epoch)``.
    """
    with _lock:
        if _state.notice_sink is not None:
            return True, False, _state.instance_id, _state.clear_epoch
        _prune_expired_split_process_alerts_locked(now_monotonic=now_monotonic)
        return False, bool(_state.split_process_alerts), _state.instance_id, _state.clear_epoch


def get_split_process_alert_snapshot(
    *,
    config_signature: str = "",
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
    now_monotonic: Optional[float] = None,
) -> tuple[list[dict[str, Any]], str, int]:
    """Atomically reconcile (unless observation is stale) and snapshot split-process alerts.

    Returns ``(alerts, instance_id, clear_epoch)`` from a single ``_lock``
    critical section. ``alerts`` is ``[]`` whenever an in-process notice sink is
    registered (merged single-process desktop mode).
    """
    with _lock:
        if _is_observation_stale_locked(observed_clear_epoch, observed_config_generation):
            changed, clear_cb = False, None
        else:
            changed, clear_cb = _reconcile_config_locked(config_signature)
        _prune_expired_split_process_alerts_locked(now_monotonic=now_monotonic)
        alerts = [] if _state.notice_sink is not None else [_copy_alert(item) for item in _state.split_process_alerts]
        instance_id = _state.instance_id
        clear_epoch = _state.clear_epoch
    if changed:
        _invoke_clear_notice_sink(clear_cb)
    return alerts, instance_id, clear_epoch


def get_split_process_summary_alerts(
    *,
    config_signature: str = "",
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
    now_monotonic: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Return ordered pending/active alerts for HTTP settlement replies in split-process mode.

    Returns ``[]`` whenever an in-process notice sink is registered (merged
    single-process desktop mode) so users never receive duplicate toasts.
    """
    alerts, _instance_id, _clear_epoch = get_split_process_alert_snapshot(
        config_signature=config_signature,
        observed_clear_epoch=observed_clear_epoch,
        observed_config_generation=observed_config_generation,
        now_monotonic=now_monotonic,
    )
    return alerts


def get_split_process_summary_alert(
    *,
    config_signature: str = "",
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
    now_monotonic: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    """Return the latest active alert for HTTP settlement replies only in split-process mode.

    Returns ``None`` whenever an in-process notice sink is registered (merged
    single-process desktop mode) so users never receive duplicate toasts.
    """
    alerts = get_split_process_summary_alerts(
        config_signature=config_signature,
        observed_clear_epoch=observed_clear_epoch,
        observed_config_generation=observed_config_generation,
        now_monotonic=now_monotonic,
    )
    return alerts[-1] if alerts else None


def get_summary_health(
    *,
    config_signature: str = "",
    observed_clear_epoch: Optional[int] = None,
    observed_config_generation: Optional[int] = None,
) -> dict[str, Any]:
    """Return a read-only, secret-free summary health snapshot."""
    with _lock:
        if _is_observation_stale_locked(observed_clear_epoch, observed_config_generation):
            changed, clear_cb = False, None
        else:
            changed, clear_cb = _reconcile_config_locked(config_signature)
        active = _copy_alert(_state.active_alert) if _state.active_alert is not None else None
        dead_letter_count = len(_state.dead_letter_characters)
        healthy = (
            _state.consecutive_failures == 0
            and dead_letter_count == 0
            and active is None
        )
        snapshot = {
            "healthy": healthy,
            "consecutive_failures": _state.consecutive_failures,
            "reason": _state.reason,
            "last_error_at": _state.last_error_at,
            "first_error_at": _state.first_error_at,
            "dead_letter_count": dead_letter_count,
            "affected_characters": sorted(_state.affected_characters),
            "hard_cap_trimmed_at": _state.hard_cap_trimmed_at,
            "active_alert": active,
        }
    if changed:
        _invoke_clear_notice_sink(clear_cb)
    return snapshot


def _reset_for_tests(
    *,
    cooldown_seconds: float = DEFAULT_ALERT_COOLDOWN_SECONDS,
    instance_id: Optional[str] = None,
) -> None:
    """Reset module state for isolated unit tests."""
    with _lock:
        _clear_failure_state_locked(keep_historical_trims=False)
        _state.config_signature = ""
        _state.config_generation = 0
        _state.alert_cooldown_seconds = float(cooldown_seconds)
        _state.alert_seq = 0
        _state.clear_epoch = 0
        _state.notice_sink = None
        _state.clear_notice_sink = None
        _state.instance_id = _PROCESS_INSTANCE_ID if instance_id is None else str(instance_id)
    _pending_notice_tasks.clear()
