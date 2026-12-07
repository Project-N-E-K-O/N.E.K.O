"""Provider-neutral ownership records for a main TTS worker and its queues."""

import asyncio

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

MAX_LIVE_TTS_RUNTIMES = 5

# Bound a single frame while preserving its header/payload ordering on cancel.
TTS_FRAME_WRITE_TIMEOUT_SECONDS = 5.0
TTS_SOCKET_CLOSE_TIMEOUT_SECONDS = 1.0
TTS_HANDLER_CANCEL_GRACE_SECONDS = 2.0

# Following the "disable TTS" switch in a live session (TtsLifecycleMixin.
# schedule_tts_switch_follow). The switch has to stay put for the cooldown
# before anything happens, so a mute clicked on and off again changes nothing;
# then the session has to stay idle for the settle time, so a reply whose
# audio has not reached the speakers yet is not cut.
TTS_SWITCH_COOLDOWN_SECONDS = 5.0
TTS_SWITCH_SETTLE_SECONDS = 1.0
TTS_SWITCH_POLL_SECONDS = 0.25


class TtsCapacityError(RuntimeError):
    """The bounded main TTS worker pool cannot admit another runtime."""


@dataclass(eq=False)
class TtsRuntimeRecord:
    thread: Any
    request_queue: Any
    response_queue: Any
    handler: asyncio.Task | None = None
    retired: bool = False
    shutdown_sent: bool = False
    supports_runtime_overlap: bool = True
    audio_done_timeout_ms: int | None = None
    cleanup_task: asyncio.Task | None = None
    fallback_task: asyncio.Task | None = None
    cleanup_complete: asyncio.Event = field(default_factory=asyncio.Event)
    handoff_safe: asyncio.Event = field(default_factory=asyncio.Event)


# Task-local identity also follows notifications scheduled by a handler. A late
# task cannot acquire the replacement runtime simply by rereading the manager.
tts_output_runtime: ContextVar[TtsRuntimeRecord | None] = ContextVar(
    "tts_output_runtime", default=None
)
