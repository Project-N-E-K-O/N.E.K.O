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
Agent Router

Handles agent-related endpoints including:
- Agent flags
- Health checks
- Task status
- Admin control

URL convention: routes declared WITHOUT trailing slash (no ``@router.get('/')``).
See ``main_routers/characters_router.py`` docstring or
``.agent/rules/neko-guide.md`` (§\"API URLs have no trailing slash\") for the rationale;
enforced by ``scripts/check_api_trailing_slash.py``.
"""

import asyncio
import json
import os
import re
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode, urlparse

from utils.logger_config import get_module_logger
from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
import httpx2 as httpx
from . import familiar_counts, toolbar_plugins
from .shared_state import get_session_manager, get_config_manager
from .system_router._shared import _validate_local_mutation_request
from config import TOOL_SERVER_PORT, USER_PLUGIN_BASE
from config.prompts._gender import prompt_character
from main_logic import nekopower_enable
from main_logic.role_runtime import action_confirm, actions
from main_logic.activity.system_signals import is_remote_backend_deployment
from utils.desktop_capture import native_wayland_capture_available


class _AgentMutationRoute(APIRoute):
    """Enforce remote-mode block, JSON Content-Type, and local CSRF/Origin checks."""

    def get_route_handler(self):
        downstream = super().get_route_handler()

        async def guarded(request: Request):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                commission_id = request.path_params.get("commission_id")
                is_self_settings_answer = (
                    self.path.endswith("/commissions/{commission_id}/answer")
                    and isinstance(commission_id, str)
                    and _is_self_settings_task_id(commission_id)
                )
                if not is_self_settings_answer:
                    blocked = _remote_backend_block()
                    if blocked is not None:
                        return blocked

                path = request.url.path
                requires_json = is_self_settings_answer or any(
                    path.endswith(suffix)
                    for suffix in (
                        "/flags",
                        "/command",
                        "/builtin/browser/settings",
                        "/admin/control",
                        "/toggle",
                    )
                )
                media_type = (
                    request.headers.get("content-type", "")
                    .split(";", 1)[0]
                    .strip()
                    .lower()
                )
                parsed_payload: dict | None = None
                if requires_json or media_type:
                    if media_type != "application/json":
                        return JSONResponse(
                            {"success": False, "error": "Content-Type must be application/json"},
                            status_code=415,
                        )
                else:
                    raw_content_length = request.headers.get("content-length")
                    if raw_content_length is not None:
                        try:
                            content_length = int(raw_content_length)
                        except ValueError:
                            return JSONResponse(
                                {"success": False, "error": "Content-Type must be application/json"},
                                status_code=415,
                            )
                        if content_length != 0:
                            return JSONResponse(
                                {"success": False, "error": "Content-Type must be application/json"},
                                status_code=415,
                            )

                if media_type == "application/json":
                    raw_body = await request.body()
                    if requires_json or raw_body:
                        try:
                            decoded = json.loads(raw_body.decode("utf-8")) if raw_body else None
                        except (UnicodeDecodeError, ValueError, RecursionError):
                            return JSONResponse(
                                {"success": False, "error": "Invalid JSON body"},
                                status_code=400,
                            )
                        if not isinstance(decoded, dict):
                            return JSONResponse(
                                {"success": False, "error": "JSON body must be an object"},
                                status_code=400,
                            )
                        parsed_payload = decoded

                is_emergency_stop = path == "/api/agent/builtin/stop"
                is_json_emergency_stop = is_emergency_stop and media_type == "application/json"
                rejected = _validate_local_mutation_request(
                    request,
                    payload=parsed_payload,
                    error_defaults={"success": False},
                    require_csrf=not is_json_emergency_stop,
                    allow_stale_csrf=is_json_emergency_stop,
                )
                if rejected is not None:
                    return rejected

            return await downstream(request)

        return guarded


router = APIRouter(prefix="/api/agent", tags=["agent"], route_class=_AgentMutationRoute)
internal_router = APIRouter(tags=["agent-internal"])
logger = get_module_logger(__name__, "Main")
TOOL_SERVER_BASE = f"http://127.0.0.1:{TOOL_SERVER_PORT}"
_HTTP_CLIENT: httpx.AsyncClient | None = None
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_USER_PLUGIN_DEFAULT_BASE = "http://127.0.0.1:48916"
_USER_PLUGIN_BASE_CACHE: tuple[str, float] = ("", 0.0)
_AGENT_OFF_FLAGS = {
    "agent_enabled": False,
    "computer_use_enabled": False,
    "browser_use_enabled": False,
    "headless_browser_enabled": False,
    "user_plugin_enabled": False,
}


def _remote_backend_block() -> JSONResponse | None:
    """Reject agent mutation when backend is deployed away from the user.

    In remote mode (``NEKO_ACTIVITY_TRACKER_REMOTE=1``) the "computer"
    that computer_use / browser_use would control is the
    *server's*, not the user's — there's no useful action to take, and
    silently forwarding the command to a localhost tool_server on the
    server side is actively dangerous (anyone who can reach the public
    backend HTTP can drive the agent on the server). Returning 501
    matches the same-env block on ``/api/screenshot`` in
    ``main_routers/system_router.py`` so the frontend can surface a
    uniform "agent unavailable on remote backend" state.

    Threat model context: a deeper CSRF + Origin guard (defending
    against DNS-rebinding-style attacks on a *local* backend) is
    deferred to a follow-up — it needs the ~15 frontend agent fetch
    sites to start sending ``X-CSRF-Token`` first, which doesn't fit
    PR B's scope. See issue #1023 for the audit + scope decision.
    """
    if is_remote_backend_deployment():
        return JSONResponse(
            {
                "success": False,
                "error": "agent disabled in remote backend deployment "
                         "(NEKO_ACTIVITY_TRACKER_REMOTE)",
            },
            status_code=501,
        )
    return None


class _Unconfirmed:
    """The switches of the sessions that commands wrote and the agent process has not answered for yet.

    A command writes the session's copy of a switch before it is sent
    on, and what it wrote is taken back when the agent process did not
    take it. Commands are not held back for one another (one that takes
    seconds would make the next time out in the page), so several may
    have written the same switch, and other things write it too (the
    flags route, a character switch).

    One rule covers all of it: **a switch says what was written last
    among the writes that are not known to have failed.** Every write
    gets a number in the order it was made. Kept for a switch, while
    commands are under way for it, are the last write that stands
    (``base``: what it was before them, then whatever a command that was
    taken or another route wrote since) and what each command under way
    wrote. A command that was not taken takes its write out, and the
    switch is set to the latest of what is left. A command that was
    taken makes its write the base unless a later one stands already.
    """

    def __init__(self) -> None:
        # (id of the manager, switch) -> [(number, value) that stands, {command: (number, value)}]
        self._switches: dict[tuple[int, str], list] = {}
        self._written = 0

    def _number(self) -> int:
        self._written += 1
        return self._written

    def write(self, mgr, command: object, flags: dict) -> None:
        now = getattr(mgr, "agent_flags", {}) or {}
        for key, value in flags.items():
            entry = self._switches.get((id(mgr), key))
            if entry is None:
                entry = self._switches[(id(mgr), key)] = [(self._number(), bool(now.get(key, False))), {}]
            entry[1][command] = (self._number(), value)
        mgr.update_agent_flags(flags)

    def written_elsewhere(self, mgr, flags: dict) -> None:
        """Note switches that were written by another way than a command (the flags route, a character switch).

        It is a write that stands, later than every write so far. Only
        what the session takes for a switch (``update_agent_flags``
        leaves out whatever is not true or false): what it did not
        write is not noted as written.
        """
        for key, value in flags.items():
            entry = self._switches.get((id(mgr), key))
            if entry is not None and isinstance(value, bool):
                entry[0] = (self._number(), value)

    def settle(self, mgr, command: object, *, taken: bool) -> None:
        """A command is over: ``taken`` unless it is known that the agent process did not take it.

        One whose answer never came (a timeout, a request given up)
        counts as taken: it may well have been, and the switch stays
        as it wrote it, as it always did. Called again for a command
        that is over already, it does nothing.
        """
        back: dict = {}
        for (owner, key), entry in list(self._switches.items()):
            if owner != id(mgr) or command not in entry[1]:
                continue
            wrote = entry[1].pop(command)
            if taken:
                entry[0] = max(entry[0], wrote, key=lambda write: write[0])
            else:
                # What it wrote is not so: the switch says the latest of the writes that are left.
                back[key] = max([entry[0], *entry[1].values()], key=lambda write: write[0])[1]
            if not entry[1]:
                del self._switches[(owner, key)]
        if back:
            mgr.update_agent_flags(back)


_unconfirmed = _Unconfirmed()


def _supersede_enable_cards(managers, character_name: str | None = None) -> None:
    """Never delay an explicit switch (in particular OFF) on a page or old request."""
    for name, question_id in nekopower_enable.supersede(character_name):
        manager = managers.get(name)
        if manager is not None:
            manager._fire_task(manager._close_enable_nekopower_card(question_id))


async def force_disable_agent_for_character_switch(current_character: str, previous_character: str | None = None) -> bool:
    """Force-disable the agent (cat paw) after a character switch so stale global tool-service state cannot leak into the new character."""
    names = {
        str(name or "").strip()
        for name in (current_character, previous_character)
        if str(name or "").strip()
    }
    session_manager = get_session_manager()
    if current_character:
        _supersede_enable_cards(session_manager)
    for name in names:
        mgr = session_manager.get(name)
        if mgr:
            mgr.update_agent_flags(dict(_AGENT_OFF_FLAGS))
            _unconfirmed.written_elsewhere(mgr, _AGENT_OFF_FLAGS)

    if not current_character:
        return False

    try:
        client = _get_http_client()
        payload = {
            "request_id": f"character-switch-agent-off-{uuid.uuid4().hex[:8]}",
            "command": "set_agent_enabled",
            "enabled": False,
            "lanlan_name": current_character,
        }
        # Tool services mark themselves closed before finalizing tasks; a short timeout keeps long-task cleanup from delaying character switching.
        response = await client.post(
            f"{TOOL_SERVER_BASE}/agent/command", json=payload, headers=_launch_token_header(), timeout=1.2,
        )
        if response.is_success:
            return True
        logger.warning(
            "角色切换关闭喵能力失败: lanlan=%s status=%s",
            current_character,
            response.status_code,
        )
    except Exception as exc:
        logger.warning("角色切换关闭喵能力异常: lanlan=%s err=%s", current_character, exc)
    return False


def _is_loopback_origin(value: str) -> bool:
    try:
        parsed = urlparse(value)
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
        return False
    return parsed.hostname in {"127.0.0.1", "localhost", "::1"}


async def _resolve_user_plugin_base() -> str:
    global _USER_PLUGIN_BASE_CACHE
    cached_base, cached_at = _USER_PLUGIN_BASE_CACHE
    now = time.monotonic()
    if cached_base and now - cached_at < 5.0:
        return cached_base

    candidates: list[str] = []
    for value in (USER_PLUGIN_BASE, _USER_PLUGIN_DEFAULT_BASE):
        normalized = str(value or "").rstrip("/")
        if normalized and normalized not in candidates:
            candidates.append(normalized)

    client = _get_http_client()
    for base in candidates:
        try:
            response = await client.get(f"{base}/available", timeout=0.45)
            if response.is_success:
                _USER_PLUGIN_BASE_CACHE = (base, now)
                return base
        except Exception:
            continue

    fallback = str(USER_PLUGIN_BASE or _USER_PLUGIN_DEFAULT_BASE).rstrip("/")
    _USER_PLUGIN_BASE_CACHE = (fallback, now)
    return fallback


def _launch_token_header() -> dict[str, str]:
    """The token of this launch, which the agent process asks for where a switch is changed."""
    from config import AUTOSTART_CSRF_TOKEN

    return {"X-CSRF-Token": AUTOSTART_CSRF_TOKEN}


def _get_http_client() -> httpx.AsyncClient:
    global _HTTP_CLIENT
    if _HTTP_CLIENT is None:
        from utils.internal_http_client import internal_service_event_hooks, internal_service_transport

        _HTTP_CLIENT = httpx.AsyncClient(
            timeout=httpx.Timeout(2.5, connect=0.5),
            transport=internal_service_transport(
                trust_env=False,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
            ),
            proxy=None,
            trust_env=False,
            event_hooks=internal_service_event_hooks(),
        )
    return _HTTP_CLIENT


@router.on_event("shutdown")
async def _close_http_client():
    global _HTTP_CLIENT
    if _HTTP_CLIENT is not None:
        # Connection-close failures must not abort shutdown: this handler participates in the merged lifespan chain,
        # so propagating an exception would skip every later router's cleanup. A common cause is a client created on another
        # already-closed event loop (aclose calls call_soon on that loop). Regardless of outcome,
        # clear the reference so the next startup recreates it on the current loop.
        try:
            await _HTTP_CLIENT.aclose()
        except Exception as exc:
            logger.warning(f"关闭 agent_router HTTP client 失败，继续收尾: {exc}")
        finally:
            _HTTP_CLIENT = None


@router.post('/flags')
async def update_agent_flags(request: Request):
    """Agent flag updates from the frontend, cascaded to each session manager."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        data = await request.json()
        _config_manager = get_config_manager()
        session_manager = get_session_manager()
        _, her_name_current, _, _, _, _, _, _, _ = await _config_manager.aget_character_data()
        character = data.get('lanlan_name') or her_name_current
        flags = data.get('flags') or {}
        mgr = session_manager.get(character)
        if not mgr:
            return JSONResponse({"success": False, "error": "lanlan not found"}, status_code=404)
        # This route writes the manager's copy of the master flag only.
        if isinstance(flags.get("agent_enabled"), bool):
            _supersede_enable_cards(session_manager, character)
        mgr.update_agent_flags(flags)
        _unconfirmed.written_elsewhere(mgr, flags)
        # Forward to tool server for Computer-Use/Browser-Use/Plugin flags
        try:
            forward_payload = {}
            if character:
                forward_payload['lanlan_name'] = character
            if 'computer_use_enabled' in flags:
                forward_payload['computer_use_enabled'] = bool(flags['computer_use_enabled'])
            if 'browser_use_enabled' in flags:
                forward_payload['browser_use_enabled'] = bool(flags['browser_use_enabled'])
            if 'headless_browser_enabled' in flags:
                forward_payload['headless_browser_enabled'] = bool(flags['headless_browser_enabled'])
            # Forward user_plugin_enabled as well so agent_server receives UI toggles
            if 'user_plugin_enabled' in flags:
                forward_payload['user_plugin_enabled'] = bool(flags['user_plugin_enabled'])
            if forward_payload:
                client = _get_http_client()
                r = await client.post(
                    f"{TOOL_SERVER_BASE}/agent/flags", json=forward_payload, headers=_launch_token_header(), timeout=0.7,
                )
                if not r.is_success:
                    raise Exception(f"tool_server responded {r.status_code}")
        except Exception as e:
            # On failure, reset flags in core to safe state (include user_plugin flag)
            off = {
                'agent_enabled': False,
                'computer_use_enabled': False,
                'browser_use_enabled': False,
                'headless_browser_enabled': False,
                'user_plugin_enabled': False,
            }
            mgr.update_agent_flags(off)
            _unconfirmed.written_elsewhere(mgr, off)
            return JSONResponse({"success": False, "error": f"tool_server forward failed: {e}"}, status_code=502)
        return {"success": True, "is_free_version": _config_manager.is_agent_free()}
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)



@router.get('/flags')
async def get_agent_flags():
    """Get the current agent flags state (for frontend sync)."""
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/agent/flags", timeout=0.7)
        if not r.is_success:
            return JSONResponse({"success": False, "error": "tool_server down"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=502)


@router.get('/state')
async def get_agent_state():
    """Get the authoritative agent state snapshot (revision + flags + capabilities)."""
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/agent/state", timeout=1.2)
        if not r.is_success:
            return JSONResponse({"success": False, "error": "tool_server down"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"success": False, "error": str(e)}, status_code=502)


@router.get('/computer-use/native-capture-available')
async def get_computer_use_native_capture_available():
    """Let a local Wayland UI fall back when screen sharing cannot start."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    return {"success": True, "available": native_wayland_capture_available()}


@router.post('/command')
async def post_agent_command(request: Request):
    """Unified command entry point; the frontend only sends commands and never toggles the individual switches directly."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    t0 = time.perf_counter()
    mgr = None
    # This command, for what it writes of the session's switches (``_Unconfirmed``).
    mine = object()
    try:
        data = await request.json()
        request_id = data.get("request_id")
        command = data.get("command")
        character = data.get("lanlan_name")
        session_manager = get_session_manager()
        cfg = get_config_manager()
        if not character:
            try:
                _, her_name_current, _, _, _, _, _, _, _ = cfg.get_character_data()
                character = her_name_current
                data["lanlan_name"] = character
            except Exception:
                character = None
        mgr = session_manager.get(character) if character else None

        def write(flags: dict) -> None:
            _unconfirmed.write(mgr, mine, flags)

        def take_back() -> None:
            if mgr:
                _unconfirmed.settle(mgr, mine, taken=False)

        # The panel can switch the global agent off even without a live manager.
        if command == "set_agent_enabled":
            _supersede_enable_cards(session_manager)
        if mgr and command == "set_agent_enabled":
            enabled = bool(data.get("enabled"))
            if enabled:
                # Plugins come on with the switch, as in the agent process.
                write({"agent_enabled": True, "user_plugin_enabled": True})
            else:
                write({
                    "agent_enabled": False,
                    "computer_use_enabled": False,
                    "browser_use_enabled": False,
                    "headless_browser_enabled": False,
                    "user_plugin_enabled": False,
                })
        elif mgr and command == "set_flag":
            key = data.get("key")
            if key in {"computer_use_enabled", "browser_use_enabled", "headless_browser_enabled", "user_plugin_enabled"}:
                write({key: bool(data.get("value"))})

        from utils.internal_http_client import InternalServiceSigningError

        t_proxy = time.perf_counter()
        client = _get_http_client()
        try:
            r = await client.post(
                f"{TOOL_SERVER_BASE}/agent/command", json=data, headers=_launch_token_header(), timeout=8.0,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, InternalServiceSigningError):
            # It was never sent: the session's switches go back to what they were.
            # (After a timeout of the answer it is not known whether it was taken; they are left.)
            take_back()
            raise
        proxy_ms = round((time.perf_counter() - t_proxy) * 1000, 2)
        if not r.is_success:
            # Rollback local state on upstream failure.
            take_back()
            logger.warning("[MainAgentTiming] request_id=%s upstream_status=%s proxy_ms=%s", request_id, r.status_code, proxy_ms)
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=502)
        payload = r.json()
        if command == "set_agent_enabled" and isinstance(payload, dict) and payload.get("success") is False:
            take_back()
            return payload
        if mgr:
            _unconfirmed.settle(mgr, mine, taken=True)
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        logger.info("[MainAgentTiming] request_id=%s proxy_ms=%s total_ms=%s", request_id or payload.get("request_id"), proxy_ms, total_ms)
        if isinstance(payload, dict):
            timing = payload.get("timing") or {}
            timing["main_proxy_ms"] = proxy_ms
            timing["main_total_ms"] = total_ms
            payload["timing"] = timing
            if command == "set_agent_enabled" and bool(data.get("enabled")):
                payload["is_free_version"] = cfg.is_agent_free()
        return payload
    except Exception as e:
        total_ms = round((time.perf_counter() - t0) * 1000, 2)
        logger.warning("[MainAgentTiming] proxy_exception total_ms=%s error=%s", total_ms, e)
        return JSONResponse({"success": False, "error": str(e)}, status_code=502)
    finally:
        # However it ended (an answer that never came, a request given up): nothing is kept of
        # it, so that a later command is not held to be one of several under way for ever.
        if mgr:
            _unconfirmed.settle(mgr, mine, taken=True)


@router.get('/health')
async def agent_health():
    """Check tool_server health via main_server proxy."""
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/health", timeout=0.7)
        if not r.is_success:
            return JSONResponse({"status": "down"}, status_code=502)
        data = {}
        try:
            data = r.json()
        except Exception:
            pass
        return {"status": "ok", **({"tool": data} if isinstance(data, dict) else {})}
    except Exception:
        return JSONResponse({"status": "down"}, status_code=502)



@router.get('/computer_use/availability')
async def proxy_cu_availability():
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/computer_use/availability", timeout=1.5)
        if not r.is_success:
            return JSONResponse({"ready": False, "reasons": [f"tool_server responded {r.status_code}"]}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"ready": False, "reasons": [f"proxy error: {e}"]}, status_code=502)



_DASHBOARD_ID_RE = re.compile(r"^(?!\.+$)[A-Za-z0-9._-]{1,128}$")
_DASHBOARD_COMMISSION_TABS = frozenset({"overview", "trace", "diff", "plan", "artifacts"})
_DASHBOARD_FAMILIAR_TABS = frozenset({"familiars", "activity", "rules", "notes", "reviews", "preferences"})


def _valid_dashboard_project(raw: str) -> str:
    """Validate optional dashboard ``project`` query value (<=128 chars, no traversal or control chars)."""
    value = raw.strip()
    if not value or len(value) > 128:
        return ""
    if ".." in value or "/" in value or "\\" in value:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return ""
    return value


@router.get('/user_plugin/dashboard')
async def redirect_plugin_dashboard(request: Request):
    # Docker deployment behind an Nginx reverse proxy: use relative path /ui,
    # proxied by Nginx to the plugin service (48916), avoiding the container's internal 127.0.0.1
    behind_proxy = os.environ.get("NEKO_BEHIND_PROXY", "").strip().lower() in ("1", "true", "yes")
    if behind_proxy:
        target_url = "/ui"
    else:
        user_plugin_base = await _resolve_user_plugin_base()
        target_url = f"{user_plugin_base}/ui"
    query_params: dict[str, str] = {}
    # Only named built-in manager pages may influence this redirect. Reuse the
    # same runtime endpoint for desktop knowledge and commission/familiar deep links
    # without a fixed port.
    raw_page = (request.query_params.get("page") or "").strip()
    if raw_page in ("model-api", "knowledge", "plugins"):
        target_url += f"/{raw_page}"
    elif raw_page == "commission":
        commission_id = (request.query_params.get("commission") or "").strip()
        if _DASHBOARD_ID_RE.match(commission_id):
            target_url += f"/familiars/commissions/{quote(commission_id, safe='')}"
            raw_tab = (request.query_params.get("tab") or "").strip()
            query_params["tab"] = raw_tab if raw_tab in _DASHBOARD_COMMISSION_TABS else "overview"
    elif raw_page == "familiar":
        target_url += "/familiars/space"
        project = _valid_dashboard_project(request.query_params.get("project") or "")
        if project:
            query_params["project"] = project
        familiar = (request.query_params.get("familiar") or "").strip()
        if _DASHBOARD_ID_RE.match(familiar):
            query_params["familiar"] = familiar
        raw_tab = (request.query_params.get("tab") or "").strip()
        query_params["tab"] = raw_tab if raw_tab in _DASHBOARD_FAMILIAR_TABS else "familiars"
    elif raw_page == "agency":
        # The agency has a window of its own (``neko_agency``). With ``page`` alone nobody in
        # particular was asked for: the desktop shell goes by that, and leaves an open one where it is.
        target_url += "/agency"
        familiar = (request.query_params.get("familiar") or "").strip()
        if _DASHBOARD_ID_RE.match(familiar):
            target_url += f"/s/{quote(familiar, safe='')}"
    elif raw_page == "plugin":
        plugin_id = (request.query_params.get("plugin") or "").strip()
        if _DASHBOARD_ID_RE.match(plugin_id) and not plugin_id.startswith("_"):
            target_url += f"/plugins/{quote(plugin_id, safe='')}"
        else:
            target_url += "/plugins"
    if "v" in request.query_params:
        v = request.query_params["v"].strip()
        if v:
            query_params["v"] = v
    if "yui_opener_origin" in request.query_params:
        opener_origin = request.query_params["yui_opener_origin"].strip()
        if opener_origin and _is_loopback_origin(opener_origin):
            query_params["yui_opener_origin"] = opener_origin
    ids = request.query_params.getlist("marketPluginId")
    versions = request.query_params.getlist("marketVersion")
    if ids or versions:
        # Never turn a malformed version into an unversioned install.
        if len(ids) != 1 or not re.fullmatch(r"[1-9][0-9]{0,14}", ids[0]) or (
            versions and (
                len(versions) != 1 or ".." in versions[0]
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", versions[0])
            )
        ):
            return JSONResponse({"code": "invalid_market_handoff"}, status_code=400)
        query_params["marketPluginId"] = ids[0]
        if versions:
            query_params["marketVersion"] = versions[0]
    if query_params:
        target_url = f"{target_url}?{urlencode(query_params)}"
    return RedirectResponse(target_url)


@router.get('/user_plugin/availability')
async def proxy_up_availability():
    try:
        client = _get_http_client()
        user_plugin_base = await _resolve_user_plugin_base()
        r = await client.get(f"{user_plugin_base}/available", timeout=1.5)
        if r.is_success:
            return JSONResponse({"ready": True, "reasons": [f"user_plugin server reachable: {user_plugin_base}"]}, status_code=200)
        else:
            return JSONResponse({"ready": False, "reasons": [f"user_plugin server responded {r.status_code}"]}, status_code=502)
    except Exception as e:
        return JSONResponse({"ready": False, "reasons": [f"proxy error: {e}"]}, status_code=502)


_TOOLBAR_RUN_POLL_INTERVAL_S = toolbar_plugins.TOOLBAR_RUN_POLL_INTERVAL_S
_TOOLBAR_RUN_POLL_TIMEOUT_S = toolbar_plugins.TOOLBAR_RUN_POLL_TIMEOUT_S


def _manager_has_nekopower_enabled(mgr: object) -> bool:
    flags = getattr(mgr, "agent_flags", None)
    if isinstance(flags, Mapping) and "agent_enabled" in flags:
        return bool(flags.get("agent_enabled"))
    checker = getattr(mgr, "_is_agent_enabled", None)
    if callable(checker):
        try:
            return bool(checker())
        except Exception:
            return False
    return False


async def _is_nekopower_enabled_for_toolbar(character_name: str | None = None) -> bool:
    """Return whether NekoPower master switch is enabled for the active/target character.

    Unlike ``_is_any_agent_enabled`` (which fails open for ``/questions``), toolbar
    execution and plugin start/stop fail closed (False) when session state is off or absent.
    """
    try:
        sm = get_session_manager()
    except Exception:
        return False
    if not isinstance(sm, Mapping) or not sm:
        return False

    target_name = str(character_name or "").strip()
    if target_name:
        mgr = sm.get(target_name)
        return _manager_has_nekopower_enabled(mgr) if mgr is not None else False

    try:
        cfg = get_config_manager()
        if not hasattr(cfg, "aget_character_data"):
            return False
        _, her_name_current, _, _, _, _, _, _, _ = await cfg.aget_character_data()
    except Exception:
        return False

    current_name = str(her_name_current or "").strip()
    if not current_name:
        return False
    mgr = sm.get(current_name)
    return _manager_has_nekopower_enabled(mgr) if mgr is not None else False


@router.get('/user_plugin/toolbar_plugins')
async def get_toolbar_plugins(
    locale: str | None = None,
    lanlan_name: str | None = None,
):
    """Return normalized plugin summaries for the compact chat toolbar without importing plugin code."""
    nekopower_enabled = await _is_nekopower_enabled_for_toolbar(lanlan_name)
    try:
        client = _get_http_client()
        user_plugin_base = await _resolve_user_plugin_base()
        params: dict[str, str] = {"summary": "true"}
        if isinstance(locale, str) and locale.strip():
            params["locale"] = locale.strip()
        r = await client.get(
            f"{user_plugin_base}/plugins",
            params=params,
            timeout=httpx.Timeout(3.5, connect=1.0),
        )
        if not r.is_success:
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_server_unavailable",
                    "nekopower_enabled": nekopower_enabled,
                    "plugins": [],
                    "error": f"user_plugin server responded {r.status_code}",
                },
                status_code=502,
            )
        payload = r.json()
        raw_plugins = payload.get("plugins") if isinstance(payload, Mapping) else None
        if not isinstance(raw_plugins, list):
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_server_unavailable",
                    "nekopower_enabled": nekopower_enabled,
                    "plugins": [],
                    "error": "user_plugin server returned unexpected payload",
                },
                status_code=502,
            )
        projected = [
            item
            for raw_plugin in raw_plugins
            if isinstance(raw_plugin, Mapping)
            and (item := toolbar_plugins.project_toolbar_plugin(raw_plugin)) is not None
        ]
        return {
            "success": True,
            "nekopower_enabled": nekopower_enabled,
            "plugins": projected,
        }
    except Exception as e:
        return JSONResponse(
            {
                "success": False,
                "code": "plugin_server_unavailable",
                "nekopower_enabled": nekopower_enabled,
                "plugins": [],
                "error": f"proxy error: {e}",
            },
            status_code=502,
        )


@router.post('/user_plugin/plugins/{plugin_id}/run/{entry_id}')
async def run_toolbar_plugin_entry(
    plugin_id: str,
    entry_id: str,
    request: Request,
):
    """Execute one zero-required-param toolbar quick action via the plugin server Run Protocol."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    if not toolbar_plugins.valid_toolbar_plugin_id(plugin_id) or not toolbar_plugins.valid_toolbar_entry_id(entry_id):
        return JSONResponse(
            {"success": False, "code": "invalid_identifier", "error": "Invalid plugin_id or entry_id"},
            status_code=400,
        )

    character_name = (request.query_params.get("lanlan_name") or "").strip() or None
    raw_body = await request.body()
    if raw_body:
        try:
            decoded = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            decoded = None
        if isinstance(decoded, Mapping):
            raw_character = decoded.get("lanlan_name")
            if isinstance(raw_character, str) and raw_character.strip():
                character_name = raw_character.strip()

    if not await _is_nekopower_enabled_for_toolbar(character_name):
        return JSONResponse(
            {"success": False, "code": "nekopower_disabled", "error": "NekoPower is currently disabled"},
            status_code=409,
        )

    from config import AUTOSTART_CSRF_TOKEN

    run_id: str | None = None
    run_status = "queued"
    try:
        client = _get_http_client()
        user_plugin_base = await _resolve_user_plugin_base()
        summary_resp = await client.get(
            f"{user_plugin_base}/plugins",
            params={"summary": "true"},
            timeout=httpx.Timeout(3.5, connect=1.0),
        )
        if not summary_resp.is_success:
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_server_unavailable",
                    "error": f"user_plugin server responded {summary_resp.status_code}",
                },
                status_code=502,
            )
        summary_payload = summary_resp.json()
        raw_plugins = summary_payload.get("plugins") if isinstance(summary_payload, Mapping) else None
        if not isinstance(raw_plugins, list):
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_server_unavailable",
                    "error": "user_plugin server returned unexpected payload",
                },
                status_code=502,
            )

        plugin_row = next(
            (
                row for row in raw_plugins
                if isinstance(row, Mapping) and str(row.get("id") or "").strip() == plugin_id
            ),
            None,
        )
        if plugin_row is None:
            return JSONResponse(
                {"success": False, "code": "plugin_not_found", "error": f"Plugin '{plugin_id}' was not found"},
                status_code=404,
            )

        plugin_status = str(plugin_row.get("status") or "stopped")
        if plugin_status in toolbar_plugins.TOOLBAR_ATTENTION_STATUSES:
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_needs_attention",
                    "status": plugin_status,
                    "error": f"Plugin '{plugin_id}' requires attention ({plugin_status})",
                },
                status_code=409,
            )
        if plugin_status not in toolbar_plugins.TOOLBAR_RUNNABLE_STATUSES:
            return JSONResponse(
                {
                    "success": False,
                    "code": "plugin_not_running",
                    "status": plugin_status,
                    "error": f"Plugin '{plugin_id}' is not running ({plugin_status})",
                },
                status_code=409,
            )

        toolbar = toolbar_plugins.normalize_toolbar_config(plugin_row.get("toolbar"))
        toolbar_entry_id = toolbar.get("entry_id") if toolbar else None
        raw_entries = plugin_row.get("entries")
        entry_row = (
            next(
                (
                    item for item in raw_entries
                    if isinstance(item, Mapping) and str(item.get("id") or "").strip() == entry_id
                ),
                None,
            )
            if isinstance(raw_entries, list)
            else None
        )
        if entry_row is None or not toolbar_plugins.is_toolbar_entry_eligible(
            entry_row, toolbar_entry_id=toolbar_entry_id
        ):
            return JSONResponse(
                {
                    "success": False,
                    "code": "entry_not_toolbar_eligible",
                    "error": f"Entry '{entry_id}' is not eligible for one-click toolbar execution",
                },
                status_code=403,
            )

        create_resp = await client.post(
            f"{user_plugin_base}/runs",
            json={"plugin_id": plugin_id, "entry_id": entry_id, "args": {}},
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(8.0, connect=1.0),
        )
        if not create_resp.is_success:
            err_code, err_msg = toolbar_plugins.extract_upstream_error(
                create_resp, default_code="run_create_failed"
            )
            out_status = create_resp.status_code if 400 <= create_resp.status_code < 500 else 502
            headers = {"X-Error-Code": err_code} if err_code else None
            return JSONResponse(
                {"success": False, "code": err_code, "error": err_msg},
                status_code=out_status,
                headers=headers,
            )

        create_payload = create_resp.json()
        run_id = str(create_payload.get("run_id") or "").strip() if isinstance(create_payload, Mapping) else ""
        if not run_id:
            return JSONResponse(
                {
                    "success": False,
                    "code": "run_create_failed",
                    "error": "user_plugin server did not return a run_id",
                },
                status_code=502,
            )
        run_status = str(create_payload.get("status") or "queued")
        run_record: Mapping[str, Any] | None = None
        quoted_run_id = quote(run_id, safe="")

        deadline = time.monotonic() + _TOOLBAR_RUN_POLL_TIMEOUT_S
        while run_status not in toolbar_plugins.TOOLBAR_RUN_TERMINAL_STATUSES:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(_TOOLBAR_RUN_POLL_INTERVAL_S, remaining))
            poll_remaining = deadline - time.monotonic()
            if poll_remaining <= 0:
                break
            try:
                poll_resp = await client.get(
                    f"{user_plugin_base}/runs/{quoted_run_id}",
                    timeout=httpx.Timeout(min(3.0, max(0.5, poll_remaining)), connect=1.0),
                )
            except httpx.TimeoutException:
                continue
            if poll_resp.is_success:
                poll_payload = poll_resp.json()
                if isinstance(poll_payload, Mapping):
                    run_record = poll_payload
                    run_status = str(poll_payload.get("status") or run_status)
            elif poll_resp.status_code == 404:
                return JSONResponse(
                    {
                        "success": False,
                        "run_id": run_id,
                        "code": "run_not_found",
                        "error": "Plugin run could not be found while polling",
                    },
                    status_code=502,
                )

        if run_status == "succeeded":
            export_payload: object = None
            try:
                export_resp = await client.get(
                    f"{user_plugin_base}/runs/{quoted_run_id}/export",
                    params={"limit": "20"},
                    timeout=httpx.Timeout(2.0, connect=1.0),
                )
                if export_resp.is_success:
                    export_payload = export_resp.json()
            except Exception:
                export_payload = None
            fallback_msg = run_record.get("message") if isinstance(run_record, Mapping) else None
            summary = toolbar_plugins.extract_run_export_summary(
                export_payload, fallback_message=fallback_msg
            )
            return JSONResponse(
                {"success": True, "run_id": run_id, "status": "succeeded", "summary": summary},
                status_code=200,
            )

        if run_status in toolbar_plugins.TOOLBAR_RUN_TERMINAL_STATUSES:
            if run_record is None:
                try:
                    detail_resp = await client.get(
                        f"{user_plugin_base}/runs/{quoted_run_id}",
                        timeout=httpx.Timeout(2.0, connect=1.0),
                    )
                    if detail_resp.is_success:
                        detail_payload = detail_resp.json()
                        if isinstance(detail_payload, Mapping):
                            run_record = detail_payload
                except Exception as detail_exc:
                    # Best-effort detail lookup for an already-terminal run; fall back to
                    # the generic run_<status> error payload below.
                    logger.debug(
                        "toolbar run terminal detail lookup failed: run_id=%s err=%s",
                        run_id,
                        detail_exc,
                    )
            err_code, err_msg = toolbar_plugins.extract_run_terminal_error(
                run_record, run_status=run_status
            )
            return JSONResponse(
                {
                    "success": False,
                    "run_id": run_id,
                    "status": run_status,
                    "code": err_code,
                    "error": err_msg,
                },
                status_code=502,
            )

        return JSONResponse(
            {"success": True, "run_id": run_id, "status": run_status, "pending": True},
            status_code=202,
        )
    except Exception as e:
        if run_id:
            return JSONResponse(
                {
                    "success": False,
                    "run_id": run_id,
                    "status": run_status,
                    "code": "run_status_unknown",
                    "outcome_unknown": True,
                    "error": f"Run '{run_id}' was created, but polling failed: {e}",
                },
                status_code=502,
            )
        return JSONResponse(
            {"success": False, "code": "plugin_server_unavailable", "error": f"proxy error: {e}"},
            status_code=502,
        )


@router.post('/user_plugin/plugins/{plugin_id}/toggle')
async def toggle_toolbar_plugin(
    plugin_id: str,
    request: Request,
    payload: dict = Body(...),
):
    """Start or stop a user plugin from the compact chat toolbar."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    if not toolbar_plugins.valid_toolbar_plugin_id(plugin_id):
        return JSONResponse(
            {"success": False, "code": "invalid_identifier", "error": "Invalid plugin_id"},
            status_code=400,
        )
    raw_enabled = payload.get("enabled")
    if not isinstance(raw_enabled, bool):
        return JSONResponse(
            {"success": False, "code": "invalid_enabled", "error": "Field 'enabled' must be a boolean"},
            status_code=400,
        )

    raw_character = payload.get("lanlan_name")
    character_name = (
        raw_character.strip()
        if isinstance(raw_character, str) and raw_character.strip()
        else (request.query_params.get("lanlan_name") or "").strip() or None
    )
    if not await _is_nekopower_enabled_for_toolbar(character_name):
        return JSONResponse(
            {"success": False, "code": "nekopower_disabled", "error": "NekoPower is currently disabled"},
            status_code=409,
        )

    from config import AUTOSTART_CSRF_TOKEN

    action = "start" if raw_enabled else "stop"
    try:
        client = _get_http_client()
        user_plugin_base = await _resolve_user_plugin_base()
        r = await client.post(
            f"{user_plugin_base}/plugin/{quote(plugin_id, safe='')}/{action}",
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(25.0, connect=1.0),
        )
        if not r.is_success:
            err_code, err_msg = toolbar_plugins.extract_upstream_error(
                r, default_code=f"plugin_{action}_failed"
            )
            out_status = r.status_code if 400 <= r.status_code < 500 else 502
            headers = {"X-Error-Code": err_code} if err_code else None
            return JSONResponse(
                {"success": False, "plugin_id": plugin_id, "code": err_code, "error": err_msg},
                status_code=out_status,
                headers=headers,
            )
        try:
            upstream_payload = r.json()
        except Exception:
            upstream_payload = {}
        reported_status = (
            upstream_payload.get("status")
            if isinstance(upstream_payload, Mapping)
            and upstream_payload.get("status") in {"running", "standby", "stopped"}
            else ("running" if raw_enabled else "stopped")
        )
        return JSONResponse(
            {
                "success": True,
                "plugin_id": plugin_id,
                "enabled": raw_enabled,
                "status": reported_status,
                "result": upstream_payload if isinstance(upstream_payload, Mapping) else {},
            },
            status_code=200,
        )
    except httpx.ReadTimeout as e:
        return JSONResponse(
            {
                "success": False,
                "plugin_id": plugin_id,
                "code": "plugin_toggle_timeout",
                "error": f"plugin {action} timed out: {e}",
            },
            status_code=504,
        )
    except Exception as e:
        return JSONResponse(
            {
                "success": False,
                "plugin_id": plugin_id,
                "code": "plugin_server_unavailable",
                "error": f"proxy error: {e}",
            },
            status_code=502,
        )


async def _proxy_browser_availability(upstream_path: str):
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}{upstream_path}", timeout=1.5)
        if not r.is_success:
            return JSONResponse({"ready": False, "reasons": [f"tool_server responded {r.status_code}"]}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"ready": False, "reasons": [f"proxy error: {e}"]}, status_code=502)


@router.get('/browser_use/availability')
async def proxy_browser_availability():
    return await _proxy_browser_availability('/browser_use/availability')


@router.get('/headless_browser/availability')
async def proxy_headless_browser_availability():
    return await _proxy_browser_availability('/headless_browser/availability')



@router.get('/tasks')
async def proxy_tasks():
    """Get all tasks from tool server via main_server proxy."""
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/tasks", timeout=2.5)
        if not r.is_success:
            return JSONResponse({"tasks": [], "error": f"tool_server responded {r.status_code}"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"tasks": [], "error": f"proxy error: {e}"}, status_code=502)



@router.get('/tasks/{task_id}')
async def proxy_task_detail(task_id: str):
    """Get specific task details from tool server via main_server proxy."""
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/tasks/{task_id}", timeout=1.5)
        if not r.is_success:
            return JSONResponse({"error": f"tool_server responded {r.status_code}"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"error": f"proxy error: {e}"}, status_code=502)


@router.post('/tasks/{task_id}/cancel')
async def proxy_task_cancel(task_id: str):
    """Cancel a specific task via tool server proxy."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(f"{TOOL_SERVER_BASE}/tasks/{task_id}/cancel", timeout=5.0)
        if not r.is_success:
            # Pass the tool server's status through (e.g. 404 task-not-found)
            # so the HUD can tell an orphan card from a proxy-layer failure.
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=r.status_code)
        return r.json()
    except httpx.ReadTimeout as e:
        # Timed out waiting for the response: the tool server received the
        # cancel but responded too slowly. 504 tells the HUD the request did
        # land, so its local terminal fallback is safe to apply.
        return JSONResponse({"success": False, "error": f"proxy timeout: {e}"}, status_code=504)
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Connect failure or connect/write/pool timeout: the request cannot
        # be proven to have reached the tool server.
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


_SELF_SETTINGS_TASK_ID_PREFIX = "self-settings:"


def _is_self_settings_task_id(task_id: object) -> bool:
    """Return whether ``task_id`` belongs to an in-process self_settings card."""
    try:
        from main_logic.self_settings import cards as self_settings_cards
        return bool(self_settings_cards.is_task_id(task_id))
    except ImportError:
        return isinstance(task_id, str) and task_id.startswith(_SELF_SETTINGS_TASK_ID_PREFIX)


def _waiting_self_settings_rows() -> list[dict]:
    """Return waiting self_settings card rows, or an empty list when unavailable."""
    try:
        from main_logic.self_settings import cards as self_settings_cards
    except ImportError:
        return []
    try:
        rows = self_settings_cards.waiting_rows()
        return list(rows) if rows else []
    except Exception as exc:
        logger.warning("[self_settings] failed to list waiting cards: %s", type(exc).__name__)
        return []


def _confirmation_managers():
    try:
        return get_session_manager()
    except RuntimeError:
        # Shared state is not published during early startup.
        return {}


def _is_any_agent_enabled() -> bool:
    """Return True if any live session manager has NekoPower (agent_enabled) enabled.

    Fails closed (returns True) when session state is empty or unreadable so
    ``/api/agent/questions`` preserves HTTP 502 on agent_server failure instead
    of returning a partial snapshot that could dismiss pending task questions.
    """
    try:
        sm = get_session_manager()
    except Exception:
        return True
    if not isinstance(sm, Mapping):
        return True
    try:
        managers = list(sm.values())
    except Exception:
        return True
    if not managers:
        return True
    for mgr in managers:
        flags = getattr(mgr, "agent_flags", None)
        if isinstance(flags, Mapping) and bool(flags.get("agent_enabled")):
            return True
        checker = getattr(mgr, "_is_agent_enabled", None)
        if callable(checker):
            try:
                if bool(checker()):
                    return True
            except Exception:
                return True
    return False


_ActionScope = Annotated[str, Header(alias="X-Neko-Action-Scope")]


@router.get('/questions')
async def proxy_questions(local_only: bool = False, action_scope: _ActionScope = ""):
    """Return what NekoPower commissions ask the user right now, for the chat window to show.

    A page that opens, or comes back after its connection was away, missed
    the questions put meanwhile; and a task agent's own task agent is not
    among the tasks of the HUD. Read from the agent process's
    ``/console/questions``; the in-process role confirmations and the cards of ``enable_nekopower`` and
    ``self_settings`` that wait are added, or a page that comes back would
    take them down. When ``local_only`` is true, return only those in-process
    cards without querying the agent process.
    """
    local_rows = nekopower_enable.waiting_rows() + _waiting_self_settings_rows()
    # Never use a public page stamp to select a role confirmation.
    if action_scope:
        local_rows += action_confirm.waiting_rows(_confirmation_managers(), action_scope=action_scope)
    if local_only:
        return {"questions": local_rows}

    agent_active = _is_any_agent_enabled()
    from config import AUTOSTART_CSRF_TOKEN

    try:
        client = _get_http_client()
        r = await client.get(
            f"{TOOL_SERVER_BASE}/console/questions",
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(5.0, connect=1.0),
        )
        if not r.is_success:
            if local_rows and not agent_active:
                return {"questions": local_rows, "agent_unreadable": True}
            return JSONResponse({"questions": [], "error": f"tool_server responded {r.status_code}"}, status_code=502)
        payload = r.json()
        resp: dict[str, Any] = {"questions": (payload.get("questions") or []) + local_rows}
        if payload.get("governance_unavailable"):
            resp["governance_unavailable"] = True
        return resp
    except Exception as e:
        if local_rows and not agent_active:
            return {"questions": local_rows, "agent_unreadable": True}
        return JSONResponse({"questions": [], "error": f"proxy error: {e}"}, status_code=502)


# The quick panel waits four seconds.
_FAMILIAR_COUNTS_DEADLINE_S = 3.5


@router.get('/familiars/counts')
async def proxy_familiar_counts():
    """Return how many task agents are at work and how many wait for the user, for the quick panel beside her.

    Read from the agent process as the NekoPower console reads them and
    counted as it counts (``familiar_counts``). No model is asked. The page
    asks only while the panel is open and NekoPower is on. Where anything
    could not be read, 502 and no numbers: a count that leaves some out
    would be taken for what is so. Both readings together are given less
    time than the page waits (``COUNTS_TIMEOUT_MS`` in
    ``static/avatar/avatar-ui-menu-power.js``), so that it is told.
    """
    from config import AUTOSTART_CSRF_TOKEN

    async def read(path: str, params: dict | None = None) -> dict:
        answer = await _get_http_client().get(
            f"{TOOL_SERVER_BASE}/console/{path}",
            params=params,
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(5.0, connect=1.0),
        )
        payload = answer.json() if answer.is_success else None
        if not isinstance(payload, dict):
            raise ValueError(f"tool_server responded {answer.status_code}")
        return payload

    try:
        async with asyncio.timeout(_FAMILIAR_COUNTS_DEADLINE_S):
            board = await read("board")
            waiting: list = []
            if familiar_counts.project_may_ask(board):
                waiting = (await read("commissions", {"status": "waiting_user"})).get("commissions") or []
        return {"success": True, **familiar_counts.count(board, waiting)}
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


async def _switch_nekopower_on(mgr, character: str) -> str:
    """Switch NekoPower on as the panel switch does (``post_agent_command``, ``set_agent_enabled``).

    The session's switches are written first and taken back if the command never
    reached the agent process; after a timeout of its answer they are left, as the
    panel switch leaves them. Returns "" once the agent process took it, else why
    not: "unreachable", "refused" or "unknown" (``ENABLE_FAILURE_REASONS``).
    """
    from utils.internal_http_client import InternalServiceSigningError

    mine = object()
    taken = True
    _unconfirmed.write(mgr, mine, {"agent_enabled": True, "user_plugin_enabled": True})
    try:
        r = await _get_http_client().post(
            f"{TOOL_SERVER_BASE}/agent/command",
            json={
                "request_id": f"enable-card-{uuid.uuid4().hex[:12]}",
                "command": "set_agent_enabled",
                "enabled": True,
                "lanlan_name": character,
            },
            headers=_launch_token_header(),
            timeout=8.0,
        )
        taken = r.is_success
        if taken and hasattr(r, "json"):
            payload = r.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("success"), bool):
                return "unknown"
            taken = payload["success"]
        return "" if taken else "refused"
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, InternalServiceSigningError):
        taken = False
        return "unreachable"
    except Exception as e:
        logger.warning("[%s] enable_nekopower: switching on not known to be taken: %s", character, type(e).__name__)
        return "unknown"
    finally:
        _unconfirmed.settle(mgr, mine, taken=taken)


async def _answer_enable_nekopower_card(task_id: str, payload: dict):
    """The user answered the card of ``enable_nekopower``; on "yes", NekoPower is switched on here."""
    character = nekopower_enable.character_of(task_id)
    mgr = get_session_manager().get(character) if character else None
    not_taken = JSONResponse({"success": False, "detail": {"code": "not_taken"}}, status_code=409)
    if mgr is None or not isinstance(payload, dict):
        return not_taken
    text = str(payload.get("text") or payload.get("note") or "")
    question_id = str(payload.get("question_id") or "")
    ticket = nekopower_enable.confirmation_ticket(character, question_id)
    revision = nekopower_enable.revision(character)
    outcome = await mgr.answer_enable_nekopower_card(
        question_id,
        choice=str(payload.get("choice") or ""),
        text=text,
    )
    if outcome == nekopower_enable.STALE:
        return not_taken
    if outcome == nekopower_enable.DECLINED_NOTE_LOST:
        return {"success": True, "outcome": nekopower_enable.DECLINED, "note_taken": False}
    if outcome == nekopower_enable.ACCEPTED:
        # Closing the question yields to other windows, commands and reloads.
        # No await separates the final check from writing the switches.
        if (get_session_manager().get(character) is not mgr
                or revision != nekopower_enable.revision(character)
                or (ticket is not None and not ticket.claim(question_id))):
            return not_taken
        failure = "unknown"
        try:
            _supersede_enable_cards(get_session_manager())
            applied = nekopower_enable.revision(character)
            # Enabling renews the provider session. Its receipt belongs to
            # this role and decision, not to that old provider connection.
            receipt = actions.capture(mgr, "enable_nekopower", scope="role", source="result")
            failure = await _switch_nekopower_on(mgr, character)
        finally:
            if ticket is not None:
                ticket.finish("failed" if failure else "done")

        def still_current():
            return (receipt.current() and get_session_manager().get(character) is mgr
                    and applied == nekopower_enable.revision(character))

        if still_current():
            # Managers offering an unbound legacy card have the original callback.
            options = {"still_current": still_current} if ticket is not None else {}
            mgr._fire_task(mgr.after_nekopower_enabled(failure, note=text, **options))
    return {"success": True, "outcome": outcome}


async def _answer_self_settings_card(task_id: str, payload: dict):
    """Handle an answer to an in-process self_settings confirmation card."""
    not_taken = JSONResponse({"success": False, "detail": {"code": "not_taken"}}, status_code=409)
    if not isinstance(payload, dict):
        return not_taken
    try:
        from main_logic.self_settings import cards as self_settings_cards
    except ImportError:
        return JSONResponse({"success": False, "detail": {"code": "not_found"}}, status_code=404)
    text = str(payload.get("text") or payload.get("note") or "")
    with prompt_character(self_settings_cards.character_of(task_id)):
        result = await self_settings_cards.answer_card(
            task_id,
            question_id=str(payload.get("question_id") or ""),
            choice=str(payload.get("choice") or ""),
            text=text,
            session_manager=get_session_manager(),
        )
    if not isinstance(result, dict):
        return not_taken
    status_code = result.get("status_code")
    if isinstance(status_code, int) and status_code >= 400:
        body = {k: v for k, v in result.items() if k != "status_code"}
        return JSONResponse(body, status_code=status_code)
    outcome = str(result.get("outcome") or "").strip().lower()
    detail = result.get("detail")
    code = str(
        result.get("code")
        or (detail.get("code") if isinstance(detail, dict) else "")
        or ""
    ).strip().lower()
    if result.get("success") is False:
        if code in {"not_found", "unknown_card"}:
            body = dict(result)
            body.setdefault("detail", {"code": code})
            return JSONResponse(body, status_code=404)
        body = dict(result)
        body.setdefault("detail", {"code": code or "not_taken"})
        return JSONResponse(body, status_code=409)
    if outcome == "stale":
        return not_taken
    body = {k: v for k, v in result.items() if k != "status_code"}
    body.setdefault("success", True)
    return body


@router.post('/commissions/{commission_id}/answer')
async def proxy_commission_answer(
    commission_id: str, payload: dict = Body(...), action_scope: _ActionScope = "",
):
    """Give the user's answer to a NekoPower commission that waits for one, as the console pages do.

    The chat window and the task HUD are pages of this server; the route
    that takes the answer is the agent process's
    ``/console/commissions/{id}/answer``, which asks for the token of this
    launch. What that route answers is passed back as it is: 409 with
    ``detail.code`` ``not_taken`` says the question was answered, withdrawn
    or replaced by another meanwhile. 502 says the answer never got there;
    504 that it was sent and nothing is known of what came of it.

    In-process cards (role confirmations, ``enable_nekopower`` and ``self_settings``) are no
    commissions: they are answered here, in this process.
    """
    if action_confirm.is_task_id(commission_id):
        result = await action_confirm.answer(
            commission_id, payload, _confirmation_managers(), action_scope=action_scope,
        )
        if result == "pending":
            # The user's answer is final. Only the task service can confirm
            # acceptance later, so the window must not offer a resubmission.
            return JSONResponse({"success": True, "applied": False, "pending": True}, status_code=202)
        if result in ("applied", "declined"):
            return {"success": True, "applied": result == "applied"}
        return JSONResponse(
            {"success": False, "detail": {"code": result}},
            status_code=504 if result == "unknown" else 409,
        )
    if nekopower_enable.is_task_id(commission_id):
        return await _answer_enable_nekopower_card(commission_id, payload)
    if _is_self_settings_task_id(commission_id):
        return await _answer_self_settings_card(commission_id, payload)

    from urllib.parse import quote

    from config import AUTOSTART_CSRF_TOKEN
    from utils.internal_http_client import InternalServiceSigningError

    try:
        client = _get_http_client()
        r = await client.post(
            f"{TOOL_SERVER_BASE}/console/commissions/{quote(commission_id, safe='')}/answer",
            json=payload,
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            # Taking an answer writes the ledger and may hand the task agent a sentence.
            timeout=httpx.Timeout(10.0, connect=1.0),
        )
        try:
            content = r.json()
        except ValueError:
            # Something else than the route answered. A refusal of the request (4xx) took
            # nothing; anything else leaves it open whether the answer was taken.
            unknown = not 400 <= r.status_code < 500
            return JSONResponse(
                {"success": False, "error": f"tool_server responded {r.status_code}"},
                status_code=504 if unknown else 502,
            )
        return JSONResponse(content, status_code=r.status_code)
    except (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.WriteError,
        httpx.WriteTimeout,
        httpx.LocalProtocolError,
        InternalServiceSigningError,
    ) as e:
        # It never reached the agent process, or not all of it: plainly not taken, and can be given again.
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)
    except Exception as e:
        # It was sent, and what came of it is not known (no answer in time, the connection
        # broke): it may have been taken all the same. 504 has the page read how things
        # stand before it says anything of it, and not offer to send it again meanwhile.
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=504)


async def _proxy_console_commission_post(
    commission_id: str, action: str, payload: dict, *, timeout_seconds: float
) -> JSONResponse:
    from urllib.parse import quote

    from config import AUTOSTART_CSRF_TOKEN
    from utils.internal_http_client import InternalServiceSigningError

    try:
        client = _get_http_client()
        r = await client.post(
            f"{TOOL_SERVER_BASE}/console/commissions/{quote(commission_id, safe='')}/{action}",
            json=payload,
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(timeout_seconds, connect=1.0),
        )
        try:
            content = r.json()
        except ValueError:
            unknown = not 400 <= r.status_code < 500
            return JSONResponse(
                {"success": False, "error": f"tool_server responded {r.status_code}"},
                status_code=504 if unknown else 502,
            )
        return JSONResponse(content, status_code=r.status_code)
    except (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.WriteError,
        httpx.WriteTimeout,
        httpx.LocalProtocolError,
        InternalServiceSigningError,
    ) as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=504)


@router.post('/commissions/{commission_id}/redirect')
async def proxy_commission_redirect(commission_id: str, payload: dict = Body(...)):
    """Soft-interrupt a working task agent and redirect it in the same hot session."""
    return await _proxy_console_commission_post(commission_id, "redirect", payload, timeout_seconds=10.0)


@router.post('/commissions/{commission_id}/ask_ephemeral')
async def proxy_commission_ask_ephemeral(commission_id: str, payload: dict = Body(...)):
    """Ask a zero-tool, non-persisted one-shot side question on an active commission."""
    return await _proxy_console_commission_post(commission_id, "ask_ephemeral", payload, timeout_seconds=65.0)


@router.post('/sessions/{session_id}/side_ask')
async def proxy_session_side_ask(session_id: str, payload: dict = Body(...)):
    """Ask a read-only side question against any active, idle, or archived session."""
    from urllib.parse import quote

    from config import AUTOSTART_CSRF_TOKEN
    from utils.internal_http_client import InternalServiceSigningError

    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(
            f"{TOOL_SERVER_BASE}/console/sessions/{quote(session_id, safe='')}/side_ask",
            json=payload or {},
            headers={"X-CSRF-Token": AUTOSTART_CSRF_TOKEN},
            timeout=httpx.Timeout(95.0, connect=1.0),
        )
        try:
            body = r.json()
        except ValueError:
            unknown = not 400 <= r.status_code < 500
            return JSONResponse(
                {"success": False, "error": f"tool_server responded {r.status_code}"},
                status_code=504 if unknown else 502,
            )
        return JSONResponse(body, status_code=r.status_code)
    except (
        httpx.ConnectError,
        httpx.ConnectTimeout,
        httpx.PoolTimeout,
        httpx.WriteError,
        httpx.WriteTimeout,
        httpx.LocalProtocolError,
        InternalServiceSigningError,
    ) as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)
    except httpx.ReadTimeout as e:
        return JSONResponse({"success": False, "error": f"proxy timeout: {e}"}, status_code=504)
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=504)


@router.get('/builtin/activity')
async def proxy_builtin_activity():
    """Which commission is using the keyboard and mouse or the browser right now; for the banner."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/builtin/activity", timeout=1.5)
        if not r.is_success:
            return JSONResponse({"activity": [], "error": f"tool_server responded {r.status_code}"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"activity": [], "error": f"proxy error: {e}"}, status_code=502)


@router.post('/builtin/stop')
async def proxy_builtin_stop(payload: dict = Body(default={})):
    """Stop the task that is using the keyboard and mouse or the browser: what Esc on the banner calls."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(f"{TOOL_SERVER_BASE}/builtin/stop", json=payload or {}, timeout=5.0)
        if not r.is_success:
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=r.status_code)
        return r.json()
    except httpx.ReadTimeout as e:
        # The request reached the tool server; stopping took longer than this waits.
        return JSONResponse({"success": False, "error": f"proxy timeout: {e}"}, status_code=504)
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


@router.get('/builtin/browser/settings')
async def proxy_get_browser_settings():
    """Which browser the browser tools use and how, with the browsers found on this computer."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.get(f"{TOOL_SERVER_BASE}/builtin/browser/settings", timeout=2.5)
        if not r.is_success:
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=502)
        return r.json()
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


@router.post('/builtin/browser/settings')
async def proxy_set_browser_settings(payload: dict = Body(...)):
    """Change which browser the browser tools use and how (own profile, or the browser in use)."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(f"{TOOL_SERVER_BASE}/builtin/browser/settings", json=payload, timeout=5.0)
        if not r.is_success:
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=r.status_code)
        return r.json()
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


@router.post('/builtin/browser/close')
async def proxy_close_browser():
    """Close the task agent's visible browser window (or detach when attached to the user's browser)."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(f"{TOOL_SERVER_BASE}/builtin/browser/close", timeout=10.0)
        if not r.is_success:
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=r.status_code)
        return r.json()
    except Exception as e:
        return JSONResponse({"success": False, "error": f"proxy error: {e}"}, status_code=502)


@router.post('/system_resume')
async def proxy_system_resume(payload: dict = Body(default={})):
    """Forward OS sleep/resume signal to the agent server and reset stale external HTTP pools."""
    from utils.http.external_client import areset_external_http_client

    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    agent_info: dict = {}
    try:
        client = _get_http_client()
        r = await client.post(f"{TOOL_SERVER_BASE}/nekopower/system_resume", json=payload or {}, timeout=3.0)
        if r.is_success:
            agent_info = r.json()
        else:
            agent_info = {"success": False, "status_code": r.status_code}
    except Exception as e:
        agent_info = {"success": False, "error": f"proxy error: {type(e).__name__}"}
    await areset_external_http_client()
    return {"success": True, "agent": agent_info}


@router.post('/admin/control')
async def proxy_admin_control(payload: dict = Body(...)):
    """Proxy admin control commands to tool server."""
    blocked = _remote_backend_block()
    if blocked is not None:
        return blocked
    try:
        client = _get_http_client()
        r = await client.post(
            f"{TOOL_SERVER_BASE}/admin/control", json=payload, headers=_launch_token_header(), timeout=5.0,
        )
        if not r.is_success:
            return JSONResponse({"success": False, "error": f"tool_server responded {r.status_code}"}, status_code=502)

        result = r.json()
        logger.info(f"Admin control result: {result}")
        return result

    except httpx.ReadTimeout as e:
        # Timed out waiting for the response: end_all keeps running to
        # completion on the tool server. 504 tells the HUD the request did
        # land, so its local terminal fallback is safe to apply.
        return JSONResponse({
            "success": False,
            "error": f"admin control timed out after forwarding: {str(e)}"
        }, status_code=504)
    except (httpx.ConnectError, httpx.TimeoutException) as e:
        # Connect failure or connect/write/pool timeout: the request cannot
        # be proven to have reached the tool server — nothing was cancelled.
        return JSONResponse({
            "success": False,
            "error": f"Failed to execute admin control: {str(e)}"
        }, status_code=500)
    except Exception as e:
        return JSONResponse({
            "success": False,
            "error": f"Failed to execute admin control: {str(e)}"
        }, status_code=500)


@internal_router.post("/internal/agent/side_answer")
async def internal_agent_side_answer(request: Request):
    """Run a silent, read-only body-side side-answer for cross-session ``ask_session('main')``.

    Strictly internal loopback service-to-service only (refuses browser headers and
    non-loopback peers). Produces zero TTS, zero chat-history writes, and zero memory writes.
    """
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        return JSONResponse({"ok": False, "reason": "untrusted_origin"}, status_code=403)
    client_host = getattr(getattr(request, "client", None), "host", "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost", "testclient"):
        return JSONResponse({"ok": False, "reason": "loopback_only"}, status_code=403)
    media_type = (
        request.headers.get("content-type", "")
        .split(";", 1)[0]
        .strip()
        .lower()
    )
    if media_type != "application/json":
        return JSONResponse({"ok": False, "reason": "json_required"}, status_code=415)
    try:
        payload = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "reason": "invalid_json"}, status_code=400)
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "reason": "invalid_payload"}, status_code=422)

    character_name = str(payload.get("lanlan_name") or "").strip()
    question = str(payload.get("question") or "").strip()
    caller_label = str(payload.get("caller_label") or "").strip()
    language = payload.get("language")
    if not character_name or not question:
        return JSONResponse({"ok": False, "reason": "missing_required_fields"}, status_code=422)

    from main_logic.proactive_chat.side_answer import run_main_side_answer

    result = await run_main_side_answer(
        character_name=character_name,
        question=question,
        caller_label=caller_label,
        language=str(language) if isinstance(language, str) and language.strip() else None,
        session_manager=get_session_manager(),
        config_manager=get_config_manager(),
    )
    return JSONResponse(result, status_code=200)
