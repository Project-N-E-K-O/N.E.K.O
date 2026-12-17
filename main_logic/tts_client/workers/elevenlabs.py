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

"""ElevenLabs v4 Turbo Text-to-Dialogue worker."""

import numpy as np
import soxr
import json
import re
import base64
import websockets
import asyncio
import time

from collections import deque
from functools import partial
from urllib.parse import urlparse
from utils.tts.providers.elevenlabs import ELEVENLABS_TTS_DEFAULT_MODEL, ELEVENLABS_TTS_DEFAULT_OUTPUT_FORMAT, normalize_elevenlabs_voice_id

from .._infra import (
    AudioDoneEmitter,
    TTS_PRECONNECT_SENTINEL,
    TTS_SHUTDOWN_SENTINEL,
    _resample_audio,
    emit_interrupt_ack,
    make_audio_jitter_buffer,
    _enqueue_error,
)
from .._preconnect import (
    SpareSocket,
    defer_queued_work_until_control,
    ws_may_hold_connection,
)
from .._telemetry import _record_tts_telemetry
from .dummy import dummy_tts_worker
from utils.core_config_secrets import normalize_usable_tts_api_key
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

def _resolve_elevenlabs_api_key(cm) -> str:
    return (cm.get_tts_api_key('elevenlabs') or '').strip()

def _normalize_elevenlabs_voice_id(voice_id: str | None) -> str:
    return normalize_elevenlabs_voice_id(voice_id)

def _parse_elevenlabs_pcm_sample_rate(output_format: str | None) -> int:
    match = re.match(r"^pcm_(\d+)$", (output_format or "").strip())
    if not match:
        return 24000
    try:
        return int(match.group(1))
    except ValueError:
        return 24000

def _is_elevenlabs_pcm_output_format(output_format: str | None) -> bool:
    return bool(re.match(r"^pcm_(\d+)$", (output_format or "").strip()))

def _get_elevenlabs_options(base_url=None):
    raw_base_url = (
        base_url
        or "https://api.elevenlabs.io"
    )
    base_url = (raw_base_url or "https://api.elevenlabs.io").strip().rstrip('/')

    return {
        'base_url': base_url,
        'model': ELEVENLABS_TTS_DEFAULT_MODEL,
        'output_format': ELEVENLABS_TTS_DEFAULT_OUTPUT_FORMAT,
        'stability': 0.5,
        'similarity_boost': 0.75,
        'style': 0.0,
        'use_speaker_boost': True,
    }

_ELEVENLABS_WS_CHUNK_SCHEDULE = [120, 160, 250, 290]

def _elevenlabs_ws_base_url(base_url: str | None) -> str:
    raw = (base_url or "https://api.elevenlabs.io").strip().rstrip("/")
    if raw.startswith("https://"):
        return "wss://" + raw[len("https://"):]
    if raw.startswith("http://"):
        return "ws://" + raw[len("http://"):]
    if raw.startswith("wss://") or raw.startswith("ws://"):
        return raw
    return "wss://" + raw

def _elevenlabs_dialogue_ws_url(base_url: str, model: str, output_format: str) -> str:
    from urllib.parse import urlencode

    params = urlencode({"model_id": model, "output_format": output_format})
    return f"{_elevenlabs_ws_base_url(base_url)}/v1/text-to-dialogue/stream-input?{params}"

def _elevenlabs_dialogue_init_payload(voice_id: str) -> dict:
    return {"voices": [voice_id]}

def _elevenlabs_dialogue_input_payload(voice_id: str, text: str) -> dict:
    return {
        "inputs": [{
            "text": text,
            "voice_id": voice_id,
            "new_turn": False,
        }],
    }

def _elevenlabs_dialogue_event_flags(payload: dict) -> tuple[bool, bool, bool]:
    """Return (has_error, turn_audio_finished, session_finished)."""
    event_type = payload.get("type")
    return (
        bool(payload.get("error") or event_type == "error"),
        bool(payload.get("is_final_audio_for_turn")),
        bool(
            payload.get("isFinal")
            or payload.get("is_final")
            or payload.get("final")
            or event_type in {"final", "audio.done"}
        ),
    )

def _drain_elevenlabs_resampler(resampler, pcm_sample_rate: int) -> bytes:
    """Return any PCM still buffered by the streaming sample-rate converter."""
    if resampler is None:
        return b""
    return _resample_audio(
        np.empty(0, dtype=np.int16),
        pcm_sample_rate,
        48000,
        resampler,
        last=True,
    )

class _ConnectPreempted(Exception):
    """A queued interrupt or shutdown cut the wait before a connect."""


def elevenlabs_tts_worker(request_queue, response_queue, audio_api_key, voice_id, base_url=None):
    """ElevenLabs worker using Text-to-Dialogue WebSocket PCM output."""
    normalized_voice_id = _normalize_elevenlabs_voice_id(voice_id)
    options = _get_elevenlabs_options(base_url)
    output_format = options['output_format']
    if not _is_elevenlabs_pcm_output_format(output_format):
        _enqueue_error(response_queue, {
            "code": "ELEVENLABS_OUTPUT_FORMAT_UNSUPPORTED",
            "provider": "elevenlabs",
            "message": f"ElevenLabs TTS worker requires PCM output, got {output_format!r}",
        })
        response_queue.put(("__ready__", False))
        return

    ws_url = _elevenlabs_dialogue_ws_url(
        options['base_url'],
        options['model'],
        output_format,
    )
    pcm_sample_rate = _parse_elevenlabs_pcm_sample_rate(output_format)
    try:
        ws_host = urlparse(ws_url).hostname or ws_url
    except ValueError:
        # Log label only: a malformed URL goes on to fail at connect inside
        # the worker's own error handling, exactly as before this label.
        ws_host = ws_url

    async def async_worker():
        ws = None
        receive_task = None
        current_speech_id = None
        response_finished = asyncio.Event()
        text_done_sent = False
        resampler = None
        pending_text: list[str] = []
        pending_text_sid: str | None = None
        # Symmetric with step/qwen: ElevenLabs has a larger first inter-chunk gap after its first streaming packet;
        # use the shared jitter buffer to accumulate initial lead covering jitter over the first few words.
        audio_jitter = make_audio_jitter_buffer(response_queue)
        # isFinal / audio.done closes this round's stream. _receive_ws_messages pins speech_id
        # in task arguments; reuse that ownership to avoid labeling it as the next round.
        audio_done = AudioDoneEmitter(response_queue)
        # Requests read ahead of a queued interrupt/shutdown (see
        # defer_queued_work_until_control); consumed before the queue.
        deferred_requests = deque()

        def _defer_control() -> bool:
            return defer_queued_work_until_control(request_queue, deferred_requests)

        async def _connect_socket():
            return await websockets.connect(
                ws_url,
                additional_headers={"xi-api-key": audio_api_key},
                ping_interval=None,
                close_timeout=0.5,
                max_size=10 * 1024 * 1024,
            )

        # Socket opened ahead of the next speech on core's preconnect request,
        # bound to no speech until a connect adopts it. Transport only: the
        # init message is a plain send with no reply to wait for, so sending
        # it early would save nothing.
        spare = SpareSocket(connect=_connect_socket, defer_control=_defer_control)

        def _round_socket_finished() -> bool:
            """Whether the socket ``ws`` holds finished its round.

            ``close_socket`` went out and the session-final event arrived; the
            server closes such a socket itself, this only stops waiting for it.
            """
            return text_done_sent and response_finished.is_set()

        async def _retire_finished_socket() -> None:
            """Close a finished round's socket so a spare can replace it.

            Closed in the background, tracked by the spare so the next connect
            still waits for it.
            """
            nonlocal ws, receive_task
            old_ws = ws
            ws = None
            if receive_task and not receive_task.done():
                # Released as _close_ws does before replacing a socket.
                _flush_resampler_tail()
                audio_jitter.flush()
                receive_task.cancel()
                try:
                    await receive_task
                except asyncio.CancelledError:
                    # Expected: this task was cancelled just above.
                    pass
                except Exception as exc:
                    logger.debug("ElevenLabs retired receive task cleanup failed: %s", exc)
            receive_task = None
            spare.close_tracked(old_ws)

        def _reset_session_metrics() -> None:
            nonlocal response_finished, text_done_sent, resampler
            response_finished = asyncio.Event()
            text_done_sent = False
            resampler = (
                soxr.ResampleStream(pcm_sample_rate, 48000, 1, dtype='float32')
                if pcm_sample_rate != 48000
                else None
            )
            # Reset before opening the new session's websocket and receive_task (_open_ws first calls _close_ws to stop
            # the old receive_task), preventing old audio from leaking into the new round's first packet.
            audio_jitter.reset()
            audio_done.reset()  # Reset audio_done deduplication on a new session.

        def _flush_resampler_tail() -> None:
            nonlocal resampler
            active_resampler = resampler
            if active_resampler is None:
                return
            # Mark it consumed before appending so every normal/error cleanup path is
            # idempotent and cannot finalize the same streaming resampler twice.
            resampler = None
            audio_jitter.append(
                _drain_elevenlabs_resampler(active_resampler, pcm_sample_rate)
            )

        async def _close_ws(
            send_final_empty: bool = False,
            wait_for_final: bool = False,
            interrupt: bool = False,
        ) -> None:
            nonlocal ws, receive_task, text_done_sent
            if interrupt and receive_task and not receive_task.done():
                receive_task.cancel()
                try:
                    await receive_task
                except asyncio.CancelledError:
                    # Expected during interrupt teardown.
                    pass
                except Exception as exc:
                    logger.debug("ElevenLabs interrupted receive task cleanup failed: %s", exc)
                receive_task = None
            if ws is not None:
                if send_final_empty and not text_done_sent:
                    try:
                        await ws.send(json.dumps({"close_socket": True}))
                        text_done_sent = True
                    except Exception as exc:
                        logger.debug("ElevenLabs WS close_socket send failed: %s", exc)
                if wait_for_final:
                    try:
                        await asyncio.wait_for(response_finished.wait(), timeout=30.0)
                    except Exception:
                        pass
                if interrupt:
                    # Off the interrupt path so ack is not delayed by a slow close;
                    # _open_ws waits on spare.await_cleanup() and finally drains on exit.
                    spare.close_tracked(ws)
                else:
                    # Via the spare's tracked close: an inline wait_for would
                    # cancel a slow close and leave the socket CLOSING untracked,
                    # beside the next connect. Waited for up to the socket's own
                    # 0.5s close bound, as the inline close was, so the receiver
                    # still reads what is already on the wire.
                    await spare.close_tracked_and_wait(ws, 0.6)
            ws = None
            if receive_task and not receive_task.done():
                if not interrupt:
                    _flush_resampler_tail()
                    audio_jitter.flush()
                receive_task.cancel()
                try:
                    await receive_task
                except asyncio.CancelledError:
                    # Expected when closing an active receive loop.
                    pass
                except Exception as exc:
                    logger.debug("ElevenLabs receive task cleanup failed: %s", exc)
            receive_task = None

        async def _open_ws(speech_id: str) -> None:
            nonlocal ws, receive_task, current_speech_id
            if not normalized_voice_id:
                raise RuntimeError("ElevenLabs voice_id is not configured")
            if not audio_api_key:
                raise RuntimeError("ElevenLabs API key is not configured")
            connect_started = time.perf_counter()
            try:
                adopted = await spare.take()
            except asyncio.TimeoutError:
                adopted = None
            if adopted is not None:
                ws = adopted[0]
            else:
                if not await spare.await_cleanup():
                    raise _ConnectPreempted()
                ws = await _connect_socket()
            if _defer_control():
                # An interrupt/shutdown queued while connecting owns this
                # boundary: no init or text goes out on this socket.
                spare.close_tracked(ws)
                ws = None
                raise _ConnectPreempted()
            logger.info(
                "[voice-chain] stage=tts_socket speech_id=%s host=%s preconnected=%s wait_ms=%d",
                speech_id,
                ws_host,
                adopted is not None,
                int((time.perf_counter() - connect_started) * 1000),
            )
            _reset_session_metrics()
            current_speech_id = speech_id
            receive_task = asyncio.create_task(_receive_ws_messages(speech_id))
            init_payload = _elevenlabs_dialogue_init_payload(normalized_voice_id)
            await ws.send(json.dumps(init_payload))

        async def _receive_ws_messages(speech_id: str) -> None:
            cancelled = False
            try:
                async for message in ws:
                    audio_bytes = None
                    is_final = False
                    is_turn_final = False
                    payload = None

                    if isinstance(message, bytes):
                        if message[:1] == b"{":
                            try:
                                payload = json.loads(message.decode("utf-8", errors="replace"))
                            except Exception:
                                payload = None
                        if payload is None:
                            audio_bytes = message
                    else:
                        try:
                            payload = json.loads(message)
                        except Exception:
                            preview = message if len(message) < 200 else message[:200] + "...<truncated>"
                            logger.warning("ElevenLabs WS recv non-JSON: %s", preview)
                            continue

                    if payload is not None:
                        event_type = payload.get("type")
                        has_error, is_turn_final, is_final = _elevenlabs_dialogue_event_flags(payload)
                        audio_b64 = payload.get("audio") or payload.get("data") or payload.get("delta") or ""
                        if audio_b64:
                            try:
                                audio_bytes = base64.b64decode(audio_b64)
                            except Exception as exc:
                                logger.warning("ElevenLabs WS audio decode failed: %s", exc)
                                audio_bytes = None
                        if has_error:
                            _enqueue_error(response_queue, {
                                "code": "API_REQUEST_FAILED",
                                "provider": "elevenlabs",
                                "message": f"ElevenLabs dialogue API error: {payload}",
                            })
                            continue
                        if not audio_bytes and not is_turn_final and not is_final:
                            preview = message if isinstance(message, str) else repr(message[:200])
                            logger.debug(
                                "ElevenLabs WS recv unknown event type=%r raw=%s",
                                event_type,
                                preview,
                            )
                            continue

                    if audio_bytes:
                        usable_len = len(audio_bytes) - (len(audio_bytes) % 2)
                        if usable_len <= 0:
                            continue
                        if usable_len < len(audio_bytes):
                            audio_bytes = audio_bytes[:usable_len]
                        audio_array = np.frombuffer(audio_bytes, dtype=np.int16)
                        audio_jitter.append(_resample_audio(audio_array, pcm_sample_rate, 48000, resampler))
                    if is_turn_final:
                        # Dialogue models emit a turn boundary before the session-level is_final that follows
                        # close_socket. PCM has exact turn boundaries, so release the buffered tail
                        # now, but keep receiving until is_final before publishing audio_done.
                        audio_jitter.flush()
                    if is_final:
                        _flush_resampler_tail()
                        audio_jitter.flush()  # This round's audio ended: release tails below the steady buffer threshold.
                        # flush already enqueued the tail audio; only now is this round's audio stream truly closed.
                        audio_done.emit(speech_id)
                        response_finished.set()
                        break
            except websockets.exceptions.ConnectionClosed as exc:
                if exc.code != 1000:
                    logger.info(
                        "ElevenLabs WS closed: speech_id=%s code=%s reason=%r",
                        speech_id,
                        exc.code,
                        exc.reason,
                    )
            except asyncio.CancelledError:
                cancelled = True
                raise
            except Exception as exc:
                logger.error("ElevenLabs WS receive failed: %s", exc)
            finally:
                if not cancelled:
                    _flush_resampler_tail()
                    audio_jitter.flush()
                response_finished.set()

        async def _send_text(text: str, speech_id: str, *, final: bool = False) -> None:
            if ws is None:
                raise RuntimeError("ElevenLabs WS is not connected")
            payload = _elevenlabs_dialogue_input_payload(normalized_voice_id, text)
            if final:
                payload["flush"] = True
            await ws.send(json.dumps(payload, ensure_ascii=False))

        async def _ensure_session(speech_id: str) -> None:
            nonlocal current_speech_id, pending_text_sid
            if current_speech_id != speech_id or ws is None:
                wait_for_previous_final = (
                    ws is not None
                    and text_done_sent
                    and not response_finished.is_set()
                )
                await _close_ws(send_final_empty=False, wait_for_final=wait_for_previous_final)
                if pending_text and pending_text_sid not in (None, speech_id):
                    logger.debug(
                        "ElevenLabs WS dropping stale pending text: pending_sid=%s current_sid=%s len=%d",
                        pending_text_sid,
                        speech_id,
                        sum(len(part) for part in pending_text),
                    )
                    pending_text.clear()
                    pending_text_sid = None
                await _open_ws(speech_id)

        try:
            if not normalized_voice_id:
                _enqueue_error(response_queue, {
                    "code": "TTS_VOICE_ID_MISSING",
                    "provider": "elevenlabs",
                    "message": "ElevenLabs voice_id is not configured",
                })
                response_queue.put(("__ready__", False))
                return
            if not audio_api_key:
                _enqueue_error(response_queue, {
                    "code": "API_KEY_MISSING",
                    "provider": "elevenlabs",
                    "message": "ElevenLabs API key is not configured",
                })
                response_queue.put(("__ready__", False))
                return
            response_queue.put(("__ready__", True))
            loop = asyncio.get_running_loop()
            while True:
                if deferred_requests:
                    sid, tts_text = deferred_requests.popleft()
                else:
                    try:
                        sid, tts_text = await loop.run_in_executor(None, request_queue.get)
                    except Exception:
                        break

                if sid == TTS_SHUTDOWN_SENTINEL:
                    break

                if sid == TTS_PRECONNECT_SENTINEL:
                    # A reply's LLM request just started; have its socket ready
                    # before the first text. A finished round's socket the
                    # server has not closed yet is retired first so the spare
                    # is never a second connection.
                    if ws_may_hold_connection(ws) and _round_socket_finished():
                        await _retire_finished_socket()
                    spare.start(lambda: ws_may_hold_connection(ws), after_cleanup=True)
                    continue

                if sid == "__interrupt__":
                    audio_jitter.begin_interrupt()
                    audio_done.begin_interrupt()  # Interrupted rounds send no audio_done; they use the independent cancellation channel.
                    try:
                        await _close_ws(send_final_empty=False, wait_for_final=False, interrupt=True)
                        current_speech_id = None
                        pending_text.clear()
                        pending_text_sid = None
                        deferred_requests.clear()
                        audio_jitter.reset()  # Interruption: discard buffered audio not yet released.
                        audio_done.reset()
                    finally:
                        audio_jitter.end_interrupt()
                        audio_done.end_interrupt()
                    emit_interrupt_ack(response_queue, tts_text)
                    continue

                if sid is None:
                    if pending_text and pending_text_sid is not None:
                        target_sid = pending_text_sid
                        try:
                            if ws is None or current_speech_id != target_sid:
                                await _ensure_session(target_sid)
                            if ws is not None and current_speech_id == target_sid:
                                sent_text = "".join(pending_text)
                                await _send_text(sent_text, current_speech_id)
                                _record_tts_telemetry(options['model'], len(sent_text))
                        except _ConnectPreempted:
                            # The queued interrupt/shutdown owns this boundary.
                            continue
                        except Exception as exc:
                            logger.warning("ElevenLabs WS flush pending text failed: %s", exc)
                            _enqueue_error(response_queue, {
                                "code": "API_REQUEST_FAILED",
                                "provider": "elevenlabs",
                                "message": f"ElevenLabs pending text flush failed: {exc}",
                            })
                            response_queue.put(("__reconnecting__", "TTS_RECONNECTING"))
                            await _close_ws(send_final_empty=False, wait_for_final=False)
                            current_speech_id = None
                            continue
                        pending_text.clear()
                        pending_text_sid = None
                    # close_socket flushes server buffers while receive_task drains tail audio in the background;
                    # actual closure waits for the next sid change / __interrupt__ / shutdown,
                    # avoiding up to 30 seconds of blocking here and delaying the next utterance's first audio.
                    if ws is not None and not text_done_sent:
                        try:
                            await ws.send(json.dumps({"close_socket": True}))
                            text_done_sent = True
                        except Exception as exc:
                            logger.debug("ElevenLabs WS close_socket send failed: %s", exc)
                    current_speech_id = None
                    pending_text.clear()
                    pending_text_sid = None
                    continue

                if tts_text and tts_text.strip():
                    payload_text = tts_text
                    if pending_text and pending_text_sid == sid:
                        payload_text = "".join(pending_text) + tts_text
                        pending_text.clear()
                        pending_text_sid = None
                    elif pending_text and pending_text_sid not in (None, sid):
                        logger.debug(
                            "ElevenLabs WS dropping cross-utterance pending text: pending_sid=%s current_sid=%s len=%d",
                            pending_text_sid,
                            sid,
                            sum(len(part) for part in pending_text),
                        )
                        pending_text.clear()
                        pending_text_sid = None
                    try:
                        await _ensure_session(sid)
                    except _ConnectPreempted:
                        # The queued interrupt/shutdown owns this boundary.
                        continue
                    except Exception as exc:
                        logger.warning("ElevenLabs WS ensure session failed: %s", exc)
                        pending_text.append(payload_text)
                        pending_text_sid = sid
                        await _close_ws(send_final_empty=False, wait_for_final=False)
                        current_speech_id = None
                        continue
                    try:
                        await _send_text(payload_text, current_speech_id)
                        _record_tts_telemetry(options['model'], len(payload_text))
                    except Exception as exc:
                        logger.warning("ElevenLabs WS send text failed: %s", exc)
                        pending_text.append(payload_text)
                        pending_text_sid = sid
                        await _close_ws(send_final_empty=False, wait_for_final=False)
                        current_speech_id = None

        except Exception as exc:
            logger.error("ElevenLabs WS Worker error: %s", exc, exc_info=True)
            response_queue.put(("__ready__", False))
        finally:
            # Drop the spare (and any preconnect waiting on a close) first, so
            # nothing new opens while the current socket closes; _close_ws
            # hands that socket to the tracked close, which the drain waits for.
            spare.discard()
            try:
                await _close_ws(send_final_empty=False, wait_for_final=False)
            except Exception:
                pass
            try:
                await spare.drain(2.5)
            except Exception as exc:
                logger.debug("关闭预建 TTS socket 失败: %s", exc)

    try:
        asyncio.run(async_worker())
    except Exception as exc:
        logger.error("ElevenLabs WS Worker startup failed: %s", exc, exc_info=True)
        response_queue.put(("__ready__", False))

# Recognizes TTS_PRECONNECT_SENTINEL (see .._preconnect.SpareSocket). The
# resolver binds base_url with functools.partial; core reads the flag through
# it (worker_supports_preconnect).
elevenlabs_tts_worker.supports_preconnect = True


def _elevenlabs_clone_is_selected(ctx) -> bool:
    vm = ctx.voice_meta
    return bool(vm and vm.get('provider') == 'elevenlabs')

def _elevenlabs_clone_resolve(ctx):
    vm = ctx.voice_meta or {}
    api_key = normalize_usable_tts_api_key(_resolve_elevenlabs_api_key(ctx.cm))
    if not api_key:
        logger.warning(
            "ElevenLabs 克隆音色 %s 已选中但 API Key 缺失，"
            "改用 dummy TTS worker 避免用错凭证打 ElevenLabs 端点",
            ctx.voice_id,
        )
        return dummy_tts_worker, None, None
    logger.info("检测到 ElevenLabs 克隆音色: %s，使用 ElevenLabs TTS Worker", ctx.voice_id)
    elevenlabs_options = _get_elevenlabs_options()
    base_url = vm.get('elevenlabs_base_url') or elevenlabs_options['base_url']
    return partial(elevenlabs_tts_worker, base_url=base_url), api_key, 'elevenlabs'
