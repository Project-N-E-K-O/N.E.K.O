"""Concurrency / race-condition tests for ``main_routers/game_router``.

These cover the audit findings B1, B2, B3, B5, B6, B8 (B4 is a defensive
guard verified in ``test_game_context_organizer.py``; B7 was landed in
PR #1125), plus three PR #1127 follow-up tests:

- ``test_route_start_serializes_supersede_across_game_types_for_same_lanlan``
  guards CodeRabbit's per-lanlan supersede-lock finding.
- ``test_game_session_create_lock_evicted_with_session`` guards codex's
  ``_game_session_create_locks`` memory-leak finding.
- ``test_character_switch_finalize_blocks_concurrent_route_start_for_same_lanlan``
  guards codex's ``finalize_game_routes_for_character`` snapshot-without-
  supersede-lock finding (race lets a concurrent ``/route/start`` activate
  a NEW route AFTER the snapshot and escape character-switch cleanup).
"""
from __future__ import annotations

import asyncio
import gc
import weakref

import pytest

from main_routers import game_router
from main_routers.game_router import archive as gr_archive
from main_routers.game_router import char_info as gr_char_info
from main_routers.game_router import pregame as gr_pregame
from main_routers.game_router import runtime as gr_runtime
from utils import game_route_state as grs

from .game_route_test_helpers import (
    gr_patch_all as _gr_patch_all,
    reset_game_route_state,
)


def test_route_lock_registries_release_idle_historical_keys() -> None:
    route_key = grs._route_state_key("LockGcLan", "example-lock-gc")
    route_lock = grs._get_route_lock(*route_key)
    supersede_lock = grs._get_supersede_lock("LockGcLan")
    route_ref = weakref.ref(route_lock)
    supersede_ref = weakref.ref(supersede_lock)

    assert grs._get_route_lock(*route_key) is route_lock
    assert grs._get_supersede_lock("LockGcLan") is supersede_lock

    del route_lock
    del supersede_lock
    gc.collect()

    assert route_ref() is None
    assert supersede_ref() is None
    assert route_key not in grs._route_state_locks
    assert "LockGcLan" not in grs._route_supersede_locks


class _FakeOmniSession:
    """Stand-in for ``OmniOfflineClient`` that records lifecycle calls."""

    def __init__(self, *, name: str = "fake"):
        self.name = name
        self.connect_calls = 0
        self.close_calls = 0
        self.stream_calls = 0
        self._closed = False

    async def connect(self, *, instructions: str = ""):
        self.connect_calls += 1

    async def close(self):
        self.close_calls += 1
        self._closed = True

    async def stream_text(self, text: str):
        if self._closed:
            raise RuntimeError("stream_text on closed session")
        self.stream_calls += 1

    async def update_session(self, config):
        pass


def _activate_route(character: str, game_type: str, session_id: str) -> dict:
    state = {
        "game_route_active": True,
        "game_type": game_type,
        "session_id": session_id,
        "lanlan_name": character,
        "created_at": gr_runtime.time.time(),
        "last_heartbeat_at": gr_runtime.time.time(),
        "last_activity": gr_runtime.time.time(),
        "heartbeat_enabled": True,
        "pending_outputs": [],
        "game_dialog_log": [],
        "_external_voice_seen_request_ids": None,
    }
    gr_runtime._game_route_states[grs._route_state_key(character, game_type)] = state
    return state


def _stub_archive_calls(monkeypatch):
    """Replace heavy archive helpers with no-ops so finalize tests focus
    on the close_game_session decision rather than the AI archive flow.
    """
    async def _no_op(*_args, **_kwargs):
        return None

    async def _ok_submit(_archive):
        return {"status": "ok"}

    _gr_patch_all(monkeypatch, "_settle_game_context_organizer_before_archive", _no_op,
    )
    _gr_patch_all(monkeypatch, "_cancel_game_context_organizer_before_disabled_archive", _no_op,
    )
    _gr_patch_all(monkeypatch, "_submit_game_archive_to_memory", _ok_submit,
    )
    _gr_patch_all(monkeypatch, "get_session_manager", lambda: {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b5_finalize_or_merges_close_session_request(monkeypatch):
    """B5: two finalize callers with conflicting close_game_session args
    must produce exactly one close, and the True caller wins via OR-merge.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b5")
        fake_session = _FakeOmniSession(name="b5")
        key = gr_runtime._game_session_key("Lan", "soccer", "match_b5")
        gr_runtime._game_sessions[key] = {
            "session": fake_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }

        # Caller A: close_game_session=False; Caller B: True.
        results = await asyncio.wait_for(
            asyncio.gather(
                gr_runtime._finalize_game_route_state(
                    state, reason="A_no_close", close_game_session=False,
                ),
                gr_runtime._finalize_game_route_state(
                    state, reason="B_close", close_game_session=True,
                ),
            ),
            timeout=5.0,
        )

        # Both callers see the same finalized result (the shared task).
        assert results[0]["game_session_closed"] is True
        assert results[1]["game_session_closed"] is True

        # The session was closed exactly once and removed from the cache.
        assert fake_session.close_calls == 1
        assert key not in gr_runtime._game_sessions


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b5_finalize_late_close_request_after_inner_done(monkeypatch):
    """codex P2 follow-up (PR #1127): a ``close_game_session=True`` caller
    arriving AFTER the inner finalize already passed its close-site check
    must still close the session.

    Pre-fix race: Caller A spawns inner with ``close=False``; inner reads
    ``_exit_close_session_request=False`` at the close site and returns
    without closing. Caller B then arrives with ``close=True``; the
    dispatcher ORs the flag but only awaits the cached (done) task and
    returns its no-close result. Session leaks until heartbeat sweep.

    Post-fix: dispatcher re-checks the OR-merge flag against the cached
    result on the existing-task path and performs the close itself.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b5_late")
        fake_session = _FakeOmniSession(name="b5_late")
        key = gr_runtime._game_session_key("Lan", "soccer", "match_b5_late")
        gr_runtime._game_sessions[key] = {
            "session": fake_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }

        # Caller A: close=False. Run to completion BEFORE B arrives so the
        # inner task has fully passed its close-site check and returned.
        result_a = await asyncio.wait_for(
            gr_runtime._finalize_game_route_state(
                state, reason="A_no_close", close_game_session=False,
            ),
            timeout=5.0,
        )
        assert result_a["game_session_closed"] is False
        assert fake_session.close_calls == 0
        assert key in gr_runtime._game_sessions

        # Caller B arrives late with close=True. The cached task is already
        # done; dispatcher must still honor B's close request.
        result_b = await asyncio.wait_for(
            gr_runtime._finalize_game_route_state(
                state, reason="B_late_close", close_game_session=True,
            ),
            timeout=5.0,
        )
        assert result_b["game_session_closed"] is True
        assert fake_session.close_calls == 1
        assert key not in gr_runtime._game_sessions


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b5_finalize_late_close_request_during_inner_archive(monkeypatch):
    """codex P2 follow-up (PR #1127): late ``close=True`` caller variant
    where the inner is parked on archive submission when B arrives.

    This exercises a finer-grained race: even if scheduling lets the inner
    resume past its close-site check before observing B's flag set
    (because B has not actually been scheduled yet at the resume point),
    the dispatcher recheck on B's existing-task path still performs the
    close. ``_close_and_remove_session`` is idempotent, so concurrent
    close paths between inner and dispatcher cannot double-close.
    """
    _stub_archive_calls(monkeypatch)
    barrier = asyncio.Event()
    archive_started = asyncio.Event()

    async def _blocked_submit(_archive):
        archive_started.set()
        await barrier.wait()
        return {"status": "ok"}

    _gr_patch_all(monkeypatch, "_submit_game_archive_to_memory", _blocked_submit)

    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b5_mid")
        # Force the inner to actually enter ``_submit_game_archive_to_memory``
        # so the barrier in ``_blocked_submit`` becomes a real park point.
        # Without these flags ``_game_archive_memory_skip_reason`` returns
        # "game_not_started" / "game_memory_archive_disabled" and
        # the submit call is bypassed entirely.
        state["game_started"] = True
        state["game_started_at"] = gr_runtime.time.time() - 30
        state["soccer_game_memory_enabled"] = True
        state["soccer_game_memory_archive_enabled"] = True
        fake_session = _FakeOmniSession(name="b5_mid")
        key = gr_runtime._game_session_key("Lan", "soccer", "match_b5_mid")
        gr_runtime._game_sessions[key] = {
            "session": fake_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }

        # Caller A spawns inner with close=False; inner parks on the barrier
        # at archive submission, BEFORE reaching the close-site check.
        task_a = asyncio.create_task(
            gr_runtime._finalize_game_route_state(
                state, reason="A_no_close", close_game_session=False,
            )
        )
        # Pin the timing: wait until the inner has actually entered
        # ``_blocked_submit`` and is parked on ``barrier``. Explicit event
        # sync — robust against future reordering of ``state["archive"]``
        # assignment around the archive submit call.
        await asyncio.wait_for(archive_started.wait(), timeout=5.0)

        # Caller B: close=True. Dispatcher ORs the flag and awaits the
        # in-flight task.
        task_b = asyncio.create_task(
            gr_runtime._finalize_game_route_state(
                state, reason="B_close", close_game_session=True,
            )
        )
        await asyncio.sleep(0)

        # Release the barrier so inner reaches its close-site check with
        # the OR-merged flag set to True.
        barrier.set()
        result_a, result_b = await asyncio.wait_for(
            asyncio.gather(task_a, task_b), timeout=5.0,
        )

        assert result_a["game_session_closed"] is True
        assert result_b["game_session_closed"] is True
        # Exactly one close, despite the dispatcher recheck path being
        # eligible to fire.
        assert fake_session.close_calls == 1
        assert key not in gr_runtime._game_sessions


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b1_chat_short_circuits_when_route_exit_started(monkeypatch):
    """B1/B2: ``_run_game_chat`` must short-circuit if the route flipped to
    ``_exit_flow_started`` before the call lands. Otherwise it would issue
    a ``stream_text`` against a session that finalize is about to close.

    CodeRabbit Minor follow-up (PR #1127): pin the assertion to the
    session-creation path. A pure return-value check would still pass if
    the implementation regressed to "first build a session, then notice
    the route is inactive, then return ``skipped``" — leaking the freshly
    built ``OmniOfflineClient``. Monkeypatch ``_get_or_create_session`` to
    raise on call AND assert ``_game_sessions`` / ``_game_session_create_locks``
    were never touched, so any future regression that takes the slow path
    fails this test loudly.
    """
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b1")
        state["_exit_flow_started"] = True

        async def _explode(*_args, **_kwargs):
            raise AssertionError(
                "B1/B2 short-circuit must trip BEFORE _get_or_create_session; "
                "the route is inactive and creating a session would leak."
            )

        _gr_patch_all(monkeypatch, "_get_or_create_session", _explode)

        # Snapshot cache state to verify nothing was inserted.
        sessions_snapshot = dict(gr_runtime._game_sessions)
        create_locks_snapshot = dict(gr_runtime._game_session_create_locks)

        result = await gr_runtime._run_game_chat(
            "soccer", "match_b1", {"kind": "free-ball", "lanlan_name": "Lan"},
        )
        assert result.get("skipped") == "route_inactive"
        assert result.get("line") == ""

        # Cache invariants: no new entries materialized via the slow path.
        assert gr_runtime._game_sessions == sessions_snapshot
        assert gr_runtime._game_session_create_locks == create_locks_snapshot


@pytest.mark.unit
def test_b2_append_dialog_drops_after_exit_started():
    """B2: late writes after finalize starts must not mutate state."""
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b2")
        state["_exit_flow_started"] = True
        before_log_len = len(state["game_dialog_log"])
        before_outputs_len = len(state["pending_outputs"])

        gr_runtime._append_game_dialog(state, {"type": "user", "text": "late"})
        gr_runtime._append_game_output(state, {"type": "game_event"})

        assert len(state["game_dialog_log"]) == before_log_len
        assert len(state["pending_outputs"]) == before_outputs_len


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b3_external_transcript_short_circuits_when_route_exiting():
    """B3: dispatcher path must bail out cleanly if the route flipped to
    exiting between the active-check and the transcript-route call.
    """
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_b3")
        state["_exit_flow_started"] = True

        handled = await gr_runtime._route_external_transcript_to_game(
            "Lan", state, "hello",
            source="external_voice_route",
            mode="voice",
            kind="user-voice",
            request_id="req-b3",
        )
        # Returns True (handled) so caller doesn't double-route through
        # ordinary chat — the route was active at the dispatcher gate.
        assert handled is True
        # No game_dialog_log mutation, no game_chat call, no
        # pending_outputs.
        assert state["game_dialog_log"] == []
        assert state["pending_outputs"] == []


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b6_session_create_lock_serializes_concurrent_misses(monkeypatch):
    """B6: two concurrent ``_get_or_create_session`` calls for the same key
    must produce exactly one ``OmniOfflineClient`` + one ``connect`` call,
    and exactly one entry in ``_game_sessions``.
    """
    with reset_game_route_state():
        # Drop any leftover create lock for this key from a prior run.
        key = gr_runtime._game_session_key("Lan", "soccer", "match_b6")
        gr_runtime._game_session_create_locks.pop(key, None)

        construct_count = {"n": 0}
        connect_count = {"n": 0}

        class _StubOmni:
            def __init__(self, **kwargs):
                construct_count["n"] += 1
                self._closed = False

            async def connect(self, *, instructions: str = ""):
                # Yield to let the peer reach the cache-recheck under lock.
                await asyncio.sleep(0)
                connect_count["n"] += 1

            async def close(self):
                self._closed = True

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        results = await asyncio.wait_for(
            asyncio.gather(
                gr_runtime._get_or_create_session("soccer", "match_b6", "Lan"),
                gr_runtime._get_or_create_session("soccer", "match_b6", "Lan"),
            ),
            timeout=5.0,
        )

        assert construct_count["n"] == 1
        assert connect_count["n"] == 1
        # Both calls return the same entry (cache hit on the second).
        assert results[0] is results[1]
        # Cache contains exactly one entry for this key.
        assert key in gr_runtime._game_sessions


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b8_finalize_routes_for_character_closes_old_routes(monkeypatch):
    """B8: switching characters must finalize all active routes for the
    outgoing character, releasing the SessionManager takeover and
    closing the LLM session.

    CodeRabbit Minor follow-up (PR #1127): seed at least TWO active
    routes for the same ``lanlan_name`` (different ``game_type``) and
    assert ``n == 2``. With a single route, an implementation that only
    closes the first match — leaving sibling routes for the same
    character alive after a character switch — would still pass. Two
    routes guards against that regression directly.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state_soccer = _activate_route("Lan", "soccer", "match_b8")
        state_chess = _activate_route("Lan", "chess", "match_b8_chess")
        fake_session_soccer = _FakeOmniSession(name="b8_soccer")
        fake_session_chess = _FakeOmniSession(name="b8_chess")
        soccer_key = gr_runtime._game_session_key("Lan", "soccer", "match_b8")
        chess_key = gr_runtime._game_session_key("Lan", "chess", "match_b8_chess")
        for key, fake in (
            (soccer_key, fake_session_soccer),
            (chess_key, fake_session_chess),
        ):
            gr_runtime._game_sessions[key] = {
                "session": fake,
                "reply_chunks": [],
                "lanlan_name": "Lan",
                "character_prompt": "",
                "source": {},
                "last_activity": 0,
                "lock": asyncio.Lock(),
                "instructions": "",
            }

        n = await gr_runtime.finalize_game_routes_for_character("Lan")

        assert n == 2
        # Both routes for ``Lan`` are now inactive and their sessions closed.
        for state in (state_soccer, state_chess):
            assert state.get("_exit_flow_started") is True
            assert state.get("game_route_active") is False
        assert fake_session_soccer.close_calls == 1
        assert fake_session_chess.close_calls == 1
        # Calling again is a no-op (both routes already inactive).
        n_again = await gr_runtime.finalize_game_routes_for_character("Lan")
        assert n_again == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_bypass_runs_chat_after_finalize(monkeypatch):
    """codex P1 follow-up (PR #1127 thread r3182095129): postgame text
    generation runs AFTER ``_finalize_game_route_state`` flips the route
    to inactive, on purpose. The B1/B2 short-circuits in ``_run_game_chat``
    must therefore be bypass-able for this designed teardown step,
    otherwise non-Realtime sessions silently lose the postgame bubble.

    With ``allow_postgame=True`` the route-active gates are skipped and a
    fresh chat call lands successfully. The test pins the contract:
    given an inactive route state, the chat returns a non-empty line and
    no ``skipped`` marker.
    """
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_postgame_bypass")
        # Mark the route as already finalized — this is exactly the
        # state postgame observes when ``_complete_game_end_from_payload``
        # runs ``_deliver_game_postgame`` after finalize.
        state["_exit_flow_started"] = True
        state["game_route_active"] = False

        captured_callback = {"fn": None}

        class _StubOmni:
            def __init__(self, **kwargs):
                captured_callback["fn"] = kwargs.get("on_text_delta")
                self._closed = False

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                self._closed = True

            async def stream_text(self, text: str):
                cb = captured_callback["fn"]
                if cb is not None:
                    await cb("postgame line", True)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        # Without allow_postgame: short-circuits to ``route_inactive``.
        baseline = await gr_runtime._run_game_chat(
            "soccer",
            "match_postgame_bypass",
            {"kind": "postgame", "lanlan_name": "Lan"},
        )
        assert baseline.get("skipped") == "route_inactive"
        assert baseline.get("line") == ""

        # With allow_postgame=True: bypass trips, chat runs to completion.
        result = await gr_runtime._run_game_chat(
            "soccer",
            "match_postgame_bypass",
            {"kind": "postgame", "lanlan_name": "Lan"},
            allow_postgame=True,
        )
        assert result.get("skipped") is None, result
        assert result.get("line") == "postgame line"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_text_bubble_closes_session_after_finalize(monkeypatch):
    """codex P1 follow-up (PR #1127 thread r3182095129): the postgame
    bypass must NOT leak the freshly-built ``OmniOfflineClient``.

    ``_deliver_postgame_text_bubble`` runs after finalize has already
    evicted the prior session. The bypass lets us build a NEW one to
    generate the postgame line; nothing else in the lifecycle would
    close it (which is exactly why the original B1/B2 guards existed),
    so the bubble itself owns cleanup. Regressing the cleanup means
    long-running processes accumulate one open ``OmniOfflineClient``
    per finished game over uptime.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_postgame_leak")
        # Simulate post-finalize state — the prior session is already
        # gone (finalize closed it before postgame ran).
        state["_exit_flow_started"] = True
        state["game_route_active"] = False

        captured_callback = {"fn": None}
        constructed = []

        class _StubOmni:
            def __init__(self, **kwargs):
                captured_callback["fn"] = kwargs.get("on_text_delta")
                self.closed = False
                constructed.append(self)

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                self.closed = True

            async def stream_text(self, text: str):
                cb = captured_callback["fn"]
                if cb is not None:
                    await cb("postgame bubble line", True)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        # Minimal stub SessionManager mirroring the prepare/finish/feed_tts
        # contract that ``_deliver_postgame_text_bubble`` calls.
        class _StubManager:
            is_active = False
            session = None
            current_speech_id = "speech-postgame"
            state = None

            def __init__(self):
                self.delivered = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                self.delivered = line
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        mgr = _StubManager()
        archive = {
            "lanlan_name": "Lan",
            "summary": "",
            "last_full_dialogues": [],
            "last_state": {},
            "finalScore": {},
            "preGameContext": {},
        }
        options = {"enabled": True, "max_chars": 60, "include_last_dialogues": 0}

        # Sanity: cache is empty before postgame runs.
        key = gr_runtime._game_session_key("Lan", "soccer", "match_postgame_leak")
        assert key not in gr_runtime._game_sessions

        result = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_postgame_leak", mgr, archive, options,
        )

        # Bubble committed: postgame line was generated AND finished.
        assert result.get("ok") is True, result
        assert result.get("action") == "chat", result
        assert result.get("line") == "postgame bubble line"
        assert mgr.delivered == "postgame bubble line"

        # Lifecycle invariant: exactly one client built, and it was
        # closed + evicted from ``_game_sessions`` after the bubble.
        assert len(constructed) == 1
        assert constructed[0].closed is True
        assert key not in gr_runtime._game_sessions
        assert key not in gr_runtime._game_session_create_locks


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_text_bubble_identity_gates_close(monkeypatch):
    """codex P1 / CR Major (PR #1127 r3182247827 / r3182218166): postgame
    cleanup must close ONLY the entry it built, never the cache slot
    blindly. After ``_complete_game_end_from_payload`` releases
    ``end_route_lock``, a fresh ``/route/start`` for the same
    ``(character, game_type, session_id)`` can replace the cache entry
    before postgame's ``finally`` runs. A key-based close would tear
    down the new route's freshly-built ``OmniOfflineClient``.

    Invariant: between ``_run_game_chat(..., allow_postgame=True)``
    returning and the bubble's ``finally`` firing, swap the cache slot
    with a peer-owned entry. The peer's session must remain intact and
    cached after the bubble completes.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_postgame_replace")
        state["_exit_flow_started"] = True
        state["game_route_active"] = False

        captured_callback = {"fn": None}
        constructed: list = []

        class _StubOmni:
            def __init__(self, **kwargs):
                captured_callback["fn"] = kwargs.get("on_text_delta")
                self.closed = False
                constructed.append(self)

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                self.closed = True

            async def stream_text(self, text: str):
                cb = captured_callback["fn"]
                if cb is not None:
                    await cb("postgame bubble line", True)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        peer_session = _FakeOmniSession(name="peer_after_finalize")
        peer_entry = {
            "session": peer_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }
        peer_lock = asyncio.Lock()
        key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_postgame_replace",
        )

        # Hook ``finish_proactive_delivery`` — it runs AFTER chat finishes
        # but BEFORE the bubble's finally — to simulate a racing
        # ``/route/start`` whose first ``/game_chat`` built a fresh entry
        # and replaced postgame's cache slot.
        class _StubManager:
            is_active = False
            session = None
            current_speech_id = "speech-postgame"
            state = None

            def __init__(self):
                self.delivered = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                # Simulate the race: a peer ``/route/start`` activated
                # for the same key and its first ``/game_chat`` built a
                # fresh entry, replacing postgame's cache slot.
                gr_runtime._game_sessions[key] = peer_entry
                gr_runtime._game_session_create_locks[key] = peer_lock
                self.delivered = line
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        mgr = _StubManager()
        archive = {
            "lanlan_name": "Lan",
            "summary": "",
            "last_full_dialogues": [],
            "last_state": {},
            "finalScore": {},
            "preGameContext": {},
        }
        options = {"enabled": True, "max_chars": 60, "include_last_dialogues": 0}

        result = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_postgame_replace", mgr, archive, options,
        )

        assert result.get("ok") is True, result
        assert result.get("action") == "chat", result
        assert result.get("line") == "postgame bubble line"

        # Postgame built exactly one ``OmniOfflineClient`` and closed it.
        assert len(constructed) == 1
        assert constructed[0].closed is True

        # CRITICAL: the peer's entry survived. The bubble must not have
        # touched the cache slot once identity diverged from its own
        # entry, and must NOT have closed the peer's session.
        assert peer_session.close_calls == 0, (
            "postgame finally closed the peer route's session — "
            "key-based close regressed"
        )
        assert gr_runtime._game_sessions.get(key) is peer_entry, (
            "postgame finally evicted the peer route's cache entry — "
            "key-based eviction regressed"
        )
        assert gr_runtime._game_session_create_locks.get(key) is peer_lock, (
            "postgame finally evicted the peer route's create lock — "
            "key-based eviction regressed"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_session_isolated_from_concurrent_route_start_reuse(monkeypatch):
    """codex P1 follow-up (PR #1127 r3182591852): postgame's freshly-built
    session must live at a private cache key so a racing ``/route/start``
    reusing the user-facing ``(character, game_type, session_id)`` cannot land
    on the same ``_game_sessions`` slot.

    Pre-fix race window:
    1. ``_complete_game_end_from_payload`` finalizes route → closes
       original session, releases ``end_route_lock`` and supersede lock.
    2. ``_run_game_chat(allow_postgame=True)`` builds entry_pg, registers
       it under the user-facing key.
    3. Postgame's text generation parks at ``finish_proactive_delivery``.
    4. A new ``/route/start`` for the same key activates and its first
       ``/game_chat`` calls ``_get_or_create_session`` — finds entry_pg
       STILL CACHED, returns it (cache reuse).
    5. Postgame's ``finally`` runs. Identity check
       ``cache[key] is entry_pg`` STILL passes (peer reused, didn't
       replace) → finally closes ``entry_pg['session']`` — actively in
       use by the new route → new route's first turn dies on closed WS.

    Post-fix: postgame builds its session at ``::postgame::<uuid>``-
    suffixed cache key. The new route's ``_get_or_create_session`` for
    the user-facing key never sees postgame's slot, builds its own
    fresh entry. Postgame's ``finally`` evicts only its private slot.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_postgame_reuse")
        state["_exit_flow_started"] = True
        state["game_route_active"] = False

        captured_callback = {"fn": None}
        constructed: list[_FakeOmniSession] = []

        class _TrackingOmni:
            def __init__(self, **kwargs):
                captured_callback["fn"] = kwargs.get("on_text_delta")
                self.fake = _FakeOmniSession(name=f"omni_{len(constructed)}")
                constructed.append(self.fake)

            async def connect(self, *, instructions: str = ""):
                await self.fake.connect()

            async def close(self):
                await self.fake.close()

            async def stream_text(self, text: str):
                await self.fake.stream_text(text)
                cb = captured_callback["fn"]
                if cb is not None:
                    await cb("postgame bubble line", True)

            async def update_session(self, config):
                await self.fake.update_session(config)

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _TrackingOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        # Hook ``finish_proactive_delivery`` — runs AFTER chat finishes
        # but BEFORE the bubble's finally — to simulate a racing peer
        # ``/route/start`` whose first ``/game_chat`` calls
        # ``_get_or_create_session`` for the SAME user-facing key. Any
        # cached entry it finds there is what postgame's finally will
        # later close. Pre-fix: postgame's entry IS at that key →
        # peer reuses postgame's session → finally closes peer's
        # active session.
        peer_entry_holder: dict = {"entry": None}

        class _StubManager:
            is_active = False
            session = None
            current_speech_id = "speech-postgame"
            state = None

            def __init__(self):
                self.delivered = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                # Simulate the racing peer: it activated a fresh route
                # for the same user-facing key after postgame's bypass
                # registered. Its first ``/game_chat`` resolves through
                # ``_get_or_create_session(..., session_id=user-facing)``.
                peer_entry_holder["entry"] = await gr_runtime._get_or_create_session(
                    "soccer", "match_postgame_reuse", "Lan",
                )
                self.delivered = line
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        mgr = _StubManager()
        archive = {
            "lanlan_name": "Lan",
            "summary": "",
            "last_full_dialogues": [],
            "last_state": {},
            "finalScore": {},
            "preGameContext": {},
        }
        options = {"enabled": True, "max_chars": 60, "include_last_dialogues": 0}

        user_facing_key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_postgame_reuse",
        )

        result = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_postgame_reuse", mgr, archive, options,
        )

        assert result.get("ok") is True, result
        assert result.get("action") == "chat", result

        # Two distinct ``OmniOfflineClient`` instances were built —
        # postgame's at the private key, peer's at the user-facing key.
        # Pre-fix: only ONE instance built (peer reused postgame's).
        assert len(constructed) == 2, (
            f"Expected postgame and peer to build separate sessions, "
            f"but {len(constructed)} OmniOfflineClient(s) were constructed — "
            f"peer's _get_or_create_session reused postgame's cache slot."
        )

        peer_entry = peer_entry_holder["entry"]
        assert peer_entry is not None
        peer_session = peer_entry.get("session")
        assert peer_session is not None

        # CRITICAL: the peer's session is still alive. Pre-fix, postgame's
        # finally would close it (close_calls == 1) because the cache
        # identity check still pointed at the same entry the peer was
        # handed back from cache reuse.
        assert peer_session.fake.close_calls == 0, (
            "postgame finally closed the peer route's session — "
            "cache reuse race regressed"
        )

        # Peer's entry remains cached at the user-facing key.
        assert gr_runtime._game_sessions.get(user_facing_key) is peer_entry, (
            "peer route's cache entry was evicted by postgame's finally"
        )

        # Postgame's private cache slot (whatever it was) has been
        # cleaned up. Inspecting cache: only the peer entry should remain
        # under any key matching this game_type/lanlan.
        leaked = [
            k for k, v in gr_runtime._game_sessions.items()
            if v is not peer_entry
            and gr_runtime._POSTGAME_SESSION_MARKER in k
        ]
        assert leaked == [], (
            f"postgame entry leaked at private key(s): {leaked}"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_b1_supersede_then_chat_does_not_revive_closed_route(monkeypatch):
    """B1: after a ``/route/start`` supersede finalizes a prior route,
    a stale chat for that prior route must not silently re-create an
    ``OmniOfflineClient`` for the now-inactive route slot.
    """
    with reset_game_route_state():
        # Activate state for old session, then mark it as if route_start
        # superseded it.
        state = _activate_route("Lan", "soccer", "match_old")
        state["_exit_flow_started"] = True
        state["game_route_active"] = False

        construct_count = {"n": 0}

        class _StubOmni:
            def __init__(self, **kwargs):
                construct_count["n"] += 1

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        result = await gr_runtime._run_game_chat(
            "soccer", "match_old", {"kind": "free-ball", "lanlan_name": "Lan"},
        )

        # Pre-create short-circuit must trip before any client is built.
        assert construct_count["n"] == 0
        assert result.get("skipped") == "route_inactive"


class _FakeRouteStartRequest:
    """Minimal stand-in for ``fastapi.Request`` exposing ``json()`` and CSRF headers."""

    def __init__(self, payload):
        from types import SimpleNamespace
        from starlette.datastructures import Headers
        from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

        self._payload = payload
        self.method = "POST"
        self.base_url = "http://testserver/"
        self.url = SimpleNamespace(path="/api/game/test/route/start")
        self.headers = Headers({
            "content-type": "application/json",
            "origin": "http://testserver",
            "x-csrf-token": AUTOSTART_CSRF_TOKEN,
        })

    async def json(self):
        return self._payload


@pytest.mark.unit
@pytest.mark.asyncio
async def test_route_start_serializes_supersede_across_game_types_for_same_lanlan(monkeypatch):
    """CodeRabbit follow-up: two concurrent /route/start calls for the same
    ``lanlan_name`` but DIFFERENT ``game_type`` must be serialized so only
    one active route remains for that character.

    Without the per-lanlan supersede lock, each call holds a different
    per-(character, game_type) lock, both supersede scans miss the other's
    pending activation, and both call ``_activate_game_route(...)`` —
    leaving two active routes for the same character.
    """
    _stub_archive_calls(monkeypatch)

    async def _fake_pregame(**_kwargs):
        return (
            gr_pregame._default_soccer_pregame_context(initial_difficulty="lv2"),
            "fallback",
            "",
        )

    _gr_patch_all(monkeypatch, "_build_soccer_pregame_context", _fake_pregame)

    with reset_game_route_state():
        # Drop any leftover supersede / route locks so this test starts fresh.
        from utils import game_route_state as grs_mod
        grs_mod._route_supersede_locks.pop("Lan", None)
        grs_mod._route_state_locks.pop(grs_mod._route_state_key("Lan", "soccer"), None)
        grs_mod._route_state_locks.pop(grs_mod._route_state_key("Lan", "chess"), None)

        results = await asyncio.wait_for(
            asyncio.gather(
                gr_runtime.game_route_start(
                    "soccer",
                    _FakeRouteStartRequest({
                        "lanlan_name": "Lan",
                        "session_id": "soccer_match",
                    }),
                ),
                gr_runtime.game_route_start(
                    "chess",
                    _FakeRouteStartRequest({
                        "lanlan_name": "Lan",
                        "session_id": "chess_match",
                    }),
                ),
            ),
            timeout=5.0,
        )

        assert all(r.get("ok") for r in results), results

        # Exactly one active route survives for ``Lan``. The second
        # /route/start to acquire the supersede lock finalized the first.
        active_for_lan = [
            (key, state)
            for key, state in gr_runtime._game_route_states.items()
            if key[0] == "Lan" and state.get("game_route_active")
        ]
        assert len(active_for_lan) == 1, active_for_lan


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_game_route_start_waits_for_old_route_slot_lock(monkeypatch):
    """A cross-game supersede must wait for work already inside the old slot.

    The character-level supersede lock serializes lifecycle owners, but normal
    route publication only owns its per-game slot lock.  Finalizing without
    that old lock lets a publication complete after the new route activates.
    """
    _stub_archive_calls(monkeypatch)

    async def _fake_pregame(**_kwargs):
        return (
            gr_pregame._default_soccer_pregame_context(initial_difficulty="lv2"),
            "fallback",
            "",
        )

    _gr_patch_all(monkeypatch, "_build_soccer_pregame_context", _fake_pregame)

    with reset_game_route_state():
        old_state = _activate_route("Lan", "chess", "chess_old")
        old_lock = gr_runtime._get_route_lock("Lan", "chess")
        await old_lock.acquire()
        start_task = asyncio.create_task(
            gr_runtime.game_route_start(
                "soccer",
                _FakeRouteStartRequest({
                    "lanlan_name": "Lan",
                    "session_id": "soccer_new",
                }),
            )
        )
        try:
            try:
                for _ in range(50):
                    await asyncio.sleep(0.01)
                    if old_lock._waiters:  # type: ignore[attr-defined]
                        break
                assert old_lock._waiters, (  # type: ignore[attr-defined]
                    "cross-game start did not wait for the old route slot lock"
                )
                assert not start_task.done(), (
                    "new route activated before old-slot publication could settle"
                )
            finally:
                old_lock.release()

            result = await asyncio.wait_for(start_task, timeout=5.0)
            assert result.get("ok") is True
            assert old_state.get("game_route_active") is False
            assert gr_runtime._get_active_game_route_state("Lan", "soccer") is not None
        finally:
            if not start_task.done():
                start_task.cancel()
                await asyncio.gather(start_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_slow_pregame_start_cannot_publish_after_new_generation_takes_over(monkeypatch):
    _stub_archive_calls(monkeypatch)
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    external_states = []

    async def _fake_pregame(*, session_id, **_kwargs):
        if session_id == "match-A":
            first_started.set()
            await release_first.wait()
        return (
            gr_pregame._default_soccer_pregame_context(initial_difficulty="lv2"),
            "fallback",
            "",
        )

    async def _capture_external(_character_name, _message, *, expected_state=None):
        external_states.append(expected_state)
        return True

    from main_logic.core.takeover import TakeoverMixin

    class _ActiveAudioManager(TakeoverMixin):
        is_active = True
        input_mode = "audio"
        session = object()

    _gr_patch_all(monkeypatch, "get_session_manager", lambda: {"Lan": _ActiveAudioManager()})
    _gr_patch_all(monkeypatch, "_build_soccer_pregame_context", _fake_pregame)
    _gr_patch_all(monkeypatch, "route_external_stream_message", _capture_external)

    with reset_game_route_state():
        first_task = asyncio.create_task(gr_runtime.game_route_start(
            "soccer",
            _FakeRouteStartRequest({
                "lanlan_name": "Lan",
                "session_id": "match-A",
                "sdk_route_instance_id": "route-A",
            }),
        ))
        await asyncio.wait_for(first_started.wait(), timeout=1)
        first_state = gr_runtime._get_active_game_route_state("Lan", "soccer")

        second = await asyncio.wait_for(gr_runtime.game_route_start(
            "soccer",
            _FakeRouteStartRequest({
                "lanlan_name": "Lan",
                "session_id": "match-B",
                "sdk_route_instance_id": "route-B",
            }),
        ), timeout=2)
        second_state = gr_runtime._get_active_game_route_state("Lan", "soccer")
        release_first.set()
        first = await asyncio.wait_for(first_task, timeout=2)

        assert second["ok"] is True
        assert first == {
            "ok": True,
            "reason": "superseded",
            "state": {"game_route_active": False},
        }
        assert first_state is not second_state
        assert first_state["game_route_active"] is False
        assert second_state["game_route_active"] is True
        assert second_state["_sdk_route_instance_id"] == "route-B"
        assert first_state not in external_states


@pytest.mark.unit
@pytest.mark.asyncio
async def test_game_session_create_lock_evicted_with_session():
    """codex P2 follow-up: ``_game_session_create_locks`` must drop its
    per-key entry when the session is closed via ``_close_and_remove_session``.

    Otherwise the dict accumulates one ``asyncio.Lock`` per ever-seen
    session_id over uptime — a memory leak in long-running processes.
    """
    with reset_game_route_state():
        key = gr_runtime._game_session_key("Lan", "soccer", "match_evict")
        # Drop any leftover from prior runs.
        gr_runtime._game_session_create_locks.pop(key, None)

        # Lazily create the lock as ``_get_or_create_session`` would.
        create_lock = gr_runtime._get_session_create_lock(key)
        assert key in gr_runtime._game_session_create_locks
        assert create_lock is gr_runtime._game_session_create_locks[key]

        # Register a session with a per-entry lock so close() goes through
        # the locked branch (mirrors the production cache shape).
        class _Closer:
            def __init__(self):
                self.closed = False

            async def close(self):
                self.closed = True

        session = _Closer()
        gr_runtime._game_sessions[key] = {
            "session": session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }

        closed = await gr_runtime._close_and_remove_session(
            "soccer", "match_evict", "Lan",
        )

        assert closed is True
        assert key not in gr_runtime._game_sessions
        # The create lock for this evicted session must also be gone.
        assert key not in gr_runtime._game_session_create_locks
        assert session.closed is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_or_create_session_canonical_key_mismatch_leaves_no_orphan_lock(
    monkeypatch,
):
    """CodeRabbit follow-up (PR #1127): when caller passes an empty
    ``lanlan_name`` and ``_get_character_info`` canonicalizes it to a
    non-empty name, the raw key (``""+game_type+session_id``) must NOT
    leave an orphan entry in ``_game_session_create_locks``.

    Pre-fix shape acquired the create lock under the raw key, then
    canonicalized inside the lock and acquired a SECOND lock under the
    canonical key. The session was stored under the canonical key, so
    ``_close_and_remove_session`` only evicted
    ``_game_session_create_locks[canonical_key]`` — the raw-key entry
    accumulated over uptime as an unreachable, never-cleaned ``Lock``.

    Post-fix shape resolves the canonical key BEFORE locking, so only
    one lock is ever taken and the dict only ever contains the
    canonical-key entry (which the existing eviction path already
    handles).
    """
    with reset_game_route_state():
        raw_key = gr_runtime._game_session_key("", "soccer", "match_canon")
        canonical_key = gr_runtime._game_session_key("Lan", "soccer", "match_canon")
        assert raw_key != canonical_key  # sanity: keys actually differ.

        # Drop any leftovers from earlier runs.
        gr_runtime._game_session_create_locks.pop(raw_key, None)
        gr_runtime._game_session_create_locks.pop(canonical_key, None)

        class _StubOmni:
            def __init__(self, **kwargs):
                self._closed = False

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                self._closed = True

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            # Caller-supplied ``name`` is empty; canonicalize to "Lan".
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        # Caller passes empty lanlan_name → triggers canonical_key != key.
        entry = await gr_runtime._get_or_create_session(
            "soccer", "match_canon", "",
        )

        # Session is stored under the canonical key, not the raw key.
        assert canonical_key in gr_runtime._game_sessions
        assert raw_key not in gr_runtime._game_sessions
        assert gr_runtime._game_sessions[canonical_key] is entry

        # Critical invariant: no orphan lock under the raw key. Only the
        # canonical key may have a lock entry — and that one will be
        # evicted by ``_close_and_remove_session`` when the session ends.
        assert raw_key not in gr_runtime._game_session_create_locks, (
            "Raw-key create lock leaked when canonical_key != key; "
            "_close_and_remove_session would never evict it."
        )

        # Round-trip: closing the session via the canonical lookup must
        # still clean up the (only) lock entry, leaving the dict free of
        # any per-session entries for this case.
        closed = await gr_runtime._close_and_remove_session(
            "soccer", "match_canon", "Lan",
        )
        assert closed is True
        assert canonical_key not in gr_runtime._game_session_create_locks
        assert raw_key not in gr_runtime._game_session_create_locks


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_switch_finalize_blocks_concurrent_route_start_for_same_lanlan(
    monkeypatch,
):
    """codex P2 follow-up (PR #1127 thread 3182019570):
    ``finalize_game_routes_for_character`` must serialize with concurrent
    ``/route/start`` calls for the same ``lanlan_name`` via the per-lanlan
    supersede lock — otherwise a route activated AFTER finalize's snapshot
    escapes cleanup and the character switch completes with an old-character
    route still alive.

    Pre-fix shape: ``finalize_game_routes_for_character`` snapshots
    ``_game_route_states`` BEFORE acquiring any supersede lock. A
    concurrent ``/route/start`` for the same ``lanlan_name`` could:
      1. land its activation between the snapshot and the iterate step,
      2. miss being included in the snapshot,
      3. survive the character switch unfinalized.

    Post-fix shape: finalize takes ``_route_supersede_locks[lanlan_name]``
    (the OUTER lock per the lock-ordering rule documented in
    ``utils/game_route_state.py``) BEFORE snapshotting. Any concurrent
    ``/route/start`` for the same lanlan_name blocks on that lock until
    cleanup finishes; the new route either lands strictly before the
    snapshot (in which case finalize observes and cleans it) or strictly
    after (in which case finalize already returned).

    This test forces the race by externally holding the supersede lock
    while ``finalize_game_routes_for_character`` is in flight, and then
    firing a concurrent ``/route/start``. With the fix, finalize must
    block on the supersede lock until we release it; without the fix,
    finalize would complete immediately because it never tries to take
    the lock.
    """
    _stub_archive_calls(monkeypatch)

    async def _fake_pregame(**_kwargs):
        return (
            gr_pregame._default_soccer_pregame_context(initial_difficulty="lv2"),
            "fallback",
            "",
        )

    _gr_patch_all(monkeypatch, "_build_soccer_pregame_context", _fake_pregame)

    with reset_game_route_state():
        # Drop any lock still strongly referenced by a concurrently active
        # test helper so this test starts from an explicit fresh boundary.
        from utils import game_route_state as grs_mod
        grs_mod._route_supersede_locks.pop("Lan", None)
        grs_mod._route_state_locks.pop(grs_mod._route_state_key("Lan", "soccer"), None)

        # Existing active route for the OLD character: this is what
        # ``finalize_game_routes_for_character`` is supposed to clean up.
        old_state = _activate_route("Lan", "soccer", "match_old")
        fake_session = _FakeOmniSession(name="charswitch_old")
        old_key = gr_runtime._game_session_key("Lan", "soccer", "match_old")
        gr_runtime._game_sessions[old_key] = {
            "session": fake_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }

        # Acquire the supersede lock externally to simulate a /route/start
        # already in progress. Post-fix: finalize must block on this lock.
        # Pre-fix: finalize would NOT take this lock and would proceed
        # without serialization.
        supersede_lock = grs_mod._get_supersede_lock("Lan")
        await supersede_lock.acquire()

        try:
            # Schedule finalize in the background. Post-fix, this awaits
            # the supersede lock and never returns until we release it.
            finalize_task = asyncio.create_task(
                gr_runtime.finalize_game_routes_for_character("Lan")
            )

            # Yield enough times to let finalize_task run as far as it can.
            # Post-fix: it parks on supersede_lock.acquire().
            for _ in range(10):
                await asyncio.sleep(0)

            # Post-fix invariant: finalize is still running (blocked on
            # supersede lock). Pre-fix: finalize would already be done.
            assert not finalize_task.done(), (
                "finalize_game_routes_for_character must block on the "
                "per-lanlan supersede lock; it appears to have skipped "
                "the lock and snapshotted _game_route_states without "
                "serialization (codex P2 race window)."
            )
            # The old route is still active because finalize is parked
            # before it could snapshot.
            assert old_state.get("game_route_active") is True
        finally:
            # Release the lock so finalize can proceed and we don't leak
            # a stuck task.
            supersede_lock.release()

        # Finalize now proceeds: snapshot, iterate, cleanup.
        n = await finalize_task
        assert n == 1
        assert old_state.get("_exit_flow_started") is True
        assert old_state.get("game_route_active") is False
        assert fake_session.close_calls == 1


@pytest.mark.unit
@pytest.mark.asyncio
async def test_character_switch_finalize_serializes_with_concurrent_route_start_via_gather(
    monkeypatch,
):
    """codex P2 follow-up (PR #1127 thread 3182019570) — gather variant.

    End-to-end: ``finalize_game_routes_for_character`` and a concurrent
    ``game_route_start`` for the same ``lanlan_name`` are launched via
    ``asyncio.gather``. After both complete, the per-lanlan supersede
    lock guarantees that the resulting state is one of the two stable
    interleavings (route_start-then-finalize, or finalize-then-
    route_start), never a half-state where finalize "missed" a route
    that was activated mid-iteration.

    The load-bearing assertion is in the FIRST test
    (``test_character_switch_finalize_blocks_concurrent_route_start_for_same_lanlan``)
    which directly verifies the supersede lock is taken; this test just
    smoke-checks that running both concurrently doesn't trip any
    deadlock or lock-ordering inversion. The lock order in
    ``finalize_game_routes_for_character`` is OUTER ``_route_supersede_locks``
    then INNER ``_route_state_locks``, identical to ``game_route_start`` —
    no deadlock window.
    """
    _stub_archive_calls(monkeypatch)

    async def _fake_pregame(**_kwargs):
        return (
            gr_pregame._default_soccer_pregame_context(initial_difficulty="lv2"),
            "fallback",
            "",
        )

    _gr_patch_all(monkeypatch, "_build_soccer_pregame_context", _fake_pregame)

    with reset_game_route_state():
        from utils import game_route_state as grs_mod
        grs_mod._route_supersede_locks.pop("Lan", None)
        grs_mod._route_state_locks.pop(grs_mod._route_state_key("Lan", "soccer"), None)

        # Both calls fired concurrently. The supersede lock serializes
        # them; whichever lands inside the lock first runs to completion
        # before the other proceeds. No deadlock should occur.
        results = await asyncio.wait_for(
            asyncio.gather(
                gr_runtime.game_route_start(
                    "soccer",
                    _FakeRouteStartRequest({
                        "lanlan_name": "Lan",
                        "session_id": "match_charswitch_race",
                    }),
                ),
                gr_runtime.finalize_game_routes_for_character("Lan"),
            ),
            timeout=5.0,  # If serialization is broken, deadlock surfaces here.
        )

        route_start_result, _finalize_count = results
        assert route_start_result.get("ok"), route_start_result

        # Final state: AT MOST one active Lan route. Whichever
        # interleaving the supersede lock chose, the result is a
        # well-defined steady state — never two concurrently-active
        # routes for the same character.
        active_for_lan = [
            key
            for key, state in gr_runtime._game_route_states.items()
            if key[0] == "Lan" and state.get("game_route_active")
        ]
        assert len(active_for_lan) <= 1, active_for_lan


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_or_create_session_evicts_create_lock_on_build_failure(monkeypatch):
    """codex P2 follow-up (PR #1127 r3182157092): when
    ``_build_and_register_game_session`` raises (e.g. ``session.connect``
    fails) the per-key entry in ``_game_session_create_locks`` must be
    evicted on the failure path. Without the eviction every failed
    creation leaks one ``asyncio.Lock`` per unique session_id over
    uptime — and crucially, ``_close_and_remove_session`` (the only
    other place that prunes the lock map) is never called for sessions
    that never registered.
    """
    with reset_game_route_state():
        canonical_key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_build_fail",
        )
        # Drop any leftover from prior runs.
        gr_runtime._game_session_create_locks.pop(canonical_key, None)

        async def _explode(*_args, **_kwargs):
            raise RuntimeError("connect failed (simulated)")

        _gr_patch_all(monkeypatch, "_build_and_register_game_session", _explode,
        )

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)

        with pytest.raises(RuntimeError, match="connect failed"):
            await gr_runtime._get_or_create_session(
                "soccer", "match_build_fail", "Lan",
            )

        # Critical invariant: the per-key create lock must NOT linger
        # after a failed build, because nothing else in the lifecycle
        # would prune it.
        assert canonical_key not in gr_runtime._game_session_create_locks, (
            "Failed _build_and_register_game_session leaked its create lock; "
            "_close_and_remove_session never runs for unregistered sessions."
        )
        # Sanity: nothing was inserted into _game_sessions either.
        assert canonical_key not in gr_runtime._game_sessions


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_or_create_session_keeps_create_lock_when_peer_waits(monkeypatch):
    """codex P2 follow-up — peer-waiter variant: if Thread A's build
    fails while Thread B is parked on the same per-key create lock, the
    eviction must NOT pop the lock from the registry mid-flight.
    Otherwise a third arrival would call ``_get_session_create_lock``,
    receive a fresh ``asyncio.Lock``, and run its own build concurrently
    with B — defeating the build serialization.

    Implementation invariant: when ``create_lock._waiters`` is
    non-empty on the failure path, leave the lock in place. We exercise
    that branch with a real concurrent waiter and assert that AT THE
    MOMENT A's failure unwinds, the registry still points at the
    original lock (and Thread B subsequently re-uses it rather than
    seeing a fresh one).
    """
    with reset_game_route_state():
        canonical_key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_peer_wait",
        )
        gr_runtime._game_session_create_locks.pop(canonical_key, None)

        # The build helper must NOT auto-yield before A reaches the
        # async-with body, so A wins the lock acquisition. A then yields
        # while raising so B has time to park as a waiter.
        a_inside_build = asyncio.Event()
        b_can_unblock = asyncio.Event()
        captured: dict = {}

        async def _explode_a(*_args, **_kwargs):
            captured["lock_at_A_inside"] = (
                gr_runtime._game_session_create_locks.get(canonical_key)
            )
            a_inside_build.set()
            # Park until B has had time to register as a waiter.
            await b_can_unblock.wait()
            # Confirm that B is in fact registered as a waiter on our
            # lock by the time we raise.
            lock = captured["lock_at_A_inside"]
            captured["waiters_seen_at_A_raise"] = list(
                getattr(lock, "_waiters", []) or ()
            )
            raise RuntimeError("A connect failed")

        async def _succeed_b(*args, **kwargs):
            # B's build runs after A fails; capture the lock instance
            # at this point so we can prove it was not swapped.
            captured["lock_at_B_build"] = (
                gr_runtime._game_session_create_locks.get(canonical_key)
            )
            # Build and register a minimal entry so this path resembles
            # a successful retry.
            from asyncio import Lock as _Lock
            entry = {
                "session": _DummySession(),
                "reply_chunks": [],
                "lanlan_name": "Lan",
                "character_prompt": "",
                "source": {},
                "last_activity": 0,
                "lock": _Lock(),
                "instructions": "",
            }
            gr_runtime._game_sessions[canonical_key] = entry
            return entry

        class _DummySession:
            async def close(self):
                pass

        # First call (A) explodes; second call (B) succeeds — we swap
        # the dispatch after A's failure so the same monkeypatch slot
        # serves both peers.
        current_fn = {"fn": _explode_a}

        async def _dispatch(*args, **kwargs):
            return await current_fn["fn"](*args, **kwargs)

        _gr_patch_all(monkeypatch, "_build_and_register_game_session", _dispatch,
        )

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)

        async def _a_runner():
            try:
                await gr_runtime._get_or_create_session(
                    "soccer", "match_peer_wait", "Lan",
                )
            except RuntimeError:
                # Why: A's build dispatcher is the injected failing
                # builder (peer-waiter orchestration). The RuntimeError
                # is the expected outcome — we swallow it so B's
                # subsequent acquire of the create lock can be observed.
                pass

        async def _b_runner():
            # Wait until A is INSIDE the lock so we park as a real
            # waiter (not just sneak in before A acquires).
            await a_inside_build.wait()
            await gr_runtime._get_or_create_session(
                "soccer", "match_peer_wait", "Lan",
            )

        async def _release_a_after_b_parks():
            await a_inside_build.wait()
            # Yield several times to let B reach the async-with on the
            # create lock and register as a waiter.
            for _ in range(20):
                await asyncio.sleep(0)
            # Swap the build dispatcher so B's build succeeds when it
            # eventually acquires the lock.
            current_fn["fn"] = _succeed_b
            b_can_unblock.set()

        await asyncio.wait_for(
            asyncio.gather(_a_runner(), _b_runner(), _release_a_after_b_parks()),
            timeout=5.0,
        )

        # Invariant 1: A saw a non-None waiter list at the moment of
        # raise. This is the precondition for the conditional-pop guard
        # to actually be exercised; if the test scaffold never produced
        # a real waiter the assertion below would be vacuous.
        assert captured["waiters_seen_at_A_raise"], (
            "Test scaffold failed to register Thread B as a waiter; "
            "the conditional-pop branch was not exercised."
        )

        # Invariant 2 (load-bearing): the lock B saw when its build ran
        # is the SAME lock A had. If A's failure had unconditionally
        # popped the registry, B's wake-up would have been on the old
        # lock object but the registry would point at a fresh one for
        # the next arrival — and `_succeed_b` here would observe a
        # different lock instance, mismatched with the one B awaited.
        assert captured["lock_at_B_build"] is captured["lock_at_A_inside"], (
            "Create lock was swapped while a peer was awaiting it; "
            "build serialization is broken."
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_partial_connect_race_does_not_orphan_session(monkeypatch):
    """CR Major (PR #1127 r3182158697): if a finalize runs to a no-op
    while ``_build_and_register_game_session`` is mid ``session.connect``
    (because the entry isn't registered yet), the freshly-built
    ``OmniOfflineClient`` would otherwise survive in ``_game_sessions``
    until the 30-min idle sweep. The post-lock route_inactive short-
    circuit in ``_run_game_chat`` must evict + close the orphan.

    Race interleaving exercised here:
      1. Thread A calls ``_run_game_chat`` → passes pre-create gate
         (route still active) → enters ``_get_or_create_session`` →
         awaits ``connect`` (we block this on a barrier).
      2. Thread B flips ``_exit_flow_started`` / ``game_route_active``
         on the route state, then calls ``_close_and_remove_session``
         — which is a no-op because the entry isn't registered yet.
      3. Barrier released → Thread A's build completes and registers
         the entry → Thread A acquires ``entry['lock']`` → post-lock
         route-active gate trips → fix path closes + evicts.

    Pre-fix: Thread A's session lingers in ``_game_sessions`` and is
    never closed (``close_calls == 0``).
    Post-fix: Thread A evicts itself and awaits ``session.close()``
    once before returning ``skipped=route_inactive``.
    """
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_partial_connect")
        canonical_key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_partial_connect",
        )
        gr_runtime._game_session_create_locks.pop(canonical_key, None)

        connect_barrier = asyncio.Event()
        connect_started = asyncio.Event()
        constructed: list = []

        class _BlockingOmni:
            def __init__(self, **kwargs):
                self.connect_calls = 0
                self.close_calls = 0
                self.stream_calls = 0
                self._closed = False
                constructed.append(self)

            async def connect(self, *, instructions: str = ""):
                self.connect_calls += 1
                connect_started.set()
                # Park here until Thread B has flipped the route state
                # and run its no-op _close_and_remove_session.
                await connect_barrier.wait()

            async def close(self):
                self.close_calls += 1
                self._closed = True

            async def stream_text(self, text: str):
                if self._closed:
                    raise RuntimeError("stream_text on closed session")
                self.stream_calls += 1

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _BlockingOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        # Thread A: drive _run_game_chat. It will block on connect()
        # until we release the barrier.
        chat_task = asyncio.create_task(
            gr_runtime._run_game_chat(
                "soccer",
                "match_partial_connect",
                {"kind": "free-ball", "lanlan_name": "Lan"},
            )
        )

        # Wait until Thread A is parked inside connect(). Past this
        # point the route's pre-create gate has been crossed but the
        # entry isn't registered in _game_sessions yet.
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)
        assert canonical_key not in gr_runtime._game_sessions

        # Thread B: simulate finalize racing in. Flip the route state
        # to inactive, then call _close_and_remove_session — which is a
        # no-op because Thread A's entry hasn't been inserted yet.
        state["_exit_flow_started"] = True
        state["game_route_active"] = False
        no_op_close = await gr_runtime._close_and_remove_session(
            "soccer", "match_partial_connect", "Lan",
        )
        # Sanity: finalize's close was indeed a no-op.
        assert no_op_close is False
        assert canonical_key not in gr_runtime._game_sessions

        # Now release the barrier so Thread A's connect returns. The
        # build then registers the entry, _run_game_chat acquires
        # entry['lock'], hits the post-lock route_inactive gate, and
        # (post-fix) evicts + closes its own orphan.
        connect_barrier.set()
        result = await asyncio.wait_for(chat_task, timeout=2.0)

        assert result.get("skipped") == "route_inactive"
        assert result.get("line") == ""

        # Lifecycle invariants — these are what the fix guarantees:
        # exactly one client built, closed exactly once, no orphan
        # left behind in either the session cache or the create-lock
        # map.
        assert len(constructed) == 1
        assert constructed[0].close_calls == 1, (
            "Orphan OmniOfflineClient was not closed; partial-connect "
            "race leaked a session past finalize."
        )
        assert canonical_key not in gr_runtime._game_sessions, (
            "Orphan entry survived in _game_sessions after the "
            "route_inactive short-circuit."
        )
        assert canonical_key not in gr_runtime._game_session_create_locks
        # Stream was never invoked — short-circuit fired before
        # stream_text.
        assert constructed[0].stream_calls == 0


@pytest.mark.unit
@pytest.mark.asyncio
async def test_build_session_cancellation_closes_half_open_client(monkeypatch):
    """CR Major (PR #1127 r3182318081): if ``_build_and_register_game_session``
    is cancelled mid ``await session.connect(...)``, the half-open client
    must still be closed. ``asyncio.CancelledError`` does not inherit from
    ``Exception`` in Python 3.8+, so a bare ``except Exception`` would
    swallow nothing here and leak the freshly built client.
    """
    with reset_game_route_state():
        canonical_key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_cancel_during_connect",
        )
        gr_runtime._game_session_create_locks.pop(canonical_key, None)

        connect_started = asyncio.Event()
        # Connect parks on this event forever — the test cancels the
        # build task while it is awaiting here.
        connect_release = asyncio.Event()
        constructed: list = []

        class _StubOmni:
            def __init__(self, **kwargs):
                self.close_calls = 0
                constructed.append(self)

            async def connect(self, *, instructions: str = ""):
                connect_started.set()
                await connect_release.wait()

            async def close(self):
                self.close_calls += 1

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        build_task = asyncio.create_task(
            gr_runtime._get_or_create_session(
                "soccer", "match_cancel_during_connect", "Lan",
            )
        )
        await asyncio.wait_for(connect_started.wait(), timeout=2.0)

        build_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await build_task

        # Invariant: the half-open client must have been closed exactly
        # once on the cancellation path. Pre-fix, this assertion fails
        # because ``except Exception`` does not catch CancelledError.
        assert len(constructed) == 1
        assert constructed[0].close_calls == 1, (
            "Cancelled session.connect leaked a half-open OmniOfflineClient; "
            "CancelledError must trigger the same cleanup as Exception."
        )
        # Cache state is clean: nothing was registered, lock evicted.
        assert canonical_key not in gr_runtime._game_sessions
        assert canonical_key not in gr_runtime._game_session_create_locks


@pytest.mark.unit
@pytest.mark.asyncio
async def test_close_and_remove_session_identity_gates_pop_after_lock_wait():
    """codex P1 (PR #1127 r3182582714): ``_close_and_remove_session``
    must identity-gate ``_game_sessions.pop`` against the captured
    ``entry`` so a peer that rotated the cache to ``entry_NEW`` while we
    waited on ``entry['lock']`` does NOT lose its live session.

    Race window:
      1. Caller A reads entry_A from the cache, awaits entry_A['lock'].
      2. A peer closer (also queued on entry_A['lock']) wins the lock
         first, pops entry_A, closes it, releases the lock.
      3. ``/route/start`` reuses the same (lanlan, game_type, session_id)
         and inserts entry_NEW at the same key with a fresh
         ``OmniOfflineClient``.
      4. Caller A finally acquires entry_A['lock'] and proceeds to its
         pop — pre-fix this evicts entry_NEW (NOT entry_A) from the
         cache and closes entry_NEW's live session. Post-fix the pop is
         identity-gated on ``cache.get(key) is entry`` so Caller A
         leaves entry_NEW alone and only closes its OWN entry_A
         session.

    The two ``_FakeOmniSession`` instances are distinct objects, so the
    test asserts on the per-object ``close_calls`` to verify which side
    was actually closed.
    """
    with reset_game_route_state():
        key = gr_runtime._game_session_key("Lan", "soccer", "match_close_idgate")
        gr_runtime._game_sessions.pop(key, None)
        gr_runtime._game_session_create_locks.pop(key, None)

        session_a = _FakeOmniSession(name="entry_A")
        lock_a = asyncio.Lock()
        entry_a = {
            "session": session_a,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": lock_a,
            "instructions": "",
        }
        gr_runtime._game_sessions[key] = entry_a

        # A peer task holds entry_A's lock — stand-in for "another caller
        # already won the lock acquisition race". Caller A will queue
        # behind it.
        peer_release = asyncio.Event()

        async def _hold_entry_a_lock():
            async with lock_a:
                await peer_release.wait()

        peer_task = asyncio.create_task(_hold_entry_a_lock())
        # Yield until the peer has actually acquired lock_a.
        for _ in range(50):
            if lock_a.locked():
                break
            await asyncio.sleep(0)
        assert lock_a.locked(), "peer task failed to acquire entry_A's lock"

        # Caller A: enters _close_and_remove_session, captures entry_a,
        # then awaits lock_a (parked behind the peer).
        caller_a_task = asyncio.create_task(
            gr_runtime._close_and_remove_session("soccer", "match_close_idgate", "Lan")
        )
        # Spin until Caller A is waiting on the lock (i.e., it has read
        # entry and is queued — lock has waiters).
        for _ in range(200):
            waiters = getattr(lock_a, "_waiters", None)
            if waiters and len(waiters) > 0:
                break
            await asyncio.sleep(0)
        waiters = getattr(lock_a, "_waiters", None)
        assert waiters and len(waiters) > 0, (
            "Caller A failed to queue on entry_A['lock']; "
            "the test cannot reproduce the race without that queueing."
        )

        # Simulate the peer-rotation: the lock holder pops entry_A,
        # closes it, and a fresh /route/start inserts entry_NEW at the
        # same key with a NEW lock + NEW session BEFORE we release
        # lock_a. We perform these synchronously while Caller A is
        # still parked.
        evicted = gr_runtime._game_sessions.pop(key, None)
        assert evicted is entry_a
        gr_runtime._game_session_create_locks.pop(key, None)

        session_b = _FakeOmniSession(name="entry_NEW")
        entry_new = {
            "session": session_b,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }
        gr_runtime._game_sessions[key] = entry_new
        # Stand-in create lock for entry_NEW so the assertion below can
        # distinguish "evicted by us" from "never present".
        entry_new_create_lock = gr_runtime._get_session_create_lock(key)
        assert key in gr_runtime._game_session_create_locks

        # Release the peer's hold on lock_a so Caller A wakes up.
        peer_release.set()
        await peer_task
        result = await asyncio.wait_for(caller_a_task, timeout=5.0)

        # Caller A reports success — it closed its own entry's session.
        assert result is True

        # Identity gate held: entry_NEW is still in the cache, untouched.
        assert gr_runtime._game_sessions.get(key) is entry_new, (
            "Identity gate failed: Caller A's pop evicted entry_NEW. "
            "This is the codex P1 bug — a fresh /route/start's session "
            "would now be orphaned and its session closed by us."
        )
        assert session_b.close_calls == 0, (
            "entry_NEW's session was closed by Caller A; identity gate "
            "must protect it because Caller A captured entry_A, not "
            "entry_NEW."
        )
        # entry_NEW's create lock must also still be present.
        assert gr_runtime._game_session_create_locks.get(key) is entry_new_create_lock

        # entry_A's session was closed (Caller A always owns its captured
        # entry's lifecycle, regardless of cache state).
        assert session_a.close_calls == 1, (
            "entry_A's session must be closed by Caller A even when the "
            "cache rotated; the captured entry is our responsibility."
        )

        # Cleanup so we leave the registry clean for sibling tests.
        gr_runtime._game_sessions.pop(key, None)
        gr_runtime._game_session_create_locks.pop(key, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_uses_snapshot_not_live_route_state(monkeypatch):
    """CR Major (PR #1127 r3182963544): postgame must build its prompt
    from a context snapshot frozen at finalize time — not by reverse-
    resolving live route_state.

    Pre-fix path: ``_build_and_register_game_session`` and
    ``_refresh_game_session_instructions`` strip the postgame marker via
    ``_route_session_id`` and call ``_find_game_route_state_for_session``.
    If a fresh ``/route/start`` for the same ``(lanlan, game_type)`` key
    activates DURING postgame's bubble generation, that lookup returns
    the NEW route's preGameContext / game_context — postgame's prompt
    is built from the new route's context.

    Post-fix: postgame receives an explicit ``postgame_snapshot`` from
    finalize. Both helpers prefer the snapshot over the live lookup, so
    a peer route activation cannot pollute postgame's prompt.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        # OLD route's preGameContext — what postgame should see.
        old_pre = {"summary": "OLD_PREGAME", "marker": "old"}
        new_pre = {"summary": "NEW_PREGAME", "marker": "new"}

        # Activate OLD route, then simulate finalize (route_active=False)
        # AND simulate a fresh /route/start that REPLACED the slot in
        # ``_game_route_states`` with a NEW state under the same key.
        # That's the dangerous mid-postgame topology: the OLD state dict
        # has been kicked out, the lookup returns NEW.
        old_state = _activate_route("Lan", "soccer", "match_snapshot")
        old_state["preGameContext"] = old_pre
        old_state["_exit_flow_started"] = True
        old_state["game_route_active"] = False

        # Snapshot captured during finalize (frozen on the OLD state).
        snapshot = gr_runtime._build_postgame_context_snapshot(old_state)

        # Now simulate the racing /route/start: peer activates a new
        # state at the SAME (character, game_type) key — this REPLACES
        # ``_game_route_states[key]`` per ``_activate_game_route``.
        new_state = _activate_route("Lan", "soccer", "match_snapshot")
        new_state["preGameContext"] = new_pre

        # Sanity: live reverse-lookup now returns the NEW state. This is
        # the contamination vector the snapshot defends against.
        assert (
            gr_runtime._find_game_route_state_for_session(
                "soccer", "match_snapshot", "Lan",
            )
            is new_state
        )

        captured_pre_contexts: list[Any] = []
        captured_game_contexts: list[Any] = []

        def _record_prompt(
            game_type, character, character_prompt, pre_game_context, game_context, language,
        ):
            captured_pre_contexts.append(pre_game_context)
            captured_game_contexts.append(game_context)
            return "stub_prompt"

        _gr_patch_all(monkeypatch, "_build_game_prompt", _record_prompt)

        captured_callback = {"fn": None}

        class _StubOmni:
            def __init__(self, **kwargs):
                captured_callback["fn"] = kwargs.get("on_text_delta")

            async def connect(self, *, instructions: str = ""):
                pass

            async def close(self):
                pass

            async def stream_text(self, text: str):
                cb = captured_callback["fn"]
                if cb is not None:
                    await cb("postgame line", True)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)

        class _StubManager:
            current_speech_id = "speech-snapshot"
            state = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        archive = {"lanlan_name": "Lan", "preGameContext": old_pre}
        options = {"enabled": True}

        result = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_snapshot", _StubManager(), archive, options,
            postgame_snapshot=snapshot,
        )

        assert result.get("ok") is True, result

        # Postgame's prompt was built from the OLD route's preGameContext
        # (frozen at finalize), NOT the NEW route's state that
        # ``_find_game_route_state_for_session`` would now return.
        assert captured_pre_contexts, "expected _build_game_prompt to be invoked"
        for pre in captured_pre_contexts:
            assert pre == old_pre, (
                f"postgame prompt was built from live route_state, not the "
                f"finalize-time snapshot. Got pre_game_context={pre!r}, "
                f"expected old snapshot={old_pre!r}. The new route's "
                f"preGameContext={new_pre!r} contaminated postgame."
            )

        # Negative-control: without a snapshot, the helpers fall back to
        # the live reverse-lookup and DO pick up the NEW route's context.
        # This documents the pre-fix bug that the snapshot path closes.
        captured_pre_contexts.clear()
        captured_game_contexts.clear()
        # Clear any cached postgame entry from the previous run before
        # the negative-control build.
        for k in list(gr_runtime._game_sessions.keys()):
            if gr_runtime._POSTGAME_SESSION_MARKER in k:
                gr_runtime._game_sessions.pop(k, None)

        result_no_snapshot = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_snapshot", _StubManager(), archive, options,
        )
        assert result_no_snapshot.get("ok") is True, result_no_snapshot
        assert captured_pre_contexts, "expected _build_game_prompt to be invoked again"
        for pre in captured_pre_contexts:
            assert pre == new_pre, (
                f"negative-control: without snapshot, expected live lookup "
                f"to surface NEW route's preGameContext={new_pre!r}, got "
                f"{pre!r}. If this assertion changes, the snapshot test "
                f"above is no longer demonstrating the contamination it "
                f"defends against."
            )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_refresh_failure_returns_metadata_for_cleanup(monkeypatch):
    """CR Major (PR #1127 r3183073856): when
    ``_refresh_game_session_instructions`` raises inside
    ``_run_game_chat(..., allow_postgame=True)``, the freshly-built
    postgame ``OmniOfflineClient`` must still be teardown-reachable.

    Pre-fix: the refresh call had no try/except. An exception there
    propagated straight out of ``_run_game_chat`` and the structured
    return path that attaches ``_postgame_entry`` /
    ``_postgame_cache_session_id`` was skipped, so
    ``_deliver_postgame_text_bubble``'s ``finally`` had no handle to
    close — the new client survived until the 30-min idle sweep.

    Post-fix: the call is wrapped, the error result carries the
    postgame metadata (when ``allow_postgame=True``), and the bubble's
    ``finally`` closes the client.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        # Activate then finalize a soccer route so postgame is the
        # designed teardown step.
        old_state = _activate_route("Lan", "soccer", "match_refresh_fail")
        old_state["preGameContext"] = {"summary": "snap"}
        old_state["_exit_flow_started"] = True
        old_state["game_route_active"] = False
        snapshot = gr_runtime._build_postgame_context_snapshot(old_state)

        async def _refresh_explodes(*_args, **_kwargs):
            raise RuntimeError("test refresh failed")

        _gr_patch_all(monkeypatch, "_refresh_game_session_instructions",
            _refresh_explodes,
        )

        fake_session = _FakeOmniSession(name="postgame_refresh")

        class _StubOmni:
            def __init__(self, **kwargs):
                pass

            async def connect(self, *, instructions: str = ""):
                await fake_session.connect()

            async def close(self):
                await fake_session.close()

            async def stream_text(self, text: str):
                await fake_session.stream_text(text)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)

        # Part 1: call ``_run_game_chat`` directly and assert the error
        # result carries the postgame metadata so the caller can close
        # the freshly-built client.
        event = {"lanlan_name": "Lan", "kind": "match_end"}
        result = await gr_runtime._run_game_chat(
            "soccer", "match_refresh_fail", event,
            allow_postgame=True, postgame_snapshot=snapshot,
        )
        assert isinstance(result, dict)
        assert "error" in result and "session 指令失败" in result["error"]
        # The two metadata keys are the load-bearing invariant: without
        # them ``_deliver_postgame_text_bubble`` can't reach the session.
        assert "_postgame_entry" in result, (
            "postgame entry missing from refresh-failure result; "
            "the freshly-built OmniOfflineClient cannot be closed"
        )
        assert "_postgame_cache_session_id" in result
        leaked_entry = result["_postgame_entry"]
        leaked_session = leaked_entry.get("session")
        assert leaked_session is not None
        # Sanity: the freshly built client did connect and was NOT
        # closed by ``_run_game_chat`` itself — that's the caller's job.
        assert fake_session.connect_calls == 1
        assert fake_session.close_calls == 0

        # Clean up before part 2 since part 1 left a postgame entry in
        # the cache (caller never ran).
        cache_key = gr_runtime._game_session_key(
            "Lan", "soccer", result["_postgame_cache_session_id"],
        )
        gr_runtime._game_sessions.pop(cache_key, None)
        gr_runtime._game_session_create_locks.pop(cache_key, None)
        await leaked_session.close()

        # Part 2: full ``_deliver_postgame_text_bubble`` path. With the
        # metadata propagated, the bubble's ``finally`` closes the
        # postgame session.
        fake_session2 = _FakeOmniSession(name="postgame_refresh_bubble")

        class _StubOmni2:
            def __init__(self, **kwargs):
                pass

            async def connect(self, *, instructions: str = ""):
                await fake_session2.connect()

            async def close(self):
                await fake_session2.close()

            async def stream_text(self, text: str):
                await fake_session2.stream_text(text)

            async def update_session(self, config):
                pass

        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni2)

        class _StubManager:
            current_speech_id = "speech-refresh-fail"
            state = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        archive = {"lanlan_name": "Lan", "preGameContext": {"summary": "snap"}}
        bubble_result = await gr_runtime._deliver_postgame_text_bubble(
            "soccer", "match_refresh_fail", _StubManager(), archive,
            {"enabled": True}, postgame_snapshot=snapshot,
        )
        # Bubble pass-skips because the LLM produced no line, but the
        # postgame session was still cleaned up via the ``finally``.
        assert bubble_result.get("action") in {"pass", "skip"}
        assert fake_session2.connect_calls == 1
        assert fake_session2.close_calls == 1, (
            "postgame session was not closed after refresh failure; "
            "metadata propagation is broken or finally did not reach close"
        )
        # Cache slot evicted by the bubble's finally.
        for k in list(gr_runtime._game_sessions.keys()):
            assert gr_runtime._POSTGAME_SESSION_MARKER not in k, (
                f"postgame cache slot {k!r} was not evicted after "
                f"refresh-failure cleanup"
            )


@pytest.mark.unit
def test_route_session_id_only_strips_synthetic_uuid_tail():
    """codex P2 (PR #1127 r3182964201): ``_route_session_id`` must strip
    ONLY the exact suffix shape produced by ``_make_postgame_session_id``
    (marker + 32-char uuid4 hex tail at end-of-string). A legitimate
    client session_id that happens to contain ``::postgame::`` mid-string
    or with a non-uuid tail must be returned unchanged.
    """
    # 1) Synthetic id from the helper round-trips back to the original.
    synthetic = gr_runtime._make_postgame_session_id("real-session-42")
    assert gr_runtime._route_session_id(synthetic) == "real-session-42"

    # 2) Bare client id with no marker is unchanged.
    assert gr_runtime._route_session_id("client::regular::id") == "client::regular::id"

    # 3) Client id literally containing ``::postgame::`` but no uuid tail
    # must NOT be truncated. Pre-fix: any occurrence triggered strip.
    # Each of these is a legitimate client id whose meaning would change
    # if silently rewritten.
    benign_inputs = [
        "client::postgame::data",                            # word tail
        "client::postgame::",                                # empty tail
        "client::postgame::12345",                           # short tail
        "client::postgame::" + "g" * 32,                     # non-hex tail
        "client::postgame::" + "0" * 31,                     # 31 chars (off by one)
        "client::postgame::" + "0" * 33,                     # 33 chars
        "client::postgame::deadbeef::extra",                 # extra suffix after fake tail
        "client::postgame::" + "0" * 32 + "x",               # 32 hex + extra
    ]
    for raw in benign_inputs:
        assert gr_runtime._route_session_id(raw) == raw, (
            f"_route_session_id must NOT strip benign input {raw!r}"
        )

    # 4) Empty / falsy inputs.
    assert gr_runtime._route_session_id("") == ""
    assert gr_runtime._route_session_id(None) == ""

    # 5) An id with the marker MID-string AND a real synthetic suffix at
    # the end strips only the suffix, preserving the mid-string marker.
    base = "weird::postgame::client"
    synth = gr_runtime._make_postgame_session_id(base)
    # synth = ``weird::postgame::client::postgame::<uuid_hex>`` — only the
    # final suffix shape matches; the inner ``::postgame::client`` stays.
    assert gr_runtime._route_session_id(synth) == base


@pytest.mark.unit
@pytest.mark.asyncio
async def test_postgame_cleanup_runs_after_cancelled_error(monkeypatch):
    """CR Major (PR #1127 r3183137463): if ``_run_game_chat(...,
    allow_postgame=True)`` raises ``asyncio.CancelledError`` during
    ``stream_text``, the freshly-built postgame ``OmniOfflineClient``
    must still be closed by ``_deliver_postgame_text_bubble``'s
    ``finally``.

    Pre-fix: the only path that attached
    ``_postgame_entry``/``_postgame_cache_session_id`` was the structured
    return dict. ``CancelledError`` is ``BaseException`` (not
    ``Exception``) so it bypassed the ``except Exception`` branches and
    propagated without populating those keys. The caller's ``finally``
    saw ``postgame_entry is None`` and skipped cleanup → orphan
    private ``::postgame::...`` session until the 30-min idle sweep.

    Post-fix: ``_run_game_chat`` populates a caller-allocated
    ``postgame_meta_out`` dict as soon as the entry is built, BEFORE any
    cancellable await. The bubble's ``finally`` falls back to that dict
    and closes the entry on every termination path.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_cancel")
        state["_exit_flow_started"] = True
        state["game_route_active"] = False
        snapshot = gr_runtime._build_postgame_context_snapshot(state)

        stream_started = asyncio.Event()
        fake_session = _FakeOmniSession(name="postgame_cancel")

        async def _stream_blocks_until_cancel(text: str):
            stream_started.set()
            # Park forever; the test cancels the parent task to trigger
            # CancelledError from inside ``stream_text``.
            await asyncio.Event().wait()

        class _StubOmni:
            def __init__(self, **kwargs):
                pass

            async def connect(self, *, instructions: str = ""):
                await fake_session.connect()

            async def close(self):
                await fake_session.close()

            async def stream_text(self, text: str):
                await _stream_blocks_until_cancel(text)

            async def update_session(self, config):
                pass

        import main_logic.omni_offline_client as omni_module
        monkeypatch.setattr(omni_module, "OmniOfflineClient", _StubOmni)

        # Refresh is a no-op so the cancellation lands in stream_text.
        async def _noop_refresh(*_args, **_kwargs):
            return None

        _gr_patch_all(monkeypatch, "_refresh_game_session_instructions",
            _noop_refresh,
        )

        def _stub_char_info(name):
            return {
                "lanlan_name": "Lan",
                "character_prompt": "",
                "model": "stub",
                "base_url": "https://stub.example.com",
                "api_key": "stub",
                "master_name": "Master",
                "user_language": "en",
                "api_type": "openai",
            }

        _gr_patch_all(monkeypatch, "_get_character_info", _stub_char_info)
        _gr_patch_all(monkeypatch, "_build_game_prompt",
            lambda *args, **kwargs: "stub_prompt",
        )

        class _StubManager:
            current_speech_id = "speech-cancel"
            state = None

            async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
                return True

            async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
                return True

            async def feed_tts_chunk(self, line, *, expected_speech_id=None):
                pass

        archive = {"lanlan_name": "Lan", "preGameContext": {"summary": "snap"}}

        async def _drive():
            return await gr_runtime._deliver_postgame_text_bubble(
                "soccer", "match_cancel", _StubManager(), archive,
                {"enabled": True}, postgame_snapshot=snapshot,
            )

        bubble_task = asyncio.create_task(_drive())
        # Wait until ``stream_text`` has parked. At this point the
        # postgame entry is already in ``_game_sessions`` and the bubble
        # is awaiting ``stream_text``.
        await asyncio.wait_for(stream_started.wait(), timeout=5.0)

        # Cancel the bubble — this propagates as ``CancelledError`` up
        # through ``_run_game_chat`` (bypassing every ``except
        # Exception``) and into the bubble's try/except. Pre-fix:
        # ``postgame_entry`` stays ``None`` and the close in ``finally``
        # is skipped.
        bubble_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await bubble_task

        # Load-bearing invariant: the postgame session was closed by the
        # bubble's ``finally``. Pre-fix this is 0; post-fix this is 1.
        assert fake_session.connect_calls == 1
        assert fake_session.close_calls == 1, (
            "postgame session was not closed after CancelledError; "
            "the bubble's finally had no handle to the freshly-built "
            "OmniOfflineClient"
        )

        # The private postgame cache slot was evicted by the bubble's
        # finally — no leftover ``::postgame::...`` keys.
        for k in list(gr_runtime._game_sessions.keys()):
            assert gr_runtime._POSTGAME_SESSION_MARKER not in k, (
                f"postgame cache slot {k!r} was not evicted after "
                f"CancelledError cleanup"
            )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_heartbeat_sweep_rechecks_expired_inside_lock(monkeypatch):
    """CR Major (PR #1127 r3183137485): ``cleanup_expired_sessions``
    flags expired routes lock-free, then takes the per-slot route lock
    to finalize. A concurrent ``/route/heartbeat`` may bump
    ``last_heartbeat_at`` between the lock-free scan and the lock
    acquisition. Pre-fix: sweep finalized anyway, killing a route the
    browser had just resumed.

    Post-fix: re-check ``_route_heartbeat_expired`` inside the lock with
    a fresh ``time.time()`` and skip if the route recovered.
    """
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        # Make the sweep fire fast.
        _gr_patch_all(monkeypatch, "_GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS", 0.01
        )

        finalize_calls: list[dict] = []

        async def _track_finalize(state, *, reason, close_game_session):
            finalize_calls.append(
                {"reason": reason, "close_game_session": close_game_session}
            )
            return {"game_session_closed": False}

        _gr_patch_all(monkeypatch, "_finalize_game_route_state", _track_finalize
        )

        # Build an expired route — last_heartbeat_at is well past the
        # timeout window. ``_route_heartbeat_expired`` would return True
        # against current time.
        state = _activate_route("Lan", "soccer", "match_recheck")
        state["heartbeat_timeout_seconds"] = 1.0
        # Force the lock-free expired-scan to catch this route.
        state["last_heartbeat_at"] = gr_runtime.time.time() - 60.0
        state["last_activity"] = gr_runtime.time.time() - 60.0
        state["created_at"] = gr_runtime.time.time() - 60.0

        # Pre-acquire the route lock so the sweep parks waiting for it.
        # While parked, simulate a ``/route/heartbeat`` recovery by
        # bumping ``last_heartbeat_at`` to NOW. After release, the
        # post-fix recheck inside the lock observes the recovery and
        # skips ``_finalize_game_route_state``.
        route_lock = gr_runtime._get_route_lock("Lan", "soccer")
        await route_lock.acquire()
        try:
            sweep_task = asyncio.create_task(
                gr_runtime.cleanup_expired_sessions()
            )
            # Yield enough times for the sweep to: sleep → scan expired
            # → reach ``async with sweep_lock`` and park on our held
            # lock.
            for _ in range(50):
                await asyncio.sleep(0.01)
                if route_lock._waiters:  # type: ignore[attr-defined]
                    break
            assert route_lock._waiters, (  # type: ignore[attr-defined]
                "sweep did not reach the route lock; test setup is broken"
            )

            # Browser sends a heartbeat — last_heartbeat_at moves to NOW
            # while sweep is parked. The lock-free expired-scan saw the
            # old value; the post-fix in-lock recheck must see the new
            # one and skip.
            state["last_heartbeat_at"] = gr_runtime.time.time()
            state["last_activity"] = gr_runtime.time.time()
        finally:
            route_lock.release()

        # Give the sweep a few yields to acquire the released lock and
        # complete its iteration body.
        for _ in range(50):
            await asyncio.sleep(0.01)
            if finalize_calls:
                break

        sweep_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sweep_task

        # Load-bearing invariant: post-fix sweep observes the refreshed
        # heartbeat inside the lock and skips finalize. Pre-fix this
        # list contains a heartbeat_timeout entry.
        assert finalize_calls == [], (
            "sweep finalized a route whose heartbeat had recovered "
            "before the lock was acquired; in-lock recheck is missing"
        )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_heartbeat_sweep_waits_for_character_supersede_lock(monkeypatch):
    """Expiry finalization and cross-game start share the OUTER lifecycle lock."""
    _stub_archive_calls(monkeypatch)
    with reset_game_route_state():
        _gr_patch_all(monkeypatch, "_GAME_ROUTE_HEARTBEAT_SWEEP_SECONDS", 0.01)
        finalized = asyncio.Event()

        async def _track_finalize(state, *, reason, close_game_session):
            assert reason == "heartbeat_timeout"
            assert close_game_session is True
            state["game_route_active"] = False
            finalized.set()
            return {"game_session_closed": False}

        _gr_patch_all(monkeypatch, "_finalize_game_route_state", _track_finalize)
        state = _activate_route("Lan", "soccer", "expired_match")
        state["heartbeat_timeout_seconds"] = 1.0
        state["last_heartbeat_at"] = gr_runtime.time.time() - 60.0
        state["last_activity"] = gr_runtime.time.time() - 60.0
        state["created_at"] = gr_runtime.time.time() - 60.0

        supersede_lock = gr_runtime._get_supersede_lock("Lan")
        await supersede_lock.acquire()
        sweep_task = asyncio.create_task(gr_runtime.cleanup_expired_sessions())
        try:
            try:
                await asyncio.sleep(0.08)
                assert not finalized.is_set(), (
                    "heartbeat sweep finalized without the character supersede lock"
                )
            finally:
                supersede_lock.release()

            await asyncio.wait_for(finalized.wait(), timeout=5.0)
            sweep_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sweep_task
        finally:
            if not sweep_task.done():
                sweep_task.cancel()
                await asyncio.gather(sweep_task, return_exceptions=True)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_route_inactive_short_circuit_keeps_create_lock_when_peer_waits(
    monkeypatch,
):
    """CR Major (PR #1127 r3183217909): when ``_run_game_chat`` hits the
    post-lock route_inactive short-circuit AND a peer task is parked on
    the per-key create lock, the eviction must NOT pop the lock from
    ``_game_session_create_locks``. Otherwise the parked waiter and any
    future arrival end up on two distinct ``asyncio.Lock`` instances and
    the build-serialization invariant breaks — concurrent creators can
    both run ``_build_and_register_game_session`` and the loser's
    ``OmniOfflineClient`` leaks via the ``cached is not entry`` branch.

    Mirrors the existing waiter-aware pattern in
    ``_get_or_create_session``'s exception path
    (``main_routers/game_router.py:3304-3306``).
    """
    with reset_game_route_state():
        state = _activate_route("Lan", "soccer", "match_route_inactive_waiter")
        key = gr_runtime._game_session_key(
            "Lan", "soccer", "match_route_inactive_waiter",
        )
        # Drop any leftovers; we'll seed the cache directly so
        # _get_or_create_session cache-hits without touching the create
        # lock.
        gr_runtime._game_sessions.pop(key, None)
        gr_runtime._game_session_create_locks.pop(key, None)

        fake_session = _FakeOmniSession(name="route_inactive_waiter")
        entry = {
            "session": fake_session,
            "reply_chunks": [],
            "lanlan_name": "Lan",
            "character_prompt": "",
            "source": {},
            "last_activity": 0,
            "lock": asyncio.Lock(),
            "instructions": "",
        }
        gr_runtime._game_sessions[key] = entry

        # Seed the create lock with a real parked waiter. Holder owns it
        # for the duration of the _run_game_chat call so the peer task
        # cannot wake up — its future stays in ``_waiters``.
        create_lock = asyncio.Lock()
        gr_runtime._game_session_create_locks[key] = create_lock
        await create_lock.acquire()

        async def _peer_waiter():
            async with create_lock:
                pass

        peer_task = asyncio.create_task(_peer_waiter())
        # Let the peer reach the await on lock.acquire() so it registers
        # in ``_waiters``.
        for _ in range(5):
            await asyncio.sleep(0)
        waiters_before = getattr(create_lock, "_waiters", None)
        assert waiters_before, (
            "Test setup: peer task did not register as a waiter on the "
            "create lock."
        )

        # Patch _get_or_create_session to (a) flip the route to inactive
        # AFTER the pre-create gate, then (b) return our pre-seeded entry.
        # This drives _run_game_chat into the post-lock route_inactive
        # branch where the under-test pop lives.
        original_get_or_create = gr_runtime._get_or_create_session

        async def _flip_then_return(*args, **kwargs):
            state["_exit_flow_started"] = True
            return entry

        _gr_patch_all(monkeypatch, "_get_or_create_session", _flip_then_return,
        )

        try:
            result = await asyncio.wait_for(
                gr_runtime._run_game_chat(
                    "soccer",
                    "match_route_inactive_waiter",
                    {"kind": "free-ball", "lanlan_name": "Lan"},
                ),
                timeout=2.0,
            )
        finally:
            create_lock.release()
            await asyncio.wait_for(peer_task, timeout=1.0)
            _gr_patch_all(monkeypatch, "_get_or_create_session", original_get_or_create,
            )

        assert result.get("skipped") == "route_inactive"
        assert result.get("line") == ""
        # Entry was evicted from the cache (route_inactive branch fired).
        assert key not in gr_runtime._game_sessions
        # Orphan client closed exactly once.
        assert fake_session.close_calls == 1
        # CRITICAL invariant: the create lock is STILL in the registry
        # because a peer waiter was parked on it. Pre-fix the
        # unconditional pop would have removed it, splitting peers
        # across two lock instances.
        assert key in gr_runtime._game_session_create_locks, (
            "route_inactive short-circuit popped the create lock while a "
            "peer waiter was still parked on it; peers will desync onto "
            "distinct Lock instances and concurrent builds can race."
        )
        assert (
            gr_runtime._game_session_create_locks[key] is create_lock
        ), "registry must point at the SAME lock instance the waiter is on"
