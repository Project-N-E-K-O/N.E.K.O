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

"""OpenAI transcription-only Realtime ASR worker."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from collections.abc import Callable
from typing import Any

import numpy as np
import soxr
import websockets

from ..connection_cleanup import connection_registry
from ..delivery import begin_transport_write, complete_transport_write, delivery_evidence, retire_interval_deliveries
from .._infra import AsrSessionConfig, _AsrWorkerEvent, _AsrWorkerRequest
from ._shared import is_auth_rejection, normalize_zh_en_language


_OPENAI_REALTIME_URL = "wss://api.openai.com/v1/realtime?intent=transcription"
# gpt-4o-mini-transcribe (and its 2025-12-15 snapshot) shuts down 2027-02-26;
# gpt-transcribe is OpenAI's documented replacement for transcribing committed
# turns over a Realtime transcription session. gpt-live-transcribe is not used:
# it supports neither server_vad nor semantic_vad, and this worker relies on
# server_vad for endpointing. Mirrors the Realtime session's input transcription.
_OPENAI_MODEL = "gpt-transcribe"
# session.updated may echo the alias as requested or the dated snapshot it
# resolved to (e.g. gpt-transcribe-2026-01-01); both mean the model was accepted.
_OPENAI_ACCEPTED_MODEL = re.compile(re.escape(_OPENAI_MODEL) + r"(?:-\d{4}-\d{2}-\d{2})?")
_OPENAI_VAD_THRESHOLD = 0.5
_OPENAI_PREFIX_PADDING_MS = 300
_OPENAI_SILENCE_DURATION_MS = 1_000
_CLOSE_TIMEOUT_SECONDS = 0.5
_CLEAR_TIMEOUT_SECONDS = 3.0
# Server VAD publishes speech_stopped/committed as the logical endpoint of a
# turn, but the transcription completed event may be delayed or never arrive.
# An item that outlives this deadline after its endpoint is completed with an
# empty final so the upstream utterance lifecycle converges instead of waiting
# unboundedly. Mirrors the Step worker's stalled pending-turn deadline.
_OPENAI_STALLED_ITEM_TIMEOUT_SECONDS = 30.0

_UtteranceKey = tuple[int, int, int]


def _normalize_openai_language(language: str) -> str | None:
    return normalize_zh_en_language(language, provider_name="OpenAI")


def _openai_is_auth_rejection(exc: BaseException) -> bool:
    if is_auth_rejection(exc):
        return True
    return (
        getattr(exc, "code", None) == 3000
        and getattr(exc, "reason", None)
        == "invalid_request_error.invalid_api_key"
    )


def _openai_event_is_auth_rejection(event: dict[str, Any]) -> bool:
    error = event.get("error")
    return (
        isinstance(error, dict)
        and error.get("type") == "invalid_request_error"
        and error.get("code") == "invalid_api_key"
    )


def _resample_pcm_16k_to_24k(
    resampler: soxr.ResampleStream,
    audio: bytes,
    *,
    last: bool = False,
) -> bytes:
    if audio:
        samples = np.frombuffer(audio, dtype="<i2").astype(np.float32)
        samples /= 32768.0
    else:
        samples = np.empty(0, dtype=np.float32)
    output = resampler.resample_chunk(samples, last=last)
    if len(output) == 0:
        return b""
    return (output * 32768.0).clip(-32768, 32767).astype("<i2").tobytes()


async def openai_asr_worker(
    request_queue: asyncio.Queue[_AsrWorkerRequest],
    response_queue: asyncio.Queue[_AsrWorkerEvent],
    api_key: str,
    config: AsrSessionConfig,
    *,
    diagnostic_sink: Callable[[dict[str, Any]], None] | None = None,
    server_vad_silence_ms: int = _OPENAI_SILENCE_DURATION_MS,
) -> None:
    """Stream 16 kHz worker PCM into OpenAI's 24 kHz transcription session."""

    last_generation = 0
    closed_sent = False
    failure_sent = False
    ready_sent = False
    shutdown_requested = asyncio.Event()
    clear_acknowledged = asyncio.Event()
    clear_applied = asyncio.Event()
    clear_applied.set()
    receiver_task: asyncio.Task[None] | None = None
    registry = connection_registry(request_queue)
    retirement = None
    ready_wait_task = None
    sender_task: asyncio.Task[None] | None = None
    stalled_watch_task: asyncio.Task[None] | None = None
    websocket = None

    item_keys: dict[str, _UtteranceKey] = {}
    partial_transcripts: dict[str, str] = {}
    item_deadlines: dict[str, float] = {}
    stalled_deadline_armed = asyncio.Event()
    current_buffer_epoch = 0
    next_utterance_id = 1
    resampler = soxr.ResampleStream(
        16_000,
        24_000,
        1,
        dtype="float32",
        quality="HQ",
    )

    def _diagnose(event_type: str, **fields: Any) -> None:
        if diagnostic_sink is None:
            return
        try:
            diagnostic_sink({"type": event_type, **fields})
        except Exception:
            # Diagnostics are smoke-only and must never affect transcription.
            return

    async def _emit_error(
        error_code: str,
        error_message: str,
        *,
        item_key: _UtteranceKey | None = None,
    ) -> None:
        nonlocal failure_sent
        if failure_sent:
            return
        failure_sent = True
        generation, buffer_epoch, utterance_id = (
            item_key
            if item_key is not None
            else (last_generation, 0, None)
        )
        await response_queue.put(
            _AsrWorkerEvent(
                kind="error",
                generation=generation,
                buffer_epoch=buffer_epoch,
                utterance_id=utterance_id,
                error_code=error_code,
                error_message=error_message,
            )
        )

    async def _handle_transcript_event(event: dict[str, Any]) -> None:
        item_id = event.get("item_id")
        if not isinstance(item_id, str) or not item_id:
            return
        event_type = event.get("type")
        completed = (
            event_type == "conversation.item.input_audio_transcription.completed"
        )
        key = item_keys.pop(item_id, None) if completed else item_keys.get(item_id)
        if completed:
            partial_transcripts.pop(item_id, None)
            item_deadlines.pop(item_id, None)
        if key is None:
            # Unknown IDs belong to a cleared route epoch, a duplicate final,
            # or an item already expired by the stalled-item deadline.
            return
        generation, buffer_epoch, utterance_id = key
        if event_type == "conversation.item.input_audio_transcription.delta":
            if item_id in item_deadlines:
                # Streaming deltas prove the transcription is alive; push the
                # stalled-item deadline forward instead of expiring mid-stream.
                item_deadlines[item_id] = time.monotonic()
            delta = event.get("delta", "")
            if isinstance(delta, str) and delta:
                text = partial_transcripts.get(item_id, "") + delta
                partial_transcripts[item_id] = text
                await response_queue.put(
                    _AsrWorkerEvent(
                        kind="partial",
                        generation=generation,
                        buffer_epoch=buffer_epoch,
                        utterance_id=utterance_id,
                        text=text,
                    )
                )
            return
        if event_type == "conversation.item.input_audio_transcription.completed":
            text = event.get("transcript", "")
            if not isinstance(text, str):
                # A missing or malformed transcript still completes the
                # provider utterance; an empty final keeps the upstream
                # lifecycle converging instead of stalling until the watchdog.
                text = ""
            await response_queue.put(
                _AsrWorkerEvent(
                    kind="final",
                    generation=generation,
                    buffer_epoch=buffer_epoch,
                    utterance_id=utterance_id,
                    text=text,
                )
            )

    async def _ensure_item_key(item_id: object) -> _UtteranceKey | None:
        nonlocal next_utterance_id
        if not isinstance(item_id, str) or not item_id:
            return None
        existing = item_keys.get(item_id)
        if existing is not None:
            return existing
        key = (last_generation, current_buffer_epoch, next_utterance_id)
        next_utterance_id += 1
        item_keys[item_id] = key
        await response_queue.put(
            _AsrWorkerEvent(
                kind="utterance_started",
                generation=key[0],
                buffer_epoch=key[1],
                utterance_id=key[2],
            )
        )
        return key

    def _arm_stalled_item_deadline(item_id: object) -> None:
        if not isinstance(item_id, str) or not item_id:
            return
        if item_id in item_keys and item_id not in item_deadlines:
            item_deadlines[item_id] = time.monotonic()
            stalled_deadline_armed.set()

    async def _expire_stalled_items() -> None:
        now = time.monotonic()
        expired_ids = [
            item_id
            for item_id, armed_at in item_deadlines.items()
            if now - armed_at >= _OPENAI_STALLED_ITEM_TIMEOUT_SECONDS
        ]
        for item_id in expired_ids:
            del item_deadlines[item_id]
            partial_transcripts.pop(item_id, None)
            key = item_keys.pop(item_id, None)
            if key is None:
                continue
            await response_queue.put(
                _AsrWorkerEvent(
                    kind="final",
                    generation=key[0],
                    buffer_epoch=key[1],
                    utterance_id=key[2],
                    text="",
                )
            )

    async def _watch_stalled_items() -> None:
        # Runs beside the receiver because the receiver blocks on provider
        # frames; a provider that goes silent after server VAD reported the
        # end of speech would otherwise never trigger the sweep, leaving the
        # upstream turn open unboundedly.
        while True:
            if not item_deadlines:
                await stalled_deadline_armed.wait()
                stalled_deadline_armed.clear()
                continue
            earliest = min(item_deadlines.values())
            remaining = (
                earliest + _OPENAI_STALLED_ITEM_TIMEOUT_SECONDS - time.monotonic()
            )
            if remaining > 0:
                await asyncio.sleep(remaining)
                continue
            await _expire_stalled_items()

    def _accepted_session_capabilities(event: dict[str, Any]) -> tuple[object, object]:
        session = event.get("session")
        if not isinstance(session, dict):
            return None, None
        audio = session.get("audio")
        audio_input = audio.get("input") if isinstance(audio, dict) else None
        if not isinstance(audio_input, dict):
            return None, None
        transcription = audio_input.get("transcription")
        turn_detection = audio_input.get("turn_detection")
        model = transcription.get("model") if isinstance(transcription, dict) else None
        vad_type = (
            turn_detection.get("type") if isinstance(turn_detection, dict) else None
        )
        return model, vad_type

    async def _receive_events(ready_event: asyncio.Event) -> None:
        nonlocal ready_sent
        try:
            async for message in websocket:
                if isinstance(message, bytes):
                    await _emit_error(
                        "ASR_OPENAI_PROTOCOL_ERROR",
                        "OpenAI returned an unexpected binary event",
                    )
                    return
                try:
                    event = json.loads(message)
                except (TypeError, json.JSONDecodeError):
                    await _emit_error(
                        "ASR_OPENAI_PROTOCOL_ERROR",
                        "OpenAI returned an invalid event",
                    )
                    return
                if not isinstance(event, dict):
                    continue

                event_type = event.get("type")
                if event_type in {
                    "input_audio_buffer.speech_started",
                    "input_audio_buffer.speech_stopped",
                    "input_audio_buffer.committed",
                    "input_audio_buffer.cleared",
                    "conversation.item.input_audio_transcription.completed",
                }:
                    _diagnose(event_type, item_id=event.get("item_id"))
                if event_type == "session.updated":
                    accepted_model, accepted_vad = _accepted_session_capabilities(event)
                    session = event.get("session")
                    audio = session.get("audio") if isinstance(session, dict) else None
                    audio_input = audio.get("input") if isinstance(audio, dict) else None
                    accepted_turn_detection = (
                        audio_input.get("turn_detection")
                        if isinstance(audio_input, dict)
                        else None
                    )
                    _diagnose(
                        "session.updated",
                        accepted_model=accepted_model,
                        accepted_turn_detection=accepted_turn_detection,
                    )
                    model_accepted = isinstance(
                        accepted_model, str
                    ) and bool(_OPENAI_ACCEPTED_MODEL.fullmatch(accepted_model))
                    if not model_accepted or accepted_vad != "server_vad":
                        await _emit_error(
                            "ASR_OPENAI_PROTOCOL_ERROR",
                            "OpenAI did not accept the requested transcription session",
                        )
                        return
                    if not ready_sent:
                        ready_sent = True
                        ready_event.set()
                        await response_queue.put(
                            _AsrWorkerEvent(kind="ready", generation=last_generation)
                        )
                    continue
                if event_type == "input_audio_buffer.speech_started":
                    await _ensure_item_key(event.get("item_id"))
                    continue
                if event_type == "input_audio_buffer.speech_stopped":
                    # Server VAD sealed the turn; the transcription final is
                    # still outstanding. Arm the stalled-item deadline so a
                    # delayed or missing completed event cannot leave the
                    # upstream turn open unboundedly.
                    _arm_stalled_item_deadline(event.get("item_id"))
                    continue
                if event_type == "input_audio_buffer.committed":
                    await _ensure_item_key(event.get("item_id"))
                    _arm_stalled_item_deadline(event.get("item_id"))
                    continue
                if event_type == "input_audio_buffer.cleared":
                    clear_acknowledged.set()
                    await clear_applied.wait()
                    continue
                if event_type in {
                    "conversation.item.input_audio_transcription.delta",
                    "conversation.item.input_audio_transcription.completed",
                }:
                    await _handle_transcript_event(event)
                    continue
                if (
                    event_type
                    == "conversation.item.input_audio_transcription.failed"
                ):
                    item_id = event.get("item_id")
                    if not isinstance(item_id, str) or not item_id:
                        await _emit_error(
                            "ASR_OPENAI_PROTOCOL_ERROR",
                            "OpenAI transcription failure omitted its audio item ID",
                        )
                        return
                    item_key = item_keys.pop(item_id, None)
                    partial_transcripts.pop(item_id, None)
                    item_deadlines.pop(item_id, None)
                    if item_key is None:
                        # A cleared epoch may still deliver a late failure.
                        continue
                    await _emit_error(
                        "ASR_OPENAI_TRANSCRIPTION_FAILED",
                        "OpenAI failed to transcribe a committed audio item",
                        item_key=item_key,
                    )
                    return
                if event_type == "error":
                    if _openai_event_is_auth_rejection(event):
                        await _emit_error(
                            "ASR_CREDENTIALS_REJECTED",
                            "OpenAI credentials were rejected",
                        )
                    else:
                        await _emit_error(
                            "ASR_OPENAI_ERROR",
                            "OpenAI realtime transcription failed",
                        )
                    return
        except asyncio.CancelledError:
            raise
        except websockets.exceptions.ConnectionClosed as exc:
            if _openai_is_auth_rejection(exc):
                _diagnose("websocket.disconnected")
                await _emit_error(
                    "ASR_CREDENTIALS_REJECTED",
                    "OpenAI credentials were rejected",
                )
                return
        except Exception:
            _diagnose("websocket.disconnected")
            await _emit_error(
                "ASR_OPENAI_WORKER_FAILED",
                "OpenAI realtime transcription failed",
            )
            return

        if not shutdown_requested.is_set() and not failure_sent:
            _diagnose("websocket.disconnected")
            await _emit_error(
                "ASR_OPENAI_DISCONNECTED",
                "OpenAI realtime transcription disconnected unexpectedly",
            )

    async def _send_requests() -> None:
        nonlocal current_buffer_epoch, last_generation, next_utterance_id, resampler
        delivery_evidence(request_queue)
        while True:
            request = await request_queue.get()
            try:
                if request.kind != "clear":
                    last_generation = request.generation
                    current_buffer_epoch = request.buffer_epoch

                if request.kind == "audio":
                    if request.delivery_spans:
                        raise RuntimeError("ASR_DELIVERY_MAPPING_UNSUPPORTED: OpenAI resampling requires source contribution mapping")
                    wire_audio = _resample_pcm_16k_to_24k(resampler, request.audio)
                    if wire_audio:
                        delivery = begin_transport_write(request_queue)
                        await websocket.send(
                            json.dumps(
                                {
                                    "type": "input_audio_buffer.append",
                                    "audio": base64.b64encode(wire_audio).decode(
                                        "ascii"
                                    ),
                                }
                            )
                        )
                        complete_transport_write(
                            delivery, len(wire_audio), generation=request.generation,
                            buffer_epoch=request.buffer_epoch, provider="openai",
                        )
                    continue

                if request.kind == "commit":
                    await _emit_error(
                        "ASR_OPENAI_PROTOCOL_ERROR",
                        "OpenAI provider endpointing rejects client commits",
                    )
                    return

                if request.kind == "clear":
                    item_keys.clear()
                    partial_transcripts.clear()
                    item_deadlines.clear()
                    clear_acknowledged.clear()
                    clear_applied.clear()
                    await websocket.send(
                        json.dumps({"type": "input_audio_buffer.clear"})
                    )
                    try:
                        await asyncio.wait_for(
                            clear_acknowledged.wait(),
                            timeout=_CLEAR_TIMEOUT_SECONDS,
                        )
                    except asyncio.CancelledError:
                        clear_applied.set()
                        raise
                    except asyncio.TimeoutError:
                        clear_applied.set()
                        await _emit_error(
                            "ASR_OPENAI_CLEAR_TIMEOUT",
                            "OpenAI did not acknowledge the audio buffer clear",
                        )
                        return
                    last_generation = request.generation
                    current_buffer_epoch = request.buffer_epoch
                    next_utterance_id = request.utterance_id or next_utterance_id
                    item_keys.clear()
                    partial_transcripts.clear()
                    item_deadlines.clear()
                    resampler.clear()
                    resampler = soxr.ResampleStream(
                        16_000,
                        24_000,
                        1,
                        dtype="float32",
                        quality="HQ",
                    )
                    clear_applied.set()
                    continue

                if request.kind == "shutdown":
                    shutdown_requested.set()
                    await retirement.retire()
                    return

                await _emit_error(
                    "ASR_OPENAI_PROTOCOL_ERROR",
                    "OpenAI worker received an unsupported command",
                )
                return
            finally:
                if request.kind == "audio":
                    retire_interval_deliveries(request_queue, only_spans=request.delivery_spans)
                request_queue.task_done()

    try:
        if config.endpointing_mode != "provider":
            await _emit_error(
                "ASR_ENDPOINTING_NOT_SUPPORTED",
                "OpenAI realtime transcription requires provider endpointing",
            )
            return

        language = _normalize_openai_language(config.language)
        if server_vad_silence_ms not in {800, 1_000, 1_200}:
            await _emit_error(
                "ASR_INVALID_CONFIG",
                "OpenAI Server VAD silence must be 800, 1000, or 1200 ms",
            )
            return
        transcription: dict[str, Any] = {"model": _OPENAI_MODEL}
        if language is not None:
            # gpt-transcribe takes the plural ``languages`` hint list.
            transcription["languages"] = [language]
        session_update = {
            "type": "session.update",
            "session": {
                "type": "transcription",
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": 24_000},
                        "transcription": transcription,
                        "turn_detection": {
                            "type": "server_vad",
                            "threshold": _OPENAI_VAD_THRESHOLD,
                            "prefix_padding_ms": _OPENAI_PREFIX_PADDING_MS,
                            "silence_duration_ms": server_vad_silence_ms,
                        },
                    }
                },
            },
        }

        websocket = await websockets.connect(
            _OPENAI_REALTIME_URL,
            additional_headers={"Authorization": f"Bearer {api_key}"},
            close_timeout=_CLOSE_TIMEOUT_SECONDS,
        )
        retirement = registry.register(websocket, worker_identity="openai")
        _diagnose("websocket.connected")
        ready_event = asyncio.Event()
        receiver_task = asyncio.create_task(
            _receive_events(ready_event), name="openai-asr-receiver"
        )
        registry.register_tasks(receiver_task)
        _diagnose(
            "session.update",
            requested_model=_OPENAI_MODEL,
            requested_turn_detection=session_update["session"]["audio"]["input"][
                "turn_detection"
            ],
        )
        await websocket.send(json.dumps(session_update))

        ready_wait_task = asyncio.create_task(ready_event.wait())
        registry.register_tasks(ready_wait_task)
        done, _ = await asyncio.wait(
            {ready_wait_task, receiver_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if ready_wait_task not in done:
            ready_wait_task.cancel()
            await asyncio.gather(ready_wait_task, return_exceptions=True)
            await receiver_task
            return

        await ready_wait_task
        sender_task = asyncio.create_task(_send_requests(), name="openai-asr-sender")
        stalled_watch_task = asyncio.create_task(
            _watch_stalled_items(), name="openai-asr-stalled-watch"
        )
        registry.register_tasks(sender_task, receiver_task, stalled_watch_task)
        done, pending = await asyncio.wait(
            {sender_task, receiver_task, stalled_watch_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in done:
            await task
    except asyncio.CancelledError:
        raise
    except ValueError as exc:
        await _emit_error(
            "ASR_LANGUAGE_NOT_SUPPORTED",
            str(exc).partition(": ")[2] or "OpenAI language is unsupported",
        )
    except Exception as exc:
        await _emit_error(
            (
                "ASR_CREDENTIALS_REJECTED"
                if _openai_is_auth_rejection(exc)
                else "ASR_OPENAI_WORKER_FAILED"
            ),
            (
                "OpenAI credentials were rejected"
                if _openai_is_auth_rejection(exc)
                else "OpenAI realtime transcription failed"
            ),
        )
    finally:
        shutdown_requested.set()
        if retirement is not None:
            retirement.start()
        registry.register_tasks(sender_task, receiver_task, stalled_watch_task, ready_wait_task)
        for task in (sender_task, receiver_task, stalled_watch_task, ready_wait_task):
            if task is None:
                continue
            if not task.done():
                task.cancel()
        try:
            if retirement is not None:
                await retirement.retire()
        finally:
            await registry.join_tasks()
        if not closed_sent:
            await response_queue.put(
                _AsrWorkerEvent(kind="closed", generation=last_generation)
            )
            closed_sent = True
