"""A live session follows the saved "disable TTS" switch (``schedule_tts_switch_follow``).

The switch is saved by ``POST /api/config/tts_mute`` (the mute of her voice).
These tests drive the real follower of ``TtsLifecycleMixin`` against a small
stand-in manager: the cooldown (switched back within it, nothing is rebuilt),
the turn boundary (nothing is rebuilt while a reply is under way), and that
the conversation session itself is left alone.
"""

from __future__ import annotations

import asyncio
from queue import Queue

from main_logic.core.lifecycle import LifecycleMixin
from main_logic.core.tts_lifecycle import TtsLifecycleMixin
from main_logic.omni_offline_client import OmniOfflineClient

COOLDOWN = 0.15
SETTLE = 0.05
POLL = 0.01


class _FakeThread:
    def __init__(self):
        self.stopped = False

    def is_alive(self):
        return not self.stopped

    def join(self, timeout=None):
        self.stopped = True


class _Config:
    def __init__(self, disabled):
        self.disabled = disabled
        # Run on the event loop while the config is being read (after the value is taken).
        self.on_read = None
        self.loop = None
        # How many reads fail before they succeed.
        self.failures = 0
        self.strict_reads = 0

    def get_core_config(self, *, strict=False):
        # Called in a worker thread (asyncio.to_thread).
        self.strict_reads += bool(strict)
        if self.failures:
            self.failures -= 1
            raise OSError("core_config.json is locked")
        value = self.disabled
        if self.on_read is not None:
            # Queued before the read's own completion, so it runs first.
            self.loop.call_soon_threadsafe(self.on_read)
        return {"DISABLE_TTS": value}


class _Manager(TtsLifecycleMixin):
    """What the follower reads and calls of the session manager."""

    def __init__(self, *, worker_disabled=False, saved_disabled=False, use_tts=True, session=None):
        self.lanlan_name = "Test"
        self._config_manager = _Config(saved_disabled)
        self.session = session if session is not None else object()
        self.is_active = True
        self.is_starting = False
        self.use_tts = use_tts
        self.pending_session = None
        self.pending_use_tts = None
        self._pending_tts_disabled = None
        self.final_swap_task = None
        self.is_hot_swap_imminent = False
        self.background_preparation_task = None
        self.tts_pending_chunks = []
        self.tts_handler_task = None
        self._tts_switch_follow_task = None
        self._tts_switch_quiet_until = 0.0
        self._tts_switch_requests = 0
        # A reply (or its audio) under way.
        self.busy = False
        # (saved switch, busy) at each rebuild of the worker.
        self.rebuilds = []
        # Called while a worker is being rebuilt.
        self.on_rebuild = None
        # False: the new worker waits for the old one to exit (capacity recovery).
        self.start_at_once = True
        self.ended = 0
        self.sent = []
        self._install_worker(worker_disabled)

    def _install_worker(self, disabled):
        self.tts_thread = _FakeThread()
        self.tts_request_queue = Queue()
        self.tts_response_queue = Queue()
        self._tts_runtime_key = ("disabled",) if disabled else ("provider", "voice")

    def _can_release_proactive(self):
        return not self.busy

    async def ensure_tts_pipeline_alive(self, *, deadline=None):
        # As _start_tts_thread: a fresh worker built from the saved switch.
        self.rebuilds.append((self._config_manager.disabled, self.busy))
        if not self.start_at_once:
            return
        self._install_worker(self._config_manager.disabled)
        if self.on_rebuild is not None:
            self.on_rebuild()

    async def end_session(self, *args, **kwargs):
        self.ended += 1

    def worker_disabled(self):
        return self._tts_runtime_key == ("disabled",)

    def follow(self):
        return self.schedule_tts_switch_follow(cooldown=COOLDOWN, settle=SETTLE, poll=POLL)


async def _finish(task, timeout=3.0):
    await asyncio.wait_for(asyncio.shield(task), timeout)


def _run(coro):
    return asyncio.run(coro)


def test_muted_then_unmuted_within_cooldown_rebuilds_nothing():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        task = mgr.follow()
        await asyncio.sleep(COOLDOWN / 3)
        mgr._config_manager.disabled = False
        assert mgr.follow() is task  # one follower, its cooldown started again
        await _finish(task)
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == []
    assert not mgr.worker_disabled()


def test_stable_mute_rebuilds_once_at_the_turn_boundary():
    async def scenario():
        session = object()
        mgr = _Manager(worker_disabled=False, saved_disabled=True, session=session)
        mgr.busy = True  # a reply is being spoken when the cooldown ends
        task = mgr.follow()
        await asyncio.sleep(COOLDOWN + SETTLE * 4)
        assert mgr.rebuilds == []  # nothing cut while the reply is under way
        mgr.busy = False
        await _finish(task)
        return mgr, session

    mgr, session = _run(scenario())
    assert mgr.rebuilds == [(True, False)]
    assert mgr.worker_disabled()
    # The conversation session is kept: no reset, nothing sent to the page.
    assert mgr.session is session
    assert mgr.ended == 0 and mgr.sent == []


def test_unmute_restores_the_worker_the_same_way():
    async def scenario():
        mgr = _Manager(worker_disabled=True, saved_disabled=False)
        await _finish(mgr.follow())
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == [(False, False)]
    assert not mgr.worker_disabled()
    # An unreadable file must fail the read, not pass for "not disabled".
    assert mgr._config_manager.strict_reads == 1


def test_request_while_waiting_starts_the_cooldown_again():
    async def scenario():
        loop = asyncio.get_running_loop()
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        task = mgr.follow()
        await asyncio.sleep(COOLDOWN * 0.8)
        second = loop.time()
        mgr.follow()
        await _finish(task)
        return mgr, loop.time() - second

    mgr, waited = _run(scenario())
    assert mgr.rebuilds == [(True, False)]
    assert waited >= COOLDOWN


def test_request_during_a_rebuild_is_followed_too():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)

        def unmute_again():
            mgr.on_rebuild = None
            mgr._config_manager.disabled = False
            assert mgr.follow() is task  # the follower is still running

        mgr.on_rebuild = unmute_again
        task = mgr.follow()
        await _finish(task)
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == [(True, False), (False, False)]
    assert not mgr.worker_disabled()


def test_request_while_the_config_is_read_waits_its_own_cooldown():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)

        def unmute_meanwhile():
            # The follower has taken "muted"; the user unmutes before it applies that.
            mgr._config_manager.on_read = None
            mgr._config_manager.disabled = False
            mgr.follow()

        mgr._config_manager.loop = asyncio.get_running_loop()
        mgr._config_manager.on_read = unmute_meanwhile
        await _finish(mgr.follow())
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == []
    assert not mgr.worker_disabled()


def test_waits_for_a_pending_session_being_prepared():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        preparing = asyncio.Event()
        mgr.background_preparation_task = asyncio.create_task(preparing.wait())
        task = mgr.follow()
        await asyncio.sleep(COOLDOWN + SETTLE * 4)
        assert mgr.rebuilds == []
        # The preparation began before the switch was saved: built with the summary on.
        pending = OmniOfflineClient.__new__(OmniOfflineClient)
        pending.enable_long_response_summary = True
        mgr.pending_session = pending
        mgr.pending_use_tts = True
        preparing.set()
        await _finish(task)
        return mgr, pending

    mgr, pending = _run(scenario())
    assert mgr.rebuilds == [(True, False)]
    assert pending.enable_long_response_summary is False


def test_a_failure_is_retried_once_after_a_cooldown():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr._config_manager.failures = 1
        await _finish(mgr.follow())
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == [(True, False)]
    assert mgr.worker_disabled()


def test_a_second_failure_gives_up():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr._config_manager.failures = 5
        task = mgr.follow()
        await _finish(task)
        return mgr, task

    mgr, task = _run(scenario())
    assert task.exception() is None
    assert mgr._config_manager.failures == 3
    assert mgr.rebuilds == []


def test_worker_left_to_the_capacity_recovery_is_not_reported_rebuilt():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr.start_at_once = False
        old_runtime = mgr._snapshot_tts_runtime()
        rebuilt = await mgr._apply_tts_switch_to_live_session(True)
        return rebuilt, old_runtime

    rebuilt, old_runtime = _run(scenario())
    assert rebuilt is False
    assert old_runtime.retired


def test_idle_must_hold_for_the_settle_time():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        task = mgr.schedule_tts_switch_follow(cooldown=0.0, settle=0.3, poll=POLL)
        # Idle only in short gaps (audio about to start): never long enough.
        for _ in range(5):
            mgr.busy = False
            await asyncio.sleep(0.1)
            mgr.busy = True
            await asyncio.sleep(0.06)
        assert mgr.rebuilds == []
        mgr.busy = False
        await _finish(task)
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == [(True, False)]


def test_waits_for_queued_tts_text_swap_and_start():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr.tts_request_queue.put(("sid", "text"))
        task = mgr.follow()
        await asyncio.sleep(COOLDOWN + SETTLE * 4)
        assert mgr.rebuilds == []
        mgr.tts_request_queue.get_nowait()
        mgr.is_hot_swap_imminent = True
        await asyncio.sleep(SETTLE * 4)
        assert mgr.rebuilds == []
        mgr.is_hot_swap_imminent = False
        mgr.is_starting = True
        await asyncio.sleep(SETTLE * 4)
        assert mgr.rebuilds == []
        mgr.is_starting = False
        await _finish(task)
        return mgr

    mgr = _run(scenario())
    assert len(mgr.rebuilds) == 1


def test_text_sessions_follow_the_summary_switch():
    async def scenario():
        session = OmniOfflineClient.__new__(OmniOfflineClient)
        session.enable_long_response_summary = True
        pending = OmniOfflineClient.__new__(OmniOfflineClient)
        pending.enable_long_response_summary = True
        mgr = _Manager(worker_disabled=False, saved_disabled=True, session=session)
        mgr.pending_session = pending
        mgr.pending_use_tts = True
        mgr._pending_tts_disabled = False
        await _finish(mgr.follow())
        muted = (session.enable_long_response_summary, pending.enable_long_response_summary,
                 mgr._pending_tts_disabled)
        mgr._config_manager.disabled = False
        await _finish(mgr.follow())
        unmuted = (session.enable_long_response_summary, pending.enable_long_response_summary,
                   mgr._pending_tts_disabled)
        return mgr, muted, unmuted

    mgr, muted, unmuted = _run(scenario())
    assert muted == (False, False, True)
    assert unmuted == (True, True, False)
    assert mgr.rebuilds == [(True, False), (False, False)]


def test_native_voice_session_is_left_alone():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True, use_tts=False)
        await _finish(mgr.follow())
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == []


def test_no_session_up_does_nothing():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr.session = None
        mgr.is_active = False
        await _finish(mgr.follow())
        return mgr

    mgr = _run(scenario())
    assert mgr.rebuilds == []
    assert not mgr.worker_disabled()


def test_retired_worker_gets_shutdown():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        old_runtime = mgr._snapshot_tts_runtime()
        await _finish(mgr.follow())
        return mgr, old_runtime

    mgr, old_runtime = _run(scenario())
    assert old_runtime.retired and old_runtime.shutdown_sent
    assert mgr._snapshot_tts_runtime() is not old_runtime


def test_shutdown_cancels_a_follower_in_its_cooldown():
    async def scenario():
        mgr = _Manager(worker_disabled=False, saved_disabled=True)
        mgr._idle_session_reset_task = None
        task = mgr.follow()
        LifecycleMixin.shutdown(mgr)
        await asyncio.sleep(0.02)
        return mgr, task

    mgr, task = _run(scenario())
    assert task.cancelled()
    assert mgr._tts_switch_follow_task is None
    assert mgr.rebuilds == []
