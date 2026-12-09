"""Shared formatter for message-plane RPC error payloads.

The host transport (``plugin.core.message_plane_transport``) and the SDK facade
(``plugin.sdk.shared.transport.message_plane``) both render the same
``{code, message}`` error shape, so the formatter lives here to keep one
definition instead of two copies.
"""
from __future__ import annotations

from typing import Any


def format_rpc_error(err: Any) -> str:
    if err is None:
        return "message_plane error"
    if isinstance(err, str):
        return err
    if isinstance(err, dict):
        code = err.get("code")
        msg = err.get("message")
        if isinstance(code, str) and isinstance(msg, str):
            return f"{code}: {msg}" if code else msg
        if isinstance(msg, str):
            return msg
    try:
        return str(err)
    except Exception:
        return "message_plane error"
