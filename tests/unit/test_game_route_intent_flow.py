"""Plain user turns on the game socket with a controlled shared intent decision."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import game_hint_preferences, intent_decision
from main_logic.role_runtime import expression, install_life, intent_game, resources, runtime
from main_routers import agent_router
from tests.unit.test_game_handbook_route import playing as playing
from tests.unit.test_game_library import label, match as match
from tests.unit.test_life_text_ingress import chat as chat
from utils import external_route_registry as routes

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def questions(chat, monkeypatch):
    """Observe the real confirmation frames without opening a network socket."""
    frames = asyncio.Queue()
    manager = chat.manager

    async def send_json(frame):
        if frame.get("type") == "nekopower_question":
            frames.put_nowait(frame)

    manager.websocket = Mock(send_json=AsyncMock(side_effect=send_json))
    monkeypatch.setattr(agent_router, "get_session_manager", lambda: {manager.lanlan_name: manager})
    return frames


async def _answer(questions, pending, choice, *, before=None):
    frame = await asyncio.wait_for(questions.get(), 2)
    assert frame["task_id"].startswith("role-intent:")
    assert frame["question"]["kind"] == "confirmation"
    assert frame["question"]["id"] == frame["question_id"]
    assert frame["question"]["question"].strip()
    assert not pending.done()
    if before:
        before()
    response = {"choice": choice, "question_id": frame["question_id"]}
    submit = agent_router.proxy_commission_answer
    assert await submit(frame["task_id"], response) == {"success": True}
    await asyncio.wait_for(pending, 2)
    closed = await asyncio.wait_for(questions.get(), 2)
    assert closed["task_id"] == frame["task_id"] and closed["question"] is None
    assert (await submit(frame["task_id"], response)).status_code == 409
    assert questions.empty()


async def _settle_hint(owner):
    choice = owner.component("games").choice
    if choice and choice.pending:
        await asyncio.wait_for(asyncio.shield(choice.pending), 2)


async def test_router_sends_each_game_input_once_without_waiting_for_a_decision(playing, chat, questions, monkeypatch):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    send, game_model = playing
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def decide(text, *, options, context, current, reserve, **kwargs):
        assert current() and reserve()
        assert all(k.startswith("game_") for k in options)
        calls.append(text)
        started.set()
        await release.wait()
        assert current()
        return dict(action=action, args=args, confidence=0.99, source="request")

    monkeypatch.setattr(intent_decision, "decide", decide)

    async def resolved(text, *, voice=False, approve=False):
        release.clear()
        started.clear()
        try:
            if voice:
                assert await routes.route_external_voice_transcript(chat.manager.lanlan_name, text, request_id="spoken")
            else:
                await asyncio.wait_for(send(text), 2)
            await asyncio.wait_for(started.wait(), 2)
            # The existing game got the input before the independent decision returned.
            assert game_model.await_count == len(calls)
            assert calls[-1] == text
            pending = chat.component("expression").intent_task
            assert pending and not pending.done()
        finally:
            release.set()
        if approve:
            await _answer(questions, pending, "yes")
        else:
            await asyncio.wait_for(pending, 2)
            assert questions.empty()

    action, args = "game_hints", {"choice": "pause"}
    await resolved("这局先别给我提示，我自己试试", voice=True)
    assert chat.component("games").paused == "first"
    action, args = "game_book", {"operation": "open"}
    await resolved("打开游戏手册")
    assert chat.manager.render_chat_blocks.await_count == 1
    action, args = "game_book", {"operation": "save"}
    await resolved("刚才那条教程帮我存一下", approve=True)
    assert chat.manager.render_chat_blocks.await_count == 2
    assert chat.manager.render_chat_blocks.await_args.args[0][0]["text"] == label("zh-CN", "saved")
    assert len(calls) == 3


async def test_pending_invitation_cannot_end_a_real_paused_timer(chat):
    work = chat.component("work")
    work.select("work")
    runtime.interrupt(chat.manager)
    turn = expression.Turn(chat, "咱俩开把游戏吧", "text", chat.input_revision)
    offer = intent_game.capture(turn)
    assert "game_invite" in offer.options
    work.timer.start("focus", 91)
    work.timer.pause()
    await offer.apply("game_invite", {}, "request")
    assert work.mode == "work" and work.timer.read().paused
    assert intent_game.capture(turn) is None
    work.timer.sit()
    await chat.aclose()


@pytest.mark.parametrize("op", ("save", "forget", "disable", "default"))
@pytest.mark.parametrize("decision", ("yes", "no", "changed_round"))
async def test_natural_game_write_is_bound_to_the_confirmed_target(
    chat, match, playing, questions, monkeypatch, op, decision,
):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    send, model = playing
    games = chat.component("games")
    profile = install_life.profile(chat)
    book = op in ("save", "forget")
    if book:
        await send("/neko handbook open")
        if op == "forget":
            assert await send("/neko handbook save") == label("zh-CN", "saved")
    elif op == "default":
        await send("/neko hints disable")
        await _settle_hint(chat)
    model.assert_not_awaited()
    assert questions.empty()

    def stored():
        if book:
            return any((profile[0] / "game_handbook").rglob("badminton.txt"))
        return game_hint_preferences.read(profile, "badminton")

    original = op in ("forget", "default")
    assert stored() is original
    initial_choice, shown = games.choice, games.handbook.shown
    selected = ("game_book", {"operation": op}) if book else ("game_hints", {"choice": op})

    async def decide(text, *, options, reserve, **kwargs):
        assert selected[0] in options and reserve()
        return dict(action=selected[0], args=selected[1], confidence=0.99, source="request")

    monkeypatch.setattr(intent_decision, "decide", decide)
    await send({
        "save": "帮忙把眼前这张球场教程存起来",
        "forget": "把刚才收藏的那条去掉吧",
        "disable": "以后打羽毛球我没问就不用提醒",
        "default": "往后这款游戏恢复默认的提示偏好",
    }[op])

    def before():
        assert stored() is original
        assert games.choice is initial_choice and games.handbook.shown is shown
        if decision == "changed_round":
            match(activation="subsequent")

    task = chat.component("expression").intent_task
    await _answer(questions, task, "no" if decision == "no" else "yes", before=before)
    await _settle_hint(chat)
    assert stored() is (not original if decision == "yes" else original)
    model.assert_awaited_once()
