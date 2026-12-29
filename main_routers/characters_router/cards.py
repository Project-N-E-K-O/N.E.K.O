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

"""Character card import/export, card meta and card face endpoints.

Split out of the former monolithic ``main_routers/characters_router.py``.
"""

from ._shared import (
    CHARACTER_RESERVED_FIELD_SET,
    MAX_CARD_FACE_SIZE,
    MAX_UPLOAD_SIZE,
    _UploadTooLargeError,
    _read_limited_stream,
    _validate_existing_character_path_name,
    _validate_profile_name,
    logger,
    router,
)
from ._temporary_profiles import retain_profile
from .crud import (
    _catgirl_prompt_fields_changed,
    _filter_mutable_catgirl_fields,
    _mark_new_character_greeting_pending_safe,
    _refresh_catgirl_context_after_profile_change,
    _sync_catgirl_field_order,
    _visit_name_refusal,
)
from .pngtuber_assets import (
    _PNGTUBER_CARD_MODEL_DIR,
    _add_pngtuber_assets_to_character_zip,
    _copy_imported_pngtuber_assets,
    _restore_imported_pngtuber_avatar_config,
    _rewrite_imported_pngtuber_refs,
)
from .notify import notify_memory_server_reload

import json
import io
import os
import shutil
import asyncio
import copy
import struct
import zlib
from typing import Annotated
from datetime import datetime
from pathlib import Path
from utils.card_face_files import (
    card_asset_key,
    card_face_path,
    card_meta_path,
    is_card_rename_leftover,
    match_card_asset_files,
    normalize_card_asset_path,
    normalize_card_face_files,
    roster_loader,
    write_card_asset_beside_leftover,
)
from fastapi import APIRouter, Request, File, UploadFile, Form
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from ..system_router._shared import _validate_local_mutation_request
from ..shared_state import (
    get_config_manager,
    get_initialize_character_data,
    get_init_one_catgirl,
)
from utils.config_manager import (
    delete_reserved,
    ensure_catgirl_character_id,
    assign_new_character_uid,
    get_character_uid,
    get_reserved,
    set_reserved,
)
from utils.asyncio_executor import to_thread_through_cancellation
from utils.file_utils import atomic_write_bytes, atomic_write_json_async, read_json_async
from utils.frontend_utils import (
    is_user_imported_model,
    is_valid_live2d_model_name as _is_valid_live2d_model_name,
)
from services.model_workshop.catalog import find_model_directory
from utils.cloudsave_runtime import MaintenanceModeError
from utils.character_memory import (
    asave_characters_with_recent_activation,
    character_config_mutation_lock,
)
from config import (
    BUILTIN_LIVE2D_MODEL_NAMES,
)

_MAX_PORTRAIT_IMAGE_PIXELS = 100_000_000


def _check_portrait_image_dimensions(img) -> None:
    """Enforce pixel-count limit without mutating PIL's global Image.MAX_IMAGE_PIXELS."""
    width, height = getattr(img, "size", (0, 0))
    if width <= 0 or height <= 0 or (width * height) > _MAX_PORTRAIT_IMAGE_PIXELS:
        raise ValueError("Portrait image dimensions exceed allowed limit")


def _is_live2d_search_root(model_dir: str | os.PathLike, config_mgr) -> bool:
    """Return True when ``model_dir`` resolves to a Live2D search root itself."""
    try:
        resolved_dir = Path(model_dir).resolve()
    except OSError:
        return True
    candidate_roots: list[Path] = [Path("static"), Path("static") / "live2d"]
    if config_mgr is not None:
        for attr in ("live2d_dir", "readable_live2d_dir"):
            try:
                val = getattr(config_mgr, attr, None)
                if isinstance(val, (str, os.PathLike)):
                    candidate_roots.append(Path(val))
            except Exception:
                pass
        try:
            proj_root = getattr(config_mgr, "project_root", None)
            if isinstance(proj_root, (str, os.PathLike)):
                candidate_roots.append(Path(proj_root) / "static")
                candidate_roots.append(Path(proj_root) / "static" / "live2d")
        except Exception:
            pass
    for root in candidate_roots:
        try:
            if resolved_dir == root.resolve():
                return True
        except OSError:
            continue
    return False


def _card_mmd_folder_name(name: str) -> str:
    """Return an archive folder name for an MMD model that survives card import.

    The card importer skips ``model/pngtuber/`` (PNGTuber assets), and the MMD
    router keeps its own files in ``animation/`` and ``emotion_config/`` and
    hides models placed there, so those names get an ``_mmd`` suffix. They are
    matched casefolded because macOS and Windows treat them case-insensitively.
    A name made only of dots (the stem of ``..pmx`` or ``...pmx``) would be
    collapsed out of the archive path, so it gets a plain fallback name.
    """
    if not name.strip('.'):
        name = 'mmd_model'
    from ..mmd_router import RESERVED_DIRS as mmd_reserved_dirs

    reserved = {_PNGTUBER_CARD_MODEL_DIR.casefold(), *(d.casefold() for d in mmd_reserved_dirs)}
    return f"{name}_mmd" if name.casefold() in reserved else name


def _add_mmd_model_to_card_zip(zf, model_full_path: Path, mmd_dir: str | os.PathLike) -> bool:
    """Pack one user MMD model into a character card archive.

    A model imported as a folder ships with that folder, which also holds its
    textures. A model uploaded as a single file lives directly in the MMD root,
    and that parent is the whole user MMD directory (other models, animations,
    emotion configs), so only the model file itself is packed, under a folder
    named after it so the card importer still recognizes it as an MMD folder.

    The paths are compared lexically, so a model folder that is a link to
    another drive still exports. Returns False, packing nothing, when the
    model path points outside the MMD directory.
    """
    root_abs = os.path.normcase(os.path.abspath(mmd_dir))
    model_parent_dir = model_full_path.parent
    parent_abs = os.path.normcase(os.path.abspath(model_parent_dir))
    try:
        inside_root = os.path.commonpath([root_abs, parent_abs]) == root_abs
    except ValueError:  # Different drives on Windows.
        inside_root = False
    if not inside_root:
        logger.warning(f'MMD模型不在用户MMD目录内，跳过打包: {model_full_path}')
        return False

    if not model_full_path.is_file():
        logger.warning(f'MMD模型路径不是文件，跳过打包: {model_full_path}')
        return False

    if parent_abs == root_abs:
        folder_name = _card_mmd_folder_name(model_full_path.stem)
        zf.write(model_full_path, f"model/{folder_name}/{model_full_path.name}")
        logger.info(
            f'已添加MMD模型文件 {model_full_path.name} 到压缩包'
            '（单文件模型：MMD根目录里的其他文件，包括贴图，不会一起打包）'
        )
        return True

    model_folder_name = _card_mmd_folder_name(model_parent_dir.name)
    model_files_added = 0
    for root, _dirs, files in os.walk(model_parent_dir):
        for file in files:
            file_path = Path(root) / file
            arc_name = f"model/{model_folder_name}/{file_path.relative_to(model_parent_dir)}"
            zf.write(file_path, arc_name)
            model_files_added += 1
    logger.info(f'已添加MMD模型文件夹 {model_folder_name} 的 {model_files_added} 个文件到压缩包')
    return True


def _strip_local_character_identity(character_payload: dict) -> dict:
    """Drop the stable local character id from an exported character payload.

    ``_reserved.character_uid`` identifies this character on this machine only;
    a card imported elsewhere gets its own id, so exports never carry it.
    Mutates and returns ``character_payload`` (callers pass their own copy).
    """
    delete_reserved(character_payload, 'character_uid')
    delete_reserved(character_payload, 'character_id')
    return character_payload


def _is_bound_to_builtin_live2d(catgirl_data: dict, live2d_name: str, live2d_path: str) -> bool:
    """Return True when the character's Live2D binding points at a bundled built-in model.

    A user-imported model may share a built-in's name; the saved asset_source (or a
    /user_live2d prefix on legacy bindings) tells which one the character displays.
    """
    if live2d_name not in BUILTIN_LIVE2D_MODEL_NAMES:
        return False
    asset_source = str(get_reserved(catgirl_data, 'avatar', 'asset_source', default='') or '').strip().lower()
    if asset_source in ('local', 'local_imported'):
        return False
    if asset_source:
        return True
    normalized_path = str(live2d_path or '').strip().replace('\\', '/')
    return not normalized_path.startswith(('/user_live2d/', '/user_live2d_local/'))


# Key repeats per XOR chunk; keeps peak memory near a small multiple of the
# chunk (about 850 KB with the 13-byte .nekocfg key), not of the whole input.
_XOR_CHUNK_KEY_REPEATS = 1 << 16


def _xor_obfuscate(data: bytes, key: bytes) -> bytes:
    """XOR ``data`` with a repeating ``key``; the same call obfuscates and restores.

    This only keeps users from editing a .nekocfg by accident; it is not
    encryption. Each chunk is XORed as one big integer instead of byte by byte:
    an uploaded card can be up to MAX_UPLOAD_SIZE, and a Python loop over that
    many bytes takes seconds. Chunks are whole multiples of the key, so the key
    stays aligned across chunk boundaries.
    """
    if not data:
        return b''
    chunk_size = len(key) * _XOR_CHUNK_KEY_REPEATS
    key_stream = int.from_bytes(key * _XOR_CHUNK_KEY_REPEATS, 'big')
    out = bytearray()
    for start in range(0, len(data), chunk_size):
        piece = data[start:start + chunk_size]
        size = len(piece)
        # The first ``size`` bytes of the key stream, as an integer.
        piece_key = key_stream >> (8 * (chunk_size - size))
        out += (int.from_bytes(piece, 'big') ^ piece_key).to_bytes(size, 'big')
    return bytes(out)


def _load_obfuscated_json(path, key: bytes):
    """Read an XOR-obfuscated JSON file and parse it.

    Blocking (file read, XOR, decode, parse); callers run it in a worker thread.
    Raises ``UnicodeDecodeError`` / ``json.JSONDecodeError`` on bad content.
    """
    with open(path, 'rb') as f:
        data = f.read()
    return json.loads(_xor_obfuscate(data, key).decode('utf-8'))


def _embed_zip_file_in_png(png_data: bytes, zip_path) -> bytes:
    """Read a finished card archive from disk and embed it into the card PNG.

    Blocking (file read plus a CRC over the whole archive); callers run it in a
    worker thread.
    """
    with open(zip_path, 'rb') as f:
        zip_data = f.read()
    return _embed_zip_in_png_chunk(png_data, zip_data)


def _embed_zip_in_png_chunk(png_data: bytes, zip_data: bytes) -> bytes:
    """Embed ZIP data into a PNG ancillary private chunk (the neKo chunk), inserted before IEND.

    The resulting file is still a valid PNG; any image viewer / Electron can preview it normally.
    """
    # PNG IEND chunks are fixed at 12 bytes: 00 00 00 00  49 45 4E 44  AE 42 60 82
    if len(png_data) < 12 or png_data[-12:-4] != b'\x00\x00\x00\x00IEND':
        raise ValueError("Invalid PNG: IEND chunk not found at end of file")

    iend = png_data[-12:]
    before_iend = png_data[:-12]

    # Build neKo chunk: length(4B, big-endian) + type(4B) + data + CRC32(4B)
    chunk_type = b'neKo'
    chunk_length = struct.pack('>I', len(zip_data))
    chunk_crc = struct.pack('>I', zlib.crc32(chunk_type + zip_data) & 0xFFFFFFFF)

    neko_chunk = chunk_length + chunk_type + zip_data + chunk_crc
    return before_iend + neko_chunk + iend


@router.get('/character-card/list')
async def get_character_cards():
    """Get all character cards in the character_cards folder."""
    try:
        # Get the config_manager instance
        config_mgr = get_config_manager()

        # Ensure character_cards exists
        config_mgr.ensure_chara_directory()

        # Read all .chara.json files under character_cards concurrently
        # Serial awaits require N thread switches/JSON parses with many cards, making endpoint latency grow linearly
        candidate_filenames = [f for f in os.listdir(config_mgr.chara_dir) if f.endswith('.chara.json')]

        async def _read_one_card(filename: str):
            file_path = os.path.join(config_mgr.chara_dir, filename)
            try:
                data = await read_json_async(file_path)
                if data and data.get('name'):
                    _sync_catgirl_field_order(data)
                    return {
                        'id': filename[:-11],  # Remove the .chara.json suffix
                        'name': data['name'],
                        'description': data.get('description', ''),
                        'tags': data.get('tags', []),
                        'rawData': data,
                        'path': file_path,
                    }
            except Exception as e:
                logger.error(f"读取角色卡文件 {filename} 时出错: {e}")
            return None

        results = await asyncio.gather(
            *(_read_one_card(fn) for fn in candidate_filenames),
            return_exceptions=False,
        )
        character_cards = [r for r in results if r is not None]

        logger.info(f"已加载 {len(character_cards)} 个角色卡")
        return {"success": True, "character_cards": character_cards}
    except Exception as e:
        logger.error(f"获取角色卡列表失败: {e}")
        return {"success": False, "error": str(e)}


class _CardsMutationGuardedRoute(APIRoute):
    """Reject unauthenticated or cross-site mutations before FastAPI parses bodies."""

    def get_route_handler(self):
        downstream = super().get_route_handler()

        async def guarded(request: Request):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                payload = None
                path = request.url.path
                is_json_route = any(
                    path.endswith(suffix)
                    for suffix in (
                        "/catgirl/save-to-model-folder",
                        "/character-card/save",
                        "/card-meta",
                    )
                )
                if is_json_route:
                    media_type = (
                        request.headers.get("content-type", "")
                        .split(";", 1)[0]
                        .strip()
                        .lower()
                    )
                    if media_type != "application/json":
                        return JSONResponse(
                            {"success": False, "error": "Content-Type must be application/json"},
                            status_code=415,
                        )
                    raw_body = await request.body()
                    try:
                        decoded = json.loads(raw_body.decode("utf-8")) if raw_body else None
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        return JSONResponse(
                            {"success": False, "error": "请求体必须是合法的JSON格式"},
                            status_code=400,
                        )
                    if not isinstance(decoded, dict):
                        return JSONResponse(
                            {"success": False, "error": "请求体必须是JSON对象"},
                            status_code=400,
                        )
                    payload = decoded

                rejected = _validate_local_mutation_request(
                    request,
                    payload=payload,
                    error_defaults={"success": False},
                )
                if rejected is not None:
                    return rejected

            return await downstream(request)

        return guarded


mutation_router = APIRouter(route_class=_CardsMutationGuardedRoute)


@mutation_router.post('/catgirl/save-to-model-folder')
async def save_catgirl_to_model_folder(request: Request):
    """Save the character card into the model's folder."""
    try:
        data = await request.json()
        chara_data = data.get('charaData')
        model_name = data.get('modelName')  # Receive model names instead of paths
        file_name = data.get('fileName')

        if not chara_data or not model_name or not file_name:
            return JSONResponse({"success": False, "error": "缺少必要参数"}, status_code=400)

        if not _is_valid_live2d_model_name(model_name):
            return JSONResponse({"success": False, "error": "非法模型名称"}, status_code=400)

        # Use find_model_directory to locate the model's actual filesystem path
        model_folder_path, _ = find_model_directory(model_name)

        # Check model-directory existence
        if not model_folder_path:
            return JSONResponse({"success": False, "error": f"无法找到模型目录: {model_name}"}, status_code=404)

        # Allow writes only to user-imported models in user directories, never Workshop/static models or search roots
        config_mgr = get_config_manager()
        is_user_model = is_user_imported_model(model_folder_path, config_mgr)

        if not is_user_model or _is_live2d_search_root(model_folder_path, config_mgr):
            return JSONResponse(
                status_code=403,
                content={
                    "success": False,
                    "error": "只能保存到用户导入的模型目录。请先导入模型到用户模型目录后再保存。"
                }
            )

        # Ensure the model folder exists
        if not os.path.exists(model_folder_path):
            os.makedirs(model_folder_path, exist_ok=True)
            logger.info(f"已创建模型文件夹: {model_folder_path}")

        # Prevent traversal: permit filenames only, not paths
        if not isinstance(file_name, str):
            return JSONResponse({"success": False, "error": "非法文件名"}, status_code=400)
        safe_name = os.path.basename(file_name)
        if (
            safe_name != file_name
            or not safe_name
            or safe_name in {".", ".."}
            or ".." in safe_name
            or safe_name.startswith(("/", "\\"))
            or any(ch in safe_name for ch in ("/", "\\", ":", "\x00"))
        ):
            return JSONResponse({"success": False, "error": "非法文件名"}, status_code=400)

        # Save the character card into the model folder
        file_path = os.path.join(model_folder_path, safe_name)
        target_path_obj = Path(file_path)
        resolved_model_folder = Path(model_folder_path).resolve()
        if (
            target_path_obj.is_symlink()
            or not target_path_obj.resolve().is_relative_to(resolved_model_folder)
        ):
            return JSONResponse({"success": False, "error": "非法文件路径"}, status_code=400)
        await atomic_write_json_async(file_path, chara_data, ensure_ascii=False, indent=2)

        logger.info(f"角色卡已成功保存到模型文件夹: {file_path}")
        return {"success": True, "path": file_path, "modelFolderPath": model_folder_path}
    except Exception as e:
        logger.error(f"保存角色卡到模型文件夹失败: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@mutation_router.post('/character-card/save')
async def save_character_card(request: Request):
    # Parse the body BEFORE taking the transaction: ``request.json()`` awaits
    # the client's socket, and a slow or stalled upload would otherwise hold the
    # process-wide characters.json lock for the whole transfer, blocking every
    # other character mutation (add/rename/delete/import, workshop sync,
    # language preference).  Same ordering as rename_catgirl / add_catgirl.
    try:
        data = await request.json()
    except Exception as e:
        logger.warning(f"解析角色卡保存请求体失败: {e}")
        return JSONResponse({"success": False, "error": "请求体必须是合法的JSON格式"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"success": False, "error": "请求体必须是JSON对象"}, status_code=400)
    async with character_config_mutation_lock:
        return await _save_character_card_serialized(data)


async def _save_character_card_serialized(data: dict):
    """Save the character card to characters.json."""
    try:
        chara_data = data.get('charaData')
        character_card_name = data.get('character_card_name')

        if not chara_data or not character_card_name:
            return JSONResponse({"success": False, "error": "缺少必要参数"}, status_code=400)

        # Get the config_manager instance
        _config_manager = get_config_manager()

        # Load existing characters.json
        characters = await _config_manager.aload_characters()

        # Ensure the '猫娘' (neko) key exists
        if '猫娘' not in characters:
            characters['猫娘'] = {}

        # Get the character-card name (profile name)
        # Support Chinese and English field names
        chara_name = chara_data.get('档案名') or chara_data.get('name') or character_card_name
        existing_catgirls = characters.get('猫娘') if isinstance(characters.get('猫娘'), dict) else {}
        normalized_chara_name = chara_name.strip() if isinstance(chara_name, str) else ""
        name_error = _validate_profile_name(
            chara_name,
            allow_reserved_route=bool(normalized_chara_name and normalized_chara_name in existing_catgirls),
        )
        if name_error:
            return JSONResponse({"success": False, "error": f"角色名称无效: {name_error}"}, status_code=400)
        chara_name = str(chara_name).strip()
        is_new_character = chara_name not in characters['猫娘']
        if is_new_character:
            refusal = await _visit_name_refusal(_config_manager, chara_name, "角色名称")
            if refusal is not None:
                return refusal
        previous_catgirl_data = copy.deepcopy(characters['猫娘'].get(chara_name, {}))
        filtered_chara_data = _filter_mutable_catgirl_fields(chara_data)

        # Build neko data with nonempty fields only
        catgirl_data = {}
        for k, v in filtered_chara_data.items():
            if k != '档案名' and k != 'name':
                if v:  # Save nonempty fields only
                    catgirl_data[k] = v

        # Preserve all existing system/reserved fields when overwriting a same-named character.
        if not is_new_character and isinstance(previous_catgirl_data, dict):
            for k, v in previous_catgirl_data.items():
                if k in CHARACTER_RESERVED_FIELD_SET:
                    catgirl_data[k] = copy.deepcopy(v)
            if (
                isinstance(catgirl_data.get("_reserved"), dict)
                and "field_order" in catgirl_data["_reserved"]
            ):
                _sync_catgirl_field_order(catgirl_data)

        # Preserve system identity when updating same-named cards; new cards cannot import packaged identities.
        previous_character_id = get_reserved(
            previous_catgirl_data,
            "character_id",
            default="",
        )
        if previous_character_id:
            set_reserved(catgirl_data, "character_id", previous_character_id)
        else:
            ensure_catgirl_character_id(catgirl_data)
        # Stable IDs: retain the original when replacing characters; generate new IDs for new characters, since cards contain none.
        previous_uid = get_character_uid(previous_catgirl_data)
        if previous_uid:
            set_reserved(catgirl_data, 'character_uid', previous_uid)
        else:
            assign_new_character_uid(catgirl_data)

        # Update or create neko data
        characters['猫娘'][chara_name] = catgirl_data

        # Save characters.json
        publish_cancelled = False
        if is_new_character:
            publish_cancelled = await asave_characters_with_recent_activation(
                _config_manager, characters, chara_name,
            )
        else:
            # Saving the original values also adopts the placeholder.
            retain_profile(catgirl_data)
            await _config_manager.asave_characters(characters)
        prompt_fields_changed = (
            is_new_character
            or _catgirl_prompt_fields_changed(previous_catgirl_data, catgirl_data)
        )

        if is_new_character:
            pending_mark_ok, pending_mark_error = await _mark_new_character_greeting_pending_safe(_config_manager, chara_name, "character_card_save")
        else:
            pending_mark_ok = True
            pending_mark_error = ""

        if prompt_fields_changed:
            context_refresh_result = await _refresh_catgirl_context_after_profile_change(
                _config_manager,
                chara_name,
                characters,
                is_new=is_new_character,
            )
        else:
            init_one_catgirl = get_init_one_catgirl()
            await init_one_catgirl(chara_name, is_new=is_new_character)
            context_refresh_result = {
                "context_refreshed": False,
                "recent_history_cleared": False,
                "reload_notified": False,
                "session_restarted": False,
            }

        memory_server_reloaded = True
        if is_new_character:
            memory_server_reloaded = await notify_memory_server_reload(
                reason=f"角色卡保存新角色: {chara_name}",
                resume_derived_task_names=(chara_name,),
            )

        logger.info(f"角色卡已成功保存到characters.json: {chara_name}")
        result: dict = {
            "success": True,
            "character_card_name": chara_name,
            "memory_server_reloaded": memory_server_reloaded,
            **context_refresh_result,
        }
        if not pending_mark_ok:
            result["partial_success"] = True
            result["pending_mark_ok"] = False
            result["pending_mark_failed"] = True
            result["pending_mark_error"] = pending_mark_error
        if publish_cancelled:
            raise asyncio.CancelledError
        return result
    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.error(f"保存角色卡到characters.json失败: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@router.get('/catgirl/{name}/export')
async def export_catgirl_card(name: str):
    """Export a neko character card as a PNG image (with embedded archive data of the model and profile).

    Export flow:
    1. Fetch the neko's profile data
    2. If a non-default model is in use, pack the model files into the archive
    3. Append the archive data to the PNG image
    4. Return the PNG image for download

    Note: built-in models (BUILTIN_LIVE2D_MODEL_NAMES) are never included in the export,
    but a user-imported model that shadows a built-in name is.
    """
    import zipfile
    import tempfile
    from pathlib import Path
    from urllib.parse import quote

    try:
        _config_manager = get_config_manager()
        characters = await _config_manager.aload_characters()

        if name not in characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

        catgirl_data = characters['猫娘'][name]

        # Create a temporary directory
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            zip_path = temp_path / 'character_data.zip'

            # Pack the profile and model files in a worker thread: compressing a large
            # model takes seconds and would otherwise stall every other request on the
            # shared event loop.
            def _write_card_archive() -> tuple[bool, str]:
                with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                    # 1. Add character-setting JSON containing every field except explicit omissions
                    # Define omitted fields
                    FIELDS_TO_EXCLUDE = {'cursor_follow', 'physics', 'voice_id'}

                    def filter_excluded_fields(data):
                        """Recursively filter out the specified fields."""
                        if isinstance(data, dict):
                            return {
                                k: filter_excluded_fields(v)
                                for k, v in data.items()
                                if k not in FIELDS_TO_EXCLUDE
                            }
                        elif isinstance(data, list):
                            return [filter_excluded_fields(item) for item in data]
                        else:
                            return data

                    chara_json = _strip_local_character_identity({
                        '档案名': name,
                        **filter_excluded_fields(catgirl_data)
                    })
                    zf.writestr('character.json', json.dumps(chara_json, ensure_ascii=False, indent=2))

                    # 2. Check and add model files
                    model_type = get_reserved(catgirl_data, 'avatar', 'model_type', default='live2d', legacy_keys=('model_type',))
                    model_added = False

                    if model_type == 'live2d':
                        # Get the Live2D model path
                        live2d_path = get_reserved(
                            catgirl_data,
                            'avatar',
                            'live2d',
                            'model_path',
                            default='',
                            legacy_keys=('live2d',)
                        )

                        if live2d_path and live2d_path.strip():
                            # Parse the model name
                            live2d_name = live2d_path.replace('\\', '/').rstrip('/')
                            if live2d_name.endswith('.model3.json'):
                                live2d_name = live2d_name.split('/')[-2] if '/' in live2d_name else live2d_name.replace('.model3.json', '')
                            else:
                                live2d_name = live2d_name.split('/')[-1]

                            # Check bundled built-ins, which recipients already have and need not include
                            if _is_bound_to_builtin_live2d(catgirl_data, live2d_name, live2d_path):
                                logger.info(
                                    f'猫娘 {name} 使用的是内置模型 '
                                    f'{live2d_name}，跳过模型打包'
                                )
                            else:
                                # Locate the model directory
                                if not _is_valid_live2d_model_name(live2d_name):
                                    logger.warning(f'非法模型名称，跳过打包: {live2d_name}')
                                    model_dir = None
                                else:
                                    model_dir, _ = find_model_directory(live2d_name)
                                if (
                                    model_dir
                                    and not _is_live2d_search_root(model_dir, _config_manager)
                                    and os.path.exists(model_dir)
                                ):
                                    # Check whether this is a user-imported model
                                    if is_user_imported_model(model_dir, _config_manager):
                                        # Add model files to the archive
                                        model_files_added = 0
                                        for root, _dirs, files in os.walk(model_dir):
                                            for file in files:
                                                file_path = Path(root) / file
                                                arc_name = f"model/{live2d_name}/{file_path.relative_to(model_dir)}"
                                                zf.write(file_path, arc_name)
                                                model_files_added += 1
                                        logger.info(f'已添加模型 {live2d_name} 的 {model_files_added} 个文件到压缩包')
                                        model_added = True
                                    else:
                                        logger.warning(f'模型 {live2d_name} 不是用户导入的模型，跳过打包')
                                else:
                                    logger.warning(f'找不到模型目录: {live2d_name}')

                    elif model_type in ('vrm', 'live3d'):
                        # Handle VRM/MMD models
                        vrm_path = get_reserved(catgirl_data, 'avatar', 'vrm', 'model_path', default='')
                        mmd_path = get_reserved(catgirl_data, 'avatar', 'mmd', 'model_path', default='')

                        # Handle MMD first, requiring whole-folder export
                        if mmd_path and mmd_path.strip():
                            # Resolve the MMD model path
                            mmd_path = mmd_path.replace('\\', '/')
                            if mmd_path.startswith('/user_mmd/'):
                                model_file_name = mmd_path.replace('/user_mmd/', '')
                                model_full_path = _config_manager.mmd_dir / model_file_name

                                if model_full_path and model_full_path.exists():
                                    # Export the model's folder (textures and other dependencies);
                                    # a single-file upload in the MMD root ships the file alone.
                                    if _add_mmd_model_to_card_zip(zf, model_full_path, _config_manager.mmd_dir):
                                        model_added = True
                                else:
                                    logger.warning(f'找不到MMD模型文件: {mmd_path}')

                        # Handle VRM models as single files
                        elif vrm_path and vrm_path.strip():
                            vrm_path = vrm_path.replace('\\', '/')
                            if vrm_path.startswith('/user_vrm/'):
                                model_file_name = vrm_path.replace('/user_vrm/', '')
                                model_full_path = _config_manager.vrm_dir / model_file_name

                                if model_full_path and model_full_path.exists():
                                    arc_name = f"model/{model_full_path.name}"
                                    zf.write(model_full_path, arc_name)
                                    logger.info(f'已添加VRM模型到压缩包: {model_full_path.name}')
                                    model_added = True
                                else:
                                    logger.warning(f'找不到VRM模型文件: {vrm_path}')

                    elif model_type == 'pngtuber':
                        if _add_pngtuber_assets_to_character_zip(zf, catgirl_data, _config_manager):
                            model_added = True
                return model_added, model_type

            model_added, model_type = await to_thread_through_cancellation(_write_card_archive)

            # 3. Read card-face metadata sidecar (author / creation time)
            def _read_sidecar(roster_names):
                meta_path = card_meta_path(_config_manager, name, roster_names)
                return meta_path, meta_path.exists(), _read_card_meta(meta_path)

            # Read without the character lock first: most exports only read, and
            # the lock can be held for a long time by imports or Workshop syncs.
            # The roster is re-read: characters may have changed while the
            # archive was being written.
            _roster_names = list(((await _config_manager.aload_characters()).get('猫娘') or {}).keys())
            _sidecar_meta_path, _sidecar_existed, _sidecar_meta = await asyncio.to_thread(
                _read_sidecar, _roster_names,
            )
            now_iso = datetime.now().isoformat(timespec='seconds')
            # Prefer existing creation time; if absent, use current time and persist it in the sidecar,
            # preventing repeated refreshes on subsequent exports.
            if not str(_sidecar_meta.get('created_at') or '').strip():
                # Write-back path: take the lock like the other card writers, so a
                # concurrent case-normalizing rename cannot move the sidecar away
                # between the read and the write, then read again under it.
                async with character_config_mutation_lock:
                    now_iso = datetime.now().isoformat(timespec='seconds')
                    # Re-read: the character or its sidecar may have changed
                    # while waiting for the lock.
                    _current_catgirls = (await _config_manager.aload_characters()).get('猫娘') or {}
                    _roster_names = list(_current_catgirls.keys())
                    _sidecar_meta_path, _sidecar_existed, _sidecar_meta = await asyncio.to_thread(
                        _read_sidecar, _roster_names,
                    )
                    _existing_created_at = str(_sidecar_meta.get('created_at') or '').strip()
                    if not _existing_created_at and name in _current_catgirls:
                        try:
                            _config_manager.ensure_card_faces_directory()
                            # Written back to the file that was read (possibly differing
                            # only in case); export does not rename card files.
                            _new_meta = dict(_sidecar_meta)
                            _new_meta['created_at'] = now_iso
                            if not _new_meta.get('updated_at'):
                                _new_meta['updated_at'] = now_iso
                            # Infer origin only when the sidecar was absent and origin is default (None/empty/'self'),
                            # preserving existing self defaults or user choices.
                            if not _sidecar_existed and _new_meta.get('origin') in (None, '', 'self'):
                                _new_meta['origin'] = _detect_card_origin_from_character(catgirl_data or {})
                            await to_thread_through_cancellation(_write_card_meta, _sidecar_meta_path, _new_meta)
                        except Exception as _meta_persist_err:
                            logger.warning(f"[导出角色卡] 回写创建时间到 sidecar 失败: {_meta_persist_err}")
            _author = str(_sidecar_meta.get('author') or '').strip()[:64]
            _created_at = str(_sidecar_meta.get('created_at') or '').strip() or now_iso

            # 4. Add metadata file
            metadata = {
                'version': '1.0',
                'export_time': now_iso,
                'character_name': name,
                'author': _author,
                'created_at': _created_at,
                'model_included': model_added,
                'model_type': model_type
            }

            def _append_metadata() -> None:
                with zipfile.ZipFile(zip_path, 'a', zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr('metadata.json', json.dumps(metadata, ensure_ascii=False, indent=2))

            await to_thread_through_cancellation(_append_metadata)

            # 5. Get card artwork: prefer saved card_faces/{name}.png,
            #    falling back to generated artwork only when absent.
            from utils.screenshot_utils import _validate_image_data
            saved_face_path = await asyncio.to_thread(
                card_face_path, _config_manager, name, _roster_names,
            )
            png_data = None
            if saved_face_path.exists():
                try:
                    png_data = await asyncio.to_thread(saved_face_path.read_bytes)
                    validated = await asyncio.to_thread(_validate_image_data, png_data)
                    if validated is None:
                        logger.warning(f"[导出角色卡] 已保存卡面验证失败，回退到合成图")
                        png_data = None
                    elif not png_data.startswith(b'\x89PNG\r\n\x1a\n'):
                        try:
                            from PIL import Image
                            from io import BytesIO
                            img = await asyncio.to_thread(Image.open, BytesIO(png_data))
                            buf = BytesIO()
                            await asyncio.to_thread(img.save, buf, format='PNG')
                            png_data = buf.getvalue()
                        except Exception as _conv_err:
                            logger.warning(f"[导出角色卡] 卡面非 PNG 且重新编码失败，回退到合成图: {_conv_err}")
                            png_data = None
                    if png_data is not None:
                        png_data = await asyncio.to_thread(_strip_legacy_card_face_header, png_data)
                except Exception as _read_err:
                    logger.warning(f"[导出角色卡] 读取已保存卡面失败，回退到合成图: {_read_err}")
                    png_data = None

            if png_data is None:
                # Fallback: generate a default rectangular character-card image
                def _render_default_card_png() -> bytes:
                    from PIL import Image
                    width, height = 600, 800
                    with Image.new('RGB', (width, height), color='#E8F4F8') as img:
                        buf = io.BytesIO()
                        img.save(buf, format='PNG')
                        return buf.getvalue()

                png_data = await to_thread_through_cancellation(_render_default_card_png)

            # 6. Embed archive bytes in PNG neKo chunks, valid PNG chunks previewable in Electron
            combined_data = await to_thread_through_cancellation(_embed_zip_file_in_png, png_data, zip_path)

            # 7. Return a file download
            from urllib.parse import quote

            safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '-', '_', '·', '•') or '\u4e00' <= c <= '\u9fff').strip()
            if not safe_name:
                safe_name = "character_card"
            original_filename = f"{safe_name}.png"
            encoded_filename = quote(original_filename, safe='')
            content_disposition = f"attachment; filename*=UTF-8''{encoded_filename}"
            try:
                ascii_filename = original_filename.encode('ascii').decode('ascii')
            except UnicodeEncodeError:
                ascii_filename = "character_card.png"

            return Response(
                content=combined_data,
                # Use octet-stream to prevent browser image previews in new tabs,
                # working with frontend <a download> to start downloading.
                media_type='application/octet-stream',
                headers={
                    'Content-Disposition': content_disposition,
                    'X-Filename': ascii_filename,
                    'Cache-Control': 'no-store',
                }
            )

    except Exception as e:
        logger.exception(f"导出角色卡失败: {e}")
        return JSONResponse({'success': False, 'error': f'导出失败: {str(e)}'}, status_code=500)


@router.get('/catgirl/{name}/export-settings')
async def export_catgirl_settings_only(name: str):
    """Export only the neko profile (obfuscated, without model files).

    Export flow:
    1. Fetch the neko's profile data
    2. Filter out the specified fields
    3. Apply simple XOR obfuscation
    4. Return the obfuscated JSON file directly
    """
    from urllib.parse import quote

    # XOR obfuscation key, preventing accidental editing rather than providing secure encryption
    XOR_KEY = b'NEKOCHARA2024'

    try:
        _config_manager = get_config_manager()
        characters = await _config_manager.aload_characters()

        if name not in characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

        catgirl_data = characters['猫娘'][name]

        # Omitted fields: settings-only exports exclude model information
        FIELDS_TO_EXCLUDE = {'cursor_follow', 'physics', 'voice_id', '_reserved'}

        def filter_excluded_fields(data):
            """Recursively filter out the specified fields."""
            if isinstance(data, dict):
                return {
                    k: filter_excluded_fields(v)
                    for k, v in data.items()
                    if k not in FIELDS_TO_EXCLUDE
                }
            elif isinstance(data, list):
                return [filter_excluded_fields(item) for item in data]
            else:
                return data

        # Prepare character-setting JSON with filtered fields and no model information
        chara_json = {
            '档案名': name,
            **filter_excluded_fields(catgirl_data)
        }
        json_data = json.dumps(chara_json, ensure_ascii=False, indent=2).encode('utf-8')

        # Encrypt JSON data
        encrypted_data = _xor_obfuscate(json_data, XOR_KEY)

        # Build filename
        safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '-', '_', '·', '•') or '\u4e00' <= c <= '\u9fff').strip()
        if not safe_name:
            safe_name = "character_card"
        original_filename = f"{safe_name}_设定.nekocfg"
        encoded_filename = quote(original_filename, safe='')
        content_disposition = f"attachment; filename*=UTF-8''{encoded_filename}"

        try:
            ascii_filename = original_filename.encode('ascii').decode('ascii')
        except UnicodeEncodeError:
            ascii_filename = "character_settings.nekocfg"

        return Response(
            content=encrypted_data,
            media_type='application/octet-stream',
            headers={
                'Content-Disposition': content_disposition,
                'X-Filename': ascii_filename
            }
        )

    except Exception as e:
        logger.exception(f"导出设定失败: {e}")
        return JSONResponse({'success': False, 'error': f'导出失败: {str(e)}'}, status_code=500)


@mutation_router.post('/import-card')
async def import_character_card(
    zip_file: UploadFile = File(...),
    card_image: UploadFile = File(None),
):
    """Import a character card (a ZIP extracted from a PNG image).

    Optional parameters:
      - card_image: the original carrier PNG. If provided and no card face of the
        same name exists locally yet, it is stored directly as the character's
        card-face, following the legacy convention that the cover image is the card face.
    """
    import zipfile
    import tempfile
    import shutil
    from pathlib import Path

    # XOR obfuscation key, matching export, to prevent accidental editing
    XOR_KEY = b'NEKOCHARA2024'

    temp_dir = None
    try:
        # Create a temporary directory
        temp_dir = tempfile.mkdtemp()
        temp_path = Path(temp_dir)
        zip_path = temp_path / 'imported.zip'

        # Save the uploaded file with streaming reads and size limits
        try:
            file_buffer = await _read_limited_stream(zip_file, MAX_UPLOAD_SIZE)
            await to_thread_through_cancellation(zip_path.write_bytes, file_buffer.getvalue())
        except _UploadTooLargeError as e:
            logger.warning(f"[导入角色卡] 文件过大: {e}")
            return JSONResponse({'success': False, 'error': str(e)}, status_code=400)

        # Check for encrypted .nekocfg: directly encrypted data, not ZIP
        is_neko_file = zip_file.filename and zip_file.filename.endswith('.nekocfg')

        if is_neko_file:
            # Decrypt .nekocfg directly
            try:
                character_data = await to_thread_through_cancellation(_load_obfuscated_json, zip_path, XOR_KEY)
            except (json.JSONDecodeError, UnicodeDecodeError) as e:
                logger.warning(f"[导入角色卡] 解析 .nekocfg 文件失败: {e}")
                return JSONResponse({'success': False, 'error': f'角色卡解析失败: {str(e)}'}, status_code=400)
            if not isinstance(character_data, dict):
                return JSONResponse({'success': False, 'error': '角色卡数据格式无效'}, status_code=400)
            # .nekocfg is settings-only by design (export strips _reserved and
            # ships no model assets), so give the shared PNGTuber-restore tail
            # an empty source instead of the raw card: a hand-crafted file
            # carrying _reserved.avatar would otherwise restore image paths
            # that were never extracted locally.
            imported_card_character_data = {}
            character_data = _filter_mutable_catgirl_fields(character_data)
            character_name = str(character_data.get('档案名', '')).strip()
            character_data['档案名'] = character_name
            name_error = _validate_profile_name(character_name)
            if name_error:
                return JSONResponse({'success': False, 'error': f'角色名称无效: {name_error}'}, status_code=400)
            metadata = {'encrypted': True, 'model_included': False}
        else:
            # Extract ZIP for PNG character cards safely to prevent Zip Slip
            MAX_TOTAL_UNCOMPRESSED = 500 * 1024 * 1024  # 500 MB total extracted-size limit
            MAX_MEMBER_UNCOMPRESSED = 100 * 1024 * 1024  # 100 MB per-file limit
            extract_path = temp_path / 'extracted'

            def _extract_card_zip() -> None:
                extract_path.mkdir()
                resolved_extract_path = extract_path.resolve()
                total_uncompressed_size = 0
                with zipfile.ZipFile(zip_path, 'r') as zf:
                    for member in zf.namelist():
                        member_path = Path(member)
                        if member_path.is_absolute() or '..' in member_path.parts or '\\' in member:
                            logger.warning(f"[导入角色卡] 跳过不安全的路径: {member}")
                            continue

                        zip_info = zf.getinfo(member)
                        member_size = zip_info.file_size
                        if total_uncompressed_size + member_size > MAX_TOTAL_UNCOMPRESSED:
                            logger.warning(f"[导入角色卡] 跳过文件，大小超出总限制: {member}")
                            continue
                        if member_size > MAX_MEMBER_UNCOMPRESSED:
                            logger.warning(f"[导入角色卡] 跳过文件，单文件大小超限: {member}")
                            continue

                        dest_path = extract_path / member_path
                        try:
                            dest_path.resolve().relative_to(resolved_extract_path)
                        except ValueError:
                            logger.warning(f"[导入角色卡] 跳过路径验证失败: {member}")
                            continue
                        if member.endswith('/'):
                            dest_path.mkdir(parents=True, exist_ok=True)
                        else:
                            dest_path.parent.mkdir(parents=True, exist_ok=True)
                            total_uncompressed_size += member_size
                            with zf.open(member) as src, open(dest_path, 'wb') as dst:
                                shutil.copyfileobj(src, dst, length=8192)

            await to_thread_through_cancellation(_extract_card_zip)

            # Read character settings, supporting encrypted/plaintext formats
            character_json_path = extract_path / 'character.json'
            character_json_encrypted_path = extract_path / 'character.json.encrypted'
            imported_card_character_data = {}

            if character_json_path.exists():
                # Unencrypted format
                try:
                    character_data = await read_json_async(character_json_path)
                except json.JSONDecodeError as e:
                    logger.warning(f"[导入角色卡] 解析 character.json 失败: {e}")
                    return JSONResponse({'success': False, 'error': f'角色卡解析失败: {str(e)}'}, status_code=400)
                if not isinstance(character_data, dict):
                    return JSONResponse({'success': False, 'error': '角色卡数据格式无效'}, status_code=400)
                imported_card_character_data = copy.deepcopy(character_data)
                character_data = _filter_mutable_catgirl_fields(character_data)
                character_name = str(character_data.get('档案名', '')).strip()
                character_data['档案名'] = character_name
                name_error = _validate_profile_name(character_name)
                if name_error:
                    return JSONResponse({'success': False, 'error': f'角色名称无效: {name_error}'}, status_code=400)
            elif character_json_encrypted_path.exists():
                # Encrypted format requires decryption
                try:
                    character_data = await to_thread_through_cancellation(
                        _load_obfuscated_json, character_json_encrypted_path, XOR_KEY,
                    )
                except (json.JSONDecodeError, UnicodeDecodeError) as e:
                    logger.warning(f"[导入角色卡] 解析加密 character.json 失败: {e}")
                    return JSONResponse({'success': False, 'error': f'角色卡解析失败: {str(e)}'}, status_code=400)
                if not isinstance(character_data, dict):
                    return JSONResponse({'success': False, 'error': '角色卡数据格式无效'}, status_code=400)
                imported_card_character_data = copy.deepcopy(character_data)
                character_data = _filter_mutable_catgirl_fields(character_data)
                character_name = str(character_data.get('档案名', '')).strip()
                character_data['档案名'] = character_name
                name_error = _validate_profile_name(character_name)
                if name_error:
                    return JSONResponse({'success': False, 'error': f'角色名称无效: {name_error}'}, status_code=400)
            else:
                return JSONResponse({'success': False, 'error': '角色卡文件损坏：缺少character.json'}, status_code=400)

            # Read metadata
            metadata_path = extract_path / 'metadata.json'
            metadata = {}
            if metadata_path.exists():
                metadata = await read_json_async(metadata_path)

        character_name = character_data.get('档案名', '未命名角色')

        _config_manager = get_config_manager()

        async with character_config_mutation_lock:
            characters = await _config_manager.aload_characters()

            # Resolve existing same-named characters with Windows-style (x) suffixes
            if character_name in characters.get('猫娘', {}):
                # Generate a new name
                base_name = character_name
                counter = 1
                while f"{base_name}({counter})" in characters.get('猫娘', {}):
                    counter += 1
                character_name = f"{base_name}({counter})"
                character_data['档案名'] = character_name
            refusal = await _visit_name_refusal(_config_manager, character_name, "角色名称")
            if refusal is not None:
                return refusal

            # Handle model files only outside .nekocfg imports
            imported_model_info = None  # Record imported model information for automatic selection
            pngtuber_rel_map: dict[str, str] = {}

            def _find_model3_json(directory):
                """Recursively find the .model3.json file."""
                for item in directory.iterdir():
                    if item.is_file() and item.name.lower().endswith('.model3.json'):
                        return item
                    elif item.is_dir():
                        result = _find_model3_json(item)
                        if result:
                            return result
                return None

            if not is_neko_file:
                model_dir = extract_path / 'model'
                if model_dir.exists() and model_dir.is_dir():
                    model_type = metadata.get('model_type', 'live2d')
                    pngtuber_rel_map = await asyncio.to_thread(
                        _copy_imported_pngtuber_assets,
                        model_dir,
                        _config_manager,
                    )
                    if pngtuber_rel_map:
                        character_data = _rewrite_imported_pngtuber_refs(character_data, pngtuber_rel_map)

                    for model_item in model_dir.iterdir():
                        if model_item.name == _PNGTUBER_CARD_MODEL_DIR:
                            continue
                        if model_item.is_dir():
                            # Distinguish Live2D and MMD model folders
                            # MMD folders usually contain .pmx/.pmd files
                            has_mmd_file = any(f.suffix.lower() in ('.pmx', '.pmd') for f in model_item.iterdir() if f.is_file())
                            # Live2D folders usually contain .model3.json files; search recursively
                            model3_file = _find_model3_json(model_item)
                            has_live2d_file = model3_file is not None

                            if has_mmd_file:
                                # MMD model folder with textures and other dependencies
                                original_model_name = model_item.name

                                # Resolve existing models with Windows-style (x) suffixes
                                model_name = original_model_name
                                target_model_dir = _config_manager.mmd_dir / model_name
                                counter = 1

                                while target_model_dir.exists():
                                    model_name = f"{original_model_name}({counter})"
                                    target_model_dir = _config_manager.mmd_dir / model_name
                                    counter += 1

                                # Copy the entire model folder
                                await asyncio.to_thread(shutil.copytree, model_item, target_model_dir)
                                logger.info(f'已导入MMD模型文件夹: {original_model_name} -> {model_name}')

                                # Locate the main .pmx/.pmd model file inside the folder
                                main_model_file = None
                                for f in target_model_dir.iterdir():
                                    if f.is_file() and f.suffix.lower() in ('.pmx', '.pmd'):
                                        main_model_file = f
                                        break

                                if main_model_file:
                                    imported_model_info = {
                                        'type': 'mmd',
                                        'name': model_name,
                                        'original_name': original_model_name,
                                        'path': f'/user_mmd/{model_name}/{main_model_file.name}'
                                    }
                                else:
                                    logger.warning(f'MMD模型文件夹中没有找到主模型文件: {model_name}')

                            elif has_live2d_file:
                                # Live2D model folder
                                original_model_name = model_item.name

                                # Resolve existing models with Windows-style (x) suffixes
                                model_name = original_model_name
                                target_model_dir = _config_manager.live2d_dir / model_name
                                counter = 1

                                while target_model_dir.exists():
                                    model_name = f"{original_model_name}({counter})"
                                    target_model_dir = _config_manager.live2d_dir / model_name
                                    counter += 1

                                # Copy model files
                                await asyncio.to_thread(shutil.copytree, model_item, target_model_dir)
                                logger.info(f'已导入Live2D模型: {original_model_name} -> {model_name}')

                                # Locate copied .model3.json files while retaining relative paths
                                model3_file = _find_model3_json(target_model_dir)
                                if model3_file:
                                    model3_filename = str(model3_file.relative_to(target_model_dir))
                                else:
                                    model3_filename = f'{model_name}.model3.json'
                                logger.info(f'找到 Live2D 模型文件: {model3_filename}')

                                # Record imported model information
                                imported_model_info = {
                                    'type': 'live2d',
                                    'name': model_name,
                                    'original_name': original_model_name,
                                    'model3_filename': model3_filename
                                }

                        elif model_item.is_file():
                            # VRM model file
                            model_file = model_item
                            original_model_name = model_file.stem  # Filename without extension
                            model_ext = model_file.suffix.lower()

                            if model_ext == '.vrm':
                                # VRM model
                                # Resolve existing models with Windows-style (x) suffixes
                                model_name = original_model_name
                                target_model_path = _config_manager.vrm_dir / f"{model_name}{model_ext}"
                                counter = 1

                                while target_model_path.exists():
                                    model_name = f"{original_model_name}({counter})"
                                    target_model_path = _config_manager.vrm_dir / f"{model_name}{model_ext}"
                                    counter += 1

                                await asyncio.to_thread(shutil.copy2, model_file, target_model_path)
                                logger.info(f'已导入VRM模型: {original_model_name} -> {model_name}')

                                # Record imported model information
                                imported_model_info = {
                                    'type': 'vrm',
                                    'name': model_name,
                                    'original_name': original_model_name,
                                    'path': f'/user_vrm/{model_name}{model_ext}'
                                }
                else:
                    logger.warning(f"[导入角色卡] model 目录不存在或不是目录: {model_dir}")

                # Automatically select the imported model for the neko
                # Store model configuration in the internal _reserved field
                if imported_model_info:
                    character_data['_reserved'] = character_data.get('_reserved', {})
                    character_data['_reserved']['avatar'] = character_data['_reserved'].get('avatar', {})

                    if imported_model_info['type'] == 'live2d':
                        model_name = imported_model_info['name']
                        model3_filename = imported_model_info.get('model3_filename', f'{model_name}.model3.json')
                        # Retain existing live2d settings, updating model_path only
                        character_data['_reserved']['avatar']['live2d'] = character_data['_reserved']['avatar'].get('live2d', {})
                        character_data['_reserved']['avatar']['live2d']['model_path'] = f'{model_name}/{model3_filename}'
                        character_data['_reserved']['avatar']['model_type'] = 'live2d'
                        # The files now live in the user import directory; bind there explicitly so a
                        # same-named built-in is neither displayed nor assumed on re-export.
                        character_data['_reserved']['avatar']['asset_source'] = 'local_imported'
                        character_data['_reserved']['avatar']['asset_source_id'] = ''
                        logger.info(f'已自动为角色 {character_name} 设置Live2D模型: {model_name}, 文件: {model3_filename}')

                    elif imported_model_info['type'] == 'vrm':
                        character_data['_reserved']['avatar']['vrm'] = character_data['_reserved']['avatar'].get('vrm', {})
                        character_data['_reserved']['avatar']['vrm']['model_path'] = imported_model_info['path']
                        character_data['_reserved']['avatar']['model_type'] = 'live3d'
                        logger.info(f'已自动为角色 {character_name} 设置VRM模型: {imported_model_info["name"]}')

                    elif imported_model_info['type'] == 'mmd':
                        # Retain existing mmd settings, including face customization/animation, updating model_path only
                        character_data['_reserved']['avatar']['mmd'] = character_data['_reserved']['avatar'].get('mmd', {})
                        character_data['_reserved']['avatar']['mmd']['model_path'] = imported_model_info['path']
                        character_data['_reserved']['avatar']['model_type'] = 'live3d'
                        logger.info(f'已自动为角色 {character_name} 设置MMD模型: {imported_model_info["name"]}')
                elif not pngtuber_rel_map:
                    logger.warning("[导入角色卡] 没有找到可导入的模型")

            character_data = _restore_imported_pngtuber_avatar_config(
                character_data,
                imported_card_character_data,
                pngtuber_rel_map,
            )

            # Add the character to characters.json
            if '猫娘' not in characters:
                characters['猫娘'] = {}

            # Remove the profile-name key, already used as the dictionary key
            chara_data_to_save = {k: v for k, v in character_data.items() if k != '档案名'}
            delete_reserved(chara_data_to_save, "character_id")
            ensure_catgirl_character_id(chara_data_to_save)
            # Imported characters are new: discard any external stable ID and generate another.
            assign_new_character_uid(chara_data_to_save)
            characters['猫娘'][character_name] = chara_data_to_save

            # Save to file
            publish_cancelled = await asave_characters_with_recent_activation(
                _config_manager, characters, character_name,
            )
            pending_mark_ok, pending_mark_error = await _mark_new_character_greeting_pending_safe(_config_manager, character_name, "import")

            # Refresh in-memory character data to synchronize disk and memory
            initialize_character_data = get_initialize_character_data()
            if initialize_character_data:
                await initialize_character_data()
            memory_server_reloaded = await notify_memory_server_reload(
                reason=f"导入角色卡: {character_name}",
                resume_derived_task_names=(character_name,),
            )

            # Write card-face metadata sidecar with origin=imported
            try:
                _config_manager.ensure_card_faces_directory()
                imported_author = ''
                imported_created_at = ''
                if isinstance(metadata, dict):
                    imported_author = str(metadata.get('author', '') or '').strip()[:64]
                    imported_created_at = str(metadata.get('created_at', '') or '').strip()[:32]
                    if not imported_created_at:
                        imported_created_at = str(metadata.get('export_time', '') or '').strip()[:32]
                now_iso = datetime.now().isoformat(timespec='seconds')
                # Prefer the source card's creation time; use current time only if absent
                created_at = imported_created_at or now_iso
                meta = {
                    'author': imported_author,
                    'origin': 'imported',
                    'created_at': created_at,
                    'updated_at': now_iso,
                }
                # The character is new: a file differing only in case is a leftover,
                # kept as a backup rather than overwritten.
                await to_thread_through_cancellation(
                    write_card_asset_beside_leftover,
                    _config_manager.card_face_meta_path(character_name), character_name,
                    list(characters['猫娘'].keys()),
                    lambda path: _write_card_meta(path, meta),
                )
            except Exception as meta_err:
                logger.warning(f"[导入角色卡] 写入卡面元数据失败: {meta_err}")
                partial_result = {
                    "success": True,
                    "partial_success": True,
                    "error": f"角色数据已导入，但卡面元数据写入失败: {meta_err}",
                    "card_meta_saved": False,
                    "character_name": character_name,
                    "pending_mark_ok": pending_mark_ok,
                    "memory_server_reloaded": memory_server_reloaded,
                }
                if not pending_mark_ok:
                    partial_result["pending_mark_failed"] = True
                    partial_result["pending_mark_error"] = pending_mark_error
                if publish_cancelled:
                    raise asyncio.CancelledError
                return JSONResponse(partial_result, status_code=200)

            # Legacy-card compatibility: when frontend uploads the carrier PNG and no local same-named card artwork exists,
            # use that PNG directly; neKo chunks do not affect quality.
            try:
                if card_image is not None and card_image.filename:
                    face_path = _config_manager.card_faces_dir / f"{character_name}.png"
                    # Only a face stored under the exact name counts as local artwork;
                    # a leftover differing only in case is backed up, not overwritten.
                    existing_face = await asyncio.to_thread(
                        card_face_path, _config_manager, character_name,
                        list(characters['猫娘'].keys()),
                    )
                    has_own_face = (
                        existing_face.name == face_path.name
                        and await asyncio.to_thread(existing_face.exists)
                    )
                    if not has_own_face:
                        try:
                            # Read the carrier PNG with a larger upload limit because it may embed ZIP data
                            face_buffer = await _read_limited_stream(card_image, MAX_UPLOAD_SIZE)
                            face_bytes = face_buffer.getvalue()
                        except _UploadTooLargeError as e:
                            logger.warning(f"[导入角色卡] 载体 PNG 超过上传限制，跳过保存: {e}")
                            face_bytes = b''
                        if face_bytes:
                            try:
                                def _reencode_card_face_png(raw_bytes: bytes) -> bytes | None:
                                    from utils.screenshot_utils import _validate_image_data

                                    validated = _validate_image_data(raw_bytes)
                                    if validated is None:
                                        return None
                                    try:
                                        img = validated
                                        if img.mode not in ('RGB', 'RGBA', 'L'):
                                            img = validated.convert('RGB')
                                        try:
                                            out = io.BytesIO()
                                            img.save(out, format='PNG')
                                            return out.getvalue()
                                        finally:
                                            if img is not validated:
                                                img.close()
                                    finally:
                                        validated.close()

                                valid_png = await to_thread_through_cancellation(_reencode_card_face_png, face_bytes)
                                if valid_png is None:
                                    logger.warning(f"[导入角色卡] 载体 PNG 验证失败，跳过保存")
                                elif len(valid_png) > MAX_CARD_FACE_SIZE:
                                    logger.warning(f"[导入角色卡] 重编码后的卡面图 ({len(valid_png)} bytes) 超过最大限制 ({MAX_CARD_FACE_SIZE} bytes)，跳过保存")
                                else:
                                    face_path = await to_thread_through_cancellation(
                                        write_card_asset_beside_leftover, face_path, character_name,
                                        list(characters['猫娘'].keys()),
                                        lambda path: atomic_write_bytes(path, valid_png),
                                    )
                                    logger.info(f"[导入角色卡] 已将载体 PNG 存为卡面: {face_path}")
                            except Exception as pil_err:
                                logger.warning(f"[导入角色卡] 卡面图 PNG 处理失败，跳过保存: {pil_err}")
            except Exception as face_err:
                logger.warning(f"[导入角色卡] 保存载体 PNG 为卡面失败: {face_err}")

        import_result: dict = {
            'success': True,
            'character_name': character_name,
            'message': f'角色卡 "{character_name}" 导入成功',
            'memory_server_reloaded': memory_server_reloaded,
        }
        if not pending_mark_ok:
            import_result['partial_success'] = True
            import_result['pending_mark_ok'] = False
            import_result['pending_mark_failed'] = True
            import_result['pending_mark_error'] = pending_mark_error
        if publish_cancelled:
            raise asyncio.CancelledError
        return JSONResponse(import_result)

    except zipfile.BadZipFile:
        logger.error("导入角色卡失败：无效的ZIP文件")
        return JSONResponse({'success': False, 'error': '无效的角色卡文件格式'}, status_code=400)
    except Exception as e:
        logger.exception(f"导入角色卡失败: {e}")
        return JSONResponse({'success': False, 'error': f'导入失败: {str(e)}'}, status_code=500)
    finally:
        # Clean up temporary directories
        if temp_dir and os.path.exists(temp_dir):
            await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)


# ====== Character-card artwork storage ======

# Default card-face metadata sidecar structure
def _default_card_meta(origin: str = 'self') -> dict:
    """Return the default card-face metadata."""
    return {
        'author': '',
        'origin': origin,  # self / imported / steam / molili
        'created_at': None,
        'updated_at': None,
    }


def _read_card_meta(meta_path) -> dict:
    """Read the sidecar JSON; returns defaults when the file is missing or corrupted."""
    try:
        if meta_path.exists():
            with open(meta_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                logger.warning(f"卡面元数据内容无效（非字典）{meta_path}: {type(data).__name__}")
                return _default_card_meta(origin=None)
            # Merge defaults to ensure complete fields
            merged = _default_card_meta()
            merged.update({k: v for k, v in data.items() if k in merged})
            return merged
    except Exception as e:
        logger.warning(f"读取卡面元数据失败 {meta_path}: {e}")
        return _default_card_meta(origin=None)
    return _default_card_meta()


def _write_card_meta(meta_path, meta: dict) -> None:
    """Write the sidecar JSON (atomic write). The caller must run ensure_card_faces_directory() first."""
    from utils.file_utils import atomic_write_json
    atomic_write_json(meta_path, meta, ensure_ascii=False, indent=2)


def _detect_card_origin_from_character(catgirl_data: dict) -> str:
    """Infer origin from the neko config (fallback when no sidecar exists).
    Based on the card's own source (character_origin.source), not the model source (avatar.asset_source),
    so swapping models never changes the card's origin label."""
    try:
        char_source = get_reserved(catgirl_data, 'character_origin', 'source', default='')
        if char_source == 'steam_workshop':
            return 'steam'
    except Exception:
        pass
    return 'self'


def _list_card_asset_files(faces_dir, suffix: str) -> tuple[list[str], list[str]]:
    """Names of the files in ``faces_dir`` ending in ``suffix`` (case-insensitive), and which are symlinks."""
    suffix_key = card_asset_key(suffix)
    with os.scandir(faces_dir) as entries:
        # Dot-prefixed entries are kept: legacy character names may start with
        # a dot (``.Carol.png``), and Path.glob('*.png') listed them as well.
        files = [
            entry
            for entry in entries
            if card_asset_key(entry.name).endswith(suffix_key)
            and entry.is_file()
        ]
        return [entry.name for entry in files], [entry.name for entry in files if entry.is_symlink()]


@router.get('/card-faces')
async def list_card_faces():
    """Return the names of all nekos with a custom card face set (lets the frontend avoid pointless 404 requests)."""
    _config_manager = get_config_manager()
    faces_dir = _config_manager.card_faces_dir
    names: list[str] = []
    orphans: list[str] = []
    rename_leftovers: list[str] = []
    try:
        characters = await _config_manager.aload_characters()
        valid_names = list(characters.get('猫娘', {}).keys())
        if faces_dir.exists():
            png_files, png_links = await asyncio.to_thread(_list_card_asset_files, faces_dir, '.png')
            owners = match_card_asset_files(png_files, valid_names, '.png', exact_only=png_links)
            # Report the character's own spelling, so the frontend can request
            # the face by name even when the file on disk differs in case.
            names.extend(name for name in valid_names if name in owners)
            claimed = set(owners.values())
            for f in png_files:
                if f in claimed:
                    continue
                # Temporary file of a two-step rename: either one in progress
                # (listing is not locked) or one interrupted between its steps,
                # which leaves the face hidden. Reported apart from orphans.
                if is_card_rename_leftover(f):
                    rename_leftovers.append(f)
                else:
                    orphans.append(f[:-len('.png')])
        if orphans:
            logger.info(f"[list_card_faces] 孤儿卡面文件（无对应角色）: {orphans}")
        if rename_leftovers:
            logger.warning(f"[list_card_faces] 卡面改名临时文件（改名进行中，或曾被中断、需手动改回原名）: {rename_leftovers}")
    except Exception:
        logger.exception("list_card_faces failed")
        return JSONResponse({'success': False, 'error': '读取卡面列表失败'}, status_code=500)

    return JSONResponse({'success': True, 'names': names}, status_code=200)


@router.get('/card-metas')
async def list_card_metas():
    """Return card-face metadata for all nekos in bulk.

    For legacy character cards without a sidecar JSON, the origin is inferred
    from the neko config and defaults are returned, so the frontend still
    shows card-face info after upgrading from older versions.
    """
    _config_manager = get_config_manager()
    faces_dir = _config_manager.card_faces_dir
    metas: dict = {}
    try:
        # Load characters first and build the valid-name set
        characters = await _config_manager.aload_characters()
        valid_names = list((characters.get('猫娘', {}) or {}).keys())
        # Read sidecars only for valid characters
        if faces_dir.exists():
            json_files, json_links = await asyncio.to_thread(_list_card_asset_files, faces_dir, '.json')
            owners = match_card_asset_files(json_files, valid_names, '.json', exact_only=json_links)
            claimed = set(owners.values())
            meta_leftovers = [f for f in json_files if f not in claimed and is_card_rename_leftover(f)]
            if meta_leftovers:
                logger.warning(f"[list_card_metas] 卡面元数据改名临时文件（改名进行中，或曾被中断、需手动改回原名）: {meta_leftovers}")
            for cname in valid_names:
                if cname not in owners:
                    continue
                meta = await asyncio.to_thread(_read_card_meta, faces_dir / owners[cname])
                if meta.get('origin') is None:
                    # Treat corrupt sidecars as missing and infer origin again
                    meta = _default_card_meta(_detect_card_origin_from_character(characters['猫娘'][cname]))
                metas[cname] = meta
        # Fill nekos lacking sidecars: infer origin from configuration and return defaults
        for cname, cdata in (characters.get('猫娘', {}) or {}).items():
            if cname in metas:
                continue
            inferred = _default_card_meta(_detect_card_origin_from_character(cdata or {}))
            metas[cname] = inferred
    except Exception as e:
        logger.warning(f"批量读取卡面元数据失败: {e}")
        return JSONResponse({'success': False, 'error': '批量读取卡面元数据失败', 'details': str(e)}, status_code=500)

    return JSONResponse({'success': True, 'metas': metas})


@router.get('/catgirl/{name}/card-meta')
async def get_card_meta(name: str):
    """Get a single neko's card-face metadata. Without a sidecar, infers origin from the neko config and returns defaults."""
    _config_manager = get_config_manager()
    name_error = _validate_existing_character_path_name(name)
    if name_error:
        return JSONResponse({'success': False, 'error': f'无效的角色名: {name_error}'}, status_code=400)

    characters = await _config_manager.aload_characters()
    if name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

    meta_path = await asyncio.to_thread(
        card_meta_path, _config_manager, name, list(characters['猫娘'].keys()),
    )
    meta = await asyncio.to_thread(_read_card_meta, meta_path)
    if not meta_path.exists() or meta.get('origin') is None:
        # Missing/unreadable sidecar: infer origin from neko configuration
        meta['origin'] = _detect_card_origin_from_character(characters['猫娘'][name])
    return JSONResponse({'success': True, 'meta': meta})


@mutation_router.put('/catgirl/{name}/card-meta')
async def put_card_meta(name: str, request: Request):
    """Update card-face metadata (author; molili origin mark; only when origin=self/molili)."""
    _config_manager = get_config_manager()
    name_error = _validate_existing_character_path_name(name)
    if name_error:
        return JSONResponse({'success': False, 'error': f'无效的角色名: {name_error}'}, status_code=400)

    characters = await _config_manager.aload_characters()
    if name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

    try:
        data = await request.json()
    except Exception:
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)

    new_author = data.get('author') if isinstance(data, dict) else None
    new_origin = data.get('origin') if isinstance(data, dict) else None
    if new_author is None and new_origin is None:
        return JSONResponse({'success': False, 'error': '缺少 author / origin 字段'}, status_code=400)
    # origin only accepts the one-way Molili-import marker (used by the import wizard); other values cannot be changed here
    if new_origin is not None and new_origin != 'molili':
        return JSONResponse({'success': False, 'error': 'origin 仅支持设置为 molili'}, status_code=400)

    if new_author is not None:
        new_author = str(new_author).strip()
        if len(new_author) > 64:
            return JSONResponse({'success': False, 'error': '作者名称过长（最长64字符）'}, status_code=400)

    # Serialized with other character/card writers: the case-normalizing
    # rename briefly moves the sidecar away, and a concurrent read-modify-write
    # must not see it missing.
    async with character_config_mutation_lock:
        characters = await _config_manager.aload_characters()
        if name not in characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)
        roster = list(characters['猫娘'].keys())
        # Resolve read-only first: a request refused below must not touch the disk.
        meta_path = await asyncio.to_thread(card_meta_path, _config_manager, name, roster)
        existing = await asyncio.to_thread(_read_card_meta, meta_path)
        if not meta_path.exists() or existing.get('origin') is None:
            existing['origin'] = _detect_card_origin_from_character(characters['猫娘'][name])

        if existing.get('origin') not in ('self', 'molili'):
            return JSONResponse({'success': False, 'error': '仅本地创作的卡面可修改元数据'}, status_code=403)

        if new_author is not None:
            existing['author'] = new_author
        if new_origin is not None and existing.get('origin') != 'molili':
            existing['origin'] = 'molili'
        now_iso = datetime.now().isoformat(timespec='seconds')
        existing['updated_at'] = now_iso
        if not existing.get('created_at'):
            existing['created_at'] = now_iso

        _config_manager.ensure_card_faces_directory()
        meta_path = await to_thread_through_cancellation(
            normalize_card_asset_path, _config_manager.card_face_meta_path(name), name, roster,
        )
        await to_thread_through_cancellation(_write_card_meta, meta_path, existing)
    return JSONResponse({'success': True, 'meta': existing})


def _strip_legacy_card_face_header(image_data: bytes) -> bytes:
    """Return old saved card faces without the obsolete blue name header."""
    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_data)) as img:
            img.load()
            width, height = img.size
            header_height = height // 6
            if width <= 0 or header_height <= 0:
                return image_data

            rgb = img.convert('RGB')
            header_region = rgb.crop((0, 0, width, header_height))
            top_mean = header_region.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
            header_color = (64, 197, 241)
            if max(abs(top_mean[i] - header_color[i]) for i in range(3)) > 24:
                return image_data

            # Avoid mistaking an ordinary blue illustration/background for the
            # legacy solid-color name header.
            sample = header_region.resize((16, 16), Image.Resampling.BOX)
            pixels = list(sample.getdata())
            channel_spread = max(
                max(px[i] for px in pixels) - min(px[i] for px in pixels)
                for i in range(3)
            )
            if channel_spread > 28:
                return image_data

            # The old header usually has a visible color break at the body.
            # If the next band is effectively the same blue, keep the image.
            body_band = rgb.crop((0, header_height, width, min(height, header_height * 2)))
            if body_band.size[1] > 0:
                body_mean = body_band.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
                if max(abs(body_mean[i] - header_color[i]) for i in range(3)) < 10:
                    return image_data

            cropped = img.convert('RGBA').crop((0, header_height, width, height))
            normalized = cropped.resize((width, height), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            normalized.save(out, 'PNG')
            return out.getvalue()
    except Exception as exc:
        logger.warning("legacy card face normalization failed: %s", exc)
        return image_data


@router.get('/catgirl/{name}/card-face')
async def get_card_face(name: str):
    """Get the character's custom card-face image."""
    _config_manager = get_config_manager()
    name_error = _validate_existing_character_path_name(name)
    if name_error:
        return JSONResponse({'success': False, 'error': f'无效的角色名: {name_error}'}, status_code=400)

    face_path = await asyncio.to_thread(
        card_face_path, _config_manager, name, roster_loader(_config_manager),
    )
    if not face_path.exists():
        return JSONResponse({'success': False, 'error': '卡面不存在'}, status_code=404)

    image_data = await asyncio.to_thread(face_path.read_bytes)
    image_data = await asyncio.to_thread(_strip_legacy_card_face_header, image_data)
    return Response(content=image_data, media_type='image/png', headers={'Cache-Control': 'no-store'})


@mutation_router.put('/catgirl/{name}/card-face')
async def put_card_face(
    name: str,
    image: UploadFile = File(...),
    expected_character_uid: Annotated[str | None, Form()] = None,
    expect_missing_character_uid: Annotated[bool, Form()] = False,
):
    """Save the character's custom card-face image."""
    _config_manager = get_config_manager()
    name_error = _validate_existing_character_path_name(name)
    if name_error:
        return JSONResponse({'success': False, 'error': f'无效的角色名: {name_error}'}, status_code=400)

    characters = await _config_manager.aload_characters()
    if name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

    # Validate file type
    content_type = image.content_type or ''
    if not content_type.startswith('image/'):
        return JSONResponse({'success': False, 'error': '文件类型无效，请上传图片'}, status_code=400)

    # Stream reads with size limits
    try:
        image_buffer = await _read_limited_stream(image, MAX_CARD_FACE_SIZE)
    except _UploadTooLargeError:
        return JSONResponse({'success': False, 'error': '图片文件过大（最大 10MB）'}, status_code=400)

    # Validate and re-encode PNG in a thread
    try:
        from utils.screenshot_utils import _validate_image_data

        image_buffer.seek(0)
        validated_img = await asyncio.to_thread(_validate_image_data, image_buffer.getvalue())
        if validated_img is None:
            return JSONResponse({'success': False, 'error': '无效的图片文件'}, status_code=400)

        def _reencode(img) -> bytes:
            if img.mode not in ('RGB', 'RGBA', 'L'):
                img = img.convert('RGB')
            out = io.BytesIO()
            img.save(out, format='PNG')
            return out.getvalue()

        png_bytes = await asyncio.to_thread(_reencode, validated_img)
    except Exception:
        return JSONResponse({'success': False, 'error': '无效的图片文件'}, status_code=400)

    # Recheck size after encoding; compressed output may still exceed the limit
    if len(png_bytes) > MAX_CARD_FACE_SIZE:
        return JSONResponse({'success': False, 'error': '文件过大（重编码后超过10MB）'}, status_code=413)

    # Image decoding can outlive a delete/recreate. Check the card under the
    # same lock as character mutations until both face and metadata are written.
    async with character_config_mutation_lock:
        characters = await _config_manager.aload_characters()
        target = characters.get('猫娘', {}).get(name)
        if target is None:
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)
        # Multipart has no JSON null. Preserve the explicit legacy-card precondition.
        owner_uid = get_character_uid(target)
        if (expect_missing_character_uid and owner_uid is not None) or (
            expected_character_uid is not None and expected_character_uid != owner_uid
        ):
            return JSONResponse({'success': False, 'error': '角色已变更，请刷新后重试'}, status_code=409)
        return await _store_card_face(_config_manager, name, png_bytes, list(characters['猫娘']))


async def _store_card_face(_config_manager, name: str, png_bytes: bytes, character_names: list[str]):
    # Ensure the directory exists
    _config_manager.ensure_card_faces_directory()

    # Keep normalization and both writes in one worker. Cancellation must not
    # skip metadata after an image write or release the caller's lock early.
    return await to_thread_through_cancellation(
        _write_card_face, _config_manager, name, png_bytes, character_names,
    )


def _write_card_face(_config_manager, name: str, png_bytes: bytes, character_names: list[str]):
    face_path, meta_path = normalize_card_face_files(_config_manager, name, character_names)
    face_path.write_bytes(png_bytes)
    try:
        meta = _read_card_meta(meta_path)
        now_iso = datetime.now().isoformat(timespec='seconds')
        # Upload means local creation; refresh creation time if previously imported
        previous_origin = meta.get('origin')
        meta['origin'] = 'self'
        if previous_origin != 'self' or not meta.get('created_at'):
            meta['created_at'] = now_iso
        meta['updated_at'] = now_iso
        _write_card_meta(meta_path, meta)
    except Exception as meta_err:
        logger.warning(f"[上传卡面] 写入 sidecar 元数据失败: {meta_err}")
        return JSONResponse({
            'success': True,
            'partial_success': True,
            'error': str(meta_err),  # 前端用自己的译文说明「卡面已保存」，这里只给原因
        }, status_code=200)

    return JSONResponse({'success': True})


class _InvalidPortraitError(ValueError):
    """Raised by the character-card render helper when the user-supplied
    portrait fails PIL's verify() check. Caught at the endpoint to map
    to a 400 response (vs. 500 for genuine render errors)."""


@mutation_router.post('/catgirl/{name}/export-with-portrait')
async def export_catgirl_with_portrait(
    name: str,
    portrait: UploadFile = File(...),
    include_model: bool = Form(True)
):
    """Export a character card (including the portrait image).

    Export flow:
    1. Receive the portrait image from the frontend
    2. Composite the portrait onto the character card template
    3. Pack the character profile and model files (optional)
    4. Return the composited PNG character card
    """
    import zipfile
    import tempfile
    from pathlib import Path
    from urllib.parse import quote
    from PIL import Image

    temp_dir = None
    try:
        _config_manager = get_config_manager()
        characters = await _config_manager.aload_characters()

        if name not in characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

        catgirl_data = characters['猫娘'][name]

        # Create a temporary directory
        temp_dir = tempfile.mkdtemp()
        temp_path = Path(temp_dir)
        zip_path = temp_path / 'character_data.zip'

        # 1. Create ZIP containing character settings and models.
        # Built in a worker thread: compressing a large model takes seconds and
        # would otherwise stall every other request on the shared event loop.
        def _write_card_archive() -> None:
            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
                # Prepare character-setting JSON
                export_data = {'档案名': name, **catgirl_data}

                # Filter runtime fields
                def _filter_export_fields(data, keep_model_paths=False):
                    """Filter fields on export."""
                    result = {}
                    for key, value in data.items():
                        if key in ('cursor_follow', 'physics', 'voice_id'):
                            continue
                        if key == '_reserved' and isinstance(value, dict):
                            reserved_copy = copy.deepcopy(value)
                            avatar = reserved_copy.get('avatar', {})
                            if not keep_model_paths:
                                for model_type in ('live2d', 'vrm', 'mmd', 'live3d'):
                                    if model_type in avatar and isinstance(avatar[model_type], dict):
                                        avatar[model_type].pop('model_path', None)
                            result[key] = _filter_export_fields(reserved_copy, keep_model_paths)
                        elif isinstance(value, dict):
                            result[key] = _filter_export_fields(value, keep_model_paths)
                        elif isinstance(value, list):
                            result[key] = [
                                _filter_export_fields(item, keep_model_paths) if isinstance(item, dict) else item
                                for item in value
                            ]
                        else:
                            result[key] = value
                    return result

                chara_json = _strip_local_character_identity(
                    _filter_export_fields(export_data, keep_model_paths=include_model)
                )
                zf.writestr('character.json', json.dumps(chara_json, ensure_ascii=False, indent=2))

                # Add model files when requested
                model_added = False
                model_type = get_reserved(catgirl_data, 'avatar', 'model_type', default='live2d')

                if include_model:
                    if model_type == 'live2d':
                        live2d_path = get_reserved(catgirl_data, 'avatar', 'live2d', 'model_path', default='')
                        if live2d_path and live2d_path.strip():
                            relative_path = live2d_path.strip().replace('\\', '/')
                            for user_prefix in ('/user_live2d_local/', '/user_live2d/'):
                                if relative_path.startswith(user_prefix):
                                    relative_path = relative_path[len(user_prefix):]
                                    break
                            live2d_name = relative_path.split('/')[0] if '/' in relative_path else relative_path.replace('.model3.json', '')
                            if (
                                _is_valid_live2d_model_name(live2d_name)
                                and not _is_bound_to_builtin_live2d(catgirl_data, live2d_name, live2d_path)
                            ):
                                model_dir, _ = find_model_directory(live2d_name)
                                if (
                                    model_dir
                                    and not _is_live2d_search_root(model_dir, _config_manager)
                                    and os.path.exists(model_dir)
                                ):
                                    if is_user_imported_model(model_dir, _config_manager):
                                        model_files_added = 0
                                        for root, _dirs, files in os.walk(model_dir):
                                            for file in files:
                                                file_path = Path(root) / file
                                                arc_name = f"model/{live2d_name}/{file_path.relative_to(model_dir)}"
                                                zf.write(file_path, arc_name)
                                                model_files_added += 1
                                        logger.info(f'已添加模型 {live2d_name} 的 {model_files_added} 个文件到压缩包')
                                        model_added = True

                    elif model_type in ('vrm', 'live3d'):
                        vrm_path = get_reserved(catgirl_data, 'avatar', 'vrm', 'model_path', default='')
                        mmd_path = get_reserved(catgirl_data, 'avatar', 'mmd', 'model_path', default='')

                        if mmd_path and mmd_path.strip():
                            mmd_path = mmd_path.replace('\\', '/')
                            if mmd_path.startswith('/user_mmd/'):
                                model_file_name = mmd_path.replace('/user_mmd/', '')
                                model_full_path = _config_manager.mmd_dir / model_file_name
                                if model_full_path and model_full_path.exists():
                                    if _add_mmd_model_to_card_zip(zf, model_full_path, _config_manager.mmd_dir):
                                        model_added = True

                        elif vrm_path and vrm_path.strip():
                            vrm_path = vrm_path.replace('\\', '/')
                            if vrm_path.startswith('/user_vrm/'):
                                model_file_name = vrm_path.replace('/user_vrm/', '')
                                model_full_path = _config_manager.vrm_dir / model_file_name
                                if model_full_path and model_full_path.exists():
                                    arc_name = f"model/{model_full_path.name}"
                                    zf.write(model_full_path, arc_name)
                                    logger.info(f'已添加VRM模型到压缩包: {model_full_path.name}')
                                    model_added = True

                    elif model_type == 'pngtuber':
                        if _add_pngtuber_assets_to_character_zip(zf, catgirl_data, _config_manager):
                            model_added = True

                # Add metadata file
                metadata = {
                    'version': '1.0',
                    'export_time': datetime.now().isoformat(),
                    'character_name': name,
                    'model_included': model_added,
                    'model_type': model_type,
                    'has_portrait': True
                }
                zf.writestr('metadata.json', json.dumps(metadata, ensure_ascii=False, indent=2))

        await to_thread_through_cancellation(_write_card_archive)

        # 2. Read portrait artwork with size limits and validation
        MAX_PORTRAIT_SIZE = 50 * 1024 * 1024  # 50 MB
        portrait_data = await portrait.read(MAX_PORTRAIT_SIZE + 1)
        if len(portrait_data) > MAX_PORTRAIT_SIZE:
            return JSONResponse({'success': False, 'error': f'图片大小超过限制 ({MAX_PORTRAIT_SIZE // (1024 * 1024)} MB)'}, status_code=400)

        logger.info(f"[导出角色卡] 接收到立绘图片，大小: {len(portrait_data)} bytes")

        # Run the complete PIL rendering chain (validation + card composition + font scanning + PNG encoding) in a worker
        # to avoid blocking the event loop. Dedicated validation exceptions let outer handlers return 400 rather than 500.
        def _render_card_png(_portrait_data: bytes, _name: str) -> bytes:
            try:
                with Image.open(io.BytesIO(_portrait_data)) as probe_img:
                    _check_portrait_image_dimensions(probe_img)
                    probe_img.verify()
                portrait_img = Image.open(io.BytesIO(_portrait_data))
                try:
                    _check_portrait_image_dimensions(portrait_img)
                    portrait_img.load()  # Force decoding here so truncated/corrupt pixels return 400 with _InvalidPortraitError rather than later resize/save 500 errors
                except Exception:
                    portrait_img.close()
                    raise
            except Exception as exc:
                raise _InvalidPortraitError(str(exc)) from exc

            try:
                logger.info(f"[导出角色卡] 立绘图片尺寸: {portrait_img.size}, 模式: {portrait_img.mode}")

                if portrait_img.mode != 'RGBA':
                    converted = portrait_img.convert('RGBA')
                    portrait_img.close()
                    portrait_img = converted

                width, height = 600, 800
                card_img = Image.new('RGBA', (width, height), color='#E8F4F8')

                portrait_area_y = 0
                portrait_area_width = width
                portrait_area_height = height

                # Frontend already rendered the portrait at full-card dimensions; resize directly to target size and paste
                portrait_resized = portrait_img.resize((portrait_area_width, portrait_area_height), Image.Resampling.LANCZOS)
                logger.info(f"[导出角色卡] 立绘调整后尺寸: {portrait_resized.size}, 粘贴位置: (0, {portrait_area_y})")

                # Paste the portrait using its alpha channel
                card_img.paste(portrait_resized, (0, portrait_area_y), portrait_resized)
                logger.info("[导出角色卡] 立绘粘贴完成")

                final_img = Image.new('RGB', (width, height), color='#E8F4F8')
                final_img.paste(card_img, (0, 0), card_img)

                buf = io.BytesIO()
                final_img.save(buf, format='PNG')
                return buf.getvalue()
            finally:
                portrait_img.close()

        try:
            png_data = await to_thread_through_cancellation(_render_card_png, portrait_data, name)
        except _InvalidPortraitError as e:
            logger.warning(f"[导出角色卡] 图片验证失败: {e}")
            return JSONResponse({'success': False, 'error': f'无效的图片文件: {str(e)}'}, status_code=400)

        # 6. Embed archive bytes in PNG neKo chunks, valid PNG chunks previewable in Electron
        combined_data = await to_thread_through_cancellation(_embed_zip_file_in_png, png_data, zip_path)

        # 7. Return the image file
        safe_name = "".join(c for c in name if c.isalnum() or c in (' ', '-', '_', '·', '•') or '\u4e00' <= c <= '\u9fff').strip()
        if not safe_name:
            safe_name = "character_card"
        original_filename = f"{safe_name}.png"
        encoded_filename = quote(original_filename, safe='')
        content_disposition = f"attachment; filename*=UTF-8''{encoded_filename}"

        try:
            ascii_filename = original_filename.encode('ascii').decode('ascii')
        except UnicodeEncodeError:
            ascii_filename = "character_card.png"

        return Response(
            content=combined_data,
            media_type='image/png',
            headers={
                'Content-Disposition': content_disposition,
                'X-Filename': ascii_filename
            }
        )

    except Exception as e:
        logger.exception(f"导出带立绘的角色卡失败: {e}")
        return JSONResponse({'success': False, 'error': f'导出失败: {str(e)}'}, status_code=500)
    finally:
        if temp_dir and os.path.exists(temp_dir):
            await asyncio.to_thread(shutil.rmtree, temp_dir, ignore_errors=True)


router.include_router(mutation_router)
