"""Bounded, idempotent native-owner ingress into the live Core conversation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, replace
from uuid import uuid4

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
    memory_text: str | None = None
    recover_only: bool = False
    collect_only: bool = False
    lease_token: str = ""
    admission_token: str = ""  # Main-generated attempt identity, never accepted from dialogue HTTP.


def outcome(reason="", *, text="", started=False):
    return {"ok": bool(text), "text": text, "reason": reason, "started": started}


class OwnerDialogueGateway:
    def __init__(self, managers, authorize, *, admit=None, readmit=None):
        self.managers = managers
        self.authorize = authorize
        self.admit = admit or authorize
        self.readmit = readmit or self.admit
        self.entries = {}

    async def submit(self, request: OwnerDialogueRequest):
        # Recheck even a cached response: an unbound owner cannot collect it.
        authorized = await self.authorize(request)
        if authorized is not True:
            reason = "core_result_pending" if request.collect_only else "session_busy"
            return outcome(reason if authorized is None else "owner_not_authorized", started=request.collect_only)
        key = (request.character, request.platform, request.sender_id, request.chat_id, request.request_id)
        fingerprint = hashlib.sha256(json.dumps([request.text, request.memory_text],
            ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        now = time.monotonic()
        for old_key, (_, task, created) in list(self.entries.items()):
            if task.done() and now - created > settings.PLATFORM_CORE_CACHE_TTL_SECONDS:
                del self.entries[old_key]
        entry = self.entries.get(key)
        if entry is not None:
            task = entry[1]
            if self._confirmed_unstarted(task) and not request.collect_only:
                # Retain proof of non-execution until replacement. In particular,
                # a recovered Host may retry with recover_only still set. Swap
                # atomically before awaiting so concurrent retries join one task.
                # Host may have resolved pending identity/media since this attempt;
                # nothing ran, so accept the updated content and fingerprint.
                if not self._make_room(replacing=key):
                    return outcome("session_busy")
                task = asyncio.create_task(self._retry_unstarted(
                    request, admission_token=entry[1].result().get("_readmit_token", "")))
                self.entries[key] = (fingerprint, task, now)
            elif entry[0] != fingerprint:
                return outcome("request_conflict")
        else:
            # A recovered executing lease may already have committed history. A
            # lost/expired cache (including Main restart) is not permission to replay.
            if request.recover_only or request.collect_only:
                return outcome("core_delivery_unknown", started=True)
            if not self._make_room():
                return outcome("session_busy")
            task = asyncio.create_task(self._run(replace(request, admission_token=uuid4().hex)))
            self.entries[key] = (fingerprint, task, now)
        # A dropped HTTP connection must not cancel a committed model turn.
        result = await asyncio.shield(task)
        authorized = await self.authorize(request)
        if authorized is not True:
            reason = ("core_result_pending" if request.collect_only or result["ok"] else
                      "core_delivery_unknown" if result["started"] else "session_busy")
            return outcome(reason if authorized is None else "owner_not_authorized",
                           started=result["started"])
        if request.collect_only and not result["started"] and result["reason"] == "session_busy":
            # Collection never executes. Let Host leave read-only recovery only
            # when this cached task proves that no turn started.
            return outcome("core_unstarted")
        return {k: v for k, v in result.items() if k != "_readmit_token"}

    async def _retry_unstarted(self, request, *, admission_token):
        # Only this completed attempt's token can recover its receipt. A cache
        # miss or a generic denial cannot prove an earlier attempt unexecuted.
        request = replace(request, admission_token=admission_token or uuid4().hex)
        result = (await self._run(request, confirmed_unstarted=True) if admission_token
                  else await self._run(request))
        if admission_token and not result["started"] and result["reason"] == "session_busy":
            result["_readmit_token"] = admission_token  # Keep proof through temporary busy states.
        return result

    def _make_room(self, *, replacing=None):
        # Independently bound in-flight work and completed-result retention.
        # Finished turns must not reserve admission for the entire cache TTL.
        limit = settings.PLATFORM_CORE_CACHE_MAX_ENTRIES
        retained = {key: entry for key, entry in self.entries.items() if key != replacing}
        completed = sorted(((key, created) for key, (_, task, created) in retained.items()
                            if task.done()), key=lambda item: item[1])
        if len(retained) - len(completed) >= limit:
            return False
        for key, _ in completed[:max(0, len(completed) - limit + 1)]:
            # Eviction loses execution proof; recover_only on a miss still
            # returns core_delivery_unknown, never permission to regenerate.
            del self.entries[key]
        return True

    @staticmethod
    def _confirmed_unstarted(task):
        return (task.done() and not task.cancelled() and task.exception() is None
                and task.result()["started"] is False)

    @staticmethod
    def _busy(manager):
        session = manager.session
        is_voice_playing = getattr(manager, "_is_voice_playing", None)
        return (getattr(manager, "_takeover_active", False)
                or getattr(manager, "is_starting", False)
                or getattr(manager, "is_hot_swap_imminent", False)
                or getattr(manager, "_reload_pending", False)
                or getattr(manager, "_starting_session_count", 0)
                or (manager.is_active and getattr(manager, "input_mode", "text") != "text")
                or getattr(manager, "pending_input_data", None)
                or getattr(manager, "_pending_input_flush_active", False)
                or getattr(manager, "_request_staged_images", None)
                # Model completion can precede frontend TTS playback completion.
                or (callable(is_voice_playing) and is_voice_playing())
                or (session is not None and (
                    not session.is_idle() or getattr(session, "_pending_images", None))))

    async def _run(self, request, *, confirmed_unstarted=False):
        started = False
        completed_result = None
        try:
            async with asyncio.timeout(settings.PLATFORM_CORE_TURN_TIMEOUT_SECONDS):
                manager = self.managers().get(request.character)
                if manager is None or self._busy(manager):
                    return outcome("session_busy")
                # Startup, trust and media I/O must not reserve the desktop lane.
                if not manager.is_active or not manager.session_ready:
                    try:
                        await manager.start_session(manager.websocket, new=False, input_mode="text")
                    except asyncio.CancelledError as exc:
                        consume = getattr(manager, "_consume_start_retirement_cancellation", None)
                        if not callable(consume) or not consume(exc):
                            raise
                        return outcome("session_busy")
                if not manager.is_active or not manager.session_ready or self._busy(manager):
                    return outcome("session_busy")
                admitted_session = manager.session
                admitted_epoch = getattr(manager, "_user_session_abandon_epoch", 0)
                turn_text = request.text
                memory_text = request.memory_text if request.memory_text is not None else request.text
                if len(memory_text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
                    return outcome("invalid_core_input")
                authorized = await self.authorize(request)
                if authorized is not True:
                    return outcome("session_busy" if authorized is None else "owner_not_authorized")
                ingress = manager._dialogue_ingress
                # Do not wait behind another turn with a now-stale authorization.
                if ingress.platform_waiters or ingress.desktop_count or ingress.desktop_pending:
                    return outcome("session_busy")
                async with ingress.platform():
                    # The lane acquisition can suspend. Recheck host binding,
                    # channel policy, character and owner AFTER that final wait.
                    authorized = await self.authorize(request)
                    if authorized is not True:
                        return outcome("session_busy" if authorized is None else "owner_not_authorized")
                    if (self.managers().get(request.character) is not manager
                            or manager.session is not admitted_session
                            or getattr(manager, "_user_session_abandon_epoch", 0) != admitted_epoch
                            or not manager.is_active or not manager.session_ready or self._busy(manager)):
                        return outcome("session_busy")
                    wire_id = "platform:" + hashlib.sha256(json.dumps([
                        request.character, request.platform, request.sender_id,
                        request.chat_id, request.request_id,
                    ], ensure_ascii=False).encode()).hexdigest()
                    output = PlatformTurnOutput(wire_id)
                    access = OwnerTurnAccess()
                    # History contains typed words and speech, never media prompts/JSON.
                    if not memory_text:
                        memory_text = "[attachment]"
                    admit = self.readmit if confirmed_unstarted else self.admit
                    try:
                        async with bind_platform_turn(manager, output, access, admission=lambda: admit(request)):
                            started = True
                            await manager._process_stream_input({
                                "input_type": "text", "data": turn_text,
                                "memory_text": memory_text, "source": "platform_owner",
                                "request_id": wire_id,
                            })
                            if output.dispatch_rejected:
                                started = False
                                return {**outcome(output.dispatch_rejection_reason),
                                        "_readmit_token": request.admission_token if output.admission_retry_safe else ""}
                            await asyncio.wait_for(output.ended.wait(), timeout=2.0)
                            text = "".join(output.parts).strip()
                            if (manager.session is not admitted_session
                                    or self.managers().get(request.character) is not manager
                                    or getattr(manager, "_user_session_abandon_epoch", 0) != admitted_epoch):
                                return outcome("core_session_changed", started=True)
                        completed_result = outcome("" if text else "core_empty_reply", text=text, started=True)
                        return completed_result
                    finally:
                        # Always release request-local access/output first. An abandoned
                        # session resets its debt itself; never finalize its successor.
                        if (started and manager.session is admitted_session
                                and self.managers().get(request.character) is manager
                                and getattr(manager, "_user_session_abandon_epoch", 0) == admitted_epoch):
                            if output.ended.is_set() or admitted_session.is_idle():
                                try:
                                    await manager._finalize_turn_after_emit()
                                except (Exception, asyncio.CancelledError):
                                    if (manager.session is admitted_session
                                            and self.managers().get(request.character) is manager
                                            and getattr(manager, "_user_session_abandon_epoch", 0) == admitted_epoch):
                                        manager._turn_wrap_up_owed = True
                                    raise
                            else:
                                # Cancellation need not stop an independently
                                # running provider. Defer renewal until it settles.
                                manager._turn_wrap_up_owed = True
        except TimeoutError:
            if completed_result is not None:
                return completed_result
            return outcome("core_timeout" if started else "session_busy", started=started)
        except asyncio.CancelledError:
            raise
        except Exception:
            if completed_result is not None:
                return completed_result
            # Pre-admission failures are retryable and never cached.
            return outcome("core_unavailable" if started else "session_busy", started=started)
