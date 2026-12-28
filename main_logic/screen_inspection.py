# -- coding: utf-8 --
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

"""Turn-scoped, read-only window capture and original-pixel region inspection."""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import math
import time
from contextvars import Context, ContextVar
from typing import TYPE_CHECKING, Callable, NamedTuple
from uuid import uuid4

from PIL import Image, UnidentifiedImageError

from config.prompts.prompts_screen_inspection import ERRORS, text
from config.ws_events import WsEventType
from utils.logger_config import get_module_logger

if TYPE_CHECKING:
    from main_logic.role_runtime.action_confirm import Controller
    from main_logic.role_runtime.runtime import RoleRuntime
    from main_logic.toolkit.turn_check import RegisteredUserTurn

logger = get_module_logger(__name__, "Main")
SNAPSHOT_TTL = 120
MAX_IMAGES = 4
MAX_IMAGE_PIXELS = 25_000_000
MAX_CACHE_PIXELS = 40_000_000
MAX_DATA_URL_BYTES = 12 * 1024 * 1024
CAPTURE_TIMEOUT = 10


class InspectionError(ValueError):
    """A stable error code, localized only at the model boundary."""


class _Binding(NamedTuple):
    owner: RoleRuntime
    controller: Controller
    turn: RegisteredUserTurn | None
    current: Callable[[], bool]


screen_call: ContextVar[_Binding | None] = ContextVar("screen_call", default=None)


def capture_call(manager, session, call) -> _Binding | None:
    """Pin the original built-in call before dispatch yields to the wait bubble."""
    from main_logic.core.session_records import SessionIdentity
    from main_logic.role_runtime import action_confirm
    from main_logic.role_runtime.actions import capture
    from main_logic.toolkit.turn_check import registered_user_turn

    generation = getattr(session, "_active_response_generation", None)
    if generation is None:
        return None
    ticket = capture(manager, "screen")
    if ticket.owner is None:
        return None
    controller = action_confirm.Controller(manager)
    identity = SessionIdentity.capture(manager, session)
    source = _owner(manager)
    registry = manager.tool_registry
    name, call_id = call.name, call.call_id
    tool = registry.get(name)
    if tool is None:
        return None
    handler = tool.handler
    reply = getattr(session, "_active_reply_owner", None)
    call_reply = call.reply_owner
    turn = registered_user_turn(manager, getattr(call_reply, "speech_id", None))
    try:
        arguments = json.dumps(call.arguments, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        return None

    def current():
        return (
            ticket.current() and controller.current(manager) and identity.is_current(manager)
            and not action_confirm.is_remote_backend_deployment()
            and source == _owner(manager)
            and getattr(session, "_active_reply_owner", None) is reply
            and session._response_generation_is_active(generation)
            and manager.tool_registry is registry and registry.get(name) is tool
            and tool.handler is handler and (tool.metadata or {}).get("source") == "builtin"
            and call.name == name and call.call_id == call_id
            and call.reply_owner is call_reply and (call_reply is None or call_reply is reply)
            and json.dumps(call.arguments, allow_nan=False) == arguments
            and (call.matches_definition is None or call.matches_definition(tool))
            and (call.may_run is None or call.may_run(name))
        )

    return _Binding(ticket.owner, controller, turn, current)


class _Window(NamedTuple):
    snapshot_id: str
    saved: dict
    number: int
    window_id: str
    overview_request_id: str | None

    def current(self, manager):
        windows = self.saved["windows"]
        return (
            _state(manager)["images"].get(self.snapshot_id) is self.saved
            and self.saved.get("overview_request_id") == self.overview_request_id
            and self.number <= len(windows) and windows[self.number - 1]["window_id"] == self.window_id
        )


async def _confirm_new_capture(manager, operation, source, window: _Window | None):
    """Only the original tool task may use a single affirmative click."""
    from main_logic import screen_confirmation
    from main_logic.role_runtime import action_confirm

    binding = screen_call.get()
    if binding is None:
        raise InspectionError("action_not_confirmed")

    def current():
        return binding.current() and (window is None or window.current(manager))

    if binding.owner.manager is not manager or not current():
        raise InspectionError("superseded")
    # Legacy controllers and unidentifiable entries cannot display this
    # private question. Do not hold the tool round for an invisible card.
    if window is not None and window.number not in window.saved.get("confirmable_windows", ()):
        raise InspectionError("action_not_confirmed")
    # The capability lives only on the approved overview in the host cache.
    # Consume it before the offer, even if the card expires or is declined.
    window_after = window.saved.pop("window_after", None) if window is not None else None
    target = None
    if operation == "window":
        if window_after is None or window is None or not window.overview_request_id:
            raise InspectionError("action_not_confirmed")
        target = action_confirm.WindowTarget(window.overview_request_id, window.window_id, window.number)
    question = screen_confirmation.question(
        operation, getattr(manager, "user_language", None), manager.lanlan_name,
        window_number=window.number if window is not None else None,
    )
    approved = False
    reason = "action_not_confirmed"
    card_valid = None

    def bind_card(valid):
        nonlocal card_valid
        card_valid = valid

    async def release():
        nonlocal approved, reason
        try:
            await _check_permission(manager, source)
        except InspectionError as exc:
            reason = str(exc)
            return False
        # A window confirmation inherits the original overview deadline.
        # The settings read above may have consumed the remaining time.
        if card_valid is None or not card_valid():
            return False
        approved = True
        # The transport has not yet returned any pixels. Its response
        # remains the only execution receipt; a click just releases this task.
        return "pending"

    # A synthetic interruption can advance the role's card slot without a
    # new user input. Reserve a proven input before yielding to the card.
    turn = binding.turn if window is None else None
    if turn is not None:
        if turn.screen_offered:
            raise InspectionError("action_not_confirmed")
        turn.screen_offered = True
    grants = []
    try:
        shown = await action_confirm.offer_and_wait(
            binding.owner, question, release, current=current, controller=binding.controller,
            tool_arguments=False, on_card_ready=bind_card, window_after=window_after, window_target=target,
            on_overview_approved=grants.append if window is None else None,
        )
        if turn is not None and not shown:
            turn.screen_offered = False
        if not approved or card_valid is None or not card_valid():
            raise InspectionError(reason)
        return grants[0] if grants else None
    finally:
        card_valid = None


def _validate_region_values(region):
    """Validate normalized [left, top, right, bottom] bounds before any capture."""
    if (
        not isinstance(region, (tuple, list))
        or len(region) != 4
        or any(
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or not 0 <= v <= 1
            for v in region
        )
    ):
        raise InspectionError("invalid_region")
    left, top, right, bottom = region
    if left >= right or top >= bottom:
        raise InspectionError("invalid_region")
    return left, top, right, bottom


def _is_full_frame_region(region) -> bool:
    left, top, right, bottom = region
    return left <= 0.01 and top <= 0.01 and right >= 0.99 and bottom >= 0.99


async def read_screen(manager, arguments=None):
    """One model-facing entry; continuation arguments are disclosed in results."""
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return failure(manager, "invalid_request")
    # Keys outside the schema are a malformed call, never an overview request.
    if not set(arguments) <= {"snapshot_id", "window_id", "region"}:
        return failure(manager, "invalid_request")
    # Some providers serialize every optional schema field with an empty value.
    # Ignore those placeholders while keeping non-empty combinations strict.
    arguments = {key: value for key, value in arguments.items()
                 if value is not None and value != "" and value != [] and value != {}}
    if not arguments:
        return await inspect(manager)
    keys = set(arguments)
    if keys == {"region"}:
        # Frontier models frequently pass a first-call region such as [0,0,1,1]
        # (full screen) or [0.7,0.7,1,1] (a corner) before holding a snapshot_id.
        # Validate bounds first so malformed regions never trigger a capture;
        # full-frame bounds map directly to an overview, and sub-frame bounds
        # capture the overview and return the requested crop in one round.
        try:
            bounds = _validate_region_values(arguments["region"])
        except InspectionError as exc:
            return failure(manager, str(exc))
        if _is_full_frame_region(bounds):
            return await inspect(manager)
        return await inspect(manager, "overview_region", {"region": list(bounds)})
    if keys == {"snapshot_id", "window_id"}:
        return await inspect(manager, "window", arguments)
    if keys == {"snapshot_id", "region"}:
        return await inspect(manager, "region", {**arguments, "target": "region"})
    return failure(manager, "invalid_request")


def failure(manager, code):
    if code == "action_not_confirmed":
        return {
            "is_error": True, "images": [],
            "output": {"status": "unavailable", "reason": code, "retry": False},
        }
    if code not in ERRORS:
        code = "capture_failed"
    language = getattr(manager, "user_language", None)
    return {
        "is_error": True,
        "output": {
            "status": "unavailable",
            "reason": code,
            "message": text(code, language),
            "guidance": text(
                {
                    "stale_snapshot": "restart",
                    "invalid_request": "invalid_arguments",
                    "invalid_region": "invalid_arguments",
                }.get(code, "unavailable"),
                language,
            ),
        },
        "images": [],
    }


def _owner(manager):
    # The scope epoch stays last: tool dispatch tells a move of it alone
    # (the handler's own void report) from a replaced session or reply.
    # Keep this identity on the image after the dispatch context is reset.
    # A reconnect or control transfer can reuse the same session or socket.
    role = getattr(manager, "_role_runtime", None)
    role_scope = (id(role), role.current(), role.input_revision) if role is not None else None
    return (
        manager.session, manager.current_speech_id, id(manager.websocket), manager.websocket,
        getattr(manager, "_session_generation", None),
        getattr(manager.session, "_connection_generation", None),
        getattr(manager.websocket, "_neko_action_scope", None),
        getattr(manager, "_reload_generation", 0), getattr(manager, "_reload_pending", False),
        getattr(manager, "_user_turn_serial", None), getattr(manager, "lanlan_name", None), role_scope,
        getattr(manager, "_proactive_vision_revocation_epoch", 0),
        getattr(manager, "_screen_inspection_scope_epoch", 0),
    )


def _void_captures(manager):
    """The frontend reported consent or the shared source gone: earlier pixels are void.

    Empties the snapshot cache and moves the owner, so evidence already handed
    on (frames in the reply's next request, a plugin copy not yet published)
    fails its next owner check too, like a revocation.
    """
    _state(manager)["images"].clear()
    manager._screen_inspection_scope_epoch = getattr(manager, "_screen_inspection_scope_epoch", 0) + 1


async def _screen_gates_closed(manager) -> bool:
    """Whether either gate proactive screenshots pass is closed.

    Privacy mode (``proactiveVisionEnabled``, live value and saved setting)
    and the Screen Share switch (``proactiveVisionChatEnabled``, saved). One
    strict settings read covers both; unreadable settings decline. Privacy
    mode never saved counts as on (no screen), matching the frontend default
    and the proactive-vision kick in ``lifecycle``. Only the
    saved switch value is read, at every check. Switching it off bumps the
    revocation epoch only when the frontend sends proactive_vision_invalidate
    (privacy mode allowed in that window); otherwise an off -> on toggle that
    completes entirely inside one capture is not seen, as the switch is back
    on by the next check.
    """
    import main_logic.core as core_facade

    if getattr(manager, "_proactive_vision_enabled", None) is False:
        return True
    try:
        settings = await core_facade.aload_global_conversation_settings(strict=True)
    except Exception as exc:
        logger.warning("[screen-inspection] settings unreadable; declining capture: %s", type(exc).__name__)
        return True
    return (
        settings.get("proactiveVisionEnabled") is not True
        or settings.get("proactiveVisionChatEnabled", True) is not True
    )


async def _check_permission(manager, owner):
    """Recheck consent after asynchronous image work, including revoke/re-enable."""
    if await _screen_gates_closed(manager):
        raise InspectionError("disabled")
    binding = screen_call.get()
    if owner != _owner(manager) or (binding is not None and not binding.current()):
        raise InspectionError("superseded")


def _state(manager):
    owner = _owner(manager)
    state = getattr(manager, "_screen_inspection_state", None)
    if state is None or state["owner"] != owner:
        if state:
            state["images"].clear()
        state = {"owner": owner, "images": {}}
        manager._screen_inspection_state = state
    now = time.monotonic()
    for key, saved in list(state["images"].items()):
        if saved["expires"] <= now:
            del state["images"][key]
    return state


def resolve_response(manager, websocket, message):
    pending = getattr(manager, "_screen_inspection_pending", None)
    if (
        not pending
        or pending["websocket"] is not websocket
        or message.get("request_id") != pending["id"]
    ):
        return
    future = pending["future"]
    if not future.done():
        data = message.get("data_url", "")
        if not isinstance(data, str) or len(data) > MAX_DATA_URL_BYTES:
            future.set_result({"success": False, "error": "invalid_image"})
        else:
            future.set_result(message)


async def _request(manager, operation, *, parent=None, **kwargs):
    pending = getattr(manager, "_screen_inspection_pending", None)
    if pending and not pending["future"].done():
        raise InspectionError("busy")
    websocket = manager.websocket
    if not websocket:
        raise InspectionError("disconnected")
    owner = _owner(manager)
    # A retained crop only validates its source. All operations asking the
    # frontend for new pixels must first pass the local confirmation card.
    window_after = None
    if operation != "validate":
        window_after = await _confirm_new_capture(manager, operation, owner, parent)
        if operation == "overview_region":
            operation = "overview"
        pending = getattr(manager, "_screen_inspection_pending", None)
        if pending and not pending["future"].done():
            raise InspectionError("busy")
    pending = {
        "id": window_after.request_id if window_after is not None else uuid4().hex,
        "websocket": websocket,
        "future": asyncio.get_running_loop().create_future(),
    }
    manager._screen_inspection_pending = pending
    try:
        async with asyncio.timeout(CAPTURE_TIMEOUT):
            await websocket.send_json(
                WsEventType.REQUEST_SCREEN_INSPECTION.frame(
                    request_id=pending["id"],
                    operation=operation,
                    **kwargs,
                )
            )
            reply = await pending["future"]
        if owner != _owner(manager) or manager.websocket is not websocket:
            raise InspectionError("superseded")
        if reply.get("success") is not True:
            code = reply.get("error") if reply.get("error") in ERRORS else "capture_failed"
            # Consent or source scope changed: earlier pixels are void. A
            # closed window or a timeout leaves the retained overview usable.
            if code in ("disabled", "scope_changed"):
                _void_captures(manager)
            raise InspectionError(code)
        if not isinstance(reply.get("scope"), str) or (
            "scope" in kwargs and reply["scope"] != kwargs["scope"]
        ):
            _void_captures(manager)
            raise InspectionError("scope_changed")
        if operation == "window" and reply.get("source_id") != kwargs["window_id"]:
            raise InspectionError("window_unavailable")
        return reply, window_after
    finally:
        if not pending["future"].done():
            pending["future"].cancel()
        if getattr(manager, "_screen_inspection_pending", None) is pending:
            manager._screen_inspection_pending = None


def decode_image(data_url):
    if (
        not isinstance(data_url, str)
        or len(data_url) > MAX_DATA_URL_BYTES
        or not data_url.startswith(
            ("data:image/png;base64,", "data:image/jpeg;base64,")
        )
    ):
        raise InspectionError("invalid_image")
    try:
        raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS or min(image.size) < 8:
                raise InspectionError("invalid_image")
            # Native window thumbnails can be transparent. White preserves light/dark
            # clothing instead of turning every transparent pixel black during RGB conversion.
            if image.mode in ("RGBA", "LA") or "transparency" in image.info:
                rgba = image.convert("RGBA")
                background = Image.new("RGBA", image.size, "white")
                background.alpha_composite(rgba)
                return background.convert("RGB")
            return image.convert("RGB")
    except (
        UnidentifiedImageError,
        OSError,
        binascii.Error,
        Image.DecompressionBombError,
    ) as exc:
        raise InspectionError("invalid_image") from exc


def crop_box(region, size):
    left, top, right, bottom = _validate_region_values(region)
    w, h = size
    box = (int(left * w), int(top * h), math.ceil(right * w), math.ceil(bottom * h))
    if box[2] - box[0] < 8 or box[3] - box[1] < 8:
        raise InspectionError("invalid_region")
    return box


def _avatar_region(position):
    try:
        x, y, w, h = (
            float(position[k]) for k in ("centerX", "centerY", "width", "height")
        )
        if (
            not all(math.isfinite(v) for v in (x, y, w, h))
            or not 0 <= x <= 1
            or not 0 <= y <= 1
            or not 0 < w <= 1
            or not 0 < h <= 1
        ):
            return None
        return [
            max(0, x - w * 0.58),
            max(0, y - h * 0.55),
            min(1, x + w * 0.58),
            min(1, y + h * 0.55),
        ]
    except (TypeError, KeyError, ValueError):
        return None


def _encode_preview(image, kind):
    preview = image.copy()
    preview.thumbnail((1280, 720), Image.Resampling.LANCZOS)
    if kind == "region" and preview.height < 640:
        factor = min(640 / preview.height, 1280 / preview.width, 4)
        if factor > 1:
            preview = preview.resize(
                (round(preview.width * factor), round(preview.height * factor)),
                Image.Resampling.LANCZOS,
            )
    buffer = io.BytesIO()
    preview.save(buffer, "JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode(), list(preview.size)


async def _publish(
    manager, image, reply, *, kind, parent_id=None, region=None, captured_at=None, window_after=None
):
    owner = _owner(manager)
    encoded, preview_size = await asyncio.to_thread(_encode_preview, image, kind)
    await _check_permission(manager, owner)
    images = _state(manager)["images"]
    pixels = image.width * image.height
    while images and (
        len(images) >= MAX_IMAGES
        or pixels
        + sum(entry["image"].width * entry["image"].height for entry in images.values())
        > MAX_CACHE_PIXELS
    ):
        del images[next(iter(images))]
    snapshot_id = uuid4().hex[:16]
    avatar = (
        _avatar_region(reply.get("avatar_position")) if kind == "overview" else None
    )
    windows = [
        {"window_id": w["id"], "title": str(w.get("name", ""))[:200]}
        for w in (reply.get("windows") or [])[:80]
        if isinstance(w, dict)
        and isinstance(w.get("id"), str)
        and w["id"].startswith("window:")
    ]
    # This optional, host-only readiness receipt is never a user approval.
    # Positions refer to the exact list above; do not coerce or renumber.
    numbers = reply.get("window_confirmation_numbers")
    if not (
        window_after is not None and isinstance(numbers, list) and len(numbers) <= len(windows)
        and all(type(n) is int and 1 <= n <= len(windows) for n in numbers)
        and numbers == sorted(set(numbers))
    ):
        numbers = ()
    captured_at = captured_at or time.time()
    images[snapshot_id] = {
        "image": image,
        "expires": time.monotonic() + SNAPSHOT_TTL,
        "scope": reply["scope"],
        # The returned tool payload must not be able to rewrite this list.
        "windows": [entry.copy() for entry in windows],
        "confirmable_windows": frozenset(numbers),
        "window_after": window_after,
        "overview_request_id": reply.get("request_id") if window_after is not None else None,
        "avatar": avatar,
        "source_id": reply.get("source_id"),
        "title": str(reply.get("title", ""))[:200],
        "captured_at": captured_at,
    }
    # Release pixels even if the user makes no subsequent inspection call.
    # Do not retain the call's context (session, card and manager) for the TTL.
    asyncio.get_running_loop().call_later(SNAPSHOT_TTL, images.pop, snapshot_id, None, context=Context())
    output = {
        "status": "captured",
        "snapshot_id": snapshot_id,
        "kind": kind,
        "original_size": list(image.size),
        "preview_size": preview_size,
        "source_id": reply.get("source_id"),
        "title": str(reply.get("title", ""))[:200],
        "capture_scope": reply["scope"],
        "captured_at": captured_at,
        "windows": windows,
        "avatar_region": avatar,
        "parent_snapshot_id": parent_id,
        "region": region,
        "message": text("evidence", getattr(manager, "user_language", None)),
    }
    language = getattr(manager, "user_language", None)
    output["next_steps"] = [text("region", language)]
    if numbers:
        output["next_steps"].insert(0, text("window", language))
    logger.info(
        "[screen-inspection] %s snapshot=%s source=%s original=%s preview=%s parent=%s",
        kind,
        snapshot_id,
        reply.get("source_id"),
        image.size,
        preview_size,
        parent_id,
    )
    return {
        "output": output,
        "images": [
            {
                "data_b64": encoded,
                "mime": "image/jpeg",
                "vision_prompt": (
                    f"snapshot_id={snapshot_id}; kind={kind}; source_id={output['source_id']}; "
                    f"parent_snapshot_id={parent_id}."
                ),
            }
        ],
    }


async def inspect(manager, operation="overview", arguments=None):
    from main_logic.omni_offline_client import OmniOfflineClient

    if not isinstance(manager.session, OmniOfflineClient):
        return failure(manager, "unsupported_session")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return failure(manager, "invalid_request")
    try:
        state = _state(manager)
        owner = _owner(manager)
        await _check_permission(manager, owner)
        if operation == "overview":
            reply, grant = await _request(manager, "overview")
            image = await asyncio.to_thread(decode_image, reply.get("data_url"))
            if owner != _owner(manager):
                raise InspectionError("superseded")
            return await _publish(manager, image, reply, kind="overview", window_after=grant)
        if operation == "overview_region":
            region = arguments.get("region")
            _validate_region_values(region)
            reply, grant = await _request(manager, "overview_region")
            image = await asyncio.to_thread(decode_image, reply.get("data_url"))
            if owner != _owner(manager):
                raise InspectionError("superseded")
            box = crop_box(region, image.size)
            cropped = await asyncio.to_thread(image.crop, box)
            if owner != _owner(manager):
                raise InspectionError("superseded")
            return await _publish(
                manager,
                cropped,
                reply,
                kind="region",
                region=list(region),
                window_after=grant,
            )
        snapshot_id = arguments.get("snapshot_id")
        saved = (
            state["images"].get(snapshot_id) if isinstance(snapshot_id, str) else None
        )
        if not saved:
            return failure(manager, "stale_snapshot")
        if operation == "window":
            window_id = arguments.get("window_id")
            number = next((i for i, entry in enumerate(saved["windows"], 1)
                           if entry["window_id"] == window_id), None)
            if number is None:
                return failure(manager, "window_not_allowed")
            target = _Window(snapshot_id, saved, number, window_id, saved.get("overview_request_id"))
            reply, _ = await _request(
                manager, "window", parent=target, scope=saved["scope"], window_id=window_id,
                overview_request_id=target.overview_request_id,
            )
            image = await asyncio.to_thread(decode_image, reply.get("data_url"))
            if owner != _owner(manager):
                raise InspectionError("superseded")
            return await _publish(
                manager,
                image,
                reply,
                kind="window",
                parent_id=snapshot_id,
            )
        if operation != "region":
            return failure(manager, "invalid_request")
        target = arguments.get("target")
        if target not in ("avatar", "region"):
            return failure(manager, "invalid_request")
        region = saved["avatar"] if target == "avatar" else arguments.get("region")
        if target == "avatar" and not region:
            return failure(manager, "no_avatar_hint")
        box = crop_box(region, saved["image"].size)
        # Cached pixels are still subject to the live privacy and shared-source scope.
        await _request(manager, "validate", scope=saved["scope"])
        if _state(manager)["images"].get(snapshot_id) is not saved:
            return failure(manager, "stale_snapshot")
        cropped = await asyncio.to_thread(saved["image"].crop, box)
        if owner != _owner(manager):
            raise InspectionError("superseded")
        reply = {
            "scope": saved["scope"],
            "source_id": saved["source_id"],
            "title": saved["title"],
        }
        return await _publish(
            manager,
            cropped,
            reply,
            kind="region",
            parent_id=snapshot_id,
            region=region,
            captured_at=saved["captured_at"],
        )
    except asyncio.TimeoutError:
        return failure(manager, "timeout")
    except InspectionError as exc:
        return failure(manager, str(exc))
    except Exception as exc:
        logger.warning("[screen-inspection] failed: %s", type(exc).__name__)
        return failure(manager, "capture_failed")
