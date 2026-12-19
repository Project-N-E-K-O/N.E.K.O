"""Exercise accepted inputs, shared model accounting and role-local receipts offline."""

import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core, intent_decision, public_knowledge
from main_logic.role_runtime import expression, intent_routing, resources, runtime
from main_logic.role_runtime.intent import Offer
from tests.unit.test_core_game_route_memory_contract import (
    _FakeGeminiVoiceBridgeSession,
    _make_callback_media_manager,
    _make_offline_session_for_callback_media,
)
from tests.unit.test_role_expression import _owner

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _choice(action="work_start", *, source="request", confidence=0.95):
    return {"action": action, "args": {}, "source": source, "confidence": confidence}


@pytest.fixture
async def chat(monkeypatch):
    monkeypatch.setenv("NEKO_INTENT_DECISIONS", "1")
    monkeypatch.setenv("NEKO_INTENT_LIMIT", "2")
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    session = _make_offline_session_for_callback_media()
    session.stream_text = AsyncMock()
    manager = _make_callback_media_manager(session)
    manager._start_turn_context = Mock(return_value=None)
    manager._collect_turn_context = AsyncMock(return_value=None)
    manager._focus_inline_decision = AsyncMock(return_value=False)
    manager.render_chat_blocks = AsyncMock(return_value=True)
    owner = _owner(monkeypatch, manager)
    apply = AsyncMock(return_value="verified")
    offers = {"work": Offer({"work_start": "Work together", "work_feedback": "Adjust pace"}, "", apply)}

    def module(name, package):
        return SimpleNamespace(capture=lambda turn: offers.get(name.removeprefix(".intent_")))

    monkeypatch.setattr(intent_routing, "import_module", module)
    monkeypatch.setattr(intent_decision, "decide", AsyncMock(return_value=_choice()))
    try:
        yield owner, offers, apply
    finally:
        await owner.aclose()


async def _type(owner, text, **kwargs):
    await owner.manager._process_stream_input({
        "input_type": "text", "source": "react-chat-window", "data": text, **kwargs,
    })


async def _finish(owner):
    task = owner.component("expression").intent_task
    if task:
        await asyncio.wait_for(task, timeout=2)


@pytest.mark.parametrize("voice", [False, True])
async def test_free_form_accepted_input_never_waits_for_a_decision(chat, voice):
    owner, _, apply = chat
    manager = owner.manager
    started, release = asyncio.Event(), asyncio.Event()
    text = "我得理理手头这些稿子，你和我一起坐会儿吧。"

    async def decide(message, *, reserve, **kwargs):
        assert message == text and reserve()
        started.set()
        await release.wait()
        return _choice()

    intent_decision.decide.side_effect = decide
    if voice:
        manager.session = _FakeGeminiVoiceBridgeSession()
        await asyncio.wait_for(manager.handle_input_transcript(text), timeout=2)
    else:
        await asyncio.wait_for(_type(owner, text), timeout=2)
    await asyncio.wait_for(started.wait(), timeout=2)
    apply.assert_not_awaited()
    assert any(item.kind == "intent" for item in owner.kernel.list_sessions())
    release.set()
    await _finish(owner)
    apply.assert_awaited_once_with("work_start", {}, "request")
    assert not any(item.kind == "intent" for item in owner.kernel.list_sessions())
    manager.render_chat_blocks.assert_awaited_once()
    assert manager.render_chat_blocks.await_args.kwargs["source"] == "system"
    if voice:
        assert manager._session_turn_count == 1 and manager.session.primed == []
    else:
        manager.session.stream_text.assert_awaited_once()


async def test_explicit_local_quiet_and_resume_never_ask_for_a_decision(chat):
    owner, offers, apply = chat
    work = owner.component("work")
    work.select("leisure")
    offers["viewing"] = Offer({"viewing_invite": "Invite"}, "", apply)
    intent_decision.decide.return_value = _choice("viewing_invite")
    await _type(owner, "/neko quiet")
    await _finish(owner)
    assert work.read()["initiative"] == "quiet"
    await _type(owner, "/neko resume")
    await _finish(owner)
    assert work.read()["initiative"] == "steady"
    intent_decision.decide.assert_not_awaited()
    apply.assert_not_awaited()


async def test_no_dispatch_on_commands_rejected_inputs_or_prompt_reads(chat, monkeypatch):
    owner, _, apply = chat
    expression.begin(owner, "hello", "text")
    await _type(owner, "/neko leisure")
    await _type(owner, "mixed", attachments=[{"type": "file"}])
    owner.manager._should_suppress_dirty_voice_transcript = lambda *_: True
    await owner.manager.handle_input_transcript("an echo")
    monkeypatch.delenv("NEKO_INTENT_DECISIONS")
    await _type(owner, "hello again")
    await asyncio.sleep(0)
    intent_decision.decide.assert_not_awaited()
    apply.assert_not_awaited()


@pytest.mark.parametrize("change", ["session", "connection", "interrupt", "reload", "disable", "language"])
async def test_old_decision_never_applies_even_when_cancellation_is_swallowed(chat, monkeypatch, change):
    owner, _, apply = chat
    started, release = asyncio.Event(), asyncio.Event()

    async def late(*args, reserve, **kwargs):
        assert reserve()
        started.set()
        # Emulate a provider returning a result even after the caller cancels.
        with suppress(asyncio.CancelledError):
            await release.wait()
        return _choice()

    intent_decision.decide.side_effect = late
    await _type(owner, "first")
    await asyncio.wait_for(started.wait(), timeout=2)
    task = owner.component("expression").intent_task
    if change == "session":
        owner.manager.session = object()
    elif change == "connection":
        owner.manager.websocket = object()
    elif change == "interrupt":
        runtime.interrupt(owner.manager)
    elif change == "reload":
        owner.manager._reload_generation = 1
    elif change == "disable":
        monkeypatch.delenv("NEKO_INTENT_DECISIONS")
    else:
        owner.manager.user_language = "en"
    release.set()
    await task
    apply.assert_not_awaited()
    assert resources.inference_budget.diagnostics()["active"] == 0


async def test_only_one_dispatch_per_turn_and_one_slot_per_actual_attempt(chat):
    owner, _, apply = chat

    async def each(*args, reserve, **kwargs):
        if reserve() and reserve():
            return _choice()
        return None

    intent_decision.decide.side_effect = each
    turn, _ = expression.prepare_input(owner, "choose", "text")
    intent_routing.dispatch(turn)
    intent_routing.dispatch(turn)
    await _finish(owner)
    intent_routing.dispatch(turn)
    intent_decision.decide.assert_awaited_once()
    await _type(owner, "next input")
    await _finish(owner)
    apply.assert_awaited_once()
    counts = resources.inference_budget.snapshot()
    assert counts["intent"]["attempts"] == 2 and counts["intent"]["active"] == 0
    assert counts["deliberation"]["attempts"] == 0


@pytest.mark.parametrize("sent", [True, False])
async def test_only_sent_cards_supply_a_short_action_anchor(chat, sent):
    owner, _, _ = chat
    owner.manager.render_chat_blocks.return_value = sent
    await _type(owner, "one")
    await _finish(owner)
    await _type(owner, "two")
    await _finish(owner)
    context = intent_decision.decide.await_args.kwargs["context"]
    assert ("work_start" in context) is sent
    assert "verified" not in context and "one" not in context


@pytest.mark.parametrize("action,source,confidence,accepted", [
    ("work_start", "context", 1.0, False),
    ("work_feedback", "context", 0.95, True),
    ("work_start", "request", 0.2, False),
    ("missing", "request", 1.0, False),
    ("work_start", "request", 1.0, True),
])
async def test_malformed_peer_does_not_disable_a_valid_offer(chat, action, source, confidence, accepted):
    owner, offers, apply = chat
    offers["stage"] = Offer({"stage_fake": ""}, "", apply)
    offers["game"] = Offer({"work_start": "wrong domain"}, "", AsyncMock())
    decision = _choice(action, source=source, confidence=confidence)
    if action == "work_feedback":
        decision["args"] = {"initiative": "quiet"}
    intent_decision.decide.return_value = decision
    await _type(owner, "hello")
    await _finish(owner)
    assert "stage_fake" not in intent_decision.decide.await_args.kwargs["options"]
    assert apply.await_count == int(accepted)
    assert owner.manager.render_chat_blocks.await_count == int(accepted and source == "request")


async def test_unrelated_branch_is_not_evicted_when_no_room_for_intent(chat):
    from main_logic.role_runtime.partitions import Partition
    from main_logic.role_runtime.sessions import SessionBusy

    owner, _, apply = chat
    peer = Partition("independent", priority=1, ttl=30, max_bytes=256)
    with peer.work(owner, preemptible=True) as handle:
        with pytest.raises(SessionBusy):
            for _ in range(20):
                owner.kernel.fork(owner.root, "busy", preemptible=True)
        turn, _ = expression.prepare_input(owner, "question", "text")
        intent_routing.dispatch(turn)
        await _finish(owner)
        intent_decision.decide.assert_not_awaited()
        apply.assert_not_awaited()
        assert owner.kernel.query(handle).status == "active"


async def test_read_only_decision_transfers_no_original_text_to_the_kernel(chat, monkeypatch):
    owner, offers, apply = chat
    args = {"length": "brief"}
    offers["work"] = Offer({"work_feedback": "Style"}, "", apply, {"work_feedback": {"length": "string"}})
    intent_decision.decide.return_value = dict(_choice("work_feedback"), args=args)
    publish = Mock(wraps=owner.kernel.publish)
    monkeypatch.setattr(owner.kernel, "publish", publish)
    await _type(owner, "private note")
    await _finish(owner)
    assert [call.args[1] for call in publish.call_args_list] == [{"action": "work_feedback", "source": "request"}]
    apply.assert_awaited_once_with("work_feedback", args, "request")


@pytest.mark.parametrize("change", ["disable", "language"])
async def test_switch_during_timer_preference_read_prevents_the_write(chat, monkeypatch, change):
    from main_logic.role_runtime import install_work, intent_work

    owner, _, _ = chat
    work = owner.component("work")
    prompted, release = asyncio.Event(), asyncio.Event()

    async def selected(feature):
        assert feature == "focus"
        prompted.set()
        await release.wait()
        return True

    monkeypatch.setattr(install_work, "selected", selected)
    monkeypatch.setattr(intent_routing, "_DOMAINS", ("work",))
    monkeypatch.setattr(intent_routing, "import_module", lambda *_: intent_work)
    intent_decision.decide.return_value = dict(
        _choice("work_timer"), args={"operation": "focus", "duration_s": 900},
    )
    await _type(owner, "陪我专心一刻钟")
    await asyncio.wait_for(prompted.wait(), timeout=2)
    if change == "disable":
        monkeypatch.delenv("NEKO_INTENT_DECISIONS")
    else:
        owner.manager.user_language = "en"
    release.set()
    await _finish(owner)
    assert not work.timer.timer_in_use()
    assert work.mode is None
    owner.manager.render_chat_blocks.assert_not_awaited()


async def test_action_guard_does_not_close_the_same_foreground_reader_or_unrelated_turn(chat):
    owner, offers, _ = chat
    turn, _ = expression.prepare_input(owner, "hello", "text")
    another, _ = expression.prepare_input(owner, "another", "text")
    started, release = asyncio.Event(), asyncio.Event()
    readers = []

    async def check_after_action():
        await release.wait()
        return turn.current(), another.current()

    async def apply(*_):
        readers.append(asyncio.create_task(check_after_action()))
        started.set()

    offers["work"] = Offer({"work_start": "Start"}, "", apply)
    intent_routing.dispatch(turn)
    await asyncio.wait_for(started.wait(), timeout=2)
    await _finish(owner)
    release.set()
    assert await readers[0] == (False, True)
    assert turn.current() and another.current()


@pytest.mark.parametrize("choice,expected", [
    ("yes", "brief"), ("no", "default"), ("offline", "default"), ("replaced", "natural"),
])
async def test_bound_length_change_releases_slot_before_confirming_the_same_target(chat, monkeypatch, choice, expected):
    from main_logic.role_runtime import intent_confirm, intent_work

    owner, _, _ = chat
    manager = owner.manager
    work = owner.component("work")
    monkeypatch.setattr(intent_routing, "_DOMAINS", ("work",))
    monkeypatch.setattr(intent_routing, "import_module", lambda *_: intent_work)
    frame_ready = asyncio.get_running_loop().create_future()

    async def send(frame):
        if frame.get("question"):
            frame_ready.set_result(frame)

    async def decide(*args, reserve, **kwargs):
        assert reserve()
        return dict(_choice("work_length"), args={"length": "brief"})

    intent_decision.decide.side_effect = decide
    if choice != "offline":
        from starlette.websockets import WebSocketState

        manager.websocket = SimpleNamespace(client_state=WebSocketState.CONNECTED, send_json=send)
    await _type(owner, "从现在起，每次回答都尽量简洁些吧。")
    if choice != "offline":
        frame = await asyncio.wait_for(frame_ready, timeout=2)
        pool = resources.inference_budget.snapshot()["intent"]
        assert pool["attempts"] == 1 and pool["active"] == 0
        assert not any(item.kind == "intent" for item in owner.kernel.list_sessions())
        assert work.length == "default"
        if choice == "replaced":
            work.control("length", "natural")
        reply = {"question_id": frame["question_id"], "choice": "no" if choice == "no" else "yes"}
        managers = {manager.lanlan_name: manager}
        assert intent_confirm.answer(frame["task_id"], reply, managers)
        assert not intent_confirm.answer(frame["task_id"], reply, managers)
    await _finish(owner)
    intent_decision.decide.assert_awaited_once()
    assert work.length == expected
    assert manager.render_chat_blocks.await_count == int(choice == "yes")


def _browser_comment(owner, monkeypatch, *, age=0):
    from importlib import import_module
    from time import monotonic

    from main_routers import browser_viewing

    # Use the installed domains and their real offer and receipt handling.
    monkeypatch.setattr(intent_routing, "import_module", import_module)
    manager = owner.manager
    manager._config_manager = SimpleNamespace()
    invite = SimpleNamespace(owner=owner, session=manager.session)
    page = browser_viewing.Viewing(None, None, invite, browser_viewing.ReadingBudget(limit=1))
    page.view.accept_browser(page)
    page.view.browser_started()
    # Stand in for the paired browser connection, keeping the real page branch.
    monkeypatch.setattr(page, "current", lambda: page.session is manager.session and page.branch.current())
    page.displayed = (1, monotonic() - age)
    page._remember(SimpleNamespace(line="原来还有备用仓！"))
    page._end_display()
    assert page.branch.read()["last_displayed_video_quip"] == "原来还有备用仓！"
    return page.view


async def test_browser_replay_after_text_speech_rotation(chat, monkeypatch):
    owner, _, _ = chat
    manager = owner.manager
    _browser_comment(owner, monkeypatch)
    previous = manager.current_speech_id
    intent_decision.decide.return_value = _choice("viewing_replay")
    await _type(owner, "刚才那句俏皮话我漏听了，能给我补一下嘛？")
    await _finish(owner)
    assert manager.current_speech_id != previous
    intent_decision.decide.assert_awaited_once()
    decision = intent_decision.decide.await_args
    assert "viewing_replay" in decision.kwargs["options"]
    assert "原来还有备用仓" not in str(decision)
    manager.render_chat_blocks.assert_awaited_once()
    card, = manager.render_chat_blocks.await_args.args[0]
    assert card["text"] == "“原来还有备用仓！”"


@pytest.mark.parametrize("change", ["intervening", "declined", "expired", "session", "later_speech"])
async def test_browser_replay_skips_unselected_or_stale_comment(chat, monkeypatch, change):
    owner, _, _ = chat
    manager = owner.manager
    view = _browser_comment(owner, monkeypatch, age=12 if change == "expired" else 0)
    if change == "intervening":
        manager.current_speech_id = "other-before-input"
    release = asyncio.Event()

    async def decide(*args, **kwargs):
        await release.wait()
        if change == "declined":
            return None
        if change == "expired":
            # Expire only the comment while the ten-second decision is live.
            now = owner.kernel._clock()
            monkeypatch.setattr(owner.kernel, "_clock", lambda: now + 4)
        elif change == "session":
            manager.session = object()
        elif change == "later_speech":
            manager.current_speech_id = "other-during-decision"
        return _choice("viewing_replay")

    intent_decision.decide.side_effect = decide
    await _type(owner, "刚才那句俏皮话我漏听了，能给我补一下嘛？")
    release.set()
    await _finish(owner)
    intent_decision.decide.assert_awaited_once()
    options = intent_decision.decide.await_args.kwargs["options"]
    assert ("viewing_replay" in options) is (change != "intervening")
    manager.render_chat_blocks.assert_not_awaited()
    assert view._receipt is None


async def test_browser_replay_local_question_is_not_repeated_by_card(chat, monkeypatch):
    owner, _, _ = chat
    _browser_comment(owner, monkeypatch)
    release = asyncio.Event()

    async def decide(*args, **kwargs):
        await release.wait()
        return _choice("viewing_replay")

    intent_decision.decide.side_effect = decide
    await _type(owner, "你刚才说什么？")
    context = owner.manager.session.stream_text.await_args.kwargs["turn_context"]
    assert "原来还有备用仓！" in context.read_advice()
    release.set()
    await _finish(owner)
    assert "viewing_replay" in intent_decision.decide.await_args.kwargs["options"]
    owner.manager.render_chat_blocks.assert_not_awaited()


@pytest.mark.parametrize("window", ["control", "before_rotation", "before_capture"])
async def test_browser_replay_cannot_span_an_extra_speech_rotation(chat, monkeypatch, window):
    owner, _, _ = chat
    manager = owner.manager
    view = _browser_comment(owner, monkeypatch)
    original, revision = manager.current_speech_id, owner.input_revision
    text = "你刚才说什么？" if window == "before_rotation" else "刚才那句俏皮话我漏听了，能给我补一下嘛？"
    message = {"input_type": "text", "source": "react-chat-window", "data": text}
    drop = {"input_type": "text", "source": "avatar-drop", "data": "A dropped file", "memory_text": "file.txt"}
    decisions = []
    release = asyncio.Event()

    async def decide(*args, options, **kwargs):
        decisions.append((manager.current_speech_id, "viewing_replay" in options))
        await release.wait()
        return _choice("viewing_replay")

    intent_decision.decide.side_effect = decide
    if window == "before_rotation":
        # The text reader exists, but this turn has not claimed its reply speech yet.
        activity = manager.send_user_activity

        async def overlap(speech):
            manager.send_user_activity = activity
            await activity(speech)
            await manager.stream_data(drop)

        manager.send_user_activity = overlap
        await manager.stream_data(message)
    elif window == "before_capture":
        # Text inputs are independent websocket tasks. The second one can rotate
        # speech again before the first one's background decision starts.
        await asyncio.gather(manager.stream_data(message), manager.stream_data(drop))
    else:
        await manager.stream_data(message)
    advice = None
    if window == "before_rotation":
        typed = manager.session.stream_text.await_args
        assert typed.args[0] == text
        context = typed.kwargs.get("turn_context")
        if context and context.read_advice:
            advice = context.read_advice()
    release.set()
    await _finish(owner)
    assert owner.input_revision == revision + 1
    replies = [data["sid"] for event, data in manager.state.events if event == core.SessionEvent.USER_INPUT]
    assert len({original, *replies}) == (2 if window == "control" else 3)
    assert manager.current_speech_id == replies[-1]
    if window == "control":
        assert decisions == [(replies[0], True)]
        manager.render_chat_blocks.assert_awaited_once()
        return
    assert "原来还有备用仓" not in (advice or "")
    manager.render_chat_blocks.assert_not_awaited()
    assert not decisions or decisions == [(replies[-1], False)]
    assert view._receipt is None


async def _abstain(*_, reserve, **kwargs):
    reserve()
    return None


async def test_staying_in_work_does_not_trigger_a_decision_on_every_message(chat, monkeypatch):
    from importlib import import_module

    owner, _, _ = chat
    monkeypatch.setattr(intent_routing, "import_module", import_module)
    owner.component("work").select("work")
    owner.manager._master_emotion = None
    intent_decision.decide.side_effect = _abstain
    for text in ("The leaves are turning gold", "The lake is almost still", "There goes a bird"):
        await _type(owner, text)
        await _finish(owner)
    assert owner.manager.session.stream_text.await_count == 3
    intent_decision.decide.assert_awaited_once()
    assert resources.inference_budget.snapshot()["intent"]["attempts"] == 1


async def test_only_this_inputs_emotion_result_can_prompt_another_decision(chat):
    owner, _, apply = chat
    manager = owner.manager
    manager._fire_task = asyncio.create_task
    intent_decision.decide.side_effect = _abstain
    high = SimpleNamespace(external_intent=0.99, confidence=1.0)
    started, release = asyncio.Event(), asyncio.Event()

    async def analyze(text, **kwargs):
        if text == "second":
            started.set()
            await release.wait()
            return high
        return high if text == "fourth" else None

    tracker = SimpleNamespace(latest=high, analyze=AsyncMock(side_effect=analyze))
    manager._master_emotion = tracker
    await _type(owner, "first")
    await _finish(owner)
    try:
        await asyncio.wait_for(_type(owner, "second"), 2)
        await asyncio.wait_for(started.wait(), 2)
        assert manager.session.stream_text.await_count == 2
        await _type(owner, "third")
    finally:
        release.set()
    await _finish(owner)
    await _type(owner, "fourth")
    await _finish(owner)
    assert manager.session.stream_text.await_count == tracker.analyze.await_count == 4
    assert [call.args[0] for call in intent_decision.decide.await_args_list] == ["first", "fourth"]
    assert resources.inference_budget.snapshot()["intent"]["attempts"] == 2
    apply.assert_not_awaited()


@pytest.mark.parametrize("configured,expected", [(None, 12), ("0", 0), ("2", 2), ("24", 24), ("bad", 0)])
async def test_intent_requests_share_an_hourly_limit_across_roles(monkeypatch, configured, expected):
    if configured is None:
        monkeypatch.delenv("NEKO_INTENT_LIMIT", raising=False)
    else:
        monkeypatch.setenv("NEKO_INTENT_LIMIT", configured)
    now = 0
    budget = resources.InferenceBudget(clock=lambda: now)
    for i in range(expected + 1):
        # Actual admission, including a failed request or parameter extraction,
        # is charged once. A preflight can never consume the quota.
        role = f"role-{i % 2}"
        assert budget.intent_available(role) is (i < expected)
        with budget.intent_attempt(role, explore=False, continuation=bool(i % 2)) as ok:
            assert ok is (i < expected)
    usage = budget.snapshot()
    assert usage["intent"]["attempts"] == expected
    assert usage["deliberation"]["attempts"] == 0
    now = resources.WINDOW_SECONDS
    assert budget.intent_available("other") is bool(expected)


async def test_no_signal_sampling_charges_the_second_call_and_rechecks_after_preflight(monkeypatch):
    monkeypatch.delenv("NEKO_INTENT_LIMIT", raising=False)
    now = 0
    budget = resources.InferenceBudget(clock=lambda: now, max_concurrent=2)
    assert budget.intent_available("a", explore=True)
    assert budget.intent_available("b", explore=True)

    def sample(role="a", *, continuation=False):
        return budget.intent_attempt(role, explore=True, continuation=continuation)

    with sample() as first, sample("b") as competing:
        assert first and not competing
    with sample(continuation=True) as extraction:
        assert extraction
    now = 899
    assert not budget.intent_available("b", explore=True)
    now = 900
    with sample("b") as following:
        assert following
    now = 1800
    with sample() as fourth:
        assert fourth
    assert not budget.intent_available("a", explore=True, continuation=True)
    now = 2700
    assert not budget.intent_available("b", explore=True)
    assert budget.intent_available("b")
    assert budget.snapshot()["intent"]["attempts"] == 4
    now = 3600
    assert budget.intent_available("b", explore=True)


async def test_stable_events_do_not_loosen_the_sampling_limit(chat, monkeypatch):
    owner, offers, apply = chat
    now = 0
    monkeypatch.delenv("NEKO_INTENT_LIMIT", raising=False)
    budget = resources.InferenceBudget(clock=lambda: now)
    monkeypatch.setattr(resources, "inference_budget", budget)
    intent_decision.decide.side_effect = _abstain
    for i in range(60):
        now = i * 60
        # The source creates a new offer on every turn, with only two
        # distinct real-world interactions over the entire hour.
        offers["game"] = Offer({"game_guide": "Show a guide"}, "", apply, focus=True, event=("round", i // 30))
        await _type(owner, f"chat {i}")
        await _finish(owner)
    assert [call.args[0] for call in intent_decision.decide.await_args_list] == [
        "chat 0", "chat 1", "chat 16", "chat 30", "chat 31", "chat 46",
    ]
    assert budget.snapshot()["intent"]["attempts"] == 6
    apply.assert_not_awaited()


async def test_active_scene_and_follow_up_outrank_background_domains_without_starvation(chat, monkeypatch):
    owner, offers, apply = chat
    monkeypatch.delenv("NEKO_INTENT_LIMIT", raising=False)
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    for name in intent_routing._DOMAINS:
        if name != "work":
            key = "viewing_replay" if name == "viewing" else f"{name}_read"
            offers[name] = Offer(
                {key: "Read the current result"}, "", apply,
                focus=name != "life", event=("shown", 1) if name == "viewing" else None,
            )
    observed = []

    async def choose(*args, options, reserve, **kwargs):
        assert reserve()
        observed.append({action.partition("_")[0] for action in options})
        if len(observed) == 1:
            return _choice("viewing_replay")
        return None

    intent_decision.decide.side_effect = choose
    for i in range(10):
        runtime.interrupt(owner.manager)
        if i == 1:
            offers["stage"] = Offer({"stage_read": "Current draft"}, "", apply, event=("draft", 2))
        turn, _ = expression.prepare_input(owner, f"request {i}", "text")
        reading = asyncio.get_running_loop().create_future()
        reading.set_result(SimpleNamespace(external_intent=1.0))
        intent_routing.dispatch(turn, emotion_task=reading)
        await _finish(owner)
    assert {"work", "viewing"} <= observed[0]
    assert observed[1] == {"work", "viewing", "stage"}
    assert all("work" in names and len(names) <= 3 for names in observed)
    assert set.union(*observed) == set(intent_routing._DOMAINS)
    apply.assert_awaited_once_with("viewing_replay", {}, "request")
