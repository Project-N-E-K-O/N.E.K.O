"""
Configuration management routes
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from plugin.logging_config import get_logger
from plugin.core.state import state
from plugin import settings
from plugin.server.application.config import ConfigCommandService, ConfigQueryService
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.auth import require_admin
from plugin.server.infrastructure.config_paths import get_plugin_config_path
from plugin.server.infrastructure.config_access import ConfigAccessSnapshot, bind_config_access
from plugin.server.infrastructure.error_mapping import raise_http_from_domain
from plugin.server.infrastructure.mutation_auth import PluginPageMutationGuardedRoute
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.project_sources import project_source_dir
from plugin.server.application.plugins._env_budgets import env_seconds
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy, bounded_operation_wait, serialized_plugin_operation,
)

router = APIRouter()
# Plugin pages (including published market plugins) call these routes; the
# browser token stays optional so they keep working. See
# mutation_auth.require_plugin_page_mutation_access before tightening this.
mutation_router = APIRouter(route_class=PluginPageMutationGuardedRoute)
logger = get_logger("server.routes.config")
config_query_service = ConfigQueryService()
config_command_service = ConfigCommandService()
_OPERATION_WAIT_BUDGET_SECONDS = env_seconds("NEKO_PLUGIN_OPERATION_WAIT_BUDGET", 20.0)


def _is_managed_config_dir(plugin_dir: Path) -> bool:
    """Return True if ``plugin_dir`` is a managed builtin, ``.g`` gen, or flat user dir."""
    configured_roots = tuple(
        Path(root).resolve(strict=False) for root in settings.PLUGIN_CONFIG_ROOTS
    )
    builtin_root = Path(settings.BUILTIN_PLUGIN_CONFIG_ROOT).resolve(strict=False)
    default_roots = (
        settings.get_user_plugin_exec_root().resolve(strict=False),
        builtin_root,
    )
    if configured_roots == default_roots:
        return PluginCodeCatalog().is_managed_code_path(plugin_dir)
    for root in configured_roots:
        catalog = PluginCodeCatalog(
            user_exec_root=root,
            builtin_root=builtin_root if root == builtin_root else root,
        )
        if catalog.is_managed_code_path(plugin_dir):
            return True
    return False


def _config_snapshot_sync(plugin_id: str) -> ConfigAccessSnapshot | None:
    path = get_plugin_config_path(plugin_id).resolve()
    with state.acquire_plugins_read_lock():
        project_dir = project_source_dir(state.plugins.get(plugin_id))
    managed = _is_managed_config_dir(path.parent)
    if not managed and (project_dir is None or path != (project_dir / "plugin.toml").resolve()):
        return None
    with state.acquire_plugin_hosts_read_lock():
        host = state.plugin_hosts.get(plugin_id)
        if host is not None and Path(getattr(host, "config_path", "")).resolve() != path:
            return None
    return ConfigAccessSnapshot(plugin_id=plugin_id, manifest_path=path, host=host)


async def _dispatch_config_access(request: Request, action: Callable[..., Awaitable[dict[str, object]]],
                           *, plugin_id: str, **kwargs: object) -> dict[str, object]:
    snapshot = await asyncio.to_thread(_config_snapshot_sync, plugin_id)
    if snapshot is None:
        raise ServerDomainError(code="PLUGIN_SOURCE_CHANGED", status_code=409,
            message="Plugin source changed; refresh and retry")
    # Keep every worker on this source/host even if an uninstall or a
    # workbench change reuses the ID across an await.
    with bind_config_access(snapshot):
        return await action(plugin_id=plugin_id, **kwargs)


@serialized_plugin_operation
async def _dispatch_config_write(request: Request, action, *, plugin_id: str, **kwargs):
    return await _dispatch_config_access(request, action, plugin_id=plugin_id, **kwargs)


async def _dispatch_config(request: Request, action, *, plugin_id: str, **kwargs):
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        try:
            with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
                return await _dispatch_config_write(request, action, plugin_id=plugin_id, **kwargs)
        except PluginOperationBusy as exc:
            raise ServerDomainError(code="PLUGIN_OPERATION_BUSY", message=str(exc), status_code=409) from exc
    return await _dispatch_config_access(request, action, plugin_id=plugin_id, **kwargs)


class ConfigUpdateRequest(BaseModel):
    config: dict[str, object]


class ConfigTomlUpdateRequest(BaseModel):
    toml: str


class ConfigTomlParseRequest(BaseModel):
    toml: str


class ConfigTomlRenderRequest(BaseModel):
    config: dict[str, object]


class ProfileConfigUpsertRequest(BaseModel):
    config: dict[str, object]
    make_active: bool | None = None


class HotUpdateConfigRequest(BaseModel):
    config: dict[str, object] = Field(default_factory=dict)
    mode: str = "temporary"
    profile: str | None = None


@router.get("/plugin/{plugin_id}/config")
async def get_plugin_config_endpoint(plugin_id: str, request: Request, _: str = require_admin) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_config, plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/application-state")
async def get_plugin_config_application_state_endpoint(
    plugin_id: str,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(
            request,
            config_query_service.get_plugin_config_application_state,
            plugin_id=plugin_id,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/toml")
async def get_plugin_config_toml_endpoint(plugin_id: str, request: Request, _: str = require_admin) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_config_toml, plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/plugin/{plugin_id}/config")
async def update_plugin_config_endpoint(
    plugin_id: str,
    payload: ConfigUpdateRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.replace_plugin_config,
            plugin_id=plugin_id,
            config=payload.config,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.post("/plugin/{plugin_id}/config/parse_toml")
async def parse_toml_to_config_endpoint(
    plugin_id: str,
    payload: ConfigTomlParseRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    # Read-only TOML parsing must not acquire the per-plugin mutation lock.
    try:
        return await _dispatch_config_access(
            request,
            config_query_service.parse_toml_to_config,
            plugin_id=plugin_id,
            toml=payload.toml,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.post("/plugin/{plugin_id}/config/render_toml")
async def render_config_to_toml_endpoint(
    plugin_id: str,
    payload: ConfigTomlRenderRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    # Read-only TOML rendering must not acquire the per-plugin mutation lock.
    try:
        return await _dispatch_config_access(
            request,
            config_query_service.render_config_to_toml,
            plugin_id=plugin_id,
            config=payload.config,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/plugin/{plugin_id}/config/toml")
async def update_plugin_config_toml_endpoint(
    plugin_id: str,
    payload: ConfigTomlUpdateRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.update_plugin_config_toml,
            plugin_id=plugin_id,
            toml=payload.toml,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/base")
async def get_plugin_base_config_endpoint(plugin_id: str, request: Request, _: str = require_admin) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_base_config, plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/base/effective")
async def get_plugin_effective_base_config_endpoint(
    plugin_id: str,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    """Return manifest defaults merged with runtime config, without a profile overlay."""
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_effective_base_config, plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/profiles")
async def get_plugin_profiles_state_endpoint(plugin_id: str, request: Request, _: str = require_admin) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_profiles_state, plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/plugin/{plugin_id}/config/profiles/{profile_name}")
async def get_plugin_profile_config_endpoint(
    plugin_id: str,
    profile_name: str,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_query_service.get_plugin_profile_config,
            plugin_id=plugin_id,
            profile_name=profile_name,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/plugin/{plugin_id}/config/profiles/{profile_name}")
async def upsert_plugin_profile_config_endpoint(
    plugin_id: str,
    profile_name: str,
    payload: ProfileConfigUpsertRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.upsert_plugin_profile_config,
            plugin_id=plugin_id,
            profile_name=profile_name,
            config=payload.config,
            make_active=payload.make_active,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.delete("/plugin/{plugin_id}/config/profiles/{profile_name}")
async def delete_plugin_profile_config_endpoint(
    plugin_id: str,
    profile_name: str,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.delete_plugin_profile_config,
            plugin_id=plugin_id,
            profile_name=profile_name,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/plugin/{plugin_id}/config/profiles/{profile_name}/activate")
async def set_plugin_active_profile_endpoint(
    plugin_id: str,
    profile_name: str,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.set_plugin_active_profile,
            plugin_id=plugin_id,
            profile_name=profile_name,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/plugin/{plugin_id}/config/hot-update")
async def hot_update_plugin_config_endpoint(
    plugin_id: str,
    payload: HotUpdateConfigRequest,
    request: Request,
    _: str = require_admin,
) -> dict[str, object]:
    try:
        return await _dispatch_config(request, config_command_service.hot_update_plugin_config,
            plugin_id=plugin_id,
            updates=payload.config,
            mode=payload.mode,
            profile=payload.profile,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


# Keep read-only configuration queries on the ordinary router while ensuring
# mutating handlers are guarded before FastAPI parses their request bodies.
router.include_router(mutation_router)
