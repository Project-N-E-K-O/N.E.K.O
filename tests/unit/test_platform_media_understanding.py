"""Real media decoding/extraction; fake network and ASR provider only."""
import asyncio
import base64
import io
import socket
import wave
import zipfile
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from config import nekopower_settings as settings
from utils import platform_media as media

pytestmark = pytest.mark.unit


def png():
    out = io.BytesIO()
    Image.new("RGB", (48, 32), "red").save(out, format="PNG")
    return out.getvalue()


def wav(seconds=1):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(16000)
        stream.writeframes(b"\x01\x00" * (16000 * seconds))
    return out.getvalue()


def docx():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Actual document words</w:t></w:r></w:p></w:body></w:document>')
    return out.getvalue()


def test_real_pixel_conversion_and_size_limit(monkeypatch):
    result = media.prepare_image(png())
    assert result["mime_type"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(result["data"]))) as image:
        assert image.size == (48, 32) and image.getpixel((0, 0))[0] > 240
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_IMAGE_PIXELS", 10)
    with pytest.raises(media.MediaError, match="image_too_many_pixels"):
        media.prepare_image(png())


def test_real_audio_decode_pcm_and_duration_limit(monkeypatch):
    assert media.decode_audio(wav()) == b"\x01\x00" * 16000
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_AUDIO_SECONDS", 1)
    with pytest.raises(media.MediaError, match="audio_too_long"):
        media.decode_audio(wav(2))


def test_real_desktop_document_parser_and_plain_text():
    assert "Actual document words" in media.read_document("note.docx", "", docx())["content"]
    assert media.read_document("note.txt", "text/plain", b"hello")["content"] == "hello"
    with pytest.raises(Exception):
        media.read_document("program.exe", "application/octet-stream", b"MZrun me")
    with pytest.raises(media.MediaError):
        media.read_document("binary.txt", "text/plain", b"a\x00b")


@pytest.mark.parametrize("url", ["file:///c:/private", "http://127.0.0.1/a", "http://[::1]/a",
    "http://169.254.169.254/latest", "http://10.0.0.1/a", "https://user:secret@example.com/a",
    "http://224.0.0.1/a", "https://example.com:999/a", "http://[::ffff:127.0.0.1]/a",
    "http://example.com/a\nsecret"])
async def test_download_refuses_local_and_credential_urls(url):
    with pytest.raises(media.MediaError):
        await media.download_media(url)


async def test_dns_private_resolution_never_connects(monkeypatch):
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    import aiohttp
    connect = AsyncMock(side_effect=AssertionError("private address reached connection phase"))
    monkeypatch.setattr(aiohttp.TCPConnector, "_wrap_create_connection", connect)
    with pytest.raises(media.MediaError, match="^unsafe_media_address$"):
        await media.download_media("http://cdn.example/image")
    lookup.assert_awaited_once()
    connect.assert_not_awaited()


@pytest.mark.parametrize("case", ["ok", "redirect_private", "declared_large", "declared_batch_large", "stream_large", "encoded", "http404"])
@pytest.mark.parametrize("limit", [2, 8])
async def test_pinned_public_download_and_limits(monkeypatch, case, limit):
    import aiohttp
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    seen = []

    class Response:
        status = 302 if case == "redirect_private" else 404 if case == "http404" else 200
        headers = ({"Location": "http://127.0.0.1/secret"} if case == "redirect_private"
                   else {"Content-Encoding": "gzip"} if case == "encoded" else {})
        content_length = 999 if case == "declared_large" else 4 if case == "declared_batch_large" else None
        @property
        def content(self):
            return self
        data = b"123456789" if case == "stream_large" else b"1234"
        async def read(self, n):
            chunk, self.data = self.data[:n], self.data[n:]
            return chunk
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass

    class Session:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False and kwargs["auto_decompress"] is False
            assert isinstance(kwargs["cookie_jar"], aiohttp.DummyCookieJar)
            self.connector = kwargs["connector"]
        async def __aenter__(self):
            addresses = await self.connector._resolver.resolve("cdn.example", 443)
            assert addresses[0]["host"] == "93.184.216.34"
            return self
        async def __aexit__(self, *args):
            await self.connector.close()
        def get(self, url, **kwargs):
            assert kwargs == {"allow_redirects": False}
            seen.append(url)
            return Response()

    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_BYTES", 8)
    if case in {"ok", "declared_batch_large"} and limit >= 4:
        assert await media.download_media("https://cdn.example/image", max_bytes=limit) == b"1234"
    else:
        with pytest.raises(media.MediaError) as exc:
            await media.download_media("https://cdn.example/image", max_bytes=limit)
        assert isinstance(exc.value, media.MediaNotReadError) is (case in {"http404", "declared_large", "declared_batch_large", "encoded"})
        if case == "declared_large" or (case == "stream_large" and limit == 8):
            assert str(exc.value) == "media_too_large"
        elif case in {"ok", "declared_batch_large", "stream_large"}:
            assert str(exc.value) == "media_batch_too_large"
    assert len(seen) == 1  # No private redirect request, no second DNS lookup.
    lookup.assert_awaited_once()


async def test_end_to_end_real_image_audio_document_partial_failure():
    blobs = {"image": png(), "audio": wav(), "doc": docx()}
    async def download(url, **kwargs):
        if url == "broken":
            raise OSError("private signed URL must not appear")
        return blobs[url]
    transcribe = AsyncMock(return_value="recognized speech")
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    contents = [{"text": "look at these", "reference": {"status": "resolved", "text": "quoted stranger"},
                 "attachments": [{"type": "image", "url": "image"}, {"type": "audio", "url": "audio"},
                                 {"type": "file", "url": "doc", "name": "note.docx"},
                                 {"type": "image", "url": "broken"}]}]
    result = await resolver.resolve("cat", contents)
    assert len(result["images"]) == 1
    assert "recognized speech" in result["texts"][0]
    assert "Actual document words" in result["texts"][0]
    assert "quoted stranger" in result["texts"][0]
    assert "media_read_failed" in result["texts"][0] and "private signed" not in str(result)
    assert "not_read" not in result["texts"][0]
    transcribe.assert_awaited_once_with("cat", b"\x01\x00" * 16000)
    assert contents[0]["text"] == "look at these" and "body_status" not in contents[0]["attachments"][0]
    assert await resolver.resolve("cat", contents) == result
    assert transcribe.await_count == 1


async def test_platform_transcript_avoids_unnecessary_asr_and_download():
    download, transcribe = AsyncMock(), AsyncMock()
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    result = await resolver.resolve("cat", [{"attachments": [{"type": "audio", "transcript": "already recognized"}]}])
    assert "platform_transcript" in result["texts"][0]
    download.assert_not_awaited()
    transcribe.assert_not_awaited()


async def test_cancelled_waiter_rejoins_same_extraction():
    entered, release = asyncio.Event(), asyncio.Event()
    async def transcribe(*args):
        entered.set()
        await release.wait()
        return "speech"
    download = AsyncMock(return_value=wav())
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    contents = [{"attachments": [{"type": "audio", "url": "recording"}]}]
    waiter = asyncio.create_task(resolver.resolve("cat", contents))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release.set()
        result = await asyncio.wait_for(resolver.resolve("cat", contents), timeout=2)
        assert "speech" in result["texts"][0]
        download.assert_awaited_once()
    finally:
        release.set()
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)


async def test_text_and_media_count_budgets(monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_TEXT_CHARS", 5)
    monkeypatch.setattr(settings, "PLATFORM_INPUT_MAX_ATTACHMENTS", 2)
    download = AsyncMock(return_value=b"abcdefghijk")
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    result = await resolver.resolve("cat", [{"attachments": [
        {"type": "file", "name": "a.txt", "url": "x"},
        {"type": "video", "url": "x"}, {"type": "image", "url": "x"}]}])
    assert '"text": "abcde"' in result["texts"][0]
    assert "video_unsupported" in result["texts"][0] and "media_count_limit" in result["texts"][0]
    download.assert_awaited_once()


async def test_unsupported_vision_keeps_document_and_does_not_download_image():
    download = AsyncMock(return_value=b"document text")
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "image", "url": "image"},
                                 {"type": "file", "url": "text", "name": "x.txt"}]}]
    result = await resolver.resolve("cat", contents, allow_images=False)
    assert not result["images"] and "vision_unavailable" in result["texts"][0]
    assert "document text" in result["texts"][0]
    download.assert_awaited_once_with("text", max_bytes=settings.PLATFORM_MEDIA_MAX_BYTES)


async def test_asr_timeout_preserves_previous_attachment(monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_ASR_SECONDS", 0.02)
    async def transcribe(*args):
        await asyncio.Event().wait()
    async def download(url, **kwargs):
        return b"readable" if url == "doc" else wav()
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    result = await resolver.resolve("cat", [{"attachments": [
        {"type": "file", "name": "x.txt", "url": "doc"}, {"type": "audio", "url": "voice"}]}])
    assert "readable" in result["texts"][0] and "media_timeout" in result["texts"][0]


def test_silk_is_an_explicit_failure_not_fake_transcription():
    with pytest.raises(media.MediaError, match="audio_silk_unsupported"):
        media.decode_audio(b"\x02#!SILK_V3unreadable")


async def test_model_audio_uses_desktop_provider_preference(monkeypatch):
    from main_routers import audio_message_router, platform_dialogue_router
    from main_logic.asr_client import offline
    context = {"core_type": "test", "language": "zh", "provider_preference": "local"}
    monkeypatch.setattr(audio_message_router, "_route_context", AsyncMock(return_value=context))
    transcriber = type("Transcriber", (), {"transcribe": AsyncMock(return_value="hello")})()
    calls = []
    def resolve(core_type, **kwargs):
        calls.append((core_type, kwargs))
        return transcriber
    monkeypatch.setattr(offline, "resolve_offline_transcriber", resolve)
    assert await platform_dialogue_router._transcribe_platform_audio("cat", b"pcm") == "hello"
    assert calls == [("test", {"provider_preference": "local"})]
    transcriber.transcribe.assert_awaited_once_with(b"pcm", sample_rate_hz=16000, language="zh")


async def test_cancelled_parser_keeps_worker_budget_until_real_completion(monkeypatch):
    import threading
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_CONCURRENCY", 1)
    entered, release = threading.Event(), threading.Event()
    def blocked_parse():
        entered.set()
        release.wait(timeout=5)
        return "done"
    resolver = media.PlatformMediaResolver(AsyncMock())
    waiter = asyncio.create_task(resolver._run_cpu(blocked_parse))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert len(resolver.cpu_jobs) == 1
        with pytest.raises(media.MediaError, match="media_decoder_busy"):
            await resolver._run_cpu(lambda: "must not run")
    finally:
        release.set()
        await asyncio.gather(*resolver.cpu_jobs)
    assert not resolver.cpu_jobs
    assert await resolver._run_cpu(lambda: "new job") == "new job"


@pytest.mark.parametrize("event_type", ["C2C_MESSAGE_CREATE", "GROUP_AT_MESSAGE_CREATE"])
@pytest.mark.parametrize("platform_transcript", [True, False])
async def test_qq_voice_label_reaches_shared_audio_understanding(event_type, platform_transcript):
    """QQ's non-MIME voice label must not send recordings to document parsing."""
    import json

    from nekopower.host.platform_input import normalize_attachments
    from utils.connection.qq.open_platform import QQOpenPlatformConnection

    connection = QQOpenPlatformConnection.__new__(QQOpenPlatformConnection)
    connection._self_id = "bot-self"
    attachment = {
        "content_type": "voice", "filename": "recording.amr", "size": 2965,
        "url": "https://cdn.example/recording",
    }
    if platform_transcript:
        attachment["asr_refer_text"] = "Please remember to water the flowers"
    payload = {
        "id": "voice-test", "content": "", "group_openid": "group-test",
        "author": {"user_openid": "user-test", "member_openid": "user-test"},
        "attachments": [attachment],
    }
    import copy
    original_attachment = copy.deepcopy(attachment)
    event = connection._convert_event(event_type, payload)
    attachments = normalize_attachments(event["attachments"])
    downloader = AsyncMock(return_value=wav())
    transcriber = AsyncMock(return_value="Decoded by the shared ASR")
    result = await media.PlatformMediaResolver(transcriber, downloader=downloader).resolve(
        "cat", [{"text": "", "attachments": attachments}],
    )
    assert attachments[0]["type"] == "audio"
    assert attachments[0]["content_type"] == "voice"
    assert result["images"] == []
    if platform_transcript:
        assert '"body_status": "platform_transcript"' in result["texts"][0]
        assert attachment["asr_refer_text"] in result["texts"][0]
        downloader.assert_not_awaited()
        transcriber.assert_not_awaited()
    else:
        assert '"body_status": "transcribed"' in result["texts"][0]
        assert "Decoded by the shared ASR" in result["texts"][0]
        downloader.assert_awaited_once_with(attachment["url"], max_bytes=settings.PLATFORM_MEDIA_MAX_BYTES)
        transcriber.assert_awaited_once_with("cat", bytes([1, 0]) * 16000)
    # No URL is exposed as model evidence and the raw transport input stays intact.
    assert attachment["url"] not in json.dumps(result)
    assert payload["attachments"][0] == original_attachment


@pytest.mark.parametrize("transcript,reason", [
    ("", "audio_transcript_empty"), (" \n\t", "audio_transcript_empty"),
    (None, "audio_transcript_invalid"), ({"text": "speech"}, "audio_transcript_invalid"),
])
async def test_empty_or_invalid_asr_is_not_success(transcript, reason):
    import json

    resolver = media.PlatformMediaResolver(AsyncMock(return_value=transcript),
                                           downloader=AsyncMock(return_value=wav()))
    result = await resolver.resolve("cat", [{"attachments": [
        {"type": "audio", "url": "voice", "name": "recording.amr"},
        {"type": "audio", "transcript": "second voice still works"},
    ]}])
    text = result["texts"][0]
    payload = json.loads(text.split(": ", 1)[1].rstrip("]"))
    failed, good = payload["attachments"]
    assert failed["body_status"] == "unavailable" and failed["reason"] == reason
    assert "text" not in failed
    assert good["body_status"] == "platform_transcript"
    assert good["text"] == "second voice still works"


@pytest.mark.parametrize("provided", [True, False])
async def test_recognized_voice_has_shared_utterance_guidance(provided):
    from config.prompts.prompts_platform_input import PLATFORM_AUDIO_GUIDANCE

    attachment = {"type": "audio", "name": "recording.amr", "url": "voice"}
    if provided:
        attachment["transcript"] = "  Can you hear me?  "
    resolver = media.PlatformMediaResolver(AsyncMock(return_value="  Can you hear me?  "),
                                           downloader=AsyncMock(return_value=wav()))
    result = await resolver.resolve("cat", [{"attachments": [attachment]}])
    assert '"text": "Can you hear me?"' in result["texts"][0]
    assert '"body_status": "unavailable"' not in result["texts"][0]
    assert PLATFORM_AUDIO_GUIDANCE in result["guidance"]
    assert "same speaker identity and permissions" in result["guidance"]
    assert "do not invent voice, tone, emotion or background sounds" in result["guidance"]


async def test_supplied_and_generated_speech_keep_attachment_order_without_deduplication():
    downloader = AsyncMock(return_value=wav())
    transcriber = AsyncMock(return_value="Generated middle speech")
    contents = [{"attachments": [
        {"type": "audio", "transcript": "  Repeated speech  "},
        {"type": "audio", "url": "voice"},
        {"type": "audio", "transcript": "Repeated speech"},
        {"type": "file", "transcript": "Not sender speech"},
    ]}]
    result = await media.PlatformMediaResolver(transcriber, downloader=downloader).resolve("cat", contents)
    assert result["transcripts"] == [["Repeated speech", "Generated middle speech", "Repeated speech"]]
    downloader.assert_awaited_once_with("voice", max_bytes=settings.PLATFORM_MEDIA_MAX_BYTES)
    transcriber.assert_awaited_once()


async def test_full_asr_survives_small_per_attachment_evidence_budget():
    speech = "spoken words " * 130
    transcribe = AsyncMock(return_value=speech)
    download = AsyncMock(side_effect=[wav(), *([b"file"] * 7)])
    contents = [{"text": "", "attachments": [{"type": "audio", "url": "voice"},
                 *[{"type": "file", "name": "n.txt", "url": "file"} for _ in range(7)]]}]
    result = await media.PlatformMediaResolver(transcribe, downloader=download).resolve("cat", contents)
    assert result["transcripts"] == [[speech.strip()]]
    assert result["transcriptions"] == [{"0": speech.strip()}]
    assert speech.strip() not in result["media_texts"][0]


@pytest.mark.parametrize("fail_first", [False, True])
async def test_downloader_receives_remaining_batch_budget(monkeypatch, fail_first):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_BYTES", 8)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_BATCH_BYTES", 16)
    limits = []
    async def download(url, *, max_bytes):
        limits.append(max_bytes)
        if fail_first and len(limits) == 1:
            raise media.MediaError("media_too_large")
        return b"x" * min(7, max_bytes)
    content = {"attachments": [{"type": "file", "name": "n.txt", "url": str(i)} for i in range(3)]}
    await media.PlatformMediaResolver(AsyncMock(), downloader=download).resolve("cat", [content])
    assert limits == ([8, 8, 1] if fail_first else [8, 8, 2])


async def test_proven_zero_body_failures_do_not_starve_later_voice():
    download = AsyncMock(side_effect=[media.MediaNotReadError("media_http_error"),
                                     media.MediaNotReadError("media_http_error"), wav()])
    transcribe = AsyncMock(return_value="valid later speech")
    result = await media.PlatformMediaResolver(transcribe, downloader=download).resolve("cat", [{"attachments": [
        {"type": "audio", "url": f"voice-{i}"} for i in range(3)]}])
    assert download.await_count == 3
    assert result["transcripts"] == [["valid later speech"]]
    transcribe.assert_awaited_once()


async def test_unknown_partial_failures_still_consume_full_reservations():
    download = AsyncMock(side_effect=OSError("stream failed after reading bytes"))
    result = await media.PlatformMediaResolver(AsyncMock(), downloader=download).resolve("cat", [{"attachments": [
        {"type": "audio", "url": f"voice-{i}"} for i in range(3)]}])
    assert download.await_count == 2
    assert "media_batch_too_large" in result["texts"][0]


async def test_image_offset_is_validated_and_part_of_media_cache():
    from main_routers.platform_dialogue_router import MediaBody
    from pydantic import ValidationError
    from config import nekopower_settings as settings
    download = AsyncMock(return_value=png())
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "image", "url": "https://example.com/p.png"}]}]
    for invalid in (-1, settings.PLATFORM_MEDIA_MAX_IMAGES + 1):
        with pytest.raises(ValidationError):
            MediaBody(character="cat", contents=contents, image_offset=invalid)
        with pytest.raises(media.MediaError, match="invalid_image_offset"):
            await resolver.resolve("cat", contents, image_offset=invalid)
    first = await resolver.resolve("cat", contents)
    shifted = await resolver.resolve("cat", contents, image_offset=2)
    assert '"image_index": 1' in first["media_texts"][0]
    assert '"image_index": 3' in shifted["media_texts"][0]
    capped = await resolver.resolve("cat", contents, image_offset=settings.PLATFORM_MEDIA_MAX_IMAGES)
    assert capped["images"] == [] and '"reason": "image_count_limit"' in capped["media_texts"][0]
    assert await resolver.resolve("cat", contents, image_offset=2) == shifted
    assert download.await_count == 2

@pytest.mark.parametrize("invalid", [-1, True, 1.5, "5"])
async def test_media_rejects_invalid_turn_budgets(invalid):
    resolver = media.PlatformMediaResolver(AsyncMock())
    for name in ("byte_budget", "text_budget"):
        with pytest.raises(media.MediaError, match="invalid_media_budget"):
            await resolver.resolve("cat", [], **{name: invalid})


async def test_media_budget_reservations_bound_download_and_text_and_cache():
    async def consume(url, *, max_bytes):
        return b"x" * max_bytes
    download = AsyncMock(side_effect=consume)
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "file", "name": "one.txt", "url": "https://example.com/1"},
                                 {"type": "file", "name": "two.txt", "url": "https://example.com/2"}]}]
    first = await resolver.resolve("cat", contents, byte_budget=100, text_budget=10)
    assert download.await_count == 1 and download.call_args.kwargs["max_bytes"] == 100
    assert '"reason": "media_batch_too_large"' in first["media_texts"][0]
    assert '"text": "xxxxx"' in first["media_texts"][0]
    first_task = next(iter(resolver.entries.values()))[0]
    assert await resolver.resolve("cat", contents, byte_budget=100, text_budget=10) == first
    assert next(iter(resolver.entries.values()))[0] is first_task
    assert download.await_count == 1
    await resolver.resolve("cat", contents, byte_budget=200, text_budget=12)
    assert download.await_count == 2 and download.call_args.kwargs["max_bytes"] == 200
    zero = await resolver.resolve("cat", contents, byte_budget=0, text_budget=0)
    assert download.await_count == 2 and '"reason": "media_text_budget_exhausted"' in zero["media_texts"][0]


async def test_partial_cache_retries_only_failed_positions_and_reuses_successes():
    attempts = []
    entered, release = asyncio.Event(), asyncio.Event()
    async def download(url, **kwargs):
        attempts.append(url)
        if url == "retry":
            if attempts.count(url) == 1:
                raise media.MediaNotReadError("media_http_error")
            entered.set()
            await release.wait()
        return png() if url == "image" else b"document words" if url == "document" else wav()
    transcribe = AsyncMock(side_effect=["saved", "recovered"])
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    contents = [{"attachments": [{"type": "audio", "url": "ok"}, {"type": "audio", "url": "retry"},
        {"type": "image", "url": "image"}, {"type": "file", "url": "document", "name": "a.txt"}]}]
    first = await resolver.resolve("cat", contents)
    assert first["transcripts"] == [["saved"]]
    waiter = asyncio.create_task(resolver.resolve("cat", contents))
    duplicate = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        duplicate = asyncio.create_task(resolver.resolve("cat", contents))
        await asyncio.sleep(0)
        release.set()
        second, joined = await asyncio.wait_for(asyncio.gather(waiter, duplicate), 2)
        assert second == joined and second["transcripts"] == [["saved", "recovered"]]
        assert second["images"] == first["images"] and "document words" in second["texts"][0]
        assert attempts == ["ok", "retry", "image", "document", "retry"]
        assert transcribe.await_count == 2
        assert await resolver.resolve("cat", contents) == second
        assert len(attempts) == 5
    finally:
        release.set()
        tasks = [t for t in (waiter, duplicate) if t is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("no_body", [False, True])
async def test_retry_retains_permanent_rejection_and_byte_accounting(no_body):
    attempts = []
    async def download(url, *, max_bytes):
        attempts.append((url, max_bytes))
        if url == "permanent":
            error = media.MediaNotReadError if no_body else media.MediaError
            raise error("media_encoded_response")
        if sum(u == "temporary" for u, _ in attempts) == 1:
            raise media.MediaNotReadError("media_http_error")
        return b"ok"
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "file", "name": "x.txt", "url": u}
                                  for u in ["permanent", "temporary"]]}]
    budget = settings.PLATFORM_MEDIA_MAX_BYTES + 100
    first = await resolver.resolve("cat", contents, byte_budget=budget)
    second = await resolver.resolve("cat", contents, byte_budget=budget)
    assert [url for url, _ in attempts] == ["permanent", "temporary", "temporary"]
    expected = settings.PLATFORM_MEDIA_MAX_BYTES if no_body else 100
    assert attempts[1][1] == attempts[2][1] == expected
    assert '"reason": "media_encoded_response"' in first["media_texts"][0]
    assert '"reason": "media_encoded_response"' in second["media_texts"][0]
    assert '"text": "ok"' in second["media_texts"][0]
    task = next(iter(resolver.entries.values()))[0]
    assert await resolver.resolve("cat", contents, byte_budget=budget) == second
    assert next(iter(resolver.entries.values()))[0] is task


async def test_transient_reservation_can_release_budget_for_skipped_attachment():
    attempts = []
    async def download(url, *, max_bytes):
        attempts.append(url)
        if len(attempts) == 1:
            raise media.MediaError("media_read_failed")
        return b"ok"
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "file", "name": "x.txt", "url": u} for u in ["one", "two"]]}]
    first = await resolver.resolve("cat", contents, byte_budget=100)
    assert '"reason": "media_batch_too_large"' in first["media_texts"][0]
    second = await resolver.resolve("cat", contents, byte_budget=100)
    assert attempts == ["one", "one", "two"]
    assert second["media_texts"][0].count('"text": "ok"') == 2


@pytest.mark.parametrize("body_read", [False, True])
async def test_reduced_batch_allowance_failure_recovers_without_refunding_unknown_read(monkeypatch, body_read):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_MAX_BYTES", 8)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_BATCH_BYTES", 16)
    attempts = []
    async def download(url, *, max_bytes):
        attempts.append((url, max_bytes))
        if url == "A" and sum(u == "A" for u, _ in attempts) == 1:
            raise media.MediaError("media_read_failed")
        data = {"A": b"a", "B": b"b" * 7, "C": b"c" * 2}[url]
        if len(data) > max_bytes:
            error = media.MediaError if body_read else media.MediaNotReadError
            raise error("media_batch_too_large")
        return data
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=download)
    contents = [{"attachments": [{"type": "file", "name": "x.txt", "url": u} for u in "ABC"]}]
    first = await resolver.resolve("cat", contents)
    assert attempts == [("A", 8), ("B", 8), ("C", 1)]
    assert '"reason": "media_batch_too_large"' in first["media_texts"][0]
    second = await resolver.resolve("cat", contents)
    assert attempts == [("A", 8), ("B", 8), ("C", 1), ("A", 8), ("C", 8)]
    assert second["media_texts"][0].count('"body_status": "extracted"') == 3
    task = next(iter(resolver.entries.values()))[0]
    assert await resolver.resolve("cat", contents) == second
    assert next(iter(resolver.entries.values()))[0] is task


async def test_verified_cache_speech_survives_another_rows_partial_retry():
    attempts = []
    async def download(url, **kwargs):
        attempts.append(url)
        assert url == "later", "verified voice must never be redownloaded"
        if len(attempts) == 1:
            raise media.MediaNotReadError("media_http_error")
        return wav()
    transcribe = AsyncMock(return_value="later words")
    resolver = media.PlatformMediaResolver(transcribe, downloader=download)
    contents = [{"attachments": [{"type": "audio", "url": u} for u in ["verified", "later"]]}]
    first = await resolver.resolve("cat", contents, verified_transcriptions=[{"0": "saved words"}])
    assert first["transcriptions"] == [{"0": "saved words"}]
    second = await resolver.resolve("cat", contents)
    assert second["transcriptions"] == [{"0": "saved words", "1": "later words"}]
    assert second["transcripts"] == [["saved words", "later words"]]
    assert attempts == ["later", "later"] and transcribe.await_count == 1


async def test_provider_asr_timeout_retries_only_failed_audio():
    async def download(url, **kwargs):
        return png() if url == "image" else wav()
    downloader = AsyncMock(side_effect=download)
    transcribe = AsyncMock(side_effect=["saved", media.MediaError("ASR_OFFLINE_TIMEOUT"), "recovered"])
    resolver = media.PlatformMediaResolver(transcribe, downloader=downloader)
    contents = [{"attachments": [{"type": "audio", "url": "good"},
        {"type": "audio", "url": "retry"}, {"type": "image", "url": "image"},
        {"type": "video", "url": "unsupported"}]}]
    first = await resolver.resolve("cat", contents)
    assert 'ASR_OFFLINE_TIMEOUT' in first["texts"][0]
    second = await resolver.resolve("cat", contents)
    assert second["transcripts"] == [["saved", "recovered"]]
    assert second["images"] == first["images"]
    assert 'video_unsupported' in second["texts"][0]
    assert [call.args[0] for call in downloader.await_args_list] == ["good", "retry", "image", "retry"]
    assert transcribe.await_count == 3
    assert await resolver.resolve("cat", contents) == second
    assert transcribe.await_count == 3


async def test_verified_overlays_do_not_share_cached_speech_or_reread_images():
    import copy
    async def download(url, **kwargs):
        return png() if url == "image" else wav()
    downloader = AsyncMock(side_effect=download)
    transcribe = AsyncMock(return_value="fresh ASR")
    resolver = media.PlatformMediaResolver(transcribe, downloader=downloader)
    contents = [{"attachments": [{"type": "audio", "url": "voice"}, {"type": "image", "url": "image"}]}]
    original = copy.deepcopy(contents)
    fresh = await resolver.resolve("cat", contents)
    for words in ("durable A", "durable B", "durable A"):
        result = await resolver.resolve("cat", contents, verified_transcriptions=[{"0": words}])
        assert result["transcripts"] == [[words]]
        assert result["transcriptions"] == [{"0": words}]
        assert words in result["media_texts"][0] and "fresh ASR" not in result["media_texts"][0]
        assert result["images"] == fresh["images"]
    assert await resolver.resolve("cat", contents) == fresh
    assert contents == original
    assert downloader.await_count == 2 and transcribe.await_count == 1


async def test_concurrent_verified_overlay_joins_pending_base_artifacts():
    entered, release = asyncio.Event(), asyncio.Event()
    async def transcribe(*args):
        entered.set()
        await release.wait()
        return "fresh ASR"
    async def download(url, **kwargs):
        return png() if url == "image" else wav()
    downloader = AsyncMock(side_effect=download)
    resolver = media.PlatformMediaResolver(transcribe, downloader=downloader)
    contents = [{"attachments": [{"type": "audio", "url": "voice"}, {"type": "image", "url": "image"}]}]
    tasks = [asyncio.create_task(resolver.resolve("cat", contents))]
    try:
        await asyncio.wait_for(entered.wait(), 2)
        for words in ("durable A", "durable B", "durable A"):
            tasks.append(asyncio.create_task(resolver.resolve("cat", contents, verified_transcriptions=[{"0": words}])))
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 2)
        assert [r["transcripts"] for r in results] == [[["fresh ASR"]], [["durable A"]], [["durable B"]], [["durable A"]]]
        assert len(results[0]["images"]) == 1
        assert all(r["images"] == results[0]["images"] for r in results)
        assert [call.args[0] for call in downloader.await_args_list] == ["voice", "image"]
    finally:
        release.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.parametrize("seed_with_overlay", [False, True])
async def test_overlay_recovery_reuses_new_artifacts_without_overwriting_base_speech(seed_with_overlay):
    async def download(url, **kwargs):
        return png() if url == "image" else wav()
    downloader = AsyncMock(side_effect=download)
    outcomes = ([media.MediaError("ASR_OFFLINE_TIMEOUT"), "recovered B"] if seed_with_overlay else
                ["fresh A", media.MediaError("ASR_OFFLINE_TIMEOUT"), "recovered B"])
    transcribe = AsyncMock(side_effect=outcomes)
    resolver = media.PlatformMediaResolver(transcribe, downloader=downloader)
    contents = [{"attachments": [{"type": "audio", "url": "A"}, {"type": "audio", "url": "B"},
                                {"type": "image", "url": "image"}]}]
    overlay = [{"0": "durable A"}]
    first = await resolver.resolve("cat", contents, **({"verified_transcriptions": overlay} if seed_with_overlay else {}))
    assert "ASR_OFFLINE_TIMEOUT" in first["media_texts"][0]
    recovered = await resolver.resolve("cat", contents, verified_transcriptions=overlay)
    assert recovered["transcripts"] == [["durable A", "recovered B"]]
    assert recovered["images"] == first["images"]
    calls = downloader.await_count, transcribe.await_count
    base = await resolver.resolve("cat", contents)
    assert base["transcripts"] == [["durable A" if seed_with_overlay else "fresh A", "recovered B"]]
    assert base["images"] == first["images"]
    assert (downloader.await_count, transcribe.await_count) == calls
    assert await resolver.resolve("cat", contents) == base
    assert await resolver.resolve("cat", contents, verified_transcriptions=overlay) == recovered
    assert (downloader.await_count, transcribe.await_count) == calls


async def test_failed_overlay_task_clears_all_aliases_before_next_base_request(monkeypatch):
    monkeypatch.setattr(media.settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", 0.01)
    downloader, transcribe = AsyncMock(return_value=wav()), AsyncMock(return_value="fresh words")
    resolver = media.PlatformMediaResolver(transcribe, downloader=downloader)
    for _ in range(media.settings.PLATFORM_MEDIA_CONCURRENCY):
        await resolver.slots.acquire()
    contents = [{"attachments": [{"type": "audio", "url": "voice"}]}]
    try:
        with pytest.raises(TimeoutError):
            await resolver.resolve("cat", contents, verified_transcriptions=[{"0": "saved words"}])
        assert resolver.entries == {}
    finally:
        for _ in range(media.settings.PLATFORM_MEDIA_CONCURRENCY):
            resolver.slots.release()
    # The short timeout above targets slot acquisition, not audio decoding.
    monkeypatch.setattr(media.settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", 20)
    result = await resolver.resolve("cat", contents)
    assert result["transcripts"] == [["fresh words"]]
    downloader.assert_awaited_once()
    transcribe.assert_awaited_once()


async def test_failed_task_cleanup_keeps_replaced_cache_entry(monkeypatch):
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=AsyncMock())
    entered, release = asyncio.Event(), asyncio.Event()
    async def fail(*args, **kwargs):
        entered.set()
        await release.wait()
        raise TimeoutError("slot unavailable")
    monkeypatch.setattr(resolver, "_resolve", fail)
    caller = asyncio.create_task(resolver.resolve("cat", [{"attachments": []}],
                                                verified_transcriptions=[{}]))
    replacement = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        key, (failed, created) = next(iter(resolver.entries.items()))
        resolver.entries["old-alias"] = (failed, created)
        replacement = asyncio.create_task(asyncio.sleep(0))
        resolver.entries[key] = (replacement, created)
        release.set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(caller, 2)
        assert set(resolver.entries) == {key} and resolver.entries[key][0] is replacement
    finally:
        release.set()
        for task in (caller, replacement):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*[task for task in (caller, replacement) if task is not None], return_exceptions=True)


async def test_failed_aliases_are_cleared_even_after_waiter_cancels(monkeypatch):
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=AsyncMock())
    entered, release = asyncio.Event(), asyncio.Event()
    async def fail(*args, **kwargs):
        entered.set()
        await release.wait()
        raise TimeoutError("slot unavailable")
    monkeypatch.setattr(resolver, "_resolve", fail)
    caller = asyncio.create_task(resolver.resolve("cat", [{"attachments": [{"type": "audio"}]}],
                                                verified_transcriptions=[{"0": "saved"}]))
    task = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert len(resolver.entries) == 2
        task = next(iter(resolver.entries.values()))[0]
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert not task.done()
        release.set()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(task), 2)
        assert resolver.entries == {}
    finally:
        release.set()
        for current in (caller, task):
            if current is not None and not current.done():
                current.cancel()
        await asyncio.gather(*[current for current in (caller, task) if current is not None], return_exceptions=True)


@pytest.mark.parametrize("count", [4, 5])
@pytest.mark.parametrize("image_offset", [0, 2, 4])
async def test_merged_cached_images_obey_current_budget(count, image_offset):
    import copy
    import json
    image = media.prepare_image(png())
    image.pop("first_frame_only")
    artifacts = {(0, index): {"item": {"type": "image", "name": f"{index}.png",
        "body_status": "image_attached", "image_index": index + 1},
        "image": dict(image), "transcript": "", "bytes": len(png())} for index in range(count)}
    original = copy.deepcopy(artifacts)
    resolver = media.PlatformMediaResolver(AsyncMock(), downloader=AsyncMock())
    contents = [{"attachments": [{"type": "image", "url": str(index)} for index in range(count)]}]
    extraction = await resolver._extract("cat", contents, allow_images=True, image_offset=image_offset,
        byte_budget=media.settings.PLATFORM_MEDIA_BATCH_BYTES, text_budget=media.settings.PLATFORM_MEDIA_TEXT_CHARS,
        reusable=artifacts)
    result = extraction.output
    selected = min(count, media.settings.PLATFORM_MEDIA_MAX_IMAGES - image_offset)
    assert len(result["images"]) == selected and result["image_counts"] == [selected]
    text = result["media_texts"][0]
    # Inspect actual rendered metadata, not only the cached artifact objects.
    metadata, _ = json.JSONDecoder().raw_decode(text[text.index('{'):])
    for index, item in enumerate(metadata["attachments"]):
        if index < selected:
            assert item["body_status"] == "image_attached" and item["image_index"] == image_offset + index + 1
        else:
            assert item["body_status"] == "unavailable" and item["reason"] == "image_count_limit"
            assert "image_index" not in item
    assert artifacts == original
    resolver.downloader.assert_not_awaited()


@pytest.mark.parametrize("mime", ["text/plain", "text/plain; charset=utf-8", "TEXT/PLAIN"])
@pytest.mark.parametrize("name", ["", "attachment"])
def test_plain_text_mime_without_extension_is_bounded(name, mime, monkeypatch):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_TEXT_CHARS", 5)
    assert media.read_document(name, mime, b"\xef\xbb\xbfhello world") == {"content": "hello", "truncated": True}
    assert media.read_document(name, mime, b"hello") == {"content": "hello", "truncated": False}
    with pytest.raises(media.MediaError, match="^unsupported_document$"):
        media.read_document(name, mime, b"\xff")
    with pytest.raises(media.MediaError, match="document_binary_text"):
        media.read_document(name, mime, b"hello world\x00")


def test_unnamed_non_text_mime_is_not_treated_as_plain_text():
    with pytest.raises(media.MediaError, match="unsupported_document"):
        media.read_document("", "application/octet-stream", b"hello")


async def test_unnamed_plain_text_attachment_reaches_resolved_evidence():
    downloader = AsyncMock(return_value=b"unnamed document words")
    asr = AsyncMock()
    resolver = media.PlatformMediaResolver(asr, downloader=downloader)
    result = await resolver.resolve("cat", [{"attachments": [{"type": "file", "name": "",
        "content_type": "text/plain", "url": "https://example.com/document"}]}])
    assert "unnamed document words" in result["media_texts"][0]
    assert '"body_status": "extracted"' in result["media_texts"][0]
    asr.assert_not_awaited()
    downloader.assert_awaited_once()


@pytest.mark.parametrize("extension", ["pdf", "docx", "xlsx", "pptx"])
def test_supported_document_precedes_misleading_text_mime(extension, monkeypatch):
    from tests.unit import test_document_parser as fixtures
    content = "Supported document words"
    blob = getattr(fixtures, f"_{extension}_bytes")(content)
    if extension == "pdf":
        blob += b"\x00"
    result = media.read_document("report." + extension, "text/plain", blob)
    assert result["document_type"] == extension and content in result["content"]
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_TEXT_CHARS", 12)
    limited = media.read_document("report." + extension, "text/plain", blob)
    assert len(limited["content"]) <= 12 and limited["truncated"]


@pytest.mark.parametrize("name", ["report.txt", ""])
def test_pdf_magic_precedes_text_extension_and_mime(name):
    from tests.unit.test_document_parser import _pdf_bytes
    result = media.read_document(name, "text/plain", _pdf_bytes("Detected PDF") + b"\x00")
    assert result["document_type"] == "pdf" and "Detected PDF" in result["content"]


@pytest.mark.parametrize("name,error", [("report.pdf", "invalid_pdf"), ("report.docx", "invalid_ooxml"),
    ("report.docm", "macro_document_unsupported"), ("report.doc", "legacy_office_unsupported")])
def test_document_validation_failure_never_falls_back_to_text(name, error):
    with pytest.raises(media.MediaError, match="^" + error + "$"):
        media.read_document(name, "text/plain", b"plain words")


@pytest.mark.parametrize("name,mime", [("", "text/plain"), ("attachment", "TEXT/PLAIN; charset=utf-8"),
                                       ("note.txt", "application/octet-stream")])
async def test_invalid_text_encoding_is_permanent_and_cached(name, mime):
    downloader = AsyncMock(return_value=b"\xffinvalid")
    asr = AsyncMock()
    resolver = media.PlatformMediaResolver(asr, downloader=downloader)
    contents = [{"attachments": [{"type": "file", "name": name, "content_type": mime,
                                 "url": "https://example.com/invalid"}]}]
    for _ in range(2):
        result = await resolver.resolve("cat", contents)
        assert '"reason": "unsupported_document"' in result["media_texts"][0]
        assert '"body_status": "unavailable"' in result["media_texts"][0]
        assert "media_read_failed" not in result["media_texts"][0]
    downloader.assert_awaited_once()
    asr.assert_not_awaited()
