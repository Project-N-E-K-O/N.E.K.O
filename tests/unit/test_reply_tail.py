"""Original ownership, cancellation races and display-only image delivery."""
import asyncio
import base64
import json
import time
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from starlette.websockets import WebSocketState

import app.main_server.character_runtime as character_runtime
from main_logic.core._shared import _ReplyTurn
from main_logic.core.turn import TurnMixin
from main_logic.reply_tail import ReplyTailRegistry
from main_routers import tool_router
from plugin.sdk.shared.core.context import SdkContext

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def image_part(kind="PNG"):
    out = BytesIO()
    image = Image.new("RGB", (2, 2), "red")
    if kind == "GIF":
        image.save(out, format=kind, save_all=True,
                   append_images=[Image.new("RGB", (2, 2), "green")], duration=80, loop=0)
    else:
        image.save(out, format=kind)
    return {
        "type": "image", "binary_base64": base64.b64encode(out.getvalue()).decode(),
        "mime": "image/" + kind.lower(),
    }


@pytest.fixture
def chain():
    registry = ReplyTailRegistry()
    websocket = SimpleNamespace(
        state=SimpleNamespace(reply_tail_version=1), client_state=WebSocketState.CONNECTED,
        send_json=AsyncMock(),
    )
    session = object()
    owner = _ReplyTurn("speech-A", "request-A", session=session)
    manager = SimpleNamespace(
        lanlan_name="Cat", session=session, websocket=websocket,
        _active_text_request_id="request-A", current_speech_id="speech-A",
    )
    manager.render_chat_blocks = TurnMixin.render_chat_blocks.__get__(manager)
    context = registry.tool_context(manager, owner, "call-A", "plugin:stickers")
    return SimpleNamespace(registry=registry, manager=manager, owner=owner, context=context)


async def register(chain, kind="PNG", registration_id="image-A"):
    return await chain.registry.register(
        chain.context, registration_id, [image_part(kind)], plugin_id="stickers",
    )


async def finish(chain):
    chain.owner.reply_tail.completed = True
    chain.owner.turn_ended = True
    await chain.registry.finish(chain.owner.reply_tail)


@pytest.mark.parametrize("kind", ["PNG", "GIF", "WEBP", "JPEG"])
async def test_waits_for_original_completion_preserving_image_bytes(chain, kind):
    part = image_part(kind)
    result = await chain.registry.register(chain.context, "image-A", [part], plugin_id="stickers")
    assert result["status"] == "registered"
    chain.manager.websocket.send_json.assert_not_awaited()
    await finish(chain)
    await finish(chain)
    frame = chain.manager.websocket.send_json.call_args.args[0]
    assert frame["type"] == "chat_blocks"
    assert frame["request_id"] == "request-A"
    assert frame["reply_tail"]["reply_id"] == chain.context["reply_id"]
    assert frame["blocks"][0]["url"].split(",", 1)[1] == part["binary_base64"]
    assert frame["metadata"]["source_name"] == "stickers"
    chain.manager.websocket.send_json.assert_awaited_once()
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["status"] == "submitted"
    assert chain.registry._retained_bytes == 0


@pytest.mark.parametrize("changed", ["next_request", "renewal", "takeover_after_completion"])
async def test_completed_original_survives_later_input_and_normal_renewal(chain, changed):
    await register(chain)
    if changed == "next_request":
        chain.manager._active_text_request_id = "request-B"
    elif changed == "renewal":
        chain.owner.speech_id = chain.manager.current_speech_id = "speech-renewed"
        chain.manager.session = object()
    else:
        chain.owner.taken_over = True
    await finish(chain)
    assert chain.manager.websocket.send_json.call_args.args[0]["request_id"] == "request-A"


async def test_actual_reconnect_never_replays_to_new_connection(chain):
    await register(chain)
    old = chain.manager.websocket
    chain.manager.websocket = SimpleNamespace(send_json=AsyncMock())
    await finish(chain)
    old.send_json.assert_not_awaited()
    chain.manager.websocket.send_json.assert_not_awaited()
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["status"] == "failed"


@pytest.mark.parametrize("ended", [False, True])
async def test_turn_end_without_success_is_not_completion(chain, ended):
    await register(chain)
    chain.owner.turn_ended = ended
    await chain.registry.finish(chain.owner.reply_tail)
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["status"] == "cancelled"
    chain.manager.websocket.send_json.assert_not_awaited()
    assert chain.registry._retained_bytes == 0


async def test_retry_cancels_only_old_attempt(chain):
    await register(chain)
    chain.owner.reply_tail.discard_attempt()
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["status"] == "cancelled"
    new = chain.registry.tool_context(chain.manager, chain.owner, "call-B", "plugin:stickers")
    assert new["reply_id"] == chain.context["reply_id"] and new["attempt"] != chain.context["attempt"]
    assert (await register(chain, registration_id="stale"))["status"] == "cancelled"
    chain.context = new
    await register(chain, registration_id="fresh")
    await finish(chain)
    assert chain.manager.websocket.send_json.call_args.args[0]["reply_tail"]["registration_id"] == "fresh"


async def test_duplicate_registration_and_cancel_after_submission(chain):
    await register(chain)
    assert (await register(chain))["duplicate"]
    assert len(chain.registry._registrations) == 1
    await finish(chain)
    result = chain.registry.cancel(chain.context, "image-A", plugin_id="stickers")
    assert result["status"] == "submitted" and result["submitted_at"] > 0
    assert (await register(chain))["status"] == "submitted"


async def test_cancel_before_registration_leaves_tombstone(chain):
    assert chain.registry.cancel(chain.context, "image-A", plugin_id="stickers")["status"] == "cancelled"
    assert (await register(chain))["status"] == "cancelled"
    await finish(chain)
    chain.manager.websocket.send_json.assert_not_awaited()


async def test_cancel_during_decode_wins(chain, monkeypatch):
    import app.main_server.character_runtime as runtime

    validator = runtime._build_plugin_image_chat_blocks
    started, release = __import__("threading").Event(), __import__("threading").Event()

    def slow(parts):
        started.set()
        assert release.wait(5)
        return validator(parts)

    monkeypatch.setattr("main_logic.reply_tail._image_validation", (slow, runtime._image_part_payloads_conflict))
    task = asyncio.create_task(register(chain))
    assert await asyncio.to_thread(started.wait, 5)
    chain.registry.cancel(chain.context, "image-A", plugin_id="stickers")
    release.set()
    assert (await task)["status"] == "cancelled"
    assert chain.registry._retained_bytes == 0


async def test_cancel_while_transport_pending_reports_uncertainty_then_truth(chain):
    await register(chain)
    started, release = asyncio.Event(), asyncio.Event()

    async def send(_payload):
        started.set()
        await release.wait()

    chain.manager.websocket.send_json.side_effect = send
    task = asyncio.create_task(finish(chain))
    await started.wait()
    assert chain.registry.cancel(chain.context, "image-A", plugin_id="stickers")["status"] == "uncertain"
    release.set()
    await task
    assert chain.registry.cancel(chain.context, "image-A", plugin_id="stickers")["status"] == "submitted"


@pytest.mark.parametrize("field,value", [
    ("token", "wrong"), ("role", "Other"), ("request_id", "new"), ("source", "plugin:other"),
])
async def test_context_is_bound_to_original_plugin_and_reply(chain, field, value):
    chain.context = {**chain.context, field: value}
    assert (await register(chain))["reason"] == "invalid_context"


async def test_cross_plugin_invalid_images_and_read_behavior_rejected(chain):
    assert (await chain.registry.register(
        chain.context, "x", [image_part()], plugin_id="other",
    ))["reason"] == "invalid_context"
    for parts in ([{"type": "text", "text": "fake reply"}],
                  [{"type": "image", "url": "https://example.com/remote.png"}],
                  [{"type": "image", "binary_base64": "broken", "mime": "image/png"}]):
        assert not (await chain.registry.register(
            chain.context, "bad", parts, plugin_id="stickers",
        ))["accepted"]
    assert (await chain.registry.register(
        chain.context, "read", [image_part()], plugin_id="stickers", ai_behavior="read",
    ))["reason"] == "invalid_attachment"


async def test_bounds_and_expiry_never_trigger_send(chain, monkeypatch):
    import main_logic.reply_tail as module

    monkeypatch.setattr(module, "MAX_RETAINED_BYTES", 1)
    assert (await register(chain))["reason"] == "capacity"
    monkeypatch.setattr(module, "MAX_RETAINED_BYTES", 100000)
    await register(chain)
    for scope in chain.registry._scopes.values():
        scope.expires = 0
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["reason"] == "invalid_context"
    assert chain.registry._retained_bytes == 0
    chain.manager.websocket.send_json.assert_not_awaited()


async def test_old_frontend_and_unbound_or_closed_reply_get_no_context(chain):
    for changes in (
        {"turn_ended": True}, {"taken_over": True}, {"request_id": None}, {"session": None},
    ):
        owner = _ReplyTurn("s", "r", session=object())
        for key, value in changes.items():
            setattr(owner, key, value)
        assert chain.registry.tool_context(chain.manager, owner, "c", "plugin:stickers") is None
    chain.manager.websocket.state.reply_tail_version = 0
    assert chain.registry.tool_context(chain.manager, chain.owner, "c", "plugin:stickers") is None


async def test_real_sdk_facade_and_router_round_trip(chain, monkeypatch):
    from main_routers.cookies_login_router import verify_local_access
    from plugin.sdk.shared.core import reply_tail as sdk
    import config

    app = FastAPI()
    app.dependency_overrides[verify_local_access] = lambda: None
    app.include_router(tool_router.router)
    monkeypatch.setattr(tool_router, "reply_tail_registry", chain.registry)
    monkeypatch.setattr(config, "MAIN_SERVER_PORT", 48911)
    original = httpx.AsyncClient
    monkeypatch.setattr(sdk.httpx, "AsyncClient", lambda **kwargs: original(
        **kwargs, transport=httpx.ASGITransport(app=app),
    ))
    ctx = SdkContext(SimpleNamespace(plugin_id="stickers"))
    part = image_part("GIF")
    raw = base64.b64decode(part.pop("binary_base64"))
    part["data"] = raw
    result = await ctx.reply_tail.register(chain.context, registration_id="a", parts=[part])
    assert result["status"] == "registered"
    assert part["data"] == raw
    stored = next(iter(chain.registry._registrations.values()))
    assert base64.b64decode(stored.blocks[0]["url"].split(",", 1)[1]) == raw
    assert (await ctx.reply_tail.status(chain.context, registration_id="a"))["status"] == "registered"
    assert (await ctx.reply_tail.cancel(chain.context, registration_id="a"))["status"] == "cancelled"
    assert (await ctx.reply_tail.register(
        {**chain.context, "version": 999}, registration_id="a", parts=[image_part()],
    ))["reason"] == "invalid_context"


async def test_router_inherits_actual_access_guard(chain, monkeypatch):
    app = FastAPI()
    app.include_router(tool_router.router)
    monkeypatch.setenv("NEKO_INSTANCE_ACCESS_KEY", "a" * 40)
    monkeypatch.setenv("NEKO_REMOTE_DEPLOYMENT", "1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("198.51.100.2", 1234)),
        base_url="http://remote.example",
    ) as client:
        response = await client.post("/api/tools/reply-tail/status", json={
            "context": chain.context, "plugin_id": "stickers", "registration_id": "a",
        })
    assert response.status_code in {401, 403}
    # Control: the same request from loopback is let through.
    monkeypatch.delenv("NEKO_REMOTE_DEPLOYMENT")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 1234)),
        base_url="http://127.0.0.1",
    ) as client:
        response = await client.post("/api/tools/reply-tail/status", json={
            "context": chain.context, "plugin_id": "stickers", "registration_id": "a",
        })
    assert response.status_code == 200


async def test_the_main_server_binds_the_display_validator(chain, monkeypatch):
    import main_logic.reply_tail as module

    assert module._image_validation == (
        character_runtime._build_plugin_image_chat_blocks,
        character_runtime._image_part_payloads_conflict,
    )
    monkeypatch.setattr(module, "_image_validation", None)
    assert (await register(chain)) == {"accepted": False, "status": "failed", "reason": "unavailable"}


async def test_sdk_answers_a_missing_context_without_a_request():
    ctx = SdkContext(SimpleNamespace(plugin_id="stickers"))
    for context in (None, "token"):
        assert (await ctx.reply_tail.status(context, registration_id="a"))["reason"] == "invalid_context"


@pytest.mark.parametrize("opt_in", [False, True])
async def test_real_tool_loop_and_core_completion_keep_old_tools_unchanged(monkeypatch, opt_in):
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.tool_calling import ToolDefinition, ToolRegistry, ToolResult
    from tests.unit.test_offline_late_completion_turn_ownership import (
        _client, _text, _tool_call, _observe, _wire, _text_turn,
        _make_callback_media_manager,
    )
    import main_logic.reply_tail as module

    registry = ReplyTailRegistry()
    monkeypatch.setattr(module, "reply_tail_registry", registry)
    client = _client([
        [_text("first sentence"), _tool_call("call-A")],
        [_text("last sentence", "stop")],
    ])
    mgr = _observe(_make_callback_media_manager(client))
    mgr.websocket.state = SimpleNamespace(reply_tail_version=1)
    _wire(mgr, client)
    captured = []

    async def dispatch(call, metadata):
        captured.append(call)
        if opt_in:
            assert call.host_reply["request_id"] == "original-request"
            assert (await registry.register(
                call.host_reply, "image-A", [image_part("GIF")], plugin_id="stickers",
            ))["status"] == "registered"
        else:
            assert call.host_reply is None
        return ToolResult(call.call_id, call.name, {})

    mgr.tool_registry = ToolRegistry(remote_dispatcher=dispatch)
    mgr.tool_registry.register(ToolDefinition(
        "lookup", "", metadata={"source": "plugin:stickers", "reply_tail": opt_in},
    ))
    client.on_tool_call = ToolCallingMixin._make_tool_call_handler(mgr, client)
    monkeypatch.setattr("main_logic.core.dispatch_text_user_message", lambda *_: None)
    await _text_turn(mgr, "choose", "original-request")
    assert len(captured) == 1 and captured[0].reply_owner.request_id == "original-request"
    tails = [frame for frame in mgr.websocket.sent if "reply_tail" in frame]
    assert len(tails) == int(opt_in)
    if opt_in:
        end_index = next(i for i, frame in enumerate(mgr.websocket.sent) if frame.get("data") == "turn end")
        assert mgr.websocket.sent.index(tails[0]) > end_index
        assert registry._retained_bytes == 0


async def test_decorator_opt_in_is_additive_and_not_a_model_parameter():
    from plugin.sdk.plugin.llm_tool import llm_tool, LLM_TOOL_META_ATTR

    @llm_tool(name="old")
    async def old():
        return {}

    @llm_tool(name="new", reply_tail=True)
    async def new(_ctx=None):
        return {}

    old_payload = getattr(old, LLM_TOOL_META_ATTR).to_ipc_payload(plugin_id="stickers")
    new_payload = getattr(new, LLM_TOOL_META_ATTR).to_ipc_payload(plugin_id="stickers")
    assert "reply_tail" not in old_payload
    assert new_payload["reply_tail"] is True
    assert "_ctx" not in new_payload["parameters"]["properties"]


@pytest.mark.parametrize("opt_in", [False, True])
async def test_registration_transport_preserves_explicit_opt_in(monkeypatch, opt_in):
    from plugin.server.messaging import llm_tool_registry as bridge
    from main_logic.tool_calling import ToolRegistry

    manager = SimpleNamespace(lanlan_name="Cat", tool_registry=ToolRegistry())

    async def register_tool(definition, *, replace=False, owner_check=None):
        manager.tool_registry.register(definition, owner_check=owner_check)
        return True

    manager.register_tool_and_sync = register_tool
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: {"Cat": manager})
    monkeypatch.setattr(tool_router, "_ensure_dispatcher_bound", lambda *_: None)
    monkeypatch.setattr(tool_router, "_remote_tool_ledger", {})
    app = FastAPI()
    from main_routers.cookies_login_router import verify_local_access
    app.dependency_overrides[verify_local_access] = lambda: None
    app.include_router(tool_router.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        monkeypatch.setattr(bridge, "_get_http_client", lambda: client)
        result = await bridge.register_remote_tool(
            plugin_id="tail_transport_test", name="tail_transport_tool", description="",
            parameters={"type": "object", "properties": {}},
            timeout_seconds=20, role="Cat", reply_tail=opt_in,
        )
    assert result["ok"]
    metadata = manager.tool_registry.get("tail_transport_tool").metadata
    assert ("reply_tail" in metadata) == opt_in
    if opt_in:
        assert metadata["reply_tail"] is True
    bridge._plugin_tools.pop("tail_transport_test", None)


@pytest.mark.parametrize("mode", ["original", "spoofed", "wrong_plugin", "legacy", "non_dict_ctx"])
async def test_callback_reserved_context_and_old_arguments(chain, monkeypatch, mode):
    from plugin.server.routes import llm_tools as callback
    from contextlib import nullcontext

    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(callback, "state", SimpleNamespace(
        acquire_plugin_hosts_read_lock=nullcontext,
        plugin_hosts={"stickers": SimpleNamespace(trigger=trigger)},
    ))
    monkeypatch.setattr(callback, "has_plugin_tool", lambda *_: True)
    monkeypatch.setattr(callback, "get_plugin_tool_timeout", lambda *_: 20)
    arguments = {"sticker": "wave"}
    body = {"arguments": arguments, "call_id": "call-A"}
    if mode == "non_dict_ctx":
        arguments["_ctx"] = "forged-string"
    elif mode != "legacy":
        arguments["_ctx"] = {
            "host_reply": {"token": "model-spoof"},
            "lanlan_name": "new-role",
            "run_id": "forged-run",
            "channel": "ui",
        }
    if mode == "original":
        body["host_reply"] = chain.context
    elif mode == "wrong_plugin":
        body["host_reply"] = {**chain.context, "source": "plugin:other"}
    result = await callback.llm_tool_callback("stickers", "send", body)
    assert not result["is_error"]
    actual = trigger.call_args.args[1]
    if mode == "original":
        assert actual["_ctx"] == {
            "host_reply": chain.context,
            "lanlan_name": "Cat",
            "channel": "chat_tool",
        }
        assert arguments["_ctx"]["host_reply"] == {"token": "model-spoof"}
    elif mode != "legacy":
        assert actual["_ctx"] == {"channel": "chat_tool"}
        assert "host_reply" not in actual["_ctx"]
        assert "lanlan_name" not in actual["_ctx"]
        assert "run_id" not in actual["_ctx"]
    else:
        assert actual == {"sticker": "wave"}


@pytest.mark.parametrize("raw_ctx", [None, "ui", 123, ["ui"]])
async def test_callback_coerces_non_dict_ctx_to_chat_tool(monkeypatch, raw_ctx):
    from plugin.server.routes import llm_tools as callback
    from contextlib import nullcontext

    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(callback, "state", SimpleNamespace(
        acquire_plugin_hosts_read_lock=nullcontext,
        plugin_hosts={"stickers": SimpleNamespace(trigger=trigger)},
    ))
    monkeypatch.setattr(callback, "has_plugin_tool", lambda *_: True)
    monkeypatch.setattr(callback, "get_plugin_tool_timeout", lambda *_: 20)
    arguments = {"sticker": "wave", "_ctx": raw_ctx}
    body = {"arguments": arguments, "call_id": "call-B"}

    result = await callback.llm_tool_callback("stickers", "send", body)
    assert not result["is_error"]
    actual = trigger.call_args.args[1]
    assert actual == {"sticker": "wave", "_ctx": {"channel": "chat_tool"}}
    assert arguments["_ctx"] == raw_ctx


async def test_remote_dispatch_does_not_add_context_to_legacy_wire(chain, monkeypatch):
    from main_logic.tool_calling import ToolCall

    client = SimpleNamespace(post=AsyncMock(return_value=httpx.Response(200, json={"output": {}})))
    monkeypatch.setattr(tool_router, "_get_http_client", lambda: client)
    monkeypatch.setattr(tool_router, "_note_dispatch_outcome", lambda *_args, **_kwargs: None)
    metadata = {"callback_url": "http://127.0.0.1:48916/callback", "source": "plugin:stickers"}
    call = ToolCall(name="send", arguments={"sticker": "wave"}, call_id="call-A")
    await tool_router._remote_dispatch(call, metadata)
    assert "host_reply" not in client.post.call_args.kwargs["json"]
    call.host_reply = chain.context
    await tool_router._remote_dispatch(call, metadata)
    assert client.post.call_args.kwargs["json"]["host_reply"] == chain.context


async def test_interrupted_submission_settles_other_unsent_images(chain):
    await register(chain, registration_id="first")
    await register(chain, registration_id="second")
    chain.manager.websocket.send_json.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await finish(chain)
    result = chain.registry.status(chain.context, "first", plugin_id="stickers")
    assert result == {
        "accepted": False, "status": "uncertain", "reason": "submission_interrupted",
    }
    assert chain.registry.cancel(chain.context, "first", plugin_id="stickers") == result
    assert (await register(chain, registration_id="first")) == {**result, "duplicate": True}
    await finish(chain)
    chain.manager.websocket.send_json.assert_awaited_once()
    assert chain.registry.status(chain.context, "second", plugin_id="stickers")["status"] == "cancelled"
    assert chain.registry._retained_bytes == 0


async def test_external_cancellation_during_write_reports_unknown_delivery(chain):
    await register(chain, registration_id="first")
    await register(chain, registration_id="second")
    started = asyncio.Event()
    delivered = []

    async def send(payload):
        delivered.append(payload)
        started.set()
        await asyncio.Event().wait()

    chain.manager.websocket.send_json.side_effect = send
    task = asyncio.create_task(finish(chain))
    await asyncio.wait_for(started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(delivered) == 1
    assert chain.registry.status(chain.context, "first", plugin_id="stickers") == {
        "accepted": False, "status": "uncertain", "reason": "submission_interrupted",
    }
    assert chain.registry.status(chain.context, "second", plugin_id="stickers")["status"] == "cancelled"
    assert chain.registry._retained_bytes == 0
    assert all(not item.blocks for item in chain.registry._registrations.values())


async def test_other_base_exception_reports_unknown_delivery(chain):
    await register(chain, registration_id="first")
    await register(chain, registration_id="second")
    chain.manager.render_chat_blocks = AsyncMock(side_effect=BaseException("test transport abort"))
    with pytest.raises(BaseException, match="test transport abort"):
        await finish(chain)
    assert chain.registry.status(chain.context, "first", plugin_id="stickers") == {
        "accepted": False, "status": "uncertain", "reason": "submission_interrupted",
    }
    assert chain.registry.status(chain.context, "second", plugin_id="stickers")["status"] == "cancelled"
    assert chain.registry._retained_bytes == 0


async def test_validation_capacity_survives_caller_cancellation(chain, monkeypatch):
    import main_logic.reply_tail as module
    import app.main_server.character_runtime as runtime
    import threading

    monkeypatch.setattr(module, "MAX_VALIDATIONS", 1)
    original = runtime._build_plugin_image_chat_blocks
    started, release = threading.Event(), threading.Event()

    def parked(parts):
        started.set()
        assert release.wait(5)
        return original(parts)

    monkeypatch.setattr(module, "_image_validation", (parked, runtime._image_part_payloads_conflict))
    task = asyncio.create_task(register(chain))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert chain.registry._validations == 1
    assert (await register(chain, registration_id="other"))["reason"] == "capacity"
    release.set()
    for _ in range(100):
        if chain.registry._validations == 0:
            break
        await asyncio.sleep(0.01)
    assert chain.registry._validations == 0
    assert chain.registry._retained_bytes == 0


@pytest.mark.parametrize("change", ["none", "reconnect", "expiry"])
async def test_stalled_submission_has_deadline_and_reclaims_image_memory(chain, monkeypatch, change):
    import main_logic.reply_tail as module

    monkeypatch.setattr(module, "SUBMISSION_TIMEOUT_SECONDS", 0.02)
    await register(chain, registration_id="first")
    await register(chain, registration_id="second")
    first, second = chain.registry._registrations.values()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def send(_payload):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    original_socket = chain.manager.websocket
    original_socket.send_json.side_effect = send
    task = asyncio.create_task(finish(chain))
    await asyncio.wait_for(started.wait(), 1)
    if change == "reconnect":
        chain.manager.websocket = SimpleNamespace(send_json=AsyncMock())
    elif change == "expiry":
        first.scope.expires = 0
        chain.registry._prune()
    await asyncio.wait_for(task, 1)
    assert cancelled.is_set()
    assert first.status == "uncertain" and first.reason == "submission_timeout"
    assert second.status == "cancelled"
    assert chain.registry._retained_bytes == 0
    assert first.blocks == second.blocks == []
    original_socket.send_json.assert_awaited_once()
    if change == "reconnect":
        chain.manager.websocket.send_json.assert_not_awaited()
    if change != "expiry":
        result = chain.registry.status(chain.context, "first", plugin_id="stickers")
        assert result == {
            "accepted": False, "status": "uncertain", "reason": "submission_timeout",
        }
        assert chain.registry.cancel(chain.context, "first", plugin_id="stickers") == result
        assert (await register(chain, registration_id="first")) == {**result, "duplicate": True}
        await finish(chain)
        original_socket.send_json.assert_awaited_once()
        first.scope.expires = 0
    chain.registry._prune()
    assert not chain.registry._registrations
    assert not chain.registry._scopes


async def test_submission_budget_is_shared_by_all_attachments(chain, monkeypatch):
    import main_logic.reply_tail as module

    monkeypatch.setattr(module, "SUBMISSION_TIMEOUT_SECONDS", 1.0)
    await register(chain, registration_id="first")
    await register(chain, registration_id="second")
    calls = 0

    async def send(_payload):
        nonlocal calls
        calls += 1
        if calls == 1:
            await asyncio.sleep(0.5)
        else:
            await asyncio.Event().wait()

    chain.manager.websocket.send_json.side_effect = send
    started = time.monotonic()
    await asyncio.wait_for(finish(chain), 5)
    # A per-attachment budget would let the second write run its own full second.
    assert time.monotonic() - started < 1.4
    assert calls == 2
    assert chain.registry.status(chain.context, "first", plugin_id="stickers")["status"] == "submitted"
    assert chain.registry.status(chain.context, "second", plugin_id="stickers")["reason"] == "submission_timeout"
    assert chain.registry._retained_bytes == 0


async def test_context_expiry_caps_submission_deadline(chain, monkeypatch):
    import main_logic.reply_tail as module

    monkeypatch.setattr(module, "SUBMISSION_TIMEOUT_SECONDS", 60.0)
    await register(chain)
    item = next(iter(chain.registry._registrations.values()))
    item.scope.expires = module.time.monotonic() + 0.02

    async def send(_payload):
        await asyncio.Event().wait()

    chain.manager.websocket.send_json.side_effect = send
    await asyncio.wait_for(finish(chain), 1)
    assert item.status == "uncertain" and item.reason == "submission_timeout"
    assert chain.registry._retained_bytes == 0
    # Event-loop timers may fire within one clock-resolution tick of expiry.
    item.scope.expires = 0
    chain.registry._prune()
    assert not chain.registry._registrations


async def test_each_invocation_gets_its_own_scope_even_with_a_repeated_call_id(chain):
    # ID-less providers number each tool round from ``call_0``.
    second = chain.registry.tool_context(chain.manager, chain.owner, "call-A", "plugin:stickers")
    assert second["token"] != chain.context["token"]
    assert second["invocation_id"] != chain.context["invocation_id"]
    assert (await register(chain, registration_id="chosen"))["status"] == "registered"
    assert await chain.registry.register(
        second, "chosen", [image_part()], plugin_id="stickers",
    ) == {"accepted": True, "status": "registered"}
    await finish(chain)
    sent = [call.args[0]["reply_tail"] for call in chain.manager.websocket.send_json.call_args_list]
    assert [tail["call_id"] for tail in sent] == ["call-A", "call-A"]
    assert {tail["invocation_id"] for tail in sent} == {
        chain.context["invocation_id"], second["invocation_id"],
    }


async def test_settled_receipts_and_idle_scopes_do_not_exhaust_capacity(chain, monkeypatch):
    import main_logic.reply_tail as module

    monkeypatch.setattr(module, "MAX_REGISTRATIONS", 1)
    monkeypatch.setattr(module, "MAX_SCOPES", 1)
    # A settled tombstone holds no image, so it takes no registration slot.
    assert chain.registry.cancel(chain.context, "early", plugin_id="stickers")["status"] == "cancelled"
    assert (await register(chain))["status"] == "registered"
    await finish(chain)
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["status"] == "submitted"
    owner = _ReplyTurn("speech-B", "request-B", session=chain.manager.session)
    context = chain.registry.tool_context(chain.manager, owner, "call-B", "plugin:stickers")
    # The closed reply's idle scope made room, its settled receipt went with it.
    assert context is not None
    assert chain.registry.status(chain.context, "image-A", plugin_id="stickers")["reason"] == "invalid_context"
    assert (await chain.registry.register(
        context, "image-B", [image_part()], plugin_id="stickers",
    ))["status"] == "registered"
    # A scope of an open reply, or one still holding an image, is never evicted.
    assert chain.registry.tool_context(chain.manager, owner, "call-C", "plugin:stickers") is None
    assert (await chain.registry.register(
        context, "image-C", [image_part()], plugin_id="stickers",
    ))["reason"] == "capacity"
    monkeypatch.setattr(module, "MAX_SETTLED_RECORDS", 1)
    assert chain.registry.cancel(context, "early-1", plugin_id="stickers")["status"] == "cancelled"
    # An open reply's tombstone still decides its ID, so it is never evicted.
    assert chain.registry.cancel(context, "early-2", plugin_id="stickers") == {
        "accepted": False, "status": "uncertain", "reason": "capacity",
    }
    assert chain.registry.status(context, "early-1", plugin_id="stickers")["status"] == "cancelled"
    owner.reply_tail.completed = True
    owner.turn_ended = True
    await chain.registry.finish(owner.reply_tail)
    assert chain.registry.status(context, "image-B", plugin_id="stickers")["status"] == "submitted"
    monkeypatch.setattr(module, "MAX_SCOPES", 4)
    later = _ReplyTurn("speech-C", "request-C", session=chain.manager.session)
    later_context = chain.registry.tool_context(chain.manager, later, "call-D", "plugin:stickers")
    assert chain.registry.cancel(later_context, "early", plugin_id="stickers")["status"] == "cancelled"
    # Once closed, the oldest settled receipt makes room.
    assert chain.registry.status(context, "image-B", plugin_id="stickers")["reason"] == "registration_not_found"
    assert chain.registry.status(context, "early-1", plugin_id="stickers")["status"] == "cancelled"


async def test_router_answers_out_of_range_requests_with_receipts(chain, monkeypatch):
    from main_routers.cookies_login_router import verify_local_access

    app = FastAPI()
    app.dependency_overrides[verify_local_access] = lambda: None
    app.include_router(tool_router.router)
    monkeypatch.setattr(tool_router, "reply_tail_registry", chain.registry)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local",
    ) as client:
        async def post(operation, **body):
            response = await client.post(f"/api/tools/reply-tail/{operation}", json={
                "context": chain.context, "plugin_id": "stickers", **body,
            })
            assert response.status_code == 200
            return response.json()

        assert (await post(
            "register", registration_id="x" * 129, parts=[image_part()],
        ))["reason"] == "invalid_attachment"
        assert (await post(
            "register", registration_id="a", parts=[image_part()] * 3,
        ))["reason"] == "invalid_attachment"
        assert (await post(
            "register", registration_id="a", parts=["not a part"],
        ))["reason"] == "invalid_attachment"
        assert (await post("status", registration_id=""))["reason"] == "registration_not_found"
        assert (await post("cancel", registration_id=7))["reason"] == "registration_not_found"
    assert chain.registry._registrations == {}


@pytest.mark.parametrize("readable", [True, False])
async def test_a_long_reply_kept_by_its_recovery_is_a_completed_reply(monkeypatch, readable):
    from main_logic.core.tool_calling import ToolCallingMixin
    from main_logic.tool_calling import ToolDefinition, ToolRegistry, ToolResult
    from tests.unit.test_offline_late_completion_turn_ownership import (
        _client, _text, _tool_call, _observe, _wire, _text_turn,
        _make_callback_media_manager,
    )
    import main_logic.reply_tail as module

    registry = ReplyTailRegistry()
    monkeypatch.setattr(module, "reply_tail_registry", registry)
    client = _client([
        [_text("先说一句。"), _tool_call("call-A")],
        [_text("这是很长的一句话。" * 40 if readable else "ahah" * 200), _text("", "stop")],
    ])
    client.enable_response_guard = True
    client.max_response_rerolls = 0
    mgr = _observe(_make_callback_media_manager(client))
    mgr._get_text_guard_max_length = lambda: 30
    mgr.websocket.state = SimpleNamespace(reply_tail_version=1)
    _wire(mgr, client)
    contexts = []

    async def dispatch(call, metadata):
        contexts.append(call.host_reply)
        assert (await registry.register(
            call.host_reply, "image-A", [image_part()], plugin_id="stickers",
        ))["status"] == "registered"
        return ToolResult(call.call_id, call.name, {})

    mgr.tool_registry = ToolRegistry(remote_dispatcher=dispatch)
    mgr.tool_registry.register(ToolDefinition(
        "lookup", "", metadata={"source": "plugin:stickers", "reply_tail": True},
    ))
    client.on_tool_call = ToolCallingMixin._make_tool_call_handler(mgr, client)
    monkeypatch.setattr("main_logic.core.dispatch_text_user_message", lambda *_: None)
    await asyncio.wait_for(_text_turn(mgr, "说点什么", "original-request"), 5)

    discards = [frame["message"] for frame in mgr.websocket.sent if frame.get("type") == "response_discarded"]
    tails = [frame for frame in mgr.websocket.sent if "reply_tail" in frame]
    status = registry.status(contexts[0], "image-A", plugin_id="stickers")
    if readable:
        # The stream keeps the shown text truncated to its last sentence end.
        assert discards == []
        assert len(tails) == 1 and status["status"] == "submitted"
    else:
        assert [json.loads(message)["code"] for message in discards] == ["RESPONSE_TOO_LONG"]
        assert tails == [] and status["status"] == "cancelled"
    assert registry._retained_bytes == 0


@pytest.mark.parametrize("code", ["RESPONSE_LENGTH_TRUNCATED", "RESPONSE_TOO_LONG"])
async def test_the_truncated_recovery_keeps_its_images_for_the_recovered_reply(code):
    from tests.unit.test_offline_late_completion_turn_ownership import _core_manager

    mgr = _core_manager()
    mgr.websocket.state = SimpleNamespace(reply_tail_version=1)
    registry = ReplyTailRegistry()
    reply_turn = mgr._begin_reply_turn(
        speech_id=mgr.current_speech_id, request_id="req-A", meta=None,
    )
    reply_turn.session = mgr.session
    mgr._active_text_request_id = "req-A"
    context = registry.tool_context(mgr, reply_turn, "call-A", "plugin:stickers")
    assert (await registry.register(
        context, "image-A", [image_part()], plugin_id="stickers",
    ))["status"] == "registered"
    truncated = code == "RESPONSE_LENGTH_TRUNCATED"
    message = json.dumps({"code": code, **({"text": "截断到这里。"} if truncated else {})})

    await mgr.handle_response_discarded(
        "length>30", 1, 1, False, message, request_id="req-A", reply_turn=reply_turn,
    )
    await registry.finish(reply_turn.reply_tail)

    tails = [frame for frame in mgr.websocket.sent if "reply_tail" in frame]
    status = registry.status(context, "image-A", plugin_id="stickers")
    if truncated:
        turn_end = next(i for i, frame in enumerate(mgr.websocket.sent) if frame.get("data") == "turn end")
        assert len(tails) == 1 and mgr.websocket.sent.index(tails[0]) > turn_end
        assert status["status"] == "submitted"
    else:
        assert tails == []
        assert status == {"accepted": False, "status": "cancelled", "reason": "reply_discarded"}


@pytest.mark.parametrize("commit", ["reply", "length_recovery", "gibberish_prefix"])
async def test_every_exit_keeping_the_shown_text_completes_the_reply(monkeypatch, commit):
    from tests.unit.test_offline_turn_cancellation_e2e import (
        _SUMMARY_GIBBERISH_TAIL, _client, _length_guarded_client, _reply_chunks,
        _summary_client,
    )

    if commit == "reply":
        client = _client()
        client.script = [_reply_chunks("openai", "你好呀。")]
    elif commit == "length_recovery":
        client, _ = _length_guarded_client("name_prefix")
    else:
        client = _summary_client(monkeypatch, _SUMMARY_GIBBERISH_TAIL)
    tail = SimpleNamespace(completed=False, discard_attempt=lambda: None)
    owner = SimpleNamespace(reply_tail=tail, observation_close_reason="unknown")
    await client.stream_text("Q1", reply_owner=owner)
    assert tail.completed
    assert owner.observation_close_reason == "completed"
