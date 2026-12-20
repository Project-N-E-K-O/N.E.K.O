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
"""Ordered context updates and observable output on a single Live connection."""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from uuid import uuid4

from websockets.exceptions import ConnectionClosed

from utils.tokenize import count_tokens

MAX_UPDATE_TOKENS = 500
_SPEECH_TIMEOUT = 12.0
_CONTEXT_TIMEOUT = 5.0


def _content(piece, typed, announce, index=1, total=1):
    final = index == total
    if typed:
        label = f" (part {index}/{total})" if total > 1 else ""
        suffix = " Reply aloud now." if final else ""
        return (
            False,
            f"The caller typed{label} {json.dumps(piece, ensure_ascii=False)}.{suffix}",
        )
    if announce and total > 1:
        label = "Convey the whole update now" if final else "Background for one update"
        return final, f"{label} ({index}/{total}): {piece}"
    return announce, piece


def _updates(text, *, typed, announce):
    """Count the actual wire content, including JSON escapes and part labels."""
    single = _content(text, typed, announce)
    if count_tokens(single[1]) <= MAX_UPDATE_TOKENS:
        yield single
        return

    # Bound the search to the current chunk, not the entire remaining tail.
    # Count escaped literals as a unit so we never split a JSON escape or
    # Unicode character. Reserve label space only for multipart speech/input.
    reserve = 56 + 2 * len(str(len(text))) if (typed or announce) else 0
    limit = MAX_UPDATE_TOKENS - reserve

    def fits(piece):
        value = json.dumps(piece, ensure_ascii=False) if typed else piece
        return count_tokens(value) <= limit

    groups = []
    start = 0
    while start < len(text):
        low, high = start, min(start + limit, len(text))
        while fits(text[start:high]):
            low = high
            if high == len(text):
                break
            high = min(start + 2 * (high - start), len(text))
        while high - low > 1:
            mid = (low + high) // 2
            if fits(text[start:mid]):
                low = mid
            else:
                high = mid
        if low == start:
            raise ValueError("Cannot fit a Live update character")
        groups.append(text[start:low])
        start = low
    for i, piece in enumerate(groups, 1):
        update = _content(piece, typed, announce, i, len(groups))
        if count_tokens(update[1]) > MAX_UPDATE_TOKENS:
            raise ValueError("Live update exceeds the token limit")
        yield update


class LiveUpdates:
    """Provider receipt, output delivery and playback are distinct events."""

    def __init__(self, live):
        self.live = live
        # Shared with PCM only while submitting the ordered update batch.
        self.lock = live.client._ensure_turn_admission_lock()
        self.commands = OrderedDict()
        # The listener is only installed after a hot-swap candidate is primed.
        # Serialize that handover with the temporary control-frame reader.
        self.prime_lock = asyncio.Lock()
        self._context_ids: dict[str, str] = {}
        self._disconnected = False
        self._context_done = None
        self.typed_id = None
        self.notice = None
        self.notice_id = None
        self.notice_start = None
        self.notice_guard = None
        self.tts_sid = None
        self._expired_tts_sid = None
        self._audio_turn = self._caption_turn = None

    async def prime(self, text, *, announce=False, passive_guard=None):
        """Wait for matching receipts, including the last segment of an announcement.

        Production announcements use an active receiver. Before handoff the
        temporary reader accepts control frames only: output arriving before
        its receipt fails the prime. Hot swaps therefore only prime silently.
        """
        live = self.live
        if live.receiver is asyncio.current_task():
            # A receive callback cannot wait on its own event loop.
            return False
        async with asyncio.timeout(_CONTEXT_TIMEOUT), self.prime_lock:
            self._context_done = asyncio.get_running_loop().create_future()
            try:
                submitted = await self.submit(
                    text, confirm=True, announce=announce, guard=passive_guard
                )
                if submitted and live.receiver is None:
                    await live.read_prime_receipts(self._context_done)
                accepted = submitted and await self._context_done
                if self._disconnected or not live.current():
                    raise ConnectionError("Live disconnected during context delivery")
                return accepted
            except ConnectionClosed as exc:
                # The physical socket died before the receiver could signal
                # disconnection. This is different from one rejected command.
                raise ConnectionError(
                    "Live socket closed during context delivery"
                ) from exc
            finally:
                self._context_ids.clear()
                self._context_done = None

    def disconnected(self):
        self._disconnected = True
        self.finish()
        if self._context_done is not None and not self._context_done.done():
            self._context_done.set_result(False)

    def output_caption(self, start, speech_id):
        if self.notice_start is None or start < self.notice_start:
            return
        if not self.live.client._native_audio:
            if speech_id and speech_id != self._expired_tts_sid:
                self.tts_sid = speech_id
            return
        self._caption_turn = self.live.client._turn_epoch
        if self._audio_turn == self._caption_turn:
            self.finish(True)

    def native_audio_sent(self, start):
        if self.notice_start is None:
            return
        if type(start) is int and start >= self.notice_start:
            self.finish(True)
        elif start is None:
            # Primary WebSocket audio lacks timestamps. Require a nonempty
            # post-receipt caption from this reply, in either arrival order.
            self._audio_turn = self.live.client._turn_epoch
            if self._audio_turn == self._caption_turn:
                self.finish(True)

    def confirm_tts_audio(self, speech_id, notice):
        if (
            notice is self.notice
            and speech_id
            and speech_id == self.tts_sid
            and self.live.current()
        ):
            self.finish(True)

    def finish(self, delivered=False):
        if self.notice is not None and not self.notice.done():
            self.notice.set_result(delivered)

    async def submit(
        self,
        text,
        *,
        announce=False,
        typed=False,
        delegation_id=None,
        guard=None,
        notice=False,
        confirm=False,
        fact_write=None,
    ):
        live = self.live
        if not isinstance(text, str) or not text.strip() or not live.current():
            return False
        dialogue = live.dialogue
        revision = dialogue.revision
        # Tokenization (including a cold vocabulary load) must not hold up
        # microphone writes. A short wire string is provably within budget
        # even without an encoder. Recheck the turn after any worker wait.
        single = _content(text, typed, announce)
        if len(single[1].encode("utf-8")) <= MAX_UPDATE_TOKENS:
            updates = [single]
        else:
            updates = await asyncio.to_thread(
                lambda: list(_updates(text, typed=typed, announce=announce))
            )
        # A callback on an already usable socket cannot roll back half a
        # fact. Only a private swap candidate may stage multipart context.
        if confirm and guard is not None and (announce or len(updates) != 1):
            return False
        async with self.lock:
            if not live.current() or revision != dialogue.revision:
                return False
            if typed:
                self.finish()
                dialogue.interrupt()
                live.client.note_user_turn_started()
                revision = dialogue.revision
            parts = [(uuid4().hex, spoken, content) for spoken, content in updates]
            if confirm:
                # An early acknowledgement must not settle the unsent tail.
                self._context_ids.update(
                    (
                        key,
                        "session.commentary.appended"
                        if spoken
                        else "session.thinking.appended",
                    )
                    for key, spoken, _ in parts
                )
            for index, (event_id, spoken, content) in enumerate(parts):
                if (
                    not live.current()
                    or dialogue.revision != revision
                    or (notice and self.notice.done())
                    or (confirm and self._context_done.done())
                    or (guard is not None and not guard())
                ):
                    return False
                if fact_write is not None:
                    fact_write.started = True
                # Keep even a cancelled write identifiable for a late rejection.
                self.commands[event_id] = (
                    dialogue.input_epoch if typed else None,
                    self.notice if notice else None,
                    fact_write,
                )
                if len(self.commands) > 128:
                    self.commands.popitem(last=False)
                if index == len(parts) - 1:
                    if typed:
                        self.typed_id = event_id
                        dialogue.external_input = (dialogue.clock(), text)
                    if notice:
                        self.notice_id = event_id
                await live.send(
                    "session.commentary.append"
                    if spoken
                    else "session.thinking.append",
                    event_id=event_id,
                    content=content,
                    delegation_id=delegation_id,
                )
            return live.current() and dialogue.revision == revision

    async def announce(self, text, guard):
        live = self.live
        if (
            self.notice is not None
            or live.receiver is asyncio.current_task()
            or not guard()
        ):
            return False
        self.notice = asyncio.get_running_loop().create_future()
        self.notice_id = self.notice_start = None
        self.notice_guard = guard
        try:
            async with asyncio.timeout(_SPEECH_TIMEOUT):
                if not await self.submit(text, announce=True, guard=guard, notice=True):
                    return False
                return await self.notice and live.current() and guard()
        except TimeoutError:
            # A continuous reply can outlive its notice. A subsequent
            # notification needs a fresh host turn before claiming TTS.
            if self.tts_sid:
                self._expired_tts_sid = self.tts_sid
            return False
        finally:
            self.notice = self.notice_id = self.notice_start = None
            self.notice_guard = self.tts_sid = None
            self._audio_turn = self._caption_turn = None

    def receipt(self, event):
        client_id = event.get("client_event_id")
        end = event.get("end_ms")
        if not client_id or type(end) is not int or end < 0:
            return
        if not isinstance(client_id, str):
            return
        if client_id in self._context_ids:
            if event["type"] == self._context_ids[client_id]:
                self.commands.pop(client_id, None)
                del self._context_ids[client_id]
                if not self._context_ids and not self._context_done.done():
                    self._context_done.set_result(True)
            return
        if client_id not in self.commands:
            return
        del self.commands[client_id]
        dialogue = self.live.dialogue
        if (
            event["type"] == "session.thinking.appended"
            and client_id == self.typed_id
            and dialogue.external_input is not None
        ):
            self.typed_id = None
            dialogue.external_offset = end
            dialogue.output_floor = max(dialogue.output_floor, end)
            dialogue.muted = False
            dialogue.input_ready.set()
            dialogue.notify_input_change()
        if (
            event["type"] == "session.commentary.appended"
            and client_id == self.notice_id
            and self.notice is not None
            and not self.notice.done()
            and self.notice_guard()
        ):
            self.notice_start = end
            # Keep the cutoff after the first confirmed frame clears the notice.
            dialogue.output_floor = max(dialogue.output_floor, end)
            dialogue.muted = False

    def reject(self, event):
        error = event.get("error")
        if not isinstance(error, dict) or error.get("type") != "invalid_request_error":
            return False
        client_id = error.get("client_event_id") or event.get("client_event_id")
        if not isinstance(client_id, str):
            return False
        if client_id in self._context_ids:
            self.commands.pop(client_id, None)
            if not self._context_done.done():
                self._context_done.set_result(False)
            return True
        if client_id not in self.commands:
            return False
        epoch, notice, fact_write = self.commands.pop(client_id)
        if fact_write is not None:
            fact_write.rejected = True
            if self.live.judgment is not None:
                self.live.judgment.fact_rejected(fact_write)
        if notice is not None and notice is self.notice:
            self.finish()
        if epoch == self.live.dialogue.input_epoch:
            self.typed_id = None
            self.live.dialogue.interrupt()
        return True
