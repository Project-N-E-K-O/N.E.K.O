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
"""Image frame shrinking, visual delivery modes, frame bus publishing, and image streaming.

Internal mixin composed by ``main_logic.omni_realtime_client._transport._TransportMixin``.
Patchable symbols on ``_transport`` are resolved lazily via function-local
``from . import _transport as _transport_facade`` imports.
"""

from ._shared import (
    Any,
    Callable,
    Dict,
    ImageStageResult,
    Optional,
    VisualDeliveryMode,
    _IMAGE_ANALYSIS_PENDING_DESCRIPTION,
    asyncio,
    base64,
    json,
)
from ._transport_contract import RealtimeTransportKind, resolve_realtime_transport_adapter


class _TransportMediaMixin:

    @staticmethod
    def _try_shrink_image_payload(event: dict, payload: str) -> Optional[str]:
        """Re-compress an oversized image payload at lower JPEG quality.

        Looks for a base64 image blob in the event (``image``,
        ``video_frame``, or ``image_url`` fields), decodes it, re-encodes
        at progressively lower quality, and returns a new JSON payload that
        fits under ``_WS_FRAME_LIMIT``.  Returns *None* if the frame
        cannot be shrunk (non-image event, or still too big at minimum
        quality).
        """
        from . import _transport as _transport_facade

        from io import BytesIO
        from PIL import Image as PILImage

        limit = _transport_facade._TransportMixin._WS_FRAME_LIMIT

        # Locate the base64 blob and a setter to write it back
        b64_data: Optional[str] = None
        prefix = ""

        etype = event.get("type", "")
        if "image" in etype and "image" in event:
            # input_image_buffer.append  →  event["image"]
            b64_data = event.get("image")
        elif "video_frame" in etype and "video_frame" in event:
            # input_audio_buffer.append_video_frame  →  event["video_frame"]
            b64_data = event.get("video_frame")
        elif etype == "conversation.item.create":
            # GPT path: content[i].image_url = "data:image/jpeg;base64,<b64>".
            # A multimodal ASR turn carries the sampled first/middle/last frames
            # in ONE item, so every image part has to be recompressed against
            # the same aggregate budget — shrinking only content[0] leaves the
            # item over the limit and the whole turn gets dropped.
            image_parts = []
            try:
                for part in event["item"]["content"]:
                    url = part.get("image_url") if isinstance(part, dict) else None
                    if isinstance(url, str) and url.startswith("data:image/"):
                        image_parts.append(part)
            except (KeyError, TypeError):
                image_parts = []
            if image_parts:
                return _transport_facade._TransportMixin._shrink_multi_image_item(
                    event,
                    payload,
                    image_parts,
                )

        if not b64_data:
            _transport_facade.logger.warning(
                "⚠️ 丢弃超大帧 type=%s size=%d bytes (非图片，无法压缩)",
                etype, len(payload),
            )
            return None

        try:
            raw = base64.b64decode(b64_data)
            img = PILImage.open(BytesIO(raw))
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGB")

            for quality in (50, 35, 20):
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=quality, optimize=True)
                new_b64 = base64.b64encode(buf.getvalue()).decode()

                # Write back into the event dict (mutates in place)
                if "image" in etype and "image" in event:
                    event["image"] = new_b64
                elif "video_frame" in etype and "video_frame" in event:
                    event["video_frame"] = new_b64
                elif prefix:
                    event["item"]["content"][0]["image_url"] = prefix + new_b64

                new_payload = json.dumps(event)
                if len(new_payload) <= limit:
                    _transport_facade.logger.info(
                        "🗜️ 图片帧重压缩成功 q=%d: %d → %d bytes",
                        quality, len(payload), len(new_payload),
                    )
                    return new_payload

            _transport_facade.logger.warning(
                "⚠️ 丢弃超大图片帧 type=%s (q=20 仍 %d bytes > %d 上限)",
                etype, len(new_payload), limit,
            )
            return None
        except Exception as e:
            _transport_facade.logger.warning("⚠️ 图片重压缩失败 type=%s: %s — 丢弃帧", etype, e)
            return None


    @staticmethod
    def _shrink_multi_image_item(
        event: dict,
        payload: str,
        image_parts: list,
    ) -> Optional[str]:
        """Recompress every image part of one item against the shared budget."""
        from . import _transport as _transport_facade


        from io import BytesIO
        from PIL import Image as PILImage

        limit = _transport_facade._TransportMixin._WS_FRAME_LIMIT
        decoded = []
        for part in image_parts:
            prefix, b64_data = part["image_url"].split(",", 1)
            try:
                img = PILImage.open(BytesIO(base64.b64decode(b64_data)))
                if img.mode in ("RGBA", "LA", "P"):
                    img = img.convert("RGB")
            except Exception as exc:
                _transport_facade.logger.warning("⚠️ 多图 item 解码失败，丢弃帧: %s", exc)
                return None
            decoded.append((part, prefix + ",", img))

        new_payload = payload
        for quality in (50, 35, 20):
            for part, prefix, img in decoded:
                buf = BytesIO()
                img.save(buf, format="JPEG", quality=quality, optimize=True)
                part["image_url"] = prefix + base64.b64encode(
                    buf.getvalue()
                ).decode()
            new_payload = json.dumps(event)
            if len(new_payload) <= limit:
                _transport_facade.logger.info(
                    "🗜️ 多图 item 重压缩成功 q=%d images=%d: %d → %d bytes",
                    quality,
                    len(decoded),
                    len(payload),
                    len(new_payload),
                )
                return new_payload

        # Still oversized after maximum compression: drop oldest excess images individually rather than
        # losing the entire item, including both images and transcript from provider history.
        # Always retain the latest frame, which defines turn identity and TTL.
        content = event["item"]["content"]
        while len(decoded) > 1:
            dropped_part, _prefix, _img = decoded.pop(0)
            try:
                content.remove(dropped_part)
            except ValueError:
                break
            new_payload = json.dumps(event)
            _transport_facade.logger.warning(
                "⚠️ 多图 item 仍超限，丢弃最旧的一帧（剩 %d 张）",
                len(decoded),
            )
            if len(new_payload) <= limit:
                return new_payload
        _transport_facade.logger.warning(
            "⚠️ 丢弃超大 item：单张图 q=20 仍 %d bytes > %d 上限",
            len(new_payload),
            limit,
        )
        return None


    async def describe_passive_image(self, image_b64: str) -> str:
        """Read a callback-owned picture without modifying the current turn."""
        if not self.requires_passive_image_description:
            return ""
        return await self._analyze_image_with_vision_model(
            image_b64, update_turn_state=False
        )

    async def _analyze_image_with_vision_model(
        self,
        image_b64: str,
        *,
        update_turn_state: bool = True,
    ) -> str:
        """Describe an image with the chat model (legacy vision config as fallback).

        Callback-owned images pass ``update_turn_state=False`` because their
        description is delivered in the callback's exact arbiter ticket. They
        must not overwrite or consume the ambient screen/camera snapshot state.
        """
        from . import _transport as _transport_facade

        discard_epoch = getattr(self, "_visual_context_discard_epoch", 0)
        try:
            # Use the shared visual-analysis helper.
            from utils.screenshot_utils import analyze_image_with_vision_model

            description = await analyze_image_with_vision_model(
                image_b64=image_b64,
                max_completion_tokens=_transport_facade.VISION_ANALYSIS_MAX_TOKENS
            )

            if (
                update_turn_state
                and getattr(self, "_visual_context_discard_epoch", 0) != discard_epoch
            ):
                # The frame was discarded (consent revoked) while it was being
                # analyzed; its description must not come back.
                _transport_facade.logger.info("Image analysis result dropped: visual context was discarded")
                return ""

            if description:
                if update_turn_state:
                    self._image_description = (
                        f"[实时屏幕截图或相机画面]: {description}"
                    )
                    self._image_recognized_this_turn = True
                _transport_facade.logger.info("✅ Image analysis complete.")
                return description
            else:
                _transport_facade.logger.warning("Image description unavailable (chat model not configured or analysis failed)")
                if update_turn_state:
                    self._image_description = _IMAGE_ANALYSIS_PENDING_DESCRIPTION
                    self._image_recognized_this_turn = False
                    self._latest_image_b64 = None
                    self._proactive_image_consumed = True
                return ""

        except Exception as e:
            _transport_facade.logger.error(f"Error analyzing image with vision model: {e}")
            # The frame may have been discarded meanwhile; state may then
            # already belong to a newer frame, so leave it alone.
            discarded_meanwhile = (
                update_turn_state
                and getattr(self, "_visual_context_discard_epoch", 0) != discard_epoch
            )
            if update_turn_state and not discarded_meanwhile:
                self._image_recognized_this_turn = False
                self._image_description = _IMAGE_ANALYSIS_PENDING_DESCRIPTION
                self._latest_image_b64 = None
                self._proactive_image_consumed = True
            # Detect moderation errors and send Chinese frontend notices without closing sessions.
            error_str = str(e)
            if 'censorship' in error_str:
                if self.on_status_message:
                    await self.on_status_message(json.dumps({"code": "IMAGE_BLOCKED"}))
                return ""
            if not update_turn_state:
                # Callback-owned one-shot images are retriable work. Preserve
                # transient provider/time-out failures as exceptions so the
                # callback remains queued with its image; only censorship or an
                # explicit empty model result is terminal ``analysis_empty``.
                raise
            return ""
        finally:
            if update_turn_state:
                self._image_being_analyzed = False


    def discard_live_share_frames(self) -> None:
        """Forget the cached live frame after the frontend's share has stopped.

        Live share frames carry no ``request_id``; a cached screenshot the user
        attached to a voice turn (it has one) is left alone. Frames that
        reached the server before the stop but finish validating after it are
        dropped by Core before they get here. On providers without native
        vision the frame's description goes too, and an analysis still running
        for it cannot write its result back.
        """

        if getattr(self, "_latest_image_request_id", None) is not None:
            return
        # Same fence as a consent revocation (discard_cached_visual_context):
        # an analysis still running for this frame cannot write back. No
        # captured-at floor here: later frames, e.g. a user screenshot
        # already in flight, must still be accepted.
        self._visual_context_discard_epoch = (
            getattr(self, "_visual_context_discard_epoch", 0) + 1
        )
        self._latest_image_generation = (
            getattr(self, "_latest_image_generation", 0) + 1
        )
        self._latest_image_b64 = None
        self._latest_image_source = "unknown"
        self._latest_image_request_id = None
        self._proactive_image_consumed = True
        if not getattr(self, "_supports_native_image", True):
            self._image_description = _IMAGE_ANALYSIS_PENDING_DESCRIPTION
            self._image_recognized_this_turn = False


    def block_raw_visual_delivery(self) -> None:
        """Fail closed for raw frames without changing the microphone route."""

        self._raw_visual_delivery_blocked = True


    def allow_raw_visual_delivery(self) -> None:
        """Release a temporary raw-frame fence after native routing settles."""

        self._raw_visual_delivery_blocked = False


    def set_visual_delivery_mode(
        self,
        mode: VisualDeliveryMode | str,
    ) -> None:
        """Switch image delivery without changing provider capability flags."""

        selected = VisualDeliveryMode(mode)
        if selected == VisualDeliveryMode.EXTERNAL_DESCRIPTION:
            # Arm the raw-frame fence before turn/cache cleanup. Independent
            # ASR can keep its microphone route even if that cleanup fails.
            self.block_raw_visual_delivery()
        previous = getattr(
            self,
            "_visual_delivery_mode",
            VisualDeliveryMode.NATIVE,
        )
        if selected == previous:
            return
        self._visual_delivery_mode = selected
        self._visual_delivery_epoch = getattr(self, "_visual_delivery_epoch", 0) + 1
        # A cached frame from the old routing contract must never cross the
        # mode boundary and later appear as context for a different ASR turn.
        self._latest_image_b64 = None
        self._latest_image_captured_at = 0.0
        self._latest_image_source = "unknown"
        self._latest_image_request_id = None
        self._proactive_image_consumed = True
        if (
            previous == VisualDeliveryMode.EXTERNAL_DESCRIPTION
            and selected == VisualDeliveryMode.NATIVE
        ):
            self._raw_visual_delivery_blocked = False


    def discard_cached_visual_context(self) -> None:
        """Forget the cached frame so no later proactive turn can deliver it.

        Called when the user revokes screen consent. The generation bump
        fences any in-flight ``prompt_ephemeral`` snapshot: a late visual
        rejection can no longer re-arm the discarded frame.
        """
        from . import _transport as _transport_facade


        self._visual_context_discard_epoch = (
            getattr(self, "_visual_context_discard_epoch", 0) + 1
        )
        self._latest_image_generation = (
            getattr(self, "_latest_image_generation", 0) + 1
        )
        self._latest_image_b64 = None
        # Frames still validating when consent was revoked carry an earlier
        # ingress time; this floor makes stage_multimodal_frame and
        # stream_image drop them.
        self._visual_context_discard_at = _transport_facade.time.monotonic()
        self._latest_image_captured_at = self._visual_context_discard_at
        self._latest_image_source = "unknown"
        self._latest_image_request_id = None
        self._proactive_image_consumed = True
        if not self._supports_native_image:
            # A completed Step annotation describes the discarded frame.
            self._image_recognized_this_turn = False
            self._image_description = _IMAGE_ANALYSIS_PENDING_DESCRIPTION


    def stage_multimodal_frame(
        self,
        image_b64: str,
        *,
        source: str = "unknown",
        request_id: str | None = None,
        captured_at: float | None = None,
    ) -> ImageStageResult:
        """Cache a raw frame without sending it or invoking image analysis."""
        from . import _transport as _transport_facade


        from utils.screenshot_utils import MAX_BASE64_SIZE

        if (
            not isinstance(image_b64, str)
            or not image_b64
            or len(image_b64) > MAX_BASE64_SIZE
        ):
            return ImageStageResult(
                accepted=False,
                mode="staged",
                generation=getattr(self, "_latest_image_generation", 0),
                rejection_reason=(
                    "payload_too_large"
                    if isinstance(image_b64, str)
                    and len(image_b64) > MAX_BASE64_SIZE
                    else "invalid_payload"
                ),
            )

        stable_source = str(source or "unknown").strip() or "unknown"
        stable_request_id = (
            str(request_id).strip() if request_id is not None else None
        )
        has_ingress_order = isinstance(captured_at, (int, float))
        frame_captured_at = (
            float(captured_at) if has_ingress_order else _transport_facade.time.monotonic()
        )
        # Compare against the last discard too: a visual-route switch resets
        # the cache ordering time, which must not readmit frames captured
        # before a consent revocation.
        if has_ingress_order and frame_captured_at <= max(
            getattr(self, "_latest_image_captured_at", 0.0),
            getattr(self, "_visual_context_discard_at", 0.0),
        ):
            return ImageStageResult(
                accepted=False,
                mode="staged",
                generation=getattr(self, "_latest_image_generation", 0),
                rejection_reason="stale_frame",
            )

        self._latest_image_generation = (
            getattr(self, "_latest_image_generation", 0) + 1
        )
        generation = self._latest_image_generation
        self._latest_image_b64 = image_b64
        self._latest_image_captured_at = frame_captured_at
        self._latest_image_source = stable_source
        self._latest_image_request_id = stable_request_id
        self._proactive_image_consumed = False
        return ImageStageResult(
            accepted=True,
            mode="staged",
            generation=generation,
        )


    @staticmethod
    def _frame_bus_wall_clock(captured_at: Optional[float]) -> float:
        """Translate a monotonic capture instant into a wall-clock timestamp.

        Live frames are stamped with ``time.monotonic()`` on the way in
        (``_visual_input_ingress_time``), which is process-local and means
        nothing to a plugin reading the record in another process -- and the
        frames store indexes and sorts that field alongside records stamped
        with ``time.time()``. Convert here rather than forward a number from a
        clock the reader cannot interpret.

        An implausible age falls back to now, because a caller passing epoch
        seconds would otherwise land the record decades in the future, which
        sorts far worse than being a few milliseconds late.
        """
        from . import _transport as _transport_facade


        now = _transport_facade.time.time()
        if not isinstance(captured_at, (int, float)):
            return now
        age = _transport_facade.time.monotonic() - float(captured_at)
        if not 0.0 <= age <= _transport_facade._FRAME_BUS_MAX_CAPTURE_AGE_SECONDS:
            return now
        return now - age


    @staticmethod
    def _delivered_frame_from_event(
        event: Dict[str, Any],
    ) -> Optional[tuple[str, str]]:
        """Read the image bytes an outgoing append event actually carries.

        Deliberately reads the event and not the caller's ``image_b64``:
        ``send_event`` shrinks an oversized frame by rewriting the very fields
        below IN PLACE, so after a successful send the parameter still holds
        the larger, discarded picture while the event holds the one the
        provider received. Field selection mirrors
        ``_try_shrink_image_payload`` -- that is the function doing the
        rewriting, so the two have to agree on where the bytes live.

        Returns ``(base64, mime)``, or None for an event carrying no image.
        """

        if not isinstance(event, dict):
            return None
        etype = str(event.get("type", ""))
        if "image" in etype and isinstance(event.get("image"), str):
            return event["image"], "image/jpeg"
        if "video_frame" in etype and isinstance(event.get("video_frame"), str):
            return event["video_frame"], "image/jpeg"
        try:
            parts = event["item"]["content"]
        except (KeyError, TypeError):
            return None
        if not isinstance(parts, list):
            return None
        # Last image part, not the first: a multi-image item that could not be
        # shrunk far enough drops its OLDEST parts and keeps the newest, which
        # is the frame this delivery is about.
        for part in reversed(parts):
            url = part.get("image_url") if isinstance(part, dict) else None
            if isinstance(url, str) and url.startswith("data:image/"):
                header, _, data = url.partition(",")
                mime = header[len("data:"):].split(";", 1)[0] or "image/jpeg"
                return data, mime
        return None


    def _publish_provider_frame_from_event(
        self,
        event: Dict[str, Any],
        *,
        source: str,
        captured_at: Optional[float],
    ) -> None:
        """Publish the frame one outgoing append event actually carried."""

        delivered = self._delivered_frame_from_event(event)
        if delivered is None:
            return
        image_b64, mime = delivered
        self._publish_provider_frame(
            image_b64,
            source=source,
            captured_at=captured_at,
            mime=mime,
        )


    def _publish_provider_frame(
        self,
        image_b64: str,
        *,
        source: str,
        captured_at: Optional[float],
        mime: str = "image/jpeg",
    ) -> None:
        """Copy a frame the provider just accepted onto the plugin bus.

        Only ever called where the frame was genuinely delivered. A frame the
        NATIVE_IMAGE_MIN_INTERVAL throttle or the delivery-mode fence dropped
        was never sent, so it must never reach the bus -- that is what keeps
        plugins observers of what the model saw rather than a second camera.

        Fire-and-forget by construction, and the scheduling is guarded too:
        copying a frame is never a reason to slow down or fail a send that
        already succeeded. The publish is not guaranteed to stay on this loop
        either (``publish_session_event_threadsafe`` hands off to the bridge's
        owner loop when that is a different one), and a stalled bridge must
        not be able to stall the session.
        """
        from . import _transport as _transport_facade


        if not image_b64:
            return
        try:
            # Sample the turn identity HERE, not inside the task: the copy runs
            # on a later loop iteration, and the receive loop can rotate the
            # speech id in that gap. Then the frame would be filed under the
            # turn that followed the one it was actually sent in.
            self._fire_frame_copy(
                self._publish_provider_frame_task(
                    image_b64,
                    source=str(source or "unknown"),
                    captured_at=self._frame_bus_wall_clock(captured_at),
                    turn_id=self._read_host_turn_id(),
                    # Ambient frames are ordered by this counter, but a
                    # one-shot cue image (cache_latest=False) never advances
                    # it, so two records can legitimately share a generation.
                    # Plugin-side dedup is documented on the record id, which
                    # is unique per publish; this only orders the ambient
                    # stream.
                    generation=getattr(self, "_latest_image_generation", 0),
                    mime=mime,
                )
            )
        except Exception as exc:
            _transport_facade.logger.debug("frame bus publish not scheduled: %s", exc)


    async def _publish_provider_frame_task(
        self,
        image_b64: str,
        *,
        source: str,
        captured_at: float,
        turn_id: Optional[str],
        generation: int,
        mime: str,
    ) -> None:
        """Hand one delivered frame to the session event bus. Never raises."""
        from . import _transport as _transport_facade


        try:
            from main_logic.agent_event_bus import (
                publish_provider_frame_observed_best_effort,
            )

            await publish_provider_frame_observed_best_effort(
                # Read rather than hardcode None: the realtime client is
                # constructed without a character name today (see
                # core/lifecycle), so the record simply omits the field.
                getattr(self, "lanlan_name", None),
                image_base64=image_b64,
                source=source,
                captured_at=captured_at,
                turn_id=turn_id,
                generation=generation,
                mime=mime,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _transport_facade.logger.debug("frame bus publish failed: %s", exc)


    async def stream_image(
        self,
        image_b64: str,
        *,
        source: str = "unknown",
        request_id: str | None = None,
        captured_at: float | None = None,
        bypass_rate_limit: bool = False,
        cache_latest: bool = True,
        event_id: str | None = None,
        on_rejected: Optional[Callable[[str], None]] = None,
    ) -> ImageStageResult:
        """Stream raw image data to the API.

        ``bypass_rate_limit=True`` skips the native-vision frame-rate throttle
        for a deliberate single cue image (e.g. a proactive callback's
        screenshot) so it isn't silently dropped just because a high-frequency
        screen/camera frame was streamed within NATIVE_IMAGE_MIN_INTERVAL
        (Codex P2). It's one intentional image, not a stream, so it won't flood.

        WebSocket-native callback images may pass ``on_rejected`` to correlate
        a later provider ``error.event_id`` with the callback delivery that
        owns the image. The handler is registered before send so an immediate
        asynchronous rejection cannot outrun it.

        ``source`` is accepted for signature parity with the text client,
        which charges staged frames to a per-source quota. Realtime sends
        immediately and stages nothing, so there is no quota to charge here --
        but the host injects images through a duck-typed ``stream_image`` and
        cannot know which client it holds.

        ``cache_latest=False`` sends an already-cached proactive snapshot
        without treating that resend as a newly captured frame generation.
        For a non-native callback image it returns a structured result carrying
        the callback-owned VISION_MODEL description, without changing ambient
        frame state.
        """
        from . import _transport as _transport_facade

        if getattr(self, "_is_gemini_duplex", False) is True:
            return ImageStageResult(
                accepted=False, mode=VisualDeliveryMode.NATIVE.value,
                generation=getattr(self, "_latest_image_generation", 0),
                rejection_reason="duplex_audio_only",
            )
        rejection_event_id: str | None = None
        try:
            callback_owned_raw_image = bool(
                not cache_latest and str(source or "").strip() == "callback"
            )
            # The proactive cue image: use the same explicit predicate as above, never merely not cache_latest,
            # which also covers callback media and plugin-read images.
            proactive_cue_image = bool(
                not cache_latest and str(source or "").strip() == "proactive"
            )
            delivery_mode = getattr(
                self,
                "_visual_delivery_mode",
                VisualDeliveryMode.NATIVE,
            )
            if (
                getattr(self, "_raw_visual_delivery_blocked", False)
                and delivery_mode != VisualDeliveryMode.EXTERNAL_DESCRIPTION
                and not callback_owned_raw_image
            ):
                return ImageStageResult(
                    accepted=False,
                    mode=delivery_mode.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    rejection_reason="raw_visual_delivery_blocked",
                )
            if (
                cache_latest
                and isinstance(captured_at, (int, float))
                and float(captured_at)
                <= getattr(self, "_visual_context_discard_at", 0.0)
            ):
                # Captured before the last consent revocation, delivered late.
                return ImageStageResult(
                    accepted=False,
                    mode=delivery_mode.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    rejection_reason="stale_frame",
                )
            if delivery_mode == VisualDeliveryMode.EXTERNAL_DESCRIPTION:
                if proactive_cue_image:
                    # One-shot proactive screenshot cue, not an ambient frame.
                    #
                    # Do not return handoff_required: multimodal handoff serves independent ASR
                    # turns, while proactive delivery has no such turn. Without a result,
                    # prompt_ephemeral classifies the snapshot as terminal failure and
                    # _mark_snapshot_consumed_if_current() permanently retires it, silently
                    # losing every description-mode proactive turn's visual context.
                    #
                    # Fall directly into native sending below, delivering the image unchanged with a simple
                    # caller-supplied cue rather than another VISION_MODEL annotation call.
                    # Raw-frame gating above explicitly exempts description mode, so this does not exceed authorization.
                    # Providers lacking raw-image support (standard StepFun, _supports_native_image=False)
                    # still use VISION_MODEL below, their sole available path.
                    #
                    # Require source=="proactive", allowing only its one-shot cue image.
                    # Initially checking only not cache_latest admitted all one-shot
                    # images, including callback media (source="callback") and plugin reads
                    # (source="plugin"). Beyond excess authorization, three other repository
                    # cache_latest=False callers independently determine raw-WebSocket
                    # delivery with hardcoded _visual_delivery_mode == checks:
                    # "native"：
                    # proactive.py attempted_websocket_native_delivery and
                    # websocket_native_delivery determine whether partial-write exceptions
                    # require session retirement because bytes may already have crossed boundaries;
                    # description mode would silently bypass them.
                    # Passive callback's raw-media-must-reach-final-VLM contract
                    # was enforced precisely by handoff_required here.
                    # Restricting to proactive returns other paths to handoff_required,
                    # preserving those predicates.
                    pass
                elif not cache_latest:
                    # Other one-shot callback/plugin images keep existing multimodal
                    # handoff, enforcing passive callbacks' requirement that original media
                    # reach the final VLM.
                    return ImageStageResult(
                        accepted=False,
                        mode="handoff_required",
                        generation=getattr(self, "_latest_image_generation", 0),
                        rejection_reason="multimodal_handoff_required",
                    )
                else:
                    return self.stage_multimodal_frame(
                        image_b64,
                        source=source,
                        request_id=request_id,
                        captured_at=captured_at,
                    )

            if not self._supports_native_image and not cache_latest:
                description = await self._analyze_image_with_vision_model(
                    image_b64,
                    update_turn_state=False,
                )
                clean_description = str(description or "").strip()
                return ImageStageResult(
                    accepted=bool(clean_description),
                    mode=VisualDeliveryMode.EXTERNAL_DESCRIPTION.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    description=clean_description or None,
                    rejection_reason=(
                        None if clean_description else "analysis_empty"
                    ),
                )

            # Standard StepFun is the only realtime provider without native
            # vision; its first frame triggers VISION_MODEL analysis.
            if '实时屏幕截图或相机画面正在分析中' in self._image_description and not self._supports_native_image:
                # Nonnative visual backends analyze only this turn's first frame; discard later high-frequency frames to avoid flooding VISION_MODEL concurrently.
                async with self._image_lock:
                    if self._image_recognized_this_turn or self._image_being_analyzed:
                        return ImageStageResult(
                            accepted=False,
                            mode=VisualDeliveryMode.EXTERNAL_DESCRIPTION.value,
                            generation=getattr(self, "_latest_image_generation", 0),
                        )
                    self._image_being_analyzed = True
                if cache_latest:
                    # Bind the cached generation to the frame that actually
                    # owns this analysis. Concurrent frames rejected by the
                    # gate above must not replace it and later receive the
                    # first frame's description.
                    self._latest_image_generation = (
                        getattr(self, "_latest_image_generation", 0) + 1
                    )
                    self._latest_image_b64 = image_b64
                    self._latest_image_captured_at = _transport_facade.time.monotonic()
                    self._latest_image_source = str(source or "unknown")
                    self._latest_image_request_id = request_id
                    self._proactive_image_consumed = False
                description = await self._analyze_image_with_vision_model(image_b64)
                clean_description = str(description or "").strip()
                return ImageStageResult(
                    accepted=bool(clean_description),
                    mode=VisualDeliveryMode.EXTERNAL_DESCRIPTION.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    description=clean_description or None,
                )

            preserve_cached_step_frame = (
                cache_latest
                and not self._supports_native_image
                and self._image_recognized_this_turn
                and self._latest_image_b64 is not None
                and not self._proactive_image_consumed
            )
            # A completed Step annotation remains bound to its still-pending
            # cached frame. Do not replace that generation with a newer frame
            # carrying no matching analysis. Still continue so an active user
            # turn can receive the completed description through the normal
            # _image_sent_this_turn path.

            if cache_latest and not preserve_cached_step_frame:
                # A monotonic generation distinguishes separately captured frames
                # even when their JPEG payloads are byte-for-byte identical.
                self._latest_image_generation = (
                    getattr(self, "_latest_image_generation", 0) + 1
                )
                self._latest_image_b64 = image_b64
                self._latest_image_captured_at = _transport_facade.time.monotonic()
                self._latest_image_source = str(source or "unknown")
                self._latest_image_request_id = request_id
                self._proactive_image_consumed = False

            # Rate limiting for native image input (with VAD-based throttling).
            # A deliberate cue image (bypass_rate_limit) skips the interval check
            # so it's never silently dropped. The timestamp is updated only
            # after the provider confirms that the frame was sent.
            current_time: float | None = None
            if self._supports_native_image:
                current_time = _transport_facade.time.time()
                if not bypass_rate_limit:
                    elapsed = current_time - self._last_native_image_time
                    min_interval = _transport_facade.NATIVE_IMAGE_MIN_INTERVAL
                    if not self._client_vad_active:
                        min_interval *= _transport_facade.IMAGE_IDLE_RATE_MULTIPLIER
                    if elapsed < min_interval:
                        # Skip this image frame due to rate limiting
                        return ImageStageResult(
                            accepted=False,
                            mode=VisualDeliveryMode.NATIVE.value,
                            generation=getattr(self, "_latest_image_generation", 0),
                        )
            # Gemini uses SDK, not WebSocket events (_audio_in_buffer is not set for Gemini)
            if (
                resolve_realtime_transport_adapter(self).kind
                is RealtimeTransportKind.GEMINI_LIVE
            ):
                return await self._stream_native_image_gemini(
                    image_b64,
                    delivery_mode=delivery_mode,
                    callback_owned_raw_image=callback_owned_raw_image,
                    current_time=current_time,
                    source=source,
                    captured_at=captured_at,
                )

            if on_rejected is not None and self._supports_native_image:
                event_id = event_id or f"event_callback_image_{_transport_facade.uuid.uuid4().hex}"
                rejection_event_id = event_id
                self._inject_rejection_handlers[event_id] = on_rejected
                self._fire_task(
                    self._expire_inject_rejection_handler(event_id, 60.0)
                )

            if self._is_free_provider:
                append_event = {
                    "type": "input_image_buffer.append" ,
                    "image": image_b64
                }
                if event_id is not None:
                    append_event["event_id"] = event_id
                sent = await self.send_event(
                    append_event,
                    raise_on_oversize=bypass_rate_limit,
                    expected_visual_mode=delivery_mode,
                    callback_owned_visual=callback_owned_raw_image,
                )
                if not sent and rejection_event_id is not None:
                    self._inject_rejection_handlers.pop(rejection_event_id, None)
                    rejection_event_id = None
                if sent and self._supports_native_image:
                    self._last_native_image_time = current_time
                if sent:
                    # Check sent only, not the preceding conjunction: _supports_native_image decides
                    # throttle-timestamp updates, not delivery success. Free routing still sends with
                    # that flag False; including it silently misses actual delivery.
                    # Read bytes back from append_event: send_event recompresses oversized images
                    # in place, so the argument no longer matches provider-received content.
                    self._publish_provider_frame_from_event(
                        append_event,
                        source=source,
                        captured_at=captured_at,
                    )
                return ImageStageResult(
                    accepted=sent,
                    mode=VisualDeliveryMode.NATIVE.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    rejection_reason=(
                        "raw_visual_delivery_blocked"
                        if not sent
                        and getattr(self, "_raw_visual_delivery_blocked", False)
                        and not callback_owned_raw_image
                        else None
                    ),
                )

            if self._audio_in_buffer or bypass_rate_limit:
                dialect = self._resolved_realtime_dialect()
                if dialect == "qwen":
                    append_event = {
                        "type": "input_image_buffer.append" ,
                        "image": image_b64
                    }
                elif dialect == "glm":
                    append_event = {
                        "type": "input_audio_buffer.append_video_frame",
                        "video_frame": image_b64
                    }
                elif dialect == "gpt":
                    append_event = {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "message",
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_image",
                                    "image_url": "data:image/jpeg;base64," + image_b64
                                }
                            ]
                        }
                    }
                else:
                    # Model does not support video streaming, use VISION_MODEL to analyze
                    # Only recognize one image per conversation turn
                    description_sent = False
                    async with self._image_lock:
                        if not self._image_recognized_this_turn:
                            if not self._image_being_analyzed:
                                self._image_being_analyzed = True
                                text_event = {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": self._image_description
                                            }
                                        ]
                                    }
                                }
                                _transport_facade.logger.info("Sending image description before recognition.")
                                try:
                                    description_sent = await self.send_event(text_event)
                                    if description_sent:
                                        await self._analyze_image_with_vision_model(image_b64)
                                finally:
                                    if not description_sent:
                                        self._image_being_analyzed = False
                        elif not self._image_sent_this_turn:
                            self._image_sent_this_turn = True
                            text_event = {
                                    "type": "conversation.item.create",
                                    "item": {
                                        "type": "message",
                                        "role": "user",
                                        "content": [
                                            {
                                                "type": "input_text",
                                                "text": self._image_description
                                            }
                                        ]
                                    }
                            }
                            _transport_facade.logger.info("Sending image description after recognition.")
                            description_sent = await self.send_event(text_event)
                    return ImageStageResult(
                        accepted=description_sent,
                        mode=VisualDeliveryMode.EXTERNAL_DESCRIPTION.value,
                        generation=getattr(self, "_latest_image_generation", 0),
                        description=(
                            str(getattr(self, "_image_description", "") or "").strip()
                            or None
                        ),
                    )

                if event_id is not None:
                    append_event["event_id"] = event_id
                sent = await self.send_event(
                    append_event,
                    raise_on_oversize=bypass_rate_limit,
                    expected_visual_mode=delivery_mode,
                    callback_owned_visual=callback_owned_raw_image,
                )
                if not sent and rejection_event_id is not None:
                    self._inject_rejection_handlers.pop(rejection_event_id, None)
                    rejection_event_id = None
                if sent and self._supports_native_image:
                    self._last_native_image_time = current_time
                if sent:
                    # Check sent only, not the preceding conjunction: _supports_native_image decides
                    # throttle-timestamp updates, not delivery success. Free routing still sends with
                    # that flag False; including it silently misses actual delivery.
                    # Read bytes back from append_event: send_event recompresses oversized images
                    # in place, so the argument no longer matches provider-received content.
                    self._publish_provider_frame_from_event(
                        append_event,
                        source=source,
                        captured_at=captured_at,
                    )
                return ImageStageResult(
                    accepted=sent,
                    mode=VisualDeliveryMode.NATIVE.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    rejection_reason=(
                        "raw_visual_delivery_blocked"
                        if not sent
                        and getattr(self, "_raw_visual_delivery_blocked", False)
                        and not callback_owned_raw_image
                        else None
                    ),
                    rejection_event_id=rejection_event_id,
                )
            return ImageStageResult(
                accepted=False,
                mode=VisualDeliveryMode.NATIVE.value,
                generation=getattr(self, "_latest_image_generation", 0),
            )
        except asyncio.CancelledError:
            if rejection_event_id is not None:
                self._inject_rejection_handlers.pop(rejection_event_id, None)
            raise
        except Exception as e:
            if rejection_event_id is not None:
                self._inject_rejection_handlers.pop(rejection_event_id, None)
            _transport_facade.logger.error(f"Error streaming image: {e}")
            raise e

    async def _stream_native_image_gemini(
        self,
        image_b64: str,
        *,
        delivery_mode: VisualDeliveryMode,
        callback_owned_raw_image: bool,
        current_time: float | None,
        source: str,
        captured_at: float | None,
    ) -> ImageStageResult:
        """Deliver one native image frame over the Gemini Live SDK transport."""
        from . import _transport as _transport_facade

        if not self._gemini_session:
            return ImageStageResult(
                accepted=False,
                mode=VisualDeliveryMode.NATIVE.value,
                generation=getattr(self, "_latest_image_generation", 0),
            )
        try:
            image_bytes = base64.b64decode(image_b64)
            if (
                getattr(
                    self,
                    "_visual_delivery_mode",
                    VisualDeliveryMode.NATIVE,
                )
                != delivery_mode
                or (
                    # Match entry gating: description mode is explicitly
                    # exempt. set_visual_delivery_mode also sets
                    # _raw_visual_delivery_blocked when entering it,
                    # so checking that flag alone blocks description-mode one-shot cues,
                    # breaking all Gemini proactive raw-image delivery.
                    delivery_mode != VisualDeliveryMode.EXTERNAL_DESCRIPTION
                    and getattr(
                        self,
                        "_raw_visual_delivery_blocked",
                        False,
                    )
                    and not callback_owned_raw_image
                )
            ):
                return ImageStageResult(
                    accepted=False,
                    mode=VisualDeliveryMode.NATIVE.value,
                    generation=getattr(self, "_latest_image_generation", 0),
                    rejection_reason="raw_visual_delivery_blocked",
                )
            await self._gemini_session.send_realtime_input(
                media={"data": image_bytes, "mime_type": "image/jpeg"}
            )
        except Exception as e:
            _transport_facade.logger.error(f"Error sending image to Gemini: {e}")
            if "closed" in str(e).lower():
                self._fatal_error_occurred = True
            raise
        if self._supports_native_image and current_time is not None:
            self._last_native_image_time = current_time
        # Copy only after delivery. Gemini bypasses send_event's in-place recompression,
        # so image_b64 is exactly what the provider received.
        self._publish_provider_frame(
            image_b64,
            source=source,
            captured_at=captured_at,
        )
        return ImageStageResult(
            accepted=True,
            mode=VisualDeliveryMode.NATIVE.value,
            generation=getattr(self, "_latest_image_generation", 0),
        )
