"""The real dispatcher and enable card, with synthetic roles and no capability backend."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from config.prompts.prompts_nekopower_enable import ENABLE_NEKOPOWER_TOOL_NAME as ENABLE
from main_logic import nekopower_enable as cards
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.core.turn import TurnMixin
from main_logic.role_runtime import composition, runtime
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry
from main_logic.toolkit.turn_check import user_turn_serial_of
from main_routers import agent_router as router

pytestmark = pytest.mark.unit


class Manager(ToolCallingMixin, TurnMixin):
    def __init__(self, name):
        self.lanlan_name = name
        self.character_basic_config = {name: {"_reserved": {"character_uid": name.lower() * 32}}}
        self.user_language = "en"
        self.agent_flags = {"agent_enabled": False}
        self.session = SimpleNamespace(_connection_generation=1)
        self.websocket = SimpleNamespace(send_json=AsyncMock())
        self.submit_proactive_callback = Mock()
        self._activity_tracker = Mock()
        self.tool_registry = ToolRegistry()
        assert self._register_enable_nekopower_tool()
        self.note("first")

    def _fire_task(self, coro):
        coro.close()

    def note(self, sid):
        self.current_speech_id = sid
        self._note_user_turn(text="synthetic")
        runtime.interrupt(self)

    async def call(self, *, name=ENABLE, owner=None):
        call = ToolCall(name, {}, call_id="reused-id", reply_owner=owner)
        return await self._on_tool_call(call, invoking_session=self.session)

    async def ask(self, **kwargs):
        result = await self.call(**kwargs)
        assert not result.is_error
        question = cards.waiting_card(self.lanlan_name)
        assert question
        return question

    async def decline(self, question):
        assert await self.answer_enable_nekopower_card(question, choice="no") == cards.DECLINED


@pytest.fixture(params=["0", "1"])
async def roles(monkeypatch, request):
    cards.reset_for_tests()
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", request.param)
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    a, b = Manager("A"), Manager("B")
    yield a, b
    for role in (a, b):
        if hasattr(role, "_role_runtime"):
            await role._role_runtime.aclose()
    cards.reset_for_tests()


async def test_refusal_precedes_page_close_and_only_blocks_enabling(roles):
    a, b = roles
    question = await a.ask()
    attempts = []

    async def during_close(frame):
        if frame["question"] is None:
            attempts.append(await a.call())

    a.websocket.send_json.side_effect = during_close
    await a.decline(question)
    assert len(attempts) == 1 and attempts[0].is_error
    assert attempts[0].output == {"error": cards.DECLINED, "retry": False}
    assert (await a.call()).is_error
    a.current_speech_id = "continued"
    a._link_tool_continuation("first", "continued")
    assert (await a.call()).is_error
    assert cards.waiting_card("A") is None
    assert a.websocket.send_json.await_count == 2
    a.submit_proactive_callback.assert_called_once()
    assert not a.agent_flags["agent_enabled"]
    lookup = AsyncMock(return_value={"status": "ok"})
    a.tool_registry.register(ToolDefinition("lookup", "", handler=lookup, metadata={"source": "builtin"}))
    assert not (await a.call(name="lookup")).is_error
    lookup.assert_awaited_once_with({})
    await b.ask()
    a.note("second")
    await a.decline(await a.ask())
    assert cards.cooling_down("A") and not cards.cooling_down("B")


async def test_reply_owner_and_new_input_while_card_waits(roles):
    a, _ = roles
    owner = a.session._active_reply_owner = SimpleNamespace(speech_id="first")
    question = await a.ask(owner=owner)
    a.note("second")
    await a.decline(question)
    assert await a.ask() != question


@pytest.mark.parametrize("origin", ["unknown", "pinned", "assistant", "new_session"])
async def test_refusal_does_not_follow_an_unrelated_call(roles, origin):
    a, _ = roles
    await a.decline(await a.ask())
    if origin == "new_session":
        a.session = SimpleNamespace(_connection_generation=1)
    elif origin == "assistant":
        a._assistant_turn_speech_id = a.current_speech_id
    else:
        a.current_speech_id = "other"
        if origin == "pinned":
            user_turn_serial_of(a, "other", pin=True)
    await a.ask()


async def test_only_a_current_negative_click_marks_the_turn(roles):
    a, _ = roles
    question = await a.ask()
    assert await a.answer_enable_nekopower_card("wrong", choice="no") == cards.STALE
    assert await a.answer_enable_nekopower_card(question, text="no") == cards.WORDS
    assert await a.ask() != question


@pytest.mark.parametrize("other_acted", [False, True])
@pytest.mark.parametrize("outcome", ["replaced", "cancelled", "offered"])
async def test_enable_wait_marks_only_the_call_that_ran(roles, outcome, other_acted):
    a, _ = roles
    a.sync_message_queue = Mock()
    replacement = AsyncMock(return_value="unexpected")
    other = AsyncMock(return_value="done")
    a.tool_registry.register(ToolDefinition("other", "", handler=other, metadata={"source": "builtin"}))

    async def wait_bubble(visible):
        if not visible:
            return
        if other_acted:
            a._turn_has_spoken = True
            assert (await a.call(name="other")).output == "done"
        if outcome == "cancelled":
            raise asyncio.CancelledError
        if outcome == "replaced":
            a.tool_registry.register(ToolDefinition(
                ENABLE, "", handler=replacement, metadata={"source": "plugin:synthetic"},
            ), replace=True)

    a._push_focus_thinking = wait_bubble
    call = ToolCall(ENABLE, {}, call_id="waiting", never_ran=[])
    if outcome == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await a._on_tool_call(call, invoking_session=a.session)
    else:
        result = await a._on_tool_call(call, invoking_session=a.session)
        if outcome == "replaced":
            assert result.is_error and result.output == {"error": "tool_unavailable", "retry": False}
            assert call.never_ran == [ENABLE]
        else:
            assert not result.is_error and not call.never_ran
    replacement.assert_not_awaited()
    assert other.await_count == int(other_acted)
    assert bool(cards.waiting_card("A")) is (outcome == "offered")
    assert not getattr(a, "_turn_provisional_acts", None)
    end = a._queue_turn_end(None)
    assert end.get("acted_through_tools", False) is (other_acted or outcome == "offered")


async def test_tool_cannot_open_a_card_after_wait_bubble_reconnect(roles):
    a, _ = roles

    async def reconnect(_):
        a.session._connection_generation += 1

    a._push_focus_thinking = reconnect
    result = await a.call()
    assert result.is_error and result.output == {"error": cards.STALE, "retry": False}
    assert cards.waiting_card("A") is None
    a.websocket.send_json.assert_not_awaited()


async def test_reconnect_keeps_one_card_until_its_original_expiry(roles, monkeypatch):
    a, _ = roles
    now = 100.0
    monkeypatch.setattr(cards, "_now", lambda value: now if value is None else value)
    question = await a.ask()
    for _ in range(2):
        a.session._connection_generation += 1
        now += 55
        assert cards.waiting_card("A") == question
        await a.call()
        assert cards.waiting_card("A") == question
    a.websocket.send_json.assert_awaited_once()
    now = 100.0 + cards.CARD_SECONDS
    assert cards.waiting_card("A") is None
    assert await a.answer_enable_nekopower_card(question, choice="yes") == cards.STALE
    assert not cards.cooling_down("A")


@pytest.mark.parametrize("answer, expected", [
    ({"choice": "yes"}, cards.ACCEPTED),
    ({"choice": "no", "note": "synthetic note"}, cards.DECLINED),
    ({"text": "synthetic note"}, cards.WORDS),
])
@pytest.mark.parametrize("during_close", [False, True])
async def test_answer_survives_transport_reconnect(roles, monkeypatch, answer, expected, during_close):
    a, _ = roles
    question = await a.ask()
    switch = AsyncMock(return_value="")
    monkeypatch.setattr(router, "get_session_manager", lambda: {"A": a})
    monkeypatch.setattr(router, "_switch_nekopower_on", switch)
    generation = a.session._connection_generation

    async def reconnect(_frame):
        a.session._connection_generation += 1

    if during_close:
        a.websocket.send_json.side_effect = reconnect
    else:
        await reconnect(None)
    task = cards.task_id_for("A")
    payload = {"question_id": question, **answer}
    result = await router.proxy_commission_answer(task, payload)
    assert a.session._connection_generation == generation + 1
    assert result == {"success": True, "outcome": expected}
    assert cards.waiting_card("A") is None
    replay = await router.proxy_commission_answer(task, payload)
    assert replay.status_code == 409
    if expected == cards.ACCEPTED:
        switch.assert_awaited_once_with(a, "A")
    else:
        switch.assert_not_awaited()
        a.submit_proactive_callback.assert_called_once()
        assert "synthetic note" in a.submit_proactive_callback.call_args.args[0]["summary"]
        assert not cards.cooling_down("A")
        a.websocket.send_json.side_effect = None
        a.note("next")
        await a.decline(await a.ask())
        assert cards.cooling_down("A") is (expected == cards.DECLINED)


@pytest.mark.parametrize("change", ["name", "uid", "replace", "restart"])
async def test_manager_reassigned_while_card_waits(roles, change):
    a, _ = roles
    question = await a.ask()
    if change == "name":
        a.lanlan_name = "C"
    elif change == "uid":
        a.character_basic_config["A"]["_reserved"]["character_uid"] = "c" * 32
    elif change == "replace":
        a.session = SimpleNamespace(_connection_generation=1)
    else:
        a._session_generation = 2
    assert cards.waiting_card("A") is None
    assert cards.answer("A", question, choice="no", manager=a) == cards.STALE


@pytest.mark.parametrize("replace_session", [False, True])
@pytest.mark.parametrize("answer, note_lost", [
    ({"choice": "yes"}, False),
    ({"choice": "no"}, False),
    ({"text": "note"}, False),
    ({"choice": "no", "text": "synthetic note"}, True),
    ({"choice": "no", "note": "another note"}, True),
    ({"choice": "no", "text": "  "}, False),
])
async def test_no_action_or_report_crosses_a_new_session_during_close(
    roles, monkeypatch, answer, note_lost, replace_session,
):
    a, _ = roles
    question = await a.ask()
    switch = AsyncMock(return_value="")
    monkeypatch.setattr(router, "get_session_manager", lambda: {"A": a})
    monkeypatch.setattr(router, "_switch_nekopower_on", switch)

    closed_frames = []
    original = a.session
    generation = original._connection_generation

    async def change_session(frame):
        closed_frames.append(frame)
        if replace_session:
            a.session = SimpleNamespace(_connection_generation=generation)
        else:
            a._session_generation = 2

    a.websocket.send_json.side_effect = change_session
    result = await router.proxy_commission_answer(
        cards.task_id_for("A"), {"question_id": question, **answer},
    )
    # The close path catches send errors, including assertions inside send_json.
    assert [(frame["question_id"], frame["question"]) for frame in closed_frames] == [(question, None)]
    if replace_session:
        assert a.session is not original
    else:
        assert a.session is original and a._session_generation == 2
    switch.assert_not_awaited()
    a.submit_proactive_callback.assert_not_called()
    assert cards.waiting_card("A") is None
    if answer.get("choice") == "no":
        expected = {"success": True, "outcome": cards.DECLINED}
        if note_lost:
            expected["note_taken"] = False
        assert result == expected
        # The refusal was consumed once, even when its note could not be sent.
        replay = await router.proxy_commission_answer(
            cards.task_id_for("A"), {"question_id": question, **answer},
        )
        assert replay.status_code == 409
        assert not cards.cooling_down("A")
        a.submit_proactive_callback.assert_not_called()
    else:
        # Neither the switch nor the typed message reached the replacement.
        assert result.status_code == 409


@pytest.mark.parametrize("during_close", ["reconnect", "replace", "supersede", "accepted", "switch_failed"])
async def test_only_an_accepted_yes_breaks_the_refusal_streak(roles, monkeypatch, during_close):
    a, b = roles
    await a.decline(await a.ask())
    await b.decline(await b.ask())
    a.note("second")
    question = await a.ask()
    switch = AsyncMock(return_value="unreachable" if during_close == "switch_failed" else "")
    monkeypatch.setattr(router, "get_session_manager", lambda: {"A": a, "B": b})
    monkeypatch.setattr(router, "_switch_nekopower_on", switch)

    async def close(_frame):
        if during_close == "reconnect":
            a.session._connection_generation += 1
        elif during_close == "replace":
            a.session = SimpleNamespace(_connection_generation=1)
        elif during_close == "supersede":
            cards.supersede("A")

    a.websocket.send_json.side_effect = close
    result = await router.proxy_commission_answer(
        cards.task_id_for("A"), {"question_id": question, "choice": "yes"},
    )
    a.websocket.send_json.side_effect = None
    stale = during_close in ("replace", "supersede")
    if stale:
        assert result.status_code == 409
        switch.assert_not_awaited()
    else:
        assert result == {"success": True, "outcome": cards.ACCEPTED}
        switch.assert_awaited_once_with(a, "A")

    # A simulated switch leaves the master off so both roles can ask again.
    a.note("third")
    await a.decline(await a.ask())
    assert cards.cooling_down("A") is stale
    b.note("second")
    await b.decline(await b.ask())
    assert cards.cooling_down("B")


async def test_current_decline_forwards_the_note_once(roles, monkeypatch):
    a, _ = roles
    question = await a.ask()
    monkeypatch.setattr(router, "get_session_manager", lambda: {"A": a})
    result = await router.proxy_commission_answer(
        cards.task_id_for("A"), {"question_id": question, "choice": "no", "text": "synthetic note"},
    )
    assert result == {"success": True, "outcome": cards.DECLINED}
    a.submit_proactive_callback.assert_called_once()
    assert "synthetic note" in a.submit_proactive_callback.call_args.args[0]["summary"]


@pytest.mark.parametrize("continuation", [False, True])
async def test_only_same_input_can_finish_first_offer(roles, continuation):
    a, _ = roles
    owner = a.session._active_reply_owner = SimpleNamespace(speech_id="first")

    async def rotate(_):
        if continuation:
            a.current_speech_id = "continued"
            a._remember_bounded("_tool_call_turn_ids", "first", "user")
            a._link_tool_continuation("first", "continued")
        else:
            a.note("second")
        a.session._active_reply_owner = SimpleNamespace(speech_id=a.current_speech_id)

    a._push_focus_thinking = rotate
    result = await a.call(owner=owner)
    if continuation:
        assert not result.is_error and cards.waiting_card("A")
    else:
        assert result.is_error and result.output["error"] == cards.STALE
        assert cards.waiting_card("A") is None
        a.websocket.send_json.assert_not_awaited()
