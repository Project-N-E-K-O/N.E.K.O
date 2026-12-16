"""Core-side microphone ingress and independent-ASR bridge.

This module owns Core session, MicLease, queue, hot-swap, and transcript
delivery concerns. Provider sessions and endpointing remain encapsulated by
``main_logic.asr_client.runtime.IndependentAsrRuntime``.

Domain implementations are organized into registered owner submodules
(``asr_multimodal``, ``asr_activation``, ``asr_audio_ingress``,
``asr_turn_dispatch``) while ``AsrRuntimeMixin`` remains the single mixin
class and test-patch facade. Extracted helpers resolve patchable facade
symbols lazily through function-local ``from . import asr_runtime`` imports.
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
from main_logic.session_state import (
    set_manager_hot_swap_imminent,
    set_manager_voice_turn_wrap_up_hold,
)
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
from . import asr_activation as _asr_activation
from . import asr_audio_ingress as _asr_audio_ingress
from . import asr_multimodal as _asr_multimodal
from . import asr_turn_dispatch as _asr_turn_dispatch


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
        return _asr_multimodal._discard_independent_live_frames(self)

    def _stage_independent_visual_frame(
        self,
        image_b64: str,
        *,
        source: str,
        request_id: str | None,
        captured_at: float,
        consent_epoch: int | None = None,
    ) -> bool:
        return _asr_multimodal._stage_independent_visual_frame(self, image_b64, source=source, request_id=request_id, captured_at=captured_at, consent_epoch=consent_epoch)

    def _current_turn_onset_for_prerecord(self) -> float | None:
        return _asr_multimodal._current_turn_onset_for_prerecord(self)

    def _retain_prerecord_visual_frame(
        self,
        frame: _IndependentVisualFrame,
    ) -> None:
        return _asr_multimodal._retain_prerecord_visual_frame(self, frame)

    def _mark_independent_asr_endpoint_if_sealed(self) -> None:
        return _asr_multimodal._mark_independent_asr_endpoint_if_sealed(self)

    def _track_independent_visual_validation_task(
        self,
        task: asyncio.Task,
        *,
        captured_at: object,
    ) -> bool:
        return _asr_multimodal._track_independent_visual_validation_task(self, task, captured_at=captured_at)

    @staticmethod
    def _bind_visual_validation_task(
        record: _CoreMultimodalTurnRecord,
        task: asyncio.Task,
        captured_at: float,
    ) -> None:
        return _asr_multimodal._bind_visual_validation_task(record, task, captured_at)

    def _active_multimodal_turn_record(self):
        return _asr_multimodal._active_multimodal_turn_record(self)

    def _stash_prerecord_visual_validation_task(
        self,
        task: asyncio.Task,
        captured_at: float,
    ) -> None:
        return _asr_multimodal._stash_prerecord_visual_validation_task(self, task, captured_at)

    def _attach_prerecord_visual_validation_tasks(
        self,
        record: _CoreMultimodalTurnRecord,
    ) -> None:
        return _asr_multimodal._attach_prerecord_visual_validation_tasks(self, record)

    async def _await_independent_visual_validation_tasks(
        self,
        turn_id: str,
    ) -> None:
        return await _asr_multimodal._await_independent_visual_validation_tasks(self, turn_id)

    def _begin_core_multimodal_turn(
        self,
        turn_id: str,
        token: VoiceTurnToken,
    ) -> None:
        return _asr_multimodal._begin_core_multimodal_turn(self, turn_id, token)

    def _snapshot_core_multimodal_turn(
        self,
        turn_id: str,
        transcript: str,
    ) -> MultimodalTurn | None:
        return _asr_multimodal._snapshot_core_multimodal_turn(self, turn_id, transcript)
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
        return await _asr_activation._handle_voice_identity_control(self, message, connection_id=connection_id)

    async def set_voice_input_suppressed(
        self,
        reason: str,
        *,
        suppressed: bool,
    ) -> None:
        """Apply an application-level PCM gate without becoming a consumer."""
        return await _asr_activation.set_voice_input_suppressed(self, reason, suppressed=suppressed)

    async def set_speaker_verifier_factory(
        self,
        factory: SpeakerShadowFactory | None,
        *,
        activation_generation: str,
    ) -> bool | VoiceIdentityActivationResult:
        """Update future and active independent-ASR speaker verification."""
        return await _asr_activation.set_speaker_verifier_factory(self, factory, activation_generation=activation_generation)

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
        return await _asr_activation.set_active_session_interception_factory(self, factory, interception_required=interception_required, installation=installation)

    def require_active_session_interception(self) -> int:
        """Synchronously revoke the current interception authority.

        App lifecycle code calls this before replacing profile/model
        authority.  Clearing the bridge and setting the policy bit happen
        before the next audio frame can be accepted; retirement of the old
        session runtime is scheduled separately and therefore cannot reopen
        the raw outlet while an async close is pending.
        """
        return _asr_activation.require_active_session_interception(self)

    def active_session_interception_policy_token(self) -> int:
        """Read the explicit revocation fence, separate from runtime retirement.

        Bridge replacement and temporary route invalidation do not grant or
        revoke application authority. Both synchronous authority-require
        interfaces advance this token before they revoke output.
        """
        return _asr_activation.active_session_interception_policy_token(self)

    async def _intercept_active_session_frame(
        self,
        frame: AudioFrame,
        generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
    ) -> InterceptionResult | None:
        return await _asr_activation._intercept_active_session_frame(self, frame, generation, context)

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
        return _asr_activation.require_voice_session_activation(self, activation_generation=activation_generation)

    def voice_session_activation_policy_token(self) -> int:
        """Return the synchronous fence required by an async authority write."""
        return _asr_activation.voice_session_activation_policy_token(self)

    async def set_voice_session_activation_factory(
        self,
        factory: VoiceSessionActivationFactory | None,
        *,
        activation_generation: str,
        activation_required: bool = False,
        expected_policy_revision: int | None = None,
    ) -> VoiceIdentityActivationResult:
        """Replace the Owner activation authority for future microphone PCM."""
        return await _asr_activation.set_voice_session_activation_factory(self, factory, activation_generation=activation_generation, activation_required=activation_required, expected_policy_revision=expected_policy_revision)

    def _capture_voice_session_activation_generation(
        self,
    ) -> ActivationGeneration:
        return _asr_activation._capture_voice_session_activation_generation(self)

    def _voice_activation_handoff_context(self) -> tuple[object, ...]:
        return _asr_activation._voice_activation_handoff_context(self)

    def _voice_activation_handoff_is_current(
        self, ticket: _VoiceActivationHandoff, *, allow_promoted: bool = False
    ) -> bool:
        return _asr_activation._voice_activation_handoff_is_current(self, ticket, allow_promoted=allow_promoted)

    async def _begin_voice_activation_handoff(
        self, target_session: object
    ) -> _VoiceActivationHandoff | Literal[False] | None:
        return await _asr_activation._begin_voice_activation_handoff(self, target_session)

    async def _expire_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff
    ) -> None:
        return await _asr_activation._expire_voice_activation_handoff(self, ticket)

    def _mark_voice_activation_handoff_irreversible(
        self, ticket: _VoiceActivationHandoff
    ) -> bool:
        return _asr_activation._mark_voice_activation_handoff_irreversible(self, ticket)

    async def _commit_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff
    ) -> bool:
        return await _asr_activation._commit_voice_activation_handoff(self, ticket)

    async def _abort_voice_activation_handoff(
        self, ticket: _VoiceActivationHandoff, *, reason: str
    ) -> None:
        return await _asr_activation._abort_voice_activation_handoff(self, ticket, reason=reason)

    async def _settle_voice_activation_abort(
        self, ticket: _VoiceActivationHandoff, *, restore: bool, reason: str
    ) -> None:
        return await _asr_activation._settle_voice_activation_abort(self, ticket, restore=restore, reason=reason)

    async def _retire_unsafe_voice_activation_transport(
        self, ticket: _VoiceActivationHandoff, *, reason: str
    ) -> None:
        return await _asr_activation._retire_unsafe_voice_activation_transport(self, ticket, reason=reason)

    def _retire_native_voice_activation_session(
        self, source: object, *, connection_generation: int | None
    ) -> asyncio.Task[Any] | None:
        return _asr_activation._retire_native_voice_activation_session(self, source, connection_generation=connection_generation)

    def _voice_activation_capture_watermark(self) -> float | None:
        return _asr_activation._voice_activation_capture_watermark(self)

    async def _prepare_voice_session_activation_runtime(
        self,
        runtime: VoiceSessionActivationRuntime,
        generation: ActivationGeneration,
    ) -> None:
        return await _asr_activation._prepare_voice_session_activation_runtime(self, runtime, generation)

    def _on_voice_session_activation_status(
        self,
        generation: ActivationGeneration,
        decision: ActivationDecision,
    ) -> None:
        return _asr_activation._on_voice_session_activation_status(self, generation, decision)

    def _revoke_voice_activation_prefix(
        self,
        generation: ActivationGeneration,
        reason: str,
        *,
        notify_failure: bool = True,
    ) -> None:
        return _asr_activation._revoke_voice_activation_prefix(self, generation, reason, notify_failure=notify_failure)

    async def _send_voice_session_activation_status(
        self,
        generation: ActivationGeneration,
        decision: ActivationDecision,
        status_revision: int,
    ) -> None:
        return await _asr_activation._send_voice_session_activation_status(self, generation, decision, status_revision)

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
        set_manager_voice_turn_wrap_up_hold(self, turn_id)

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
        set_manager_voice_turn_wrap_up_hold(self, None)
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
        return _asr_audio_ingress._ensure_audio_stream_worker(self)

    def _clear_audio_stream_queue(self, reason: str) -> None:
        return _asr_audio_ingress._clear_audio_stream_queue(self, reason)

    def _cancel_audio_stream_worker(self, reason: str) -> None:
        return _asr_audio_ingress._cancel_audio_stream_worker(self, reason)

    async def _send_voice_control_status(
        self,
        message: str,
        *,
        progress: tuple[object, set[str]] | None = None,
        still_current: Callable[[], bool] | None = None,
    ) -> tuple[bool, bool]:
        return await _asr_audio_ingress._send_voice_control_status(self, message, progress=progress, still_current=still_current)

    async def _maybe_signal_voice_lease_resync(self) -> None:
        return await _asr_audio_ingress._maybe_signal_voice_lease_resync(self)

    def _voice_lease_resync_episode(
        self,
    ) -> tuple[str, int, bool, str, int] | None:
        return _asr_audio_ingress._voice_lease_resync_episode(self)

    async def _maybe_signal_blocked_text_mode_microphone(self) -> None:
        return await _asr_audio_ingress._maybe_signal_blocked_text_mode_microphone(self)

    def _blocked_text_mode_microphone_episode(
        self,
    ) -> tuple[int, str, int, int, object] | None:
        return _asr_audio_ingress._blocked_text_mode_microphone_episode(self)

    def _note_queued_native_realtime_ingress_activity(
        self,
        frame: _QueuedMicFrame,
    ) -> None:
        return _asr_audio_ingress._note_queued_native_realtime_ingress_activity(self, frame)

    async def _enqueue_audio_stream_data(self, message: dict) -> None:
        return await _asr_audio_ingress._enqueue_audio_stream_data(self, message)

    async def _audio_stream_worker_loop(self) -> None:
        return await _asr_audio_ingress._audio_stream_worker_loop(self)

    def _reserve_hot_swap_ingress_sequence(self) -> int:
        return _asr_audio_ingress._reserve_hot_swap_ingress_sequence(self)

    def _complete_hot_swap_ingress_sequence(self, sequence: int) -> None:
        return _asr_audio_ingress._complete_hot_swap_ingress_sequence(self, sequence)

    def _hot_swap_cutoff_complete(self, cutoff: int) -> bool:
        return _asr_audio_ingress._hot_swap_cutoff_complete(self, cutoff)

    def _rebind_hot_swap_ingress_token(
        self,
        token: VoiceIngressToken,
        *,
        audio_stream_epoch: int,
    ) -> VoiceIngressToken | None:
        return _asr_audio_ingress._rebind_hot_swap_ingress_token(self, token, audio_stream_epoch=audio_stream_epoch)

    async def _fail_voice_input_pipeline(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> None:
        return await _asr_audio_ingress._fail_voice_input_pipeline(self, ingress_token=ingress_token, session_ref=session_ref, audio_epoch=audio_epoch, pipeline_ref=pipeline_ref)

    async def _fail_voice_input_pipeline_locked(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> None:
        return await _asr_audio_ingress._fail_voice_input_pipeline_locked(self, ingress_token=ingress_token, session_ref=session_ref, audio_epoch=audio_epoch, pipeline_ref=pipeline_ref)

    def _commit_voice_input_pipeline_failure(
        self,
        *,
        ingress_token: VoiceIngressToken,
        session_ref: object,
        audio_epoch: int,
        pipeline_ref: VoiceInputAudioPipeline,
    ) -> _VoiceInputPipelineFailure | None:
        return _asr_audio_ingress._commit_voice_input_pipeline_failure(self, ingress_token=ingress_token, session_ref=session_ref, audio_epoch=audio_epoch, pipeline_ref=pipeline_ref)

    async def _finish_voice_input_pipeline_failure(
        self,
        failure: "_VoiceInputPipelineFailure",
    ) -> None:
        return await _asr_audio_ingress._finish_voice_input_pipeline_failure(self, failure)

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
        return await _asr_audio_ingress._process_microphone_stream_data(self, message, ingress_token=ingress_token, audio_stream_epoch=audio_stream_epoch, ingress_sequence=ingress_sequence, received_at=received_at, captured_at=captured_at, validated_pcm16=validated_pcm16, validated_source_rate_hz=validated_source_rate_hz)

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
        return await _asr_audio_ingress._route_microphone_audio(self, pcm16, sample_rate_hz=sample_rate_hz, speech_probability=speech_probability, rnnoise_available=rnnoise_available, rnnoise_evidence=rnnoise_evidence, ingress_token=ingress_token, received_at=received_at, captured_at=captured_at)

    async def _route_voice_session_activation_output(
        self,
        frame: AudioFrame,
        generation: ActivationGeneration,
    ) -> OutputCommit:
        return await _asr_activation._route_voice_session_activation_output(self, frame, generation)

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
        return _asr_activation._recover_interception_capture(self, generation)

    def _interception_capture_is_terminal(self, generation: ActivationGeneration) -> bool:
        return _asr_activation._interception_capture_is_terminal(self, generation)

    async def _route_interception_events(
        self, result: InterceptionResult, generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
        bridge: ActiveSessionInterceptionBridge,
    ) -> OutputCommit:
        return await _asr_activation._route_interception_events(self, result, generation, context, bridge)

    async def finish_active_session_interception(
        self, *, generation: ActivationGeneration,
        context: VoiceSessionActivationRouteContext,
    ) -> OutputCommit:
        """Explicit normal capture end, before permission/route revocation.

        The caller first stops capture and drains the activation writer. Mute,
        cancellation and authority replacement use immediate retirement instead.
        """
        return await _asr_activation.finish_active_session_interception(self, generation=generation, context=context)

    async def _finish_normal_microphone_capture(self) -> bool:
        return await _asr_activation._finish_normal_microphone_capture(self)

    async def _reconnect_native_voice_session_for_activation(
        self,
        generation: ActivationGeneration,
        ingress_token: VoiceIngressToken | None,
    ) -> bool:
        return await _asr_activation._reconnect_native_voice_session_for_activation(self, generation, ingress_token)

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
        return await _asr_audio_ingress._route_microphone_audio_unfiltered(self, pcm16, sample_rate_hz=sample_rate_hz, speech_probability=speech_probability, rnnoise_available=rnnoise_available, rnnoise_evidence=rnnoise_evidence, ingress_token=ingress_token, captured_at=captured_at, preserve_prefix=preserve_prefix, require_output_commit=require_output_commit, interception_bridge=interception_bridge, delivery=delivery)

    def _record_omni_microphone_audio(self, byte_count: int) -> None:
        return _asr_audio_ingress._record_omni_microphone_audio(self, byte_count)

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
                        set_manager_hot_swap_imminent(self, False)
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
                    set_manager_hot_swap_imminent(self, False)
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
        return _asr_audio_ingress._invalidate_voice_pcm_sync(self, reason, keep_turns=keep_turns)

    async def _apply_voice_lease_state(
        self,
        *,
        owner: str,
        hard_muted: bool,
        focus_suppressed: bool,
        reason: str,
        force_abort: bool,
    ) -> None:
        return await _asr_audio_ingress._apply_voice_lease_state(self, owner=owner, hard_muted=hard_muted, focus_suppressed=focus_suppressed, reason=reason, force_abort=force_abort)

    async def _suspend_independent_voice_input_for_game(self) -> None:
        return await _asr_audio_ingress._suspend_independent_voice_input_for_game(self)

    async def _resume_independent_voice_input_after_game(self) -> None:
        return await _asr_audio_ingress._resume_independent_voice_input_after_game(self)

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
        return await _asr_audio_ingress._handle_voice_input_control(self, event, lease_generation, owner=owner, hard_muted=hard_muted, focus_suppressed=focus_suppressed)

    async def _handle_core_asr_turn_abandoned(self, token: VoiceTurnToken) -> None:
        return await _asr_turn_dispatch._handle_core_asr_turn_abandoned(self, token)

    def _independent_asr_user_turn_active(self) -> bool:
        return _asr_turn_dispatch._independent_asr_user_turn_active(self)

    def _current_wake_name_correction(self) -> _WakeNameCorrection | None:
        return _asr_turn_dispatch._current_wake_name_correction(self)

    def _wake_name_correction_for_turn(
        self, token: VoiceTurnToken,
    ) -> _WakeNameCorrection | None:
        return _asr_turn_dispatch._wake_name_correction_for_turn(self, token)

    def _clear_wake_name_correction(
        self, ticket: _WakeNameCorrection | None,
    ) -> None:
        # Cleanup after an await belongs only to the ticket captured before it.
        return _asr_turn_dispatch._clear_wake_name_correction(self, ticket)

    def _preserve_wake_name_correction_after_delivery_revision(self) -> None:
        return _asr_turn_dispatch._preserve_wake_name_correction_after_delivery_revision(self)

    async def _prepare_voice_input_turn(self, token: VoiceTurnToken) -> bool:
        return await _asr_turn_dispatch._prepare_voice_input_turn(self, token)

    async def _dispatch_voice_input_partial(
        self,
        event: VoicePartialEvent,
    ) -> None:
        return await _asr_turn_dispatch._dispatch_voice_input_partial(self, event)

    async def _dispatch_voice_input_final(
        self,
        event: VoiceTranscriptEvent,
    ) -> bool:
        return await _asr_turn_dispatch._dispatch_voice_input_final(self, event)

    async def _cancel_core_chat_voice_turn(
        self,
        context: CoreChatTurnContext,
        reason: str,
    ) -> None:
        return await _asr_turn_dispatch._cancel_core_chat_voice_turn(self, context, reason)

    async def _prepare_core_voice_turn(
        self,
        token: VoiceTurnToken,
        *,
        session_ref: object | None = None,
        abandon_on_failure: bool = True,
    ) -> bool:
        return await _asr_turn_dispatch._prepare_core_voice_turn(self, token, session_ref=session_ref, abandon_on_failure=abandon_on_failure)

    async def _submit_core_voice_turn(
        self,
        text: str,
        *,
        turn_id: str,
        session_ref: object | None = None,
        turn_context=None,
    ) -> None:
        return await _asr_turn_dispatch._submit_core_voice_turn(self, text, turn_id=turn_id, session_ref=session_ref, turn_context=turn_context)

    async def _dispatch_core_asr_transcript(
        self,
        event: VoiceTranscriptEvent,
        *,
        session_ref: object | None = None,
        source_game_route_identity: tuple[str, str, str] | None = None,
    ) -> bool | None:
        return await _asr_turn_dispatch._dispatch_core_asr_transcript(self, event, session_ref=session_ref, source_game_route_identity=source_game_route_identity)

    async def _send_core_asr_preview(
        self,
        event: VoicePartialEvent,
        *,
        remember: bool = True,
    ) -> None:
        return await _asr_turn_dispatch._send_core_asr_preview(self, event, remember=remember)

    async def _restore_core_asr_preview_after_final(
        self,
        finalized_turn_id: str,
        *,
        session_epoch: int,
    ) -> None:
        return await _asr_turn_dispatch._restore_core_asr_preview_after_final(self, finalized_turn_id, session_epoch=session_epoch)

    async def _send_core_asr_preview_clear(self, turn_id: str) -> None:
        return await _asr_turn_dispatch._send_core_asr_preview_clear(self, turn_id)

    async def _handle_core_asr_failure(self, event: AsrFailureEvent) -> None:
        return await _asr_turn_dispatch._handle_core_asr_failure(self, event)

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
        return await _asr_turn_dispatch._send_core_asr_lifecycle(self, event)

    async def _wait_asr_transcript_dispatch_idle(self) -> None:
        return await _asr_turn_dispatch._wait_asr_transcript_dispatch_idle(self)
