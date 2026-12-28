"""Local confirmation waits are owned by one session and one reply."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.role_runtime import action_confirm, composition, runtime
from tests.support.loop_waits import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


@pytest.fixture
async def role(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    session = object.__new__(OmniOfflineClient)
    session._begin_response_generation()
    session._connection_generation = 1
    manager = SimpleNamespace(
        lanlan_name="A", character_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}},
        session=session, _session_generation=1, apply=AsyncMock(return_value="pending"),
        websocket=AsyncMock(_neko_action_scope="scope"),
    )
    owner = runtime.get_runtime(manager)
    try:
        yield owner
    finally:
        await runtime.close_all([manager])


async def ask(owner, **kwargs):
    manager = owner.manager
    manager.websocket.send_json.reset_mock()
    job = asyncio.create_task(action_confirm.offer_and_wait(
        owner, "Allow this operation?", manager.apply,
        current=lambda: True, controller=action_confirm.Controller(manager), **kwargs,
    ))
    await wait_until(lambda: job.done() or manager.websocket.send_json.await_count, 1)
    if job.done():
        pytest.fail(f"Unexpected early result {job.result()!r}")
    frame = manager.websocket.send_json.await_args.args[0]
    return job, frame


async def click(owner, frame, choice="yes"):
    payload = {"question_id": frame["question_id"], "choice": choice}
    if "window_confirmation" in frame:
        payload["window_id"] = frame["window_confirmation"]["window_id"]
    return await action_confirm.answer(
        frame["task_id"], payload, {"A": owner.manager}, action_scope=frame["action_scope"],
    )


@pytest.mark.parametrize("change", ["generation", "reconnect", "session"])
@pytest.mark.parametrize("during_close", [False, True])
async def test_old_wait_cannot_cross_a_reconnect(role, change, during_close):
    manager = role.manager
    job, frame = await ask(role)

    async def replace(_frame=None):
        if change == "generation":
            manager._session_generation += 1
        elif change == "reconnect":
            manager.session._connection_generation += 1
        else:
            manager.session = object()

    if during_close:
        manager.websocket.send_json.side_effect = replace
    else:
        await replace()
    assert await click(role, frame) == "not_taken"
    assert await asyncio.wait_for(job, 1)
    manager.apply.assert_not_awaited()


@pytest.mark.parametrize("operation", ["cancel", "displace", "close", "task_cancel", "stale_sync"])
@pytest.mark.parametrize("sending", [False, True])
async def test_interrupt_wakes_only_the_original_wait(role, operation, sending):
    manager = role.manager
    session = manager.session
    gate = asyncio.Event()
    delivered = []

    async def send(frame):
        if frame["question"] is not None:
            if sending:
                await gate.wait()
            delivered.append(frame)

    manager.websocket.send_json.side_effect = send
    job, frame = await ask(role)
    card = role.component("action_confirmation").pending
    if operation == "cancel":
        await session.cancel_response()
    elif operation == "displace":
        session._begin_response_generation()
    elif operation == "close":
        session._genai_client = session.llm = None
        session._pending_images = []
        await session.close()
    elif operation == "stale_sync":
        manager.session = object()
        assert not action_confirm.waiting_rows({"A": manager}, action_scope="scope")
    else:
        job.cancel()
    try:
        if operation == "task_cancel":
            with pytest.raises(asyncio.CancelledError):
                await job
        else:
            assert await asyncio.wait_for(job, 1) is (not sending)
    finally:
        gate.set()
    await asyncio.gather(card.job, return_exceptions=True)
    assert delivered == ([] if sending else [frame])
    assert await click(role, frame) == "not_taken"
    assert not action_confirm.pending(role)
    manager.apply.assert_not_awaited()


async def test_cancel_after_yes_wakes_waiter_even_during_a_blocked_close(role):
    manager = role.manager
    job, frame = await ask(role)
    closing, release = asyncio.Event(), asyncio.Event()

    async def close(message):
        assert message["question"] is None
        closing.set()
        await release.wait()

    manager.websocket.send_json.side_effect = close
    reply = asyncio.create_task(click(role, frame))
    try:
        await asyncio.wait_for(closing.wait(), 1)
        await manager.session.cancel_response()
        assert await asyncio.wait_for(job, 1)
    finally:
        release.set()
    assert await reply == "not_taken"
    manager.apply.assert_not_awaited()


async def test_reply_already_retired_never_displays_or_retains_a_card(role):
    manager = role.manager
    await manager.session.cancel_response()
    assert not await action_confirm.offer_and_wait(
        role, "Allow?", manager.apply, current=lambda: True, controller=action_confirm.Controller(manager),
    )
    await asyncio.sleep(0)
    assert role.component("action_confirmation").pending is None
    manager.websocket.send_json.assert_not_awaited()
    manager.apply.assert_not_awaited()


@pytest.mark.parametrize("change", ["expired", "switched"])
async def test_stale_before_first_send_never_reaches_the_page(role, change):
    manager = role.manager
    assert action_confirm.offer(role, "Allow?", manager.apply, current=lambda: True)
    card = role.component("action_confirmation").pending
    if change == "expired":
        card.deadline = asyncio.get_running_loop().time()
    else:
        manager.session = object()
    await asyncio.wait_for(card.job, 1)
    manager.websocket.send_json.assert_not_awaited()
    manager.apply.assert_not_awaited()
    assert not action_confirm.pending(role)


@pytest.mark.parametrize("first, expected", [("yes", "pending"), ("no", "declined")])
async def test_localized_question_takes_only_the_first_click(role, first, expected):
    job, frame = await ask(role, tool_arguments=False)
    assert "category" not in frame["question"]
    replies = await asyncio.gather(
        click(role, frame, first), click(role, frame, "no" if first == "yes" else "yes"),
    )
    assert replies == [expected, "not_taken"]
    assert await asyncio.wait_for(job, 1)
    assert role.manager.apply.await_count == int(first == "yes")
    assert action_confirm.offered_this_turn(role)


async def approved_overview(role):
    keys = []
    job, frame = await ask(role, tool_arguments=False, on_overview_approved=keys.append)
    assert await click(role, frame) == "pending"
    assert await job
    key, = keys
    return key


def window(key):
    return action_confirm.WindowTarget(key.request_id, "window:42:0", 2)


@pytest.mark.parametrize("decision", ["yes", "no", "expired"])
async def test_only_one_separately_confirmed_window_after_an_overview(role, decision):
    manager = role.manager
    key = await approved_overview(role)
    assert not action_confirm.offer(role, "Another action?", manager.apply, current=lambda: True)
    request = dict(current=lambda: True, controller=action_confirm.Controller(manager), window_target=window(key))
    assert not await action_confirm.offer_and_wait(role, "Tool?", manager.apply, window_after=key, **request)
    assert not await action_confirm.offer_and_wait(
        role, "Window?", manager.apply, window_after=object(), tool_arguments=False, **request,
    )
    original_deadline = role.component("action_confirmation").overview.deadline
    job, frame = await ask(role, tool_arguments=False, window_after=key, window_target=window(key))
    assert manager.apply.await_count == 1
    card = role.component("action_confirmation").pending
    assert card.deadline <= original_deadline
    assert frame["question"] is None
    private = dict(frame["window_confirmation"])
    assert 0 < private.pop("expires_in_ms") <= action_confirm.CARD_SECONDS * 1000
    assert private == {
        "question": "Allow this operation?", "overview_request_id": key.request_id,
        "window_id": "window:42:0", "window_number": 2,
    }
    assert not action_confirm.waiting_rows({"A": manager}, action_scope="scope")
    assert action_confirm.pending(role)
    if decision == "expired":
        card.deadline = 0
        assert await click(role, frame) == "not_taken"
    else:
        assert await click(role, frame, decision) == ("pending" if decision == "yes" else "declined")
    assert await job
    await card.job
    closed = manager.websocket.send_json.await_args.args[0]
    assert closed["question"] is None and "window_confirmation" not in closed
    assert closed["question_id"] == frame["question_id"]
    assert not await action_confirm.offer_and_wait(
        role, "Repeat?", manager.apply, window_after=key, tool_arguments=False, **request,
    )
    assert manager.apply.await_count == 1 + int(decision == "yes")


@pytest.mark.parametrize("change", ["turn", "input", "reply", "reconnect", "scope", "deadline"])
async def test_window_key_cannot_travel_to_another_input_or_controller(role, change):
    manager = role.manager
    key = await approved_overview(role)
    if change == "turn":
        manager._user_turn_serial = 2
    elif change == "input":
        runtime.interrupt(manager)
    elif change == "reply":
        manager.session._begin_response_generation()
    elif change == "reconnect":
        manager.session._connection_generation += 1
    elif change == "scope":
        manager.websocket._neko_action_scope = "fresh"
    else:
        role.component("action_confirmation").overview.deadline = 0
    assert not await action_confirm.offer_and_wait(
        role, "Window?", manager.apply, tool_arguments=False, window_after=key, window_target=window(key),
        current=lambda: True, controller=action_confirm.Controller(manager),
    )
    manager.apply.assert_awaited_once()


@pytest.mark.parametrize("decision", ["no", "expired", "failed"])
async def test_unsuccessful_overview_never_issues_a_window_key(role, decision):
    keys = []
    job, frame = await ask(role, tool_arguments=False, on_overview_approved=keys.append)
    if decision == "no":
        assert await click(role, frame, "no") == "declined"
    else:
        if decision == "expired":
            role.component("action_confirmation").pending.deadline = 0
        else:
            role.manager.apply.return_value = False
        assert await click(role, frame) == "not_taken"
    assert await job
    assert not keys


async def test_window_release_can_recheck_actual_deadline_after_an_await(role):
    key = await approved_overview(role)
    checks = []
    entered, resume = asyncio.Event(), asyncio.Event()

    async def release():
        valid, = checks
        assert valid()
        entered.set()
        await resume.wait()
        return "pending" if valid() else False

    role.manager.apply.side_effect = release
    job, frame = await ask(role, tool_arguments=False, window_after=key,
                           window_target=window(key), on_card_ready=checks.append)
    card = role.component("action_confirmation").pending
    reply = asyncio.create_task(click(role, frame))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        card.deadline = asyncio.get_running_loop().time()
    finally:
        resume.set()
    assert await reply == "not_taken"
    assert await job


@pytest.mark.parametrize("invalid", [
    "missing_key", "missing_target", "other_overview", "title", "zero", "too_many", "boolean",
])
async def test_window_target_must_resolve_to_the_approved_overview(role, invalid):
    manager = role.manager
    key = await approved_overview(role)
    manager.websocket.send_json.reset_mock()
    target = action_confirm.WindowTarget(
        "b" * 32 if invalid == "other_overview" else key.request_id,
        "window:private-title" if invalid == "title" else "window:2",
        {"zero": 0, "too_many": 81, "boolean": True}.get(invalid, 1),
    )
    assert not await action_confirm.offer_and_wait(
        role, "Window?", manager.apply, tool_arguments=False, current=lambda: True,
        controller=action_confirm.Controller(manager),
        window_after=None if invalid == "missing_key" else key,
        window_target=None if invalid == "missing_target" else target,
    )
    manager.websocket.send_json.assert_not_awaited()
    manager.apply.assert_awaited_once()


@pytest.mark.parametrize("supplied", [None, "window:1", "window:42"])
async def test_legacy_or_mismatched_answer_never_releases_a_window(role, supplied):
    key = await approved_overview(role)
    job, frame = await ask(role, tool_arguments=False, window_after=key, window_target=window(key))
    payload = {"question_id": frame["question_id"], "choice": "yes"}
    if supplied is not None:
        payload["window_id"] = supplied
    assert await action_confirm.answer(
        frame["task_id"], payload, {"A": role.manager}, action_scope=frame["action_scope"],
    ) == "not_taken"
    assert await job
    assert await click(role, frame) == "not_taken"
    role.manager.apply.assert_awaited_once()
