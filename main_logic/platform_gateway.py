"""Bounded, idempotent native-owner ingress into the live Core conversation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field

from config import nekopower_settings as settings
from main_logic.platform_turn import OwnerTurnAccess, PlatformTurnOutput, bind_platform_turn


@dataclass(frozen=True)
class OwnerDialogueRequest:
    character: str
    platform: str
    sender_id: str
    chat_id: str
    request_id: str
    text: str
    contents: list[dict] = field(default_factory=list)


def outcome(reason="", *, text="", started=False):
    return {"ok": bool(text), "text": text, "reason": reason, "started": started}


class OwnerDialogueGateway:
    def __init__(self, managers, authorize, *, resolve_media=None):
        self.managers = managers
        self.authorize = authorize
        self.entries = {}
        self.resolve_media = resolve_media

    async def submit(self, request: OwnerDialogueRequest):
        # Recheck even a cached response: an unbound owner cannot collect it.
        authorized = await self.authorize(request)
        if authorized is not True:
            return outcome("session_busy" if authorized is None else "owner_not_authorized")
        key = (request.character, request.platform, request.sender_id, request.chat_id, request.request_id)
        fingerprint = hashlib.sha256(json.dumps([request.text, request.contents],
            ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        now = time.monotonic()
        for old_key, (_, task, created) in list(self.entries.items()):
            if task.done() and now - created > settings.PLATFORM_CORE_CACHE_TTL_SECONDS:
                del self.entries[old_key]
        entry = self.entries.get(key)
        if entry is not None:
            if entry[0] != fingerprint:
                return outcome("request_conflict")
            task = entry[1]
        else:
            if len(self.entries) >= settings.PLATFORM_CORE_CACHE_MAX_ENTRIES:
                return outcome("session_busy")
            task = asyncio.create_task(self._run(request))
            self.entries[key] = (fingerprint, task, now)
        # A dropped HTTP connection must not cancel a committed model turn.
        result = await asyncio.shield(task)
        if not result["started"] and result["reason"] == "session_busy":
            if self.entries.get(key, (None, None))[1] is task:
                self.entries.pop(key, None)
        authorized = await self.authorize(request)
        if authorized is not True:
            reason = ("core_delivery_unknown" if result["started"] else "session_busy")
            return outcome(reason if authorized is None else "owner_not_authorized",
                           started=result["started"])
        return dict(result)

    async def _run(self, request):
        started = False
        try:
            async with asyncio.timeout(settings.PLATFORM_CORE_TURN_TIMEOUT_SECONDS):
                manager = self.managers().get(request.character)
                if manager is None:
                    return outcome("session_busy")
                # Reject live voice BEFORE reserving the text lane. Merely
                # receiving a QQ message must not drop microphone frames while
                # an authority request is waiting on another process.
                if manager.is_active and getattr(manager, "input_mode", "text") != "text":
                    return outcome("session_busy")
                async with manager._dialogue_ingress.platform():
                    # Do not tear down a voice conversation, a visit/takeover,
                    # startup, or an uncommitted desktop attachment batch.
                    if (getattr(manager, "_takeover_active", False)
                            or getattr(manager, "is_starting", False)
                            or getattr(manager, "is_hot_swap_imminent", False)
                            or getattr(manager, "_reload_pending", False)
                            or getattr(manager, "_starting_session_count", 0)
                            or (manager.is_active and getattr(manager, "input_mode", "text") != "text")
                            or getattr(manager, "pending_input_data", None)
                            or getattr(manager, "_pending_input_flush_active", False)):
                        return outcome("session_busy")
                    session = manager.session
                    if session is not None and (
                            not session.is_idle() or getattr(session, "_pending_images", None)):
                        return outcome("session_busy")
                    if getattr(manager, "_request_staged_images", None):
                        return outcome("session_busy")
                    authorized = await self.authorize(request)
                    if authorized is not True:
                        return outcome("session_busy" if authorized is None else "owner_not_authorized")
                    # Startup uses desktop defaults, so the next desktop turn
                    # does not inherit a platform tool list or a replacement persona.
                    if not manager.is_active or not manager.session_ready:
                        await manager.start_session(manager.websocket, new=False, input_mode="text")
                    if not manager.is_active or not manager.session_ready:
                        return outcome("session_busy")
                    if self.managers().get(request.character) is not manager:
                        return outcome("session_busy")
                    admitted_session = manager.session
                    authorized = await self.authorize(request)
                    if authorized is not True:
                        return outcome("session_busy" if authorized is None else "owner_not_authorized")
                    if (manager.session is not admitted_session or not manager.is_active
                            or not manager.session_ready or getattr(manager, "input_mode", "text") != "text"
                            or getattr(manager, "is_hot_swap_imminent", False)
                            or getattr(manager, "_takeover_active", False)
                            or getattr(manager, "_starting_session_count", 0)
                            or not manager.session.is_idle()):
                        return outcome("session_busy")
                    # PROMPT-INTEGRATION: platform.owner_live_turn -- trusted
                    # transport identity stays outside prompt text. User input
                    # is ordinary user content, never a system instruction.
                    wire_id = "platform:" + hashlib.sha256(json.dumps([
                        request.character, request.platform, request.sender_id,
                        request.chat_id, request.request_id,
                    ], ensure_ascii=False).encode()).hexdigest()
                    turn_text = request.text
                    turn_images = []
                    before_media_epoch = getattr(manager, "_user_session_abandon_epoch", 0)
                    if request.contents:
                        if self.resolve_media is None:
                            return outcome("media_unavailable")
                        try:
                            media = await self.resolve_media(request.character, request.contents)
                            from utils.tokenize import truncate_to_tokens
                            turn_text = media["guidance"] + "\n" + truncate_to_tokens(
                                "\n".join(media["texts"]), settings.PLATFORM_MEDIA_PROMPT_MAX_TOKENS,
                            )
                            turn_images = [image["data"] for image in media["images"]]
                        except Exception:
                            # Honest metadata fallback; never start a separate reply model.
                            turn_text = request.text
                        # Media I/O can take time. Trust and the live session must still match.
                        authorized = await self.authorize(request)
                        if authorized is not True:
                            return outcome("session_busy" if authorized is None else "owner_not_authorized")
                        if (manager.session is not admitted_session or not manager.is_active
                                or not manager.session_ready or not manager.session.is_idle()
                                or getattr(manager, "_user_session_abandon_epoch", 0) != before_media_epoch
                                or getattr(manager, "input_mode", "text") != "text"
                                or getattr(manager, "is_hot_swap_imminent", False)
                                or getattr(manager, "_takeover_active", False)
                                or getattr(manager, "_starting_session_count", 0)
                                or getattr(manager, "pending_input_data", None)
                                or getattr(manager, "_pending_input_flush_active", False)
                                or getattr(manager.session, "_pending_images", None)
                                or getattr(manager, "_request_staged_images", None)
                                or self.managers().get(request.character) is not manager):
                            return outcome("session_busy")
                    admitted_session = manager.session
                    admitted_epoch = getattr(manager, "_user_session_abandon_epoch", 0)
                    output = PlatformTurnOutput(wire_id)
                    access = OwnerTurnAccess()
                    async with bind_platform_turn(manager, output, access):
                        started = True
                        await manager._process_stream_input({
                            "input_type": "text", "data": turn_text,
                            **({"platform_images": turn_images} if turn_images else {}),
                            "memory_text": turn_text, "source": "platform_owner",
                            "request_id": wire_id,
                        })
                        # Final notifications can be dispatched by Core child tasks.
                        await asyncio.wait_for(output.ended.wait(), timeout=2.0)
                        text = "".join(output.parts).strip()
                        if (manager.session is not admitted_session
                                or self.managers().get(request.character) is not manager
                                or getattr(manager, "_user_session_abandon_epoch", 0) != admitted_epoch):
                            return outcome("core_session_changed", started=True)
                    # Restore normal session policy before hot-swap/prewarm tasks
                    # capture their context; never install restricted QQ tools as
                    # the next desktop session's permanent tool definitions.
                    await manager._finalize_turn_after_emit()
                    return outcome("" if text else "core_empty_reply", text=text, started=True)
        except TimeoutError:
            return outcome("core_timeout", started=started)
        except asyncio.CancelledError:
            raise
        except Exception:
            # Never expose prompts, credentials, model exceptions or fall back
            # to a second generation with a different conversation.
            return outcome("core_unavailable", started=started)
