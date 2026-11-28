"""Core-side microphone ingress and independent-ASR bridge.

This module owns Core session, MicLease, queue, hot-swap, and transcript
delivery concerns. Provider sessions and endpointing remain encapsulated by
``main_logic.asr_client.runtime.IndependentAsrRuntime``.
"""

from __future__ import annotations

from main_logic.voice_turn.transcript_admission import assess_transcript, TranscriptDisposition

import asyncio
import bisect
import json
import math
import os
import struct
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, ClassVar, Collection, Literal

from websockets import exceptions as web_exceptions

from main_logic.asr_client import (
    AsrConfigRead,
    VoiceIdentityActivationResult,
    get_asr_core_capabilities,
    read_asr_config,
)
from main_logic.asr_client.runtime import (
    ASR_CONNECT_TOTAL_BUDGET_SECONDS,
    AsrRuntimeCallbacks,
    AsrStartStatus,
    IndependentAsrRuntime,
    SpeakerShadowFactory,
)
from main_logic.asr_client.lifecycle import VoiceLifecycleState
from main_logic.voice_input import (
    BuiltinVoiceInputConsumer,
    VoiceInputConsumerCapabilities,
    VoiceInputDispatchResult,
    VoiceInputRegistry,
)
from main_logic.voice_input.consumers import (
    CoreChatTurnContext,
    CoreChatVoiceInputConsumer,
    GameVoiceInputConsumer,
)
from main_logic.voice_input.activation import (
    ActivationDecision,
    ActivationGeneration,
    ActivationState,
    AudioFrame,
    OutputCommit,
    OutputOrigin,
)
from main_logic.voice_input.preview import preview_isolation_registry
from .voice_readiness import VoiceReadinessControl
from main_logic.voice_input.wake_word.transcript import (
    _WakeNameCorrection,
    correct_wake_name_prefix,
)
from main_logic.voice_turn.contracts import (
    AsrFailureEvent,
    AsrLifecycleNotification,
    AsrStatusEvent,
    AsrSubmitStatus,
    PreserveUnsentPrefix,
    VoicePartialEvent,
    VoiceIngressToken,
    VoiceTranscriptEvent,
    VoiceTurnToken,
)
from main_logic.omni_realtime_client._response_arbiter import (
    ResponseAdmissionRejected,
)
from main_logic.voice_turn.activity_evidence import RnnoiseEvidence
from main_logic.voice_turn.audio_input import (
    ProcessedVoiceFrame,
    VoiceInputAudioPipeline,
)
from utils.conversation_settings_constants import (
    normalize_independent_asr_provider_preference_handshake,
)
from utils.game_route_state import get_active_game_route_generation_identity
from main_logic import core as _core_facade

from ._shared import logger
from .multimodal_turn import (
    _MAX_PRERECORD_VISUAL_VALIDATIONS,
    _MAX_LIVE_TURN_RECORDS,
    _ONSET_TRUST_WINDOW_S,
    MultimodalTurn,
    _CoreMultimodalTurnRecord,
    _IndependentVisualFrame,
    multimodal_turn_after_revocation,
    multimodal_turn_consent_unrevoked,
)
from main_logic.voice_input.activation.wiring import (
    VoiceSessionActivationFactory,
    VoiceSessionActivationRouteContext,
    VoiceSessionActivationRuntime,
)
from main_logic.voice_input.interception import (
    ActiveSessionInterceptionBridge,
    ActiveSessionInterceptionFactory,
    InterceptionDecision,
    InterceptionInstallation,
    InterceptionInstallationState,
    InterceptionResult,
    InterceptionOutputKind,
    InterceptionDeliveryReceipt,
    InterceptionDeliveryStage,
)
from main_logic.voice_turn.audio_delivery import (
    AudioDeliveryTag, AudioDeliverySpan, observe_delivery_spans, notify_delivery_observers,
)
from main_logic.voice_input.interception_output_state import InterceptionOutputState


@dataclass(eq=False, slots=True)
class _VoiceActivationHandoff:
    """One-use permission to move a live local authority to another transport."""

    source_session: object
    target_session: object
    generation: ActivationGeneration
    runtime: VoiceSessionActivationRuntime
    deadline: float
    context: tuple[object, ...]
    sequence: int
    irreversible: bool = False
    settled: bool = False
    consumed: bool = False
    watchdog: asyncio.Task | None = None


@dataclass(frozen=True, slots=True)
class _QueuedMicFrame:
    # Longest microphone PCM frame accepted at ingress. Bounded by DURATION,
    # not by a fixed sample count: the binary wire decoder derives its limit
    # per sample rate (_VOICE_BINARY_MAX_DURATION_MS in
    # main_routers/websocket_router.py), so a fixed count would reject at
    # 120 ms for 48 kHz but only at 360 ms for 16 kHz and the two ingress paths
    # would disagree (CodeRabbit). ClassVar, not a module constant: the
    # layering gate keeps this mixin module to imports and classes only.
    MAX_DURATION_MS: ClassVar[int] = 120

    message: dict
    pcm16: bytes
    duration_us: int
    source_rate_hz: int
    token: VoiceIngressToken
    received_at: float
    captured_at: float
    audio_stream_epoch: int = 0
    ingress_sequence: int = 0

    @classmethod
    def from_message(
        cls,
        message: dict,
        *,
        token: VoiceIngressToken,
        received_at: float | None = None,
        captured_at: float | None = None,
        audio_stream_epoch: int = 0,
        ingress_sequence: int = 0,
    ) -> "_QueuedMicFrame":
        samples = message.get("data")
        if not isinstance(samples, list):
            raise ValueError("MIC_PCM_SAMPLES_REQUIRED")
        declared_rate_hz = message.get("sample_rate_hz")
        if declared_rate_hz is None:
            source_rate_hz = 48_000 if len(samples) == 480 else 16_000
        elif declared_rate_hz in {16_000, 48_000}:
            source_rate_hz = int(declared_rate_hz)
        else:
            raise ValueError("MIC_SAMPLE_RATE_UNSUPPORTED")
        # Per-frame bound, matching the binary wire cap in websocket_router
        # (_VOICE_BINARY_MAX_DURATION_MS). The queue's own 2 s / 256-frame
        # limits are post-decode, so without this a single JSON stream_data
        # frame could carry an arbitrarily long sample list -- the frontend
        # never sends JSON audio, so any oversized one is malformed by
        # construction.
        if len(samples) * 1_000 > source_rate_hz * cls.MAX_DURATION_MS:
            raise ValueError("MIC_PCM_FRAME_TOO_LONG")
        try:
            pcm16 = struct.pack(f"<{len(samples)}h", *samples)
        except (struct.error, TypeError) as exc:
            raise ValueError("MIC_PCM_SAMPLES_INVALID") from exc
        duration_us = (len(samples) * 1_000_000 + source_rate_hz - 1) // source_rate_hz
        return cls(
            message=message,
            pcm16=pcm16,
            duration_us=duration_us,
            source_rate_hz=source_rate_hz,
            token=token,
            received_at=time.monotonic() if received_at is None else received_at,
            captured_at=time.time() if captured_at is None else captured_at,
            audio_stream_epoch=audio_stream_epoch,
            ingress_sequence=ingress_sequence,
        )


class _AudioDurationQueue:
    """Bound Core microphone ingress by duration and frame count."""

    def __init__(self, *, capacity_us: int, max_frames: int) -> None:
        if capacity_us <= 0 or max_frames <= 0:
            raise ValueError("audio queue limits must be positive")
        self.capacity_us = capacity_us
        self.maxsize = max_frames
        self._duration_us = 0
        self._queue: asyncio.Queue[_QueuedMicFrame] = asyncio.Queue(maxsize=max_frames)

    @property
    def duration_us(self) -> int:
        return self._duration_us

    def qsize(self) -> int:
        return self._queue.qsize()

    def empty(self) -> bool:
        return self._queue.empty()

    def put_nowait(self, frame: _QueuedMicFrame) -> None:
        if (
            self._queue.qsize() >= self.maxsize
            or self._duration_us + frame.duration_us > self.capacity_us
        ):
            raise asyncio.QueueFull
        self._queue.put_nowait(frame)
        self._duration_us += frame.duration_us

    async def get(self) -> _QueuedMicFrame:
        frame = await self._queue.get()
        self._duration_us -= frame.duration_us
        return frame

    def get_nowait(self) -> _QueuedMicFrame:
        frame = self._queue.get_nowait()
        self._duration_us -= frame.duration_us
        return frame

    def task_done(self) -> None:
        self._queue.task_done()

    async def join(self) -> None:
        await self._queue.join()


@dataclass(frozen=True, slots=True)
class _VoiceInputPipelineFailure:
    """One committed audio-preprocessing failure, as its notify phase sees it.

    Everything the notify/revoke phase fences on, captured at commit time so
    that phase can run without the pipeline transition lock. ``failure_token``
    is the identity: it is replaced only by a NEWER commit, unlike
    ``_voice_input_pipeline_failed``, which any pipeline replacement clears.
    """

    failure_token: object
    independent_route: bool
    provider: str
    session_epoch: int
    connection_id: str
    lease_generation: int
    transition_generation: int
    route_operation_generation: int
    session_ref: object
    audio_epoch: int


@dataclass(frozen=True, slots=True)
class _HotSwapAudioFrame:
    pcm16: bytes
    token: VoiceIngressToken
    received_at: float = 0.0
    captured_at: float = 0.0
    speech_probability: float | None = None
    rnnoise_available: bool = False
    rnnoise_evidence: RnnoiseEvidence | None = None
    audio_stream_epoch: int = 0
    ingress_sequence: int = 0


class _HotSwapAudioBuffer:
    """Bound hot-swap PCM without silently dropping the middle of a turn."""

    def __init__(self, *, capacity_ms: int = 8_000) -> None:
        if capacity_ms <= 0:
            raise ValueError("capacity_ms must be positive")
        self._capacity_bytes = 16_000 * 2 * capacity_ms // 1_000
        self._size_bytes = 0
        self._frames: list[_HotSwapAudioFrame] = []

    @property
    def duration_ms(self) -> int:
        return self._size_bytes * 1_000 // (16_000 * 2)

    def append(self, frame: _HotSwapAudioFrame) -> bool:
        if self._size_bytes + len(frame.pcm16) > self._capacity_bytes:
            self.clear()
            return False
        self._frames.append(frame)
        self._size_bytes += len(frame.pcm16)
        return True

    def drain(self) -> tuple[_HotSwapAudioFrame, ...]:
        frames = tuple(self._frames)
        self.clear()
        return frames

    def clear(self) -> None:
        self._frames.clear()
        self._size_bytes = 0

    def __bool__(self) -> bool:
        return bool(self._frames)

    def __len__(self) -> int:
        return len(self._frames)


class AsrRuntimeMixin:
    """Core manager facade for microphone input and independent ASR."""

    def _init_asr_runtime_state(self) -> None:
        self._voice_lease_generation = -1
        self._voice_lease_connection_id = ""
        # Socket holding the voice lease; see _set_voice_input_websocket.
        self._voice_input_websocket = None
        self._voice_lease_resync_suppressed = False
        self._voice_lease_synchronized = False
        self._voice_lease_control_seen = False
        self._voice_input_transition_generation = 0
        self._voice_lease_owner = "none"
        self._voice_lease_hard_muted = False
        self._voice_lease_focus_suppressed = False
        self._voice_lease_requires_abort = False
        self._voice_input_suppressed = True
        self._voice_input_suppression_reasons: set[str] = {"owner_none"}
        self._voice_input_external_suppressions: set[str] = set()
        self._voice_lease_resync_signal_state: (
            tuple[str, int, bool, str, int] | None
        ) = None
        self._voice_lease_resync_delivery_state: (
            tuple[object, set[str]] | None
        ) = None
        self._audio_stream_queue = _AudioDurationQueue(
            capacity_us=2_000_000,
            max_frames=256,
        )
        self._audio_stream_worker_task: asyncio.Task | None = None
        self._audio_stream_dropped_total = 0
        self._audio_stream_epoch = 0
        self._last_audio_stream_backlog_log_time = 0.0
        self._last_hot_swap_rebind_drop_log_time = 0.0
        self.hot_swap_audio_cache = _HotSwapAudioBuffer(capacity_ms=8_000)
        self.hot_swap_cache_lock = asyncio.Lock()
        self.is_flushing_hot_swap_cache = False
        self._hot_swap_ingress_sequence = 0
        self._hot_swap_pending_sequences: set[int] = set()
        self._voice_activation_pending_capture: dict[int, float] = {}
        self._hot_swap_sequence_progress = asyncio.Event()
        self._hot_swap_sequence_progress.set()
        self._omni_mic_audio_bytes = 0
        self._voice_regression_trace_frames = 0
        self._asr_route_mode = "blocked"
        self._visual_route_mode: Literal["native", "independent"] = "native"
        self._microphone_route_generation = 0
        self._asr_route_operation_generation = 0
        self._asr_notification_lock = asyncio.Lock()
        # Shared with the hot-swap lifecycle: a prepared final either finishes
        # against the still-open old session, or waits until close+promotion
        # has atomically exposed the replacement.
        self._core_voice_session_swap_lock = asyncio.Lock()
        self._core_voice_session_swap_barrier_timeout_s = 5.0
        # Bound cancellation waiting for old listeners. See lifecycle.py: wait until deadline, never until
        # cancellation completes, or listeners swallowing CancelledError also stall
        # swap lock。
        self._core_voice_listener_cancel_timeout_s = 2.0
        self._independent_visual_generation = 0
        self._independent_visual_frame_ttl_s = 5.0
        self._latest_independent_visual_frame: _IndependentVisualFrame | None = None
        self._core_multimodal_turns: dict[str, _CoreMultimodalTurnRecord] = {}
        self._prerecord_visual_validations: dict[asyncio.Task, float] = {}
        # Frames already validated before record creation. The single-slot _latest_independent_visual_frame
        # keeps only the newest, so it cannot recover opening/middle frames in this window. Task stacks cannot
        # either, because completed tasks are removed immediately.
        self._prerecord_visual_frames: list[_IndependentVisualFrame] = []
        self._voice_input_pipeline_transition_lock = asyncio.Lock()
        self._independent_asr_provider: str | None = None
        self._independent_asr_route_key: str | None = None
        self._independent_asr_handshake_override: bool | None = None
        self._speaker_shadow_factory: SpeakerShadowFactory | None = None
        self._active_session_interception_bridge: ActiveSessionInterceptionBridge | None = None
        self._active_session_interception_required = False
        self._active_session_interception_revision = 0
        self._active_session_interception_policy_revision = 0
        self._active_session_interception_installation: InterceptionInstallation | None = None
        self._active_session_interception_retiring_bridge: ActiveSessionInterceptionBridge | None = None
        self._active_session_interception_retirement: asyncio.Task | None = None
        self._interception_output_state = InterceptionOutputState()
        self._interception_failure_generation = None
        self._normal_capture_end_owner = None
        self._last_microphone_dsp_context = None
        self._voice_session_activation_factory: VoiceSessionActivationFactory | None = None
        # ``factory is None`` is intentionally not the policy bit.  It can mean
        # either that the user disabled Owner activation or that protection was
        # requested but its profile/runtime authority is temporarily
        # unavailable.  Only the former may use the ordinary microphone route.
        self._voice_session_activation_required = False
        self._voice_session_activation_policy_revision = 0
        self._voice_session_activation_authority_generation = ""
        self._voice_session_activation_runtime: (
            VoiceSessionActivationRuntime | None
        ) = None
        self._voice_session_activation_lock = asyncio.Lock()
        self._voice_session_activation_profile_revision = 0
        self._voice_session_activation_permission_revision = 0
        self._voice_session_activation_sequence = 0
        self._voice_session_activation_sample_cursor = 0
        self._voice_session_activation_degraded = False
        self._voice_session_activation_status: (
            tuple[ActivationGeneration, ActivationState, str] | None
        ) = None
        self._voice_session_activation_status_revision = 0
        self._voice_activation_bound_session: object | None = None
        self._voice_activation_session_anchor: int | None = None
        self._voice_activation_handoff: _VoiceActivationHandoff | None = None
        self._voice_activation_delivery_revision = 0
        self._wake_name_correction: _WakeNameCorrection | None = None
        self._voice_activation_native_output_identity: (
            tuple[ActivationGeneration, object, int | None] | None
        ) = None
        self._voice_activation_native_retirement: (
            tuple[object, int | None, asyncio.Task[Any]] | None
        ) = None
        self._native_activation_idle_reconnect_identity: (
            tuple[ActivationGeneration, int | None] | None
        ) = None
        self._native_activation_reconnect_timeout_s = 10.0
        self._voice_input_resource_optimization_handshake_override: bool | None = None
        self._voice_input_resource_optimization_session_value: bool | None = None
        self._independent_asr_provider_preference_handshake_override: (
            str | None
        ) = None
        self._independent_asr_provider_preference_session_value: str | None = None
        self._voice_input_noise_reduction_enabled = True
        self._voice_input_audio_pipeline = VoiceInputAudioPipeline(
            nr_enabled=self._voice_input_noise_reduction_enabled,
        )
        self._core_asr_cleanup_tasks: set[asyncio.Task[Any]] = set()
        self._voice_input_pipeline_failed = False
        # Identity of the committed pipeline failure that owns the blocked
        # route, if any. See _VoiceInputPipelineFailure.
        self._voice_input_pipeline_failure_token: object | None = None
        self._blocked_text_mode_microphone_signal_state: tuple[
            int,
            str,
            int,
            int,
            object,
        ] | None = None
        self._blocked_text_mode_microphone_delivery_state: (
            tuple[object, set[str]] | None
        ) = None
        # Identity of the independent-ASR turn that owns the frontend's
        # singleton preview bubble, plus its last rendered text. Both are
        # stamped/refreshed from the ordered partial stream so a late final
        # can tell "my own bubble" from "the next turn already took it over".
        self._core_asr_preview_turn_id = ""
        self._core_asr_preview_text = ""
        self._core_asr_preview_turn_token: VoiceTurnToken | None = None
        self._init_voice_input_registry()
        callbacks = AsrRuntimeCallbacks(
            display_name=lambda: str(getattr(self, "lanlan_name", "core")),
            on_prepare_turn=self._prepare_voice_input_turn,
            on_partial=self._dispatch_voice_input_partial,
            on_final=self._dispatch_voice_input_final,
            on_turn_abandoned=self._handle_core_asr_turn_abandoned,
            on_failure=self._handle_core_asr_failure,
            on_status=self._send_core_asr_status,
            on_lifecycle=self._send_core_asr_lifecycle,
            capture_ingress_token=self._capture_ingress_token,
        )
        self._asr_runtime = IndependentAsrRuntime(callbacks)
        preview_isolation_registry.register(self)

    def _init_voice_input_registry(self) -> None:
        """Install the manager-lifetime built-ins exactly once."""

        if hasattr(self, "_voice_input_registry"):
            return
        registry = VoiceInputRegistry()
        core_chat = CoreChatVoiceInputConsumer(
            session_ref=lambda: getattr(self, "session", None),
            game_route_identity=lambda: get_active_game_route_generation_identity(
                str(getattr(self, "lanlan_name", "core"))
            ),
            on_prepare=lambda token, context: self._prepare_core_voice_turn(
                token,
                session_ref=context.session_ref,
                abandon_on_failure=False,
            ),
            on_partial_event=self._send_core_asr_preview,
            on_final_event=lambda event, context: self._dispatch_core_asr_transcript(
                event,
                session_ref=context.session_ref,
                source_game_route_identity=context.source_game_route_identity,
            ),
            on_cancelled_event=self._cancel_core_chat_voice_turn,
        )
        game = GameVoiceInputConsumer(
            lanlan_name=lambda: str(getattr(self, "lanlan_name", "core")),
        )
        core_registration = registry.register_builtin(
            BuiltinVoiceInputConsumer.CORE_CHAT,
            core_chat,
            capabilities=VoiceInputConsumerCapabilities(
                accepts_partial=True,
                accepts_final=True,
            ),
        )
        game_registration = registry.register_builtin(
            BuiltinVoiceInputConsumer.GAME,
            game,
            capabilities=VoiceInputConsumerCapabilities(
                accepts_partial=False,
                accepts_final=True,
            ),
        )
        registry.activate(core_registration.handle)
        self._voice_input_registry = registry
        self._core_chat_voice_input_registration = core_registration
        self._game_voice_input_registration = game_registration

    def _ensure_asr_runtime_state(self) -> None:
        if not hasattr(self, "_asr_runtime"):
            self._init_asr_runtime_state()
        self._init_voice_input_registry()
        if not hasattr(self, "_asr_route_operation_generation"):
            self._asr_route_operation_generation = 0
        if not hasattr(self, "_visual_route_mode"):
            self._visual_route_mode = (
                "independent"
                if getattr(self, "_asr_route_mode", "blocked") == "independent"
                else "native"
            )
        if not hasattr(self, "_asr_notification_lock"):
            self._asr_notification_lock = asyncio.Lock()
        if not hasattr(self, "_core_voice_session_swap_lock"):
            self._core_voice_session_swap_lock = asyncio.Lock()
        if not hasattr(self, "_core_voice_session_swap_barrier_timeout_s"):
            self._core_voice_session_swap_barrier_timeout_s = 5.0
        if not hasattr(self, "_core_voice_listener_cancel_timeout_s"):
            self._core_voice_listener_cancel_timeout_s = 2.0
        if not hasattr(self, "_independent_visual_generation"):
            self._independent_visual_generation = 0
        if not hasattr(self, "_independent_visual_frame_ttl_s"):
            self._independent_visual_frame_ttl_s = 5.0
        if not hasattr(self, "_latest_independent_visual_frame"):
            self._latest_independent_visual_frame = None
        if not hasattr(self, "_core_multimodal_turns"):
            self._core_multimodal_turns = {}
        if not hasattr(self, "_prerecord_visual_validations"):
            self._prerecord_visual_validations = {}
        if not hasattr(self, "_prerecord_visual_frames"):
            self._prerecord_visual_frames = []
        if not hasattr(self, "_voice_input_pipeline_transition_lock"):
            self._voice_input_pipeline_transition_lock = asyncio.Lock()
        if not hasattr(self, "_voice_input_pipeline_failure_token"):
            self._voice_input_pipeline_failure_token = None
        if not hasattr(self, "_voice_input_transition_generation"):
            self._voice_input_transition_generation = 0
        if not hasattr(self, "_voice_lease_resync_signal_state"):
            self._voice_lease_resync_signal_state = None
        if not hasattr(self, "_voice_lease_resync_delivery_state"):
            self._voice_lease_resync_delivery_state = None
        if not hasattr(self, "_voice_input_noise_reduction_enabled"):
            self._voice_input_noise_reduction_enabled = True
        if not hasattr(self, "_core_asr_cleanup_tasks"):
            self._core_asr_cleanup_tasks = set()
        if not hasattr(self, "_last_hot_swap_rebind_drop_log_time"):
            self._last_hot_swap_rebind_drop_log_time = 0.0
        if not hasattr(self, "_independent_asr_handshake_override"):
            self._independent_asr_handshake_override = None
        if not hasattr(self, "_speaker_shadow_factory"):
            self._speaker_shadow_factory = None
        if not hasattr(self, "_active_session_interception_bridge"):
            self._active_session_interception_bridge = None
        if not hasattr(self, "_active_session_interception_required"):
            self._active_session_interception_required = False
        if not hasattr(self, "_active_session_interception_revision"):
            self._active_session_interception_revision = 0
        if not hasattr(self, "_active_session_interception_policy_revision"):
            self._active_session_interception_policy_revision = 0
        if not hasattr(self, "_active_session_interception_installation"):
            self._active_session_interception_installation = None
        if not hasattr(self, "_active_session_interception_retirement"):
            self._active_session_interception_retirement = None
        if not hasattr(self, "_active_session_interception_retiring_bridge"):
            self._active_session_interception_retiring_bridge = None
        if not hasattr(self, "_interception_output_state"):
            self._interception_output_state = InterceptionOutputState()
        if not hasattr(self, "_interception_failure_generation"):
            self._interception_failure_generation = None
        if not hasattr(self, "_interception_degraded_generation"):
            self._interception_degraded_generation = None
        if not hasattr(self, "_normal_capture_end_owner"):
            self._normal_capture_end_owner = None
        if not hasattr(self, "_last_microphone_dsp_context"):
            self._last_microphone_dsp_context = None
        if not hasattr(self, "_voice_session_activation_required"):
            self._voice_session_activation_required = False
        if not hasattr(self, "_voice_session_activation_policy_revision"):
            self._voice_session_activation_policy_revision = 0
        if not hasattr(self, "_voice_input_external_suppressions"):
            self._voice_input_external_suppressions = set()
        if not hasattr(
            self,
            "_voice_input_resource_optimization_handshake_override",
        ):
            self._voice_input_resource_optimization_handshake_override = None
        if not hasattr(
            self,
            "_voice_input_resource_optimization_session_value",
        ):
            self._voice_input_resource_optimization_session_value = None
        if not hasattr(
            self,
            "_independent_asr_provider_preference_handshake_override",
        ):
            self._independent_asr_provider_preference_handshake_override = None
        if not hasattr(
            self,
            "_independent_asr_provider_preference_session_value",
        ):
            self._independent_asr_provider_preference_session_value = None
        if not hasattr(self, "_core_asr_preview_turn_id"):
            self._core_asr_preview_turn_id = ""
        if not hasattr(self, "_core_asr_preview_text"):
            self._core_asr_preview_text = ""
        if not hasattr(self, "_core_asr_preview_turn_token"):
            self._core_asr_preview_turn_token = None
        if not hasattr(self, "_blocked_text_mode_microphone_signal_state"):
            self._blocked_text_mode_microphone_signal_state = None
        if not hasattr(self, "_blocked_text_mode_microphone_delivery_state"):
            self._blocked_text_mode_microphone_delivery_state = None
        if not hasattr(self, "_voice_input_websocket"):
            self._voice_input_websocket = None
        if not hasattr(self, "_voice_lease_resync_suppressed"):
            self._voice_lease_resync_suppressed = False

    def _discard_independent_live_frames(self) -> None:
        """Forget staged live frames (no request_id) after a screen share stopped.

        Screenshots the user attached (request_id set) stay for their turn;
        frames already owned by a turn record stay with that turn.
        """
        latest = getattr(self, "_latest_independent_visual_frame", None)
        if latest is not None and latest.request_id is None:
            self._latest_independent_visual_frame = None
        self._prerecord_visual_frames = [
            frame
            for frame in getattr(self, "_prerecord_visual_frames", None) or []
            if frame.request_id is not None
        ]

    def _stage_independent_visual_frame(
        self,
        image_b64: str,
        *,
        source: str,
        request_id: str | None,
        captured_at: float,
        consent_epoch: int | None = None,
    ) -> bool:
        """Stage one validated live frame without sending it to any model.

        ``consent_epoch`` is the screen-consent revocation epoch at the
        frame's arrival (before validation); None: the current one.
        """

        self._ensure_asr_runtime_state()
        if (
            self._asr_route_mode != "independent"
            or not image_b64
            or not isinstance(captured_at, (int, float))
        ):
            return False

        ingress = self._capture_ingress_token()
        previous = self._latest_independent_visual_frame
        stable_captured_at = float(captured_at)
        # Screen/camera validators run independently, fire-and-forget; earlier-captured frames can
        # stage later. Distinguish two decisions:
        # - Latest-frame cache must truly remain latest; out-of-order older arrivals cannot replace it.
        # - Older frames can still be valid members of this turn's speech interval and must enter sampling,
        #   or later neighboring frames displace what the user indicated when starting speech.
        supersedes_latest_cache = not (
            previous is not None
            and previous.session_epoch == ingress.session_epoch
            and previous.route_generation == self._voice_input_transition_generation
            and stable_captured_at <= previous.captured_at
        )

        self._independent_visual_generation += 1
        frame = _IndependentVisualFrame(
            image_b64=image_b64,
            session_epoch=ingress.session_epoch,
            route_generation=self._voice_input_transition_generation,
            generation=self._independent_visual_generation,
            captured_at=stable_captured_at,
            source=str(source or "unknown"),
            request_id=(str(request_id) if request_id is not None else None),
            consent_epoch=(
                consent_epoch
                if isinstance(consent_epoch, int)
                else getattr(self, "_screen_consent_revocation_epoch", 0)
            ),
        )
        if supersedes_latest_cache:
            self._latest_independent_visual_frame = frame
        # Periodic screenshot tasks continue arriving after semantic endpoint (DRAINING) until provider-final
        # dispatch. Those images no longer belong to this speech interval. Use the turn's own endpoint
        # cutoff, not current lifecycle state: concurrent validation may finish after endpoint for frames
        # captured while speaking, and state-only checks wrongly reject them.
        self._mark_independent_asr_endpoint_if_sealed()
        observed = False
        for record in tuple(self._core_multimodal_turns.values()):
            # Skip invalidated records retained only to preserve text from final dispatch; visual ownership
            # already passed to the successor. Feeding them lets records that will never use images
            # consume new frames, starving the current turn and leaving prerecord staging unarmed.
            if record.invalidated.is_set():
                continue
            if record.accepts(frame):
                record.observe(frame)
                observed = True
        # Check whether the current record exists, not whether any record exists: previous finals remain
        # preserved during dispatch, so dictionaries no longer become empty.
        if not observed and self._active_multimodal_turn_record() is None:
            # No record exists between voice confirmation and _begin_core_multimodal_turn. This frame already
            # completed validation, so neither task stacks nor the latest-only cache can recover it;
            # without retention, opening/middle frames in this window disappear permanently.
            self._retain_prerecord_visual_frame(frame)
        return supersedes_latest_cache or observed

    def _current_turn_onset_for_prerecord(self) -> float | None:
        """This turn's speech onset, when it is recent enough to be trusted.

        Same trust window the record uses, so the buffer and the record agree
        on where the turn began. Returns None when no usable onset exists --
        then every retained frame stays a candidate, which is the old behaviour.
        """
        runtime = getattr(self, "_asr_runtime", None)
        # Prefer _asr_pending_turn_onset_at during overlap: successor speech begins while the previous
        # round drains, initially storing its boundary in pending state. Previous provider-final activates
        # it and copies onset into _asr_turn_onset_at. Reading only the latter sees previous-round
        # onset throughout overlap, counting post-closure/pre-successor frames as current, filling
        # bounded buffers and displacing genuine successor opening/middle frames.
        onset = getattr(runtime, "_asr_pending_turn_onset_at", None)
        if not isinstance(onset, (int, float)):
            onset = getattr(runtime, "_asr_turn_onset_at", None)
        if not isinstance(onset, (int, float)):
            return None
        age = time.monotonic() - float(onset)
        if not 0.0 <= age <= _ONSET_TRUST_WINDOW_S:
            return None
        return float(onset)

    def _retain_prerecord_visual_frame(
        self,
        frame: _IndependentVisualFrame,
    ) -> None:
        """Keep one already-validated frame until the onset-owned record exists."""

        frames = self._prerecord_visual_frames
        # Filter pre-speech frames using this round's onset before bounded thinning.
        #
        # Shared-screen/camera idle frames fill this eight-frame buffer before speech begins.
        # Thinning deliberately preserves distant endpoints, making idle frames occupy slots; newly captured
        # confirmation-to-registration frames are thinned together with idle history, then record creation
        # onset filtering removes every prespeech frame, leaving only the newest one and losing
        # opening/middle views. Prespeech frames do not belong to this turn and must not consume its slots.
        onset = self._current_turn_onset_for_prerecord()
        if onset is not None:
            stale = [item for item in frames if item.captured_at < onset]
            if stale:
                frames[:] = [item for item in frames if item.captured_at >= onset]
        # Order by capture time rather than arrival, which concurrent validation separates (the same
        # previous middle_candidates bug). Otherwise adjacent-span thinning treats nonchronological ends
        # as endpoints and may delete the actual earliest/latest frames.
        bisect.insort(
            frames,
            frame,
            key=lambda item: (item.captured_at, item.generation),
        )
        # Bound size without dropping the head, which captures speech onset and the user's referent;
        # removing it erases the prerecord window's beginning. Instead drop the most redundant
        # interior point with the smallest neighboring span, preserving endpoints, using the same
        # middle_candidates criterion so survivors still roughly cover the whole interval.
        while len(frames) > _MAX_PRERECORD_VISUAL_VALIDATIONS:
            victim = min(
                range(1, len(frames) - 1),
                key=lambda index: (
                    frames[index + 1].captured_at - frames[index - 1].captured_at,
                    index,
                ),
            )
            del frames[victim]

    def _mark_independent_asr_endpoint_if_sealed(self) -> None:
        """Stamp the endpoint cutoff on the active turn once ASR seals it.

        Prefers the runtime's recorded seal instant (``_asr_turn_endpointed_at``)
        over the moment Core happens to look. Sampling the lifecycle state can
        only ever place the cutoff at an observation point, which drifts later
        than the real endpoint and lets a frame captured in that gap pass as if
        it belonged to the utterance. The recorded instant has no such drift.

        Falls back to the observation time for a runtime that exposes the
        lifecycle but not the timestamp, and leaves the cutoff unset when
        neither is available (previous admit-everything behaviour).
        """

        runtime = getattr(self, "_asr_runtime", None)
        endpointed_at = getattr(runtime, "_asr_turn_endpointed_at", None)
        # PROVIDER_FINAL clears live fields, so they describe only the in-flight round;
        # started_at suffices as a lower bound. Retained copies survive rounds and need stricter checks below.
        live_endpoint = isinstance(endpointed_at, (int, float))
        # Distinguish three sources, not merely live/nonlive:
        #   live: in-flight fields cleared by PROVIDER_FINAL.
        #   retained: cross-round copies, possibly belonging to the previous round.
        #   observed: monotonic sampled now during DRAINING if both are absent, necessarily belonging
        #             to this round, so cross-round restrictions do not apply.
        retained_endpoint = False
        if not live_endpoint:
            # PROVIDER_FINAL clears the live field, while Core freezes this turn only after transcript
            # dispatch, necessarily reading None then. Read a second copy preserved through final;
            # the started_at comparison below excludes previous-round residue.
            endpointed_at = getattr(
                runtime,
                "_asr_last_turn_endpointed_at",
                None,
            )
            retained_endpoint = isinstance(endpointed_at, (int, float))
            retained_key = getattr(
                runtime,
                "_asr_last_turn_endpointed_key",
                None,
            )
        if not isinstance(endpointed_at, (int, float)):
            lifecycle = getattr(runtime, "_asr_lifecycle", None)
            state = getattr(getattr(lifecycle, "snapshot", None), "state", None)
            if state is not VoiceLifecycleState.DRAINING:
                return
            endpointed_at = time.monotonic()
        sealed_at = float(endpointed_at)
        for record in self._core_multimodal_turns.values():
            # Invalidated records remain only to preserve final-dispatch text and never provide images again;
            # assigning successor closure to them is meaningless and obscures state.
            if record.invalidated.is_set() or record.endpoint_at is not None:
                continue
            # Do not use started_at: overlapping successor speech starts before previous closure,
            # with onset recorded while the previous turn remains ACTIVE. Comparing started_at binds
            # previous closure as this cutoff, rejecting all later frames and making the whole round text-only.
            #
            # Cross-round retained copies must be later than record registration, since previous closure
            # necessarily predates this record. Live fields describe only the current round; retain
            # started_at there to bind extremely short utterances closed before registration.
            if retained_endpoint and isinstance(retained_key, str):
                # Retained copies survive rounds: first establish which turn owns them.
                #
                # Timestamps cannot decide: Windows monotonic granularity is ~15ms; this file's
                # _begin_core_multimodal_turn already switched to generation IDs for the same reason.
                # Previous closure and this round's own closure may both equal current registration
                # time, making either equality assumption wrong:
                # - Assign equality to previous round (strict >): current closure on the registration tick
                #   loses its cutoff, leaving endpoint_at None and including post-speech
                #   captures in this transcript.
                # - Assign equality to current round (>=): previous closure overwrites successor cutoff,
                #   and every later frame fails accepts(); once its opening frame expires,
                #   a longer utterance becomes entirely text-only.
                # Ownership removes guessing: runtime records the turn key when sealing,
                # matching record.turn_id; compare actual turn identity here.
                floor_ok = retained_key == record.turn_id
            elif retained_endpoint:
                # Compatibility for old runtimes/test doubles missing identity: fall back to timestamps
                # and assign equality to the previous round. Losing this turn's cutoff merely removes one filter;
                # misbinding previous closure makes the whole successor text-only, a larger cost.
                floor_ok = sealed_at > record.registered_at
            elif live_endpoint:
                # Live fields describe only the in-flight round, using started_at as lower bound; >= lets
                # extremely short utterances bind even when sealing precedes registration.
                floor_ok = sealed_at >= record.started_at
            else:
                # Observed now: necessarily current-round time, so retain the original criterion.
                floor_ok = sealed_at >= record.registered_at
            if floor_ok:
                record.endpoint_at = sealed_at

    def _track_independent_visual_validation_task(
        self,
        task: asyncio.Task,
        *,
        captured_at: object,
    ) -> bool:
        """Bind one router-owned validation task to the active ASR turn."""

        self._ensure_asr_runtime_state()
        if (
            self._asr_route_mode != "independent"
            or not isinstance(task, asyncio.Task)
            or not isinstance(captured_at, (int, float))
        ):
            return False
        stable_captured_at = float(captured_at)
        record = self._active_multimodal_turn_record()
        if record is None:
            # No record between voice confirmation and _begin_core_multimodal_turn. Dropping this
            # task makes short utterances freeze text-only at final, invalidating records before frame
            # validation completes. Stage first and attach after record creation.
            self._stash_prerecord_visual_validation_task(task, stable_captured_at)
            return False
        if record.invalidated.is_set():
            return False
        ingress = self._capture_ingress_token()
        if (
            record.session_epoch != ingress.session_epoch
            or record.route_generation != self._voice_input_transition_generation
            or stable_captured_at < record.started_at
        ):
            return False
        self._bind_visual_validation_task(record, task, stable_captured_at)
        return True

    @staticmethod
    def _bind_visual_validation_task(
        record: _CoreMultimodalTurnRecord,
        task: asyncio.Task,
        captured_at: float,
    ) -> None:
        record.pending_visual_validations[task] = captured_at

        def discard(completed: asyncio.Task) -> None:
            record.pending_visual_validations.pop(completed, None)

        task.add_done_callback(discard)

    def _active_multimodal_turn_record(self):
        """Return the newest record that has not been superseded.

        Once older records are retained (so an in-flight final keeps its
        transcript), "whichever record comes first" no longer means "the
        current turn" — the retained ones are still there, just invalidated.
        """

        active = [
            record
            for record in self._core_multimodal_turns.values()
            if not record.invalidated.is_set()
            # Sealed records with endpoint_at are also inactive: accepts() excludes later captures,
            # but invalidation waits for provider-final before successor preparation. Treating them active
            # during this gap leaves successor frames rejected by them and excluded from prerecord
            # buffering because an active record exists, permanently losing
            # successor opening/middle frames except the latest-cache image.
            and record.endpoint_at is None
        ]
        if not active:
            return None
        return max(active, key=lambda record: record.registered_at)

    def _stash_prerecord_visual_validation_task(
        self,
        task: asyncio.Task,
        captured_at: float,
    ) -> None:
        """Hold one validation task until the onset-owned record exists."""

        pending = self._prerecord_visual_validations
        pending[task] = captured_at
        # Bound tasks, normally limited to the brief confirmation-to-record window, to prevent
        # unlimited growth if record creation never happens.
        #
        # Evict like _prerecord_visual_frames: never discard the earliest task.
        # Router registers by capture order; earliest is speech onset. Losing it makes short speech
        # finalization unable to wait before record invalidation, omitting the frame showing what the user
        # initially referenced. Drop the most redundant interior point by neighboring span, retaining endpoints.
        while len(pending) > _MAX_PRERECORD_VISUAL_VALIDATIONS:
            ordered = sorted(pending.items(), key=lambda item: item[1])
            victim = min(
                range(1, len(ordered) - 1),
                key=lambda index: (
                    ordered[index + 1][1] - ordered[index - 1][1],
                    index,
                ),
            )
            pending.pop(ordered[victim][0], None)

        def discard(completed: asyncio.Task) -> None:
            self._prerecord_visual_validations.pop(completed, None)

        task.add_done_callback(discard)

    def _attach_prerecord_visual_validation_tasks(
        self,
        record: _CoreMultimodalTurnRecord,
    ) -> None:
        """Move eligible pre-record validation tasks onto the new record."""

        stashed = self._prerecord_visual_validations
        self._prerecord_visual_validations = {}
        for task, captured_at in stashed.items():
            if task.done() or captured_at < record.started_at:
                continue
            self._bind_visual_validation_task(record, task, captured_at)

    async def _await_independent_visual_validation_tasks(
        self,
        turn_id: str,
    ) -> None:
        """Bound final-freeze on validations captured during this ASR turn."""

        self._ensure_asr_runtime_state()
        record = self._core_multimodal_turns.get(turn_id)
        if record is None or record.invalidated.is_set():
            return
        freeze_at = time.monotonic()
        if (
            record.route_generation != self._voice_input_transition_generation
            or record.session_epoch != self._capture_ingress_token().session_epoch
        ):
            return
        eligible = [
            task
            for task, captured_at in record.pending_visual_validations.items()
            if (
                not task.done()
                and record.started_at <= captured_at <= freeze_at
                and freeze_at - captured_at
                <= self._independent_visual_frame_ttl_s
            )
        ]
        if not eligible:
            return
        remaining_ttl = max(
            self._independent_visual_frame_ttl_s
            - (freeze_at - record.pending_visual_validations[task])
            for task in eligible
        )
        # Image validation is local/threaded work. Give an already-captured
        # frame a short chance to join its transcript without holding the
        # serial ASR final dispatcher behind a slow or wedged worker.
        timeout = min(0.5, remaining_ttl)
        if timeout <= 0:
            return

        all_validations = asyncio.gather(
            *(asyncio.shield(task) for task in eligible),
            return_exceptions=True,
        )
        invalidated = asyncio.create_task(record.invalidated.wait())
        try:
            await asyncio.wait(
                {all_validations, invalidated},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            if not all_validations.done():
                all_validations.cancel()
            if not invalidated.done():
                invalidated.cancel()
            await asyncio.gather(
                all_validations,
                invalidated,
                return_exceptions=True,
            )

    def _begin_core_multimodal_turn(
        self,
        turn_id: str,
        token: VoiceTurnToken,
    ) -> None:
        """Register raw-image ownership at the independent-ASR turn boundary."""

        self._ensure_asr_runtime_state()
        # The independent-ASR registry admits one Core chat utterance at a
        # time. A newer prepare invalidates any older frame/text ownership
        # synchronously, before candidate creation or provider awaits.
        for previous in self._core_multimodal_turns.values():
            previous.invalidated.set()
        # Never clear(): an already accepted previous final may still run in the dispatcher, e.g.
        # awaiting bounded visual-validation joins. Removing its record makes identity rechecks conclude
        # state changed and return without persistence or submission, erasing the entire previous user turn
        # during overlap. invalidated already prevents image use; preserve the speech.
        # _abandon_core_voice_turn removes each record by turn_id in its own dispatch finally.
        # Eviction always depends on dispatch completion, never registration age, even at capacity:
        # evicting a final still held by handle_input_transcript loses an entire user utterance.
        # The memory cap applies only before dispatch begins, to prepared turns without finals,
        # as defensive bounds.
        while len(self._core_multimodal_turns) >= _MAX_LIVE_TURN_RECORDS:
            idle = [
                key
                for key, record in self._core_multimodal_turns.items()
                if not record.dispatch_started
            ]
            if not idle:
                # All records are dispatching: temporarily exceed the cap rather than lose data. Truly unlimited growth
                # means a stuck dispatcher, another bug that must not be hidden here by discarding user speech
                # conceal it.
                logger.warning(
                    "[%s] %d independent ASR turn records are all mid-dispatch; "
                    "keeping them past the cap rather than dropping a final",
                    self.lanlan_name,
                    len(self._core_multimodal_turns),
                )
                break
            del self._core_multimodal_turns[
                min(
                    idle,
                    key=lambda key: self._core_multimodal_turns[key].registered_at,
                )
            ]
        # Ownership begins at voice confirmation, not this code's execution: _send_asr_lifecycle_state()
        # awaits delivery between them, and frames arriving then show speech onset,
        # including the user's initial referent. Runtime records _asr_turn_audio_started_at
        # on each SPEECH_CONFIRMED; use it only when sufficiently recent within TTL,
        # preventing stale values extending windows into previous turns.
        registered_at = time.monotonic()
        started_at = registered_at
        runtime = getattr(self, "_asr_runtime", None)
        # Read _asr_turn_onset_at, not _asr_turn_audio_started_at: both SPEECH_CONFIRMED
        # paths set the latter only after _send_asr_lifecycle_state() completes,
        # incorrectly excluding captures during delivery if used as the start.
        onset = getattr(runtime, "_asr_turn_onset_at", None)
        if not isinstance(onset, (int, float)):
            onset = getattr(runtime, "_asr_turn_audio_started_at", None)
        # This checks whether onset belongs to this round, not frame freshness; freezing in
        # _snapshot_core_multimodal_turn separately fails closed for freshness. Reusing the frame's
        # five-second TTL wrongly rejects valid delayed registration: overlapping speech waits behind
        # provider finals up to 40 seconds, and ASR reconnects can delay registration beyond five seconds.
        # Wrong rejection resets started_at to registration and clears prerecord buffering, excluding every
        # frame since actual onset and making a round text-only despite continuous screen/camera input.
        #
        # Instead bound by maximum time a turn can wait for record creation: the largest provider-final
        # registry timeout, 40s, with double headroom. Still reject future onsets and preserve
        # the generation-baseline guarantee against reusing previous-turn frames.
        onset_known = (
            isinstance(onset, (int, float))
            and 0.0 <= registered_at - float(onset)
            <= _ONSET_TRUST_WINDOW_S
        )
        if onset_known:
            started_at = float(onset)
        record = _CoreMultimodalTurnRecord(
            turn_id=turn_id,
            session_epoch=token.ingress.session_epoch,
            route_generation=self._voice_input_transition_generation,
            start_image_generation=self._independent_visual_generation,
            started_at=started_at,
            registered_at=registered_at,
        )
        self._core_multimodal_turns[turn_id] = record
        self._attach_prerecord_visual_validation_tasks(record)
        # Merge the cached frame if captured in this window, allowing it past the generation baseline
        # too; otherwise accepts() rejects it by generation, and older frames are already
        # unrecoverable from the latest-only cache.
        #
        # Do this only with trusted onset. Otherwise timestamps cannot distinguish previous-turn residue
        # from this turn's opening frame: Windows monotonic granularity is ~15ms, so registration
        # and recent capture may be equal. Fall back to the hard generation baseline,
        # guaranteeing previous-turn frames are never reused.
        retained = self._prerecord_visual_frames
        self._prerecord_visual_frames = []
        latest = self._latest_independent_visual_frame
        candidates = list(retained)
        if latest is not None and all(
            item.generation != latest.generation for item in candidates
        ):
            candidates.append(latest)
        if onset_known:
            eligible = [
                item
                for item in candidates
                if item.session_epoch == record.session_epoch
                and item.route_generation == record.route_generation
                and item.captured_at >= record.started_at
            ]
            eligible.sort(key=lambda item: (item.captured_at, item.generation))
            for item in eligible:
                record.start_image_generation = min(
                    record.start_image_generation,
                    item.generation - 1,
                )
                record.observe(item)

    def _snapshot_core_multimodal_turn(
        self,
        turn_id: str,
        transcript: str,
    ) -> MultimodalTurn | None:
        """Freeze the frame owned by ``turn_id``; stale frames are fail-closed."""

        self._ensure_asr_runtime_state()
        record = self._core_multimodal_turns.get(turn_id)
        if record is None:
            return None
        if record.invalidated.is_set():
            # Keep records only to preserve final text; successor preparation already owns visuals,
            # so these frames belong to the new round. None selects normal text-only submission,
            # not a failure path.
            return None
        # Capture endpoint again before freezing: staging runs only on frame arrival, so closure between
        # the last frame and final must be collected here or cutoff is missed.
        self._mark_independent_asr_endpoint_if_sealed()
        snapshot_at = time.monotonic()
        if record.last_frame is None:
            latest = self._latest_independent_visual_frame
            if (
                latest is not None
                # Use record.accepts rather than duplicating conditions: fallback also obeys endpoint
                # cutoffs, preventing post-endpoint cached frames leaking into this round.
                and record.accepts(latest)
                and snapshot_at - latest.captured_at
                <= self._independent_visual_frame_ttl_s
            ):
                record.adopt_single_frame(latest)
        newest = record.last_frame
        if (
            newest is None
            or record.route_generation != self._voice_input_transition_generation
            or newest.session_epoch != record.session_epoch
            or newest.route_generation != record.route_generation
            or newest.captured_at < record.started_at
            # Only the latest frame must meet TTL, proving the visual stream is still alive. Opening/middle
            # frames naturally exceed TTL during long utterances; belonging to this turn's
            # interval establishes validity, so freshness must not reject them.
            or snapshot_at - newest.captured_at
            > self._independent_visual_frame_ttl_s
        ):
            return None
        consent_epoch = getattr(self, "_screen_consent_revocation_epoch", 0)
        frames = tuple(
            frame
            for frame in record.sampled_frames()
            if record.accepts(frame)
            # A live frame staged before a screen-consent revocation stays
            # out; a screenshot the user attached (request_id) may go.
            and (
                frame.request_id is not None
                or frame.consent_epoch is None
                or frame.consent_epoch == consent_epoch
            )
        )
        if not frames:
            return None
        # Turn-level provenance follows the newest frame that is kept.
        labelled = newest if newest in frames else frames[-1]
        return MultimodalTurn(
            turn_id=turn_id,
            session_epoch=record.session_epoch,
            route_generation=record.route_generation,
            start_image_generation=record.start_image_generation,
            image_generation=newest.generation,
            captured_at=newest.captured_at,
            images=tuple(frame.image_b64 for frame in frames),
            transcript=transcript,
            source=labelled.source,
            request_id=labelled.request_id,
            image_request_ids=tuple(frame.request_id for frame in frames),
            consent_epoch=consent_epoch,
        )
    def _schedule_core_asr_cleanup(
        self,
        awaitable: Awaitable[Any],
        *,
        name: str,
    ) -> asyncio.Task[Any]:
        tasks = getattr(self, "_core_asr_cleanup_tasks", None)
        if tasks is None:
            tasks = set()
            self._core_asr_cleanup_tasks = tasks
        task = asyncio.create_task(awaitable, name=name)
        tasks.add(task)
        task.add_done_callback(
            lambda completed: AsrRuntimeMixin._core_asr_cleanup_done(
                self,
                completed,
            )
        )
        return task

    def _core_asr_cleanup_done(self, task: asyncio.Task[Any]) -> None:
        self._core_asr_cleanup_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "[%s] Core ASR cleanup task %s failed error_type=%s",
                self.lanlan_name,
                task.get_name(),
                type(error).__name__,
            )

    def _replace_voice_input_audio_pipeline(
        self,
        *,
        nr_enabled: bool,
    ) -> asyncio.Task[Any]:
        stale_pipeline = self._voice_input_audio_pipeline
        self._voice_input_audio_pipeline = VoiceInputAudioPipeline(
            nr_enabled=nr_enabled,
        )
        self._voice_input_pipeline_failed = False

        async def close_stale_pipeline() -> None:
            try:
                await stale_pipeline.close()
            except Exception:
                logger.warning(
                    "[%s] voice input audio pipeline close failed",
                    self.lanlan_name,
                )

        return AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            close_stale_pipeline(),
            name="core-voice-input-pipeline-close",
        )

    def _begin_asr_route_operation(self) -> int:
        self._asr_route_operation_generation += 1
        return self._asr_route_operation_generation

    def _asr_route_operation_matches(self, operation_generation: int) -> bool:
        return operation_generation == self._asr_route_operation_generation

    def _set_microphone_route(
        self,
        mode: Literal["native", "independent", "blocked"],
    ) -> None:
        if mode not in {"native", "independent", "blocked"}:
            raise ValueError("MICROPHONE_ROUTE_INVALID")
        if mode != getattr(self, "_asr_route_mode", "blocked"):
            self._invalidate_active_session_interception_now("route_changed", recoverable=True)
        leaving_blocked = self._asr_route_mode == "blocked" and mode != "blocked"
        if mode != self._asr_route_mode:
            self._microphone_route_generation += 1
        if mode != "blocked":
            # A live route means no committed pipeline failure owns it any
            # more, so release the ingress fail-closed latch here -- the one
            # place that decides the route is usable again. Leaving it to the
            # pipeline replacement instead is what let an unrelated toggle
            # reopen ingress mid-failure.
            self._voice_input_pipeline_failure_token = None
            # Re-arm the one-shot text-mode notice for the next episode, and
            # the lease-resync signal now that a live route exists again.
            self._blocked_text_mode_microphone_signal_state = None
            self._blocked_text_mode_microphone_delivery_state = None
            if leaving_blocked:
                self._voice_lease_resync_signal_state = None
            self._voice_lease_resync_delivery_state = None
            self._voice_lease_resync_suppressed = False
        self._asr_route_mode = mode

        if mode != "blocked":
            self._visual_route_mode = mode
        visual_route_mode = self._visual_route_mode
        self._sync_realtime_visual_delivery_mode(visual_route_mode)
        if mode == "blocked" and visual_route_mode != "independent":
            # A blocked route is unresolved, not permission to fall back to raw
            # provider vision. Native mode clears the session fence, so re-arm
            # it after restoring the remembered policy on a replacement session.
            self._block_realtime_raw_visual_delivery()

    def _invalidate_active_session_interception_now(self, reason: str, *, recoverable: bool = False) -> None:
        """Fence ACTIVE PCM synchronously before async runtime retirement."""
        self._begin_active_session_interception_retirement(reason, recoverable=recoverable)

    def _begin_active_session_interception_retirement(
        self, reason: str, *, required: bool = False, recoverable: bool = False,
    ) -> int:
        self._ensure_asr_runtime_state()
        bridge = self._active_session_interception_bridge
        installation = self._active_session_interception_installation
        # Retain the receipt after temporary invalidation: a later authority
        # revoke must still cancel a queued recovery while no bridge exists.
        self._active_session_interception_bridge = None
        self._active_session_interception_revision += 1
        if required or bridge is not None:
            self._active_session_interception_required = True
        if bridge is not None:
            # Keep the object, not just its close task: a completed failed task
            # does not prove physical retirement and must be retryable.
            self._active_session_interception_retiring_bridge = bridge
            self._active_session_interception_retirement = AsrRuntimeMixin._schedule_core_asr_cleanup(
                self, bridge.close(reason), name="active-session-interception-retire",
            )
        if installation is not None:
            # Notify only after synchronously fencing PCM and owning cleanup.
            installation.invalidate(recoverable=recoverable)
        return self._active_session_interception_revision

    async def _wait_active_session_interception_retirement(self) -> bool:
        bridge = self._active_session_interception_retiring_bridge
        if bridge is None:
            return True
        task = self._active_session_interception_retirement
        if task is None or (task.done() and (
            task.cancelled() or task.exception() is not None
        )):
            task = AsrRuntimeMixin._schedule_core_asr_cleanup(
                self, bridge.close("retirement_retry"), name="active-session-interception-retire",
            )
            self._active_session_interception_retirement = task
        done, _ = await asyncio.wait({task}, timeout=1.0)
        if not done or task.cancelled() or task.exception() is not None:
            return False
        if (self._active_session_interception_retiring_bridge is bridge
                and self._active_session_interception_retirement is task):
            self._active_session_interception_retiring_bridge = None
            self._active_session_interception_retirement = None
        return True

    def _block_realtime_raw_visual_delivery(self) -> None:
        session = getattr(self, "session", None)
        block_raw_visual_delivery = getattr(
            session,
            "block_raw_visual_delivery",
            None,
        )
        if not callable(block_raw_visual_delivery):
            return
        try:
            block_raw_visual_delivery()
        except Exception as exc:
            logger.warning(
                "[%s] raw visual delivery fence failed: %s",
                self.lanlan_name,
                exc,
            )

    def _sync_realtime_visual_delivery_mode(
        self,
        route_mode: Literal["native", "independent", "blocked"],
    ) -> None:
        """Apply the ASR strategy to the session's provider-neutral visual policy."""

        # Keep microphone ownership and visual delivery as separate contracts.
        # Independent ASR never authorizes raw frames to ride the Realtime
        # provider connection. Native audio keeps the session's established
        # capability routing (raw native vision or its legacy fallback).
        session = getattr(self, "session", None)
        set_visual_delivery_mode = getattr(
            session,
            "set_visual_delivery_mode",
            None,
        )
        if not callable(set_visual_delivery_mode):
            return
        if route_mode == "independent":
            # Independent ASR owns raw frames in Core until transcript final.
            # Arming the provider fence is sufficient; selecting the legacy
            # external-description mode would reintroduce image annotation in
            # an ordinary user conversation.
            self._block_realtime_raw_visual_delivery()
            return
        if route_mode != "native":
            return
        try:
            set_visual_delivery_mode("native")
            allow_raw_visual_delivery = getattr(
                session,
                "allow_raw_visual_delivery",
                None,
            )
            if callable(allow_raw_visual_delivery):
                allow_raw_visual_delivery()
        except Exception as exc:
            # This setter only updates local session policy. A broken or stale
            # session must not take the independent-ASR microphone route down.
            self._block_realtime_raw_visual_delivery()
            logger.warning(
                "[%s] visual delivery mode sync failed: %s",
                self.lanlan_name,
                exc,
            )

    def _capture_ingress_token(self, _lifecycle=None) -> VoiceIngressToken:
        return self._asr_runtime.capture_ingress_token(
            connection_id=self._voice_lease_connection_id,
            lease_generation=self._voice_lease_generation,
            route_generation=self._microphone_route_generation,
        )

    def _capture_native_ingress_token(self) -> VoiceIngressToken:
        return self._capture_ingress_token()

    def _capture_core_asr_operation_identity(self) -> tuple[object, ...]:
        return (
            self._asr_route_operation_generation,
            self._voice_input_transition_generation,
            self._voice_lease_connection_id,
            self._voice_lease_generation,
            self._voice_lease_owner,
            self._voice_lease_hard_muted,
            self._voice_lease_focus_suppressed,
            getattr(self, "session", None),
            self._capture_ingress_token(),
            self._asr_route_mode,
            str(getattr(self, "core_api_type", "") or "").strip().lower(),
            self._independent_asr_route_key,
            self._independent_asr_provider,
        )

    @staticmethod
    def _core_asr_identity_ingress_token(
        identity: tuple[object, ...],
    ) -> VoiceIngressToken:
        # The operation identity is a positional tuple; keep this a real
        # runtime check rather than an assert (asserts vanish under
        # ``python -O``).
        token = identity[8]
        if not isinstance(token, VoiceIngressToken):
            raise TypeError("CORE_ASR_IDENTITY_INGRESS_TOKEN_INVALID")
        return token

    def _core_asr_operation_identity_matches(
        self,
        identity: tuple[object, ...],
        *,
        include_runtime_identity: bool = True,
    ) -> bool:
        (
            route_operation_generation,
            voice_transition_generation,
            connection_id,
            lease_generation,
            owner,
            hard_muted,
            focus_suppressed,
            session_ref,
            ingress_token,
            route_mode,
            core_type,
            route_key,
            provider,
        ) = identity
        if (
            route_operation_generation != self._asr_route_operation_generation
            or voice_transition_generation != self._voice_input_transition_generation
            or connection_id != self._voice_lease_connection_id
            or lease_generation != self._voice_lease_generation
            or owner != self._voice_lease_owner
            or hard_muted != self._voice_lease_hard_muted
            or focus_suppressed != self._voice_lease_focus_suppressed
            or session_ref is not getattr(self, "session", None)
            or route_mode != self._asr_route_mode
            or core_type
            != str(getattr(self, "core_api_type", "") or "").strip().lower()
            or route_key != self._independent_asr_route_key
            or provider != self._independent_asr_provider
        ):
            return False
        return bool(
            not include_runtime_identity
            or ingress_token == self._capture_ingress_token()
        )

    def _independent_asr_transport_is_ready(self) -> bool:
        runtime = getattr(self, "_asr_runtime", None)
        session = getattr(runtime, "_asr_session", None)
        return bool(session is not None and getattr(session, "is_ready", True))

    def _voice_input_ready_is_current(
        self,
        source_identity: tuple[object, ...],
        session_epoch: int,
    ) -> bool:
        return bool(
            self._core_asr_operation_identity_matches(source_identity)
            and session_epoch
            == self._core_asr_identity_ingress_token(source_identity).session_epoch
            and self._voice_lease_owner == "core"
            and self._voice_lease_synchronized
            and not self._voice_lease_hard_muted
            and self._asr_route_mode == "independent"
            and self._independent_asr_transport_is_ready()
        )

    def _voice_input_recovery_failure_is_current(
        self,
        source_identity: tuple[object, ...],
        session_epoch: int,
        failure_ingress_token: VoiceIngressToken | None = None,
    ) -> bool:
        # Failure cannot reuse the ready predicate: the transport is already
        # dead, so requiring `_independent_asr_transport_is_ready()` would
        # suppress the only event the frontend uses to enter `failed`.
        current_token = self._core_asr_identity_ingress_token(source_identity)
        if (
            failure_ingress_token is not None
            and (
                failure_ingress_token.session_epoch != current_token.session_epoch
                or failure_ingress_token.connection_id != current_token.connection_id
                or failure_ingress_token.lease_generation
                != current_token.lease_generation
                or failure_ingress_token.route_generation
                != current_token.route_generation
            )
        ):
            return False
        return bool(
            self._core_asr_operation_identity_matches(source_identity)
            and session_epoch == current_token.session_epoch
        )

    def _ingress_token_matches(self, token: VoiceIngressToken) -> bool:
        return bool(
            token.connection_id == self._voice_lease_connection_id
            and token.lease_generation == self._voice_lease_generation
            and token.route_generation == self._microphone_route_generation
        )

    def _voice_input_accepts_pcm(self) -> bool:
        if preview_isolation_registry.is_manager_isolated(self):
            return False
        owner = self._voice_lease_owner
        active_identity = self._voice_input_registry.active_identity
        owner_has_target = bool(
            owner in {"core", "game"}
            and active_identity is not None
            and active_identity.namespace == "builtin"
            and active_identity.name
            == (
                BuiltinVoiceInputConsumer.CORE_CHAT.value
                if owner == "core"
                else BuiltinVoiceInputConsumer.GAME.value
            )
            and self._voice_input_registry.active_accepts_input
        )
        return bool(
            self._voice_lease_synchronized
            and owner_has_target
            and not self._voice_lease_hard_muted
            and not self._voice_lease_focus_suppressed
            and not self._voice_input_suppressed
            and not getattr(self, "_voice_input_external_suppressions", set())
        )

    async def _handle_voice_identity_control(self, message: dict, *, connection_id: str) -> dict:
        self._ensure_asr_runtime_state()
        return await VoiceReadinessControl.handle(self, message, connection_id=connection_id)

    async def set_voice_input_suppressed(
        self,
        reason: str,
        *,
        suppressed: bool,
    ) -> None:
        """Apply an application-level PCM gate without becoming a consumer."""

        normalized = str(reason or "").strip()
        if not normalized:
            raise ValueError("suppression reason must be non-empty")
        if type(suppressed) is not bool:
            raise TypeError("suppressed must be bool")
        reasons = getattr(self, "_voice_input_external_suppressions", None)
        if reasons is None:
            reasons = set()
            self._voice_input_external_suppressions = reasons
        changed = False
        if suppressed:
            if normalized not in reasons:
                reasons.add(normalized)
                changed = True
        elif normalized in reasons:
            reasons.discard(normalized)
            changed = True
        if not changed:
            return
        self._invalidate_voice_pcm_sync(normalized)
        if suppressed:
            if getattr(self, "_asr_route_mode", "blocked") == "native":
                await self._reset_native_audio_turn(normalized)
            else:
                await self._abort_independent_asr(normalized)

    async def set_speaker_verifier_factory(
        self,
        factory: SpeakerShadowFactory | None,
        *,
        activation_generation: str,
    ) -> bool | VoiceIdentityActivationResult:
        """Update future and active independent-ASR speaker verification."""

        try:
            updated = await self._asr_runtime.set_speaker_verifier_factory(
                factory,
                activation_generation=activation_generation,
            )
        except asyncio.CancelledError:
            if factory is None:
                self._speaker_shadow_factory = None
            raise
        if updated or factory is None:
            self._speaker_shadow_factory = factory
        if updated:
            if (
                factory is not None
                and getattr(self, "_asr_route_mode", "blocked") != "independent"
            ):
                return VoiceIdentityActivationResult.UNSUPPORTED_ASR_ROUTE
            return VoiceIdentityActivationResult.READY
        close = getattr(factory, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        return False

    async def set_active_session_interception_factory(
        self,
        factory: ActiveSessionInterceptionFactory | None,
        *,
        interception_required: bool = True,
        installation: InterceptionInstallation | None = None,
    ) -> bool:
        """Install the fail-closed ACTIVE-session PCM interception bridge.

        The factory is deliberately separate from Owner activation and from
        endpointing's advisory speaker shadow.  A configured bridge is the
        only path that may release ACTIVE PCM to either ASR route.  Replacing
        it retires the previous session runtime before the new factory can
        observe audio.
        """

        if type(interception_required) is not bool:
            raise TypeError("interception_required must be bool")
        revision = self._begin_active_session_interception_retirement("factory_replaced", required=True)
        self._active_session_interception_installation = installation
        if not await self._wait_active_session_interception_retirement():
            return False
        if revision != self._active_session_interception_revision:
            return False
        self._active_session_interception_required = interception_required
        if factory is None:
            if installation is not None:
                installation.state = InterceptionInstallationState.INSTALLED
            return True
        try:
            self._active_session_interception_bridge = ActiveSessionInterceptionBridge(
                factory,
                required=interception_required,
                # Once ASR delivery owns a capture, failures end that capture;
                # only its lifecycle owner may authorize another generation.
                terminal_on_unavailable=True,
            )
        except Exception:
            self._active_session_interception_required = True
            return False
        if installation is not None:
            installation.state = InterceptionInstallationState.INSTALLED
        return True

    def require_active_session_interception(self) -> int:
        """Synchronously revoke the current interception authority.

        App lifecycle code calls this before replacing profile/model
        authority.  Clearing the bridge and setting the policy bit happen
        before the next audio frame can be accepted; retirement of the old
        session runtime is scheduled separately and therefore cannot reopen
        the raw outlet while an async close is pending.
        """

        self._ensure_asr_runtime_state()
        self._active_session_interception_policy_revision += 1
        return self._begin_active_session_interception_retirement("authority_revoked", required=True)

    def active_session_interception_policy_token(self) -> int:
        """Read the explicit revocation fence, separate from runtime retirement.

        Bridge replacement and temporary route invalidation do not grant or
        revoke application authority. Both synchronous authority-require
        interfaces advance this token before they revoke output.
        """
        self._ensure_asr_runtime_state()
        return self._active_session_interception_policy_revision

    async def _intercept_active_session_frame(
        self,
        frame: AudioFrame,
        generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
    ) -> InterceptionResult | None:
        """Return the model's explicit result for the common ASR outlet.

        ``None`` means required interception has no installed bridge. Disabled
        interception wraps original PCM in a legacy KEEP result. With a bridge,
        preserve its events and decision; unavailable models never fall back
        to the original mixed input.
        """

        bridge = self._active_session_interception_bridge
        if bridge is None:
            if self._active_session_interception_required:
                return None
            return InterceptionResult(InterceptionDecision.KEEP, pcm16=frame.pcm)
        if (self._asr_route_mode != "independent"
                or not self._asr_runtime.supports_interception_delivery):
            # Ordinary native input remains available without interception.
            # Reject unsupported routes before model output or local admission;
            # session.stream_audio keeps its independent dispatch-time guard.
            await bridge.retire("interception_delivery_unsupported")
            return InterceptionResult(
                InterceptionDecision.UNAVAILABLE, reason="interception_delivery_unsupported",
            )
        result = await bridge.process(
            frame.pcm,
            sample_rate_hz=frame.sample_rate,
            generation=generation,
            ingress_token=context.ingress_token,
            # A current activation lease can replay bounded, already captured
            # audio. Its processing budget starts at interception admission;
            # capture age still applies to live input. Keep original capture
            # metadata on frame/context for ordering and the downstream turn.
            captured_at=(
                None if frame.output_origin is OutputOrigin.REPLAY
                else context.captured_at
            ),
        )
        return result

    def require_voice_session_activation(
        self,
        *,
        activation_generation: str,
    ) -> int:
        """Synchronously close microphone output while authority is replaced.

        This operation only tightens the common PCM gate.  It deliberately has
        no await so a newer required policy can invalidate an older factory
        replacement even while that replacement is waiting on a session lock.
        Reopening the route remains the responsibility of the serialized async
        setter below.
        """

        if type(activation_generation) is not str or not activation_generation.strip():
            raise ValueError("activation_generation must be a non-empty string")
        self._ensure_asr_runtime_state()
        previous_factory = self._voice_session_activation_factory
        self._voice_session_activation_degraded = True
        self._voice_session_activation_required = True
        self._voice_session_activation_factory = None
        self._voice_session_activation_authority_generation = activation_generation
        self._voice_session_activation_policy_revision += 1
        self._voice_session_activation_profile_revision += 1
        self._voice_session_activation_permission_revision += 1
        self._voice_session_activation_sequence = 0
        self._voice_session_activation_sample_cursor = 0
        self._voice_session_activation_status = None
        self._active_session_interception_policy_revision += 1
        self._invalidate_active_session_interception_now(
            "voice_session_activation_authority_revoke"
        )
        self._invalidate_voice_pcm_sync("voice_session_activation_authority_revoke")
        if previous_factory is not None:
            try:
                previous_factory.close()
            except Exception:
                logger.warning(
                    "[%s] revoked voice-session activation factory close failed",
                    self.lanlan_name,
                )
        return self._voice_session_activation_policy_revision

    def voice_session_activation_policy_token(self) -> int:
        """Return the synchronous fence required by an async authority write."""

        self._ensure_asr_runtime_state()
        return self._voice_session_activation_policy_revision

    async def set_voice_session_activation_factory(
        self,
        factory: VoiceSessionActivationFactory | None,
        *,
        activation_generation: str,
        activation_required: bool = False,
        expected_policy_revision: int | None = None,
    ) -> VoiceIdentityActivationResult:
        """Replace the Owner activation authority for future microphone PCM."""

        if type(activation_generation) is not str or not activation_generation.strip():
            raise ValueError("activation_generation must be a non-empty string")
        if type(activation_required) is not bool:
            raise TypeError("activation_required must be bool")
        if expected_policy_revision is not None and (
            type(expected_policy_revision) is not int or expected_policy_revision < 0
        ):
            raise TypeError("expected_policy_revision must be a non-negative int or None")
        if factory is not None and (
            getattr(factory, "activation_generation", None) != activation_generation
        ):
            raise ValueError("activation factory generation does not match authority")
        self._ensure_asr_runtime_state()
        policy_revision = (
            self._voice_session_activation_policy_revision
            if expected_policy_revision is None
            else expected_policy_revision
        )
        session_swap_lock = self._core_voice_session_swap_lock
        try:
            await asyncio.wait_for(
                session_swap_lock.acquire(),
                timeout=self._core_voice_session_swap_barrier_timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[%s] voice-session activation authority replacement timed out "
                "waiting for the Core session barrier",
                self.lanlan_name,
            )
            return VoiceIdentityActivationResult.RUNTIME_DEGRADED
        try:
            if policy_revision != self._voice_session_activation_policy_revision:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            if (
                factory is self._voice_session_activation_factory
                and activation_generation
                == self._voice_session_activation_authority_generation
                and activation_required
                is self._voice_session_activation_required
                and not self._voice_session_activation_degraded
            ):
                return VoiceIdentityActivationResult.READY
            if self._speaker_shadow_factory is not None:
                # The component revokes its old logical authority before it
                # awaits detector replacement. Close the common PCM gate for
                # that entire transaction so no frame can slip through the
                # factory-none branch while neither verifier is authoritative.
                self._voice_session_activation_degraded = True
                try:
                    detached = await self._asr_runtime.set_speaker_verifier_factory(
                        None,
                        activation_generation=activation_generation,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return VoiceIdentityActivationResult.RUNTIME_DEGRADED
                if policy_revision != self._voice_session_activation_policy_revision:
                    return VoiceIdentityActivationResult.RUNTIME_DEGRADED
                if not detached:
                    return VoiceIdentityActivationResult.RUNTIME_DEGRADED
                self._speaker_shadow_factory = None
            async with self._voice_session_activation_lock:
                if policy_revision != self._voice_session_activation_policy_revision:
                    return VoiceIdentityActivationResult.RUNTIME_DEGRADED
                retired_generation = (
                    self._capture_voice_session_activation_generation()
                )
                retired_idle_identity = (
                    self._native_activation_idle_reconnect_identity
                )
                session_ref = getattr(self, "session", None)
                connection_generation = getattr(
                    session_ref,
                    "_connection_generation",
                    None,
                )
                previous_factory = self._voice_session_activation_factory
                previous_runtime = self._voice_session_activation_runtime
                self._voice_session_activation_factory = factory
                self._voice_session_activation_required = activation_required
                self._voice_session_activation_authority_generation = (
                    activation_generation
                    if factory is not None or activation_required
                    else ""
                )
                self._voice_session_activation_runtime = None
                self._voice_session_activation_profile_revision += 1
                self._voice_session_activation_permission_revision += 1
                self._voice_session_activation_sequence = 0
                self._voice_session_activation_sample_cursor = 0
                self._voice_session_activation_degraded = False
                self._voice_session_activation_status = None
                if (
                    getattr(self, "session_closed_by_server", False)
                    and self.session is session_ref
                    and retired_idle_identity
                    == (retired_generation, connection_generation)
                ):
                    self._native_activation_idle_reconnect_identity = (
                        self._capture_voice_session_activation_generation(),
                        connection_generation,
                    )
                else:
                    self._native_activation_idle_reconnect_identity = None
                prefix_entry = getattr(self, "_voice_activation_delivery_prefix", None)
                if prefix_entry is not None:
                    self._revoke_voice_activation_prefix(
                        prefix_entry[0], "voice_session_activation_factory_replaced",
                        notify_failure=False,
                    )
                prefix_cleanup = getattr(self, "_voice_activation_prefix_cleanup", None)
                if (prefix_cleanup is not None and prefix_cleanup[1].done()
                        and not prefix_cleanup[1].cancelled()
                        and prefix_cleanup[1].exception() is None
                        and prefix_cleanup[1].result() is None):
                    # An existing authoritative abort already superseded the
                    # scheduled quiet close; it owns recovery and its own fences.
                    self._voice_activation_prefix_cleanup = None
                    prefix_cleanup = None
                if prefix_cleanup is not None:
                    self._voice_session_activation_degraded = True
                    reopen_profile_revision = self._voice_session_activation_profile_revision
                    reopen_permission_revision = self._voice_session_activation_permission_revision
                    reopen_core_identity = self._capture_core_asr_operation_identity()
        finally:
            session_swap_lock.release()
        if previous_factory is not None and previous_factory is not factory:
            try:
                previous_factory.close()
            except Exception:
                logger.warning(
                    "[%s] retired voice-session activation factory close failed",
                    self.lanlan_name,
                )
        if previous_runtime is not None:
            AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                previous_runtime.close(),
                name="voice-session-activation-retire",
            )
        if prefix_cleanup is not None:
            receiver, cleanup_task = prefix_cleanup
            try:
                async with asyncio.timeout(2.0):
                    retired = await asyncio.shield(cleanup_task)
            except TimeoutError:
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            current_core_identity = self._capture_core_asr_operation_identity()
            expected_core_identity = (
                *reopen_core_identity[:8],
                replace(reopen_core_identity[8],
                        audio_generation=(retired.audio_generation if retired else -1)),
                *reopen_core_identity[9:],
            )
            if (
                retired is None or self._asr_runtime is not receiver
                or not receiver._runtime_identity_matches(retired)
                or self._voice_activation_prefix_cleanup is not prefix_cleanup
                or self._voice_session_activation_policy_revision != policy_revision
                or self._voice_session_activation_factory is not factory
                or self._voice_session_activation_profile_revision != reopen_profile_revision
                or self._voice_session_activation_permission_revision != reopen_permission_revision
                or current_core_identity != expected_core_identity
                or receiver._asr_session is not None
            ):
                return VoiceIdentityActivationResult.RUNTIME_DEGRADED
            if factory is not None or not activation_required:
                self._voice_session_activation_degraded = False
                self._voice_activation_prefix_cleanup = None
        return VoiceIdentityActivationResult.READY

    def _capture_voice_session_activation_generation(
        self,
    ) -> ActivationGeneration:
        ingress = self._capture_ingress_token()
        session = getattr(self, "session", None)
        bound = self._voice_activation_bound_session
        anchor = id(session)
        ticket = self._voice_activation_handoff
        # Arbitrary replacement still retires authority. Only an explicit,
        # current handoff can preserve the local identity across promotion.
        if session is bound:
            anchor = self._voice_activation_session_anchor or id(session)
        elif (
            ticket is not None
            and not ticket.consumed
            and session is ticket.target_session
            and bound is ticket.source_session
            and self._voice_activation_handoff_context() == ticket.context
            and asyncio.get_running_loop().time() < ticket.deadline
        ):
            anchor = self._voice_activation_session_anchor or id(bound)
        return ActivationGeneration(
            session_id=(
                f"{self._voice_lease_connection_id}:"
                f"{anchor}:"
                f"{ingress.session_epoch}:{ingress.audio_generation}:"
                f"{self._voice_lease_generation}:"
                f"{self._voice_session_activation_policy_revision}:"
                f"{id(self._voice_input_audio_pipeline)}"
            ),
            microphone=self._audio_stream_epoch,
            route=self._microphone_route_generation,
            profile=self._voice_session_activation_profile_revision,
            permission=self._voice_session_activation_permission_revision,
            input_owner=self._voice_lease_owner,
        )

    def _voice_activation_handoff_context(self) -> tuple[object, ...]:
        return (
            self._capture_ingress_token(),
            self._audio_stream_epoch,
            self._voice_lease_owner,
            self._voice_lease_hard_muted,
            self._voice_lease_focus_suppressed,
            self._voice_session_activation_factory,
            self._voice_session_activation_policy_revision,
            self._voice_session_activation_profile_revision,
            self._voice_session_activation_permission_revision,
            self._voice_input_audio_pipeline,
            self._asr_route_mode,
            self._asr_route_operation_generation,
            self._independent_asr_provider,
        )

    def _voice_activation_handoff_is_current(
        self, ticket: _VoiceActivationHandoff, *, allow_promoted: bool = False
    ) -> bool:
        if not isinstance(ticket, _VoiceActivationHandoff):
            return False
        session = getattr(self, "session", None)
        return bool(
            self._voice_activation_handoff is ticket
            and not ticket.consumed
            and asyncio.get_running_loop().time() < ticket.deadline
            and self._voice_session_activation_runtime is ticket.runtime
            and self._voice_activation_handoff_context() == ticket.context
            and self._voice_input_accepts_pcm()
            and (
                session is ticket.source_session
                or (allow_promoted and session is ticket.target_session)
            )
        )

    async def _begin_voice_activation_handoff(
        self, target_session: object
    ) -> _VoiceActivationHandoff | Literal[False] | None:
        if self._voice_session_activation_factory is None:
            return None
        runtime = self._voice_session_activation_runtime
        if runtime is None or runtime.state in {
            ActivationState.UNAVAILABLE,
            ActivationState.CLOSED,
            ActivationState.DISABLED,
        }:
            # There is no live grant or output to carry. Normal lifecycle may
            # still replace its connection; it must not manufacture ACTIVE.
            return None
        source = getattr(self, "session", None)
        if (
            source is None
            or target_session is None
            or source is target_session
            or self._voice_activation_handoff is not None
            or self._voice_session_activation_degraded
            or not self._voice_input_accepts_pcm()
            or runtime.generation != self._capture_voice_session_activation_generation()
        ):
            return False
        if self._asr_route_mode == "native":
            boundary = getattr(source, "can_handoff_voice_input", None)
            if not callable(boundary) or boundary() is not True:
                return False
            if (
                runtime.state is ActivationState.REPLAYING
                and runtime.pending_output_bytes
            ):
                return False
        ticket = _VoiceActivationHandoff(
            source_session=source,
            target_session=target_session,
            generation=runtime.generation,
            runtime=runtime,
            deadline=asyncio.get_running_loop().time() + 5.0,
            context=self._voice_activation_handoff_context(),
            sequence=self._hot_swap_ingress_sequence,
        )
        self._voice_activation_handoff = ticket
        try:
            paused = await runtime.pause_output(ticket, deadline=ticket.deadline)
            ticket.settled = paused
            if not paused or not self._voice_activation_handoff_is_current(ticket):
                await self._abort_voice_activation_handoff(
                    ticket, reason="handoff_not_settled"
                )
                return False
            if (
                self._asr_route_mode == "native"
                and source.can_handoff_voice_input() is not True
            ):
                await self._abort_voice_activation_handoff(
                    ticket, reason="native_input_open"
                )
                return False
            ticket.watchdog = AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                self._expire_voice_activation_handoff(ticket),
                name="voice-activation-handoff-deadline",
            )
            logger.info(
                "Voice activation handoff begin sequence=%d source=%s target=%s "
                "route=%s state=%s idle_deadline=%s pending_bytes=%d",
                ticket.sequence,
                id(source),
                id(target_session),
                self._asr_route_mode,
                runtime.state.value,
                runtime.idle_deadline,
                runtime.pending_output_bytes,
            )
            return ticket
        except BaseException:
            await self._abort_voice_activation_handoff(
                ticket, reason="handoff_begin_failed"
            )
            raise

    async def _expire_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff
    ) -> None:
        await asyncio.sleep(
            max(0.0, ticket.deadline - asyncio.get_running_loop().time())
        )
        await self._abort_voice_activation_handoff(ticket, reason="handoff_timeout")

    def _mark_voice_activation_handoff_irreversible(
        self, ticket: _VoiceActivationHandoff
    ) -> bool:
        if not self._voice_activation_handoff_is_current(ticket) or not ticket.settled:
            return False
        ticket.irreversible = True
        return True

    async def _commit_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff
    ) -> bool:
        if (
            not self._voice_activation_handoff_is_current(ticket, allow_promoted=True)
            or self.session is not ticket.target_session
            or not ticket.settled
            or ticket.runtime.state
            in {ActivationState.UNAVAILABLE, ActivationState.CLOSED}
        ):
            await self._abort_voice_activation_handoff(
                ticket, reason="handoff_commit_rejected"
            )
            return False
        # Install the approved transport binding before resuming its writer.
        # The local anchor, scorer, capture sequence and idle clock survive.
        self._voice_activation_bound_session = ticket.target_session
        self._voice_activation_delivery_revision += 1
        self._preserve_wake_name_correction_after_delivery_revision()
        try:
            resumed = await ticket.runtime.resume_output(ticket)
        except BaseException:
            await self._abort_voice_activation_handoff(
                ticket, reason="handoff_resume_failed"
            )
            raise
        if not resumed or not self._voice_activation_handoff_is_current(
            ticket, allow_promoted=True
        ):
            await self._abort_voice_activation_handoff(
                ticket, reason="handoff_resume_stale"
            )
            return False
        ticket.consumed = True
        self._voice_activation_handoff = None
        if ticket.watchdog is not None:
            ticket.watchdog.cancel()
        ticket.runtime.complete_output_handoff(ticket)
        logger.info(
            "Voice activation handoff complete sequence=%d source=%s target=%s "
            "state=%s resumed=%s idle_deadline=%s pending_bytes=%d",
            ticket.sequence,
            id(ticket.source_session),
            id(ticket.target_session),
            ticket.runtime.state.value,
            resumed,
            ticket.runtime.idle_deadline,
            ticket.runtime.pending_output_bytes,
        )
        return resumed

    async def _abort_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff, *, reason: str
    ) -> None:
        if self._voice_activation_handoff is not ticket or ticket.consumed:
            return
        can_restore = bool(
            not ticket.irreversible
            and ticket.settled
            and getattr(self, "session", None) is ticket.source_session
            and self._voice_session_activation_runtime is ticket.runtime
            and self._voice_activation_handoff_context() == ticket.context
            and self._voice_input_accepts_pcm()
        )
        ticket.consumed = True
        self._voice_activation_handoff = None
        if (
            ticket.watchdog is not None
            and ticket.watchdog is not asyncio.current_task()
        ):
            ticket.watchdog.cancel()
        if not can_restore and self._voice_session_activation_runtime is ticket.runtime:
            self._voice_session_activation_degraded = True
        # A cancellation of lifecycle cleanup must not strand the sole writer
        # after its owner ticket has been consumed. The tracked operation owns
        # only this runtime, never a replacement read after an await.
        cleanup = AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            self._settle_voice_activation_abort(
                ticket, restore=can_restore, reason=reason
            ),
            name="voice-activation-handoff-abort",
        )
        await asyncio.shield(cleanup)
        logger.warning(
            "Voice activation handoff aborted sequence=%d reason=%s restored=%s",
            ticket.sequence,
            reason,
            can_restore,
        )

    async def _settle_voice_activation_abort(
        self, ticket: _VoiceActivationHandoff, *, restore: bool, reason: str
    ) -> None:
        if (
            restore
            and self._voice_session_activation_runtime is ticket.runtime
            and getattr(self, "session", None) is ticket.source_session
            and self._voice_activation_handoff_context() == ticket.context
            and self._voice_input_accepts_pcm()
        ):
            if await ticket.runtime.resume_output(ticket):
                ticket.runtime.complete_output_handoff(ticket)
        else:
            await ticket.runtime.fail_output(ticket, reason)
            if not ticket.settled:
                await self._retire_unsafe_voice_activation_transport(
                    ticket, reason=reason
                )

    async def _retire_unsafe_voice_activation_transport(
        self, ticket: _VoiceActivationHandoff, *, reason: str
    ) -> None:
        """An uncertain write cannot leave a reusable partial input behind."""
        if (
            getattr(self, "session", None) is not ticket.source_session
            or self._voice_session_activation_runtime is not ticket.runtime
            or self._voice_activation_handoff_context() != ticket.context
        ):
            return
        if self._asr_route_mode == "native":
            identity = self._voice_activation_native_output_identity
            if (
                identity is None
                or identity[0] != ticket.runtime.generation
                or identity[1] is not ticket.source_session
            ):
                return
            retirement = self._retire_native_voice_activation_session(
                identity[1], connection_generation=identity[2]
            )
            if retirement is not None:
                await asyncio.shield(retirement)
        elif self._asr_route_mode == "independent":
            # abort() revokes the captured ASR transport before its first I/O
            # await; the blocked route also protects activation-disabled input.
            receiver = self._asr_runtime
            self._set_microphone_route("blocked")
            operation_identity = self._capture_core_asr_operation_identity()
            receiver_identity = receiver._capture_runtime_identity()

            async def abort_captured_receiver() -> None:
                if (
                    self._asr_runtime is receiver
                    and self._capture_core_asr_operation_identity()
                    == operation_identity
                    and receiver._runtime_identity_matches(receiver_identity)
                ):
                    await receiver.abort(reason, cleanup_timeout=1.0)

            abort_task = AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                abort_captured_receiver(),
                name="voice-activation-unsafe-independent-abort",
            )
            done, _ = await asyncio.wait({abort_task}, timeout=1.0)
            if not done:
                abort_task.cancel()

    def _retire_native_voice_activation_session(
        self, source: object, *, connection_generation: int | None
    ) -> asyncio.Task[Any] | None:
        """Fence reuse synchronously, then retire only the captured connection."""
        def connection_is_current() -> bool:
            return bool(
                source is not None
                and getattr(self, "session", None) is source
                and getattr(source, "_connection_generation", None) == connection_generation
            )

        if not connection_is_current():
            return None
        retirement = self._voice_activation_native_retirement
        if (
            retirement is not None
            and retirement[0] is source
            and retirement[1] == connection_generation
        ):
            return retirement[2]
        self.session_closed_by_server = True
        # A failed write is never eligible for idle-timeout replay recovery.
        self._native_activation_idle_reconnect_identity = None

        async def retire() -> None:
            if not connection_is_current():
                return
            close = getattr(source, "close", None)
            if callable(close):
                async def close_captured_connection() -> None:
                    # Scheduling close is another handoff: a reconnect may win
                    # before this task starts running.
                    if connection_is_current():
                        await close()

                close_task = AsrRuntimeMixin._schedule_core_asr_cleanup(
                    self, close_captured_connection(), name="voice-activation-unsafe-native-close"
                )
                done, _ = await asyncio.wait({close_task}, timeout=1.0)
                if not done:
                    close_task.cancel()
            recover = getattr(self, "handle_connection_error", None)
            if (
                callable(recover)
                and connection_is_current()
            ):
                # Existing lifecycle recovery owns listener/TTS teardown. Its
                # generation check also rejects a same-object reconnect while
                # the callback is waiting for the manager lock.
                AsrRuntimeMixin._schedule_core_asr_cleanup(
                    self,
                    recover(
                        json.dumps({
                            "code": "CHARACTER_DISCONNECTED",
                            "details": {"connection_generation": connection_generation},
                        }),
                        expected_session=source,
                    ),
                    name="voice-activation-unsafe-native-recovery",
                )

        task = AsrRuntimeMixin._schedule_core_asr_cleanup(
            self, retire(), name="voice-activation-unsafe-native-retire"
        )
        self._voice_activation_native_retirement = (source, connection_generation, task)
        return task

    def _voice_activation_capture_watermark(self) -> float | None:
        return min(self._voice_activation_pending_capture.values(), default=None)

    async def _prepare_voice_session_activation_runtime(
        self,
        runtime: VoiceSessionActivationRuntime,
        generation: ActivationGeneration,
    ) -> None:
        try:
            await runtime.prepare()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "[%s] voice-session activation preparation failed",
                self.lanlan_name,
            )
            try:
                await runtime.mark_unavailable("prepare_failed")
            finally:
                if (
                    self._voice_session_activation_runtime is runtime
                    and self._capture_voice_session_activation_generation()
                    == generation
                ):
                    # Detach before close so CLOSED cannot supersede the
                    # terminal UNAVAILABLE decision or trigger an immediate
                    # retry on the next microphone frame.
                    self._voice_session_activation_runtime = None
                    self._voice_session_activation_degraded = True
                    await runtime.close()
                else:
                    await runtime.close()
            return
        if (
            self._voice_session_activation_runtime is not runtime
            or self._capture_voice_session_activation_generation() != generation
        ):
            await runtime.close()

    def _on_voice_session_activation_status(
        self,
        generation: ActivationGeneration,
        decision: ActivationDecision,
    ) -> None:
        if (
            self._voice_session_activation_runtime is None
            or self._capture_voice_session_activation_generation() != generation
        ):
            return
        self._voice_session_activation_degraded = (
            decision.state is ActivationState.UNAVAILABLE
        )
        status = (generation, decision.state, decision.reason)
        if (
            decision.reason == "wake_word_detected"
            and decision.state is ActivationState.REPLAYING
            and self._asr_route_mode == "independent"
            and status != self._voice_session_activation_status
        ):
            self._wake_name_correction = _WakeNameCorrection(
                generation=generation,
                runtime=self._voice_session_activation_runtime,
                delivery_revision=self._voice_activation_delivery_revision,
            )
        elif (
            decision.reason == "owner_confirmed"
            or decision.state not in {ActivationState.REPLAYING, ActivationState.ACTIVE}
        ):
            self._wake_name_correction = None
        if decision.reason in {"owner_confirmed", "wake_word_detected"}:
            self._voice_activation_delivery_batch = (
                getattr(self, "_voice_activation_delivery_batch", 0) + 1
            )
        if decision.state is ActivationState.UNAVAILABLE:
            self._revoke_voice_activation_prefix(generation, decision.reason)
            if self._asr_route_mode == "native" and decision.reason.startswith("output_"):
                # Local output was dropped or its send outcome is unknown.
                # The provider may still own an incomplete utterance; disabling
                # activation must not reopen that same contaminated connection.
                identity = self._voice_activation_native_output_identity
                if identity is not None and identity[0] == generation:
                    self._retire_native_voice_activation_session(
                        identity[1], connection_generation=identity[2]
                    )
        status = (generation, decision.state, decision.reason)
        if status == self._voice_session_activation_status:
            return
        previous_status = self._voice_session_activation_status
        if previous_status is None or previous_status[:2] != status[:2]:
            log_status = (
                logger.warning
                if decision.state is ActivationState.UNAVAILABLE
                else logger.info
            )
            log_status(
                "Voice activation state=%s reason=%s microphone=%s route=%s",
                decision.state.value,
                decision.reason,
                generation.microphone,
                generation.route,
            )
        self._voice_session_activation_status = status
        self._voice_session_activation_status_revision += 1
        status_revision = self._voice_session_activation_status_revision
        AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            self._send_voice_session_activation_status(
                generation,
                decision,
                status_revision,
            ),
            name="voice-session-activation-status",
        )

    def _revoke_voice_activation_prefix(
        self,
        generation: ActivationGeneration,
        reason: str,
        *,
        notify_failure: bool = True,
    ) -> None:
        """Stop downstream admission before scheduling asynchronous cleanup."""
        entry = getattr(self, "_voice_activation_delivery_prefix", None)
        if entry is None or entry[0] != generation:
            return
        receiver = self._asr_runtime
        prefix = entry[2]
        session = receiver._asr_session
        write_attempted = getattr(session, "transport_write_attempted", None)
        failure_code = (
            "ASR_INPUT_DELIVERY_UNCERTAIN"
            if session is not None and write_attempted is not False
            else "ASR_INPUT_DELIVERY_FAILED"
        )
        if not receiver.invalidate_protected_prefix(prefix, stop=notify_failure):
            return
        if notify_failure:
            self._set_microphone_route("blocked")
        operation_identity = self._capture_core_asr_operation_identity()
        expected_operation_identity = operation_identity
        receiver_identity = receiver._capture_runtime_identity()
        source_runtime = self._voice_session_activation_runtime

        def still_current() -> bool:
            return (
                self._asr_runtime is receiver
                and self._voice_session_activation_runtime is source_runtime
                and self._capture_core_asr_operation_identity() == expected_operation_identity
            )

        async def finish_revoke() -> Any:
            nonlocal expected_operation_identity
            if not still_current() or not receiver._runtime_identity_matches(
                receiver_identity
            ):
                return None
            # Our abort advances the receiver's audio generation once. Rebase
            # only that expected mutation; every external authority stays fenced.
            ingress = AsrRuntimeMixin._core_asr_identity_ingress_token(operation_identity)
            expected_operation_identity = (
                *operation_identity[:8],
                replace(ingress, audio_generation=ingress.audio_generation + 1),
                *operation_identity[9:],
            )
            await receiver.abort(reason, cleanup_timeout=1.0)
            owned_after_abort = (
                still_current()
                and receiver._asr_start_generation == receiver_identity.start_generation + 1
                and receiver._asr_lifecycle is receiver_identity.lifecycle
                and receiver._asr_detector is receiver_identity.detector
                and receiver._asr_session is None
            )
            if notify_failure and owned_after_abort:
                await self._send_voice_control_status(
                    json.dumps({"code": failure_code}),
                    still_current=still_current,
                )
            return receiver._capture_runtime_identity() if owned_after_abort else None

        cleanup = AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            finish_revoke(),
            name="voice-activation-prefix-revoke",
        )
        if not notify_failure:
            self._voice_activation_prefix_cleanup = (receiver, cleanup)

    async def _send_voice_session_activation_status(
        self,
        generation: ActivationGeneration,
        decision: ActivationDecision,
        status_revision: int,
    ) -> None:
        if (
            self._capture_voice_session_activation_generation() != generation
            or self._voice_session_activation_status_revision != status_revision
        ):
            return
        await self._send_voice_control_status(
            json.dumps(
                {
                    "code": "VOICE_SESSION_ACTIVATION_STATE",
                    "details": {
                        "state": decision.state.value,
                        "reason": decision.reason,
                        "session_id": generation.session_id,
                        "microphone_generation": generation.microphone,
                        "route_generation": generation.route,
                        "profile_revision": generation.profile,
                        "permission_revision": generation.permission,
                        "revision": status_revision,
                    },
                }
            ),
            still_current=(
                lambda: self._capture_voice_session_activation_generation()
                == generation
                and self._voice_session_activation_status_revision == status_revision
            ),
        )

    def set_independent_asr_handshake(self, value: object) -> None:
        # Record the frontend's authoritative independent-ASR toggle carried by
        # the start_session message (websocket_router). Strictly typed: only a
        # real bool is accepted; anything else (missing field from an older
        # frontend, malformed payloads) clears the override so the route
        # decision falls back to the persisted setting. The handshake is
        # deliberately NOT persisted server-side: persistence stays the
        # settings POST's job, this value only pins the route decision for the
        # session the user just started.
        self._ensure_asr_runtime_state()
        self._independent_asr_handshake_override = (
            value if isinstance(value, bool) else None
        )

    def set_voice_input_resource_optimization_handshake(
        self,
        value: object,
    ) -> None:
        """Pin one session's authoritative resource-optimization preference."""
        self._ensure_asr_runtime_state()
        self._voice_input_resource_optimization_handshake_override = (
            value if isinstance(value, bool) else None
        )

    def set_independent_asr_provider_preference_handshake(
        self,
        value: object,
    ) -> None:
        """Pin one session's independent-ASR provider choice from start_session.

        An absent field defers to the persisted setting; a malformed one is
        treated as "auto" (follow the Core route).
        """
        self._ensure_asr_runtime_state()
        self._independent_asr_provider_preference_handshake_override = (
            normalize_independent_asr_provider_preference_handshake(value)
        )

    @staticmethod
    def _read_asr_config() -> AsrConfigRead:
        """One read of the core config for this start (reads from disk).

        The slot decision below and the provider resolver both use it, so a
        start never acts on two reads that disagree.
        """

        return read_asr_config()

    async def _start_independent_asr_if_enabled(
        self,
        input_mode: str,
        *,
        preserve_hot_swap_audio: bool = False,
        handshake_override=...,
        resource_optimization_override=...,
        provider_preference_override=...,
        connect_budget_seconds: float | None = None,
    ) -> None:
        """Resolve the microphone route for one session start.

        ``handshake_override`` carries the start_session handshake belonging to
        THIS start operation, snapshotted by ``start_session`` before its first
        await. Ellipsis means "not supplied" — the internal re-entry paths
        (hot-swap, device change) have no request of their own and reuse the
        accepted live session's optimization choice.

        ``connect_budget_seconds`` bounds only the PROVIDER CONNECT. A caller
        working against a deadline (the dedupe reroute) passes what is left of
        it; when that cannot cover a whole connect-and-retry phase this returns
        with the route on its blocked placeholder rather than produce a verdict
        nobody is still listening for. Checked here rather than at the call site
        on purpose: the cheap outcomes -- independent ASR disabled by handshake
        or by the persisted setting, or a Core that owns recognition natively --
        settle on ``native`` without connecting to anything, and gating those on
        a connect budget would strand a microphone that had nothing to wait for
        (Codex P2).
        """
        self._ensure_asr_runtime_state()
        if input_mode == "audio" and preview_isolation_registry.is_manager_isolated(self):
            await self._send_voice_control_status(json.dumps({
                "code": "VOICE_INPUT_PREVIEW_BUSY", "details": {"reason": "preview_busy"}}))
            return
        operation_generation = self._begin_asr_route_operation()
        await self._close_independent_asr(
            next_route_mode="blocked",
            preserve_hot_swap_audio=preserve_hot_swap_audio,
            operation_generation=operation_generation,
        )
        if not self._asr_route_operation_matches(operation_generation):
            return
        self._omni_mic_audio_bytes = 0
        core_type = str(getattr(self, "core_api_type", "") or "").strip().lower()
        core_asr_capabilities = get_asr_core_capabilities(core_type)
        supports_independent_asr = bool(
            core_asr_capabilities is None
            or core_asr_capabilities.supports_independent_asr
        )
        self._independent_asr_route_key = core_type
        session_epoch = self._capture_ingress_token().session_epoch
        start_connection_id = self._voice_lease_connection_id
        start_session_ref = getattr(self, "session", None)

        def route_operation_unclaimed() -> bool:
            # No competing route operation has run or completed: the route is
            # still the blocked placeholder this start installed.
            return bool(
                self._asr_route_operation_matches(operation_generation)
                and self._asr_route_mode == "blocked"
                and self._independent_asr_route_key == core_type
                and self._independent_asr_provider is None
                and str(getattr(self, "core_api_type", "") or "").strip().lower()
                == core_type
                and getattr(self, "session", None) is start_session_ref
            )

        def core_start_is_current() -> bool:
            # Route setup is fenced on competing route operations and on
            # websocket replacement. Lease state (owner/mute/focus) gates PCM
            # at ingress, not routing: the frontend flips owner to "core"
            # only after session_started, so a lease-state gate here would
            # permanently block every cold start.
            return bool(
                route_operation_unclaimed()
                and self._voice_lease_connection_id == start_connection_id
            )

        if input_mode != "audio":
            self._set_microphone_route("blocked")
            # A text session blocks the route for its whole life, so revoke the
            # lease rather than let a client that missed session_started keep
            # uploading into it -- but deliver the mic-stop ack to the lease
            # holder first, and re-fence in between. The chokepoint owns that
            # order; the notice is the only thing specific to this exit.
            await self._fail_closed_voice_route(
                "text_session_active",
                operation_generation=operation_generation,
                voice_owner_notice=(
                    {"type": "session_started", "input_mode": "text"}
                    if input_mode == "text"
                    else None
                ),
            )
            return
        # The speech-recognition slot (API settings) overrides the Core's ASR
        # on every Core, the free Core included, and does not depend on the
        # microphone panel's independent-ASR toggle: configuring it is the
        # user's choice to route the microphone through it.
        try:
            asr_config = await asyncio.to_thread(self._read_asr_config)
        except Exception:
            asr_config = AsrConfigRead(config=None)
        # Unknown is not "unset": while the config cannot be read a configured
        # slot may exist, so treat it as active and never pick the native
        # route. The same read goes to the provider resolver, which owns what
        # may run then (only a route that keeps the audio on this machine)
        # and fails the start otherwise; it never re-reads and finds "no slot".
        asr_slot_active = asr_config.slot_may_override
        if not core_start_is_current():
            return
        try:
            # strict=True or this except branch is unreachable for the failure
            # it exists to catch: the plain read swallows every IO/JSON error
            # and returns the SAME empty dict as a file that simply has no
            # settings yet, so an unreadable or malformed user_preferences.json
            # fell through to `enabled = False` below and quietly selected the
            # native Omni route -- overriding a persisted choice that required
            # independent ASR, which is the opposite of fail-closed. An absent
            # file still returns {} under strict, so a genuine first run keeps
            # defaulting normally.
            settings = await _core_facade.aload_global_conversation_settings(strict=True)
        except Exception:
            if asr_slot_active:
                # Routing an active slot does not depend on these preferences
                # (it ignores the panel toggle and the local-ASR choice), so
                # start it rather than taking the microphone away. Noise
                # reduction still shapes the audio contract, so keep the DSP
                # as it is: a default here could contradict the installed
                # activation contract and close both routes.
                settings = {
                    "noiseReductionEnabled": self._voice_input_noise_reduction_enabled,
                }
            else:
                # Fail-closed is only the safe answer for a user who WANTS
                # independent ASR: for them the persisted read is the authority and
                # falling back to native would override their choice. A user whose
                # frontend handshake says the feature is OFF has no such choice to
                # protect, and this path runs for EVERY audio session -- so
                # revoking here would kill the microphone of someone who never
                # enabled the feature, over a settings file they may not even know
                # exists. Before this PR that case simply used the native route;
                # keep it that way. The handshake is read early because the
                # unreadable settings cannot answer the question at all.
                unreadable_handshake = (
                    self._independent_asr_handshake_override
                    if handshake_override is ...
                    else handshake_override
                )
                if not supports_independent_asr or unreadable_handshake is False:
                    if not core_start_is_current():
                        return
                    # Same landing as the ordinary `not enabled` path below.
                    self._set_microphone_route("native")
                    await self._send_core_asr_status(
                        AsrStatusEvent(
                            code="ASR_INDEPENDENT_DISABLED",
                            provider=core_type or "unknown",
                            session_epoch=session_epoch,
                        )
                    )
                    return
                # The persisted choice cannot be read, but the handshake still
                # requires independent ASR. Fail closed for raw visual delivery
                # before any later failure handling or callback can run.
                if not core_start_is_current():
                    return
                self._visual_route_mode = "independent"
                self._sync_realtime_visual_delivery_mode("independent")
                await self._fail_closed_voice_route(
                    "asr_settings_unreadable",
                    operation_generation=operation_generation,
                    still_current=core_start_is_current,
                    status=AsrStatusEvent(
                        code="ASR_INDEPENDENT_FAILED",
                        provider=core_type or "unknown",
                        session_epoch=session_epoch,
                    ),
                )
                return
        if not core_start_is_current():
            return
        nr_enabled = settings.get("noiseReductionEnabled", True) is not False
        pipeline_cleanup = None
        async with self._voice_input_pipeline_transition_lock:
            if not core_start_is_current():
                return
            if self._voice_input_audio_pipeline.nr_enabled != nr_enabled:
                pipeline_cleanup = AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                    self,
                    nr_enabled=nr_enabled,
                )
            # Publish the DSP contract only after replacement succeeds. A
            # constructor failure leaves both the old pipeline and its contract.
            self._voice_input_noise_reduction_enabled = nr_enabled
        if pipeline_cleanup is not None:
            await asyncio.shield(pipeline_cleanup)
            if not core_start_is_current():
                return
        # Prefer this operation's own snapshot; a concurrent start_session can
        # have replaced or cleared the shared field during the awaits above.
        handshake_enabled = (
            self._independent_asr_handshake_override
            if handshake_override is ...
            else handshake_override
        )
        if asr_slot_active:
            # An active slot requires independent ASR regardless of the Core
            # capability and the handshake; it never falls back to native.
            enabled = True
        elif not supports_independent_asr:
            # Some Core routes own speech recognition natively. Their route
            # capability takes precedence over both the persisted preference
            # and the per-session handshake, so a stale enabled toggle cannot
            # turn a healthy native voice session into a blocked one.
            enabled = False
        elif handshake_enabled is not None:
            # The start_session handshake carries the frontend's authoritative
            # toggle; it overrides the persisted read, which is stale when the
            # settings POST failed or was still in flight at session start.
            enabled = handshake_enabled
        else:
            enabled = bool(settings.get("independentAsrEnabled", False))
        optimization_handshake = resource_optimization_override
        if resource_optimization_override is ...:
            optimization_handshake = getattr(
                self,
                "_voice_input_resource_optimization_session_value",
                None,
            )
            if optimization_handshake is None:
                optimization_handshake = getattr(
                    self,
                    "_voice_input_resource_optimization_handshake_override",
                    None,
                )
        optimization_value = (
            optimization_handshake
            if optimization_handshake is not None
            else settings.get("voiceInputResourceOptimizationEnabled", True)
        )
        resolved_optimization_value = optimization_value is not False
        if resource_optimization_override is not ...:
            # Only an accepted start_session call supplies this argument.
            # Losing/deduplicated requests may still overwrite the manager-level
            # handshake field, so internal provider restarts must use this
            # session-owned snapshot instead.
            self._voice_input_resource_optimization_session_value = (
                resolved_optimization_value
            )
        # Same precedence as the resource-optimization choice: this start's own
        # handshake snapshot, else the accepted session value (internal
        # re-entries such as hot swap), else the shared handshake field, else
        # the persisted setting. The handshake wins because the persisted value
        # is stale while the settings POST is still in flight or has failed.
        if provider_preference_override is ...:
            provider_preference_handshake = getattr(
                self,
                "_independent_asr_provider_preference_session_value",
                None,
            )
            if provider_preference_handshake is None:
                provider_preference_handshake = getattr(
                    self,
                    "_independent_asr_provider_preference_handshake_override",
                    None,
                )
        else:
            provider_preference_handshake = (
                normalize_independent_asr_provider_preference_handshake(
                    provider_preference_override
                )
            )
        provider_preference = (
            provider_preference_handshake
            if provider_preference_handshake is not None
            else normalize_independent_asr_provider_preference_handshake(
                settings.get("independentAsrProviderPreference", "auto")
            )
        )
        if provider_preference_override is not ...:
            # Only an accepted start_session supplies this argument; internal
            # provider restarts reuse its resolved value instead of the shared
            # field that a losing or deduplicated request may have overwritten.
            self._independent_asr_provider_preference_session_value = (
                provider_preference
            )
        if not enabled:
            self._set_microphone_route("native")
            await self._send_core_asr_status(
                AsrStatusEvent(
                    code="ASR_INDEPENDENT_DISABLED",
                    provider=core_type or "unknown",
                    session_epoch=session_epoch,
                )
            )
            return
        # Close the raw-image path as soon as the independent-ASR choice is
        # authoritative. Provider connection may take seconds or fail; neither
        # window may let screen/camera or callback images reach Realtime raw.
        self._visual_route_mode = "independent"
        self._sync_realtime_visual_delivery_mode("independent")
        if (
            connect_budget_seconds is not None
            and connect_budget_seconds < ASR_CONNECT_TOTAL_BUDGET_SECONDS
        ):
            # Out of budget: leave the route on the blocked placeholder installed
            # above, which is exactly the state the caller would have re-acked
            # without re-deciding at all.
            logger.info(
                "[%s] independent ASR connect skipped: %.2fs of budget left,"
                " under the %.1fs connect ceiling",
                self.lanlan_name,
                connect_budget_seconds,
                ASR_CONNECT_TOTAL_BUDGET_SECONDS,
            )
            return
        start_kwargs: dict[str, object] = {
            "route_key": core_type,
            "resource_optimization_enabled": resolved_optimization_value,
            # Session language follows the Core-tracked user language; the
            # asr_client factory maps it per provider and falls back to
            # automatic detection when it is unset or unsupported.
            "user_language": getattr(self, "user_language", None),
            # Provider choice ("auto" follows the Core route): handshake first,
            # persisted setting as the fallback. The route capability check
            # above already ran, so a Core without independent-ASR support
            # never reaches this preference.
            "provider_preference": provider_preference,
            # The read the slot decision above was made on.
            "asr_config": asr_config,
        }
        if self._speaker_shadow_factory is not None:
            start_kwargs["speaker_shadow_factory"] = self._speaker_shadow_factory
        result = await self._asr_runtime.start(**start_kwargs)
        current_epoch = self._capture_ingress_token().session_epoch
        if not core_start_is_current():
            route_fields_still_ours = bool(
                self._asr_route_operation_matches(operation_generation)
                and self._asr_route_mode == "blocked"
                and self._independent_asr_route_key == core_type
                and self._independent_asr_provider is None
            )
            if route_fields_still_ours:
                # Websocket replacement or session swap without a competing
                # route operation: nobody else owns the runtime, so close the
                # candidate and clear the route key so a later reconcile
                # retries.
                await self._abort_independent_asr("stale_core_start")
                # Re-check after the abort await: a competing start may have
                # installed its own blocked placeholder meanwhile, and
                # clearing that key would silently kill it before it even
                # reaches the native fallback.
                if (
                    self._asr_route_operation_matches(operation_generation)
                    and self._independent_asr_route_key == core_type
                ):
                    self._independent_asr_route_key = None
            return
        if result.failure_code == "ASR_START_STALE":
            # Runtime-level invalidation (e.g. a new websocket connection)
            # without a competing route operation: clear the route key so a
            # later reconcile retries instead of treating the route as done.
            self._independent_asr_route_key = None
            return
        if result.session_epoch != current_epoch:
            self._independent_asr_route_key = None
            return
        self._independent_asr_provider = result.provider
        if result.status is AsrStartStatus.READY:
            self._set_microphone_route("independent")
        else:
            # Independent ASR was ENABLED and failed to start (provider connect,
            # credentials, config). Unlike a runtime failure this emits no
            # BLOCKED lifecycle event -- IndependentAsrRuntime.start can never
            # reach _handle_independent_asr_error, the only emitter -- so the
            # client sees a toast and nothing else. Revoke after the route is
            # pinned: _set_microphone_route re-arms the resync suppression for
            # every non-blocked mode.
            self._set_microphone_route("blocked")
            # Generation-only fence on purpose: core_start_is_current() cannot
            # be reused here because _independent_asr_provider was just
            # assigned from the result above, so route_operation_unclaimed()'s
            # "provider is None" clause is deliberately false by now. Nothing
            # awaits between the check above and this call, so the generation
            # is exactly as strong as the original inline revoke.
            await self._fail_closed_voice_route(
                "asr_start_failed",
                operation_generation=operation_generation,
            )

    async def _rerun_route_for_deduped_start(
        self,
        input_mode: str,
        *,
        lease_connection_id: str,
        remaining_deadline_seconds: float,
        handshake_override=...,
        resource_optimization_override=...,
        provider_preference_override=...,
    ) -> None:
        """Re-decide the microphone route for a deduplicated same-mode start.

        A same-mode start that collides with an in-flight one starts nothing of
        its own and only re-acks, so it inherits the in-flight start's verdict.
        That verdict can already be void for THIS requester: a second window
        claims the voice lease (websocket_router does it synchronously before
        firing start_session), which invalidates the in-flight ASR start. That
        start then returns ASR_START_STALE and returns early, leaving the route
        on the "blocked" placeholder its own teardown installed -- and emitting
        no status at all, since the stale exit is upstream of every emitter.
        The ack carries that placeholder, so both windows latch fail-closed and
        the microphone never opens for the session that did start, with nothing
        on screen to explain it. Nothing re-decides in-session either: the only
        other entry is the core-change reconcile.

        Runs while no start is in flight (the caller waits for the count to
        reach 0), so the fence inside ``_start_independent_asr_if_enabled`` sees
        a settled, self-consistent state -- and the handshake passed down is
        this request's own snapshot rather than whatever the shared field holds
        by now.

        Blocked routes only. A settled native/independent verdict is valid for
        whoever ends up holding the microphone, and re-running would tear down
        a healthy provider mid-session for nothing.

        ``lease_connection_id`` is the caller's pre-wait snapshot: the wait is
        seconds long, and a THIRD audio start claiming the microphone during it
        would otherwise get its route configured from this superseded window's
        handshake (Codex P2). The new holder runs this same path with a snapshot
        that does match, so skipping here loses nothing.

        ``remaining_deadline_seconds`` is what is left of the frontend's start
        deadline, handed down as the connect budget. A connect-and-retry phase
        can run to ASR_CONNECT_TOTAL_BUDGET_SECONDS, so starting one without room
        for it would push the re-ack past the point where the client gives up --
        and its timeout fires end_session, tearing down the session that did
        start (Codex P2). Out of budget the bare re-ack is the better trade: it
        is the pre-existing behaviour, and it still reaches the requester in
        time. The budget stops the CONNECT only, never the cheap native
        outcomes -- see _start_independent_asr_if_enabled.
        """
        if input_mode != "audio":
            return
        self._ensure_asr_runtime_state()
        if self._voice_lease_connection_id != lease_connection_id:
            logger.info(
                "[%s] dedupe reroute skipped: voice lease moved on during the wait",
                self.lanlan_name,
            )
            return
        # The in-flight start's OWN mode is the authority, not this request's:
        # the dedupe branch treats a missing ``_starting_input_mode`` as a match,
        # so an audio request can land here against an in-flight text start. Its
        # route is legitimately blocked for the text session's whole life, and
        # re-deciding would hand a live microphone to a session that has no
        # audio path at all.
        if str(getattr(self, "input_mode", "") or "") != "audio":
            return
        if self._asr_route_mode != "blocked":
            return
        await self._start_independent_asr_if_enabled(
            input_mode,
            handshake_override=handshake_override,
            resource_optimization_override=resource_optimization_override,
            provider_preference_override=provider_preference_override,
            connect_budget_seconds=remaining_deadline_seconds,
        )

    def _hold_owed_wrap_up_for_voice_turn(self, turn_id: str) -> None:
        """Hold the offline reply's owed wrap-up until voice turn ``turn_id`` ends.

        Set right before the turn interrupts the offline reply: the
        interrupted reply's task can end inside that interruption's awaits,
        and its idle notification must not pay the wrap-up while the user is
        still speaking. One hold at a time: a newer voice turn takes it over.
        See ``TurnMixin._voice_turn_holds_owed_wrap_up``.
        """
        self._voice_turn_wrap_up_hold = turn_id

    def _release_voice_turn_wrap_up_hold(self, turn_id: str | None) -> None:
        """Voice turn ``turn_id`` ended (None: every turn): release its hold.

        Then settle the owed wrap-up in a task of its own: the turn's reply,
        if it had one, has returned (its completion paid it), and one that
        ended without a reply leaves nothing else to pay it. Also when the
        ending task is being cancelled: the transcript worker is cancelled on
        ASR errors, detaches and transport aborts too, with the offline
        session alive and idle (a torn-down one pays nothing, see
        ``_settle_owed_turn_wrap_up``). A hold another turn has taken over is
        left alone.
        """
        hold = getattr(self, "_voice_turn_wrap_up_hold", None)
        if hold is None or (turn_id is not None and hold != turn_id):
            return
        self._voice_turn_wrap_up_hold = None
        if not getattr(self, "_turn_wrap_up_owed", False):
            return
        settle = getattr(self, "_settle_owed_turn_wrap_up", None)
        fire_task = getattr(self, "_fire_task", None)
        if callable(settle) and callable(fire_task):
            fire_task(settle())

    def _abandon_core_voice_turn(
        self,
        turn_id: str | None = None,
        *,
        session_ref: object | None = None,
    ) -> None:
        self._release_voice_turn_wrap_up_hold(turn_id)
        turns = getattr(self, "_core_multimodal_turns", None)
        if turns is not None:
            if turn_id is None:
                for record in turns.values():
                    record.invalidated.set()
                turns.clear()
            else:
                record = turns.pop(turn_id, None)
                if record is not None:
                    record.invalidated.set()
        target_session = (
            session_ref if session_ref is not None else getattr(self, "session", None)
        )
        abandon = getattr(target_session, "abandon_external_voice_turn", None)
        if not callable(abandon):
            return
        try:
            abandon(turn_id)
        except Exception:
            logger.warning(
                "[%s] external ASR dispatch pause release failed",
                self.lanlan_name,
            )

    async def _abort_independent_asr(
        self,
        reason: str,
        *,
        still_current: Callable[[], bool] | None = None,
    ) -> None:
        """Abort the independent run and drop the audio that belonged to it.

        ``still_current`` is for callers that no longer hold the pipeline
        transition lock across this: ``self._asr_runtime.abort`` is an await,
        and a session restart or route replacement landing inside it installs
        a NEW route. Invalidating afterwards would then clear the successor's
        queued and hot-swap audio and drop its microphone input. Re-checked
        after the await for exactly that reason -- checking only on entry
        would leave the window this argument exists to close.
        """

        if still_current is not None and not still_current():
            return
        correction = self._current_wake_name_correction()
        keep_turns = await self._asr_runtime.abort(reason)
        if still_current is not None and not still_current():
            return
        if (
            correction is not None
            and self._wake_name_correction is correction
            and correction.turn_token in keep_turns
        ):
            # abort may advance audio generation before Core tears down the
            # activation. Preserve eligibility captured before that await.
            correction.preserved_final = True
        self._invalidate_voice_pcm_sync(reason, keep_turns=keep_turns)
        await self._voice_input_registry.wait_idle()

    async def _reset_native_audio_turn(
        self,
        reason: str,
        *,
        route_mode: str | None = None,
    ) -> None:
        """Discard the native provider's pending input audio after a PCM hole.

        A native turn is segmented by the provider's server VAD over one
        continuously appended input buffer, so microphone PCM dropped
        mid-utterance is invisible to it: speech from both sides of the hole
        gets concatenated into a single incorrect transcript. Clearing the
        server-side input buffer drops the pre-hole partial utterance
        instead -- the native-route equivalent of invalidating the whole
        candidate turn on the independent route. No-op for sessions without
        an input-buffer clear (text sessions, Gemini).
        """

        if (route_mode or self._asr_route_mode) != "native":
            return
        session_ref = getattr(self, "session", None)
        if getattr(session_ref, "_fatal_error_occurred", False):
            return
        clear_buffer = getattr(session_ref, "clear_audio_buffer", None)
        if not callable(clear_buffer):
            return
        try:
            await clear_buffer()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning(
                "[%s] native audio turn reset failed reason=%s",
                self.lanlan_name,
                reason,
            )

    async def _invalidate_interrupted_voice_turn(
        self,
        reason: str,
        *,
        abort: "asyncio.Future[None] | None" = None,
    ) -> None:
        """Invalidate whichever route owns a turn broken by dropped PCM.

        The independent abort runs first on purpose: its synchronous prefix
        bumps the audio generation, so a pre-hole frame still in flight in
        the worker fails its ingress-token check instead of being appended
        after the buffer clear. The clear must not simply await the abort to
        completion, though: the abort's first real suspension is a frontend
        status send, under exactly the congestion that caused the overflow.
        So the abort is scheduled, given one loop tick to run its prefix, and
        only re-joined at the end.

        ``abort`` lets a caller that dispatches this method with
        ``_fire_task`` create the abort task itself. That is load-bearing, not
        cosmetic: creating it inside this coroutine puts it one task-
        scheduling layer deeper than the caller, so the caller resumes before
        the abort's first step ever runs and the ordering above is silently
        lost (CodeRabbit). Callers that ``await`` this method directly can
        leave it None.
        """

        owns_abort = abort is None
        if abort is None:
            abort = asyncio.ensure_future(self._abort_independent_asr(reason))
        try:
            if owns_abort:
                await asyncio.sleep(0)
            await self._reset_native_audio_turn(reason)
        finally:
            await abort

    async def _suspend_independent_asr(self, reason: str) -> None:
        await self._asr_runtime.suspend(reason)
        self._invalidate_voice_pcm_sync(reason)
        await self._voice_input_registry.wait_idle()

    async def _close_independent_asr(
        self,
        *,
        next_route_mode: Literal["blocked"],
        preserve_hot_swap_audio: bool = False,
        operation_generation: int | None = None,
    ) -> None:
        self._ensure_asr_runtime_state()
        if operation_generation is None:
            operation_generation = self._begin_asr_route_operation()
        elif not self._asr_route_operation_matches(operation_generation):
            return
        del next_route_mode
        provider = self._independent_asr_provider
        omni_audio_bytes = self._omni_mic_audio_bytes
        self._set_microphone_route("blocked")
        if not preserve_hot_swap_audio:
            self._invalidate_voice_pcm_sync("independent_asr_close")
        else:
            self._voice_input_registry.invalidate_utterance(
                reason="independent_asr_close",
            )
        async def finish_close() -> None:
            async with self._voice_input_pipeline_transition_lock:
                if not self._asr_route_operation_matches(operation_generation):
                    return
                pipeline_cleanup = (
                    AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                        self,
                        nr_enabled=self._voice_input_noise_reduction_enabled,
                    )
                )
            self._independent_asr_provider = None
            self._independent_asr_route_key = None
            await self._voice_input_registry.wait_idle()
            # A successor start advances the route generation and installs its
            # own cancellation-safe close before its first suspension. Once
            # that happens, this retired operation must not re-read the shared
            # runtime and close the successor it no longer owns.
            if self._asr_route_operation_matches(operation_generation):
                await self._asr_runtime.close()
            await asyncio.shield(pipeline_cleanup)
            if omni_audio_bytes:
                logger.info(
                    "[%s] microphone route metrics provider=%s omni_mic_audio_bytes=%d",
                    self.lanlan_name,
                    provider or "blocked",
                    omni_audio_bytes,
                )

        close_cleanup = self._schedule_core_asr_cleanup(
            finish_close(),
            name="core-independent-asr-close",
        )
        # Original images in this speech window belong only to this route. Previously cleanup waited for the next
        # _begin_core_multimodal_turn; ending an episode with sharing active before speech
        # could retain eight full-size base64 images on the persistent character manager, and
        # next episode's ASR buffers mixed in old frames, displacing its own opening frames.
        # Route-identity boundaries end their lifecycle.
        #
        # Clear synchronously: no await from operation_generation check above to here,
        # and create_task has not yielded, so no identity recheck is needed. Provider/route_key
        # clearing, _asr_runtime.close(), pipeline shutdown, and metrics belong to main's
        # finish_close(), whose transition lock and operation_generation fence distinguish
        # successor turns on the same connection more precisely than duplicated checks here.
        self._prerecord_visual_frames = []
        self._latest_independent_visual_frame = None
        await asyncio.shield(close_cleanup)

    async def apply_voice_input_noise_reduction(self, enabled: bool) -> bool:
        """Make a mid-session noise-reduction toggle reach the live microphone.

        The settings endpoint used to update only
        ``OmniRealtimeClient._audio_processor``, but every microphone frame now
        passes through this Core-owned :class:`VoiceInputAudioPipeline` FIRST,
        and that pipeline is built once per session start. It also downsamples
        PC audio to 16 kHz, so the Omni processor downstream sees 16 kHz and
        skips RNNoise entirely -- and independent-ASR routes never reach the
        Omni processor at all. The toggle therefore did nothing at all until
        some later session rebuilt this pipeline, while the endpoint reported
        success (Codex P2).

        Replacing rather than mutating is deliberate and already the house
        pattern here: session start does exactly this when the persisted value
        differs, and the PCM ingress paths guard on
        ``self._voice_input_audio_pipeline is not pipeline_ref``, so frames
        in flight against the old processor are discarded instead of being
        mixed with the new one. A DSP stage being switched on or off mid-stream
        is precisely when dropping the in-flight frame is what you want.

        Returns True when the pipeline was actually rebuilt.
        """

        self._ensure_asr_runtime_state()
        nr_enabled = bool(enabled)
        transition_lock = getattr(
            self,
            "_voice_input_pipeline_transition_lock",
            None,
        )
        if transition_lock is None:
            transition_lock = asyncio.Lock()
            self._voice_input_pipeline_transition_lock = transition_lock

        async def transition() -> bool:
            async with transition_lock:
                if self._voice_input_audio_pipeline.nr_enabled == nr_enabled:
                    self._voice_input_noise_reduction_enabled = nr_enabled
                    return False
                pipeline_cleanup = (
                    AsrRuntimeMixin._replace_voice_input_audio_pipeline(
                        self,
                        nr_enabled=nr_enabled,
                    )
                )
                # Registry/PCM gates read this field as the installed contract,
                # never as intent. Keep the old value if construction fails.
                self._voice_input_noise_reduction_enabled = nr_enabled
            await asyncio.shield(pipeline_cleanup)
            return True

        transition_task = AsrRuntimeMixin._schedule_core_asr_cleanup(
            self,
            transition(),
            name="core-voice-input-pipeline-transition",
        )
        return await asyncio.shield(transition_task)

    async def _reconcile_independent_asr_after_core_change(self) -> None:
        self._ensure_asr_runtime_state()
        core_type = str(getattr(self, "core_api_type", "") or "").strip().lower()
        if core_type == self._independent_asr_route_key:
            # A same-provider hot swap can promote a fresh Realtime session
            # while the microphone route key remains unchanged. Reapply the
            # current abstract route so the replacement inherits the visual
            # delivery policy without restarting ASR or touching PCM routing.
            self._set_microphone_route(self._asr_route_mode)
            return
        await self._start_independent_asr_if_enabled(
            str(getattr(self, "input_mode", "audio") or "audio"),
            preserve_hot_swap_audio=True,
        )

    def _ensure_audio_stream_worker(self) -> None:
        task = self._audio_stream_worker_task
        if task is not None and not task.done():
            return
        self._audio_stream_worker_task = self._fire_task(
            self._audio_stream_worker_loop()
        )

    def _clear_audio_stream_queue(self, reason: str) -> None:
        dropped = 0
        while True:
            try:
                frame = self._audio_stream_queue.get_nowait()
                self._audio_stream_queue.task_done()
                self._complete_hot_swap_ingress_sequence(frame.ingress_sequence)
                dropped += 1
            except asyncio.QueueEmpty:
                break
        if dropped:
            self._audio_stream_dropped_total += dropped
            logger.info(
                "[%s] audio stream queue cleared reason=%s dropped=%d total_dropped=%d",
                self.lanlan_name,
                reason,
                dropped,
                self._audio_stream_dropped_total,
            )

    def _cancel_audio_stream_worker(self, reason: str) -> None:
        task = self._audio_stream_worker_task
        if task is None:
            return
        if task.done():
            self._audio_stream_worker_task = None
            return
        if task is asyncio.current_task():
            return
        task.cancel()
        self._audio_stream_worker_task = None
        logger.debug(
            "[%s] audio stream worker cancelled reason=%s",
            self.lanlan_name,
            reason,
        )

    async def _send_voice_control_status(
        self,
        message: str,
        *,
        progress: tuple[object, set[str]] | None = None,
        still_current: Callable[[], bool] | None = None,
    ) -> tuple[bool, bool]:
        """Send a mic control-plane status to the current AND voice sockets.

        ``self.websocket`` is the newest socket, which is not necessarily the
        one holding the hardware microphone: this PR deliberately supports a
        recorder superseded by a newer chat window. Lifecycle transitions,
        lease resync requests and blocked-route notices act on the microphone,
        so they must also reach its owner or the teardown never runs there.

        The extra delivery is getattr-guarded rather than folded into
        ``send_status``: that signature is doubled by a large number of focused
        tests, and narrow manager doubles do not carry the notify mixin at all.
        The returned pair records each plane independently so episode retries
        can skip a plane that already accepted this exact status.

        ``still_current`` is re-evaluated between the two planes. The display
        send is an await, and a microphone takeover completing inside it makes
        the voice-owner lookup below resolve the SUCCESSOR's socket -- which
        would hand the new active recorder a notice about the episode it just
        replaced. The post-send episode check at the call sites cannot help:
        it only withholds the ledger commit, and a delivered status cannot be
        retracted.
        """

        if progress is None:
            progress = (None, set())
        delivered_planes = progress[1]
        if "display_delivered" not in delivered_planes:
            if await self.send_status(message):
                delivered_planes.add("display_delivered")
        if "voice_owner_settled" in delivered_planes:
            return "display_delivered" in delivered_planes, True
        if still_current is not None and not still_current():
            # Do not settle the voice plane either: this episode is over, and
            # the caller drops its ledger rather than committing it.
            return "display_delivered" in delivered_planes, False
        voice_owner_resolver = getattr(self, "_voice_owner_socket", None)
        voice_owner_socket = (
            voice_owner_resolver() if callable(voice_owner_resolver) else None
        )
        send_to_voice_owner = getattr(self, "_send_to_voice_owner", None)
        if voice_owner_socket is None or not callable(send_to_voice_owner):
            delivered_planes.add("voice_owner_settled")
            return "display_delivered" in delivered_planes, True
        delivered_socket = await send_to_voice_owner(
            {"type": "status", "message": message}
        )
        if delivered_socket is voice_owner_socket:
            delivered_planes.add("voice_owner_settled")
        return (
            "display_delivered" in delivered_planes,
            "voice_owner_settled" in delivered_planes,
        )

    async def _maybe_signal_voice_lease_resync(self) -> None:
        """Nudge a client whose PCM is dropped only because no lease is set.

        Deliberate suppression (hard mute, focus suppression, game owner)
        must stay silent; only an unsynchronized lease or an installed
        ``none`` owner means the sender lost a lease it still believes it
        holds. One signal per connection and lease state keeps the channel
        quiet while every later lease change re-arms it.
        """

        async with self._asr_notification_lock:
            signal_state = self._voice_lease_resync_episode()
            if signal_state is None:
                self._voice_lease_resync_delivery_state = None
                return
            if signal_state == self._voice_lease_resync_signal_state:
                return
            progress = self._voice_lease_resync_delivery_state
            if progress is None or progress[0] != signal_state:
                progress = (signal_state, set())
                self._voice_lease_resync_delivery_state = progress
            await self._send_voice_control_status(
                still_current=(
                    lambda: self._voice_lease_resync_episode() == signal_state
                ),
                message=json.dumps(
                    {
                        "code": "VOICE_INPUT_LEASE_RESYNC_REQUIRED",
                        "details": {
                            "reason": (
                                "lease_unsynchronized"
                                if not signal_state[2]
                                else "owner_none"
                            ),
                        }
                    }
                ),
                progress=progress,
            )
            if self._voice_lease_resync_episode() != signal_state:
                return
            if {
                "display_delivered",
                "voice_owner_settled",
            }.issubset(progress[1]):
                self._voice_lease_resync_signal_state = signal_state
                self._voice_lease_resync_delivery_state = None

    def _voice_lease_resync_episode(
        self,
    ) -> tuple[str, int, bool, str, int] | None:
        if self._voice_lease_resync_suppressed:
            # The backend revoked this lease on purpose (fail-closed route, or
            # a text session took over). Asking the client to resync would make
            # a still-recording window re-send its snapshot and re-establish
            # exactly the lease we just dropped -- a revoke/resync ping-pong.
            # Deliberately not keyed on route == "blocked": blocked is also the
            # legitimate cold-start placeholder, where the signal IS wanted.
            return None
        if (
            self._voice_lease_hard_muted
            or self._voice_lease_focus_suppressed
            or self._voice_lease_owner == "game"
        ):
            return None
        if self._voice_lease_synchronized and self._voice_lease_owner != "none":
            return None
        return (
            self._voice_lease_connection_id,
            self._voice_lease_generation,
            self._voice_lease_synchronized,
            self._voice_lease_owner,
            self._microphone_route_generation,
        )

    async def _maybe_signal_blocked_text_mode_microphone(self) -> None:
        """Tell a client that is still recording into a text-mode session.

        The microphone lease belongs to the frontend and no session-lifecycle
        path resets it, while a text-mode session pins the route to
        ``blocked`` (``_start_independent_asr_if_enabled`` returns early for a
        non-audio ``input_mode``). A client that keeps uploading therefore has
        every frame accepted at ingress and dropped here. The current frontend
        stops the microphone itself on ``session_started(input_mode='text')``;
        this covers older and third-party clients, which would otherwise get
        no signal at all. One status per text-mode episode: the flag is
        cleared whenever the route leaves ``blocked``.
        """

        async with self._asr_notification_lock:
            signal_state = self._blocked_text_mode_microphone_episode()
            if signal_state is None:
                self._blocked_text_mode_microphone_delivery_state = None
                return
            if signal_state == self._blocked_text_mode_microphone_signal_state:
                return
            progress = self._blocked_text_mode_microphone_delivery_state
            if progress is None or progress[0] != signal_state:
                progress = (signal_state, set())
                self._blocked_text_mode_microphone_delivery_state = progress
            await self._send_voice_control_status(
                message=json.dumps(
                    {
                        "code": "VOICE_INPUT_BLOCKED_TEXT_SESSION",
                        "details": {"reason": "text_session_active"},
                    }
                ),
                progress=progress,
                still_current=(
                    lambda: self._blocked_text_mode_microphone_episode()
                    == signal_state
                ),
            )
            if self._blocked_text_mode_microphone_episode() != signal_state:
                return
            if {
                "display_delivered",
                "voice_owner_settled",
            }.issubset(progress[1]):
                self._blocked_text_mode_microphone_signal_state = signal_state
                self._blocked_text_mode_microphone_delivery_state = None

    def _blocked_text_mode_microphone_episode(
        self,
    ) -> tuple[int, str, int, int, object] | None:
        if (
            str(getattr(self, "input_mode", "audio") or "audio") != "text"
            or self._asr_route_mode != "blocked"
        ):
            return None
        return (
            self._asr_route_operation_generation,
            self._voice_lease_connection_id,
            self._voice_lease_generation,
            self._microphone_route_generation,
            getattr(self, "session", None),
        )

    def _note_queued_native_realtime_ingress_activity(
        self,
        frame: _QueuedMicFrame,
    ) -> None:
        """Expose one accepted 16 kHz Core-native frame to arbitration.

        Only the ordinary Core-owned native route publishes early. 48 kHz
        desktop PCM still waits for Core DSP and is classified by the existing
        realtime transport path, so this signal never bypasses preprocessing.
        """
        if (
            frame.source_rate_hz != 16_000
            or frame.audio_stream_epoch != self._audio_stream_epoch
            or frame.token != self._capture_native_ingress_token()
            or self._asr_route_mode != "native"
            or self._voice_lease_owner != "core"
            or not getattr(self, "is_active", False)
            or not self._voice_input_accepts_pcm()
            or self._voice_session_activation_required
            or self._voice_session_activation_degraded
            or self._voice_session_activation_factory is not None
            or getattr(self, "_active_session_interception_required", False)
            or getattr(self, "_active_session_interception_bridge", None) is not None
            or getattr(self, "_normal_capture_end_owner", None) is not None
            or self._voice_input_pipeline_failed
            or getattr(self, "_voice_input_pipeline_failure_token", None) is not None
            or getattr(self, "session_closed_by_server", False)
        ):
            return
        session = getattr(self, "session", None)
        if (
            not isinstance(session, _core_facade.OmniRealtimeClient)
            or getattr(session, "_fatal_error_occurred", False)
            or not callable(getattr(session, "stream_audio", None))
        ):
            return
        session.note_pcm16_ingress_activity(frame.pcm16)

    async def _enqueue_audio_stream_data(self, message: dict) -> None:
        self._ensure_asr_runtime_state()
        if self._normal_capture_end_owner is not None:
            return
        if (
            self._voice_session_activation_required
            and self._voice_session_activation_factory is None
        ):
            # Revoked/unavailable authority cannot collect input for a future
            # factory (or a later explicit disable) to adopt from this queue.
            return
        if (
            self._voice_input_pipeline_failed
            # The same latch the ingress worker checks, one step earlier.
            # Nothing below this line closes during the failure notice on a
            # NATIVE route: that route never reaches _abort_independent_asr,
            # so the voice PCM sync is never invalidated, and
            # _voice_input_accepts_pcm is lease-only -- it reads neither the
            # route mode nor this latch. So while a backpressured status send
            # holds the failure open, the client's PCM kept filling the
            # bounded queue, and overflowing it takes the QueueFull path,
            # which aborts the run all over again.
            or getattr(self, "_voice_input_pipeline_failure_token", None)
            is not None
        ):
            return
        if not self._voice_input_accepts_pcm():
            await self._maybe_signal_voice_lease_resync()
            return
        token = self._capture_ingress_token()
        activation_guarded = self._voice_session_activation_factory is not None
        ingress_sequence = self._reserve_hot_swap_ingress_sequence()
        sequence_owned = True
        try:
            frame = _QueuedMicFrame.from_message(
                message,
                token=token,
                audio_stream_epoch=self._audio_stream_epoch,
                ingress_sequence=ingress_sequence,
            )
        except ValueError:
            self._complete_hot_swap_ingress_sequence(ingress_sequence)
            logger.warning(
                "[%s] invalid microphone ingress frame route=%s",
                self.lanlan_name,
                self._asr_route_mode,
            )
            return
        self._voice_activation_pending_capture[ingress_sequence] = frame.received_at
        self._ensure_audio_stream_worker()
        try:
            self._audio_stream_queue.put_nowait(frame)
            sequence_owned = False
            self._note_queued_native_realtime_ingress_activity(frame)
        except asyncio.QueueFull:
            try:
                await asyncio.sleep(0)
                if not self._ingress_token_matches(frame.token):
                    # Activation authority is bound to the route that
                    # captured the PCM. QueueFull yields once, so a hot swap
                    # can replace that route before this retry; never rebind
                    # such a frame across either side of an activation
                    # factory transition.
                    if (
                        activation_guarded
                        or self._voice_session_activation_factory is not None
                    ):
                        self._audio_stream_dropped_total += 1
                        return
                    rebound = self._rebind_hot_swap_ingress_token(
                        frame.token,
                        audio_stream_epoch=frame.audio_stream_epoch,
                    )
                    if rebound is None:
                        return
                    frame = replace(frame, token=rebound)
                try:
                    self._audio_stream_queue.put_nowait(frame)
                    sequence_owned = False
                    self._note_queued_native_realtime_ingress_activity(frame)
                except asyncio.QueueFull:
                    self._clear_audio_stream_queue("ingress_backpressure")
                    self._audio_stream_dropped_total += 1
                    # Keep the slow provider teardown off the websocket
                    # receive path: run the abort as a tracked task and yield
                    # once so its synchronous prefix (the generation bumps and
                    # lifecycle invalidation ``IndependentAsrRuntime.abort``
                    # performs before its first await) still executes before
                    # this coroutine resumes and any later frame is accepted.
                    # The abort task is created HERE, not inside the
                    # wrapper: one extra scheduling layer would let this
                    # coroutine resume before the abort's synchronous prefix
                    # runs, breaking the ordering the comment above promises.
                    abort = self._fire_task(
                        self._abort_independent_asr("ingress_backpressure")
                    )
                    self._fire_task(
                        self._invalidate_interrupted_voice_turn(
                            "ingress_backpressure",
                            abort=abort,
                        )
                    )
                    await asyncio.sleep(0)
                    return
            finally:
                if sequence_owned:
                    self._complete_hot_swap_ingress_sequence(ingress_sequence)
        now = time.time()
        queued_duration_us = self._audio_stream_queue.duration_us
        if (
            queued_duration_us >= 1_500_000
            and now - self._last_audio_stream_backlog_log_time >= 2.0
        ):
            self._last_audio_stream_backlog_log_time = now
            logger.warning(
                "[%s] audio stream queue backlog qsize=%d duration_ms=%d "
                "max_duration_ms=%d total_dropped=%d",
                self.lanlan_name,
                self._audio_stream_queue.qsize(),
                queued_duration_us // 1_000,
                self._audio_stream_queue.capacity_us // 1_000,
                self._audio_stream_dropped_total,
            )

    async def _audio_stream_worker_loop(self) -> None:
        while True:
            frame = await self._audio_stream_queue.get()
            try:
                token = frame.token
                if not self._ingress_token_matches(token):
                    # Voice-session activation authority is tied to the
                    # capture route. Audio queued before a hot swap must not
                    # be rebound and used to authorize the replacement route.
                    if self._voice_session_activation_factory is not None:
                        self._audio_stream_dropped_total += 1
                        continue
                    rebound = self._rebind_hot_swap_ingress_token(
                        token,
                        audio_stream_epoch=frame.audio_stream_epoch,
                    )
                    if rebound is None:
                        self._audio_stream_dropped_total += 1
                        continue
                    token = rebound
                await self._process_microphone_stream_data(
                    frame.message,
                    ingress_token=token,
                    audio_stream_epoch=frame.audio_stream_epoch,
                    ingress_sequence=frame.ingress_sequence,
                    received_at=frame.received_at,
                    captured_at=frame.captured_at,
                    validated_pcm16=frame.pcm16,
                    validated_source_rate_hz=frame.source_rate_hz,
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.error(
                    "[%s] audio stream worker error: %s",
                    self.lanlan_name,
                    error,
                )
            finally:
                self._audio_stream_queue.task_done()
                self._complete_hot_swap_ingress_sequence(frame.ingress_sequence)

    def _reserve_hot_swap_ingress_sequence(self) -> int:
        self._hot_swap_ingress_sequence += 1
        sequence = self._hot_swap_ingress_sequence
        self._hot_swap_pending_sequences.add(sequence)
        self._voice_activation_pending_capture[sequence] = time.monotonic()
        self._hot_swap_sequence_progress.clear()
        return sequence

    def _complete_hot_swap_ingress_sequence(self, sequence: int) -> None:
        if sequence <= 0:
            return
        self._hot_swap_pending_sequences.discard(sequence)
        self._voice_activation_pending_capture.pop(sequence, None)
        self._hot_swap_sequence_progress.set()

    def _hot_swap_cutoff_complete(self, cutoff: int) -> bool:
        return not any(
            sequence <= cutoff for sequence in self._hot_swap_pending_sequences
        )

    def _rebind_hot_swap_ingress_token(
        self,
        token: VoiceIngressToken,
        *,
        audio_stream_epoch: int,
    ) -> VoiceIngressToken | None:
        if not (self.is_hot_swap_imminent or self.is_flushing_hot_swap_cache):
            return None
        current = self._capture_ingress_token()
        if (
            token.session_epoch != current.session_epoch
            or token.audio_generation != current.audio_generation
            or audio_stream_epoch != self._audio_stream_epoch
            or token.connection_id != current.connection_id
            or token.lease_generation != current.lease_generation
            or token.route_generation == current.route_generation
            or self._voice_lease_owner != "core"
            or not self._voice_input_accepts_pcm()
        ):
            return None
        return current

    async def _fail_voice_input_pipeline(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> None:
        """Commit the failure under the lock, notify and revoke outside it.

        The lock is shared with session start, independent-ASR close and the
        noise-reduction toggle, and the notify/revoke phase below ends in
        ``_fail_closed_voice_route`` -- which writes to the frontend socket.
        A backpressured client would otherwise hold every one of those
        recovery operations behind an unrelated write.

        What the lock still has to cover is the COMMIT: validating that this
        failure is the live state and stamping it, so two failures cannot both
        decide they own the route. Everything after that is fenced by the
        stamp instead, which is why it can leave the lock -- see
        ``_voice_input_pipeline_failure_token``.
        """

        async with self._voice_input_pipeline_transition_lock:
            committed = self._commit_voice_input_pipeline_failure(
                ingress_token=ingress_token,
                session_ref=session_ref,
                audio_epoch=audio_epoch,
                pipeline_ref=pipeline_ref,
            )
        if committed is None:
            return
        await self._finish_voice_input_pipeline_failure(committed)

    async def _fail_voice_input_pipeline_locked(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> None:
        """Caller already holds the transition lock; commit and finish here.

        Kept as the locked-caller entry point. The finish phase runs with the
        lock still held, so a caller that needs the whole failure serialized
        against its own pipeline work still gets that.
        """

        committed = self._commit_voice_input_pipeline_failure(
            ingress_token=ingress_token,
            session_ref=session_ref,
            audio_epoch=audio_epoch,
            pipeline_ref=pipeline_ref,
        )
        if committed is None:
            return
        await self._finish_voice_input_pipeline_failure(committed)

    def _commit_voice_input_pipeline_failure(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> _VoiceInputPipelineFailure | None:
        """Validate and stamp one pipeline failure. Synchronous on purpose.

        No await between the validation above and the writes below, so this
        whole step is atomic against the event loop and the lock only has to
        span the call itself.
        """

        if (
            self._voice_input_pipeline_failed
            or ingress_token != self._capture_ingress_token()
            or self.session is not session_ref
            or self._audio_stream_epoch != audio_epoch
            or self._voice_input_audio_pipeline is not pipeline_ref
            or not self.is_active
        ):
            return None
        source_session_epoch = ingress_token.session_epoch
        source_connection_id = ingress_token.connection_id
        source_lease_generation = ingress_token.lease_generation
        voice_transition_generation = self._voice_input_transition_generation
        route_operation_generation = self._asr_route_operation_generation
        source_session_ref = session_ref
        source_audio_epoch = audio_epoch
        source_route_mode = self._asr_route_mode
        self._voice_input_pipeline_failed = True
        # The commit's own identity. `_voice_input_pipeline_failed` says
        # "frames are being dropped right now" and ANY pipeline replacement
        # clears it -- including a noise-reduction toggle, which does not end
        # the blocked route or revoke anything. Testing that flag in the
        # predicate below is what made the notify/revoke phase unable to leave
        # the lock: a toggle landing in the middle cleared it, the predicate
        # went False, the revoke was skipped, and the route stayed blocked
        # with the lease never revoked (commit 94c26715). The token is cleared
        # by nothing except a NEWER commit, so the predicate can ask about
        # this failure instead of about the world.
        failure_token = object()
        self._voice_input_pipeline_failure_token = failure_token
        independent_route = source_route_mode == "independent"
        source_provider = (
            self._independent_asr_provider
            or self._independent_asr_route_key
            or "unknown"
        )
        self._set_microphone_route("blocked")
        self._clear_audio_stream_queue("audio_preprocessing_failed")
        self.hot_swap_audio_cache.clear()
        return _VoiceInputPipelineFailure(
            failure_token=failure_token,
            independent_route=independent_route,
            provider=source_provider,
            session_epoch=source_session_epoch,
            connection_id=source_connection_id,
            lease_generation=source_lease_generation,
            transition_generation=voice_transition_generation,
            route_operation_generation=route_operation_generation,
            session_ref=source_session_ref,
            audio_epoch=source_audio_epoch,
        )

    async def _finish_voice_input_pipeline_failure(
        self,
        failure: "_VoiceInputPipelineFailure",
    ) -> None:
        """Abort the ASR run, tell the client, revoke the lease.

        Runs outside the pipeline transition lock. Everything here is fenced
        on ``failure.failure_token`` instead, so a concurrent session restart
        or noise-reduction toggle is free to take the lock while a
        backpressured frontend socket is still absorbing the status send.
        """

        if failure.independent_route:
            await self._abort_independent_asr(
                "audio_preprocessing_failed",
                # This phase runs without the pipeline transition lock, so a
                # restart can install a newer route while the abort is in
                # flight; its audio is not this failure's to clear.
                still_current=lambda: self._asr_route_operation_matches(
                    failure.route_operation_generation
                ),
            )

        def preprocessing_failure_is_current() -> bool:
            # The route-operation generation is deliberately NOT repeated here:
            # _fail_closed_voice_route fences on it already, with the identical
            # comparison, and re-checks it after the status send too.
            #
            # The pipeline REF is not repeated either, for the same reason the
            # failure flag is not: a noise-reduction toggle replaces the
            # pipeline without ending the blocked route, and treating that as
            # "someone else owns this now" is precisely how the revoke went
            # missing. A start or a close does replace the pipeline and DOES
            # invalidate this failure -- both advance the route operation
            # generation, which _fail_closed_voice_route already checks.
            return not (
                self._voice_input_pipeline_failure_token
                is not failure.failure_token
                or self._voice_lease_connection_id != failure.connection_id
                or self._voice_lease_generation != failure.lease_generation
                or (
                    self._voice_input_transition_generation
                    != failure.transition_generation
                )
                or self._capture_ingress_token().session_epoch
                != failure.session_epoch
                or self.session is not failure.session_ref
                or self._audio_stream_epoch != failure.audio_epoch
                or not self.is_active
                or self._asr_route_mode != "blocked"
                or (
                    self._independent_asr_provider
                    or self._independent_asr_route_key
                    or "unknown"
                )
                != failure.provider
            )

        # Ingress backstop. _voice_input_pipeline_failed already drops frames,
        # but only after _enqueue_audio_stream_data has parsed and queued them:
        # _voice_input_accepts_pcm is lease-only and never consults the route.
        # The revoke lands strictly AFTER the status send -- revoking first
        # would clear the voice socket and leave the notice with no target.
        await self._fail_closed_voice_route(
            "audio_preprocessing_failed",
            operation_generation=failure.route_operation_generation,
            still_current=preprocessing_failure_is_current,
            status=AsrStatusEvent(
                code="ASR_AUDIO_PREPROCESSING_FAILED",
                provider=failure.provider,
                session_epoch=failure.session_epoch,
            ),
        )

    async def _process_microphone_stream_data(
        self,
        message: dict,
        *,
        ingress_token: VoiceIngressToken,
        audio_stream_epoch: int | None = None,
        ingress_sequence: int | None = None,
        received_at: float | None = None,
        captured_at: float | None = None,
        validated_pcm16: bytes | None = None,
        validated_source_rate_hz: int | None = None,
    ) -> None:
        audio_received_at = (
            float(received_at)
            if isinstance(received_at, (int, float)) and received_at >= 0
            else time.monotonic()
        )
        sequence_owned = ingress_sequence is None
        if ingress_sequence is None:
            ingress_sequence = self._reserve_hot_swap_ingress_sequence()
        self._voice_activation_pending_capture[ingress_sequence] = audio_received_at
        if audio_stream_epoch is None:
            audio_stream_epoch = self._audio_stream_epoch
        if (
            self._voice_input_pipeline_failed
            # The flag alone stopped being the whole answer once the notify
            # phase left the transition lock. ANY pipeline replacement clears
            # it -- a noise-reduction toggle included -- and a toggle can now
            # land while a backpressured status send is still in flight, i.e.
            # while this failure still owns a blocked route whose lease has
            # not been revoked yet. Frames would then be parsed, queued and
            # run through the replacement DSP until _route_microphone_audio
            # discards them, refilling the bounded queue and tripping ingress
            # backpressure during what must stay a fail-closed interval.
            # The token is cleared only when the route is live again.
            or getattr(self, "_voice_input_pipeline_failure_token", None)
            is not None
        ):
            if sequence_owned:
                self._complete_hot_swap_ingress_sequence(ingress_sequence)
            return
        if not self._ingress_token_matches(ingress_token):
            if self._voice_session_activation_factory is not None:
                if sequence_owned:
                    self._complete_hot_swap_ingress_sequence(ingress_sequence)
                return
            rebound = self._rebind_hot_swap_ingress_token(
                ingress_token,
                audio_stream_epoch=audio_stream_epoch,
            )
            if rebound is None:
                if sequence_owned:
                    self._complete_hot_swap_ingress_sequence(ingress_sequence)
                return
            ingress_token = rebound
        data = message.get("data")
        session_ref = self.session
        audio_epoch = audio_stream_epoch
        pipeline_ref = self._voice_input_audio_pipeline
        voice_owner = self._voice_lease_owner
        activation_generation = (
            self._capture_voice_session_activation_generation()
            if self._voice_session_activation_factory is not None
            else None
        )
        try:
            if validated_pcm16 is not None:
                if validated_source_rate_hz not in {16_000, 48_000}:
                    logger.error(
                        "Microphone input rejected: invalid prevalidated sample rate %r route=%s",
                        validated_source_rate_hz,
                        self._asr_route_mode,
                    )
                    return
                audio_bytes = validated_pcm16
                source_rate_hz = int(validated_source_rate_hz)
            else:
                if not isinstance(data, list):
                    logger.error(
                        "Microphone input rejected: expected a PCM sample list route=%s",
                        self._asr_route_mode,
                    )
                    return
                audio_bytes = struct.pack(f"<{len(data)}h", *data)
                declared_rate_hz = message.get("sample_rate_hz")
                if declared_rate_hz is None:
                    source_rate_hz = 48_000 if len(data) == 480 else 16_000
                elif declared_rate_hz in {16_000, 48_000}:
                    source_rate_hz = int(declared_rate_hz)
                else:
                    logger.error(
                        "Microphone input rejected: unsupported sample rate %r route=%s",
                        declared_rate_hz,
                        self._asr_route_mode,
                    )
                    return
            try:
                processed_frame = await pipeline_ref.process(
                    audio_bytes,
                    sample_rate_hz=source_rate_hz,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                await self._fail_voice_input_pipeline(
                    ingress_token=ingress_token,
                    session_ref=session_ref,
                    audio_epoch=audio_epoch,
                    pipeline_ref=pipeline_ref,
                )
                return
            if not processed_frame.pcm16:
                return
            audio_captured_at = (
                float(captured_at)
                if isinstance(captured_at, (int, float)) and captured_at > 0
                else time.time()
            )
            if (
                not self.is_active
                or self._audio_stream_epoch != audio_epoch
                or self._voice_lease_owner != voice_owner
                or not self._voice_input_accepts_pcm()
            ):
                return
            if not self._ingress_token_matches(ingress_token):
                if self._voice_session_activation_factory is not None:
                    return
                rebound = self._rebind_hot_swap_ingress_token(
                    ingress_token,
                    audio_stream_epoch=audio_epoch,
                )
                if rebound is None:
                    return
                ingress_token = rebound
            refs_changed = (
                self.session is not session_ref
                or self._voice_input_audio_pipeline is not pipeline_ref
            )
            activation_guarded = self._voice_session_activation_factory is not None
            self._last_microphone_dsp_context = (
                pipeline_ref, ingress_token, processed_frame.speech_probability,
                processed_frame.rnnoise_available, processed_frame.rnnoise_evidence,
                audio_captured_at,
            )
            if activation_guarded:
                # Keep local activity/idle decisions alive while the transport
                # writer is paused. There is only one PCM owner in this mode:
                # the activation queue, never the legacy hot-swap replay cache.
                if self._voice_input_audio_pipeline is not pipeline_ref:
                    return
                if self.session is not session_ref:
                    if (
                        activation_generation
                        != self._capture_voice_session_activation_generation()
                    ):
                        return
                await self._route_microphone_audio(
                    processed_frame.pcm16,
                    sample_rate_hz=processed_frame.sample_rate_hz,
                    speech_probability=processed_frame.speech_probability,
                    rnnoise_available=processed_frame.rnnoise_available,
                    rnnoise_evidence=processed_frame.rnnoise_evidence,
                    ingress_token=ingress_token,
                    received_at=audio_received_at,
                    captured_at=audio_captured_at,
                )
                return
            cache_for_hot_swap = False
            async with self.hot_swap_cache_lock:
                hot_swap_barrier = (
                    self.is_hot_swap_imminent or self.is_flushing_hot_swap_cache
                )
                if refs_changed and not hot_swap_barrier:
                    return
                if hot_swap_barrier:
                    cache_for_hot_swap = True
                    accepted = self.hot_swap_audio_cache.append(
                        _HotSwapAudioFrame(
                            pcm16=processed_frame.pcm16,
                            token=ingress_token,
                            speech_probability=processed_frame.speech_probability,
                            rnnoise_available=processed_frame.rnnoise_available,
                            rnnoise_evidence=processed_frame.rnnoise_evidence,
                            audio_stream_epoch=audio_epoch,
                            ingress_sequence=ingress_sequence,
                            received_at=audio_received_at,
                            captured_at=audio_captured_at,
                        )
                    )
            if cache_for_hot_swap:
                if not accepted:
                    # Weakest of the three sites: the hot-swap barrier is up, so
                    # self.session may still be the pre-swap session being torn
                    # down (clearing that buffer is a no-op) and the hole's real
                    # damage lands in the post-swap session, which the flush
                    # path below covers. Load-bearing only when the hot swap is
                    # aborted and the same session resumes.
                    await self._invalidate_interrupted_voice_turn(
                        "ingress_backpressure"
                    )
                return
            if not self._ingress_token_matches(ingress_token):
                return
            await self._route_microphone_audio(
                processed_frame.pcm16,
                sample_rate_hz=processed_frame.sample_rate_hz,
                speech_probability=processed_frame.speech_probability,
                rnnoise_available=processed_frame.rnnoise_available,
                rnnoise_evidence=processed_frame.rnnoise_evidence,
                ingress_token=ingress_token,
                received_at=audio_received_at,
                captured_at=audio_captured_at,
            )
        except struct.error:
            logger.error(
                "Microphone input rejected: invalid PCM samples route=%s",
                self._asr_route_mode,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error(
                "Microphone preprocessing or ASR routing failed route=%s",
                self._asr_route_mode,
            )
        finally:
            if sequence_owned:
                self._complete_hot_swap_ingress_sequence(ingress_sequence)

    async def _route_microphone_audio(
        self,
        pcm16: bytes,
        *,
        sample_rate_hz: int,
        speech_probability: float | None = None,
        rnnoise_available: bool | None = None,
        rnnoise_evidence: RnnoiseEvidence | None = None,
        ingress_token: VoiceIngressToken | None = None,
        received_at: float | None = None,
        captured_at: float | None = None,
    ) -> bool:
        if preview_isolation_registry.is_manager_isolated(self):
            return True
        if os.environ.get("NEKO_VOICE_REGRESSION_TRACE") == "1":
            self._voice_regression_trace_frames = (
                getattr(self, "_voice_regression_trace_frames", 0) + 1
            )
            if self._voice_regression_trace_frames % 100 == 0:
                logger.info(
                    "[%s] voice-regression-trace frames=%d route=%s "
                    "voice_factory=%s voice_required=%s independent=%s "
                    "session_closed=%s",
                    self.lanlan_name,
                    self._voice_regression_trace_frames,
                    self._asr_route_mode,
                    self._voice_session_activation_factory is not None,
                    self._voice_session_activation_required,
                    self._asr_route_mode == "independent",
                    bool(getattr(self, "session_closed_by_server", False)),
                )
        self._recover_interception_capture(self._capture_voice_session_activation_generation())
        if self._voice_session_activation_degraded:
            return True
        factory = self._voice_session_activation_factory
        if factory is None or getattr(factory, "enforce", True) is False:
            # Shadow is observational: use ordinary delivery without creating
            # an activation writer, protected prefix, or replay retry policy.
            if factory is None and self._voice_session_activation_required:
                # Requested protection without a usable authority is a
                # deliberate fail-closed state.  Consuming the local frame here
                # prevents both native and independent-ASR downstream sends.
                return True
            if (
                self._asr_route_mode == "native"
                and getattr(self, "session_closed_by_server", False)
            ):
                generation = self._capture_voice_session_activation_generation()
                idle_identity = getattr(
                    self,
                    "_native_activation_idle_reconnect_identity",
                    None,
                )
                token = ingress_token or self._capture_native_ingress_token()
                if idle_identity is not None and idle_identity[0] == generation:
                    reconnected = (
                        await self._reconnect_native_voice_session_for_activation(
                            generation,
                            token,
                        )
                    )
                    if (
                        not reconnected
                        or self._voice_session_activation_factory is not factory
                        or self._capture_voice_session_activation_generation()
                        != generation
                    ):
                        return True
            await self._route_microphone_audio_unfiltered(
                pcm16,
                sample_rate_hz=sample_rate_hz,
                speech_probability=speech_probability,
                rnnoise_available=rnnoise_available,
                rnnoise_evidence=rnnoise_evidence,
                ingress_token=ingress_token,
                captured_at=captured_at,
            )
            return True

        expected_noise_reduction = getattr(
            factory,
            "noise_reduction_enabled",
            None,
        )
        if (
            expected_noise_reduction is not None
            and self._voice_input_noise_reduction_enabled
            is not expected_noise_reduction
        ):
            # A factory may be installed while an inactive manager still has
            # its construction-time pipeline.  Session start/settings owns the
            # DSP write; until that exact contract lands, both ASR routes stay
            # closed and no candidate/replay runtime is created.
            return True

        if expected_noise_reduction is True and rnnoise_available is not True:
            # The configured flag alone cannot prove that native RNNoise ran.
            # Revoke even an active/in-flight verifier before accepting fallback
            # PCM into a profile enrolled in the denoised domain. Explicit
            # retry/factory replacement owns recovery from this degraded state.
            self._voice_session_activation_degraded = True
            runtime = self._voice_session_activation_runtime
            identity = self._voice_activation_native_output_identity
            if (
                self._asr_route_mode == "native"
                and runtime is not None
                and runtime.output_inflight
                and identity is not None
                and identity[0] == self._capture_voice_session_activation_generation()
            ):
                # Invalidation cancels the writer and clears its identity. Fence
                # the captured connection first: disabling activation must not
                # append ordinary PCM to an unsettled native utterance.
                self._retire_native_voice_activation_session(
                    identity[1], connection_generation=identity[2],
                )
            self._invalidate_voice_pcm_sync("audio_processing_unavailable")
            generation = self._capture_voice_session_activation_generation()
            decision = ActivationDecision(
                ActivationState.UNAVAILABLE, "audio_processing_unavailable",
            )
            self._voice_session_activation_status = (
                generation, decision.state, decision.reason,
            )
            self._voice_session_activation_status_revision += 1
            AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                self._send_voice_session_activation_status(
                    generation, decision,
                    self._voice_session_activation_status_revision,
                ),
                name="voice-session-activation-dsp-unavailable",
            )
            return True

        async with self._voice_session_activation_lock:
            if (
                self._voice_session_activation_degraded
                or factory is not self._voice_session_activation_factory
            ):
                return True
            generation = self._capture_voice_session_activation_generation()
            runtime = self._voice_session_activation_runtime
            if runtime is None or runtime.generation != generation:
                if runtime is not None:
                    AsrRuntimeMixin._schedule_core_asr_cleanup(
                        self,
                        runtime.close(),
                        name="voice-session-activation-generation-retire",
                    )

                self._voice_activation_bound_session = getattr(self, "session", None)
                self._voice_activation_session_anchor = id(self._voice_activation_bound_session)
                generation = self._capture_voice_session_activation_generation()

                async def output(frame: AudioFrame) -> OutputCommit:
                    return await self._route_voice_session_activation_output(
                        frame,
                        generation,
                    )

                try:
                    runtime = factory.create(
                        generation,
                        output,
                        status_callback=lambda decision: (
                            self._on_voice_session_activation_status(
                                generation,
                                decision,
                            )
                        ),
                    )
                except Exception:
                    self._voice_session_activation_degraded = True
                    logger.warning(
                        "[%s] voice-session activation runtime creation failed",
                        self.lanlan_name,
                    )
                    decision = ActivationDecision(
                        ActivationState.UNAVAILABLE,
                        "runtime_creation_failed",
                    )
                    self._voice_session_activation_status = (
                        generation,
                        decision.state,
                        decision.reason,
                    )
                    self._voice_session_activation_status_revision += 1
                    AsrRuntimeMixin._schedule_core_asr_cleanup(
                        self,
                        self._send_voice_session_activation_status(
                            generation,
                            decision,
                            self._voice_session_activation_status_revision,
                        ),
                        name="voice-session-activation-runtime-unavailable",
                    )
                    return True
                self._voice_session_activation_runtime = runtime
                set_progress = getattr(runtime, "set_capture_progress_provider", None)
                if callable(set_progress):
                    set_progress(self._voice_activation_capture_watermark)
                self._voice_session_activation_sequence = 0
                self._voice_session_activation_sample_cursor = 0
                AsrRuntimeMixin._schedule_core_asr_cleanup(
                    self,
                    self._prepare_voice_session_activation_runtime(runtime, generation),
                    name="voice-session-activation-prepare",
                )

            sample_count = len(pcm16) // 2
            sequence = self._voice_session_activation_sequence
            sample_start = self._voice_session_activation_sample_cursor
            self._voice_session_activation_sequence += 1
            self._voice_session_activation_sample_cursor += sample_count
            frame = AudioFrame(
                sequence=sequence,
                sample_start=sample_start,
                sample_end=sample_start + sample_count,
                captured_at=(
                    float(received_at)
                    if isinstance(received_at, (int, float)) and received_at >= 0
                    else time.monotonic()
                ),
                sample_rate=sample_rate_hz,
                pcm=pcm16,
                generation=generation,
                context=VoiceSessionActivationRouteContext(
                    speech_probability=speech_probability,
                    rnnoise_available=rnnoise_available,
                    rnnoise_evidence=rnnoise_evidence,
                    ingress_token=ingress_token,
                    captured_at=captured_at,
                ),
            )
            await runtime.feed(
                frame,
                voice_activity=self._voice_session_activation_has_speech(
                    pcm16,
                    speech_probability=speech_probability,
                    rnnoise_available=rnnoise_available,
                    rnnoise_evidence=rnnoise_evidence,
                ),
            )
        return True

    async def _route_voice_session_activation_output(
        self,
        frame: AudioFrame,
        generation: ActivationGeneration,
    ) -> OutputCommit:
        if (
            preview_isolation_registry.is_manager_isolated(self)
            or frame.generation != generation
            or self._capture_voice_session_activation_generation() != generation
        ):
            return OutputCommit.NOT_SENT
        self._recover_interception_capture(generation)
        if (self._interception_capture_is_terminal(generation)
                or self._voice_session_activation_degraded):
            return OutputCommit.NOT_SENT
        context = frame.context
        if not isinstance(context, VoiceSessionActivationRouteContext):
            return OutputCommit.NOT_SENT
        ticket = self._voice_activation_handoff
        if ticket is not None and ticket.settled:
            return OutputCommit.NOT_SENT
        interception_bridge = self._active_session_interception_bridge
        output_identity = self._capture_core_asr_operation_identity()
        delivery_revision = self._voice_activation_delivery_revision
        interception_result = await self._intercept_active_session_frame(
            frame,
            generation,
            context,
        )
        if interception_result is not None and interception_result.events:
            # The batch has already left its model owner. The event sink must
            # settle its exact intervals even when authority changed during
            # extraction; returning NOT_SENT here would replay original PCM.
            return await self._route_interception_events(
                interception_result, generation, context, interception_bridge,
            )
        if (
            self._capture_voice_session_activation_generation() != generation
            or self._active_session_interception_bridge is not interception_bridge
            or not self._core_asr_operation_identity_matches(output_identity)
            or self._voice_activation_delivery_revision != delivery_revision
        ):
            return OutputCommit.NOT_SENT
        if (interception_result is not None
                and interception_result.decision is InterceptionDecision.UNAVAILABLE):
            # A model failure terminates this capture. LOCAL_ACCEPTED would
            # hide it and permit the same source axis to be rebuilt implicitly.
            decision = ActivationDecision(
                ActivationState.UNAVAILABLE,
                f"interception_unavailable:{interception_result.reason}",
            )
            owns_degraded = not self._voice_session_activation_degraded
            self._voice_session_activation_degraded = True
            if owns_degraded:
                self._interception_degraded_generation = generation
            self._interception_failure_generation = generation
            self._voice_activation_delivery_revision += 1
            self._voice_session_activation_status = (generation, decision.state, decision.reason)
            self._voice_session_activation_status_revision += 1
            AsrRuntimeMixin._schedule_core_asr_cleanup(
                self, self._send_voice_session_activation_status(
                    generation, decision, self._voice_session_activation_status_revision,
                ), name="voice-session-interception-unavailable",
            )
            return OutputCommit.UNKNOWN
        filtered_pcm = (
            interception_result.pcm16
            if interception_result is not None and interception_result.decision is InterceptionDecision.KEEP
            else None
        )
        if filtered_pcm is None:
            # The local interception owner consumed this original input.  A
            # pending interval is retained there; a terminal gap is discarded
            # there. NOT_SENT would make activation retry the same frame and
            # break the sample axis, so acknowledge only local consumption.
            return (
                OutputCommit.NOT_SENT
                if interception_bridge is None
                else OutputCommit.LOCAL_ACCEPTED
            )
        prefix = None
        if self._asr_route_mode == "independent":
            ingress = context.ingress_token or self._capture_ingress_token()
            batch = getattr(self, "_voice_activation_delivery_batch", 0)
            entry = getattr(self, "_voice_activation_delivery_prefix", None)
            if (
                entry is None
                or entry[:2] != (generation, batch)
                or entry[2].ingress != ingress
            ):
                prefix = PreserveUnsentPrefix(
                    ingress=ingress,
                    batch_id=(
                        f"activation-{generation.microphone}-{generation.route}-"
                        f"{generation.profile}-{generation.permission}-{batch}-"
                        f"{frame.sequence}"
                    ),
                    start_sequence=frame.sequence,
                )
                self._voice_activation_delivery_prefix = (generation, batch, prefix)
            else:
                prefix = entry[2]
        if (
            self._asr_route_mode == "native"
            and getattr(self, "session_closed_by_server", False)
            and not await self._reconnect_native_voice_session_for_activation(
                generation,
                context.ingress_token,
            )
        ):
            return OutputCommit.NOT_SENT
        if self._asr_route_mode == "native":
            # The activation sink has one writer. Retain its actual transport
            # identity through completion/cancellation and backlog overflow;
            # a later status callback must never sample a successor connection.
            # Capture after the supported idle reconnect, before the send await.
            source = self.session
            self._voice_activation_native_output_identity = (
                (generation, source, getattr(source, "_connection_generation", None))
                if source is not None
                else None
            )
        committed = await self._route_microphone_audio_unfiltered(
            filtered_pcm,
            sample_rate_hz=frame.sample_rate,
            speech_probability=context.speech_probability,
            rnnoise_available=context.rnnoise_available,
            rnnoise_evidence=context.rnnoise_evidence,
            ingress_token=context.ingress_token,
            captured_at=context.captured_at,
            preserve_prefix=prefix,
            require_output_commit=True,
            interception_bridge=interception_bridge,
        )
        if (
            self._capture_voice_session_activation_generation() != generation
            or self._voice_activation_delivery_revision != delivery_revision
        ):
            return (
                OutputCommit.UNKNOWN
                if committed is not OutputCommit.NOT_SENT
                else committed
            )
        return committed

    @property
    def _voice_session_activation_degraded(self) -> bool:
        return self._voice_session_activation_degraded_value

    @_voice_session_activation_degraded.setter
    def _voice_session_activation_degraded(self, degraded: bool) -> None:
        # Every existing writer, including readiness control, owns its own
        # update. An old interception failure may not undo that later update.
        self._voice_session_activation_degraded_value = degraded
        self._interception_degraded_generation = None

    def _recover_interception_capture(self, generation: ActivationGeneration) -> None:
        failed = self._interception_failure_generation
        if (failed is None or failed == generation
                or self._capture_voice_session_activation_generation() != generation):
            return
        self._interception_failure_generation = None
        if self._interception_degraded_generation == failed:
            self._voice_session_activation_degraded = False

    def _interception_capture_is_terminal(self, generation: ActivationGeneration) -> bool:
        failed = self._interception_failure_generation
        return failed is not None and failed == generation

    async def _route_interception_events(
        self, result: InterceptionResult, generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
        bridge: ActiveSessionInterceptionBridge,
    ) -> OutputCommit:
        """Deliver ordered intervals once, retaining their true delivery owner."""
        callback = bridge.delivery_callback(
            result, generation=generation, ingress_token=context.ingress_token,
        )
        operation = self._capture_core_asr_operation_identity()
        revision = self._voice_activation_delivery_revision
        output_state = self._interception_output_state
        owner = (bridge, generation)

        def current() -> bool:
            return bool(
                self._active_session_interception_bridge is bridge
                and self._capture_voice_session_activation_generation() == generation
                and self._interception_failure_generation != generation
                and not self._voice_session_activation_degraded
                and self._core_asr_operation_identity_matches(operation)
                and self._voice_activation_delivery_revision == revision
            )

        remaining = list(result.events)
        try:
            if self._asr_route_mode != "independent":
                return OutputCommit.UNKNOWN
            for event in result.events:
                def report(stage, event=event):
                    callback(InterceptionDeliveryReceipt(event, stage, time.monotonic()))

                if not current() or not output_state.accept_event(owner, event):
                    notify_delivery_observers((lambda: report(InterceptionDeliveryStage.NOT_SENT),),
                                              context="interception stale output")
                    return OutputCommit.UNKNOWN
                if notify_delivery_observers((lambda: report(InterceptionDeliveryStage.LOCAL_ACCEPTED),),
                                             context="interception admission") is not None:
                    return OutputCommit.UNKNOWN
                remaining.pop(0)
                if event.kind is InterceptionOutputKind.AUDIO:
                    tag = AudioDeliveryTag(event.end_sample - event.start_sample, report)
                    spans = (AudioDeliverySpan(tag, 0, tag.sample_count),)
                    try:
                        committed = await self._route_microphone_audio_unfiltered(
                            event.pcm16, sample_rate_hz=event.sample_rate_hz,
                            speech_probability=context.speech_probability,
                            rnnoise_available=context.rnnoise_available,
                            rnnoise_evidence=context.rnnoise_evidence,
                            ingress_token=context.ingress_token, captured_at=context.captured_at,
                            require_output_commit=True, interception_bridge=bridge,
                            delivery=tag,
                        )
                    except BaseException:
                        observe_delivery_spans(spans, InterceptionDeliveryStage.UNKNOWN,
                                               context="interception output failure")
                        raise
                    if committed is OutputCommit.NOT_SENT:
                        observe_delivery_spans(spans, InterceptionDeliveryStage.NOT_SENT,
                                               context="interception output refusal")
                        # The original frame was already consumed by interception;
                        # NOT_SENT here would retry it and duplicate the sample axis.
                        return OutputCommit.UNKNOWN
                    if committed is OutputCommit.UNKNOWN or not current():
                        observe_delivery_spans(spans, InterceptionDeliveryStage.UNKNOWN,
                                               context="interception output uncertainty")
                        return OutputCommit.UNKNOWN
                    output_state.mark_audio_accepted(owner)
                else:
                    if output_state.has_open_segment(owner):
                        if self._asr_route_mode != "independent":
                            notify_delivery_observers((lambda: report(InterceptionDeliveryStage.NOT_SENT),),
                                                      context="interception boundary refusal")
                            # Native providers without an explicit, proven boundary
                            # cannot safely append audio across an interception hole.
                            await bridge.retire("interception_native_boundary_unsupported")
                            return OutputCommit.UNKNOWN
                        try:
                            await self._asr_runtime.discontinue_input(
                                ingress_token=context.ingress_token or self._capture_ingress_token(),
                                deadline=asyncio.get_running_loop().time() + 1.0,
                            )
                        except asyncio.CancelledError:
                            notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                      context="interception boundary cancellation")
                            raise
                        except Exception:
                            notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                      context="interception boundary failure")
                            await bridge.retire("interception_segment_boundary_failed")
                            return OutputCommit.UNKNOWN
                        if not current():
                            notify_delivery_observers((lambda: report(InterceptionDeliveryStage.UNKNOWN),),
                                                      context="interception stale boundary")
                            return OutputCommit.UNKNOWN
                        output_state.mark_boundary_applied(owner)
                    # A control boundary is locally applied; never pretend that a
                    # provider confirmed a PCM item or invented silence.
                    if notify_delivery_observers((lambda: report(InterceptionDeliveryStage.QUEUED),),
                                                 context="interception boundary admission") is not None:
                        return OutputCommit.UNKNOWN
        finally:
            # These intervals were handed out by the original interception
            # owner but never attempted downstream. Settle that exact batch,
            # even if cancellation or authority replacement stopped its prefix.
            notify_delivery_observers((
                lambda unsent=unsent: callback(InterceptionDeliveryReceipt(
                        unsent, InterceptionDeliveryStage.NOT_SENT, time.monotonic(),
                    ))
                for unsent in remaining if unsent.kind is InterceptionOutputKind.AUDIO
            ), context="interception remaining output")
        return OutputCommit.LOCAL_ACCEPTED

    async def finish_active_session_interception(
        self, *, generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
    ) -> OutputCommit:
        """Explicit normal capture end, before permission/route revocation.

        The caller first stops capture and drains the activation writer. Mute,
        cancellation and authority replacement use immediate retirement instead.
        """
        bridge = self._active_session_interception_bridge
        if (bridge is None or self._capture_voice_session_activation_generation() != generation
                or self._voice_session_activation_degraded):
            return OutputCommit.NOT_SENT
        result = await bridge.finish(generation=generation, ingress_token=context.ingress_token)
        if result.events:
            return await self._route_interception_events(result, generation, context, bridge)
        if (self._active_session_interception_bridge is not bridge
                or self._capture_voice_session_activation_generation() != generation):
            return OutputCommit.UNKNOWN
        if result.decision is InterceptionDecision.DROP and result.reason == "capture_finished":
            return OutputCommit.LOCAL_ACCEPTED
        return OutputCommit.UNKNOWN

    async def _finish_normal_microphone_capture(self) -> bool:
        """Drain the real stop control before a following lease/pause revokes it."""
        bridge = self._active_session_interception_bridge
        if bridge is None:
            return True
        if self._normal_capture_end_owner is not None:
            return False
        owner = object()
        self._normal_capture_end_owner = owner
        generation = self._capture_voice_session_activation_generation()
        ingress = self._capture_ingress_token()
        operation = self._capture_core_asr_operation_identity()
        deadline = asyncio.get_running_loop().time() + 2.0

        def current() -> bool:
            return bool(
                self._normal_capture_end_owner is owner
                and self._active_session_interception_bridge is bridge
                and self._capture_voice_session_activation_generation() == generation
                and self._core_asr_operation_identity_matches(operation)
            )

        activation = None
        succeeded = False
        try:
            async with asyncio.timeout_at(deadline):
                await self._audio_stream_queue.join()
                if not current():
                    return False
                latest = self._last_microphone_dsp_context
                if latest is None or latest[1] != ingress:
                    return False
                pipeline, _, probability, rnnoise, evidence, captured = latest
                if pipeline is not self._voice_input_audio_pipeline:
                    return False
                tail = await pipeline.finalize_stream()
                if not current():
                    return False
                if tail:
                    await self._route_microphone_audio(
                        tail, sample_rate_hz=16_000, speech_probability=probability,
                        rnnoise_available=rnnoise, rnnoise_evidence=evidence,
                        ingress_token=ingress, captured_at=captured,
                    )
                activation = self._voice_session_activation_runtime
                if activation is None or not current():
                    return False
                # Capture is now fenced, so this bounded join cannot be extended
                # by new microphone frames. It includes first-activation replay.
                while (activation.output_inflight or activation.pending_output_bytes
                       or activation.verification_inflight):
                    await asyncio.sleep(0.005)
                    if not current() or self._voice_session_activation_runtime is not activation:
                        return False
                if not await activation.pause_output(owner, deadline=deadline) or not current():
                    return False
                committed = await self.finish_active_session_interception(
                    generation=generation,
                    context=VoiceSessionActivationRouteContext(
                        probability, rnnoise, evidence, ingress, captured,
                    ),
                )
                if committed not in {OutputCommit.LOCAL_ACCEPTED, OutputCommit.TRANSPORT_WRITTEN}:
                    return False
                if self._asr_route_mode == "independent":
                    await self._asr_runtime.wait_input_settled(ingress_token=ingress, deadline=deadline)
                succeeded = current()
                return succeeded
        except asyncio.CancelledError:
            if current():
                await bridge.retire("normal_capture_end_cancelled")
            raise
        except Exception:
            return False
        finally:
            # A normal stop never reopens capture. The subsequent lease change
            # owns cleanup; a failed end is explicitly fail closed here.
            if current() and activation is not None:
                await activation.fail_output(owner, "capture_ended")
            if current() and not succeeded:
                await bridge.retire("normal_capture_end_failed")

    async def _reconnect_native_voice_session_for_activation(
        self,
        generation: ActivationGeneration,
        ingress_token: VoiceIngressToken | None,
    ) -> bool:
        """Reconnect one idle native Provider before authorized replay.

        The idle marker is installed only by the classified lifecycle callback.
        Ordinary disconnects remain fail-closed. The activation writer is the
        sole caller, while the Core session-swap lock excludes replacement of
        the same Provider during the in-place reconnect.
        """

        session_ref = getattr(self, "session", None)
        token = ingress_token or self._capture_native_ingress_token()
        idle_identity = getattr(
            self,
            "_native_activation_idle_reconnect_identity",
            None,
        )

        def operation_is_current(*, require_idle_generation: bool = True) -> bool:
            if not (
                self._capture_voice_session_activation_generation() == generation
                and self.session is session_ref
                and self._asr_route_mode == "native"
                and token == self._capture_native_ingress_token()
                and self._voice_lease_owner == "core"
                and self._voice_input_accepts_pcm()
            ):
                return False
            if not require_idle_generation:
                return True
            return bool(
                idle_identity
                == (
                    generation,
                    getattr(session_ref, "_connection_generation", None),
                )
                and getattr(self, "session_closed_by_server", False)
            )

        connect = getattr(session_ref, "connect", None)
        restart_listener = getattr(
            self,
            "_restart_message_handler_after_session_reconnect",
            None,
        )
        if (
            session_ref is None
            or not callable(connect)
            or not callable(restart_listener)
            or not operation_is_current()
        ):
            return False

        session_swap_lock = self._core_voice_session_swap_lock
        try:
            await asyncio.wait_for(
                session_swap_lock.acquire(),
                timeout=self._core_voice_session_swap_barrier_timeout_s,
            )
        except asyncio.TimeoutError:
            logger.warning(
                "[%s] native activation reconnect timed out waiting for the "
                "Core session barrier",
                self.lanlan_name,
            )
            return False

        try:
            if not operation_is_current():
                return False

            # The idle callback runs inside the old receive loop. It returns
            # before OmniRealtimeClient closes that socket, so wait for the
            # loop to finish its own bounded close before attaching a successor.
            previous_listener = getattr(self, "message_handler_task", None)
            if (
                previous_listener is not None
                and previous_listener is not asyncio.current_task()
                and not previous_listener.done()
            ):
                done, _pending = await asyncio.wait(
                    {previous_listener},
                    timeout=getattr(
                        self,
                        "_core_voice_listener_cancel_timeout_s",
                        2.0,
                    ),
                )
                if not done or not operation_is_current():
                    return False

            try:
                await asyncio.wait_for(
                    connect(
                        str(getattr(session_ref, "instructions", "") or ""),
                        native_audio=True,
                    ),
                    timeout=getattr(
                        self,
                        "_native_activation_reconnect_timeout_s",
                        10.0,
                    ),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    "[%s] native activation reconnect failed: %s",
                    self.lanlan_name,
                    exc,
                )
                if operation_is_current(require_idle_generation=False):
                    close = getattr(session_ref, "close", None)
                    if callable(close):
                        try:
                            await asyncio.wait_for(
                                close(),
                                timeout=getattr(
                                    self,
                                    "_core_voice_listener_cancel_timeout_s",
                                    2.0,
                                ),
                            )
                        except Exception:
                            pass
                    self.session_closed_by_server = True
                    self._native_activation_idle_reconnect_identity = (
                        generation,
                        getattr(session_ref, "_connection_generation", None),
                    )
                return False

            if not operation_is_current(require_idle_generation=False):
                return False

            # Lower the old idle latch before the replacement listener can
            # publish a newer disconnect. A newer callback will install its own
            # generation-stamped marker and raise the latch again.
            if (
                getattr(self, "_native_activation_idle_reconnect_identity", None)
                == idle_identity
            ):
                self._native_activation_idle_reconnect_identity = None
            self.session_closed_by_server = False
            if not await restart_listener(session_ref):
                if operation_is_current(require_idle_generation=False):
                    self.session_closed_by_server = True
                    self._native_activation_idle_reconnect_identity = (
                        generation,
                        getattr(session_ref, "_connection_generation", None),
                    )
                return False
            return operation_is_current(require_idle_generation=False)
        finally:
            session_swap_lock.release()

    @staticmethod
    def _voice_session_activation_has_speech(
        pcm16: bytes,
        *,
        speech_probability: float | None,
        rnnoise_available: bool | None = None,
        rnnoise_evidence: RnnoiseEvidence | None = None,
    ) -> bool:
        probability_is_authoritative = True
        if rnnoise_available is False:
            probability_is_authoritative = False
        if rnnoise_evidence is not None and (
            rnnoise_evidence.available and rnnoise_evidence.frame_count <= 0
        ):
            probability_is_authoritative = False
        if probability_is_authoritative and isinstance(
            speech_probability, (int, float)
        ) and math.isfinite(float(speech_probability)):
            return float(speech_probability) >= 0.5
        samples = memoryview(pcm16).cast("h")
        if not samples:
            return False
        energy = sum(int(sample) * int(sample) for sample in samples) / len(samples)
        return energy >= (0.008 * 32768.0) ** 2

    async def _route_microphone_audio_unfiltered(
        self,
        pcm16: bytes,
        *,
        sample_rate_hz: int,
        speech_probability: float | None = None,
        rnnoise_available: bool | None = None,
        rnnoise_evidence: RnnoiseEvidence | None = None,
        ingress_token: VoiceIngressToken | None = None,
        captured_at: float | None = None,
        preserve_prefix: PreserveUnsentPrefix | None = None,
        require_output_commit: bool = False,
        interception_bridge: ActiveSessionInterceptionBridge | None = None,
        delivery: AudioDeliveryTag | None = None,
    ) -> OutputCommit:
        if self._active_session_interception_required or self._active_session_interception_bridge is not None:
            # Only the authorized ACTIVE output callback carries the current
            # bridge identity.  Factory preparation failure, a disabled
            # activation writer or an old callback cannot reach the ordinary
            # raw outlet while interception is requested.
            if (
                interception_bridge is None
                or interception_bridge is not self._active_session_interception_bridge
            ):
                return OutputCommit.NOT_SENT
        route_mode = self._asr_route_mode
        if not self._voice_input_accepts_pcm():
            return OutputCommit.NOT_SENT
        if route_mode == "native":
            if getattr(self, "session_closed_by_server", False):
                return OutputCommit.NOT_SENT
            token = ingress_token or self._capture_native_ingress_token()
            session_ref = self.session
            connection_generation = getattr(session_ref, "_connection_generation", None)

            def native_send_is_current() -> bool:
                return bool(
                    self.session is session_ref
                    and getattr(session_ref, "_connection_generation", None)
                    == connection_generation
                    and self._asr_route_mode == "native"
                    and token == self._capture_native_ingress_token()
                    and self._voice_lease_owner == "core"
                    and self._voice_input_accepts_pcm()
                )

            if not native_send_is_current():
                return OutputCommit.NOT_SENT
            stream_audio = getattr(session_ref, "stream_audio", None)
            if not callable(stream_audio):
                return OutputCommit.NOT_SENT
            if getattr(session_ref, "_fatal_error_occurred", False):
                # After an Omni fatal error (1011 / response timeout) the
                # session is doomed; stop feeding it microphone PCM, with
                # rate-limited logging (parity with the legacy streaming.py
                # audio-branch guard).
                now = time.monotonic()
                if now - getattr(
                    self, "last_audio_send_error_time", 0.0
                ) > getattr(self, "audio_error_log_interval", 2.0):
                    logger.warning(
                        "[%s] Omni session fatal error, skipping microphone audio",
                        self.lanlan_name,
                    )
                    self.last_audio_send_error_time = now
                return OutputCommit.NOT_SENT
            try:
                if isinstance(session_ref, _core_facade.OmniRealtimeClient):
                    if require_output_commit:
                        written = await stream_audio(
                            pcm16,
                            captured_at=captured_at,
                            raise_on_error=True,
                            require_output_commit=True,
                        )
                    else:
                        await stream_audio(
                            pcm16,
                            captured_at=captured_at,
                        )
                        written = None
                else:
                    await stream_audio(pcm16)
                    written = None
                if require_output_commit and written is False:
                    return OutputCommit.NOT_SENT
                if not native_send_is_current():
                    return OutputCommit.UNKNOWN
                if require_output_commit and written is None:
                    if delivery is not None:
                        delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.LOCAL_ACCEPTED)
                    return OutputCommit.LOCAL_ACCEPTED
                self._record_omni_microphone_audio(len(pcm16))
                if delivery is not None:
                    delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.TRANSPORT_WRITTEN)
                    delivery.observe(0, delivery.sample_count, InterceptionDeliveryStage.TRANSPORT_OWNED)
                return OutputCommit.TRANSPORT_WRITTEN
            except asyncio.CancelledError:
                raise
            except web_exceptions.ConnectionClosedOK:
                activation_factory = getattr(
                    self, "_voice_session_activation_factory", None
                )
                if (
                    native_send_is_current()
                    and (
                        activation_factory is None
                        or getattr(activation_factory, "enforce", True)
                    )
                ):
                    self.session_closed_by_server = True
                return OutputCommit.UNKNOWN
            except (web_exceptions.ConnectionClosed, AttributeError) as exc:
                if not native_send_is_current():
                    return OutputCommit.UNKNOWN
                self.session_closed_by_server = True
                now = time.monotonic()
                if now - getattr(self, "last_audio_send_error_time", 0.0) > getattr(
                    self, "audio_error_log_interval", 2.0
                ):
                    logger.warning(
                        "[%s] Omni native microphone connection closed: %s",
                        self.lanlan_name,
                        exc,
                    )
                    self.last_audio_send_error_time = now
                return OutputCommit.UNKNOWN
            except Exception as exc:
                if not native_send_is_current():
                    return OutputCommit.UNKNOWN
                message = str(exc).lower()
                if "no close frame" in message or "connection closed" in message:
                    self.session_closed_by_server = True
                now = time.monotonic()
                if now - getattr(self, "last_audio_send_error_time", 0.0) > getattr(
                    self, "audio_error_log_interval", 2.0
                ):
                    logger.error(
                        "[%s] Omni native microphone routing failed: %s",
                        self.lanlan_name,
                        exc,
                    )
                    self.last_audio_send_error_time = now
                return OutputCommit.UNKNOWN
        if route_mode != "independent":
            self._set_microphone_route("blocked")
            await self._maybe_signal_blocked_text_mode_microphone()
            return OutputCommit.NOT_SENT
        token = ingress_token or self._capture_ingress_token()
        if not self._ingress_token_matches(token):
            return OutputCommit.NOT_SENT
        route_mode = self._asr_route_mode
        voice_transition_generation = self._voice_input_transition_generation
        route_operation_generation = self._asr_route_operation_generation
        provider = self._independent_asr_provider
        owner = self._voice_lease_owner
        submit_options = (
            {"preserve_prefix": preserve_prefix} if preserve_prefix is not None else {}
        )
        result = await self._asr_runtime.submit(
            ProcessedVoiceFrame(
                pcm16=pcm16,
                sample_rate_hz=sample_rate_hz,
                speech_probability=speech_probability,
                rnnoise_available=bool(rnnoise_available),
                rnnoise_evidence=rnnoise_evidence,
                delivery=delivery,
            ),
            ingress_token=token,
            **submit_options,
        )
        submit_is_current = bool(
            token == self._capture_ingress_token()
            and route_mode == "independent"
            and self._asr_route_mode == "independent"
            and (route_operation_generation == self._asr_route_operation_generation)
            and (voice_transition_generation == self._voice_input_transition_generation)
            and owner == self._voice_lease_owner
            and self._voice_input_accepts_pcm()
            and self._independent_asr_provider == provider
        )
        if not submit_is_current:
            return OutputCommit.UNKNOWN
        if result.status is AsrSubmitStatus.UNAVAILABLE:
            self._set_microphone_route("blocked")
            self._clear_audio_stream_queue("independent_asr_unavailable")
            self.hot_swap_audio_cache.clear()
            return OutputCommit.NOT_SENT
        if result.status is AsrSubmitStatus.STALE:
            return OutputCommit.NOT_SENT
        return OutputCommit.LOCAL_ACCEPTED

    def _record_omni_microphone_audio(self, byte_count: int) -> None:
        byte_count = int(byte_count)
        if byte_count <= 0:
            return
        if self._asr_route_mode != "native":
            raise RuntimeError("OMNI_MICROPHONE_ROUTE_FORBIDDEN")
        self._omni_mic_audio_bytes += byte_count

    async def _flush_hot_swap_audio_cache(self) -> None:
        damaged_frames: list[_HotSwapAudioFrame] = []
        # Cached pre-swap frames carry a stale route generation, so replay
        # REBINDS them onto the new session -- but only the local send token is
        # rebound; the frame objects in ``damaged_frames`` keep their original
        # token. The damage check at the end therefore missed them, skipped
        # _invalidate_interrupted_voice_turn, and left a prefix that had already
        # reached the new provider in place: later speech got concatenated
        # across the missing tail instead of the damaged turn being cleared
        # (Codex P2). Track current-route damage explicitly rather than trying
        # to reconstruct it from tokens that were never updated.
        rebound_to_current_route = False
        flush_complete = False
        async with self.hot_swap_cache_lock:
            self.is_flushing_hot_swap_cache = True
            cutoff = self._hot_swap_ingress_sequence
        try:
            while True:
                if self._hot_swap_cutoff_complete(cutoff):
                    break
                self._hot_swap_sequence_progress.clear()
                if self._hot_swap_cutoff_complete(cutoff):
                    continue
                await self._hot_swap_sequence_progress.wait()
            if not self.session or not self.is_active:
                async with self.hot_swap_cache_lock:
                    damaged_frames.extend(self.hot_swap_audio_cache.drain())
                return
            # Native replay throttle: coalesce up to five 10 ms frames per
            # send and sleep 25 ms between sends (~2x real time), matching
            # the pre-independent-route flush pacing (legacy streaming.py:
            # 320-byte chunks x5 at 0.025 s). The independent route keeps
            # per-frame submits so detector metadata stays frame-accurate.
            native_batch_frames = 5
            send_interval_s = 0.025

            async def replay_frames(
                audio_frames: tuple[_HotSwapAudioFrame, ...],
                *,
                paced: bool,
            ) -> bool:
                """Replay drained frames; ``False`` means a send failed."""
                nonlocal rebound_to_current_route
                index = 0
                while index < len(audio_frames):
                    frame = audio_frames[index]
                    token = frame.token
                    if not self._ingress_token_matches(token):
                        if self._voice_session_activation_factory is not None:
                            self._audio_stream_dropped_total += 1
                            index += 1
                            continue
                        rebound = self._rebind_hot_swap_ingress_token(
                            token,
                            audio_stream_epoch=frame.audio_stream_epoch,
                        )
                        if rebound is None:
                            self._audio_stream_dropped_total += 1
                            now = time.time()
                            if (
                                now - self._last_hot_swap_rebind_drop_log_time
                                >= 2.0
                            ):
                                self._last_hot_swap_rebind_drop_log_time = now
                                logger.warning(
                                    "[%s] hot swap replay dropped stale "
                                    "frame total_dropped=%d",
                                    self.lanlan_name,
                                    self._audio_stream_dropped_total,
                                )
                            index += 1
                            continue
                        token = rebound
                        # From here on this frame's audio is being sent on the
                        # LIVE route, so any later damage in this flush belongs
                        # to the current turn even though the recorded frames
                        # still carry their pre-swap tokens.
                        rebound_to_current_route = True
                    batch_end = index + 1
                    if self._asr_route_mode == "native":
                        while (
                            batch_end < len(audio_frames)
                            and batch_end - index < native_batch_frames
                            and audio_frames[batch_end].token == frame.token
                            and audio_frames[batch_end].audio_stream_epoch
                            == frame.audio_stream_epoch
                        ):
                            batch_end += 1
                    try:
                        await self._route_microphone_audio(
                            b"".join(
                                item.pcm16
                                for item in audio_frames[index:batch_end]
                            ),
                            sample_rate_hz=16_000,
                            speech_probability=frame.speech_probability,
                            rnnoise_available=frame.rnnoise_available,
                            rnnoise_evidence=frame.rnnoise_evidence,
                            ingress_token=token,
                            received_at=frame.received_at,
                            captured_at=audio_frames[batch_end - 1].captured_at,
                        )
                    except asyncio.CancelledError:
                        damaged_frames.extend(audio_frames[index:])
                        raise
                    except Exception:
                        damaged_frames.extend(audio_frames[index:])
                        return False
                    index = batch_end
                    if paced and self._asr_route_mode == "native":
                        try:
                            await asyncio.sleep(send_interval_s)
                        except asyncio.CancelledError:
                            damaged_frames.extend(audio_frames[index:])
                            raise
                return True

            # Termination contract: live frames keep landing in the cache
            # while the flush runs, so a paced native pass can never drain
            # to empty on its own -- at ~2x real time each pass roughly
            # halves the backlog until per-batch pacing overhead dominates
            # (one <=5-frame batch costs 25 ms while ~2.5 frames arrive)
            # and the drain settles at a few-frame steady state. That
            # healthy tail is replayed unpaced while holding the cache
            # lock, so the flush barrier drops atomically and the next
            # live frame routes directly instead of being damaged. The
            # wall-clock deadline (2x the initial-backlog replay estimate
            # plus fixed slack) therefore only trips when replay cannot
            # outpace ingress -- genuine backpressure -- and the residue
            # then invalidates the candidate turn below.
            tail_handoff_frames = 25  # <=250 ms residue: burst and hand off
            flush_deadline = (
                time.monotonic()
                + 2.0 * self.hot_swap_audio_cache.duration_ms / 1_000.0
                + 3.0
            )
            while True:
                async with self.hot_swap_cache_lock:
                    audio_frames = self.hot_swap_audio_cache.drain()
                    if len(audio_frames) <= tail_handoff_frames:
                        if audio_frames and not await replay_frames(
                            audio_frames,
                            paced=False,
                        ):
                            return
                        self.is_flushing_hot_swap_cache = False
                        self.is_hot_swap_imminent = False
                        flush_complete = True
                        return
                if time.monotonic() >= flush_deadline:
                    damaged_frames.extend(audio_frames)
                    return
                if not await replay_frames(audio_frames, paced=True):
                    return
        finally:
            async with self.hot_swap_cache_lock:
                if not flush_complete:
                    damaged_frames.extend(self.hot_swap_audio_cache.drain())
                    self.is_flushing_hot_swap_cache = False
                    self.is_hot_swap_imminent = False
            # One abort invalidates the whole candidate turn, however many
            # damaged tokens remain current. rebound_to_current_route covers the
            # frames whose send token was rebound onto the live session while
            # the recorded frame kept its pre-swap token -- without it a replay
            # that failed AFTER delivering a rebound prefix looked like damage
            # to a turn nobody was listening to.
            if damaged_frames and (
                rebound_to_current_route
                or any(
                    self._ingress_token_matches(frame.token)
                    for frame in damaged_frames
                )
            ):
                await self._invalidate_interrupted_voice_turn(
                    "ingress_backpressure"
                )

    def _invalidate_voice_pcm_sync(
        self,
        reason: str,
        *,
        keep_turns: Collection[VoiceTurnToken] = (),
    ) -> None:
        correction = self._current_wake_name_correction()
        if correction is not None and correction.turn_token in keep_turns:
            # The activation may close, but this pinned final still owns its
            # one-shot correction. Never transfer it to the next turn.
            correction.preserved_final = True
        else:
            self._wake_name_correction = None
        self._voice_input_registry.invalidate_utterance(
            reason=reason, keep=keep_turns,
        )
        self._clear_audio_stream_queue(reason)
        self.hot_swap_audio_cache.clear()
        self._native_activation_idle_reconnect_identity = None
        self._voice_activation_pending_capture.clear()
        ticket = self._voice_activation_handoff
        if ticket is not None:
            ticket.consumed = True
            self._voice_activation_handoff = None
            if ticket.watchdog is not None:
                ticket.watchdog.cancel()
        self._voice_activation_bound_session = None
        self._voice_activation_session_anchor = None
        self._voice_activation_native_output_identity = None
        self._voice_activation_delivery_revision += 1
        activation_runtime = self._voice_session_activation_runtime
        if activation_runtime is not None:
            self._voice_session_activation_runtime = None
            self._voice_session_activation_permission_revision += 1
            self._voice_session_activation_sequence = 0
            self._voice_session_activation_sample_cursor = 0
            self._voice_session_activation_status = None
            AsrRuntimeMixin._schedule_core_asr_cleanup(
                self,
                activation_runtime.close(),
                name=f"voice-session-activation-invalidate-{reason}",
            )
        prefix_entry = getattr(self, "_voice_activation_delivery_prefix", None)
        if prefix_entry is not None:
            self._revoke_voice_activation_prefix(
                prefix_entry[0], reason, notify_failure=False,
            )

    async def _apply_voice_lease_state(
        self,
        *,
        owner: str,
        hard_muted: bool,
        focus_suppressed: bool,
        reason: str,
        force_abort: bool,
    ) -> None:
        self._ensure_asr_runtime_state()
        self._voice_input_transition_generation += 1
        transition_snapshot = self._voice_input_transition_generation
        previous = (
            self._voice_lease_owner,
            self._voice_lease_hard_muted,
            self._voice_lease_focus_suppressed,
        )
        self._voice_lease_owner = owner
        self._voice_lease_hard_muted = hard_muted
        self._voice_lease_focus_suppressed = focus_suppressed
        previous_owner = previous[0]
        if owner != previous_owner:
            if owner == "game":
                self._voice_input_registry.activate(
                    self._game_voice_input_registration.handle,
                )
            elif owner == "core":
                self._voice_input_registry.activate(
                    self._core_chat_voice_input_registration.handle,
                )
        reasons: set[str] = set()
        if owner == "none":
            reasons.add("owner_none")
        elif (
            owner == "game"
            and not self._voice_input_registry.active_accepts_input
        ):
            reasons.add("game")
        if hard_muted:
            reasons.add("hard_mute")
        if focus_suppressed:
            reasons.add("focus")
        self._voice_input_suppression_reasons = reasons
        self._voice_input_suppressed = bool(reasons)
        current = (owner, hard_muted, focus_suppressed)
        if previous != current and (
            owner != "core" or hard_muted or focus_suppressed
        ):
            self._invalidate_active_session_interception_now(
                f"voice_lease_{reason}", recoverable=True,
            )
        self._invalidate_voice_pcm_sync(reason)
        if (
            owner == "core"
            and not hard_muted
            and not focus_suppressed
            and (previous[1] or previous[2])
            and reason in {"hard_unmute", "focus_resume", "lease_sync"}
            and self._asr_route_mode == "independent"
            and self._voice_input_transition_generation == transition_snapshot
            and self._voice_lease_owner == "core"
            and not self._voice_lease_hard_muted
            and not self._voice_lease_focus_suppressed
        ):
            logger.info(
                "[voice-recovery] unmute_requested owner=%s route=%s "
                "lease_generation=%s route_generation=%s session_epoch=%s",
                owner,
                self._asr_route_mode,
                self._voice_lease_generation,
                self._microphone_route_generation,
                getattr(self._asr_runtime, "_asr_session_epoch", -1),
            )
        should_abort = (
            force_abort or self._voice_lease_requires_abort or previous != current
        )
        self._voice_lease_requires_abort = False
        if owner == "game" and not self._voice_input_registry.active_accepts_input:
            await self._asr_runtime.suspend(reason)
            await self._voice_input_registry.wait_idle()
        elif reason == "game_release":
            if should_abort:
                route_operation_snapshot = self._asr_route_operation_generation
                await self._asr_runtime.abort(reason)
                await self._voice_input_registry.wait_idle()
                if (
                    self._asr_route_operation_generation != route_operation_snapshot
                    or self._voice_lease_owner != "core"
                ):
                    return
            if self._voice_lease_owner != "core":
                return
            # Resume the lifecycle even while hard-muted or focus-suppressed:
            # those states gate PCM at ingress, and no later unmute path calls
            # resume, so skipping here would leave the runtime SUSPENDED for
            # the rest of the session.
            await self._asr_runtime.resume(reason)
        elif should_abort:
            await self._asr_runtime.abort(reason)
            await self._voice_input_registry.wait_idle()
            # Hard mute deliberately aborts the old transport.  The matching
            # unmute transition must explicitly resume the independent ASR
            # lifecycle; otherwise the frontend remains in recovery forever
            # because no new transport can emit a ready status.
            if (
                owner == "core"
                and not hard_muted
                and not focus_suppressed
                and (previous[1] or previous[2])
                and reason in {"hard_unmute", "focus_resume", "lease_sync"}
                and self._asr_route_mode == "independent"
                and self._voice_input_transition_generation == transition_snapshot
                and self._voice_lease_owner == "core"
                and not self._voice_lease_hard_muted
                and not self._voice_lease_focus_suppressed
            ):
                logger.info("[voice-recovery] restart_requested reason=%s lease_generation=%s", reason, self._voice_lease_generation)
                restart = getattr(self._asr_runtime, "_ensure_transport_restart_task", None)
                if callable(restart):
                    restart()

    async def _suspend_independent_voice_input_for_game(self) -> None:
        await self._apply_voice_lease_state(
            owner="game",
            hard_muted=self._voice_lease_hard_muted,
            focus_suppressed=self._voice_lease_focus_suppressed,
            reason="game_takeover",
            force_abort=True,
        )

    async def _resume_independent_voice_input_after_game(self) -> None:
        await self._apply_voice_lease_state(
            owner="core",
            hard_muted=self._voice_lease_hard_muted,
            focus_suppressed=self._voice_lease_focus_suppressed,
            reason="game_release",
            force_abort=False,
        )

    def _set_voice_input_websocket(self, connection_id: str, websocket) -> bool:
        """Remember which socket holds the voice lease, for mic control-plane pushes.

        ``self.websocket`` is the NEWEST socket (it is reassigned at accept
        time), which is not necessarily the one recording: this PR deliberately
        supports a recorder that has been superseded by a newer chat window.
        Microphone teardown notices must follow the lease, not the display
        plane, or the window holding the hardware never hears about them.
        Only the current lease holder may install a socket, so a stale claim
        cannot redirect the control plane.
        """

        normalized = str(connection_id or "").strip()
        if not normalized or normalized != self._voice_lease_connection_id:
            return False
        self._voice_input_websocket = websocket
        return True

    def _clear_voice_input_websocket(self) -> None:
        self._voice_input_websocket = None

    def _begin_voice_input_connection(self, connection_id: str) -> bool:
        normalized = str(connection_id or "").strip()
        if not normalized or normalized == self._voice_lease_connection_id:
            return False
        invalidate_start = getattr(self._asr_runtime, "_invalidate_asr_start", None)
        if callable(invalidate_start):
            invalidate_start()
        # A new claim must not inherit the previous holder's socket, and a
        # fresh connection re-arms the resync signal.
        self._clear_voice_input_websocket()
        self._voice_lease_resync_suppressed = False
        self._voice_lease_connection_id = normalized
        self._voice_lease_generation = -1
        self._voice_lease_synchronized = False
        self._voice_lease_control_seen = False
        self._voice_lease_owner = "none"
        self._voice_lease_hard_muted = False
        self._voice_lease_focus_suppressed = False
        self._voice_input_suppression_reasons = {"owner_none"}
        self._voice_input_suppressed = True
        self._voice_lease_requires_abort = True
        self._invalidate_voice_pcm_sync("websocket_reconnect")
        return True

    async def _fail_closed_voice_route(
        self,
        reason: str,
        *,
        operation_generation: int,
        still_current: Callable[[], bool] | None = None,
        status: AsrStatusEvent | None = None,
        voice_owner_notice: dict | None = None,
    ) -> bool:
        """The single exit by which an enabled ASR route ends fail-closed.

        Five call sites reach this state (text session, unreadable settings,
        ASR start failure, audio-preprocessing failure, runtime failure) and
        each review round found another. What every one of them has to get
        right is not a shared fence -- their staleness conditions genuinely
        differ -- but a shared ORDER:

        1. fence, so a competing NEWER route operation is not clobbered;
        2. notify the LEASE holder while the lease still has a target: the
           revoke clears ``_voice_input_websocket`` AND the lease id, and
           ``_voice_owner_socket()`` returns None on either;
        3. re-fence, because step 2 awaited and a newer start may have
           installed its own blocked placeholder during it;
        4. revoke.

        Step 3 is why a naive "revoke whenever the route ends blocked" was
        rejected: ``_revoke_voice_input_connection`` calls
        ``_invalidate_asr_start()`` first, so revoking on a stale exit cancels
        the competing newer start -- reddening
        ``test_stale_start_abort_does_not_clobber_newer_start_placeholder``.
        Holding the order here rather than at each call site is what makes a
        NEW exit correct by construction instead of by review.

        ``operation_generation`` is a required keyword so a new exit cannot
        quietly omit the one fence every exit needs; ``still_current`` carries
        the caller's own, usually stricter, predicate (route key, provider,
        session ref, ingress epoch...) and is re-evaluated in step 3 too.
        Returns True only when the lease was actually revoked.
        """

        self._ensure_asr_runtime_state()

        def operation_is_current() -> bool:
            if not self._asr_route_operation_matches(operation_generation):
                return False
            return still_current is None or bool(still_current())

        if not operation_is_current():
            return False
        notified = False
        if voice_owner_notice is not None and self._voice_lease_owner != "game":
            send_to_voice_owner = getattr(self, "_send_to_voice_owner", None)
            if callable(send_to_voice_owner):
                await send_to_voice_owner(dict(voice_owner_notice))
                notified = True
        if status is not None:
            await self._send_core_asr_status(status)
            # The first send can deliver the display plane while the
            # voice-owner plane is still unsettled. Give that recovery notice
            # one bounded follow-up while the lease is current; after revoke,
            # the identity fence must reject stale callbacks.
            if (
                status.code
                in {
                    "ASR_INDEPENDENT_FAILED",
                    "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
                }
                and operation_is_current()
            ):
                await self._send_core_asr_status(status)
            notified = True
        if notified and not operation_is_current():
            return False
        return await self._revoke_lease_for_blocked_route(reason)

    async def _revoke_lease_for_blocked_route(self, reason: str) -> bool:
        """Fail-closed fail-safe for an enabled-but-blocked microphone route.

        Reached ONLY through :meth:`_fail_closed_voice_route`, which owns the
        notify-then-fence-then-revoke order this must not be called without;
        ``scripts/check_core_contracts.py`` enforces that.

        Clients that never receive or never honour the teardown notice (older
        builds, third-party clients, throttled background tabs) keep uploading
        PCM into a route that discards it. Stop accepting it at ingress too.
        The game owner is exempt: its built-in Registry consumer holds the
        active transcript route and must not be collaterally revoked.

        NEVER hoist this above the stale/competing-start exits.
        ``_revoke_voice_input_connection`` calls ``_invalidate_asr_start()``
        first, so revoking on a stale exit cancels a concurrent NEWER start --
        verified: an over-broad "revoke whenever the route ends blocked"
        reddens test_stale_start_abort_does_not_clobber_newer_start_placeholder.

        This is a backstop, not the primary defence. A frontend that later runs
        startMicCapture re-claims the lease from scratch via refreshMicLease,
        and ``_handle_voice_input_control`` enforces only generation
        monotonicity -- the revoke resets the generation to -1, so the next
        client snapshot wins unconditionally. The latch that gates capture
        start on the client is what actually closes the hole.
        """

        del reason
        if self._asr_route_mode != "blocked" or self._voice_lease_owner == "game":
            return False
        self._voice_lease_resync_suppressed = True
        return await self._revoke_voice_input_connection(
            self._voice_lease_connection_id
        )

    async def _revoke_voice_input_connection(self, connection_id: str) -> bool:
        """Release the voice lease held by a websocket that just disconnected.

        Only the current holder may revoke: a socket that already lost the
        identity to a newer claim must never clear the winner's lease. The
        shared session is deliberately left alone -- this aborts the voice
        turn (releasing the realtime dispatch pause and the provider
        transport) and parks the lease at owner ``none`` until the next
        socket engages voice input, exactly like a fresh claim does.
        """

        self._ensure_asr_runtime_state()
        normalized = str(connection_id or "").strip()
        if not normalized or normalized != self._voice_lease_connection_id:
            return False
        invalidate_start = getattr(self._asr_runtime, "_invalidate_asr_start", None)
        if callable(invalidate_start):
            invalidate_start()
        self._clear_voice_input_websocket()
        self._voice_lease_connection_id = ""
        self._voice_lease_generation = -1
        self._voice_lease_synchronized = False
        self._voice_lease_control_seen = False
        await self._apply_voice_lease_state(
            owner="none",
            hard_muted=False,
            focus_suppressed=False,
            reason="voice_connection_closed",
            force_abort=True,
        )
        return True

    async def _ensure_voice_input_session_authorized(
        self,
        connection_id: str,
    ) -> bool:
        """Authorize one legacy ordinary-audio session without weakening MicLease."""

        self._ensure_asr_runtime_state()
        normalized = str(connection_id or "").strip()
        if not normalized or normalized != self._voice_lease_connection_id:
            return False
        if self._voice_lease_synchronized:
            return True
        if self._voice_lease_control_seen:
            return False

        self._voice_lease_generation = 0
        self._voice_lease_synchronized = True
        await self._apply_voice_lease_state(
            owner="core",
            hard_muted=False,
            focus_suppressed=False,
            reason="legacy_session_start",
            force_abort=False,
        )
        return bool(
            self._voice_lease_connection_id == normalized
            and self._voice_lease_generation == 0
            and self._voice_lease_synchronized
            and not self._voice_lease_control_seen
            and self._voice_lease_owner == "core"
            and not self._voice_lease_hard_muted
            and not self._voice_lease_focus_suppressed
        )

    async def _handle_voice_input_control(
        self,
        event: str,
        lease_generation: int,
        *,
        owner: str | None = None,
        hard_muted: bool | None = None,
        focus_suppressed: bool | None = None,
    ) -> bool:
        self._ensure_asr_runtime_state()
        self._voice_lease_control_seen = True
        try:
            generation = int(lease_generation)
        except (TypeError, ValueError):
            return False
        if generation <= self._voice_lease_generation:
            return False
        normalized_event = str(event or "").strip().lower()
        if normalized_event not in {
            "capture_end",
            "lease_sync",
            "hard_mute",
            "hard_unmute",
            "focus_suppress",
            "focus_resume",
            "game_takeover",
            "game_release",
        }:
            return False
        if normalized_event == "capture_end":
            return await self._finish_normal_microphone_capture()
        self._normal_capture_end_owner = None
        if normalized_event == "lease_sync":
            normalized_owner = str(owner or "").strip().lower()
            if normalized_owner not in {"none", "core", "game"}:
                return False
            if not isinstance(hard_muted, bool) or not isinstance(
                focus_suppressed,
                bool,
            ):
                return False
            next_owner = normalized_owner
            next_hard_muted = hard_muted
            next_focus_suppressed = focus_suppressed
        else:
            next_owner = self._voice_lease_owner
            next_hard_muted = self._voice_lease_hard_muted
            next_focus_suppressed = self._voice_lease_focus_suppressed
            if normalized_event == "hard_mute":
                next_hard_muted = True
            elif normalized_event == "hard_unmute":
                next_hard_muted = False
            elif normalized_event == "focus_suppress":
                next_focus_suppressed = True
            elif normalized_event == "focus_resume":
                next_focus_suppressed = False
            elif normalized_event == "game_takeover":
                next_owner = "game"
            elif normalized_event == "game_release":
                next_owner = "core"
        self._voice_lease_generation = generation
        self._voice_lease_synchronized = True
        await self._apply_voice_lease_state(
            owner=next_owner,
            hard_muted=next_hard_muted,
            focus_suppressed=next_focus_suppressed,
            reason=normalized_event,
            force_abort=True,
        )
        return True

    async def _handle_core_asr_turn_abandoned(self, token: VoiceTurnToken) -> None:
        self._clear_wake_name_correction(self._wake_name_correction_for_turn(token))
        try:
            await self._send_core_asr_preview_clear(
                f"asr-{token.ingress.session_epoch}-{token.turn_id}"
            )
        finally:
            # The token, rather than current preview ownership, owns the pause.
            # Even cancellation during notification must release that old debt.
            self._voice_input_registry.invalidate_utterance(
                token,
                reason="asr_turn_abandoned",
            )
        await self._voice_input_registry.wait_idle()

    def _independent_asr_user_turn_active(self) -> bool:
        """Expose a provider-neutral user-turn gate to Core collaborators."""
        if getattr(self, "_asr_route_mode", "blocked") != "independent":
            return False
        runtime = getattr(self, "_asr_runtime", None)
        lifecycle = getattr(runtime, "_asr_lifecycle", None)
        state = getattr(getattr(lifecycle, "snapshot", None), "state", None)
        pending_delivery = getattr(
            runtime,
            "has_pending_transcript_delivery",
            None,
        )
        return (
            state
            in {
                VoiceLifecycleState.PREWARMING,
                VoiceLifecycleState.ACTIVE,
                VoiceLifecycleState.DRAINING,
            }
            or callable(pending_delivery)
            and pending_delivery()
        )

    def _current_wake_name_correction(self) -> _WakeNameCorrection | None:
        ticket = self._wake_name_correction
        if ticket is None:
            return None
        if ticket.preserved_final:
            if (
                self._asr_route_mode == "independent"
                and ticket.turn_token is not None
                and ticket.turn_token.ingress.session_epoch == self._capture_ingress_token().session_epoch
                and self._ingress_token_matches(ticket.turn_token.ingress)
            ):
                return ticket
            self._clear_wake_name_correction(ticket)
            return None
        status = self._voice_session_activation_status
        if (
            self._asr_route_mode != "independent"
            or self._voice_session_activation_runtime is not ticket.runtime
            or self._voice_activation_delivery_revision != ticket.delivery_revision
            or self._capture_voice_session_activation_generation() != ticket.generation
            or status is None
            or status[0] != ticket.generation
            or status[1] not in {ActivationState.REPLAYING, ActivationState.ACTIVE}
        ):
            self._clear_wake_name_correction(ticket)
            return None
        return ticket

    def _wake_name_correction_for_turn(
        self, token: VoiceTurnToken,
    ) -> _WakeNameCorrection | None:
        ticket = self._current_wake_name_correction()
        return ticket if ticket is not None and ticket.turn_token == token else None

    def _clear_wake_name_correction(
        self, ticket: _WakeNameCorrection | None,
    ) -> None:
        # Cleanup after an await belongs only to the ticket captured before it.
        if ticket is not None and self._wake_name_correction is ticket:
            self._wake_name_correction = None

    def _preserve_wake_name_correction_after_delivery_revision(self) -> None:
        """Keep a live wake ticket valid across an in-place session handoff."""
        ticket = self._wake_name_correction
        if ticket is not None and ticket.runtime is self._voice_session_activation_runtime:
            ticket.delivery_revision = self._voice_activation_delivery_revision

    async def _prepare_voice_input_turn(self, token: VoiceTurnToken) -> bool:
        self._ensure_asr_runtime_state()
        # A lease transition activates its next consumer before waiting for
        # keyed cancellation callbacks and aborting the ASR transport. Reject
        # a prepare arriving in that window before it can pin an old ingress
        # token to the newly active consumer.
        if (
            not isinstance(token, VoiceTurnToken)
            or token.ingress != self._capture_ingress_token()
            or not self._voice_input_accepts_pcm()
        ):
            return False
        ticket = self._current_wake_name_correction()
        if ticket is not None and ticket.turn_token is None:
            ticket.turn_token = token
        else:
            ticket = None
        prepared = False
        try:
            if not self._voice_input_registry.begin_utterance(token):
                return False
            prepared = await self._voice_input_registry.prepare_utterance(token)
            return prepared
        finally:
            if not prepared:
                self._clear_wake_name_correction(ticket)

    async def _dispatch_voice_input_partial(
        self,
        event: VoicePartialEvent,
    ) -> None:
        await self._voice_input_registry.dispatch_partial(event)

    async def _dispatch_voice_input_final(
        self,
        event: VoiceTranscriptEvent,
    ) -> bool:
        ticket = self._wake_name_correction_for_turn(event.turn_token)
        try:
            result = await self._voice_input_registry.dispatch_final(event)
        finally:
            # Empty finals and non-Core consumers never enter Core's callback.
            self._clear_wake_name_correction(ticket)
        if result is VoiceInputDispatchResult.CALLBACK_FAILED:
            await self._send_core_asr_status(
                AsrStatusEvent(
                    code="ASR_INDEPENDENT_INJECTION_FAILED",
                    provider=event.provider,
                    session_epoch=event.turn_token.ingress.session_epoch,
                )
            )
        elif result is VoiceInputDispatchResult.REJECTED:
            logger.debug(
                "[%s] voice input final rejected turn=%s-%s",
                self.lanlan_name,
                event.turn_token.ingress.session_epoch,
                event.turn_token.turn_id,
            )
        return result is VoiceInputDispatchResult.DELIVERED

    async def _cancel_core_chat_voice_turn(
        self,
        context: CoreChatTurnContext,
        reason: str,
    ) -> None:
        del reason
        self._clear_wake_name_correction(
            self._wake_name_correction_for_turn(context.token)
        )
        try:
            await self._send_core_asr_preview_clear(context.external_turn_id)
        finally:
            # Registry cancellation has already consumed the keyed route. Even
            # if websocket preview cleanup is itself cancelled, the response
            # arbiter pause must be released exactly once here.
            self._abandon_core_voice_turn(
                context.external_turn_id,
                session_ref=context.session_ref,
            )

    async def _prepare_core_voice_turn(
        self,
        token: VoiceTurnToken,
        *,
        session_ref: object | None = None,
        abandon_on_failure: bool = True,
    ) -> bool:
        if not self._ingress_token_matches(token.ingress):
            return False
        if self._voice_lease_owner != "core":
            return False
        if session_ref is None:
            session_ref = getattr(self, "session", None)
        if session_ref is None:
            return False
        transition_generation = self._voice_input_transition_generation
        external_turn_id = f"asr-{token.ingress.session_epoch}-{token.turn_id}"
        logger.info(
            "[voice-chain] stage=asr_turn_prepare turn_id=%s session_epoch=%s provider=independent_asr",
            external_turn_id,
            token.ingress.session_epoch,
        )
        self._begin_core_multimodal_turn(external_turn_id, token)
        previous_preview_turn_id = self._core_asr_preview_turn_id
        previous_preview_turn_token = self._core_asr_preview_turn_token
        previous_preview_text = self._core_asr_preview_text
        # Turn preparation is the ordered boundary between two turns' partial
        # streams, so every preview from here on belongs to this turn. Stamping
        # the owner here is what lets a previous turn's delayed clear be
        # recognized as stale by the frontend instead of erasing this bubble.
        self._core_asr_preview_turn_id = external_turn_id
        self._core_asr_preview_turn_token = token
        self._core_asr_preview_text = ""

        def operation_is_current() -> bool:
            return bool(
                transition_generation == self._voice_input_transition_generation
                and self._voice_lease_owner == "core"
                and session_ref is self.session
                and self._ingress_token_matches(token.ingress)
            )

        prepare = getattr(session_ref, "prepare_external_voice_turn", None)
        arbiter = getattr(session_ref, "_response_arbiter", None)
        runtime = getattr(self, "_asr_runtime", None)
        capture_identity = getattr(runtime, "_capture_runtime_identity", None)
        identity = capture_identity(ingress_token=token.ingress, turn_token=token) if callable(capture_identity) else None
        pause_owner_alive = None
        if arbiter is not None and not getattr(session_ref, "_is_gemini", False):
            def pause_owner_alive(owner):
                lifecycle = getattr(runtime, "_asr_lifecycle", None)
                return bool(
                    owner == external_turn_id
                    and operation_is_current()
                    and runtime is self._asr_runtime
                    and identity is not None
                    and runtime._runtime_identity_matches(identity)
                    and lifecycle is not None
                    and lifecycle.snapshot.state is VoiceLifecycleState.ACTIVE
                    and lifecycle.snapshot.turn_id == token.turn_id
                    and runtime._asr_turn_prepared
                )

            pause_owner_alive.pause_owner = external_turn_id
            arbiter.pause_owner_alive = pause_owner_alive
        preparation_succeeded = False
        try:
            if callable(prepare):
                reconnected = await prepare(turn_id=external_turn_id)
                if reconnected is True and not await (
                    self._restart_message_handler_after_session_reconnect(
                        session_ref
                    )
                ):
                    if abandon_on_failure:
                        self._abandon_core_voice_turn(
                            external_turn_id,
                            session_ref=session_ref,
                        )
                    return False
            else:
                # Offline: close the reply this voice turn interrupted before
                # handle_new_message clears its text buffer. Its wrap-up is
                # owed and held by this turn: paid by its reply's completion,
                # or settled when the turn ends without one
                # (_abandon_core_voice_turn), never while the user is still
                # speaking.
                self._hold_owed_wrap_up_for_voice_turn(external_turn_id)
                await self._interrupt_offline_reply(session_ref)
            if not operation_is_current():
                if abandon_on_failure:
                    self._abandon_core_voice_turn(
                        external_turn_id,
                        session_ref=session_ref,
                    )
                return False
            await self.handle_new_message()
            if operation_is_current():
                preparation_succeeded = True
                logger.info(
                    "[voice-chain] stage=asr_turn_ready turn_id=%s session_epoch=%s",
                    external_turn_id,
                    token.ingress.session_epoch,
                )
                return True
            if abandon_on_failure:
                self._abandon_core_voice_turn(
                    external_turn_id,
                    session_ref=session_ref,
                )
            return False
        except asyncio.CancelledError:
            if abandon_on_failure:
                self._abandon_core_voice_turn(
                    external_turn_id,
                    session_ref=session_ref,
                )
            raise
        except Exception:
            if abandon_on_failure:
                self._abandon_core_voice_turn(
                    external_turn_id,
                    session_ref=session_ref,
                )
            if not operation_is_current():
                return False
            logger.warning(
                "[%s] independent ASR turn preparation failed",
                self.lanlan_name,
            )
            logger.info(
                "[voice-chain] stage=asr_turn_prepare_failed turn_id=%s session_epoch=%s",
                external_turn_id,
                token.ingress.session_epoch,
            )
            return False
        finally:
            if (
                not preparation_succeeded
                and arbiter is not None
                and getattr(arbiter, "pause_owner_alive", None) is pause_owner_alive
            ):
                arbiter.pause_owner_alive = None
            if (
                not preparation_succeeded
                and self._core_asr_preview_turn_id == external_turn_id
                and self._core_asr_preview_turn_token == token
            ):
                self._core_asr_preview_turn_id = previous_preview_turn_id
                self._core_asr_preview_turn_token = previous_preview_turn_token
                self._core_asr_preview_text = previous_preview_text
            if not preparation_succeeded:
                record = self._core_multimodal_turns.pop(external_turn_id, None)
                if record is not None:
                    record.invalidated.set()

    async def _submit_core_voice_turn(
        self,
        text: str,
        *,
        turn_id: str,
        session_ref: object | None = None,
        turn_context=None,
    ) -> None:
        """Submit a completed ASR turn to the session that produced it.

        ``session_ref`` is the session the caller already validated. Re-reading
        ``self.session`` here instead would discard that validation: the caller
        awaits a preview restore between its check and this call, and a hot swap
        or a concurrent start landing in that window would make this inject one
        conversation's transcript into another. Defaults to the current session
        only for callers that have no captured reference of their own.
        """

        if session_ref is None:
            session_ref = self.session
        if getattr(self, "response_backend", "realtime") == "offline_vlm":
            # A failed promotion-time TTS initialization leaves the Offline
            # conversation/listener usable. Retry the external TTS lifecycle on
            # every later independent-ASR turn before asking it to generate;
            # never push this concern into the general Offline stream_text path.
            await self.ensure_tts_pipeline_alive()
        submit = getattr(session_ref, "submit_external_voice_turn", None)
        if callable(submit):
            if turn_context is not None and hasattr(session_ref, "resident_turn_context_ids"):
                await submit(text, turn_id=turn_id, turn_context=turn_context)
            else:
                await submit(text, turn_id=turn_id)
        else:
            await session_ref.create_response(text)

    async def _dispatch_core_asr_transcript(
        self,
        event: VoiceTranscriptEvent,
        *,
        session_ref: object | None = None,
        source_game_route_identity: tuple[str, str, str] | None = None,
    ) -> bool | None:
        token = event.turn_token.ingress
        external_turn_id = f"asr-{token.session_epoch}-{event.turn_token.turn_id}"
        logger.info(
            "[voice-chain] stage=asr_transcript_dispatch turn_id=%s session_epoch=%s provider=%s text_len=%d",
            external_turn_id,
            token.session_epoch,
            event.provider,
            len(event.text.strip()),
        )
        if session_ref is None:
            session_ref = getattr(self, "session", None)
        prepared_session_ref = session_ref
        transition_generation = self._voice_input_transition_generation
        # Extra context for this turn (knowledge/corpus/memory) exists only when offline clients handle it;
        # realtime voice uses tools only. Bind before try so finally can clean up.
        turn_context_job = None
        turn_context = None
        try:
            if (
                not self._ingress_token_matches(token)
                or self._voice_lease_owner != "core"
                or session_ref is None
            ):
                return
            ticket = self._wake_name_correction_for_turn(event.turn_token)
            self._clear_wake_name_correction(ticket)
            # Admission judges the original ASR text and evidence. Correction
            # only changes an accepted turn's text, never its admission policy.
            admission = assess_transcript(
                event.text, event.evidence, is_voice_source=True, final=True,
            )
            if admission.disposition is TranscriptDisposition.REJECT:
                logger.info("[voice-admission] turn_id=%s decision=reject reason=%s",
                            external_turn_id, admission.reason)
            if not event.text.strip() or admission.disposition is TranscriptDisposition.REJECT:
                # An empty final still completed the turn provider-side (e.g.
                # the OpenAI/Step stalled-item timeouts): Core deliberately
                # injects no user_transcript for empty text, yet the frontend
                # removes the streaming preview bubble only on
                # user_transcript / fatal teardown / session stop. Tell it
                # explicitly, or the bubble lingers and gets reused by the
                # next turn.
                await self._send_core_asr_preview_clear(external_turn_id)
                return
            if ticket is not None:
                event = replace(event, text=correct_wake_name_prefix(event.text))
            # A normal pending hot-swap may already be caching the conversation.
            # Snapshot it before handle_input_transcript appends this final: the
            # handoff candidate receives the prior context here, while the raw
            # transcript itself is submitted exactly once with its image below.
            cached_turns_before_final = [
                dict(item)
                for item in (
                    getattr(self, "message_cache_for_new_session", None) or []
                )
                if isinstance(item, dict)
            ]
            turn_record = self._core_multimodal_turns.get(external_turn_id)
            if turn_record is not None:
                # Until this function's finally removes it by turn_id through _abandon_core_voice_turn,
                # this record is dispatching and successor prepare must not evict it.
                turn_record.dispatch_started = True
                await self._await_independent_visual_validation_tasks(
                    external_turn_id
                )
                if (
                    self._core_multimodal_turns.get(external_turn_id)
                    is not turn_record
                    or transition_generation
                    != self._voice_input_transition_generation
                    or self._voice_lease_owner != "core"
                    or not self._ingress_token_matches(token)
                ):
                    return
            multimodal_turn = self._snapshot_core_multimodal_turn(
                external_turn_id,
                event.text,
            )
            transcript_kwargs = {
                "is_voice_source": True,
                "source": "independent_asr",
                "metadata": {"provider": event.provider},
            }
            transcript_kwargs["source_game_route_identity"] = (
                source_game_route_identity
            )
            accepted = await self.handle_input_transcript(
                event.text,
                **transcript_kwargs,
            )
            logger.info(
                "[voice-chain] stage=asr_transcript_accepted turn_id=%s accepted=%s",
                external_turn_id,
                accepted,
            )
            def route_still_core() -> bool:
                """The route-identity half, re-checkable across an await.

                Deliberately excludes ``self.session is session_ref``: a hot
                swap promoting a new session is NOT a reason to drop this
                transcript, it is a reason to submit it to the session it was
                validated against -- which ``_submit_core_voice_turn`` does via
                ``session_ref``. Folding the session check in here would make a
                hot swap silently discard the user's finished utterance.
                """
                return (
                    transition_generation
                    == self._voice_input_transition_generation
                    and self._voice_lease_owner == "core"
                    and self._ingress_token_matches(token)
                    and (
                        multimodal_turn is None
                        or turn_record is None
                        or self._core_multimodal_turns.get(external_turn_id)
                        is turn_record
                    )
                )

            operation_still_current = route_still_core()
            if not accepted or not operation_still_current:
                if (
                    not accepted
                    and operation_still_current
                    and self.session is session_ref
                ):
                    # Rejected text (echo suppression, takeover routing) also
                    # never produces a user_transcript; drop the preview so it
                    # cannot linger. Guarded on an unchanged runtime identity:
                    # when the world moved on, a newer turn may already own
                    # the preview bubble and the clear must not remove it.
                    await self._send_core_asr_preview_clear(external_turn_id)
                return
            # Transcript accepted: retrieve concurrently with preview restoration and swap locking below.
            turn_context_job = self._start_turn_context(event.text, session=session_ref)
            def visual_ownership_lost() -> bool:
                """Whether a successor has taken this turn's frames since the freeze.

                Deliberately kept out of ``route_still_core()``: losing the
                frames must downgrade this turn to text, never drop the user's
                sentence. Re-checkable, because every await between the freeze
                and the provider call is another chance for a successor to
                prepare -- the transcript send, preview restoration, the swap
                barrier, replacement-session preparation.
                """
                return turn_record is not None and turn_record.invalidated.is_set()

            def note_screen_consent_revoked() -> None:
                logger.info(
                    "[%s] independent ASR turn %s saw screen consent revoked "
                    "after freeze; submitting transcript without its frames",
                    self.lanlan_name,
                    external_turn_id,
                )

            def note_visual_ownership_lost() -> None:
                logger.info(
                    "[%s] independent ASR turn %s superseded after freeze; "
                    "submitting transcript without its frames",
                    self.lanlan_name,
                    external_turn_id,
                )

            if multimodal_turn is not None and visual_ownership_lost():
                note_visual_ownership_lost()
                multimodal_turn = None
            if getattr(self, "response_backend", "realtime") == "offline_vlm":
                # handle_input_transcript historically keys voice display off
                # the session class. After a main-session VLM promotion the
                # input is still voice/independent-ASR even though the answering
                # client is Offline, so preserve the same frontend event here.
                websocket_ref = getattr(self, "websocket", None)
                send_json = getattr(websocket_ref, "send_json", None)
                if callable(send_json):
                    try:
                        await send_json({
                            "type": "user_transcript",
                            "text": event.text.strip(),
                        })
                    except Exception:
                        logger.warning(
                            "[%s] Offline VLM voice transcript delivery failed",
                            self.lanlan_name,
                        )
            await self._restore_core_asr_preview_after_final(
                external_turn_id,
                session_epoch=token.session_epoch,
            )
            # Re-fence: the restore above awaited a websocket send, and pinning
            # session_ref only protects the SESSION half of what was checked
            # before it. A game or text takeover landing inside that await moves
            # _voice_lease_owner / _voice_input_transition_generation without
            # necessarily replacing self.session, and this would still inject
            # the transcript and start an ordinary Core response after the route
            # had left Core (Codex P2). Same shape as the fence-notify-re-fence
            # order _fail_closed_voice_route owns.
            if not route_still_core():
                return
            # Await extra context within budget; discard if routing leaves Core meanwhile.
            turn_context = await self._collect_turn_context(
                turn_context_job, still_current=route_still_core,
            )
            # Synchronize with close+promotion itself, rather than sampling
            # final_swap_task once. A swap may begin during any awaited submit;
            # sharing this barrier means it cannot close the prepared session
            # until this final finishes, while a final arriving second observes
            # the promoted replacement. Bound the wait so the serial transcript
            # dispatcher cannot be held forever by a stuck swap.
            session_swap_lock = self._core_voice_session_swap_lock
            handoff_target = None
            try:
                await asyncio.wait_for(
                    session_swap_lock.acquire(),
                    timeout=self._core_voice_session_swap_barrier_timeout_s,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "[%s] Timed out waiting for Core voice hot-swap barrier; "
                    "dropping final fail-closed",
                    self.lanlan_name,
                )
                return
            try:
                if not route_still_core():
                    return

                # Re-read only while close+promotion is excluded. An unchanged
                # transition/ingress means a replacement session is the endpoint
                # for this same conversation, not an unrelated start.
                target_session = getattr(self, "session", None)
                if target_session is None:
                    return
                if target_session is not session_ref:
                    session_ref = target_session
                    prepare = getattr(
                        session_ref,
                        "prepare_external_voice_turn",
                        None,
                    )
                    if callable(prepare):
                        reconnected = await prepare(turn_id=external_turn_id)
                        if reconnected is True and not await (
                            self._restart_message_handler_after_session_reconnect(
                                session_ref
                            )
                        ):
                            return
                    if not route_still_core() or self.session is not session_ref:
                        return
                if turn_context_job is not None and session_ref is not turn_context_job.session:
                    # Replacement session selected: excluding knowledge resident in the old session no longer applies.
                    turn_context = None
                if multimodal_turn is None:
                    await self._submit_core_voice_turn(
                        event.text,
                        turn_id=external_turn_id,
                        session_ref=session_ref,
                        turn_context=turn_context,
                    )
                else:
                    get_delivery = getattr(
                        session_ref,
                        "get_multimodal_turn_delivery",
                        None,
                    )
                    delivery = (
                        get_delivery() if callable(get_delivery) else None
                    )
                    delivery_value = str(
                        getattr(delivery, "value", delivery) or "handoff_required"
                    )
                    if delivery_value == "direct_atomic":
                        submit_multimodal = getattr(
                            session_ref,
                            "submit_multimodal_turn",
                            None,
                        )
                        if not callable(submit_multimodal):
                            raise RuntimeError(
                                "DIRECT_MULTIMODAL_SUBMIT_UNAVAILABLE"
                            )
                        # Screen consent revoked since the freeze (e.g. during
                        # retrieval): only the user's own screenshots may go.
                        multimodal_turn = multimodal_turn_after_revocation(
                            multimodal_turn,
                            getattr(self, "_screen_consent_revocation_epoch", 0),
                        )
                        if multimodal_turn is None or visual_ownership_lost():
                            # Sending transcripts, restoring previews, and acquiring the swap gate all await after
                            # the earlier check. This is the final synchronous point
                            # before actually invoking the provider.
                            if multimodal_turn is not None:
                                note_visual_ownership_lost()
                            else:
                                note_screen_consent_revoked()
                            multimodal_turn = None
                            await self._submit_core_voice_turn(
                                event.text,
                                turn_id=external_turn_id,
                                session_ref=session_ref,
                                turn_context=turn_context,
                            )
                        else:
                            try:
                                await submit_multimodal(
                                    multimodal_turn.transcript,
                                    multimodal_turn.images,
                                    turn_id=multimodal_turn.turn_id,
                                    # The channel frozen with these frames,
                                    # not the one the session is on now: a
                                    # session-side read drifts to the next
                                    # utterance's channel across the trim /
                                    # queue / send awaits.
                                    source=multimodal_turn.source,
                                    # Gemini additionally awaits compression before sending,
                                    # allowing successor speech to take frame ownership there.
                                    # Same ownership criterion as offline handoff.
                                    visual_still_owned=lambda: not visual_ownership_lost(),
                                    # Screen consent is re-checked there too:
                                    # a revocation during that compression
                                    # keeps the live frames out, while the
                                    # user's own screenshots (by request_id)
                                    # still go.
                                    screen_consent_holds=(
                                        lambda turn=multimodal_turn: (
                                            multimodal_turn_consent_unrevoked(
                                                turn,
                                                getattr(
                                                    self,
                                                    "_screen_consent_revocation_epoch",
                                                    0,
                                                ),
                                            )
                                        )
                                    ),
                                    image_request_ids=tuple(
                                        multimodal_turn.image_request_ids or ()
                                    ),
                                )
                            except ResponseAdmissionRejected:
                                # Provider supersession (successor prepared and arbiter admission
                                # rejected this ticket) is later and more authoritative than
                                # Core invalidated. Rejection guarantees submitted items were
                                # fully deleted, leaving no provider trace, but this turn's text
                                # must not disappear with frames. If routing left Core,
                                # stop here without resubmitting or clearing successor pauses.
                                if not route_still_core():
                                    return
                                logger.info(
                                    "[%s] independent ASR turn %s lost its "
                                    "provider admission window; submitting "
                                    "transcript without its frames",
                                    self.lanlan_name,
                                    external_turn_id,
                                )
                                multimodal_turn = None
                                await self._submit_core_voice_turn(
                                    event.text,
                                    turn_id=external_turn_id,
                                    session_ref=session_ref,
                                    turn_context=turn_context,
                                )
                    else:
                        # Candidate connect must happen outside the swap lock so
                        # the healthy Realtime session remains usable until the
                        # replacement is ready.
                        handoff_target = session_ref
            finally:
                session_swap_lock.release()
            if handoff_target is not None:
                # A turn left without frames by a screen-consent revocation
                # needs no switch to the offline VLM; it goes as text here.
                multimodal_turn = multimodal_turn_after_revocation(
                    multimodal_turn,
                    getattr(self, "_screen_consent_revocation_epoch", 0),
                )
            if handoff_target is not None and (
                multimodal_turn is None or visual_ownership_lost()
            ):
                # Handoff also connects candidate sessions, taking longer than direct submission. Recheck ownership
                # after releasing the swap gate or the whole handoff moves frames for a successor.
                if multimodal_turn is None:
                    note_screen_consent_revoked()
                else:
                    note_visual_ownership_lost()
                handoff_target = None
                multimodal_turn = None
                await self._submit_core_voice_turn(
                    event.text,
                    turn_id=external_turn_id,
                    session_ref=session_ref,
                    turn_context=turn_context,
                )
            if handoff_target is not None:
                delivered = await self._handoff_to_offline_vlm_and_submit(
                    multimodal_turn,
                    expected_session=handoff_target,
                    prepared_session=prepared_session_ref,
                    operation_is_current=route_still_core,
                    cached_turns_before_final=cached_turns_before_final,
                    # Present only on the fast path where this round already uses offline;
                    # realtime-handoff candidate sessions do not exist at retrieval start, so None here.
                    turn_context=turn_context,
                    # Handoff awaits candidate connection, promotion, TTS startup, and tool synchronization.
                    # Carry ownership checks inside, never merge into
                    # operation_is_current, whose False abandons the whole turn; losing images should
                    # merely degrade to text-only.
                    visual_still_owned=lambda: not visual_ownership_lost(),
                )
                if not delivered and route_still_core():
                    await self.send_status(json.dumps({
                        "code": "ASR_MULTIMODAL_TURN_FAILED",
                        "details": {"stage": "offline_vlm_handoff"},
                    }))
                return bool(delivered)
            return True
        finally:
            if turn_context_job is not None:
                turn_context_job.cancel()
            self._abandon_core_voice_turn(
                external_turn_id,
                session_ref=session_ref,
            )

    async def _send_core_asr_preview(
        self,
        event: VoicePartialEvent,
        *,
        remember: bool = True,
    ) -> None:
        admission = assess_transcript(event.text, event.evidence, is_voice_source=True, final=False)
        if admission.disposition is TranscriptDisposition.HOLD:
            return
        preview_owner = self._core_asr_preview_turn_token
        if event.evidence is not None and preview_owner is not None and preview_owner != event.turn_token:
            return
        if (
            event.session_epoch != self._capture_ingress_token().session_epoch
            or self._voice_lease_owner != "core"
            or self._asr_route_mode != "independent"
            or not self._voice_input_accepts_pcm()
        ):
            return
        websocket_ref = getattr(self, "websocket", None)
        send_json = getattr(websocket_ref, "send_json", None)
        if not callable(send_json):
            return
        turn_id = str(
            getattr(self, "current_speech_id", None)
            or f"asr-preview-{event.session_epoch}"
        )
        payload = {
            "type": "user_transcript_preview",
            "text": event.text,
            "turn_id": turn_id,
        }
        # ``turn_id`` stays the Core speech id (unchanged legacy field). The
        # ASR turn identity travels in its own key so the frontend compares
        # like with like; it is omitted while no turn is prepared, which keeps
        # an unkeyed bubble on the pre-existing unconditional-removal path.
        preview_turn_id = self._core_asr_preview_turn_id
        if preview_turn_id:
            payload["asr_turn_id"] = preview_turn_id
        await send_json(payload)
        # ``remember=False`` is used by the repair re-send, which only mirrors
        # what the cache already holds: it must never write its own (possibly
        # older, since ``send_json`` above is awaited) text back over a partial
        # that landed in the meantime.
        if (
            remember
            and preview_turn_id
            and self._core_asr_preview_turn_id == preview_turn_id
        ):
            self._core_asr_preview_text = event.text

    async def _restore_core_asr_preview_after_final(
        self,
        finalized_turn_id: str,
        *,
        session_epoch: int,
    ) -> None:
        """Re-render a newer turn's preview erased by a late user_transcript.

        ``user_transcript`` is emitted by the injection path and carries no
        turn identity, so the frontend cannot tell whether it belongs to the
        bubble on screen; it removes the singleton preview unconditionally.
        When the accepted final arrives through the transcript dispatcher
        worker after the next turn already started streaming partials, that
        removal erases the newer turn's bubble. Re-send the newer turn's last
        preview text right behind the transcript on the ordered websocket so
        the bubble comes back immediately instead of waiting for whichever
        partial happens to arrive next.

        Owner and text are read here, after the injection await, never
        snapshotted before it: the injection yields, so the newer turn can
        stream further partials (or hand the bubble to a turn newer still)
        while it is in flight. Re-sending a pre-await snapshot would push the
        visible preview backwards -- until the next partial, or forever if the
        turn has stopped producing them.
        """
        preview_owner_turn_id = self._core_asr_preview_turn_id
        preview_owner_turn_token = getattr(
            self,
            "_core_asr_preview_turn_token",
            None,
        )
        preview_owner_text = self._core_asr_preview_text
        if (
            not preview_owner_turn_id
            or preview_owner_turn_token is None
            or not preview_owner_text
            or preview_owner_turn_id == finalized_turn_id
        ):
            return
        try:
            await self._send_core_asr_preview(
                VoicePartialEvent(
                    turn_token=preview_owner_turn_token,
                    text=preview_owner_text,
                ),
                remember=False,
            )
        except Exception:
            logger.debug(
                "[%s] independent ASR preview restore delivery failed",
                self.lanlan_name,
            )

    async def _send_core_asr_preview_clear(self, turn_id: str) -> None:
        """Ask the frontend to drop the streaming ASR preview bubble.

        Reuses the existing ``user_transcript_preview`` message with empty
        text as the clear signal: genuine partials are never empty (the ASR
        runtime strips and drops blank partials before ``on_partial``), so
        the frontend can treat an empty preview as removal without a new
        protocol message type. Identity note: finals reach Core through the
        transcript dispatcher's own worker task, so this clear can trail the
        NEXT turn's partials on the ordered websocket. It therefore carries
        ``asr_turn_id`` and the frontend drops the bubble only while that id
        still matches the displayed preview, which makes a stale clear a
        no-op instead of erasing the newer turn's bubble.
        """
        websocket_ref = getattr(self, "websocket", None)
        send_json = getattr(websocket_ref, "send_json", None)
        if not callable(send_json):
            return
        if self._core_asr_preview_turn_id == turn_id:
            self._core_asr_preview_text = ""
            self._core_asr_preview_turn_token = None
        try:
            await send_json(
                {
                    "type": "user_transcript_preview",
                    "text": "",
                    "turn_id": turn_id,
                    "asr_turn_id": turn_id,
                }
            )
        except Exception:
            logger.debug(
                "[%s] independent ASR preview clear delivery failed",
                self.lanlan_name,
            )

    async def _handle_core_asr_failure(self, event: AsrFailureEvent) -> None:
        source_identity = self._capture_core_asr_operation_identity()
        route_operation_generation = self._asr_route_operation_generation

        def failure_is_current() -> bool:
            return self._voice_input_recovery_failure_is_current(
                source_identity,
                event.session_epoch,
                event.ingress_token,
            )

        async with self._asr_notification_lock:
            if not failure_is_current():
                return

        # Registry cancellation may execute consumer callbacks. Those
        # callbacks are allowed to publish status/lifecycle notifications,
        # which acquire _asr_notification_lock themselves. Keep the entire
        # cancellation path outside that lock, and re-fence after releasing it
        # in case a newer route operation landed while this task was queued.
        if not failure_is_current():
            return
        self._set_microphone_route("blocked")
        self._invalidate_voice_pcm_sync("independent_asr_failure")
        post_transition_identity = self._capture_core_asr_operation_identity()
        await self._voice_input_registry.wait_idle()
        # Fail-safe for clients that never receive or never honour the
        # teardown notice (an older build, a third-party client, a
        # throttled background tab). The route is fail-closed for the rest
        # of the session, so stop accepting the PCM at ingress too. The
        # game owner is exempt: the galgame route holds the lease through
        # its built-in Registry consumer and must not be collaterally
        # revoked.
        # No notice of its own -- the BLOCKED lifecycle event that produced
        # this failure already reached the client.
        #
        # Re-captured AFTER this handler's own mutations, and that is the
        # whole point: ``source_identity`` was taken while the route was
        # still "independent", and the identity tuple carries
        # ``_asr_route_mode`` (plus ``_microphone_route_generation``, inside
        # the ingress token). Handing that pre-transition tuple to
        # ``still_current`` made the predicate false on ENTRY -- against a
        # transition this handler had itself performed two lines up -- so
        # _fail_closed_voice_route returned before the revoke and left a
        # live hardware microphone uploading into a dead route. The fence
        # exists to reject a COMPETING newer operation, never our own step.
        #
        # The sibling predicates dodge this by testing the route mode
        # ABSOLUTELY (``_asr_route_mode == "blocked"``) rather than against
        # a captured value; a full-tuple comparison cannot, so it has to be
        # re-based here instead.
        await self._fail_closed_voice_route(
            "independent_asr_failure",
            operation_generation=route_operation_generation,
            still_current=lambda: self._core_asr_operation_identity_matches(
                post_transition_identity
            ),
            status=(
                AsrStatusEvent(
                    code=event.code,
                    provider=event.provider,
                    session_epoch=event.session_epoch,
                    reason=event.reason,
                    # The failure token was validated before this handler's
                    # own independent -> blocked transition. Rebase only its
                    # route generation to that transition so the status still
                    # carries the original lease/session identity while a
                    # competing route change remains fenced.
                    ingress_token=(
                        replace(
                            event.ingress_token,
                            route_generation=(
                                self._core_asr_identity_ingress_token(
                                    post_transition_identity
                                ).route_generation
                            ),
                        )
                        if event.ingress_token is not None
                        else None
                    ),
                )
                if event.code in {
                    "ASR_INPUT_DELIVERY_FAILED",
                    "ASR_INPUT_DELIVERY_UNCERTAIN",
                    "ASR_INDEPENDENT_FAILED",
                    "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
                }
                else None
            ),
        )

    def _asr_recovery_notice_is_current(self, event) -> bool:
        """Recovery notices retain their captured lease, including after failure."""
        return event.recovery_id is None or (
            event.lease_generation is not None
            and event.lease_generation == self._voice_lease_generation
            and event.route_generation is not None
            and event.route_generation == self._capture_ingress_token().route_generation
            and self._voice_lease_owner == "core"
            and not self._voice_lease_hard_muted
        )

    @staticmethod
    def _asr_recovery_notice_details(event) -> dict:
        if event.recovery_id is None:
            return {}
        return {
            "recovery_id": event.recovery_id,
            "lease_generation": event.lease_generation,
            "route_generation": event.route_generation,
            "session_epoch": (
                event.recovery_session_epoch
                if event.recovery_session_epoch is not None else event.session_epoch
            ),
            "buffering": event.buffering,
        }

    async def _send_core_asr_status(self, event: AsrStatusEvent) -> None:
        source_identity = self._capture_core_asr_operation_identity()
        async with self._asr_notification_lock:
            current_token = self._core_asr_identity_ingress_token(source_identity)
            if (
                not self._core_asr_operation_identity_matches(source_identity)
                or event.session_epoch
                != current_token.session_epoch
                or (
                    event.ingress_token is not None
                    and event.code
                    in {
                        "ASR_INDEPENDENT_FAILED",
                        "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
                    }
                    and not self._voice_input_recovery_failure_is_current(
                        source_identity,
                        event.session_epoch,
                        event.ingress_token,
                    )
                )
            ):
                return
            if not self._asr_recovery_notice_is_current(event):
                return
            delivery_failure = event.code in {
                "ASR_INPUT_DELIVERY_FAILED", "ASR_INPUT_DELIVERY_UNCERTAIN",
            }
            # Independent-ASR failures can arrive through two notification
            # paths for the same runtime event: the failure callback emits the
            # status before revoking the lease, then the worker callback may
            # publish its queued status after that callback returns.  Keep the
            # pre-revoke ordering, but keep separate per-plane delivery
            # ledgers for the primary and recovery notices.  A retry can then
            # fill only the plane that failed, while the route-operation
            # generation lets a later recovery episode reuse the same session
            # epoch without being hidden by an old ledger.
            independent_failure_notice = None
            independent_failure_progress = None
            if event.code in {
                "ASR_INDEPENDENT_FAILED",
                "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
            }:
                independent_failure_notice = (
                    event.code,
                    event.provider,
                    event.session_epoch,
                    self._asr_route_operation_generation,
                )
                stored_progress = getattr(
                    self, "_voice_independent_failure_delivery", None
                )
                if (
                    stored_progress is None
                    or stored_progress[0] != independent_failure_notice
                ):
                    stored_progress = (
                        independent_failure_notice,
                        {"primary": set(), "recovery": set()},
                    )
                    self._voice_independent_failure_delivery = stored_progress
                independent_failure_progress = stored_progress[1]
                if all(
                    plane in independent_failure_progress["primary"]
                    for plane in ("display_delivered", "voice_owner_settled")
                ) and all(
                    plane in independent_failure_progress["recovery"]
                    for plane in ("display_delivered", "voice_owner_settled")
                ):
                    return
            # The failure callback may rebase the token's route generation
            # while moving the route to ``blocked``.  The subsequent worker
            # status still carries the original token, so using the full
            # event/operation identity here would treat one failure as two
            # notices.  Session epoch plus code/provider is the stable
            # identity of one runtime failure; a later recovery creates a
            # new epoch before it can reuse this key.
            notice = (event.code, event.provider, event.session_epoch)
            if (delivery_failure
                    and getattr(self, "_voice_delivery_failure_notice", None) == notice):
                return
            status_details = {
                "provider": event.provider,
                "session_epoch": event.session_epoch,
            }
            if event.reason:
                status_details["reason"] = event.reason
            if event.code in {
                "ASR_INDEPENDENT_FAILED",
                "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE",
            }:
                status_details["lease_generation"] = (
                    event.ingress_token.lease_generation
                    if event.ingress_token is not None
                    else self._voice_lease_generation
                )
            delivered = await self._send_voice_control_status(
                json.dumps(
                    {
                        "code": event.code,
                        "details": {
                            **status_details,
                            **self._asr_recovery_notice_details(event),
                        },
                    }
                ),
                progress=(None, independent_failure_progress["primary"])
                if independent_failure_progress is not None
                else None,
                still_current=lambda: (
                    self._core_asr_operation_identity_matches(source_identity)
                    and self._asr_recovery_notice_is_current(event)
                ),
            )
            if (delivery_failure and any(delivered)
                    and self._core_asr_operation_identity_matches(source_identity)):
                self._voice_delivery_failure_notice = notice
            if event.code == "ASR_INDEPENDENT_READY":
                logger.info("[voice-recovery] transport_ready session_epoch=%s", event.session_epoch)
                # A transport-ready callback is not sufficient on its own:
                # the lease or route may have changed while the ASR task was
                # connecting.  Only advertise readiness for the currently
                # owned, unmuted independent route and a live session.
                ready_allowed = self._voice_input_ready_is_current(
                    source_identity,
                    event.session_epoch,
                )
                if not ready_allowed:
                    logger.info("[voice-recovery] ready_suppressed session_epoch=%s", event.session_epoch)
                    return
                # Re-capture immediately before emission to fence changes
                # made while preparing the notification.
                if not self._voice_input_ready_is_current(
                    source_identity,
                    event.session_epoch,
                ):
                    logger.info("[voice-recovery] ready_suppressed_stale session_epoch=%s", event.session_epoch)
                    return
                logger.info("[voice-recovery] ready_emitting session_epoch=%s lease_generation=%s", event.session_epoch, self._voice_lease_generation)
                await self._send_voice_control_status(
                    json.dumps({"code": "VOICE_INPUT_READY", "details": {"session_epoch": event.session_epoch, "lease_generation": self._voice_lease_generation}}),
                    still_current=lambda: self._voice_input_ready_is_current(
                        source_identity,
                        event.session_epoch,
                    ),
                )
            elif event.code in {"ASR_INDEPENDENT_FAILED", "ASR_INDEPENDENT_PROVIDER_UNAVAILABLE"}:
                logger.info("[voice-recovery] failure session_epoch=%s code=%s", event.session_epoch, event.code)
                # The original status send above is an await; re-check before
                # publishing the recovery-failure identity used by the frontend.
                recovery_lease_generation = (
                    event.ingress_token.lease_generation
                    if event.ingress_token is not None
                    else self._voice_lease_generation
                )
                if not self._voice_input_recovery_failure_is_current(
                    source_identity,
                    event.session_epoch,
                    event.ingress_token,
                ):
                    logger.info(
                        "[voice-recovery] failure_suppressed_stale session_epoch=%s lease_generation=%s",
                        event.session_epoch,
                        recovery_lease_generation,
                    )
                    return
                logger.info(
                    "[voice-recovery] failure_emitting session_epoch=%s lease_generation=%s",
                    event.session_epoch,
                    recovery_lease_generation,
                )
                await self._send_voice_control_status(
                    json.dumps(
                        {
                            "code": "VOICE_INPUT_RECOVERY_FAILED",
                            "details": {
                                "session_epoch": event.session_epoch,
                                "lease_generation": recovery_lease_generation,
                                "reason": "ASR_INDEPENDENT_FAILED",
                            },
                        }
                    ),
                    progress=(None, independent_failure_progress["recovery"]),
                    still_current=lambda: self._voice_input_recovery_failure_is_current(
                        source_identity,
                        event.session_epoch,
                        event.ingress_token,
                    ) and self._asr_recovery_notice_is_current(event),
                )

    async def _send_core_asr_lifecycle(
        self,
        event: AsrLifecycleNotification,
    ) -> None:
        source_identity = self._capture_core_asr_operation_identity()
        async with self._asr_notification_lock:
            if (
                not self._core_asr_operation_identity_matches(source_identity)
                or event.session_epoch
                != self._core_asr_identity_ingress_token(source_identity).session_epoch
            ):
                return
            if not self._asr_recovery_notice_is_current(event):
                return
            await self._send_voice_control_status(
                json.dumps(
                    {
                        "code": "ASR_LIFECYCLE_STATE",
                        "details": {
                            "provider": event.provider,
                            "state": event.state,
                            "route_mode": self._asr_route_mode,
                            "session_epoch": event.session_epoch,
                            **({"reason": event.reason} if event.reason else {}),
                            **self._asr_recovery_notice_details(event),
                        },
                    }
                ),
                still_current=lambda: (
                    self._core_asr_operation_identity_matches(source_identity)
                    and self._asr_recovery_notice_is_current(event)
                ),
            )

    async def _wait_asr_transcript_dispatch_idle(self) -> None:
        """Test seam: await Core-side transcript dispatch quiescence.

        Production code never needs this; tests use it to order assertions
        after the serial dispatch worker drains. Delegates to the ASR
        component's allow-listed public API.
        """

        await self._asr_runtime.wait_transcript_idle()
        await self._voice_input_registry.wait_idle()
