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

"""Mount static assets and register main-server routers and local endpoints."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import stat
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
from fastapi import Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.responses import RangeNotSatisfiable
from starlette.staticfiles import NotModifiedResponse

from config import AUTOSTART_ALLOWED_ORIGINS, AUTOSTART_CSRF_TOKEN
from utils.instance_access import _pinned_origin, _same_origin, is_behind_proxy
from utils.static_asset_aliases import LegacyStaticAssetAliasMixin

from ._shared import runtime

_IS_MAIN_PROCESS = runtime.is_main_process
_config_manager = runtime.config_manager
_get_app_root = runtime.get_app_root
_resolve_user_plugin_base = runtime.resolve_user_plugin_base
app = runtime.app
logger = runtime.logger
_AVATAR_TOOL_ASSET_DIGEST_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def _has_generated_asset_version(query_string: bytes) -> bool:
    """Return whether ``v`` is a content-derived version safe to cache immutably."""
    try:
        query_params = parse_qsl(query_string.decode("ascii"), keep_blank_values=True)
    except UnicodeDecodeError:
        return False

    for key, value in query_params:
        if key != "v":
            continue
        version_tail = value.rsplit("-", 1)[-1]
        if version_tail.isascii() and version_tail.isdigit() and len(version_tail) >= 9:
            return True
    return False


def _avatar_tool_asset_digest_version(query_string: bytes) -> str | None:
    """Return the exact generated avatar-tool digest carried by the query."""
    try:
        query_params = parse_qsl(query_string.decode("ascii"), keep_blank_values=True)
    except UnicodeDecodeError:
        return None
    if not (
        len(query_params) == 1
        and query_params[0][0] == "v"
        and _AVATAR_TOOL_ASSET_DIGEST_PATTERN.fullmatch(query_params[0][1]) is not None
    ):
        return None
    return query_params[0][1]


def _read_avatar_tool_asset(
    path: Path,
    maximum_bytes: int,
) -> tuple[bytes, os.stat_result, str] | None:
    """Read one bounded asset and report the digest of exactly those bytes."""
    with path.open("rb") as stream:
        content = stream.read(maximum_bytes + 1)
        stat_result = os.fstat(stream.fileno())
    if not stat.S_ISREG(stat_result.st_mode):
        return None
    if len(content) > maximum_bytes or stat_result.st_size != len(content):
        return None
    return content, stat_result, hashlib.sha256(content).hexdigest()


class _VerifiedAssetFileResponse(FileResponse):
    """Serve the exact bytes verified for a content-addressed asset URL."""

    _MAX_RANGE_SPECS = 16

    def __init__(self, path: str, content: bytes, stat_result: os.stat_result, digest: str):
        self._verified_content = content
        super().__init__(
            path,
            stat_result=stat_result,
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "ETag": f'"{digest}"',
            },
        )

    @staticmethod
    def _parse_range_header(http_range: str, file_size: int) -> list[tuple[int, int]]:
        # Bound work before Starlette materializes and coalesces every range.
        # Disjoint one-byte ranges otherwise make parsing and multipart headers
        # grow independently of the managed asset-size limit.
        range_spec = http_range.split("=", 1)[-1]
        if range_spec.count(",") + 1 > _VerifiedAssetFileResponse._MAX_RANGE_SPECS:
            raise RangeNotSatisfiable(file_size)
        return FileResponse._parse_range_header(http_range, file_size)

    async def _handle_simple(self, send, send_header_only: bool, send_pathsend: bool = False) -> None:
        # Path-send reopens the file; serve the bytes already verified instead.
        await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
        body = b"" if send_header_only else self._verified_content
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _handle_single_range(
        self, send, start: int, end: int, file_size: int, send_header_only: bool
    ) -> None:
        self.headers["content-range"] = f"bytes {start}-{end - 1}/{file_size}"
        self.headers["content-length"] = str(end - start)
        await send({"type": "http.response.start", "status": 206, "headers": self.raw_headers})
        body = b"" if send_header_only else self._verified_content[start:end]
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def _handle_multiple_ranges(
        self, send, ranges: list[tuple[int, int]], file_size: int, send_header_only: bool
    ) -> None:
        boundary = secrets.token_hex(13)
        _, header = self.generate_multipart(
            ranges, boundary, file_size, self.headers["content-type"]
        )
        body = b"".join(
            header(start, end) + self._verified_content[start:end] + b"\r\n"
            for start, end in ranges
        ) + f"--{boundary}--".encode("latin-1")
        self.headers["content-type"] = f"multipart/byteranges; boundary={boundary}"
        self.headers["content-length"] = str(len(body))
        await send({"type": "http.response.start", "status": 206, "headers": self.raw_headers})
        if send_header_only:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            return
        await send({"type": "http.response.body", "body": body, "more_body": False})


class CustomStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if path.endswith(".js"):
            response.headers["Content-Type"] = "application/javascript"
        if path.replace("\\", "/").startswith("game/") and path.endswith(".mjs"):
            # Relative module imports keep stable URLs, so revalidate the graph.
            response.headers["Cache-Control"] = "no-cache"
        elif _has_generated_asset_version(scope.get("query_string", b"")):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


# User-model reads share one transport guard with Monitor; Main alone performs recovery.
from app.model_workshop_static import WorkshopStaticMixin


class UserModelStaticFiles(WorkshopStaticMixin, CustomStaticFiles):
    pass


class StaticRootFiles(LegacyStaticAssetAliasMixin, CustomStaticFiles):
    """The repository ``static/`` mount; also answers retired asset URLs."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        # Windows file associations may classify .mjs as text/plain. Only
        # repository assets get this override, not user model/mod directories.
        if path.endswith(".mjs"):
            response.headers["Content-Type"] = "application/javascript"
        return response


class AvatarToolStaticFiles(CustomStaticFiles):
    """Expose generated media only; private records never enter HTTP space."""

    async def get_response(self, path, scope):
        from starlette.exceptions import HTTPException as StarletteHTTPException
        from utils.avatar_tool_store import (
            AVATAR_TOOL_LIMITS,
            is_public_avatar_tool_resource_path,
        )

        normalized_path = str(path).replace("\\", "/")
        # is_symlink / resolve / is_file are synchronous filesystem calls; slow or temporarily unavailable
        # network storage roots would block the entire event loop.
        if not await asyncio.to_thread(
            is_public_avatar_tool_resource_path, Path(self.directory), normalized_path
        ):
            raise StarletteHTTPException(status_code=404)
        requested_digest = _avatar_tool_asset_digest_version(
            scope.get("query_string", b"")
        )
        if requested_digest is None:
            # Every generated URL contains exactly one 64-character hexadecimal digest (see _asset_url).
            # Missing/malformed digests or extra parameters cannot originate from this application. Passing them
            # to StaticFiles bypasses size limits and content validation, streaming arbitrary bytes
            # from manually altered or badly synchronized storage roots.
            raise StarletteHTTPException(status_code=404)
        try:
            full_path, stat_result = await asyncio.to_thread(
                self.lookup_path,
                normalized_path,
            )
            if stat_result is None or not stat.S_ISREG(stat_result.st_mode):
                raise StarletteHTTPException(status_code=404)
            verified = await asyncio.to_thread(
                _read_avatar_tool_asset,
                Path(full_path),
                (
                    AVATAR_TOOL_LIMITS["maxAudioBytes"]
                    if normalized_path.endswith(".mp3")
                    else AVATAR_TOOL_LIMITS["maxImageBytes"]
                ),
            )
        except OSError as exc:
            raise StarletteHTTPException(status_code=404) from exc
        if verified is None:
            raise StarletteHTTPException(status_code=404)
        content, opened_stat, actual_digest = verified
        if not secrets.compare_digest(actual_digest, requested_digest):
            # Do not assess integrity here; return 404. These bytes and any record come from two independent
            # reads: while a stale request reads revision N, an atomic PUT may just publish revision N+1.
            # Comparing an old snapshot with a new record quarantines a freshly updated healthy prop.
            # Integrity belongs at store consumption points: get_detail and authoritative pre-interaction
            # reads load the record and validate under _STORE_LOCK, eliminating that window.
            # A user clicking details after a broken image will trigger quarantine there.
            raise StarletteHTTPException(status_code=404)
        response = _VerifiedAssetFileResponse(
            full_path,
            content,
            opened_stat,
            requested_digest,
        )
        if self.is_not_modified(response.headers, Headers(scope=scope)):
            return NotModifiedResponse(response.headers)
        return response


# GAL curtain: generation-service routes and generated-media mounts. The media dirs
# live under /static/vn/assets/, so this must run before the /static mount.
# Main process only; a failure only disables the curtain, never the server.
if _IS_MAIN_PROCESS:
    async def _gal_theater_say(text: str):
        """Let the character voice a line through the proactive-message path plugins use."""
        import time as _time

        from app.main_server.character_runtime import (
            _get_session_manager, _handle_agent_event, _select_fallback_session_manager,
        )
        name, mgr = _select_fallback_session_manager()
        if mgr is None:
            # More than one window is connected: use the current character.
            characters = await asyncio.to_thread(_config_manager.load_characters)
            name = (characters or {}).get('当前猫娘')
            mgr = _get_session_manager(name) if name else None
        if mgr is None:
            return None
        await _handle_agent_event({
            'event_type': 'proactive_message', 'lanlan_name': name, 'text': text, 'summary': text, 'detail': text,
            'channel': 'plugin:gal_theater', 'task_id': '', 'success': True, 'status': 'completed',
            'delivery_mode': 'proactive', 'source_kind': 'plugin', 'source_name': 'gal_theater',
            'timestamp': _time.time(), 'metadata': {}, 'parts': [{'type': 'text', 'text': text}],
            'visibility': [], 'ai_behavior': 'respond', 'priority': 2, 'coalesce_key': 'gal_theater_her',
        })
        return name

    try:
        from main_routers.gal_theater_router import register_gal_theater  # noqa: E402
        register_gal_theater(app, say=_gal_theater_say)
    except Exception as _gal_exc:  # noqa: BLE001
        logger.warning("GAL curtain disabled: %s", _gal_exc)
# Determine the static directory with _get_app_root.
static_dir = os.path.join(_get_app_root(), "static")

app.mount("/static", StaticRootFiles(directory=static_dir), name="static")

# Mount live2d under user Documents (main process only; child processes provide no HTTP service).
if _IS_MAIN_PROCESS:
    from utils.avatar_tool_store import AvatarToolStoreError, get_avatar_tool_store

    _config_manager.ensure_live2d_directory()
    _config_manager.ensure_vrm_directory()
    _config_manager.ensure_mmd_directory()
    _config_manager.ensure_pngtuber_directory()
    try:
        get_avatar_tool_store(_config_manager).initialize()
    except AvatarToolStoreError as exc:
        logger.warning("初始化本地 Avatar Tool 存储失败: %s", exc)
    except Exception:
        # Local props are optional: unexpected errors must not break service startup. The storage root remains
        # pending recovery, retried on its first storage operation.
        logger.exception("初始化本地 Avatar Tool 存储时发生意外错误")
    _config_manager.ensure_chara_directory()

    # CFA (Controlled Folder Access) aware mounting:
    # Prefer readable original Documents models,
    # with a writable AppData fallback mounted for newly imported models.
    _readable_live2d = _config_manager.readable_live2d_dir
    _serve_live2d_path = (
        str(_readable_live2d) if _readable_live2d else str(_config_manager.live2d_dir)
    )

    if os.path.exists(_serve_live2d_path):
        app.mount(
            "/user_live2d",
            UserModelStaticFiles(directory=_serve_live2d_path, config_manager=_config_manager, maintain_main=True),
            name="user_live2d",
        )
        logger.info(f"已挂载用户Live2D目录: {_serve_live2d_path}")

    # CFA: mount the writable fallback additionally for newly imported models.
    if _readable_live2d and str(_config_manager.live2d_dir) != _serve_live2d_path:
        _writable_live2d_path = str(_config_manager.live2d_dir)
        if os.path.exists(_writable_live2d_path):
            app.mount(
                "/user_live2d_local",
                UserModelStaticFiles(directory=_writable_live2d_path, config_manager=_config_manager, maintain_main=True),
                name="user_live2d_local",
            )
            logger.info(f"已挂载本地Live2D目录(CFA回退): {_writable_live2d_path}")
            if _config_manager.is_windows_cfa_fallback_active:
                logger.info(
                    "检测到 Windows CFA 读写分离模式：Live2D 读取目录=%s，写入目录=%s",
                    _serve_live2d_path,
                    _writable_live2d_path,
                )

    # Mount VRM animations (static/vrm/animation) first.
    vrm_animation_path = str(_config_manager.vrm_animation_dir)
    if os.path.exists(vrm_animation_path):
        app.mount(
            "/user_vrm/animation",
            CustomStaticFiles(directory=vrm_animation_path),
            name="user_vrm_animation",
        )
        logger.info(f"已挂载VRM动画目录: {vrm_animation_path}")

    # Mount VRM models (user Documents).
    user_vrm_path = str(_config_manager.vrm_dir)
    if os.path.exists(user_vrm_path):
        app.mount(
            "/user_vrm", UserModelStaticFiles(directory=user_vrm_path, config_manager=_config_manager, maintain_main=True), name="user_vrm"
        )
        logger.info(f"已挂载VRM目录: {user_vrm_path}")

    # Mount project static/vrm as fallback when files reside in the project.
    project_vrm_path = os.path.join(static_dir, "vrm")
    if os.path.exists(project_vrm_path) and os.path.isdir(project_vrm_path):
        logger.info(f"项目VRM目录存在: {project_vrm_path} (可通过 /static/vrm/ 访问)")

    # Mount MMD animations before MMD models.
    mmd_animation_path = str(_config_manager.mmd_animation_dir)
    if os.path.exists(mmd_animation_path):
        app.mount(
            "/user_mmd/animation",
            CustomStaticFiles(directory=mmd_animation_path),
            name="user_mmd_animation",
        )
        logger.info(f"已挂载MMD动画目录: {mmd_animation_path}")

    # Mount MMD models (user Documents).
    user_mmd_path = str(_config_manager.mmd_dir)
    if os.path.exists(user_mmd_path):
        app.mount(
            "/user_mmd", UserModelStaticFiles(directory=user_mmd_path, config_manager=_config_manager, maintain_main=True), name="user_mmd"
        )
        logger.info(f"已挂载MMD目录: {user_mmd_path}")

    user_pngtuber_path = str(_config_manager.pngtuber_dir)
    if os.path.exists(user_pngtuber_path):
        app.mount(
            "/user_pngtuber",
            CustomStaticFiles(directory=user_pngtuber_path),
            name="user_pngtuber",
        )
        logger.info(f"已挂载PNGTuber目录: {user_pngtuber_path}")

    user_avatar_tools_path = str(_config_manager.avatar_tools_dir)
    app.mount(
        "/user_avatar_tools",
        AvatarToolStaticFiles(directory=user_avatar_tools_path, check_dir=False),
        name="user_avatar_tools",
    )
    logger.info("已挂载本地Avatar Tool资源目录: %s", user_avatar_tools_path)

    # Mount project static/mmd as fallback.
    project_mmd_path = os.path.join(static_dir, "mmd")
    if os.path.exists(project_mmd_path) and os.path.isdir(project_mmd_path):
        logger.info(f"项目MMD目录存在: {project_mmd_path} (可通过 /static/mmd/ 访问)")

    # Mount user mod paths.
    user_mod_path = _config_manager.get_workshop_path()
    if os.path.exists(user_mod_path) and os.path.isdir(user_mod_path):
        app.mount(
            "/user_mods", CustomStaticFiles(directory=user_mod_path), name="user_mods"
        )
        logger.info(f"已挂载用户mod路径: {user_mod_path}")

# --- Initialize shared state and mount routes ---
# Import routers explicitly from submodules, avoiding same-name shadowing by package-level exports.
from main_routers.agent_router import router as agent_router  # noqa
from main_routers.avatar_drop_router import router as avatar_drop_router  # noqa
from main_routers.avatar_tool_router import router as avatar_tool_router  # noqa
from main_routers.card_assist_router import router as card_assist_router  # noqa
from main_routers.capture_router import router as capture_router  # noqa
from main_routers.characters_router import router as characters_router  # noqa
from main_routers.cloudsave_router import router as cloudsave_router  # noqa
from main_routers.config_router import router as config_router  # noqa
from main_routers.emote_template_router import router as emote_template_router  # noqa
from main_routers.proactive_router import router as proactive_router  # noqa
from main_routers.proactive_feedback_router import router as proactive_feedback_router  # noqa
from main_routers.galgame_router import router as galgame_router  # noqa
from main_routers.widget_mode_router import router as widget_mode_router  # noqa
from main_routers.icebreaker_router import router as icebreaker_router  # noqa
from main_routers.jukebox_router import router as jukebox_router  # noqa
from main_routers.live2d_router import router as live2d_router  # noqa
from main_routers.memory_router import router as memory_router  # noqa
from main_routers.chat_sync_router import router as chat_sync_router, close_runtime as close_chat_sync_runtime  # noqa
from main_routers.mmd_router import router as mmd_router  # noqa
from main_routers.model_market_router import router as model_market_router  # noqa
from main_routers.music_router import router as music_router  # noqa
from main_routers.pages_router import router as pages_router  # noqa
from main_routers.pngtuber_router import router as pngtuber_router  # noqa
from main_routers.public_knowledge_router import router as public_knowledge_router  # noqa
from main_routers.numeric_theater_router import router as numeric_theater_router  # noqa
from main_routers.storage_location_router import router as storage_location_router  # noqa
from main_routers.plugin_card_router import router as plugin_card_router  # noqa
from main_routers.plugin_media_router import router as plugin_media_router  # noqa
from main_routers.agent_media_router import router as agent_media_router  # noqa
from main_routers.system_router import router as system_router  # noqa
from main_routers.theme_studio_router import router as theme_studio_router  # noqa
from main_routers.tool_router import router as tool_router  # noqa
from main_routers.vrm_router import router as vrm_router  # noqa
from main_routers.vmc_router import router as vmc_router  # noqa
from main_routers.voice_identity_router import router as voice_identity_router  # noqa
from main_routers.audio_message_router import router as audio_message_router  # noqa
from main_routers.websocket_router import router as websocket_router  # noqa
from main_routers.workshop_router import router as workshop_router  # noqa
from main_routers.cookies_login_router import router as cookies_login_router  # noqa
from main_routers.game_router import router as game_router  # noqa
from main_routers.watch_together_router import router as watch_together_router
from main_routers.game_router.drawing_guess import router as drawing_guess_router  # noqa
from main_routers.visit_router import router as visit_router  # noqa
from main_routers.card_drop_router import (  # noqa
    _facts_cors_headers as _card_drop_cors_headers,
    _local_mutation_origin_allowed as _card_drop_mutation_origin_allowed,
    router as card_drop_router,
)
from main_routers.community_oauth import (  # noqa
    callback_router as community_oauth_callback_router,
    router as community_oauth_router,
)
from main_routers.community_remote_proxy import router as community_remote_proxy_router
app.include_router(community_remote_proxy_router)
from main_routers.debug_router import (
    router as debug_router,
    start_watchdog as _start_debug_health_watchdog,
)  # noqa
from main_routers.shared_state import init_shared_state, set_steamworks_initializer  # noqa


# ── Health / fingerprint endpoints ──────────────────────────────────────────
@app.get("/health")
async def health():
    """Return a health response carrying the N.E.K.O signature so the launcher/frontend
    can distinguish this service from a random process squatting on the port."""
    from utils.port_utils import build_health_response
    from config import INSTANCE_ID

    return build_health_response("main", instance_id=INSTANCE_ID)


# ── Card-drop cross-process active-character snapshot ──────────────────────
# Community-card native delegation reads this snapshot for the current
# character identity and optional avatar/reference images.
_card_drop_active_character: dict[str, str] = {}


async def _fallback_active_character_identity() -> tuple[str, str]:
    """Use the configured active character when Pet has not posted a snapshot."""
    try:
        master_name, lanlan_name, *_rest = await _config_manager.aget_character_data()
    except Exception:
        return "", ""
    return str(lanlan_name or "").strip(), str(master_name or "").strip()


def _active_character_cors_headers(request: Request) -> dict[str, str] | None:
    """Preserve native local reads; restrict browser reads to the social origin."""
    if not (request.headers.get("origin") or "").strip():
        return {"Cache-Control": "no-store", "Pragma": "no-cache"}
    return _card_drop_cors_headers(request)


@app.post("/api/card-drop/active-character")
async def set_card_drop_active_character(request: Request, payload: dict):
    """Apply fields and invalidate images when character/model identity changes."""
    if not _card_drop_mutation_origin_allowed(request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    if not isinstance(payload, dict):
        return {"ok": True}
    revision_alias = next(
        (alias for alias in ("modelRevision", "model_revision") if alias in payload),
        None,
    )
    if revision_alias is not None:
        try:
            incoming_revision = max(0, int(payload.get(revision_alias) or 0))
        except (TypeError, ValueError):
            incoming_revision = 0
        try:
            current_revision = max(
                0, int(_card_drop_active_character.get("modelRevision") or 0)
            )
        except (TypeError, ValueError):
            current_revision = 0
        if incoming_revision < current_revision:
            return {"ok": False, "stale": True}
        _card_drop_active_character["modelRevision"] = incoming_revision
    name_changed = False
    if "name" in payload:
        next_name = str(payload.get("name") or "")
        name_changed = next_name != _card_drop_active_character.get("name", "")
        _card_drop_active_character["name"] = next_name

    identity_changed = name_changed
    model_type_supplied = "modelType" in payload or "model_type" in payload
    model_key_supplied = "modelKey" in payload or "model_key" in payload
    for stored_field, aliases in (
        ("modelType", ("modelType", "model_type")),
        ("modelKey", ("modelKey", "model_key")),
    ):
        supplied_alias = next((alias for alias in aliases if alias in payload), None)
        if supplied_alias is None:
            continue
        next_value = str(payload.get(supplied_alias) or "")
        if next_value != _card_drop_active_character.get(stored_field, ""):
            identity_changed = True
        _card_drop_active_character[stored_field] = next_value

    if name_changed:
        if not model_type_supplied:
            _card_drop_active_character.pop("modelType", None)
        if not model_key_supplied:
            _card_drop_active_character.pop("modelKey", None)
    elif model_type_supplied and identity_changed and not model_key_supplied:
        # A type-only transition must not leave the prior model's key attached.
        _card_drop_active_character.pop("modelKey", None)

    if identity_changed:
        for avatar_field in ("dataUrl", "characterReferenceDataUrl"):
            if avatar_field not in payload:
                _card_drop_active_character.pop(avatar_field, None)
    if "dataUrl" in payload:
        _card_drop_active_character["dataUrl"] = str(payload.get("dataUrl") or "")
    if "characterReferenceDataUrl" in payload:
        _card_drop_active_character["characterReferenceDataUrl"] = str(
            payload.get("characterReferenceDataUrl") or ""
        )
    return {"ok": True}


@app.options("/api/card-drop/active-character")
async def active_character_options(request: Request):
    """Allow only the configured community origin to read the local snapshot."""
    cors = _active_character_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@app.get("/api/card-drop/active-character")
async def get_card_drop_active_character(
    request: Request, include_avatar: bool = False
):
    """Return the active name and optionally the larger avatar payloads."""
    cors = _active_character_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    name = str(_card_drop_active_character.get("name", "") or "").strip()
    master_name = ""
    # Community forge used to treat an empty live snapshot as "本体未连接" even
    # when the local ledger/credits were healthy. Fall back to the configured
    # current neko so ticket selection can proceed before Pet avatar sync.
    used_fallback = False
    if not name:
        name, master_name = await _fallback_active_character_identity()
        used_fallback = True
    payload: dict[str, str] = {"name": name}
    if master_name:
        payload["master_name"] = master_name
    if not used_fallback:
        payload["modelType"] = _card_drop_active_character.get("modelType", "")
        payload["modelKey"] = _card_drop_active_character.get("modelKey", "")
    if include_avatar and not used_fallback:
        payload["dataUrl"] = _card_drop_active_character.get("dataUrl", "")
        payload["characterReferenceDataUrl"] = _card_drop_active_character.get(
            "characterReferenceDataUrl", ""
        )
    return JSONResponse(payload, headers=cors)


def _parse_beacon_origin_key(
    raw_value: str | None,
    *,
    allow_path_query_fragment: bool = False,
) -> tuple[str, str, int, int | None] | None:
    """Parse an Origin, Referer, or allowed origin into (scheme, host, effective_port, explicit_port)."""
    if not raw_value:
        return None
    value = raw_value.strip()
    if not value or any(ord(ch) <= 0x20 or ch == "\\" for ch in value):
        return None
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if not allow_path_query_fragment and (
        parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or "?" in value
        or "#" in value
    ):
        return None
    effective_port = port or (443 if scheme == "https" else 80)
    return scheme, parsed.hostname.lower(), effective_port, port


_BEACON_SHUTDOWN_MAX_JSON_BYTES = 4096


def _is_valid_beacon_csrf_token(token: str) -> bool:
    return bool(
        token
        and AUTOSTART_CSRF_TOKEN
        and token.isascii()
        and AUTOSTART_CSRF_TOKEN.isascii()
        and secrets.compare_digest(token, AUTOSTART_CSRF_TOKEN)
    )


async def _read_bounded_beacon_csrf_token(
    request: Request,
    max_bytes: int = _BEACON_SHUTDOWN_MAX_JSON_BYTES,
) -> str:
    """Read an optional small JSON body without unbounded buffering to extract _csrf_token."""
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return ""
    raw_content_length = request.headers.get("content-length")
    if raw_content_length is not None:
        try:
            content_length = int(raw_content_length)
        except ValueError:
            return ""
        if content_length < 0 or content_length > max_bytes:
            return ""
    buf = bytearray()
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            if len(buf) + len(chunk) > max_bytes:
                return ""
            buf.extend(chunk)
    except Exception:
        return ""
    if not buf:
        return ""
    try:
        body = json.loads(buf.decode("utf-8"))
    except Exception:
        return ""
    if isinstance(body, dict) and isinstance(body.get("_csrf_token"), str):
        return body["_csrf_token"]
    return ""


async def _validate_beacon_shutdown_origin(request: Request) -> None:
    """Enforce strict exact-same-origin / Fetch-Metadata / CSRF protection on /api/beacon/shutdown."""
    def _reject() -> None:
        raise HTTPException(
            status_code=403,
            detail={
                "success": False,
                "error_code": "csrf_validation_failed",
                "error": "Request could not be verified",
            },
        )

    if request.scope.get("neko.instance_identity") and not _same_origin(request):
        _reject()

    origin_headers = request.headers.getlist("origin")
    referer_headers = request.headers.getlist("referer")
    if len(origin_headers) > 1 or len(referer_headers) > 1:
        _reject()

    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    raw_origin = origin_headers[0] if origin_headers else None
    raw_referer = referer_headers[0] if referer_headers else None

    allowed_keys = []
    own_key = _parse_beacon_origin_key(str(request.base_url).rstrip("/"))
    if own_key is not None:
        allowed_keys.append(own_key)
    for item in AUTOSTART_ALLOWED_ORIGINS:
        if isinstance(item, str):
            item_key = _parse_beacon_origin_key(item.strip().rstrip("/"))
            if item_key is not None:
                allowed_keys.append(item_key)

    if raw_origin is not None:
        origin_key = _parse_beacon_origin_key(raw_origin, allow_path_query_fragment=False)
    elif raw_referer is not None:
        origin_key = _parse_beacon_origin_key(raw_referer, allow_path_query_fragment=True)
    else:
        origin_key = None

    # Reject explicit invalid/sandboxed Origin (e.g. Origin: null) or invalid Referer immediately.
    if (raw_origin is not None or raw_referer is not None) and origin_key is None:
        _reject()

    # Run all header/origin checks that do not require CSRF before reading any JSON body.
    if sec_fetch_site:
        if sec_fetch_site == "cross-site" or sec_fetch_site not in {"same-origin", "same-site"}:
            _reject()
        if sec_fetch_site == "same-site" and (
            origin_key is None or not any(entry[1] == origin_key[1] for entry in allowed_keys)
        ):
            _reject()

    has_valid_header_csrf = _is_valid_beacon_csrf_token(request.headers.get("x-csrf-token", ""))

    async def _has_valid_csrf_with_body_fallback() -> bool:
        if has_valid_header_csrf:
            return True
        body_token = await _read_bounded_beacon_csrf_token(request)
        return _is_valid_beacon_csrf_token(body_token)

    if sec_fetch_site == "same-site":
        if await _has_valid_csrf_with_body_fallback():
            return
        _reject()

    # If Origin or Referer is present, require exact scheme+host+effective_port match (not arbitrary loopback port).
    if origin_key is not None:
        if any(entry[:3] == origin_key[:3] for entry in allowed_keys):
            return
        if request.scope.get("neko.instance_identity"):
            if raw_origin is not None and _same_origin(request):
                return
            if raw_origin is None:
                pinned_key = _parse_beacon_origin_key(_pinned_origin())
                if pinned_key is not None and pinned_key[:3] == origin_key[:3]:
                    return
                if (
                    is_behind_proxy()
                    and own_key is not None
                    and own_key[0] == "http"
                    and origin_key[0] == "https"
                    and origin_key[1] == own_key[1]
                    and origin_key[2] == (own_key[3] or 443)
                ):
                    return
        if any(entry[1] == origin_key[1] for entry in allowed_keys) and await _has_valid_csrf_with_body_fallback():
            return
        _reject()

    # Headerless requests (no Origin/Referer): allow only with Sec-Fetch-Site: same-origin or valid CSRF token.
    if sec_fetch_site == "same-origin" or await _has_valid_csrf_with_body_fallback():
        return

    _reject()


@app.post("/api/beacon/shutdown", dependencies=[Depends(_validate_beacon_shutdown_origin)])
async def beacon_shutdown():
    """Beacon endpoint: used for graceful server shutdown."""
    try:
        # Get configuration from app.state.
        current_config = runtime.get_start_config()
        # Respond to beacons only when started with --open-browser.
        if current_config["browser_mode_enabled"]:
            logger.info("收到beacon信号，准备关闭服务器...")
            # Schedule server shutdown.
            asyncio.create_task(runtime.shutdown_server_async())
            return {"success": True, "message": "服务器关闭信号已接收"}
    except Exception as e:
        logger.error(f"Beacon处理错误: {e}")
        return {"success": False, "error": str(e)}


def _runtime_shutdown_has_target() -> bool:
    current_config = runtime.get_start_config()
    if callable(current_config.get("request_runtime_shutdown")):
        return True
    if current_config.get("server") is not None:
        return True

    launcher_pid_raw = os.environ.get("NEKO_LAUNCHER_PID", "").strip()
    if os.name != "nt" and launcher_pid_raw:
        try:
            launcher_pid = int(launcher_pid_raw)
        except ValueError:
            return False
        return launcher_pid > 0 and launcher_pid != os.getpid()

    return False


@app.post("/api/runtime/shutdown")
async def runtime_shutdown(request: Request):
    """Request an authenticated application-level shutdown from the owning desktop app."""
    configured_token = os.environ.get("NEKO_RUNTIME_SHUTDOWN_TOKEN", "").strip()
    if not configured_token:
        return JSONResponse(
            {"success": False, "error": "runtime shutdown is not enabled"},
            status_code=503,
        )

    provided_token = request.headers.get("x-neko-runtime-shutdown-token", "").strip()
    if not provided_token or not secrets.compare_digest(
        configured_token, provided_token
    ):
        return JSONResponse(
            {"success": False, "error": "invalid runtime shutdown token"},
            status_code=403,
        )

    from config import INSTANCE_ID

    provided_instance = request.headers.get("x-neko-instance-id", "").strip()
    if provided_instance and not secrets.compare_digest(
        str(INSTANCE_ID), provided_instance
    ):
        return JSONResponse(
            {"success": False, "error": "runtime instance mismatch"},
            status_code=409,
        )

    if not _runtime_shutdown_has_target():
        return JSONResponse(
            {"success": False, "error": "runtime shutdown target is unavailable"},
            status_code=503,
        )

    shutdown = runtime.request_application_shutdown_async
    if not callable(shutdown):
        return JSONResponse(
            {"success": False, "error": "runtime shutdown bridge is unavailable"},
            status_code=503,
        )

    asyncio.create_task(shutdown(reason="desktop_owner_exit"))
    return JSONResponse(
        {
            "success": True,
            "message": "runtime shutdown accepted",
            "instance_id": str(INSTANCE_ID),
        },
        status_code=202,
    )


def _knowledge_body(request: Request, knowledge_path: str) -> tuple[Response | None, object]:
    """(refusal, streamed body) for a knowledge call, under its size cap.

    Like the other two hops, the body is passed through as it arrives and
    never held whole in Main; going over the cap stops the transfer.
    """
    from utils.http.knowledge_proxy import body_limit, capped_body, declared_size_problem

    limit = body_limit(knowledge_path, request.method)
    problem = declared_size_problem(request.headers.get("content-length"), limit)
    if problem is not None:
        return JSONResponse(status_code=problem[1], content={"ok": False, "reason": problem[0]}), b""
    if limit == 0:
        # Reads carry no body: send none, rather than an empty chunked one.
        return None, b""
    return None, capped_body(request, limit)


def _payload_too_large() -> JSONResponse:
    return JSONResponse(status_code=413, content={"ok": False, "reason": "payload_too_large"})


@app.api_route(
    "/market/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
)
@app.api_route("/market", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
async def proxy_user_plugin_market_bridge(request: Request, path: str = ""):
    """Proxy plugin-manager Market bridge calls to the user plugin server.

    Vite dev proxies /market to USER_PLUGIN_SERVER_PORT. The packaged UI is
    served by the main server, so it needs the same same-origin bridge here.
    """

    # Model bytes go directly between backend services. Only exact command
    # paths may use this buffering proxy: checking a package prefix alone would
    # miss dot segments normalized by the outgoing HTTP client.
    try:
        decoded = unquote(path, errors="strict")
    except (ValueError, UnicodeError):
        return JSONResponse(status_code=403, content={"detail": "local service endpoint"})
    if path and ("\\" in decoded or any(part in {"", ".", ".."} for part in decoded.split("/"))):
        return JSONResponse(status_code=403, content={"detail": "local service endpoint"})
    if decoded == "models" or decoded.startswith("models/"):
        from services.model_workshop.market import REQUEST as model_request
        parts = path.split("/")
        if not (path == decoded and len(parts) in {3, 4} and parts[1] == "launch"
                and model_request.fullmatch(parts[2])
                and (len(parts) == 3 or parts[3] in {"select", "cancel"})):
            return JSONResponse(status_code=403, content={"detail": "local service endpoint"})

    target = f"{_resolve_user_plugin_base()}/market"
    if path:
        target = f"{target}/{path}"
    if request.url.query:
        target = f"{target}?{request.url.query}"

    hop_by_hop = {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
    # Request-side filter additionally drops Accept-Encoding so the upstream
    # is asked for an *uncompressed* response. We can't safely forward the
    # client's Accept-Encoding because httpx auto-decompresses on
    # ``upstream.content`` access — which would leave the response body
    # decompressed but the upstream's ``Content-Encoding: gzip`` header
    # intact, and the browser would double-decompress
    # (ERR_CONTENT_DECODING_FAILED). See bugfix.md §1.1 / §2.1.
    #
    # CC-1 LOCK (PR #1480 review-fix Phase 3): do **NOT** add ``authorization``
    # to ``hop_by_hop_request``. The /market/oauth/* endpoints will (post
    # 2.3.1 / 2.3.2) accept the bridge token via ``Authorization: Bearer``,
    # and that header MUST survive this proxy. Stripping it would silently
    # break Market login.
    hop_by_hop_request = hop_by_hop | {"accept-encoding"}
    headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in hop_by_hop_request
    }
    # Browser cookies are signed for the public host, not this private HTTP
    # hop. Replace any caller-supplied proof after the main entry guard passed;
    # retain Market's independent Authorization credential unchanged.
    from utils.instance_access import (
        INTERNAL_SERVICE_HEADER,
        instance_key,
        internal_service_proof,
        market_internal_proof,
        remote_instance_identity,
        request_public_origin,
        verify_admitted_internal_service_key,
    )
    from utils.deployment import has_forwarding_metadata
    from filelock import Timeout as FileLockTimeout

    for internal_header in ("x-neko-market-internal", "x-neko-market-public-origin", INTERNAL_SERVICE_HEADER):
        for hdr_key in [k for k in headers if k.lower() == internal_header]:
            headers.pop(hdr_key, None)
    # Knowledge calls (manager page -> plugin server's /market/knowledge) are
    # streamed through under their size cap instead; see below.
    knowledge_path = path == "knowledge" or path.startswith("knowledge/")
    theater_path = path.startswith("theater/")
    # Connected model commands are streamed under their own small cap. The
    # local-only package reader refuses remote Market origins independently.
    model_path = path.startswith("models/")
    body = b"" if knowledge_path or theater_path or model_path else await request.body()
    scope_identity = request.scope.get("neko.instance_identity")
    if scope_identity:
        # This is a new authenticated service-to-service hop. The plugin's
        # proxy middleware must observe its real loopback caller, not rewrite
        # it using browser-supplied metadata from the preceding public hop.
        headers = {name: value for name, value in headers.items()
                   if not has_forwarding_metadata({name: value})}
        try:
            signing_key = await asyncio.to_thread(instance_key)
        except (OSError, ValueError, FileLockTimeout):
            return JSONResponse(status_code=503, content={"detail": "instance_access_unavailable"})
        if scope_identity == "internal" and "neko.internal_service_key_digest" in request.scope:
            if not verify_admitted_internal_service_key(request.scope, signing_key):
                return JSONResponse(status_code=401, content={"detail": "instance_authorization_required"})
            upstream_url = httpx.URL(target)
            upstream_raw_path = upstream_url.raw_path.split(b"?", 1)[0].decode("latin-1")
            upstream_port = upstream_url.port or (443 if upstream_url.scheme == "https" else 80)
            headers[INTERNAL_SERVICE_HEADER] = internal_service_proof(
                signing_key,
                request.method,
                upstream_raw_path,
                port=upstream_port,
            )
        elif remote_instance_identity(request, key=signing_key) == scope_identity:
            public_origin = request_public_origin(request)
            headers["x-neko-market-public-origin"] = public_origin
            headers["x-neko-market-internal"] = market_internal_proof(
                signing_key, request.method, "/market" + ("/" + path if path else ""), public_origin)
        else:
            return JSONResponse(status_code=401, content={"detail": "instance_authorization_required"})

    if knowledge_path:
        refused, body = _knowledge_body(request, path[len("knowledge"):].lstrip("/"))
        if refused is not None:
            return refused
    elif (theater_path or model_path) and request.method == "POST":
        from utils.http.knowledge_proxy import capped_body, declared_size_problem
        limit = 8 * 1024 * 1024 if theater_path and path.endswith("/import") else 4096
        problem = declared_size_problem(request.headers.get("content-length"), limit)
        if problem is not None:
            return _payload_too_large()
        body = capped_body(request, limit)
    from utils.http.knowledge_proxy import BodyTooLarge, is_body_too_large

    try:
        # Publication owns a 240-second download/validation/upload deadline.
        # This exact hop must wait for that result; other Market calls retain
        # their existing short request budget.
        market_timeout = 245.0 if request.method == "POST" and path == "knowledge/publish" else 30.0
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(market_timeout, connect=3.0), proxy=None, trust_env=False
        ) as client:
            upstream = await client.request(
                request.method,
                target,
                content=body,
                headers=headers,
            )
    except BodyTooLarge:
        return _payload_too_large()
    except httpx.HTTPError as exc:
        if is_body_too_large(exc):
            return _payload_too_large()
        logger.warning("Market bridge proxy failed: target=%s error=%s", target, exc)
        return JSONResponse(
            status_code=502,
            content={"detail": "Market bridge unavailable", "error": str(exc)},
        )

    # Response-side filter additionally drops Content-Encoding so the body
    # bytes (already decompressed by httpx when we read ``upstream.content``)
    # and the response headers stay consistent. ``Content-Length`` is also
    # dropped because httpx may have changed the byte count during
    # decompression; FastAPI / Starlette will recompute it from the body.
    hop_by_hop_response = hop_by_hop | {"content-encoding", "content-length"}
    response_headers = {
        key: value
        for key, value in upstream.headers.items()
        if key.lower() not in hop_by_hop_response
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
        media_type=upstream.headers.get("content-type"),
    )


# Mount all routes.
app.include_router(config_router)
app.include_router(emote_template_router)
app.include_router(proactive_router)
app.include_router(proactive_feedback_router)
app.include_router(characters_router)
app.include_router(live2d_router)
app.include_router(vrm_router)
app.include_router(mmd_router)
# The independent package importer uses its own pre-body guard in the facade;
# it must precede the page fallback and never register through the Steam router.
app.include_router(model_market_router)
app.include_router(pngtuber_router)
app.include_router(jukebox_router)
app.include_router(workshop_router)
app.include_router(memory_router)
app.include_router(public_knowledge_router)
# Canonical chat operations retain their own local authorization, including memory saves.
app.include_router(chat_sync_router)
app.router.add_event_handler("shutdown", close_chat_sync_runtime)
app.include_router(cloudsave_router)
app.include_router(storage_location_router)
app.include_router(plugin_card_router)
app.include_router(plugin_media_router)
app.include_router(agent_media_router)
# Note: pages_router includes the /{lanlan_name} fallback and must mount last.
app.include_router(websocket_router)
app.include_router(agent_router)
app.include_router(avatar_drop_router)
app.include_router(avatar_tool_router)
app.include_router(system_router)
# Theme Studio is a first-class app feature (was a plugin with its own port).
app.include_router(theme_studio_router)
app.include_router(tool_router)
app.include_router(music_router)
app.include_router(galgame_router)
app.include_router(widget_mode_router)
app.include_router(icebreaker_router)
app.include_router(game_router)
app.include_router(watch_together_router)
app.include_router(drawing_guess_router)
app.include_router(card_assist_router)
app.include_router(capture_router)
app.include_router(numeric_theater_router)
from main_routers.theater_market_router import router as theater_market_router
app.include_router(theater_market_router)
# Neko visits: /api/visit (including /api/visit/transport/ws); initiation is gated by NEKO_VISIT_ENABLED, data management is not.
app.include_router(visit_router)
app.include_router(card_drop_router)  # Must precede the pages fallback router.
app.include_router(community_oauth_router)
app.include_router(community_oauth_callback_router)  # Exact /oauth/callback before pages.
# VMC Protocol OSC sender: REST control plane plus an isolated per-frame
# WebSocket data plane at /api/vmc/ws (kept off the chat/session channel).
app.include_router(vmc_router)
app.include_router(voice_identity_router)
app.include_router(audio_message_router)
app.include_router(
    cookies_login_router
)  # Cookie-login routes go last to avoid conflicts with other API routes.
app.include_router(
    debug_router
)  # Diagnostic observation: /api/debug/health (lightweight, nonintrusive; see debug_router.py header).
app.include_router(pages_router)  # Mount fallback routes last.
