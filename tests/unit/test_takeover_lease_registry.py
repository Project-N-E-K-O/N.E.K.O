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

"""Unit and contract tests for ``utils.takeover_lease`` and legacy route-state sync."""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from tests.fake_clock import patch_module_clock
from utils import (
    external_route_registry,
    game_route_state,
    icebreaker_route_state,
    takeover_lease,
    theater_activity,
    visit_route_state,
)
from utils.takeover_lease import (
    ICEBREAKER_IDLE_TTL_SECONDS,
    THEATER_ACTIVITY_TTL_SECONDS,
    LeaseMode,
    LeasePhase,
    TakeoverConflictError,
    TakeoverKind,
    TakeoverLeaseRegistry,
    bind_session_manager_takeover_lease,
    get_takeover_lease_registry,
    normalize_takeover_kind,
)


@pytest.fixture
def isolated_registry() -> TakeoverLeaseRegistry:
    """Provide a fresh isolated registry instance."""
    return TakeoverLeaseRegistry()


@pytest.fixture
def clean_global_registry():
    """Ensure the process-wide registry starts and ends clean around tests."""
    reg = get_takeover_lease_registry()
    reg.reset()
    try:
        yield reg
    finally:
        reg.reset()


# ---------------------------------------------------------------------------
# 1. EXCLUSIVE mutual exclusion, supersede, and phase transitions (M1 guard)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first_kind", "second_kind"),
    [
        (TakeoverKind.GAME, TakeoverKind.VISIT),
        (TakeoverKind.VISIT, TakeoverKind.GAME),
        (TakeoverKind.GAME, TakeoverKind.ICEBREAKER),
        (TakeoverKind.VISIT, TakeoverKind.ICEBREAKER),
        (TakeoverKind.ICEBREAKER, TakeoverKind.GAME),
    ],
)
def test_exclusive_kinds_reject_cross_kind_coexistence(
    isolated_registry: TakeoverLeaseRegistry,
    first_kind: TakeoverKind,
    second_kind: TakeoverKind,
):
    """Cross-kind EXCLUSIVE acquisitions for the same character must raise TakeoverConflictError."""
    lease = isolated_registry.acquire("Lan", first_kind, owner_id="owner-1")
    assert lease.mode is LeaseMode.EXCLUSIVE
    assert lease.phase is LeasePhase.ACTIVE

    with pytest.raises(TakeoverConflictError) as exc_info:
        isolated_registry.acquire("Lan", second_kind, owner_id="owner-2")

    assert exc_info.value.lanlan_name == "Lan"
    assert exc_info.value.requested_kind is second_kind
    assert exc_info.value.blocking_kind is first_kind
    assert exc_info.value.blocking_owner_id == "owner-1"
    assert isolated_registry.get_exclusive_lease("Lan") is lease

    # Different characters remain completely independent.
    other = isolated_registry.acquire("Yui", second_kind, owner_id="owner-other")
    assert other.kind is second_kind
    assert isolated_registry.is_active("Yui", kind=second_kind) is True


def test_same_kind_supersede_revokes_previous_and_runs_hooks_outside_lock(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Same-kind supersede marks the old lease REVOKED and invokes its hooks unlocked."""
    observed: list[tuple[str, bool]] = []

    def _on_first_release() -> None:
        observed.append(("first", isolated_registry._lock.locked()))

    first = isolated_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="sess-1",
        on_release=_on_first_release,
    )
    second = isolated_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="sess-2",
        allow_same_kind_supersede=True,
    )

    assert first.phase is LeasePhase.REVOKED
    assert second.phase is LeasePhase.ACTIVE
    assert second.generation > first.generation
    assert observed == [("first", False)]
    # Releasing the stale handle must be a no-op and leave second intact.
    assert first.release() is False
    assert isolated_registry.get_exclusive_lease("Lan") is second

    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            TakeoverKind.GAME,
            owner_id="sess-3",
            allow_same_kind_supersede=False,
        )


def test_phase_transitions_reserved_draining_released_and_stale_handle_safety(
    isolated_registry: TakeoverLeaseRegistry,
):
    """RESERVED -> DRAINING -> RELEASED updates is_active/is_locked accurately."""
    lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.VISIT,
        owner_id="visit-1",
        phase=LeasePhase.RESERVED,
    )
    assert lease.is_active is True
    assert lease.is_locked is True
    assert isolated_registry.is_active("Lan", kind=TakeoverKind.VISIT) is True
    assert isolated_registry.is_locked("Lan", exclude_kind=TakeoverKind.GAME) is True
    assert isolated_registry.is_locked("Lan", exclude_kind=TakeoverKind.VISIT) is False
    assert isolated_registry.is_locked("Lan", exclude_kind="neko_visit") is False

    assert lease.enter_draining() is True
    assert lease.phase is LeasePhase.DRAINING
    assert lease.is_active is False
    assert lease.is_locked is True
    assert isolated_registry.is_active("Lan", kind=TakeoverKind.VISIT) is False
    assert isolated_registry.is_locked("Lan") is True

    # While DRAINING, another EXCLUSIVE kind is still blocked.
    with pytest.raises(TakeoverConflictError) as exc_info:
        isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-1")
    assert exc_info.value.blocking_kind is TakeoverKind.VISIT

    assert lease.release() is True
    assert lease.phase is LeasePhase.RELEASED
    assert isolated_registry.is_locked("Lan") is False
    assert lease.release() is False
    assert lease.enter_draining() is False
    assert lease.refresh() is False


@pytest.mark.asyncio
async def test_raii_sync_and_async_context_managers_release_on_exception(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Both ``with`` and ``async with`` release the lease and fire hooks on error."""
    fired: list[str] = []

    with pytest.raises(RuntimeError, match="sync boom"):
        with isolated_registry.acquire(
            "Lan",
            TakeoverKind.GAME,
            owner_id="g-sync",
            on_release=lambda: fired.append("sync"),
        ) as lease:
            assert isolated_registry.is_active("Lan", kind=TakeoverKind.GAME) is True
            raise RuntimeError("sync boom")

    assert lease.phase is LeasePhase.RELEASED
    assert isolated_registry.is_active("Lan") is False
    assert fired == ["sync"]

    with pytest.raises(RuntimeError, match="async boom"):
        async with isolated_registry.acquire(
            "Lan",
            TakeoverKind.VISIT,
            owner_id="v-async",
            on_release=lambda: fired.append("async"),
        ) as async_lease:
            assert isolated_registry.is_active("Lan", kind=TakeoverKind.VISIT) is True
            raise RuntimeError("async boom")

    assert async_lease.phase is LeasePhase.RELEASED
    assert isolated_registry.is_active("Lan") is False
    assert fired == ["sync", "async"]


# ---------------------------------------------------------------------------
# 2. Release hook isolation & unlocked execution (#357 #2)
# ---------------------------------------------------------------------------


def test_release_hooks_run_outside_lock_and_isolate_failures(
    isolated_registry: TakeoverLeaseRegistry,
):
    """A failing release hook must not prevent subsequent hooks or deadlock re-entrant calls."""
    calls: list[str] = []

    lease = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-1")

    def _boom() -> None:
        assert isolated_registry._lock.locked() is False
        calls.append("boom")
        raise RuntimeError("hook failure")

    def _reentrant_check() -> None:
        assert isolated_registry._lock.locked() is False
        assert isolated_registry.is_active("Lan") is False
        # Re-acquiring inside a release hook must work without deadlocking.
        follow_up = isolated_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v-follow")
        calls.append(f"reacquired:{follow_up.kind.value}")

    assert lease.add_on_release_hook(_boom) is True
    assert lease.add_on_release_hook(_reentrant_check) is True

    assert lease.release() is True
    assert calls == ["boom", "reacquired:visit"]

    # Adding a hook to an already-released lease runs immediately outside the lock.
    late: list[bool] = []
    added = lease.add_on_release_hook(lambda: late.append(isolated_registry._lock.locked()))
    assert added is False
    assert late == [False]


# ---------------------------------------------------------------------------
# 3. TTL expiry for EXCLUSIVE leases
# ---------------------------------------------------------------------------


def test_exclusive_ttl_refresh_and_lazy_expiry_eviction(
    isolated_registry: TakeoverLeaseRegistry,
):
    """TTL-bounded EXCLUSIVE leases stay alive across refreshes and expire lazily."""
    expired_hooks: list[str] = []
    lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="g-ttl",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: expired_hooks.append("expired"),
    )

    assert isolated_registry.is_active("Lan", kind=TakeoverKind.GAME, now=109.0) is True
    assert lease.refresh(now=108.0) is True
    assert isolated_registry.is_active("Lan", kind=TakeoverKind.GAME, now=117.0) is True

    # At now=118.0 (10s after refresh at 108.0), lease expires lazily and fires hook.
    assert isolated_registry.is_active("Lan", kind=TakeoverKind.GAME, now=118.0) is False
    assert lease.phase is LeasePhase.EXPIRED
    assert expired_hooks == ["expired"]

    # A new EXCLUSIVE kind can now acquire cleanly.
    replacement = isolated_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v-new", now=118.0)
    assert replacement.is_active is True


# ---------------------------------------------------------------------------
# 4. BARRIER synchronous semantics & external_route_registry sync
# ---------------------------------------------------------------------------


def test_character_mutation_barrier_blocks_all_exclusive_and_syncs_with_registry(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """CHARACTER_MUTATION barriers are synchronous, block all EXCLUSIVE acquires, and sync with _mutating_characters."""
    external_route_registry.begin_character_mutation("Old", "New")
    assert external_route_registry._mutating_characters == {"Old", "New"}
    assert clean_global_registry.has_barrier("Old") is True
    assert clean_global_registry.has_barrier("New") is True
    assert external_route_registry.is_external_route_locked("Old", exclude_kind="game") is True
    assert external_route_registry.is_external_route_locked("New", exclude_kind="neko_visit") is True

    for kind in (TakeoverKind.GAME, TakeoverKind.VISIT, TakeoverKind.ICEBREAKER):
        with pytest.raises(TakeoverConflictError) as exc_info:
            clean_global_registry.acquire("Old", kind, owner_id="blocked")
        assert exc_info.value.blocking_kind is TakeoverKind.CHARACTER_MUTATION

    external_route_registry.end_character_mutation("Old", "New")
    assert external_route_registry._mutating_characters == set()
    assert clean_global_registry.has_barrier("Old") is False
    assert external_route_registry.is_external_route_locked("Old") is False

    # Mutating _mutating_characters directly also stays synchronized.
    external_route_registry._mutating_characters.add("Direct")
    assert clean_global_registry.has_barrier("Direct") is True
    external_route_registry._mutating_characters.clear()
    assert clean_global_registry.has_barrier("Direct") is False


def test_explicit_native_lease_reflected_in_external_route_locked(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Explicit TakeoverLeaseRegistry.acquire() leases lock external_route_registry appropriately."""
    external_route_registry._reset_for_tests()
    lease = clean_global_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v-native")
    assert external_route_registry.is_external_route_locked("Lan") is True
    assert external_route_registry.is_external_route_locked("Lan", exclude_kind="game") is True
    assert external_route_registry.is_external_route_locked("Lan", exclude_kind="visit") is False
    assert external_route_registry.is_external_route_locked("Lan", exclude_kind="neko_visit") is False

    lease.release()
    assert external_route_registry.is_external_route_locked("Lan") is False


# ---------------------------------------------------------------------------
# 5. THEATER SHARED_TTL coexistence, tombstones, and shared backing dicts
# ---------------------------------------------------------------------------


def test_theater_coexists_with_exclusive_and_shares_backing_dicts(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """THEATER shares identity with theater_activity dicts and coexists with EXCLUSIVE routes."""
    assert theater_activity._last_activity is clean_global_registry._theater_last_activity
    assert theater_activity._activity_claims is clean_global_registry._theater_activity_claims
    assert theater_activity._released_claims is clean_global_registry._theater_released_claims
    assert theater_activity._claim_sessions is clean_global_registry._theater_claim_sessions
    assert theater_activity._legacy_sessions is clean_global_registry._theater_legacy_sessions
    assert theater_activity._ended_sessions is clean_global_registry._theater_ended_sessions

    game_lease = clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-1")
    theater_hooks: list[str] = []
    t_lease_a = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-a",
        now=1000.0,
        on_release=lambda: theater_hooks.append("win-a"),
    )
    t_lease_b = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-b",
        now=1000.0,
        on_release=lambda: theater_hooks.append("win-b"),
    )

    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.GAME) is True
    assert theater_activity.is_theater_active("Lan", now=1050.0) is True
    assert set(theater_activity._activity_claims["Lan"]) == {"win-a", "win-b"}
    assert clean_global_registry.get_active_kinds("Lan", now=1050.0) == (
        TakeoverKind.GAME,
        TakeoverKind.THEATER,
    )

    # Heartbeat refresh for same claim must not prematurely trigger its release hook.
    assert theater_activity.mark_theater_activity("Lan", now=1060.0, activity_claim_id="win-a") is True
    assert theater_hooks == []

    # Releasing win-a fires its hook and fences late re-acquires, while win-b stays active.
    assert t_lease_a.release(now=1065.0) is True
    assert theater_hooks == ["win-a"]
    assert theater_activity.is_theater_active("Lan", now=1065.0) is True
    assert theater_activity.mark_theater_activity("Lan", now=1070.0, activity_claim_id="win-a") is False
    with pytest.raises(TakeoverConflictError):
        clean_global_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-a", now=1070.0)

    # Releasing game does not touch theater; theater does not lock out VISIT acquisition.
    game_lease.release()
    assert clean_global_registry.is_locked("Lan") is False
    assert clean_global_registry.has_blocking_activity("Lan", now=1070.0) is True
    assert clean_global_registry.has_blocking_activity("Lan", include_theater=False, now=1070.0) is False
    visit_lease = clean_global_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v-1")
    assert visit_lease.is_active is True

    # Tombstone expires after 5 * TTL.
    later = 1065.0 + THEATER_ACTIVITY_TTL_SECONDS * 5 + 1.0
    assert theater_activity.is_theater_active("Lan", now=later) is False
    assert t_lease_b.phase is LeasePhase.EXPIRED
    assert theater_hooks == ["win-a", "win-b"]
    assert theater_activity.mark_theater_activity("Lan", now=later, activity_claim_id="win-a") is True

    # clear_all_theater_activity clears in place without breaking dict identity.
    theater_activity.clear_all_theater_activity()
    assert theater_activity._last_activity is clean_global_registry._theater_last_activity
    assert theater_activity._activity_claims == {}


# ---------------------------------------------------------------------------
# 6. Bidirectional sync with conftest.py & legacy private tables (M2 guard)
# ---------------------------------------------------------------------------


def test_icebreaker_clear_and_snapshot_restore_sync_with_registry(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Mimics tests/unit/conftest.py:341-351: clear() and update(snapshot) must sync with registry."""
    state = icebreaker_route_state.activate_icebreaker_route("Lan", "ice-1")
    active_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert active_lease is not None
    cleared_hooks: list[str] = []
    active_lease.add_on_release_hook(lambda: cleared_hooks.append("legacy-cleared"))
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.ICEBREAKER) is True

    # While icebreaker is active, an explicit GAME lease acquisition must conflict.
    with pytest.raises(TakeoverConflictError) as exc_info:
        clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-blocked")
    assert exc_info.value.blocking_kind is TakeoverKind.ICEBREAKER

    # Mirror conftest.py:341-351 snapshot -> clear -> verify immediate release -> restore.
    snapshot = dict(icebreaker_route_state._icebreaker_route_states)
    icebreaker_route_state._icebreaker_route_states.clear()

    # clear() must eagerly release the lease and fire hooks BEFORE any lazy query runs.
    assert active_lease.phase is LeasePhase.RELEASED
    assert cleared_hooks == ["legacy-cleared"]
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.ICEBREAKER) is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # A native ICEBREAKER lease must also be cleared by _icebreaker_route_states.clear()
    # so conftest.py:344 prevents cross-test leakage regardless of acquisition path.
    native_hooks: list[str] = []
    native_lease = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.ICEBREAKER,
        owner_id="native-ice",
        on_release=lambda: native_hooks.append("native-cleared"),
    )
    icebreaker_route_state._icebreaker_route_states.clear()
    assert native_lease.phase is LeasePhase.RELEASED
    assert native_hooks == ["native-cleared"]
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # After clear(), another test can freely acquire GAME for "Lan".
    g_lease = clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-next-test")
    assert g_lease.is_active is True
    g_lease.release()

    # Restoring the snapshot re-populates both legacy dict and registry lease.
    icebreaker_route_state._icebreaker_route_states.clear()
    icebreaker_route_state._icebreaker_route_states.update(snapshot)
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is state
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.ICEBREAKER) is True

    # Reverse sync: releasing from the registry drops the legacy slot too.
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert lease is not None
    assert lease.release() is True
    assert icebreaker_route_state.is_icebreaker_route_active("Lan") is False
    assert "Lan" not in icebreaker_route_state._icebreaker_route_states


def test_game_route_state_bidirectional_sync_and_in_place_draining(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """_game_route_states syncs setitem, in-place draining flips, pop, clear, and lock preservation."""
    key = game_route_state._route_state_key("Lan", "soccer")
    state = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-1",
        "game_route_active": True,
        "_takeover_token": object(),
    }
    monkeypatch.setitem(game_route_state._game_route_states, key, state)

    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.GAME) is True
    with pytest.raises(TakeoverConflictError):
        clean_global_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v-blocked")

    # In-place flip to inactive while _takeover_token stays held -> DRAINING.
    state["game_route_active"] = False
    assert game_route_state.is_game_route_active("Lan") is False
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.GAME) is False
    assert clean_global_registry.is_locked("Lan", exclude_kind=TakeoverKind.VISIT) is True
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert lease is not None and lease.phase is LeasePhase.DRAINING

    # Once _takeover_token is popped, the legacy lease reconciles to released.
    state.pop("_takeover_token")
    assert clean_global_registry.is_locked("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # clear() drops all legacy game slots and releases GAME leases.
    game_route_state._game_route_states[key] = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-2",
        "game_route_active": True,
    }
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.GAME) is True
    game_route_state._game_route_states.clear()
    assert game_route_state._game_route_states == {}
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # Preserves existing weak lock registries.
    outer = game_route_state._get_supersede_lock("Lan")
    inner = game_route_state._get_route_lock("Lan", "soccer")
    assert outer is game_route_state._route_supersede_locks["Lan"]
    assert inner is game_route_state._route_state_locks[key]


def test_visit_route_state_bidirectional_sync_and_reset(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """visit_route_state pending/active/in-place flip/finalize/_reset_for_tests stay in sync."""
    state = visit_route_state.activate_visit_route("Lan", phase="pending", visit_id="v-1")
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert lease is not None
    assert lease.phase is LeasePhase.RESERVED
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.VISIT) is True

    # Promoting phase in-place updates lease to ACTIVE on inspection.
    state["phase"] = "active"
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert lease is not None and lease.phase is LeasePhase.ACTIVE

    # In-place inactive flip reconciles lease out of registry.
    state["visit_route_active"] = False
    assert visit_route_state.is_visit_route_active("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # _reset_for_tests clears both legacy dict and registry VISIT lease.
    visit_route_state.activate_visit_route("Lan", phase="active", visit_id="v-2")
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.VISIT) is True
    visit_route_state._reset_for_tests()
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # Reverse sync: releasing registry lease marks visit inactive and drops slot.
    state3 = visit_route_state.activate_visit_route("Lan", phase="active", visit_id="v-3")
    lease3 = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert lease3 is not None
    assert lease3.release() is True
    assert state3["visit_route_active"] is False
    assert visit_route_state.get_visit_route_state("Lan") is None


def test_normalize_takeover_kind_aliases():
    """Verify known kind aliases resolve cleanly and unknown strings return None."""
    assert normalize_takeover_kind("neko_visit") is TakeoverKind.VISIT
    assert normalize_takeover_kind("visit") is TakeoverKind.VISIT
    assert normalize_takeover_kind("game") is TakeoverKind.GAME
    assert normalize_takeover_kind("new_user_icebreaker") is TakeoverKind.ICEBREAKER
    assert normalize_takeover_kind("theater") is TakeoverKind.THEATER
    assert normalize_takeover_kind("character_mutation") is TakeoverKind.CHARACTER_MUTATION
    assert normalize_takeover_kind("unknown_kind") is None
    assert normalize_takeover_kind(None) is None


# ---------------------------------------------------------------------------
# 7. Multithreaded mutual exclusion stress check
# ---------------------------------------------------------------------------


def test_multithreaded_exclusive_acquire_enforces_single_winner(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Concurrent cross-kind acquisitions across threads allow at most one winner."""
    barrier = threading.Barrier(6)
    winners: list[TakeoverKind] = []
    conflicts: list[TakeoverConflictError] = []
    guard = threading.Lock()

    kinds = [
        TakeoverKind.GAME,
        TakeoverKind.VISIT,
        TakeoverKind.ICEBREAKER,
        TakeoverKind.GAME,
        TakeoverKind.VISIT,
        TakeoverKind.ICEBREAKER,
    ]

    def _worker(idx: int, kind: TakeoverKind) -> None:
        barrier.wait()
        try:
            isolated_registry.acquire(
                "Lan",
                kind,
                owner_id=f"worker-{idx}",
                allow_same_kind_supersede=False,
            )
            with guard:
                winners.append(kind)
        except TakeoverConflictError as exc:
            with guard:
                conflicts.append(exc)

    threads = [
        threading.Thread(target=_worker, args=(i, k))
        for i, k in enumerate(kinds)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    assert len(winners) == 1
    assert len(conflicts) == 5
    current = isolated_registry.get_exclusive_lease("Lan")
    assert current is not None and current.kind is winners[0]


# ---------------------------------------------------------------------------
# 8. Regression tests for review findings (Greptile P1 / Codex P2 / #416 P2)
# ---------------------------------------------------------------------------


def test_legacy_replacement_with_reused_owner_id_revokes_old_handle(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Replacing a legacy route dict with the same session_id/visit_id must mint a new generation."""
    # GAME with reused session_id="default"
    game_key = game_route_state._route_state_key("Lan", "soccer")
    first_game = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "default",
        "_route_activation_id": "act-1",
        "game_route_active": True,
    }
    game_route_state._game_route_states[game_key] = first_game
    old_game_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert old_game_lease is not None
    old_game_hooks: list[str] = []
    old_game_lease.add_on_release_hook(lambda: old_game_hooks.append("old-game"))

    replacement_game = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "default",
        "_route_activation_id": "act-2",
        "game_route_active": True,
    }
    game_route_state._game_route_states[game_key] = replacement_game
    new_game_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert new_game_lease is not None
    assert new_game_lease is not old_game_lease
    assert new_game_lease.generation > old_game_lease.generation
    assert old_game_lease.phase is LeasePhase.REVOKED
    assert old_game_hooks == ["old-game"]

    # Stale old handle calling release() must be a no-op and never remove replacement_game.
    assert old_game_lease.release() is False
    assert game_route_state._get_active_game_route_state("Lan", "soccer") is replacement_game
    assert clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME) is new_game_lease
    game_route_state._game_route_states.clear()

    # VISIT with reused visit_id
    visit_route_state.activate_visit_route("Lan", phase="active", visit_id="same-visit")
    old_visit_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert old_visit_lease is not None
    replacement_visit = visit_route_state.activate_visit_route(
        "Lan", phase="active", visit_id="same-visit"
    )
    new_visit_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert new_visit_lease is not None and new_visit_lease is not old_visit_lease
    assert old_visit_lease.phase is LeasePhase.REVOKED
    assert old_visit_lease.release() is False
    assert visit_route_state.get_visit_route_state("Lan") is replacement_visit
    visit_route_state._reset_for_tests()

    # ICEBREAKER with reused session_id
    icebreaker_route_state.activate_icebreaker_route("Lan", "same-ice")
    old_ice_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert old_ice_lease is not None
    replacement_ice = icebreaker_route_state.activate_icebreaker_route("Lan", "same-ice")
    new_ice_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert new_ice_lease is not None and new_ice_lease is not old_ice_lease
    assert old_ice_lease.phase is LeasePhase.REVOKED
    assert old_ice_lease.release() is False
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is replacement_ice


@pytest.mark.parametrize("kind", [TakeoverKind.GAME, TakeoverKind.VISIT, TakeoverKind.ICEBREAKER])
def test_enter_draining_on_legacy_managed_leases_persists_across_queries(
    clean_global_registry: TakeoverLeaseRegistry,
    kind: TakeoverKind,
):
    """Explicit enter_draining() on legacy-backed leases must stay DRAINING and flip legacy active off."""
    if kind is TakeoverKind.GAME:
        key = game_route_state._route_state_key("Lan", "soccer")
        stale_other_key = game_route_state._route_state_key("Lan", "chess")
        game_route_state._game_route_states[stale_other_key] = {
            "lanlan_name": "Lan",
            "game_type": "chess",
            "game_route_active": False,
        }
        game_route_state._game_route_states[key] = {
            "lanlan_name": "Lan",
            "game_type": "soccer",
            "session_id": "g-drain",
            "game_route_active": True,
        }
    elif kind is TakeoverKind.VISIT:
        visit_route_state.activate_visit_route("Lan", phase="pending", visit_id="v-drain")
    else:
        icebreaker_route_state.activate_icebreaker_route("Lan", "ice-drain")

    lease = clean_global_registry.get_exclusive_lease("Lan", kind=kind)
    assert lease is not None
    assert lease.enter_draining() is True
    assert lease.phase is LeasePhase.DRAINING

    # Subsequent queries must NOT promote the lease back to ACTIVE/RESERVED.
    assert clean_global_registry.is_active("Lan", kind=kind) is False
    assert clean_global_registry.is_locked("Lan") is True
    fetched = clean_global_registry.get_exclusive_lease("Lan", kind=kind)
    assert fetched is lease
    assert fetched.phase is LeasePhase.DRAINING

    # Legacy read helpers must also report inactive.
    if kind is TakeoverKind.GAME:
        assert game_route_state.is_game_route_active("Lan") is False
        # Removing an unrelated inactive game_type slot must not release the draining lease.
        game_route_state._game_route_states.pop(
            game_route_state._route_state_key("Lan", "chess"), None
        )
        assert clean_global_registry.get_exclusive_lease("Lan", kind=kind) is lease
        assert lease.phase is LeasePhase.DRAINING
    elif kind is TakeoverKind.VISIT:
        assert visit_route_state.is_visit_route_active("Lan") is False
    else:
        assert icebreaker_route_state.is_icebreaker_route_active("Lan") is False

    # Releasing drops the slot and unlocks the character.
    assert lease.release() is True
    assert clean_global_registry.is_locked("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None


@pytest.mark.parametrize("kind", [TakeoverKind.GAME, TakeoverKind.VISIT, TakeoverKind.ICEBREAKER])
def test_native_acquire_supersede_invalidates_legacy_route_state(
    clean_global_registry: TakeoverLeaseRegistry,
    kind: TakeoverKind,
):
    """Superseding a legacy-managed lease via acquire() must clear and deactivate the legacy state."""
    if kind is TakeoverKind.GAME:
        old_state = {
            "lanlan_name": "Lan",
            "game_type": "soccer",
            "session_id": "old",
            "game_route_active": True,
        }
        game_route_state._game_route_states[game_route_state._route_state_key("Lan", "soccer")] = old_state
    elif kind is TakeoverKind.VISIT:
        old_state = visit_route_state.activate_visit_route("Lan", phase="active", visit_id="old")
    else:
        old_state = icebreaker_route_state.activate_icebreaker_route("Lan", "old")

    old_lease = clean_global_registry.get_exclusive_lease("Lan", kind=kind)
    assert old_lease is not None

    replacement = clean_global_registry.acquire("Lan", kind, owner_id="new")
    assert old_lease.phase is LeasePhase.REVOKED
    assert clean_global_registry.get_exclusive_lease("Lan", kind=kind) is replacement

    if kind is TakeoverKind.GAME:
        assert old_state["game_route_active"] is False
        assert game_route_state._get_active_game_route_state("Lan") is None
        assert game_route_state._game_route_states == {}
    elif kind is TakeoverKind.VISIT:
        assert old_state["visit_route_active"] is False
        assert visit_route_state.get_visit_route_state("Lan") is None
    else:
        assert old_state["icebreaker_active"] is False
        assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is None


def test_barrier_rejects_ttl_and_theater_respects_monkeypatched_ttl(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """CHARACTER_MUTATION rejects ttl_seconds and legacy theater leases honor patched TTL."""
    with pytest.raises(ValueError, match="ttl_seconds"):
        clean_global_registry.acquire(
            "Lan", TakeoverKind.CHARACTER_MUTATION, ttl_seconds=5.0
        )

    assert theater_activity.mark_theater_activity("Lan", now=1000.0, activity_claim_id="win-ttl") is True
    monkeypatch.setattr(theater_activity, "THEATER_ACTIVITY_TTL_SECONDS", 5.0)
    assert theater_activity.is_theater_active("Lan", now=1004.0) is True
    assert theater_activity.is_theater_active("Lan", now=1005.0) is False


def test_legacy_write_does_not_revoke_explicit_lease(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Legacy state-dict writes must never silently revoke an explicit acquire() lease."""
    explicit_hooks: list[str] = []
    explicit_lease = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.VISIT,
        owner_id="explicit-visit",
        allow_same_kind_supersede=False,
        on_release=lambda: explicit_hooks.append("explicit-released"),
    )

    legacy_state = visit_route_state.activate_visit_route(
        "Lan", phase="active", visit_id="legacy-visit"
    )
    assert explicit_lease.phase is LeasePhase.ACTIVE
    assert explicit_hooks == []
    assert clean_global_registry.get_exclusive_lease("Lan") is explicit_lease

    # Once the explicit lease releases, it must leave the unowned legacy slot intact
    # and promote the still-active legacy visit into a legacy-managed lease.
    assert explicit_lease.release() is True
    assert explicit_hooks == ["explicit-released"]
    assert visit_route_state.get_visit_route_state("Lan") is legacy_state
    promoted = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.VISIT)
    assert promoted is not None and promoted.owner_id == "legacy-visit"


def test_explicit_lease_release_or_expiry_preserves_unowned_legacy_slots_and_takeover_token(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Superseding/releasing an explicit GAME lease must not drop legacy states holding _takeover_token."""
    key = game_route_state._route_state_key("Lan", "soccer")
    token = object()
    legacy_state = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "legacy-s1",
        "game_route_active": True,
        "_takeover_token": token,
    }
    game_route_state._game_route_states[key] = legacy_state

    explicit_lease = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="explicit-game",
        ttl_seconds=30.0,
        now=100.0,
    )
    # The superseded legacy state is deactivated, yet kept in _game_route_states
    # because it still carries _takeover_token for game_router teardown.
    assert legacy_state["game_route_active"] is False
    assert game_route_state._game_route_states.get(key) is legacy_state
    assert legacy_state["_takeover_token"] is token

    # Expiring the explicit lease must NOT pop legacy_state (which it does not own).
    assert clean_global_registry.sweep_expired(now=131.0) == 1
    assert explicit_lease.phase is LeasePhase.EXPIRED
    assert game_route_state._game_route_states.get(key) is legacy_state
    assert legacy_state["_takeover_token"] is token

    # Because legacy_state still carries _takeover_token, the slot remains DRAINING until cleared.
    draining = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME, now=131.0)
    assert draining is not None and draining.phase is LeasePhase.DRAINING
    legacy_state.pop("_takeover_token")
    assert clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME, now=131.0) is None


def test_second_exclusive_legacy_route_is_promoted_when_first_ends(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """When a second EXCLUSIVE legacy route coexists during a conflict, ending the first promotes the second."""
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-1")
    assert clean_global_registry.get_exclusive_lease("Lan").kind is TakeoverKind.ICEBREAKER

    soccer_key = game_route_state._route_state_key("Lan", "soccer")
    game_route_state._game_route_states[soccer_key] = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-coexist",
        "game_route_active": True,
    }
    # Icebreaker still owns the exclusive slot while active.
    assert clean_global_registry.get_exclusive_lease("Lan").kind is TakeoverKind.ICEBREAKER

    # Once icebreaker ends, the still-active soccer route is promoted into the registry.
    icebreaker_route_state.finalize_icebreaker_route("Lan", "ice-1")
    promoted = clean_global_registry.get_exclusive_lease("Lan")
    assert promoted is not None
    assert promoted.kind is TakeoverKind.GAME
    assert promoted.phase is LeasePhase.ACTIVE
    assert clean_global_registry.has_blocking_activity("Lan") is True
    assert clean_global_registry.get_active_kinds("Lan") == (TakeoverKind.GAME,)


def test_theater_same_claim_id_across_characters_preserves_prior_character_until_ttl(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """Reusing an activity_claim_id for another character keeps the earlier character active until TTL or release."""
    assert theater_activity.mark_theater_activity("Lan", now=1000.0, activity_claim_id="w") is True
    assert theater_activity.mark_theater_activity("Yui", now=1010.0, activity_claim_id="w") is True

    # Matches pre-refactor theater_activity behavior: Lan stays active until its TTL expires.
    assert theater_activity.is_theater_active("Lan", now=1050.0) is True
    assert theater_activity.is_theater_active("Yui", now=1050.0) is True

    # At 1120.0 Lan's 120s TTL expires while Yui (refreshed at 1010.0) remains active.
    assert theater_activity.is_theater_active("Lan", now=1120.0) is False
    assert theater_activity.is_theater_active("Yui", now=1120.0) is True

    # Pin theater_activity's module-scoped monotonic clock to the same logical timeline.
    patch_module_clock(monkeypatch, theater_activity, monotonic=lambda: 1120.0)
    theater_activity.clear_theater_activity("", activity_claim_id="w")
    assert theater_activity.is_theater_active("Yui", now=1120.0) is False
    assert theater_activity.mark_theater_activity("Lan", now=1121.0, activity_claim_id="w") is False


def test_explicit_draining_legacy_game_lease_releases_when_takeover_token_popped(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Explicitly draining a legacy GAME lease with _takeover_token must release once the token is popped."""
    key = game_route_state._route_state_key("Lan", "soccer")
    token = object()
    state = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "g-tok-drain",
        "game_route_active": True,
        "_takeover_token": token,
    }
    game_route_state._game_route_states[key] = state
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert lease is not None
    hooks: list[str] = []
    lease.add_on_release_hook(lambda: hooks.append("game-drained"))

    assert lease.enter_draining() is True
    assert lease.phase is LeasePhase.DRAINING
    assert state["game_route_active"] is False
    assert clean_global_registry.is_active("Lan", kind=TakeoverKind.GAME) is False
    assert clean_global_registry.is_locked("Lan") is True
    assert clean_global_registry.get_exclusive_lease("Lan") is lease
    assert hooks == []

    # game_router pops _takeover_token while leaving the finished dict in _game_route_states.
    state.pop("_takeover_token")
    assert game_route_state._game_route_states.get(key) is state
    assert clean_global_registry.is_locked("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None
    assert lease.phase is LeasePhase.RELEASED
    assert hooks == ["game-drained"]


def test_whitespace_query_does_not_overwrite_stripped_exclusive_lease(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Querying a whitespace-padded name must never clobber a live lease at the stripped key."""
    # Case 1: legacy ICEBREAKER lease at "Lan" queried with trailing whitespace "Lan ".
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-ws")
    l1 = clean_global_registry.get_exclusive_lease("Lan")
    assert l1 is not None and l1.kind is TakeoverKind.ICEBREAKER
    gen1 = l1.generation
    hooks1: list[str] = []
    l1.add_on_release_hook(lambda: hooks1.append("ice-released"))

    for _ in range(3):
        assert clean_global_registry.is_locked("Lan ") is False
        assert clean_global_registry.get_exclusive_lease("Lan ") is None
        assert external_route_registry.is_external_route_locked("Lan ") is False

    assert clean_global_registry.get_exclusive_lease("Lan") is l1
    assert l1.generation == gen1
    assert l1.phase is LeasePhase.ACTIVE
    assert hooks1 == []

    icebreaker_route_state.finalize_icebreaker_route("Lan", "ice-ws")
    assert l1.phase is LeasePhase.RELEASED
    assert hooks1 == ["ice-released"]

    # Case 2: explicit GAME lease at "Lan" with a background legacy icebreaker dict.
    hooks2: list[str] = []
    explicit_game = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="explicit-game",
        on_release=lambda: hooks2.append("game-released"),
    )
    gen2 = explicit_game.generation
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-bg")

    assert clean_global_registry.is_locked("Lan ") is False
    assert clean_global_registry.get_exclusive_lease("Lan ") is None
    assert clean_global_registry.get_exclusive_lease("Lan") is explicit_game
    assert explicit_game.generation == gen2
    assert explicit_game.phase is LeasePhase.ACTIVE
    assert hooks2 == []


def test_release_legacy_game_with_takeover_token_defers_to_draining_until_token_returned(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """release() on a legacy GAME lease still holding _takeover_token transitions it to DRAINING and returns False."""
    # Path A: token popped then reconciled by a registry query.
    key = game_route_state._route_state_key("Lan", "soccer")
    tok1 = object()
    state1 = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-tok-1",
        "game_route_active": True,
        "_takeover_token": tok1,
    }
    game_route_state._game_route_states[key] = state1
    lease1 = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert lease1 is not None
    gen1 = lease1.generation
    hooks1: list[str] = []
    lease1.add_on_release_hook(lambda: hooks1.append("tok1-released"))

    assert lease1.release() is False
    assert lease1.phase is LeasePhase.DRAINING
    assert state1["game_route_active"] is False
    assert state1["_takeover_token"] is tok1
    assert game_route_state._game_route_states.get(key) is state1
    assert clean_global_registry.is_active("Lan") is False
    assert clean_global_registry.is_locked("Lan") is True
    assert clean_global_registry.get_exclusive_lease("Lan") is lease1
    assert lease1.generation == gen1
    assert hooks1 == []

    state1.pop("_takeover_token")
    assert clean_global_registry.is_locked("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None
    assert lease1.phase is LeasePhase.RELEASED
    assert hooks1 == ["tok1-released"]
    assert lease1.release() is False
    assert hooks1 == ["tok1-released"]

    # Path B: token popped then release() called again directly without intermediate query.
    tok2 = object()
    state2 = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-tok-2",
        "game_route_active": True,
        "_takeover_token": tok2,
    }
    game_route_state._game_route_states[key] = state2
    lease2 = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
    assert lease2 is not None
    hooks2: list[str] = []
    lease2.add_on_release_hook(lambda: hooks2.append("tok2-released"))

    assert lease2.release() is False
    assert lease2.phase is LeasePhase.DRAINING
    assert hooks2 == []

    state2.pop("_takeover_token")
    assert lease2.release() is True
    assert lease2.phase is LeasePhase.RELEASED
    assert hooks2 == ["tok2-released"]
    assert game_route_state._game_route_states.get(key) is None
    assert clean_global_registry.is_locked("Lan") is False


def test_character_mutation_set_view_non_mutating_set_ops_return_plain_set(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Non-mutating set algebra on _mutating_characters returns plain sets without mutating barriers."""
    external_route_registry.begin_character_mutation("Lan")
    view = external_route_registry._mutating_characters

    union = view | {"New"}
    diff = view - {"Lan"}
    inter = view & {"Lan", "Other"}
    xor = view ^ {"Lan", "New"}

    assert type(union) is set and union == {"Lan", "New"}
    assert type(diff) is set and diff == set()
    assert type(inter) is set and inter == {"Lan"}
    assert type(xor) is set and xor == {"New"}
    # Original registry barriers remain intact; mutating view does not alter derived sets.
    assert set(view) == {"Lan"}
    view.add("Yui")
    assert union == {"Lan", "New"}
    assert clean_global_registry.has_barrier("Yui") is True
    view.discard("Yui")
    assert clean_global_registry.has_barrier("Yui") is False


def test_end_character_mutation_does_not_release_explicit_barrier_lease(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Name-based end_character_mutation() must not revoke an explicit CHARACTER_MUTATION lease."""
    hooks: list[str] = []
    explicit_barrier = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.CHARACTER_MUTATION,
        owner_id="explicit-crud",
        on_release=lambda: hooks.append("explicit-barrier-released"),
    )

    assert external_route_registry.is_external_route_locked("Lan") is True
    # Simulated CRUD outer finally calling name-based end_character_mutation leaves explicit barrier intact.
    external_route_registry.end_character_mutation("Lan")
    assert explicit_barrier.phase is LeasePhase.ACTIVE
    assert clean_global_registry.has_barrier("Lan") is True
    assert hooks == []

    assert explicit_barrier.release() is True
    assert clean_global_registry.has_barrier("Lan") is False
    assert hooks == ["explicit-barrier-released"]


def test_touch_icebreaker_route_ignores_stale_replaced_state_dict(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """touch_icebreaker_route() must only refresh the lease bound to the exact state object."""
    state_a = icebreaker_route_state.activate_icebreaker_route("Lan", "same-session")
    state_b = icebreaker_route_state.activate_icebreaker_route("Lan", "same-session")
    lease_b = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert lease_b is not None

    lease_b.last_refreshed_at = 100.0
    # Touching replaced state_a (even with same session_id) must NOT touch lease_b.
    assert clean_global_registry.touch_icebreaker_lease("Lan", state=state_a, now=200.0) is False
    assert lease_b.last_refreshed_at == 100.0

    icebreaker_route_state.touch_icebreaker_route(state_a)
    assert lease_b.last_refreshed_at == 100.0

    # Touching the live state_b refreshes lease_b.
    assert clean_global_registry.touch_icebreaker_lease("Lan", state=state_b, now=250.0) is True
    assert lease_b.last_refreshed_at == 250.0


@pytest.mark.parametrize(
    "kind",
    [TakeoverKind.GAME, TakeoverKind.CHARACTER_MUTATION, TakeoverKind.THEATER],
)
def test_acquire_reports_conflict_when_reentrant_release_hook_supersedes_new_handle(
    isolated_registry: TakeoverLeaseRegistry,
    kind: TakeoverKind,
):
    """acquire() must raise TakeoverConflictError (and keep holder C) if a release hook supersedes B."""
    holder_c: list[TakeoverLease] = []

    def _reentrant_hook() -> None:
        c = isolated_registry.acquire(
            "Lan",
            kind,
            owner_id="owner-c" if kind is not TakeoverKind.THEATER else "same-claim",
            now=200.0,
        )
        holder_c.append(c)

    lease_a = isolated_registry.acquire(
        "Lan",
        kind,
        owner_id="owner-a" if kind is not TakeoverKind.THEATER else "same-claim",
        now=100.0,
        on_release=_reentrant_hook,
    )
    assert lease_a.is_live

    with pytest.raises(TakeoverConflictError) as exc_info:
        isolated_registry.acquire(
            "Lan",
            kind,
            owner_id="owner-b" if kind is not TakeoverKind.THEATER else "same-claim",
            now=150.0,
        )
    assert exc_info.value.blocking_kind is kind
    assert len(holder_c) == 1
    assert holder_c[0].phase is LeasePhase.ACTIVE

    if kind is TakeoverKind.CHARACTER_MUTATION:
        assert isolated_registry.has_barrier("Lan") is True
        assert isolated_registry._barriers["Lan"] is holder_c[0]
    elif kind is TakeoverKind.THEATER:
        assert isolated_registry._theater_claim_leases[("Lan", "same-claim")] is holder_c[0]
    else:
        assert isolated_registry.get_exclusive_lease("Lan", kind=kind) is holder_c[0]


def test_short_ttl_theater_lease_does_not_prune_global_tombstones_early(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """Acquiring or releasing a short-TTL THEATER lease must not prune existing global tombstones."""
    patch_module_clock(monkeypatch, theater_activity, monotonic=lambda: 100.0)
    theater_activity.clear_theater_activity("Lan", activity_claim_id="released-claim")
    assert clean_global_registry.note_theater_session_response(
        {
            "ok": True,
            "session": {
                "story_package_id": "story-1",
                "session_id": "sess-1",
                "lifecycle_revision": 2,
                "status": "ended",
            },
            "participants": {"catgirl_name": "Lan"},
        },
        now=100.0,
    ) is True

    # An unrelated 1-second THEATER lease acquired and released at t=106s must not shrink
    # the 600s retention window of existing tombstones.
    short_lease = clean_global_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="short-claim",
        ttl_seconds=1.0,
        now=106.0,
    )
    assert short_lease.release(now=106.5) is True

    # Both the released claim and ended session fences remain active at t=107s.
    assert theater_activity.mark_theater_activity(
        "Lan", now=107.0, activity_claim_id="released-claim"
    ) is False
    assert clean_global_registry.note_theater_session_response(
        {
            "ok": True,
            "session": {
                "story_package_id": "story-1",
                "session_id": "sess-1",
                "lifecycle_revision": 2,
                "status": "running",
            },
            "participants": {"catgirl_name": "Lan"},
        },
        now=107.0,
    ) is False


def test_refresh_rejects_and_expires_already_expired_exclusive_and_theater_leases(
    isolated_registry: TakeoverLeaseRegistry,
):
    """refresh() must expire overdue EXCLUSIVE and THEATER leases instead of reviving them."""
    # EXCLUSIVE TTL lease.
    ex_hooks: list[str] = []
    ex_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="g-ttl",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: ex_hooks.append("ex-expired"),
    )
    assert ex_lease.refresh(now=109.0) is True
    assert ex_lease.phase is LeasePhase.ACTIVE
    assert ex_hooks == []

    # At 119.0 (10s after refresh at 109.0), refresh must expire and run hooks outside the lock.
    assert ex_lease.refresh(now=119.0) is False
    assert ex_lease.phase is LeasePhase.EXPIRED
    assert ex_hooks == ["ex-expired"]
    assert isolated_registry.get_exclusive_lease("Lan", now=119.0) is None

    # THEATER claim TTL lease (and peer claim with default TTL remains untouched).
    th_hooks: list[str] = []
    th_claim = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-short",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: th_hooks.append("th-claim-expired"),
    )
    th_peer = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-default",
        now=100.0,
    )
    assert th_claim.refresh(now=109.0) is True
    assert th_claim.refresh(now=119.0) is False
    assert th_claim.phase is LeasePhase.EXPIRED
    assert th_hooks == ["th-claim-expired"]
    assert th_peer.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Lan", now=119.0) is True

    # THEATER legacy (unowned) TTL lease.
    legacy_hooks: list[str] = []
    th_legacy = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: legacy_hooks.append("th-legacy-expired"),
    )
    assert th_legacy.refresh(now=109.0) is True
    assert th_legacy.refresh(now=119.0) is False
    assert th_legacy.phase is LeasePhase.EXPIRED
    assert legacy_hooks == ["th-legacy-expired"]
    assert isolated_registry.is_theater_active("Yui", now=119.0) is False


def test_has_blocking_activity_checks_coexisting_game_or_visit_when_icebreaker_excluded(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Excluding ICEBREAKER in has_blocking_activity() still reports coexisting active GAME/VISIT."""
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-only")
    ice_lease = clean_global_registry.get_exclusive_lease("Lan")
    assert ice_lease is not None and ice_lease.kind is TakeoverKind.ICEBREAKER

    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=True, include_theater=False
    ) is True
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=False, include_theater=False
    ) is False

    # Add a coexisting legacy GAME slot while ICEBREAKER remains the exclusive holder.
    soccer_key = game_route_state._route_state_key("Lan", "soccer")
    game_route_state._game_route_states[soccer_key] = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-bg",
        "game_route_active": True,
    }
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=False, include_theater=False
    ) is True
    # Checking blocking activity must not replace the current ICEBREAKER holder.
    assert clean_global_registry.get_exclusive_lease("Lan") is ice_lease

    # Same check for a coexisting legacy VISIT slot.
    game_route_state._game_route_states.pop(soccer_key)
    visit_route_state.activate_visit_route("Lan", phase="active", visit_id="v-bg")
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=False, include_theater=False
    ) is True
    assert clean_global_registry.get_exclusive_lease("Lan") is ice_lease


def test_can_retire_cancelled_theater_start_honors_per_lease_ttl(
    isolated_registry: TakeoverLeaseRegistry,
):
    """can_retire_cancelled_theater_start() uses each lease's own TTL when present."""
    scope = ("story-ttl", "sess-ttl", 1)

    # Longer explicit claim TTL (240s) keeps blocking retirement at t=221s (> default 120s).
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="claim-long",
        ttl_seconds=240.0,
        now=100.0,
        session_scope=scope,
    )
    assert isolated_registry.is_theater_active("Lan", now=221.0) is True
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-ttl", "sess-ttl", 1, "caller-claim", now=221.0
    ) is False
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-ttl", "sess-ttl", 1, "caller-claim", now=341.0
    ) is True

    # Shorter explicit claim TTL (10s) allows retirement at t=111s (< default 120s) even before eviction.
    short_scope = ("story-short", "sess-short", 1)
    isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="claim-short",
        ttl_seconds=10.0,
        now=100.0,
        session_scope=short_scope,
    )
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-short", "sess-short", 1, "caller-claim", now=109.0
    ) is False
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-short", "sess-short", 1, "caller-claim", now=111.0
    ) is True

    # Same per-lease TTL honoring for legacy (unowned) THEATER leases.
    legacy_scope = ("story-leg", "sess-leg", 1)
    isolated_registry.acquire(
        "Mio",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=240.0,
        now=100.0,
        session_scope=legacy_scope,
    )
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-leg", "sess-leg", 1, "caller-claim", now=221.0
    ) is False
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-leg", "sess-leg", 1, "caller-claim", now=341.0
    ) is True


def test_mutating_characters_view_excludes_explicit_barriers_so_pop_terminates(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """_mutating_characters only reflects legacy name-scoped barriers so pop()/clear() never stall or clobber explicit barriers."""
    explicit_barrier = clean_global_registry.acquire(
        "Lan",
        TakeoverKind.CHARACTER_MUTATION,
        owner_id="explicit-owner",
    )
    external_route_registry.begin_character_mutation("Yui")
    view = external_route_registry._mutating_characters

    # Registry and route guards see both barriers; legacy set view only exposes legacy-managed "Yui".
    assert clean_global_registry.has_barrier("Lan") is True
    assert external_route_registry.is_external_route_locked("Lan") is True
    assert "Lan" not in view
    assert "Yui" in view
    assert list(view) == ["Yui"]

    # Draining the view via pop() terminates in one step (no loop hang on regression)
    # and leaves explicit_barrier intact.
    assert view.pop() == "Yui"
    assert len(view) == 0
    assert explicit_barrier.phase is LeasePhase.ACTIVE
    assert clean_global_registry.has_barrier("Lan") is True

    # Adding "Lan" via the legacy view while an explicit barrier exists registers the
    # legacy barrier independently; releasing the explicit handle keeps the legacy barrier live.
    view.add("Lan")
    assert "Lan" in view
    assert explicit_barrier.release() is True
    assert explicit_barrier.phase is LeasePhase.RELEASED
    assert "Lan" in view
    assert clean_global_registry.has_barrier("Lan") is True
    with pytest.raises(TakeoverConflictError) as exc_info:
        clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="blocked-by-legacy")
    assert exc_info.value.blocking_kind is TakeoverKind.CHARACTER_MUTATION
    external_route_registry.end_character_mutation("Lan")
    assert clean_global_registry.has_barrier("Lan") is False

    # Reverse direction: an explicit BARRIER acquired while a legacy barrier is live does not
    # overwrite or drop the legacy barrier when the explicit handle releases.
    external_route_registry.begin_character_mutation("Mio")
    explicit_mio = clean_global_registry.acquire(
        "Mio",
        TakeoverKind.CHARACTER_MUTATION,
        owner_id="explicit-mio",
    )
    assert explicit_mio.release() is True
    assert "Mio" in view
    assert clean_global_registry.has_barrier("Mio") is True

    # view.clear() only clears legacy barriers; registry.clear_barriers() clears both.
    explicit_final = clean_global_registry.acquire(
        "Lan", TakeoverKind.CHARACTER_MUTATION, owner_id="explicit-final"
    )
    view.clear()
    assert len(view) == 0
    assert explicit_final.phase is LeasePhase.ACTIVE
    assert clean_global_registry.clear_barriers() == 1
    assert explicit_final.phase is LeasePhase.RELEASED


def test_expiring_theater_claim_on_one_character_preserves_session_scope_for_other_character(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Expiring a claim on Lan (via refresh or eviction) keeps _theater_claim_sessions intact while Yui holds it."""
    scope = ("story-multi", "sess-multi", 1)
    lan_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-claim",
        ttl_seconds=60.0,
        now=100.0,
        session_scope=scope,
    )
    yui_lease = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-claim",
        ttl_seconds=60.0,
        now=150.0,
        session_scope=scope,
    )

    # At t=165s, Lan's lease expires on refresh() while Yui's lease is still live.
    assert lan_lease.refresh(now=165.0) is False
    assert lan_lease.phase is LeasePhase.EXPIRED
    assert yui_lease.phase is LeasePhase.ACTIVE
    assert isolated_registry._theater_claim_sessions.get("shared-claim") == scope
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-multi", "sess-multi", 1, "other-claim", now=165.0
    ) is False

    # Same guarantee via lazy eviction path (_evict_expired_theater_for_key_locked).
    scope2 = ("story-multi-2", "sess-multi-2", 1)
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-claim-2",
        ttl_seconds=60.0,
        now=100.0,
        session_scope=scope2,
    )
    isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-claim-2",
        ttl_seconds=60.0,
        now=150.0,
        session_scope=scope2,
    )
    assert isolated_registry.is_theater_active("Lan", now=165.0) is False
    assert isolated_registry.is_theater_active("Yui", now=165.0) is True
    assert isolated_registry._theater_claim_sessions.get("shared-claim-2") == scope2
    assert isolated_registry.can_retire_cancelled_theater_start(
        "story-multi-2", "sess-multi-2", 1, "other-claim", now=165.0
    ) is False


def test_clear_and_ended_theater_tombstones_honor_longer_custom_lease_ttl(
    isolated_registry: TakeoverLeaseRegistry,
):
    """clear_theater_activity() and ended session responses preserve longer custom-TTL tombstone retention."""
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="long-claim",
        ttl_seconds=240.0,
        now=100.0,
    )
    isolated_registry.clear_theater_activity("Lan", activity_claim_id="long-claim", now=100.0)
    # Survives beyond default 5 * 120 = 600s retention, expires after 5 * 240 = 1200s.
    assert isolated_registry.mark_theater_activity("Lan", now=710.0, activity_claim_id="long-claim") is False
    assert isolated_registry.mark_theater_activity("Lan", now=1301.0, activity_claim_id="long-claim") is True

    # Ended session response honors the longer TTL of terminated session leases.
    isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="long-sess-claim",
        ttl_seconds=240.0,
        now=100.0,
        session_scope=("story-long", "sess-long", 1),
    )
    assert isolated_registry.note_theater_session_response(
        {
            "ok": True,
            "session": {
                "story_package_id": "story-long",
                "session_id": "sess-long",
                "lifecycle_revision": 1,
                "status": "ended",
            },
            "participants": {"catgirl_name": "Yui"},
        },
        now=100.0,
    ) is True
    assert isolated_registry.mark_theater_activity("Yui", now=710.0, activity_claim_id="long-sess-claim") is False
    assert isolated_registry.note_theater_session_response(
        {
            "ok": True,
            "session": {
                "story_package_id": "story-long",
                "session_id": "sess-long",
                "lifecycle_revision": 1,
                "status": "running",
            },
            "participants": {"catgirl_name": "Yui"},
        },
        now=710.0,
    ) is False


def test_has_blocking_activity_detects_coexisting_active_route_while_exclusive_lease_draining(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """A DRAINING exclusive lease must not mask a coexisting active legacy GAME/VISIT/ICEBREAKER slot."""
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-drain-mask")
    ice_lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert ice_lease is not None

    soccer_key = game_route_state._route_state_key("Lan", "soccer")
    game_route_state._game_route_states[soccer_key] = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "s-coexist-drain",
        "game_route_active": True,
    }
    assert ice_lease.enter_draining() is True
    assert ice_lease.phase is LeasePhase.DRAINING

    # Even while ICEBREAKER is draining, the coexisting active GAME is reported as blocking.
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=False, include_theater=False
    ) is True
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=True, include_theater=False
    ) is True
    assert clean_global_registry.get_exclusive_lease("Lan") is ice_lease

    # Once GAME deactivates too, draining ICEBREAKER alone is not active blocking activity.
    game_route_state._game_route_states[soccer_key]["game_route_active"] = False
    assert clean_global_registry.has_blocking_activity(
        "Lan", include_icebreaker=True, include_theater=False
    ) is False


@pytest.mark.parametrize("kind", [TakeoverKind.GAME, TakeoverKind.THEATER])
def test_acquire_rejects_lease_that_expired_during_predecessor_release_hooks(
    isolated_registry: TakeoverLeaseRegistry,
    monkeypatch,
    kind: TakeoverKind,
):
    """acquire() must expire and reject a new TTL lease if predecessor release hooks outlast its TTL."""
    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])

    # Case 1: predecessor hook finishes at t=110s (< 101 + 10 = 111s) -> acquire succeeds.
    isolated_registry.acquire(
        "Lan",
        kind,
        owner_id="same-owner",
        ttl_seconds=10.0,
        on_release=lambda: clock.__setitem__(0, 110.0),
    )
    clock[0] = 101.0
    ok_lease = isolated_registry.acquire(
        "Lan",
        kind,
        owner_id="same-owner",
        ttl_seconds=10.0,
    )
    assert ok_lease.phase is LeasePhase.ACTIVE

    # Case 2: live predecessor superseded at t=110.5s; its revocation hook finishes at t=122s
    # (>= 110.5 + 10 = 120.5s) -> acquire fails, cleans up the expired new lease, and runs its
    # release hook outside the lock.
    ok_lease.add_on_release_hook(lambda: clock.__setitem__(0, 122.0))
    clock[0] = 110.5
    new_hooks: list[str] = []
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            kind,
            owner_id="same-owner",
            ttl_seconds=10.0,
            on_release=lambda: new_hooks.append("new-expired"),
        )
    assert new_hooks == ["new-expired"]
    if kind is TakeoverKind.THEATER:
        assert isolated_registry.is_theater_active("Lan", now=122.0) is False
    else:
        assert isolated_registry.get_exclusive_lease("Lan", kind=kind, now=122.0) is None


def test_release_short_ttl_theater_claim_uses_longest_terminated_ttl_for_tombstone(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Releasing a short-TTL THEATER handle retains the tombstone for the longest terminated lease TTL."""
    short_lan = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-mixed",
        ttl_seconds=10.0,
        now=100.0,
    )
    long_yui = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="c-mixed",
        ttl_seconds=240.0,
        now=100.0,
    )

    assert short_lan.release(now=101.0) is True
    assert long_yui.phase is LeasePhase.RELEASED
    # Tombstone must survive past 101 + 120*5 = 701s (up to 101 + 240*5 = 1301s).
    assert isolated_registry.mark_theater_activity("Lan", now=702.0, activity_claim_id="c-mixed") is False
    assert isolated_registry.mark_theater_activity("Lan", now=1302.0, activity_claim_id="c-mixed") is True


def test_touch_icebreaker_lease_expires_overdue_ttl_lease_and_preserves_identity_check(
    isolated_registry: TakeoverLeaseRegistry,
):
    """touch_icebreaker_lease() rejects and expires overdue TTL leases while preserving state identity checks."""
    state_obj = {"icebreaker_active": True, "session_id": "s-ttl"}
    stale_obj = {"icebreaker_active": True, "session_id": "s-ttl"}
    hooks: list[str] = []
    lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.ICEBREAKER,
        owner_id="s-ttl",
        ttl_seconds=10.0,
        now=100.0,
        payload={"state": state_obj},
        on_release=lambda: hooks.append("ice-expired"),
    )

    # Stale state object is rejected without refreshing.
    assert isolated_registry.touch_icebreaker_lease("Lan", state=stale_obj, now=105.0) is False
    assert lease.last_refreshed_at == 100.0

    # Valid touch before TTL advances heartbeat.
    assert isolated_registry.touch_icebreaker_lease("Lan", state=state_obj, now=109.0) is True
    assert lease.last_refreshed_at == 109.0
    assert hooks == []

    # Touch at/after expiry (109 + 10 = 119s) expires the lease and fires hooks outside the lock.
    assert isolated_registry.touch_icebreaker_lease("Lan", state=state_obj, now=119.0) is False
    assert lease.phase is LeasePhase.EXPIRED
    assert hooks == ["ice-expired"]
    assert isolated_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER, now=119.0) is None

    # Explicit DRAINING ICEBREAKER lease must NOT be extended by touch_icebreaker_lease().
    draining_hooks: list[str] = []
    draining_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.ICEBREAKER,
        owner_id="s-drain-no-touch",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: draining_hooks.append("draining-expired"),
    )
    assert draining_lease.enter_draining() is True
    assert isolated_registry.touch_icebreaker_lease("Lan", now=109.0) is False
    assert draining_lease.last_refreshed_at == 100.0
    # Because touch did not extend it, lease expires on schedule at t=110.0.
    assert isolated_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER, now=110.0) is None
    assert draining_lease.phase is LeasePhase.EXPIRED
    assert draining_hooks == ["draining-expired"]


@pytest.mark.parametrize("kind", [TakeoverKind.GAME, TakeoverKind.THEATER])
def test_acquire_rejects_already_expired_ttl_lease_even_without_predecessor_hooks(
    isolated_registry: TakeoverLeaseRegistry,
    kind: TakeoverKind,
):
    """acquire() with non-positive TTL expires immediately even when no predecessor hooks ran."""
    hooks: list[str] = []
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            kind,
            owner_id="zero-ttl",
            ttl_seconds=0.0,
            now=100.0,
            on_release=lambda: hooks.append("zero-ttl-expired"),
        )
    assert hooks == ["zero-ttl-expired"]
    if kind is TakeoverKind.THEATER:
        assert isolated_registry.is_theater_active("Lan", now=100.0) is False
    else:
        assert isolated_registry.get_exclusive_lease("Lan", kind=kind, now=100.0) is None


@pytest.mark.parametrize("claim_id", ["win-1", ""])
def test_overdue_theater_lease_expires_and_mints_fresh_handle_on_mark_and_note(
    isolated_registry: TakeoverLeaseRegistry,
    claim_id: str,
):
    """Overdue THEATER leases must expire, run hooks unlocked, and mint a fresh handle on mark/note."""
    hook_events: list[tuple[str, bool]] = []
    first = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id=claim_id,
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: hook_events.append(("first", isolated_registry._lock.locked())),
    )

    # Without any prior query/sweep, mark_theater_activity at t=110.0 (overdue) must expire `first`.
    assert isolated_registry.mark_theater_activity(
        "Lan",
        now=110.0,
        activity_claim_id=claim_id,
        ttl_seconds=10.0,
    ) is True
    assert first.phase is LeasePhase.EXPIRED
    assert hook_events == [("first", False)]
    assert isolated_registry.refresh(first, now=110.5) is False
    assert isolated_registry.refresh_theater_lease(first, now=110.5) is False

    second = isolated_registry.get_theater_lease("Lan", owner_id=claim_id, now=110.5)
    assert second is not None
    assert second is not first
    assert second.lease_id != first.lease_id
    assert second.generation > first.generation
    assert second.phase is LeasePhase.ACTIVE

    # Repeat for note_theater_session_response at t=120.0 (overdue) without prior query/sweep.
    second.add_on_release_hook(lambda: hook_events.append(("second", isolated_registry._lock.locked())))
    payload = {
        "ok": True,
        "session": {"status": "active", "story_package_id": "st1", "session_id": "s1", "lifecycle_revision": 0},
        "participants": {"catgirl_name": "Lan"},
    }
    assert isolated_registry.note_theater_session_response(
        payload,
        now=120.0,
        activity_claim_id=claim_id,
        ttl_seconds=10.0,
    ) is True
    assert second.phase is LeasePhase.EXPIRED
    assert hook_events == [("first", False), ("second", False)]

    third = isolated_registry.get_theater_lease("Lan", owner_id=claim_id, now=120.5)
    assert third is not None
    assert third.lease_id != second.lease_id
    assert third.generation > second.generation
    assert third.phase is LeasePhase.ACTIVE


def test_isolated_theater_lease_is_protected_from_legacy_apis_until_overdue_or_explicit(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Explicit isolated=True THEATER handles ignore legacy mark/note/clear unless overdue."""
    events: list[tuple[str, bool]] = []
    lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-iso",
        session_scope=("story-iso", "sess-iso", 0),
        ttl_seconds=20.0,
        now=100.0,
        isolated=True,
        on_release=lambda: events.append(("iso", isolated_registry._lock.locked())),
    )

    active_payload = {
        "ok": True,
        "session": {
            "status": "active",
            "story_package_id": "story-iso",
            "session_id": "sess-iso",
            "lifecycle_revision": 0,
        },
        "participants": {"catgirl_name": "Lan"},
    }
    ended_payload = {
        "ok": True,
        "session": {
            "status": "ended",
            "story_package_id": "story-iso",
            "session_id": "sess-iso",
            "lifecycle_revision": 1,
        },
        "participants": {"catgirl_name": "Lan"},
    }

    # Legacy APIs must not refresh, overwrite, clear, or tombstone the isolated handle.
    assert isolated_registry.mark_theater_activity(
        "Lan", now=105.0, activity_claim_id="win-iso", ttl_seconds=20.0
    ) is False
    assert lease.last_refreshed_at == 100.0
    assert isolated_registry.note_theater_session_response(
        active_payload, now=106.0, activity_claim_id="win-iso", ttl_seconds=20.0
    ) is False
    assert lease.last_refreshed_at == 100.0
    isolated_registry.clear_theater_activity("Lan", activity_claim_id="win-iso", now=107.0)
    assert lease.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Lan", now=107.0) is True
    assert isolated_registry.note_theater_session_response(
        ended_payload, now=108.0, activity_claim_id="win-iso"
    ) is True
    assert lease.phase is LeasePhase.ACTIVE
    assert events == []

    # Explicit handle refresh updates timestamp and keeps the same handle.
    assert isolated_registry.refresh_theater_lease(
        lease, session_scope=("story-iso", "sess-iso", 2), now=109.0
    ) is True
    assert lease.last_refreshed_at == 109.0

    # Explicit end_theater_session with include_isolated=True terminates the isolated handle.
    assert isolated_registry.end_theater_session(
        "story-iso",
        "sess-iso",
        2,
        character_name="Lan",
        activity_claim_id="win-iso",
        include_isolated=True,
        now=110.0,
    ) is True
    assert lease.phase is LeasePhase.RELEASED
    assert events == [("iso", False)]
    assert isolated_registry.is_theater_active("Lan", now=110.0) is False

    # An overdue isolated handle is expired and replaced cleanly even by legacy mark.
    overdue_events: list[tuple[str, bool]] = []
    overdue_iso = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-iso-overdue",
        ttl_seconds=10.0,
        now=200.0,
        isolated=True,
        on_release=lambda: overdue_events.append(("overdue", isolated_registry._lock.locked())),
    )
    assert isolated_registry.mark_theater_activity(
        "Lan", now=210.0, activity_claim_id="win-iso-overdue", ttl_seconds=10.0
    ) is True
    assert overdue_iso.phase is LeasePhase.EXPIRED
    assert overdue_events == [("overdue", False)]
    replacement = isolated_registry.get_theater_lease("Lan", owner_id="win-iso-overdue", now=210.0)
    assert replacement is not None
    assert replacement.lease_id != overdue_iso.lease_id
    assert replacement.generation > overdue_iso.generation


def test_shared_claim_id_across_characters_isolates_session_scope_and_character_release(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Shared claim_id tracks per-(character, claim_id) sessions and defers tombstoning until last release."""
    released_events: list[tuple[str, bool]] = []
    lan = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-c",
        session_scope=("story-s", "sess-lan", 0),
        ttl_seconds=30.0,
        now=100.0,
        isolated=True,
        on_release=lambda: released_events.append(("Lan", isolated_registry._lock.locked())),
    )
    yui = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-c",
        session_scope=("story-s", "sess-yui", 0),
        ttl_seconds=30.0,
        now=100.0,
        isolated=True,
        on_release=lambda: released_events.append(("Yui", isolated_registry._lock.locked())),
    )

    assert isolated_registry.can_retire_cancelled_theater_start("story-s", "sess-lan", 0, "shared-c") is True
    assert isolated_registry.can_retire_cancelled_theater_start("story-s", "sess-yui", 0, "shared-c") is True

    # Ending Lan's session terminates only Lan, preserves Yui, and does not tombstone shared-c.
    assert isolated_registry.end_theater_session(
        "story-s",
        "sess-lan",
        1,
        character_name="Lan",
        activity_claim_id="shared-c",
        include_isolated=True,
        now=105.0,
    ) is True
    assert lan.phase is LeasePhase.RELEASED
    assert yui.phase is LeasePhase.ACTIVE
    assert released_events == [("Lan", False)]
    assert isolated_registry.is_theater_active("Lan", now=105.0) is False
    assert isolated_registry.is_theater_active("Yui", now=105.0) is True
    assert isolated_registry.refresh_theater_lease(
        yui, session_scope=("story-s", "sess-yui", 0), now=106.0
    ) is True

    # Re-acquiring the ended sess-lan at lifecycle 0 is fenced, while Mika can still join shared-c.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="shared-c",
            session_scope=("story-s", "sess-lan", 0),
            now=106.5,
            isolated=True,
        )
    mika = isolated_registry.acquire(
        "Mika",
        TakeoverKind.THEATER,
        owner_id="shared-c",
        session_scope=("story-s", "sess-mika", 0),
        ttl_seconds=30.0,
        now=107.0,
        isolated=True,
        on_release=lambda: released_events.append(("Mika", isolated_registry._lock.locked())),
    )

    # Character-scoped release of Yui keeps Mika alive and defers tombstoning shared-c.
    assert yui.release(now=108.0, scope="character") is True
    assert yui.phase is LeasePhase.RELEASED
    assert mika.phase is LeasePhase.ACTIVE
    assert released_events == [("Lan", False), ("Yui", False)]
    assert isolated_registry.is_theater_active("Yui", now=108.0) is False
    assert isolated_registry.is_theater_active("Mika", now=108.0) is True
    assert isolated_registry.refresh_theater_lease(
        mika, session_scope=("story-s", "sess-mika", 0), now=109.0
    ) is True

    # Releasing the final character under shared-c tombstones shared-c.
    assert isolated_registry.release_theater_claim(
        "Mika",
        activity_claim_id="shared-c",
        expected_lease=mika,
        scope="character",
        include_isolated=True,
        now=110.0,
    ) is True
    assert mika.phase is LeasePhase.RELEASED
    assert released_events == [("Lan", False), ("Yui", False), ("Mika", False)]
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Sora",
            TakeoverKind.THEATER,
            owner_id="shared-c",
            session_scope=("story-s", "sess-sora-new", 0),
            now=111.0,
            isolated=True,
        )


def test_release_scope_validation_rejects_unknown_scope(isolated_registry: TakeoverLeaseRegistry):
    """Invalid release scopes fail fast with ValueError."""
    lease = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="c-val", now=100.0)
    with pytest.raises(ValueError, match="unsupported release scope"):
        lease.release(scope="invalid")
    with pytest.raises(ValueError, match="unsupported release scope"):
        isolated_registry.release_theater_claim("Lan", activity_claim_id="c-val", scope="invalid")


def test_bind_session_manager_takeover_lease_unmutes_outside_lock_and_isolates_hook_errors(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Bound takeover tokens auto-unmute outside the lock on abnormal end even if earlier hooks raise."""

    class _ManagerDouble:
        def __init__(self) -> None:
            self._takeover_active = False
            self._takeover_token = None
            self.release_calls: list[tuple[object, bool]] = []

        def acquire_takeover(self, owner: str) -> object:
            tok = SimpleNamespace(owner=owner)
            self._takeover_active = True
            self._takeover_token = tok
            return tok

        def release_takeover(self, token: object) -> bool:
            self.release_calls.append((token, isolated_registry._lock.locked()))
            if self._takeover_token is not token:
                return False
            self._takeover_active = False
            self._takeover_token = None
            return True

    # 1. Abnormal TTL expiry unmutes outside the lock even if an earlier release hook raises.
    mgr = _ManagerDouble()
    tok = mgr.acquire_takeover("game")
    lease = isolated_registry.acquire(
        "Lan", TakeoverKind.GAME, owner_id="g1", ttl_seconds=5.0, now=100.0
    )

    def _boom() -> None:
        raise RuntimeError("earlier hook failed")

    lease.add_on_release_hook(_boom)
    cleared: list[str] = []
    bound = takeover_lease.bind_session_manager_takeover_lease(
        mgr, tok, lease, on_released=lambda: cleared.append("cleared")
    )
    assert bound is True
    assert isolated_registry.sweep_expired(now=105.0) == 1
    assert lease.phase is LeasePhase.EXPIRED
    assert mgr._takeover_active is False
    assert mgr._takeover_token is None
    assert mgr.release_calls == [(tok, False)]
    assert cleared == ["cleared"]

    # 2. Normal release before lease.release() makes the bound hook a silent no-op.
    mgr2 = _ManagerDouble()
    tok2 = mgr2.acquire_takeover("game")
    lease2 = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g2", now=110.0)
    assert takeover_lease.bind_session_manager_takeover_lease(mgr2, tok2, lease2) is True
    assert mgr2.release_takeover(tok2) is True
    assert len(mgr2.release_calls) == 1
    assert lease2.release(now=111.0) is True
    assert len(mgr2.release_calls) == 1

    # 3. Stale lease termination after a newer token replaced manager._takeover_token leaves newer token intact.
    mgr3 = _ManagerDouble()
    tok3_old = mgr3.acquire_takeover("game")
    lease3 = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g3", now=120.0)
    assert takeover_lease.bind_session_manager_takeover_lease(mgr3, tok3_old, lease3) is True
    tok3_new = mgr3.acquire_takeover("visit")
    assert lease3.release(now=121.0) is True
    assert mgr3._takeover_active is True
    assert mgr3._takeover_token is tok3_new
    assert mgr3.release_calls == []

    # 4. Binding to an already-terminated lease immediately unmutes outside lock and returns False.
    mgr4 = _ManagerDouble()
    tok4 = mgr4.acquire_takeover("game")
    assert takeover_lease.bind_session_manager_takeover_lease(mgr4, tok4, lease3) is False
    assert mgr4._takeover_active is False
    assert mgr4.release_calls == [(tok4, False)]

    # 5. Context-manager exception path automatically unmutes outside the lock.
    mgr5 = _ManagerDouble()
    tok5 = mgr5.acquire_takeover("visit")

    def _enter_and_fail() -> None:
        with isolated_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v5", now=130.0) as lease5:
            bound5 = takeover_lease.bind_session_manager_takeover_lease(mgr5, tok5, lease5)
            assert bound5 is True
            raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _enter_and_fail()
    assert mgr5._takeover_active is False
    assert mgr5.release_calls == [(tok5, False)]

    # 6. Explicit is_token_current predicate is still honored even when manager exposes _takeover_token.
    mgr6 = _ManagerDouble()
    tok6 = mgr6.acquire_takeover("game")
    lease6 = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g6", now=140.0)
    assert takeover_lease.bind_session_manager_takeover_lease(
        mgr6, tok6, lease6, is_token_current=lambda _tok: False
    ) is True
    assert lease6.release(now=141.0) is True
    assert mgr6._takeover_active is True
    assert mgr6.release_calls == []


def test_character_mutation_barrier_atomically_conflicts_with_locked_exclusive_and_evicts_expired(
    isolated_registry: TakeoverLeaseRegistry,
):
    """CHARACTER_MUTATION acquire atomically rejects locked exclusive leases and succeeds once expired."""
    expired_hooks: list[str] = []
    game_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="g-ttl",
        ttl_seconds=10.0,
        now=100.0,
        on_release=lambda: expired_hooks.append("expired"),
    )
    with pytest.raises(TakeoverConflictError) as exc_info:
        isolated_registry.acquire(
            "Lan",
            TakeoverKind.CHARACTER_MUTATION,
            owner_id="rename",
            allow_same_kind_supersede=False,
            now=105.0,
        )
    assert exc_info.value.blocking_kind is TakeoverKind.GAME
    assert game_lease.is_live
    assert isolated_registry.has_barrier("Lan") is False

    # Once the exclusive lease is past TTL, acquiring the barrier evicts it and succeeds atomically.
    barrier = isolated_registry.acquire(
        "Lan",
        TakeoverKind.CHARACTER_MUTATION,
        owner_id="rename",
        allow_same_kind_supersede=False,
        now=110.0,
    )
    assert game_lease.phase is LeasePhase.EXPIRED
    assert expired_hooks == ["expired"]
    assert barrier.is_live
    assert isolated_registry.has_barrier("Lan") is True
    assert barrier.release() is True


def test_shared_claim_release_and_end_evict_expired_peer_characters_before_tombstone(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Per-character release, session end, and non-isolated claim release evict overdue peer leases before tombstoning."""
    # 1. lease.release(scope="character") evicts expired peer Yui and writes claim tombstone.
    expired_hooks_1: list[tuple[str, bool]] = []
    yui_1 = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-exp-1",
        ttl_seconds=10.0,
        session_scope=("story-1", "sess-yui-1", 1),
        now=10.0,
        isolated=True,
        on_release=lambda: expired_hooks_1.append(("yui-1", isolated_registry._lock.locked())),
    )
    lan_1 = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-exp-1",
        ttl_seconds=60.0,
        session_scope=("story-1", "sess-lan-1", 1),
        now=10.0,
        isolated=True,
    )
    assert lan_1.release(scope="character", now=20.0) is True
    assert yui_1.phase is LeasePhase.EXPIRED
    assert expired_hooks_1 == [("yui-1", False)]
    assert "shared-exp-1" in isolated_registry._theater_released_claims
    assert "shared-exp-1" not in isolated_registry._theater_claim_sessions
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="shared-exp-1", now=21.0
        )

    # 2. release_theater_claim(scope="character") evicts expired peer Yui and tombstones claim.
    expired_hooks_2: list[str] = []
    yui_2 = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-exp-2",
        ttl_seconds=10.0,
        session_scope=("story-2", "sess-yui-2", 1),
        now=10.0,
        isolated=True,
        on_release=lambda: expired_hooks_2.append("yui-2"),
    )
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-exp-2",
        ttl_seconds=60.0,
        session_scope=("story-2", "sess-lan-2", 1),
        now=10.0,
        isolated=True,
    )
    assert isolated_registry.release_theater_claim(
        "Lan",
        activity_claim_id="shared-exp-2",
        scope="character",
        include_isolated=True,
        now=20.0,
    ) is True
    assert yui_2.phase is LeasePhase.EXPIRED
    assert expired_hooks_2 == ["yui-2"]
    assert "shared-exp-2" in isolated_registry._theater_released_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="shared-exp-2", now=21.0
        )

    # 3. end_theater_session() on Lan evicts expired peer Yui (different session) and tombstones claim.
    expired_hooks_3: list[str] = []
    yui_3 = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-exp-3",
        ttl_seconds=10.0,
        session_scope=("story-3", "sess-yui-3", 1),
        now=10.0,
        isolated=True,
        on_release=lambda: expired_hooks_3.append("yui-3"),
    )
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-exp-3",
        ttl_seconds=60.0,
        session_scope=("story-3", "sess-lan-3", 1),
        now=10.0,
        isolated=True,
    )
    assert isolated_registry.end_theater_session(
        "story-3",
        "sess-lan-3",
        1,
        character_name="Lan",
        activity_claim_id="shared-exp-3",
        include_isolated=True,
        now=20.0,
    ) is True
    assert yui_3.phase is LeasePhase.EXPIRED
    assert expired_hooks_3 == ["yui-3"]
    assert "shared-exp-3" in isolated_registry._theater_released_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="shared-exp-3", now=21.0
        )

    # 4. release_theater_claim(scope="claim", include_isolated=False) evicts overdue isolated peer Yui
    #    and writes the claim tombstone so late replays cannot revive the claim.
    expired_hooks_4: list[str] = []
    yui_4 = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-exp-4",
        ttl_seconds=10.0,
        session_scope=("story-4", "sess-yui-4", 1),
        now=10.0,
        isolated=True,
        on_release=lambda: expired_hooks_4.append("yui-4"),
    )
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-exp-4",
        ttl_seconds=60.0,
        session_scope=("story-4", "sess-lan-4", 1),
        now=10.0,
        isolated=False,
    )
    assert isolated_registry.release_theater_claim(
        "",
        activity_claim_id="shared-exp-4",
        scope="claim",
        include_isolated=False,
        now=20.0,
    ) is True
    assert yui_4.phase is LeasePhase.EXPIRED
    assert expired_hooks_4 == ["yui-4"]
    assert "shared-exp-4" in isolated_registry._theater_released_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="shared-exp-4", now=21.0
        )


def test_theater_character_scoped_release_writes_per_char_tombstone_without_affecting_peers(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Per-character release fences delayed replays for that character while keeping peers live."""
    lan = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-w",
        ttl_seconds=10.0,
        session_scope=("story-w", "sess-lan", 0),
        now=100.0,
        isolated=True,
    )
    yui = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-w",
        ttl_seconds=10.0,
        session_scope=("story-w", "sess-yui", 0),
        now=100.0,
        isolated=True,
    )

    assert lan.release(scope="character", now=102.0) is True
    assert ("Lan", "shared-w") in isolated_registry._theater_released_char_claims
    assert "shared-w" not in isolated_registry._theater_released_claims

    # Delayed acquire / mark / session response for ("Lan", "shared-w") are all rejected.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="shared-w", now=105.0, isolated=True
        )
    assert isolated_registry.mark_theater_activity(
        "Lan", activity_claim_id="shared-w", now=105.0, include_isolated=True
    ) is False
    assert isolated_registry.note_theater_session_response(
        {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-w",
                "session_id": "sess-lan-late",
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": "Lan"},
        },
        activity_claim_id="shared-w",
        now=105.0,
        include_isolated=True,
    ) is False
    assert isolated_registry.is_theater_active("Lan", now=105.0) is False

    # Peer Yui and new peer Mika on the same claim stay unaffected.
    assert isolated_registry.is_theater_active("Yui", now=105.0) is True
    assert isolated_registry.refresh_theater_lease(
        yui, session_scope=("story-w", "sess-yui", 0), now=105.0
    ) is True
    mika = isolated_registry.acquire(
        "Mika",
        TakeoverKind.THEATER,
        owner_id="shared-w",
        ttl_seconds=10.0,
        session_scope=("story-w", "sess-mika", 0),
        now=105.0,
        isolated=True,
    )
    assert mika.phase is LeasePhase.ACTIVE

    # Refresh also rejects a live lease whose per-character pair has been tombstoned.
    isolated_registry._record_released_char_claim_locked("Mika", "shared-w", 106.0, 10.0)
    assert isolated_registry.refresh_theater_lease(mika, now=106.5) is False
    assert isolated_registry.refresh(mika, now=106.5) is False
    isolated_registry._theater_released_char_claims.pop(("Mika", "shared-w"), None)
    isolated_registry._theater_released_char_claim_expiries.pop(("Mika", "shared-w"), None)

    # Ending Mika's session while Yui is live fences Mika even for sessionless mark calls.
    assert isolated_registry.end_theater_session(
        "story-w",
        "sess-mika",
        1,
        character_name="Mika",
        activity_claim_id="shared-w",
        include_isolated=True,
        now=107.0,
        ttl_seconds=10.0,
    ) is True
    assert ("Mika", "shared-w") in isolated_registry._theater_released_char_claims
    assert isolated_registry.mark_theater_activity(
        "Mika", activity_claim_id="shared-w", now=108.0, ttl_seconds=10.0, include_isolated=True
    ) is False
    assert isolated_registry.is_theater_active("Yui", now=108.0) is True

    # Per-character tombstone expires after 5 * ttl (Mika used ttl=10 -> expiry at 157.0).
    assert isolated_registry.mark_theater_activity(
        "Mika", activity_claim_id="shared-w", now=156.5, ttl_seconds=10.0, include_isolated=True
    ) is False
    assert isolated_registry.mark_theater_activity(
        "Mika", activity_claim_id="shared-w", now=157.0, ttl_seconds=10.0, include_isolated=True
    ) is True
    # Lan's lease.release() used max(THEATER_ACTIVITY_TTL_SECONDS, 10) -> expiry at 102 + 600 = 702.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="shared-w", now=701.5)
    reacquired_lan = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="shared-w", now=702.0
    )
    assert reacquired_lan.phase is LeasePhase.ACTIVE


def test_has_blocking_activity_ignores_same_kind_legacy_slot_during_explicit_draining(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Explicit DRAINING VISIT/GAME lease does not falsely block by rescanning its own legacy slot."""
    visit_lease = isolated_registry.acquire(
        "Lan", TakeoverKind.VISIT, owner_id="v-drain", phase=LeasePhase.ACTIVE
    )
    visit_slot = {"visit_route_active": True, "visit_id": "v-drain"}
    isolated_registry._set_visit_state("Lan", visit_slot)
    assert visit_lease.payload.get("state") is visit_slot
    assert isolated_registry.has_blocking_activity(
        "Lan", include_theater=False, include_icebreaker=False
    ) is True

    assert visit_lease.enter_draining() is True
    assert visit_slot["visit_route_active"] is True
    assert isolated_registry.has_blocking_activity(
        "Lan", include_theater=False, include_icebreaker=False
    ) is False

    # A different kind's active legacy slot still blocks even while VISIT is draining.
    isolated_registry._game_states[("Lan", "soccer")] = {"game_route_active": True}
    assert isolated_registry.has_blocking_activity(
        "Lan", include_theater=False, include_icebreaker=False
    ) is True
    isolated_registry._game_states.pop(("Lan", "soccer"), None)
    assert visit_lease.release() is True

    # Same check for explicit GAME draining with its bound game_route_active slot still True.
    game_lease = isolated_registry.acquire(
        "Lan", TakeoverKind.GAME, owner_id="g-drain", phase=LeasePhase.ACTIVE
    )
    game_slot = {"game_route_active": True, "session_id": "g-drain"}
    isolated_registry._set_game_state(("Lan", "soccer"), game_slot)
    assert game_lease.enter_draining() is True
    assert isolated_registry.has_blocking_activity(
        "Lan", include_theater=False, include_icebreaker=False
    ) is False
    assert game_lease.release() is True


def test_bind_takeover_token_to_lease_retains_token_on_release_error(
    isolated_registry: TakeoverLeaseRegistry,
):
    """When release_token raises, on_released is skipped so the token remains for retry and peer hooks still run."""
    holder = {"token": object()}
    cleared: list[str] = []
    peer_hooks: list[str] = []
    should_fail = True

    def _release_token(tok):
        if should_fail:
            raise RuntimeError("transient_unmute_boom")
        assert tok is holder["token"]

    lease = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-err")
    bound_err = takeover_lease.bind_takeover_token_to_lease(
        lease,
        holder["token"],
        release_token=_release_token,
        is_token_current=lambda tok: holder["token"] is tok,
        on_released=lambda: (cleared.append("cleared"), holder.update(token=None)),
    )
    assert bound_err is True
    hook_added = lease.add_on_release_hook(lambda: peer_hooks.append("peer_ran"))
    assert hook_added is True

    released_err = lease.release()
    assert released_err is True
    assert cleared == []
    assert holder["token"] is not None
    assert peer_hooks == ["peer_ran"]

    # When release_token succeeds, on_released runs and clears the token.
    should_fail = False
    lease2 = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-ok")
    bound_ok = takeover_lease.bind_takeover_token_to_lease(
        lease2,
        holder["token"],
        release_token=_release_token,
        is_token_current=lambda tok: holder["token"] is tok,
        on_released=lambda: (cleared.append("cleared"), holder.update(token=None)),
    )
    assert bound_ok is True
    released_ok = lease2.release()
    assert released_ok is True
    assert cleared == ["cleared"]
    assert holder["token"] is None


def test_explicit_exclusive_supersede_and_icebreaker_release_prevent_zombie_legacy_promotion(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Superseding bound explicit VISIT/GAME/ICEBREAKER leases and releasing bound ICEBREAKER never re-promote zombie legacy leases."""
    # 1. Explicit bound VISIT superseded by same-kind acquire clears slot1 and never re-promotes after L2.release().
    v1 = isolated_registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v1", phase=LeasePhase.ACTIVE)
    v_slot1 = {"visit_route_active": True, "visit_id": "v1"}
    isolated_registry._set_visit_state("Lan", v_slot1)
    assert v1.payload.get("state") is v_slot1

    v2 = isolated_registry.acquire(
        "Lan", TakeoverKind.VISIT, owner_id="v2", allow_same_kind_supersede=True
    )
    assert v1.phase is LeasePhase.REVOKED
    assert v_slot1["visit_route_active"] is False
    assert "Lan" not in isolated_registry._visit_states
    assert v2.release() is True
    assert isolated_registry.get_exclusive_lease("Lan") is None
    assert isolated_registry.is_locked("Lan") is False

    # 2. Explicit bound GAME superseded by same-kind acquire clears state1 and never re-promotes after L2.release().
    g1 = isolated_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g1", phase=LeasePhase.ACTIVE)
    g_slot1 = {"game_route_active": True, "session_id": "g1"}
    isolated_registry._set_game_state(("Lan", "soccer"), g_slot1)
    assert g1.payload.get("state") is g_slot1

    g2 = isolated_registry.acquire(
        "Lan", TakeoverKind.GAME, owner_id="g2", allow_same_kind_supersede=True
    )
    assert g1.phase is LeasePhase.REVOKED
    assert g_slot1["game_route_active"] is False
    assert g2.release() is True
    assert isolated_registry.get_exclusive_lease("Lan") is None
    assert isolated_registry.is_locked("Lan") is False

    # 3a. Explicit bound ICEBREAKER abnormal release clears its exact slot and never re-promotes on later queries.
    i1 = isolated_registry.acquire(
        "Lan", TakeoverKind.ICEBREAKER, owner_id="i1", phase=LeasePhase.ACTIVE
    )
    i_slot1 = {"icebreaker_active": True, "session_id": "i1"}
    isolated_registry._set_icebreaker_state("Lan", i_slot1)
    assert i1.payload.get("state") is i_slot1
    assert i1.release() is True
    assert i_slot1["icebreaker_active"] is False
    assert "Lan" not in isolated_registry._icebreaker_states
    assert isolated_registry.get_exclusive_lease("Lan") is None
    assert isolated_registry.is_locked("Lan") is False

    # 3b. Explicit bound ICEBREAKER superseded by same-kind acquire clears slot and never re-promotes.
    i2 = isolated_registry.acquire(
        "Lan", TakeoverKind.ICEBREAKER, owner_id="i2", phase=LeasePhase.ACTIVE
    )
    i_slot2 = {"icebreaker_active": True, "session_id": "i2"}
    isolated_registry._set_icebreaker_state("Lan", i_slot2)
    i3 = isolated_registry.acquire(
        "Lan", TakeoverKind.ICEBREAKER, owner_id="i3", allow_same_kind_supersede=True
    )
    assert i2.phase is LeasePhase.REVOKED
    assert i_slot2["icebreaker_active"] is False
    assert "Lan" not in isolated_registry._icebreaker_states
    assert i3.release() is True
    assert isolated_registry.get_exclusive_lease("Lan") is None
    assert isolated_registry.is_locked("Lan") is False

    # 4. Handing over the exact same state dict to a superseding lease keeps its active flag intact.
    shared_visit = {"visit_route_active": True, "visit_id": "v-shared"}
    vs1 = isolated_registry.acquire(
        "Lan", TakeoverKind.VISIT, owner_id="v-shared", payload={"state": shared_visit}
    )
    isolated_registry._set_visit_state("Lan", shared_visit)
    vs2 = isolated_registry.acquire(
        "Lan",
        TakeoverKind.VISIT,
        owner_id="v-shared-2",
        payload={"state": shared_visit},
        allow_same_kind_supersede=True,
    )
    assert vs1.phase is LeasePhase.REVOKED
    assert shared_visit["visit_route_active"] is True
    assert isolated_registry._visit_states.get("Lan") is shared_visit
    assert vs2.release() is True
    assert shared_visit["visit_route_active"] is False
    assert isolated_registry.get_exclusive_lease("Lan") is None


def test_activate_rejects_expired_reserved_lease_and_runs_hooks_outside_lock(
    isolated_registry: TakeoverLeaseRegistry,
):
    """activate() expires overdue RESERVED leases and invokes hooks outside the lock."""
    events: list[tuple[str, bool]] = []
    expired_visit = isolated_registry.acquire(
        "Lan",
        TakeoverKind.VISIT,
        owner_id="v-exp",
        phase=LeasePhase.RESERVED,
        ttl_seconds=5.0,
        now=100.0,
        on_release=lambda: events.append(("expired", isolated_registry._lock.locked())),
    )
    ok_expired = expired_visit.activate(now=105.0)
    assert ok_expired is False
    assert expired_visit.phase is LeasePhase.EXPIRED
    assert events == [("expired", False)]
    assert isolated_registry.get_exclusive_lease("Lan", now=105.0) is None

    # Unexpired RESERVED lease still activates cleanly.
    live_visit = isolated_registry.acquire(
        "Lan",
        TakeoverKind.VISIT,
        owner_id="v-live",
        phase=LeasePhase.RESERVED,
        ttl_seconds=5.0,
        now=200.0,
    )
    ok_live = live_visit.activate(now=204.0)
    assert ok_live is True
    assert live_visit.phase is LeasePhase.ACTIVE
    live_visit.release(now=205.0)

    # Expired GAME RESERVED lease is also expired rather than activated, and standalone handles honor TTL.
    game_events: list[bool] = []
    expired_game = isolated_registry.acquire(
        "Mika",
        TakeoverKind.GAME,
        owner_id="g-exp",
        phase=LeasePhase.RESERVED,
        ttl_seconds=2.0,
        now=300.0,
        on_release=lambda: game_events.append(isolated_registry._lock.locked()),
    )
    ok_game = expired_game.activate(now=302.0)
    assert ok_game is False
    assert expired_game.phase is LeasePhase.EXPIRED
    assert game_events == [False]
    assert isolated_registry.get_exclusive_lease("Mika", now=302.0) is None


def test_release_theater_claim_honors_include_isolated_with_expected_lease_and_rejects_nameless_char_scope(
    isolated_registry: TakeoverLeaseRegistry,
):
    """expected_lease respects include_isolated=False and scope='character' rejects empty character names."""
    iso_lan = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="c-iso", now=100.0, isolated=True
    )
    # 1. Passing isolated expected_lease with include_isolated=False must preserve it.
    rel_blocked = isolated_registry.release_theater_claim(
        "Lan",
        activity_claim_id="c-iso",
        expected_lease=iso_lan,
        scope="character",
        include_isolated=False,
        now=101.0,
    )
    assert rel_blocked is False
    assert iso_lan.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Lan", now=101.0) is True

    # 2. Claim-scoped release of a non-isolated expected_lease with include_isolated=False preserves isolated siblings.
    non_iso_yui = isolated_registry.acquire(
        "Yui", TakeoverKind.THEATER, owner_id="c-iso", now=102.0, isolated=False
    )
    rel_mixed = isolated_registry.release_theater_claim(
        "Yui",
        activity_claim_id="c-iso",
        expected_lease=non_iso_yui,
        scope="claim",
        include_isolated=False,
        now=103.0,
    )
    assert rel_mixed is True
    assert non_iso_yui.phase is LeasePhase.RELEASED
    assert iso_lan.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Lan", now=103.0) is True
    assert isolated_registry.is_theater_active("Yui", now=103.0) is False

    # 3. scope='character' without a character name or expected_lease raises ValueError instead of clearing whole claim.
    iso_mika = isolated_registry.acquire(
        "Mika", TakeoverKind.THEATER, owner_id="c-iso", now=104.0, isolated=True
    )
    with pytest.raises(ValueError, match="lanlan_name is required"):
        isolated_registry.release_theater_claim(
            "", activity_claim_id="c-iso", scope="character", now=105.0
        )
    assert iso_lan.phase is LeasePhase.ACTIVE
    assert iso_mika.phase is LeasePhase.ACTIVE

    # Explicit scope='claim' with include_isolated=True releases every sibling cleanly.
    rel_all = isolated_registry.release_theater_claim(
        "", activity_claim_id="c-iso", scope="claim", include_isolated=True, now=106.0
    )
    assert rel_all is True
    assert iso_lan.phase is LeasePhase.RELEASED
    assert iso_mika.phase is LeasePhase.RELEASED


def test_unbound_explicit_theater_lease_is_not_ended_by_peer_session_scope(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Ending a peer's session never terminates an unbound explicit handle sharing the same claim."""
    lan_unbound = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="shared-scope-c",
        session_scope=None,
        now=100.0,
        isolated=True,
    )
    yui_bound = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="shared-scope-c",
        session_scope=("story-s", "sess-yui", 0),
        now=101.0,
        isolated=True,
    )

    # Ending Yui's session terminates only Yui and clears stale claim-level session scope.
    ended = isolated_registry.end_theater_session(
        "story-s",
        "sess-yui",
        0,
        character_name="Yui",
        activity_claim_id="shared-scope-c",
        include_isolated=True,
        now=102.0,
    )
    assert ended is True
    assert yui_bound.phase is LeasePhase.RELEASED
    assert lan_unbound.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Lan", now=102.0) is True
    assert "shared-scope-c" not in isolated_registry._theater_claim_sessions

    # Unbound Lan must NOT block cancelled-start retirement for Yui's session scope.
    can_retire = isolated_registry.can_retire_cancelled_theater_start(
        "story-s", "sess-yui", 0, "other-claim", now=102.0
    )
    assert can_retire is True

    # Caller explicitly targeting unbound Lan can still clean Lan precisely.
    ended_lan = isolated_registry.end_theater_session(
        "story-other",
        "sess-other",
        0,
        character_name="Lan",
        activity_claim_id="shared-scope-c",
        include_isolated=True,
        now=103.0,
    )
    assert ended_lan is True
    assert lan_unbound.phase is LeasePhase.RELEASED


def test_mark_and_note_theater_activity_flush_expiry_hooks_before_installing_replacement(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Reentrant clear/end inside an expired lease's hook prevents a stale True return."""
    # 1. mark_theater_activity: expired hook observes no replacement yet and calls clear_theater_activity -> False.
    hook_calls: list[tuple[str, bool]] = []
    old_mark = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="reent-mark",
        ttl_seconds=5.0,
        now=100.0,
        on_release=lambda: (
            hook_calls.append(("mark_hook", isolated_registry.is_theater_active("Lan", now=106.0))),
            isolated_registry.clear_theater_activity("Lan", activity_claim_id="reent-mark", now=106.0),
        ),
    )
    marked = isolated_registry.mark_theater_activity(
        "Lan", activity_claim_id="reent-mark", now=106.0
    )
    assert marked is False
    assert old_mark.phase is LeasePhase.EXPIRED
    assert hook_calls == [("mark_hook", False)]
    assert isolated_registry.is_theater_active("Lan", now=106.0) is False

    # 2. Non-terminal note_theater_session_response: expired hook observes no replacement yet and clears -> False.
    old_note = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="reent-note",
        ttl_seconds=5.0,
        now=200.0,
        on_release=lambda: (
            hook_calls.append(("note_hook", isolated_registry.is_theater_active("Yui", now=206.0))),
            isolated_registry.clear_theater_activity("Yui", activity_claim_id="reent-note", now=206.0),
        ),
    )
    resp = {
        "ok": True,
        "session": {
            "status": "active",
            "story_package_id": "st-r",
            "session_id": "sess-r",
            "lifecycle_revision": 0,
        },
        "participants": {"catgirl_name": "Yui"},
    }
    claimed = isolated_registry.note_theater_session_response(
        resp, activity_claim_id="reent-note", now=206.0
    )
    assert claimed is False
    assert old_note.phase is LeasePhase.EXPIRED
    assert hook_calls == [("mark_hook", False), ("note_hook", False)]
    assert isolated_registry.is_theater_active("Yui", now=206.0) is False

    # 3. Benign expiry hook (no reentrant clear) still allows creating the replacement lease.
    benign_ran: list[str] = []
    isolated_registry.acquire(
        "Mika",
        TakeoverKind.THEATER,
        owner_id="benign-c",
        ttl_seconds=5.0,
        now=300.0,
        on_release=lambda: benign_ran.append("benign"),
    )
    marked_ok = isolated_registry.mark_theater_activity(
        "Mika", activity_claim_id="benign-c", now=306.0
    )
    assert marked_ok is True
    assert benign_ran == ["benign"]
    assert isolated_registry.is_theater_active("Mika", now=306.0) is True


def test_release_character_theater_leases_retires_old_name_without_claim_tombstone(
    isolated_registry: TakeoverLeaseRegistry,
):
    """release_character_theater_leases clears old_name leases while letting the renamed character keep the claim."""
    lan_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-rename",
        session_scope=("st-1", "sess-1", 0),
        now=100.0,
        isolated=True,
    )
    other_lease = isolated_registry.acquire(
        "Mika",
        TakeoverKind.THEATER,
        owner_id="win-other",
        now=100.0,
        isolated=True,
    )
    count = isolated_registry.release_character_theater_leases("Lan", now=105.0)
    assert count == 1
    assert lan_lease.phase is LeasePhase.RELEASED
    assert isolated_registry.is_theater_active("Lan", now=105.0) is False
    assert other_lease.phase is LeasePhase.ACTIVE

    # Delayed replay for retired old name is fenced by per-character tombstone.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-rename", now=106.0)

    # Renamed character Yui can still acquire under the same window claim.
    yui_lease = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="win-rename",
        session_scope=("st-1", "sess-1", 0),
        now=107.0,
        isolated=True,
    )
    assert yui_lease.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Yui", now=107.0) is True


def test_theater_lease_session_scope_never_leaks_peer_scope_to_unknown_or_released_characters(
    isolated_registry: TakeoverLeaseRegistry,
):
    """get_theater_lease_session_scope never leaks a peer's claim scope to unknown or released characters."""
    yui_lease = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="c-shared",
        session_scope=("st-1", "sess-yui", 0),
        now=100.0,
        isolated=True,
    )
    lan_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-shared",
        session_scope=("st-1", "sess-lan", 0),
        now=101.0,
        isolated=True,
    )
    released_lan = lan_lease.release(scope="character", now=102.0)
    assert released_lan is True

    # Unknown and already-released characters must return None, never Yui's claim-level scope.
    assert isolated_registry.get_theater_lease_session_scope("Ghost", owner_id="c-shared") is None
    assert isolated_registry.get_theater_lease_session_scope("Lan", owner_id="c-shared") is None
    assert isolated_registry.get_theater_lease_session_scope("Yui", owner_id="c-shared") == (
        "st-1",
        "sess-yui",
        0,
    )

    # Real dict-only legacy entry (present in _theater_activity_claims without a tracked handle) still falls back.
    isolated_registry._theater_activity_claims["Mika"] = {"c-shared": 103.0}
    assert isolated_registry.get_theater_lease_session_scope("Mika", owner_id="c-shared") == (
        "st-1",
        "sess-yui",
        0,
    )

    # Legacy empty-owner_id branch ignores orphan _theater_legacy_sessions without active legacy entries.
    isolated_registry._theater_legacy_sessions["GhostLegacy"] = ("st-legacy", "sess-legacy", 0)
    assert isolated_registry.get_theater_lease_session_scope("GhostLegacy") is None
    legacy_lease = isolated_registry.acquire(
        "Hana",
        TakeoverKind.THEATER,
        owner_id="",
        session_scope=("st-h", "sess-h", 1),
        now=104.0,
    )
    assert isolated_registry.get_theater_lease_session_scope("Hana") == ("st-h", "sess-h", 1)
    legacy_lease.release(now=105.0)
    yui_lease.release(now=105.0)


def test_acquire_theater_isolated_flushes_expiry_hooks_before_installing_replacement(
    isolated_registry: TakeoverLeaseRegistry,
):
    """acquire(THEATER, isolated=True) flushes overdue slot hooks before installing a new handle."""
    seen: list[bool] = []
    old_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-acq",
        ttl_seconds=5.0,
        now=100.0,
        on_release=lambda: (
            seen.append(isolated_registry.is_theater_active("Lan", now=106.0)),
            isolated_registry.clear_theater_activity("Lan", activity_claim_id="c-acq", now=106.0),
        ),
    )

    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="c-acq",
            ttl_seconds=5.0,
            now=106.0,
            isolated=True,
        )

    assert old_lease.phase is LeasePhase.EXPIRED
    assert seen == [False]
    assert isolated_registry.is_theater_active("Lan", now=106.0) is False

    # Benign expiry hook (no reentrant clear) still lets acquire(..., isolated=True) succeed cleanly.
    benign_seen: list[bool] = []
    old_benign = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="c-acq-ok",
        ttl_seconds=5.0,
        now=200.0,
        on_release=lambda: benign_seen.append(isolated_registry.is_theater_active("Yui", now=206.0)),
    )
    new_benign = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="c-acq-ok",
        ttl_seconds=5.0,
        now=206.0,
        isolated=True,
    )
    assert old_benign.phase is LeasePhase.EXPIRED
    assert benign_seen == [False]
    assert new_benign.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Yui", now=206.0) is True
    new_benign.release(now=207.0)


def test_release_character_theater_leases_migrates_and_supports_rename_back_and_multi_window(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Renaming migrates unexpired theater leases (multi-window + legacy), supports A->B->A, and skips expired/closed claims."""
    # 1. Two concurrent windows + legacy unowned lease on Lan (ttl=60s, expires at 160.0).
    lan_w1 = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-1",
        ttl_seconds=60.0,
        session_scope=("st-1", "sess-1", 0),
        now=100.0,
        isolated=True,
    )
    lan_w2 = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-2",
        ttl_seconds=60.0,
        session_scope=("st-2", "sess-2", 0),
        now=100.0,
        isolated=True,
    )
    lan_legacy = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=60.0,
        session_scope=("st-leg", "sess-leg", 0),
        now=100.0,
    )
    # Also record an explicit non-rename character-scoped tombstone on Lan for an unrelated claim.
    manual_lan = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-manual", ttl_seconds=60.0, now=100.0
    )
    manual_released = manual_lan.release(scope="character", now=101.0)
    assert manual_released is True

    # 2. Rename Lan -> Yui at t=110.0: retires Lan and migrates win-1, win-2, and legacy to Yui.
    migrated_count = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=110.0
    )
    assert migrated_count == 3
    assert lan_w1.phase is LeasePhase.RELEASED
    assert lan_w2.phase is LeasePhase.RELEASED
    assert lan_legacy.phase is LeasePhase.RELEASED
    assert isolated_registry.is_theater_active("Lan", now=110.0) is False
    assert isolated_registry.is_theater_active("Yui", now=110.0) is True

    yui_w1 = isolated_registry.get_theater_lease("Yui", owner_id="win-1", now=110.0)
    yui_w2 = isolated_registry.get_theater_lease("Yui", owner_id="win-2", now=110.0)
    assert yui_w1 is not None and yui_w1._isolated is True and yui_w1.last_refreshed_at == 100.0
    assert yui_w2 is not None and yui_w2._isolated is True and yui_w2.last_refreshed_at == 100.0
    assert isolated_registry.get_theater_lease_session_scope("Yui", owner_id="win-1") == (
        "st-1",
        "sess-1",
        0,
    )
    assert isolated_registry.get_theater_lease_session_scope("Yui", owner_id="win-2") == (
        "st-2",
        "sess-2",
        0,
    )
    assert isolated_registry.get_theater_lease_session_scope("Yui") == ("st-leg", "sess-leg", 0)

    # Delayed response carrying retired name Lan under win-1/win-2 is still fenced.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-1", now=111.0)

    # 3. Closing win-1 (claim-wide) drops win-1 while keeping win-2 active on Yui.
    w1_closed = isolated_registry.release_theater_claim(
        "Yui", activity_claim_id="win-1", scope="claim", include_isolated=True, now=112.0
    )
    assert w1_closed is True
    assert yui_w1.phase is LeasePhase.RELEASED
    assert yui_w2.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_active("Yui", now=112.0) is True

    # 4. Rename back Yui -> Hana -> Lan without any intervening turn on win-2!
    hop1 = isolated_registry.release_character_theater_leases("Yui", renamed_to="Hana", now=113.0)
    assert hop1 == 2
    assert isolated_registry.is_theater_active("Yui", now=113.0) is False
    assert isolated_registry.is_theater_active("Hana", now=113.0) is True
    hop2 = isolated_registry.release_character_theater_leases("Hana", renamed_to="Lan", now=114.0)
    assert hop2 == 2
    assert isolated_registry.is_theater_active("Hana", now=114.0) is False
    assert isolated_registry.is_theater_active("Lan", now=114.0) is True

    # Delayed Hana/Yui replays for win-2 remain fenced, while Lan + win-2 is active and refreshable.
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Hana", TakeoverKind.THEATER, owner_id="win-2", now=115.0)
    lan_w2_back = isolated_registry.get_theater_lease("Lan", owner_id="win-2", now=115.0)
    assert lan_w2_back is not None and lan_w2_back.phase is LeasePhase.ACTIVE
    assert lan_w2_back.last_refreshed_at == 100.0
    # Original TTL deadline (100.0 + 60.0 = 160.0) is preserved unless refreshed.
    assert isolated_registry.is_theater_active("Lan", now=159.0) is True
    refreshed_back = isolated_registry.refresh_theater_lease(lan_w2_back, now=116.0)
    assert refreshed_back is True

    # Closed claim win-1 stays permanently tombstoned across rename-back!
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-1", now=116.0)
    # Explicit non-rename char tombstone win-manual (never held by Hana) stays fenced too!
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-manual", now=116.0)

    # 5. Already-expired leases at rename time transition to EXPIRED and are NOT migrated.
    exp_src = isolated_registry.acquire(
        "Mio", TakeoverKind.THEATER, owner_id="win-exp-mig", ttl_seconds=5.0, now=100.0
    )
    exp_count = isolated_registry.release_character_theater_leases(
        "Mio", renamed_to="Sora", now=110.0
    )
    assert exp_count == 0
    assert exp_src.phase is LeasePhase.EXPIRED
    assert isolated_registry.is_theater_active("Sora", now=110.0) is False


def test_theater_preflush_cap_runs_remaining_expiry_hooks_without_installing_replacement(
    isolated_registry: TakeoverLeaseRegistry,
):
    """After 8 cascading pre-flush rounds, the 9th overdue hook runs before any replacement is installed."""

    def _seed_cascade(char: str, claim: str, seen_active: list[bool]) -> None:
        remaining = [8]

        def _make_hook(idx: int):
            def _hook() -> None:
                seen_active.append(isolated_registry.is_theater_active(char, now=200.0))
                if remaining[0] > 0:
                    remaining[0] -= 1
                    isolated_registry.acquire(
                        char,
                        TakeoverKind.THEATER,
                        owner_id=claim,
                        ttl_seconds=1.0,
                        now=100.0,
                        on_release=_make_hook(idx + 1),
                    )

            return _hook

        isolated_registry.acquire(
            char,
            TakeoverKind.THEATER,
            owner_id=claim,
            ttl_seconds=1.0,
            now=100.0,
            on_release=_make_hook(0),
        )

    # 1. acquire(THEATER)
    seen_acq: list[bool] = []
    _seed_cascade("Lan", "c-cap-acq", seen_acq)
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="c-cap-acq",
            ttl_seconds=10.0,
            now=200.0,
            isolated=True,
        )
    assert len(seen_acq) == 9
    assert seen_acq == [False] * 9
    assert isolated_registry.is_theater_active("Lan", now=200.0) is False

    # 2. mark_theater_activity
    seen_mark: list[bool] = []
    _seed_cascade("Yui", "c-cap-mark", seen_mark)
    marked = isolated_registry.mark_theater_activity(
        "Yui", activity_claim_id="c-cap-mark", now=200.0
    )
    assert marked is False
    assert len(seen_mark) == 9
    assert seen_mark == [False] * 9
    assert isolated_registry.is_theater_active("Yui", now=200.0) is False

    # 3. non-ended note_theater_session_response
    seen_note: list[bool] = []
    _seed_cascade("Mika", "c-cap-note", seen_note)
    resp = {
        "ok": True,
        "session": {
            "status": "active",
            "story_package_id": "st-cap",
            "session_id": "sess-cap",
            "lifecycle_revision": 0,
        },
        "participants": {"catgirl_name": "Mika"},
    }
    claimed = isolated_registry.note_theater_session_response(
        resp, activity_claim_id="c-cap-note", now=200.0
    )
    assert claimed is False
    assert len(seen_note) == 9
    assert seen_note == [False] * 9
    assert isolated_registry.is_theater_active("Mika", now=200.0) is False


def test_theater_preflush_resamples_clock_after_expiry_hooks_without_charging_ttl(
    isolated_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """When now is None, replacement theater leases sample time.monotonic() after expiry hooks finish."""
    clock = [10.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])

    # 1. acquire(THEATER) with now=None: expiry hook advances clock 11.5 -> 12.0 while ttl=1.0.
    isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-clk-acq",
        ttl_seconds=1.0,
        on_release=lambda: clock.__setitem__(0, 12.0),
    )
    clock[0] = 11.5
    new_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="c-clk-acq",
        ttl_seconds=1.0,
        isolated=True,
    )
    assert new_lease.phase is LeasePhase.ACTIVE
    assert new_lease.last_refreshed_at == 12.0
    assert isolated_registry.is_theater_active("Lan", now=12.5) is True
    assert isolated_registry.is_theater_active("Lan", now=13.0) is False

    # 2. mark_theater_activity with now=None.
    clock[0] = 20.0
    isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="c-clk-mark",
        ttl_seconds=1.0,
        on_release=lambda: clock.__setitem__(0, 22.0),
    )
    clock[0] = 21.5
    marked = isolated_registry.mark_theater_activity(
        "Yui", activity_claim_id="c-clk-mark", ttl_seconds=1.0
    )
    assert marked is True
    yui_lease = isolated_registry.get_theater_lease("Yui", owner_id="c-clk-mark", now=22.5)
    assert yui_lease is not None and yui_lease.last_refreshed_at == 22.0
    assert isolated_registry.is_theater_active("Yui", now=22.5, ttl_seconds=1.0) is True

    # 3. non-ended note_theater_session_response with now=None.
    clock[0] = 30.0
    isolated_registry.acquire(
        "Mika",
        TakeoverKind.THEATER,
        owner_id="c-clk-note",
        ttl_seconds=1.0,
        on_release=lambda: clock.__setitem__(0, 32.0),
    )
    clock[0] = 31.5
    resp = {
        "ok": True,
        "session": {
            "status": "active",
            "story_package_id": "st-clk",
            "session_id": "sess-clk",
            "lifecycle_revision": 0,
        },
        "participants": {"catgirl_name": "Mika"},
    }
    noted = isolated_registry.note_theater_session_response(
        resp, activity_claim_id="c-clk-note", ttl_seconds=1.0
    )
    assert noted is True
    mika_lease = isolated_registry.get_theater_lease("Mika", owner_id="c-clk-note", now=32.5)
    assert mika_lease is not None and mika_lease.last_refreshed_at == 32.0
    assert isolated_registry.is_theater_active("Mika", now=32.5, ttl_seconds=1.0) is True

    # 4. Explicit now=... preserves fixed-clock semantics even if expiry hook advances monotonic().
    clock[0] = 40.0
    isolated_registry.acquire(
        "Hana",
        TakeoverKind.THEATER,
        owner_id="c-clk-fixed",
        ttl_seconds=1.0,
        now=40.0,
        on_release=lambda: clock.__setitem__(0, 99.0),
    )
    fixed_lease = isolated_registry.acquire(
        "Hana",
        TakeoverKind.THEATER,
        owner_id="c-clk-fixed",
        ttl_seconds=1.0,
        now=41.5,
    )
    assert fixed_lease.phase is LeasePhase.ACTIVE
    assert fixed_lease.last_refreshed_at == 41.5


def test_external_route_and_lifecycle_guards_align_on_active_icebreaker(
    clean_global_registry: TakeoverLeaseRegistry,
):
    """Active ICEBREAKER aligns is_external_route_locked, is_route_slot_taken, and is_character_lifecycle_locked."""
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-guard-1")

    assert external_route_registry.is_external_route_locked("Lan") is True
    assert external_route_registry.is_external_route_locked("Lan", exclude_kind="game") is True
    assert external_route_registry.is_external_route_locked("Lan", exclude_kind="visit") is True
    assert (
        external_route_registry.is_external_route_locked("Lan", exclude_kind="icebreaker") is False
    )
    assert external_route_registry.is_external_route_locked("Lan ") is False

    assert external_route_registry.is_route_slot_taken("Lan", kind="game") is True
    assert external_route_registry.is_route_slot_taken("Lan", kind="visit") is True
    assert external_route_registry.is_route_slot_taken("Lan", kind="icebreaker") is False
    assert external_route_registry.is_character_lifecycle_locked("Lan") is True

    with pytest.raises(TakeoverConflictError) as exc_info:
        clean_global_registry.acquire("Lan", TakeoverKind.CHARACTER_MUTATION, owner_id="rename")
    assert exc_info.value.blocking_kind is TakeoverKind.ICEBREAKER

    icebreaker_route_state.finalize_icebreaker_route("Lan", "ice-guard-1")
    assert external_route_registry.is_external_route_locked("Lan") is False
    assert external_route_registry.is_route_slot_taken("Lan", kind="game") is False
    assert external_route_registry.is_character_lifecycle_locked("Lan") is False


def test_rename_tombstone_lifting_requires_ownership_and_survives_unrelated_renames_swaps_and_deletes(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Per-character rename tombstones only lift for the owning renamed lineage, never for unrelated renames or deletes."""
    # 1. Unrelated rename Mika -> Lan while Yui holds win-1 (both live and after expiry) keeps ("Lan", "win-1") tombstoned.
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-1", ttl_seconds=10.0, now=100.0
    )
    rel_1 = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=101.0, ttl_seconds=10.0
    )
    assert rel_1 == 1
    assert isolated_registry._theater_rename_retired_char_claims.get(("Lan", "win-1")) == "Yui"

    # While Yui still holds win-1 live, unrelated Mika -> Lan must NOT lift ("Lan", "win-1").
    rel_mika_live = isolated_registry.release_character_theater_leases(
        "Mika", renamed_to="Lan", now=102.0, ttl_seconds=10.0
    )
    assert rel_mika_live == 0
    assert ("Lan", "win-1") in isolated_registry._theater_released_char_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-1", ttl_seconds=10.0, now=103.0
        )
    assert isolated_registry.is_theater_active("Yui", now=103.0, ttl_seconds=10.0) is True
    assert isolated_registry.is_theater_active("Lan", now=103.0, ttl_seconds=10.0) is False

    # Even after win-1 expires on Yui (while tombstone retention is still active), another unrelated rename to Lan must NOT lift it.
    rel_sora_exp = isolated_registry.release_character_theater_leases(
        "Sora", renamed_to="Lan", now=115.0, ttl_seconds=10.0
    )
    assert rel_sora_exp == 0
    assert ("Lan", "win-1") in isolated_registry._theater_released_char_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-1", ttl_seconds=10.0, now=116.0
        )

    # 2. Three-way swap Lan -> Temp, Yui -> Lan, Temp -> Yui (only Lan had win-lan): ("Lan", "win-lan") stays tombstoned.
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-lan", ttl_seconds=10.0, now=200.0
    )
    swap_1 = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Temp", now=201.0, ttl_seconds=10.0
    )
    assert swap_1 == 1
    swap_2 = isolated_registry.release_character_theater_leases(
        "Yui", renamed_to="Lan", now=202.0, ttl_seconds=10.0
    )
    assert swap_2 == 0
    assert ("Lan", "win-lan") in isolated_registry._theater_released_char_claims
    swap_3 = isolated_registry.release_character_theater_leases(
        "Temp", renamed_to="Yui", now=203.0, ttl_seconds=10.0
    )
    assert swap_3 == 1
    assert ("Lan", "win-lan") in isolated_registry._theater_released_char_claims
    assert isolated_registry._theater_rename_retired_char_claims.get(("Lan", "win-lan")) == "Yui"
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-lan", ttl_seconds=10.0, now=204.0
        )
    assert isolated_registry.is_theater_active("Lan", now=204.0, ttl_seconds=10.0) is False
    assert isolated_registry.is_theater_active("Yui", now=204.0, ttl_seconds=10.0) is True

    # 3. Non-migrating release_character_theater_leases(renamed_to=None) never marks rename-retired; Mika -> Lan cannot lift it.
    isolated_registry.acquire(
        "Rei", TakeoverKind.THEATER, owner_id="win-del", ttl_seconds=10.0, now=300.0
    )
    del_rel = isolated_registry.release_character_theater_leases(
        "Rei", now=301.0, ttl_seconds=10.0
    )
    assert del_rel == 1
    assert ("Rei", "win-del") not in isolated_registry._theater_rename_retired_char_claims
    mika_to_rei = isolated_registry.release_character_theater_leases(
        "Mika", renamed_to="Rei", now=302.0, ttl_seconds=10.0
    )
    assert mika_to_rei == 0
    assert ("Rei", "win-del") in isolated_registry._theater_released_char_claims
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Rei", TakeoverKind.THEATER, owner_id="win-del", ttl_seconds=10.0, now=303.0
        )

    # 4. Deleting the renamed target (whether lease is live or already expired) drops lineage ownership so a newly renamed character of the same name cannot lift the original tombstone.
    isolated_registry.acquire(
        "Aoi", TakeoverKind.THEATER, owner_id="win-del-chain", ttl_seconds=10.0, now=400.0
    )
    isolated_registry.acquire(
        "Aoi", TakeoverKind.THEATER, owner_id="win-del-chain-exp", ttl_seconds=5.0, now=400.0
    )
    chain_1 = isolated_registry.release_character_theater_leases(
        "Aoi", renamed_to="Rin", now=401.0, ttl_seconds=10.0
    )
    assert chain_1 == 2
    assert isolated_registry._theater_rename_retired_char_claims.get(("Aoi", "win-del-chain")) == "Rin"
    assert isolated_registry._theater_rename_retired_char_claims.get(("Aoi", "win-del-chain-exp")) == "Rin"
    # At t=406.0: win-del-chain is live on Rin while win-del-chain-exp has already expired on Rin.
    chain_del = isolated_registry.release_character_theater_leases(
        "Rin", now=406.0, ttl_seconds=10.0
    )
    assert chain_del == 1
    assert ("Aoi", "win-del-chain") not in isolated_registry._theater_rename_retired_char_claims
    assert ("Aoi", "win-del-chain-exp") not in isolated_registry._theater_rename_retired_char_claims
    fresh_rin_to_aoi = isolated_registry.release_character_theater_leases(
        "Rin", renamed_to="Aoi", now=407.0, ttl_seconds=10.0
    )
    assert fresh_rin_to_aoi == 0
    assert ("Aoi", "win-del-chain") in isolated_registry._theater_released_char_claims
    assert ("Aoi", "win-del-chain-exp") in isolated_registry._theater_released_char_claims

    # 5. Multi-hop rename-back Koko -> Nori -> Momo -> Koko lifts tombstones cleanly both when live and after mid-chain expiry.
    isolated_registry.acquire(
        "Koko", TakeoverKind.THEATER, owner_id="win-hop-live", ttl_seconds=10.0, now=500.0
    )
    isolated_registry.acquire(
        "Koko", TakeoverKind.THEATER, owner_id="win-hop-exp", ttl_seconds=5.0, now=500.0
    )
    hop_1 = isolated_registry.release_character_theater_leases(
        "Koko", renamed_to="Nori", now=501.0, ttl_seconds=10.0
    )
    assert hop_1 == 2
    assert isolated_registry._theater_rename_retired_char_claims.get(("Koko", "win-hop-live")) == "Nori"
    assert isolated_registry._theater_rename_retired_char_claims.get(("Koko", "win-hop-exp")) == "Nori"

    # At t=506.0: win-hop-exp expired on Nori, win-hop-live is still active.
    hop_2 = isolated_registry.release_character_theater_leases(
        "Nori", renamed_to="Momo", now=506.0, ttl_seconds=10.0
    )
    assert hop_2 == 1
    assert isolated_registry._theater_rename_retired_char_claims.get(("Koko", "win-hop-live")) == "Momo"
    assert isolated_registry._theater_rename_retired_char_claims.get(("Koko", "win-hop-exp")) == "Momo"

    hop_3 = isolated_registry.release_character_theater_leases(
        "Momo", renamed_to="Koko", now=507.0, ttl_seconds=10.0
    )
    assert hop_3 == 1
    assert ("Koko", "win-hop-live") not in isolated_registry._theater_released_char_claims
    assert ("Koko", "win-hop-exp") not in isolated_registry._theater_released_char_claims
    assert isolated_registry.is_theater_active("Koko", now=507.0, ttl_seconds=10.0) is True
    reacq_exp = isolated_registry.acquire(
        "Koko", TakeoverKind.THEATER, owner_id="win-hop-exp", ttl_seconds=10.0, now=508.0
    )
    assert reacq_exp.phase is LeasePhase.ACTIVE
    assert reacq_exp.lanlan_name == "Koko"


def test_release_character_theater_leases_honors_compat_view_refresh_without_timestamp_drift(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Compat-view timestamp refreshes prevent false expiry on rename and sync migrated lease timestamps with zero drift."""
    # 1. Claimed lease refreshed via compat view past initial TTL still migrates with synced timestamp.
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-compat", ttl_seconds=60.0, now=100.0
    )
    isolated_registry._theater_activity_claims["Lan"]["win-compat"] = 150.0
    assert isolated_registry.is_theater_active("Lan", now=170.0, ttl_seconds=60.0) is True

    migrated_claimed = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=170.0, ttl_seconds=60.0
    )
    assert migrated_claimed == 1
    assert isolated_registry.is_theater_active("Lan", now=170.0, ttl_seconds=60.0) is False
    assert isolated_registry.is_theater_active("Yui", now=170.0, ttl_seconds=60.0) is True
    yui_lease = isolated_registry.get_theater_lease(
        "Yui", owner_id="win-compat", now=170.0, ttl_seconds=60.0
    )
    assert yui_lease is not None
    assert yui_lease.last_refreshed_at == 150.0
    assert isolated_registry._theater_activity_claims["Yui"]["win-compat"] == 150.0

    # Second hop immediately after keeps exact 150.0 timestamp without drifting or expiring.
    migrated_claimed_hop2 = isolated_registry.release_character_theater_leases(
        "Yui", renamed_to="Hana", now=175.0, ttl_seconds=60.0
    )
    assert migrated_claimed_hop2 == 1
    hana_lease = isolated_registry.get_theater_lease(
        "Hana", owner_id="win-compat", now=175.0, ttl_seconds=60.0
    )
    assert hana_lease is not None
    assert hana_lease.last_refreshed_at == 150.0
    assert isolated_registry._theater_activity_claims["Hana"]["win-compat"] == 150.0

    # 2. Legacy lease refreshed via compat view past initial TTL also migrates with zero timestamp drift.
    isolated_registry.acquire(
        "Mika", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=100.0
    )
    isolated_registry._theater_last_activity["Mika"] = 150.0
    assert isolated_registry.is_theater_active("Mika", now=170.0, ttl_seconds=60.0) is True

    migrated_legacy = isolated_registry.release_character_theater_leases(
        "Mika", renamed_to="Sora", now=170.0, ttl_seconds=60.0
    )
    assert migrated_legacy == 1
    assert isolated_registry.is_theater_active("Mika", now=170.0, ttl_seconds=60.0) is False
    assert isolated_registry.is_theater_active("Sora", now=170.0, ttl_seconds=60.0) is True
    sora_legacy = isolated_registry.get_theater_lease(
        "Sora", owner_id="", now=170.0, ttl_seconds=60.0
    )
    assert sora_legacy is not None
    assert sora_legacy.last_refreshed_at == 150.0
    assert isolated_registry._theater_last_activity["Sora"] == 150.0

    # 3. Even before initial TTL expires, compat-view refresh produces zero lease-vs-dict drift on rename.
    isolated_registry.acquire(
        "Rei", TakeoverKind.THEATER, owner_id="win-drift", ttl_seconds=60.0, now=100.0
    )
    isolated_registry._theater_activity_claims["Rei"]["win-drift"] = 140.0
    migrated_nodrift = isolated_registry.release_character_theater_leases(
        "Rei", renamed_to="Aoi", now=145.0, ttl_seconds=60.0
    )
    assert migrated_nodrift == 1
    aoi_lease = isolated_registry.get_theater_lease(
        "Aoi", owner_id="win-drift", now=145.0, ttl_seconds=60.0
    )
    assert aoi_lease is not None
    assert aoi_lease.last_refreshed_at == 140.0
    assert isolated_registry._theater_activity_claims["Aoi"]["win-drift"] == 140.0


def test_legacy_theater_rename_pointer_release_forwarding_and_invalidation(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Unnamed legacy rename pointers release untouched migrated leases, forward multi-hop, and invalidate safely."""
    # 1. Tracked legacy lease migrated Lan -> Yui releases via old name Lan.
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=100.0
    )
    migrated = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=110.0, ttl_seconds=60.0
    )
    assert migrated == 1
    yui_leg = isolated_registry.get_theater_lease("Yui", owner_id="", now=110.0, ttl_seconds=60.0)
    assert yui_leg is not None
    released = isolated_registry.release_theater_claim(
        "Lan", activity_claim_id="", now=115.0, ttl_seconds=60.0
    )
    assert released is True
    assert yui_leg.phase is LeasePhase.RELEASED
    assert isolated_registry.is_theater_active("Yui", now=115.0, ttl_seconds=60.0) is False
    released_again = isolated_registry.release_theater_claim(
        "Lan", activity_claim_id="", now=116.0, ttl_seconds=60.0
    )
    assert released_again is False

    # 2. Dict-only legacy entry migrated DictA -> DictB releases via old name DictA.
    isolated_registry._theater_last_activity["DictA"] = 200.0
    migrated_dict = isolated_registry.release_character_theater_leases(
        "DictA", renamed_to="DictB", now=205.0, ttl_seconds=60.0
    )
    assert migrated_dict == 1
    assert isolated_registry.is_theater_active("DictB", now=205.0, ttl_seconds=60.0) is True
    released_dict = isolated_registry.release_theater_claim(
        "DictA", activity_claim_id="", now=210.0, ttl_seconds=60.0
    )
    assert released_dict is True
    assert isolated_registry.is_theater_active("DictB", now=210.0, ttl_seconds=60.0) is False

    # 3. Multi-hop forwarding Hop1 -> Hop2 -> Hop3 releases Hop3 via Hop1, and rename-back creates no self-loop.
    isolated_registry.acquire(
        "Hop1", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=300.0
    )
    hop1_count = isolated_registry.release_character_theater_leases(
        "Hop1", renamed_to="Hop2", now=305.0, ttl_seconds=60.0
    )
    assert hop1_count == 1
    hop2_count = isolated_registry.release_character_theater_leases(
        "Hop2", renamed_to="Hop3", now=310.0, ttl_seconds=60.0
    )
    assert hop2_count == 1
    hop3_leg = isolated_registry.get_theater_lease("Hop3", owner_id="", now=310.0, ttl_seconds=60.0)
    assert hop3_leg is not None
    hop1_released = isolated_registry.release_theater_claim(
        "Hop1", activity_claim_id="", now=315.0, ttl_seconds=60.0
    )
    assert hop1_released is True
    assert hop3_leg.phase is LeasePhase.RELEASED
    assert "Hop1" not in isolated_registry._theater_legacy_rename_targets
    assert "Hop2" not in isolated_registry._theater_legacy_rename_targets

    # Rename-back cycle BackA -> BackB -> BackA leaves no self-loop pointer on BackA.
    isolated_registry.acquire(
        "BackA", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=320.0
    )
    back1_count = isolated_registry.release_character_theater_leases(
        "BackA", renamed_to="BackB", now=325.0, ttl_seconds=60.0
    )
    assert back1_count == 1
    back2_count = isolated_registry.release_character_theater_leases(
        "BackB", renamed_to="BackA", now=330.0, ttl_seconds=60.0
    )
    assert back2_count == 1
    assert "BackA" not in isolated_registry._theater_legacy_rename_targets
    back_released = isolated_registry.release_theater_claim(
        "BackA", activity_claim_id="", now=335.0, ttl_seconds=60.0
    )
    assert back_released is True
    assert isolated_registry.is_theater_active("BackA", now=335.0, ttl_seconds=60.0) is False

    # 4. include_isolated=False is respected without prematurely deleting the pointer.
    isolated_registry.acquire(
        "IsoA", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=400.0, isolated=True
    )
    iso_count = isolated_registry.release_character_theater_leases(
        "IsoA", renamed_to="IsoB", now=405.0, ttl_seconds=60.0
    )
    assert iso_count == 1
    iso_blocked = isolated_registry.release_theater_claim(
        "IsoA", activity_claim_id="", include_isolated=False, now=410.0, ttl_seconds=60.0
    )
    assert iso_blocked is False
    assert isolated_registry.is_theater_active("IsoB", now=410.0, ttl_seconds=60.0) is True
    iso_released = isolated_registry.release_theater_claim(
        "IsoA", activity_claim_id="", include_isolated=True, now=411.0, ttl_seconds=60.0
    )
    assert iso_released is True
    assert isolated_registry.is_theater_active("IsoB", now=411.0, ttl_seconds=60.0) is False

    # 5. Refresh (API or compat-view), unrelated rename onto old name, pre-existing target entry, and delete invalidate pointers.
    isolated_registry.acquire(
        "RefA", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=500.0
    )
    ref_count = isolated_registry.release_character_theater_leases(
        "RefA", renamed_to="RefB", now=505.0, ttl_seconds=60.0
    )
    assert ref_count == 1
    ref_b = isolated_registry.get_theater_lease("RefB", owner_id="", now=505.0, ttl_seconds=60.0)
    assert ref_b is not None
    refreshed_b = isolated_registry.refresh(ref_b, now=510.0)
    assert refreshed_b is True
    ref_stale_rel = isolated_registry.release_theater_claim(
        "RefA", activity_claim_id="", now=512.0, ttl_seconds=60.0
    )
    assert ref_stale_rel is False
    assert isolated_registry.is_theater_active("RefB", now=512.0, ttl_seconds=60.0) is True

    # Compat-view timestamp bump also invalidates the pointer.
    isolated_registry.acquire(
        "CmpA", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=520.0
    )
    cmp_count = isolated_registry.release_character_theater_leases(
        "CmpA", renamed_to="CmpB", now=525.0, ttl_seconds=60.0
    )
    assert cmp_count == 1
    isolated_registry._theater_last_activity["CmpB"] = 530.0
    cmp_stale_rel = isolated_registry.release_theater_claim(
        "CmpA", activity_claim_id="", now=532.0, ttl_seconds=60.0
    )
    assert cmp_stale_rel is False
    assert isolated_registry.is_theater_active("CmpB", now=532.0, ttl_seconds=60.0) is True

    # Unrelated rename Mika -> OldName clears OldName's pointer to TargetName.
    isolated_registry.acquire(
        "OldName", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=540.0
    )
    old_count = isolated_registry.release_character_theater_leases(
        "OldName", renamed_to="TargetName", now=545.0, ttl_seconds=60.0
    )
    assert old_count == 1
    mika_count = isolated_registry.release_character_theater_leases(
        "Mika", renamed_to="OldName", now=546.0, ttl_seconds=60.0
    )
    assert mika_count == 0
    old_stale_rel = isolated_registry.release_theater_claim(
        "OldName", activity_claim_id="", now=547.0, ttl_seconds=60.0
    )
    assert old_stale_rel is False
    assert isolated_registry.is_theater_active("TargetName", now=547.0, ttl_seconds=60.0) is True

    # Pre-existing live dict-only entry on target must NOT be releasable via source name.
    isolated_registry._theater_last_activity["PreSrc"] = 560.0
    isolated_registry._theater_last_activity["PreDst"] = 565.0
    pre_count = isolated_registry.release_character_theater_leases(
        "PreSrc", renamed_to="PreDst", now=570.0, ttl_seconds=60.0
    )
    assert pre_count == 1
    pre_stale_rel = isolated_registry.release_theater_claim(
        "PreSrc", activity_claim_id="", now=572.0, ttl_seconds=60.0
    )
    assert pre_stale_rel is False
    assert isolated_registry.is_theater_active("PreDst", now=572.0, ttl_seconds=60.0) is True

    # Delete clears pointers pointing to or from the deleted character.
    isolated_registry.acquire(
        "DelSrc", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=600.0
    )
    del_src_count = isolated_registry.release_character_theater_leases(
        "DelSrc", renamed_to="DelDst", now=605.0, ttl_seconds=60.0
    )
    assert del_src_count == 1
    assert "DelSrc" in isolated_registry._theater_legacy_rename_targets
    del_dst_count = isolated_registry.release_character_theater_leases(
        "DelDst", renamed_to=None, now=610.0, ttl_seconds=60.0
    )
    assert del_dst_count == 1
    assert "DelSrc" not in isolated_registry._theater_legacy_rename_targets


def test_release_character_theater_leases_tombstones_expired_indexed_claims(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Expired-but-indexed source claims still receive per-character tombstones on rename and delete."""
    # 1. Rename with an expired indexed claim records a lineage-tracked per-character tombstone without migrating.
    exp_hooks: list[str] = []
    exp_lease = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-exp-ren",
        ttl_seconds=60.0,
        now=100.0,
        on_release=lambda: exp_hooks.append("exp-ren"),
    )
    released = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=170.0, ttl_seconds=60.0
    )
    assert released == 0
    assert exp_lease.phase is LeasePhase.EXPIRED
    assert exp_hooks == ["exp-ren"]
    assert isolated_registry.is_theater_active("Yui", now=170.0, ttl_seconds=60.0) is False
    assert (
        isolated_registry.get_theater_lease(
            "Yui", owner_id="win-exp-ren", now=170.0, ttl_seconds=60.0
        )
        is None
    )
    assert ("Lan", "win-exp-ren") in isolated_registry._theater_released_char_claims
    assert "win-exp-ren" not in isolated_registry._theater_released_claims

    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-exp-ren", ttl_seconds=60.0, now=175.0
        )

    # Unrelated rename Mika -> Lan must NOT lift the tombstone; rename-back Yui -> Lan DOES lift it.
    isolated_registry.release_character_theater_leases(
        "Mika", renamed_to="Lan", now=176.0, ttl_seconds=60.0
    )
    with pytest.raises(TakeoverConflictError):
        isolated_registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-exp-ren", ttl_seconds=60.0, now=177.0
        )

    isolated_registry.release_character_theater_leases(
        "Yui", renamed_to="Lan", now=178.0, ttl_seconds=60.0
    )
    reacq = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-exp-ren", ttl_seconds=60.0, now=179.0
    )
    assert reacq.phase is LeasePhase.ACTIVE

    # 2. Delete with expired indexed claim AND expired dict-missing tracked lease both record non-migratable tombstones.
    del_hooks: list[str] = []
    del_exp = isolated_registry.acquire(
        "DelChar",
        TakeoverKind.THEATER,
        owner_id="win-exp-del",
        ttl_seconds=60.0,
        now=200.0,
        on_release=lambda: del_hooks.append("exp-del"),
    )
    ghost_exp = isolated_registry.acquire(
        "DelChar",
        TakeoverKind.THEATER,
        owner_id="win-exp-ghost",
        ttl_seconds=60.0,
        now=200.0,
        on_release=lambda: del_hooks.append("exp-ghost"),
    )
    isolated_registry._theater_activity_claims["DelChar"].pop("win-exp-ghost", None)

    del_count = isolated_registry.release_character_theater_leases(
        "DelChar", renamed_to=None, now=270.0, ttl_seconds=60.0
    )
    assert del_count == 0
    assert del_exp.phase is LeasePhase.EXPIRED
    assert ghost_exp.phase is LeasePhase.EXPIRED
    assert sorted(del_hooks) == ["exp-del", "exp-ghost"]
    assert ("DelChar", "win-exp-del") in isolated_registry._theater_released_char_claims
    assert ("DelChar", "win-exp-ghost") in isolated_registry._theater_released_char_claims
    assert ("DelChar", "win-exp-del") not in isolated_registry._theater_rename_retired_char_claims
    assert ("DelChar", "win-exp-ghost") not in isolated_registry._theater_rename_retired_char_claims

    for cid in ("win-exp-del", "win-exp-ghost"):
        with pytest.raises(TakeoverConflictError):
            isolated_registry.acquire(
                "DelChar", TakeoverKind.THEATER, owner_id=cid, ttl_seconds=60.0, now=275.0
            )


def test_release_character_theater_leases_preflushes_target_expiry_hooks_before_migration(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Expired target-slot release hooks run outside the lock BEFORE migration publishes onto target_key."""
    # 1. Target expired legacy hook runs before migrated legacy lease is published onto Yui,
    # so calling release_theater_claim('Yui') inside the hook cannot kill the migrated lease.
    observed_during_hook: list[TakeoverLease | None] = []

    def _target_legacy_hook() -> None:
        observed_during_hook.append(
            isolated_registry.get_theater_lease("Yui", owner_id="", now=120.0, ttl_seconds=60.0)
        )
        isolated_registry.release_theater_claim(
            "Yui", activity_claim_id="", now=120.0, ttl_seconds=60.0
        )

    old_yui_legacy = isolated_registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=10.0,
        now=100.0,
        on_release=_target_legacy_hook,
    )
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=110.0
    )
    migrated = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=120.0, ttl_seconds=60.0
    )
    assert migrated == 1
    assert old_yui_legacy.phase is LeasePhase.EXPIRED
    assert observed_during_hook == [None]
    yui_migrated = isolated_registry.get_theater_lease(
        "Yui", owner_id="", now=120.0, ttl_seconds=60.0
    )
    assert yui_migrated is not None
    assert yui_migrated.phase is LeasePhase.ACTIVE

    # 2. Target expired claimed hook installing a live replacement on target is honored on re-check.
    live_from_hook: list[TakeoverLease] = []

    def _reacquire_hook() -> None:
        live_from_hook.append(
            isolated_registry.acquire(
                "Dst2",
                TakeoverKind.THEATER,
                owner_id="win-race",
                ttl_seconds=60.0,
                now=220.0,
            )
        )

    isolated_registry.acquire(
        "Dst2",
        TakeoverKind.THEATER,
        owner_id="win-race",
        ttl_seconds=10.0,
        now=200.0,
        on_release=_reacquire_hook,
    )
    isolated_registry.acquire(
        "Src2",
        TakeoverKind.THEATER,
        owner_id="win-race",
        ttl_seconds=60.0,
        now=210.0,
    )
    migrated_2 = isolated_registry.release_character_theater_leases(
        "Src2", renamed_to="Dst2", now=220.0, ttl_seconds=60.0
    )
    assert migrated_2 == 1
    assert len(live_from_hook) == 1
    assert (
        isolated_registry.get_theater_lease("Dst2", owner_id="win-race", now=220.0, ttl_seconds=60.0)
        is live_from_hook[0]
    )

    # 3a. Adversarial self-reinstalling expired hook on an UNRELATED target slot (CapDst/"")
    # must NOT block healthy migration of CapSrc/win-cap -> CapDst/win-cap (slot-scoped pre-flush).
    unrelated_reinstall_calls: list[int] = []

    def _unrelated_adversarial_hook() -> None:
        unrelated_reinstall_calls.append(len(unrelated_reinstall_calls) + 1)
        if len(unrelated_reinstall_calls) <= 12:
            isolated_registry.acquire(
                "CapDst",
                TakeoverKind.THEATER,
                owner_id="",
                ttl_seconds=1.0,
                now=300.0,
                on_release=_unrelated_adversarial_hook,
            )

    isolated_registry.acquire(
        "CapDst",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=1.0,
        now=300.0,
        on_release=_unrelated_adversarial_hook,
    )
    isolated_registry.acquire(
        "CapSrc",
        TakeoverKind.THEATER,
        owner_id="win-cap",
        ttl_seconds=60.0,
        now=350.0,
    )
    cap_released = isolated_registry.release_character_theater_leases(
        "CapSrc", renamed_to="CapDst", now=360.0, ttl_seconds=60.0
    )
    assert cap_released == 1
    assert unrelated_reinstall_calls == []
    assert isolated_registry.is_theater_active("CapSrc", now=360.0, ttl_seconds=60.0) is False
    migrated_cap = isolated_registry.get_theater_lease(
        "CapDst", owner_id="win-cap", now=360.0, ttl_seconds=60.0
    )
    assert migrated_cap is not None and migrated_cap.phase is LeasePhase.ACTIVE
    assert ("CapSrc", "win-cap") in isolated_registry._theater_released_char_claims
    assert isolated_registry._theater_rename_retired_char_claims[("CapSrc", "win-cap")] == "CapDst"

    # 3b. Adversarial self-reinstalling expired hook on the ACTUAL target slot hits the bounded
    # pre-flush cap and fails closed on that slot ONLY, while a healthy sibling slot still migrates.
    reinstall_calls: list[int] = []

    def _adversarial_hook() -> None:
        reinstall_calls.append(len(reinstall_calls) + 1)
        if len(reinstall_calls) <= 12:
            isolated_registry.acquire(
                "FailDst",
                TakeoverKind.THEATER,
                owner_id="win-cap-bad",
                ttl_seconds=1.0,
                now=400.0,
                on_release=_adversarial_hook,
            )

    isolated_registry.acquire(
        "FailDst",
        TakeoverKind.THEATER,
        owner_id="win-cap-bad",
        ttl_seconds=1.0,
        now=400.0,
        on_release=_adversarial_hook,
    )
    isolated_registry.acquire(
        "FailSrc",
        TakeoverKind.THEATER,
        owner_id="win-cap-bad",
        ttl_seconds=60.0,
        now=450.0,
    )
    isolated_registry.acquire(
        "FailSrc",
        TakeoverKind.THEATER,
        owner_id="win-cap-ok",
        ttl_seconds=60.0,
        now=450.0,
    )
    fail_released = isolated_registry.release_character_theater_leases(
        "FailSrc", renamed_to="FailDst", now=460.0, ttl_seconds=60.0
    )
    assert fail_released == 2
    assert len(reinstall_calls) == 9
    assert isolated_registry.is_theater_active("FailSrc", now=460.0, ttl_seconds=60.0) is False
    assert (
        isolated_registry.get_theater_lease(
            "FailDst", owner_id="win-cap-bad", now=460.0, ttl_seconds=60.0
        )
        is None
    )
    assert ("FailSrc", "win-cap-bad") in isolated_registry._theater_released_char_claims
    assert ("FailSrc", "win-cap-bad") not in isolated_registry._theater_rename_retired_char_claims
    ok_migrated = isolated_registry.get_theater_lease(
        "FailDst", owner_id="win-cap-ok", now=460.0, ttl_seconds=60.0
    )
    assert ok_migrated is not None and ok_migrated.phase is LeasePhase.ACTIVE
    assert isolated_registry._theater_rename_retired_char_claims[("FailSrc", "win-cap-ok")] == "FailDst"


def test_end_theater_session_legacy_rename_pointer_and_sweep_expired_orphans(
    isolated_registry: TakeoverLeaseRegistry,
):
    """end_theater_session mirrors legacy rename pointer release/cleanup and sweep_expired evicts dict-missing orphans."""
    # 1. Session-less legacy end_theater_session with old name releases untouched rename-migrated target.
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="", ttl_seconds=60.0, now=100.0
    )
    mig_count = isolated_registry.release_character_theater_leases(
        "Lan", renamed_to="Yui", now=110.0, ttl_seconds=60.0
    )
    assert mig_count == 1
    assert isolated_registry.is_theater_active("Yui", now=110.0, ttl_seconds=60.0) is True

    ended_old = isolated_registry.end_theater_session(
        "",
        "",
        0,
        character_name="Lan",
        activity_claim_id="",
        now=115.0,
        ttl_seconds=60.0,
    )
    assert ended_old is True
    assert isolated_registry.is_theater_active("Yui", now=115.0, ttl_seconds=60.0) is False
    assert "Lan" not in isolated_registry._theater_legacy_rename_targets

    # 2. Session-scoped legacy termination drops rename pointer so same-timestamp re-entry on target cannot be wiped via old name.
    isolated_registry._theater_last_activity["DictOld"] = 200.0
    isolated_registry._theater_legacy_sessions["DictOld"] = ("story-p6", "sess-p6", 1)
    mig_dict = isolated_registry.release_character_theater_leases(
        "DictOld", renamed_to="DictNew", now=205.0, ttl_seconds=60.0
    )
    assert mig_dict == 1
    assert "DictOld" in isolated_registry._theater_legacy_rename_targets

    ended_scoped = isolated_registry.end_theater_session(
        "story-p6", "sess-p6", 1, now=210.0, ttl_seconds=60.0
    )
    assert ended_scoped is True
    assert "DictOld" not in isolated_registry._theater_legacy_rename_targets
    isolated_registry._theater_last_activity["DictNew"] = 200.0
    stale_rel_dict = isolated_registry.release_theater_claim(
        "DictOld", activity_claim_id="", now=212.0, ttl_seconds=60.0
    )
    assert stale_rel_dict is False
    assert isolated_registry.is_theater_active("DictNew", now=212.0, ttl_seconds=60.0) is True

    # 3. sweep_expired evicts expired tracked claim & legacy leases whose compat backing-dict entries were removed.
    orphan_hooks: list[str] = []
    orphan_claim = isolated_registry.acquire(
        "OrphClaim",
        TakeoverKind.THEATER,
        owner_id="win-orph",
        ttl_seconds=30.0,
        now=300.0,
        on_release=lambda: orphan_hooks.append("claim"),
    )
    orphan_legacy = isolated_registry.acquire(
        "OrphLeg",
        TakeoverKind.THEATER,
        owner_id="",
        ttl_seconds=30.0,
        now=300.0,
        on_release=lambda: orphan_hooks.append("legacy"),
    )
    isolated_registry._theater_activity_claims.pop("OrphClaim", None)
    isolated_registry._theater_last_activity.pop("OrphLeg", None)

    swept = isolated_registry.sweep_expired(now=350.0, theater_ttl_seconds=30.0)
    assert swept >= 2
    assert orphan_claim.phase is LeasePhase.EXPIRED
    assert orphan_legacy.phase is LeasePhase.EXPIRED
    assert sorted(orphan_hooks) == ["claim", "legacy"]
    assert ("OrphClaim", "win-orph") not in isolated_registry._theater_claim_leases
    assert "OrphLeg" not in isolated_registry._theater_legacy_leases


def test_theater_rename_lineage_decoupled_from_replay_tombstone_expiry(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Expiring a 5x-TTL replay tombstone must NOT drop rename lineage for a still-live successor."""
    claim = "win-long-lineage"
    lan_gen1 = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=100.0
    )
    lan_gen2 = isolated_registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id=claim,
        isolated=True,
        allow_same_kind_supersede=True,
        now=100.0,
    )
    assert lan_gen1.phase is LeasePhase.REVOKED
    assert lan_gen2.phase is LeasePhase.ACTIVE

    # Rename Lan -> Yui at t=101; replay tombstone expires at 101 + 5 * 120 = 701.
    assert (
        isolated_registry.release_character_theater_leases("Lan", renamed_to="Yui", now=101.0)
        == 1
    )
    yui_lease = isolated_registry.get_theater_lease("Yui", owner_id=claim, now=101.0)
    assert yui_lease is not None

    # Keep Yui alive past Lan's 5x-TTL replay tombstone window (through t=700).
    for tick in (200.0, 300.0, 400.0, 500.0, 600.0, 700.0):
        assert isolated_registry.refresh(yui_lease, now=tick) is True

    # At t=702, pruning drops the expired replay tombstone on ("Lan", claim)
    # while keeping rename lineage anchored to live Yui.
    isolated_registry.sweep_expired(now=702.0)
    assert ("Lan", claim) not in isolated_registry._theater_released_char_claims
    assert ("Lan", claim) in isolated_registry._theater_claim_lineages
    assert [e.current_char for e in isolated_registry._theater_claim_lineages[("Lan", claim)]] == ["Yui"]
    assert (
        isolated_registry.has_newer_live_theater_lease(
            "Lan", owner_id=claim, after_generation=lan_gen1.generation, now=702.0
        )
        is True
    )
    assert isolated_registry.is_theater_handle_fenced(lan_gen1, now=702.0) is True

    # A subsequent rename Yui -> Zed AFTER Lan's replay tombstone expired still advances lineage.
    assert (
        isolated_registry.release_character_theater_leases("Yui", renamed_to="Zed", now=705.0)
        == 1
    )
    zed_lease = isolated_registry.get_theater_lease("Zed", owner_id=claim, now=705.0)
    assert zed_lease is not None
    assert [e.current_char for e in isolated_registry._theater_claim_lineages[("Lan", claim)]] == ["Zed"]
    assert isolated_registry.is_theater_handle_fenced(lan_gen1, now=705.0) is True

    # Once Zed expires and is swept, lineage is pruned cleanly.
    isolated_registry.sweep_expired(now=900.0)
    assert zed_lease.phase is LeasePhase.EXPIRED
    assert ("Lan", claim) not in isolated_registry._theater_claim_lineages
    assert ("Lan", claim) not in isolated_registry._theater_rename_retired_char_claims
    assert isolated_registry.is_theater_handle_fenced(lan_gen1, now=900.0) is False


def test_theater_rename_back_lifts_char_tombstone_despite_live_peer_character(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Rename-back (A -> B -> A) lifts A's per-character tombstone via lineage even with live peer Mika/C."""
    claim = "win-peer-rename-back"
    isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=claim, now=100.0)
    mika_lease = isolated_registry.acquire("Mika", TakeoverKind.THEATER, owner_id=claim, now=100.0)
    assert isolated_registry.refresh(mika_lease, now=180.0) is True

    # Lan expires by t=250 while Mika stays live; rename Lan -> Yui records expired lineage.
    isolated_registry.release_character_theater_leases("Lan", renamed_to="Yui", now=250.0)
    assert ("Lan", claim) in isolated_registry._theater_released_char_claims
    assert ("Lan", claim) in isolated_registry._theater_claim_lineages
    assert isolated_registry.is_theater_active("Mika", now=250.0) is True

    # Unrelated rename Other -> Lan must NOT lift ("Lan", claim).
    isolated_registry.release_character_theater_leases("Other", renamed_to="Lan", now=252.0)
    assert ("Lan", claim) in isolated_registry._theater_released_char_claims

    # Multi-hop rename Yui -> Hana -> Lan while Mika is STILL live MUST lift ("Lan", claim).
    isolated_registry.release_character_theater_leases("Yui", renamed_to="Hana", now=255.0)
    assert [e.current_char for e in isolated_registry._theater_claim_lineages[("Lan", claim)]] == ["Hana"]
    isolated_registry.release_character_theater_leases("Hana", renamed_to="Lan", now=260.0)
    assert ("Lan", claim) not in isolated_registry._theater_released_char_claims
    assert ("Lan", claim) not in isolated_registry._theater_claim_lineages
    assert isolated_registry.is_theater_active("Mika", now=260.0) is True

    reacquired = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=claim, now=261.0)
    assert reacquired.phase is LeasePhase.ACTIVE

    # Deleting the renamed character drops lineage so a later unrelated rename cannot lift the tombstone.
    assert isolated_registry.refresh(mika_lease, now=290.0) is True
    isolated_registry.release_character_theater_leases("Lan", renamed_to="Yui", now=400.0)
    assert ("Lan", claim) in isolated_registry._theater_released_char_claims
    isolated_registry.release_character_theater_leases("Yui", renamed_to=None, now=405.0)
    assert ("Lan", claim) not in isolated_registry._theater_claim_lineages
    isolated_registry.release_character_theater_leases("Yui", renamed_to="Lan", now=406.0)
    assert ("Lan", claim) in isolated_registry._theater_released_char_claims

    # Claim-wide tombstones are never lifted by rename-back.
    isolated_registry.release_theater_claim("Mika", activity_claim_id=claim, scope="claim", now=410.0)
    assert claim in isolated_registry._theater_released_claims
    isolated_registry.release_character_theater_leases("Mika", renamed_to="Yui", now=411.0)
    isolated_registry.release_character_theater_leases("Yui", renamed_to="Mika", now=412.0)
    assert claim in isolated_registry._theater_released_claims


def test_theater_rename_migration_does_not_shorten_target_compat_expiry(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Migrating a short-TTL source lease onto an unexpired compat-view target must not shorten target expiry."""
    # 1. Claimed slot: target compat timestamp 105 (default TTL 120 -> expires at 225);
    # source short TTL 10 at t=106 (expires at 116) must not shorten Yui.
    isolated_registry._theater_activity_claims["Yui"] = {"win-ttl": 105.0}
    isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id="win-ttl", ttl_seconds=10.0, now=106.0
    )
    isolated_registry.release_character_theater_leases("Lan", renamed_to="Yui", now=110.0)
    assert isolated_registry.is_theater_active("Yui", now=120.0) is True
    assert isolated_registry.is_theater_active("Yui", now=220.0) is True
    assert isolated_registry.is_theater_active("Yui", now=225.0) is False

    # 2. Legacy slot: same non-shortening invariant.
    isolated_registry._theater_last_activity["YuiLeg"] = 105.0
    isolated_registry.acquire(
        "LanLeg", TakeoverKind.THEATER, owner_id="", ttl_seconds=10.0, now=106.0
    )
    isolated_registry.release_character_theater_leases("LanLeg", renamed_to="YuiLeg", now=110.0)
    assert isolated_registry.is_theater_active("YuiLeg", now=120.0) is True
    assert isolated_registry.is_theater_active("YuiLeg", now=220.0) is True
    assert isolated_registry.is_theater_active("YuiLeg", now=225.0) is False

    # 3. Longer custom TTL source (300s -> expires at 406) still extends target past 225.
    isolated_registry._theater_activity_claims["YuiExt"] = {"win-ext": 105.0}
    isolated_registry.acquire(
        "LanExt", TakeoverKind.THEATER, owner_id="win-ext", ttl_seconds=300.0, now=106.0
    )
    isolated_registry.release_character_theater_leases("LanExt", renamed_to="YuiExt", now=110.0)
    assert isolated_registry.is_theater_active("YuiExt", now=350.0) is True

    # 4. Expired target compat record is evicted and replaced normally by source timestamp & TTL.
    isolated_registry._theater_activity_claims["YuiExp"] = {"win-exp": 10.0}
    isolated_registry.acquire(
        "LanExp", TakeoverKind.THEATER, owner_id="win-exp", ttl_seconds=10.0, now=195.0
    )
    isolated_registry.release_character_theater_leases("LanExp", renamed_to="YuiExp", now=200.0)
    assert isolated_registry.is_theater_active("YuiExp", now=204.0) is True
    assert isolated_registry.is_theater_active("YuiExp", now=206.0) is False


def test_theater_follow_rename_lineage_and_revoked_successor_fencing(
    isolated_registry: TakeoverLeaseRegistry,
):
    """follow_rename_lineage releases untouched multi-hop successors and fences externally revoked ones."""
    claim = "win-follow"
    lan_lease = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=100.0
    )
    mika_gen1 = isolated_registry.acquire(
        "Mika", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=100.0
    )

    isolated_registry.release_character_theater_leases("Mika", renamed_to="Mika2", now=105.0)
    isolated_registry.release_character_theater_leases("Mika2", renamed_to="Mika3", now=110.0)
    mika3 = isolated_registry.get_theater_lease("Mika3", owner_id=claim, now=110.0)
    assert mika3 is not None
    assert isolated_registry.resolve_owned_theater_lease(mika_gen1, now=110.0) is mika3
    assert isolated_registry.is_theater_handle_fenced(mika_gen1, now=110.0) is False

    # Releasing old handle with follow_rename_lineage=True & scope="character" releases Mika3 only.
    released = isolated_registry.release_theater_claim(
        "Mika",
        activity_claim_id=claim,
        expected_lease=mika_gen1,
        scope="character",
        include_isolated=True,
        follow_rename_lineage=True,
        now=115.0,
    )
    assert released is True
    assert mika3.phase is LeasePhase.RELEASED
    assert lan_lease.phase is LeasePhase.ACTIVE
    assert claim not in isolated_registry._theater_released_claims

    # If a renamed successor is externally superseded, old handle becomes fenced (even across rename-back & re-rename).
    sora_gen1 = isolated_registry.acquire(
        "Sora", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=120.0
    )
    isolated_registry.release_character_theater_leases("Sora", renamed_to="Sora2", now=121.0)
    sora2_ext = isolated_registry.acquire(
        "Sora2",
        TakeoverKind.THEATER,
        owner_id=claim,
        isolated=True,
        allow_same_kind_supersede=True,
        now=122.0,
    )
    assert isolated_registry.resolve_owned_theater_lease(sora_gen1, now=122.0) is None
    assert isolated_registry.is_theater_handle_fenced(sora_gen1, now=122.0) is True
    assert (
        isolated_registry.release_theater_claim(
            "Sora",
            activity_claim_id=claim,
            expected_lease=sora_gen1,
            scope="character",
            include_isolated=True,
            follow_rename_lineage=True,
            now=123.0,
        )
        is False
    )
    assert sora2_ext.phase is LeasePhase.ACTIVE

    # Rename back Sora2 -> Sora and onward Sora -> Sora4 must keep sora_gen1 fenced.
    isolated_registry.release_character_theater_leases("Sora2", renamed_to="Sora", now=124.0)
    assert isolated_registry.is_theater_handle_fenced(sora_gen1, now=124.0) is True
    isolated_registry.release_character_theater_leases("Sora", renamed_to="Sora4", now=125.0)
    assert isolated_registry.is_theater_handle_fenced(sora_gen1, now=125.0) is True
    sora4 = isolated_registry.get_theater_lease("Sora4", owner_id=claim, now=125.0)
    assert sora4 is not None
    sora4.release(scope="character", now=126.0)
    assert isolated_registry.is_theater_handle_fenced(sora_gen1, now=126.0) is False


def test_icebreaker_default_idle_ttl_refresh_and_lazy_expiry_releases_takeover_token(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """ICEBREAKER leases default to ICEBREAKER_IDLE_TTL_SECONDS, refresh on last_activity, and release bound tokens on expiry."""
    clock = [100.0]
    patch_module_clock(
        monkeypatch,
        takeover_lease,
        monotonic=lambda: clock[0],
    )
    patch_module_clock(
        monkeypatch,
        icebreaker_route_state,
        monotonic=lambda: clock[0],
        time=lambda: 1_700_000_000.0 + clock[0],
    )

    # 1. Explicit acquire defaults to ICEBREAKER_IDLE_TTL_SECONDS; ttl_seconds=None opts out.
    explicit_default = clean_global_registry.acquire(
        "ExplicitDefault", TakeoverKind.ICEBREAKER, owner_id="s-def", now=100.0
    )
    assert explicit_default.ttl_seconds == ICEBREAKER_IDLE_TTL_SECONDS
    assert clean_global_registry.is_active(
        "ExplicitDefault", kind=TakeoverKind.ICEBREAKER, now=100.0 + ICEBREAKER_IDLE_TTL_SECONDS - 1.0
    ) is True
    assert clean_global_registry.is_active(
        "ExplicitDefault", kind=TakeoverKind.ICEBREAKER, now=100.0 + ICEBREAKER_IDLE_TTL_SECONDS
    ) is False
    assert explicit_default.phase is LeasePhase.EXPIRED

    explicit_unbounded = clean_global_registry.acquire(
        "ExplicitUnbounded",
        TakeoverKind.ICEBREAKER,
        owner_id="s-unb",
        ttl_seconds=None,
        now=100.0,
    )
    assert explicit_unbounded.ttl_seconds is None
    assert clean_global_registry.is_active(
        "ExplicitUnbounded", kind=TakeoverKind.ICEBREAKER, now=100_000.0
    ) is True
    explicit_unbounded.release()

    # Invalid negative/NaN TTL rejected by activate_icebreaker_route.
    with pytest.raises(ValueError):
        icebreaker_route_state.activate_icebreaker_route("Lan", "bad", ttl_seconds=-1.0)
    with pytest.raises(ValueError):
        icebreaker_route_state.activate_icebreaker_route("Lan", "bad", ttl_seconds=float("nan"))

    # 2. Legacy route activation tracks last_activity, refreshes TTL, and releases bound TakeoverToken outside lock on expiry.
    state = icebreaker_route_state.activate_icebreaker_route("Lan", "ice-ttl-1")
    lease = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert lease is not None
    assert lease.ttl_seconds == ICEBREAKER_IDLE_TTL_SECONDS
    assert lease.last_refreshed_at == 100.0
    assert state["_last_activity_monotonic"] == 100.0

    released_tokens: list[tuple[object, bool]] = []
    token = object()

    class _FakeManager:
        def __init__(self) -> None:
            self._takeover_token = token

        def release_takeover(self, tok: object) -> None:
            # Verify release hook executes OUTSIDE the registry lock.
            acquired = clean_global_registry._lock.acquire(blocking=False)
            if acquired:
                clean_global_registry._lock.release()
            released_tokens.append((tok, acquired))
            if self._takeover_token is tok:
                self._takeover_token = None

    mgr = _FakeManager()
    assert bind_session_manager_takeover_lease(mgr, token, lease) is True

    # Refresh at t=1000 extends deadline to 1000 + 1800 = 2800.
    clock[0] = 1000.0
    assert icebreaker_route_state.touch_icebreaker_route(state) is True
    assert lease.last_refreshed_at == 1000.0
    assert state["_last_activity_monotonic"] == 1000.0
    assert state["last_activity"] == 1_700_001_000.0

    # Still live past initial 1900 deadline.
    clock[0] = 2799.0
    assert icebreaker_route_state.is_icebreaker_route_active("Lan") is True
    assert "Lan" in icebreaker_route_state._icebreaker_route_states
    assert released_tokens == []

    # At t=2800 (idle TTL reached), reading the view lazily evicts, sets EXPIRED, and releases TakeoverToken outside lock.
    clock[0] = 2800.0
    assert "Lan" not in icebreaker_route_state._icebreaker_route_states
    assert lease.phase is LeasePhase.EXPIRED
    assert state["icebreaker_active"] is False
    assert released_tokens == [(token, True)]
    assert mgr._takeover_token is None
    assert external_route_registry.is_external_route_locked("Lan") is False
    assert external_route_registry.is_character_lifecycle_locked("Lan") is False

    # Touching an expired state returns False and never revives it.
    assert icebreaker_route_state.touch_icebreaker_route(state) is False

    # After expiry, GAME / CHARACTER_MUTATION / new ICEBREAKER acquire freely without conflict.
    game_lease = clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-after-ice")
    assert game_lease.is_active is True
    game_lease.release()

    # 3. Overdue ICEBREAKER is also lazily evicted when a legacy GAME state dict is written directly.
    clock[0] = 3000.0
    ice_state_2 = icebreaker_route_state.activate_icebreaker_route("Lan", "ice-ttl-2", ttl_seconds=60.0)
    ice_lease_2 = clean_global_registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert ice_lease_2 is not None
    token_2 = object()
    mgr_2 = _FakeManager()
    mgr_2._takeover_token = token_2
    assert bind_session_manager_takeover_lease(mgr_2, token_2, ice_lease_2) is True

    clock[0] = 3060.0
    game_key = game_route_state._route_state_key("Lan", "soccer")
    game_route_state._game_route_states[game_key] = {
        "lanlan_name": "Lan",
        "game_type": "soccer",
        "session_id": "g-takeover",
        "game_route_active": True,
    }
    assert ice_lease_2.phase is LeasePhase.EXPIRED
    assert ice_state_2["icebreaker_active"] is False
    assert mgr_2._takeover_token is None
    active_after = clean_global_registry.get_exclusive_lease("Lan")
    assert active_after is not None and active_after.kind is TakeoverKind.GAME
    game_route_state._game_route_states.pop(game_key, None)

    # 4. Explicit ttl_seconds=None on activate_icebreaker_route stays unbounded.
    clock[0] = 4000.0
    unbounded_state = icebreaker_route_state.activate_icebreaker_route(
        "Lan", "ice-unbounded", ttl_seconds=None
    )
    clock[0] = 999_999.0
    assert icebreaker_route_state.is_icebreaker_route_active("Lan") is True
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is unbounded_state
    icebreaker_route_state.finalize_icebreaker_route("Lan")


def test_theater_same_claim_name_reuse_preserves_handle_scoped_lineages_and_fences(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Reusing a retired character name under the same claim must not wipe prior lineages or fences."""
    # 1. Post-rename external takeover: Lan -> Lan2, ext_lan2, Mika -> Lan.
    c1 = "win-reuse-post"
    l_lan = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=c1, isolated=True, now=100.0)
    l_mika = isolated_registry.acquire("Mika", TakeoverKind.THEATER, owner_id=c1, isolated=True, now=100.0)
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan2", now=101.0) == 1
    ext_lan2 = isolated_registry.acquire(
        "Lan2", TakeoverKind.THEATER, owner_id=c1, isolated=True, allow_same_kind_supersede=True, now=102.0
    )
    assert isolated_registry.is_theater_handle_fenced(l_lan, now=102.0) is True

    # Mika reuses retired name "Lan": must NOT wipe ("Lan", c1) -> "Lan2" lineage!
    assert isolated_registry.release_character_theater_leases("Mika", renamed_to="Lan", now=103.0) == 1
    m_mika_at_lan = isolated_registry.get_theater_lease("Lan", owner_id=c1, now=103.0)
    assert m_mika_at_lan is not None
    assert isolated_registry.is_theater_handle_fenced(l_lan, now=103.0) is True
    assert isolated_registry.resolve_owned_theater_lease(l_mika, now=103.0) is m_mika_at_lan
    assert isolated_registry.resolve_theater_rename_targets("Lan", owner_id=c1) == ("Lan2",)

    # Releasing Mika-at-Lan (scope="character") must NOT remove l_lan's fence to Lan2!
    assert (
        isolated_registry.release_theater_claim(
            "Mika",
            activity_claim_id=c1,
            expected_lease=l_mika,
            scope="character",
            include_isolated=True,
            follow_rename_lineage=True,
            now=104.0,
        )
        is True
    )
    assert m_mika_at_lan.phase is LeasePhase.RELEASED
    assert ext_lan2.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_handle_fenced(l_lan, now=104.0) is True

    # 2. Pre-rename external takeover: ext_lan -> Lan -> Lan2 (m_ext_lan2), Mika -> Lan.
    c2 = "win-reuse-pre"
    l_lan2 = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=c2, isolated=True, now=200.0)
    l_mika2 = isolated_registry.acquire("Mika", TakeoverKind.THEATER, owner_id=c2, isolated=True, now=200.0)
    ext_lan = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=c2, isolated=True, allow_same_kind_supersede=True, now=201.0
    )
    assert l_lan2.phase is LeasePhase.REVOKED
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan2", now=202.0) == 1
    m_ext_lan2 = isolated_registry.get_theater_lease("Lan2", owner_id=c2, now=202.0)
    assert m_ext_lan2 is not None and m_ext_lan2.generation > ext_lan.generation

    assert isolated_registry.release_character_theater_leases("Mika", renamed_to="Lan", now=203.0) == 1
    assert l_mika2.phase is LeasePhase.RELEASED
    m_mika2_at_lan = isolated_registry.get_theater_lease("Lan", owner_id=c2, now=203.0)
    assert m_mika2_at_lan is not None
    assert (
        isolated_registry.is_theater_handle_fenced(
            l_lan2, exclude_lease_ids={m_mika2_at_lan.lease_id}, now=203.0
        )
        is True
    )

    # Causal generation check: if a later handle on reused "Lan" is revoked and its own takeover ends,
    # it must NOT be falsely fenced by the earlier unrelated Lan -> Lan2 lineage.
    ext_reused = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=c2, isolated=True, allow_same_kind_supersede=True, now=204.0
    )
    assert m_mika2_at_lan.phase is LeasePhase.REVOKED
    assert ext_reused.release(scope="character", now=205.0) is True
    assert isolated_registry.is_theater_handle_fenced(m_mika2_at_lan, now=205.0) is False
    assert isolated_registry.is_theater_handle_fenced(l_lan2, now=205.0) is True
    assert m_ext_lan2.phase is LeasePhase.ACTIVE

    # 3. Pure reuse & multi-target lineage expansion:
    # Lan -> Lan2 (m_lan2), Mika -> Lan (m_mika_lan), then Lan -> Lan3 (m_lan3).
    c3 = "win-reuse-pure"
    p_lan = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=c3, isolated=True, now=300.0)
    p_mika = isolated_registry.acquire("Mika", TakeoverKind.THEATER, owner_id=c3, isolated=True, now=300.0)
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan2", now=301.0) == 1
    m_lan2 = isolated_registry.get_theater_lease("Lan2", owner_id=c3, now=301.0)
    assert m_lan2 is not None
    assert isolated_registry.release_character_theater_leases("Mika", renamed_to="Lan", now=302.0) == 1
    m_mika_lan = isolated_registry.get_theater_lease("Lan", owner_id=c3, now=302.0)
    assert m_mika_lan is not None

    # p_lan still resolves to m_lan2 and does not touch m_mika_lan.
    assert isolated_registry.resolve_owned_theater_lease(p_lan, now=302.0) is m_lan2
    assert isolated_registry.resolve_owned_theater_lease(p_mika, now=302.0) is m_mika_lan

    # Renaming reused Lan -> Lan3 produces two distinct active targets under ("Lan", c3).
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan3", now=303.0) == 1
    m_lan3 = isolated_registry.get_theater_lease("Lan3", owner_id=c3, now=303.0)
    assert m_lan3 is not None
    assert isolated_registry.resolve_theater_rename_targets("Lan", owner_id=c3) == ("Lan2", "Lan3")
    assert isolated_registry.resolve_owned_theater_lease(p_lan, now=303.0) is m_lan2
    assert isolated_registry.resolve_owned_theater_lease(p_mika, now=303.0) is m_lan3

    # Releasing p_lan via follow_rename_lineage releases m_lan2 ONLY; m_lan3 stays ACTIVE.
    assert (
        isolated_registry.release_theater_claim(
            "Lan",
            activity_claim_id=c3,
            expected_lease=p_lan,
            scope="character",
            include_isolated=True,
            follow_rename_lineage=True,
            now=304.0,
        )
        is True
    )
    assert m_lan2.phase is LeasePhase.RELEASED
    assert m_lan3.phase is LeasePhase.ACTIVE
    assert isolated_registry.resolve_theater_rename_targets("Lan", owner_id=c3) == ("Lan3",)


def test_theater_single_character_rename_back_and_reacquire_does_not_hijack_lineage(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Re-acquiring a fresh handle L2 after L1's rename-back must not hijack L2's lineage with stale L1."""
    claim = "win-reacquire-cycle"
    l1 = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=100.0)
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan2", now=101.0) == 1
    ext_lan2 = isolated_registry.acquire(
        "Lan2", TakeoverKind.THEATER, owner_id=claim, isolated=True, allow_same_kind_supersede=True, now=102.0
    )
    assert isolated_registry.is_theater_handle_fenced(l1, now=102.0) is True
    assert ext_lan2.phase is LeasePhase.ACTIVE

    # Rename back Lan2 -> Lan: l1 remains fenced against migrated ext_lan2 on Lan.
    assert isolated_registry.release_character_theater_leases("Lan2", renamed_to="Lan", now=103.0) == 1
    assert isolated_registry.is_theater_handle_fenced(l1, now=103.0) is True

    # Router re-acquires fresh handle L2 on Lan (revoking migrated ext_lan2).
    l2 = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, allow_same_kind_supersede=True, now=104.0
    )
    assert isolated_registry.is_theater_handle_fenced(l1, exclude_lease_ids={l2.lease_id}, now=104.0) is False

    # Rename Lan -> Lan3: L2 owns M_lan3 cleanly and is not hijacked by L1.
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Lan3", now=105.0) == 1
    m_lan3 = isolated_registry.get_theater_lease("Lan3", owner_id=claim, now=105.0)
    assert m_lan3 is not None
    assert isolated_registry.resolve_owned_theater_lease(l2, now=105.0) is m_lan3
    assert isolated_registry.is_theater_handle_fenced(l2, now=105.0) is False

    # External actor supersedes Lan3: L2 MUST now be fenced!
    ext_lan3 = isolated_registry.acquire(
        "Lan3", TakeoverKind.THEATER, owner_id=claim, isolated=True, allow_same_kind_supersede=True, now=106.0
    )
    assert m_lan3.phase is LeasePhase.REVOKED
    assert isolated_registry.resolve_owned_theater_lease(l2, now=106.0) is None
    assert isolated_registry.is_theater_handle_fenced(l2, now=106.0) is True
    assert ext_lan3.phase is LeasePhase.ACTIVE

    # After clear_all_theater_activity / reset, pre-reset handles can never fence post-reset leases.
    isolated_registry.clear_all_theater_activity()
    fresh = isolated_registry.acquire("Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, now=200.0)
    assert fresh.phase is LeasePhase.ACTIVE
    assert isolated_registry.is_theater_handle_fenced(l2, now=200.0) is False
    assert isolated_registry.is_theater_handle_fenced(l1, now=200.0) is False
    assert isolated_registry.resolve_owned_theater_lease(l2, now=200.0) is None


def test_acquire_and_icebreaker_reject_invalid_ttl_upfront_without_revoking_live_lease(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch,
):
    """Non-finite, negative, or bool ttl_seconds must raise ValueError before mutating existing live leases."""
    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    patch_module_clock(
        monkeypatch,
        icebreaker_route_state,
        monotonic=lambda: clock[0],
        time=lambda: 1_700_000_000.0 + clock[0],
    )

    bad_ttls = (
        float("nan"),
        float("inf"),
        float("-inf"),
        -1.0,
        -0.001,
        True,
        False,
        "60",
        10**400,
    )

    for kind in (TakeoverKind.ICEBREAKER, TakeoverKind.GAME, TakeoverKind.THEATER):
        hooks_fired: list[str] = []
        live = clean_global_registry.acquire(
            f"Char-{kind.value}",
            kind,
            owner_id="orig",
            on_release=lambda k=kind.value: hooks_fired.append(k),
            now=100.0,
        )
        for bad in bad_ttls:
            with pytest.raises(ValueError):
                clean_global_registry.acquire(
                    f"Char-{kind.value}",
                    kind,
                    owner_id="bad",
                    ttl_seconds=bad,
                    allow_same_kind_supersede=True,
                    now=101.0,
                )
            assert live.phase is LeasePhase.ACTIVE
            assert hooks_fired == []
        live.release()

    # refresh_theater_lease also rejects NaN/inf/bool/str/huge-int/<=0 without mutating ttl_seconds.
    for owner_id in ("win-refresh-bad", ""):
        t_lease = clean_global_registry.acquire(
            f"RefreshChar-{owner_id or 'legacy'}",
            TakeoverKind.THEATER,
            owner_id=owner_id,
            ttl_seconds=30.0,
            now=100.0,
        )
        for bad in (*bad_ttls, 0.0):
            with pytest.raises(ValueError):
                clean_global_registry.refresh_theater_lease(t_lease, ttl_seconds=bad, now=105.0)
            assert t_lease.ttl_seconds == 30.0
            assert t_lease.phase is LeasePhase.ACTIVE
        assert clean_global_registry.sweep_expired(now=135.0) >= 1
        assert t_lease.phase is LeasePhase.EXPIRED

    # activate_icebreaker_route rejects invalid ttl_seconds (including bool, inf & huge int) without disturbing active state.
    live_state = icebreaker_route_state.activate_icebreaker_route("Lan", "ice-good")
    for bad in bad_ttls:
        with pytest.raises(ValueError):
            icebreaker_route_state.activate_icebreaker_route("Lan", "ice-bad", ttl_seconds=bad)
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is live_state
    icebreaker_route_state.finalize_icebreaker_route("Lan")

    # Malformed _idle_ttl_seconds (including huge int) in a raw legacy compat dict falls back safely to
    # ICEBREAKER_IDLE_TTL_SECONDS instead of raising OverflowError or producing an immortal zombie lease.
    for idx, malformed in enumerate(
        (float("nan"), float("inf"), float("-inf"), -5.0, True, "bad", 10**400)
    ):
        name = f"Malformed-{idx}"
        clock[0] = 500.0
        icebreaker_route_state._icebreaker_route_states[name] = {
            "icebreaker_active": True,
            "lanlan_name": name,
            "session_id": f"s-{idx}",
            "_last_activity_monotonic": 500.0,
            "_idle_ttl_seconds": malformed,
        }
        lease = clean_global_registry.get_exclusive_lease(name, kind=TakeoverKind.ICEBREAKER)
        assert lease is not None
        assert lease.ttl_seconds == ICEBREAKER_IDLE_TTL_SECONDS
        clock[0] = 500.0 + ICEBREAKER_IDLE_TTL_SECONDS
        assert icebreaker_route_state.is_icebreaker_route_active(name) is False
        assert lease.phase is LeasePhase.EXPIRED

    # Malformed huge-int _last_activity_monotonic also falls back without OverflowError.
    clock[0] = 550.0
    icebreaker_route_state._icebreaker_route_states["MalformedMono"] = {
        "icebreaker_active": True,
        "lanlan_name": "MalformedMono",
        "session_id": "s-mono",
        "_last_activity_monotonic": 10**400,
    }
    assert icebreaker_route_state.is_icebreaker_route_active("MalformedMono") is True
    icebreaker_route_state.finalize_icebreaker_route("MalformedMono")

    # ttl_seconds=0.0 remains valid and expires immediately per existing contract.
    zero_hooks: list[str] = []
    with pytest.raises(TakeoverConflictError):
        clean_global_registry.acquire(
            "ZeroTTL",
            TakeoverKind.GAME,
            owner_id="z",
            ttl_seconds=0.0,
            on_release=lambda: zero_hooks.append("z"),
            now=600.0,
        )
    assert zero_hooks == ["z"]


def test_theater_tombstone_token_prevents_expired_lineage_lifting_reused_peer_tombstone(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Expired A -> B lineage must never lift a newer tombstone written after peer M reused name A."""
    # 1a. Direct rename-back (without prior prune) after A -> B, M -> A, close M, B expires.
    c1 = "win-tombstone-tok-direct"
    isolated_registry.acquire("A", TakeoverKind.THEATER, owner_id=c1, ttl_seconds=60.0, now=100.0)
    isolated_registry.acquire("M", TakeoverKind.THEATER, owner_id=c1, ttl_seconds=300.0, now=100.0)
    assert isolated_registry.release_character_theater_leases("A", renamed_to="B", now=105.0) == 1
    assert isolated_registry.release_character_theater_leases("M", renamed_to="A", now=110.0) == 1
    assert isolated_registry.release_theater_claim("A", activity_claim_id=c1, scope="character", now=115.0) is True
    assert ("A", c1) in isolated_registry._theater_released_char_claims

    # B expires at 165.0; renaming expired B -> A at 170.0 must preserve M's tombstone on (A, c1).
    isolated_registry.release_character_theater_leases("B", renamed_to="A", now=170.0)
    assert ("A", c1) in isolated_registry._theater_released_char_claims
    isolated_registry.mark_theater_activity("A", activity_claim_id=c1, now=171.0)
    assert isolated_registry.is_theater_active("A", now=171.0) is False

    # 1b. Pruning after B expires drops the stale A -> B lineage instead of anchoring it to M's tombstone.
    c2 = "win-tombstone-tok-prune"
    isolated_registry.acquire("A2", TakeoverKind.THEATER, owner_id=c2, ttl_seconds=60.0, now=200.0)
    isolated_registry.acquire("M2", TakeoverKind.THEATER, owner_id=c2, ttl_seconds=300.0, now=200.0)
    assert isolated_registry.release_character_theater_leases("A2", renamed_to="B2", now=205.0) == 1
    assert isolated_registry.release_character_theater_leases("M2", renamed_to="A2", now=210.0) == 1
    assert isolated_registry.release_theater_claim("A2", activity_claim_id=c2, scope="character", now=215.0) is True
    isolated_registry.sweep_expired(now=270.0)
    assert isolated_registry.is_theater_active("B2", now=270.0) is False
    assert ("A2", c2) not in isolated_registry._theater_claim_lineages
    isolated_registry.release_character_theater_leases("B2", renamed_to="A2", now=272.0)
    assert ("A2", c2) in isolated_registry._theater_released_char_claims

    # 2. Positive control: own multi-hop A -> B -> C (expires) -> A still lifts A's own tombstone
    # even while unrelated peer P keeps the claim alive.
    c3 = "win-tombstone-tok-own"
    isolated_registry.acquire("A3", TakeoverKind.THEATER, owner_id=c3, ttl_seconds=60.0, now=300.0)
    isolated_registry.acquire("P3", TakeoverKind.THEATER, owner_id=c3, ttl_seconds=500.0, now=300.0)
    assert isolated_registry.release_character_theater_leases("A3", renamed_to="B3", now=305.0) == 1
    assert isolated_registry.release_character_theater_leases("B3", renamed_to="C3", now=310.0) == 1
    assert isolated_registry.is_theater_active("C3", now=370.0) is False
    assert ("A3", c3) in isolated_registry._theater_released_char_claims
    isolated_registry.release_character_theater_leases("C3", renamed_to="A3", now=372.0)
    assert ("A3", c3) not in isolated_registry._theater_released_char_claims
    assert isolated_registry.is_theater_active("P3", now=372.0) is True


def test_theater_late_noop_char_release_preserves_tombstone_token_for_rename_back(
    isolated_registry: TakeoverLeaseRegistry,
):
    """Late no-op char releases or session ends must not rotate an existing tombstone token or drop stubs."""
    # 1. Exact cloud-pr-review R2 repro: late no-op release_theater_claim before and after sweep.
    w1 = "win-noop-preserve-tok"
    isolated_registry.acquire("A", TakeoverKind.THEATER, owner_id=w1, ttl_seconds=60.0, now=100.0)
    isolated_registry.acquire("P", TakeoverKind.THEATER, owner_id=w1, ttl_seconds=1000.0, now=100.0)
    assert isolated_registry.release_character_theater_leases("A", renamed_to="B", now=105.0) == 1
    assert isolated_registry.release_theater_claim("A", activity_claim_id=w1, scope="character", now=110.0) is False
    isolated_registry.sweep_expired(now=200.0)
    assert isolated_registry.release_theater_claim("A", activity_claim_id=w1, scope="character", now=202.0) is False
    isolated_registry.release_character_theater_leases("B", renamed_to="A", now=205.0)
    isolated_registry.mark_theater_activity("A", activity_claim_id=w1, now=206.0)
    assert isolated_registry.is_theater_active("A", now=206.0) is True

    # 2. Late no-op end_theater_session (step 4) while peer keeps claim alive must also preserve token.
    w2 = "win-noop-session-preserve"
    isolated_registry.acquire("A2", TakeoverKind.THEATER, owner_id=w2, ttl_seconds=60.0, now=300.0)
    isolated_registry.acquire("P2", TakeoverKind.THEATER, owner_id=w2, ttl_seconds=1000.0, now=300.0)
    assert isolated_registry.release_character_theater_leases("A2", renamed_to="B2", now=305.0) == 1
    isolated_registry.end_theater_session(
        "s-noop", "sess-noop", 1, character_name="A2", activity_claim_id=w2, now=310.0
    )
    isolated_registry.sweep_expired(now=400.0)
    isolated_registry.release_character_theater_leases("B2", renamed_to="A2", now=405.0)
    isolated_registry.mark_theater_activity("A2", activity_claim_id=w2, now=406.0)
    assert isolated_registry.is_theater_active("A2", now=406.0) is True

    # 3. Negative control: active release of a reused-name peer still rotates the token and blocks stale A3 -> B3.
    w3 = "win-noop-reused-peer"
    isolated_registry.acquire("A3", TakeoverKind.THEATER, owner_id=w3, ttl_seconds=60.0, now=500.0)
    isolated_registry.acquire("M3", TakeoverKind.THEATER, owner_id=w3, ttl_seconds=300.0, now=500.0)
    isolated_registry.acquire("P3", TakeoverKind.THEATER, owner_id=w3, ttl_seconds=1000.0, now=500.0)
    assert isolated_registry.release_character_theater_leases("A3", renamed_to="B3", now=505.0) == 1
    assert isolated_registry.release_character_theater_leases("M3", renamed_to="A3", now=510.0) == 1
    assert isolated_registry.release_theater_claim("A3", activity_claim_id=w3, scope="character", now=515.0) is True
    assert isolated_registry.release_theater_claim("A3", activity_claim_id=w3, scope="character", now=518.0) is False
    isolated_registry.sweep_expired(now=600.0)
    isolated_registry.release_character_theater_leases("B3", renamed_to="A3", now=605.0)
    isolated_registry.mark_theater_activity("A3", activity_claim_id=w3, now=606.0)
    assert isolated_registry.is_theater_active("A3", now=606.0) is False


def test_theater_rename_longer_ttl_onto_compat_target_preserves_handle_ownership(
    isolated_registry: TakeoverLeaseRegistry,
):
    """When a longer-TTL lease replaces an unexpired compat target, the migrated lease stays linked to its handle."""
    # 1. Claimed slot: target compat expires at 225; source explicit lease expires at 406 -> creates linked successor.
    claim = "win-compat-ext-own"
    isolated_registry._theater_activity_claims["Yui"] = {claim: 105.0}
    src_lease = isolated_registry.acquire(
        "Lan", TakeoverKind.THEATER, owner_id=claim, isolated=True, ttl_seconds=300.0, now=106.0
    )
    assert isolated_registry.release_character_theater_leases("Lan", renamed_to="Yui", now=110.0) == 1
    migrated = isolated_registry.get_theater_lease("Yui", owner_id=claim, now=115.0)
    assert migrated is not None
    assert isolated_registry.resolve_owned_theater_lease(src_lease, now=115.0) is migrated
    assert (
        isolated_registry.release_theater_claim(
            "Lan",
            activity_claim_id=claim,
            expected_lease=src_lease,
            scope="character",
            include_isolated=True,
            follow_rename_lineage=True,
            now=116.0,
        )
        is True
    )
    assert migrated.phase is LeasePhase.RELEASED
    assert isolated_registry.is_theater_active("Yui", now=116.0) is False

    # 2. Legacy slot symmetry: longer-TTL legacy lease replacing compat target stays linked to its handle.
    isolated_registry._theater_last_activity["YuiLeg"] = 105.0
    src_leg = isolated_registry.acquire(
        "LanLeg", TakeoverKind.THEATER, owner_id="", isolated=True, ttl_seconds=300.0, now=106.0
    )
    assert isolated_registry.release_character_theater_leases("LanLeg", renamed_to="YuiLeg", now=110.0) == 1
    migrated_leg = isolated_registry.get_theater_lease("YuiLeg", owner_id="", now=115.0)
    assert migrated_leg is not None
    assert isolated_registry.resolve_owned_theater_lease(src_leg, now=115.0) is migrated_leg
    assert (
        isolated_registry.release_theater_claim(
            "LanLeg",
            activity_claim_id="",
            expected_lease=src_leg,
            include_isolated=True,
            follow_rename_lineage=True,
            now=116.0,
        )
        is True
    )
    assert migrated_leg.phase is LeasePhase.RELEASED
    assert isolated_registry.is_theater_active("YuiLeg", now=116.0) is False

    # 3. Shorter-TTL source still preserves target compat unshortened without claiming ownership over target.
    short_claim = "win-compat-short-keep"
    isolated_registry._theater_activity_claims["YuiShort"] = {short_claim: 105.0}
    short_lease = isolated_registry.acquire(
        "LanShort", TakeoverKind.THEATER, owner_id=short_claim, isolated=True, ttl_seconds=10.0, now=106.0
    )
    assert isolated_registry.release_character_theater_leases("LanShort", renamed_to="YuiShort", now=110.0) == 1
    assert isolated_registry.resolve_owned_theater_lease(short_lease, now=115.0) is None
    assert isolated_registry.is_theater_active("YuiShort", now=220.0) is True
    assert isolated_registry.is_theater_active("YuiShort", now=225.0) is False


def test_icebreaker_compat_write_shadowed_by_game_anchors_monotonic_and_expires(
    clean_global_registry: TakeoverLeaseRegistry,
    monkeypatch: pytest.MonkeyPatch,
):
    """Active ICEBREAKER compat write shadowed by GAME must anchor monotonic TTL immediately and expire on schedule."""
    from utils import icebreaker_route_state, takeover_lease

    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    patch_module_clock(
        monkeypatch,
        icebreaker_route_state,
        monotonic=lambda: clock[0],
        time=lambda: 1_700_000_000.0 + clock[0],
    )

    game_lease = clean_global_registry.acquire("Lan", TakeoverKind.GAME, owner_id="g1", now=100.0)
    shadowed = {"icebreaker_active": True, "lanlan_name": "Lan", "session_id": "ice-shadow"}
    icebreaker_route_state._icebreaker_route_states["Lan"] = shadowed
    assert shadowed["_last_activity_monotonic"] == 100.0

    # Advancing past ICEBREAKER_IDLE_TTL_SECONDS and releasing GAME must evict shadowed ICEBREAKER, not promote fresh.
    clock[0] = 100.0 + ICEBREAKER_IDLE_TTL_SECONDS
    assert game_lease.release(now=clock[0]) is True
    assert shadowed["icebreaker_active"] is False
    assert icebreaker_route_state.is_icebreaker_route_active("Lan") is False
    assert clean_global_registry.get_exclusive_lease("Lan") is None

    # Existing valid monotonic timestamp is preserved, and explicit _idle_ttl_seconds=None still promotes after GAME.
    clock[0] = 2000.0
    game_lease_2 = clean_global_registry.acquire("Yui", TakeoverKind.GAME, owner_id="g2", now=2000.0)
    unlimited = {
        "icebreaker_active": True,
        "lanlan_name": "Yui",
        "session_id": "ice-unlimited",
        "_last_activity_monotonic": 1950.0,
        "_idle_ttl_seconds": None,
    }
    icebreaker_route_state._icebreaker_route_states["Yui"] = unlimited
    assert unlimited["_last_activity_monotonic"] == 1950.0
    clock[0] = 5000.0
    assert game_lease_2.release(now=clock[0]) is True
    promoted = clean_global_registry.get_exclusive_lease("Yui", kind=TakeoverKind.ICEBREAKER)
    assert promoted is not None and promoted.ttl_seconds is None
    assert icebreaker_route_state.is_icebreaker_route_active("Yui") is True
    icebreaker_route_state.finalize_icebreaker_route("Yui")
