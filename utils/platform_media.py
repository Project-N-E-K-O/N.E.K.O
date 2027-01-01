"""Shared, bounded platform attachment ingestion; no persona or dialogue state."""
from __future__ import annotations

import asyncio
import base64
import io
import ipaddress
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

from yarl import URL

from config import platform_settings as settings
from utils.public_dns import is_public_address, is_public_hostname, public_dns_addresses

_MEDIA_DNS_POOL = ThreadPoolExecutor(
    max_workers=settings.PLATFORM_MEDIA_CONCURRENCY, thread_name_prefix="platform-media-dns",
)
_MEDIA_DNS_SLOTS = threading.BoundedSemaphore(settings.PLATFORM_MEDIA_CONCURRENCY)


class MediaError(ValueError):
    """Stable, non-sensitive failure code for an individual attachment."""


class MediaNotReadError(MediaError):
    """Preflight or headers rejected before reading any response body."""


async def _bounded_getaddrinfo(host: str, port: int, family: int) -> list:
    """Limit outstanding target lookups across event loops, including cancelled downloads."""
    # Wait inside the download deadline, never in the executor's unbounded queue.
    while not _MEDIA_DNS_SLOTS.acquire(blocking=False):
        await asyncio.sleep(0.01)
    try:
        lookup = _MEDIA_DNS_POOL.submit(
            socket.getaddrinfo, host, port, type=socket.SOCK_STREAM, family=family,
        )
    except RuntimeError:  # Executor shutdown.
        _MEDIA_DNS_SLOTS.release()
        raise MediaNotReadError("media_dns_failed") from None
    # Cancelling the asyncio wrapper cannot stop a running native lookup.
    lookup.add_done_callback(lambda _: _MEDIA_DNS_SLOTS.release())
    return await asyncio.wrap_future(lookup)


async def download_media(url: str, *, max_bytes: int | None = None) -> bytes:
    """Fetch public HTTP(S) bytes with DNS pinning and no ambient credentials."""
    import aiohttp

    limit = min(settings.PLATFORM_MEDIA_MAX_BYTES, max_bytes) if max_bytes is not None else settings.PLATFORM_MEDIA_MAX_BYTES
    if limit <= 0:
        raise MediaError("media_batch_too_large")

    class PublicResolver(aiohttp.abc.AbstractResolver):
        async def resolve(self, host, port=0, family=socket.AF_INET):
            try:
                rows = await _bounded_getaddrinfo(host, port, family)
            except (OSError, UnicodeError):
                raise MediaNotReadError("media_dns_failed") from None
            try:
                addresses = [ipaddress.ip_address(row[4][0]) for row in rows]
                # Media does not accept IPv6 transition addresses, even for mapped proxy IPs.
                if any(_blocked_ipv6(ip) for ip in addresses):
                    raise ValueError
                allowed = await public_dns_addresses(host, addresses)
            except ValueError:
                raise MediaNotReadError("unsafe_media_address") from None
            if not allowed:
                raise MediaNotReadError("unsafe_media_address")
            # The connector connects to THESE addresses, never a second DNS lookup.
            return [{"hostname": host, "host": row[4][0], "port": port,
                     "family": row[0], "proto": row[2], "flags": socket.AI_NUMERICHOST}
                    for row, address in zip(rows, addresses) if address in allowed]

        async def close(self):
            pass

    timeout = aiohttp.ClientTimeout(total=settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS)
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    # No shared internal client, cookies, bearer tokens, proxy environment or decompression.
    reading_body = False
    try:
        async with (
            asyncio.timeout(settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS),
            aiohttp.ClientSession(connector=connector, timeout=timeout, trust_env=False,
                                  cookie_jar=aiohttp.DummyCookieJar(), headers={"Accept-Encoding": "identity"},
                                  auto_decompress=False) as client,
        ):
            for _ in range(4):
                target = _validate_url(url)
                async with client.get(target, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        try:
                            url = urljoin(str(target), response.headers.get("Location", ""))
                        except ValueError:
                            raise MediaNotReadError("unsafe_media_url") from None
                        continue
                    if response.status != 200:
                        raise MediaNotReadError("media_http_error")
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise MediaNotReadError("media_encoded_response")
                    if (response.content_length is not None
                            and response.content_length > limit):
                        reason = ("media_too_large" if response.content_length > settings.PLATFORM_MEDIA_MAX_BYTES
                                  else "media_batch_too_large")
                        raise MediaNotReadError(reason)
                    reading_body = True
                    data = bytearray()
                    while True:
                        # At most one overflow-probe byte, not another full chunk.
                        chunk = await response.content.read(min(64 * 1024, limit - len(data) + 1))
                        if not chunk:
                            break
                        if len(data) + len(chunk) > limit:
                            raise MediaError("media_too_large" if limit == settings.PLATFORM_MEDIA_MAX_BYTES
                                             else "media_batch_too_large")
                        data.extend(chunk)
                    if not data:
                        raise MediaError("media_empty")
                    return bytes(data)
    except (aiohttp.ClientError, TimeoutError) as exc:
        if reading_body:
            raise  # Even a failed first read can have consumed part of the allowance.
        reason = "media_timeout" if isinstance(exc, TimeoutError) else "media_read_failed"
        raise MediaNotReadError(reason) from None
    raise MediaNotReadError("media_redirect_limit")


def _blocked_ipv6(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Media also rejects transition and embedded addresses even for public IPv4."""
    return isinstance(ip, ipaddress.IPv6Address) and bool(
        ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local
        or ip in ipaddress.ip_network("64:ff9b::/96")
        or ip in ipaddress.ip_network("64:ff9b:1::/48")
    )


def _validate_url(url: str) -> URL:
    # Validate the exact canonical URL used by aiohttp, including on redirects.
    # IP literals bypass the connector's DNS resolver.
    try:
        if (len(url) > settings.PLATFORM_INPUT_MAX_URL_CHARS
                or any(ord(c) < 33 or ord(c) == 127 for c in url)):
            raise ValueError
        target = URL(url)
        host = target.raw_host
        if (target.scheme not in {"http", "https"} or not host or "%" in host
                or target.raw_user is not None or target.raw_password is not None
                or target.port not in {80, 443}):
            raise ValueError
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            # Reject legacy numeric spellings before the connector's IP fast path.
            if not is_public_hostname(host):
                raise ValueError from None
        else:
            if _blocked_ipv6(ip) or not is_public_address(ip):
                raise ValueError
        return target
    except (ValueError, TypeError):
        raise MediaNotReadError("unsafe_media_url") from None


def prepare_image(data: bytes) -> dict:
    """Decode pixels, bound dimensions and strip metadata before model delivery."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as image:
        if image.format not in {"JPEG", "MPO", "PNG", "WEBP", "GIF", "BMP"}:
            raise MediaError("image_format_unsupported")
        if image.width * image.height > settings.PLATFORM_MEDIA_IMAGE_PIXELS:
            raise MediaError("image_too_many_pixels")
        animated = image.format != "MPO" and bool(getattr(image, "is_animated", False))
        image.seek(0)
        target = (settings.PLATFORM_MEDIA_IMAGE_EDGE, settings.PLATFORM_MEDIA_IMAGE_EDGE)
        if image.format == "JPEG":
            # Downsample in the decoder only after checking the original dimensions.
            image.draft("RGB", target)
        image = ImageOps.exif_transpose(image)
        if image.mode.startswith("I;16"):
            import numpy as np

            # PNG tRNS keys refer to original samples, not their quantized 8-bit values.
            pixels = np.asarray(image)
            key = image.info.get("transparency")
            gray = (pixels // 257).astype(np.uint8)
            if key is not None:
                gray[pixels == key] = 255
            image = Image.fromarray(gray)
        if "A" in image.getbands() or "transparency" in image.info:
            rgba = image.convert("RGBA")
            image = Image.new("RGB", rgba.size, "white")
            image.paste(rgba, mask=rgba.getchannel("A"))
        else:
            image = image.convert("RGB")
        image.info.clear()  # Do not forward JPEG comments, EXIF or other metadata.
        image.thumbnail(target)
        for quality in (85, 65, 45):
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=quality)
            if buffer.tell() <= settings.PLATFORM_MEDIA_IMAGE_BYTES:
                return {"data": base64.b64encode(buffer.getvalue()).decode("ascii"),
                        "mime_type": "image/jpeg", "first_frame_only": animated}
    raise MediaError("image_too_large")


def _check_wav_length(data: bytes) -> None:
    """Reject a short RIFF data chunk only when its byte count is known."""
    if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
        return
    offset = 12
    while offset + 8 <= len(data):
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        if data[offset:offset + 4] == b"data":
            # Streaming encoders use zero or placeholders near or above 2 GiB (e.g. SoX's 0x7FFFF000).
            if len(data) - offset - 8 < size < 0x7FFF0000:
                raise MediaError("audio_truncated")
            return
        offset += 8 + size + (size & 1)  # RIFF chunks are word-aligned.


def decode_audio(data: bytes) -> bytes:
    """Decode an in-memory recording to the standalone ASR's mono PCM16 format."""
    import av

    # Never open a filename or let a playlist/container initiate nested I/O.
    allowed = {"wav", "mp3", "ogg", "flac", "aac", "amr", "mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm"}
    output_rate = 16000
    limit = settings.PLATFORM_MEDIA_AUDIO_SECONDS * output_rate * 2
    deadline = time.monotonic() + settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS
    result = bytearray()
    if data.startswith((b"#!SILK", b"\x02#!SILK")):
        raise MediaError("audio_silk_unsupported")
    _check_wav_length(data)
    # Block nested file/protocol opens even if a demuxer probes a playlist.
    def reject_external_io(*args, **kwargs):
        raise MediaError("audio_external_io_forbidden")

    with av.open(io.BytesIO(data), io_open=reject_external_io,
                 options={"protocol_whitelist": "", "max_alloc": "16777216"}) as container:
        if not set(container.format.name.split(",")).intersection(allowed):
            raise MediaError("audio_format_unsupported")
        if not container.streams.audio:
            raise MediaError("audio_stream_missing")
        # Raw AAC, AMR and VBR MP3 can report bitrate-based estimates. Enforce the decoded PCM cap below.
        if (container.format.name not in {"aac", "amr", "mp3"} and container.duration
                and container.duration / av.time_base > settings.PLATFORM_MEDIA_AUDIO_SECONDS):
            raise MediaError("audio_too_long")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=output_rate)

        def append(frames):
            for frame in frames:
                pcm = frame.to_ndarray().tobytes()
                if len(result) + len(pcm) > limit:
                    raise MediaError("audio_too_long")
                result.extend(pcm)

        for frame in container.decode(audio=0):
            if time.monotonic() > deadline:
                raise MediaError("audio_decode_timeout")
            # Container duration is untrusted. Bound expansion before the native allocation.
            remaining_samples = (limit - len(result)) // 2
            if frame.sample_rate <= 0 or frame.samples * output_rate > remaining_samples * frame.sample_rate:
                raise MediaError("audio_too_long")
            append(resampler.resample(frame))
        append(resampler.resample(None))
    if not result:
        raise MediaError("audio_empty")
    return bytes(result)


def read_document(name: str, mime: str, data: bytes) -> dict:
    """Reuse the desktop Office/PDF parser, with a bounded plain-text fallback."""
    from utils.document_parser import DocumentLimits, DocumentParseError, decode_document_text, parse_document

    # Use desktop format detection first: a misleading text/plain MIME must
    # not bypass supported binary formats or their validation/policy errors.
    try:
        return parse_document(name, mime, data, limits=DocumentLimits(
            max_document_bytes=settings.PLATFORM_MEDIA_MAX_BYTES,
            max_extracted_chars=settings.PLATFORM_MEDIA_TEXT_CHARS,
        ))
    except DocumentParseError as exc:
        if exc.code != "unsupported_document":
            raise MediaError(exc.code) from None
    extension = name.lower().rsplit(".", 1)[-1]
    plain_text = mime.split(";", 1)[0].strip().lower() == "text/plain"
    if extension in {"txt", "md", "csv", "json", "log"} or plain_text:
        try:
            text = decode_document_text(data)
        except DocumentParseError:
            raise MediaError("document_binary_text") from None
        return {"content": text[:settings.PLATFORM_MEDIA_TEXT_CHARS],
                "truncated": len(text) > settings.PLATFORM_MEDIA_TEXT_CHARS}
    raise MediaError("unsupported_document")
