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

import hashlib
import uuid

from main_logic.provider_failure_signals import (
    _is_safety_violation_signal,
    classify_provider_failure_text,
    clean_safety_reason_token,
)
from ._shared import (
    GEMINI_CANCELLED_TERMINAL_TTL_SECONDS,
    GEMINI_TURN_IMAGE_MIME,
    Any,
    GeminiExternalInput,
    List,
    Path,
    ToolCall,
    ToolResult,
    TranscriptRotation,
    TurnDetectionMode,
    asyncio,
    atomic_write_json,
    get_config_manager,
    json,
    logger,
    normalize_gemini_tts_voice,
    time,
    write_ssl_diagnostic,
)


genai = None

types = None

GEMINI_AVAILABLE: bool | None = None  # None = import not yet attempted

_GEMINI_IMPORT_ERROR = None

def _ensure_gemini_sdk() -> bool:
    """Import google-genai on first call and cache the result; emit an SSL diagnostic on failure.

    Returns whether the SDK is available. Under a concurrent race the worst case is one duplicate import (Python's module cache makes it idempotent).
    """
    global genai, types, GEMINI_AVAILABLE, _GEMINI_IMPORT_ERROR
    # Explicitly forced unavailability takes highest priority: degrade even if objects are already in globals.
    if GEMINI_AVAILABLE is False:
        return False
    # An existing object (real import or test-injected mock) is trusted directly without reimporting.
    if genai is not None and types is not None:
        GEMINI_AVAILABLE = True
        return True
    try:
        from google import genai as genai_mod
        from google.genai import types as types_mod
        # Fill only missing objects, preserving any genai mock injected by tests.
        if genai is None:
            genai = genai_mod
        if types is None:
            types = types_mod
        GEMINI_AVAILABLE = True
        _GEMINI_IMPORT_ERROR = None
    except Exception as e:
        # Do not overwrite externally forced availability flags or clear genai/types potentially injected by tests.
        # (Fill-missing-only rule: preserve partially injected mocks on import failure.)
        if GEMINI_AVAILABLE is None:
            GEMINI_AVAILABLE = False
            _GEMINI_IMPORT_ERROR = e
            _emit_gemini_import_diagnostic(e)
    # Availability requires both a true flag and actual objects, avoiding false availability when forced True but import failed,
    # which would make _connect_gemini dereference genai/types on None.
    return bool(GEMINI_AVAILABLE) and genai is not None and types is not None

_config_manager = get_config_manager()

# Free-tier Gemini API keys are refused at connect time ("You exceeded your current
# quota ...", close code 1011) whenever the google_search tool is in the Live session
# config; the same session without it connects (measured 2026-12-03 on gemini-4-live
# and gemini-3.8-live). A key that needed the fallback once skips google_search for the
# rest of the process, so later connects do not pay for a refused attempt first. Only
# a fingerprint of the key is kept.
_GEMINI_QUOTA_ERROR_MARKER = "exceeded your current quota"
_gemini_keys_without_search: set[str] = set()


def _gemini_key_fingerprint(api_key: str | None) -> str:
    return hashlib.sha256((api_key or "").encode("utf-8")).hexdigest()


def _is_gemini_quota_error(error: BaseException) -> bool:
    return _GEMINI_QUOTA_ERROR_MARKER in str(error).lower()

def _emit_gemini_import_diagnostic(import_error) -> None:
    """Emit an SSL diagnostic when the first genai SDK import fails (deduplicated with a 24h throttle)."""
    diagnostics_dir = Path(_config_manager.app_docs_dir) / "logs" / "diagnostics"
    sentinel_path = diagnostics_dir / "gemini_sdk_import_failed.last.json"
    throttle_window_seconds = 24 * 60 * 60
    now_ts = time.time()

    recent_diag_path = None
    try:
        if sentinel_path.exists():
            with open(sentinel_path, "r", encoding="utf-8") as f:
                sentinel_data = json.load(f)
            sentinel_diag_path = sentinel_data.get("path")
            sentinel_ts = float(sentinel_data.get("timestamp", 0))
            if sentinel_diag_path and (now_ts - sentinel_ts) < throttle_window_seconds:
                if Path(sentinel_diag_path).exists():
                    recent_diag_path = sentinel_diag_path
    except Exception as sentinel_err:
        logger.error(f"Gemini diagnostic sentinel read failed: {sentinel_err}")

    if recent_diag_path is None:
        try:
            if diagnostics_dir.exists():
                for diag_file in diagnostics_dir.glob("ssl_diagnostic_*.json"):
                    try:
                        with open(diag_file, "r", encoding="utf-8") as f:
                            payload = json.load(f)
                        if payload.get("event") != "gemini_sdk_import_failed":
                            continue
                        file_mtime = diag_file.stat().st_mtime
                        if (now_ts - file_mtime) < throttle_window_seconds:
                            if (
                                recent_diag_path is None
                                or file_mtime > Path(recent_diag_path).stat().st_mtime
                            ):
                                recent_diag_path = str(diag_file)
                    except Exception as diag_file_err:
                        logger.debug(
                            "Skipping diagnostic file scan due to parse/read error: %s (%s)",
                            diag_file,
                            diag_file_err,
                        )
                        continue
        except Exception as scan_err:
            logger.error(f"Gemini diagnostic scan failed: {scan_err}")

    if recent_diag_path:
        logger.warning(f"Gemini SDK import failed, recent diagnostic exists: {recent_diag_path}")
    else:
        try:
            diag_path = write_ssl_diagnostic(
                event="gemini_sdk_import_failed",
                output_dir=str(diagnostics_dir),
                error=import_error,
                extra={"stage": "first_use_import"},
            )
            if diag_path:
                logger.warning(f"Gemini SDK import failed, diagnostic saved: {diag_path}")
                try:
                    diagnostics_dir.mkdir(parents=True, exist_ok=True)
                    atomic_write_json(
                        sentinel_path,
                        {
                            "path": diag_path,
                            "timestamp": now_ts,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                except Exception as sentinel_write_err:
                    logger.error(f"Gemini diagnostic sentinel write failed: {sentinel_write_err}")
        except Exception as diag_err:
            logger.error(f"Gemini SDK diagnostic write failed: {diag_err}")


class _GeminiMixin:
    @property
    def _gemini_live_one_model(self) -> bool:
        """Only an explicit Live 1 model selects the new Bidi behavior."""
        model = getattr(self, "model", None)
        return isinstance(model, str) and model.lower().removeprefix("models/") == "gemini-live-1"

    def _tools_for_gemini_live(self) -> List[Any]:
        """Gemini Live SDK ``tools`` config — list of ``types.Tool``.
        Returns ``[]`` if no tools so caller can decide to keep the
        existing google_search Tool intact."""
        if not self.has_tools() or types is None:
            return []
        decls = [t.to_gemini_function_declaration() for t in self._tool_definitions]
        return [types.Tool(function_declarations=decls)]

    async def _connect_gemini(self, instructions: str, native_audio: bool = True) -> None:
        """Establish connection with Gemini Live API using google-genai SDK."""
        if not _ensure_gemini_sdk() or genai is None or types is None:
            detail = f": {_GEMINI_IMPORT_ERROR}" if _GEMINI_IMPORT_ERROR else ""
            raise RuntimeError(
                "google-genai SDK unavailable. "
                "If this is an SSL/证书问题, repair your system certificate chain or switch to non-Gemini API"
                f"{detail}"
            )

        try:
            # Create the Gemini client.
            minimal = self._gemini_live_one_model
            self._gemini_client = genai.Client(
                api_key=self.api_key, http_options={"api_version": "v1beta" if minimal else "v1alpha"},
            )

            # Configure the session. Gemini Live accepts multiple Tool instances simultaneously,
            # one for google_search and another for custom function_declarations.
            key_fingerprint = _gemini_key_fingerprint(self.api_key)
            search_enabled = key_fingerprint not in _gemini_keys_without_search
            function_tools: List[Any] = self._tools_for_gemini_live() if self.has_tools() else []
            gemini_tools: List[Any] = (
                [types.Tool(google_search=types.GoogleSearch())] if search_enabled else []
            ) + function_tools

            gemini_voice, voice_recognized = normalize_gemini_tts_voice(self.voice)
            if self.voice and not voice_recognized:
                logger.warning(
                    "Gemini Live voice '%s' is not in the supported catalog; falling back to '%s'",
                    self.voice,
                    gemini_voice,
                )

            config = {
                "response_modalities": ["AUDIO"],
                "system_instruction": instructions,
                "media_resolution": types.MediaResolution.MEDIA_RESOLUTION_LOW,
                # Set on the config itself: LiveConnectConfig.generation_config is
                # deprecated in google-genai, and both forms send the same setup message.
                "temperature": 1.1,
                "input_audio_transcription": {},
                "output_audio_transcription": {},
                "speech_config": types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=gemini_voice)
                    )
                ),
            }
            if minimal:
                # Bidi minimal preserves one turn_complete per interaction.
                config["thinking_config"] = types.ThinkingConfig(thinking_level="MINIMAL")
            if gemini_tools:
                config["tools"] = gemini_tools

            # MANUAL turn detection: disable Gemini's automatic activity
            # detection so end-of-turn is signalled explicitly by the
            # client (audio_stream_end / activity_end). SERVER_VAD path
            # leaves automatic_activity_detection at SDK default (enabled).
            if self.turn_detection_mode == TurnDetectionMode.MANUAL:
                config["realtime_input_config"] = types.RealtimeInputConfig(
                    automatic_activity_detection=types.AutomaticActivityDetection(
                        disabled=True
                    )
                )

            # Establish Live connection: connect() returns an async context manager.
            logger.info(f"Connecting to Gemini Live API with model: {self.model}")
            try:
                self._gemini_session = await self._open_gemini_live_session(config)
            except Exception as e:
                if not (search_enabled and _is_gemini_quota_error(e)):
                    raise
                logger.warning(
                    "Gemini Live refused the session with a quota error while google_search "
                    "was on; retrying once without it (free-tier keys cannot use it): %s",
                    e,
                )
                if function_tools:
                    config["tools"] = function_tools
                else:
                    config.pop("tools", None)
                self._gemini_session = await self._open_gemini_live_session(config)
                _gemini_keys_without_search.add(key_fingerprint)
                logger.warning(
                    "Gemini Live connected without google_search; web search stays off "
                    "for this API key until the app restarts"
                )

            # Set ws to session for compatibility checks.
            self.ws = self._gemini_session
            self._on_connection_attached()
            self._fatal_error_occurred = False
            self._gemini_user_transcript = ""
            self._gemini_user_transcript_after_interrupt = False

            self._last_speech_time = time.time()
            self.instructions = instructions
            logger.info("✅ Gemini Live API connected successfully")

        except Exception as e:
            error_msg = f"Failed to connect to Gemini Live API: {e}"
            logger.error(error_msg)
            self._fatal_error_occurred = True
            if self.on_connection_error:
                await self.on_connection_error(error_msg)
            raise

    async def _open_gemini_live_session(self, config: dict) -> Any:
        """Open a Live session: ``connect()`` returns an async context manager, entered manually."""
        self._gemini_context_manager = self._gemini_client.aio.live.connect(
            model=self.model,
            config=config,
        )
        return await self._gemini_context_manager.__aenter__()

    async def _stream_audio_gemini(
        self,
        audio_chunk: bytes,
        *,
        raise_on_error: bool = True,
    ) -> None:
        """Send audio data to Gemini Live API."""
        session = self._gemini_session
        if session is None:
            if raise_on_error:
                raise ConnectionError("Gemini audio session is not connected")
            return
        connection_generation = self._connection_generation

        def send_is_current() -> bool:
            return (
                self._gemini_session is session
                and self._connection_generation == connection_generation
            )

        try:
            # Send real-time audio input.
            await session.send_realtime_input(
                audio={"data": audio_chunk, "mime_type": "audio/pcm"}
            )
            if send_is_current():
                self._last_speech_time = time.time()
        except Exception as e:
            logger.error(f"Error sending audio to Gemini: {e}")
            if send_is_current() and "closed" in str(e).lower():
                self._fatal_error_occurred = True
            if raise_on_error:
                raise

    async def signal_user_activity_end(self) -> None:
        """Explicitly signal end-of-turn in MANUAL VAD mode.

        With ``TurnDetectionMode.MANUAL`` the server-side VAD is
        disabled, so the client owns turn boundaries and must emit a
        provider-specific signal when the user stops speaking. Without
        this, the model will never see a turn boundary and never
        respond.

        Per provider (MANUAL only — no-op in SERVER_VAD):
        - Gemini Live: ``send_realtime_input(activity_end=ActivityEnd())``
          (Google genai SDK ``LiveClientRealtimeInput`` docs:
          "If automatic voice detection is disabled, the client must
          send activity signals." ``audio_stream_end`` is NOT applicable
          here — it's documented as "only when automatic activity
          detection is enabled".)
        - OpenAI / Qwen / GLM / Step / Free: ``input_audio_buffer.commit``
          followed by ``response.create``.
        """
        if getattr(self, "_is_openai_live", False) is True:
            return
        if self.turn_detection_mode != TurnDetectionMode.MANUAL:
            return
        if self._fatal_error_occurred:
            return
        self.note_user_turn_started()
        voice_handoff_input_sequence = getattr(
            self,
            "_voice_handoff_input_sequence",
            0,
        )
        # This commit is the turn boundary for both providers below. Read the
        # owner NOW so frames streamed while the commit is in flight cannot move
        # it, but only pin it once the boundary actually reached the provider:
        # a commit that never went out produces no transcript, so a freeze left
        # behind would answer for the next utterance instead.
        pending_route_identity = self._pending_input_route_identity_commit()
        if self._is_gemini:
            if not self._gemini_session:
                return
            if types is None:
                logger.error("signal_user_activity_end: genai.types unavailable")
                return
            try:
                await self._gemini_session.send_realtime_input(
                    activity_end=types.ActivityEnd()
                )
            except Exception as e:
                logger.error(f"Error sending activity_end to Gemini: {e}")
                if "closed" in str(e).lower():
                    self._fatal_error_occurred = True
                return
            self._apply_input_route_identity_commit(pending_route_identity)
            self._note_voice_handoff_input_boundary(
                expected_sequence=voice_handoff_input_sequence
            )
            return
        # The committed buffer excludes the ~21ms tail soxr still holds in the
        # uplink resampler; drop it so it isn't prepended to the next turn.
        self._clear_uplink_resampler()
        suffix = str(time.time_ns())
        ticket = await self._response_arbiter.enqueue(
            source="manual_audio_commit",
            events_before_response=(
                {
                    "type": "input_audio_buffer.commit",
                    "event_id": f"event_audio_commit_{suffix}",
                },
            ),
            response_event={
                "type": "response.create",
                "event_id": f"event_audio_response_{suffix}",
            },
            priority=0,
        )
        await ticket.sent
        self._apply_input_route_identity_commit(pending_route_identity)
        self._note_voice_handoff_input_boundary(
            expected_sequence=voice_handoff_input_sequence
        )

    async def _gemini_send_user_turn(
        self,
        text: str,
        *,
        images_bytes: tuple[bytes, ...] = (),
        image_mime_type: str = GEMINI_TURN_IMAGE_MIME,
        starts_user_turn: bool = True,
    ) -> None:
        """Inject one Gemini user turn and trigger a response via
        ``send_client_content(turn_complete=True)``.

        This is Gemini Live's idiomatic equivalent of OpenAI-Realtime's
        ``conversation.item.create(role=user) + response.create``. Shared by
        ``_create_response_gemini`` (callers choose error policy) and
        ``inject_text_and_request_response`` (proactive — must propagate
        errors so the caller can re-queue). Errors propagate here; callers
        that need to swallow wrap it.
        """
        # Proactive plugin notifications use a provider ``role=user`` message
        # as a transport detail, but they do not replace the real user's turn.
        # Keep that distinction explicit so a notification cannot cancel a
        # still-running tool call owned by the current user turn.
        if starts_user_turn:
            self.note_user_turn_started()
        from google.genai import types as genai_types

        parts = []
        for image_bytes in images_bytes:
            parts.append(
                genai_types.Part.from_bytes(
                    data=image_bytes,
                    mime_type=image_mime_type,
                )
            )
        parts.append(genai_types.Part(text=text))
        content = genai_types.Content(
            parts=parts,
            role="user",
        )
        # Capture identity **before sending**. A new pending debt may be armed during this await, but it is not
        # delivered by this send. Reading only global state afterward would make an earlier-started send returning now
        # incorrectly claim that debt, starting TTL before the subsequent content is available.
        delivering_debt_id = (
            getattr(self, "_gemini_cancelled_terminal_id", None)
            if getattr(self, "_gemini_cancelled_terminal_awaiting_delivery", False)
            else None
        )
        await self._gemini_session.send_client_content(
            turns=[content],
            turn_complete=True,
        )
        # Gemini has no response.cancel: the interrupted turn is stopped only when **this content is delivered**,
        # The provider owes a terminal event only from this point. If the deadline still starts at handle_interruption,
        # slow ASR handoff and this send (plus image compression for multimodal input) can expire it before the provider receives
        # the interruption, causing A's terminal event to settle the successor token as the current turn; precisely
        # the regression this change fixes.
        # Refresh only once: renewing on every send would indefinitely extend a debt never cleared by a terminal event.
        # Use getattr for both fields: substitute clients without full construction call this send directly
        # (tests/unit/test_proactive_sm_integration.py contains one), and
        # _consume_cancelled_terminal() already reads the same fields this way.
        if (
            delivering_debt_id is not None
            and getattr(self, "_gemini_cancelled_terminal_id", None)
            is delivering_debt_id
            and getattr(self, "_gemini_cancelled_terminal_pending", False)
            and getattr(
                self, "_gemini_cancelled_terminal_awaiting_delivery", False
            )
        ):
            self._gemini_cancelled_terminal_awaiting_delivery = False
            self._gemini_cancelled_terminal_deadline = (
                time.monotonic() + GEMINI_CANCELLED_TERMINAL_TTL_SECONDS
            )

    async def _create_response_gemini(
        self,
        instructions: str,
        *,
        raise_on_error: bool = False,
        starts_user_turn: bool = True,
    ) -> None:
        """Send text content to Gemini and trigger response."""
        if not self._gemini_session:
            logger.warning("Gemini session not available for create_response")
            if raise_on_error:
                raise RuntimeError("Gemini session not available for create_response")
            return

        # Skip empty sends to avoid contaminating Gemini conversation history during warmup.
        if not instructions or not instructions.strip():
            logger.info("Gemini: skipping empty content (warmup or empty message)")
            return

        try:
            await self._gemini_send_user_turn(
                instructions,
                starts_user_turn=starts_user_turn,
            )
            logger.info("Gemini: sent client content, waiting for response")
        except Exception as e:
            logger.error(f"Error sending client content to Gemini: {e}")
            if raise_on_error:
                raise

    async def _create_response_gemini_with_skip_guard(
        self,
        instructions: str,
        *,
        skipped: bool = False,
        raise_on_error: bool = False,
        starts_user_turn: bool = True,
    ) -> None:
        """Set Gemini skip state only for a successfully-started skipped turn."""
        if not skipped:
            await self._create_response_gemini(
                instructions,
                raise_on_error=raise_on_error,
                starts_user_turn=starts_user_turn,
            )
            return

        previous_skip = self._skip_until_next_response
        self._skip_until_next_response = True
        try:
            await self._create_response_gemini(
                instructions,
                raise_on_error=raise_on_error,
                starts_user_turn=starts_user_turn,
            )
        except Exception:
            self._skip_until_next_response = previous_skip
            raise

    async def _send_tool_result_gemini(
        self,
        results: List[ToolResult],
        *,
        provider_session=None,
        owner=None,
    ) -> None:
        """Gemini Live SDK — batch all tool results into one
        ``send_tool_response`` call (matches the SDK's expectation when
        the model issues multiple parallel function calls)."""
        session = provider_session if provider_session is not None else self._gemini_session
        if not session or not results:
            return
        if owner is not None and not self._tool_task_owner_is_current(owner):
            return
        if types is None:  # SDK unavailable — should never hit here
            return
        # A sibling can keep a completed lookup waiting. Preserve positional
        # pairing (including anonymous calls) unless the whole batch expired.
        delivery = [result.for_delivery() for result in results]
        if all(current is not original for current, original in zip(delivery, results)):
            return
        function_responses = []
        for r in delivery:
            payload = r.output if isinstance(r.output, dict) else {"result": r.output}
            kw = {"name": r.name, "response": payload}
            if r.call_id:
                kw["id"] = r.call_id
            function_responses.append(types.FunctionResponse(**kw))
        try:
            await session.send_tool_response(function_responses=function_responses)
            if (getattr(self, "supports_activation_standby", False) is True
                    and session is self._gemini_session):
                self._note_live_result_sent()
        except Exception as e:
            logger.error("Gemini send_tool_response failed: %s", e)

    async def _close_gemini(self) -> None:
        """Close Gemini Live API session.

        An async context manager is one-shot: a ``__aexit__()`` interrupted by
        a cancel cannot be resumed by calling it again — the cleanup generator
        has already been unwound, and the second call returns or raises without
        redoing what was interrupted. So the exit must not be interrupted in
        the first place. It runs as a task this client owns and every caller
        awaits it through ``shield``, which matters because a caller here can
        genuinely be cancelled: besides ``close()``, the Gemini proactive
        quarantine in ``_responses_gemini_quarantine.py`` calls this from a fired task.
        """
        if (
            not self._gemini_context_manager
            and not self._gemini_close_retry_contexts
            and getattr(self, "_gemini_proactive_submit_task", None) is None
            and getattr(self, "_gemini_external_submit_task", None) is None
        ):
            return
        # A completed close task may have failed while the SDK context was
        # still retained for a physical-close retry.  Do not keep awaiting the
        # same failed task forever; the next caller must get a fresh attempt.
        close_task = getattr(self, "_gemini_close_task", None)
        if close_task is not None and close_task.done():
            try:
                close_error = close_task.exception()
            except asyncio.CancelledError:
                close_error = asyncio.CancelledError()
            if (close_error is not None or self._gemini_context_manager is not None
                    or self._gemini_close_retry_contexts):
                self._gemini_close_task = None
        await self._own_teardown("_gemini_close_task", self._detach_for_gemini_close)

    async def _retry_gemini_contexts(self, contexts) -> None:
        """Retry captured retired SDK owners, never reread a replacement."""
        for context, session in contexts:
            retained = self._gemini_close_retry_contexts.get(id(context))
            if retained is not None and retained[0] is context:
                await self._close_gemini_context(context, session)

    def _detach_for_gemini_close(self):
        """Seize the context to exit, synchronously (see ``_own_teardown``)."""

        tool_tasks = self._advance_tool_scope()
        return self._close_gemini_with_retries(
            self._gemini_context_manager,
            self._gemini_session,
            tool_tasks,
            retired_contexts=tuple(
                pair for pair in self._gemini_close_retry_contexts.values()
                if pair[0] is not self._gemini_context_manager
            ),
            proactive_submit_task=getattr(
                self, "_gemini_proactive_submit_task", None
            ),
            external_submit_task=getattr(
                self, "_gemini_external_submit_task", None
            ),
        )

    async def _close_gemini_with_retries(
        self, context, session, tool_tasks, *, retired_contexts, **submit_tasks,
    ) -> None:
        # All owners were captured before spawning this shielded teardown.
        # A connection attaching during either await is never ours to close.
        await self._close_gemini_context(context, session, tool_tasks, **submit_tasks)
        await self._retry_gemini_contexts(retired_contexts)

    async def _cancel_gemini_submit_tasks(
        self,
        proactive_submit_task=None,
        external_submit_task=None,
    ) -> None:
        """Cancel and join the SDK sends a closing Gemini session still owns."""

        await self._cancel_gemini_proactive_submit(
            session_closing=True,
            submit_task=proactive_submit_task,
        )
        if (
            external_submit_task is not None
            and external_submit_task is not asyncio.current_task()
            and not external_submit_task.done()
        ):
            external_submit_task.cancel()
            await asyncio.gather(external_submit_task, return_exceptions=True)

    async def _close_gemini_context(
        self,
        context,
        session,
        tool_tasks=(),
        *,
        proactive_submit_task=None,
        external_submit_task=None,
    ) -> None:
        """Exit one Gemini context exactly once, even across replacements."""

        if context is None:
            await self._cancel_gemini_submit_tasks(
                proactive_submit_task, external_submit_task
            )
            await self._await_retired_tool_tasks(tool_tasks)
            return
        registry = self._gemini_context_close_tasks
        key = id(context)
        existing = registry.get(key)
        if existing is not None and existing[0] is context:
            close_task = existing[1]
            # The context is already being exited by an earlier caller, but the
            # submit tasks WE seized are ours to cancel either way -- cancelling
            # an already-finished one is a no-op.
            await self._cancel_gemini_submit_tasks(
                proactive_submit_task, external_submit_task
            )
            await self._await_retired_tool_tasks(tool_tasks)
        else:
            close_task = asyncio.create_task(
                self._close_gemini_impl(
                    context,
                    session,
                    tool_tasks,
                    proactive_submit_task=proactive_submit_task,
                    external_submit_task=external_submit_task,
                )
            )
            registry[key] = (context, close_task)

            def _forget_finished_context(done_task) -> None:
                current = registry.get(key)
                if (
                    current is not None
                    and current[0] is context
                    and current[1] is done_task
                ):
                    registry.pop(key, None)

            close_task.add_done_callback(_forget_finished_context)
        try:
            await asyncio.shield(close_task)
        finally:
            current = registry.get(key)
            if (
                close_task.done()
                and current is not None
                and current[0] is context
                and current[1] is close_task
            ):
                registry.pop(key, None)

    async def _close_gemini_impl(
        self,
        context,
        session,
        tool_tasks=(),
        *,
        proactive_submit_task=None,
        external_submit_task=None,
    ) -> None:
        await self._cancel_gemini_submit_tasks(
            proactive_submit_task, external_submit_task
        )
        await self._await_retired_tool_tasks(tool_tasks)
        if context is None:
            return
        context_key = id(context)
        retry_transport = context_key in self._gemini_close_retry_contexts
        close_error = None
        try:
            await context.__aexit__(None, None, None)
        except Exception as e:
            # A raised exit does not prove that the SDK transport physically
            # exited. Retain that uncertainty for the session registry instead
            # of acknowledging a safe handoff.
            close_error = e
            logger.error(f"Error closing Gemini session: {e}")

        if close_error is not None or retry_transport:
            # google-genai's asynccontextmanager can be exhausted after a
            # failed __aexit__; a second exit may return without touching its
            # WebSocket. The retained AsyncSession owns the actual socket, so
            # use its close() as the physical-release confirmation.
            session_close = getattr(session, "close", None)
            if not callable(session_close):
                if close_error is None:
                    close_error = RuntimeError(
                        "Gemini session has no retryable close operation"
                    )
            else:
                try:
                    await session_close()
                except Exception as e:
                    logger.error(f"Error closing Gemini transport: {e}")
                    if close_error is None:
                        close_error = e
                else:
                    self._gemini_close_retry_contexts.pop(context_key, None)
                    # The SDK context reported an error, but the retained
                    # session has now confirmed the underlying transport is
                    # closed, which is the ownership condition we need.
                    close_error = None

        if close_error is not None:
            # Keep strong references even if a replacement overwrote the
            # current fields while this exit awaited. A later retirement can
            # retry the authoritative SDK transport close. The
            # connection registry will keep its capacity slot occupied until
            # one such retry completes successfully.
            if self._gemini_context_manager is context:
                logger.warning(
                    "Gemini close failed; retaining the context for a later retry"
                )
            self._gemini_close_retry_contexts[context_key] = (context, session)
            raise close_error

        if self._gemini_context_manager is not context:
            # A replacement session attached while the SDK exit ran. Its
            # references — and the client-wide state below — are not ours to
            # clear; ours was the context we just exited.
            logger.info(
                "Gemini close: a replacement session attached; leaving its state alone"
            )
            return

        self._gemini_context_manager = None
        if self._gemini_session is session:
            self._gemini_session = None
        if self.ws is session:
            self.ws = None

        # Reset silence-timeout state (consistent with normal close()).
        self._silence_timeout_triggered = False
        self._last_speech_time = None
        self._silence_reset_pending = False
        self._last_silence_clear_speech_time = 0.0
        self._last_local_loud_time = 0.0
        self._client_vad_active = False
        self._client_vad_last_speech_time = 0.0
        self._speech_detect_start = 0.0
        self._rnnoise_vad_active = False
        self._user_recent_activity_time = 0.0
        self._ai_recent_activity_time = 0.0

        # Reset audio processor state.
        if self._audio_processor is not None:
            self._audio_processor.reset()

        logger.info("Gemini Live API session closed")

    async def _handle_messages_gemini(self) -> None:
        """Handle messages from Gemini Live API."""
        provider_session = self._gemini_session
        if not provider_session:
            logger.error("Gemini session not established")
            return
        connection_generation = self._connection_generation
        # A session handoff can start this loop directly, without a restart.
        if not self._fatal_error_occurred:
            self.note_listener_installed(connection_generation)
        try:
            while not self._fatal_error_occurred:
                if (
                    connection_generation != self._connection_generation
                    or provider_session is not self._gemini_session
                ):
                    logger.info(
                        "Gemini receive loop retired after a replacement connection attached"
                    )
                    return
                try:
                    # Receive the response stream.
                    turn = provider_session.receive()
                    async for response in turn:
                        await self._process_gemini_response(
                            response,
                            provider_session=provider_session,
                            connection_generation=connection_generation,
                        )
                    # receive() is a session-level async generator that exits only on disconnection;
                    # this line does not run during a normal session. The missing-turn_complete fallback now uses
                    # model_turn interval detection inside _process_gemini_response.
                    self._is_responding = False
                except asyncio.CancelledError:
                    logger.info("Gemini message handler cancelled")
                    break
                except Exception as e:
                    error_msg = str(e)
                    classified = classify_provider_failure_text(error_msg)
                    # Detect normal closure only when the exception carries no provider failure signal.
                    if classified is None and ("closed" in error_msg.lower() or "1000" in error_msg):
                        logger.info("Gemini session closed")
                        break
                    else:
                        logger.error(f"Error receiving Gemini response: {e}")
                        if (
                            connection_generation == self._connection_generation
                            and provider_session is self._gemini_session
                            and self.on_connection_error
                        ):
                            await self.on_connection_error(error_msg)
                        break
        except Exception as e:
            logger.error(f"Gemini message handler error: {e}")
        finally:
            outcome_owner = getattr(self, "_gemini_proactive_outcome_owner", None)
            if (
                outcome_owner is not None
                and outcome_owner[0] == connection_generation
                and outcome_owner[1] is provider_session
            ):
                self._settle_gemini_proactive_inject(
                    error_msg="Gemini realtime message loop ended",
                    expected_connection_generation=connection_generation,
                    expected_provider_session=provider_session,
                    expected_outcome_token=outcome_owner[2],
                )
            if self._still_owns_connection(connection_generation):
                outcome_token = getattr(
                    self,
                    "_gemini_external_outcome_token",
                    None,
                )
                if outcome_token is not None:
                    self._settle_gemini_external_turn(outcome_token)

    def _begin_gemini_conversation_observation(self, proactive_token=None):
        self._close_realtime_conversation_observation("unknown")
        self._realtime_conversation_observation = {
            "reply_id": uuid.uuid4().hex,
            # The UI's time-window boundary and a pending request token do not
            # prove which request owns an ID-less provider frame.
            "origin": None,
            "started": False, "closed": False, "lifecycle": "realtime",
            "allow_text_continuations": True,
            "_proactive_token": proactive_token,
        }

    def submitted_after_reconnect(self, speech_id: str, prepared_connection: int) -> bool:
        """The same utterance was prepared before quarantine and sent after it."""
        token = getattr(self, "_gemini_external_outcome_token", None)
        return (
            isinstance(token, GeminiExternalInput) and token.current_for(self, speech_id)
            and token.prepared_connection == prepared_connection != token.connection
        )

    def has_pending_voice_input_after(self, scope: int) -> bool:
        """A completed reply or a new tool scope alone is not user speech."""
        pending = TranscriptRotation.pending(self)
        return pending is not None and pending.registration is None and pending.follows(scope)

    def _track_gemini_input(self, *, words, speech_started, interrupted, retire_tools):
        """One pending input spans transcript chunks until its reply opens."""
        if not (words or speech_started or interrupted):
            return
        pending = TranscriptRotation.pending(self)
        if speech_started:
            self.note_user_turn_started()
        elif retire_tools:
            self._retire_interrupted_gemini_tools()

        live_reply = self._live_reply_expects_terminal()
        if live_reply and not interrupted:
            # A transcript tail can still belong to this reply. Only an onset
            # identifies overlapping speech, and the old reply owns its tools
            # until the provider ends it.
            if speech_started:
                self._gemini_onset_during_reply = (self._connection_generation, self._current_turn_epoch)
            return
        # A spoken reply releases its rotation. A tool-only reply keeps it
        # for retries. Both end at the next explicit onset or new words.
        if pending is not None:
            new_input = pending.completed and (speech_started or words)
            if new_input or pending.scope != self._tool_scope_generation:
                self._pending_voice_rotation = pending.successor(new_input=new_input, interrupted=interrupted)
            return
        # Late playback can reopen audio dispatch without reopening the reply.
        after_reply = (
            interrupted or self._interrupted or (self._is_responding and not live_reply)
            or getattr(self, "_gemini_completed_epoch", None) == self._current_turn_epoch
        )
        if words or (speech_started and after_reply) or (interrupted and self._gemini_user_transcript.strip()):
            self._pending_voice_rotation = TranscriptRotation(self, after_reply=after_reply)

    def _finish_gemini_input(self, *, interrupted: bool, complete: bool) -> None:
        """Keep a tool-only retry with its input, or hand off to overlapping speech."""
        pending = TranscriptRotation.pending(self)
        onset = getattr(self, "_gemini_onset_during_reply", None)
        self._gemini_onset_during_reply = None
        if pending is not None:
            # Until a tool call arrives, a late completion can still
            # belong to the interrupted output. Keep the same input open.
            # A single provider frame may report both interruption and
            # completion. Only the latter closes a tool-only input.
            if complete and pending.tool_received:
                pending.completed = True
        elif self._is_responding and (
            interrupted or onset == (self._connection_generation, self._current_turn_epoch)
        ):
            # An explicit interruption also ends resumed tail playback,
            # even though that fragment never owed us another completion.
            # The next tool can precede transcription. This provisional key
            # is not a transcript admission and cannot enable anything.
            self._pending_voice_rotation = TranscriptRotation(self, after_reply=True)

    async def _admit_gemini_input(self, *, external=None) -> TranscriptRotation:
        """Both normal replies and interruptions use the same admission."""
        pending = TranscriptRotation.pending(self)
        rotation = pending or TranscriptRotation(self)
        if self._gemini_user_transcript and (self.on_input_transcript or self.on_input_transcript_with_route):
            # An interruption can deliver the first part before the reply.
            # A rejected trailing chunk must not erase that admission.
            prior = rotation.registration
            with rotation.bind(admitting=True):
                if not await self._deliver_input_transcript(self._gemini_user_transcript):
                    rotation.registration = prior
        elif pending is None:
            rotation.external = external
        if rotation.registration is None:
            rotation.release()
        return rotation

    def _gemini_starts_reply(self) -> bool:
        """Apply the same new-turn test to tools, external ASR and output."""
        if self._is_responding:
            return False
        recent_output = (
            self._ai_recent_activity_time > 0
            and time.time() - self._ai_recent_activity_time <= self._ai_recent_activity_window
        )
        # A short gap can still be a genuine exchange. After a cancellation,
        # speech alone cannot distinguish a new answer from the old tail.
        spoke_after_output = self._user_recent_activity_time > self._ai_recent_activity_time
        return not recent_output or (
            spoke_after_output and (not self._interrupted or self._gemini_user_transcript_after_interrupt)
        )

    def _gemini_interrupt_retires_tools(self, *, starts_reply, collector, interrupted, complete) -> bool:
        """An ID-less terminal can revoke tools only in an unambiguous reply."""
        scope = getattr(self, "_tool_scope_generation", 0)
        last = getattr(self, "_gemini_reply_scope", None)
        overlap = getattr(self, "_gemini_reply_overlap", False)
        if overlap and last is None:
            # A completion ends a reply, not delivery of its tool batch.
            # Protect only work that was already pending in this scope.
            overlap = any(
                task is not collector and not task.done()
                and any(
                    entry.owner.scope_generation == scope and not entry.abandoned
                    and not self._tool_call_was_cancelled(entry.owner, entry.call.call_id)
                    for entry in batch.entries
                )
                for task, batch in self._tool_batch_by_collector_task().items()
            )
        previous = last not in (None, scope)
        if starts_reply or collector is not None:
            # A tool call can be the only evidence of a new reply. A late
            # audio or transcription fragment cannot start one on its own.
            overlap = overlap or previous
            self._gemini_reply_scope = scope
        self._gemini_reply_overlap = overlap
        if not (interrupted or complete):
            return False

        # External-ASR settlement has a deadline. Its expiry does not prove
        # that an anonymous interruption belongs to the successor's tools.
        self._gemini_reply_scope = None
        ambiguous = previous or overlap or getattr(self, "_gemini_cancelled_terminal_pending", False)
        return interrupted and not ambiguous

    def _retire_interrupted_gemini_tools(self) -> None:
        # A notification can interrupt generation without user speech. Its
        # abandoned handler may still be running after the collector exited.
        entries = self._tool_batch_entries_by_task()
        abandoned = {
            task for task, entry in entries.items()
            if entry.abandoned and not task.done() and self._tool_task_owner_is_current(entry.owner)
        }
        if not abandoned:
            self.note_user_turn_started()
            return

        # Keep the abandoned work's scope, but invalidate any notification
        # already waiting for tools before it can interrupt the user.
        self._gemini_tool_wait_interruption = object()

        # Retire live calls and their collectors together, even if a handler
        # ignores cancellation. Call IDs can be absent or reused.
        retired = self._retired_tool_task_registry()
        for task in (entries.keys() | self._tool_batch_by_collector_task().keys()) - retired - abandoned:
            if not task.done():
                task.cancel()
                retired.add(task)

    async def _process_gemini_response(
        self,
        response,
        *,
        provider_session=None,
        connection_generation: int | None = None,
    ) -> None:
        """Process a single Gemini response event."""
        if connection_generation is None:
            connection_generation = self._connection_generation
        if not self._still_owns_connection(connection_generation):
            return
        handoff_turn_epoch = self._current_turn_epoch
        handoff_input_sequence = getattr(
            self, "_voice_handoff_response_input_sequence", 0,
        )
        external_outcome_token = getattr(
            self,
            "_gemini_external_outcome_token",
            None,
        )
        try:
            # Handle tool calls: dispatch every function_calls entry to
            # ``on_tool_call`` and return all results together via ``send_tool_response``
            # (Gemini Live expects a batch response, rather than individual responses).
            session = provider_session if provider_session is not None else self._gemini_session
            # A local interruption can advance the tool scope while this
            # reply still owns its terminal. Only a replacement connection
            # or an actual successor reply supersedes the frame itself.
            event_epoch = self._current_turn_epoch

            def event_owner_is_current() -> bool:
                return (
                    self._current_turn_epoch == event_epoch
                    and connection_generation == self._connection_generation
                    and (provider_session is None or session is self._gemini_session)
                )

            def settle_event_outcome(error_msg=None) -> None:
                if provider_session is None:
                    self._settle_gemini_proactive_inject(error_msg=error_msg)
                    return
                owner = getattr(self, "_gemini_proactive_outcome_owner", None)
                if (
                    owner is not None
                    and owner[0] == connection_generation
                    and owner[1] is session
                ):
                    owner_scope = owner[4] if len(owner) > 4 else None
                    if (
                        owner_scope is not None
                        and owner_scope
                        != getattr(self, "_tool_scope_generation", 0)
                    ):
                        # This terminal belongs to the USER's turn, not to the
                        # proactive inject: the connection and the session both
                        # survive a new user turn, so only the scope tells them
                        # apart. Settling it as a COMPLETION would report the
                        # notification delivered on the strength of a response
                        # that was abandoned, and the caller drops the callback
                        # instead of re-queueing it. Force a rejection so it
                        # goes back in the queue for the live turn.
                        error_msg = error_msg or (
                            "Gemini proactive response was abandoned by a new "
                            "user turn"
                        )
                    self._settle_gemini_proactive_inject(
                        error_msg=error_msg,
                        expected_connection_generation=connection_generation,
                        expected_provider_session=session,
                        expected_outcome_token=owner[2],
                    )

            if not event_owner_is_current():
                return
            collector = None
            if hasattr(response, 'tool_call') and response.tool_call:
                fcs = list(getattr(response.tool_call, 'function_calls', []) or [])
                if fcs:
                    # A tool may precede the reply that rotates the host ID.
                    # Use the same submission for both, never the latest utterance.
                    metadata = {}
                    if isinstance(external_outcome_token, GeminiExternalInput):
                        sid = external_outcome_token.speech_id
                        metadata["submitted_speech_id"] = sid if external_outcome_token.current_for(self, sid) else ""
                    calls = []
                    for fc in fcs:
                        args = dict(getattr(fc, 'args', None) or {})
                        calls.append(ToolCall(
                            name=getattr(fc, 'name', '') or '',
                            arguments=args,
                            call_id=getattr(fc, 'id', '') or '',
                            raw_arguments=json.dumps(args, ensure_ascii=False),
                            provider_meta=metadata.copy(),
                        ))
                    if self.on_tool_call is None:
                        logger.warning(
                            "Gemini tool_call received but no on_tool_call handler — replying with error"
                        )
                    owner = self._capture_tool_task_owner(
                        session,
                        connection_generation=connection_generation,
                    )
                    collector = self._start_gemini_tool_batch(calls, owner)

            cancellation = getattr(response, 'tool_call_cancellation', None)
            if cancellation:
                self._cancel_tool_call_ids(list(getattr(cancellation, 'ids', None) or []))

            vad_signal = getattr(response, 'voice_activity_detection_signal', None)
            vad_signal_type = getattr(vad_signal, 'vad_signal_type', None)
            activity = getattr(response, 'voice_activity', None)
            activity_type = getattr(activity, 'voice_activity_type', None)
            server_content = getattr(response, 'server_content', None)
            input_text = getattr(getattr(server_content, "input_transcription", None), "text", None)
            if input_text:
                self._gemini_user_transcript += input_text
                if self._interrupted:
                    self._gemini_user_transcript_after_interrupt = True

            # Classify this frame once, before any callback can release a result.
            was_interrupted = bool(getattr(server_content, 'interrupted', False))
            complete = bool(getattr(server_content, 'turn_complete', False))
            has_ai_content = bool(
                getattr(server_content, 'model_turn', None)
                or getattr(server_content, 'output_transcription', None)
            )
            starts_reply = has_ai_content and self._gemini_starts_reply()
            if starts_reply:
                # Discard stale cancellation before either tools or external
                # ASR can attribute this reply's interruption to an old tail.
                self._consume_cancelled_terminal()
            retire_tools = self._gemini_interrupt_retires_tools(
                starts_reply=starts_reply, collector=collector,
                interrupted=was_interrupted, complete=complete,
            )
            speech_started = (
                (vad_signal_type is not None and str(getattr(vad_signal_type, 'value', vad_signal_type)).endswith("_SOS"))
                or getattr(activity_type, 'value', activity_type) == "ACTIVITY_START"
            )
            self._track_gemini_input(
                words=bool(input_text and input_text.strip()), speech_started=speech_started,
                interrupted=was_interrupted, retire_tools=retire_tools,
            )

            proactive_owner = getattr(self, "_gemini_proactive_outcome_owner", None)
            proactive_token = None
            if (
                proactive_owner is not None
                and proactive_owner[0] == connection_generation
                and proactive_owner[1] is session
                and (len(proactive_owner) <= 4 or proactive_owner[4] == getattr(self, "_tool_scope_generation", 0))
            ):
                proactive_token = proactive_owner[2]
            native_input = (
                not self._skip_until_next_response and external_outcome_token is None and proactive_token is None
            )
            if native_input and collector is not None:
                pending = TranscriptRotation.pending(self)
                if pending is not None:
                    pending.tool_received = True

            if server_content:
                # Warning: detect turn start whichever arrives first, model_turn or output_transcription.
                if has_ai_content and not self._is_responding:
                    # Even a continuation owns its callbacks. Only a confirmed
                    # start may claim a new voice-handoff input marker.
                    self._is_responding = True
                    self._turn_epoch += 1
                    self._current_turn_epoch = self._turn_epoch
                    event_epoch = self._current_turn_epoch
                    self._current_turn_host_id = self._read_host_turn_id()
                    if starts_reply:
                        # Only a recognized new response may claim this input.
                        # Canceled/late content still advances the legacy epoch,
                        # but must not borrow a successor's handoff marker.
                        handoff_turn_epoch = self._current_turn_epoch
                        handoff_input_sequence = getattr(
                            self, "_voice_handoff_input_sequence", 0,
                        )
                        self._voice_handoff_response_input_sequence = handoff_input_sequence
                        self._interrupted = False
                        # Send accumulated user input before the AI starts responding.
                        rotation = await self._admit_gemini_input(external=external_outcome_token)
                        if not event_owner_is_current():
                            return
                        if self.on_input_transcript or self.on_input_transcript_with_route:
                            self._gemini_user_transcript = ""
                        self._begin_gemini_conversation_observation(proactive_token)
                        self._gemini_user_transcript_after_interrupt = False
                        self._is_first_text_chunk = True  # Reset the first-chunk flag.
                        self._gemini_current_transcript = ""  # Clear accumulation.
                        self._gemini_turn_emitted_output = False
                        if not self._skip_until_next_response and not self._interrupted and self.on_new_message:
                            with rotation.bind():
                                await self.on_new_message()
                            if not event_owner_is_current():
                                return
                            # Core rotates the host speech id while opening the
                            # new message. Gemini tool calls can arrive in a
                            # later standalone event for this same provider
                            # turn, so keep their ownership snapshot aligned.
                            self._current_turn_host_id = self._read_host_turn_id()
                        rotation.release()
                    else:
                        # A late fragment reopens _is_responding for dispatch,
                        # but a second turn_complete is not guaranteed.
                        self._gemini_continuation = (self._connection_generation, self._turn_epoch)
                        observation = getattr(self, "_realtime_conversation_observation", None)
                        if proactive_token is not None and (
                            observation is None or observation.get("_proactive_token") != proactive_token
                        ):
                            # The pending inject proves a new request, not which
                            # request owns these ID-less late frames. Do not
                            # correct the previous reply or guess a new owner.
                            self._close_realtime_conversation_observation("unknown")
                            self._realtime_conversation_observation = None
                        logger.debug(
                            "Gemini: late content after premature turn_complete/interruption (%.2fs ago), treating as continuation",
                            time.time() - self._ai_recent_activity_time,
                        )

                # Handle output transcription: stream each chunk to the frontend.
                # Does not participate in new-turn detection; late transcription after turn_complete appends
                # to the current turn's bubble with isNewMessage=false (correct behavior).
                if hasattr(server_content, 'output_transcription') and server_content.output_transcription:
                    output_trans = server_content.output_transcription
                    if hasattr(output_trans, 'text') and output_trans.text:
                        text = output_trans.text
                        self._gemini_current_transcript += text
                        if not self._skip_until_next_response and not self._interrupted and self.on_text_delta:
                            self._gemini_turn_emitted_output = True
                            self._ai_recent_activity_time = time.time()
                            await self._observed_text_callback(self.on_text_delta, text, self._is_first_text_chunk)
                            if not event_owner_is_current():
                                return
                            self._is_first_text_chunk = False

                # Handle model output (audio).
                if server_content.model_turn:
                    for part in server_content.model_turn.parts:
                        # Skip thinking/thought parts.
                        if hasattr(part, 'thought') and part.thought:
                            continue

                        # Handle audio.
                        if hasattr(part, 'inline_data') and part.inline_data:
                            if isinstance(part.inline_data.data, bytes):
                                if not self._skip_until_next_response and not self._interrupted and self.on_audio_delta:
                                    self._gemini_turn_emitted_output = True
                                    self._ai_recent_activity_time = time.time()
                                    await self.on_audio_delta(part.inline_data.data)
                                    if not event_owner_is_current():
                                        return

                # The output callbacks may have interrupted this very reply.
                # Their ownership checks exclude a successor's cancellation.
                # A combined interrupted/complete frame spends one record.
                _owed_to_cancelled = (was_interrupted or complete) and self._consume_cancelled_terminal()
                current_terminal = (
                    (was_interrupted or complete) and not _owed_to_cancelled
                    and handoff_turn_epoch == self._turn_epoch == self._current_turn_epoch
                    and event_owner_is_current()
                )
                # Audio can stay interrupted through a whole tool-only reply.
                # Its completion belongs to the input, not the playback state.
                if current_terminal and native_input:
                    self._finish_gemini_input(interrupted=was_interrupted, complete=complete)

                # Warning: deliberately do **not** trigger on_audio_done here (issue #1566's audio-completion signal;
                # see _transport.py's response.audio.done branch). Gemini (native +
                # lanlan.app free proxy) has only turn_complete as its end signal, and it can
                # precede late audio; three comments in this file already acknowledge this ('late content
                # after premature turn_complete', 'late transcription arriving after turn_complete',
                # 'late audio after premature Gemini turn_complete'). Attaching on_audio_done to
                # turn_complete would recreate 'declaring playback finished before audio finishes', precisely
                # this issue. Gemini continues relying on the frontend give-up timer:
                # missing the signal is an acceptable degradation; sending it early is not.
                if complete:
                    # Gemini Live API does not return token counts; record call counts only.
                    try:
                        from utils.token_tracker import TokenTracker
                        TokenTracker.get_instance().record(
                            model=self.model or "gemini-live",
                            prompt_tokens=0, completion_tokens=0, total_tokens=0,
                            call_type="conversation_realtime_gemini",
                            source="main_logic/omni_realtime_client",
                        )
                    except Exception:
                        pass
                    self._is_responding = False
                    if (
                        not _owed_to_cancelled
                        and external_outcome_token is not None
                        and self._still_owns_connection(connection_generation)
                    ):
                        self._settle_gemini_external_turn(
                            external_outcome_token
                        )
                    if not was_interrupted:
                        settle_event_outcome()
                    if current_terminal and not self._interrupted and not was_interrupted:
                        self._gemini_completed_epoch = self._current_turn_epoch
                        # Gemini has no per-event turn ID. Use the existing
                        # turn/cancellation classification and this event's
                        # snapshot, never a marker replaced across callbacks.
                        self._note_voice_handoff_input_boundary(
                            expected_sequence=handoff_input_sequence,
                        )
                    if not _owed_to_cancelled and event_owner_is_current() and not self._skip_until_next_response:
                        self._close_realtime_conversation_observation("cancelled" if was_interrupted else "completed")
                        turn_complete_reason = getattr(server_content, 'turn_complete_reason', None)
                        if (
                            not was_interrupted
                            and turn_complete_reason
                            and _is_safety_violation_signal(turn_complete_reason)
                            and self.on_status_message
                        ):
                            had_output = bool(
                                getattr(self, '_gemini_turn_emitted_output', False)
                                or getattr(self, '_audio_delta_count', 0) > 0
                                or getattr(self, '_output_transcript_buffer', '')
                                or getattr(self, '_current_response_transcript', '')
                            )
                            reason_token = clean_safety_reason_token(turn_complete_reason)
                            status_code = (
                                "API_POLICY_VIOLATION_PARTIAL"
                                if had_output
                                else "API_POLICY_VIOLATION"
                            )
                            details = {"model": getattr(self, "model", None)}
                            if reason_token:
                                details["finish_reason"] = reason_token
                            await self.on_status_message(json.dumps({
                                "code": status_code,
                                "details": details,
                            }))
                            if not event_owner_is_current():
                                return
                    self._gemini_turn_emitted_output = False
                    if self._skip_until_next_response:
                        self._skip_until_next_response = False
                        logger.info("Gemini: skipped response (prime_context priming)")
                    elif self.on_response_done:
                        await self.on_response_done()
                        if not event_owner_is_current():
                            return

                # Check for interruption.
                if was_interrupted:
                    if not _owed_to_cancelled and event_owner_is_current():
                        self._close_realtime_conversation_observation("cancelled")
                    if (
                        not _owed_to_cancelled
                        and external_outcome_token is not None
                        and self._still_owns_connection(connection_generation)
                    ):
                        self._settle_gemini_external_turn(
                            external_outcome_token
                        )
                    settle_event_outcome(
                        error_msg="Gemini proactive response interrupted"
                    )
                    if self._skip_until_next_response:
                        self._skip_until_next_response = False
                        logger.info("Gemini: skipped response interrupted, reset skip flag")
                    self._interrupted = True
                    self._is_responding = False
                    self._gemini_turn_emitted_output = False
                    # Even a whitespace chunk is a playback signal. Only
                    # actual words can be admitted as user input.
                    if self._gemini_user_transcript:
                        self._gemini_user_transcript_after_interrupt = True
                    if self._gemini_user_transcript.strip():
                        # Keep an accepted registration until its reply opens.
                        await self._admit_gemini_input()
                        if not event_owner_is_current():
                            return
                    self._gemini_user_transcript = ""
                    logger.info("Gemini response was interrupted by user")

        except Exception as e:
            logger.error(f"Error processing Gemini response: {e}")
