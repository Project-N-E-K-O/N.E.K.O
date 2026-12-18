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

"""Process and domain contracts for the visit runtime."""

from __future__ import annotations

import asyncio
import inspect
import typing
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.visit import room as old_room
from main_routers.visit_router import credentials, host_port, runtime, runtime_rx, runtime_talk, session_pool
from services.visit.runtime import finalize, history, ports, receive, room, scene, session, talk

pytestmark = pytest.mark.unit


def test_runtime_exports_are_the_same_objects_and_annotations_resolve():
    assert old_room.VisitRoom is room.VisitRoom
    assert old_room.LineRef is room.LineRef
    assert session_pool.VisitSession is history.VisitSession
    assert host_port.VisitHost is ports.VisitHost
    assert runtime.VisitRuntime is session.VisitRuntime
    assert runtime_rx.ReceiveMixin is receive.ReceiveMixin
    assert runtime_rx._HANDLERS is receive._HANDLERS
    assert runtime_talk.TalkMixin is talk.TalkMixin
    for mixin in (receive.ReceiveMixin, talk.TalkMixin, scene.CatSceneMixin, finalize.FinalizeMixin):
        assert issubclass(runtime.VisitRuntime, mixin)
    for module in (ports, session, receive, talk, scene, finalize, history, room):
        for obj in vars(module).values():
            if getattr(obj, "__module__", None) != module.__name__:
                continue
            if inspect.isfunction(obj):
                typing.get_type_hints(obj)
            elif inspect.isclass(obj):
                typing.get_type_hints(obj)
                for method in vars(obj).values():
                    if inspect.isfunction(method):
                        typing.get_type_hints(method)


def test_runtime_registry_and_shutdown_generation_stay_in_the_process(monkeypatch):
    # Patch after the application has installed all bindings. No registry or
    # generation is captured when a domain module is imported.
    live = {}
    recent = {}
    monkeypatch.setattr(runtime, "_runtimes", live)
    monkeypatch.setattr(runtime, "_by_visit", {})
    monkeypatch.setattr(runtime, "_uid_by_name", {})
    monkeypatch.setattr(runtime, "_recent", recent)
    monkeypatch.setattr(runtime, "_stopping", False)
    monkeypatch.setattr(runtime, "_stop_gen", 91)
    rt = SimpleNamespace(visit_id="v", lanlan_name="name", character_uid="cid", ended_at_mono=123)
    process = ports.process()
    gen = process.stop_generation()
    process.register(rt)
    assert live == {"name": rt}
    assert runtime.get_runtime_by_visit("v") is rt
    assert not process.stopped_since(gen)
    process.remember_recent(rt)
    process.unregister(rt)
    assert not live and runtime.get_runtime_by_visit("v") is None
    assert recent == {"v": rt}
    monkeypatch.setattr(runtime, "_stop_gen", 92)
    assert process.stopped_since(gen)


def test_runtime_transport_keeps_the_current_credentials_and_replay_window(monkeypatch):
    grant = Mock(return_value=object())
    verify = Mock(return_value=object())
    jti = object()
    monkeypatch.setattr(credentials, "VisitGrant", grant)
    monkeypatch.setattr(runtime_rx, "verify_identity_ticket", verify)
    monkeypatch.setattr(runtime_rx, "_JTI_WINDOW", jti)
    assert ports.transport().new_grant("credentials", direct=True) is grant.return_value
    grant.assert_called_once_with("credentials", direct=True)
    assert receive.ports().verify("ticket", expect_visit_id="room") is verify.return_value
    verify.assert_called_once_with("ticket", jti_window=jti, expect_visit_id="room")


@pytest.mark.asyncio
async def test_session_close_and_background_cleanup_remain_late_bound(monkeypatch):
    close = AsyncMock()
    monkeypatch.setattr(session_pool, "close_visit_session", close)
    monkeypatch.setattr(runtime_talk, "_LLM_SETTLE_S", 0.05)
    monkeypatch.setattr(runtime, "_SHUTDOWN_TASK_WAIT_S", 0.125)
    monkeypatch.setattr(runtime, "_outbox_cleanups", set())
    await talk.ports().close_session("session")
    close.assert_awaited_once_with("session")
    assert talk.ports().settle_timeout() == 0.05
    assert ports.timeouts().shutdown_step() == 0.125
    cleanup = asyncio.get_running_loop().create_future()
    ports.process().track_cleanup(cleanup)
    assert cleanup in runtime._outbox_cleanups
    cleanup.set_result(None)
    await asyncio.sleep(0)
    assert not runtime._outbox_cleanups


@pytest.mark.asyncio
async def test_simultaneous_kick_and_cancellation_do_not_flush_a_retired_session():
    waiting = asyncio.Event()

    class Kick(asyncio.Event):
        async def wait(self):
            waiting.set()
            return await super().wait()

    rt = SimpleNamespace(_kick_event=Kick(), _pump_stop=False, flush=AsyncMock())
    task = asyncio.create_task(session.VisitRuntime._pump_loop(rt))
    try:
        async with asyncio.timeout(2):
            await waiting.wait()
            rt._kick_event.set()
            rt._pump_stop = True
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        rt.flush.assert_not_awaited()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
