"""Real media decoding/extraction; fake network and ASR provider only."""
import asyncio
import base64
import io
import socket
import threading
import wave
import zipfile
from unittest.mock import AsyncMock, MagicMock

import pytest
from PIL import Image

from config import platform_settings as settings
from utils import platform_media as media, public_dns

pytestmark = pytest.mark.unit


def png():
    out = io.BytesIO()
    Image.new("RGB", (48, 32), "red").save(out, format="PNG")
    return out.getvalue()


def wav(seconds=1, rate=16000):
    out = io.BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(b"\x01\x00" * (rate * seconds))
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


def test_phone_jpeg_is_resized_before_delivery():
    buf = io.BytesIO()
    with Image.new("RGB", (5712, 4284), "red") as photo:
        photo.save(buf, format="JPEG")
    result = media.prepare_image(buf.getvalue())
    with Image.open(io.BytesIO(base64.b64decode(result["data"]))) as resized:
        assert resized.size == (1536, 1152)


def test_real_audio_decode_pcm_and_duration_limit(monkeypatch):
    assert media.decode_audio(wav()) == b"\x01\x00" * 16000
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_AUDIO_SECONDS", 1)
    with pytest.raises(media.MediaError, match="audio_too_long"):
        media.decode_audio(wav(2))


@pytest.mark.parametrize("rate", [8000, 44100, 48000])
def test_resampling_accepts_full_duration_at_limit(monkeypatch, rate):
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_AUDIO_SECONDS", 2)
    assert len(media.decode_audio(wav(2, rate))) == 2 * 16000 * 2


@pytest.mark.parametrize("rate,samples", [(1, 3000), (0, 1), (16000, 32000)])
def test_frame_beyond_remaining_budget_never_reaches_resampler(monkeypatch, rate, samples):
    import av

    monkeypatch.setattr(settings, "PLATFORM_MEDIA_AUDIO_SECONDS", 2)
    container = MagicMock(duration=av.time_base)  # Header claims just one second.
    container.format.name = "matroska,webm"
    container.__enter__.return_value = container
    first = MagicMock(sample_rate=16000, samples=16000)
    first.to_ndarray.return_value.tobytes.return_value = bytes(32000)
    container.decode.return_value = [first, MagicMock(sample_rate=rate, samples=samples)]
    monkeypatch.setattr(av, "open", MagicMock(return_value=container))
    resampler = MagicMock()
    resampler.resample.return_value = [first]
    monkeypatch.setattr(av, "AudioResampler", MagicMock(return_value=resampler))
    with pytest.raises(media.MediaError, match="audio_too_long"):
        media.decode_audio(b"mock recording")
    resampler.resample.assert_called_once_with(first)


def test_truncated_large_wav_is_rejected():
    data = bytearray(wav(6))
    data[4:8] = (11_520_036).to_bytes(4, "little")
    data[40:44] = (11_520_000).to_bytes(4, "little")
    with pytest.raises(media.MediaError, match="audio_truncated"):
        media.decode_audio(bytes(data))


@pytest.mark.parametrize("length", [
    0, 0x7FFF0000, 0x7FFFEFDC, 0x7FFFF000, 0x7FFFFFDB, 0x7FFFFFFF,
    0x80000000, 0xFFFFF000, 0xFFFFFFDB, 0xFFFFFFFF,
])
def test_streaming_wav_unknown_length_still_decodes(length):
    data = bytearray(wav())
    data[40:44] = length.to_bytes(4, "little")
    assert media.decode_audio(bytes(data)) == b"\x01\x00" * 16000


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
    "http://example.com/a\nsecret", "http://１６９.２５４.１６９.２５４/latest", "http://１２７.0.0.1/",
    "http://198.18.0.12/", "http://127。0。0。1/", "http://①②⑦.0.0.1/"])
async def test_download_refuses_local_and_credential_urls(url, monkeypatch):
    import aiohttp
    request = AsyncMock(side_effect=AssertionError("unexpected request"))
    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    with pytest.raises(media.MediaNotReadError):
        await media.download_media(url)
    request.assert_not_awaited()


@pytest.mark.parametrize("host", ["127.1", "2130706433", "0177.0.0.1", "017700000001", "127.0.0.1.",
                                  "0x7f000001", "0x7f.1", "１２７.１"])
async def test_numeric_host_rejected_before_connector(monkeypatch, host):
    import aiohttp

    lookup = MagicMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))])
    connect = AsyncMock(side_effect=AssertionError("unexpected connection"))
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(aiohttp.TCPConnector, "_wrap_create_connection", connect)
    with pytest.raises(media.MediaNotReadError, match="^unsafe_media_url$"):
        await media.download_media(f"http://{host}/")
    lookup.assert_not_called()
    connect.assert_not_awaited()


async def test_invalid_dns_label_is_rejected_before_reading_body(monkeypatch):
    lookup = MagicMock(side_effect=UnicodeError("invalid label"))
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    with pytest.raises(media.MediaNotReadError, match="media_dns_failed"):
        await media.download_media("https://a..example/file")
    lookup.assert_called_once()


async def test_dns_private_resolution_never_connects(monkeypatch):
    lookup = MagicMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))])
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    import aiohttp
    connect = AsyncMock(side_effect=AssertionError("private address reached connection phase"))
    monkeypatch.setattr(aiohttp.TCPConnector, "_wrap_create_connection", connect)
    with pytest.raises(media.MediaNotReadError, match="^unsafe_media_address$"):
        await media.download_media("http://cdn.example/image")
    lookup.assert_called_once()
    connect.assert_not_awaited()


@pytest.mark.parametrize("case", ["ok", "redirect_private", "redirect_numeric", "declared_large",
                                  "declared_batch_large", "stream_large", "encoded", "http404"])
@pytest.mark.parametrize("limit", [2, 8])
async def test_pinned_public_download_and_limits(monkeypatch, case, limit):
    import aiohttp
    lookup = MagicMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    seen = []

    class Response:
        status = 302 if case.startswith("redirect_") else 404 if case == "http404" else 200
        headers = ({"Location": "http://１２７.0.0.1/secret"} if case == "redirect_private"
                   else {"Location": "http://127.1/secret"} if case == "redirect_numeric"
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
            assert kwargs["headers"]["Accept-Encoding"] == "identity"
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
        before_body = case.startswith("redirect_") or case in {"http404", "declared_large", "declared_batch_large", "encoded"}
        assert isinstance(exc.value, media.MediaNotReadError) is before_body
        if case.startswith("redirect_"):
            assert str(exc.value) == "unsafe_media_url"
        if case == "declared_large" or (case == "stream_large" and limit == 8):
            assert str(exc.value) == "media_too_large"
        elif case in {"ok", "declared_batch_large", "stream_large"}:
            assert str(exc.value) == "media_batch_too_large"
    assert len(seen) == 1  # No private redirect request, no second DNS lookup.
    lookup.assert_called_once()


def _converted(image, fmt, **kwargs):
    out = io.BytesIO()
    image.save(out, format=fmt, **kwargs)
    result = media.prepare_image(out.getvalue())
    assert not result["first_frame_only"]
    return Image.open(io.BytesIO(base64.b64decode(result["data"])))


def test_image_strips_jpeg_comment():
    with _converted(Image.new("RGB", (16, 16)), "JPEG", comment=b"private metadata") as result:
        assert "comment" not in result.info


def test_image_uses_primary_mpo_photo():
    photo = Image.new("RGB", (16, 16), "red")
    with _converted(photo, "MPO", save_all=True, append_images=[Image.new("RGB", (16, 16))]) as result:
        assert result.getpixel((0, 0))[0] > 240


def test_transparent_png_keeps_black_ink_on_white():
    image = Image.new("RGBA", (32, 16), (0, 0, 0, 0))
    image.paste((0, 0, 0, 255), (0, 0, 16, 16))
    with _converted(image, "PNG") as result:
        assert max(result.getpixel((4, 4))) < 10
        assert min(result.getpixel((24, 4))) > 245


def test_grayscale_png_preserves_midtones():
    with _converted(Image.new("I;16", (8, 8), 32768), "PNG") as result:
        assert 125 <= result.getpixel((0, 0))[0] <= 130


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16", "gbk", "gb18030"])
def test_platform_document_text_encodings(encoding):
    result = media.read_document("表格.csv", "", "姓名,数量\r\n小明,3".encode(encoding))
    assert result["content"] == "姓名,数量\n小明,3"


@pytest.mark.parametrize("data", [b"a\x00b", b"\x01\x02", "坏\ufffd文本".encode()])
def test_platform_document_rejects_binary_and_replacement_text(data):
    with pytest.raises(media.MediaError):
        media.read_document("note.txt", "text/plain", data)


@pytest.mark.parametrize("fmt", ["aac", "mp3", "amr"])
def test_estimated_duration_uses_pcm_limit(monkeypatch, fmt):
    from types import SimpleNamespace
    import av

    # Feed real frames with the inaccurate duration metadata of a raw stream.
    original = av.open
    def estimated(*args, **kwargs):
        container = original(*args, **kwargs)
        wrapped = MagicMock(wraps=container)
        wrapped.__enter__.return_value = wrapped
        wrapped.__exit__.side_effect = container.__exit__
        wrapped.format = SimpleNamespace(name=fmt)
        wrapped.duration = 1380 * av.time_base
        return wrapped

    monkeypatch.setattr(av, "open", estimated)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_AUDIO_SECONDS", 1)
    assert len(media.decode_audio(wav())) == 32000
    with pytest.raises(media.MediaError, match="audio_too_long"):
        media.decode_audio(wav(2))


def test_grayscale_png_compares_transparency_at_original_depth():
    row = b"\x00\x00" * 16 + b"\x00\x80" * 16 + b"\x01\x80" * 16
    image = Image.frombytes("I;16", (48, 16), row * 16)
    with _converted(image, "PNG", transparency=32768) as result:
        assert max(result.getpixel((4, 4))) < 10
        assert min(result.getpixel((24, 4))) > 245
        assert 125 <= result.getpixel((40, 4))[0] <= 130


@pytest.mark.parametrize("probe,extra,allowed", [
    ("198.19.1.1", None, True), ("198.19.1.1", "fc00::42", True),
    ("93.184.216.34", None, False), ("198.19.1.1", "10.0.0.1", False),
    ("198.19.1.1", "::ffff:127.0.0.1", False),
])
async def test_fake_ip_requires_independent_dns_and_pins_only_ipv4(monkeypatch, probe, extra, allowed):
    import aiohttp

    # The web tool's force-enable flag must not bypass media verification.
    monkeypatch.setenv("NEKO_WEB_FETCH_ALLOW_FAKE_IP", "1")
    seen = []
    def lookup(host, port, **kwargs):
        seen.append(host)
        if host == "example.com":
            addresses = ["198.18.0.12"] + ([extra] if extra else [])
        else:
            assert host == "example.org."
            addresses = [probe]
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
                for ip in addresses]

    async def request(session, method, url, **kwargs):
        rows = await session.connector._resolver.resolve(url.raw_host, 443)
        assert [row["host"] for row in rows] == ["198.18.0.12"]
        response = MagicMock(status=200, headers={}, content_length=2)
        response.__aenter__.return_value = response
        response.content.read = AsyncMock(side_effect=[b"ok", b""])
        return response

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    if allowed:
        assert await media.download_media("https://example.com/image") == b"ok"
        assert seen == ["example.com", "example.org."]
    else:
        with pytest.raises(media.MediaNotReadError, match="unsafe_media_address"):
            await media.download_media("https://example.com/image")


async def test_shared_probe_survives_waiter_cancellation_and_timeout(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    calls = []

    def lookup(host, port, **kwargs):
        calls.append(host)
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.42", port))]

    def probe():
        return public_dns._is_fake_ip_dns_active("example.com", allow_web_override=False)

    monkeypatch.delenv("NEKO_WEB_FETCH_ALLOW_FAKE_IP", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    first = asyncio.create_task(probe())
    try:
        await asyncio.wait_for(started.wait(), 2)
        other = asyncio.create_task(probe())
        await asyncio.sleep(0)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        monkeypatch.setattr(public_dns, "_FAKE_IP_PROBE_TIMEOUT_SECONDS", .05)
        assert not await probe()
    finally:
        release.set()
    assert await other
    assert calls == ["example.org."]
    # A completed answer must not become a persistent authorization cache.
    assert await probe()
    assert calls == ["example.org.", "example.org."]


async def test_fake_ip_probe_capacity_tracks_native_lookup(monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Queue()
    release = threading.Event()

    def stall(host, port, *args, **kwargs):
        loop.call_soon_threadsafe(started.put_nowait, host)
        assert release.wait(5)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.12", port))]

    def probe(target="example.com"):
        return public_dns._is_fake_ip_dns_active(target, allow_web_override=False)

    monkeypatch.delenv("NEKO_WEB_FETCH_ALLOW_FAKE_IP", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", stall)
    executor = MagicMock(wraps=loop.run_in_executor)
    monkeypatch.setattr(loop, "run_in_executor", executor)
    try:
        task = asyncio.create_task(probe())
        assert await asyncio.wait_for(started.get(), 2) == "example.org."
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(public_dns, "_FAKE_IP_PROBE_TIMEOUT_SECONDS", .1)
        # Occupy the other slot with a distinct independent probe.
        assert not await probe("example.org")
        assert await asyncio.wait_for(started.get(), 2) == "example.com."
        executor.assert_not_called()
        # Both native queries are still running. Do not even queue a third.
        pool = public_dns._PROBE_POOL
        submit = MagicMock(wraps=pool.submit)
        monkeypatch.setattr(pool, "submit", submit)
        assert not await probe()
        submit.assert_not_called()
    finally:
        release.set()
    async with asyncio.timeout(2):
        while not await probe():
            await asyncio.sleep(.01)


async def test_media_dns_capacity_survives_cancellation_and_timeout(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    loop = asyncio.get_running_loop()
    started = asyncio.Queue()
    release = threading.Event()
    submitted = []
    submit = ThreadPoolExecutor.submit

    def track(pool, fn, *args, **kwargs):
        submitted.append(pool)
        return submit(pool, fn, *args, **kwargs)

    def stall(host, port, *args, **kwargs):
        loop.call_soon_threadsafe(started.put_nowait, host)
        assert release.wait(5)
        raise socket.gaierror("offline")

    monkeypatch.setattr(socket, "getaddrinfo", stall)
    monkeypatch.setattr(ThreadPoolExecutor, "submit", track)
    try:
        first = asyncio.create_task(media.download_media("https://one.example/a"))
        assert await asyncio.wait_for(started.get(), 2) == "one.example"
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        monkeypatch.setattr(settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", .15)
        with pytest.raises(media.MediaNotReadError, match="media_timeout"):
            await media.download_media("https://two.example/b")
        assert await asyncio.wait_for(started.get(), 2) == "two.example"
        # Both native lookups are still running. A third must not even be queued.
        with pytest.raises(media.MediaNotReadError, match="media_timeout"):
            await media.download_media("https://three.example/c")
        assert len(submitted) == settings.PLATFORM_MEDIA_CONCURRENCY
        assert all(pool is media._MEDIA_DNS_POOL for pool in submitted)
    finally:
        release.set()
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", 2)
    with pytest.raises(media.MediaNotReadError, match="media_dns_failed"):
        await media.download_media("https://recovered.example/d")
    assert await asyncio.wait_for(started.get(), 2) == "recovered.example"


@pytest.mark.parametrize("in_body", [False, True])
async def test_download_timeout_refunds_only_before_body(monkeypatch, in_body):
    import aiohttp

    async def stall(*args, **kwargs):
        await asyncio.Event().wait()

    response = MagicMock(status=200, headers={}, content_length=None)
    response.__aenter__.return_value = response
    response.content.read = AsyncMock(side_effect=stall)
    request = AsyncMock(return_value=response, side_effect=None if in_body else stall)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", request)
    monkeypatch.setattr(settings, "PLATFORM_MEDIA_DOWNLOAD_SECONDS", .05)
    with pytest.raises((TimeoutError, media.MediaNotReadError)) as caught:
        await media.download_media("https://cdn.example/item")
    assert isinstance(caught.value, media.MediaNotReadError) is not in_body
    assert response.content.read.await_count == int(in_body)
