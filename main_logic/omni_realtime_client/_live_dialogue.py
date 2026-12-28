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
"""Continuous speech: captions, audio output and a conversation exchange have different boundaries."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import time
from uuid import uuid4

from ._live_timeline import SpeechTimeline
from ._shared import TranscriptRotation


@dataclass(frozen=True, slots=True)
class LiveDelegation:
    """A provider notification is not a function name, tool arguments or consent."""

    request_id: str
    offset_ms: int
    transcript: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class LiveResult:
    content: str = field(repr=False)
    announce: bool = False
    valid: Callable[[], bool] | None = field(default=None, repr=False, compare=False)
    # Called when the lookup ends and this result never reached the socket.
    unsent: Callable[[], None] | None = field(default=None, repr=False, compare=False)


@dataclass(slots=True)
class _Transcript:
    parts: list[tuple[int, int, str]] = field(default_factory=list, repr=False)

    def add(self, start: int, end: int, text: str) -> None:
        self.parts.append((start, end, text))

    def text(self) -> str:
        return "".join(
            part[2] for part in sorted(self.parts, key=lambda part: part[0])
        ).strip()


class LiveDialogue:
    """One per connection. No synthetic response IDs or per-packet model calls.

    The provider never announces the end of a response. Infer a soft boundary
    from a quiet gap on both streams. This does not prove the user heard audio.
    """

    QUIET_S = 0.8
    MAX_AUDIO_EXTENSION_S = 2.0

    def __init__(
        self, client, current, *, output_caption, on_admitted=None, on_reply_end=None, clock=time.monotonic,
        blank_ends_input=False,
    ):
        self.client = client
        # Whether a blank caption may close an utterance. A GPT-Live request
        # waiting for its words must keep waiting for the real caption.
        self.blank_ends_input = blank_ends_input
        self.output_caption = output_caption
        self.on_admitted = on_admitted
        self.on_reply_end = on_reply_end
        self.output_floor = 0
        self.current = current
        self.clock = clock
        self.timeline = SpeechTimeline(self.QUIET_S)
        self.user = _Transcript()
        self.assistant = _Transcript()
        self.recent = _Transcript()
        self.input_ready = asyncio.Event()
        self.admitting_input = False
        self._input_rotation = None
        self.input_epoch = 0
        self.input_sequence = None
        self.committed_sequence = 0
        self.input_voiced_ms = self.committed_voiced_ms = 0
        self.committed_end_ms = 0
        self._input_change = None
        self.observation = None
        self.external_input = None
        self.external_offset = None
        self.advice = None
        self.input_deadline = None
        self.input_limit = 0.0
        self.media_limit = 0.0
        self.delegation_offset = None
        self.deadline = None
        self.play_until = 0.0
        self.has_audio = False
        self.has_text = False
        self.speaking = False
        self.muted = False
        self.revision = 0
        # The newest revision that carried words, not just a blank caption.
        self.worded_revision = 0

    def _touch(self):
        self.deadline = max(self.clock(), self.play_until) + self.QUIET_S

    def transcript(self, event, *, user):
        text = event.get("delta")
        start, end = event.get("start_ms"), event.get("end_ms")
        if (
            not isinstance(text, str)
            or not text
            or type(start) is not int
            or type(end) is not int
            or not 0 <= start <= end
        ):
            return
        if user:
            self._input_rotation = None
            if self.external_input is not None:
                self.input_epoch += 1
                self.external_input = None
                self.external_offset = None
            # Every correction invalidates the earlier task's projection, even
            # if both fragments still belong to the same conversation bubble.
            self.revision += 1
            if text.strip():
                self.worded_revision = self.revision
            self.client._live_result_grace = None
            # Keep the sequence from the last fragment, not the most recent
            # PCM by the time the quiet timer or the callback finally runs.
            self.input_sequence = getattr(
                self.client, "_voice_handoff_input_sequence", 0
            )
            self.input_voiced_ms = self.timeline.voiced_ms
            self.input_ready.clear()
            self.notify_input_change()
            self.advice = None
            self.timeline.caption_sample = self.timeline.output_samples
            self.input_deadline = self.clock() + self.QUIET_S
            self.input_limit = self.input_deadline + self.MAX_AUDIO_EXTENSION_S
            self.media_limit = self.input_limit
            if not self.user.parts:
                self.muted = False
                self.client.note_user_turn_started()
            self.client._user_recent_activity_time = time.time()
        if self.muted:
            return
        (self.user if user else self.assistant).add(start, end, text)
        if user and self._matches_finished_speech():
            self.input_deadline = self.clock()
        self._touch()

    def note_delegation(self, offset):
        # The signal may precede the transcript. It is only a timing hint,
        # never a user turn, a tool request or a grant.
        self.delegation_offset = offset
        if self._matches_finished_speech():
            self.input_deadline = self.clock()

    def _matches_finished_speech(self):
        parts = self.user.parts
        offset = self.delegation_offset
        if offset is None or not parts:
            return False
        start = min(t for t, _, _ in parts)
        last, end, _ = max(parts, key=lambda part: part[1])
        if not last <= offset <= end:
            return False
        span = self.timeline.at(start, end)
        if span is None or span is not self.timeline.spans[-1]:
            return False
        sent_ms = getattr(self.client, "_voice_handoff_audio_samples", 0) // 24
        return (
            sent_ms - span.end >= self.timeline.quiet_ms
            and end - start >= span.end - span.start
            and time.time() - self.client._last_local_loud_time >= self.QUIET_S
        )

    async def commit_input(self):
        """Use the same user-admission callback as other native providers."""
        client = self.client
        revision = self.revision
        user, self.user = self.user, _Transcript()
        self.delegation_offset = None
        self.input_deadline = None
        sequence = self.input_sequence
        voiced_ms = self.input_voiced_ms
        text = user.text()
        if not text:
            if user.parts and self.blank_ends_input:
                self.recent = _Transcript()
                self.input_ready.set()
            return
        # A transcript may arrive before the final loud packet. Bind only
        # already-sent audio within this utterance's quiet window, and take
        # the snapshot before the host callback can admit newer speech.
        start_ms = min(start for start, _, _ in user.parts)
        end_ms = caption_end_ms = max(end for _, end, _ in user.parts)
        span = self.timeline.at(start_ms, end_ms)
        if span is not None and span is not self.timeline.spans[-1]:
            # Delayed older captions cannot close a newer microphone burst.
            if sequence > span.sequence:
                sequence, voiced_ms = span.sequence, span.voiced_ms
        sample = getattr(client, "_voice_handoff_loud_end_sample", None)
        if (
            sample is not None
            and getattr(client, "_voice_handoff_audio_generation", None)
            == client._connection_generation
        ):
            audio_end_ms = sample * 1000 // client._uplink_sample_rate
            sent = client._voice_handoff_sent_input_sequence
            if (
                sent > sequence
                and (span is None or span is self.timeline.spans[-1])
                and start_ms <= audio_end_ms
                and audio_end_ms <= end_ms + self.QUIET_S * 1000
            ):
                sequence, voiced_ms = sent, self.timeline.voiced_ms
                end_ms = max(end_ms, audio_end_ms)
        readers = []
        self.admitting_input = True
        client._scoped_transcript_task = asyncio.current_task()
        rotation = TranscriptRotation(client)
        try:
            with rotation.bind(admitting=True):
                accepted = await client._deliver_input_transcript(
                    text, on_role_advice=readers.append,
                    claim_route=lambda captured: self.timeline.claim_route(
                        span, captured, start_ms=start_ms, end_ms=caption_end_ms,
                    ),
                )
        finally:
            client._scoped_transcript_task = None
            self.admitting_input = False
        if not self.current() or revision != self.revision:
            return
        client._note_voice_handoff_input_boundary(expected_sequence=sequence)
        self.input_sequence = self.committed_sequence = sequence
        self.committed_voiced_ms = voiced_ms
        self.committed_end_ms = end_ms
        self.notify_input_change()
        # A barge-in may be admitted before the old audio has settled.
        # New input, cancellation or the next reply consumes this pairing.
        self._input_rotation = rotation if accepted else None
        self.recent = user if accepted else _Transcript()
        self.advice = readers[-1] if accepted and readers else None
        self.input_ready.set()
        if accepted and self.on_admitted is not None:
            self.on_admitted(text)

    async def flush_captions(self):
        # Keep the user's words before the reply in history. After input
        # admission, stream deltas without waiting for the whole audio tail.
        if self.user.parts or not self.assistant.parts or not self.current():
            return
        callback = self.client.on_output_transcript or self.client.on_text_delta
        ordered = sorted(self.assistant.parts, key=lambda row: row[0])
        text = "".join(part for _, _, part in ordered)
        self.assistant = _Transcript()
        if text and await self._open_reply() and callback:
            first = not self.has_text
            self.has_text = True
            self.client._ai_recent_activity_time = time.time()
            if text.strip():
                self.output_caption(ordered[0][0], self.client._current_turn_host_id)
            await self.client._observed_text_callback(callback, text, first)

    async def _open_reply(self):
        if not self.speaking:
            client = self.client
            self.speaking = True
            client._is_responding = True
            client._interrupted = False
            client._turn_epoch += 1
            client._current_turn_epoch = client._turn_epoch
            epoch = self.input_epoch
            rotation, self._input_rotation = self._input_rotation, None
            admitted = True
            if client.on_new_message:
                with (rotation or TranscriptRotation(client)).bind():
                    admitted = await client.on_new_message() is not False
            if not self.current() or self.input_epoch != epoch:
                return False
            if not admitted:
                self.muted = True
                self.speaking = False
                client._clear_turn_response_state()
                return False
            client._current_turn_host_id = client._read_host_turn_id()
            client._close_realtime_conversation_observation("unknown")
            # The host publishes reply.started only for a visible text chunk.
            # A Live fragment has no trustworthy response origin.
            self.observation = client._realtime_conversation_observation = {
                "reply_id": uuid4().hex,
                "origin": None,
                "started": False,
                "closed": False,
                "lifecycle": "realtime",
            }
        return self.current() and not self.muted

    def close_observation(self, status):
        observation, self.observation = self.observation, None
        if (
            observation is not None
            and self.client._realtime_conversation_observation is observation
        ):
            self.client._close_realtime_conversation_observation(status)

    async def audio(self, pcm: bytes) -> bool:
        self.observe_audio(pcm)
        return await self.play_audio(pcm)

    def observe_audio(self, pcm: bytes) -> None:
        """Advance the receive clock before any playback filtering or buffering."""
        if pcm and not len(pcm) % 2:
            self.timeline.output_samples += len(pcm) // 2
            if self.input_deadline is not None:
                # A moving media clock is not a network stall. Allow up to
                # one delegation window in total; a frozen stream cannot
                # extend the wait by repeatedly waking the local timer.
                self.media_limit = min(
                    self.input_limit + self.MAX_AUDIO_EXTENSION_S,
                    max(self.media_limit, self.clock() + self.MAX_AUDIO_EXTENSION_S),
                )

    async def play_audio(self, pcm: bytes) -> bool:
        if self.muted or not pcm or len(pcm) % 2 or not self.current():
            return False
        if not any(pcm):
            return False
        if not await self._open_reply():
            return False
        self.has_audio = True
        self.play_until = max(self.clock(), self.play_until) + len(pcm) / 48000
        self._touch()
        self.client._ai_recent_activity_time = time.time()
        if self.client.on_audio_delta:
            sent = await self.client.on_audio_delta(pcm)
            return self.client._native_audio and sent is True
        return False

    def _new_pcm_pending(self):
        observed = getattr(self.client, "_voice_handoff_input_sequence", 0)
        sent = getattr(self.client, "_voice_handoff_sent_input_sequence", 0)
        return observed > max(self.committed_sequence, sent)

    def committed_input_current(self):
        """New microphone speech supersedes a delayed caption even before the next transcript."""
        observed = getattr(self.client, "_voice_handoff_input_sequence", 0)
        if self.external_input is not None or observed == self.committed_sequence:
            return True
        # Respect the existing pre-send barrier while the next PCM write is
        # blocked. Once sent, judge the burst, not a raw per-frame counter.
        if self._new_pcm_pending():
            return False
        return not self.timeline.newer_speech(
            self.committed_sequence, self.committed_voiced_ms, self.client._speech_sustain_threshold
        )

    def notify_input_change(self):
        # A wake-up is not an admission. Create an event only while waiting.
        if self._input_change is not None:
            self._input_change.set()
            self._input_change = None

    async def _wait_for_input_change(self):
        if self._input_change is None:
            self._input_change = asyncio.Event()
        await self._input_change.wait()

    async def wait_for_pending_pcm(self, revision):
        # The caller owns the original lookup deadline. Never wait on a
        # later transcript, or infer a new turn from an unfinished write.
        while self.current() and self.revision == revision and self._new_pcm_pending():
            await self._wait_for_input_change()

    def _delegation_ready(self, offset):
        if not self.input_ready.is_set():
            return False
        if self.committed_input_current():
            return True
        # A newer PCM write can still settle as noise. Only discard an old
        # request once the speech evidence is stable.
        return offset <= self.committed_end_ms and not self._new_pcm_pending()

    async def wait_for_delegation_input(self, offset, epoch):
        """Recheck the matching turn on every signal without restarting the clock."""
        deadline = asyncio.get_running_loop().time() + 5
        for extension in (0, 2 * self.MAX_AUDIO_EXTENSION_S):
            deadline += extension
            try:
                async with asyncio.timeout_at(deadline):
                    while self.current() and epoch == self.input_epoch:
                        if self._delegation_ready(offset):
                            # Allow deferred role observers to publish, then
                            # recheck in case a split caption replaced the input.
                            await asyncio.sleep(0)
                            if epoch == self.input_epoch and self._delegation_ready(offset):
                                return deadline
                            continue
                        await self._wait_for_input_change()
                    return None
            except TimeoutError:
                # Only a matching partial utterance may use the media extension.
                if not self.user.parts or any(start > offset for start, _, _ in self.user.parts):
                    return None
        return None

    def delegation_text(self, offset):
        """Match the request to the accepted audio or typed-input interval."""
        if self.external_input is not None:
            admitted, text = self.external_input
            if (
                self.external_offset is None
                or not 0 <= offset - self.external_offset <= 15000
            ):
                return ""
            return text if self.clock() - admitted <= 15 else ""
        parts = self.recent.parts
        if not parts or self.committed_end_ms < offset - 1000:
            return ""
        if any(start > offset for start, _, _ in parts):
            return ""
        return self.recent.text()

    def _end_reply(self, *, interrupted: bool):
        # Notify the transport before a host callback can yield to a pending
        # write. A quiet gap alone does not cancel a lookup still in progress.
        self.speaking = False
        if self.on_reply_end is not None:
            self.on_reply_end(interrupted=interrupted)

    def discard_output(self):
        """A server interruption ends output only. Keep the incoming utterance."""
        self._end_reply(interrupted=True)
        self.close_observation("cancelled")
        self.assistant = _Transcript()
        self.play_until = 0.0
        self.has_audio = self.has_text = False
        self.deadline = self.input_deadline
        self.client._clear_turn_response_state()

    def interrupt(self):
        self._input_rotation = None
        self.discard_output()
        self.input_sequence = None
        self.input_epoch += 1
        self.notify_input_change()
        self.external_input = None
        self.external_offset = None
        self.client._live_result_grace = None
        self.muted = True
        self.revision += 1
        self.worded_revision = self.revision
        self.user = _Transcript()
        self.recent = _Transcript()
        self.input_ready.clear()
        self.input_deadline = self.advice = None
        self.delegation_offset = None
        self.deadline = None

    def input_due(self) -> bool:
        """Apply the shared quiet and media-clock limits before admitting input."""
        if (
            self.input_deadline is not None
            and self.clock() >= self.input_deadline
            and self.current()
        ):
            # Transcripts may arrive in bursts during continuous speech.
            # Reuse the existing PCM activity signal. Bound the extension so
            # background noise cannot hold the transcript open indefinitely.
            now = self.clock()
            age = time.time() - self.client._last_local_loud_time
            if 0 <= age < self.QUIET_S and now < self.input_limit:
                self.input_deadline = min(self.input_limit, now + self.QUIET_S - age)
                self.deadline = max(self.deadline or 0.0, self.input_deadline)
                return False
            # Local PCM may already be several seconds ahead of the provider.
            # Bound the wait even when no more captions or audio arrive.
            if (
                now < self.media_limit and not self._matches_finished_speech()
                and self.timeline.waiting_for_media(self.user.parts)
            ):
                self.input_deadline = min(self.media_limit, now + self.QUIET_S)
                self.deadline = max(self.deadline or 0.0, self.input_deadline)
                return False
            return True
        return False

    async def settle(self, *, playback_pending=False):
        if self.input_due():
            await self.commit_input()
        await self.settle_output(playback_pending=playback_pending)

    async def settle_output(self, *, playback_pending=False):
        await self.flush_captions()
        if playback_pending or self.deadline is None or self.clock() < self.deadline or not self.current():
            return
        client = self.client
        revision = self.revision
        self.deadline = None
        if not self.current() or revision != self.revision or not self.speaking:
            return
        self._end_reply(interrupted=False)
        if self.has_audio and not self.muted and client.on_audio_done:
            await client.on_audio_done()
        self.has_audio = self.has_text = False
        if not self.current() or revision != self.revision:
            return
        self.close_observation("completed")
        if self.input_sequence is not None and not self.muted:
            client._voice_handoff_response_input_sequence = self.input_sequence
        self.input_sequence = None
        client._clear_turn_response_state()
        if not self.muted and client.on_response_done:
            await client.on_response_done()
