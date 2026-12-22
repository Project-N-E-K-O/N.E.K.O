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

"""Integration tests for router consumers migrated to ``utils.takeover_lease``."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.responses import JSONResponse

import main_routers.websocket_router as websocket_router
from main_logic.proactive_chat import contracts
from main_routers import numeric_theater_router, terminal_control
from main_routers.characters_router import crud as characters_crud
from main_routers.game_router import runtime as gr_runtime
from main_routers.game_router.route_lifecycle import (
    _TAKEOVER_LEASE_KEY,
    _TAKEOVER_TOKEN_KEY,
)
from main_routers.system_router import AUTOSTART_CSRF_TOKEN, proactive_chat_flow
from main_routers.visit_router import runtime as visit_rtm
from main_routers.visit_router import transport_ws as visit_transport_ws
from tests.fake_clock import patch_module_clock
from tests.unit.game_route_test_helpers import (
    TakeoverManagerDouble,
    gr_patch_all,
    reset_game_route_state,
)
from tests.unit.test_proactive_service_boundary import _wire_router_dependencies
from tests.unit.test_theater_numeric_v2_router import _client as numeric_client
from tests.unit.test_websocket_binary_audio import (
    _EventWebSocket,
    _install_protocol_endpoint,
    _ProtocolManager,
)
from tests.unit.visit_runtime_harness import (
    NOW as VISIT_NOW,
    FakeClock,
    finish as visit_finish,
    make_side as visit_make_side,
    patch_admission as visit_patch_admission,
    start_side as visit_start_side,
    through_gate as visit_through_gate,
)
from utils import (
    external_route_registry,
    game_route_state,
    icebreaker_route_state,
    takeover_lease,
    theater_activity,
    visit_route_state,
)
from utils.takeover_lease import (
    LeasePhase,
    TakeoverConflictError,
    TakeoverKind,
    get_takeover_lease_registry,
)


@pytest.fixture(autouse=True)
def _clean_registry_and_routers():
    registry = get_takeover_lease_registry()
    registry.reset()
    numeric_theater_router._theater_activity_leases.clear()
    numeric_theater_router._fenced_theater_handles.clear()
    visit_rtm._reset_for_tests()
    visit_transport_ws._reset_for_tests()
    visit_route_state._reset_for_tests()
    visit_rtm.register_visit_route_kind()
    yield
    registry.reset()
    numeric_theater_router._theater_activity_leases.clear()
    numeric_theater_router._fenced_theater_handles.clear()
    visit_rtm._reset_for_tests()
    visit_transport_ws._reset_for_tests()
    visit_route_state._reset_for_tests()


class _FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload
        self.base_url = "http://127.0.0.1:8000/"
        self.url = SimpleNamespace(path="/api/test")
        self.method = "POST"
        self.headers = {
            "origin": "http://127.0.0.1:8000",
            "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
        }

    async def json(self):
        return self._payload


class _LockObservingManager(TakeoverManagerDouble):
    def __init__(self) -> None:
        super().__init__()
        self.release_lock_states: list[bool] = []
        self.raise_on_release = False
        self.resubmitted_callbacks: list[dict] = []

    def release_takeover(self, token, *, force: bool = False) -> bool:
        self.release_lock_states.append(get_takeover_lease_registry()._lock.locked())
        if self.raise_on_release:
            raise RuntimeError("release_takeover_boom")
        return super().release_takeover(token, force=force)

    def submit_proactive_callback(self, callback, *, priority=0, coalesce_key=None):
        self.resubmitted_callbacks.append(
            {"callback": callback, "priority": priority, "coalesce_key": coalesce_key}
        )


# ---------------------------------------------------------------------------
# Handoff (a): characters_router/crud.py explicit CHARACTER_MUTATION barriers
# ---------------------------------------------------------------------------


def test_character_mutation_barriers_acquire_explicit_leases_and_rollback_on_conflict():
    """Acquiring multi-name CHARACTER_MUTATION barriers rolls back earlier names on conflict."""
    registry = get_takeover_lease_registry()
    blocker = registry.acquire("NewLan", TakeoverKind.GAME, owner_id="ext-game")
    try:
        with pytest.raises(TakeoverConflictError):
            characters_crud._acquire_character_mutation_barriers(
                "OldLan", "NewLan", owner_id="rename_catgirl"
            )
        # First barrier must have been rolled back cleanly.
        assert registry.has_barrier("OldLan") is False
        assert registry.has_barrier("NewLan") is False
        assert registry.get_exclusive_lease("NewLan") is blocker
    finally:
        blocker.release()


@pytest.mark.asyncio
async def test_rename_catgirl_serialized_holds_explicit_barriers_immune_to_legacy_end(monkeypatch):
    """_rename_catgirl_serialized holds explicit CHARACTER_MUTATION leases and releases them in finally."""
    registry = get_takeover_lease_registry()
    observed: list[tuple[bool, bool, bool]] = []

    class _FakeConfigManager:
        def load_characters(self, *, require_authoritative: bool = False) -> dict:
            return {
                "当前猫娘": "Lan",
                "猫娘": {"Lan": {"_character_uid": "uid-lan"}},
                "主人": {"档案名": "Master"},
            }

        async def aload_characters(self, *, require_authoritative: bool = False) -> dict:
            return self.load_characters(require_authoritative=require_authoritative)

    async def _probe_refusal(_cm, _new_name: str, _label: str):
        old_lease = registry._barriers.get("Lan")
        new_lease = registry._barriers.get("LanNew")
        assert old_lease is not None and not old_lease._legacy_managed
        assert new_lease is not None and not new_lease._legacy_managed
        # Legacy end_character_mutation must NOT prematurely clear explicit barriers.
        external_route_registry.end_character_mutation("Lan", "LanNew")
        observed.append((
            old_lease.is_live,
            new_lease.is_live,
            registry.has_barrier("Lan") and external_route_registry.is_external_route_locked("Lan"),
        ))
        return JSONResponse({"success": False, "error": "stopped_for_probe"}, status_code=409)

    monkeypatch.setattr(characters_crud, "get_config_manager", lambda: _FakeConfigManager())
    monkeypatch.setattr(characters_crud, "get_session_manager", lambda: {})
    monkeypatch.setattr(characters_crud, "_visit_name_refusal", _probe_refusal)

    response = await characters_crud._rename_catgirl_serialized("Lan", "LanNew")
    assert response.status_code == 409
    assert observed == [(True, True, True)]
    # Both barriers must be released in finally even on early refusal return.
    assert registry.has_barrier("Lan") is False
    assert registry.has_barrier("LanNew") is False


@pytest.mark.asyncio
async def test_delete_catgirl_serialized_handles_explicit_barrier_conflict_and_releases_on_error(monkeypatch):
    """_delete_catgirl_by_name_serialized rejects barrier conflicts with 400 and releases barriers on failure."""
    registry = get_takeover_lease_registry()

    class _FakeConfigManager:
        def load_characters(self, *, require_authoritative: bool = False) -> dict:
            return {
                "当前猫娘": "Other",
                "猫娘": {
                    "Lan": {"_character_uid": "uid-lan"},
                    "Other": {"_character_uid": "uid-other"},
                },
                "主人": {"档案名": "Master"},
            }

        async def aload_characters(self, *, require_authoritative: bool = False) -> dict:
            return self.load_characters(require_authoritative=require_authoritative)

    monkeypatch.setattr(characters_crud, "get_config_manager", lambda: _FakeConfigManager())
    monkeypatch.setattr(characters_crud, "is_character_lifecycle_locked", lambda _name: False)

    # Pre-existing explicit barrier causes TakeoverConflictError -> 400 EXTERNAL_ROUTE_ACTIVE.
    existing = registry.acquire("Lan", TakeoverKind.CHARACTER_MUTATION, owner_id="peer")
    try:
        conflict_resp = await characters_crud._delete_catgirl_by_name_serialized("Lan")
        assert conflict_resp.status_code == 400
        assert json.loads(conflict_resp.body)["error_code"] == characters_crud.EXTERNAL_ROUTE_ACTIVE
    finally:
        existing.release()

    # When begin_retire fails, the acquired explicit barrier is released before returning 409.
    held_during_retire: list[bool] = []
    from main_routers.visit_router import character_hooks as visit_hooks

    async def _failing_begin_retire(_cm, name: str, _uid: str):
        lease = registry._barriers.get(name)
        held_during_retire.append(lease is not None and not lease._legacy_managed)
        raise RuntimeError("visit_retire_busy")

    monkeypatch.setattr(visit_hooks, "begin_retire", _failing_begin_retire)
    resp = await characters_crud._delete_catgirl_by_name_serialized("Lan")
    assert resp.status_code == 409
    assert held_during_retire == [True]
    assert registry.has_barrier("Lan") is False


# ---------------------------------------------------------------------------
# Handoffs (b), (c), (d): game_router admission, supersede order, unmute, sweep
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_game_route_start_rejects_explicit_non_route_game_lease_before_touching_routes(monkeypatch):
    """An explicit non-route GAME lease blocks /route/start without touching existing routes or takeover."""
    registry = get_takeover_lease_registry()
    manager = _LockObservingManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})

    with reset_game_route_state():
        external_game = registry.acquire(
            "Lan", TakeoverKind.GAME, owner_id="external-game-reservation"
        )
        try:
            result = await gr_runtime.game_route_start(
                "drawing_guess",
                _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-blocked"}),
            )
            assert result == {"ok": False, "reason": "route_owned_by_external"}
            assert gr_runtime._get_active_game_route_state("Lan") is None
            assert manager.takeover_owner() is None
            assert registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME) is external_game
        finally:
            external_game.release()


@pytest.mark.asyncio
async def test_game_route_start_awaits_draining_exit_task_before_acquiring_new_lease(monkeypatch):
    """Superseding /route/start waits for a draining route's _exit_task to release its lease before acquiring."""
    registry = get_takeover_lease_registry()
    manager = _LockObservingManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())
    gr_patch_all(monkeypatch, "_submit_game_archive_to_memory", AsyncMock(return_value={"ok": True}))

    gate = asyncio.Event()
    entered_exit = asyncio.Event()

    async def _slow_cancel(_state, _mgr):
        entered_exit.set()
        await gate.wait()

    gr_patch_all(monkeypatch, "_cancel_route_game_speech", _slow_cancel)

    with reset_game_route_state():
        started_a = await gr_runtime.game_route_start(
            "drawing_guess",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-a"}),
        )
        assert started_a["ok"] is True
        state_a = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        lease_a = state_a[_TAKEOVER_LEASE_KEY]
        assert lease_a.phase is LeasePhase.ACTIVE

        # Put route A into DRAINING via an in-flight finalize task blocked at gate.
        exit_task = asyncio.create_task(
            gr_runtime._finalize_game_route_state(state_a, reason="page_exit")
        )
        await entered_exit.wait()
        assert state_a["game_route_active"] is False
        assert lease_a.phase is LeasePhase.DRAINING

        # Start route B concurrently; it must wait for exit_task before acquiring its lease.
        start_b_task = asyncio.create_task(
            gr_runtime.game_route_start(
                "soccer",
                _FakeRequest({"lanlan_name": "Lan", "session_id": "soc-b"}),
            )
        )
        await asyncio.sleep(0.02)
        assert not start_b_task.done()
        assert registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME) is lease_a

        # Release the gate so route A finishes teardown and releases lease_a.
        gate.set()
        await exit_task
        started_b = await start_b_task
        assert started_b["ok"] is True

        state_b = gr_runtime._get_active_game_route_state("Lan", "soccer")
        lease_b = state_b[_TAKEOVER_LEASE_KEY]
        assert lease_a.phase is LeasePhase.RELEASED
        assert lease_b.phase is LeasePhase.ACTIVE
        assert lease_b.lease_id != lease_a.lease_id
        assert manager.takeover_owner() == "game"


def test_activate_game_route_mints_explicit_lease_without_legacy_overwrite_warning(caplog, monkeypatch):
    """_activate_game_route acquires an explicit GAME lease and logs no spurious overwrite warning."""
    registry = get_takeover_lease_registry()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {})
    with reset_game_route_state():
        with caplog.at_level(logging.WARNING, logger="utils.takeover_lease"):
            state = gr_runtime._activate_game_route("drawing_guess", "dg-clean", "Lan")
        lease = state[_TAKEOVER_LEASE_KEY]
        assert not lease._legacy_managed
        assert registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME) is lease
        assert not any("skipped lease overwrite" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_game_route_abnormal_lease_end_and_state_pop_unmute_outside_lock(monkeypatch):
    """Abnormal lease termination or state-dict pop automatically unmutes manager outside the lock."""
    manager = _LockObservingManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())

    with reset_game_route_state():
        res1 = await gr_runtime.game_route_start(
            "drawing_guess",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-abn-1"}),
        )
        assert res1["ok"] is True
        state1 = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        assert manager.takeover_owner() == "game"

        # Case 1: Abnormal direct lease release unmutes manager outside the registry lock
        # and does not re-promote the bound game state into a zombie legacy lease.
        assert state1[_TAKEOVER_LEASE_KEY].release() is True
        assert manager.takeover_owner() is None
        assert _TAKEOVER_TOKEN_KEY not in state1
        assert state1["game_route_active"] is False
        assert get_takeover_lease_registry().get_exclusive_lease("Lan") is None
        assert manager.release_lock_states == [False]
        game_route_state._game_route_states.pop(("Lan", "drawing_guess"), None)
        manager.release_lock_states.clear()

        # Case 2: Abnormal pop from _game_route_states releases the bound explicit lease and unmutes.
        res2 = await gr_runtime.game_route_start(
            "drawing_guess",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-abn-2"}),
        )
        assert res2["ok"] is True
        state2 = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        lease2 = state2[_TAKEOVER_LEASE_KEY]
        assert manager.takeover_owner() == "game"

        game_route_state._game_route_states.pop(("Lan", "drawing_guess"))
        assert lease2.phase is LeasePhase.RELEASED
        assert manager.takeover_owner() is None
        assert _TAKEOVER_TOKEN_KEY not in state2
        assert manager.release_lock_states == [False]


@pytest.mark.asyncio
async def test_release_route_takeover_releases_lease_immediately_and_preserves_draining_on_error(monkeypatch):
    """_release_route_takeover releases the lease right after unmute, keeping DRAINING if unmute raises."""
    manager = _LockObservingManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())

    with reset_game_route_state():
        assert (
            await gr_runtime.game_route_start(
                "drawing_guess",
                _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-rel"}),
            )
        )["ok"] is True
        state = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        lease = state[_TAKEOVER_LEASE_KEY]

        gr_runtime._clear_route_activity_flags(state)
        assert lease.phase is LeasePhase.DRAINING

        # If manager.release_takeover raises, token and DRAINING lease both stay intact for retry/sweep.
        manager.raise_on_release = True
        with pytest.raises(RuntimeError, match="release_takeover_boom"):
            gr_runtime._release_route_takeover(state, manager)
        assert _TAKEOVER_TOKEN_KEY in state
        assert lease.phase is LeasePhase.DRAINING

        # Once manager.release_takeover succeeds, lease releases immediately with no duplicate unmute call.
        manager.raise_on_release = False
        calls_before = len(manager.release_lock_states)
        assert gr_runtime._release_route_takeover(state, manager) is True
        assert lease.phase is LeasePhase.RELEASED
        assert _TAKEOVER_TOKEN_KEY not in state
        assert len(manager.release_lock_states) == calls_before + 1


@pytest.mark.asyncio
async def test_cleanup_expired_sessions_invokes_periodic_takeover_lease_sweep(monkeypatch):
    """cleanup_expired_sessions() sweeps overdue TakeoverLease entries every sweep cycle."""
    registry = get_takeover_lease_registry()
    expired_hooks: list[str] = []
    lease = registry.acquire(
        "Lan",
        TakeoverKind.GAME,
        owner_id="periodic-sweep",
        ttl_seconds=1.0,
        now=1.0,
        on_release=lambda: expired_hooks.append("swept"),
    )

    sleeps = 0

    async def _one_tick_sleep(_delay: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(gr_runtime.asyncio, "sleep", _one_tick_sleep)
    gr_patch_all(monkeypatch, "_drop_expired_route_states", AsyncMock())

    with pytest.raises(asyncio.CancelledError):
        await gr_runtime.cleanup_expired_sessions()

    assert lease.phase is LeasePhase.EXPIRED
    assert expired_hooks == ["swept"]


# ---------------------------------------------------------------------------
# Handoffs (e) & (f): numeric_theater_router explicit handles & multi-char scope
# ---------------------------------------------------------------------------


def test_numeric_theater_claimed_requests_use_isolated_handles_immune_to_legacy_apis(tmp_path, monkeypatch):
    """Claimed HTTP theater requests use isolated handles immune to legacy clear/mark and release via endpoint."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)
    name = numeric_theater_router._current_catgirl_binding(
        numeric_theater_router.get_config_manager()
    )["catgirl_name"]

    with client:
        start = client.post(
            "/api/theater-numeric/session/start",
            headers={"X-Neko-Theater-Activity": "win-iso-1"},
            json={"story_id": "numeric_v2_contract", "session_id": "iso_sess"},
        )
        assert start.status_code == 200
        assert start.json()["activity_claimed"] is True

        lease = registry.get_theater_lease(name, owner_id="win-iso-1")
        assert lease is not None
        assert lease._isolated is True

        # Legacy theater_activity calls must not clear or overwrite the isolated handle.
        theater_activity.clear_theater_activity(name, activity_claim_id="win-iso-1")
        assert lease.phase is LeasePhase.ACTIVE
        assert theater_activity.is_theater_active(name) is True
        assert theater_activity.mark_theater_activity(name, activity_claim_id="win-iso-1") is False

        # Follow-up request refreshes the exact same handle in-place.
        poll = client.get(
            "/api/theater-numeric/session/iso_sess?story_id=numeric_v2_contract",
            headers={"X-Neko-Theater-Activity": "win-iso-1"},
        )
        assert poll.status_code == 200
        assert poll.json()["activity_claimed"] is True
        same_lease = registry.get_theater_lease(name, owner_id="win-iso-1")
        assert same_lease is lease

        # Explicit router /session/release terminates the isolated handle cleanly.
        rel = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-iso-1", "catgirl_name": name},
        )
        assert rel.status_code == 200
        assert lease.phase is LeasePhase.RELEASED
        assert registry.is_theater_active(name) is False


def test_numeric_theater_claim_release_clears_renamed_alias_while_preserving_peer_window(tmp_path, monkeypatch):
    """POST /session/release with a claim_id releases that window across renames while preserving peer windows."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-shared",
                "session_id": session_id,
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": catgirl},
        }

    # Two independent windows performing with Lan (win-closing and win-peer).
    rec_lan = numeric_theater_router._record_theater_session_activity(
        _payload("Lan", "s-lan-1"), activity_claim_id="win-closing"
    )
    rec_peer = numeric_theater_router._record_theater_session_activity(
        _payload("Lan", "s-lan-2"), activity_claim_id="win-peer"
    )
    assert rec_lan is True
    assert rec_peer is True

    # Server commits rename Lan -> Yui (migrating both windows) and records a turn for win-closing under Yui,
    # before win-closing's browser observes the new name.
    migrated = registry.release_character_theater_leases("Lan", renamed_to="Yui")
    assert migrated == 2
    rec_yui = numeric_theater_router._record_theater_session_activity(
        _payload("Yui", "s-lan-1"), activity_claim_id="win-closing"
    )
    assert rec_yui is True
    yui_closing = registry.get_theater_lease("Yui", owner_id="win-closing")
    yui_peer = registry.get_theater_lease("Yui", owner_id="win-peer")
    assert yui_closing is not None and yui_peer is not None

    with client:
        # Browser closes sending stale catgirl_name="Lan" + activity_claim_id="win-closing":
        # must release Yui's lease for win-closing and tombstone win-closing, while preserving win-peer on Yui!
        r1 = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-closing", "catgirl_name": "Lan"},
        )
        assert r1.status_code == 200
        assert yui_closing.phase is LeasePhase.RELEASED
        assert yui_peer.phase is LeasePhase.ACTIVE
        assert registry.is_theater_active("Lan") is False
        assert registry.is_theater_active("Yui") is True
        replay_closed = numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "s-lan-1"), activity_claim_id="win-closing"
        )
        assert replay_closed is False

        # Peer window (still holding stale name "Lan" after rename-back Yui -> Lan without any turn) closes cleanly!
        hop_back = registry.release_character_theater_leases("Yui", renamed_to="Lan")
        assert hop_back == 1
        assert registry.is_theater_active("Yui") is False
        assert registry.is_theater_active("Lan") is True
        r2 = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-peer", "catgirl_name": "Lan"},
        )
        assert r2.status_code == 200
        assert registry.is_theater_active("Lan") is False
        replay_peer = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-lan-2"), activity_claim_id="win-peer"
        )
        assert replay_peer is False


def test_numeric_theater_generational_release_fencing_and_expired_fallback(tmp_path, monkeypatch):
    """A REVOKED tracked handle never revokes a newer live lease; an EXPIRED handle still tombstones its claim."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-fence",
                "session_id": session_id,
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Generational fencing: a REVOKED tracked handle must NOT fall back and kill a newer live lease.
        rec_gen1 = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-gen1"), activity_claim_id="win-gen"
        )
        assert rec_gen1 is True
        gen1 = numeric_theater_router._theater_activity_leases[("Lan", "win-gen")]
        gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-gen",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert gen1.phase is LeasePhase.REVOKED
        assert numeric_theater_router._theater_activity_leases[("Lan", "win-gen")] is gen1

        stale_rel = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen", "catgirl_name": "Lan"},
        )
        assert stale_rel.status_code == 200
        assert gen2.phase is LeasePhase.ACTIVE
        assert registry.get_theater_lease("Lan", owner_id="win-gen") is gen2
        assert "win-gen" not in registry._theater_released_claims
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-gen")) is gen1

        # Repeated identical release, claim-only release, and intervening prune all stay idempotently fenced.
        stale_rel_repeat = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen", "catgirl_name": "Lan"},
        )
        assert stale_rel_repeat.status_code == 200
        assert gen2.phase is LeasePhase.ACTIVE
        assert "win-gen" not in registry._theater_released_claims

        stale_rel_claim_only = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen"},
        )
        assert stale_rel_claim_only.status_code == 200
        assert gen2.phase is LeasePhase.ACTIVE
        assert registry.get_theater_lease("Lan", owner_id="win-gen") is gen2
        assert "win-gen" not in registry._theater_released_claims

        numeric_theater_router._prune_dead_theater_leases()
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-gen")) is gen1

        # 2. Once gen2 ends, the REVOKED fence auto-prunes (zero leak); an EXPIRED handle still tombstones its claim.
        gen2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "win-gen") not in numeric_theater_router._theater_activity_leases
        expired_handle = registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id="win-exp", ttl_seconds=1.0, now=1.0, isolated=True
        )
        numeric_theater_router._theater_activity_leases[("Lan", "win-exp")] = expired_handle
        swept = registry.sweep_expired(now=5.0)
        assert swept >= 1
        assert expired_handle.phase is LeasePhase.EXPIRED
        exp_rel = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-exp", "catgirl_name": "Lan"},
        )
        assert exp_rel.status_code == 200
        assert "win-exp" in registry._theater_released_claims
        late_exp = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-exp-late"), activity_claim_id="win-exp"
        )
        assert late_exp is False


def test_numeric_theater_stale_ended_response_preserves_live_tracked_handle():
    """A delayed active response for an ended lifecycle returns False without dropping the resumed handle."""
    registry = get_takeover_lease_registry()

    def _resp(status: str, lifecycle: int) -> dict:
        return {
            "ok": True,
            "session": {
                "status": status,
                "story_package_id": "st-fence",
                "session_id": "sess-fence",
                "lifecycle_revision": lifecycle,
            },
            "participants": {"catgirl_name": "Lan"},
        }

    assert numeric_theater_router._record_theater_session_activity(
        _resp("ended", 1), activity_claim_id=""
    ) is True
    assert numeric_theater_router._record_theater_session_activity(
        _resp("active", 2), activity_claim_id="win-f"
    ) is True
    live_handle = registry.get_theater_lease("Lan", owner_id="win-f")
    assert live_handle is not None

    # Delayed lifecycle-0 active response is rejected, yet the tracked live handle stays intact.
    assert numeric_theater_router._record_theater_session_activity(
        _resp("active", 0), activity_claim_id="win-f"
    ) is False
    assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-f")) is live_handle
    assert numeric_theater_router._record_theater_session_activity(
        _resp("active", 2), activity_claim_id="win-f"
    ) is True
    assert registry.get_theater_lease("Lan", owner_id="win-f") is live_handle


# ---------------------------------------------------------------------------
# visit_router/runtime.py: TakeoverLease tracking, DRAINING, abnormal unmute
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_visit_runtime_tracks_lease_enters_draining_and_releases_on_teardown(tmp_path, monkeypatch):
    """VisitRuntime captures its VISIT lease, enters DRAINING after release, and releases cleanly on teardown."""
    registry = get_takeover_lease_registry()
    visit_patch_admission(monkeypatch)
    clock, wall = FakeClock(1000.0), FakeClock(VISIT_NOW)
    side = visit_make_side(tmp_path, "host", clock=clock, wall=wall)

    rt = await visit_start_side(side, clock=clock, wall=wall)
    lease = rt.takeover_lease
    assert lease is not None
    assert lease.kind is TakeoverKind.VISIT
    assert lease.phase is LeasePhase.RESERVED

    await visit_through_gate(rt)
    assert rt.takeover_token is not None

    # Request finalize and finish cleanly; lease must release on teardown.
    rt.request_finalize("user_end")
    await visit_finish(rt, clock)
    assert lease.phase is LeasePhase.RELEASED
    assert rt.takeover_lease is None
    assert visit_rtm.is_visit_route_locked(rt.lanlan_name) is False
    assert registry.get_exclusive_lease(rt.lanlan_name, kind=TakeoverKind.VISIT) is None


@pytest.mark.asyncio
async def test_visit_runtime_abnormal_lease_release_unmutes_host_outside_lock(tmp_path, monkeypatch):
    """Abnormal termination of VisitRuntime.takeover_lease unmutes host outside the registry lock."""
    registry = get_takeover_lease_registry()
    visit_patch_admission(monkeypatch)
    clock, wall = FakeClock(1000.0), FakeClock(VISIT_NOW)
    side = visit_make_side(tmp_path, "host", clock=clock, wall=wall)

    lock_states: list[bool] = []
    orig_release = side.host.release_takeover

    def _observing_release(token):
        lock_states.append(registry._lock.locked())
        return orig_release(token)

    monkeypatch.setattr(side.host, "release_takeover", _observing_release)

    rt = await visit_start_side(side, clock=clock, wall=wall)
    await visit_through_gate(rt)
    token = rt.takeover_token
    assert token is not None
    assert side.host.takeovers == [token]
    assert side.host.released == []

    # Abnormally release the lease directly; bound hook must unmute host outside the lock
    # and clean up the bound visit slot without re-promoting a zombie legacy lease.
    assert rt.takeover_lease is not None
    assert rt.takeover_lease._legacy_managed is False
    assert rt.takeover_lease.release() is True
    assert side.host.released == [token]
    assert rt.takeover_token is None
    assert lock_states == [False]
    assert get_takeover_lease_registry().get_exclusive_lease(side.name) is None
    assert visit_route_state.get_visit_route_state(side.name) is None

    rt.request_finalize("abort")
    await visit_finish(rt, clock)


@pytest.mark.asyncio
async def test_game_route_supersede_inactive_residual_token_unmutes_and_hands_off_callbacks(monkeypatch):
    """Superseding an inactive route with residual token passes mgr and hands off callbacks; mgr=None falls back via lease hook."""
    registry = get_takeover_lease_registry()
    manager = _LockObservingManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())

    with reset_game_route_state():
        # Case 1: Supersede scan hits an inactive route holding _takeover_token without _exit_task.
        started = await gr_runtime.game_route_start(
            "drawing_guess",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-res-1"}),
        )
        assert started["ok"] is True
        old_state = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        old_lease = old_state[_TAKEOVER_LEASE_KEY]
        inbox = old_state[gr_runtime._TAKEOVER_CALLBACK_INBOX_KEY]
        parked_cb = {"source_kind": "plugin", "text": "deferred-cue", "priority": 2, "coalesce_key": "k1"}
        assert inbox.accept(parked_cb) is True

        # Flip inactive while keeping residual takeover token (no _exit_task).
        old_state["game_route_active"] = False
        assert old_state.get("_exit_task") is None
        assert old_state.get(_TAKEOVER_TOKEN_KEY) is not None

        # Even if the new game start cannot proceed afterwards, supersede teardown must unmute
        # manager and hand off parked callbacks to manager instead of dropping them.
        await gr_runtime._finalize_superseded_route_if_current(
            old_state,
            character_name="Lan",
            old_game_type="drawing_guess",
            old_session_id="dg-res-1",
            new_game_type="soccer",
            new_session_id="soc-res-2",
        )
        assert manager.takeover_owner() is None
        assert _TAKEOVER_TOKEN_KEY not in old_state
        assert old_lease.phase is LeasePhase.RELEASED
        assert registry.get_exclusive_lease("Lan") is None
        assert len(manager.resubmitted_callbacks) == 1
        assert manager.resubmitted_callbacks[0]["callback"] is parked_cb

        # Case 2: _release_route_takeover(state, mgr=None) releases the lease BEFORE popping token
        # so the lease on_release hook still unmutes the bound SessionManager.
        started2 = await gr_runtime.game_route_start(
            "drawing_guess",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "dg-res-2"}),
        )
        assert started2["ok"] is True
        state2 = gr_runtime._get_active_game_route_state("Lan", "drawing_guess")
        lease2 = state2[_TAKEOVER_LEASE_KEY]
        assert manager.takeover_owner() == "game"

        gr_runtime._release_route_takeover(state2, mgr=None)
        assert manager.takeover_owner() is None
        assert _TAKEOVER_TOKEN_KEY not in state2
        assert lease2.phase is LeasePhase.RELEASED
        assert registry.get_exclusive_lease("Lan") is None


@pytest.mark.asyncio
async def test_visit_start_acquires_explicit_lease_and_refuses_active_legacy_icebreaker(tmp_path, monkeypatch):
    """start_visit refuses active legacy ICEBREAKER and otherwise mints an explicit VISIT lease visible to terminal_control."""
    registry = get_takeover_lease_registry()
    visit_patch_admission(monkeypatch)
    clock, wall = FakeClock(1000.0), FakeClock(VISIT_NOW)
    side = visit_make_side(tmp_path, "host", clock=clock, wall=wall)

    # 1. Active legacy ICEBREAKER blocks start_visit cleanly with VISIT_E_BUSY / route_owned.
    icebreaker_route_state.activate_icebreaker_route(side.name, session_id="ice-legacy")
    try:
        with pytest.raises(visit_rtm.VisitRefused) as exc_info:
            await visit_start_side(side, clock=clock, wall=wall)
        assert exc_info.value.status == 409
        assert exc_info.value.body == {"code": "VISIT_E_BUSY", "reason": "route_owned"}
        assert visit_route_state.get_visit_route_state(side.name) is None
        assert registry.get_exclusive_lease(side.name, kind=TakeoverKind.ICEBREAKER) is not None
    finally:
        icebreaker_route_state.finalize_icebreaker_route(side.name)

    # 2. Once ICEBREAKER ends, start_visit acquires an explicit VISIT lease (RESERVED -> ACTIVE),
    # keeping terminal_control and visit_route_state aligned.
    rt = await visit_start_side(side, clock=clock, wall=wall)
    try:
        assert rt.takeover_lease is not None
        assert rt.takeover_lease._legacy_managed is False
        assert rt.takeover_lease.phase is LeasePhase.RESERVED
        assert registry.get_exclusive_lease(side.name, kind=TakeoverKind.VISIT) is rt.takeover_lease
        assert visit_route_state.is_visit_route_active(side.name) is True
        assert terminal_control._backend_busy_reason(SimpleNamespace(lanlan_name=side.name)) == "visit"

        await visit_through_gate(rt)
        assert rt.takeover_lease.phase is LeasePhase.ACTIVE
        assert terminal_control._backend_busy_reason(SimpleNamespace(lanlan_name=side.name)) == "visit"
    finally:
        rt.request_finalize("user_end")
        await visit_finish(rt, clock)
    assert registry.get_exclusive_lease(side.name) is None
    assert visit_route_state.get_visit_route_state(side.name) is None
    assert terminal_control._backend_busy_reason(SimpleNamespace(lanlan_name=side.name)) is None


@pytest.mark.asyncio
async def test_visit_start_rollback_releases_takeover_lease(tmp_path, monkeypatch):
    """When start_visit fails after activate_visit_route, the VISIT lease is rolled back immediately."""
    registry = get_takeover_lease_registry()
    visit_patch_admission(monkeypatch)
    clock, wall = FakeClock(1000.0), FakeClock(VISIT_NOW)
    side = visit_make_side(tmp_path, "host", clock=clock, wall=wall)
    monkeypatch.setattr(side.host, "precondition_failure", lambda **_kw: "busy_precondition")

    with pytest.raises(visit_rtm.VisitRefused):
        await visit_start_side(side, clock=clock, wall=wall)

    assert registry.get_exclusive_lease(side.name, kind=TakeoverKind.VISIT) is None
    assert visit_rtm.is_visit_route_locked(side.name) is False


@pytest.mark.asyncio
async def test_visit_runtime_ending_draining_keeps_terminal_control_visit_and_slot_until_teardown(
    tmp_path, monkeypatch
):
    """During PHASE_ENDING DRAINING, terminal_control stays 'visit' and slot survives while chat routes open."""
    registry = get_takeover_lease_registry()
    visit_patch_admission(monkeypatch)
    clock, wall = FakeClock(1000.0), FakeClock(VISIT_NOW)
    side = visit_make_side(tmp_path, "host", clock=clock, wall=wall)

    rt = await visit_start_side(side, clock=clock, wall=wall)
    lease = rt.takeover_lease
    assert lease is not None
    await visit_through_gate(rt)
    assert lease.phase is LeasePhase.ACTIVE

    in_ending = asyncio.Event()
    proceed_teardown = asyncio.Event()
    orig_finish_files = rt._finish_files

    async def _pausing_finish_files(reason: str):
        in_ending.set()
        await proceed_teardown.wait()
        return await orig_finish_files(reason)

    monkeypatch.setattr(rt, "_finish_files", _pausing_finish_files)
    rt.request_finalize("user_end")
    finish_task = asyncio.create_task(visit_finish(rt, clock))
    try:
        await asyncio.wait_for(in_ending.wait(), timeout=5.0)
        assert lease.phase is LeasePhase.DRAINING
        assert visit_route_state.get_visit_route_state(side.name) is rt.slot
        assert terminal_control._backend_busy_reason(SimpleNamespace(lanlan_name=side.name)) == "visit"
        assert proactive_chat_flow._external_route_active_for(side.name) is False
        assert websocket_router._has_active_external_route(side.name) is False
    finally:
        proceed_teardown.set()
        await finish_task

    assert lease.phase is LeasePhase.RELEASED
    assert rt.takeover_lease is None
    assert visit_route_state.get_visit_route_state(side.name) is None
    assert registry.get_exclusive_lease(side.name) is None
    assert terminal_control._backend_busy_reason(SimpleNamespace(lanlan_name=side.name)) is None


# ---------------------------------------------------------------------------
# terminal_control, websocket_router, proactive_chat_flow native queries
# ---------------------------------------------------------------------------


def test_terminal_control_backend_busy_reason_reads_explicit_leases_and_honors_patches(monkeypatch):
    """_backend_busy_reason reflects explicit leases with theater > game > visit precedence and honors patches."""
    registry = get_takeover_lease_registry()
    roster = SimpleNamespace(lanlan_name="Lan")

    assert terminal_control._backend_busy_reason(roster) is None

    visit_lease = registry.acquire("Lan", TakeoverKind.VISIT, owner_id="v1")
    assert terminal_control._backend_busy_reason(roster) == "visit"

    # Draining visit lease keeps terminal_control protected until teardown release(),
    # while proactive_chat_flow and websocket_router admit ordinary chat.
    assert visit_lease.enter_draining() is True
    assert terminal_control._backend_busy_reason(roster) == "visit"
    assert proactive_chat_flow._external_route_active_for("Lan") is False
    assert websocket_router._has_active_external_route("Lan") is False
    assert visit_lease.release() is True
    assert terminal_control._backend_busy_reason(roster) is None

    game_lease = registry.acquire("Lan", TakeoverKind.GAME, owner_id="g1")
    assert terminal_control._backend_busy_reason(roster) == "game"

    theater_lease = registry.acquire("Lan", TakeoverKind.THEATER, owner_id="t1", isolated=True)
    assert terminal_control._backend_busy_reason(roster) == "theater"

    theater_lease.release()
    assert terminal_control._backend_busy_reason(roster) == "game"
    game_lease.release()
    assert terminal_control._backend_busy_reason(roster) is None

    # Monkeypatching legacy helper remains honored.
    monkeypatch.setattr(game_route_state, "is_game_route_active", lambda name: name == "Lan")
    assert terminal_control._backend_busy_reason(roster) == "game"


@pytest.mark.asyncio
async def test_proactive_and_websocket_consult_explicit_leases_exclude_icebreaker_and_honor_patches(monkeypatch):
    """proactive_chat_flow and websocket_router read explicit leases, exclude ICEBREAKER, and honor patches."""
    registry = get_takeover_lease_registry()
    handle = AsyncMock(return_value=contracts.ProactiveChatResult(body={"delegated": True}))
    _wire_router_dependencies(monkeypatch, handle)

    # ICEBREAKER lease must NOT count as blocking external route for proactive or websocket.
    ice = registry.acquire("Yui", TakeoverKind.ICEBREAKER, owner_id="ice-1")
    try:
        assert proactive_chat_flow._external_route_active_for("Yui") is False
        assert websocket_router._has_active_external_route("Yui") is False
    finally:
        ice.release()

    # Explicit GAME lease blocks proactive chat; websocket theater exemption requires a registered input route.
    game_lease = registry.acquire("Yui", TakeoverKind.GAME, owner_id="g-pro")
    try:
        assert proactive_chat_flow._external_route_active_for("Yui") is True
        assert websocket_router._has_active_external_route("Yui") is False
        assert game_lease.enter_draining() is True
        assert proactive_chat_flow._external_route_active_for("Yui") is False
        assert websocket_router._has_active_external_route("Yui") is False
    finally:
        game_lease.release()

    # Explicit isolated THEATER lease blocks proactive chat and WebSocket ordinary voice start.
    theater_lease = registry.acquire("Yui", TakeoverKind.THEATER, owner_id="t-pro", isolated=True)
    lan_theater_lease = registry.acquire("Lan", TakeoverKind.THEATER, owner_id="t-ws", isolated=True)
    try:
        req = SimpleNamespace(json=AsyncMock(return_value={}))
        resp = await proactive_chat_flow.proactive_chat(req)
        body = json.loads(resp.body)
        assert body["reason_code"] == contracts.PROACTIVE_REASON_PASS_ROUTE_ACTIVE
        assert "theater" in body["message"]
        handle.assert_not_awaited()

        manager = _ProtocolManager()
        ws = _EventWebSocket([{"action": "start_session", "input_type": "audio"}])
        _install_protocol_endpoint(monkeypatch, manager=manager, websocket=ws)
        await websocket_router.websocket_endpoint(ws, "Lan")
        started_modes = [args for name, args in manager.calls if name == "start_session"]
        assert started_modes == []
        sent = [json.loads(payload) for payload in ws.sent_text]
        assert {"type": "session_failed", "input_mode": "audio"} in sent
        statuses = [json.loads(item["message"]) for item in sent if item.get("type") == "status"]
        assert statuses == [{"code": "THEATER_SESSION_ACTIVE", "details": {"reason": "theater_session_active"}}]
    finally:
        theater_lease.release()
        lan_theater_lease.release()

    # Module-level monkeypatch on is_theater_active remains honored.
    monkeypatch.setattr(proactive_chat_flow, "is_theater_active", lambda _name: True)
    assert proactive_chat_flow._is_theater_blocking("Yui") is True
    monkeypatch.setattr(websocket_router, "is_theater_active", lambda _name: True)
    assert websocket_router._is_theater_blocking("Yui") is True


@pytest.mark.asyncio
async def test_game_route_start_recovers_after_failed_exit_task_and_returns_business_refusal_if_still_failing(
    monkeypatch,
):
    """A failed previous _exit_task must not break subsequent /route/start with a stale exception."""
    registry = get_takeover_lease_registry()

    class _FlakyTakeoverManager:
        def __init__(self) -> None:
            self._token: object | None = None
            self.fail_release = True
            self.release_attempts = 0

        def acquire_takeover(self, owner: str, _dispatcher=None):
            assert self._token is None, "previous takeover still active"
            tok = (owner, object())
            self._token = tok
            return tok

        def release_takeover(self, token, *, force: bool = False) -> bool:
            self.release_attempts += 1
            if self.fail_release:
                raise RuntimeError("transient_release_boom")
            if self._token is token:
                self._token = None
                return True
            return False

        def takeover_owner(self):
            return self._token[0] if self._token is not None else None

        def set_takeover_callback_sink(self, _token, _sink) -> None:
            return None

    mgr = _FlakyTakeoverManager()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": mgr})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())
    gr_patch_all(monkeypatch, "_submit_game_archive_to_memory", AsyncMock(return_value={"ok": True}))
    gr_patch_all(monkeypatch, "_close_and_remove_session", AsyncMock(return_value=True))
    gr_patch_all(monkeypatch, "_cancel_route_game_speech_preloads", AsyncMock(return_value=None))
    gr_patch_all(monkeypatch, "_cancel_route_game_speech", AsyncMock(return_value=None))

    with reset_game_route_state():
        # Start game 1 cleanly.
        r1 = await gr_runtime.game_route_start(
            "drawing_guess", _FakeRequest({"lanlan_name": "Lan", "session_id": "g1"})
        )
        assert r1["ok"] is True
        old_state = gr_runtime._game_route_states[gr_runtime._route_state_key("Lan", "drawing_guess")]
        assert old_state.get(gr_runtime._TAKEOVER_TOKEN_KEY) is not None

        # Simulate exit task failing inside release_takeover(), leaving token + failed _exit_task.
        async def _failing_exit():
            gr_runtime._clear_route_activity_flags(old_state)
            gr_runtime._release_route_takeover(old_state, mgr)

        failed_task = asyncio.create_task(_failing_exit())
        old_state["_exit_task"] = failed_task
        with pytest.raises(RuntimeError, match="transient_release_boom"):
            await failed_task
        assert old_state.get(gr_runtime._TAKEOVER_TOKEN_KEY) is not None

        # 1. While release_takeover still fails, /route/start returns a clean business refusal instead of raising.
        r_refused = await gr_runtime.game_route_start(
            "drawing_guess", _FakeRequest({"lanlan_name": "Lan", "session_id": "g2"})
        )
        assert r_refused == {"ok": False, "reason": "previous_takeover_release_failed"}
        assert old_state.get(gr_runtime._TAKEOVER_TOKEN_KEY) is not None

        # 2. Once release_takeover recovers, /route/start retries release and starts the new game cleanly.
        mgr.fail_release = False
        r2 = await gr_runtime.game_route_start(
            "drawing_guess", _FakeRequest({"lanlan_name": "Lan", "session_id": "g3"})
        )
        assert r2["ok"] is True
        new_lease = registry.get_exclusive_lease("Lan", kind=TakeoverKind.GAME)
        assert new_lease is not None and new_lease.is_active
        new_state = gr_runtime._game_route_states[gr_runtime._route_state_key("Lan", "drawing_guess")]
        assert new_state["session_id"] == "g3"
        gr_runtime._release_route_takeover(new_state, mgr)


def test_numeric_theater_rename_clears_old_character_activity_before_window_release(tmp_path, monkeypatch):
    """Renaming a character while a theater window stays open leaves no lingering old-name signal after release."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _turn_payload(catgirl: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-rename",
                "session_id": session_id,
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": catgirl},
        }

    # Unrelated window claim must never be affected.
    claimed_mika = numeric_theater_router._record_theater_session_activity(
        _turn_payload("Mika", "sess-mika"), activity_claim_id="other-win"
    )
    assert claimed_mika is True

    # Window opens theater for Lan under claim C, then character is renamed Lan -> Yui and submits a turn.
    claimed_lan = numeric_theater_router._record_theater_session_activity(
        _turn_payload("Lan", "sess-ren"), activity_claim_id="win-ren"
    )
    assert claimed_lan is True
    assert registry.is_theater_active("Lan") is True

    # Even if rename happened without crud.py (direct store rebind), recording Yui for the same session clears Lan.
    claimed_yui = numeric_theater_router._record_theater_session_activity(
        _turn_payload("Yui", "sess-ren"), activity_claim_id="win-ren"
    )
    assert claimed_yui is True
    assert registry.is_theater_active("Lan") is False
    assert registry.is_theater_active("Yui") is True

    with client:
        rel = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-ren", "catgirl_name": "Yui"},
        )
        assert rel.status_code == 200
        assert registry.is_theater_active("Lan") is False
        assert registry.is_theater_active("Yui") is False
        assert registry.is_theater_active("Mika") is True


@pytest.mark.asyncio
async def test_websocket_theater_guard_blocks_text_and_pcm_during_reserved_visit_lease(monkeypatch):
    """A RESERVED visit lease that has not registered an external route must not bypass theater guards."""
    registry = get_takeover_lease_registry()
    theater_lease = registry.acquire("Lan", TakeoverKind.THEATER, owner_id="t-res", isolated=True)
    reserved_visit = registry.acquire(
        "Lan", TakeoverKind.VISIT, owner_id="v-res", phase=LeasePhase.RESERVED
    )
    try:
        assert websocket_router._has_active_external_route("Lan") is False

        manager = _ProtocolManager()
        ws = _EventWebSocket(
            [
                {"action": "stream_data", "input_type": "text", "data": "hello during theater"},
                {"action": "stream_data", "input_type": "audio", "data": [0, 1, 2]},
            ]
        )
        _install_protocol_endpoint(monkeypatch, manager=manager, websocket=ws)
        await websocket_router.websocket_endpoint(ws, "Lan")

        stream_calls = [args for name, args in manager.calls if name == "stream_data"]
        assert stream_calls == []
        sent = [json.loads(payload) for payload in ws.sent_text]
        statuses = [json.loads(item["message"]) for item in sent if item.get("type") == "status"]
        assert any(s.get("code") == "THEATER_SESSION_ACTIVE" for s in statuses)
    finally:
        reserved_visit.release()
        theater_lease.release()


@pytest.mark.asyncio
async def test_rename_catgirl_transaction_releases_theater_leases_only_after_commit(
    tmp_path: Path, monkeypatch
):
    """Rolled-back renames keep old_name's theater lease intact; committed renames release old_name without claim tombstoning."""
    from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
    from utils.config_manager import ConfigManager, ensure_catgirl_character_id

    registry = get_takeover_lease_registry()
    with (
        patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_path),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_path]),
        patch.object(ConfigManager, "get_legacy_app_root_candidates", return_value=[]),
        patch.object(ConfigManager, "_get_project_root", return_value=tmp_path),
    ):
        cm = ConfigManager("N.E.K.O")
    cm._get_standard_data_directory_candidates = lambda: [tmp_path]
    cm.get_legacy_app_root_candidates = lambda: []
    cm.project_memory_dir = tmp_path / "memory" / "store"
    bootstrap_local_cloudsave_environment(cm)

    characters = cm.load_characters()
    entry = {"昵称": "Lan"}
    ensure_catgirl_character_id(entry)
    characters.setdefault("猫娘", {})["Lan"] = entry
    characters["当前猫娘"] = "Lan"
    cm.save_characters(characters, bypass_write_fence=True)
    mem_dir = Path(cm.memory_dir) / "Lan"
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "recent.json").write_text("[]", encoding="utf-8")
    (mem_dir / "facts.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    monkeypatch.setattr(characters_crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(characters_crud, "get_init_one_catgirl", AsyncMock)
    monkeypatch.setattr(characters_crud, "get_remove_one_catgirl", AsyncMock)
    monkeypatch.setattr(characters_crud, "release_memory_server_character", AsyncMock(return_value=True))
    monkeypatch.setattr(characters_crud, "notify_memory_server_outbox_replay", AsyncMock(return_value=True))
    monkeypatch.setattr(characters_crud, "_visit_name_refusal", AsyncMock(return_value=None))
    monkeypatch.setattr(characters_crud, "get_session_manager", lambda: {})

    lan_lease = registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-active",
        session_scope=("story-r", "sess-r", 0),
        isolated=True,
    )
    peer_lease = registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-peer",
        session_scope=("story-p", "sess-p", 0),
        isolated=True,
    )

    # 1a. Rollback (notify_memory_server_reload=False) preserves Lan's active theater leases.
    monkeypatch.setattr(characters_crud, "notify_memory_server_reload", AsyncMock(return_value=False))
    failed_resp = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
    assert isinstance(failed_resp, JSONResponse)
    assert failed_resp.status_code == 500
    assert lan_lease.phase is LeasePhase.ACTIVE
    assert peer_lease.phase is LeasePhase.ACTIVE
    assert registry.is_theater_active("Lan") is True
    assert registry.is_theater_active("Yui") is False
    refreshed = registry.refresh_theater_lease(lan_lease, session_scope=("story-r", "sess-r", 1))
    assert refreshed is True
    assert registry.has_barrier("Lan") is False
    assert registry.has_barrier("Yui") is False

    # 1b. Rollback when finalize_character_recent_rename raises MUST still preserve Lan's theater leases.
    monkeypatch.setattr(characters_crud, "notify_memory_server_reload", AsyncMock(return_value=True))
    orig_finalize = characters_crud.finalize_character_recent_rename

    def _fail_finalize(_res):
        raise RuntimeError("finalize boom")

    monkeypatch.setattr(characters_crud, "finalize_character_recent_rename", _fail_finalize)
    finalize_failed = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
    assert isinstance(finalize_failed, JSONResponse)
    assert finalize_failed.status_code == 500
    assert lan_lease.phase is LeasePhase.ACTIVE
    assert peer_lease.phase is LeasePhase.ACTIVE
    assert registry.is_theater_active("Lan") is True
    assert registry.is_theater_active("Yui") is False
    assert ("Lan", "win-active") not in registry._theater_released_char_claims
    monkeypatch.setattr(characters_crud, "finalize_character_recent_rename", orig_finalize)

    # 1c. Rollback when notify_memory_server_outbox_replay raises MUST also preserve Lan's theater leases.
    monkeypatch.setattr(
        characters_crud,
        "notify_memory_server_outbox_replay",
        AsyncMock(side_effect=RuntimeError("outbox boom")),
    )
    outbox_failed = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
    assert isinstance(outbox_failed, JSONResponse)
    assert outbox_failed.status_code == 500
    assert lan_lease.phase is LeasePhase.ACTIVE
    assert peer_lease.phase is LeasePhase.ACTIVE
    assert registry.is_theater_active("Lan") is True
    assert registry.is_theater_active("Yui") is False
    monkeypatch.setattr(
        characters_crud, "notify_memory_server_outbox_replay", AsyncMock(return_value=True)
    )

    # 2. Committed rename Lan -> Yui retires Lan (fencing delayed Lan replays) and migrates both windows to Yui.
    ok_resp = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
    assert isinstance(ok_resp, dict)
    assert ok_resp["success"] is True
    assert lan_lease.phase is LeasePhase.RELEASED
    assert peer_lease.phase is LeasePhase.RELEASED
    assert registry.is_theater_active("Lan") is False
    assert registry.is_theater_active("Yui") is True
    assert registry.has_barrier("Lan") is False
    assert registry.has_barrier("Yui") is False

    with pytest.raises(TakeoverConflictError):
        registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-active", isolated=True)

    # Closing win-active on Yui keeps peer window win-peer active on Yui.
    yui_active = registry.acquire(
        "Yui",
        TakeoverKind.THEATER,
        owner_id="win-active",
        session_scope=("story-r", "sess-r", 1),
        isolated=True,
    )
    assert yui_active.phase is LeasePhase.ACTIVE
    closed_active = yui_active.release(scope="claim")
    assert closed_active is True
    assert registry.is_theater_active("Yui") is True
    assert registry.get_theater_lease("Yui", owner_id="win-peer") is not None

    # 3. Committed rename-back Yui -> Lan lifts Lan's rename tombstone and migrates win-peer back to Lan.
    back_resp = await characters_crud._rename_catgirl_serialized("Yui", "Lan")
    assert isinstance(back_resp, dict)
    assert back_resp["success"] is True
    assert registry.is_theater_active("Yui") is False
    assert registry.is_theater_active("Lan") is True
    lan_peer_back = registry.acquire(
        "Lan",
        TakeoverKind.THEATER,
        owner_id="win-peer",
        session_scope=("story-p", "sess-p", 1),
        isolated=True,
    )
    assert lan_peer_back.phase is LeasePhase.ACTIVE
    # Closed win-active remains fenced even after rename-back!
    with pytest.raises(TakeoverConflictError):
        registry.acquire("Lan", TakeoverKind.THEATER, owner_id="win-active", isolated=True)
    lan_peer_back.release(scope="claim")


@pytest.mark.asyncio
async def test_game_route_precheck_and_route_start_agree_during_icebreaker(monkeypatch):
    """is_route_slot_taken, _route_slot_owned_by_external, and /route/start all agree while ICEBREAKER is active."""
    manager = TakeoverManagerDouble()
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": manager})
    gr_patch_all(monkeypatch, "_push_game_window_state_change", AsyncMock())

    with reset_game_route_state():
        icebreaker_route_state.activate_icebreaker_route("Lan", "ice-game-1")
        try:
            assert external_route_registry.is_route_slot_taken("Lan", kind="game") is True
            assert gr_runtime._route_slot_owned_by_external("Lan", manager) is True
            started = await gr_runtime.game_route_start(
                "soccer",
                _FakeRequest({"lanlan_name": "Lan", "session_id": "soc-blocked"}),
            )
            assert started["ok"] is False
            assert started["reason"] == "route_owned_by_external"
        finally:
            icebreaker_route_state.finalize_icebreaker_route("Lan", "ice-game-1")

        assert external_route_registry.is_route_slot_taken("Lan", kind="game") is False
        assert gr_runtime._route_slot_owned_by_external("Lan", manager) is False
        allowed = await gr_runtime.game_route_start(
            "soccer",
            _FakeRequest({"lanlan_name": "Lan", "session_id": "soc-ok"}),
        )
        assert allowed["ok"] is True


@pytest.mark.asyncio
async def test_character_rename_and_delete_refusal_messages_match_blocking_kind(
    tmp_path: Path, monkeypatch
):
    """Rename and delete report accurate refusal wording for ICEBREAKER, CHARACTER_MUTATION, and GAME blockers."""
    from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
    from utils.config_manager import ConfigManager, ensure_catgirl_character_id

    registry = get_takeover_lease_registry()
    with (
        patch.object(ConfigManager, "_get_documents_directory", return_value=tmp_path),
        patch.object(ConfigManager, "_get_standard_data_directory_candidates", return_value=[tmp_path]),
        patch.object(ConfigManager, "get_legacy_app_root_candidates", return_value=[]),
        patch.object(ConfigManager, "_get_project_root", return_value=tmp_path),
    ):
        cm = ConfigManager("N.E.K.O")
    cm._get_standard_data_directory_candidates = lambda: [tmp_path]
    cm.get_legacy_app_root_candidates = lambda: []
    cm.project_memory_dir = tmp_path / "memory" / "store"
    bootstrap_local_cloudsave_environment(cm)

    characters = cm.load_characters()
    for name in ("Lan", "Mika"):
        entry = {"昵称": name}
        ensure_catgirl_character_id(entry)
        characters.setdefault("猫娘", {})[name] = entry
    characters["当前猫娘"] = "Mika"
    cm.save_characters(characters, bypass_write_fence=True)

    monkeypatch.setattr("utils.config_manager._config_manager", cm)
    monkeypatch.setattr(characters_crud, "get_config_manager", lambda: cm)
    monkeypatch.setattr(characters_crud, "get_session_manager", lambda: {})
    monkeypatch.setattr(characters_crud, "_visit_name_refusal", AsyncMock(return_value=None))

    # 1. Active ICEBREAKER: lifecycle guard returns True and both rename/delete cite onboarding, not visit/game.
    icebreaker_route_state.activate_icebreaker_route("Lan", "ice-crud-1")
    try:
        assert external_route_registry.is_character_lifecycle_locked("Lan") is True
        ren_ice = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
        del_ice = await characters_crud._delete_catgirl_by_name_serialized("Lan")
        assert isinstance(ren_ice, JSONResponse) and ren_ice.status_code == 400
        assert isinstance(del_ice, JSONResponse) and del_ice.status_code == 400
        ren_ice_body = json.loads(ren_ice.body)
        del_ice_body = json.loads(del_ice.body)
        assert ren_ice_body["error_code"] == "EXTERNAL_ROUTE_ACTIVE"
        assert del_ice_body["error_code"] == "EXTERNAL_ROUTE_ACTIVE"
        assert "新手引导" in ren_ice_body["error"] and "串门或小游戏" not in ren_ice_body["error"]
        assert "新手引导" in del_ice_body["error"] and "串门或小游戏" not in del_ice_body["error"]
    finally:
        icebreaker_route_state.finalize_icebreaker_route("Lan", "ice-crud-1")

    # 2. Active CHARACTER_MUTATION barrier on new_name (rename target) or name (delete): cites concurrent mutation.
    target_barrier = registry.acquire("Yui", TakeoverKind.CHARACTER_MUTATION, owner_id="other-op")
    try:
        ren_mut = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
        assert isinstance(ren_mut, JSONResponse) and ren_mut.status_code == 400
        ren_mut_body = json.loads(ren_mut.body)
        assert ren_mut_body["error_code"] == "EXTERNAL_ROUTE_ACTIVE"
        assert "其他变更操作" in ren_mut_body["error"]
    finally:
        target_barrier.release()

    del_barrier = registry.acquire("Lan", TakeoverKind.CHARACTER_MUTATION, owner_id="other-op")
    try:
        del_mut = await characters_crud._delete_catgirl_by_name_serialized("Lan")
        assert isinstance(del_mut, JSONResponse) and del_mut.status_code == 400
        del_mut_body = json.loads(del_mut.body)
        assert del_mut_body["error_code"] == "EXTERNAL_ROUTE_ACTIVE"
        assert "其他变更操作" in del_mut_body["error"]
    finally:
        del_barrier.release()

    # 3. Active GAME lease: continues to cite visit/game wording.
    game_lease = registry.acquire("Lan", TakeoverKind.GAME, owner_id="g-crud-1")
    try:
        ren_game = await characters_crud._rename_catgirl_serialized("Lan", "Yui")
        del_game = await characters_crud._delete_catgirl_by_name_serialized("Lan")
        assert isinstance(ren_game, JSONResponse) and ren_game.status_code == 400
        assert isinstance(del_game, JSONResponse) and del_game.status_code == 400
        ren_game_body = json.loads(ren_game.body)
        del_game_body = json.loads(del_game.body)
        assert "串门或小游戏" in ren_game_body["error"]
        assert "串门或小游戏" in del_game_body["error"]
    finally:
        game_lease.release()


def test_numeric_theater_revoked_handle_fencing_after_rename_and_multi_key_claim(
    tmp_path: Path, monkeypatch
):
    """A REVOKED tracked handle never kills a migrated newer generation after rename or bypasses fencing on multi-key claims."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-revoked-fence",
                "session_id": session_id,
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Probe B1: REVOKED gen1 on Lan, then Lan -> Yui migrates gen2 to gen2_yui;
        # stale release with old name Lan must NOT kill gen2_yui or tombstone win-gen.
        rec_b1 = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-b1"), activity_claim_id="win-gen-ren"
        )
        assert rec_b1 is True
        gen1 = numeric_theater_router._theater_activity_leases[("Lan", "win-gen-ren")]
        gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-gen-ren",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert gen1.phase is LeasePhase.REVOKED
        assert gen2.phase is LeasePhase.ACTIVE

        ren_count = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_count == 1
        gen2_yui = registry.get_theater_lease("Yui", owner_id="win-gen-ren")
        assert gen2_yui is not None and gen2_yui.phase is LeasePhase.ACTIVE
        assert registry.get_theater_lease("Lan", owner_id="win-gen-ren") is None
        assert numeric_theater_router._theater_activity_leases[("Lan", "win-gen-ren")] is gen1

        stale_after_ren = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen-ren", "catgirl_name": "Lan"},
        )
        assert stale_after_ren.status_code == 200
        assert stale_after_ren.json() == {"ok": True}
        assert gen2_yui.phase is LeasePhase.ACTIVE
        assert registry.is_theater_active("Yui") is True
        assert "win-gen-ren" not in registry._theater_released_claims
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-gen-ren")) is gen1

        # Intervening delayed response on retired Lan, repeat identical release, and claim-only release
        # must all preserve gen2_yui while keeping the REVOKED fence alive until gen2_yui ends.
        delayed_lan = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-b1-late"), activity_claim_id="win-gen-ren"
        )
        assert delayed_lan is False
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-gen-ren")) is gen1

        stale_after_ren_repeat = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen-ren", "catgirl_name": "Lan"},
        )
        assert stale_after_ren_repeat.status_code == 200
        assert gen2_yui.phase is LeasePhase.ACTIVE
        assert "win-gen-ren" not in registry._theater_released_claims

        stale_after_ren_claim_only = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-gen-ren"},
        )
        assert stale_after_ren_claim_only.status_code == 200
        assert gen2_yui.phase is LeasePhase.ACTIVE
        assert registry.is_theater_active("Yui") is True
        assert "win-gen-ren" not in registry._theater_released_claims

        gen2_yui.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "win-gen-ren") not in numeric_theater_router._theater_activity_leases

        # 2. Probe B2: Same claim has >1 tracked keys (Mika active + Lan REVOKED with live lan_gen2);
        # releasing stale Lan (repeatedly or claim-only) must still apply generational fencing.
        rec_mika = numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "s-b2-mika"), activity_claim_id="win-multi"
        )
        rec_lan = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-b2-lan"), activity_claim_id="win-multi"
        )
        assert rec_mika is True
        assert rec_lan is True
        mika_lease = numeric_theater_router._theater_activity_leases[("Mika", "win-multi")]
        lan_gen1 = numeric_theater_router._theater_activity_leases[("Lan", "win-multi")]
        lan_gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-multi",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert lan_gen1.phase is LeasePhase.REVOKED
        assert lan_gen2.phase is LeasePhase.ACTIVE
        assert mika_lease.phase is LeasePhase.ACTIVE

        stale_multi = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-multi", "catgirl_name": "Lan"},
        )
        assert stale_multi.status_code == 200
        assert stale_multi.json() == {"ok": True}
        assert lan_gen2.phase is LeasePhase.ACTIVE
        assert mika_lease.phase is LeasePhase.ACTIVE
        assert "win-multi" not in registry._theater_released_claims
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-multi")) is lan_gen1
        assert numeric_theater_router._theater_activity_leases.get(("Mika", "win-multi")) is mika_lease

        stale_multi_repeat = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-multi", "catgirl_name": "Lan"},
        )
        assert stale_multi_repeat.status_code == 200
        assert lan_gen2.phase is LeasePhase.ACTIVE
        assert mika_lease.phase is LeasePhase.ACTIVE

        # Claim-only close while Lan is fenced releases router-owned peer Mika (scope="character")
        # while preserving Lan's fenced higher-generation lease and avoiding a claim-wide tombstone.
        stale_multi_claim_only = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-multi"},
        )
        assert stale_multi_claim_only.status_code == 200
        assert lan_gen2.phase is LeasePhase.ACTIVE
        assert mika_lease.phase is LeasePhase.RELEASED
        assert ("Mika", "win-multi") not in numeric_theater_router._theater_activity_leases
        assert "win-multi" not in registry._theater_released_claims

        # Even if another secondary alias Sora expires, releasing Sora does not bypass Lan's active REVOKED fence.
        rec_sora = numeric_theater_router._record_theater_session_activity(
            _payload("Sora", "s-b2-sora"), activity_claim_id="win-multi"
        )
        assert rec_sora is True
        sora_lease = numeric_theater_router._theater_activity_leases[("Sora", "win-multi")]
        sora_lease.phase = LeasePhase.EXPIRED
        stale_expired_alias = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-multi", "catgirl_name": "Sora"},
        )
        assert stale_expired_alias.status_code == 200
        assert lan_gen2.phase is LeasePhase.ACTIVE
        assert "win-multi" not in registry._theater_released_claims
        assert ("Sora", "win-multi") not in numeric_theater_router._theater_activity_leases
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-multi")) is lan_gen1

        lan_gen2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "win-multi") not in numeric_theater_router._theater_activity_leases


def test_numeric_theater_legacy_release_after_rename_and_revoked_fencing(
    tmp_path: Path, monkeypatch
):
    """Unnamed legacy callers release untouched rename-migrated leases by old name while respecting refreshes and REVOKED fences."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": "story-legacy-ren",
                "session_id": session_id,
                "lifecycle_revision": 0,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Un-notified unnamed legacy client closing with old name immediately clears migrated target.
        rec_leg = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-leg-1"), activity_claim_id=""
        )
        assert rec_leg is True
        assert registry.is_theater_active("Lan") is True

        ren_leg = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_leg == 1
        assert registry.is_theater_active("Lan") is False
        assert registry.is_theater_active("Yui") is True

        rel_old_name = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Lan"},
        )
        assert rel_old_name.status_code == 200
        assert rel_old_name.json() == {"ok": True}
        assert registry.is_theater_active("Yui") is False
        assert ("Lan", "") not in numeric_theater_router._theater_activity_leases

        # 2. If target Yui already received a fresh turn under the new name, closing old Lan does NOT kill Yui.
        rec_leg2 = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-leg-2"), activity_claim_id=""
        )
        assert rec_leg2 is True
        ren_leg2 = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_leg2 == 1
        rec_yui_new = numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "s-leg-2"), activity_claim_id=""
        )
        assert rec_yui_new is True

        stale_old_close = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Lan"},
        )
        assert stale_old_close.status_code == 200
        assert registry.is_theater_active("Yui") is True

        # Clean up Yui before scenario 3.
        rel_yui = client.post("/api/theater-numeric/session/release", json={"catgirl_name": "Yui"})
        assert rel_yui.status_code == 200
        assert registry.is_theater_active("Yui") is False

        # 3. Superseded (REVOKED) unnamed legacy handle stays idempotently fenced across repeat releases after rename.
        rec_leg3 = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "s-leg-3"), activity_claim_id=""
        )
        assert rec_leg3 is True
        leg_gen1 = numeric_theater_router._theater_activity_leases[("Lan", "")]
        leg_gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="",
            allow_same_kind_supersede=True,
        )
        assert leg_gen1.phase is LeasePhase.REVOKED
        assert leg_gen2.phase is LeasePhase.ACTIVE

        ren_leg3 = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_leg3 == 1
        leg_gen2_yui = registry.get_theater_lease("Yui", owner_id="")
        assert leg_gen2_yui is not None and leg_gen2_yui.phase is LeasePhase.ACTIVE

        for _ in range(2):
            stale_leg_rel = client.post(
                "/api/theater-numeric/session/release",
                json={"catgirl_name": "Lan"},
            )
            assert stale_leg_rel.status_code == 200
            assert leg_gen2_yui.phase is LeasePhase.ACTIVE
            assert registry.is_theater_active("Yui") is True
            assert numeric_theater_router._theater_activity_leases.get(("Lan", "")) is leg_gen1

        leg_gen2_yui.release()
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "") not in numeric_theater_router._theater_activity_leases


def test_numeric_theater_revoked_fence_lineage_scoping_reacquire_and_multikey_isolation(
    tmp_path: Path, monkeypatch
):
    """REVOKED fences stay scoped to their character lineage, clear on router re-takeover, and survive multikey/alias edges."""
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, story_id: str, session_id: str, lifecycle: int = 0) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": story_id,
                "session_id": session_id,
                "lifecycle_revision": lifecycle,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Cross-character scoping: retired Lan REVOKED handle never blocks unrelated companion Mika -> Mika2.
        rec_lan_1c = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-1c", "s-lan-1c"), activity_claim_id="win-1c"
        )
        rec_mika_1c = numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-1c", "s-mika-1c"), activity_claim_id="win-1c"
        )
        assert rec_lan_1c is True
        assert rec_mika_1c is True
        lan_gen2_1c = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-1c",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        lan_gen2_rel = lan_gen2_1c.release(scope="character")
        assert lan_gen2_rel is True
        ren_mika = registry.release_character_theater_leases("Mika", renamed_to="Mika2")
        assert ren_mika == 1
        assert registry.is_theater_active("Mika2") is True

        close_mika = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Mika", "activity_claim_id": "win-1c"},
        )
        assert close_mika.status_code == 200
        assert registry.is_theater_active("Mika2") is False
        assert ("Lan", "win-1c") not in numeric_theater_router._theater_activity_leases

        # 2. Router re-acquiring on renamed target Yui immediately retires old Lan REVOKED ghost (claim-only & next-rename close).
        rec_1a = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-1a", "s-1a"), activity_claim_id="win-1a"
        )
        assert rec_1a is True
        registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-1a",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        ren_1a = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_1a == 1
        rec_1a_yui = numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "st-1a", "s-1a"), activity_claim_id="win-1a"
        )
        assert rec_1a_yui is True
        assert ("Lan", "win-1a") not in numeric_theater_router._theater_activity_leases

        close_1a_claim_only = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": "win-1a"},
        )
        assert close_1a_claim_only.status_code == 200
        assert registry.is_theater_active("Yui") is False

        # Subsequent rename Yui -> Zed after router takeover releases cleanly with old name Yui.
        rec_1b = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-1b", "s-1b"), activity_claim_id="win-1b"
        )
        assert rec_1b is True
        registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-1b",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        ren_1b_1 = registry.release_character_theater_leases("Lan", renamed_to="Yui")
        assert ren_1b_1 == 1
        rec_1b_yui = numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "st-1b", "s-1b"), activity_claim_id="win-1b"
        )
        assert rec_1b_yui is True
        assert ("Lan", "win-1b") not in numeric_theater_router._theater_activity_leases
        ren_1b_2 = registry.release_character_theater_leases("Yui", renamed_to="Zed")
        assert ren_1b_2 == 1
        close_1b = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Yui", "activity_claim_id": "win-1b"},
        )
        assert close_1b.status_code == 200
        assert registry.is_theater_active("Zed") is False

        # 3. Multi-key ACTIVE + REVOKED fence: releasing ACTIVE Mika narrows to scope="character" and preserves Lan's fence & gen2.
        rec_mk_mika = numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-mka", "s-mka"), activity_claim_id="win-mk"
        )
        rec_mk_lan = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-mkb", "s-mkb"), activity_claim_id="win-mk"
        )
        assert rec_mk_mika is True
        assert rec_mk_lan is True
        mk_mika_lease = numeric_theater_router._theater_activity_leases[("Mika", "win-mk")]
        mk_lan_gen1 = numeric_theater_router._theater_activity_leases[("Lan", "win-mk")]
        mk_lan_gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-mk",
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert mk_lan_gen1.phase is LeasePhase.REVOKED
        assert mk_mika_lease.phase is LeasePhase.ACTIVE

        rel_mk_mika = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Mika", "activity_claim_id": "win-mk"},
        )
        assert rel_mk_mika.status_code == 200
        assert mk_mika_lease.phase is LeasePhase.RELEASED
        assert ("Mika", "win-mk") not in numeric_theater_router._theater_activity_leases
        assert mk_lan_gen2.phase is LeasePhase.ACTIVE
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-mk")) is mk_lan_gen1
        assert "win-mk" not in registry._theater_released_claims

        mk_lan_gen2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "win-mk") not in numeric_theater_router._theater_activity_leases

        # 4. _release_renamed_session_aliases preserves active REVOKED fence when same-session alias is recorded on another name.
        rec_al_lan = numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-al", "s-al", lifecycle=1), activity_claim_id="win-al"
        )
        assert rec_al_lan is True
        al_lan_gen1 = numeric_theater_router._theater_activity_leases[("Lan", "win-al")]
        al_lan_gen2 = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id="win-al",
            session_scope=("st-al", "s-al", 1),
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert al_lan_gen1.phase is LeasePhase.REVOKED
        assert al_lan_gen2.phase is LeasePhase.ACTIVE

        rec_al_yui = numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "st-al", "s-al", lifecycle=1), activity_claim_id="win-al"
        )
        assert rec_al_yui is True
        assert al_lan_gen2.phase is LeasePhase.ACTIVE
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-al")) is al_lan_gen1

        stale_al_lan = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Lan", "activity_claim_id": "win-al"},
        )
        assert stale_al_lan.status_code == 200
        assert al_lan_gen2.phase is LeasePhase.ACTIVE
        assert numeric_theater_router._theater_activity_leases.get(("Lan", "win-al")) is al_lan_gen1

        al_lan_gen2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", "win-al") not in numeric_theater_router._theater_activity_leases


def test_numeric_theater_multi_char_fenced_claim_only_and_renamed_companion_release(
    tmp_path: Path, monkeypatch
):
    """Unified multi-character claim lineage: tombstone-decoupled fence, claim-only peer release, and renamed companion close."""
    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, story_id: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": story_id,
                "session_id": session_id,
                "lifecycle_revision": 1,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Tombstone-decoupled rename lineage (pc=4954151919):
        # Lan superseded -> renamed to Yui -> Yui refreshed past Lan tombstone expiry (t=702);
        # router close requests (old name, claim-only, new name) must all keep Yui protected.
        claim_long = "win-decoupled"
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-dec", "s-dec"), activity_claim_id=claim_long
            )
            is True
        )
        lan_gen1 = numeric_theater_router._theater_activity_leases[("Lan", claim_long)]
        lan_ext = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id=claim_long,
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert lan_gen1.phase is LeasePhase.REVOKED
        assert lan_ext.phase is LeasePhase.ACTIVE

        clock[0] = 101.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Yui") == 1
        yui_ext = registry.get_theater_lease("Yui", owner_id=claim_long)
        assert yui_ext is not None

        for tick in (200.0, 300.0, 400.0, 500.0, 600.0, 700.0):
            clock[0] = tick
            assert registry.refresh(yui_ext) is True

        clock[0] = 702.0
        registry.sweep_expired()
        assert ("Lan", claim_long) not in registry._theater_released_char_claims
        assert ("Lan", claim_long) in registry._theater_claim_lineages

        for rel_body in (
            {"catgirl_name": "Lan", "activity_claim_id": claim_long},
            {"activity_claim_id": claim_long},
            {"catgirl_name": "Yui", "activity_claim_id": claim_long},
        ):
            resp = client.post("/api/theater-numeric/session/release", json=rel_body)
            assert resp.status_code == 200
            assert yui_ext.phase is LeasePhase.ACTIVE
            assert claim_long not in registry._theater_released_claims

        yui_ext.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert ("Lan", claim_long) not in numeric_theater_router._theater_activity_leases

        # 2. Multi-character same claim with active fence (CodeRabbit R4 Arch):
        # claim-only close releases all router-owned peers (including renamed Sora -> Sora2)
        # while protecting fenced Lan.
        clock[0] = 800.0
        claim_arch = "win-arch"
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-a", "s-a-lan"), activity_claim_id=claim_arch
            )
            is True
        )
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Mika", "st-a", "s-a-mika"), activity_claim_id=claim_arch
            )
            is True
        )
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Sora", "st-a", "s-a-sora"), activity_claim_id=claim_arch
            )
            is True
        )
        arch_lan_gen1 = numeric_theater_router._theater_activity_leases[("Lan", claim_arch)]
        arch_mika = numeric_theater_router._theater_activity_leases[("Mika", claim_arch)]
        arch_sora_gen1 = numeric_theater_router._theater_activity_leases[("Sora", claim_arch)]
        arch_lan_ext = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id=claim_arch,
            isolated=True,
            allow_same_kind_supersede=True,
        )
        assert arch_lan_gen1.phase is LeasePhase.REVOKED

        # Rename companion Sora -> Sora2; unrelated _prune_dead_theater_leases must retain ("Sora", claim_arch).
        clock[0] = 805.0
        assert registry.release_character_theater_leases("Sora", renamed_to="Sora2") == 1
        arch_sora2 = registry.get_theater_lease("Sora2", owner_id=claim_arch)
        assert arch_sora2 is not None
        numeric_theater_router._prune_dead_theater_leases()
        assert numeric_theater_router._theater_activity_leases.get(("Sora", claim_arch)) is arch_sora_gen1

        resp_claim_only = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": claim_arch},
        )
        assert resp_claim_only.status_code == 200
        assert arch_mika.phase is LeasePhase.RELEASED
        assert arch_sora2.phase is LeasePhase.RELEASED
        assert registry.is_theater_active("Mika") is False
        assert registry.is_theater_active("Sora2") is False
        assert arch_lan_ext.phase is LeasePhase.ACTIVE
        assert claim_arch not in registry._theater_released_claims
        assert ("Mika", claim_arch) not in numeric_theater_router._theater_activity_leases
        assert ("Sora", claim_arch) not in numeric_theater_router._theater_activity_leases
        assert numeric_theater_router._theater_activity_leases.get(("Lan", claim_arch)) is arch_lan_gen1
        arch_lan_ext.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 3. Closing a renamed companion by old name (or new name) while peer Lan is fenced
        # follows lineage to release Mika3 without touching Lan, AND fences externally superseded Hana2.
        clock[0] = 900.0
        claim_ren = "win-ren-peer"
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-r", "s-r-lan"), activity_claim_id=claim_ren
            )
            is True
        )
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Mika", "st-r", "s-r-mika"), activity_claim_id=claim_ren
            )
            is True
        )
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Nana", "st-r", "s-r-nana"), activity_claim_id=claim_ren
            )
            is True
        )
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Hana", "st-r", "s-r-hana"), activity_claim_id=claim_ren
            )
            is True
        )
        ren_lan_ext = registry.acquire(
            "Lan",
            TakeoverKind.THEATER,
            owner_id=claim_ren,
            isolated=True,
            allow_same_kind_supersede=True,
        )

        # Mika -> Mika2 -> Mika3 (router-owned), Nana -> Nana2 (router-owned), Hana -> Hana2 (externally superseded).
        clock[0] = 905.0
        registry.release_character_theater_leases("Mika", renamed_to="Mika2")
        registry.release_character_theater_leases("Mika2", renamed_to="Mika3")
        registry.release_character_theater_leases("Nana", renamed_to="Nana2")
        registry.release_character_theater_leases("Hana", renamed_to="Hana2")
        mika3_lease = registry.get_theater_lease("Mika3", owner_id=claim_ren)
        nana2_lease = registry.get_theater_lease("Nana2", owner_id=claim_ren)
        assert mika3_lease is not None and nana2_lease is not None
        hana2_ext = registry.acquire(
            "Hana2",
            TakeoverKind.THEATER,
            owner_id=claim_ren,
            isolated=True,
            allow_same_kind_supersede=True,
        )

        # Old-name close on Mika releases Mika3 only; Lan, Nana2, and Hana2 remain ACTIVE.
        resp_old = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Mika", "activity_claim_id": claim_ren},
        )
        assert resp_old.status_code == 200
        assert mika3_lease.phase is LeasePhase.RELEASED
        assert ("Mika", claim_ren) not in numeric_theater_router._theater_activity_leases
        assert ren_lan_ext.phase is LeasePhase.ACTIVE
        assert nana2_lease.phase is LeasePhase.ACTIVE
        assert hana2_ext.phase is LeasePhase.ACTIVE

        # Post-rename-name close on Nana2 releases Nana2 only; Lan and Hana2 remain ACTIVE.
        resp_new = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Nana2", "activity_claim_id": claim_ren},
        )
        assert resp_new.status_code == 200
        assert nana2_lease.phase is LeasePhase.RELEASED
        assert ("Nana", claim_ren) not in numeric_theater_router._theater_activity_leases
        assert ren_lan_ext.phase is LeasePhase.ACTIVE
        assert hana2_ext.phase is LeasePhase.ACTIVE

        # Old-name close on Hana must NOT kill externally superseded Hana2 or Lan.
        resp_fenced_hana = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Hana", "activity_claim_id": claim_ren},
        )
        assert resp_fenced_hana.status_code == 200
        assert hana2_ext.phase is LeasePhase.ACTIVE
        assert ren_lan_ext.phase is LeasePhase.ACTIVE
        assert claim_ren not in registry._theater_released_claims

        # Post-observed rename under peer fence: when router already observes Rin2
        # after Rin -> Rin2 (pruning ("Rin", claim_ren) and indexing ("Rin2", claim_ren)),
        # an un-notified tab closing with old name "Rin" resolves Rin -> Rin2 and
        # releases Rin2 without disturbing fenced Lan or Hana2.
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Rin", "st-r", "s-r-rin"), activity_claim_id=claim_ren
            )
            is True
        )
        clock[0] = 910.0
        registry.release_character_theater_leases("Rin", renamed_to="Rin2")
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Rin2", "st-r", "s-r-rin"), activity_claim_id=claim_ren
            )
            is True
        )
        assert ("Rin", claim_ren) not in numeric_theater_router._theater_activity_leases
        rin2_lease = numeric_theater_router._theater_activity_leases[("Rin2", claim_ren)]
        assert rin2_lease.phase is LeasePhase.ACTIVE
        resp_old_after_obs = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Rin", "activity_claim_id": claim_ren},
        )
        assert resp_old_after_obs.status_code == 200
        assert rin2_lease.phase is LeasePhase.RELEASED
        assert ("Rin2", claim_ren) not in numeric_theater_router._theater_activity_leases
        assert ren_lan_ext.phase is LeasePhase.ACTIVE
        assert hana2_ext.phase is LeasePhase.ACTIVE

        ren_lan_ext.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert not [k for k in numeric_theater_router._theater_activity_leases if k[1] == claim_ren]


def test_numeric_theater_name_reuse_multi_target_and_reacquire_fencing_regression(
    tmp_path: Path, monkeypatch
):
    """End-to-end HTTP regressions for same-claim name reuse, multi-target lineage expansion, and rename-back reacquire."""
    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, story_id: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": story_id,
                "session_id": session_id,
                "lifecycle_revision": 1,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. P1-1a (post-rename external takeover + same-claim name reuse, both unobserved and observed):
        # Lan -> Lan2 (ext_lan2), Mika -> Lan -> claim-only close releases Mika-as-Lan and protects ext_lan2.
        c_post = "win-r2-post"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2a", "s-lan"), activity_claim_id=c_post
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-r2a", "s-mika"), activity_claim_id=c_post
        )
        clock[0] = 101.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        ext_lan2 = registry.acquire(
            "Lan2", TakeoverKind.THEATER, owner_id=c_post, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 102.0
        assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1
        m_mika_at_lan = registry.get_theater_lease("Lan", owner_id=c_post)
        assert m_mika_at_lan is not None

        # Router observes Mika's new name "Lan", overwriting ("Lan", c_post) while archiving Lan's fence handle!
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2a", "s-mika"), activity_claim_id=c_post
        )
        reused_lan_lease = numeric_theater_router._theater_activity_leases[("Lan", c_post)]
        assert reused_lan_lease.phase is LeasePhase.ACTIVE
        assert c_post in numeric_theater_router._fenced_theater_handles

        resp_claim_only_post = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_post},
        )
        assert resp_claim_only_post.status_code == 200
        assert reused_lan_lease.phase is LeasePhase.RELEASED
        assert ext_lan2.phase is LeasePhase.ACTIVE
        assert c_post not in registry._theater_released_claims

        # Repeat claim-only release must remain fenced against ext_lan2.
        resp_repeat_post = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_post},
        )
        assert resp_repeat_post.status_code == 200
        assert ext_lan2.phase is LeasePhase.ACTIVE
        ext_lan2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert c_post not in numeric_theater_router._fenced_theater_handles

        # 2. P1-1b (pre-rename external takeover + same-claim name reuse):
        # ext_lan revokes Lan -> Lan -> Lan2 (m_ext_lan2), Mika -> Lan -> claim-only close protects m_ext_lan2.
        clock[0] = 200.0
        c_pre = "win-r2-pre"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2b", "s-lan"), activity_claim_id=c_pre
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-r2b", "s-mika"), activity_claim_id=c_pre
        )
        registry.acquire(
            "Lan", TakeoverKind.THEATER, owner_id=c_pre, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 201.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        m_ext_lan2 = registry.get_theater_lease("Lan2", owner_id=c_pre)
        assert m_ext_lan2 is not None
        clock[0] = 202.0
        assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1
        m_mika_pre = registry.get_theater_lease("Lan", owner_id=c_pre)
        assert m_mika_pre is not None

        resp_pre_1 = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_pre},
        )
        assert resp_pre_1.status_code == 200
        assert m_mika_pre.phase is LeasePhase.RELEASED
        assert m_ext_lan2.phase is LeasePhase.ACTIVE
        assert c_pre not in registry._theater_released_claims

        # Second claim-only release after Mika-at-Lan is gone must still keep m_ext_lan2 fenced.
        resp_pre_2 = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_pre},
        )
        assert resp_pre_2.status_code == 200
        assert m_ext_lan2.phase is LeasePhase.ACTIVE
        m_ext_lan2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 3. Multi-target named release under peer fence (@adv-python-2):
        # Lan -> Lan2 (fenced ext_lan2), Mika -> Lan -> Lan3 (router-owned, observed on Lan3).
        # Closing with retired name "Lan" must expand ALL targets ("Lan2", "Lan3"), release Lan3,
        # and leave fenced ext_lan2 on Lan2 untouched.
        clock[0] = 300.0
        c_multi = "win-r2-multi"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2c", "s-lan"), activity_claim_id=c_multi
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-r2c", "s-mika"), activity_claim_id=c_multi
        )
        clock[0] = 301.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        ext_multi_lan2 = registry.acquire(
            "Lan2", TakeoverKind.THEATER, owner_id=c_multi, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 302.0
        assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1
        clock[0] = 303.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan3") == 1
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan3", "st-r2c", "s-mika"), activity_claim_id=c_multi
        )
        lan3_lease = numeric_theater_router._theater_activity_leases[("Lan3", c_multi)]
        assert lan3_lease.phase is LeasePhase.ACTIVE
        assert registry.resolve_theater_rename_targets("Lan", owner_id=c_multi) == ("Lan2", "Lan3")

        resp_named_multi = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Lan", "activity_claim_id": c_multi},
        )
        assert resp_named_multi.status_code == 200
        assert lan3_lease.phase is LeasePhase.RELEASED
        assert ("Lan3", c_multi) not in numeric_theater_router._theater_activity_leases
        assert ext_multi_lan2.phase is LeasePhase.ACTIVE
        assert c_multi not in registry._theater_released_claims
        ext_multi_lan2.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 4. P1-2 single-character rename-back + reacquire cycle:
        # L1(Lan) -> Lan2 -> ext_lan2 -> Lan2 -> Lan -> router records L2(Lan) -> Lan -> Lan3 -> ext_lan3.
        # Claim-only HTTP close MUST protect ext_lan3!
        clock[0] = 400.0
        c_cycle = "win-r2-cycle"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2d", "s-lan"), activity_claim_id=c_cycle
        )
        clock[0] = 401.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        registry.acquire(
            "Lan2", TakeoverKind.THEATER, owner_id=c_cycle, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 402.0
        assert registry.release_character_theater_leases("Lan2", renamed_to="Lan") == 1
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r2d", "s-lan"), activity_claim_id=c_cycle
        )
        clock[0] = 403.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan3") == 1
        ext_cycle_lan3 = registry.acquire(
            "Lan3", TakeoverKind.THEATER, owner_id=c_cycle, isolated=True, allow_same_kind_supersede=True
        )

        resp_cycle_close = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_cycle},
        )
        assert resp_cycle_close.status_code == 200
        assert ext_cycle_lan3.phase is LeasePhase.ACTIVE
        assert c_cycle not in registry._theater_released_claims
        ext_cycle_lan3.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()
        assert not [k for k in numeric_theater_router._theater_activity_leases if k[1] == c_cycle]
        assert c_cycle not in numeric_theater_router._fenced_theater_handles


def test_numeric_theater_retains_live_migrated_handle_across_delayed_replay_reuse_and_alias_cleanup(
    tmp_path: Path, monkeypatch
):
    """Router must retain RELEASED handles owning live migrated successors across delayed replays, name-reuse overwrites, and alias cleanup."""
    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    registry = get_takeover_lease_registry()
    client = numeric_client(tmp_path, monkeypatch)

    def _payload(catgirl: str, story_id: str, session_id: str) -> dict:
        return {
            "ok": True,
            "session": {
                "status": "active",
                "story_package_id": story_id,
                "session_id": session_id,
                "lifecycle_revision": 1,
            },
            "participants": {"catgirl_name": catgirl},
        }

    with client:
        # 1. Path 1C (single character, delayed old-name replay before external takeover):
        # Delayed "Lan" response after Lan -> Lan2 must NOT drop L1; later ext_lan2 stays fenced.
        c_delay = "win-r3-delay"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r3c", "s-lan"), activity_claim_id=c_delay
        )
        l1_delay = numeric_theater_router._theater_activity_leases[("Lan", c_delay)]
        clock[0] = 101.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1

        # In-flight delayed response carrying old name "Lan" fails against tombstone, yet L1 stays tracked.
        clock[0] = 102.0
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-r3c", "s-lan"), activity_claim_id=c_delay
            )
            is False
        )
        assert numeric_theater_router._theater_activity_leases.get(("Lan", c_delay)) is l1_delay

        # External actor takes over Lan2 afterwards -> both named and claim-only releases stay fenced.
        ext_delay = registry.acquire(
            "Lan2", TakeoverKind.THEATER, owner_id=c_delay, isolated=True, allow_same_kind_supersede=True
        )
        for rel_body in (
            {"catgirl_name": "Lan", "activity_claim_id": c_delay},
            {"activity_claim_id": c_delay},
        ):
            resp = client.post("/api/theater-numeric/session/release", json=rel_body)
            assert resp.status_code == 200
            assert ext_delay.phase is LeasePhase.ACTIVE
            assert c_delay not in registry._theater_released_claims
        ext_delay.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 2. Delayed replay with fenced peer Sora must NOT orphan router-owned Lan2.
        clock[0] = 150.0
        c_orphan = "win-r3-orphan"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r3o", "s-lan"), activity_claim_id=c_orphan
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Sora", "st-r3o", "s-sora"), activity_claim_id=c_orphan
        )
        ext_sora = registry.acquire(
            "Sora", TakeoverKind.THEATER, owner_id=c_orphan, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 151.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        assert (
            numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-r3o", "s-lan"), activity_claim_id=c_orphan
            )
            is False
        )
        resp_lan2 = client.post(
            "/api/theater-numeric/session/release",
            json={"catgirl_name": "Lan2", "activity_claim_id": c_orphan},
        )
        assert resp_lan2.status_code == 200
        assert registry.is_theater_active("Lan2") is False
        assert ext_sora.phase is LeasePhase.ACTIVE
        ext_sora.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 3. Path 1A (same-claim name reuse observed BEFORE external takeover on Lan2):
        # Router archives L1 (owning live M_lan2) when Mika's new name "Lan" overwrites ("Lan", c);
        # subsequent external takeover on Lan2 MUST fence both claim-only and named "Lan" releases.
        for mode_idx, release_payload_fn in enumerate(
            (
                lambda cid: {"activity_claim_id": cid},
                lambda cid: {"catgirl_name": "Lan", "activity_claim_id": cid},
            )
        ):
            clock[0] = 200.0 + mode_idx * 20.0
            c_reuse = f"win-r3-reuse-{mode_idx}"
            assert numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-r3a", "s-lan"), activity_claim_id=c_reuse
            )
            assert numeric_theater_router._record_theater_session_activity(
                _payload("Mika", "st-r3a", "s-mika"), activity_claim_id=c_reuse
            )
            clock[0] += 1.0
            assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
            clock[0] += 1.0
            assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1

            # Router observes Mika's new name "Lan" BEFORE any external takeover on Lan2!
            assert numeric_theater_router._record_theater_session_activity(
                _payload("Lan", "st-r3a", "s-mika"), activity_claim_id=c_reuse
            )
            mika_new = numeric_theater_router._theater_activity_leases[("Lan", c_reuse)]
            assert c_reuse in numeric_theater_router._fenced_theater_handles

            # External actor now takes over Lan2.
            ext_later = registry.acquire(
                "Lan2",
                TakeoverKind.THEATER,
                owner_id=c_reuse,
                isolated=True,
                allow_same_kind_supersede=True,
            )
            resp = client.post(
                "/api/theater-numeric/session/release",
                json=release_payload_fn(c_reuse),
            )
            assert resp.status_code == 200
            assert mika_new.phase is LeasePhase.RELEASED
            assert ext_later.phase is LeasePhase.ACTIVE
            assert c_reuse not in registry._theater_released_claims
            ext_later.release(scope="claim")
            numeric_theater_router._prune_dead_theater_leases()
            assert c_reuse not in numeric_theater_router._fenced_theater_handles

        # 4. Path 1B (same-claim name reuse + peer Yui fenced -> archived router-owned M_lan2 MUST be released, not orphaned):
        clock[0] = 300.0
        c_arch_peer = "win-r3-arch-peer"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r3b", "s-lan"), activity_claim_id=c_arch_peer
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-r3b", "s-mika"), activity_claim_id=c_arch_peer
        )
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Yui", "st-r3b", "s-yui"), activity_claim_id=c_arch_peer
        )
        ext_yui = registry.acquire(
            "Yui", TakeoverKind.THEATER, owner_id=c_arch_peer, isolated=True, allow_same_kind_supersede=True
        )
        clock[0] = 301.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        m_lan2 = registry.get_theater_lease("Lan2", owner_id=c_arch_peer)
        assert m_lan2 is not None
        clock[0] = 302.0
        assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r3b", "s-mika"), activity_claim_id=c_arch_peer
        )
        mika_as_lan = numeric_theater_router._theater_activity_leases[("Lan", c_arch_peer)]
        assert c_arch_peer in numeric_theater_router._fenced_theater_handles

        resp_claim = client.post(
            "/api/theater-numeric/session/release",
            json={"activity_claim_id": c_arch_peer},
        )
        assert resp_claim.status_code == 200
        assert mika_as_lan.phase is LeasePhase.RELEASED
        assert m_lan2.phase is LeasePhase.RELEASED
        assert ext_yui.phase is LeasePhase.ACTIVE
        assert c_arch_peer not in registry._theater_released_claims
        assert c_arch_peer not in numeric_theater_router._fenced_theater_handles
        ext_yui.release(scope="claim")
        numeric_theater_router._prune_dead_theater_leases()

        # 5. _release_renamed_session_aliases must NOT pop ("Lan", c) when its handle owns live migrated Lan2 (session s2)
        # while another character carrying session s1 briefly reused "Lan".
        clock[0] = 400.0
        c_alias = "win-r3-alias"
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Lan", "st-r3d", "s-2"), activity_claim_id=c_alias
        )
        l_alias_lan = numeric_theater_router._theater_activity_leases[("Lan", c_alias)]
        clock[0] = 401.0
        assert registry.release_character_theater_leases("Lan", renamed_to="Lan2") == 1
        # Another character carrying s-1 acquires on "Lan" (reused name) after tombstone lift via rename.
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Mika", "st-r3d", "s-1"), activity_claim_id=c_alias
        )
        clock[0] = 402.0
        assert registry.release_character_theater_leases("Mika", renamed_to="Lan") == 1
        # Now "Other" reports s-1 under the same claim, triggering _release_renamed_session_aliases.
        assert numeric_theater_router._record_theater_session_activity(
            _payload("Other", "st-r3d", "s-1"), activity_claim_id=c_alias
        )
        assert numeric_theater_router._theater_activity_leases.get(("Lan", c_alias)) is l_alias_lan
        assert registry.is_theater_active("Lan2") is True
        registry.release_theater_claim("", activity_claim_id=c_alias, scope="claim", include_isolated=True)
        numeric_theater_router._prune_dead_theater_leases()
