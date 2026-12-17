# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The ``read_image`` tool; envelope and errors follow dsh ``tool-fs/src/read-image.ts``.

The tool is offered only when the session's model accepts images. A large
image is downscaled before it is handed over, and the result states the factor
that maps coordinates on the smaller picture back to the original file.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nekopower.runtime.loop.messages import ImageContent, TextContent
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult, is_stream_pre_dispatch
from nekopower.runtime.tools import textio
from nekopower.runtime.tools.base import ToolCallInfo, ToolContext, ToolError, define_tool

MAX_SOURCE_BYTES = 50 * 1024 * 1024
MAX_SOURCE_PIXELS = 64_000_000
# What reaches the model: at most this many pixels and bytes.
NORMALIZED_MAX_PIXELS = 2048 * 2048
NORMALIZED_MAX_BYTES = 4 * 1024 * 1024
_SUPPORTED = "PNG/JPEG/WebP/GIF"

_EXTENSIONS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_PIL_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp", "GIF": "image/gif"}


@dataclass(frozen=True, slots=True)
class LoadedImage:
    media_type: str
    width: int
    height: int
    data: bytes
    original_size: tuple[int, int] | None
    exif_rotated: bool = False


def sniff_media_type(data: bytes) -> str | None:
    """Identify a supported image from its file signature."""
    if data.startswith(bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])):
        return "image/png"
    if data.startswith(bytes([0xFF, 0xD8, 0xFF])):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def load_image(path: Path) -> LoadedImage:
    """Blocking part of ``read_image``: read, check and normalize one image."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    display = str(path)
    extension = path.suffix.lower()
    declared = _EXTENSIONS.get(extension)
    if extension and declared is None:
        raise ToolError(
            f'cannot read "{display}": the {extension} extension does not declare a supported '
            f"image format; read_image accepts {_SUPPORTED} files, including extension-less "
            "files in those formats"
        )
    raw = textio.read_bytes(path, verb="read", display=display, max_bytes=MAX_SOURCE_BYTES)
    signature = sniff_media_type(raw)
    if declared is None:
        if signature is None:
            raise ToolError(
                f'cannot read "{display}": the file content is not a supported image format; '
                f"read_image accepts {_SUPPORTED}"
            )
        declared = signature
    elif signature is not None and signature != declared:
        raise ToolError(
            f'cannot read "{display}": the {extension} extension declares {declared}, but the '
            "bytes use a different image format; rename the file to match its actual format if "
            f"it is {_SUPPORTED}, or convert it to one of those formats"
        )
    undecodable = (
        f'cannot read "{display}": the bytes do not decode as a supported {_SUPPORTED} '
        "image; the file may be truncated or corrupt"
    )
    failures = (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError)
    try:
        # Reads the header only.
        image = Image.open(io.BytesIO(raw))
    except failures as exc:
        raise ToolError(undecodable) from exc
    if _PIL_FORMATS.get(image.format or "") != declared:
        raise ToolError(undecodable)
    # The header states the size, so an oversized picture is refused before any
    # of its pixels are decoded: a small file can expand to gigabytes.
    width, height = image.size
    if width * height > MAX_SOURCE_PIXELS:
        raise ToolError(
            f'cannot read "{display}": the image exceeds the {MAX_SOURCE_PIXELS}-pixel '
            "decoded-size limit; downscale the image and read the smaller copy"
        )
    try:
        image.load()
    except failures as exc:
        raise ToolError(undecodable) from exc

    # Normalize EXIF orientation for single-frame images so vision models see
    # upright photos. Preserve multi-frame animations untouched when they already
    # fit within the pixel and byte budgets.
    is_animated = bool(getattr(image, "is_animated", False)) or int(getattr(image, "n_frames", 1)) > 1
    fits_limits = width * height <= NORMALIZED_MAX_PIXELS and len(raw) <= NORMALIZED_MAX_BYTES
    exif_rotated = False
    if not (is_animated and fits_limits):
        try:
            exif = image.getexif()
            orientation = exif.get(274) if exif else None
            if isinstance(orientation, int) and orientation in (2, 3, 4, 5, 6, 7, 8):
                image = ImageOps.exif_transpose(image)
                width, height = image.size
                exif_rotated = True
        except Exception:  # noqa: BLE001 - malformed EXIF never fails image loading
            pass

    if not exif_rotated and width * height <= NORMALIZED_MAX_PIXELS and len(raw) <= NORMALIZED_MAX_BYTES:
        return LoadedImage(declared, width, height, raw, None, exif_rotated=False)

    # Animated images are reduced to their first frame once they need resizing.
    frame = image.convert("RGBA" if "A" in image.getbands() or image.mode == "P" else "RGB")
    scale = min(1.0, (NORMALIZED_MAX_PIXELS / (width * height)) ** 0.5)
    for _attempt in range(6):
        # Rounded down so the product never exceeds the pixel budget.
        new_size = (max(1, int(width * scale)), max(1, int(height * scale)))
        resized = (
            frame
            if new_size == frame.size
            else frame.resize(new_size, Image.Resampling.LANCZOS)
        )
        buffer = io.BytesIO()
        if declared == "image/jpeg":
            resized.convert("RGB").save(buffer, format="JPEG", quality=85)
            media_type = "image/jpeg"
        else:
            resized.save(buffer, format="PNG", optimize=True)
            media_type = "image/png"
        data = buffer.getvalue()
        if len(data) <= NORMALIZED_MAX_BYTES:
            original = (width, height) if new_size != (width, height) else None
            return LoadedImage(media_type, new_size[0], new_size[1], data, original, exif_rotated=exif_rotated)
        scale *= 0.7
    raise ToolError(
        f'cannot read "{display}": the image cannot be stored within the byte limits; downscale '
        "the image and read the smaller copy"
    )


def format_image_output(display: str, image: LoadedImage, *, repeated_note: str | None = None) -> str:
    scaled = ""
    if image.original_size is not None:
        x = f"{image.original_size[0] / image.width:.2f}"
        y = f"{image.original_size[1] / image.height:.2f}"
        advice = (
            f"multiply coordinates by {x}"
            if x == y
            else f"multiply x coordinates by {x} and y coordinates by {y}"
        )
        coord_space = (
            "the EXIF-oriented image (apply the inverse EXIF transform for raw unrotated file pixels)"
            if image.exif_rotated
            else "the original file"
        )
        scaled = (
            f" (downscaled from {image.original_size[0]}x{image.original_size[1]} px; {advice} "
            f"to locate features in {coord_space})"
        )
    note_line = f"\n{repeated_note}" if repeated_note else ""
    return (
        f"<path>{display}</path>\n<type>image</type>\n<content>\n"
        f"{image.media_type} image, {image.width}x{image.height} px, {len(image.data)} bytes{scaled}{note_line}\n"
        "</content>"
    )


def build_image_tool(ctx: ToolContext, schemas: dict[str, dict[str, Any]]) -> list[AgentTool]:
    if not ctx.supports_images:
        return []

    async def read_image(args: dict[str, Any], call: ToolCallInfo) -> AgentToolResult:
        del call
        raw = str(args["file_path"])
        if not raw.strip():
            raise ToolError("file_path must be a non-empty string")
        path = ctx.resolve(raw)
        image = await asyncio.to_thread(load_image, path)
        digest = hashlib.sha256(image.data).hexdigest()
        encoded_data = base64.b64encode(image.data).decode("ascii")

        def _render_result(seen_count: int) -> AgentToolResult:
            repeated_note = (
                f"(Note: this unchanged image has been read {seen_count} times in this session; "
                "avoid re-reading it in a loop unless earlier context was compacted.)"
                if seen_count >= 3
                else None
            )
            return AgentToolResult(
                content=[
                    TextContent(text=format_image_output(str(path), image, repeated_note=repeated_note)),
                    ImageContent(data=encoded_data, mime_type=image.media_type),
                ]
            )

        if is_stream_pre_dispatch():
            def _commit_image_read() -> AgentToolResult:
                seen_count = ctx.file_state.record_image_read(path, digest)
                return _render_result(seen_count)

            return AgentToolResult().set_pre_dispatch_commit(_commit_image_read)

        seen_count = ctx.file_state.record_image_read(path, digest)
        return _render_result(seen_count)

    return [define_tool(schemas["read_image"], read_image, parallel=True, stream_pre_dispatch=True)]
