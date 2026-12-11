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

"""Shared TTS infrastructure: audio resampling, sentence pipeline, queue proxy."""

import numpy as np
import soxr
import time
import json
import re
import os
import math
import asyncio
import queue as _queue_mod
from collections import deque
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

# Shutdown sentinel: core.py signals the worker to exit its main loop via request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
# Do not reuse (None, None), which already means "this utterance ended; flush/commit the buffer" (see _non_bistream_tts_main_loop and the step/qwen
# worker sid is None branch). These two meanings must remain distinct.
#
TTS_SHUTDOWN_SENTINEL = "__shutdown__"

# The current speech's audio stream is closed: an internal sentinel from worker → core, which core converts into the downstream
# {"type": "audio_done", "speech_id": ...}. Like ("__ready__", bool) /
# ("__error__", msg), this is a tuple of len==2 consumed by
# tts_response_handler in main_logic/core/tts_runtime.py.
TTS_AUDIO_DONE_SENTINEL = "__audio_done__"

# Soft-flush sentinel: core sends request_queue.put((TTS_SOFT_FLUSH_SENTINEL, speech_id))
# to tell the worker "text for this turn has paused; synthesize what is buffered first." This is not finalization:
# do not send audio_done or change core's done bookkeeping; more text may arrive later under the same speech_id,
# and the worker must continue speaking. Send it only to providers marked soft_flush=True in TTS_PROVIDER_REGISTRY —
# an unaware worker treats an unfamiliar sid as a new turn, so core filters by capability instead of broadcasting.
# Background: with realtime speech + custom TTS, core sends this only when the provider's response.done arrives
# (None, None), while some providers (such as lanlan.app's Gemini proxy) wait until their own unused
# audio finishes before sending done, leaving the final sentence stuck in CosyVoice until the user's next turn.
TTS_SOFT_FLUSH_SENTINEL = "__soft_flush__"

# Preconnect sentinel: core sends request_queue.put((TTS_PRECONNECT_SENTINEL, None)) when a reply's LLM request
# starts, so a worker that opens one socket per speech can have that socket ready by the time the first text
# arrives instead of connecting after it. The socket is not bound to any speech id: the next new speech adopts
# it, and the worker closes it on its own if nothing adopts it in time. Like the soft flush, send it only to
# workers whose callable carries ``supports_preconnect = True``; an unaware worker reads it as a speech id.
TTS_PRECONNECT_SENTINEL = "__preconnect__"


class AudioDoneEmitter:
    """One-shot per-speech "audio stream closed" signal for the frontend.

    The frontend treats the signal as authoritative and finalizes lip-sync the
    moment it arrives, so ordering is a hard requirement: enqueue it only after
    the last audio chunk of that speech has already been put on the same
    response queue. A missing signal is a tolerated degradation (the frontend
    falls back to its own give-up timer); an early or mis-attributed one is the
    exact defect this signal exists to remove.

    Interrupted speech is never signalled — interrupts own a separate cancel
    channel. Callers wrap their interrupt teardown in
    ``begin_interrupt()`` / ``end_interrupt()`` so a completion event that
    lands mid-teardown cannot slip through.
    """

    __slots__ = ("_response_queue", "_emitted_speech_id", "_delivered_speech_id", "_interrupted")

    def __init__(self, response_queue):
        self._response_queue = response_queue
        # Dedup key: set on the attempt, so a failed put is not retried.
        self._emitted_speech_id = None
        # Set only once the sentinel is on the queue (see emitted()).
        self._delivered_speech_id = None
        self._interrupted = False

    def begin_interrupt(self) -> None:
        """Suppress emission for the duration of an interrupt teardown."""
        self._interrupted = True

    def end_interrupt(self) -> None:
        """Re-arm after the interrupt teardown finished."""
        self._interrupted = False

    def reset(self) -> None:
        """Clear dedup state for a new speech / reconnect / session restart."""
        self._emitted_speech_id = None
        self._delivered_speech_id = None

    def emitted(self, speech_id) -> bool:
        """Whether the sentinel for ``speech_id`` is already on the queue."""
        return bool(speech_id) and speech_id == self._delivered_speech_id

    def emit(self, speech_id) -> None:
        """Enqueue the sentinel at most once for ``speech_id``."""
        if self._interrupted:
            return
        if not speech_id or speech_id == "__interrupt__":
            return
        if speech_id == self._emitted_speech_id:
            return
        self._emitted_speech_id = speech_id
        try:
            self._response_queue.put((TTS_AUDIO_DONE_SENTINEL, speech_id))
            self._delivered_speech_id = speech_id
        except Exception:
            # Missing it is an acceptable fallback (the frontend has a give-up timer); do not interrupt the finalization path.
            logger.debug("audio_done 哨兵投递失败 speech_id=%s", speech_id)

# Stable diagnostic code for user-configured endpoints. Never attach the raw
# exception because SDK/network errors may echo API keys, signed queries, or text.
# Exceptions from user-configured endpoints may echo keys, signed query parameters, or raw content; backend logs record only stable error codes,
# provider, and stage. Never send the detailed raw exception to a logger.
CONFIGURED_TTS_FAILURE_CODE = "TTS_CONFIGURED_API_FAILURE"


def configured_tts_unavailable_worker(
    request_queue,
    response_queue,
    _audio_api_key,
    _voice_id,
):
    """Report a configured-provider setup failure through the normal ready channel."""
    # Keep the failed provider as the active owner until core observes readiness;
    # this prevents legacy clone fallthrough from reusing its voice ID or API key.
    # Attribute config-parsing failures to the original provider first, then let the shared supervisor clear voice and credentials before fallback.
    _ = request_queue
    response_queue.put(("__ready__", False))

def _parse_env_float(env_name: str, default: float, min_value: float) -> float:
    raw = os.getenv(env_name)
    if raw is None or raw == "":
        value = default
    else:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = default
    if not math.isfinite(value):
        value = default
    return max(value, min_value)

def _resample_audio(audio_int16: np.ndarray, src_rate: int, dst_rate: int,
                    resampler: 'soxr.ResampleStream | None' = None,
                    *, last: bool = False) -> bytes:
    """High-quality audio resampling using soxr
    
    Args:
        audio_int16: audio numpy array in int16 format
        src_rate: source sample rate
        dst_rate: target sample rate
        resampler: optional streaming resampler, maintains state across chunks
        last: flush the streaming resampler after the final input chunk
        
    Returns:
        resampled bytes
    """
    if src_rate == dst_rate:
        return audio_int16.tobytes()
    
    # Convert to float32 for high-quality resampling
    audio_float = audio_int16.astype(np.float32) / 32768.0
    
    if resampler is not None:
        # Use a streaming resampler (preserves chunk-boundary state)
        resampled_float = resampler.resample_chunk(audio_float, last=last)
    else:
        # Stateless resampling (not recommended for streaming audio)
        resampled_float = soxr.resample(audio_float, src_rate, dst_rate, quality='HQ')
    
    # Convert back to int16
    resampled_int16 = (resampled_float * 32768.0).clip(-32768, 32767).astype(np.int16)
    return resampled_int16.tobytes()

# Bytes per second for 48kHz / 16-bit / mono PCM (the common output format after every worker resamples)
_TTS_OUTPUT_BYTES_PER_SECOND = 48000 * 2

class AudioJitterBuffer:
    """Coalesce upstream PCM chunks to ride over inter-chunk gaps.

    Streaming TTS upstreams emit fragmented chunks, and the largest gap is right
    after the first chunk (model first-frame latency). Holding back an initial
    head-start of ``initial_buffer_bytes`` before releasing the first batch gives
    the player a lead it can ride over that opening gap; steady state then flushes
    whenever ``steady_buffer_bytes`` has accumulated. The two knobs are independent:
    ``initial_buffer_bytes=0`` releases the first chunk immediately (no head-start)
    yet still coalesces later chunks by ``steady_buffer_bytes``; ``steady_buffer_bytes=0``
    keeps the head-start but then passes each chunk straight through; both 0 is full
    low-latency pass-through.

    Provider-agnostic: a worker appends resampled PCM bytes and drives reset() on a
    new utterance / interrupt and flush() on response.done. The buffer never owns
    those boundaries because only the worker sees them.
    """
    def __init__(self, response_queue, initial_buffer_bytes: int, steady_buffer_bytes: int, *, speech_id=None):
        self._response_queue = response_queue
        self._speech_id = speech_id
        self._initial_buffer_bytes = initial_buffer_bytes
        self._steady_buffer_bytes = steady_buffer_bytes
        self.buffer = bytearray()
        self.started = False
        self._discarding = False

    def begin_interrupt(self):
        self._discarding = True

    def end_interrupt(self):
        self._discarding = False

    def reset(self):
        self.buffer.clear()
        self.started = False

    def append(self, audio_bytes):
        if self._discarding:
            return
        if not audio_bytes:
            return
        self.buffer.extend(audio_bytes)
        if not self.started:
            if len(self.buffer) < self._initial_buffer_bytes:
                return
            self._flush()  # Pass the head-start threshold and mark the stream as started
            return
        if len(self.buffer) >= self._steady_buffer_bytes:
            self._flush()

    def flush(self):
        if self._discarding:
            return
        self._flush()

    def _flush(self):
        if not self.buffer:
            return
        audio = bytes(self.buffer)
        self._response_queue.put(audio if self._speech_id is None else ("__audio__", self._speech_id, audio))
        self.buffer.clear()
        # Passing the gate means this turn has started: if a short sentence is first released by the terminal flush because it is below the initial threshold,
        # any later stray upstream delta should use steady-state handling instead of restarting head-start and being discarded by reset.
        self.started = True

def make_audio_jitter_buffer(response_queue, initial_ms_default: float = 400,
                             steady_ms_default: float = 200,
                             legacy_env_prefix: str | None = None,
                             *, speech_id=None) -> AudioJitterBuffer:
    """Build an :class:`AudioJitterBuffer` from the generic NEKO_TTS_JITTER_* env knobs.

    ``legacy_env_prefix`` (e.g. "NEKO_QWEN_TTS") keeps honoring a provider's
    pre-unification env names (``<prefix>_INITIAL_BUFFER_MS`` / ``_STEADY_BUFFER_MS``)
    as a fallback when the generic knobs are unset, so existing overrides keep working.
    """
    def _resolve_ms(generic_env: str, legacy_suffix: str, default: float) -> float:
        if os.getenv(generic_env) not in (None, ""):
            return _parse_env_float(generic_env, default, 0)
        if legacy_env_prefix:
            legacy_env = f"{legacy_env_prefix}_{legacy_suffix}"
            if os.getenv(legacy_env) not in (None, ""):
                return _parse_env_float(legacy_env, default, 0)
        return default

    initial_ms = _resolve_ms("NEKO_TTS_JITTER_INITIAL_MS", "INITIAL_BUFFER_MS", initial_ms_default)
    steady_ms = _resolve_ms("NEKO_TTS_JITTER_STEADY_MS", "STEADY_BUFFER_MS", steady_ms_default)
    initial_bytes = int(initial_ms / 1000 * _TTS_OUTPUT_BYTES_PER_SECOND)
    steady_bytes = int(steady_ms / 1000 * _TTS_OUTPUT_BYTES_PER_SECOND)
    return AudioJitterBuffer(response_queue, initial_bytes, steady_bytes, speech_id=speech_id)

# Close codes that mean "the server refused this request" rather than "the
# connection went away". Everything else stays on the reconnect path: 1000 /
# 1001 / 1005 are ordinary shutdown, and 1006 / 1011 / 1012 / 1013 are drops,
# restarts and throttling that the worker recovers from by itself. Providers
# with extra refusal codes pass them through ``extra_refusal_codes`` rather than
# widening this set for everyone.
SERVER_CLOSE_REFUSAL_CODES = frozenset({1007, 1008})
# Application-defined close range: a provider putting a condition in 4xxx means
# a deliberate rejection, not a transport event.
SERVER_CLOSE_APPLICATION_RANGE = range(4000, 5000)


def classify_server_close(exc, *, extra_refusal_codes=()):
    """Turn a peer-initiated refusal close frame into a structured TTS error.

    Returns None for every close the worker can recover from unnoticed: our own
    closes, TCP-level drops (no close frame at all), and transient codes. Only a
    frame the peer actually sent, naming a refusal code, becomes an error.

    The payload deliberately carries no top-level ``code``: the message text is
    classified in ``tts_response_handler`` (arrears / quota / rate-limit / bad
    key …), so workers do not duplicate that keyword table.

    ``exc`` is a ``websockets`` ``ConnectionClosed``; duck-typed on ``rcvd`` so
    this helper stays importable without the websocket dependency.
    """
    received = getattr(exc, "rcvd", None)
    if received is None:
        # No close frame received = transport was interrupted or the peer sent no frame. It is not a rejection.
        return None
    if getattr(exc, "rcvd_then_sent", None) is False:
        # We closed first (sid rotation, interrupt, shutdown); this is only an acknowledgment.
        return None
    code = getattr(received, "code", None)
    refusal_codes = set(SERVER_CLOSE_REFUSAL_CODES) | set(extra_refusal_codes)
    if not (code in refusal_codes or (isinstance(code, int) and code in SERVER_CLOSE_APPLICATION_RANGE)):
        return None
    reason = str(getattr(received, "reason", "") or "")
    return {
        "type": "error",
        "data": {
            "close_code": code,
            "message": reason or f"connection closed ({code})",
        },
    }


def _enqueue_error(response_queue, error_value):
    """Unified error logging and error-message enqueueing."""
    if isinstance(error_value, str):
        formatted_msg = error_value
    else:
        try:
            formatted_msg = json.dumps(error_value, ensure_ascii=False, default=str)
        except Exception:
            formatted_msg = str(error_value)
    logger.error(f"TTS错误: {formatted_msg}")
    response_queue.put(("__error__", formatted_msg))


def configured_tts_failure_payload(provider_key: str, stage: str) -> dict[str, str]:
    """Build the non-sensitive error payload for a configured TTS endpoint."""
    return {
        "code": CONFIGURED_TTS_FAILURE_CODE,
        "provider": str(provider_key or "configured"),
        "stage": str(stage or "unknown"),
        "message": "Configured TTS API unavailable; using existing fallback order",
    }


def log_configured_tts_failure(provider_key: str, stage: str) -> None:
    """Log a configured-endpoint failure without serializing its exception."""
    logger.error(
        "code=%s provider=%s stage=%s",
        CONFIGURED_TTS_FAILURE_CODE,
        str(provider_key or "configured"),
        str(stage or "unknown"),
    )


def enqueue_configured_tts_failure(response_queue, provider_key: str, stage: str) -> None:
    """Enqueue and log the stable configured-endpoint failure payload."""
    _enqueue_error(response_queue, configured_tts_failure_payload(provider_key, stage))

try:
    # websockets >= 11 renamed websockets.connection to websockets.protocol;
    # the old module name is deprecated and disappearing from newer releases.
    from websockets.protocol import State as _WsState
except (ImportError, AttributeError):
    try:
        from websockets.connection import State as _WsState
    except (ImportError, AttributeError):
        _WsState = None

def _ws_is_open(ws_conn) -> bool:
    """Connection-state check compatible with different websockets versions."""
    if ws_conn is None:
        return False
    if _WsState is not None:
        return getattr(ws_conn, "state", None) is _WsState.OPEN
    return not getattr(ws_conn, "closed", True)

# ─── Shared infrastructure for non-streaming TTS input ─────────────────────────

class SentenceBuffer:
    """Text sentence buffer — mimics GPT-SoVITS v3 TextBuffer's punctuation-based sentence splitting.

    Accumulates text fragments and automatically splits out complete sentences at
    end-of-sentence punctuation, so TTS can "synthesize while receiving text"
    instead of waiting for the LLM's full reply.
    """

    _SENTENCE_END_RE = re.compile(r'[。！？；…\.\!\?\;]+')
    _FIRST_BREAK_RE = re.compile(r'[，,、：:。！？；…\.\!\?\;]+')
    _MIN_CHARS = 2  # Avoid synthesizing very short fragments (such as a standalone punctuation mark)

    def __init__(self, min_chars: int | None = None, first_min_chars: int | None = None):
        self._buf = ""
        # Zero-shot cloning models (IndexTTS etc.) re-derive prosody per request, so
        # tiny fragments drift in timbre; such providers merge sentences up to min_chars.
        # 零样本克隆模型每次请求重新起调，句子太碎音色会飘；这类 provider 把短句合并到 min_chars。
        self._min_chars = int(min_chars) if min_chars else self._MIN_CHARS
        # The first segment of a reply may use a lower threshold so speech starts sooner.
        # 每轮回复的第一段可以用更低的门槛，让她更快开口。
        self._first_min_chars = int(first_min_chars) if first_min_chars else self._min_chars
        self._emitted = False

    def append(self, text: str) -> list[str]:
        """Append text; returns the list of completed sentences (possibly empty)."""
        self._buf += text
        sentences: list[str] = []
        last = 0
        if not self._emitted and self._first_min_chars < self._min_chars:
            # Opening segment: also break at a comma once it is long enough.
            # 开头一段：够长时逗号也可以断，不必等到句号。
            m = self._FIRST_BREAK_RE.search(self._buf)
            while m is not None:
                seg = self._buf[:m.end()]
                if len(seg.strip()) >= self._first_min_chars:
                    sentences.append(seg)
                    last = m.end()
                    self._emitted = True
                    break
                m = self._FIRST_BREAK_RE.search(self._buf, m.end())
        for m in self._SENTENCE_END_RE.finditer(self._buf, last):
            seg = self._buf[last:m.end()]
            need = self._min_chars if self._emitted else self._first_min_chars
            if len(seg.strip()) >= need:
                sentences.append(seg)
                last = m.end()
                self._emitted = True
        if last:
            self._buf = self._buf[last:]
        return sentences

    def flush(self) -> str | None:
        """Return the remaining text and clear the buffer. Returns None when there is no valid text."""
        text = self._buf
        self._buf = ""
        self._emitted = False
        return text if text.strip() else None

    def clear(self):
        """Discard all buffered text."""
        self._buf = ""
        self._emitted = False

class _AudioQueueProxy:
    """Proxy for response_queue, routing synthesize_fn's put calls to the correct slot buffer.

    synthesize_fn's closure captured the response_queue reference at setup().
    By having setup() capture this proxy instead of the real queue, we can route
    audio chunks to the buffer of the corresponding sentence based on the current
    asyncio Task, without changing synthesize_fn's signature.

    When there is no active task mapping (e.g. sending the __ready__ signal during
    setup), put calls are forwarded directly to the real queue.
    """

    __slots__ = ('_real_queue', '_task_map')

    def __init__(self, real_queue):
        self._real_queue = real_queue
        # task → (seq, gen_id, slot_put_fn)
        self._task_map: dict = {}

    def put(self, item):
        task = None
        try:
            task = asyncio.current_task()
        except RuntimeError:
            pass
        if task is not None and task in self._task_map:
            seq, gen_id, slot_put_fn = self._task_map[task]
            slot_put_fn(seq, gen_id, item)
        else:
            # Outside synth context (setup / error handling), forward directly
            self._real_queue.put(item)

    def _register(self, task, seq: int, gen_id: int, slot_put_fn) -> None:
        self._task_map[task] = (seq, gen_id, slot_put_fn)

    def _unregister(self, task) -> None:
        self._task_map.pop(task, None)

    def _clear(self) -> None:
        self._task_map.clear()

async def _non_bistream_tts_main_loop(
    request_queue,
    response_queue,
    synthesize_fn,
    *,
    label: str = "TTS",
    max_concurrent: int = 3,
    sentence_trace_fn=None,
    safe_error_provider: str | None = None,
    min_sentence_chars: int | None = None,
    first_sentence_min_chars: int | None = None,
):
    """Generic main loop for non-bistream-input TTS (sentence splitting + parallel synthesis + in-order delivery).

    Text is split into sentences as soon as it arrives; TTS requests for multiple
    sentences are issued in parallel (bounded by ``max_concurrent``), but audio is
    delivered to ``response_queue`` strictly in sentence order, keeping frontend
    playback order correct.

    Design points
    --------
    - **Parallel requests**: synthesis of sentence N can start without waiting for
      sentence N-1 to finish.
    - **In-order delivery**: the drain coroutine forwards audio chunks in
      increasing seq_id order.
    - **Interrupt safety**: on ``__interrupt__`` / speech_id switch,
      ``_generation_id`` is incremented immediately; every in-flight task detects
      the stale generation, drops its data and exits, so no leftover audio leaks
      into response_queue.
    - **No GIL blocking**: request_queue.get runs via ``run_in_executor``;
      internal synchronization uses asyncio primitives only (Event / Semaphore),
      never threading.Lock or time.sleep.

    response_queue proxy mechanism
    -----------------------
    ``synthesize_fn``'s closure has already captured the ``response_queue``
    reference. To redirect audio into per-sentence buffers without changing
    synthesize_fn's signature, the caller (``_run_sentence_tts_worker``) should
    pass an ``_AudioQueueProxy`` instance as ``response_queue``. The proxy's
    ``put`` looks up the slot buffer for the current asyncio Task and writes
    there. If the caller passes the real queue (backward compatibility), it
    degrades to serial mode (max_concurrent=1).

    Args:
        request_queue: multiprocess request queue receiving (speech_id, text) tuples
        response_queue: response queue or an ``_AudioQueueProxy`` instance
        synthesize_fn: async def(text: str, speech_id: str) -> None
        label: log prefix
        max_concurrent: maximum parallel syntheses
    """
    sentence_buf = SentenceBuffer(min_sentence_chars, first_sentence_min_chars)
    current_speech_id = None

    # ── Proxy detection ──
    is_proxy = isinstance(response_queue, _AudioQueueProxy)
    real_queue = response_queue._real_queue if is_proxy else response_queue
    proxy: _AudioQueueProxy | None = response_queue if is_proxy else None

    # Fall back to serial execution outside proxy mode (backward compatibility)
    if not is_proxy:
        max_concurrent = 1

    # ── Infrastructure for parallel synthesis and ordered delivery ──

    _next_seq: int = 0                                  # Next sequence number to allocate
    _slot_buffers: dict[int, list] = {}                 # seq_id → [chunk, ...]
    _slot_done: dict[int, asyncio.Event] = {}           # seq_id → synthesis-completion event
    _slot_new_data: dict[int, asyncio.Event] = {}       # seq_id → notification of new data
    _tasks: dict[int, asyncio.Task] = {}                # seq_id → synth task
    _sentence_enqueued_at: dict[int, float] = {}        # seq_id → enqueue monotonic time
    _slot_sentences: dict[int, tuple[str, str]] = {}    # seq_id → (speech_id, sentence)
    _sem = asyncio.Semaphore(max_concurrent)
    _drain_seq: int = 0                                 # Sequence number currently being drained
    _drain_task: asyncio.Task | None = None
    _finish_task: asyncio.Task | None = None            # End-of-turn drain + audio_done, off the main loop
    _generation_id: int = 0                             # Increment on every cancel
    # Current audio-stream-closed signal. Must use the real queue: drain has already sent all chunks to real_queue,
    # and routing through the proxy would put them into a slot buffer that has already been released.
    audio_done = AudioDoneEmitter(real_queue)

    def _trace_sentence(event: str, seq: int, sid: str, text: str, **extra) -> None:
        if sentence_trace_fn is None:
            return
        try:
            sentence_trace_fn(event, seq, sid, text, **extra)
        except Exception:
            pass

    def _alloc_slot() -> int:
        nonlocal _next_seq
        seq = _next_seq
        _next_seq += 1
        _slot_buffers[seq] = []
        _slot_done[seq] = asyncio.Event()
        _slot_new_data[seq] = asyncio.Event()
        return seq

    def _free_slot(seq: int) -> None:
        _slot_buffers.pop(seq, None)
        _slot_done.pop(seq, None)
        _slot_new_data.pop(seq, None)
        _tasks.pop(seq, None)
        _sentence_enqueued_at.pop(seq, None)
        _slot_sentences.pop(seq, None)

    def _slot_put(seq: int, gen_id: int, item) -> None:
        """Write one chunk into the given slot's buffer (called back by the proxy)."""
        if gen_id != _generation_id:
            return
        buf = _slot_buffers.get(seq)
        evt = _slot_new_data.get(seq)
        if buf is None or evt is None:
            return
        buf.append(item)
        evt.set()

    async def _synth_one(seq: int, text: str, sid: str, gen_id: int) -> None:
        """Run synthesize_fn under semaphore protection."""
        done_evt = _slot_done.get(seq)
        if done_evt is None:
            return

        async with _sem:
            if gen_id != _generation_id:
                return
            task = asyncio.current_task()
            started_at = time.perf_counter()
            enqueued_at = _sentence_enqueued_at.get(seq, started_at)
            queue_wait_ms = int((started_at - enqueued_at) * 1000)
            _trace_sentence("start", seq, sid, text, queue_wait_ms=queue_wait_ms)
            if proxy is not None:
                proxy._register(task, seq, gen_id, _slot_put)
            try:
                await synthesize_fn(text, sid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if gen_id == _generation_id:
                    if safe_error_provider:
                        # Do not pass the raw exception or sentence into traces.
                        # Tracing and queues for configuration-based APIs may contain only redacted error payloads.
                        safe_error = configured_tts_failure_payload(
                            safe_error_provider, "synthesis"
                        )
                        _trace_sentence(
                            "error",
                            seq,
                            sid,
                            "",
                            error=CONFIGURED_TTS_FAILURE_CODE,
                        )
                        _slot_put(seq, gen_id, ("__synth_error__", safe_error))
                    else:
                        _trace_sentence("error", seq, sid, text, error=str(exc))
                        _slot_put(
                            seq,
                            gen_id,
                            ("__synth_error__", f"{label} 合成失败: {exc}"),
                        )
            finally:
                total_ms = int((time.perf_counter() - started_at) * 1000)
                _trace_sentence("done", seq, sid, text, total_ms=total_ms)
                if proxy is not None:
                    proxy._unregister(task)
                if done_evt is _slot_done.get(seq):
                    done_evt.set()
                    nd = _slot_new_data.get(seq)
                    if nd:
                        nd.set()

    async def _drain_loop(gen_id: int) -> None:
        """Forward audio from slot buffers to the real response_queue in seq_id order."""
        nonlocal _drain_seq
        while gen_id == _generation_id:
            seq = _drain_seq
            buf = _slot_buffers.get(seq)
            done_evt = _slot_done.get(seq)
            new_data_evt = _slot_new_data.get(seq)

            if buf is None or done_evt is None or new_data_evt is None:
                # Slot for the current sequence has not been allocated yet; yield control
                await asyncio.sleep(0.01)
                continue

            cursor = 0
            had_error = False
            while gen_id == _generation_id:
                # Forward existing chunks
                while cursor < len(buf):
                    item = buf[cursor]
                    cursor += 1
                    if (isinstance(item, tuple) and len(item) >= 2
                            and item[0] == "__synth_error__"):
                        sid, sentence = _slot_sentences.get(seq, ("", ""))
                        real_queue.put(("__tts_sentence_failed__", sid, sentence))
                        _enqueue_error(real_queue, item[1])
                        had_error = True
                    else:
                        real_queue.put(item)

                if done_evt.is_set():
                    # Sentence synthesis completed; forward remaining chunks, then advance to the next sentence
                    while cursor < len(buf):
                        item = buf[cursor]
                        cursor += 1
                        if (isinstance(item, tuple) and len(item) >= 2
                                and item[0] == "__synth_error__"):
                            sid, sentence = _slot_sentences.get(seq, ("", ""))
                            real_queue.put(("__tts_sentence_failed__", sid, sentence))
                            _enqueue_error(real_queue, item[1])
                            had_error = True
                        else:
                            real_queue.put(item)
                    if not had_error:
                        sid, sentence = _slot_sentences.get(seq, ("", ""))
                        real_queue.put(("__tts_sentence_done__", sid, sentence))
                    _free_slot(seq)
                    _drain_seq = seq + 1
                    break

                # Wait for new data or completion signal
                new_data_evt.clear()
                if cursor < len(buf) or done_evt.is_set():
                    continue
                try:
                    await asyncio.wait_for(new_data_evt.wait(), timeout=0.1)
                except asyncio.TimeoutError:
                    pass

    def _ensure_drain() -> None:
        nonlocal _drain_task
        if _drain_task is None or _drain_task.done():
            _drain_task = asyncio.create_task(_drain_loop(_generation_id))

    def _enqueue_sentence(text: str, sid: str) -> None:
        seq = _alloc_slot()
        _sentence_enqueued_at[seq] = time.perf_counter()
        _slot_sentences[seq] = (sid, text)
        _trace_sentence("enqueue", seq, sid, text)
        task = asyncio.create_task(_synth_one(seq, text, sid, _generation_id))
        _tasks[seq] = task
        _ensure_drain()

    async def _drain_remaining() -> bool:
        """Wait until all submitted sentences are synthesized and delivered.

        Returns True only when every slot actually drained. A False return means
        the 2s ceiling expired with audio still pending, so the caller must not
        claim the audio stream is closed.
        """
        tasks = list(_tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for _ in range(200):  # Wait at most 2 seconds
            if not _slot_buffers:
                return True
            await asyncio.sleep(0.01)
        return not _slot_buffers

    async def _finish_turn(finished_speech_id, gen_id: int) -> None:
        """Drain the finished turn and close its audio stream, off the main loop.

        Running this as a task keeps the main loop reading ``request_queue`` while
        the last sentences are still being synthesized, so an ``__interrupt__``
        lands at once and ``_cancel_all`` cancels this task with the rest.
        """
        drained = await _drain_remaining()
        if gen_id != _generation_id:
            return
        if drained:
            audio_done.emit(finished_speech_id)
        else:
            # If draining hits the 2-second hard limit, audio may not be fully produced yet; sending audio_done now would be premature.
            # Prefer a missed event (the frontend give-up timer is a fallback) over letting the frontend finalize early.
            logger.warning(
                "%s 抽干超时，跳过 audio_done speech_id=%s", label, finished_speech_id
            )

    # Requests read off the queue while waiting for the previous turn to finish;
    # the main loop takes from here before reading the queue again.
    _held: deque = deque()

    def _poll_request():
        try:
            return request_queue.get(timeout=0.05)
        except _queue_mod.Empty:
            return None

    async def _await_finish() -> bool:
        """Let a finished turn play out (a new turn or shutdown, not an interrupt).

        Keeps reading ``request_queue`` meanwhile, so control messages are not stuck
        behind it. Returns ``True`` if an ``__interrupt__`` arrived: the old turn is
        cancelled, everything queued before the interrupt is dropped, and the
        interrupt is left at the head of ``_held`` for the main loop to handle.
        """
        task = _finish_task
        while task is not None and not task.done():
            try:
                item = await loop.run_in_executor(None, _poll_request)
            except Exception:
                break
            if item is None:
                continue
            if item[0] == "__interrupt__":
                _held.clear()
                _held.append(item)
                # Invalidate the old generation before yielding to the cancellation:
                # cancelling the drain wakes the slot drainer, which must not flush
                # already-buffered PCM of the interrupted turn. _cancel_all bumps
                # _generation_id first, then cancels _finish_task and the rest.
                audio_done.begin_interrupt()
                try:
                    await _cancel_all()
                finally:
                    audio_done.end_interrupt()
                return True
            _held.append(item)
        if task is not None:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        return False

    async def _cancel_all() -> None:
        nonlocal _drain_task, _finish_task, _next_seq, _drain_seq, _generation_id
        _generation_id += 1  # Immediately invalidate all in-flight synth and drain tasks
        audio_done.reset()  # New turn / interruption: reset the audio_done deduplication marker

        if _finish_task is not None and not _finish_task.done():
            _finish_task.cancel()
            try:
                await _finish_task
            except (asyncio.CancelledError, Exception):
                pass
        _finish_task = None

        for task in list(_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(_tasks.values()):
            if not task.done():
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

        if _drain_task and not _drain_task.done():
            _drain_task.cancel()
            try:
                await _drain_task
            except (asyncio.CancelledError, Exception):
                pass
        _drain_task = None

        _slot_buffers.clear()
        _slot_done.clear()
        _slot_new_data.clear()
        _tasks.clear()
        _sentence_enqueued_at.clear()
        _slot_sentences.clear()
        _next_seq = 0
        _drain_seq = 0
        if proxy is not None:
            proxy._clear()

    # ── Main loop ──
    loop = asyncio.get_running_loop()

    while True:
        if _held:
            sid, tts_text = _held.popleft()
        else:
            try:
                sid, tts_text = await loop.run_in_executor(None, request_queue.get)
            except Exception:
                break

        if sid == TTS_SHUTDOWN_SENTINEL:
            if await _await_finish():
                await _cancel_all()
            break

        if sid == "__interrupt__":
            audio_done.begin_interrupt()
            try:
                await _cancel_all()
            finally:
                audio_done.end_interrupt()
            sentence_buf.clear()
            current_speech_id = None
            continue

        if current_speech_id != sid and sid is not None:
            # A new turn without an interrupt still waits for the previous one to finish playing.
            # An interrupt queued meanwhile supersedes this (earlier) request: drop it.
            if await _await_finish():
                continue
            await _cancel_all()
            current_speech_id = sid
            sentence_buf.clear()

        if sid is None:
            remaining = sentence_buf.flush()
            if remaining and current_speech_id is not None:
                _enqueue_sentence(remaining, current_speech_id)
            # Capture this turn's sid first: the drain runs in the background, so do not rely on the loop variable.
            finished_speech_id = current_speech_id
            if await _await_finish():
                # Interrupted while the previous turn was still finishing: this turn's
                # end marker predates the interrupt, so its audio is dropped too.
                continue
            _finish_task = asyncio.create_task(_finish_turn(finished_speech_id, _generation_id))
            current_speech_id = None
            continue

        if tts_text and tts_text.strip():
            for sent in sentence_buf.append(tts_text):
                _enqueue_sentence(sent, current_speech_id)

    await _cancel_all()

def _run_sentence_tts_worker(
    request_queue,
    response_queue,
    async_setup_fn,
    *,
    label: str,
    sentence_trace_fn=None,
    safe_error_provider: str | None = None,
    max_concurrent: int = 3,
    min_sentence_chars: int | None = None,
    first_sentence_min_chars: int | None = None,
):
    """Generic skeleton for HTTP per-sentence synthesis TTS workers.

    Wraps the boilerplate shared by all ``_non_bistream_tts_main_loop``-family
    workers: asyncio event loop startup, ready-signal sending, main-loop exception
    handling, resource cleanup.

    Internally creates an ``_AudioQueueProxy`` and passes it to
    ``async_setup_fn``, so the ``synthesize_fn`` closure captures the proxy
    instead of the real queue, enabling per-task routing of audio to the correct
    slot buffer during parallel synthesis.

    Args:
        request_queue / response_queue: multiprocess queues.
        async_setup_fn: an **async** factory function with the signature::

            async def setup(queue_proxy) -> tuple[synthesize_fn, cleanup_fn | None]

            - queue_proxy: an ``_AudioQueueProxy`` instance; synthesize_fn should
              put audio data through it (rather than referencing response_queue
              directly).
            - synthesize_fn: ``async def(text: str, speech_id: str) -> None``
            - cleanup_fn: optional ``async def() -> None``

            If setup hits an unrecoverable error, it should itself
            ``queue_proxy.put(("__ready__", False))`` and raise.
        label: log / error message prefix.
    """
    proxy = _AudioQueueProxy(response_queue)

    async def _worker():
        cleanup_fn = None
        try:
            synthesize_fn, cleanup_fn = await async_setup_fn(proxy)
        except Exception as exc:
            if safe_error_provider:
                log_configured_tts_failure(safe_error_provider, "initialization")
            else:
                logger.error(f"{label} 初始化失败: {exc}")
            try:
                response_queue.put(("__ready__", False))
            except Exception:
                pass
            return

        logger.info(f"{label} 已就绪，发送就绪信号")
        response_queue.put(("__ready__", True))

        try:
            await _non_bistream_tts_main_loop(
                request_queue, proxy, synthesize_fn,
                label=label,
                max_concurrent=max_concurrent,
                sentence_trace_fn=sentence_trace_fn,
                safe_error_provider=safe_error_provider,
                min_sentence_chars=min_sentence_chars,
                first_sentence_min_chars=first_sentence_min_chars,
            )
        except Exception as exc:
            if safe_error_provider:
                enqueue_configured_tts_failure(
                    response_queue, safe_error_provider, "worker_runtime"
                )
            else:
                _enqueue_error(response_queue, f"{label} Worker 错误: {exc}")
            response_queue.put(("__ready__", False))
        finally:
            if cleanup_fn:
                try:
                    await cleanup_fn()
                except Exception:
                    pass

    try:
        asyncio.run(_worker())
    except Exception as e:
        if safe_error_provider:
            log_configured_tts_failure(safe_error_provider, "worker_start")
        else:
            logger.error(f"{label} Worker 启动失败: {e}")
        response_queue.put(("__ready__", False))
