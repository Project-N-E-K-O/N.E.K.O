# -*- coding: utf-8 -*-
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

"""Authoritative local store for user chat stickers and built-in cat stickers.

Built-in stickers are the 5 universal white cat sprites bundled in
``static/icons/*_cat.png`` (trimmed to remove empty margins and cached in memory).
Custom stickers live under ``<runtime_root>/user_stickers/`` alongside a single
atomically updated ``manifest.json`` that tracks each sticker's ultra-short
``label`` (< 7 chars), full AI-facing ``description``, display order, and any
hidden built-in IDs.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import stat
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

from config.prompts.prompts_sticker import (
    STICKER_DESCRIPTION_MAX_CHARS,
    STICKER_LABEL_MAX_CHARS,
    build_sticker_turn_text,
    clean_stored_sticker_label,
    get_builtin_sticker_ai_description,
    get_builtin_sticker_default_label,
    get_sticker_fallback_label,
    normalize_sticker_description,
    normalize_sticker_label,
)
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.file_utils import atomic_write_json

logger = logging.getLogger(__name__)

CUSTOM_STICKER_ID_PATTERN = re.compile(
    r"^sticker-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)

USER_STICKER_LIMITS: dict[str, int] = {
    "maxStickers": 64,
    "maxLabelChars": STICKER_LABEL_MAX_CHARS,
    "maxDescriptionChars": STICKER_DESCRIPTION_MAX_CHARS,
    "maxImageBytes": 4 * 1024 * 1024,
    "maxImagePixels": 16_000_000,
    "maxTotalBytes": 128 * 1024 * 1024,
    "maxStaticEdgePx": 512,
    "maxAnimatedFrames": 240,
    "maxAnimatedTotalPixels": 64_000_000,
}

# Aggregate multipart cap for POST /api/stickers (4 MiB image + bounded form metadata headroom).
USER_STICKER_MAX_MULTIPART_BODY_BYTES = USER_STICKER_LIMITS["maxImageBytes"] + 256 * 1024

_MAX_MANIFEST_BYTES = 512 * 1024
_MAX_SAFE_JS_INTEGER = (1 << 53) - 1
_BUILTIN_TRIM_MAX_EDGE_PX = 256
_BUILTIN_TRIM_PAD_PX = 6

_ALLOWED_FORMAT_TO_EXT_MIME: dict[str, tuple[str, str]] = {
    "PNG": ("png", "image/png"),
    "GIF": ("gif", "image/gif"),
    "WEBP": ("webp", "image/webp"),
    "JPEG": ("jpg", "image/jpeg"),
}

_EXT_TO_MIME: dict[str, str] = {
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
    "jpg": "image/jpeg",
}


@dataclass(frozen=True)
class BuiltinStickerSpec:
    sticker_id: str
    icon_relpath: str
    label_key: str


BUILTIN_CAT_STICKERS: tuple[BuiltinStickerSpec, ...] = (
    BuiltinStickerSpec(
        sticker_id="builtin-cat-happy",
        icon_relpath="static/icons/happy_cat.png",
        label_key="chat.stickerBuiltinCatHappy",
    ),
    BuiltinStickerSpec(
        sticker_id="builtin-cat-calm",
        icon_relpath="static/icons/calm_cat.png",
        label_key="chat.stickerBuiltinCatCalm",
    ),
    BuiltinStickerSpec(
        sticker_id="builtin-cat-angry",
        icon_relpath="static/icons/angry_cat.png",
        label_key="chat.stickerBuiltinCatAngry",
    ),
    BuiltinStickerSpec(
        sticker_id="builtin-cat-sad",
        icon_relpath="static/icons/sad_cat.png",
        label_key="chat.stickerBuiltinCatSad",
    ),
    BuiltinStickerSpec(
        sticker_id="builtin-cat-surprise",
        icon_relpath="static/icons/surprise_cat.png",
        label_key="chat.stickerBuiltinCatSurprise",
    ),
)

BUILTIN_STICKER_BY_ID: dict[str, BuiltinStickerSpec] = {
    spec.sticker_id: spec for spec in BUILTIN_CAT_STICKERS
}

_STORE_LOCK = threading.RLock()
_BUILTIN_FILE_CACHE: dict[str, tuple[bytes, str, str]] = {}


class UserStickerStoreError(Exception):
    """Structured error raised by ``UserStickerStore``."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        field: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.field = field


@dataclass(frozen=True)
class PreparedStickerImage:
    data: bytes
    ext: str
    mime: str
    width: int
    height: int
    animated: bool


def _safe_nonneg_int(value: Any, fallback: int = 0, *, positive: bool = False) -> int:
    """Safely parse a non-negative (or positive) integer from untrusted manifest fields."""
    if isinstance(value, bool) or value is None:
        return fallback
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback
    if positive and parsed <= 0:
        return fallback
    if parsed < 0:
        return fallback
    return parsed


def is_builtin_sticker_id(sticker_id: object) -> bool:
    return isinstance(sticker_id, str) and sticker_id in BUILTIN_STICKER_BY_ID


def is_custom_sticker_id(sticker_id: object) -> bool:
    return isinstance(sticker_id, str) and bool(CUSTOM_STICKER_ID_PATTERN.match(sticker_id))


def is_valid_sticker_id(sticker_id: object) -> bool:
    return is_builtin_sticker_id(sticker_id) or is_custom_sticker_id(sticker_id)


def sticker_file_url(sticker_id: str) -> str:
    return f"/api/stickers/{sticker_id}/file"


def fallback_label_from_filename(filename: str | None, *, default: str = "") -> str:
    """Derive a clean <7-char label from an uploaded filename stem."""
    if isinstance(filename, str) and filename.strip():
        stem = Path(filename.strip()).stem
        stem = re.sub(r"[_\-.]+", " ", stem).strip()
        cleaned = normalize_sticker_label(stem)
        if cleaned:
            return cleaned
    return normalize_sticker_label(default)


def prepare_sticker_upload(image_bytes: bytes) -> PreparedStickerImage:
    """Validate uploaded bytes as PNG/GIF/WebP/JPEG and normalize static images.

    Animated GIF and animated WebP frames are preserved intact (original bytes
    retained after full frame verification). Oversized static images are scaled
    down to ``maxStaticEdgePx`` and re-encoded to strip EXIF metadata.
    """
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise UserStickerStoreError("image_empty", "Sticker image is empty", field="file")
    if len(image_bytes) > USER_STICKER_LIMITS["maxImageBytes"]:
        raise UserStickerStoreError(
            "image_too_large",
            "Sticker image exceeds the 4 MB limit",
            status_code=413,
            field="file",
        )

    raw = bytes(image_bytes)
    try:
        with Image.open(io.BytesIO(raw)) as img:
            fmt = str(img.format or "").upper()
            if fmt not in _ALLOWED_FORMAT_TO_EXT_MIME:
                raise UserStickerStoreError(
                    "unsupported_image_format",
                    "Sticker must be PNG, GIF, WebP, or JPEG",
                    field="file",
                )
            width, height = img.size
            if width <= 0 or height <= 0:
                raise UserStickerStoreError("image_invalid", "Sticker image dimensions are invalid", field="file")
            if width * height > USER_STICKER_LIMITS["maxImagePixels"]:
                raise UserStickerStoreError(
                    "image_too_large_pixels",
                    "Sticker image resolution exceeds the safety limit",
                    field="file",
                )

            n_frames = int(getattr(img, "n_frames", 1) or 1)
            animated = bool(getattr(img, "is_animated", False)) and n_frames > 1 and fmt in {"GIF", "WEBP"}
            ext, mime = _ALLOWED_FORMAT_TO_EXT_MIME[fmt]

            if animated:
                max_frames = USER_STICKER_LIMITS["maxAnimatedFrames"]
                max_pixels = USER_STICKER_LIMITS["maxImagePixels"]
                max_total_pixels = USER_STICKER_LIMITS["maxAnimatedTotalPixels"]
                if n_frames > max_frames:
                    raise UserStickerStoreError(
                        "animation_too_many_frames",
                        f"Animated sticker exceeds the {max_frames}-frame limit",
                        field="file",
                    )
                # Verify every frame's dimensions, cumulative decode budget, and
                # decode cleanly before accepting the original animated bytes intact.
                max_w, max_h = width, height
                frame_count = 0
                total_pixels = 0
                for frame in ImageSequence.Iterator(img):
                    frame_count += 1
                    if frame_count > max_frames:
                        raise UserStickerStoreError(
                            "animation_too_many_frames",
                            f"Animated sticker exceeds the {max_frames}-frame limit",
                            field="file",
                        )
                    fw, fh = frame.size
                    if fw <= 0 or fh <= 0:
                        raise UserStickerStoreError(
                            "image_invalid",
                            "Sticker frame dimensions are invalid",
                            field="file",
                        )
                    frame_pixels = fw * fh
                    if frame_pixels > max_pixels:
                        raise UserStickerStoreError(
                            "image_too_large_pixels",
                            "Sticker frame resolution exceeds the safety limit",
                            field="file",
                        )
                    for tile in getattr(frame, "tile", ()) or ():
                        extents = tile[1] if isinstance(tile, tuple) and len(tile) > 1 else None
                        if isinstance(extents, tuple) and len(extents) == 4:
                            tw = max(0, int(extents[2]) - int(extents[0]))
                            th = max(0, int(extents[3]) - int(extents[1]))
                            tile_canvas = max(fw, int(extents[2])) * max(fh, int(extents[3]))
                            if tw * th > max_pixels or tile_canvas > max_pixels:
                                raise UserStickerStoreError(
                                    "image_too_large_pixels",
                                    "Sticker frame resolution exceeds the safety limit",
                                    field="file",
                                )
                            frame_pixels = max(frame_pixels, tw * th, tile_canvas)
                    total_pixels += frame_pixels
                    if total_pixels > max_total_pixels:
                        raise UserStickerStoreError(
                            "animation_too_many_pixels",
                            "Animated sticker total pixel budget exceeded",
                            field="file",
                        )
                    frame.load()
                    if fw > max_w:
                        max_w = fw
                    if fh > max_h:
                        max_h = fh
                return PreparedStickerImage(
                    data=raw,
                    ext=ext,
                    mime=mime,
                    width=max_w,
                    height=max_h,
                    animated=True,
                )

            img.load()
            work = ImageOps.exif_transpose(img)
            width, height = work.size
            max_edge = USER_STICKER_LIMITS["maxStaticEdgePx"]
            if max(width, height) > max_edge:
                scale = max_edge / float(max(width, height))
                new_w = max(1, int(round(width * scale)))
                new_h = max(1, int(round(height * scale)))
                work = work.resize((new_w, new_h), Image.Resampling.LANCZOS)
                width, height = work.size

            out = io.BytesIO()
            if fmt == "JPEG":
                if work.mode != "RGB":
                    work = work.convert("RGB")
                work.save(out, format="JPEG", quality=90, optimize=True)
            elif fmt == "WEBP":
                if work.mode not in {"RGB", "RGBA"}:
                    work = work.convert("RGBA")
                work.save(out, format="WEBP", quality=90, method=4)
            else:
                # Normalize static PNG and static 1-frame GIF to clean RGBA/RGB PNG.
                ext, mime = ("png", "image/png")
                if work.mode not in {"RGB", "RGBA"}:
                    work = work.convert("RGBA")
                work.save(out, format="PNG", optimize=True)

            final_bytes = out.getvalue()
            if len(final_bytes) > USER_STICKER_LIMITS["maxImageBytes"]:
                raise UserStickerStoreError(
                    "image_too_large",
                    "Sticker image exceeds the 4 MB limit",
                    status_code=413,
                    field="file",
                )
            return PreparedStickerImage(
                data=final_bytes,
                ext=ext,
                mime=mime,
                width=width,
                height=height,
                animated=False,
            )
    except UserStickerStoreError:
        raise
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        ValueError,
        SyntaxError,
        IndexError,
        struct.error,
    ) as exc:
        raise UserStickerStoreError("image_invalid", "Uploaded file is not a valid image", field="file") from exc


def _project_root_from_config(config_manager: Any) -> Path:
    for attr in ("project_root", "base_dir"):
        candidate = getattr(config_manager, attr, None)
        if candidate:
            p = Path(candidate)
            if (p / "static" / "icons").is_dir():
                return p
    return Path(__file__).resolve().parent.parent


def _load_trimmed_builtin_png(spec: BuiltinStickerSpec, project_root: Path) -> tuple[bytes, str, str]:
    cache_key = f"{project_root}:{spec.sticker_id}"
    cached = _BUILTIN_FILE_CACHE.get(cache_key)
    if cached is not None:
        return cached

    src_path = project_root / spec.icon_relpath
    if not src_path.is_file():
        raise UserStickerStoreError(
            "sticker_not_found",
            f"Built-in sticker asset missing: {spec.sticker_id}",
            status_code=404,
        )

    raw = src_path.read_bytes()
    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgba = img.convert("RGBA")
            bbox = rgba.getbbox()
            if bbox:
                pad = _BUILTIN_TRIM_PAD_PX
                crop_box = (
                    max(0, bbox[0] - pad),
                    max(0, bbox[1] - pad),
                    min(rgba.width, bbox[2] + pad),
                    min(rgba.height, bbox[3] + pad),
                )
                rgba = rgba.crop(crop_box)
            if max(rgba.width, rgba.height) > _BUILTIN_TRIM_MAX_EDGE_PX:
                scale = _BUILTIN_TRIM_MAX_EDGE_PX / float(max(rgba.width, rgba.height))
                rgba = rgba.resize(
                    (max(1, int(round(rgba.width * scale))), max(1, int(round(rgba.height * scale)))),
                    Image.Resampling.LANCZOS,
                )
            out = io.BytesIO()
            rgba.save(out, format="PNG", optimize=True)
            data = out.getvalue()
    except Exception:
        data = raw

    etag = hashlib.sha256(data).hexdigest()[:16]
    entry = (data, "image/png", etag)
    _BUILTIN_FILE_CACHE[cache_key] = entry
    return entry


class UserStickerStore:
    """Thread-safe atomic local store for built-in and user-created stickers."""

    def __init__(self, config_manager: Any) -> None:
        self._config_manager = config_manager
        self._root_dir = Path(getattr(config_manager, "user_stickers_dir"))
        self._files_dir = self._root_dir / "files"
        self._manifest_path = self._root_dir / "manifest.json"
        self._project_root = _project_root_from_config(config_manager)

    @property
    def limits(self) -> dict[str, int]:
        return dict(USER_STICKER_LIMITS)

    def _ensure_dirs(self) -> None:
        ensure_fn = getattr(self._config_manager, "ensure_user_stickers_directory", None)
        if callable(ensure_fn):
            ensure_fn()
        self._root_dir.mkdir(parents=True, exist_ok=True)
        self._files_dir.mkdir(parents=True, exist_ok=True)

    def _default_manifest(self) -> dict[str, Any]:
        return {
            "version": 1,
            "items": {},
            "order": [spec.sticker_id for spec in BUILTIN_CAT_STICKERS],
            "hiddenBuiltins": [],
            "pendingCleanup": [],
        }

    def _read_manifest_locked(self, *, allow_fallback: bool = True) -> dict[str, Any]:
        try:
            try:
                info = self._manifest_path.stat()
            except FileNotFoundError:
                return self._default_manifest()
            if not stat.S_ISREG(info.st_mode):
                raise OSError("Sticker manifest is not a regular file")
            stat_size = info.st_size
            if stat_size > _MAX_MANIFEST_BYTES:
                logger.warning("user_stickers manifest exceeds size cap (%d bytes); using empty fallback", stat_size)
                if not allow_fallback:
                    raise UserStickerStoreError(
                        "manifest_corrupted",
                        "Sticker manifest exceeds safety size limit; refusing destructive update",
                        status_code=503,
                    )
                return self._default_manifest() | {"degraded": True}
            raw = json.loads(self._manifest_path.read_text(encoding="utf-8"))
        except UserStickerStoreError:
            raise
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load user_stickers manifest (%s); using default", type(exc).__name__)
            if not allow_fallback:
                raise UserStickerStoreError(
                    "manifest_corrupted",
                    "Sticker manifest could not be read safely; refusing destructive update",
                    status_code=503,
                ) from exc
            return self._default_manifest() | {"degraded": True}
        if not isinstance(raw, dict):
            if not allow_fallback:
                raise UserStickerStoreError(
                    "manifest_corrupted",
                    "Sticker manifest format is invalid; refusing destructive update",
                    status_code=503,
                )
            return self._default_manifest() | {"degraded": True}

        raw_items = raw.get("items")
        raw_order = raw.get("order")
        raw_hidden = raw.get("hiddenBuiltins")
        # A new library has no manifest. An existing one must contain all three
        # sections before a write can safely replace its contents.
        degraded = not (
            isinstance(raw_items, dict) and isinstance(raw_order, list) and isinstance(raw_hidden, list)
        )
        if degraded and not allow_fallback:
            raise UserStickerStoreError(
                "manifest_corrupted",
                "Sticker manifest items or preferences are invalid; refusing destructive update",
                status_code=503,
            )

        items: dict[str, dict[str, Any]] = {}
        if isinstance(raw_items, dict):
            for sid, rec in raw_items.items():
                if not is_custom_sticker_id(sid) or not isinstance(rec, dict):
                    if not allow_fallback:
                        raise UserStickerStoreError(
                            "manifest_corrupted",
                            "Sticker manifest contains an invalid item record; refusing destructive update",
                            status_code=503,
                        )
                    continue
                ext = str(rec.get("ext") or "").lower()
                if ext not in _EXT_TO_MIME:
                    if not allow_fallback:
                        raise UserStickerStoreError(
                            "manifest_corrupted",
                            "Sticker manifest contains an unsupported item extension; refusing destructive update",
                            status_code=503,
                        )
                    continue
                file_path = self._files_dir / f"{sid}.{ext}"
                try:
                    is_regular = file_path.is_file()
                    actual_size = file_path.stat().st_size if is_regular else -1
                except OSError as exc:
                    if not allow_fallback:
                        raise UserStickerStoreError(
                            "manifest_corrupted",
                            "Sticker image metadata could not be verified; refusing incomplete manifest write",
                            status_code=503,
                        ) from exc
                    continue
                if not is_regular or actual_size < 0:
                    if not allow_fallback:
                        raise UserStickerStoreError(
                            "manifest_corrupted",
                            "Sticker image file could not be verified; refusing incomplete manifest write",
                            status_code=503,
                        )
                    continue
                items[sid] = {
                    "id": sid,
                    "ext": ext,
                    "mime": _EXT_TO_MIME[ext],
                    "label": clean_stored_sticker_label(rec.get("label")),
                    "description": normalize_sticker_description(rec.get("description")),
                    "width": _safe_nonneg_int(rec.get("width"), 0),
                    "height": _safe_nonneg_int(rec.get("height"), 0),
                    "animated": bool(rec.get("animated", False)),
                    "sizeBytes": _safe_nonneg_int(rec.get("sizeBytes"), actual_size, positive=True),
                    "visionStatus": str(rec.get("visionStatus") or "manual"),
                    "createdAt": _safe_nonneg_int(rec.get("createdAt"), 0),
                    "updatedAt": _safe_nonneg_int(rec.get("updatedAt"), 0),
                }

        order: list[str] = []
        seen: set[str] = set()
        order_available = isinstance(raw_order, list)
        if isinstance(raw_order, list):
            for sid in raw_order:
                # Preserve a recorded sticker's position even when its image
                # cannot be projected into the current list of readable items.
                recorded_custom = is_custom_sticker_id(sid) and (not isinstance(raw_items, dict) or sid in raw_items)
                if not (is_builtin_sticker_id(sid) or recorded_custom):
                    order_available = False
                    continue
                if sid not in seen:
                    order.append(sid)
                    seen.add(sid)
        for sid in items:
            if sid not in seen:
                order.append(sid)
                seen.add(sid)
        for spec in BUILTIN_CAT_STICKERS:
            if spec.sticker_id not in seen:
                order.append(spec.sticker_id)
                seen.add(spec.sticker_id)

        hidden: list[str] = []
        hidden_available = isinstance(raw_hidden, list)
        if isinstance(raw_hidden, list):
            for sid in raw_hidden:
                if not is_builtin_sticker_id(sid):
                    hidden_available = False
                elif sid not in hidden:
                    hidden.append(sid)

        raw_pending = raw.get("pendingCleanup")
        pending_cleanup: list[str] = []
        if isinstance(raw_pending, list):
            for name in raw_pending:
                if (
                    isinstance(name, str)
                    and "/" not in name
                    and "\\" not in name
                    and (name.startswith("sticker-") or name.startswith(".sticker-"))
                    and name not in pending_cleanup
                ):
                    pending_cleanup.append(name)

        manifest = {
            "version": 1,
            "items": items,
            "order": order,
            "hiddenBuiltins": hidden,
            "pendingCleanup": pending_cleanup,
        }
        if allow_fallback and (degraded or len(items) != len(raw_items) or not order_available or not hidden_available):
            # Only a read can fall back. An unreadable image need not invalidate
            # the other fields, but defaults from an unreadable file must not
            # masquerade as a user's decision to unhide every built-in.
            manifest["degraded"] = True
            manifest["orderAvailable"] = order_available
            manifest["hiddenBuiltinsAvailable"] = hidden_available
        return manifest

    def _write_manifest_locked(self, manifest: dict[str, Any]) -> None:
        self._ensure_dirs()
        atomic_write_json(self._manifest_path, manifest)

    def _sweep_pending_cleanup_locked(self, manifest: dict[str, Any]) -> tuple[int, bool]:
        """Retry deleting only explicitly tracked pending-cleanup files.

        Never sweeps arbitrary files from ``files/`` so a transient ``stat()``
        failure or unreadable manifest can never authorize deleting live user
        sticker images. Returns ``(remaining_bytes, manifest_changed)``.
        """
        pending = manifest.get("pendingCleanup")
        if not isinstance(pending, list) or not pending:
            return 0, False
        active_names = {
            f"{sid}.{str(rec.get('ext') or '').lower()}"
            for sid, rec in (manifest.get("items") or {}).items()
            if is_custom_sticker_id(sid) and isinstance(rec, Mapping)
        }
        remaining: list[str] = []
        remaining_bytes = 0
        changed = False
        for name in pending:
            if name in active_names:
                changed = True
                continue
            entry = self._files_dir / name
            if not entry.exists():
                changed = True
                continue
            try:
                entry.unlink()
                changed = True
            except OSError as exc:
                logger.debug(
                    "Pending-cleanup sticker file %s still locked (%s); keeping in quota accounting",
                    name,
                    type(exc).__name__,
                )
                remaining.append(name)
                try:
                    remaining_bytes += entry.stat().st_size
                except OSError as stat_exc:
                    logger.debug(
                        "Failed to stat pending-cleanup sticker file %s: %s",
                        name,
                        type(stat_exc).__name__,
                    )
        if changed:
            manifest["pendingCleanup"] = remaining
        return remaining_bytes, changed

    def _project_custom_item(self, rec: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(rec["id"])
        return {
            "id": sid,
            "kind": "custom",
            "label": str(rec.get("label") or ""),
            "description": str(rec.get("description") or ""),
            "url": sticker_file_url(sid),
            "mime": str(rec.get("mime") or "image/png"),
            "width": int(rec.get("width") or 0),
            "height": int(rec.get("height") or 0),
            "animated": bool(rec.get("animated", False)),
            "hidden": False,
            "visionStatus": str(rec.get("visionStatus") or "manual"),
            "createdAt": int(rec.get("createdAt") or 0),
            "updatedAt": int(rec.get("updatedAt") or 0),
        }

    def _project_builtin_item(
        self,
        spec: BuiltinStickerSpec,
        *,
        hidden: bool,
        language: str | None = None,
    ) -> dict[str, Any]:
        return {
            "id": spec.sticker_id,
            "kind": "builtin",
            "label": get_builtin_sticker_default_label(spec.sticker_id, language=language),
            "labelKey": spec.label_key,
            "description": get_builtin_sticker_ai_description(spec.sticker_id, language=language),
            "url": sticker_file_url(spec.sticker_id),
            "mime": "image/png",
            "width": 0,
            "height": 0,
            "animated": False,
            "hidden": hidden,
            "createdAt": 0,
            "updatedAt": 0,
        }

    def list_stickers(self, *, language: str | None = None) -> dict[str, Any]:
        with _STORE_LOCK:
            manifest = self._read_manifest_locked()
            hidden_set = set(manifest["hiddenBuiltins"])
            custom_items = manifest["items"]
            projected: list[dict[str, Any]] = []
            for sid in manifest["order"]:
                if sid in custom_items:
                    projected.append(self._project_custom_item(custom_items[sid]))
                elif sid in BUILTIN_STICKER_BY_ID:
                    projected.append(
                        self._project_builtin_item(
                            BUILTIN_STICKER_BY_ID[sid],
                            hidden=sid in hidden_set,
                            language=language,
                        )
                    )
            degraded = manifest.get("degraded", False)
            return {
                "items": projected,
                "order": list(manifest["order"]),
                "hiddenBuiltins": list(manifest["hiddenBuiltins"]),
                "degraded": degraded,
                "orderAvailable": not degraded or manifest.get("orderAvailable", False),
                "hiddenBuiltinsAvailable": not degraded or manifest.get("hiddenBuiltinsAvailable", False),
                "limits": self.limits,
            }

    def create_sticker(
        self,
        prepared: PreparedStickerImage,
        *,
        label: str | None = None,
        description: str | None = None,
        filename: str | None = None,
        language: str | None = None,
        vision_status: str = "manual",
    ) -> dict[str, Any]:
        assert_cloudsave_writable(self._config_manager, operation="create_sticker", target="user_stickers")
        with _STORE_LOCK:
            manifest = self._read_manifest_locked(allow_fallback=False)
            custom_items: dict[str, dict[str, Any]] = manifest["items"]
            if len(custom_items) >= USER_STICKER_LIMITS["maxStickers"]:
                raise UserStickerStoreError(
                    "sticker_limit_reached",
                    f"Maximum of {USER_STICKER_LIMITS['maxStickers']} custom stickers reached",
                    status_code=409,
                )
            total_bytes = sum(int(item.get("sizeBytes") or 0) for item in custom_items.values())
            pending_bytes, pending_changed = self._sweep_pending_cleanup_locked(manifest)
            if pending_changed:
                self._write_manifest_locked(manifest)
            if total_bytes + pending_bytes + len(prepared.data) > USER_STICKER_LIMITS["maxTotalBytes"]:
                raise UserStickerStoreError(
                    "sticker_quota_exceeded",
                    "Total sticker storage quota exceeded",
                    status_code=413,
                )

            default_fb = get_sticker_fallback_label(language)
            norm_label = normalize_sticker_label(label)
            if not norm_label:
                norm_label = fallback_label_from_filename(filename, default=default_fb) or default_fb
            norm_desc = normalize_sticker_description(description, fallback=norm_label) or norm_label

            sticker_id = f"sticker-{uuid.uuid4()}"
            self._ensure_dirs()
            target_path = self._files_dir / f"{sticker_id}.{prepared.ext}"
            tmp_path = self._files_dir / f".{sticker_id}.{prepared.ext}.tmp"
            now_ms = int(time.time() * 1000)
            record = {
                "id": sticker_id,
                "ext": prepared.ext,
                "mime": prepared.mime,
                "label": norm_label,
                "description": norm_desc,
                "width": prepared.width,
                "height": prepared.height,
                "animated": prepared.animated,
                "sizeBytes": len(prepared.data),
                "visionStatus": str(vision_status or "manual"),
                "createdAt": now_ms,
                "updatedAt": now_ms,
            }
            # Write-ahead journal: persist target/temp names in pendingCleanup BEFORE
            # touching disk so even a double failure (file write + unlink/rollback)
            # leaves a durable cleanup & quota-accounting record.
            pending_list = manifest.setdefault("pendingCleanup", [])
            staged_names = (tmp_path.name, target_path.name)
            for staged_name in staged_names:
                if staged_name not in pending_list:
                    pending_list.append(staged_name)
            self._write_manifest_locked(manifest)
            try:
                tmp_path.write_bytes(prepared.data)
                os.replace(tmp_path, target_path)
                custom_items[sticker_id] = record
                # Place newly added custom sticker at the front so the user sees it immediately.
                manifest["order"] = [sticker_id] + [sid for sid in manifest["order"] if sid != sticker_id]
                manifest["pendingCleanup"] = [
                    name for name in manifest.get("pendingCleanup", []) if name not in staged_names
                ]
                self._write_manifest_locked(manifest)
            except Exception:
                custom_items.pop(sticker_id, None)
                manifest["order"] = [sid for sid in manifest["order"] if sid != sticker_id]
                # Restore write-ahead staged_names before sweeping so a failed final commit
                # cannot drop an unlinked-failed file from pendingCleanup when another entry sweeps.
                rollback_pending = manifest.setdefault("pendingCleanup", [])
                for staged_name in staged_names:
                    if staged_name not in rollback_pending:
                        rollback_pending.append(staged_name)
                for cleanup in (tmp_path, target_path):
                    try:
                        if cleanup.exists():
                            cleanup.unlink()
                    except OSError as cleanup_exc:
                        logger.debug(
                            "Best-effort sticker temp cleanup failed for %s: %s (already journaled in pendingCleanup)",
                            cleanup,
                            type(cleanup_exc).__name__,
                        )
                # Best-effort trim pendingCleanup if files were unlinked cleanly;
                # if this write fails, the write-ahead entries stay durable for later sweep.
                _, swept_changed = self._sweep_pending_cleanup_locked(manifest)
                if swept_changed:
                    try:
                        self._write_manifest_locked(manifest)
                    except OSError as persist_exc:
                        logger.debug(
                            "Could not trim pendingCleanup after rollback: %s",
                            type(persist_exc).__name__,
                        )
                raise
            return self._project_custom_item(record)

    def update_sticker(
        self,
        sticker_id: str,
        *,
        label: str | None = None,
        description: str | None = None,
    ) -> dict[str, Any]:
        assert_cloudsave_writable(self._config_manager, operation="update_sticker", target="user_stickers")
        if is_builtin_sticker_id(sticker_id):
            raise UserStickerStoreError(
                "builtin_sticker_immutable",
                "Built-in stickers cannot be edited",
                status_code=400,
                field="sticker_id",
            )
        if not is_custom_sticker_id(sticker_id):
            raise UserStickerStoreError(
                "sticker_not_found",
                "Sticker not found",
                status_code=404,
                field="sticker_id",
            )
        with _STORE_LOCK:
            manifest = self._read_manifest_locked(allow_fallback=False)
            rec = manifest["items"].get(sticker_id)
            if rec is None:
                raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404)

            if label is not None:
                norm_label = normalize_sticker_label(label)
                if not norm_label:
                    raise UserStickerStoreError(
                        "label_empty",
                        "Sticker label cannot be empty",
                        status_code=400,
                        field="label",
                    )
                rec["label"] = norm_label
            if description is not None:
                norm_desc = normalize_sticker_description(description)
                rec["description"] = norm_desc or rec["label"]
            # Clients compare PATCH and catalog responses that may arrive out of
            # order. Keep edits to this sticker ordered even within one millisecond.
            # A damaged timestamp must not overflow JSON serialization or lose
            # precision when the browser reads the incremented value.
            previous_ms = rec["updatedAt"]
            now_ms = int(time.time() * 1000)
            rec["updatedAt"] = max(now_ms, previous_ms + 1) if previous_ms < _MAX_SAFE_JS_INTEGER else now_ms
            self._write_manifest_locked(manifest)
            return self._project_custom_item(rec)

    def delete_sticker(self, sticker_id: str) -> str:
        assert_cloudsave_writable(self._config_manager, operation="delete_sticker", target="user_stickers")
        if is_builtin_sticker_id(sticker_id):
            raise UserStickerStoreError(
                "builtin_sticker_immutable",
                "Built-in stickers cannot be deleted; hide them instead",
                status_code=400,
                field="sticker_id",
            )
        if not is_custom_sticker_id(sticker_id):
            raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404)
        with _STORE_LOCK:
            manifest = self._read_manifest_locked(allow_fallback=False)
            rec = manifest["items"].pop(sticker_id, None)
            if rec is None:
                raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404)
            ext = str(rec.get("ext") or "png")
            file_path = self._files_dir / f"{sticker_id}.{ext}"
            manifest["order"] = [sid for sid in manifest["order"] if sid != sticker_id]
            # Write-ahead: remove active item AND record file_path.name in pendingCleanup
            # in the SAME atomic manifest write before attempting unlink().
            pending_list = manifest.setdefault("pendingCleanup", [])
            if file_path.name not in pending_list:
                pending_list.append(file_path.name)
            self._write_manifest_locked(manifest)
            _, pending_changed = self._sweep_pending_cleanup_locked(manifest)
            if pending_changed:
                try:
                    self._write_manifest_locked(manifest)
                except OSError as persist_exc:
                    # File was already unlinked on disk; next mutation sweep will prune the stale entry.
                    logger.debug(
                        "Best-effort pendingCleanup prune after delete failed for %s: %s",
                        sticker_id,
                        type(persist_exc).__name__,
                    )
            return sticker_id

    def update_preferences(
        self,
        *,
        order: list[str] | None = None,
        hidden_builtins: list[str] | None = None,
        language: str | None = None,
    ) -> dict[str, Any]:
        assert_cloudsave_writable(self._config_manager, operation="update_sticker_order", target="user_stickers")
        with _STORE_LOCK:
            manifest = self._read_manifest_locked(allow_fallback=False)
            valid_ids = set(manifest["items"].keys()) | set(BUILTIN_STICKER_BY_ID.keys())
            if order is not None:
                next_order: list[str] = []
                seen: set[str] = set()
                for sid in order:
                    if isinstance(sid, str) and sid in valid_ids and sid not in seen:
                        next_order.append(sid)
                        seen.add(sid)
                for sid in manifest["order"]:
                    if sid in valid_ids and sid not in seen:
                        next_order.append(sid)
                        seen.add(sid)
                manifest["order"] = next_order
            if hidden_builtins is not None:
                next_hidden: list[str] = []
                for sid in hidden_builtins:
                    if is_builtin_sticker_id(sid) and sid not in next_hidden:
                        next_hidden.append(sid)
                manifest["hiddenBuiltins"] = next_hidden
            self._write_manifest_locked(manifest)
        return self.list_stickers(language=language)

    def read_sticker_file(self, sticker_id: str) -> tuple[bytes, str, str]:
        """Return ``(bytes, media_type, etag)`` for a built-in or custom sticker."""
        if is_builtin_sticker_id(sticker_id):
            spec = BUILTIN_STICKER_BY_ID[sticker_id]
            return _load_trimmed_builtin_png(spec, self._project_root)

        if not is_custom_sticker_id(sticker_id):
            raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404)

        with _STORE_LOCK:
            manifest = self._read_manifest_locked()
            rec = manifest["items"].get(sticker_id)
            if rec is None:
                raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404)
            ext = str(rec["ext"])
            mime = str(rec["mime"])
            file_path = (self._files_dir / f"{sticker_id}.{ext}").resolve()
            files_root = self._files_dir.resolve()
            try:
                file_path.relative_to(files_root)
            except ValueError as exc:
                raise UserStickerStoreError("sticker_not_found", "Sticker not found", status_code=404) from exc
            if not file_path.is_file():
                raise UserStickerStoreError("sticker_not_found", "Sticker file missing", status_code=404)
            data = file_path.read_bytes()
            etag = hashlib.sha256(data).hexdigest()[:16]
            return data, mime, etag

    def resolve_stickers_for_prompt(
        self,
        items: Iterable[Any],
        *,
        language: str | None = None,
    ) -> tuple[str, str, int]:
        """Resolve sticker IDs or client snapshots into ``(prompt_text, memory_text, count)``.

        Authoritatively looks up full descriptions from the store when IDs exist,
        falling back to client-provided ``label``/``description`` only if a custom
        sticker was deleted between click and deferred flush.
        """
        with _STORE_LOCK:
            manifest = self._read_manifest_locked()
            custom_items = manifest["items"]

        resolved: list[dict[str, str]] = []
        for raw in items:
            if isinstance(raw, str):
                sid = raw.strip()
                fallback_label = ""
                fallback_desc = ""
            elif isinstance(raw, Mapping):
                sid = str(raw.get("id") or raw.get("sticker_id") or "").strip()
                fallback_label = str(raw.get("label") or "")
                fallback_desc = str(raw.get("description") or "")
            else:
                continue

            if is_builtin_sticker_id(sid):
                label = get_builtin_sticker_default_label(sid, language=language)
                desc = get_builtin_sticker_ai_description(sid, language=language)
                resolved.append({"id": sid, "label": label, "description": desc})
            elif sid in custom_items:
                rec = custom_items[sid]
                resolved.append(
                    {
                        "id": sid,
                        "label": str(rec.get("label") or ""),
                        "description": str(rec.get("description") or rec.get("label") or ""),
                    }
                )
            elif fallback_label.strip() or fallback_desc.strip():
                label = normalize_sticker_label(fallback_label, fallback=fallback_desc)
                desc = normalize_sticker_description(fallback_desc, fallback=label)
                if label or desc:
                    resolved.append({"id": sid or "unknown", "label": label, "description": desc})

        if not resolved:
            return "", "", 0
        prompt_text, memory_text = build_sticker_turn_text(resolved, language=language)
        return prompt_text, memory_text, len(resolved)


def get_user_sticker_store(config_manager: Any) -> UserStickerStore:
    """Create a ``UserStickerStore`` bound to the given ``ConfigManager``."""
    return UserStickerStore(config_manager)
