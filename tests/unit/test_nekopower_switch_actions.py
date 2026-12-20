"""NekoPower confirmation races at the real card, panel and receipt entrypoints."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest

from config.prompts.prompts_nekopower_enable import ENABLE_REPORT_FAILED, ENABLE_FAILURE_REASONS
from main_logic import nekopower_enable as cards
from main_logic.core.tool_calling import ToolCallingMixin
from main_routers import agent_router as router

pytestmark = pytest.mark.unit


class Manager(ToolCallingMixin):
    def __init__(self, name):
        self.lanlan_name = name
        self.user_language = "zh"
        self.agent_flags = {"agent_enabled": False}
        self.websocket = SimpleNamespace(send_json=AsyncMock())
        self.tasks = []
        self.reports = []
        self.submit_proactive_callback = self.reports.append
        self.renew_session_now = AsyncMock(return_value=True)

    def _fire_task(self, coro):
        task = asyncio.create_task(coro)
        self.tasks.append(task)
        return task

    def update_agent_flags(self, flags):
        self.agent_flags.update(flags)

    async def ask(self):
        await self._handle_enable_nekopower_call({})
        question = cards.waiting_card(self.lanlan_name)
        assert question
        return question

    async def agree(self, question):
        return await router.proxy_commission_answer(
            cards.task_id_for(self.lanlan_name), {"question_id": question, "choice": "yes"},
        )

    async def panel(self, enabled):
        request = SimpleNamespace(json=AsyncMock(return_value={
            "command": "set_agent_enabled", "enabled": enabled, "lanlan_name": self.lanlan_name,
        }))
        response = await router.post_agent_command(request)
        assert response["success"]


@pytest.fixture
async def switches(monkeypatch):
    cards.reset_for_tests()
    a, b = Manager("A"), Manager("B")
    managers = {"A": a, "B": b}
    client = SimpleNamespace(post=AsyncMock(return_value=httpx.Response(200, json={"success": True})))
    monkeypatch.setattr(router, "_get_http_client", lambda: client)
    monkeypatch.setattr(router, "get_session_manager", lambda: managers)
    monkeypatch.setattr(router, "get_config_manager", lambda: SimpleNamespace(is_agent_free=lambda: True))
    yield a, b, client.post
    for manager in (a, b):
        for task in manager.tasks:
            task.cancel()
        await asyncio.gather(*manager.tasks, return_exceptions=True)
    cards.reset_for_tests()


@pytest.mark.parametrize("during_close", [False, True])
@pytest.mark.parametrize("other_role", [False, True])
async def test_manual_off_supersedes_a_waiting_or_already_clicked_card(switches, during_close, other_role):
    a, b, post = switches
    question = await a.ask()
    panel = b if other_role else a

    async def close(frame):
        assert frame["question"] is None
        await panel.panel(False)

    if during_close:
        a.websocket.send_json.side_effect = close
    else:
        await panel.panel(False)
    result = await a.agree(question)
    assert [call.kwargs["json"]["enabled"] for call in post.await_args_list] == [False]
    assert result.status_code == 409
    assert cards.waiting_rows() == []
    assert not a.agent_flags["agent_enabled"] and not a.reports


@pytest.mark.parametrize("phase", ["before_click", "closing"])
async def test_reload_during_confirmation_needs_a_fresh_question(switches, phase):
    a, _, post = switches
    question = await a.ask()

    async def reload(_):
        a._reload_generation = 1

    if phase == "closing":
        a.websocket.send_json.side_effect = reload
    else:
        a._reload_generation = 1
        assert cards.card_frame("A") is None
        assert cards.waiting_rows() == []
    result = await a.agree(question)
    assert result.status_code == 409
    post.assert_not_awaited()
    assert await a.ask() != question


async def test_repeated_click_sends_once_and_reports_only_a_real_success(switches):
    a, _, post = switches
    question = await a.ask()
    result = await a.agree(question)
    assert result == {"success": True, "outcome": cards.ACCEPTED}
    assert (await a.agree(question)).status_code == 409
    post.assert_awaited_once()
    await a.tasks[-1]
    assert a.agent_flags["agent_enabled"]
    a.renew_session_now.assert_awaited_once()
    assert len(a.reports) == 1


async def test_negative_receipt_is_not_a_successful_enable(switches):
    a, _, post = switches
    post.return_value = httpx.Response(200, json={"success": False})
    await a.agree(await a.ask())
    await a.tasks[-1]
    assert not a.agent_flags["agent_enabled"]
    a.renew_session_now.assert_not_awaited()
    assert a.reports[0]["summary"] == ENABLE_REPORT_FAILED["zh"].format(reason=ENABLE_FAILURE_REASONS["refused"]["zh"])


def test_elapsed_card_is_not_actionable_even_before_expiry_callback():
    _, question = cards.ask("A", lang="zh", name="A", now=15)
    assert cards.answer("A", question, choice="yes", now=15 + cards.CARD_SECONDS) == cards.STALE
    assert cards.waiting_card("A") is None


async def test_opted_in_role_rejects_swapped_session_without_reload(switches, monkeypatch):
    from main_logic.role_runtime import composition
    from utils.config_manager.reserved_schema import set_reserved

    a, _, post = switches
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    a.lanlan_basic_config = {"A": {}}
    set_reserved(a.lanlan_basic_config["A"], "character_uid", "a" * 32)
    a.session = object()
    try:
        question = await a.ask()
        a.session = object()
        assert (await a.agree(question)).status_code == 409
        post.assert_not_awaited()
        assert (await a.agree(await a.ask()))["outcome"] == cards.ACCEPTED
        assert a._role_runtime.component("actions") is not None
    finally:
        await a._role_runtime.aclose()


@pytest.mark.parametrize("at", ["response", "renewal"])
async def test_reload_before_receipt_does_not_announce_stale_success(switches, at):
    a, _, post = switches

    async def changed(*args, **kwargs):
        a._reload_generation = 1
        return post.return_value if at == "response" else True

    if at == "response":
        post.side_effect = changed
    else:
        a.renew_session_now.side_effect = changed
    await a.agree(await a.ask())
    post.assert_awaited_once()
    if at == "renewal":
        await a.tasks[-1]
    else:
        a.renew_session_now.assert_not_awaited()
    assert not a.reports


async def test_old_and_new_manual_decisions_leave_another_roles_cooldown_alone(switches):
    a, b, _ = switches
    await a.answer_enable_nekopower_card(await a.ask(), choice="no")
    stale = await a.ask()
    await b.panel(True)
    await b.panel(False)
    assert (await a.agree(stale)).status_code == 409
    await a.answer_enable_nekopower_card(await a.ask(), choice="no")
    assert cards.cooling_down("A")
    assert not cards.cooling_down("B")
