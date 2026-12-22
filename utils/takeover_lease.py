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
  cleanup hooks. ``ICEBREAKER`` defaults to ``ICEBREAKER_IDLE_TTL_SECONDS``
  (refreshed on every active onboarding turn via ``last_activity``) so crashed
  or abandoned tabs self-heal without permanently locking the character or
  leaking a ``TakeoverToken`` (callers may still opt out with explicit
  ``ttl_seconds=None``).
- ``THEATER`` (``SHARED_TTL``, priority 60): multi-window TTL-bounded claims
  with release tombstones, decoupled rename lineages, generation fences, and
  session-end lifecycle fences, coexisting with ``EXCLUSIVE`` routes as in
  production.

Design invariants:
- Strictly synchronous: ``TakeoverLeaseRegistry`` never awaits while holding
  its internal ``threading.Lock`` and never imports L2+ packages.
- Isolated release hooks: ``_on_release_hooks`` are always popped under the
  lock and executed after the lock is released, each wrapped in ``try/except``.
- Decoupled handle-scoped theater rename lineage vs. replay tombstones: 5x-TTL
  replay tombstones (``_theater_released_claims`` /
  ``_theater_released_char_claims``) only guard against delayed response replays
  and expire on their own schedule. Each ``(origin_char, claim_id)`` stores a
  list of handle-scoped ``_TheaterClaimLineage`` entries in
  ``_theater_claim_lineages`` anchored to the tracked successor lease / live
  claim so long-lived renamed successors keep their generation fences intact
  even after the retired name's replay tombstone expires, reusing a retired name
  under the same claim (``Lan -> Lan2``, then ``Mika -> Lan``) or re-acquiring a
  fresh handle after rename-back never clobbers unrelated handle lineages, and
  per-character rename-back tombstones lift by confirmed lineage ownership
  without being blocked by unrelated live companion characters.
- Upfront finite non-negative TTL validation: ``acquire()`` and
  ``activate_icebreaker_route()`` validate explicit ``ttl_seconds`` (rejecting
  ``bool``, ``NaN``, ``inf``, and negative values with ``ValueError`` before
  mutating any existing live lease, while preserving ``ttl_seconds=0.0``).
- Slot-scoped rename pre-flush and non-shortening compat migration: renaming a
  character only pre-flushes target slots that will actually be written, and
  never shortens the validity of an existing unexpired compat-view timestamp
  on the target slot with a shorter-TTL source lease.
- Bidirectional legacy sync: legacy private containers exposed by
  ``utils/game_route_state.py``, ``utils/visit_route_state.py``,
  ``utils/icebreaker_route_state.py``, ``utils/external_route_registry.py``,
  and ``utils/theater_activity.py`` read from and write directly through the
  same underlying registry state so test fixtures and callers never drift.
"""
from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, MutableMapping, MutableSet
from dataclasses import dataclass, field
from enum import Enum
import math
import threading
import time
from typing import Any, Callable, Optional
import uuid

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__)

THEATER_ACTIVITY_TTL_SECONDS = 120.0
# New-user icebreaker has no periodic frontend heartbeat (only interactive
# turns via /route/start, /speak, /choice, /context, /free-text/interpret).
# A 30-minute idle TTL gives slow readers generous headroom while guaranteeing
# crashed/abandoned tabs lazily release the exclusive slot and any bound
# TakeoverToken instead of locking the character indefinitely.
ICEBREAKER_IDLE_TTL_SECONDS = 1800.0
_DEFAULT_TTL: Any = object()


def _validate_optional_ttl_seconds(
    ttl_seconds: Any,
    *,
    allow_none: bool = True,
) -> float | None:
    """Validate an explicit TTL duration (finite non-negative float; rejects bool/NaN/inf/<0)."""
    if ttl_seconds is None:
        if allow_none:
            return None
        raise ValueError("ttl_seconds must be a finite non-negative float, got None")
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
        raise ValueError(
            f"ttl_seconds must be a finite non-negative float or None, got {ttl_seconds!r}"
        )
    try:
        val = float(ttl_seconds)
    except OverflowError as exc:
        raise ValueError(
            f"ttl_seconds must be a finite non-negative float or None, got {ttl_seconds!r}"
        ) from exc
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(
            f"ttl_seconds must be a finite non-negative float or None, got {ttl_seconds!r}"
        )
    return val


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
        character_name: str,
        requested_kind: TakeoverKind,
        blocking_kind: TakeoverKind | None = None,
        blocking_owner_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.lanlan_name = character_name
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
    _isolated: bool = field(default=False, repr=False)
    _migrated_from_ids: frozenset[str] = field(default_factory=frozenset, repr=False)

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

    def activate(self, *, now: float | None = None) -> bool:
        """Transition this lease from RESERVED to ACTIVE if not expired."""
        if self._registry is None:
            if self.phase is not LeasePhase.RESERVED:
                return False
            current = time.monotonic() if now is None else now
            if self.ttl_seconds is not None and current - self.last_refreshed_at >= self.ttl_seconds:
                self.phase = LeasePhase.EXPIRED
                hooks = list(self._on_release_hooks)
                self._on_release_hooks.clear()
                _run_release_hooks(hooks)
                return False
            self.phase = LeasePhase.ACTIVE
            return True
        return self._registry.activate(self, now=now)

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

    def release(self, *, now: float | None = None, scope: str = "claim") -> bool:
        """Release this lease if it is still the current holder."""
        if scope not in ("claim", "character"):
            raise ValueError(f"unsupported release scope: {scope!r}")
        if self._registry is None:
            if not self.is_live:
                return False
            self.phase = LeasePhase.RELEASED
            hooks = list(self._on_release_hooks)
            self._on_release_hooks.clear()
            _run_release_hooks(hooks)
            return True
        return self._registry.release(self, now=now, scope=scope)

    def __enter__(self) -> "TakeoverLease":
        return self

    def __exit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()

    async def __aenter__(self) -> "TakeoverLease":
        return self

    async def __aexit__(self, _exc_type: Any, _exc: Any, _tb: Any) -> None:
        self.release()


@dataclass
class _TheaterClaimLineage:
    """Decoupled rename lineage linking a retired ``(char_key, claim_id)`` to its current character."""

    current_char: str
    source_lease_id: str | None = None
    source_generation: int | None = None
    successor_lease: TakeoverLease | None = None
    origin_expired: bool = False
    tombstone_token: int | None = None


class TakeoverLeaseRegistry:
    """Strictly synchronous, thread-safe registry for character takeover leases."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._generation = 0
        self._reset_min_generation = 0
        self._tombstone_token_seq = 0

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
        self._theater_released_char_claims: dict[tuple[str, str], float] = {}
        # Monotonic token per recorded per-character replay tombstone so rename
        # lineages can only lift or stay anchored to the exact tombstone they
        # originated, never a newer tombstone written after name reuse.
        self._theater_released_char_claim_tokens: dict[tuple[str, str], int] = {}
        # Decoupled handle-scoped rename lineage table (anchored to successor
        # lease / live claim, never dropped solely because a 5x-TTL replay
        # tombstone expired or because another character reused origin_char).
        self._theater_claim_lineages: dict[tuple[str, str], list[_TheaterClaimLineage]] = {}
        # Synchronized projection {pair: most recent non-self current_char} for compat inspection.
        self._theater_rename_retired_char_claims: dict[tuple[str, str], str] = {}
        self._theater_legacy_rename_targets: dict[str, tuple[str, int | None, float]] = {}
        self._theater_claim_sessions: dict[str, tuple[str, str, int]] = {}
        self._theater_lease_sessions: dict[tuple[str, str], tuple[str, str, int]] = {}
        self._theater_legacy_sessions: dict[str, tuple[str, str, int]] = {}
        self._theater_ended_sessions: dict[tuple[str, str], tuple[int, float]] = {}
        self._theater_released_claim_expiries: dict[str, float] = {}
        self._theater_released_char_claim_expiries: dict[tuple[str, str], float] = {}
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
    def _theater_key(character_name: Any) -> str:
        return str(character_name or "").strip()

    @staticmethod
    def _icebreaker_key(character_name: Any) -> str:
        return str(character_name or "").strip()

    @staticmethod
    def _exact_key(character_name: Any) -> str:
        return str(character_name or "")

    @staticmethod
    def _resolve_icebreaker_state_ttl_locked(state: dict | None) -> float | None:
        if isinstance(state, dict) and "_idle_ttl_seconds" in state:
            raw = state["_idle_ttl_seconds"]
            if raw is None:
                return None
            if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                return ICEBREAKER_IDLE_TTL_SECONDS
            try:
                val = float(raw)
            except OverflowError:
                return ICEBREAKER_IDLE_TTL_SECONDS
            if not math.isfinite(val) or val < 0.0:
                return ICEBREAKER_IDLE_TTL_SECONDS
            return val
        return ICEBREAKER_IDLE_TTL_SECONDS

    @staticmethod
    def _resolve_icebreaker_state_activity_monotonic_locked(
        state: dict | None,
        default_monotonic: float,
    ) -> float:
        if isinstance(state, dict):
            raw_mono = state.get("_last_activity_monotonic")
            if isinstance(raw_mono, (int, float)) and not isinstance(raw_mono, bool):
                try:
                    val = float(raw_mono)
                except OverflowError:
                    return default_monotonic
                if math.isfinite(val):
                    return val
        return default_monotonic

    def _is_icebreaker_state_expired_locked(self, state: dict, current: float) -> bool:
        ttl = self._resolve_icebreaker_state_ttl_locked(state)
        if ttl is None:
            return False
        raw_mono = state.get("_last_activity_monotonic")
        if not isinstance(raw_mono, (int, float)) or isinstance(raw_mono, bool):
            return False
        try:
            val = float(raw_mono)
        except OverflowError:
            return False
        if not math.isfinite(val):
            return False
        return (current - val) >= ttl

    def _is_expired_locked(self, lease: TakeoverLease, current: float) -> bool:
        if lease.ttl_seconds is None or not lease.is_live:
            return False
        return (current - lease.last_refreshed_at) >= lease.ttl_seconds

    def _clear_legacy_slots_for_lease_locked(self, lease: TakeoverLease) -> None:
        """Invalidate only the legacy slot owned by ``lease``.

        Explicit (non-legacy) leases without a bound route-state dict leave
        legacy slots untouched. When an explicit GAME, VISIT, or ICEBREAKER
        lease binds a live route-state dict in ``payload['state']``, clean up
        only that exact dict so abnormal termination never re-promotes it as a
        zombie legacy lease. For a legacy-managed GAME state still holding
        ``_takeover_token``, deactivate ``game_route_active`` in place without
        popping the dict so game_router's exit or sweep path can still release
        the session takeover token.
        """
        bound_state = lease.payload.get("state")
        if not isinstance(bound_state, dict):
            return
        key = lease.lanlan_name
        if not lease._legacy_managed:
            if lease.kind is TakeoverKind.GAME:
                if any(
                    slot_key[0] == key and state is bound_state
                    for slot_key, state in self._game_states.items()
                ):
                    bound_state["game_route_active"] = False
            elif lease.kind is TakeoverKind.VISIT:
                if self._visit_states.get(key) is bound_state:
                    bound_state["visit_route_active"] = False
                    self._visit_states.pop(key, None)
            elif lease.kind is TakeoverKind.ICEBREAKER:
                ice_key = self._icebreaker_key(key)
                matched_keys = [
                    slot_key
                    for slot_key, state in self._icebreaker_states.items()
                    if self._icebreaker_key(slot_key) == ice_key and state is bound_state
                ]
                if matched_keys:
                    bound_state["icebreaker_active"] = False
                    for slot_key in matched_keys:
                        self._icebreaker_states.pop(slot_key, None)
            return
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
            slot_character == lease.lanlan_name and state is bound_state
            for (slot_character, _game), state in self._game_states.items()
        )

    def _promote_remaining_legacy_exclusive_locked(
        self,
        key: str,
        *,
        exclude_state: dict | None = None,
        current: float | None = None,
    ) -> TakeoverLease | None:
        """If ``key`` holds no live EXCLUSIVE lease, promote any remaining active legacy slot."""
        existing = self._exclusive_leases.get(key)
        if existing is not None and existing.is_live:
            return existing
        now_mono = time.monotonic() if current is None else current

        # 1. Active or draining GAME slot.
        matching_games = [
            state for (slot_character, _game), state in self._game_states.items()
            if slot_character == key
            and isinstance(state, dict)
            and state is not exclude_state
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
                last_refreshed_at=now_mono,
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
                last_refreshed_at=now_mono,
                payload={"state": draining_game},
                _registry=self,
                _legacy_managed=True,
            )
            self._exclusive_leases[key] = lease
            return lease

        # 2. Active VISIT slot.
        visit_state = self._visit_states.get(key)
        if (
            isinstance(visit_state, dict)
            and visit_state is not exclude_state
            and visit_state.get("visit_route_active")
        ):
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
                last_refreshed_at=now_mono,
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
            active_ice: dict | None = None
            for slot_key, st in list(self._icebreaker_states.items()):
                if (
                    self._icebreaker_key(slot_key) != ice_key
                    or not isinstance(st, dict)
                    or st is exclude_state
                    or not st.get("icebreaker_active")
                ):
                    continue
                if self._is_icebreaker_state_expired_locked(st, now_mono):
                    st["icebreaker_active"] = False
                    self._icebreaker_states.pop(slot_key, None)
                    continue
                active_ice = st
                break
            if active_ice is not None:
                ice_ttl = self._resolve_icebreaker_state_ttl_locked(active_ice)
                ice_refreshed_at = self._resolve_icebreaker_state_activity_monotonic_locked(
                    active_ice, now_mono
                )
                active_ice.setdefault("_last_activity_monotonic", ice_refreshed_at)
                lease = TakeoverLease(
                    lease_id=uuid.uuid4().hex,
                    lanlan_name=ice_key,
                    kind=TakeoverKind.ICEBREAKER,
                    mode=LeaseMode.EXCLUSIVE,
                    priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.ICEBREAKER],
                    owner_id=str(active_ice.get("session_id") or ""),
                    generation=self._next_generation_locked(),
                    phase=LeasePhase.ACTIVE,
                    ttl_seconds=ice_ttl,
                    last_refreshed_at=ice_refreshed_at,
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
                state for (slot_character, _game), state in self._game_states.items()
                if slot_character == key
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
            self._promote_remaining_legacy_exclusive_locked(key, current=current)
            return 0
        if self._is_expired_locked(lease, current):
            self._exclusive_leases.pop(key, None)
            lease.phase = LeasePhase.EXPIRED
            self._clear_legacy_slots_for_lease_locked(lease)
            hooks.extend(self._pop_hooks_locked(lease))
            bound = lease.payload.get("state")
            self._promote_remaining_legacy_exclusive_locked(
                key,
                exclude_state=bound if isinstance(bound, dict) else None,
                current=current,
            )
            return 1
        return 0

    def _evict_expired_icebreaker_for_key_locked(
        self,
        key: str,
        current: float,
        hooks: list[Callable[[], None]],
    ) -> int:
        ice_key = self._icebreaker_key(key)
        if not ice_key:
            return 0
        evicted = 0
        lease = self._exclusive_leases.get(ice_key)
        if lease is not None and lease.kind is TakeoverKind.ICEBREAKER and lease.is_live:
            if lease._legacy_managed:
                self._reconcile_legacy_exclusive_locked(ice_key, hooks)
                lease = self._exclusive_leases.get(ice_key)
            if (
                lease is not None
                and lease.kind is TakeoverKind.ICEBREAKER
                and lease.is_live
                and self._is_expired_locked(lease, current)
            ):
                self._exclusive_leases.pop(ice_key, None)
                lease.phase = LeasePhase.EXPIRED
                self._clear_legacy_slots_for_lease_locked(lease)
                hooks.extend(self._pop_hooks_locked(lease))
                bound = lease.payload.get("state")
                self._promote_remaining_legacy_exclusive_locked(
                    ice_key,
                    exclude_state=bound if isinstance(bound, dict) else None,
                    current=current,
                )
                evicted += 1
        live_lease = self._exclusive_leases.get(ice_key)
        live_bound = (
            live_lease.payload.get("state")
            if live_lease is not None
            and live_lease.kind is TakeoverKind.ICEBREAKER
            and live_lease.is_live
            else None
        )
        for slot_key, st in list(self._icebreaker_states.items()):
            if self._icebreaker_key(slot_key) != ice_key or not isinstance(st, dict):
                continue
            if st is live_bound:
                continue
            if st.get("icebreaker_active") and self._is_icebreaker_state_expired_locked(st, current):
                st["icebreaker_active"] = False
                self._icebreaker_states.pop(slot_key, None)
                evicted += 1
        return evicted

    def _evict_expired_icebreaker_for_key(
        self,
        key: str,
        *,
        now: float | None = None,
    ) -> int:
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        with self._lock:
            evicted = self._evict_expired_icebreaker_for_key_locked(key, current, hooks)
        _run_release_hooks(hooks)
        return evicted

    def _evict_all_expired_icebreakers(self, *, now: float | None = None) -> int:
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        evicted = 0
        with self._lock:
            candidate_keys: set[str] = {
                self._icebreaker_key(slot_key)
                for slot_key in self._icebreaker_states
                if self._icebreaker_key(slot_key)
            }
            for char_key, lease in list(self._exclusive_leases.items()):
                if lease.kind is TakeoverKind.ICEBREAKER and lease.is_live:
                    candidate_keys.add(char_key)
            for ice_key in candidate_keys:
                evicted += self._evict_expired_icebreaker_for_key_locked(ice_key, current, hooks)
        _run_release_hooks(hooks)
        return evicted

    def get_icebreaker_state(
        self,
        character_name: str,
        *,
        now: float | None = None,
    ) -> dict | None:
        """Return the live, non-expired icebreaker route state dict for ``character_name``, or ``None``."""
        ice_key = self._icebreaker_key(character_name)
        if not ice_key:
            return None
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        state: dict | None = None
        with self._lock:
            self._evict_expired_icebreaker_for_key_locked(ice_key, current, hooks)
            candidate = self._icebreaker_states.get(ice_key)
            if isinstance(candidate, dict) and candidate.get("icebreaker_active"):
                state = candidate
        _run_release_hooks(hooks)
        return state

    def _sync_claim_lineage_compat_locked(self, pair: tuple[str, str]) -> None:
        entries = self._theater_claim_lineages.get(pair)
        if not entries:
            self._theater_claim_lineages.pop(pair, None)
            self._theater_rename_retired_char_claims.pop(pair, None)
            return
        origin_char = pair[0]
        projected: str | None = None
        for entry in reversed(entries):
            if entry.current_char and entry.current_char != origin_char:
                projected = entry.current_char
                break
        if projected is not None:
            self._theater_rename_retired_char_claims[pair] = projected
        else:
            self._theater_rename_retired_char_claims.pop(pair, None)

    def _add_claim_lineage_locked(
        self,
        pair: tuple[str, str],
        lineage: _TheaterClaimLineage,
    ) -> None:
        entries = self._theater_claim_lineages.setdefault(pair, [])
        if lineage.source_lease_id is not None:
            entries[:] = [
                entry for entry in entries if entry.source_lease_id != lineage.source_lease_id
            ]
        elif lineage.origin_expired:
            entries[:] = [
                entry
                for entry in entries
                if not (entry.origin_expired and entry.current_char == lineage.current_char)
            ]
        entries.append(lineage)
        self._sync_claim_lineage_compat_locked(pair)

    def _remove_claim_lineages_locked(
        self,
        pair: tuple[str, str],
        predicate: Callable[[_TheaterClaimLineage], bool] | None = None,
    ) -> None:
        if predicate is None:
            self._theater_claim_lineages.pop(pair, None)
            self._theater_rename_retired_char_claims.pop(pair, None)
            return
        entries = self._theater_claim_lineages.get(pair)
        if not entries:
            return
        kept = [entry for entry in entries if not predicate(entry)]
        if kept:
            self._theater_claim_lineages[pair] = kept
        else:
            self._theater_claim_lineages.pop(pair, None)
        self._sync_claim_lineage_compat_locked(pair)

    def _clear_claim_lineages_locked(self) -> None:
        self._theater_claim_lineages.clear()
        self._theater_rename_retired_char_claims.clear()

    def _has_live_theater_char_claim_at_locked(
        self,
        char_key: str,
        claim_id: str,
        current: float,
        ttl_seconds: float,
    ) -> bool:
        lease = self._theater_claim_leases.get((char_key, claim_id))
        if lease is not None:
            if not lease.is_live:
                return False
            claims = self._theater_activity_claims.get(char_key)
            stamp = (
                claims.get(claim_id, lease.last_refreshed_at)
                if claims is not None
                else lease.last_refreshed_at
            )
            eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
            return (current - stamp) < eff_ttl
        claims = self._theater_activity_claims.get(char_key)
        if claims is not None and claim_id in claims:
            return (current - claims[claim_id]) < ttl_seconds
        return False

    def _lineage_owns_tombstone_locked(
        self,
        pair: tuple[str, str],
        lineage: _TheaterClaimLineage,
    ) -> bool:
        return (
            pair in self._theater_released_char_claims
            and lineage.tombstone_token is not None
            and self._theater_released_char_claim_tokens.get(pair) == lineage.tombstone_token
        )

    def _prune_theater_claim_lineages_locked(
        self,
        current: float,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> None:
        """Prune rename lineages only when neither their successor nor own replay tombstone remains live."""
        for pair in list(self._theater_claim_lineages.keys()):
            _origin_char, claim_id = pair
            if claim_id in self._theater_released_claims:
                self._remove_claim_lineages_locked(pair)
                continue
            entries = self._theater_claim_lineages.get(pair)
            if not entries:
                self._remove_claim_lineages_locked(pair)
                continue
            kept: list[_TheaterClaimLineage] = []
            seen_expired_targets: set[str] = set()
            for lineage in entries:
                owns_tombstone = self._lineage_owns_tombstone_locked(pair, lineage)
                if lineage.origin_expired:
                    if owns_tombstone and lineage.current_char not in seen_expired_targets:
                        seen_expired_targets.add(lineage.current_char)
                        kept.append(lineage)
                    continue
                if self._has_live_theater_char_claim_at_locked(
                    lineage.current_char, claim_id, current, ttl_seconds
                ):
                    kept.append(lineage)
                    continue
                # Successor on current_char has expired or ended. Keep an
                # expired-origin stub only while this lineage's own replay
                # tombstone still exists (supporting A -> B (expires) -> A
                # rename-back lifting without ever lifting a reused-name peer's
                # newer tombstone).
                if owns_tombstone and lineage.current_char not in seen_expired_targets:
                    lineage.origin_expired = True
                    lineage.successor_lease = None
                    seen_expired_targets.add(lineage.current_char)
                    kept.append(lineage)
            if kept:
                self._theater_claim_lineages[pair] = kept
            else:
                self._theater_claim_lineages.pop(pair, None)
            self._sync_claim_lineage_compat_locked(pair)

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
        for pair in [p for p in self._theater_claim_lineages if p[1] == claim_id]:
            self._remove_claim_lineages_locked(pair)

    def _record_released_char_claim_locked(
        self,
        char_key: str,
        claim_id: str,
        current: float,
        ttl_seconds: float,
        *,
        rename_lineage: _TheaterClaimLineage | None = None,
        released_active: bool = True,
    ) -> None:
        if not char_key or not claim_id:
            return
        pair = (char_key, claim_id)
        existing_token = (
            self._theater_released_char_claim_tokens.get(pair)
            if pair in self._theater_released_char_claims
            else None
        )
        should_rotate = (
            existing_token is None or released_active or rename_lineage is not None
        )
        if should_rotate:
            self._tombstone_token_seq += 1
            tombstone_token = self._tombstone_token_seq
            self._theater_released_char_claim_tokens[pair] = tombstone_token
        else:
            tombstone_token = existing_token
        self._theater_released_char_claims[pair] = current
        new_expiry = current + ttl_seconds * 5
        prev_expiry = self._theater_released_char_claim_expiries.get(pair)
        self._theater_released_char_claim_expiries[pair] = (
            max(prev_expiry, new_expiry) if prev_expiry is not None else new_expiry
        )
        if should_rotate:
            # Drop any expired-origin stubs anchored to a superseded tombstone on pair.
            self._remove_claim_lineages_locked(pair, lambda entry: entry.origin_expired)
        if rename_lineage is not None:
            rename_lineage.tombstone_token = tombstone_token
            self._add_claim_lineage_locked(pair, rename_lineage)
        else:
            # Only remove lineages currently pointing at char_key (including any
            # self-loop on (char_key, claim_id)); preserve lineages on
            # (char_key, claim_id) pointing at another still-live character when
            # char_key was later reused by a companion.
            for retired_pair in list(self._theater_claim_lineages.keys()):
                if retired_pair[1] == claim_id:
                    self._remove_claim_lineages_locked(
                        retired_pair,
                        lambda entry, target=char_key: entry.current_char == target,
                    )

    def _is_claim_released_locked(self, char_key: str, claim_id: str) -> bool:
        if not claim_id:
            return False
        return claim_id in self._theater_released_claims or (
            bool(char_key) and (char_key, claim_id) in self._theater_released_char_claims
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
        for pair, stamp in list(self._theater_released_char_claims.items()):
            expires_at = self._theater_released_char_claim_expiries.get(pair)
            expired = (
                current >= expires_at
                if expires_at is not None
                else (current - stamp) >= retention
            )
            if expired:
                self._theater_released_char_claims.pop(pair, None)
                self._theater_released_char_claim_expiries.pop(pair, None)
                self._theater_released_char_claim_tokens.pop(pair, None)
        for pair in list(self._theater_released_char_claim_expiries.keys()):
            if pair not in self._theater_released_char_claims:
                self._theater_released_char_claim_expiries.pop(pair, None)
        for pair in list(self._theater_released_char_claim_tokens.keys()):
            if pair not in self._theater_released_char_claims:
                self._theater_released_char_claim_tokens.pop(pair, None)
        # Rename lineage lifetime is anchored to the successor lease / live claim
        # rather than the 5x-TTL replay tombstone window.
        self._prune_theater_claim_lineages_locked(current, ttl_seconds)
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
        self._prune_legacy_rename_targets_locked(current, ttl_seconds)

    def _drop_legacy_rename_targets_for_locked(self, char_key: str) -> None:
        if not char_key:
            return
        self._theater_legacy_rename_targets.pop(char_key, None)
        for old_key, (target_key, _gen, _stamp) in list(self._theater_legacy_rename_targets.items()):
            if target_key == char_key:
                self._theater_legacy_rename_targets.pop(old_key, None)

    def _legacy_rename_target_matches_locked(
        self,
        target_key: str,
        expected_gen: int | None,
        expected_stamp: float,
        current: float,
        ttl_seconds: float,
    ) -> bool:
        target_lease = self._theater_legacy_leases.get(target_key)
        target_stamp = self._theater_last_activity.get(target_key)
        if expected_gen is not None:
            if (
                target_lease is None
                or not target_lease.is_live
                or target_lease.generation != expected_gen
                or target_lease.last_refreshed_at != expected_stamp
            ):
                return False
            if target_stamp is not None and target_stamp != expected_stamp:
                return False
            eff_ttl = target_lease.ttl_seconds if target_lease.ttl_seconds is not None else ttl_seconds
            return (current - expected_stamp) < eff_ttl
        if target_lease is not None and target_lease.is_live:
            return False
        if target_stamp is None or target_stamp != expected_stamp:
            return False
        return (current - expected_stamp) < ttl_seconds

    def _prune_legacy_rename_targets_locked(
        self,
        current: float,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> None:
        for old_key, (target_key, expected_gen, expected_stamp) in list(
            self._theater_legacy_rename_targets.items()
        ):
            if not self._legacy_rename_target_matches_locked(
                target_key, expected_gen, expected_stamp, current, ttl_seconds
            ):
                self._theater_legacy_rename_targets.pop(old_key, None)

    def _sync_claim_session_locked(
        self,
        claim_id: str,
        *,
        cleared_explicitly: bool = False,
    ) -> None:
        """Keep legacy per-claim session map aligned with per-(character, claim) scopes."""
        live_scopes: list[tuple[str, str, int]] = []
        for (char_key, cid), scope in list(self._theater_lease_sessions.items()):
            if cid != claim_id:
                continue
            claims = self._theater_activity_claims.get(char_key)
            if claims is None or cid not in claims:
                self._theater_lease_sessions.pop((char_key, cid), None)
                continue
            live_scopes.append(scope)
        if live_scopes:
            current_scope = self._theater_claim_sessions.get(claim_id)
            if current_scope not in live_scopes:
                self._theater_claim_sessions[claim_id] = live_scopes[-1]
            return
        has_untracked_legacy = any(
            claim_id in claims and (char_key, claim_id) not in self._theater_claim_leases
            for char_key, claims in self._theater_activity_claims.items()
        )
        if cleared_explicitly or not has_untracked_legacy:
            self._theater_claim_sessions.pop(claim_id, None)

    def _theater_pair_session_scope_locked(
        self,
        char_key: str,
        claim_id: str,
    ) -> Optional[tuple[str, str, int]]:
        """Return the session scope bound to ``(char_key, claim_id)``.

        Tracked handles in ``_theater_claim_leases`` record their binding
        authoritatively in ``_theater_lease_sessions`` (``None`` means
        unbound and must never inherit a peer character's claim-level scope).
        Only legacy dict-only entries without a tracked handle fall back to
        ``_theater_claim_sessions``.
        """
        owned = self._theater_lease_sessions.get((char_key, claim_id))
        if owned is not None:
            return owned
        if (char_key, claim_id) in self._theater_claim_leases:
            return None
        claims = self._theater_activity_claims.get(char_key)
        if claims is None or claim_id not in claims:
            return None
        return self._theater_claim_sessions.get(claim_id)

    def _set_claim_lease_session_locked(
        self,
        char_key: str,
        claim_id: str,
        session_scope: Optional[tuple[str, str, int]],
    ) -> None:
        if session_scope is not None and session_scope[1]:
            self._theater_lease_sessions[(char_key, claim_id)] = session_scope
            self._theater_claim_sessions[claim_id] = session_scope
        else:
            self._theater_lease_sessions.pop((char_key, claim_id), None)
            self._sync_claim_session_locked(claim_id, cleared_explicitly=True)

    def _drop_claim_session_if_unreferenced_locked(self, claim_id: str) -> None:
        self._sync_claim_session_locked(claim_id)

    def _has_live_theater_claim_locked(self, claim_id: str) -> bool:
        if any(
            cid == claim_id and lease.is_live
            for (_char_key, cid), lease in self._theater_claim_leases.items()
        ):
            return True
        return any(claim_id in claims for claims in self._theater_activity_claims.values())

    def _evict_expired_theater_claim_locked(
        self,
        claim_id: str,
        current: float,
        ttl_seconds: float,
        hooks: list[Callable[[], None]],
    ) -> int:
        """Evict any overdue theater leases/entries for ``claim_id`` across all characters."""
        if not claim_id:
            return 0
        evicted = 0
        for lease_key, lease in list(self._theater_claim_leases.items()):
            char_key, cid = lease_key
            if cid != claim_id:
                continue
            if not lease.is_live:
                self._theater_claim_leases.pop(lease_key, None)
                self._theater_lease_sessions.pop(lease_key, None)
                continue
            claims = self._theater_activity_claims.get(char_key)
            stamp = (
                claims.get(cid, lease.last_refreshed_at)
                if claims is not None
                else lease.last_refreshed_at
            )
            eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
            if current - stamp >= eff_ttl:
                self._theater_claim_leases.pop(lease_key, None)
                self._theater_lease_sessions.pop(lease_key, None)
                if claims is not None:
                    claims.pop(cid, None)
                    if not claims:
                        self._theater_activity_claims.pop(char_key, None)
                lease.phase = LeasePhase.EXPIRED
                hooks.extend(self._pop_hooks_locked(lease))
                evicted += 1
        for char_key, claims in list(self._theater_activity_claims.items()):
            stamp = claims.get(claim_id)
            if stamp is None:
                continue
            if (char_key, claim_id) in self._theater_claim_leases:
                continue
            if current - stamp >= ttl_seconds:
                claims.pop(claim_id, None)
                self._theater_lease_sessions.pop((char_key, claim_id), None)
                if not claims:
                    self._theater_activity_claims.pop(char_key, None)
                evicted += 1
        return evicted

    def _claim_tombstone_ttl_locked(
        self,
        claim_id: str,
        fallback_ttl: float,
        *,
        character_name: str | None = None,
        include_isolated: bool = True,
    ) -> float:
        best = fallback_ttl
        for (char_key, cid), lease in self._theater_claim_leases.items():
            if cid != claim_id:
                continue
            if character_name is not None and char_key != character_name:
                continue
            if not include_isolated and lease._isolated:
                continue
            if lease.ttl_seconds is not None and lease.ttl_seconds > best:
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
                    self._theater_lease_sessions.pop((key, claim_id), None)
                    evicted_claims.append(claim_id)
                    evicted += 1
                    if lease is not None and lease.is_live:
                        self._theater_claim_leases.pop((key, claim_id), None)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
            if not claims:
                self._theater_activity_claims.pop(key, None)
        if evicted_claims:
            for claim_id in evicted_claims:
                self._sync_claim_session_locked(claim_id)

        remaining_claims = self._theater_activity_claims.get(key)
        for lease_key, lease in list(self._theater_claim_leases.items()):
            char_key, claim_id = lease_key
            if char_key != key:
                continue
            if not lease.is_live:
                self._theater_claim_leases.pop(lease_key, None)
                self._theater_lease_sessions.pop(lease_key, None)
                continue
            if remaining_claims is not None and claim_id in remaining_claims:
                continue
            eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
            if current - lease.last_refreshed_at >= eff_ttl:
                self._theater_claim_leases.pop(lease_key, None)
                self._theater_lease_sessions.pop(lease_key, None)
                lease.phase = LeasePhase.EXPIRED
                hooks.extend(self._pop_hooks_locked(lease))
                self._sync_claim_session_locked(claim_id)
                evicted += 1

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
                self._drop_legacy_rename_targets_for_locked(key)
                evicted += 1
                if legacy_lease is not None and legacy_lease.is_live:
                    self._theater_legacy_leases.pop(key, None)
                    legacy_lease.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(legacy_lease))
        elif key:
            legacy_lease = self._theater_legacy_leases.get(key)
            if legacy_lease is not None:
                if not legacy_lease.is_live:
                    self._theater_legacy_leases.pop(key, None)
                    self._theater_legacy_sessions.pop(key, None)
                else:
                    eff_ttl = (
                        legacy_lease.ttl_seconds
                        if legacy_lease.ttl_seconds is not None
                        else ttl_seconds
                    )
                    if current - legacy_lease.last_refreshed_at >= eff_ttl:
                        self._theater_legacy_leases.pop(key, None)
                        self._theater_legacy_sessions.pop(key, None)
                        self._drop_legacy_rename_targets_for_locked(key)
                        legacy_lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(legacy_lease))
                        evicted += 1
        return evicted

    def _terminate_theater_claim_locked(
        self,
        claim_id: str,
        phase: LeasePhase,
        hooks: list[Callable[[], None]],
        *,
        character_name: str | None = None,
        include_isolated: bool = True,
    ) -> bool:
        if character_name is not None:
            lease = self._theater_claim_leases.get((character_name, claim_id))
            if lease is None:
                return False
            if not include_isolated and lease._isolated and lease.is_live:
                return False
            self._theater_claim_leases.pop((character_name, claim_id), None)
            self._theater_lease_sessions.pop((character_name, claim_id), None)
            if lease.is_live:
                lease.phase = phase
                hooks.extend(self._pop_hooks_locked(lease))
                return True
            return False
        terminated = False
        for lease_key in [k for k in self._theater_claim_leases if k[1] == claim_id]:
            lease = self._theater_claim_leases.get(lease_key)
            if lease is None:
                continue
            if not include_isolated and lease._isolated and lease.is_live:
                continue
            self._theater_claim_leases.pop(lease_key, None)
            self._theater_lease_sessions.pop(lease_key, None)
            if lease.is_live:
                lease.phase = phase
                hooks.extend(self._pop_hooks_locked(lease))
                terminated = True
        return terminated

    def _terminate_theater_legacy_locked(
        self,
        key: str,
        phase: LeasePhase,
        hooks: list[Callable[[], None]],
        *,
        include_isolated: bool = True,
    ) -> bool:
        lease = self._theater_legacy_leases.get(key)
        if lease is None:
            return False
        if not include_isolated and lease._isolated and lease.is_live:
            return False
        self._theater_legacy_leases.pop(key, None)
        if lease.is_live:
            lease.phase = phase
            hooks.extend(self._pop_hooks_locked(lease))
            return True
        return False

    def _expire_theater_slot_locked(
        self,
        key: str,
        claim_id: str,
        current: float,
        default_ttl_seconds: float,
        hooks: list[Callable[[], None]],
    ) -> bool:
        """Expire an overdue lease or legacy timestamp in the target theater slot."""
        if claim_id:
            existing = self._theater_claim_leases.get((key, claim_id))
            claims = self._theater_activity_claims.get(key)
            if existing is not None and existing.is_live:
                stamp = (
                    claims.get(claim_id, existing.last_refreshed_at)
                    if claims is not None
                    else existing.last_refreshed_at
                )
                existing_ttl = (
                    existing.ttl_seconds
                    if existing.ttl_seconds is not None
                    else default_ttl_seconds
                )
                if current - stamp >= existing_ttl:
                    self._theater_claim_leases.pop((key, claim_id), None)
                    if claims is not None:
                        claims.pop(claim_id, None)
                        if not claims:
                            self._theater_activity_claims.pop(key, None)
                    self._theater_lease_sessions.pop((key, claim_id), None)
                    self._sync_claim_session_locked(claim_id)
                    existing.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(existing))
                    return True
                return False
            if claims is not None and claim_id in claims:
                if current - claims[claim_id] >= default_ttl_seconds:
                    claims.pop(claim_id, None)
                    if not claims:
                        self._theater_activity_claims.pop(key, None)
                    self._theater_lease_sessions.pop((key, claim_id), None)
                    self._sync_claim_session_locked(claim_id)
                    return True
            return False

        existing_legacy = self._theater_legacy_leases.get(key)
        last = self._theater_last_activity.get(key)
        if existing_legacy is not None and existing_legacy.is_live:
            stamp = last if last is not None else existing_legacy.last_refreshed_at
            existing_ttl = (
                existing_legacy.ttl_seconds
                if existing_legacy.ttl_seconds is not None
                else default_ttl_seconds
            )
            if current - stamp >= existing_ttl:
                self._theater_legacy_leases.pop(key, None)
                self._theater_last_activity.pop(key, None)
                self._theater_legacy_sessions.pop(key, None)
                self._drop_legacy_rename_targets_for_locked(key)
                existing_legacy.phase = LeasePhase.EXPIRED
                hooks.extend(self._pop_hooks_locked(existing_legacy))
                return True
            return False
        if last is not None and current - last >= default_ttl_seconds:
            self._theater_last_activity.pop(key, None)
            self._theater_legacy_sessions.pop(key, None)
            self._drop_legacy_rename_targets_for_locked(key)
            return True
        return False

    def _preflush_expired_theater_slot(
        self,
        key: str,
        claim_id: str,
        *,
        now: float | None,
        default_ttl_seconds: float,
        max_rounds: int = 8,
    ) -> None:
        """Evict overdue theater leases and run their expiry hooks outside the lock."""
        for _ in range(max_rounds):
            expire_hooks: list[Callable[[], None]] = []
            with self._lock:
                sample = time.monotonic() if now is None else now
                self._expire_theater_slot_locked(
                    key, claim_id, sample, default_ttl_seconds, expire_hooks
                )
            if not expire_hooks:
                return
            _run_release_hooks(expire_hooks)

    def _upsert_theater_lease_locked(
        self,
        key: str,
        *,
        claim_id: str,
        current: float,
        ttl_seconds: Optional[float],
        default_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
        payload: dict[str, Any] | None,
        initial_hooks: list[Callable[[], None]],
        session_scope: Optional[tuple[str, str, int]],
        hooks: list[Callable[[], None]],
        preserve_same_holder: bool,
        isolated: bool = False,
        respect_isolated: bool = False,
        allow_same_kind_supersede: bool = True,
    ) -> TakeoverLease | None:
        self._expire_theater_slot_locked(key, claim_id, current, default_ttl_seconds, hooks)
        if claim_id:
            existing = self._theater_claim_leases.get((key, claim_id))
            if existing is not None and existing.is_live:
                if respect_isolated and existing._isolated:
                    return None
                if preserve_same_holder:
                    existing.last_refreshed_at = current
                    if ttl_seconds is not None:
                        existing.ttl_seconds = ttl_seconds
                    if payload:
                        existing.payload.update(payload)
                    if initial_hooks:
                        existing._on_release_hooks.extend(initial_hooks)
                    self._theater_activity_claims.setdefault(key, {})[claim_id] = current
                    self._set_claim_lease_session_locked(key, claim_id, session_scope)
                    return existing
                if not allow_same_kind_supersede:
                    raise TakeoverConflictError(
                        f"theater lease already active for {(key, claim_id)!r}",
                        character_name=key,
                        requested_kind=TakeoverKind.THEATER,
                        blocking_kind=TakeoverKind.THEATER,
                        blocking_owner_id=existing.owner_id,
                    )
            self._terminate_theater_claim_locked(
                claim_id, LeasePhase.REVOKED, hooks, character_name=key
            )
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
                _isolated=isolated,
            )
            self._theater_activity_claims.setdefault(key, {})[claim_id] = current
            self._theater_claim_leases[(key, claim_id)] = lease
            self._set_claim_lease_session_locked(key, claim_id, session_scope)
            return lease

        existing_legacy = self._theater_legacy_leases.get(key)
        if existing_legacy is not None and existing_legacy.is_live:
            if respect_isolated and existing_legacy._isolated:
                return None
            if preserve_same_holder:
                existing_legacy.last_refreshed_at = current
                if ttl_seconds is not None:
                    existing_legacy.ttl_seconds = ttl_seconds
                if payload:
                    existing_legacy.payload.update(payload)
                if initial_hooks:
                    existing_legacy._on_release_hooks.extend(initial_hooks)
                self._theater_legacy_sessions.pop(key, None)
                self._theater_last_activity[key] = current
                self._drop_legacy_rename_targets_for_locked(key)
                if session_scope is not None and session_scope[1]:
                    self._theater_legacy_sessions[key] = session_scope
                return existing_legacy
            if not allow_same_kind_supersede:
                raise TakeoverConflictError(
                    f"theater lease already active for {key!r}",
                    character_name=key,
                    requested_kind=TakeoverKind.THEATER,
                    blocking_kind=TakeoverKind.THEATER,
                    blocking_owner_id=existing_legacy.owner_id,
                )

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
            _isolated=isolated,
        )
        self._theater_last_activity[key] = current
        self._theater_legacy_leases[key] = lease
        self._drop_legacy_rename_targets_for_locked(key)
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
                    bound = lease.payload.get("state")
                    self._promote_remaining_legacy_exclusive_locked(
                        lease.lanlan_name,
                        exclude_state=bound if isinstance(bound, dict) else None,
                        current=check_now,
                    )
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
                            self._theater_lease_sessions.pop(
                                (lease.lanlan_name, lease.owner_id), None
                            )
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
                character_name=lease.lanlan_name,
                requested_kind=lease.kind,
                blocking_kind=lease.kind,
                blocking_owner_id=lease.owner_id,
            )
        raise TakeoverConflictError(
            f"acquired {lease.kind.value!r} lease for {lease.lanlan_name!r} was superseded during release hooks",
            character_name=lease.lanlan_name,
            requested_kind=lease.kind,
            blocking_kind=blocking_kind,
            blocking_owner_id=blocking_owner_id,
        )

    # ------------------------------------------------------------------
    # Core lease lifecycle API (strictly synchronous; hooks run unlocked)
    # ------------------------------------------------------------------

    def acquire(
        self,
        character_name: str,
        kind: TakeoverKind | str,
        *,
        owner_id: str = "",
        phase: LeasePhase = LeasePhase.ACTIVE,
        ttl_seconds: Optional[float] = _DEFAULT_TTL,
        allow_same_kind_supersede: bool = True,
        now: float | None = None,
        payload: Optional[dict[str, Any]] = None,
        on_release: Optional[Callable[[], None]] = None,
        session_scope: Optional[tuple[str, str, int]] = None,
        isolated: bool = False,
    ) -> TakeoverLease:
        """Acquire a takeover lease for ``character_name``.

        Enforces:
        - ``BARRIER`` blocks all new ``EXCLUSIVE`` acquisitions.
        - ``EXCLUSIVE`` kinds (``GAME``, ``VISIT``, ``ICEBREAKER``) are mutually
          exclusive per character; same-kind replacement revokes the previous
          lease (running its hooks outside the lock) when
          ``allow_same_kind_supersede=True``. ``ICEBREAKER`` defaults to
          ``ICEBREAKER_IDLE_TTL_SECONDS`` when ``ttl_seconds`` is omitted, while
          still honoring explicit ``ttl_seconds=None`` (unbounded) or a custom
          positive duration.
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
            if ttl_seconds is not _DEFAULT_TTL and ttl_seconds is not None:
                raise ValueError("CHARACTER_MUTATION barriers do not support ttl_seconds")
            resolved_ttl: Optional[float] = None
            key = self._exact_key(character_name)
            if not key:
                raise ValueError("lanlan_name must be non-empty")
            hooks: list[Callable[[], None]] = []
            conflict: TakeoverConflictError | None = None
            lease: TakeoverLease | None = None
            with self._lock:
                self._evict_expired_exclusive_for_key_locked(key, current, hooks)
                existing_exclusive = self._exclusive_leases.get(key)
                if existing_exclusive is not None and existing_exclusive.is_locked:
                    conflict = TakeoverConflictError(
                        f"exclusive {existing_exclusive.kind.value!r} lease active for {key!r}",
                        character_name=key,
                        requested_kind=resolved_kind,
                        blocking_kind=existing_exclusive.kind,
                        blocking_owner_id=existing_exclusive.owner_id,
                    )
                else:
                    existing = self._barriers.get(key)
                    if existing is not None and existing.is_live:
                        if not allow_same_kind_supersede:
                            conflict = TakeoverConflictError(
                                f"character mutation barrier already active for {key!r}",
                                character_name=key,
                                requested_kind=resolved_kind,
                                blocking_kind=TakeoverKind.CHARACTER_MUTATION,
                                blocking_owner_id=existing.owner_id,
                            )
                        else:
                            existing.phase = LeasePhase.REVOKED
                            hooks.extend(self._pop_hooks_locked(existing))
                    elif not allow_same_kind_supersede:
                        legacy_existing = self._legacy_barriers.get(key)
                        if legacy_existing is not None and legacy_existing.is_live:
                            conflict = TakeoverConflictError(
                                f"character mutation barrier already active for {key!r}",
                                character_name=key,
                                requested_kind=resolved_kind,
                                blocking_kind=TakeoverKind.CHARACTER_MUTATION,
                                blocking_owner_id=legacy_existing.owner_id,
                            )
                    if conflict is None:
                        lease = TakeoverLease(
                            lease_id=uuid.uuid4().hex,
                            lanlan_name=key,
                            kind=resolved_kind,
                            mode=mode,
                            priority=priority,
                            owner_id=owner_id or "character_mutation",
                            generation=self._next_generation_locked(),
                            phase=LeasePhase.ACTIVE,
                            ttl_seconds=resolved_ttl,
                            last_refreshed_at=current,
                            payload=lease_payload,
                            _on_release_hooks=initial_hooks,
                            _registry=self,
                        )
                        self._barriers[key] = lease
            _run_release_hooks(hooks)
            if conflict is not None:
                raise conflict
            assert lease is not None
            if hooks:
                self._verify_acquired_holder_after_hooks(lease, now=now)
            return lease

        if resolved_kind is TakeoverKind.THEATER:
            key = self._theater_key(character_name)
            if not key:
                raise ValueError("lanlan_name must be non-empty")
            if ttl_seconds is _DEFAULT_TTL or ttl_seconds is None:
                eff_ttl = THEATER_ACTIVITY_TTL_SECONDS
            else:
                validated_ttl = _validate_optional_ttl_seconds(ttl_seconds, allow_none=False)
                assert validated_ttl is not None
                eff_ttl = validated_ttl
            self._preflush_expired_theater_slot(
                key,
                owner_id,
                now=now,
                default_ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
            )
            hooks = []
            remaining_expire_hooks: list[Callable[[], None]] = []
            lease = None
            with self._lock:
                current = time.monotonic() if now is None else now
                self._expire_theater_slot_locked(
                    key, owner_id, current, THEATER_ACTIVITY_TTL_SECONDS, remaining_expire_hooks
                )
                if not remaining_expire_hooks:
                    self._prune_theater_tombstones_locked(current)
                    if owner_id and self._is_claim_released_locked(key, owner_id):
                        raise TakeoverConflictError(
                            f"theater claim {owner_id!r} was already released",
                            character_name=key,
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
                                    character_name=key,
                                    requested_kind=resolved_kind,
                                    blocking_kind=TakeoverKind.THEATER,
                                    blocking_owner_id=session_id,
                                )

                    lease = self._upsert_theater_lease_locked(
                        key,
                        claim_id=owner_id,
                        current=current,
                        ttl_seconds=eff_ttl,
                        default_ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
                        payload=lease_payload,
                        initial_hooks=initial_hooks,
                        session_scope=session_scope,
                        hooks=hooks,
                        preserve_same_holder=False,
                        isolated=isolated,
                        respect_isolated=False,
                        allow_same_kind_supersede=allow_same_kind_supersede,
                    )
                    assert lease is not None
            if remaining_expire_hooks:
                _run_release_hooks(remaining_expire_hooks)
                raise TakeoverConflictError(
                    f"theater slot for {key!r} kept expiring during pre-flush hooks",
                    character_name=key,
                    requested_kind=resolved_kind,
                    blocking_kind=TakeoverKind.THEATER,
                    blocking_owner_id=owner_id,
                )
            assert lease is not None
            _run_release_hooks(hooks)
            self._verify_acquired_holder_after_hooks(lease, now=now)
            return lease

        # EXCLUSIVE kinds: GAME, VISIT, ICEBREAKER.
        if phase not in _ACTIVE_PHASES:
            raise ValueError(f"initial phase must be RESERVED or ACTIVE, got {phase!r}")
        if resolved_kind is TakeoverKind.ICEBREAKER:
            if ttl_seconds is _DEFAULT_TTL:
                resolved_ttl = ICEBREAKER_IDLE_TTL_SECONDS
            else:
                resolved_ttl = _validate_optional_ttl_seconds(ttl_seconds, allow_none=True)
        else:
            if ttl_seconds is _DEFAULT_TTL:
                resolved_ttl = None
            else:
                resolved_ttl = _validate_optional_ttl_seconds(ttl_seconds, allow_none=True)
        key = (
            self._icebreaker_key(character_name)
            if resolved_kind is TakeoverKind.ICEBREAKER
            else self._exact_key(character_name)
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
                    character_name=key,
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
                            character_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=existing.kind,
                            blocking_owner_id=existing.owner_id,
                        )
                    elif not allow_same_kind_supersede:
                        conflict = TakeoverConflictError(
                            f"character {key!r} already holds same-kind lease {existing.kind.value!r}",
                            character_name=key,
                            requested_kind=resolved_kind,
                            blocking_kind=existing.kind,
                            blocking_owner_id=existing.owner_id,
                        )
                    else:
                        existing.phase = LeasePhase.REVOKED
                        existing_state = existing.payload.get("state")
                        next_state = lease_payload.get("state")
                        if existing_state is None or existing_state is not next_state:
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
                        ttl_seconds=resolved_ttl,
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

    def activate(self, lease: TakeoverLease, *, now: float | None = None) -> bool:
        """Move a current, non-expired RESERVED lease into ACTIVE; expire and run hooks if overdue."""
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        activated = False
        with self._lock:
            if not self._is_current_holder_locked(lease):
                return False
            if lease.phase is not LeasePhase.RESERVED:
                return False
            if lease.mode is LeaseMode.EXCLUSIVE:
                if lease._legacy_managed:
                    self._reconcile_legacy_exclusive_locked(lease.lanlan_name, hooks)
                    if not self._is_current_holder_locked(lease) or lease.phase is not LeasePhase.RESERVED:
                        self._promote_remaining_legacy_exclusive_locked(
                            lease.lanlan_name, current=current
                        )
                        activated = False
                    elif self._is_expired_locked(lease, current):
                        self._exclusive_leases.pop(lease.lanlan_name, None)
                        lease.phase = LeasePhase.EXPIRED
                        self._clear_legacy_slots_for_lease_locked(lease)
                        hooks.extend(self._pop_hooks_locked(lease))
                        bound = lease.payload.get("state")
                        self._promote_remaining_legacy_exclusive_locked(
                            lease.lanlan_name,
                            exclude_state=bound if isinstance(bound, dict) else None,
                            current=current,
                        )
                        activated = False
                    else:
                        lease.phase = LeasePhase.ACTIVE
                        activated = True
                elif self._is_expired_locked(lease, current):
                    self._exclusive_leases.pop(lease.lanlan_name, None)
                    lease.phase = LeasePhase.EXPIRED
                    self._clear_legacy_slots_for_lease_locked(lease)
                    hooks.extend(self._pop_hooks_locked(lease))
                    bound = lease.payload.get("state")
                    self._promote_remaining_legacy_exclusive_locked(
                        lease.lanlan_name,
                        exclude_state=bound if isinstance(bound, dict) else None,
                        current=current,
                    )
                    activated = False
                else:
                    lease.phase = LeasePhase.ACTIVE
                    activated = True
            elif lease.mode is LeaseMode.BARRIER:
                if self._is_expired_locked(lease, current):
                    table = self._legacy_barriers if lease._legacy_managed else self._barriers
                    table.pop(lease.lanlan_name, None)
                    lease.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(lease))
                    activated = False
                else:
                    lease.phase = LeasePhase.ACTIVE
                    activated = True
            elif lease.mode is LeaseMode.SHARED_TTL:
                eff_ttl = (
                    lease.ttl_seconds
                    if lease.ttl_seconds is not None
                    else THEATER_ACTIVITY_TTL_SECONDS
                )
                if self._expire_theater_slot_locked(
                    lease.lanlan_name, lease.owner_id, current, eff_ttl, hooks
                ):
                    activated = False
                else:
                    lease.phase = LeasePhase.ACTIVE
                    activated = True
            else:
                lease.phase = LeasePhase.ACTIVE
                activated = True
        _run_release_hooks(hooks)
        return activated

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
                self._promote_remaining_legacy_exclusive_locked(
                    lease.lanlan_name, current=current
                )
                return False
        if self._is_expired_locked(lease, current):
            self._exclusive_leases.pop(lease.lanlan_name, None)
            lease.phase = LeasePhase.EXPIRED
            self._clear_legacy_slots_for_lease_locked(lease)
            hooks.extend(self._pop_hooks_locked(lease))
            bound = lease.payload.get("state")
            self._promote_remaining_legacy_exclusive_locked(
                lease.lanlan_name,
                exclude_state=bound if isinstance(bound, dict) else None,
                current=current,
            )
            return False
        lease.last_refreshed_at = current
        if lease.kind is TakeoverKind.ICEBREAKER:
            bound = lease.payload.get("state")
            if isinstance(bound, dict):
                bound["_last_activity_monotonic"] = current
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
                self._prune_theater_tombstones_locked(current)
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
                        self._theater_lease_sessions.pop(
                            (lease.lanlan_name, lease.owner_id), None
                        )
                        self._drop_claim_session_if_unreferenced_locked(lease.owner_id)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
                        refreshed = False
                    elif self._is_claim_released_locked(lease.lanlan_name, lease.owner_id):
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
                        self._drop_legacy_rename_targets_for_locked(lease.lanlan_name)
                        lease.phase = LeasePhase.EXPIRED
                        hooks.extend(self._pop_hooks_locked(lease))
                        refreshed = False
                    else:
                        lease.last_refreshed_at = current
                        self._theater_last_activity[lease.lanlan_name] = current
                        self._drop_legacy_rename_targets_for_locked(lease.lanlan_name)
                        refreshed = True
            else:
                lease.last_refreshed_at = current
                refreshed = True
        _run_release_hooks(hooks)
        return refreshed

    def release(
        self,
        lease: TakeoverLease,
        *,
        now: float | None = None,
        scope: str = "claim",
    ) -> bool:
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
        ``scope="claim"`` (the default) terminates that shared owner claim across
        every character and records a claim tombstone matching
        ``theater_activity.clear_theater_activity()``; ``scope="character"``
        terminates only this character's handle, records a per-``(character,
        claim_id)`` tombstone to block delayed replays for that character while
        preserving peers, and records the claim-wide tombstone once no other
        character still holds a live lease for that claim.
        """
        if scope not in ("claim", "character"):
            raise ValueError(f"unsupported release scope: {scope!r}")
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
                bound = lease.payload.get("state")
                self._promote_remaining_legacy_exclusive_locked(
                    lease.lanlan_name,
                    exclude_state=bound if isinstance(bound, dict) else None,
                    current=current,
                )
            elif lease.mode is LeaseMode.SHARED_TTL:
                eff_ttl = (
                    lease.ttl_seconds
                    if lease.ttl_seconds is not None
                    else THEATER_ACTIVITY_TTL_SECONDS
                )
                self._prune_theater_tombstones_locked(current)
                if lease.owner_id:
                    char_claim_ttl = max(THEATER_ACTIVITY_TTL_SECONDS, eff_ttl)
                    claim_ttl = self._claim_tombstone_ttl_locked(
                        lease.owner_id,
                        char_claim_ttl,
                    )
                    if scope == "character":
                        self._theater_claim_leases.pop((lease.lanlan_name, lease.owner_id), None)
                        self._theater_lease_sessions.pop((lease.lanlan_name, lease.owner_id), None)
                        claims = self._theater_activity_claims.get(lease.lanlan_name)
                        if claims is not None:
                            claims.pop(lease.owner_id, None)
                            if not claims:
                                self._theater_activity_claims.pop(lease.lanlan_name, None)
                        self._record_released_char_claim_locked(
                            lease.lanlan_name, lease.owner_id, current, char_claim_ttl
                        )
                        self._evict_expired_theater_claim_locked(
                            lease.owner_id, current, THEATER_ACTIVITY_TTL_SECONDS, hooks
                        )
                        self._sync_claim_session_locked(lease.owner_id)
                        if not self._has_live_theater_claim_locked(lease.owner_id):
                            self._record_released_claim_locked(lease.owner_id, current, claim_ttl)
                    else:
                        self._theater_claim_leases.pop((lease.lanlan_name, lease.owner_id), None)
                        self._theater_lease_sessions.pop((lease.lanlan_name, lease.owner_id), None)
                        self._evict_expired_theater_claim_locked(
                            lease.owner_id, current, THEATER_ACTIVITY_TTL_SECONDS, hooks
                        )
                        self._record_released_claim_locked(lease.owner_id, current, claim_ttl)
                        self._theater_claim_sessions.pop(lease.owner_id, None)
                        self._terminate_theater_claim_locked(
                            lease.owner_id, LeasePhase.RELEASED, hooks
                        )
                        for char_key, claims in list(self._theater_activity_claims.items()):
                            claims.pop(lease.owner_id, None)
                            self._theater_lease_sessions.pop((char_key, lease.owner_id), None)
                            if not claims:
                                self._theater_activity_claims.pop(char_key, None)
                else:
                    self._theater_legacy_leases.pop(lease.lanlan_name, None)
                    self._theater_last_activity.pop(lease.lanlan_name, None)
                    self._theater_legacy_sessions.pop(lease.lanlan_name, None)
                    self._drop_legacy_rename_targets_for_locked(lease.lanlan_name)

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
            for slot_key in list(self._icebreaker_states.keys()):
                ice_key = self._icebreaker_key(slot_key)
                if ice_key:
                    evicted += self._evict_expired_icebreaker_for_key_locked(
                        ice_key, current, hooks
                    )
            self._prune_theater_tombstones_locked(current, theater_ttl_seconds)
            theater_keys = (
                set(self._theater_activity_claims.keys())
                | set(self._theater_last_activity.keys())
                | {char_key for char_key, _ in self._theater_claim_leases}
                | set(self._theater_legacy_leases.keys())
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

    def has_barrier(self, character_name: str, *, legacy_only: bool = False) -> bool:
        """True iff a CHARACTER_MUTATION barrier currently holds ``character_name``."""
        key = self._exact_key(character_name)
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
        character_name: str,
        *,
        kind: TakeoverKind | str | None = None,
        now: float | None = None,
    ) -> TakeoverLease | None:
        """Return the current live EXCLUSIVE lease for ``character_name``, or ``None``."""
        current = time.monotonic() if now is None else now
        filter_kind = normalize_takeover_kind(kind) if kind is not None else None
        key = (
            self._icebreaker_key(character_name)
            if filter_kind is TakeoverKind.ICEBREAKER
            else self._exact_key(character_name)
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
        character_name: str,
        *,
        kind: TakeoverKind | str | None = None,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True if ``character_name`` has an active takeover lease of ``kind`` (or any EXCLUSIVE)."""
        resolved = normalize_takeover_kind(kind) if kind is not None else None
        if resolved is TakeoverKind.CHARACTER_MUTATION:
            return self.has_barrier(character_name)
        if resolved is TakeoverKind.THEATER:
            return self.is_theater_active(
                character_name, now=now, ttl_seconds=theater_ttl_seconds
            )
        lease = self.get_exclusive_lease(character_name, kind=resolved, now=now)
        return lease is not None and lease.is_active

    def is_locked(
        self,
        character_name: str,
        *,
        exclude_kind: TakeoverKind | str | None = None,
        now: float | None = None,
        explicit_only: bool = False,
    ) -> bool:
        """Return True when ``character_name``'s slot is locked by a barrier or another EXCLUSIVE lease.

        ``THEATER`` (``SHARED_TTL``) never locks out ``EXCLUSIVE`` routes,
        preserving production coexistence semantics.
        """
        current = time.monotonic() if now is None else now
        excluded = normalize_takeover_kind(exclude_kind)
        key = self._exact_key(character_name)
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
        character_name: str,
        *,
        include_theater: bool = True,
        include_icebreaker: bool = True,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Unified activity check across GAME, VISIT, optional ICEBREAKER, and optional THEATER."""
        lease = self.get_exclusive_lease(character_name, now=now)
        if lease is not None and lease.is_active:
            if lease.kind is not TakeoverKind.ICEBREAKER or include_icebreaker:
                return True
        if lease is not None and (
            not lease.is_active
            or (lease.kind is TakeoverKind.ICEBREAKER and not include_icebreaker)
        ):
            exact_key = self._exact_key(character_name)
            ice_key = self._icebreaker_key(character_name)
            current = time.monotonic() if now is None else now
            with self._lock:
                has_other_active_legacy = (
                    (
                        lease.kind is not TakeoverKind.GAME
                        and any(
                            slot_character == exact_key
                            and isinstance(st, dict)
                            and bool(st.get("game_route_active"))
                            for (slot_character, _game), st in self._game_states.items()
                        )
                    )
                    or (
                        lease.kind is not TakeoverKind.VISIT
                        and isinstance(self._visit_states.get(exact_key), dict)
                        and bool(self._visit_states[exact_key].get("visit_route_active"))
                    )
                    or (
                        include_icebreaker
                        and lease.kind is not TakeoverKind.ICEBREAKER
                        and bool(ice_key)
                        and any(
                            self._icebreaker_key(slot_key) == ice_key
                            and isinstance(st, dict)
                            and bool(st.get("icebreaker_active"))
                            and not self._is_icebreaker_state_expired_locked(st, current)
                            for slot_key, st in self._icebreaker_states.items()
                        )
                    )
                )
            if has_other_active_legacy:
                return True
        if include_theater and self.is_theater_active(
            character_name, now=now, ttl_seconds=theater_ttl_seconds
        ):
            return True
        return False

    def get_active_kinds(
        self,
        character_name: str,
        *,
        now: float | None = None,
        theater_ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> tuple[TakeoverKind, ...]:
        """Return active kinds for ``character_name`` ordered by descending priority."""
        kinds: list[TakeoverKind] = []
        if self.has_barrier(character_name):
            kinds.append(TakeoverKind.CHARACTER_MUTATION)
        lease = self.get_exclusive_lease(character_name, now=now)
        if lease is not None and lease.is_active:
            kinds.append(lease.kind)
        if self.is_theater_active(character_name, now=now, ttl_seconds=theater_ttl_seconds):
            kinds.append(TakeoverKind.THEATER)
        kinds.sort(key=lambda item: TAKEOVER_KIND_PRIORITIES[item], reverse=True)
        return tuple(kinds)

    # ------------------------------------------------------------------
    # Theater SHARED_TTL operations (shared backing dicts with theater_activity)
    # ------------------------------------------------------------------

    def get_theater_lease(
        self,
        character_name: Any,
        *,
        owner_id: str = "",
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> TakeoverLease | None:
        """Return the current live, non-expired THEATER lease for ``(character_name, owner_id)``."""
        key = self._theater_key(character_name)
        if not key:
            return None
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        result: TakeoverLease | None = None
        with self._lock:
            self._evict_expired_theater_for_key_locked(key, current, ttl_seconds, hooks)
            lease = (
                self._theater_claim_leases.get((key, owner_id))
                if owner_id
                else self._theater_legacy_leases.get(key)
            )
            if lease is not None and lease.is_live:
                result = lease
        _run_release_hooks(hooks)
        return result

    def get_theater_lease_session_scope(
        self,
        character_name: Any,
        *,
        owner_id: str = "",
    ) -> Optional[tuple[str, str, int]]:
        """Return the ``(story_id, session_id, lifecycle)`` bound to ``(character_name, owner_id)``."""
        key = self._theater_key(character_name)
        if not key:
            return None
        with self._lock:
            if owner_id:
                return self._theater_pair_session_scope_locked(key, owner_id)
            if key not in self._theater_legacy_leases and key not in self._theater_last_activity:
                return None
            return self._theater_legacy_sessions.get(key)

    def refresh_theater_lease(
        self,
        lease: TakeoverLease,
        *,
        session_scope: Optional[tuple[str, str, int]] = None,
        now: float | None = None,
        ttl_seconds: Optional[float] = None,
    ) -> bool:
        """Refresh a live, non-expired THEATER lease handle and update its session scope."""
        if lease.kind is not TakeoverKind.THEATER:
            return False
        validated_ttl = _validate_optional_ttl_seconds(ttl_seconds, allow_none=True)
        if validated_ttl is not None and validated_ttl <= 0.0:
            raise ValueError("ttl_seconds must be positive")
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        refreshed = False
        with self._lock:
            if not self._is_current_holder_locked(lease) or not lease.is_live:
                return False
            self._prune_theater_tombstones_locked(current)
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
                    self._theater_claim_leases.pop((lease.lanlan_name, lease.owner_id), None)
                    if claims is not None:
                        claims.pop(lease.owner_id, None)
                        if not claims:
                            self._theater_activity_claims.pop(lease.lanlan_name, None)
                    self._theater_lease_sessions.pop((lease.lanlan_name, lease.owner_id), None)
                    self._sync_claim_session_locked(lease.owner_id)
                    lease.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(lease))
                    refreshed = False
                elif self._is_claim_released_locked(lease.lanlan_name, lease.owner_id):
                    refreshed = False
                elif (
                    session_scope is not None
                    and session_scope[1]
                    and (ended := self._theater_ended_sessions.get((session_scope[0], session_scope[1]))) is not None
                    and session_scope[2] <= ended[0]
                ):
                    refreshed = False
                else:
                    lease.last_refreshed_at = current
                    if validated_ttl is not None:
                        lease.ttl_seconds = validated_ttl
                    self._theater_activity_claims.setdefault(lease.lanlan_name, {})[
                        lease.owner_id
                    ] = current
                    self._set_claim_lease_session_locked(
                        lease.lanlan_name, lease.owner_id, session_scope
                    )
                    refreshed = True
            else:
                stamp = self._theater_last_activity.get(
                    lease.lanlan_name, lease.last_refreshed_at
                )
                if current - stamp >= eff_ttl:
                    self._theater_legacy_leases.pop(lease.lanlan_name, None)
                    self._theater_last_activity.pop(lease.lanlan_name, None)
                    self._theater_legacy_sessions.pop(lease.lanlan_name, None)
                    self._drop_legacy_rename_targets_for_locked(lease.lanlan_name)
                    lease.phase = LeasePhase.EXPIRED
                    hooks.extend(self._pop_hooks_locked(lease))
                    refreshed = False
                elif (
                    session_scope is not None
                    and session_scope[1]
                    and (ended := self._theater_ended_sessions.get((session_scope[0], session_scope[1]))) is not None
                    and session_scope[2] <= ended[0]
                ):
                    refreshed = False
                else:
                    lease.last_refreshed_at = current
                    if validated_ttl is not None:
                        lease.ttl_seconds = validated_ttl
                    self._theater_last_activity[lease.lanlan_name] = current
                    self._drop_legacy_rename_targets_for_locked(lease.lanlan_name)
                    self._theater_legacy_sessions.pop(lease.lanlan_name, None)
                    if session_scope is not None and session_scope[1]:
                        self._theater_legacy_sessions[lease.lanlan_name] = session_scope
                    refreshed = True
        _run_release_hooks(hooks)
        return refreshed

    def _has_newer_live_theater_lease_locked(
        self,
        key: str,
        claim: str,
        *,
        after_generation: int,
        excluded: set[str],
        current: float,
        ttl_seconds: float,
    ) -> bool:
        if claim:
            if key:
                candidate_chars = [key]
                for lineage in self._theater_claim_lineages.get((key, claim), ()):
                    if (
                        not lineage.origin_expired
                        and lineage.current_char
                        and lineage.current_char not in candidate_chars
                        and (
                            lineage.source_generation is None
                            or lineage.source_generation >= after_generation
                        )
                    ):
                        candidate_chars.append(lineage.current_char)
                pairs = [(char_key, claim) for char_key in candidate_chars]
            else:
                pairs = [
                    (char_key, cid)
                    for (char_key, cid) in self._theater_claim_leases
                    if cid == claim
                ]
            for char_key, cid in pairs:
                lease = self._theater_claim_leases.get((char_key, cid))
                if (
                    lease is None
                    or not lease.is_live
                    or lease.generation <= after_generation
                    or lease.lease_id in excluded
                ):
                    continue
                claims = self._theater_activity_claims.get(char_key)
                stamp = (
                    claims.get(cid, lease.last_refreshed_at)
                    if claims is not None
                    else lease.last_refreshed_at
                )
                eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
                if (current - stamp) < eff_ttl:
                    return True
            return False
        if not key:
            return False
        candidate_keys = [key]
        alias = self._theater_legacy_rename_targets.get(key)
        if (
            alias is not None
            and alias[0]
            and alias[0] not in candidate_keys
            and self._legacy_rename_target_matches_locked(
                alias[0], alias[1], alias[2], current, ttl_seconds
            )
        ):
            candidate_keys.append(alias[0])
        for candidate in candidate_keys:
            lease = self._theater_legacy_leases.get(candidate)
            if (
                lease is None
                or not lease.is_live
                or lease.generation <= after_generation
                or lease.lease_id in excluded
            ):
                continue
            stamp = self._theater_last_activity.get(candidate, lease.last_refreshed_at)
            eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
            if (current - stamp) < eff_ttl:
                return True
        return False

    def has_newer_live_theater_lease(
        self,
        character_name: Any = "",
        *,
        owner_id: str = "",
        after_generation: int,
        exclude_lease_ids: Collection[str] | None = None,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True if a live non-expired theater lease with generation > ``after_generation`` exists.

        When ``owner_id`` (``activity_claim_id``) is non-empty and ``character_name``
        is provided, restricts inspection to ``character_name`` and any active
        rename-lineage successor tracked in ``_theater_claim_lineages`` (which
        stays anchored to the live successor even after the retired name's
        5x-TTL replay tombstone expires) so unrelated companion characters
        sharing the same claim cannot keep a stale fence alive. When
        ``owner_id`` is non-empty and ``character_name`` is empty, scans all
        characters holding ``owner_id``. When ``owner_id`` is empty, inspects
        ``character_name`` and any matching legacy rename target. Optional
        ``exclude_lease_ids`` omits caller-owned live handles (such as
        router-reacquired leases) from keeping a stale ``REVOKED`` handle
        fenced.
        """
        current = time.monotonic() if now is None else now
        claim = str(owner_id or "")
        key = self._theater_key(character_name)
        excluded = set(exclude_lease_ids) if exclude_lease_ids else set()
        with self._lock:
            return self._has_newer_live_theater_lease_locked(
                key,
                claim,
                after_generation=after_generation,
                excluded=excluded,
                current=current,
                ttl_seconds=ttl_seconds,
            )

    def _resolve_migrated_theater_successor_locked(
        self,
        lease: TakeoverLease,
        current: float,
        ttl_seconds: float,
    ) -> TakeoverLease | None:
        """Resolve an untouched, live, non-expired rename-migrated successor for ``lease``."""
        if lease.kind is not TakeoverKind.THEATER or lease.phase is not LeasePhase.RELEASED:
            return None
        if lease.owner_id:
            candidate_chars = [lease.lanlan_name]
            for lineage in self._theater_claim_lineages.get((lease.lanlan_name, lease.owner_id), ()):
                if (
                    not lineage.origin_expired
                    and lineage.current_char
                    and lineage.current_char not in candidate_chars
                    and (
                        lineage.source_lease_id is None
                        or lineage.source_lease_id == lease.lease_id
                    )
                ):
                    candidate_chars.append(lineage.current_char)
            for cand_char in candidate_chars:
                cur = self._theater_claim_leases.get((cand_char, lease.owner_id))
                if cur is None or not cur.is_live:
                    continue
                if lease.lease_id not in cur._migrated_from_ids:
                    continue
                claims = self._theater_activity_claims.get(cand_char)
                stamp = (
                    claims.get(lease.owner_id, cur.last_refreshed_at)
                    if claims is not None
                    else cur.last_refreshed_at
                )
                eff_ttl = cur.ttl_seconds if cur.ttl_seconds is not None else ttl_seconds
                if (current - stamp) < eff_ttl:
                    return cur
            return None
        candidate_keys = [lease.lanlan_name]
        alias = self._theater_legacy_rename_targets.get(lease.lanlan_name)
        if (
            alias is not None
            and alias[0]
            and alias[0] not in candidate_keys
            and self._legacy_rename_target_matches_locked(
                alias[0], alias[1], alias[2], current, ttl_seconds
            )
        ):
            candidate_keys.append(alias[0])
        for cand_key in candidate_keys:
            cur = self._theater_legacy_leases.get(cand_key)
            if cur is None or not cur.is_live:
                continue
            if lease.lease_id not in cur._migrated_from_ids:
                continue
            stamp = self._theater_last_activity.get(cand_key, cur.last_refreshed_at)
            eff_ttl = cur.ttl_seconds if cur.ttl_seconds is not None else ttl_seconds
            if (current - stamp) < eff_ttl:
                return cur
        return None

    def resolve_owned_theater_lease(
        self,
        lease: TakeoverLease,
        *,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> TakeoverLease | None:
        """Return ``lease`` if still live/current, or its untouched rename-migrated successor."""
        if lease.kind is not TakeoverKind.THEATER:
            return None
        if lease._registry is not None and lease._registry is not self:
            return None
        current = time.monotonic() if now is None else now
        with self._lock:
            if lease.generation <= self._reset_min_generation:
                return None
            if lease.is_live and self._is_current_holder_locked(lease):
                if lease.owner_id:
                    claims = self._theater_activity_claims.get(lease.lanlan_name)
                    stamp = (
                        claims.get(lease.owner_id, lease.last_refreshed_at)
                        if claims is not None
                        else lease.last_refreshed_at
                    )
                else:
                    stamp = self._theater_last_activity.get(
                        lease.lanlan_name, lease.last_refreshed_at
                    )
                eff_ttl = lease.ttl_seconds if lease.ttl_seconds is not None else ttl_seconds
                if (current - stamp) < eff_ttl:
                    return lease
                return None
            return self._resolve_migrated_theater_successor_locked(lease, current, ttl_seconds)

    def resolve_theater_rename_targets(
        self,
        character_name: Any,
        *,
        owner_id: str = "",
    ) -> tuple[str, ...]:
        """Return all active non-expired rename target character names for ``(character_name, owner_id)``."""
        key = self._theater_key(character_name)
        claim = str(owner_id or "").strip()
        if not key or not claim:
            return ()
        with self._lock:
            entries = self._theater_claim_lineages.get((key, claim))
            if not entries:
                return ()
            targets: list[str] = []
            for lineage in entries:
                if (
                    not lineage.origin_expired
                    and lineage.current_char
                    and lineage.current_char != key
                    and lineage.current_char not in targets
                ):
                    targets.append(lineage.current_char)
            return tuple(targets)

    def resolve_theater_rename_target(
        self,
        character_name: Any,
        *,
        owner_id: str = "",
    ) -> str | None:
        """Return the most recent active rename target character name for a retired lineage, if any."""
        targets = self.resolve_theater_rename_targets(character_name, owner_id=owner_id)
        return targets[-1] if targets else None

    def is_theater_handle_fenced(
        self,
        lease: TakeoverLease,
        *,
        exclude_lease_ids: Collection[str] | None = None,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True while a retired THEATER handle still fences a live higher-generation lease.

        Covers both directly ``REVOKED`` handles (including after rename past
        the retired name's replay tombstone window and after same-claim name
        reuse) and rename-migrated handles whose migrated successor was later
        externally ``REVOKED``.
        """
        if lease.kind is not TakeoverKind.THEATER:
            return False
        if lease._registry is not None and lease._registry is not self:
            return False
        current = time.monotonic() if now is None else now
        excluded = set(exclude_lease_ids) if exclude_lease_ids else set()
        with self._lock:
            if lease.generation <= self._reset_min_generation:
                return False
            if lease.phase is LeasePhase.REVOKED:
                return self._has_newer_live_theater_lease_locked(
                    self._theater_key(lease.lanlan_name),
                    str(lease.owner_id or ""),
                    after_generation=lease.generation,
                    excluded=excluded,
                    current=current,
                    ttl_seconds=ttl_seconds,
                )
            if lease.phase is LeasePhase.RELEASED and lease.owner_id:
                entries = self._theater_claim_lineages.get((lease.lanlan_name, lease.owner_id))
                if not entries:
                    return False
                for lineage in entries:
                    if (
                        lineage.origin_expired
                        or lineage.source_lease_id != lease.lease_id
                        or lineage.successor_lease is None
                        or lineage.successor_lease.phase is not LeasePhase.REVOKED
                    ):
                        continue
                    revoked_gen = lineage.successor_lease.generation
                    cur = self._theater_claim_leases.get((lineage.current_char, lease.owner_id))
                    if (
                        cur is None
                        or not cur.is_live
                        or cur.generation <= revoked_gen
                        or cur.lease_id in excluded
                    ):
                        continue
                    claims = self._theater_activity_claims.get(lineage.current_char)
                    stamp = (
                        claims.get(lease.owner_id, cur.last_refreshed_at)
                        if claims is not None
                        else cur.last_refreshed_at
                    )
                    eff_ttl = cur.ttl_seconds if cur.ttl_seconds is not None else ttl_seconds
                    if (current - stamp) < eff_ttl:
                        return True
                return False
        return False

    def _release_legacy_theater_locked(
        self,
        key: str,
        current: float,
        ttl_seconds: float,
        hooks: list[Callable[[], None]],
        *,
        include_isolated: bool,
    ) -> bool:
        if not key:
            return False
        legacy_lease = self._theater_legacy_leases.get(key)
        if (
            legacy_lease is not None
            and legacy_lease.is_live
            and not include_isolated
            and legacy_lease._isolated
        ):
            return False
        released = False
        if self._terminate_theater_legacy_locked(
            key,
            LeasePhase.RELEASED,
            hooks,
            include_isolated=include_isolated,
        ):
            released = True
        if self._theater_last_activity.pop(key, None) is not None:
            released = True
        self._theater_legacy_sessions.pop(key, None)
        if released:
            self._drop_legacy_rename_targets_for_locked(key)
            return True
        alias = self._theater_legacy_rename_targets.get(key)
        if alias is None:
            return False
        alias_target, alias_gen, alias_stamp = alias
        if not self._legacy_rename_target_matches_locked(
            alias_target, alias_gen, alias_stamp, current, ttl_seconds
        ):
            self._theater_legacy_rename_targets.pop(key, None)
            return False
        target_lease = self._theater_legacy_leases.get(alias_target)
        if (
            target_lease is not None
            and target_lease.is_live
            and not include_isolated
            and target_lease._isolated
        ):
            return False
        if self._terminate_theater_legacy_locked(
            alias_target,
            LeasePhase.RELEASED,
            hooks,
            include_isolated=include_isolated,
        ):
            released = True
        if self._theater_last_activity.pop(alias_target, None) is not None:
            released = True
        self._theater_legacy_sessions.pop(alias_target, None)
        self._drop_legacy_rename_targets_for_locked(alias_target)
        self._theater_legacy_rename_targets.pop(key, None)
        return released

    def release_theater_claim(
        self,
        character_name: Any,
        *,
        activity_claim_id: str = "",
        expected_lease: TakeoverLease | None = None,
        scope: str = "claim",
        include_isolated: bool = True,
        follow_rename_lineage: bool = False,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Release a theater claim by explicit handle or character/claim identifier.

        When ``follow_rename_lineage=True`` and ``expected_lease`` was
        ``RELEASED`` during character rename migration, resolves its untouched
        live migrated successor by lineage identity and releases that successor
        under the requested ``scope`` (never touching an externally superseded
        lease).
        """
        if scope not in ("claim", "character"):
            raise ValueError(f"unsupported release scope: {scope!r}")
        key = self._theater_key(character_name)
        if expected_lease is None and scope == "character" and not key:
            raise ValueError("lanlan_name is required when scope='character' without expected_lease")
        current = time.monotonic() if now is None else now
        if expected_lease is not None:
            if expected_lease.kind is not TakeoverKind.THEATER:
                return False
            if key and expected_lease.lanlan_name != key:
                return False
            if activity_claim_id and expected_lease.owner_id != activity_claim_id:
                return False
            if include_isolated:
                if self.release(expected_lease, now=current, scope=scope):
                    return True
                if follow_rename_lineage and expected_lease.phase is LeasePhase.RELEASED:
                    successor = self.resolve_owned_theater_lease(
                        expected_lease, now=current, ttl_seconds=ttl_seconds
                    )
                    if successor is not None and successor is not expected_lease:
                        return self.release(successor, now=current, scope=scope)
                return False
        hooks: list[Callable[[], None]] = []
        released = False
        with self._lock:
            if expected_lease is not None:
                effective_expected = expected_lease
                if (
                    not self._is_current_holder_locked(effective_expected)
                    or not effective_expected.is_live
                ):
                    if not follow_rename_lineage:
                        return False
                    successor = self._resolve_migrated_theater_successor_locked(
                        effective_expected, current, ttl_seconds
                    )
                    if successor is None:
                        return False
                    effective_expected = successor
                if effective_expected._isolated:
                    return False
                key = effective_expected.lanlan_name
                activity_claim_id = effective_expected.owner_id
                if (
                    effective_expected.ttl_seconds is not None
                    and effective_expected.ttl_seconds > ttl_seconds
                ):
                    ttl_seconds = effective_expected.ttl_seconds
            if activity_claim_id:
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                target_char = key if scope == "character" else None
                claim_ttl = self._claim_tombstone_ttl_locked(
                    activity_claim_id,
                    ttl_seconds,
                    character_name=target_char,
                    include_isolated=include_isolated,
                )
                if target_char is not None:
                    lease = self._theater_claim_leases.get((target_char, activity_claim_id))
                    if lease is not None and lease.is_live and not include_isolated and lease._isolated:
                        released = False
                    else:
                        if self._terminate_theater_claim_locked(
                            activity_claim_id,
                            LeasePhase.RELEASED,
                            hooks,
                            character_name=target_char,
                            include_isolated=include_isolated,
                        ):
                            released = True
                        claims = self._theater_activity_claims.get(target_char)
                        if claims is not None and activity_claim_id in claims:
                            claims.pop(activity_claim_id, None)
                            if not claims:
                                self._theater_activity_claims.pop(target_char, None)
                            released = True
                        self._theater_lease_sessions.pop((target_char, activity_claim_id), None)
                        self._record_released_char_claim_locked(
                            target_char,
                            activity_claim_id,
                            current,
                            claim_ttl,
                            released_active=released,
                        )
                        self._evict_expired_theater_claim_locked(
                            activity_claim_id, current, ttl_seconds, hooks
                        )
                        self._sync_claim_session_locked(activity_claim_id)
                        if not self._has_live_theater_claim_locked(activity_claim_id):
                            self._record_released_claim_locked(
                                activity_claim_id, current, claim_ttl
                            )
                else:
                    released_char_ttls: dict[str, float] = {}
                    for (char_key, cid), existing_lease in self._theater_claim_leases.items():
                        if cid != activity_claim_id:
                            continue
                        if existing_lease.is_live and not include_isolated and existing_lease._isolated:
                            continue
                        eff = (
                            existing_lease.ttl_seconds
                            if existing_lease.ttl_seconds is not None
                            else ttl_seconds
                        )
                        released_char_ttls[char_key] = max(ttl_seconds, eff)
                    if self._terminate_theater_claim_locked(
                        activity_claim_id,
                        LeasePhase.RELEASED,
                        hooks,
                        include_isolated=include_isolated,
                    ):
                        released = True
                    for char_key, claims in list(self._theater_activity_claims.items()):
                        if activity_claim_id not in claims:
                            continue
                        surviving = self._theater_claim_leases.get((char_key, activity_claim_id))
                        if (
                            surviving is not None
                            and surviving.is_live
                            and not include_isolated
                            and surviving._isolated
                        ):
                            continue
                        claims.pop(activity_claim_id, None)
                        self._theater_lease_sessions.pop((char_key, activity_claim_id), None)
                        if not claims:
                            self._theater_activity_claims.pop(char_key, None)
                        released_char_ttls.setdefault(char_key, ttl_seconds)
                        released = True
                    self._evict_expired_theater_claim_locked(
                        activity_claim_id, current, ttl_seconds, hooks
                    )
                    self._sync_claim_session_locked(activity_claim_id)
                    if not self._has_live_theater_claim_locked(activity_claim_id):
                        self._record_released_claim_locked(activity_claim_id, current, claim_ttl)
                    else:
                        for char_key, char_ttl in released_char_ttls.items():
                            self._record_released_char_claim_locked(
                                char_key, activity_claim_id, current, char_ttl
                            )
            elif key:
                released = self._release_legacy_theater_locked(
                    key,
                    current,
                    ttl_seconds,
                    hooks,
                    include_isolated=include_isolated,
                )
        _run_release_hooks(hooks)
        return released

    def _candidate_theater_migrate_slots_locked(
        self,
        key: str,
        current: float,
        ttl_seconds: float,
        blocked_slots: set[str],
    ) -> list[str]:
        """Return only the slot identifiers (claim IDs and/or ``''``) that ``key`` will migrate."""
        candidate_claims: set[str] = {
            cid for (char_key, cid) in self._theater_claim_leases if char_key == key
        }
        claims_map = self._theater_activity_claims.get(key)
        if claims_map is not None:
            candidate_claims.update(claims_map.keys())
        slots: list[str] = []
        for cid in sorted(candidate_claims):
            if cid in blocked_slots or cid in self._theater_released_claims:
                continue
            existing = self._theater_claim_leases.get((key, cid))
            raw_stamp = claims_map.get(cid) if claims_map is not None else None
            if existing is not None:
                if existing.is_live:
                    stamp = raw_stamp if raw_stamp is not None else existing.last_refreshed_at
                    eff_ttl = existing.ttl_seconds if existing.ttl_seconds is not None else ttl_seconds
                    if (current - stamp) < eff_ttl:
                        slots.append(cid)
                elif raw_stamp is not None and (current - raw_stamp) < ttl_seconds:
                    slots.append(cid)
            elif raw_stamp is not None and (current - raw_stamp) < ttl_seconds:
                slots.append(cid)
        if "" not in blocked_slots:
            existing_legacy = self._theater_legacy_leases.get(key)
            raw_legacy = self._theater_last_activity.get(key)
            if existing_legacy is not None:
                if existing_legacy.is_live:
                    stamp = (
                        raw_legacy
                        if raw_legacy is not None
                        else existing_legacy.last_refreshed_at
                    )
                    eff_ttl = (
                        existing_legacy.ttl_seconds
                        if existing_legacy.ttl_seconds is not None
                        else ttl_seconds
                    )
                    if (current - stamp) < eff_ttl:
                        slots.append("")
                elif raw_legacy is not None and (current - raw_legacy) < ttl_seconds:
                    slots.append("")
            elif raw_legacy is not None and (current - raw_legacy) < ttl_seconds:
                slots.append("")
        return slots

    def release_character_theater_leases(
        self,
        character_name: Any,
        *,
        renamed_to: Any = None,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> int:
        """Release all theater leases (claimed and legacy) held for ``character_name``.

        Records per-``(character, claim_id)`` tombstones (including for indexed
        claims that already expired on ``character_name``) so delayed responses
        carrying the retired name cannot resurrect it, while intentionally
        omitting claim-wide tombstones so open theater windows can continue
        using their ``activity_claim_id`` under the renamed character.

        When ``renamed_to`` names the new active character, pre-flushes ONLY
        the target slots that will actually be written (failing closed per slot
        when a target slot keeps self-reinstalling expired hooks without
        disrupting unrelated healthy slots). Migrates unexpired claimed and
        legacy theater leases onto ``renamed_to`` without shortening any
        existing unexpired compat-view timestamp on the target slot, maintains
        decoupled rename lineage in ``_theater_claim_lineages`` and
        ``_migrated_from_ids``, records generation-bound legacy rename pointers,
        and lifts prior per-character tombstones on ``renamed_to`` strictly by
        confirmed rename lineage ownership (independent of unrelated live peer
        characters sharing the same claim, while never lifting unrelated
        renames, claim-wide tombstones, or ended-session fences).
        """
        key = self._theater_key(character_name)
        if not key:
            return 0
        target_key = self._theater_key(renamed_to)
        should_migrate = bool(target_key and target_key != key)
        max_preflush_rounds = 8
        max_total_rounds = 64
        slot_preflush_rounds: dict[str, int] = {}
        blocked_target_slots: set[str] = set()
        total_preflush_rounds = 0
        hooks: list[Callable[[], None]] = []
        released = 0
        while True:
            target_expire_hooks: list[Callable[[], None]] = []
            with self._lock:
                current = time.monotonic() if now is None else now
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                should_continue = False
                if should_migrate:
                    candidate_slots = self._candidate_theater_migrate_slots_locked(
                        key, current, ttl_seconds, blocked_target_slots
                    )
                    for slot_cid in candidate_slots:
                        slot_hooks: list[Callable[[], None]] = []
                        self._expire_theater_slot_locked(
                            target_key, slot_cid, current, ttl_seconds, slot_hooks
                        )
                        if slot_hooks:
                            used = slot_preflush_rounds.get(slot_cid, 0)
                            if (
                                used < max_preflush_rounds
                                and total_preflush_rounds < max_total_rounds
                            ):
                                slot_preflush_rounds[slot_cid] = used + 1
                                target_expire_hooks.extend(slot_hooks)
                            else:
                                blocked_target_slots.add(slot_cid)
                                hooks.extend(slot_hooks)
                    if target_expire_hooks:
                        total_preflush_rounds += 1
                        should_continue = True
                if not should_continue:
                    indexed_claim_ttls: dict[str, float] = {}
                    for (char_key, cid), existing_lease in self._theater_claim_leases.items():
                        if char_key != key:
                            continue
                        eff = (
                            max(ttl_seconds, existing_lease.ttl_seconds)
                            if existing_lease.ttl_seconds is not None
                            else ttl_seconds
                        )
                        indexed_claim_ttls[cid] = eff
                    claims_map = self._theater_activity_claims.get(key)
                    if claims_map is not None:
                        for cid in claims_map:
                            indexed_claim_ttls.setdefault(cid, ttl_seconds)

                    self._evict_expired_theater_for_key_locked(key, current, ttl_seconds, hooks)

                    live_claim_ids: set[str] = {
                        cid for (char_key, cid) in self._theater_claim_leases if char_key == key
                    }
                    claims_map = self._theater_activity_claims.get(key)
                    if claims_map is not None:
                        live_claim_ids.update(claims_map.keys())
                    for cid in sorted(indexed_claim_ttls.keys()):
                        if cid not in live_claim_ids:
                            expired_lineage = (
                                _TheaterClaimLineage(
                                    current_char=target_key,
                                    origin_expired=True,
                                )
                                if (
                                    should_migrate
                                    and cid not in blocked_target_slots
                                    and cid not in self._theater_released_claims
                                )
                                else None
                            )
                            self._record_released_char_claim_locked(
                                key,
                                cid,
                                current,
                                indexed_claim_ttls[cid],
                                rename_lineage=expired_lineage,
                            )

                    migrated_claims: set[str] = set()
                    migrated_source_leases: dict[
                        str, tuple[TakeoverLease | None, TakeoverLease | None]
                    ] = {}
                    for cid in sorted(live_claim_ids):
                        existing = self._theater_claim_leases.get((key, cid))
                        claims = self._theater_activity_claims.get(key)
                        raw_stamp = claims.get(cid) if claims is not None else None
                        old_scope = (
                            self._theater_lease_sessions.get((key, cid))
                            if existing is not None
                            else self._theater_claim_sessions.get(cid)
                        )
                        eff_lease_ttl = (
                            existing.ttl_seconds
                            if existing is not None and existing.ttl_seconds is not None
                            else ttl_seconds
                        )
                        effective_stamp = (
                            raw_stamp
                            if raw_stamp is not None
                            else (existing.last_refreshed_at if existing is not None else current)
                        )
                        eff_ttl = (
                            max(ttl_seconds, existing.ttl_seconds)
                            if existing is not None and existing.ttl_seconds is not None
                            else indexed_claim_ttls.get(cid, ttl_seconds)
                        )
                        if (
                            existing is not None
                            and existing.is_live
                            and (current - effective_stamp) >= eff_lease_ttl
                        ):
                            self._terminate_theater_claim_locked(
                                cid,
                                LeasePhase.EXPIRED,
                                hooks,
                                character_name=key,
                                include_isolated=True,
                            )
                            if claims is not None and cid in claims:
                                claims.pop(cid, None)
                                if not claims:
                                    self._theater_activity_claims.pop(key, None)
                            expired_lineage = (
                                _TheaterClaimLineage(
                                    current_char=target_key,
                                    origin_expired=True,
                                )
                                if (
                                    should_migrate
                                    and cid not in blocked_target_slots
                                    and cid not in self._theater_released_claims
                                )
                                else None
                            )
                            self._record_released_char_claim_locked(
                                key,
                                cid,
                                current,
                                eff_ttl,
                                rename_lineage=expired_lineage,
                            )
                            self._sync_claim_session_locked(cid)
                            continue
                        terminated = self._terminate_theater_claim_locked(
                            cid,
                            LeasePhase.RELEASED,
                            hooks,
                            character_name=key,
                            include_isolated=True,
                        )
                        popped_claim = False
                        claims = self._theater_activity_claims.get(key)
                        if claims is not None and cid in claims:
                            claims.pop(cid, None)
                            if not claims:
                                self._theater_activity_claims.pop(key, None)
                            popped_claim = True
                        self._theater_lease_sessions.pop((key, cid), None)
                        can_migrate_claim = (
                            should_migrate
                            and cid not in blocked_target_slots
                            and (terminated or popped_claim)
                            and cid not in self._theater_released_claims
                        )
                        migrated_lease: TakeoverLease | None = None
                        preserved_target_compat = False
                        if can_migrate_claim:
                            target_pair = (target_key, cid)
                            self._theater_released_char_claims.pop(target_pair, None)
                            self._theater_released_char_claim_expiries.pop(target_pair, None)
                            self._theater_released_char_claim_tokens.pop(target_pair, None)
                            target_existing = self._theater_claim_leases.get(target_pair)
                            if target_existing is None or not target_existing.is_live:
                                target_claims_existing = self._theater_activity_claims.get(
                                    target_key
                                )
                                prev_stamp = (
                                    target_claims_existing.get(cid)
                                    if target_claims_existing is not None
                                    else None
                                )
                                if (
                                    prev_stamp is not None
                                    and (current - prev_stamp) >= ttl_seconds
                                ):
                                    target_claims_existing.pop(cid, None)
                                    if not target_claims_existing:
                                        self._theater_activity_claims.pop(target_key, None)
                                    prev_stamp = None
                                source_expiry = effective_stamp + eff_lease_ttl
                                target_compat_expiry = (
                                    prev_stamp + ttl_seconds if prev_stamp is not None else None
                                )
                                if (
                                    prev_stamp is not None
                                    and target_compat_expiry is not None
                                    and source_expiry <= target_compat_expiry
                                ):
                                    # Keep target's existing unexpired compat record untouched so
                                    # a shorter-TTL source lease cannot shorten target validity.
                                    preserved_target_compat = True
                                else:
                                    target_claims = self._theater_activity_claims.setdefault(
                                        target_key, {}
                                    )
                                    migrated_stamp = (
                                        effective_stamp
                                        if prev_stamp is None
                                        else max(prev_stamp, effective_stamp)
                                    )
                                    if existing is not None:
                                        migrated_from = (
                                            existing._migrated_from_ids
                                            | frozenset({existing.lease_id})
                                        )
                                        migrated_lease = TakeoverLease(
                                            lease_id=uuid.uuid4().hex,
                                            lanlan_name=target_key,
                                            kind=TakeoverKind.THEATER,
                                            mode=LeaseMode.SHARED_TTL,
                                            priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.THEATER],
                                            owner_id=cid,
                                            generation=self._next_generation_locked(),
                                            phase=LeasePhase.ACTIVE,
                                            ttl_seconds=existing.ttl_seconds,
                                            last_refreshed_at=migrated_stamp,
                                            payload=dict(existing.payload),
                                            _registry=self,
                                            _legacy_managed=existing._legacy_managed,
                                            _isolated=existing._isolated,
                                            _migrated_from_ids=migrated_from,
                                        )
                                        self._theater_claim_leases[target_pair] = migrated_lease
                                        if old_scope is not None:
                                            self._theater_lease_sessions[target_pair] = old_scope
                                    target_claims[cid] = migrated_stamp
                                    if old_scope is not None:
                                        self._theater_claim_sessions[cid] = old_scope
                            migrated_claims.add(cid)
                            migrated_source_leases[cid] = (
                                existing,
                                None if preserved_target_compat else migrated_lease,
                            )
                        live_lineage = (
                            _TheaterClaimLineage(
                                current_char=target_key,
                                source_lease_id=(
                                    existing.lease_id if existing is not None else None
                                ),
                                source_generation=(
                                    existing.generation if existing is not None else None
                                ),
                                successor_lease=(
                                    None if preserved_target_compat else migrated_lease
                                ),
                                origin_expired=False,
                            )
                            if can_migrate_claim
                            else None
                        )
                        self._record_released_char_claim_locked(
                            key,
                            cid,
                            current,
                            eff_ttl,
                            rename_lineage=live_lineage,
                            released_active=bool(terminated or popped_claim),
                        )
                        self._sync_claim_session_locked(cid)
                        if terminated or popped_claim:
                            released += 1
                    if should_migrate:
                        for pair in list(self._theater_claim_lineages.keys()):
                            pair_char, pair_cid = pair
                            if pair_cid in self._theater_released_claims:
                                self._remove_claim_lineages_locked(pair)
                                continue
                            entries = self._theater_claim_lineages.get(pair)
                            if not entries:
                                continue
                            kept_entries: list[_TheaterClaimLineage] = []
                            for lineage in entries:
                                if lineage.current_char != key:
                                    kept_entries.append(lineage)
                                    continue
                                if pair_cid in blocked_target_slots:
                                    continue
                                if pair_char == target_key:
                                    # Confirmed rename-back along this character's own lineage:
                                    # lift only the exact per-character tombstone originated by
                                    # this lineage, never a newer tombstone from a peer that
                                    # later reused pair_char.
                                    if self._lineage_owns_tombstone_locked(pair, lineage):
                                        self._theater_released_char_claims.pop(pair, None)
                                        self._theater_released_char_claim_expiries.pop(pair, None)
                                        self._theater_released_char_claim_tokens.pop(pair, None)
                                    lineage.tombstone_token = None
                                    migrated_info = migrated_source_leases.get(pair_cid)
                                    if (
                                        lineage.successor_lease is not None
                                        and lineage.successor_lease.phase is LeasePhase.REVOKED
                                        and migrated_info is not None
                                    ):
                                        lineage.current_char = target_key
                                        kept_entries.append(lineage)
                                    elif (
                                        migrated_info is not None
                                        and lineage.successor_lease is not None
                                        and lineage.successor_lease is migrated_info[0]
                                        and migrated_info[1] is not None
                                    ):
                                        lineage.current_char = target_key
                                        lineage.successor_lease = migrated_info[1]
                                        kept_entries.append(lineage)
                                else:
                                    lineage.current_char = target_key
                                    migrated_info = migrated_source_leases.get(pair_cid)
                                    if migrated_info is not None:
                                        old_src, new_succ = migrated_info
                                        if (
                                            lineage.successor_lease is not None
                                            and lineage.successor_lease is old_src
                                        ):
                                            lineage.successor_lease = new_succ
                                    else:
                                        lineage.origin_expired = True
                                        lineage.successor_lease = None
                                    kept_entries.append(lineage)
                            if kept_entries:
                                self._theater_claim_lineages[pair] = kept_entries
                            else:
                                self._theater_claim_lineages.pop(pair, None)
                            self._sync_claim_lineage_compat_locked(pair)
                    else:
                        for pair in list(self._theater_claim_lineages.keys()):
                            self._remove_claim_lineages_locked(
                                pair,
                                lambda entry, target=key: entry.current_char == target,
                            )

                    existing_legacy = self._theater_legacy_leases.get(key)
                    legacy_stamp = self._theater_last_activity.get(key)
                    legacy_scope = self._theater_legacy_sessions.get(key)
                    eff_legacy_ttl = (
                        existing_legacy.ttl_seconds
                        if existing_legacy is not None and existing_legacy.ttl_seconds is not None
                        else ttl_seconds
                    )
                    effective_legacy_stamp = (
                        legacy_stamp
                        if legacy_stamp is not None
                        else (
                            existing_legacy.last_refreshed_at
                            if existing_legacy is not None
                            else current
                        )
                    )
                    can_migrate_legacy_slot = should_migrate and "" not in blocked_target_slots
                    if can_migrate_legacy_slot:
                        self._theater_legacy_rename_targets.pop(target_key, None)
                    migrated_legacy_entry: tuple[str, int | None, float] | None = None
                    if (
                        existing_legacy is not None
                        and existing_legacy.is_live
                        and (current - effective_legacy_stamp) >= eff_legacy_ttl
                    ):
                        self._terminate_theater_legacy_locked(
                            key,
                            LeasePhase.EXPIRED,
                            hooks,
                            include_isolated=True,
                        )
                        self._theater_last_activity.pop(key, None)
                        self._theater_legacy_sessions.pop(key, None)
                    else:
                        legacy_terminated = self._terminate_theater_legacy_locked(
                            key,
                            LeasePhase.RELEASED,
                            hooks,
                            include_isolated=True,
                        )
                        had_legacy_stamp = self._theater_last_activity.pop(key, None) is not None
                        self._theater_legacy_sessions.pop(key, None)
                        if can_migrate_legacy_slot and (legacy_terminated or had_legacy_stamp):
                            target_legacy = self._theater_legacy_leases.get(target_key)
                            if target_legacy is None or not target_legacy.is_live:
                                prev_legacy_stamp = self._theater_last_activity.get(target_key)
                                if (
                                    prev_legacy_stamp is not None
                                    and (current - prev_legacy_stamp) >= ttl_seconds
                                ):
                                    self._theater_last_activity.pop(target_key, None)
                                    self._theater_legacy_sessions.pop(target_key, None)
                                    self._drop_legacy_rename_targets_for_locked(target_key)
                                    prev_legacy_stamp = None
                                source_legacy_expiry = effective_legacy_stamp + eff_legacy_ttl
                                target_legacy_compat_expiry = (
                                    prev_legacy_stamp + ttl_seconds
                                    if prev_legacy_stamp is not None
                                    else None
                                )
                                if (
                                    prev_legacy_stamp is not None
                                    and target_legacy_compat_expiry is not None
                                    and source_legacy_expiry <= target_legacy_compat_expiry
                                ):
                                    # Keep target's existing unexpired compat record unshortened.
                                    pass
                                else:
                                    final_legacy_stamp = (
                                        effective_legacy_stamp
                                        if prev_legacy_stamp is None
                                        else max(prev_legacy_stamp, effective_legacy_stamp)
                                    )
                                    migrated_legacy_gen: int | None = None
                                    if existing_legacy is not None:
                                        migrated_legacy_from = (
                                            existing_legacy._migrated_from_ids
                                            | frozenset({existing_legacy.lease_id})
                                        )
                                        migrated_legacy = TakeoverLease(
                                            lease_id=uuid.uuid4().hex,
                                            lanlan_name=target_key,
                                            kind=TakeoverKind.THEATER,
                                            mode=LeaseMode.SHARED_TTL,
                                            priority=TAKEOVER_KIND_PRIORITIES[TakeoverKind.THEATER],
                                            owner_id="",
                                            generation=self._next_generation_locked(),
                                            phase=LeasePhase.ACTIVE,
                                            ttl_seconds=existing_legacy.ttl_seconds,
                                            last_refreshed_at=final_legacy_stamp,
                                            payload=dict(existing_legacy.payload),
                                            _registry=self,
                                            _legacy_managed=existing_legacy._legacy_managed,
                                            _isolated=existing_legacy._isolated,
                                            _migrated_from_ids=migrated_legacy_from,
                                        )
                                        self._theater_legacy_leases[target_key] = migrated_legacy
                                        migrated_legacy_gen = migrated_legacy.generation
                                    self._theater_last_activity[target_key] = final_legacy_stamp
                                    if (
                                        legacy_scope is not None
                                        and target_key not in self._theater_legacy_sessions
                                    ):
                                        self._theater_legacy_sessions[target_key] = legacy_scope
                                    if prev_legacy_stamp is None or existing_legacy is not None:
                                        migrated_legacy_entry = (
                                            target_key,
                                            migrated_legacy_gen,
                                            final_legacy_stamp,
                                        )
                        if legacy_terminated or had_legacy_stamp:
                            released += 1
                    if migrated_legacy_entry is not None:
                        old_legacy_gen = (
                            existing_legacy.generation if existing_legacy is not None else None
                        )
                        for alias_old, (alias_target, alias_gen, alias_stamp) in list(
                            self._theater_legacy_rename_targets.items()
                        ):
                            if alias_target != key:
                                continue
                            if (
                                alias_gen == old_legacy_gen
                                and alias_stamp == effective_legacy_stamp
                                and alias_old != target_key
                            ):
                                self._theater_legacy_rename_targets[alias_old] = (
                                    migrated_legacy_entry
                                )
                            else:
                                self._theater_legacy_rename_targets.pop(alias_old, None)
                        self._theater_legacy_rename_targets[key] = migrated_legacy_entry
                    else:
                        self._drop_legacy_rename_targets_for_locked(key)
                    break
            _run_release_hooks(target_expire_hooks)
        _run_release_hooks(hooks)
        return released

    def _end_theater_session_locked(
        self,
        *,
        name: str,
        story_id: str,
        session_id: str,
        lifecycle: int,
        activity_claim_id: str,
        current: float,
        ttl_seconds: float,
        include_isolated: bool,
        hooks: list[Callable[[], None]],
    ) -> None:
        identity = (story_id, session_id)
        self._prune_theater_tombstones_locked(current, ttl_seconds)
        if session_id:
            ended_ttl = ttl_seconds
            affected_claims: set[str] = set()
            claim_terminated_ttl: dict[str, float] = {}

            def _record_claim_ttl(cid: str, lease_obj: TakeoverLease | None) -> None:
                nonlocal ended_ttl
                eff = (
                    lease_obj.ttl_seconds
                    if lease_obj is not None and lease_obj.ttl_seconds is not None
                    else ttl_seconds
                )
                eff = max(ttl_seconds, eff)
                prev = claim_terminated_ttl.get(cid)
                if prev is None or eff > prev:
                    claim_terminated_ttl[cid] = eff
                if eff > ended_ttl:
                    ended_ttl = eff

            # 1. Inspect every active (char_key, claim_id) entry using its per-lease scope
            #    (falling back to legacy per-claim session scope when unset).
            all_pairs: set[tuple[str, str]] = set(self._theater_claim_leases.keys()) | set(
                self._theater_lease_sessions.keys()
            )
            for char_key, claims in self._theater_activity_claims.items():
                for cid in claims:
                    all_pairs.add((char_key, cid))

            for char_key, cid in list(all_pairs):
                owned = self._theater_pair_session_scope_locked(char_key, cid)
                matches_ended = (
                    owned is not None and owned[:2] == identity and owned[2] <= lifecycle
                )
                matches_caller_unbound = (
                    bool(activity_claim_id)
                    and cid == activity_claim_id
                    and owned is None
                    and (not name or char_key == name)
                )
                if not matches_ended and not matches_caller_unbound:
                    continue
                lease_obj = self._theater_claim_leases.get((char_key, cid))
                if (
                    lease_obj is not None
                    and lease_obj.is_live
                    and not include_isolated
                    and lease_obj._isolated
                ):
                    continue
                _record_claim_ttl(cid, lease_obj)
                affected_claims.add(cid)
                pair_ttl = (
                    max(ttl_seconds, lease_obj.ttl_seconds)
                    if lease_obj is not None and lease_obj.ttl_seconds is not None
                    else ttl_seconds
                )
                terminated_pair = self._terminate_theater_claim_locked(
                    cid,
                    LeasePhase.RELEASED,
                    hooks,
                    character_name=char_key,
                    include_isolated=include_isolated,
                )
                popped_pair = False
                claims = self._theater_activity_claims.get(char_key)
                if claims is not None and cid in claims:
                    claims.pop(cid, None)
                    if not claims:
                        self._theater_activity_claims.pop(char_key, None)
                    popped_pair = True
                self._theater_lease_sessions.pop((char_key, cid), None)
                self._record_released_char_claim_locked(
                    char_key,
                    cid,
                    current,
                    pair_ttl,
                    released_active=bool(terminated_pair or popped_pair),
                )

            # 2. Also handle any claim in legacy _theater_claim_sessions without an active pair.
            for cid, owned in list(self._theater_claim_sessions.items()):
                if owned[:2] == identity and owned[2] <= lifecycle:
                    affected_claims.add(cid)
                    claim_terminated_ttl.setdefault(cid, ttl_seconds)

            # 3. Record tombstones only for claims that have no surviving live leases on other
            #    characters/sessions (preserving peer characters sharing claim_id).
            for cid in affected_claims:
                self._evict_expired_theater_claim_locked(cid, current, ttl_seconds, hooks)
                self._sync_claim_session_locked(cid)
                if not self._has_live_theater_claim_locked(cid):
                    self._theater_claim_sessions.pop(cid, None)
                    self._record_released_claim_locked(
                        cid, current, claim_terminated_ttl.get(cid, ttl_seconds)
                    )

            # 4. If the caller supplied activity_claim_id with no live remaining leases and no
            #    unrelated session bound to it, tombstone that claim as well.
            if activity_claim_id and activity_claim_id not in affected_claims:
                self._evict_expired_theater_claim_locked(
                    activity_claim_id, current, ttl_seconds, hooks
                )
                self._sync_claim_session_locked(activity_claim_id)
                owned_caller = self._theater_claim_sessions.get(activity_claim_id)
                if (
                    owned_caller is None
                    or (owned_caller[:2] == identity and owned_caller[2] <= lifecycle)
                ) and not self._has_live_theater_claim_locked(activity_claim_id):
                    self._theater_claim_sessions.pop(activity_claim_id, None)
                    self._record_released_claim_locked(activity_claim_id, current, ttl_seconds)
                elif name:
                    char_lease = self._theater_claim_leases.get((name, activity_claim_id))
                    char_claims = self._theater_activity_claims.get(name)
                    if (
                        (char_lease is None or not char_lease.is_live)
                        and (char_claims is None or activity_claim_id not in char_claims)
                    ):
                        self._record_released_char_claim_locked(
                            name,
                            activity_claim_id,
                            current,
                            ttl_seconds,
                            released_active=False,
                        )

            # 5. Terminate legacy unowned theater signals matching this session.
            for legacy_name, owned in list(self._theater_legacy_sessions.items()):
                if owned[:2] == identity and owned[2] <= lifecycle:
                    legacy_lease = self._theater_legacy_leases.get(legacy_name)
                    if (
                        legacy_lease is not None
                        and legacy_lease.is_live
                        and not include_isolated
                        and legacy_lease._isolated
                    ):
                        continue
                    if (
                        legacy_lease is not None
                        and legacy_lease.ttl_seconds is not None
                        and legacy_lease.ttl_seconds > ended_ttl
                    ):
                        ended_ttl = legacy_lease.ttl_seconds
                    self._theater_last_activity.pop(legacy_name, None)
                    self._theater_legacy_sessions.pop(legacy_name, None)
                    self._terminate_theater_legacy_locked(
                        legacy_name,
                        LeasePhase.RELEASED,
                        hooks,
                        include_isolated=include_isolated,
                    )
                    self._drop_legacy_rename_targets_for_locked(legacy_name)

            self._record_ended_session_locked(identity, lifecycle, current, ended_ttl)
            return

        # Ended payload without session_id: fall back to claim or legacy character release.
        if activity_claim_id:
            claim_ttl = self._claim_tombstone_ttl_locked(
                activity_claim_id,
                ttl_seconds,
                include_isolated=include_isolated,
            )
            released_char_ttls: dict[str, float] = {}
            for (char_key, cid), existing_lease in self._theater_claim_leases.items():
                if cid != activity_claim_id:
                    continue
                if existing_lease.is_live and not include_isolated and existing_lease._isolated:
                    continue
                eff = (
                    existing_lease.ttl_seconds
                    if existing_lease.ttl_seconds is not None
                    else ttl_seconds
                )
                released_char_ttls[char_key] = max(ttl_seconds, eff)
            self._terminate_theater_claim_locked(
                activity_claim_id,
                LeasePhase.RELEASED,
                hooks,
                include_isolated=include_isolated,
            )
            for char_key, claims in list(self._theater_activity_claims.items()):
                if activity_claim_id not in claims:
                    continue
                surviving = self._theater_claim_leases.get((char_key, activity_claim_id))
                if (
                    surviving is not None
                    and surviving.is_live
                    and not include_isolated
                    and surviving._isolated
                ):
                    continue
                claims.pop(activity_claim_id, None)
                self._theater_lease_sessions.pop((char_key, activity_claim_id), None)
                if not claims:
                    self._theater_activity_claims.pop(char_key, None)
                released_char_ttls.setdefault(char_key, ttl_seconds)
            self._evict_expired_theater_claim_locked(
                activity_claim_id, current, ttl_seconds, hooks
            )
            self._sync_claim_session_locked(activity_claim_id)
            if not self._has_live_theater_claim_locked(activity_claim_id):
                self._theater_claim_sessions.pop(activity_claim_id, None)
                self._record_released_claim_locked(activity_claim_id, current, claim_ttl)
            else:
                for char_key, char_ttl in released_char_ttls.items():
                    self._record_released_char_claim_locked(
                        char_key, activity_claim_id, current, char_ttl
                    )
        elif name:
            self._release_legacy_theater_locked(
                name,
                current,
                ttl_seconds,
                hooks,
                include_isolated=include_isolated,
            )

    def end_theater_session(
        self,
        story_id: str,
        session_id: str,
        lifecycle: int,
        *,
        character_name: Any = "",
        activity_claim_id: str = "",
        include_isolated: bool = True,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Terminate theater leases bound to ``(story_id, session_id)`` up to ``lifecycle`` and fence replays."""
        name = self._theater_key(character_name)
        story = self._theater_key(story_id)
        session = self._theater_key(session_id)
        if not name and not session and not activity_claim_id:
            return False
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._end_theater_session_locked(
                name=name,
                story_id=story,
                session_id=session,
                lifecycle=lifecycle,
                activity_claim_id=activity_claim_id,
                current=current,
                ttl_seconds=ttl_seconds,
                include_isolated=include_isolated,
                hooks=hooks,
            )
        _run_release_hooks(hooks)
        return True

    def mark_theater_activity(
        self,
        character_name: Any,
        *,
        now: float | None = None,
        activity_claim_id: str = "",
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
        include_isolated: bool = False,
    ) -> bool:
        """Record active theater driving for ``character_name`` (legacy + claim-aware)."""
        key = self._theater_key(character_name)
        if key:
            self._preflush_expired_theater_slot(
                key,
                activity_claim_id,
                now=now,
                default_ttl_seconds=ttl_seconds,
            )
        hooks: list[Callable[[], None]] = []
        remaining_expire_hooks: list[Callable[[], None]] = []
        lease: TakeoverLease | None = None
        result = False
        with self._lock:
            current = time.monotonic() if now is None else now
            if key:
                self._expire_theater_slot_locked(
                    key, activity_claim_id, current, ttl_seconds, remaining_expire_hooks
                )
            if not remaining_expire_hooks:
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                if activity_claim_id and self._is_claim_released_locked(key, activity_claim_id):
                    result = False
                elif key:
                    lease = self._upsert_theater_lease_locked(
                        key,
                        claim_id=activity_claim_id,
                        current=current,
                        ttl_seconds=None,
                        default_ttl_seconds=ttl_seconds,
                        payload=None,
                        initial_hooks=[],
                        session_scope=None,
                        hooks=hooks,
                        preserve_same_holder=True,
                        isolated=False,
                        respect_isolated=not include_isolated,
                    )
                    result = lease is not None
        if remaining_expire_hooks:
            _run_release_hooks(remaining_expire_hooks)
            return False
        if hooks:
            _run_release_hooks(hooks)
            if lease is not None:
                with self._lock:
                    result = lease.is_live and self._is_current_holder_locked(lease)
        return result

    def clear_theater_activity(
        self,
        character_name: Any,
        *,
        activity_claim_id: str = "",
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
        include_isolated: bool = False,
    ) -> None:
        """Release one theater claim (recording a tombstone) or the legacy unowned signal."""
        self.release_theater_claim(
            character_name,
            activity_claim_id=activity_claim_id,
            scope="claim",
            include_isolated=include_isolated,
            now=now,
            ttl_seconds=ttl_seconds,
        )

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
            self._theater_released_char_claims.clear()
            self._theater_released_char_claim_tokens.clear()
            self._clear_claim_lineages_locked()
            self._theater_legacy_rename_targets.clear()
            self._theater_claim_sessions.clear()
            self._theater_lease_sessions.clear()
            self._theater_legacy_sessions.clear()
            self._theater_ended_sessions.clear()
            self._theater_released_claim_expiries.clear()
            self._theater_released_char_claim_expiries.clear()
            self._theater_ended_session_expiries.clear()
            self._reset_min_generation = self._generation
        _run_release_hooks(hooks)
        return released

    def is_theater_active(
        self,
        character_name: Any,
        *,
        now: float | None = None,
        ttl_seconds: float = THEATER_ACTIVITY_TTL_SECONDS,
    ) -> bool:
        """Return True while ``character_name`` has a live non-expired theater claim or legacy signal."""
        key = self._theater_key(character_name)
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
                    if owner == claim_id:
                        continue
                    owned = self._theater_pair_session_scope_locked(char_key, owner)
                    if owned != scope:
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
        include_isolated: bool = False,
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
                self._end_theater_session_locked(
                    name=name,
                    story_id=story_id,
                    session_id=session_id,
                    lifecycle=lifecycle,
                    activity_claim_id=activity_claim_id,
                    current=current,
                    ttl_seconds=ttl_seconds,
                    include_isolated=include_isolated,
                    hooks=hooks,
                )
            _run_release_hooks(hooks)
            return True

        self._preflush_expired_theater_slot(
            name,
            activity_claim_id,
            now=now,
            default_ttl_seconds=ttl_seconds,
        )

        remaining_expire_hooks: list[Callable[[], None]] = []
        claimed = False
        lease: TakeoverLease | None = None
        with self._lock:
            current = time.monotonic() if now is None else now
            self._expire_theater_slot_locked(
                name, activity_claim_id, current, ttl_seconds, remaining_expire_hooks
            )
            if not remaining_expire_hooks:
                self._prune_theater_tombstones_locked(current, ttl_seconds)
                ended = self._theater_ended_sessions.get(identity) if session_id else None
                if ended and lifecycle <= ended[0]:
                    return False
                if activity_claim_id and self._is_claim_released_locked(name, activity_claim_id):
                    return False
                lease = self._upsert_theater_lease_locked(
                    name,
                    claim_id=activity_claim_id,
                    current=current,
                    ttl_seconds=None,
                    default_ttl_seconds=ttl_seconds,
                    payload=None,
                    initial_hooks=[],
                    session_scope=scope if session_id else None,
                    hooks=hooks,
                    preserve_same_holder=True,
                    isolated=False,
                    respect_isolated=not include_isolated,
                )
                claimed = lease is not None
        if remaining_expire_hooks:
            _run_release_hooks(remaining_expire_hooks)
            return False
        if hooks:
            _run_release_hooks(hooks)
            if lease is not None:
                with self._lock:
                    claimed = lease.is_live and self._is_current_holder_locked(lease)
        return claimed

    # ------------------------------------------------------------------
    # Bidirectional legacy slot sync helpers (GAME / VISIT / ICEBREAKER)
    # ------------------------------------------------------------------

    def _sync_legacy_exclusive_locked(
        self,
        character_key: str,
        kind: TakeoverKind,
        *,
        active: bool,
        draining: bool,
        phase: LeasePhase,
        owner_id: str,
        state: dict,
        hooks: list[Callable[[], None]],
        ttl_seconds: float | None = None,
        now: float | None = None,
    ) -> None:
        current = time.monotonic() if now is None else now
        if not active and not draining:
            self._reconcile_legacy_exclusive_locked(character_key, hooks)
            return

        existing = self._exclusive_leases.get(character_key)
        if existing is not None and existing.is_live and existing.kind is not kind:
            self._reconcile_legacy_exclusive_locked(character_key, hooks)
            existing = self._exclusive_leases.get(character_key)
        if existing is not None and existing.is_live and self._is_expired_locked(existing, current):
            self._exclusive_leases.pop(character_key, None)
            existing.phase = LeasePhase.EXPIRED
            self._clear_legacy_slots_for_lease_locked(existing)
            hooks.extend(self._pop_hooks_locked(existing))
            bound = existing.payload.get("state")
            self._promote_remaining_legacy_exclusive_locked(
                character_key,
                exclude_state=bound if isinstance(bound, dict) else None,
                current=current,
            )
            existing = self._exclusive_leases.get(character_key)

        if existing is not None and existing.is_live:
            if not existing._legacy_managed:
                if existing.kind is kind and (
                    existing.payload.get("state") is state
                    or (
                        "state" not in existing.payload
                        and existing.owner_id
                        and existing.owner_id == owner_id
                    )
                ):
                    if "state" not in existing.payload:
                        existing.payload["state"] = state
                    if kind is TakeoverKind.ICEBREAKER and isinstance(state, dict):
                        state["_last_activity_monotonic"] = (
                            self._resolve_icebreaker_state_activity_monotonic_locked(
                                state, existing.last_refreshed_at
                            )
                        )
                    return
                logger.warning(
                    "legacy %s slot write skipped lease overwrite for %r: explicit %s lease held",
                    kind.value,
                    character_key,
                    existing.kind.value,
                )
                return
            if existing.kind is not kind:
                logger.warning(
                    "legacy %s slot write skipped lease overwrite for %r: active %s lease held",
                    kind.value,
                    character_key,
                    existing.kind.value,
                )
                return
            if (
                existing.payload.get("state") is state
                and not existing._explicit_draining
            ):
                existing.owner_id = owner_id
                existing.phase = phase
                existing.ttl_seconds = ttl_seconds
                refreshed_at = (
                    self._resolve_icebreaker_state_activity_monotonic_locked(state, current)
                    if kind is TakeoverKind.ICEBREAKER
                    else current
                )
                existing.last_refreshed_at = refreshed_at
                if kind is TakeoverKind.ICEBREAKER and isinstance(state, dict):
                    state["_last_activity_monotonic"] = refreshed_at
                return
            existing.phase = LeasePhase.REVOKED
            hooks.extend(self._pop_hooks_locked(existing))

        refreshed_at = (
            self._resolve_icebreaker_state_activity_monotonic_locked(state, current)
            if kind is TakeoverKind.ICEBREAKER
            else current
        )
        if kind is TakeoverKind.ICEBREAKER and isinstance(state, dict):
            state["_last_activity_monotonic"] = refreshed_at
        lease = TakeoverLease(
            lease_id=uuid.uuid4().hex,
            lanlan_name=character_key,
            kind=kind,
            mode=LeaseMode.EXCLUSIVE,
            priority=TAKEOVER_KIND_PRIORITIES[kind],
            owner_id=owner_id,
            generation=self._next_generation_locked(),
            phase=phase,
            ttl_seconds=ttl_seconds,
            last_refreshed_at=refreshed_at,
            payload={"state": state},
            _registry=self,
            _legacy_managed=True,
        )
        self._exclusive_leases[character_key] = lease

    def _set_game_state(self, key: tuple[str, str], state: dict) -> None:
        character_key = self._exact_key(key[0] if isinstance(key, tuple) and key else "")
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._game_states[key] = state
            if character_key:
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
                    character_key,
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
        character_key = self._exact_key(key[0] if isinstance(key, tuple) and key else "")
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if key not in self._game_states:
                raise KeyError(key)
            removed = self._game_states.pop(key)
            if character_key:
                existing = self._exclusive_leases.get(character_key)
                if (
                    existing is not None
                    and not existing._legacy_managed
                    and existing.kind is TakeoverKind.GAME
                    and existing.is_live
                    and existing.payload.get("state") is removed
                ):
                    self._exclusive_leases.pop(character_key, None)
                    existing.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(existing))
                else:
                    self._reconcile_legacy_exclusive_locked(character_key, hooks)
                self._promote_remaining_legacy_exclusive_locked(character_key)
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
        character_key = self._exact_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            self._visit_states[character_key] = state
            if character_key:
                is_active = isinstance(state, dict) and bool(state.get("visit_route_active"))
                phase = (
                    LeasePhase.RESERVED
                    if isinstance(state, dict) and state.get("phase") == "pending"
                    else LeasePhase.ACTIVE
                )
                owner = str(state.get("visit_id") or "") if isinstance(state, dict) else ""
                self._sync_legacy_exclusive_locked(
                    character_key,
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
        character_key = self._exact_key(key)
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if character_key not in self._visit_states:
                raise KeyError(key)
            removed = self._visit_states.pop(character_key)
            existing = self._exclusive_leases.get(character_key)
            if (
                existing is not None
                and existing.kind is TakeoverKind.VISIT
                and existing.is_live
                and (
                    existing._legacy_managed
                    or existing.payload.get("state") is removed
                )
            ):
                self._exclusive_leases.pop(character_key, None)
                existing.phase = LeasePhase.RELEASED
                hooks.extend(self._pop_hooks_locked(existing))
            self._promote_remaining_legacy_exclusive_locked(character_key)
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

    def _set_icebreaker_state(
        self,
        key: str,
        state: dict,
        *,
        now: float | None = None,
    ) -> None:
        ice_key = self._icebreaker_key(key)
        current = time.monotonic() if now is None else now
        hooks: list[Callable[[], None]] = []
        with self._lock:
            if ice_key:
                self._evict_expired_icebreaker_for_key_locked(ice_key, current, hooks)
            self._icebreaker_states[key] = state
            if ice_key:
                is_active = isinstance(state, dict) and bool(state.get("icebreaker_active"))
                owner = str(state.get("session_id") or "") if isinstance(state, dict) else ""
                ice_ttl = self._resolve_icebreaker_state_ttl_locked(state)
                self._sync_legacy_exclusive_locked(
                    ice_key,
                    TakeoverKind.ICEBREAKER,
                    active=is_active,
                    draining=False,
                    phase=LeasePhase.ACTIVE,
                    owner_id=owner,
                    state=state,
                    hooks=hooks,
                    ttl_seconds=ice_ttl,
                    now=current,
                )
                if is_active:
                    # Anchor monotonic activity immediately even if another exclusive
                    # lease (e.g. GAME) currently shadows this compat write, so the
                    # entry ages out on schedule rather than resurrecting fresh later.
                    state["_last_activity_monotonic"] = (
                        self._resolve_icebreaker_state_activity_monotonic_locked(
                            state, current
                        )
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
                existing = self._exclusive_leases.get(ice_key)
                if (
                    existing is not None
                    and not existing._legacy_managed
                    and existing.kind is TakeoverKind.ICEBREAKER
                    and existing.is_live
                    and existing.payload.get("state") is removed
                ):
                    self._exclusive_leases.pop(ice_key, None)
                    existing.phase = LeasePhase.RELEASED
                    hooks.extend(self._pop_hooks_locked(existing))
                else:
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
        character_name: str,
        *,
        state: dict | None = None,
        now: float | None = None,
    ) -> bool:
        """Refresh the active, non-expired ICEBREAKER lease if bound to ``state`` (when given)."""
        ice_key = self._icebreaker_key(character_name)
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
                        self._promote_remaining_legacy_exclusive_locked(ice_key, current=current)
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
            self._theater_released_char_claims.clear()
            self._theater_released_char_claim_tokens.clear()
            self._clear_claim_lineages_locked()
            self._theater_legacy_rename_targets.clear()
            self._theater_claim_sessions.clear()
            self._theater_lease_sessions.clear()
            self._theater_legacy_sessions.clear()
            self._theater_ended_sessions.clear()
            self._theater_released_claim_expiries.clear()
            self._theater_released_char_claim_expiries.clear()
            self._theater_ended_session_expiries.clear()
            self._reset_min_generation = self._generation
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
        self._registry._evict_expired_icebreaker_for_key(key)
        with self._registry._lock:
            return self._registry._icebreaker_states[key]

    def get(self, key: str, default: Any = None) -> Any:
        self._registry._evict_expired_icebreaker_for_key(key)
        with self._registry._lock:
            return self._registry._icebreaker_states.get(key, default)

    def __setitem__(self, key: str, value: dict) -> None:
        self._registry._set_icebreaker_state(key, value)

    def __delitem__(self, key: str) -> None:
        self._registry._del_icebreaker_state(key)

    def pop(self, key: str, default: Any = _MISSING) -> Any:
        self._registry._evict_expired_icebreaker_for_key(key)
        try:
            return self._registry._del_icebreaker_state(key)
        except KeyError:
            if default is _MISSING:
                raise
            return default

    def __iter__(self) -> Iterator[str]:
        self._registry._evict_all_expired_icebreakers()
        with self._registry._lock:
            keys = list(self._registry._icebreaker_states.keys())
        return iter(keys)

    def __len__(self) -> int:
        self._registry._evict_all_expired_icebreakers()
        with self._registry._lock:
            return len(self._registry._icebreaker_states)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._registry._evict_expired_icebreaker_for_key(key)
        with self._registry._lock:
            return key in self._registry._icebreaker_states

    def clear(self) -> None:
        self._registry._clear_icebreaker_states()

    def copy(self) -> dict[str, dict]:
        self._registry._evict_all_expired_icebreakers()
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


def bind_takeover_token_to_lease(
    lease: TakeoverLease,
    token: Any,
    *,
    release_token: Callable[[Any], Any],
    is_token_current: Callable[[Any], bool] | None = None,
    on_released: Callable[[], None] | None = None,
) -> bool:
    """Bind a session takeover token to ``lease`` so abnormal termination unmutes outside the lock.

    When ``lease`` terminates (via release, expiry, revocation, or context-manager
    exit), ``release_token(token)`` runs outside the registry lock iff
    ``is_token_current(token)`` still holds; ``on_released()`` runs only if
    ``release_token(token)`` returns without raising so callers keep the token
    for retry on transient unmute failures. Normal release before lease
    termination is a silent no-op. If ``lease`` has already terminated before
    binding, the cleanup runs immediately outside the lock and ``False`` is
    returned.
    """

    def _cleanup() -> None:
        if is_token_current is not None and not is_token_current(token):
            return
        release_token(token)
        if on_released is not None:
            on_released()

    return lease.add_on_release_hook(_cleanup)


def bind_session_manager_takeover_lease(
    manager: Any,
    token: Any,
    lease: TakeoverLease,
    *,
    is_token_current: Callable[[Any], bool] | None = None,
    on_released: Callable[[], None] | None = None,
) -> bool:
    """Bind a duck-typed ``LLMSessionManager`` and ``TakeoverToken`` to ``lease``.

    Keeps L1 ``utils`` free of L2 ``main_logic`` imports while ensuring abnormal
    lease termination automatically calls ``manager.release_takeover(token)``
    outside the registry lock when ``token`` is still active on ``manager``.
    """
    release_fn = getattr(manager, "release_takeover", None)
    if not callable(release_fn):
        raise TypeError("manager must expose a callable release_takeover(token) method")

    tracks_token_attr = getattr(manager, "_takeover_token", _MISSING) is token

    def _is_current(tok: Any) -> bool:
        if tracks_token_attr and getattr(manager, "_takeover_token", None) is not tok:
            return False
        if is_token_current is not None:
            return bool(is_token_current(tok))
        return True

    return bind_takeover_token_to_lease(
        lease,
        token,
        release_token=release_fn,
        is_token_current=_is_current,
        on_released=on_released,
    )


_DEFAULT_REGISTRY = TakeoverLeaseRegistry()


def get_takeover_lease_registry() -> TakeoverLeaseRegistry:
    """Return the process-wide ``TakeoverLeaseRegistry`` singleton."""
    return _DEFAULT_REGISTRY


__all__ = [
    "ICEBREAKER_IDLE_TTL_SECONDS",
    "THEATER_ACTIVITY_TTL_SECONDS",
    "TAKEOVER_KIND_MODES",
    "TAKEOVER_KIND_PRIORITIES",
    "LeaseMode",
    "LeasePhase",
    "TakeoverConflictError",
    "TakeoverKind",
    "TakeoverLease",
    "TakeoverLeaseRegistry",
    "bind_session_manager_takeover_lease",
    "bind_takeover_token_to_lease",
    "get_takeover_lease_registry",
    "normalize_takeover_kind",
]
