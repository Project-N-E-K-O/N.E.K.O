"""Production bootstrap and registry with a synthetic voice connection."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from main_logic.tool_calling import ToolDefinition, ToolRegistry
from tests.support.loop_waits import wait_until
from tests.unit.test_live_utterance import _bootstrap
from tests.unit.test_voice_live_sessions import Socket, caption, delegation


async def _ready(monkeypatch, route, name, handler, *, source="builtin"):
    sock = Socket()
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=sock))
    host, client = _bootstrap("openai", "gpt-live-1.2", "wss://api.openai.com/v1/realtime")
    registry = host.tool_registry = ToolRegistry()
    registry.register(ToolDefinition(name, "test", handler=handler, metadata={"source": source}))
    host._only_looks_up.return_value = True
    client.on_tool_call = registry.execute
    client.on_live_intent = AsyncMock(return_value=route)
    await client.connect("test persona")
    return host, client, sock


@pytest.mark.asyncio
@pytest.mark.parametrize(("route", "name", "field"), [
    ("memory", "recall_memory", "query"),
    ("progress", "query_tasks", "question"),
    ("knowledge", "query_public_knowledge", "query"),
])
@pytest.mark.parametrize("order", ["decision", "delegation", "no_signal"])
async def test_one_lookup_per_accepted_input(monkeypatch, route, name, field, order):
    handler = AsyncMock(return_value="blue")
    host, client, sock = await _ready(monkeypatch, route, name, handler)
    live = client.ws
    resume = asyncio.Event()

    async def judge(_):
        await resume.wait()
        return route

    client.on_live_intent.side_effect = judge
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        if order == "delegation":
            await live.handle(delegation("id"))
            await wait_until(lambda: live.judgment.request is not None, 1, poll=0)
        resume.set()
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        if order != "no_signal":
            await live.handle(delegation("id"))
            await live.handle(delegation("alias"))
            await asyncio.gather(*live.pending)
        handler.assert_awaited_once_with({field: "question"})
        client.on_live_intent.assert_awaited_once()
        sent = [e for e in sock.sent if e["type"] != "session.start"]
        assert len(sent) == 1 and sent[0]["type"] == "session.commentary.append"
        assert json.loads(sent[0]["content"]) == {
            "tool": name, "result": "blue", "action_confirmed": False,
        }
        assert sent[0].get("delegation_id") == ("id" if order == "delegation" else None)
        assert not client.has_tools()
    finally:
        resume.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["interrupt", "replace", "reload", "late", "oversize", "plugin"])
async def test_lookup_requires_the_same_builtin_and_current_input(monkeypatch, case):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "x" * 6000 if case == "oversize" else "saved"

    host, client, sock = await _ready(
        monkeypatch, "memory", "recall_memory", recall,
        source="plugin:test" if case == "plugin" else "builtin",
    )
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        if case != "plugin":
            await asyncio.wait_for(entered.wait(), 1)
        if case == "interrupt":
            live.dialogue.interrupt()
        elif case == "replace":
            host.session = None
        elif case == "reload":
            host._reload_pending = True
        elif case == "late":
            host._user_turn_serial += 1
        finish.set()
        await asyncio.gather(*live.pending)
        assert entered.is_set() == (case != "plugin")
        assert len(sock.sent) == 1
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
async def test_live_memory_uses_current_role_original_recall_pipeline(monkeypatch):
    from types import SimpleNamespace
    from main_logic.core.tool_calling import ToolCallingMixin
    from utils import internal_http_client

    async def lookup(args):
        return await ToolCallingMixin._handle_recall_memory_call(host, args)

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", lookup)
    host.user_language = "zh-CN"
    host.input_mode = "audio"
    host.memory_server_port = 25001
    host._render_recall_block_with_ids = ToolCallingMixin._render_recall_block_with_ids
    data = {"results": [{"id": "test", "text": "风筝是蓝色的", "tier": "fact"}]}
    response = SimpleNamespace(is_success=True, json=lambda: data)
    local = SimpleNamespace(post=AsyncMock(return_value=response))
    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: local)
    try:
        await client.ws.handle(caption("我上次选的风筝是什么颜色？"))
        await client.ws.dialogue.commit_input()
        await asyncio.gather(*client.ws.pending)
        local.post.assert_awaited_once()
        assert local.post.await_args.args[0].endswith("/query_memory/synthetic")
        assert local.post.await_args.kwargs["json"]["with_prior"] is True
        assert "蓝色" in json.loads(sock.sent[-1]["content"])["result"]
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_expired_id_is_dropped_and_the_tool_fact_is_sent_once(monkeypatch):
    from main_logic.omni_realtime_client._live_dialogue import LiveDelegation

    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "blue"

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", AsyncMock(side_effect=recall))
    client.on_live_delegation = AsyncMock(return_value=None)
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        loop = asyncio.get_running_loop()
        now = loop.time
        # Simulate an older request near expiry without extending the
        # independent timeout for the in-flight memory read.
        await live.judgment.read(LiveDelegation("early", 100, "question"), deadline=now() + 0.5)
        monkeypatch.setattr(loop, "time", lambda: now() + 1)
        finish.set()
        await asyncio.gather(*live.pending)
        # The lookup window is still open: send it as if nothing was requested,
        # never under the expired ID.
        writes = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert len(writes) == 1 and writes[0].get("delegation_id") is None
        assert json.loads(writes[0]["content"])["result"] == "blue"
        await live.handle(delegation("late"))
        await asyncio.gather(*live.pending)
        assert len(sock.sent) == 2
        # A refused write is the one case where the later request gets it.
        await live.handle({"type": "error", "error": {
            "type": "invalid_request_error", "client_event_id": writes[0]["event_id"],
        }})
        await asyncio.gather(*live.pending)
        assert [item.get("delegation_id") for item in sock.sent[2:]] == ["late"]
        assert json.loads(sock.sent[-1]["content"])["result"] == "blue"
        client.on_live_intent.assert_awaited_once()
        client.on_live_delegation.assert_awaited_once()
        host.tool_registry.get("recall_memory").handler.assert_awaited_once()
    finally:
        finish.set()
        await client.close()


def _cut_off_sends(monkeypatch, live):
    """Hand each result to the transport, then cancel while its buffer drains."""
    send = live.socket.send

    async def congested(raw):
        await send(raw)
        if json.loads(raw)["type"] == "session.commentary.append":
            raise asyncio.CancelledError

    monkeypatch.setattr(live.socket, "send", congested)


@pytest.mark.asyncio
async def test_a_write_cut_off_by_the_timeout_is_not_delivered_twice(monkeypatch):
    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", AsyncMock(return_value="blue"))
    client.on_live_delegation = AsyncMock(return_value=None)
    live = client.ws
    _cut_off_sends(monkeypatch, live)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending, return_exceptions=True)
        await live.handle(delegation("late"))
        await asyncio.gather(*live.pending, return_exceptions=True)
        writes = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert len(writes) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["id_expires", "window_closes", "speech"])
@pytest.mark.usefixtures("wall_clock_timeouts")  # The moved clock closes the window.
async def test_id_expiring_behind_a_queued_frame_still_leaves_the_lookup_window(monkeypatch, case):
    from main_logic.omni_realtime_client._live_dialogue import LiveDelegation

    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "blue"

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", AsyncMock(side_effect=recall))
    client.on_live_delegation = AsyncMock(return_value=None)
    live = client.ws
    loop = asyncio.get_running_loop()
    now, skipped = loop.time, 0.0
    monkeypatch.setattr(loop, "time", lambda: now() + skipped)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        await live.judgment.read(LiveDelegation("early", 100, "question"), deadline=loop.time() + 1)
        async with live.updates.lock:
            size = 12000 if case == "speech" else 1600
            sending = asyncio.create_task(client.stream_audio(b"\x00\x10" * size))
            await asyncio.sleep(0)
            finish.set()
            while live.judgment._tool_result is None:
                await asyncio.sleep(0)
            assert not sending.done()
            # The result is ready in time; the ID runs out behind the frame.
            skipped = 6.0 if case == "window_closes" else 2.0
        await sending
        await asyncio.gather(*live.pending, return_exceptions=True)
        sent = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert [item.get("delegation_id") for item in sent] == ([None] if case == "id_expires" else [])
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["noise", "speech", "interrupt"])
async def test_read_without_delegation_keeps_result_through_inflight_pcm(monkeypatch, case):
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        return "blue"

    handler = AsyncMock(side_effect=recall)
    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", handler)
    live = client.ws
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        async with live.updates.lock:
            size = 12000 if case == "speech" else 1600
            sending = asyncio.create_task(client.stream_audio(b"\x00\x10" * size))
            await asyncio.sleep(0)
            assert not sending.done()
            finish.set()
            # The read completes before the outstanding frame clears.
            await wait_until(lambda: live.judgment._tool_result is not None, 1, poll=0)
            if case == "interrupt":
                live.dialogue.interrupt()
        await sending
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        handler.assert_awaited_once()
        sent = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert len(sent) == int(case == "noise")
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("case", ["several", "one_long"])
async def test_knowledge_hits_reach_live_within_its_update_limit(monkeypatch, live, case):
    """Three full cards pass the update limit; Live gets the ones that fit, others all of them."""
    from types import SimpleNamespace

    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.omni_realtime_client._live_updates import MAX_UPDATE_TOKENS
    from services.knowledge.models import title_key
    from services.knowledge.querying import QueryEngine
    from services.knowledge.render import RenderCard
    from utils import internal_http_client
    from utils.tokenize import count_tokens

    sizes = [6, 6, 60] if case == "several" else [60, 60, 60]
    cards = [
        RenderCard(
            title=f"条目{i}", material_type="knowledge", summary="",
            content="她说：\"风筝是蓝色的。\"" * size + f"结尾{i}", source_name="demo", source_license="CC0",
        )
        for i, size in enumerate(sizes)
    ]
    entries = {
        i: SimpleNamespace(
            pack_id="p", title=card.title, summary=card.summary, content=card.content, disabled=False,
        )
        for i, card in enumerate(cards)
    }
    record = SimpleNamespace(
        effective_material_type="knowledge", source=SimpleNamespace(name="demo", license="CC0"),
        disabled_titles=(),
    )
    registry = SimpleNamespace(packs={"p": record})
    runtime = SimpleNamespace(
        _registry=registry,
        _store=SimpleNamespace(fetch_entries=lambda ids: entries),
        _current_packs=lambda ids, registry: {"p"},
    )
    engine = QueryEngine(runtime)
    monkeypatch.setattr(engine, "_excerpt_bodies", lambda entry, chunk: [entry.content])
    ranked = [SimpleNamespace(entry_id=i, semantic_chunk=None) for i in entries]
    shown = []

    async def post(url, *, json, timeout):
        # The production route passes this body field straight to the renderer.
        budget = {"max_tokens": json["max_tokens"]} if "max_tokens" in json else {}
        hits, context = engine._render(ranked, "", json["language"], registry, **budget)
        shown.append([title_key(hit["title"]) for hit in hits])
        payload = {"ok": True, "result": "matched", "context": context, "hits": hits}
        return SimpleNamespace(is_success=True, json=lambda: payload)

    monkeypatch.setattr(internal_http_client, "get_internal_http_client", lambda: SimpleNamespace(post=post))

    async def lookup(args):
        return await ToolCallingMixin._handle_public_knowledge_call(host, args)

    host, client, sock = await _ready(monkeypatch, "knowledge", "query_public_knowledge", lookup)
    host.user_language = "zh-CN"
    host.memory_server_port = 25001
    try:
        if not live:
            host.session = SimpleNamespace(_is_openai_live=False)
            block = await lookup({"query": "风筝"})
            assert len(shown[0]) == 3
            assert all(f"[条目{i}]" in block for i in range(3))
            return
        await client.ws.handle(caption("风筝是什么颜色？"))
        await client.ws.dialogue.commit_input()
        await asyncio.gather(*client.ws.pending)
        sent = [item for item in sock.sent if item["type"] == "session.commentary.append"]
        assert len(sent) == 1
        assert count_tokens(sent[0]["content"]) <= MAX_UPDATE_TOKENS
        block = json.loads(sent[0]["content"])["result"]
        assert "蓝色" in block and block.split("\n")[-1].startswith("======")
        if case == "several":
            # Two whole cards; the third is left out instead of cut in half.
            assert "结尾0" in block and "结尾1" in block and "条目2" not in block
            assert len(shown[0]) == 2
        else:
            # The best match is shortened, the others are left out.
            assert "条目0" in block and "结尾0" not in block and "条目1" not in block
            assert len(shown[0]) == 1
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [None, "before", "during", "next_turn"])
@pytest.mark.parametrize("case", ["sent", "oversize", "error", "timeout", "unsent", "cut_off"])
async def test_waiting_bubble_goes_out_with_a_lookup_that_sent_nothing(monkeypatch, case, other):
    """Only the lookup's own bubble; one shared with or taken by another tool stays."""
    from main_logic.core.focus import FocusMixin
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.core.turn import TurnMixin
    from main_logic.tool_calling import ToolCall

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    entered, finish = asyncio.Event(), asyncio.Event()

    async def recall(_):
        entered.set()
        await finish.wait()
        if case == "error":
            raise RuntimeError("failed")
        return "x" * 6000 if case == "oversize" else "blue"

    host, client, sock = await _ready(monkeypatch, "memory", "recall_memory", recall)
    live = client.ws
    host.tool_registry.register(ToolDefinition("other", "test", handler=AsyncMock(return_value="ok")))
    host.current_speech_id = "speech"
    host._turn_has_spoken = host._tool_wait_bubble = host._focus_thinking_active = False
    host._turn_provisional_acts = set()
    host._turn_toolkit_outcomes = []
    host._focus_thinking_lock = None
    host.websocket = host.websocket_lock = None
    host._tool_dispatch = None
    host._is_screen_toolkit_call = ToolCallingMixin._is_screen_toolkit_call
    host._defers_acted_mark = lambda name: False
    fired = []
    host._fire_task = lambda coro: fired.append(asyncio.ensure_future(coro))
    host._push_focus_thinking = FocusMixin._push_focus_thinking.__get__(host)
    host._drop_tool_wait_bubble = TurnMixin._drop_tool_wait_bubble.__get__(host)

    async def dispatch(call):
        return await ToolCallingMixin._on_tool_call(host, call, invoking_session=client)

    client.on_tool_call = dispatch
    another = ToolCall(name="other", arguments={}, call_id="other")
    window = asyncio.timeout
    if case == "timeout":
        from main_logic.omni_realtime_client import _live_judgment

        monkeypatch.setattr(_live_judgment.asyncio, "timeout", lambda _: window(0.2))
    if case == "cut_off":  # Whether it arrived is unknown, so do not wait for her.
        _cut_off_sends(monkeypatch, live)
    try:
        if other == "before":
            await dispatch(another)
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        assert host._focus_thinking_active is True
        if other == "during":
            await dispatch(another)
        elif other == "next_turn":
            # The turn ends and a later one waits for a tool of its own.
            host._drop_tool_wait_bubble()
            await asyncio.gather(*fired)
            await dispatch(another)
        if case == "unsent":
            live.dialogue.interrupt()
        if case != "timeout":
            finish.set()
        await asyncio.gather(*live.pending, return_exceptions=True)
        await asyncio.gather(*fired)
        assert len(sock.sent) == 1 + (case in ("sent", "cut_off"))
        lit = case == "sent" or other is not None
        assert host._focus_thinking_active is lit
        assert host._tool_wait_bubble is lit
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
async def test_an_oversize_result_is_logged_without_its_content(monkeypatch):
    from main_logic import live_lookup

    lines = []
    monkeypatch.setattr(live_lookup.logger, "info", lambda message, *args: lines.append(message % args))
    for text in ("private " * 700, "private " * 499):
        host, client, sock = await _ready(
            monkeypatch, "memory", "recall_memory", AsyncMock(return_value=text),
        )
        try:
            await client.ws.handle(caption("question"))
            await client.ws.dialogue.commit_input()
            await asyncio.gather(*client.ws.pending)
            assert len(sock.sent) == 1
        finally:
            await client.close()
    assert len(lines) == 2
    assert all("recall_memory" in line and "private" not in line for line in lines)
