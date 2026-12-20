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

"""Main FastAPI server package with compatibility re-exports.

The import path ``app.main_server`` and all legacy top-level names remain
available while implementation domains live in sibling modules. Import
statements below intentionally follow the former file order so app setup,
router inclusion, middleware installation, and lifecycle hook registration
retain their startup side-effect sequence.
"""

import sys
import os

# Make the repo root importable when this package is run with
# ``python -m app.main_server``. Under launcher.py the path is already set up;
# the insert below is then a no-op.
_repo_root = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
if sys.path[0:1] != [_repo_root]:
    sys.path.insert(0, _repo_root)

# Takes the tool registration credential out of the environment before this
# process starts any child process.
from utils import tool_registration_credential as _tool_registration_credential  # noqa: F401,E402

# Wire DI bindings (config._runtime resolvers ← utils.language_utils /
# utils.tokenize). Under launcher this is also done by app/__init__.py's
# side effect when ``from app import main_server`` runs. The explicit call is
# retained for frozen/package entry points and is idempotent.
from app.runtime_bindings import install_runtime_bindings as _install_runtime_bindings

_install_runtime_bindings()

# Windows multiprocessing: prevent duplicate module-level initialization in subprocesses.
from multiprocessing import freeze_support
import multiprocessing
from utils.port_utils import set_port_probe_reuse

freeze_support()

# Set multiprocessing start methods for consistent cross-process sharing.
# Use fork on Linux/macOS and default spawn on Windows.
if sys.platform != "win32":
    try:
        multiprocessing.set_start_method("fork", force=False)
    except RuntimeError:
        # Ignore already-configured start methods.
        pass

# Determine whether initialization is needed, avoiding repeated Windows spawned-child initialization.
# Mark the environment on first import; inherited child markers skip initialization.
_INIT_MARKER = "_NEKO_MAIN_SERVER_INITIALIZED"
_IS_MAIN_PROCESS = _INIT_MARKER not in os.environ

if _IS_MAIN_PROCESS:
    # Set immediately so every subsequently spawned child inherits it.
    os.environ[_INIT_MARKER] = "1"


# Get application root consistently with config_manager.
def _get_app_root():
    if getattr(sys, "frozen", False):
        if hasattr(sys, "_MEIPASS"):
            return sys._MEIPASS
        else:
            return os.path.dirname(sys.executable)
    else:
        # Source mode: this file lives at <repo>/app/main_server/__init__.py,
        # so the app root is three dirname() calls up.
        return os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )


# Adjust DLL search paths only on Windows.
if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
    os.add_dll_directory(_get_app_root())

import mimetypes  # noqa

mimetypes.add_type("application/javascript", ".js")
import asyncio  # noqa
import importlib  # noqa
import inspect  # noqa
import logging  # noqa
import atexit  # noqa
import httpx2 as httpx  # noqa
import time  # noqa
import signal  # noqa
from datetime import datetime, timezone  # noqa
from config import (
    EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES,
    MAIN_SERVER_PORT,
    USER_NOTIFICATION_ERROR_MAX_CHARS,
    USER_PLUGIN_BASE,
)  # noqa
from utils.cloudsave_autocloud import get_cloudsave_manager  # noqa
from utils.cloudsave_runtime import (
    CloudsaveDeadlineExceeded,
    MaintenanceModeError,
    ROOT_MODE_NORMAL,
    bootstrap_local_cloudsave_environment,
    is_cloudsave_disabled,
    is_write_fence_active,
    maintenance_error_payload,
    set_root_mode,
    should_write_root_mode_normal_after_startup,
)
from utils.config_manager import get_config_manager, get_reserved  # noqa
from utils.root_state_lock import root_state_transaction
from utils.storage_location_bootstrap import (
    STORAGE_STARTUP_BLOCKING_REASONS,
    get_storage_startup_blocking_reason,
)

# Initialize logging early to persist import-time errors too.
from utils.logger_config import install_httpx_filter, setup_logging  # noqa: E402
from utils.ssl_env_diagnostics import probe_ssl_environment, write_ssl_diagnostic  # noqa: E402
from utils.asyncio_executor import configure_default_executor  # noqa: E402
from utils.asgi_body_limit import InboundBodySizeLimitMiddleware  # noqa: E402
from utils.http.knowledge_proxy import PACK_BODY_MAX_BYTES  # noqa: E402
from utils.avatar_tool_store import AVATAR_TOOL_MAX_MULTIPART_BODY_BYTES  # noqa: E402
from utils.user_sticker_store import USER_STICKER_MAX_MULTIPART_BODY_BYTES  # noqa: E402
from utils.host_origin_guard import HostOriginGuardMiddleware  # noqa: E402

_heartbeat_tasks: set[asyncio.Task] = set()

_main_log_level = getattr(
    logging, (os.environ.get("NEKO_LOG_LEVEL") or "INFO").upper(), logging.INFO
)
logger, log_config = setup_logging(
    service_name="Main", log_level=_main_log_level, silent=not _IS_MAIN_PROCESS
)
# Here rather than in __main__: the launcher imports this package and runs the
# app directly, so only module import is shared by every startup path.
install_httpx_filter()
importlib.import_module(f"{__package__}._shared").runtime.logger = logger
importlib.import_module(
    f"{__package__}._shared"
).runtime.is_main_process = _IS_MAIN_PROCESS


def _resolve_user_plugin_base() -> str:
    """Delegates to config so this cannot drift from the process that mints
    plugin media URLs, or from the router that proxies them to the browser."""
    from config.network import resolve_user_plugin_base

    # Judge the raw value directly. Inferring "it was rejected" from the
    # resolved origin is wrong: USER_PLUGIN_BASE is itself derived from the
    # same variable, so a VALID port makes the two match and the warning fires
    # on correct input.
    raw_port = os.getenv("NEKO_USER_PLUGIN_SERVER_PORT", "").strip()
    if raw_port:
        try:
            port = int(raw_port)
        except ValueError:
            port = 0
        if not 0 < port <= 65535:
            logger.warning(
                "Invalid NEKO_USER_PLUGIN_SERVER_PORT value {!r}; using configured plugin base",
                raw_port,
            )
    return resolve_user_plugin_base()


if _IS_MAIN_PROCESS:
    _ssl_precheck = probe_ssl_environment()
    if not _ssl_precheck.get("ok", True):
        diag_dir = os.path.join(log_config.get_log_directory_path(), "diagnostics")
        diag_path = write_ssl_diagnostic(
            event="main_server_ssl_precheck_failed",
            output_dir=diag_dir,
            extra=_ssl_precheck,
        )
        logger.warning(
            "SSL environment precheck failed: %s%s",
            _ssl_precheck.get("error_message"),
            f" | diagnostic: {diag_path}" if diag_path else "",
        )

try:
    from fastapi import FastAPI, Request  # noqa
    from fastapi.responses import JSONResponse, Response  # noqa
    from fastapi.staticfiles import StaticFiles  # noqa
    from main_logic import core as core, cross_server as cross_server  # noqa
    from main_logic.agent_event_bus import (
        MainServerAgentBridge,
        notify_turn_check_ack,
        set_main_bridge,
    )  # noqa
    from fastapi.templating import Jinja2Templates  # noqa
    from dataclasses import dataclass  # noqa
    from typing import Any, Optional  # noqa
except Exception as e:
    logger.exception(f"[Main] Module import failed during startup: {e}")
    raise

# Import Workshop utilities.
from utils.workshop_utils import (  # noqa
    get_workshop_root,
    get_workshop_path,
)

# Import Workshop-router functions.
from main_routers.workshop_router import (
    get_subscribed_workshop_items,
    sync_workshop_character_cards,
    warmup_ugc_cache,
)  # noqa
from main_routers.local_access import is_direct_loopback_request  # noqa

from main_logic.role_runtime.settings import enabled as role_runtime_enabled  # noqa

# Resolve templates through _get_app_root.
template_dir = _get_app_root()
templates = Jinja2Templates(directory=template_dir)
templates.env.globals["role_runtime_enabled"] = role_runtime_enabled
templates.env.globals["theme_packages_available"] = is_direct_loopback_request


def initialize_steamworks(*, quiet: bool = False):
    # quiet=True enables silent background retries; without Steam, e.g. remote deployment,
    # frontend polling retries every few seconds and ERROR/print would flood indefinitely. Quiet
    # mode lowers progress/failure logs to DEBUG while preserving visible initial-startup attempts.
    def _trace(msg: str) -> None:
        if quiet:
            if "logger" in globals():
                logger.debug(msg)
        else:
            print(msg)

    try:
        # Explicitly read steam_appid.txt for the app ID.
        app_id = None
        app_id_file = os.path.join(_get_app_root(), "steam_appid.txt")
        if os.path.exists(app_id_file):
            with open(app_id_file, "r", encoding="utf-8") as f:
                app_id = f.read().strip()
            _trace(f"从steam_appid.txt读取到应用ID: {app_id}")

        # Create/initialize Steamworks.
        from steamworks import STEAMWORKS

        steamworks = STEAMWORKS()
        # Show detailed Steamworks initialization logs.
        _trace("正在初始化Steamworks...")
        # In merged mode the launcher's cloud import may have given up on a call
        # that is about to succeed. Only the startup attempt (off the loop) waits
        # for it; quiet lazy retries can run on the event loop.
        steamworks.initialize(wait_for_pending=not quiet)
        steamworks.UserStats.RequestCurrentStats()
        # Retrieve app ID again after initialization to confirm.
        actual_app_id = steamworks.app_id
        _trace(f"Steamworks初始化完成，实际使用的应用ID: {actual_app_id}")

        # Log success if the global logger is initialized.
        if "logger" in globals():
            logger.info(f"Steamworks初始化成功，应用ID: {actual_app_id}")
            logger.info(f"Steam客户端运行状态: {steamworks.IsSteamRunning()}")
            try:
                logger.info(f"Steam覆盖层启用状态: {steamworks.IsOverlayEnabled()}")
            except Exception as overlay_error:
                logger.info("Steam覆盖层状态不可用，跳过覆盖层诊断: %s", overlay_error)

        return steamworks
    except Exception as e:
        # Log errors through initialized global logger, otherwise print.
        error_msg = f"初始化Steamworks失败: {e}"
        if quiet:
            if "logger" in globals():
                logger.debug(error_msg)
        elif "logger" in globals():
            logger.error(error_msg)
        else:
            print(error_msg)
        return None


def ensure_steamworks_initialized():
    """Retry Steamworks initialization after Steam is opened post-startup."""
    global steamworks
    from utils.steam_state import (
        get_steamworks_generation,
        publish_if_generation_unchanged,
    )

    if steamworks is not None:
        return steamworks

    generation = get_steamworks_generation()
    logger.debug("尝试重新初始化 Steamworks...")
    handle = initialize_steamworks(quiet=True)

    def _publish() -> None:
        global steamworks
        steamworks = handle

    # A shutdown/reset during init bumps the generation. Dropping the result
    # then keeps it out of this module global; otherwise the next retry would
    # return it from the check above and ensure_steamworks() would install it.
    # ensure_steamworks() applies the same guard to the shared cache.
    if not publish_if_generation_unchanged(generation, _publish):
        return None
    if handle is not None:
        get_default_steam_info()
    return handle


def get_default_steam_info():
    global steamworks
    # Check Steamworks initialization.
    if steamworks is None:
        print("Steamworks not initialized. Skipping Steam functionality.")
        if "logger" in globals():
            logger.info("Steamworks not initialized. Skipping Steam functionality.")
        return

    try:
        my_steam64 = steamworks.Users.GetSteamID()
        my_steam_level = steamworks.Users.GetPlayerSteamLevel()
        subscribed_apps = steamworks.Workshop.GetNumSubscribedItems()
        print(f"Subscribed apps: {subscribed_apps}")

        print(f"Logged on as {my_steam64}, level: {my_steam_level}")
        print("Is subscribed to current app?", steamworks.Apps.IsSubscribed())
    except Exception as e:
        print(f"Error accessing Steamworks API: {e}")
        if "logger" in globals():
            logger.error(f"Error accessing Steamworks API: {e}")


# Delay Steamworks initialization until @app.on_event("startup"),
# avoiding DLL loading during module imports.
steamworks = None
_server_loop: asyncio.AbstractEventLoop | None = None
# Default-on stall watchdog for _server_loop (shared with memory/agent in merged mode).
_loop_stall_watchdog = None

_config_manager = get_config_manager()
_cloudsave_manager = get_cloudsave_manager(_config_manager)
importlib.import_module(
    f"{__package__}._shared"
).runtime.config_manager = _config_manager


def _cloudsave_action_supports_deadline(action) -> bool:
    try:
        signature = inspect.signature(action)
    except (TypeError, ValueError):
        return False
    if "deadline_monotonic" in signature.parameters:
        return True
    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )


def _cloudsave_action_supports_steamworks(action) -> bool:
    try:
        signature = inspect.signature(action)
    except (TypeError, ValueError):
        return False
    if "steamworks" in signature.parameters:
        return True
    return any(
        parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in signature.parameters.values()
    )


async def _run_cloudsave_manager_action(
    action_name: str,
    *,
    reason: str,
    budget_seconds: float | None = None,
    steamworks=None,
    **action_kwargs,
):
    action = getattr(_cloudsave_manager, action_name)
    kwargs = {"reason": reason, **action_kwargs}
    if (
        budget_seconds is not None
        and budget_seconds > 0
        and _cloudsave_action_supports_deadline(action)
    ):
        kwargs["deadline_monotonic"] = time.monotonic() + float(budget_seconds)
    if steamworks is not None and _cloudsave_action_supports_steamworks(action):
        kwargs["steamworks"] = steamworks
    return await asyncio.to_thread(action, **kwargs)


async def _request_memory_server_shutdown() -> None:
    """Request memory_server shutdown after main_server has finished its own cleanup."""
    try:
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client

        shutdown_url = f"http://127.0.0.1:{MEMORY_SERVER_PORT}/shutdown"
        client = get_internal_http_client()
        response = await client.post(shutdown_url, timeout=1.0)
        if response.status_code == 200:
            logger.info("已向memory_server发送关闭信号")
        else:
            logger.warning(
                f"向memory_server发送关闭信号失败，状态码: {response.status_code}"
            )
    except Exception as e:
        logger.warning(f"向memory_server发送关闭信号时出错: {e}")


class MemoryServerStartupBlocked(RuntimeError):
    def __init__(self, payload: dict):
        self.payload = dict(payload)
        self.blocking_reason = str(self.payload.get("blocking_reason") or "").strip()
        super().__init__(f"memory_server startup still blocked: {self.payload!r}")


async def _request_memory_server_continue_startup(reason: str = "") -> None:
    """Release memory_server from limited mode after the storage barrier is accepted."""
    try:
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client

        client = get_internal_http_client()
        response = await client.post(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/storage/startup/continue",
            json={"reason": reason},
            timeout=60.0,
        )
        if response.status_code == 409:
            try:
                payload = response.json()
            except Exception:
                payload = {"ok": False, "blocking_reason": "", "error": response.text}
            if (
                isinstance(payload, dict)
                and payload.get("ok") is False
                and payload.get("blocking_reason")
            ):
                raise MemoryServerStartupBlocked(payload)
            response.raise_for_status()

        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RuntimeError(
                f"memory_server continue-startup returned unexpected payload: {payload!r}"
            )
    except MemoryServerStartupBlocked:
        raise
    except Exception as e:
        raise RuntimeError(
            f"failed to release memory_server limited-mode startup: {e}"
        ) from e


async def _request_memory_server_block_startup(reason: str = "") -> None:
    """Return memory_server to limited mode when main_server cannot finish startup."""
    try:
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client

        client = get_internal_http_client()
        response = await client.post(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/storage/startup/block",
            json={"reason": reason},
            timeout=10.0,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RuntimeError(
                f"memory_server block-startup returned unexpected payload: {payload!r}"
            )
    except Exception as e:
        raise RuntimeError(
            f"failed to restore memory_server limited-mode startup: {e}"
        ) from e


agent_event_bridge: MainServerAgentBridge | None = None

from .character_runtime import (  # noqa: F401
    RoleState,
    _SyncMessageQueue,
    _broadcast_to_all_connected,
    _cleanup_character_dicts,
    _ensure_character_slots,
    _get_session_manager,
    _handle_agent_event,
    _init_character_resources,
    _is_websocket_connected,
    _iter_session_managers,
    _iter_sync_connector_tasks,
    _refresh_character_globals,
    _reset_sync_connector_shutdown_events,
    _select_fallback_session_manager,
    _signal_sync_connectors_shutdown,
    _stop_character_thread,
    catgirl_names,
    cleanup,
    her_name,
    init_one_catgirl,
    initialize_character_data,
    join_sync_connector_tasks,
    join_sync_connector_threads,
    lanlan_basic_config,
    lanlan_prompt,
    master_basic_config,
    master_name,
    name_mapping,
    recent_log,
    remove_one_catgirl,
    role_state,
    setting_store,
    switch_current_catgirl_fast,
    time_store,
)

try:
    from .character_runtime import register_topic_session_manager_getter  # noqa: F401
except ImportError:
    pass

lock = asyncio.Lock()

# --- FastAPI App Setup ---
app = FastAPI()
importlib.import_module(f"{__package__}._shared").runtime.app = app
importlib.import_module(f"{__package__}._shared").runtime.get_app_root = _get_app_root
importlib.import_module(
    f"{__package__}._shared"
).runtime.resolve_user_plugin_base = _resolve_user_plugin_base

_main_runtime_limited_mode_enabled = False
_main_runtime_limited_mode_reason = ""
_MAIN_LIMITED_MODE_ALLOWED_EXACT_PATHS = {
    "/",
    "/api/card-drop/active-character",
    "/health",
    "/favicon.ico",
    "/api/beacon/shutdown",
    "/api/runtime/shutdown",
    "/api/config/steam_language",
    "/api/system/status",
}
_MAIN_LIMITED_MODE_ALLOWED_PAGE_PATHS = {
    "/l2d",
    "/model_manager",
    "/live2d_parameter_editor",
    "/soccer_demo",
    "/badminton_demo",
    "/drawing_guess_demo",
    "/air_basketball",
    "/live2d_emotion_manager",
    "/vrm_emotion_manager",
    "/mmd_emotion_manager",
    "/voice_clone",
    "/api_key",
    "/voice_identity",
    "/chara_manager",
    "/character_card_manager",
    "/visit_persona",
    "/cloudsave_manager",
    "/memory_browser",
    "/cookies_login",
    "/chat",
    "/social_hub",
    "/web_chat_compact",
    "/subtitle",
    "/agenthud",
    "/card_maker",
    "/jukebox",
    "/jukebox/manager",
    "/toast",
}
_MAIN_LIMITED_MODE_ALLOWED_PREFIXES = (
    "/static/",
    "/api/storage/location/",
    # Diagnostic observability: limited-mode startup blocking itself needs investigation,
    # making /api/debug/health's ring/watchdog persistence especially necessary here.
    "/api/debug/",
)


def _enable_main_storage_limited_mode(reason: str) -> None:
    global _main_runtime_limited_mode_enabled, _main_runtime_limited_mode_reason
    _main_runtime_limited_mode_enabled = True
    _main_runtime_limited_mode_reason = (
        str(reason or "runtime_initializing").strip() or "runtime_initializing"
    )


def _disable_main_storage_limited_mode() -> None:
    global _main_runtime_limited_mode_enabled, _main_runtime_limited_mode_reason
    _main_runtime_limited_mode_enabled = False
    _main_runtime_limited_mode_reason = ""


def _is_main_limited_mode_allowed_path(path: str, method: str) -> bool:
    if path in _MAIN_LIMITED_MODE_ALLOWED_EXACT_PATHS:
        return True
    if path in _MAIN_LIMITED_MODE_ALLOWED_PAGE_PATHS and method in {"GET", "HEAD"}:
        return True
    return any(
        path == prefix.rstrip("/") or path.startswith(prefix)
        for prefix in _MAIN_LIMITED_MODE_ALLOWED_PREFIXES
    )


# Register the importer before the startup middleware: Starlette wraps earlier
# registrations with later ones. Storage selection must reject the request
# before the importer acquires a writer, recovers transactions or reads a body.
# The existing Host/instance/global-body guards below remain outside both.
from main_routers.model_market_router import ModelImportBodyGuard
app.add_middleware(ModelImportBodyGuard, config_getter=lambda: _config_manager)


@app.middleware("http")
async def main_storage_limited_mode_guard(request: Request, call_next):
    if _runtime_startup_init_completed or not _main_runtime_limited_mode_enabled:
        return await call_next(request)

    if _is_main_limited_mode_allowed_path(request.url.path, request.method):
        # A failed release still needs recovery even if root_state was repaired.
        # Keep confirmation and /exit available without treating ordinary
        # runtime initialization as a storage barrier.
        storage_reason = _main_runtime_limited_mode_reason
        if storage_reason == "runtime_initialization_failed":
            storage_reason = "recovery_required"
        request.state.storage_recovery_pending = storage_reason == "recovery_required"
        request.state.storage_startup_blocked = storage_reason in STORAGE_STARTUP_BLOCKING_REASONS
        return await call_next(request)

    blocking_reason = _main_runtime_limited_mode_reason or "runtime_initializing"
    logger.info(
        "[Main] limited-mode blocks request path=%r reason=%s",
        request.url.path,
        blocking_reason,
    )
    return JSONResponse(
        status_code=409,
        content={
            "ok": False,
            "error_code": "storage_startup_blocked",
            "blocking_reason": blocking_reason,
            "limited_mode": True,
            "error": "Main server 正处于存储受限启动状态，请等待存储位置选择、迁移或恢复完成。",
        },
    )


def _avatar_tool_multipart_preflight(scope):
    from main_routers.system_router._shared import (
        _is_loopback_request,
        _validate_local_mutation_request,
    )

    request = Request(scope)
    if not _is_loopback_request(request):
        return JSONResponse(
            status_code=403,
            content={"detail": "Forbidden: local access only"},
        )
    return _validate_local_mutation_request(request)


# Work in the guard runs off-loop; Monitor only consumes read-only metadata.
from app.model_workshop_static import ModelWorkshopRequestGate
app.add_middleware(ModelWorkshopRequestGate, config_getter=lambda: _config_manager)


def _sticker_multipart_preflight(scope):
    rejected = _avatar_tool_multipart_preflight(scope)
    if rejected is not None:
        return rejected
    content_types = [
        value.strip().lower()
        for key, value in (scope.get("headers") or ())
        if key.lower() == b"content-type"
    ]
    if len(content_types) != 1 or not content_types[0].startswith(b"multipart/form-data"):
        return JSONResponse(
            status_code=415,
            content={"detail": "Unsupported Media Type: expected multipart/form-data"},
        )
    return None


def _emote_template_multipart_preflight(scope):
    if scope.get("path", "").rstrip("/") == "/api/emote-maker/export/file":
        from main_routers.emote_template_router import _reject_unscoped_export

        return _reject_unscoped_export(Request(scope))
    return None

# Global nonmultipart requests retain 16 MiB Content-Length guards. Custom-prop
# POST/PUT also check local access, CSRF/origin, and aggregate size before FastAPI
# multipart parsing; receive-byte counting covers missing/untrusted Content-Length.
# External memory import preview/commit upload the archive as base64 inside JSON: those two
# exact paths get the archive cap's base64 size (4/3) plus 1 MiB of JSON headroom.
# Both guards share the raw knowledge ZIP limits; every other route stays at 16 MiB.
from main_routers.emote_template_router import MAX_MULTIPART_BODY_BYTES as EMOTE_MAX_MULTIPART_BODY_BYTES
from main_routers.workshop_router.preview_cards import (  # noqa: E402
    WORKSHOP_PREVIEW_MAX_MULTIPART_BODY_BYTES,
)
from utils.screenshot_store import MAX_REQUEST_BODY_BYTES as SCREENSHOT_MAX_REQUEST_BODY_BYTES

_non_multipart_body_limits = {
    "/api/public-knowledge/packs/import": PACK_BODY_MAX_BYTES,
    "/market/knowledge/packs/import": PACK_BODY_MAX_BYTES,
    "/api/memory/external_import/preview": EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES,
    "/api/memory/external_import/commit": EXTERNAL_IMPORT_MAX_REQUEST_BODY_BYTES,
    "/api/screenshot/save": SCREENSHOT_MAX_REQUEST_BODY_BYTES,
}
app.add_middleware(
    InboundBodySizeLimitMiddleware,
    json_path_limits=_non_multipart_body_limits,
    multipart_path_prefix="/api/avatar-tools",
    multipart_methods=("POST", "PUT"),
    max_multipart_body_bytes=AVATAR_TOOL_MAX_MULTIPART_BODY_BYTES,
    multipart_preflight=_avatar_tool_multipart_preflight,
    multipart_path_limits={
        "/api/steam/workshop/upload-preview-image": WORKSHOP_PREVIEW_MAX_MULTIPART_BODY_BYTES,
    },
)
app.add_middleware(
    InboundBodySizeLimitMiddleware,
    json_path_limits=_non_multipart_body_limits,
    multipart_path_prefix="/api/emote-maker",
    multipart_methods=("POST",),
    max_multipart_body_bytes=EMOTE_MAX_MULTIPART_BODY_BYTES,
    multipart_preflight=_emote_template_multipart_preflight,
)
app.add_middleware(
    InboundBodySizeLimitMiddleware,
    json_path_limits=_non_multipart_body_limits,
    multipart_path_prefix="/api/stickers",
    multipart_methods=("POST",),
    max_multipart_body_bytes=USER_STICKER_MAX_MULTIPART_BODY_BYTES,
    multipart_preflight=_sticker_multipart_preflight,
)
# Registered after the body guard so it is the outermost ASGI middleware and
# rejects DNS-rebinding Host values before any HTTP or WebSocket route runs.
from utils.instance_access import InstanceAccessMiddleware
from main_routers.card_drop_router import authorize_community_handoff
app.add_middleware(InstanceAccessMiddleware, community_handoff_authorizer=authorize_community_handoff)


def _paired_caption_extension(scope):
    from main_routers.browser_viewing import paired_caption_extension

    return paired_caption_extension(scope)


app.add_middleware(HostOriginGuardMiddleware, paired_extension=_paired_caption_extension)


@app.exception_handler(MaintenanceModeError)
async def handle_maintenance_mode_error(_request, exc: MaintenanceModeError):
    return JSONResponse(status_code=409, content=maintenance_error_payload(exc))


from .web_app import (  # noqa: F401
    CustomStaticFiles,
    _active_character_cors_headers,
    _card_drop_active_character,
    _start_debug_health_watchdog,
    active_character_options,
    agent_router,
    avatar_drop_router,
    beacon_shutdown,
    capture_router,
    card_assist_router,
    card_drop_router,
    characters_router,
    cloudsave_router,
    config_router,
    cookies_login_router,
    debug_router,
    drawing_guess_router,
    galgame_router,
    game_router,
    get_card_drop_active_character,
    health,
    icebreaker_router,
    init_shared_state,
    jukebox_router,
    live2d_router,
    memory_router,
    mmd_router,
    model_market_router,
    music_router,
    pages_router,
    pngtuber_router,
    proactive_router,
    proxy_user_plugin_market_bridge,
    set_steamworks_initializer,
    set_card_drop_active_character,
    static_dir,
    storage_location_router,
    system_router,
    tool_router,
    vrm_router,
    websocket_router,
    workshop_router,
)

_preload_task: asyncio.Task = None
_game_cleanup_task: asyncio.Task = None
_facts_sync_worker_task: asyncio.Task = None
_client_registration_task: asyncio.Task = None
_workshop_claim_recovery_task: asyncio.Task | None = None
_runtime_startup_init_lock = asyncio.Lock()
_runtime_startup_init_completed = False


from .preload import _background_preload, _sync_preload_modules  # noqa: F401


async def _sync_memory_server_after_startup_import(import_result):
    """Keep memory_server aligned when main_server applies a cloud snapshot on startup."""
    if not isinstance(import_result, dict) or import_result.get("action") != "imported":
        return

    try:
        from main_routers.characters_router import notify_memory_server_reload

        reloaded = await notify_memory_server_reload(
            reason="Steam Auto-Cloud startup import",
        )
        if not reloaded:
            logger.warning(
                "Steam Auto-Cloud startup import applied, but memory_server reload did not succeed"
            )
    except Exception as e:
        logger.warning(
            f"Steam Auto-Cloud startup import could not sync memory_server: {e}"
        )


def _start_neko_servers_integration_workers() -> None:
    """Start storage-backed integration workers after the startup barrier clears."""
    global _facts_sync_worker_task, _client_registration_task

    # The forge debit callback defaults to the production cloud with no feature
    # flag, so the matching client_id must be registered unconditionally here.
    # Leaving this to facts_sync (off by default) left every proof-bearing call
    # failing 403 against a client_id the cloud had never seen.
    if _client_registration_task is None or _client_registration_task.done():
        try:
            from main_logic.client_registration import ensure_client_registered

            _client_registration_task = asyncio.create_task(
                ensure_client_registered()
            )
        except Exception as exc:
            logger.warning("[client_registration] bootstrap failed: %s", exc)

    if _facts_sync_worker_task is None or _facts_sync_worker_task.done():
        try:
            from main_logic.facts_sync import start_facts_sync_worker

            _facts_sync_worker_task = asyncio.create_task(start_facts_sync_worker())
        except Exception as exc:
            logger.warning("[facts_sync] start worker failed: %s", exc)

async def _stop_neko_servers_integration_workers() -> None:
    """Cancel storage-backed integration workers during graceful shutdown."""
    global _facts_sync_worker_task, _client_registration_task, _workshop_claim_recovery_task

    await _cancel_task_if_running(
        _workshop_claim_recovery_task,
        name="workshop admission recovery",
        timeout=1.0,
    )
    _workshop_claim_recovery_task = None

    await _cancel_task_if_running(
        _facts_sync_worker_task,
        name="facts sync worker",
        timeout=1.0,
    )
    _facts_sync_worker_task = None

    await _cancel_task_if_running(
        _client_registration_task,
        name="client registration bootstrap",
        timeout=1.0,
    )
    _client_registration_task = None


# Strong references to in-flight shutdown steps: a step outlives the await that
# observes it (caller cancellation is absorbed, a deadline only cancels it), so
# the event loop's weak task set alone could let it be collected mid-cleanup.
from utils.shutdown_steps import SHUTDOWN_STEP_TASKS as _SHUTDOWN_STEP_TASKS
# How long a step that missed its deadline gets to finish handling the cancel.
_SHUTDOWN_STEP_CANCEL_GRACE_SECONDS = 1.0
# Shared waiting budget from the first caller cancellation, including grace.
# Leave margin below the Electron signal-exit path's 10s grace window.
_SHUTDOWN_CANCELLED_BUDGET_SECONDS = 8.0
# Cloud Save upload has no step deadline; once shutdown is cancelled it gets
# its own 5s upload budget plus margin, then is cancelled like any other step.
_CLOUDSAVE_SHUTDOWN_UPLOAD_CANCELLED_BUDGET_SECONDS = 5.5


class _ShutdownCancellationBudget:
    """Bound asynchronous cleanup waits after the first caller cancellation."""

    def __init__(self) -> None:
        self.deadline: float | None = None

    def start(self) -> None:
        if self.deadline is None:
            self.deadline = time.monotonic() + _SHUTDOWN_CANCELLED_BUDGET_SECONDS

    def clamp(self, deadline: float | None) -> float | None:
        if self.deadline is None:
            return deadline
        return self.deadline if deadline is None else min(deadline, self.deadline)



async def _run_shutdown_step(
    factory,
    *,
    what: str,
    deadline_monotonic: float | None,
    pending_cancellation: asyncio.CancelledError | None = None,
    cancelled_budget_seconds: float = 0.0,
    cancellation_budget: _ShutdownCancellationBudget | None = None,
) -> asyncio.CancelledError | None:
    # Keep Main's existing budgets and import surface while sharing its
    # cancellation/retention behavior with the other shutdown hooks.
    from utils.shutdown_steps import run_shutdown_step

    return await run_shutdown_step(
        factory,
        what=what,
        deadline_monotonic=deadline_monotonic,
        pending_cancellation=pending_cancellation,
        cancelled_budget_seconds=cancelled_budget_seconds,
        cancellation_budget=cancellation_budget,
        cancel_grace_seconds=_SHUTDOWN_STEP_CANCEL_GRACE_SECONDS,
        logger=logger,
    )


async def _cancel_task_if_running(
    task: asyncio.Task | None, *, name: str, timeout: float = 1.0
) -> None:
    if task is None:
        return
    if task.done():
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(
                "%s task finished with error during startup rollback: %s",
                name,
                exc,
                exc_info=True,
            )
        return

    task.cancel()
    try:
        await asyncio.wait_for(task, timeout=timeout)
    except asyncio.CancelledError:
        logger.debug("%s task cancelled during startup rollback", name)
    except asyncio.TimeoutError:
        logger.warning(
            "%s task did not stop within %.1fs during startup rollback", name, timeout
        )
    except Exception as exc:
        logger.debug(
            "%s task cleanup failed during startup rollback: %s",
            name,
            exc,
            exc_info=True,
        )


async def _cancel_workshop_background_tasks(*, timeout: float) -> None:
    try:
        # Target the ugc submodule (not the workshop_router package facade):
        # the task handles are module globals there, and setattr on the facade
        # would not rebind them for cancel_background_tasks / route readers.
        _wr = importlib.import_module("main_routers.workshop_router.ugc")
    except Exception as exc:
        logger.debug("workshop task cleanup skipped: %s", exc, exc_info=True)
        return

    cancel_background_tasks = getattr(_wr, "cancel_background_tasks", None)
    if callable(cancel_background_tasks):
        await cancel_background_tasks(timeout=timeout)
        return

    for task_attr in ("_ugc_warmup_task", "_ugc_sync_task"):
        task = getattr(_wr, task_attr, None)
        await _cancel_task_if_running(
            task, name=f"workshop {task_attr}", timeout=timeout
        )
        if getattr(_wr, task_attr, None) is task:
            setattr(_wr, task_attr, None)


async def _cancel_workshop_background_tasks_for_startup_rollback() -> None:
    await _cancel_workshop_background_tasks(timeout=1.0)


async def _rollback_partial_main_runtime_startup() -> None:
    global steamworks, _preload_task, _game_cleanup_task, agent_event_bridge

    await _cancel_task_if_running(_preload_task, name="preload", timeout=1.0)
    _preload_task = None
    await _cancel_task_if_running(_game_cleanup_task, name="game cleanup", timeout=1.0)
    _game_cleanup_task = None
    try:
        from main_routers.visit_router.background import cancel_visit_background_tasks

        cancel_visit_background_tasks()
    except Exception as exc:
        logger.debug("Visit background rollback failed: %s", exc, exc_info=True)

    await _cancel_workshop_background_tasks_for_startup_rollback()

    if agent_event_bridge is not None:
        bridge = agent_event_bridge
        agent_event_bridge = None
        try:
            await bridge.stop()
        except Exception as exc:
            logger.debug("Agent event bridge rollback failed: %s", exc, exc_info=True)
        try:
            set_main_bridge(None)
        except Exception as exc:
            logger.debug(
                "Agent event bridge reference rollback failed: %s", exc, exc_info=True
            )

    try:
        from main_routers.shared_state import set_steamworks

        set_steamworks(None)
    except Exception as exc:
        logger.debug("Steamworks shared-state rollback failed: %s", exc, exc_info=True)
    steamworks = None

    try:
        cleanup(log=False)
        await join_sync_connector_threads(1.0)
    except Exception as exc:
        logger.debug("Sync connector rollback failed: %s", exc, exc_info=True)
    finally:
        _reset_sync_connector_shutdown_events()


async def _ensure_main_server_runtime_initialized(*, reason: str) -> bool:
    global \
        steamworks, \
        _preload_task, \
        _game_cleanup_task, \
        _workshop_claim_recovery_task, \
        agent_event_bridge, \
        _runtime_startup_init_completed

    if _runtime_startup_init_completed:
        return False

    async with _runtime_startup_init_lock:
        if _runtime_startup_init_completed:
            return False

        try:
            # Before the cloud import, so it reuses this handle instead of
            # running its own SDK init + shutdown. Off the loop: in merged mode
            # all three servers share it, and Steam may be slow right after boot.
            logger.info("正在初始化 Steamworks...")
            steamworks = await asyncio.to_thread(initialize_steamworks)

            from main_routers.shared_state import set_steamworks

            set_steamworks(steamworks)
            await asyncio.to_thread(get_default_steam_info)

            if is_cloudsave_disabled():
                logger.warning(
                    "Steam Auto-Cloud startup skipped because cloudsave is disabled for this session"
                )
                import_result = None
            else:
                bootstrap_local_cloudsave_environment(_config_manager)
                import_result = None
                try:
                    from main_logic.cloudsave_visit_retire import removed_characters_recorder

                    # Record imported-away local characters for visit retirement, reconciled at startup; omit callbacks without config directories.
                    recorder = removed_characters_recorder(_config_manager)
                    import_result = await _run_cloudsave_manager_action(
                        "import_if_needed",
                        reason="main_server_startup",
                        budget_seconds=10.0,
                        **({"steamworks": steamworks} if steamworks is not None else {}),
                        **({"on_characters_removed": recorder} if recorder is not None else {}),
                    )
                    logger.info("Steam Auto-Cloud startup import: %s", import_result)
                except CloudsaveDeadlineExceeded:
                    logger.warning(
                        "Steam Auto-Cloud startup import exceeded 10.0s budget before applying runtime changes; continuing with local runtime state"
                    )
                except Exception as e:
                    logger.warning(f"Steam Auto-Cloud startup import failed: {e}")

            await initialize_character_data()
            # One-time stable character_uid backfill for existing characters comes after cloudsave bootstrap/
            # startup imports, whose seed files must remain untouched, and after
            # initialize_character_data creates fresh-install characters.json.
            # Failures log without blocking startup.
            try:
                from main_logic.role_runtime.composition import backfill_startup_character_uids
                from utils.character_memory import character_config_mutation_lock

                async with character_config_mutation_lock:
                    await backfill_startup_character_uids(_config_manager, _iter_session_managers)
            except Exception as e:
                logger.warning("角色稳定 id 补发失败，下次启动重试: %s", e)
            await _sync_memory_server_after_startup_import(import_result)

            _preload_task = asyncio.create_task(_background_preload())
            # Start game-session timeout cleanup tasks.
            from main_routers.game_router import cleanup_expired_sessions

            if _game_cleanup_task is None or _game_cleanup_task.done():
                _game_cleanup_task = asyncio.create_task(cleanup_expired_sessions())
            # Neko visits: timed sweep and startup backfill for transcript uploads, crashed chips, digests, and summaries.
            # Schedule both with create_task without awaiting on startup.
            try:
                from main_routers.visit_router.background import start_visit_background_tasks

                start_visit_background_tasks()
            except Exception as e:
                logger.warning(f"Visit background tasks not started: {e}")
            try:
                agent_event_bridge = MainServerAgentBridge(
                    on_agent_event=_handle_agent_event
                )
                await agent_event_bridge.start()
                set_main_bridge(agent_event_bridge)
            except Exception as e:
                logger.warning(f"Agent event bridge startup failed: {e}")

            # Keep Workshop directory mounting synchronous: cheap and required before ready,
            # avoiding /workshop 404s during delayed mounting (PR #1496 review).
            # Slow UGC warmup and card network synchronization remain background work as before.
            await _init_and_mount_workshop()
            _schedule_workshop_sync(steamworks)

            try:
                from utils.token_tracker import TokenTracker, install_hooks

                install_hooks()
                TokenTracker.get_instance().start_periodic_save()
                # Distinguish processes in session_start/session_end dimensions for cross-process diagnostics.
                TokenTracker.get_instance().record_app_start(process="main_server")
                logger.info("Token usage tracker initialized")
            except Exception as e:
                logger.warning(
                    f"Token tracker initialization failed (non-critical): {e}"
                )

            logger.info(
                "Startup 初始化完成，后台正在预加载音频模块... (reason=%s)", reason
            )

            try:
                from utils.language_utils import initialize_global_language

                global_lang = initialize_global_language()
                logger.info(f"全局语言初始化完成: {global_lang}")
            except Exception as e:
                logger.warning(f"全局语言初始化失败（不影响启动）: {e}")

            if is_cloudsave_disabled():
                logger.warning("跳过 ROOT_MODE_NORMAL 写入：cloudsave 已为本次会话禁用")
                current_root_state = None
            else:
                current_root_state = _config_manager.load_root_state()

            if current_root_state is None:
                if not is_cloudsave_disabled():
                    logger.warning(
                        "跳过 ROOT_MODE_NORMAL 写入：root_state 缺失或读取失败"
                    )
            elif should_write_root_mode_normal_after_startup(current_root_state):
                # Offload for two independent reasons:
                # 1) set_root_mode synchronously persists via mkstemp/fsync/os.replace.
                # 2) It takes root_state's writer lock, also held by storage_location mutation
                #    workers. Restricted-startup storage pages can overlap this code;
                #    running on the loop would propagate worker fsync, plus up to 155 ms Windows
                #    busy backoff, onto it. Every entry acquiring this lock must either
                #    run in workers or none must.
                #
                # The preceding should_write_root_mode_normal_after_startup check ran
                # on the loop with an intervening await before persistence. While queued, storage-mutation
                # workers may commit ROOT_MODE_MAINTENANCE_READONLY for a user-requested
                # migration restart; blindly writing NORMAL would erase restricted state.
                # Recheck under the write lock to restore atomic check/write semantics previously
                # implicit in sharing one event-loop thread.
                def _mark_startup_successful() -> bool:
                    with root_state_transaction():
                        state = _config_manager.load_root_state()
                        if not isinstance(state, dict):
                            return False
                        if not should_write_root_mode_normal_after_startup(state):
                            return False
                        set_root_mode(
                            _config_manager,
                            ROOT_MODE_NORMAL,
                            current_root=str(_config_manager.app_docs_dir),
                            last_known_good_root=str(_config_manager.app_docs_dir),
                            last_successful_boot_at=datetime.now(timezone.utc)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        )
                        return True

                try:
                    if not await asyncio.to_thread(_mark_startup_successful):
                        logger.info(
                            "跳过 ROOT_MODE_NORMAL 写入：落盘前 root_state 已被改成阻断态"
                        )
                except Exception as e:
                    logger.error(
                        "写入 main_server 启动成功标记失败，启动不会标记为成功: %s", e
                    )
                    raise RuntimeError(
                        "main_server failed to persist ROOT_MODE_NORMAL state"
                    ) from e
            else:
                logger.info(
                    "跳过 ROOT_MODE_NORMAL 写入，当前仍处于阻断态: %s",
                    current_root_state.get("mode") or ROOT_MODE_NORMAL,
                )

            # Complete GeoIP warmup before session admission: start_session fixes routing,
            # and setting _runtime_startup_init_completed exits limited mode, admitting
            # requests. Unresolved regions would pin the whole first session to mainland fallback.
            # This placement rather than function end closes that admission gap.
            # Config becomes final only here, after Cloud Save imports and Steamworks initialization,
            # so earlier placement could read stale preimport settings and wrongly skip region detection.
            # Offloaded to_thread waiting leaves the event loop free; request paths still never wait for probes.
            try:
                if not await _config_manager.awarmup_region_check():
                    logger.info("[GeoIP] 启动预热未拿到区域结论，后续调用按退避重试")
            except Exception:
                logger.debug("[GeoIP] 预热失败，留给后续调用重试", exc_info=True)

            _runtime_startup_init_completed = True
            _disable_main_storage_limited_mode()

            # Shared success point for both the direct startup and the deferred
            # storage barrier: only here is the final storage root known.
            try:
                from utils.screenshot_store import start_screenshot_janitor

                start_screenshot_janitor(_config_manager)
            except Exception as _e:
                logger.warning("[screenshot] cleanup janitor start failed: %s", _e)

            # A retained role may have no Steam subscription left. Recovery
            # belongs to this successful root activation, independently of UGC.
            try:
                from main_routers.workshop_router.unsubscribe import schedule_workshop_claim_recovery

                _workshop_claim_recovery_task = schedule_workshop_claim_recovery(_config_manager)
            except Exception as exc:
                logger.warning("Workshop admission recovery not started: %s", type(exc).__name__)

            # Start heavyweight lazy-module background warmup after runtime init, preimporting the
            # SDKs the current config can reach (genai/mcp, router dependencies) before
            # first use. Avoid early on_startup placement, which competes for GIL with critical
            # runtime initialization.
            try:
                from utils.module_warmup import start_main_server_warmup

                start_main_server_warmup()
            except Exception as _warmup_exc:
                logger.debug(f"[warmup] main_server warmup not started: {_warmup_exc}")

            return True
        except Exception:
            _runtime_startup_init_completed = False
            if _main_runtime_limited_mode_enabled:
                _enable_main_storage_limited_mode("runtime_initialization_failed")
            await _rollback_partial_main_runtime_startup()
            raise


async def release_storage_startup_barrier(
    *, reason: str = "storage_selection_continue_current_session"
) -> dict[str, Any]:
    try:
        # The continue request has an ambiguous cancellation outcome: memory_server
        # may have applied it even when this client never receives the response.
        # Keep the request itself inside the compensation boundary so every failed
        # exit re-establishes both admission guards before storage state rolls back.
        await _request_memory_server_continue_startup(reason)
        initialized = await _ensure_main_server_runtime_initialized(reason=reason)
    except BaseException:
        # Once memory_server may have accepted continue-startup, every failed exit
        # must put its admission guard back before the storage router restores a
        # blocking root_state snapshot. CancelledError is a BaseException, so an
        # Exception-only handler leaves initialized memory writable against the
        # rolled-back storage state.
        _enable_main_storage_limited_mode("runtime_initialization_failed")

        # Re-blocking is compensating work, not part of the cancelled request.  A
        # second cancellation (for example server shutdown following a client
        # disconnect) must not interrupt it halfway through.  Keep the request in
        # this handler until the HTTP call has really finished, then re-raise the
        # original exception below.
        block_task = asyncio.ensure_future(
            _request_memory_server_block_startup(
                f"{reason}:main_server_init_failed"
            )
        )
        try:
            await asyncio.shield(block_task)
        except asyncio.CancelledError:
            while not block_task.done():
                try:
                    await asyncio.wait({block_task})
                except asyncio.CancelledError:
                    continue
        except Exception as revert_exc:
            logger.warning(
                "main_server 初始化失败后恢复 memory_server limited-mode 失败: %s",
                revert_exc,
                exc_info=True,
            )
            # ``shield`` already retrieved this exception; do not call result()
            # below and log the same failure a second time.
            block_task = None
        else:
            # ``shield`` returns the task result, so there is nothing left to
            # retrieve on the ordinary path.
            block_task = None

        if block_task is not None and block_task.done() and not block_task.cancelled():
            try:
                block_task.result()
            except Exception as revert_exc:
                logger.warning(
                    "main_server 初始化取消后恢复 memory_server limited-mode 失败: %s",
                    revert_exc,
                    exc_info=True,
                )
        raise
    _disable_main_storage_limited_mode()
    _start_neko_servers_integration_workers()
    # The final storage root is known only after this barrier succeeds. Sync
    # startup is optional and detached; it never delays the normal chat boot.
    from services.chat_sync.runtime import schedule_desktop_chat_sync_start
    schedule_desktop_chat_sync_start(_config_manager)
    from main_routers.proactive_feedback_router import schedule_start as schedule_proactive_feedback_start
    schedule_proactive_feedback_start()
    # Detached; its first run waits ten minutes and works on its own thread.
    from main_logic.watch_together.maintenance import schedule as schedule_watch_together_maintenance
    schedule_watch_together_maintenance()
    # Detached one-shot reconciliation of self-settings ledger crash leftovers.
    from main_logic.self_settings.reconcile import schedule_self_settings_reconciliation
    schedule_self_settings_reconciliation(_config_manager)
    return {
        "ok": True,
        "initialized": bool(initialized),
    }


# Startup: delayed Steamworks/global-language initialization.
@app.on_event("startup")
async def on_startup():
    """Initialization performed at server startup"""
    if _IS_MAIN_PROCESS:
        global _server_loop, _loop_stall_watchdog
        _server_loop = asyncio.get_running_loop()
        importlib.import_module(
            f"{__package__}._shared"
        ).runtime.server_loop = _server_loop
        configure_default_executor(_server_loop, logger=logger)
        # Logs the loop thread's stack when the loop misses its heartbeat for
        # NEKO_LOOP_STALL_THRESHOLD_MS (default 1000; 0 disables). Started first
        # so stalls in the rest of startup are covered; returns immediately.
        if _loop_stall_watchdog is None:
            try:
                from utils.event_loop_watchdog import start_loop_stall_watchdog_from_env

                _loop_stall_watchdog = start_loop_stall_watchdog_from_env(
                    _server_loop, logger=logger, label="main_server"
                )
            except Exception as _e:
                logger.warning("[loop-stall] watchdog start failed: %s", _e)

        init_shared_state(
            role_state=role_state,
            steamworks=steamworks,
            templates=templates,
            config_manager=_config_manager,
            initialize_character_data=initialize_character_data,
            switch_current_catgirl_fast=switch_current_catgirl_fast,
            init_one_catgirl=init_one_catgirl,
            remove_one_catgirl=remove_one_catgirl,
            request_app_shutdown=lambda: asyncio.create_task(
                request_application_shutdown_async(reason="storage_location_restart")
            ),
            release_storage_startup_barrier=release_storage_startup_barrier,
        )
        set_steamworks_initializer(ensure_steamworks_initialized)
        _register_legacy_vision_notice(role_state)
        _register_memory_summary_alert_notice(role_state)
        try:
            from .voice_identity_runtime import initialize_voice_identity_runtime

            await initialize_voice_identity_runtime(_config_manager)
        except Exception as _e:
            # Voice identity is optional and fail-open. Startup and normal
            # speech must remain available even when secure storage or model
            # wiring cannot initialize.
            logger.warning("voice identity startup degraded: %s", _e)
        # GeoIP warmup moved near _ensure_main_server_runtime_initialized's end, where Cloud Save
        # imports and Steamworks initialization have finalized configuration.
        # Asyncio slow-callback warnings require loop debug, disabled by default;
        # enable NEKO_DEBUG_ASYNC=1 to diagnose stalls, with slight per-callback overhead.
        if os.environ.get("NEKO_DEBUG_ASYNC") == "1":
            _server_loop.set_debug(True)
            _server_loop.slow_callback_duration = 0.05
            logger.info("[asyncio] debug mode enabled (slow_callback_duration=0.05s)")

        # Event-loop heartbeat every 200 ms: unexplained /new_dialog/async slowness
        # with missing beats indicates loop blocking that prevents all async tasks
        # from running. Log heartbeats to stdout only with NEKO_DEBUG_HEARTBEAT=1,
        # avoiding noise.
        if os.environ.get("NEKO_DEBUG_HEARTBEAT") == "1":

            async def _event_loop_heartbeat():
                import time as _t

                _last = _t.perf_counter()
                while True:
                    await asyncio.sleep(0.2)
                    _now = _t.perf_counter()
                    _gap_ms = int((_now - _last) * 1000)
                    # Log only abnormal intervals above 300 ms; skip normal beats.
                    if _gap_ms > 300:
                        print(
                            f"[{_t.strftime('%H:%M:%S')}] [heartbeat] stall {_gap_ms}ms (expected ~200ms)",
                            flush=True,
                        )
                    _last = _now

            heartbeat_task = asyncio.create_task(_event_loop_heartbeat())
            _heartbeat_tasks.add(heartbeat_task)
            heartbeat_task.add_done_callback(_heartbeat_tasks.discard)
            logger.info("[asyncio] heartbeat enabled (stalls > 300ms will be logged)")

        # Health watchdog captures counters into the memory ring every 5 minutes,
        # additionally persisting JSONL with NEKO_DEBUG_HEALTH_LOG=1; see debug_router.py.
        # Start unconditionally; one task per 5 minutes costs far less than heartbeat.
        try:
            _start_debug_health_watchdog()
        except Exception as _e:
            logger.debug(f"[debug_health] start watchdog failed: {_e}")

        # Started without the launcher (a container, each server by hand),
        # nothing has recovered interrupted character renames / deletes, and
        # the servers run on the half-done state. That goes on record, so that
        # a recovery by a later launch keeps what is written from now on.
        # One directory listing off the loop when nothing is pending.
        try:
            from services.character_operation_journal import defer_pending_character_operations

            await asyncio.to_thread(defer_pending_character_operations, _config_manager)
        except Exception as _e:
            logger.warning("pending character operation journals could not be noted: %s", _e)

        blocking_reason = await asyncio.to_thread(get_storage_startup_blocking_reason, _config_manager)
        if blocking_reason:
            _enable_main_storage_limited_mode(blocking_reason)
            logger.info(
                "检测到存储启动阻断态，main_server 先保持 limited-mode，等待网页端放行: %s",
                blocking_reason,
            )
            return

        await _ensure_main_server_runtime_initialized(reason="startup")
        _start_neko_servers_integration_workers()
        # Reuse the post-storage gate; no sync database or worker starts in the
        # selection-required path above. Shutdown cancels the owned bootstrap.
        from services.chat_sync.runtime import schedule_desktop_chat_sync_start
        schedule_desktop_chat_sync_start(_config_manager)
        from main_routers.proactive_feedback_router import schedule_start as schedule_proactive_feedback_start
        schedule_proactive_feedback_start()
        from main_logic.watch_together.maintenance import schedule as schedule_watch_together_maintenance
        schedule_watch_together_maintenance()
        from main_logic.self_settings.reconcile import schedule_self_settings_reconciliation
        schedule_self_settings_reconciliation(_config_manager)


@app.on_event("shutdown")
async def on_shutdown():
    """Clean up resources at server shutdown"""
    global _preload_task, _game_cleanup_task, agent_event_bridge, _loop_stall_watchdog

    if _IS_MAIN_PROCESS:
        logger.info("正在清理资源...")
        # Release first: shutdown runs known synchronous cleanup that would only
        # produce stall noise. In merged mode the loop's watchdog is shared and
        # stops once every service sharing it has released it.
        if _loop_stall_watchdog is not None:
            try:
                _loop_stall_watchdog.stop()
            except Exception as e:
                logger.debug(f"loop stall watchdog stop failed: {e}")
            _loop_stall_watchdog = None
        # A model commit may outlive its awaiter. Finish real I/O before any
        # shutdown cancellation is propagated or storage ownership is released.
        from services.model_workshop.runtime import close_all as close_model_workshop
        from services.model_workshop.tasks import _drain_sync as drain_model_workshop_io
        workshop_shutdown_cancellation = None
        # Stop network receivers before releasing the installer's root owner;
        # a disconnected HTTP caller does not own these accepted background jobs.
        from main_routers.model_market_router import connected_downloads
        try:
            await connected_downloads.close()
        except asyncio.CancelledError as exc:
            workshop_shutdown_cancellation = exc
        except Exception as exc:
            logger.error("model market download shutdown failed: %s", exc)
        try:
            await drain_model_workshop_io(close_model_workshop)
        except asyncio.CancelledError as exc:
            # The worker has finished; carry cancellation through the existing
            # cleanup sequence rather than skipping other services' shutdown.
            workshop_shutdown_cancellation = exc
        except Exception as exc:
            logger.error("model workshop shutdown failed: %s", exc)
        # Isolate each step's failure; after first caller cancellation share 8 s including cancellation grace.
        # Skip subsequent async steps only on total-budget exhaustion, then reraise the first cancellation.
        shutdown_cancellation: asyncio.CancelledError | None = workshop_shutdown_cancellation
        cancellation_budget = _ShutdownCancellationBudget()
        # Finalize visits first: seal uploads before finalized state, without leave, within VISIT_SHUTDOWN_BUDGET_S;
        # expiry cannot block later hooks, and unfinished work remains for startup backfill.
        try:
            from main_routers.visit_router.background import SHUTDOWN_STEP_BUDGET_S, stop_visit_background_tasks

            shutdown_cancellation = await _run_shutdown_step(
                stop_visit_background_tasks,
                what="visit shutdown",
                deadline_monotonic=time.monotonic() + SHUTDOWN_STEP_BUDGET_S,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"visit shutdown failed: {e}")
        try:
            from .voice_identity_runtime import close_voice_identity_runtime

            shutdown_cancellation = await _run_shutdown_step(
                close_voice_identity_runtime,
                what="voice identity cleanup",
                # Registry cleanup scales with manager count and shields its
                # internal work; preserve normal shutdown ordering by waiting.
                deadline_monotonic=None,
                cancelled_budget_seconds=_SHUTDOWN_CANCELLED_BUDGET_SECONDS,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"voice identity cleanup failed: {e}")
        # Revoke all active roles before the bounded shutdown step can be skipped.
        if role_runtime_enabled():
            from main_logic.role_runtime.runtime import begin_shutdown, close_all

            owners = [mgr for _, mgr in _iter_session_managers()
                      if getattr(mgr, "_role_runtime", None) is not None]
            begin_shutdown(owners)
            shutdown_cancellation = await _run_shutdown_step(
                lambda: close_all(()),
                what="role runtime cleanup",
                deadline_monotonic=time.monotonic() + 3.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )

        cleanup()
        # join_sync_connector_threads already gathers joins concurrently.
        shutdown_cancellation = await _run_shutdown_step(
            lambda: join_sync_connector_threads(3.0),
            what="同步连接器线程清理",
            deadline_monotonic=time.monotonic() + 3.5,
            pending_cancellation=shutdown_cancellation,
            cancellation_budget=cancellation_budget,
        )

        # Wait for preload tasks if still running.
        if _preload_task:
            preload_task = _preload_task

            async def _drain_preload() -> None:
                try:
                    await asyncio.wait_for(preload_task, timeout=1.0)
                except asyncio.TimeoutError:
                    preload_task.cancel()
                    try:
                        await preload_task
                    except asyncio.CancelledError:
                        logger.debug("预加载任务清理时超时并已取消（正常关闭流程）")
                except asyncio.CancelledError:
                    logger.debug("预加载任务清理时已取消（正常关闭流程）")
                except Exception as e:
                    logger.debug(
                        f"预加载任务清理时出错（正常关闭流程）: {e}", exc_info=True
                    )

            shutdown_cancellation = await _run_shutdown_step(
                _drain_preload,
                what="preload cleanup",
                deadline_monotonic=time.monotonic() + 1.5,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
            _preload_task = None

        shutdown_cancellation = await _run_shutdown_step(
            lambda: _cancel_task_if_running(
                _game_cleanup_task, name="game cleanup", timeout=1.0
            ),
            what="game cleanup",
            deadline_monotonic=time.monotonic() + 1.5,
            pending_cancellation=shutdown_cancellation,
            cancellation_budget=cancellation_budget,
        )
        _game_cleanup_task = None
        shutdown_cancellation = await _run_shutdown_step(
            _stop_neko_servers_integration_workers,
            what="integration workers cleanup",
            deadline_monotonic=time.monotonic() + 2.5,
            pending_cancellation=shutdown_cancellation,
            cancellation_budget=cancellation_budget,
        )

        # Clean up agent_event_bridge (ZMQ context/sockets/recv thread)
        if agent_event_bridge is not None:
            shutdown_cancellation = await _run_shutdown_step(
                agent_event_bridge.stop,
                what="agent event bridge cleanup",
                deadline_monotonic=time.monotonic() + 5.5,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )

        # Release soxr ResampleStream nanobind extensions against interpreter-exit leak warnings.
        try:
            for _, mgr in _iter_session_managers():
                if hasattr(mgr, "audio_resampler"):
                    mgr.audio_resampler = None
        except Exception as e:
            logger.debug(f"soxr resampler cleanup failed: {e}")

        # Close translation services.
        try:
            from utils import language_utils

            close_fn = getattr(language_utils, "aclose_translation_service", None)
            if callable(close_fn):
                shutdown_cancellation = await _run_shutdown_step(
                    close_fn,
                    what="translation service cleanup",
                    deadline_monotonic=time.monotonic() + 2.0,
                    pending_cancellation=shutdown_cancellation,
                    cancellation_budget=cancellation_budget,
                )
            else:
                logger.debug(
                    "Translation service cleanup skipped: function not implemented"
                )
        except Exception as e:
            logger.debug(f"Translation service cleanup failed: {e}")

        # Save token usage.
        try:
            from utils.token_tracker import TokenTracker

            # Always submit the final save, including after the shared cancel
            # budget expires. Only waiting for it consumes the remaining budget.
            token_save = TokenTracker.get_instance().submit_save(report_timeout=1.0)

            async def wait_token_save():
                await asyncio.shield(asyncio.wrap_future(token_save))

            shutdown_cancellation = await _run_shutdown_step(
                wait_token_save,
                what="token usage save",
                deadline_monotonic=None,
                cancelled_budget_seconds=_SHUTDOWN_CANCELLED_BUDGET_SECONDS,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"Token usage save on shutdown failed: {e}")

        # Close music-scraper pools within 1 s, then cancel to preserve server exit.
        try:
            from utils.music_crawlers import close_all_crawlers

            shutdown_cancellation = await _run_shutdown_step(
                close_all_crawlers,
                what="music crawler cleanup",
                deadline_monotonic=time.monotonic() + 1.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"音乐爬虫清理失败: {e}", exc_info=True)

        # Steam Auto-Cloud: release memory_server handles, then upload staged snapshots.
        # Before HTTP-pool closure because release/upload use internal_http_client.
        any_release_failed = False
        failed_release_characters: list[str] = []
        try:
            from main_routers.characters_router import release_memory_server_character

            releasable_names = sorted(name for name, _mgr in _iter_session_managers())

            # Release all character handles concurrently under a shared 3 s budget, not serial N*1 s.
            # memory_server is separate and release_character calls have no shared dependencies,
            # making concurrency safe; retain per-character 2.5 s bounds against tails.
            async def _release_one(
                character_name: str,
            ) -> tuple[str, bool, Exception | None]:
                try:
                    released = await asyncio.wait_for(
                        release_memory_server_character(
                            character_name,
                            reason=f"Steam Auto-Cloud pre-shutdown release: {character_name}",
                        ),
                        timeout=2.5,
                    )
                    return character_name, bool(released), None
                except Exception as e:
                    return character_name, False, e

            if releasable_names:
                results: list[tuple[str, bool, Exception | None]] | None = None

                async def _release_all() -> None:
                    nonlocal results
                    results = list(
                        await asyncio.gather(
                            *(_release_one(n) for n in releasable_names)
                        )
                    )

                shutdown_cancellation = await _run_shutdown_step(
                    _release_all,
                    what="memory character release",
                    deadline_monotonic=time.monotonic() + 3.0,
                    pending_cancellation=shutdown_cancellation,
                    cancellation_budget=cancellation_budget,
                )
                if results is None:
                    any_release_failed = True
                    failed_release_characters = list(releasable_names)
                    logger.warning(
                        "Steam Auto-Cloud pre-shutdown release phase did not complete; assuming all characters not fully released"
                    )
                    results = []

                for character_name, ok, err in results:
                    if ok:
                        continue
                    any_release_failed = True
                    failed_release_characters.append(character_name)
                    if err is None:
                        logger.warning(
                            "Steam Auto-Cloud pre-shutdown release failed for %s: returned False; uploaded snapshot may be stale/incomplete",
                            character_name,
                        )
                    else:
                        logger.warning(
                            "Steam Auto-Cloud pre-shutdown release failed for %s: %s; uploaded snapshot may be stale/incomplete",
                            character_name,
                            err,
                        )
        except Exception as e:
            any_release_failed = True
            failed_release_characters = ["<release_phase_error>"]
            logger.warning(
                f"Steam Auto-Cloud pre-shutdown release phase failed: {e}; uploaded snapshot may be stale/incomplete"
            )

        if any_release_failed:
            logger.warning(
                "Steam Auto-Cloud shutdown staged snapshot upload skipped because pre-shutdown release failed for: %s",
                ", ".join(sorted(set(failed_release_characters)))
                if failed_release_characters
                else "<unknown>",
            )
        else:
            upload_action_kwargs = {
                "reason": "main_server_shutdown_remote_upload",
                "budget_seconds": 5.0,
            }
            if steamworks is not None:
                upload_action_kwargs["steamworks"] = steamworks

            async def _upload_cloudsave() -> None:
                try:
                    remote_upload_result = await _run_cloudsave_manager_action(
                        "upload_existing_snapshot",
                        **upload_action_kwargs,
                    )
                except CloudsaveDeadlineExceeded:
                    # On budget timeout, emit only the dedicated message, suppressing helper generic-failure noise.
                    logger.warning(
                        "Steam Auto-Cloud shutdown staged snapshot upload exceeded 5.0s budget; source launch may leave Steam remote snapshot unchanged"
                    )
                    return
                # Log results inside the step because _run_shutdown_step swallows upload failures;
                # logging afterward would also print upload:None on failure.
                logger.info(
                    "Steam Auto-Cloud shutdown staged snapshot upload: %s",
                    remote_upload_result,
                )

            # No outer deadline: to_thread upload writes Steam synchronously and checks its own 5 s budget;
            # canceling await cannot stop the thread and would advance shutdown midway through remote snapshot writes.
            # Once shutdown is canceled, beforehand or while waiting, allow only upload's own budget,
            # preventing stuck Steam calls from hanging forever while letting viable uploads complete.
            shutdown_cancellation = await _run_shutdown_step(
                _upload_cloudsave,
                what="Steam Auto-Cloud shutdown staged snapshot upload",
                deadline_monotonic=None,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
                cancelled_budget_seconds=(
                    _CLOUDSAVE_SHUTDOWN_UPLOAD_CANCELLED_BUDGET_SECONDS
                ),
            )

        current_config = get_start_config()
        if current_config.get("shutdown_memory_server_on_exit"):
            current_config["shutdown_memory_server_on_exit"] = False
            shutdown_cancellation = await _run_shutdown_step(
                _request_memory_server_shutdown,
                what="memory server shutdown request",
                deadline_monotonic=time.monotonic() + 1.5,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )

        # Drain tracked self-settings turn-check tasks before closing HTTP/LLM pools.
        try:
            from .character_runtime import aclose_self_settings_turn_check_tasks

            shutdown_cancellation = await _run_shutdown_step(
                aclose_self_settings_turn_check_tasks,
                what="self_settings_turn_check_tasks 清理",
                deadline_monotonic=time.monotonic() + 2.5,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"self_settings_turn_check_tasks 清理失败: {e}", exc_info=True)

        # Stop detached self-settings startup reconciliation before closing HTTP pools.
        try:
            from main_logic.self_settings.reconcile import aclose_self_settings_reconciliation

            shutdown_cancellation = await _run_shutdown_step(
                aclose_self_settings_reconciliation,
                what="self_settings_reconciliation cleanup",
                deadline_monotonic=time.monotonic() + 2.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"self_settings_reconciliation cleanup failed: {e}", exc_info=True)

        # Close shared internal httpx pools after dependent release/upload.
        try:
            from utils.internal_http_client import aclose_internal_http_client

            shutdown_cancellation = await _run_shutdown_step(
                aclose_internal_http_client,
                what="internal_http_client 清理",
                deadline_monotonic=time.monotonic() + 1.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"internal_http_client 清理失败: {e}", exc_info=True)

        # Close shared external httpx pools.
        try:
            from utils.external_http_client import aclose_external_http_client

            shutdown_cancellation = await _run_shutdown_step(
                aclose_external_http_client,
                what="external_http_client 清理",
                deadline_monotonic=time.monotonic() + 2.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"external_http_client 清理失败: {e}", exc_info=True)

        # ConfiguredTurnCheckLLM is exclusively owned by main_server, so close it even when
        # merged-mode defers shared cross-server pool cleanup.
        try:
            from utils.turn_check import aclose_turn_check_llm

            shutdown_cancellation = await _run_shutdown_step(
                aclose_turn_check_llm,
                what="turn_check_llm 清理",
                deadline_monotonic=time.monotonic() + 2.0,
                pending_cancellation=shutdown_cancellation,
                cancellation_budget=cancellation_budget,
            )
        except Exception as e:
            logger.debug(f"turn_check_llm 清理失败: {e}", exc_info=True)

        # Close pooled LLM and decision httpx clients owned by this loop
        # unless a merged-mode host owns the shared loop and closes them after
        # Main, Memory, and Agent have all stopped.
        try:
            from utils.http.pool_utils import is_loop_pool_cleanup_deferred

            defer_pool_cleanup = is_loop_pool_cleanup_deferred()
        except Exception:
            defer_pool_cleanup = False

        if not defer_pool_cleanup:
            try:
                from utils.llm_client.warm_pool import close_warm_chat_llms

                shutdown_cancellation = await _run_shutdown_step(
                    close_warm_chat_llms,
                    what="llm_warm_pool 清理",
                    deadline_monotonic=time.monotonic() + 2.0,
                    pending_cancellation=shutdown_cancellation,
                    cancellation_budget=cancellation_budget,
                )
            except Exception as e:
                logger.debug(f"llm_warm_pool 清理失败: {e}", exc_info=True)

            try:
                from utils.decision_client.adapters import aclose_decision_http_clients

                shutdown_cancellation = await _run_shutdown_step(
                    aclose_decision_http_clients,
                    what="decision_http_client 清理",
                    deadline_monotonic=time.monotonic() + 2.0,
                    pending_cancellation=shutdown_cancellation,
                    cancellation_budget=cancellation_budget,
                )
            except Exception as e:
                logger.debug(f"decision_http_client 清理失败: {e}", exc_info=True)

        if shutdown_cancellation is not None:
            raise shutdown_cancellation


# Manage startup configuration through FastAPI app.state.
def get_start_config():
    """Get the startup config from app.state"""
    if hasattr(app.state, "start_config"):
        return app.state.start_config
    return {
        "browser_mode_enabled": False,
        "browser_page": "character_card_manager",
        "shutdown_memory_server_on_exit": False,
        "request_runtime_shutdown": None,
        "server": None,
    }


def set_start_config(config):
    """Store the startup config into app.state"""
    app.state.start_config = config


importlib.import_module(
    f"{__package__}._shared"
).runtime.get_start_config = get_start_config


async def request_application_shutdown_async(*, reason: str = "application_request"):
    """Request an application-level shutdown compatible with both launcher modes."""
    current_config = get_start_config()
    request_runtime_shutdown = current_config.get("request_runtime_shutdown")
    if callable(request_runtime_shutdown):
        try:
            await asyncio.sleep(0.5)
            result = request_runtime_shutdown(reason=reason)
            if inspect.isawaitable(result):
                await result
            return
        except Exception as exc:
            logger.error("触发运行时级应用关闭失败: %s", exc, exc_info=True)

    if current_config.get("server") is not None:
        await shutdown_server_async()
        return

    launcher_pid_raw = os.environ.get("NEKO_LAUNCHER_PID", "").strip()
    if os.name != "nt" and launcher_pid_raw:
        try:
            launcher_pid = int(launcher_pid_raw)
        except ValueError:
            launcher_pid = 0

        if launcher_pid > 0 and launcher_pid != os.getpid():
            loop = asyncio.get_running_loop()

            def _request_launcher_shutdown() -> None:
                try:
                    os.kill(launcher_pid, signal.SIGTERM)
                except Exception as exc:
                    logger.error("触发 launcher 级关闭失败: %s", exc)

            loop.call_later(1.0, _request_launcher_shutdown)
            return

    await shutdown_server_async()


from .workshop_runtime import _init_and_mount_workshop, _schedule_workshop_sync  # noqa: F401


async def shutdown_server_async():
    """Shut down the server asynchronously"""
    try:
        # Delay briefly so beacon responses can send first.
        await asyncio.sleep(0.5)
        logger.info("正在关闭服务器...")

        # Cancel background Workshop tasks to avoid residual coroutines.
        await _cancel_workshop_background_tasks(timeout=5.0)
        # HEAD: memory_server shutdown signal moved into on_shutdown via
        # _request_memory_server_shutdown() to share internal_http_client pool

        # Notify server exit.
        current_config = get_start_config()
        current_config["shutdown_memory_server_on_exit"] = True
        if current_config["server"] is not None:
            current_config["server"].should_exit = True
    except Exception as e:
        logger.error(f"关闭服务器时出错: {e}")


importlib.import_module(
    f"{__package__}._shared"
).runtime.shutdown_server_async = shutdown_server_async
importlib.import_module(
    f"{__package__}._shared"
).runtime.request_application_shutdown_async = request_application_shutdown_async


# Steam Workshop-management API routes.
# Ensure this route registers correctly.
if _IS_MAIN_PROCESS:
    logger.info("注册Steam创意工坊扫描API路由")


from .process_utils import (  # noqa: F401
    _format_size,
    _get_port_owners,
    _is_port_available,
    find_preview_image_in_folder,
    get_folder_size,
)


def _register_legacy_vision_notice(role_state) -> None:
    """Show the legacy-vision deprecation notice on every connected character page."""
    from utils.legacy_vision import register_notice_sink

    async def _broadcast(message: str) -> bool:
        delivered = False
        for rs in list(role_state.values()):
            manager = getattr(rs, "session_manager", None)
            send_status = getattr(manager, "send_status", None)
            if send_status is None:
                continue
            try:
                # send_status reports whether the page's socket took it.
                delivered = bool(await send_status(message)) or delivered
            except Exception as exc:  # noqa: BLE001 - one closed page must not block the rest
                logger.debug("legacy vision notice not delivered: %s", exc)
        return delivered

    register_notice_sink(_broadcast)


def _register_memory_summary_alert_notice(role_state) -> None:
    """Broadcast background summary failure alerts, falling back to prominent notice when offline."""
    import json
    from main_logic.core.notices import (
        enqueue_prominent_notice,
        remove_prominent_notices_by_codes,
    )
    from utils.memory_summary_alerts import (
        ALERT_FALLBACK_MESSAGES,
        RECOVERABLE_ALERT_CODES,
        RECOVERABLE_PROMINENT_NOTICE_CODES,
        get_clear_epoch,
        register_notice_sink,
    )

    async def _broadcast(message: str) -> bool:
        epoch_at_start = get_clear_epoch()
        try:
            parsed = json.loads(message)
        except (TypeError, ValueError):
            parsed = {}
        code = str(parsed.get("code") or "").strip() if isinstance(parsed, dict) else ""
        raw_details = parsed.get("details") if isinstance(parsed, dict) else None
        details = dict(raw_details) if isinstance(raw_details, dict) else {}
        is_recoverable = code in RECOVERABLE_ALERT_CODES

        delivered = False
        for rs in list(role_state.values()):
            if is_recoverable and get_clear_epoch() != epoch_at_start:
                # Recovery or config change landed while an earlier socket write
                # was in flight; stop starting new sends for this stale alert.
                return delivered
            manager = getattr(rs, "session_manager", None)
            send_status = getattr(manager, "send_status", None)
            if send_status is None:
                continue
            try:
                delivered = bool(await send_status(message)) or delivered
            except Exception as exc:  # noqa: BLE001 - one closed page must not block the rest
                logger.debug("memory summary alert not delivered: %s", exc)
        if not delivered and code:
            # Drop recoverable failure alerts if recovery/config change happened mid-broadcast;
            # preserve historical hard-cap trim notices unconditionally.
            if is_recoverable and get_clear_epoch() != epoch_at_start:
                return False
            enqueue_prominent_notice(
                {
                    "code": f"errors.{code}",
                    "message": ALERT_FALLBACK_MESSAGES.get(code, ""),
                    "details": details,
                },
                deduplicate_by_code=True,
            )
        return delivered

    def _clear_stale_notices() -> None:
        remove_prominent_notices_by_codes(RECOVERABLE_PROMINENT_NOTICE_CODES)

    register_notice_sink(_broadcast, on_clear=_clear_stale_notices)
