"""Typed media parts for push_message. Never fetch plugin-supplied URLs."""
from typing import Any

MAX_VIDEO_BYTES = 8 * 1024 * 1024


class PluginMedia:
    def __init__(self, host: Any) -> None:
        self._host = host

    async def upload(self, data: bytes, *, mime: str, timeout: float = 10.0) -> dict[str, object]:
        if mime.startswith("image/"):
            return await self._host.images.upload(data, mime=mime, timeout=timeout)
        if mime != "video/mp4" or not isinstance(data, bytes) or not 0 < len(data) <= MAX_VIDEO_BYTES:
            raise ValueError("expected MP4 bytes (up to 8 MiB)")
        return await self._host._upload_image(data, mime=mime, timeout=timeout)
