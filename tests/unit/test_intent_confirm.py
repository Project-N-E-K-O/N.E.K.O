"""Real role sessions and local question routes, no agent service or model."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.role_runtime import composition, expression, intent_confirm, runtime
from main_routers import agent_router
from tests.unit.test_proactive_attention import _manager

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


@pytest.fixture
async def roles(monkeypatch):
    monkeypatch.delenv("NEKO_ACTIVITY_TRACKER_REMOTE", raising=False)
    monkeypatch.delenv("ACTIVITY_TRACKER_REMOTE", raising=False)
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


@pytest.mark.parametrize("change", [None, "input", "session", "remote"])
async def test_timely_click_survives_slow_close_only_for_the_original_target(roles, monkeypatch, change):
    manager = roles["A"]
    frame, pending = await _ask(manager)
    card = intent_confirm._open[frame["task_id"]]

    async def close(message):
        assert message["question"] is None
        await asyncio.sleep(0)
        # Simulate the deadline passing during the closing write, not before the click.
        card.deadline = asyncio.get_running_loop().time() - 1
        if change == "input":
            runtime.interrupt(manager)
        elif change == "session":
            manager.session = object()
        elif change == "remote":
            monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")

    manager.websocket.send_json.side_effect = close
    assert await _reply(frame, choice="yes") == {"success": True}
    assert await pending is (change is None)
    assert (await _reply(frame, choice="yes")).status_code == 409


@pytest.mark.parametrize("flag", ["NEKO_ACTIVITY_TRACKER_REMOTE", "ACTIVITY_TRACKER_REMOTE"])
async def test_remote_backend_never_opens_an_unanswerable_role_card(roles, monkeypatch, flag):
    monkeypatch.setenv(flag, "1")
    manager = roles["A"]
    turn, _ = expression.prepare_input(manager._role_runtime, "synthetic", "text")
    monkeypatch.setattr(intent_confirm, "CARD_SECONDS", 0.05)
    assert not await intent_confirm.ask(turn, "Change this preference?")
    manager.websocket.send_json.assert_not_awaited()
    assert not await _waiting()


async def test_remote_switch_withdraws_a_pending_local_question(roles, monkeypatch):
    frame, pending = await _ask(roles["A"])
    monkeypatch.setenv("NEKO_ACTIVITY_TRACKER_REMOTE", "1")
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert not await pending
    assert not await _waiting()


@pytest.mark.parametrize("outcome", ["sent", "failed", "expired", "interrupted"])
async def test_opening_card_stays_in_sync_but_only_delivery_allows_an_answer(roles, monkeypatch, outcome):
    manager = roles["A"]
    reply = Mock(is_success=True)
    reply.json.return_value = {"questions": []}
    agent = AsyncMock()
    agent.get.return_value = reply
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: agent)
    release = asyncio.Event()

    async def send(frame):
        if frame["question"] is not None:
            await release.wait()
            if outcome == "failed":
                raise OSError("opening failed")

    if outcome == "expired":
        monkeypatch.setattr(intent_confirm, "CARD_SECONDS", 0.2)
    manager.websocket.send_json.side_effect = send
    frame, pending = await _ask(manager)
    try:
        # The browser can see the frame and sync while send_json is still
        # draining. An omitted row would permanently close this same card.
        snapshot = await _waiting()
        full = await agent_router.proxy_questions()
        early = await _reply(frame, choice="yes")
        assert snapshot == [frame] and full["questions"] == [frame]
        assert await _waiting() == [frame]
        assert early.status_code == 409
        assert json.loads(early.body)["detail"]["code"] == "approval_conflict"
        if outcome == "interrupted":
            runtime.interrupt(manager)
        if outcome != "expired":
            release.set()
            await asyncio.sleep(0)
        if outcome == "sent":
            assert await _waiting() == [frame]
            assert await _reply(frame, choice="yes") == {"success": True}
        confirmed = await asyncio.wait_for(pending, 1)
        assert confirmed is (outcome == "sent")
        assert not await _waiting()
        stale = await _reply(frame, choice="yes")
        assert stale.status_code == 409 and json.loads(stale.body)["detail"]["code"] == "not_taken"
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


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
