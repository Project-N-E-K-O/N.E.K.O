"""Real role sessions and local question routes, no agent service or model."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import composition, expression, intent_confirm, runtime
from main_routers import agent_router
from tests.unit.test_proactive_attention import _manager

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


@pytest.fixture
async def roles(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setattr(composition, "install", expression.install)
    managers = {name: _manager(name, name.lower()) for name in ("A", "B")}
    for manager in managers.values():
        manager.session = object()
        manager.websocket = AsyncMock()
        manager.is_active = True
        runtime.get_runtime(manager)
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: managers)
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: pytest.fail("not an agent commission"))
    try:
        yield managers
    finally:
        await runtime.close_all(list(managers.values()))


async def _ask(manager):
    runtime.interrupt(manager)
    turn, _ = expression.prepare_input(manager._role_runtime, "synthetic original", "text")
    pending = asyncio.create_task(intent_confirm.ask(turn, "Clear this bookmark?"))
    await asyncio.sleep(0)
    frame = manager.websocket.send_json.await_args.args[0]
    assert frame["type"] == "nekopower_question"
    assert frame["question"] == {
        "id": frame["question_id"], "kind": "confirmation", "question": "Clear this bookmark?",
    }
    assert "synthetic original" not in json.dumps(frame)
    assert frame["lanlan_name"] == manager.lanlan_name
    return frame, pending


async def _reply(frame, **kwargs):
    return await agent_router.proxy_commission_answer(
        frame["task_id"], {"question_id": frame["question_id"], **kwargs},
    )


async def _waiting():
    snapshot = await agent_router.proxy_questions(local_only=True)
    return [row for row in snapshot["questions"] if intent_confirm.is_task_id(row["task_id"])]


async def test_two_roles_one_shot_answers_are_taken_in_process(roles):
    a, b = roles.values()
    first, one = await _ask(a)
    second, two = await _ask(b)
    assert await _waiting() == [first, second]
    stale = await _reply(first, question_id=second["question_id"], choice="yes")
    assert stale.status_code == 409 and json.loads(stale.body)["detail"]["code"] == "not_taken"
    assert await _reply(first, choice="yes") == {"success": True}
    assert (await _reply(first, choice="yes")).status_code == 409
    assert await one is True
    assert await _waiting() == [second]
    assert await _reply(second, choice="no") == {"success": True}
    assert await two is False
    assert not await _waiting()
    for mgr, card in ((a, first), (b, second)):
        close = mgr.websocket.send_json.await_args.args[0]
        assert close["question"] is None and close["question_id"] == card["question_id"]


@pytest.mark.parametrize("reply", [
    {"choice": "yes", "text": "but keep the original"},
    {"choice": "yes", "note": "wait"},
    {"choice": "yes", "selected": {"step": ["rewrite"]}},
    {"text": "yes"},
])
async def test_extra_words_never_approve_a_change(roles, reply):
    frame, task = await _ask(roles["A"])
    assert (await _reply(frame, **reply)).status_code == 409
    assert await task is False
    assert not await _waiting()


@pytest.mark.parametrize("change", [
    "input", "session", "reconnect", "reload", "role", "switch", "language", "ended", "retire",
])
async def test_original_question_does_not_follow_a_change(roles, monkeypatch, change):
    a = roles["A"]
    controller = a.websocket
    frame, pending = await _ask(a)
    if change == "input":
        runtime.interrupt(a)
    elif change == "session":
        a.session = object()
    elif change == "reconnect":
        a.websocket = AsyncMock()
    elif change == "reload":
        a._reload_generation = 1
    elif change == "role":
        a.lanlan_basic_config["A"]["_reserved"]["character_uid"] = "c" * 32
    elif change == "switch":
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
    elif change == "language":
        a.user_language = "ja"
    elif change == "ended":
        runtime.session_ended(a, a.session)
    else:
        runtime.retire(a)
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert await asyncio.wait_for(pending, 1) is False
    assert controller.send_json.await_args.args[0]["question"] is None
    assert not await _waiting()


async def test_correction_after_click_before_execution_vetoes_confirmation(roles):
    a = roles["A"]
    frame, pending = await _ask(a)
    assert await _reply(frame, choice="yes") == {"success": True}
    runtime.interrupt(a)
    assert await pending is False


async def test_replacement_and_late_close_refer_to_distinct_cards(roles):
    a = roles["A"]
    old, first = await _ask(a)
    new, second = await _ask(a)
    assert await first is False
    assert old["task_id"] != new["task_id"]
    assert (await _reply(old, choice="yes")).status_code == 409
    assert await _waiting() == [new]
    assert await _reply(new, choice="yes") == {"success": True}
    assert await second is True


async def test_timeout_releases_question_and_late_click_cannot_apply(roles, monkeypatch):
    monkeypatch.setattr(intent_confirm, "CARD_SECONDS", 0.05)
    frame, pending = await _ask(roles["A"])
    assert await asyncio.wait_for(pending, 1) is False
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert not await _waiting()


async def test_failed_send_and_cancelled_wait_never_leave_a_card(roles):
    a = roles["A"]
    a.websocket.send_json.side_effect = OSError()
    turn, _ = expression.prepare_input(a._role_runtime, "synthetic", "text")
    assert not await intent_confirm.ask(turn, "Delete?")
    assert not await _waiting()
    a.websocket.send_json.side_effect = None
    frame, pending = await _ask(a)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert not await _waiting()
