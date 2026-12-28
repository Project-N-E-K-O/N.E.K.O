# -*- coding: utf-8 -*-
"""PNGTuber model package endpoints."""

import asyncio
import json
import math
import re
import secrets
import shutil
import threading
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, File, Request, UploadFile
from fastapi.responses import JSONResponse

from services.pngtuber.downloads import DownloadBusy, PNGTuberDownloads

from .model_file_errors import ModelFileError, model_file_error
from .pngtuber_importers import PNGTuberImportError, import_pngtuber_package
from .shared_state import get_config_manager
from .system_router import _validate_local_mutation_request
from .system_router._shared import LocalMutationRoute
from utils.asyncio_executor import to_thread_through_cancellation
from utils.logger_config import get_module_logger

router = APIRouter(prefix="/api/model/pngtuber", tags=["pngtuber"])
guarded_router = APIRouter(route_class=LocalMutationRoute)
logger = get_module_logger(__name__, "Main")

PNGTUBER_USER_PATH = "/user_pngtuber"
PNGTUBER_STATIC_PATH = "/static/pngtuber"
PNGTUBER_EXTENSIONS = {".png", ".gif", ".jpg", ".jpeg", ".webp"}
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_PACKAGE_SIZE = 250 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024
_PNGTUBER_PUBLISH_LOCK = threading.Lock()
_ACTIVE_UPLOAD_STAGING_DIRS: set[Path] = set()
_UPLOAD_STAGING_DIR_RE = re.compile(r"^\.[0-9a-f]{16}\.uploading$")
_STALE_UPLOAD_STAGING_AGE_SECONDS = 3600.0


def _cleanup_stale_upload_staging_dirs(
    base_dir: Path,
    *,
    legacy_model_dir_name: str | None = None,
    max_age_seconds: float = _STALE_UPLOAD_STAGING_AGE_SECONDS,
) -> None:
    """Best-effort sweep of abandoned PNGTuber staging directories from crashed uploads."""
    cutoff = time.time() - max_age_seconds
    legacy_dir_name = f".{legacy_model_dir_name}.uploading" if legacy_model_dir_name else None
    try:
        resolved_root = base_dir.resolve()
        entries = list(base_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            is_new_staging = bool(_UPLOAD_STAGING_DIR_RE.fullmatch(entry.name))
            is_legacy_staging = (
                legacy_dir_name is not None
                and entry.name == legacy_dir_name
                and not is_new_staging
            )
            if (not is_new_staging and not is_legacy_staging) or entry.is_symlink():
                continue
            resolved = entry.resolve()
            if not entry.is_dir() or resolved.parent != resolved_root:
                continue
            with _PNGTUBER_PUBLISH_LOCK:
                if resolved in _ACTIVE_UPLOAD_STAGING_DIRS:
                    continue
            if is_legacy_staging or entry.stat().st_mtime <= cutoff:
                shutil.rmtree(entry, ignore_errors=True)
        except OSError:
            continue


def _discard_upload_staging_dir(staging_dir: Path) -> None:
    """Remove a request's staging directory if present and release its active reservation."""
    resolved = staging_dir.resolve()
    try:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
    finally:
        with _PNGTUBER_PUBLISH_LOCK:
            _ACTIVE_UPLOAD_STAGING_DIRS.discard(resolved)


def _create_upload_staging_dir(base_dir: Path, *, legacy_model_dir_name: str | None = None) -> Path:
    """Create an exclusive, short per-request staging directory for a PNGTuber upload."""
    _cleanup_stale_upload_staging_dirs(base_dir, legacy_model_dir_name=legacy_model_dir_name)
    for _ in range(32):
        candidate = base_dir / f".{secrets.token_hex(8)}.uploading"
        resolved = candidate.resolve()
        with _PNGTUBER_PUBLISH_LOCK:
            if resolved in _ACTIVE_UPLOAD_STAGING_DIRS:
                continue
            _ACTIVE_UPLOAD_STAGING_DIRS.add(resolved)
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            with _PNGTUBER_PUBLISH_LOCK:
                _ACTIVE_UPLOAD_STAGING_DIRS.discard(resolved)
            continue
        except BaseException:
            with _PNGTUBER_PUBLISH_LOCK:
                _ACTIVE_UPLOAD_STAGING_DIRS.discard(resolved)
            raise
    raise FileExistsError(f"Could not allocate unique staging directory in {base_dir}")


def _slugify_name(name: str) -> str:
    cleaned = re.sub(r"[^\w.-]+", "_", (name or "").strip(), flags=re.UNICODE)
    cleaned = cleaned.strip("._-")
    return cleaned or "pngtuber_model"


def _safe_relative_path(raw_path: str) -> PurePosixPath | None:
    normalized = (raw_path or "").replace("\\", "/").strip("/")
    if not normalized:
        return None
    rel = PurePosixPath(normalized)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        return None
    return rel


def _resolve_delete_folder_from_key(key: str) -> str | None:
    normalized = (key or "").replace("\\", "/").strip()
    if not normalized:
        return None

    parsed = urlsplit(normalized)
    if parsed.scheme and parsed.path:
        normalized = parsed.path
    else:
        normalized = normalized.split("?", 1)[0].split("#", 1)[0]

    rel = _safe_relative_path(normalized)
    if rel is None:
        return None

    parts = rel.parts
    user_prefix = PNGTUBER_USER_PATH.strip("/")
    if parts and parts[0] == user_prefix:
        parts = parts[1:]
    if not parts:
        return None

    if parts[-1].lower() == "model.json":
        if len(parts) != 2:
            return None
        return parts[-2]

    if len(parts) != 1:
        return None
    return parts[0]


def _split_upload_root(paths: list[PurePosixPath]) -> tuple[str, dict[PurePosixPath, PurePosixPath]]:
    first_parts = {p.parts[0] for p in paths if p.parts}
    if len(first_parts) == 1 and all(len(p.parts) > 1 for p in paths):
        root = next(iter(first_parts))
        return root, {p: PurePosixPath(*p.parts[1:]) for p in paths}
    return "", {p: p for p in paths}


def _read_model_json(package_dir: Path) -> dict:
    with open(package_dir / "model.json", "r", encoding="utf-8") as f:
        return json.load(f)


def _normalize_pngtuber_config(
    model_dir_name: str,
    model_json: dict,
    url_root: str = PNGTUBER_USER_PATH,
) -> dict:
    raw = model_json.get("pngtuber") or model_json.get("_reserved", {}).get("avatar", {}).get("pngtuber") or {}
    result: dict = {}
    model_url_root = f"{url_root.rstrip('/')}/{model_dir_name}"
    image_fields = [
        "idle_image",
        "talking_image",
        "drag_image",
        "click_image",
        "happy_image",
        "sad_image",
        "angry_image",
        "surprised_image",
    ]

    for field in image_fields:
        value = raw.get(field, "")
        if not isinstance(value, str) or not value.strip():
            result[field] = ""
            continue
        stripped = value.replace("\\", "/").strip()
        if stripped.startswith(("/", "http://", "https://")):
            result[field] = stripped
        else:
            rel = _safe_relative_path(stripped)
            result[field] = f"{model_url_root}/{rel.as_posix()}" if rel else ""

    metadata_path = raw.get("layered_metadata") or raw.get("metadata")
    if isinstance(metadata_path, str) and metadata_path.strip():
        stripped = metadata_path.strip().replace("\\", "/")
        if stripped.startswith(("/", "http://", "https://")):
            result["layered_metadata"] = stripped
        else:
            rel = _safe_relative_path(stripped)
            result["layered_metadata"] = f"{model_url_root}/{rel.as_posix()}" if rel else ""
    else:
        result["layered_metadata"] = ""

    adapter = raw.get("adapter")
    if isinstance(adapter, str):
        result["adapter"] = adapter
    elif result["layered_metadata"]:
        result["adapter"] = "layered_canvas_v1"
    else:
        result["adapter"] = ""

    result["scale"] = raw.get("scale", 1)
    result["offset_x"] = raw.get("offset_x", 0)
    result["offset_y"] = raw.get("offset_y", 0)
    try:
        scale_number = float(result["scale"])
        mobile_scale_default = min(scale_number, 1) if math.isfinite(scale_number) else 1
    except (TypeError, ValueError):
        mobile_scale_default = 1
    result["mobile_scale"] = raw.get("mobile_scale", mobile_scale_default)
    result["mobile_offset_x"] = raw.get("mobile_offset_x", 0)
    result["mobile_offset_y"] = raw.get("mobile_offset_y", 0)
    result["mirror"] = bool(raw.get("mirror", False))
    # 锚点必须在白名单里显式带上：这个函数是重建一个新 dict，漏字段就等于静默丢弃。
    # 运行时的 normalizeConfig 只认这两个值，其它值它自己会退回推导，所以这里不猜。
    anchor = raw.get("position_anchor")
    if anchor in ("center", "bottom_right"):
        result["position_anchor"] = anchor

    # 说话 / 情绪谁压住谁。不加进白名单就会被这里剥掉：界面上选了，
    # 运行时尚且读不到，属于最难自查的一类"设置看起来生效了"。
    priority = raw.get("state_priority")
    if isinstance(priority, str) and priority.strip().lower() in ("talking", "emotion"):
        result["state_priority"] = priority.strip().lower()
    result["source_type"] = raw.get("source_type") or "transparent_asset"
    result["source_format"] = model_json.get("source_format") or raw.get("source_format") or result["source_type"]
    return result


def _validate_model_package(package_dir: Path, model_json: dict) -> None:
    """Raise ``ModelFileError`` when the package cannot be used as a PNGTuber model."""
    if model_json.get("model_type") != "pngtuber":
        raise ModelFileError("pngtuber_wrong_type", "model.json 的 model_type 必须是 pngtuber")

    config = model_json.get("pngtuber") or model_json.get("_reserved", {}).get("avatar", {}).get("pngtuber") or {}
    idle_image = config.get("idle_image")
    if not isinstance(idle_image, str) or not idle_image.strip():
        raise ModelFileError("pngtuber_idle_missing", "PNGTuber 模型必须配置 idle_image")

    for key, value in config.items():
        if not key.endswith("_image") or not isinstance(value, str) or not value.strip():
            continue
        if value.startswith(("/", "http://", "https://")):
            continue
        rel = _safe_relative_path(value)
        if rel is None:
            raise ModelFileError("pngtuber_image_path_invalid", f"{key} 路径无效: {value}", field=key, file=value)
        if rel.suffix.lower() not in PNGTUBER_EXTENSIONS:
            raise ModelFileError("pngtuber_image_format", f"{key} 文件格式不支持: {value}", field=key, file=value)
        if not (package_dir / rel.as_posix()).exists():
            raise ModelFileError("pngtuber_image_missing", f"{key} 引用的文件不存在: {value}", field=key, file=value)


@guarded_router.post("/upload_model")
async def upload_pngtuber_model(files: list[UploadFile] = File(...)):
    if not files:
        return model_file_error("no_file", "没有上传文件")

    config_mgr = get_config_manager()
    if not config_mgr.ensure_pngtuber_directory():
        return model_file_error("folder_unavailable", "PNGTuber目录创建失败", status_code=500)

    upload_paths: list[PurePosixPath] = []
    by_path: dict[PurePosixPath, UploadFile] = {}
    for file in files:
        rel = _safe_relative_path(file.filename or "")
        if rel is None:
            return model_file_error("invalid_upload_path", f"上传路径无效: {file.filename}", file=file.filename or "")
        upload_paths.append(rel)
        by_path[rel] = file

    upload_root, stripped_paths = _split_upload_root(upload_paths)
    model_name_seed = upload_root or ""
    if not model_name_seed:
        model_file = next((f for p, f in by_path.items() if stripped_paths[p] == PurePosixPath("model.json")), None)
        if model_file:
            model_name_seed = Path(model_file.filename or "pngtuber_model").stem
        elif len(upload_paths) == 1:
            model_name_seed = Path(upload_paths[0].name or "pngtuber_model").stem
        else:
            # Multi-file third-party uploads (e.g. a .save/.pngRemix plus sidecar
            # images) carry no shared root and no model.json, but the importer will
            # name the model after the project file. Seed from that file so the
            # early target_dir.exists() check uses the real name instead of the
            # placeholder, which would otherwise reject any upload whenever a folder
            # literally named "pngtuber_model" already exists.
            project_exts = {".save", ".pngremix", ".veadomini", ".veado"}
            project_files = [p for p in upload_paths if p.suffix.lower() in project_exts]
            if len(project_files) == 1:
                model_name_seed = project_files[0].stem
            else:
                model_name_seed = "pngtuber_model"
    model_dir_name = _slugify_name(model_name_seed)

    target_dir = config_mgr.pngtuber_dir / model_dir_name
    if target_dir.exists():
        return model_file_error(
            "already_exists", f"PNGTuber模型 {model_dir_name} 已存在，请先删除或重命名", name=model_dir_name
        )

    temp_dir: Path | None = None
    temp_dir_holder: list[Path] = []

    def _alloc_staging_dir() -> Path:
        created = _create_upload_staging_dir(config_mgr.pngtuber_dir, legacy_model_dir_name=model_dir_name)
        temp_dir_holder.append(created)
        return created

    total_size = 0
    try:
        temp_dir = await to_thread_through_cancellation(_alloc_staging_dir)
        resolved_temp = temp_dir.resolve()
        for original_rel, file in by_path.items():
            stripped_rel = stripped_paths[original_rel]
            target_file = (temp_dir / stripped_rel.as_posix()).resolve()
            try:
                target_file.relative_to(resolved_temp)
            except ValueError:
                raise ModelFileError("invalid_upload_path", f"上传路径越界: {file.filename}", file=file.filename or "")
            await to_thread_through_cancellation(target_file.parent.mkdir, parents=True, exist_ok=True)
            file_size = 0
            out = None
            opened_holder: list = []

            def _open_exclusive(path=target_file, holder=opened_holder):
                fh = open(path, "xb")
                holder.append(fh)
                return fh

            try:
                out = await to_thread_through_cancellation(_open_exclusive)
                while True:
                    chunk = await file.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_size += len(chunk)
                    if total_size > MAX_PACKAGE_SIZE:
                        max_mb = MAX_PACKAGE_SIZE // (1024 * 1024)
                        raise ModelFileError("package_too_large", f"模型包过大，最大允许 {max_mb}MB", max_mb=max_mb)
                    file_size += len(chunk)
                    if file_size > MAX_FILE_SIZE:
                        max_mb = MAX_FILE_SIZE // (1024 * 1024)
                        raise ModelFileError("too_large", f"单个文件过大，最大允许 {max_mb}MB", max_mb=max_mb)
                    await to_thread_through_cancellation(out.write, chunk)
            finally:
                fh = out if out is not None else (opened_holder[0] if opened_holder else None)
                if fh is not None:
                    await to_thread_through_cancellation(fh.close)

        import_result = await to_thread_through_cancellation(import_pngtuber_package, temp_dir, model_dir_name)
        model_json = import_result.model_json
        await to_thread_through_cancellation(_validate_model_package, temp_dir, model_json)

        model_dir_name = _slugify_name(import_result.model_name or model_json.get("name") or model_dir_name)
        target_dir = config_mgr.pngtuber_dir / model_dir_name
        if target_dir.exists():
            return model_file_error(
                "already_exists", f"PNGTuber模型 {model_dir_name} 已存在，请先删除或重命名", name=model_dir_name
            )

        normalized_config = _normalize_pngtuber_config(model_dir_name, model_json)
        model_json["model_type"] = "pngtuber"
        model_json["pngtuber"] = normalized_config
        model_json["source_format"] = import_result.source_format

        def _write_staging_model_json() -> None:
            with open(temp_dir / "model.json", "w", encoding="utf-8") as f:
                json.dump(model_json, f, ensure_ascii=False, indent=2)

        def _publish_pngtuber_model() -> None:
            with _PNGTUBER_PUBLISH_LOCK:
                if target_dir.exists():
                    raise FileExistsError(str(target_dir))
                try:
                    temp_dir.rename(target_dir)
                except OSError as exc:
                    if target_dir.exists():
                        raise FileExistsError(str(target_dir)) from exc
                    raise

        await to_thread_through_cancellation(_write_staging_model_json)
        try:
            await to_thread_through_cancellation(_publish_pngtuber_model)
        except FileExistsError:
            return model_file_error(
                "already_exists", f"PNGTuber模型 {model_dir_name} 已存在，请先删除或重命名", name=model_dir_name
            )
        logger.info("PNGTuber模型上传成功: %s", target_dir)
        return JSONResponse(content={
            "success": True,
            "message": import_result.message or f"PNGTuber模型 {model_json.get('name') or model_dir_name} 上传成功",
            "model_type": "pngtuber",
            "model_name": model_json.get("name") or model_dir_name,
            "name": model_json.get("name") or model_dir_name,
            "folder": model_dir_name,
            "url": f"{PNGTUBER_USER_PATH}/{model_dir_name}/model.json",
            "pngtuber": normalized_config,
            "source_format": import_result.source_format,
            "warnings": import_result.warnings,
            "file_size": total_size,
        })
    except PNGTuberImportError as exc:
        return JSONResponse(
            status_code=400,
            content={
                **exc.body(),
                "source_format": exc.source_format,
                "warnings": exc.warnings,
            },
        )
    except ModelFileError as exc:
        return JSONResponse(status_code=400, content=exc.body())
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"success": False, "error": str(exc)})
    except Exception as exc:
        logger.error("上传PNGTuber模型失败: %s", exc, exc_info=True)
        return JSONResponse(status_code=500, content={"success": False, "error": str(exc)})
    finally:
        staging_dir = temp_dir if temp_dir is not None else (temp_dir_holder[0] if temp_dir_holder else None)
        try:
            if staging_dir is not None:
                await to_thread_through_cancellation(_discard_upload_staging_dir, staging_dir)
        finally:
            for file in files:
                try:
                    await file.close()
                except Exception:
                    pass


@router.get("/models")
async def get_pngtuber_models():
    return await asyncio.to_thread(_get_pngtuber_models)


def _get_pngtuber_models():
    try:
        config_mgr = get_config_manager()
        config_mgr.ensure_pngtuber_directory()
        models = []
        # Keep installed builtin paths selectable for existing character configs.
        # Versioned user installs are separate choices, even for the same model.
        roots = (
            (config_mgr.project_root / "static" / "pngtuber", "builtin", PNGTUBER_STATIC_PATH),
            (config_mgr.pngtuber_dir, "user", PNGTUBER_USER_PATH),
        )
        for root, location, url_root in roots:
            if not root.is_dir():
                continue
            for package_dir in sorted(root.iterdir(), key=lambda p: p.name.lower()):
                if package_dir.name.startswith(".") or not package_dir.is_dir() or not (package_dir / "model.json").exists():
                    continue
                try:
                    model_json = _read_model_json(package_dir)
                    if model_json.get("model_type") != "pngtuber":
                        continue
                    pngtuber = _normalize_pngtuber_config(package_dir.name, model_json, url_root)
                    display_name = model_json.get("name") or package_dir.name
                    models.append({
                        "name": display_name,
                        "folder": package_dir.name,
                        "filename": package_dir.name,
                        "location": location,
                        "type": "pngtuber",
                        "model_type": "pngtuber",
                        "url": f"{url_root}/{package_dir.name}/model.json",
                        "pngtuber": pngtuber,
                        "source_format": model_json.get("source_format", "simple_package"),
                    })
                except Exception as exc:
                    logger.warning("跳过无效PNGTuber模型 %s: %s", package_dir, exc)
        return JSONResponse(content={"success": True, "models": models})
    except Exception as exc:
        logger.error("获取PNGTuber模型列表失败: %s", exc, exc_info=True)
        return JSONResponse(status_code=500, content={"success": False, "error": str(exc)})


@router.delete("/model")
async def delete_pngtuber_model(payload: dict = Body(...)):
    key = payload.get("folder") or payload.get("url") or payload.get("name")
    if not isinstance(key, str) or not key.strip():
        return model_file_error("invalid_path", "缺少PNGTuber模型标识")
    folder = _resolve_delete_folder_from_key(key)
    if not folder:
        return model_file_error("invalid_path", "无效的PNGTuber模型标识")

    config_mgr = get_config_manager()
    config_mgr.ensure_pngtuber_directory()
    target_dir = (config_mgr.pngtuber_dir / folder).resolve()
    root_dir = config_mgr.pngtuber_dir.resolve()
    try:
        target_dir.relative_to(root_dir)
    except ValueError:
        return model_file_error("invalid_path", "路径越界")
    if not target_dir.exists() or not target_dir.is_dir():
        return model_file_error("model_missing", "PNGTuber模型不存在", status_code=404)
    await asyncio.to_thread(shutil.rmtree, target_dir)
    return JSONResponse(content={"success": True, "message": f"PNGTuber模型 {folder} 已删除"})


_optional_downloads = {}
_optional_downloads_lock = threading.Lock()


def _optional_manager():
    config = get_config_manager()
    config.ensure_pngtuber_directory()
    key = (str(config.project_root), str(config.pngtuber_dir))
    with _optional_downloads_lock:
        if key not in _optional_downloads:
            _optional_downloads[key] = PNGTuberDownloads(
                config.project_root / "static/pngtuber-catalog.json", config.pngtuber_dir,
                builtin_root=config.project_root / "static/pngtuber"
            )
        return _optional_downloads[key]


@router.get("/optional")
async def optional_pngtuber_models():
    try:
        manager = await asyncio.to_thread(_optional_manager)
        return {"success": True, "models": await asyncio.to_thread(lambda: [manager.status(row["id"]) for row in manager.entries()])}
    except (ValueError, KeyError, TypeError) as error:
        return JSONResponse(status_code=400, content={"success": False, "error": str(error)})
    except OSError as error:
        return _optional_storage_error(error)


@router.get("/optional/{model_id}")
async def optional_pngtuber_status(model_id: str):
    try:
        return {"success": True, "model": await asyncio.to_thread(lambda: _optional_manager().status(model_id))}
    except (ValueError, KeyError, TypeError) as error:
        return JSONResponse(status_code=400, content={"success": False, "error": str(error)})
    except OSError as error:
        return _optional_storage_error(error)


@router.post("/optional/{model_id}/download")
async def download_optional_pngtuber(model_id: str, request: Request):
    rejected = _validate_local_mutation_request(request, error_defaults={"success": False})
    if rejected is not None:
        return rejected
    try:
        manager = await asyncio.to_thread(_optional_manager)
        await asyncio.to_thread(manager.start, model_id)
        return {"success": True, "model": await asyncio.to_thread(manager.status, model_id)}
    except (ValueError, KeyError, TypeError) as error:
        return JSONResponse(status_code=400, content={"success": False, "error": str(error)})
    except DownloadBusy as error:
        return JSONResponse(status_code=409, content={"success": False, "error_code": "download_busy", "error": str(error)})
    except OSError as error:
        return _optional_storage_error(error)


@router.post("/optional/{model_id}/cancel")
async def cancel_optional_pngtuber(model_id: str, request: Request):
    rejected = _validate_local_mutation_request(request, error_defaults={"success": False})
    if rejected is not None:
        return rejected
    try:
        if not await asyncio.to_thread(lambda: _optional_manager().cancel(model_id)):
            return JSONResponse(status_code=409, content={"success": False, "error": "Download is not cancellable during installation"})
        return {"success": True}
    except (ValueError, KeyError, TypeError) as error:
        return JSONResponse(status_code=400, content={"success": False, "error": str(error)})
    except OSError as error:
        return _optional_storage_error(error)


def _optional_storage_error(error):
    logger.warning("Optional PNGTuber storage unavailable: %s", error, exc_info=True)
    return JSONResponse(status_code=503, content={"success": False, "error_code": "optional_storage_unavailable", "error": "Optional model storage is unavailable; check permissions and retry"})


router.include_router(guarded_router)
