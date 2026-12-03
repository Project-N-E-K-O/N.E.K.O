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
"""Console management routes for external messenger channels, pairing, and share:no."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException


def _default_refuse(status: int, code: str, **more: Any) -> HTTPException:
    return HTTPException(status, {"code": code, **more})


def register_messenger_console_routes(
    router: APIRouter,
    get_host: Callable[[], Awaitable[Any]],
    *,
    character: Callable[[], Awaitable[str | None]] | None = None,
    refuse: Callable[..., HTTPException] = _default_refuse,
) -> None:
    """Attach ``/messenger/...`` management routes onto the console router."""

    @router.get("/messenger/overview")
    async def get_messenger_overview() -> dict[str, Any]:
        """Return owner bindings, plugin bindings, channel policies, rejections, pairing codes, and outbox stats."""
        host = await get_host()
        data = await host.channel_adapter.overview()
        return {"success": True, **data}

    @router.post("/messenger/plugin-bindings")
    async def bind_messenger_plugin(payload: dict[str, Any]) -> dict[str, Any]:
        """Bind one bridge plugin 1:1 to a platform identifier."""
        body = payload or {}
        plugin_id = str(body.get("plugin_id") or "").strip()
        platform = str(body.get("platform") or "").strip()
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise refuse(400, "bad_flag", field="enabled")
        host = await get_host()
        try:
            binding = await host.channel_adapter.bind_plugin_platform(
                plugin_id, platform, enabled=enabled
            )
        except ValueError as exc:
            msg = str(exc)
            if msg.startswith("platform_already_bound:"):
                raise refuse(409, "platform_already_bound", owner_plugin=msg.split(":", 1)[1]) from None
            raise refuse(400, "bad_plugin_binding") from None
        return {"success": True, "binding": binding}

    @router.delete("/messenger/plugin-bindings/{plugin_id}")
    async def unbind_messenger_plugin(plugin_id: str) -> dict[str, Any]:
        """Remove a plugin <-> platform binding."""
        host = await get_host()
        removed = await host.channel_adapter.unbind_plugin_platform(plugin_id)
        return {"success": True, "removed": bool(removed)}

    @router.post("/messenger/channels/policy")
    async def set_messenger_channel_policy(payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update authorization and response mode for an external channel."""
        body = payload or {}
        platform = str(body.get("platform") or "").strip()
        external_chat_id = str(body.get("external_chat_id") or "").strip()
        chat_type = str(body.get("chat_type") or "group").strip().lower()
        lanlan_name = str(body.get("lanlan_name") or "").strip()
        if not lanlan_name and character is not None:
            resolved = await character()
            lanlan_name = str(resolved or "").strip()
        authorized = body.get("authorized", True)
        if not isinstance(authorized, bool):
            raise refuse(400, "bad_flag", field="authorized")
        expand_cross_group = body.get("expand_cross_group", False)
        if not isinstance(expand_cross_group, bool):
            raise refuse(400, "bad_flag", field="expand_cross_group")
        respond_mode = str(body.get("respond_mode") or "mention_only").strip().lower()
        display_name = str(body.get("display_name") or "").strip()
        host = await get_host()
        try:
            channel = await host.channel_adapter.set_channel_policy(
                platform=platform,
                external_chat_id=external_chat_id,
                chat_type=chat_type,
                lanlan_name=lanlan_name,
                authorized=authorized,
                respond_mode=respond_mode,
                display_name=display_name,
                expand_cross_group=expand_cross_group,
            )
        except ValueError as exc:
            code = "bad_respond_mode" if "respond_mode" in str(exc) else "bad_channel_policy"
            raise refuse(400, code) from None
        return {"success": True, "channel": channel}

    @router.delete("/messenger/channels/policy")
    async def delete_messenger_channel_policy(platform: str, external_chat_id: str) -> dict[str, Any]:
        """Delete an external channel policy row."""
        host = await get_host()
        removed = await host.channel_adapter.delete_channel_policy(platform, external_chat_id)
        return {"success": True, "removed": bool(removed)}

    @router.post("/messenger/pairing/start")
    async def start_messenger_pairing() -> dict[str, Any]:
        """Issue a fresh 6-digit pairing code (10 minute TTL) for external owner verification."""
        host = await get_host()
        pairing = await host.channel_adapter.start_pairing_code()
        return {"success": True, "pairing": pairing}

    @router.post("/messenger/pairing/{code}/confirm")
    async def confirm_messenger_pairing(code: str) -> dict[str, Any]:
        """Confirm a claimed pairing code and persist the owner binding in ``trust_store``."""
        host = await get_host()
        try:
            confirmed = await host.channel_adapter.confirm_pairing_code(code)
        except ValueError:
            raise refuse(409, "pairing_not_claimed") from None
        except RuntimeError:
            raise refuse(503, "owner_bind_failed") from None
        return {"success": True, "confirmed": confirmed}

    @router.post("/messenger/pairing/{code}/reject")
    async def reject_messenger_pairing(code: str) -> dict[str, Any]:
        """Reject an open or claimed pairing code."""
        host = await get_host()
        rejected = await host.channel_adapter.reject_pairing_code(code)
        return {"success": True, "rejected": bool(rejected)}

    @router.post("/messenger/owner/unbind")
    async def unbind_messenger_owner(payload: dict[str, Any]) -> dict[str, Any]:
        """Detach a bound external account from the persisted owner entity."""
        body = payload or {}
        account_id = str(body.get("account_id") or "").strip()
        if not account_id:
            raise refuse(400, "bad_account_id")
        host = await get_host()
        result = await host.memory_bridge.unbind_owner_account(account_id)
        already_unbound = (
            isinstance(result, dict)
            and result.get("changed") is False
            and result.get("is_owner") is False
            and "status_code" not in result
            and "reason" not in result
        )
        if not (isinstance(result, dict) and (result.get("persisted") or already_unbound)):
            raise refuse(503, "owner_unbind_failed")
        await host.channel_adapter.expire_outbox_for_owner_unbind(account_id)
        return {"success": True, "result": result}

    @router.post("/messenger/share-no")
    async def set_messenger_share_no(payload: dict[str, Any]) -> dict[str, Any]:
        """Toggle cross-group sharing blocklist (``share: no``) for an entity key."""
        body = payload or {}
        entity_key = str(body.get("entity_key") or "").strip()
        blocked = body.get("blocked", True)
        if not isinstance(blocked, bool):
            raise refuse(400, "bad_flag", field="blocked")
        platform = str(body.get("platform") or "").strip()
        reason = str(body.get("reason") or "").strip()
        host = await get_host()
        try:
            entry = await host.channel_adapter.set_share_no(
                entity_key, blocked=blocked, platform=platform, reason=reason
            )
        except ValueError:
            raise refuse(400, "bad_entity_key") from None
        return {"success": True, "entry": entry}
