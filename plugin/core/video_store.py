"""Temporary, capability-addressed clips. Independent of the image budget."""
import asyncio
from dataclasses import dataclass, field
import os
import tempfile
from typing import BinaryIO
import secrets
import threading
import time

import zmq

from plugin.core.media_io import _run_file_operation
from plugin.core.media_limits import VIDEOS
from plugin.sdk.shared.core.media import MAX_VIDEO_BYTES, VIDEO_CHUNK, VIDEO_INPUTS, VIDEO_TYPES


@dataclass
class _Clip:
    expires: float
    owner: str
    data: BinaryIO
    mime: str
    size: int
    lock: threading.Lock = field(default_factory=threading.Lock)

    def close(self) -> None:
        with self.lock:
            _close_temp(self.data)


_clips: dict[str, _Clip] = {}
_pending_confirmations: dict[bytes, tuple[str, str, BinaryIO, str]] = {}
_lock = threading.Lock()
_open_files: set[BinaryIO] = set()
_open_files_lock = threading.Lock()

# Bounds published clips. Retired files still occupy disk until their workers close them.
_CACHE_BYTES = 2 * 1024**3
_TTL = 3600


def _has_doctype(head: bytes, expected: bytes) -> bool:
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
                if found or head[pos:pos + length] != expected:
                    return False
                found = True
            pos += length
        return found and pos == end
    except (ValueError, IndexError):
        return False


def _validate(
    data: BinaryIO, mime: str = "video/mp4", output: BinaryIO | None = None, *, source_rate: float = 0
) -> str:
    import av

    data.seek(0)
    head = data.read(4096)
    if mime in ("video/mp4", "video/quicktime", "video/x-m4v", "video/3gpp", "video/3gpp2"):
        brand = head[8:12]
        if head[4:8] != b"ftyp" or (brand == b"qt  ") != (mime == "video/quicktime"):
            raise ValueError("expected MP4")
        if mime in ("video/3gpp", "video/3gpp2") and not brand.startswith(
            b"3gp" if mime == "video/3gpp" else b"3g2"
        ):
            raise ValueError("unexpected mobile video brand")
        demuxer = "mov"
        video_codecs = {"h264", "hevc", "av1", "vp9"}
        audio_codecs = {"aac", "opus"}
    elif mime in ("video/webm", "video/x-matroska"):
        if not _has_doctype(head, b"webm" if mime == "video/webm" else b"matroska"):
            raise ValueError("expected WebM or Matroska")
        demuxer = "matroska"
        video_codecs = {"vp8", "vp9", "av1"}
        audio_codecs = {"opus", "vorbis"}
        if mime == "video/x-matroska":
            video_codecs.update(("h264", "hevc"))
            audio_codecs.add("aac")
    else:
        raise ValueError("unsupported container")
    data.seek(0)
    with av.open(data, format=demuxer, options={
        "enable_drefs": "0", "use_absolute_path": "0", "protocol_whitelist": "pipe",
    }) as clip:
        if len(clip.streams.video) != 1 or len(clip.streams.audio) > 1 or (
            any(s.type not in ("video", "audio", "data") for s in clip.streams)
        ):
            raise ValueError("expected one video and optional audio")
        video = clip.streams.video[0]
        if (
            video.codec_context.codec.canonical_name not in video_codecs
            or any(track.codec_context.codec.canonical_name not in audio_codecs for track in clip.streams.audio)
            or not 0 < video.width * video.height <= 1920 * 1080
            or max(video.width, video.height) > 1920
            or not 0 < (clip.duration or 0) <= 900 * av.time_base
            # Use average fps; container duration rounding can report a 60 fps source slightly high.
            or not 0 < (source_rate or video.average_rate or 0) <= 60.5
        ):
            raise ValueError("unsupported video codec, resolution, duration or frame rate")
        if mime in VIDEO_TYPES:
            return mime
        if output is None:
            raise ValueError("conversion output required")
        codec = video.codec_context.codec.canonical_name
        audio = next((s.codec_context.codec.canonical_name for s in clip.streams.audio), None)
        webm = codec in ("vp8", "vp9", "av1") and audio in (None, "opus", "vorbis")
        if not webm and (codec == "vp8" or audio == "vorbis"):
            raise ValueError("incompatible tracks")
        target = "webm" if webm else "mp4"
        with av.open(output, "w", format=target) as dest:
            tracks = [video, *clip.streams.audio]
            streams = {s.index: dest.add_stream_from_template(s, opaque=True) for s in tracks}
            if codec == "hevc" and target == "mp4":
                streams[video.index].codec_context.codec_tag = "hvc1"
            for packet in clip.demux(tracks):
                if not packet.size:
                    continue
                if output.tell() + packet.size > MAX_VIDEO_BYTES:
                    raise ValueError("converted video too large")
                packet.stream = streams[packet.stream.index]
                dest.mux(packet)
        if output.seek(0, 2) > MAX_VIDEO_BYTES:
            raise ValueError("converted video too large")
        return _validate(output, "video/" + target, source_rate=float(video.average_rate))


def _schedule_close(clip: _Clip) -> None:
    loop = asyncio.get_running_loop()
    try:
        loop.run_in_executor(None, clip.close)
    except RuntimeError:
        # A transient executor failure must not abort publication or block the loop.
        loop.call_later(1, _schedule_close, clip)


def _expire(token: str) -> None:
    with _lock:
        record = _clips.pop(token, None)
    if record:
        _schedule_close(record)


def _publish(owner: str, data: BinaryIO, mime: str = "video/mp4", *, token: str | None = None) -> str:
    token = token or secrets.token_hex(32)
    size = data.seek(0, 2)
    evicted = []
    with _lock:
        owned = [key for key, clip in _clips.items() if clip.owner == owner]
        if len(owned) >= 4:
            evicted.append(_clips.pop(owned[0]))
        while _clips and (len(_clips) >= 8 or
                          size + sum(clip.size for clip in _clips.values()) > _CACHE_BYTES):
            evicted.append(_clips.pop(next(iter(_clips))))
        _clips[token] = _Clip(time.monotonic() + _TTL, owner, data, mime, size)
    asyncio.get_running_loop().call_later(_TTL, _expire, token)
    for clip in evicted:
        _schedule_close(clip)
    return token


def video_mime(token: str) -> str | None:
    with _lock:
        item = _clips.get(token)
        return item.mime if item and item.expires > time.monotonic() else None


def video_size(token: str, owner: str | None = None) -> int | None:
    with _lock:
        item = _clips.get(token)
        if not item or item.expires <= time.monotonic() or (owner is not None and item.owner != owner):
            return None
        return item.size


def read_chunk(token: str, offset: int, count: int) -> bytes:
    with _lock:
        item = _clips.get(token)
    if not item:
        return b""
    with item.lock:
        if item.expires <= time.monotonic() or item.data.closed:
            return b""
        item.data.seek(offset)
        return item.data.read(min(count, VIDEO_CHUNK))


def _close_temp(file: BinaryIO) -> None:
    try:
        file.close()
    except OSError:
        # Closing can retry a buffered write that already failed on a full disk.
        pass
    finally:
        with _open_files_lock:
            _open_files.discard(file)


def _track_temp(file: BinaryIO) -> BinaryIO:
    with _open_files_lock:
        _open_files.add(file)
    return file


def _drop_inherited_videos() -> None:
    global _lock, _open_files_lock
    _lock = threading.Lock()
    _open_files_lock = threading.Lock()
    for file in tuple(_open_files):
        try:
            getattr(file, "raw", file).close()
        except Exception:
            pass
    _open_files.clear()
    _clips.clear()
    _pending_confirmations.clear()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_drop_inherited_videos)


def _expire_unconfirmed(key: bytes, expected_token: str) -> None:
    with _lock:
        record = _pending_confirmations.get(key)
        if record and record[0] == expected_token:
            _pending_confirmations.pop(key, None)
        else:
            record = None
    if record:
        _close_temp(record[2])


def _authenticated_payload(frame: bytes, secret: str) -> bytes | None:
    if not secret:
        return None
    prefix = secret.encode() + b":"
    if not secrets.compare_digest(frame[:len(prefix)], prefix):
        return None
    # A memoryview of the original frame would retain the credential across awaits.
    return frame[len(prefix):]


async def receive_videos(socket, transport, owner: str) -> None:
    current = None
    pending = None
    deadline = 0.0
    idle_deadline = 0.0

    def discard_pending() -> None:
        nonlocal pending
        if pending is not None:
            try:
                _close_temp(pending)
            finally:
                pending = None
                VIDEOS.release(owner)

    def discard_unconfirmed() -> None:
        with _lock:
            records = [record for record in _pending_confirmations.values() if record[1] == owner]
            for key, record in tuple(_pending_confirmations.items()):
                if record[1] == owner:
                    _pending_confirmations.pop(key, None)
        for record in records:
            _close_temp(record[2])

    try:
        while True:
            if pending and time.monotonic() >= min(deadline, idle_deadline):
                discard_pending()
            if not await socket.poll(1000):
                continue
            payload = _authenticated_payload(await socket.recv(), transport.uplink_token)
            reply = b"error"
            try:
                if socket.getsockopt(zmq.RCVMORE):
                    while socket.getsockopt(zmq.RCVMORE):
                        await socket.recv()
                    continue
                if payload is None:
                    continue
                packet = memoryview(payload)
                if len(packet) == 17 and packet[16] == 0xFF:
                    key = bytes(packet[:16])
                    with _lock:
                        record = _pending_confirmations.pop(key, None)
                    if record:
                        token, pending_owner, data, result = record
                        try:
                            _publish(pending_owner, data, result, token=token)
                        except Exception:
                            _close_temp(data)
                            raise
                        reply = b"ok"
                    else:
                        reply = b"error"
                    continue
                key = bytes(packet[:16])
                offset = int.from_bytes(packet[16:20])
                size = int.from_bytes(packet[20:24])
                if len(packet) < 26 or packet[24] >= len(VIDEO_INPUTS):
                    continue
                mime = VIDEO_INPUTS[packet[24]]
                chunk = packet[25:]
                if not 0 <= offset < size <= MAX_VIDEO_BYTES or len(chunk) != min(VIDEO_CHUNK, size - offset):
                    continue
                if offset == 0:
                    with _lock:
                        if key in _pending_confirmations:
                            continue
                if pending and offset == 0 and key != current[0]:
                    discard_pending()
                if pending is None and offset == 0:
                    try:
                        await VIDEOS.acquire(owner)
                    except (RuntimeError, TimeoutError) as exc:
                        reply = b"error:" + (str(exc) or "media queue timeout").encode()
                        continue
                    try:
                        pending = _track_temp(tempfile.TemporaryFile())
                    except BaseException:
                        VIDEOS.release(owner)
                        raise
                    current = key, size, mime
                    deadline = time.monotonic() + 120
                if not pending or current != (key, size, mime) or pending.tell() != offset:
                    continue
                await _run_file_operation(pending.write, chunk)
                if pending.tell() < size:
                    idle_deadline = time.monotonic() + 5
                    reply = b"next"
                    continue
                converted = _track_temp(tempfile.TemporaryFile()) if mime not in VIDEO_TYPES else None
                try:
                    result = await _run_file_operation(_validate, pending, mime, converted)
                except BaseException:
                    if converted:
                        _close_temp(converted)
                    raise
                if converted:
                    _close_temp(pending)
                    pending = converted
                token = secrets.token_hex(32)
                with _lock:
                    _pending_confirmations[key] = token, owner, pending, result
                asyncio.get_running_loop().call_later(5, _expire_unconfirmed, key, token)
                reply = bytes([VIDEO_TYPES.index(result)]) + token.encode()
                pending = None
                VIDEOS.release(owner)
            except asyncio.CancelledError:
                reply = None
                raise
            except Exception:
                discard_pending()
            finally:
                if reply is not None:
                    await socket.send(reply)
    finally:
        discard_pending()
        discard_unconfirmed()
