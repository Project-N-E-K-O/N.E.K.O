"""Desktop community OAuth (neko-auth-platform → N.E.K.O.Servers).

Owns PKCE for ``neko-servers-desktop-{env}`` with loopback callback
``http://127.0.0.1:<port>/oauth/callback``. Market's ``neko-desktop`` client and
``/market/oauth/*`` paths are intentionally separate.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import html
import json
import logging
import os
import secrets
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Body, HTTPException, Query, Request
from pydantic import BaseModel, Field
from fastapi.responses import HTMLResponse, JSONResponse
from main_routers.local_access import is_local_oauth_status_request as _loopback_request_source

import main_routers.card_drop_router as C
from main_logic import client_registration
from utils.community_locale import community_bootstrap_locale_hints
from services.chat_sync import host as _chat_sync_host
# Re-exported: card_drop_router / visit_router.credentials read it as
# ``community_oauth.status_session_saved``, and tests patch it here.
from utils.community_session import status_session_saved
from utils import community_device_hold
from utils.http.url import same_endpoint
from utils.social_base import auth_public_url as _configured_auth_public_url
from utils.instance_access import remote_instance_identity, request_public_origin, _same_origin

logger = logging.getLogger("neko.community_oauth")

router = APIRouter(prefix="/api/card-drop", tags=["community-oauth"])
callback_router = APIRouter(tags=["community-oauth"])

_OAUTH_SCOPE = "openid email profile offline"
_OAUTH_PENDING_FILENAME = "community_oauth_pending.json"
_OAUTH_PENDING_TTL_SEC = 600
_OAUTH_REDIRECT_PATH = "/oauth/callback"
_DEFAULT_DESKTOP_CLIENT_ID = "neko-servers-desktop-prod"
_HTTP_TIMEOUT_SEC = 30.0
_REFRESH_TOTAL_TIMEOUT_SEC = 25.0
_BIND_OWNERSHIP_CONFLICT = "client_already_bound_to_other_user"
# A rebind of an old device whose cloud row has no proof. Only the owning
# account can attach one, so the owner must unbind it on the community site.
LEGACY_DEVICE_OWNED_ELSEWHERE = "legacy_client_owned_by_other_user"
# Acquire the device ownership lock first when both locks are needed.
_oauth_start_lock = asyncio.Lock()
_oauth_status_lock = asyncio.Lock()
_oauth_status_tasks: dict[str, asyncio.Task[dict[str, Any]]] = {}

_CALLBACK_PAGE = """<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width,initial-scale=1" />
    <title>{title}</title>
    <style>
      body {{
        font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI",
          "PingFang SC", sans-serif;
        background: #0f0f1a;
        color: #f8fafc;
        display: grid;
        min-height: 100vh;
        place-items: center;
        margin: 0;
      }}
      main {{
        max-width: 520px;
        padding: 32px;
        border: 1px solid rgba(148, 163, 184, 0.24);
        border-radius: 18px;
        background: rgba(26, 26, 46, 0.92);
        text-align: center;
      }}
      h1 {{ font-size: 1.35rem; margin: 0 0 12px; }}
      p {{ color: #cbd5e1; line-height: 1.7; margin: 0; }}
    </style>
  </head>
  <body>
    <main>
      <h1>{title}</h1>
      <p>{message}</p>
    </main>
  </body>
</html>
"""


def _desktop_client_id() -> str:
    raw = (os.environ.get("NEKO_SERVERS_DESKTOP_CLIENT_ID") or "").strip()
    if raw and raw != "neko-desktop":
        return raw
    return _DEFAULT_DESKTOP_CLIENT_ID


def _auth_public_url() -> str:
    return _configured_auth_public_url()


def _main_server_port() -> int:
    try:
        import config

        return int(config.MAIN_SERVER_PORT)
    except Exception:  # noqa: BLE001
        return 48911


def _pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _oauth_redirect_uri(request: Request | None = None, *, remote: bool = False) -> str:
    if request is not None and (remote or getattr(request, "scope", {}).get("neko.instance_identity")):
        configured = os.environ.get("NEKO_COMMUNITY_WEB_REDIRECT_URI", "").strip() or f"{_auth_public_url().rstrip('/')}/oauth/callback"
        from urllib.parse import urlsplit
        parsed = urlsplit(configured)
        if parsed.scheme != "https" or not parsed.hostname or parsed.path != _OAUTH_REDIRECT_PATH or parsed.query or parsed.fragment or parsed.username:
            raise HTTPException(status_code=503, detail="remote_oauth_callback_not_configured")
        return configured
    port: int | None = None
    if request is not None:
        port = request.url.port
    if port is None:
        port = _main_server_port()
    return f"http://127.0.0.1:{port}{_OAUTH_REDIRECT_PATH}"


def _oauth_pending_path() -> Path | None:
    auth_path = C._auth_path()
    if auth_path is not None:
        return auth_path.parent / _OAUTH_PENDING_FILENAME
    social = C._social_session_path()
    if social is not None:
        return social.parent / _OAUTH_PENDING_FILENAME
    return None


def _callback_html(title: str, message: str, *, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        _CALLBACK_PAGE.format(
            title=html.escape(title),
            message=html.escape(message),
        ),
        status_code=status_code,
    )


# Offered only on the conflict page. Static text keeps the CSP hash constant;
# the request is same-origin and the endpoint itself enforces local access.
_REBIND_SCRIPT = """(()=>{
const button=document.getElementById('rebind');const note=document.getElementById('rebind-note');
if(!button||!note)return;
button.addEventListener('click',async()=>{
if(!window.confirm('确认把这台设备改绑到当前社区账号？原账号已有的卡牌、记忆和锻造券不会转移，原账号将不再拥有这台设备。'))return;
button.disabled=true;note.textContent='正在改绑…';
try{const res=await fetch('/api/card-drop/oauth/rebind-client',{method:'POST',cache:'no-store',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:true})});
let data={};try{data=await res.json();}catch(_){}
if(res.ok){button.remove();note.textContent='已将这台设备改绑到当前账号，可关闭此页。';return;}
const detail=String(data.detail||('HTTP '+res.status));
note.textContent=detail==='legacy_client_owned_by_other_user'?'这台旧设备缺少本机证明，无法在本机改绑。请登录原账号，在社区网页「账号 → 已绑定设备」中解绑后再重新登录。':'改绑未完成（'+detail+'），可稍后重试。';
if(detail==='legacy_client_owned_by_other_user'){button.remove();return;}}
catch(_){note.textContent='无法连接 NEKO，请稍后重试。';}
button.disabled=false;});
})();"""
_REBIND_SCRIPT_HASH = base64.b64encode(hashlib.sha256(_REBIND_SCRIPT.encode()).digest()).decode()
_REBIND_ACTION = (
    '<p style="margin-top:20px"><button id="rebind" type="button" style="font:inherit;'
    'padding:10px 18px;border-radius:999px;border:0;background:#f472b6;color:#1a1a2e;'
    'font-weight:700;cursor:pointer">将此设备改绑到当前账号</button></p>'
    '<p id="rebind-note" role="status" style="margin-top:12px;font-size:.9rem"></p>'
    "<script>" + _REBIND_SCRIPT + "</script>"
)


def _ownership_conflict_callback_html() -> HTMLResponse:
    """Login succeeded on a device another account owns; offer an explicit rebind."""
    page = _CALLBACK_PAGE.format(
        title=html.escape("社区登录已完成"),
        message=html.escape(
            "当前账号已登录成功。这台设备此前已绑定其他社区账号，本次没有迁移游客资产，"
            "原账号下的卡牌和记忆不受影响。如需把这台设备改绑到当前账号，可点击下方按钮确认。"
        ),
    ).replace("    </main>", "      " + _REBIND_ACTION + "\n    </main>", 1)
    return HTMLResponse(
        page,
        status_code=200,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; "
                f"script-src 'sha256-{_REBIND_SCRIPT_HASH}'; frame-ancestors 'none'; base-uri 'none'"
            ),
        },
    )


def _unlink_pending(expected_state: str | None = None) -> None:
    path = _oauth_pending_path()
    if path is None:
        return
    if expected_state is not None:
        pending = C._read_json_dict(path) or {}
        if pending.get("state") != expected_state:
            return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("community_oauth: pending unlink failed: %s", exc)


async def _clear_pending_attempt(state: str) -> None:
    """Never delete an attempt that replaced the one this callback redeemed."""
    async with _oauth_start_lock:
        await asyncio.to_thread(_unlink_pending, state)


def _load_oauth_status_records() -> tuple[dict | None, dict]:
    """Read the status snapshot together on a worker thread."""
    return C._desktop_session_snapshot(), C._load_auth() or {}


# The refresh rewrites the authoritative session file and the auth mirror
# without a shared lock, so these mirror fields trail the snapshot for a moment.
_AUTH_MIRROR_REFRESHED_FIELDS = (
    "access_token",
    "refresh_token",
    "session_generation",
    "schema_version",
)


def _oauth_status_records_key(snapshot: dict | None, auth: dict) -> str:
    """Fingerprint one credential snapshot without retaining tokens as map keys.

    The mirror's own token fields stay out of the fingerprint: a status read
    that lands between the two writes of a refresh would otherwise fingerprint
    an old-session/new-mirror pair that never existed, miss the in-flight task,
    and resolve the already-rotated refresh token a second time. The snapshot
    still carries the authoritative tokens, so a real credential change (login,
    logout, account switch) keeps producing a different key.
    """
    mirror = {
        key: value
        for key, value in (auth or {}).items()
        if key not in _AUTH_MIRROR_REFRESHED_FIELDS
    }
    encoded = json.dumps(
        {"snapshot": snapshot, "auth": mirror},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _status_snapshot_matches(current: dict | None, expected: dict) -> bool:
    if current is None:
        return False
    return (
        all(
            current.get(field) == expected.get(field)
            for field in ("base_url", "access_token", "refresh_token", "local_user_id")
        )
        and str(current.get("login_epoch") or "").strip()
        == str(expected.get("login_epoch") or "").strip()
    )


def _social_record_matches_expected(social: dict | None, expected: dict) -> bool:
    """Confirm the primary social_session.json record belongs to ``expected`` and is live."""
    if not isinstance(social, dict) or social.get("session_invalidated") is True:
        return False
    social_token = str(social.get("token") or "").strip()
    expected_token = str(expected.get("access_token") or "").strip()
    if not social_token or social_token != expected_token:
        return False
    social_refresh = str(social.get("refresh_token") or "").strip()
    expected_refresh = str(expected.get("refresh_token") or "").strip()
    if social_refresh != expected_refresh:
        return False
    social_base = str(social.get("baseUrl") or C._social_base_url()).strip().rstrip("/")
    expected_base = str(expected.get("base_url") or C._social_base_url()).strip().rstrip("/")
    if social_base != expected_base:
        return False
    social_user = C._normalize_local_user_id(social.get("local_user_id"))
    expected_user = C._normalize_local_user_id(expected.get("local_user_id"))
    if social_user != expected_user:
        return False
    social_epoch = str(social.get("login_epoch") or "").strip()
    expected_epoch = str(expected.get("login_epoch") or "").strip()
    return social_epoch == expected_epoch


async def _run_to_thread_uninterruptible(func, /, *args):
    """Run blocking persistence/cleanup in a worker thread and finish before propagating cancellation.

    Uses ``loop.run_in_executor()`` directly (an ``asyncio.Future``, not an
    ``asyncio.Task``) so neither repeated caller cancellations nor
    ``asyncio.run()`` shutdown cancelling all tasks can cut the wait short
    before the OS thread finishes touching session files.
    """
    loop = asyncio.get_running_loop()
    exec_future = loop.run_in_executor(None, func, *args)
    cancelled = False
    while not exec_future.done():
        try:
            await asyncio.shield(exec_future)
            break
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if not exec_future.cancelled():
            exec_future.exception()
        raise asyncio.CancelledError
    return exec_future.result()


def _persist_refreshed_oauth_tokens(
    expected: dict,
    access_token: str,
    refresh_token: str,
) -> bool:
    """CAS-update both local OAuth records without rolling back a newer session."""
    social_path = C._social_session_path()
    if social_path is None:
        return False
    try:
        with C._social_session_lock(social_path):
            social = C._read_json_dict(social_path)
            current = C._desktop_session_snapshot()
            if (
                not _social_record_matches_expected(social, expected)
                or not _status_snapshot_matches(current, expected)
            ):
                return False
            generation = int(social.get("session_generation") or 0) + 1
            next_social = {
                **social,
                "schema_version": C._SOCIAL_SESSION_SCHEMA_VERSION,
                "token": access_token,
                "access_token": access_token,
                "refresh_token": refresh_token,
                "session_generation": generation,
            }
            next_social.pop("session_invalidated", None)
            C._write_private_json(social_path, next_social)
    except (OSError, TimeoutError, ValueError, TypeError) as exc:
        logger.warning("community_oauth: refreshed social session save failed: %s", exc)
        return False

    auth_path = C._auth_path()
    if auth_path is None:
        return True
    try:
        # The bind-repair path in card_drop_router also writes community_auth.json
        # while holding the social-session lock, so both writers must serialize
        # on the same lock to avoid clobbering each other's updates.
        with C._social_session_lock(social_path):
            auth = C._read_json_dict(auth_path)
            if auth and str(auth.get("access_token") or "").strip() == str(
                expected.get("access_token") or ""
            ).strip():
                C._write_private_json(
                    auth_path,
                    {
                        **auth,
                        "schema_version": C._SOCIAL_SESSION_SCHEMA_VERSION,
                        "access_token": access_token,
                        "refresh_token": refresh_token,
                        "session_generation": int(auth.get("session_generation") or 0) + 1,
                    },
                )
    except (OSError, ValueError, TypeError, TimeoutError) as exc:
        # The Electron-visible social session is authoritative.  A stale legacy
        # mirror must not make a successful refresh look logged out.
        logger.warning("community_oauth: refreshed auth mirror save failed: %s", exc)
    return True


def _clear_rejected_oauth_snapshot(expected: dict) -> bool:
    """Clear only the rejected credential snapshot; preserve a concurrent login."""
    social_paths = C._social_session_paths()
    primary_social_path = C._social_session_path()
    auth_path = C._auth_path()
    expected_access = str(expected.get("access_token") or "").strip()
    if not expected_access:
        return False
    credentials = [(path, "token") for path in social_paths]
    if auth_path is not None:
        credentials.append((auth_path, "access_token"))
    try:
        # Keep conditional reads and deletions in the same critical section as
        # bind repair and identity writes, including the legacy session path.
        with C._social_session_locks(social_paths):
            # Like a logout: what the rejected login knew about the device
            # owner must reach the device record first, or survive in a
            # tombstone mirror. Only while the saved login is still the
            # rejected one, and under the lock every login writer takes, so a
            # newer login cannot clear its hold in between and have this
            # stale outcome restore it.
            rejected_records: dict[Path, dict] = {}
            for path, token_key in credentials:
                saved = C._read_json_dict(path)
                if str((saved or {}).get(token_key) or "").strip() == expected_access:
                    rejected_records[path] = saved or {}
            if not rejected_records:
                return True
            rejected_paths = list(rejected_records)
            if not C._remember_confirmed_owner():
                # Never strip a different login's mirror. Keep the rejected
                # session for a later retry if its hold has no durable copy.
                if auth_path not in rejected_paths or not C._tombstone_auth_mirror(auth_path):
                    return False
                rejected_paths.remove(auth_path)
            primary_has_other_live_token = False
            if primary_social_path is not None and primary_social_path not in rejected_records:
                primary_saved = C._read_json_dict(primary_social_path) or {}
                primary_has_other_live_token = bool(
                    str(primary_saved.get("token") or "").strip()
                )
            authoritative_rejected = (
                (primary_social_path is not None and primary_social_path in rejected_records)
                or (
                    not primary_has_other_live_token
                    and bool(rejected_records)
                )
            )
            unlink_paths = list(rejected_paths)
            primary_ok = True
            if primary_social_path is not None and primary_social_path in unlink_paths:
                # Stamp session_invalidated=True onto the primary social_session.json
                # (matching Electron's clearInvalidSession format) instead of unlinking
                # it, so NEKO-PC distinguishes automatic refresh rejection from an
                # explicit user logout and preserves IdP SSO cookies & independent Web
                # OAuth sessions.
                prev = rejected_records[primary_social_path]
                base_url = str(
                    prev.get("baseUrl")
                    or prev.get("base_url")
                    or expected.get("base_url")
                    or C._social_base_url()
                ).strip().rstrip("/")
                auth_source = str(
                    prev.get("auth_source")
                    or prev.get("authSource")
                    or expected.get("auth_source")
                    or "oauth"
                ).strip().lower() or "oauth"
                try:
                    generation = (
                        int(prev.get("session_generation") or prev.get("sessionGeneration") or 0)
                        + 1
                    )
                except (TypeError, ValueError):
                    generation = 1
                unlink_paths.remove(primary_social_path)
                try:
                    C._write_private_json(
                        primary_social_path,
                        {
                            "schema_version": C._SOCIAL_SESSION_SCHEMA_VERSION,
                            "baseUrl": base_url,
                            "token": "",
                            "access_token": "",
                            "refresh_token": "",
                            "local_user_id": "",
                            "auth_source": auth_source,
                            "session_invalidated": True,
                            "session_generation": generation,
                        },
                    )
                except OSError as exc:
                    primary_ok = False
                    logger.warning(
                        "community_oauth: failed to persist invalidated social session: %s",
                        exc,
                    )
            removed = C._unlink_credentials(unlink_paths) if unlink_paths else True
            if authoritative_rejected:
                C._clear_native_delegates()
            return primary_ok and removed
    except (OSError, TimeoutError):
        return False


async def _refresh_oauth_token(
    *,
    refresh_token: str,
    client_id: str,
    auth_public_url: str,
) -> tuple[str, dict[str, Any] | None]:
    """Return ``ok``, ``rejected``, or ``unavailable`` for a refresh grant."""
    try:
        async with asyncio.timeout(_REFRESH_TOTAL_TIMEOUT_SEC):
            async with httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_SEC)) as client:
                response = await client.post(
                    f"{auth_public_url.rstrip('/')}/oauth2/token",
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh_token,
                        "client_id": client_id,
                    },
                    headers={
                        "accept": "application/json",
                        "content-type": "application/x-www-form-urlencoded",
                    },
                )
    except (httpx.HTTPError, TimeoutError):
        return "unavailable", None

    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = None
    if response.status_code in {408, 425, 429} or response.status_code >= 500:
        return "unavailable", None
    if response.status_code >= 400:
        if isinstance(payload, dict) and payload.get("error") == "invalid_grant":
            return "rejected", payload
        return "unavailable", None
    if not isinstance(payload, dict) or not str(payload.get("access_token") or "").strip():
        return "unavailable", None
    return "ok", payload


async def _resolve_saved_oauth_status(
    _attempt: int = 0,
    _records: tuple[dict | None, dict] | None = None,
) -> dict[str, Any]:
    """Validate and, for expired OAuth credentials, refresh the saved session."""
    if _records is None:
        snapshot, auth = await asyncio.to_thread(_load_oauth_status_records)
    else:
        snapshot, auth = _records
    if not snapshot or not snapshot.get("access_token"):
        return {"logged_in": False, "snapshot": None, "auth": auth}

    lookup = await C._lookup_cloud_identity(
        str(snapshot.get("base_url") or C._social_base_url()).rstrip("/"),
        str(snapshot["access_token"]),
    )
    if lookup.identity is not None:
        # Keep only the verified avatar projection for the profile endpoint.
        # Other consumers still use the same auth/snapshot fields; no user
        # payload or credentials are added to their public responses.
        avatar = lookup.identity.user.get("avatar_url")
        return {
            "logged_in": True, "snapshot": snapshot, "auth": auth,
            "verified_profile": {
                "local_user_id": lookup.identity.local_user_id,
                "avatar_url": avatar if isinstance(avatar, str) else None,
            },
        }
    if lookup.failure != "rejected":
        # Do not erase a usable offline session on network/service failures, but
        # also do not claim that an unvalidated bearer is currently logged in.
        return {"logged_in": False, "snapshot": snapshot, "auth": auth}

    refresh_token = str(snapshot.get("refresh_token") or "").strip()
    auth_public_url = str(
        snapshot.get("auth_public_url")
        or auth.get("auth_public_url")
        or _auth_public_url()
    ).strip().rstrip("/")
    client_id = str(
        snapshot.get("client_id")
        or auth.get("client_id")
        or _desktop_client_id()
    ).strip()
    if (
        snapshot.get("auth_source") == "oauth"
        and refresh_token
        and auth_public_url
        and client_id
    ):
        social_path = await asyncio.to_thread(C._social_session_path)
        lock_cm = (
            C._social_session_refresh_lock(social_path)
            if social_path is not None
            else contextlib.nullcontext()
        )
        should_retry_resolution = False
        refresh_result: dict[str, Any] | None = None
        cleared_in_lock = False
        cleared_outcome = False
        try:
            async with lock_cm:
                # Re-check disk after acquiring the cross-process refresh lock:
                # Electron may have already rotated or cleared the session while
                # we waited, so never submit a spent refresh token to Hydra.
                if social_path is not None:
                    current, current_auth = await asyncio.to_thread(
                        _load_oauth_status_records
                    )
                    primary_social = await asyncio.to_thread(
                        C._read_json_dict, social_path
                    )
                    if not current or not current.get("access_token"):
                        refresh_result = {
                            "logged_in": False,
                            "snapshot": None,
                            "auth": current_auth,
                        }
                    elif not _status_snapshot_matches(current, snapshot):
                        if _attempt < 2:
                            should_retry_resolution = True
                        else:
                            refresh_result = {
                                "logged_in": False,
                                "snapshot": current,
                                "auth": current_auth,
                            }
                    elif primary_social is not None and not _social_record_matches_expected(
                        primary_social, current
                    ):
                        if (
                            isinstance(primary_social, dict)
                            and primary_social.get("session_invalidated") is True
                        ):
                            # Primary social_session.json is explicitly invalidated
                            # and the fallback record was rejected by the cloud:
                            # clear the rejected fallback copy while holding the
                            # refresh lock and fall through to the definite
                            # logged-out / rejected return path instead of calling
                            # Hydra or reporting a transient outage.
                            cleared_outcome = await _run_to_thread_uninterruptible(
                                _clear_rejected_oauth_snapshot, snapshot
                            )
                            cleared_in_lock = True
                        elif (
                            isinstance(primary_social, dict)
                            and bool(str(primary_social.get("token") or "").strip())
                            and _attempt < 2
                        ):
                            # Primary holds a different live token (raced with
                            # _load_oauth_status_records): re-resolve without
                            # spending the fallback refresh token at Hydra.
                            should_retry_resolution = True
                        else:
                            # Primary is absent, empty, or persistently mismatched
                            # so _persist_refreshed_oauth_tokens would reject the
                            # write anyway: do not burn the refresh token at Hydra.
                            refresh_result = {
                                "logged_in": False,
                                "snapshot": current,
                                "auth": current_auth,
                                "rejected": True,
                            }
                if refresh_result is None and not should_retry_resolution and not cleared_in_lock:
                    outcome, payload = await _refresh_oauth_token(
                        refresh_token=refresh_token,
                        client_id=client_id,
                        auth_public_url=auth_public_url,
                    )
                    if outcome == "ok" and payload is not None:
                        access_token = str(payload.get("access_token") or "").strip()
                        rotated_refresh = (
                            str(payload.get("refresh_token") or "").strip()
                            or refresh_token
                        )
                        saved = await _run_to_thread_uninterruptible(
                            _persist_refreshed_oauth_tokens,
                            snapshot,
                            access_token,
                            rotated_refresh,
                        )
                        if saved:
                            refreshed_snapshot, refreshed_auth = await asyncio.to_thread(
                                _load_oauth_status_records
                            )
                            refreshed_expected = {
                                **snapshot,
                                "access_token": access_token,
                                "refresh_token": rotated_refresh,
                            }
                            if _status_snapshot_matches(
                                refreshed_snapshot, refreshed_expected
                            ):
                                refresh_result = {
                                    "logged_in": True,
                                    "snapshot": refreshed_snapshot,
                                    "auth": refreshed_auth,
                                }
                            elif refreshed_snapshot and _attempt < 2:
                                should_retry_resolution = True
                            else:
                                refresh_result = {
                                    "logged_in": False,
                                    "snapshot": refreshed_snapshot,
                                    "auth": refreshed_auth,
                                }
                        else:
                            # A concurrent account switch won the CAS. Resolve the winner.
                            current, current_auth = await asyncio.to_thread(
                                _load_oauth_status_records
                            )
                            if (
                                current
                                and not _status_snapshot_matches(current, snapshot)
                                and _attempt < 2
                            ):
                                should_retry_resolution = True
                            else:
                                refresh_result = {
                                    "logged_in": False,
                                    "snapshot": current,
                                    "auth": current_auth,
                                }
                    elif outcome == "unavailable":
                        refresh_result = {
                            "logged_in": False,
                            "snapshot": snapshot,
                            "auth": auth,
                        }
                    else:
                        # Clear rejected credentials while still holding the refresh
                        # lock so a waiting sibling process observes the cleared state
                        # instead of replaying the same rejected refresh token.
                        cleared_outcome = await _run_to_thread_uninterruptible(
                            _clear_rejected_oauth_snapshot, snapshot
                        )
                        cleared_in_lock = True
        except (OSError, TimeoutError) as exc:
            logger.warning(
                "community_oauth: cross-process refresh lock unavailable: %s", exc
            )
            return {"logged_in": False, "snapshot": snapshot, "auth": auth}

        if should_retry_resolution:
            return await _resolve_saved_oauth_status(_attempt + 1)
        if refresh_result is not None:
            return refresh_result
        cleared = cleared_outcome if cleared_in_lock else await asyncio.to_thread(
            _clear_rejected_oauth_snapshot, snapshot
        )
    else:
        cleared = await asyncio.to_thread(_clear_rejected_oauth_snapshot, snapshot)
    if not cleared:
        logger.warning("community_oauth: rejected credential cleanup did not complete")
    # Conditional cleanup may succeed while preserving a concurrent login,
    # including a newer auth mirror that now becomes the fallback session.
    current, current_auth = await asyncio.to_thread(_load_oauth_status_records)
    if (
        current
        and not _status_snapshot_matches(current, snapshot)
        and _attempt < 2
    ):
        # A concurrent login replaced the rejected snapshot while cleanup ran.
        return await _resolve_saved_oauth_status(_attempt + 1)
    if cleared:
        return {"logged_in": False, "snapshot": current, "auth": current_auth}
    # Cleanup failed, so the snapshot left on disk may still be the one the
    # cloud just rejected. Flag it: callers must treat that as a definite
    # logout, not as an unverified-but-saved session.
    status = {
        "logged_in": False,
        "snapshot": current or snapshot,
        "auth": current_auth or auth,
    }
    if not current or _status_snapshot_matches(current, snapshot):
        status["rejected"] = True
    return status


async def _run_oauth_status_resolution(
    records_key: str,
    records: tuple[dict | None, dict],
) -> dict[str, Any]:
    try:
        return await _resolve_saved_oauth_status(_records=records)
    finally:
        async with _oauth_status_lock:
            if _oauth_status_tasks.get(records_key) is asyncio.current_task():
                _oauth_status_tasks.pop(records_key, None)


async def resolve_saved_oauth_status() -> dict[str, Any]:
    """Share one refresh-capable saved-session resolution at a time.

    A browser abandoning its local request must not cancel the underlying
    cloud validation. Concurrent callers await the same shielded task, so an
    auth-status fallback cannot queue behind and then repeat a slow delegate
    validation.
    """
    records = await asyncio.to_thread(_load_oauth_status_records)
    records_key = _oauth_status_records_key(*records)
    async with _oauth_status_lock:
        task = _oauth_status_tasks.get(records_key)
        if task is None or task.done():
            task = asyncio.create_task(
                _run_oauth_status_resolution(records_key, records)
            )
            _oauth_status_tasks[records_key] = task
    return await asyncio.shield(task)


# Chat sync (services layer) joins this same resolver, so a rotating refresh
# token is never refreshed twice. Late-bound: patches of this module reach it.
_chat_sync_host.install_oauth_status_resolver(
    resolve_saved_oauth_status=lambda: resolve_saved_oauth_status(),
)


def _load_oauth_logout_records() -> tuple[dict, dict, dict]:
    """Read all logout inputs together on a worker thread."""
    return (
        C._desktop_session_snapshot() or {},
        C._load_auth() or {},
        C._load_social_session() or {},
    )


async def _oauth_attempt_still_current(expected_state: str) -> bool:
    """Whether ``expected_state`` is still the pending OAuth attempt (no newer ``/oauth/start`` replaced it)."""
    _path, pending = await asyncio.to_thread(_load_oauth_pending)
    return bool(pending) and pending.get("state") == expected_state


def _load_oauth_pending() -> tuple[Path | None, dict | None]:
    """Resolve and read the pending OAuth record on a worker thread."""
    path = _oauth_pending_path()
    return path, C._read_json_dict(path) if path else None


def _desktop_session_paths_for_host() -> tuple[str, list[str]]:
    """Return the absolute write target and ordered fallback read paths.

    Path discovery is optional metadata and must not interrupt status polling.
    Deduplicate after absolutizing, since different relative paths can alias.
    """
    try:
        resolved = list(dict.fromkeys(os.path.abspath(p) for p in C._social_session_paths()))
    except (OSError, RuntimeError, ValueError):
        return "", []
    return (resolved[0] if resolved else ""), resolved


def _persist_oauth_credentials(
    auth_payload: dict[str, Any],
    *,
    social_base: str,
    access_token: str,
    refresh_token: str | None,
    local_user_id: str,
    auth_public_url: str,
    client_id: str,
    expected_pending_state: str | None = None,
    authorized_request: Request | None = None,
) -> bool:
    """Persist both OAuth credential files or restore their previous state."""
    auth_path = C._auth_path()
    social_path = C._social_session_path()
    if auth_path is None or social_path is None:
        return False

    rollback_ok = True
    try:
        # Both credential files must move as one unit: a concurrent bind repair
        # or refresh holds this same lock, so without it the two records can be
        # left describing different accounts. The rollback snapshots are read
        # inside the same scope, or a refresh committing between the read and
        # the lock would be rolled back onto an already-consumed refresh token.
        with C._social_session_lock(social_path):
            if authorized_request is not None:
                try:
                    if remote_instance_identity(authorized_request) != auth_payload.get("oauth_attempt_identity"):
                        return False
                except (OSError, ValueError):
                    return False
            if expected_pending_state is not None:
                pending_path = _oauth_pending_path()
                pending = C._read_json_dict(pending_path) if pending_path else None
                if not pending or pending.get("state") != expected_pending_state:
                    return False
            snapshots: list[tuple[Path, bool, dict[str, Any] | None]] = []
            try:
                for path in (auth_path, social_path):
                    existed = path.exists()
                    payload = C._read_json_dict(path) if existed else None
                    if existed and payload is None:
                        logger.warning(
                            "community_oauth: refusing to replace unreadable "
                            "credential file: %s",
                            path.name,
                        )
                        return False
                    snapshots.append((path, existed, payload))
            except OSError as exc:
                logger.warning("community_oauth: credential snapshot failed: %s", exc)
                return False

            login_epoch = (
                str(auth_payload.get("login_epoch") or "").strip()
                or secrets.token_hex(16)
            )
            auth_record = {**auth_payload, "login_epoch": login_epoch}
            auth_saved = C._save_auth_unlocked(auth_record)
            social_saved = auth_saved and C._save_social_session_unlocked(
                social_path,
                social_base,
                access_token,
                refresh_token,
                local_user_id=local_user_id,
                auth_source="oauth",
                auth_public_url=auth_public_url,
                client_id=client_id,
                login_epoch=login_epoch,
            )
            if auth_saved and social_saved:
                C._clear_native_delegates()
                return True

            for path, existed, payload in snapshots:
                # social_saved is necessarily False here: either the social
                # writer was never reached, or its atomic temp+rename write
                # failed and left the old file byte-identical. Rewriting it
                # cannot restore anything, but its failure would flip
                # rollback_ok and make _clear_auth() delete a still-usable
                # session, so leave the file alone.
                if path == social_path:
                    continue
                try:
                    if existed and payload is not None:
                        C._write_private_json(path, payload)
                    elif not existed:
                        path.unlink(missing_ok=True)
                except OSError as exc:
                    rollback_ok = False
                    logger.warning(
                        "community_oauth: credential rollback failed for %s: %s",
                        path.name,
                        exc,
                    )
    except (OSError, TimeoutError) as exc:
        logger.warning("community_oauth: credential persist failed: %s", exc)
        return False

    # A half-restored pair can pass a new auth record off as an active login.
    # _clear_auth() takes the same non-reentrant lock, so it can only run once
    # the scope above released it.
    if not rollback_ok and not C._clear_auth():
        logger.warning("community_oauth: failed to clear credentials after rollback failure")
    return False


@router.post("/oauth/start", summary="启动社区统一账号 OAuth（Desktop PKCE）")
async def oauth_start_endpoint(request: Request):
    identity = await _account_request_identity(request)
    if identity is None or not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)

    auth_url_base = _auth_public_url()
    if not auth_url_base:
        raise HTTPException(status_code=400, detail="auth_url_not_configured")

    client_id = _desktop_client_id() if identity == "local" else (os.environ.get("NEKO_COMMUNITY_WEB_CLIENT_ID", "").strip() or "neko-servers-web-prod")
    if not client_id:
        raise HTTPException(status_code=503, detail="remote_oauth_client_not_configured")
    redirect_uri = _oauth_redirect_uri(request, remote=identity != "local")
    # The relay returns to the entry this browser paired on, where its
    # host-bound instance session cookie is valid.
    public_origin = request_public_origin(request) if identity != "local" else ""
    pending_path = await asyncio.to_thread(_oauth_pending_path)
    if pending_path is None:
        raise HTTPException(status_code=503, detail="oauth_pending_unavailable")

    reused_pending = False
    async with _oauth_start_lock:
        now = time.time()
        pending = await asyncio.to_thread(C._read_json_dict, pending_path)
        try:
            pending_expires_at = float((pending or {}).get("expires_at") or 0)
        except (TypeError, ValueError):
            pending_expires_at = 0.0
        pending_state = str((pending or {}).get("state") or "")
        pending_verifier = str((pending or {}).get("code_verifier") or "")
        if (
            pending_expires_at > now
            and pending_state
            and pending_verifier
            and str((pending or {}).get("redirect_uri") or "") == redirect_uri
            and str((pending or {}).get("client_id") or "") == client_id
            and str((pending or {}).get("auth_public_url") or "").rstrip("/")
            == auth_url_base
            and str((pending or {}).get("instance_identity") or "local") == identity
            # A retry from another entry (port/scheme) must not reuse a state
            # that returns the browser to the first one.
            and str((pending or {}).get("public_origin") or "") == public_origin
        ):
            state = pending_state
            code_verifier = pending_verifier
            expires_at = pending_expires_at
            reused_pending = True
        else:
            state = secrets.token_urlsafe(32)
            if identity != "local":
                state = base64.urlsafe_b64encode(json.dumps({"origin": public_origin, "nonce": state}, separators=(",", ":")).encode()).rstrip(b"=").decode()
            code_verifier = secrets.token_urlsafe(64)
            expires_at = now + _OAUTH_PENDING_TTL_SEC
            try:
                await asyncio.to_thread(
                    C._write_private_json,
                    pending_path,
                    {
                        "state": state,
                        "code_verifier": code_verifier,
                        "redirect_uri": redirect_uri,
                        "client_id": client_id,
                        "auth_public_url": auth_url_base,
                        "created_at": now,
                        "expires_at": expires_at,
                        "instance_identity": identity,
                        "public_origin": public_origin,
                    },
                )
            except OSError as exc:
                logger.warning("community_oauth: failed to persist pending: %s", exc)
                raise HTTPException(
                    status_code=503,
                    detail="oauth_pending_unavailable",
                ) from exc

    code_challenge = _pkce_s256_challenge(code_verifier)
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "response_type": "code",
            "scope": _OAUTH_SCOPE,
        }
    )
    auth_url = f"{auth_url_base}/oauth2/auth?{query}"
    return {
        "auth_url": auth_url,
        "state": state,
        "relay_origin": (_auth_public_url() if identity != "local" and redirect_uri == f"{_auth_public_url().rstrip('/')}/oauth/callback" else None),
        "expires_in": (
            max(1, int(expires_at - time.time()))
            if reused_pending
            else _OAUTH_PENDING_TTL_SEC
        ),
    }


def _public_user_profile(user: dict[str, Any] | None, local_user_id: str | None = None) -> dict[str, Any]:
    """Authorized account profile; never includes tokens or the phone number."""
    source = user if isinstance(user, dict) else {}
    display_name = source.get("display_name") or source.get("username") or source.get("name")
    profile: dict[str, Any] = {
        "display_name": display_name,
        "email": source.get("email"),
    }
    if local_user_id:
        profile = {"id": local_user_id, **profile}
    return profile


def _mask_phone(phone: str) -> str | None:
    """Keep only enough of a phone number to recognise the account (138****0000).

    Spaces and dashes are stripped first, and a leading plus is kept, so
    ``+86 138 0000 0000`` masks as ``+86138****0000`` instead of hiding only
    the last formatted group. Returns None when there are no digits at all.
    """
    digits = "".join(ch for ch in phone if ch.isdigit())
    if not digits:
        return None
    phone = ("+" if phone.startswith("+") else "") + digits
    if len(phone) >= 8:
        return f"{phone[:-8]}****{phone[-4:]}"
    return f"****{phone[-2:]}"


def _persisted_user_profile(user: dict[str, Any] | None, local_user_id: str | None = None) -> dict[str, Any]:
    """User profile persisted to community_auth.json.

    The file is plaintext and read by other local modules, so the phone number
    (shown by the desktop settings page when there is no email) is stored masked.
    """
    profile = _public_user_profile(user, local_user_id)
    source = user if isinstance(user, dict) else {}
    phone = source.get("phone") or source.get("phone_number") or source.get("mobile")
    # Treat numbers containing no digits as missing: this runs after remote bind, and raising would prevent local credentials from being saved.
    masked = _mask_phone(phone.strip()) if isinstance(phone, str) else None
    if masked:
        profile["phone"] = masked
    return profile


async def _account_request_identity(request: Request) -> str | None:
    """Use local desktop policy or a verified remote instance credential."""
    if _loopback_request_source(request):
        return "local"
    identity = getattr(request, "scope", {}).get("neko.instance_identity")
    if identity:
        return identity if _same_origin(request) else None
    try:
        identity = await asyncio.to_thread(remote_instance_identity, request)
        return identity if identity and _same_origin(request) else None
    except (OSError, ValueError, AttributeError):
        return None


@router.get("/oauth/status", summary="社区 OAuth 登录状态（远程不含本机路径）")
async def oauth_status_endpoint(request: Request):
    if not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)

    identity = await _account_request_identity(request)
    if identity is None:
        return JSONResponse({"detail": "loopback_only"}, status_code=403)

    # Remote authorization grants account access, never backend file discovery.
    if identity == "local":
        (session_path, session_paths), status = await asyncio.gather(
            asyncio.to_thread(_desktop_session_paths_for_host), resolve_saved_oauth_status(),
        )
        session_fields = {"session_path": session_path, "session_paths": session_paths}
    else:
        status = await resolve_saved_oauth_status()
        # An opaque, non-authorizing revision lets Electron fence/retry streams
        # after Linux refreshes its cloud token without copying that token.
        access = str((status.get("snapshot") or {}).get("access_token") or "")
        session_fields = {"session_generation": int.from_bytes(hashlib.sha256(access.encode()).digest()[:6], "big")}
    snapshot = status["snapshot"]
    auth = status["auth"]
    if not status["logged_in"] or not snapshot:
        return {
            "logged_in": False,
            "auth_source": None,
            "local_user_id": None,
            "user": None,
            "bind": None,
            "session_saved": status_session_saved(status),
            "community_base_url": C._social_base_url(),
            **session_fields,
        }
    user = auth.get("user") if isinstance(auth.get("user"), dict) else {}
    # Account authorization has already passed; phone and tokens stay private.
    public_profile = _public_user_profile(user)
    return {
        "logged_in": True,
        "auth_source": snapshot.get("auth_source") or None,
        "local_user_id": snapshot.get("local_user_id") or None,
        "user": public_profile,
        "bind": C._public_bind_state(auth),
        "community_base_url": C._social_base_url(),
        **session_fields,
    }


@router.get("/oauth/profile", summary="读取当前社区账号头像")
async def oauth_profile_endpoint(request: Request):
    headers = {"Cache-Control": "no-store"}
    if not C._local_request_source_allowed(request) or await _account_request_identity(request) is None:
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=403, headers=headers)
    try:
        async with asyncio.timeout(6):
            status = await resolve_saved_oauth_status()
            snapshot = status.get("snapshot") or {}
            if not status.get("logged_in"):
                if snapshot.get("access_token") and not status.get("rejected"):
                    # Unverified saved credentials are not a confirmed logout.
                    return JSONResponse({"detail": "profile_unavailable"}, status_code=503, headers=headers)
                return JSONResponse({"local_user_id": None, "avatar_url": None}, headers=headers)
            base = str(snapshot.get("base_url") or C._social_base_url()).rstrip("/")
            profile = status.get("verified_profile")
            if profile is None:
                # Token refresh can succeed before a user profile was fetched.
                lookup = await C._lookup_cloud_identity(base, snapshot.get("access_token") or "")
                profile = None if lookup.identity is None else {
                    "local_user_id": lookup.identity.local_user_id,
                    "avatar_url": lookup.identity.user.get("avatar_url"),
                }
            current = await asyncio.to_thread(C._desktop_session_snapshot)
            # Validation and a fallback lookup can both race a session change.
            if not current or any(current.get(key) != snapshot.get(key) for key in (
                "local_user_id", "access_token", "base_url", "auth_source",
            )):
                return JSONResponse({"detail": "session_changed"}, status_code=409, headers=headers)
            # Legacy sessions can lack UUID metadata. Only the cloud-verified
            # profile may supply it, while an existing stored ID must match.
            if profile is None or not profile["local_user_id"] or (
                snapshot.get("local_user_id") and profile["local_user_id"] != snapshot["local_user_id"]
            ):
                return JSONResponse({"detail": "profile_unavailable"}, status_code=503, headers=headers)
            avatar = profile["avatar_url"]
            return JSONResponse({
                "local_user_id": profile["local_user_id"],
                "avatar_url": avatar if isinstance(avatar, str) else None,
                "community_base_url": base,
            }, headers=headers)
    except TimeoutError:
        return JSONResponse({"detail": "profile_unavailable"}, status_code=503, headers=headers)


@contextlib.asynccontextmanager
async def visit_account_change(new_local_user_id: str | None = None):
    """Wrap a credential change: logout (``None``) or a login as ``new_local_user_id``.

    While the block runs no visit is admitted, and live visits are ended
    and their upload files sealed before it starts (they record the account
    they ran under), unless it is a re-login as the account already signed
    in (checked once the fence is up). Without the visit package loaded
    there is nothing to fence.
    """
    runtime = sys.modules.get("main_routers.visit_router.runtime")
    if runtime is None:
        yield
        return

    async def ends_visits() -> bool:
        if new_local_user_id is None:
            return True
        from main_routers.visit_router.accounts import local_account

        # Compare only after the gate is raised: no new visits enter during comparison, and account changes from another login remain visible
        return await local_account() != new_local_user_id

    async with runtime.account_change(ends_visits=ends_visits):
        yield


@router.post("/oauth/logout", summary="清除社区 OAuth 本地会话（best-effort revoke）")
async def oauth_logout_endpoint(request: Request):
    if await _account_request_identity(request) is None:
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=403)
    if not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403)

    # Finish ongoing visits and wait for upload archival (retaining the account used for each session); admit no new visits while clearing local login state
    async with visit_account_change():
        return await _oauth_logout()


@router.post(
    "/oauth/rebind-client",
    summary="用本机证明把这台设备改绑到当前社区账号（需用户确认）",
)
async def oauth_rebind_client_endpoint(request: Request, payload: dict | None = Body(default=None)):
    """Move this install from another account to the signed-in one.

    The signed-in OAuth token and this install's persisted client proof stay
    on this machine: the browser never hands a platform bearer to localhost,
    and the cloud only accepts ``rebind`` with a freshly approved local proof.
    Nothing moves between accounts; only the device's owner changes.
    """
    headers = {"Cache-Control": "no-store"}
    if await _account_request_identity(request) is None:
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=403, headers=headers)
    if not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "origin_not_allowed"}, status_code=403, headers=headers)
    if not isinstance(payload, dict) or payload.get("confirm") is not True:
        # A blind POST must not move device ownership. The UI sends exactly
        # ``{"confirm": true}`` only after the user confirmed the rebind.
        return JSONResponse({"detail": "confirmation_required"}, status_code=400, headers=headers)

    # Same fences as login and logout: no other account can be saved, and no
    # logout can clear this one, between reading the session and recording
    # the cloud's answer for it.
    async with community_device_hold.ownership_lock, _oauth_start_lock:
        saved = await asyncio.to_thread(C._desktop_session_snapshot) or {}
        expected_user = C._normalize_local_user_id(saved.get("local_user_id"))
        # Passing the signed-in account keeps live visits running: ownership
        # of the device changes, the account using it does not.
        async with visit_account_change(expected_user):
            return await _rebind_current_session(headers, expected_user)


async def _rebind_current_session(headers: dict[str, str], expected_user: str | None) -> JSONResponse:
    status = await resolve_saved_oauth_status()
    snapshot = status.get("snapshot") or {}
    access_token = str(snapshot.get("access_token") or "").strip()
    local_user_id = C._normalize_local_user_id(snapshot.get("local_user_id"))
    if (
        not status.get("logged_in")
        or not access_token
        or not local_user_id
        or local_user_id != expected_user
    ):
        return JSONResponse({"detail": "desktop_login_required"}, status_code=409, headers=headers)
    if snapshot.get("auth_source") != "oauth":
        return JSONResponse(
            {
                "detail": "oauth_session_required",
                "hint": "请在 NEKO 中退出后改用社区统一账号重新登录，再改绑这台设备。",
            },
            status_code=409,
            headers=headers,
        )

    # The token was validated against the session's own community; never send
    # it to a different one that the configuration now points at.
    session_base = str(snapshot.get("base_url") or "").strip().rstrip("/")
    configured_base = C._social_base_url()
    if session_base and not same_endpoint(session_base, configured_base):
        return JSONResponse({"detail": "community_base_url_changed"}, status_code=409, headers=headers)

    # The cloud may answer that another account owns this device. Hold uploads
    # on disk first, so that answer is never lost to a failed write and a
    # restart; only a successful, recorded rebind releases the hold.
    if not await asyncio.to_thread(
        community_device_hold.begin_ownership_check, C._credential_dir()
    ):
        return JSONResponse(
            {"detail": "local_bind_state_not_saved"}, status_code=503, headers=headers,
        )

    bind = await _oauth_guest_bind(configured_base, access_token, rebind=True)
    public_bind = C._public_bind_state({"bind": bind})
    if not bind.get("bound"):
        error = str(bind.get("error") or "rebind_failed")
        if error in (_BIND_OWNERSHIP_CONFLICT, LEGACY_DEVICE_OWNED_ELSEWHERE):
            # Confirmed: another account still owns this device. Hold uploads
            # even if the login itself never saw the conflict, and record it
            # on the login too so the hold has a second copy on disk.
            conflict = {"bound": False, "error": _BIND_OWNERSHIP_CONFLICT}
            await asyncio.to_thread(C._record_device_hold, conflict, local_user_id)
            await asyncio.to_thread(
                C._persist_repaired_bind, access_token, conflict, same_account=(local_user_id, "oauth"),
            )
        status_code = 502 if error == "cloud_unreachable" else 409
        return JSONResponse({"detail": error, "bind": public_bind}, status_code=status_code, headers=headers)

    # The cloud now lists this account as the owner. Record that as a fact
    # about the device; if the desktop host has switched accounts meanwhile,
    # the owner comparison keeps the new account's uploads held.
    hold_saved = await asyncio.to_thread(C._record_device_hold, bind, local_user_id)
    saved = await asyncio.to_thread(
        C._persist_repaired_bind, access_token, bind, same_account=(local_user_id, "oauth"),
    )
    if not saved:
        current = await asyncio.to_thread(C._desktop_session_snapshot) or {}
        if C._normalize_local_user_id(current.get("local_user_id")) != local_user_id:
            return JSONResponse(
                {"detail": "desktop_login_required", "bind": public_bind},
                status_code=409,
                headers=headers,
            )
    if not (saved and hold_saved):
        # Retrying is safe: the device is already ours, so the cloud answers
        # the same way and these writes get another chance.
        return JSONResponse(
            {"detail": "local_bind_state_not_saved", "bind": public_bind},
            status_code=503,
            headers=headers,
        )
    return JSONResponse({"ok": True, "bind": public_bind}, headers=headers)


async def _oauth_logout() -> dict:
    snapshot, auth, social = await asyncio.to_thread(_load_oauth_logout_records)
    client_id = (
        str(auth.get("client_id") or "").strip()
        or str(social.get("client_id") or "").strip()
        or _desktop_client_id()
    )
    auth_public_url = str(
        snapshot.get("auth_public_url")
        or auth.get("auth_public_url")
        or social.get("auth_public_url")
        or _auth_public_url()
    ).strip().rstrip("/")
    await _revoke_tokens_best_effort(
        access_token=snapshot.get("access_token"),
        refresh_token=snapshot.get("refresh_token"),
        client_id=client_id,
        auth_public_url=auth_public_url,
    )
    await asyncio.to_thread(_unlink_pending)
    if not await asyncio.to_thread(C._clear_auth):
        raise HTTPException(status_code=500, detail="local_clear_failed")
    return {"ok": True}


@router.get("/oauth/completion")
async def oauth_completion_endpoint(request: Request, state: str = Query(..., min_length=1, max_length=2048)):
    """Confirm this client's OAuth attempt, never another saved global login."""
    identity = await _account_request_identity(request)
    if identity is None or not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=403)
    status = await resolve_saved_oauth_status()
    auth = status.get("auth") or {}
    matches = secrets.compare_digest(str(auth.get("oauth_attempt_state") or ""), hashlib.sha256(state.encode()).hexdigest())
    return JSONResponse({"logged_in": bool(status["logged_in"] and matches and auth.get("oauth_attempt_identity") == identity)}, headers={"Cache-Control": "no-store"})


class RemoteOAuthCallback(BaseModel):
    """One-time code from the fixed IdP relay; no cloud token enters the browser."""
    code: str | None = Field(None, min_length=1, max_length=4096)
    state: str = Field(..., min_length=1, max_length=2048)
    error: str | None = Field(None, min_length=1, max_length=100)


@router.post("/oauth/remote-callback")
async def oauth_remote_callback_endpoint(request: Request, payload: RemoteOAuthCallback):
    """Redeem only for the authorized browser that initiated this attempt."""
    identity = await _account_request_identity(request)
    if identity is None or not C._local_request_source_allowed(request):
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=403)
    response = await _handle_oauth_callback(payload.code, payload.state, payload.error, instance_identity=identity,
                                          authorized_request=request if identity != "local" else None)
    body: dict[str, Any] = {"ok": response.status_code == 200}
    if response.status_code == 200:
        # The conflict page and its rebind button do not reach remote browsers.
        body["bind"] = C._public_bind_state(await asyncio.to_thread(C._load_auth))
    return JSONResponse(body, status_code=response.status_code, headers={"Cache-Control": "no-store"})


@callback_router.get("/oauth/relay", response_class=HTMLResponse)
async def oauth_remote_relay_landing(request: Request):
    """Redeem a fragment-only result in the initiating instance's own origin.

    The popup never receives an opener. Only an authorized host cookie may
    load this landing page, and the normal callback enforces PKCE/session/state.
    The same-origin channel coordinates completion/navigation, never tokens.
    """
    if not request.scope.get("neko.instance_identity"):
        return JSONResponse({"detail": "instance_authorization_required"}, status_code=401)
    community_origin = str(httpx.URL(C._social_base_url()).copy_with(path="", query=None, fragment=None)).rstrip("/")
    script = """(async()=>{
      const raw=location.hash.slice(1);history.replaceState(null,'',location.pathname);
      let data;try{data=JSON.parse(decodeURIComponent(raw));}catch(_){return;}
      if(!data||typeof data.state!=='string'||!data.state||data.state.length>2048)return;
      const channel=new BroadcastChannel('neko-oauth:'+data.state);
      channel.onmessage=(event)=>{
        const message=event.data;if(!message||message.type!=='navigate'||message.state!==data.state)return;
        try{const target=new URL(message.url);if(target.origin!==COMMUNITY_ORIGIN)return;
          channel.close();location.replace(target.href);}catch(_){}
      };
      channel.postMessage({type:'redeeming',state:data.state});
      try{const response=await fetch('/api/card-drop/oauth/remote-callback',{
        method:'POST',cache:'no-store',credentials:'same-origin',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({state:data.state,code:data.code||null,error:data.error||null})});
        channel.postMessage({type:'complete',state:data.state,ok:response.ok});
        if(!response.ok)window.close();
      }catch(_){channel.postMessage({type:'complete',state:data.state,ok:false});}
      // Both post-login handoffs can take 120 seconds; keep navigation available.
      const relayCleanupTimer=setTimeout(()=>channel.close(),180000);
      window.addEventListener('pagehide',()=>{
        clearTimeout(relayCleanupTimer);channel.close();
      },{once:true});
    })();""".replace("COMMUNITY_ORIGIN", json.dumps(community_origin))
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return HTMLResponse("<!doctype html><html><meta charset=utf-8><title>NEKO</title><script>" + script + "</script></html>",
                        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "Content-Security-Policy": "default-src 'none'; connect-src 'self'; script-src 'sha256-" + digest + "'; frame-ancestors 'none'; base-uri 'none'"})


async def _handle_oauth_callback(
    code: str | None,
    state: str | None,
    error: str | None = None,
    *,
    instance_identity: str | None = None,
    authorized_request: Request | None = None,
) -> HTMLResponse:
    _pending_path, pending = await asyncio.to_thread(_load_oauth_pending)
    if not pending:
        return _callback_html(
            "登录尚未开始",
            "请回到 NEKO 重新点击社区登录。",
            status_code=400,
        )

    if instance_identity is not None and (pending.get("instance_identity") or "local") != instance_identity:
        return _callback_html("登录校验失败", "请回到发起登录的 NEKO 页面重试。", status_code=403)

    expected_state = str(pending.get("state") or "")

    try:
        expires_at = float(pending.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    if time.time() > expires_at:
        await _clear_pending_attempt(expected_state)
        return _callback_html(
            "登录已过期",
            "请回到 NEKO 重新点击社区登录。",
            status_code=400,
        )

    expected_state = str(pending.get("state") or "")
    if not expected_state or not state or not secrets.compare_digest(state.encode(), expected_state.encode()):
        return _callback_html(
            "登录校验失败",
            "OAuth state 不匹配，请回到 NEKO 重试。",
            status_code=400,
        )

    if error:
        await _clear_pending_attempt(expected_state)
        if error == "access_denied":
            return _callback_html(
                "登录已取消",
                "你已取消社区登录，可关闭此页并回到 NEKO。",
                status_code=400,
            )
        return _callback_html(
            "登录未完成",
            "Auth 未完成授权，请回到 NEKO 重试。",
            status_code=400,
        )

    if not code:
        await _clear_pending_attempt(expected_state)
        return _callback_html(
            "登录未完成",
            "Auth 未返回授权码，请回到 NEKO 重试。",
            status_code=400,
        )

    code_verifier = str(pending.get("code_verifier") or "")
    redirect_uri = str(pending.get("redirect_uri") or _oauth_redirect_uri())
    client_id = str(pending.get("client_id") or _desktop_client_id())
    auth_public_url = str(pending.get("auth_public_url") or _auth_public_url()).rstrip("/")
    if not code_verifier:
        await _clear_pending_attempt(expected_state)
        return _callback_html(
            "登录数据不完整",
            "请回到 NEKO 重新点击社区登录。",
            status_code=400,
        )

    try:
        token_payload = await _exchange_oauth_code(
            code=code,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            client_id=client_id,
            auth_public_url=auth_public_url,
        )
    except HTTPException as exc:
        await _clear_pending_attempt(expected_state)
        detail = str(exc.detail) if exc.detail else "换取登录凭证失败"
        return _callback_html("登录失败", detail, status_code=400)

    access_token = str(token_payload.get("access_token") or "").strip()
    refresh_token = str(token_payload.get("refresh_token") or "").strip() or None
    if not access_token:
        await _clear_pending_attempt(expected_state)
        return _callback_html(
            "登录失败",
            "Auth 未返回有效 access token。",
            status_code=400,
        )

    social_base = C._social_base_url()
    try:
        bootstrap = await _bootstrap_session(social_base, access_token)
    except HTTPException as exc:
        await _clear_pending_attempt(expected_state)
        detail = str(exc.detail) if exc.detail else "无法建立社区会话"
        return _callback_html("登录失败", detail, status_code=400)

    user = bootstrap.get("user") if isinstance(bootstrap.get("user"), dict) else {}
    local_user_id = C._normalize_local_user_id(user.get("id"))
    if not local_user_id:
        await _clear_pending_attempt(expected_state)
        return _callback_html(
            "登录失败",
            "社区身份响应无效。",
            status_code=400,
        )

    async with community_device_hold.ownership_lock:
        # A device bound to another account must not block switching accounts.
        # The login still completes; only the one-time guest migration is skipped
        # and the device keeps its owner until the user explicitly rebinds it.
        # Hold uploads on disk first, so the cloud's answer cannot be lost to
        # a restart before it is recorded. Without that hold, do not ask: the
        # login still completes and the guest migration waits for a later bind.
        check = await asyncio.to_thread(community_device_hold.begin_bind_check, C._credential_dir())
        if check is None:
            bind = {"bound": False, "error": "local_bind_state_not_saved"}
        else:
            bind = await _oauth_guest_bind(social_base, access_token)
        cloud_bind = bind

        auth_payload = {
            "schema_version": C._SOCIAL_SESSION_SCHEMA_VERSION,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "local_user_id": local_user_id,
            "auth_source": "oauth",
            "auth_public_url": auth_public_url,
            "client_id": client_id,
            "user": _persisted_user_profile(user, local_user_id),
            "bind": bind,
            "oauth_attempt_state": hashlib.sha256(expected_state.encode()).hexdigest(),
            "oauth_attempt_identity": pending.get("instance_identity") or "local",
        }
        await asyncio.to_thread(C._remember_confirmed_owner)
        carried = C._carry_unwritten_hold(bind)
        if carried is not bind:
            bind = carried
            auth_payload["bind"] = bind
        async with _oauth_start_lock:
            if not await _oauth_attempt_still_current(expected_state):
                # A newer /oauth/start superseded this login: credential writes will already be rejected, so do not end ongoing visits for it first
                credentials_saved = False
            else:
                # Switching community accounts: finish ongoing visits and await upload archival; admit no new visits while saving the new account's login state
                async with visit_account_change(local_user_id):
                    credentials_saved = await asyncio.to_thread(
                        _persist_oauth_credentials, auth_payload, social_base=social_base,
                        access_token=access_token, refresh_token=refresh_token,
                        local_user_id=local_user_id, auth_public_url=auth_public_url,
                        client_id=client_id, expected_pending_state=expected_state,
                        authorized_request=authorized_request,
                    )
                    if credentials_saved:
                        # Inside the login lock: a newer login cannot be saved
                        # between this login's credentials and its device record.
                        await asyncio.to_thread(
                            C._settle_bind_check, check, cloud_bind, local_user_id, bind,
                        )
            if not credentials_saved:
                # The login left in place keeps uploading; hold if this answer
                # shows the device record is out of date.
                await asyncio.to_thread(C._settle_bind_check, check, cloud_bind, local_user_id, None)
            await asyncio.to_thread(_unlink_pending, expected_state)
    if not credentials_saved:
        return _callback_html(
            "登录未完成",
            "凭证未能完成本地保存，请回到 NEKO 重试。",
            status_code=400,
        )

    if bind.get("error") == _BIND_OWNERSHIP_CONFLICT:
        return _ownership_conflict_callback_html()
    if bind.get("error") == client_registration.LEGACY_REBIND_DETAIL:
        return _callback_html(
            "社区登录已完成",
            "云端还没有这台旧设备的证明记录，游客卡牌暂时不会并入当前账号。"
            "可以先回到 NEKO 重新登录一次；如果仍然看到这条提示，请联系管理员核对设备归属，"
            "完成资产迁移后再登录即可补上证明。",
            status_code=200,
        )
    return _callback_html(
        "社区登录已完成",
        "可关闭此页，回到 NEKO 继续使用社区功能。",
        status_code=200,
    )


@callback_router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback_endpoint(
    request: Request,
    code: str | None = Query(None, min_length=1),
    state: str | None = Query(None, min_length=1),
    error: str | None = Query(None, min_length=1, max_length=100),
):
    identity = request.scope.get("neko.instance_identity") or ("local" if _loopback_request_source(request) else None)
    if identity is None:
        return _callback_html("登录校验失败", "请先连接 NEKO 实例。", status_code=403)
    return await _handle_oauth_callback(code, state, error, instance_identity=identity,
                                      authorized_request=request if identity != "local" else None)


@callback_router.get("/api/card-drop/oauth/callback", response_class=HTMLResponse)
async def oauth_callback_alias_endpoint(
    request: Request,
    code: str | None = Query(None, min_length=1),
    state: str | None = Query(None, min_length=1),
    error: str | None = Query(None, min_length=1, max_length=100),
):
    """Alias kept for logger redaction parity; primary Hydra URI is ``/oauth/callback``."""
    return await oauth_callback_endpoint(request, code, state, error)


async def _exchange_oauth_code(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    client_id: str,
    auth_public_url: str,
) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_SEC)) as client:
            response = await client.post(
                f"{auth_public_url.rstrip('/')}/oauth2/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": code,
                    "code_verifier": code_verifier,
                    "redirect_uri": redirect_uri,
                },
                headers={
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                },
            )
    except httpx.HTTPError as exc:
        logger.info("community_oauth: token exchange failed: %s", exc)
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc

    if response.status_code >= 400:
        logger.info("community_oauth: token exchange rejected: %s", response.status_code)
        raise HTTPException(status_code=400, detail="Auth OAuth token 交换失败")

    try:
        data = response.json()
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="Auth OAuth token 响应无效") from exc
    if not isinstance(data, dict) or not data.get("access_token"):
        raise HTTPException(status_code=502, detail="Auth OAuth token 响应无效")
    return data


async def _bootstrap_session(social_base: str, access_token: str) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_SEC)) as client:
            response = await client.post(
                f"{social_base.rstrip('/')}/api/auth/session/bootstrap",
                headers={"Authorization": f"Bearer {access_token}"},
                json=await asyncio.to_thread(community_bootstrap_locale_hints),
            )
    except httpx.HTTPError as exc:
        logger.info("community_oauth: bootstrap failed: %s", exc)
        raise HTTPException(status_code=502, detail="无法连接社区服务") from exc

    if response.status_code >= 400:
        try:
            detail = response.json().get("detail") or f"http_{response.status_code}"
        except (ValueError, TypeError, AttributeError):
            detail = f"http_{response.status_code}"
        raise HTTPException(status_code=400, detail=str(detail))

    try:
        data = response.json()
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="社区身份响应无效") from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="社区身份响应无效")
    return data


def _response_detail(res: Any) -> Any:
    try:
        return res.json().get("detail")
    except (ValueError, TypeError, AttributeError):
        return None


async def _bind_signed_in_login(social_base: str, access_token: str, local_user_id: str) -> dict | None:
    """Bind the device for the signed-in login and record the cloud's answer.

    Call with the device ownership lock held. Returns None without asking the cloud
    when the hold could not be written first.
    """
    check = await asyncio.to_thread(community_device_hold.begin_bind_check, C._credential_dir())
    if check is None:
        return None
    bind = await _oauth_guest_bind(social_base, access_token)
    conflict = bind.get("error") == _BIND_OWNERSHIP_CONFLICT
    persisted = False
    if bind.get("bound") or conflict:
        # Persist repaired binds and terminal conflicts alike, or /auth-status
        # keeps reporting the stale transient failure and every later handoff
        # repeats the bind round trip.
        persisted = await asyncio.to_thread(C._persist_repaired_bind, access_token, bind)
    # A success only releases the hold when it was recorded for the
    # still-current login; a stale account's success must not clear a newer
    # conflict. Recording a conflict is always safe.
    await asyncio.to_thread(
        C._settle_bind_check, check, bind, local_user_id, bind if persisted or conflict else None,
    )
    return bind


async def reconfirm_device_owner() -> None:
    """Ask the cloud again with the signed-in login when an earlier answer was lost.

    A login that stopped mid-check, or whose request failed after it may have
    reached the cloud, leaves the check on disk and uploads held. Nothing else
    would ask again for a login that already shows as bound.
    """
    # Serialize ownership changes from the cloud request through its local
    # commit. Starting a new PKCE attempt only writes the pending login file.
    async with community_device_hold.ownership_lock:
        if not await asyncio.to_thread(community_device_hold.check_pending, C._credential_dir()):
            return
        # Refresh-capable: an expired token would be refused on every retry
        # and keep uploads held after the network recovers.
        status = await resolve_saved_oauth_status()
        snapshot = status.get("snapshot") or {}
        access_token = str(snapshot.get("access_token") or "").strip()
        local_user_id = C._normalize_local_user_id(snapshot.get("local_user_id"))
        if (
            not status.get("logged_in") or snapshot.get("auth_source") != "oauth"
            or not access_token or not local_user_id
        ):
            return
        # Never send the token to a community other than its own; the check
        # stays and uploads stay held.
        session_base = str(snapshot.get("base_url") or "").strip().rstrip("/")
        if not same_endpoint(session_base, C._social_base_url()):
            return
        await _bind_signed_in_login(session_base, access_token, local_user_id)


# facts_sync asks for this before its upload gate; late-bound so patches reach it.
community_device_hold.install_check_resolver(lambda: reconfirm_device_owner())


async def _oauth_guest_bind(
    social_base: str,
    access_token: str,
    *,
    rebind: bool = False,
) -> dict[str, Any]:
    """Best-effort OAuth guest migration via binding challenge.

    Failures, including an ownership conflict, are recorded in the returned
    bind state and never abort the login. ``rebind`` asks the cloud to move a
    device bound to another account to this one; only an explicit user action
    may set it, and the cloud still requires this install's local proof.
    """
    bind: dict[str, Any] = {"bound": False, "error": None}
    base = social_base.rstrip("/")
    if not client_registration.proof_transport_allowed(base):
        logger.warning("community_oauth: refusing to send client_proof to %s", base)
        bind["error"] = "insecure_transport"
        return bind
    credentials = await asyncio.to_thread(C._get_client_credentials)
    if not credentials:
        bind["error"] = "client_not_registered"
        return bind
    client_id, client_proof = credentials
    headers = {"Authorization": f"Bearer {access_token}"}

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_SEC)) as client:
            challenge_res = await client.post(
                f"{base}/api/auth/bind-client/challenge",
                headers=headers,
                json={"client_id": client_id},
            )
            if challenge_res.status_code >= 400:
                bind["error"] = (
                    _response_detail(challenge_res)
                    or f"http_{challenge_res.status_code}"
                )
                return bind

            try:
                challenge_body = challenge_res.json()
            except (ValueError, TypeError):
                challenge_body = None
            if not isinstance(challenge_body, dict):
                bind["error"] = "invalid_client_binding_challenge"
                return bind
            challenge = str(challenge_body.get("binding_challenge") or "").strip()
            if not challenge:
                bind["error"] = "invalid_client_binding_challenge"
                return bind

            approval_payload = {
                "client_id": client_id,
                "client_proof": client_proof,
                "binding_challenge": challenge,
            }

            async def _approve():
                res = await client.post(
                    f"{base}/api/clients/bind-approval", json=approval_payload
                )
                return res, _response_detail(res)

            approval_res, approval_detail = await _approve()
            # First cloud call from this install can predate registration; the
            # bind-approval 403 is indistinguishable from a stale proof, so
            # register and retry exactly once before surfacing the failure.
            if client_registration.looks_unregistered(
                approval_res.status_code, approval_detail
            ) and await client_registration.ensure_client_registered(base, force=True):
                approval_res, approval_detail = await _approve()

            if (
                approval_res.status_code >= 400
                and approval_detail == client_registration.LEGACY_REBIND_DETAIL
            ):
                # The cloud only stores this proof when the row is already bound
                # to the signed-in account. A 409 means it is not ours: never
                # retry it with another secret.
                try:
                    adopt_res = await client.post(
                        f"{base}/api/clients/adopt-proof",
                        headers=headers,
                        json={"client_id": client_id, "client_proof": client_proof},
                    )
                except (httpx.HTTPError, OSError) as exc:
                    # The row is still known to lack a proof; keep that code so
                    # the callback shows recovery guidance, not a generic outage.
                    logger.info("community_oauth: adopt-proof failed: %s", exc)
                else:
                    adopt_detail = _response_detail(adopt_res)
                    if adopt_res.status_code < 400:
                        approval_res, approval_detail = await _approve()
                    elif adopt_detail == _BIND_OWNERSHIP_CONFLICT:
                        # The cloud has no proof for this old device, and only
                        # its owner may attach one, so a rebind cannot prove
                        # this machine holds it. Report that distinctly: the
                        # owner has to unbind it, retrying here never helps.
                        bind["error"] = LEGACY_DEVICE_OWNED_ELSEWHERE if rebind else _BIND_OWNERSHIP_CONFLICT
                        return bind
                    else:
                        log = logger.info if adopt_res.status_code == 409 else logger.warning
                        log(
                            "community_oauth: adopt-proof returned %s: %s",
                            adopt_res.status_code,
                            adopt_detail,
                        )

            if approval_res.status_code >= 400:
                bind["error"] = approval_detail or f"http_{approval_res.status_code}"
                return bind

            bind_body: dict[str, Any] = {
                "client_id": client_id,
                "binding_challenge": challenge,
            }
            if rebind:
                bind_body["rebind"] = True
            bind_res = await client.post(
                f"{base}/api/auth/bind-client",
                headers=headers,
                json=bind_body,
            )
            if bind_res.status_code < 400:
                bind["bound"] = True
                return bind
            if bind_res.status_code >= 500:
                # A server or proxy error does not prove the bind was not
                # committed; treat it like a request that got no answer.
                bind["error"] = community_device_hold.CLOUD_UNREACHABLE
                logger.info("community_oauth: guest bind returned %s", bind_res.status_code)
                return bind
            bind["error"] = _response_detail(bind_res) or f"http_{bind_res.status_code}"
    except (httpx.HTTPError, OSError) as exc:
        bind["error"] = community_device_hold.CLOUD_UNREACHABLE
        logger.info("community_oauth: guest bind failed: %s", exc)
    return bind


async def _revoke_tokens_best_effort(
    *,
    access_token: str | None,
    refresh_token: str | None,
    client_id: str,
    auth_public_url: str,
) -> None:
    if not auth_public_url:
        return
    tokens = [
        ("refresh_token", refresh_token),
        ("access_token", access_token),
    ]
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
            for token_type_hint, token_value in tokens:
                if not isinstance(token_value, str) or not token_value:
                    continue
                try:
                    await client.post(
                        f"{auth_public_url.rstrip('/')}/oauth2/revoke",
                        data={
                            "token": token_value,
                            "token_type_hint": token_type_hint,
                            "client_id": client_id,
                        },
                        headers={
                            "accept": "application/json",
                            "content-type": "application/x-www-form-urlencoded",
                        },
                    )
                except httpx.HTTPError as exc:
                    logger.debug(
                        "community_oauth: revoke failed for %s: %s",
                        token_type_hint,
                        exc,
                    )
    except httpx.HTTPError as exc:
        logger.debug("community_oauth: revoke client setup failed: %s", exc)
