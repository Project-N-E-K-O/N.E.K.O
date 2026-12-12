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


async def test_media_wire_split_preserves_durable_speech_and_immutable_proofs(monkeypatch):
    import copy
    import json
    from config import nekopower_settings as settings
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from main_routers.platform_dialogue_router import PlatformContentBody
    from utils.platform_content import platform_content_fingerprint
    post = AsyncMock(return_value=httpx.Response(200,
        json={"ok": True, "started": True, "text": "reply", "reason": ""},
        request=httpx.Request("POST", "http://test/internal/platform/dialogue")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = []
    for index in range(3):
        # Stay within the attachment count cap so this exercises the wire cap alone.
        attachments = [{"type": "audio" if a == 0 else "file", "url": "https://example.com/" + "x" * 8100}
                       for a in range(3 if index < 2 else 2)]
        content = {"version": 1, "text": "hello", "attachments": attachments}
        PlatformContentBody(character="cat", contents=[content])  # Each message is individually valid.
        rows.append({"id": index + 1, "event_id": f"M{index + 1}", "sender_id": "owner",
                     "plugin_id": "@host:qq_official", "platform": "qq_official", "chat_type": "dm",
                     "trust_tier": "T1", "is_owner": True, "text": "hello [unread audio]", "content": content})
    assert len(json.dumps([r["content"] for r in rows], ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS
    original = copy.deepcopy(rows)
    rows[0]["content"]["host_audio_transcripts"] = {"0": "I prefer coffee."}
    pending = rows
    requests = []
    while pending:
        chunk, pending = ExternalChannelAdapter._split_fitting_batch(pending, max_tokens=100000)
        assert chunk
        args = inputs()
        args["batch"] = chunk
        assert (await bridge.run_owner_core_turn(**args)).ok
        requests.append(post.call_args.kwargs["json"])
    assert [body["message_ids"] for body in requests] == [[1, 2], [3]]
    assert requests[0]["stored_transcriptions"] == [{"0": "I prefer coffee."}, {}]
    assert requests[1]["stored_transcriptions"] == [{}]
    contents = [c for body in requests for c in body["contents"]]
    assert contents == [r["content"] for r in original]
    assert all(platform_content_fingerprint(c) == platform_content_fingerprint(r["content"])
               for c, r in zip(contents, rows))
    assert all(len(json.dumps(body["contents"], ensure_ascii=False)) <= settings.PLATFORM_MEDIA_WIRE_CHARS
               for body in requests)
    # No durable speech is smuggled into unverified prompt/history fields.
    assert all("I prefer coffee." not in body["text"] + body["memory_text"] for body in requests)


async def test_unfittable_durable_speech_never_silently_uses_metadata_only(monkeypatch):
    from config import nekopower_settings as settings
    post = AsyncMock()
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    args = inputs()
    args["batch"][0]["content"] = {"text": "", "attachments": [
        {"type": "audio", "url": "x" * settings.PLATFORM_MEDIA_WIRE_CHARS}],
        "host_audio_transcripts": {"0": "Preserve my words."}}
    result = await bridge.run_owner_core_turn(**args)
    assert not result.ok and result.reason == "invalid_core_input" and not result.tool_used
    post.assert_not_awaited()


@pytest.mark.parametrize("native_dm", [True, False])
async def test_recent_group_voice_survives_older_attachment_limit(native_dm, monkeypatch):
    import copy
    from config import nekopower_settings as settings
    from nekopower.host.channel_adapter import ExternalChannelAdapter
    from utils.platform_media import PlatformMediaResolver
    contents = [
        {"text": "videos", "attachments": [{"type": "video", "url": f"https://example.com/{i}.mp4"}
            for i in range(settings.PLATFORM_INPUT_MAX_ATTACHMENTS)]},
        {"text": "voice", "attachments": [{"type": "audio", "url": "https://example.com/voice.wav"}]},
        {"text": "afterwards"},
    ]
    rows = [{"id": i + 1, "event_id": f"M{i + 1}", "sender_id": "owner", "platform": "qq_official",
             "plugin_id": "@host:qq_official" if native_dm else "plugin:qq",
             "chat_type": "dm" if native_dm else "group", "trust_tier": "T1", "is_owner": True,
             "text": content["text"], "content": content} for i, content in enumerate(contents)]
    original = copy.deepcopy(rows)
    chunk, remainder = ExternalChannelAdapter._split_fitting_batch(rows, max_tokens=100000)
    if native_dm:
        assert chunk == rows[:1] and remainder == rows[1:]
        next_chunk, tail = ExternalChannelAdapter._split_fitting_batch(remainder, max_tokens=100000)
        assert next_chunk == rows[1:] and tail == []
        assert chunk[0] is rows[0] and next_chunk[0] is rows[1]
    else:
        assert chunk == rows and remainder == []
    assert rows == original
    asr = AsyncMock(return_value="Please remember my spoken request.")
    import io
    import wave
    audio = io.BytesIO()
    with wave.open(audio, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x01\x00" * 16000)
    download = AsyncMock(return_value=audio.getvalue())
    resolver = PlatformMediaResolver(asr, downloader=download)
    if not native_dm:
        requests = []
        async def post(url, **kwargs):
            data = kwargs["json"]
            requests.append(data)
            result = await resolver.resolve(data["character"], data["contents"],
                allow_images=data["allow_images"], image_offset=data["image_offset"])
            return httpx.Response(200, json=result, request=httpx.Request("POST", url))
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
        enriched = [dict(row) for row in rows]
        assert await bridge.resolve_batch_media(character="cat", batch=enriched, allow_images=False) == []
        assert [len(body["contents"]) for body in requests] == [1]
        assert "media_text" not in enriched[0]
        assert enriched[1]["speech"] == ["Please remember my spoken request."]
        assert sum(body["byte_budget"] for body in requests) <= settings.PLATFORM_MEDIA_BATCH_BYTES
        assert sum(body["text_budget"] for body in requests) <= settings.PLATFORM_MEDIA_TEXT_CHARS
        assert "speech" not in enriched[2]
        assert rows == original
        asr.assert_awaited_once()
        download.assert_awaited_once()
        return
    first = await resolver.resolve(character="cat", contents=[r["content"] for r in chunk], allow_images=False)
    assert first["media_texts"][0].count('"reason": "video_unsupported"') == settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    download.assert_not_awaited()
    result = await resolver.resolve(character="cat", contents=[r["content"] for r in next_chunk], allow_images=False)
    assert result["transcripts"] == [["Please remember my spoken request."], []]
    asr.assert_awaited_once()
    download.assert_awaited_once()

async def test_scoped_chunked_media_http_keeps_global_image_indices_and_cache(monkeypatch):
    import copy
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from tests.unit.test_platform_media_understanding import png
    from utils.platform_media import PlatformMediaResolver
    app = FastAPI()
    app.include_router(routes.router)
    download = AsyncMock(return_value=png())
    app.state.platform_media_resolver = PlatformMediaResolver(AsyncMock(), downloader=download)
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    image = {"type": "image", "url": "https://example.com/image.png"}
    rows = [
        {"id": 1, "content": {"text": "first", "attachments": [image] * 2}},
        {"id": 2, "content": {"text": "second", "attachments": [image] * 3 + [
            {"type": "audio", "transcript": "keep my speech"}]}},
    ]
    original = copy.deepcopy(rows)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        for _ in range(2):
            enriched = [dict(row) for row in rows]
            images = await bridge.resolve_batch_media(character="cat", batch=enriched)
            assert len(images) == settings.PLATFORM_MEDIA_MAX_IMAGES
            assert '"image_index": 1' in enriched[0]["media_text"]
            assert '"image_index": 2' in enriched[1]["media_text"]
            assert '"image_index": 3' in enriched[1]["media_text"]
            assert '"image_index": 4' in enriched[1]["media_text"]
            assert '"body_status": "not_read"' in enriched[0]["media_text"]
            assert enriched[1]["speech"] == ["keep my speech"]
            assert [row["media_image_count"] for row in enriched] == [1, 3]
            assert rows == original
    # Re-resolving the same chunks does not redownload/rebill successful work.
    assert download.await_count == 4


@pytest.mark.parametrize("bad_chunk", [0, 1])
@pytest.mark.parametrize("failure", ["http", "shape"])
async def test_scoped_media_chunk_failure_preserves_other_rows(monkeypatch, bad_chunk, failure):
    import copy
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    rows = [{"id": i, "content": {"text": str(i), "attachments": [{"type": "audio"}]}}
            for i in range(3)]
    original = copy.deepcopy(rows)
    requests = []
    async def post(url, **kwargs):
        index = len(requests)
        requests.append(kwargs["json"])
        if index == bad_chunk:
            return httpx.Response(503 if failure == "http" else 200, json={}, request=httpx.Request("POST", url))
        return httpx.Response(200, json={"media_texts": [f"evidence-{index}"], "images": [],
            "transcripts": [[f"speech-{index}"]], "guidance": "guide"}, request=httpx.Request("POST", url))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    enriched = [dict(row) for row in rows]
    assert await bridge.resolve_batch_media(character="cat", batch=enriched) == []
    assert len(requests) == 3 and rows == original
    for index, row in enumerate(enriched):
        if index == bad_chunk:
            assert "media_text" not in row and "speech" not in row
        else:
            assert f"evidence-{index}" in row["media_text"]
            assert row["speech"] == [f"speech-{index}"]
    assert sum(row.get("media_text", "").count("guide") for row in enriched) == 1


async def test_scoped_media_chunks_share_one_deadline(monkeypatch):
    import asyncio
    from config import nekopower_settings as settings
    from unittest.mock import Mock
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_RESOLVE_SECONDS", 0)
    # Signing has already spent most of the overall five-second allowance.
    monkeypatch.setattr(bridge, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 4.9, 5])))
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", 0)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    post = AsyncMock()
    async def slow_post(*args, **kwargs):
        await asyncio.sleep(1)
        pytest.fail("total deadline was not enforced")
    post.side_effect = slow_post
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"content": {"attachments": [{"type": "audio"}]}} for _ in range(3)]
    assert await bridge.resolve_batch_media(character="cat", batch=rows) == []
    post.assert_awaited_once()
    assert all("media_text" not in row for row in rows)


async def test_scoped_media_request_chunks_bound_wire_and_count_without_mutation(monkeypatch):
    import copy
    import json
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_WIRE_CHARS", 180)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 2)
    rows = [{"id": i, "content": {"text": "x" * size, "attachments": [{"type": "video"}]}}
            for i, size in enumerate([5, 5, 100, 200, 5, 5, 5])]
    original = copy.deepcopy(rows)
    chunks = list(bridge._media_chunks(rows))
    assert [[row["id"] for row, _ in chunk] for chunk in chunks] == [[0, 1], [2], [4, 5], [6]]
    assert rows == original
    for chunk in chunks:
        assert len(chunk) <= 2
        assert len(json.dumps([content for _, content in chunk], ensure_ascii=False)) <= 180

@pytest.mark.parametrize("chunk_size", [1, 32])
@pytest.mark.parametrize("failed", [False, True])
async def test_scoped_turn_caps_all_requests_and_preserves_unread_metadata(monkeypatch, chunk_size, failed):
    import copy
    from fastapi import FastAPI
    from config import nekopower_settings as settings
    from main_routers import platform_dialogue_router as routes
    from nekopower.host.platform_input import render_content
    from utils.platform_media import PlatformMediaResolver, MediaError
    from tests.unit.test_platform_media_understanding import wav
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", chunk_size)
    rows = [{"id": i, "content": {"text": f"message-{i}", "attachments": [
        {"type": "audio", "url": f"https://cdn.example/{i}-{j}.wav"} for j in range(2)]}} for i in range(32)]
    original = copy.deepcopy(rows)
    download = AsyncMock(side_effect=MediaError("media_too_large")) if failed else AsyncMock(return_value=wav())
    transcribe = AsyncMock(return_value="spoken words")
    resolver = PlatformMediaResolver(transcribe, downloader=download)
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_media_resolver = resolver
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    requests = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:48911") as client:
        async def post(url, **kwargs):
            requests.append(kwargs["json"])
            return await client.post(url, **kwargs)
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
        enriched = [dict(row) for row in rows]
        assert await bridge.resolve_batch_media(character="cat", batch=enriched) == []
    assert len(requests) == (4 if chunk_size == 1 else 1)
    assert sum(len(c["attachments"]) for r in requests for c in r["contents"]) == settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    assert sum(r["byte_budget"] for r in requests) == settings.PLATFORM_MEDIA_BATCH_BYTES
    assert sum(r["text_budget"] for r in requests) == settings.PLATFORM_MEDIA_TEXT_CHARS
    if failed:
        assert sum(call.kwargs["max_bytes"] for call in download.call_args_list) == settings.PLATFORM_MEDIA_BATCH_BYTES
        transcribe.assert_not_awaited()
        assert download.await_count == (4 if chunk_size == 1 else 2)
    else:
        assert len(wav()) * download.await_count <= settings.PLATFORM_MEDIA_BATCH_BYTES
        assert download.await_count == transcribe.await_count == 8
    for row in enriched[:-4]:
        assert "media_text" not in row and row["media_image_count"] == 0
        assert '"body_status": "not_read"' in render_content(row["content"]["text"], row["content"])
    assert rows == original


async def test_scoped_media_rechecks_before_each_chunk_after_signing(monkeypatch):
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    post = AsyncMock(return_value=httpx.Response(200, json={"media_texts": ["read"], "images": []},
                                                request=httpx.Request("POST", "http://local")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    check = AsyncMock(side_effect=[True, False])
    batch = [{"content": {"attachments": [{"type": "audio"}]}} for _ in range(2)]
    assert await bridge.resolve_batch_media(character="cat", batch=batch, before_request=check) is None
    assert check.await_count == 2
    post.assert_awaited_once()


@pytest.mark.parametrize("failed_check", [0, 1])
async def test_media_gate_exceptions_escape_signing_and_http_fallback(monkeypatch, failed_check):
    import sqlite3
    from config import nekopower_settings as settings
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_MESSAGES", 1)
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    post = AsyncMock(return_value=httpx.Response(200, json={"media_texts": ["read"], "images": []},
                                                request=httpx.Request("POST", "http://local")))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    check = AsyncMock(side_effect=[True] * failed_check + [sqlite3.OperationalError("unavailable")])
    rows = [{"content": {"attachments": [{"type": "audio", "url": "voice"}]}} for _ in range(2)]
    with pytest.raises(sqlite3.OperationalError):
        await bridge.resolve_batch_media(character="cat", batch=rows, before_request=check)
    assert check.await_count == failed_check + 1 and post.await_count == failed_check


@pytest.mark.parametrize("later_kind", ["video", "audio"])
async def test_mentioned_voice_precedes_later_full_attachment_row(monkeypatch, later_kind):
    from config import nekopower_settings as settings
    from nekopower.host.platform_input import render_content
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    async def respond(url, **kwargs):
        contents = kwargs["json"]["contents"]
        recognized = [{str(i): "heard the mention" if a.get("url") == "voice" else "later"
                       for i, a in enumerate(c["attachments"])} for c in contents]
        return httpx.Response(200, json={"media_texts": ["voice evidence"] * len(contents), "images": [],
            "transcripts": [list(r.values()) for r in recognized], "transcriptions": recognized},
            request=httpx.Request("POST", url))
    post = AsyncMock(side_effect=respond)
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"mentioned": True, "content": {"attachments": [{"type": "audio", "url": "voice"}]}},
            {"mentioned": False, "content": {"attachments": [{"type": later_kind}] * 8}}]
    assert await bridge.resolve_batch_media(character="cat", batch=rows) == []
    post.assert_awaited_once()
    payload = post.await_args.kwargs["json"]
    assert payload["contents"][0] == rows[0]["content"]
    if later_kind == "video":
        assert len(payload["contents"]) == 1
    else:
        assert len(payload["contents"][1]["attachments"]) == 7
    assert sum(len(c["attachments"]) for c in payload["contents"]) <= settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    assert rows[0]["speech"] == ["heard the mention"]
    if later_kind == "video":
        assert "media_text" not in rows[1]
    else:
        assert rows[1]["speech"] == ["later"] * 7
        assert '"body_status": "not_read"' in rows[1]["media_text"]
    assert '"body_status": "not_read"' in render_content("", rows[1]["content"])


async def test_mixed_videos_do_not_consume_audio_slots_and_indexes_are_restored(monkeypatch):
    import copy
    from tests.unit.test_platform_media_understanding import wav
    from utils.platform_media import PlatformMediaResolver
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    resolver = PlatformMediaResolver(AsyncMock(side_effect=["first voice", "second voice"]),
                                     downloader=AsyncMock(return_value=wav()))
    requests = []
    async def post(url, **kwargs):
        body = kwargs["json"]
        requests.append(body)
        result = await resolver.resolve(**body)
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"mentioned": True, "content": {"attachments": [
                {"type": "video", "name": f"v{i}.mp4"} for i in range(7)] + [{"type": "audio", "url": "first"}]}},
            {"content": {"attachments": [{"type": "audio", "url": "second"}]}}]
    originals = copy.deepcopy([r["content"] for r in rows])
    assert await bridge.resolve_batch_media(character="cat", batch=rows) == []
    assert len(requests) == 1
    assert [c["attachments"] for c in requests[0]["contents"]] == [[originals[0]["attachments"][7]], originals[1]["attachments"]]
    assert rows[0]["transcriptions"] == {"7": "first voice"}
    assert rows[1]["transcriptions"] == {"0": "second voice"}
    assert rows[0]["speech"] == ["first voice"]
    assert rows[0]["media_text"].count('"body_status": "not_read"') == 7
    assert [r["content"] for r in rows] == originals


async def test_mentioned_image_reserves_slot_before_chronological_processing(monkeypatch):
    import copy
    from tests.unit.test_platform_media_understanding import png
    from utils.platform_media import PlatformMediaResolver
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    downloader = AsyncMock(return_value=png())
    resolver = PlatformMediaResolver(AsyncMock(), downloader=downloader)
    async def post(url, **kwargs):
        result = await resolver.resolve(**kwargs["json"])
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"mentioned": i == 4, "content": {"attachments": [{"type": "image", "url": str(i)}]}} for i in range(5)]
    originals = copy.deepcopy([r["content"] for r in rows])
    images = await bridge.resolve_batch_media(character="cat", batch=rows)
    assert len(images) == 4
    assert [call.args[0] for call in downloader.await_args_list] == ["1", "2", "3", "4"]
    assert "media_text" not in rows[0]
    for index, row in enumerate(rows[1:], 1):
        assert row["media_image_count"] == 1
        assert f'"image_index": {index}' in row["media_text"]
    assert [r["content"] for r in rows] == originals


async def test_empty_url_images_do_not_reserve_slots_or_hide_omitted_metadata(monkeypatch):
    import copy
    from tests.unit.test_platform_media_understanding import png
    from utils.platform_media import PlatformMediaResolver
    from utils.platform_content import render_platform_content
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    downloader = AsyncMock(return_value=png())
    resolver = PlatformMediaResolver(AsyncMock(), downloader=downloader)
    async def post(url, **kwargs):
        result = await resolver.resolve(**kwargs["json"])
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"content": {"attachments": [{"type": "image", "url": "valid"}]}},
            {"mentioned": True, "content": {"attachments": [
                {"type": "image", "url": "", "name": f"missing-{i}.png"} for i in range(4)]}}]
    originals = copy.deepcopy([r["content"] for r in rows])
    images = await bridge.resolve_batch_media(character="cat", batch=rows)
    assert len(images) == 1 and rows[0]["media_image_count"] == 1
    assert '"body_status": "image_attached"' in rows[0]["media_text"]
    assert [call.args[0] for call in downloader.await_args_list] == ["valid"]
    assert "media_text" not in rows[1]
    assert render_platform_content("", rows[1]["content"]).count('"body_status": "not_read"') == 4
    assert [r["content"] for r in rows] == originals


async def test_omitted_video_limitations_are_scoped_away_from_attached_image(monkeypatch):
    from tests.unit.test_platform_media_understanding import png
    from utils.platform_media import PlatformMediaResolver
    from utils.platform_content import render_platform_content
    monkeypatch.setattr(bridge.instance_access, "instance_key", lambda: "test-key")
    resolver = PlatformMediaResolver(AsyncMock(), downloader=AsyncMock(return_value=png()))
    async def post(url, **kwargs):
        result = await resolver.resolve(**kwargs["json"])
        return httpx.Response(200, json=result, request=httpx.Request("POST", url))
    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    rows = [{"content": {"attachments": [{"type": "image", "url": "image", "name": "seen.png"},
                                        {"type": "video", "name": "unread.mp4"}]}}]
    images = await bridge.resolve_batch_media(character="cat", batch=rows)
    assert len(images) == 1 and rows[0]["media_image_count"] == 1
    text = rows[0]["media_text"]
    assert '"body_status": "image_attached"' in text
    assert '"body_status": "not_read"' in text and "unread.mp4" in text
    assert "[Attachment bodies have NOT been downloaded or read." not in text
    rendered = render_platform_content("", rows[0]["content"])
    assert rendered.index('"body_status": "not_read"') < rendered.index("attachments listed in the preceding platform input metadata block")
    assert "For unread attachments in that metadata block" in rendered
    assert "For these attachments" not in rendered


@pytest.mark.parametrize("completion", ["ok", "pending", "connect_error", "unstarted", "revoked"])
async def test_pending_result_collection_is_bounded_read_only_and_never_replayed(monkeypatch, completion):
    pending = {"ok": False, "started": True, "text": "", "reason": "core_result_pending"}
    final = {
        "ok": {"ok": True, "started": True, "text": "cached reply", "reason": ""},
        "pending": pending,
        "unstarted": {"ok": False, "started": False, "text": "", "reason": "session_busy"},
        "revoked": {"ok": False, "started": True, "text": "", "reason": "owner_not_authorized"},
    }
    payloads = []

    async def post(url, *, json, **kwargs):
        payloads.append(dict(json))
        if len(payloads) > 1 and completion == "connect_error":
            raise httpx.ConnectError("offline")
        body = pending if len(payloads) == 1 else final[completion]
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setattr(bridge, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    monkeypatch.setattr(bridge.asyncio, "sleep", AsyncMock())
    result = await bridge.run_owner_core_turn(**inputs())
    assert len(payloads) == (4 if completion == "pending" else 2)
    assert all(p == {**payloads[0], "recover_only": True, "collect_only": True} for p in payloads[1:])
    assert result.tool_used and not result.fallback
    assert result.ok is (completion == "ok")
    assert result.text == ("cached reply" if completion == "ok" else "")


@pytest.mark.parametrize("elapsed", [0, 61])
async def test_real_route_collects_completed_core_reply_without_second_generation(monkeypatch, elapsed):
    from fastapi import FastAPI
    from main_routers import platform_dialogue_router as routes
    from main_logic.platform_gateway import OwnerDialogueGateway
    from tests.unit.test_platform_core_gateway import Manager
    from utils import instance_access
    import time
    now = [time.time()]
    monkeypatch.setattr(instance_access, "time", SimpleNamespace(
        time=lambda: now[0], monotonic=time.monotonic, sleep=time.sleep))
    manager = Manager()
    auth = AsyncMock(return_value=True)
    original = manager._process_stream_input
    collection_calls = []

    async def generate(message):
        await original(message)
        auth.return_value = None
        now[0] += elapsed

    manager._process_stream_input = generate
    gateway = OwnerDialogueGateway(lambda: {"cat": manager}, auth)
    original_submit = gateway.submit

    async def submit(request):
        collection_calls.append(request)
        if request.collect_only:
            auth.return_value = True
        return await original_submit(request)

    gateway.submit = submit
    monkeypatch.setattr(routes, "instance_key", lambda: "test-key")
    app = FastAPI()
    app.include_router(routes.router)
    app.state.platform_dialogue_gateway = gateway
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))) as client:
        monkeypatch.setattr(bridge, "get_internal_http_client", lambda: client)
        result = await bridge.run_owner_core_turn(**inputs())
    assert result.ok and result.text == "desktop earlier / hello" and result.tool_used
    assert manager.calls == 1 and len(collection_calls) == 2
    assert not collection_calls[0].collect_only
    assert collection_calls[1].collect_only and collection_calls[1].recover_only
    assert collection_calls[0].request_id == collection_calls[1].request_id
