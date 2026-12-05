"""Source-switch transactions (builtin -> user/market override).

Provides :func:`switch_builtin_to_generation` — unified Stage D2+ 2-phase
generation override backed directly by :class:`PluginInstallationTransaction`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.application.plugins.installation_transactions.transaction import (
    InstallTransactionError,
    InstallTransactionRequest,
    PluginInstallationTransaction,
)
from plugin.server.domain.errors import ServerDomainError

logger = get_logger("server.application.plugins.source_switch")


async def plugin_is_running_for_source_switch(plugin_id: str) -> bool:
    if not plugin_id:
        return False
    from plugin.server.application.plugins.lifecycle_service import _plugin_is_running_sync

    try:
        return await asyncio.to_thread(_plugin_is_running_sync, plugin_id)
    except Exception as exc:  # pragma: no cover - defensive host-registry boundary
        logger.warning(
            "lifecycle running-state probe failed plugin_id={} err_type={}",
            plugin_id,
            type(exc).__name__,
        )
        raise


async def stop_plugin_for_source_switch(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    try:
        await PluginLifecycleService().stop_plugin(plugin_id)
    except ServerDomainError as exc:
        if getattr(exc, "code", None) == "PLUGIN_NOT_RUNNING":
            return
        raise


async def start_plugin_for_source_switch(plugin_id: str) -> None:
    if not plugin_id:
        return
    from plugin.server.application.plugins.lifecycle_service import PluginLifecycleService

    try:
        await PluginLifecycleService().start_plugin(plugin_id)
    except Exception as exc:
        logger.error(
            "lifecycle restart failed plugin_id={} err_type={}",
            plugin_id,
            type(exc).__name__,
        )
        raise


@dataclass(frozen=True, slots=True)
class SourceSwitchResult:
    plugin_id: str
    code: str
    effective_source: str
    restarted: bool
    rel_code_path: str | None = None
    plugin_dir: Path | None = None


class SourceSwitchError(RuntimeError):
    def __init__(
        self,
        *,
        code: str,
        stage: str,
        cause: Exception,
        rollback_code: str | None = None,
    ) -> None:
        super().__init__(f"{stage} failed: {cause}")
        self.code = code
        self.stage = stage
        self.cause = cause
        self.rollback_code = rollback_code

    def as_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "code": self.code,
            "stage": self.stage,
            "error_type": type(self.cause).__name__,
        }
        if self.rollback_code:
            payload["rollback_code"] = self.rollback_code
            payload["running"] = False
            payload["restored"] = self.rollback_code == "override_rollback_completed"
        return payload


async def switch_builtin_to_generation(
    *,
    plugin_id: str,
    confirmation_token: str,
    request: InstallTransactionRequest,
    rebuild_plan: Callable[[], Awaitable[Mapping[str, object]]],
    prepare_payload: Callable[[Path], Awaitable[dict[str, Any]]],
    validate_promoted_source: Callable[[Path], Awaitable[None]] | None = None,
    transaction: PluginInstallationTransaction | None = None,
) -> SourceSwitchResult:
    """Atomically override a built-in plugin with a new ``.g/<8hex>/<id>`` generation."""
    if not plugin_id or not confirmation_token:
        raise ValueError("source switch requires plugin id and confirmation token")
    if "." in plugin_id:
        raise ValueError("source switch plugin id must not contain dots")

    rebuilt_plan = await rebuild_plan()
    if (
        rebuilt_plan.get("action") != "override_builtin"
        or rebuilt_plan.get("plugin_id") != plugin_id
        or rebuilt_plan.get("current_source") != "builtin"
        or rebuilt_plan.get("target_source") != request.channel
        or rebuilt_plan.get("confirmation_token") != confirmation_token
    ):
        raise SourceSwitchError(
            code="override_source_changed",
            stage="rebuild_plan",
            cause=RuntimeError("builtin override plan changed before promotion"),
        )

    tx = transaction if transaction is not None else PluginInstallationTransaction()
    try:
        tx_result = await tx.install_or_replace(
            request,
            prepare_payload=prepare_payload,
            post_commit_validate=validate_promoted_source,
        )
    except InstallTransactionError as exc:
        rollback_code = (
            "override_rollback_completed"
            if exc.rollback_status == "completed"
            else "override_rollback_incomplete"
        )
        primary_code = "override_start_failed" if exc.stage == "restart" else rollback_code
        raise SourceSwitchError(
            code=primary_code,
            stage=exc.stage,
            cause=exc.cause,
            rollback_code=rollback_code,
        ) from exc

    return SourceSwitchResult(
        plugin_id=plugin_id,
        code="override_completed",
        effective_source=request.channel,
        restarted=tx_result.restarted,
        rel_code_path=tx_result.rel_code_path,
        plugin_dir=tx_result.plugin_dir,
    )


def _effective_config_path_sync(plugin_id: str) -> Path | None:
    with state.acquire_plugins_read_lock():
        raw_meta = state.plugins.get(plugin_id)
        config_path_obj = raw_meta.get("config_path") if isinstance(raw_meta, dict) else None
    if not isinstance(config_path_obj, str) or not config_path_obj:
        return None
    return Path(config_path_obj).resolve(strict=False)


def _runtime_load_failure_sync(plugin_id: str) -> tuple[str, str] | None:
    with state.acquire_plugins_read_lock():
        raw_meta = state.plugins.get(plugin_id)
        if not isinstance(raw_meta, dict) or raw_meta.get("runtime_load_state") != "failed":
            return None
        error_type = str(raw_meta.get("runtime_load_error_type") or "unknown")
        if error_type == "PythonDependenciesPending":
            return None
        error_phase = str(raw_meta.get("runtime_load_error_phase") or "unknown")
    return error_type, error_phase


__all__ = [
    "SourceSwitchError",
    "SourceSwitchResult",
    "plugin_is_running_for_source_switch",
    "start_plugin_for_source_switch",
    "stop_plugin_for_source_switch",
    "switch_builtin_to_generation",
]
