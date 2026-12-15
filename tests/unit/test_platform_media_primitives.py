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

from config import platform_settings as settings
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
