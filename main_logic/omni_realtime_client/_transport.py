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
"""WebSocket transport, session setup, and receive loop for ``OmniRealtimeClient``.

Domain methods are split across internal mixins (``_transport_ingress``,
``_transport_media``, ``_transport_lifecycle``) composed into ``_TransportMixin``.
Extracted mixins resolve patchable module symbols lazily via function-local
``from . import _transport as _transport_facade`` imports (including
``OMNI_WS_FRAME_LIMIT_BYTES``, ``_TransportMixin._WS_FRAME_LIMIT``,
``IMAGE_IDLE_RATE_MULTIPLIER``, ``NATIVE_IMAGE_MIN_INTERVAL``,
``VISION_ANALYSIS_MAX_TOKENS``, ``calculate_text_similarity``,
``schedule_conversation_fact_observed_best_effort``, ``time``, ``uuid``,
``websockets``, and ``logger``) so monkeypatches on
``main_logic.omni_realtime_client._transport`` remain effective without
creating circular top-level imports.
"""

from contextlib import nullcontext

from ._shared import (
    GEMINI_CANCELLED_TERMINAL_TTL_SECONDS,
    GLM_REALTIME_BETA_FIELDS,
    glm_realtime_gateway_model,
    Any,
    Callable,
    Dict,
    IMAGE_IDLE_RATE_MULTIPLIER,
    ImageStageResult,
    List,
    NATIVE_IMAGE_MIN_INTERVAL,
    OMNI_WS_FRAME_LIMIT_BYTES,
    Optional,
    ToolCall,
    TranscriptRotation,
    TurnDetectionMode,
    VisualDeliveryMode,
    VISION_ANALYSIS_MAX_TOKENS,
    _IMAGE_ANALYSIS_PENDING_DESCRIPTION,
    asyncio,
    base64,
    calculate_text_similarity,
    get_stepfun_tts_default_voice,
    json,
    logger,
    np,
    parse_arguments_json,
    resolve_realtime_dialect,
    time,
    uuid,
    websockets,
)
from main_logic.agent_event_bus import conversation_reply_observation, schedule_conversation_fact_observed_best_effort
from main_logic.provider_failure_signals import (
    CODES_REQUIRING_MSG_DETAIL,
    _is_safety_violation_signal,
    classify_provider_failure_text,
    clean_safety_reason_token,
    extract_safety_violation_error_code,
)
from utils.tts.providers.openai import normalize_openai_tts_voice
from ._arbiter_types import _EventExpiredBeforeWrite, _RealtimeEventOwnerRetired
from ._protocol_capabilities import (
    ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES,
    _response_id_text,
)
from ._transport_contract import (
    RealtimeTransportAdapter,
    resolve_realtime_transport_adapter,
)
from ._transport_ingress import _TransportIngressMixin
from ._transport_lifecycle import _ATTACHED_TRANSPORT, _TransportLifecycleMixin
from ._transport_media import _TransportMediaMixin


_VOICE_RESPONSE_DELTAS = frozenset({
    "response.text.delta", "response.output_text.delta",
    "response.audio.delta", "response.output_audio.delta",
    "response.audio_transcript.delta", "response.output_audio_transcript.delta",
})
_VOICE_RESPONSE_TRANSCRIPT_ENDS = frozenset({
    "response.audio_transcript.done", "response.output_audio_transcript.done",
})
_VOICE_AUDIO_DELTAS = frozenset({"response.audio.delta", "response.output_audio.delta"})
_VOICE_TRANSCRIPT_DELTAS = frozenset({
    "response.audio_transcript.delta", "response.output_audio_transcript.delta",
})

# Input transcription model for OpenAI Realtime sessions. gpt-4o-mini-transcribe
# shuts down 2027-02-26; gpt-transcribe is the replacement OpenAI documents for
# transcribing committed turns inside a Realtime session. gpt-live-transcribe is
# not used: it supports neither server_vad nor semantic_vad, and these sessions
# rely on semantic_vad. Mirrors the OpenAI ASR worker's model choice.
_OPENAI_INPUT_TRANSCRIPTION_MODEL = "gpt-transcribe"

# Ceiling on each host step inside a fail-open release that may be cut short.
# The arbiter bounds the WHOLE notification with one shared budget
# (_STUCK_RELEASE_NOTIFY_TIMEOUT, 2.0s); without a per-step ceiling the first
# await consumes it and everything after it is cancelled where it stands.
# Three bounded steps x 0.5s leaves the rest of the arbiter's budget for the
# speech-id rotation, which gets no ceiling of its own because it is last —
# nothing behind it can be starved. That is a necessary condition, not a
# guarantee: asyncio.wait_for bounds when the cancellation is DELIVERED, not
# when the coroutine returns, and the outer budget still reaches the rotation.
_STUCK_RELEASE_STEP_TIMEOUT = 0.5


# How many finished response ids to remember for usage deduplication. A repeat
# arrives right behind its original, so this only has to outlive the events
# interleaved between them; it is a leak guard, not a history.
_USAGE_RECORDED_ID_LIMIT = 32
_RECENT_RESPONSE_TERMINAL_LIMIT = 32
_INPUT_ROUTE_IDENTITY_ITEM_LIMIT = 8
# ``None`` is a valid route owner (no active game route), so the "nothing to
# freeze" answer needs its own sentinel.
_NO_ROUTE_IDENTITY_COMMIT = object()

# How many utterance ids a ``speech_started`` may have scoped and still be
# recognised when that utterance's transcript arrives. Input transcription is
# its own job on these providers, so a transcript can land several turns after
# the speech it describes; anything older than this is indistinguishable from a
# new user turn, which is also the safe reading -- it retires stale tool work.
_RAW_SCOPED_UTTERANCE_MEMORY = 8

# Oldest capture age still trusted when translating a frame's monotonic
# ingress stamp into wall clock for the plugin bus. Frames reach the bus within
# a couple of seconds of capture; anything past this is a caller whose
# "captured_at" is not on the monotonic clock at all, and guessing a wall time
# from it would put the record decades away.
_FRAME_BUS_MAX_CAPTURE_AGE_SECONDS = 300.0

# Fatal error-event classification matches substrings ('429'/'1008'/'503'/'quota'...). Previously
# it inspected str(event['error']), the entire dictionary repr including our own
# generated correlation IDs such as event_user_item_<uuid4().hex>. Hex uses
# 0-9a-f, containing every character in 429: a random 32-character ID contains it about 0.7%
# of the time, 1008 about 0.04%, and 503 about 0.7%. One collision turns ordinary event
# rejection into fatal quota/policy errors, closing realtime mid-utterance unpredictably.
# IDs carry correlation only, never classification meaning; remove them before classification.
#
# Remove ID fields only, preserving message/code/type/param and real signals such as code:1008 or HTTP 429.
# Removed fields still enter diagnostics and on_connection_error, losing no information.
def _is_correlation_key(key: str) -> bool:
    lowered = key.lower()
    return lowered == "id" or lowered.endswith("_id")


def _error_classification_text(error: Any) -> str:
    """Build the keyword-matching text for an ``error`` event, minus correlation ids."""
    if isinstance(error, dict):
        return " ".join(
            str(value)
            for key, value in error.items()
            if value is not None and not _is_correlation_key(str(key))
        )
    return str(error or "")


def _peer_close_descriptor(received_code) -> str:
    """Name a peer close by its code alone, never by its reason text."""

    if received_code is None:
        return "WebSocket closed without a close code"
    return f"WebSocket close code {received_code}"


def _classify_peer_close(received_code, received_reason) -> tuple[str, dict[str, str] | None]:
    """Map a peer close to existing stable UI codes without exposing its reason."""

    code = classify_provider_failure_text(received_reason)
    if code is None and received_code == 1008:
        # The reason said nothing, but the close code alone is a policy
        # signal on every provider that sends it.
        code = "API_1008_FALLBACK"
    if code is None:
        return "CHARACTER_DISCONNECTED", None
    if code in CODES_REQUIRING_MSG_DETAIL:
        # The reason string is peer-controlled and deliberately withheld, but
        # these codes' i18n strings interpolate {{msg}} — emitting them with
        # no msg renders the raw placeholder to the user. Substitute the close
        # code, which is ours to disclose and is what a bug report needs.
        return code, {"msg": _peer_close_descriptor(received_code)}
    return code, None


def _extract_realtime_response_safety_details(response: Any) -> dict[str, Any] | None:
    """Return structured safety-filter details if ``response.done`` ended via policy filter."""
    if not isinstance(response, dict):
        return None
    status = str(response.get("status") or "").strip().lower()
    if status not in ("failed", "incomplete"):
        return None
    status_details = response.get("status_details")
    details_reason = status_details.get("reason") if isinstance(status_details, dict) else None
    details_err = status_details.get("error") if isinstance(status_details, dict) else None
    details_err_code = (
        (details_err.get("code") or details_err.get("type"))
        if isinstance(details_err, dict)
        else None
    )
    finish_reason = response.get("finish_reason")
    block_reason = response.get("block_reason")
    enum_signal = _is_safety_violation_signal(
        details_reason,
        details_err_code,
        finish_reason,
        block_reason,
    )
    err_signal_code = None
    if details_err is not None:
        err_signal_code = extract_safety_violation_error_code(
            _error_classification_text(details_err)
        )
    if not enum_signal and not err_signal_code:
        return None
    reason_token = (
        clean_safety_reason_token(details_reason)
        or clean_safety_reason_token(finish_reason)
        or clean_safety_reason_token(details_err_code)
        or err_signal_code
    )
    block_token = clean_safety_reason_token(block_reason)
    out: dict[str, Any] = {}
    if reason_token:
        out["finish_reason"] = reason_token
    if block_token:
        out["block_reason"] = block_token
    return out


class RealtimeImagePayloadTooLargeError(RuntimeError):
    """A callback image cannot fit the provider's WebSocket frame limit."""



class _TransportMixin(_TransportIngressMixin, _TransportMediaMixin, _TransportLifecycleMixin):
    _WS_FRAME_LIMIT = OMNI_WS_FRAME_LIMIT_BYTES  # safe threshold below 256KB server cap

    def _realtime_transport(self) -> RealtimeTransportAdapter:
        """Return the stateless transport adapter matching this client's mode."""
        return resolve_realtime_transport_adapter(self)





















    async def connect(self, instructions: str, native_audio=True) -> None:
        """Establish WebSocket connection with the Realtime API."""
        self._native_audio = native_audio
        # Validate turn_detection_mode BEFORE any side effect (websockets.connect,
        # silence-check task, or Gemini SDK init). Applies uniformly to all providers.
        if self.turn_detection_mode not in (TurnDetectionMode.MANUAL, TurnDetectionMode.SERVER_VAD):
            raise ValueError(f"Invalid turn detection mode: {self.turn_detection_mode}")

        # Instances are reused across sessions; release close()'s frame-copy latch here,
        # or this character silently disappears forever from the frames bus after reconnect,
        # since copying is best effort and emits no failure.
        self._frame_copies_closed = False

        # [ISSUE4c] Reset the tool-call flood window on every (re)connect. The
        # same OmniRealtimeClient instance is reused across sessions, so stale
        # timestamps from a previous connection must not carry over and make the
        # new session's first tool calls look like a burst. Cleared before the
        # provider branch so it covers both Gemini and the WS providers.
        self._recent_tool_call_times = []
        self._clear_input_route_identities()

        # Same reason, same lifetime: response ids are scoped to a connection,
        # so a provider that restarts its numbering (or simply reuses an id)
        # after a reconnect would otherwise have the new session's first turns
        # suppressed as already-billed duplicates.
        self._usage_recorded_ids = []
        # Same lifetime, same reason: the quarantine is lowered only by a
        # response.created on THIS socket, so a replacement connection to a
        # never-announcing upstream would never clear it. Unreachable today
        # (connect() swaps self.ws before any of this can matter, so the old
        # response's events cannot arrive on the new socket) — reset anyway,
        # because 'connection-scoped' should be true by construction.
        self._idless_quarantine = False

        # ``close()`` releases RNNoise/soxr state. The client object is reused
        # across sessions, so recreate that session-owned processor on demand.
        if self._audio_processor is None:
            self._audio_processor = self._create_audio_processor()

        # Dispatch to the active transport adapter (Gemini Live SDK vs raw WebSocket).
        await self._realtime_transport().connect(
            self,
            instructions,
            native_audio=native_audio,
        )

    async def _connect_websocket(
        self,
        instructions: str,
        *,
        native_audio: bool = True,
    ) -> None:
        """Establish a raw WebSocket realtime session and push initial session.update."""
        # Fully reset state when starting a connection.
        self._silence_reset_pending = False
        self._last_silence_clear_speech_time = 0.0
        self._last_local_loud_time = 0.0
        self._client_vad_active = False
        self._client_vad_last_speech_time = 0.0
        self._speech_detect_start = 0.0
        self._rnnoise_vad_active = False
        self._user_recent_activity_time = 0.0
        self._ai_recent_activity_time = 0.0
        if self._audio_processor is not None:
            self._audio_processor.reset()
        # Flush uplink resampler FIR history so a previous session's tail
        # samples don't bleed into the new connection's first frames.
        self._clear_uplink_resampler()

        # WebSocket-based APIs (GLM, Qwen, GPT, Step, Free)
        # GLM Plus must not appear in ?model=; see glm_realtime_gateway_model.
        query_model = (
            glm_realtime_gateway_model(self.model, self.base_url)
            if self._is_glm_realtime()
            else self.model
        )
        url = f"{self.base_url}?model={query_model}" if self._model_lower != "free-model" else self.base_url
        headers = {
            "Authorization": f"Bearer {self.api_key}"
        }
        # Give proxies and cross-region free routes enough time to complete the
        # close handshake without restoring websockets' 10s default. A peer
        # that never answers is still force-aborted after this bounded wait.
        self.ws = await websockets.connect(url, additional_headers=headers, close_timeout=2.0)
        self._on_connection_attached()
        # Do not reopen the arbiter until the replacement transport exists.
        # A failed reconnect must leave the prior shutdown state intact.
        self._response_arbiter.reset_connection_state()
        # Clear fatal flag so send_event/update_session work on this new
        # connection (flag may be leftover from a previous failed session
        # when the same OmniRealtimeClient instance is reused).
        self._fatal_error_occurred = False
        capabilities = self._realtime_protocol_capabilities
        logger.info(
            "Realtime protocol profile resolved "
            "(route=%s response_start_evidence=%s)",
            capabilities.route_key,
            capabilities.response_start_evidence.value,
        )

        # Start silence detection only when enabled.
        self._last_speech_time = time.time()
        self._silence_timeout_triggered = False
        if self._silence_check_task:
            self._silence_check_task.cancel()
        # Start the detector only with silence timeouts enabled.
        if self._enable_silence_timeout:
            self._silence_check_task = asyncio.create_task(self._check_silence_timeout())
        else:
            reason = "livestream模式" if self._livestream_mode else f"API类型: {self._api_type}"
            logger.info(f"静默超时检测已禁用（{reason}），不会自动关闭会话")

        # Set up default session configuration
        is_manual = self.turn_detection_mode == TurnDetectionMode.MANUAL
        # MANUAL mode: every per-provider session.update below sends
        # ``turn_detection: null``, so the provider will NOT emit
        # speech_started / speech_stopped events. _has_server_vad was
        # initialised in __init__ from provider/model heuristics
        # (defaults to True for Qwen/GLM/GPT/Step/lanlan.tech-free), but
        # those events won't arrive in MANUAL — so downstream branches in
        # stream_audio() and _check_silence_timeout() must take the
        # client-VAD path, same as Gemini / lanlan.app-free. Override the
        # flag here uniformly across all providers; the Gemini connect
        # path is unaffected because __init__ already set this to False
        # for ``_is_gemini`` clients.
        if is_manual:
            self._has_server_vad = False
        self._modalities = ["text", "audio"] if native_audio else ["text"]

        dialect = self._resolved_realtime_dialect()
        if dialect == "glm":
            # GLM: server_vad payload in SERVER_VAD; turn_detection=null in MANUAL.
            # Best-effort — provider may reject; if so we degrade to local-suppression-only.
            glm_session = {
                "model": self.model,
                "instructions": instructions,
                "modalities": self._modalities ,
                "voice": self.voice if self.voice else "tongtong",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm",
                "turn_detection": None if is_manual else {
                    "type": "server_vad",
                },
                "input_audio_noise_reduction": {
                    "type": "far_field",
                },
                "beta_fields": dict(GLM_REALTIME_BETA_FIELDS),
                "temperature": 1.0
            }
            # GLM Realtime: tools only honoured in audio mode per docs.
            # Use the flat (OpenAI-Realtime-style) schema GLM expects.
            if self.has_tools() and 'audio' in self._modalities:
                glm_session["tools"] = self._tools_for_openai_realtime()
            await self.update_session(glm_session)
        elif dialect == "qwen":
            qwen_session: Dict[str, Any] = {
                "instructions": instructions,
                "modalities": self._modalities ,
                "voice": self.voice if self.voice else "Momo",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": None if is_manual else {
                    # Qwen3 omni models (qwen3-omni/3.5/3.8) all accept
                    # semantic_vad in testing; qwen-omni-turbo-realtime does not acknowledge
                    # session.updated with it, so retain server_vad.
                    "type": "semantic_vad" if "qwen3" in self._model_lower else "server_vad",
                    "threshold": 0.55,
                    "prefix_padding_ms": 300,
                    "silence_duration_ms": 650
                },
                "repetition_penalty": 1.2,
                "temperature": 0.7,
                # "enable_search": True,
                # "search_options": {'enable_source': True}
            }
            # Qwen-Omni-Realtime supports nested-function tools since 2026, matching StepFun.
            # Crucial constraint: tools and enable_search are mutually exclusive;
            # force enable_search=False when custom tools are registered, avoiding
            # rejected session.update. See Aliyun client-events documentation's
            # tools-and-enable_search incompatibility section.
            if self.has_tools():
                qwen_session["tools"] = self._tools_for_qwen()
                qwen_session["enable_search"] = False
            await self.update_session(qwen_session)
        elif dialect == "gpt":
            gpt_session = {
                "type": "realtime",
                "model": self.model,
                "instructions": instructions,
                "output_modalities": ['audio'] if 'audio' in self._modalities else ['text'],
                "audio": {
                    "input": {
                        # OpenAI Realtime PCM input supports only 24kHz; declare it explicitly
                        # to match _resample_uplink's actual upsampled rate. Reuse
                        # _uplink_sample_rate, always 24000 in this branch, as the single source
                        # to prevent declaration/actual-rate drift.
                        "format": {"type": "audio/pcm", "rate": self._uplink_sample_rate},
                        "transcription": {"model": _OPENAI_INPUT_TRANSCRIPTION_MODEL},
                        "turn_detection": None if is_manual else {
                            "type": "semantic_vad",
                            "eagerness": "auto",
                            "create_response": True,
                            "interrupt_response": True
                        },
                    },
                    "output": {
                        "voice": normalize_openai_tts_voice(self.voice)[0],
                        "speed": 1.0
                    }
                }
            }
            if self.has_tools():
                gpt_session["tools"] = self._tools_for_openai_realtime()
                gpt_session["tool_choice"] = "auto"
            await self.update_session(gpt_session)
        elif dialect == "step":
            default_voice = get_stepfun_tts_default_voice('step')
            step_session = {
                "instructions": instructions,
                "modalities": ['text', 'audio'], # Step API supports this mode only.
                "voice": self.voice if self.voice else default_voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": None if is_manual else {
                    "type": "server_vad"
                },
            }
            step_tools: List[Dict[str, Any]] = []
            if self.has_tools():
                step_tools.extend(self._tools_for_step())
            step_session["tools"] = step_tools
            await self.update_session(step_session)
        elif dialect == "free":
            # NOTE: lanlan.tech (China free) backs onto StepFun and
            # supports the StepFun custom-function protocol — the
            # server-side tool stripping the user mentioned will be
            # lifted, after which our tools propagate naturally.
            # lanlan.app (international free) backs onto Vertex AI
            # Live. It forwards the StepFun-shape tools list below and
            # returns response.function_call_arguments.* events
            # (observed 2026-09-07: minecraft_task calls in
            # lanlan_app_gemini voice sessions; 2026-09-12: 29
            # recall_memory calls in voice mode).
            #
            # MANUAL mode: both proxies receive ``turn_detection: null``
            # via the StepFun-shape websocket session config. lanlan.tech
            # (StepFun proxy) honours it natively; lanlan.app (Vertex
            # Gemini proxy) translates the disabled-VAD intent on the
            # server side, since the proxy already maps StepFun-shape
            # client events to Vertex Live (see _has_server_vad gate
            # at __init__ — lanlan.app+free is already treated as
            # client-side VAD only).
            default_voice = get_stepfun_tts_default_voice('free')
            free_session = {
                "instructions": instructions,
                "modalities": ['text', 'audio'],
                "voice": self.voice if self.voice else default_voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": None if is_manual else {
                    "type": "server_vad"
                },
            }
            # Overseas free lanlan.app Gemini proxy sets language_code once
            # at session creation, symmetric with TTS servers. lanlan.tech StepFun omits it,
            # retaining automatic detection / voice_label semantics.
            if 'lanlan.app' in (self.base_url or ''):
                from utils.language_utils import get_tts_language_code
                free_session["language_code"] = get_tts_language_code()
            free_tools: List[Dict[str, Any]] = []
            if self.has_tools():
                free_tools.extend(self._tools_for_step())
            free_session["tools"] = free_tools
            await self.update_session(free_session)
        elif dialect == "grok":
            # xAI Grok Voice: flat OpenAI Realtime 1.0 schema.
            # Built-in voices from GET /v1/tts/voices: eve/ara/leo/rex/sal, default eve.
            # Tools use OpenAI-compatible functions through response.function_call_arguments.done.
            grok_session = {
                "instructions": instructions,
                "modalities": self._modalities,
                "voice": self.voice if self.voice else "eve",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "turn_detection": None if is_manual else {
                    "type": "server_vad"
                },
            }
            if self.has_tools():
                grok_session["tools"] = self._tools_for_openai_realtime()
                grok_session["tool_choice"] = "auto"
            await self.update_session(grok_session)
        else:
            raise ValueError(f"Invalid model: {self.model}")
        self.instructions = instructions



    async def send_event(
        self,
        event,
        *,
        raise_on_oversize: bool = False,
        expected_visual_mode: VisualDeliveryMode | str | None = None,
        callback_owned_visual: bool = False,
        send_guard: Callable[[], bool] | None = None,
        pre_send: Callable[[dict], None] | None = None,
    ) -> bool:
        if send_guard is not None and not send_guard():
            raise _RealtimeEventOwnerRetired(
                "realtime event owner is no longer current"
            )
        # Skip sending immediately after fatal errors.
        if self._fatal_error_occurred:
            return False

        # Non-JSON transports (e.g., Gemini Live SDK) do not send WebSocket-style events;
        # they use dedicated SDK methods such as send_client_content / send_realtime_input.
        if not self._realtime_transport().capabilities.uses_json_events:
            # Dedicated methods handle Gemini events; return directly here.
            # Gemini does not support events such as session.update / conversation.item.create.
            logger.debug("Dedicated transport skipped Realtime event %s", event.get("type", "unknown"))
            return False

        # Backpressure: check throttling.
        if self._is_throttled:
            if time.time() < self._throttle_until:
                # During throttling, drop audio frames to reduce server pressure.
                if event.get("type") == "input_audio_buffer.append":
                    return False  # Drop audio frames.
            else:
                # Throttle expired: resume normal sending.
                self._is_throttled = False
                logger.info("🔄 Backpressure throttle ended, resuming sends")

        # Validate websocket availability.
        if not self.ws:
            return False

        # Use setdefault so callers that explicitly stamp an event_id
        # (e.g. proactive inject paths matching server-side
        # ``error.event_id`` echoes for rejection callbacks) keep theirs.
        # Otherwise fall back to the legacy timestamp-based id.
        event.setdefault('event_id', "event_" + str(int(time.time() * 1000)))
        async with self._send_semaphore:  # Limit concurrent sends.
            try:
                if send_guard is not None and not send_guard():
                    raise _RealtimeEventOwnerRetired(
                        "realtime event owner is no longer current"
                    )
                if not self.ws:
                    return False
                if pre_send is not None:
                    # Last chance for in-place changes inside the critical section before serialization. Waiting
                    # on the semaphore yields, so earlier caller checks may change meanwhile;
                    # payload is created on the next line, making edits here effective
                    # without reserialization.
                    pre_send(event)
                payload = json.dumps(event)
                # Guard: Qwen/GLM/Step servers enforce 256KB max frame; for
                # oversized image payloads, try to re-compress the JPEG at
                # lower quality before dropping. PIL decode + JPEG re-encode
                # is CPU-heavy (50-150ms on a 4K screenshot), so off-load to
                # a thread to keep the event loop responsive.
                if len(payload) > OMNI_WS_FRAME_LIMIT_BYTES:
                    # An item shrink drops the oldest parts before it gives
                    # up; keep the part list to undo that if it fails.
                    _item = event.get("item")
                    parts_before_shrink = (
                        list(_item["content"])
                        if isinstance(_item, dict)
                        and isinstance(_item.get("content"), list)
                        else None
                    )
                    payload = await asyncio.to_thread(
                        self._try_shrink_image_payload, event, payload
                    )
                    if payload is None and pre_send is not None:
                        # The hook may now remove what did not fit (it runs
                        # after the worker-thread yield); give up only if the
                        # rest is still too large. Put back what the failed
                        # shrink removed first, so the hook decides on it.
                        if parts_before_shrink is not None:
                            _item["content"] = parts_before_shrink
                        pre_send(event)
                        rechecked = json.dumps(event)
                        if len(rechecked) <= OMNI_WS_FRAME_LIMIT_BYTES:
                            payload = rechecked
                            # The shrink already warned it dropped the item.
                            logger.info(
                                "oversized %s: shrink failed; sending after "
                                "the pre-send hook (%d bytes)",
                                event.get("type", ""),
                                len(rechecked),
                            )
                    if payload is None:
                        if raise_on_oversize:
                            raise RealtimeImagePayloadTooLargeError(
                                "image payload exceeds realtime WebSocket frame limit"
                            )
                        return False
                    if pre_send is not None:
                        # The recompression above yields to a worker thread,
                        # so the caller's conditions may have changed again
                        # (e.g. screen consent revoked). Re-run the hook; the
                        # item shrink edits ``event`` in place, so serializing
                        # it again keeps the smaller images. Only reserialize
                        # when the hook actually changed something.
                        shrunk_snapshot = json.dumps(event)
                        pre_send(event)
                        rechecked = json.dumps(event)
                        if rechecked != shrunk_snapshot:
                            payload = rechecked
                # Two distinct presend checks both run: send_guard verifies current connection
                # ownership; raw-vision fencing verifies the frame still fits current routing
                # mode. Semaphore waits and oversized-image recompression yield, allowing either
                # condition to change.
                #
                # expected_visual_mode is the mode at sending, never hardcoded
                # NATIVE: fences prevent post-admission mode-boundary crossings, not every
                # raw frame outside native mode. Description-mode proactive one-shot cue
                # images pass unchanged (stream_image cache_latest=False);
                # hardcoded NATIVE would wrongly block them too.
                if send_guard is not None and not send_guard():
                    raise _RealtimeEventOwnerRetired(
                        "realtime event owner is no longer current"
                    )
                if expected_visual_mode is not None:
                    expected_mode = VisualDeliveryMode(expected_visual_mode)
                    current_mode = getattr(
                        self,
                        "_visual_delivery_mode",
                        VisualDeliveryMode.NATIVE,
                    )
                    if current_mode != expected_mode or (
                        expected_mode == VisualDeliveryMode.NATIVE
                        and getattr(self, "_raw_visual_delivery_blocked", False)
                        and not callback_owned_visual
                    ):
                        return False
                transport = self.ws
                if not transport:
                    return False
                # Structured wire traces (NEKO_REALTIME_WIRE_TRACE, off by default) record after successful writing,
                # including types/IDs/counts only. Recorder errors never affect send results.
                # Read generation synchronously before awaiting send: replacing connections during waits increments
                # generation, and old-socket events must not be attributed to new connections.
                wire_trace = getattr(self, "_wire_trace", None)
                trace_generation = (
                    getattr(self, "_connection_generation", None)
                    if wire_trace is not None
                    else None
                )
                await transport.send(payload)
                if wire_trace is not None:
                    wire_trace.record_send(
                        event,
                        generation=trace_generation,
                        size=len(payload),
                    )
                return True
            except (_RealtimeEventOwnerRetired, _EventExpiredBeforeWrite):
                raise
            except Exception as e:
                if send_guard is not None and not send_guard():
                    logger.info(
                        "Ignoring send failure from a retired realtime connection"
                    )
                    return False
                error_msg = str(e)
                # ── Fatal WebSocket errors ────────────────────────────
                # 1009 (message too big) / 1006 (abnormal close) /
                # 1011 (internal error) / Response timeout
                # → mark fatal, fire error callback, schedule close,
                #   and *re-raise* so callers (connect, update_session)
                #   see the failure instead of assuming success.
                is_frame_error = '1009' in error_msg or '1006' in error_msg
                is_server_error = 'Response timeout' in error_msg or '1011' in error_msg
                if is_frame_error or is_server_error:
                    if not self._fatal_error_occurred:
                        self._fatal_error_occurred = True
                        self.ws = None
                        code = "WS_FRAME_ERROR" if is_frame_error else "RESPONSE_TIMEOUT"
                        logger.error("💥 WebSocket 致命错误 (%s)，停止发送: %s", code, error_msg)
                        if self.on_connection_error:
                            self._fire_task(self.on_connection_error(json.dumps({"code": code})))
                        self._fire_task(self.close())
                    raise
                if '1000' not in error_msg:
                    logger.warning(f"⚠️ 发送 {event.get('type', '未知')} 事件失败: {error_msg}")

                raise

    def _resolved_realtime_dialect(self) -> str:
        cached = getattr(self, "_realtime_dialect", None)
        if cached is not None:
            return cached
        return resolve_realtime_dialect(
            getattr(self, "_api_type", ""),
            getattr(self, "model", None) or getattr(self, "_model_lower", ""),
            base_url=getattr(self, "base_url", None),
            livestream_mode=bool(getattr(self, "_livestream_mode", False)),
        )

    def _is_glm_realtime(self) -> bool:
        """True when this socket speaks the GLM Realtime session dialect."""
        return self._resolved_realtime_dialect() == "glm"

    async def update_session(self, config: Dict[str, Any]) -> None:
        """Update session configuration."""
        # Mirror the chat-completion chokepoint: catch any unrendered
        # {placeholder} before the system instruction (nested at provider-
        # specific paths inside `config`) is shipped over the wire. See
        # utils/llm_prompt_leak_check.py for rationale.
        try:
            from utils import llm_prompt_leak_check
            llm_prompt_leak_check.check_dict_strings_for_leaks(
                config, context="OmniRealtimeClient.update_session"
            )
        except AssertionError:
            raise
        except Exception:
            pass
        # GLM session.update resets omitted fields: missing beta_fields changes
        # video_passive to audio and removes downstream; missing model downgrades Plus
        # to default glm-realtime. Respect explicit caller values.
        if self._is_glm_realtime():
            pinned: Dict[str, Any] = {}
            if "beta_fields" not in config:
                pinned["beta_fields"] = dict(GLM_REALTIME_BETA_FIELDS)
            requested_model = str(getattr(self, "model", "") or "").strip()
            if requested_model and "model" not in config:
                pinned["model"] = requested_model
            if pinned:
                config = {**config, **pinned}
        event = {
            "type": "session.update",
            "session": config
        }
        await self.send_event(event)

    def expect_session_update_ack(self, instructions: str) -> asyncio.Future:
        """Arm an exact waiter for a future ``session.updated`` snapshot."""

        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        self._session_update_ack_waiters.append((str(instructions), waiter))
        return waiter

    def discard_session_update_ack(self, waiter: asyncio.Future) -> None:
        """Remove a delivery-barrier waiter without affecting other updates."""

        self._session_update_ack_waiters = [
            (expected, pending)
            for expected, pending in self._session_update_ack_waiters
            if pending is not waiter
        ]
        if not waiter.done():
            waiter.cancel()

    def _notify_session_updated(self, event: Dict[str, Any]) -> None:
        """Settle waiters whose exact instructions snapshot was accepted."""

        session = event.get("session")
        if not isinstance(session, dict):
            return
        accepted_instructions = session.get("instructions")
        if accepted_instructions is None:
            return
        accepted_text = str(accepted_instructions)
        remaining = []
        for expected, waiter in self._session_update_ack_waiters:
            if waiter.done():
                continue
            if expected == accepted_text:
                waiter.set_result(None)
            else:
                remaining.append((expected, waiter))
        self._session_update_ack_waiters = remaining

    def _cancel_session_update_ack_waiters(self) -> None:
        waiters, self._session_update_ack_waiters = (
            self._session_update_ack_waiters,
            [],
        )
        for _expected, waiter in waiters:
            if not waiter.done():
                waiter.cancel()






















    async def _observed_text_callback(self, callback, *args):
        observation = getattr(self, "_realtime_conversation_observation", None)
        if observation and observation.get("closed"):
            if observation.get("allow_text_continuations") and observation.get("close_reason") == "completed":
                # Gemini already classified this as the same turn. Reuse its
                # transcript only during the callback; Core projects shown text.
                observation["_text_snapshot"] = self._gemini_current_transcript
            else:
                observation = None
        token = conversation_reply_observation.set(observation)
        try:
            return await callback(*args)
        finally:
            if observation is not None:
                observation.pop("_text_snapshot", None)
            conversation_reply_observation.reset(token)











    async def handle_interruption(
        self,
        *,
        connection_still_ours: Callable[[], bool] | None = None,
    ) -> None:
        """Handle user interruption of the current response."""
        if connection_still_ours is not None and not connection_still_ours():
            return
        if getattr(self, "_continuous_voice", False) is True:
            await self.cancel_response(send_guard=connection_still_ours)
            return
        if not self._is_responding:
            return

        logger.info("Handling interruption")

        # Mark as interrupted to suppress any remaining output until next response
        self._interrupted = True
        # This round was cancelled, but the provider still owes its terminal event (Gemini
        # interrupted/turn_complete). Record that debt as belonging to this round,
        # never allowing it to settle later-minted external turn tokens. Per-event capture would
        # grab and clear the new token, making sessions appear idle while external turns remain alive.
        # One-shot: consumed by the next terminal event, invalidated on genuine new-turn start
        # (_gemini_support.py turn-start block), or expired.
        self._gemini_cancelled_terminal_pending = True
        # Expiry is a second content-independent boundary. Turn-start invalidation runs only if
        # AI content precedes legitimate termination; bare turn_complete and no-further-content
        # cases bypass it. Without expiry stale debt waits until consuming an unrelated terminal event.
        self._gemini_cancelled_terminal_deadline = (
            time.monotonic() + GEMINI_CANCELLED_TERMINAL_TTL_SECONDS
        )
        # Start expiry only once interruption actually reaches the provider. Gemini lacks response.cancel,
        # so successor content delivers interruption; _gemini_send_user_turn refreshes the timestamp once.
        # Set it here initially so every return path below has a deadline rather than
        # failing open with None. Allow one refresh only, never extending life on every later send.
        self._gemini_cancelled_terminal_awaiting_delivery = True
        # Identity lets _gemini_send_user_turn determine whether its send delivered this debt.
        # It reads globals after await; without identity, an older send returning now
        # mistakes newly armed debt for its own, starting TTL early.
        self._gemini_cancelled_terminal_id = object()

        # 1. Cancel the current response
        # Presence, not truthiness — the third site in this file where a
        # numeric id of 0 would have read as "no response". Here the cost is
        # the worst of the three: the barge-in would mark the turn interrupted
        # and never send response.cancel, so generation keeps running and the
        # arbiter lane stays held until the provider finishes on its own.
        if self._current_response_id is not None:
            try:
                await self.cancel_response(send_guard=connection_still_ours)
            except ConnectionError:
                if (
                    connection_still_ours is not None
                    and not connection_still_ours()
                ):
                    return
                raise

        if connection_still_ours is not None and not connection_still_ours():
            return

        self._is_responding = False
        # Keep the cancelled response identity until its terminal event arrives.
        # Clearing it here makes the stale-event filter classify that
        # response.done as stale. The filter still forwards stale terminals to
        # the arbiter (the lane would reopen either way), but the rest of the
        # done handling is skipped for the turn: the done counters and usage
        # recording, the _interrupted reset, the transcript flush and the
        # on_response_done callback all silently miss one turn.
        self._current_item_id = None
        # Clear transcript buffers and reset flags to prevent post-interruption misalignment.
        self._output_transcript_buffer = ""
        self._is_first_transcript_chunk = True

    async def handle_messages(self) -> None:
        # Provider-specific event streams don't share Realtime's response lifecycle.
        transport = self._realtime_transport()
        if not transport.capabilities.uses_json_events:
            await transport.run_receive_loop(self)
            return

        try:
            message_ws = self.ws
            message_generation = self._connection_generation
            if not message_ws:
                logger.error("WebSocket connection is not established")
                return

            def receive_owner_is_current() -> bool:
                return bool(
                    message_generation == self._connection_generation
                    and message_ws is self.ws
                )

            async def retire_if_replaced() -> bool:
                if receive_owner_is_current():
                    return False
                if self._transport_detached_for_teardown(
                    message_generation,
                ):
                    logger.info(
                        "Raw receive event retired by the connection teardown"
                    )
                    return True
                # Delegate instead of aborting inline. Returning True exits
                # handle_messages, which SKIPS the `else:` tail -- and that
                # tail is the only consumer of _local_failure_recovery. An
                # arbiter fail-close landing while this loop sat in a host
                # callback would otherwise leave the latch armed: socket dead,
                # _fatal_error_occurred dropping every later send, and the
                # manager never told, so no toast and no rebuild. The fail-
                # close reasons ARE slow-host reasons, so that pairing is the
                # expected one, not a corner.
                #
                # The recovery already splits the two cases this needs: latch
                # present -> finish the teardown and report
                # CHARACTER_DISCONNECTED; latch absent -> exactly the silent
                # abort that used to be inlined here. It also logs each case,
                # where the line this replaces claimed a replacement had
                # attached even when none had.
                await self._recover_receive_loop_disconnect(
                    message_ws,
                    message_generation,
                    "retired raw receive event",
                    status_code="CHARACTER_DISCONNECTED",
                )
                return True

            # Structured wire trace, off by default: record before dispatch/filtering, including stale events.
            wire_trace = getattr(self, "_wire_trace", None)
            async for message in message_ws:
                if await retire_if_replaced():
                    return
                event = json.loads(message)
                if wire_trace is not None:
                    wire_trace.record_recv(event, generation=message_generation)
                event_type = event.get("type")

                # if event_type not in ["response.audio.delta", "response.audio_transcript.delta",  "response.output_audio.delta", "response.output_audio_transcript.delta"]:
                #     # print(f"Received event: {event}")
                #     print(f"Received event: {event_type}")
                # else:
                #     print(f"Event type: {event_type}")
                if event_type == "error":
                    error_msg = str(event.get('error', ''))
                    logger.error(f"API Error: {error_msg}")

                    # Route server rejections of a proactive inject's
                    # ``response.create`` / ``conversation.item.create`` back to
                    # the caller so it can re-enqueue the optimistically-pruned
                    # cb (see _route_inject_rejection). ``error`` events
                    # normally echo the offending client event_id at
                    # ``error.event_id``; some providers put it top-level or
                    # omit it entirely — the helper handles all three.
                    err_obj = event.get('error') if isinstance(event.get('error'), dict) else {}
                    err_event_id = err_obj.get('event_id') or event.get('event_id')
                    err_item_id = err_obj.get('item_id')
                    if not isinstance(err_item_id, str) or not err_item_id:
                        err_item_id = None
                    self._route_inject_rejection(err_event_id, error_msg)
                    self._response_arbiter.notify_error(
                        err_event_id,
                        error_msg,
                        item_id=err_item_id,
                        error_code=err_obj.get("code"),
                    )

                    # Fatal classification inspects semantic fields only, never echoed event_id (see
                    # _error_classification_text). Diagnostics, routing, and
                    # on_connection_error still use complete error_msg.
                    classify_text = _error_classification_text(event.get('error'))
                    classify_lower = classify_text.lower()

                    # Detect 503 overload and trigger backpressure.
                    if '503' in classify_text or 'overloaded' in classify_lower:
                        self._is_throttled = True
                        self._throttle_until = time.time() + self._throttle_duration
                        self._server_busy_count += 1
                        logger.warning(f"⚡ 503 detected (count={self._server_busy_count}), throttling for {self._throttle_duration}s")
                        # Throttle silently twice, notifying frontend from the third occurrence.
                        if self._server_busy_count >= 3 and self.on_status_message:
                            await self.on_status_message(json.dumps({"code": "SERVER_BUSY_THROTTLE"}))
                            if await retire_if_replaced():
                                return
                        continue

                    # Idle timeout: Qwen disconnects after ~25s inactivity.
                    if 'too long without operation' in classify_lower or 'idle' in classify_lower:
                        logger.warning("⏰ Idle timeout from API: %s", error_msg)
                        if self.on_connection_error:
                            await self.on_connection_error(json.dumps({"code": "API_IDLE_TIMEOUT", "details": {"msg": error_msg}}))
                            if await retire_if_replaced():
                                return
                        await self.close()
                        return

                    if ('欠费' in classify_text or 'standing' in classify_lower or 'time limit' in classify_lower or
                        'policy violation' in classify_lower or '1008' in classify_lower or
                        '429' in classify_lower or 'quota' in classify_lower or 'too many' in classify_lower):
                        if self.on_connection_error:
                            await self.on_connection_error(error_msg)
                            if await retire_if_replaced():
                                return
                        await self.close()
                        return
                    if (
                        extract_safety_violation_error_code(classify_text) is not None
                        or _is_safety_violation_signal(err_obj.get("code"), err_obj.get("type"))
                    ):
                        if self.on_status_message:
                            err_code_token = (
                                clean_safety_reason_token(err_obj.get("code"))
                                or clean_safety_reason_token(err_obj.get("type"))
                                or extract_safety_violation_error_code(classify_text)
                            )
                            details = {"model": getattr(self, "model", None)}
                            if err_code_token:
                                details["finish_reason"] = err_code_token
                            await self.on_status_message(json.dumps({
                                "code": "API_POLICY_VIOLATION",
                                "details": details,
                            }))
                            if await retire_if_replaced():
                                return
                    continue

                if event_type == "session.updated":
                    self._notify_session_updated(event)
                    handler = self.extra_event_handlers.get(event_type)
                    if handler is not None:
                        await handler(event)
                    continue

                if event_type in ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES:
                    content_started = self._response_arbiter.notify_response_content(
                        event
                    )
                    if content_started:
                        self._begin_response_lifecycle(
                            _response_id_text(event.get("response_id"))
                        )
                if self._cancelled_voice_successor_sid is not None:
                    self._observe_unannounced_voice_output(event)

                # A cancelled response can still emit buffered events after a
                # replacement response has become current.  Providers that
                # include response identity let us reject those late events
                # without changing the legacy behaviour of id-less proxies.
                if event_type != "response.created":
                    # Presence, not truthiness, on both reads — the same
                    # correction the arbiter's `_event_response_id` gets in this
                    # PR, and useless without it. A provider numbering from zero
                    # would have response `0`'s late deltas, tool events and
                    # terminal slip past this filter once a successor is
                    # current, and a late terminal would then run the ordinary
                    # host finalization against that successor.
                    event_response_id = _response_id_text(event.get("response_id"))
                    if event_response_id is None and event_type == "response.done":
                        response = event.get("response")
                        if isinstance(response, dict):
                            event_response_id = _response_id_text(response.get("id"))
                    known_terminal = False
                    if (
                        event_type == "response.done"
                        and event_response_id is not None
                        and not self._announces_responses
                    ):
                        known_terminal = event_response_id in self._recent_response_terminal_ids
                        if not known_terminal:
                            self._recent_response_terminal_ids.append(event_response_id)
                            del self._recent_response_terminal_ids[:-_RECENT_RESPONSE_TERMINAL_LIMIT]
                    tracked = self._current_response_id
                    tracked_text = None if tracked is None else str(tracked)
                    # An interrupted reply keeps its ID until response.done. Its
                    # buffered tool arguments must not acquire the new input's owner.
                    if (
                        self._interrupted and self._announces_responses
                        and event_response_id is not None and event_response_id == tracked_text
                        and event_type in {"response.function_call_arguments.delta", "response.function_call_arguments.done"}
                    ):
                        self._inflight_tool_args.pop(event.get("call_id") or "", None)
                        continue
                    # With a reused ID, a duplicate terminal can look identical
                    # to the successor's terminal. Let a matching ID finish.
                    if (
                        event_response_id is not None
                        and event_response_id != tracked_text
                        # ...unless this connection has never announced a
                        # response at all. A provider that omits
                        # response.created never writes _current_response_id,
                        # so its id-bearing terminal looks stale against a
                        # permanently-None tracked id and the whole turn
                        # finalization below is skipped: no transcript flush,
                        # no on_response_done, and — on exactly those routes,
                        # which have no server VAD — no speech-id rotation,
                        # which is what silences every turn after the first.
                        #
                        # For an unannounced recovered reply, reject known
                        # old terminals. The observed trace used the same ID
                        # for output and terminal, but the proxy can omit IDs
                        # and we have no equality contract for unknown IDs.
                        and (
                            self._announces_responses
                            or (self._recovered_voice_response and known_terminal)
                        )
                        # A mismatched function/terminal ID alone does not
                        # enter this branch: the observed Lanlan/livestream
                        # trace never announced response.created. Its original
                        # timeout was owner binding, not this stale filter.
                        # Do not exempt mismatched function-call IDs here,
                        # even on the Lanlan route. A first-time delayed call
                        # from a cancelled response can have an unseen call ID;
                        # capturing the CURRENT tool scope below would bless it
                        # as the successor's work. Neither deduplication nor a
                        # post-receive scope check proves its origin. Without
                        # independent correlation, quarantine ambiguous calls
                        # on announcing connections. Never-announcing proxies
                        # retain their existing path via the latch above.
                    ):
                        if event_type == "response.done":
                            # A terminal event must reach the arbiter even when
                            # a newer response has become current (crossed
                            # response.created events): the arbiter tracks every
                            # live server response id, and an undelivered
                            # terminal would hold the lane closed until its
                            # staleness timer. The arbiter attributes terminals
                            # by response id, so a mismatched id releases only
                            # that response and never completes the current
                            # owner. Content of the stale response stays
                            # filtered below.
                            self._response_arbiter.notify_response_terminal(event)
                            # The tokens were spent whoever the turn belonged
                            # to, and this is the ONLY path a fail-open
                            # released turn's terminal can take: the release
                            # clears _current_response_id on purpose, so its
                            # real terminal always lands here. Quarantining
                            # the host finalization must not also quarantine
                            # the accounting, or every recovered turn vanishes
                            # from usage stats even though the provider sent
                            # exact counts. Counted here and only here — the
                            # branch continues, so nothing double-counts.
                            self._response_done_total += 1
                            self._record_response_usage(event.get("response"))
                        logger.info(
                            "Dropping stale response event type=%s response_id=%s current_response_id=%s",
                            event_type,
                            event_response_id,
                            self._current_response_id,
                        )
                        continue
                # ── Tool calling events ────────────────────────────
                # Three providers, three flavours of the same idea:
                #   - OpenAI Realtime (gpt): the canonical event is the
                #     output_item.done with item.type=="function_call";
                #     response.done also carries it inside output[].
                #     Arguments are streamed as
                #     response.function_call_arguments.delta and finalized
                #     in response.function_call_arguments.done.
                #   - StepFun (step / lanlan.tech free): same pattern,
                #     function_call_arguments.delta + .done with call_id.
                #   - GLM (glm): only function_call_arguments.done is
                #     emitted (no delta), and there is no call_id field —
                #     we synthesize one from response_id+output_index.
                # All three return results via conversation.item.create
                # of type function_call_output + response.create, handled
                # by ``_send_tool_result_openai_realtime``.
                if event_type == "response.function_call_arguments.delta":
                    call_id = event.get("call_id") or ""
                    if call_id:
                        slot = self._inflight_tool_args.setdefault(call_id, {
                            "name": event.get("name") or "",
                            "arguments": "",
                        })
                        if event.get("name"):
                            slot["name"] = event["name"]
                        delta = event.get("delta") or ""
                        if delta:
                            slot["arguments"] += delta
                elif event_type == "response.function_call_arguments.done":
                    if self._idless_quarantine and not event.get("response_id"):
                        # A fail-open release abandoned a turn, and this event
                        # names no response — so it cannot be told apart from
                        # the successor's. Content that leaks is a wrong
                        # sentence; a tool call that leaks is a side effect
                        # executed on behalf of a turn nobody is having.
                        #
                        # Bounded, not blanket: the window closes at the next
                        # response.created (see below), which on the only
                        # providers that can reach here is guaranteed to carry
                        # an id — a release requires the abandoned response to
                        # have had one, and ids are written only from
                        # response.created. The successor's announcement
                        # therefore always precedes its own id-less events on
                        # this single ordered socket, so nothing of the
                        # successor's is ever suppressed.
                        logger.warning(
                            "quarantined an id-less tool call arriving after a "
                            "stuck-turn release (call_id=%s name=%s)",
                            event.get("call_id") or "?",
                            event.get("name") or "?",
                        )
                        self._inflight_tool_args.pop(event.get("call_id") or "", None)
                        continue
                    name = event.get("name") or ""
                    raw_args = event.get("arguments") or ""
                    call_id = event.get("call_id") or ""
                    if not call_id:
                        # GLM path: synthesize a stable call_id so we have
                        # something to thread through the registry.
                        rid = event.get("response_id") or ""
                        idx = event.get("output_index", 0)
                        call_id = f"glm_{rid}_{idx}" if rid else f"glm_call_{int(time.time()*1000)}"
                    # Prefer accumulated delta args if delta path was used.
                    accumulated = self._inflight_tool_args.pop(call_id, None)
                    if accumulated and accumulated.get("arguments"):
                        raw_args = accumulated["arguments"]
                        if not name:
                            name = accumulated.get("name") or name
                    if not name:
                        logger.warning(
                            "function_call_arguments.done with no name (call_id=%s) — skipping",
                            call_id,
                        )
                    else:
                        if self.on_tool_call is None:
                            logger.warning(
                                "function_call '%s' but no on_tool_call handler bound — replying with error",
                                name,
                            )
                        # Execute and reply asynchronously — don't block the
                        # message loop. handle_messages stays responsive to
                        # other events while the tool runs.
                        owner = self._capture_tool_task_owner(
                            message_ws,
                            connection_generation=message_generation,
                        )
                        self._start_raw_tool_call(
                            ToolCall(
                                name=name,
                                arguments=(
                                    {}
                                    if self.on_tool_call is None
                                    else parse_arguments_json(raw_args)
                                ),
                                call_id=call_id,
                                raw_arguments=raw_args,
                                # A locally synthesized ID cannot pair a late receipt.
                                provider_meta={"wire_call_id": event.get("call_id")},
                            ),
                            owner,
                            # Groups this call with the parallel siblings the
                            # SAME provider response issued, so they are
                            # answered as one batch with a single
                            # response.create. Absent on a provider that omits
                            # response identity -- there is then nothing that
                            # can prove two calls are siblings, and each is
                            # answered on its own as before.
                            response_id=_response_id_text(
                                event.get("response_id")
                            ),
                        )
                elif (
                    event_type
                    in self._realtime_protocol_capabilities.item_ack_event_types
                ):
                    # OpenAI GA acknowledges with ``conversation.item.added``,
                    # every other route with ``.created``; the route's profile
                    # names which (#3350).
                    self._response_arbiter.notify_item_created(event)
                elif event_type == "conversation.item.deleted":
                    self._response_arbiter.notify_item_deleted(event)
                elif event_type == "response.done":
                    # No further function call can name this response, so its
                    # tool batch may answer as soon as its own calls settle.
                    # Ahead of the finalize branches below on purpose: several
                    # of them `continue`, and a stale or non-finalizing
                    # terminal still proves the response is over.
                    response = event.get("response")
                    response_status = (
                        str(response.get("status") or "").strip().lower()
                        if isinstance(response, dict)
                        else ""
                    )
                    cancelled_before_first_item = False
                    if (
                        response_status in {"canceled", "cancelled"}
                        and event_response_id is not None
                        and _response_id_text(response.get("id")) in (None, event_response_id)
                    ):
                        cancelled_before_first_item = self._cancel_voice_query_reply(event_response_id)
                    self.close_raw_tool_batch(event_response_id)
                    terminal_event = event
                    if self._recovered_voice_response:
                        # Release the registration even if the terminal omits
                        # the ID or uses a different ID than the output did.
                        terminal_event = {
                            **event,
                            "response": {
                                **(response if isinstance(response, dict) else {}),
                                "id": self._current_response_id,
                            },
                        }
                    finalize_response = self._response_arbiter.notify_response_terminal(terminal_event)
                    self._response_done_total += 1
                    self._last_response_done_time = time.time()
                    # Parse realtime API token usage.
                    self._record_response_usage(event.get("response"))
                    # Item-driven dispatch reserves the lane before the socket
                    # write. Its cancelled, unwritten item cannot own this
                    # terminal. Finish the matching parent on the host only.
                    if finalize_response is False and not cancelled_before_first_item:
                        continue
                    pending_sid = self._cancelled_voice_successor_sid
                    if pending_sid is not None:
                        # A terminal cannot claim a reserved ID. If Core has
                        # moved on, discard the reservation and let the
                        # normal host-ownership check handle the terminal.
                        if self._read_host_turn_id() == pending_sid:
                            early = self._cancelled_voice_early_output
                            if early is not None and event_response_id in (None, early[0]):
                                self._cancelled_voice_early_output = None
                            continue
                        self._cancelled_voice_successor_sid = None
                        self._cancelled_voice_successor_has_input = False
                        self._cancelled_voice_early_output = None
                    was_suppressed = bool(
                        self._skip_until_next_response or self._interrupted
                    )
                    self._clear_turn_response_state()
                    transcript = self._take_response_transcript()
                    had_turn_output = bool(
                        self._audio_delta_count > 0
                        or transcript
                        or self._output_transcript_buffer
                        or getattr(self, "_turn_emitted_output", False)
                    )
                    safety_details = (
                        _extract_realtime_response_safety_details(response)
                        if not was_suppressed
                        else None
                    )
                    # On response completion, check repetition.
                    await self._record_response_repetition(transcript)
                    if await retire_if_replaced():
                        return
                    # Audio-without-text fallback: some providers, e.g. lanlan.app Gemini voice proxy, emit only
                    # response.audio_transcript.delta, never response.audio_transcript.done;
                    # output transcripts rely on streaming below with _print_input_transcript=True.
                    # In tool turns, the tool-call response.done sets
                    # _print_input_transcript=False below, routing the following real response into
                    # _output_transcript_buffer with no transcript.done to flush it.
                    # Clearing then loses subtitles despite speech. Flush before clearing whenever this round actually
                    # emitted audio (audio_delta_count>0) and buffered text remains. Streaming clears the buffer each time,
                    # making this a noop without duplicate delivery on normal turns.
                    try:
                        await self._flush_pending_output_transcript()
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "response.done transcript flush failed (%s); continuing",
                            type(exc).__name__,
                        )
                    if await retire_if_replaced():
                        return
                    if safety_details is not None and self.on_status_message:
                        policy_code = (
                            "API_POLICY_VIOLATION_PARTIAL"
                            if had_turn_output
                            else "API_POLICY_VIOLATION"
                        )
                        await self.on_status_message(json.dumps({
                            "code": policy_code,
                            "details": {
                                **safety_details,
                                "model": getattr(self, "model", None),
                            },
                        }))
                        if await retire_if_replaced():
                            return
                    self._close_realtime_conversation_observation(response_status)
                    self._reset_per_turn_output_state()
                    await self._notify_turn_finished(
                        connection_still_ours=receive_owner_is_current,
                        carry_host_turn_forward=response_status
                        in {"", "completed", "success", "succeeded"},
                        recover_cancelled_voice=response_status in {"canceled", "cancelled"},
                        cancelled_response_id=event_response_id,
                    )
                    if await retire_if_replaced():
                        return
                elif event_type == "response.created":
                    confirms_started_owner = (
                        self._response_arbiter.response_created_confirms_started_owner(
                            event
                        )
                    )
                    unique_voice = self._response_arbiter.identifies_voice_response(
                        event, server_vad=self._has_server_vad
                    )
                    expose_response = self._response_arbiter.notify_response_created(event)
                    self._response_created_total += 1
                    self._last_response_created_time = time.time()
                    if not expose_response and not confirms_started_owner:
                        continue
                    self._announces_responses = True
                    response = event.get("response")
                    response_id = _response_id_text(response.get("id") if isinstance(response, dict) else None)
                    # Content can start a continuation before its announcement.
                    # Confirm that owner without starting a second host lifecycle.
                    if expose_response:
                        self._begin_response_lifecycle(response_id)
                    self._confirm_voice_response(response_id, unique_voice=unique_voice)
                elif event_type == "response.output_item.added":
                    self._current_item_id = event.get("item", {}).get("id")
                elif event_type == "input_audio_buffer.committed":
                    self._input_audio_committed_total += 1
                    self._last_input_audio_committed_time = time.time()
                    logger.info("input_audio_buffer.committed observed (total=%d)", self._input_audio_committed_total)
                # Handle interruptions
                elif event_type == "input_audio_buffer.speech_started":
                    self.note_user_turn_started()
                    self._ensure_voice_handoff_audio_timeline()
                    self._voice_handoff_server_item_id = event.get("item_id")
                    started_item_id = _response_id_text(event.get("item_id"))
                    if (
                        self._cancelled_voice_successor_sid is not None
                        and started_item_id is not None
                        and started_item_id not in self._raw_speech_started_scoped_item_ids
                    ):
                        self._cancelled_voice_started_item_id = started_item_id
                    # Match the raw scoped-item ledger, which treats falsey IDs as absent.
                    if event.get("item_id") and started_item_id not in self._raw_speech_started_scoped_item_ids:
                        self._identified_voice_scope = self._tool_scope_generation
                        if not self._has_server_vad:
                            self._pending_voice_origin = (None, self._tool_scope_generation)
                    self._note_raw_speech_started_scope(event.get("item_id"))
                    self._speech_started_total += 1
                    logger.info("Speech detected")
                    if self._has_server_vad:
                        self._response_arbiter.notify_server_vad_started()
                    else:
                        self._response_arbiter.note_implicit_voice_start()
                    self._bind_input_route_identity_to_item(event.get("item_id"))
                    self._audio_in_buffer = True
                    # Reset silence timers.
                    self._last_speech_time = time.time()
                    # Priority 1: server VAD → sync to unified _client_vad_active
                    self._client_vad_active = True
                    self._client_vad_last_speech_time = self._last_speech_time
                    # B: server VAD also updates _user_recent_activity, keeping VAD sources symmetric.
                    self._user_recent_activity_time = self._last_speech_time
                    if self._is_responding:
                        logger.info("Handling interruption")
                        await self.handle_interruption(
                            connection_still_ours=receive_owner_is_current,
                        )
                        if await retire_if_replaced():
                            return
                elif event_type == "input_audio_buffer.speech_stopped":
                    self._speech_stopped_total += 1
                    logger.info("Speech ended")
                    handoff_boundary_is_current = (
                        self._note_voice_handoff_server_boundary(event)
                    )
                    # Only an ended utterance can causally create the automatic
                    # server-VAD response.  Marking this at speech_started can
                    # steal an explicit response.created whose create was
                    # already accepted but whose echo is still in flight.
                    self._response_arbiter.notify_server_vad_response_pending(
                        arm_timeout=False
                    )
                    if self._response_arbiter.server_vad_response_pending:
                        self._pending_voice_origin = None
                        if (
                            self._identified_voice_scope is not None
                            and event.get("item_id") == self._voice_handoff_server_item_id
                        ):
                            self._pending_voice_origin = (None, self._identified_voice_scope)
                    # The user's turn starts HERE on a server-VAD provider, not
                    # at response.created: on_new_message assigns the new
                    # speech id and fires USER_INPUT, and the provider's
                    # response.created only follows some time later. A release
                    # suspended in a host callback would otherwise resume in
                    # that gap, still believe the turn is its own, and finalize
                    # against the speech id this user turn just took.
                    self._turn_epoch += 1
                    try:
                        if self.on_new_message:
                            # Only a matching start/stop pair can reserve this ID
                            # for a transcript arriving after the first tool.
                            item_id = event.get("item_id")
                            pair = self._has_server_vad and item_id and (
                                self._identified_voice_scope == self._tool_scope_generation
                                and item_id == self._voice_handoff_server_item_id
                            )
                            with TranscriptRotation(self, item_id=item_id).bind() if pair else nullcontext():
                                await self.on_new_message()
                    finally:
                        # response.created cannot be observed while this receive
                        # loop is blocked in on_new_message. Start the missing-
                        # created backstop only after the loop can read again,
                        # so a slow callback cannot release a real VAD response.
                        if receive_owner_is_current():
                            self._response_arbiter.arm_server_vad_response_pending_timeout()
                    if await retire_if_replaced():
                        return
                    if handoff_boundary_is_current:
                        self._audio_in_buffer = False
                    # Update timestamp so grace period starts from speech end
                    _now = time.time()
                    self._client_vad_last_speech_time = _now
                    self._user_recent_activity_time = _now
                elif event_type == "conversation.item.input_audio_transcription.completed":
                    transcript_item_id = _response_id_text(event.get("item_id"))
                    already_scoped = self._raw_transcript_was_already_scoped(
                        event.get("item_id")
                    )
                    if not self._has_server_vad and not already_scoped:
                        # Compatibility proxies may omit both server-VAD
                        # boundary events. The completed transcript is then the
                        # first authoritative signal that a new user turn has
                        # begun, so stale tool work must retire here.
                        self.note_user_turn_started()
                    self._print_input_transcript = True
                    transcript = event.get("transcript", "")
                    transcript_accepted = True
                    if self.on_input_transcript or self.on_input_transcript_with_route:
                        # A known speech start has already advanced tool ownership.
                        # This includes an older, identified transcript arriving late.
                        # The id-less compatibility marker alone is not evidence.
                        if already_scoped and event.get("item_id"):
                            self._scoped_transcript_task = asyncio.current_task()
                        pending = TranscriptRotation.pending(self)
                        paired = pending and pending.item_id and pending.item_id == event.get("item_id")
                        try:
                            with pending.bind(admitting=True) if paired else nullcontext():
                                transcript_accepted = await self._deliver_input_transcript(
                                    transcript,
                                    item_id=event.get("item_id"),
                                )
                        finally:
                            self._scoped_transcript_task = None
                            if paired:
                                pending.release()
                        if await retire_if_replaced():
                            return
                    if (
                        self._cancelled_voice_successor_sid is not None
                        and transcript_accepted
                        # Scope dedupes the tool-generation advance. To use
                        # a scoped transcript here, require its matching
                        # speech_started after the cancelled response.done.
                        # Earlier starts may belong to the interrupted turn
                        # or its successor.
                        and (
                            not already_scoped
                            or (
                                transcript_item_id is not None
                                and transcript_item_id == self._cancelled_voice_started_item_id
                            )
                        )
                        and isinstance(transcript, str) and transcript.strip()
                    ):
                        self._cancelled_voice_successor_has_input = True
                        early = self._cancelled_voice_early_output
                        if early is not None:
                            pending_text = self._output_transcript_buffer[early[1]:]
                            if self._bind_unannounced_voice_response(early[0]) and pending_text:
                                self._current_response_transcript = pending_text
                                self._is_first_transcript_chunk = False
                                await self._emit_pending_output_transcript((pending_text, True))
                                if await retire_if_replaced():
                                    return
                elif event_type in ["response.audio_transcript.done", "response.output_audio_transcript.done"]:
                    self._print_input_transcript = False
                    # [ISSUE4b] Voice-without-text fix. Audio deltas and transcript
                    # deltas are gated by _skip_until_next_response/_interrupted at
                    # delta time. But this transcript.done re-checks those flags at
                    # *done* time — if a flag flipped True between audio playing and
                    # done (session-transition / proactive-inject race), the audio
                    # was already spoken yet the transcript got dropped, leaving frontend audio without subtitles.
                    # If audio already went out this response (_audio_delta_count>0),
                    # always forward the matching transcript regardless of a late
                    # flag flip; only suppress when nothing was spoken (interrupted
                    # before any audio).
                    _audio_already_spoken = self._audio_delta_count > 0
                    if (
                        self._output_transcript_buffer and self.on_output_transcript
                        and (
                            (not self._skip_until_next_response and not self._interrupted)
                            or _audio_already_spoken
                        )
                    ):
                        await self._observed_text_callback(self.on_output_transcript, self._output_transcript_buffer, self._is_first_transcript_chunk)
                        if await retire_if_replaced():
                            return
                        self._is_first_transcript_chunk = False
                    self._output_transcript_buffer = ""

                if not self._skip_until_next_response and not self._interrupted:
                    if event_type in ["response.text.delta", "response.output_text.delta"]:
                        if event.get("delta"):
                            self._turn_emitted_output = True
                        if self.on_text_delta:
                            if self._resolved_realtime_dialect() != "glm":
                                self._ai_recent_activity_time = time.time()
                                await self._observed_text_callback(self.on_text_delta, event["delta"], self._is_first_text_chunk)
                                if await retire_if_replaced():
                                    return
                                self._is_first_text_chunk = False
                    elif event_type in ["response.audio.delta", "response.output_audio.delta"]:
                        self._audio_delta_count += 1
                        self._audio_delta_total += 1
                        self._last_audio_delta_time = time.time()
                        if self._audio_delta_count == 1:
                            logger.info(f"🔊 首个 audio.delta 已收到 (type={event_type}, bytes={len(event.get('delta',''))})")
                        if self.on_audio_delta:
                            audio_bytes = base64.b64decode(event["delta"])
                            self._ai_recent_activity_time = time.time()
                            await self.on_audio_delta(audio_bytes)
                            if await retire_if_replaced():
                                return
                    elif event_type in ["response.audio.done", "response.output_audio.done"]:
                        # Authoritative audio-stream-closed signal (issue #1566). Frontend previously guessed
                        # completion from four currently empty audio queues; gaps between bursts caused
                        # early finalization, restarting mouth movement and orphaning tail audio.
                        #
                        # Timing: await the callback here, never _fire_task /
                        # create_task. This receiver is sequential; by this event, every
                        # audio.delta's await self.on_audio_delta(...) already
                        # returned, naturally placing completion after the final audio chunk.
                        # Fire-and-forget may overtake audio and prematurely finalize frontend,
                        # recreating the issue itself.
                        #
                        # Keep within _skip_until_next_response / _interrupted guards,
                        # sharing audio.delta admission. Interrupted rounds omit it and use separate cancellation;
                        # missed completion is acceptable fallback because frontend give-up timers exist.
                        if self.on_audio_done:
                            await self.on_audio_done()
                            if await retire_if_replaced():
                                return
                    elif event_type in ["response.audio_transcript.done", "response.output_audio_transcript.done"]:
                        if self.on_output_transcript and self._is_first_transcript_chunk:
                            transcript = event.get("transcript", "")
                            if transcript:
                                self._turn_emitted_output = True
                                await self._observed_text_callback(self.on_output_transcript, transcript, True)
                                if await retire_if_replaced():
                                    return
                                self._is_first_transcript_chunk = False
                    elif event_type in ["response.audio_transcript.delta", "response.output_audio_transcript.delta"]:
                        delta = event.get("delta", "")
                        if delta:
                            self._turn_emitted_output = True
                        if self.on_output_transcript:
                            # Accumulate response transcripts for repetition detection.
                            self._current_response_transcript += delta
                            if not self._print_input_transcript:
                                self._output_transcript_buffer += delta
                            else:
                                if self._output_transcript_buffer:
                                    # logger.info(f"{self._output_transcript_buffer} is_first_chunk: True")
                                    await self._observed_text_callback(self.on_output_transcript, self._output_transcript_buffer, self._is_first_transcript_chunk)
                                    if await retire_if_replaced():
                                        return
                                    self._is_first_transcript_chunk = False
                                    self._output_transcript_buffer = ""
                                await self._observed_text_callback(self.on_output_transcript, delta, self._is_first_transcript_chunk)
                                if await retire_if_replaced():
                                    return
                                self._is_first_transcript_chunk = False

                    elif event_type in self.extra_event_handlers:
                        await self.extra_event_handlers[event_type](event)
                        if await retire_if_replaced():
                            return
                else:
                    # Debug once per response when interruption/skip flags block text.delta.
                    if event_type in ["response.text.delta", "response.output_text.delta"]:
                        if self._suppressed_delta_logged_resp_id != self._current_response_id:
                            self._suppressed_delta_logged_resp_id = self._current_response_id
                            logger.warning(
                                "⚠️ text.delta suppressed: _skip=%s, _interrupted=%s, resp_id=%s",
                                self._skip_until_next_response, self._interrupted, self._current_response_id
                            )

        except websockets.exceptions.ConnectionClosedOK:
            recovered = await self._recover_receive_loop_disconnect(
                message_ws,
                message_generation,
                "realtime connection closed",
                status_code="CHARACTER_DISCONNECTED",
            )
            if recovered:
                logger.info("Realtime connection was closed by the peer")
        except websockets.exceptions.ConnectionClosedError as e:
            received_code = getattr(getattr(e, "rcvd", None), "code", None)
            received_reason = getattr(getattr(e, "rcvd", None), "reason", None)
            sent_code = getattr(getattr(e, "sent", None), "code", None)
            status_code, status_details = _classify_peer_close(
                received_code,
                received_reason,
            )
            recovered = await self._recover_receive_loop_disconnect(
                message_ws,
                message_generation,
                "realtime connection closed unexpectedly",
                status_code=status_code,
                status_details=status_details,
            )
            if recovered:
                logger.warning(
                    "Realtime connection closed unexpectedly "
                    "(received_code=%s sent_code=%s)",
                    received_code,
                    sent_code,
                )
        except asyncio.TimeoutError:
            await self._recover_receive_loop_disconnect(
                message_ws,
                message_generation,
                "realtime connection timeout",
                status_code="CONNECTION_TIMEOUT",
            )
        except Exception as e:
            if (
                not self._still_owns_connection(message_generation)
                or self.ws is not message_ws
            ):
                logger.info(
                    "Retired realtime receive loop failed after replacement; "
                    "ignoring its handler exception"
                )
                return
            await self._close_failed_transport(
                f"realtime message handling failed: {type(e).__name__}"
            )
            logger.error(f"Error in message handling: {str(e)}")
            raise
        else:
            await self._recover_receive_loop_disconnect(
                message_ws,
                message_generation,
                "realtime message stream ended",
                status_code="CHARACTER_DISCONNECTED",
            )
