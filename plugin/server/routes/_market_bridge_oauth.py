"""Market bridge OAuth token persistence, CAS refresh, userinfo, and account-summary helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING
import base64
import dataclasses
import hashlib
import json
import secrets
from typing import get_args
from urllib.parse import urlparse
from fastapi import HTTPException

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any, Iterable
    from fastapi import Request
    from .market_bridge import MarketOAuthAccountSummaryResponse, MarketOAuthState, MarketOAuthStatusResponse

def _verify_token(
    token: str | None = None,
    *,
    authorization: str | None = None,
) -> None:
    """Verify bridge tokens.

    Phase 3 dual-accept window (PR #1480 review-fix bug 1.6): the
    bridge token is accepted from EITHER the legacy ``?token=...``
    query parameter OR an ``Authorization: Bearer <token>`` HTTP
    header, with the header winning when both are present. Currently
    used only by the four ``/market/oauth/*`` endpoints; the rest of
    the bridge surface still uses the positional-query path.

    Why dual-accept (vs. flipping to header-only):

    * Old plugin-manager bundles still in the field send ``?token=``;
      cutting them over before the frontend ships in the same release
      would 403 every login they attempt during the upgrade window.
    * The header path is preferred and we want new code to use it,
      so when both are present (which should not happen in normal
      traffic) we lock to ``Authorization`` to avoid silently
      tolerating leaked query-string tokens.

    The header MUST be of the form ``Bearer <token>`` (case-insensitive
    on the ``Bearer`` keyword); anything else falls through to the
    query parameter as if no header had been sent. ``compare_digest``
    against ``_BRIDGE_TOKEN`` is the final gate either way.
    """
    from . import market_bridge as _mb

    candidate: str | None = None
    if authorization:
        # Spec: scheme must be Bearer, case-insensitive; whitespace
        # between scheme and token allowed per RFC 7235 §2.1.
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            candidate = parts[1].strip()
    if candidate is None:
        # Treat empty string the same as missing — secrets.compare_digest
        # would happily compare two empty strings as equal if _BRIDGE_TOKEN
        # were ever empty, but we'd rather 403 explicitly.
        candidate = (token or "").strip() or None

    if not candidate or not secrets.compare_digest(candidate, _mb._BRIDGE_TOKEN):
        raise HTTPException(status_code=403, detail="无效的 bridge token")


def _pkce_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _oauth_default_redirect_uri() -> str:
    from . import market_bridge as _mb
    return f"http://127.0.0.1:{_mb._main_server_port()}{_mb._OAUTH_REDIRECT_PATH}"


def _oauth_redirect_uri_for_request(request: Request) -> str:
    # The main service signs this public origin; the instance middleware sets
    # the scope only after verifying a loopback method/path/origin proof.
    from . import market_bridge as _mb
    public_origin = request.scope.get("neko.market_public_origin")
    if public_origin:
        return public_origin + _mb._OAUTH_REDIRECT_PATH
    host = request.url.hostname or "127.0.0.1"
    port = request.url.port
    # OAuth loopback callbacks should stay on loopback even if the Host header
    # was an IPv6 or localhost spelling; this avoids custom protocol handling.
    if host in {"localhost", "::1"}:
        host = "127.0.0.1"
    netloc = host if port is None else f"{host}:{port}"
    return f"{request.url.scheme}://{netloc}{_mb._OAUTH_REDIRECT_PATH}"


def _normalized_base_url(value: str) -> str:
    return (value or "").strip().rstrip("/")


def _safe_url_log_origin(value: str) -> str:
    """Return only scheme and host, excluding credentials, path and query."""
    try:
        parsed = urlparse(value)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return "unavailable"
    if scheme not in {"http", "https"} or not hostname:
        return "unavailable"
    display_host = f"[{hostname}]" if ":" in hostname else hostname
    default_port = 443 if scheme == "https" else 80
    port_suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{scheme}://{display_host}{port_suffix}"


def _market_api_log_origin() -> str:
    """Return only the non-secret Market origin for diagnostics."""
    from . import market_bridge as _mb

    return _mb._safe_url_log_origin(_mb.MARKET_API_URL)


def _safe_market_request_id(value: Any) -> str:
    """Keep a bounded, single-line request id or replace it entirely."""

    if not isinstance(value, str):
        return "unavailable"
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 128
        or any(
            not (char.isascii() and (char.isalnum() or char in "._:-"))
            for char in cleaned
        )
    ):
        return "unavailable"
    return cleaned


def _market_auth_http_failure_category(status_code: int) -> str:
    if status_code in {401, 403}:
        return "credential_rejected"
    if status_code == 409:
        return "identity_conflict"
    if status_code == 429:
        return "rate_limited"
    if status_code == 408 or status_code >= 500:
        return "market_unavailable"
    return "unexpected_status"


def _market_auth_network_failure_category(exc: httpx.HTTPError) -> str:
    from . import market_bridge as _mb
    httpx = _mb.load_httpx()
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connection_error"
    if isinstance(exc, httpx.TransportError):
        return "transport_error"
    return "request_error"


def _auth_oauth_http_failure_category(status_code: int) -> str:
    if status_code in {400, 401, 403}:
        return "credential_rejected"
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "auth_unavailable"
    return "unexpected_status"


def _log_auth_oauth_failure(
    operation: str,
    *,
    category: str,
    status: int | str,
    request_id: Any,
    started_at: float,
    debug: bool = False,
) -> None:
    from . import market_bridge as _mb
    log = _mb.logger.debug if debug else _mb.logger.warning
    log(
        "[market-auth] Auth OAuth request failed "
        "operation={} category={} status={} request_id={} elapsed_ms={} origin={}",
        operation,
        category,
        status,
        _mb._safe_market_request_id(request_id),
        max(0, round((_mb.time.monotonic() - started_at) * 1000)),
        _mb._safe_url_log_origin(_mb.NEKO_AUTH_URL),
    )


def _market_download_http_failure_category(status_code: int) -> str:
    if status_code in {401, 403}:
        return "download_rejected"
    if status_code == 404:
        return "package_not_found"
    if status_code == 429:
        return "rate_limited"
    if status_code >= 500:
        return "upstream_unavailable"
    return "unexpected_status"


def _auth_issuer() -> str:
    from . import market_bridge as _mb
    base = _mb._normalized_base_url(_mb.NEKO_AUTH_URL)
    return f"{base}/" if base else ""


def _write_private_json(path: Path, payload: dict[str, Any]) -> None:
    from . import market_bridge as _mb
    if isinstance(payload.get("user"), dict):
        payload = {**payload, "user": _mb.scrub_non_finite_numbers(payload["user"])}
    _mb.atomic_write_json(path, payload, ensure_ascii=False, indent=2)
    try:
        path.chmod(0o600)
    except OSError as exc:
        _mb.logger.warning("Failed to tighten {} permissions: {}", path, exc)


def _read_json_file(path: Path) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        _mb.logger.warning("Failed to read JSON file {}: {}", path, exc)
        return None
    return data if isinstance(data, dict) else None


def _oauth_token_snapshot_matches(snapshot: dict[str, Any]) -> bool:
    """CAS guard for async OAuth work that may finish after logout/re-login."""
    from . import market_bridge as _mb

    with _mb._OAUTH_STATE_FILE_LOCK:
        current = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
        if not current:
            return False
        expected_token = snapshot.get("access_token")
        current_token = current.get("access_token")
        if not (
            isinstance(expected_token, str)
            and isinstance(current_token, str)
            and secrets.compare_digest(expected_token, current_token)
        ):
            return False
        expected_session = snapshot.get("session_id")
        if isinstance(expected_session, str) and expected_session:
            current_session = current.get("session_id")
            if not (
                isinstance(current_session, str)
                and secrets.compare_digest(expected_session, current_session)
            ):
                return False
        expected_revision = _mb._oauth_state_revision(snapshot)
        current_revision = _mb._oauth_state_revision(current)
        return (
            current.get("refresh_generation") == snapshot.get("refresh_generation")
            and expected_revision is not None
            and current_revision == expected_revision
        )


def _current_oauth_token_for_same_session_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    """Return the current token when only same-session state won the CAS race.

    This deliberately ignores ``state_revision`` because a newer revision is
    the expected cause of this recovery path. It only proves that the session
    identity has not been replaced.
    """
    from . import market_bridge as _mb

    with _mb._OAUTH_STATE_FILE_LOCK:
        current = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
        if (
            not current
            or not _mb._oauth_token_provenance_matches(current)
            or current.get("access_token") != snapshot.get("access_token")
            or current.get("session_id") != snapshot.get("session_id")
            or current.get("refresh_generation") != snapshot.get("refresh_generation")
        ):
            return None
        return current


def _current_oauth_token_for_invalidated_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any] | None:
    """Return a same-session CAS winner only after subject verification."""
    from . import market_bridge as _mb

    current = _mb._current_oauth_token_for_same_session_snapshot(snapshot)
    if current is None or not _mb._oauth_subject_is_verified(current):
        return None
    return current


def _oauth_status_after_cas_conflict(
    snapshot: dict[str, Any],
) -> MarketOAuthStatusResponse:
    from . import market_bridge as _mb
    current = _mb._current_oauth_token_for_same_session_snapshot(snapshot)
    if current is None:
        return _mb.MarketOAuthStatusResponse(
            authenticated=False,
            market_web_url=_mb.MARKET_WEB_URL,
        )
    if not _mb._oauth_subject_is_verified(current):
        if current.get("subject_pending") is True:
            return _mb.MarketOAuthStatusResponse(
                authenticated=False,
                auth_state="pending",
                retryable=True,
                expires_at=current.get("expires_at"),
                market_web_url=_mb.MARKET_WEB_URL,
            )
        return _mb.MarketOAuthStatusResponse(
            authenticated=False,
            market_web_url=_mb.MARKET_WEB_URL,
        )

    current_state = current.get("market_state")
    if current_state not in get_args(_mb.MarketOAuthState):
        current_state = "unavailable"
    current_user = current.get("user")
    return _mb.MarketOAuthStatusResponse(
        authenticated=True,
        auth_state="ready",
        market_state=current_state,
        retryable=current_state == "unavailable",
        user=current_user if isinstance(current_user, dict) else None,
        expires_at=current.get("expires_at"),
        market_web_url=_mb.MARKET_WEB_URL,
    )


def _write_oauth_token_if_matches(
    snapshot: dict[str, Any],
    payload: dict[str, Any],
) -> bool:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        if not _mb._oauth_token_snapshot_matches(snapshot):
            return False
        revision = _mb._oauth_state_revision(snapshot)
        if revision is None:
            return False
        payload["state_revision"] = revision + 1
        _mb._write_private_json(_mb._OAUTH_TOKEN_FILE, payload)
        return True


def _commit_refreshed_oauth_token_sync(
    current: dict[str, Any],
    refreshed: dict[str, Any],
) -> dict[str, Any] | None:
    """Commit refreshed credentials atomically under ``_OAUTH_STATE_FILE_LOCK``."""
    from . import market_bridge as _mb

    with _mb._OAUTH_STATE_FILE_LOCK:
        if _mb._write_oauth_token_if_matches(current, refreshed):
            return refreshed
        latest = _mb._current_oauth_token_for_same_session_snapshot(current)
        if latest is None:
            return None
        merged = dict(latest)
        for key in (
            "access_token",
            "refresh_token",
            "token_type",
            "scope",
            "expires_at",
            "auth_url",
            "issuer",
            "client_id",
            "refresh_generation",
            "updated_at",
            "refreshed_at",
        ):
            if key in refreshed:
                merged[key] = refreshed[key]
        merged.pop("market_user_verified_at", None)
        if _mb._write_oauth_token_if_matches(latest, merged):
            return merged
        return None


def _unlink_oauth_token_if_matches(snapshot: dict[str, Any]) -> bool:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        if not _mb._oauth_token_snapshot_matches(snapshot):
            return False
        _mb._unlink_if_exists(_mb._OAUTH_TOKEN_FILE)
        return True


def _unlink_oauth_token_if_unchanged(expected_token: dict[str, Any]) -> bool:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        current = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
        if current != expected_token:
            return False
        _mb._unlink_if_exists(_mb._OAUTH_TOKEN_FILE)
        return True


def _start_oauth_session_sync(pending_payload: dict[str, Any]) -> None:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        _mb._unlink_if_exists(_mb._OAUTH_CALLBACK_FILE)
        _mb._write_private_json(_mb._OAUTH_PENDING_FILE, pending_payload)


def _commit_oauth_callback_sync(code: str, state: str) -> str:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        pending = _mb._read_json_file(_mb._OAUTH_PENDING_FILE)
        if not pending:
            return "not_started"
        if _mb.time.time() > float(pending.get("expires_at") or 0):
            _mb._unlink_if_exists(_mb._OAUTH_PENDING_FILE)
            return "expired"
        expected_state = str(pending.get("state") or "")
        if not expected_state or not secrets.compare_digest(state, expected_state):
            return "state_mismatch"
        _mb._write_private_json(
            _mb._OAUTH_CALLBACK_FILE,
            {"code": code, "state": state, "timestamp": _mb.time.time()},
        )
        return "ok"


def _read_oauth_complete_inputs_sync() -> (
    tuple[str, dict[str, Any] | None, dict[str, Any] | None]
):
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        pending = _mb._read_json_file(_mb._OAUTH_PENDING_FILE)
        if not pending:
            return "not_started", None, None
        if _mb.time.time() > float(pending.get("expires_at") or 0):
            _mb._clear_oauth_session()
            return "expired", None, None
        callback = _mb._read_json_file(_mb._OAUTH_CALLBACK_FILE)
        if not callback:
            return "waiting", pending, None
        state = str(callback.get("state") or "")
        if not state or not secrets.compare_digest(state, str(pending.get("state") or "")):
            _mb._unlink_if_exists(_mb._OAUTH_CALLBACK_FILE)
            return "state_mismatch", pending, callback
        return "ok", pending, callback


def _is_active_oauth_session_unlocked(expected_state: str) -> bool:
    from . import market_bridge as _mb
    current = _mb._read_json_file(_mb._OAUTH_PENDING_FILE)
    current_state = str(current.get("state") or "") if current else ""
    return (
        bool(current_state)
        and secrets.compare_digest(current_state, expected_state)
        and _mb.time.time() <= float(current.get("expires_at") or 0)
    )


def _reject_active_oauth_session_sync(expected_state: str) -> bool:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        if not _mb._is_active_oauth_session_unlocked(expected_state):
            return False
        _mb._clear_oauth_session()
        return True


def _commit_completed_oauth_session_sync(
    expected_state: str,
    stored: dict[str, Any],
) -> bool:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        if not _mb._is_active_oauth_session_unlocked(expected_state):
            return False
        _mb._write_private_json(_mb._OAUTH_TOKEN_FILE, stored)
        _mb._clear_account_summary_cache()
        _mb._clear_oauth_session()
        return True


def _logout_oauth_sync() -> dict[str, Any] | None:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        token_data = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
        _mb._clear_account_summary_cache()
        _mb._unlink_if_exists(_mb._OAUTH_TOKEN_FILE)
        _mb._unlink_if_exists(_mb._OAUTH_PENDING_FILE)
        _mb._unlink_if_exists(_mb._OAUTH_CALLBACK_FILE)
        return token_data


def _market_token_expires_soon(token_data: dict[str, Any]) -> bool:
    from . import market_bridge as _mb
    expires_at = token_data.get("expires_at")
    if expires_at is None:
        return False
    try:
        return float(expires_at) <= _mb.time.time() + _mb._OAUTH_EXPIRE_SKEW_SECONDS
    except (TypeError, ValueError):
        return True


def _market_token_is_expired(token_data: dict[str, Any]) -> bool:
    from . import market_bridge as _mb
    expires_at = token_data.get("expires_at")
    if expires_at is None:
        return False
    try:
        return float(expires_at) <= _mb.time.time()
    except (TypeError, ValueError):
        return True


def _oauth_state_revision(token_data: dict[str, Any]) -> int | None:
    value = token_data.get("state_revision", 0)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _oauth_subject_is_verified(token_data: dict[str, Any]) -> bool:
    subject = token_data.get("subject")
    return (
        token_data.get("subject_pending") is False
        and isinstance(subject, str)
        and bool(subject.strip())
    )


def _oauth_token_provenance_matches(token_data: dict[str, Any]) -> bool:
    from . import market_bridge as _mb
    if token_data.get("auth_url") != _mb._normalized_base_url(_mb.NEKO_AUTH_URL):
        return False
    if token_data.get("issuer") != _mb._auth_issuer():
        return False
    if token_data.get("client_id") != _mb._OAUTH_CLIENT_ID:
        return False
    subject = token_data.get("subject")
    if (
        not (isinstance(subject, str) and subject.strip())
        and token_data.get("subject_pending") is not True
    ):
        return False
    try:
        int(token_data.get("refresh_generation"))
    except (TypeError, ValueError):
        return False
    if _mb._oauth_state_revision(token_data) is None:
        return False

    granted = _mb._normalize_oauth_scopes(str(token_data.get("scope") or "").split())
    required = _mb._normalize_oauth_scopes(_mb._OAUTH_SCOPE.split())
    return required.issubset(granted)


def _normalize_oauth_scopes(scopes: Iterable[str]) -> set[str]:
    from . import market_bridge as _mb
    return {
        _mb._OAUTH_SCOPE_ALIASES.get(scope.strip(), scope.strip())
        for scope in scopes
        if scope.strip()
    }


def _fresh_cached_market_user(token_data: dict[str, Any]) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    user = token_data.get("user")
    if not isinstance(user, dict):
        return None
    if token_data.get("market_api_url_last_verified") != _mb._normalized_base_url(_mb.MARKET_API_URL):
        return None
    try:
        verified_at = float(token_data.get("market_user_verified_at"))
    except (TypeError, ValueError):
        return None
    if verified_at <= _mb.time.time() - _mb._MARKET_USER_STATUS_TTL_SECONDS:
        return None
    return user


def _extract_subject(user: dict[str, Any] | None) -> str | None:
    if not isinstance(user, dict):
        return None
    for key in ("auth_user_id", "ory_subject", "sub", "id"):
        value = user.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, int):
            return str(value)
    return None


def _extract_auth_subject(user: dict[str, Any] | None) -> str | None:
    """Extract the OIDC subject; ordinary profile IDs are not authentication."""

    if not isinstance(user, dict):
        return None
    subject = user.get("sub")
    if isinstance(subject, str) and subject.strip():
        return subject.strip()
    return None


async def _ensure_valid_oauth_token(
    *,
    force_refresh: bool = False,
    rejected_access_token: str | None = None,
) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    token_data = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
    if not token_data or not token_data.get("access_token"):
        return None
    if not _mb._oauth_token_provenance_matches(token_data):
        _mb.logger.info("Skip saved Auth token: auth_url/client_id provenance mismatch")
        await _mb.asyncio.to_thread(_mb._unlink_oauth_token_if_unchanged, token_data)
        return None
    if (
        rejected_access_token is not None
        and token_data.get("access_token") != rejected_access_token
    ):
        return token_data
    if not force_refresh and not _mb._market_token_expires_soon(token_data):
        return token_data
    if not token_data.get("refresh_token"):
        _mb.logger.info("Saved Auth token is expired and has no refresh token")
        await _mb.asyncio.to_thread(_mb._unlink_oauth_token_if_matches, token_data)
        return None

    async with _mb._OAUTH_REFRESH_LOCK:
        current = _mb._read_json_file(_mb._OAUTH_TOKEN_FILE)
        if not current or not current.get("access_token"):
            return None
        if not _mb._oauth_token_provenance_matches(current):
            return None
        if (
            rejected_access_token is not None
            and current.get("access_token") != rejected_access_token
        ):
            return current
        if not force_refresh and not _mb._market_token_expires_soon(current):
            return current
        if not current.get("refresh_token"):
            await _mb.asyncio.to_thread(_mb._unlink_oauth_token_if_matches, current)
            return None

        try:
            refreshed = await _mb._refresh_oauth_token(current)
        except HTTPException as exc:
            _mb.logger.info("Auth token refresh failed: {}", exc.detail)
            if exc.status_code == 401:
                await _mb.asyncio.to_thread(_mb._unlink_oauth_token_if_matches, current)
                return None
            if force_refresh:
                raise
            if not _mb._market_token_is_expired(current):
                return current
            return None

        commit_task = _mb.asyncio.create_task(
            _mb.asyncio.to_thread(_mb._commit_refreshed_oauth_token_sync, current, refreshed)
        )
        cancelled = False
        while True:
            try:
                committed = await _mb.asyncio.shield(commit_task)
                break
            except _mb.asyncio.CancelledError:
                cancelled = True
                if commit_task.cancelled():
                    raise
        if committed is None:
            revoke_task = _mb.asyncio.create_task(_mb._revoke_oauth_token_best_effort(refreshed))
            while True:
                try:
                    await _mb.asyncio.shield(revoke_task)
                    break
                except _mb.asyncio.CancelledError:
                    cancelled = True
                    if revoke_task.cancelled():
                        raise
            if cancelled:
                raise _mb.asyncio.CancelledError
            return None
        if cancelled:
            raise _mb.asyncio.CancelledError
        return committed


def _unlink_if_exists(path: Path) -> None:
    from . import market_bridge as _mb
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        _mb.logger.warning("Failed to remove {}: {}", path, exc)


def _clear_oauth_session() -> None:
    from . import market_bridge as _mb
    with _mb._OAUTH_STATE_FILE_LOCK:
        _mb._unlink_if_exists(_mb._OAUTH_PENDING_FILE)
        _mb._unlink_if_exists(_mb._OAUTH_CALLBACK_FILE)


async def _require_active_oauth_session(
    expected_state: str,
    token_payload: dict[str, Any],
) -> None:
    """Reject a completion whose browser session was logged out or replaced."""
    from . import market_bridge as _mb

    def _is_active_sync() -> bool:
        with _mb._OAUTH_STATE_FILE_LOCK:
            return _mb._is_active_oauth_session_unlocked(expected_state)

    if await _mb.asyncio.to_thread(_is_active_sync):
        return
    await _mb._revoke_oauth_token_best_effort(token_payload)
    raise HTTPException(status_code=409, detail="oauth_session_cancelled")


async def _exchange_oauth_code(
    code: str,
    code_verifier: str,
    redirect_uri: str,
) -> dict[str, Any]:
    from . import market_bridge as _mb
    httpx = await _mb.ensure_httpx()
    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            res = await client.post(
                f"{_mb.NEKO_AUTH_URL.rstrip('/')}/oauth2/token",
                data={
                    "grant_type": "authorization_code",
                    "client_id": _mb._OAUTH_CLIENT_ID,
                    "code": code,
                    "code_verifier": code_verifier,
                    "redirect_uri": redirect_uri,
                },
                headers={
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                },
            )
            res.raise_for_status()
            data = res.json()
    except httpx.HTTPStatusError as exc:
        _mb._log_auth_oauth_failure(
            "exchange",
            category=_mb._auth_oauth_http_failure_category(exc.response.status_code),
            status=exc.response.status_code,
            request_id=exc.response.headers.get("x-request-id"),
            started_at=started_at,
        )
        raise HTTPException(status_code=400, detail="Auth OAuth token 交换失败") from exc
    except httpx.HTTPError as exc:
        _mb._log_auth_oauth_failure(
            "exchange",
            category=_mb._market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc

    if not isinstance(data, dict) or not data.get("access_token"):
        raise HTTPException(status_code=502, detail="Auth OAuth token 响应无效")
    return data


async def _refresh_oauth_token(token_data: dict[str, Any]) -> dict[str, Any]:
    from . import market_bridge as _mb
    refresh_token = token_data.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise HTTPException(status_code=401, detail="缺少 refresh token")

    httpx = await _mb.ensure_httpx()
    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            res = await client.post(
                f"{_mb.NEKO_AUTH_URL.rstrip('/')}/oauth2/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": _mb._OAUTH_CLIENT_ID,
                },
                headers={
                    "accept": "application/json",
                    "content-type": "application/x-www-form-urlencoded",
                },
            )
            res.raise_for_status()
            try:
                payload = res.json()
            except (TypeError, ValueError) as exc:
                # A 2xx HTML/empty gateway reply is an invalid Auth response,
                # never a raw JSON exception or a diagnostic containing its body.
                _mb._log_auth_oauth_failure(
                    "refresh", category="invalid_response", status=res.status_code,
                    request_id=res.headers.get("x-request-id"), started_at=started_at,
                )
                raise HTTPException(status_code=502, detail="Auth refresh token 响应无效") from exc
    except httpx.HTTPStatusError as exc:
        _mb._log_auth_oauth_failure(
            "refresh",
            category=_mb._auth_oauth_http_failure_category(exc.response.status_code),
            status=exc.response.status_code,
            request_id=exc.response.headers.get("x-request-id"),
            started_at=started_at,
        )
        if exc.response.status_code in {400, 401, 403}:
            raise HTTPException(status_code=401, detail="Auth refresh token 已失效") from exc
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc
    except httpx.HTTPError as exc:
        _mb._log_auth_oauth_failure(
            "refresh",
            category=_mb._market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        raise HTTPException(status_code=502, detail="无法连接 Auth OAuth 服务") from exc

    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise HTTPException(status_code=502, detail="Auth refresh token 响应无效")

    now = _mb.time.time()
    expires_in = int(payload.get("expires_in") or 3600)
    refreshed = dict(token_data)
    refreshed.update(
        {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token") or refresh_token,
            "token_type": payload.get("token_type", token_data.get("token_type", "bearer")),
            "scope": payload.get("scope", token_data.get("scope", _mb._OAUTH_SCOPE)),
            "expires_at": now + expires_in,
            "auth_url": _mb._normalized_base_url(_mb.NEKO_AUTH_URL),
            "issuer": _mb._auth_issuer(),
            "client_id": _mb._OAUTH_CLIENT_ID,
            "refresh_generation": int(token_data.get("refresh_generation") or 0) + 1,
            "updated_at": now,
            "refreshed_at": now,
        }
    )
    refreshed.pop("market_user_verified_at", None)
    return refreshed


async def _revoke_oauth_token_best_effort(token_data: dict[str, Any]) -> None:
    from . import market_bridge as _mb
    httpx = await _mb.ensure_httpx()
    tokens = [
        ("refresh_token", token_data.get("refresh_token")),
        ("access_token", token_data.get("access_token")),
    ]
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as client:
        for token_type_hint, token_value in tokens:
            if not isinstance(token_value, str) or not token_value:
                continue
            started_at = _mb.time.monotonic()
            try:
                response = await client.post(
                    f"{_mb.NEKO_AUTH_URL.rstrip('/')}/oauth2/revoke",
                    data={
                        "token": token_value,
                        "token_type_hint": token_type_hint,
                        "client_id": _mb._OAUTH_CLIENT_ID,
                    },
                    headers={
                        "accept": "application/json",
                        "content-type": "application/x-www-form-urlencoded",
                    },
                )
                if response.status_code >= 400:
                    _mb._log_auth_oauth_failure(
                        "revoke",
                        category=_mb._auth_oauth_http_failure_category(
                            response.status_code
                        ),
                        status=response.status_code,
                        request_id=response.headers.get("x-request-id"),
                        started_at=started_at,
                        debug=True,
                    )
            except httpx.HTTPError as exc:
                _mb._log_auth_oauth_failure(
                    "revoke",
                    category=_mb._market_auth_network_failure_category(exc),
                    status="unavailable",
                    request_id=None,
                    started_at=started_at,
                    debug=True,
                )


def _unauthenticated_account_summary() -> MarketOAuthAccountSummaryResponse:
    from . import market_bridge as _mb
    return _mb.MarketOAuthAccountSummaryResponse(
        authenticated=False,
        sources={
            "auth": _mb.MarketOAuthAccountSource(status="unavailable"),
            "market": _mb.MarketOAuthAccountSource(status="unavailable"),
            # Community profile lookup requires a server-only Market token.
            "community": _mb.MarketOAuthAccountSource(status="unavailable"),
        },
    )


def _account_summary_for_invalidated_snapshot(
    snapshot: dict[str, Any],
) -> MarketOAuthAccountSummaryResponse:
    from . import market_bridge as _mb
    current = _mb._current_oauth_token_for_invalidated_snapshot(snapshot)
    if current is None:
        return _mb._unauthenticated_account_summary()
    return _mb.MarketOAuthAccountSummaryResponse(
        authenticated=True,
        sources={
            "auth": _mb.MarketOAuthAccountSource(status="unavailable"),
            "market": _mb.MarketOAuthAccountSource(status="unavailable"),
            "community": _mb.MarketOAuthAccountSource(status="unavailable"),
        },
        expires_at=current.get("expires_at"),
    )


def _account_summary_cache_key(token_data: dict[str, Any]) -> tuple[str, str, int]:
    return (
        str(token_data.get("subject") or ""),
        str(token_data.get("session_id") or ""),
        int(token_data.get("refresh_generation") or 0),
    )


def _fresh_account_summary(cache_key: tuple[str, str, int]) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    cached = _mb._ACCOUNT_SUMMARY_CACHE
    if not cached or cached.get("key") != cache_key:
        return None
    if float(cached.get("expires_at") or 0) <= _mb.time.time():
        return None
    payload = cached.get("payload")
    return payload if isinstance(payload, dict) else None


def _store_account_summary(
    cache_key: tuple[str, str, int],
    summary: MarketOAuthAccountSummaryResponse,
) -> None:
    from . import market_bridge as _mb
    _mb._ACCOUNT_SUMMARY_CACHE = {
        "key": cache_key,
        "expires_at": _mb.time.time() + _mb._ACCOUNT_SUMMARY_TTL_SECONDS,
        "payload": summary.model_dump(mode="json"),
    }


def _store_account_summary_if_snapshot_matches_sync(
    snapshot: dict[str, Any],
    cache_key: tuple[str, str, int],
    summary: MarketOAuthAccountSummaryResponse,
) -> bool:
    """Persist account summary cache only while ``snapshot`` is still current."""
    from . import market_bridge as _mb

    with _mb._OAUTH_STATE_FILE_LOCK:
        if not _mb._oauth_token_snapshot_matches(snapshot):
            return False
        _mb._store_account_summary(cache_key, summary)
        return True


def _clear_account_summary_cache() -> None:
    from . import market_bridge as _mb
    _mb._ACCOUNT_SUMMARY_CACHE = None


class _OAuthAccessTokenRejected(Exception):
    """Auth userinfo rejected a token that may need an early refresh."""


@dataclasses.dataclass(frozen=True)
class _MarketUserProbe:
    state: MarketOAuthState
    user: dict[str, Any] | None = None
    retryable: bool = False
    status_code: int | None = None


def _market_oauth_state_message(state: MarketOAuthState) -> str:
    return f"auth_login_complete:{state}"


async def _fetch_auth_userinfo(access_token: Any) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    if not isinstance(access_token, str) or not access_token:
        return None
    httpx = await _mb.ensure_httpx()
    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.get(
                f"{_mb.NEKO_AUTH_URL.rstrip('/')}/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if res.status_code != 200:
                headers = getattr(res, "headers", {})
                _mb._log_auth_oauth_failure(
                    "userinfo",
                    category=_mb._auth_oauth_http_failure_category(res.status_code),
                    status=res.status_code,
                    request_id=(
                        headers.get("x-request-id")
                        if hasattr(headers, "get")
                        else None
                    ),
                    started_at=started_at,
                )
            if res.status_code in {401, 403}:
                raise _mb._OAuthAccessTokenRejected
            if res.status_code != 200:
                return None
            try:
                data = res.json()
            except (TypeError, ValueError):
                _mb._log_auth_oauth_failure(
                    "userinfo",
                    category="invalid_response",
                    status=res.status_code,
                    request_id=(
                        res.headers.get("x-request-id")
                        if hasattr(res.headers, "get")
                        else None
                    ),
                    started_at=started_at,
                )
                return None
    except httpx.HTTPError as exc:
        _mb._log_auth_oauth_failure(
            "userinfo",
            category=_mb._market_auth_network_failure_category(exc),
            status="unavailable",
            request_id=None,
            started_at=started_at,
        )
        return None
    return data if isinstance(data, dict) else None


async def _fetch_current_market_user(token_data: dict[str, Any]) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    cached = _mb._fresh_cached_market_user(token_data)
    if cached is not None:
        return cached
    return await _mb._fetch_market_user(token_data.get("access_token"))


def _optional_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _optional_nonnegative_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _build_account_summary(
    token_data: dict[str, Any],
    auth_user: dict[str, Any] | None,
    market_user: dict[str, Any] | None,
) -> MarketOAuthAccountSummaryResponse:
    from . import market_bridge as _mb
    auth_user = auth_user or {}
    market_user = market_user or {}
    account_summary = market_user.get("account_summary")
    if not isinstance(account_summary, dict):
        account_summary = {}

    # Market may later project a Community profile server-to-server.  The
    # desktop only reads that already-sanitized projection and never calls
    # Community or receives its privileged service credential.
    profile = _mb.MarketOAuthAccountProfile(
        display_name=(
            _mb._optional_text(market_user.get("display_name"))
            or _mb._optional_text(auth_user.get("name"))
        ),
        username=(
            _mb._optional_text(auth_user.get("preferred_username"))
            or _mb._optional_text(market_user.get("username"))
        ),
        avatar_url=(
            _mb._optional_text(market_user.get("avatar_url"))
            or _mb._optional_text(auth_user.get("picture"))
        ),
        login_method=_mb._optional_text(auth_user.get("login_method_kind")),
    )
    market = _mb.MarketOAuthAccountMarket(
        member_days=_mb._optional_nonnegative_int(account_summary.get("member_days")),
        published_plugins=_mb._optional_nonnegative_int(account_summary.get("published_plugins")),
        installed_plugins=_mb._optional_nonnegative_int(account_summary.get("installed_plugins")),
        total_downloads=_mb._optional_nonnegative_int(account_summary.get("total_downloads")),
    )
    return _mb.MarketOAuthAccountSummaryResponse(
        authenticated=True,
        profile=profile,
        market=market,
        sources={
            "auth": _mb.MarketOAuthAccountSource(
                status="ready" if auth_user else "unavailable"
            ),
            "market": _mb.MarketOAuthAccountSource(
                status="ready" if market_user else "unavailable"
            ),
            "community": _mb.MarketOAuthAccountSource(status="unavailable"),
        },
        expires_at=token_data.get("expires_at"),
    )


async def _fetch_market_user(
    access_token: Any,
) -> dict[str, Any] | None:
    from . import market_bridge as _mb
    probe = await _mb._probe_market_user(access_token)
    return probe.user


def _log_invalid_market_user_response(response: Any, started_at: float) -> None:
    from . import market_bridge as _mb
    headers = getattr(response, "headers", {})
    request_id = _mb._safe_market_request_id(
        headers.get("x-request-id") if hasattr(headers, "get") else None
    )
    _mb.logger.warning(
        "[market-auth] Market user verification failed "
        "category=invalid_response status={} request_id={} elapsed_ms={} origin={}",
        getattr(response, "status_code", "unavailable"),
        request_id,
        max(0, round((_mb.time.monotonic() - started_at) * 1000)),
        _mb._market_api_log_origin(),
    )


async def _probe_market_user(access_token: Any) -> _MarketUserProbe:
    from . import market_bridge as _mb
    if not isinstance(access_token, str) or not access_token:
        return _mb._MarketUserProbe(state="invalid_response")
    httpx = await _mb.ensure_httpx()
    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.get(
                f"{_mb.MARKET_API_URL.rstrip('/')}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            if res.status_code != 200:
                headers = getattr(res, "headers", {})
                request_id = _mb._safe_market_request_id(
                    headers.get("x-request-id") if hasattr(headers, "get") else None
                )
                elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
                _mb.logger.warning(
                    "[market-auth] Market user verification failed "
                    "category={} status={} request_id={} elapsed_ms={} origin={}",
                    _mb._market_auth_http_failure_category(res.status_code),
                    res.status_code,
                    request_id,
                    elapsed_ms,
                    _mb._market_api_log_origin(),
                )
                if res.status_code == 401:
                    return _mb._MarketUserProbe(
                        state="token_rejected",
                        status_code=res.status_code,
                    )
                if res.status_code == 403:
                    return _mb._MarketUserProbe(
                        state="forbidden",
                        status_code=res.status_code,
                    )
                if res.status_code == 409:
                    return _mb._MarketUserProbe(
                        state="identity_conflict",
                        status_code=res.status_code,
                    )
                if res.status_code not in {408, 429} and res.status_code < 500:
                    return _mb._MarketUserProbe(
                        state="invalid_response",
                        status_code=res.status_code,
                    )
                return _mb._MarketUserProbe(
                    state="unavailable",
                    retryable=True,
                    status_code=res.status_code,
                )
            try:
                data = res.json()
            except (TypeError, ValueError):
                _mb._log_invalid_market_user_response(res, started_at)
                return _mb._MarketUserProbe(
                    state="invalid_response",
                    status_code=res.status_code,
                )
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-auth] Market user verification failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _mb._market_auth_network_failure_category(exc),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )
        return _mb._MarketUserProbe(state="unavailable", retryable=True)
    if not isinstance(data, dict) or not _mb._extract_subject(data):
        _mb._log_invalid_market_user_response(res, started_at)
        return _mb._MarketUserProbe(
            state="invalid_response",
            status_code=res.status_code,
        )
    return _mb._MarketUserProbe(
        state="ready",
        user=data,
        status_code=res.status_code,
    )
