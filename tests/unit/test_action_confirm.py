"""Turn-local confirmation lifecycle through the chat's existing answer route."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import action_confirm, composition, runtime
from main_routers import agent_router

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


@pytest.fixture
async def roles(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    managers = {}
    for name in ("A", "B"):
        managers[name] = manager = SimpleNamespace(
            lanlan_name=name, lanlan_basic_config={name: {"_reserved": {"character_uid": name.lower() * 32}}},
            session=object(), websocket=AsyncMock(query_params={"pid": "page-a"}), user_language="en",
            apply=AsyncMock(return_value=True), target_revision=1,
        )
        runtime.get_runtime(manager)
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: managers)
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: pytest.fail("not an agent commission"))
    try:
        yield managers
    finally:
        await runtime.close_all(list(managers.values()))


def _offer(manager):
    revision = manager.target_revision
    return action_confirm.offer(
        manager._role_runtime, "Clear this bookmark?", manager.apply,
        current=lambda: manager.target_revision == revision,
    )


async def _ask(manager):
    runtime.interrupt(manager)
    assert _offer(manager)
    await asyncio.sleep(0)
    opening = manager.websocket.send_json.await_args.args[0]
    assert opening["type"] == "nekopower_question"
    assert opening["question"] == {
        "id": opening["question_id"], "kind": "confirmation", "question": "Clear this bookmark?",
        "title_key": "common.confirm",
    }
    assert opening["lanlan_name"] == manager.lanlan_name
    return opening


async def _reply(frame, *, terminal_pid="page-a", **kwargs):
    return await agent_router.proxy_commission_answer(
        frame["task_id"], {"question_id": frame["question_id"], **kwargs}, terminal_pid=terminal_pid,
    )


async def _waiting(terminal_pid="page-a"):
    snapshot = await agent_router.proxy_questions(local_only=True, terminal_pid=terminal_pid)
    return [row for row in snapshot["questions"] if action_confirm.is_task_id(row["task_id"])]


async def test_only_originating_page_can_sync_or_answer_even_for_the_same_role(roles):
    a = roles["A"]
    frame = await _ask(a)
    assert frame["terminal_pid"] == "page-a"
    for other in ("page-b", ""):
        assert not await _waiting(other)
        for choice in ("no", "yes"):
            response = await _reply(frame, choice=choice, terminal_pid=other)
            assert response.status_code == 409
            assert json.loads(response.body)["detail"]["code"] == "not_taken"
    assert await _waiting() == [frame]
    a.apply.assert_not_awaited()
    assert await _reply(frame, choice="yes") == {"success": True, "applied": True}
    a.apply.assert_awaited_once_with()


async def test_unlabelled_socket_keeps_its_direct_question_out_of_http_snapshots(roles):
    a = roles["A"]
    a.websocket.query_params = {}
    frame = await _ask(a)
    assert not await _waiting("")
    assert not await _waiting("page-b")
    assert await _reply(frame, terminal_pid="", choice="no") == {"success": True, "applied": False}
    a.apply.assert_not_awaited()


async def test_independent_roles_one_card_per_turn_one_click_only(roles):
    a, b = roles.values()
    first, second = await _ask(a), await _ask(b)
    assert not _offer(a)
    assert action_confirm.pending(a._role_runtime)
    assert await _waiting() == [first, second]
    wrong = await _reply(first, question_id=second["question_id"], choice="yes")
    assert wrong.status_code == 409
    a.apply.assert_not_awaited()
    ok, duplicate = await asyncio.gather(*(_reply(first, choice="yes") for _ in range(2)))
    assert ok == {"success": True, "applied": True}
    assert duplicate.status_code == 409
    a.apply.assert_awaited_once_with()
    assert await _waiting() == [second]
    assert await _reply(second, choice="no") == {"success": True, "applied": False}
    b.apply.assert_not_awaited()
    assert not action_confirm.pending(b._role_runtime)
    assert not await _waiting()


@pytest.mark.parametrize("reply", [
    {"choice": "yes", "text": "but keep the original"},
    {"choice": "yes", "note": "wait"}, {"choice": "yes", "target_revision": 2},
    {"text": "yes"}, {"choice": True},
])
async def test_no_qualified_click_or_retargeting(roles, reply):
    a = roles["A"]
    frame = await _ask(a)
    assert (await _reply(frame, **reply)).status_code == 409
    assert (await _reply(frame, choice="yes")).status_code == 409
    a.apply.assert_not_awaited()


@pytest.mark.parametrize("change", [
    "input", "session", "controller", "reload", "language", "ended", "retire", "target", "disabled", "remote",
])
async def test_stale_question_never_applies(roles, monkeypatch, change):
    a = roles["A"]
    frame = await _ask(a)
    if change == "input":
        runtime.interrupt(a)
    elif change == "session":
        a.session = object()
    elif change == "controller":
        a.websocket = AsyncMock()
    elif change == "reload":
        a._reload_generation = 1
    elif change == "language":
        a.user_language = "ja"
    elif change == "ended":
        runtime.session_ended(a, a.session)
    elif change == "retire":
        runtime.retire(a)
    elif change == "target":
        a.target_revision += 1
    elif change == "disabled":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    else:
        monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: True)
    assert (await _reply(frame, choice="yes")).status_code == 409
    a.apply.assert_not_awaited()
    assert not await _waiting()


async def test_deadline_reached_while_closing_after_yes_vetoes_execution(roles):
    a = roles["A"]
    frame = await _ask(a)
    card = action_confirm._open[frame["task_id"]]

    async def close(message):
        assert message["question"] is None
        card.deadline = asyncio.get_running_loop().time()

    a.websocket.send_json.side_effect = close
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert (await _reply(frame, choice="yes")).status_code == 409
    a.apply.assert_not_awaited()


async def test_correction_during_close_after_yes_vetoes_execution(roles):
    a = roles["A"]
    frame = await _ask(a)

    async def close(message):
        assert message["question"] is None and message["question_id"] == frame["question_id"]
        runtime.interrupt(a)

    a.websocket.send_json.side_effect = close
    assert (await _reply(frame, choice="yes")).status_code == 409
    a.apply.assert_not_awaited()


@pytest.mark.parametrize("outcome", ["sent", "failed", "expired", "interrupted"])
async def test_sync_during_send_never_approves_an_undelivered_card(roles, monkeypatch, outcome):
    a = roles["A"]
    release = asyncio.Event()

    async def send(frame):
        if frame["question"] is not None:
            await release.wait()
            if outcome == "failed":
                raise OSError()

    if outcome == "expired":
        monkeypatch.setattr(action_confirm, "CARD_SECONDS", 0.05)
    a.websocket.send_json.side_effect = send
    frame = await _ask(a)
    assert await _waiting() == [frame]
    job = action_confirm._open[frame["task_id"]].job
    early = await _reply(frame, choice="yes")
    assert early.status_code == 409 and json.loads(early.body)["detail"]["code"] == "approval_conflict"
    if outcome == "interrupted":
        runtime.interrupt(a)
    elif outcome != "expired":
        release.set()
        await asyncio.sleep(0)
    if outcome == "sent":
        assert await _reply(frame, choice="yes") == {"success": True, "applied": True}
    await asyncio.wait_for(asyncio.gather(job, return_exceptions=True), 1)
    assert not action_confirm.pending(a._role_runtime)
    assert a.apply.await_count == int(outcome == "sent")
    assert (await _reply(frame, choice="yes")).status_code == 409
    assert not await _waiting()


@pytest.mark.parametrize("outcome", [False, None, OSError()])
async def test_missing_receipt_never_reports_success_or_retries(roles, outcome):
    a = roles["A"]
    frame = await _ask(a)
    if isinstance(outcome, Exception):
        a.apply.side_effect = outcome
    else:
        a.apply.return_value = outcome
    result = await _reply(frame, choice="yes")
    assert result.status_code == (504 if isinstance(outcome, Exception) else 409)
    assert not json.loads(result.body)["success"]
    assert (await _reply(frame, choice="yes")).status_code == 409
    a.apply.assert_awaited_once_with()


@pytest.mark.parametrize("current", [True, False])
async def test_failed_initial_delivery_allows_only_current_local_instructions(roles, current):
    a = roles["A"]
    owner = a._role_runtime
    fallback = AsyncMock()

    async def fail(_frame):
        if not current:
            a.target_revision += 1
        raise OSError()

    a.websocket.send_json.side_effect = fail
    assert action_confirm.offer(
        owner, "Clear this bookmark?", a.apply,
        current=lambda: a.target_revision == 1, on_unavailable=fallback,
    )
    assert action_confirm.pending(owner)
    await asyncio.sleep(0)
    assert not action_confirm.pending(owner)
    assert not await _waiting()
    a.apply.assert_not_awaited()
    assert fallback.await_count == int(current)
