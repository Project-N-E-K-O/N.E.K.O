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
"""External ASR turns, atomic multimodal delivery, and turn frame bus publishing.

Internal mixin composed by ``main_logic.omni_realtime_client._responses``.
Patchable symbols on ``_responses`` (including ``asyncio``, ``base64``,
``json``, ``logger``, ``time``, ``uuid``, ``new_client_item_id``,
``OMNI_WS_FRAME_LIMIT_BYTES``, ``MAX_MULTIMODAL_TURN_IMAGES``,
``TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES``, ``fit_images_to_turn_budget``,
``GEMINI_TURN_IMAGE_MIME``, and ``MultimodalTurnDelivery``) are resolved
lazily via function-local ``from . import _responses as _responses_facade``
imports so monkeypatches on ``main_logic.omni_realtime_client._responses``
remain effective without creating circular top-level imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional, Sequence

if TYPE_CHECKING:
    import asyncio


class _ResponseExternalTurnsMixin:
    async def submit_external_text_turn(self, text: str, *, turn_id: str):
        """Persist one completed ASR turn and request a reply.

        The transcript is stored as a user conversation item, then a bare
        ``response.create`` is issued — the same pattern as
        ``create_response`` and the proactive inject path. Do not attach
        per-response ``response.instructions`` here: OpenAI Realtime and
        compatible protocols treat them as a replacement for the session
        instructions (the persona system prompt), not an addition. Item
        transport loss is covered by the arbiter's item-ack barrier. The
        caller must pass only a Smart Turn completion, never an ASR partial
        or segment final.
        """
        from . import _responses as _responses_facade
        if getattr(self, "_is_gemini", False):
            raise RuntimeError(
                "external ASR text turns use the existing Gemini SDK path"
            )

        import hashlib

        clean = str(text or "").strip()
        if not clean:
            raise ValueError("external ASR turn must not be empty")
        if len(clean) > 8_000:
            raise ValueError("external ASR turn exceeds the 8000 character budget")
        stable_turn_id = str(turn_id or "").strip()
        if not stable_turn_id:
            raise ValueError("external ASR turn_id must not be empty")
        if getattr(self, "_is_openai_live", False) is True:
            return await self.submit_external_voice_turn(clean, turn_id=stable_turn_id)

        self.note_user_turn_started()

        event_suffix = _responses_facade.uuid.uuid4().hex
        item_id = _responses_facade.new_client_item_id()
        expected_item_id = item_id
        item_event = {
            "type": "conversation.item.create",
            "event_id": f"event_asr_item_{event_suffix}",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": clean}],
            },
        }
        if expected_item_id is not None:
            item_event["item"]["id"] = item_id
        response_event = {
            "type": "response.create",
            "event_id": f"event_asr_response_{event_suffix}",
        }
        text_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:8]
        _responses_facade.logger.info(
            "external_turn queued turn=%s chars=%d hash=%s",
            stable_turn_id,
            len(clean),
            text_hash,
        )
        arbiter = self._ensure_response_arbiter()
        ticket = await arbiter.enqueue(
            source="external_asr",
            events_before_response=(item_event,),
            response_event=response_event,
            ack_expected=True,
            expected_item_id=expected_item_id,
            expected_item_role="user",
            priority=0,
        )
        # Speech-start pauses dispatch. Resume only after this priority-0 user
        # turn is present, so queued proactive work cannot win the race. An
        # older completed turn may still be ahead of a newer paused turn in
        # the serial transcript dispatcher; let that ticket through, then
        # restore the newer pause. Before selecting again, the arbiter
        # explicitly yields to this ticket's waiter; its post-selection gate
        # then returns any concurrently blocked work without charging the
        # fairness allowance.
        active_pause_id = getattr(self, "_external_voice_turn_pause_id", None)
        if active_pause_id == stable_turn_id:
            self._external_voice_turn_pause_id = None
        arbiter.allow_ticket_while_paused(ticket)
        if active_pause_id in (None, stable_turn_id):
            arbiter.resume_dispatch()
        try:
            await ticket.sent
        except _responses_facade.asyncio.CancelledError:
            await arbiter.cancel_ticket(ticket)
            raise
        finally:
            # Re-arm the newer turn's pause on the failure path too: a
            # transport error (or a newer prepare's cancel_current) can fail
            # ``ticket.sent`` after the resume above already released that
            # newer turn's pause, and without this re-pause queued proactive
            # work could dispatch ahead of that turn's user text.
            if (
                active_pause_id is not None
                and active_pause_id != stable_turn_id
                and getattr(self, "_external_voice_turn_pause_id", None)
                == active_pause_id
            ):
                arbiter.pause_dispatch(active_pause_id)
        return ticket

    @staticmethod
    def _decode_multimodal_turn_image(image_b64: str) -> bytes:
        """Validate one image payload before it can enter provider history."""
        from . import _responses as _responses_facade

        from utils.screenshot_utils import MAX_BASE64_SIZE

        if not isinstance(image_b64, str) or not image_b64:
            raise ValueError("multimodal turn image must not be empty")
        if len(image_b64) > MAX_BASE64_SIZE:
            raise ValueError("multimodal turn image exceeds the payload budget")
        try:
            return _responses_facade.base64.b64decode(image_b64, validate=True)
        except (ValueError, TypeError) as exc:
            raise ValueError("multimodal turn image is not valid base64") from exc

    @classmethod
    def _normalize_multimodal_turn_images(
        cls,
        images: str | Sequence[str],
    ) -> tuple[tuple[str, ...], tuple[bytes, ...]]:
        """Validate the turn's frames and hold them to the per-turn cap.

        Core samples one utterance down to first/middle/last before it gets
        here. This is the provider-side floor for that contract: whatever the
        caller passes, at most ``MAX_MULTIMODAL_TURN_IMAGES`` frames may enter
        provider history, and provider history cannot be edited afterwards.
        """
        from . import _responses as _responses_facade

        if isinstance(images, str):
            images = (images,)
        staged = tuple(images or ())
        if not staged:
            raise ValueError("multimodal turn requires at least one image")
        if len(staged) > _responses_facade.MAX_MULTIMODAL_TURN_IMAGES:
            _responses_facade.logger.warning(
                "external_multimodal_turn over the per-turn image cap: "
                "%d supplied, keeping the first %d",
                len(staged),
                _responses_facade.MAX_MULTIMODAL_TURN_IMAGES,
            )
            staged = staged[:_responses_facade.MAX_MULTIMODAL_TURN_IMAGES]
        return staged, tuple(
            cls._decode_multimodal_turn_image(image) for image in staged
        )

    async def submit_multimodal_turn(
        self,
        text: str,
        images: str | Sequence[str],
        *,
        turn_id: str,
        visual_still_owned=None,
        screen_consent_holds=None,
        image_request_ids: Sequence[str | None] = (),
        source: str | None = None,
    ):
        """Submit one atomic raw-image + external-ASR user turn.

        Unsupported Realtime protocols fail closed so Core can hand the whole
        turn to an Offline VLM. This method never invokes the annotation model
        and never degrades a visual turn into text-only input.

        Two caller predicates are re-checked across this method's awaits:
        ``visual_still_owned`` False (a successor utterance took the frames)
        drops every frame; ``screen_consent_holds`` False (screen consent was
        revoked) drops only the live frames. ``image_request_ids`` (aligned
        with ``images``) marks the screenshots the user attached; those stay.
        A frame without a request_id counts as live.
        """
        from . import _responses as _responses_facade

        if self.get_multimodal_turn_delivery() is not (
            _responses_facade.MultimodalTurnDelivery.DIRECT_ATOMIC
        ):
            raise RuntimeError("realtime multimodal turn requires VLM handoff")
        clean = str(text or "").strip()
        if not clean:
            raise ValueError("external ASR turn must not be empty")
        if len(clean) > 8_000:
            raise ValueError("external ASR turn exceeds the 8000 character budget")
        stable_turn_id = str(turn_id or "").strip()
        if not stable_turn_id:
            raise ValueError("external voice turn_id must not be empty")
        # This turn's channel label, fixed before ANY await below.
        #
        # The caller passes ``MultimodalTurn.source`` -- the value frozen with
        # these very frames, and the only one that truly belongs to this turn.
        # The live fallback is read here too, for the same reason: trimming,
        # the arbiter queue and the SDK send are all awaits, and _transport
        # overwrites _latest_image_source on every staged frame. Reading it at
        # the publish point reads the channel the session moved on to. The
        # frames would be right and the label wrong -- and a plugin filtering
        # the bus by source is exactly who gets the wrong ones.
        frame_source = str(
            source or getattr(self, "_latest_image_source", "") or "unknown"
        )
        staged_images, images_bytes = self._normalize_multimodal_turn_images(
            images
        )
        # Per staged frame: True for a screenshot the user attached.
        _request_ids = tuple(image_request_ids or ())
        user_flags = tuple(
            index < len(_request_ids) and _request_ids[index] is not None
            for index in range(len(staged_images))
        )

        if self._is_gemini:
            # Above limits only image **count** and **individual** size; three valid frames can still total nearly
            # 30 MB. WebSocket later recompresses/drops frames by aggregate size; Offline uses
            # fit_images_to_turn_budget. Only Gemini directly passes bytes to
            # send_client_content() without an aggregate gate, so provider rejects the whole oversized request,
            # losing the user's turn.
            #
            # Use Offline's ladder: sample, compress, and drop only as last resort, keeping at least one image.
            # Another utterance may become current during image compression.
            # Dropping stale frames still sends the original utterance's text.
            prepared_input = (self._read_host_turn_id(), self._connection_generation)
            _fitted, _notice = await _responses_facade.fit_images_to_turn_budget(
                list(staged_images),
                _responses_facade.TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
            )
            if _notice:
                # This path lacks on_status_message and logs only, but severity must follow
                # user_visible: routine normalization occurs every turn, so warning would flood
                # logs; only actual image loss deserves warning.
                _emit = (
                    _responses_facade.logger.warning if _notice.get("user_visible") else _responses_facade.logger.info
                )
                _emit(
                    "Gemini multimodal turn fitted for the %d-byte aggregate "
                    "budget: %d -> %d image(s) "
                    "(normalized=%s sampled=%s compressed=%s dropped=%d)",
                    _responses_facade.TURN_ATTACHED_IMAGE_MAX_TOTAL_BYTES,
                    _notice["original_count"],
                    _notice["final_count"],
                    _notice.get("normalized"),
                    _notice["sampled"],
                    _notice["compressed"],
                    _notice["dropped"],
                )
                images_bytes = tuple(
                    self._decode_multimodal_turn_image(image)
                    for image in _fitted
                )
                # The ladder never samples here (the per-turn cap equals its
                # sample size) and only ever drops from the front, so the
                # survivors are the tail of the staged frames.
                # A sampled ladder (should the cap ever exceed the sample size)
                # breaks that mapping: count every frame as live then.
                user_flags = (
                    user_flags[len(user_flags) - len(images_bytes):]
                    if len(images_bytes) <= len(user_flags)
                    and not _notice.get("sampled")
                    else (False,) * len(images_bytes)
                )
                # Above asyncio.to_thread compresses several MB-sized screenshots, a real, lengthy yield
                # during which a successor utterance can complete _begin_core_multimodal_turn (synchronously invalidating
                # this turn's record) + prepare_external_voice_turn +
                # handle_interruption. The paths do not mutually exclude (first takes no swap lock,
                # this function no turn-admission lock). Without rechecking, frames no longer owned by
                # this turn reach provider without any signal to Core, so existing text-only
                # degradation cannot run.
                #
                # Use caller-supplied visual_still_owned, same criterion as Offline handoff
                # (asr_runtime.py's lambda: not visual_ownership_lost()).
                # Deliberately do **not** proxy with _tool_scope_generation: create_response and
                # submit_external_text_turn also advance it, falsely degrading this turn
                # even without a successor voice turn.
                #
                # Dropping frames degrades to text only, still sending speech, consistent with this PR's three other ownership checks.
                #
                # Warning: recheck **not** here but inside _submit_external_gemini_turn,
                # immediately before SDK send, for two reasons:
                #   1. Here it would be inside `if _notice:`, never running without image trimming;
                #   2. Another yield follows at _submit_external_gemini_turn's initial
                #      _await_gemini_external_quarantine(), where a successor turn may
                #      invalidate this turn's record.
            await self._submit_external_gemini_turn(
                clean,
                prepared_input=prepared_input,
                images_bytes=images_bytes,
                visual_still_owned=visual_still_owned,
                screen_consent_holds=screen_consent_holds,
                image_user_flags=user_flags,
                turn_id=stable_turn_id,
                source=frame_source,
            )
            return None
        if self.ws is None or self._fatal_error_occurred:
            raise RuntimeError("realtime websocket is not connected")

        import hashlib

        event_suffix = _responses_facade.uuid.uuid4().hex
        item_id = _responses_facade.new_client_item_id()
        item_event = {
            "type": "conversation.item.create",
            "event_id": f"event_asr_multimodal_item_{event_suffix}",
            "item": {
                "id": item_id,
                "type": "message",
                "role": "user",
                # Beginning/middle/end share one user item: an utterance spans time, so three frames in
                # temporal order before transcript tell the model which visuals accompany it.
                # Still trigger one response only.
                "content": [
                    *(
                        {
                            "type": "input_image",
                            "image_url": "data:image/jpeg;base64," + image,
                        }
                        for image in staged_images
                    ),
                    {"type": "input_text", "text": clean},
                ],
            },
        }
        response_event = {
            "type": "response.create",
            "event_id": f"event_asr_multimodal_response_{event_suffix}",
        }
        # Check transport limit here rather than waiting for send_event. That path only returns
        # False on failure, ignored by arbiter _worker_send; after dropping the whole
        # conversation.item.create including transcript, it still sends
        # response.create, giving an answer unrelated to this utterance.
        #
        # Recompress/drop frames early (helper mutates item_event in place so send_event
        # does not repeat it). Raise if even one image cannot fit, letting Core use existing whole-turn
        # fail-closed handling (ASR_MULTIMODAL_TURN_FAILED), rather than silent text-only degradation,
        # explicitly forbidden by this PR.
        # Warning: degrade **before** size checking. Lost-ownership frames will not be sent,
        # so remove first; otherwise frames destined for discard that cannot fit would raise
        # RealtimeImagePayloadTooLargeError and fail the whole turn (Core's
        # ASR_MULTIMODAL_TURN_FAILED), instead of text-only degradation with speech still sent.
        #
        # The user's own screenshots are tracked by part identity: the shrink
        # step rewrites image_url in place and removes whole parts, so identity
        # is what survives it. A part not listed here counts as live.
        user_image_parts = [
            part
            for part, is_user in zip(
                (
                    part
                    for part in item_event["item"]["content"]
                    if part.get("type") == "input_image"
                ),
                user_flags,
            )
            if is_user
        ]

        def _downgrade_if_visual_ownership_lost(event: Dict[str, Any]) -> None:
            if visual_still_owned is not None and not visual_still_owned():
                keep_user_frames = False
                reason = "lost visual ownership; submitting text-only"
            elif screen_consent_holds is not None and not screen_consent_holds():
                # Screen consent revoked: live frames go, the user's own
                # screenshots stay.
                keep_user_frames = True
                reason = "saw screen consent revoked; dropping live frames"
            else:
                return
            _item = event.get("item")
            if not isinstance(_item, dict):
                return
            _content = _item.get("content")
            if not isinstance(_content, list):
                return
            _kept = [
                part
                for part in _content
                if not (
                    isinstance(part, dict)
                    and part.get("type") == "input_image"
                    and not (
                        keep_user_frames
                        and any(part is user for user in user_image_parts)
                    )
                )
            ]
            if len(_kept) != len(_content):
                _responses_facade.logger.info(
                    "external multimodal turn %s %s",
                    stable_turn_id,
                    reason,
                )
                _item["content"] = _kept

        # Run twice at different positions for different purposes:
        #   Here before enqueue: cover recompression/frame-dropping to_thread yield above and
        #     reduce payload before occupying an arbiter slot;
        #   pre_commit before dispatch/_worker_send: cover waits inside arbiter
        #     (active response completion, send semaphore), beyond caller's reach.
        # Both remove only images and retain transcript, never reject the whole item; rejection occurs **after commit**,
        # requiring compensating-deletion acknowledgement before degradation (issue #2982).
        _downgrade_if_visual_ownership_lost(item_event)

        item_payload = _responses_facade.json.dumps(item_event)
        if len(item_payload) > _responses_facade.OMNI_WS_FRAME_LIMIT_BYTES:
            # The shrink drops the oldest parts (a user screenshot included)
            # before it gives up; keep the part list to undo that if it fails.
            parts_before_shrink = list(item_event["item"]["content"])
            shrunk = await _responses_facade.asyncio.to_thread(
                self._try_shrink_image_payload,
                item_event,
                item_payload,
            )
            if shrunk is None:
                # The recompression yielded to a worker thread: a revocation
                # or ownership loss meanwhile may remove the frames that did
                # not fit. Put back what the failed shrink removed (the parts
                # keep their recompressed data), re-run the downgrade, and
                # only fail the turn when what is left still exceeds the limit.
                item_event["item"]["content"] = parts_before_shrink
                _downgrade_if_visual_ownership_lost(item_event)
                if len(_responses_facade.json.dumps(item_event)) > _responses_facade.OMNI_WS_FRAME_LIMIT_BYTES:
                    from ._transport import RealtimeImagePayloadTooLargeError

                    raise RealtimeImagePayloadTooLargeError(
                        "multimodal turn item exceeds the realtime frame limit"
                    )
                # The shrink already warned that it dropped the item; say
                # that the turn still goes.
                _responses_facade.logger.info(
                    "external multimodal turn %s: shrink failed; sending after "
                    "the visual downgrade",
                    stable_turn_id,
                )
        text_hash = hashlib.sha256(clean.encode("utf-8")).hexdigest()[:8]
        _responses_facade.logger.info(
            "external_multimodal_turn queued turn=%s chars=%d images=%d hash=%s",
            stable_turn_id,
            len(clean),
            # What is left after the pre-enqueue downgrade, not what came in.
            sum(
                1
                for part in item_event["item"]["content"]
                if isinstance(part, dict) and part.get("type") == "input_image"
            ),
            text_hash,
        )
        # Final visual-ownership recheck before arbiter submission, symmetric with Gemini path.
        #
        # Recompression/frame dropping above runs through asyncio.to_thread, a real yield. Successor turn's
        # _begin_core_multimodal_turn **synchronously** invalidates this turn's record,
        # but subsequent prepare_external_voice_turn may still wait for turn-admission lock,
        # leaving _external_voice_turn_pause_id unchanged. admission_check below
        # would pass using that stale pause id, sending expired frames into provider history. The two criteria
        # act at different times; admission_check cannot cover this interval.
        #
        # Remove images in place while retaining transcript instead of admission_check rejecting the whole item:
        # that rejection happens **after commit**, requiring compensating-deletion confirmation (issue #2982),
        # far costlier than removing frames before commit. Frame loss degrades only visuals; speech still sends.
        arbiter = self._ensure_response_arbiter()
        # send_event's boolean is the only place the transport ever says "these
        # bytes left the socket", and the arbiter drops it on the floor
        # (_send_queued_event awaits the sender and ignores what it returns).
        # So ``ticket.sent`` resolving is not by itself proof that the item was
        # written: a retired ws or an earlier fatal error makes send_event
        # return False and dispatch carries on regardless. The frames bus may
        # only carry frames the provider actually received, so keep this turn's
        # own write result and publish on that.
        item_delivered = False

        async def _send_turn_event(event: Dict[str, Any]):
            nonlocal item_delivered
            written = await self.send_event(
                event,
                pre_send=_downgrade_if_visual_ownership_lost,
            )
            # The same sender carries response.create; only the item event says
            # anything about frames.
            if event is item_event:
                item_delivered = bool(written)
            return written

        ticket = await arbiter.enqueue(
            source="external_asr_multimodal",
            events_before_response=(item_event,),
            response_event=response_event,
            ack_expected=True,
            expected_item_id=item_id,
            expected_item_role="user",
            priority=0,
            admission_check=lambda: getattr(
                self,
                "_external_voice_turn_pause_id",
                None,
            ) in (None, stable_turn_id),
            pre_commit=_downgrade_if_visual_ownership_lost,
            # Third and final check: after arbiter passes to transport, send_event still awaits
            # _send_semaphore; ownership can change during that wait too, and payload serializes only after
            # semaphore acquisition. Use per-ticket event_sender introduced by main (#2837)
            # to carry the same degradation function into that critical section (see _send_turn_event above),
            # naturally reflecting its result in serialization.
            event_sender=_send_turn_event,
        )
        active_pause_id = getattr(self, "_external_voice_turn_pause_id", None)
        if active_pause_id == stable_turn_id:
            self._external_voice_turn_pause_id = None
        arbiter.allow_ticket_while_paused(ticket)
        if active_pause_id in (None, stable_turn_id):
            arbiter.resume_dispatch()
        try:
            await ticket.sent
        except _responses_facade.asyncio.CancelledError:
            await arbiter.cancel_ticket(ticket)
            raise
        finally:
            if (
                active_pause_id is not None
                and active_pause_id != stable_turn_id
                and getattr(self, "_external_voice_turn_pause_id", None)
                == active_pause_id
            ):
                arbiter.pause_dispatch(active_pause_id)
        # Only here, and only on the path where ``ticket.sent`` resolved without
        # raising. Everything that could still have removed or rewritten a frame
        # has already run against this very dict -- both ownership downgrades
        # strip input_image parts in place, send_event's recompression rewrites
        # the survivors in place -- and nothing mutates it afterwards. So the
        # parts left in ``item_event`` are exactly the pictures the provider
        # got. Publishing any earlier would put frames on the bus that were
        # never sent, which is the one thing this bus must never do.
        #
        # Read the bytes out HERE, synchronously, and hand only that snapshot
        # to the background publish. Two separate reasons, and both have to
        # hold at once:
        #
        #   * The publish may not sit in this turn's return path.
        #     publish_session_event_threadsafe hands a cross-thread publish to
        #     the bridge's owner loop through an un-timed
        #     run_coroutine_threadsafe, so a stalled bridge would hold up a
        #     turn the provider has already taken. _transport's ambient-frame
        #     publish settled this same question the same way.
        #   * A task that read ``item_event`` later would read it after this
        #     turn let go of the loop, and whatever ran in between would
        #     silently become "what the provider got". The extraction is the
        #     part that must stay here; only the publish moves off.
        if item_delivered:
            self._schedule_turn_frame_publish(
                self._delivered_multimodal_frames(item_event),
                turn_id=stable_turn_id,
                source=frame_source,
            )
        return ticket

    def _delivered_multimodal_frames(
        self,
        item_event: Dict[str, Any],
    ) -> list[tuple[str, str]]:
        """Read a delivered turn's surviving frames out of the item it sent.

        The WebSocket half of the independent-ASR frame publish; Gemini's is
        ``_gemini_delivered_frames``. It matters on its own because these
        frames never pass through ``stream_image``: an external-ASR turn hands
        the sampled frames and the transcript to the provider as one item, and
        that mode also arms the raw-visual fence, so ``stream_image`` refuses
        every ambient frame -- between the two of them, these turns are the
        only frame channel a plugin can see at all.

        Reads the item that was sent rather than the caller's staged images on
        purpose. A turn that lost visual ownership had its ``input_image``
        parts stripped out of this dict, and an oversized one had them
        recompressed -- or the oldest ones dropped -- in place. The staged
        copies are therefore neither the right pictures nor the right set.

        Synchronous, and it has to stay that way. The caller runs this in the
        context that owns ``item_event``, where nothing else can be touching
        it, and hands the returned snapshot -- never the dict -- to the
        background publish. Deferring the read into that task would publish
        whatever a later turn happened to leave in the dict, and "only what the
        provider got" would stop being true with nothing going red.
        """

        item = item_event.get("item")
        content = item.get("content") if isinstance(item, dict) else None
        if not isinstance(content, list):
            return []
        frames: list[tuple[str, str]] = []
        for part in content:
            if not isinstance(part, dict) or part.get("type") != "input_image":
                continue
            url = part.get("image_url")
            if not isinstance(url, str) or not url.startswith("data:"):
                continue
            header, _, payload = url.partition(",")
            if not payload:
                continue
            # "data:image/jpeg;base64" -> "image/jpeg". Read the mime back out
            # instead of assuming JPEG: recompression rewrites the payload but
            # keeps whatever prefix the part was built with.
            mime = header[len("data:"):].split(";", 1)[0].strip() or "image/jpeg"
            frames.append((mime, payload))
        return frames

    def _schedule_turn_frame_publish(
        self,
        frames: list[tuple[str, str]],
        *,
        turn_id: Optional[str],
        source: str,
    ) -> Optional[asyncio.Task]:
        """Hand one turn's already-extracted frames to the bus, off that turn.

        Fire-and-forget, the same shape ``_transport`` uses for ambient frames
        and for the same reason: the publish can end up on another loop
        (``publish_session_event_threadsafe`` forwards a cross-thread call
        through an un-timed ``run_coroutine_threadsafe``), and a stalled bridge
        must never be able to stall a turn the provider already accepted.
        Copying a frame is not a reason to slow down or fail a delivery that
        already succeeded, so the scheduling itself is guarded too.

        ``frames`` must already be a snapshot taken by the caller, and so
        must ``source``. Handing live state here -- the outgoing item, a
        staging list, ``_latest_image_source`` -- would let a later turn
        rewrite it before the task runs.

        Returns the task so callers that need to join it (tests, teardown) can;
        nothing on the turn path awaits it.
        """
        from . import _responses as _responses_facade

        if not frames:
            return None
        try:
            return self._fire_frame_copy(
                self._publish_turn_frames_task(
                    frames,
                    turn_id=turn_id,
                    # Passed in, never read here. This runs AFTER the send
                    # await, and _latest_image_source is live session state
                    # that the next staged frame overwrites -- sampling at
                    # this point files the turn's pictures under whatever
                    # channel the session moved on to while it waited. The
                    # caller froze it with the turn; see submit_multimodal_turn.
                    source=source,
                )
            )
        except Exception as exc:
            _responses_facade.logger.debug(
                "frames bus publish not scheduled for turn %s: %s", turn_id, exc
            )
            return None

    async def _publish_turn_frames_task(
        self,
        frames: list[tuple[str, str]],
        *,
        turn_id: Optional[str],
        source: str,
    ) -> None:
        """Run one turn's frame publish in the background. Never raises.

        The outer of the two layers. ``_publish_turn_frames`` already swallows
        a publisher that fails mid-loop, but the function-local bus import and
        everything else ahead of that loop sit outside it, and an escape here
        would surface as an unretrieved task exception instead of as the failed
        turn it must never become.
        """
        from . import _responses as _responses_facade

        try:
            await self._publish_turn_frames(frames, turn_id=turn_id, source=source)
        except _responses_facade.asyncio.CancelledError:
            raise
        except Exception as exc:
            _responses_facade.logger.debug(
                "frames bus publish failed for turn %s: %s", turn_id, exc
            )

    async def _publish_turn_frames(
        self,
        frames: list[tuple[str, str]],
        *,
        turn_id: Optional[str],
        source: str,
    ) -> int:
        """Hand one delivered turn's frames to the plugin bus. Never raises.

        Shared by both external-ASR routes -- the WebSocket item and the Gemini
        SDK turn -- so the two cannot drift into publishing different record
        shapes for what is, from a plugin's side, the same event.

        ``source`` is passed in rather than read off the session here: this
        runs in a background task, and every field of the record has to be the
        one that was true at delivery.
        """
        from . import _responses as _responses_facade

        # Function-local import: agent_event_bus pulls in pyzmq, and the
        # realtime client sits on the startup import chain.
        from main_logic.agent_event_bus import (
            publish_provider_frame_observed_best_effort,
        )

        # The capture channel staging recorded ("screen" / "camera"). The
        # sampled frames of one utterance come off that same channel, and there
        # is no per-frame source to read here, so this is the honest label
        # rather than a category invented at this layer.
        published = 0
        for mime, image_b64 in frames:
            # No captured_at and no generation: the only per-frame clock this
            # layer can reach (_latest_image_captured_at) is time.monotonic(),
            # while the store indexes captured_at as a wall clock -- a monotonic
            # reading there would file every frame near the epoch. The forwarder
            # stamps arrival time instead, and turn_id is what ties these frames
            # to the turn they were sent with. The character name comes off the
            # session: frames/all is shared, so without it a plugin cannot tell
            # one character's pictures from another's.
            try:
                if await publish_provider_frame_observed_best_effort(
                    getattr(self, "lanlan_name", None),
                    image_base64=image_b64,
                    source=source,
                    turn_id=turn_id,
                    mime=mime,
                ):
                    published += 1
            except _responses_facade.asyncio.CancelledError:
                raise
            except Exception as exc:
                # One failure means the bus itself is unreachable; retrying the
                # remaining frames would only repeat it.
                _responses_facade.logger.debug(
                    "frames bus publish failed for turn %s: %s", turn_id, exc
                )
                break
        return published

    async def prepare_external_voice_turn(self, *, turn_id: str) -> bool:
        """Prepare one external ASR turn; report an in-place reconnect.

        Gemini quarantine may retire and replace the SDK connection on this
        same client instance.  The Core owner uses the returned flag to replace
        the receive task that captured the retired session.
        """

        stable_turn_id = str(turn_id or "").strip()
        if not stable_turn_id:
            raise ValueError("external voice turn_id must not be empty")
        if getattr(self, "_is_gemini_duplex", False) is True:
            raise RuntimeError("Gemini Duplex requires native microphone input")
        if getattr(self, "_is_openai_live", False) is True:
            await self.cancel_response()
            return False
        connection_generation = self._connection_generation
        async with self._ensure_turn_admission_lock():
            if self._is_gemini:
                self._start_gemini_external_submit_quarantine()
                await self._await_gemini_external_quarantine()
                await self._cancel_gemini_proactive_submit()
                proactive_outcome = getattr(
                    self,
                    "_gemini_proactive_outcome",
                    None,
                )
                proactive_quarantine = getattr(
                    self,
                    "_gemini_proactive_quarantine_task",
                    None,
                )
                if (
                    proactive_outcome is not None
                    and (
                        proactive_quarantine is None
                        or proactive_quarantine.done()
                    )
                ):
                    # SDK-send completion is not a Gemini lifecycle terminal.
                    # Until first content / turn_complete / interrupted arrives,
                    # the accepted proactive turn still owns this unscoped SDK
                    # session. Quarantine that outcome before admitting an
                    # external-ASR successor, just as the in-flight cancellation
                    # path does.
                    proactive_quarantine = self._fire_task(
                        self._interrupt_and_quarantine_gemini_proactive_outcome(
                            proactive_outcome[0],
                            error_msg=(
                                "Gemini proactive turn was superseded by "
                                "external voice input"
                            ),
                        )
                    )
                    self._gemini_proactive_quarantine_task = proactive_quarantine
                await self._await_gemini_proactive_quarantine()
            # Warning: announce new user turn only **after** Gemini quarantine above.
            # note_user_turn_started() advances _tool_scope_generation, while
            # _interrupt_and_quarantine_gemini_proactive_outcome's first gate
            # scope_still_ours() compares recorded owner scope against it. Advancing first
            # always mismatches, making quarantine take retire_without_touching_the_live_turn every time,
            # never sending client_content interruption. The proactive turn accepted by SDK and still
            # generating is thus never interrupted; external ASR overlays another turn on the same unscoped SDK
            # session, interleaving their audio/text, exactly what this fence prevents.
            # Quarantine targets the **previous proactive turn**, so finish it under that turn's
            # scope before this turn truly starts.
            self.note_user_turn_started()
            preparation_arbiter = None
            preparation_token = None
            try:
                if not self._is_gemini:
                    arbiter = self._ensure_response_arbiter()
                    self._external_voice_turn_pause_id = stable_turn_id
                    preparation_token = arbiter.begin_turn_preparation(stable_turn_id)
                    preparation_arbiter = arbiter
                    # Only cancel something the provider is already acting on.
                    # Independent ASR cuts one spoken sentence into several
                    # turns, so this prepare routinely lands while the
                    # *previous* turn's reply is still parked before its first
                    # send. Cancelling that is not barge-in: nothing is being
                    # said over the user, and the turn it discards is a
                    # complete sentence that then never gets answered at all.
                    # Leave it queued -- the lane is serial, and this turn's
                    # own ticket is priority 0.
                    if arbiter.has_live_response or (
                        arbiter.current_source is not None
                        and arbiter.current_source != "external_asr"
                    ):
                        await arbiter.cancel_current(reason="external_asr_prepare")
                await self.handle_interruption()
            except BaseException:
                self.abandon_external_voice_turn(stable_turn_id)
                raise
            finally:
                if preparation_arbiter is not None:
                    preparation_arbiter.end_turn_preparation(preparation_token)
        return self._connection_generation != connection_generation

    def abandon_external_voice_turn(self, turn_id: str | None = None) -> None:
        """Release an external-ASR dispatch pause, optionally by turn key."""

        if self._is_gemini:
            return
        current_turn_id = getattr(self, "_external_voice_turn_pause_id", None)
        if turn_id is not None and str(turn_id).strip() != current_turn_id:
            return
        self._external_voice_turn_pause_id = None
        arbiter = getattr(self, "_response_arbiter", None)
        if arbiter is None:
            if current_turn_id is None:
                return
            arbiter = self._ensure_response_arbiter()
        arbiter.resume_dispatch()

    async def _submit_external_gemini_turn(
        self,
        text: str,
        *,
        prepared_input: tuple[str | None, int] | None = None,
        images_bytes: tuple[bytes, ...] = (),
        visual_still_owned=None,
        screen_consent_holds=None,
        image_user_flags: tuple[bool, ...] = (),
        turn_id: Optional[str] = None,
        source: str | None = None,
    ) -> None:
        """Submit one external-ASR turn through the owned Gemini lifecycle.

        ``image_user_flags`` (aligned with ``images_bytes``) marks the
        screenshots the user attached; see ``submit_multimodal_turn`` for the
        two predicates.
        """
        from . import _responses as _responses_facade

        # Same rule as submit_multimodal_turn: fix the channel label before
        # this function's own first await (_await_gemini_external_quarantine).
        # The text-only entry carries neither a source nor frames, so the
        # publish below never fires for it; the fallback only keeps that path
        # readable.
        frame_source = str(
            source or getattr(self, "_latest_image_source", "") or "unknown"
        )
        from ._shared import GeminiExternalInput

        # Capture before any wait: a newer input can take the host ID while
        # the previous external turn is being retired.
        if prepared_input is None:
            prepared_input = (self._read_host_turn_id(), self._connection_generation)
        speech_id, prepared_connection = prepared_input
        submit_task = _responses_facade.asyncio.current_task()
        # Previous external turn may still await its terminal event: overlapping utterance B's prepare can run
        # **before** A's SDK send, when no token exists to quarantine, so prepare's
        # quarantine does nothing. Overwriting A's live token here would leave both turns active,
        # interleaving responses or letting A's terminal also clear B's ownership.
        #
        # Reuse prepare's quarantine criterion: settle the old token and retire this connection.
        # This file already concludes that connection is the smallest scope proving old-turn late content cannot leak into
        # successors (see _quarantine_gemini_external_submit).
        if getattr(self, "_gemini_external_outcome_token", None) is not None:
            self._start_gemini_external_submit_quarantine()
            await self._await_gemini_external_quarantine()

        # Cancellation while Core joins the old listener leaves no submission
        # token. The next send must still recover this connection's listener.
        generation = self._connection_generation
        restart = self.on_external_submit_reconnect
        if self._gemini_listener_pending == generation and restart is not None:
            connection = self._gemini_session
            if (
                connection is None
                or not await restart()
                or generation != self._connection_generation
                or connection is not self._gemini_session
                or self._gemini_external_outcome_token is not None
            ):
                raise RuntimeError("Gemini external input lost its receive loop")
        # An external-ASR turn **is** a new user utterance, but bypasses
        # _transport's _user_recent_activity_time update sites (audio never reaches provider).
        # Without updating, _is_new_turn classifies its first content as late continuation: _interrupted suppresses
        # content, debt remains, then its own terminal consumes debt and skips settlement,
        # leaving token forever and session pinned busy, silencing proactive speech permanently.
        # Final visual-ownership check before sending. The preceding
        # _await_gemini_external_quarantine() genuinely yields (waits while previous token remains
        # until quarantine finishes), letting successor turn invalidate this record during the wait.
        # Same criterion as image budgeting: dropping frames degrades to text, still sends speech.
        if (
            images_bytes
            and visual_still_owned is not None
            and not visual_still_owned()
        ):
            _responses_facade.logger.info(
                "Gemini external turn lost visual ownership before the SDK "
                "send; submitting text-only"
            )
            images_bytes = ()
        elif (
            images_bytes
            and screen_consent_holds is not None
            and not screen_consent_holds()
        ):
            # Screen consent revoked (e.g. during the compression above): only
            # the live frames go; the user's own screenshots stay. Misaligned
            # flags count every frame as live.
            flags = tuple(image_user_flags or ())
            if len(flags) != len(images_bytes):
                flags = (False,) * len(images_bytes)
            kept_images = tuple(
                image for image, is_user in zip(images_bytes, flags) if is_user
            )
            if len(kept_images) != len(images_bytes):
                _responses_facade.logger.info(
                    "Gemini external turn saw screen consent revoked before "
                    "the SDK send; dropping %d live frame(s)",
                    len(images_bytes) - len(kept_images),
                )
            images_bytes = kept_images
        self._user_recent_activity_time = _responses_facade.time.time()
        self._gemini_external_submit_task = submit_task
        # Quarantine can reconnect this client. Only the connection actually
        # receiving the submission may answer it.
        outcome_token = GeminiExternalInput(speech_id, prepared_connection, self._connection_generation)
        self._gemini_external_outcome_token = outcome_token
        accepted = False
        quarantined = False
        try:
            await self._gemini_send_user_turn(
                text,
                images_bytes=images_bytes,
            )
            accepted = True
        except _responses_facade.asyncio.CancelledError:
            # Cancellation ends only **our await**; Gemini may already have accepted the turn:
            # TranscriptDispatcher.invalidate_all() propagates cancellation through worker to
            # here after send already reached SDK. Settling token as unsent falsely claims
            # no turn remains in flight, so next prepare skips quarantine and late transcript/response
            # leaks into the successor.
            #
            # Preserve token and arm quarantine in place; it joins this submit task,
            # settles token, and retires connection, so the busy flag cannot remain stuck permanently
            # (is_active_response() reads this token). Symmetric with proactive path's
            # CancelledError handling and criterion.
            #
            # Do not use _start_gemini_external_submit_quarantine: its self-protection
            # 'submit_task is asyncio.current_task() → return' makes calls from here
            # no-op. Fire quarantine body directly and let it join us.
            quarantined = True
            _existing = getattr(self, "_gemini_external_quarantine_task", None)
            if _existing is None or _existing.done():
                self._gemini_external_quarantine_task = self._fire_task(
                    self._quarantine_gemini_external_submit(
                        submit_task,
                        outcome_token,
                    )
                )
            raise
        finally:
            if getattr(self, "_gemini_external_submit_task", None) is submit_task:
                self._gemini_external_submit_task = None
            if not accepted and not quarantined:
                # Settle immediately only on synchronous send failure (direct provider rejection): turn was truly not accepted.
                self._settle_gemini_external_turn(outcome_token)
        # Gemini half of fourth delivery site, **after** try/finally: CancelledError
        # re-raises above (provider may have accepted, but unverifiable),
        # while synchronous failure leaves accepted false; neither unsent case reaches here.
        #
        # This path needs coverage for correctness: independent ASR arms a raw-visual
        # fence, making stream_image reject every ambient frame. This turn becomes the session's only
        # visual channel. Without it, Gemini independent-ASR users send visuals to provider with every utterance,
        # while plugin frames bus remains empty.
        #
        # Encoded here and published in the background, the same split the
        # WebSocket half makes: this turn's return must not wait on a bus hop
        # that may cross loops with no timeout, and the bytes that reach the
        # bus must be the ones read in the context that owned them.
        if accepted and images_bytes:
            self._schedule_turn_frame_publish(
                self._gemini_delivered_frames(images_bytes),
                source=frame_source,
                # Empty is not an identity: the text-only Gemini route reaches
                # _submit_external_gemini_turn without one, and a blank turn_id
                # on the record would still read as "these frames belong
                # together".
                turn_id=str(turn_id or "") or None,
            )

    def _gemini_delivered_frames(
        self,
        images_bytes: tuple[bytes, ...],
    ) -> list[tuple[str, str]]:
        """Encode a delivered Gemini external-ASR turn's frames for the bus.

        Reads ``images_bytes`` rather than an outgoing event because this route
        never builds one: the frames go to the SDK as raw bytes, so this tuple
        IS what was handed over -- after the budget ladder ran, and after the
        ownership recheck emptied it on a turn that lost its frames.
        """
        from . import _responses as _responses_facade

        return [
            # The same constant ``_gemini_send_user_turn`` sends under, not a
            # second literal: a changed format would otherwise mislabel every
            # record on the bus with nothing going red.
            (_responses_facade.GEMINI_TURN_IMAGE_MIME, _responses_facade.base64.b64encode(image).decode("ascii"))
            for image in images_bytes
            if image
        ]

    async def submit_external_voice_turn(self, text: str, *, turn_id: str) -> None:
        """Submit external ASR text through the Provider-appropriate path."""

        if getattr(self, "_is_gemini_duplex", False) is True:
            raise RuntimeError("Gemini Duplex requires native microphone input")
        if getattr(self, "_is_openai_live", False) is True:
            connection = self.ws
            epoch = self._turn_epoch
            if not turn_id or connection is None or not await connection.typed_input(text):
                raise RuntimeError("Live input unavailable or too long")
            # A typed Live input gets an append receipt before it has any
            # output. Bridge the gap to _open_reply without another request.
            if self.ws is connection:
                self._live_asr_reply = (
                    self._connection_generation, epoch, connection.dialogue.input_epoch
                )
            return
        if self._is_gemini:
            clean = str(text or "").strip()
            if not clean:
                raise ValueError("external ASR turn must not be empty")
            if len(clean) > 8_000:
                raise ValueError("external ASR turn exceeds the 8000 character budget")
            stable_turn_id = str(turn_id or "").strip()
            if not stable_turn_id:
                raise ValueError("external voice turn_id must not be empty")
            await self._submit_external_gemini_turn(clean)
            return
        await self.submit_external_text_turn(text, turn_id=turn_id)
