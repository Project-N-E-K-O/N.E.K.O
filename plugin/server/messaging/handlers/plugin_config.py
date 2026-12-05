from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Callable, Coroutine, Mapping
from datetime import datetime, timezone
from typing import Any

from plugin.core.rpc import RpcContext, RpcRemoteError, owns_deadline
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.config import ConfigCommandService, ConfigQueryService
from plugin.server.application.config import command_service as _command_service_mod
from plugin.server.application.config.query_service import (
    _from_http_exception,
    _normalize_payload,
)
from plugin.server.domain import RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_fingerprint import fingerprint_config
from plugin.server.infrastructure.config_locking import get_plugin_update_lock
from plugin.server.infrastructure.config_queries import load_plugin_config
from plugin.server.infrastructure.config_resolver import resolve_plugin_config
from plugin.server.infrastructure.config_storage import (
    ConfigCommitCancelled,
    ConfigCommitGuard,
)
from fastapi import HTTPException

logger = get_logger("server.messaging.handlers.plugin_config")
config_query_service = ConfigQueryService()
config_command_service = ConfigCommandService()
_DEFAULT_GET_PLUGIN_CONFIG = ConfigQueryService.get_plugin_config
_DEFAULT_UPDATE_PLUGIN_CONFIG = ConfigCommandService.update_plugin_config
_DEFAULT_REPLACE_PLUGIN_CONFIG = ConfigCommandService.replace_plugin_config
_DEFAULT_UPSERT_PROFILE_CONFIG = ConfigCommandService.upsert_plugin_profile_config
_DEFAULT_DELETE_PROFILE_CONFIG = ConfigCommandService.delete_plugin_profile_config
_DEFAULT_SET_ACTIVE_PROFILE = ConfigCommandService.set_plugin_active_profile
_UNSET_HOST = object()
_CONFIG_WRITE_PERSIST_BUDGET_SECONDS = 4.0
# Leave time for the timeout error reply to reach the caller before its deadline.
_CONFIG_WRITE_RESPONSE_GRACE_SECONDS = 0.25


def _get_live_host_sync(plugin_id: str) -> object | None:
    with state.acquire_plugin_hosts_read_lock():
        return state.plugin_hosts.get(plugin_id)


def _commit_host_config_revision_locked_sync(
    plugin_id: str,
    *,
    expected_host: object = _UNSET_HOST,
) -> tuple[int | None, dict[str, object], str]:
    """Caller must already hold ``get_plugin_update_lock(plugin_id)``."""
    resolved = resolve_plugin_config(
        plugin_id,
        include_effective_config=True,
        validate_schema=False,
    )
    eff_obj = resolved.get("effective_config")
    full_config = copy.deepcopy(dict(eff_obj)) if isinstance(eff_obj, Mapping) else {}
    fp_obj = resolved.get("config_fingerprint")
    fingerprint = (
        fp_obj
        if isinstance(fp_obj, str) and fp_obj
        else fingerprint_config(full_config)
    )

    host = _get_live_host_sync(plugin_id)
    host_matches = (
        host is not None
        if expected_host is _UNSET_HOST
        else (host is not None and host is expected_host)
    )
    if host_matches:
        host._live_config = None  # type: ignore[attr-defined]
        next_rev = int(getattr(host, "_config_rev", 0) or 0) + 1
        host._config_rev = next_rev  # type: ignore[attr-defined]
        host.applied_config_fingerprint = fingerprint  # type: ignore[attr-defined]
        host.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()  # type: ignore[attr-defined]
        return next_rev, full_config, fingerprint
    return None, full_config, fingerprint


def _commit_host_config_revision_sync(
    plugin_id: str,
    *,
    expected_host: object = _UNSET_HOST,
) -> tuple[int | None, dict[str, object], str]:
    """Under per-plugin lock, resolve full effective config, bump ``host._config_rev``,
    clear temporary ``_live_config``, and advance ``host.applied_config_fingerprint``.
    """
    with get_plugin_update_lock(plugin_id):
        return _commit_host_config_revision_locked_sync(
            plugin_id,
            expected_host=expected_host,
        )


def _read_host_live_config_sync(plugin_id: str) -> tuple[int | None, dict[str, object] | None]:
    """Return ``(host._config_rev, host._live_config copy)`` under the per-plugin lock."""
    with get_plugin_update_lock(plugin_id):
        host = _get_live_host_sync(plugin_id)
        if host is None:
            return None, None
        rev = int(getattr(host, "_config_rev", 0) or 0)
        if rev <= 0:
            rev = 1
            host._config_rev = rev  # type: ignore[attr-defined]
        live = getattr(host, "_live_config", None)
        return rev, (copy.deepcopy(live) if isinstance(live, dict) else None)


def _read_host_or_disk_config_sync(plugin_id: str) -> dict[str, object]:
    """Read live config or disk fallback under a single per-plugin lock scope."""
    with get_plugin_update_lock(plugin_id):
        host = _get_live_host_sync(plugin_id)
        rev: int | None = None
        if host is not None:
            rev = int(getattr(host, "_config_rev", 0) or 0)
            if rev <= 0:
                rev = 1
                host._config_rev = rev  # type: ignore[attr-defined]
            live = getattr(host, "_live_config", None)
            if isinstance(live, dict):
                live_copy = copy.deepcopy(live)
                return {
                    "plugin_id": plugin_id,
                    "config": live_copy,
                    "config_rev": rev,
                    "config_fingerprint": fingerprint_config(live_copy),
                }

        try:
            payload = _normalize_payload(
                load_plugin_config(plugin_id),
                context="load_plugin_config",
            )
        except HTTPException as exc:
            raise _from_http_exception(
                exc,
                code="PLUGIN_CONFIG_QUERY_FAILED",
                fallback_message="Failed to load plugin config",
            ) from exc
        except RUNTIME_ERRORS as exc:
            logger.error(
                "get_plugin_config failed: plugin_id={}, err_type={}, err={}",
                plugin_id,
                type(exc).__name__,
                str(exc),
            )
            raise ServerDomainError(
                code="PLUGIN_CONFIG_QUERY_FAILED",
                message="Failed to load plugin config",
                status_code=500,
                details={"plugin_id": plugin_id, "error_type": type(exc).__name__},
            ) from exc

        if rev is not None:
            payload = dict(payload)
            payload["config_rev"] = rev
        return payload


def _has_custom_config_query_handler() -> bool:
    return (
        type(config_query_service) is not ConfigQueryService
        or "get_plugin_config" in getattr(config_query_service, "__dict__", {})
        or ConfigQueryService.get_plugin_config is not _DEFAULT_GET_PLUGIN_CONFIG
    )


def _consume_config_write_task(task: asyncio.Task[dict[str, object]]) -> None:
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


async def _persist_before_request_deadline(
    *,
    request_deadline: float,
    persist: Callable[[ConfigCommitGuard], Coroutine[Any, Any, dict[str, object]]],
) -> dict[str, object] | None:
    now = time.monotonic()
    remaining = max(0.0, request_deadline - now)
    response_grace = min(_CONFIG_WRITE_RESPONSE_GRACE_SECONDS, remaining * 0.2)
    commit_deadline = min(
        request_deadline - response_grace, now + _CONFIG_WRITE_PERSIST_BUDGET_SECONDS
    )
    persist_budget = commit_deadline - now
    if persist_budget <= 0:
        return None
    commit_guard = ConfigCommitGuard(deadline=commit_deadline)
    task = asyncio.create_task(persist(commit_guard))
    try:
        return await asyncio.wait_for(asyncio.shield(task), timeout=persist_budget)
    except asyncio.CancelledError:
        cancelled = commit_guard.cancel_if_pending()
        if cancelled:
            task.add_done_callback(_consume_config_write_task)
        else:
            await asyncio.shield(task)
        raise
    except ConfigCommitCancelled:
        return None
    except TimeoutError:
        cancelled = commit_guard.cancel_if_pending()
        if not cancelled:
            return await task
        task.add_done_callback(_consume_config_write_task)
        return None


_DEFAULT_PERSIST_HELPER = _persist_before_request_deadline


def _has_custom_config_command_handler(method_name: str, default_method: object) -> bool:
    return (
        type(config_command_service) is not ConfigCommandService
        or method_name in getattr(config_command_service, "__dict__", {})
        or getattr(ConfigCommandService, method_name, None) is not default_method
        or _persist_before_request_deadline is not _DEFAULT_PERSIST_HELPER
    )


def _run_sync_command_op(
    *,
    plugin_id: str,
    op_name: str,
    error_code: str,
    fallback_message: str,
    log_label: str,
    action: Callable[[], object],
    extra_details: Mapping[str, object] | None = None,
) -> dict[str, object]:
    try:
        return _normalize_payload(action(), context=op_name)
    except ConfigCommitCancelled:
        raise
    except HTTPException as exc:
        raise _from_http_exception(
            exc,
            code=error_code,
            fallback_message=fallback_message,
        ) from exc
    except RUNTIME_ERRORS as exc:
        logger.error(
            "{} failed: plugin_id={}, err_type={}, err={}",
            log_label,
            plugin_id,
            type(exc).__name__,
            str(exc),
        )
        details: dict[str, object] = {
            "plugin_id": plugin_id,
            "error_type": type(exc).__name__,
        }
        if extra_details:
            details.update(extra_details)
        raise ServerDomainError(
            code=error_code,
            message=fallback_message,
            status_code=500,
            details=details,
        ) from exc


async def _persist_and_commit_mutation(
    *,
    ctx: RpcContext,
    plugin_id: str,
    method_name: str,
    default_method: object,
    async_persist: Callable[[ConfigCommitGuard], Coroutine[Any, Any, dict[str, object]]],
    sync_persist: Callable[[ConfigCommitGuard], dict[str, object]],
    should_commit: Callable[[dict[str, object]], bool],
    timeout_message: str,
    timeout_log_op: str,
    include_config_key: bool = False,
) -> dict[str, object]:
    captured_host = await asyncio.to_thread(_get_live_host_sync, plugin_id)
    if _has_custom_config_command_handler(method_name, default_method):
        payload = await _persist_before_request_deadline(
            request_deadline=ctx.deadline,
            persist=async_persist,
        )
        if payload is None:
            logger.warning(
                "{} persistence cancelled before request deadline: plugin_id={}, req_id={}",
                timeout_log_op,
                plugin_id,
                ctx.request_id,
            )
            raise RpcRemoteError(
                {"code": "PERSISTENCE_TIMEOUT", "message": timeout_message}
            )
        if not should_commit(payload):
            return payload
        rev, full_config, fingerprint = await asyncio.to_thread(
            _commit_host_config_revision_sync,
            plugin_id,
            expected_host=captured_host,
        )
    else:
        def _locked_persist_and_commit(commit_guard: ConfigCommitGuard) -> dict[str, object]:
            with get_plugin_update_lock(plugin_id):
                persisted = sync_persist(commit_guard)
                if not should_commit(persisted):
                    return {"payload": persisted, "committed": False}
                rev_val, full_cfg_val, fp_val = _commit_host_config_revision_locked_sync(
                    plugin_id,
                    expected_host=captured_host,
                )
                return {
                    "payload": persisted,
                    "committed": True,
                    "rev": rev_val,
                    "full_config": full_cfg_val,
                    "fingerprint": fp_val,
                }

        result = await _persist_before_request_deadline(
            request_deadline=ctx.deadline,
            persist=lambda commit_guard: asyncio.to_thread(
                _locked_persist_and_commit, commit_guard
            ),
        )
        if result is None:
            logger.warning(
                "{} persistence cancelled before request deadline: plugin_id={}, req_id={}",
                timeout_log_op,
                plugin_id,
                ctx.request_id,
            )
            raise RpcRemoteError(
                {"code": "PERSISTENCE_TIMEOUT", "message": timeout_message}
            )
        persisted_obj = result["payload"]
        assert isinstance(persisted_obj, dict)
        if not result.get("committed"):
            return persisted_obj
        payload = persisted_obj
        rev = result["rev"]  # type: ignore[assignment]
        full_config = result["full_config"]  # type: ignore[assignment]
        fingerprint = result["fingerprint"]  # type: ignore[assignment]

    response = dict(payload)
    if include_config_key:
        response["config"] = full_config
    response["full_config"] = full_config
    response["config_fingerprint"] = fingerprint
    response["fingerprint"] = fingerprint
    if rev is not None:
        response["config_rev"] = rev
    return response


def _resolve_target_plugin_id(
    *, request: Mapping[str, object], from_plugin: str
) -> str:
    target_plugin_id_obj = request.get("plugin_id")
    if target_plugin_id_obj is None:
        return from_plugin
    if not isinstance(target_plugin_id_obj, str) or not target_plugin_id_obj.strip():
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="Invalid plugin_id",
            status_code=400,
            details={},
        )
    return target_plugin_id_obj.strip()


def _normalize_updates_payload(value: object) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="Invalid updates: must be a dict",
            status_code=400,
            details={},
        )
    normalized: dict[str, object] = {}
    for key_obj, item in value.items():
        if not isinstance(key_obj, str):
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="Invalid updates: keys must be strings",
                status_code=400,
                details={},
            )
        normalized[key_obj] = item
    return normalized


def _normalize_profile_name(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="Invalid profile_name",
            status_code=400,
            details={},
        )
    normalized = value.strip()
    if "/" in normalized or "\\" in normalized or "\x00" in normalized or normalized in {".", ".."}:
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="Invalid profile_name",
            status_code=400,
            details={},
        )
    return normalized


def _ensure_own_plugin_scope(
    *,
    from_plugin: str,
    target_plugin_id: str,
    message: str = "Permission denied: can only access own config",
) -> None:
    if target_plugin_id != from_plugin:
        raise ServerDomainError(
            code="PERMISSION_DENIED", message=message, status_code=403, details={}
        )


def _own_target_plugin_id(
    ctx: RpcContext,
    request: Mapping[str, object],
    message: str = "Permission denied: can only access own config",
) -> str:
    target_plugin_id = _resolve_target_plugin_id(
        request=request, from_plugin=ctx.from_plugin
    )
    _ensure_own_plugin_scope(
        from_plugin=ctx.from_plugin, target_plugin_id=target_plugin_id, message=message
    )
    return target_plugin_id


async def handle_plugin_config_get(ctx: RpcContext, request: dict[str, object]) -> object:
    target_plugin_id = _own_target_plugin_id(ctx, request)
    if not _has_custom_config_query_handler():
        return await asyncio.to_thread(_read_host_or_disk_config_sync, target_plugin_id)

    for _ in range(4):
        rev_before, live_config = await asyncio.to_thread(
            _read_host_live_config_sync, target_plugin_id
        )
        if live_config is not None:
            return {
                "plugin_id": target_plugin_id,
                "config": live_config,
                "config_rev": rev_before,
                "config_fingerprint": fingerprint_config(live_config),
            }
        payload = await config_query_service.get_plugin_config(plugin_id=target_plugin_id)
        rev_after, live_after = await asyncio.to_thread(
            _read_host_live_config_sync, target_plugin_id
        )
        if live_after is not None:
            return {
                "plugin_id": target_plugin_id,
                "config": live_after,
                "config_rev": rev_after,
                "config_fingerprint": fingerprint_config(live_after),
            }
        if rev_after == rev_before:
            if rev_after is not None and isinstance(payload, dict):
                payload = dict(payload)
                payload["config_rev"] = rev_after
            return payload

    if rev_after is not None and isinstance(payload, dict):
        payload = dict(payload)
        payload["config_rev"] = rev_after
    return payload


async def handle_plugin_config_base_get(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(ctx, request)
    return await config_query_service.get_plugin_base_config(plugin_id=target_plugin_id)


async def handle_plugin_config_profiles_get(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(ctx, request)
    return await config_query_service.get_plugin_profiles_state(
        plugin_id=target_plugin_id
    )


async def handle_plugin_config_profile_get(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(ctx, request)
    profile_name = _normalize_profile_name(request.get("profile_name"))
    payload = await config_query_service.get_plugin_profile_config(
        plugin_id=target_plugin_id, profile_name=profile_name
    )
    return payload


async def handle_plugin_config_effective_get(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(ctx, request)
    raw_profile_name = request.get("profile_name")
    profile_name: str | None
    if raw_profile_name is None:
        return await handle_plugin_config_get(ctx, request)
    profile_name = _normalize_profile_name(raw_profile_name)
    payload = await config_query_service.get_plugin_effective_config(
        plugin_id=target_plugin_id, profile_name=profile_name
    )
    return payload


@owns_deadline
async def handle_plugin_config_update(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(
        ctx, request, "Permission denied: can only update own config"
    )
    updates = _normalize_updates_payload(request.get("updates"))
    return await _persist_and_commit_mutation(
        ctx=ctx,
        plugin_id=target_plugin_id,
        method_name="update_plugin_config",
        default_method=_DEFAULT_UPDATE_PLUGIN_CONFIG,
        async_persist=lambda commit_guard: config_command_service.update_plugin_config(
            plugin_id=target_plugin_id, updates=updates, commit_guard=commit_guard
        ),
        sync_persist=lambda commit_guard: _run_sync_command_op(
            plugin_id=target_plugin_id,
            op_name="update_plugin_config",
            error_code="PLUGIN_CONFIG_UPDATE_FAILED",
            fallback_message="Failed to update plugin config",
            log_label="update_plugin_config",
            action=lambda: _command_service_mod.infrastructure_update_plugin_config(
                target_plugin_id,
                _command_service_mod._normalize_config_updates(updates),
                commit_guard=commit_guard,
            ),
        ),
        should_commit=lambda _payload: True,
        timeout_message="Config persistence timed out; update was not applied",
        timeout_log_op="PLUGIN_CONFIG_UPDATE",
        include_config_key=True,
    )


@owns_deadline
async def handle_plugin_config_replace(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(
        ctx, request, "Permission denied: can only replace own config"
    )
    config = _normalize_updates_payload(request.get("config"))
    return await _persist_and_commit_mutation(
        ctx=ctx,
        plugin_id=target_plugin_id,
        method_name="replace_plugin_config",
        default_method=_DEFAULT_REPLACE_PLUGIN_CONFIG,
        async_persist=lambda commit_guard: config_command_service.replace_plugin_config(
            plugin_id=target_plugin_id, config=config, commit_guard=commit_guard
        ),
        sync_persist=lambda commit_guard: _run_sync_command_op(
            plugin_id=target_plugin_id,
            op_name="replace_plugin_config",
            error_code="PLUGIN_CONFIG_REPLACE_FAILED",
            fallback_message="Failed to replace plugin config",
            log_label="replace_plugin_config",
            action=lambda: _command_service_mod.infrastructure_replace_plugin_config(
                target_plugin_id,
                _command_service_mod._normalize_config_updates(config),
                commit_guard=commit_guard,
            ),
        ),
        should_commit=lambda _payload: True,
        timeout_message="Config persistence timed out; replacement was not applied",
        timeout_log_op="PLUGIN_CONFIG_REPLACE",
        include_config_key=True,
    )


@owns_deadline
async def handle_plugin_config_profile_upsert(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(
        ctx, request, "Permission denied: can only update own config profile"
    )
    profile_name = _normalize_profile_name(request.get("profile_name"))
    config = _normalize_updates_payload(request.get("config"))
    make_active = request.get("make_active")
    return await _persist_and_commit_mutation(
        ctx=ctx,
        plugin_id=target_plugin_id,
        method_name="upsert_plugin_profile_config",
        default_method=_DEFAULT_UPSERT_PROFILE_CONFIG,
        async_persist=lambda commit_guard: config_command_service.upsert_plugin_profile_config(
            plugin_id=target_plugin_id,
            profile_name=profile_name,
            config=config,
            make_active=make_active,
            commit_guard=commit_guard,
        ),
        sync_persist=lambda commit_guard: _run_sync_command_op(
            plugin_id=target_plugin_id,
            op_name="upsert_plugin_profile_config",
            error_code="PLUGIN_PROFILE_UPSERT_FAILED",
            fallback_message="Failed to upsert plugin profile config",
            log_label="upsert_plugin_profile_config",
            extra_details={"profile_name": profile_name},
            action=lambda: _command_service_mod.infrastructure_upsert_profile_config(
                plugin_id=target_plugin_id,
                profile_name=_command_service_mod._normalize_profile_name(profile_name),
                config=_command_service_mod._normalize_config_updates(config),
                make_active=_command_service_mod._normalize_make_active(make_active),
                commit_guard=commit_guard,
            ),
        ),
        should_commit=lambda payload: (
            payload.get("affected_active")
            if isinstance(payload.get("affected_active"), bool)
            else bool(make_active)
        ),
        timeout_message="Config profile persistence timed out; upsert was not applied",
        timeout_log_op="PLUGIN_CONFIG_PROFILE_UPSERT",
    )


@owns_deadline
async def handle_plugin_config_profile_delete(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(
        ctx, request, "Permission denied: can only delete own config profile"
    )
    profile_name = _normalize_profile_name(request.get("profile_name"))
    return await _persist_and_commit_mutation(
        ctx=ctx,
        plugin_id=target_plugin_id,
        method_name="delete_plugin_profile_config",
        default_method=_DEFAULT_DELETE_PROFILE_CONFIG,
        async_persist=lambda commit_guard: config_command_service.delete_plugin_profile_config(
            plugin_id=target_plugin_id,
            profile_name=profile_name,
            commit_guard=commit_guard,
        ),
        sync_persist=lambda commit_guard: _run_sync_command_op(
            plugin_id=target_plugin_id,
            op_name="delete_plugin_profile_config",
            error_code="PLUGIN_PROFILE_DELETE_FAILED",
            fallback_message="Failed to delete plugin profile config",
            log_label="delete_plugin_profile_config",
            extra_details={"profile_name": profile_name},
            action=lambda: _command_service_mod.infrastructure_delete_profile_config(
                plugin_id=target_plugin_id,
                profile_name=_command_service_mod._normalize_profile_name(profile_name),
                commit_guard=commit_guard,
            ),
        ),
        should_commit=lambda payload: payload.get("affected_active") is True,
        timeout_message="Config profile persistence timed out; deletion was not applied",
        timeout_log_op="PLUGIN_CONFIG_PROFILE_DELETE",
    )


@owns_deadline
async def handle_plugin_config_profile_activate(
    ctx: RpcContext, request: dict[str, object]
) -> object:
    target_plugin_id = _own_target_plugin_id(
        ctx, request, "Permission denied: can only activate own config profile"
    )
    profile_name = _normalize_profile_name(request.get("profile_name"))
    return await _persist_and_commit_mutation(
        ctx=ctx,
        plugin_id=target_plugin_id,
        method_name="set_plugin_active_profile",
        default_method=_DEFAULT_SET_ACTIVE_PROFILE,
        async_persist=lambda commit_guard: config_command_service.set_plugin_active_profile(
            plugin_id=target_plugin_id,
            profile_name=profile_name,
            commit_guard=commit_guard,
        ),
        sync_persist=lambda commit_guard: _run_sync_command_op(
            plugin_id=target_plugin_id,
            op_name="set_plugin_active_profile",
            error_code="PLUGIN_PROFILE_ACTIVATE_FAILED",
            fallback_message="Failed to set active profile",
            log_label="set_plugin_active_profile",
            extra_details={"profile_name": profile_name},
            action=lambda: _command_service_mod.infrastructure_set_active_profile(
                plugin_id=target_plugin_id,
                profile_name=_command_service_mod._normalize_profile_name(profile_name),
                commit_guard=commit_guard,
            ),
        ),
        should_commit=lambda _payload: True,
        timeout_message="Config profile persistence timed out; activation was not applied",
        timeout_log_op="PLUGIN_CONFIG_PROFILE_ACTIVATE",
    )
