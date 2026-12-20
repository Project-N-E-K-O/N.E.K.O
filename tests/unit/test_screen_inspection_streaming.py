"""Exercise real stream_text emission and persisted reply for literal title pipes."""

import asyncio
import base64
import copy
import io
import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import pytest
from PIL import Image

from main_logic.omni_offline_client import OmniOfflineClient, TurnContext
from utils.llm_client import SystemMessage, LLMStreamChunk
from tests.unit.test_screen_inspection import saved_screen_consent  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("prefix_size", [0, 32])
@pytest.mark.parametrize("visual", ["none", "attachment", "proactive", "plugin"])
def test_a_title_with_pipes_comes_out_whole_with_any_attachment(
    prefix_size, visual, monkeypatch
):
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)

    async def run():
        c = object.__new__(OmniOfflineClient)
        c._conversation_history = [SystemMessage(content="sys")]
        b = io.BytesIO()
        Image.new("RGB", (32, 32), "white").save(b, "PNG")
        pixels = base64.b64encode(b.getvalue()).decode()
        c._pending_images = [pixels] if visual == "attachment" else []
        c._pending_plugin_images = [pixels] if visual == "plugin" else []
        c._proactive_image_to_inject = pixels if visual == "proactive" else None
        # Staged for this history so stream_text really attaches it.
        c._proactive_image_staged_at = time.monotonic()
        c._proactive_image_history_len = len(c._conversation_history)
        c.master_name = "M"
        c.lanlan_name = "L"
        c.llm = SimpleNamespace(max_completion_tokens=2000)
        c.model = "test"
        c.vision_model = None
        c.max_response_rerolls = 0
        c.max_response_length = 2000
        c._prefix_buffer_size = prefix_size
        c.enable_response_guard = False
        c._recent_responses = []
        c._max_recent_responses = 5
        c._repetition_threshold = 0.8
        c._is_responding = False
        c._skip_next_response = False
        for hook in (
            "on_input_transcript",
            "on_status_message",
            "on_response_discarded",
            "on_response_done",
            "on_text_delta",
            "on_thinking_active",
            "on_output_transcript",
            "on_repetition_detected",
        ):
            setattr(c, hook, None)
        c.on_text_delta = AsyncMock()
        c._begin_reasoning_stream = MagicMock()
        c._notify_reasoning_done = AsyncMock()
        c.switch_model = AsyncMock()
        c._publish_provider_frames = MagicMock()
        c._fire_bus_task = lambda coro: coro.close()
        parts = ["CS336 |", " Spring 2026 ", "| Lecture 6."]

        requests = []

        async def stream(messages, **kwargs):
            requests.append("image_url" in str(messages) or "inline_data" in str(messages))
            for part in parts:
                yield LLMStreamChunk(content=part)
            yield LLMStreamChunk(content="", finish_reason="stop")

        c._astream_visible_with_tools = stream
        await c.stream_text("Read the title")
        actual = "".join(call.args[0] for call in c.on_text_delta.await_args_list)
        expected = "CS336 | Spring 2026 | Lecture 6."
        assert requests == [visual != "none"]
        assert actual == expected
        assert c._conversation_history[-1].content == expected

    asyncio.run(run())


@pytest.mark.parametrize("tool_name", ["toolkit", "plugin_camera"])
def test_real_tool_loop_carries_overview_window_and_crop_to_final_request(tool_name, monkeypatch):
    from main_logic.tool_calling import ToolDefinition, ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text, _emitted
    from tests.unit.test_offline_provider_frame_publish import _png_b64

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)

    async def run():
        names = [tool_name] * 4
        is_screen = tool_name == "toolkit"

        async def handler(call):
            return ToolResult(
                call_id=call.call_id,
                name=call.name,
                output={"status": "captured"},
                images=[ToolImage(data_b64=_png_b64(32, 32), mime="image/png")],
                screen_evidence=is_screen,
            )

        client = _client(handler=handler, cap=6)
        client._tool_definitions = [
            ToolDefinition(
                name=name,
                description=name,
                parameters={"type": "object", "properties": {}},
            )
            for name in set(names)
        ]
        args_json = '{"component":"screen","action":"overview"}' if is_screen else "{}"
        client.script = [
            [
                LLMStreamChunk(
                    content="",
                    finish_reason="tool_calls",
                    tool_call_deltas=[
                        {
                            "index": 0,
                            "id": str(i),
                            "type": "function",
                            "function": {"name": name, "arguments": args_json},
                        }
                    ],
                )
            ]
            for i, name in enumerate(names)
        ]
        client.script.append([_text("Title | Part one | Part two."), _text("", "stop")])
        # Capture immutable request images: production releases slots after the turn.
        provider = client.llm.astream
        image_counts = []

        def record(messages, **kwargs):
            image_counts.append(
                sum(
                    1
                    for message in messages
                    if isinstance(message, dict)
                    for part in (
                        message.get("content", [])
                        if isinstance(message.get("content"), list)
                        else []
                    )
                    if isinstance(part, dict) and part.get("type") == "image_url"
                )
            )
            return provider(messages, **kwargs)

        client.llm.astream = record
        await client.stream_text("Inspect the named app and verify its small text")
        if is_screen:
            assert image_counts == [0, 1, 2, 3, 4]
        else:
            assert image_counts[-1] > 0  # images reached the final request
        # Literal pipes pass whichever tool the image came from.
        expected = "Title | Part one | Part two."
        assert "".join(_emitted(client)) == expected
        assert client._conversation_history[-1].content == expected

    asyncio.run(run())


@pytest.mark.parametrize("reason", ["disabled", "scope_changed", "superseded"])
@pytest.mark.parametrize("same_round", [False, True])
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_screen_denial_releases_evidence_before_followup(reason, same_round, provider, monkeypatch):
    import main_logic.omni_offline_client._genai_support as genai
    from main_logic.tool_calling import ToolDefinition, ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall

    monkeypatch.setattr(genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    pixels = _png_b64(32, 32)
    private_title = "private-window-title-before-revocation"

    async def handler(call):
        if call.call_id == "overview":
            return ToolResult(
                call_id=call.call_id, name=call.name,
                output={
                    "status": "captured", "snapshot_id": "old-snapshot",
                    "windows": [{"window_id": "window:9", "title": private_title}],
                },
                images=[ToolImage(data_b64=pixels, mime="image/png")],
                screen_evidence=True,
            )
        return ToolResult(
            call_id=call.call_id, name=call.name,
            output={"status": "unavailable", "reason": reason}, is_error=True,
            screen_evidence=True,
        )

    screen_args = {"component": "screen", "action": "overview"}

    def tool_calls(*ids):
        if provider == "gemini":
            return _GenaiChunk([
                _GenaiPart(function_call=_GenaiFunctionCall("toolkit", args=screen_args, id_=call_id))
                for call_id in ids
            ])
        return LLMStreamChunk(
            content="", finish_reason="tool_calls",
            tool_call_deltas=[
                {
                    "index": index, "id": call_id, "type": "function",
                    "function": {"name": "toolkit", "arguments": json.dumps(screen_args)},
                }
                for index, call_id in enumerate(ids)
            ],
        )

    client = _client(provider, handler=handler, cap=4)
    client._tool_definitions = [ToolDefinition(
        name="toolkit", description="toolkit",
        parameters={"type": "object", "properties": {}},
    )]
    answer = ([_text("Reading is unavailable."), _text("", "stop")] if provider == "openai"
              else [_GenaiChunk([_GenaiPart(text="Reading is unavailable.")])])
    client.script = (
        [[tool_calls("overview", "denied")]] if same_round else
        [[tool_calls("overview")], [tool_calls("denied")]]
    ) + [answer]
    requests = []
    if provider == "openai":
        original = client.llm.astream

        def record(messages, **kwargs):
            requests.append(copy.deepcopy(messages))
            return original(messages, **kwargs)

        client.llm.astream = record
    else:
        original = client._genai_client.aio.models.generate_content_stream

        async def record(**kwargs):
            requests.append(copy.deepcopy(kwargs["contents"]))
            return await original(**kwargs)

        client._genai_client.aio.models.generate_content_stream = record
    await client.stream_text("Read the current screen")

    def image_data(view):
        if provider == "gemini":
            return [base64.b64encode(part.inline_data.data).decode()
                    for content in view for part in content.parts if part.inline_data]
        return [part["image_url"]["url"].split(",", 1)[1]
                for message in view if isinstance(message, dict)
                and isinstance(message.get("content"), list)
                for part in message["content"] if part.get("type") == "image_url"]

    def request_text(view):
        if provider == "gemini":
            view = [content.model_dump() for content in view]
        return json.dumps(view, ensure_ascii=False, default=repr)

    assert len(requests) == (2 if same_round else 3)
    if not same_round:
        assert pixels in image_data(requests[1]) and private_title in request_text(requests[1])
    after = request_text(requests[-1])
    assert not image_data(requests[-1]) and private_title not in after
    assert "old-snapshot" not in after
    if provider == "openai":
        replies = [message for message in requests[-1]
                   if isinstance(message, dict) and message.get("role") == "tool"]
        assert [message["tool_call_id"] for message in replies] == ["overview", "denied"]
        outputs = [json.loads(message["content"]) for message in replies]
    else:
        replies = [part.function_response for content in requests[-1]
                   for part in content.parts if part.function_response]
        assert [reply.name for reply in replies] == ["toolkit"] * 2
        outputs = [reply.response for reply in replies]
    assert outputs[0]["status"] == "released"
    assert outputs[1]["reason"] == reason


def test_screen_source_does_not_add_a_recurring_system_notice():
    from tests.unit.test_offline_turn_cancellation_e2e import _client
    from main_logic.tool_calling import ToolDefinition

    client = _client()
    client._tool_definitions = [
        ToolDefinition(name="toolkit", description="toolkit", parameters={})
    ]
    client._screen_inspection_last_source = {
        "source_id": "window:7",
        "title": "Checklist",
        "captured_at": 123,
    }
    original = list(client._conversation_history)
    view = client._dialog_messages_for_provider(original)
    assert view == original
    assert client._conversation_history == original
    client._tool_definitions = []
    assert client._dialog_messages_for_provider(original) == original


def _screen_routing_client(provider, monkeypatch):
    """Real capture, registry, image routing and provider loop; fake only I/O."""
    import main_logic.omni_offline_client._genai_support as genai
    from main_logic.core.tool_calling import ToolCallingMixin
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from tests.unit.test_screen_inspection import fixture
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall

    monkeypatch.setattr(genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    manager, captures = fixture()
    client = _client(provider, cap=2)
    # Bus copies are collected, not closed unrun: a screen frame they would
    # publish is checked by awaiting them (``_published_screen_frames``).
    client._publish_provider_frames = AsyncMock()
    client.bus_copies = []
    client._fire_bus_task = client.bus_copies.append
    manager.session = client
    manager._proactive_vision_enabled = True
    manager._register_toolkit_tool()
    client._tool_definitions = manager.tool_registry.all()
    client.vision_model = "gemini-2.5-pro" if provider == "gemini" else "vision-test"
    client.vision_api_protocol = "gemini" if provider == "gemini" else ""
    client.vision_base_url = None
    client.vision_api_key = "fake"

    async def handler(call):
        return await ToolCallingMixin._on_tool_call(manager, call, invoking_session=client)

    client.on_tool_call = handler
    screen_args = {"component": "screen", "action": "overview"}
    if provider == "gemini":
        client.script = [
            [_GenaiChunk([_GenaiPart(
                function_call=_GenaiFunctionCall("toolkit", args=screen_args, id_="capture")
            )])],
            [_GenaiChunk([_GenaiPart(text="The tool has finished.")])],
        ]
    else:
        client.script = [[LLMStreamChunk(
            content="", finish_reason="tool_calls", tool_call_deltas=[{
                "index": 0, "id": "capture", "type": "function",
                "function": {"name": "toolkit", "arguments": json.dumps(screen_args)},
            }],
        )], [_text("The tool has finished."), _text("", "stop")]]
    requests = []
    if provider == "gemini":
        original = client._genai_client.aio.models.generate_content_stream

        async def record(**kwargs):
            requests.append(copy.deepcopy(kwargs["contents"]))
            return await original(**kwargs)

        client._genai_client.aio.models.generate_content_stream = record
    else:
        original = client.llm.astream

        def record(messages, **kwargs):
            requests.append(copy.deepcopy(messages))
            return original(messages, **kwargs)

        client.llm.astream = record
    return manager, client, captures, requests


async def _published_screen_frames(client):
    """Run the bus copies queued so far; the screen frames they published."""
    while client.bus_copies:
        await client.bus_copies.pop(0)
    return [
        meta for call in client._publish_provider_frames.await_args_list
        for meta in (call.kwargs.get("metadatas") or ())
        if meta.get("tool_name") == "toolkit"
    ]


def _screen_routing_request(view, provider):
    if provider == "gemini":
        images = [part.inline_data for content in view for part in content.parts if part.inline_data]
        outputs = [part.function_response.response for content in view for part in content.parts
                   if part.function_response]
        text = json.dumps([content.model_dump() for content in view], ensure_ascii=False, default=repr)
    else:
        images = [part for message in view if isinstance(message, dict)
                  and isinstance(message.get("content"), list)
                  for part in message["content"] if part.get("type") == "image_url"]
        outputs = [json.loads(message["content"]) for message in view
                   if isinstance(message, dict) and message.get("role") == "tool"]
        text = json.dumps(view, ensure_ascii=False, default=repr)
    return images, outputs, text


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("consent", ["unchanged", "disabled", "reenabled"])
@pytest.mark.parametrize("route", ["ready", "failed"])
async def test_image_route_rechecks_capture_consent_before_provider_request(provider, consent, route, monkeypatch):
    from main_logic.core.proactive import ProactiveMixin

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    preparing, release = asyncio.Event(), asyncio.Event()

    async def switch_model(model, *, use_vision_config, abandon_if=None):
        assert model == client.vision_model and use_vision_config is True
        preparing.set()
        await release.wait()
        if route == "failed":
            raise RuntimeError("vision route unavailable")

    client.switch_model = switch_model
    task = asyncio.create_task(client.stream_text("Read the current screen"))
    try:
        await asyncio.wait_for(preparing.wait(), 5)
        assert len(captures) == len(requests) == 1
        snapshot_id = next(iter(manager._screen_inspection_state["images"]))
        if consent != "unchanged":
            ProactiveMixin.update_proactive_vision_consent(manager, False)
            if consent == "reenabled":
                ProactiveMixin.update_proactive_vision_consent(manager, True)
        release.set()
        await asyncio.wait_for(task, 5)
        assert len(requests) == 2
        images, outputs, text = _screen_routing_request(requests[-1], provider)
        assert len(outputs) == 1
        if consent == "unchanged":
            assert outputs[0]["status"] == "captured"
            assert "Test APP" in text and snapshot_id in text
            assert len(images) == (1 if route == "ready" else 0)
            if route == "failed":
                assert outputs[0]["_image_warnings"]
        else:
            assert images == []
            assert "Test APP" not in text and snapshot_id not in text
            assert outputs[0]["status"] == "unavailable"
            assert outputs[0]["reason"] == ("disabled" if consent == "disabled" else "superseded")
            assert await _published_screen_frames(client) == []
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("reenable", [False, True])
async def test_mixed_tool_batch_revalidates_screen_consent_after_slow_tool(provider, reenable, monkeypatch):
    from main_logic.core.proactive import ProactiveMixin
    from main_logic.tool_calling import ToolDefinition
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall
    from tests.unit.test_offline_turn_cancellation_e2e import _text

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()

    async def slow_recall(arguments):
        # Local handlers receive the call's argument dict, not the ToolCall.
        started.set()
        await release.wait()
        return {"ok": True}

    recall = ToolDefinition(
        name="recall_memory", description="slow memory lookup",
        parameters={"type": "object", "properties": {}},
        handler=slow_recall, metadata={"source": "builtin"},
    )
    manager.tool_registry.register(recall)
    client._tool_definitions.append(recall)
    client.prepare_for_tool_images = AsyncMock(return_value=True)

    screen_args = {"component": "screen", "action": "overview"}
    if provider == "gemini":
        client.script = [
            [_GenaiChunk([
                _GenaiPart(function_call=_GenaiFunctionCall("toolkit", args=screen_args, id_="capture")),
                _GenaiPart(function_call=_GenaiFunctionCall("recall_memory", id_="memory")),
            ])],
            [_GenaiChunk([_GenaiPart(text="The tool batch has finished.")])],
        ]
    else:
        client.script = [[LLMStreamChunk(
            content="", finish_reason="tool_calls", tool_call_deltas=[
                {"index": 0, "id": "capture", "type": "function",
                 "function": {"name": "toolkit", "arguments": json.dumps(screen_args)}},
                {"index": 1, "id": "memory", "type": "function",
                 "function": {"name": "recall_memory", "arguments": "{}"}},
            ],
        )], [_text("The tool batch has finished."), _text("", "stop")]]

    task = asyncio.create_task(client.stream_text("Read the current screen and recall relevant memory"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert len(captures) == 1
        snapshot_id = next(iter(manager._screen_inspection_state["images"]))
        ProactiveMixin.update_proactive_vision_consent(manager, False)
        if reenable:
            ProactiveMixin.update_proactive_vision_consent(manager, True)
        release.set()
        await asyncio.wait_for(task, 5)

        assert len(requests) == 2
        assert manager._screen_inspection_state["images"] == {}
        images, outputs, text = _screen_routing_request(requests[-1], provider)
        assert images == []
        assert "Test APP" not in text and snapshot_id not in text
        screen_outputs = [item for item in outputs if item.get("status") == "released"]
        assert len(screen_outputs) == 1
        assert any(item.get("ok") is True for item in outputs)
        assert await _published_screen_frames(client) == []
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("reenable", [False, True])
async def test_screen_consent_is_rechecked_after_tool_round_yields(provider, reenable, monkeypatch):
    from main_logic.core.proactive import ProactiveMixin

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.switch_model = AsyncMock(return_value=None)
    original_revalidate = client._revalidate_screen_capture_slots
    revoked = False
    captured_snapshot_id = None

    async def revoke_between_rounds(slots, bus_frames):
        nonlocal revoked, captured_snapshot_id
        if not revoked and any(len(slot) >= 5 and slot[4] is not None for slot in slots):
            captured_snapshot_id = next(iter(manager._screen_inspection_state["images"]))
            # This hook runs at the top of the next provider iteration, after
            # the previous tool-round sentinel yielded to the outer stream.
            ProactiveMixin.update_proactive_vision_consent(manager, False)
            if reenable:
                ProactiveMixin.update_proactive_vision_consent(manager, True)
            revoked = True
        return await original_revalidate(slots, bus_frames)

    client._revalidate_screen_capture_slots = revoke_between_rounds
    task = asyncio.create_task(client.stream_text("Read the current screen"))
    try:
        await asyncio.wait_for(task, 5)
        assert revoked
        assert len(captures) == 1
        assert len(requests) == 2
        images, outputs, text = _screen_routing_request(requests[-1], provider)
        assert images == []
        assert "Test APP" not in text
        assert captured_snapshot_id not in text
        assert len(outputs) == 1 and outputs[0]["status"] == "released"
        assert manager._screen_inspection_state["images"] == {}
        assert await _published_screen_frames(client) == []
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_cancellation_during_image_route_never_sends_capture(provider, monkeypatch):
    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    preparing, release = asyncio.Event(), asyncio.Event()

    async def switch_model(*args, **kwargs):
        preparing.set()
        await release.wait()

    client.switch_model = switch_model
    task = asyncio.create_task(client.stream_text("Read the current screen"))
    try:
        await asyncio.wait_for(preparing.wait(), 5)
        assert len(captures) == len(requests) == 1
        snapshot_id = next(iter(manager._screen_inspection_state["images"]))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(requests) == 1
        history = json.dumps(client._conversation_history, default=repr)
        assert "Test APP" not in history and snapshot_id not in history
        assert await _published_screen_frames(client) == []
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("reenable", [False, True])
async def test_forced_finalization_rechecks_screen_consent(provider, reenable, monkeypatch):
    """With the tool budget spent, the tool-less final request is a send boundary too."""
    from main_logic.core.proactive import ProactiveMixin

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    client.max_tool_iterations = 1
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.switch_model = AsyncMock(return_value=None)
    original_revalidate = client._revalidate_screen_capture_slots
    revoked = False
    captured_snapshot_id = None

    async def revoke_before_final_request(slots, bus_frames):
        nonlocal revoked, captured_snapshot_id
        if not revoked and any(len(slot) >= 5 and slot[4] is not None for slot in slots):
            # Only the forced finalization sees a capture slot when the
            # budget is one round: the revocation lands right before it.
            captured_snapshot_id = next(iter(manager._screen_inspection_state["images"]))
            ProactiveMixin.update_proactive_vision_consent(manager, False)
            if reenable:
                ProactiveMixin.update_proactive_vision_consent(manager, True)
            revoked = True
        return await original_revalidate(slots, bus_frames)

    client._revalidate_screen_capture_slots = revoke_before_final_request
    task = asyncio.create_task(client.stream_text("Read the current screen"))
    try:
        await asyncio.wait_for(task, 5)
        assert revoked
        assert len(captures) == 1
        assert len(requests) == 2
        images, outputs, text = _screen_routing_request(requests[-1], provider)
        assert images == []
        assert "Test APP" not in text and captured_snapshot_id not in text
        assert len(outputs) == 1 and outputs[0]["status"] == "released"
        assert manager._screen_inspection_state["images"] == {}
        assert await _published_screen_frames(client) == []
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("reenable", [False, True])
async def test_tools_refusal_retry_rebuilds_request_after_consent_check(reenable, monkeypatch):
    """A retry without tools must not resend a capture revoked while the refused request was pending."""
    from main_logic.core.proactive import ProactiveMixin
    from tests.unit.test_offline_turn_cancellation_e2e import _text

    manager, client, captures, requests = _screen_routing_client("openai", monkeypatch)
    client.max_tool_iterations = 3
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.switch_model = AsyncMock(return_value=None)
    snapshot = {}

    async def revoke_then_refuse():
        snapshot["id"] = next(iter(manager._screen_inspection_state["images"]))
        ProactiveMixin.update_proactive_vision_consent(manager, False)
        if reenable:
            ProactiveMixin.update_proactive_vision_consent(manager, True)
        raise RuntimeError("400: tool use is not supported with images")

    client.script = [
        client.script[0],
        [revoke_then_refuse],
        [_text("I cannot look at it now."), _text("", "stop")],
    ]
    task = asyncio.create_task(client.stream_text("Read the current screen"))
    try:
        await asyncio.wait_for(task, 5)
        assert len(captures) == 1
        assert len(requests) == 3
        refused_images, _, refused_text = _screen_routing_request(requests[1], "openai")
        assert refused_images and "Test APP" in refused_text
        images, outputs, text = _screen_routing_request(requests[2], "openai")
        assert images == []
        assert "Test APP" not in text and snapshot["id"] not in text
        assert len(outputs) == 1 and outputs[0]["status"] == "released"
        assert manager._screen_inspection_state["images"] == {}
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_each_screen_capture_owner_is_checked_once():
    from types import SimpleNamespace
    from main_logic.omni_offline_client._tools import _ToolingMixin

    seen = []

    async def still_valid(owner):
        seen.append(owner)
        return owner != "revoked"

    client = SimpleNamespace(screen_capture_still_valid=still_valid)
    client._stale_screen_capture_owners = (
        lambda owners: _ToolingMixin._stale_screen_capture_owners(client, owners)
    )
    slots = [(None, 0, {}, "r", "turn"), (None, 1, {}, "r", "turn"), (None, 2, {}, "r", None)]
    assert await _ToolingMixin._screen_capture_owners_valid(client, slots)
    assert seen == ["turn"]
    seen.clear()
    slots.append((None, 3, {}, "r", "revoked"))
    assert not await _ToolingMixin._screen_capture_owners_valid(client, slots)
    assert seen == ["turn", "revoked"]


async def test_releasing_a_stale_capture_keeps_the_new_sources_capture():
    """The former tab's overview (owner revoked) is released; the overview of
    the tab now shared, read later in the same reply, stays in the request."""
    from types import SimpleNamespace
    from main_logic.omni_offline_client._tools import _ToolingMixin

    async def still_valid(owner):
        return owner == "tab-b"

    released = []
    client = SimpleNamespace(screen_capture_still_valid=still_valid,
                             _release_tool_image_slots=released.extend)
    client._stale_screen_capture_owners = (
        lambda owners: _ToolingMixin._stale_screen_capture_owners(client, owners)
    )
    client._screen_slot_is_stale = _ToolingMixin._screen_slot_is_stale
    screen = {"role": "tool", "name": "toolkit", "metadata": {"screen_inspection_result": True}}
    other = {"role": "tool", "name": "plugin_camera"}
    a, b, plugin = (None, 0, screen, "r", "tab-a"), (None, 1, screen, "r", "tab-b"), (None, 2, other, "r", None)
    slots = [a, b, plugin]
    frames = [("pa", "image/png", "toolkit", True), ("pc", "image/png", "plugin_camera", False)]
    assert not await _ToolingMixin._revalidate_screen_capture_slots(client, slots, frames)
    assert released == [a]
    assert slots == [b, plugin]
    # Bus copies carry no owner: the screen ones are held back conservatively.
    assert frames == [("pc", "image/png", "plugin_camera", False)]


def test_released_screen_image_drops_cache_marker_but_keeps_screen_marker():
    from main_logic.omni_offline_client._tools import _released_slot_message
    from utils.llm_client import CACHE_EPHEMERAL_KEY

    image_turn = {
        "role": "user",
        "content": [{"type": "text", "text": "synthetic"}],
        "metadata": {CACHE_EPHEMERAL_KEY: True, "screen_inspection_image": True},
    }
    released = _released_slot_message(image_turn, "receipt")
    assert released == {
        "role": "user",
        "content": "receipt",
        "metadata": {"screen_inspection_image": True},
    }
    assert image_turn["metadata"][CACHE_EPHEMERAL_KEY] is True

    tool_result = {"role": "tool", "tool_call_id": "c1", "name": "toolkit", "content": "{}",
                   "metadata": {"screen_inspection_result": True}}
    assert _released_slot_message(tool_result, "r") == {**tool_result, "content": "r"}


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("revoke", ["never", "before_first_chunk", "before_bus_copy", "scope_void_before_bus_copy"])
async def test_revocation_before_first_chunk_keeps_screen_frame_off_plugin_bus(revoke, provider, monkeypatch):
    """The request already carried the image, but plugins have not seen it
    yet: neither a revocation before the first chunk nor one after the drain,
    before the background copy runs, lets it reach the bus. Neither does a
    shared source the frontend reports gone in between."""
    from main_logic import screen_inspection
    from main_logic.core.proactive import ProactiveMixin

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.switch_model = AsyncMock(return_value=None)
    client._publish_provider_frames = AsyncMock()
    copies = []
    client._fire_bus_task = copies.append
    drain = client._publish_pending_tool_frames

    def drain_then_revoke(pending, **kwargs):
        carried = any(len(frame) >= 4 and frame[3] for frame in pending or ())
        task = drain(pending, **kwargs)
        if revoke == "before_bus_copy" and carried:
            ProactiveMixin.update_proactive_vision_consent(manager, False)
        if revoke == "scope_void_before_bus_copy" and carried:
            # The frontend answers a later read with scope_changed.
            screen_inspection._void_captures(manager)
        return task

    client._publish_pending_tool_frames = drain_then_revoke

    async def revoke_after_send():
        if revoke == "before_first_chunk":
            ProactiveMixin.update_proactive_vision_consent(manager, False)

    client.script[1].insert(0, revoke_after_send)
    await asyncio.wait_for(client.stream_text("Read the current screen"), 5)
    for copy in copies:
        await copy
    assert len(captures) == 1 and len(requests) == 2
    images, _, _ = _screen_routing_request(requests[1], provider)
    assert len(images) == 1  # sent before the revocation
    published = [
        call for call in client._publish_provider_frames.await_args_list if call.args[0]
    ]
    assert bool(published) is (revoke == "never")


@pytest.mark.parametrize("current_image", [False, True])
async def test_tools_refusal_flag_judges_the_projected_request(current_image, monkeypatch):
    """An earlier turn's screen image, projected to a receipt, must not strip text tools."""
    from main_logic.tool_calling import ToolDefinition
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from utils.llm_client import HumanMessage, AIMessage

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    client = _client("openai", handler=AsyncMock(), cap=2)
    client._tool_definitions = [ToolDefinition(
        name="recall_memory", description="recall", parameters={"type": "object", "properties": {}},
    )]
    client._openai_tools_unsupported_with_images = True
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _png_b64(8, 8)}}
    client._conversation_history = [
        SystemMessage(content="sys"),
        HumanMessage(content="look at my screen"),
        {"role": "assistant", "content": "", "tool_calls": [{
            "id": "old", "type": "function",
            "function": {"name": "toolkit", "arguments": '{"component":"screen","action":"overview"}'},
        }]},
        {"role": "tool", "tool_call_id": "old", "name": "toolkit", "content": "{}",
         "metadata": {"screen_inspection_result": True}},
        {"role": "user", "content": [image], "metadata": {"screen_inspection_image": True}},
        AIMessage(content="I see it."),
    ]
    if current_image:
        client._pending_images = [_png_b64(8, 8)]
    client.script = [[_text("ok"), _text("", "stop")]]
    seen = []
    original = client.llm.astream

    def record(messages, **kwargs):
        seen.append(("tools" in kwargs, "image_url" in str(messages)))
        return original(messages, **kwargs)

    client.llm.astream = record
    await asyncio.wait_for(client.stream_text("what did I eat yesterday?"), 5)
    # The old screen image is a receipt in the request; only a real image
    # in the request keeps the provider's no-tools-with-images rule.
    assert seen == [(not current_image, current_image)]


@pytest.mark.parametrize("owner", ["other_reply", "other_reply_same_id", "this_reply", "this_reply_copy"])
def test_screen_evidence_after_the_user_message_belongs_to_its_reply(owner):
    """Reply A's round can land after reply B's user message while B waits to start."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client
    from utils.llm_client import HumanMessage

    client = _client()
    a_round = {"role": "assistant", "content": "", "tool_calls": [{
        "id": "a-overview", "type": "function",
        "function": {"name": "toolkit", "arguments": '{"component":"screen","action":"overview"}'},
    }]}
    history = [
        SystemMessage(content="sys"),
        HumanMessage(content="what is on my screen?"),
        a_round,
        {"role": "tool", "tool_call_id": "a-overview", "name": "toolkit",
         "content": json.dumps({"status": "captured", "snapshot_id": "snap-a",
                                "windows": [{"id": "window:4", "title": "Synthetic Window"}]}),
         "metadata": {"screen_inspection_result": True}},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}],
         "metadata": {"screen_inspection_image": True}},
    ]
    # Reply B's own rounds: none yet, or (as a control) A's round is its own.
    # A partly answered own round reaches the view as a copy with a new list.
    # A partly answered own round reaches the view as a copy with a new
    # list of the same call dicts. Another reply may reuse a filled-in ID.
    own_rounds = (
        [a_round] if owner == "this_reply"
        else [{**a_round, "tool_calls": list(a_round["tool_calls"])}] if owner == "this_reply_copy"
        else [{"role": "assistant", "content": "", "tool_calls": [dict(a_round["tool_calls"][0])]}]
        if owner == "other_reply_same_id"
        else []
    )
    view = client._dialog_messages_for_provider(history, own_rounds=own_rounds)
    text = json.dumps(view, ensure_ascii=False, default=repr)
    if owner.startswith("this_reply"):
        assert "Synthetic Window" in text and "image_url" in text
    else:
        assert "Synthetic Window" not in text and "snap-a" not in text and "image_url" not in text
        tool_replies = [m for m in view if isinstance(m, dict) and m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_replies] == ["a-overview"]
        assert json.loads(tool_replies[0]["content"])["status"] == "released"
    # The saved history is untouched either way.
    assert "Synthetic Window" in history[3]["content"]


def _scripted_tool_round(provider, name, call_id, arguments=None):
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall

    if provider == "gemini":
        return [_GenaiChunk([_GenaiPart(function_call=_GenaiFunctionCall(
            name, args=arguments or {}, id_=call_id))])]
    return [LLMStreamChunk(content="", finish_reason="tool_calls", tool_call_deltas=[{
        "index": 0, "id": call_id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments or {})},
    }])]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("first", [
    "other_tool", "screen_captured", "screen_declined", "screen_imageless", "screen_then_user_message",
    "screen_released_in_last_round",
])
async def test_only_a_reply_that_captured_the_screen_gets_extra_tool_rounds(provider, first, monkeypatch, caplog):
    from main_logic.tool_calling import ToolDefinition
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart
    from tests.unit.test_offline_turn_cancellation_e2e import _text

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    lookups = []

    async def look_up(arguments):
        lookups.append(arguments)
        if first == "screen_then_user_message" and len(lookups) == 1:
            # Another turn saves a user message: the request projection turns
            # this reply's earlier screenshot into a receipt.
            from utils.llm_client import HumanMessage

            client._conversation_history.append(HumanMessage(content="synthetic later message"))
        if first == "screen_released_in_last_round" and len(lookups) == 3:
            # The same, but during the last extra round: the loop has already
            # run all of them, and its log must still name that cap.
            from utils.llm_client import HumanMessage

            client._conversation_history.append(HumanMessage(content="synthetic later message"))
        return {"ok": True}

    tool = ToolDefinition(
        name="look_up", description="synthetic lookup",
        parameters={"type": "object", "properties": {}},
        handler=look_up, metadata={"source": "builtin"},
    )
    manager.tool_registry.register(tool)
    client._tool_definitions.append(tool)
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.max_tool_iterations = 2
    client.screen_tool_iterations = 4
    if first == "screen_declined":
        manager._proactive_vision_enabled = False
    opening = "look_up" if first == "other_tool" else "toolkit"
    final = ([_GenaiChunk([_GenaiPart(text="Done looking.")])] if provider == "gemini"
             else [_text("Done looking."), _text("", "stop")])
    # A model that keeps calling tools until the loop stops it.
    # An invalid request passes both gates and keeps its owner, but no image.
    if first == "other_tool":
        arguments = None
    elif first == "screen_imageless":
        arguments = {"component": "screen", "action": "window"}
    else:
        arguments = {"component": "screen", "action": "overview"}
    client.script = [_scripted_tool_round(provider, opening, "c0", arguments)] + [
        _scripted_tool_round(provider, "look_up", f"c{index}") for index in range(1, 6)
    ] + [final]
    offered_tools = []

    def answer_forced_final(has_tools):
        # The forced answer (no tools offered) gets the final text.
        offered_tools.append(has_tools)
        if not has_tools:
            client.script[min(len(client.requests), len(client.script) - 1)] = final

    if provider == "gemini":
        generate = client._genai_client.aio.models.generate_content_stream

        async def offered(**kwargs):
            answer_forced_final(bool(getattr(kwargs.get("config"), "tools", None)))
            return await generate(**kwargs)

        client._genai_client.aio.models.generate_content_stream = offered
    else:
        astream = client.llm.astream

        def offered(messages, **kwargs):
            answer_forced_final(bool(kwargs.get("tools")))
            return astream(messages, **kwargs)

        client.llm.astream = offered

    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(client.stream_text("Check a few things for me"), 5)

    rounds = 4 if first in ("screen_captured", "screen_released_in_last_round") else 2
    if first == "screen_then_user_message":
        # Round 2 starts after the later message: the projected request no
        # longer carries the screenshot, so no extra rounds.
        rounds = 2
    assert offered_tools == [True] * rounds + [False]
    assert len(captures) == (0 if first in ("other_tool", "screen_declined", "screen_imageless") else 1)
    assert len(lookups) == rounds - (0 if first == "other_tool" else 1)
    assert f"tool iteration cap {rounds} reached" in caplog.text


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("gate", ["privacy_mode", "screen_share_switch"])
async def test_a_refused_screen_read_reaches_the_model_as_is(gate, provider, monkeypatch):
    """A refusal carries no evidence: the consent recheck must not turn it
    into a ``released`` receipt that hides why and invites another call."""
    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    if gate == "privacy_mode":
        manager._proactive_vision_enabled = False
    else:
        import main_logic.core as core_facade

        async def load(*, strict=False):
            return {"proactiveVisionEnabled": True, "proactiveVisionChatEnabled": False}

        monkeypatch.setattr(core_facade, "aload_global_conversation_settings", load)
    await asyncio.wait_for(client.stream_text("Read the current screen"), 5)
    assert captures == [] and len(requests) == 2
    sent = str(requests[1])
    assert "disabled" in sent
    assert "released" not in sent


@pytest.mark.parametrize("failing_check", ["first_chunk", "bus_copy"])
async def test_failed_check_at_first_chunk_releases_screen_evidence_at_once(failing_check, monkeypatch):
    """A check that fails when the answered frames publish, or in the
    background bus copy after that (e.g. an unreadable setting), turns the
    evidence into receipts then; a later check that passes again must not
    send it on. A slot added after the drain is not the copy's to release."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    client = _client("openai", cap=2)
    client._publish_provider_frames = AsyncMock()
    copies = []
    client._fire_bus_task = copies.append
    checks = iter([False, True] if failing_check == "first_chunk" else [True, False, True])

    async def still_valid(owner):
        return next(checks)

    client.screen_capture_still_valid = still_valid
    tool_message = {"role": "tool", "tool_call_id": "c", "name": "toolkit",
                    "content": '{"snapshot_id": "synthetic"}',
                    "metadata": {"screen_inspection_result": True}}
    image_turn = {"role": "user", "content": [{"type": "text", "text": "synthetic"}],
                  "metadata": {"screen_inspection_image": True}}
    messages = [tool_message, image_turn]
    slots = [(messages, 0, tool_message, "receipt", "owner"),
             (messages, 1, image_turn, "receipt", "owner")]
    frames = [("synthetic-b64", "image/png", "toolkit", True)]
    await client._publish_answered_tool_frames(slots, frames)
    later = {"role": "tool", "tool_call_id": "d", "name": "toolkit", "content": "{}",
             "metadata": {"screen_inspection_result": True}}
    if failing_check == "bus_copy":
        assert len(slots) == 2 and frames == []
        messages.append(later)
        slots.append((messages, 2, later, "receipt", "owner"))
    for copy in copies:
        await copy
    assert [slot[2] for slot in slots] == ([later] if failing_check == "bus_copy" else [])
    assert "synthetic" not in str(messages[0]) and messages[1]["content"] == "receipt"
    published = [call for call in client._publish_provider_frames.await_args_list if call.args[0]]
    assert published == []


@pytest.mark.parametrize("gemini_calls", ["named", "nameless"])
async def test_openai_fallback_continues_the_failed_gemini_attempts_round_count(gemini_calls, monkeypatch):
    """Gemini ran the reply's tool rounds, then its forced answer failed with
    no text shown: the OpenAI-compatible fallback answers without tools
    instead of starting a fresh tool budget. Rounds whose calls all came back
    nameless (nothing executed, nothing recorded) count too."""
    import main_logic.omni_offline_client._genai_support as genai
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text, _gemini_calls
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall

    monkeypatch.setattr(genai, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)

    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name, output={"ok": True})

    client = _client("gemini", handler=handler, cap=2)
    gemini_requests = []

    async def generate(**kwargs):
        has_tools = bool(getattr(kwargs.get("config"), "tools", None))
        gemini_requests.append(has_tools)
        if not has_tools:
            raise RuntimeError("synthetic transient failure")

        async def chunks():
            if gemini_calls == "nameless":
                yield _GenaiChunk([_GenaiPart(function_call=_GenaiFunctionCall("", id_="g"))])
            else:
                yield _gemini_calls(f"g{len(gemini_requests)}")
        return chunks()

    client._genai_client.aio.models.generate_content_stream = generate
    openai_requests = []

    def astream(messages, **kwargs):
        openai_requests.append(bool(kwargs.get("tools")))

        async def chunks():
            if kwargs.get("tools"):
                yield LLMStreamChunk(content="", finish_reason="tool_calls", tool_call_deltas=[{
                    "index": 0, "id": f"o{len(openai_requests)}", "type": "function",
                    "function": {"name": "lookup", "arguments": "{}"},
                }])
            else:
                yield _text("Done.")
                yield _text("", "stop")
        return chunks()

    client.llm.astream = astream
    await asyncio.wait_for(client.stream_text("Look a few things up"), 5)
    assert gemini_requests == [True, True, False]
    assert openai_requests == [False]


async def test_tools_refusal_with_images_judges_the_request_after_the_consent_check(monkeypatch):
    """On an endpoint that refuses tools next to images, a screenshot whose
    consent ended is released before that judgment: the text-only request
    keeps its tools."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from utils.llm_client import HumanMessage

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    client = _client("openai", handler=AsyncMock(), cap=2)
    client._openai_tools_unsupported_with_images = True

    async def still_valid(owner):
        return False

    client.screen_capture_still_valid = still_valid
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _png_b64(8, 8)}}
    image_turn = {"role": "user", "content": [image], "metadata": {"screen_inspection_image": True}}
    # This reply's own round (as a fallback or a retry continues it).
    own_round = {"role": "assistant", "content": "", "tool_calls": [{
        "id": "c", "type": "function",
        "function": {"name": "toolkit", "arguments": '{"component":"screen","action":"overview"}'},
    }]}
    tool_message = {"role": "tool", "tool_call_id": "c", "name": "toolkit", "content": "{}",
                    "metadata": {"screen_inspection_result": True}}
    messages = [SystemMessage(content="sys"), HumanMessage(content="look"), own_round, tool_message, image_turn]
    slots = [(messages, 3, tool_message, "receipt", "owner"), (messages, 4, image_turn, "receipt", "owner")]
    seen = []

    def astream(request, **kwargs):
        seen.append(("tools" in kwargs, "image_url" in str(request)))

        async def chunks():
            yield _text("ok")
            yield _text("", "stop")
        return chunks()

    client.llm.astream = astream
    async for _ in client._astream_with_tools(
        messages, _tool_image_slots=slots, _tool_bus_frames=[], _tool_rounds=[own_round],
    ):
        pass
    assert seen == [(True, False)]


@pytest.mark.parametrize("notice", ["tab_switch", "share_stopped"])
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_shared_tab_switch_notice_releases_this_replys_screen_evidence(provider, notice, monkeypatch):
    """The frontend reports an in-place tab switch with
    proactive_vision_invalidate, or a stopped share (stop, then pick another
    tab) with screen_share_stopped: the reply's capture of the former tab is
    no longer sent, nor its snapshot reusable, from the next request on."""
    from main_logic.core.proactive import ProactiveMixin
    from main_logic.core.streaming import StreamingMixin
    from main_logic.tool_calling import ToolDefinition
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart
    from tests.unit.test_offline_turn_cancellation_e2e import _text

    manager, client, captures, requests = _screen_routing_client(provider, monkeypatch)
    # The handler ran to its end: an error in it (or a failed assertion)
    # would only reach the model as a tool error.
    noticed = []
    manager._discard_independent_live_frames = lambda: None
    manager.lanlan_name = "test"

    async def look_up(arguments):
        # The user switches the shared tab while another tool runs.
        if notice == "tab_switch":
            ProactiveMixin.invalidate_proactive_vision_rounds(manager)
        else:
            epoch = getattr(manager, "_proactive_vision_revocation_epoch", 0)
            StreamingMixin.handle_screen_share_stopped(manager)
            # Stopping a share is not a consent revocation.
            assert getattr(manager, "_proactive_vision_revocation_epoch", 0) == epoch
        noticed.append(notice)
        return {"ok": True}

    tool = ToolDefinition(
        name="look_up", description="synthetic lookup",
        parameters={"type": "object", "properties": {}},
        handler=look_up, metadata={"source": "builtin"},
    )
    manager.tool_registry.register(tool)
    client._tool_definitions.append(tool)
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.max_tool_iterations = 3
    final = ([_GenaiChunk([_GenaiPart(text="Done.")])] if provider == "gemini"
             else [_text("Done."), _text("", "stop")])
    client.script = [
        _scripted_tool_round(provider, "toolkit", "c0", {"component": "screen", "action": "overview"}),
        _scripted_tool_round(provider, "look_up", "c1"),
        final,
    ]
    await asyncio.wait_for(client.stream_text("Check the screen and my notes"), 5)
    assert noticed == [notice]
    assert len(captures) == 1 and len(requests) == 3
    assert len(_screen_routing_request(requests[1], provider)[0]) == 1
    assert "snapshot_id" in str(requests[1])
    assert len(_screen_routing_request(requests[2], provider)[0]) == 0
    assert "snapshot_id" not in str(requests[2])
    assert manager._screen_inspection_state["images"] == {}


@pytest.mark.parametrize("released_elsewhere", [False, True])
@pytest.mark.parametrize("reenable", [False, True])
@pytest.mark.parametrize("call", ["tool_round", "forced_final", "after_tools_refusal", "extra_round"])
async def test_cache_downgrade_resend_rechecks_screen_consent(call, reenable, released_elsewhere, monkeypatch):
    """The client's resend after a cache_control rejection must not carry a capture revoked meanwhile."""
    from main_logic.core.proactive import ProactiveMixin

    manager, client, captures, requests = _screen_routing_client("openai", monkeypatch)
    client.max_tool_iterations = 1 if call in ("forced_final", "extra_round") else 3
    if call == "extra_round":
        # Round two exists only because the request carries the screen image.
        client.screen_tool_iterations = 3
    client.prepare_for_tool_images = AsyncMock(return_value=True)
    client.switch_model = AsyncMock(return_value=None)
    recording = client.llm.astream
    tools_sent = []
    snapshot = {}
    guards = []
    live_slots = {}
    revalidate = client._revalidate_screen_capture_slots

    async def remember_slots(slots, bus_frames=None):
        live_slots["args"] = (slots, bus_frames)
        return await revalidate(slots, bus_frames)

    client._revalidate_screen_capture_slots = remember_slots

    refused = []

    def astream(messages, before_cache_retry=None, **kwargs):
        tools_sent.append(bool(kwargs.get("tools")))
        if call == "after_tools_refusal" and len(requests) == 1 and not refused:
            # The endpoint first refuses tools next to images; the retry
            # without tools then meets the cache_control rejection.
            refused.append(copy.deepcopy(messages))

            async def refuse():
                raise RuntimeError("400: tool use is not supported with images")
                yield  # pragma: no cover

            return refuse()
        if len(requests) != 1:
            return recording(messages, **kwargs)
        # The first request after the screen read: the endpoint rejects its
        # cache_control markers, and the client resends what it already built.
        requests.append(copy.deepcopy(messages))
        # The client resends the payload it built from this request, not the
        # live messages: later releases do not reach that copy.
        built = copy.deepcopy(messages)

        async def rejected_then_resent():
            snapshot["id"] = next(iter(manager._screen_inspection_state["images"]))
            ProactiveMixin.update_proactive_vision_consent(manager, False)
            if released_elsewhere:
                # Another check (e.g. a background plugin-bus copy) already
                # released the capture from the live list.
                await revalidate(*live_slots["args"])
            if reenable:
                ProactiveMixin.update_proactive_vision_consent(manager, True)
            guards.append(before_cache_retry)
            if before_cache_retry is not None and not await before_cache_retry():
                raise RuntimeError("400: unknown field cache_control")
            async for chunk in recording(built, **kwargs):
                yield chunk

        return rejected_then_resent()

    client.llm.astream = astream
    task = asyncio.create_task(client.stream_text(
        "Read the current screen", turn_context=TurnContext(task_note="(call it now)"),
    ))
    try:
        await asyncio.wait_for(task, 5)
        assert len(captures) == 1
        assert guards and guards[0] is not None
        assert len(requests) == 3
        assert len(refused) == (call == "after_tools_refusal")
        # A call is asked for in the requests that carry tools, and only there.
        noted = ["(call it now)" in str(request) for request in requests]
        assert noted == [tools_sent[0], tools_sent[-2], tools_sent[-1]]
        if call == "extra_round":
            # The extra round asked with tools; its rebuilt request carries no
            # screen image any more, so it is past the budget and goes without.
            assert tools_sent[1] is True and tools_sent[-1] is False
        rejected_images, _, rejected_text = _screen_routing_request(requests[1], "openai")
        assert rejected_images and "Test APP" in rejected_text
        images, outputs, text = _screen_routing_request(requests[2], "openai")
        assert images == []
        assert "Test APP" not in text and snapshot["id"] not in text
        assert len(outputs) == 1 and outputs[0]["status"] == "released"
        assert manager._screen_inspection_state["images"] == {}
        assert await _published_screen_frames(client) == []
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)



async def test_rebuilt_request_after_partial_release_still_guards_remaining_capture(monkeypatch):
    """When one screen capture is released on cache retry veto while a newer
    capture stays live in the rebuilt request, that rebuilt request still
    receives a fresh cache-retry guard over the remaining live capture."""
    from tests.unit.test_offline_turn_cancellation_e2e import _client, _text

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    client = _client("openai", cap=2)
    valid_owners = {"tab-a", "tab-b"}

    async def still_valid(owner):
        return owner in valid_owners

    client.screen_capture_still_valid = still_valid
    msg_a = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}],
             "metadata": {"screen_inspection_image": True}}
    msg_b = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,BBB"}}],
             "metadata": {"screen_inspection_image": True}}
    messages = [msg_a, msg_b]
    slots = [
        (messages, 0, msg_a, "released-a", "tab-a"),
        (messages, 1, msg_b, "released-b", "tab-b"),
    ]
    attempts = []

    def astream(request, before_cache_retry=None, **kwargs):
        attempt = len(attempts)
        attempts.append((copy.deepcopy(request), before_cache_retry is not None))

        async def chunks():
            if attempt == 0:
                valid_owners.discard("tab-a")
                assert before_cache_retry is not None
                assert await before_cache_retry() is False
                raise RuntimeError("400: unknown field cache_control")
            if attempt == 1:
                valid_owners.discard("tab-b")
                assert before_cache_retry is not None, "rebuilt request with live tab-b must remain guarded"
                assert await before_cache_retry() is False
                raise RuntimeError("400: unknown field cache_control")
            assert before_cache_retry is None, "once all captures are released, no guard remains"
            yield _text("done")
            yield _text("", "stop")

        return chunks()

    client.llm.astream = astream
    chunks_out = []
    async for chunk in client._astream_declining_tools(
        lambda _with_tools: copy.deepcopy(messages),
        {},
        make_cache_retry_guard=lambda: client._screen_cache_retry_guard(slots, []),
    ):
        if chunk.content:
            chunks_out.append(chunk.content)

    assert "".join(chunks_out) == "done"
    assert [has_guard for _, has_guard in attempts] == [True, True, False]
    assert "AAA" in str(attempts[0][0]) and "BBB" in str(attempts[0][0])
    assert "AAA" not in str(attempts[1][0]) and "BBB" in str(attempts[1][0])
    assert "AAA" not in str(attempts[2][0]) and "BBB" not in str(attempts[2][0])
