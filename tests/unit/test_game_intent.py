"""Resolved decisions on real game state; no model, user files or live services."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.role_runtime import expression, game_handbook, install_game, intent_game, runtime
from tests.unit.test_game_library import label, match as match
from tests.unit.test_life_text_ingress import chat as chat
from utils.locale_text import get_locale_text

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def offer(owner, text, source="text"):
    runtime.interrupt(owner.manager)
    turn = expression.Turn(owner, text, source, owner.input_revision)
    return intent_game.capture(turn)


async def test_game_offer_tracks_interactions_not_score_changes_or_heartbeats(chat, match):
    invitation = offer(chat, "一起玩吧")
    assert invitation and not invitation.focus and invitation.event is None
    state = match()
    live = offer(chat, "加油")
    assert live.focus and live.event is not None
    state["last_state"]["score"]["ai"] += 1
    state["last_heartbeat_at"] = install_game.time.time()
    assert offer(chat, "加油呀").event == live.event
    match(activation="next")
    assert offer(chat, "加油呀").event != live.event

    plugin = match("running-race")
    fact = {"phase": "playing", "turn": 4, "score": 8, "opponent_score": 7}
    plugin["last_state"] = {"type": "game_observation", "version": 1, "seq": 8, "fact": fact}
    race = offer(chat, "跑到哪里了")
    assert race.focus and race.event is not None
    plugin["last_state"]["seq"] += 1
    fact["turn"] += 1
    assert offer(chat, "这一轮呢").event == race.event
    fact["phase"] = "finished"
    settled = offer(chat, "现在呢")
    assert settled.event and settled.event != race.event
    plugin["last_state"]["seq"] += 1
    assert offer(chat, "上一局").event == settled.event
    await chat.aclose()


async def test_live_scores_and_confirmed_results_must_not_cross_phases(chat, match):
    state = match()
    live = offer(chat, "现在几比几")
    assert "old commentary" not in live.context and "87654" not in live.context
    assert "game_last" not in live.options
    assert await live.apply("game_score", {}, "request") == "87654 : 76543"
    assert await live.apply("game_score", {}, "request") is None
    stale = offer(chat, "领先多少")
    state["last_state"]["score"]["ai"] += 1
    assert await stale.apply("game_score", {}, "request") is None
    plugin = match("running-race")
    plugin["last_state"] = {
        "type": "game_observation", "version": 1, "seq": 8,
        "fact": {"phase": "finished", "turn": 4, "score": 8, "opponent_score": 7},
    }
    last = offer(chat, "上把赢了几分")
    assert "game_score" not in last.options
    assert await last.apply("game_last", {}, "request") == "8 : 7"
    old = offer(chat, "上局的结果呢")
    plugin["last_state"]["seq"] += 1
    assert await old.apply("game_last", {}, "request") is None
    await chat.aclose()


@pytest.mark.parametrize("early,reconnect", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("predicted", [False, True])
@pytest.mark.parametrize("fits", [False, True])
async def test_game_score_receipt_only_yields_to_a_fact_that_fits_in_the_request(
    chat, match, monkeypatch, fits, early, reconnect, predicted,
):
    from main_logic import intent_decision
    from main_logic.omni_offline_client import TurnContext
    from main_logic.role_runtime import intent_routing, resources

    async def decide(text, *, options, current, reserve, **kwargs):
        assert current() and "game_score" in options and reserve()
        return {"action": "game_score", "args": {}, "source": "request", "confidence": 1.0}

    monkeypatch.setattr(intent_decision, "decide", decide)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    match()
    chat.manager.websocket = Mock()
    runtime.interrupt(chat.manager)
    turn, reader = expression.prepare_input(chat, "这局比分多少？" if predicted else "现在几比几", "text")
    intent_routing.dispatch(turn, domain="game")
    task = chat.component("expression").intent_task
    recall = SimpleNamespace(content="原召回")
    base = TurnContext(ephemeral=recall, advice_locale="zh-CN")
    fact = {"game_observation": {"game": "badminton", "score": {"player": 87654, "ai": 76543}}}
    room = len(json.dumps(fact, separators=(",", ":")).encode()) - (0 if fits else 1)
    overhead = 1536 - base.advice_room()
    padding = 6144 - overhead - len(recall.content.encode()) - room
    context = expression.with_advice(
        TurnContext(resident=SimpleNamespace(content="k" * padding), ephemeral=recall), reader,
    )
    assert context.advice_room() == room
    if early:
        # The independent decision supplies a fact before the prompt is assembled.
        await asyncio.sleep(0)
        assert chat.component("games").pending_fact.payload == fact
        assert chat.component("games").pending_fact.projected is not None and not task.done()
    if reconnect:
        chat.manager.websocket = Mock()
        assert turn.current()  # Same session, role, round and input revision.
    request = context.request_ephemeral()
    assert request.content.endswith(recall.content)
    projected = fits and (predicted or early) and not reconnect
    assert ("game_observation" in request.content) is projected
    assert (chat.component("games").read_revision == turn.revision) is projected
    await task
    cards = chat.manager.render_chat_blocks
    if projected or reconnect:
        cards.assert_not_awaited()
    else:
        cards.assert_awaited_once()
        assert cards.await_args.args[0][0]["text"] == "87654 : 76543"
    await chat.aclose()


async def test_takeover_changed_before_background_capture(chat, match, monkeypatch):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    match()
    runtime.interrupt(chat.manager)
    turn = expression.Turn(chat, "这局不想听提示了", "text", chat.input_revision)
    assert intent_game.capture(turn) is not None
    match(activation="new-room")
    assert intent_game.capture(turn) is None
    await chat.aclose()


async def test_current_guide_not_a_general_hint_preference(chat, match, monkeypatch):
    state = match()
    monkeypatch.setattr(game_handbook, "_READY", {"zh-CN": game_handbook._load("zh-CN")})
    text = "我想把球打到左边，怎么瞄呀"
    guide = offer(chat, text)
    assert await guide.apply("game_guide", {"topic": "aim"}, "request") == get_locale_text(
        "zh-CN", "badminton.startTutorial.aim", "",
    )
    assert chat.component("games").choice is None
    light = offer(chat, "只想知道从哪儿下手")
    assert await light.apply("game_guide", {"topic": "light"}, "request") == label("zh-CN", "hint")
    state["mode"] = "spectator"
    other = offer(chat, text)
    assert "duel11" not in other.slots["game_guide"]["topic"]
    assert await other.apply("game_guide", {"topic": "duel11"}, "request") is None
    clock = Mock(return_value=42)
    monkeypatch.setattr(intent_game, "time", SimpleNamespace(monotonic=clock))
    late = offer(chat, text)
    clock.return_value = 46
    assert await late.apply("game_guide", {"topic": "aim"}, "request") is None
    await chat.aclose()


@pytest.mark.parametrize("change", ("round", "mode", "window", "new_input", "reload", "session"))
async def test_late_hint_preference_cannot_retarget(chat, match, change):
    state = match()
    answer = offer(chat, "这局先别给我提示，我自己试试")
    if change == "round":
        state["_route_activation_id"] = "new"
    elif change == "mode":
        state["mode"] = "spectator"
    elif change == "window":
        chat.manager.websocket = Mock()
    elif change == "new_input":
        runtime.interrupt(chat.manager)
    elif change == "reload":
        chat.manager._reload_generation = 2
    else:
        chat.manager.session = Mock()
    await answer.apply("game_hints", {"choice": "pause"}, "request")
    assert chat.component("games").paused is None
    await chat.aclose()


async def test_one_off_refusal_blocks_new_and_inflight_hints_without_a_disk_write(chat, match):
    state = match()
    chat.manager.send_status = AsyncMock()
    games = chat.component("games")
    message = "这局先别给我提示，我自己试试"
    event = dict(kind="long_aim", mode="duel", aim_duration=6.1,
                 currentState={"game": "badminton", "mode": "duel"})
    _, allowed = await install_game.aim_options(chat.manager, state, event)
    assert allowed()
    for args, source in (({"choice": "pause"}, "context"), ({}, "request"),
                         ({"choice": "pause", "extra": False}, "request")):
        await offer(chat, message).apply("game_hints", args, source)
        assert games.paused is None
    voice = offer(chat, message, "voice")
    assert "game_book" not in voice.options and "disable" not in voice.slots["game_hints"]["choice"]
    await voice.apply("game_hints", {"choice": "disable"}, "request")
    assert games.choice.disabled is False
    await offer(chat, message, "voice").apply("game_hints", {"choice": "pause"}, "request")
    assert not allowed() and games.paused == "first"
    assert games.choice.disabled is False
    opts, _ = await install_game.aim_options(chat.manager, state, event)
    assert '"hints":false' in opts["turn_context"].request_ephemeral().content
    await offer(chat, "继续给点提示吧").apply("game_hints", {"choice": "resume"}, "request")
    assert games.paused is None
    await chat.aclose()


async def test_handbook_only_accepts_a_previously_shown_target(chat, match):
    state = match()
    ui = chat.manager.render_chat_blocks

    async def book(text, op):
        action = offer(chat, text)
        await action.apply("game_book", {"operation": op}, "request")

    await book("刚才那条教程帮我存一下", "save")
    ui.assert_not_awaited()
    await book("打开游戏手册", "open")
    assert ui.await_count == 1
    await book("刚才那条教程帮我存一下", "save")
    assert ui.await_args.args[0][0]["text"] == label("zh-CN", "saved")
    old = offer(chat, "我不想要这条收藏了")
    state["_route_activation_id"] = "other"
    await old.apply("game_book", {"operation": "forget"}, "request")
    assert ui.await_count == 2
    await book("把留的那个教程给我翻出来", "read")
    assert ui.await_args.args[0][0]["text"] == get_locale_text("zh-CN", "badminton.startTutorial.charge", "")
    await book("这一条从手册里移掉", "forget")
    assert ui.await_args.args[0][0]["text"] == label("zh-CN", "forgotten")
    await chat.aclose()


async def test_invitation_rechecks_work_and_session_before_leaving(chat, monkeypatch):
    work = chat.component("work")
    can_leave = Mock(return_value=True)
    monkeypatch.setattr(work, "can_leave_work", can_leave, raising=False)
    invite = offer(chat, "咱俩开把游戏吧")
    assert set(invite.options) == {"game_invite"}
    await invite.apply("game_invite", {}, "context")
    assert work.mode != "game"
    can_leave.return_value = False
    await invite.apply("game_invite", {}, "request")
    assert work.mode != "game" and offer(chat, "玩一局吧") is None
    can_leave.return_value = True
    stale = offer(chat, "一起玩游戏吧")
    chat.manager.websocket = Mock()
    await stale.apply("game_invite", {}, "request")
    assert work.mode != "game"
    await offer(chat, "一起玩一轮").apply("game_invite", {}, "request")
    assert work.mode == "game" and work.invited
    await chat.aclose()


async def test_unpredicted_recall_only_projects_a_confirmed_result_before_first_read(chat, match, monkeypatch):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    state = match("game-extension")
    fact = {"phase": "finished", "turn": 3, "score": 11, "opponent_score": 10}
    state["last_state"] = {
        "type": "game_observation", "version": 1, "seq": 12, "fact": fact, "comment": "not evidence",
    }

    def prepare():
        runtime.interrupt(chat.manager)
        turn = expression.Turn(chat, "收尾那里拿去给你的画找灵感，怎么选？", "text", chat.input_revision)
        return install_game._prepare(turn), intent_game.capture(turn)

    read, choice = prepare()
    assert read() is None
    assert await choice.apply("game_last", {}, "request") == "11 : 10"
    assert read() is None
    read, choice = prepare()
    delivery = asyncio.create_task(choice.apply("game_last", {}, "request"))
    await asyncio.sleep(0)
    assert json.loads(read()) == {"game_observation": fact}
    assert await delivery is None
    assert "not evidence" not in read()
    state["last_state"]["seq"] += 1
    assert read() is None
    chat.manager.session.stream_text.assert_not_called()
    await chat.aclose()


@pytest.mark.parametrize("change", ["no_reader", "new_score", "new_round", "interruption"])
async def test_unconsumed_game_fact_has_one_bounded_receipt_or_expires(chat, match, monkeypatch, change):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    state = match()
    runtime.interrupt(chat.manager)
    turn = expression.Turn(chat, "现在几比几", "text", chat.input_revision)
    reader = install_game._prepare(turn)
    delivery = asyncio.create_task(intent_game.capture(turn).apply("game_score", {}, "request"))
    await asyncio.sleep(0)
    assert not delivery.done()
    if change == "new_score":
        state["last_state"]["score"]["ai"] += 1
    elif change == "new_round":
        match(activation="next")
    elif change == "interruption":
        runtime.interrupt(chat.manager)
    if change != "no_reader":
        assert reader() is None
    result = await asyncio.wait_for(delivery, 2)
    assert result == ("87654 : 76543" if change == "no_reader" else None)
    assert reader() is None
    await chat.aclose()
