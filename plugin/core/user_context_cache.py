"""Per-bucket user-context ring buffer and utterance-bus self-registration.

Extracted from ``plugin.core.state`` to isolate cross-thread user-context
buffering (TTL eviction, ``event_id`` deduplication, and producer-timestamp
ordering) from runtime registration and bus storage.

Late-binding contract
---------------------
Never import ``plugin.core.state`` at module scope (doing so would create a
circular import with ``plugin/core/__init__.py`` eager re-exports). Resolve
``time`` and ``logger`` through ``sys.modules.get("plugin.core.state")`` at
call time so tests using ``patch_module_clock(monkeypatch, state_module, ...)``
or patching ``state_module.logger`` continue to take effect.
"""

from __future__ import annotations

import math
import sys
import threading
import time as _stdlib_time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional

from plugin.logging_config import get_logger

_FALLBACK_LOGGER = get_logger("core.state")


def _state_module() -> Any | None:
    return sys.modules.get("plugin.core.state")


def _facade_time() -> Any:
    mod = _state_module()
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


def _facade_logger() -> Any:
    mod = _state_module()
    return getattr(mod, "logger", _FALLBACK_LOGGER) if mod is not None else _FALLBACK_LOGGER


class UserContextCache:
    """Thread-safe per-bucket bounded ring buffer for recent user-context events."""

    def __init__(
        self,
        *,
        default_maxlen: Optional[int] = None,
        ttl_seconds: float = 60.0 * 60.0,
    ) -> None:
        self._user_context_lock = threading.Lock()
        self._user_context_store: Dict[str, Deque[Dict[str, Any]]] = {}
        if default_maxlen is None:
            from config import PLUGIN_USER_CONTEXT_MAX_ITEMS

            default_maxlen = PLUGIN_USER_CONTEXT_MAX_ITEMS
        self._user_context_default_maxlen: int = int(default_maxlen)
        self._user_context_ttl_seconds: float = float(ttl_seconds)

    def add_user_context_event(self, bucket_id: str, event: Dict[str, Any]) -> None:
        """Append a user-context event with TTL guard, event_id dedupe, and timestamp order."""
        if not isinstance(bucket_id, str) or not bucket_id:
            bucket_id = "default"

        now = _facade_time().time()
        payload: Dict[str, Any] = dict(event) if isinstance(event, dict) else {"event": event}
        try:
            occurred_at = float(payload.get("_ts", now))
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(occurred_at):
            return
        # A relay must retain event age, never renew it on arrival or replay.
        payload["_ts"] = occurred_at

        with self._user_context_lock:
            ttl = self._user_context_ttl_seconds
            if ttl > 0 and payload["_ts"] < now - ttl:
                return
            dq = self._user_context_store.get(bucket_id)
            if dq is None:
                dq = deque(maxlen=self._user_context_default_maxlen)
                self._user_context_store[bucket_id] = dq
            event_id = payload.get("event_id")
            if isinstance(event_id, str) and event_id and any(
                item.get("event_id") == event_id for item in dq
            ):
                return
            # Cross-thread/local and forwarded arrivals can be out of order.
            # Keep the newest record last, as the SDK's limit query promises.
            items = [item for item in dq if ttl <= 0 or item["_ts"] >= now - ttl]
            items.append(payload)
            items.sort(key=lambda item: item["_ts"])
            dq.clear()
            dq.extend(items)

    def get_user_context(self, bucket_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        """Return up to ``limit`` non-expired records from ``bucket_id`` (newest last)."""
        if not isinstance(bucket_id, str) or not bucket_id:
            bucket_id = "default"

        n = int(limit) if isinstance(limit, int) else 20
        if n <= 0:
            return []

        now = _facade_time().time()
        with self._user_context_lock:
            dq = self._user_context_store.get(bucket_id)
            if not dq:
                return []

            ttl = self._user_context_ttl_seconds
            if ttl > 0 and dq:
                cutoff = now - ttl
                while dq and float((dq[0] or {}).get("_ts", 0.0)) < cutoff:
                    dq.popleft()

            items = list(dq)[-n:]
            return [dict(x) for x in items if isinstance(x, dict)]


def register_user_utterance_context_sink(
    sink: Callable[[str, Dict[str, Any]], None],
) -> bool:
    """Self-register the user-context consumer with ``main_logic.agent_event_bus``.

    ``main_logic.core`` publishes user utterances via ``dispatch_user_utterance``
    instead of importing ``plugin.core.state`` directly (which would invert the
    L2 -> L4 layering boundary). When ``main_logic`` is absent on ``sys.path``
    (minimal plugin subprocess worker environments), skip silently; log a warning
    for any unexpected import or registration failure.
    """
    try:
        from main_logic.agent_event_bus import (
            register_user_utterance_sink as _register_sink,
        )

        _register_sink(sink)
        return True
    except Exception as exc:
        expected_absent = {"main_logic", "main_logic.agent_event_bus"}
        is_expected_absent = (
            isinstance(exc, ModuleNotFoundError)
            and getattr(exc, "name", None) in expected_absent
        )
        if not is_expected_absent:
            _facade_logger().warning(
                "plugin.core.state: failed to self-register user_utterance_sink",
                exc_info=True,
            )
        return False
