"""Host-only HMAC credentials for the message-plane RPC server.

This secret is strictly separate from ``plane_bridge._INGEST_AUTH_TOKEN``:
plugin processes are barred from ``MessagePlaneIngestServer`` and must never
hold or derive the ingest credential.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import sys

_RPC_AUTH_SECRET: str = secrets.token_urlsafe(32)
_TOKEN_PREFIX = "mp1"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    pad = "=" * ((4 - (len(value) % 4)) % 4)
    return base64.b64decode((value + pad).encode("ascii"), altchars=b"-_", validate=True)


def _scrub_inherited_rpc_credentials() -> None:
    # Look up sys.modules rather than importing to avoid import-lock deadlocks
    # inside os.register_at_fork(after_in_child=...).
    lifecycle_mod = sys.modules.get("plugin.server.lifecycle")
    if lifecycle_mod is not None:
        service = getattr(lifecycle_mod, "_service", None)
        runner = getattr(service, "_message_plane_runner", None) if service is not None else None
        if runner is not None:
            for target in (runner, getattr(runner, "_rpc", None)):
                if target is None:
                    continue
                for attr in ("_rpc_auth_secret", "_auth_secret"):
                    if hasattr(target, attr):
                        try:
                            setattr(target, attr, "")
                        except Exception:
                            pass


def _remint_rpc_auth_secret_in_child() -> None:
    """Re-mint the host-local RPC secret after fork so children cannot forge sibling tokens."""
    global _RPC_AUTH_SECRET
    _RPC_AUTH_SECRET = secrets.token_urlsafe(32)
    _scrub_inherited_rpc_credentials()


_FORK_HOOK_REGISTERED = False
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_remint_rpc_auth_secret_in_child)
    _FORK_HOOK_REGISTERED = True


def rpc_auth_secret() -> str:
    """Return the current process's message-plane RPC HMAC secret."""
    return _RPC_AUTH_SECRET


def mint_rpc_token(plugin_id: str, *, secret: str | None = None) -> str:
    """Mint a per-plugin HMAC token bound to *plugin_id*."""
    resolved_secret = _RPC_AUTH_SECRET if secret is None else str(secret)
    if not resolved_secret:
        raise ValueError("rpc_auth_secret must not be empty")
    pid = str(plugin_id or "").strip()
    if not pid:
        raise ValueError("plugin_id must not be empty")
    pid_b64 = _b64url_encode(pid.encode("utf-8"))
    sig = hmac.new(
        resolved_secret.encode("utf-8"),
        f"{_TOKEN_PREFIX}.{pid_b64}".encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{_TOKEN_PREFIX}.{pid_b64}.{_b64url_encode(sig)}"


def verify_rpc_token(token: str, *, secret: str | None = None) -> str | None:
    """Verify *token* and return its authenticated ``plugin_id``, or ``None``."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _TOKEN_PREFIX or not parts[1] or not parts[2]:
        return None
    resolved_secret = _RPC_AUTH_SECRET if secret is None else str(secret)
    if not resolved_secret:
        return None
    try:
        signing_input = f"{_TOKEN_PREFIX}.{parts[1]}".encode("ascii")
    except UnicodeError:
        return None
    expected = hmac.new(
        resolved_secret.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    try:
        got = _b64url_decode(parts[2])
    except (ValueError, UnicodeError):
        return None
    if not hmac.compare_digest(expected, got):
        return None
    try:
        plugin_id = _b64url_decode(parts[1]).decode("utf-8").strip()
    except (ValueError, UnicodeError):
        return None
    return plugin_id or None
