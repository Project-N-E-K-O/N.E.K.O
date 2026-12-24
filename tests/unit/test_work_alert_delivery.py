"""An earned work alert belongs to its timer, not to the reply length."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import install_work, runtime
from tests.unit.test_installed_work import _role, _say


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["brief", "leave", "stop", "replace", "quiet", "retire", "expire"])
async def test_due_alert_survives_only_unrelated_changes(monkeypatch, action):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(install_work, "selected", AsyncMock(return_value=True))
    now = 0.0
    original = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: original(owner, clock=lambda: now))
    translating = asyncio.Event()
    resume = asyncio.Event()

    async def wait_for_locale(func, *args):
        assert func is install_work._notice
        translating.set()
        await resume.wait()
        return "Focus done"

    monkeypatch.setattr(install_work, "asyncio", SimpleNamespace(
        create_task=asyncio.create_task, get_running_loop=asyncio.get_running_loop, to_thread=wait_for_locale,
    ))
    owner = _role()
    desk = owner.component("work")
    try:
        _say(owner, "/neko focus")
        await desk._pending
        now = desk.timer.read().deadline
        desk._elapsed()
        await asyncio.wait_for(translating.wait(), timeout=2)
        if action == "brief":
            _say(owner, "/neko length brief")
            assert desk.length == "brief"
        elif action == "leave":
            _say(owner, "/neko leisure")
        elif action == "stop":
            _say(owner, "/neko timer stop")
        elif action == "replace":
            _say(owner, "/neko focus")
            await desk._pending
        elif action == "quiet":
            desk.control("quiet", True)
        elif action == "retire":
            runtime.retire(owner.manager)
        else:
            now += 30
        resume.set()
        if action == "retire":
            with pytest.raises(asyncio.CancelledError):
                await desk._notify
        else:
            await desk._notify
        if action == "brief":
            desk._elapsed()
            owner.manager.send_status.assert_awaited_once_with("Focus done")
        else:
            owner.manager.send_status.assert_not_awaited()
    finally:
        resume.set()
        await owner.aclose()
