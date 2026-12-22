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
"""Speech settings, text normalization, audio frames and worker entry points.

The composed TtsPipelineCoordinator owns synthesis and the response loop.
The queue, worker constructor and timeout hooks remain patchable here.

Method-only mixin: every instance attribute is assigned in
``LLMSessionManager.__init__`` (``main_logic.core.manager``).
"""

import asyncio
import hashlib
import math
import re
import time
from typing import Callable, Optional
from fastapi import WebSocketDisconnect
from config.ws_events import WsEventType
from utils.frontend_utils import (
    contains_chinese,
    replace_blank,
    replace_corner_mark,
    remove_bracket,
    is_only_punctuation,
    TtsMarkdownStripper,
    TtsBracketStripper,
    is_tts_operand_char,
    is_tts_word_char,
    strip_leading_emoji_joiners,
    strip_tts_muted_symbols,
    tts_chunk_ends_in_emoji,
    tts_chunk_trailing_name_hash,
    tts_first_unmuted_char,
    tts_chunk_trailing_minus,
    tts_compact_symbol_run,
)
from main_logic.session_state import (
    mark_manager_tts_done_pending,
    mark_manager_tts_done_queued,
    set_manager_tts_done_flags,
    reset_manager_tts_done,  # noqa: F401 - late-bound by tts_pipeline
)
from main_logic.tts_client import (
    dummy_tts_worker,
    TTS_SHUTDOWN_SENTINEL,
    TTS_AUDIO_DONE_SENTINEL,
    TTS_SOFT_FLUSH_SENTINEL,
    TTS_PRECONNECT_SENTINEL,
    TTS_PROVIDER_REGISTRY,
    worker_supports_preconnect,  # noqa: F401 - late-bound by tts_pipeline
)
from utils.config_manager import get_reserved, is_default_free_voice_id
from utils.tts.native_voice_registry import (
    is_free_lanlan_tech_route,
    is_free_preset_voice_id,
    resolve_native_voice_for_routing,
)
from utils.api_config_loader import get_livestream_config
import threading
from threading import Thread
from queue import Empty, Queue
# Admission and retry policy are read here by tts_pipeline.
from ._shared import (  # noqa: F401
    logger,
    IMMEDIATE_REPORT_TTS_CODES,
    NO_RETRY_TTS_CODES,
    TTS_RATE_LIMIT_DEADLINE_SLACK_SECONDS,
    TTS_RATE_LIMIT_MAX_RESPAWN_DELAY_SECONDS,
    TTS_RESPAWN_DELAY_SECONDS,
)
from main_logic.omni_offline_client import (  # noqa: F401
    _extract_safety_violation_error_code,
    _is_safety_violation_signal,
)
from .notices import enqueue_voice_migration_notice
from .tts_pipeline import TtsPipelineCoordinator
from .game_speech_audio_cache import GAME_SPEECH_AUDIO_CACHE, GameSpeechCaptureOwner
from .tts_records import (
    AsyncNotifyingQueue,
    TTS_FRAME_WRITE_TIMEOUT_SECONDS,
    TTS_HANDLER_CANCEL_GRACE_SECONDS,  # noqa: F401 - late-bound by tts_pipeline
    TTS_INTERRUPT_ACK_TIMEOUT_SECONDS,  # noqa: F401 - late-bound by tts_pipeline
    TTS_SOCKET_CLOSE_TIMEOUT_SECONDS,
    TtsRuntimeRecord,
    tts_output_runtime,
    MAX_LIVE_TTS_RUNTIMES,  # noqa: F401 - late-bound by tts_pipeline
    TtsCapacityError,  # noqa: F401 - late-bound by tts_pipeline
)

# Late-binding read point for symbols that tests rebind on the facade via
# ``monkeypatch.setattr("main_logic.core.<attr>", ...)``. Do NOT from-import
# those names here: a from-import snapshots the value at import time and the
# facade patch would no longer reach this module's methods.
from main_logic import core as _core_facade


class _GameSpeechPreloadCancelled(Exception):
    """Internal signal that a preload batch was superseded or torn down.

    Deliberately not ``asyncio.CancelledError``: absorbing that one to return
    a normal result swallows a genuine cancellation of the request task, so
    the coroutine reports a value to a caller that asked it to stop.
    """


class TtsRuntimeMixin:
    """TTS runtime methods (see module docstring)."""

    @property
    def tts_pipeline_coordinator(self) -> TtsPipelineCoordinator:
        return TtsPipelineCoordinator.for_manager(self)

    @staticmethod
    def _normalize_speech_playback_gain(value) -> float:
        if isinstance(value, bool):
            return 1.0
        try:
            gain = float(value)
        except (TypeError, ValueError):
            return 1.0
        if not math.isfinite(gain):
            return 1.0
        return max(0.0, min(2.0, gain))

    def remember_speech_playback_gain(self, speech_id, gain) -> float:
        """Remember a bounded per-speech mix override until its stream closes."""
        max_items = 32
        normalized = self._normalize_speech_playback_gain(gain)
        key = str(speech_id or "")
        if not key:
            return normalized
        gains = getattr(self, "_speech_playback_gains", None)
        if gains is None:
            # Compatibility for tests and integrations constructing via __new__.
            from collections import OrderedDict
            gains = self._speech_playback_gains = OrderedDict()
        gains.pop(key, None)
        # Gain 1.0 is the implicit default and needs no resident entry.
        if normalized != 1.0:
            gains[key] = normalized
            while len(gains) > max_items:
                gains.popitem(last=False)
        return normalized

    def speech_playback_gain(self, speech_id) -> float:
        key = str(speech_id or "")
        gains = getattr(self, "_speech_playback_gains", None)
        if not key or gains is None:
            return 1.0
        gain = gains.get(key, 1.0)
        if key in gains:
            gains.move_to_end(key)
        return self._normalize_speech_playback_gain(gain)

    def release_speech_playback_gain(self, speech_id) -> None:
        gains = getattr(self, "_speech_playback_gains", None)
        if gains is not None:
            gains.pop(str(speech_id or ""), None)

    def clear_speech_playback_gains(self) -> None:
        gains = getattr(self, "_speech_playback_gains", None)
        if gains is not None:
            gains.clear()

    def _begin_game_speech_completion_wait(self, speech_id: object) -> asyncio.Future:
        """Create the single bounded completion slot used by game speech."""
        self._cancel_game_speech_completion_wait()
        future = asyncio.get_running_loop().create_future()
        speech_key = str(speech_id or "")
        self._game_speech_completion_waiter = (speech_key, future)
        self._game_speech_delivery_state = (speech_key, True)
        return future

    def _mark_game_speech_delivery_failed(self, speech_id: object) -> None:
        """Latch a failed chunk/done delivery for the current bounded slot."""
        speech_key = str(speech_id or "")
        slot = getattr(self, "_game_speech_delivery_state", None)
        if slot and slot[0] == speech_key:
            self._game_speech_delivery_state = (speech_key, False)
        elif slot is None and speech_key:
            # Cache-capture tests and legacy callers may stream without the
            # HTTP completion waiter. Keep the same single bounded failure
            # latch until their matching audio_done arrives.
            self._game_speech_delivery_state = (speech_key, False)

    def _game_speech_delivery_succeeded(self, speech_id: object) -> bool:
        slot = getattr(self, "_game_speech_delivery_state", None)
        if not slot or slot[0] != str(speech_id or ""):
            return True
        return bool(slot[1])

    def _clear_game_speech_delivery_state(self, speech_id: object | None = None) -> None:
        slot = getattr(self, "_game_speech_delivery_state", None)
        if speech_id is not None and slot and slot[0] != str(speech_id or ""):
            return
        self._game_speech_delivery_state = None

    def _fail_dropped_tts_speech(self, speech_ids) -> None:
        """Settle rounds whose cached TTS text is discarded without synthesis.

        A completion waiter for such a round would otherwise sit out its
        timeout, because no audio_done will ever arrive for it. Also release
        any non-interrupting sticker queue waiting on those dropped rounds.
        """
        current_sid = getattr(self, "current_speech_id", None)
        dropped_current = False
        for speech_id in speech_ids:
            GAME_SPEECH_AUDIO_CACHE.fail_capture(self, speech_id)
            self._resolve_game_speech_completion_wait(speech_id, False)
            if current_sid and speech_id == current_sid:
                dropped_current = True
        if getattr(self, "_tts_done_pending_until_ready", False):
            set_manager_tts_done_flags(self, pending=False)
            if current_sid:
                dropped_current = True
        if dropped_current:
            note_done = getattr(self, "_note_tts_audio_generation_done", None)
            if callable(note_done):
                note_done(current_sid)

    def _resolve_game_speech_completion_wait(self, speech_id: object, completed: bool) -> None:
        slot = getattr(self, "_game_speech_completion_waiter", None)
        if not slot or slot[0] != str(speech_id or ""):
            return
        self._game_speech_completion_waiter = None
        self._clear_game_speech_delivery_state(speech_id)
        future = slot[1]
        if not future.done():
            future.set_result(bool(completed))

    def _cancel_game_speech_completion_wait(self) -> None:
        slot = getattr(self, "_game_speech_completion_waiter", None)
        self._game_speech_completion_waiter = None
        self._clear_game_speech_delivery_state(slot[0] if slot else None)
        if slot and not slot[1].done():
            slot[1].set_result(False)

    def _remember_game_speech_correlation(self, speech_id: object, correlation_id: object) -> None:
        speech_key = str(speech_id or "")
        correlation_key = str(correlation_id or "")[:128]
        self._game_speech_correlation = (
            (speech_key, correlation_key)
            if speech_key and correlation_key
            else None
        )

    def _game_speech_correlation_for(self, speech_id: object) -> str:
        slot = getattr(self, "_game_speech_correlation", None)
        if not slot or slot[0] != str(speech_id or ""):
            return ""
        return slot[1]

    def _clear_game_speech_correlation(self, speech_id: object | None = None) -> None:
        slot = getattr(self, "_game_speech_correlation", None)
        if speech_id is not None and slot and slot[0] != str(speech_id or ""):
            return
        self._game_speech_correlation = None

    async def _wait_for_game_speech_completion(
        self,
        speech_id: object,
        future: asyncio.Future,
        timeout: float,
    ) -> bool:
        """Wait with a hard lifetime and release the slot on every exit path."""
        try:
            return bool(await asyncio.wait_for(
                asyncio.shield(future),
                timeout=max(0.1, min(float(timeout), 55.0)),
            ))
        except asyncio.TimeoutError:
            return False
        except asyncio.CancelledError:
            raise
        finally:
            slot = getattr(self, "_game_speech_completion_waiter", None)
            if slot and slot[0] == str(speech_id or "") and slot[1] is future:
                self._game_speech_completion_waiter = None
                self._clear_game_speech_delivery_state(speech_id)
                if not future.done():
                    future.set_result(False)

    def _get_text_guard_max_length(self) -> int:
        """Read the user-configured reply token cap.
        Unit: tiktoken (o200k_base) tokens. 0 = unlimited (returns 999999).
        Default 300 tokens ≈ 400 CJK characters / ~1200 English characters.
        """
        try:
            # Prefer conversation settings; fall back to core configuration if absent.
            conversation_settings = _core_facade.load_global_conversation_settings()
            if 'textGuardMaxLength' in conversation_settings:
                value = int(conversation_settings['textGuardMaxLength'])
            else:
                value = int(self._config_manager.get_core_config().get('TEXT_GUARD_MAX_LENGTH', 300))
            # Zero / negative means unlimited, matching OmniOfflineClient.__init__ /
            # update_max_response_length. Previously negative values raised and
            # fell back to 300, silently degrading existing -1 configurations.
            if value <= 0:
                return 999999
            return value
        except Exception:
            return 300

    def _reset_tts_replay_state(self) -> None:
        """Forget text retained for configured-provider runtime recovery."""
        self._tts_replay_speech_id = None
        self._tts_replay_chunks = []
        self._tts_replay_sent_chunks = []
        self._tts_replay_done = False
        self._tts_replay_audio_emitted = False
        self._tts_replay_sentence_audio_emitted = False

    def _remember_tts_replay_chunk(self, speech_id, text: str) -> None:
        """Retain one raw text chunk until the active utterance is replaced."""
        if speech_id != getattr(self, "_tts_replay_speech_id", None):
            self._reset_tts_replay_state()
            self._tts_replay_speech_id = speech_id
        if text:
            self._tts_replay_chunks.append((speech_id, text))

    def _remember_tts_sent_chunk(self, speech_id, text: str) -> None:
        """Retain text actually submitted to a sentence-aware worker."""
        if speech_id == getattr(self, "_tts_replay_speech_id", None) and text:
            self._tts_replay_sent_chunks.append((speech_id, text))

    def _consume_tts_replay_sentence(self, speech_id, sentence: str) -> None:
        """Remove one confirmed audible sentence from the fallback suffix."""
        if speech_id != getattr(self, "_tts_replay_speech_id", None) or not sentence:
            return
        remaining = "".join(
            text
            for sid, text in getattr(self, "_tts_replay_sent_chunks", ())
            if sid == speech_id
        )
        if not remaining.startswith(sentence):
            # On boundary mismatch, retain text rather than wrongly removing unplayed content.
            logger.warning("TTS 回放句界不匹配，保留现有未确认文本")
            return
        remaining = remaining[len(sentence):]
        self._tts_replay_sent_chunks = (
            [(speech_id, remaining)] if remaining else []
        )

    def _put_tts_text(self, speech_id, text: str) -> None:
        """Put one cleaned text chunk on the TTS request queue (the only place text is queued).

        Also records it for replay / echo suppression, and reports its length
        to the ``on_enqueued`` callback of a streaming mirror speech with
        this ``speech_id`` (``open_mirror_speech_stream``); ordinary chat
        registers none. The caller holds ``tts_cache_lock``.
        """
        self.tts_request_queue.put((speech_id, text))
        self._remember_tts_sent_chunk(speech_id, text)
        self._remember_pending_ai_voice_echo(speech_id, text)
        callbacks = getattr(self, "_mirror_stream_callbacks", None)
        callback = callbacks.get(speech_id) if callbacks and speech_id is not None else None
        if callback is not None:
            try:
                callback(len(text))
            except Exception as exc:
                logger.warning("mirror speech enqueue callback failed: %s", exc)

    def _enqueue_tts_text_chunk(self, speech_id, text: str) -> None:
        """Enqueue a text chunk into the TTS queue; http_sentence-class providers go through the normalizer.

        The caller must already hold ``self.tts_cache_lock`` (consistent with the
        existing put call sites). For ws_bistream-class providers (qwen / step /
        cosyvoice), text fragments are sent straight to the server, skipping the
        normalizer to avoid pending_spaces latency and CJK-boundary space removal
        disturbing the server's synthesis cadence. Control signals
        (``__interrupt__`` interrupt / ``(None, None)`` end-of-utterance flush /
        ``("__shutdown__", None)`` worker exit) should still be sent directly via
        ``tts_request_queue.put``, calling ``_reset_tts_stream_normalizer`` at the
        appropriate moment.
        """
        # Retain pre-normalized text because the replacement may use another protocol class.
        # Preserve raw pre-normalization text; fallback worker may use another protocol class and need original-text replay.
        self._remember_tts_replay_chunk(speech_id, text)

        # On speech_id change, reset all stripper state (discard pending content from previous turn).
        if speech_id != self._tts_norm_speech_id:
            self._tts_stream_normalizer.reset()
            self._tts_markdown_stripper.reset()
            self._tts_bracket_stripper.reset()
            self._reset_tts_symbol_gap()
            self._tts_norm_speech_id = speech_id

        if self._tts_normalize_enabled:
            text = self._tts_stream_normalizer.feed(text)
            if not text:
                return
        # Fixed markdown → bracket order: strip links to text before bracket processing.
        text = self._tts_markdown_stripper.feed(text)
        if not text:
            return
        text = self._tts_bracket_stripper.feed(text)
        if not text:
            return
        # Final pass: remove pronounceable decorative / technical symbols (@, |, etc.); preserve operators, currency,
        # minus signs, C#'s #, and ordinary punctuation.
        text = self._strip_tts_symbols_across_chunks(text)
        if getattr(self, "_tts_pending_name_hash", ""):
            # With chunks 'C', '#', the # is undecided: idle soft flush would synthesize C first, losing C# pronunciation.
            # Wait for the next chunk or finalization to resolve #.
            self._cancel_tts_soft_flush()
            if text:
                self._put_tts_text(speech_id, text)
            return
        if not text:
            return
        self._put_tts_text(speech_id, text)
        logger.debug(
            "[voice-chain] stage=tts_enqueue speech_id=%s text_len=%d",
            speech_id,
            len(text),
        )
        # Every enqueued chunk resets idle timer to idle seconds later; if text stops and done
        # is delayed, let the worker synthesize its buffered final phrase first.
        self._arm_tts_soft_flush(speech_id)

    @staticmethod
    def _tts_soft_flush_idle_seconds() -> float:
        """How long the turn's text may go quiet before the worker is told to flush.

        Measured on lanlan.app: gaps between transcript deltas inside one reply
        stay under ~0.6s, while ``response.done`` trails the last delta by 1.2s
        in the good case and 9.5s in the bad one. 1s sits between the two.
        Overridable via ``NEKO_TTS_SOFT_FLUSH_IDLE_SECONDS`` (floored at 0.3s so
        a typo cannot turn every inter-word pause into a synthesizer rebuild).
        """
        import os
        raw = os.environ.get("NEKO_TTS_SOFT_FLUSH_IDLE_SECONDS", "").strip()
        if not raw:
            return 1.0
        try:
            return max(0.3, float(raw))
        except ValueError:
            return 1.0

    def _arm_tts_soft_flush(self, speech_id) -> None:
        """(Re)start the idle timer that asks the worker to flush the held tail.

        Only for realtime voice sessions on a provider whose worker understands
        ``TTS_SOFT_FLUSH_SENTINEL``. In text mode the completion callback lands
        right behind the last chunk, so there is nothing to bridge; a worker
        that does not know the sentinel would read it as a new speech id.
        """
        if not getattr(self, "_tts_soft_flush_supported", False):
            return
        if getattr(self, "input_mode", None) != "audio":
            return
        self._cancel_tts_soft_flush()
        try:
            self._tts_soft_flush_task = self._fire_task(
                self._tts_soft_flush_after_idle(speech_id)
            )
        except RuntimeError:
            # No running loop (synchronous test fixture enqueues directly): no fallback, simply do not send.
            self._tts_soft_flush_task = None

    def request_tts_preconnect(self) -> bool:
        """Ask the TTS worker to open the next speech's socket now.

        Called when a reply's LLM request starts, so the socket handshake runs
        while the model is still producing its first text instead of after it.
        Only for workers that recognize ``TTS_PRECONNECT_SENTINEL``; a worker
        that does not would read it as a new speech id. Returns whether the
        request was queued.
        """
        if not getattr(self, "_tts_preconnect_supported", False):
            return False
        if not getattr(self, "use_tts", True):
            # Replies are not spoken through this worker (it may still be alive
            # for the mirror channel, see _clear_tts_pipeline).
            return False
        if getattr(self, "_tts_quota_blocked", False):
            # Every connect is refused until the quota window passes.
            return False
        if not (self.tts_ready and self.tts_thread and self.tts_thread.is_alive()):
            return False
        self.tts_request_queue.put((TTS_PRECONNECT_SENTINEL, None))
        return True

    def _cancel_tts_soft_flush(self) -> None:
        task = getattr(self, "_tts_soft_flush_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._tts_soft_flush_task = None

    async def _tts_soft_flush_after_idle(self, speech_id) -> None:
        """Fire the soft flush if the turn is still open and still this speech.

        Everything that would make the flush wrong is re-checked under the
        cache lock after the sleep: the round already has its done sentinel
        queued (or deferred until the worker is ready — the pending chunks will
        re-arm this timer when they flush), the speech id moved on (barge-in /
        rotation), the worker went away, or chunks are still waiting to be
        replayed to it.
        """
        runtime = self._snapshot_tts_runtime()
        await asyncio.sleep(self._tts_soft_flush_idle_seconds())
        async with self.tts_cache_lock:
            if not self._tts_runtime_is_current(runtime):
                return
            if self._tts_done_queued_for_turn or self._tts_done_pending_until_ready:
                return
            if speech_id is None or speech_id != self.current_speech_id:
                return
            if not (self.tts_ready and self.tts_thread and self.tts_thread.is_alive()):
                return
            if self.tts_pending_chunks:
                return
            self.tts_request_queue.put((TTS_SOFT_FLUSH_SENTINEL, speech_id))
        logger.debug("TTS 文本空闲 %.1fs 且 done 未到，发软 flush speech_id=%s",
                     self._tts_soft_flush_idle_seconds(), speech_id)

    def _reset_tts_stream_normalizer(self) -> None:
        """Clear all TTS text stripper state. Called on interrupt / turn end / session rebuild."""
        self._tts_stream_normalizer.reset()
        self._tts_markdown_stripper.reset()
        self._tts_bracket_stripper.reset()
        self._reset_tts_symbol_gap()
        self._tts_norm_speech_id = None

    def _reset_tts_symbol_gap(self) -> None:
        self._tts_last_spoken_char = ""
        # Last two pronounced characters: deciding whether leading # belongs to names like C# needs two-character context.
        self._tts_last_spoken_tail = ""
        self._tts_symbol_gap_pending = False
        self._tts_prev_chunk_ended_emoji = False
        self._tts_pending_minus = ""
        self._tts_pending_name_hash = ""
        self._tts_deferred_symbols = ""

    def _strip_tts_symbols_across_chunks(self, text: str) -> str:
        """Apply ``strip_tts_muted_symbols`` to one streamed chunk, keeping the
        separator a symbol-only chunk stood for.

        Streaming often splits ``3~5`` into ``"3"``, ``"~"``, ``"5"``. The middle
        chunk filters to nothing, and dropping it would glue the neighbours into
        ``35``. When that happens between an ASCII letter/digit and the next
        chunk's ASCII letter/digit, the next chunk gets a leading space instead.
        A minus sign cut off at the end of a chunk ("x = -" + "5") is likewise
        re-attached when the next chunk starts with a digit, and the "#" of a
        name split off its letter ("C" + "#" + " dev") is kept.
        Returns ``""`` when nothing is left to speak.
        """
        if text and not text.strip():
            # Pass whitespace-only chunks unchanged (streaming providers without normalizer use them to separate
            # '9', ' ', '28'); record as previous character so next chunk needs no extra space.
            pending_name_hash = getattr(self, "_tts_pending_name_hash", "")
            self._tts_symbol_gap_pending = False
            self._tts_prev_chunk_ended_emoji = False
            self._tts_pending_minus = ""
            self._tts_pending_name_hash = ""
            self._tts_deferred_symbols = ""
            self._tts_last_spoken_char = text[-1]
            self._tts_last_spoken_tail = (
                getattr(self, "_tts_last_spoken_tail", "") + pending_name_hash + text
            )[-2:]
            return pending_name_hash + text
        if getattr(self, "_tts_prev_chunk_ended_emoji", False):
            # Prior chunk ended in emoji: leading zero-width joiners / variation selectors here are residue of a split
            # composite emoji; remove them too.
            text = strip_leading_emoji_joiners(text)
            if not text:
                return ""
        self._tts_prev_chunk_ended_emoji = tts_chunk_ends_in_emoji(text)
        last = getattr(self, "_tts_last_spoken_char", "")
        last_tail = getattr(self, "_tts_last_spoken_tail", "") or last
        # Trailing minus cannot see next chunk's number and would be stripped as a symbol: remember it,
        # restoring when next chunk starts with a digit.
        pending_minus = getattr(self, "_tts_pending_minus", "")
        # Include earlier unspoken symbol-only chunks when deciding, so chunk boundaries do not change results:
        # 'C', '#', '-', '5' equals 'C#-5'; '3', '@', '-', '5' equals '3@-5'.
        deferred_symbols = getattr(self, "_tts_deferred_symbols", "")
        self._tts_pending_minus = tts_chunk_trailing_minus(
            deferred_symbols + text, last_tail
        )
        # C# may split ('C', '#', ' dev'; 'a#', '@', 'b'): trailing # cannot see
        # following text, so buffer until next nonempty chunk or finalization; intervening symbol-only chunks do not count.
        pending_name_hash = getattr(self, "_tts_pending_name_hash", "")
        held_name_hash = tts_chunk_trailing_name_hash(text, last_tail)
        cleaned = strip_tts_muted_symbols(text, last_tail)
        if held_name_hash and cleaned.endswith(held_name_hash):
            cleaned = cleaned[: -len(held_name_hash)]
        if not cleaned or not cleaned.strip():
            # Entire chunk is symbols: remember a separator existed and let next chunk decide whether to insert a space.
            if held_name_hash:
                self._tts_pending_name_hash = held_name_hash
            if text and text.strip() and is_tts_operand_char(last):
                self._tts_symbol_gap_pending = True
            self._tts_deferred_symbols = tts_compact_symbol_run(
                deferred_symbols + text
            )
            return ""
        # This chunk's buffered trailing # also counts as unspoken symbol: 'C#', '-', '5' equals 'C#-5'.
        self._tts_deferred_symbols = held_name_hash
        self._tts_pending_name_hash = held_name_hash
        next_char = tts_first_unmuted_char(text)
        minus_follows = bool(pending_minus) and cleaned[0].isdigit()
        prefix = ""
        if pending_name_hash and (
            minus_follows or not (next_char.isascii() and next_char.isalnum())
        ):
            prefix += pending_name_hash
        if minus_follows:
            prefix += pending_minus
        if prefix:
            cleaned = prefix + cleaned
        elif (
            getattr(self, "_tts_symbol_gap_pending", False)
            and is_tts_operand_char(last)
            and is_tts_word_char(cleaned[0])
        ):
            cleaned = " " + cleaned
        # Buffered trailing #: there was a separator; insert space when next chunk starts alphanumeric.
        self._tts_symbol_gap_pending = bool(held_name_hash) and is_tts_word_char(
            cleaned[-1]
        )
        self._tts_last_spoken_char = cleaned[-1]
        self._tts_last_spoken_tail = (last_tail + cleaned)[-2:]
        return cleaned

    def _request_tts_done_locked(self) -> str:
        """Request that a TTS end signal be enqueued for the current turn.

        The caller must already hold ``self.tts_cache_lock``. If text is still
        pending or the worker isn't ready yet, only the deferred state is recorded,
        and `_flush_tts_pending_chunks()` re-sends it after ready, so that
        `(None, None)` never enters the queue before the text chunks.
        """
        if self._tts_done_queued_for_turn:
            return "already"

        worker_alive = bool(self.tts_thread and self.tts_thread.is_alive())
        if not worker_alive:
            return "no_worker"

        # Turn is finalizing (queued immediately or replayed after readiness): idle soft flush no longer matters.
        self._cancel_tts_soft_flush()

        if not self.tts_ready or self.tts_pending_chunks:
            self._tts_replay_done = True
            mark_manager_tts_done_pending(self)
            return "deferred"

        # Emit pending markdown/bracket stripper content via fallback: chain markdown.flush()
        # → bracket.feed(...) → bracket.flush(), matching _enqueue_tts_text_chunk's
        # composition order. markdown.flush strips residual lone markers before emitting;
        # bracket.feed handles remaining bracket characters, while bracket.flush resets without reading
        # unclosed bracket content. normalizer.flush always returns "", so omit it.
        # Leave dangling * _ ~ ` to symbol filtering below, which remembers the prior chunk ending and can insert separating spaces.
        flushed = self._tts_markdown_stripper.flush(keep_symbol_markers=True)
        if flushed:
            flushed = self._tts_bracket_stripper.feed(flushed)
        self._tts_bracket_stripper.flush()
        if flushed:
            flushed = self._strip_tts_symbols_across_chunks(flushed)
        # Turn ends with 'C', '#' or finalization buffer itself ends in C#: buffered # has no
        # next chunk to supply context, so release it on finalization too.
        pending_name_hash = getattr(self, "_tts_pending_name_hash", "")
        self._tts_pending_name_hash = ""
        if pending_name_hash:
            flushed = (flushed or "") + pending_name_hash
        if flushed and self._tts_norm_speech_id is not None:
            self._put_tts_text(self._tts_norm_speech_id, flushed)

        self.tts_request_queue.put((None, None))
        # Keep streaming mirror's enqueue callback registered until its end marker actually queues (immediate or readiness replay both pass here),
        # handing the TTS turn to the next stream at the same moment.
        callbacks = getattr(self, "_mirror_stream_callbacks", None)
        if callbacks:
            callbacks.pop(self.current_speech_id, None)
        ends = getattr(self, "_mirror_stream_ends", None)
        end_queued = ends.pop(self.current_speech_id, None) if ends else None
        if end_queued is not None:
            end_queued()
        self._tts_replay_done = True
        mark_manager_tts_done_queued(self)
        return "queued"

    async def _request_tts_done_for_turn(
        self,
        source: str,
        expected_speech_id: str | None = None,
    ) -> str:
        """Thread-safely request the TTS end signal for the current turn.

        ``expected_speech_id`` is an optional sid check: callers holding a snapshot
        of this turn's sid pass it in, and the function only sends done after
        confirming inside the lock that ``self.current_speech_id`` still equals the
        snapshot. In recovery / proactive scenarios where the user starts a new
        turn between awaits, the old turn's done signal would otherwise terminate
        the new turn's TTS outright (first sentence clipped / whole turn silent).
        Omitting it keeps the original behavior: always send done."""
        if not self.use_tts:
            return "disabled"

        runtime = self._snapshot_tts_runtime()
        async with self.tts_cache_lock:
            if not self._tts_runtime_is_current(runtime) or not self._tts_output_is_current():
                return "stale"
            if expected_speech_id is not None and self.current_speech_id != expected_speech_id:
                logger.debug(
                    "%s: stale TTS done skipped (expected=%s current=%s)",
                    source, expected_speech_id, self.current_speech_id,
                )
                return "stale"
            status = self._request_tts_done_locked()

        if status == "already":
            logger.debug("%s: TTS done 已排入队列，跳过重复信号", source)
        elif status == "deferred":
            logger.debug("%s: TTS 未就绪或仍有 pending chunk，延迟排入 done 信号", source)

        return status

    def _can_preserve_tts_ready_for_session_start(self) -> bool:
        """A live, previously-ready TTS worker will not emit __ready__ again."""
        current_key = self._build_tts_runtime_key()
        worker_key = getattr(self, "_tts_runtime_key", None)
        return bool(
            self.tts_ready
            and self._tts_runtime_is_current(self._snapshot_tts_runtime())
            and self.tts_thread is not None
            and self.tts_thread.is_alive()
            and current_key == worker_key
        )

    @staticmethod
    def resolve_tts_api_key(provider_key: str | None, api_key_override: str | None, tts_config: dict) -> str:
        return _core_facade.resolve_tts_api_key(provider_key, api_key_override, tts_config)

    def _build_tts_runtime_key(self) -> tuple:
        """Return the effective TTS worker identity for ready-state reuse."""
        try:
            core_config = self._config_manager.get_core_config()
            if core_config.get('DISABLE_TTS', False):
                return ("disabled",)
            route_voice_id, has_custom = self._effective_tts_route()
            _, api_key_override, provider_key = _core_facade.get_tts_worker(
                core_api_type=self.core_api_type,
                has_custom_voice=has_custom,
                voice_id=route_voice_id,
                excluded_provider_keys=getattr(
                    self, "_tts_excluded_provider_keys", frozenset()
                ),
            )
            tts_config = self._config_manager.get_model_api_config(
                'tts_custom' if has_custom else 'tts_default'
            )
            api_key = self.resolve_tts_api_key(provider_key, api_key_override, tts_config)
            endpoint_identity = _core_facade.tts_provider_endpoint_runtime_identity(
                provider_key,
                core_config,
                cm=self._config_manager,
            )
            # Workers that read the settings-page fallback voice bind it at start,
            # so a changed fallback voice must restart them.
            hosted_default_voice = _core_facade.tts_provider_default_voice_identity(
                provider_key,
                core_config,
                voice_id=route_voice_id,
            )
            return (
                provider_key,
                self.core_api_type,
                route_voice_id,
                bool(getattr(self, "_is_free_preset_voice", False)),
                bool(has_custom),
                tts_config.get('base_url', ''),
                tts_config.get('model', ''),
                endpoint_identity,
                hosted_default_voice,
                api_key,
                tuple(sorted(getattr(self, "_tts_excluded_provider_keys", frozenset()))),
            )
        except Exception:
            return (
                "fallback",
                getattr(self, "core_api_type", ""),
                getattr(self, "voice_id", ""),
                bool(getattr(self, "_is_free_preset_voice", False)),
            )

    def game_speech_audio_cache_identity(
        self,
        clean_text: str,
        *,
        render_language: str = "",
    ) -> tuple[str, str]:
        """Return opaque runtime and utterance hashes for mini-game audio reuse.

        ``render_language`` lets a caller that must not mutate the shared
        session locale (silent preload) key its audio under the locale it was
        asked for. Empty means "use whatever the session currently renders in",
        which is what the interactive speak path wants.
        """
        language = str(
            render_language
            or getattr(self, "_conversation_render_language", "")
            or getattr(self, "_conversation_turn_language", "")
            or getattr(self, "user_language", "")
            or ""
        ).strip()
        runtime_material = (
            "neko-game-speech-audio-v1",
            self._build_tts_runtime_key(),
            language,
        )
        runtime_signature = hashlib.sha256(
            repr(runtime_material).encode("utf-8", errors="strict")
        ).hexdigest()
        cache_key = hashlib.sha256(
            repr((runtime_signature, str(clean_text))).encode("utf-8", errors="strict")
        ).hexdigest()
        return cache_key, runtime_signature

    def current_game_speech_audio_runtime_signature(self) -> str:
        return self.game_speech_audio_cache_identity("")[1]

    def _resolve_tts_worker_spec(self):
        """Resolve the current project TTS worker without mutating runtime state."""
        core_config = self._config_manager.get_core_config()
        route_voice_id = self.voice_id or ""
        if core_config.get("DISABLE_TTS", False):
            return dummy_tts_worker, "", route_voice_id, None, True, {}
        route_voice_id, has_custom = self._effective_tts_route()
        worker, api_key_override, provider_key = _core_facade.get_tts_worker(
            core_api_type=self.core_api_type,
            has_custom_voice=has_custom,
            voice_id=route_voice_id,
            excluded_provider_keys=getattr(
                self, "_tts_excluded_provider_keys", frozenset()
            ),
        )
        tts_config = self._config_manager.get_model_api_config(
            "tts_custom" if has_custom else "tts_default"
        )
        api_key = self.resolve_tts_api_key(
            provider_key, api_key_override, tts_config
        )
        return worker, api_key, route_voice_id, provider_key, False, dict(tts_config or {})

    @staticmethod
    def _normalize_game_speech_preload_text(clean_text: str, *, normalize_spaces: bool) -> str:
        # Gated on contains_chinese exactly like normalize_text() below, which
        # is what the real speak path runs. replace_blank drops every ASCII
        # space whose neighbour is non-ASCII, so applying it unconditionally
        # glued Korean/Cyrillic/Thai words together -- and produced cached audio
        # that differs from what the same line would sound like when spoken.
        text = (
            replace_blank(clean_text)
            if normalize_spaces and contains_chinese(clean_text)
            else clean_text
        )
        markdown = TtsMarkdownStripper()
        bracket = TtsBracketStripper()
        markdown_output = markdown.feed(text) + markdown.flush(keep_symbol_markers=True)
        spoken = bracket.feed(markdown_output)
        bracket.flush()
        # Use the same symbol filter as _enqueue_tts_text_chunk so cached audio matches
        # actual pronunciation of the same sentence.
        return strip_tts_muted_symbols(str(spoken or "")).strip()

    def cancel_game_speech_preloads(self) -> None:
        """Cancel active/queued preload batches and wake their isolated workers."""
        self._game_speech_preload_cancel_epoch = (
            int(getattr(self, "_game_speech_preload_cancel_epoch", 0)) + 1
        )
        workers = getattr(self, "_game_speech_preload_active_workers", {})
        for request_queue in list(workers.values()):
            try:
                request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
            except Exception:
                pass
        response_queues = getattr(self, "_game_speech_preload_response_queues", ())
        for response_queue in list(response_queues):
            try:
                response_queue.notify_waiter()
            except Exception:
                pass

    async def preflight_game_speech_audio(self, text: str, *, render_language: str = "") -> dict:
        """Validate the current provider even when the probe audio is cached."""
        worker, _key, _voice, provider, disabled, config = self._resolve_tts_worker_spec()
        if disabled:
            return {"ok": False, "reason": "tts_disabled"}
        if not self._tts_worker_supports_completion(worker, provider, config):
            return {"ok": False, "reason": "completion_unavailable"}
        return await self.preload_game_speech_audio([text], render_language=render_language)

    async def preload_game_speech_audio(
        self,
        lines: list[str],
        *,
        render_language: str = "",
    ) -> dict:
        """Silently synthesize bounded mini-game text into the reusable cache.

        The caller passes its request locale instead of writing it onto the
        shared session: this batch runs for tens of seconds behind its own lock,
        and every concurrent speak/preload/UI language change would otherwise
        move the field the cache identity is derived from.
        """
        max_lines = 32
        max_pending_batches = 4
        ready_timeout_seconds = 30.0
        item_timeout_seconds = max(
            0.05,
            min(
                float(
                    getattr(
                        self,
                        "_game_speech_preload_item_timeout_seconds",
                        90.0,
                    )
                ),
                90.0,
            ),
        )
        unique_lines: list[str] = []
        seen: set[str] = set()
        for value in list(lines or []):
            clean = str(value or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            unique_lines.append(clean)
        if not unique_lines:
            return {"ok": False, "reason": "missing_lines", "results": []}
        if len(unique_lines) > max_lines:
            return {
                "ok": False,
                "reason": "too_many_lines",
                "limit": max_lines,
                "results": [],
            }

        if not hasattr(self, "_game_speech_preload_lock"):
            self._game_speech_preload_lock = asyncio.Lock()
            self._game_speech_preload_pending_batches = 0
            self._game_speech_preload_cancel_epoch = 0
            self._game_speech_preload_active_workers = {}
            self._game_speech_preload_response_queues = set()
        elif not hasattr(self, "_game_speech_preload_response_queues"):
            self._game_speech_preload_response_queues = set()
        pending = int(getattr(self, "_game_speech_preload_pending_batches", 0))
        if pending >= max_pending_batches:
            return {"ok": False, "reason": "busy", "results": []}
        self._game_speech_preload_pending_batches = pending + 1
        epoch = int(self._game_speech_preload_cancel_epoch)

        def summarize(result_map: dict[int, dict], reason: str = "") -> dict:
            ordered = [result_map[index] for index in sorted(result_map)]
            loaded_count = sum(item["status"] == "loaded" for item in ordered)
            hit_count = sum(item["status"] == "hit" for item in ordered)
            response = {
                "ok": all(
                    item["status"] in {"loaded", "hit"} for item in ordered
                ),
                "results": ordered,
                "loaded": loaded_count,
                "hits": hit_count,
                "failed": len(ordered) - loaded_count - hit_count,
            }
            if reason:
                response["reason"] = reason
            return response

        try:
            async with self._game_speech_preload_lock:
                if epoch != self._game_speech_preload_cancel_epoch:
                    raise _GameSpeechPreloadCancelled
                active_workers = self._game_speech_preload_active_workers
                for active_thread in list(active_workers):
                    if not active_thread.is_alive():
                        active_workers.pop(active_thread, None)
                if active_workers:
                    return {
                        "ok": False,
                        "reason": "worker_cleanup_pending",
                        "results": [],
                    }
                results_by_index: dict[int, dict] = {}
                pending_lines: list[tuple[int, str, str, str]] = []
                for index, clean in enumerate(unique_lines):
                    cache_key, runtime_signature = (
                        self.game_speech_audio_cache_identity(
                            clean, render_language=render_language,
                        )
                    )
                    if GAME_SPEECH_AUDIO_CACHE.get(cache_key) is not None:
                        results_by_index[index] = {"index": index, "status": "hit"}
                    else:
                        pending_lines.append(
                            (index, clean, cache_key, runtime_signature)
                        )
                if not pending_lines:
                    return summarize(results_by_index)
                worker, api_key, route_voice_id, provider_key, disabled, tts_config = (
                    self._resolve_tts_worker_spec()
                )
                if disabled:
                    for index, _clean, _key, _signature in pending_lines:
                        results_by_index[index] = {
                            "index": index,
                            "status": "failed",
                            "reason": "tts_disabled",
                        }
                    return summarize(results_by_index, "tts_disabled")
                if not self._tts_worker_supports_completion(
                    worker,
                    provider_key,
                    tts_config,
                ):
                    for index, _clean, _key, _signature in pending_lines:
                        results_by_index[index] = {
                            "index": index,
                            "status": "failed",
                            "reason": "tts_unavailable",
                        }
                    return summarize(results_by_index, "tts_unavailable")

                meta = TTS_PROVIDER_REGISTRY.get(provider_key) if provider_key else None
                normalize_spaces = not meta or meta.category != "ws_bistream"
                loop = asyncio.get_running_loop()
                request_queue = Queue()
                response_queue = AsyncNotifyingQueue(loop)
                worker_done = threading.Event()
                capture_owner = GameSpeechCaptureOwner()

                def _run_preload_worker() -> None:
                    try:
                        worker(request_queue, response_queue, api_key, route_voice_id)
                    finally:
                        worker_done.set()
                        response_queue.notify_waiter()

                thread = Thread(
                    target=_run_preload_worker,
                    daemon=True,
                )

                async def next_response(response_deadline: float):
                    async with asyncio.timeout_at(response_deadline):
                        while True:
                            gen = response_queue.signal_generation
                            if epoch != self._game_speech_preload_cancel_epoch:
                                raise _GameSpeechPreloadCancelled
                            try:
                                return response_queue.get_nowait()
                            except Empty:
                                pass
                            if (
                                (worker_done.is_set() or not thread.is_alive())
                                and response_queue.empty()
                            ):
                                raise RuntimeError("tts_worker_stopped")
                            if loop.time() >= response_deadline:
                                raise TimeoutError
                            await response_queue.wait_change(gen)

                thread_started = False
                try:
                    self._game_speech_preload_active_workers[thread] = request_queue
                    self._game_speech_preload_response_queues.add(response_queue)
                    thread.start()
                    thread_started = True
                    ready = False
                    ready_deadline = loop.time() + ready_timeout_seconds
                    try:
                        while not ready:
                            message = await next_response(ready_deadline)
                            if (
                                isinstance(message, tuple)
                                and len(message) == 2
                                and message[0] == "__ready__"
                            ):
                                if message[1] is not True:
                                    for index, _clean, _key, _signature in pending_lines:
                                        results_by_index[index] = {
                                            "index": index,
                                            "status": "failed",
                                            "reason": "tts_unavailable",
                                        }
                                    return summarize(results_by_index, "tts_unavailable")
                                ready = True
                    except asyncio.TimeoutError:
                        for index, _clean, _key, _signature in pending_lines:
                            results_by_index[index] = {
                                "index": index,
                                "status": "failed",
                                "reason": "tts_ready_timeout",
                            }
                        return summarize(results_by_index, "tts_ready_timeout")
                    except RuntimeError:
                        for index, _clean, _key, _signature in pending_lines:
                            results_by_index[index] = {
                                "index": index,
                                "status": "failed",
                                "reason": "tts_unavailable",
                            }
                        return summarize(results_by_index, "tts_unavailable")

                    for position, (
                        index,
                        clean,
                        cache_key,
                        runtime_signature,
                    ) in enumerate(pending_lines):
                        if GAME_SPEECH_AUDIO_CACHE.get(cache_key) is not None:
                            results_by_index[index] = {"index": index, "status": "hit"}
                            continue
                        spoken = self._normalize_game_speech_preload_text(
                            clean, normalize_spaces=normalize_spaces
                        )
                        if not spoken:
                            results_by_index[index] = {
                                "index": index,
                                "status": "failed",
                                "reason": "empty_after_normalization",
                            }
                            continue
                        speech_id = f"game-preload-{hashlib.sha256(cache_key.encode()).hexdigest()[:16]}-{index}"
                        if not GAME_SPEECH_AUDIO_CACHE.begin_capture(
                            capture_owner, speech_id, cache_key, runtime_signature
                        ):
                            results_by_index[index] = {
                                "index": index,
                                "status": "bypass_capacity",
                            }
                            continue
                        request_queue.put((speech_id, spoken))
                        request_queue.put((None, None))
                        loaded = False
                        failure_reason = "tts_incomplete"
                        received_bytes = 0
                        item_deadline = loop.time() + item_timeout_seconds
                        try:
                            while True:
                                message = await next_response(item_deadline)
                                if (
                                    isinstance(message, tuple)
                                    and len(message) == 3
                                    and message[0] == "__audio__"
                                ):
                                    _, response_speech_id, audio = message
                                    if str(response_speech_id or "") == speech_id:
                                        if isinstance(audio, (bytes, bytearray, memoryview)):
                                            received_bytes += audio.nbytes if isinstance(audio, memoryview) else len(audio)
                                        GAME_SPEECH_AUDIO_CACHE.append_capture(
                                            capture_owner, speech_id, audio
                                        )
                                    continue
                                if isinstance(message, (bytes, bytearray, memoryview)):
                                    received_bytes += message.nbytes if isinstance(message, memoryview) else len(message)
                                    GAME_SPEECH_AUDIO_CACHE.append_capture(
                                        capture_owner, speech_id, message
                                    )
                                    continue
                                if (
                                    isinstance(message, tuple)
                                    and len(message) == 2
                                    and message[0] == TTS_AUDIO_DONE_SENTINEL
                                    and str(message[1] or "") == speech_id
                                ):
                                    loaded = GAME_SPEECH_AUDIO_CACHE.complete_capture(
                                        capture_owner,
                                        speech_id,
                                        # The signature this batch precomputed,
                                        # not a fresh read: one worker is
                                        # resolved for the whole batch with no
                                        # await between the precompute and the
                                        # resolve, so this audio provably came
                                        # from that runtime. Re-reading compares
                                        # against whatever the session renders
                                        # in *now* and throws away audio that
                                        # was already synthesized. (The
                                        # streaming speak path below is
                                        # different: its worker really can be
                                        # restarted mid-utterance, so it must
                                        # re-read.)
                                        runtime_signature,
                                    )
                                    failure_reason = "" if loaded else "tts_incomplete"
                                    if not loaded and received_bytes > GAME_SPEECH_AUDIO_CACHE.max_entry_bytes:
                                        failure_reason = "audio_too_large"
                                    break
                                if (
                                    isinstance(message, tuple)
                                    and len(message) == 2
                                    and message[0] in {"__error__", "__ready__"}
                                ):
                                    failure_reason = "tts_unavailable"
                                    break
                        except asyncio.TimeoutError:
                            failure_reason = "timeout"
                        except RuntimeError:
                            failure_reason = "tts_unavailable"
                        finally:
                            if not loaded:
                                GAME_SPEECH_AUDIO_CACHE.fail_capture(capture_owner, speech_id)
                        results_by_index[index] = (
                            {"index": index, "status": "loaded"}
                            if loaded
                            else {
                                "index": index,
                                "status": "failed",
                                "reason": failure_reason,
                            }
                        )
                        if not loaded and failure_reason in {
                            "timeout",
                            "tts_unavailable",
                        }:
                            # Legacy workers may emit raw, untagged bytes. Once an
                            # item ends without its matching completion, late raw
                            # bytes cannot be distinguished from the next item.
                            # Retire this isolated worker instead of reusing it.
                            for (
                                remaining_index,
                                _remaining_clean,
                                _remaining_key,
                                _remaining_signature,
                            ) in pending_lines[position + 1:]:
                                results_by_index[remaining_index] = {
                                    "index": remaining_index,
                                    "status": "failed",
                                    "reason": "tts_worker_reset_required",
                                }
                            break
                finally:
                    self._game_speech_preload_response_queues.discard(response_queue)
                    try:
                        if thread_started:
                            try:
                                request_queue.put((TTS_SHUTDOWN_SENTINEL, None))
                            except Exception:
                                pass
                            await asyncio.to_thread(thread.join, 2.0)
                    finally:
                        if not thread_started or not thread.is_alive():
                            self._game_speech_preload_active_workers.pop(thread, None)
                        GAME_SPEECH_AUDIO_CACHE.discard_owner(capture_owner)

                return summarize(results_by_index)
        except _GameSpeechPreloadCancelled:
            # Only our own supersede/teardown signal is absorbed here; a real
            # CancelledError propagates so the request task actually stops.
            return {"ok": False, "reason": "cancelled", "results": []}
        finally:
            self._game_speech_preload_pending_batches = max(
                0,
                int(getattr(self, "_game_speech_preload_pending_batches", 1)) - 1,
            )

    async def _clear_tts_pipeline(self, *, still_owned=None):
        return await TtsPipelineCoordinator.for_manager(self)._clear_tts_pipeline(
            still_owned=still_owned,
        )

    @staticmethod
    def _drain_tts_responses(response_queue, runtime=None) -> None:
        TtsPipelineCoordinator._drain_tts_responses(response_queue, runtime)

    def _interrupt_tts_now(self):
        return TtsPipelineCoordinator.for_manager(self)._interrupt_tts_now()

    async def _let_tts_interrupt_land(self, interrupt, still_owned=None) -> None:
        return await TtsPipelineCoordinator.for_manager(self)._let_tts_interrupt_land(
            interrupt, still_owned,
        )

    async def _finish_tts_clear(self, interrupt, *, still_owned=None) -> None:
        return await TtsPipelineCoordinator.for_manager(self)._finish_tts_clear(
            interrupt,
            still_owned=still_owned,
        )

    @property
    def is_tts_pipeline_ready(self) -> bool:
        return TtsPipelineCoordinator.for_manager(self).is_tts_pipeline_ready

    async def _stop_tts_response_handler(self, *, deadline=None) -> None:
        return await TtsPipelineCoordinator.for_manager(self)._stop_tts_response_handler(
            deadline=deadline,
        )

    def _start_tts_response_handler(self):
        return TtsPipelineCoordinator.for_manager(self)._start_tts_response_handler()

    async def ensure_tts_pipeline_alive(self, *, deadline=None) -> None:
        """Light TTS startup helper: spawn worker + handler task if not alive."""
        return await TtsPipelineCoordinator.for_manager(self).ensure_tts_pipeline_alive(
            deadline=deadline,
        )

    async def _apply_pending_tts_route_after_swap(self) -> None:
        """Apply pending TTS route and reconcile worker state after hot-swap."""
        if self.pending_use_tts is None:
            return
        self.use_tts = self.pending_use_tts
        if self.use_tts:
            await self.ensure_tts_pipeline_alive()

    def _has_custom_tts(self) -> bool:
        """Decide whether the current session uses custom TTS (a cloned voice or a custom TTS URL)."""
        core_config = self._config_manager.get_core_config()
        _, uses_provider_native_voice = resolve_native_voice_for_routing(
            self.core_api_type,
            self.voice_id,
            self._config_manager.voice_id_exists_in_any_storage,
            realtime_base_url=self._realtime_base_url(),
        )
        if uses_provider_native_voice:
            return False
        if _core_facade.has_configured_local_custom_tts(core_config):
            return True
        # Cloned voices always use the custom path.
        if bool(self.voice_id) and not self._is_free_preset_voice:
            return True
        return False

    def _effective_tts_route(self) -> tuple[str, bool]:
        """Return the voice identity and custom flag used for worker dispatch."""
        # Recovery keeps character storage unchanged but strips the failed preset
        # from the replacement worker's routing and credential context.
        # Fallback clears only replacement-worker routing context, without changing the voice saved in character card.
        if getattr(self, "_tts_fallback_uses_default_voice", False):
            return "", False
        return self.voice_id or "", self._has_custom_tts()

    def _tts_worker_supports_completion(
        self,
        tts_worker,
        provider_key: str | None,
        tts_config: dict | None,
    ) -> bool:
        return _core_facade.tts_worker_supports_completion(
            tts_worker,
            provider_key,
            tts_config,
        )

    def _start_tts_thread(self, *, preserve_provider_exclusions: bool = False):
        return TtsPipelineCoordinator.for_manager(self)._start_tts_thread(
            preserve_provider_exclusions=preserve_provider_exclusions,
        )

    def _activate_configured_tts_fallback(self, failure_stage: str) -> bool:
        return TtsPipelineCoordinator.for_manager(self)._activate_configured_tts_fallback(failure_stage)

    async def _activate_configured_tts_fallback_after_capacity(
        self, failure_stage: str, runtime: TtsRuntimeRecord | None,
        *, fallback_prepared: bool = False,
    ) -> bool:
        return await TtsPipelineCoordinator.for_manager(self)._activate_configured_tts_fallback_after_capacity(
            failure_stage, runtime,
            fallback_prepared=fallback_prepared,
        )

    def _reset_tts_retry_state(self):
        return TtsPipelineCoordinator.for_manager(self)._reset_tts_retry_state()

    async def _teardown_tts_runtime(self, handler_task_ref, thread_ref,
                                     req_queue_ref, resp_queue_ref):
        return await TtsPipelineCoordinator.for_manager(self)._teardown_tts_runtime(
            handler_task_ref, thread_ref, req_queue_ref, resp_queue_ref,
        )

    def _respawn_tts_worker(self, *, timed: bool = False):
        return TtsPipelineCoordinator.for_manager(self)._respawn_tts_worker(timed=timed)

    def _schedule_tts_capacity_recovery(self, *, fallback_stage=None, fallback_prepared=False):
        return TtsPipelineCoordinator.for_manager(self)._schedule_tts_capacity_recovery(
            fallback_stage=fallback_stage,
            fallback_prepared=fallback_prepared,
        )

    async def _flush_tts_pending_chunks(self):
        return await TtsPipelineCoordinator.for_manager(self)._flush_tts_pending_chunks()

    
    def _resolve_session_use_tts(
        self,
        input_mode: str,
        realtime_config: dict,
        core_config_snapshot: dict,
        *,
        log_prefix: str = "",
    ) -> bool:
        """Resolve whether this session should use the external TTS pipeline."""
        has_custom_tts_config = _core_facade.has_configured_local_custom_tts(
            core_config_snapshot
        )

        if input_mode == 'text':
            return True
        # Livestream upstream is the free Gemini route; server always handles native TTS. Client
        # character-card voice_id must never activate external TTS, whether free preset or otherwise,
        # or client sends complete sentences to tts_proxy, losing the first-audio latency advantage of server Gemini → core_proxy
        # → CV3's true bidirectional streaming path.
        #
        # PR #1369 ORed livestream-active into the original free-preset gate's third condition,
        # but retained its first two ANDs (_is_free_preset_voice / core_api_type='free'),
        # so livestream + non-free-preset voices (clones / empty voice_id / streamer-custom
        # voices unrecognized as presets) still fell back to external TTS. Add independent early return here.
        # _is_livestream_active already gates core_api_type='free' internally.
        if self._is_livestream_active():
            logger.info(f"{log_prefix}🎙️ livestream 模式：使用服务端原生语音，跳过外部 TTS")
            return False
        # Configured preset ownership must be resolved before core-native voice
        # routing; identical IDs still belong to the explicitly selected TTS API.
        # When configured and core-native voices share a name, explicit custom-TTS ownership takes priority over native routing.
        configured_provider = _core_facade.selected_configured_tts_preset_provider_key(
            core_config_snapshot,
            self._config_manager,
            self.voice_id,
        )
        if configured_provider:
            logger.info(
                "%s🔊 语音模式：音色归属已配置 TTS provider=%s，将使用外部 TTS",
                log_prefix,
                configured_provider,
            )
            return True
        hosted_provider = _core_facade.selected_realtime_output_tts_provider_key(
            core_config_snapshot, self._config_manager, self.voice_id,
        )
        if hosted_provider:
            # Ask the provider itself: some need no key (local OpenAI-compatible
            # endpoints), others fall back to a silent dummy worker without one.
            if _core_facade.realtime_output_tts_provider_ready(
                core_config_snapshot, self._config_manager, self.voice_id, hosted_provider,
            ):
                logger.info("%s🔊 语音模式：使用外部 TTS provider=%s", log_prefix, hosted_provider)
                return True
            logger.info("%s🔊 语音模式：TTS provider=%s 不可用（如缺少 API Key），使用原生语音", log_prefix, hosted_provider)
            return False
        base_url = realtime_config.get('base_url', '')
        _, uses_provider_native_voice = resolve_native_voice_for_routing(
            self.core_api_type,
            self.voice_id,
            self._config_manager.voice_id_exists_in_any_storage,
            realtime_base_url=base_url,
        )
        if uses_provider_native_voice:
            logger.info(f"{log_prefix}🔊 {self.core_api_type} 原生音色 '{self.voice_id}' 将直接传入 RealtimeClient")
            return False
        if (
            self._is_free_preset_voice
            and is_free_lanlan_tech_route(self.core_api_type, base_url)
        ):
            logger.info(f"{log_prefix}🆓 免费预设音色 '{self.voice_id}' 将直接传入 session config，不启动外部 TTS")
            return False
        if self.voice_id or has_custom_tts_config:
            if has_custom_tts_config and not self.voice_id:
                logger.info(f"{log_prefix}🔊 语音模式：检测到自定义TTS配置，将使用自定义TTS覆盖原生语音")
            return True
        return False

    def _get_voice_id(self) -> str:
        raw = get_reserved(
            self.character_basic_config[self.lanlan_name],
            'voice_id',
            default='',
            legacy_keys=('voice_id',),
        )
        # Lazy migration to unified voice sources: characters.json voice may be an old flat string or
        # structured {source,provider,ref} after user voice selection. read_legacy_voice_id reads both
        # as the legacy prefixed string consumed by dispatch/routing gates, stripping surrounding whitespace,
        # keeping downstream literal comparisons / is_free_preset_voice_id independent of storage shape.
        from utils.voice_config import read_legacy_voice_id
        return read_legacy_voice_id(raw)

    def settings_voice_over_default(self, voice_id: str, core_config: dict | None = None) -> str:
        """Return the settings page's voice when it outranks a character's ``voice_id``, else "".

        A voice picked for a character wins over the settings. A free voice the program put
        on the card by itself does not: a TTS service picked in the settings comes first.
        GPT-SoVITS would otherwise be asked for a voice it does not have and stay silent.
        The card is left as it is, so the free voice is back once no service is picked.

        Reads config files; async callers use ``asettings_voice_over_default``.
        """
        if not is_default_free_voice_id(voice_id):
            return ""
        if core_config is None:
            core_config = self._config_manager.get_core_config()
        return _core_facade.chosen_settings_tts_voice_id(core_config, self._config_manager)

    async def asettings_voice_over_default(self, voice_id: str, core_config: dict | None = None) -> str:
        """Async dual of ``settings_voice_over_default``: the files are read in a thread."""
        if not is_default_free_voice_id(voice_id):
            return ""
        return await asyncio.to_thread(self.settings_voice_over_default, voice_id, core_config)

    def _apply_voice_id_for_route(self, settings_voice_id: str) -> None:
        """Resolve the character card's voice_id into self.voice_id /
        self._is_free_preset_voice according to the current route.

        Shared by __init__ / start_session / _background_prepare_pending_session:
        reads _get_voice_id() → corrects the pairing between free presets and
        core_api_type. Centralized here to prevent rule drift.

        Historically this also suppressed voice delivery via "overseas lanlan.app
        hard-overrides to Leda"; now overseas free uniformly goes through
        www.lanlan.app with voice pass-through (full Gemini set + yui, claimed by
        the free_intl provider), no more suppression — stale StepFun/free preset
        voices won't hit the free_intl catalog under the overseas route and
        naturally fall through, no pre-clearing needed.

        ``settings_voice_id`` is the settings page's voice when it outranks the
        card's (settings_voice_over_default), else "". The caller asks for it,
        because that reads config files and most callers are on the event loop.

        An empty voice_id stays empty: under overseas free, the "empty → default
        voice" mapping is left to the server (www.lanlan.app); the client no
        longer injects a fallback voice.
        """
        raw_voice_id = self._get_voice_id()
        if settings_voice_id:
            logger.info("🔊 默认免费音色让位于设置里选的音色: '%s'", settings_voice_id)
            raw_voice_id = settings_voice_id
        self.voice_id = raw_voice_id
        self._is_free_preset_voice = is_free_preset_voice_id(raw_voice_id)
        # Free preset selected outside free mode → do not send it, avoiding leakage of preset ids to other providers.
        if self._is_free_preset_voice and self.core_api_type != 'free':
            self.voice_id = ''
            self._is_free_preset_voice = False

    def _is_livestream_active(self) -> bool:
        """Livestream is a sub-mode on top of core_api_type='free'; both must hold simultaneously."""
        return self.core_api_type == 'free' and _core_facade.is_livestream_active()

    def _resolve_realtime_voice(self, realtime_config: dict):
        """Decide the voice that OmniRealtimeClient passes to the server/provider.

        Priority:
        1. core_api_type has a registered native voice provider and voice_id hits
           its catalog (Gemini Puck / Chinese male, etc.) → normalized and consumed
           directly by the provider client.
        2. livestream sub-mode enabled with a configured voice_id → use the
           livestream voice_id (bypassing the free_voices preset gate; the derived
           base_url no longer contains lanlan.tech)
        3. otherwise keep the original logic: deliver only when the character's
           voice is a free preset and the session is the free service (core_api_type)
           on its mainland route (utils.free_route), to avoid leaking preset ids to
           other services. Overseas free (free + *.lanlan.app) yui / Gemini voices are
           remapped via free_intl by resolve_native_voice_for_routing and hit
           step 1 directly.
        """
        base_url = realtime_config.get('base_url', '')
        voice_name, uses_provider_native_voice = resolve_native_voice_for_routing(
            self.core_api_type,
            self.voice_id,
            self._config_manager.voice_id_exists_in_any_storage,
            realtime_base_url=base_url,
        )
        if uses_provider_native_voice:
            return voice_name
        if self._is_livestream_active():
            ls_voice = get_livestream_config().get('voice_id', '')
            if ls_voice:
                return ls_voice
        if (self._is_free_preset_voice
                and is_free_lanlan_tech_route(self.core_api_type, realtime_config.get('base_url'))):
            return self.voice_id
        return None

    def _resolve_realtime_free_voice(self, realtime_config: dict):
        """Backward-compatible wrapper for older callers/tests."""
        return self._resolve_realtime_voice(realtime_config)

    def _drop_free_voice_on_route_flip(self, old_core_url: str, new_core_url: str) -> bool:
        """Clear a free-catalog voice when the regional route flipped between snapshots.

        The domestic ``free`` and overseas ``free_intl`` catalogs are disjoint,
        so a voice resolved against the pre-flip region is guaranteed invalid on
        the post-flip route. Realtime already fails safe at delivery time
        (``_resolve_realtime_voice`` keys on the snapshot's base_url), but the
        text-mode TTS path synthesizes with ``self.voice_id`` directly — this
        applies the same fail-safe there: deliver nothing and let the server
        pick its default for the session. Custom voices are region-independent
        and left untouched.
        """
        if str(old_core_url or '') == str(new_core_url or ''):
            return False
        # Free catalog ownership has two parts: mainland presets use _is_free_preset_voice; overseas
        # free_intl (yui + full native Gemini catalog) uses registry against the **old route**,
        # because voice resolved under that catalog before switching. Literal enumeration misses non-yui
        # Gemini voices. Custom/cloned voices match neither side and remain unchanged.
        overseas_native = False
        if not self._is_free_preset_voice and self.voice_id:
            try:
                _, overseas_native = resolve_native_voice_for_routing(
                    self.core_api_type,
                    self.voice_id,
                    self._config_manager.voice_id_exists_in_any_storage,
                    realtime_base_url=str(old_core_url or ''),
                )
            except Exception:
                overseas_native = False
        if not (self._is_free_preset_voice or overseas_native):
            return False
        logger.info(
            "[GeoIP] 区域翻转后清空旧区域免费音色 '%s'，本场使用服务端默认", self.voice_id,
        )
        self.voice_id = ''
        self._is_free_preset_voice = False
        return True

    def _enqueue_voice_migration_notice(self, legacy_names: list) -> None:
        """Push the voice migration notice into the buffer pool, delegating to the module-level function for unified dedup."""
        enqueue_voice_migration_notice(legacy_names)

    def normalize_text(self, text): # Perform basic text preprocessing.
        text = text.strip()
        text = text.replace("\n", "")
        if contains_chinese(text):
            text = replace_blank(text)
            text = replace_corner_mark(text)
            text = text.replace(".", "。")
            text = text.replace(" - ", "，")
            text = remove_bracket(text)
            text = re.sub(r'[，、]+$', '。', text)
        else:
            text = remove_bracket(text)
        text = self.emoji_pattern2.sub('', text)
        text = self.emoji_pattern.sub('', text)
        if is_only_punctuation(text) and text not in ['<', '>']:
            return ""
        return text

    def _ensure_audio_frame_send_lock(self) -> asyncio.Lock:
        """Serialize the header/payload pairs that make up one audio frame.

        ``send_speech`` writes a JSON header and then its binary payload in two
        separate awaits, and the frontend pairs them FIFO. A mini-game line
        replayed from the audio cache is sent from the HTTP task while ordinary
        TTS is still streaming from the response handler (``interruptExisting``
        defaults to false), so without this the two can interleave as header A,
        header B, bytes A -- and the browser then plays A's bytes under B's
        speech id, gain and correlation. ``send_audio_done`` takes the same lock
        so a terminal signal cannot land between a header and its payload.

        Created lazily rather than in ``__init__``: this mixin is also exercised
        against partially-built manager doubles, and an attribute that only
        exists on the real constructor would make them diverge here.
        """
        lock = getattr(self, "_audio_frame_send_lock", None)
        if lock is None:
            lock = asyncio.Lock()
            self._audio_frame_send_lock = lock
        return lock

    async def _write_audio_frame(
        self, websocket, header: dict, tts_audio, *, publish_if: Callable[[], bool] | None = None,
    ) -> bool:
        """Write a whole header/payload pair, or decline it before the header."""
        async def write_frame():
            # Scheduling this task yields even after acquiring the frame lock.
            if publish_if is not None and not publish_if():
                return False
            try:
                async with asyncio.timeout(TTS_FRAME_WRITE_TIMEOUT_SECONDS):
                    await websocket.send_json(header)
                    await websocket.send_bytes(tts_audio)
                    return True
            except TimeoutError:
                # A partial frame must never be followed by another frame on
                # this socket. Close the captured transport, not a successor.
                try:
                    async with asyncio.timeout(TTS_SOCKET_CLOSE_TIMEOUT_SECONDS):
                        await websocket.close(code=1011)
                except Exception:
                    logger.warning("Failed to close stalled TTS audio transport", exc_info=True)
                raise WebSocketDisconnect(code=1011) from None

        writing = asyncio.create_task(write_frame())
        cancelled = False
        while not writing.done():
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                cancelled = True
        # Retirement cannot release the frame lock with a header already sent
        # and the corresponding payload still pending. The handler stays part
        # of the handoff barrier until this pair finishes, even under repeated
        # cancellation. The writer itself times out and closes a partial stream.
        if cancelled:
            if not writing.cancelled():
                writing.exception()
            raise asyncio.CancelledError
        return writing.result()

    def _audio_chunk_header(self, effective_speech_id: str) -> dict:
        header = WsEventType.AUDIO_CHUNK.frame(speech_id=effective_speech_id)
        runtime = tts_output_runtime.get()
        if runtime is not None and runtime.audio_done_timeout_ms is not None:
            header["audio_done_timeout_ms"] = runtime.audio_done_timeout_ms
        correlation_id = self._game_speech_correlation_for(effective_speech_id)
        if correlation_id:
            header["sdk_speech_correlation_id"] = correlation_id
        playback_gain = self.speech_playback_gain(effective_speech_id)
        if playback_gain != 1.0:
            header["playback_gain"] = playback_gain
        return header

    async def send_cached_speech_batch(
        self, audio_chunks, speech_id: str, *, publish_if: Callable[[], bool] | None = None,
    ):
        """Replay a cached utterance as ONE unit, terminal signal included.

        A per-frame lock keeps each header with its own payload but releases
        between frames, so a cached replay overlapping ordinary/project TTS
        (``interruptExisting`` defaults to false) still arrives as A1, B1, A2,
        B2. The frontend schedules decoded chunks in arrival order, so the two
        utterances are heard interwoven and the streaming decoder keeps
        switching speech ids. Cached replay is the one path that has every
        chunk in hand up front, so it can hold the lock across the whole batch
        -- streaming TTS cannot, and is unchanged.

        Returns ``(audio_sent, done_sent)``.
        """
        chunks = list(audio_chunks or ())
        try:
            websocket = self.websocket
            if not (
                websocket
                and hasattr(websocket, 'client_state')
                and websocket.client_state == websocket.client_state.CONNECTED
            ):
                ws_state = getattr(websocket, 'client_state', None) if websocket else None
                logger.warning(
                    f"⚠️ send_cached_speech_batch skipped: ws={websocket is not None}, state={ws_state}"
                )
                return False, False
            audio_sent = bool(chunks)
            async with self._ensure_audio_frame_send_lock():
                for index, tts_audio in enumerate(chunks):
                    if websocket is not self.websocket:
                        logger.warning(
                            f"⚠️ send_cached_speech_batch aborted: websocket replaced mid-batch, speech_id={speech_id}"
                        )
                        return False, False
                    header = self._audio_chunk_header(speech_id)
                    if not await self._write_audio_frame(websocket, header, tts_audio, publish_if=publish_if):
                        if not index:
                            return False, False
                        # Close the partial stream on its original socket and
                        # speech ID without acknowledging a complete utterance.
                        audio_sent = False
                        break
                    self._speech_output_total += 1
                    self._last_speech_output_time = time.time()
                    self._last_speech_output_bytes = len(tts_audio)
                done_message = WsEventType.AUDIO_DONE.frame(speech_id=speech_id)
                correlation_id = self._game_speech_correlation_for(speech_id)
                if correlation_id:
                    done_message["sdk_speech_correlation_id"] = correlation_id
                if websocket is not self.websocket:
                    logger.warning(
                        f"⚠️ send_cached_speech_batch terminal signal skipped: websocket replaced, speech_id={speech_id}"
                    )
                    return audio_sent, False
                await websocket.send_json(done_message)
            return audio_sent, True
        except WebSocketDisconnect:
            logger.warning("⚠️ send_cached_speech_batch: WebSocket disconnected")
            return False, False
        except Exception as exc:
            logger.warning(f"⚠️ send_cached_speech_batch 发送失败: speech_id={speech_id}, err={exc}")
            return False, False
        finally:
            # Same bookkeeping ``send_audio_done`` performs: the stream
            # lifecycle is over even when the client disconnected mid-batch.
            self.release_speech_playback_gain(speech_id)
            self._clear_game_speech_correlation(speech_id)
            note_done = getattr(self, "_note_tts_audio_generation_done", None)
            if callable(note_done):
                note_done(speech_id)

    async def send_speech(self, tts_audio, speech_id: Optional[str] = None):
        """Send speech data to the frontend, sending the speech_id header first for precise interruption control"""
        try:
            # Pinned once. The lock keeps other SENDERS out, but ``self.websocket``
            # is reassigned by reconnect/teardown, which are not senders and do not
            # take it -- so re-reading the attribute per await could put the header
            # on the retired socket and its payload on the replacement.
            if not self._tts_output_is_current():
                return False
            websocket = self.websocket
            if websocket and hasattr(websocket, 'client_state') and websocket.client_state == websocket.client_state.CONNECTED:
                effective_speech_id = speech_id if speech_id is not None else self.current_speech_id
                owner = getattr(self, "session", None)
                receipt = getattr(owner, "pending_tts_receipt", None) if speech_id else None
                header = self._audio_chunk_header(effective_speech_id)
                async with self._ensure_audio_frame_send_lock():
                    if not self._tts_output_is_current():
                        return False
                    if websocket is not self.websocket:
                        # Reconnect/teardown landed while this call was queued for
                        # the frame lock. The pin above keeps the frame whole; it
                        # cannot make a retired socket the right destination.
                        # Writing it there delivers to nobody and hides the loss
                        # from the caller, so report it instead.
                        logger.warning(
                            f"⚠️ send_speech skipped: websocket replaced while waiting for the frame lock, speech_id={effective_speech_id}"
                        )
                        return False
                    await self._write_audio_frame(websocket, header, tts_audio)
                if not self._tts_output_is_current():
                    return False
                logger.debug(f"🔊 send_speech OK: {len(tts_audio)} bytes, speech_id={effective_speech_id}")
                self._speech_output_total += 1
                self._last_speech_output_time = time.time()
                self._last_speech_output_bytes = len(tts_audio)
                # Only a scoped TTS frame can acknowledge a pending announcement.
                if (isinstance(receipt, tuple) and receipt[0] == speech_id
                        and tts_audio and owner is getattr(self, "session", None)):
                    owner.confirm_tts_audio(receipt)
                return True
            else:
                ws_state = getattr(websocket, 'client_state', None) if websocket else None
                logger.warning(f"⚠️ send_speech skipped: ws={websocket is not None}, state={ws_state}")
                return False
        except WebSocketDisconnect:
            logger.warning("⚠️ send_speech: WebSocket disconnected")
            return False
        except Exception as e:
            logger.error(f"💥 WS Send Response Error: {e}")
            return False

    async def send_audio_done(self, speech_id: Optional[str]):
        """Tell the frontend that this speech_id's audio stream is closed.

        Callers MUST await this only after the last ``audio_chunk`` of the same
        speech_id has already been awaited out. The frontend finalizes the turn
        on this signal, so an emission that overtakes trailing audio truncates
        the utterance -- which is the very defect this signal exists to fix.
        Never scheduled fire-and-forget for that reason.

        Best-effort by design: a dropped signal only costs the frontend its
        fast path (it still has its own give-up timer plus a watchdog), so any
        failure is swallowed instead of propagating to the caller. It is not
        mirrored to ``sync_message_queue``.
        """
        if not speech_id or not self._tts_output_is_current():
            # Ownerless signals would finalize the wrong frontend turn; prefer not sending.
            return False
        try:
            # Pinned for the same reason as send_speech: the terminal signal has
            # to land on the socket its audio went to, not on a replacement that
            # attached while this call was waiting for the frame lock.
            websocket = self.websocket
            if websocket and hasattr(websocket, 'client_state') and websocket.client_state == websocket.client_state.CONNECTED:
                message = WsEventType.AUDIO_DONE.frame(speech_id=speech_id)
                correlation_id = self._game_speech_correlation_for(speech_id)
                if correlation_id:
                    message["sdk_speech_correlation_id"] = correlation_id
                async with self._ensure_audio_frame_send_lock():
                    if not self._tts_output_is_current():
                        return False
                    if websocket is not self.websocket:
                        logger.warning(
                            f"⚠️ send_audio_done skipped: websocket replaced while waiting for the frame lock, speech_id={speech_id}"
                        )
                        return False
                    await websocket.send_json(message)
                logger.debug(f"🔚 send_audio_done OK: speech_id={speech_id}")
                return True
            else:
                ws_state = getattr(websocket, 'client_state', None) if websocket else None
                logger.warning(f"⚠️ send_audio_done skipped: ws={websocket is not None}, state={ws_state}")
                return False
        except WebSocketDisconnect:
            logger.warning("⚠️ send_audio_done: WebSocket disconnected")
            return False
        except Exception as e:
            logger.warning(f"⚠️ send_audio_done 发送失败: speech_id={speech_id}, err={e}")
            return False
        finally:
            # The stream lifecycle is over even when the client disconnected.
            if self._tts_output_is_current():
                self.release_speech_playback_gain(speech_id)
                self._clear_game_speech_correlation(speech_id)
                note_done = getattr(self, "_note_tts_audio_generation_done", None)
                if callable(note_done):
                    note_done(speech_id)

    async def tts_response_handler(self):
        return await TtsPipelineCoordinator.for_manager(self).tts_response_handler()
