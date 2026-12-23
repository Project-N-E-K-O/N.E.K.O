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

"""N.E.K.O. Servers client for neko visits (design §5 PR-07, contract §4.7).

Framework-free domain service sunk out of ``main_routers/visit_router/credentials.py``.
Host-layer capabilities (community OAuth session resolution, ticket identity
verification primitives, and display-name sanitization) are resolved via
:mod:`services.visit.host` or explicit callable overrides so this module never
imports ``main_routers`` or ``main_logic``.

Six calls, all through ``get_external_http_client()`` with redirects off:

* :func:`fetch_visit_credentials` -- ``POST /api/visit/credentials`` (bearer):
  room binding / invite code / transport / vendor grant / identity ticket.
* :func:`cancel_visit_room` -- ``POST /api/visit/rooms/{visit_id}/cancel``
  (bearer): the host gives up before the peer ``hello`` verified.
* :func:`fetch_pubkeys` -- ``GET /api/visit/pubkeys`` (public): ticket keys
  plus the revocation list, cached ``VISIT_PUBKEYS_CACHE_S``.
* :func:`fetch_invite_preview` / :func:`fetch_direct_visit_preview` --
  read-only invitation previews.
* :func:`cancel_pending_host_invites` --
  ``POST /api/visit/rooms/pending/cancel`` (bearer): invalidate this device's
  unused invitations when a new local app run starts.
* :class:`VisitGrant` -- renews the 10 min vendor grant while keeping the
  identity ticket (``credentials{refresh:true}``, §3.2.1 / §4.3).

Clocks: every expiry here (``expires_at``, ``vendor_expires_at``,
``invite_expires_at``) is Unix wall time, and the expiry helpers read
``time.time()`` themselves (optional keyword ``wall_now`` only for tests).
"""

from __future__ import annotations

import asyncio
import ipaddress
import itertools
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Awaitable, Callable, Iterable, Mapping, Optional
from urllib.parse import urlsplit

import httpx2 as httpx

import config.visit_settings as visit_settings
from config.application import APP_VERSION
from config.visit_settings import (
    VISIT_BANNED_CACHE_S,
    VISIT_INVITE_CODE_TTL_S,
    VISIT_PUBKEYS_CACHE_S,
    VISIT_TICKET_AUD,
    VISIT_TICKET_CLOCK_TOLERANCE_S,
    VISIT_TICKET_ISS,
    VISIT_TICKET_VERSION,
    VISIT_TIERS,
    VISIT_VENDOR_GRANT_TTL_S,
    VISIT_VENDOR_REFRESH_MARGIN_S,
    VISIT_VIDEO_TIER_DEFAULT,
)
from utils.config_manager.reserved_schema import is_valid_character_uid
from utils.http.external_client import get_external_http_client
from utils.logger_config import get_module_logger
from utils.social_base import social_base_url
from utils.visit_wire import require_visit_id

from . import host as _host

logger = get_module_logger(__name__, "Main")
_STDLIB_TIME = time


def _clock() -> Any:
    """Resolve the active ``time`` module, honoring patches on either this module or the facade."""
    if time is not _STDLIB_TIME:
        return time
    return _host.credentials_time()

_INVITE_PATH_MARK = "/invites/"
_INVITE_PATH_RE = re.compile(r"(/invites/)[^/?#\s\"']+")


def redact_invite_paths(text: str) -> str:
    """``.../invites/<code>[/...]`` -> ``.../invites/***[/...]`` (anything else unchanged).

    Any path segment after ``/invites/`` is rewritten, not only the preview
    route: a probe or a mistyped path still carries a redeemable code.
    """
    if _INVITE_PATH_MARK not in text:
        return text
    return _INVITE_PATH_RE.sub(r"\1***", text)


class InviteCodeLogRedactor(logging.Filter):
    """Rewrite invite codes out of log records (§4.6 invite preview: the code stays redeemable 10 min).

    One filter for both hops: the inbound uvicorn access log (``args[2]`` is
    the request path) and the outbound httpx request log (the URL is an
    ``httpx.URL`` argument). Only the arguments are rewritten, never their
    number: uvicorn's access formatter unpacks ``args`` positionally.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = redact_invite_paths(record.msg)
            args = record.args
            if isinstance(args, tuple):
                record.args = tuple(self._redact_arg(a) for a in args)
            elif isinstance(args, Mapping):
                record.args = {k: self._redact_arg(v) for k, v in args.items()}
        except Exception:  # noqa: BLE001 - a failed rewrite must not lose this log line
            pass
        return True

    @staticmethod
    def _redact_arg(value: Any) -> Any:
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        text = value if isinstance(value, str) else str(value)
        if _INVITE_PATH_MARK not in text:
            return value
        return redact_invite_paths(text)


INVITE_LOGGERS = ("httpx2", "httpx", "uvicorn.access")
"""Loggers that can see an invite preview path (outbound client, inbound access log)."""


def install_invite_log_redactor() -> None:
    """Attach :class:`InviteCodeLogRedactor` to every logger of :data:`INVITE_LOGGERS` (idempotent).

    Installed on the loggers themselves, so it holds in every process layout
    (the main-server entry point's own filters do not run in merged mode).
    """
    for name in INVITE_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, InviteCodeLogRedactor) for f in target.filters):
            target.addFilter(InviteCodeLogRedactor())


install_invite_log_redactor()

ROLES = ("host", "guest")
TRANSPORTS = ("trtc", "livekit")

INVITE_CODE_RE = re.compile(r"^[A-Z2-7]{10}$")
"""Invite code format: 10 base32 characters (50 bit)."""

_VISIT_UID_RE = re.compile(r"^[0-9a-f]{24}$")
_VID_RE = re.compile(r"^[hg]_[0-9a-f]{24}$")
_TRTC_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SERVERS_CODE_RE = re.compile(r"^[a-z0-9_]{1,40}$")

_CREDENTIALS_TIMEOUT_S = 10.0
_PREVIEW_TIMEOUT_S = 8.0
_CANCEL_TIMEOUT_S = 8.0
_PUBKEYS_TIMEOUT_S = 5.0
# Minimum retry interval after a non-forced refresh fails: if it cannot be fetched, do not call Servers on every validation.
_PUBKEYS_RETRY_MIN_S = 30.0
_CANCEL_BACKOFF_S = (1, 2, 4, 8)
_JS_MAX_SAFE_INT = 2 ** 53 - 1
_RETRY_AFTER_MAX_S = 7 * 86400
_HELLO_TICKET_MAX_BYTES = 2048  # = utils.visit_wire hello.ticket limit (_TICKET_MAX_BYTES)
_REGION_WAIT_S = 1.5
_DISPLAY_NAME_MAX_CHARS = 64
# Vendor credential field limit: leave room for real values (UserSig / privateMapKey are hundreds of bytes; LiveKit JWT about 1 KB),
# while ensuring validated credentials always fit within the 8 KB downstream credentials payload
_TRTC_SIG_MAX_CHARS = 2048
_LIVEKIT_TOKEN_MAX_CHARS = 4096
_ROOM_ID_MAX_CHARS = 64
_ENTITLEMENT_MAX_KEYS = 16

# Test injection point: backoff wait.
_sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep


# -- Errors -----------------------------------------------------------------


class VisitServersError(Exception):
    """Base class of every Servers-call failure.

    ``code`` is the local error code surfaced to the frontend, ``http_status``
    the local HTTP status the routers answer with, ``reason`` the Servers
    ``code`` (or a local diagnostic token) that the toast copy is picked by.
    Messages never contain tokens, tickets or invite codes.
    """

    code = "servers_unreachable"
    http_status = 503

    def __init__(
        self,
        reason: str | None = None,
        *,
        retry_after_s: int | None = None,
        servers_status: int | None = None,
    ) -> None:
        self.reason = reason
        self.retry_after_s = retry_after_s
        self.servers_status = servers_status
        super().__init__(f"{self.code}: {reason}" if reason else self.code)

    def to_local_error(self) -> tuple[int, dict[str, Any]]:
        """Return ``(http_status, body)`` of the local endpoint answering with this error."""
        body: dict[str, Any] = {"code": self.code}
        if self.reason:
            body["details"] = {"reason": self.reason}
        if self.retry_after_s is not None:
            body["retry_after_s"] = self.retry_after_s
        return self.http_status, body


class VisitServersUnreachable(VisitServersError):
    """Network error, 5xx, an uncontracted reply or a malformed response."""


class VisitLivekitHostRejected(VisitServersUnreachable):
    """The LiveKit URL host is not in ``VISIT_LIVEKIT_HOSTS``."""


class VisitLoginRequired(VisitServersError):
    """No usable community OAuth session (or Servers answered 401)."""

    code = "VISIT_LOGIN_REQUIRED"
    http_status = 409


class VisitInviteInvalid(VisitServersError):
    """Invite cannot be redeemed; ``reason`` is the Servers code.

    Covers ``invite_invalid / invite_expired / room_full / self_invite``
    (403), ``role_taken`` (409) and ``invite_expiring`` (410).
    """

    code = "VISIT_INVITE_INVALID"
    http_status = 409


class VisitAccountChanged(VisitServersError):
    """The signed-in community account is not the one the request was admitted for (no request was sent)."""

    code = "VISIT_E_BUSY"
    http_status = 409


class VisitInviteFormat(VisitServersError):
    """The invite code does not match ``^[A-Z2-7]{10}$`` (rejected before any network)."""

    code = "invite_code_format"
    http_status = 400


class VisitRoomEnded(VisitServersError):
    """``410 room_ended``: Servers already force-ended the room (renewal / reconnect).

    Not an invite problem: the runtime finalizes with ``finalize_reason``,
    the same exit as a vendor ``room_disband``.
    """

    code = "room_ended"
    http_status = 410
    finalize_reason = "kicked"


class VisitBanned(VisitServersError):
    """``403 banned`` (cached for ``VISIT_BANNED_CACHE_S``)."""

    code = "VISIT_BANNED"
    http_status = 403


class VisitTierNotEntitled(VisitServersError):
    """``403 tier_not_entitled``."""

    code = "tier_not_entitled"
    http_status = 403


class VisitCrossRegionUnsupported(VisitServersError):
    """``403 cross_region_unsupported`` (fail closed, D.2)."""

    code = "cross_region_unsupported"
    http_status = 403


class VisitQuotaExceeded(VisitServersError):
    """``429 quota_exceeded`` with ``retry_after_s``."""

    code = "VISIT_QUOTA_EXCEEDED"
    http_status = 429


class VisitConcurrencyLimit(VisitServersError):
    """``429 concurrency_limit``: too many active visits or invitations."""

    code = "VISIT_CONCURRENCY_LIMIT"
    http_status = 429


class VisitInviteNotFound(VisitServersError):
    """Preview ``404 invite_invalid``."""

    code = "invite_invalid"
    http_status = 404


class VisitInviteExpired(VisitServersError):
    """Preview ``410 invite_expired``."""

    code = "invite_expired"
    http_status = 410


class VisitRateLimited(VisitServersError):
    """Preview ``429 rate_limited`` (30 per minute per account) with ``retry_after_s``."""

    code = "rate_limited"
    http_status = 429


ErrorFactory = Callable[..., VisitServersError]

CREDENTIALS_ERROR_CONTRACT: Mapping[tuple[int, str], ErrorFactory] = {
    (401, "unauthenticated"): VisitLoginRequired,
    (403, "banned"): VisitBanned,
    (403, "tier_not_entitled"): VisitTierNotEntitled,
    (403, "cross_region_unsupported"): VisitCrossRegionUnsupported,
    (403, "invite_invalid"): VisitInviteInvalid,
    (403, "invite_expired"): VisitInviteInvalid,
    (403, "room_full"): VisitInviteInvalid,
    (403, "self_invite"): VisitInviteInvalid,
    (409, "role_taken"): VisitInviteInvalid,
    (410, "invite_expiring"): VisitInviteInvalid,
    (410, "room_ended"): VisitRoomEnded,
    (429, "quota_exceeded"): VisitQuotaExceeded,
    (429, "concurrency_limit"): VisitConcurrencyLimit,
}
"""Every non-2xx, non-5xx ``(status, code)`` of ``POST /api/visit/credentials`` (§4.7)."""

PREVIEW_ERROR_CONTRACT: Mapping[tuple[int, str], ErrorFactory] = {
    (401, "unauthenticated"): VisitLoginRequired,
    (404, "invite_invalid"): VisitInviteNotFound,
    (410, "invite_expired"): VisitInviteExpired,
    (403, "banned"): VisitBanned,
    (429, "rate_limited"): VisitRateLimited,
    (429, "quota_exceeded"): VisitQuotaExceeded,
    (429, "concurrency_limit"): VisitConcurrencyLimit,
}
"""Every non-2xx, non-5xx ``(status, code)`` of ``GET /api/visit/invites/{code}/preview`` (§4.7)."""

STARTUP_CANCEL_ERROR_CONTRACT: Mapping[tuple[int, str], ErrorFactory] = {
    (401, "unauthenticated"): VisitLoginRequired,
    (403, "banned"): VisitBanned,
}
"""Errors of the authenticated startup invitation reset."""

CANCEL_DONE_REPLIES: frozenset[tuple[int, str]] = frozenset({
    (409, "guest_joined"),
    (403, "invite_invalid"),
})
"""Non-2xx cancel replies that still mean "nothing left to cancel"."""


# Quarantined cache (§4.6 rooms / join: return local 403 within 60s of the previous Servers 403 banned response).
# Track separately by community account (local_user_id): switching to an unbanned account on the same machine within 60s is unaffected.
# Mutated in-place so router facades re-exporting this container observe identical state.
_banned_until: dict[str, float] = {}


def _note_banned(account: str) -> None:
    now = _clock().monotonic()
    for key in [k for k, until in _banned_until.items() if until <= now]:
        del _banned_until[key]
    _banned_until[account] = now + VISIT_BANNED_CACHE_S


def banned_recently(account: str) -> bool:
    """True within ``VISIT_BANNED_CACHE_S`` of the last Servers ``403 banned`` for this account.

    ``account`` is the community ``local_user_id`` of the current session.
    """
    return _clock().monotonic() < _banned_until.get(account, 0.0)


@dataclass
class PubkeysState:
    """Mutable pubkey-cache slot holder shared with the router facade."""

    _pubkeys_fetched: Any = None
    _pubkeys_failed_at: float | None = None
    _pubkeys_inflight: asyncio.Task | None = None
    _pubkeys_requested_by: asyncio.Task | None = None


_default_pubkeys_state = PubkeysState()


def _reset_for_tests(*, state: Any = None) -> None:
    """Clear module caches (unit tests only)."""
    _banned_until.clear()
    for target in (state, _default_pubkeys_state):
        if target is None:
            continue
        target._pubkeys_fetched = None
        target._pubkeys_failed_at = None
        target._pubkeys_inflight = None
        target._pubkeys_requested_by = None


def _body_json(resp: httpx.Response, **json_kwargs: Any) -> Any:
    try:
        return resp.json(**json_kwargs)
    except (ValueError, TypeError, RecursionError):  # Deeply nested JSON is also treated as a malformed response
        return None


def _json_int_or_inf(text: str) -> int | float:
    try:
        return int(text)
    except ValueError:  # If an integer exceeds the bit limit (4300 digits by default), treat it as infinity and let field validation handle it; do not invalidate the entire response
        return -math.inf if text.startswith("-") else math.inf


def _body_code(body: Any) -> str | None:
    code = body.get("code") if isinstance(body, Mapping) else None
    return code if isinstance(code, str) else None


def _retry_after(body: Any, resp: httpx.Response) -> int | None:
    raw = body.get("retry_after_s") if isinstance(body, Mapping) else None
    if type(raw) is int and 0 <= raw <= _RETRY_AFTER_MAX_S:
        return raw
    header = resp.headers.get("retry-after", "")
    # Accept only ASCII digits and impose a length cap: isdigit() also accepts Unicode digits such as "²" and "١" (which int() may reject),
    # while a very long digit string hits Python 3.11's integer digit limit; treat invalid values as absent
    if header.isascii() and header.isdigit() and len(header) <= 9:
        return min(int(header), _RETRY_AFTER_MAX_S)
    return None


def _diag_code(code: str | None) -> str:
    # For codes outside the contract, record only a short shape-safe string to prevent arbitrary echoed peer text from entering logs
    if code is None:
        return "-"
    return code if _SERVERS_CODE_RE.fullmatch(code) else "<unprintable>"


def _map_error(
    resp: httpx.Response, table: Mapping[tuple[int, str], ErrorFactory], *, op: str, account: str,
) -> VisitServersError:
    status = resp.status_code
    if status >= 500:
        return VisitServersUnreachable("servers_5xx", servers_status=status)
    body = _body_json(resp)
    code = _body_code(body)
    factory = table.get((status, code)) if code is not None else None
    if factory is None and status == 401:
        factory = VisitLoginRequired
    if factory is None:
        logger.warning(
            "visit servers %s: uncontracted reply status=%s code=%s", op, status, _diag_code(code),
        )
        return VisitServersUnreachable("uncontracted_reply", servers_status=status)
    err = factory(code, retry_after_s=_retry_after(body, resp), servers_status=status)
    if isinstance(err, VisitBanned):
        _note_banned(account)
    return err


# -- Session and outbound requests ------------------------------------------


@dataclass(frozen=True)
class _ServersSession:
    base_url: str
    access_token: str = field(repr=False)
    client_id: str
    account: str
    """Community ``local_user_id`` of the session (keys the banned cache)."""

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}", "X-Client-Id": self.client_id}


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
    http_client_getter: Callable[[], httpx.AsyncClient] | None = None,
) -> httpx.Response:
    """One Servers request; ``content`` sends pre-encoded JSON bytes (sized by the caller)."""
    client = (http_client_getter or get_external_http_client)()
    request_headers = dict(headers or {})
    if content is not None:
        request_headers["Content-Type"] = "application/json"
    try:
        return await client.request(
            method,
            url,
            headers=request_headers,
            json=json_body,
            content=content,
            params=dict(params) if params else None,
            timeout=timeout,
            # Send the bearer token only to Servers itself; never forward it across redirects
            follow_redirects=False,
        )
    except (httpx.HTTPError, OSError) as exc:
        logger.warning("visit servers %s: request failed: %s", op, type(exc).__name__)
        raise VisitServersUnreachable("network") from None


async def _region_hint() -> str:
    """``'cn' | 'global' | 'unknown'`` from the cached GeoIP verdict only.

    Reads ``ConfigManager._region_cache``; when it is still None waits at
    most 1.5 s for an in-flight probe (``aensure_region_resolved``). Never
    calls ``_check_non_mainland()`` (that would start a blocking probe).
    """
    from utils.config_manager import ConfigManager, get_config_manager

    cached = ConfigManager._region_cache
    if cached is None:
        try:
            await get_config_manager().aensure_region_resolved(timeout=_REGION_WAIT_S)
        except Exception as exc:  # noqa: BLE001 - area is only a hint; use unknown if unavailable
            logger.debug("visit servers: region wait failed: %s", type(exc).__name__)
        cached = ConfigManager._region_cache
    if cached is None:
        return "unknown"
    return "global" if cached else "cn"


def _app_version() -> str:
    """``major.minor`` of the running build (§4.7 ``app_version``)."""
    parts = str(APP_VERSION).split(".")
    return ".".join(parts[:2]) if len(parts) >= 2 else str(APP_VERSION)


def allowed_livekit_hosts() -> frozenset[str]:
    """Exact LiveKit host names accepted: ``VISIT_LIVEKIT_HOSTS`` plus the dev loopback host."""
    hosts = {h.lower() for h in visit_settings.VISIT_LIVEKIT_HOSTS}
    dev = _dev_livekit_host()
    if dev:
        hosts.add(dev)
    return frozenset(hosts)


def _dev_livekit_host() -> str | None:
    raw = visit_settings.NEKO_VISIT_DEV_LIVEKIT_URL
    if not raw:
        return None
    try:
        host = urlsplit(raw).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _is_loopback_name(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _require_invite_code(invite_code: Any) -> str:
    if not isinstance(invite_code, str) or INVITE_CODE_RE.fullmatch(invite_code) is None:
        raise VisitInviteFormat("invite_code_format")
    return invite_code


# -- Credentials ------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class VisitCredentials:
    """One successful ``POST /api/visit/credentials`` (validated).

    ``expires_at`` is the identity ticket expiry (guest ``iat+2400``, host
    ``iat+3000``); ``vendor_expires_at`` the vendor grant expiry
    (``iat+600``). ``vendor`` holds only the selected transport:
    ``{'trtc': {...}}`` or ``{'livekit': {...}}``. ``visit_uid`` / ``vid``
    are this side's own ids (``visit_uid`` derives ``pair_id`` and isolates
    memory). ``peer_vid`` exists for the guest only; ``invite_code`` /
    ``invite_expires_at`` (Servers time, forwarded as is in
    ``visit_state_change{invite_ready}``) for the host only -- a re-issue
    may omit them once the invite was redeemed, so a first host issue
    without them is the caller's error to raise. Secrets are kept out of
    ``repr``.
    """

    role: str
    visit_id: str
    char_tag: str
    transport: str
    tier: str
    expires_at: float
    vendor_expires_at: float
    vendor: Mapping[str, Mapping[str, Any]] = field(repr=False)
    identity_ticket: str = field(repr=False)
    visit_uid: str
    vid: str
    peer_vid: Optional[str] = None
    invite_code: Optional[str] = field(default=None, repr=False)
    invite_expires_at: Optional[float] = None
    cross_region: bool = False
    audio: bool = False
    """Servers' ``publish.audio`` (OD-15 v4): only a literal ``true`` allows the neko voice tracks."""
    entitlement: Optional[Mapping[str, Any]] = None
    account: str = ""
    """Community ``local_user_id`` that fetched these credentials (owns the room side)."""

    def vendor_remaining_s(self, *, wall_now: float | None = None) -> float:
        """Seconds left on the vendor grant (negative once expired); Unix wall time."""
        return self.vendor_expires_at - (_clock().time() if wall_now is None else wall_now)

    def ticket_expired(self, *, wall_now: float | None = None) -> bool:
        """True once the identity ticket ``expires_at`` passed (no new first ``credentials``); wall time."""
        return (_clock().time() if wall_now is None else wall_now) > self.expires_at

    def with_renewed_vendor(self, renewed: "VisitCredentials") -> "VisitCredentials":
        """Take the vendor grant and the voice gate of ``renewed``; keep the identity ticket and invite fields.

        The ticket is replayed as is on reconnects (same ``jti``), so a
        renewal only swaps what the iframe needs to re-enter the room. The
        voice gate travels with the grant so Servers can turn voice off mid
        visit; the runtime latches it (only on -> off takes effect).
        """
        return replace(self, vendor=renewed.vendor, vendor_expires_at=renewed.vendor_expires_at, audio=renewed.audio)


class _BadResponse(ValueError):
    pass


def _need(ok: bool, what: str) -> None:
    if not ok:
        raise _BadResponse(what)


def _finite(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:  # Very large JSON integers cannot be converted to float
        return False


def _short_str(value: Any, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit


def _token_str(value: Any, limit: int) -> bool:
    """Vendor secrets are ASCII: then the char limit is the byte limit of the 8 KB downlink."""
    return _short_str(value, limit) and value.isascii()


def _grant_ttl_ok(value: Any) -> bool:
    return type(value) is int and 0 < value <= VISIT_VENDOR_GRANT_TTL_S


def _parse_trtc(raw: Any, *, vid: str, visit_id: str) -> dict[str, Any]:
    _need(isinstance(raw, Mapping), "vendor.trtc")
    sdk_app_id = raw.get("sdk_app_id")
    # Sent to the iframe via JSON: integers beyond JavaScript's safe range are changed by JSON.parse
    _need(type(sdk_app_id) is int and 0 < sdk_app_id <= _JS_MAX_SAFE_INT, "vendor.trtc.sdk_app_id")
    user_id = raw.get("user_id")
    _need(isinstance(user_id, str) and _TRTC_USER_ID_RE.fullmatch(user_id) is not None, "vendor.trtc.user_id")
    _need(user_id == vid, "vendor.trtc.user_id")
    _need(_token_str(raw.get("user_sig"), _TRTC_SIG_MAX_CHARS), "vendor.trtc.user_sig")
    _need(_token_str(raw.get("private_map_key"), _TRTC_SIG_MAX_CHARS), "vendor.trtc.private_map_key")
    room = raw.get("str_room_id")
    _need(_short_str(room, _ROOM_ID_MAX_CHARS) and room == visit_id, "vendor.trtc.str_room_id")
    _need(_grant_ttl_ok(raw.get("expire")), "vendor.trtc.expire")
    return {
        "sdk_app_id": sdk_app_id,
        "user_id": user_id,
        "user_sig": raw["user_sig"],
        "private_map_key": raw["private_map_key"],
        "str_room_id": room,
        "expire": raw["expire"],
    }


def _parse_livekit(raw: Any) -> dict[str, Any]:
    _need(isinstance(raw, Mapping), "vendor.livekit")
    url = raw.get("url")
    # Accept ASCII URLs only (internationalized domain names must use punycode): strings containing lone surrogates, etc. would fail encoding when sent downstream
    _need(_short_str(url, 512) and url.isascii(), "vendor.livekit.url")
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        _ = parsed.port  # Invalid port (wss://host:bad) raises ValueError here
    except ValueError:
        raise _BadResponse("vendor.livekit.url") from None
    allowed = allowed_livekit_hosts()
    if not host or host not in allowed:
        raise VisitLivekitHostRejected("livekit_host_not_allowed")
    # Plain ws:// is allowed only for development loopback: configured development host must be a loopback literal (localhost / 127.0.0.0/8 / ::1)
    secure_ok = parsed.scheme == "wss" or (
        parsed.scheme == "ws" and host == _dev_livekit_host() and _is_loopback_name(host)
    )
    if not secure_ok or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise VisitLivekitHostRejected("livekit_host_not_allowed")
    _need(_token_str(raw.get("token"), _LIVEKIT_TOKEN_MAX_CHARS), "vendor.livekit.token")
    _need(_grant_ttl_ok(raw.get("ttl_s")), "vendor.livekit.ttl_s")
    return {"url": url, "token": raw["token"], "ttl_s": raw["ttl_s"]}


def _parse_credentials(
    payload: Any,
    *,
    role: str,
    visit_id: str,
    char_tag: str,
    now: float,
    account: str = "",
    tier: str = VISIT_VIDEO_TIER_DEFAULT,
    direct: bool = False,
    peek_ticket_claims_fn: Callable[[str], Any] | None = None,
    malformed_ticket_exc: type[BaseException] | None = None,
    ticket_ttl_s_fn: Callable[[str], int] | None = None,
) -> VisitCredentials:
    _need(isinstance(payload, Mapping), "body")
    transport = payload.get("transport")
    _need(transport in TRANSPORTS, "transport")
    visit_uid = payload.get("visit_uid")
    _need(isinstance(visit_uid, str) and _VISIT_UID_RE.fullmatch(visit_uid) is not None, "visit_uid")
    vid = payload.get("vid")
    _need(isinstance(vid, str) and _VID_RE.fullmatch(vid) is not None and vid[0] == role[0], "vid")

    expires_at = payload.get("expires_at")
    vendor_expires_at = payload.get("vendor_expires_at")
    _need(_finite(expires_at), "expires_at")
    _need(_finite(vendor_expires_at), "vendor_expires_at")
    # Expired credentials (including clock tolerance) cannot join a room: treat as a malformed response, not success
    _need(expires_at + VISIT_TICKET_CLOCK_TOLERANCE_S > now, "expires_at")
    _need(vendor_expires_at + VISIT_TICKET_CLOCK_TOLERANCE_S > now, "vendor_expires_at")
    # Vendor credentials last only 10 min: reject anything longer (this caps short-credential renewal and exposure after forced termination)
    _need(
        vendor_expires_at - now <= VISIT_VENDOR_GRANT_TTL_S + VISIT_TICKET_CLOCK_TOLERANCE_S,
        "vendor_expires_at",
    )

    vendor_raw = payload.get("vendor")
    _need(isinstance(vendor_raw, Mapping), "vendor")
    if transport == "trtc":
        vendor = {"trtc": _parse_trtc(vendor_raw.get("trtc"), vid=vid, visit_id=visit_id)}
    else:
        vendor = {"livekit": _parse_livekit(vendor_raw.get("livekit"))}
    # Relative duration must agree with absolute expiry: the expiry time cannot be later than "now + authorized duration"
    grant_ttl = vendor[transport]["expire" if transport == "trtc" else "ttl_s"]
    _need(vendor_expires_at - now <= grant_ttl + VISIT_TICKET_CLOCK_TOLERANCE_S, "vendor_expires_at")
    # Schedule renewal using the local clock: if the local clock trails Servers, absolute expiry is overestimated; use the earlier of "now + authorized duration" and the expiry time
    local_vendor_expiry = min(float(vendor_expires_at), now + grant_ttl)

    ticket = payload.get("identity_ticket")
    # Same limit as the hello wire protocol: a ticket that can be acquired but not sent in hello is a malformed response
    # Ticket consists of two base64url segments: require ASCII first (lone surrogates fail during encoding), then enforce byte length
    _need(isinstance(ticket, str) and ticket.isascii() and len(ticket) <= _HELLO_TICKET_MAX_BYTES, "identity_ticket")
    peek_fn = peek_ticket_claims_fn or _host.peek_ticket_claims
    malformed_exc = malformed_ticket_exc or _host.malformed_ticket_error()
    ttl_fn = ticket_ttl_s_fn or _host.ticket_ttl_s
    try:
        claims = peek_fn(ticket)
    except malformed_exc:
        raise _BadResponse("identity_ticket") from None
    # Used in floating-point calculations below: reject timestamps beyond JavaScript's safe integer range first to prevent OverflowError escaping
    _need(0 <= claims.iat <= _JS_MAX_SAFE_INT and 0 <= claims.exp <= _JS_MAX_SAFE_INT, "identity_ticket.time")
    _need(claims.v == VISIT_TICKET_VERSION, "identity_ticket.v")
    _need(claims.iss == VISIT_TICKET_ISS, "identity_ticket.iss")
    _need(claims.aud == VISIT_TICKET_AUD, "identity_ticket.aud")
    # Issuance time cannot be in the future (including clock tolerance); the expires_at check below handles expiration
    _need(claims.iat - VISIT_TICKET_CLOCK_TOLERANCE_S <= now, "identity_ticket.iat")
    _need(claims.role == role, "identity_ticket.role")
    _need(claims.visit_id == visit_id, "identity_ticket.visit_id")
    _need(claims.vid == vid, "identity_ticket.vid")
    _need(claims.sub == visit_uid, "identity_ticket.sub")
    _need(claims.transport == transport, "identity_ticket.transport")
    _need(claims.char_tag == char_tag, "identity_ticket.char_tag")
    # Identity tickets are side-specific: guest 40 min, host 50 min (10 waiting + 30 hard cap + 10 margin)
    _need(claims.exp - claims.iat == ttl_fn(role), "identity_ticket.lifetime")
    _need(abs(claims.exp - expires_at) <= 1, "expires_at")

    peer_vid = payload.get("peer_vid")
    invite_code = payload.get("invite_code")
    invite_expires_at = payload.get("invite_expires_at")
    if role == "guest":
        _need(isinstance(peer_vid, str) and _VID_RE.fullmatch(peer_vid) is not None and peer_vid[0] == "h",
              "peer_vid")
        invite_code = None
        invite_expires_at = None
    else:
        # For the host, accept the peer vid only from the hello verification result (media{peer_vid}); ignore any value from Servers
        _need(peer_vid is None or (isinstance(peer_vid, str) and _VID_RE.fullmatch(peer_vid) is not None),
              "peer_vid")
        peer_vid = None
        # On renewal / reconnect, an invitation may already have been redeemed and Servers may no longer return its code: validate it if present; absence is not a malformed response;
        # for the initial response, runtime handles a missing code (there is no invite_ready to send to the frontend)
        if invite_code is not None or invite_expires_at is not None:
            if direct:
                _need(invite_code is None, "invite_code")
            else:
                _need(isinstance(invite_code, str) and INVITE_CODE_RE.fullmatch(invite_code) is not None,
                      "invite_code")
            _need(_finite(invite_expires_at), "invite_expires_at")
            # Invitations last only 10 min: a later expiry time is a malformed response (retry cutoff is based on it)
            _need(invite_expires_at - now <= VISIT_INVITE_CODE_TTL_S + VISIT_TICKET_CLOCK_TOLERANCE_S,
                  "invite_expires_at")
            _need(invite_expires_at + VISIT_TICKET_CLOCK_TOLERANCE_S > now, "invite_expires_at")

    cross_region = payload.get("cross_region", False)
    _need(isinstance(cross_region, bool), "cross_region")
    # Voice gate (OD-15 v4): ``publish.audio``; older Servers omit it, and a non-mapping ``publish`` or anything but a
    # literal true keeps the visit silent (never a malformed response).
    publish = payload.get("publish")
    audio = isinstance(publish, Mapping) and publish.get("audio") is True
    entitlement = payload.get("entitlement")
    if entitlement is not None:
        _need(isinstance(entitlement, Mapping) and len(entitlement) <= _ENTITLEMENT_MAX_KEYS, "entitlement")
        entitlement = dict(entitlement)

    return VisitCredentials(
        role=role,
        visit_id=visit_id,
        char_tag=char_tag,
        transport=transport,
        tier=tier,
        expires_at=float(expires_at),
        vendor_expires_at=local_vendor_expiry,
        vendor=vendor,
        identity_ticket=ticket,
        visit_uid=visit_uid,
        vid=vid,
        peer_vid=peer_vid,
        invite_code=invite_code,
        invite_expires_at=float(invite_expires_at) if invite_expires_at is not None else None,
        cross_region=cross_region,
        audio=audio,
        entitlement=entitlement,
        account=account,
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
    servers_session_fn: Callable[[], Awaitable[_ServersSession]] | None = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
    kick_pubkeys_refresh_fn: Callable[..., asyncio.Task] | None = None,
) -> VisitCredentials:
    """``POST {social_base}/api/visit/credentials`` and validate the reply (§4.7).

    ``expect_account`` pins the request to one community account: the session
    snapshot this request is sent with (its bearer) must belong to it, else
    :class:`VisitAccountChanged` is raised before anything is sent (a logout /
    switch landed meanwhile; a guest must not redeem the invite as another account).

    ``char_tag`` is the character's stable ``character_uid`` (see
    :func:`resolve_char_tag`), never derived from the name. A manual guest must
    pass ``invite_code`` (format-checked before any network); a direct guest is
    authorized by its current account. A host must never redeem a code.
    After a successful issue, starts a background pubkey refresh (not awaited).
    Raises a :class:`VisitServersError` subclass on every failure.
    """
    if role not in ROLES:
        raise ValueError("role must be 'host' or 'guest'")
    require_visit_id(visit_id)
    if not is_valid_character_uid(char_tag):
        raise ValueError("char_tag must be the character's 32-hex character_uid")
    if not VISIT_TIERS.get(tier, {}).get("enabled"):
        raise ValueError("tier is not enabled")
    if target_user_id is not None:
        try:
            target_user_id = str(uuid.UUID(target_user_id))
        except (TypeError, ValueError, AttributeError):
            raise ValueError("target_user_id must be a UUID") from None
    if role == "guest" and not direct:
        invite_code = _require_invite_code(invite_code)
    elif invite_code is not None:
        raise ValueError("a host does not redeem an invite code")
    if role == "guest" and direct and target_user_id is not None:
        raise ValueError("a direct guest does not select its own target")
    if role == "host" and direct and target_user_id is None:
        raise ValueError("a direct host requires target_user_id")

    session_getter = servers_session_fn or _host.servers_session
    sender = send_fn or _send
    kick_refresh = kick_pubkeys_refresh_fn or _kick_pubkeys_refresh

    session = await session_getter()
    if expect_account is not None and session.account != expect_account:
        # This request uses this exact session snapshot: if it already belongs to another account, send not even one byte
        raise VisitAccountChanged("account_change")
    body: dict[str, Any] = {
        "role": role,
        "visit_id": visit_id,
        "char_tag": char_tag,
        "tier": tier,
        "region_hint": await _region_hint(),
        "app_version": _app_version(),
    }
    if display_name:
        body["display_name"] = str(display_name)[:_DISPLAY_NAME_MAX_CHARS]
    if invite_code is not None:
        body["invite_code"] = invite_code
    if target_user_id is not None:
        body["target_user_id"] = target_user_id
    if direct:
        body["direct"] = True

    resp = await sender(
        "POST",
        f"{session.base_url}/api/visit/credentials",
        op="credentials",
        headers=session.headers(),
        json_body=body,
        timeout=_CREDENTIALS_TIMEOUT_S,
    )
    if not 200 <= resp.status_code < 300:
        raise _map_error(resp, CREDENTIALS_ERROR_CONTRACT, op="credentials", account=session.account)
    try:
        creds = _parse_credentials(
            _body_json(resp), role=role, visit_id=visit_id, char_tag=char_tag, now=_clock().time(),
            account=session.account, tier=tier, direct=direct,
        )
    except _BadResponse as exc:
        logger.warning("visit servers credentials: malformed reply field=%s", exc)
        raise VisitServersUnreachable("invalid_response") from None
    # Refresh public keys and the revocation list after issuance (in the background, without waiting): if signing keys rotate, fetching keys before issuing
    # could return an old key table while the ticket is signed with a new kid; the old table would then be cached as fresh for 24 hours.
    # A refresh launched before issuance does not count either; schedule another fetch after it.
    kick_refresh(after_now=True)
    return creds


async def resolve_char_tag(
    character_name: str,
    *,
    config_manager_getter: Callable[[], Any] | None = None,
) -> str:
    """Return the stable ``character_uid`` of ``character_name`` (the ``char_tag`` of §4.7).

    A character still missing one gets it through the PR-01 backfill
    (``abackfill_character_uids``); the name itself is never used, so the
    tag survives renames. Raises ``LookupError`` when the character does
    not exist or no id could be issued.
    """
    from utils.config_manager.reserved_schema import get_character_uid

    if config_manager_getter is None:
        from utils.config_manager import get_config_manager

        config_manager_getter = get_config_manager

    cm = config_manager_getter()
    for attempt in range(2):
        data = await cm.aload_characters()
        catgirls = data.get("猫娘") if isinstance(data, Mapping) else None
        entry = catgirls.get(character_name) if isinstance(catgirls, Mapping) else None
        if not isinstance(entry, Mapping):
            raise LookupError("unknown character")
        uid = get_character_uid(dict(entry))
        if uid:
            return uid
        if attempt == 0:
            await cm.abackfill_character_uids()
    raise LookupError("character_uid unavailable")


class VisitGrant:
    """This side's current credentials plus vendor-grant renewal (§3.2.1 / §4.3).

    The vendor grant lives ``VISIT_VENDOR_GRANT_TTL_S`` (10 min); once less
    than ``refresh_margin_s`` remains (or before a page-reload re-entry)
    :meth:`renew` re-calls ``POST /api/visit/credentials`` (Servers re-issues
    idempotently for the same account / role / visit) and keeps the identity
    ticket. A renewal that answers ``410 room_ended`` raises
    :class:`VisitRoomEnded` (finalize ``'kicked'``).
    """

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
        self._current = credentials
        self._display_name = display_name
        self._invite_code = invite_code if credentials.role == "guest" else None
        self._target_user_id = target_user_id if credentials.role == "host" else None
        self._direct = bool(direct)
        self._margin = float(refresh_margin_s)
        self._fetch = fetch or fetch_visit_credentials
        self._renewing: asyncio.Task | None = None
        self._capped = False
        self._capped_retry_at: float | None = None

    @property
    def current(self) -> VisitCredentials:
        """The credentials in force (identity ticket of the first issue, latest vendor grant)."""
        return self._current

    def refresh_due(self, *, wall_now: float | None = None) -> bool:
        """True when the vendor grant has less than the margin left (or expired).

        Reads ``time.time()`` itself: the grant expiry is Unix time, never the
        transport's monotonic clock. While a renewal that came back with less
        than the margin left is still valid, False: Servers capped the grant
        at the room's hard deadline, and asking again would only return the
        same one. Once it expired, True again (a later room deadline gives a
        new grant, an ended room answers 410) -- at most once per margin while
        Servers keeps answering an already expired grant (clock skew). An
        expired grant does not drop a client already in the vendor room (it is
        checked when entering), and every re-entry renews first, so there is
        no need to retry before it expires.
        """
        remaining = self._current.vendor_remaining_s(wall_now=wall_now)
        if self._capped:
            if remaining > 0:
                return False
            now = _clock().time() if wall_now is None else wall_now
            if self._capped_retry_at is not None and now < self._capped_retry_at:
                return False
        return remaining < self._margin

    async def renew(self, *, wall_now: float | None = None) -> VisitCredentials:
        """Fetch a fresh vendor grant; concurrent callers share one Servers call."""
        task = self._renewing
        if task is None or task.done():
            task = asyncio.ensure_future(self._renew_once(wall_now=wall_now))
            self._renewing = task
        return await asyncio.shield(task)

    async def _renew_once(self, *, wall_now: float | None = None) -> VisitCredentials:
        cur = self._current
        fresh = await self._fetch(
            role=cur.role,
            visit_id=cur.visit_id,
            char_tag=cur.char_tag,
            tier=cur.tier,
            display_name=self._display_name,
            invite_code=self._invite_code,
            target_user_id=self._target_user_id,
            direct=self._direct,
        )
        # tier comes from the request (renewal passes cur.tier); the response has no comparable field, so do not compare it here
        if (fresh.vid, fresh.visit_uid, fresh.transport) != (cur.vid, cur.visit_uid, cur.transport):
            logger.warning("visit servers credentials: renewal changed the room binding")
            raise VisitServersUnreachable("renewal_mismatch")
        # If Servers caps authorization at the room's hard deadline and the remaining renewal time is still below the margin, stop renewing;
        # otherwise every poll would POST again and receive the same deadline
        remaining = fresh.vendor_remaining_s(wall_now=wall_now)
        self._capped = remaining < self._margin
        # If a capped response is already expired on arrival (local clock is fast / Servers passed the hard deadline without marking it ended), do not POST again on every poll
        now = _clock().time() if wall_now is None else wall_now
        self._capped_retry_at = now + self._margin if self._capped and remaining <= 0 else None
        self._current = cur.with_renewed_vendor(fresh)
        return self._current

    async def ensure_fresh(self, *, wall_now: float | None = None) -> bool:
        """Renew when due (wall clock); return True when a renewal happened."""
        if not self.refresh_due(wall_now=wall_now):
            return False
        await self.renew(wall_now=wall_now)
        return True


# -- Cancel invitation -----------------------------------------------------


async def cancel_visit_room(
    visit_id: str,
    *,
    invite_expires_at: float | None = None,
    account: str | None = None,
    servers_session_fn: Callable[[], Awaitable[_ServersSession]] | None = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
    sleep_fn: Callable[[float], Awaitable[Any]] | None = None,
) -> bool:
    """``POST /api/visit/rooms/{visit_id}/cancel`` until done or the invite expires.

    Every attempt must authenticate as the account that created the room
    (``account`` = ``VisitCredentials.account``; when omitted, the account
    of the first attempt is pinned). If the user switched accounts in
    between, the retries stop: another account cannot cancel the room and
    its ``403 invite_invalid`` would be misread as success.

    Called in the background by the host runtime when it ends a visit before
    the peer ``hello`` verified (phase ``pending / invite_ready / joining``).
    200, ``409 guest_joined`` and ``403 invite_invalid`` all count as done
    (Servers decides by the guest's ``joined_at``). Network errors and 5xx
    retry with 1 / 2 / 4 / 8 s back-off until ``invite_expires_at`` (Servers
    time; default now + ``VISIT_INVITE_CODE_TTL_S``). Returns True when done,
    False when it gave up (expired, logged out, uncontracted reply).
    """
    require_visit_id(visit_id)
    session_getter = servers_session_fn or _host.servers_session
    sender = send_fn or _send
    sleeper = sleep_fn or _sleep

    # Apply another cap to the deadline: regardless of input, retry at most until "now + invitation lifetime + tolerance"
    latest = _clock().time() + VISIT_INVITE_CODE_TTL_S + VISIT_TICKET_CLOCK_TOLERANCE_S
    # invite_expires_at uses Servers time: add tolerance in case the local clock is fast, or we may abandon while the invitation is still valid
    deadline = (
        min(float(invite_expires_at) + VISIT_TICKET_CLOCK_TOLERANCE_S, latest)
        if invite_expires_at is not None else latest
    )
    pinned = account or None
    delays = itertools.chain(_CANCEL_BACKOFF_S, itertools.repeat(_CANCEL_BACKOFF_S[-1]))
    while True:
        try:
            session = await session_getter()
            if pinned is None:
                pinned = session.account
            elif session.account != pinned:
                logger.warning("visit servers cancel: community account changed, invite left to expire")
                return False
            resp = await sender(
                "POST",
                f"{session.base_url}/api/visit/rooms/{visit_id}/cancel",
                op="cancel",
                headers=session.headers(),
                timeout=_CANCEL_TIMEOUT_S,
            )
        except VisitLoginRequired:
            logger.warning("visit servers cancel: no login, invite left to expire")
            return False
        except VisitServersUnreachable:
            resp = None
        if resp is not None:
            status = resp.status_code
            if 200 <= status < 300:
                return True
            code = _body_code(_body_json(resp))
            if (status, code) in CANCEL_DONE_REPLIES:
                return True
            if status < 500:
                logger.warning(
                    "visit servers cancel: uncontracted reply status=%s code=%s", status, _diag_code(code),
                )
                return False
        delay = next(delays)
        if _clock().time() + delay >= deadline:
            logger.warning("visit servers cancel: gave up at invite expiry")
            return False
        await sleeper(delay)


# -- Public keys ------------------------------------------------------------


def _pubkeys_cache_valid(now: float, *, state: Any = None) -> bool:
    holder = _default_pubkeys_state if state is None else state
    cached = holder._pubkeys_fetched
    if cached is None:
        return False
    return now < cached.fetched_at + min(cached.ttl_s, VISIT_PUBKEYS_CACHE_S)


async def _refresh_pubkeys(
    *,
    state: Any = None,
    request_pubkeys_fn: Callable[[], Awaitable[None]] | None = None,
) -> None:
    holder = _default_pubkeys_state if state is None else state
    holder._pubkeys_requested_by = asyncio.current_task()
    try:
        if request_pubkeys_fn is not None:
            await request_pubkeys_fn()
        else:
            await _request_pubkeys(state=holder)
    finally:
        # Do not retain this task after it finishes (including traceback / httpx objects from its exception)
        if holder._pubkeys_requested_by is asyncio.current_task():
            holder._pubkeys_requested_by = None


async def _request_pubkeys(
    *,
    state: Any = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
    social_base_url_fn: Callable[[], str] | None = None,
    parse_pubkeys_response_fn: Callable[..., Any] | None = None,
) -> None:
    holder = _default_pubkeys_state if state is None else state
    sender = send_fn or _send
    base_getter = social_base_url_fn or social_base_url
    parser = parse_pubkeys_response_fn or _host.parse_pubkeys_response
    base = base_getter().strip().rstrip("/")
    try:
        resp = await sender("GET", f"{base}/api/visit/pubkeys", op="pubkeys", timeout=_PUBKEYS_TIMEOUT_S)
    except VisitServersUnreachable:
        holder._pubkeys_failed_at = _clock().time()
        return
    if resp.status_code != 200:
        logger.warning("visit servers pubkeys: status=%s", resp.status_code)
        holder._pubkeys_failed_at = _clock().time()
        return
    try:
        # Extremely large integer parses as infinity: cap ttl_s; invalid not_before/not_after revokes only that kid, while the revocation list still takes effect
        fetched = parser(_body_json(resp, parse_int=_json_int_or_inf), fetched_at=_clock().time())
    except (ValueError, TypeError) as exc:
        logger.warning("visit servers pubkeys: malformed reply: %s", exc)
        holder._pubkeys_failed_at = _clock().time()
        return
    holder._pubkeys_fetched = fetched
    holder._pubkeys_failed_at = None


def _log_refresh_failure(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("visit servers pubkeys: background refresh failed: %s", type(exc).__name__)


async def _refresh_pubkeys_after(
    previous: asyncio.Task,
    *,
    state: Any = None,
    refresh_pubkeys_fn: Callable[[], Awaitable[None]] | None = None,
) -> None:
    # The previous result (including failure) is logged by its own callback; here only wait for it to finish
    await asyncio.wait([previous])
    if refresh_pubkeys_fn is not None:
        await refresh_pubkeys_fn()
    else:
        await _refresh_pubkeys(state=state)


def _kick_pubkeys_refresh(
    *,
    after_now: bool = False,
    state: Any = None,
    refresh_pubkeys_fn: Callable[[], Awaitable[None]] | None = None,
) -> asyncio.Task:
    """Start a pubkey refresh in the background (or join the one in flight) without awaiting it.

    The task is kept in ``state._pubkeys_inflight`` (so it is not garbage-collected
    and concurrent callers share it); its failure is logged, never raised.
    ``after_now``: the joined refresh must send its request after this call
    -- one already sent may return a key table older than a ticket just
    issued, so a fresh one is queued behind it instead.
    """
    holder = _default_pubkeys_state if state is None else state
    task = holder._pubkeys_inflight
    if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
        coro = refresh_pubkeys_fn() if refresh_pubkeys_fn is not None else _refresh_pubkeys(state=holder)
        task = asyncio.ensure_future(coro)
    elif after_now and holder._pubkeys_requested_by is task:
        task = asyncio.ensure_future(
            _refresh_pubkeys_after(task, state=holder, refresh_pubkeys_fn=refresh_pubkeys_fn)
        )
    else:
        return task
    task.add_done_callback(_log_refresh_failure)
    holder._pubkeys_inflight = task
    return task


async def fetch_pubkeys(
    *,
    force_refresh: bool = False,
    state: Any = None,
    kick_pubkeys_refresh_fn: Callable[..., asyncio.Task] | None = None,
    pubkey_set_from_runtime_fn: Callable[..., Any] | None = None,
) -> Any:
    """Return the verification keys: built-in table + last fetch + dev key, minus ``revoked``.

    ``GET /api/visit/pubkeys`` is cached ``min(ttl_s, VISIT_PUBKEYS_CACHE_S)``;
    ``force_refresh`` refetches regardless (a credentials fetch kicks its own
    background refresh after the issue). When
    the cache expired and the refresh fails the result is ``stale`` (the
    keys stay filled but ``identity.verify_identity_ticket`` fails closed: an
    unknown revocation list means no kid is trusted, built-in ones included).
    Never raises for network errors.
    """
    holder = _default_pubkeys_state if state is None else state
    kick = kick_pubkeys_refresh_fn or (lambda *, after_now=False: _kick_pubkeys_refresh(after_now=after_now, state=holder))
    build_pubkeys = pubkey_set_from_runtime_fn or _host.pubkey_set_from_runtime

    now = _clock().time()
    recently_failed = (
        holder._pubkeys_failed_at is not None and now - holder._pubkeys_failed_at < _PUBKEYS_RETRY_MIN_S
    )
    cache_valid = _pubkeys_cache_valid(now, state=holder)
    task = holder._pubkeys_inflight
    if task is not None and (task.done() or task.get_loop() is not asyncio.get_running_loop()):
        task = None
    if force_refresh:
        # Force refresh only for an unknown kid: a refresh launched before issuance / rotation may return the old table, so schedule another fetch after it
        task = kick(after_now=True)
    elif task is None and not cache_valid and not recently_failed:
        task = kick()
    elif cache_valid:
        # Do not wait for the background refresh while the cache is valid (at most two sequential requests); verification must not be delayed by it
        task = None
    if task is not None:
        # During the failure-suppression window, still wait for an already running refresh: it may be returning a new revocation list
        await asyncio.shield(task)
    return await asyncio.to_thread(build_pubkeys, now=_clock().time(), fetched=holder._pubkeys_fetched)


# -- Startup invitation reset -----------------------------------------------


async def cancel_pending_host_invites(
    *,
    active_visit_ids: Iterable[str] | None = None,
    servers_session_fn: Callable[[], Awaitable[_ServersSession]] | None = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
) -> int:
    """Invalidate unused invitations owned by this desktop's previous run.

    ``active_visit_ids`` names host rooms this process still holds with a
    verified peer; the request carries them only as an extension header so
    production Servers can ignore it while a local stand-in can keep those
    rooms alive.  The startup reset passes none.

    A 404 keeps rolling deployments compatible with an older Connect build;
    no local visit runtime is restored either way.  Other failures are
    surfaced to the startup task, which logs them without exposing secrets.
    """
    session_getter = servers_session_fn or _host.servers_session
    sender = send_fn or _send

    session = await session_getter()
    headers = dict(session.headers())
    active_ids: list[str] = []
    for raw in active_visit_ids or ():
        if not isinstance(raw, str):
            continue
        visit_id = raw.strip()
        if not visit_id or visit_id in active_ids:
            continue
        try:
            require_visit_id(visit_id)
        except ValueError:
            continue
        active_ids.append(visit_id)
    if active_ids:
        headers["X-Neko-Visit-Active-Visit-Ids"] = ",".join(active_ids)
    resp = await sender(
        "POST",
        f"{session.base_url}/api/visit/rooms/pending/cancel",
        op="startup_invite_reset",
        headers=headers,
        timeout=_CANCEL_TIMEOUT_S,
    )
    if resp.status_code == 404:
        return 0
    if not 200 <= resp.status_code < 300:
        raise _map_error(
            resp,
            STARTUP_CANCEL_ERROR_CONTRACT,
            op="startup_invite_reset",
            account=session.account,
        )
    payload = _body_json(resp)
    try:
        _need(isinstance(payload, Mapping), "body")
        _need(payload.get("ok") is True, "ok")
        cancelled = payload.get("cancelled")
        _need(type(cancelled) is int and 0 <= cancelled <= 100, "cancelled")
    except _BadResponse as exc:
        logger.warning("visit servers startup_invite_reset: malformed reply field=%s", exc)
        raise VisitServersUnreachable("invalid_response") from None
    return cancelled


# -- Invitation preview -----------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class InvitePreview:
    """Read-only invite preview (§4.7); backend only.

    ``host_visit_uid`` is compared with the local blocklist and dropped by
    :meth:`to_public` before anything reaches the frontend.
    ``host_display_name`` is already cleaned (OD-23).
    """

    visit_id: str
    host_display_name: str
    host_short_code: str
    cross_region: bool
    expires_at: float
    host_visit_uid: str = field(repr=False)
    host_ui_display_name: str | None = None

    def to_public(self, *, locally_blocked: bool) -> dict[str, Any]:
        """The frontend payload: the five fields plus ``locally_blocked``, never the uid."""
        public_name = (
            self.host_display_name
            if self.host_ui_display_name is None
            else self.host_ui_display_name
        )
        return {
            "visit_id": self.visit_id,
            "host_display_name": public_name,
            "host_short_code": self.host_short_code,
            "cross_region": self.cross_region,
            "expires_at": self.expires_at,
            "locally_blocked": bool(locally_blocked),
        }


def is_locally_blocked(preview: InvitePreview, blocklist: Any) -> bool:
    """Blocklist verdict for the inviting host; an unreadable list counts as blocked (fail closed)."""
    try:
        return bool(blocklist.is_blocked(preview.host_visit_uid))
    except Exception as exc:  # noqa: BLE001 - if the blocklist cannot be read, treat it as a match
        logger.warning("visit invite preview: blocklist unavailable: %s", type(exc).__name__)
        return True


def _parse_preview(
    payload: Any,
    *,
    protected_names: Iterable[str],
    generic_label: str,
    sanitize_display_name_fn: Callable[..., str | None] | None = None,
) -> InvitePreview:
    _need(isinstance(payload, Mapping), "body")
    visit_id = payload.get("visit_id")
    try:
        require_visit_id(visit_id)
    except ValueError:
        raise _BadResponse("visit_id") from None
    host_uid = payload.get("host_visit_uid")
    _need(isinstance(host_uid, str) and _VISIT_UID_RE.fullmatch(host_uid) is not None, "host_visit_uid")
    short_code = payload.get("host_short_code")
    _need(short_code == host_uid[:6].upper(), "host_short_code")
    cross_region = payload.get("cross_region", False)
    _need(isinstance(cross_region, bool), "cross_region")
    expires_at = payload.get("expires_at")
    _need(_finite(expires_at), "expires_at")
    raw_name = payload.get("host_display_name")
    _need(raw_name is None or isinstance(raw_name, str), "host_display_name")
    sanitizer = sanitize_display_name_fn or _host.sanitize_display_name
    ui_name = sanitizer(raw_name, protected_names=protected_names)
    name = ui_name if ui_name is not None else f"{generic_label} {short_code}".strip()
    return InvitePreview(
        visit_id=visit_id,
        host_display_name=name,
        host_ui_display_name=ui_name or "",
        host_short_code=short_code,
        cross_region=cross_region,
        expires_at=float(expires_at),
        host_visit_uid=host_uid,
    )


async def fetch_invite_preview(
    invite_code: str,
    *,
    generic_label: str,
    protected_names: Iterable[str] = (),
    servers_session_fn: Callable[[], Awaitable[_ServersSession]] | None = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
) -> InvitePreview:
    """``GET {social_base}/api/visit/invites/{code}/preview`` (read-only, §4.7).

    The code is format-checked before any network. Nothing is cached or
    written; Servers does not consume the code. ``generic_label`` /
    ``protected_names`` feed the OD-23 display-name cleaning
    (``sanitize.neutralize_display_name``).
    """
    invite_code = _require_invite_code(invite_code)
    session_getter = servers_session_fn or _host.servers_session
    sender = send_fn or _send

    session = await session_getter()
    resp = await sender(
        "GET",
        f"{session.base_url}/api/visit/invites/{invite_code}/preview",
        op="invite_preview",
        headers=session.headers(),
        timeout=_PREVIEW_TIMEOUT_S,
    )
    if not 200 <= resp.status_code < 300:
        raise _map_error(resp, PREVIEW_ERROR_CONTRACT, op="invite_preview", account=session.account)
    try:
        return _parse_preview(
            _body_json(resp), protected_names=protected_names, generic_label=generic_label,
        )
    except _BadResponse as exc:
        logger.warning("visit servers invite_preview: malformed reply field=%s", exc)
        raise VisitServersUnreachable("invalid_response") from None


async def fetch_direct_visit_preview(
    visit_id: str,
    *,
    generic_label: str,
    protected_names: Iterable[str] = (),
    servers_session_fn: Callable[[], Awaitable[_ServersSession]] | None = None,
    send_fn: Callable[..., Awaitable[httpx.Response]] | None = None,
) -> InvitePreview:
    """Preview a targeted mutual-friend invitation by visit id.

    The Connect service authorizes this with the current community account;
    unlike the manual fallback path, no redeemable invite code crosses the
    desktop or Verse notification boundary.
    """
    require_visit_id(visit_id)
    session_getter = servers_session_fn or _host.servers_session
    sender = send_fn or _send

    session = await session_getter()
    resp = await sender(
        "GET",
        f"{session.base_url}/api/visit/direct/{visit_id}/preview",
        op="direct_invite_preview",
        headers=session.headers(),
        timeout=_PREVIEW_TIMEOUT_S,
    )
    if not 200 <= resp.status_code < 300:
        raise _map_error(resp, PREVIEW_ERROR_CONTRACT, op="direct_invite_preview", account=session.account)
    try:
        return _parse_preview(
            _body_json(resp), protected_names=protected_names, generic_label=generic_label,
        )
    except _BadResponse as exc:
        logger.warning("visit servers direct_invite_preview: malformed reply field=%s", exc)
        raise VisitServersUnreachable("invalid_response") from None
