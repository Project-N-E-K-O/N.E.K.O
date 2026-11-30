"""Authenticated Chat Completions for running plugin instances."""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace

from fastapi import APIRouter, Request
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, StreamingResponse

from plugin.core.model_gateway_access import (
    ModelGatewayAccessError,
    model_gateway_access,
)
from plugin.logging_config import get_logger
from plugin.server.application.model_config_service import load_model_requirements
from plugin.server.application.model_gateway_service import (
    MAX_REQUEST_BYTES,
    ModelGatewayService,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.domain.model_config import ModelSlot
from plugin.server.infrastructure.host_model_slots import is_free_host_key, resolve_host_slot
from plugin.server.infrastructure.model_config_store import ModelConfigStore
from plugin.server.infrastructure.model_usage_store import ModelUsageRecorder
from plugin.server.model_gateway.errors import ModelGatewayError
from plugin.server.model_gateway.execution import ModelExecutor, ResolvedModelCall
from plugin.server.model_gateway.transport import encode_sse

router = APIRouter(prefix="/api/models/v1", tags=["plugin-model-gateway"])
gateway_service = ModelGatewayService()
config_store = ModelConfigStore()
logger = get_logger("server.routes.model_gateway")
_USAGE_ID = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LIVENESS_INTERVAL = 0.25
_ERROR_FLUSH_SECONDS = 0.1
_POST_ACCOUNTING_SEND_GRACE_SECONDS = 0.1


def _error_response(error: ModelGatewayError) -> JSONResponse:
    return JSONResponse(
        error.to_dict(), status_code=error.status_code,
        headers={"WWW-Authenticate": "Bearer"} if error.status_code == 401 else None,
    )


def _access_error() -> ModelGatewayError:
    return ModelGatewayError("plugin_model_access_denied", "Plugin model access is unavailable", 401)


def _authenticate(request: Request) -> tuple[str, str]:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > 256:
        raise ModelGatewayAccessError("Plugin model access is unavailable")
    return token, model_gateway_access.authenticate(token)


def _decode_request(data: bytes) -> dict:
    try:
        body = json.loads(data)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ModelGatewayError("invalid_request", "Expected a JSON request object") from exc
    if not isinstance(body, dict):
        raise ModelGatewayError("invalid_request", "Expected a JSON request object")
    return body


async def _read_request(request: Request) -> dict:
    parts = []
    size = 0
    async for part in request.stream():
        size += len(part)
        if size > MAX_REQUEST_BYTES:
            raise ModelGatewayError("request_too_large", "Model request exceeded the size limit", 413)
        parts.append(part)
    return await asyncio.to_thread(_decode_request, b"".join(parts))


def _resolve_call(plugin_id: str, usage_id: object) -> ResolvedModelCall:
    if not isinstance(usage_id, str) or not _USAGE_ID.fullmatch(usage_id):
        raise ModelGatewayError("invalid_request", "model must be a declared plugin usage name", param="model")
    try:
        requirements = load_model_requirements(plugin_id)
        requirement = requirements.get(usage_id)
        if requirement is None:
            raise ModelGatewayError("model_usage_not_declared", "Plugin has not declared this model usage", 403, "model")
        config = config_store.read()
        slot_id = config.bindings.get(plugin_id, {}).get(usage_id)
        slot = config.slots.get(slot_id) if slot_id else None
        if slot is None or slot_id is None:
            raise ModelGatewayError("model_usage_not_bound", "Bind a model slot to this plugin usage first", 403, "model")
        if not set(requirement.capabilities).issubset(slot.capabilities):
            raise ModelGatewayError("model_capability_mismatch", "Bound slot no longer meets plugin requirements", 409, "model")
        fallback_id = slot.fallback_slot_id
        fallback = config.slots.get(fallback_id) if fallback_id else None
        return ResolvedModelCall(
            plugin_id=plugin_id, usage_id=usage_id, slot_id=slot_id,
            slot=resolve_host_slot(slot).model_copy(deep=True),
            fallback_slot_id=fallback_id,
            # Keep a host-follow backup unresolved: the executor materializes it
            # only when a fallback actually runs, so an unusable backup (e.g. a
            # wss core) cannot reject a healthy primary before it executes.
            fallback_slot=fallback.model_copy(deep=True) if fallback is not None else None,
        )
    except ServerDomainError as exc:
        # Translate before crossing asynchronous/context-manager boundaries;
        # the shared domain exception is a frozen dataclass.
        raise ModelGatewayError(exc.code.lower(), exc.message, exc.status_code) from None


def make_free_quota_hook(plugin_id: str, usage_id: str):
    """Meter each attempt against the credentials it will actually send.

    The executor invokes this with the resolved snapshot right before any
    upstream request, covering the primary, a host-follow fallback and probes
    alike. Only the built-in free credential is metered, whichever slot sends
    it (a manual slot holding a copied free key counts too); other keys never
    are. The decision uses the same snapshot as the request, so a provider
    switch between resolution and execution cannot mis-meter.
    """

    async def before_attempt(_slot_id: str, slot: ModelSlot) -> None:
        if not is_free_host_key(slot.api_key):
            return
        from utils.config_manager import get_config_manager

        ok, info = await get_config_manager().aconsume_free_daily_quota(
            source=f"plugin:{plugin_id}:{usage_id}", units=1,
        )
        if not ok:
            reason = info.get("exceeded_reason") or "requests"
            used = info.get("exceeded_used")
            limit = info.get("exceeded_limit")
            if used is None:
                used = info.get("used", 0)
            if limit is None:
                limit = info.get("limit", 500)
            if reason == "input_tokens":
                message = f"Free agent daily input token quota exceeded ({used}/{limit})"
            elif reason == "output_tokens":
                message = f"Free agent daily output token quota exceeded ({used}/{limit})"
            else:
                message = f"Free agent daily quota exceeded ({used}/{limit})"
            raise ModelGatewayError("agent_quota_exceeded", message, 429)

    return before_attempt


def make_free_token_usage_hook(plugin_id: str, usage_id: str):
    """Record billable tokens after an attempt that actually sent built-in free credentials."""

    async def after_attempt(_slot_id: str, slot: ModelSlot, usage: dict | None) -> None:
        if not usage or not is_free_host_key(slot.api_key):
            return
        from utils.config_manager import get_config_manager

        cm = get_config_manager()
        record = getattr(cm, "arecord_free_daily_tokens", None)
        if not callable(record):
            return
        await record(usage=usage, source=f"plugin:{plugin_id}:{usage_id}")

    return after_attempt


def _get_executor(request: Request) -> ModelExecutor:
    # One plugin HTTP application/loop owns the limiter and producer tasks.
    # The usage reader need not share this object: its source of truth is disk.
    executor = getattr(request.app.state, "model_executor", None)
    if executor is None:
        executor = ModelExecutor(gateway_service, ModelUsageRecorder())
        request.app.state.model_executor = executor
    return executor


async def close_model_executor(app) -> None:
    executor = getattr(app.state, "model_executor", None)
    try:
        if executor is not None:
            try:
                await executor.aclose()
            finally:
                # Executor shutdown owns the bounded accounting drain and close.
                app.state.model_executor = None
    finally:
        close_gateway = getattr(gateway_service, "aclose", None)
        if callable(close_gateway):
            await close_gateway()


class _RequestGuard:
    """Track instance revocation and detect process death while a call is active."""

    def __init__(self, request: Request, token: str):
        self.request = request
        self.token = token
        self.watch_disconnect = False
        self.task = None
        self.watcher = None
        self.stopping = False

    async def __aenter__(self):
        self.task = asyncio.current_task()
        model_gateway_access.track(self.token, self.task)
        self.watcher = asyncio.create_task(self._watch())
        return self

    async def _watch(self):
        while not self.stopping:
            await asyncio.sleep(_LIVENESS_INTERVAL)
            if self.stopping:
                return
            try:
                model_gateway_access.authenticate(self.token)
            except ModelGatewayAccessError:
                self.task.cancel()
                return
            # Only one consumer may read ASGI receive: enable this after the
            # request body is read, and leave SSE disconnects to StreamingResponse.
            if self.watch_disconnect and await self.request.is_disconnected():
                if not self.stopping:
                    self.task.cancel()
                return

    async def __aexit__(self, *_args):
        # Request.is_disconnected() uses its own cancelled AnyIO scope and may
        # consume task.cancel() in a race. The explicit flag still ends polling.
        self.stopping = True
        self.watcher.cancel()
        try:
            with suppress(asyncio.CancelledError):
                await self.watcher
        finally:
            model_gateway_access.untrack(self.token, self.task)


def _deadline_sender(send, deadline: float | None | Callable[[], float | None]):
    async def bounded_send(message):
        # Scope each awaited send to its current task, not across generator
        # yields. A stalled reader must not keep a completed producer alive.
        cutoff = deadline() if callable(deadline) else deadline
        async with asyncio.timeout_at(cutoff):
            await send(message)

    return bounded_send


class _ModelJSONResponse(JSONResponse):
    def __init__(self, content: dict, deadline: float | None | Callable[[], float | None]):
        super().__init__(content)
        self.deadline = deadline

    async def __call__(self, scope, receive, send):
        await super().__call__(scope, receive, _deadline_sender(send, self.deadline))


class _ModelStreamResponse(StreamingResponse):
    def __init__(
        self,
        first: bytes,
        upstream,
        request: Request,
        token: str,
        deadline: float | None | Callable[[], float | None] = None,
    ):
        self.upstream = upstream
        self.request = request
        self.token = token
        self.deadline = deadline
        self._sending_error = False

        async def forward():
            yield first
            try:
                async for chunk in upstream:
                    yield chunk
            except ModelGatewayError as exc:
                # After headers, report a standard SDK stream error, never DONE.
                self._sending_error = True
                yield encode_sse(exc.to_dict())

        super().__init__(forward(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    async def __call__(self, scope, receive, send):
        try:
            # Re-authenticate across the response handoff: it may have been
            # revoked after prefetch. This also covers process death mid-stream.
            async with _RequestGuard(self.request, self.token) as guard:
                # ASGI 2.4 StreamingResponse relies on send errors instead of a
                # receive listener. Poll disconnects while upstream is stalled.
                spec = tuple(map(int, scope.get("asgi", {}).get("spec_version", "2.0").split(".")))
                guard.watch_disconnect = spec >= (2, 4)

                def send_deadline():
                    # A timeout error is necessarily produced after its budget
                    # expires. Give only that control frame a bounded flush
                    # window; never extend model work or ordinary content sends.
                    base = self.deadline() if callable(self.deadline) else self.deadline
                    if self._sending_error and base is not None:
                        return base + _ERROR_FLUSH_SECONDS
                    return base

                await super().__call__(scope, receive, _deadline_sender(send, send_deadline))
        except ModelGatewayAccessError:
            await _error_response(_access_error())(scope, receive, send)
        finally:
            # Close even if headers fail or the body iterator never starts.
            await self.upstream.aclose()
            await self.body_iterator.aclose()


@router.post("/chat/completions")
async def create_chat_completion(request: Request):
    try:
        token, plugin_id = _authenticate(request)
        async with _RequestGuard(request, token) as guard:
            body = await _read_request(request)
            guard.watch_disconnect = True
            call = await asyncio.to_thread(_resolve_call, plugin_id, body.get("model"))
            executor = _get_executor(request)
            base_after_attempt = make_free_token_usage_hook(plugin_id, call.usage_id)
            send_deadline_state = [call.deadline]
            model_deadline = asyncio.get_running_loop().time() + call.slot.timeout_seconds
            send_deadline_state[0] = model_deadline

            async def timed_after_attempt(attempt_slot_id: str, attempt_slot: ModelSlot, usage: dict | None) -> None:
                if not usage or not is_free_host_key(attempt_slot.api_key):
                    return
                loop = asyncio.get_running_loop()
                t0 = loop.time()
                try:
                    await base_after_attempt(attempt_slot_id, attempt_slot, usage)
                finally:
                    # Quota accounting runs outside the model timeout; extend the
                    # HTTP response send deadline by its duration (with a brief
                    # flush window if accounting finished past the model deadline)
                    # so a completed 200 response or terminal [DONE] is never
                    # discarded after upstream succeeded.
                    now = loop.time()
                    elapsed = max(0.0, now - t0)
                    current = send_deadline_state[0]
                    if current is not None:
                        shifted = current + elapsed
                        if now >= current:
                            shifted = max(shifted, now + _POST_ACCOUNTING_SEND_GRACE_SECONDS)
                        send_deadline_state[0] = shifted

            def current_send_deadline() -> float | None:
                return send_deadline_state[0]

            call = replace(
                call,
                deadline=model_deadline,
                before_attempt=make_free_quota_hook(plugin_id, call.usage_id),
                after_attempt=timed_after_attempt,
            )
            if body.get("stream") is True:
                upstream = executor.stream(call, body)
                try:
                    first = await anext(upstream)
                    return _ModelStreamResponse(first, upstream, request, token, current_send_deadline)
                except BaseException:
                    await upstream.aclose()
                    raise
            return _ModelJSONResponse(await executor.complete(call, body), current_send_deadline)
    except ModelGatewayAccessError:
        return _error_response(_access_error())
    except ModelGatewayError as exc:
        return _error_response(exc)
    except ClientDisconnect:
        raise asyncio.CancelledError from None
