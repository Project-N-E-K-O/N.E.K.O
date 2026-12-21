"""Reusable FastAPI app factory for the plugin HTTP server."""
from __future__ import annotations

import asyncio
import faulthandler
import importlib
import os
import signal
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import RedirectResponse, Response

from plugin.logging_config import get_logger, setup_plugin_logging, ensure_plugin_log_collection
from utils.host_origin_guard import HostOriginGuardMiddleware
from utils.static_assets import register_stylesheet_mime_type
from plugin.server.infrastructure.exceptions import register_exception_handlers
from plugin.server.lifecycle import shutdown as lifecycle_shutdown
from plugin.server.lifecycle import startup as lifecycle_startup
from plugin.server.messaging.llm_tool_registry import (
    release_tool_host_instance,
    start_tool_host_instance,
)
from plugin.server.routes import (
    config_router,
    documents_router,
    frontend_router,
    health_router,
    llm_tools_router,
    logs_router,
    market_bridge_router,
    knowledge_bridge_router,
    knowledge_market_router,
    media_router,
    messages_router,
    metrics_router,
    model_config_router,
    model_gateway_router,
    model_usage_router,
    plugin_cli_router,
    plugin_service_proxy_router,
    plugin_ui_router,
    plugins_router,
    runs_router,
    runtime_scheduler_router,
    websocket_router,
)
from plugin.server.application.plugins import capability_analysis_service
from plugin.server.routes.frontend import mount_static_files
from plugin.server.routes.security import router as security_router
from plugin.server.routes.plugin_projects import router as plugin_projects_router

logger = get_logger("server.user_plugin_server")


def _can_register_faulthandler_signal() -> bool:
    return hasattr(faulthandler, "register") and hasattr(signal, "SIGUSR1")


def _model_settings_url(request: Request, main_server_port: int) -> str:
    public_origin = os.getenv("NEKO_MAIN_SERVER_PUBLIC_ORIGIN", "").strip()
    if public_origin:
        try:
            parsed = urlsplit(public_origin)
            _ = parsed.port
            valid_origin = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and parsed.username is None
                and parsed.password is None
                and parsed.path in {"", "/"}
                and not parsed.query
                and not parsed.fragment
            )
            if valid_origin:
                return urlunsplit(
                    (
                        parsed.scheme,
                        parsed.netloc,
                        "/api_key",
                        "",
                        "",
                    )
                )
        except ValueError:
            pass
        logger.warning(
            "Ignoring invalid NEKO_MAIN_SERVER_PUBLIC_ORIGIN: {}", public_origin
        )

    # The plugin server and main server use different ports in a direct/LAN
    # deployment, but they are reached through the same client-visible host.
    # Keep loopback only when the request itself was loopback. Reverse proxies
    # with mapped ports or TLS can provide the explicit public origin above.
    hostname = request.url.hostname or "127.0.0.1"
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    scheme = request.url.scheme if request.url.scheme in {"http", "https"} else "http"
    return urlunsplit(
        (scheme, f"{hostname}:{int(main_server_port)}", "/api_key", "", "")
    )


def _include_optional_router(
    app: FastAPI,
    *,
    module_name: str,
    router_name: str = "router",
    label: str,
) -> None:
    try:
        module = importlib.import_module(module_name)
    except ImportError as exc:
        logger.warning(
            "{} unavailable, endpoints will be 404: err_type={}, err={}",
            label,
            type(exc).__name__,
            str(exc),
        )
        return

    router = getattr(module, router_name, None)
    if router is None:
        logger.error(
            "{} unavailable, endpoints will be 404: missing {}",
            label,
            router_name,
        )
        return

    app.include_router(router)


@asynccontextmanager
async def plugin_server_lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Plugin lifecycle ownership belongs to the app's creator; see
    # build_plugin_server_app's manage_lifecycle. Default False: do not start unless explicitly requested.
    # An incorrect default in this direction merely leaves standalone-server plugins stopped, visibly and harmlessly.
    manage_lifecycle = bool(getattr(app.state, "manage_plugin_lifecycle", False))

    tool_host_id = await start_tool_host_instance()
    capability_analysis_service.analysis_service.start()
    from plugin.server.routes.plugin_service_proxy import install_service_permission_listener

    install_service_permission_listener()

    if _can_register_faulthandler_signal():
        try:
            faulthandler.register(signal.SIGUSR1, all_threads=True)
        except (RuntimeError, OSError, AttributeError, ValueError) as exc:
            logger.debug(
                "failed to register faulthandler SIGUSR1: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )

    stop_event = threading.Event()
    last_heartbeat: dict[str, float] = {"t": time.monotonic()}

    async def _heartbeat() -> None:
        while not stop_event.is_set():
            last_heartbeat["t"] = time.monotonic()
            await asyncio.sleep(0.5)

    def _watchdog() -> None:
        threshold = 8.0
        while not stop_event.is_set():
            now = time.monotonic()
            elapsed = now - last_heartbeat["t"]
            if elapsed > threshold:
                logger.error(
                    "Event loop appears blocked (no heartbeat for {:.1f}s); dumping all thread tracebacks",
                    elapsed,
                )
                try:
                    faulthandler.dump_traceback(all_threads=True)
                except (RuntimeError, OSError, ValueError, AttributeError) as exc:
                    logger.warning(
                        "failed to dump traceback: err_type={}, err={}",
                        type(exc).__name__,
                        str(exc),
                    )
                last_heartbeat["t"] = now
            time.sleep(1.0)

    watchdog_thread = threading.Thread(target=_watchdog, daemon=True, name="event-loop-watchdog")
    watchdog_thread.start()

    heartbeat_task = asyncio.create_task(_heartbeat(), name="server-heartbeat")

    # When embedded in agent_server, external code manages lifecycle through user_plugin_enabled;
    # never autostart here, which would move the full plugin metadata scan back before port binding.
    #
    # Previously this checked module-level _EMBEDDED_BY_AGENT, freezing NEKO_PLUGIN_HOSTED_BY_AGENT
    # at import time. It works today only because agent_server sets that environment variable before
    # this module's first import, two distant operations with no guaranteed ordering. If anyone
    # imports plugin.server.http_app earlier, the constant freezes as False and the full scan
    # silently returns to startup without any failure signal.
    if manage_lifecycle:
        await lifecycle_startup()

    # Ensure plugin_host_state.json is imported from legacy files (or loaded)
    # once at startup before StartupReconciler runs.
    try:
        from plugin.server.infrastructure.host_state_store import get_host_state_store
        from plugin.server.infrastructure.legacy_host_state_import import (
            ensure_imported_or_load,
        )

        await asyncio.to_thread(ensure_imported_or_load, get_host_state_store())
    except Exception as exc:
        if getattr(exc, "code", None) == "CLOUDSAVE_WRITE_FENCE_ACTIVE":
            logger.warning(
                "HostStateStore legacy import deferred at startup due to maintenance mode: {}",
                exc,
            )
        else:
            logger.error("HostStateStore legacy import/load failed at startup: {}", exc)

    # Install-source lock subsystem: tracks plugin provenance (builtin/manual/
    # imported/market). Runs after lifecycle_startup so filesystem state is stable.
    try:
        from plugin.server.application.install_source import (
            StartupReconciler,
            build_install_source_manager,
            set_global_manager,
        )
        _install_source_mgr = build_install_source_manager()
        # With an owned lifecycle the layout migration already ran, so the
        # removed entries are final; otherwise the lifecycle's own replay
        # after its migration prunes. A migration that failed or was blocked
        # leaves its legacy sources where they were; the only directories it
        # deletes are dot-prefixed staging ones, which the lock never tracks,
        # so it cannot leave a tombstone behind here.
        await StartupReconciler(
            _install_source_mgr, prune_uninstalled_grants=manage_lifecycle
        ).run()
        set_global_manager(_install_source_mgr)
    except Exception as exc:
        logger.error(
            "InstallSourceManager init failed, subsystem degraded: {}", exc,
        )
        try:
            from plugin.server.application.install_source import set_global_manager
            set_global_manager(None)
        except Exception:
            pass  # already in degraded mode

    # Default host-follow slots exist before the first panel open. Best-effort:
    # ensure_default_slots never raises; list_slots seeds lazily as a fallback.
    try:
        from plugin.server.application.model_config_service import ModelConfigService

        await asyncio.to_thread(ModelConfigService().ensure_default_slots)
    except Exception as exc:
        logger.warning("default model slot seeding failed at startup: err_type={}", type(exc).__name__)

    # Write bridge token file for Market frontend / URI handler
    try:
        from plugin.server.routes.market_bridge import write_bridge_token_file
        from pathlib import Path
        write_bridge_token_file(Path.home() / ".neko")
    except Exception as exc:
        logger.warning("Failed to write bridge token file: {}", exc)

    # Plugin tool preparation runs on worker threads and submits its
    # downloads to this loop, which owns the market's route statistics.
    from plugin.server.infrastructure.package_download import bind_package_loop

    bind_package_loop(asyncio.get_running_loop())

    try:
        yield
    finally:
        from plugin.server.application.plugin_project_python_packages import shutdown_tasks

        await shutdown_tasks()
        from plugin.core.model_gateway_access import model_gateway_access

        await capability_analysis_service.analysis_service.close()
        model_gateway_access.revoke_all()
        from plugin.server.routes.model_gateway import close_model_executor

        await close_model_executor(app)
        from plugin.server.infrastructure.package_download import (
            aclose_package_http_client,
            bind_package_loop,
        )

        # Closed before unbinding: once unbound, a tool preparation still
        # downloading moves to a private loop whose client replaces this one.
        await aclose_package_http_client()
        bind_package_loop(None)
        # A transfer that was still running here may have opened a new one.
        await aclose_package_http_client()
        from plugin.server.routes.console_proxy import close_console_proxy
        from plugin.server.routes.plugin_service_proxy import close_plugin_service_proxy

        await close_console_proxy()
        await close_plugin_service_proxy()
        stop_event.set()
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            logger.debug("heartbeat task cancelled")
        except RuntimeError as exc:
            logger.warning(
                "heartbeat task failed while stopping: err_type={}, err={}",
                type(exc).__name__,
                str(exc),
            )
        if manage_lifecycle:
            try:
                await lifecycle_shutdown()
            finally:
                await release_tool_host_instance(tool_host_id)
                # The knowledge bridge uses the shared loopback client; a
                # standalone plugin server owns its process, so it closes it.
                # Embedded in another server, that server does.
                try:
                    from utils.http.internal_client import aclose_internal_http_client

                    await aclose_internal_http_client()
                except Exception as exc:
                    logger.warning(
                        "internal http client close failed: err_type={}, err={}",
                        type(exc).__name__,
                        str(exc),
                    )
        else:
            await release_tool_host_instance(tool_host_id)


def build_plugin_server_app(
    title: str = "N.E.K.O User Plugin Server",
    *,
    manage_lifecycle: bool = False,
) -> FastAPI:
    """Build the plugin HTTP app.

    ``manage_lifecycle`` says whether this app owns the plugin lifecycle — the
    full metadata refresh plus autostart. Only the standalone entry point does;
    when embedded in agent_server the lifecycle is driven externally by the
    ``user_plugin_enabled`` flag.

    It defaults to ``False`` on purpose. Getting it wrong in that direction means
    "plugins do not autostart in the standalone server", which is visible the
    moment anyone looks. The other direction puts a full plugin scan back on the
    startup path before any port binds, and nothing reports it.
    """
    setup_plugin_logging("PluginServer")
    ensure_plugin_log_collection()
    app = FastAPI(title=title, lifespan=plugin_server_lifespan)
    app.state.manage_plugin_lifecycle = manage_lifecycle

    @app.get("/api_key", include_in_schema=False)
    async def redirect_model_settings(request: Request) -> RedirectResponse:
        import config

        return RedirectResponse(
            url=_model_settings_url(request, int(config.MAIN_SERVER_PORT)),
            status_code=307,
        )

    # Configure the Market domain through settings to support self-hosting.
    from plugin.settings import MARKET_ORIGINS as _market_origins

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:48911",
            "http://127.0.0.1:48911",
            *_market_origins,
        ],
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Error-Code", "X-CSRF-Failure"],
    )

    register_exception_handlers(app)
    register_stylesheet_mime_type()
    mount_static_files(app)

    class _FrontendCacheHeadersMiddleware:
        """Pure-ASGI cache header injector for `/ui*` avoiding BaseHTTPMiddleware buffering on SSE streams."""

        def __init__(self, asgi_app: Any) -> None:
            self._app = asgi_app

        async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
            if scope.get("type") != "http":
                await self._app(scope, receive, send)
                return
            path = str(scope.get("path") or "")
            is_asset = path.startswith("/ui/assets/")
            is_html = path in {"/ui", "/ui/"} or (path.startswith("/ui/") and path.endswith(".html"))
            if not is_asset and not is_html:
                await self._app(scope, receive, send)
                return

            from starlette.datastructures import MutableHeaders

            async def send_with_cache(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    if is_asset:
                        headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
                    else:
                        headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                        headers["Pragma"] = "no-cache"
                        headers["Expires"] = "0"
                await send(message)

            await self._app(scope, receive, send_with_cache)

    app.add_middleware(_FrontendCacheHeadersMiddleware)

    app.include_router(health_router)
    app.include_router(documents_router)
    app.include_router(plugins_router)
    from plugin.server.routes.plugin_consent import (
        router as plugin_consent_router,
    )

    app.include_router(plugin_consent_router)
    from plugin.server.routes.plugin_permissions import (
        router as plugin_permissions_router,
    )

    app.include_router(plugin_permissions_router)
    from plugin.server.routes.plugin_permission_switch import (
        router as plugin_permission_switch_router,
    )

    app.include_router(plugin_permission_switch_router)
    from plugin.server.routes.push_tool_scope import router as push_tool_scope_router

    app.include_router(push_tool_scope_router)
    from plugin.server.routes.plugin_audit import router as plugin_audit_router

    app.include_router(plugin_audit_router)
    app.include_router(runs_router)
    app.include_router(messages_router)
    app.include_router(metrics_router)
    app.include_router(runtime_scheduler_router)
    app.include_router(config_router)
    app.include_router(model_config_router)
    app.include_router(model_gateway_router)
    app.include_router(model_usage_router)
    app.include_router(logs_router)
    app.include_router(media_router)
    app.include_router(frontend_router)
    app.include_router(security_router)
    from plugin.server.routes.console_proxy import router as console_proxy_router

    app.include_router(console_proxy_router)
    app.include_router(websocket_router)
    app.include_router(plugin_ui_router)
    app.include_router(plugin_service_proxy_router)
    # Built-in plugin routes are optional. In AppImage/Nuitka builds,
    # ``plugin.plugins`` can be intentionally excluded, and optional plugin
    # import-time failures must not prevent the base plugin server from starting.
    _include_optional_router(
        app,
        module_name="plugin.server.routes.plugin_install",
        label="plugin install routes",
    )
    app.include_router(plugin_cli_router)
    app.include_router(plugin_projects_router)
    app.include_router(llm_tools_router)
    # Before the bridge: its /market/knowledge/{path} catch-all would
    # otherwise answer the subscription routes with 404.
    app.include_router(knowledge_market_router)
    from plugin.server.routes.knowledge_publish import router as knowledge_publish_router
    app.include_router(knowledge_publish_router)
    from plugin.server.routes.knowledge_updates import router as knowledge_updates_router
    app.include_router(knowledge_updates_router)
    app.include_router(knowledge_bridge_router)
    app.include_router(market_bridge_router)
    from plugin.server.routes.theater_market import router as theater_market_router
    app.include_router(theater_market_router)
    # A built-in bridge, not an installable plugin; commands stay small and
    # desktop-authenticated package reads remain local-only.
    from plugin.server.routes.model_market import router as model_market_router
    app.include_router(model_market_router)
    # Keep the Host/Origin guard outside CORS and the cache-header middleware;
    # untrusted requests must not be short-circuited before the guard runs.
    from utils.instance_access import InstanceAccessMiddleware
    app.add_middleware(InstanceAccessMiddleware)
    app.add_middleware(HostOriginGuardMiddleware)
    return app
