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

"""
Live2D Router

Handles Live2D model-related endpoints including:
- Model listing
- Model configuration
- Model parameters
- Emotion mappings
- Model upload

URL convention: routes declared WITHOUT trailing slash (no ``@router.get('/')``).
See ``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (§\"No trailing slash in API URLs\") for the rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""

import asyncio
import os
import json
import pathlib
import hashlib
from collections import Counter, deque
from copy import deepcopy
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, Request, File, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from .model_file_errors import model_file_error, model_file_error_body
from .shared_state import get_config_manager
from .system_router._shared import _validate_local_mutation_request
from .workshop_router import get_subscribed_workshop_items
from contextlib import suppress

from utils.file_utils import atomic_write_json, atomic_write_json_async, read_json_async
from utils.frontend_utils import (
    _is_within,
    _resolve_workshop_search_dirs,
    find_workshop_directory_for_entry,
    find_workshop_item_by_id,
    find_workshop_item_model_file,
    is_valid_live2d_model_name as _is_valid_live2d_model_name,
    model_url_dir,
)
from utils.live2d_model_refs import is_unsafe_model_ref as _is_unsafe_model_ref
from utils.live2d_model_refs import sanitize_emotion_mapping as _sanitize_emotion_mapping
from utils.live2d_model_refs import valid_emotion_ref, workshop_ref_is_file, workshop_relative_ref, workshop_resource_key
from services.model_workshop.catalog import find_models, find_model_directory
from services.model_workshop.formats import FormatLimits, ModelFormatError, _json_object
from services.model_workshop.runtime import snapshot_for_mutation as workshop_snapshot
from services.model_workshop.paths import WorkshopError, identity
from services.model_workshop.tasks import _drain_sync
from utils.logger_config import get_module_logger
from utils.url_utils import drop_non_utf8_entries, encode_url_path, is_utf8_text
from utils.workshop_utils import get_workshop_path

router = APIRouter(prefix="/api/live2d", tags=["live2d"])


class _Live2dGuardedRoute(APIRoute):
    """Reject unauthenticated or cross-site Live2D uploads and settings writes before their body is read."""

    def get_route_handler(self):
        downstream = super().get_route_handler()

        async def guarded(request: Request):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                rejected = _validate_local_mutation_request(
                    request,
                    error_defaults={"success": False},
                )
                if rejected is not None:
                    return rejected
            return await downstream(request)

        return guarded


guarded_router = APIRouter(route_class=_Live2dGuardedRoute)

logger = get_module_logger(__name__, "Main")


# Three POSTs rewrite the same .model3.json: /model_config/{name},
# /model_config_by_id/{id}, /emotion_mapping/{name}. All read/modify/replace whole file,
# without merges; unlocked concurrent writers silently erase earlier edits. Concurrent
# os.replace on same Windows target also produces PermissionError(WinError 5).
# Thus critical section starts before read; locking writes only misses full read-to-write race.
#
# Bucket by resolved file path, not model_name/model_id: by-name/by-ID routes
# can target same file, so argument-based locks fail mutual exclusion.
#
# Why asyncio.Lock rather than threading.Lock used in similar repository fixes?
# All writers must run on event loop: true here for three async POSTs; both
# synchronous GETs in anyio thread pools no longer persist. Any writing GET requires switching
# entirely to threading.Lock + asyncio.to_thread: workers cannot acquire asyncio.Lock,
# which is not thread-safe. Mixing locks is a false fix.
# ⚠️ Cost: contended module asyncio.Lock binds to current loop. Production has one
# loop (merged single process), but contention tests must clear dictionary between cases,
# or replacement function-scoped loops raise RuntimeError on second case.
#
# Module-level locks outlive router instances: imported once, rebuilding APIRouter /
# include_router never creates another exclusion domain. Dictionary accessed only on loop thread,
# with no await between lookup/insertion, so get-or-create is atomic without extra guard.
_MODEL_CONFIG_WRITE_LOCKS: dict[str, asyncio.Lock] = {}


async def _persist_model_config(model_json_path, config, *, indent: int, workshop_attempt) -> None:
    """Write the config out without letting cancellation release the caller's lock early."""
    # to_thread cannot cancel dispatched work; thread runs through os.replace. Direct await cancellation
    # (disconnect/timeout middleware) lets async with release per-file lock as CancelledError
    # passes, while os.replace still runs; concurrent handlers can again replace
    # same target, producing WinError 5, precisely the issue this PR fixes.
    # shield contains cancellation outside writer; explicitly await completion before propagating CancelledError.
    # The managed writer also serializes with uninstall/recovery, in one worker.
    from services.model_workshop.runtime import write_managed_json
    from services.model_workshop.tasks import _drain_sync
    if await _drain_sync(lambda: write_managed_json(get_config_manager(), model_json_path, config, indent=indent, captured=workshop_attempt)):
        return
    writer = asyncio.ensure_future(
        atomic_write_json_async(model_json_path, config, ensure_ascii=False, indent=indent)
    )
    try:
        await asyncio.shield(writer)
    except asyncio.CancelledError:
        # Loop, not single wait: second cancellation (shutdown after timeout) interrupts
        # asyncio.wait too, releasing lock early. Writer thread necessarily completes,
        # so loop terminates.
        while not writer.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({writer})
        raise


def _model_config_write_lock(model_json_path: str | os.PathLike) -> asyncio.Lock:
    """Return the per-file write lock for a resolved ``.model3.json``."""
    # realpath folds junction/symlink/dot spellings; normcase folds Windows case,
    # giving every spelling of one file the same lock.
    key = os.path.normcase(os.path.realpath(os.fspath(model_json_path)))
    lock = _MODEL_CONFIG_WRITE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _MODEL_CONFIG_WRITE_LOCKS[key] = lock
    return lock


def _normalize_model_path(path: str) -> str:
    """Strip any surrounding quotes, then encode a model URL path."""
    return encode_url_path(path.strip('"'))


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _iter_live2d_search_roots() -> list[pathlib.Path]:
    """Collect candidate Live2D search root directories safely."""
    roots: list[pathlib.Path] = [pathlib.Path("static"), pathlib.Path("static") / "live2d"]
    try:
        workshop_root = get_workshop_path()
        if isinstance(workshop_root, (str, os.PathLike)):
            roots.append(pathlib.Path(workshop_root))
    except Exception:
        pass
    try:
        for ws_dir in _resolve_workshop_search_dirs():
            if isinstance(ws_dir, (str, os.PathLike)):
                roots.append(pathlib.Path(ws_dir))
    except Exception:
        pass
    try:
        config_mgr = get_config_manager()
    except Exception:
        config_mgr = None
    if config_mgr is not None:
        for attr in ("live2d_dir", "readable_live2d_dir"):
            try:
                candidate = getattr(config_mgr, attr, None)
                if isinstance(candidate, (str, os.PathLike)):
                    roots.append(pathlib.Path(candidate))
            except Exception:
                pass
        try:
            project_root = getattr(config_mgr, "project_root", None)
            if isinstance(project_root, (str, os.PathLike)):
                roots.append(pathlib.Path(project_root) / "static")
                roots.append(pathlib.Path(project_root) / "static" / "live2d")
        except Exception:
            pass
        try:
            workshop_fn = getattr(config_mgr, "get_workshop_path", None)
            if callable(workshop_fn):
                ws = workshop_fn()
                if isinstance(ws, (str, os.PathLike)):
                    roots.append(pathlib.Path(ws))
        except Exception:
            pass
    return roots


def _is_live2d_search_root(model_dir: str | os.PathLike) -> bool:
    """Return True if ``model_dir`` resolves to one of the Live2D search roots."""
    try:
        resolved_model_dir = pathlib.Path(model_dir).resolve()
    except (OSError, RuntimeError):
        return True
    for root in _iter_live2d_search_roots():
        try:
            if resolved_model_dir == root.resolve():
                return True
        except (OSError, RuntimeError):
            continue
    return False


def _resolve_safe_model_directory(model_name: str) -> tuple[str | None, str | None]:
    """Resolve a validated Live2D model directory, rejecting dot names and search roots."""
    if not _is_valid_live2d_model_name(model_name):
        return None, None
    model_dir, url_prefix = find_model_directory(model_name)
    if not model_dir or _is_live2d_search_root(model_dir):
        return None, None
    return model_dir, url_prefix


def _resolve_model_url_to_file_path(path: str, config_manager) -> Path | None:
    normalized_path = str(path or "").strip().replace("\\", "/")
    if not normalized_path:
        return None

    decoded_path = unquote(normalized_path)
    parts = [part for part in decoded_path.split("/") if part]
    if not parts:
        return None

    if parts[0] == "user_live2d":
        local_root = getattr(config_manager, "readable_live2d_dir", None) or getattr(config_manager, "live2d_dir", None)
        return Path(local_root) / Path(*parts[1:]) if local_root and len(parts) > 1 else None
    if parts[0] == "user_live2d_local":
        local_root = getattr(config_manager, "live2d_dir", None)
        return Path(local_root) / Path(*parts[1:]) if local_root and len(parts) > 1 else None
    if parts[0] == "static":
        return Path("static") / Path(*parts[1:]) if len(parts) > 1 else None
    if parts[0] == "workshop":
        roots = _workshop_url_roots()
        if not roots or len(parts) <= 1:
            return None
        relative = Path(*parts[1:])
        # /workshop serves every Steam library; use the one that holds the file.
        found = _find_workshop_url_file(relative, roots)
        return found if found is not None else Path(roots[0]) / relative
    return None


def _workshop_url_roots() -> list[str]:
    """Directories a /workshop URL can resolve to: the configured root, then the other Steam libraries."""
    roots = []
    primary = get_workshop_path()
    if primary:
        roots.append(str(primary))
    for root in _resolve_workshop_search_dirs():
        if root not in roots:
            roots.append(root)
    return roots


def _find_workshop_url_file(relative: Path, roots: list[str]) -> Path | None:
    """First existing file ``root/relative`` whose real path stays inside its root."""
    for root in roots:
        try:
            root_real = Path(root).resolve()
            candidate = (Path(root) / relative).resolve()
            if candidate.is_relative_to(root_real) and candidate.is_file():
                return candidate
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def _resolve_sync_model_file(path: str, config_manager) -> Path | None:
    """Resolve saved catalog selections through the same directory lookup as the renderer."""
    normalized = unquote(str(path or "").strip().replace("\\", "/"))
    if normalized.startswith('/'):
        if not normalized.startswith(('/user_live2d/', '/user_live2d_local/', '/static/', '/workshop/')):
            return None
        normalized = normalized[1:]
    parts = normalized.split("/")
    if not normalized or ":" in normalized or any(part in {".", ".."} for part in parts):
        return None
    if parts[0] == "workshop":
        # Every Steam library /workshop serves; each candidate stays inside its own root.
        if len(parts) <= 1:
            return None
        return _find_workshop_url_file(Path(*parts[1:]), _workshop_url_roots())
    direct = _resolve_model_url_to_file_path(path, config_manager)
    if direct is not None:
        roots = {
            'user_live2d': getattr(config_manager, 'readable_live2d_dir', None) or getattr(config_manager, 'live2d_dir', None),
            'user_live2d_local': getattr(config_manager, 'live2d_dir', None),
            'static': 'static',
        }
        root = roots.get(parts[0])
        if root is None:
            return None
        candidate = direct.resolve()
        return candidate if candidate.is_relative_to(Path(root).resolve()) and candidate.is_file() else None
    directory, _ = _resolve_safe_model_directory(parts[0])
    if not directory:
        return None
    root = Path(directory).resolve()
    relative = Path(*parts[1:]) if len(parts) > 1 else Path(parts[0] + ".model3.json")
    candidate = (root / relative).resolve()
    return candidate if candidate.is_relative_to(root) and candidate.is_file() else None


from services.chat_sync import host as _sync_host
_sync_host.install_model_file_resolver(_resolve_sync_model_file)


def _extract_local_shadow_key(path: str) -> str:
    decoded_path = unquote(str(path or "").strip().replace("\\", "/"))
    parts = [part for part in decoded_path.split("/") if part]
    if len(parts) < 3 or parts[0] not in {"user_live2d", "user_live2d_local"}:
        return ""
    return "/".join(parts[1:])


def _extract_workshop_shadow_key(path: str) -> tuple[str, bool]:
    decoded_path = unquote(str(path or "").strip().replace("\\", "/"))
    parts = [part for part in decoded_path.split("/") if part]
    if len(parts) < 3 or parts[0] != "workshop":
        return "", False
    if parts[1] == "WorkshopExport":
        if len(parts) < 5:
            return "", True
        return "/".join(parts[3:]), True
    return "/".join(parts[2:]), False


def _dedupe_live2d_models_for_display(models: list[dict]) -> list[dict]:
    config_manager = get_config_manager()
    normalized_entries: list[dict] = []
    seen_exact_paths: set[str] = set()
    local_groups: dict[tuple[str, str], list[int]] = {}
    workshop_actual_groups: dict[tuple[str, str], list[int]] = {}
    workshop_export_groups: dict[tuple[str, str], list[int]] = {}

    for model in models or []:
        if not isinstance(model, dict):
            continue

        normalized_model = deepcopy(model)
        raw_path = str(normalized_model.get("path") or "").strip()
        normalized_path = _normalize_model_path(raw_path) if raw_path else ""
        if normalized_path and normalized_path in seen_exact_paths:
            continue
        if normalized_path:
            seen_exact_paths.add(normalized_path)
            normalized_model["path"] = normalized_path

        file_path = _resolve_model_url_to_file_path(normalized_path or raw_path, config_manager)
        fingerprint = ""
        if file_path is not None and file_path.is_file():
            try:
                fingerprint = _sha256_file(file_path)
            except Exception:
                fingerprint = ""

        local_shadow_key = _extract_local_shadow_key(normalized_path or raw_path)
        workshop_shadow_key, is_workshop_export = _extract_workshop_shadow_key(normalized_path or raw_path)

        normalized_entries.append(
            {
                "model": normalized_model,
                "local_shadow_key": local_shadow_key,
                "workshop_shadow_key": workshop_shadow_key,
                "is_workshop_export": is_workshop_export,
                "fingerprint": fingerprint,
                "source_priority": 0 if local_shadow_key and str(normalized_model.get("source") or "") == "documents" else 1,
            }
        )
        entry_index = len(normalized_entries) - 1

        if local_shadow_key and fingerprint:
            local_groups.setdefault((local_shadow_key, fingerprint), []).append(entry_index)
        if workshop_shadow_key and fingerprint:
            target_groups = workshop_export_groups if is_workshop_export else workshop_actual_groups
            target_groups.setdefault((workshop_shadow_key, fingerprint), []).append(entry_index)

    filtered_indexes = set(range(len(normalized_entries)))

    for group_indexes in local_groups.values():
        if len(group_indexes) <= 1:
            continue
        best_index = min(
            group_indexes,
            key=lambda idx: (
                normalized_entries[idx]["source_priority"],
                idx,
            ),
        )
        for group_index in group_indexes:
            if group_index != best_index:
                filtered_indexes.discard(group_index)

    for shadow_group_key, export_indexes in workshop_export_groups.items():
        actual_indexes = workshop_actual_groups.get(shadow_group_key) or []
        if actual_indexes:
            for export_index in export_indexes:
                filtered_indexes.discard(export_index)
            continue
        if len(export_indexes) <= 1:
            continue
        for export_index in export_indexes[1:]:
            filtered_indexes.discard(export_index)

    return [
        normalized_entries[index]["model"]
        for index in range(len(normalized_entries))
        if index in filtered_indexes
    ]


def _upsert_model(
    models: list,
    model_name: str,
    item_id: str,
    path: str,
    source: str = 'steam_workshop',
    *,
    merge_by_name: bool = True,
) -> None:
    """
    Update an existing model by name, or append a distinct entry when requested.
    
    Args:
        models: List of model dictionaries to update
        model_name: Name of the model
        item_id: Steam workshop item ID
        path: Model path URL
        source: Model source (default: 'steam_workshop')
        merge_by_name: When False, preserve same-name variants as separate entries
    """
    if merge_by_name:
        existing_model = next((m for m in models if m['name'] == model_name), None)
        if existing_model:
            if not existing_model.get('item_id'):
                existing_model['item_id'] = item_id
                existing_model['source'] = source
            return

    display_name = model_name
    existing_names = [str(model.get('name') or '') for model in models if isinstance(model, dict)]
    if existing_names.count(model_name) >= 1:
        disambiguator = str(source or "").strip() or "variant"
        if item_id:
            disambiguator = f"{disambiguator} {item_id}"
        display_name = f"{display_name} ({disambiguator})"

    models.append({
        'name': model_name,
        'display_name': display_name,
        'path': path,
        'source': source,
        'item_id': item_id
    })


def _is_inside_model_dir(model_dir_real: str, path: str) -> bool:
    """
    Whether the real path of *path* (links resolved) stays inside *model_dir_real*,
    the real path of the model folder, checked with ``utils.frontend_utils._is_within``
    (the same boundary rule as ``find_workshop_item_model_file``): links
    pointing inside the folder keep working, entries whose real path leaves it are
    skipped. Skipped entries are logged so a missing motion or expression can be traced.
    """
    try:
        inside = _is_within(model_dir_real, os.path.realpath(path))
    except (OSError, ValueError):
        inside = False
    if not inside:
        logger.info("跳过真实路径不在模型目录内的条目: %s (模型目录: %s)", path, model_dir_real)
    return inside


def _locate_model_config(model_dir: str):
    """
    Probe *model_dir* (root) and its single-level subdirectories for a
    ``.model3.json`` file. Entries whose real path leaves *model_dir*
    (file or directory links pointing elsewhere) are skipped.

    Returns ``(actual_model_dir, model_config_file, subdir_name)`` on
    success, or ``(None, None, None)`` when nothing is found.
    """
    if not os.path.isdir(model_dir):
        return None, None, None
    model_dir_real = os.path.realpath(model_dir)

    for file in os.listdir(model_dir):
        if file.endswith('.model3.json') and _is_inside_model_dir(model_dir_real, os.path.join(model_dir, file)):
            return model_dir, file, None

    try:
        for subdir in os.listdir(model_dir):
            subdir_path = os.path.join(model_dir, subdir)
            if not os.path.isdir(subdir_path) or not _is_inside_model_dir(model_dir_real, subdir_path):
                continue
            for file in os.listdir(subdir_path):
                if file.endswith('.model3.json') and _is_inside_model_dir(model_dir_real, os.path.join(subdir_path, file)):
                    return subdir_path, file, subdir
    except Exception as e:
        logger.warning(f"检查子目录时出错: {e}")

    return None, None, None


# Error body for a config file whose real path leaves the model folder: refused, never read or written.
_OUTSIDE_MODEL_DIR_ERROR = {"success": False, "error": "模型配置文件不在模型目录内"}


def _find_model_root_file(model_dir: str, suffix: str) -> tuple[str | None, bool]:
    """
    Return ``(path, escaped)`` for the first file directly in *model_dir* whose name
    ends with *suffix* and whose real path stays inside *model_dir*.

    Candidates leaving the folder are skipped. ``escaped`` is True when nothing
    inside was found but at least one candidate was skipped for leaving the folder,
    so callers can refuse with a 4xx instead of reporting the file as missing.
    """
    model_dir_real = os.path.realpath(model_dir)
    escaped = False
    for file in os.listdir(model_dir):
        if not file.endswith(suffix):
            continue
        path = os.path.join(model_dir, file)
        if _is_inside_model_dir(model_dir_real, path):
            return path, False
        escaped = True
    return None, escaped


def _find_invalid_file_reference(data, config_dir: str, model_root_real: str) -> str | None:
    """
    Check the ``FileReferences`` a ``model_config`` POST would store. Return a short
    reason when the request is not an object, when ``Motions`` / ``Expressions`` are not
    the Cubism shape (``{group: [{"File": str, "Sound": str, ...}]}`` /
    ``[{"File": str, ...}]``; ``File`` required, ``Sound`` optional and ``null`` or ``""``
    meaning absent), or when a path would point outside the model folder; else None.
    Sections the request does not send are not stored, so they are not checked.
    """
    if not isinstance(data, dict):
        return "request is not an object"
    if 'FileReferences' not in data:
        return None
    file_refs = data['FileReferences']
    if not isinstance(file_refs, dict):
        return "FileReferences is not an object"
    entries = []
    if 'Motions' in file_refs:
        motions = file_refs['Motions']
        if not isinstance(motions, dict) or not all(isinstance(items, list) for items in motions.values()):
            return "Motions is not {group: [entry, ...]}"
        for items in motions.values():
            entries.extend(items)
    if 'Expressions' in file_refs:
        expressions = file_refs['Expressions']
        if not isinstance(expressions, list):
            return "Expressions is not a list"
        entries.extend(expressions)
    for item in entries:
        if not isinstance(item, dict):
            return "entry is not an object"
        for key in ('File', 'Sound'):
            file_path = item.get(key)
            if key == 'Sound' and file_path in (None, ''):
                continue  # Sound is optional (null / "" mean no audio); File is required
            if not isinstance(file_path, str):
                return f"{key} is not a string"
            if _is_unsafe_model_ref(file_path, config_dir, model_root_real):
                return f"{key} points outside the model folder"
    return None


def _find_invalid_emotion_mapping_reference(data, config_dir: str, model_root_real: str, *, workshop=False) -> str | None:
    """
    Check an emotion-mapping request (``{"motions": {group: [path, ...]}, "expressions": {...}}``).
    Return a short reason when a present section (an explicit ``null`` included) is not
    ``{group: [str, ...]}`` or a path would point outside the model folder; else None.
    The whole request is also stored as ``EmotionMapping``, so every path under these two
    sections is checked, not only the ones written to FileReferences; other top-level
    keys are stored as sent and are not interpreted as paths here.
    """
    if not isinstance(data, dict):
        return "request is not an object"
    for section in ('motions', 'expressions'):
        if section not in data:
            continue
        groups = data[section]
        if not isinstance(groups, dict):
            return f"{section} is not an object"
        for files in groups.values():
            if not isinstance(files, list):
                return f"{section} group is not a list"
            for file_path in files:
                if not isinstance(file_path, str):
                    return f"{section} entry is not a string"
                if not valid_emotion_ref(file_path, section, config_dir, model_root_real, workshop=workshop):
                    return f"{section} entry points outside the model folder"
    return None


# Upper bounds for the motion / expression listing walk. Links between inside folders
# are followed (alias folders are listed twice), so stacked aliases can grow the walk
# exponentially; real models stay far below both limits. The entry limit counts every
# directory entry visited (textures, sounds and skipped links included), per listing walk.
_MODEL_SCAN_MAX_DEPTH = 32
_MODEL_SCAN_MAX_ENTRIES = 10000
_MODEL_SCAN_LIMIT_ERROR = "模型目录层级或条目数量超过上限"


class _ModelScanLimitExceeded(Exception):
    """The listing walk exceeded ``_MODEL_SCAN_MAX_DEPTH`` or ``_MODEL_SCAN_MAX_ENTRIES``."""


def _search_model_files(model_root_real: str, start_dir: str, target_ext: str) -> list[str]:
    """
    List files ending with *target_ext* under *start_dir*, as slash-separated paths
    relative to *start_dir*.

    Entries whose real path leaves *model_root_real* are skipped. Links back to a
    directory on the current recursion chain (e.g. ``loop -> .``) are not entered;
    links to other inside directories are still listed, so alias folders show up
    twice. Raises ``_ModelScanLimitExceeded`` once the walk goes deeper than
    ``_MODEL_SCAN_MAX_DEPTH`` or visits more than ``_MODEL_SCAN_MAX_ENTRIES`` entries.
    """
    result: list[str] = []
    visited = 0

    def walk(directory: str, ancestors: tuple[str, ...]) -> None:
        nonlocal visited
        if len(ancestors) > _MODEL_SCAN_MAX_DEPTH:
            raise _ModelScanLimitExceeded(f"depth > {_MODEL_SCAN_MAX_DEPTH}")
        try:
            chain = ancestors + (os.path.normcase(os.path.realpath(directory)),)
            # scandir streams names, so the entry limit also bounds what is read from a huge folder.
            with os.scandir(directory) as entries:
                for entry in entries:
                    visited += 1
                    if visited > _MODEL_SCAN_MAX_ENTRIES:
                        raise _ModelScanLimitExceeded(f"entries > {_MODEL_SCAN_MAX_ENTRIES}")
                    item = entry.name
                    item_path = os.path.join(directory, item)
                    if not _is_inside_model_dir(model_root_real, item_path):
                        continue
                    if os.path.isfile(item_path):
                        if item.endswith(target_ext):
                            # Normalize forward slashes across platforms.
                            result.append(os.path.relpath(item_path, start_dir).replace('\\', '/'))
                    elif os.path.isdir(item_path):
                        if os.path.normcase(os.path.realpath(item_path)) in chain:
                            continue
                        walk(item_path, chain)
        except _ModelScanLimitExceeded:
            raise
        except Exception as e:
            logger.warning(f"搜索目录 {directory} 时出错: {e}")

    walk(start_dir, ())
    return result


@router.get("/models")
async def get_live2d_models(simple: bool = False):
    """
    Get the list of Live2D models.
    Args:
        simple: if True, return only the list of model names; if False, return full model info
    """
    try:
        # Fetch local models first.
        models = find_models()
        skipped = 0
        
        # Then Steam Workshop models.
        try:
            workshop_items_result = await get_subscribed_workshop_items()
            
            # Process response.
            if isinstance(workshop_items_result, dict) and workshop_items_result.get('success', False):
                items = workshop_items_result.get('items', [])
                
                # Iterate items, extracting installed models.
                for item in items:
                    # Use get_subscribed_workshop_items installedFolder directly; item ID comes from publishedFileId, not item_id.
                    installed_folder = item.get('installedFolder')
                    item_id = item.get('publishedFileId')
                    
                    if installed_folder and os.path.exists(installed_folder) and os.path.isdir(installed_folder) and item_id:
                        # Check installation directory for .model3.json.
                        for filename in os.listdir(installed_folder):
                            if filename.endswith('.model3.json'):
                                if not is_utf8_text(filename):
                                    skipped += 1
                                    continue
                                model_name = os.path.splitext(os.path.splitext(filename)[0])[0]
                                path_value = quote(f'/workshop/{item_id}/{filename}', safe='/')
                                logger.debug(f"添加模型路径: {path_value!r}, item_id类型: {type(item_id)}, filename类型: {type(filename)}")
                                _upsert_model(
                                    models,
                                    model_name,
                                    item_id,
                                    path_value,
                                    merge_by_name=False,
                                )
                            
                        # Check installation subdirectories.
                        for subdir in os.listdir(installed_folder):
                            subdir_path = os.path.join(installed_folder, subdir)
                            if os.path.isdir(subdir_path):
                                model_name = subdir
                                json_file = os.path.join(subdir_path, f'{model_name}.model3.json')
                                if os.path.exists(json_file):
                                    if not is_utf8_text(model_name):
                                        skipped += 1
                                        continue
                                    path_value = quote(f'/workshop/{item_id}/{model_name}/{model_name}.model3.json', safe='/')
                                    logger.debug(f"添加子目录模型路径: {path_value!r}, item_id类型: {type(item_id)}, model_name类型: {type(model_name)}")
                                    _upsert_model(
                                        models,
                                        model_name,
                                        item_id,
                                        path_value,
                                        merge_by_name=False,
                                    )
        except Exception as e:
            logger.error(f"获取创意工坊模型时出错: {e}")

        # One bad name must not empty the whole list (#3230); count only, names may be private.
        models, dropped = drop_non_utf8_entries(models)
        skipped += dropped
        if skipped:
            logger.warning(f"跳过 {skipped} 个文件名不是合法 UTF-8 的 Live2D 模型")
        # Quote valid discovery paths before deduplication so a literal "%20" stays distinct from a space.
        for model in models:
            if model.get('source') == 'workshop' and model.get('path', '').startswith('/workshop/'):
                model['path'] = quote(model['path'], safe='/')
        models = _dedupe_live2d_models_for_display(models)
        
        if simple:
            # Return model names only.
            model_names = [model["name"] for model in models]
            return {"success": True, "models": model_names}
        else:
            # Return full model information, preserving backward compatibility.
            for model in models:
                if isinstance(model, dict) and isinstance(model.get('path'), str):
                    model['path'] = _normalize_model_path(model['path'])
            return models
    except Exception as e:
        logger.error(f"获取Live2D模型列表失败: {e}")
        if simple:
            return {"success": False, "error": str(e)}
        else:
            return []

@router.get("/model_config/{model_name}")
def get_model_config(model_name: str):
    """
    Get the model3.json config of the specified Live2D model.
    """
    try:
        # Find model directory under static or user documents.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        if not model_dir or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        
        # Find .model3.json; a file whose real path leaves the model folder is refused.
        model_json_path, escaped = _find_model_root_file(model_dir, '.model3.json')
        if escaped:
            return JSONResponse(status_code=403, content=_OUTSIDE_MODEL_DIR_ERROR)

        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})
        
        with open(model_json_path, 'r', encoding='utf-8') as f:
            config_data = json.load(f)
        
        # Add missing config in memory/response only, never persist.
        #
        # Synchronous endpoint runs in anyio workers; writing converts read traffic to writes,
        # outside three POSTs' asyncio lock domain (not thread-safe, inaccessible to workers).
        # Two windows first-reading old model concurrently would os.replace same target,
        # triggering Windows PermissionError(WinError 5). POST owns persistence.
        #
        # Defaults are empty; all consumers already read optionally (get_emotion_mapping here,
        # POST setdefault), none requires disk presence; docs/api/rest/live2d.md also declares GET read-only.
        file_refs = config_data.setdefault('FileReferences', {})
        file_refs.setdefault('Motions', {})
        file_refs.setdefault('Expressions', [])

        return {"success": True, "config": config_data}
    except Exception as e:
        logger.error(f"获取模型配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@guarded_router.post("/model_config/{model_name}")
async def update_model_config(model_name: str, request: Request):
    """
    Update the model3.json config of the specified Live2D model.
    """
    try:
        data = await request.json()
        
        # Find model directory under static or user documents.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        if not model_dir or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        
        # Find .model3.json; a file whose real path leaves the model folder is refused.
        model_json_path, escaped = _find_model_root_file(model_dir, '.model3.json')
        if escaped:
            return JSONResponse(status_code=403, content=_OUTSIDE_MODEL_DIR_ERROR)

        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})
        
        # References from the request must stay inside the model folder; refuse before any read or write.
        invalid_ref = _find_invalid_file_reference(
            data, os.path.dirname(model_json_path), os.path.realpath(model_dir)
        )
        if invalid_ref is not None:
            logger.info("拒绝无效的模型文件引用: %s", invalid_ref)
            return JSONResponse(status_code=400, content={"success": False, "error": "文件引用无效或超出模型目录"})

        # Safety: modify Motions/Expressions only.
        # Lock entire read/modify/write; write-only locks let both requests read same base,
        # then last writer overwrites whole file, silently losing earlier edits.
        async with _model_config_write_lock(model_json_path):
            # Capture before the asynchronous read, not after a concurrent reinstall.
            workshop_attempt = await _drain_sync(lambda: workshop_snapshot(get_config_manager()).record_for(model_json_path))
            current_config = await read_json_async(model_json_path)

            file_refs = current_config.setdefault("FileReferences", {})
            if 'FileReferences' in data and 'Motions' in data['FileReferences']:
                file_refs['Motions'] = data['FileReferences']['Motions']

            if 'FileReferences' in data and 'Expressions' in data['FileReferences']:
                file_refs['Expressions'] = data['FileReferences']['Expressions']

            await _persist_model_config(model_json_path, current_config, indent=4, workshop_attempt=workshop_attempt)  # indent=4 preserves formatting.

        return {"success": True, "message": "模型配置已更新"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"更新模型配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


def _emotion_mapping_target(model_name: str, entry: str | None):
    """Resolve reads and writes to the same previewed entry, including a non-default Steam library."""
    if entry is not None:
        item_dir = find_workshop_directory_for_entry(model_name, entry)
        return item_dir, os.path.join(item_dir, entry) if item_dir else None, False
    model_dir, _ = _resolve_safe_model_directory(model_name)
    if not model_dir or not os.path.exists(model_dir):
        return None, None, False
    model_json_path, escaped = _find_model_root_file(model_dir, '.model3.json')
    return model_dir, model_json_path, escaped


@router.get('/emotion_mapping/{model_name}')
def get_emotion_mapping(model_name: str, entry: str | None = None):
    """
    Get the emotion mapping config of the specified Live2D model.
    """
    try:
        model_dir, model_json_path, escaped = _emotion_mapping_target(model_name, entry)
        if not model_dir:
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        if escaped:
            return JSONResponse(status_code=403, content=_OUTSIDE_MODEL_DIR_ERROR)

        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})
        
        with open(model_json_path, 'r', encoding='utf-8') as f:
            config_data = json.load(f)

        # Prefer EmotionMapping; derive from FileReferences if absent.
        emotion_mapping = config_data.get('EmotionMapping') if isinstance(config_data, dict) else None
        # A stored mapping that is not an object (a corrupted file) is ignored like a missing one.
        if not isinstance(emotion_mapping, dict) or not emotion_mapping:
            derived_mapping = {"motions": {}, "expressions": {}}
            # Unexpected shapes on disk are skipped, never a 500.
            file_refs = config_data.get('FileReferences') if isinstance(config_data, dict) else None
            if not isinstance(file_refs, dict):
                file_refs = {}

            # Derive from standard Motions structure.
            motions = file_refs.get('Motions')
            if not isinstance(motions, dict):
                motions = {}
            for group_name, items in motions.items():
                files = []
                for item in items if isinstance(items, list) else []:
                    try:
                        file_path = item.get('File') if isinstance(item, dict) else None
                        if file_path:
                            files.append(file_path.replace('\\', '/'))
                    except Exception:
                        continue
                derived_mapping["motions"][group_name] = files

            # Derive standard Expressions, grouping by Name prefixes such as happy_xxx.
            expressions = file_refs.get('Expressions')
            if not isinstance(expressions, list):
                expressions = []
            for item in expressions:
                if not isinstance(item, dict):
                    continue
                name = item.get('Name')
                if not isinstance(name, str):
                    name = ''
                file_path = item.get('File') or ''
                if not isinstance(file_path, str) or not file_path:
                    continue
                file_path = file_path.replace('\\', '/')
                # Split groups at first underscore.
                if '_' in name:
                    group = name.split('_', 1)[0]
                else:
                    # Unprefixed entries go neutral, avoiding losses.
                    group = 'neutral'
                derived_mapping["expressions"].setdefault(group, []).append(file_path)

            emotion_mapping = derived_mapping

        # Leave out what the POST would refuse, so GET -> edit -> POST always round-trips.
        emotion_mapping = _sanitize_emotion_mapping(
            emotion_mapping, os.path.dirname(model_json_path), os.path.realpath(model_dir), workshop=entry is not None
        )
        return {"success": True, "config": emotion_mapping}
    except Exception as e:
        logger.error(f"获取情绪映射配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


def _has_nonempty_mapping_files(value: object) -> bool:
    """Return True when an emotion mapping group contains at least one file entry."""
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return any(isinstance(item, str) and bool(item.strip()) for item in value)
    return False


def _match_managed_expression_group(name: str, managed_prefixes: list[str]) -> str | None:
    """Match an expression Name against managed group prefixes sorted longest-first."""
    if not name:
        return None
    for group in managed_prefixes:
        if name.startswith(f"{group}_"):
            return group
    return None


@guarded_router.post('/emotion_mapping/{model_name}')
async def update_emotion_mapping(model_name: str, request: Request, entry: str | None = None):
    """
    Update the emotion mapping config of the specified Live2D model.
    """
    def normalize_file_ref(file_path: str) -> str:
        path = file_path.replace("\\", "/")
        # Steam files contain URL references. Removing an empty segment can change the target of '..'.
        return path if entry is not None else str(pathlib.PurePosixPath(path))

    def file_key(ref: str) -> str:
        if entry is None:
            return normalize_file_ref(ref)
        return workshop_resource_key(ref) or ''

    def native_file_ref(path: str) -> str:
        # PIXI consumes literal parent segments before the browser decodes encoded dots.
        if entry is not None and '%2e' in path.lower():
            direct = workshop_relative_ref(path)
            if direct != workshop_relative_ref(path, pixi=True):
                return './' + direct if direct.startswith(' ') else direct
        return path

    def match_spellings(requested, existing, identity):
        """Reserve exact spellings, then distribute remaining spellings for each resource in order."""
        counts = Counter(existing)
        chosen = []
        for spelling in requested:
            if counts[spelling]:
                counts[spelling] -= 1
                chosen.append(spelling)
            else:
                chosen.append(None)
        remaining = {}
        for spelling in existing:
            if counts[spelling]:
                remaining.setdefault(identity(spelling), deque()).append(spelling)
                counts[spelling] -= 1
        for i, spelling in enumerate(requested):
            if chosen[i] is None:
                alternatives = remaining.get(identity(spelling))
                if alternatives:
                    chosen[i] = alternatives.popleft()
        return chosen

    def match_records(files: list[str], records: list, previous_files):
        records = [r for r in records if isinstance(r, dict) and isinstance(r.get('File'), str) and r['File'].strip()]
        paths = [normalize_file_ref(path) for path in files]
        stored = [normalize_file_ref(r['File']) for r in records]
        native = [native_file_ref(path) for path in stored]
        wanted = [native_file_ref(path) for path in paths]
        chosen = match_spellings(wanted, native, file_key)
        aligned = entry is not None and isinstance(previous_files, list) and len(previous_files) == len(records)
        # New records participate in exact matching too, just as they will on the next save.
        for path, choice in zip(wanted, chosen):
            if choice is None:
                records.append(None)
                stored.append(path)
                native.append(path)
        if None in chosen:
            chosen = match_spellings(wanted, native, file_key)

        # A PIXI rewrite can leave two records with identical File but distinct fades/names.
        # In that bucket the previous mapping retains their slot identities, including after reordering.
        existing_keys = []
        by_spelling = {}
        originals = set(stored)
        for i, record in enumerate(records):
            spelling = stored[i]
            if aligned and record is not None and isinstance(previous_files[i], str):
                previous = normalize_file_ref(previous_files[i])
                if spelling == native[i] and previous not in originals and file_key(previous) == file_key(spelling):
                    spelling = previous
            key = (native[i], spelling)
            existing_keys.append(key)
            by_spelling.setdefault(key, deque()).append(record)

        requested_keys = list(zip(chosen, paths))
        matched = match_spellings(requested_keys, existing_keys, lambda key: key[0])
        for native_path, key in zip(chosen, matched):
            yield native_path, by_spelling[key].popleft()

    try:
        data = await request.json()
        
        if not data:
            return JSONResponse(status_code=400, content={"success": False, "error": "无效的数据"})

        model_dir, model_json_path, escaped = await _drain_sync(lambda: _emotion_mapping_target(model_name, entry))
        if not model_dir:
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        if escaped:
            return JSONResponse(status_code=403, content=_OUTSIDE_MODEL_DIR_ERROR)

        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})

        # Every submitted path must stay inside the model folder; refuse the whole request
        # before any read or write (the request is also stored verbatim as EmotionMapping).
        invalid_ref = await _drain_sync(lambda: _find_invalid_emotion_mapping_reference(
            data, os.path.dirname(model_json_path), os.path.realpath(model_dir), workshop=entry is not None
        ))
        if invalid_ref is not None:
            logger.info("拒绝无效的情绪映射引用: %s", invalid_ref)
            return JSONResponse(status_code=400, content={"success": False, "error": "文件引用无效或超出模型目录"})

        # Lock entire read/modify/write as update_model_config while atomically
        # preserving existing Cubism entry metadata (FadeInTime, FadeOutTime, Sound, custom Name)
        # and unmanaged groups.
        async with _model_config_write_lock(model_json_path):
            workshop_attempt = await _drain_sync(lambda: workshop_snapshot(get_config_manager()).record_for(model_json_path))
            config_data = await read_json_async(model_json_path)

            previous_emotion_mapping = config_data.get('EmotionMapping') if isinstance(config_data, dict) else None
            previous_had_emotion_mapping = isinstance(previous_emotion_mapping, dict) and bool(previous_emotion_mapping)
            prev_motions_map = (
                previous_emotion_mapping.get('motions')
                if previous_had_emotion_mapping and isinstance(previous_emotion_mapping.get('motions'), dict)
                else {}
            )
            prev_expressions_map = (
                previous_emotion_mapping.get('expressions')
                if previous_had_emotion_mapping and isinstance(previous_emotion_mapping.get('expressions'), dict)
                else {}
            )

            # Write standard Cubism structure (FileReferences.Motions / FileReferences.Expressions).
            file_refs = config_data.setdefault('FileReferences', {})

            # Motions input: { motions: { emotion: ["motions/xxx.motion3.json", ...] }, expressions: {...} }.
            motions_input = (data.get('motions') if isinstance(data, dict) else None) or {}
            existing_motions = file_refs.get('Motions') if isinstance(file_refs.get('Motions'), dict) else {}
            motions_output = {}
            for group_name, files in motions_input.items():
                # Forbid motions in "常驻" group.
                if group_name == '常驻':
                    logger.info("忽略常驻组中的motion配置（只允许expression）")
                    continue
                raw_group = existing_motions.get(group_name)
                records = raw_group if isinstance(raw_group, list) else []
                items = []
                for path, record in match_records(files, records, prev_motions_map.get(group_name)):
                    item = dict(record) if record is not None else {}
                    item['File'] = path
                    items.append(item)
                motions_output[group_name] = items

            if previous_had_emotion_mapping:
                prev_motion_keys = set(prev_motions_map.keys())
                for group_name, orig_items in existing_motions.items():
                    if group_name == '常驻' or group_name in motions_output or group_name in prev_motion_keys:
                        continue
                    motions_output[group_name] = deepcopy(orig_items)

            file_refs['Motions'] = motions_output

            # Flatten expressions by emotion prefix, preserving metadata and unmanaged entries.
            expressions_input = (data.get('expressions') if isinstance(data, dict) else None) or {}
            existing_expressions = file_refs.get('Expressions') if isinstance(file_refs.get('Expressions'), list) else []

            prev_nonempty_expr_groups = {
                group_name
                for group_name, files in prev_expressions_map.items()
                if isinstance(group_name, str) and group_name and _has_nonempty_mapping_files(files)
            }
            input_expr_groups = {
                group_name
                for group_name, files in expressions_input.items()
                if isinstance(group_name, str) and group_name and (
                    not previous_had_emotion_mapping or _has_nonempty_mapping_files(files)
                )
            }
            managed_expression_groups = prev_nonempty_expr_groups | input_expr_groups
            # A group the caller sends as an explicit empty list while the previous mapping had
            # files in it is a user clear: untracked raw entries under its prefix go too, or the
            # runtime prefix fallback (e.g. 常驻) would bring them back with an empty mapping.
            explicitly_cleared_expr_groups = {
                group_name
                for group_name, files in expressions_input.items()
                if isinstance(group_name, str)
                and group_name in prev_nonempty_expr_groups
                and not _has_nonempty_mapping_files(files)
            }

            known_expression_groups = {
                group_name
                for group_name in (*prev_expressions_map.keys(), *expressions_input.keys())
                if isinstance(group_name, str) and group_name
            }
            known_prefixes = sorted(known_expression_groups, key=len, reverse=True)

            def _collect_group_norm_file_counts(mapping: dict) -> dict[str, Counter[str]]:
                grouped: dict[str, Counter[str]] = {}
                for group_name, files in mapping.items():
                    if not isinstance(group_name, str) or not group_name:
                        continue
                    files_iter = [files] if isinstance(files, str) else (files if isinstance(files, list) else [])
                    counts = Counter(
                        file_key(file_path)
                        for file_path in files_iter
                        if isinstance(file_path, str) and file_path.strip()
                    )
                    if counts:
                        grouped[group_name] = counts
                return grouped

            prev_group_file_counts = _collect_group_norm_file_counts(prev_expressions_map)
            input_group_file_counts = _collect_group_norm_file_counts(expressions_input)
            prev_known_prefixes = sorted(
                (group_name for group_name in prev_expressions_map.keys() if isinstance(group_name, str) and group_name),
                key=len,
                reverse=True,
            )

            prev_group_file_remaining = {
                group_name: Counter(counts)
                for group_name, counts in prev_group_file_counts.items()
            }
            ambiguous_prev_items: list[tuple[int, str, str, list[str]]] = []
            assigned_prev_group: dict[int, str] = {}
            for idx, item in enumerate(existing_expressions):
                if not isinstance(item, dict):
                    continue
                name = item.get('Name') if isinstance(item.get('Name'), str) else ''
                raw_file = item.get('File')
                norm_file = file_key(raw_file) if isinstance(raw_file, str) and raw_file.strip() else ''
                if not norm_file:
                    continue
                matching_prev = [
                    prev_group
                    for prev_group in prev_known_prefixes
                    if name.startswith(f"{prev_group}_") and norm_file in prev_group_file_counts.get(prev_group, ())
                ]
                if len(matching_prev) == 1:
                    chosen = matching_prev[0]
                    assigned_prev_group[idx] = chosen
                    if prev_group_file_remaining[chosen][norm_file] > 0:
                        prev_group_file_remaining[chosen][norm_file] -= 1
                elif len(matching_prev) > 1:
                    ambiguous_prev_items.append((idx, name, norm_file, matching_prev))

            # For entries matching multiple prefix-related prior groups that share a file,
            # let exact canonical "{group}_{base}" entries claim their longer group's quota first.
            unresolved_prev_items: list[tuple[int, str, str, list[str]]] = []
            for idx, name, norm_file, matching_prev in ambiguous_prev_items:
                base_no_ext = os.path.basename(norm_file).replace('.exp3.json', '')
                chosen = None
                for prev_group in matching_prev:
                    if name == f"{prev_group}_{base_no_ext}" and prev_group_file_remaining[prev_group][norm_file] > 0:
                        chosen = prev_group
                        break
                if chosen is not None:
                    assigned_prev_group[idx] = chosen
                    prev_group_file_remaining[chosen][norm_file] -= 1
                else:
                    unresolved_prev_items.append((idx, name, norm_file, matching_prev))

            for idx, _name, norm_file, matching_prev in unresolved_prev_items:
                chosen = next(
                    (g for g in matching_prev if prev_group_file_remaining[g][norm_file] > 0),
                    matching_prev[0],
                )
                assigned_prev_group[idx] = chosen
                if prev_group_file_remaining[chosen][norm_file] > 0:
                    prev_group_file_remaining[chosen][norm_file] -= 1

            preserved_expressions = []
            existing_by_group: dict[str, list[dict]] = {}
            for idx, item in enumerate(existing_expressions):
                if not isinstance(item, dict):
                    preserved_expressions.append(item)
                    continue
                name = item.get('Name') if isinstance(item.get('Name'), str) else ''
                raw_file = item.get('File')
                norm_file = file_key(raw_file) if isinstance(raw_file, str) and raw_file.strip() else ''

                matched_group = assigned_prev_group.get(idx)
                if matched_group is None:
                    matched_group = _match_managed_expression_group(name, known_prefixes)

                if matched_group is None or matched_group not in managed_expression_groups:
                    preserved_expressions.append(item)
                    continue
                if previous_had_emotion_mapping and (
                    not norm_file
                    or (
                        matched_group not in explicitly_cleared_expr_groups
                        and norm_file not in prev_group_file_counts.get(matched_group, ())
                        and norm_file not in input_group_file_counts.get(matched_group, ())
                    )
                ):
                    preserved_expressions.append(item)
                    continue
                if norm_file:
                    existing_by_group.setdefault(matched_group, []).append(item)

            used_expression_names: set[str] = {
                item['Name']
                for item in preserved_expressions
                if isinstance(item, dict) and isinstance(item.get('Name'), str) and item['Name']
            }
            pending_expressions: list[tuple[str, str, dict | None]] = []
            for emotion, files in expressions_input.items():
                for path, record in match_records(files, existing_by_group.get(emotion, []), prev_expressions_map.get(emotion)):
                    if record is not None:
                        record = dict(record, File=path)
                        name = record.get('Name')
                        if isinstance(name, str) and name:
                            used_expression_names.add(name)
                    pending_expressions.append((emotion, path, record))

            def _conflicts_with_longer_group(cand: str, group: str) -> bool:
                return any(
                    len(other) > len(group) and cand.startswith(f"{other}_")
                    for other in known_expression_groups
                )

            new_expressions = []
            for emotion, normalized, reused in pending_expressions:
                if reused is not None:
                    new_expressions.append(reused)
                else:
                    base = os.path.basename(file_key(normalized))
                    base_no_ext = base.replace('.exp3.json', '')
                    base_name = f"{emotion}_{base_no_ext}"
                    candidate_name = base_name
                    if candidate_name in used_expression_names or _conflicts_with_longer_group(candidate_name, emotion):
                        suffix = 2
                        while True:
                            cand = f"{base_name}_{suffix}"
                            if _conflicts_with_longer_group(cand, emotion):
                                cand = f"{emotion}_{suffix}_{base_no_ext}"
                            if cand not in used_expression_names and not _conflicts_with_longer_group(cand, emotion):
                                candidate_name = cand
                                break
                            suffix += 1
                    used_expression_names.add(candidate_name)
                    new_expressions.append({"Name": candidate_name, "File": normalized})

            file_refs['Expressions'] = preserved_expressions + new_expressions

            # Retain EmotionMapping copy for manager reads/backward compatibility.
            config_data['EmotionMapping'] = data

            # Save configuration file.
            await _persist_model_config(model_json_path, config_data, indent=2, workshop_attempt=workshop_attempt)

        logger.info(f"模型 {model_name} 的情绪映射配置已更新（已同步到 FileReferences）")
        return {"success": True, "message": "情绪映射配置已保存"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"更新情绪映射配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/model_files/{model_name}')
def get_model_files(model_name: str):
    """
    Get the motion and expression file lists of the specified Live2D model.
    """
    try:
        # Find model directory under static or user documents.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        
        if not model_dir or not os.path.exists(model_dir):
            return model_file_error_body("model_missing", f"模型 {model_name} 不存在")
        
        actual_model_dir, model_config_file, _model_name_subdir = _locate_model_config(model_dir)

        if not model_config_file:
            logger.error(
                "模型 %s 未找到 .model3.json 文件，model_dir=%s, actual_model_dir=%s",
                model_name,
                model_dir,
                actual_model_dir,
            )
            return model_file_error_body("config_missing", "模型配置文件(.model3.json)不存在", formats=".model3.json")

        # Listings stay inside the model folder: entries whose real path leaves it are skipped.
        model_root_real = os.path.realpath(model_dir)
        try:
            motion_files = _search_model_files(model_root_real, actual_model_dir, '.motion3.json')
            expression_files = _search_model_files(model_root_real, actual_model_dir, '.exp3.json')
        except _ModelScanLimitExceeded as e:
            logger.warning("模型 %s 文件扫描超过上限，已停止: %s", model_name, e)
            return {"success": False, "error": _MODEL_SCAN_LIMIT_ERROR}

        logger.debug(f"模型 {model_name} 文件统计: {len(motion_files)} 个动作文件, {len(expression_files)} 个表情文件")
        return {
            "success": True, 
            "motion_files": motion_files,
            "expression_files": expression_files
        }
    except Exception as e:
        logger.error(f"获取模型文件列表失败: {e}")
        return {"success": False, "error": str(e)}


@router.get('/model_parameters/{model_name}')
def get_model_parameters(model_name: str):
    """
    Get parameter info of the specified Live2D model (from the .cdi3.json file).
    args:
    - model_name: model name (without path or extension)
    returns:
    - success: whether the parameter info was retrieved successfully
    - parameters: parameter list; each parameter contains id, groupId and name
    - parameter_groups: parameter group list; each group contains id and name
    """
    try:
        # Find model directory.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        
        if not model_dir or not os.path.exists(model_dir):
            return {"success": False, "error": f"模型 {model_name} 不存在"}
        
        # Find .cdi3.json; a file whose real path leaves the model folder is refused.
        cdi3_file, escaped = _find_model_root_file(model_dir, '.cdi3.json')
        if escaped:
            return JSONResponse(status_code=403, content=_OUTSIDE_MODEL_DIR_ERROR)

        if not cdi3_file or not os.path.exists(cdi3_file):
            return {"success": False, "error": "未找到.cdi3.json文件"}
        
        # Read .cdi3.json.
        with open(cdi3_file, 'r', encoding='utf-8') as f:
            cdi3_data = json.load(f)
        
        # Extract parameter information.
        parameters = []
        if 'Parameters' in cdi3_data and isinstance(cdi3_data['Parameters'], list):
            for param in cdi3_data['Parameters']:
                if isinstance(param, dict) and 'Id' in param:
                    parameters.append({
                        'id': param.get('Id'),
                        'groupId': param.get('GroupId', ''),
                        'name': param.get('Name', param.get('Id'))
                    })
        
        # Extract parameter groups.
        parameter_groups = {}
        if 'ParameterGroups' in cdi3_data and isinstance(cdi3_data['ParameterGroups'], list):
            for group in cdi3_data['ParameterGroups']:
                if isinstance(group, dict) and 'Id' in group:
                    parameter_groups[group.get('Id')] = {
                        'id': group.get('Id'),
                        'name': group.get('Name', group.get('Id'))
                    }
        
        return {
            "success": True,
            "parameters": parameters,
            "parameter_groups": parameter_groups
        }
    except Exception as e:
        logger.error(f"获取模型参数信息失败: {e}")
        return {"success": False, "error": str(e)}


@guarded_router.post('/save_model_parameters/{model_name}')
async def save_model_parameters(model_name: str, request: Request):
    """
    Save model parameters to parameters.json in the model directory.
    args:
    - model_name: model name (without path or extension)
    - request: request body containing the parameter info
    """
    try:
        # Find model directory.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        
        if not model_dir or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": f"模型 {model_name} 不存在"})
        
        parameters_file = os.path.join(model_dir, 'parameters.json')
        config_mgr = get_config_manager()
        workshop_attempt = await _drain_sync(lambda: workshop_snapshot(config_mgr).record_for(parameters_file))

        # Get request-body parameters.
        body = await request.json()
        parameters = body.get('parameters', {})
        
        if not isinstance(parameters, dict):
            return JSONResponse(status_code=400, content={"success": False, "error": "参数格式错误"})
        
        # Save parameters.json; an existing entry whose real path leaves the model folder is refused.
        if os.path.lexists(parameters_file) and not _is_inside_model_dir(os.path.realpath(model_dir), parameters_file):
            return JSONResponse(status_code=403, content={"success": False, "error": "参数文件不在模型目录内"})
        from services.model_workshop.runtime import write_managed_json
        if not await _drain_sync(lambda: write_managed_json(
            config_mgr, parameters_file, parameters, captured=workshop_attempt
        )):
            await atomic_write_json_async(parameters_file, parameters, indent=2, ensure_ascii=False)
        
        logger.info(f"已保存模型参数到: {parameters_file}, 参数数量: {len(parameters)}")
        return {"success": True, "message": "参数保存成功"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"保存模型参数失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/load_model_parameters/{model_name}')
def load_model_parameters(model_name: str):
    """
    Load parameters from parameters.json in the model directory.
    args:
    - model_name: model name (without path or extension)
    returns:
    - success: whether the parameters were loaded successfully
    - parameters: loaded parameter dict
    """
    try:
        # Find model directory.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        
        if not model_dir or not os.path.exists(model_dir):
            return {"success": False, "error": f"模型 {model_name} 不存在"}
        
        # Read parameters.json.
        parameters_file = os.path.join(model_dir, 'parameters.json')
        
        if not os.path.exists(parameters_file):
            return {"success": True, "parameters": {}}  # Missing file returns empty parameters.

        # A parameters.json whose real path leaves the model folder is refused, not read.
        if not _is_inside_model_dir(os.path.realpath(model_dir), parameters_file):
            return JSONResponse(
                status_code=403,
                content={"success": False, "error": "参数文件不在模型目录内", "parameters": {}},
            )

        with open(parameters_file, 'r', encoding='utf-8') as f:
            parameters = json.load(f)
        
        if not isinstance(parameters, dict):
            return {"success": True, "parameters": {}}
        
        logger.info(f"已加载模型参数从: {parameters_file}, 参数数量: {len(parameters)}")
        return {"success": True, "parameters": parameters}
    except Exception as e:
        logger.error(f"加载模型参数失败: {e}")
        return {"success": False, "error": str(e), "parameters": {}}


@router.get("/model_config_by_id/{model_id}")
def get_model_config_by_id(model_id: str):
    """
    Get the model3.json config of the specified Live2D model.
    args:
    - model_id: model ID (from workshop.json)
    returns:
    - success: whether the config was retrieved successfully
    - config: model config dict
    """
    try:
        if not _is_valid_live2d_model_name(model_id):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})

        # Find model directory under static or user documents.
        try:
            model_dir, url_prefix = find_workshop_item_by_id(model_id)
            logger.debug(f"通过model_id {model_id} 查找模型目录: {model_dir}")
        except Exception as e:
            model_dir = ""
            logger.warning(f"通过model_id查找失败: {e}")

        if not model_dir or _is_live2d_search_root(model_dir) or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        
        # Find .model3.json (directly in the item first, then nested), inside the item only.
        model_json_path = find_workshop_item_model_file(model_dir)
        
        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})
        
        with open(model_json_path, 'r', encoding='utf-8') as f:
            config_data = json.load(f)
        
        # Add missing config in memory/response only, never persist, as get_model_config.
        # Especially urgent: previously lacked try/except, so read-only Workshop directories/CFA
        # made a read endpoint return 500 for failed writes.
        file_refs = config_data.setdefault('FileReferences', {})
        file_refs.setdefault('Motions', {})
        file_refs.setdefault('Expressions', [])

        return {"success": True, "config": config_data}
    except Exception as e:
        logger.error(f"获取模型配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@guarded_router.post("/model_config_by_id/{model_id}")
async def update_model_config_by_id(model_id: str, request: Request):
    """
    Update the model3.json config of the specified Live2D model.
    args:
    - model_id: model ID (from workshop.json)
    - request: request body containing the updated config
    returns:
    - success: whether the config was updated successfully
    - config: updated model config dict
    """
    try:
        if not _is_valid_live2d_model_name(model_id):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})

        data = await request.json()
        
        # Find model directory under static or user documents.
        try:
            model_dir, url_prefix = find_workshop_item_by_id(model_id)
            logger.debug(f"通过model_id {model_id} 查找模型目录: {model_dir}")
        except Exception as e:
            model_dir = ""
            logger.warning(f"通过model_id查找失败: {e}")

        if not model_dir or _is_live2d_search_root(model_dir) or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型目录不存在"})
        
        # Find .model3.json (directly in the item first, then nested), inside the item only.
        model_json_path = find_workshop_item_model_file(model_dir)
        
        if not model_json_path or not os.path.exists(model_json_path):
            return JSONResponse(status_code=404, content={"success": False, "error": "模型配置文件不存在"})
        
        # References from the request must stay inside the model folder; refuse before any read or write.
        invalid_ref = _find_invalid_file_reference(
            data, os.path.dirname(model_json_path), os.path.realpath(model_dir)
        )
        if invalid_ref is not None:
            logger.info("拒绝无效的模型文件引用: %s", invalid_ref)
            return JSONResponse(status_code=400, content={"success": False, "error": "文件引用无效或超出模型目录"})

        # Safety: modify Motions/Expressions only, locking entire read/modify/write,
        # symmetric with update_model_config. Resolved-file lock keys let by-name/by-ID
        # routes share one lock for the same Workshop model.
        async with _model_config_write_lock(model_json_path):
            # Capture before the asynchronous read, not after a concurrent reinstall.
            workshop_attempt = await _drain_sync(lambda: workshop_snapshot(get_config_manager()).record_for(model_json_path))
            current_config = await read_json_async(model_json_path)

            file_refs = current_config.setdefault("FileReferences", {})
            if 'FileReferences' in data and 'Motions' in data['FileReferences']:
                file_refs['Motions'] = data['FileReferences']['Motions']

            if 'FileReferences' in data and 'Expressions' in data['FileReferences']:
                file_refs['Expressions'] = data['FileReferences']['Expressions']

            await _persist_model_config(model_json_path, current_config, indent=4, workshop_attempt=workshop_attempt)  # indent=4 preserves formatting.

        return {"success": True, "message": "模型配置已更新"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"更新模型配置失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


def _include_shared_workshop_files(item_dir, entry, motion_files, expression_files):
    """Add existing sibling-directory assets declared by this entry without listing another model."""
    limits = FormatLimits()
    try:
        with open(os.path.join(item_dir, entry), 'rb') as handle:
            model = _json_object(handle.read(limits.json_bytes + 1), entry, limits)
    except (OSError, ModelFormatError):
        return  # Keep the ordinary directory listing when optional declarations cannot be read.

    refs = model.get('FileReferences')
    mapping = model.get('EmotionMapping')
    config_dir = os.path.dirname(os.path.join(item_dir, entry))
    for section, suffix, listing in (('Motions', '.motion3.json', motion_files),
                                     ('Expressions', '.exp3.json', expression_files)):
        declarations = refs.get(section) if isinstance(refs, dict) else None
        groups = list(declarations.values()) if isinstance(declarations, dict) else [declarations]
        emotions = mapping.get(section.lower()) if isinstance(mapping, dict) else None
        if isinstance(emotions, dict):
            groups.extend(emotions.values())
        checked = set()
        shared = {}
        for group in groups:
            if isinstance(group, str):
                group = [group]
            if not isinstance(group, list):
                continue
            for record in group:
                ref = record.get('File') if isinstance(record, dict) else record
                if not isinstance(ref, str) or not ref.lower().endswith(suffix):
                    continue
                relative = workshop_relative_ref(ref)
                if not relative.startswith('../') or ref in checked:
                    continue
                checked.add(ref)
                if len(checked) > _MODEL_SCAN_MAX_ENTRIES:
                    raise _ModelScanLimitExceeded("too many shared resource references")
                key = workshop_resource_key(ref)
                if key and workshop_ref_is_file(ref, config_dir, item_dir) and key not in shared:
                    shared[key] = relative
        listing.extend(sorted(shared.values()))


@router.get('/model_files_by_id/{model_id}')
def get_model_files_by_id(model_id: str, entry: str | None = None):
    """
    Get the motion and expression file lists of the specified Live2D model.
    args:
    - model_id: model ID (from workshop.json)
    - entry: optional item-relative path of the loaded model3.json file
    returns:
    - success: whether the file lists were retrieved successfully
    - motion_files: motion file list
    - expression_files: expression file list
    """
    try:
        # Reject invalid model_id directly.
        if not _is_valid_live2d_model_name(model_id) or model_id.lower() == 'undefined':
            logger.warning("接收到无效的model_id请求，返回失败")
            return model_file_error_body("model_missing", "无效的模型ID")
        
        # Try model lookup by model_id.
        model_dir = None
        url_prefix = None
        
        # First try Workshop item_id.
        try:
            if entry is None:
                model_dir, url_prefix = find_workshop_item_by_id(model_id)
            else:
                model_dir, url_prefix = find_workshop_directory_for_entry(model_id, entry), '/workshop'
            if model_dir and _is_live2d_search_root(model_dir):
                model_dir = None
            logger.debug(f"通过model_id {model_id} 查找模型目录: {model_dir}")
        except Exception as e:
            logger.warning(f"通过model_id查找失败: {e}")
        # An explicit entry must resolve in its own item before any by-name fallback.
        found_by_item_id = bool(model_dir and os.path.exists(model_dir))
        if entry is not None and not found_by_item_id:
            return model_file_error_body("config_missing", "未找到模型配置文件(.model3.json)", formats=".model3.json")
        
        # If model_id yields no valid directory, fall back treating it as model_name.
        if not model_dir or not os.path.exists(model_dir):
            logger.info(f"尝试将 {model_id} 作为模型名称回退查找")
            try:
                model_dir, url_prefix = _resolve_safe_model_directory(model_id)
                logger.debug(f"作为模型名称查找的目录: {model_dir}")
            except Exception as e:
                logger.warning(f"作为模型名称查找失败: {e}")
        
        # Additional error checks.
        if not model_dir:
            logger.error("获取模型目录失败: 目录路径为空")
            return model_file_error_body("invalid_path", "获取模型目录失败: 无效的路径")
            
        if not os.path.exists(model_dir):
            logger.warning(f"模型目录不存在: {model_dir}")
            return model_file_error_body("model_missing", "模型不存在")

        if found_by_item_id:
            # ID-only previews use the card default. Restored models list resources beside their saved file.
            chosen = os.path.join(model_dir, entry) if entry is not None else find_workshop_item_model_file(model_dir)
            if chosen:
                actual_model_dir, model_config_file = os.path.split(chosen)
                subdir = os.path.relpath(actual_model_dir, model_dir)
                model_name_subdir = None if subdir == os.curdir else subdir.replace(os.sep, '/')
            else:
                actual_model_dir, model_config_file, model_name_subdir = None, None, None
        else:
            actual_model_dir, model_config_file, model_name_subdir = _locate_model_config(model_dir)

        if not model_config_file:
            logger.warning(f"未找到模型 {model_id} 的 .model3.json 文件: {model_dir}")
            return model_file_error_body("config_missing", "未找到模型配置文件(.model3.json)", formats=".model3.json")
        
        # Listings stay inside the model folder: entries whose real path leaves it are skipped.
        model_root_real = os.path.realpath(model_dir)
        try:
            motion_files = _search_model_files(model_root_real, actual_model_dir, '.motion3.json')
            expression_files = _search_model_files(model_root_real, actual_model_dir, '.exp3.json')
            if found_by_item_id and url_prefix == '/workshop' and model_name_subdir:
                # The manager's initial preview asks by item ID before it knows the card's entry.
                _include_shared_workshop_files(model_dir, f'{model_name_subdir}/{model_config_file}', motion_files, expression_files)
        except _ModelScanLimitExceeded as e:
            logger.warning("模型 %s 文件扫描超过上限，已停止: %s", model_id, e)
            return {"success": False, "error": _MODEL_SCAN_LIMIT_ERROR}

        # Build model-config URL.
        model_config_url = None
        if url_prefix:
            # URL path of model_dir under the mount that serves it.
            if found_by_item_id and url_prefix == '/workshop':
                # By-id lookups return <library root>/<item_id>.
                url_dir = model_id
            else:
                # By-name fallback (or the by-id /static fallback, static/<model_id>):
                # the same rule as find_model_config_file, e.g. <item_id>/<model_name>
                # under /workshop or <mod folder>/<model_name> under /user_mods.
                url_dir = model_url_dir(model_dir, url_prefix, model_id)
            # Keep any subfolder the config file sits in.
            relative_config = '/'.join(filter(None, (model_name_subdir, model_config_file)))
            model_config_url = quote(f"{url_prefix}/{url_dir}/{relative_config}", safe='/')
            logger.debug(f"为模型 {model_id} 构建的配置URL: {model_config_url} (模型子目录: {model_name_subdir})")
        
        logger.debug(f"文件统计: {len(motion_files)} 个动作文件, {len(expression_files)} 个表情文件")
        return {
            "success": True, 
            "motion_files": motion_files,
            "expression_files": expression_files,
            "model_config_url": model_config_url
        }
    except Exception as e:
        logger.error(f"获取模型文件列表失败: {e}")
        return {"success": False, "error": str(e)}


# Steam Workshop management API routes.
# Ensure route registered correctly.

def _is_windows() -> bool:
    """Return True when running on Windows."""
    return os.name == "nt"


def _sanitize_live2d_upload_relpath(raw_filename: str | None) -> pathlib.PurePosixPath | None:
    """Validate and sanitize a multipart upload filename into a relative POSIX path."""
    if not isinstance(raw_filename, str) or not raw_filename:
        return None
    windows = _is_windows()
    if "\x00" in raw_filename or (windows and ":" in raw_filename):
        return None
    if raw_filename.startswith(("/", "\\")):
        return None
    normalized = raw_filename.replace("\\", "/")
    parts = normalized.split("/")
    if not parts:
        return None
    for part in parts:
        if part in ("", ".", ".."):
            return None
        if windows and any(ch in part for ch in '<>:"|?*'):
            return None
    return pathlib.PurePosixPath(*parts)


async def _run_cancellation_safe_io(func, *args, **kwargs):
    """Run blocking filesystem I/O in a worker and wait for it before propagating cancellation."""
    task = asyncio.ensure_future(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({task})
        raise


async def _write_staged_upload_bytes(target_file_path: pathlib.Path, content: bytes) -> None:
    """Write staged upload bytes without letting cancellation exit TemporaryDirectory early."""
    await _run_cancellation_safe_io(target_file_path.write_bytes, content)


@guarded_router.post('/upload_model')
async def upload_live2d_model(files: list[UploadFile] = File(...)):
    """Upload a Live2D model to the user documents directory."""
    import shutil
    import tempfile
    
    target_model_dir = None
    created_target = None

    def reserve_target():
        nonlocal created_target
        # Atomic creation is the ownership proof: a concurrent publication wins
        # with FileExistsError and must never enter this upload's cleanup.
        target_model_dir.mkdir(parents=True, exist_ok=False)
        created_target = identity(target_model_dir)

    def cleanup_owned_target():
        # A rejected upload never owns the old directory. A replacement with a
        # different identity also belongs to somebody else, even at this path.
        if created_target is not None and identity(target_model_dir) == created_target:
            shutil.rmtree(target_model_dir)
            return True
        return False
    try:
        if not files:
            return model_file_error("no_file", "没有上传文件")
        
        # Create temporary directory for uploaded files.
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = pathlib.Path(temp_dir)
            resolved_temp = temp_path.resolve()
            
            # Save all uploads there, preserving directory layout.
            for file in files:
                rel_path = _sanitize_live2d_upload_relpath(file.filename)
                if rel_path is None:
                    return model_file_error("invalid_path", "非法文件路径")
                
                target_file_path = temp_path / rel_path
                resolved_target = target_file_path.resolve()
                if not resolved_target.is_relative_to(resolved_temp) or resolved_target == resolved_temp:
                    return model_file_error("invalid_path", "非法文件路径")
                target_file_path.parent.mkdir(parents=True, exist_ok=True)
                if not target_file_path.resolve().is_relative_to(resolved_temp):
                    return model_file_error("invalid_path", "非法文件路径")
                
                # Save file via asyncio.to_thread to avoid blocking the event loop.
                content = await file.read()
                await _write_staged_upload_bytes(target_file_path, content)
            
            # Recursively find .model3.json in temp directory.
            model_json_files = await _run_cancellation_safe_io(lambda: list(temp_path.rglob('*.model3.json')))
            
            if not model_json_files:
                return model_file_error("config_missing", "未找到.model3.json文件", formats=".model3.json")
            
            if len(model_json_files) > 1:
                return model_file_error("multiple_models", "上传的文件中包含多个.model3.json文件", formats=".model3.json")
            
            model_json_file = model_json_files[0]
            
            # Determine model root, parent of .model3.json.
            model_root_dir = model_json_file.parent
            if model_root_dir.resolve() == resolved_temp:
                return model_file_error("needs_folder", "模型文件必须位于模型子目录中")
            model_name = model_root_dir.name
            if not _is_valid_live2d_model_name(model_name):
                return model_file_error("invalid_name", "非法模型名称", name=model_name)
            
            # Get user-documents live2d directory.
            config_mgr = get_config_manager()
            config_mgr.ensure_live2d_directory()
            user_live2d_dir = config_mgr.live2d_dir
            
            # Target directory.
            target_model_dir = user_live2d_dir / model_name
            resolved_user_dir = user_live2d_dir.resolve()
            resolved_target_dir = target_model_dir.resolve()
            if (
                not resolved_target_dir.is_relative_to(resolved_user_dir)
                or resolved_target_dir == resolved_user_dir
            ):
                return model_file_error("invalid_path", "非法模型路径")
            # A missing entrypoint can be an unfinished managed publication;
            # the legacy residue cleanup must never claim that directory.
            from services.model_workshop.runtime import reject_managed_upload
            await _drain_sync(lambda: reject_managed_upload(config_mgr, target_model_dir))
            
            # Existing target: error or overwrite; choose error here.
            if target_model_dir.exists():
                # Check valid model file; absent means empty residue, automatically clean.
                has_valid_model = await _run_cancellation_safe_io(
                    lambda: any(target_model_dir.rglob('*.model3.json'))
                )
                if has_valid_model:
                    return model_file_error("already_exists", f"模型 {model_name} 已存在，请先删除或重命名现有模型", name=model_name)
                else:
                    logger.info(f"清理残留的无效模型目录: {target_model_dir}")
                    await _run_cancellation_safe_io(shutil.rmtree, target_model_dir, ignore_errors=True)

            # Copy model root to user-documents live2d directory.
            await _drain_sync(reserve_target)
            await _drain_sync(lambda: shutil.copytree(model_root_dir, target_model_dir, dirs_exist_ok=True))

            # After upload iterate all *.motion3.json files,
            # empty Segments=[] for official whitelist and model-declared .model3.json LipSync parameters.
            # Covers official/model-declared lip sync while ignoring undeclared custom names, avoiding false matches.
            def _strip_uploaded_motion_lipsync_curves() -> None:
                import json as _json

                # Official mouth/lip-sync whitelist, covering common and official names thoroughly.
                # Only mouth shape, phoneme A/I/U/E/O, jaw/lip movement parameters;
                # explicitly exclude head/body/expression parameters, e.g. ParamAngleZ/ParamAngleX.
                official_mouth_params = {
                    # Five basic phonemes A/I/U/E/O.
                    'ParamA', 'ParamI', 'ParamU', 'ParamE', 'ParamO',
                    # Common mouth vertical/open/shape parameters.
                    'ParamMouthUp', 'ParamMouthDown', 'ParamMouthOpen', 'ParamMouthOpenY',
                    'ParamMouthForm', 'ParamMouthX', 'ParamMouthY', 'ParamMouthSmile', 'ParamMouthPucker',
                    'ParamMouthStretch', 'ParamMouthShrug', 'ParamMouthLeft', 'ParamMouthRight',
                    'ParamMouthCornerUpLeft', 'ParamMouthCornerUpRight',
                    'ParamMouthCornerDownLeft', 'ParamMouthCornerDownRight',
                    # Lip-related (some models/official extensions).
                    'ParamLipA', 'ParamLipI', 'ParamLipU', 'ParamLipE', 'ParamLipO', 'ParamLipThickness',
                    # Jaw (some models control lip sync through jaw).
                    'ParamJawOpen', 'ParamJawForward', 'ParamJawLeft', 'ParamJawRight',
                    # Other lip-sync parameters, conservatively included.
                    'ParamMouthAngry', 'ParamMouthAngryLine'
                }

                # Read .model3.json Groups IDs where Name=="LipSync" and Target=="Parameter".
                model_declared_mouth_params = set()
                try:
                    local_model_json = target_model_dir / model_json_file.name
                    if local_model_json.exists():
                        with open(local_model_json, 'r', encoding='utf-8') as mf:
                            try:
                                model_cfg = _json.load(mf)
                                groups = model_cfg.get('Groups') if isinstance(model_cfg, dict) else None
                                if isinstance(groups, list):
                                    for grp in groups:
                                        try:
                                            if not isinstance(grp, dict):
                                                continue
                                            # Consider official LipSync groups targeting Parameter only.
                                            if grp.get('Name') == 'LipSync' and grp.get('Target') == 'Parameter':
                                                ids = grp.get('Ids') or []
                                                for pid in ids:
                                                    if isinstance(pid, str) and pid:
                                                        model_declared_mouth_params.add(pid)
                                        except Exception:
                                            continue
                            except Exception:
                                # Parse failure means no groups found; continue official whitelist.
                                pass
                except Exception:
                    pass

                # Merge official/model-declared whitelists.
                mouth_param_whitelist = set(official_mouth_params)
                mouth_param_whitelist.update(model_declared_mouth_params)

                for motion_path in target_model_dir.rglob('*.motion3.json'):
                    try:
                        with open(motion_path, 'r', encoding='utf-8') as mf:
                            try:
                                motion_data = _json.load(mf)
                            except Exception:
                                # Skip non-JSON/parse failures.
                                continue

                        modified = False
                        curves = motion_data.get('Curves') if isinstance(motion_data, dict) else None
                        if isinstance(curves, list):
                            for curve in curves:
                                try:
                                    if not isinstance(curve, dict):
                                        continue
                                    cid = curve.get('Id')
                                    if not cid:
                                        continue
                                    # Exact whitelist matches only, avoiding fuzzy false positives.
                                    if cid in mouth_param_whitelist:
                                        # Clear Segments if present.
                                        if 'Segments' in curve and curve['Segments']:
                                            curve['Segments'] = []
                                            modified = True
                                except Exception:
                                    continue

                        if modified:
                            try:
                                atomic_write_json(motion_path, motion_data, ensure_ascii=False, indent=4)
                                logger.info(f"已清除口型参数：{motion_path}")
                            except Exception:
                                # Log write failures without blocking upload.
                                logger.exception(f"写入 motion 文件失败: {motion_path}")
                    except Exception:
                        continue

            try:
                await _drain_sync(_strip_uploaded_motion_lipsync_curves)
            except Exception:
                logger.exception("处理 motion 文件时发生错误")
            
            logger.info(f"成功上传Live2D模型: {model_name} -> {target_model_dir}")
            
            return JSONResponse(content={
                "success": True,
                "message": f"模型 {model_name} 上传成功",
                "model_name": model_name,
                "model_path": str(target_model_dir)
            })
            
    except Exception as e:
        # Clean only the directory atomically reserved by this request.
        try:
            if await _drain_sync(cleanup_owned_target):
                logger.info(f"已清理导入失败的残留目录: {target_model_dir}")
        except Exception as cleanup_err:
            logger.warning(f"清理导入失败的残留目录时出错: {cleanup_err}")
        if isinstance(e, WorkshopError):
            return JSONResponse(status_code=409, content={"success": False, "error_code": str(e),
                # Keep the old upload response contract for older clients.
                "error": "Model Workshop rejected this upload; check the installation state and try again."})
        logger.error(f"上传Live2D模型失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


def _upload_file_model_directory(model_name: str, entry: str | None):
    """Resolve the directory that owns motions/expressions for this upload target."""
    if entry is not None:
        # Catalog rows can name the root model while the preview shows the card default.
        item_dir = find_workshop_directory_for_entry(model_name, entry)
        if not item_dir:
            return None
        model_dir = os.path.dirname(os.path.join(item_dir, entry))
        if not model_dir or not os.path.isdir(model_dir):
            return None
        if not _is_within(item_dir, model_dir):
            return None
        return model_dir
    model_dir, _url_prefix = _resolve_safe_model_directory(model_name)
    return model_dir if model_dir and os.path.exists(model_dir) else None


@guarded_router.post('/upload_file/{model_name}')
async def upload_file_to_model(
    model_name: str, file: UploadFile = File(...), file_type: str = "motion", entry: str | None = None
):
    """
    Upload a single motion or expression file to the specified model.
    args:
    - model_name: model name (without path or extension), or Workshop item ID with entry
    - file: uploaded file object
    - file_type: file type, must be "motion" or "expression"
    - entry: optional Workshop model3.json path relative to the item root
    """
    try:
        if not _is_valid_live2d_model_name(model_name):
            if file:
                await file.close()
            return model_file_error("invalid_name", "非法模型名称", name=model_name)

        if not file:
            return model_file_error("no_file", "没有上传文件")
        
        # File-size limit, e.g. 50MB.
        MAX_UPLOAD_SIZE = 50 * 1024 * 1024
        chunk_size = 64 * 1024
        file_content = bytearray()
        try:
            while True:
                chunk = await file.read(chunk_size)
                if not chunk:
                    break
                file_content.extend(chunk)
                if len(file_content) > MAX_UPLOAD_SIZE:
                    return model_file_error(
                        "too_large",
                        f"文件过大，最大允许 {MAX_UPLOAD_SIZE // (1024*1024)}MB",
                        max_mb=MAX_UPLOAD_SIZE // (1024 * 1024),
                    )
        finally:
            await file.close()
        
        # Validate file type/JSON format.
        filename = file.filename
        if file_type == "motion":
            if not filename or not filename.lower().endswith('.motion3.json'):
                return model_file_error("wrong_format", "动作文件必须是.motion3.json格式", formats=".motion3.json")
            target_subdir = "motions"
        elif file_type == "expression":
            if not filename or not filename.lower().endswith('.exp3.json'):
                return model_file_error("wrong_format", "表情文件必须是.exp3.json格式", formats=".exp3.json")
            target_subdir = "expressions"
        else:
            return model_file_error("wrong_format", "无效的文件类型，必须是motion或expression", formats=".motion3.json, .exp3.json")
        
        # Validate JSON.
        try:
            json.loads(file_content.decode('utf-8'))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return model_file_error("invalid_json", "文件内容不是有效的 JSON 格式")

        # Find model directory.
        model_dir = _upload_file_model_directory(model_name, entry)
        if not model_dir:
            return model_file_error("model_missing", "模型目录不存在", status_code=404)

        resolved_model_dir = pathlib.Path(model_dir).resolve()
        target_dir = pathlib.Path(model_dir) / target_subdir
        if target_dir.is_symlink() or (target_dir.exists() and not target_dir.is_dir()):
            return model_file_error("invalid_path", "非法目标目录")
        resolved_target_dir = target_dir.resolve()
        if not resolved_target_dir.is_relative_to(resolved_model_dir) or resolved_target_dir == resolved_model_dir:
            return model_file_error("invalid_path", "非法目标目录")

        # Basename only, avoiding traversal.
        safe_filename = pathlib.Path(filename.replace("\\", "/")).name
        if (
            not safe_filename
            or safe_filename in {".", ".."}
            or "\x00" in safe_filename
            or (_is_windows() and any(ch in safe_filename for ch in '<>:"|?*'))
        ):
            return model_file_error("invalid_name", "非法文件名", name=safe_filename)

        target_file_path = target_dir / safe_filename
        resolved_target_file = target_file_path.resolve()
        if (
            target_file_path.is_symlink()
            or not resolved_target_file.is_relative_to(resolved_model_dir)
            or not resolved_target_file.is_relative_to(resolved_target_dir)
        ):
            return model_file_error("invalid_path", "非法文件路径")

        def _write_exclusive(path_obj: pathlib.Path, data: bytes) -> None:
            with open(path_obj, 'xb') as f:
                f.write(data)

        try:
            from services.model_workshop.runtime import write_managed_blob
            managed = await _drain_sync(
                lambda: write_managed_blob(get_config_manager(), target_file_path, file_content)
            )
            if not managed:
                target_dir.mkdir(parents=True, exist_ok=True)
                resolved_target_dir = target_dir.resolve()
                if (
                    target_dir.is_symlink()
                    or not resolved_target_dir.is_relative_to(resolved_model_dir)
                    or resolved_target_dir == resolved_model_dir
                ):
                    return model_file_error("invalid_path", "非法目标目录")
                await _run_cancellation_safe_io(_write_exclusive, target_file_path, bytes(file_content))
        except FileExistsError:
            return model_file_error("already_exists", f"文件 {safe_filename} 已存在", name=safe_filename)
        
        logger.info(f"成功上传{file_type}文件到模型 {model_name}: {safe_filename}")
        
        return JSONResponse(content={
            "success": True,
            "message": f"文件 {safe_filename} 上传成功",
            "filename": safe_filename,
            "file_path": str(target_file_path.relative_to(model_dir))
        })
        
    except Exception as e:
        logger.exception(f"上传文件失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/open_model_directory/{model_name}')
def open_model_directory(model_name: str):
    """
    Open the directory of the specified Live2D model.
    args:
    - model_name: model name (without path or extension)
    """
    try:
        import sys
        # Find model directory.
        model_dir, url_prefix = _resolve_safe_model_directory(model_name)
        
        if not model_dir or not os.path.exists(model_dir):
            return JSONResponse(status_code=404, content={"success": False, "error": f"模型目录不存在: {model_dir}"})
        
        # Open Windows directory with os.startfile.
        if os.name == 'nt':  # Windows
            os.startfile(model_dir)
        elif os.name == 'posix':  # macOS or Linux
            import subprocess
            subprocess.Popen(['open', model_dir]) if sys.platform == 'darwin' else subprocess.Popen(['xdg-open', model_dir])
        
        return {"success": True, "message": f"已打开模型目录: {model_dir}", "directory": model_dir}
    except Exception as e:
        logger.error(f"打开模型目录失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.delete('/model/{model_name}')
def delete_model(model_name: str):
    """
    Delete the specified Live2D model.
    args:
    - model_name: model name (without path or extension)
    """
    try:
        if not _is_valid_live2d_model_name(model_name):
            return model_file_error("invalid_name", "非法模型名称", name=model_name)

        from services.model_workshop import runtime as model_workshop
        config_mgr = get_config_manager()
        # Find model directory.
        model_dir, _url_prefix = _resolve_safe_model_directory(model_name)
        
        # If find_model_directory fails, search user-import directory directly as deletion fallback.
        if not model_dir or not os.path.exists(model_dir):
            try:
                config_mgr.ensure_live2d_directory()
                fallback_dir = config_mgr.live2d_dir / model_name
                if fallback_dir.exists():
                    # Validate strict non-root containment against traversal.
                    fallback_real = os.path.realpath(str(fallback_dir))
                    live2d_real = os.path.realpath(str(config_mgr.live2d_dir))
                    if (
                        os.path.commonpath([fallback_real, live2d_real]) == live2d_real
                        and os.path.normcase(fallback_real) != os.path.normcase(live2d_real)
                    ):
                        model_dir = str(fallback_dir)
                        _url_prefix = '/user_live2d'
                        logger.info(f"通过降级路径找到用户模型: {model_dir}")
            except Exception as e:
                logger.warning(f"降级查找用户模型时出错: {e}")
        
        if not model_dir or not os.path.exists(model_dir):
            state = model_workshop.snapshot_for_mutation(config_mgr)
            captured = state.mutation_record_for(config_mgr.live2d_dir / model_name, missing=True)
            if captured is not None:
                return model_workshop.remove_managed_model(config_mgr, captured)
            return model_file_error("model_missing", f"模型 {model_name} 不存在", status_code=404)
        
        # Only user-imported models deletable, never builtins.
        is_user_model = False
        _model_in_readonly_dir = False  # CFA: model inside protected read-only directory.

        # Check user documents, including CFA fallback/original Documents.
        try:
            config_mgr.ensure_live2d_directory()
            model_dir_real = os.path.realpath(model_dir)

            # Check writable live2d_dir, possibly AppData fallback.
            user_live2d_dir = os.path.realpath(str(config_mgr.live2d_dir))
            try:
                common = os.path.commonpath([user_live2d_dir, model_dir_real])
                if common == user_live2d_dir and os.path.normcase(model_dir_real) != os.path.normcase(user_live2d_dir):
                    is_user_model = True
            except ValueError:
                pass

            # CFA: also check original Documents live2d.
            if not is_user_model:
                readable_live2d = config_mgr.readable_live2d_dir
                if readable_live2d:
                    readable_live2d_real = os.path.realpath(str(readable_live2d))
                    try:
                        common = os.path.commonpath([readable_live2d_real, model_dir_real])
                        if common == readable_live2d_real and os.path.normcase(model_dir_real) != os.path.normcase(readable_live2d_real):
                            is_user_model = True
                            _model_in_readonly_dir = True  # Inside CFA-protected read-only directory.
                    except ValueError:
                        pass
        except Exception as e:
            logger.warning(f"检查用户模型目录时出错: {e}")

        if not is_user_model:
            return model_file_error("builtin_protected", "只能删除用户导入的模型，无法删除内置模型", status_code=403)

        # CFA: protected model cannot be deleted.
        if _model_in_readonly_dir:
            return model_file_error(
                "protected_folder",
                f"模型 {model_name} 位于受Windows安全策略保护的目录中，无法自动删除。请在文件资源管理器中手动删除: {model_dir}",
                status_code=403,
                name=model_name,
                folder=str(model_dir),
            )

        # A trusted managed directory uses the same delete intent, under the
        # installation lifecycle lock. No prefix-based claim or second uninstall API.
        captured = model_workshop.snapshot_for_mutation(config_mgr).mutation_record_for(model_dir)
        if captured is not None:
            return model_workshop.remove_managed_model(config_mgr, captured)

        # Recheck path existence before the ordinary fallback.
        if not os.path.exists(model_dir):
            logger.info(f"模型目录不存在，视为已删除: {model_name}")
            return {"success": True, "message": f"模型 {model_name} 已成功删除"}

        # Recursively delete model directory.
        import shutil
        shutil.rmtree(model_dir, ignore_errors=True)

        # Verify deletion succeeded.
        if os.path.exists(model_dir):
            logger.warning(f"删除后文件夹仍存在: {model_dir}，可能被占用或权限不足")
            return model_file_error("delete_failed", f"删除模型失败，文件夹仍存在: {model_dir}", status_code=500, folder=str(model_dir))
        else:
            logger.info(f"已删除Live2D模型: {model_name}")
            return {"success": True, "message": f"模型 {model_name} 已成功删除"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"删除模型失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/user_models')
def get_user_models():
    """
    Get the list of user-imported models.
    """
    try:
        user_models = []
        
        # Get user-documents Live2D models.
        # CFA-aware: scan writable and original Documents paths.
        try:
            config_mgr = get_config_manager()
            config_mgr.ensure_live2d_directory()
            readable_live2d = config_mgr.readable_live2d_dir

            # Build scan list: (directory path, URL prefix).
            _scan_dirs = []
            if readable_live2d:
                # CFA: original Documents uses /user_live2d; writable fallback /user_live2d_local.
                _scan_dirs.append((str(readable_live2d), '/user_live2d'))
                docs_live2d_dir = str(config_mgr.live2d_dir)
                if docs_live2d_dir != str(readable_live2d):
                    _scan_dirs.append((docs_live2d_dir, '/user_live2d_local'))
            else:
                # Normal case.
                _scan_dirs.append((str(config_mgr.live2d_dir), '/user_live2d'))

            existing_keys = set()
            for scan_dir, url_prefix in _scan_dirs:
                if not os.path.exists(scan_dir):
                    continue
                found_dirs = set()  # Record directories recognized as valid models.
                for root, dirs, files in os.walk(scan_dir):
                    for file in files:
                        if file.endswith('.model3.json'):
                            model_name = os.path.basename(root)
                            # Deduplicate by (model_name, url_prefix),
                            # avoiding same-name models overwriting across CFA directories.
                            dedup_key = (model_name, url_prefix)
                            if dedup_key in existing_keys:
                                dirs[:] = []
                                break
                            existing_keys.add(dedup_key)
                            rel_path = os.path.relpath(root, scan_dir)
                            # Normalize '.' to empty string to avoid '/user_live2d/./' paths
                            if rel_path == '.':
                                rel_path_posix = ''
                            else:
                                rel_path_posix = pathlib.Path(rel_path).as_posix()
                            # Build path without duplicate slash
                            if rel_path_posix:
                                path = f'{url_prefix}/{rel_path_posix}/{file}'
                            else:
                                path = f'{url_prefix}/{file}'
                            # Record top-level directory name.
                            top_dir = rel_path.split(os.sep)[0] if rel_path != '.' else model_name
                            found_dirs.add(top_dir)
                            user_models.append({
                                'name': model_name,
                                'path': path,
                                'source': 'user_documents'
                            })
                            # Prune deeper traversal after finding a .model3.json
                            dirs[:] = []
                
                # Find incomplete top-level directories lacking .model3.json.
                # Usually failed-import residue; list for user deletion.
                for item in os.listdir(scan_dir):
                    item_path = os.path.join(scan_dir, item)
                    if os.path.isdir(item_path) and item not in found_dirs:
                        user_models.append({
                            'name': item,
                            'path': '',
                            'source': 'user_documents',
                            'broken': True
                        })
        except Exception as e:
            logger.warning(f"扫描用户文档模型目录时出错: {e}")

        # Scan user-imported VRM models.
        try:
            config_mgr = get_config_manager()
            config_mgr.ensure_vrm_directory()
            vrm_dir = config_mgr.vrm_dir
            if vrm_dir.exists():
                for vrm_file in vrm_dir.iterdir():
                    # Any letter case, like the VRM upload check ('Foo.VRM'); folders
                    # and dangling links are skipped as in the VRM model list.
                    if vrm_file.suffix.lower() != '.vrm':
                        continue
                    try:
                        if not vrm_file.is_file():
                            continue
                    except OSError:
                        # Type cannot be checked (e.g. EACCES on Python 3.11): skip
                        # this entry and keep scanning the rest.
                        continue
                    user_models.append({
                        'name': vrm_file.stem,
                        'path': f'/user_vrm/{vrm_file.name}',
                        'source': 'user_documents',
                        'type': 'vrm'
                    })
        except Exception as e:
            logger.warning(f"扫描用户VRM模型目录时出错: {e}")

        user_models, skipped = drop_non_utf8_entries(user_models)
        if skipped:
            logger.warning(f"跳过 {skipped} 个文件名不是合法 UTF-8 的用户模型")
        return {"success": True, "models": user_models}
    except Exception as e:
        logger.error(f"获取用户模型列表失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


router.include_router(guarded_router)


# ---------------------------------------------------------------------------
# Expression labelling for the face layer (static/live2d/face/neko-face-adapter.js).
# Expression files whose names say nothing ("exp_03", "F07") are rendered on the
# client and sent here once per model; the configured image-capable model says
# which emotion each one shows. The client caches the result per model.

_EXPRESSION_LABEL_SYSTEM = (
    "你在给 Live2D 二次元角色的「表情文件」打标签。第 1 张图是这个角色的默认脸（参照），后面每张是同一个角色套上某个表情文件后的样子。"
    "只比较和参照图的不同（眼睛、眉毛、嘴、脸颊、脸上的符号如泪滴 / 爱心 / 星星 / 汗 / 黑线、手势、道具）。"
    "对每张表情图给出：emotion（只能从 joy, amuse, affection, shy, sad, anger, sulk, surprise, fear, worry, doubt, weary, excite, sleepy, tease, dizzy, neutral, gesture, costume 里选一个；"
    "只是换衣服 / 发型 / 颜色 / 道具摆设、脸没变化的选 costume；只是手势动作的选 gesture）、intensity（0~1，表情多强烈）、what（10 个字以内说你看到的变化）。"
    "只输出 JSON：{\"图片标签\": {\"emotion\": ..., \"intensity\": ..., \"what\": ...}, ...}，不要别的文字。"
)
_EXPRESSION_LABEL_MAX_IMAGE = 2_800_000
_EXPRESSION_LABEL_PREFIXES = ("data:image/jpeg;base64,", "data:image/png;base64,")


def _expression_label_content(images) -> list[dict]:
    """Validate the request and build the multimodal user message (raises ValueError)."""
    if not isinstance(images, list) or not 2 <= len(images) <= 4:
        raise ValueError("images must hold 2-4 items")
    content: list[dict] = [{"type": "text", "text": "按说明给后面每张表情图打标签。"}]
    for i, item in enumerate(images, 1):
        if not isinstance(item, dict):
            raise ValueError("bad image item")
        url = str(item.get("data_url") or "")
        if not url.startswith(_EXPRESSION_LABEL_PREFIXES) or len(url) > _EXPRESSION_LABEL_MAX_IMAGE:
            raise ValueError("bad image data")
        content.append({"type": "text", "text": f"图 {i}：{str(item.get('label') or '')[:64]}"})
        content.append({"type": "image_url", "image_url": {"url": url}})
    return content


@router.post("/label_expressions")
async def label_expressions(request: Request):
    # Spends model quota: takes the shared local-mutation token.
    rejected = _validate_local_mutation_request(request, error_defaults={"ok": False})
    if rejected is not None:
        return rejected
    try:
        body = await request.json()
        content = _expression_label_content((body or {}).get("images"))
    except Exception as exc:  # malformed JSON or images
        return JSONResponse({"ok": False, "reason": str(exc)[:120] or "bad request"}, status_code=400)

    from utils.legacy_vision import (
        ChatModelImageUnsupported,
        aresolve_image_model,
        is_image_unsupported_error,
        run_image_call,
    )
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async
    from utils.token_tracker import llm_call_context, set_call_type

    try:
        choice = await aresolve_image_model(get_config_manager())
        if not choice.config or not str(choice.config.get("model") or "").strip():
            return JSONResponse({"ok": False, "reason": "no image-capable model configured"})

        async def _call(cfg):
            set_call_type("expression_label")
            llm = await create_chat_llm_async(
                cfg["model"],
                cfg.get("base_url") or None,
                cfg.get("api_key") or None,
                provider_type=cfg.get("provider_type") or None,
                api_protocol=cfg.get("api_protocol") or None,
                max_retries=0,
                max_completion_tokens=800,
                timeout=60,
            )
            with llm_call_context("vision"):
                async with llm:
                    # Fixed instructions plus at most four bounded images (validated above).
                    return await llm.ainvoke([  # noqa: LLM_INPUT_BUDGET
                        SystemMessage(content=_EXPRESSION_LABEL_SYSTEM),
                        HumanMessage(content=content),
                    ])

        reply = await run_image_call(choice, _call, where="live2d expression label")
        return JSONResponse({"ok": True, "text": str(getattr(reply, "content", "") or "")})
    except Exception as exc:  # never echo config or keys, only the error type
        logger.warning("expression labelling failed: %s", type(exc).__name__)
        if isinstance(exc, ChatModelImageUnsupported) or is_image_unsupported_error(exc):
            # The page tells the user once; timeouts and network errors are not worth a notice.
            return JSONResponse({"ok": False, "reason": "image_unsupported"})
        return JSONResponse({"ok": False, "reason": type(exc).__name__})
