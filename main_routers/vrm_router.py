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
VRM Router

Handles VRM model-related endpoints including:
- VRM model listing
- VRM model upload
- VRM animation listing
- VRM emotion mapping configuration

URL convention: routes declared WITHOUT trailing slash (no ``@router.get('/')``).
See ``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (API URLs omit trailing slashes) for the rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""

import json
import math
import os
import re
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import JSONResponse

from .mmd_router import _file_check
from .model_file_errors import model_file_error
from .shared_state import get_config_manager
from .system_router._shared import LocalMutationRoute
from .workshop_router import get_subscribed_workshop_items
from utils.asyncio_executor import to_thread_through_cancellation
from utils.file_utils import atomic_write_json_async, read_json_async
from utils.config_manager import get_steam_workshop_library_roots, get_steam_workshop_path
from utils.frontend_utils import _resolve_workshop_search_dir
from utils.url_utils import is_utf8_text
from utils.logger_config import get_module_logger

from services.model_workshop.runtime import filter_catalog as _filter_workshop_models
from services.model_workshop.tasks import _drain_sync
from services.model_workshop.paths import WorkshopError

router = APIRouter(prefix="/api/model/vrm", tags=["vrm"])
# Uploads and settings writes.
guarded_router = APIRouter(route_class=LocalMutationRoute)
logger = get_module_logger(__name__, "Main")

# VRM model-path constants.
VRM_USER_PATH = "/user_vrm"  
VRM_STATIC_PATH = "/static/vrm"
VRM_STATIC_ANIMATION_PATH = "/static/vrm/animation"
VRM_WORKSHOP_PATH = "/workshop"

# File-upload constants.
MAX_FILE_SIZE = 200 * 1024 * 1024  # 200MB
CHUNK_SIZE = 1024 * 1024  # 1MB chunks for streaming


def safe_vrm_path(vrm_dir: Path, filename: str, subdir: str | None = None) -> tuple[Path | None, str]:
    """Safely construct and validate paths inside the VRM directory, preventing path traversal attacks.
    
    Args:
        vrm_dir: VRM root directory
        filename: file name
        subdir: subdirectory (e.g. 'animation'), optional
    """
    try:
        # Build paths with pathlib.
        if subdir:
            target_path = vrm_dir / subdir / filename
        else:
            target_path = vrm_dir / filename
        
        # Resolve absolute paths (including .. and symlinks).
        resolved_path = target_path.resolve()
        resolved_vrm_dir = vrm_dir.resolve()
        
        # Verify the resolved path is inside vrm_dir.
        try:
            if not resolved_path.is_relative_to(resolved_vrm_dir):
                return None, "路径越界：目标路径不在允许的目录内"
        except AttributeError:
            # Fallback for Python <3.9.
            try:
                resolved_path.relative_to(resolved_vrm_dir)
            except ValueError:
                return None, "路径越界：目标路径不在允许的目录内"
        
        # Ensure the path is a file, not a directory.
        if resolved_path.exists() and resolved_path.is_dir():
            return None, "目标路径是目录，不是文件"
        
        return resolved_path, ""
    except Exception as e:
        return None, f"路径验证失败: {str(e)}"  


async def _handle_vrm_file_upload(
    file: UploadFile, 
    target_dir: Path, 
    allowed_extension: str, 
    file_type_name: str, 
    subdir: str | None = None
) -> JSONResponse:
    """Common streaming logic for handling file uploads, nya~"""
    try:
        if not file:
            return model_file_error("no_file", "没有上传文件")
        
        # Check the file extension.
        filename = file.filename
        if not filename or not filename.lower().endswith(allowed_extension):
            return model_file_error("wrong_format", f"文件必须是{allowed_extension}格式", formats=allowed_extension)
        
        # Use only the basename, avoiding uploaded subdirectories.
        filename = Path(filename).name

        if allowed_extension == '.vrm':
            model_name = filename[:-len(allowed_extension)]
            if not _is_valid_vrm_model_name(model_name):
                return model_file_error("invalid_name", f"无效的模型名称: {model_name!r}", name=model_name)
            config_mgr = get_config_manager()
            builtin_dir = config_mgr.project_root / 'static' / 'vrm'
            if _vrm_model_stem_exists(model_name, (builtin_dir, target_dir)):
                unreachable = _uncheckable_vrm_link_taking_name(model_name, (builtin_dir, target_dir), target_dir)
                if unreachable is not None:
                    # The model list skips this entry, so it is not in the delete dialog either.
                    return model_file_error(
                        "unreachable_name_taken",
                        f"{file_type_name} {filename} 与用户 VRM 文件夹中无法访问的条目 {unreachable.name} 同名"
                        f"（可能是指向无权限位置或文件夹外的链接），请在该文件夹中手动删除这个条目后再上传",
                        name=filename,
                        entry=unreachable.name,
                    )
                return model_file_error("already_exists", f"{file_type_name} {filename} 已存在，请先删除或重命名现有模型", name=filename)
        
        # Use safe path helpers to prevent path traversal.
        target_file_path, path_error = safe_vrm_path(target_dir, filename, subdir)
        if target_file_path is None:
            logger.warning(f"路径穿越尝试被阻止: {filename!r} - {path_error}")
            return model_file_error("invalid_path", path_error)
        if allowed_extension == '.vrm':
            from services.model_workshop.runtime import reject_managed_upload
            try:
                await _drain_sync(lambda: reject_managed_upload(config_mgr, target_file_path))
            except WorkshopError as exc:
                await file.close()
                return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
        
        # Stream reads into writes without loading the entire file into memory.
        total_size = 0
        opened_file = None
        opened_holder: list = []

        def _open_exclusive():
            fh = open(target_file_path, 'xb')
            opened_holder.append(fh)
            return fh

        try:
            try:
                # 'xb' creation is atomic and raises FileExistsError if the file exists.
                opened_file = await to_thread_through_cancellation(_open_exclusive)
                while True:
                    chunk = await file.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_size += len(chunk)
                    if total_size > MAX_FILE_SIZE:
                        raise ValueError("FILE_TOO_LARGE")
                    await to_thread_through_cancellation(opened_file.write, chunk)
            finally:
                fh = opened_file if opened_file is not None else (opened_holder[0] if opened_holder else None)
                if fh is not None:
                    await to_thread_through_cancellation(fh.close)
        except FileExistsError:
            error_msg = f"{file_type_name} {filename} 已存在"
            if not subdir:  # Add this notice only for the main model.
                error_msg += "，请先删除或重命名现有模型"
            return model_file_error("already_exists", error_msg, name=filename)
        except ValueError as ve:
            if str(ve) == "FILE_TOO_LARGE":
                try:
                    await to_thread_through_cancellation(target_file_path.unlink, missing_ok=True)
                except Exception:
                    pass
                logger.warning(f"文件过大: {filename} ({total_size / (1024*1024):.2f}MB > {MAX_FILE_SIZE / (1024*1024)}MB)")
                return model_file_error(
                    "too_large",
                    f"文件过大，最大允许 {MAX_FILE_SIZE // (1024*1024)}MB",
                    max_mb=MAX_FILE_SIZE // (1024 * 1024),
                )
            if opened_holder:
                try:
                    await to_thread_through_cancellation(target_file_path.unlink, missing_ok=True)
                except Exception:
                    pass
            raise
        except Exception as e:
            logger.error(f"读取或写入上传文件失败: {e}")
            if opened_holder:
                try:
                    await to_thread_through_cancellation(target_file_path.unlink, missing_ok=True)
                except Exception:
                    pass
            return model_file_error("save_failed", f"保存文件失败: {str(e)}", status_code=500, detail=str(e))
        except BaseException:
            if opened_holder:
                try:
                    await to_thread_through_cancellation(target_file_path.unlink, missing_ok=True)
                except Exception:
                    pass
            raise
        finally:
            try:
                await file.close()
            except Exception:
                pass
        
        logger.info(f"成功上传{file_type_name}: {filename} (大小: {total_size / (1024*1024):.2f}MB)")
        
        if subdir == 'animation':
            return JSONResponse(content={
                "success": True,
                "message": f"{file_type_name} {filename} 上传成功",
                "filename": filename,
                "file_path": f"{VRM_USER_PATH}/animation/{filename}"
            })
        else:
            # Get the model name without extension.
            model_name = Path(filename).stem
            return JSONResponse(content={
                "success": True,
                "message": f"{file_type_name} {filename} 上传成功",
                "model_name": model_name,
                "model_url": f"{VRM_USER_PATH}/{quote(filename, safe='')}",
                "file_size": total_size
            })
            
    except Exception as e:
        logger.error(f"上传{file_type_name}失败: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@guarded_router.post('/upload')
async def upload_vrm_model(file: UploadFile = File(...)):
    """Upload a VRM model to the user documents directory (streamed read + async write, prevents path traversal)."""
    # Get VRM directory under user Documents.
    config_mgr = get_config_manager()
    if not config_mgr.ensure_vrm_directory():
        return model_file_error("folder_unavailable", "VRM目录创建失败", status_code=500)
    user_vrm_dir = config_mgr.vrm_dir
    
    return await _handle_vrm_file_upload(file, user_vrm_dir, '.vrm', 'VRM模型')


@guarded_router.post('/upload_animation')
async def upload_vrm_animation(file: UploadFile = File(...)):
    """Upload a VRM animation file to the user documents directory."""
    # Get VRM directory under user Documents (ensure_vrm_directory also creates animation).
    config_mgr = get_config_manager()
    if not config_mgr.ensure_vrm_directory():
        return model_file_error("folder_unavailable", "VRM目录创建失败", status_code=500)
    user_vrm_dir = config_mgr.vrm_dir
    
    return await _handle_vrm_file_upload(file, user_vrm_dir, '.vrma', '动作文件', 'animation')


def _iter_vrm_model_files(vrm_dir: Path):
    """Yield model files using the upload endpoint's case-insensitive extension rule.

    Like the MMD ``_iter_model_files``, a path whose type cannot be checked (e.g.
    a link into an unreadable folder raises PermissionError on Python 3.11) is
    still yielded, so the "a model with this name exists" checks keep its
    mappings; callers that need a real file check it with ``_file_check``.
    """
    if vrm_dir.exists():
        # Mapping identities are stems; keep the same representative as model lookup.
        for path in sorted(vrm_dir.iterdir(), key=lambda p: (p.stem, p.suffix != '.vrm', p.name)):
            if path.suffix.lower() == '.vrm' and _file_check(path) is not False:
                yield path


@router.get('/models')
async def get_vrm_models():
    """List VRM models (without exposing absolute filesystem paths)."""
    try:
        config_mgr = get_config_manager()
        config_mgr.ensure_vrm_directory()

        models = []
        seen_urls = set()  # Use a set to deduplicate by URL.
        skipped = 0  # Non-UTF-8 names cannot be quoted or serialized (#3230).
        unchecked = 0  # Paths whose type cannot be checked (e.g. EACCES on Python 3.11).

        # 1. Find project VRM files (static/vrm/).
        project_root = config_mgr.project_root
        static_vrm_dir = project_root / "static" / "vrm"
        if static_vrm_dir.exists():
            for vrm_file in _iter_vrm_model_files(static_vrm_dir):
                # Type cannot be checked: leave it out so the other models still list.
                if not _file_check(vrm_file):
                    unchecked += 1
                    continue
                if not is_utf8_text(vrm_file.name):
                    skipped += 1
                    continue
                url = f"/static/vrm/{quote(vrm_file.name, safe='')}"
                # Skip existing URLs to avoid duplicates.
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                
                # Remove absolute paths; return only public URLs and relative information.
                models.append({
                        "name": vrm_file.stem,
                        "filename": vrm_file.name,
                        "path": f"/static/vrm/{vrm_file.name}",
                        "url": url,
                        "type": "vrm",
                        "size": vrm_file.stat().st_size,
                        "location": "project"  
                    })

        # 2. Find user VRM files (user_vrm/).
        vrm_dir = config_mgr.vrm_dir
        if vrm_dir.exists():
            for vrm_file in _iter_vrm_model_files(vrm_dir):
                # Type cannot be checked: leave it out so the other models still list.
                if not _file_check(vrm_file):
                    unchecked += 1
                    continue
                if not is_utf8_text(vrm_file.name):
                    skipped += 1
                    continue
                url = f"{VRM_USER_PATH}/{quote(vrm_file.name, safe='')}"
                # Skip existing URLs to avoid duplicates.
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                
                # Remove absolute paths; return only public URLs and relative information.
                models.append({
                        "name": vrm_file.stem,
                        "filename": vrm_file.name,
                        "path": f"{VRM_USER_PATH}/{vrm_file.name}",
                        "url": url,
                        "type": "vrm",
                        "size": vrm_file.stat().st_size,
                        "location": "user"  
                    })

        # 3. Find Steam Workshop VRM files.
        try:
            workshop_items_result = await get_subscribed_workshop_items()
            if isinstance(workshop_items_result, dict) and workshop_items_result.get('success', False):
                items = workshop_items_result.get('items', [])
                for item in items:
                    installed_folder = item.get('installedFolder')
                    item_id = item.get('publishedFileId')
                    if not (installed_folder and item_id):
                        continue
                    item_root = _resolve_existing_dir(Path(installed_folder))
                    if item_root is None:
                        continue
                    for directory in _iter_workshop_item_dirs(item_root):
                        try:
                            vrm_files = list(_iter_vrm_model_files(directory))
                        except OSError:
                            unchecked += 1
                            continue
                        for vrm_file in vrm_files:
                            file_ok = _file_check(vrm_file)
                            if not file_ok:
                                if file_ok is None:
                                    unchecked += 1
                                continue
                            try:
                                resolved_file = vrm_file.resolve()
                                if not resolved_file.is_relative_to(item_root):
                                    continue
                                rel_path = vrm_file.relative_to(item_root)
                            except (OSError, RuntimeError, ValueError):
                                continue
                            rel_posix = rel_path.as_posix()
                            if not is_utf8_text(rel_posix):
                                skipped += 1
                                continue
                            encoded_rel = "/".join(quote(part, safe='') for part in rel_path.parts)
                            url = f"/workshop/{item_id}/{encoded_rel}"
                            if url in seen_urls:
                                continue
                            seen_urls.add(url)
                            try:
                                size = vrm_file.stat().st_size
                            except OSError:
                                unchecked += 1
                                continue
                            models.append({
                                "name": vrm_file.stem,
                                "filename": vrm_file.name,
                                "path": f"/workshop/{item_id}/{rel_posix}",
                                "url": url,
                                "type": "vrm",
                                "size": size,
                                "location": "steam_workshop",
                                "source": "steam_workshop",
                                "item_id": str(item_id)
                            })
        except Exception as e:
            logger.error(f"获取创意工坊VRM模型时出错: {e}")

        if skipped:
            logger.warning(f"跳过 {skipped} 个文件名不是合法 UTF-8 的 VRM 模型")
        if unchecked:
            logger.warning(f"跳过 {unchecked} 个无法检查类型的 VRM 模型路径")
        return JSONResponse(content={
            "success": True,
            "models": await _drain_sync(lambda: _filter_workshop_models(config_mgr, models))
        })
    except Exception as e:
        logger.error(f"获取VRM模型列表失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/animations')
def get_vrm_animations():
    """List VRM animation files (VRMA, without exposing absolute filesystem paths)."""
    try:
        config_mgr = get_config_manager()
        try:
            config_mgr.ensure_vrm_directory()
        except Exception as ensure_error:
            logger.warning(f"确保VRM目录失败（继续尝试）: {type(ensure_error).__name__}")
            print(f"确保VRM目录失败（继续尝试）: {type(ensure_error).__name__}: {ensure_error}")
        
        # Check animations directory.
        animations_dirs = []
        static_animation_dir = None
        user_animation_dir = None

        # 1. Prefer project static/vrm/animation (actual file location).
        try:
            project_root = config_mgr.project_root
            static_animation_dir = project_root / "static" / "vrm" / "animation"
            if static_animation_dir.exists() and static_animation_dir.is_dir():
                animations_dirs.append(static_animation_dir)
                logger.debug("找到静态动画目录")
            else:
                logger.debug("静态动画目录不存在或不是目录")
        except Exception as static_error:
            logger.warning(f"检查静态动画目录失败: {type(static_error).__name__}")
            print(f"检查静态动画目录失败: {type(static_error).__name__}: {static_error}")
            static_animation_dir = None

        # 2. Check user vrm/animation (legacy compatibility).
        try:
            user_animation_dir = config_mgr.vrm_animation_dir
            if user_animation_dir.exists() and user_animation_dir.is_dir():
                animations_dirs.append(user_animation_dir)
                logger.debug("找到用户动画目录")
            else:
                logger.debug("用户动画目录不存在或不是目录")
        except Exception as user_error:
            logger.warning(f"检查用户动画目录失败: {type(user_error).__name__}")
            print(f"检查用户动画目录失败: {type(user_error).__name__}: {user_error}")
            user_animation_dir = None
        
        animations = []
        seen_urls = set()  # Store seen URLs in a set for O(1) lookup, avoiding O(n²) list checks.
        skipped = 0  # Non-UTF-8 names cannot be serialized or requested.
        failed = 0
        
        logger.info(f"找到 {len(animations_dirs)} 个动画目录")
        
        # Return an empty list if no directories exist.
        if not animations_dirs:
            logger.info("未找到任何动画目录，返回空列表")
            return JSONResponse(content={
                "success": True,
                "animations": []
            })
        
        # Precompute path strings rather than repeating inside loops.
        static_animation_dir_str = str(static_animation_dir) if static_animation_dir else None
        user_animation_dir_str = str(user_animation_dir) if user_animation_dir else None
        
        for anim_dir in animations_dirs:
            try:
                # Determine URL prefix by directory (path-string comparison is safer).
                anim_dir_str = str(anim_dir)
                
                if static_animation_dir_str and anim_dir_str == static_animation_dir_str:
                    # static/vrm/animation directory -> /static/vrm/animation.
                    url_prefix = VRM_STATIC_ANIMATION_PATH
                elif user_animation_dir_str and anim_dir_str == user_animation_dir_str:
                    # user_vrm/animation directory -> /user_vrm/animation.
                    url_prefix = "/user_vrm/animation"
                else:
                    # Default /user_vrm/animation.
                    url_prefix = "/user_vrm/animation"
                
                # Imported user animations remain standard .vrma; builtins use .vrma.gz, decompressed uniformly
                # by the frontend on first playback. Both transport formats must appear in the animation selector.
                # Match extensions in any letter case like the upload check; glob('*.vrma')
                # would miss 'Foo.VRMA' on case-sensitive file systems.
                entries = list(anim_dir.iterdir())
                animation_files = [p for p in entries if p.name.lower().endswith('.vrma')] \
                    + [p for p in entries if p.name.lower().endswith('.vrma.gz')]
                for anim_file in animation_files:
                    try:
                        # Internal guided-movement assets need movement playback options and are excluded from ordinary animation selectors.
                        if url_prefix == VRM_STATIC_ANIMATION_PATH and anim_file.name in {
                            "world-walk.vrma", "world-walk.vrma.gz"
                        }:
                            continue
                        if not anim_file.exists() or not anim_file.is_file():
                            continue
                        if not is_utf8_text(anim_file.name):
                            skipped += 1
                            continue
                        
                        url = f"{url_prefix}/{anim_file.name}"
                        # Deduplicate with a set by URL (logical path), not absolute path.
                        if url in seen_urls:
                            continue
                        seen_urls.add(url)
                        
                        # Remove absolute paths; return only public URLs and relative information.
                        display_name = anim_file.name[:-len('.vrma.gz')] \
                            if anim_file.name.lower().endswith('.vrma.gz') else anim_file.stem
                        animations.append({
                            "name": display_name,
                            "filename": anim_file.name,
                            "url": url,
                            "type": "vrma",
                            "size": anim_file.stat().st_size
                        })
                    except Exception as file_error:
                        failed += 1
                        print(f"处理动画文件失败 {anim_file!r}: {type(file_error).__name__}: {file_error}")
                        continue
                
                # Also support .vrm files as animations in certain cases.
                for anim_file in (p for p in entries if p.suffix.lower() == '.vrm'):
                    try:
                        if not anim_file.exists() or not anim_file.is_file():
                            continue
                        if not is_utf8_text(anim_file.name):
                            skipped += 1
                            continue
                        
                        url = f"{url_prefix}/{anim_file.name}"
                        # Deduplicate with a set by URL (logical path).
                        if url in seen_urls:
                            continue
                        seen_urls.add(url)
                        
                        # Remove absolute paths; return only public URLs and relative information.
                        animations.append({
                            "name": anim_file.stem,
                            "filename": anim_file.name,
                            "url": url,
                            "type": "vrm",
                            "size": anim_file.stat().st_size
                        })
                    except Exception as file_error:
                        failed += 1
                        print(f"处理动画文件失败 {anim_file!r}: {type(file_error).__name__}: {file_error}")
                        continue
            except Exception as dir_error:
                logger.warning(f"处理动画目录失败: {type(dir_error).__name__}")
                print(f"处理动画目录失败 {anim_dir!r}: {type(dir_error).__name__}: {dir_error}")
                continue
        
        if skipped:
            logger.warning(f"跳过 {skipped} 个文件名不是合法 UTF-8 的 VRM 动画")
        if failed:
            logger.warning(f"跳过 {failed} 个处理失败的 VRM 动画文件")
        logger.info(f"成功获取VRM动画列表，共 {len(animations)} 个动画文件")
        return JSONResponse(content={
            "success": True,
            "animations": animations
        })
    except Exception as e:
        import traceback
        # Exception text and tracebacks may carry absolute paths: details go to print only.
        logger.error(f"获取VRM动画列表失败: {type(e).__name__}")
        print(f"获取VRM动画列表失败: {traceback.format_exc()}")
        error_message = str(e)
        return JSONResponse(
            status_code=500, 
            content={
                "success": False, 
                "error": error_message
            }
        )


@router.delete('/model')
async def delete_vrm_model(request: Request):
    """Delete a user-imported VRM model file."""
    try:
        body = await request.json()
        url = body.get('url', '')
        if not url or not isinstance(url, str):
            return model_file_error("invalid_path", "缺少 url 参数")

        # Allow deletion only under /user_vrm/.
        if not url.startswith(VRM_USER_PATH + '/'):
            return model_file_error("builtin_protected", "只能删除用户导入的 VRM 模型")

        rel = url[len(VRM_USER_PATH) + 1:]  # Strip '/user_vrm/'.
        config_mgr = get_config_manager()
        vrm_dir = config_mgr.vrm_dir
        # Decode URL paths only once; never infer another filename from encoded text again.
        try:
            filename = unquote(rel, errors='strict')
        except UnicodeDecodeError:
            return model_file_error("invalid_path", "无效的模型路径")
        if not _is_vrm_basename(filename):
            return model_file_error("invalid_path", "无效的模型路径")
        entry = vrm_dir / filename
        target = entry.resolve()
        if not target.is_relative_to(vrm_dir.resolve()):
            return model_file_error("invalid_path", "路径越界")
        found = _file_check(target)
        missing = not found
        if entry.is_symlink() and (found or _is_unverifiable_vrm_link(entry)):
            # Remove the link itself, never its target.
            target = entry
            missing = False
        if missing and entry.is_symlink():
            return model_file_error("model_missing", "模型文件不存在", status_code=404)
        if await _delete_managed_vrm(config_mgr, target, missing=missing):
            return {"success": True, "deleted": True}
        if missing:
            return model_file_error("model_missing", "模型文件不存在", status_code=404)
        target.unlink()
        await _cleanup_vrm_model_configs(target.stem)
        logger.info(f"已删除 VRM 模型: {target.name}")

        return JSONResponse(content={"success": True, "message": f"VRM 模型 {target.stem} 已删除"})
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"删除 VRM 模型失败: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


# Add configuration retrieval endpoint.
@router.get('/config')
async def get_vrm_config():
    """Get the path configuration shared between frontend and backend."""
    return JSONResponse(content={
        "success": True,
        "paths": {
            "user_vrm": VRM_USER_PATH,
            "static_vrm": VRM_STATIC_PATH,
            "static_animation": VRM_STATIC_ANIMATION_PATH
        }
    })


# ============== VRM emotion-mapping configuration API ==============

# Default emotion mappings.
DEFAULT_MOOD_MAP = {
    "neutral": ["neutral"],
    "happy": ["happy", "joy", "fun", "smile", "joy_01"],
    "relaxed": ["relaxed", "joy", "fun", "content"],
    "sad": ["sad", "sorrow", "grief"],
    "angry": ["angry", "anger"],
    "surprised": ["surprised", "surprise", "shock", "e", "o"]
}


def _is_valid_vrm_model_name(model_name: str) -> bool:
    """Preserve filename stems while rejecting path syntax and reserved characters."""
    # Preserve original upload names; prohibit separators, control characters, and Windows-reserved characters.
    return model_name not in {'', '.', '..'} and re.search(r'[<>:"/\\|?*\x00-\x1f]', model_name) is None


def _get_vrm_config_path(model_name: str, suffix: str, *, create_dir: bool) -> Path | None:
    """Get a per-model config path under static/vrm/configs, rejecting unsafe names."""
    if not _is_valid_vrm_model_name(model_name):
        logger.warning(f"无效的模型名称: {model_name!r}")
        return None

    config_mgr = get_config_manager()

    # Store configuration in static/vrm/configs/.
    config_dir = config_mgr.project_root / "static" / "vrm" / "configs"
    if create_dir:
        config_dir.mkdir(parents=True, exist_ok=True)

    config_path = config_dir / f"{model_name}{suffix}"

    # Verify resolved paths remain inside config_dir.
    try:
        config_path.resolve().relative_to(config_dir.resolve())
    except ValueError:
        logger.warning(f"路径穿越尝试被阻止: {model_name!r}")
        return None

    return config_path


def _get_emotion_config_path(model_name: str) -> Path | None:
    """Get the emotion config file path for a model."""
    return _get_vrm_config_path(model_name, "_emotion.json", create_dir=True)


def _model_emotion_config_path(model_name, row, *, for_read=False):
    """Use the canonical config name for aliases of a registered workshop VRM."""
    if row is not None:
        canonical_name = Path(row["local_entrypoint"]).stem
        if canonical_name != model_name:
            canonical = _get_emotion_config_path(canonical_name)
            if not for_read or (canonical is not None and canonical.is_file()):
                return canonical
            # An older version may have saved a config under the alias alone.
    return _get_emotion_config_path(model_name)


def _has_legacy_emotion_alias(vrm_dir, model_path):
    """Deleting the canonical mapping must not revive an old alias-specific mapping."""
    for alias in _iter_vrm_model_files(vrm_dir):
        if not alias.is_symlink() or alias.stem == model_path.stem:
            continue
        try:
            if alias.resolve() != model_path:
                continue
        except (OSError, RuntimeError):
            continue
        legacy = _get_vrm_config_path(alias.stem, "_emotion.json", create_dir=False)
        if legacy and legacy.is_file():
            return True
    return False


def _read_emotion_config_path(model_name):
    from services.model_workshop.runtime import snapshot

    row = None
    if _is_valid_vrm_model_name(model_name):
        try:
            config = get_config_manager()
            vrm_dir = getattr(config, "vrm_dir", None)
            local = _find_vrm_model_file(vrm_dir, model_name) if vrm_dir is not None else None
            if local is not None and local.stem != model_name:
                # Only local aliases need model lookup and the workshop registry.
                selected, prefix = _get_model_path(model_name)
                if prefix == VRM_USER_PATH and selected == local:
                    row = snapshot(config).record_for(local)
        except (OSError, ValueError, RuntimeError):
            # Keep serving a readable legacy mapping if the alias cannot be resolved.
            logger.debug("VRM alias lookup unavailable for %r", model_name, exc_info=True)
    return _model_emotion_config_path(model_name, row, for_read=True)


def _get_physics_config_path(model_name: str) -> Path | None:
    """Get the physics profile path for a model; read-only, never creates the directory."""
    return _get_vrm_config_path(model_name, "_physics.json", create_dir=False)


def _drop_non_finite(value):
    """Replace NaN/Infinity with None so the response stays valid JSON.

    Python's json reader accepts NaN, Infinity and overflowing exponents, but the
    response renderer refuses them and the request would fail with 500. Nulls are
    skipped by the frontend's Number.isFinite checks, so the finite values still apply.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _drop_non_finite(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_drop_non_finite(item) for item in value]
    return value


def _get_model_path(model_name: str) -> tuple[Path | None, str]:
    """Get the VRM model file path; returns (path, url_prefix)."""
    if not _is_valid_vrm_model_name(model_name):
        logger.warning(f"无效的模型名称: {model_name!r}")
        return None, ""

    config_mgr = get_config_manager()
    project_root = config_mgr.project_root

    # Prefer project paths and original lowercase extensions, then support existing case variants on disk.
    for vrm_dir, url_prefix in (
        (project_root / "static" / "vrm", VRM_STATIC_PATH),
        (config_mgr.vrm_dir, VRM_USER_PATH),
    ):
        if url_prefix == VRM_USER_PATH:
            config_mgr.ensure_vrm_directory()
        try:
            model_path = _find_vrm_model_file(vrm_dir, model_name)
        except (OSError, RuntimeError, ValueError):
            # An escaping candidate is refused, never returned; like a looping or
            # unreadable entry it must not hide the same name in later directories.
            continue
        if model_path is not None:
            return model_path, url_prefix

    # /models lists Workshop VRMs too, so the emotion manager can pick them (#3379).
    workshop_roots = _workshop_roots()
    for item_dir in _iter_workshop_vrm_dirs():
        allowed_root = _workshop_item_root_for_dir(item_dir, workshop_roots) or item_dir
        try:
            model_path = _find_vrm_model_file(item_dir, model_name, allowed_root=allowed_root)
        except (OSError, RuntimeError, ValueError):
            # An unreadable, looping or escaping entry must not hide models in later items.
            continue
        if model_path is not None:
            return model_path, VRM_WORKSHOP_PATH

    return None, ""


def _workshop_roots() -> list[Path]:
    """Workshop roots to search, the Steam root first.

    Startup mounts /workshop at the Steam install root derived from the
    subscribed items (the same folders /models lists); the configured root
    (user_mod_folder, cached or default folder) is the fallback mount when
    Steam is unavailable. Both are searched so a mapping can be saved in either
    case without a Steam query. Items installed in other Steam libraries live
    under those libraries' roots, which /workshop also serves; they come last.
    """
    candidates = []
    for getter in (get_steam_workshop_path, _resolve_workshop_search_dir):
        try:
            candidates.append(getter())
        except Exception as e:
            logger.warning(f"获取创意工坊目录失败: {e}")
    try:
        candidates.extend(get_steam_workshop_library_roots())
    except Exception as e:
        logger.warning(f"获取Steam创意工坊库目录失败: {e}")
    roots = []
    for root in candidates:
        if not root:
            continue
        try:
            resolved = Path(root).resolve()
        except (OSError, RuntimeError):  # Python 3.11 raises RuntimeError on symlink loops
            continue
        try:
            is_dir = resolved.is_dir()
        except OSError:  # e.g. a registered library that lost its access permission
            continue
        if is_dir and resolved not in roots:
            roots.append(resolved)
    return roots


def _resolve_existing_dir(path: Path, *, strict: bool = False) -> Path | None:
    """Resolve a path to an existing directory.

    With ``strict=False`` (default), returns ``None`` on symlink loops or OSError.
    With ``strict=True``, returns ``None`` only when ``path`` is confirmed absent
    or not a directory; unreadable/looping directories propagate so cleanup keeps
    potentially shared configs.
    """
    try:
        resolved = path.resolve()
        if resolved.is_dir():
            return resolved
        return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, RuntimeError):
        if strict:
            raise
        return None


def _workshop_item_root_for_dir(directory: Path, roots: list[Path]) -> Path | None:
    """Return the resolved numeric Workshop item root enclosing ``directory``, if any."""
    try:
        resolved_dir = directory.resolve()
    except (OSError, RuntimeError):
        return None
    for root in roots:
        try:
            rel = resolved_dir.relative_to(root)
        except ValueError:
            continue
        if rel.parts and rel.parts[0].isascii() and rel.parts[0].isdigit():
            item_root = _resolved_child_dir(root / rel.parts[0], root)
            if item_root is not None and resolved_dir.is_relative_to(item_root):
                return item_root
    return None


def _iter_workshop_item_dirs(item_root: Path, *, strict: bool = False):
    """Yield a resolved Workshop item folder and its real nested subdirectories.

    Symlinked subdirectories and targets resolving outside ``item_root`` are skipped
    so recursive listing, emotion lookup, and cleanup stay bounded to the item folder.
    With ``strict=True``, directory read/permission errors propagate instead of being
    skipped so shared-config cleanup does not produce false negatives.
    """
    visited: set[Path] = {item_root}
    pending = [item_root]
    while pending:
        current = pending.pop(0)
        yield current
        try:
            children = sorted(current.iterdir())
        except OSError:
            if strict:
                raise
            continue
        for child in children:
            try:
                if child.is_symlink():
                    continue
            except OSError:
                if strict:
                    raise
                continue
            resolved_child = _resolved_child_dir(child, item_root, strict=strict)
            if resolved_child is not None and resolved_child not in visited:
                visited.add(resolved_child)
                pending.append(resolved_child)


def _iter_workshop_vrm_dirs():
    """Yield installed Workshop item folders and all their nested subfolders.

    Mirrors the recursive scan used by Steam install validation and /models.
    Each yielded folder is resolved and must stay inside its parent (item inside
    root, nested subfolders inside item), so a symlinked folder cannot widen the
    boundary _find_vrm_model_file checks.
    """
    for root in _workshop_roots():
        try:
            item_dirs = sorted(p for p in root.iterdir() if p.name.isascii() and p.name.isdigit())
        except OSError as e:
            logger.warning(f"读取创意工坊目录失败: {e}")
            continue
        for item_dir in item_dirs:
            item_dir = _resolved_child_dir(item_dir, root)
            if item_dir is None:
                continue
            yield from _iter_workshop_item_dirs(item_dir)


def _resolved_child_dir(path: Path, parent: Path, *, strict: bool = False) -> Path | None:
    """Resolved directory path, or None if it is not a directory under ``parent``."""
    try:
        resolved = path.resolve()
        if resolved != parent and resolved.is_relative_to(parent) and resolved.is_dir():
            return resolved
        return None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, RuntimeError):  # Python 3.11 raises RuntimeError on symlink loops
        if strict:
            raise
        return None


def _find_vrm_model_file(
    vrm_dir: Path,
    model_name: str,
    *,
    keep_links: bool = False,
    allowed_root: Path | None = None,
) -> Path | None:
    """Resolved model file, or with ``keep_links`` the matching link itself.

    Deletion passes ``keep_links``: ``Path.unlink`` on the link does not follow
    it, so deleting never removes the file it points to (which may be another
    listed model, or one reached through an unsearchable ``locked/..``).
    """
    boundary = (allowed_root or vrm_dir).resolve()
    canonical_path = vrm_dir / f"{model_name}.vrm"
    def candidates():
        yield canonical_path
        yield from (path for path in _iter_vrm_model_files(vrm_dir)
                    if path.stem == model_name and path != canonical_path)
    for candidate in candidates():
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError):
            # A looping link (RuntimeError on 3.11) must not hide a valid case variant.
            continue
        if not resolved.is_relative_to(boundary):
            logger.warning(f"路径穿越尝试被阻止: {model_name!r}")
            raise ValueError("路径越界")
        # Type cannot be checked: try the next candidate instead of failing the lookup.
        if resolved.suffix.lower() == '.vrm' and _file_check(resolved):
            return candidate if keep_links and candidate.is_symlink() else resolved
    return None


def _is_unverifiable_vrm_link(path: Path) -> bool:
    """A link whose target type cannot be checked (e.g. it points into an unreadable folder).

    The upload's "already exists" check counts such an entry while the model
    lookup skips it, so deletion removes the link itself: ``Path.unlink`` does
    not follow links, so nothing the link points to is touched.
    """
    try:
        return path.is_symlink() and _file_check(path) is None
    except OSError:
        return False


def _find_unverifiable_vrm_link(vrm_dir: Path, model_name: str) -> Path | None:
    return next((path for path in _iter_vrm_model_files(vrm_dir)
                 if path.stem == model_name and _is_unverifiable_vrm_link(path)), None)


def _uncheckable_vrm_link_taking_name(model_name: str, directories, user_dir: Path) -> Path | None:
    """The uncheckable link in ``user_dir`` that alone takes ``model_name`` for uploads.

    None when a checkable model with this name exists: that one is listed and
    can be deleted from the UI, so the usual "already exists" message applies.
    """
    matches = [path for directory in directories for path in _iter_vrm_model_files(directory)
               if path.stem.casefold() == model_name.casefold()]
    if any(_file_check(path) for path in matches):
        return None
    return next((path for path in matches if path.parent == user_dir and _is_unverifiable_vrm_link(path)), None)


def _is_vrm_basename(filename: str) -> bool:
    # Legacy files can violate the upload policy. Keep the directory boundary
    # check in both deletion routes and reject path syntax here.
    return filename.lower().endswith('.vrm') and Path(filename).name == filename and not any(
        char in filename for char in ('/', chr(92), chr(0))
    )


def _vrm_model_stem_exists(model_name: str, directories) -> bool:
    # Conservatively protect mappings shared on case-insensitive filesystems.
    return any(path.stem.casefold() == model_name.casefold()
               for directory in directories for path in _iter_vrm_model_files(directory))


async def _cleanup_vrm_model_configs(model_name: str):
    # Built-in/user models and case-variant extensions intentionally share a mapping.
    try:
        config_mgr = get_config_manager()
        directories = [config_mgr.project_root / 'static' / 'vrm', config_mgr.vrm_dir]
        emotion_config = _get_emotion_config_path(model_name)
        physics_config = _get_physics_config_path(model_name)
        has_emotion = bool(emotion_config and emotion_config.is_file())
        has_physics = bool(physics_config and physics_config.is_file())
        if not has_emotion and not has_physics:
            return
        workshop = await get_subscribed_workshop_items()
        if not isinstance(workshop, dict) or not workshop.get('success'):
            raise RuntimeError("无法确认创意工坊的共享映射")
        for item in workshop.get('items', []):
            installed_folder = item.get('installedFolder')
            if not installed_folder or not item.get('publishedFileId'):
                continue
            folder = _resolve_existing_dir(Path(installed_folder), strict=True)
            if folder is not None:
                directories.extend(_iter_workshop_item_dirs(folder, strict=True))

        targets = []
        if has_emotion:
            targets.append((emotion_config, '_emotion.json'))
        if has_physics:
            targets.append((physics_config, '_physics.json'))

        # Each config is handled on its own, so a locked emotion file does not keep the physics one.
        for config_path, suffix in targets:
            try:
                shared = False
                for directory in directories:
                    for model in _iter_vrm_model_files(directory):
                        other_config = config_path.parent / f"{model.stem}{suffix}"
                        if model.stem == model_name or (other_config.is_file() and other_config.samefile(config_path)):
                            shared = True
                            break
                    if shared:
                        break
                if not shared:
                    config_path.unlink()
            except Exception as e:
                logger.warning(f"删除模型配置失败 ({config_path.name}): {e}")
    except Exception as e:
        logger.warning(f"删除模型配置失败: {e}")


async def _delete_managed_vrm(config_mgr, target, *, missing=False):
    """Keep the original deletion entry points, but fence all managed cleanup together."""
    from services.model_workshop import runtime
    captured = await _drain_sync(
        lambda: runtime.snapshot_for_mutation(config_mgr).mutation_record_for(target, missing=missing)
    )
    if captured is None:
        return False
    model_name = target.stem
    def targets():
        return [(path, suffix) for suffix in ('_emotion.json', '_physics.json')
                if (path := _get_vrm_config_path(model_name, suffix, create_dir=False)) is not None and path.is_file()]
    # Steam discovery can wait for the main loop/network. Never hold the local
    # lifecycle or storage fence while awaiting that independent service.
    workshop = None
    if await _drain_sync(targets):
        try:
            workshop = await get_subscribed_workshop_items()
        except Exception:
            # Match ordinary deletion: unavailable Steam discovery cannot
            # prevent model removal, and uncertain shared mappings stay intact.
            logger.warning("Steam discovery unavailable; preserving VRM mappings")
    def auxiliary():
        current = targets()
        if not current:
            return True
        if not isinstance(workshop, dict) or not workshop.get('success'):
            logger.warning("Steam ownership unknown; preserving shared VRM mappings")
            return True  # Best-effort config cleanup, as in the original route.
        directories = [config_mgr.project_root / 'static' / 'vrm', config_mgr.vrm_dir]
        try:
            for item in workshop.get('items', []):
                if item.get('installedFolder') and item.get('publishedFileId'):
                    folder = _resolve_existing_dir(Path(item['installedFolder']), strict=True)
                    if folder is not None:
                        directories.extend(_iter_workshop_item_dirs(folder, strict=True))
        except (OSError, RuntimeError):
            logger.warning("Workshop directory unreadable during VRM delete; preserving shared mappings")
            return False
        complete = True
        for config_path, suffix in current:
            try:
                shared = any(model.stem == model_name or (
                    (other := config_path.parent / f"{model.stem}{suffix}").is_file() and other.samefile(config_path)
                ) for directory in directories for model in _iter_vrm_model_files(directory))
                if not shared:
                    config_path.unlink()
            except OSError:
                complete = False
        return complete
    # Capture above the network await: an old request must not delete a new
    # reinstall, including its associated emotion/physics configuration.
    await _drain_sync(lambda: runtime.remove_managed_model(config_mgr, captured, auxiliary))
    return True


@router.delete('/model/{model_name}')
async def delete_vrm_model(model_name: str):
    """Delete the specified user-imported VRM model."""
    try:
        config_mgr = get_config_manager()
        config_mgr.ensure_vrm_directory()
        vrm_dir = config_mgr.vrm_dir

        # Basic safety checks: reject empty names or path separators.
        if not model_name or not _is_vrm_basename(f"{model_name}.vrm"):
            return JSONResponse(status_code=400, content={"success": False, "error": f"无效的模型名称: {model_name!r}"})

        # Allow deleting VRM models only under the user directory.
        try:
            vrm_path = _find_vrm_model_file(vrm_dir, model_name, keep_links=True)
        except ValueError as e:
            return JSONResponse(status_code=400, content={"success": False, "error": str(e)})
        if vrm_path is None:
            # Only when no checkable model matches; this is the link, not its target.
            vrm_path = _find_unverifiable_vrm_link(vrm_dir, model_name)
        if vrm_path is None:
            if await _delete_managed_vrm(config_mgr, vrm_dir / f"{model_name}.vrm", missing=True):
                return {"success": True, "deleted": True}
            return JSONResponse(status_code=404, content={"success": False, "error": f"未在用户目录中找到模型 {model_name}，可能是内置模型，无法删除"})

        if await _delete_managed_vrm(config_mgr, vrm_path):
            return {"success": True, "deleted": True}
        vrm_path.unlink()
        await _cleanup_vrm_model_configs(model_name)
        logger.info(f"已删除VRM模型: {model_name}")
        return {"success": True, "message": f"模型 {model_name} 已成功删除"}
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"删除VRM模型失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/emotion_mapping/{model_name}')
async def get_emotion_mapping(model_name: str):
    """Get the emotion mapping configuration of a VRM model."""
    try:
        config_path = await _drain_sync(lambda: _read_emotion_config_path(model_name))

        # Check if model_name is invalid (returns None from _get_emotion_config_path)
        if config_path is None:
            error_msg = f"Invalid model name: {model_name!r}"
            logger.error(f"获取VRM情感映射配置失败: {error_msg}")
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": error_msg}
            )

        try:
            config = await read_json_async(config_path)
        except FileNotFoundError:
            config = DEFAULT_MOOD_MAP
        return {"success": True, "config": config, "is_default": config == DEFAULT_MOOD_MAP}

    except json.JSONDecodeError as e:
        logger.warning(f"情感配置文件 JSON 损坏，回退到默认配置: {e}")
        return {"success": True, "config": DEFAULT_MOOD_MAP, "is_default": True}

    except Exception as e:
        logger.error(f"获取VRM情感映射配置失败: {e}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(e)}
        )


@router.get('/physics_profile/{model_name}')
async def get_physics_profile(model_name: str):
    """Get the spring bone physics profile of a VRM model."""
    try:
        config_path = _get_physics_config_path(model_name)

        if config_path is None:
            error_msg = f"Invalid model name: {model_name!r}"
            logger.error(f"获取VRM物理配置失败: {error_msg}")
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": error_msg}
            )

        if not config_path.is_file():
            return {"success": True, "config": None, "source": "absent"}

        # utf-8-sig: Unity/C# writers commonly emit a UTF-8 BOM.
        config = await read_json_async(config_path, encoding="utf-8-sig")
        if not isinstance(config, dict):
            logger.warning(f"物理配置文件不是 JSON 对象，回退到默认行为: {config_path.name}")
            return {"success": True, "config": None, "source": "corrupt"}
        return {"success": True, "config": _drop_non_finite(config), "source": "file"}

    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.warning(f"物理配置文件 JSON 损坏，回退到默认行为: {e}")
        return {"success": True, "config": None, "source": "corrupt"}

    except Exception as e:
        logger.error(f"获取VRM物理配置失败: {e}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(e)}
        )


@guarded_router.post('/emotion_mapping/{model_name}')
async def update_emotion_mapping(model_name: str, request: Request):
    """Update the emotion mapping configuration of a VRM model."""
    try:
        data = await request.json()

        # 1. Require a dict/object top-level payload.
        if not isinstance(data, dict):
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": "无效的数据结构：必须是对象"}
            )

        # 2. Normalize each emotion-mapping value.
        normalized_data = {}
        for emotion_key, value in data.items():
            # Skip nonstring keys.
            if not isinstance(emotion_key, str) or not emotion_key.strip():
                continue

            # Normalize values to nonempty string arrays.
            if isinstance(value, str):
                # Convert single strings to arrays.
                if value.strip():
                    normalized_data[emotion_key] = [value.strip()]
            elif isinstance(value, list):
                # Filter/convert to strings, discarding empty entries.
                str_items = []
                for item in value:
                    if isinstance(item, str) and item.strip():
                        str_items.append(item.strip())
                if str_items:
                    normalized_data[emotion_key] = str_items
            # Skip other types.

        # Only an explicit {} resets the model. Invalid entries must never erase a mapping.
        if data and not normalized_data:
            return JSONResponse(
                status_code=400,
                content={"success": False, "error": "无效的数据：规范化后无有效情感映射"}
            )

        from services.model_workshop.runtime import snapshot_for_mutation, write_managed_json

        config = get_config_manager()

        def select_model():
            model_path, _ = _get_model_path(model_name)
            if model_path is None:
                return None, None, None
            captured = snapshot_for_mutation(config).mutation_record_for(model_path)
            return model_path, captured, _model_emotion_config_path(model_name, captured)

        model_path, captured, config_path = await _drain_sync(select_model)
        if not model_path:
            return JSONResponse(
                status_code=404,
                content={"success": False, "error": "模型不存在"}
            )

        if not config_path:
            return JSONResponse(
                status_code=500,
                content={"success": False, "error": "无法创建配置目录"}
            )

        # Serialize this existing local edit with managed delete/reinstall.
        def save_mapping():
            # Keep the canonical defaults only when deletion would expose a legacy alias.
            keep_defaults = not data and captured is not None and _has_legacy_emotion_alias(
                config.vrm_dir, model_path
            )
            if write_managed_json(
                config, config_path, DEFAULT_MOOD_MAP if keep_defaults else normalized_data,
                kind='vrm', model_path=model_path, captured=captured,
                reset_vrm_emotion=not data and not keep_defaults,
            ):
                return True
            if not data:
                config_path.unlink(missing_ok=True)
                return True
            return False

        if not await _drain_sync(save_mapping):
            await atomic_write_json_async(config_path, normalized_data, ensure_ascii=False, indent=2)

        logger.info(f"已保存VRM模型 {model_name} 的情感映射配置")

        return {"success": True, "message": "配置保存成功"}

    except json.JSONDecodeError:
        return JSONResponse(
            status_code=400,
            content={"success": False, "error": "无效的JSON格式"}
        )
    except WorkshopError as exc:
        return JSONResponse(status_code=409, content={"success": False, "error_code": str(exc)})
    except Exception as e:
        logger.error(f"保存VRM情感映射配置失败: {e}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(e)}
        )


@router.get('/expressions/{model_name}')
async def get_model_expressions(model_name: str):
    """Get fallback expression candidates, supplemented by saved bindings.

    Keep the common reference list and append additional names from the model's
    saved emotion mapping. Bindings must not limit what the editor can select.
    These candidates are not verified model capabilities; the frontend uses
    the actual expression list when a model has been loaded.
    """
    common_expressions = [
        "neutral", "happy", "joy", "fun", "smile", "joy_01",
        "relaxed", "content",
        "sad", "sorrow", "grief",
        "angry", "anger",
        "surprised", "surprise", "shock",
        "blink", "blink_l", "blink_r",
        "aa", "ih", "ou", "ee", "oh",
        "lookUp", "lookDown", "lookLeft", "lookRight"
    ]

    try:
        config_path = await _drain_sync(lambda: _read_emotion_config_path(model_name))
        if config_path and config_path.is_file():
            mapping = await read_json_async(config_path)
            expressions = common_expressions.copy()
            seen = set(expressions)
            if isinstance(mapping, dict):
                for value in mapping.values():
                    names = value if isinstance(value, list) else [value]
                    for name in names:
                        if not isinstance(name, str):
                            continue
                        name = name.strip()
                        if name and name not in seen:
                            seen.add(name)
                            expressions.append(name)
            if len(expressions) > len(common_expressions):
                return {
                    "success": True,
                    "expressions": expressions,
                    "source": "common_with_emotion_mapping",
                    "note": "通用备用列表已补充保存的表情名称，实际可用表情以模型为准"
                }

        return {
            "success": True,
            "expressions": common_expressions,
            "source": "common",
            "note": "这是常见表情列表，实际表情以模型为准"
        }

    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        logger.warning(f"情感配置文件损坏，回退到常见表情列表: {e}")
        return {
            "success": True,
            "expressions": common_expressions,
            "source": "common",
            "note": "这是常见表情列表，实际表情以模型为准"
        }

    except Exception as e:
        logger.error(f"获取VRM表情列表失败: {e}")
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": str(e)}
        )


router.include_router(guarded_router)
