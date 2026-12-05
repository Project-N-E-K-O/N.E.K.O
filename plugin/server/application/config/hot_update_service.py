from __future__ import annotations

import asyncio
import copy
import inspect
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Protocol, cast

from plugin._types.exceptions import PluginError
from plugin.logging_config import get_logger
from plugin.server.domain import IO_RUNTIME_ERRORS
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.config_access import get_config_access
from plugin.server.infrastructure.config_fingerprint import fingerprint_config
from plugin.server.infrastructure.config_locking import get_plugin_update_lock
from plugin.server.infrastructure.config_merge import deep_merge, strip_reserved_sections
from plugin.server.infrastructure.config_profiles_write import update_profile_config
from plugin.server.infrastructure.config_protected import strip_manifest_only_sections
from plugin.server.infrastructure.config_resolver import resolve_plugin_config
from plugin.server.infrastructure.config_updates import update_plugin_config

logger = get_logger("server.application.config.hot_update")
_QUARANTINED_HOST_ATTR = "_neko_startup_quarantined"
_VALID_MODES = frozenset({"temporary", "permanent", "sync"})


class _SupportsConfigUpdate(Protocol):
    async def send_config_update(
        self,
        config: dict[str, object],
        mode: str = "temporary",
        profile: str | None = None,
        timeout: float = 10.0,
        replace: bool = True,
        config_rev: int | None = None,
    ) -> dict[str, object]:
        ...


def _ensure_mapping(value: object, *, field: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message=f"{field} must be an object",
            status_code=400,
            details={"field": field},
        )
    normalized: dict[str, object] = {}
    for key_obj, item in value.items():
        if not isinstance(key_obj, str):
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message=f"{field} keys must be strings",
                status_code=400,
                details={"field": field, "key_type": type(key_obj).__name__},
            )
        normalized[key_obj] = item
    return normalized


def _get_host_sync(plugin_id: str) -> object | None:
    from plugin.core.state import state

    snapshot = get_config_access(plugin_id)
    if snapshot is not None:
        host = snapshot.host
        return None if getattr(host, _QUARANTINED_HOST_ATTR, False) is True else host
    with state.acquire_plugin_hosts_read_lock():
        host = state.plugin_hosts.get(plugin_id)
        if getattr(host, _QUARANTINED_HOST_ATTR, False) is True:
            return None
        return host


def _prepare_hot_update_snapshot_sync(
    *,
    plugin_id: str,
    host: object,
    mode: str,
    profile_name: str | None,
    normalized_updates: dict[str, object],
) -> dict[str, Any]:
    """Persist (when permanent), compute full effective snapshot, bump ``_config_rev``.

    Holds ``get_plugin_update_lock(plugin_id)`` ONLY for this prepare step so the
    lock is released BEFORE sending ZMQ ``CONFIG_UPDATE`` (preventing re-entrancy
    deadlock if ``@lifecycle("config_change")`` invokes host RPCs).
    """
    with get_plugin_update_lock(plugin_id):
        if mode == "permanent":
            if profile_name is not None:
                persisted = update_profile_config(
                    plugin_id=plugin_id,
                    profile_name=profile_name,
                    updates=normalized_updates,
                )
                affected_active_obj = persisted.get("affected_active")
                affected_active = (
                    affected_active_obj
                    if isinstance(affected_active_obj, bool)
                    else (profile_name == persisted.get("active_profile"))
                )
                if not affected_active:
                    return {
                        "skip_push": True,
                        "response": {
                            "success": True,
                            "plugin_id": plugin_id,
                            "mode": mode,
                            "profile": profile_name,
                            "hot_reloaded": False,
                            "requires_reload": False,
                            "handler_called": False,
                            "message": f"Profile '{profile_name}' updated; live plugin active profile is unchanged",
                        },
                    }
            else:
                update_plugin_config(plugin_id, normalized_updates)

            resolved = resolve_plugin_config(
                plugin_id,
                include_effective_config=True,
                validate_schema=False,
            )
            full_obj = resolved.get("effective_config")
            if not isinstance(full_obj, Mapping):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message=f"Plugin {plugin_id} config payload has invalid shape",
                    status_code=500,
                    details={"plugin_id": plugin_id, "payload_type": type(full_obj).__name__},
                )
            full_snapshot = copy.deepcopy(_ensure_mapping(full_obj, field="config"))
            fp_obj = resolved.get("config_fingerprint")
            snapshot_fingerprint = (
                fp_obj if isinstance(fp_obj, str) and fp_obj else fingerprint_config(full_snapshot)
            )
            prev_live_config = copy.deepcopy(getattr(host, "_live_config", None))
            host._live_config = None  # type: ignore[attr-defined]
            rev = int(getattr(host, "_config_rev", 0) or 0) + 1
            host._config_rev = rev  # type: ignore[attr-defined]
            return {
                "skip_push": False,
                "full_snapshot": full_snapshot,
                "snapshot_fingerprint": snapshot_fingerprint,
                "config_rev": rev,
                "prev_live_config": prev_live_config,
            }

        if mode == "sync":
            resolved = resolve_plugin_config(
                plugin_id,
                include_effective_config=True,
                validate_schema=False,
            )
            full_obj = resolved.get("effective_config")
            if not isinstance(full_obj, Mapping):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message=f"Plugin {plugin_id} config payload has invalid shape",
                    status_code=500,
                    details={"plugin_id": plugin_id, "payload_type": type(full_obj).__name__},
                )
            full_snapshot = copy.deepcopy(_ensure_mapping(full_obj, field="config"))
            fp_obj = resolved.get("config_fingerprint")
            snapshot_fingerprint = (
                fp_obj if isinstance(fp_obj, str) and fp_obj else fingerprint_config(full_snapshot)
            )
            prev_live_config = copy.deepcopy(getattr(host, "_live_config", None))
            host._live_config = None  # type: ignore[attr-defined]
            rev = int(getattr(host, "_config_rev", 0) or 0) + 1
            host._config_rev = rev  # type: ignore[attr-defined]
            return {
                "skip_push": False,
                "full_snapshot": full_snapshot,
                "snapshot_fingerprint": snapshot_fingerprint,
                "config_rev": rev,
                "prev_live_config": prev_live_config,
            }

        # mode == "temporary"
        prev_live_obj = getattr(host, "_live_config", None)
        prev_live_config = copy.deepcopy(prev_live_obj) if isinstance(prev_live_obj, dict) else None
        if isinstance(prev_live_obj, dict):
            base_snapshot = copy.deepcopy(prev_live_obj)
        else:
            resolved = resolve_plugin_config(
                plugin_id,
                include_effective_config=True,
                validate_schema=False,
            )
            full_obj = resolved.get("effective_config")
            if not isinstance(full_obj, Mapping):
                raise ServerDomainError(
                    code="INVALID_DATA_SHAPE",
                    message=f"Plugin {plugin_id} config payload has invalid shape",
                    status_code=500,
                    details={"plugin_id": plugin_id, "payload_type": type(full_obj).__name__},
                )
            base_snapshot = copy.deepcopy(_ensure_mapping(full_obj, field="config"))

        manifest_plugin = (
            copy.deepcopy(dict(base_snapshot["plugin"]))
            if isinstance(base_snapshot.get("plugin"), Mapping)
            else None
        )
        purified_updates = strip_manifest_only_sections(normalized_updates)
        full_snapshot = strip_reserved_sections(deep_merge(base_snapshot, purified_updates))
        if manifest_plugin is not None:
            full_snapshot["plugin"] = manifest_plugin
        snapshot_fingerprint = fingerprint_config(full_snapshot)
        host._live_config = copy.deepcopy(full_snapshot)  # type: ignore[attr-defined]
        rev = int(getattr(host, "_config_rev", 0) or 0) + 1
        host._config_rev = rev  # type: ignore[attr-defined]
        return {
            "skip_push": False,
            "full_snapshot": full_snapshot,
            "snapshot_fingerprint": snapshot_fingerprint,
            "config_rev": rev,
            "prev_live_config": prev_live_config,
        }


def _record_applied_fingerprint_sync(
    *,
    plugin_id: str,
    host: object,
    config_rev: int,
    snapshot_fingerprint: str,
) -> None:
    with get_plugin_update_lock(plugin_id):
        if getattr(host, "_config_rev", None) == config_rev:
            host.applied_config_fingerprint = snapshot_fingerprint  # type: ignore[attr-defined]
            host.applied_config_loaded_at = datetime.now(timezone.utc).isoformat()  # type: ignore[attr-defined]


def _restore_live_config_sync(
    *,
    plugin_id: str,
    host: object,
    config_rev: int,
    prev_live_config: dict[str, Any] | None,
) -> None:
    with get_plugin_update_lock(plugin_id):
        if getattr(host, "_config_rev", None) == config_rev:
            host._live_config = prev_live_config  # type: ignore[attr-defined]


async def _send_config_update_to_host(
    host_adapter: _SupportsConfigUpdate,
    *,
    config: dict[str, object],
    mode: str,
    profile: str | None,
    timeout: float,
    replace: bool,
    config_rev: int,
) -> object:
    send_fn = host_adapter.send_config_update
    kwargs: dict[str, Any] = {
        "config": config,
        "mode": mode,
        "profile": profile,
        "timeout": timeout,
        "replace": replace,
    }
    try:
        sig = inspect.signature(send_fn)
        accepts_rev = "config_rev" in sig.parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_rev = True
    if accepts_rev:
        kwargs["config_rev"] = config_rev
    return await send_fn(**kwargs)


async def hot_update_plugin_config(
    *,
    plugin_id: str,
    updates: dict[str, object] | None = None,
    mode: str = "temporary",
    profile: str | None = None,
    timeout: float = 10.0,
) -> dict[str, object]:
    normalized_mode = mode.strip().lower() if isinstance(mode, str) else ""
    if normalized_mode not in _VALID_MODES:
        raise ServerDomainError(
            code="INVALID_ARGUMENT",
            message="mode must be 'temporary', 'permanent', or 'sync'",
            status_code=400,
            details={"field": "mode"},
        )
    # Reserved tables are never part of the effective config, so a temporary
    # update must not push them into the running plugin either.
    normalized_updates = (
        {}
        if normalized_mode == "sync" and updates is None
        else strip_reserved_sections(_ensure_mapping(updates, field="updates"))
    )
    profile_name: str | None = None
    if profile is not None:
        if not isinstance(profile, str) or not profile.strip():
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="profile_name is required",
                status_code=400,
                details={"field": "profile"},
            )
        profile_name = profile.strip()
        if "/" in profile_name or "\\" in profile_name or "\x00" in profile_name or profile_name in {".", ".."}:
            raise ServerDomainError(
                code="INVALID_ARGUMENT",
                message="Invalid profile_name",
                status_code=400,
                details={"field": "profile"},
            )
    host = await asyncio.to_thread(_get_host_sync, plugin_id)

    if host is None:
        if normalized_mode in {"temporary", "sync"}:
            raise ServerDomainError(
                code="PLUGIN_NOT_RUNNING",
                message=f"Plugin {plugin_id} is not running. Cannot apply {normalized_mode} config update.",
                status_code=400,
                details={"plugin_id": plugin_id, "mode": normalized_mode},
            )
        if profile_name is not None:
            persisted = await asyncio.to_thread(
                update_profile_config,
                plugin_id=plugin_id,
                profile_name=profile_name,
                updates=normalized_updates,
            )
            persisted["profile"] = profile_name
        else:
            persisted = await asyncio.to_thread(update_plugin_config, plugin_id, normalized_updates)
        persisted["hot_reloaded"] = False
        persisted["mode"] = normalized_mode
        return persisted

    if not hasattr(host, "send_config_update"):
        raise ServerDomainError(
            code="CONFIG_HOT_UPDATE_UNSUPPORTED",
            message=f"Plugin {plugin_id} host does not support config hot update",
            status_code=500,
            details={"plugin_id": plugin_id},
        )

    prepared = await asyncio.to_thread(
        _prepare_hot_update_snapshot_sync,
        plugin_id=plugin_id,
        host=host,
        mode=normalized_mode,
        profile_name=profile_name,
        normalized_updates=normalized_updates,
    )
    if prepared.get("skip_push"):
        return cast(dict[str, object], prepared["response"])

    full_snapshot: dict[str, object] = prepared["full_snapshot"]
    snapshot_fingerprint: str = prepared["snapshot_fingerprint"]
    config_rev: int = prepared["config_rev"]
    prev_live_config: dict[str, Any] | None = prepared["prev_live_config"]

    host_adapter = cast(_SupportsConfigUpdate, host)
    try:
        result_obj = await _send_config_update_to_host(
            host_adapter,
            config=full_snapshot,
            mode=normalized_mode,
            profile=profile_name,
            timeout=timeout,
            replace=True,
            config_rev=config_rev,
        )
    except TimeoutError:
        logger.warning("Timeout waiting for CONFIG_UPDATE response from plugin {}", plugin_id)
        # Do NOT advance applied_config_fingerprint without confirmed child ACK.
        response_payload: dict[str, object] = {
            "success": True,
            "plugin_id": plugin_id,
            "mode": normalized_mode,
            "config_rev": config_rev,
            "hot_reloaded": True,
            "requires_reload": False,
            "message": "Config update sent (response timeout, may have been applied)",
        }
        if profile_name is not None:
            response_payload["profile"] = profile_name
        return response_payload
    except (PluginError, *IO_RUNTIME_ERRORS) as exc:
        if normalized_mode == "temporary":
            await asyncio.to_thread(
                _restore_live_config_sync,
                plugin_id=plugin_id,
                host=host,
                config_rev=config_rev,
                prev_live_config=prev_live_config,
            )
        logger.warning(
            "CONFIG_UPDATE command failed for plugin {}: err_type={}, err={}",
            plugin_id,
            type(exc).__name__,
            str(exc),
        )
        raise ServerDomainError(
            code="PLUGIN_CONFIG_HOT_UPDATE_FAILED",
            message=str(exc) or "Plugin config update failed",
            status_code=500,
            details={"plugin_id": plugin_id, "mode": normalized_mode, "error_type": type(exc).__name__},
        ) from exc

    if isinstance(result_obj, Mapping) and result_obj.get("success") is False:
        if normalized_mode == "temporary":
            await asyncio.to_thread(
                _restore_live_config_sync,
                plugin_id=plugin_id,
                host=host,
                config_rev=config_rev,
                prev_live_config=prev_live_config,
            )
        error_msg = result_obj.get("error")
        raise ServerDomainError(
            code="PLUGIN_CONFIG_HOT_UPDATE_FAILED",
            message=str(error_msg) if isinstance(error_msg, str) and error_msg else "Plugin config update failed",
            status_code=500,
            details={"plugin_id": plugin_id, "mode": normalized_mode},
        )

    is_stale = False
    config_applied = True
    handler_called = False
    if isinstance(result_obj, Mapping):
        nested_data = result_obj.get("data")
        payload_view = nested_data if isinstance(nested_data, Mapping) else result_obj
        is_stale = result_obj.get("stale") is True or payload_view.get("stale") is True
        if result_obj.get("config_applied") is False or payload_view.get("config_applied") is False:
            config_applied = False
        handler_called_obj = payload_view.get("handler_called")
        if not isinstance(handler_called_obj, bool):
            handler_called_obj = result_obj.get("handler_called")
        if isinstance(handler_called_obj, bool):
            handler_called = handler_called_obj

    if is_stale or not config_applied:
        response_payload = {
            "success": True,
            "plugin_id": plugin_id,
            "mode": normalized_mode,
            "config_rev": config_rev,
            "hot_reloaded": False,
            "requires_reload": False,
            "handler_called": handler_called,
            "stale": is_stale,
            "config_applied": False,
            "message": (
                "Config update superseded by a newer revision; skipped stale apply"
                if is_stale
                else "Config update was not applied by plugin"
            ),
        }
        if profile_name is not None:
            response_payload["profile"] = profile_name
        return response_payload

    await asyncio.to_thread(
        _record_applied_fingerprint_sync,
        plugin_id=plugin_id,
        host=host,
        config_rev=config_rev,
        snapshot_fingerprint=snapshot_fingerprint,
    )

    response_payload = {
        "success": True,
        "plugin_id": plugin_id,
        "mode": normalized_mode,
        "config_rev": config_rev,
        "config_fingerprint": snapshot_fingerprint,
        "hot_reloaded": True,
        "requires_reload": False,
        "handler_called": handler_called,
        "message": "Config hot-updated successfully",
    }
    if profile_name is not None:
        response_payload["profile"] = profile_name
    return response_payload
