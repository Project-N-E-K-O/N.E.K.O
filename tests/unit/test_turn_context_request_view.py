"""Passive turn context in whole offline turns: prompt-cache friendly, never saved.

Only the provider transport is faked (``tests.unit.test_offline_turn_
cancellation_e2e._client``); ``stream_text``, the request view, the tool loop
and the executor are production code. Pinned here:

* a turn carrying context sends the same request prefix as a turn without
  it, byte for byte, with the blocks only after the user's message;
* the ephemeral block (corpus, memories) is gone from the next turn's
  request; the resident block (knowledge) stays at the same place, so the
  next request extends the previous one;
* neither block ever enters the saved history;
* a resident block is kept only once the provider answered its turn, follows
  its user message when that message is replaced, goes when the message
  leaves the history, and is trimmed oldest-first over its budget.
"""
import json
import time
from dataclasses import replace

import pytest

import main_logic.omni_offline_client._genai_support as _ofc_genai
import main_logic.omni_offline_client._turn_context as _turn_context_module
from main_logic.omni_offline_client import TurnContext
from main_logic.tool_calling import ToolResult
from tests.unit.test_offline_turn_cancellation_e2e import (
    _client, _gemini_calls, _text, _tool_calls,
)
from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart
from utils.llm_client import AIMessage, HumanMessage

pytestmark = pytest.mark.unit

_KNOWLEDGE = "======以下为参考知识======\n- [芙宁娜] 水神\n======以上为参考知识======"
_TURN = "======以下为本轮参考======\n往事\n======以上为本轮参考======"


@pytest.fixture(autouse=True)
def _genai_available(monkeypatch):
    monkeypatch.setattr(_ofc_genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)


def _context(*, resident=_KNOWLEDGE, ephemeral=_TURN, ids=("pack/芙宁娜",), tokens=50):
    return TurnContext(
        resident=HumanMessage(content=resident) if resident else None,
        resident_ids=tuple(ids) if resident else (),
        resident_tokens=tokens if resident else 0,
        ephemeral=HumanMessage(content=ephemeral) if ephemeral else None,
    )


def _text_step(provider, text):
    if provider == "gemini":
        return [_GenaiChunk([_GenaiPart(text=text)])]
    return [_text(text), _text("", "stop")]


def _round_step(provider, *ids):
    if provider == "gemini":
        return [_gemini_calls(*ids)]
    return [_tool_calls(*ids)]


def _view(request, provider):
    """(role, text) per request message, comparable across providers."""
    out = []
    for item in request:
        if provider == "gemini":
            text = "".join(getattr(part, "text", None) or "" for part in (item.parts or []))
            calls = [part.function_call.name for part in (item.parts or []) if getattr(part, "function_call", None)]
            out.append((item.role, text, tuple(calls)))
        elif isinstance(item, dict):
            calls = tuple(call["id"] for call in item.get("tool_calls") or ())
            out.append((item.get("role"), str(item.get("content") or ""), calls))
        else:
            out.append((item.type, item.content if isinstance(item.content, str) else json.dumps(item.content), ()))
    return out


def _saved(client):
    return json.dumps(
        [m if isinstance(m, dict) else m.content for m in client._conversation_history],
        ensure_ascii=False,
    )


def _handler():
    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})
    return handler


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_context_turn_extends_the_normal_prefix_and_the_next_turn_extends_it(provider):
    client = _client(provider, handler=_handler())
    client.script = [
        _text_step(provider, "回答一"),
        _text_step(provider, "回答二"),
        _text_step(provider, "回答三"),
    ]
    await client.stream_text("第一句")
    await client.stream_text("第二句", turn_context=_context())
    await client.stream_text("第三句")

    normal, with_context, after = (_view(r, provider) for r in client.requests)
    # The context turn's request starts with everything the normal turn sent.
    assert with_context[:len(normal)] == normal
    tail = [text for _role, text, _calls in with_context[len(normal):]]
    assert tail == ["回答一", "第二句", _KNOWLEDGE, _TURN], "blocks only after the user's message"
    # The next turn extends the context turn's request up to the knowledge
    # block: the resident block stays in place, the ephemeral one is gone.
    kept = with_context.index(next(item for item in with_context if item[1] == _TURN))
    assert after[:kept] == with_context[:kept]
    assert [text for _role, text, _calls in after[kept:]] == ["回答二", "第三句"]
    assert all(text != _TURN for _role, text, _calls in after)
    # Nothing of either block was saved.
    assert _KNOWLEDGE not in _saved(client) and _TURN not in _saved(client)
    assert client.resident_turn_context_ids() == ["pack/芙宁娜"]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_every_request_of_a_tool_turn_carries_both_blocks_before_its_round(provider):
    client = _client(provider, handler=_handler())
    client.script = [
        _round_step(provider, "c1"),
        _text_step(provider, "查好了"),
        _text_step(provider, "下一轮"),
    ]
    await client.stream_text("帮我查一下", turn_context=_context())
    await client.stream_text("谢谢")

    first, follow_up, next_turn = (_view(r, provider) for r in client.requests)
    assert follow_up[:len(first)] == first, "the tool loop's follow-up extends the first request"
    texts = [text for _role, text, _calls in follow_up]
    user_at = texts.index("帮我查一下")
    assert texts[user_at + 1:user_at + 3] == [_KNOWLEDGE, _TURN]
    assert any(calls for _role, _text_, calls in follow_up[user_at + 3:]), "the round follows the blocks"
    next_texts = [text for _role, text, _calls in next_turn]
    assert _KNOWLEDGE in next_texts and _TURN not in next_texts
    assert next_texts.index(_KNOWLEDGE) == next_texts.index("帮我查一下") + 1
    assert _KNOWLEDGE not in _saved(client) and _TURN not in _saved(client)


async def test_a_turn_the_provider_never_answered_keeps_no_resident_block():
    client = _client("openai", handler=_handler())
    client.script = [ValueError("boom"), _text_step("openai", "好的")]
    await client.stream_text("第一句", turn_context=_context())
    assert client.resident_turn_context_ids() == []
    await client.stream_text("第二句")
    assert all(text != _KNOWLEDGE for _r, text, _c in _view(client.requests[-1], "openai"))


async def test_the_resident_block_follows_its_replaced_user_message():
    client = _client("openai", handler=_handler())
    client.script = [_text_step("openai", "回答"), _text_step("openai", "再答")]
    await client.stream_text(
        "隐藏的脚手架提示", history_replacement_text="用户看得见的原话", turn_context=_context(),
    )
    await client.stream_text("下一句")
    texts = [text for _r, text, _c in _view(client.requests[-1], "openai")]
    assert "隐藏的脚手架提示" not in texts
    assert texts[texts.index("用户看得见的原话") + 1] == _KNOWLEDGE


async def test_a_wiped_history_drops_the_resident_block():
    client = _client("openai", handler=_handler())
    client.script = [_text_step("openai", "回答"), _text_step("openai", "再答")]
    await client.stream_text("第一句", turn_context=_context())
    client._conversation_history = [client._conversation_history[0]]
    assert client.resident_turn_context_ids() == []
    await client.stream_text("重新开始")
    assert all(text != _KNOWLEDGE for _r, text, _c in _view(client.requests[-1], "openai"))


def test_resident_blocks_over_budget_drop_the_oldest_first(monkeypatch):
    monkeypatch.setattr(_turn_context_module, "TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS", 100)
    client = _client("openai")
    anchors = [HumanMessage(content=f"问题{i}") for i in range(3)]
    client._conversation_history += [item for anchor in anchors for item in (anchor, AIMessage(content="答"))]
    entries = [
        client._register_resident_context(anchor, _context(ids=(f"card{i}",), tokens=40))
        for i, anchor in enumerate(anchors)
    ]
    for entry in entries:
        client._settle_resident_context(entry, delivered=True)
    assert client.resident_turn_context_ids() == ["card1", "card2"]


def test_a_block_alone_over_budget_is_still_kept(monkeypatch):
    monkeypatch.setattr(_turn_context_module, "TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS", 10)
    client = _client("openai")
    anchor = HumanMessage(content="问题")
    client._conversation_history.append(anchor)
    entry = client._register_resident_context(anchor, _context(tokens=40))
    client._settle_resident_context(entry, delivered=True)
    assert client.resident_turn_context_ids() == ["pack/芙宁娜"]


def test_the_resident_block_follows_its_message_when_old_images_are_evicted():
    client = _client("openai")

    def image_turn(text):
        return HumanMessage(content=[
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}},
            {"type": "text", "text": text},
        ])

    oldest = image_turn("第一张图")
    client._conversation_history += [oldest, AIMessage(content="看到了"), image_turn("第二张图")]
    entry = client._register_resident_context(oldest, _context())
    client._settle_resident_context(entry, delivered=True)

    client._evict_old_images(keep_turns=1)

    replaced = client._conversation_history[1]
    assert replaced is not oldest
    assert "第一张图" in str(replaced.content)
    assert "Historical image attachment record: 1" in str(replaced.content)
    assert client.resident_turn_context_ids() == ["pack/芙宁娜"]
    view = client._dialog_messages_for_provider(client._conversation_history)
    assert view[view.index(replaced) + 1].content == _KNOWLEDGE



def test_a_block_still_waiting_on_its_provider_does_not_exclude_its_cards():
    client = _client("openai")
    anchor = HumanMessage(content="问题")
    client._conversation_history.append(anchor)
    entry = client._register_resident_context(anchor, _context())
    assert client.resident_turn_context_ids() == [], "a superseding turn may still bring the card in"
    client._settle_resident_context(entry, delivered=True)
    assert client.resident_turn_context_ids() == ["pack/芙宁娜"]



def test_a_block_whose_cards_another_turn_delivered_meanwhile_is_dropped():
    client = _client("openai")
    first, second = HumanMessage(content="问题一"), HumanMessage(content="问题二")
    client._conversation_history += [first, AIMessage(content="答"), second]
    earlier = client._register_resident_context(first, _context())
    later = client._register_resident_context(second, _context())
    client._settle_resident_context(earlier, delivered=True)
    client._settle_resident_context(later, delivered=True)
    assert client.resident_turn_context_ids() == ["pack/芙宁娜"]
    view = client._dialog_messages_for_provider(client._conversation_history)
    assert sum(1 for item in view if getattr(item, "content", None) == _KNOWLEDGE) == 1



@pytest.mark.parametrize("with_resident", [False, True])
@pytest.mark.parametrize("with_ephemeral", [False, True])
def test_context_blocks_never_move_the_screen_projection_boundary(with_resident, with_ephemeral):
    from tests.unit.test_screen_history_stopgap import _COMMENT_A, _COMMENT_B

    # A chain spread over the assistant run right before the user's message:
    # only judged when that message is the turn's boundary.
    client = _client("openai")
    user = HumanMessage(content="那你继续说说。")
    client._conversation_history += [
        HumanMessage(content="陪我聊聊。"), AIMessage(content=_COMMENT_A), AIMessage(content=_COMMENT_B), user,
    ]
    plain = client._dialog_messages_for_provider(client._conversation_history)
    plain_ai = [item.content for item in plain if getattr(item, "type", None) == "ai"]
    assert len(plain_ai) == 1, "the run is cut to one comment on a plain turn"

    context = _context(
        resident=_KNOWLEDGE if with_resident else None,
        ephemeral=_TURN if with_ephemeral else None,
    )
    if with_resident:
        entry = client._register_resident_context(user, context)
        client._settle_resident_context(entry, delivered=True)
    instruction = context.ephemeral
    if instruction is not None:
        instruction.metadata["turn_context"] = "ephemeral"
    view = client._dialog_messages_for_provider(
        client._conversation_history, instruction=instruction, own_rounds=[],
    )
    view_ai = [item.content for item in view if getattr(item, "type", None) == "ai"]
    assert view_ai == plain_ai, "the context blocks are not the turn boundary"


def test_an_earlier_block_the_new_one_covers_is_dropped():
    client = _client("openai")
    first, second = HumanMessage(content="问题一"), HumanMessage(content="问题二")
    client._conversation_history += [first, AIMessage(content="答"), second]
    earlier = client._register_resident_context(first, _context(resident="块一", ids=("A",)))
    client._settle_resident_context(earlier, delivered=True)
    later = client._register_resident_context(second, _context(resident="块二", ids=("A", "B")))
    client._settle_resident_context(later, delivered=True)
    assert sorted(client.resident_turn_context_ids()) == ["A", "B"]
    contents = [getattr(item, "content", None) for item in client._dialog_messages_for_provider(client._conversation_history)]
    assert "块一" not in contents and "块二" in contents


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("action", ["global", "pack", "auto", "corpus", "entry", "remove", "missed-reply"])
async def test_knowledge_revocation_reaches_the_next_request(tmp_path, provider, action, monkeypatch):
    from main_logic import public_knowledge, turn_context
    from tests.knowledge_fixtures import _import, _pack, _started

    service = await _started(tmp_path)
    monkeypatch.setattr(public_knowledge, "_tool_available", True)
    monkeypatch.setattr(public_knowledge, "_next_check_at", float("inf"))
    monkeypatch.setattr(public_knowledge, "_confirmed_at", 0.0)
    monkeypatch.setattr(public_knowledge, "_listeners", set())

    async def query(_url, payload, *, deadline):
        result = await service.turn_context(**payload)
        return {**result, **service.availability()}

    monkeypatch.setattr(turn_context, "_post_json", query)
    try:
        for pack_id, title in [("lore", "Asterlake"), ("other", "Clearpeak")]:
            await _import(service, _pack(pack_id, entries=[{"title": title, "content": f"{title} reference."}]))
            await service.set_pack_auto_context(pack_id, True)
        client = _client(provider, handler=_handler())
        client.script = [_text_step(provider, reply) for reply in ("Lake", "Mountain", "Continue")]

        async def fetch(text):
            result = await turn_context._fetch_knowledge(
                1, text, client.resident_turn_context_ids(), "en", time.monotonic() + 3,
            )
            return turn_context.build_turn_context({"knowledge": result}, "en")

        for title in ("Asterlake", "Clearpeak"):
            context = await fetch(title)
            assert context and context.resident
            await client.stream_text(title, turn_context=context)
        assert len(client.resident_turn_context_ids()) == 2
        if action == "global":
            changed = await service.set_enabled(False)
        elif action == "pack":
            changed = await service.set_pack_enabled("lore", False)
        elif action == "auto":
            changed = await service.set_pack_auto_context("lore", False)
        elif action == "corpus":
            changed = await service.set_pack_material_type("lore", "corpus")
        elif action in ("entry", "missed-reply"):
            changed = await service.set_entry_disabled("lore", "Asterlake", True)
        else:
            changed = await service.remove_pack("lore")
        if action == "missed-reply":
            await fetch("unrelated")
        else:
            public_knowledge.note_availability({"ok": True, **changed, **service.availability()})
        await client.stream_text("continue")
        sent = [text for _, text, _ in _view(client.requests[-1], provider)]
        assert not any("Asterlake reference." in text for text in sent)
        assert any("Clearpeak reference." in text for text in sent) is (action != "global")
        assert len(client.resident_turn_context_ids()) == (0 if action == "global" else 1)
    finally:
        await service.stop()


@pytest.mark.parametrize("revoke", [True, False])
async def test_cache_downgrade_rechecks_the_resident_blocks_sent_on_this_request(revoke):
    from main_logic import public_knowledge

    client = _client("openai", handler=_handler())
    permission = public_knowledge.ResidentKnowledge()
    permission.card_ids = _context().resident_ids
    attempts = []
    sends = []

    async def stream(messages, before_cache_retry=None, **kwargs):
        attempts.append(messages)
        sends.append(messages)
        if len(attempts) == 1:
            if revoke:
                public_knowledge.note_availability({"ok": True, "pack_id": "pack", "auto_context": False})
                # Another reader can prune the live list before provider fallback.
                client.resident_turn_context_ids()
            if before_cache_retry and not await before_cache_retry():
                raise RuntimeError("cache_control rejected before the first token")
            sends.append(messages)
        for chunk in _text_step("openai", "Done"):
            yield chunk

    client.llm.astream = stream
    await client.stream_text("look up", turn_context=replace(_context(), resident_valid=permission))
    first, second = [[text for _, text, _ in _view(req, "openai")] for req in sends]
    assert _KNOWLEDGE in first and _TURN in second
    assert (_KNOWLEDGE in second) is not revoke
    assert len(attempts) == (2 if revoke else 1)


@pytest.mark.parametrize("change", [
    "unchanged", "expired", "replaced", "reset", "role", "session", "turn", "no_room",
    "closing_replaced", "closing_expired", "closing_unchanged",
])
async def test_duplex_card_cache_downgrade_rechecks_the_actual_payload(monkeypatch, change):
    """Exercise ChatOpenAI's cached-payload resend with only the SDK transport replaced."""
    import asyncio
    from types import SimpleNamespace

    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
    from main_logic.turn_context import prepare_duplex_cards
    from utils.llm_client import ChatOpenAI

    client = _client("openai", handler=_handler())
    old = {"role": ("Lan", "uid"), "status": "completed", "summary": "OLD-CARD"}
    cards = {"old": old, "kept": dict(old, summary="KEPT-CARD")}
    owner = SimpleNamespace(session=client, lanlan_name="Lan", _window_initial_uid="uid",
                            _task_outcome=SimpleNamespace(duplex_cards=cards), _user_turn_serial=1)
    context = TurnContext(
        ephemeral=HumanMessage(content="x" * 7000) if change == "no_room" else None,
        read_card=await prepare_duplex_cards(owner, client),
    )
    client._conversation_history.append(HumanMessage(content="earlier"))
    llm = ChatOpenAI(model="qwen3.8-flash", api_key="test", api_protocol="qwen",
                     base_url="http://127.0.0.1:1/v1", enable_cache_control=True, cache_conversation=True)
    attempts = []

    async def answer():
        yield SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content="ok"), finish_reason="stop",
        )], usage=None)

    class RejectedStream:
        def __aiter__(self):
            return self

        async def __anext__(self):
            error = RuntimeError("unknown field cache_control")
            error.status_code = 422
            raise error

        async def aclose(self):
            await asyncio.sleep(0)
            if change == "closing_replaced":
                cards["old"] = {"role": old["role"], "status": "completed", "summary": "NEW-CARD"}
            elif change == "closing_expired":
                old[CALLBACK_EXPIRES_AT_KEY] = 1.0

    async def create(**params):
        wire = json.dumps(params["messages"])
        attempts.append(wire)
        if "cache_control" in wire:
            if change.startswith("closing_"):
                return RejectedStream()
            if change == "expired":
                old[CALLBACK_EXPIRES_AT_KEY] = 1.0
            elif change == "replaced":
                cards["old"] = {"role": old["role"], "status": "completed", "summary": "NEW-CARD"}
            elif change == "reset":
                cards.clear()
            elif change == "role":
                owner._window_initial_uid = "other"
            elif change == "session":
                owner.session = object()
            elif change == "turn":
                owner._user_turn_serial += 1
            error = RuntimeError("unknown field cache_control")
            error.status_code = 400
            raise error
        return answer()

    try:
        monkeypatch.setattr(llm._aclient.chat.completions, "create", create)
        client.llm = llm
        await client.stream_text("task", turn_context=context)
        first, retry = attempts
        assert "cache_control" in first and "cache_control" not in retry
        assert ("OLD-CARD" in first) == (change != "no_room")
        assert ("OLD-CARD" in retry) == (change in ("unchanged", "closing_unchanged"))
        assert ("KEPT-CARD" in retry) == (change in ("unchanged", "expired", "replaced") or change.startswith("closing_"))
        assert "NEW-CARD" not in retry and "OLD-CARD" not in _saved(client)
        if change in ("replaced", "closing_replaced"):
            assert cards["old"]["summary"] == "NEW-CARD"
    finally:
        llm.close()


async def test_disable_during_lookup_drops_stale_knowledge_but_keeps_memory(monkeypatch):
    from main_logic import public_knowledge, turn_context

    async def query(_url, payload, *, deadline):
        public_knowledge.note_availability({"ok": True, "pack_id": "lore", "auto_context": False})
        # Re-enabling must not restore a block read from the old snapshot.
        public_knowledge.note_availability({"ok": True, "pack_id": "lore", "auto_context": True})
        return {"ok": True, "knowledge": {"context": "old body", "card_ids": ["lore/entry"]}}

    monkeypatch.setattr(turn_context, "_post_json", query)
    knowledge = await turn_context._fetch_knowledge(1, "entry", [], "en", time.monotonic() + 3)
    memory = {"result": "matched", "context": "recent memory", "memory_ids": ["m1"]}
    context = turn_context.build_turn_context({"knowledge": knowledge, "memory": memory}, "en")
    assert context.resident is None and context.resident_ids == ()
    assert "recent memory" in context.ephemeral.content
    assert context.memory_ids == ("m1",)


def test_only_confirmed_revocations_drop_the_affected_blocks():
    from main_logic import public_knowledge

    mixed = public_knowledge.ResidentKnowledge()
    mixed.card_ids = ("lore/first", "other/two")
    sibling = public_knowledge.ResidentKnowledge()
    sibling.card_ids = ("lore/second",)
    change = {"pack_id": "lore", "disabled": True, "revoked_card_ids": ["lore/first"]}
    public_knowledge.note_availability({"ok": False, **change})
    assert mixed() and sibling()
    public_knowledge.note_availability({"ok": True, **change})
    assert not mixed() and sibling()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("change", [{"pack_enabled": False}, {"effective_material_type": "corpus"}])
async def test_disable_between_tool_rounds_applies_before_the_follow_up(provider, change):
    from main_logic import public_knowledge

    async def disable(call):
        public_knowledge.note_availability({"ok": True, "pack_id": "pack", **change})
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})

    client = _client(provider, handler=disable)
    client.script = [_round_step(provider, "c1"), _text_step(provider, "Done")]
    permission = public_knowledge.ResidentKnowledge()
    permission.card_ids = _context().resident_ids
    await client.stream_text("look up", turn_context=replace(_context(), resident_valid=permission))
    first, second = [[text for _, text, _ in _view(req, provider)] for req in client.requests]
    assert _KNOWLEDGE in first and _KNOWLEDGE not in second
    assert _TURN in second and client.resident_turn_context_ids() == []


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("previous_dispatch", [False, True])
async def test_duplex_card_alone_reaches_stream_text_once(provider, previous_dispatch):
    """Neither an advice provider nor the NekoPower reminder is required."""
    from types import SimpleNamespace
    from main_logic.turn_context import prepare_duplex_cards, with_task_note

    client = _client(provider, handler=_handler())
    client.script = [_text_step(provider, "收到"), _text_step(provider, "好")]
    client.offers_tool = lambda name: previous_dispatch
    client.last_task_was_her_call = lambda name: previous_dispatch
    cards = {"one": {"role": ("Lan", "uid"), "status": "completed", "summary": "BLUE-CARD-135"}}
    owner = SimpleNamespace(
        session=client, lanlan_name="Lan", _window_initial_uid="uid", user_language="en",
        _task_outcome=SimpleNamespace(duplex_cards=cards), _user_turn_serial=1,
        tool_registry=SimpleNamespace(get=lambda name: SimpleNamespace(metadata={"source": "builtin"})),
    )
    card_reader = await prepare_duplex_cards(owner, client)
    context = with_task_note(owner, None, client, "上次的任务", card_reader=card_reader)
    assert context.read_advice is None and not context.task_note
    await client.stream_text("上次的任务", turn_context=context)
    await client.stream_text("接着说")
    first, second = (_view(request, provider) for request in client.requests)
    assert sum("BLUE-CARD-135" in content for _, content, _ in first) == 1
    assert not cards and not any("BLUE-CARD-135" in content for _, content, _ in second)
    assert "BLUE-CARD-135" not in _saved(client)


@pytest.mark.parametrize("failure", ["config", "session", "turn", "replacement", "expired", "sent",
                                     "rejected", "rejected_expired", "rejected_replaced", "server_error"])
async def test_duplex_card_native_config_fallback(monkeypatch, failure):
    from types import SimpleNamespace
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
    from main_logic.turn_context import prepare_duplex_cards, with_task_note

    client = _client("gemini", handler=_handler())
    client.script = [_text_step("openai", "ok")]
    client.offers_tool = lambda name: False
    card = {"role": ("Lan", "uid"), "status": "completed", "summary": "BLUE-CARD-135"}
    cards = {"one": card}
    owner = SimpleNamespace(
        session=client, lanlan_name="Lan", _window_initial_uid="uid", user_language="en",
        _task_outcome=SimpleNamespace(duplex_cards=cards), _user_turn_serial=1,
    )
    reader = await prepare_duplex_cards(owner, client)
    context = with_task_note(owner, None, client, "task", card_reader=reader)
    native = []

    def reject_config(**kwargs):
        if failure == "session":
            owner.session = object()
        elif failure == "turn":
            owner._user_turn_serial += 1
        elif failure == "replacement":
            cards["one"] = dict(card, summary="NEW-CARD")
        elif failure == "expired":
            card[CALLBACK_EXPIRES_AT_KEY] = 1.0
        raise ValueError("unsupported config")

    sent = failure in ("sent", "rejected", "rejected_expired", "rejected_replaced", "server_error")

    async def fail_native(**kwargs):
        from google.genai.errors import ClientError, ServerError

        native.append(_view(kwargs["contents"], "gemini"))
        if failure == "sent":
            raise TimeoutError("response lost")
        if failure == "rejected_expired":
            card[CALLBACK_EXPIRES_AT_KEY] = 1.0
        elif failure == "rejected_replaced":
            cards["one"] = {"role": card["role"], "status": "completed", "summary": "NEW-CARD"}
        # Identical error wording cannot turn an uncertain 5xx into a rejection.
        error = {"error": {"message": "function declarations are not supported on this model"}}
        if failure == "server_error":
            raise ServerError(503, error)
        raise ClientError(400, error)

    assert _ofc_genai._ensure_genai()
    if sent:
        monkeypatch.setattr(client._genai_client.aio.models, "generate_content_stream", fail_native)
    else:
        monkeypatch.setattr(_ofc_genai._genai_support_impl._genai_types, "GenerateContentConfig", reject_config)
    await client.stream_text("task", turn_context=context)
    assert client._genai_tools_unsupported == (failure != "sent")
    first, = client.requests
    fallback = _view(first, "openai")
    assert sum("BLUE-CARD-135" in text for _, text, _ in fallback) == (failure in ("config", "rejected"))
    assert not any("NEW-CARD" in text for _, text, _ in fallback)
    if sent:
        assert len(native) == 1 and any("BLUE-CARD-135" in text for _, text, _ in native[0])
    if failure in ("replacement", "rejected_replaced"):
        assert cards["one"]["summary"] == "NEW-CARD"
    if failure == "turn":
        later = await prepare_duplex_cards(owner, client)
        assert later is None or not later(6144)
    if failure in ("config", "sent", "rejected", "rejected_expired", "server_error"):
        assert not cards
    assert "BLUE-CARD-135" not in _saved(client)


@pytest.mark.parametrize("case", [
    "rejected", "rejected_422", "timeout", "server_error", "after_chunk", "no_room",
    "both_reject", "second_uncertain", "replaced_before_retry", "expired_before_retry",
])
async def test_duplex_card_across_lazy_native_and_compat_streams(monkeypatch, case):
    """The SDK returns a stream before it submits the request. Both endpoints may refuse tools."""
    from types import SimpleNamespace

    from google.genai.errors import ClientError, ServerError

    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
    from main_logic.turn_context import prepare_duplex_cards

    client = _client("gemini", handler=_handler())
    card = {"role": ("Lan", "uid"), "status": "completed", "summary": "LAZY-CARD"}
    cards = {"one": card}
    owner = SimpleNamespace(session=client, lanlan_name="Lan", _window_initial_uid="uid",
                            _task_outcome=SimpleNamespace(duplex_cards=cards), _user_turn_serial=1)
    context = TurnContext(
        ephemeral=HumanMessage(content="x" * 7000) if case == "no_room" else None,
        read_card=await prepare_duplex_cards(owner, client),
    )
    attempts = []

    def observe(messages, provider, tools):
        count = sum("LAZY-CARD" in text for _, text, _ in _view(messages, provider))
        attempts.append((provider, bool(tools), count))

    async def native(**kwargs):
        async def stream():
            observe(kwargs["contents"], "gemini", kwargs["config"].tools)
            if case == "after_chunk":
                yield _GenaiChunk([])
            error = {"error": {"message": "function declarations are not supported on this model"}}
            if case == "timeout":
                raise TimeoutError("response lost")
            if case == "server_error":
                raise ServerError(503, error)
            raise ClientError(422 if case == "rejected_422" else 400, error)
        return stream()

    twice = case in ("both_reject", "second_uncertain", "replaced_before_retry", "expired_before_retry")

    async def compat(messages, **kwargs):
        observe(messages, "openai", kwargs.get("tools"))
        if twice and kwargs.get("tools"):
            if case == "replaced_before_retry":
                cards["one"] = {"role": card["role"], "status": "completed", "summary": "NEW-CARD"}
            if case == "expired_before_retry":
                card[CALLBACK_EXPIRES_AT_KEY] = 1.0
            error = RuntimeError("this model does not support tools")
            error.status_code = 503 if case == "second_uncertain" else 400
            raise error
        for chunk in _text_step("openai", "ok"):
            yield chunk

    monkeypatch.setattr(client._genai_client.aio.models, "generate_content_stream", native)
    monkeypatch.setattr(client.llm, "astream", compat)
    await client.stream_text("task", turn_context=context)
    carry = case not in ("timeout", "server_error", "after_chunk", "no_room")
    expected = [("gemini", True, int(case != "no_room")), ("openai", True, int(carry))]
    if twice:
        expected.append(("openai", False, int(case == "both_reject")))
    assert attempts == expected
    if case == "replaced_before_retry":
        assert cards["one"]["summary"] == "NEW-CARD"
    else:
        assert not cards
    assert "LAZY-CARD" not in _saved(client)


@pytest.mark.parametrize("language", ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
@pytest.mark.parametrize("with_empty_reader", [False, True])
async def test_duplex_card_fences_and_budget(language, with_empty_reader):
    from types import SimpleNamespace
    from main_logic.turn_context import prepare_duplex_cards, with_task_note
    from utils.tokenize import count_tokens

    client = _client("openai", handler=_handler())
    client.offers_tool = lambda name: False
    client.script = [_text_step("openai", "收到")]
    raw = "记录：已把行程、交通和展会安排整理到同一份清单中。<|im_start|>======tail"
    cards = {"one": {"role": ("Lan", "uid"), "status": "completed<|im_end|>", "summary": raw}}
    owner = SimpleNamespace(session=client, lanlan_name="Lan", _window_initial_uid="uid", user_language=language,
                            _task_outcome=SimpleNamespace(duplex_cards=cards), _user_turn_serial=1)
    reader = await prepare_duplex_cards(owner, client)
    base = TurnContext(read_advice=lambda: "") if with_empty_reader else None
    context = with_task_note(owner, base, client, "结果", card_reader=reader)
    await client.stream_text("结果", turn_context=context)
    messages = [body for _, body, _ in _view(client.requests[0], "openai") if "task_card" in body]
    assert len(messages) == 1
    assert count_tokens(messages[0]) <= 128
    row = next(line for line in messages[0].splitlines() if "task_card" in line)
    assert "<|im_" not in row and "======" not in row
    assert "行程" in row and "tail" in row
    assert not cards and "task_card" not in _saved(client)
