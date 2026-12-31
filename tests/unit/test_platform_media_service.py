"""Attachment understanding without desktop sessions; actual codecs and fake providers."""
import asyncio
import io
import json
import sys
import wave
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from config import platform_settings as limits
from services.platform_media import PlatformMedia
from tests.process_isolation import child_process_env
from utils import process_creation
from utils.platform_attachments import normalize_attachments

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def isolated_workers(monkeypatch, tmp_path):
    launch = process_creation.popen
    env = child_process_env(tmp_path)

    def spawn(*args, **kwargs):
        return launch(*args, env=env, **kwargs)

    monkeypatch.setattr(process_creation, "popen", spawn)


def attachment(kind, **extra):
    return normalize_attachments([{"type": kind, "url": "https://cdn.example/media", **extra}])[0]


def records(text):
    return json.loads(text.rsplit("\n", 1)[-1])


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
    speech, file, video = records(text)
    assert speech["text"] == "问候"
    assert file == {"type": "file", "name": "", "status": "unavailable", "reason": "media_read_failed"}
    assert video["status"] == "unavailable" and video["reason"] == "video_understanding_unavailable"
    assert "api_key" not in text and "secret" not in text
    assert media.downloader.await_count == 1


@pytest.mark.parametrize("metadata", [b"", b"JUNK\x03\x00\x00\x00abc\x00"])
async def test_truncated_wav_never_reaches_asr(metadata):
    data = wav()
    # Optional odd-sized RIFF chunks include one pad byte before the data header.
    data = data[:4] + (len(data) + len(metadata) - 8).to_bytes(4, "little") + data[8:36] + metadata + data[36:]
    media = engine(data[:-16000])
    item, = records(await media.prepare("cat", "", [attachment("audio")], check=AsyncMock()))
    assert item["status"] == "unavailable" and item["reason"] == "audio_truncated"
    media.transcribe.assert_not_awaited()


async def test_truncated_stereo_wav_above_download_cap_never_reaches_asr():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as stream:
        stream.setnchannels(2)
        stream.setsampwidth(2)
        stream.setframerate(48000)
        stream.writeframes(bytes(192_000))  # Only one second of a declared minute.
    data = bytearray(buf.getvalue())
    data[4:8] = (11_520_036).to_bytes(4, "little")
    data[40:44] = (11_520_000).to_bytes(4, "little")
    media = engine(bytes(data))
    item, = records(await media.prepare("cat", "", [attachment("audio")], check=AsyncMock()))
    assert item["status"] == "unavailable" and item["reason"] == "audio_truncated"
    media.transcribe.assert_not_awaited()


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
    media = engine(("\t\\\"" * 20000).encode())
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
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_RESOLVE_SECONDS", .4)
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
        release.wait()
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
    assert len(text) <= 1500 and "hello" in text
    assert records(text)[0]["name"] == ('a"\\' * 80 + '.txt')[:128]


async def test_existing_transcript_has_priority_over_long_document():
    media = engine(b"x" * 8000)
    speech = '请总结"第三节"' * 40
    text = await media.prepare("cat", "", [attachment("file", name="a.txt"),
        attachment("audio", transcript=speech)], check=AsyncMock(), max_chars=1500)
    file, audio = records(text)
    assert file["truncated"] and file["text"]
    assert audio["status"] == "platform_transcript" and audio["text"] == speech
    assert len(text) <= 1500


@pytest.mark.parametrize("budget", [1, 2, 3])
async def test_no_empty_success_when_json_will_not_fit(monkeypatch, budget):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_TEXT_CHARS", budget)
    text = await engine().prepare("cat", "", [attachment("audio", transcript='"')], check=AsyncMock())
    item, = records(text)
    assert item["status"] == "unavailable" and item["reason"] == "media_text_limit"
    assert "text" not in item


async def test_permission_error_from_provider_is_not_access_revocation():
    media = engine(png())
    media.describe.side_effect = PermissionError("private path")
    text = await media.prepare("cat", "", [attachment("image")], check=AsyncMock())
    assert records(text)[0]["reason"] == "media_read_failed" and "private path" not in text


@pytest.mark.parametrize("with_speech", [False, True])
async def test_queue_timeout_reports_busy_without_starting_work(monkeypatch, with_speech):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_QUEUE_SECONDS", .02)
    media = engine()
    media.slots = asyncio.Semaphore(1)
    items = [attachment("file")]
    if with_speech:
        items.insert(0, attachment("audio", transcript="hello"))
    async with media.slots, asyncio.timeout(2):
        with pytest.raises(ValueError, match="media_busy"):
            await media.prepare("cat", "", items, check=AsyncMock())
        assert media.slots.locked()
    media.downloader.assert_not_awaited()


@pytest.mark.parametrize("stall_at", [1, 2, 3, 4])
async def test_stalled_access_check_aborts_batch_and_releases_slot(monkeypatch, stall_at):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_RESOLVE_SECONDS", .2)
    media = engine(png())
    media.slots = asyncio.Semaphore(1)
    calls = 0
    async def check():
        nonlocal calls
        calls += 1
        if calls == stall_at:
            await asyncio.Event().wait()
    async with asyncio.timeout(2):
        with pytest.raises(PermissionError, match="media_access_timeout"):
            await media.prepare("cat", "", [attachment("image"), attachment("file")], check=check)
    assert not media.slots.locked() and calls == stall_at
    assert media.describe.await_count == (stall_at == 4)


async def test_preflight_refunds_allow_next_valid_file():
    from utils.platform_media import download_media
    media = engine()
    async def download(url, **kwargs):
        if url.endswith("/valid"):
            return b"hello"
        return await download_media(url, **kwargs)
    media.downloader.side_effect = download
    items = [attachment("file", url="http://127.0.0.1/")] * 2 + [
        attachment("file", name="ok.txt", url="https://cdn.example/valid")]
    text = await media.prepare("cat", "", items, check=AsyncMock())
    assert records(text)[-1]["text"] == "hello"


@pytest.mark.parametrize("cancel", [False, True])
async def test_document_worker_reaped_and_capacity_recovered(monkeypatch, cancel):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_CONCURRENCY", 1)
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_DOCUMENT_SECONDS", 10 if cancel else .5)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    workers = []
    launch = process_creation.popen

    def stalled_worker(argv, **kwargs):
        child = launch([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
        workers.append(child)
        loop.call_soon_threadsafe(started.set)
        return child

    monkeypatch.setattr(process_creation, "popen", stalled_worker)
    media = engine(b"%PDF-" + b" " * 1000000)
    task = asyncio.create_task(media.prepare("cat", "", [attachment("file", name="slow.pdf")], check=AsyncMock()))
    async with asyncio.timeout(5):
        await started.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert records(await task)[0]["reason"] == "media_timeout"
        await asyncio.gather(*media.cpu_jobs, return_exceptions=True)
    assert workers[0].poll() is not None and not media.cpu_jobs
    media.downloader.return_value = png()
    text = await media.prepare("cat", "", [attachment("image")], check=AsyncMock())
    assert records(text)[0]["status"] == "image_description"


@pytest.mark.parametrize("locale", ["ja", "zh-TW", "en"])
async def test_platform_vision_awaits_and_closes_async_client(monkeypatch, locale):
    from types import SimpleNamespace
    from utils import config_manager, platform_vision

    manager = SimpleNamespace(aensure_region_resolved=AsyncMock())
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **kwargs: manager)
    monkeypatch.setattr(platform_vision, "aresolve_image_model", AsyncMock(return_value="choice"))
    async def invoke(choice, call, **kwargs):
        return await call({"model": "vision"})
    monkeypatch.setattr(platform_vision, "run_image_call", invoke)
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.ainvoke.return_value = SimpleNamespace(content="red")
    factory = AsyncMock(return_value=client)
    monkeypatch.setattr(platform_vision, "create_chat_llm_async", factory)
    from utils.language_utils import language_context
    with language_context(locale):
        assert await platform_vision.describe_platform_image({"mime_type": "image/jpeg", "data": "abc"}, "?") == "red"
    prompt = client.ainvoke.await_args.args[0][0].content
    assert f"language code: {locale}" in prompt and "original language" in prompt
    assert "Respond in Chinese" not in prompt
    factory.assert_awaited_once()
    client.__aexit__.assert_awaited_once()


async def test_document_worker_preserves_parser_error_without_disclosing_data():
    text = await engine(b"private").prepare("cat", "", [attachment("file", name="a.pdf")], check=AsyncMock())
    assert records(text)[0]["reason"] == "invalid_pdf" and "private" not in text


@pytest.mark.parametrize("packaging", ["nuitka", "frozen"])
async def test_packaged_document_worker_dispatches_through_launcher(monkeypatch, packaging):
    from utils import platform_document_worker as worker

    if packaging == "nuitka":
        monkeypatch.setattr(worker, "__compiled__", object(), raising=False)
    else:
        monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert worker._worker_command() == [sys.executable, "--neko-platform-document-worker"]

    # Exercise the actual private launcher branch and pipe protocol from source.
    launch = process_creation.popen
    def run_launcher(argv, **kwargs):
        return launch([argv[0], "launcher.py", *argv[1:]], **kwargs)

    monkeypatch.setattr(process_creation, "popen", run_launcher)
    media = engine("中文资料".encode("utf-16"))
    text = await media.prepare("cat", "", [attachment("file", name="note.txt")], check=AsyncMock())
    assert records(text)[0]["text"] == "中文资料"


async def test_untranscribed_speech_precedes_long_document_and_leaves_image_room():
    media = engine()
    blobs = {"doc": b"x" * 8000, "voice": wav(), "image": png()}
    media.downloader.side_effect = lambda url, **kw: blobs[url.rsplit("/", 1)[1]]
    items = [attachment("file", name="long.txt", url="https://cdn.example/doc"),
             attachment("audio", url="https://cdn.example/voice"),
             attachment("image", url="https://cdn.example/image")]
    text = await media.prepare("cat", "", items, check=AsyncMock(), max_chars=1500)
    doc, audio, image = records(text)
    assert audio["status"] == "transcribed" and audio["text"] == "语音内容"
    assert doc["truncated"] and doc["text"] and image["text"] == "一张红色图片"
    assert len(text) <= 1500 and media.downloader.await_args_list[0].args[0].endswith("/voice")


async def test_unreadable_references_do_not_shorten_document(monkeypatch):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_TEXT_CHARS", 1024)
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_MAX_IMAGES", 1)
    media = engine(b"x" * 8000)
    items = [attachment("file", name="long.txt"), attachment("image", url=""),
             attachment("image"), attachment("file", size=limits.PLATFORM_MEDIA_MAX_BYTES + 1)]
    doc, *failed = records(await media.prepare("cat", "", items, check=AsyncMock()))
    assert len(json.dumps(doc["text"])) == 1024
    assert [item["reason"] for item in failed] == ["media_url_missing", "image_count_limit", "media_too_large"]
    media.downloader.assert_awaited_once()


async def test_reference_reservations_use_cumulative_declared_sizes(monkeypatch):
    doc, image = b"x" * 8000, png()
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_BATCH_BYTES", len(doc) + 2 * len(image))
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_TEXT_CHARS", 1024)
    media = engine()
    media.downloader.side_effect = [doc, image, image]
    items = [attachment("file", name="long.txt"), *[attachment("image", size=len(image)) for _ in range(3)]]
    excerpt, first, second, last = records(await media.prepare("cat", "", items, check=AsyncMock()))
    assert len(json.dumps(excerpt["text"])) == 1024 - 2 * 256
    assert first["status"] == second["status"] == "image_description"
    assert last["reason"] == "media_batch_too_large" and media.downloader.await_count == 3


@pytest.mark.parametrize("rejected", [False, True])
async def test_transcript_skips_busy_queue_but_not_access_checks(monkeypatch, rejected):
    monkeypatch.setattr(limits, "PLATFORM_MEDIA_QUEUE_SECONDS", .02)
    media = engine()
    media.slots = asyncio.Semaphore(0)
    items = [attachment("audio", content_type="video/mp4", transcript="hello")]
    assert items[0]["type"] == "audio"
    if rejected:
        items.extend([attachment("video"), attachment("file", url=""),
                      attachment("file", size=limits.PLATFORM_MEDIA_MAX_BYTES + 1)])
    speech, *others = records(await media.prepare("cat", "", items, check=AsyncMock()))
    assert speech["text"] == "hello" and media.slots.locked()
    if rejected:
        assert all(item["status"] == "unavailable" for item in others)
        assert [item["reason"] for item in others] == [
            "video_understanding_unavailable", "media_url_missing", "media_too_large",
        ]
    media.transcribe.assert_not_awaited()
    with pytest.raises(PermissionError):
        await media.prepare("cat", "", items, check=AsyncMock(side_effect=PermissionError))
    media.downloader.assert_not_awaited()


@pytest.mark.parametrize("partial", [False, True])
async def test_failed_connections_refund_but_partial_bodies_spend_allowance(monkeypatch, partial):
    import aiohttp
    from utils.platform_media import download_media

    async def request(session, method, url, **kwargs):
        if url.path != "/valid" and not partial:
            raise aiohttp.ClientConnectorError(MagicMock(), ConnectionRefusedError("private details"))
        response = MagicMock(status=200, headers={}, content_length=None)
        response.__aenter__.return_value = response
        end = b"" if url.path == "/valid" else aiohttp.ClientPayloadError("private details")
        response.content.read = AsyncMock(side_effect=[b"hello", end])
        return response

    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    media = engine()
    media.downloader = AsyncMock(side_effect=download_media)
    items = [attachment("file")] * 2 + [attachment("file", name="ok.txt", url="https://cdn.example/valid")]
    text = await media.prepare("cat", "", items, check=AsyncMock())
    first, second, last = records(text)
    assert first["reason"] == second["reason"] == "media_read_failed" and "private details" not in text
    if partial:
        assert last["reason"] == "media_batch_too_large" and media.downloader.await_count == 2
    else:
        assert last["text"] == "hello" and media.downloader.await_count == 3
