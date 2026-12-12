"""Shared extension host runtime scheduling, pool management, and watchdog telemetry routes."""
from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from plugin.logging_config import get_logger
from plugin.server.application.monitoring.advisor_service import runtime_advisor_service
from plugin.server.application.plugins._env_budgets import env_seconds
from plugin.server.application.plugins.operation_lock import (
    PluginOperationBusy,
    bounded_operation_wait,
)
from plugin.server.application.runtime.scheduler_service import runtime_scheduler_service
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.auth import require_admin
from plugin.server.infrastructure.error_mapping import raise_http_from_domain
from plugin.server.infrastructure.mutation_auth import PluginTokenMutationGuardedRoute
from plugin.server.infrastructure.tenant_policy import UNSET_FIELD

logger = get_logger("server.routes.runtime_scheduler")
_OPERATION_WAIT_BUDGET_SECONDS = env_seconds("NEKO_PLUGIN_OPERATION_WAIT_BUDGET", 20.0)

router = APIRouter(prefix="/plugin/runtime", dependencies=[require_admin])
mutation_router = APIRouter(route_class=PluginTokenMutationGuardedRoute)


def _busy_response() -> HTTPException:
    return HTTPException(
        status_code=409,
        detail="Another plugin operation is in progress; please retry shortly",
        headers={"X-Error-Code": "PLUGIN_OPERATION_BUSY"},
    )


class CreatePoolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pool_id: str = Field(min_length=1, max_length=64)
    max_plugins: int = Field(default=16, ge=1, le=64)
    watchdog_sensitivity: Literal["standard", "strict", "relaxed"] = "standard"
    auto_demote: StrictBool = True
    description: str = Field(default="", max_length=240)


class UpdatePoolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    max_plugins: Optional[int] = Field(default=None, ge=1, le=64)
    watchdog_sensitivity: Optional[Literal["standard", "strict", "relaxed"]] = None
    auto_demote: Optional[StrictBool] = None
    description: Optional[str] = Field(default=None, max_length=240)


class AssignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    target_mode: Literal["auto", "shared", "dedicated"]
    pool_id: Optional[str] = Field(default=None, max_length=64)
    lock_assignment: StrictBool = False
    activation_mode: Literal["auto", "always", "on_demand"] = "auto"
    idle_freeze_seconds: Optional[StrictInt] = Field(default=None, ge=0, le=86400)
    apply_now: StrictBool = False


class ClearDemotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    apply_now: StrictBool = False


class FaultReportingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


class RuntimeSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    shared_host_enabled: StrictBool
    apply_now: StrictBool = False


class ApplyAdvisoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action_id: Optional[str] = Field(default=None, min_length=1, max_length=64)


@router.get("/overview")
async def get_runtime_overview(
    refresh_telemetry: bool = Query(default=True),
) -> dict[str, object]:
    try:
        return await runtime_scheduler_service.get_overview(
            refresh_telemetry=refresh_telemetry
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/pools")
async def list_runtime_pools() -> dict[str, object]:
    try:
        return await runtime_scheduler_service.list_pools()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/fault-events")
async def list_fault_events(
    plugin_id: Optional[str] = Query(default=None),
) -> dict[str, object]:
    try:
        return await runtime_scheduler_service.list_fault_events(plugin_id=plugin_id)
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@router.get("/advisories")
async def list_runtime_advisories(
    audience: Optional[Literal["user", "developer"]] = Query(default=None),
    plugin_id: Optional[str] = Query(default=None),
    include_dismissed: bool = Query(default=False),
    refresh_telemetry: bool = Query(default=False),
) -> dict[str, object]:
    try:
        return await runtime_advisor_service.get_advisories(
            audience=audience,
            plugin_id=plugin_id,
            include_dismissed=include_dismissed,
            refresh_telemetry=refresh_telemetry,
        )
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/pools")
async def create_runtime_pool(body: CreatePoolRequest) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.create_pool(
                pool_id=body.pool_id,
                max_plugins=body.max_plugins,
                watchdog_sensitivity=body.watchdog_sensitivity,
                auto_demote=body.auto_demote,
                description=body.description,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/pools/{pool_id}")
async def update_runtime_pool(pool_id: str, body: UpdatePoolRequest) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.update_pool(
                pool_id,
                max_plugins=body.max_plugins,
                watchdog_sensitivity=body.watchdog_sensitivity,
                auto_demote=body.auto_demote,
                description=body.description,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.delete("/pools/{pool_id}")
async def delete_runtime_pool(
    pool_id: str,
    apply_now: bool = Query(default=False),
) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.delete_pool(pool_id, apply_now=apply_now)
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/assignments/{plugin_id}")
async def set_plugin_assignment(plugin_id: str, body: AssignmentRequest) -> dict[str, object]:
    fields_set = body.model_fields_set
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.set_assignment(
                plugin_id,
                target_mode=body.target_mode,
                pool_id=body.pool_id,
                lock_assignment=body.lock_assignment,
                activation_mode=(
                    body.activation_mode if "activation_mode" in fields_set else UNSET_FIELD
                ),
                idle_freeze_seconds=(
                    body.idle_freeze_seconds
                    if "idle_freeze_seconds" in fields_set
                    else UNSET_FIELD
                ),
                apply_now=body.apply_now,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/demotions/{plugin_id}/clear")
async def clear_plugin_demotion(
    plugin_id: str,
    body: Optional[ClearDemotionRequest] = None,
) -> dict[str, object]:
    apply_now = bool(body.apply_now) if body is not None else False
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.clear_demotion(
                plugin_id,
                apply_now=apply_now,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/fault-reporting")
async def update_fault_reporting(body: FaultReportingRequest) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.set_fault_reporting_enabled(body.enabled)
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.put("/settings")
async def update_runtime_settings(body: RuntimeSettingsRequest) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_scheduler_service.set_shared_host_enabled(
                body.shared_host_enabled,
                apply_now=body.apply_now,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/advisories/{advisory_id}/apply")
async def apply_runtime_advisory(
    advisory_id: str,
    body: Optional[ApplyAdvisoryRequest] = None,
) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_advisor_service.apply_advisory(
                advisory_id,
                action_id=body.action_id if body is not None else None,
            )
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.post("/advisories/{advisory_id}/dismiss")
async def dismiss_runtime_advisory(advisory_id: str) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_advisor_service.dismiss_advisory(advisory_id)
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


@mutation_router.delete("/advisories/{advisory_id}/dismiss")
async def undismiss_runtime_advisory(advisory_id: str) -> dict[str, object]:
    try:
        with bounded_operation_wait(_OPERATION_WAIT_BUDGET_SECONDS):
            return await runtime_advisor_service.undismiss_advisory(advisory_id)
    except PluginOperationBusy:
        raise _busy_response()
    except ServerDomainError as error:
        raise_http_from_domain(error, logger=logger)


router.include_router(mutation_router)
