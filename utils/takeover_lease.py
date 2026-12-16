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

"""Unified synchronous takeover-lease registry (L1 ``utils``).

Provides a single in-memory source of truth for per-character activity takeover
leases across five route domains:

- ``CHARACTER_MUTATION`` (``BARRIER``, priority 100): synchronous multi-name
  mutation barrier used during character rename / delete / unsubscribe.
- ``GAME`` / ``VISIT`` / ``ICEBREAKER`` (``EXCLUSIVE``, priority 80): mutually
  exclusive per-character route leases supporting ``RESERVED`` / ``ACTIVE`` /
  ``DRAINING`` phases, optional TTL expiry, same-kind supersede, and RAII
  cleanup hooks.
- ``THEATER`` (``SHARED_TTL``, priority 60): multi-window TTL-bounded claims
  with release tombstones and session-end lifecycle fences, coexisting with
  ``EXCLUSIVE`` routes as in production.

Design invariants:
- Strictly synchronous: ``TakeoverLeaseRegistry`` never awaits while holding
  its internal ``threading.Lock`` and never imports L2+ packages.
- Isolated release hooks: ``_on_release_hooks`` are always popped under the
  lock and executed after the lock is released, each wrapped in ``try/except``.
- Bidirectional legacy sync: legacy private containers exposed by
  ``utils/game_route_state.py``, ``utils/visit_route_state.py``,
  ``utils/icebreaker_route_state.py``, ``utils/external_route_registry.py``,
  and ``utils/theater_activity.py`` read from and write directly through the
  same underlying registry state so test fixtures and callers never drift.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, MutableMapping, MutableSet
from dataclasses import dataclass, field
from enum import Enum
import threading
import time
from typing import Any, Callable, Optional
import uuid

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__)

THEATER_ACTIVITY_TTL_SECONDS = 120.0


class TakeoverKind(str, Enum):
    """Domain kind of a character takeover lease."""

    CHARACTER_MUTATION = "character_mutation"
    GAME = "game"
    VISIT = "visit"
    ICEBREAKER = "icebreaker"
    THEATER = "theater"


class LeaseMode(str, Enum):
    """Concurrency mode governing how a lease interacts with peers."""

    EXCLUSIVE = "exclusive"
    SHARED_TTL = "shared_ttl"
    BARRIER = "barrier"


class LeasePhase(str, Enum):
    """Lifecycle phase of a takeover lease."""

    RESERVED = "reserved"
    ACTIVE = "active"
    DRAINING = "draining"
    RELEASED = "released"
    EXPIRED = "expired"
    REVOKED = "revoked"


TAKEOVER_KIND_PRIORITIES: dict[TakeoverKind, int] = {
    TakeoverKind.CHARACTER_MUTATION: 100,
    TakeoverKind.GAME: 80,
    TakeoverKind.VISIT: 80,
    TakeoverKind.ICEBREAKER: 80,
    TakeoverKind.THEATER: 60,
}

TAKEOVER_KIND_MODES: dict[TakeoverKind, LeaseMode] = {
    TakeoverKind.CHARACTER_MUTATION: LeaseMode.BARRIER,
    TakeoverKind.GAME: LeaseMode.EXCLUSIVE,
    TakeoverKind.VISIT: LeaseMode.EXCLUSIVE,
    TakeoverKind.ICEBREAKER: LeaseMode.EXCLUSIVE,
    TakeoverKind.THEATER: LeaseMode.SHARED_TTL,
}

_LIVE_PHASES = frozenset({LeasePhase.RESERVED, LeasePhase.ACTIVE, LeasePhase.DRAINING})
_ACTIVE_PHASES = frozenset({LeasePhase.RESERVED, LeasePhase.ACTIVE})

_KIND_ALIASES: dict[str, TakeoverKind] = {
    "character_mutation": TakeoverKind.CHARACTER_MUTATION,
    "game": TakeoverKind.GAME,
    "visit": TakeoverKind.VISIT,
    "neko_visit": TakeoverKind.VISIT,
    "icebreaker": TakeoverKind.ICEBREAKER,
    "new_user_icebreaker": TakeoverKind.ICEBREAKER,
    "theater": TakeoverKind.THEATER,
}


def normalize_takeover_kind(kind: TakeoverKind | str | None) -> TakeoverKind | None:
    """Map a ``TakeoverKind`` or known external-route kind string to ``TakeoverKind``."""
    if kind is None:
        return None
    if isinstance(kind, TakeoverKind):
        return kind
    return _KIND_ALIASES.get(str(kind).strip().lower())


class TakeoverConflictError(RuntimeError):
    """Raised when a takeover lease acquisition conflicts with an active holder or barrier."""

    def __init__(
        self,
        message: str,
        *,
        lanlan_name: str,
        requested_kind: TakeoverKind,
        blocking_kind: TakeoverKind | None = None,
        blocking_owner_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.lanlan_name = lanlan_name
        self.requested_kind = requested_kind
        self.blocking_kind = blocking_kind
        self.blocking_owner_id = blocking_owner_id


def _run_release_hooks(hooks: list[Callable[[], None]]) -> None:
    """Run release hooks outside the registry lock, isolating every failure."""
    for hook in hooks:
        try:
            hook()
        except Exception as exc:
            logger.warning(
                "takeover lease on_release hook failed: err=%s",
                exc,
                exc_info=True,
            )


@dataclass(eq=False)
class TakeoverLease:
    """Handle for one acquired takeover lease."""

    lease_id: str
    lanlan_name: str
    kind: TakeoverKind
    mode: LeaseMode
    priority: int
    owner_id: str
    generation: int
    phase: LeasePhase = LeasePhase.ACTIVE
    ttl_seconds: Optional[float] = None
    last_refreshed_at: float = 0.0
    payload: dict[str, Any] = field(default_factory=dict)
    _on_release_hooks: list[Callable[[], None]] = field(default_factory=list)
    _registry: Optional["TakeoverLeaseRegistry"] = field(default=None, repr=False)
    _legacy_managed: bool = field(default=False, repr=False)
    _explicit_draining: bool = field(default=False, repr=False)
    _draining_tracks_token: bool = field(default=False, repr=False)

    @property
    def is_live(self) -> bool:
        """True while the lease has not been released, expired, or revoked."""
        return self.phase in _LIVE_PHASES

    @property
    def is_active(self) -> bool:
        """True while the lease actively owns character input (RESERVED or ACTIVE)."""
        return self.phase in _ACTIVE_PHASES

    @property
    def is_locked(self) -> bool:
        """True while the lease holds the character slot (includes DRAINING)."""
        return self.phase in _LIVE_PHASES

    def add_on_release_hook(self, hook: Callable[[], None]) -> bool:
        """Attach a synchronous cleanup hook to run outside the lock on release.

        If this lease has already terminated, ``hook`` is executed immediately
        (outside the lock, isolated via ``try/except``) and ``False`` is
        returned so late-bound cleanup never leaks.
        """
        if self._registry is not None:
            return self._registry.add_on_release_hook(self, hook)
        if self.is_live:
            self._on_release_hooks.append(hook)
            return True
        _run_release_hooks([hook])
        return False

    def enter_draining(self) -> bool:
        """Transition this lease from RESERVED/ACTIVE to DRAINING."""
        if self._registry is None:
            if self.phase in _ACTIVE_PHASES:
                self.phase = LeasePhase.DRAINING
                return True
            return False
        return self._registry.enter_draining(self)

    def refresh(self, *, now: float | None = None) -> bool:
        """Refresh the TTL heartbeat timestamp for this lease."""
        if self._registry is None:
            if not self.is_live:
                return False
            self.last_refreshed_at = time.monotonic() if now is None else now
            return True
        return self._registry.refresh(self, now=now)

    def release(self, *, now: float | None = None) -> bool:
        """Release this lease if it is still the current holder."""
        if self._registry is None:
            if not self.is_live:
                return False
            self.phase = LeasePhase.RELEASED
            hooks = list(self._on_release_hooks)
            self._on_release_hooks.clear()
            _run_release_hooks(hooks)
            return True
        return self._registry.release(self, now=now)

    def __enter__(self) -> "TakeoverLease":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()

    async def __aenter__(self) -> "TakeoverLease":
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


class TakeoverLeaseRegistry:
    """Strictly synchronous, thread-safe registry for character takeover leases."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = 0

        # Active explicit BARRIER leases (via acquire) and legacy name-scoped BARRIER
        # leases (via begin_character_mutation / _mutating_characters), tracked separately
        # so neither path can silently overwrite or drop the other.
        self._barriers: dict[str, TakeoverLease] = {}
        self._legacy_barriers: dict[str, TakeoverLease] = {}
        # Active EXCLUSIVE leases keyed by character name (at most one per character).
        self._exclusive_leases: dict[str, TakeoverLease] = {}

        # Theater storage shared by object identity with utils.theater_activity.
        self._theater_last_activity: dict[str, float] = {}
        self._theater_activity_claims: dict[str, dict[str, float]] = {}
        self._theater_released_claims: dict[str, float] = {}
        self._theater_claim_sessions: dict[str, tuple[str, str, int]] = {}
        self._theater_legacy_sessions: dict[str, tuple[str, str, int]] = {}
        self._theater_ended_sessions: dict[tuple[str, str], tuple[int, float]] = {}
        self._theater_released_claim_expiries: dict[str, float] = {}
        self._theater_ended_session_expiries: dict[tuple[str, str], float] = {}
        self._theater_claim_leases: dict[tuple[str, str], TakeoverLease] = {}
        self._theater_legacy_leases: dict[str, TakeoverLease] = {}

        # Legacy route-state backing dicts synchronized with MutableMapping views.
        self._game_states: dict[tuple[str, str], dict] = {}
        self._visit_states: dict[str, dict] = {}
        self._icebreaker_states: dict[str, dict] = {}

    def _next_generation_locked(self) -> int:
        self._generation += 1
        return self._generation

    @staticmethod
    def _pop_hooks_locked(lease: TakeoverLease) -> list[Callable[[], None]]:
        hooks = list(lease._on_release_hooks)
        lease._on_release_hooks.clear()
        return hooks

    @staticmethod
    def _theater_key(lanlan_name: Any) -> str:
        return str(lanlan_name or "").strip()

    @staticmethod
    def _icebreaker_key(lanlan_name: Any) -> str:
        return str(lanlan_name or "").strip()

    @staticmethod
    def _exact_key(lanlan_name: Any) -> str:
        return str(lanlan_name or "")

    def _is_expired_locked(self, lease: TakeoverLease, current: float) -> bool:
        if lease.ttl_seconds is None or not lease.is_live:
            return False
        return (current - lease.last_refreshed_at) >= lease.ttl_seconds

    def _clear_legacy_slots_for_lease_locked(self, lease: TakeoverLease) -> None:
        """Invalidate only the legacy slot owned by ``lease``.

        Explicit (non-legacy) leases never own legacy route-state dicts and
        leave them untouched. For a legacy-managed GAME state still holding
        ``_takeover_token``, deactivate ``game_route_active`` in place without
        popping the dict so game_router's exit or sweep path can still release
        the session takeover token.
        """
        if not lease._legacy_managed:
            return
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict):
            return
        key = lease.lanlan_name
        if lease.kind is TakeoverKind.GAME:
            bound_state["game_route_active"] = False
            if bound_state.get("_takeover_token") is None:
                for slot_key, state in list(self._game_states.items()):
                    if slot_key[0] == key and state is bound_state:
                        self._game_states.pop(slot_key, None)
        elif lease.kind is TakeoverKind.VISIT:
            bound_state["visit_route_active"] = False
            if self._visit_states.get(key) is bound_state:
                self._visit_states.pop(key, None)
        elif lease.kind is TakeoverKind.ICEBREAKER:
            bound_state["icebreaker_active"] = False
            ice_key = self._icebreaker_key(key)
            for slot_key, state in list(self._icebreaker_states.items()):
                if self._icebreaker_key(slot_key) == ice_key and state is bound_state:
                    self._icebreaker_states.pop(slot_key, None)

    def _deactivate_legacy_slots_for_lease_locked(self, lease: TakeoverLease) -> None:
        """Flip the bound legacy slot's active flag off without dropping the slot."""
        if not lease._legacy_managed:
            return
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict):
            return
        if lease.kind is TakeoverKind.GAME:
            bound_state["game_route_active"] = False
        elif lease.kind is TakeoverKind.VISIT:
            bound_state["visit_route_active"] = False
        elif lease.kind is TakeoverKind.ICEBREAKER:
            bound_state["icebreaker_active"] = False

    def _legacy_game_holds_takeover_token_locked(self, lease: TakeoverLease) -> bool:
        """True when a legacy GAME lease's bound state still lives in _game_states with _takeover_token."""
        if not lease._legacy_managed or lease.kind is not TakeoverKind.GAME:
            return False
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict) or bound_state.get("_takeover_token") is None:
            return False
        return any(
            slot_lanlan == lease.lanlan_name and state is bound_state
            for (slot_lanlan, _game), state in self._game_states.items()
        )

    def _promote_remaining_legacy_exclusive_locked(self, key: str) -> TakeoverLease | None:
        """If ``key`` holds no live EXCLUSIVE lease, promote any remaining active legacy slot."""
        existing = self._exclusive_leases.get(key)
        if existing is not None and existing.is_live:
            return existing

        # 1. Active or draining GAME slot.
        matching_games = [
            state for (slot_lanlan, _game), state in self._game_states.items()
            if slot_lanlan == key and isinstance(state, dict)
        ]
        active_game = next((st for st in matching_games if st.get("game_route_active")), None)
        if active_game is not None:
            lease = TakeoverLease(
                lease_id=uuid.uuid4().hex,
                lanlan_name=key,
                kind=TakeoverKind.GAME,
                mode=LeaseMode.EXCLUSIVE,
                priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.GAME],
                owner_id=str(active_game.get("session_id") or active_game.get("game_type") or ""),
                generation=self._next_generation_locked(),
                phase=LeasePhase.ACTIVE,
                ttl_seconds=None,
                last_refreshed_at=time.monotonic(),
                payload={"state": active_game},
                _registry=self,
                _legacy_managed=True,
            )
            self._exclusive_leases[key] = lease
            return lease

        draining_game = next(
            (st for st in matching_games if st.get("_takeover_token") is not None),
            None,
        )
        if draining_game is not None:
            lease = TakeoverLease(
                lease_id=uuid.uuid4().hex,
                lanlan_name=key,
                kind=TakeoverKind.GAME,
                mode=LeaseMode.EXCLUSIVE,
                priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.GAME],
                owner_id=str(draining_game.get("session_id") or draining_game.get("game_type") or ""),
                generation=self._next_generation_locked(),
                phase=LeasePhase.DRAINING,
                ttl_seconds=None,
                last_refreshed_at=time.monotonic(),
                payload={"state": draining_game},
                _registry=self,
                _legacy_managed=True,
            )
            self._exclusive_leases[key] = lease
            return lease

        # 2. Active VISIT slot.
        visit_state = self._visit_states.get(key)
        if isinstance(visit_state, dict) and visit_state.get("visit_route_active"):
            lease = TakeoverLease(
                lease_id=uuid.uuid4().hex,
                lanlan_name=key,
                kind=TakeoverKind.VISIT,
                mode=LeaseMode.EXCLUSIVE,
                priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.VISIT],
                owner_id=str(visit_state.get("visit_id") or ""),
                generation=self._next_generation_locked(),
                phase=(
                    LeasePhase.RESERVED
                    if visit_state.get("phase") == "pending"
                    else LeasePhase.ACTIVE
                ),
                ttl_seconds=None,
                last_refreshed_at=time.monotonic(),
                payload={"state": visit_state},
                _registry=self,
                _legacy_managed=True,
            )
            self._exclusive_leases[key] = lease
            return lease

        # 3. Active ICEBREAKER slot.
        # ICEBREAKER leases are keyed by stripped name; never mutate a
        # different character key when ``key`` carries surrounding whitespace.
        ice_key = self._icebreaker_key(key)
        if ice_key and ice_key == key:
            ice_existing = self._exclusive_leases.get(ice_key)
            if ice_existing is not None and ice_existing.is_live:
                return ice_existing
            active_ice = next(
                (
                    st for slot_key, st in self._icebreaker_states.items()
                    if self._icebreaker_key(slot_key) == ice_key
                    and isinstance(st, dict)
                    and st.get("icebreaker_active")
                ),
                None,
            )
            if active_ice is not None:
                lease = TakeoverLease(
                    lease_id=uuid.uuid4().hex,
                    lanlan_name=ice_key,
                    kind=TakeoverKind.ICEBREAKER,
                    mode=LeaseMode.EXCLUSIVE,
                    priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.ICEBREAKER],
                    owner_id=str(active_ice.get("session_id") or ""),
                    generation=self._next_generation_locked(),
                    phase=LeasePhase.ACTIVE,
                    ttl_seconds=None,
                    last_refreshed_at=time.monotonic(),
                    payload={"state": active_ice},
                    _registry=self,
                    _legacy_managed=True,
                )
                self._exclusive_leases[ice_key] = lease
                return lease

        return None

    def _reconcile_legacy_exclusive_locked(
        self,
        key: str,
        hooks: list[Callable[[], None]],
    ) -> None:
        """Align a legacy-managed EXCLUSIVE lease with in-place state-dict flips."""
        lease = self._exclusive_leases.get(key)
        if lease is None or not lease._legacy_managed or not lease.is_live:
            return

        bound_state = lease.payload.get("state")

        if lease.kind is TakeoverKind.GAME:
            matching = [
                state for (slot_lanlan, _game), state in self._game_states.items()
                if slot_lanlan == key
            ]
            if isinstance(bound_state, dict):
                still_present = any(st is bound_state for st in matching)
                if not still_present:
                    self._exclusive_leases.pop(key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    return
                if lease._explicit_draining:
                    if bound_state.get("_takeover_token") is not None:
                        lease._draining_tracks_token = True
                        lease.phase = LeasePhase.DRAINING
                        return
                    if lease._draining_tracks_token:
                        self._exclusive_leases.pop(key, None)
                        lease.phase = LeasePhase.RELEASED
                        hooks.extend(self._pop_hooks_locked(lease))
                        return
                    lease.phase = LeasePhase.DRAINING
                    return
                if bound_state.get("game_route_active"):
                    lease.phase = LeasePhase.ACTIVE
                    return
                if bound_state.get("_takeover_token") is not None:
                    lease.phase = LeasePhase.DRAINING
                    return
                self._exclusive_leases.pop(key, None)
                lease.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(lease))
                return
            if lease._explicit_draining and matching:
                lease.phase = LeasePhase.DRAINING
                return
            self._exclusive_leases.pop(key, None)
            lease.phase = LeasePhase.RELEASED
            hooks.extend(self._pop_hooks_locked(lease))
            return

        if lease.kind is TakeoverKind.VISIT:
            state = self._visit_states.get(key)
            if isinstance(bound_state, dict) and state is not bound_state:
                self._exclusive_leases.pop(key, None)
                lease.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(lease))
                return
            if lease._explicit_draining:
                if state is not None:
                    lease.phase = LeasePhase.DRAINING
                    return
                self._exclusive_leases.pop(key, None)
                lease.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(lease))
                return
            if isinstance(state, dict) and state.get("visit_route_active"):
                lease.phase = (
                    LeasePhase.RESERVED
                    if state.get("phase") == "pending"
                    else LeasePhase.ACTIVE
                )
                return
            self._exclusive_leases.pop(key, None)
            lease.phase = LeasePhase.RELEASED
            hooks.extend(self._pop_hooks_locked(lease))
            return

        if lease.kind is TakeoverKind.ICEBREAKER:
            ice_key = self._icebreaker_key(key)
            if isinstance(bound_state, dict):
                still_present = (
                    self._icebreaker_states.get(ice_key) is bound_state
                    or any(
                        self._icebreaker_key(slot_key) == ice_key and st is bound_state
                        for slot_key, st in self._icebreaker_states.items()
                    )
                )
                if not still_present:
                    self._exclusive_leases.pop(key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    return
                if lease._explicit_draining:
                    lease.phase = LeasePhase.DRAINING
                    return
                if bound_state.get("icebreaker_active"):
                    lease.phase = LeasePhase.ACTIVE
                    return
                self._exclusive_leases.pop(key, None)
                lease.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(lease))
                return
            has_matching_ice = ice_key in self._icebreaker_states or any(
                self._icebreaker_key(slot_key) == ice_key
                for slot_key in self._icebreaker_states
            )
            if lease._explicit_draining and has_matching_ice:
                lease.phase = LeasePhase.DRAINING
                return
            self._exclusive_leases.pop(key, None)
            lease.phase = LeasePhase.RELEASED
            hooks.extend(self._pop_hooks_locked(lease))

    def _evict_expired_exclusive_for_key_locked(
        self,
        key: str,
        current: float,
        hooks: list[Callable[[], None]],
    ) -> int:
        self._reconcile_legacy_exclusive_locked(key, hooks)
        lease = self._exclusive_leases.get(key)
        if lease is None:
            self._promote_remaining_legacy_exclusive_locked(key)
            return 0
        if self._is_expired_locked(lease, current):
            self._exclusive_leases.pop(key, None)
            lease.phase = LeasePhase.EXPIRED
            self._clear_legacy_slots_for_lease_locked(lease)
            hooks.extend(self._pop_hooks_locked(lease))
            self._promote_remaining_legacy_exclusive_locked(key)
            return 1
        return 0

    def _record_released_claim_locked(
        self,
        claim_id: str,
        current: float,
        ttl_seconds: float,
    ) -> None:
        self._theater_released_claims[claim_id] = current
        new_expiry = current + ttl_seconds * 5
        prev_expiry = self._theater_released_claim_expiries.get(claim_id)
        self._theater_released_claim_expiries[claim_id] = (
            max(prev_expiry, new_expiry) if prev_expiry is not None else new_expiry
        )

    def _record_ended_session_locked(
        self,
        identity: tuple[str, str],
        lifecycle: int,
        current: float,
        ttl_seconds: float,
    ) -> None:
        previous = self._theater_ended_sessions.get(identity)
        self._theater_ended_sessions[identity] = (
            max(lifecycle, previous[0] if previous else lifecycle),
            current,
        )
        new_expiry = current + ttl_seconds * 5
        prev_expiry = self._theater_ended_session_expiries.get(identity)
        self._theater_ended_session_expiries[identity] = (
            max(prev_expiry, new_expiry) if prev_expiry is not None else new_expiry
        )

    def _prune_theater_tombstones_locked(
        self,
        current: float,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> None:
        retention = ttl_seconds * 5
        for claim, stamp in list(self._theater_released_claims.items()):
            expires_at = self._theater_released_claim_expiries.get(claim)
            expired = (
                current >= expires_at
                if expires_at is not None
                else (current - stamp) >= retention
            )
            if expired:
                self._theater_released_claims.pop(claim, None)
                self._theater_released_claim_expiries.pop(claim, None)
        for claim in list(self._theater_released_claim_expiries.keys()):
            if claim not in self._theater_released_claims:
                self._theater_released_claim_expiries.pop(claim, None)
        for ended_identity, (_, stamp) in list(self._theater_ended_sessions.items()):
            expires_at = self._theater_ended_session_expiries.get(ended_identity)
            expired = (
                current >= expires_at
                if expires_at is not None
                else (current - stamp) >= retention
            )
            if expired:
                self._theater_ended_sessions.pop(ended_identity, None)
                self._theater_ended_session_expiries.pop(ended_identity, None)
        for ended_identity in list(self._theater_ended_session_expiries.keys()):
            if ended_identity not in self._theater_ended_sessions:
                self._theater_ended_session_expiries.pop(ended_identity, None)

    def _drop_claim_session_if_unreferenced_locked(self, claim_id: str) -> None:
        if not any(claim_id in claims for claims in self._theater_activity_claims.values()):
            self._theater_claim_sessions.pop(claim_id, None)

    def _claim_tombstone_ttl_locked(self, claim_id: str, fallback_ttl: float) -> float:
        best = fallback_ttl
        for (_char_key, cid), lease in self._theater_claim_leases.items():
            if cid == claim_id and lease.ttl_seconds is not None and lease.ttl_seconds > best:
                best = lease.ttl_seconds
        return best

    def _live_barrier_locked(self, key: str) -> TakeoverLease | None:
        explicit = self._barriers.get(key)
        if explicit is not None and explicit.is_live:
            return explicit
        legacy = self._legacy_barriers.get(key)
        if legacy is not None and legacy.is_live:
            return legacy
        return None

    def _evict_expired_theater_for_key_locked(
        self,
        key: str,
        current: float,
        ttl_seconds: float,
        hooks: list[Callable[[], None]],
    ) -> int:
        evicted = 0
        evicted_claims: list[str] = []
        claims = self._theater_activity_claims.get(key)
        if claims is not None:
            for claim_id, stamp in list(claims.items()):
                lease = self._theater_claim_leases.get((key, claim_id))
                eff_ttl = (
                    lease.ttl_seconds
                    if lease is not None and lease.ttl_seconds is not None
                    else ttl_seconds
                )
                if current - stamp >= eff_ttl:
                    claims.pop(claim_id, None)
                    evicted_claims.append(claim_id)
                    evicted += 1
                    if lease is not None and lease.is_live:
                        self._theater_claim_leases.pop((key, claim_id), None)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
            if not claims:
                self._theater_activity_claims.pop(key, None)
        if evicted_claims:
            remaining_claims = {
                cid
                for other_claims in self._theater_activity_claims.values()
                for cid in other_claims
            }
            for claim_id in evicted_claims:
                if claim_id not in remaining_claims:
                    self._theater_claim_sessions.pop(claim_id, None)

        last = self._theater_last_activity.get(key) if key else None
        if last is not None:
            legacy_lease = self._theater_legacy_leases.get(key)
            eff_ttl = (
                legacy_lease.ttl_seconds
                if legacy_lease is not None and legacy_lease.ttl_seconds is not None
                else ttl_seconds
            )
            if current - last >= eff_ttl:
                self._theater_last_activity.pop(key, None)
                self._theater_legacy_sessions.pop(key, None)
                evicted += 1
                if legacy_lease is not None and legacy_lease.is_live:
                    self._theater_legacy_leases.pop(key, None)
                    legacy_lease.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(legacy_lease))
        return evicted

    def _terminate_theater_claim_locked(
        self,
        claim_id: str,
        phase: LeasePhase,
        hooks: list[Callable[[], None]],
        *,
        lanlan_name: str | None = None,
    ) -> bool:
        if lanlan_name is not None:
            lease = self._theater_claim_leases.pop((lanlan_name, claim_id), None)
            if lease is not None and lease.is_live:
                lease.phase = phase
                hooks.extend(self._pop_hooks_locked(lease))
                return True
            return False
        terminated = False
        for lease_key in [k for k in self._theater_claim_leases if k[1] == claim_id]:
            lease = self._theater_claim_leases.pop(lease_key, None)
            if lease is not None and lease.is_live:
                lease.phase = phase
                hooks.extend(self._pop_hooks_locked(lease))
                terminated = True
        return terminated

    def _terminate_theater_legacy_locked(
        self,
        key: str,
        phase: LeasePhase,
        hooks: list[Callable[[], None]],
    ) -> bool:
        lease = self._theater_legacy_leases.pop(key, None)
        if lease is not None and lease.is_live:
            lease.phase = phase
            hooks.extend(self._pop_hooks_locked(lease))
            return True
        return False

    def _upsert_theater_lease_locked(
        self,
        key: str,
        *,
        claim_id: str,
        current: float,
        ttl_seconds: Optional[float],
        payload: dict[str, Any] | None,
        initial_hooks: list[Callable[[], None]],
        session_scope: Optional[tuple[str, str, int]],
        hooks: list[Callable[[], None]],
        preserve_same_holder: bool,
    ) -> TakeoverLease:
        if claim_id:
            existing = self._theater_claim_leases.get((key, claim_id))
            if preserve_same_holder and existing is not None and existing.is_live:
                existing.last_refreshed_at = current
                if ttl_seconds is not None:
                    existing.ttl_seconds = ttl_seconds
                if payload:
                    existing.payload.update(payload)
                if initial_hooks:
                    existing._on_release_hooks.extend(initial_hooks)
                self._theater_claim_sessions.pop(claim_id, None)
                self._theater_activity_claims.setdefault(key, {})[claim_id] = current
                if session_scope is not None and session_scope[1]:
                    self._theater_claim_sessions[claim_id] = session_scope
                return existing
            self._terminate_theater_claim_locked(
                claim_id, LeasePhase.REVOKED, hooks, lanlan_name=key
            )
            self._theater_claim_sessions.pop(claim_id, None)
            lease = TakeoverLease(
                lease_id=uuid.uuid4().hex,
                lanlan_name=key,
                kind=TakeoverKind.THEATER,
                mode=LeaseMode.SHARED_TTL,
                priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.THEATER],
                owner_id=claim_id,
                generation=self._next_generation_locked(),
                phase=LeasePhase.ACTIVE,
                ttl_seconds=ttl_seconds,
                last_refreshed_at=current,
                payload=dict(payload) if payload else {},
                _on_release_hooks=list(initial_hooks),
                _registry=self,
            )
            self._theater_activity_claims.setdefault(key, {})[claim_id] = current
            self._theater_claim_leases[(key, claim_id)] = lease
            if session_scope is not None and session_scope[1]:
                self._theater_claim_sessions[claim_id] = session_scope
            return lease

        existing_legacy = self._theater_legacy_leases.get(key)
        if preserve_same_holder and existing_legacy is not None and existing_legacy.is_live:
            existing_legacy.last_refreshed_at = current
            if ttl_seconds is not None:
                existing_legacy.ttl_seconds = ttl_seconds
            if payload:
                existing_legacy.payload.update(payload)
            if initial_hooks:
                existing_legacy._on_release_hooks.extend(initial_hooks)
            self._theater_legacy_sessions.pop(key, None)
            self._theater_last_activity[key] = current
            if session_scope is not None and session_scope[1]:
                self._theater_legacy_sessions[key] = session_scope
            return existing_legacy

        self._terminate_theater_legacy_locked(key, LeasePhase.REVOKED, hooks)
        self._theater_legacy_sessions.pop(key, None)
        lease = TakeoverLease(
            lease_id=uuid.uuid4().hex,
            lanlan_name=key,
            kind=TakeoverKind.THEATER,
            mode=LeaseMode.SHARED_TTL,
            priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.THEATER],
            owner_id="",
            generation=self._next_generation_locked(),
            phase=LeasePhase.ACTIVE,
            ttl_seconds=ttl_seconds,
            last_refreshed_at=current,
            payload=dict(payload) if payload else {},
            _on_release_hooks=list(initial_hooks),
            _registry=self,
        )
        self._theater_last_activity[key] = current
        self._theater_legacy_leases[key] = lease
        if session_scope is not None and session_scope[1]:
            self._theater_legacy_sessions[key] = session_scope
        return lease

    def _verify_acquired_holder_after_hooks(
        self,
        lease: TakeoverLease,
        *,
        now: float | None = None,
    ) -> None:
        """Ensure a newly acquired lease is still the live, non-expired current holder after hooks run."""
        check_now = time.monotonic() if now is None else now
        expired_hooks: list[Callable[[], None]] = []
        expired_during_hooks = False
        blocking_kind: TakeoverKind | None = None
        blocking_owner_id: str | None = None

        with self._lock:
            if self._is_current_holder_locked(lease) and lease.is_live:
                if lease.mode is LeaseMode.EXCLUSIVE and self._is_expired_locked(lease, check_now):
                    self._exclusive_leases.pop(lease.lanlan_name, None)
                    lease.phase = LeasePhase.EXPIRED
                    self._clear_legacy_slots_for_lease_locked(lease)
                    expired_hooks.extend(self._pop_hooks_locked(lease))
                    self._promote_remaining_legacy_exclusive_locked(lease.lanlan_name)
                    expired_during_hooks = True
                elif lease.mode is LeaseMode.SHARED_TTL:
                    eff_ttl = (
                        lease.ttl_seconds
                        if lease.ttl_seconds is not None
                        else THEATER_ACTIVITY_TTL_SECONDS
                    )
                    if check_now - lease.last_refreshed_at >= eff_ttl:
                        if lease.owner_id:
                            self._theater_claim_leases.pop(
                                (lease.lanlan_name, lease.owner_id), None
                            )
                            claims = self._theater_activity_claims.get(lease.lanlan_name)
                            if claims is not None:
                                claims.pop(lease.owner_id, None)
                                if not claims:
                                    self._theater_activity_claims.pop(lease.lanlan_name, None)
                            self._drop_claim_session_if_unreferenced_locked(lease.owner_id)
                        else:
                            self._theater_legacy_leases.pop(lease.lanlan_name, None)
                            self._theater_last_activity.pop(lease.lanlan_name, None)
                            self._theater_legacy_sessions.pop(lease.lanlan_name, None)
                        lease.phase = LeasePhase.EXPIRED
                        expired_hooks.extend(self._pop_hooks_locked(lease))
                        expired_during_hooks = True
                if not expired_during_hooks:
                    return
            else:
                blocking: TakeoverLease | None = None
                if lease.mode is LeaseMode.BARRIER:
                    blocking = self._barriers.get(lease.lanlan_name)
                elif lease.mode is LeaseMode.EXCLUSIVE:
                    blocking = (
                        self._exclusive_leases.get(lease.lanlan_name)
                        or self._live_barrier_locked(lease.lanlan_name)
                    )
                elif lease.mode is LeaseMode.SHARED_TTL:
                    if lease.owner_id:
                        blocking = self._theater_claim_leases.get(
                            (lease.lanlan_name, lease.owner_id)
                        )
                    else:
                        blocking = self._theater_legacy_leases.get(lease.lanlan_name)
                blocking_kind = blocking.kind if blocking is not None else None
                blocking_owner_id = blocking.owner_id if blocking is not None else None

        if expired_hooks:
            _run_release_hooks(expired_hooks)
        if expired_during_hooks:
            raise TakeoverConflictError(
                f"acquired {lease.kind.value!r} lease for {lease.lanlan_name!r} expired while release hooks ran",
                lanlan_name=lease.lanlan_name,
                requested_kind=lease.kind,
                blocking_kind=lease.kind,
                blocking_owner_id=lease.owner_id,
            )
        raise TakeoverConflictError(
            f"acquired {lease.kind.value!r} lease for {lease.lanlan_name!r} was superseded during release hooks",
            lanlan_name=lease.lanlan_name,
            requested_kind=lease.kind,
            blocking_kind=blocking_kind,
            blocking_owner_id=blocking_owner_id,
        )

    # ------------------------------------------------------------------
    # Core lease lifecycle API (strictly synchronous; hooks run unlocked)
    # ------------------------------------------------------------------

    def acquire(
        self,
        lanlan_name: str,
        kind: TakeoverKind | str,
        *,
        owner_id: str = "",
        phase: LeasePhase = LeasePhase.ACTIVE,
        ttl_seconds: Optional[float] = None,
        allow_same_kind_supersede: bool = True,
        now: float | None = None,
        payload: Optional[dict[str, Any]] = None,
        on_release: Optional[Callable[[], None]] = None,
        session_scope: Optional[tuple[str, str, int]] = None,
    ) -> TakeoverLease:
        """Acquire a takeover lease for ``lanlan_name``.

        Enforces:
        - ``BARRIER`` blocks all new ``EXCLUSIVE`` acquisitions.
        - ``EXCLUSIVE`` kinds (``GAME``, ``VISIT``, ``ICEBREAKER``) are mutually
          exclusive per character; same-kind replacement revokes the previous
          lease (running its hooks outside the lock) when
          ``allow_same_kind_supersede=True``.
        - ``THEATER`` (``SHARED_TTL``) coexists with ``EXCLUSIVE`` and enforces
          release tombstones and ended-session fences.
        """
        resolved_kind = normalize_takeover_kind(kind)
        if resolved_kind is None:
            raise ValueError(f"unsupported takeover kind: {kind!r}")

        current = time.monotonic() if now is None else now
        mode = TAKEOVER_KIND_MODES[resolved_kind]
        priority = TAKEOVER_KIND_PRIORITIES[resolved_kind]
        initial_hooks: list[Callable[[], None]] = [on_release] if on_release is not None else []
        lease_payload = dict(payload) if payload is not None else {}

        if resolved_kind is TakeoverKind.CHARACTER_MUTATION:
            if ttl_seconds is not None:
                raise ValueError("CHARACTER_MUTATION barriers do not support ttl_seconds")
            key = self._exact_key(lanlan_name)
            if not key:
                raise ValueError("lanlan_name must be non-empty")
            hooks: list[Callable[[], None]] = []
            with self._lock:
                existing = self._barriers.get(key)
                if existing is not None and existing.is_live:
                    if not allow_same_kind_supersede:
                        raise TakeoverConflictError(
                            f"character mutation barrier already active for {key!r}",
                            lanlan_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=TakeoverKind.CHARACTER_MUTATION,
                            blocking_owner_id=existing.owner_id,
                        )
                    existing.phase = LeasePhase.REVOKED
                    hooks.extend(self._pop_hooks_locked(existing))
                elif not allow_same_kind_supersede:
                    legacy_existing = self._legacy_barriers.get(key)
                    if legacy_existing is not None and legacy_existing.is_live:
                        raise TakeoverConflictError(
                            f"character mutation barrier already active for {key!r}",
                            lanlan_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=TakeoverKind.CHARACTER_MUTATION,
                            blocking_owner_id=legacy_existing.owner_id,
                        )
                lease = TakeoverLease(
                    lease_id=uuid.uuid4().hex,
                    lanlan_name=key,
                    kind=resolved_kind,
                    mode=mode,
                    priority=priority,
                    owner_id=owner_id or "character_mutation",
                    generation=self._next_generation_locked(),
                    phase=LeasePhase.ACTIVE,
                    ttl_seconds=ttl_seconds,
                    last_refreshed_at=current,
                    payload=lease_payload,
                    _on_release_hooks=initial_hooks,
                    _registry=self,
                )
                self._barriers[key] = lease
            _run_release_hooks(hooks)
            if hooks:
                self._verify_acquired_holder_after_hooks(lease, now=now)
            return lease

        if resolved_kind is TakeoverKind.THEATER:
            key = self._theater_key(lanlan_name)
            if not key:
                raise ValueError("lanlan_name must be non-empty")
            eff_ttl = THEATER_ACTIVITY_TTL_SECONDS if ttl_seconds is None else float(ttl_seconds)
            hooks = []
            with self._lock:
                self._prune_theater_tombstones_locked(current)
                if owner_id and owner_id in self._theater_released_claims:
                    raise TakeoverConflictError(
                        f"theater claim {owner_id!r} was already released",
                        lanlan_name=key,
                        requested_kind=resolved_kind,
                        blocking_kind=TakeoverKind.THEATER,
                        blocking_owner_id=owner_id,
                    )
                if session_scope is not None:
                    story_id, session_id, lifecycle = session_scope
                    if session_id:
                        ended = self._theater_ended_sessions.get((story_id, session_id))
                        if ended and lifecycle <= ended[0]:
                            raise TakeoverConflictError(
                                f"theater session {(story_id, session_id)!r} lifecycle {lifecycle} already ended",
                                lanlan_name=key,
                                requested_kind=resolved_kind,
                                blocking_kind=TakeoverKind.THEATER,
                                blocking_owner_id=session_id,
                            )

                lease = self._upsert_theater_lease_locked(
                    key,
                    claim_id=owner_id,
                    current=current,
                    ttl_seconds=eff_ttl,
                    payload=lease_payload,
                    initial_hooks=initial_hooks,
                    session_scope=session_scope,
                    hooks=hooks,
                    preserve_same_holder=False,
                )
            _run_release_hooks(hooks)
            self._verify_acquired_holder_after_hooks(lease, now=now)
            return lease

        # EXCLUSIVE kinds: GAME, VISIT, ICEBREAKER.
        if phase not in _ACTIVE_PHASES:
            raise ValueError(f"initial phase must be RESERVED or ACTIVE, got {phase!r}")
        key = (
            self._icebreaker_key(lanlan_name)
            if resolved_kind is TakeoverKind.ICEBREAKER
            else self._exact_key(lanlan_name)
        )
        if not key:
            raise ValueError("lanlan_name must be non-empty")

        hooks = []
        conflict: TakeoverConflictError | None = None
        lease: TakeoverLease | None = None
        with self._lock:
            self._evict_expired_exclusive_for_key_locked(key, current, hooks)

            barrier = self._live_barrier_locked(key)
            if barrier is not None and barrier.is_live:
                conflict = TakeoverConflictError(
                    f"character {key!r} is locked by a character mutation barrier",
                    lanlan_name=key,
                    requested_kind=resolved_kind,
                    blocking_kind=TakeoverKind.CHARACTER_MUTATION,
                    blocking_owner_id=barrier.owner_id,
                )
            else:
                existing = self._exclusive_leases.get(key)
                if existing is not None and existing.is_live:
                    if existing.kind is not resolved_kind:
                        conflict = TakeoverConflictError(
                            f"character {key!r} already holds exclusive lease {existing.kind.value!r}",
                            lanlan_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=existing.kind,
                            blocking_owner_id=existing.owner_id,
                        )
                    elif not allow_same_kind_supersede:
                        conflict = TakeoverConflictError(
                            f"character {key!r} already holds same-kind lease {existing.kind.value!r}",
                            lanlan_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=existing.kind,
                            blocking_owner_id=existing.owner_id,
                        )
                    else:
                        existing.phase = LeasePhase.REVOKED
                        if existing._legacy_managed:
                            self._clear_legacy_slots_for_lease_locked(existing)
                        hooks.extend(self._pop_hooks_locked(existing))

                if conflict is None:
                    lease = TakeoverLease(
                        lease_id=uuid.uuid4().hex,
                        lanlan_name=key,
                        kind=resolved_kind,
                        mode=mode,
                        priority=priority,
                        owner_id=owner_id,
                        generation=self._next_generation_locked(),
                        phase=phase,
                        ttl_seconds=ttl_seconds,
                        last_refreshed_at=current,
                        payload=lease_payload,
                        _on_release_hooks=initial_hooks,
                        _registry=self,
                    )
                    self._exclusive_leases[key] = lease

        _run_release_hooks(hooks)
        if conflict is not None:
            raise conflict
        assert lease is not None
        if hooks or lease.ttl_seconds is not None:
            self._verify_acquired_holder_after_hooks(lease, now=now)
        return lease

    def add_on_release_hook(
        self,
        lease: TakeoverLease,
        hook: Callable[[], None],
    ) -> bool:
        """Attach a release hook thread-safely; invoke immediately outside the lock if already terminated."""
        run_now = False
        with self._lock:
            if self._is_current_holder_locked(lease) and lease.is_live:
                lease._on_release_hooks.append(hook)
                return True
            run_now = True
        if run_now:
            _run_release_hooks([hook])
        return False

    def _is_current_holder_locked(self, lease: TakeoverLease) -> bool:
        if lease.mode is LeaseMode.BARRIER:
            table = self._legacy_barriers if lease._legacy_managed else self._barriers
            current = table.get(lease.lanlan_name)
            return current is lease and current.generation == lease.generation
        if lease.mode is LeaseMode.EXCLUSIVE:
            current = self._exclusive_leases.get(lease.lanlan_name)
            return current is lease and current.generation == lease.generation
        if lease.mode is LeaseMode.SHARED_TTL:
            if lease.owner_id:
                current = self._theater_claim_leases.get((lease.lanlan_name, lease.owner_id))
            else:
                current = self._theater_legacy_leases.get(lease.lanlan_name)
            return current is lease and current.generation == lease.generation
        return False

    def enter_draining(self, lease: TakeoverLease) -> bool:
        """Move a current RESERVED/ACTIVE lease into DRAINING (is_active=False, is_locked=True)."""
        with self._lock:
            if not self._is_current_holder_locked(lease):
                return False
            if lease.phase not in _ACTIVE_PHASES:
                return False
            lease.phase = LeasePhase.DRAINING
            lease._explicit_draining = True
            if lease._legacy_managed:
                if self._legacy_game_holds_takeover_token_locked(lease):
                    lease._draining_tracks_token = True
                self._deactivate_legacy_slots_for_lease_locked(lease)
            return True

    def _refresh_exclusive_lease_locked(
        self,
        lease: TakeoverLease,
        current: float,
        hooks: list[Callable[[], None]],
    ) -> bool:
        if lease._legacy_managed:
            self._reconcile_legacy_exclusive_locked(lease.lanlan_name, hooks)
            if not self._is_current_holder_locked(lease) or not lease.is_live:
                self._promote_remaining_legacy_exclusive_locked(lease.lanlan_name)
                return False
        if self._is_expired_locked(lease, current):
            self._exclusive_leases.pop(lease.lanlan_name, None)
            lease.phase = LeasePhase.EXPIRED
            self._clear_legacy_slots_for_lease_locked(lease)
            hooks.extend(self._pop_hooks_locked(lease))
            self._promote_remaining_legacy_exclusive_locked(lease.lanlan_name)
            return False
        lease.last_refreshed_at = current
        return True

    def refresh(self, lease: TakeoverLease, *, now: float | None = None) -> bool:
        """Refresh a live, non-expired lease's TTL heartbeat; expire and run hooks if overdue."""
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        refreshed = False
        with self._lock:
            if not self._is_current_holder_locked(lease) or not lease.is_live:
                return False
            if lease.mode is LeaseMode.EXCLUSIVE:
                refreshed = self._refresh_exclusive_lease_locked(lease, current, hooks)
            elif lease.mode is LeaseMode.SHARED_TTL:
                eff_ttl = (
                    lease.ttl_seconds
                    if lease.ttl_seconds is not None
                    else THEATER_ACTIVITY_TTL_SECONDS
                )
                if lease.owner_id:
                    claims = self._theater_activity_claims.get(lease.lanlan_name)
                    stamp = (
                        claims.get(lease.owner_id, lease.last_refreshed_at)
                        if claims is not None
                        else lease.last_refreshed_at
                    )
                    if current - stamp >= eff_ttl:
                        self._theater_claim_leases.pop(
                            (lease.lanlan_name, lease.owner_id), None
                        )
                        if claims is not None:
                            claims.pop(lease.owner_id, None)
                            if not claims:
                                self._theater_activity_claims.pop(lease.lanlan_name, None)
                        self._drop_claim_session_if_unreferenced_locked(lease.owner_id)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
                        refreshed = False
                    else:
                        lease.last_refreshed_at = current
                        self._theater_activity_claims.setdefault(lease.lanlan_name, {})[
                            lease.owner_id
                        ] = current
                        refreshed = True
                else:
                    stamp = self._theater_last_activity.get(
                        lease.lanlan_name, lease.last_refreshed_at
                    )
                    if current - stamp >= eff_ttl:
                        self._theater_legacy_leases.pop(lease.lanlan_name, None)
                        self._theater_last_activity.pop(lease.lanlan_name, None)
                        self._theater_legacy_sessions.pop(lease.lanlan_name, None)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
                        refreshed = False
                    else:
                        lease.last_refreshed_at = current
                        self._theater_last_activity[lease.lanlan_name] = current
                        refreshed = True
            else:
                lease.last_refreshed_at = current
                refreshed = True
        _run_release_hooks(hooks)
        return refreshed

    def release(self, lease: TakeoverLease, *, now: float | None = None) -> bool:
        """Release ``lease`` if it is still the current holder; stale handles are a no-op.

        When ``lease`` is a legacy-managed ``GAME`` lease whose bound state dict
        still holds ``_takeover_token`` in ``_game_route_states``, ``release()``
        keeps the character locked until ``game_router`` returns that token: it
        deactivates ``game_route_active`` in place, transitions the same handle
        to ``DRAINING`` (preserving its generation and ``on_release`` hooks),
        and returns ``False``. Once ``_takeover_token`` is popped, either a
        later ``release()`` call or the next registry query transitions the
        lease to ``RELEASED`` and invokes its hooks outside the lock.
        For a ``THEATER`` lease with a non-empty ``owner_id`` (an
        ``activity_claim_id`` representing one frontend theater window/owner),
        releasing the handle terminates that shared owner claim across every
        character and records a claim tombstone matching
        ``theater_activity.clear_theater_activity()``.
        """
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        released = False
        with self._lock:
            if not self._is_current_holder_locked(lease) or not lease.is_live:
                return False
            if self._legacy_game_holds_takeover_token_locked(lease):
                lease.phase = LeasePhase.DRAINING
                lease._explicit_draining = True
                lease._draining_tracks_token = True
                self._deactivate_legacy_slots_for_lease_locked(lease)
                return False
            released = True
            lease.phase = LeasePhase.RELEASED
            hooks.extend(self._pop_hooks_locked(lease))

            if lease.mode is LeaseMode.BARRIER:
                if lease._legacy_managed:
                    self._legacy_barriers.pop(lease.lanlan_name, None)
                else:
                    self._barriers.pop(lease.lanlan_name, None)
            elif lease.mode is LeaseMode.EXCLUSIVE:
                self._exclusive_leases.pop(lease.lanlan_name, None)
                self._clear_legacy_slots_for_lease_locked(lease)
                self._promote_remaining_legacy_exclusive_locked(lease.lanlan_name)
            elif lease.mode is LeaseMode.SHARED_TTL:
                eff_ttl = (
                    lease.ttl_seconds
                    if lease.ttl_seconds is not None
                    else THEATER_ACTIVITY_TTL_SECONDS
                )
                self._prune_theater_tombstones_locked(current)
                if lease.owner_id:
                    claim_ttl = self._claim_tombstone_ttl_locked(
                        lease.owner_id,
                        max(THEATER_ACTIVITY_TTL_SECONDS, eff_ttl),
                    )
                    self._theater_claim_leases.pop((lease.lanlan_name, lease.owner_id), None)
                    self._record_released_claim_locked(lease.owner_id, current, claim_ttl)
                    self._theater_claim_sessions.pop(lease.owner_id, None)
                    self._terminate_theater_claim_locked(
                        lease.owner_id, LeasePhase.RELEASED, hooks
                    )
                    for char_key, claims in list(self._theater_activity_claims.items()):
                        claims.pop(lease.owner_id, None)
                        if not claims:
                            self._theater_activity_claims.pop(char_key, None)
                else:
                    self._theater_legacy_leases.pop(lease.lanlan_name, None)
                    self._theater_last_activity.pop(lease.lanlan_name, None)
                    self._theater_legacy_sessions.pop(lease.lanlan_name, None)

        _run_release_hooks(hooks)
        return released

    def sweep_expired(
        self,
        *,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> int:
        """Evict every expired TTL-bounded lease and run their release hooks outside the lock."""
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        evicted = 0
        with self._lock:
            for key in list(self._exclusive_leases.keys()):
                evicted += self._evict_expired_exclusive_for_key_locked(key, current, hooks)
            self._prune_theater_tombstones_locked(current, theater_ttl_seconds)
            theater_keys = set(self._theater_activity_claims.keys()) | set(
                self._theater_last_activity.keys()
            )
            for key in list(theater_keys):
                evicted += self._evict_expired_theater_for_key_locked(
                    key, current, theater_ttl_seconds, hooks
                )
        _run_release_hooks(hooks)
        return evicted

    # ------------------------------------------------------------------
    # Synchronous multi-character mutation barrier API
    # ------------------------------------------------------------------

    def begin_character_mutation(self, *names: str) -> list[TakeoverLease]:
        """Synchronously install legacy name-scoped BARRIER leases for each non-empty character name."""
        current = time.monotonic()
        leases: list[TakeoverLease] = []
        with self._lock:
            for raw in names:
                name = self._exact_key(raw)
                if not name:
                    continue
                existing = self._legacy_barriers.get(name)
                if existing is not None and existing.is_live:
                    leases.append(existing)
                    continue
                lease = TakeoverLease(
                    lease_id=uuid.uuid4().hex,
                    lanlan_name=name,
                    kind=TakeoverKind.CHARACTER_MUTATION,
                    mode=LeaseMode.BARRIER,
                    priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.CHARACTER_MUTATION],
                    owner_id="character_mutation",
                    generation=self._next_generation_locked(),
                    phase=LeasePhase.ACTIVE,
                    ttl_seconds=None,
                    last_refreshed_at=current,
                    _registry=self,
                    _legacy_managed=True,
                )
                self._legacy_barriers[name] = lease
                leases.append(lease)
        return leases

    def end_character_mutation(self, *names: str) -> int:
        """Synchronously release legacy name-scoped BARRIER leases for ``names`` outside the lock.

        Explicit ``acquire(..., TakeoverKind.CHARACTER_MUTATION)`` barrier handles
        live in a separate slot and must be ended via their own ``release()`` call
        (or ``clear_barriers()`` / ``reset()``).
        """
        hooks: list[Callable[[], None]] = []
        released = 0
        with self._lock:
            for raw in names:
                name = self._exact_key(raw)
                if not name:
                    continue
                lease = self._legacy_barriers.pop(name, None)
                if lease is not None and lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    released += 1
        _run_release_hooks(hooks)
        return released

    def clear_barriers(self, *, legacy_only: bool = False) -> int:
        """Release active BARRIER leases (all by default, or only legacy name-scoped ones)."""
        hooks: list[Callable[[], None]] = []
        released = 0
        with self._lock:
            for lease in list(self._legacy_barriers.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    released += 1
            self._legacy_barriers.clear()
            if not legacy_only:
                for lease in list(self._barriers.values()):
                    if lease.is_live:
                        lease.phase = LeasePhase.RELEASED
                        hooks.extend(self._pop_hooks_locked(lease))
                        released += 1
                self._barriers.clear()
        _run_release_hooks(hooks)
        return released

    def has_barrier(self, lanlan_name: str, *, legacy_only: bool = False) -> bool:
        """True iff a CHARACTER_MUTATION barrier currently holds ``lanlan_name``."""
        key = self._exact_key(lanlan_name)
        with self._lock:
            if legacy_only:
                lease = self._legacy_barriers.get(key)
                return lease is not None and lease.is_live
            return self._live_barrier_locked(key) is not None

    def barrier_names(self, *, legacy_only: bool = False) -> tuple[str, ...]:
        """Snapshot of character names currently held by BARRIER leases."""
        with self._lock:
            if legacy_only:
                return tuple(
                    name for name, lease in self._legacy_barriers.items() if lease.is_live
                )
            names = [name for name, lease in self._barriers.items() if lease.is_live]
            names.extend(
                name
                for name, lease in self._legacy_barriers.items()
                if lease.is_live and name not in self._barriers
            )
            return tuple(names)

    # ------------------------------------------------------------------
    # Query API
    # ------------------------------------------------------------------

    def get_exclusive_lease(
        self,
        lanlan_name: str,
        *,
        kind: TakeoverKind | str | None = None,
        now: float | None = None,
    ) -> TakeoverLease | None:
        """Return the current live EXCLUSIVE lease for ``lanlan_name``, or ``None``."""
        current = time.monotonic() if now is None else now
        filter_kind = normalize_takeover_kind(kind) if kind is not None else None
        key = (
            self._icebreaker_key(lanlan_name)
            if filter_kind is TakeoverKind.ICEBREAKER
            else self._exact_key(lanlan_name)
        )
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._evict_expired_exclusive_for_key_locked(key, current, hooks)
            lease = self._exclusive_leases.get(key)
            if lease is None or not lease.is_live:
                result = None
            elif filter_kind is not None and lease.kind is not filter_kind:
                result = None
            else:
                result = lease
        _run_release_hooks(hooks)
        return result

    def is_active(
        self,
        lanlan_name: str,
        *,
        kind: TakeoverKind | str | None = None,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True if ``lanlan_name`` has an active takeover lease of ``kind`` (or any EXCLUSIVE)."""
        resolved = normalize_takeover_kind(kind) if kind is not None else None
        if resolved is TakeoverKind.CHARACTER_MUTATION:
            return self.has_barrier(lanlan_name)
        if resolved is TakeoverKind.THEATER:
            return self.is_theater_active(
                lanlan_name, now=now, ttl_seconds=theater_ttl_seconds
            )
        lease = self.get_exclusive_lease(lanlan_name, kind=resolved, now=now)
        return lease is not None and lease.is_active

    def is_locked(
        self,
        lanlan_name: str,
        *,
        exclude_kind: TakeoverKind | str | None = None,
        now: float | None = None,
        explicit_only: bool = False,
    ) -> bool:
        """Return True when ``lanlan_name``'s slot is locked by a barrier or another EXCLUSIVE lease.

        ``THEATER`` (``SHARED_TTL``) never locks out ``EXCLUSIVE`` routes,
        preserving production coexistence semantics.
        """
        current = time.monotonic() if now is None else now
        excluded = normalize_takeover_kind(exclude_kind)
        key = self._exact_key(lanlan_name)
        hooks: list[Callable[[], None]] = []
        locked = False
        with self._lock:
            barrier = self._live_barrier_locked(key)
            if barrier is not None and barrier.is_live:
                locked = True
            else:
                self._evict_expired_exclusive_for_key_locked(key, current, hooks)
                lease = self._exclusive_leases.get(key)
                if lease is not None and lease.is_locked:
                    if explicit_only and lease._legacy_managed:
                        locked = False
                    elif excluded is not None and lease.kind is excluded:
                        locked = False
                    else:
                        locked = True
        _run_release_hooks(hooks)
        return locked

    def has_blocking_activity(
        self,
        lanlan_name: str,
        *,
        include_theater: bool = True,
        include_icebreaker: bool = True,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Unified activity check across GAME, VISIT, optional ICEBREAKER, and optional THEATER."""
        lease = self.get_exclusive_lease(lanlan_name, now=now)
        if lease is not None and lease.is_active:
            if lease.kind is not TakeoverKind.ICEBREAKER or include_icebreaker:
                return True
        if lease is not None and (
            not lease.is_active
            or (lease.kind is TakeoverKind.ICEBREAKER and not include_icebreaker)
        ):
            exact_key = self._exact_key(lanlan_name)
            ice_key = self._icebreaker_key(lanlan_name)
            with self._lock:
                has_other_active_legacy = (
                    any(
                        slot_lanlan == exact_key
                        and isinstance(st, dict)
                        and bool(st.get("game_route_active"))
                        for (slot_lanlan, _game), st in self._game_states.items()
                    )
                    or (
                        isinstance(self._visit_states.get(exact_key), dict)
                        and bool(self._visit_states[exact_key].get("visit_route_active"))
                    )
                    or (
                        include_icebreaker
                        and bool(ice_key)
                        and any(
                            self._icebreaker_key(slot_key) == ice_key
                            and isinstance(st, dict)
                            and bool(st.get("icebreaker_active"))
                            for slot_key, st in self._icebreaker_states.items()
                        )
                    )
                )
            if has_other_active_legacy:
                return True
        if include_theater and self.is_theater_active(
            lanlan_name, now=now, ttl_seconds=theater_ttl_seconds
        ):
            return True
        return False

    def get_active_kinds(
        self,
        lanlan_name: str,
        *,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> tuple[TakeoverKind, ...]:
        """Return active kinds for ``lanlan_name`` ordered by descending priority."""
        kinds: list[TakeoverKind] = []
        if self.has_barrier(lanlan_name):
            kinds.append(TakeoverKind.CHARACTER_MUTATION)
        lease = self.get_exclusive_lease(lanlan_name, now=now)
        if lease is not None and lease.is_active:
            kinds.append(lease.kind)
        if self.is_theater_active(lanlan_name, now=now, ttl_seconds=theater_ttl_seconds):
            kinds.append(TakeoverKind.THEATER)
        kinds.sort(key=lambda item: TAKEOVER_KIND_PRIORITIES[item], reverse=True)
        return tuple(kinds)

    # ------------------------------------------------------------------
    # Theater SHARED_TTL operations (shared backing dicts with theater_activity)
    # ------------------------------------------------------------------

    def mark_theater_activity(
        self,
        lanlan_name: Any,
        *,
        now: float | None = None,
        activity_claim_id: str = "",
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Record active theater driving for ``lanlan_name`` (legacy + claim-aware)."""
        key = self._theater_key(lanlan_name)
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        result = False
        with self._lock:
            self._prune_theater_tombstones_locked(current, ttl_seconds)
            if activity_claim_id and activity_claim_id in self._theater_released_claims:
                result = False
            elif key:
                self._upsert_theater_lease_locked(
                    key,
                    claim_id=activity_claim_id,
                    current=current,
                    ttl_seconds=None,
                    payload=None,
                    initial_hooks=[],
                    session_scope=None,
                    hooks=hooks,
                    preserve_same_holder=True,
                )
                result = True
        _run_release_hooks(hooks)
        return result

    def clear_theater_activity(
        self,
        lanlan_name: Any,
        *,
        activity_claim_id: str = "",
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> None:
        """Release one theater claim (recording a tombstone) or the legacy unowned signal."""
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if activity_claim_id:
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                claim_ttl = self._claim_tombstone_ttl_locked(activity_claim_id, ttl_seconds)
                self._record_released_claim_locked(activity_claim_id, current, claim_ttl)
                self._theater_claim_sessions.pop(activity_claim_id, None)
                self._terminate_theater_claim_locked(
                    activity_claim_id, LeasePhase.RELEASED, hooks
                )
                for char_key, claims in list(self._theater_activity_claims.items()):
                    claims.pop(activity_claim_id, None)
                    if not claims:
                        self._theater_activity_claims.pop(char_key, None)
            else:
                key = self._theater_key(lanlan_name)
                self._theater_last_activity.pop(key, None)
                self._theater_legacy_sessions.pop(key, None)
                self._terminate_theater_legacy_locked(key, LeasePhase.RELEASED, hooks)
        _run_release_hooks(hooks)

    def clear_all_theater_activity(self) -> int:
        """Clear every theater dict in place and run release hooks outside the lock."""
        hooks: list[Callable[[], None]] = []
        released = 0
        with self._lock:
            for lease in list(self._theater_claim_leases.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    released += 1
            for lease in list(self._theater_legacy_leases.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    released += 1
            self._theater_claim_leases.clear()
            self._theater_legacy_leases.clear()
            self._theater_last_activity.clear()
            self._theater_activity_claims.clear()
            self._theater_released_claims.clear()
            self._theater_claim_sessions.clear()
            self._theater_legacy_sessions.clear()
            self._theater_ended_sessions.clear()
            self._theater_released_claim_expiries.clear()
            self._theater_ended_session_expiries.clear()
        _run_release_hooks(hooks)
        return released

    def is_theater_active(
        self,
        lanlan_name: Any,
        *,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True while ``lanlan_name`` has a live non-expired theater claim or legacy signal."""
        key = self._theater_key(lanlan_name)
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        active = False
        with self._lock:
            self._evict_expired_theater_for_key_locked(key, current, ttl_seconds, hooks)
            if self._theater_activity_claims.get(key):
                active = True
            elif key and key in self._theater_last_activity:
                active = True
        _run_release_hooks(hooks)
        return active

    def can_retire_cancelled_theater_start(
        self,
        story_id: str,
        session_id: str,
        lifecycle: int,
        claim_id: str,
        *,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return False if another live theater owner currently holds the same session scope."""
        current = time.monotonic() if now is None else now
        scope = (story_id, session_id, lifecycle)
        with self._lock:
            for char_key, claims in self._theater_activity_claims.items():
                for owner, stamp in claims.items():
                    if owner == claim_id or self._theater_claim_sessions.get(owner) != scope:
                        continue
                    lease = self._theater_claim_leases.get((char_key, owner))
                    eff_ttl = (
                        lease.ttl_seconds
                        if lease is not None and lease.ttl_seconds is not None
                        else ttl_seconds
                    )
                    if current - stamp < eff_ttl:
                        return False
            for name, owned in self._theater_legacy_sessions.items():
                if owned != scope:
                    continue
                last = self._theater_last_activity.get(name)
                if last is None:
                    continue
                legacy_lease = self._theater_legacy_leases.get(name)
                eff_ttl = (
                    legacy_lease.ttl_seconds
                    if legacy_lease is not None and legacy_lease.ttl_seconds is not None
                    else ttl_seconds
                )
                if current - last < eff_ttl:
                    return False
        return True

    def note_theater_session_response(
        self,
        response: Any,
        *,
        activity_claim_id: str = "",
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Update theater lease state from a successful theater session payload."""
        if not isinstance(response, Mapping) or response.get("ok") is not True:
            return False
        session = response.get("session")
        participants = response.get("participants")
        if not isinstance(session, Mapping) or not isinstance(participants, Mapping):
            return False
        name = self._theater_key(participants.get("catgirl_name"))
        if not name:
            return False
        story_id = self._theater_key(session.get("story_package_id"))
        session_id = self._theater_key(session.get("session_id"))
        lifecycle = session.get("lifecycle_revision", 0)
        if not isinstance(lifecycle, int) or isinstance(lifecycle, bool):
            lifecycle = 0
        scope = (story_id, session_id, lifecycle)
        identity = (story_id, session_id)
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []

        if session.get("status") == "ended":
            with self._lock:
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                if session_id:
                    max_ttl_by_claim: dict[str, float] = {}
                    for (_char_key, cid), lease in self._theater_claim_leases.items():
                        if lease.ttl_seconds is not None:
                            prev = max_ttl_by_claim.get(cid)
                            if prev is None or lease.ttl_seconds > prev:
                                max_ttl_by_claim[cid] = lease.ttl_seconds
                    ended_ttl = ttl_seconds
                    for claim, owned in list(self._theater_claim_sessions.items()):
                        if owned[:2] == identity and owned[2] <= lifecycle:
                            claim_ttl = max(ttl_seconds, max_ttl_by_claim.get(claim, ttl_seconds))
                            if claim_ttl > ended_ttl:
                                ended_ttl = claim_ttl
                            self._record_released_claim_locked(claim, current, claim_ttl)
                            self._theater_claim_sessions.pop(claim, None)
                            self._terminate_theater_claim_locked(
                                claim, LeasePhase.RELEASED, hooks
                            )
                            for char_key, claims in list(self._theater_activity_claims.items()):
                                claims.pop(claim, None)
                                if not claims:
                                    self._theater_activity_claims.pop(char_key, None)
                    for legacy_name, owned in list(self._theater_legacy_sessions.items()):
                        if owned[:2] == identity and owned[2] <= lifecycle:
                            legacy_lease = self._theater_legacy_leases.get(legacy_name)
                            if (
                                legacy_lease is not None
                                and legacy_lease.ttl_seconds is not None
                                and legacy_lease.ttl_seconds > ended_ttl
                            ):
                                ended_ttl = legacy_lease.ttl_seconds
                            self._theater_last_activity.pop(legacy_name, None)
                            self._theater_legacy_sessions.pop(legacy_name, None)
                            self._terminate_theater_legacy_locked(
                                legacy_name, LeasePhase.RELEASED, hooks
                            )
                    owned = self._theater_claim_sessions.get(activity_claim_id)
                    if activity_claim_id and (
                        owned is None or (owned[:2] == identity and owned[2] <= lifecycle)
                    ):
                        claim_ttl = max(
                            ttl_seconds,
                            max_ttl_by_claim.get(activity_claim_id, ttl_seconds),
                        )
                        if claim_ttl > ended_ttl:
                            ended_ttl = claim_ttl
                        self._record_released_claim_locked(
                            activity_claim_id, current, claim_ttl
                        )
                        self._theater_claim_sessions.pop(activity_claim_id, None)
                        self._terminate_theater_claim_locked(
                            activity_claim_id, LeasePhase.RELEASED, hooks
                        )
                        for char_key, claims in list(self._theater_activity_claims.items()):
                            claims.pop(activity_claim_id, None)
                            if not claims:
                                self._theater_activity_claims.pop(char_key, None)
                    self._record_ended_session_locked(identity, lifecycle, current, ended_ttl)
                else:
                    if activity_claim_id:
                        claim_ttl = self._claim_tombstone_ttl_locked(
                            activity_claim_id, ttl_seconds
                        )
                        self._record_released_claim_locked(
                            activity_claim_id, current, claim_ttl
                        )
                        self._theater_claim_sessions.pop(activity_claim_id, None)
                        self._terminate_theater_claim_locked(
                            activity_claim_id, LeasePhase.RELEASED, hooks
                        )
                        for char_key, claims in list(self._theater_activity_claims.items()):
                            claims.pop(activity_claim_id, None)
                            if not claims:
                                self._theater_activity_claims.pop(char_key, None)
                    else:
                        self._theater_last_activity.pop(name, None)
                        self._theater_legacy_sessions.pop(name, None)
                        self._terminate_theater_legacy_locked(name, LeasePhase.RELEASED, hooks)
            _run_release_hooks(hooks)
            return True

        claimed = False
        with self._lock:
            self._prune_theater_tombstones_locked(current, ttl_seconds)
            ended = self._theater_ended_sessions.get(identity) if session_id else None
            if ended and lifecycle <= ended[0]:
                return False
            if activity_claim_id and activity_claim_id in self._theater_released_claims:
                return False
            self._upsert_theater_lease_locked(
                name,
                claim_id=activity_claim_id,
                current=current,
                ttl_seconds=None,
                payload=None,
                initial_hooks=[],
                session_scope=scope if session_id else None,
                hooks=hooks,
                preserve_same_holder=True,
            )
            claimed = True
        _run_release_hooks(hooks)
        return claimed

    # ------------------------------------------------------------------
    # Bidirectional legacy slot sync helpers (GAME / VISIT / ICEBREAKER)
    # ------------------------------------------------------------------

    def _sync_legacy_exclusive_locked(
        self,
        lanlan_key: str,
        kind: TakeoverKind,
        *,
        active: bool,
        draining: bool,
        phase: LeasePhase,
        owner_id: str,
        state: dict,
        hooks: list[Callable[[], None]],
    ) -> None:
        if not active and not draining:
            self._reconcile_legacy_exclusive_locked(lanlan_key, hooks)
            return

        existing = self._exclusive_leases.get(lanlan_key)
        if existing is not None and existing.is_live and existing.kind is not kind:
            self._reconcile_legacy_exclusive_locked(lanlan_key, hooks)
            existing = self._exclusive_leases.get(lanlan_key)

        if existing is not None and existing.is_live:
            if not existing._legacy_managed:
                logger.warning(
                    "legacy %s slot write skipped lease overwrite for %r: explicit %s lease held",
                    kind.value,
                    lanlan_key,
                    existing.kind.value,
                )
                return
            if existing.kind is not kind:
                logger.warning(
                    "legacy %s slot write skipped lease overwrite for %r: active %s lease held",
                    kind.value,
                    lanlan_key,
                    existing.kind.value,
                )
                return
            if (
                existing.payload.get("state") is state
                and not existing._explicit_draining
            ):
                existing.owner_id = owner_id
                existing.phase = phase
                existing.last_refreshed_at = time.monotonic()
                return
            existing.phase = LeasePhase.REVOKED
            hooks.extend(self._pop_hooks_locked(existing))

        lease = TakeoverLease(
            lease_id=uuid.uuid4().hex,
            lanlan_name=lanlan_key,
            kind=kind,
            mode=LeaseMode.EXCLUSIVE,
            priority=TAKEOVER_KIND_PRIORITIES[kind],
            owner_id=owner_id,
            generation=self._next_generation_locked(),
            phase=phase,
            ttl_seconds=None,
            last_refreshed_at=time.monotonic(),
            payload={"state": state},
            _registry=self,
            _legacy_managed=True,
        )
        self._exclusive_leases[lanlan_key] = lease

    def _set_game_state(self, key: tuple[str, str], state: dict) -> None:
        lanlan_key = self._exact_key(key[0] if isinstance(key, tuple) and key else "")
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._game_states[key] = state
            if lanlan_key:
                is_active = isinstance(state, dict) and bool(state.get("game_route_active"))
                is_draining = (
                    isinstance(state, dict)
                    and not is_active
                    and state.get("_takeover_token") is not None
                )
                owner = (
                    str(state.get("session_id") or state.get("game_type") or "")
                    if isinstance(state, dict)
                    else ""
                )
                self._sync_legacy_exclusive_locked(
                    lanlan_key,
                    TakeoverKind.GAME,
                    active=is_active,
                    draining=is_draining,
                    phase=LeasePhase.ACTIVE if is_active else LeasePhase.DRAINING,
                    owner_id=owner,
                    state=state,
                    hooks=hooks,
                )
        _run_release_hooks(hooks)

    def _del_game_state(self, key: tuple[str, str]) -> dict:
        lanlan_key = self._exact_key(key[0] if isinstance(key, tuple) and key else "")
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if key not in self._game_states:
                raise KeyError(key)
            removed = self._game_states.pop(key)
            if lanlan_key:
                self._reconcile_legacy_exclusive_locked(lanlan_key, hooks)
                self._promote_remaining_legacy_exclusive_locked(lanlan_key)
        _run_release_hooks(hooks)
        return removed

    def _clear_game_states(self) -> None:
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._game_states.clear()
            cleared_chars: list[str] = []
            for char_key, lease in list(self._exclusive_leases.items()):
                if lease.kind is TakeoverKind.GAME and lease.is_live:
                    self._exclusive_leases.pop(char_key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    cleared_chars.append(char_key)
            for char_key in cleared_chars:
                self._promote_remaining_legacy_exclusive_locked(char_key)
        _run_release_hooks(hooks)

    def _set_visit_state(self, key: str, state: dict) -> None:
        lanlan_key = self._exact_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._visit_states[lanlan_key] = state
            if lanlan_key:
                is_active = isinstance(state, dict) and bool(state.get("visit_route_active"))
                phase = (
                    LeasePhase.RESERVED
                    if isinstance(state, dict) and state.get("phase") == "pending"
                    else LeasePhase.ACTIVE
                )
                owner = str(state.get("visit_id") or "") if isinstance(state, dict) else ""
                self._sync_legacy_exclusive_locked(
                    lanlan_key,
                    TakeoverKind.VISIT,
                    active=is_active,
                    draining=False,
                    phase=phase,
                    owner_id=owner,
                    state=state,
                    hooks=hooks,
                )
        _run_release_hooks(hooks)

    def _del_visit_state(self, key: str) -> dict:
        lanlan_key = self._exact_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if lanlan_key not in self._visit_states:
                raise KeyError(key)
            removed = self._visit_states.pop(lanlan_key)
            existing = self._exclusive_leases.get(lanlan_key)
            if (
                existing is not None
                and existing.kind is TakeoverKind.VISIT
                and existing._legacy_managed
                and existing.is_live
            ):
                self._exclusive_leases.pop(lanlan_key, None)
                existing.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(existing))
            self._promote_remaining_legacy_exclusive_locked(lanlan_key)
        _run_release_hooks(hooks)
        return removed

    def _clear_visit_states(self) -> None:
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._visit_states.clear()
            cleared_chars: list[str] = []
            for char_key, lease in list(self._exclusive_leases.items()):
                if lease.kind is TakeoverKind.VISIT and lease.is_live:
                    self._exclusive_leases.pop(char_key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    cleared_chars.append(char_key)
            for char_key in cleared_chars:
                self._promote_remaining_legacy_exclusive_locked(char_key)
        _run_release_hooks(hooks)

    def _set_icebreaker_state(self, key: str, state: dict) -> None:
        ice_key = self._icebreaker_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._icebreaker_states[key] = state
            if ice_key:
                is_active = isinstance(state, dict) and bool(state.get("icebreaker_active"))
                owner = str(state.get("session_id") or "") if isinstance(state, dict) else ""
                self._sync_legacy_exclusive_locked(
                    ice_key,
                    TakeoverKind.ICEBREAKER,
                    active=is_active,
                    draining=False,
                    phase=LeasePhase.ACTIVE,
                    owner_id=owner,
                    state=state,
                    hooks=hooks,
                )
        _run_release_hooks(hooks)

    def _del_icebreaker_state(self, key: str) -> dict:
        ice_key = self._icebreaker_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if key not in self._icebreaker_states:
                raise KeyError(key)
            removed = self._icebreaker_states.pop(key)
            if ice_key:
                self._reconcile_legacy_exclusive_locked(ice_key, hooks)
                self._promote_remaining_legacy_exclusive_locked(ice_key)
        _run_release_hooks(hooks)
        return removed

    def _clear_icebreaker_states(self) -> None:
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._icebreaker_states.clear()
            cleared_chars: list[str] = []
            for char_key, lease in list(self._exclusive_leases.items()):
                if lease.kind is TakeoverKind.ICEBREAKER and lease.is_live:
                    self._exclusive_leases.pop(char_key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    cleared_chars.append(char_key)
            for char_key in cleared_chars:
                self._promote_remaining_legacy_exclusive_locked(char_key)
        _run_release_hooks(hooks)

    def touch_icebreaker_lease(
        self,
        lanlan_name: str,
        *,
        state: dict | None = None,
        now: float | None = None,
    ) -> bool:
        """Refresh the active, non-expired ICEBREAKER lease if bound to ``state`` (when given)."""
        ice_key = self._icebreaker_key(lanlan_name)
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        refreshed = False
        with self._lock:
            lease = self._exclusive_leases.get(ice_key)
            if (
                lease is not None
                and lease.kind is TakeoverKind.ICEBREAKER
                and lease.is_live
                and (state is None or lease.payload.get("state") is state)
            ):
                if lease._legacy_managed:
                    self._reconcile_legacy_exclusive_locked(ice_key, hooks)
                    if not self._is_current_holder_locked(lease) or not lease.is_live:
                        self._promote_remaining_legacy_exclusive_locked(ice_key)
                    elif lease.is_active:
                        refreshed = self._refresh_exclusive_lease_locked(lease, current, hooks)
                elif lease.is_active:
                    refreshed = self._refresh_exclusive_lease_locked(lease, current, hooks)
        _run_release_hooks(hooks)
        return refreshed

    # ------------------------------------------------------------------
    # Bulk cleanup / test isolation
    # ------------------------------------------------------------------

    def clear_kind(self, kind: TakeoverKind | str) -> int:
        """Release all leases and legacy slots belonging to ``kind``."""
        resolved = normalize_takeover_kind(kind)
        if resolved is None:
            return 0
        if resolved is TakeoverKind.CHARACTER_MUTATION:
            return self.clear_barriers()
        if resolved is TakeoverKind.THEATER:
            return self.clear_all_theater_activity()

        hooks: list[Callable[[], None]] = []
        released = 0
        with self._lock:
            if resolved is TakeoverKind.GAME:
                self._game_states.clear()
            elif resolved is TakeoverKind.VISIT:
                self._visit_states.clear()
            elif resolved is TakeoverKind.ICEBREAKER:
                self._icebreaker_states.clear()
            cleared_chars: list[str] = []
            for char_key, lease in list(self._exclusive_leases.items()):
                if lease.kind is resolved and lease.is_live:
                    self._exclusive_leases.pop(char_key, None)
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
                    cleared_chars.append(char_key)
                    released += 1
            for char_key in cleared_chars:
                self._promote_remaining_legacy_exclusive_locked(char_key)
        _run_release_hooks(hooks)
        return released

    def reset(self) -> None:
        """Reset every lease domain and legacy backing dict in place."""
        hooks: list[Callable[[], None]] = []
        with self._lock:
            for lease in list(self._barriers.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
            for lease in list(self._legacy_barriers.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
            for lease in list(self._exclusive_leases.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
            for lease in list(self._theater_claim_leases.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
            for lease in list(self._theater_legacy_leases.values()):
                if lease.is_live:
                    lease.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(lease))
            self._barriers.clear()
            self._legacy_barriers.clear()
            self._exclusive_leases.clear()
            self._game_states.clear()
            self._visit_states.clear()
            self._icebreaker_states.clear()
            self._theater_claim_leases.clear()
            self._theater_legacy_leases.clear()
            self._theater_last_activity.clear()
            self._theater_activity_claims.clear()
            self._theater_released_claims.clear()
            self._theater_claim_sessions.clear()
            self._theater_legacy_sessions.clear()
            self._theater_ended_sessions.clear()
            self._theater_released_claim_expiries.clear()
            self._theater_ended_session_expiries.clear()
        _run_release_hooks(hooks)

    # ------------------------------------------------------------------
    # Live bidirectional container views for legacy utils/* modules
    # ------------------------------------------------------------------

    def make_game_states_view(self) -> MutableMapping[tuple[str, str], dict]:
        """Return a live MutableMapping view synced with GAME leases."""
        return _GameRouteStatesView(self)

    def make_visit_states_view(self) -> MutableMapping[str, dict]:
        """Return a live MutableMapping view synced with VISIT leases."""
        return _VisitRouteStatesView(self)

    def make_icebreaker_states_view(self) -> MutableMapping[str, dict]:
        """Return a live MutableMapping view synced with ICEBREAKER leases."""
        return _IcebreakerRouteStatesView(self)

    def make_character_mutation_set_view(self) -> MutableSet[str]:
        """Return a live MutableSet view synced with CHARACTER_MUTATION barriers."""
        return _CharacterMutationSetView(self)


_MISSING = object()


class _GameRouteStatesView(MutableMapping[tuple[str, str], dict]):
    """Live MutableMapping backed by ``TakeoverLeaseRegistry`` GAME state."""

    def __init__(self, registry: TakeoverLeaseRegistry) -> None:
        self._registry = registry

    def __getitem__(self, key: tuple[str, str]) -> dict:
        with self._registry._lock:
            return self._registry._game_states[key]

    def get(self, key: tuple[str, str], default: Any = None) -> Any:
        with self._registry._lock:
            return self._registry._game_states.get(key, default)

    def __setitem__(self, key: tuple[str, str], value: dict) -> None:
        self._registry._set_game_state(key, value)

    def __delitem__(self, key: tuple[str, str]) -> None:
        self._registry._del_game_state(key)

    def pop(self, key: tuple[str, str], default: Any = _MISSING) -> Any:
        try:
            return self._registry._del_game_state(key)
        except KeyError:
            if default is _MISSING:
                raise
            return default

    def __iter__(self) -> Iterator[tuple[str, str]]:
        with self._registry._lock:
            keys = list(self._registry._game_states.keys())
        return iter(keys)

    def __len__(self) -> int:
        with self._registry._lock:
            return len(self._registry._game_states)

    def __contains__(self, key: object) -> bool:
        with self._registry._lock:
            return key in self._registry._game_states

    def clear(self) -> None:
        self._registry._clear_game_states()

    def copy(self) -> dict[tuple[str, str], dict]:
        with self._registry._lock:
            return dict(self._registry._game_states)

    def __repr__(self) -> str:
        return repr(self.copy())


class _VisitRouteStatesView(MutableMapping[str, dict]):
    """Live MutableMapping backed by ``TakeoverLeaseRegistry`` VISIT state."""

    def __init__(self, registry: TakeoverLeaseRegistry) -> None:
        self._registry = registry

    def __getitem__(self, key: str) -> dict:
        with self._registry._lock:
            return self._registry._visit_states[key]

    def get(self, key: str, default: Any = None) -> Any:
        with self._registry._lock:
            return self._registry._visit_states.get(key, default)

    def __setitem__(self, key: str, value: dict) -> None:
        self._registry._set_visit_state(key, value)

    def __delitem__(self, key: str) -> None:
        self._registry._del_visit_state(key)

    def pop(self, key: str, default: Any = _MISSING) -> Any:
        try:
            return self._registry._del_visit_state(key)
        except KeyError:
            if default is _MISSING:
                raise
            return default

    def __iter__(self) -> Iterator[str]:
        with self._registry._lock:
            keys = list(self._registry._visit_states.keys())
        return iter(keys)

    def __len__(self) -> int:
        with self._registry._lock:
            return len(self._registry._visit_states)

    def __contains__(self, key: object) -> bool:
        with self._registry._lock:
            return key in self._registry._visit_states

    def clear(self) -> None:
        self._registry._clear_visit_states()

    def copy(self) -> dict[str, dict]:
        with self._registry._lock:
            return dict(self._registry._visit_states)

    def __repr__(self) -> str:
        return repr(self.copy())


class _IcebreakerRouteStatesView(MutableMapping[str, dict]):
    """Live MutableMapping backed by ``TakeoverLeaseRegistry`` ICEBREAKER state."""

    def __init__(self, registry: TakeoverLeaseRegistry) -> None:
        self._registry = registry

    def __getitem__(self, key: str) -> dict:
        with self._registry._lock:
            return self._registry._icebreaker_states[key]

    def get(self, key: str, default: Any = None) -> Any:
        with self._registry._lock:
            return self._registry._icebreaker_states.get(key, default)

    def __setitem__(self, key: str, value: dict) -> None:
        self._registry._set_icebreaker_state(key, value)

    def __delitem__(self, key: str) -> None:
        self._registry._del_icebreaker_state(key)

    def pop(self, key: str, default: Any = _MISSING) -> Any:
        try:
            return self._registry._del_icebreaker_state(key)
        except KeyError:
            if default is _MISSING:
                raise
            return default

    def __iter__(self) -> Iterator[str]:
        with self._registry._lock:
            keys = list(self._registry._icebreaker_states.keys())
        return iter(keys)

    def __len__(self) -> int:
        with self._registry._lock:
            return len(self._registry._icebreaker_states)

    def __contains__(self, key: object) -> bool:
        with self._registry._lock:
            return key in self._registry._icebreaker_states

    def clear(self) -> None:
        self._registry._clear_icebreaker_states()

    def copy(self) -> dict[str, dict]:
        with self._registry._lock:
            return dict(self._registry._icebreaker_states)

    def __repr__(self) -> str:
        return repr(self.copy())


class _CharacterMutationSetView(MutableSet[str]):
    """Live MutableSet backed by legacy name-scoped CHARACTER_MUTATION barriers."""

    def __init__(self, registry: TakeoverLeaseRegistry) -> None:
        self._registry = registry

    @classmethod
    def _from_iterable(cls, it: Any) -> set[str]:
        return set(it)

    def __contains__(self, value: object) -> bool:
        if not isinstance(value, str):
            return False
        return self._registry.has_barrier(value, legacy_only=True)

    def __iter__(self) -> Iterator[str]:
        return iter(self._registry.barrier_names(legacy_only=True))

    def __len__(self) -> int:
        return len(self._registry.barrier_names(legacy_only=True))

    def add(self, value: str) -> None:
        self._registry.begin_character_mutation(value)

    def discard(self, value: str) -> None:
        self._registry.end_character_mutation(value)

    def update(self, *others: Any) -> None:
        names: list[str] = []
        for other in others:
            for item in other:
                if item:
                    names.append(str(item))
        if names:
            self._registry.begin_character_mutation(*names)

    def difference_update(self, *others: Any) -> None:
        names: list[str] = []
        for other in others:
            for item in other:
                if item:
                    names.append(str(item))
        if names:
            self._registry.end_character_mutation(*names)

    def clear(self) -> None:
        self._registry.clear_barriers(legacy_only=True)

    def copy(self) -> set[str]:
        return set(self._registry.barrier_names(legacy_only=True))

    def __repr__(self) -> str:
        return repr(self.copy())


_DEFAULT_REGISTRY = TakeoverLeaseRegistry()


def get_takeover_lease_registry() -> TakeoverLeaseRegistry:
    """Return the process-wide ``TakeoverLeaseRegistry`` singleton."""
    return _DEFAULT_REGISTRY


__all__ = [
    "THEATER_ACTIVITY_TTL_SECONDS",
    "TAKEOVER_KIND_MODES",
    "TAKEOVER_KIND_PRIORITIES",
    "LeaseMode",
    "LeasePhase",
    "TakeoverConflictError",
    "TakeoverKind",
    "TakeoverLease",
    "TakeoverLeaseRegistry",
    "get_takeover_lease_registry",
    "normalize_takeover_kind",
]
