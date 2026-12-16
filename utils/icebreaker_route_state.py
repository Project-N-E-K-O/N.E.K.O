# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.

"""Independent lifecycle state for the new-user icebreaker.

The icebreaker is an onboarding conversation, not a mini-game. Keeping its
session state separate from ``utils.game_route_state`` prevents ordinary PC
reload reconciliation from treating an icebreaker as an open game window.
"""
from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
import math
import time
from typing import Any, Dict

from utils.takeover_lease import (
    ICEBREAKER_IDLE_TTL_SECONDS,
    get_takeover_lease_registry,
)

_DEFAULT_TTL: Any = object()


_icebreaker_route_states: MutableMapping[str, dict] = (
    get_takeover_lease_registry().make_icebreaker_states_view()
)
_icebreaker_route_locks: Dict[str, asyncio.Lock] = {}


def _icebreaker_state_key(lanlan_name: str) -> str:
    return str(lanlan_name or "").strip()


def _get_icebreaker_route_lock(lanlan_name: str) -> asyncio.Lock:
    key = _icebreaker_state_key(lanlan_name)
    lock = _icebreaker_route_locks.get(key)
    if lock is None:
        lock = _icebreaker_route_locks.setdefault(key, asyncio.Lock())
    return lock


def _public_icebreaker_route_state(state: dict | None) -> dict:
    if not state:
        return {"icebreaker_active": False}
    return {k: v for k, v in state.items() if not str(k).startswith("_")}


def _get_active_icebreaker_route_state(
    lanlan_name: str,
    *,
    now: float | None = None,
) -> dict | None:
    return get_takeover_lease_registry().get_icebreaker_state(lanlan_name, now=now)


def is_icebreaker_route_active(lanlan_name: str, *, now: float | None = None) -> bool:
    return _get_active_icebreaker_route_state(lanlan_name, now=now) is not None


def get_active_icebreaker_route_session_id(
    lanlan_name: str,
    *,
    now: float | None = None,
) -> str:
    state = _get_active_icebreaker_route_state(lanlan_name, now=now)
    return str(state.get("session_id") or "") if state else ""


def activate_icebreaker_route(
    lanlan_name: str,
    session_id: str,
    *,
    ttl_seconds: float | None = _DEFAULT_TTL,
    now: float | None = None,
) -> dict:
    """Activate an icebreaker route backed by a ``TakeoverKind.ICEBREAKER`` lease.

    Defaults to ``ICEBREAKER_IDLE_TTL_SECONDS`` based on monotonic
    ``last_activity`` tracking so abandoned tabs self-heal; callers may pass
    explicit ``ttl_seconds=None`` (unbounded) or a custom finite non-negative
    duration when needed.
    """
    resolved_ttl: float | None = ICEBREAKER_IDLE_TTL_SECONDS
    has_explicit_ttl = ttl_seconds is not _DEFAULT_TTL
    if has_explicit_ttl:
        if ttl_seconds is None:
            resolved_ttl = None
        else:
            val = float(ttl_seconds)
            if not math.isfinite(val) or val < 0:
                raise ValueError(
                    f"ttl_seconds must be a finite non-negative float or None, got {ttl_seconds!r}"
                )
            resolved_ttl = val

    wall_now = time.time()
    mono_now = time.monotonic() if now is None else float(now)
    key = _icebreaker_state_key(lanlan_name)
    state: dict[str, Any] = {
        "icebreaker_active": True,
        "lanlan_name": key,
        "session_id": str(session_id or "default"),
        "started_at": wall_now,
        "last_activity": wall_now,
        "source": "new_user_icebreaker",
        "_last_activity_monotonic": mono_now,
    }
    if has_explicit_ttl:
        state["_idle_ttl_seconds"] = resolved_ttl
    get_takeover_lease_registry()._set_icebreaker_state(key, state, now=mono_now)
    return state


def touch_icebreaker_route(state: dict | None, *, now: float | None = None) -> bool:
    """Refresh ``last_activity`` and the bound ``ICEBREAKER`` lease TTL."""
    if not state:
        return False
    lanlan_name = state.get("lanlan_name")
    if lanlan_name:
        refreshed = get_takeover_lease_registry().touch_icebreaker_lease(
            str(lanlan_name),
            state=state,
            now=now,
        )
        if not refreshed:
            return False
    state["last_activity"] = time.time()
    return True


def finalize_icebreaker_route(lanlan_name: str, session_id: str = "", reason: str = "") -> dict | None:
    key = _icebreaker_state_key(lanlan_name)
    state = _icebreaker_route_states.get(key)
    if not state:
        return None
    if session_id and str(state.get("session_id") or "") != str(session_id):
        return state
    state["icebreaker_active"] = False
    state["ended_at"] = time.time()
    state["end_reason"] = str(reason or "icebreaker_end")
    _icebreaker_route_states.pop(key, None)
    return state


def _reset_for_tests() -> None:
    """Clear icebreaker route slots and locks (unit tests only)."""
    _icebreaker_route_states.clear()
    _icebreaker_route_locks.clear()
