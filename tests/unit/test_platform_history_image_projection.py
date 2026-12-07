"""Platform provider requests omit prior pixels, not shared desktop history."""
import json

import pytest

from tests.unit.test_screen_history_request_sites import (
    _client, _genai_available, _noop_tool, _text, _tool_calls,
)
from tests.unit.test_tool_calling import _GenaiChunk, _GenaiFunctionCall, _GenaiPart
from tests.unit.test_offline_provider_frame_publish import _png_b64, _connection_error, _no_backoff, _SLEEP
from main_logic.tool_calling import ToolImage, ToolResult
from utils.llm_client import HumanMessage
from utils.image_history import image_receipt

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _history(client):
    old = HumanMessage(content=[
        {"type": "text", "text": "desktop attachment words"},
        {"type": "image_url", "image_url": {"url": "https://example.com/private-desktop.png"}},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + _png_b64(3, 3, (90, 80, 70))}},
    ])
    client._conversation_history.append(old)
    return old


def _wire(payload):
    return json.dumps(payload, ensure_ascii=False, default=repr)


def _pixels(payload, provider):
    if provider == "gemini":
        return [part.inline_data.data for message in payload for part in message.parts
                if part.inline_data is not None]
    return [block["image_url"]["url"] for message in payload
            for content in [message.get("content") if isinstance(message, dict) else message.content]
            if isinstance(content, list) for block in content
            if isinstance(block, dict) and block.get("type") == "image_url"]


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_platform_omits_prior_pixels_but_desktop_still_has_them(provider):
    client = _client(provider)
    old = _history(client)
    client.script = ([[_GenaiChunk([_GenaiPart(text="ok")])]] if provider == "gemini"
                     else [[_text("ok"), _text("", "stop")]])
    await client.stream_text("QQ text", consume_pending_images=False)
    assert client.requests
    for payload in client.requests:
        assert "private-desktop.png" not in _wire(payload)
        assert "desktop attachment words" in _wire(payload)
        assert image_receipt(2) in _wire(payload)
        assert not _pixels(payload, provider)
    assert old in client._conversation_history
    assert "private-desktop.png" in _wire(old.content)
    client.requests.clear()
    await client.stream_text("desktop text")
    assert "private-desktop.png" in _wire(client.requests[0])
    assert _pixels(client.requests[0], provider)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_platform_tool_rounds_keep_own_images_and_commit_to_shared_history(provider):
    image = ToolImage(data_b64=_png_b64(4, 4, (1, 2, 3)), mime="image/png")
    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name,
                          output={"result": "lookup-result"}, images=[image])
    client = _client(provider, handler=handler, cap=1)
    _history(client)
    client.script = ([[_GenaiChunk([_GenaiPart(function_call=_GenaiFunctionCall("lookup", id_="c1"))])],
                      [_GenaiChunk([_GenaiPart(text="ok")])]] if provider == "gemini"
                     else [[_tool_calls("c1")], [_text("ok"), _text("", "stop")]])
    await client.stream_text("QQ tools", consume_pending_images=False)
    assert len(client.requests) == 2
    assert all("private-desktop.png" not in _wire(p) for p in client.requests)
    assert "lookup-result" in _wire(client.requests[1])
    assert "lookup-result" in _wire(client._conversation_history)
    if provider == "openai":
        assert "data:image/png;base64," in _wire(client.requests[1])
    else:
        assert "inline_data" in _wire(client.requests[1])


async def test_platform_tools_refusal_retry_keeps_history_projection():
    client = _client(handler=_noop_tool)
    _history(client)
    client.script = [RuntimeError("this model does not support tools"),
                     [_text("ok"), _text("", "stop")]]
    await client.stream_text("QQ retry", consume_pending_images=False)
    assert len(client.requests) == 2
    assert all("private-desktop.png" not in _wire(p) for p in client.requests)


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_platform_current_attachment_is_not_removed(provider):
    client = _client(provider)
    _history(client)
    client.script = ([[_GenaiChunk([_GenaiPart(text="ok")])]] if provider == "gemini"
                     else [[_text("ok"), _text("", "stop")]])
    await client.stream_text("QQ image", consume_pending_images=False,
                             turn_images=[_png_b64(5, 5, (10, 20, 30))])
    assert client.requests
    assert all("private-desktop.png" not in _wire(p) for p in client.requests)
    assert len(_pixels(client.requests[0], provider)) == 1


async def test_platform_transient_retry_keeps_history_projection(monkeypatch):
    client = _client()
    _history(client)
    client.script = [_connection_error(), [_text("ok"), _text("", "stop")]]
    monkeypatch.setattr(_SLEEP, _no_backoff)
    await client.stream_text("QQ retry", consume_pending_images=False)
    assert len(client.requests) == 2
    assert all(not _pixels(p, "openai") for p in client.requests)


async def test_platform_native_fallback_keeps_history_projection():
    from main_logic.omni_offline_client._genai_support import _GenaiToolsUnsupported
    client = _client("gemini", handler=_noop_tool)
    _history(client)
    async def unsupported(**kwargs):
        client.requests.append(kwargs["contents"])
        raise _GenaiToolsUnsupported("tools unsupported")
    client._genai_client.aio.models.generate_content_stream = unsupported
    client.script = [[_text("ok"), _text("", "stop")]]
    await client.stream_text("QQ fallback", consume_pending_images=False)
    assert len(client.requests) == 2
    assert not _pixels(client.requests[0], "gemini")
    assert not _pixels(client.requests[1], "openai")
    assert all("private-desktop.png" not in _wire(p) for p in client.requests)


async def test_request_projection_follows_replaced_boundary_and_fails_closed():
    client = _client()
    old = _history(client)
    current = HumanMessage(content=[{"type": "image_url", "image_url": {"url": "current"}}])
    ref = [current]
    overrides = {"_image_history_boundary": ref}
    _, _, view = client._turn_request_view(overrides)
    assert overrides == {}, "private policy must not leak into provider kwargs"
    assert _pixels(view([old, current]), "openai") == ["current"]
    replaced = HumanMessage(content=[{"type": "image_url", "image_url": {"url": "replacement"}}])
    ref[0] = replaced
    assert _pixels(view([old, replaced]), "openai") == ["replacement"]
    assert not _pixels(view([old, current]), "openai")
    assert "private-desktop.png" in _wire(old.content)
