"""Activity background task ownership across manager replacement and removal."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.activity.system_signals import SystemSignalCollector
from main_logic.activity.tracker import UserActivityTracker
from main_logic.core import LLMSessionManager


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _manager():
    manager = LLMSessionManager.__new__(LLMSessionManager)
    manager._idle_session_reset_task = None
    manager._activity_tracker = UserActivityTracker("Neko")
    return manager


async def test_retiring_one_manager_stops_its_heartbeat_only():
    manager = _manager()
    tracker = manager._activity_tracker
    other = UserActivityTracker("Other")
    tracker.set_context_prompt_callback(AsyncMock())
    tracker.set_narration_suppressed_check(lambda: False)
    tracker.ensure_activity_guess_loop_started()
    other.ensure_activity_guess_loop_started()
    old, live = tracker._activity_guess_loop_task, other._activity_guess_loop_task
    try:
        await asyncio.sleep(0)
        manager.shutdown()
        manager.shutdown()
        tracker.ensure_activity_guess_loop_started()
        await asyncio.sleep(0)
        assert old.done()
        assert tracker._activity_guess_loop_task is None
        assert tracker._on_context_prompt is None
        assert tracker._narration_suppressed_check is None
        assert not live.done()
    finally:
        old.cancel()
        live.cancel()
        await asyncio.gather(old, live, return_exceptions=True)


async def test_manager_retired_during_collector_start_cannot_restart_its_heartbeat():
    manager = _manager()
    tracker = manager._activity_tracker
    entered = asyncio.Event()
    gate = asyncio.Event()

    async def start():
        entered.set()
        await gate.wait()

    tracker._collector = SimpleNamespace(start=start, stop=AsyncMock())
    starting = asyncio.create_task(tracker._ensure_collector_started())
    await asyncio.wait_for(entered.wait(), timeout=2)
    manager.shutdown()
    gate.set()
    await starting
    try:
        assert tracker._activity_guess_loop_task is None
        tracker._collector.stop.assert_not_called()
    finally:
        task = tracker._activity_guess_loop_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_shutdown_cancels_enrichment_and_rejects_late_work(monkeypatch):
    tracker = _manager()._activity_tracker
    monkeypatch.setattr("main_logic.activity.tracker._privacy_mode_active", lambda: False)
    tracker._user_msg_buffer.append((1, "hello"))
    tracker._conv_seq += 1
    monkeypatch.setattr(tracker, "_do_open_threads_compute", lambda lang: asyncio.sleep(600))
    monkeypatch.setattr(tracker, "_run_topic_candidates_if_ready", lambda **kw: asyncio.sleep(600))
    tracker.kickoff_open_threads_compute()
    tracker._process_topic_candidates_if_ready(lang="en", now=1)
    tasks = tracker._open_threads_task, tracker._topic_candidate_task
    try:
        await asyncio.sleep(0)
        tracker.shutdown()
        tracker.kickoff_open_threads_compute()
        tracker._process_topic_candidates_if_ready(lang="en", now=2)
        await asyncio.sleep(0)
        assert all(task.done() for task in tasks)
        assert tracker._topic_candidate_task is tracker._open_threads_task is None
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_removed_character_cannot_keep_an_idle_loop_alive(monkeypatch):
    from app.main_server import character_runtime, voice_identity_runtime

    manager = _manager()
    idle = manager._idle_session_reset_task = asyncio.create_task(asyncio.sleep(600))
    role = SimpleNamespace(
        websocket_lock=asyncio.Lock(), session_manager=manager,
        sync_message_queue=asyncio.Queue(), sync_task=None,
    )
    monkeypatch.setitem(character_runtime.role_state, "Neko", role)
    unregister = AsyncMock()
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", unregister)
    try:
        await character_runtime._unregister_and_cleanup_character_slot("Neko")
        manager._ensure_idle_session_reset_loop()
        await asyncio.sleep(0)
        unregister.assert_awaited_once_with(manager)
        assert "Neko" not in character_runtime.role_state
        assert idle.done()
        assert manager._idle_session_reset_task is None
    finally:
        idle.cancel()
        await asyncio.gather(idle, return_exceptions=True)
        manager.shutdown()


async def test_replacement_slot_survives_old_voice_unregistration(monkeypatch):
    from app.main_server import character_runtime, voice_identity_runtime

    manager = _manager()
    role = SimpleNamespace(
        websocket_lock=asyncio.Lock(), session_manager=manager,
        sync_message_queue=asyncio.Queue(), sync_task=None,
    )
    replacement = SimpleNamespace(session_manager=_manager(), sync_message_queue=asyncio.Queue())
    monkeypatch.setitem(character_runtime.role_state, "Neko", role)

    async def replace(old):
        assert old is manager
        character_runtime.role_state["Neko"] = replacement

    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", replace)
    await character_runtime._unregister_and_cleanup_character_slot("Neko")
    assert character_runtime.role_state.get("Neko") is replacement
    assert manager._activity_tracker._closed
    assert not replacement.session_manager._activity_tracker._closed


@pytest.mark.parametrize("operation", ["start", "stop"])
async def test_collector_serializes_operations_during_initial_tick(monkeypatch, operation):
    collector = SystemSignalCollector()
    entered = asyncio.Event()
    release = asyncio.Event()
    polls = []

    async def tick():
        entered.set()
        await release.wait()

    async def poll():
        polls.append(asyncio.current_task())
        await asyncio.Event().wait()

    monkeypatch.setattr(collector, "_tick", AsyncMock(side_effect=tick))
    monkeypatch.setattr(collector, "_run", poll)
    first = asyncio.create_task(collector.start())
    await asyncio.wait_for(entered.wait(), timeout=2)
    second = asyncio.create_task(getattr(collector, operation)())
    await asyncio.sleep(0)
    release.set()
    try:
        await asyncio.wait_for(asyncio.gather(first, second), timeout=2)
        await asyncio.sleep(0)
        assert collector._tick.await_count == 1
        if operation == "start":
            assert polls == [collector._task]
        else:
            assert collector._task is None
            assert all(task.done() for task in polls)
    finally:
        await collector.stop()
        for task in polls:
            task.cancel()
        await asyncio.gather(*polls, return_exceptions=True)
