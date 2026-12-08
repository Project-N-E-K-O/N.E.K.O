"""Transport failure semantics without contacting Main or an actual provider."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from nekopower.host import platform_core_client as bridge

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def inputs():
    return dict(character="cat", platform="qq_official", sender_id="owner", chat_id="owner",
                batch=[{"id": 1, "event_id": "event1", "text": "hello"}])


async def test_core_client_stable_identity_and_success(monkeypatch):
    payload = {"ok": True, "started": True, "text": "reply", "reason": ""}
    post = AsyncMock(return_value=httpx.Response(200, json=payload,
                    request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    first = await bridge.run_owner_core_turn(**inputs())
    second = await bridge.run_owner_core_turn(**inputs())
    assert first.ok and second.text == "reply" and first.tool_used
    assert first.session_id == "core:cat"
    assert post.call_args_list[0].kwargs["json"] == post.call_args_list[1].kwargs["json"]
    assert post.call_args.kwargs["json"]["text"] == "hello"


@pytest.mark.parametrize("error,retry", [(httpx.ConnectError("secret"), True),
    (httpx.ConnectTimeout("secret"), True), (httpx.ReadTimeout("secret"), False),
    (httpx.RemoteProtocolError("secret"), False)])
async def test_transport_failure_retry_only_if_definitely_not_sent(monkeypatch, error, retry):
    post = AsyncMock(side_effect=error)
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert not result.ok and not result.fallback
    assert result.tool_used is (not retry)
    assert result.reason == ("session_busy" if retry else "core_delivery_unknown")
    assert "secret" not in result.reason


@pytest.mark.parametrize("text", ["", " ", "x" * 16001])
async def test_invalid_input_never_sent(monkeypatch, text):
    post = AsyncMock()
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    args = inputs()
    args["batch"][0]["text"] = text
    result = await bridge.run_owner_core_turn(**args)
    assert result.reason == "invalid_core_input" and not result.tool_used
    post.assert_not_awaited()


async def test_malformed_response_never_allows_fallback(monkeypatch):
    post = AsyncMock(return_value=httpx.Response(200, json={"ok": True},
                    request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert result.reason == "core_delivery_unknown" and result.tool_used and not result.ok


@pytest.fixture(autouse=True)
def isolated_instance_key(monkeypatch):
    from utils import instance_access
    monkeypatch.setattr(instance_access, "instance_key", lambda: "test-key")


@pytest.mark.parametrize("remote", [False, True])
async def test_real_client_signs_platform_hop_in_native_and_remote_mode(monkeypatch, remote):
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from utils import deployment
    from utils.http.internal_client import internal_service_event_hooks

    monkeypatch.setattr(deployment, "is_behind_proxy", lambda: remote)
    monkeypatch.setattr(deployment, "is_remote_backend_deployment", lambda: remote)
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    app = FastAPI()
    app.include_router(routes.router)
    submit = AsyncMock(return_value={"ok": True, "started": True, "text": "reply", "reason": ""})
    app.state.platform_dialogue_gateway = SimpleNamespace(submit=submit)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, event_hooks=internal_service_event_hooks()) as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        result = await bridge.run_owner_core_turn(**inputs())
    assert result.ok, result.reason
    assert result.text == "reply"
    submit.assert_awaited_once()


async def test_signing_failure_does_not_send_or_consume_turn(monkeypatch, caplog):
    from utils import instance_access

    def unavailable_key():
        raise OSError("private-key-location")

    monkeypatch.setattr(instance_access, "instance_key", unavailable_key)
    post = AsyncMock()
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    result = await bridge.run_owner_core_turn(**inputs())
    assert not result.ok and not result.tool_used
    assert result.reason == "session_busy"
    post.assert_not_awaited()
    assert "private-key-location" not in caplog.text


async def test_media_notice_reaches_existing_core_without_claiming_body_access(monkeypatch):
    from nekopower.host.platform_input import normalize_attachments, render_content
    post = AsyncMock(return_value=httpx.Response(200, json={
        "ok": True, "started": True, "text": "reply", "reason": "",
    }, request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    args = inputs()
    content = {"version": 1, "text": "", "attachments": normalize_attachments([
        {"type": "audio", "transcript": "platform voice text", "url": "https://cdn.example/token"},
        {"type": "image", "name": "picture.png"},
        {"type": "file", "name": "document.pdf"},
    ])}
    args["batch"][0].update(content=content, text=render_content("", content))
    assert (await bridge.run_owner_core_turn(**args)).ok
    assert post.call_args.kwargs["json"]["contents"] == [content]
    sent = post.call_args.kwargs["json"]["text"]
    assert "platform voice text" in sent and "picture.png" in sent and "document.pdf" in sent
    assert "NOT been downloaded or read" in sent and "https://cdn.example/token" not in sent


async def test_full_owner_media_http_hop_uses_shared_resolver(monkeypatch):
    import io
    from PIL import Image
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from tests.unit.test_platform_core_gateway import Manager
    from nekopower.host.platform_input import render_content
    from utils.platform_media import PlatformMediaResolver
    image = io.BytesIO()
    Image.new("RGB", (12, 12), "blue").save(image, format="PNG")
    manager = Manager()
    received = []
    original = manager._process_stream_input
    async def capture(message):
        received.append(message)
        await original(message)
    manager._process_stream_input = capture
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock(return_value=image.getvalue()))
    monkeypatch.setattr(routes, "get_session_manager", lambda: {"cat": manager})
    monkeypatch.setattr(routes, "_authorize", AsyncMock(return_value=True))
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    content = {"text": "describe", "attachments": [{"type": "image", "url": "https://cdn.example/secret"}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        result = await bridge.run_owner_core_turn(character="cat", platform="qq_official", sender_id="owner",
            chat_id="owner", batch=[{"id": 1, "event_id": "media", "content": content, "text": render_content("describe", content)}])
    assert result.ok and result.tool_used and manager.calls == 1
    assert received[0]["platform_images"][0].startswith("/9j/")
    assert "image_attached" in received[0]["data"] and "secret" not in received[0]["data"]
    assert "NOT been downloaded" not in received[0]["data"]
    assert received[0]["source"] == "platform_owner"


async def test_host_asr_writeback_does_not_change_core_retry_payload(monkeypatch):
    post = AsyncMock(return_value=httpx.Response(200,
        json={"ok": True, "started": True, "text": "reply", "reason": ""},
        request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    args = inputs()
    content = {"version": 1, "text": "", "attachments": [{"type": "audio", "url": "https://example.com/voice.wav"}]}
    args["batch"][0]["content"] = content
    assert (await bridge.run_owner_core_turn(**args)).ok
    first = post.call_args.kwargs["json"]
    content["host_audio_transcripts"] = {"0": "I prefer coffee."}
    assert (await bridge.run_owner_core_turn(**args)).ok
    second = post.call_args.kwargs["json"]
    assert first.pop("stored_transcriptions") == [{}]
    assert second.pop("stored_transcriptions") == [{"0": "I prefer coffee."}]
    assert second == first
    assert first["message_ids"] == [1]
    assert "host_audio_transcripts" not in first["contents"][0]


async def test_scoped_media_carries_canonical_speech_ahead_of_optional_evidence(monkeypatch):
    from config import nekopower_settings as settings
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from utils.tokenize import count_tokens
    speech = "spoken correction: coffee"
    result = {"media_texts": ["x " * 10000], "images": [], "guidance": "", "transcripts": [[speech]]}
    post = AsyncMock(return_value=httpx.Response(200, json=result, request=httpx.Request("POST", "http://test")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    content = {"text": "body " * 100, "attachments": [{"type": "audio", "url": "voice"}]}
    canonical = [{"event_id": "M1", "sender_id": "member", "text": content["text"], "content": content}]
    batch = [dict(canonical[0])]
    await bridge.resolve_batch_media(character="cat", batch=batch)
    assert batch[0]["speech"] == [speech]
    monkeypatch.setattr(settings, "DIALOGUE_PROMPT_TEXT_MAX_TOKENS", 180)
    rendered = ExternalChannelAdapter._render_incoming_section(batch, chat_type="group", platform="qq_official", canonical_items=canonical)
    assert speech in rendered and count_tokens(rendered) <= 180
    batch[0]["speech"] = ["too many words " * 200]
    with pytest.raises(ValueError, match="invalid_media_input"):
        ExternalChannelAdapter._render_incoming_section(batch, chat_type="group", platform="qq_official", canonical_items=canonical)
