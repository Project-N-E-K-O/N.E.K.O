"""Existing desk ingress, a controllable clock and local sockets only."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import actions, install_work, runtime
from tests.unit.test_installed_work import _role, _say


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    now = [0.0]
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now[0]))
    owner = _role()
    yield owner, owner.component("work"), now
    runtime.retire(owner.manager)


def test_pause_survives_unrelated_feedback_and_has_local_release(desk):
    owner, work, now = desk
    _say(owner, "/neko leisure")
    _say(owner, "先别主动找我")
    now[0] = 20
    _say(owner, "希望你主动多找我聊天")
    _say(owner, "/neko length expanded")
    assert work.read()["initiative"] == "quiet"
    assert work.read()["length"] == "expanded"
    assert not actions.capture(owner.manager, "test", source="ambient").allowed()
    assert actions.capture(owner.manager, "test", source="reminder").allowed()
    _say(owner, "/neko proactive resume")
    assert work.read()["initiative"] == "active"
    assert work.read()["length"] == "expanded"
    work.control("quiet", True)
    _say(owner, "/neko proactive resume")
    assert work.read()["initiative"] == "quiet"
    _say(owner, "/neko quiet off")
    assert work.read()["initiative"] != "quiet"


@pytest.mark.asyncio
async def test_superseded_start_cannot_overwrite_work_or_misreport_prior_timer(desk, monkeypatch):
    owner, work, now = desk
    _say(owner, "/neko focus")
    await work._pending
    now[0] = 15
    previous = work.timer.interval()
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=False))
    read = _say(owner, "/neko focus")
    await work._pending
    assert json.loads(read())["timer_request"] == "not_started"
    assert work.timer.interval() == previous
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    _say(owner, "/neko rest")
    _say(owner, "How much longer?")
    await work._pending
    assert work.timer.interval() == previous


@pytest.mark.asyncio
async def test_pause_optional_speech_does_not_cancel_promised_alert(desk):
    owner, work, now = desk
    _say(owner, "/neko focus")
    await work._pending
    now[0] = 1490
    _say(owner, "/neko timer pause")
    now[0] += 100
    assert work.timer.read().remaining_s == 10
    _say(owner, "/neko timer resume")
    _say(owner, "/neko proactive pause")
    now[0] += 10
    work._elapsed()
    await work._notify
    owner.manager.send_status.assert_awaited_once()


def test_reading_or_question_never_claims_a_command(desk, monkeypatch):
    owner, work, _ = desk
    capture = actions.capture
    calls = []

    def tracked(*args, **kwargs):
        calls.append(kwargs.get("source", "user"))
        return capture(*args, **kwargs)

    monkeypatch.setattr(actions, "capture", tracked)
    _say(owner, "/neko leisure")
    assert calls == ["user"]
    _say(owner, "/neko timer")
    _say(owner, "你回复太长了吗？")
    _say(owner, "/neko work", "voice")
    _say(owner, "工作好累")
    assert calls == ["user"]
    assert work.read()["mode"] == "leisure"
    _say(owner, "先别打扰我")
    assert calls == ["user", "user"]


@pytest.mark.asyncio
@pytest.mark.parametrize("start", [0.0, 8102.2])
async def test_socket_snapshot_temporary_silence_and_release_without_new_input(desk, start):
    owner, work, now = desk
    now[0] = start
    ws = owner.manager.websocket = SimpleNamespace(send_json=AsyncMock())
    await install_work.send_action_state(owner.manager, ws)
    _say(owner, "/neko leisure")
    _say(owner, "先别打扰我")
    await asyncio.sleep(0)
    _say(owner, "/neko length brief")
    assert [call.args[0] for call in ws.send_json.await_args_list] == [
        {"type": "role_action_state", "lanlan_name": "a", "quiet": value}
        for value in (False, True)
    ]
    reconnect = owner.manager.websocket = SimpleNamespace(send_json=AsyncMock())
    await install_work.send_action_state(owner.manager, reconnect)
    assert reconnect.send_json.await_args.args[0]["quiet"] is True
    now[0] = start + 90
    work._quiet_wake._run()
    await asyncio.sleep(0)
    assert reconnect.send_json.await_args.args[0]["quiet"] is False
    assert ws.send_json.await_count == 2
    assert work._quiet_wake is None


@pytest.mark.asyncio
async def test_subsequent_reload_invalidates_uncommitted_timer_request(desk):
    owner, work, _ = desk
    _say(owner, "/neko focus")
    owner.manager._reload_generation = 1
    await work._pending
    assert not work.timer.timer_in_use() and work.mode is None


@pytest.mark.asyncio
async def test_role_snapshot_uses_main_ws_on_open_and_reconnect(monkeypatch):
    from tests.unit.test_terminal_control import _Manager, _LiveSocket, _close, _connect, _install, _until

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    manager = _Manager()
    manager.lanlan_name = "Lan"
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    _install(monkeypatch, manager)
    owner = runtime.get_runtime(manager)
    try:
        for quiet in (False, True):
            socket = _LiveSocket("tid-a", "pid-a")
            task = _connect(socket)
            try:
                def snapshots():
                    return [frame for frame in socket.frames() if frame.get("type") == "role_action_state"]

                await _until(snapshots)
                expected = {"type": "role_action_state", "lanlan_name": "Lan", "quiet": quiet}
                assert snapshots() == [expected]
                if not quiet:
                    _say(owner, "/neko proactive pause")
                    await _until(lambda: len(snapshots()) >= 2)
                    assert snapshots() == [expected, {**expected, "quiet": True}]
            finally:
                await _close((socket, task))
    finally:
        await owner.aclose()
