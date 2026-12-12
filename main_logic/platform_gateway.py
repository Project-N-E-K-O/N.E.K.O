"""Bounded, idempotent native-owner ingress into the live Core conversation."""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass, field

from config import nekopower_settings as settings
from main_logic.platform_turn import OwnerTurnAccess, PlatformTurnOutput, bind_platform_turn


class PlatformSpeechValidationError(ValueError):
    """Host rejected a speech payload deterministically, before persistence."""


@dataclass(frozen=True)
class OwnerDialogueRequest:
    character: str
    platform: str
    sender_id: str
    chat_id: str
    request_id: str
    text: str
    contents: list[dict] = field(default_factory=list)
    memory_text: str | None = None
    recover_only: bool = False
    collect_only: bool = False
    message_ids: list[int] = field(default_factory=list)
    stored_transcriptions: list[dict[str, str]] = field(default_factory=list)


def outcome(reason="", *, text="", started=False):
    return {"ok": bool(text), "text": text, "reason": reason, "started": started}


class OwnerDialogueGateway:
    def __init__(self, managers, authorize, *, resolve_media=None, persist_speech=None):
        self.managers = managers
        self.authorize = authorize
        self.entries = {}
        self.resolve_media = resolve_media
        self.persist_speech = persist_speech

    async def submit(self, request: OwnerDialogueRequest):
        # Recheck even a cached response: an unbound owner cannot collect it.
        authorized = await self.authorize(request)
        if authorized is not True:
            reason = "core_result_pending" if request.collect_only else "session_busy"
            return outcome(reason if authorized is None else "owner_not_authorized", started=request.collect_only)
        key = (request.character, request.platform, request.sender_id, request.chat_id, request.request_id)
        fingerprint = hashlib.sha256(json.dumps([request.text, request.contents, request.memory_text, request.message_ids],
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
                if not self._make_room():
                    return outcome("session_busy")
                task = asyncio.create_task(self._run(request))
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
            task = asyncio.create_task(self._run(request))
            self.entries[key] = (fingerprint, task, now)
        # A dropped HTTP connection must not cancel a committed model turn.
        result = await asyncio.shield(task)
        authorized = await self.authorize(request)
        if authorized is not True:
            reason = ("core_result_pending" if result["ok"] else
                      "core_delivery_unknown" if result["started"] else "session_busy")
            return outcome(reason if authorized is None else "owner_not_authorized",
                           started=result["started"])
        return dict(result)

    def _make_room(self):
        # Independently bound in-flight work and completed-result retention.
        # Finished turns must not reserve admission for the entire cache TTL.
        limit = settings.PLATFORM_CORE_CACHE_MAX_ENTRIES
        completed = sorted(((key, created) for key, (_, task, created) in self.entries.items()
                            if task.done()), key=lambda item: item[1])
        if len(self.entries) - len(completed) >= limit:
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

    async def _run(self, request):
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
                # PROMPT-INTEGRATION: transport media guidance is transient input;
                # persona, memory and response orchestration belong to the shared Core.
                turn_text, turn_images = request.text, []
                # Canonical words travel independently of optional media metadata,
                # including reference-only and metadata-budget fallback batches.
                memory_text = request.memory_text
                if memory_text is None:
                    memory_text = ("\n".join(str(c.get("text") or "") for c in request.contents).strip()
                                   if request.contents else request.text)
                if request.contents:
                    from utils.platform_content import canonical_platform_words
                    memory_text = canonical_platform_words(request.contents)
                if len(memory_text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
                    return outcome("invalid_core_input")
                if request.contents:
                    if self.resolve_media is None:
                        return outcome("media_unavailable")
                    contents = request.contents
                    if any(request.stored_transcriptions):
                        # The Host must confirm the immutable row fingerprint, audio
                        # indices and stored values before Main can reuse this hint.
                        if len(request.stored_transcriptions) != len(contents) or self.persist_speech is None:
                            return outcome("invalid_core_input")
                        try:
                            persisted = await self.persist_speech(request, request.stored_transcriptions)
                        except PlatformSpeechValidationError:
                            return outcome("invalid_core_input")
                        except Exception:
                            return outcome("session_busy")
                        if persisted is not True:
                            return outcome("session_busy")
                        contents = [dict(content, attachments=[dict(a) for a in content.get("attachments", [])])
                                    for content in contents]
                        for content, stored in zip(contents, request.stored_transcriptions):
                            for index, speech in stored.items():
                                content["attachments"][int(index)]["transcript"] = speech
                    # Verified durable speech is canonical even when supplemental
                    # media resolution fails (including its serialized-size guard).
                    memory_text = canonical_platform_words(contents)
                    # Finish/persist remaining speech before rejecting aggregate
                    # length: a retry may already contain large committed chunks.
                    # Session startup can wait while the owner/channel is revoked.
                    # Refresh trust before any attachment download or cloud ASR,
                    # not only before generation after the media work is done.
                    authorized = await self.authorize(request)
                    if authorized is not True:
                        return outcome("session_busy" if authorized is None else "owner_not_authorized")
                    try:
                        media_options = ({"verified_transcriptions": request.stored_transcriptions}
                                         if any(request.stored_transcriptions) else {})
                        media = await self.resolve_media(request.character, request.contents, **media_options)
                        recognized = media.get("transcriptions", [])
                        if request.stored_transcriptions and len(recognized) == len(request.stored_transcriptions):
                            # These positions were verified/persisted for this row
                            # above. Other cache consumers still write their own row.
                            recognized = [{index: words for index, words in current.items()
                                           if stored.get(index) != words}
                                          for current, stored in zip(recognized, request.stored_transcriptions)]
                        # Reject oversized speech without losing valid siblings.
                        # Keep row/index alignment for Host fingerprint validation;
                        # never mutate the resolver result or truncate sender words.
                        oversized = any(len(words) > settings.PLATFORM_CORE_MAX_TEXT_CHARS
                                        for row in recognized for words in row.values())
                        if oversized:
                            recognized = [{index: words for index, words in row.items()
                                           if len(words) <= settings.PLATFORM_CORE_MAX_TEXT_CHARS}
                                          for row in recognized]
                        # Write valid ASR before input rejection or Core can start.
                        # Temporary write failures remain retryable, not fallback.
                        if any(recognized) and self.persist_speech is not None:
                            try:
                                persisted = await self.persist_speech(request, recognized)
                            except PlatformSpeechValidationError:
                                return outcome("invalid_core_input")
                            except Exception:
                                return outcome("session_busy")
                            if persisted is not True:
                                return outcome("session_busy")
                        if oversized:
                            return outcome("invalid_core_input")
                        from utils.tokenize import truncate_to_tokens
                        if len(media["transcripts"]) != len(request.contents):
                            raise ValueError("invalid_media_transcript_count")
                        # Preserve message order: a later correction must remain
                        # later than the voice message it corrects.
                        words = []
                        for content, speech in zip(request.contents, media["transcripts"]):
                            words.extend([str(content.get("text") or ""), *speech])
                        resolved_memory_text = "\n".join(filter(None, words)).strip()
                        if len(resolved_memory_text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
                            return outcome("invalid_core_input")
                        # Accepted words are never charged to the supplemental
                        # evidence budget. Each media item gets a fair share.
                        extras = [text for text in media["media_texts"] if text]
                        share = settings.PLATFORM_MEDIA_PROMPT_MAX_TOKENS // max(1, len(extras))
                        evidence = "\n".join(truncate_to_tokens(text, share) for text in extras)
                        resolved_turn_text = "\n".join(filter(None, [resolved_memory_text, media["guidance"], evidence]))
                        resolved_images = [image["data"] for image in media["images"]]
                        memory_text, turn_text, turn_images = resolved_memory_text, resolved_turn_text, resolved_images
                    except Exception:
                        # Use the same rendering as Host, with verified speech
                        # in its original message slot, never appended or repeated.
                        # Metadata remains transient; canonical memory is separate.
                        from utils.platform_content import render_platform_content
                        turn_text = "\n".join(render_platform_content(
                            str(content.get("text") or ""), content, transcript_status="transcribed",
                        ) for content in contents)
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
                    try:
                        async with bind_platform_turn(manager, output, access):
                            started = True
                            await manager._process_stream_input({
                                "input_type": "text", "data": turn_text,
                                **({"platform_images": turn_images} if turn_images else {}),
                                "memory_text": memory_text, "source": "platform_owner",
                                "request_id": wire_id,
                            })
                            if output.dispatch_rejected:
                                started = False
                                return outcome("session_busy")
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
