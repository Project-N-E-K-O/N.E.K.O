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

import math
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, HTTPException


def _default_refuse(status: int, code: str, **more: Any) -> HTTPException:
    return HTTPException(status, {"code": code, **more})


def _parse_finite_float(
    raw: Any,
    *,
    field: str,
    refuse: Callable[..., HTTPException],
) -> float:
    """Convert JSON numeric input to a finite float, mapping overflow/non-finite to 400."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise refuse(400, "bad_number", field=field)
    try:
        value = float(raw)
    except (TypeError, ValueError, OverflowError):
        raise refuse(400, "bad_number", field=field) from None
    if not math.isfinite(value):
        raise refuse(400, "bad_number", field=field)
    return value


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
        character_name = str(body.get("lanlan_name") or "").strip()
        if not character_name and character is not None:
            resolved = await character()
            character_name = str(resolved or "").strip()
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
                lanlan_name=character_name,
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

    # ------------------------------------------------------------------
    # Composable governance, 1A Settings-only remote unlocks, limits, Q<id>
    # ------------------------------------------------------------------

    @router.get("/messenger/governance")
    async def get_messenger_governance() -> dict[str, Any]:
        """Return governance policies, budget rules, remote unlocks, limits, approvals, and audit log."""
        host = await get_host()
        data = await host.governance.overview()
        return {"success": True, **data}

    @router.post("/messenger/governance/policies")
    async def upsert_messenger_policy(payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update a composable governance policy ``R<id>`` from local Console UI."""
        body = payload or {}
        scope_kind = str(body.get("scope_kind") or "all").strip().lower()
        scope_value = str(body.get("scope_value") or "").strip()
        action_pattern = str(body.get("action_pattern") or "").strip()
        mode = str(body.get("mode") or "").strip().lower()
        policy_id = str(body.get("policy_id") or "").strip()
        raw_expires = body.get("expires_at")
        expires_at: float | None = None
        if raw_expires is not None:
            expires_at = _parse_finite_float(raw_expires, field="expires_at", refuse=refuse)
        host = await get_host()
        try:
            policy = await host.governance.upsert_policy(
                scope_kind=scope_kind,
                scope_value=scope_value,
                action_pattern=action_pattern,
                mode=mode,
                policy_id=policy_id,
                evidence_ref="desktop_ui",
                evidence_excerpt=str(body.get("reason") or "Local console policy update")[:200],
                created_by="desktop_ui",
                expires_at=expires_at,
            )
        except ValueError as exc:
            raise refuse(400, "bad_governance_policy", detail=str(exc)) from None
        return {"success": True, "policy": policy}

    @router.delete("/messenger/governance/policies/{policy_id}")
    async def delete_messenger_policy(policy_id: str) -> dict[str, Any]:
        """Delete a governance policy ``R<id>``."""
        host = await get_host()
        removed = await host.governance.delete_policy(policy_id, actor="desktop_ui")
        return {"success": True, "removed": bool(removed)}

    @router.post("/messenger/governance/budgets")
    async def upsert_messenger_budget(payload: dict[str, Any]) -> dict[str, Any]:
        """Create or update an external-channel budget rule ``B<id>`` from local Console UI."""
        body = payload or {}
        scope_kind = str(body.get("scope_kind") or "all").strip().lower()
        scope_value = str(body.get("scope_value") or "").strip()
        actor_key = str(body.get("actor_key") or "").strip()
        dimension = str(body.get("dimension") or "").strip().lower()
        period = str(body.get("period") or "daily").strip().lower()
        limit_value = _parse_finite_float(body.get("limit_value"), field="limit_value", refuse=refuse)
        rule_id = str(body.get("rule_id") or "").strip()
        host = await get_host()
        try:
            rule = await host.governance.upsert_budget_rule(
                scope_kind=scope_kind,
                scope_value=scope_value,
                actor_key=actor_key,
                dimension=dimension,
                period=period,
                limit_value=limit_value,
                rule_id=rule_id,
                evidence_ref="desktop_ui",
                evidence_excerpt=str(body.get("reason") or "Local console budget update")[:200],
                created_by="desktop_ui",
            )
        except ValueError as exc:
            raise refuse(400, "bad_budget_rule", detail=str(exc)) from None
        return {"success": True, "budget": rule}

    @router.delete("/messenger/governance/budgets/{rule_id}")
    async def delete_messenger_budget(rule_id: str) -> dict[str, Any]:
        """Delete an external-channel budget rule ``B<id>``."""
        host = await get_host()
        removed = await host.governance.delete_budget_rule(rule_id, actor="desktop_ui")
        return {"success": True, "removed": bool(removed)}

    @router.get("/messenger/remote-unlocks")
    async def list_messenger_remote_unlocks() -> dict[str, Any]:
        """List all 12 ultra-high-risk categories and their local-Settings remote unlock state."""
        host = await get_host()
        unlocks = await host.governance.list_remote_unlocks()
        return {"success": True, "unlocks": unlocks}

    @router.post("/messenger/remote-unlocks")
    async def set_messenger_remote_unlock(payload: dict[str, Any]) -> dict[str, Any]:
        """Toggle remote approval unlock for one 1A ultra-high-risk category (local Settings UI only)."""
        body = payload or {}
        category = str(body.get("category") or "").strip().lower()
        enabled = body.get("enabled", True)
        if not isinstance(enabled, bool):
            raise refuse(400, "bad_flag", field="enabled")
        raw_hours = body.get("duration_hours")
        duration_hours: float | None = None
        if raw_hours is not None:
            duration_hours = _parse_finite_float(raw_hours, field="duration_hours", refuse=refuse)
        reason = str(body.get("reason") or "").strip()
        host = await get_host()
        try:
            entry = await host.governance.set_remote_unlock(
                category,
                enabled=enabled,
                duration_hours=duration_hours,
                reason=reason,
                unlocked_by="desktop_ui",
            )
        except ValueError as exc:
            raise refuse(400, "bad_remote_unlock", detail=str(exc)) from None
        unlocks = await host.governance.list_remote_unlocks()
        return {"success": True, "entry": entry, "unlocks": unlocks}

    @router.delete("/messenger/remote-unlocks/{category}")
    async def revoke_messenger_remote_unlock(category: str) -> dict[str, Any]:
        """Revoke one active 1A remote unlock category immediately."""
        host = await get_host()
        try:
            entry = await host.governance.set_remote_unlock(
                category,
                enabled=False,
                unlocked_by="desktop_ui",
            )
        except ValueError as exc:
            raise refuse(400, "bad_remote_unlock", detail=str(exc)) from None
        unlocks = await host.governance.list_remote_unlocks()
        return {"success": True, "entry": entry, "unlocks": unlocks}

    @router.post("/messenger/remote-unlocks/revoke-all")
    async def revoke_all_messenger_remote_unlocks() -> dict[str, Any]:
        """Immediately revoke all active 1A remote unlocks (one-click Settings reset)."""
        host = await get_host()
        removed = await host.governance.revoke_all_remote_unlocks()
        unlocks = await host.governance.list_remote_unlocks()
        return {"success": True, "revoked": removed, "unlocks": unlocks}

    @router.get("/messenger/limits")
    async def get_messenger_limits(scope: str = "global") -> dict[str, Any]:
        """Return unified numeric limits and active bonuses for ``scope``."""
        host = await get_host()
        snapshot = await host.governance.get_limit_snapshot(scope_key=scope)
        return {"success": True, **snapshot}

    @router.post("/messenger/limits/bonus")
    async def add_messenger_limit_bonus(payload: dict[str, Any]) -> dict[str, Any]:
        """Apply a positive or negative temporary ``limit_bonuses`` delta from local Console UI."""
        body = payload or {}
        limit_key = str(body.get("limit_key") or "").strip()
        scope_key = str(body.get("scope_key") or "global").strip() or "global"
        delta_val = _parse_finite_float(body.get("delta"), field="delta", refuse=refuse)
        raw_hours = body.get("duration_hours")
        duration_hours: float | None = None
        if raw_hours is not None:
            duration_hours = _parse_finite_float(raw_hours, field="duration_hours", refuse=refuse)
        reason = str(body.get("reason") or "").strip()
        host = await get_host()
        try:
            bonus = await host.governance.apply_limit_bonus(
                limit_key=limit_key,
                delta=delta_val,
                scope_key=scope_key,
                duration_hours=duration_hours,
                reason=reason,
                evidence_ref="desktop_ui",
                granted_by="desktop_ui",
            )
        except ValueError as exc:
            raise refuse(400, "bad_limit_bonus", detail=str(exc)) from None
        return {"success": True, "bonus": bonus}

    @router.get("/messenger/approvals")
    async def list_messenger_approvals(status: str | None = None, limit: int = 50) -> dict[str, Any]:
        """List unified ``Q<id>`` approval requests."""
        host = await get_host()
        approvals = await host.governance.list_approvals(status=status, limit=limit)
        return {"success": True, "approvals": approvals}

    @router.post("/messenger/approvals/{approval_id}/resolve")
    async def resolve_messenger_approval(approval_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Resolve a pending ``Q<id>`` approval from local Console UI via single-use CAS."""
        body = payload or {}
        choice = str(body.get("choice") or body.get("decision") or "").strip()
        note = str(body.get("note") or "").strip()
        if not choice:
            raise refuse(400, "bad_text", field="choice")
        if len(note) > 300:
            raise refuse(400, "bad_text", field="note")
        host = await get_host()
        from nekopower.host.governance import ApprovalValidationConflictError

        try:
            resolved = await host.governance.resolve_approval_desktop(
                approval_id,
                choice,
                note=note,
                decided_by="desktop_ui",
                raise_on_validation_conflict=True,
            )
        except ValueError:
            raise refuse(400, "bad_text", field="choice") from None
        except ApprovalValidationConflictError as exc:
            raise refuse(409, "approval_conflict", reason=exc.reason) from None
        if resolved is None:
            raise refuse(409, "not_taken")
        return {"success": True, "approval": resolved}

    @router.get("/messenger/audit")
    async def list_messenger_audit(limit: int = 100) -> dict[str, Any]:
        """List recent governance audit records newest-first."""
        host = await get_host()
        audit = await host.governance.list_audit(limit=limit)
        return {"success": True, "audit": audit}
