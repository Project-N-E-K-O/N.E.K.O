"""Pass what the console pages ask of the task agents on to the agent process.

The console is served by this server and talks to it only. What it reads
and changes of the task agents (which runtime, permissions, the model's
window, the task agent space) lives in the agent process, whose routes for
it are ``/console/...`` (``app/agent_server/api_console.py``). This router
answers the same paths here and hands each request over, with the token of
this launch that those routes ask for.

Who may ask is decided here, where it is decided for the rest of the
console: a request that changes something passes
``require_plugin_token_mutation_access``, so it has to bring the token of
this launch, also from this computer and without an ``Origin``: what is
removed or allowed here is for the user to decide on the page. (A program
that asks for the token first is not kept out by that.) One that reads
passes the check the token bootstrap uses, so a page of another site cannot
read the user's rules or settings through this server. With the backend
deployed away from the user, task-agent mutations and ``nekopower-enable:``
stay blocked (501), as the agent there acts on the server's machine;
``self-settings:`` card answers, setting rollbacks and scoped backup cleanup
retries are intentionally exempted and forwarded to ``main_server``
(matching ``self_settings_router`` and ``agent_router``), still requiring
``require_plugin_token_mutation_access``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import quote

import httpx2 as httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from plugin.server.infrastructure.mutation_auth import (
    csrf_token,
    require_plugin_token_bootstrap_access,
    require_plugin_token_mutation_access,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/console", tags=["console"])

TOKEN_HEADER = "X-CSRF-Token"
# Removing dsh, or adding up what the directories hold, takes a moment.
_TIMEOUT = httpx.Timeout(30.0, connect=3.0)
_client: httpx.AsyncClient | None = None


def _agent_base() -> str:
    from config import TOOL_SERVER_PORT

    return f"http://127.0.0.1:{TOOL_SERVER_PORT}"


def _http() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        from utils.internal_http_client import internal_service_event_hooks

        # Loopback only: no proxy of the environment is to be asked.
        _client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            trust_env=False,
            event_hooks=internal_service_event_hooks(),
        )
    return _client


async def close_console_proxy() -> None:
    """Close the connection pools to the agent process; called when this server shuts down."""
    global _client, _stream_client
    client, _client = _client, None
    if client is not None and not client.is_closed:
        await client.aclose()
    streams, _stream_client = _stream_client, None
    if streams is not None and not streams.is_closed:
        await streams.aclose()


def _remote() -> bool:
    from utils.deployment import is_remote_backend_deployment

    return is_remote_backend_deployment()


# Routes that wait for the user or for a model: the folder dialog is open
# for up to two minutes (``utils.native_directory``), a draft is given 45
# seconds (``nekopower.host.drafts``).
_SLOW = {
    "space/pick-directory": httpx.Timeout(135.0, connect=3.0),
    "space/tidy": httpx.Timeout(120.0, connect=3.0),
    "familiars/draft": httpx.Timeout(60.0, connect=3.0),
    "storage/work-dirs/clean": httpx.Timeout(120.0, connect=3.0),
    "storage/worktrees/clean": httpx.Timeout(120.0, connect=3.0),
    "storage/transcripts/clean": httpx.Timeout(120.0, connect=3.0),
}
_SLOW_SUFFIXES: tuple[tuple[str, httpx.Timeout], ...] = (
    ("/ask_ephemeral", httpx.Timeout(70.0, connect=3.0)),
    ("/land", httpx.Timeout(90.0, connect=3.0)),
    # What is new of a session of another program is read before the user's word goes to it.
    ("/commissions", httpx.Timeout(150.0, connect=3.0)),
    # One that goes on with a session of another program is renamed there too, and that may have to be started first.
    ("/rename", httpx.Timeout(180.0, connect=3.0)),
)
# Reading a session of another program, or doing something with one, may have that program started first.
# (A session is read for up to five minutes: ``AcpTalk.loaded``.)
_OUTSIDE = httpx.Timeout(330.0, connect=3.0)


def _console_url(path: str) -> str:
    """Return the agent process's address of a console route; 404 for a path that is none.

    ``path`` arrives decoded, so ``..%2F`` is ``../`` by now, and what is
    sent on is folded by the client: a segment that climbs out would
    reach any other route of the agent process with this server's token.
    Each segment is sent on encoded, and none of them is empty, ``.`` or
    ``..`` or holds a backslash or a control character.
    """
    segments = path.split("/")
    if any(
        segment in ("", ".", "..") or "\\" in segment or any(ord(char) < 0x20 for char in segment)
        for segment in segments
    ):
        raise HTTPException(404, {"code": "not_found"})
    url = httpx.URL(f"{_agent_base()}/console/" + "/".join(quote(segment, safe="") for segment in segments))
    if not url.path.startswith("/console/"):
        raise HTTPException(404, {"code": "not_found"})
    return str(url)


# A PDF is drawn by the browser's own viewer, also under the headers below.
_ALLOWED_BINARY_MEDIA_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif", "application/pdf"}
)


def _is_binary_artifact_path(path: str) -> bool:
    """Return True strictly for ``commissions/<id>/artifacts/<artifact_id>/content``."""
    segments = path.split("/")
    return (
        len(segments) == 5
        and segments[0] == "commissions"
        and segments[2] == "artifacts"
        and segments[4] == "content"
        and bool(segments[1])
        and bool(segments[3])
    )


def _normalize_content_type(raw: str | None) -> str:
    return str(raw or "").split(";", 1)[0].strip().lower()


async def _forward_binary(request: Request, path: str) -> Response:
    """Stream a validated raster image or PDF artifact from the agent process.

    Enforces a strict raster-image and PDF MIME allowlist (blocking SVG/HTML/script
    responses) and attaches ``X-Content-Type-Options: nosniff`` plus sandbox CSP.
    """
    url = _console_url(path)
    client = _http()
    req = client.build_request(
        "GET",
        url,
        params=list(request.query_params.multi_items()),
        headers={TOKEN_HEADER: csrf_token()},
    )
    try:
        answer = await client.send(req, stream=True)
    except httpx.HTTPError as exc:
        logger.warning("the agent process did not answer a console binary request (exc_type=%s)", type(exc).__name__)
        raise HTTPException(502, {"code": "agent_unreachable"}) from None

    if answer.status_code >= 400:
        try:
            raw_err = await answer.aread()
        except httpx.HTTPError:
            raise HTTPException(502, {"code": "agent_unreachable"}) from None
        finally:
            await answer.aclose()
        try:
            import json as _json

            content = _json.loads(raw_err.decode("utf-8")) if raw_err else {}
        except ValueError:
            raise HTTPException(502, {"code": "agent_unreachable"}) from None
        return JSONResponse(content, status_code=answer.status_code)

    media_type = _normalize_content_type(answer.headers.get("content-type"))
    if media_type not in _ALLOWED_BINARY_MEDIA_TYPES:
        await answer.aclose()
        raise HTTPException(502, {"code": "unsupported_media_type"})

    headers: dict[str, str] = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, max-age=300",
    }
    raw_disposition = answer.headers.get("content-disposition") or ""
    if raw_disposition and raw_disposition.isascii() and "\r" not in raw_disposition and "\n" not in raw_disposition:
        headers["Content-Disposition"] = raw_disposition

    async def _iter_stream():
        try:
            async for chunk in answer.aiter_bytes():
                yield chunk
        finally:
            await answer.aclose()

    return StreamingResponse(
        _iter_stream(),
        status_code=answer.status_code,
        media_type=media_type,
        headers=headers,
    )


async def _forward(request: Request, path: str) -> Response:
    if request.method == "GET" and _is_binary_artifact_path(path):
        return await _forward_binary(request, path)
    url = _console_url(path)
    options: dict[str, Any] = {"params": list(request.query_params.multi_items()), "headers": {TOKEN_HEADER: csrf_token()}}
    if path in _SLOW:
        options["timeout"] = _SLOW[path]
    elif request.method != "GET" and (path.startswith("outside/") or (path.startswith("runtimes/") and "/accounts" in path)):
        # (Changing an account waits for what is being read of its sessions.)
        options["timeout"] = _OUTSIDE
    else:
        for suffix, timeout in _SLOW_SUFFIXES:
            if path.endswith(suffix):
                options["timeout"] = timeout
                break
    if request.method != "GET":
        body = await request.body()
        if body:
            options["content"] = body
            options["headers"]["Content-Type"] = "application/json"
    try:
        answer = await _http().request(request.method, url, **options)
    except httpx.HTTPError as exc:
        logger.warning("the agent process did not answer a console request (exc_type=%s)", type(exc).__name__)
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    try:
        content = answer.json()
    except ValueError:
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    return JSONResponse(content, status_code=answer.status_code)


def _main_base() -> str:
    from config import MAIN_SERVER_PORT

    return f"http://127.0.0.1:{MAIN_SERVER_PORT}"


_SELF_SETTINGS_CARD_PREFIX = "self-settings:"
_MAIN_LOCAL_CARD_PREFIXES = (_SELF_SETTINGS_CARD_PREFIX, "nekopower-enable:")


def _safe_segment(segment: str) -> str:
    """Validate one path segment against traversal, slashes, and control characters."""
    if (
        segment in ("", ".", "..")
        or "/" in segment
        or "\\" in segment
        or any(ord(char) < 0x20 for char in segment)
    ):
        raise HTTPException(404, {"code": "not_found"})
    return quote(segment, safe="")


def _main_headers(main_base: str) -> dict[str, str]:
    return {
        TOKEN_HEADER: csrf_token(),
        "Referer": f"{main_base}/",
    }


async def _forward_main(request: Request, main_path: str) -> JSONResponse:
    """Forward a console request directly to main_server, preserving status and JSON."""
    main_base = _main_base()
    url = f"{main_base}{main_path}"
    options: dict[str, Any] = {
        "params": list(request.query_params.multi_items()),
        "headers": _main_headers(main_base),
    }
    if request.method != "GET":
        body = await request.body()
        if body:
            options["content"] = body
            options["headers"]["Content-Type"] = "application/json"
    try:
        answer = await _http().request(request.method, url, **options)
    except httpx.HTTPError as exc:
        logger.warning("the main server did not answer a console request (exc_type=%s)", type(exc).__name__)
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    try:
        content = answer.json()
    except ValueError:
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    return JSONResponse(content, status_code=answer.status_code)


@router.get("/self-settings/changes", dependencies=[Depends(require_plugin_token_bootstrap_access)])
async def list_self_settings_changes(request: Request) -> JSONResponse:
    """Read the self-settings change ledger directly from main_server."""
    return await _forward_main(request, "/api/self-settings/changes")


@router.post("/self-settings/changes/{change_id}/retry-backup-cleanup", dependencies=[Depends(require_plugin_token_mutation_access)])
async def retry_self_settings_backup_cleanup(request: Request, change_id: str) -> JSONResponse:
    """Retry only the recovery backups selected by the original change on main_server."""
    encoded_id = _safe_segment(change_id)
    return await _forward_main(request, f"/api/self-settings/changes/{encoded_id}/retry-backup-cleanup")


@router.post("/self-settings/changes/{change_id}/rollback", dependencies=[Depends(require_plugin_token_mutation_access)])
async def rollback_self_settings_change(request: Request, change_id: str) -> JSONResponse:
    """Roll back a self-settings change on main_server, preserving 409 drift JSON."""
    encoded_id = _safe_segment(change_id)
    return await _forward_main(request, f"/api/self-settings/changes/{encoded_id}/rollback")


_QUESTIONS_TIMEOUT = httpx.Timeout(5.0, connect=1.0)


@router.get("/questions", dependencies=[Depends(require_plugin_token_bootstrap_access)])
async def read_console_questions(request: Request) -> JSONResponse:
    """Merge waiting task-agent questions with main_server local cards (self_settings, enable_nekopower)."""
    query_params = list(request.query_params.multi_items())

    async def _read_agent() -> tuple[list[dict[str, Any]] | None, int | None, Any]:
        try:
            answer = await _http().get(
                _console_url("questions"),
                params=query_params,
                headers={TOKEN_HEADER: csrf_token()},
                timeout=_QUESTIONS_TIMEOUT,
            )
            parsed = answer.json()
            if answer.is_success and isinstance(parsed, dict):
                return list(parsed.get("questions") or []), None, None
            return None, answer.status_code, parsed
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("the agent process did not answer /console/questions (exc_type=%s)", type(exc).__name__)
            return None, None, None

    async def _read_main() -> list[dict[str, Any]] | None:
        try:
            main_base = _main_base()
            local_answer = await _http().get(
                f"{main_base}/api/agent/questions",
                params={"local_only": "1"},
                headers=_main_headers(main_base),
                timeout=_QUESTIONS_TIMEOUT,
            )
            local_parsed = local_answer.json()
            if local_answer.is_success and isinstance(local_parsed, dict):
                return list(local_parsed.get("questions") or [])
            return None
        except (httpx.HTTPError, ValueError) as exc:
            logger.debug("main_server local questions unavailable (exc_type=%s)", type(exc).__name__)
            return None

    (agent_questions, agent_status, agent_content), main_questions = await asyncio.gather(
        _read_agent(),
        _read_main(),
    )

    if agent_questions is None and main_questions is None:
        if agent_status is not None and agent_content is not None:
            return JSONResponse(agent_content, status_code=agent_status)
        raise HTTPException(502, {"code": "agent_unreachable"})

    merged: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in (agent_questions or []) + (main_questions or []):
        if not isinstance(row, dict):
            continue
        tid = str(row.get("task_id") or "")
        question = row.get("question")
        qid = str(question.get("id") or "") if isinstance(question, dict) else ""
        key = (tid, qid)
        if key in seen:
            continue
        seen.add(key)
        merged.append(row)
    payload: dict[str, Any] = {"questions": merged}
    if agent_questions is None:
        payload["agent_unreadable"] = True
    return JSONResponse(payload, status_code=200)


@router.post("/commissions/{commission_id}/answer", dependencies=[Depends(require_plugin_token_mutation_access)])
async def answer_console_commission(request: Request, commission_id: str) -> JSONResponse:
    """Route main_server local cards to main_server and task-agent commissions to agent_server."""
    if commission_id.startswith(_SELF_SETTINGS_CARD_PREFIX):
        encoded_id = _safe_segment(commission_id)
        return await _forward_main(request, f"/api/agent/commissions/{encoded_id}/answer")
    if _remote():
        raise HTTPException(501, {"code": "remote_backend"})
    if commission_id.startswith(_MAIN_LOCAL_CARD_PREFIXES):
        encoded_id = _safe_segment(commission_id)
        return await _forward_main(request, f"/api/agent/commissions/{encoded_id}/answer")
    _safe_segment(commission_id)
    return await _forward(request, f"commissions/{commission_id}/answer")


# The keys of the switches a console page may set besides the one for all of
# it. The plugins' switch is not among them: it follows the one for all.
_SWITCH_KEYS = frozenset({"computer_use_enabled", "browser_use_enabled", "headless_browser_enabled"})
# Not a capability: whether the main page shows the task HUD (``app.agent_task_hud``).
_TASK_HUD_KEY = "task_hud_visible"


@router.post("/switch", dependencies=[Depends(require_plugin_token_mutation_access)])
async def set_switch(request: Request) -> JSONResponse:
    """Switch NekoPower on or off, one of the two device switches, or the task HUD.

    ``{"enabled": bool}`` for all of it; ``{"key": ..., "value": bool}``
    for the keyboard and mouse, the browser, or whether the main page shows
    the task HUD (``task_hud_visible``). Passed to the main server's
    command route, which keeps its sessions in step and passes it on to the
    agent process; nothing else of that route is reachable from here.
    """
    if _remote():
        raise HTTPException(501, {"code": "remote_backend"})
    try:
        payload = await request.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(400, {"code": "bad_switch"})
    # One or the other, and nothing beside it: what is sent on is built here.
    if set(payload) == {"enabled"} and isinstance(payload["enabled"], bool):
        command: dict[str, Any] = {"command": "set_agent_enabled", "enabled": payload["enabled"]}
    elif (
        set(payload) == {"key", "value"}
        and isinstance(payload["key"], str)
        and payload["key"] in _SWITCH_KEYS | {_TASK_HUD_KEY}
        and isinstance(payload["value"], bool)
    ):
        if payload["key"] == _TASK_HUD_KEY:
            command = {"command": "set_task_hud_visible", "value": payload["value"]}
        else:
            command = {"command": "set_flag", "key": payload["key"], "value": payload["value"]}
    else:
        raise HTTPException(400, {"code": "bad_switch"})
    try:
        main_base = _main_base()
        answer = await _http().post(
            f"{main_base}/api/agent/command",
            json=command,
            headers={
                TOKEN_HEADER: csrf_token(),
                "Referer": f"{main_base}/",
            },
        )
        content = answer.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("the main server did not answer a switch (exc_type=%s)", type(exc).__name__)
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    if not answer.is_success or not isinstance(content, dict) or content.get("success") is not True:
        raise HTTPException(502, {"code": "switch_failed"})
    return JSONResponse({"success": True})


async def archive_familiar_project(project: str) -> tuple[bool, str]:
    """Archive a project of the task agent space, as the console's archive button does; returns (archived, why not).

    For the plugin workbench, when the last plugin bound to that project is
    removed from it (``routes/plugin_projects.py``). The same route of the
    agent process as the button (``/console/space/projects/archive``),
    with this launch's token; what is in the project stays (it is put
    away, not removed), and a project something is at work in is left as
    it is (``project_busy``). Never raises.
    """
    if _remote():
        return False, "remote_backend"
    try:
        answer = await _http().post(
            _console_url("space/projects/archive"), json={"project": project}, headers={TOKEN_HEADER: csrf_token()}
        )
        content = answer.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("the agent process did not answer archiving a project (exc_type=%s)", type(exc).__name__)
        return False, "agent_unreachable"
    if answer.is_success and isinstance(content, dict) and content.get("success") is True:
        return True, ""
    detail = content.get("detail") if isinstance(content, dict) else None
    code = detail.get("code") if isinstance(detail, dict) else None
    return False, str(code or f"http_{answer.status_code}")


# What is pushed of the journals (``/console/stream``) is passed on as it comes, for as long as
# the page is there: no time is set for reading it. The agent process sends a line every 15
# seconds while it has nothing to tell; nothing for three of those, and it is taken for gone
# (closed here, and the browser connects anew).
_STREAM_TIMEOUT = httpx.Timeout(None, connect=3.0)
_STREAM_SILENCE_SECONDS = 45.0
_EVENT_STREAM = "text/event-stream"


def _last_event_id(raw: str | None) -> str | None:
    """The number a browser says it had last, as it is passed on: digits alone, or nothing."""
    said = (raw or "").strip()
    return said if said and said.isascii() and said.isdigit() and len(said) <= 19 else None


_stream_client: httpx.AsyncClient | None = None


def _stream_http() -> httpx.AsyncClient:
    """Connections for the stream alone: one held open for long takes none another console request waits for."""
    global _stream_client
    if _stream_client is None or _stream_client.is_closed:
        from utils.internal_http_client import internal_service_event_hooks

        _stream_client = httpx.AsyncClient(
            timeout=_STREAM_TIMEOUT,
            trust_env=False,
            event_hooks=internal_service_event_hooks(),
        )
    return _stream_client


class _ClosingStream(StreamingResponse):
    """A stream that closes what it passes on however it ends: also where the page went before its first piece
    was asked for (a generator never begun runs no ``finally`` of its own, and the server does not close it)."""

    def __init__(self, content: Any, *, close: Any, **more: Any) -> None:
        super().__init__(content, **more)
        self._close = close

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._close()


@router.get("/stream", dependencies=[Depends(require_plugin_token_bootstrap_access)])
async def stream_console(request: Request) -> Response:
    """Pass on what the agent process pushes of the journals and the sessions, a piece as it comes.

    Not through ``_forward``, which reads an answer whole and takes it for
    JSON: this answer does not end. Only an event stream is passed on; any
    other answer is an agent that cannot be reached, as is one that says
    nothing for ``_STREAM_SILENCE_SECONDS``. ``Last-Event-ID``, which the
    browser sends as it connects anew, goes on with it: without it the
    agent process would not know where to go on from. The page gone, the
    connection to the agent process is closed; that one gone, so is this.
    A read: passed on with the backend away from the user too.
    """
    client = _stream_http()
    headers = {TOKEN_HEADER: csrf_token(), "Accept": _EVENT_STREAM}
    last = _last_event_id(request.headers.get("last-event-id"))
    if last is not None:
        headers["Last-Event-ID"] = last
    asked = client.build_request(
        "GET",
        _console_url("stream"),
        params=list(request.query_params.multi_items()),
        headers=headers,
        timeout=_STREAM_TIMEOUT,
    )
    try:
        # Its first line is waited for no longer than any line after it.
        answer = await asyncio.wait_for(client.send(asked, stream=True), _STREAM_SILENCE_SECONDS)
    except (httpx.HTTPError, asyncio.TimeoutError) as exc:
        logger.warning("the agent process did not answer the console stream (exc_type=%s)", type(exc).__name__)
        raise HTTPException(502, {"code": "agent_unreachable"}) from None
    if answer.status_code >= 400:
        try:
            raw = await asyncio.wait_for(answer.aread(), _STREAM_SILENCE_SECONDS)
        except (httpx.HTTPError, asyncio.TimeoutError):
            raise HTTPException(502, {"code": "agent_unreachable"}) from None
        finally:
            await answer.aclose()
        try:
            import json as _json

            content = _json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise HTTPException(502, {"code": "agent_unreachable"}) from None
        return JSONResponse(content, status_code=answer.status_code)
    if _normalize_content_type(answer.headers.get("content-type")) != _EVENT_STREAM:
        await answer.aclose()
        raise HTTPException(502, {"code": "agent_unreachable"})

    async def relay():
        pieces = answer.aiter_raw()
        try:
            while True:
                try:
                    piece = await asyncio.wait_for(pieces.__anext__(), _STREAM_SILENCE_SECONDS)
                except (StopAsyncIteration, asyncio.TimeoutError, httpx.HTTPError):
                    return
                yield piece
        finally:
            await answer.aclose()

    return _ClosingStream(
        relay(),
        close=answer.aclose,
        media_type=_EVENT_STREAM,
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/{path:path}", dependencies=[Depends(require_plugin_token_bootstrap_access)])
async def read_console(request: Request, path: str) -> Response:
    """Read something of the task agents for a console page."""
    if _remote() and (path == "outside" or path.startswith("outside/")):
        # What the account the server runs as has in other programs: that is not the user's who looks on from elsewhere.
        raise HTTPException(501, {"code": "remote_backend"})
    return await _forward(request, path)


@router.api_route(
    "/{path:path}",
    methods=["POST", "PUT", "PATCH", "DELETE"],
    dependencies=[Depends(require_plugin_token_mutation_access)],
)
async def change_console(request: Request, path: str) -> JSONResponse:
    """Change something of the task agents for a console page."""
    if _remote():
        raise HTTPException(501, {"code": "remote_backend"})
    return await _forward(request, path)
