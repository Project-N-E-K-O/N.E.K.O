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
"""ZMQ CH_COMM control-RPC handlers for external messenger bridge plugins.

Security invariants (fail-closed):
1. Plugin identity is read exclusively from host-stamped ``request["from_plugin"]``
   (overwritten by ``CommunicationResourceManager`` on authenticated uplink ingress).
2. Every operation enforces ``plugin_sdk.messenger.channel:bridge`` directly against
   the host permission store; unreadable or ungranted states refuse with
   ``PLUGIN_PERMISSION_DENIED`` regardless of ``capability_gate.REFUSES_CALLS``.
3. No import of ``app.*`` or ``nekopower.*`` lives here: L6 registers an in-process
   bridge delegate via ``register_messenger_bridge``.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any, Awaitable, Callable, Protocol, runtime_checkable

from plugin.core.rpc import RpcContext
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.sdk.shared.permissions import PERMISSIONS, PLUGIN_PERMISSION_DENIED
from plugin.server.application.plugins.capability_gate import granted_capabilities
from plugin.server.domain.errors import ServerDomainError

logger = get_logger("server.messaging.handlers.messenger")

MESSENGER_CHANNEL_BRIDGE_PERMISSION = PERMISSIONS["plugin_sdk.messenger.channel:bridge"].id
_DOWNLINK_PUSH_TIMEOUT_SECONDS = 2.0


@runtime_checkable
class MessengerBridgeDelegate(Protocol):
    """In-process bridge interface implemented by L6 (agent_server / NekoPowerHost)."""

    async def handle_inbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Accept one inbound platform message from an authenticated bridge plugin."""

    async def pull_outbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Return pending outbound messages owned by ``from_plugin``."""

    async def ack_outbound(self, from_plugin: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Acknowledge delivery status of an outbound message owned by ``from_plugin``."""


_bridge_lock = threading.Lock()
_bridge_delegate: MessengerBridgeDelegate | None = None
_bridge_resolver: Callable[[], Awaitable[MessengerBridgeDelegate | None]] | None = None


def register_messenger_bridge(
    delegate: MessengerBridgeDelegate | None = None,
    *,
    resolver: Callable[[], Awaitable[MessengerBridgeDelegate | None]] | None = None,
) -> None:
    """Register (or clear) the L6 messenger bridge delegate or lazy async resolver."""
    global _bridge_delegate, _bridge_resolver
    with _bridge_lock:
        _bridge_delegate = delegate
        _bridge_resolver = resolver


async def _resolve_bridge() -> MessengerBridgeDelegate:
    with _bridge_lock:
        delegate = _bridge_delegate
        resolver = _bridge_resolver
    if delegate is not None:
        return delegate
    if resolver is not None:
        resolved = await resolver()
        if resolved is not None:
            return resolved
    raise ServerDomainError(
        code="MESSENGER_BRIDGE_UNAVAILABLE",
        message="Messenger channel bridge is not mounted",
        status_code=503,
    )


async def _require_bridge_permission(request: dict[str, object]) -> str:
    """Validate host-stamped ``from_plugin`` and fail-closed bridge permission."""
    raw_plugin = request.get("from_plugin")
    plugin_id = raw_plugin.strip() if isinstance(raw_plugin, str) else ""
    if not plugin_id:
        raise ServerDomainError(
            code="INVALID_REQUEST",
            message="Missing authenticated plugin identity",
            status_code=400,
        )
    granted, read_ok = await asyncio.to_thread(granted_capabilities, plugin_id)
    if not read_ok or MESSENGER_CHANNEL_BRIDGE_PERMISSION not in granted:
        raise ServerDomainError(
            code=PLUGIN_PERMISSION_DENIED,
            message="Plugin lacks required permission: plugin_sdk.messenger.channel:bridge",
            status_code=403,
            details={
                "plugin_id": plugin_id,
                "permission": MESSENGER_CHANNEL_BRIDGE_PERMISSION,
                "store_readable": bool(read_ok),
            },
        )
    return plugin_id


async def handle_messenger_inbound(ctx: RpcContext, request: dict[str, object]) -> object:
    del ctx
    plugin_id = await _require_bridge_permission(request)
    bridge = await _resolve_bridge()
    raw_payload = request.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
    return await bridge.handle_inbound(plugin_id, payload)


async def handle_messenger_outbound_pull(ctx: RpcContext, request: dict[str, object]) -> object:
    del ctx
    plugin_id = await _require_bridge_permission(request)
    bridge = await _resolve_bridge()
    raw_payload = request.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
    return await bridge.pull_outbound(plugin_id, payload)


async def handle_messenger_outbound_ack(ctx: RpcContext, request: dict[str, object]) -> object:
    del ctx
    plugin_id = await _require_bridge_permission(request)
    bridge = await _resolve_bridge()
    raw_payload = request.get("payload")
    payload = dict(raw_payload) if isinstance(raw_payload, dict) else {}
    return await bridge.ack_outbound(plugin_id, payload)


async def push_messenger_outbound(plugin_id: str, payload: dict[str, Any]) -> bool | None:
    """Best-effort ZMQ downlink push of a queued ``MESSENGER_OUTBOUND`` item.

    Return values:
        ``True``: frame handed to the plugin downlink sender before timeout.
        ``False``: definitively not dispatched (plugin offline, missing sender,
            or missing bridge capability) — safe to release the initial outbox lease.
        ``None``: uncertain transport outcome (timeout or error after invoking
            ``sender(frame)``) — keep the initial lease held so ``PULL`` does not
            immediately duplicate an in-flight frame.
    """
    clean_id = str(plugin_id or "").strip()
    if not clean_id:
        return False
    granted, read_ok = await asyncio.to_thread(granted_capabilities, clean_id)
    if not read_ok or MESSENGER_CHANNEL_BRIDGE_PERMISSION not in granted:
        logger.debug(
            "Messenger downlink push refused for plugin=%s (store_readable=%s)",
            clean_id,
            bool(read_ok),
        )
        return False
    sender = state.get_downlink_sender(clean_id)
    if sender is None:
        return False
    frame = {
        "type": "MESSENGER_OUTBOUND",
        "payload": dict(payload),
    }
    try:
        await asyncio.wait_for(sender(frame), timeout=_DOWNLINK_PUSH_TIMEOUT_SECONDS)
        return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 - outbox lease expiry handles uncertain delivery
        logger.debug(
            "Messenger downlink push uncertain for plugin=%s (exc_type=%s)",
            clean_id,
            type(exc).__name__,
        )
        return None
