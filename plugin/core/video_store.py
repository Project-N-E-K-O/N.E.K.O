"""Temporary, capability-addressed clips. Independent of the image budget."""
import io
import secrets
import threading
import time

from plugin.sdk.shared.core.media import MAX_VIDEO_BYTES

_clips: dict[str, tuple[float, str, bytes]] = {}
_lock = threading.Lock()
_probe = threading.BoundedSemaphore(2)


def _validate(data: bytes) -> None:
    if len(data) > MAX_VIDEO_BYTES or data[4:8] != b"ftyp":
        raise ValueError("expected MP4 up to 8 MiB")
    import av

    with av.open(io.BytesIO(data), format="mov", options={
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
            or not 0 < (clip.duration or 0) <= 120 * av.time_base
            or not 0 < (video.average_rate or 0) <= 60
        ):
            raise ValueError("unsupported MP4 codec, resolution, duration or frame rate")


def put_video(owner: str, data: bytes) -> str:
    if not owner or not _probe.acquire(blocking=False):
        raise ValueError("video upload unavailable")
    try:
        _validate(data)
    finally:
        _probe.release()
    token = secrets.token_hex(32)
    with _lock:
        now = time.monotonic()
        for key, (expiry, _, _) in list(_clips.items()):
            if expiry <= now:
                del _clips[key]
        owned = [key for key, (_, name, _) in _clips.items() if name == owner]
        if len(owned) >= 4:
            del _clips[owned[0]]
        if len(_clips) >= 8:
            del _clips[next(iter(_clips))]
        _clips[token] = now + 900, owner, data
    return token


def get_video(token: str, owner: str | None = None) -> bytes | None:
    with _lock:
        record = _clips.get(token)
        if not record:
            return None
        expiry, name, data = record
        if expiry <= time.monotonic():
            del _clips[token]
            return None
        return data if owner is None or owner == name else None
