"""One optional advisory decision per admitted GPT-Live microphone utterance."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ._live_dialogue import LiveDelegation, LiveResult


@dataclass(slots=True)
class _FactWrite:
    # Each batch has its own marker. A late error cannot undo a newer write.
    delegated: bool
    started: bool = False
    sent: bool = False
    rejected: bool = False


class LiveJudgment:
    """Coalesce the client delegation and the silent fallback on one connection."""

    def __init__(self, live, text):
        self.live = live
        self.text = text
        self.revision = live.dialogue.revision
        self.epoch = live.dialogue.input_epoch
        self.request = None
        self._latest_request = None
        self._tool_result = None
        capture = getattr(live.client, "capture_live_plugin", None)
        self.plugin = capture() if callable(capture) else None
        self.read_lock = asyncio.Lock()
        self._last_fact = None
        self._waiting_lookup = None

    def _covered(self, request, deadline):
        write = self._last_fact
        if write is None or write.rejected:
            return False
        if (
            request is not None and deadline is not None and not write.delegated
            and (self._waiting_lookup is None or self._waiting_lookup[1] < deadline)
        ):
            # Keep just the request with the latest expiry. Its ID and original
            # deadline travel together; an older ID never gains extra time.
            self._waiting_lookup = request, deadline
        return True

    def fact_rejected(self, write):
        if write is not self._last_fact or self._waiting_lookup is None:
            return
        request, deadline = self._waiting_lookup
        self._waiting_lookup = None
        if self._same_input() and asyncio.get_running_loop().time() < deadline:
            self.live.track(asyncio.create_task(self._resume_lookup(request, deadline)))

    async def _resume_lookup(self, request, deadline):
        # Only the already requested lookup may proceed. Never replay the
        # speculative payload or launch another intent decision.
        async with asyncio.timeout_at(deadline):
            await self.read(request, deadline=deadline)

    async def _ready_for_read(self, deadline):
        # Formal requests and completed lookups carry their own deadlines.
        # A speculative state pre-read must never hold the microphone.
        if deadline is not None and self._same_input():
            await self.live.dialogue.wait_for_pending_pcm(self.revision)
            if asyncio.get_running_loop().time() >= deadline:
                return False
        return self.current()

    def current(self):
        return self._same_input() and self.live.dialogue.committed_input_current()

    def _same_input(self):
        dialogue = self.live.dialogue
        return (
            self.live.current() and self.live.judgment is self
            and dialogue.input_epoch == self.epoch and dialogue.revision == self.revision
            and not dialogue.muted and dialogue.input_ready.is_set()
        )

    async def read(self, request=None, *, deadline=None):
        """A provider lookup never waits for classification or needs its permission.

        Returns true once any part of a result reached the socket.
        """
        if not await self._ready_for_read(deadline):
            return
        if request is not None and deadline is not None:
            if self._latest_request is None or deadline > self._latest_request[1]:
                self._latest_request = request, deadline
        if self._covered(request, deadline):
            return
        if request is not None and self.request is None:
            # An explicit ID can still join a speculative read already in flight.
            self.request = request
        async with self.read_lock:
            if not await self._ready_for_read(deadline) or self._covered(request, deadline):
                return
            if request is None and self.request is not None:
                return
            self.request = request
            result = self._tool_result
            if result is None:
                callback = self.live.client.on_live_delegation
                if callback is None:
                    return
                lookup = request or LiveDelegation("", self.live.dialogue.committed_end_ms, self.text)
                async with asyncio.timeout(5):
                    result = await callback(lookup)
            if not isinstance(result, LiveResult):
                return
            write = _FactWrite(delegated=self.request is not None)
            while await self._ready_for_read(deadline):
                try:
                    write.sent = await self._submit(
                        result.content,
                        fact_write=write,
                        deadline=deadline,
                        valid=result.valid,
                        delegation_id=self.request.request_id if self.request else None,
                        announce=result.announce and (request is not None or result is self._tool_result),
                    )
                finally:
                    # A timeout can cancel the wait after the frame was handed
                    # over. A later request must not deliver it again.
                    if write.started:
                        self._last_fact = write
                if write.sent:
                    return True
                # A frame can arrive while queued for the send lock. Wait
                # outside that lock and reuse the result only before part 1.
                if deadline is None or write.started or self.current():
                    return write.started

    async def _read_tool(self, route):
        lookup = getattr(self.live.client, "on_live_lookup", None)
        if lookup is None:
            return
        # A provider request can get ready facts before the router finishes.
        # A specific lookup adds new information. Its retries reuse the read.
        async with asyncio.timeout(5) as window:
            result = await lookup(route, self.text, self.current)
            if not isinstance(result, LiveResult):
                return
            try:
                await self._send_tool_result(result, window.when())
            finally:
                if result.unsent is not None and (
                    self._tool_result is not result or self._last_fact is None or not self._last_fact.sent
                ):
                    result.unsent()

    async def _send_tool_result(self, result, window_end):
        async with self.read_lock:
            if not self._same_input() or (result.valid and not result.valid()):
                return
            # A request's deadline limits delivery to that ID. The result
            # belongs to the admitted input and can satisfy a later request.
            self._tool_result = result
            self._last_fact = self._waiting_lookup = None
            requested = self._latest_request
        if requested is not None:
            request, deadline = requested
            if (
                await self.read(request, deadline=deadline)
                or self._latest_request is not requested
                or asyncio.get_running_loop().time() < deadline
            ):
                return
            # The newest ID ran out before anything was written. Answer as
            # if nothing was requested, while the lookup window is open.
            self.request = self._latest_request = None
        await self.read(deadline=window_end)

    async def _submit(self, content, *, fact_write=None, deadline=None, valid=None, **kwargs):
        def current():
            return (
                self.current() and (valid is None or valid())
                and (deadline is None or asyncio.get_running_loop().time() < deadline)
            )

        submitted = await self.live.updates.submit(
            content, guard=current, fact_write=fact_write, **kwargs
        )
        # A pending microphone write can temporarily block reply tracking
        # but does not undo the completed socket write.
        if submitted and self.current() and not (fact_write and fact_write.rejected):
            self.live.client._note_live_result_sent()
        return submitted

    async def run(self, judge):
        await asyncio.sleep(0)
        if not self.current():
            return
        try:
            async with asyncio.timeout(5):
                route = await judge(self.text)
        except Exception:
            # The original provider lookup runs independently.
            return
        if not self.current():
            return
        if route == "state":
            await self.read()
        elif route in ("memory", "knowledge", "progress"):
            await self._read_tool(route)
        elif route == "plugin" and self.plugin is not None:
            await self.plugin(self.text, self.current)
        elif route == "task":
            # A prediction is never permission or an execution receipt.
            await self._submit('{"task_requested":true,"action_confirmed":false}')
        elif route == "clarify":
            await self._submit('{"needs_clarification":true,"action_confirmed":false}')
