"""Temporary, capability-addressed clips. Independent of the image budget."""
import asyncio
import tempfile
from typing import BinaryIO
import secrets
import threading
import time

from plugin.core.media_limits import VIDEOS
from plugin.sdk.shared.core.media import MAX_VIDEO_BYTES, VIDEO_CHUNK, VIDEO_TYPES

_clips: dict[str, tuple[float, str, BinaryIO, str]] = {}
_lock = threading.Lock()

_CACHE_BYTES = 2 * 1024**3
_TTL = 3600


def _is_webm(head: bytes) -> bool:
    """Read the bounded EBML header only; Matroska shares the same demuxer."""
    if not head.startswith(b"\x1a\x45\xdf\xa3"):
        return False
    pos = 4

    def vint(identifier=False):
        nonlocal pos
        width = 9 - head[pos].bit_length()
        if width > (4 if identifier else 8) or pos + width > len(head):
            raise ValueError
        pos += width
        value = int.from_bytes(head[pos - width:pos])
        return value if identifier else value & ((1 << (7 * width)) - 1)

    try:
        length = vint()
        end = pos + length
        if end > len(head):
            return False
        found = False
        while pos < end:
            tag = vint(identifier=True)
            length = vint()
            if tag == 0x4282:
                if found or head[pos:pos + length] != b"webm":
                    return False
                found = True
            pos += length
        return found and pos == end
    except (ValueError, IndexError):
        return False


def _validate(data: BinaryIO, mime: str = "video/mp4") -> None:
    import av

    data.seek(0)
    head = data.read(4096)
    if mime == "video/mp4":
        if head[4:8] != b"ftyp" or head[8:12] == b"qt  ":
            raise ValueError("expected MP4")
        demuxer = "mov"
        video_codecs = {"h264", "hevc", "av1", "vp9"}
        audio_codecs = {"aac", "opus"}
    elif mime == "video/webm":
        if not _is_webm(head):
            raise ValueError("expected WebM")
        demuxer = "matroska"
        video_codecs = {"vp8", "vp9", "av1"}
        audio_codecs = {"opus", "vorbis"}
    else:
        raise ValueError("unsupported container")
    data.seek(0)
    with av.open(data, format=demuxer, options={
        "enable_drefs": "0", "use_absolute_path": "0", "protocol_whitelist": "pipe",
    }) as clip:
        if len(clip.streams.video) != 1 or len(clip.streams.audio) > 1 or (
            len(clip.streams) != 1 + len(clip.streams.audio)
        ):
            raise ValueError("expected one video and optional audio")
        video = clip.streams.video[0]
        if (
            video.codec_context.codec.canonical_name not in video_codecs
            or any(track.codec_context.codec.canonical_name not in audio_codecs for track in clip.streams.audio)
            or not 0 < video.width * video.height <= 1920 * 1080
            or max(video.width, video.height) > 1920
            or not 0 < (clip.duration or 0) <= 900 * av.time_base
            or not 0 < (video.average_rate or 0) <= 60
        ):
            raise ValueError("unsupported video codec, resolution, duration or frame rate")


def _expire(token: str) -> None:
    with _lock:
        record = _clips.pop(token, None)
        if record:
            record[2].close()


def _publish(owner: str, data: BinaryIO, mime: str = "video/mp4") -> str:
    token = secrets.token_hex(32)
    with _lock:
        owned = [key for key, (_, name, _, _) in _clips.items() if name == owner]
        if len(owned) >= 4:
            _clips.pop(owned[0])[2].close()
        size = data.seek(0, 2)
        while _clips and (len(_clips) >= 8 or
                          size + sum(f.seek(0, 2) for _, _, f, _ in _clips.values()) > _CACHE_BYTES):
            _clips.pop(next(iter(_clips)))[2].close()
        _clips[token] = time.monotonic() + _TTL, owner, data, mime
    asyncio.get_running_loop().call_later(_TTL, _expire, token)
    return token


def video_mime(token: str) -> str | None:
    with _lock:
        item = _clips.get(token)
        return item[3] if item and item[0] > time.monotonic() else None


def video_size(token: str, owner: str | None = None) -> int | None:
    with _lock:
        item = _clips.get(token)
        if not item or item[0] <= time.monotonic() or (owner is not None and item[1] != owner):
            return None
        return item[2].seek(0, 2)


def read_chunk(token: str, offset: int, count: int) -> bytes:
    with _lock:
        item = _clips.get(token)
        if not item or item[0] <= time.monotonic():
            return b""
        item[2].seek(offset)
        return item[2].read(min(count, VIDEO_CHUNK))


async def receive_videos(socket, secret: str, owner: str) -> None:
    prefix = secret.encode() + b":"
    current = None
    pending = None
    deadline = 0.0
    try:
        while True:
            if pending and time.monotonic() >= deadline:
                pending.close()
                pending = None
                VIDEOS.release(owner)
            if not await socket.poll(1000):
                continue
            frame = await socket.recv()
            reply = b"error"
            try:
                if not secrets.compare_digest(frame[:len(prefix)], prefix):
                    continue
                packet = memoryview(frame)[len(prefix):]
                key = bytes(packet[:16])
                offset = int.from_bytes(packet[16:20])
                size = int.from_bytes(packet[20:24])
                if len(packet) < 26 or packet[24] >= len(VIDEO_TYPES):
                    continue
                mime = VIDEO_TYPES[packet[24]]
                chunk = packet[25:]
                if not 0 <= offset < size <= MAX_VIDEO_BYTES or len(chunk) != min(VIDEO_CHUNK, size - offset):
                    continue
                if pending is None and offset == 0:
                    try:
                        await VIDEOS.acquire(owner)
                    except (RuntimeError, TimeoutError) as exc:
                        reply = b"error:" + (str(exc) or "media queue timeout").encode()
                        continue
                    try:
                        pending = tempfile.TemporaryFile()
                    except BaseException:
                        VIDEOS.release(owner)
                        raise
                    current = key, size, mime
                    deadline = time.monotonic() + 120
                if not pending or current != (key, size, mime) or pending.tell() != offset:
                    continue
                await asyncio.to_thread(pending.write, chunk)
                if pending.tell() < size:
                    reply = b"next"
                    continue
                await asyncio.to_thread(_validate, pending, mime)
                reply = _publish(owner, pending, mime).encode()
                pending = None
                VIDEOS.release(owner)
            except Exception:
                if pending:
                    pending.close()
                    pending = None
                    VIDEOS.release(owner)
            finally:
                await socket.send(reply)
    finally:
        if pending:
            pending.close()
            VIDEOS.release(owner)
