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

"""
Capture Bridge Registry

Maintains the link between the N.E.K.O Python main server and the connected
N.E.K.O.-PC Electron renderer for the galgame OCR cross-platform capture
fallback path (Phase 5 — Electron Capture Bridge).

Pipeline:

    galgame_plugin ElectronCaptureBackend
      -> HTTP POST /api/capture/screenshot (capture_router.py)
      -> request_capture_screenshot()  [this module]
      -> WebSocket capture_bridge_request to renderer
      -> renderer's window.electronDesktopCapturer.*
      -> capture_bridge_response back via WebSocket
      -> resolve_capture_response()    [this module]
      -> data:image/jpeg;base64 returned to plugin

Privacy / safety:
  * image / base64 content is NEVER passed to logger; only ``print`` is used
    for diagnostic noise when the image payload itself is malformed.
  * pending request Futures are always cleaned up on timeout / disconnect,
    never leaked.
  * a single asyncio.Semaphore(1) serialises capture requests because OCR
    ticks are inherently sequential and concurrent captures are useless.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Any

from config.ws_events import WsEventType
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

# response image upper bound (base64 chars). ~10MB base64 ≈ 7.5MB raw.
MAX_IMAGE_BASE64_BYTES = 10 * 1024 * 1024

# target_id is a string after router-side normalisation (str(int hwnd)).
# Electron source.id like "window:123456:0" is also bounded; keep generous
# but bounded to avoid abuse.
MAX_TARGET_ID_LEN = 128
MAX_CHARACTER_NAME_LEN = 128

# Default per-request timeout when callers do not supply one.
DEFAULT_REQUEST_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True)
class _CaptureCapabilities:
    get_sources: bool
    capture_source_as_data_url: bool
    capture_source_without_neko: bool
    capture_desktop_region_as_data_url: bool
    capture_computer_use_screen: bool


@dataclass
class _CaptureClient:
    lanlan_name: str
    websocket: Any
    capabilities: _CaptureCapabilities
    registered_at: float


# Registry state -----------------------------------------------------------
# Only one renderer is expected to provide capture at a time. The newest
# `mark_capture_client` wins; the previous registration (if for a different
# WebSocket) is unregistered first so its pending futures are cleaned up.
_clients: dict[str, _CaptureClient] = {}
_pending_by_client: dict[str, dict[str, asyncio.Future]] = {}
_capture_semaphore = asyncio.Semaphore(1)
_interactive_state_lock = asyncio.Lock()
_interactive_capture_active = False
_interactive_capture_token: str | None = None
_background_tasks: set[asyncio.Task] = set()


def _coerce_bool(value: Any) -> bool:
    return bool(value)


def _build_capabilities(payload: dict[str, Any]) -> _CaptureCapabilities:
    caps = payload.get("capabilities") or {}
    if not isinstance(caps, dict):
        caps = {}
    return _CaptureCapabilities(
        get_sources=_coerce_bool(caps.get("getSources")),
        capture_source_as_data_url=_coerce_bool(caps.get("captureSourceAsDataUrl")),
        capture_source_without_neko=_coerce_bool(caps.get("captureSourceWithoutNeko")),
        capture_desktop_region_as_data_url=_coerce_bool(
            caps.get("captureDesktopRegionAsDataUrl")
        ),
        capture_computer_use_screen=_coerce_bool(caps.get("captureComputerUseScreen")),
    )


def _drop_client_pendings(character_name: str, *, reason: str) -> None:
    pending = _pending_by_client.pop(character_name, None)
    if not pending:
        return
    for request_id, future in pending.items():
        if not future.done():
            future.set_exception(
                CaptureBridgeError(f"renderer {character_name!r} {reason} (request_id={request_id})")
            )


def _drop_websocket_aliases(character_name: str, websocket: Any) -> None:
    for old_name, client in list(_clients.items()):
        if old_name == character_name or client.websocket is not websocket:
            continue
        _clients.pop(old_name, None)
        _drop_client_pendings(old_name, reason="was replaced by new renderer")


class CaptureBridgeError(RuntimeError):
    """Raised when a capture request cannot be fulfilled by the bridge."""


def mark_capture_client(character_name: str, websocket: Any, payload: dict[str, Any]) -> None:
    """Register / refresh / unregister an Electron renderer.

    payload comes straight from ``capture_bridge_status`` WebSocket message;
    when ``payload["available"]`` is falsy, this is equivalent to
    :func:`unmark_capture_client`.
    """
    if not isinstance(character_name, str) or not character_name:
        return
    if not isinstance(payload, dict):
        payload = {}

    if not _coerce_bool(payload.get("available")):
        unmark_capture_client(character_name, expected_websocket=websocket)
        return

    _drop_websocket_aliases(character_name, websocket)

    existing = _clients.get(character_name)
    if existing is not None and existing.websocket is not websocket:
        # different socket -- old registration is dead.
        _drop_client_pendings(character_name, reason="was replaced by new renderer")

    registered_at = time.time()
    if _clients:
        registered_at = max(
            registered_at,
            max(client.registered_at for client in _clients.values()) + 1e-6,
        )

    _clients[character_name] = _CaptureClient(
        lanlan_name=character_name,
        websocket=websocket,
        capabilities=_build_capabilities(payload),
        registered_at=registered_at,
    )
    _pending_by_client.setdefault(character_name, {})
    logger.info("[capture_bridge] renderer registered: lanlan_name=%s", character_name)


def unmark_capture_client(character_name: str, *, expected_websocket: Any | None = None) -> None:
    """Unregister an Electron renderer and resolve its pending futures."""
    if not isinstance(character_name, str) or not character_name:
        return
    existing = _clients.get(character_name)
    if (
        expected_websocket is not None
        and existing is not None
        and existing.websocket is not expected_websocket
    ):
        return
    had_client = _clients.pop(character_name, None) is not None
    _drop_client_pendings(character_name, reason="disconnected")
    if had_client:
        logger.info("[capture_bridge] renderer unregistered: lanlan_name=%s", character_name)


def has_capture_client() -> bool:
    """True iff at least one renderer can serve background window capture."""
    return any(_supports_window_capture(client) for client in _clients.values())


def has_region_capture_client(character_name: str | None = None) -> bool:
    """True iff the selected renderer advertises interactive region capture."""
    try:
        client = _pick_region_capture_client(character_name)
    except CaptureBridgeError:
        return False
    return client is not None


def has_computer_use_capture_client() -> bool:
    """True when a renderer advertises full-screen ComputerUse capture."""
    return any(client.capabilities.capture_computer_use_screen for client in _clients.values())


def _pick_client(character_name: str | None = None) -> _CaptureClient | None:
    target_character = _validate_character_name_param(character_name)
    if target_character is not None:
        return _clients.get(target_character)
    if not _clients:
        return None
    # newest registration wins (single-renderer assumption)
    return max(_clients.values(), key=lambda c: c.registered_at)


def _supports_window_capture(client: _CaptureClient) -> bool:
    capabilities = client.capabilities
    return bool(capabilities.get_sources and capabilities.capture_source_as_data_url)


def _supports_region_capture(client: _CaptureClient) -> bool:
    return bool(client.capabilities.capture_desktop_region_as_data_url)


def _pick_region_capture_client(
    character_name: str | None = None,
) -> _CaptureClient | None:
    target_character = _validate_character_name_param(character_name)
    if target_character is not None:
        client = _clients.get(target_character)
        return client if client is not None and _supports_region_capture(client) else None
    candidates = [client for client in _clients.values() if _supports_region_capture(client)]
    if not candidates:
        return None
    return max(candidates, key=lambda client: client.registered_at)


def _pick_window_capture_client() -> _CaptureClient | None:
    candidates = [client for client in _clients.values() if _supports_window_capture(client)]
    if not candidates:
        return None
    return max(candidates, key=lambda client: client.registered_at)


def _validate_target_id(target_id: Any) -> str:
    if isinstance(target_id, str):
        normalized = target_id
    elif isinstance(target_id, int) and not isinstance(target_id, bool):
        normalized = str(target_id)
    else:
        raise CaptureBridgeError("target_id must be int or str")
    if not normalized:
        raise CaptureBridgeError("target_id must be non-empty")
    if len(normalized) > MAX_TARGET_ID_LEN:
        raise CaptureBridgeError("target_id length exceeds limit")
    return normalized


def _validate_pid(pid: Any) -> int:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise CaptureBridgeError("pid must be positive integer")
    return pid


def _validate_title(title: Any) -> str:
    if title is None:
        return ""
    if not isinstance(title, str):
        raise CaptureBridgeError("title must be string")
    # title is a matching hint only; keep it bounded to prevent abuse.
    return title[:256]


def _validate_character_name_param(character_name: Any) -> str | None:
    if character_name is None:
        return None
    if not isinstance(character_name, str):
        raise CaptureBridgeError("lanlan_name must be string")
    normalized = character_name.strip()
    if not normalized:
        raise CaptureBridgeError("lanlan_name must be non-empty")
    if len(normalized) > MAX_CHARACTER_NAME_LEN:
        raise CaptureBridgeError("lanlan_name length exceeds limit")
    return normalized


async def request_capture_screenshot(
    payload: dict[str, Any],
    *,
    timeout: float = DEFAULT_REQUEST_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Send ``capture_bridge_request`` to the renderer and await response.

    Returns the renderer payload on success. Raises :class:`CaptureBridgeError`
    on missing renderer / timeout / oversized image / renderer-reported failure.
    """
    target_id = _validate_target_id(payload.get("target_id"))
    pid = _validate_pid(payload.get("pid"))
    title = _validate_title(payload.get("title"))

    if _interactive_capture_active:
        raise CaptureBridgeError("interactive_capture_busy")

    async with _capture_semaphore:
        if _interactive_capture_active:
            raise CaptureBridgeError("interactive_capture_busy")
        client = _pick_window_capture_client()
        if client is None:
            raise CaptureBridgeError("no renderer available")

        request_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()
        _pending_by_client.setdefault(client.lanlan_name, {})[request_id] = future

        request_payload = WsEventType.CAPTURE_BRIDGE_REQUEST.frame(
            request_id=request_id,
            target_id=target_id,
            pid=pid,
            title=title,
        )

        try:
            await client.websocket.send_text(_dumps(request_payload))
        except Exception as exc:
            _pending_by_client.get(client.lanlan_name, {}).pop(request_id, None)
            raise CaptureBridgeError(f"failed to send request: {exc}") from exc

        try:
            response = await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise CaptureBridgeError("renderer response timeout") from exc
        finally:
            _pending_by_client.get(client.lanlan_name, {}).pop(request_id, None)

        return _validate_response_payload(response)


async def request_computer_use_screenshot(*, timeout: float = 25.0) -> dict[str, Any]:
    """Request one full-screen frame from the desktop renderer."""
    if _interactive_capture_active:
        raise CaptureBridgeError("interactive_capture_busy")
    async with _capture_semaphore:
        if _interactive_capture_active:
            raise CaptureBridgeError("interactive_capture_busy")
        candidates = [
            client for client in _clients.values()
            if client.capabilities.capture_computer_use_screen
        ]
        if not candidates:
            raise CaptureBridgeError("no renderer available")
        client = max(candidates, key=lambda item: item.registered_at)
        request_id = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        _pending_by_client.setdefault(client.lanlan_name, {})[request_id] = future
        try:
            request_payload = WsEventType.CAPTURE_BRIDGE_COMPUTER_USE_REQUEST.frame(request_id=request_id)
            await client.websocket.send_text(_dumps(request_payload))
            try:
                response = await asyncio.wait_for(future, timeout=timeout)
            except asyncio.TimeoutError as exc:
                raise CaptureBridgeError("renderer response timeout") from exc
            return _validate_response_payload(response)
        finally:
            _pending_by_client.get(client.lanlan_name, {}).pop(request_id, None)


async def request_capture_region(
    payload: dict[str, Any],
    *,
    timeout: float = 70.0,
) -> dict[str, Any]:
    """Request one interactive desktop-region selection from the renderer.

    Region capture is a distinct protocol operation. Only one interactive
    selection may be active, and ordinary background captures fail fast while
    its overlay is visible so they cannot accidentally capture that overlay.
    """
    global _interactive_capture_active, _interactive_capture_token

    if not isinstance(payload, dict):
        raise CaptureBridgeError("region payload must be object")
    target_character = _validate_character_name_param(payload.get("lanlan_name"))
    selection_only = payload.get("selection_only", False)
    copy_to_clipboard = payload.get("copy_to_clipboard", True)
    session_timeout_ms = payload.get("session_timeout_ms", 300000)
    if not isinstance(selection_only, bool):
        raise CaptureBridgeError("selection_only must be boolean")
    if not isinstance(copy_to_clipboard, bool):
        raise CaptureBridgeError("copy_to_clipboard must be boolean")
    if (
        isinstance(session_timeout_ms, bool)
        or not isinstance(session_timeout_ms, int)
        or not 10000 <= session_timeout_ms <= 300000
    ):
        raise CaptureBridgeError("session_timeout_ms out of range")

    preflight_client = _pick_region_capture_client(target_character)
    if preflight_client is None:
        raise CaptureBridgeError("no renderer available")

    capture_token = uuid.uuid4().hex
    async with _interactive_state_lock:
        if _interactive_capture_active:
            raise CaptureBridgeError("capture_busy")
        _interactive_capture_active = True
        _interactive_capture_token = capture_token

    release_on_return = True
    try:
        async with _capture_semaphore:
            client = _pick_region_capture_client(target_character)
            if client is None:
                raise CaptureBridgeError("no renderer available")
            request_id = uuid.uuid4().hex
            loop = asyncio.get_running_loop()
            overlay_started_at = loop.time()
            future: asyncio.Future = loop.create_future()
            _pending_by_client.setdefault(client.lanlan_name, {})[request_id] = future
            request_payload = WsEventType.CAPTURE_BRIDGE_REGION_REQUEST.frame(
                request_id=request_id,
                selection_only=selection_only,
                copy_to_clipboard=copy_to_clipboard,
                session_timeout_ms=session_timeout_ms,
            )

            def retain_busy_until_renderer_stops() -> None:
                nonlocal release_on_return
                release_on_return = False
                _retain_region_busy_until_renderer_stops(
                    capture_token=capture_token,
                    character_name=client.lanlan_name,
                    request_id=request_id,
                    future=future,
                    session_timeout_seconds=max(
                        0.0,
                        session_timeout_ms / 1000 - (loop.time() - overlay_started_at),
                    ),
                )

            try:
                await client.websocket.send_text(_dumps(request_payload))
            except asyncio.CancelledError:
                retain_busy_until_renderer_stops()
                raise
            except Exception as exc:
                _pending_by_client.get(client.lanlan_name, {}).pop(request_id, None)
                raise CaptureBridgeError(f"failed to send request: {exc}") from exc

            try:
                response = await asyncio.wait_for(
                    asyncio.shield(future),
                    timeout=timeout,
                )
            except asyncio.TimeoutError as exc:
                retain_busy_until_renderer_stops()
                raise CaptureBridgeError("renderer response timeout") from exc
            except asyncio.CancelledError:
                retain_busy_until_renderer_stops()
                raise
            finally:
                if release_on_return:
                    _pending_by_client.get(client.lanlan_name, {}).pop(request_id, None)

            if isinstance(response, dict) and response.get("canceled") is True:
                return {"success": False, "canceled": True}
            return _validate_response_payload(response)
    finally:
        if release_on_return:
            await _release_interactive_capture(capture_token)


def _retain_region_busy_until_renderer_stops(
    *,
    capture_token: str,
    character_name: str,
    request_id: str,
    future: asyncio.Future,
    session_timeout_seconds: float,
) -> None:
    async def wait_for_renderer() -> None:
        try:
            await asyncio.wait_for(
                asyncio.shield(future),
                timeout=session_timeout_seconds,
            )
        except (asyncio.CancelledError, asyncio.TimeoutError, CaptureBridgeError):
            pass
        finally:
            _pending_by_client.get(character_name, {}).pop(request_id, None)
            await _release_interactive_capture(capture_token)

    task = asyncio.create_task(wait_for_renderer())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _release_interactive_capture(capture_token: str) -> None:
    global _interactive_capture_active, _interactive_capture_token

    async with _interactive_state_lock:
        if _interactive_capture_token != capture_token:
            return
        _interactive_capture_active = False
        _interactive_capture_token = None


def resolve_capture_response(character_name: str, payload: dict[str, Any]) -> None:
    """Hand a renderer response back to the pending Future, if any."""
    if not isinstance(payload, dict):
        return
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not request_id:
        return
    pending = _pending_by_client.get(character_name)
    if not pending:
        return
    future = pending.pop(request_id, None)
    if future is None or future.done():
        return
    future.set_result(payload)


# Helpers ------------------------------------------------------------------

def _dumps(payload: dict[str, Any]) -> str:
    import json
    return json.dumps(payload, ensure_ascii=False)


def _validate_response_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise CaptureBridgeError("renderer returned malformed payload")
    if not payload.get("success"):
        error = payload.get("error") or "renderer_capture_failed"
        if not isinstance(error, str):
            error = "renderer_capture_failed"
        # source_not_found is a normal soft-fail signal; surface it verbatim
        raise CaptureBridgeError(error)
    image = payload.get("image")
    if not isinstance(image, str) or not image:
        # Don't log the image; just print a redacted hint.
        print("[capture_bridge] renderer success without image payload")
        raise CaptureBridgeError("renderer returned empty image")
    if len(image) > MAX_IMAGE_BASE64_BYTES:
        # Don't log the image content itself.
        print("[capture_bridge] renderer image exceeds size limit; rejecting")
        raise CaptureBridgeError("image exceeds size limit")
    return payload


# Test helpers -------------------------------------------------------------

def _reset_for_tests() -> None:
    """Wipe registry state. Tests only."""
    global _capture_semaphore, _interactive_state_lock
    global _interactive_capture_active, _interactive_capture_token
    _clients.clear()
    for pendings in list(_pending_by_client.values()):
        for fut in pendings.values():
            if not fut.done():
                fut.cancel()
    _pending_by_client.clear()
    for task in list(_background_tasks):
        task.cancel()
    _background_tasks.clear()
    _capture_semaphore = asyncio.Semaphore(1)
    _interactive_state_lock = asyncio.Lock()
    _interactive_capture_active = False
    _interactive_capture_token = None


def _snapshot_for_tests() -> dict[str, Any]:
    return {
        "clients": list(_clients.keys()),
        "pending_counts": {k: len(v) for k, v in _pending_by_client.items()},
        "interactive_capture_active": _interactive_capture_active,
    }
