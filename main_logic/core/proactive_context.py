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
"""Consent and request-scoped visual context for proactive turns."""

import asyncio

from config.ws_events import WsEventType
from main_logic import core as _core_facade

from ._collaborator import SessionCollaborator
from ._shared import FreshScreenshot, _PendingScreenshot, logger


class ProactiveContextAssembler(SessionCollaborator):
    """Screen consent, capture requests and activity context."""

    __slots__ = ()
    _slot = "_proactive_context"

    def update_proactive_vision_consent(self, enabled: bool) -> None:
        """Apply live browser consent without granting persisted permission."""
        host = self._host
        if not isinstance(enabled, bool):
            return
        # The frontend re-sends consent=false on every settings save, sync and
        # reconnect. Only an actual allowed -> revoked change clears caches:
        # afterwards they can only hold manual-share frames, which privacy
        # mode does not stop and proactive turns no longer use.
        revoked = not enabled and getattr(host, "_proactive_vision_enabled", None) is not False
        if revoked:
            host._proactive_vision_revocation_epoch = (
                getattr(host, "_proactive_vision_revocation_epoch", 0) + 1
            )
            host._screen_consent_revocation_epoch = (
                getattr(host, "_screen_consent_revocation_epoch", 0) + 1
            )
        host._proactive_vision_enabled = enabled
        if revoked:
            # Independent ASR keeps its own live-frame cache for the next
            # user turn; frames captured before the revocation must not ride it.
            if hasattr(host, "_latest_independent_visual_frame"):
                host._latest_independent_visual_frame = None
            if hasattr(host, "_prerecord_visual_frames"):
                host._prerecord_visual_frames = []
            # The session forgets what it captured automatically: the text
            # session strips those images from its history and drops a staged
            # proactive screenshot (discard_auto_captured_history_images, which
            # includes discard_cached_visual_context); the realtime session
            # drops its cached frame (discard_cached_visual_context).
            session = getattr(host, "session", None)
            discard = getattr(
                session, "discard_auto_captured_history_images", None
            ) or getattr(
                session,
                "discard_cached_visual_context",
                None,
            )
            if callable(discard):
                try:
                    discard()
                except Exception:
                    logger.warning(
                        "[%s] failed to discard automatically captured images after consent revocation",
                        getattr(host, "lanlan_name", ""),
                        exc_info=True,
                    )

    def invalidate_proactive_vision_rounds(self) -> None:
        """End the screen access of proactive rounds already in flight.

        The frontend sends this when Proactive Chat or its Screen Share option
        turns proactive vision off while privacy mode still allows it. Those
        switches only gate new requests in the browser; a round that already
        started (a voice nudge with vision, a text round with a screenshot)
        compares this epoch on every visual step and drops its screen once it
        moved. Unlike a consent revocation, consent stays granted and this
        method clears nothing itself: the switches do not govern manual screen
        sharing. Screen inspection sends it too when a shared tab is switched
        in place ("Share this tab instead"): evidence of the former tab, held
        by the reply that read it, must not be sent on. That reply's next
        consent recheck sees the moved epoch, releases its screen evidence and
        empties its snapshot cache; with no such reply in flight, the cache
        is emptied at the next screen call (owner change) or by expiry.
        """
        host = self._host
        host._proactive_vision_revocation_epoch = (
            getattr(host, "_proactive_vision_revocation_epoch", 0) + 1
        )

    async def _proactive_screenshot_declined(self) -> bool:
        """Read current consent strictly: unreadable preferences must not grant capture."""
        host = self._host
        try:
            settings = await _core_facade.aload_global_conversation_settings(strict=True)
            return (
                getattr(host, "_proactive_vision_enabled", None) is False
                or settings.get("proactiveVisionEnabled", True) is not True
            )
        except Exception as exc:
            logger.warning("Proactive screenshot privacy check failed; declining capture: %s", exc)
            return True

    def note_user_engagement(self, *, at: float | None = None) -> None:
        """Record a genuine user interaction for silence-aware proactive guards."""
        from . import proactive as bridge

        host = self._host
        engagement_at = float(bridge.time.time() if at is None else at)
        previous = host.last_user_engagement_time
        host.last_user_engagement_time = (
            engagement_at
            if previous is None
            else max(float(previous), engagement_at)
        )

    async def request_fresh_screenshot(
        self, timeout: float = 3.0, *, allow_backend_fallback: bool = True,
        request_id: str | None = None,
    ) -> FreshScreenshot:
        """Request the latest screenshot from the frontend over WebSocket, falling back to backend pyautogui on failure.

        Both paths normalize the screenshot down to 720p/JPEG-80 and return the
        normalized base64 (without prefix), so a native-resolution frontend image
        never goes straight to the vision LLM and trips the proxy's 413.

        Returns a ``FreshScreenshot`` rather than the bare base64: the caller has to
        know which path produced the image before it can decide whether an absent
        avatar position means "the frontend said don't annotate" or merely "the
        frontend was never asked".

        Explicit declines and privacy changes stop capture. A window-bound request
        also forbids desktop fallback if the frontend fails to answer.
        Neither path draws the avatar annotation; the caller owns that step.
        """
        from . import proactive as bridge

        host = self._host
        # Service callers pass their own round ID, never borrow the shared ID.
        # Standalone callers get a fresh ID on each request and own only that
        # request: they never take the proactive round's ID, so a main-chat
        # capture and a proactive round can wait side by side.
        scoped = request_id is not None
        if not scoped:
            request_id = bridge.uuid4().hex
        records: list[_PendingScreenshot] = []
        try:
            return await bridge.ProactiveMixin._capture_fresh_screenshot(
                host, timeout, allow_backend_fallback=allow_backend_fallback,
                request_id=request_id, scoped=scoped, records=records,
            )
        finally:
            # The record outlives the WebSocket wait: a decline arriving after
            # the timeout, while the backend fallback still runs, finds it and
            # vetoes that image. It goes when this request returns.
            pending_requests = getattr(host, "_screenshot_requests", None)
            for record in records:
                if pending_requests and pending_requests.get(request_id) is record:
                    del pending_requests[request_id]

    async def _capture_fresh_screenshot(
        self, timeout: float, *, allow_backend_fallback: bool, request_id: str,
        scoped: bool, records: list,
    ) -> FreshScreenshot:
        """Body of ``request_fresh_screenshot``; its record is cleaned up by the caller."""
        from . import proactive as bridge

        host = self._host
        # A revocation while capturing ends this request for good, even if consent
        # is granted again before the image would be returned (same rule as the
        # round-level consent checker).
        vision_epoch = getattr(host, "_proactive_vision_revocation_epoch", 0)

        def still_owned() -> bool:
            if getattr(host, "_proactive_vision_revocation_epoch", 0) != vision_epoch:
                return False
            if not scoped:
                # A standalone request ends only with its caller or a revocation.
                return True
            return (
                getattr(host, "_proactive_screenshot_request_id", None) == request_id
                and getattr(getattr(host, "state", None), "proactive_round_id", request_id) == request_id
            )

        if not still_owned():
            return bridge.FreshScreenshot(declined=True)
        if await bridge.ProactiveMixin._proactive_screenshot_declined(host) or not still_owned():
            return bridge.FreshScreenshot(declined=True)

        # Strategy 1: frontend WebSocket screenshot.
        if host.websocket:
            pending = None
            pending_requests = bridge._screenshot_requests(host)
            try:
                loop = asyncio.get_running_loop()
                # One record per request: its future and the avatar position
                # that arrives with its reply. Another request never shares it.
                pending = bridge._PendingScreenshot(future=loop.create_future())
                pending_requests[request_id] = pending
                records.append(pending)
                await host.websocket.send_json(
                    WsEventType.REQUEST_SCREENSHOT.frame(request_id=request_id)
                )
                reply = await asyncio.wait_for(pending.future, timeout=timeout)
                if not still_owned():
                    return bridge.FreshScreenshot(declined=True)
                if reply.declined:
                    return reply
                b64 = reply.b64
                # The position resolved together with this request's image.
                ws_av_pos = pending.avatar_position
                if b64:
                    # Some frontend captures (e.g. Electron main-process captureSourceAsDataUrl) return native
                    # resolution without 720p scaling, reaching ~1.4MB base64, rejected by proxy nginx
                    # with 413 Request Entity Too Large when sent directly to vision LLMs.
                    # Mirror pyautogui fallback below: compress to 720p/JPEG-80 before returning
                    # (avatar annotation may re-encode afterward). Compression failures retain originals.
                    try:
                        from utils.screenshot_utils import (
                            decode_and_compress_screenshot_b64,
                            COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY,
                        )
                        b64 = await asyncio.to_thread(
                            decode_and_compress_screenshot_b64,
                            b64, COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY,
                        )
                    except Exception as comp_err:
                        logger.warning(
                            "[%s] request_fresh_screenshot WS compress failed, using raw: %s",
                            host.lanlan_name, comp_err,
                        )
                    # Privacy may be enabled while waiting for the frontend or compressing; legacy clients must honor it too.
                    if await bridge.ProactiveMixin._proactive_screenshot_declined(host) or not still_owned():
                        return bridge.FreshScreenshot(declined=True)
                    return bridge.FreshScreenshot(
                        b64=b64, source="websocket", avatar_position=ws_av_pos,
                    )
            except (asyncio.TimeoutError, Exception) as e:
                logger.warning("[%s] request_fresh_screenshot WS failed: %s", host.lanlan_name, e)
            finally:
                if pending is not None and not pending.future.done():
                    pending.future.cancel()

        # The initial request carries window constraints; frontend timeouts or disconnects must not expand capture to the desktop.
        if not still_owned():
            return bridge.FreshScreenshot(declined=True)
        if await bridge.ProactiveMixin._proactive_screenshot_declined(host) or not still_owned():
            return bridge.FreshScreenshot(declined=True)
        if not allow_backend_fallback:
            # No new desktop capture; an ordinary timeout may still reuse the
            # already validated Phase-1 window image. Only a decline forbids it.
            return bridge.FreshScreenshot()

        # Strategy 2: backend pyautogui fallback for local connections only; remote-server captures are meaningless.
        is_local = False
        try:
            ws = host.websocket
            if ws and hasattr(ws, 'client') and ws.client:
                # Same entry point as the screenshot route; imported lazily like
                # manager.py does, since main_logic.activity's package init is heavy.
                from main_logic.activity.system_signals import is_remote_backend_deployment
                # Same policy as the backend screenshot route: a direct loopback
                # peer (dual-stack ::ffff:127.0.0.1 included), no proxy-forwarded
                # connection in proxy mode, and never in remote deployments.
                is_local = (
                    bridge.is_direct_loopback_peer(ws.client.host, getattr(ws, 'headers', None) or {})
                    and not is_remote_backend_deployment()
                )
        except Exception:
            # Introspection failure just means "not local" — keep the False default.
            pass
        if is_local:
            try:
                from utils.screenshot_utils import compress_screenshot, COMPRESS_TARGET_HEIGHT, COMPRESS_JPEG_QUALITY
                import base64 as b64mod
                def _capture_and_compress() -> bytes:
                    shot = bridge.capture_desktop_screenshot()
                    if shot.mode in ('RGBA', 'LA', 'P'):
                        shot = shot.convert('RGB')
                    return compress_screenshot(
                        shot,
                        target_h=COMPRESS_TARGET_HEIGHT,
                        quality=COMPRESS_JPEG_QUALITY,
                    )

                jpg_bytes = await asyncio.to_thread(_capture_and_compress)
                if await bridge.ProactiveMixin._proactive_screenshot_declined(host) or not still_owned():
                    return bridge.FreshScreenshot(declined=True)
                b64_str = b64mod.b64encode(jpg_bytes).decode('utf-8')
                logger.info("[%s] request_fresh_screenshot: 后端 pyautogui 兜底成功 (%dKB)", host.lanlan_name, len(jpg_bytes) // 1024)
                # No watermark here: backend has no Avatar coordinates belonging to this image. Callers
                # decide coordinate eligibility by source (see FreshScreenshot).
                return bridge.FreshScreenshot(b64=b64_str, source="backend_fallback")
            except Exception as e2:
                logger.warning("[%s] request_fresh_screenshot backend fallback failed: %s", host.lanlan_name, e2)

        # Recheck privacy after capture errors so a refusal is not treated as an ordinary failure that permits reusing an old image.
        return bridge.FreshScreenshot(declined=(
            await bridge.ProactiveMixin._proactive_screenshot_declined(host) or not still_owned()
        ))

    def resolve_screenshot_request(
        self, b64: str, avatar_position: dict | None = None, *, declined: bool = False,
        request_id: str | None = None,
    ):
        """Called by the WebSocket router to hand the frontend's returned screenshot -- and its avatar verdict -- to the waiting future.

        The position travels with the image instead of through ``_avatar_position``
        on purpose: that field is rewritten by every stream_data frame, so a screen
        share frame arriving between this call and the requester waking up would
        silently swap the coordinates.
        """
        from . import proactive as bridge

        host = self._host
        pending_requests = getattr(host, "_screenshot_requests", None) or {}
        active_id = getattr(host, "_proactive_screenshot_request_id", None)
        if request_id is not None and not isinstance(request_id, str):
            # Malformed (e.g. a JSON array): unhashable as a key, and no
            # request ever has such an ID.
            return
        if request_id is None:
            # Legacy browsers omit the ID. Such a reply is only attributable
            # when one request could have asked for it: the lone waiting
            # request, or the proactive round (which may already have timed
            # out and still takes a late refusal). Ambiguous replies are
            # dropped rather than handed to the wrong waiter.
            candidates = set(pending_requests)
            if active_id is not None:
                candidates.add(active_id)
            if len(candidates) != 1:
                return
            request_id = next(iter(candidates))
        pending = pending_requests.get(request_id)
        if pending is None and request_id != active_id:
            # A reply for a finished or unknown request has no side effects.
            return
        if declined:
            # A refusal arriving after the screenshot timeout still vetoes an
            # image waiting on model creation; it does not disable future rounds.
            host._proactive_vision_revocation_epoch = (
                getattr(host, "_proactive_vision_revocation_epoch", 0) + 1
            )
        if pending is not None and not pending.future.done():
            host._avatar_position = avatar_position
            # Ordering matters: store coordinates before resolving so awakened waiters find matching values.
            pending.avatar_position = (
                avatar_position if isinstance(avatar_position, dict) and avatar_position else None
            )
            # An explicit refusal takes precedence over image content; do not treat it as an empty image and capture again.
            pending.future.set_result(bridge.FreshScreenshot(
                b64="" if declined else b64,
                source="websocket",
                declined=declined,
            ))

    def stage_screenshot(self, vision_screenshot_b64: str | None, vision_consent_epoch: int | None) -> None:
        """Keep only a delivered round's still-authorized image for the next turn."""
        host = self._host
        # If this round captures a screenshot with an available vision model, stage it in session
        # without writing an image to history. The next user text response through stream_text
        # injects it as leading visual context; otherwise the model sees only proactive wording
        # without knowing the commented-on screen. New proactive rounds replace/clear
        # old cache (None without screenshots); session also enforces a short
        # _PROACTIVE_SCREENSHOT_TTL_SECONDS. Call setters only after sid validation,
        # so user takeover (changed sid ->early return)
        # never stages screenshots for undelivered rounds.
        if hasattr(host.session, "set_proactive_screenshot"):
            # A revocation since the round started must not leave its
            # screen for the next user turn, even after a quick off/on;
            # staging None also clears an older screenshot.
            consent_epoch = (
                getattr(host, "_proactive_vision_revocation_epoch", 0)
                if vision_consent_epoch is None
                else vision_consent_epoch
            )

            # Same rule as proactive_chat's _proactive_vision_consent_checker
            # (core does not import proactive_chat).
            def staged_consent_holds() -> bool:
                return (
                    getattr(host, "_proactive_vision_enabled", None) is not False
                    and getattr(host, "_proactive_vision_revocation_epoch", 0)
                    == consent_epoch
                )

            if vision_screenshot_b64 and staged_consent_holds():
                # The session re-checks before the screenshot is sent.
                host.session.set_proactive_screenshot(
                    vision_screenshot_b64,
                    consent_check=staged_consent_holds,
                )
            else:
                host.session.set_proactive_screenshot(None)
