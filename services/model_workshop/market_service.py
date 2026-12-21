"""Framework-free domain services for local model imports and connected Market commands.

Owns error classification, command envelope validation, selection dispatch,
public task projection, and task/installed lifecycle orchestration sunk out of
``main_routers/model_market_router.py``. Must never import ``fastapi``,
``starlette``, ``main_routers``, ``main_logic``, or ``app``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable

from utils.cloudsave_runtime import MaintenanceModeError

from .bundle import BundleError, BundleLimits
from .catalog import public_result
from .paths import WorkshopError, WorkshopPaths
from .registry import Registry
from .runtime import get_service, maintain
from .tasks import _drain_sync

MODEL_IMPORT_PATH = "/api/model-market/imports"
MAX_IMPORT_BODY = BundleLimits().archive_bytes + 1024 * 1024
MAX_IMPORT_HEADER_BYTES = 16 * 1024
MAX_COMMAND_BYTES = 4096
IMPORT_CHUNK_SIZE = 64 * 1024

_NOT_FOUND_ERROR_CODES = frozenset(
    {
        "model_workshop_task_not_found",
        "model_market_expired",
        "model_market_operation_unknown",
    }
)
_CONFLICT_ERROR_CODES = frozenset(
    {
        "model_workshop_busy",
        "model_workshop_install_conflict",
        "model_workshop_closed",
    }
)


class MarketCommandValidationError(Exception):
    """Structured rejection for malformed or oversized local market commands."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class MarketErrorPayload:
    """Framework-free error projection for model-market domain failures."""

    error_code: str
    status_code: int
    headers: dict[str, str]

    def as_dict(self) -> dict[str, Any]:
        return {"success": False, "error_code": self.error_code}


def validate_import_content_type(content_type: str) -> tuple[str, int] | None:
    """Reject unsupported or oversized multipart Content-Type headers before reading body chunks."""
    if content_type.split(";", 1)[0].strip().lower() != "multipart/form-data":
        return ("model_import_multipart_required", 415)
    if len(content_type) > MAX_IMPORT_HEADER_BYTES:
        return ("model_import_incomplete", 400)
    return None


def classify_market_error(exc: BaseException) -> MarketErrorPayload:
    """Map workshop, bundle, storage, and I/O exceptions to stable error codes and HTTP statuses."""
    code = (
        str(exc)
        if isinstance(exc, (WorkshopError, BundleError))
        else "model_workshop_io_error"
    )
    status = 422 if isinstance(exc, BundleError) else 503
    if code in _NOT_FOUND_ERROR_CODES:
        status = 404
    elif code.endswith("too_large"):
        status = 413
    elif code in _CONFLICT_ERROR_CODES:
        status = 409
    elif code == "model_market_invalid_selection":
        status = 400
    elif code.startswith("model_market_") or code.startswith("market_auth_"):
        status = 502 if code == "model_market_unavailable" else 409
    if isinstance(exc, MaintenanceModeError):
        code, status = "model_workshop_storage_blocked", 409
    headers = (
        {"Cache-Control": "no-store", "Retry-After": "1"}
        if status in (409, 503)
        else {"Cache-Control": "no-store"}
    )
    return MarketErrorPayload(error_code=code, status_code=status, headers=headers)


def validate_command_content_type(content_type: str) -> None:
    """Ensure local market command endpoints receive JSON content-type."""
    if content_type.split(";", 1)[0] != "application/json":
        raise MarketCommandValidationError(415, "JSON model command required")


def parse_market_command_payload(
    raw: bytes | bytearray,
    keys: set[str],
    *alternatives: set[str],
) -> dict[str, Any]:
    """Decode a bounded JSON command body and reject unknown or missing fields."""
    if len(raw) > MAX_COMMAND_BYTES:
        raise MarketCommandValidationError(413, "model command too large")
    try:
        value = json.loads(raw)
    except (ValueError, RecursionError):
        raise MarketCommandValidationError(400, "invalid model command") from None
    if not isinstance(value, dict) or set(value) not in (keys, *alternatives):
        raise MarketCommandValidationError(400, "invalid model command fields")
    return value


async def select_connected_model(
    downloads: Any,
    config: Any,
    request_id: str,
    command: dict[str, Any],
) -> dict[str, Any]:
    """Validate and dispatch either a Steam Workshop or native N.E.K.O. Market model selection."""
    if "source" in command:
        if command["source"] != "steam_workshop" or not isinstance(
            command["publishedfileid"], str
        ):
            raise WorkshopError("model_market_invalid_selection")
        return {
            "success": True,
            **await downloads.select(
                config,
                request_id,
                publishedfileid=command["publishedfileid"],
                operation_id=command["operation_id"],
            ),
        }
    return {
        "success": True,
        **await downloads.select(
            config,
            request_id,
            command["model_id"],
            command["expected_sha256"],
            command["byte_size"],
            command["operation_id"],
        ),
    }


def public_task(
    config: Any,
    data: dict[str, Any],
    *,
    public_result_fn: Callable[[Any, dict[str, Any]], dict[str, Any]] = public_result,
) -> dict[str, Any]:
    """Project an internal import task record to its public response shape."""
    return dict(
        task_id=data["task_id"],
        phase=data["phase"],
        error_code=data["error"],
        result=public_result_fn(config, data["result"]) if data["result"] else None,
    )


async def receive_imported_package(
    config: Any,
    source: Any,
    *,
    service_getter: Callable[[Any], Any] = get_service,
    drain_sync: Callable[[Callable[[], Any]], Any] = _drain_sync,
) -> dict[str, Any]:
    """Hand an accepted package stream off to the workshop installer off the event loop."""
    attempt = await drain_sync(lambda: service_getter(config).receive(source))
    return {"success": True, "task_id": attempt}


async def get_import_task(
    config: Any,
    task_id: str,
    *,
    service_getter: Callable[[Any], Any] = get_service,
    public_task_fn: Callable[[Any, dict[str, Any]], dict[str, Any]] = public_task,
    drain_sync: Callable[[Callable[[], Any]], Any] = _drain_sync,
) -> dict[str, Any]:
    """Fetch and project the current state of an import task off the event loop."""
    service = await drain_sync(lambda: service_getter(config))
    return await drain_sync(lambda: public_task_fn(config, service.status(task_id)))


async def cancel_import_task(
    config: Any,
    task_id: str,
    *,
    service_getter: Callable[[Any], Any] = get_service,
    public_task_fn: Callable[[Any, dict[str, Any]], dict[str, Any]] = public_task,
    drain_sync: Callable[[Callable[[], Any]], Any] = _drain_sync,
) -> dict[str, Any]:
    """Request cancellation of an import task and return its public projection."""
    service = await drain_sync(lambda: service_getter(config))
    data = await service.acancel(task_id)
    return await drain_sync(lambda: public_task_fn(config, data))


async def list_installed_models(
    config: Any,
    *,
    maintain_fn: Callable[[Any], Any] = maintain,
    registry_cls: Any = Registry,
    paths_cls: Any = WorkshopPaths,
    public_result_fn: Callable[[Any, dict[str, Any]], dict[str, Any]] = public_result,
    drain_sync: Callable[[Callable[[], Any]], Any] = _drain_sync,
) -> dict[str, Any]:
    """Run lazy workshop maintenance and return all installed model projections."""
    await drain_sync(lambda: maintain_fn(config))

    def result() -> dict[str, Any]:
        rows = registry_cls(paths_cls.capture(config)).installed()
        return {
            "success": True,
            "items": [public_result_fn(config, row) for row in rows],
        }

    return await drain_sync(result)
