"""Market bridge local token/task helpers, catalog/authenticated proxies, and confirmation builders."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Literal
from urllib.parse import quote, urlparse, urlencode
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, Response
from plugin.server.application.install_source import LockEntry, SourceDetailMarket
from plugin.server.infrastructure.package_sources import DownloadPreferences

if TYPE_CHECKING:
    import httpx
    from .market_bridge import MarketInstallRequest, MarketManualTakeoverConfirmationResponse, MarketOverrideConfirmationResponse

def _inspect_package_sync(package_path: Path):
    from plugin.neko_plugin_cli.public import inspect_package

    return inspect_package(package_path)


async def _warm_package_routes(url: str, preferences: DownloadPreferences) -> None:
    """Pre-connect every origin the download's opening race will reach.

    That is each route the race opens first and, for a direct route, the
    asset host GitHub redirects to.
    """
    from . import market_bridge as _mb
    if not _mb.is_github_release(url):
        return
    candidates = _mb.download_candidates(url, preferences)
    await _mb.warm_package_connections(_mb.warmup_urls(candidates[:_mb.RACE_WIDTH]))


async def _cancel_and_wait(task_or_tasks: asyncio.Task[Any] | Iterable[asyncio.Task[Any]]) -> None:
    """Cancel tasks and await their cleanup before proceeding."""
    from . import market_bridge as _mb
    tasks = [task_or_tasks] if isinstance(task_or_tasks, _mb.asyncio.Task) else list(task_or_tasks)
    for task in tasks:
        task.cancel()
    await _mb.asyncio.gather(*tasks, return_exceptions=True)


def _normalize_required_sha256(value: str | None) -> str:
    """Normalize Market package hash; Market installs must never skip it."""

    raw = (value or "").strip().lower()
    if (
        not raw
        or raw == "0" * 64
        or len(raw) != 64
        or not all(c in "0123456789abcdef" for c in raw)
    ):
        raise ValueError(
            "package_sha256 is required for Market install and must be a "
            "64-character lowercase/uppercase hex SHA256 digest"
        )
    return raw


def get_bridge_token() -> str:
    """Get the current bridge token for URI-scheme handlers."""
    from . import market_bridge as _mb
    return _mb._BRIDGE_TOKEN


def _main_server_port() -> int:
    """Return main service runtime ports dynamically from config.MAIN_SERVER_PORT.

    Launchers switch this value to fallback ports after conflicts; import config
    to read current values rather than freeze them at module import.
    """

    try:
        import config

        return int(config.MAIN_SERVER_PORT)
    except Exception:  # pragma: no cover - Prevent config errors crashing bridge file writes.
        return 48911


def _is_loopback_host(host: str) -> bool:
    normalized = host.strip().strip("[]").lower()
    return normalized in {"localhost", "127.0.0.1", "::1"}


def market_uses_environment_proxy(url: str) -> bool:
    """Route the configured market through environment proxies only when public.

    Loopback HTTP, ``localhost`` and non-global IP literals (a self-hosted LAN
    or CGNAT/VPN market addressed by IP) stay direct. Host names such as
    ``nas.local`` are not resolved here; route them with ``NO_PROXY``.
    Publication and subscription download share this one rule.
    """
    from . import market_bridge as _mb
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").strip("[]").lower().rstrip(".")
    if parsed.scheme != "https" or not host:
        return False
    if _mb._is_loopback_host(host) or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    # ``is_global`` also excludes shared CGNAT space (100.64/10, e.g. Tailscale).
    return address.is_global


def market_client_options(url: str) -> dict[str, Any]:
    """HTTPX options for one market hop: proxies only for public markets.

    ``trust_env=False`` bypasses proxies but would also drop the user's
    ``SSL_CERT_FILE``/``SSL_CERT_DIR`` trust for a self-hosted HTTPS market,
    so a direct hop keeps that certificate configuration explicitly.
    """
    from . import market_bridge as _mb
    if _mb.market_uses_environment_proxy(url):
        return {"trust_env": True}
    try:
        secure = urlparse(url).scheme == "https"
    except ValueError:
        secure = False
    if not secure:
        # Plain loopback HTTP has no TLS; never fail it on a CA setting.
        return {"trust_env": False}
    import httpx

    return {"trust_env": False, "verify": httpx.create_ssl_context(trust_env=True)}


def _is_local_bridge_origin(origin: str, expected_ports: set[int]) -> bool:
    from . import market_bridge as _mb
    try:
        parsed = urlparse(origin)
        port = parsed.port or 80
    except ValueError:
        return False
    if parsed.scheme != "http" or not parsed.hostname or not _mb._is_loopback_host(parsed.hostname):
        return False
    if parsed.username or parsed.password or parsed.path not in ("", "/"):
        return False
    if parsed.params or parsed.query or parsed.fragment:
        return False
    return port in expected_ports


def _require_local_bridge_token_access(request: Request) -> None:
    """Allow bridge-token only to the local plugin-manager origin.

    Remote Market origins are intentionally excluded here even when CORS trusts
    them; remote pages must pair through /token-exchange instead.

    The manager page is served by Main (packaged) or by this server
    directly; a POST carries its Origin, so the origin may be Main's port or
    the port this request reached. The Vite dev server (5173) is not trusted:
    its proxy rewrites the Origin of the requests it forwards to the backend's
    own, so any other page on that port is still refused.
    """
    from . import market_bridge as _mb

    if request.scope.get("neko.market_remote_authorized") or _mb.has_forwarding_metadata(request.headers):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")

    host_header = request.headers.get("host", "")
    try:
        parsed_host = urlparse(f"//{host_header}")
        host = parsed_host.hostname or ""
        request_port = parsed_host.port or 80
    except ValueError:
        host = ""
        request_port = 0
    client_host = request.client.host if request.client else ""
    if not _mb._is_loopback_host(client_host) or not _mb._is_loopback_host(host):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")

    origin = request.headers.get("origin")
    expected_ports = {request_port, _mb._main_server_port()}
    if origin and not _mb._is_local_bridge_origin(origin, expected_ports):
        raise HTTPException(status_code=403, detail="仅允许本地同源访问")


def write_bridge_token_file(directory: Path) -> Path:
    """Write bridge tokens to files for external-process access."""
    from . import market_bridge as _mb
    directory.mkdir(parents=True, exist_ok=True)
    token_file = directory / "bridge.json"
    one_time_code = _mb._issue_one_time_code()
    token_file.write_text(
        json.dumps(
            {
                "token": _mb._BRIDGE_TOKEN,
                "port": _mb._main_server_port(),
                "one_time_code": one_time_code,
                "one_time_code_expires_in": _mb._ONE_TIME_CODE_TTL_SECONDS,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    try:
        token_file.chmod(0o600)
    except OSError as exc:
        _mb.logger.warning("Failed to tighten bridge token file permissions: {}", exc)
    _mb.logger.info("Bridge token written to {}", token_file)
    return token_file


def _issue_one_time_code() -> str:
    from . import market_bridge as _mb
    _mb._cleanup_one_time_codes()
    code = secrets.token_urlsafe(18)
    _mb._ONE_TIME_CODES[code] = _mb.time.time() + _mb._ONE_TIME_CODE_TTL_SECONDS
    return code


def _cleanup_one_time_codes(now: float | None = None) -> None:
    from . import market_bridge as _mb
    current = _mb.time.time() if now is None else now
    expired = [code for code, expires_at in _mb._ONE_TIME_CODES.items() if expires_at <= current]
    for code in expired:
        _mb._ONE_TIME_CODES.pop(code, None)


def _consume_one_time_code(code: str) -> bool:
    from . import market_bridge as _mb
    now = _mb.time.time()
    _mb._cleanup_one_time_codes(now)
    # compare_digest rejects non-ASCII str; compare bytes so a crafted code
    # gets a 403 instead of a 500. A lone surrogate cannot be encoded.
    try:
        supplied = code.encode("utf-8")
    except UnicodeEncodeError:
        return False
    for stored_code, expires_at in list(_mb._ONE_TIME_CODES.items()):
        if expires_at > now and secrets.compare_digest(stored_code.encode("utf-8"), supplied):
            _mb._ONE_TIME_CODES.pop(stored_code, None)
            return True
    return False


def _is_task_running(task_id: str, task: Mapping[str, Any]) -> bool:
    from . import market_bridge as _mb
    worker = _mb._task_workers.get(task_id)
    if worker is not None and callable(getattr(worker, "done", None)):
        return not worker.done()
    return task.get("completed_at") is None


def _cleanup_tasks() -> None:
    from . import market_bridge as _mb
    now = _mb.time.time()
    expired = [
        task_id
        for task_id, task in _mb._tasks.items()
        if not _mb._is_task_running(task_id, task)
        and now - float(task.get("completed_at") or task.get("created_at") or 0) > _mb._TASK_TTL_SECONDS
    ]
    for task_id in expired:
        _mb._tasks.pop(task_id, None)
        _mb._task_workers.pop(task_id, None)

    if len(_mb._tasks) <= _mb._TASK_MAX_ENTRIES:
        return
    overflow = len(_mb._tasks) - _mb._TASK_MAX_ENTRIES
    terminal = [
        item for item in _mb._tasks.items()
        if not _mb._is_task_running(item[0], item[1])
    ]
    ordered = sorted(
        terminal,
        key=lambda item: (float(item[1].get("completed_at") or item[1].get("created_at") or 0), item[0]),
    )
    for task_id, _task in ordered[:overflow]:
        _mb._tasks.pop(task_id, None)
        _mb._task_workers.pop(task_id, None)


def _plugin_config_roots() -> tuple[Path, ...]:
    from . import market_bridge as _mb
    policy = _mb.PluginCliPathPolicy.from_settings()
    roots: list[Path] = []
    for root in (policy.builtin_plugins_root, policy.user_plugins_root):
        if root not in roots:
            roots.append(root)
    return tuple(roots)


def _read_plugin_toml_metadata(manifest: Path) -> tuple[str | None, str]:
    from . import market_bridge as _mb
    try:
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # Expected: the upgrade path probes the builtin root for a same-id
        # plugin that a Market install may be overriding; most have none.
        _mb.logger.debug("Plugin manifest not found: {}", manifest)
        return None, ""
    except (OSError, tomllib.TOMLDecodeError) as exc:
        _mb.logger.warning("Failed to read plugin manifest {}: {}", manifest, exc)
        return None, ""

    plugin_table = data.get("plugin")
    if not isinstance(plugin_table, dict):
        return None, ""
    plugin_id = plugin_table.get("id")
    if not isinstance(plugin_id, str) or not plugin_id.strip():
        return None, ""
    version = plugin_table.get("version")
    return plugin_id.strip(), version.strip() if isinstance(version, str) else ""


def _read_plugin_toml_id(manifest: Path) -> str | None:
    from . import market_bridge as _mb
    return _mb._read_plugin_toml_metadata(manifest)[0]


_CATALOG_RESPONSE_HEADERS = frozenset(
    {
        "content-type",
        "cache-control",
        "etag",
        "last-modified",
        "x-request-id",
    }
)


async def _proxy_market_catalog(
    request: Request, upstream_path: str, *, query: tuple[str, ...] | None = None,
) -> Response:
    """Proxy a fixed public catalog path through the local same-origin API."""
    from . import market_bridge as _mb

    base_url = _mb._normalized_base_url(_mb.MARKET_API_URL)
    if not base_url:
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Market catalog is not configured",
                "code": "market_catalog_not_configured",
            },
        )

    httpx = await _mb.ensure_httpx()
    upstream_url = f"{base_url}/api/v1{upstream_path}"
    query_string = request.url.query if query is None else urlencode([
        (name, value) for name, value in request.query_params.multi_items() if name in query
    ])
    if query_string:
        upstream_url = f"{upstream_url}?{query_string}"

    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
        ) as client:
            upstream = await client.get(upstream_url)
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-catalog] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _mb._market_auth_network_failure_category(exc),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )
        return JSONResponse(
            status_code=502,
            content={
                "detail": "Market catalog is temporarily unavailable",
                "code": "market_catalog_unavailable",
            },
        )

    if 300 <= upstream.status_code < 400:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-catalog] request failed "
            "category=redirect_rejected status={} request_id={} "
            "elapsed_ms={} origin={}",
            upstream.status_code,
            _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )
        return JSONResponse(
            status_code=502,
            content={
                "detail": "Market catalog returned an unsafe redirect",
                "code": "market_catalog_redirect_rejected",
            },
        )

    response_headers = {
        name: value
        for name, value in upstream.headers.items()
        if name.lower() in _mb._CATALOG_RESPONSE_HEADERS
    }
    if upstream.status_code >= 400:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-catalog] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _mb._market_auth_http_failure_category(upstream.status_code),
            upstream.status_code,
            _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )
    elif upstream_path.startswith("/plugins/latest-versions"):
        # The plugin manager's update check is the only caller. Success is
        # logged too so "did we even ask?" is answerable after the fact, not
        # just "why did the request fail?".
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.info(
            "[market-update-check] latest-versions query={} status={} bytes={} elapsed_ms={}",
            request.url.query,
            upstream.status_code,
            len(upstream.content),
            elapsed_ms,
        )
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=response_headers,
    )


def _validated_submission_id(submission_id: str) -> str:
    """Accept only a numeric id or a uuid; refuse anything that could reshape the path."""
    from . import market_bridge as _mb
    if not _mb._SUBMISSION_ID_PATTERN.match(submission_id):
        raise HTTPException(
            status_code=400,
            detail={"code": "market_submission_id_invalid", "message": "invalid submission id"},
        )
    return submission_id


async def _authenticated_market_token() -> dict[str, Any]:
    """Return a valid desktop OAuth token, or raise the local 409 the UI localizes.

    ``market_auth_required`` and ``market_auth_pending`` (the login has not yet
    resolved its account subject) are decided here, before anything is
    forwarded, so an unauthenticated workbench never reaches the Market with an
    empty Authorization header.
    """
    from . import market_bridge as _mb
    token_data = await _mb._ensure_valid_oauth_token()
    if not token_data or not token_data.get("access_token"):
        raise HTTPException(
            status_code=409,
            detail={"code": "market_auth_required", "message": "Market login is required"},
        )
    if not _mb._oauth_subject_is_verified(token_data):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "market_auth_pending",
                "message": "the Market login has not finished resolving the account",
            },
        )
    return token_data


async def _email_unverified_response(access_token: str) -> JSONResponse | None:
    """Return ``market_email_unverified`` when a Market 403 came from its email gate.

    ``require_verified_user`` answers 403 with a localized string, the same
    shape as the route's ownership 403s, so the text cannot tell them apart.
    That dependency runs before the route body, so for a user whose Market
    account reports ``email_verified: false`` the 403 is the email gate.
    """
    from . import market_bridge as _mb
    user = await _mb._fetch_market_user(access_token)
    if user is None or user.get("email_verified") is not False:
        return None
    return JSONResponse(
        status_code=409,
        content={
            "detail": "the Market account email is not verified",
            "code": "market_email_unverified",
        },
    )


_FEEDBACK_SESSION_HEADER = "X-Market-Feedback-Session"
# Set on a successful write whose login switched mid-flight: posted, but not by the current account.
_FEEDBACK_SESSION_CHANGED_HEADER = "X-Market-Feedback-Session-Changed"


def _feedback_session(token: dict[str, Any] | None) -> str:
    from . import market_bridge as _mb
    if not token or not token.get("access_token") or not _mb._oauth_subject_is_verified(token):
        return ""
    # Older saved logins may predate session_id. Their creation time survives
    # refresh; without either, fall back to the subject alone. Never key on the
    # access token: a routine refresh rotates it and would read as an account switch.
    login = token.get("session_id") or token.get("created_at") or ""
    identity = json.dumps([login, token["subject"]], separators=(",", ":"))
    return hmac.new(_mb._BRIDGE_TOKEN.encode(), identity.encode(), "sha256").hexdigest()


def _current_feedback_session() -> str:
    from . import market_bridge as _mb
    return _mb._feedback_session(_mb._read_json_file(_mb._OAUTH_TOKEN_FILE))


def _check_feedback_session(session: str, expected: str | None = None) -> None:
    from . import market_bridge as _mb
    current = _mb._current_feedback_session()
    if not session or session != current or (expected is not None and expected != session):
        raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})


async def _proxy_market_authenticated(
    request: Request,
    *,
    method: str,
    upstream_path: str,
    query: tuple[str, ...] = (),
    forward_body: bool = False,
    requires_verified_email: bool = False,
    api_path: str = "/api/v1/review/submissions",
    surface: Literal["submission", "feedback"] = "submission",
) -> Response:
    """Proxy a fixed, authenticated route using the server-held Market token.

    The request carries the server-held access token; the browser only ever
    sends the bridge token, verified here. Only the ``query`` parameters named
    by the caller are forwarded. A single 401 triggers one refresh-and-retry
    (the pattern the OAuth endpoints use). An auth, network or redirect
    failure returns only a local code; so does a 403 from the Market's email
    gate when ``requires_verified_email`` names a ``require_verified_user``
    route. Any other business 4xx/5xx the Market authored is passed through
    unchanged (status + body) so the UI can localize by its ``code`` and show
    its ``detail``.
    """
    from . import market_bridge as _mb
    feedback = surface == "feedback"
    label = "Market feedback" if feedback else "Market submissions"
    verb = "is" if feedback else "are"
    _mb._verify_token(
        None if feedback else request.query_params.get("token"),
        authorization=request.headers.get("authorization"),
    )
    _mb._require_local_bridge_token_access(request)
    base_url = _mb._normalized_base_url(_mb.MARKET_API_URL)
    if not base_url:
        return JSONResponse(
            status_code=503,
            content={
                "detail": f"{label} {verb} not configured",
                "code": f"market_{surface}_not_configured",
            },
        )

    body = await request.body() if forward_body else None
    upstream_url = f"{base_url}{api_path}{upstream_path}"
    forwarded_query = [
        (name, value) for name, value in request.query_params.multi_items() if name in query
    ]
    if forwarded_query:
        upstream_url = f"{upstream_url}?{urlencode(forwarded_query)}"

    httpx = await _mb.ensure_httpx()
    rejected_token: str | None = None
    feedback_session = request.headers.get(_mb._FEEDBACK_SESSION_HEADER)
    if feedback and method != "GET" and not feedback_session:
        raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})
    started_at = _mb.time.monotonic()
    for attempt in range(2):
        token_data = await _mb._authenticated_market_token()
        if rejected_token is not None:
            token_data = await _mb._ensure_valid_oauth_token(force_refresh=True, rejected_access_token=rejected_token)
            if not token_data or not token_data.get("access_token"):
                break
        if feedback:
            active_session = _mb._feedback_session(token_data)
            _mb._check_feedback_session(active_session, feedback_session)
            feedback_session = active_session
        access_token = token_data["access_token"]
        headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
        language = request.headers.get("accept-language")
        if language and language.isascii():
            headers["Accept-Language"] = language
        if forward_body:
            headers["Content-Type"] = "application/json"
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(15.0, connect=3.0),
                follow_redirects=False,
            ) as client:
                upstream = await client.request(
                    method, upstream_url, headers=headers, content=body
                )
        except httpx.HTTPError as exc:
            elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
            _mb.logger.warning(
                "[market-{}] request failed "
                "category={} status=unavailable request_id=unavailable "
                "elapsed_ms={} origin={}",
                surface,
                _mb._market_auth_network_failure_category(exc),
                elapsed_ms,
                _mb._market_api_log_origin(),
            )
            return JSONResponse(
                status_code=502,
                content={
                    "detail": f"{label} {verb} temporarily unavailable",
                    "code": f"market_{surface}_unavailable",
                },
            )

        sent_after_session_change = False
        if feedback and feedback_session and _mb._current_feedback_session() != feedback_session:
            # The login switched while the request was in flight. A read, or a
            # write the Market refused (below 500), is stale for the new account.
            # A write the Market already applied must not be reported as failed,
            # or the UI would invite the user to post it again under the new
            # account. A 5xx may or may not have been applied: pass it through so
            # the UI treats it as uncertain rather than as a definite refusal.
            if method == "GET" or (not upstream.is_success and upstream.status_code < 500):
                raise HTTPException(status_code=409, detail={"code": "market_feedback_session_changed"})
            sent_after_session_change = upstream.is_success
            _mb.logger.info(
                "[market-{}] write {} after session change status={} request_id={} origin={}",
                surface,
                "applied" if sent_after_session_change else "uncertain",
                upstream.status_code,
                _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
                _mb._market_api_log_origin(),
            )
        if upstream.status_code == 401:
            # A rejected credential never passes its upstream body through: the
            # first time, refresh once and retry; a second rejection means the
            # saved login is no longer usable and must be re-done.
            _mb.logger.info(
                "[market-{}] request rejected "
                "category=credential_rejected status=401 request_id={} "
                "elapsed_ms={} origin={}",
                surface,
                _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
                max(0, round((_mb.time.monotonic() - started_at) * 1000)),
                _mb._market_api_log_origin(),
            )
            if attempt == 0:
                rejected_token = access_token
                continue
            break

        if 300 <= upstream.status_code < 400:
            _mb.logger.warning(
                "[market-{}] request failed "
                "category=redirect_rejected status={} request_id={} origin={}",
                surface,
                upstream.status_code,
                _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
                _mb._market_api_log_origin(),
            )
            return JSONResponse(
                status_code=502,
                content={
                    "detail": f"{label} returned an unsafe redirect",
                    "code": f"market_{surface}_redirect_rejected",
                },
            )

        if upstream.status_code == 403 and requires_verified_email:
            unverified = await _mb._email_unverified_response(access_token)
            if unverified is not None:
                _mb.logger.info(
                    "[market-{}] request rejected "
                    "category=email_unverified status=403 request_id={} origin={}",
                    surface,
                    _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
                    _mb._market_api_log_origin(),
                )
                return unverified

        if upstream.status_code >= 400:
            elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
            _mb.logger.warning(
                "[market-{}] request failed "
                "category={} status={} request_id={} elapsed_ms={} origin={}",
                surface,
                _mb._market_auth_http_failure_category(upstream.status_code),
                upstream.status_code,
                _mb._safe_market_request_id(upstream.headers.get("x-request-id")),
                elapsed_ms,
                _mb._market_api_log_origin(),
            )

        response_headers = {
            name: value
            for name, value in upstream.headers.items()
            if name.lower() in _mb._SUBMISSION_RESPONSE_HEADERS
        }
        if feedback:
            response_headers["cache-control"] = "no-store"
            if sent_after_session_change:
                # The old session is gone; do not hand it back as current.
                response_headers[_mb._FEEDBACK_SESSION_CHANGED_HEADER] = "1"
            elif upstream.is_success and feedback_session:
                response_headers[_mb._FEEDBACK_SESSION_HEADER] = feedback_session
                response_headers["X-Market-Web-Url"] = _mb.MARKET_WEB_URL
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers=response_headers,
        )

    # Both attempts saw a rejected credential; the login must be re-done.
    return JSONResponse(
        status_code=401,
        content={
            "detail": "Market rejected the login credential",
            "code": "market_auth_rejected",
        },
    )


async def _proxy_market_conversation(
    request: Request,
    path: str,
    *,
    query: tuple[str, ...] = (),
    message: bool = False,
) -> Response:
    from . import market_bridge as _mb
    if request.method == "GET" and not request.headers.get("authorization"):
        return await _mb._proxy_market_catalog(request, path, query=query)
    try:
        return await _mb._proxy_market_authenticated(
            request,
            method=request.method,
            api_path="/api/v1",
            upstream_path=path,
            query=query,
            forward_body=message,
            requires_verified_email=request.method == "POST",
            surface="feedback",
        )
    except HTTPException as exc:
        if (
            request.method == "GET"
            and not request.headers.get(_mb._FEEDBACK_SESSION_HEADER)
            and isinstance(exc.detail, dict)
            and exc.detail.get("code") in {"market_auth_required", "market_auth_pending"}
        ):
            return await _mb._proxy_market_catalog(request, path, query=query)
        raise


async def _measure_github_proxy_sources() -> tuple[dict[str, object], ...]:
    """Measure the fixed proxy list with a bounded number of outbound probes."""
    from . import market_bridge as _mb

    httpx = await _mb.ensure_httpx()
    semaphore = _mb.asyncio.Semaphore(_mb._GITHUB_PROXY_PROBE_CONCURRENCY)

    async def probe(source_id: str, base_url: str) -> dict[str, object]:
        started_at: float | None = None
        status_code: int | None = None
        try:
            async with semaphore:
                started_at = _mb.time.monotonic()
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(_mb._GITHUB_PROXY_PROBE_TIMEOUT),
                    follow_redirects=True,
                    max_redirects=5,
                ) as client:
                    response = await client.head(base_url)
                    status_code = response.status_code
                    available = response.status_code < 400
        except httpx.HTTPError:
            available = False
        latency_ms = round((_mb.time.monotonic() - started_at) * 1000) if started_at else None
        return {
            "id": source_id,
            "url": base_url,
            "available": available,
            "latency_ms": latency_ms if available else None,
            "status_code": status_code,
        }

    # Add one overall round budget.
    #
    # Existing httpx.Timeout applies per IO, with follow_redirects and up to
    # 5 hops. Six slow redirect chains can therefore take tens of seconds:
    # six sources behind 5-deep 301 chains at 3 s/hop measured 37.5 s without triggering
    # any 8 s timeout. The calling frontend uses fetch without timeout.
    #
    # Keep completed measurements on budget expiry rather than discard everything; slow usable mirrors still matter.
    tasks = [
        _mb.asyncio.ensure_future(probe(source_id, base_url))
        for source_id, base_url in _mb.GITHUB_DOWNLOAD_SOURCES
    ]
    done, pending = await _mb.asyncio.wait(
        tasks, timeout=_mb._GITHUB_PROXY_PROBE_TOTAL_BUDGET
    )
    for task in pending:
        task.cancel()
    if pending:
        # cancel() merely schedules CancelledError; tasks stop on the next loop turn.
        # Returning without awaiting leaves HTTP connections cleaning up after responses,
        # creating invisible lingering tasks (CodeRabbit).
        await _mb.asyncio.gather(*pending, return_exceptions=True)
    measured = [task.result() for task in tasks if task in done and not task.cancelled()]
    return tuple(measured)


class _MarketCatalogError(Exception):
    """Catalogue lookup failure; callers wrap it as HTTPException or _TaskError."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_MARKET_CATALOG_HTTP_STATUS = {
    "market_catalog_not_configured": 503,
    "market_catalog_unavailable": 502,
    "market_release_mismatch": 409,
}


def _market_release_request_error(payload: MarketInstallRequest) -> str | None:
    """Return why ``payload`` cannot be matched to a catalogue release, if at all."""

    if not str(payload.plugin_id or "").strip() or not str(payload.version or "").strip():
        return "Market 安装需要市场插件 ID 和版本"
    if ".." in payload.version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", payload.version):
        return "Invalid Market version"
    channel = str(payload.channel or "").strip()
    if channel and channel not in ("stable", "beta"):
        return "Market 安装的发布通道只能是 stable 或 beta"
    return None


def _market_catalog_client() -> httpx.AsyncClient:
    from . import market_bridge as _mb
    httpx = _mb.load_httpx()
    return httpx.AsyncClient(
        timeout=httpx.Timeout(_mb._MARKET_RELEASE_CHECK_TIMEOUT, connect=3.0),
        follow_redirects=False,
    )


def _select_market_release(
    releases: list[Any],
    *,
    version: str,
    channel: str | None,
    package_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Pick the public, non-yanked catalog row for ``version`` / ``channel``.

    ``channel=None`` matches either channel; when the same version is
    published on both, the row carrying ``package_sha256`` wins.
    """

    candidates = [
        item
        for item in releases
        if isinstance(item, dict)
        and str(item.get("version") or "").strip() == version
        and (channel is None or str(item.get("channel") or "stable").strip() == channel)
        and not item.get("yanked_at")
    ]
    for item in candidates:
        if package_sha256 and str(item.get("package_sha256") or "").strip().lower() == package_sha256:
            return item
    return candidates[0] if candidates else None


async def _fetch_market_release(payload: MarketInstallRequest) -> dict[str, Any]:
    """Fetch the catalogue row that authorizes ``payload``.

    Shared by the builtin override preflight and the install task binding,
    so both reach the same verdict for the same catalogue response.
    """
    from . import market_bridge as _mb

    request_error = _mb._market_release_request_error(payload)
    if request_error is not None:
        raise _mb._MarketCatalogError("market_release_mismatch", request_error)
    base_url = _mb._normalized_base_url(_mb.MARKET_API_URL)
    if not base_url:
        raise _mb._MarketCatalogError("market_catalog_not_configured", "未配置插件市场")
    market_id = str(payload.plugin_id or "").strip()
    version = str(payload.version or "").strip()
    channel = str(payload.channel or "").strip() or None
    # Bind the same historical release selected by the dashboard, even past page one.
    params = {"include_yanked": "false", "version": version}
    if channel is not None:
        params["channel"] = channel
    httpx = await _mb.ensure_httpx()
    url = f"{base_url}/api/v1/plugins/{quote(market_id, safe='')}/versions"
    unavailable = _mb._MarketCatalogError(
        "market_catalog_unavailable", "暂时无法核对市场发布信息，请稍后重试",
    )
    try:
        # HTTPX phase timeouts alone do not bound total response time.
        async with _mb.asyncio.timeout(_mb._MARKET_RELEASE_CHECK_TIMEOUT):
            async with _mb._market_catalog_client() as client:
                response = await client.get(url, params=params)
                if response.status_code in (404, 422):
                    try:
                        detail = response.json().get("detail")
                    except (ValueError, AttributeError):
                        detail = None
                    # A missing route answers FastAPI's generic "Not Found";
                    # an unknown or malformed plugin ID answers with its own
                    # detail. Only the latter says the plugin is unlisted.
                    if response.status_code == 422 or (
                        isinstance(detail, str) and detail.strip() not in ("", "Not Found")
                    ):
                        raise _mb._MarketCatalogError("market_release_mismatch", "插件未被市场公开收录")
                    _mb.logger.warning(
                        "Market catalogue route missing: status={} origin={}",
                        response.status_code,
                        base_url,
                    )
                    raise unavailable
                response.raise_for_status()
                releases = response.json()
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        _mb.logger.warning("Market catalogue lookup failed: origin={} error={!r}", base_url, exc)
        raise unavailable from exc
    if not isinstance(releases, list):
        raise _mb._MarketCatalogError("market_catalog_unavailable", "市场发布信息格式无效")
    release = _mb._select_market_release(
        releases,
        version=version,
        channel=channel,
        package_sha256=payload.package_sha256,
    )
    if release is None:
        raise _mb._MarketCatalogError("market_release_mismatch", "市场中没有有效的对应发布版本")
    return release


def _market_override_release_evidence(
    payload: MarketInstallRequest,
    release: dict[str, Any],
) -> dict[str, object]:
    """Check an override request against its catalogue row; return the evidence."""

    canonical_package_url = str(
        payload.canonical_package_url or payload.package_url or ""
    ).strip()
    mismatch = any(
        (
            str(release.get("package_url") or "").strip() != canonical_package_url,
            str(release.get("package_sha256") or "").strip().lower()
            != payload.package_sha256,
            bool(payload.payload_hash)
            and str(release.get("payload_hash") or "").strip()
            != str(payload.payload_hash or "").strip(),
            bool(payload.published_at)
            and str(release.get("created_at") or release.get("published_at") or "").strip()
            != str(payload.published_at or "").strip(),
        )
    )
    if mismatch:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "market_release_mismatch",
                "message": "builtin override request does not match the Market catalog",
            },
        )
    return {
        "plugin_market_id": str(payload.plugin_id or "").strip(),
        "version": str(payload.version or "").strip(),
        "channel": str(release.get("channel") or "stable").strip(),
        "package_url": canonical_package_url,
        "package_sha256": payload.package_sha256,
        "payload_hash": release.get("payload_hash"),
        "published_at": release.get("created_at") or release.get("published_at"),
    }


async def _fetch_authoritative_market_override_release(
    payload: MarketInstallRequest,
) -> dict[str, object]:
    from . import market_bridge as _mb
    try:
        release = await _mb._fetch_market_release(payload)
    except _mb._MarketCatalogError as exc:
        raise HTTPException(
            status_code=_mb._MARKET_CATALOG_HTTP_STATUS[exc.code],
            detail={"code": exc.code, "message": exc.message},
        ) from exc
    return _mb._market_override_release_evidence(payload, release)


async def _build_market_override_confirmation(
    payload: MarketInstallRequest,
) -> MarketOverrideConfirmationResponse:
    """Bind a client confirmation to the current builtin and Market artifact."""
    from . import market_bridge as _mb

    if payload.mode != "override_builtin":
        raise HTTPException(
            status_code=400,
            detail={
                "code": "override_confirmation_not_applicable",
                "message": "override confirmation requires mode=override_builtin",
            },
        )

    plugin_id = (payload.expected_plugin_toml_id or "").strip()
    if (
        not plugin_id
        or plugin_id in {".", ".."}
        or len(Path(plugin_id).parts) != 1
        or Path(plugin_id).name != plugin_id
    ):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_source_changed",
                "message": "builtin override requires one canonical plugin id",
            },
        )

    policy = _mb.PluginCliPathPolicy.from_settings()
    mgr = _mb.get_install_source_manager()
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import HostStateStore

    host_store = getattr(mgr, "host_state_store", None) if mgr is not None else None
    catalog = PluginCodeCatalog(
        user_exec_root=policy.user_plugins_root,
        builtin_root=policy.builtin_plugins_root,
        host_state_store=host_store if isinstance(host_store, HostStateStore) else None,
    )
    target_dir = policy.user_plugins_root / plugin_id
    has_active_user = any(
        candidate.root_id == "user"
        for candidate in catalog.resolve_all_candidates(plugin_id, include_projects=False)
    )
    if target_dir.exists() or target_dir.is_symlink() or has_active_user:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_target_exists",
                "message": "builtin override target is no longer empty",
            },
        )

    builtin_dir = catalog.resolve_builtin_dir(plugin_id) or (policy.builtin_plugins_root / plugin_id)
    builtin_manifest = builtin_dir / "plugin.toml"
    try:
        manifest_bytes = builtin_manifest.read_bytes()
        manifest_data = tomllib.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        manifest_data = {}
        manifest_bytes = b""
    plugin_table = manifest_data.get("plugin")
    manifest_plugin_id = (
        str(plugin_table.get("id") or "").strip()
        if isinstance(plugin_table, dict)
        else ""
    )
    current_version = (
        str(plugin_table.get("version") or "").strip()
        if isinstance(plugin_table, dict)
        else ""
    )
    target_version = (payload.version or "").strip()
    if manifest_plugin_id != plugin_id or not current_version or not target_version:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "override_source_changed",
                "message": "builtin override source or version is no longer valid",
            },
        )

    authoritative_release = await _mb._fetch_authoritative_market_override_release(payload)
    request_evidence = payload.model_dump(
        mode="json",
        exclude={"confirmation_token"},
    )
    evidence = {
        "request": request_evidence,
        "plugin_id": plugin_id,
        "current_version": current_version,
        "target_version": target_version,
        "market_release": authoritative_release,
        "builtin_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "target_dir": str(target_dir.resolve(strict=False)),
    }
    encoded = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    token = hmac.new(
        _mb._BRIDGE_TOKEN.encode("utf-8"),
        encoded,
        hashlib.sha256,
    ).hexdigest()
    return _mb.MarketOverrideConfirmationResponse(
        plugin_id=plugin_id,
        current_version=current_version,
        target_version=target_version,
        confirmation_token=token,
        builtin_manifest_sha256=evidence["builtin_manifest_sha256"],
    )


async def _build_market_manual_takeover_confirmation(
    payload: MarketInstallRequest,
) -> MarketManualTakeoverConfirmationResponse:
    """Bind Market confirmation to release, target content and manual owner."""
    from . import market_bridge as _mb

    if payload.mode not in {"upgrade", "reinstall"}:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "manual_takeover_confirmation_not_applicable",
                "message": "manual takeover confirmation requires a replacement mode",
            },
        )
    plugin_id = (payload.expected_plugin_toml_id or "").strip()
    manager = _mb.get_install_source_manager()
    if manager is None or bool(getattr(manager, "is_degraded", False)):
        raise HTTPException(
            status_code=503,
            detail={
                "code": "install_source_read_only",
                "message": "manual takeover requires a writable install-source lock",
            },
        )
    entry = _mb._find_active_user_entry(manager, plugin_id)
    if not _mb.is_manual_takeover_entry(entry):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "the target is no longer the confirmed manual plugin",
            },
        )
    assert entry is not None
    policy = _mb.PluginCliPathPolicy.from_settings()
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.infrastructure.host_state_store import HostStateStore

    host_store = getattr(manager, "host_state_store", None)
    catalog = PluginCodeCatalog(
        user_exec_root=policy.user_plugins_root,
        builtin_root=policy.builtin_plugins_root,
        host_state_store=host_store if isinstance(host_store, HostStateStore) else None,
    )
    try:
        target_dir = catalog.resolve_rel_code_path(entry.directory_name, root_id="user")
    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "manual plugin path is outside managed user root",
            },
        ) from exc
    if _mb.PluginDirectoryScanner._load_plugin_id(target_dir) != entry.plugin_id:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "manual plugin identity no longer matches its ownership entry",
            },
        )
    try:
        snapshot_sha256 = await _mb.asyncio.to_thread(
            _mb.manual_takeover_snapshot_sha256,
            entry=entry,
            target_dir=target_dir,
        )
        manifest = tomllib.loads((target_dir / "plugin.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "manual_takeover_source_changed",
                "message": "manual plugin content cannot be confirmed",
            },
        ) from exc
    plugin_table = manifest.get("plugin")
    current_version_obj = (
        plugin_table.get("version")
        if isinstance(plugin_table, dict)
        else manifest.get("version")
    )
    current_version = (
        current_version_obj.strip()
        if isinstance(current_version_obj, str)
        else ""
    )
    authoritative_release = await _mb._fetch_authoritative_market_override_release(payload)
    request_evidence = payload.model_dump(
        mode="json",
        exclude={
            "confirmation_token",
            "verified_builtin_manifest_sha256",
            "verified_manual_snapshot_sha256",
        },
    )
    evidence = {
        "request": request_evidence,
        "plugin_id": entry.plugin_id,
        "target_dir": str(target_dir),
        "manual_snapshot_sha256": snapshot_sha256,
        "market_release": authoritative_release,
    }
    encoded = json.dumps(
        evidence,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    token = hmac.new(
        _mb._BRIDGE_TOKEN.encode("utf-8"),
        encoded,
        hashlib.sha256,
    ).hexdigest()
    return _mb.MarketManualTakeoverConfirmationResponse(
        plugin_id=entry.plugin_id,
        current_version=current_version,
        target_version=(payload.version or "").strip(),
        confirmation_token=token,
        manual_snapshot_sha256=snapshot_sha256,
    )


def _project_market_source_detail(
    entry: LockEntry | None,
) -> dict[str, Any] | None:
    """Project a LockEntry's market source_detail to the API view (design §3.5).

    Returns None for entries that are missing, soft-removed, non-market,
    or carry a non-market source_detail (defensive — should not happen
    after parser validation but keeps the projection total).
    """

    if entry is None or entry.removed or entry.channel != "market":
        return None
    detail = entry.source_detail
    if not isinstance(detail, SourceDetailMarket):
        return None
    return {
        "plugin_market_id": detail.plugin_market_id,
        "channel": detail.channel,
        "version": detail.version,
        "package_sha256": detail.package_sha256,
        "payload_hash": detail.payload_hash,
        "package_url": detail.package_url,
        "published_at": detail.published_at,
    }


# Callback-page copy, keyed by whatever ``_preferred_oauth_callback_locale``
# can return. The lookup at the use site is a hard subscript on purpose (a
# missing key should fail loudly in tests, not silently serve the wrong
# language), so these two must stay in lockstep — hence a module constant a
# test can assert against rather than a dict literal inline in the handler.
_OAUTH_CALLBACK_COPY: dict[str, dict[str, str]] = {
    "zh-CN": {
        "title": "N.E.K.O 浏览器授权已返回",
        "heading": "浏览器授权已返回",
        "body": "请回到 N.E.K.O 插件管理器，客户端正在确认 Auth 与 Market 账号状态。",
        "close": "这个页面现在可以关闭。",
    },
    "zh-TW": {
        "title": "N.E.K.O 瀏覽器授權已返回",
        "heading": "瀏覽器授權已返回",
        "body": "請回到 N.E.K.O 外掛管理器，用戶端正在確認 Auth 與 Market 帳號狀態。",
        "close": "這個頁面現在可以關閉。",
    },
    "en": {
        "title": "N.E.K.O browser authorization returned",
        "heading": "Browser authorization returned",
        "body": "Return to the N.E.K.O plugin manager while it confirms your Auth and Market account status.",
        "close": "You can close this page now.",
    },
    "ja": {
        "title": "N.E.K.O ブラウザー認証が戻りました",
        "heading": "ブラウザー認証が戻りました",
        "body": "N.E.K.O プラグインマネージャーに戻ってください。Auth と Market のアカウント状態を確認しています。",
        "close": "このページは閉じてもかまいません。",
    },
}


def _preferred_oauth_callback_locale(accept_language: str) -> str:
    """Select the highest-priority supported callback locale."""
    from . import market_bridge as _mb

    supported = {"zh": "zh-CN", "ja": "ja", "en": "en", "*": "en"}
    candidates: list[tuple[float, int, str]] = []
    for index, raw_entry in enumerate(accept_language.lower().split(",")):
        parts = [part.strip() for part in raw_entry.split(";")]
        tag = parts[0]
        if not tag:
            continue
        quality = 1.0
        for parameter in parts[1:]:
            key, separator, value = parameter.partition("=")
            if separator and key.strip() == "q":
                try:
                    quality = float(value.strip())
                except ValueError:
                    quality = 0.0
                break
        primary_tag = tag.split("-", 1)[0]
        locale = supported.get(primary_tag)
        # accept_language was lower()ed as a whole above, so subtags compare
        # lowercase. Looking at the primary tag alone would serve zh-TW / zh-HK
        # a Simplified page.
        if locale == "zh-CN" and _mb._ZH_HANT_SUBTAGS & set(tag.split("-")[1:]):
            locale = "zh-TW"
        if locale is None or not 0.0 < quality <= 1.0:
            continue
        candidates.append((-quality, index, locale))
    if not candidates:
        return "en"
    candidates.sort()
    return candidates[0][2]
