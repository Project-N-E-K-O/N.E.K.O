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

"""``ManagerHost``: the bounded waits on the ordinary session (main-turn interruption, family turn)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

from main_routers.visit_router import host_port
from main_routers.visit_router.host_port import ManagerHost
from utils.visit_route_state import VISIT_SOCKET_BOUND_ATTR


class _Session:
    def __init__(self, *, responding: bool = False, interrupt_s: float = 0.0) -> None:
        self._is_responding = responding
        self._interrupt_s = interrupt_s

    async def handle_interruption(self) -> None:
        await asyncio.sleep(self._interrupt_s)


def _host(session: _Session) -> ManagerHost:
    return ManagerHost("Host", SimpleNamespace(session=session))


def test_cat_admission_only_ignores_goodbye_silence():
    mgr = SimpleNamespace(
        _is_voice_session_active_or_starting=lambda: False,
        is_goodbye_silent=lambda: True,
        is_hot_swap_imminent=False,
        _starting_session_count=0,
    )
    host = ManagerHost("Host", mgr)
    assert host.precondition_failure() == "goodbye_silent"
    assert host.precondition_failure(allow_goodbye_silent=True) is None

    mgr.is_hot_swap_imminent = True
    assert host.precondition_failure(allow_goodbye_silent=True) == "busy"
    mgr._is_voice_session_active_or_starting = lambda: True
    assert host.precondition_failure(allow_goodbye_silent=True) == "voice_session_active"


async def test_main_turn_interruption_has_one_deadline_for_both_stages(monkeypatch):
    monkeypatch.setattr(host_port, "_TURN_IDLE_POLL_S", 0.02)
    # Interruption itself consumes most of the deadline while the turn never ends: total duration remains bounded by timeout, not interruption plus another full timeout
    session = _Session(responding=True, interrupt_s=0.3)
    started = time.monotonic()
    assert await _host(session).interrupt_main_turn(0.4) is False
    assert time.monotonic() - started < 0.55


async def test_main_turn_interruption_that_ignores_cancellation_is_abandoned_in_time():
    release = asyncio.Event()

    class _Stubborn(_Session):
        async def handle_interruption(self) -> None:
            while not release.is_set():               # Ignore cancellation (for example, gather a child task that refuses to stop)
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

    try:
        started = time.monotonic()
        result = await asyncio.wait_for(_host(_Stubborn(responding=True)).interrupt_main_turn(0.2), 3)
        assert result is False                        # Reject as busy at the deadline without waiting for it to actually stop
        assert time.monotonic() - started < 0.6
        from main_routers.visit_router import host_port

        assert host_port.abandoned_interrupts()       # The abandoned interruption remains registered, so stop_all can collect it during shutdown
    finally:
        release.set()
        await asyncio.sleep(0.05)


async def test_an_interruption_still_running_after_its_caller_is_cancelled_is_registered():
    release, started = asyncio.Event(), asyncio.Event()

    class _Stubborn(_Session):
        async def handle_interruption(self) -> None:
            started.set()
            while not release.is_set():               # Continue cleanup after cancellation, without ending immediately
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

    try:
        calling = asyncio.ensure_future(_host(_Stubborn(responding=True)).interrupt_main_turn(5))
        await asyncio.wait_for(started.wait(), 2)
        calling.cancel()                              # Visit invalidated: caller cancelled
        await asyncio.gather(calling, return_exceptions=True)
        assert host_port.abandoned_interrupts()       # The ongoing interruption remains registered, so stop_all can collect it during shutdown
    finally:
        release.set()
        await asyncio.sleep(0.05)


async def test_main_turn_interruption_is_cancelled_with_its_caller():
    cancelled = asyncio.Event()

    class _Slow(_Session):
        async def handle_interruption(self) -> None:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    caller = asyncio.ensure_future(_host(_Slow(responding=True)).interrupt_main_turn(5.0))
    await asyncio.sleep(0.05)
    caller.cancel()                                   # Visit invalidated: credential task cancelled
    await asyncio.gather(caller, return_exceptions=True)
    await asyncio.wait_for(cancelled.wait(), 1)       # Cancel the interruption task too, so it no longer interrupts the user's conversation


async def test_main_turn_interruption_goes_through_the_turn_closing_helper():
    session = _Session(responding=True)
    used = []

    async def interrupt_offline_reply(sess):
        used.append(sess)
        sess._is_responding = False
        return True

    host = ManagerHost("Host", SimpleNamespace(session=session, _interrupt_offline_reply=interrupt_offline_reply))
    assert await host.interrupt_main_turn(1.0) is True
    assert used == [session]                          # Use the manager's finalization method to close the interrupted round


async def test_the_interrupted_turns_wrap_up_is_held_until_the_visit_hands_back():
    session = _Session(responding=True)
    settled = []

    class _Mgr:
        def __init__(self):
            self.session = session
            self._reply_setup_depth = 0
            self._turn_wrap_up_owed = False

        async def _interrupt_offline_reply(self, sess):
            assert self._reply_setup_depth == 1           # Hold before interrupting so even the interrupted task's completion cannot finalize it
            sess._is_responding = False
            self._turn_wrap_up_owed = True                # Interruption takes over finalization, leaving one pending obligation
            return True

        async def _settle_owed_turn_wrap_up(self):
            if self._reply_setup_depth > 0:               # Match the real implementation: do not finalize while held
                return
            settled.append(True)
            self._turn_wrap_up_owed = False

        def _fire_task(self, coro):
            return asyncio.ensure_future(coro)

    mgr = _Mgr()
    host = ManagerHost("Host", mgr)
    assert await host.interrupt_main_turn(1.0) is True
    await mgr._settle_owed_turn_wrap_up()                 # Session idle during admission: no catch-up work (no generation change or callback release)
    assert settled == [] and mgr._reply_setup_depth == 1
    host.release_turn_wrap_up()                           # Hand ordinary conversation back after the visit
    await asyncio.sleep(0)
    assert settled == [True] and mgr._reply_setup_depth == 0
    mgr._reply_setup_depth = 1                            # At this point the user's typed turn holds its own share
    host.release_turn_wrap_up()                           # Release only once; do not subtract someone else's share
    assert mgr._reply_setup_depth == 1


async def test_an_owed_wrap_up_is_held_even_when_no_reply_is_running():
    settled = []

    async def settle():
        settled.append(True)

    mgr = SimpleNamespace(session=_Session(responding=False), _reply_setup_depth=0, _turn_wrap_up_owed=True,
                          _settle_owed_turn_wrap_up=settle, _fire_task=asyncio.ensure_future)
    host = ManagerHost("Host", mgr)
    assert await host.interrupt_main_turn(1.0) is True
    assert mgr._reply_setup_depth == 1                    # Also hold the earlier pending obligation, whose session is not yet idle, during admission
    assert settled == []                                  # Do not finalize while held
    host.release_turn_wrap_up()                           # Hand back ordinary conversation: release and finalize
    await asyncio.sleep(0)
    assert mgr._reply_setup_depth == 0 and settled == [True]


async def test_family_turn_wait_covers_a_reply_that_starts_late(monkeypatch):
    monkeypatch.setattr(host_port, "_TURN_IDLE_POLL_S", 0.02)
    session = _Session(responding=False)

    async def family_turn() -> None:
        await asyncio.sleep(0.15)                    # Input arrived; the response starts later
        session._is_responding = True
        await asyncio.sleep(0.25)
        session._is_responding = False

    turn = asyncio.ensure_future(family_turn())
    started = time.monotonic()
    await _host(session).wait_turn_idle(5.0, start_window=1.0)
    elapsed = time.monotonic() - started
    await asyncio.gather(turn)
    assert 0.35 <= elapsed < 2.5                      # Wait until this turn truly finishes


async def test_family_turn_wait_gives_up_when_no_reply_starts(monkeypatch):
    from tests.fake_clock import patch_module_asyncio

    monkeypatch.setattr(host_port, "_TURN_IDLE_POLL_S", 0.02)
    started = time.monotonic()
    await _host(_Session(responding=False)).wait_turn_idle(5.0, start_window=0.2)
    assert 0.15 <= time.monotonic() - started < 2.5

    sleep_calls = 0

    async def _forbid_sleep(_delay: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        raise AssertionError("wait_turn_idle without start_window must return immediately")

    patch_module_asyncio(monkeypatch, host_port, sleep=_forbid_sleep)
    started = time.monotonic()
    await _host(_Session(responding=False)).wait_turn_idle(5.0)
    assert sleep_calls == 0
    assert time.monotonic() - started < 1.0           # No start grace window: return immediately when idle


# The bounded-write tests below check *which* bound ended a stuck write instead of timing the call:
# a wall-clock budget fails whenever the CI runner pauses the process for a few seconds (#4098).
# Generous on purpose: it only stops a broken (unbounded) write from hanging the test.
_HANG_GUARD_S = 30


class _Stuck:
    """A page write that never completes (page-socket backpressure); counts calls and cancellations."""

    def __init__(self) -> None:
        self.calls = 0
        self.cancelled = 0

    async def __call__(self, *args, **kwargs):
        self.calls += 1
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise


class _BoundSocket:
    """A display socket that passed ``visit_bind``; ``send_json`` is the stuck write."""

    client_state = None

    def __init__(self, send_json: _Stuck) -> None:
        setattr(self, VISIT_SOCKET_BOUND_ATTR, True)
        self.send_json = send_json


class _AsyncioWithRecordedWaits:
    """``asyncio`` as host_port sees it, with ``wait_for`` recording the timeout each wait used."""

    def __init__(self) -> None:
        self.timeouts: list = []

    async def wait_for(self, aw, timeout):
        self.timeouts.append(timeout)
        return await asyncio.wait_for(aw, timeout)

    def __getattr__(self, name):
        return getattr(asyncio, name)


def _recorded_frame_waits(monkeypatch) -> _AsyncioWithRecordedWaits:
    monkeypatch.setattr(host_port, "_FRAME_TIMEOUT_S", 0.05)
    recorded = _AsyncioWithRecordedWaits()
    monkeypatch.setattr(host_port, "asyncio", recorded)
    return recorded


async def test_status_writes_are_bounded_like_frames(monkeypatch):
    waits = _recorded_frame_waits(monkeypatch)
    write = _Stuck()
    host = ManagerHost("Host", SimpleNamespace(websocket=_BoundSocket(write)))
    assert await asyncio.wait_for(host.send_status("VISIT_E_BUSY"), _HANG_GUARD_S) is False
    assert (write.calls, write.cancelled) == (1, 1)   # The frame bound gave up on the write
    assert waits.timeouts == [0.05]                    # ...and it is the frame bound, not a longer one


async def test_mirror_and_chat_block_writes_are_bounded(monkeypatch):
    waits = _recorded_frame_waits(monkeypatch)
    mirror, write = _Stuck(), _Stuck()
    host = ManagerHost("Host", SimpleNamespace(mirror_assistant_output=mirror, websocket=_BoundSocket(write)))
    await asyncio.wait_for(host.mirror_assistant_output("我回来啦。", metadata={}, request_id="r"), _HANG_GUARD_S)
    blocks = [{"type": "chips", "choices": []}]
    assert await asyncio.wait_for(host.render_chat_blocks(blocks, request_id="r", source_name="s"), _HANG_GUARD_S) is False
    assert (mirror.calls, mirror.cancelled) == (1, 1)
    assert (write.calls, write.cancelled) == (1, 1)
    assert waits.timeouts == [0.05, 0.05]
    # Nothing to render: no frame is written at all
    assert await host.render_chat_blocks([], request_id="r", source_name="s") is False
    assert write.calls == 1


async def test_session_start_answers_are_bounded(monkeypatch):
    waits = _recorded_frame_waits(monkeypatch)
    started, failed = _Stuck(), _Stuck()               # The page does not receive
    host = ManagerHost("Host", SimpleNamespace(send_session_started=started, send_session_failed=failed))
    await asyncio.wait_for(host.ack_text_session("r1"), _HANG_GUARD_S)
    await asyncio.wait_for(host.fail_session("audio", "r2"), _HANG_GUARD_S)
    assert (started.calls, started.cancelled) == (1, 1)
    assert (failed.calls, failed.cancelled) == (1, 1)
    assert waits.timeouts == [0.05, 0.05]


def test_family_spoke_reads_only_real_user_input():
    # Echoes / empty transcripts / start_session all refresh last_user_activity_time; 'user speaks first' must recognize only genuine input
    mgr = SimpleNamespace(last_user_activity_time=200.0, last_user_message_time=100.0)
    assert ManagerHost("Host", mgr).last_user_input() == 100.0
    assert ManagerHost("Host", SimpleNamespace(last_user_activity_time=200.0)).last_user_input() == 0.0


async def test_speech_warm_up_starts_the_tts_pipeline():
    calls = []

    async def ensure_tts_pipeline_alive():
        calls.append(1)

    await ManagerHost("Host", SimpleNamespace(ensure_tts_pipeline_alive=ensure_tts_pipeline_alive)).warm_speech()
    assert calls == [1]


async def test_speech_warm_up_never_raises():
    async def ensure_tts_pipeline_alive():
        raise RuntimeError("tts capacity")

    await ManagerHost("Host", SimpleNamespace(ensure_tts_pipeline_alive=ensure_tts_pipeline_alive)).warm_speech()
    await ManagerHost("Host", SimpleNamespace()).warm_speech()      # A manager without the entry point: nothing to warm
