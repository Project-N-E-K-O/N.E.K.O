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

"""Live2D/MMD model binding endpoints: current model resolution,
l2d update, touch set, lighting and MMD settings.

Split out of the former monolithic ``main_routers/characters_router.py``.
"""

from ._card_identity import legacy_card_identity, legacy_delete_receipt
from ._shared import logger, router
from ._temporary_profiles import protect_model_selection
from .voice_providers import _config_value_is_enabled

import asyncio
from copy import deepcopy
import re
import os
import math
import stat
from urllib.parse import quote, unquote, urlparse
from fastapi import Request
from fastapi.responses import JSONResponse
from ..shared_state import (
    get_config_manager,
    get_init_one_catgirl,
)
from utils.asyncio_retirement import await_completion_with_cancel, await_retirement
from utils.character_memory import character_config_mutation_lock
from utils.config_manager import (
    get_character_uid,
    get_reserved,
    set_reserved,
)
from utils.frontend_utils import (
    resolve_workshop_live2d_binding,
    find_workshop_directory_for_entry,
    find_workshop_item_by_id,
    find_workshop_item_model_file,
    model_url_dir,
)
from utils.live2d_model_refs import workshop_ref_is_file, workshop_relative_ref
from services.model_workshop.catalog import find_models, find_model_directory
from utils.url_utils import encode_url_path
from utils.cloudsave_runtime import MaintenanceModeError
from services.model_workshop.paths import WorkshopError
from services.model_workshop.runtime import require_url
from services.model_workshop.tasks import _drain_sync
from config import (
    DEFAULT_LIVE2D_MODEL_NAME,
)


async def _finish_catgirl_runtime_refresh(
    name: str,
    *,
    apply_runtime: bool,
    cancelled: bool,
) -> bool:
    """Refresh one character's runtime state after a saved config change before propagating cancellation."""
    refreshed = False
    try:
        if apply_runtime:
            init_one_catgirl = get_init_one_catgirl()
            if init_one_catgirl:
                await await_retirement(init_one_catgirl(name, is_new=False))
                refreshed = True
    except Exception as exc:
        if cancelled:
            logger.warning("取消后刷新角色 %s 运行时配置失败: %s", name, exc, exc_info=exc)
            raise asyncio.CancelledError from exc
        raise
    if cancelled:
        raise asyncio.CancelledError
    return refreshed


def _derive_live2d_model_name(model_ref: str) -> str:
    raw_ref = str(model_ref or "").strip()
    if not raw_ref:
        return ""
    parsed_ref = urlparse(raw_ref)
    is_http_url = parsed_ref.scheme in {"http", "https"} and bool(parsed_ref.netloc)
    model_ref_source = parsed_ref.path if is_http_url and parsed_ref.path else raw_ref
    normalized_ref = model_ref_source.strip().replace("\\", "/")
    if not normalized_ref:
        return ""
    if normalized_ref.endswith(".model3.json"):
        parts = [part for part in normalized_ref.split("/") if part]
        if len(parts) >= 2:
            return parts[-2]
        filename = parts[-1] if parts else normalized_ref
        return filename[:-len(".model3.json")]
    return normalized_ref.rsplit("/", 1)[-1]


def _normalize_live2d_catalog_path(model_path: str) -> str:
    normalized_path = str(model_path or "").strip().replace("\\", "/")
    if not normalized_path:
        return ""
    if normalized_path.startswith("/workshop/"):
        parts = [part for part in normalized_path.split("/") if part]
        return "/".join(parts[2:]) if len(parts) >= 3 else ""
    for prefix in ("/user_live2d/", "/user_live2d_local/", "/static/"):
        if normalized_path.startswith(prefix):
            return normalized_path[len(prefix):]
    return normalized_path.lstrip("/")


def _is_same_live2d_catalog_model_path(candidate_path: str, target_path: str) -> bool:
    candidate_normalized = _normalize_live2d_catalog_path(candidate_path)
    target_normalized = _normalize_live2d_catalog_path(target_path)
    if not candidate_normalized or not target_normalized:
        return False
    if candidate_normalized == target_normalized:
        return True
    candidate_tail = "/".join(candidate_normalized.split("/")[-2:])
    target_tail = "/".join(target_normalized.split("/")[-2:])
    return bool(candidate_tail and candidate_tail == target_tail)


def _derive_live2d_asset_source(model_path: str) -> str:
    normalized_path = str(model_path or "").strip().replace("\\", "/")
    if normalized_path.startswith(("http://", "https://")):
        return "manual_external"
    if normalized_path.startswith("/workshop/"):
        return "steam_workshop"
    if normalized_path.startswith("/static/"):
        return "builtin"
    if normalized_path.startswith(("/user_live2d/", "/user_live2d_local/")):
        return "local_imported"
    return ""


def _derive_model_asset_binding(model_path: str, *, item_id: str = "") -> tuple[str, str]:
    normalized_path = str(model_path or "").strip().replace("\\", "/")
    normalized_item_id = str(item_id or "").strip()

    if not normalized_item_id and normalized_path.startswith("/workshop/"):
        parts = normalized_path.split("/")
        if len(parts) >= 3:
            normalized_item_id = str(parts[2] or "").strip()

    if normalized_item_id or normalized_path.startswith("/workshop/"):
        return "steam_workshop", normalized_item_id
    if normalized_path.startswith(("/user_live2d/", "/user_live2d_local/", "/user_vrm/", "/user_mmd/")):
        return "local_imported", ""
    if normalized_path.startswith(("http://", "https://")):
        return "manual_external", ""
    if normalized_path.startswith("/static/") or (normalized_path and not normalized_path.startswith("/")):
        return "builtin", ""
    return "", ""


def _normalize_live2d_idle_animation(value, *, workshop_id=None, model_entry=None):
    """Validate a Live2D idle motion without touching the model binding."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, 'live2d_idle_animation 必须是字符串或 null'

    idle_animation = value.strip()
    if not idle_animation:
        return None, None

    # Canonicalize URL encoding before validation so encoded separators and
    # traversal segments cannot bypass the checks. Decode repeatedly to cover
    # values that would otherwise be decoded by more than one URL layer.
    try:
        for _ in range(3):
            decoded_idle_animation = unquote(idle_animation, errors='strict')
            if decoded_idle_animation == idle_animation:
                break
            idle_animation = decoded_idle_animation
    except UnicodeDecodeError:
        return None, 'Live2D待机动作路径包含无效URL编码'
    if re.search(r'%[0-9A-Fa-f]{2}', idle_animation):
        return None, 'Live2D待机动作路径包含过多层URL编码'

    idle_animation = idle_animation.replace('\\', '/')
    if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', idle_animation):
        return None, 'Live2D待机动作路径不能包含URL方案'
    if any(part == '..' for part in idle_animation.split('/')):
        # Nested Workshop models may share motions within their installed item.
        # Keep the URL spelling used by the picker when saving an existing shared file.
        ref = value.strip()
        if workshop_id and isinstance(model_entry, str) and ref.lower().endswith('.motion3.json'):
            relative = workshop_relative_ref(ref)
            if relative.startswith('../'):
                prefix = f'/workshop/{workshop_id}/'
                if model_entry.startswith(prefix):
                    model_entry = unquote(model_entry[len(prefix):])
                item_dir = find_workshop_directory_for_entry(str(workshop_id), model_entry)
                if item_dir:
                    config_dir = os.path.dirname(os.path.join(item_dir, model_entry))
                    if workshop_ref_is_file(ref, config_dir, item_dir):
                        return relative, None
        return None, 'Live2D待机动作路径不能包含路径遍历（..）'
    if idle_animation.startswith('/'):
        return None, 'Live2D待机动作路径必须是相对路径，不能是绝对路径'
    if not idle_animation.lower().endswith('.motion3.json'):
        return None, 'Live2D待机动作必须是 .motion3.json 文件'
    return idle_animation, None


def _get_persisted_avatar_model_type(catgirl: dict) -> str:
    """Resolve the active persisted model type for partial avatar updates."""
    model_type = str(
        get_reserved(
            catgirl,
            'avatar',
            'model_type',
            default='',
            legacy_keys=('model_type',),
        )
        or ''
    ).strip().lower()
    if model_type == 'vrm':
        return 'live3d'
    if model_type in {'live2d', 'live3d', 'pngtuber'}:
        return model_type

    pngtuber_idle = get_reserved(
        catgirl,
        'avatar',
        'pngtuber',
        'idle_image',
        default='',
        legacy_keys=('pngtuber_idle_image',),
    )
    if pngtuber_idle:
        return 'pngtuber'
    vrm_path = get_reserved(
        catgirl,
        'avatar',
        'vrm',
        'model_path',
        default='',
        legacy_keys=('vrm',),
    )
    mmd_path = get_reserved(
        catgirl,
        'avatar',
        'mmd',
        'model_path',
        default='',
        legacy_keys=('mmd',),
    )
    if vrm_path or mmd_path:
        return 'live3d'
    return 'live2d'


def _fallback_workshop_item_id(url_dir: str, model_file_path: str) -> str:
    """Item id to report for a /workshop model found by name, or '' (blocking; run in a thread).

    The frontend loads the model files with /api/live2d/model_files_by_id/<item_id>, so
    the id must make that lookup pick this very file. The candidate is the item folder
    (first segment of url_dir); it is reported only if the by-id choice
    (find_workshop_item_by_id + find_workshop_item_model_file, as model_files_by_id uses)
    is model_file_path. Otherwise (stale saved id, or another model of the same item
    would win) no id is reported and the frontend looks the model up by name.
    """
    candidate_id = url_dir.split('/', 1)[0]
    try:
        item_dir, _ = find_workshop_item_by_id(candidate_id)
        chosen = find_workshop_item_model_file(item_dir) if item_dir else None
        if chosen and os.path.realpath(chosen) == os.path.realpath(model_file_path):
            return candidate_id
    except Exception as e:
        logger.debug(f"按物品ID核对回退模型失败: {e}")
    return ''


def _find_live2d_model_catalog_entry(
    all_models: list[dict],
    *,
    model_name: str = "",
    model_path: str = "",
    asset_source: str = "",
    item_id: str = "",
):
    normalized_name = str(model_name or "").strip()
    normalized_path = _normalize_live2d_catalog_path(model_path)
    normalized_source = str(asset_source or "").strip().lower()
    normalized_item_id = str(item_id or "").strip()

    if normalized_item_id:
        item_matches = [
            model
            for model in all_models
            if str(model.get("item_id") or "").strip() == normalized_item_id
        ]
        item_name_matches = item_matches
        if normalized_name:
            item_name_matches = [
                model
                for model in item_matches
                if str(model.get("name") or "").strip() == normalized_name
            ]

        if normalized_path:
            strict_candidates = item_name_matches if item_name_matches else item_matches
            strict_item_match = next(
                (
                    model
                    for model in strict_candidates
                    if _is_same_live2d_catalog_model_path(
                        str(model.get("path") or "").strip().replace("\\", "/"),
                        normalized_path,
                    )
                ),
                None,
            )
            if strict_item_match is not None:
                return strict_item_match

        if len(item_name_matches) == 1:
            return item_name_matches[0]
        if len(item_matches) == 1:
            return item_matches[0]

    if normalized_path:
        expected_prefixes: tuple[str, ...] = ()
        if normalized_source == "builtin":
            expected_prefixes = ("/static/",)
        elif normalized_source in {"local", "local_imported"}:
            expected_prefixes = ("/user_live2d/", "/user_live2d_local/")
        elif normalized_source == "steam_workshop":
            expected_prefixes = ("/workshop/",)

        for model in all_models:
            candidate_path = str(model.get("path") or "").strip().replace("\\", "/")
            if expected_prefixes and not candidate_path.startswith(expected_prefixes):
                continue
            if _is_same_live2d_catalog_model_path(candidate_path, normalized_path):
                return model

    if normalized_name:
        return next(
            (model for model in all_models if str(model.get("name") or "").strip() == normalized_name),
            None,
        )

    return None


def _has_invalid_3d_model_path(path: str) -> bool:
    if path.startswith("/workshop/"):
        # Dots inside a Steam filename are ordinary characters; only a parent component traverses.
        return ".." in unquote(path).replace("\\", "/").split("/")
    return ".." in path


def _resolve_live2d_model_binding(model_identifier: str, *, item_id: str = "") -> tuple[str, str, str]:
    normalized_model = str(model_identifier or "").strip().replace("\\", "/")
    normalized_item_id = str(item_id or "").strip()
    workshop_url = re.fullmatch(r"/workshop/([0-9]+)/(.+\.model3\.json)", normalized_model)
    if workshop_url:
        # The manager sends the file it actually previewed. A catalog row for the
        # same item may name another model, so never substitute it on an exact save.
        selected_id, encoded_entry = workshop_url.groups()
        entry = unquote(encoded_entry)
        if ((normalized_item_id and selected_id != normalized_item_id)
                or not find_workshop_directory_for_entry(selected_id, entry)):
            raise WorkshopError("model_market_steam_changed")
        require_url(get_config_manager(), normalized_model, for_binding=True)
        return entry, selected_id, "steam_workshop"

    live2d_name = _derive_live2d_model_name(normalized_model)

    resolved_model_path = _normalize_live2d_catalog_path(normalized_model)
    if not resolved_model_path and live2d_name:
        resolved_model_path = f"{live2d_name}/{live2d_name}.model3.json"

    resolved_source = "steam_workshop" if normalized_item_id else (_derive_live2d_asset_source(normalized_model) or "local_imported")
    resolved_source_id = normalized_item_id
    binding_model_path = normalized_model or resolved_model_path
    input_url_encoded = normalized_model.startswith("/") or bool(urlparse(normalized_model).scheme)
    binding_url_encoded = input_url_encoded

    # Keep external links bound to their original locations; do not rebind them to local or Workshop directories.
    if resolved_source == "manual_external":
        # Absolute loopback URLs still refer to protected local resources.
        require_url(get_config_manager(), normalized_model, for_binding=True)
        return normalized_model or resolved_model_path, resolved_source_id, resolved_source

    try:
        all_models = find_models()
        matching_model = _find_live2d_model_catalog_entry(
            all_models,
            model_name=live2d_name,
            model_path=normalized_model,
            asset_source=resolved_source,
            item_id=normalized_item_id,
        )
        if matching_model is not None:
            matched_path = str(matching_model.get("path") or "").strip().replace("\\", "/")
            binding_model_path = matched_path or binding_model_path
            if matched_path:
                binding_url_encoded = False  # Discovery supplies filesystem spellings.
            resolved_model_path = _normalize_live2d_catalog_path(matched_path) or resolved_model_path
            resolved_source = _derive_live2d_asset_source(matched_path) or resolved_source
            resolved_source_id = normalized_item_id or str(matching_model.get("item_id") or "").strip()
    except WorkshopError:
        raise
    except Exception as exc:
        logger.debug("解析 Live2D 模型绑定时查找模型目录失败: %s", exc)

    # Keep unavailable results outside the catalog compatibility fallback.
    require_url(get_config_manager(), normalized_model, url_encoded=input_url_encoded)
    # Apply ownership checks to the resolved target: a bare name may have
    # resolved to an unrelated builtin/Steam model in the existing catalog.
    # The persisted spelling drops URL prefixes; retain the source-qualified
    # identity for this check, including legacy Steam name + item_id bindings.
    if resolved_source == "steam_workshop" and resolved_source_id:
        binding_model_path = f"/workshop/{resolved_source_id}/{resolved_model_path}"
        binding_url_encoded = False
    require_url(get_config_manager(), binding_model_path, for_binding=True, url_encoded=binding_url_encoded)
    return resolved_model_path, resolved_source_id, resolved_source


def _infer_pngtuber_metadata_from_idle(idle_path: str, *, strict: bool = False) -> str:
    parts = [part for part in idle_path.split('/') if part]
    if len(parts) < 3:
        return ''
    source_prefix = parts[0]
    model_folder = parts[1]
    if model_folder in ('.', '..') or ':' in model_folder:
        return ''
    try:
        config_manager = get_config_manager()
        if source_prefix == 'user_pngtuber':
            library = config_manager.pngtuber_dir
        elif source_prefix == 'static':
            library = config_manager.project_root / 'static'
        elif source_prefix == 'workshop':
            library = config_manager.workshop_dir
        else:
            return ''
        # Retry probes and saves share this lookup. Resolve the directory first
        # so a redirected model never triggers sibling lookups outside its library.
        library = library.resolve()
        root = (library / model_folder).resolve()
        if not root.is_relative_to(library) or root == library:
            return ''
    except Exception:
        if strict:
            raise
        return ''
    for filename in (
        'metadata.pngtube-remix.json',
        'metadata.pngtuber-plus.json',
        'metadata.json',
    ):
        try:
            candidate = (root / filename).resolve()
            if not candidate.is_relative_to(library):
                continue
            is_file = stat.S_ISREG(candidate.stat().st_mode)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RuntimeError):
            if strict:
                raise
            continue
        if is_file:
            return f'/{source_prefix}/{model_folder}/{filename}'
    return ''


@router.get('/catgirl/{name}/pngtuber_metadata')
async def get_pngtuber_metadata_for_retry(name: str, idle_image: str = ''):
    # Pin the same sibling path the PUT will use, before a receipt can be lost.
    # Older clients request the saved image without a query parameter.
    cards = (await get_config_manager().aload_characters()).get('猫娘') or {}
    card = cards.get(name)
    if not isinstance(card, dict):
        return JSONResponse({'success': False}, status_code=404)
    config = get_reserved(card, 'avatar', 'pngtuber', default={}, legacy_keys=('pngtuber',))
    saved_idle = config.get('idle_image') if isinstance(config, dict) else ''
    idle = str(idle_image or saved_idle or '').strip().replace('\\', '/')
    if not idle or '..' in idle or not idle.startswith(('/user_pngtuber/', '/static/', '/workshop/')):
        return JSONResponse({'success': False}, status_code=409)
    try:
        metadata = await asyncio.to_thread(_infer_pngtuber_metadata_from_idle, idle, strict=True)
    except (OSError, ValueError, RuntimeError):
        return JSONResponse({'success': False}, status_code=503)
    return JSONResponse({'success': True, 'idle_image': idle, 'metadata': metadata},
                        headers={'Cache-Control': 'no-store'})


@router.get('/current_live2d_model')
async def get_current_live2d_model(catgirl_name: str = "", item_id: str = ""):
    """Get Live2D model info for the specified or current character.

    Args:
        catgirl_name: character name
        item_id: optional item ID to directly specify the model
    """
    try:
        characters = await get_config_manager().aload_characters()
    except Exception as e:
        logger.error(f"获取角色Live2D模型失败: {e}")
        return JSONResponse(content={'success': False, 'error': str(e)})
    return await resolve_live2d_model_snapshot(catgirl_name, item_id, characters)


async def resolve_live2d_model_snapshot(catgirl_name: str, item_id: str, characters: dict):
    """Resolve assets without taking a second snapshot of character identity."""
    try:
        # If no character name is specified, use the current neko.
        if not catgirl_name:
            catgirl_name = characters.get('当前猫娘', '')

        # Find the Live2D model for the specified character.
        live2d_model_name = None
        model_info = None
        saved_model_path = ""
        saved_asset_source = ""
        saved_item_id = ""

        # Use the same item entry as the by-ID file/config routes, even when the catalog
        # stops at a root-level model and omits the declared nested entry.
        profile = characters.get('猫娘', {}).get(catgirl_name, {})
        lookup_id = item_id
        if not lookup_id and get_reserved(profile, 'avatar', 'asset_source') == 'steam_workshop':
            lookup_id = str(get_reserved(profile, 'avatar', 'asset_source_id', default='') or '')

        if lookup_id:
            try:
                stored = None if item_id else _normalize_live2d_catalog_path(
                    get_reserved(profile, 'avatar', 'live2d', 'model_path', default='')
                )
                path, by_id = await asyncio.to_thread(resolve_workshop_live2d_binding, lookup_id, stored)
                if path and path.startswith(f"/workshop/{lookup_id}/"):
                    all_models = find_models()
                    matching = next((m for m in all_models if m.get('path') == path), None)
                    model_info = dict(matching or {'name': _derive_live2d_model_name(_normalize_live2d_catalog_path(path)),
                                                   'source': 'steam_workshop'})
                    model_info['path'] = quote(path, safe='/')
                    model_info['item_id'] = lookup_id if by_id else ''
                    saved_item_id = lookup_id
                elif item_id:
                    matching = next((m for m in find_models() if m.get('item_id') == item_id), None)
                    model_info = matching.copy() if matching else None
                if model_info:
                    live2d_model_name = model_info['name']
            except Exception as e:
                logger.warning(f"通过item_id查找模型失败: {e}")

        # If no model was found by item_id, search by character name.
        if not model_info and catgirl_name:
            # Search the neko list.
            if '猫娘' in characters and catgirl_name in characters['猫娘']:
                catgirl_data = characters['猫娘'][catgirl_name]
                saved_model_path = get_reserved(
                    catgirl_data,
                    'avatar',
                    'live2d',
                    'model_path',
                    default='',
                    legacy_keys=('live2d',),
                )
                live2d_model_name = _derive_live2d_model_name(saved_model_path)
                saved_asset_source = get_reserved(
                    catgirl_data,
                    'avatar',
                    'asset_source',
                    default='',
                )

                # Check whether an item_id has been saved.
                saved_item_id = get_reserved(
                    catgirl_data,
                    'avatar',
                    'asset_source_id',
                    default='',
                    legacy_keys=('live2d_item_id', 'item_id'),
                )
                if saved_item_id:
                    logger.debug(f"发现角色 {catgirl_name} 保存的item_id: {saved_item_id}")
                    try:
                        # Try to find the model using the saved item_id.
                        all_models = find_models()
                        matching_model = _find_live2d_model_catalog_entry(
                            all_models,
                            model_name=live2d_model_name,
                            model_path=saved_model_path,
                            asset_source=saved_asset_source,
                            item_id=saved_item_id,
                        )
                        if matching_model:
                            logger.debug(f"通过保存的item_id找到模型: {matching_model['name']}")
                            model_info = matching_model.copy()
                            live2d_model_name = model_info['name']
                    except Exception as e:
                        logger.warning(f"通过保存的item_id查找模型失败: {e}")

        # If the model name was found, get the model information.
        if live2d_model_name:
            try:
                # Search the full model list first to get complete information, including item_id.
                all_models = find_models()

                # Also get the Workshop model list to make sure Workshop models can be found.
                try:
                    from ..workshop_router import get_subscribed_workshop_items
                    workshop_result = await get_subscribed_workshop_items()
                    if isinstance(workshop_result, dict) and workshop_result.get('success', False):
                        for item in workshop_result.get('items', []):
                            installed_folder = item.get('installedFolder')
                            workshop_item_id = item.get('publishedFileId')
                            if installed_folder and os.path.exists(installed_folder) and os.path.isdir(installed_folder) and workshop_item_id:
                                # Check whether a .model3.json file exists in the installation directory.
                                for filename in os.listdir(installed_folder):
                                    if filename.endswith('.model3.json'):
                                        model_name = os.path.splitext(os.path.splitext(filename)[0])[0]
                                        if model_name not in [m['name'] for m in all_models]:
                                            all_models.append({
                                                'name': model_name,
                                                'path': f'/workshop/{workshop_item_id}/{filename}',
                                                'source': 'steam_workshop',
                                                'item_id': workshop_item_id
                                            })
                                # Check subdirectories.
                                for subdir in os.listdir(installed_folder):
                                    subdir_path = os.path.join(installed_folder, subdir)
                                    if os.path.isdir(subdir_path):
                                        model_name = subdir
                                        model3_files = [f for f in os.listdir(subdir_path) if f.endswith('.model3.json')]
                                        if model3_files:
                                            model_file = model3_files[0]
                                            if model_name not in [m['name'] for m in all_models]:
                                                all_models.append({
                                                    'name': model_name,
                                                    'path': encode_url_path(f'/workshop/{workshop_item_id}/{model_name}/{model_file}'),
                                                    'source': 'steam_workshop',
                                                    'item_id': workshop_item_id
                                                })
                except Exception as we:
                    logger.debug(f"获取工坊模型列表时出错（非关键）: {we}")

                matching_model = model_info.copy() if model_info else None
                if matching_model is None:
                    # Keep the item_id result found earlier; search at the directory level only if there is no existing match.
                    matching_model = _find_live2d_model_catalog_entry(
                        all_models,
                        model_name=live2d_model_name,
                        model_path=saved_model_path,
                        asset_source=saved_asset_source,
                        item_id=saved_item_id,
                    )
                elif not item_id and not saved_item_id:
                    fallback_model = _find_live2d_model_catalog_entry(
                        all_models,
                        model_name=live2d_model_name,
                        model_path=saved_model_path,
                        asset_source=saved_asset_source,
                        item_id='',
                    )
                    if fallback_model is not None:
                        matching_model = fallback_model

                if matching_model:
                    # Use the full model information, including item_id.
                    model_info = matching_model.copy()
                    logger.debug(f"从完整模型列表获取模型信息: {model_info}")
                else:
                    # If the model is not found in the full list, fall back to the original logic.
                    model_dir, url_prefix = find_model_directory(live2d_model_name)
                    if model_dir and os.path.exists(model_dir):
                        # Find the model configuration file.
                        model_files = [f for f in os.listdir(model_dir) if f.endswith('.model3.json')]
                        if model_files:
                            model_file = model_files[0]

                            # Get saved_item_id from the earlier logic.
                            saved_item_id = (
                                get_reserved(
                                    catgirl_data,
                                    'avatar',
                                    'asset_source_id',
                                    default='',
                                    legacy_keys=('live2d_item_id', 'item_id'),
                                ) if 'catgirl_data' in locals() else ''
                            )

                            # model_dir was found by name, so build the URL from where it really
                            # sits under its mount (same as find_model_config_file), not from the
                            # saved item_id, which need not be the folder that was found.
                            url_dir = await asyncio.to_thread(
                                model_url_dir, model_dir, url_prefix, live2d_model_name
                            )
                            model_path = encode_url_path(f'{url_prefix}/{url_dir}/{model_file}')
                            logger.debug(f"按模型目录构建路径: {model_path}")

                            # The frontend loads the model files by item_id, so only report
                            # an id whose by-id lookup picks this very file (see helper).
                            found_item_id = ''
                            if saved_item_id and url_prefix == '/workshop':
                                found_item_id = await asyncio.to_thread(
                                    _fallback_workshop_item_id, url_dir, os.path.join(model_dir, model_file)
                                )

                            model_info = {
                                'name': live2d_model_name,
                                'item_id': found_item_id,
                                'path': model_path
                            }
            except Exception as e:
                logger.warning(f"获取模型信息失败: {e}")

        # Fallback: if no model is found, use the default model (DEFAULT_LIVE2D_MODEL_NAME).
        if not live2d_model_name or not model_info:
            logger.info(
                f"猫娘 {catgirl_name} 未设置Live2D模型，回退到默认模型 "
                f"{DEFAULT_LIVE2D_MODEL_NAME}"
            )
            live2d_model_name = DEFAULT_LIVE2D_MODEL_NAME
            try:
                # Search the full list for a built-in/static default model first to avoid accidentally matching a user or Workshop model with the same name.
                all_models = find_models()
                matching_model = next(
                    (
                        m for m in all_models
                        if m.get('name') == DEFAULT_LIVE2D_MODEL_NAME
                        and m.get('source') in ('static', 'builtin')
                    ),
                    None,
                )
                if matching_model is None:
                    matching_model = next(
                        (m for m in all_models if m.get('name') == DEFAULT_LIVE2D_MODEL_NAME),
                        None,
                    )

                if matching_model:
                    model_info = matching_model.copy()
                    model_info['is_fallback'] = True
                else:
                    # If it is not found, fall back to the original logic.
                    model_dir, url_prefix = find_model_directory(DEFAULT_LIVE2D_MODEL_NAME)
                    if model_dir and os.path.exists(model_dir):
                        model_files = [f for f in os.listdir(model_dir) if f.endswith('.model3.json')]
                        if model_files:
                            model_file = model_files[0]
                            url_dir = await asyncio.to_thread(
                                model_url_dir, model_dir, url_prefix, DEFAULT_LIVE2D_MODEL_NAME
                            )
                            model_path = f'{url_prefix}/{url_dir}/{model_file}'
                            model_info = {
                                'name': DEFAULT_LIVE2D_MODEL_NAME,
                                'path': model_path,
                                'is_fallback': True  # Mark this as a fallback model.
                            }
            except Exception as e:
                logger.error(
                    f"获取默认模型 {DEFAULT_LIVE2D_MODEL_NAME} 失败: {e}"
                )

        if model_info and isinstance(model_info.get('path'), str):
            model_info['path'] = encode_url_path(model_info['path'])

        if not model_info or not model_info.get('path'):
            error_message = f"默认Live2D模型 {DEFAULT_LIVE2D_MODEL_NAME} 不可用"
            logger.error(error_message)
            return JSONResponse(content={
                'success': False,
                'catgirl_name': catgirl_name,
                'model_name': live2d_model_name or DEFAULT_LIVE2D_MODEL_NAME,
                'model_info': None,
                'error': error_message,
            })

        return JSONResponse(content={
            'success': True,
            'catgirl_name': catgirl_name,
            'character_uid': get_character_uid(profile),
            'model_type': _get_persisted_avatar_model_type(profile),
            'model_name': live2d_model_name,
            'model_info': model_info
        })

    except Exception as e:
        logger.error(f"获取角色Live2D模型失败: {e}")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        })


@router.put('/catgirl/l2d/{name}')
async def update_catgirl_l2d(name: str, request: Request):
    """Update the specified neko's model settings (supports Live2D and VRM)."""
    try:
        data = await request.json()
        apply_runtime = _config_value_is_enabled(data.get('apply_runtime', True))
        query_params = getattr(request, 'query_params', {})
        if 'apply_runtime' in query_params:
            apply_runtime = _config_value_is_enabled(query_params.get('apply_runtime'))

        # The profile panel only owns the Live2D idle motion. It may have been
        # opened before the model manager changed the active model, so an
        # idle-only request must never rewrite a cached model binding.
        idle_only_keys = {'live2d_idle_animation', 'apply_runtime'}
        is_idle_only_update = (
            'live2d_idle_animation' in data
            and set(data).issubset(idle_only_keys)
        )
        if is_idle_only_update:
            _config_manager = get_config_manager()
            async with character_config_mutation_lock:
                characters = await _config_manager.aload_characters()
                catgirls = characters.get('猫娘')
                if not isinstance(catgirls, dict) or name not in catgirls:
                    return JSONResponse(
                        content={'success': False, 'error': '猫娘不存在'},
                        status_code=404,
                    )

                catgirl = catgirls[name]
                current_model_type = _get_persisted_avatar_model_type(catgirl)
                workshop_id = None
                if current_model_type == 'live2d' and get_reserved(catgirl, 'avatar', 'asset_source') == 'steam_workshop':
                    workshop_id = get_reserved(catgirl, 'avatar', 'asset_source_id')
                live2d_idle_animation, validation_error = await _drain_sync(lambda: _normalize_live2d_idle_animation(
                    data['live2d_idle_animation'], workshop_id=workshop_id,
                    model_entry=get_reserved(catgirl, 'avatar', 'live2d', 'model_path', legacy_keys=('live2d',)),
                ))
                if validation_error:
                    return JSONResponse(content={'success': False, 'error': validation_error}, status_code=400)
                if current_model_type != 'live2d':
                    return JSONResponse(content={
                        'success': True,
                        'idle_animation_updated': False,
                        'skipped': 'current_model_is_not_live2d',
                        'applied_runtime': False,
                    })

                before = legacy_card_identity(catgirl)
                set_reserved(
                    catgirl,
                    'avatar',
                    'live2d',
                    'idle_animation',
                    live2d_idle_animation,
                )
                protect_model_selection(catgirl)
                _, cancelled = await await_completion_with_cancel(_config_manager.asave_characters(characters))
                delete_receipt = legacy_delete_receipt(before, catgirl)

            applied_runtime = await _finish_catgirl_runtime_refresh(
                name,
                apply_runtime=apply_runtime,
                cancelled=cancelled,
            )

            return JSONResponse(content={
                'success': True,
                'idle_animation_updated': True,
                **delete_receipt,
                'applied_runtime': applied_runtime,
            })

        live2d_model = data.get('live2d')
        vrm_model = data.get('vrm')
        mmd_model = data.get('mmd')
        model_type = data.get('model_type', 'live2d')  # Default to live2d for backward compatibility.
        item_id = data.get('item_id')  # Get the optional item_id.
        vrm_animation = data.get('vrm_animation')  # Get the optional VRM motion.
        idle_animation = data.get('idle_animation')  # Get the optional VRM idle motion.
        mmd_animation = data.get('mmd_animation')  # Get the optional MMD motion.
        mmd_idle_animation = data.get('mmd_idle_animation')  # Get the optional MMD idle motion.

        # Check the corresponding model fields based on model_type.
        model_type_str = str(model_type).lower() if model_type else 'live2d'

        # [Fix] model_type allows only {live2d, vrm, live3d, pngtuber}; otherwise return 400.
        if model_type_str not in ['live2d', 'vrm', 'live3d', 'pngtuber']:
            return JSONResponse(
                content={
                    'success': False,
                    'error': f'无效的模型类型: {model_type}，只允许 live2d、vrm、live3d 或 pngtuber'
                },
                status_code=400
            )

        # Normalize: map legacy client value 'vrm' to 'live3d' (handled by the Live3D VRM sub-branch).
        if model_type_str == 'vrm':
            model_type_str = 'live3d'

        if model_type_str == 'pngtuber':
            raw_pngtuber = data.get('pngtuber') if isinstance(data.get('pngtuber'), dict) else {}
            pngtuber_payload = dict(raw_pngtuber)
            for key in ('idle_image', 'talking_image', 'drag_image', 'click_image', 'happy_image', 'sad_image', 'angry_image', 'surprised_image'):
                if key not in pngtuber_payload and key in data:
                    pngtuber_payload[key] = data.get(key)
            allowed_prefixes = ('/user_pngtuber/', '/static/', '/workshop/')
            allowed_exts = ('.png', '.gif', '.jpg', '.jpeg', '.webp')
            idle_image = str(pngtuber_payload.get('idle_image') or '').strip().replace('\\', '/')
            if not idle_image:
                return JSONResponse(content={'success': False, 'error': '未提供PNGTuber idle_image'}, status_code=400)
            for key in ('idle_image', 'talking_image', 'drag_image', 'click_image', 'happy_image', 'sad_image', 'angry_image', 'surprised_image'):
                image_path = str(pngtuber_payload.get(key) or '').strip().replace('\\', '/')
                if not image_path:
                    pngtuber_payload[key] = ''
                    continue
                if image_path.startswith('data:'):
                    return JSONResponse(content={'success': False, 'error': f'PNGTuber图片路径不能使用data URL: {key}'}, status_code=400)
                if '..' in image_path:
                    return JSONResponse(content={'success': False, 'error': f'PNGTuber图片路径不能包含路径遍历（..）: {key}'}, status_code=400)
                is_remote_image = image_path.startswith('http://') or image_path.startswith('https://')
                if not is_remote_image and not any(image_path.startswith(prefix) for prefix in allowed_prefixes):
                    return JSONResponse(content={'success': False, 'error': f'PNGTuber图片路径必须以 /user_pngtuber/、/static/ 或 /workshop/ 开头: {key}'}, status_code=400)
                extension_path = image_path.lower().split('?', 1)[0].split('#', 1)[0]
                if not extension_path.endswith(allowed_exts):
                    return JSONResponse(content={'success': False, 'error': f'PNGTuber图片格式必须是 PNG/GIF/JPG/JPEG/WebP: {key}'}, status_code=400)
                pngtuber_payload[key] = image_path

            metadata_path = str(
                pngtuber_payload.get('layered_metadata')
                or pngtuber_payload.get('metadata')
                or ''
            ).strip().replace('\\', '/')

            if not metadata_path:
                if data.get('preserve_pngtuber_placement') is True and 'expected_pngtuber_metadata' in data:
                    try:
                        metadata_path = await asyncio.to_thread(_infer_pngtuber_metadata_from_idle, idle_image, strict=True)
                    except (OSError, ValueError, RuntimeError):
                        return JSONResponse({'success': False, 'error': 'PNGTuber metadata unavailable'}, status_code=503)
                    if metadata_path != data['expected_pngtuber_metadata']:
                        return JSONResponse({'success': False, 'error': 'PNGTuber metadata changed'}, status_code=409)
                else:
                    metadata_path = _infer_pngtuber_metadata_from_idle(idle_image)

            if metadata_path:
                if metadata_path.startswith('data:'):
                    return JSONResponse(content={'success': False, 'error': 'PNGTuber分层metadata路径不能使用data URL'}, status_code=400)
                if '..' in metadata_path:
                    return JSONResponse(content={'success': False, 'error': 'PNGTuber分层metadata路径不能包含路径遍历（..）'}, status_code=400)
                is_remote_metadata = metadata_path.startswith('http://') or metadata_path.startswith('https://')
                if not is_remote_metadata and not any(metadata_path.startswith(prefix) for prefix in allowed_prefixes):
                    return JSONResponse(content={'success': False, 'error': 'PNGTuber分层metadata路径必须以 /user_pngtuber/、/static/ 或 /workshop/ 开头'}, status_code=400)
                metadata_ext_path = metadata_path.lower().split('?', 1)[0].split('#', 1)[0]
                if not metadata_ext_path.endswith('.json'):
                    return JSONResponse(content={'success': False, 'error': 'PNGTuber分层metadata必须是 JSON 文件'}, status_code=400)
                pngtuber_payload['layered_metadata'] = metadata_path
                pngtuber_payload['adapter'] = 'layered_canvas_v1'
            else:
                pngtuber_payload['layered_metadata'] = ''
                pngtuber_payload['adapter'] = ''

            for key in ('source_type', 'source_format'):
                value = str(pngtuber_payload.get(key) or '').strip()
                pngtuber_payload[key] = value

            def _bounded_number(value, default, min_value, max_value):
                try:
                    parsed = float(value)
                except (TypeError, ValueError):
                    return default
                if not math.isfinite(parsed):
                    raise ValueError('数值字段必须是有限值')
                return max(min_value, min(max_value, parsed))

            try:
                pngtuber_payload['scale'] = _bounded_number(pngtuber_payload.get('scale'), 1, 0.1, 5)
                pngtuber_payload['offset_x'] = _bounded_number(pngtuber_payload.get('offset_x'), 0, -5000, 5000)
                pngtuber_payload['offset_y'] = _bounded_number(pngtuber_payload.get('offset_y'), 0, -5000, 5000)
                pngtuber_payload['mobile_scale'] = _bounded_number(
                    pngtuber_payload.get('mobile_scale'),
                    min(pngtuber_payload['scale'], 1),
                    0.1,
                    5,
                )
                pngtuber_payload['mobile_offset_x'] = _bounded_number(pngtuber_payload.get('mobile_offset_x'), 0, -5000, 5000)
                pngtuber_payload['mobile_offset_y'] = _bounded_number(pngtuber_payload.get('mobile_offset_y'), 0, -5000, 5000)
            except ValueError as exc:
                return JSONResponse(content={'success': False, 'error': str(exc)}, status_code=400)
            pngtuber_payload['mirror'] = _config_value_is_enabled(pngtuber_payload.get('mirror'))

        if model_type_str == 'live3d':
            # Live3D mode: accept VRM or MMD models.
            if vrm_model and mmd_model:
                return JSONResponse(content={'success': False, 'error': '不能同时提供VRM和MMD模型，请选择其中一个'}, status_code=400)
            if vrm_model:
                # Validate the VRM path.
                vrm_model_str = str(vrm_model).strip()
                if '://' in vrm_model_str or vrm_model_str.startswith('data:'):
                    return JSONResponse(content={'success': False, 'error': 'VRM模型路径不能包含URL方案'}, status_code=400)
                if _has_invalid_3d_model_path(vrm_model_str):
                    return JSONResponse(content={'success': False, 'error': 'VRM模型路径不能包含路径遍历（..）'}, status_code=400)
                allowed_prefixes = ['/user_vrm/', '/static/vrm/', '/workshop/']
                if not any(vrm_model_str.startswith(prefix) for prefix in allowed_prefixes):
                    return JSONResponse(content={'success': False, 'error': 'VRM模型路径必须以 /user_vrm/、/static/vrm/ 或 /workshop/ 开头'}, status_code=400)
                vrm_model = vrm_model_str
            elif mmd_model:
                # Validate the MMD path.
                mmd_model_str = str(mmd_model).strip()
                if '://' in mmd_model_str or mmd_model_str.startswith('data:'):
                    return JSONResponse(content={'success': False, 'error': 'MMD模型路径不能包含URL方案'}, status_code=400)
                if _has_invalid_3d_model_path(mmd_model_str):
                    return JSONResponse(content={'success': False, 'error': 'MMD模型路径不能包含路径遍历（..）'}, status_code=400)
                allowed_mmd_prefixes = ['/user_mmd/', '/static/mmd/', '/workshop/']
                if not any(mmd_model_str.startswith(prefix) for prefix in allowed_mmd_prefixes):
                    return JSONResponse(content={'success': False, 'error': 'MMD模型路径必须以 /user_mmd/、/static/mmd/ 或 /workshop/ 开头'}, status_code=400)
                mmd_model = mmd_model_str
            else:
                return JSONResponse(content={'success': False, 'error': '未提供VRM或MMD模型路径'}, status_code=400)
        elif model_type_str != 'pngtuber':
            if not live2d_model:
                return JSONResponse(
                    content={
                        'success': False,
                        'error': '未提供Live2D模型名称'
                    },
                    status_code=400
                )

        # Load the current character configuration.
        _config_manager = get_config_manager()
        if model_type_str == 'live3d':
            await _drain_sync(lambda: require_url(_config_manager, vrm_model or mmd_model, for_binding=True))
        async with character_config_mutation_lock:
            characters = await _config_manager.aload_characters()

            # Only the in-process market caller supplies this guard. Revalidate
            # its captured target inside the same lock as the real avatar save;
            # ordinary HTTP model/parameter edits retain their existing path.
            market_state = getattr(request, 'state', None)
            market_guard = getattr(market_state, 'model_workshop_guard', None)
            if market_guard is not None and await market_guard(_config_manager, characters):
                # Only the internal workshop guard can confirm this exact asset
                # is already active. Ordinary HTTP saves keep their original behavior.
                return JSONResponse(content={'success': True})

            # Ensure the neko configuration exists.
            if '猫娘' not in characters:
                characters['猫娘'] = {}

            # Ensure the specified neko's configuration exists.
            if name not in characters['猫娘']:
                return JSONResponse(
                    {'success': False, 'error': '猫娘不存在'},
                    status_code=404
                )

            target = characters['猫娘'][name]
            # Omitted means unconditional. Explicit null requires a still-unidentified card.
            if 'expected_character_uid' in data and data['expected_character_uid'] != get_character_uid(target):
                return JSONResponse(
                    {'success': False, 'error': '角色已变更，请刷新后重试'},
                    status_code=409,
                )
            # A model-only link must preserve the latest placement, even if a
            # different window changed it after the wardrobe was opened.
            if model_type_str == 'pngtuber' and data.get('preserve_pngtuber_placement') is True:
                previous = get_reserved(target, 'avatar', 'pngtuber', default={}, legacy_keys=('pngtuber',))
                if isinstance(previous, dict) and previous:
                    # Preserve absent fields too. The runtime derives a legacy card's
                    # mobile scale from its desktop scale and anchor from its offsets.
                    for key in ('scale', 'offset_x', 'offset_y', 'mobile_scale', 'mobile_offset_x',
                                'mobile_offset_y', 'position_anchor', 'mirror'):
                        if key in previous:
                            pngtuber_payload[key] = previous[key]
                        else:
                            pngtuber_payload.pop(key, None)

            # When switching model types, preserve the inactive model configurations to avoid losing idle motions / lighting settings after switching back and forth.
            if model_type_str == 'live3d':
                set_reserved(characters['猫娘'][name], 'avatar', 'model_type', 'live3d')
                active_model_binding_path = ""

                if vrm_model:
                    if market_guard is not None and getattr(market_state, "verified_steam_entry", None):
                        # The renderer encodes the persisted filename; URL validation above uses the encoded request.
                        vrm_model = f"/workshop/{item_id}/{market_state.verified_steam_entry}"
                    # Live3D + VRM: update the currently active VRM configuration while preserving the MMD configuration for switching back.
                    set_reserved(characters['猫娘'][name], 'avatar', 'live3d_sub_type', 'vrm')
                    set_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'model_path', vrm_model)
                    active_model_binding_path = vrm_model

                    # Handle VRM animation (reuse the same validation logic).
                    if 'vrm_animation' in data:
                        if vrm_animation is None or vrm_animation == '':
                            set_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'animation', None)
                        else:
                            vrm_animation_str = str(vrm_animation).strip()
                            if '://' in vrm_animation_str or vrm_animation_str.startswith('data:'):
                                return JSONResponse(content={'success': False, 'error': 'VRM动画路径不能包含URL方案'}, status_code=400)
                            if '..' in vrm_animation_str:
                                return JSONResponse(content={'success': False, 'error': 'VRM动画路径不能包含路径遍历（..）'}, status_code=400)
                            allowed_animation_prefixes = ['/user_vrm/animation/', '/static/vrm/animation/']
                            if not any(vrm_animation_str.startswith(prefix) for prefix in allowed_animation_prefixes):
                                return JSONResponse(content={'success': False, 'error': 'VRM动画路径必须以 /user_vrm/animation/ 或 /static/vrm/animation/ 开头'}, status_code=400)
                            set_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'animation', vrm_animation_str)

                    if 'idle_animation' in data:
                        if idle_animation is None or idle_animation == '' or idle_animation == []:
                            set_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'idle_animation', [])
                        elif isinstance(idle_animation, str):
                            idle_list = [idle_animation]
                        elif isinstance(idle_animation, list):
                            idle_list = idle_animation
                        else:
                            return JSONResponse(content={'success': False, 'error': 'idle_animation must be a string or list of strings'}, status_code=400)
                        if isinstance(idle_animation, (str, list)) and idle_animation:
                            allowed_animation_prefixes = ['/user_vrm/animation/', '/static/vrm/animation/']
                            for item in idle_list:
                                item_str = str(item).strip()
                                if '://' in item_str or item_str.startswith('data:'):
                                    return JSONResponse(content={'success': False, 'error': '待机动作路径不能包含URL方案'}, status_code=400)
                                if '..' in item_str:
                                    return JSONResponse(content={'success': False, 'error': '待机动作路径不能包含路径遍历（..）'}, status_code=400)
                                if not any(item_str.startswith(prefix) for prefix in allowed_animation_prefixes):
                                    return JSONResponse(content={'success': False, 'error': '待机动作路径必须以 /user_vrm/animation/ 或 /static/vrm/animation/ 开头'}, status_code=400)
                            set_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'idle_animation', [str(x).strip() for x in idle_list])

                    logger.debug(f"已保存角色 {name} 的Live3D(VRM)模型 {vrm_model}")
                elif mmd_model:
                    # Live3D + MMD: update the currently active MMD configuration while preserving the VRM configuration for switching back.
                    set_reserved(characters['猫娘'][name], 'avatar', 'live3d_sub_type', 'mmd')
                    set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'model_path', mmd_model)
                    active_model_binding_path = mmd_model

                    # Handle MMD animation.
                    if 'mmd_animation' in data:
                        if mmd_animation is None or mmd_animation == '':
                            set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'animation', None)
                        else:
                            mmd_animation_str = str(mmd_animation).strip()
                            if '://' in mmd_animation_str or mmd_animation_str.startswith('data:'):
                                return JSONResponse(content={'success': False, 'error': 'MMD动画路径不能包含URL方案'}, status_code=400)
                            if '..' in mmd_animation_str:
                                return JSONResponse(content={'success': False, 'error': 'MMD动画路径不能包含路径遍历（..）'}, status_code=400)
                            allowed_mmd_anim_prefixes = ['/user_mmd/animation/', '/static/mmd/animation/']
                            if not any(mmd_animation_str.startswith(prefix) for prefix in allowed_mmd_anim_prefixes):
                                return JSONResponse(content={'success': False, 'error': 'MMD动画路径必须以 /user_mmd/animation/ 或 /static/mmd/animation/ 开头'}, status_code=400)
                            set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'animation', mmd_animation_str)

                    if 'mmd_idle_animation' in data:
                        if mmd_idle_animation is None or mmd_idle_animation == '' or mmd_idle_animation == []:
                            set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'idle_animation', [])
                        elif isinstance(mmd_idle_animation, str):
                            mmd_idle_list = [mmd_idle_animation]
                        elif isinstance(mmd_idle_animation, list):
                            mmd_idle_list = mmd_idle_animation
                        else:
                            return JSONResponse(content={'success': False, 'error': 'mmd_idle_animation must be a string or list of strings'}, status_code=400)
                        if isinstance(mmd_idle_animation, (str, list)) and mmd_idle_animation:
                            allowed_mmd_anim_prefixes = ['/user_mmd/animation/', '/static/mmd/animation/']
                            for item in mmd_idle_list:
                                mmd_idle_str = str(item).strip()
                                if '://' in mmd_idle_str or mmd_idle_str.startswith('data:'):
                                    return JSONResponse(content={'success': False, 'error': 'MMD待机动作路径不能包含URL方案'}, status_code=400)
                                if '..' in mmd_idle_str:
                                    return JSONResponse(content={'success': False, 'error': 'MMD待机动作路径不能包含路径遍历（..）'}, status_code=400)
                                if not any(mmd_idle_str.startswith(prefix) for prefix in allowed_mmd_anim_prefixes):
                                    return JSONResponse(content={'success': False, 'error': 'MMD待机动作路径必须以 /user_mmd/animation/ 或 /static/mmd/animation/ 开头'}, status_code=400)
                            set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'idle_animation', [str(x).strip() for x in mmd_idle_list])

                    logger.debug(f"已保存角色 {name} 的Live3D(MMD)模型 {mmd_model}")

                current_asset_source, current_asset_source_id = _derive_model_asset_binding(
                    active_model_binding_path,
                    item_id=str(item_id or ""),
                )
                set_reserved(characters['猫娘'][name], 'avatar', 'asset_source_id', current_asset_source_id)
                set_reserved(
                    characters['猫娘'][name],
                    'avatar',
                    'asset_source',
                    current_asset_source or 'local_imported',
                )
            elif model_type_str == 'pngtuber':
                set_reserved(characters['猫娘'][name], 'avatar', 'model_type', 'pngtuber')
                set_reserved(characters['猫娘'][name], 'avatar', 'live3d_sub_type', '')
                set_reserved(characters['猫娘'][name], 'avatar', 'pngtuber', pngtuber_payload)
                pngtuber_binding_path = str(
                    idle_image
                    or pngtuber_payload.get('layered_metadata')
                    or ''
                ).strip()
                pngtuber_binding_item_id = str(item_id or "").strip()
                if not pngtuber_binding_path.startswith('/workshop/'):
                    pngtuber_binding_item_id = ''
                current_asset_source, current_asset_source_id = _derive_model_asset_binding(
                    pngtuber_binding_path,
                    item_id=pngtuber_binding_item_id,
                )
                set_reserved(characters['猫娘'][name], 'avatar', 'asset_source_id', current_asset_source_id)
                set_reserved(characters['猫娘'][name], 'avatar', 'asset_source', current_asset_source or 'local_imported')
                logger.debug(f"已保存角色 {name} 的PNGTuber配置")
            else:
                # Update Live2D model settings and save item_id as well, if provided.
                verified_entry = getattr(market_state, "verified_steam_entry", None)
                if market_guard is not None and verified_entry:
                    # The guarded Steam selection already checked this exact file inside this item.
                    # Persist its filesystem spelling; decoding or guessing again breaks names containing % or spaces.
                    await _drain_sync(lambda: require_url(_config_manager, live2d_model, for_binding=True))
                    live2d_model_path, resolved_item_id, resolved_asset_source = verified_entry, str(item_id), "steam_workshop"
                else:
                    live2d_model_path, resolved_item_id, resolved_asset_source = await _drain_sync(
                        lambda: _resolve_live2d_model_binding(live2d_model, item_id=str(item_id or ""))
                    )
                set_reserved(
                    characters['猫娘'][name],
                    'avatar',
                    'live2d',
                    'model_path',
                    live2d_model_path,
                )
                set_reserved(characters['猫娘'][name], 'avatar', 'model_type', 'live2d')

                if 'live2d_idle_animation' in data:
                    live2d_idle_animation, validation_error = await _drain_sync(lambda: _normalize_live2d_idle_animation(
                        data['live2d_idle_animation'], model_entry=live2d_model_path,
                        workshop_id=resolved_item_id if resolved_asset_source == 'steam_workshop' else None,
                    ))
                    if validation_error:
                        return JSONResponse(
                            content={'success': False, 'error': validation_error},
                            status_code=400,
                        )
                    set_reserved(
                        characters['猫娘'][name],
                        'avatar',
                        'live2d',
                        'idle_animation',
                        live2d_idle_animation,
                    )
                else:
                    logger.info(f"[Live2D Save] 请求中未包含 live2d_idle_animation 字段, data keys: {list(data.keys())}")

                if resolved_item_id:
                    set_reserved(characters['猫娘'][name], 'avatar', 'asset_source_id', str(resolved_item_id))
                    set_reserved(characters['猫娘'][name], 'avatar', 'asset_source', 'steam_workshop')
                    logger.debug(f"已保存角色 {name} 的模型 {live2d_model} 和item_id {resolved_item_id}")
                else:
                    set_reserved(characters['猫娘'][name], 'avatar', 'asset_source_id', '')
                    set_reserved(characters['猫娘'][name], 'avatar', 'asset_source', resolved_asset_source or 'local_imported')
                    logger.debug(f"已保存角色 {name} 的模型 {live2d_model}，asset_source={resolved_asset_source or 'local_imported'}")

            # Save the configuration.
            protect_model_selection(characters['猫娘'][name])
            _, cancelled = await await_completion_with_cancel(_config_manager.asave_characters(characters))
            # Return only the fields this PUT wrote, after path normalization.
            # A subsequent roster read may already include another window's edits.
            if model_type_str == 'live3d':
                kind = 'vrm' if vrm_model else 'mmd'
            else:
                kind = 'pngtuber' if model_type_str == 'pngtuber' else 'live2d'
            active = get_reserved(target, 'avatar', kind, default={})
            if kind == 'pngtuber':
                fields = active
            else:
                fields = {'model_path': active['model_path']}
                if kind in ('vrm', 'mmd') and f'{kind}_animation' in data:
                    fields['animation'] = active.get('animation')
                idle_key = 'idle_animation' if kind == 'vrm' else f'{kind}_idle_animation'
                if idle_key in data:
                    fields['idle_animation'] = active.get('idle_animation')
            saved_appearance = {
                'uid': get_character_uid(target),
                'kind': kind,
                'fields': deepcopy(fields),
                'asset_source_id': get_reserved(target, 'avatar', 'asset_source_id', default=''),
            }
            # The connected import distinguishes persistence from a later
            # runtime-refresh failure; external HTTP callers have no callback.
            market_saved = getattr(market_state, 'model_workshop_saved', None)
            if market_saved is not None:
                market_saved()
        # Telemetry: which avatar type the user actively picks (live2d / vrm / mmd / pngtuber).
        # Complements the startup snapshot, which misses a switch until the next launch.
        try:
            from utils.instrument import counter as _instr_counter
            from utils.token_tracker import resolve_avatar_telemetry_type
            _instr_counter(
                "avatar_model_saved",
                type=resolve_avatar_telemetry_type(characters['猫娘'][name]),
            )
        except Exception:
            pass  # Telemetry must never affect saving the model.
        # Fast path: refresh only the edited character's session_manager (avatar configuration), without iterating over the other N-1 entries.
        applied_runtime = await _finish_catgirl_runtime_refresh(
            name,
            apply_runtime=apply_runtime,
            cancelled=cancelled,
        )


        if model_type_str == 'live3d':
            active_model = vrm_model or mmd_model
            sub_type = 'VRM' if vrm_model else 'MMD'
            message = f'已更新角色 {name} 的Live3D({sub_type})模型为 {active_model}'
        elif model_type_str == 'pngtuber':
            message = f'已更新角色 {name} 的PNGTuber配置'
        else:
            message = f'已更新角色 {name} 的Live2D模型为 {live2d_model}'

        result = {
            'success': True,
            'message': message,
            'applied_runtime': applied_runtime,
            'saved_appearance': saved_appearance,
        }
        if model_type_str == 'pngtuber' and data.get('preserve_pngtuber_placement') is True:
            # Only the server knows which sibling metadata file was inferred.
            result['pngtuber_layered_metadata'] = pngtuber_payload['layered_metadata']
        return JSONResponse(content=result)

    except MaintenanceModeError:
        raise
    except WorkshopError as exc:
        return JSONResponse({"success": False, "error_code": str(exc)}, status_code=409)
    except Exception as e:
        logger.exception("更新角色模型设置失败")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        })


@router.patch('/catgirl/{name}/touch_set')
async def update_catgirl_touch_set(name: str, request: Request):
    """Fully replace the touch animation config of the specified neko's current model.

    Request body format:
    {
        "model_name": "model name",
        "touch_set": {
            "default": {"motions": [], "expressions": []},
            "HitArea1": {"motions": ["motion1"], "expressions": ["exp1"]}
        }
    }
    """
    try:
        data = await request.json()

        model_name = data.get('model_name')
        touch_set_data = data.get('touch_set')

        if not isinstance(model_name, str) or not model_name.strip():
            return JSONResponse(
                content={'success': False, 'error': 'model_name 必须是非空字符串'},
                status_code=400
            )
        model_name = model_name.strip()

        if touch_set_data is None:
            return JSONResponse(
                content={'success': False, 'error': '缺少 touch_set 参数'},
                status_code=400
            )

        if not isinstance(touch_set_data, dict):
            return JSONResponse(
                content={'success': False, 'error': 'touch_set 必须是对象'},
                status_code=400
            )

        _config_manager = get_config_manager()
        async with character_config_mutation_lock:
            characters = await _config_manager.aload_characters()

            if '猫娘' not in characters or name not in characters['猫娘']:
                return JSONResponse(
                    content={'success': False, 'error': '角色不存在'},
                    status_code=404
                )

            existing_touch_set = get_reserved(characters['猫娘'][name], 'touch_set', default={})

            if not existing_touch_set:
                existing_touch_set = {}

            existing_touch_set[model_name] = touch_set_data

            set_reserved(characters['猫娘'][name], 'touch_set', existing_touch_set)
            _, cancelled = await await_completion_with_cancel(_config_manager.asave_characters(characters))

        # Fast path: refresh only the edited character's session_manager (touch_set), without iterating over the other N-1 entries.
        await _finish_catgirl_runtime_refresh(
            name,
            apply_runtime=True,
            cancelled=cancelled,
        )

        logger.debug(f"已更新角色 {name} 模型 {model_name} 的触摸配置")

        return JSONResponse(content={
            'success': True,
            'message': f'已更新角色 {name} 的触摸配置',
            'touch_set': existing_touch_set
        })

    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.exception("更新触摸配置失败")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        }, status_code=500)


@router.put('/catgirl/{name}/lighting')
async def update_catgirl_lighting(name: str, request: Request):
    """Update the specified neko's VRM lighting config.

    Args:
        name: character name
        request: body containing lighting (dict) and an optional apply_runtime (bool);
                 apply_runtime can also be passed as a query param, which takes precedence
    """
    try:
        data = await request.json()
        lighting = data.get('lighting')

        apply_runtime = data.get('apply_runtime', False)
        query_params = request.query_params
        if 'apply_runtime' in query_params:
            apply_runtime = query_params.get('apply_runtime', '').lower() in ('true', '1', 'yes')

        _config_manager = get_config_manager()
        async with character_config_mutation_lock:
            characters = await _config_manager.aload_characters()

            if '猫娘' not in characters or name not in characters['猫娘']:
                return JSONResponse(content={
                    'success': False,
                    'error': '角色不存在'
                }, status_code=404)

            if 'expected_character_uid' in data and data['expected_character_uid'] != get_character_uid(characters['猫娘'][name]):
                return JSONResponse(
                    {'success': False, 'error': '角色已变更，请刷新后重试'},
                    status_code=409,
                )

            model_type = get_reserved(
                characters['猫娘'][name],
                'avatar',
                'model_type',
                default='live2d',
                legacy_keys=('model_type',),
            )
            # Normalize with .lower() so case differences / empty values do not cause a false mismatch.
            model_type_normalized = str(model_type).lower() if model_type else 'live2d'
            if model_type_normalized not in ('vrm', 'live3d'):
                logger.warning(f"角色 {name} 不是VRM/Live3D模型，但仍保存打光配置")

            from config import get_default_vrm_lighting
            existing_lighting = get_reserved(
                characters['猫娘'][name],
                'avatar',
                'vrm',
                'lighting',
                default=None,
                legacy_keys=('lighting',),
            )
            if isinstance(existing_lighting, dict):
                base_lighting = existing_lighting
            else:
                base_lighting = get_default_vrm_lighting()

            if not isinstance(lighting, dict):
                return JSONResponse(content={
                    'success': False,
                    'error': 'lighting 必须是对象'
                }, status_code=400)

            lighting = {**base_lighting, **lighting}

            from config import VRM_LIGHTING_RANGES
            lighting_ranges = VRM_LIGHTING_RANGES

            for key, (min_val, max_val) in lighting_ranges.items():
                if key not in lighting:
                    return JSONResponse(content={
                        'success': False,
                        'error': f'缺少打光参数: {key}'
                    }, status_code=400)

                val = lighting[key]
                if not isinstance(val, (int, float)) or not (min_val <= val <= max_val):
                    return JSONResponse(content={
                        'success': False,
                        'error': f'打光参数 {key} 超出范围 ({min_val}-{max_val})'
                    }, status_code=400)

            set_reserved(
                characters['猫娘'][name],
                'avatar',
                'vrm',
                'lighting',
                {key: float(lighting[key]) for key in lighting_ranges.keys()},
            )

            logger.info(
                "已保存角色 %s 的打光配置: %s",
                name,
                get_reserved(characters['猫娘'][name], 'avatar', 'vrm', 'lighting', default=None),
            )

            _, cancelled = await await_completion_with_cancel(_config_manager.asave_characters(characters))

        # Fast path: refresh only the edited character's session_manager (lighting), without iterating over the other N-1 entries.
        applied_runtime = await _finish_catgirl_runtime_refresh(
            name,
            apply_runtime=apply_runtime,
            cancelled=cancelled,
        )
        if applied_runtime:
            logger.info(f"已应用到运行时（角色 {name} 的打光配置）")
            message = f'已保存角色 {name} 的打光配置并已应用到运行时'
        else:
            if not apply_runtime:
                logger.debug("跳过运行时刷新（apply_runtime=False），配置已保存到磁盘，需要刷新页面或调用重载才能生效")
            message = f'已保存角色 {name} 的打光配置到磁盘（需要刷新页面或调用重载才能生效）'

        return JSONResponse(content={
            'success': True,
            'message': message,
            'applied_runtime': applied_runtime,
            'needs_reload': not applied_runtime
        })

    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.error(f"保存打光配置失败: {e}")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        }, status_code=500)


@router.put('/catgirl/{name}/mmd_settings')
async def update_catgirl_mmd_settings(name: str, request: Request):
    """Update the specified character's MMD model settings (lighting, rendering, physics, mouse tracking)."""
    def _to_bool(val):
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.lower() in ('true', '1', 'yes')
        return bool(val)

    try:
        data = await request.json()

        _config_manager = get_config_manager()
        async with character_config_mutation_lock:
            characters = await _config_manager.aload_characters()

            if '猫娘' not in characters or name not in characters['猫娘']:
                return JSONResponse(content={
                    'success': False,
                    'error': '角色不存在'
                }, status_code=404)

            if 'expected_character_uid' in data and data['expected_character_uid'] != get_character_uid(characters['猫娘'][name]):
                return JSONResponse(
                    {'success': False, 'error': '角色已变更，请刷新后重试'},
                    status_code=409,
                )

            from config import (
                get_default_mmd_settings,
                MMD_LIGHTING_RANGES,
                MMD_RENDERING_RANGES,
                MMD_PHYSICS_RANGES,
                MMD_CURSOR_FOLLOW_RANGES,
            )

            defaults = get_default_mmd_settings()

            saved_settings = {}
            # --- Lighting ---
            if 'lighting' in data and isinstance(data['lighting'], dict):
                lighting = {**defaults['lighting'], **data['lighting']}
                for key, (min_val, max_val) in MMD_LIGHTING_RANGES.items():
                    if key in lighting:
                        val = lighting[key]
                        if isinstance(val, (int, float)):
                            lighting[key] = max(min_val, min(max_val, float(val)))
                set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'lighting', lighting)
                saved_settings['lighting'] = lighting

            # --- Rendering ---
            if 'rendering' in data and isinstance(data['rendering'], dict):
                # The model editor only sends the rendering controls it owns.
                # Preserve this card's other fields (e.g. pixelRatio) under the mutation lock.
                existing = get_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'rendering', default=None)
                rendering = {**defaults['rendering'], **(existing if isinstance(existing, dict) else {}), **data['rendering']}
                for key, (min_val, max_val) in MMD_RENDERING_RANGES.items():
                    if key in rendering:
                        val = rendering[key]
                        if isinstance(val, (int, float)):
                            rendering[key] = max(min_val, min(max_val, float(val)))
                if 'outline' in rendering:
                    rendering['outline'] = _to_bool(rendering['outline'])
                set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'rendering', rendering)
                saved_settings['rendering'] = rendering

            # --- Physics ---
            if 'physics' in data and isinstance(data['physics'], dict):
                physics = {**defaults['physics'], **data['physics']}
                if 'enabled' in physics:
                    physics['enabled'] = _to_bool(physics['enabled'])
                for key, (min_val, max_val) in MMD_PHYSICS_RANGES.items():
                    if key in physics:
                        val = physics[key]
                        if isinstance(val, (int, float)):
                            physics[key] = max(min_val, min(max_val, float(val)))
                set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'physics', physics)

            # --- Mouse tracking ---
            # The frontend sends camelCase (cursorFollow); also support snake_case (cursor_follow).
            cursor_follow_data = data.get('cursorFollow') or data.get('cursor_follow')
            if cursor_follow_data and isinstance(cursor_follow_data, dict):
                cursor_follow = {**defaults['cursor_follow'], **cursor_follow_data}
                for key, (min_val, max_val) in MMD_CURSOR_FOLLOW_RANGES.items():
                    if key in cursor_follow:
                        val = cursor_follow[key]
                        if isinstance(val, (int, float)):
                            cursor_follow[key] = max(min_val, min(max_val, float(val)))
                if 'enabled' in cursor_follow:
                    cursor_follow['enabled'] = _to_bool(cursor_follow['enabled'])
                set_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'cursor_follow', cursor_follow)

            await await_retirement(_config_manager.asave_characters(characters))

        logger.info("已保存角色 %s 的MMD模型设置", name)
        return JSONResponse(content={
            'success': True,
            'saved_settings': saved_settings,
            'message': f'已保存角色 {name} 的MMD模型设置'
        })

    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.error(f"保存MMD设置失败: {e}")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        }, status_code=500)


@router.get('/catgirl/{name}/mmd_settings')
async def get_catgirl_mmd_settings(name: str):
    """Get the specified character's MMD model settings."""
    try:
        _config_manager = get_config_manager()
        characters = await _config_manager.aload_characters()

        if '猫娘' not in characters or name not in characters['猫娘']:
            return JSONResponse(content={
                'success': False,
                'error': '角色不存在'
            }, status_code=404)

        from config import get_default_mmd_settings
        defaults = get_default_mmd_settings()

        lighting = get_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'lighting', default=None)
        rendering = get_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'rendering', default=None)
        physics = get_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'physics', default=None)
        cursor_follow = get_reserved(characters['猫娘'][name], 'avatar', 'mmd', 'cursor_follow', default=None)

        return JSONResponse(content={
            'success': True,
            'character_uid': get_character_uid(characters['猫娘'][name]),
            'settings': {
                'lighting': lighting if isinstance(lighting, dict) else defaults['lighting'],
                'rendering': rendering if isinstance(rendering, dict) else defaults['rendering'],
                'physics': physics if isinstance(physics, dict) else defaults['physics'],
                # Use camelCase to match the frontend.
                'cursorFollow': cursor_follow if isinstance(cursor_follow, dict) else defaults['cursor_follow'],
            }
        })

    except Exception as e:
        logger.error(f"获取MMD设置失败: {e}")
        return JSONResponse(content={
            'success': False,
            'error': str(e)
        }, status_code=500)
