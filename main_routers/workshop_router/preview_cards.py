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

"""Preview image discovery / scoring and card-face normalization,
plus the /upload-preview-image endpoint.

Split out of the former monolithic ``main_routers/workshop_router.py``.
"""

from ._shared import logger, router

import asyncio
import inspect
import io
import json
import os
import shutil
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from fastapi import Request
from fastapi.responses import JSONResponse
from utils.file_utils import atomic_write_bytes, atomic_write_json, extract_unc_share as _extract_unc_share
from utils.config_manager import get_reserved
from utils.card_face_files import (
    card_face_path,
    card_meta_path,
    normalize_card_asset_path,
    normalize_card_face_files,
    roster_loader,
)
from utils.workshop_utils import get_workshop_path_async

from .content_gate import ContentFolderBusy, claim_partial_writer

MAX_PREVIEW_UPLOAD_BYTES = 10 * 1024 * 1024
WORKSHOP_PREVIEW_MAX_MULTIPART_BODY_BYTES = MAX_PREVIEW_UPLOAD_BYTES + 256 * 1024
_MAX_PREVIEW_IMAGE_PIXELS = 100_000_000
_PREVIEW_STAGING_TTL_SECONDS = 24 * 60 * 60
_PREVIEW_STAGING_MARKER_FILE = ".neko_preview_staging"
_PREVIEW_EXTENSION_TO_FORMATS = {
    ".jpg": {"JPEG"},
    ".jpeg": {"JPEG"},
    ".png": {"PNG"},
    ".webp": {"WEBP"},
}
_PREVIEW_FORMAT_TO_EXTENSION = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}


async def _read_upload_bytes_bounded(
    file, max_bytes: int, chunk_size: int = 64 * 1024
) -> bytes:
    """Read uploaded bytes in bounded chunks, stopping once ``max_bytes`` is exceeded."""
    buf = bytearray()
    try:
        while True:
            to_read = min(chunk_size, max_bytes - len(buf) + 1)
            chunk = await file.read(to_read)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return bytes(buf)
        return bytes(buf)
    finally:
        close_fn = getattr(file, "close", None)
        if callable(close_fn):
            await close_fn()


def _assert_workshop_path(path: str, base: str) -> str:
    """Resolve ``path`` and verify containment inside ``base`` (case- and cross-drive-safe)."""
    if not path or not base:
        raise PermissionError("path not allowed")
    unified_path = path.replace("/", "\\")
    if unified_path.startswith(("\\??\\", "\\\\.\\", "\\\\?\\")):
        raise PermissionError("path not allowed")
    try:
        resolved_base = os.path.realpath(base)
        if unified_path.startswith("\\\\"):
            path_share = _extract_unc_share(unified_path)
            allowed_shares = {
                share
                for share in (_extract_unc_share(base), _extract_unc_share(resolved_base))
                if share is not None
            }
            if path_share is None or path_share not in allowed_shares:
                raise PermissionError("path not allowed")
        resolved = os.path.realpath(path)
        norm_full = os.path.normcase(resolved)
        norm_base = os.path.normcase(resolved_base)
        if os.path.commonpath([norm_full, norm_base]) != norm_base:
            raise PermissionError("path not allowed")
        return resolved
    except ValueError as exc:
        raise PermissionError("path not allowed") from exc


def _assert_direct_preview_target(parent_dir: str, filename: str) -> str:
    """Validate a direct preview target entry without dereferencing leaf symlinks."""
    if not parent_dir or not filename:
        raise PermissionError("path not allowed")
    resolved_parent = os.path.realpath(parent_dir)
    candidate = os.path.join(resolved_parent, filename)
    raw_candidate = os.path.join(parent_dir, filename)
    if os.path.islink(raw_candidate) or os.path.islink(candidate):
        raise PermissionError("path not allowed")
    resolved = _assert_workshop_path(candidate, resolved_parent)
    if os.path.normcase(resolved) != os.path.normcase(candidate):
        raise PermissionError("path not allowed")
    return candidate


def _check_preview_image_dimensions(img) -> None:
    """Enforce pixel-count limit without mutating PIL's global Image.MAX_IMAGE_PIXELS."""
    width, height = getattr(img, "size", (0, 0))
    if width <= 0 or height <= 0 or (width * height) > _MAX_PREVIEW_IMAGE_PIXELS:
        raise ValueError("Preview image dimensions exceed allowed limit")


def _normalize_preview_image_format(raw_format: str | None) -> str:
    """Normalize camera MPO (JPEG with MPF metadata) to JPEG."""
    fmt = (raw_format or "").upper()
    return "JPEG" if fmt == "MPO" else fmt


def _validate_preview_image_bytes(image_bytes: bytes) -> str:
    """Verify uploaded preview bytes as JPEG or PNG and return the normalized format."""
    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as img:
        _check_preview_image_dimensions(img)
        fmt = _normalize_preview_image_format(img.format)
        if fmt not in {"JPEG", "PNG"}:
            raise ValueError("Unsupported preview image format")
        img.verify()
        return fmt


def _verify_preview_image_file(file_path: str, *, require_extension_match: bool = True) -> str:
    """Verify an on-disk preview image file header/checksums cleanly and optionally match its extension."""
    from PIL import Image

    ext = os.path.splitext(file_path)[1].lower()
    if ext not in _PREVIEW_EXTENSION_TO_FORMATS:
        raise ValueError("Unsupported preview image extension")
    allowed_formats = (
        _PREVIEW_EXTENSION_TO_FORMATS[ext]
        if require_extension_match
        else {"JPEG", "PNG", "WEBP"}
    )
    with Image.open(file_path) as img:
        _check_preview_image_dimensions(img)
        fmt = _normalize_preview_image_format(img.format)
        if fmt not in allowed_formats:
            raise ValueError("Preview image content does not match its file extension")
        img.verify()
        return fmt


class _PreviewContentFolderMissing(RuntimeError):
    """The accepted content folder disappeared before its worker could write."""


WORKSHOP_CARD_FACE_SIZE = (768, 1024)


WORKSHOP_CARD_FACE_PADDING = 48


WORKSHOP_CARD_FACE_RATIO_TOLERANCE = 0.02


WORKSHOP_CARD_FACE_MARKER_KEY = 'neko_workshop_card_face'


WORKSHOP_CARD_FACE_MARKER_VALUE = 'steam_preview_v1'


WORKSHOP_STANDARD_PREVIEW_STEMS = ('preview', 'thumbnail', 'icon', 'header')


WORKSHOP_STANDARD_PREVIEW_EXTENSIONS = ('.jpg', '.png', '.jpeg', '.webp')


WORKSHOP_PREVIEW_IMAGE_NAMES = tuple(
    f'{stem}{ext}'
    for stem in WORKSHOP_STANDARD_PREVIEW_STEMS
    for ext in WORKSHOP_STANDARD_PREVIEW_EXTENSIONS
)


WORKSHOP_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


WORKSHOP_MODEL_TEXTURE_DIR_NAMES = {'texture', 'textures'}


def _collect_workshop_character_name_hints(folder_path: str) -> set[str]:
    hints: set[str] = set()
    try:
        for root, _dirs, filenames in os.walk(folder_path):
            for filename in filenames:
                if not filename.endswith('.chara.json'):
                    continue
                stem = filename[:-11].strip()
                if stem:
                    hints.add(stem)
                chara_path = os.path.join(root, filename)
                try:
                    with open(chara_path, 'r', encoding='utf-8') as f:
                        chara_data = json.load(f)
                    if isinstance(chara_data, dict):
                        chara_name = str(chara_data.get('档案名') or chara_data.get('name') or '').strip()
                        if chara_name:
                            hints.add(chara_name)
                except Exception:
                    continue
    except Exception:
        return hints
    return hints


def _collect_workshop_model_image_references(folder_path: str) -> set[str]:
    references: set[str] = set()

    def _walk_json_values(value, base_dir: str) -> None:
        if isinstance(value, dict):
            for item in value.values():
                _walk_json_values(item, base_dir)
            return
        if isinstance(value, list):
            for item in value:
                _walk_json_values(item, base_dir)
            return
        if not isinstance(value, str):
            return

        normalized = value.replace('\\', '/').strip()
        if not normalized:
            return
        ext = os.path.splitext(normalized)[1].lower()
        if ext not in WORKSHOP_IMAGE_EXTENSIONS:
            return
        references.add(os.path.realpath(os.path.join(base_dir, normalized)))

    try:
        for root, _dirs, filenames in os.walk(folder_path):
            for filename in filenames:
                lower_name = filename.lower()
                if not (
                    lower_name.endswith('.model3.json')
                    or lower_name == 'model.json'
                    or lower_name.endswith('.model.json')
                ):
                    continue
                model_path = os.path.join(root, filename)
                try:
                    with open(model_path, 'r', encoding='utf-8') as f:
                        model_data = json.load(f)
                    _walk_json_values(model_data, root)
                except Exception:
                    continue
    except Exception:
        return references
    return references


def _score_workshop_preview_candidate(
    image_path: str,
    folder_path: str,
    character_name_hints: set[str],
    model_image_references: set[str],
) -> int:
    rel_path = os.path.relpath(image_path, folder_path)
    path_parts = Path(rel_path).parts
    lower_name = os.path.basename(image_path).lower()
    stem = os.path.splitext(os.path.basename(image_path))[0].strip()
    depth = max(0, len(path_parts) - 1)
    score = 0

    if lower_name in WORKSHOP_PREVIEW_IMAGE_NAMES:
        score += 120
    if depth == 0:
        score += 80
    else:
        score -= min(depth * 12, 48)

    if any(part.startswith('.') for part in path_parts):
        score -= 80
    if any(part.lower() in WORKSHOP_MODEL_TEXTURE_DIR_NAMES for part in path_parts[:-1]):
        score -= 120
    if os.path.realpath(image_path) in model_image_references:
        score -= 120

    if stem:
        for hint in character_name_hints:
            if stem == hint:
                score += 100
                break
            if stem in hint or hint in stem:
                score += 40
                break

    try:
        file_size = os.path.getsize(image_path)
        if file_size <= 0:
            score -= 200
        elif file_size >= 8 * 1024:
            score += 8
    except OSError:
        score -= 200

    try:
        from PIL import Image as PILImage
        with PILImage.open(image_path) as img:
            width, height = img.size
        if width < 128 or height < 128:
            score -= 80
        else:
            score += 12
    except Exception:
        score -= 160

    return score


def find_preview_image_in_folder(
    folder_path,
    character_name: str | None = None,
    character_file_stem: str | None = None,
):
    """Find the image best suited as the preview/card-face in a Workshop content directory."""
    for image_name in WORKSHOP_PREVIEW_IMAGE_NAMES:
        image_path = os.path.join(folder_path, image_name)
        if os.path.exists(image_path) and os.path.isfile(image_path):
            return image_path

    if character_name or character_file_stem:
        character_name_hints = {
            hint
            for hint in (str(character_name or '').strip(), str(character_file_stem or '').strip())
            if hint
        }
    else:
        character_name_hints = _collect_workshop_character_name_hints(folder_path)
    model_image_references = _collect_workshop_model_image_references(folder_path)
    candidates: list[tuple[int, int, str]] = []

    try:
        for root, dirs, filenames in os.walk(folder_path):
            dirs[:] = [dirname for dirname in dirs if not dirname.startswith('.')]
            for filename in filenames:
                if filename.startswith('.'):
                    continue
                ext = os.path.splitext(filename)[1].lower()
                if ext not in WORKSHOP_IMAGE_EXTENSIONS:
                    continue
                image_path = os.path.join(root, filename)
                if not os.path.isfile(image_path):
                    continue
                score = _score_workshop_preview_candidate(
                    image_path,
                    folder_path,
                    character_name_hints,
                    model_image_references,
                )
                depth = max(0, len(Path(os.path.relpath(image_path, folder_path)).parts) - 1)
                candidates.append((score, -depth, image_path))
    except Exception:
        return None

    if not candidates:
        return None

    best_score, _depth_score, best_path = max(candidates, key=lambda item: (item[0], item[1], item[2]))
    if best_score <= 0:
        return None
    return best_path


def _build_workshop_card_face_meta(item: dict) -> dict:
    workshop_author = ''
    try:
        workshop_author = str(item.get('authorName') or item.get('author') or item.get('creatorName') or '').strip()[:64]
    except Exception:
        workshop_author = ''

    now_iso = datetime.utcnow().isoformat() + 'Z'
    return {
        'author': workshop_author,
        'origin': 'steam',
        'created_at': now_iso,
        'updated_at': now_iso,
    }


def _read_card_face_origin(meta_path: Path) -> str | None:
    """Read the persisted card-face origin marker from the sidecar file."""
    try:
        if not meta_path.exists():
            return None
        with open(meta_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        origin = str(data.get('origin', '') or '').strip()
        return origin or None
    except Exception:
        return None


def _is_workshop_card_face_normalized(face_path: Path) -> bool:
    """Return True when the existing face already matches the workshop 3:4 derivative shape."""
    if not face_path.exists():
        return False

    from PIL import Image as PILImage

    try:
        with PILImage.open(face_path) as img:
            width, height = img.size
    except Exception:
        return False

    if width <= 0 or height <= 0:
        return False

    target_ratio = WORKSHOP_CARD_FACE_SIZE[0] / WORKSHOP_CARD_FACE_SIZE[1]
    current_ratio = width / height
    return abs(current_ratio - target_ratio) <= WORKSHOP_CARD_FACE_RATIO_TOLERANCE


def _should_refresh_workshop_card_face(face_path: Path, meta_path: Path) -> bool:
    """Decide whether a workshop preview is allowed to replace the current card face."""
    if not face_path.exists():
        return True

    origin = _read_card_face_origin(meta_path)
    if origin is None:
        # Without a sidecar, protect existing custom PNGs by default; a locally generated Workshop marker
        # on the card indicates an orphan from interrupted rendering and permits later retries.
        return _has_workshop_card_face_marker(face_path)

    # molili marks a card created or imported by the user through the Molili import wizard;
    # its face is user-owned just like self / imported ones.
    if origin in {'self', 'imported', 'molili'}:
        return False

    return not _is_workshop_card_face_normalized(face_path)


def _sidecars_allow_face_refresh(config_mgr, face_path: Path, meta_path: Path) -> bool:
    """Decide whether ``face_path`` can be replaced when its sidecar may be spelled differently.

    Picture and sidecar are looked up separately, so their names can differ in
    case (custom ``Yui.png`` next to a stale ``YUI.json``) and need not belong
    together. Both the sidecar spelled like the picture and the one selected for
    the character must allow the replacement; for the usual exact names they are
    the same file.
    """
    own_meta_path = config_mgr.card_face_meta_path(face_path.stem)
    return (
        _should_refresh_workshop_card_face(face_path, own_meta_path)
        and _should_refresh_workshop_card_face(face_path, meta_path)
    )


def _render_workshop_card_face_image(img):
    """Render a workshop preview into the normalized 3:4 in-app card-face layout."""
    from PIL import Image as PILImage, ImageFilter, ImageOps

    resampling = getattr(PILImage, 'Resampling', PILImage)
    lanczos = getattr(resampling, 'LANCZOS', PILImage.BICUBIC)

    working = ImageOps.exif_transpose(img).convert('RGBA')

    canvas = PILImage.new('RGBA', WORKSHOP_CARD_FACE_SIZE, (231, 245, 255, 255))
    background = ImageOps.fit(
        working,
        WORKSHOP_CARD_FACE_SIZE,
        method=lanczos,
        centering=(0.5, 0.5),
    )
    background = background.filter(ImageFilter.GaussianBlur(radius=28))
    canvas = PILImage.blend(canvas, background, 0.82)
    canvas = PILImage.alpha_composite(
        canvas,
        PILImage.new('RGBA', WORKSHOP_CARD_FACE_SIZE, (255, 255, 255, 30)),
    )

    foreground = working.copy()
    foreground.thumbnail(
        (
            max(64, WORKSHOP_CARD_FACE_SIZE[0] - WORKSHOP_CARD_FACE_PADDING * 2),
            max(64, WORKSHOP_CARD_FACE_SIZE[1] - WORKSHOP_CARD_FACE_PADDING * 2),
        ),
        resample=lanczos,
    )
    foreground = ImageOps.expand(foreground, border=8, fill=(255, 255, 255, 28))

    offset_x = (WORKSHOP_CARD_FACE_SIZE[0] - foreground.width) // 2
    offset_y = (WORKSHOP_CARD_FACE_SIZE[1] - foreground.height) // 2
    canvas.alpha_composite(foreground, (offset_x, offset_y))
    return canvas


def _has_workshop_card_face_marker(face_path: Path) -> bool:
    """Detect workshop-generated preview PNGs even if the sidecar is missing."""
    try:
        from PIL import Image as PILImage

        with PILImage.open(face_path) as img:
            return str(img.info.get(WORKSHOP_CARD_FACE_MARKER_KEY, '') or '') == WORKSHOP_CARD_FACE_MARKER_VALUE
    except Exception:
        return False


def _is_matching_workshop_character(catgirl_data: dict, item_id) -> bool:
    if not isinstance(catgirl_data, dict):
        return False

    try:
        current_item_id = str(item_id or '').strip()
        if not current_item_id:
            return False

        # Restoration recognizes legacy avatar-only bindings as well as character provenance.
        # Unsubscribe requires provenance for deletion, since a local role can wear the same avatar.
        origin_source = str(
            get_reserved(catgirl_data, 'character_origin', 'source', default='') or ''
        ).strip()
        origin_source_id = str(
            get_reserved(catgirl_data, 'character_origin', 'source_id', default='') or ''
        ).strip()
        avatar_source = str(
            get_reserved(catgirl_data, 'avatar', 'asset_source', default='') or ''
        ).strip()
        avatar_source_id = str(
            get_reserved(catgirl_data, 'avatar', 'asset_source_id', default='') or ''
        ).strip()

        return (
            origin_source == 'steam_workshop' and origin_source_id == current_item_id
        ) or (
            avatar_source == 'steam_workshop' and avatar_source_id == current_item_id
        )
    except Exception:
        return False


def _ensure_workshop_card_face_from_preview(
    config_mgr,
    chara_name: str,
    preview_image_path: str | None,
    item: dict | None = None,
) -> bool:
    """Create or refresh a workshop-derived card face from the Steam preview image."""
    if not preview_image_path or not os.path.isfile(preview_image_path):
        return False
    if not config_mgr.ensure_card_faces_directory():
        return False

    # The face may be stored under a name differing only in case (YUI.png for Yui).
    roster = roster_loader(config_mgr)
    face_path = card_face_path(config_mgr, chara_name, roster)
    meta_path = card_meta_path(config_mgr, chara_name, roster)
    if not _sidecars_allow_face_refresh(config_mgr, face_path, meta_path):
        return False

    from PIL import Image as PILImage
    from PIL import PngImagePlugin

    fd, temp_path = tempfile.mkstemp(
        prefix=f".{face_path.name}.",
        suffix=".tmp",
        dir=str(face_path.parent),
    )

    try:
        with os.fdopen(fd, 'w+b') as temp_file:
            with PILImage.open(preview_image_path) as img:
                normalized = _render_workshop_card_face_image(img)
                pnginfo = PngImagePlugin.PngInfo()
                pnginfo.add_text(WORKSHOP_CARD_FACE_MARKER_KEY, WORKSHOP_CARD_FACE_MARKER_VALUE)
                normalized.save(temp_file, format='PNG', optimize=True, pnginfo=pnginfo)
            temp_file.flush()
            os.fsync(temp_file.fileno())
        os.replace(temp_path, face_path)
        # Give the picture the exact name only now that it carries the marker: a
        # failed render must not leave it spelled unlike its sidecar. An existing
        # sidecar is not written here, so it is not moved either.
        normalize_card_asset_path(config_mgr.card_faces_dir / f"{chara_name}.png", chara_name, roster)
        if item and not meta_path.exists():
            atomic_write_json(meta_path, _build_workshop_card_face_meta(item), ensure_ascii=False, indent=2)
    except Exception:
        try:
            os.remove(temp_path)
        except FileNotFoundError:
            pass
        raise

    return True


def _ensure_workshop_card_face_meta(config_mgr, chara_name: str, item: dict) -> bool:
    """Persist sidecar metadata for workshop-generated card faces when missing."""
    if not config_mgr.ensure_card_faces_directory():
        return False

    roster = roster_loader(config_mgr)
    face_path = card_face_path(config_mgr, chara_name, roster)
    if not face_path.exists() or not _has_workshop_card_face_marker(face_path):
        return False

    if card_meta_path(config_mgr, chara_name, roster).exists():
        return False

    face_path, meta_path = normalize_card_face_files(config_mgr, chara_name, roster)
    atomic_write_json(meta_path, _build_workshop_card_face_meta(item), ensure_ascii=False, indent=2)
    return True


def _write_claimed_preview_image(
    content_folder: str,
    preview_image_path: str,
    image_bytes: bytes,
) -> None:
    """Atomically persist content-folder preview bytes under local ownership."""
    with claim_partial_writer(content_folder, purpose='上传预览图'):
        if not os.path.isdir(content_folder):
            raise _PreviewContentFolderMissing(
                '内容目录已被清理，请重新开始上传'
            )
        atomic_write_bytes(preview_image_path, image_bytes)


def _resolve_preview_staging_root(
    workshop_base: str,
    *,
    normcase_fn=None,
) -> str | None:
    """Return canonical WorkshopExport/_preview_staging only when neither segment is a redirect."""
    if not workshop_base:
        return None
    norm = normcase_fn or os.path.normcase
    resolved_base = os.path.realpath(workshop_base)
    export_dir = os.path.join(resolved_base, "WorkshopExport")
    if os.path.islink(export_dir):
        return None
    if os.path.exists(export_dir):
        if norm(os.path.realpath(export_dir)) != norm(export_dir):
            return None
    staging_root = os.path.join(export_dir, "_preview_staging")
    if os.path.islink(staging_root):
        return None
    if norm(os.path.realpath(staging_root)) != norm(staging_root):
        return None
    try:
        return _assert_workshop_path(staging_root, resolved_base)
    except PermissionError:
        return None


def _paths_overlap_by_samefile(resolved_path: str, candidate_root: str) -> bool:
    """Detect containment or equality via inode identity on case-insensitive filesystems."""
    def _has_samefile_ancestor(descendant: str, ancestor: str) -> bool:
        if not os.path.exists(ancestor):
            return False
        current = descendant
        while True:
            try:
                if os.path.exists(current) and os.path.samefile(current, ancestor):
                    return True
            except OSError:
                pass
            parent = os.path.dirname(current)
            if not parent or parent == current:
                return False
            current = parent

    return (
        _has_samefile_ancestor(resolved_path, candidate_root)
        or _has_samefile_ancestor(candidate_root, resolved_path)
    )


def _is_path_inside_preview_staging(
    path: str,
    workshop_base: str,
    *,
    normcase_fn=None,
) -> bool:
    """Return True when ``path`` resolves inside or encloses ``WorkshopExport/_preview_staging``."""
    if not path or not workshop_base:
        return False
    norm = normcase_fn or os.path.normcase
    staging_root = _resolve_preview_staging_root(workshop_base, normcase_fn=norm)
    if staging_root:
        candidate_roots = [staging_root]
    else:
        literal_staging = os.path.join(
            os.path.realpath(workshop_base),
            "WorkshopExport",
            "_preview_staging",
        )
        candidate_roots = [literal_staging]
        resolved_staging = os.path.realpath(literal_staging)
        if norm(resolved_staging) != norm(literal_staging):
            candidate_roots.append(resolved_staging)
    try:
        resolved_path = os.path.realpath(path)
    except ValueError:
        return False
    norm_path = norm(resolved_path)
    for root in candidate_roots:
        try:
            norm_root = norm(root)
            if os.path.commonpath([norm_path, norm_root]) in {norm_path, norm_root}:
                return True
        except ValueError:
            pass
        if _paths_overlap_by_samefile(resolved_path, root):
            return True
    return False


def _is_owned_preview_staging_dir(
    entry_dir: str,
    *,
    expected_preview_name: str | None = None,
) -> bool:
    """Return True only when ``entry_dir`` is an isolated upload-created preview staging dir."""
    if not entry_dir or os.path.islink(entry_dir) or not os.path.isdir(entry_dir):
        return False
    marker_path = os.path.join(entry_dir, _PREVIEW_STAGING_MARKER_FILE)
    if os.path.islink(marker_path) or not os.path.isfile(marker_path):
        return False
    try:
        with open(marker_path, "rb") as marker_fp:
            raw_marker = marker_fp.read(129)
    except OSError:
        return False
    if len(raw_marker) > 128:
        return False
    try:
        recorded_name = raw_marker.decode("utf-8").strip()
    except UnicodeDecodeError:
        return False
    allowed_preview_names = {
        f"preview{ext}" for ext in _PREVIEW_FORMAT_TO_EXTENSION.values()
    }
    if recorded_name not in allowed_preview_names:
        return False
    if expected_preview_name is not None and (
        os.path.normcase(recorded_name) != os.path.normcase(expected_preview_name)
    ):
        return False
    allowed_entry_names = {
        os.path.normcase(_PREVIEW_STAGING_MARKER_FILE),
        os.path.normcase(recorded_name),
    }
    try:
        with os.scandir(entry_dir) as entries:
            for entry in entries:
                if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                    return False
                if os.path.normcase(entry.name) not in allowed_entry_names:
                    return False
    except OSError:
        return False
    return True


def _cleanup_stale_preview_staging(
    staging_root: str,
    *,
    workshop_base: str | None = None,
    max_age_seconds: float = _PREVIEW_STAGING_TTL_SECONDS,
) -> None:
    """Best-effort pruning of abandoned preview staging directories older than TTL."""
    if not staging_root or os.path.islink(staging_root) or not os.path.isdir(staging_root):
        return
    normalized_root = os.path.normpath(staging_root)
    resolved_root = os.path.realpath(normalized_root)
    if os.path.normcase(resolved_root) != os.path.normcase(normalized_root):
        return
    if workshop_base is not None:
        expected_root = _resolve_preview_staging_root(workshop_base)
        if not expected_root or os.path.normcase(resolved_root) != os.path.normcase(expected_root):
            return
    cutoff = time.time() - max_age_seconds
    try:
        with os.scandir(resolved_root) as entries:
            for entry in entries:
                try:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                    resolved_entry = os.path.realpath(entry.path)
                    if os.path.normcase(os.path.dirname(resolved_entry)) != os.path.normcase(resolved_root):
                        continue
                    if (
                        entry.stat(follow_symlinks=False).st_mtime < cutoff
                        and _is_owned_preview_staging_dir(resolved_entry)
                    ):
                        shutil.rmtree(resolved_entry, ignore_errors=True)
                except OSError:
                    continue
    except OSError:
        return


def _cleanup_consumed_preview_staging(
    source_preview: str,
    workshop_base: str,
    *,
    content_folder: str | None = None,
) -> None:
    """Best-effort delete a consumed per-upload staging directory under _preview_staging."""
    if not source_preview or not workshop_base:
        return
    staging_root = _resolve_preview_staging_root(workshop_base)
    if not staging_root:
        return
    parent_raw = os.path.dirname(source_preview)
    if not parent_raw or os.path.islink(parent_raw):
        return
    resolved_parent = os.path.realpath(parent_raw)
    try:
        common = os.path.commonpath([resolved_parent, staging_root])
    except ValueError:
        return
    if os.path.normcase(common) != os.path.normcase(staging_root):
        return
    if os.path.normcase(resolved_parent) == os.path.normcase(staging_root):
        return
    if os.path.normcase(os.path.dirname(resolved_parent)) != os.path.normcase(staging_root):
        return
    if content_folder:
        try:
            resolved_content = os.path.realpath(content_folder)
            norm_parent = os.path.normcase(resolved_parent)
            norm_content = os.path.normcase(resolved_content)
            overlap = os.path.commonpath([norm_parent, norm_content])
            if overlap in {norm_parent, norm_content}:
                return
        except ValueError:
            pass
    if _is_owned_preview_staging_dir(
        resolved_parent,
        expected_preview_name=os.path.basename(source_preview),
    ):
        shutil.rmtree(resolved_parent, ignore_errors=True)


def _write_preview_image(
    content_folder: str | None,
    preview_image_path: str,
    image_bytes: bytes,
    *,
    workshop_base: str | None = None,
) -> None:
    """Persist preview bytes in one worker, claiming content folders only."""
    if content_folder:
        _write_claimed_preview_image(
            content_folder, preview_image_path, image_bytes
        )
    else:
        try:
            _cleanup_stale_preview_staging(
                os.path.dirname(os.path.dirname(preview_image_path)),
                workshop_base=workshop_base,
            )
        except Exception:
            pass
        staging_dir = os.path.dirname(preview_image_path)
        os.makedirs(staging_dir, exist_ok=True)
        try:
            atomic_write_bytes(
                os.path.join(staging_dir, _PREVIEW_STAGING_MARKER_FILE),
                os.path.basename(preview_image_path).encode("utf-8"),
            )
            atomic_write_bytes(preview_image_path, image_bytes)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise


@router.post('/upload-preview-image')
async def upload_preview_image(request: Request):
    """Upload a preview image, renamed to preview.* and saved into content_folder or staging."""
    form = None
    try:
        form = await request.form()
        file = form.get('file')
        content_folder = form.get('content_folder')

        if not file:
            return JSONResponse({
                "success": False,
                "error": "没有选择文件",
                "message": "请选择要上传的图片文件"
            }, status_code=400)

        allowed_types = ['image/jpeg', 'image/png', 'image/jpg']
        if file.content_type not in allowed_types:
            return JSONResponse({
                "success": False,
                "error": "文件类型不允许",
                "message": "只允许上传JPEG和PNG格式的图片"
            }, status_code=400)

        workshop_base = await get_workshop_path_async()
        resolved_workshop_base = os.path.realpath(workshop_base)

        if content_folder:
            import urllib.parse

            content_folder = urllib.parse.unquote(str(content_folder))
            if "\x00" in content_folder:
                return JSONResponse({
                    "success": False,
                    "error": "无效路径",
                    "message": "内容文件夹路径包含非法字符"
                }, status_code=400)
            if os.name == 'nt':
                content_folder = content_folder.replace('/', '\\')

            try:
                resolved_folder = _assert_workshop_path(content_folder, workshop_base)
                if (
                    os.path.normcase(resolved_folder) == os.path.normcase(resolved_workshop_base)
                    or _is_path_inside_preview_staging(resolved_folder, resolved_workshop_base)
                ):
                    raise PermissionError("cannot write directly into workshop root or preview staging")
                content_folder = resolved_folder
            except PermissionError:
                return JSONResponse({
                    "success": False,
                    "error": "权限错误",
                    "message": "指定的内容文件夹不在允许的范围内"
                }, status_code=403)

            if not os.path.exists(content_folder) or not os.path.isdir(content_folder):
                return JSONResponse({
                    "success": False,
                    "error": "目录不存在",
                    "message": "指定的内容文件夹不存在"
                }, status_code=400)
            staging_root = None
        else:
            content_folder = None
            staging_root = _resolve_preview_staging_root(resolved_workshop_base)
            if staging_root is None:
                return JSONResponse({
                    "success": False,
                    "error": "权限错误",
                    "message": "预览暂存目录不在允许的范围内"
                }, status_code=403)

        image_bytes = await _read_upload_bytes_bounded(file, MAX_PREVIEW_UPLOAD_BYTES)
        if not image_bytes or len(image_bytes) > MAX_PREVIEW_UPLOAD_BYTES:
            return JSONResponse({
                "success": False,
                "error": "文件大小无效",
                "message": "预览图片为空或超过10MB限制"
            }, status_code=400)

        try:
            detected_format = await asyncio.to_thread(_validate_preview_image_bytes, image_bytes)
        except Exception:
            return JSONResponse({
                "success": False,
                "error": "无效的图片文件",
                "message": "上传的文件不是有效的JPEG或PNG图片"
            }, status_code=400)

        file_extension = _PREVIEW_FORMAT_TO_EXTENSION.get(detected_format)
        if not file_extension:
            return JSONResponse({"success": False, "error": "文件类型不允许"}, status_code=400)

        if content_folder:
            preview_image_path = _assert_direct_preview_target(
                content_folder,
                f'preview{file_extension}',
            )
        else:
            staging_dir = _assert_workshop_path(
                os.path.join(staging_root, uuid.uuid4().hex),
                staging_root,
            )
            preview_image_path = _assert_direct_preview_target(
                staging_dir,
                f'preview{file_extension}',
            )

        await asyncio.to_thread(
            _write_preview_image,
            content_folder,
            preview_image_path,
            image_bytes,
            workshop_base=resolved_workshop_base,
        )

        return JSONResponse({
            "success": True,
            "file_path": preview_image_path,
            "message": "文件上传成功"
        })
    except (ContentFolderBusy, _PreviewContentFolderMissing) as e:
        return JSONResponse({
            "success": False,
            "error": str(e),
            "message": str(e),
        }, status_code=409)
    except PermissionError:
        return JSONResponse({
            "success": False,
            "error": "权限错误",
            "message": "指定的内容文件夹不在允许的范围内",
        }, status_code=403)
    except Exception as e:
        logger.error(f"上传预览图片时出错: {e}")
        return JSONResponse({
            "success": False,
            "error": "内部错误",
            "message": "文件上传失败"
        }, status_code=500)
    finally:
        close_form = getattr(form, "close", None)
        if callable(close_form):
            try:
                close_result = close_form()
                if inspect.isawaitable(close_result):
                    await close_result
            except Exception:
                pass
