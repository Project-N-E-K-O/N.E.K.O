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

"""Shared game-route state primitives.

Lives in ``utils/`` so that ``main_logic/`` can read route state and dispatch
voice transcripts into the active route without importing from
``main_routers/`` (which would invert the framework layering: lower-level
domain logic should not depend on the HTTP router layer).

``main_routers/game_router.py`` owns the heavy lifecycle (LLM dispatch,
finalize, archive, organizer). This module only holds:

- the global ``_game_route_states`` container
- the small read helpers used by both layers

Voice transcripts reach the route through ``utils.external_route_registry``,
where ``game_router`` registers its handlers at import time.
"""
from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
from typing import Tuple
from weakref import WeakValueDictionary

from utils.takeover_lease import get_takeover_lease_registry


# Tuple key (not a `f"{character}:{game_type}"` string):
#
# 1. String-concatenation with a `:` delimiter collides on inputs like
#    ``("a:b", "c")`` vs ``("a", "b:c")`` — a character_name containing ``:``
#    silently maps to the wrong slot.
# 2. The prefix-style ``startswith(f"{character}:")`` lookup over a stringified
#    key would also false-match: character_name "Lan" prefix-matches "Lan2"'s
#    composite key. Iterating tuples and comparing the first element by
#    equality is unambiguous.
#
# Same-character supersede invariant: the router enforces that at most one
# active route per ``(character_name, game_type)`` exists; ``/route/start`` for
# a new ``session_id`` finalizes the previous one before activating. So
# session_id intentionally does NOT enter the key — adding it would let two
# pages of the same character + game co-exist and break that invariant.
_RouteStateKey = Tuple[str, str]
_game_route_states: MutableMapping[_RouteStateKey, dict] = (
    get_takeover_lease_registry().make_game_states_view()
)


def _route_state_key(character_name: str, game_type: str) -> _RouteStateKey:
    return (str(character_name or ""), str(game_type or ""))


def game_route_identity_mismatch_reason(
    *,
    expected_session_id: object = "",
    expected_sdk_route_instance_id: object = "",
    actual_session_id: object = "",
    actual_sdk_route_instance_id: object = "",
) -> str | None:
    """Return the first mismatch between two game-route identities.

    Omitted session ids retain legacy compatibility. SDK generations are
    strict once either side supplies one, preventing stale game windows from
    issuing commands against a replacement route.
    """
    expected_session = str(expected_session_id or "").strip()
    actual_session = str(actual_session_id or "").strip()
    if actual_session and actual_session != expected_session:
        return "session_id_mismatch"

    expected_generation = str(expected_sdk_route_instance_id or "").strip()
    actual_generation = str(actual_sdk_route_instance_id or "").strip()
    if (
        expected_generation or actual_generation
    ) and actual_generation != expected_generation:
        return "route_instance_id_mismatch"
    return None


# Per-(character_name, game_type) ``asyncio.Lock`` registry.
#
# Used by ``main_routers/game_router`` to serialize lifecycle transitions
# (``/route/start`` finalize of any prior route, heartbeat-timeout sweep
# finalize, character-switch finalize) against in-flight chat work for the
# same route slot. Same key domain as ``_game_route_states`` so the
# supersede invariant stays self-consistent — there is exactly one lock
# per ``(character, game_type)`` slot in this process, regardless of
# session_id churn. We deliberately keep entries around even after the
# state slot is popped: a fresh ``/route/start`` racing against the tail of
# a sweep finalize must serialize against that same instance.  Weak values
# preserve that guarantee while any owner/waiter still holds the lock, then
# release idle historical keys once no coroutine references the instance.
_route_state_locks: WeakValueDictionary[_RouteStateKey, "asyncio.Lock"] = (
    WeakValueDictionary()
)


# Per-``character_name`` supersede lock registry.
#
# OUTER lock (acquired BEFORE ``_route_state_locks``) for the
# lifecycle flows that scan or finalize a character's active route across
# game types (start supersede, explicit end, and heartbeat expiry). Without
# this outer lock, two concurrent
# ``/route/start`` calls for the SAME ``character_name`` but DIFFERENT
# ``game_type`` acquire DIFFERENT per-(character, game_type) locks, so each
# scan misses the other's pending activation and both end up activating
# in parallel, breaking the "one active game route per character"
# supersede invariant.
#
# Lock acquisition order (callers MUST follow to avoid deadlock):
#
#   1. ``_route_supersede_locks[character_name]``          (OUTER)
#   2. ``_route_state_locks[(character_name, game_type)]`` (INNER)
#
# A code path that already holds an INNER lock must NOT then try to
# acquire the OUTER lock for the same character_name.
_route_supersede_locks: WeakValueDictionary[str, "asyncio.Lock"] = (
    WeakValueDictionary()
)


def _get_route_lock(character_name: str, game_type: str) -> "asyncio.Lock":
    """Return (and lazily create) the ``asyncio.Lock`` for ``(character, game_type)``.

    The dict insert + read happen entirely synchronously without ``await``,
    so two coroutines racing into this helper on the same loop cannot both
    create a fresh ``Lock`` — the first one to land at ``setdefault`` wins
    and the second one observes the same instance. Cross-loop correctness
    is irrelevant here: in production the FastAPI app loop is the only
    consumer, and unit tests construct an isolated loop per test.
    """
    key = _route_state_key(character_name, game_type)
    lock = _route_state_locks.get(key)
    if lock is None:
        lock = _route_state_locks.setdefault(key, asyncio.Lock())
    return lock


def _get_supersede_lock(character_name: str) -> "asyncio.Lock":
    """Return (and lazily create) the per-``character_name`` supersede lock.

    OUTER in the lock-ordering rule documented on
    ``_route_supersede_locks``. Sync-init reasoning identical to
    ``_get_route_lock``: dict ``get`` + ``setdefault`` happen without
    ``await``, so a single Lock instance per character_name wins regardless
    of how many coroutines race into this helper.
    """
    key = str(character_name or "")
    lock = _route_supersede_locks.get(key)
    if lock is None:
        lock = _route_supersede_locks.setdefault(key, asyncio.Lock())
    return lock


# Route cleanup and role-local readers use the same wall-clock grace window.
_GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS = 10.0
_GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS = 60.0


def _route_liveness_at(state: dict) -> float:
    """Return the timestamp proving the game page heartbeat is still alive."""
    for key in ("last_heartbeat_at", "created_at"):
        try:
            value = float(state.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return 0.0


def _route_heartbeat_expired(state: dict, now: float) -> bool:
    return now - _route_liveness_at(state) > _route_heartbeat_timeout_seconds(state)


def _route_heartbeat_timeout_seconds(state: dict) -> float:
    """Use a longer grace window while the browser reports the game tab hidden."""
    visibility = str(state.get("visibility_state") or "").strip().lower()
    page_visible = state.get("page_visible")
    hidden = page_visible is False or visibility in {"hidden", "prerender", "unloaded"}
    key = "hidden_heartbeat_timeout_seconds" if hidden else "heartbeat_timeout_seconds"
    fallback = _GAME_ROUTE_HIDDEN_HEARTBEAT_TIMEOUT_SECONDS if hidden else _GAME_ROUTE_HEARTBEAT_TIMEOUT_SECONDS
    try:
        return max(1.0, float(state.get(key, fallback) or fallback))
    except (TypeError, ValueError):
        return fallback


def _get_active_game_route_state(
    character_name: str,
    game_type: str | None = None,
) -> dict | None:
    if game_type:
        state = _game_route_states.get(_route_state_key(character_name, game_type))
        return state if state and state.get("game_route_active") else None
    target_lanlan = str(character_name or "")
    for (key_character, _key_game), state in _game_route_states.items():
        if key_character == target_lanlan and state.get("game_route_active"):
            return state
    return None


def is_game_route_active(character_name: str, game_type: str | None = None) -> bool:
    """True iff a game route for (character_name, [game_type]) is currently active."""
    return _get_active_game_route_state(character_name, game_type) is not None


def get_active_game_route_identity(
    character_name: str,
) -> tuple[str, str] | None:
    """Return the concrete active ``(game_type, session_id)`` identity."""

    identity = get_active_game_route_generation_identity(character_name)
    return identity[:2] if identity is not None else None


def get_active_game_route_generation_identity(
    character_name: str,
) -> tuple[str, str, str] | None:
    """Return the active route identity including its optional SDK generation."""

    target_lanlan = str(character_name or "")
    for (key_character, key_game), state in _game_route_states.items():
        if key_character != target_lanlan or not state.get("game_route_active"):
            continue
        session_id = str(state.get("session_id") or "").strip()
        if not session_id:
            continue
        return (
            key_game,
            session_id,
            str(state.get("_sdk_route_instance_id") or "").strip(),
        )
    return None
