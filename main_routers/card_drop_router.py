"""Community login and local forge-memory routes (``/api/card-drop`` prefix).

Drop decisions remain in the private NEKO-PC forge-dropper. Forge credits are
cloud authoritative; this service only exposes local character/memory context.
Desktop community login is OAuth PKCE via ``main_routers.community_oauth``
(``/api/card-drop/oauth/*`` + ``/oauth/callback``). Legacy password/Steam
endpoints return 410. ``/auth-status`` remains here.

The cloud contract lives in N.E.K.O.Servers ``app/modules/cards/router.py``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import logging
import os
import secrets
import threading
import time
import uuid
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlparse
from starlette.requests import ClientDisconnect

import httpx2 as httpx
from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from main_logic import client_registration
from utils import community_device_hold
from services.chat_sync import host as _chat_sync_host

logger = logging.getLogger("neko.card_drop")

router = APIRouter(prefix="/api/card-drop", tags=["card-drop"])

_HTTP_TIMEOUT_SEC = 60.0
_DEFAULT_SOCIAL_BASE_URL = "https://community.project-neko.cn"
_SOCIAL_SESSION_FILENAME = "social_session.json"
_SOCIAL_SESSION_LOCK_SUFFIX = ".lock"
_SOCIAL_SESSION_LOCK_STALE_SEC = 30.0
_SOCIAL_SESSION_LOCK_TIMEOUT_SEC = 2.0
_SOCIAL_SESSION_LOCK_POLL_SEC = 0.02
_SOCIAL_SESSION_REFRESH_LOCK_SUFFIX = ".refresh.lock"
_SOCIAL_SESSION_REFRESH_LOCK_STALE_SEC = 35.0
_SOCIAL_SESSION_REFRESH_LOCK_TIMEOUT_SEC = 35.0
_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC = 0.05
_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC = 0.1
_SOCIAL_SESSION_REFRESH_LOCK_HEARTBEAT_SEC = 10.0
_SOCIAL_SESSION_SCHEMA_VERSION = 2
_BIND_OWNERSHIP_CONFLICT = "client_already_bound_to_other_user"
_PLATFORM_TOKEN_SYNC_FORBIDDEN = "platform_token_native_sync_forbidden"
_SYNC_TICKET_TTL_SEC = 5 * 60
_SYNC_TICKET_MAX_ACTIVE = 16
_NATIVE_DELEGATE_TTL_SEC = 4 * 60 * 60
_NATIVE_DELEGATE_MAX_ACTIVE = 32
_NATIVE_DELEGATE_SCOPES = frozenset(
    {"facts:read"}
)
_FACT_QUERY_MAX_EXCLUSIONS = 200
_FACT_QUERY_MAX_EXCLUSION_LENGTH = 128
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SUPPORTED_AUTH_SOURCES = frozenset({"legacy", "oauth"})
_native_sync_tickets: dict[str, dict] = {}
# digest -> {expires_at, scopes, local_user_id, audience, session_fingerprint, account_fingerprint}
_native_delegates: dict[str, dict] = {}
# /sync-ticket issues on the event-loop thread, while social-session-init consumes via asyncio.to_thread on
# a worker thread (_clear_auth may also clear delegates in a thread); both threads iterate and
# modify these two tables, so hold the lock for the whole operation or concurrent changes can raise RuntimeError and return 500.
_native_sync_tickets_lock = threading.Lock()
_native_delegates_lock = threading.Lock()
_session_path_warning_lock = threading.Lock()
_session_path_expand_warning_emitted = False


class _InvalidIdentityResponse(Exception):
    """The cloud accepted a token but did not return the frozen identity contract."""

    detail = "invalid_identity_response"


@dataclass(frozen=True)
class _CloudIdentity:
    local_user_id: str
    auth_source: str
    user: dict


@dataclass(frozen=True)
class _CloudIdentityLookup:
    identity: _CloudIdentity | None
    status_code: int
    failure: str | None = None


@dataclass(frozen=True)
class _BrowserAuth:
    state: str | None
    local_user_id: str = ""


_facts_cloud_budget = {"tokens": 12.0, "updated": time.monotonic(), "active": 0}
_facts_cloud_budget_lock = threading.Lock()


def _admit_facts_cloud_lookup(peer: str) -> bool:
    """Bound each peer and total untrusted verification work in this worker."""
    now = time.monotonic()
    with _facts_cloud_budget_lock:
        budget = _facts_cloud_budget
        budget["tokens"] = min(12.0, budget["tokens"] + max(0, now - budget["updated"]) / 5)
        budget["updated"] = now
        if budget["active"] >= 2 or budget["tokens"] < 1:
            return False
        peers = budget.setdefault("peers", {})
        for expired in [key for key, entry in peers.items() if now - entry["updated"] >= 60]:
            peers.pop(expired)
        entry = peers.get(peer)
        if entry is None:
            if len(peers) >= 256:
                return False
            entry = peers[peer] = {"tokens": 3.0, "updated": now}
        entry["tokens"] = min(3.0, entry["tokens"] + max(0, now - entry["updated"]) / 15)
        entry["updated"] = now
        if entry["tokens"] < 1:
            return False
        entry["tokens"] -= 1
        budget["tokens"] -= 1
        budget["active"] += 1
        return True


def _sync_ticket_digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def _normalize_sync_ticket(value: object) -> str:
    ticket = value.strip() if isinstance(value, str) else ""
    if not 32 <= len(ticket) <= 256:
        return ""
    if any(not (char.isalnum() or char in "_-") for char in ticket):
        return ""
    return ticket


def _prune_sync_tickets(now: float | None = None) -> None:
    """Caller must hold ``_native_sync_tickets_lock`` (it is not reentrant)."""
    current = time.monotonic() if now is None else now
    expired = [
        digest
        for digest, entry in _native_sync_tickets.items()
        if entry["expires_at"] <= current
    ]
    for digest in expired:
        _native_sync_tickets.pop(digest, None)


def _issue_sync_ticket(session_fingerprint: str = "") -> str:
    now = time.monotonic()
    with _native_sync_tickets_lock:
        _prune_sync_tickets(now)
        while len(_native_sync_tickets) >= _SYNC_TICKET_MAX_ACTIVE:
            oldest = min(_native_sync_tickets, key=lambda key: _native_sync_tickets[key]["expires_at"])
            _native_sync_tickets.pop(oldest, None)
        ticket = secrets.token_urlsafe(32)
        _native_sync_tickets[_sync_ticket_digest(ticket)] = {
            "expires_at": now + _SYNC_TICKET_TTL_SEC,
            "session_fingerprint": session_fingerprint,
        }
    return ticket


def _sync_ticket_is_valid(value: object, *, session_fingerprint: str | None = None) -> bool:
    ticket = _normalize_sync_ticket(value)
    if not ticket:
        return False
    now = time.monotonic()
    with _native_sync_tickets_lock:
        _prune_sync_tickets(now)
        entry = _native_sync_tickets.get(_sync_ticket_digest(ticket))
        return bool(entry and (session_fingerprint is None or (
            session_fingerprint and entry["session_fingerprint"] == session_fingerprint
        )))


def _consume_sync_ticket(value: object, *, session_fingerprint: str | None = None) -> bool:
    ticket = _normalize_sync_ticket(value)
    if not ticket:
        return False
    now = time.monotonic()
    with _native_sync_tickets_lock:
        _prune_sync_tickets(now)
        digest = _sync_ticket_digest(ticket)
        entry = _native_sync_tickets.get(digest)
        if not entry or (session_fingerprint is not None and (
            not session_fingerprint or entry["session_fingerprint"] != session_fingerprint
        )):
            return False
        _native_sync_tickets.pop(digest)
        return True


def _prune_native_delegates(now: float | None = None) -> None:
    """Caller must hold ``_native_delegates_lock`` (it is not reentrant)."""
    current = time.monotonic() if now is None else now
    expired = [
        digest
        for digest, entry in _native_delegates.items()
        if float(entry.get("expires_at") or 0) <= current
    ]
    for digest in expired:
        _native_delegates.pop(digest, None)


def _clear_native_delegates() -> None:
    with _native_delegates_lock:
        _native_delegates.clear()


def _desktop_session_fingerprint(snapshot: dict | None) -> str:
    """Bind a delegate to the exact persisted desktop login without retaining it."""
    if not isinstance(snapshot, dict):
        return ""
    local_user_id = _normalize_local_user_id(snapshot.get("local_user_id"))
    auth_source = _normalize_auth_source(snapshot.get("auth_source"))
    access_token = str(snapshot.get("access_token") or "").strip()
    base_url = str(snapshot.get("base_url") or "").strip().rstrip("/")
    if not local_user_id or not auth_source or not access_token or not base_url:
        return ""
    serialized = json.dumps(
        {
            "access_token": access_token,
            "auth_source": auth_source,
            "base_url": base_url,
            "local_user_id": local_user_id,
        },
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _delegate_account_fingerprint(snapshot: dict | None) -> str:
    """Bind a delegate to the signed-in login epoch, record source, and community origin across token refreshes.

    Requires a non-empty ``login_epoch``; epochless snapshots (such as legacy
    0.9.1 files or external writes without an epoch) return ``""`` so
    ``_scoped_native_auth`` falls back to the exact token-bound
    ``session_fingerprint``.
    """
    if not isinstance(snapshot, dict):
        return ""
    local_user_id = _normalize_local_user_id(snapshot.get("local_user_id"))
    auth_source = _normalize_auth_source(snapshot.get("auth_source"))
    access_token = str(snapshot.get("access_token") or "").strip()
    base_url = str(snapshot.get("base_url") or "").strip().rstrip("/")
    login_epoch = str(snapshot.get("login_epoch") or "").strip()
    record_source = str(snapshot.get("session_record_source") or "").strip()
    if (
        not local_user_id
        or not auth_source
        or not access_token
        or not base_url
        or not login_epoch
    ):
        return ""
    payload = {
        "auth_source": auth_source,
        "base_url": base_url,
        "local_user_id": local_user_id,
        "login_epoch": login_epoch,
    }
    if record_source:
        payload["session_record_source"] = record_source
    serialized = json.dumps(
        payload,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _issue_native_delegate(
    *,
    local_user_id: str,
    audience: str,
    session_fingerprint: str,
    account_fingerprint: str = "",
    scopes: frozenset[str] | None = None,
) -> str:
    now = time.monotonic()
    with _native_delegates_lock:
        _prune_native_delegates(now)
        while len(_native_delegates) >= _NATIVE_DELEGATE_MAX_ACTIVE:
            oldest = min(
                _native_delegates,
                key=lambda digest: float(_native_delegates[digest].get("expires_at") or 0),
            )
            _native_delegates.pop(oldest, None)
        ticket = secrets.token_urlsafe(32)
        requested_scopes = _NATIVE_DELEGATE_SCOPES if scopes is None else frozenset(scopes)
        scoped = requested_scopes & _NATIVE_DELEGATE_SCOPES
        _native_delegates[_sync_ticket_digest(ticket)] = {
            "expires_at": now + _NATIVE_DELEGATE_TTL_SEC,
            "scopes": scoped,
            "local_user_id": _normalize_local_user_id(local_user_id),
            "audience": (audience or "").strip().rstrip("/"),
            "session_fingerprint": str(session_fingerprint or ""),
            "account_fingerprint": str(account_fingerprint or ""),
        }
    return ticket


def _native_delegate_entry(value: object) -> dict | None:
    ticket = _normalize_sync_ticket(value)
    if not ticket:
        return None
    now = time.monotonic()
    with _native_delegates_lock:
        _prune_native_delegates(now)
        entry = _native_delegates.get(_sync_ticket_digest(ticket))
        if not entry or float(entry.get("expires_at") or 0) <= now:
            return None
        return dict(entry)


def _discard_native_delegate(value: object) -> None:
    ticket = _normalize_sync_ticket(value)
    if ticket:
        with _native_delegates_lock:
            _native_delegates.pop(_sync_ticket_digest(ticket), None)


def _social_base_url() -> str:
    """Return the cloud base URL, falling back to production."""
    return client_registration.social_base_url()


def _get_client_credentials() -> tuple[str, str] | None:
    """Return the persisted local client id and binding proof."""
    try:
        from utils.config_manager import get_config_manager

        cm = get_config_manager()
        client_id, client_proof = cm.ensure_cloudsave_client_credentials()
        if not client_id or not client_proof:
            return None
        return client_id, client_proof
    except Exception as exc:  # noqa: BLE001
        logger.warning("card_drop: failed to load or persist client credentials: %s", exc)
    return None


def _get_client_id() -> str | None:
    credentials = _get_client_credentials()
    return credentials[0] if credentials else None


def _require_ctx() -> tuple[str, str]:
    cid = _get_client_id()
    if not cid:
        raise HTTPException(status_code=409, detail="client_not_registered")
    return _social_base_url(), cid


def _relay(r: httpx.Response):
    """Relay a cloud response, returning JSON or raising an HTTP error."""
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail") or r.text[:200]
        except Exception:  # noqa: BLE001
            detail = r.text[:200]
        raise HTTPException(status_code=r.status_code, detail=detail)
    return r.json()


def _origin_port(parsed) -> int | None:
    if parsed.port:
        return parsed.port
    if parsed.scheme == "http":
        return 80
    if parsed.scheme == "https":
        return 443
    return None


def _same_originish(a: str, b: str) -> bool:
    try:
        pa = urlparse(a)
        pb = urlparse(b)
        pa_port = _origin_port(pa)
        pb_port = _origin_port(pb)
        ha = (pa.hostname or "").lower()
        hb = (pb.hostname or "").lower()
    except Exception:  # noqa: BLE001
        return False
    if pa.scheme != pb.scheme or pa_port != pb_port:
        return False
    if ha == hb:
        return True
    return ha in _LOOPBACK_HOSTS and hb in _LOOPBACK_HOSTS


def _normalized_origin(value: str) -> str:
    """Return a browser-style HTTP(S) origin, or an empty string when invalid."""
    try:
        parsed = urlparse((value or "").strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return ""
        if parsed.username is not None or parsed.password is not None:
            return ""
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        port = _origin_port(parsed)
    except (TypeError, ValueError):
        return ""
    default_port = 80 if parsed.scheme == "http" else 443
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{parsed.scheme}://{host}{suffix}"


def _exact_origin_matches(a: str, b: str) -> bool:
    left = _normalized_origin(a)
    return bool(left and left == _normalized_origin(b))


def _local_mutation_origin_allowed(request: Request) -> bool:
    """Allow local native callers or an authorized instance's own browser."""
    if request.scope.get("neko.instance_identity"):
        from utils.instance_access import _same_origin

        return _same_origin(request)
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return True
    try:
        origin_host = (urlparse(origin).hostname or "").lower()
        request_base = str(request.base_url).rstrip("/")
        request_host = (urlparse(request_base).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return (
        origin_host in _LOOPBACK_HOSTS
        and request_host in _LOOPBACK_HOSTS
        and _same_originish(origin, request_base)
    )


def _require_local_mutation_ticket(request: Request, payload: dict | None) -> None:
    """Authorize a local state mutation and atomically consume its ticket."""
    if not _local_mutation_origin_allowed(request):
        raise HTTPException(status_code=403, detail="origin_not_allowed")
    sync_ticket = (payload or {}).get("sync_ticket") or (payload or {}).get(
        "syncTicket"
    )
    if not _consume_sync_ticket(sync_ticket):
        raise HTTPException(status_code=403, detail="invalid_sync_ticket")


def _local_request_source_allowed(request: Request) -> bool:
    """Allow same-origin local browser calls and non-browser native clients only."""
    if getattr(request, "scope", {}).get("neko.instance_identity"):
        from utils.instance_access import _same_origin
        return _same_origin(request)
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if not origin:
        # Native HTTP clients do not send Fetch Metadata.  A browser-originated
        # blind GET (img/fetch no-cors) does, so it cannot churn the bounded pool.
        return fetch_site in {"", "same-origin"}
    request_origin = str(request.base_url).rstrip("/")
    try:
        origin_host = (urlparse(origin).hostname or "").lower()
        request_host = (urlparse(request_origin).hostname or "").lower()
    except (TypeError, ValueError):
        return False
    return (
        origin_host in _LOOPBACK_HOSTS
        and request_host in _LOOPBACK_HOSTS
        and _exact_origin_matches(origin, request_origin)
        and fetch_site in {"", "same-origin"}
    )


def _local_ui_request_source_allowed(request: Request) -> bool:
    """Require browser Fetch Metadata proving a request came from this local UI."""
    if getattr(request, "scope", {}).get("neko.instance_identity"):
        from utils.instance_access import _same_origin
        return _same_origin(request)
    if (request.headers.get("sec-fetch-site") or "").strip().lower() != "same-origin":
        return False
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return True
    request_origin = str(request.base_url).rstrip("/")
    try:
        origin_host = (urlparse(origin).hostname or "").lower()
        request_host = (urlparse(request_origin).hostname or "").lower()
    except (TypeError, ValueError):
        return False
    return (
        origin_host in _LOOPBACK_HOSTS
        and request_host in _LOOPBACK_HOSTS
        and _exact_origin_matches(origin, request_origin)
    )


def _sync_cors_headers(request: Request) -> dict[str, str] | None:
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        return {}
    if not _same_originish(origin, _social_base_url()):
        return None
    headers = {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "POST, OPTIONS",
        "Access-Control-Allow-Headers": "content-type",
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }
    if (request.headers.get("access-control-request-private-network") or "").lower() == "true":
        headers["Access-Control-Allow-Private-Network"] = "true"
    return headers


def _session_status_cors_headers(request: Request) -> dict[str, str] | None:
    """Exact configured-origin CORS for the read-only desktop sync status check."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin or not _exact_origin_matches(origin, _social_base_url()):
        return None
    headers = {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "Access-Control-Allow-Headers": "authorization",
        "Access-Control-Max-Age": "600",
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Vary": "Origin",
    }
    if (request.headers.get("access-control-request-private-network") or "").lower() == "true":
        headers["Access-Control-Allow-Private-Network"] = "true"
    return headers


def _facts_cors_headers(request: Request) -> dict[str, str] | None:
    """CORS for private local-memory reads; an explicit trusted Origin is mandatory."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin or not _same_originish(origin, _social_base_url()):
        return None
    headers = {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": (
            "authorization, content-type, x-neko-local-user-id"
        ),
        "Access-Control-Max-Age": "600",
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Vary": "Origin",
    }
    if (request.headers.get("access-control-request-private-network") or "").lower() == "true":
        headers["Access-Control-Allow-Private-Network"] = "true"
    return headers


def _capabilities_cors_headers(request: Request) -> dict[str, str] | None:
    """Expose protocol metadata only to the exact configured community origin."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin or not _exact_origin_matches(origin, _social_base_url()):
        return None
    headers = {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "Access-Control-Max-Age": "600",
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
        "Vary": "Origin",
    }
    if (request.headers.get("access-control-request-private-network") or "").lower() == "true":
        headers["Access-Control-Allow-Private-Network"] = "true"
    return headers


def _credit_cors_headers(request: Request) -> dict[str, str] | None:
    headers = _facts_cors_headers(request)
    if headers is not None:
        headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return headers


# ---- Community account login: JWT is stored locally in community_auth.json; draw requests include Authorization ----
_AUTH_FILENAME = "community_auth.json"


def _auth_path() -> Path | None:
    try:
        from utils.config_manager import get_config_manager
        return Path(get_config_manager().memory_dir).parent / _AUTH_FILENAME
    except Exception as exc:  # noqa: BLE001
        logger.debug("card_drop: auth path resolve failed: %s", exc)
        return None


def _legacy_social_session_path() -> Path | None:
    p = _auth_path()
    return (p.parent / _SOCIAL_SESSION_FILENAME) if p else None


def _social_session_path() -> Path | None:
    """Return the Electron-visible session path when the desktop host supplies it."""
    global _session_path_expand_warning_emitted
    override = (os.environ.get("NEKO_USER_DATA_DIR") or "").strip()
    if override:
        try:
            candidate = Path(override).expanduser()
        except (OSError, RuntimeError, ValueError):
            # All readers must share the fallback, including status resolution.
            with _session_path_warning_lock:
                if not _session_path_expand_warning_emitted:
                    logger.warning("card_drop: cannot expand NEKO_USER_DATA_DIR; using legacy session path")
                    _session_path_expand_warning_emitted = True
            return _legacy_social_session_path()
        if candidate.is_absolute():
            return candidate / _SOCIAL_SESSION_FILENAME
        logger.warning("card_drop: ignoring relative NEKO_USER_DATA_DIR")
    return _legacy_social_session_path()


def _social_session_paths() -> list[Path]:
    paths: list[Path] = []
    for candidate in (_social_session_path(), _legacy_social_session_path()):
        if candidate is not None and candidate not in paths:
            paths.append(candidate)
    return paths


def _read_json_dict(path: Path | None) -> dict | None:
    if not path or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _load_auth() -> dict | None:
    return _read_json_dict(_auth_path())


class _LoadedSocialSession(dict):
    """Dict returned by ``_load_social_session()`` carrying its source label without a second read."""

    __slots__ = ("_session_record_source",)

    def __init__(self, data: dict, source: str):
        super().__init__(data)
        self._session_record_source = source


def _load_social_session() -> dict | None:
    """Load the authoritative Electron session, with the legacy path as fallback."""
    primary_path = _social_session_path()
    for path in _social_session_paths():
        data = _read_json_dict(path)
        if data and isinstance(data.get("token"), str) and data["token"].strip():
            source = (
                "primary_social"
                if primary_path is not None and path == primary_path
                else "legacy_social"
            )
            return _LoadedSocialSession(data, source)
    return None


def _primary_social_session_invalidated() -> bool:
    primary = _read_json_dict(_social_session_path())
    return isinstance(primary, dict) and primary.get("session_invalidated") is True


def _normalize_local_user_id(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    try:
        return str(uuid.UUID(value.strip()))
    except (ValueError, AttributeError):
        return ""


def _normalize_auth_source(value: object) -> str:
    source = value.strip().lower() if isinstance(value, str) else ""
    return source if source in _SUPPORTED_AUTH_SOURCES else ""


def _desktop_session_snapshot() -> dict | None:
    """Normalize the desktop session while preferring Electron's refreshed token."""
    social = _load_social_session()
    if social is not None:
        social_token = str(social.get("token") or "").strip()
        record_source = getattr(social, "_session_record_source", "primary_social")
        return {
            "base_url": str(social.get("baseUrl") or _social_base_url()).strip().rstrip("/"),
            "access_token": social_token,
            "refresh_token": (
                str(social.get("refresh_token") or "").strip() or None
            ),
            "local_user_id": _normalize_local_user_id(social.get("local_user_id")),
            "auth_source": _normalize_auth_source(social.get("auth_source")),
            "auth_public_url": str(social.get("auth_public_url") or "").strip().rstrip("/"),
            "client_id": str(social.get("client_id") or "").strip(),
            "login_epoch": str(social.get("login_epoch") or "").strip(),
            "session_record_source": record_source,
        }

    auth = _load_auth()
    if auth is None:
        return None
    access = auth.get("access_token")
    if not isinstance(access, str) or not access.strip():
        return None
    return {
        "base_url": _social_base_url(),
        "access_token": access.strip(),
        "refresh_token": (
            str(auth.get("refresh_token") or "").strip() or None
        ),
        "local_user_id": _normalize_local_user_id(auth.get("local_user_id")),
        "auth_source": _normalize_auth_source(auth.get("auth_source")),
        "auth_public_url": str(auth.get("auth_public_url") or "").strip().rstrip("/"),
        "client_id": str(auth.get("client_id") or "").strip(),
        "login_epoch": str(auth.get("login_epoch") or "").strip(),
        "session_record_source": "auth_mirror",
    }


def _write_private_json(path: Path, data: dict) -> None:
    """Atomically persist local credentials with owner-only permissions where supported."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _read_file_lock_token(lock_path: Path) -> str | None:
    try:
        current = json.loads(lock_path.read_text(encoding="utf-8"))
        if isinstance(current, dict):
            token = current.get("token")
            if isinstance(token, str) and token:
                return token
    except (OSError, ValueError):
        pass
    return None


def _write_all_fd(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    total = 0
    while total < len(payload):
        written = os.write(fd, view[total:])
        if written <= 0:
            raise OSError("short write to lockfile")
        total += written


def _try_acquire_file_lock(
    lock_path: Path, token: str, stale_sec: float
) -> bool:
    """Atomically create a lockfile once.

    When reclaiming a stale lockfile, confirms the file is still stale after
    reading its token and re-reads the token immediately before ``unlink()`` so
    a peer's freshly created lock is not removed on an outdated ``stat()``.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(2):
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except PermissionError:
            # On Windows, opening an existing lockfile held by a peer raises
            # PermissionError rather than FileExistsError; treat it as contention
            # only while the lockfile exists so an unwritable directory fails fast.
            if lock_path.exists():
                return False
            # The peer may have deleted it between the two calls. Try once more;
            # an unwritable directory is denied again.
            if attempt:
                raise
            continue
        except FileExistsError:
            try:
                if (time.time() - lock_path.stat().st_mtime) <= stale_sec:
                    return False
                observed_token = _read_file_lock_token(lock_path)
                if (time.time() - lock_path.stat().st_mtime) <= stale_sec:
                    return False
                if observed_token is not None:
                    if _read_file_lock_token(lock_path) != observed_token:
                        return False
                else:
                    if _read_file_lock_token(lock_path) is not None:
                        return False
                    if (time.time() - lock_path.stat().st_mtime) <= stale_sec:
                        return False
                lock_path.unlink(missing_ok=True)
                continue
            except FileNotFoundError:
                continue
            except PermissionError:
                return False
        payload = json.dumps({"token": token, "created_at": time.time()}).encode("utf-8")
        try:
            _write_all_fd(fd, payload)
        except OSError:
            try:
                os.close(fd)
            finally:
                lock_path.unlink(missing_ok=True)
            raise
        else:
            os.close(fd)
            return True
    return False


def _lock_owned_by(lock_path: Path, token: str) -> bool:
    return _read_file_lock_token(lock_path) == token


def _touch_file_lock_if_owned(lock_path: Path, token: str) -> bool:
    if not _lock_owned_by(lock_path, token):
        return False
    try:
        os.utime(lock_path, None)
        return True
    except OSError:
        return False


def _release_file_lock(lock_path: Path, token: str) -> None:
    try:
        if _lock_owned_by(lock_path, token):
            lock_path.unlink(missing_ok=True)
    except OSError:
        pass


@asynccontextmanager
async def _social_session_refresh_lock(path: Path):
    """Serialize cross-process OAuth refresh grants with the Electron main process.

    Uses ``<social_session_path>.refresh.lock`` (distinct from ``.lock`` so
    login/logout CAS writes are never blocked while a token request is in flight).
    Pure Node.js/Electron has no built-in OS advisory lock without native
    dependencies, so both sides share this hardened lockfile protocol:
    - Live locks never expire: Python runs a 10s ownership-checked heartbeat
      with a 25s total refresh timeout (< 35s stale TTL), and NEKO-PC caps
      refresh requests at 10s (< 35s stale TTL).
    - Stale-lock reclamation re-checks the lock token immediately before
      ``unlink()``, and every acquire waits ``_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC``
      before verifying ownership (matching NEKO-PC's ``confirmReclaimedRefreshLock``).
    - Known residual TOCTOU window: only during crash-stale recovery, if a
      process pauses for longer than ``_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC``
      strictly between its final pre-unlink token read and ``unlink()``, it
      could displace a replacement lock; ``neko-auth-platform``'s 30s
      ``rotation_grace_period`` acts as defense-in-depth against token-reuse
      revocation.
    """
    lock_path = Path(f"{path}{_SOCIAL_SESSION_REFRESH_LOCK_SUFFIX}")
    token = f"{os.getpid()}:{secrets.token_hex(16)}"
    deadline = time.monotonic() + _SOCIAL_SESSION_REFRESH_LOCK_TIMEOUT_SEC
    while True:
        loop = asyncio.get_running_loop()
        acquire_future = loop.run_in_executor(
            None,
            _try_acquire_file_lock,
            lock_path,
            token,
            _SOCIAL_SESSION_REFRESH_LOCK_STALE_SEC,
        )
        cancelled = False
        while not acquire_future.done():
            try:
                await asyncio.shield(acquire_future)
                break
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                if cancelled:
                    break
                raise
        if cancelled:
            worker_acquired = False
            if not acquire_future.cancelled():
                try:
                    worker_acquired = bool(acquire_future.result())
                except Exception:
                    worker_acquired = False
            if worker_acquired:
                _release_file_lock(lock_path, token)
            raise asyncio.CancelledError
        acquired = bool(acquire_future.result())
        if acquired:
            if _SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC > 0:
                try:
                    await asyncio.sleep(_SOCIAL_SESSION_REFRESH_LOCK_VERIFY_SEC)
                    still_owned = await asyncio.to_thread(_lock_owned_by, lock_path, token)
                except asyncio.CancelledError:
                    _release_file_lock(lock_path, token)
                    raise
                if not still_owned:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("social session refresh lock is busy")
                    await asyncio.sleep(_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC)
                    continue
            break
        if time.monotonic() >= deadline:
            raise TimeoutError("social session refresh lock is busy")
        await asyncio.sleep(_SOCIAL_SESSION_REFRESH_LOCK_POLL_SEC)

    async def _heartbeat() -> None:
        while True:
            await asyncio.sleep(_SOCIAL_SESSION_REFRESH_LOCK_HEARTBEAT_SEC)
            try:
                owned = await asyncio.to_thread(
                    _touch_file_lock_if_owned, lock_path, token
                )
            except OSError:
                continue
            if not owned:
                return

    heartbeat_task = (
        asyncio.create_task(_heartbeat())
        if _SOCIAL_SESSION_REFRESH_LOCK_HEARTBEAT_SEC > 0
        else None
    )
    try:
        yield
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
        release_future = asyncio.get_running_loop().run_in_executor(
            None,
            _release_file_lock,
            lock_path,
            token,
        )
        release_cancelled = False
        while not release_future.done():
            try:
                await asyncio.shield(release_future)
                break
            except asyncio.CancelledError:
                release_cancelled = True
            except Exception:
                if release_cancelled:
                    break
                raise
        if release_cancelled:
            if not release_future.cancelled():
                release_future.exception()
            raise asyncio.CancelledError


@contextmanager
def _social_session_lock(path: Path):
    """Serialize social-session CAS writes with the Electron main process."""
    lock_path = Path(f"{path}{_SOCIAL_SESSION_LOCK_SUFFIX}")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}:{secrets.token_hex(16)}"
    deadline = time.monotonic() + _SOCIAL_SESSION_LOCK_TIMEOUT_SEC
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                stale = (
                    time.time() - lock_path.stat().st_mtime
                ) > _SOCIAL_SESSION_LOCK_STALE_SEC
                if stale:
                    lock_path.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError("social session lock is busy")
            time.sleep(_SOCIAL_SESSION_LOCK_POLL_SEC)
            continue
        try:
            os.write(
                fd,
                json.dumps({"token": token, "created_at": time.time()}).encode("utf-8"),
            )
        except OSError:
            os.close(fd)
            lock_path.unlink(missing_ok=True)
            raise
        else:
            os.close(fd)
            break

    try:
        yield
    finally:
        try:
            current = json.loads(lock_path.read_text(encoding="utf-8"))
            if isinstance(current, dict) and current.get("token") == token:
                lock_path.unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def _write_social_session_record(path: Path, data: dict) -> None:
    with _social_session_lock(path):
        _write_private_json(path, data)


@contextmanager
def _social_session_locks(paths: list[Path]):
    """Fence primary and legacy credentials in the same order for every writer."""
    with ExitStack() as locks:
        for path in sorted(set(paths), key=str):
            locks.enter_context(_social_session_lock(path))
        yield


# Chat sync (services layer) observes the saved session and fences its local
# commits with the same locks the logout/refresh/login writers hold. The lambdas
# look up this module's attributes on every call, so patches here reach it too.
def signed_in_account_state() -> tuple[str, str | None]:
    """Who is signed in, read the way the saved session is resolved.

    ``("signed_in", id)``; ``("signed_in", "")`` for a pre-v2 session that
    carries a token but no account id; ``("signed_out", None)`` when no
    credential holds a token; ``("unknown", None)`` when the file that would
    decide cannot be read. Files are consulted in the snapshot's order
    (social session, its legacy path, then the auth mirror), but a file that
    exists and cannot be read stops the walk: falling through to an older
    file could name an account that is no longer signed in.
    """

    def read(path: Path) -> tuple[str, dict | None]:
        try:
            if not path.exists():
                return "missing", None
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "unreadable", None
        return ("ok", data) if isinstance(data, dict) else ("unreadable", None)

    sources = [(path, "token") for path in _social_session_paths()]
    auth_path = _auth_path()
    if auth_path is not None:
        sources.append((auth_path, "access_token"))
    for path, token_key in sources:
        status, data = read(path)
        if status == "missing":
            continue
        if status == "unreadable":
            return "unknown", None
        token = data.get(token_key)
        if not isinstance(token, str) or not token.strip():
            # Electron leaves a tokenless file behind on logout.
            continue
        return "signed_in", _normalize_local_user_id(data.get("local_user_id"))
    return "signed_out", None


_chat_sync_host.install_saved_session_store(
    saved_session_snapshot=lambda: _desktop_session_snapshot(),
    saved_session_writer_fence=lambda: _social_session_locks(_social_session_paths()),
    signed_in_account_state=signed_in_account_state,
)


def _save_auth_unlocked(data: dict) -> bool:
    """Write community_auth.json without locking; caller must hold the lock."""
    p = _auth_path()
    if not p:
        return False
    try:
        _write_private_json(p, data)
    except OSError as exc:
        logger.warning("card_drop: save auth failed: %s", exc)
        return False
    return True


def _save_auth(data: dict) -> bool:
    social_path = _social_session_path()
    if social_path is None:
        return _save_auth_unlocked(data)
    try:
        with _social_session_lock(social_path):
            return _save_auth_unlocked(data)
    except (OSError, TimeoutError) as exc:
        logger.warning("card_drop: save auth failed: %s", exc)
        return False


def _public_bind_state(auth: dict | None) -> dict:
    """The bind outcome safe to show to local UI: ``{"bound", "error"}`` only.

    Older sessions have no bind field and are treated as bound, which matches
    the normal single-account case. Internal markers such as ``skipped`` and
    ``local_save_failed`` stay in the saved record; no UI reads them.
    """
    bind = (auth or {}).get("bind")
    if not isinstance(bind, dict):
        return {"bound": True, "error": None}
    error = bind.get("error")
    return {
        "bound": bool(bind.get("bound")),
        "error": str(error) if error else None,
    }


def _persist_repaired_bind(
    access_token: str,
    bind: dict,
    *,
    same_account: tuple[str, str] | None = None,
) -> bool:
    """Record a repaired bind without clobbering a concurrent refresh.

    Serialized on the social-session lock rather than one keyed to the auth
    file: ``_persist_refreshed_oauth_tokens`` rewrites ``community_auth.json``
    while holding that lock, so it is the only lock both writers share.

    ``same_account`` (``local_user_id``, ``auth_source``) is for callers that
    hold the account-change locks for the whole bind: a token that rotated in
    the meantime can then only be a refresh of that account, so the bind is
    still recorded for it. Returns whether the bind outcome was written.
    """
    path = _auth_path()
    social_path = _social_session_path()
    if path is None or social_path is None:
        return False
    try:
        with _social_session_lock(social_path):
            current = _read_json_dict(path)
            if not current:
                return False
            mirror_token = str(current.get("access_token") or "").strip()
            if mirror_token != access_token:
                # A mirror token that differs from this bind's token can mean either a newer login or
                # refresh won (do not touch it), or refresh wrote the authoritative social_session.json
                # while the best-effort write to the community_auth.json mirror failed (record the failure, or
                # /auth-status will remain stuck on an old transient error). Decide from the authoritative snapshot.
                social = _desktop_session_snapshot() or {}
                authoritative = str(social.get("access_token") or "").strip()
                mirror_user = _normalize_local_user_id(current.get("local_user_id"))
                mirror_source = _normalize_auth_source(current.get("auth_source"))
                if authoritative != access_token and not (
                    same_account is not None
                    and mirror_user == same_account[0] == social.get("local_user_id")
                    and mirror_source == same_account[1] == social.get("auth_source")
                ):
                    return False
                # A two-file account switch can leave a *newer* auth mirror
                # beside the old social file. Only a matching identity proves
                # that this is a lagging refresh mirror for the same account.
                if not mirror_user or mirror_user != social.get("local_user_id"):
                    return False
                if mirror_source != social.get("auth_source"):
                    return False
                if mirror_token == authoritative:
                    current.pop("bind_session_fingerprint", None)
                else:
                    # Persist the validated bind's session separately: the mirror
                    # may contain either lagging or ahead-of-social credentials.
                    # Rewriting its tokens here could roll back a newer refresh.
                    current["bind_session_fingerprint"] = _desktop_session_fingerprint(social)
            else:
                if same_account is not None:
                    # The mirror may still hold this token after the desktop
                    # host switched accounts in the social session; only
                    # record the bind while the same account is signed in.
                    social = _desktop_session_snapshot() or {}
                    if social.get("local_user_id") != same_account[0]:
                        return False
                current.pop("bind_session_fingerprint", None)
            _write_private_json(path, {**current, "bind": bind})
            return True
    except (OSError, TimeoutError) as exc:
        logger.warning("card_drop: persist repaired bind failed: %s", exc)
        return False


def _credential_dir() -> Path | None:
    path = _auth_path()
    return path.parent if path is not None else None


def _remember_confirmed_owner() -> bool:
    """Carry what the saved login proved about the owner into the device record.

    Runs before that login is replaced or cleared, since its bind outcome goes
    with it. Installs that bound before the device record existed have no
    owner on file; a confirmed bind seeds it. A refused bind is written again
    if the device record never got it (a write that failed at the time), so a
    later login whose bind is inconclusive still finds the conflict.
    """
    directory = _credential_dir()
    # Read the saved login and write what it proved as one step against the
    # device record: a newer login's outcome, recorded under the same lock,
    # either lands first (and this reads the newer login) or after.
    with community_device_hold.record_lock:
        # A hold this process could not write (for example a conflict a
        # rebind found while the login's own bind still says bound) must reach
        # disk before the login goes, or a restart would forget it.
        latched_saved = community_device_hold.persist_latched_hold(directory)
        return _remember_saved_login(directory) and latched_saved


def _remember_saved_login(directory: Path | None) -> bool:
    auth = _load_auth() or {}
    account = _normalize_local_user_id(auth.get("local_user_id"))
    if auth.get(DEVICE_HOLD_PENDING):
        # A logout tombstone is the only copy of a hold the device record could
        # not take. Move it there first; while that fails, keep the tombstone.
        return community_device_hold.record_bind_outcome(
            directory, {"bound": False, "error": _BIND_OWNERSHIP_CONFLICT}, account,
        )
    # The social session is authoritative and can be ahead of the mirror (its
    # write can succeed when the mirror's fails). An account signed in there
    # that the mirror does not describe never proved it owns the device.
    social = _desktop_session_snapshot() or {}
    social_account = _normalize_local_user_id(social.get("local_user_id"))
    if social_account and social_account != account:
        if not community_device_hold.record_session_account(directory, social_account):
            return False
    bind = auth.get("bind")
    if bind is None and account and auth.get("access_token"):
        # Sessions saved before bind outcomes were recorded count as bound,
        # the same compatibility rule /auth-status applies.
        community_device_hold.remember_owner(directory, account)
        return True
    if not isinstance(bind, dict):
        return True
    if bind.get("bound") is True:
        community_device_hold.remember_owner(directory, account)
        return True
    recorded = True
    if bind.get("error") == _BIND_OWNERSHIP_CONFLICT:
        # record_bind_outcome latches the hold in memory if the write fails,
        # so the conflict survives this login being replaced or cleared.
        recorded = community_device_hold.record_bind_outcome(directory, bind, account)
    # This login never proved it owns the device. Note that it used it, even
    # if the process stopped between saving the login and recording that, so
    # its unsynced memories stay held once it is replaced or logged out.
    return community_device_hold.record_session_account(directory, account) and recorded


def _carry_unwritten_hold(bind: dict) -> dict:
    """Keep a hold that only lives in memory in the bind a new login saves.

    Run after ``_remember_confirmed_owner`` for the login being replaced: if
    the device record still could not take the hold, the new login's saved
    bind becomes the copy on disk. An inconclusive bind (cloud unreachable,
    skipped) is replaced by the conflict; a successful bind is kept, since it
    proves ownership and clears the hold once recorded.
    """
    if not community_device_hold.hold_latched() or bind.get("bound") is True:
        return bind
    return {**bind, "error": _BIND_OWNERSHIP_CONFLICT, "bound": False}


def _record_device_hold(bind: dict, local_user_id: str) -> bool:
    """Record what a login or bind as ``local_user_id`` proved about the device owner.

    See utils.community_device_hold: header-only uploads wait while a
    refused bind is on record, and once an account other than the confirmed
    owner has used this device, until a bind confirms who owns it. A hold
    that cannot be written is latched in memory instead of opening uploads.
    """
    directory = _credential_dir()
    with community_device_hold.record_lock:
        recorded = community_device_hold.record_bind_outcome(directory, bind, local_user_id)
        if not (isinstance(bind, dict) and bind.get("bound") is True):
            recorded = community_device_hold.record_session_account(directory, local_user_id) and recorded
    if not recorded:
        logger.warning("card_drop: device hold record not written; holding uploads in memory")
    return recorded


def _settle_bind_check(
    check: bool | None, cloud_bind: dict, local_user_id: str, saved_bind: dict | None,
) -> bool:
    """Record a login's bind answer, then release the hold its check put on disk.

    ``saved_bind`` is the outcome the saved login carries, or None when the
    login was not saved. While the answer is not on disk, or leaves the owner
    unknown, the check keeps holding, so a restart cannot forget it.
    """
    directory = _credential_dir()
    with community_device_hold.record_lock:
        if saved_bind is not None:
            recorded = _record_device_hold(saved_bind, local_user_id)
        else:
            recorded = community_device_hold.record_unsaved_bind(directory, cloud_bind, local_user_id)
        if recorded:
            recorded = community_device_hold.end_bind_check(directory, check, cloud_bind)
    return recorded


def _save_social_session_unlocked(
    path: Path,
    base: str,
    access: str | None,
    refresh: str | None,
    *,
    local_user_id: str,
    auth_source: str,
    auth_public_url: str | None = None,
    client_id: str | None = None,
    login_epoch: str | None = None,
) -> bool:
    """Write social session without acquiring lock; caller must hold it."""
    normalized_user_id = _normalize_local_user_id(local_user_id)
    normalized_source = _normalize_auth_source(auth_source)
    if not access or not normalized_user_id or not normalized_source:
        return False
    data = {
        "schema_version": _SOCIAL_SESSION_SCHEMA_VERSION,
        "baseUrl": (base or _social_base_url()).strip().rstrip("/"),
        "token": access,
        "access_token": access,
        "local_user_id": normalized_user_id,
        "auth_source": normalized_source,
    }
    if refresh:
        data["refresh_token"] = refresh
    auth_url = (auth_public_url or "").strip().rstrip("/")
    if auth_url:
        data["auth_public_url"] = auth_url
    oauth_client = (client_id or "").strip()
    if oauth_client:
        data["client_id"] = oauth_client
    epoch = (login_epoch or "").strip()
    if epoch:
        data["login_epoch"] = epoch
    try:
        _write_private_json(path, data)
    except OSError as exc:
        logger.warning("card_drop: save social session failed: %s", exc)
        return False
    return True


def _save_social_session(
    base: str,
    access: str | None,
    refresh: str | None,
    *,
    local_user_id: str,
    auth_source: str,
    auth_public_url: str | None = None,
    client_id: str | None = None,
    login_epoch: str | None = None,
) -> bool:
    p = _social_session_path()
    if not p:
        return False
    try:
        with _social_session_lock(p):
            return _save_social_session_unlocked(
                p,
                base,
                access,
                refresh,
                local_user_id=local_user_id,
                auth_source=auth_source,
                auth_public_url=auth_public_url,
                client_id=client_id,
                login_epoch=login_epoch,
            )
    except (OSError, TimeoutError) as exc:
        logger.warning("card_drop: save social session failed: %s", exc)
        return False


def _persist_session_credentials(
    auth_payload: dict,
    bind: dict,
    base: str,
    access: str,
    refresh: str | None,
    *,
    local_user_id: str,
    auth_source: str,
) -> bool:
    """Persist both desktop credential files; return whether either was written."""
    login_epoch = str(auth_payload.get("login_epoch") or "").strip() or secrets.token_hex(16)
    auth_record = {**auth_payload, "login_epoch": login_epoch}
    auth_saved = _save_auth(auth_record)
    social_saved = _save_social_session(
        base,
        access,
        refresh,
        local_user_id=local_user_id,
        auth_source=auth_source,
        login_epoch=login_epoch,
    )
    if not (auth_saved and social_saved):
        bind["local_save_failed"] = True
        # If auth was written before the Electron session failed, persist the
        # partial-success marker there as well so auth-status can surface it.
        if auth_saved:
            _save_auth({**auth_payload, "login_epoch": login_epoch})
    if auth_saved or social_saved:
        # Any credential publication can represent an account switch or token
        # rotation. Existing browser delegates must be reissued for that session.
        _clear_native_delegates()
    return auth_saved or social_saved


def _persist_session_identity_metadata(
    snapshot: dict,
    local_user_id: str,
    auth_source: str,
) -> bool:
    """Upgrade a validated legacy session without copying the request's bearer.

    Electron may rotate the file while the cloud identity lookup is in flight.
    Merge only into the exact credential snapshot that was validated, preserving
    refresh-manager fields instead of reconstructing (and potentially rolling
    back) the whole session record.
    """
    normalized_user_id = _normalize_local_user_id(local_user_id)
    normalized_source = _normalize_auth_source(auth_source)
    if not normalized_user_id or not normalized_source:
        return False

    expected_access = str(snapshot.get("access_token") or "").strip()
    expected_base = str(snapshot.get("base_url") or _social_base_url()).strip().rstrip("/")
    expected_refresh = str(snapshot.get("refresh_token") or "").strip()
    paths = _social_session_paths()
    try:
        # The fallback creation and auth mirror update must share the same
        # fence as deletion, not just the write to an individual social file.
        with _social_session_locks(paths):
            auth = _load_auth()
            for path in paths:
                data = _read_json_dict(path)
                access = str((data or {}).get("token") or "").strip()
                if not data or not access:
                    continue
                base = str(data.get("baseUrl") or _social_base_url()).strip().rstrip("/")
                refresh = str(data.get("refresh_token") or "").strip()
                if (access, base, refresh) != (
                    expected_access, expected_base, expected_refresh,
                ):
                    return False
                _write_private_json(path, {
                    **data,
                    "schema_version": _SOCIAL_SESSION_SCHEMA_VERSION,
                    "local_user_id": normalized_user_id,
                    "auth_source": normalized_source,
                })
                break
            else:
                # Only a still-current auth-only session can create its social
                # companion. A snapshot validated before logout is not enough.
                if not auth or not paths or (
                    str(auth.get("access_token") or "").strip(),
                    str(auth.get("refresh_token") or "").strip(),
                ) != (expected_access, expected_refresh):
                    return False
                if not _save_social_session_unlocked(
                    paths[0],
                    expected_base,
                    expected_access,
                    expected_refresh or None,
                    local_user_id=normalized_user_id,
                    auth_source=normalized_source,
                    login_epoch=str(auth.get("login_epoch") or ""),
                ):
                    return False

            if auth is not None:
                # Do not apply an older identity to a newer auth mirror.
                if str(auth.get("access_token") or "").strip() != expected_access:
                    return False
                user = auth.get("user") if isinstance(auth.get("user"), dict) else {}
                return _save_auth_unlocked({
                    **auth,
                    "schema_version": _SOCIAL_SESSION_SCHEMA_VERSION,
                    "local_user_id": normalized_user_id,
                    "auth_source": normalized_source,
                    "user": {**user, "id": normalized_user_id},
                })
            return True
    except (OSError, TimeoutError) as exc:
        logger.warning("card_drop: save social identity metadata failed: %s", exc)
        return False


DEVICE_HOLD_PENDING = community_device_hold.DEVICE_HOLD_PENDING


def _tombstone_auth_mirror(auth_path: Path) -> bool:
    """Strip every credential from the auth mirror but keep its bind and hold."""
    auth = _read_json_dict(auth_path) or {}
    tombstone = {
        "local_user_id": auth.get("local_user_id"),
        "bind": auth.get("bind"),
        DEVICE_HOLD_PENDING: True,
    }
    try:
        _write_private_json(auth_path, tombstone)
        return True
    except OSError as exc:
        logger.warning("card_drop: cannot keep the device hold through logout: %s", exc)
        return False


def _unlink_credentials(paths: list[Path]) -> bool:
    success = True
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            success = False
            logger.warning("card_drop: clear credential failed for %s: %s", path, exc)
    return success


def _clear_auth() -> bool:
    auth_path = _auth_path()
    # The auth mirror is handled under the lock below: deleted, or turned into
    # a tombstone if its hold could not reach the device record.
    paths = [path for path in _social_session_paths() if path != auth_path]
    if auth_path is not None:
        # Cancel in-flight OAuth before its credential commit under this same lock.
        paths.append(auth_path.parent / "community_oauth_pending.json")
    paths = list(dict.fromkeys(paths))
    if auth_path is None:
        logger.warning("card_drop: cannot resolve auth path while clearing credentials")
    success = auth_path is not None
    # Deleting community_auth.json must also happen under the social-session lock: otherwise
    # _persist_repaired_bind could read the old record under the lock and write it back after this deletion;
    # logout would clear only the social file while the mirror returns, and clear would incorrectly report failure.
    try:
        with _social_session_locks(_social_session_paths()):
            # Read the login and record what it knew about the device owner
            # under the same lock every login writer takes, so a newer login
            # cannot change the hold between this read and its write.
            hold_saved = _remember_confirmed_owner()
            if auth_path is not None:
                if hold_saved:
                    paths.append(auth_path)
                elif not _tombstone_auth_mirror(auth_path):
                    # The device record could not take this login's hold. The
                    # mirror becomes a tombstone that drops every credential
                    # but keeps the hold across a restart. If even that fails,
                    # keep the mirror and report the logout as failed (callers
                    # retry) rather than let uploads resume.
                    success = False
            success = _unlink_credentials(paths) and success
            for path in paths:
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    success = False
                    logger.warning("card_drop: cannot verify credential clear for %s: %s", path, exc)
                else:
                    success = False
                    logger.warning("card_drop: credential still exists after clear: %s", path)
            if success:
                _clear_native_delegates()
                # A post-logout guest can mint a ticket as soon as these file
                # locks are released, so invalidate older proofs before then.
                with _native_sync_tickets_lock:
                    _native_sync_tickets.clear()
    except (OSError, TimeoutError) as exc:
        success = False
        logger.warning("card_drop: clear credentials failed to fence writers: %s", exc)
    return success


def _access_token() -> str | None:
    session = _desktop_session_snapshot()
    return session.get("access_token") if session else None


async def _lookup_cloud_identity(base: str, access: str) -> _CloudIdentityLookup:
    """Validate one bearer with Servers without logging or persisting it."""
    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC) as client:
            response = await client.get(
                f"{base}/api/users/me",
                headers={"Authorization": f"Bearer {access}"},
            )
    except (httpx.HTTPError, OSError):
        return _CloudIdentityLookup(None, 503, "unavailable")

    if response.status_code >= 400:
        failure = "unavailable" if response.status_code >= 500 else "rejected"
        return _CloudIdentityLookup(None, response.status_code, failure)
    try:
        payload = response.json() or {}
    except (ValueError, TypeError):
        return _CloudIdentityLookup(None, 502, "malformed")
    if not isinstance(payload, dict):
        return _CloudIdentityLookup(None, 502, "malformed")
    user = payload.get("user")
    if not isinstance(user, dict):
        return _CloudIdentityLookup(None, 502, "malformed")
    local_user_id = _normalize_local_user_id(user.get("id"))
    auth_source = _normalize_auth_source(payload.get("auth_source"))
    if not local_user_id or not auth_source:
        return _CloudIdentityLookup(None, 502, "malformed")
    return _CloudIdentityLookup(
        _CloudIdentity(
            local_user_id=local_user_id,
            auth_source=auth_source,
            user=user,
        ),
        200,
    )


async def _resolve_saved_desktop_identity(base: str) -> _CloudIdentityLookup:
    """Return persisted UUID metadata, securely upgrading pre-v2 sessions."""
    for _attempt in range(3):
        snapshot = await asyncio.to_thread(_desktop_session_snapshot)
        if snapshot is None:
            return _CloudIdentityLookup(None, 200, "missing")
        local_user_id = snapshot.get("local_user_id") or ""
        auth_source = snapshot.get("auth_source") or ""
        if local_user_id and auth_source:
            return _CloudIdentityLookup(
                _CloudIdentity(local_user_id, auth_source, {}),
                200,
            )

        lookup = await _lookup_cloud_identity(base, snapshot["access_token"])
        if lookup.identity is None:
            return lookup
        if await asyncio.to_thread(
            _persist_session_identity_metadata,
            snapshot,
            lookup.identity.local_user_id,
            lookup.identity.auth_source,
        ):
            return lookup

        current = await asyncio.to_thread(_desktop_session_snapshot)
        if current is not None and all(
            current.get(field) == snapshot.get(field)
            for field in ("base_url", "access_token", "refresh_token")
        ):
            # Metadata persistence failed, but the validated desktop credential
            # did not change. The proof remains valid for this request.
            return lookup
        # A concurrent refresh/account switch won. Re-resolve the current file
        # rather than comparing the request against stale identity A.
    return _CloudIdentityLookup(None, 503, "unavailable")


async def _request_desktop_session_auth(base: str, access: str) -> _BrowserAuth:
    """Validate a Desktop bearer and return its verified local user principal."""
    request_lookup = await _lookup_cloud_identity(base, access)
    if request_lookup.identity is None:
        state = (
            "unavailable"
            if request_lookup.failure in {"unavailable", "malformed"}
            else "mismatch"
        )
        return _BrowserAuth(state)
    desktop_lookup = await _resolve_saved_desktop_identity(base)
    if desktop_lookup.identity is None:
        state = (
            "unavailable"
            if desktop_lookup.failure in {"unavailable", "malformed"}
            else "mismatch"
        )
        return _BrowserAuth(state)
    if secrets.compare_digest(
        request_lookup.identity.local_user_id,
        desktop_lookup.identity.local_user_id,
    ):
        return _BrowserAuth(
            "match",
            request_lookup.identity.local_user_id,
        )
    return _BrowserAuth("mismatch")


async def _request_matches_desktop_session(base: str, access: str) -> str:
    """Return ``match``, ``mismatch``, or ``unavailable`` for a request bearer."""
    return (await _request_desktop_session_auth(base, access)).state or "mismatch"


async def _store_session(
    base: str,
    access: str | None,
    refresh: str | None,
    user: dict,
    *,
    auth_source: str = "legacy",
    bind_client: bool = True,
) -> dict:
    """Store JWTs and optionally bind the legacy guest client to the user.

    Email/password and Steam login share this path. The bind result is persisted
    and exposed through auth-status so client-binding conflicts are visible. A
    browser native-session sync deliberately skips client binding: forge credits
    belong to the installation and must remain readable after switching accounts.
    """
    local_user_id = _normalize_local_user_id(user.get("id"))
    normalized_source = _normalize_auth_source(auth_source)
    if not access or not local_user_id or not normalized_source:
        raise _InvalidIdentityResponse()

    # Bind before publishing either local credential file, so the saved login
    # carries its bind outcome. Every bind failure, including a device that is
    # still bound to another account, leaves the cloud-validated login usable:
    # device ownership only decides where guest assets migrate, never which
    # account may sign in on this machine.
    bind: dict = {"bound": False, "error": None}
    await asyncio.to_thread(_remember_confirmed_owner)
    cid = await asyncio.to_thread(_get_client_id) if bind_client else None
    check = None
    if bind_client and cid:
        check = await asyncio.to_thread(community_device_hold.begin_bind_check, _credential_dir())
    if not bind_client:
        bind["skipped"] = "native_session_sync"
    elif not cid:
        bind["error"] = "client_not_registered"
    elif check is None:
        # The answer could not be kept across a restart; do not ask.
        bind["error"] = "local_bind_state_not_saved"
    elif access:
        try:
            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC) as client:
                r = await client.post(
                    f"{base}/api/auth/bind-client",
                    headers={"Authorization": f"Bearer {access}"},
                    json={"client_id": cid},
                )
            if r.status_code < 400:
                bind["bound"] = True
            elif r.status_code >= 500:
                # A server or proxy error does not prove the bind was not
                # committed; treat it like a request that got no answer.
                bind["error"] = community_device_hold.CLOUD_UNREACHABLE
                logger.info("card_drop: bind-client returned %s", r.status_code)
            else:
                try:
                    bind["error"] = r.json().get("detail") or f"http_{r.status_code}"
                except (ValueError, KeyError, AttributeError):
                    bind["error"] = f"http_{r.status_code}"
                logger.info("card_drop: bind-client returned %s: %s", r.status_code, bind["error"])
        except (httpx.HTTPError, OSError) as exc:
            bind["error"] = community_device_hold.CLOUD_UNREACHABLE
            logger.info("card_drop: bind-client after login failed: %s", exc)

    from main_routers import community_oauth

    cloud_bind = bind
    bind = _carry_unwritten_hold(bind)
    auth_payload = {
        "schema_version": _SOCIAL_SESSION_SCHEMA_VERSION,
        "access_token": access,
        "refresh_token": refresh,
        "local_user_id": local_user_id,
        "auth_source": normalized_source,
        "user": community_oauth._persisted_user_profile(user, local_user_id),
        "bind": bind,
    }
    published = await asyncio.to_thread(
        _persist_session_credentials,
        auth_payload,
        bind,
        base,
        access,
        refresh,
        local_user_id=local_user_id,
        auth_source=normalized_source,
    )
    # A login that saved nothing never used this device; it must not leave a
    # hold behind that pauses the owner's uploads, unless its answer shows the
    # login left in place would upload to another account.
    await asyncio.to_thread(
        _settle_bind_check, check, cloud_bind, local_user_id, bind if published else None,
    )
    return bind


async def _finish_login(base: str, login_out: dict) -> tuple[dict, dict]:
    """Complete email/password login by storing JWTs and binding the client."""
    tokens = login_out.get("tokens") or {}
    user = login_out.get("user") or {}

    try:
        # Device checks run one at a time; see community_device_hold.begin_bind_check.
        async with community_device_hold.ownership_lock:
            bind = await _store_session(
                base,
                tokens.get("access_token"),
                tokens.get("refresh_token"),
                user,
                auth_source="legacy",
            )
    except _InvalidIdentityResponse as exc:
        raise HTTPException(status_code=502, detail=exc.detail) from exc
    return user, bind


# ---- Steam login: open browser to cloud OpenID → cloud validates and redirects to local /steam-callback ----
# CSRF/session-fixation protection: /steam-callback accepts access_token in the query string and is a local endpoint; a malicious website
# could make a cross-origin GET with an attacker token (binding the user's guest card to the attacker's account). Use a one-time pending marker
# to limit callbacks to a short window after the user explicitly clicked Steam login, blocking unsolicited calls.
_STEAM_PENDING_FILENAME = "community_steam_pending.json"
_STEAM_PENDING_TTL_SEC = 600  # Callback must complete within 10 minutes after clicking login


def _steam_pending_path() -> Path | None:
    p = _auth_path()
    return (p.parent / _STEAM_PENDING_FILENAME) if p else None


def _pkce_pair() -> tuple[str, str]:
    """Build a PKCE S256 pair ``(code_verifier, code_challenge)`` (RFC 7636).

    The verifier is kept locally (pending file); the challenge is
    ``base64url(sha256(verifier))`` without padding and is sent on the authorize
    URL. The cloud stores the challenge with the one-time code and checks the
    verifier on token exchange, binding the short code to this NEKO instance.
    Verifier uses ``token_urlsafe(32)`` (43 chars; RFC 43..128 unreserved).
    """
    verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _mark_steam_pending() -> tuple[str, str] | None:
    """Write a one-shot pending marker; return ``(state, code_challenge)``.

    ``state`` is an unguessable CSRF token (checked locally against login-CSRF).
    ``code_challenge`` is the PKCE S256 challenge put on the authorize URL; the
    matching ``code_verifier`` is stored in the pending file and only shown on
    token exchange. Returns ``None`` when persistence fails (no path / write
    error) so callers abort the login entry instead of sending the user into a
    Steam flow that cannot be verified locally.
    """
    state = secrets.token_urlsafe(24)
    verifier, challenge = _pkce_pair()
    p = _steam_pending_path()
    if not p:
        return None
    try:
        _write_private_json(
            p,
            {"ts": time.time(), "state": state, "code_verifier": verifier},
        )
    except OSError as exc:
        logger.debug("card_drop: mark steam pending failed: %s", exc)
        return None
    return state, challenge


def _consume_steam_pending(state: str) -> tuple[bool, str | None]:
    """Consume the one-shot pending marker (exists, fresh, state matches).

    Returns ``(ok, code_verifier)``. On success, ``code_verifier`` is the stored
    PKCE verifier (``None`` for legacy markers without it — exchange omits
    verifier for backward compatibility). Delete the marker only when it is
    corrupt, expired, or the state matches; keep it until TTL on mismatch so a
    wrong-state callback cannot DoS a legitimate login. If state matches but
    delete fails, return ``(False, None)`` to preserve one-shot semantics.
    """
    p = _steam_pending_path()
    if not p or not p.exists():
        return False, None
    data: object = {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        data = {}

    def _drop() -> None:
        try:
            p.unlink()
        except OSError:
            pass

    if not isinstance(data, dict):
        _drop()
        return False, None
    try:
        ts = float(data.get("ts", 0) or 0)
    except (TypeError, ValueError):
        ts = 0.0
    stored_state = data.get("state") or ""
    stored_verifier = data.get("code_verifier")
    if not isinstance(stored_verifier, str) or not stored_verifier:
        stored_verifier = None
    if not stored_state or not isinstance(state, str) or not state:
        _drop()
        return False, None
    if not (bool(ts) and (time.time() - ts) <= _STEAM_PENDING_TTL_SEC):
        _drop()  # Expired: clear it
        return False, None
    if not secrets.compare_digest(str(stored_state), state):
        return False, None  # State mismatch: retain the marker so a valid callback can still succeed within TTL.
    try:
        p.unlink()
    except OSError as exc:
        logger.debug("card_drop: consume steam pending failed: %s", exc)
        return False, None
    return True, stored_verifier


@router.get("/auth-status", summary="社区登录状态")
async def auth_status_endpoint(request: Request):
    # Source metadata alone is not identity. Use the same verified instance
    # boundary as OAuth queries before reading or refreshing account credentials.
    from main_routers import community_oauth
    if await community_oauth._account_request_identity(request) is None or not _local_request_source_allowed(request):
        return JSONResponse(
            {"detail": "origin_not_allowed"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    # Validate the bearer (and refresh OAuth sessions when necessary) before
    # telling the UI that it is logged in.  Import lazily to keep the router
    # modules' existing dependency direction intact.
    status = await community_oauth.resolve_saved_oauth_status()
    if status["logged_in"]:
        a = status["auth"]
        u = a.get("user") if isinstance(a.get("user"), dict) else {}
        return {
            "logged_in": True,
            "user": community_oauth._public_user_profile(u),
            "bind": _public_bind_state(a),
        }
    # If cloud validation is temporarily unavailable, the local session still exists; the frontend uses this to distinguish "explicitly logged out" from "status unknown",
    # so do not tell the user to log in for the latter.
    return {
        "logged_in": False,
        "user": None,
        "bind": None,
        "session_saved": community_oauth.status_session_saved(status),
    }


@router.get("/sync-ticket", summary="签发一次性社区网页登录态同步票据")
async def sync_ticket_endpoint(request: Request):
    """Issue a short-lived ticket readable only by the local NEKO page.

    Minting uses the same browser boundary as /native-delegate, with Fetch
    Metadata and local Origin checks. These headers do not authenticate raw
    local processes, which can forge them. Bearer redemption additionally
    requires the ticket to match its persisted issuing session.
    """
    if not _local_ui_request_source_allowed(request):
        return JSONResponse(
            {"detail": "origin_not_allowed"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    try:
        # Resolve first, as for native delegates: redemption performs this same
        # refresh/identity backfill and must not invalidate a just-minted proof.
        # Missing or offline sessions still retain the guest-bind ticket path.
        await _native_delegate_session_snapshot()
        ticket = await asyncio.to_thread(_issue_sync_ticket_for_session)
    except (OSError, TimeoutError):
        return JSONResponse(
            {"detail": "desktop_session_busy"}, status_code=503,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    return JSONResponse(
        {"sync_ticket": ticket, "expires_in": _SYNC_TICKET_TTL_SEC},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _issue_sync_ticket_for_session() -> str:
    with _social_session_locks(_social_session_paths()):
        return _issue_sync_ticket(_desktop_session_fingerprint(_desktop_session_snapshot()))


def _load_auth_for_verified_session(snapshot: dict) -> dict | None:
    """Read the mirror only while the remotely verified session still owns it."""
    try:
        with _social_session_locks(_social_session_paths()):
            auth = _load_auth() or {}
            if _desktop_session_fingerprint(_desktop_session_snapshot()) != _desktop_session_fingerprint(snapshot):
                return None
            return auth
    except (OSError, TimeoutError):
        return None


def _consume_sync_ticket_for_verified_session(
    sync_ticket: object,
    access_token: str,
) -> str:
    """Consume the ticket only while the verified session still owns the file.

    Returns "ok", "changed" (desktop session was replaced / lock busy; ticket
    preserved), or "invalid" (the ticket itself is spent).
    """
    try:
        # The Electron main process takes this same lock for logout / account
        # switch / token refresh, so its write either completed before this
        # scope (the re-read below mismatches -> 409) or it waits until the
        # ticket is consumed and the response is already being queued.
        with _social_session_locks(_social_session_paths()):
            current = _desktop_session_snapshot()
            current_token = str((current or {}).get("access_token") or "").strip()
            if current_token != access_token:
                return "changed"
            return "ok" if _consume_sync_ticket(
                sync_ticket, session_fingerprint=_desktop_session_fingerprint(current)
            ) else "invalid"
    except (OSError, TimeoutError) as exc:
        # A concurrent writer is holding the lock; assume the session is being
        # replaced and keep the ticket for a retry.
        logger.warning("card_drop: sync ticket consume fenced off: %s", exc)
        return "changed"


def _handoff_return_url(return_to: str | None, audience: str) -> str | None:
    """Accept only same-origin return URLs under the configured social base."""
    base = (audience or "").strip().rstrip("/")
    if not base:
        return None
    candidate = (return_to or base).strip() or base
    try:
        parsed = urlparse(candidate)
        base_parsed = urlparse(base)
    except (TypeError, ValueError):
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if not _same_originish(candidate, base):
        return None
    path = parsed.path or "/cards"
    if not path.startswith("/"):
        path = "/" + path
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{base_parsed.scheme}://{base_parsed.netloc}{path}{query}"


async def _native_delegate_session_snapshot(
    *, revalidate_replacement: bool = False,
) -> tuple[dict | None, str]:
    """Refresh, validate, and load a fingerprintable desktop session.

    ``revalidate_replacement`` lets a caller that cannot retry on its own (the
    handoff navigation lands on a static page) validate a session replaced
    after the first cloud check once more, instead of reporting it busy.
    """
    # Pet requests this endpoint before its separate auth-status probe. Resolve
    # OAuth first so a just-refreshed access token cannot invalidate the newly
    # issued delegate immediately after the community tab opens.
    from main_routers import community_oauth

    for _ in range(2 if revalidate_replacement else 1):
        status = await community_oauth.resolve_saved_oauth_status()
        if not status.get("logged_in"):
            return None, (
                "unavailable" if community_oauth.status_session_saved(status) else "missing"
            )

        snapshot = await asyncio.to_thread(_desktop_session_snapshot)
        if snapshot is None:
            return None, "missing"
        verified = status.get("snapshot") or {}
        credentials_changed = any(
            snapshot.get(key) != verified.get(key)
            for key in ("base_url", "access_token", "refresh_token")
        )
        identity_changed = any(
            verified.get(key) and snapshot.get(key) != verified.get(key)
            for key in ("local_user_id", "auth_source")
        )
        if not (credentials_changed or identity_changed):
            break
    else:
        # A local replacement after cloud validation is not itself validated,
        # but a session still exists -- usually a concurrent token refresh.
        # Report it as retryable (503) rather than as a logout (409). Proof
        # callers retry on their own instead of paying for a second cloud
        # validation here; only the handoff opts into one revalidation.
        return None, "unavailable"
    # A concurrent proof request may have backfilled missing identity metadata
    # for these same validated credentials. Preserve that verified enrichment.
    if _desktop_session_fingerprint(snapshot):
        return snapshot, ""

    base = str(snapshot.get("base_url") or _social_base_url()).strip().rstrip("/")
    lookup = await _resolve_saved_desktop_identity(base)
    if lookup.identity is None:
        return None, lookup.failure or "rejected"

    # Delegate validation re-reads the persisted desktop session on every use.
    # Issue only after the verified legacy identity was durably backfilled.
    snapshot = await asyncio.to_thread(_desktop_session_snapshot)
    if snapshot is None or not _desktop_session_fingerprint(snapshot):
        return None, "unavailable"
    return snapshot, ""


@router.get("/native-delegate", summary="签发短时 scoped native delegate（facts）")
async def native_delegate_endpoint(request: Request):
    """Mint a reusable short-lived proof for the community Web tab.

    Issued only from the trusted local NEKO UI (never from the community Origin).
    The Web tab presents this bearer to facts endpoints instead of the platform
    OAuth access token, so a rogue localhost listener cannot harvest refreshable
    Web credentials. Forge-credit reads go directly to the cloud with OAuth.
    """
    if not _local_ui_request_source_allowed(request):
        return JSONResponse(
            {"detail": "origin_not_allowed"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    if not client_registration.proof_transport_allowed(_social_base_url()):
        # The delegate rides in the community URL fragment; never hand it to a
        # plaintext page off loopback, same rule as /social-session-init.
        return JSONResponse(
            {"detail": "insecure_transport"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    snapshot, failure = await _native_delegate_session_snapshot()
    local_user_id = (snapshot or {}).get("local_user_id") or ""
    session_fingerprint = _desktop_session_fingerprint(snapshot)
    if not snapshot or not local_user_id or not session_fingerprint:
        unavailable = failure in {"unavailable", "malformed"}
        return JSONResponse(
            {
                "detail": (
                    "identity_verification_unavailable"
                    if unavailable
                    else "desktop_login_required"
                )
            },
            status_code=503 if unavailable else 409,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    audience = _social_base_url()
    delegate = _issue_native_delegate(
        local_user_id=str(local_user_id),
        audience=audience,
        session_fingerprint=session_fingerprint,
        account_fingerprint=_delegate_account_fingerprint(snapshot),
    )
    return JSONResponse(
        {
            "native_delegate": delegate,
            "expires_in": _NATIVE_DELEGATE_TTL_SEC,
            "scopes": sorted(_NATIVE_DELEGATE_SCOPES),
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.get("/native-delegate/handoff", summary="浏览器回跳领取 scoped native delegate")
async def native_delegate_handoff_endpoint(
    request: Request,
    return_to: str | None = Query(default=None, max_length=2048),
):
    """Bounce the community tab through NEKO to attach ``#native_delegate``.

    Only a same-origin Pet navigation may enter this compatibility path;
    ``return_to`` must stay on the configured social origin.
    """
    if not _local_ui_request_source_allowed(request):
        return JSONResponse(
            {"detail": "origin_not_allowed"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    audience = _social_base_url()
    dest = _handoff_return_url(return_to, audience)
    if not dest:
        return JSONResponse(
            {"detail": "return_to_not_allowed"},
            status_code=400,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    if not client_registration.proof_transport_allowed(audience):
        return JSONResponse(
            {"detail": "insecure_transport"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    # A top-level navigation cannot retry a busy 503 by itself: validate a
    # session rotated mid-check once more before showing the static error page.
    snapshot, failure = await _native_delegate_session_snapshot(
        revalidate_replacement=True,
    )
    local_user_id = (snapshot or {}).get("local_user_id") or ""
    session_fingerprint = _desktop_session_fingerprint(snapshot)
    if not snapshot or not local_user_id or not session_fingerprint:
        unavailable = failure in {"unavailable", "malformed"}
        return HTMLResponse(
            "<!doctype html><meta charset=utf-8><title>需要 Desktop 登录</title>"
            "<body style='font-family:sans-serif;padding:40px'>"
            + (
                "<h1>暂时无法验证 Desktop 登录状态</h1>"
                "<p>请稍后重试打开猫娘社区。</p>"
                if unavailable
                else "<h1>请先在 N.E.K.O. 桌宠完成社区登录</h1>"
                "<p>登录后再打开猫娘社区，铸造券即可连接本机账本。</p>"
            )
            + "</body>",
            status_code=503 if unavailable else 409,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    delegate = _issue_native_delegate(
        local_user_id=str(local_user_id),
        audience=audience,
        session_fingerprint=session_fingerprint,
        account_fingerprint=_delegate_account_fingerprint(snapshot),
    )
    return RedirectResponse(
        f"{dest}#native_delegate={quote(delegate, safe='')}",
        status_code=302,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.options("/social-session-init", summary="社区网页复用 Desktop 登录态预检")
async def social_session_init_options(request: Request):
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    if not client_registration.proof_transport_allowed(_social_base_url()):
        return JSONResponse(
            {"detail": "insecure_transport"}, status_code=403, headers=cors
        )
    return JSONResponse({"ok": True}, headers=cors)


@router.post("/social-session-init", summary="一次性消费 native_sync ticket，交付 Desktop OAuth 会话")
async def social_session_init_endpoint(request: Request, payload: dict = Body(...)):
    """Hand the Desktop OAuth session to the community tab so it logs in once.

    The community SPA (opened by NEKO with a ``#native_sync`` ticket) redeems
    that one-time ticket here. In exchange it receives the Desktop
    ``neko-servers-desktop-*`` access token, which N.E.K.O.Servers already
    accepts (``AUTH_ALLOWED_DESKTOP_CLIENT_IDS``). The SPA then runs its normal
    ``/api/auth/session/bootstrap`` and publishes the session, so no second
    browser login is needed.

    The refresh token stays here: Desktop is the sole owner of that rotating
    family, and a second independent rotator would invalidate both sides. The
    community session therefore lives as long as the handed-over access token.

    Direction is Python → SPA over the allowlisted community Origin only; the
    Web tab never sends its own bearer to localhost. Ticket is single-use, and
    is consumed only once the response is known to be deliverable.
    """
    if not (request.headers.get("origin") or "").strip():
        # Require the browser-origin contract even though raw local clients
        # can forge Origin; this check alone is not process authentication.
        return JSONResponse(
            {"detail": "origin_required"},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    if not client_registration.proof_transport_allowed(_social_base_url()):
        return JSONResponse(
            {"detail": "insecure_transport"}, status_code=403, headers=cors
        )
    sync_ticket = payload.get("sync_ticket") or payload.get("syncTicket")
    if not _sync_ticket_is_valid(sync_ticket):
        return JSONResponse(
            {"detail": "invalid_sync_ticket"}, status_code=403, headers=cors
        )
    snapshot, failure = await _native_delegate_session_snapshot()
    access_token = str((snapshot or {}).get("access_token") or "").strip()
    local_user_id = str((snapshot or {}).get("local_user_id") or "").strip()
    if not snapshot or not access_token or not local_user_id:
        unavailable = failure in {"unavailable", "malformed"}
        return JSONResponse(
            {
                "detail": (
                    "identity_verification_unavailable"
                    if unavailable
                    else "desktop_login_required"
                )
            },
            status_code=503 if unavailable else 409,
            headers=cors,
        )
    if snapshot.get("auth_source") != "oauth":
        return JSONResponse(
            {"detail": "legacy_session_not_supported"}, status_code=409, headers=cors
        )
    if not _sync_ticket_is_valid(
        sync_ticket, session_fingerprint=_desktop_session_fingerprint(snapshot)
    ):
        return JSONResponse({"detail": "invalid_sync_ticket"}, status_code=403, headers=cors)
    snapshot_base = str(snapshot.get("base_url") or "").strip().rstrip("/")
    social_base = _social_base_url()
    if snapshot_base and not _same_originish(snapshot_base, social_base):
        # The saved login belongs to another community; refuse rather than ship
        # its bearer to the currently configured one. The session stays on disk
        # so pointing NEKO_SOCIAL_BASE_URL back restores it.
        return JSONResponse(
            {"detail": "desktop_login_required"}, status_code=409, headers=cors
        )
    from main_routers import community_oauth as _co

    # Fence the local await against logout/refresh/account changes without
    # repeating the remote identity lookup that just validated this snapshot.
    auth = await asyncio.to_thread(_load_auth_for_verified_session, snapshot)
    if auth is None:
        return JSONResponse(
            {"detail": "desktop_login_required"}, status_code=409, headers=cors
        )
    # The auth mirror may already belong to a newer login while the social
    # file is still authoritative for this one. Never reuse its bind outcome.
    # Older mirrors without identity metadata are still tied by the exact
    # bearer; a missing bind field retains the existing compatibility default.
    auth_matches_session = (
        str(auth.get("access_token") or "").strip() == access_token
        and (not auth.get("local_user_id")
             or _normalize_local_user_id(auth["local_user_id"]) == local_user_id)
        and (not auth.get("auth_source")
             or _normalize_auth_source(auth["auth_source"]) == snapshot["auth_source"])
    )
    bind = auth.get("bind") or {"bound": True, "error": None}
    if auth and not auth_matches_session:
        repaired_bind_matches = (
            auth.get("bind_session_fingerprint") == _desktop_session_fingerprint(snapshot)
            and _normalize_local_user_id(auth.get("local_user_id")) == local_user_id
            and _normalize_auth_source(auth.get("auth_source")) == snapshot["auth_source"]
        )
        if not repaired_bind_matches:
            bind = {"bound": False, "error": "desktop_bind_state_unavailable"}
        # Issuer/client metadata must not leak across this boundary either.
        # The authoritative snapshot or configured defaults supply the issuer.
        auth = {}
    bind_retried = False
    if not bind.get("bound") and bind.get("error") != _BIND_OWNERSHIP_CONFLICT:
        # Desktop binds once at callback time and never retries. Redeeming the
        # ticket used to be the SPA's chance to repair a failed bind, so retry
        # here before it is spent — but only after the session revalidation
        # above, so a superseded account never reaches the cloud bind.
        bind_retried = True
        async with community_device_hold.ownership_lock:
            # A login may have replaced this session while the lock was busy;
            # never bind the device with a token that is no longer signed in.
            current = await asyncio.to_thread(_desktop_session_snapshot) or {}
            if str(current.get("access_token") or "").strip() != access_token:
                return JSONResponse(
                    {"detail": "desktop_login_required"}, status_code=409, headers=cors
                )
            # None: the hold could not be written first, so the cloud was not
            # asked and the bind stays as it was.
            bind = await _co._bind_signed_in_login(social_base, access_token, local_user_id) or bind
    if bind_retried:
        # Binding may involve multiple cloud round trips, each up to 30 seconds; the token may be revoked in the cloud
        # while the local file remains unchanged, which a lock-held reread of the local token cannot detect. Run another
        # cloud-validated check (only the bind branch pays this latency); reject with 409 and keep the ticket for retry if it fails.
        post_bind_snapshot, _ = await _native_delegate_session_snapshot()
        post_bind_token = (
            str(post_bind_snapshot.get("access_token") or "").strip()
            if post_bind_snapshot
            else ""
        )
        if post_bind_token != access_token:
            return JSONResponse(
                {"detail": "desktop_login_required"}, status_code=409, headers=cors
            )
    # Run "recheck → consume" inside _social_session_lock: Electron logout/account-switch/refresh
    # holds the same lock when writing social_session.json (see the .lock protocol in social-session-refresh.js),
    # so the write either happens before lock acquisition (the locked disk reread sees the changed token
    # and returns 409) or waits until ticket consumption finishes. The bind retry itself still has an await point,
    # This cannot be included in the synchronized lock scope; the only remaining window is the local loopback time from "unlock → response delivered."
    consume_outcome = await asyncio.to_thread(
        _consume_sync_ticket_for_verified_session, sync_ticket, access_token
    )
    if consume_outcome == "invalid":
        return JSONResponse(
            {"detail": "invalid_sync_ticket"}, status_code=403, headers=cors
        )
    if consume_outcome != "ok":
        return JSONResponse(
            {"detail": "desktop_login_required"}, status_code=409, headers=cors
        )
    return JSONResponse(
        {
            "access_token": access_token,
            "local_user_id": local_user_id,
            "auth_public_url": str(
                snapshot.get("auth_public_url")
                or auth.get("auth_public_url")
                or _co._auth_public_url()
            ).rstrip("/"),
            "client_id": str(
                snapshot.get("client_id")
                or auth.get("client_id")
                or _co._desktop_client_id()
            ),
            "bind": bind,
        },
        headers={**cors, "Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.options("/sync-session", summary="社区网页登录态同步预检")
async def sync_session_options(request: Request):
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@router.options("/bind-client/approve", summary="游客 client_id 绑定持有证明预检")
async def bind_client_approve_options(request: Request):
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@router.post("/bind-client/approve", summary="由本机 NEKO 批准游客 client_id 绑定")
async def bind_client_approve_endpoint(request: Request, payload: dict = Body(...)):
    """Prove possession with the persisted local id, never the URL-provided hint."""
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    if not client_registration.proof_transport_allowed(_social_base_url()):
        return JSONResponse(
            {"detail": "insecure_transport"}, status_code=403, headers=cors
        )
    sync_ticket = payload.get("sync_ticket") or payload.get("syncTicket")
    if not _consume_sync_ticket(sync_ticket):
        return JSONResponse(
            {"detail": "invalid_sync_ticket"}, status_code=403, headers=cors
        )
    challenge = payload.get("binding_challenge") or payload.get("bindingChallenge")
    challenge = challenge.strip() if isinstance(challenge, str) else ""
    if not 32 <= len(challenge) <= 256:
        return JSONResponse(
            {"detail": "invalid_client_binding_challenge"}, status_code=400, headers=cors
        )
    credentials = await asyncio.to_thread(_get_client_credentials)
    if not credentials:
        return JSONResponse(
            {"detail": "client_not_registered"}, status_code=409, headers=cors
        )
    client_id, client_proof = credentials
    base_url = _social_base_url()
    approval_payload = {
        "client_id": client_id,
        "binding_challenge": challenge,
        "client_proof": client_proof,
    }

    async def _approve():
        try:
            async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT_SEC) as client:
                res = await client.post(
                    f"{base_url}/api/clients/bind-approval", json=approval_payload
                )
        except (httpx.HTTPError, OSError):
            return None, None
        try:
            return res, res.json().get("detail")
        except (ValueError, TypeError, AttributeError):
            return res, None

    response, detail = await _approve()
    if response is None:
        return JSONResponse(
            {"detail": "cloud_unreachable"}, status_code=502, headers=cors
        )
    # Register-then-retry once: the cloud reports an unknown client_id the same
    # way it reports a bad proof, and this install may never have registered.
    if client_registration.looks_unregistered(
        response.status_code, detail
    ) and await client_registration.ensure_client_registered(base_url, force=True):
        response, detail = await _approve()
        if response is None:
            return JSONResponse(
                {"detail": "cloud_unreachable"}, status_code=502, headers=cors
            )
    if response.status_code >= 400:
        return JSONResponse(
            {"detail": detail or f"http_{response.status_code}"},
            status_code=response.status_code,
            headers=cors,
        )
    return JSONResponse({"ok": True}, headers=cors)


def _sync_status_response(
    synced: bool,
    *,
    status_code: int,
    cors: dict[str, str],
) -> JSONResponse:
    return JSONResponse(
        {"ok": True, "synced": synced},
        status_code=status_code,
        headers=cors,
    )


@router.options("/sync-session/status", summary="社区网页登录态与本地 Desktop 状态预检")
async def sync_session_status_options(request: Request):
    cors = _session_status_cors_headers(request)
    if cors is None:
        return JSONResponse(
            {"ok": True, "synced": False},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    return _sync_status_response(False, status_code=200, cors=cors)


@router.get("/sync-session/status", summary="检查网页账号是否与本地 Desktop 同步")
async def sync_session_status_endpoint(request: Request):
    cors = _session_status_cors_headers(request)
    if cors is None:
        return JSONResponse(
            {"ok": True, "synced": False},
            status_code=403,
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )
    access = _request_bearer_token(request)
    if not access:
        return _sync_status_response(False, status_code=401, cors=cors)
    match = await _request_matches_desktop_session(_social_base_url(), access)
    if match == "unavailable":
        return _sync_status_response(False, status_code=503, cors=cors)
    return _sync_status_response(match == "match", status_code=200, cors=cors)


@router.post("/sync-session", summary="同步社区网页登录态到本地 NEKO / PC 掉券引擎")
async def sync_session_endpoint(request: Request, payload: dict = Body(...)):
    cors = _sync_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)

    base = (payload.get("base_url") or payload.get("baseUrl") or _social_base_url() or "").strip().rstrip("/")
    if not _same_originish(base, _social_base_url()):
        return JSONResponse({"detail": "base_url_not_allowed"}, status_code=400, headers=cors)

    sync_ticket = payload.get("sync_ticket") or payload.get("syncTicket")
    if not _sync_ticket_is_valid(sync_ticket):
        return JSONResponse({"detail": "invalid_sync_ticket"}, status_code=403, headers=cors)

    clear_requested = bool(
        payload.get("clear")
        or payload.get("logout")
        or str(payload.get("action") or "").strip().lower() in {"clear", "logout"}
    )
    if clear_requested:
        # Logout is account-scoped.  If Web login B could not replace the desktop's bound
        # account A, B's later logout must not erase A's still-valid local session.
        current_access = await asyncio.to_thread(_access_token) or ""
        requested_access = (
            payload.get("access_token") or payload.get("accessToken") or ""
        ).strip()
        if current_access and (
            not requested_access
            or not secrets.compare_digest(current_access, requested_access)
        ):
            return JSONResponse(
                {"detail": "local_session_mismatch"}, status_code=409, headers=cors
            )
        if not _consume_sync_ticket(sync_ticket):
            return JSONResponse(
                {"detail": "invalid_sync_ticket"}, status_code=403, headers=cors
            )
        from main_routers import community_oauth

        # Finish active peer sessions and archive uploaded files; do not admit new sessions while clearing login state
        async with community_oauth.visit_account_change():
            # Another login may have switched to a different account while shutdown was in progress: check again using the same criteria before clearing
            current_access = await asyncio.to_thread(_access_token) or ""
            if current_access and not secrets.compare_digest(current_access, requested_access):
                return JSONResponse(
                    {"detail": "local_session_mismatch"}, status_code=409, headers=cors
                )
            cleared = await asyncio.to_thread(_clear_auth)
        if not cleared:
            return JSONResponse(
                {"detail": "local_clear_failed", "cleared": False},
                status_code=500,
                headers=cors,
            )
        return JSONResponse({"ok": True, "cleared": True}, headers=cors)

    access = (payload.get("access_token") or payload.get("accessToken") or "").strip()
    refresh = (payload.get("refresh_token") or payload.get("refreshToken") or "").strip() or None
    if not access:
        return JSONResponse({"detail": "missing_access_token"}, status_code=400, headers=cors)

    lookup = await _lookup_cloud_identity(base, access)
    if lookup.identity is None:
        if lookup.failure in {"unavailable", "malformed"}:
            return JSONResponse(
                {"detail": "identity_verification_unavailable"},
                status_code=503,
                headers=cors,
            )
        return JSONResponse(
            {"detail": "invalid_token"},
            status_code=lookup.status_code,
            headers=cors,
        )
    # Platform OAuth tokens stay refused here. The browser must never hand a platform
    # bearer to localhost -- Verse locks that down from the SPA side in
    # ``test_web_native_handoff_never_sends_oauth_bearer_to_localhost``, and this check is
    # the server-side half of the same boundary. The desktop adopts a community login by
    # minting its own credentials through a silent PKCE authorize instead, so no caller
    # needs this endpoint to accept ``oauth``.
    if lookup.identity.auth_source != "legacy":
        return JSONResponse(
            {"detail": _PLATFORM_TOKEN_SYNC_FORBIDDEN},
            status_code=409,
            headers=cors,
        )
    user = lookup.identity.user
    # Consume only after the cloud token is validated.  A 401 keeps the ticket usable so the
    # current browser tab can finish login and retry; concurrent reuse still has exactly one
    # winner at this atomic pop.
    if not _consume_sync_ticket(sync_ticket):
        return JSONResponse({"detail": "invalid_sync_ticket"}, status_code=403, headers=cors)
    # Web native sync only authorizes this browser account to read the installation-local
    # ledger and memories. Legacy guest-card ownership is unrelated and must not block
    # account switching with ``client_already_bound_to_other_user``.
    from main_routers import community_oauth

    try:
        # When switching to another community account, finish active peer sessions and archive uploaded files; do not admit new sessions while writing
        # Same device-bind lock as the login callback, rebind and handoff
        # bind retry: a retry for the previous account must not record its
        # owner after this session switch noted another account on the device.
        async with community_device_hold.ownership_lock:
            async with community_oauth.visit_account_change(_normalize_local_user_id(user.get("id"))):
                bind = await _store_session(
                    base,
                    access,
                    refresh,
                    user,
                    auth_source=lookup.identity.auth_source,
                    bind_client=False,
                )
    except _InvalidIdentityResponse as exc:
        return JSONResponse({"detail": exc.detail}, status_code=502, headers=cors)
    from main_routers import community_oauth

    return JSONResponse(
        {
            "ok": True,
            "user": community_oauth._public_user_profile(user),
            "bind": bind,
        },
        headers=cors,
    )


def _request_bearer_token(request: Request) -> str:
    authorization = (request.headers.get("authorization") or "").strip()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return token.strip()


def _delegate_audience_matches(request: Request, audience: str) -> bool:
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin or not audience:
        return False
    return _same_originish(origin, audience) or _exact_origin_matches(origin, audience)


async def _scoped_native_auth(
    request: Request,
    required_scope: str,
) -> _BrowserAuth:
    """Validate a scoped native delegate and return its bound principal."""
    supplied = _request_bearer_token(request)
    if not supplied:
        return _BrowserAuth(None)
    expected_user = _normalize_local_user_id(
        request.headers.get("x-neko-local-user-id")
    )
    entry = _native_delegate_entry(supplied)
    if entry is None:
        # Native delegates are opaque and intentionally indistinguishable from
        # other bearer tokens.  The principal header marks this as a delegate
        # request, so an expired/evicted value must fail closed instead of being
        # retried as a cloud access token.
        return _BrowserAuth("mismatch" if expected_user else None)
    scopes = entry.get("scopes") or frozenset()
    if required_scope not in scopes:
        return _BrowserAuth("mismatch")
    if not _delegate_audience_matches(request, str(entry.get("audience") or "")):
        return _BrowserAuth("mismatch")
    bound_user = _normalize_local_user_id(entry.get("local_user_id"))
    if not bound_user or not expected_user or expected_user != bound_user:
        return _BrowserAuth("mismatch")
    snapshot = await asyncio.to_thread(_desktop_session_snapshot)
    if (
        isinstance(snapshot, dict)
        and snapshot.get("session_record_source") == "auth_mirror"
        and await asyncio.to_thread(_primary_social_session_invalidated)
    ):
        _discard_native_delegate(supplied)
        return _BrowserAuth("mismatch")
    current_user = _normalize_local_user_id((snapshot or {}).get("local_user_id"))
    current_fingerprint = _desktop_session_fingerprint(snapshot)
    bound_account_fingerprint = str(entry.get("account_fingerprint") or "")
    bound_fingerprint = str(entry.get("session_fingerprint") or "")
    if bound_account_fingerprint:
        current_account_fingerprint = _delegate_account_fingerprint(snapshot)
        fingerprint_matches = bool(current_account_fingerprint) and secrets.compare_digest(
            current_account_fingerprint,
            bound_account_fingerprint,
        )
    else:
        fingerprint_matches = bool(bound_fingerprint) and secrets.compare_digest(
            current_fingerprint,
            bound_fingerprint,
        )
    if (
        not current_user
        or not current_fingerprint
        or current_user != bound_user
        or not fingerprint_matches
    ):
        _discard_native_delegate(supplied)
        return _BrowserAuth("mismatch")
    return _BrowserAuth("match", bound_user)


async def _scoped_native_auth_state(
    request: Request,
    required_scope: str,
) -> str | None:
    """Return auth state when the bearer is a scoped native delegate, else None."""
    return (await _scoped_native_auth(request, required_scope)).state


async def _facts_request_auth_state(request: Request) -> str:
    scoped = await _scoped_native_auth_state(request, "facts:read")
    if scoped is not None:
        return scoped
    supplied = _request_bearer_token(request)
    if not supplied:
        return "mismatch"
    snapshot = await asyncio.to_thread(_desktop_session_snapshot)
    fingerprint = _desktop_session_fingerprint(snapshot)
    cached = request.scope.get("neko.facts_cloud_auth")
    if cached is not None:
        # Middleware and route share only this request's proof. Logout, refresh,
        # or account switching invalidates it before protected data is read.
        return cached[1] if cached[0] == fingerprint else "mismatch"
    # Use the ASGI peer after the server's trusted-proxy handling, never a
    # caller-supplied token, Origin, or raw forwarding header as the bucket key.
    peer = request.client.host if request.client else "unknown"
    if not _admit_facts_cloud_lookup(peer):
        return "rate_limited"
    try:
        state = await _request_matches_desktop_session(_social_base_url(), supplied)
    finally:
        with _facts_cloud_budget_lock:
            _facts_cloud_budget["active"] -= 1
    current = await asyncio.to_thread(_desktop_session_snapshot)
    if _desktop_session_fingerprint(current) != fingerprint:
        return "mismatch"
    if state == "match":
        # The peer bucket penalizes unverified/failed attempts, not successful
        # users sharing a NAT. Keep charging the total cloud-work budget.
        with _facts_cloud_budget_lock:
            entry = _facts_cloud_budget.get("peers", {}).get(peer)
            if entry is not None:
                entry["tokens"] = min(3.0, entry["tokens"] + 1)
    request.scope["neko.facts_cloud_auth"] = (fingerprint, state)
    return state


async def authorize_community_handoff(request: Request) -> tuple[bool, bytes | None]:
    """Authorize exact community CORS routes without a cross-site instance cookie.

    Preflight and protocol metadata disclose no account state. Mutations need
    an existing one-use ticket; reads need a matching delegate/cloud bearer.
    Existing routes still perform their session/scope checks and consumption.
    """
    paths = {
        "/api/card-drop/social-session-init": {"POST"},
        "/api/card-drop/sync-session": {"POST"},
        "/api/card-drop/bind-client/approve": {"POST"},
        "/api/card-drop/sync-session/status": {"GET"},
        "/api/card-drop/capabilities": {"GET"},
        "/api/card-drop/facts": {"GET"},
        "/api/card-drop/facts/query": {"POST"},
        "/api/card-drop/active-character": {"GET"},
    }
    methods = paths.get(request.url.path)
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not methods or not origin or not _exact_origin_matches(origin, _social_base_url()):
        return False, None
    request.scope["neko.community_cors_origin"] = origin
    if request.method == "OPTIONS":
        requested = request.headers.get("access-control-request-method", "").upper()
        return not requested or requested in methods, None
    if request.method not in methods:
        return False, None
    if request.url.path.endswith("/capabilities"):
        return True, None
    if request.url.path in {"/api/card-drop/social-session-init", "/api/card-drop/sync-session",
                            "/api/card-drop/bind-client/approve"}:
        body = bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > 16384:
                        return False, None
            payload = json.loads(body)
        except (ValueError, TimeoutError, ClientDisconnect):
            return False, None
        if not isinstance(payload, dict):
            return False, None
        ticket = payload.get("sync_ticket") or payload.get("syncTicket")
        return _sync_ticket_is_valid(ticket), bytes(body)
    if not _request_bearer_token(request):
        return False, None
    state = await _facts_request_auth_state(request)
    if state == "unavailable":
        request.scope["neko.community_auth_unavailable"] = True
    if state == "rate_limited":
        request.scope["neko.community_auth_rate_limited"] = True
    return state == "match", None


async def _build_local_forge_facts(**kwargs):
    """Lazy import keeps the normal main-server import surface lightweight."""
    from main_logic.card_forge_facts import build_forge_facts_payload

    return await build_forge_facts_payload(**kwargs)


def _validate_fact_exclusions(value: object, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{field}_must_be_an_array")
    if len(value) > _FACT_QUERY_MAX_EXCLUSIONS:
        raise ValueError(f"{field}_too_many_items")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field}_item_must_be_a_string")
        text = item.strip()
        if (
            not 1 <= len(text) <= _FACT_QUERY_MAX_EXCLUSION_LENGTH
            or "," in text
            or any(ord(char) < 32 for char in text)
        ):
            raise ValueError(f"{field}_item_invalid")
        normalized.append(text)
    return normalized


def _validate_facts_query(payload: dict) -> dict:
    runtime_character_hint = payload.get("runtime_character_hint")
    if runtime_character_hint is not None:
        if not isinstance(runtime_character_hint, str):
            raise ValueError("runtime_character_hint_must_be_a_string")
        runtime_character_hint = runtime_character_hint.strip()
        if len(runtime_character_hint) > 64:
            raise ValueError("runtime_character_hint_too_long")

    min_importance = payload.get("min_importance", 0)
    if (
        isinstance(min_importance, bool)
        or not isinstance(min_importance, int)
        or not 0 <= min_importance <= 10
    ):
        raise ValueError("min_importance_out_of_range")

    include_absorbed = payload.get("include_absorbed", True)
    if not isinstance(include_absorbed, bool):
        raise ValueError("include_absorbed_must_be_boolean")

    limit = payload.get("limit", 5)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10:
        raise ValueError("limit_out_of_range")

    exclude_fact_ids = _validate_fact_exclusions(
        payload.get("exclude_fact_ids"),
        "exclude_fact_ids",
    )
    exclude_hashes = _validate_fact_exclusions(
        payload.get("exclude_hashes"),
        "exclude_hashes",
    )
    return {
        "runtime_character_hint": runtime_character_hint,
        "min_importance": min_importance,
        "include_absorbed": include_absorbed,
        "limit": limit,
        "exclude_fact_ids": ",".join(exclude_fact_ids) or None,
        "exclude_hashes": ",".join(exclude_hashes) or None,
    }


async def _forge_facts_response(request: Request, *, query: dict):
    cors = _facts_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    auth_state = await _facts_request_auth_state(request)
    if auth_state == "rate_limited":
        return JSONResponse(
            {"detail": "identity_verification_rate_limited"},
            status_code=429,
            headers={**cors, "Retry-After": "5"},
        )
    if auth_state == "unavailable":
        return JSONResponse(
            {"detail": "identity_verification_unavailable"},
            status_code=503,
            headers=cors,
        )
    if auth_state != "match":
        return JSONResponse(
            {"detail": "local_session_mismatch"},
            status_code=401,
            headers=cors,
        )
    payload = await _build_local_forge_facts(**query)
    return JSONResponse(payload, headers=cors)


@router.options("/capabilities", summary="社区探测本机 card-drop 协议")
async def card_drop_capabilities_options(request: Request):
    cors = _capabilities_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@router.get("/capabilities", summary="社区探测本机 card-drop 协议")
async def card_drop_capabilities_endpoint(request: Request):
    cors = _capabilities_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse(
        {
            "protocol": "neko-card-drop",
            "version": 1,
            "active_character": {
                "path": "/api/card-drop/active-character",
            },
            "facts": {
                "query_path": "/api/card-drop/facts/query",
                "method": "POST",
                "max_exclude_hashes": _FACT_QUERY_MAX_EXCLUSIONS,
            },
            "credits": {"authority": "cloud"},
            "delegate": {
                "scopes": sorted(_NATIVE_DELEGATE_SCOPES),
                "principal_header": "x-neko-local-user-id",
            },
        },
        headers=cors,
    )


@router.options("/facts", summary="社区读取本地 NEKO 记忆候选预检")
@router.options("/facts/query", summary="社区读取本地 NEKO 记忆候选预检")
async def forge_facts_options(request: Request):
    cors = _facts_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@router.get("/facts", summary="社区铸造：受控读取当前猫娘的本地记忆候选")
async def forge_facts_endpoint(
    request: Request,
    runtime_character_hint: str | None = Query(default=None, max_length=64),
    min_importance: int = Query(default=0, ge=0, le=10),
    include_absorbed: bool = Query(default=True),
    limit: int = Query(default=5, ge=1, le=10),
    exclude_fact_ids: str | None = Query(default=None, max_length=4096),
    exclude_hashes: str | None = Query(default=None, max_length=4096),
):
    return await _forge_facts_response(
        request,
        query={
            "runtime_character_hint": runtime_character_hint,
            "min_importance": min_importance,
            "include_absorbed": include_absorbed,
            "limit": limit,
            "exclude_fact_ids": exclude_fact_ids,
            "exclude_hashes": exclude_hashes,
        },
    )


@router.post("/facts/query", summary="社区铸造：以有界 JSON 查询本地记忆候选")
async def forge_facts_query_endpoint(request: Request, payload: dict = Body(...)):
    cors = _facts_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    try:
        query = _validate_facts_query(payload)
    except ValueError as exc:
        return JSONResponse(
            {"detail": str(exc)},
            status_code=422,
            headers=cors,
        )
    return await _forge_facts_response(request, query=query)


@router.post("/login", summary="已移除：请使用统一账号 OAuth（/api/card-drop/oauth/start）")
async def login_endpoint(request: Request, payload: dict = Body(default=None)):
    raise HTTPException(status_code=410, detail="legacy_community_login_removed")


@router.post("/register", summary="已移除：请使用统一账号 OAuth（/api/card-drop/oauth/start）")
async def register_endpoint(request: Request, payload: dict = Body(default=None)):
    raise HTTPException(status_code=410, detail="legacy_community_login_removed")


@router.post("/logout", summary="登出（清本地 JWT）")
async def logout_endpoint(request: Request, payload: dict | None = Body(default=None)):
    _require_local_mutation_ticket(request, payload)
    from main_routers import community_oauth

    # Finish active peer sessions and archive uploaded files; do not admit new sessions while clearing login state
    async with community_oauth.visit_account_change():
        cleared = await asyncio.to_thread(_clear_auth)
    if not cleared:
        raise HTTPException(status_code=500, detail="local_clear_failed")
    return {"logged_in": False}


def _neko_steam_callback_url(request: Request) -> str:
    """Return the local Steam callback URL using the request origin."""
    return f"{str(request.base_url).rstrip('/')}/api/card-drop/steam-callback"


_STEAM_CALLBACK_PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>登录成功</title><style>
html,body{{margin:0;height:100%;background:#0f1020;color:#eef;font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}}
.wrap{{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:14px;text-align:center;padding:24px}}
.ok{{font-size:46px}}.t{{font-size:20px;font-weight:600}}.s{{font-size:14px;color:#9aa;max-width:360px;line-height:1.6}}
</style></head><body><div class="wrap">
<div class="ok">✦</div><div class="t">{title}</div>
<div class="s">{sub}</div></div>
<script>setTimeout(function(){{try{{window.close();}}catch(e){{}}}},1200);</script>
</body></html>"""


def _steam_callback_html(title: str, sub: str, *, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _STEAM_CALLBACK_PAGE.format(title=html.escape(title), sub=html.escape(sub)),
        status_code=status_code,
    )


@router.get("/steam-login", summary="已移除：请使用统一账号 OAuth（/api/card-drop/oauth/start）")
async def steam_login_endpoint(request: Request):
    raise HTTPException(status_code=410, detail="legacy_community_login_removed")


@router.get(
    "/steam-callback",
    summary="已移除：请使用统一账号 OAuth（/oauth/callback）",
    response_class=HTMLResponse,
)
async def steam_callback_endpoint(
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
):
    raise HTTPException(status_code=410, detail="legacy_community_login_removed")


@router.options("/credits")
@router.options("/credits/grant")
@router.options("/credits/local-summary")
@router.options("/credits/{credit_id}/reservations")
@router.options("/credits/{credit_id}/reservations/{operation_id}/commit")
@router.options("/credits/{credit_id}/reservations/{operation_id}")
async def credit_options(request: Request, credit_id: str = "", operation_id: str = ""):
    cors = _credit_cors_headers(request)
    if cors is None:
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)
    return JSONResponse({"ok": True}, headers=cors)


@router.post("/credits/grant", summary="本地发券已退役")
async def grant_credit_endpoint(request: Request):
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"},
        status_code=410,
        headers=_credit_cors_headers(request) or {},
    )


@router.get("/credits", summary="本地券账本已退役")
async def credits_endpoint(request: Request):
    cors = _credit_cors_headers(request) or {}
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"}, status_code=410, headers=cors
    )


@router.get("/credits/local-summary", summary="已退役：券状态改由云端推送")
async def local_credit_summary_endpoint(request: Request):
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"},
        status_code=410,
        headers=_credit_cors_headers(request) or {},
    )


@router.post("/credits/{credit_id}/reservations", summary="已退役：云端事务直接锁券")
async def reserve_credit_endpoint(request: Request, credit_id: str):
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"},
        status_code=410,
        headers=_credit_cors_headers(request) or {},
    )


@router.post("/credits/{credit_id}/reservations/{operation_id}/commit", summary="已退役：云端事务原子消费券")
async def commit_credit_endpoint(
    request: Request, credit_id: str, operation_id: str,
):
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"},
        status_code=410,
        headers=_credit_cors_headers(request) or {},
    )


@router.delete("/credits/{credit_id}/reservations/{operation_id}", summary="已退役：失败事务自动回滚券")
async def release_credit_endpoint(request: Request, credit_id: str, operation_id: str):
    return JSONResponse(
        {"detail": "cloud_forge_credits_required"},
        status_code=410,
        headers=_credit_cors_headers(request) or {},
    )
