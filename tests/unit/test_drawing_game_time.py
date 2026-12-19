"""The dedicated round owns the text input and the relayed voice command."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.role_runtime import composition, install_game, install_work, resources, runtime, settings
from main_routers import game_router, shared_state
from main_routers.game_router import drawing_guess as game
from tests.unit.game_route_test_helpers import gr_patch_all
from utils import external_route_registry as routes
from utils import game_route_state

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
async def round_chat(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())

    async def reasoning(_question, facts):
        return json.dumps(dict(depends_on=list(facts), judgment="Two clocks", suggestion="Stop early",
                               tradeoff="Time", conditions="Same phase", uncertainty="Upper bound", ask_user=""))

    reasoner = AsyncMock(side_effect=reasoning)
    monkeypatch.setattr(settings, "configured_reasoner", lambda: reasoner)

    def install(owner):
        composition.install_reviews(owner)
        install_work.install(owner)
        install_game.install(owner)

    monkeypatch.setattr(composition, "install", install)
    manager = SimpleNamespace(lanlan_name="A", user_language="zh-CN", session=object(),
                              mirror_user_input=AsyncMock(), send_user_activity=AsyncMock(),
                              render_chat_blocks=AsyncMock(return_value=True),
                              lanlan_basic_config={"A": {"_reserved": {"character_uid": "a" * 32}}})
    monkeypatch.setattr(shared_state, "get_session_manager", lambda: {"A": manager})
    gr_patch_all(monkeypatch, "get_session_manager", lambda: {"A": manager})
    generic = AsyncMock(return_value={"skipped": True})
    gr_patch_all(monkeypatch, "_run_game_chat", generic)
    monkeypatch.setattr(routes, "_kinds", {})
    game_router._register_external_route_kind()
    base = {"lanlan_name": "A", "session_id": "match", "_sdk_route_instance_id": "match-a"}
    route = dict(base, game_type="drawing_guess", _route_activation_id="live", game_route_active=True,
                 game_started=True, last_heartbeat_at=time.time())
    key = game_route_state._route_state_key("A", "drawing_guess")
    monkeypatch.setattr(game_route_state, "_game_route_states", {key: route})
    session = dict(base, round_id="first", phase="user_guessing", ai_word_id="cat")
    monkeypatch.setattr(game, "_drawing_guess_sessions", {game._session_key("A", "match"): session})
    owner = runtime.get_runtime(manager)
    work = owner.component("work")
    work.select("work")
    work.timer.start("rest", 180, remind=True)
    game._sync_active_route_state(session, "zh-CN")
    assert owner.component("games").guess.conflict.current()
    await asyncio.gather(*tuple(owner.component("reviews")._tasks))
    reasoner.assert_awaited_once()
    classify = AsyncMock(return_value={"intent": "game_time", "confidence": .96})
    ordinary = AsyncMock(return_value="Ordinary chat")
    monkeypatch.setattr(game, "_classify_game_input_intent", classify)
    monkeypatch.setattr(game, "_generate_persona_chat_line", ordinary)
    monkeypatch.setattr(game, "_generate_persona_game_line", AsyncMock(return_value=("Guess", "fixture")))

    async def send(text, seq, voice=False):
        request = f"ask-{seq}"
        if voice:
            # The page submits the accepted final transcript only once through round:input.
            before = manager.mirror_user_input.await_count
            for _ in range(2):
                assert await routes.route_external_voice_transcript(
                    "A", text, request_id=request, game_type="drawing_guess", session_id="match",
                )
            assert manager.mirror_user_input.await_count == before + 1
            return await game._handle_drawing_guess_input_payload(dict(
                lanlan_name="A", session_id="match", sdk_route_instance_id="match-a",
                text=text, request_id=request, source="sdk_voice_input", input_kind="user-voice",
            ))
        assert await routes.route_external_stream_message("A", {
            "input_type": "text", "data": text, "source": "react-chat-window", "request_id": request,
        }) is routes.RouteClaim.CLAIMED
        return None

    try:
        yield SimpleNamespace(send=send, manager=manager, owner=owner, classify=classify, ordinary=ordinary,
                              reasoner=reasoner, generic=generic, session=session, route=route)
    finally:
        await owner.aclose()


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize("text", ["现在还够猜完这一轮不", "/neko time"])
async def test_time_question_and_followup_on_the_accepted_game_route(round_chat, text, voice):
    r = round_chat
    result = await r.send(text, 1, voice)
    assert not r.ordinary.await_count
    assert r.session["phase"] == "user_guessing"
    message = "Stop early\nSame phase\nUpper bound"
    if voice:
        assert result["kind"] == "chat" and result["message"] == message
        r.manager.render_chat_blocks.assert_not_awaited()
    else:
        r.manager.render_chat_blocks.assert_awaited_once()
        assert r.manager.render_chat_blocks.await_args.args[0][0]["text"] == message
    if text.startswith("/"):
        r.classify.assert_not_awaited()
    else:
        r.classify.assert_awaited_once()
        assert r.classify.await_args.kwargs["timing"] is True
    await asyncio.sleep(0)
    r.classify.return_value = {"intent": "review_follow", "confidence": .95}
    followup = "/neko advice" if text.startswith("/") else "你刚刚建议怎么安排？"
    result = await r.send(followup, 2, voice)
    if voice:
        assert result["message"] == message
        r.manager.render_chat_blocks.assert_not_awaited()
    else:
        assert r.manager.render_chat_blocks.await_count == 2
        assert r.manager.render_chat_blocks.await_args.args[0][0]["text"] == message
    assert r.classify.await_count == (0 if text.startswith("/") else 2)
    r.ordinary.assert_not_awaited()
    r.generic.assert_not_awaited()
    r.reasoner.assert_awaited_once()


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize("replace_round", [False, True])
async def test_expired_judgment_keeps_only_the_live_round_clocks(round_chat, monkeypatch, voice, replace_round):
    from main_logic.role_runtime import issues

    r = round_chat
    reviews = r.owner.component("reviews")
    old = reviews._reviews["game_time"]
    # The judgment expires long before either live clock does.
    with monkeypatch.context() as expired:
        expired.setattr(issues, "monotonic", lambda: old.issue._start + old.issue.ttl + 1)
        reviews._expire(old)
    assert "game_time" not in reviews._reviews

    async def ask(command, request):
        before = r.manager.render_chat_blocks.await_count
        reply = await r.send(command, request, voice)
        if voice:
            assert r.manager.render_chat_blocks.await_count == before
            return reply["message"]
        if r.manager.render_chat_blocks.await_count == before:
            return ""
        return r.manager.render_chat_blocks.await_args.args[0][0]["text"]

    first = await ask("/neko time", 1)
    assert first.startswith("⏳ ") and "🎮 ≤" in first and "Stop early" not in first
    await asyncio.sleep(0)
    if replace_round:
        r.session["round_id"] = "other"
    again = await ask("/neko advice", 2)
    assert ("🎮 ≤" in again) is not replace_round
    assert "Stop early" not in again
    if not replace_round:
        r.classify.assert_not_awaited()
        r.ordinary.assert_not_awaited()
    r.reasoner.assert_awaited_once()
    assert not reviews._tasks and reviews.last is None


@pytest.mark.parametrize("word,expected", [("cat", "guess"), ("给个提示", "hint"), ("我不猜了", "give_up")])
async def test_no_competing_consumer_for_original_game_controls(round_chat, word, expected):
    r = round_chat
    r.classify.return_value = {"intent": "chat", "confidence": 1}
    if expected == "hint":
        game._generate_persona_game_line.return_value = ("Try the ears.", "hint")
    result = await r.send(word, 1, True)
    assert result["kind"] == expected
    assert result.get("correct") is (expected == "guess")
    r.manager.render_chat_blocks.assert_not_awaited()
    r.generic.assert_not_awaited()
    r.reasoner.assert_awaited_once()


@pytest.mark.parametrize("voice", [False, True])
@pytest.mark.parametrize(
    "selection", ["game_time", "review_follow", "chat", "hint", "expired", "untrusted", "weak", "off", "give_up"],
)
async def test_clock_and_clue_can_share_the_original_game_reply(round_chat, monkeypatch, selection, voice):
    from main_routers.game_router._drawing_guess_models import _generate_persona_game_line
    from tests.unit.test_drawing_guess_router import _install_fake_character_llm

    r = round_chat
    if selection == "review_follow":
        await r.send("/neko time", 1, voice)
        r.manager.render_chat_blocks.reset_mock()
    if selection == "off":
        monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
    monkeypatch.setattr(game, "_generate_persona_game_line", _generate_persona_game_line)
    calls = []

    def on_response(_result):
        calls.append(True)
        if selection == "expired":
            r.session["phase"] = "word_picking"

    answer = "先看左右两边。" if selection != "untrusted" else "答案是猫。"
    choice = {"expired": "game_time", "untrusted": "hint", "weak": "game_time", "off": "game_time"}.get(
        selection, selection,
    )
    reply = {"intent": choice, "confidence": .4 if selection == "weak" else .96, "line": answer}
    _install_fake_character_llm(monkeypatch, json.dumps(reply), on_response=on_response)
    result = await r.send("刚才那个提示先放放，休息时间还来得及吗？", 2, voice)
    assert len(calls) == 1
    r.classify.assert_not_awaited()
    r.ordinary.assert_not_awaited()
    r.reasoner.assert_awaited_once()
    cards = r.manager.render_chat_blocks
    if selection in {"game_time", "review_follow"}:
        if voice:
            message = result["message"]
            assert result["source"] == "game_time"
            cards.assert_not_awaited()
        else:
            cards.assert_awaited_once()
            message = cards.await_args.args[0][0]["text"]
        assert message == "Stop early\nSame phase\nUpper bound"
    else:
        cards.assert_not_awaited()
        if voice:
            if selection == "expired":
                assert not result["handled"] and not result["message"]
            elif selection in {"untrusted", "weak", "give_up"}:
                assert result["message"] != answer and "猫" not in result["message"]
            else:
                assert result["kind"] == ("chat" if selection == "chat" else "hint")
                assert result["message"] == answer
    assert r.session["phase"] == ("word_picking" if selection == "expired" else "user_guessing")


async def test_unrelated_game_chat_preserves_the_original_voice_route(round_chat, monkeypatch):
    r = round_chat
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "0")
    result = await r.send("你画得有点抽象啊", 1, True)
    assert result["message"] == "Ordinary chat"
    assert "timing" not in r.classify.await_args.kwargs
    r.manager.render_chat_blocks.assert_not_awaited()
    r.ordinary.assert_awaited_once()
    r.generic.assert_not_awaited()


async def test_drawing_clock_is_stale_if_phase_changes_during_classification(round_chat):
    r = round_chat

    async def advance(**kwargs):
        r.session["phase"] = "word_picking"
        return {"intent": "game_time", "confidence": .95}

    r.classify.side_effect = advance
    await r.send("来不来得及啊", 1)
    r.manager.render_chat_blocks.assert_not_awaited()
    r.ordinary.assert_not_awaited()
    r.reasoner.assert_awaited_once()


def test_clock_intent_schema_never_changes_the_other_play_phase():
    args = dict(session={}, locale="zh-CN", lanlan_name="A", master_name="B", lanlan_prompt="", user_text="...")
    for phase, enabled, expected in [
        ("user_guessing", True, True), ("user_guessing", False, False), ("ai_guess_feedback", True, False),
    ]:
        prompt, _ = game._build_game_input_intent_prompts(**args, phase=phase, timing=enabled)
        assert ("game_time" in prompt) is expected
        assert ("review_follow" in prompt) is expected
    for kind in ("game_time", "review_follow"):
        raw = json.dumps({"intent": kind, "guess_text": "", "confidence": .94})
        assert game._parse_game_input_intent_payload(raw) is None
        assert game._parse_game_input_intent_payload(raw, timing=True)["intent"] == kind
