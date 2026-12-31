"""Typed media parts for push_message. Never fetch plugin-supplied URLs."""
from typing import Any, BinaryIO

# SDK distributions cannot import host config. A contract test pins both sides.
MAX_VIDEO_BYTES = 512 * 1024 * 1024
VIDEO_TYPES = ("video/mp4", "video/webm")
VIDEO_CHUNK = 512 * 1024
VIDEO_INPUTS = VIDEO_TYPES + ("video/quicktime", "video/x-matroska", "video/x-m4v", "video/3gpp", "video/3gpp2")


class PluginMedia:
    def __init__(self, host: Any) -> None:
        self._host = host

    async def upload(self, data: bytes | BinaryIO, *, mime: str, timeout: float = 120.0) -> dict[str, object]:
        if mime.startswith("image/"):
            if not isinstance(data, bytes):
                raise ValueError("expected image bytes")
            return await self._host.images.upload(data, mime=mime, timeout=timeout)
        if mime not in VIDEO_INPUTS:
            raise ValueError("unsupported video container")
        if self._host._video_uploads_blocked or not self._host._video_transport:
            raise RuntimeError("video transport unavailable")
        return await self._host._video_transport.send_video(data, timeout, mime=mime)
