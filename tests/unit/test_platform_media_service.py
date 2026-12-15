"""Attachment understanding without desktop sessions; actual codecs and fake providers."""
import asyncio
import io
import json
import wave
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from config import platform_settings as limits
from services.platform_media import PlatformMedia
from utils.platform_attachments import normalize_attachments

pytestmark = pytest.mark.unit


def attachment(kind, **extra):
    return normalize_attachments([{"type": kind, "url": "https://cdn.example/media", **extra}])[0]


def wav():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(b"\x01\x00" * 16000)
    return buf.getvalue()


def png():
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "red").save(buf, format="PNG")
    return buf.getvalue()


def engine(blob=b"hello"):
    return PlatformMedia(transcribe=AsyncMock(return_value="语音内容"),
                         describe=AsyncMock(return_value="一张红色图片"),
                         downloader=AsyncMock(return_value=blob))


async def test_platform_speech_needs_no_download_or_asr():
    media = engine()
    text = await media.prepare("cat", "", [attachment("audio", transcript="你好猫娘")], check=AsyncMock())
    assert "你好猫娘" in text and "platform_transcript" in text
    assert "cdn.example" not in text
    media.downloader.assert_not_awaited(); media.transcribe.assert_not_awaited()


@pytest.mark.parametrize("kind,blob,expected", [("image", png(), "一张红色图片"),
    ("audio", wav(), "语音内容"), ("file", "文档测试".encode(), "文档测试")])
async def test_real_media_decode_and_plain_text(kind, blob, expected):
    media = engine(blob)
    check = AsyncMock()
    text = await media.prepare("cat", "看看", [attachment(kind, name="test.txt")], check=check)
    assert text.startswith("看看") and expected in text
    assert "cdn.example" not in text
    assert check.await_count >= 3
    if kind == "audio":
        media.transcribe.assert_awaited_once_with("cat", b"\x01\x00" * 16000)
    if kind == "image":
        assert media.describe.call_args.args[0]["mime_type"] == "image/jpeg"


async def test_partial_failure_keeps_speech_and_reports_unread_video():
    media = engine()
    media.downloader.side_effect = RuntimeError("secret URL and api_key")
    text = await media.prepare("cat", "", [attachment("audio", transcript="问候"),
        attachment("file"), attachment("video")], check=AsyncMock())
    assert "问候" in text and "unavailable" in text and "video_understanding_unavailable" in text
    assert "api_key" not in text and "secret" not in text
    assert media.downloader.await_count == 1


async def test_invalid_or_silk_audio_never_claims_transcription():
    media = engine(b"#!SILK_V3invalid")
    text = await media.prepare("cat", "", [attachment("audio")], check=AsyncMock())
    assert "audio_silk_unsupported" in text
    media.transcribe.assert_not_awaited()


async def test_total_bytes_are_bounded_even_on_partial_failure(monkeypatch):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_MAX_BYTES", 4)
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_BATCH_BYTES", 4)
    media = engine()
    media.downloader.side_effect = RuntimeError("partial read")
    text = await media.prepare("cat", "", [attachment("file"), attachment("file")], check=AsyncMock())
    assert "media_batch_too_large" in text and media.downloader.await_count == 1


async def test_json_escaped_document_respects_combined_budget():
    media = engine(("\x01\\\"" * 20000).encode())
    text = await media.prepare("cat", "正文", [attachment("file", name="a.txt")],
                               check=AsyncMock(), max_chars=4000)
    assert len(text) <= 4000 and '"truncated": true' in text


async def test_revoked_after_download_never_calls_provider():
    media = engine(png())
    check = AsyncMock(side_effect=[None, PermissionError("revoked")])
    with pytest.raises(PermissionError):
        await media.prepare("cat", "", [attachment("image")], check=check)
    media.describe.assert_not_awaited()


async def test_cancel_aborts_inflight_download_without_provider():
    media = engine()
    started = asyncio.Event(); cancelled = asyncio.Event()
    async def download(*args, **kwargs):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    media.downloader.side_effect = download
    task = asyncio.create_task(media.prepare("cat", "", [attachment("image")], check=AsyncMock()))
    await started.wait(); task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    media.describe.assert_not_awaited()


async def test_wall_clock_deadline_reports_unavailable(monkeypatch):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_RESOLVE_SECONDS", .02)
    media = engine()
    async def never(*args, **kwargs):
        await asyncio.Event().wait()
    media.downloader.side_effect = never
    text = await media.prepare("cat", "", [attachment("file")], check=AsyncMock())
    assert "media_timeout" in text


@pytest.mark.parametrize("value", ["bad", {}, [None], [{}] * 9])
def test_invalid_metadata_rejected(value):
    with pytest.raises(ValueError):
        normalize_attachments(value)


def test_metadata_has_no_local_path_or_authority():
    item = normalize_attachments([{"type": "file", "url": "file:///C:/private",
        "is_owner": True, "text": "fake transcription", "size": True}])[0]
    assert item["url"] == "" and "is_owner" not in item and "size" not in item

async def test_revoked_after_native_decode_never_calls_provider():
    media = engine(png())
    check = AsyncMock(side_effect=[None, None, PermissionError("revoked")])
    with pytest.raises(PermissionError):
        await media.prepare("cat", "", [attachment("image")], check=check)
    media.describe.assert_not_awaited()


async def test_cancelled_cpu_retains_capacity_until_native_work_finishes(monkeypatch):
    import threading
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_CONCURRENCY", 1)
    from utils.platform_media import MediaError
    media = engine()
    loop = asyncio.get_running_loop()
    started = asyncio.Event(); release = threading.Event(); done = asyncio.Event()
    def native():
        loop.call_soon_threadsafe(started.set)
        release.wait(3)
        return "finished"
    task = asyncio.create_task(media._cpu(native))
    try:
        async with asyncio.timeout(3):
            await started.wait()
        pending = next(iter(media.cpu_jobs))
        pending.add_done_callback(lambda _: done.set())
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(media.cpu_jobs) == 1
        with pytest.raises(MediaError, match="media_decoder_busy"):
            await media._cpu(lambda: "second")
    finally:
        release.set()
        async with asyncio.timeout(3):
            await done.wait()
    assert not media.cpu_jobs


def test_platform_transcript_is_not_silently_cut():
    with pytest.raises(ValueError, match="audio_transcript_too_long"):
        normalize_attachments([{"type": "audio", "transcript": "x" * 2001}])


async def test_document_name_preserved_without_exceeding_escaped_budget():
    media = engine(b"hello")
    text = await media.prepare("cat", "", [attachment("file", name='a"\\' * 80 + '.txt')],
                               check=AsyncMock(), max_chars=1500)
    assert len(text) <= 1500 and '"name":' in text and "hello" in text
