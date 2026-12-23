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

"""Thin router facade and host-capability wiring for N.E.K.O. Servers visit client.

Domain client logic lives in ``services/visit/credentials.py``. This module owns:

* registering ``main_logic.visit.identity`` / ``main_logic.visit.sanitize`` and
  router-scoped OAuth session resolution (:func:`_servers_session`) into
  ``services.visit.host`` via late-binding wrappers;
* forwarding module-level monkeypatch targets (``get_external_http_client``,
  ``social_base_url``, ``_servers_session``, ``_sleep``, ``_refresh_pubkeys``)
  and keeping the four module-level ``_pubkeys_*`` slots synchronized for
  existing tests.
"""

from __future__ import annotations

import asyncio
import sys
import time
from typing import Any, Awaitable, Callable, Iterable, Mapping

import httpx2 as httpx

import config.visit_settings as visit_settings  # noqa: F401
from config.visit_settings import VISIT_VENDOR_REFRESH_MARGIN_S, VISIT_VIDEO_TIER_DEFAULT
from main_logic.visit.identity import (
    FetchedPubkeys,
    MalformedTicket,
    PubkeySet,
    parse_pubkeys_response,
    peek_ticket_claims,
    ticket_ttl_s,
)
from main_logic.visit.sanitize import sanitize_display_name
from services.visit import credentials as _svc
from services.visit import host as _host
from services.visit.credentials import (  # noqa: F401
    CANCEL_DONE_REPLIES,
    CREDENTIALS_ERROR_CONTRACT,
    INVITE_CODE_RE,
    INVITE_LOGGERS,
    PREVIEW_ERROR_CONTRACT,
    ROLES,
    STARTUP_CANCEL_ERROR_CONTRACT,
    TRANSPORTS,
    ErrorFactory,
    InviteCodeLogRedactor,
    InvitePreview,
    PubkeysState,
    VisitAccountChanged,
    VisitBanned,
    VisitConcurrencyLimit,
    VisitCredentials,
    VisitCrossRegionUnsupported,
    VisitInviteExpired,
    VisitInviteFormat,
    VisitInviteInvalid,
    VisitInviteNotFound,
    VisitLivekitHostRejected,
    VisitLoginRequired,
    VisitQuotaExceeded,
    VisitRateLimited,
    VisitRoomEnded,
    VisitServersError,
    VisitServersUnreachable,
    VisitTierNotEntitled,
    _CANCEL_BACKOFF_S,
    _CANCEL_TIMEOUT_S,
    _CREDENTIALS_TIMEOUT_S,
    _DISPLAY_NAME_MAX_CHARS,
    _ENTITLEMENT_MAX_KEYS,
    _HELLO_TICKET_MAX_BYTES,
    _INVITE_PATH_MARK,
    _INVITE_PATH_RE,
    _JS_MAX_SAFE_INT,
    _LIVEKIT_TOKEN_MAX_CHARS,
    _PREVIEW_TIMEOUT_S,
    _PUBKEYS_RETRY_MIN_S,
    _PUBKEYS_TIMEOUT_S,
    _REGION_WAIT_S,
    _RETRY_AFTER_MAX_S,
    _ROOM_ID_MAX_CHARS,
    _SERVERS_CODE_RE,
    _TRTC_SIG_MAX_CHARS,
    _TRTC_USER_ID_RE,
    _VID_RE,
    _VISIT_UID_RE,
    _BadResponse,
    _ServersSession,
    _app_version,
    _banned_until,
    _body_code,
    _body_json,
    _dev_livekit_host,
    _diag_code,
    _finite,
    _grant_ttl_ok,
    _is_loopback_name,
    _json_int_or_inf,
    _log_refresh_failure,
    _map_error,
    _need,
    _note_banned,
    _parse_credentials,
    _parse_livekit,
    _parse_preview,
    _parse_trtc,
    _region_hint,
    _require_invite_code,
    _retry_after,
    _short_str,
    _token_str,
    allowed_livekit_hosts,
    banned_recently,
    install_invite_log_redactor,
    is_locally_blocked,
    logger,
    redact_invite_paths,
    resolve_char_tag,
)
from utils.http.external_client import get_external_http_client
from utils.social_base import social_base_url

# Test injection point: backoff wait.
_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep

# Module-level pubkeys cache slots (tests read/write these directly on this module).
_pubkeys_fetched: FetchedPubkeys | None = None
_pubkeys_failed_at: float | None = None
_pubkeys_inflight: asyncio.Task | None = None
_pubkeys_requested_by: asyncio.Task | None = None

_THIS_MODULE = sys.modules[__name__]


def _reset_for_tests() -> None:
    """Clear module caches (unit tests only)."""
    _svc._reset_for_tests(state=_THIS_MODULE)


async def _servers_session() -> _ServersSession:
    """Resolve the community OAuth session (refreshing it when needed) for one Servers call.

    The bearer is the one in the snapshot the resolver just validated, never
    a re-read of the session file. Not logged in -> :class:`VisitLoginRequired`; a saved session the cloud
    could not verify right now -> :class:`VisitServersUnreachable`. A login
    that belongs to another community origin is never sent to the configured
    one (same posture as the card-drop routes).
    """
    from main_routers import card_drop_router as card_drop
    from main_routers import community_oauth

    status = await community_oauth.resolve_saved_oauth_status()
    if not status.get("logged_in"):
        if community_oauth.status_session_saved(status):
            raise VisitServersUnreachable("session_unverified")
        raise VisitLoginRequired()
    # Use only the snapshot just validated (and refreshed if needed) by the resolver: rereading from disk could pick up another account after a concurrent account switch
    snapshot = status.get("snapshot")
    if not isinstance(snapshot, Mapping) or not snapshot or not snapshot.get("local_user_id") or not snapshot.get("access_token"):
        raise VisitLoginRequired()
    base = social_base_url().strip().rstrip("/")
    snapshot_base = str(snapshot.get("base_url") or "").strip().rstrip("/")
    if snapshot_base and not card_drop._same_originish(snapshot_base, base):
        raise VisitLoginRequired()
    client_id = await asyncio.to_thread(card_drop._get_client_id)
    if not client_id:
        raise VisitServersUnreachable("client_not_registered")
    return _ServersSession(
        base_url=base,
        access_token=str(snapshot["access_token"]),
        client_id=client_id,
        account=str(snapshot["local_user_id"]),
    )


async def _send(
    method: str,
    url: str,
    *,
    op: str,
    headers: Mapping[str, str] | None = None,
    json_body: Any = None,
    content: bytes | None = None,
    params: Mapping[str, str] | None = None,
    timeout: float,
) -> httpx.Response:
    """One Servers request forwarding this module's late-bound HTTP client getter."""
    return await _svc._send(
        method,
        url,
        op=op,
        headers=headers,
        json_body=json_body,
        content=content,
        params=params,
        timeout=timeout,
        http_client_getter=lambda: get_external_http_client(),
    )


def _pubkeys_cache_valid(now: float) -> bool:
    return _svc._pubkeys_cache_valid(now, state=_THIS_MODULE)


async def _request_pubkeys() -> None:
    await _svc._request_pubkeys(
        state=_THIS_MODULE,
        send_fn=_send,
        social_base_url_fn=lambda: social_base_url(),
        parse_pubkeys_response_fn=lambda payload, *, fetched_at: parse_pubkeys_response(
            payload, fetched_at=fetched_at,
        ),
    )


async def _refresh_pubkeys() -> None:
    await _svc._refresh_pubkeys(
        state=_THIS_MODULE,
        request_pubkeys_fn=lambda: _request_pubkeys(),
    )


async def _refresh_pubkeys_after(previous: asyncio.Task) -> None:
    await _svc._refresh_pubkeys_after(
        previous,
        state=_THIS_MODULE,
        refresh_pubkeys_fn=lambda: _refresh_pubkeys(),
    )


def _kick_pubkeys_refresh(*, after_now: bool = False) -> asyncio.Task:
    """Start a pubkey refresh in the background (or join the one in flight) without awaiting it."""
    return _svc._kick_pubkeys_refresh(
        after_now=after_now,
        state=_THIS_MODULE,
        refresh_pubkeys_fn=lambda: _refresh_pubkeys(),
    )


async def fetch_pubkeys(*, force_refresh: bool = False) -> PubkeySet:
    """Return the verification keys: built-in table + last fetch + dev key, minus ``revoked``."""
    return await _svc.fetch_pubkeys(
        force_refresh=force_refresh,
        state=_THIS_MODULE,
        kick_pubkeys_refresh_fn=lambda *, after_now=False: _kick_pubkeys_refresh(after_now=after_now),
        pubkey_set_from_runtime_fn=lambda *, now, fetched: PubkeySet.from_runtime(now=now, fetched=fetched),
    )


async def fetch_visit_credentials(
    *,
    role: str,
    visit_id: str,
    char_tag: str,
    tier: str = VISIT_VIDEO_TIER_DEFAULT,
    display_name: str | None = None,
    invite_code: str | None = None,
    target_user_id: str | None = None,
    direct: bool = False,
    expect_account: str | None = None,
) -> VisitCredentials:
    """``POST {social_base}/api/visit/credentials`` and validate the reply (§4.7)."""
    return await _svc.fetch_visit_credentials(
        role=role,
        visit_id=visit_id,
        char_tag=char_tag,
        tier=tier,
        display_name=display_name,
        invite_code=invite_code,
        target_user_id=target_user_id,
        direct=direct,
        expect_account=expect_account,
        servers_session_fn=lambda: _servers_session(),
        send_fn=_send,
        kick_pubkeys_refresh_fn=lambda *, after_now=False: _kick_pubkeys_refresh(after_now=after_now),
    )


class VisitGrant(_svc.VisitGrant):
    """Facade-bound :class:`services.visit.credentials.VisitGrant` using late-bound :func:`fetch_visit_credentials`."""

    def __init__(
        self,
        credentials: VisitCredentials,
        *,
        display_name: str | None = None,
        invite_code: str | None = None,
        target_user_id: str | None = None,
        direct: bool = False,
        refresh_margin_s: float = VISIT_VENDOR_REFRESH_MARGIN_S,
        fetch: Callable[..., Awaitable[VisitCredentials]] | None = None,
    ) -> None:
        super().__init__(
            credentials,
            display_name=display_name,
            invite_code=invite_code,
            target_user_id=target_user_id,
            direct=direct,
            refresh_margin_s=refresh_margin_s,
            fetch=fetch or (lambda **kw: fetch_visit_credentials(**kw)),
        )


async def cancel_visit_room(
    visit_id: str,
    *,
    invite_expires_at: float | None = None,
    account: str | None = None,
) -> bool:
    """``POST /api/visit/rooms/{visit_id}/cancel`` until done or the invite expires."""
    return await _svc.cancel_visit_room(
        visit_id,
        invite_expires_at=invite_expires_at,
        account=account,
        servers_session_fn=lambda: _servers_session(),
        send_fn=_send,
        sleep_fn=lambda delay: _sleep(delay),
    )


async def cancel_pending_host_invites(
    *, active_visit_ids: Iterable[str] | None = None,
) -> int:
    """Invalidate unused invitations owned by this desktop's previous run."""
    return await _svc.cancel_pending_host_invites(
        active_visit_ids=active_visit_ids,
        servers_session_fn=lambda: _servers_session(),
        send_fn=_send,
    )


async def fetch_invite_preview(
    invite_code: str,
    *,
    generic_label: str,
    protected_names: Iterable[str] = (),
) -> InvitePreview:
    """``GET {social_base}/api/visit/invites/{code}/preview`` (read-only, §4.7)."""
    return await _svc.fetch_invite_preview(
        invite_code,
        generic_label=generic_label,
        protected_names=protected_names,
        servers_session_fn=lambda: _servers_session(),
        send_fn=_send,
    )


async def fetch_direct_visit_preview(
    visit_id: str,
    *,
    generic_label: str,
    protected_names: Iterable[str] = (),
) -> InvitePreview:
    """Preview a targeted mutual-friend invitation by visit id."""
    return await _svc.fetch_direct_visit_preview(
        visit_id,
        generic_label=generic_label,
        protected_names=protected_names,
        servers_session_fn=lambda: _servers_session(),
        send_fn=_send,
    )


# Push host-layer capabilities down into ``services.visit.host`` via late-binding lambdas.
_host.install_visit_identity(
    peek_ticket_claims=lambda ticket: peek_ticket_claims(ticket),
    malformed_ticket_error=MalformedTicket,
    ticket_ttl_s=lambda role: ticket_ttl_s(role),
    parse_pubkeys_response=lambda payload, *, fetched_at: parse_pubkeys_response(
        payload, fetched_at=fetched_at,
    ),
    pubkey_set_from_runtime=lambda *, now, fetched: PubkeySet.from_runtime(now=now, fetched=fetched),
)
_host.install_visit_sanitize(
    sanitize_display_name=lambda raw_name, *, protected_names: sanitize_display_name(
        raw_name, protected_names=protected_names,
    ),
)
_host.install_visit_servers_session(
    servers_session=lambda: _servers_session(),
)
_host.install_visit_credentials_time(
    time_module_getter=lambda: time,
)
