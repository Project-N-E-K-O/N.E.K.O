"""Thin HTTP adapter for local model package imports and connected Market commands.

Domain error classification, command validation, selection dispatch, task
projection, and installed-model orchestration live in
``services.model_workshop.market_service``. This module keeps ASGI/FastAPI
guards, multipart framing, and late-binding facade exports.
"""

from __future__ import annotations

import asyncio
import inspect
import portalocker

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from python_multipart.exceptions import MultipartParseError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from main_routers.local_access import is_direct_loopback_request
from main_routers.model_market_application import apply_installed
from main_routers.shared_state import get_config_manager
from main_routers.system_router._shared import _is_loopback_request, _validate_local_mutation_request
from services.model_workshop import market_service as _svc
from services.model_workshop.bundle import BundleError, BundleLimits
from services.model_workshop.catalog import public_result as _public_result
from services.model_workshop.download import ConnectedDownloads
from services.model_workshop.paths import WorkshopError, WorkshopPaths, write_all
from services.model_workshop.registry import Registry
from services.model_workshop.runtime import get_service, maintain
from services.model_workshop.tasks import _drain_sync
from utils.asgi_body_limit import InboundBodySizeLimitMiddleware
from utils.cloudsave_runtime import MaintenanceModeError


def _require_local_access(request: Request):
    """Use the shared direct-peer policy without importing credential-management state."""
    if not is_direct_loopback_request(request):
        raise HTTPException(status_code=403, detail="Local access required")


router = APIRouter(
    prefix="/api/model-market",
    tags=["model-market"],
    dependencies=[Depends(_require_local_access)],
)
MAX_IMPORT_BODY = _svc.MAX_IMPORT_BODY
# Construction is inert: no network, writer or recovery is started at import.
connected_downloads = ConnectedDownloads(apply_installed)
_CONNECTED_ERRORS = (WorkshopError, OSError, MaintenanceModeError)
_IMPORT_ERRORS = (WorkshopError, OSError, MaintenanceModeError, portalocker.exceptions.LockException)


def _preflight(scope):
    request = Request(scope)
    if not _is_loopback_request(request):
        return JSONResponse({"error_code": "local_access_required"}, status_code=403)
    rejected = _validate_local_mutation_request(request)
    if rejected is not None:
        return rejected
    if scope.get("path", "").rstrip("/") == _svc.MODEL_IMPORT_PATH:
        # Reject unsupported encodings without consuming even one body chunk.
        invalid = _svc.validate_import_content_type(request.headers.get("content-type", ""))
        if invalid is not None:
            return JSONResponse({"error_code": invalid[0]}, status_code=invalid[1])
    return None


def _error(exc):
    classified = _svc.classify_market_error(exc)
    return JSONResponse(classified.as_dict(), status_code=classified.status_code, headers=classified.headers)


async def _command(request, keys, *alternatives):
    """Authenticate before consuming even a small selection body; reject extras."""
    rejected = _preflight(request.scope)
    if rejected is not None:
        return rejected
    try:
        _svc.validate_command_content_type(request.headers.get("content-type", ""))
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > _svc.MAX_COMMAND_BYTES:
                raise _svc.MarketCommandValidationError(413, "model command too large")
            raw.extend(chunk)
        return _svc.parse_market_command_payload(raw, keys, *alternatives)
    except _svc.MarketCommandValidationError as error:
        raise HTTPException(error.status_code, detail=error.detail) from None


async def _run_command(request, response, keys, action, *, alternatives=(), errors=_CONNECTED_ERRORS):
    value = await _command(request, keys, *alternatives)
    if isinstance(value, Response):
        return value
    # Pairing URLs and role/task results must not survive in HTTP caches.
    response.headers["Cache-Control"] = "no-store"
    try:
        result = action(value)
        if inspect.isawaitable(result):
            result = await result
        return result
    except errors as error:
        return _error(error)


@router.post("/launch")
async def launch_market(request: Request, response: Response):
    return await _run_command(
        request, response, set(),
        lambda _: _wrap_success(connected_downloads.launch(get_config_manager(), str(request.base_url).rstrip("/"))),
    )


@router.get("/launch/{request_id}")
async def connected_status(request_id: str, response: Response, operation_id: str | None = None):
    response.headers["Cache-Control"] = "no-store"
    try:
        return {"success": True, **connected_downloads.status(get_config_manager(), request_id, operation_id)}
    except (WorkshopError, OSError) as error:
        return _error(error)


@router.post("/launch/{request_id}/select", status_code=202)
async def select_market_model(request_id: str, request: Request, response: Response):
    return await _run_command(
        request, response,
        {"model_id", "expected_sha256", "byte_size", "operation_id"},
        lambda value: _svc.select_connected_model(connected_downloads, get_config_manager(), request_id, value),
        alternatives=({"source", "publishedfileid", "operation_id"},),
    )


@router.post("/launch/{request_id}/cancel")
async def cancel_connected_download(request_id: str, request: Request, response: Response):
    return await _run_command(
        request, response, {"operation_id"},
        lambda value: {"success": True, **connected_downloads.cancel(request_id, value["operation_id"])},
        errors=(WorkshopError,),
    )


@router.post("/launch/{request_id}/apply")
async def apply_connected_model(request_id: str, request: Request, response: Response):
    # Deliberately absent from the remote bridge allowlist: only the native
    # manager can authorize this step after checking its own unsaved edits.
    return await _run_command(
        request, response, {"operation_id"},
        lambda value: _wrap_success(connected_downloads.apply(get_config_manager(), request_id, value["operation_id"])),
    )


@router.post("/launch/{request_id}/ready")
async def ready_connected_model(request_id: str, request: Request, response: Response):
    # Like apply, this permission is local-only and absent from every remote allowlist.
    return await _run_command(
        request, response, {"operation_id"},
        lambda value: _wrap_success(connected_downloads.ready(get_config_manager(), request_id, value["operation_id"])),
    )


@router.post("/launch/{request_id}/invalidate")
async def invalidate_model_connection(request_id: str, request: Request, response: Response):
    # Unsaved local edits revoke the pairing without granting the Market a save capability.
    return await _run_command(
        request, response, set(),
        lambda _: {"success": True, **connected_downloads.invalidate(request_id)},
        errors=(WorkshopError,),
    )


async def _wrap_success(awaitable):
    return {"success": True, **await awaitable}


class ModelImportBodyGuard:
    """Authorize, acquire ownership and bound simultaneous parsers before reading any body.

    All unrelated paths bypass this adapter and keep the existing global, Avatar
    Tool and external-memory policies. Main's InstanceAccess/Host guards wrap it.
    """

    def __init__(self, app, config_getter=None):
        self.app = app
        self.config_getter = config_getter if config_getter is not None else (lambda: get_config_manager())
        self._slots = asyncio.Semaphore(2)
        self._bounded = InboundBodySizeLimitMiddleware(
            app,
            multipart_path_prefix=_svc.MODEL_IMPORT_PATH,
            multipart_methods=("POST",),
            max_multipart_body_bytes=MAX_IMPORT_BODY,
        )

    async def __call__(self, scope, receive, send):
        if (
            scope.get("type") != "http"
            or scope.get("method") != "POST"
            or scope.get("path", "").rstrip("/") != _svc.MODEL_IMPORT_PATH
        ):
            return await self.app(scope, receive, send)
        rejected = _preflight(scope)
        if rejected is not None:
            return await rejected(scope, receive, send)
        if self._slots.locked():
            return await _error(WorkshopError("model_workshop_busy"))(scope, receive, send)
        await self._slots.acquire()
        upload_owner = None

        def admit():
            nonlocal upload_owner
            service = get_service(self.config_getter())
            service.begin_upload()
            # Transfer this lease inside the worker: cancellation may discard
            # the await result after admission has already succeeded.
            upload_owner = service

        try:
            try:
                await _drain_sync(admit)
            except _IMPORT_ERRORS as exc:
                return await _error(exc)(scope, receive, send)
            await self._bounded(scope, receive, send)
        finally:
            try:
                if upload_owner is not None:
                    await _drain_sync(upload_owner.finish_upload)
            finally:
                self._slots.release()


class _OwnedUpload(UploadFile):
    """Do not close a spool while a cancelled parser's write/seek still runs."""

    async def write(self, data):
        if self.size is not None:
            self.size += len(data)
        await _drain_sync(lambda: write_all(self.file, data))

    async def seek(self, offset):
        await _drain_sync(lambda: self.file.seek(offset))

    async def close(self):
        await _drain_sync(self.file.close)


class _PackageFormParser(MultiPartParser):
    """One file, no fields, bounded headers, and mandatory final multipart boundary."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, max_files=1, max_fields=0, **kwargs)
        self.completed = False
        self._header_bytes = 0

    def on_part_begin(self):
        self._header_bytes = 0
        super().on_part_begin()

    def _account_header_bytes(self, start, end):
        self._header_bytes += end - start
        if self._header_bytes > _svc.MAX_IMPORT_HEADER_BYTES:
            raise MultiPartException("Model import headers are too large")

    def on_header_value(self, data, start, end):
        self._account_header_bytes(start, end)
        super().on_header_value(data, start, end)

    def on_header_field(self, data, start, end):
        self._account_header_bytes(start, end)
        super().on_header_field(data, start, end)

    def on_headers_finished(self):
        super().on_headers_finished()
        current = self._current_part.file
        if current is not None:
            self._current_part.file = _OwnedUpload(
                current.file, size=current.size, filename=current.filename, headers=current.headers
            )

    def on_end(self):
        self.completed = True
        super().on_end()

    async def parse(self):
        try:
            form = await super().parse()
            if not self.completed:
                raise MultiPartException("Incomplete model import")
            return form
        except BaseException:
            for spool in self._files_to_close_on_error:
                await _drain_sync(spool.close)
            raise


def _public_task(config, data):
    return _svc.public_task(config, data, public_result_fn=_public_result)


@router.post("/imports", status_code=202)
async def import_package(request: Request):
    rejected = _preflight(request.scope)
    if rejected is not None:
        return rejected
    config = get_config_manager()

    # Bound individual parser callback chunks even for an unusual ASGI producer.
    async def chunks():
        async for chunk in request.stream():
            for start in range(0, len(chunk), _svc.IMPORT_CHUNK_SIZE):
                yield chunk[start : start + _svc.IMPORT_CHUNK_SIZE]

    form = None
    try:
        form = await _PackageFormParser(request.headers, chunks()).parse()
        items = form.multi_items()
        if len(items) != 1 or items[0][0] != "file" or not isinstance(items[0][1], UploadFile):
            raise MultiPartException("One model package is required")
        # The parser owns source until this drained copy has finished. Request
        # cancellation cannot close it under a late thread; N2 owns accepted bytes.
        return await _svc.receive_imported_package(
            config, items[0][1].file, service_getter=get_service, drain_sync=_drain_sync
        )
    except (MultiPartException, MultipartParseError, ClientDisconnect):
        return JSONResponse({"success": False, "error_code": "model_import_incomplete"}, status_code=400)
    except (BundleError, *_IMPORT_ERRORS) as exc:
        return _error(exc)
    finally:
        if form is not None:
            await form.close()


@router.get("/tasks/{task_id}")
async def get_task(task_id: str):
    try:
        return await _svc.get_import_task(
            get_config_manager(), task_id,
            service_getter=get_service, public_task_fn=_public_task, drain_sync=_drain_sync,
        )
    except _IMPORT_ERRORS as exc:
        return _error(exc)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request):
    rejected = _preflight(request.scope)
    if rejected is not None:
        return rejected
    try:
        return await _svc.cancel_import_task(
            get_config_manager(), task_id,
            service_getter=get_service, public_task_fn=_public_task, drain_sync=_drain_sync,
        )
    except _IMPORT_ERRORS as exc:
        return _error(exc)


@router.get("/installed")
async def get_installed():
    try:
        return await _svc.list_installed_models(
            get_config_manager(),
            maintain_fn=maintain, registry_cls=Registry, paths_cls=WorkshopPaths,
            public_result_fn=_public_result, drain_sync=_drain_sync,
        )
    except _IMPORT_ERRORS as exc:
        return _error(exc)
