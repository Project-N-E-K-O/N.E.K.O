"""Exercise the ordinary input, request-view and voice transcript paths offline."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from config.prompts import prompts_turn_context as markers
from config.prompts.prompts_sys import normalize_sys_prompt_locale
from main_logic.proactive_chat.attention import Opportunity
from main_logic.role_runtime import expression, runtime
from utils.config_manager.reserved_schema import assign_new_character_uid

pytestmark = pytest.mark.unit


def _owner(monkeypatch, manager=None):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    if manager is None:
        manager = SimpleNamespace(lanlan_name="test")
    profile = {}
    assign_new_character_uid(profile)
    manager.character_basic_config = {manager.lanlan_name: profile}
    owner = runtime.get_runtime(manager)
    assert owner is not None
    return owner


def test_same_source_name_has_independent_per_role_lifetimes(monkeypatch):
    a, b = _owner(monkeypatch), _owner(monkeypatch)
    remove = expression.register(a, "role", lambda turn: lambda: "A")
    expression.register(b, "role", lambda turn: lambda: "B")
    read_a = expression.begin(a, "same", "text")
    read_b = expression.begin(b, "same", "text")
    assert (read_a(), read_b()) == ("A", "B")
    remove()
    expression.register(a, "role", lambda turn: lambda: "new")
    remove()
    assert read_a() is None
    replacement = expression.begin(a, "same", "text")
    assert replacement() == "new"
    a.revoke()
    assert replacement() is None and read_b() == "B"
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    assert read_b() is None and expression.begin(b, "new", "text") is None


def test_prepare_once_and_read_only_fresh_complete_facts(monkeypatch):
    owner = _owner(monkeypatch)
    seen = []
    valid = Mock(return_value="a" * 1536)

    def prepare(turn):
        seen.append(turn)
        return valid

    expression.register(owner, "broken", Mock(side_effect=ValueError), priority=5)
    expression.register(owner, "malformed", lambda turn: lambda: "语" * 513, priority=4)
    expression.register(owner, "plan", prepare, priority=3)
    expression.register(owner, "fallback", lambda turn: lambda: "ready")
    read = expression.begin(owner, "ask", "text")
    assert valid.call_count == 0
    assert read() == "a" * 1536
    valid.return_value = None
    assert read() == "ready"
    valid.side_effect = RuntimeError
    assert read() == "ready"
    assert len(seen) == 1 and seen[0].current()
    runtime.interrupt(owner.manager)
    assert not seen[0].current() and read() is None


def _reference(fact, language=None):
    lang = normalize_sys_prompt_locale(language)
    return "\n".join((
        markers.TURN_CONTEXT_TURN_BEGIN[lang], markers.TURN_CONTEXT_TURN_NOTE[lang],
        markers.TURN_CONTEXT_ROLE_HEADER[lang], fact,
        markers.TURN_CONTEXT_TURN_END[lang], markers.TURN_CONTEXT_TURN_CLOSING[lang],
    ))


def _insert_fact(recall, fact):
    begin, note, rest = recall.split("\n", 2)
    lang = next(key for key, line in markers.TURN_CONTEXT_TURN_BEGIN.items() if line == begin)
    assert note == markers.TURN_CONTEXT_TURN_NOTE[lang]
    return "\n".join((begin, note, markers.TURN_CONTEXT_ROLE_HEADER[lang], fact, rest))


@pytest.mark.parametrize("language, recall", [("zh-CN", None), (None, "original recall")])
def test_request_marks_role_facts_without_changing_recall_or_domain_reader(monkeypatch, language, recall):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    owner = _owner(monkeypatch)
    if language:
        owner.manager.user_language = language
    fact = "There are five minutes left."
    expression.register(owner, "fallback", lambda turn: lambda: "other fact")
    expression.register(owner, "plan", lambda turn: lambda: fact, priority=10)
    read = expression.begin(owner, "ask", "text")
    assert read() == fact
    base = HumanMessage(content=recall) if recall else None
    original = TurnContext(ephemeral=base, memory_ids=("m",) if recall else ())
    context = expression.with_advice(original, read)
    projected = context.request_ephemeral().content
    assert projected.count(fact) == 1 and "other fact" not in projected
    assert context.ephemeral is base and context.memory_ids == original.memory_ids
    assert projected == _reference(fact, language) + ("\n" + recall if recall else "")
    if base:
        assert base.content == recall
    runtime.interrupt(owner.manager)
    assert context.request_ephemeral() is base


@pytest.mark.parametrize("framed", [False, True])
def test_live_limit_includes_only_the_bytes_added_to_recall(monkeypatch, framed):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    owner = _owner(monkeypatch)
    # An existing Chinese frame wins over a different manager language.
    owner.manager.user_language = "en" if framed else "zh-CN"
    base = None
    if framed:
        base = HumanMessage(content="\n".join((
            markers.TURN_CONTEXT_TURN_BEGIN["zh"], markers.TURN_CONTEXT_TURN_NOTE["zh"],
            markers.TURN_CONTEXT_MEMORY_BEGIN["zh"], "原召回", markers.TURN_CONTEXT_MEMORY_END["zh"],
            markers.TURN_CONTEXT_TURN_END["zh"], markers.TURN_CONTEXT_TURN_CLOSING["zh"],
        )))
    overhead = markers.TURN_CONTEXT_ROLE_HEADER["zh"] + "\n\n" if framed else _reference("", "zh")
    fact = "x" * (1536 - len(overhead.encode("utf-8")))
    read = Mock(return_value=fact)
    expression.register(owner, "plan", lambda turn: read)
    context = expression.with_advice(TurnContext(ephemeral=base), expression.begin(owner, "ask", "text"))
    expected = _insert_fact(base.content, fact) if framed else _reference(fact, "zh")
    assert context.request_ephemeral().content == expected
    read.return_value = fact + "x"
    assert context.request_ephemeral() is base


def test_combined_budget_preserves_recall_and_never_truncates(monkeypatch):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    owner = _owner(monkeypatch)
    expression.register(owner, "choice", lambda turn: lambda: "合")
    added = _reference("合") + "\n"
    available = 6144 - len(added.encode("utf-8"))
    for size in (available, available + 1):
        base = HumanMessage(content="base")
        context = TurnContext(
            ephemeral=base, resident=HumanMessage(content="k" * (size - 4)),
            memory_ids=("m",), resident_ids=("r",),
        )
        kwargs = {"turn_context": context}
        expression.attach(kwargs, expression.begin(owner, "ask", "text"))
        combined = kwargs["turn_context"]
        if size == available:
            assert combined.request_ephemeral().content == added + base.content
        else:
            assert combined.request_ephemeral() is base
        assert combined.memory_ids == ("m",) and combined.resident_ids == ("r",)
        assert context.ephemeral is base and base.content == "base"


async def test_real_typed_entry_projects_after_recall_and_drops_on_replacement(monkeypatch):
    from tests.unit import test_core_game_route_memory_contract as fixtures
    from tests.unit.test_turn_context_providers import _assert_text_superseded, _drive_text_turn, _sent_text_kwargs

    factory = fixtures._make_callback_media_manager
    turns, openings = [], []
    pending = asyncio.get_running_loop().create_future()

    def prepare(turn):
        turns.append(turn)
        return lambda: "only-this-turn"

    def manager_with_role(session):
        manager = factory(session)
        owner = _owner(monkeypatch, manager)
        openings.append(Opportunity.capture(manager))
        expression.register(owner, "plan", prepare)
        expression.register(
            owner, "feedback", lambda _: lambda: pending.result() if pending.done() else None,
            priority=100,
        )
        return manager

    monkeypatch.setattr(fixtures, "_make_callback_media_manager", manager_with_role)
    seen = _sent_text_kwargs(await _drive_text_turn(monkeypatch))
    assert len(turns) == 1 and turns[0].source == "text"
    assert turns[0].can_read_advice
    assert turns[0].text == "芙宁娜是谁"
    assert turns[0].revision == openings[0].turn + 1 and not openings[0].current()
    context = seen["turn_context"]
    assert context.resident_ids == ("pack/芙宁娜",)
    assert context.request_ephemeral().content == _insert_fact(context.ephemeral.content, "only-this-turn")
    assert "海底捞" in context.request_ephemeral().content
    # The first request did not wait for feedback. A later round of this
    # same reply can see it, until the originating session is replaced.
    assert not pending.done()
    pending.set_result("ready-feedback")
    assert context.request_ephemeral().content == _insert_fact(context.ephemeral.content, "ready-feedback")
    turns[0].owner.manager.session = object()
    assert context.request_ephemeral() is context.ephemeral
    assert context.resident_ids == ("pack/芙宁娜",)
    _assert_text_superseded(await _drive_text_turn(monkeypatch, rotate_at="before_send"))
    assert len(turns) == 2

    # Carrying the same reply permits submission but neither the original
    # speech's recall nor its role advice may follow the rotated ID.
    carried = await _drive_text_turn(monkeypatch, rotate_at="before_send", carry=True)
    assert len(turns) == 3
    assert "turn_context" not in _sent_text_kwargs(carried)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_shared_request_view_rechecks_advice_and_leaves_history_intact(monkeypatch, provider):
    from main_logic.omni_offline_client import _genai_support
    from tests.unit.test_turn_context_request_view import (
        _client, _context, _handler, _saved, _text_step, _view,
    )

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    owner = _owner(monkeypatch)
    expression.register(owner, "plan", lambda turn: lambda: "only-this-turn")
    kwargs = {"turn_context": _context()}
    expression.attach(kwargs, expression.begin(owner, "ask", "text"))
    client = _client(provider, handler=_handler())
    client.script = [_text_step(provider, "one"), _text_step(provider, "two")]
    await client.stream_text("ask", **kwargs)
    await client.stream_text("next")
    first, after = (_view(r, provider) for r in client.requests)
    assert sum("only-this-turn" in text for _, text, _ in first) == 1
    assert not any("only-this-turn" in text for _, text, _ in after)
    assert "only-this-turn" not in _saved(client)
    assert "ask" in _saved(client)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_ready_review_keeps_current_facts_in_remaining_request_room(monkeypatch, provider):
    import json
    from dataclasses import replace
    from unittest.mock import AsyncMock

    from main_logic.omni_offline_client import _genai_support
    from main_logic.role_runtime import game_issue, resources, settings
    from tests.unit.test_role_supervisor import collect, reply, say
    from tests.unit.test_turn_context_request_view import _client, _context, _handler, _text_step, _view

    def answer(question, facts):
        data = json.loads(reply(question, facts))
        data["suggestion"] = "这一局的预计用时比出门前剩下的时间长，可以等回来再玩，这样不用担心中途离开。"
        data["conditions"] = "如果你仍按原计划出门，并且对局中途无法暂停。"
        return json.dumps(data, ensure_ascii=False)

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(game_issue, "time", SimpleNamespace(monotonic=lambda: 0.0))
    monkeypatch.setattr(resources, "inference_budget", resources.InferenceBudget())
    monkeypatch.setenv("NEKO_DELIBERATION", "1")
    monkeypatch.setenv("NEKO_DELIBERATION_LIMIT", "12")
    reason = AsyncMock(side_effect=answer)
    monkeypatch.setattr(settings, "configured_reasoner", lambda: reason)
    owner = _owner(monkeypatch)
    owner.manager.user_language = "zh-CN"
    try:
        host = owner.component("reviews")
        reads = Mock(wraps=host.read)
        monkeypatch.setattr(host, "read", reads)
        question = "我还有5分钟就得走，一局要12分钟，还来得及吗？"
        recall = "原召回"
        overhead = len((_reference("", "zh") + "\n" + recall).encode())
        base = _context(resident="k" * (6144 - overhead - 437), ephemeral=recall)
        kwargs = {"turn_context": base}
        expression.attach(kwargs, say(owner, question))
        context = kwargs["turn_context"]
        assert context.advice_room() == 437
        before = context.request_ephemeral().content
        assert '"appointment_in_s":"300"' in before and '"estimated_overrun_s":"420"' in before
        assert before.endswith("\n" + recall) and reads.call_count == 1
        await collect(host)
        full = replace(context, resident=None).request_ephemeral().content
        assert '"advice"' in full and len(full.encode()) - overhead > 437
        assert reads.call_count == 2
        client = _client(provider, handler=_handler())
        client.script = [_text_step(provider, "ok")]
        await client.stream_text(question, **kwargs)
        assert reads.call_count == 3
        assert before in [text for _, text, _ in _view(client.requests[0], provider)]
        assert context.ephemeral is base.ephemeral and context.resident is base.resident
        reason.assert_awaited_once()
    finally:
        await owner.aclose()


async def test_independent_transcript_reads_only_ready_advice_for_this_turn(monkeypatch):
    from main_logic import core
    from tests.unit.test_core_game_route_memory_contract import _make_transcript_manager
    from tests.unit.test_turn_context_request_view import _context

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    manager = _make_transcript_manager()
    manager._fire_task = lambda coro: coro.close()
    owner = _owner(monkeypatch, manager)
    read = Mock(return_value="ready-plan")
    prepare = Mock(return_value=read)
    expression.register(owner, "plan", prepare)
    slot = []
    base = _context()

    def accept(reader):
        # The rest of transcript handling may already yield to the event loop.
        context = expression.with_advice(base, reader)
        slot.append((context, context.request_ephemeral(), prepare.call_count))

    await manager.handle_input_transcript(
        "first", source="independent_asr", on_role_advice=accept,
        role_speech_rotation=("before-input", "accepted"),
    )
    [(context, initial, preparations)] = slot
    assert initial is base.ephemeral
    assert preparations == 0

    await asyncio.sleep(0)
    prepare.assert_called_once()
    turn = prepare.call_args.args[0]
    assert turn.can_read_advice and turn.text == "first"
    assert turn.speech_rotation == ("before-input", "accepted")
    read.assert_not_called()
    reference = _reference("ready-plan", getattr(manager, "user_language", None))
    assert context.request_ephemeral().content == reference + "\n" + base.ephemeral.content
    assert context.resident is base.resident and context.resident_ids == base.resident_ids
    assert base.read_advice is None

    runtime.interrupt(manager)
    assert context.request_ephemeral() is base.ephemeral
    read.assert_called_once()
    prepare.assert_called_once()


async def test_accepted_voice_expires_text_without_waiting_or_sending_an_extra_turn(monkeypatch):
    from main_logic import core
    from tests.unit.test_core_game_route_memory_contract import (
        _FakeGeminiVoiceBridgeSession, _make_transcript_manager,
    )

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    manager = _make_transcript_manager()
    manager.session = _FakeGeminiVoiceBridgeSession()
    manager._fire_task = lambda coro: coro.close()
    owner = _owner(monkeypatch, manager)
    turns = []
    read = Mock(return_value="not for native audio")

    def prepare(turn):
        turns.append(turn)
        return read

    expression.register(owner, "observation", prepare)
    original = expression.begin(owner, "earlier", "text")
    opening = Opportunity.capture(manager)
    await core.LLMSessionManager.handle_input_transcript(manager, "  声音里的下一句  ")
    assert original() is None and not opening.current()
    await asyncio.sleep(0)
    assert [(t.source, t.text, t.revision) for t in turns] == [
        ("text", "earlier", 0), ("voice", "声音里的下一句", 1),
    ]
    assert not turns[1].can_read_advice
    assert manager.session.primed == []
    assert manager._session_turn_count == 1
    assert manager.sync_message_queue.messages == [{
        "type": "user",
        "data": {"input_type": "transcript", "data": "声音里的下一句"},
    }]
    await core.LLMSessionManager.handle_input_transcript(manager, "typed echo", is_voice_source=False)
    await asyncio.sleep(0)
    assert owner.input_revision == 1 and len(turns) == 2
    read.assert_not_called()


async def test_native_session_replaced_before_observation_keeps_only_original_transcript(monkeypatch):
    from main_logic import core
    from tests.unit.test_core_game_route_memory_contract import (
        _FakeGeminiVoiceBridgeSession, _make_transcript_manager,
    )

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    manager = _make_transcript_manager()
    manager.session = original = _FakeGeminiVoiceBridgeSession()
    replacement = _FakeGeminiVoiceBridgeSession()

    async def replace_session(text):
        manager.session = replacement

    manager._broadcast_voice_transcript_observed = replace_session
    owner = _owner(monkeypatch, manager)
    prepare = Mock(return_value=None)
    expression.register(owner, "observation", prepare)
    await manager.handle_input_transcript("  下一句话  ")
    await asyncio.sleep(0)
    assert manager.session is replacement
    assert owner.input_revision == 1 and manager._session_turn_count == 1
    assert manager.sync_message_queue.messages == [{
        "type": "user",
        "data": {"input_type": "transcript", "data": "下一句话"},
    }]
    assert original.primed == replacement.primed == []
    prepare.assert_not_called()


@pytest.mark.parametrize("text", ["   ", "刚才这句话是你说的吧"])
async def test_empty_or_suppressed_voice_does_not_replace_a_prepared_answer(monkeypatch, text):
    from main_logic import core
    from tests.unit.test_core_game_route_memory_contract import _make_transcript_manager

    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    manager = _make_transcript_manager()
    manager._should_suppress_dirty_voice_transcript = bool
    owner = _owner(monkeypatch, manager)
    prepare = Mock(return_value=lambda: "ready")
    expression.register(owner, "observation", prepare)
    read = expression.begin(owner, "earlier", "text")
    opening = Opportunity.capture(manager)
    await manager.handle_input_transcript(text)
    await asyncio.sleep(0)
    assert owner.input_revision == 0 and read() == "ready" and opening.current()
    prepare.assert_called_once()


async def test_late_transcript_cannot_replace_a_new_sessions_prepared_fact(monkeypatch):
    manager = SimpleNamespace(lanlan_name="A", session=object())
    owner = _owner(monkeypatch, manager)
    prepared = []

    def prepare(turn):
        prepared.append(turn.text)
        return lambda: "current-plan"

    expression.register(owner, "plan", prepare)
    revision = owner.input_revision
    readers = []
    accept = expression.capture_voice_input(manager, on_role_advice=readers.append)
    assert accept is not None

    # Only the underlying session changes. No input has advanced the revision.
    manager.session = object()
    current = expression.begin(owner, "new question", "text")
    accept("old transcript")
    assert owner.input_revision == revision
    assert not readers
    await asyncio.sleep(0)
    assert prepared == ["new question"]
    assert current() == "current-plan"


async def test_voice_observation_waits_for_no_reader_and_expires_before_next_tick(monkeypatch):
    owner = _owner(monkeypatch)
    prepare = Mock()
    expression.register(owner, "observation", prepare)
    expression.observe_voice(owner.manager, "one")
    assert owner.input_revision == 1
    prepare.assert_not_called()
    runtime.interrupt(owner.manager)
    await asyncio.sleep(0)
    prepare.assert_not_called()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_user_correction_during_a_tool_call_keeps_only_the_original_context(monkeypatch, provider):
    from main_logic.omni_offline_client import _genai_support
    from tests.unit.test_turn_context_request_view import (
        _client, _context, _handler, _round_step, _saved, _text_step, _view,
    )

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    owner = _owner(monkeypatch)

    async def correct(call):
        runtime.interrupt(owner.manager)
        return await _handler()(call)

    expression.register(owner, "choice", lambda turn: lambda: "previous-choice")
    base = _context()
    kwargs = {"turn_context": base}
    expression.attach(kwargs, expression.begin(owner, "ask", "text"))
    client = _client(provider, handler=correct)
    client.script = [_round_step(provider, "c1"), _text_step(provider, "done")]
    await client.stream_text("ask", **kwargs)
    first, follow_up = [[text for _, text, _ in _view(req, provider)] for req in client.requests]
    assert any("previous-choice" in text for text in first)
    assert not any("previous-choice" in text for text in follow_up)
    assert base.ephemeral.content in follow_up
    assert "previous-choice" not in _saved(client)


@pytest.mark.parametrize("setting", [None, "0"])
async def test_typed_turn_without_a_role_is_unchanged(monkeypatch, setting):
    from tests.unit.test_turn_context_providers import _drive_text_turn, _sent_text_kwargs

    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    monkeypatch.setattr(expression, "begin", lambda *_: pytest.fail("unexpected role input"))
    context = _sent_text_kwargs(await _drive_text_turn(monkeypatch))["turn_context"]
    assert context.read_advice is None
    assert context.request_ephemeral() is context.ephemeral


@pytest.mark.parametrize("tight", [False, True])
def test_topic_precedes_background_and_optional_style_yields_to_budget(monkeypatch, tight):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    owner = _owner(monkeypatch)
    calls = Mock(return_value='{"mode":"work","length":"brief"}')
    expression.register(owner, "noise", lambda turn: lambda: "{bad", priority=90, background=True)
    expression.register(owner, "invalid", lambda turn: lambda: "{}", priority=80, background=True)
    expression.register(owner, "desk", lambda turn: calls, priority=70, background=True)
    expression.register(owner, "request", lambda turn: lambda: "first fact", priority=5)
    expression.register(owner, "extra", lambda turn: lambda: "other", priority=1)
    first = "first fact"
    room = 6144 - 1 - len(_reference(first).encode("utf-8"))
    base = HumanMessage(content="a" * room) if tight else None
    kwargs = {"turn_context": TurnContext(ephemeral=base)}
    expression.attach(kwargs, expression.begin(owner, "ask", "text"))
    message = kwargs["turn_context"].request_ephemeral()
    if base is None:
        extra = '{"reply_length":"brief","prefer":"one sentence unless asked for more"}'
        assert message.content == _reference(first + "\n" + extra)
    else:
        assert message.content == _reference(first) + "\n" + base.content
    assert calls.call_count <= 1
    runtime.interrupt(owner.manager)
    assert kwargs["turn_context"].request_ephemeral() is base


@pytest.mark.parametrize(
    "first, available, contribution",
    [
        pytest.param(r'{"mode":"\ud800"}', 40, None, id="escaped-surrogate"),
        pytest.param('{"mode":"too-long-for-wrapper"}', 40, None, id="oversized-wrapper"),
        pytest.param('{"mode":"work"}', 40, '{"role_observation":{"mode":"work"}}', id="fits"),
        pytest.param(
            '{"mode":"' + "x" * 50 + '","length":"brief"}', 70,
            '{"reply_length":"brief","prefer":"one sentence unless asked for more"}',
            id="only-length-fits",
        ),
    ],
)
def test_background_stops_at_first_usable_contribution(monkeypatch, first, available, contribution):
    from main_logic.omni_offline_client import TurnContext
    from utils.llm_client import HumanMessage

    owner = _owner(monkeypatch)
    fallback = Mock(return_value='{"mode":"ok"}')
    expression.register(owner, "first", lambda turn: lambda: first, priority=2, background=True)
    expression.register(owner, "fallback", lambda turn: fallback, priority=1, background=True)
    overhead = len(_reference("").encode("utf-8")) + 1
    base = HumanMessage(content="a" * (6144 - overhead - available))
    context = expression.with_advice(TurnContext(ephemeral=base), expression.begin(owner, "ask", "text"))
    message = context.request_ephemeral()
    assert fallback.call_count == int(contribution is None)
    expected = contribution or '{"role_observation":{"mode":"ok"}}'
    assert message.content == _reference(expected) + "\n" + base.content
    assert context.ephemeral is base


def test_invalid_background_is_absent_and_cannot_add_empty_messages(monkeypatch):
    owner = _owner(monkeypatch)
    expression.register(owner, "empty", lambda turn: lambda: '{"length":"default"}', background=True)
    expression.register(owner, "cancelled", lambda turn: lambda: None, background=True)
    kwargs = {}
    expression.attach(kwargs, expression.begin(owner, "ask", "text"))
    assert kwargs["turn_context"].request_ephemeral() is None


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_same_session_reload_drops_old_facts_but_keeps_recall(monkeypatch, provider):
    await _check_session_change(monkeypatch, provider, "reload")


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("change", ["replace", "attach", "return"])
async def test_session_change_without_new_input_preserves_only_recall(monkeypatch, provider, change):
    await _check_session_change(monkeypatch, provider, change)


async def _check_session_change(monkeypatch, provider, change):
    from main_logic.omni_offline_client import _genai_support
    from tests.unit.test_turn_context_request_view import (
        _client, _context, _handler, _saved, _text_step, _view,
    )

    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    original = None if change == "attach" else object()
    manager = SimpleNamespace(lanlan_name="A", session=original, _reload_generation=1)
    owner = _owner(monkeypatch, manager)
    revision = owner.input_revision
    read = Mock(return_value="local-plan")
    expression.register(owner, "plan", lambda turn: read)
    base = _context()
    first = {"turn_context": base}
    expression.attach(first, expression.begin(owner, "ask", "text"))

    if change == "reload":
        # No reader runs during the reload. The manager and session survive it.
        manager._reload_pending = True
        manager._reload_generation += 1
        manager._reload_pending = False
    else:
        manager.session = object()
        if change == "return":
            # Observing a different session retires this turn permanently.
            assert first["turn_context"].request_ephemeral() is base.ephemeral
            manager.session = original
    assert owner.input_revision == revision
    client = _client(provider, handler=_handler())
    client.script = [_text_step(provider, "one"), _text_step(provider, "two")]
    await client.stream_text("ask", **first)
    read.assert_not_called()
    fresh = {"turn_context": base}
    expression.attach(fresh, expression.begin(owner, "again", "text"))
    await client.stream_text("again", **fresh)

    before, after = [[text for _, text, _ in _view(req, provider)] for req in client.requests]
    assert base.ephemeral.content in before
    assert not any("local-plan" in text for text in before)
    assert sum("local-plan" in text for text in after) == 1
    assert "local-plan" not in _saved(client)


async def test_queued_voice_observation_expires_only_for_the_reloaded_role(monkeypatch):
    a, b = _owner(monkeypatch), _owner(monkeypatch)
    first, second = Mock(return_value=None), Mock(return_value=None)
    expression.register(a, "observation", first)
    expression.register(b, "observation", second)
    expression.observe_voice(a.manager, "before")
    expression.observe_voice(b.manager, "unchanged")
    a.manager._reload_pending = True
    a.manager._reload_generation = 1
    a.manager._reload_pending = False
    await asyncio.sleep(0)
    first.assert_not_called()
    second.assert_called_once()

    expression.observe_voice(a.manager, "after")
    first.assert_not_called()
    await asyncio.sleep(0)
    first.assert_called_once()
    assert first.call_args.args[0].text == "after"
