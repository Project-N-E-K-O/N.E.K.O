"""Temporary, capability-addressed clips. Independent of the image budget."""
import asyncio
import tempfile
from typing import BinaryIO
import secrets
import threading
import time

from plugin.core.media_limits import VIDEOS
from plugin.sdk.shared.core.media import MAX_VIDEO_BYTES, VIDEO_CHUNK

_clips: dict[str, tuple[float, str, BinaryIO]] = {}
_lock = threading.Lock()

_CACHE_BYTES = 2 * 1024**3
_TTL = 3600


def _validate(data: BinaryIO) -> None:
    data.seek(0)
    if data.read(8)[4:8] != b"ftyp":
        raise ValueError("expected MP4")
    data.seek(0)
    import av

    with av.open(data, format="mov", options={
        "enable_drefs": "0", "use_absolute_path": "0", "protocol_whitelist": "pipe",
    }) as clip:
        if len(clip.streams.video) != 1 or len(clip.streams.audio) > 1 or (
            len(clip.streams) != 1 + len(clip.streams.audio)
        ):
            raise ValueError("expected one video and optional AAC audio")
        video = clip.streams.video[0]
        if (
            video.codec_context.name not in {"h264", "vp9"}
            or any(track.codec_context.name != "aac" for track in clip.streams.audio)
            or not 0 < video.width * video.height <= 1920 * 1080
            or max(video.width, video.height) > 1920
            or not 0 < (clip.duration or 0) <= 900 * av.time_base
            or not 0 < (video.average_rate or 0) <= 60
        ):
            raise ValueError("unsupported MP4 codec, resolution, duration or frame rate")


def _expire(token: str) -> None:
    with _lock:
        record = _clips.pop(token, None)
        if record:
            record[2].close()


def _publish(owner: str, data: BinaryIO) -> str:
    token = secrets.token_hex(32)
    with _lock:
        owned = [key for key, (_, name, _) in _clips.items() if name == owner]
        if len(owned) >= 4:
            _clips.pop(owned[0])[2].close()
        size = data.seek(0, 2)
        while _clips and (len(_clips) >= 8 or
                          size + sum(f.seek(0, 2) for _, _, f in _clips.values()) > _CACHE_BYTES):
            _clips.pop(next(iter(_clips)))[2].close()
        _clips[token] = time.monotonic() + _TTL, owner, data
    asyncio.get_running_loop().call_later(_TTL, _expire, token)
    return token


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
                chunk = packet[24:]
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
                    current = key, size
                    deadline = time.monotonic() + 120
                if not pending or current != (key, size) or pending.tell() != offset:
                    continue
                await asyncio.to_thread(pending.write, chunk)
                if pending.tell() < size:
                    reply = b"next"
                    continue
                await asyncio.to_thread(_validate, pending)
                reply = _publish(owner, pending).encode()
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
