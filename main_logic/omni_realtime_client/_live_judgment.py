"""One optional advisory decision per admitted GPT-Live microphone utterance."""

from __future__ import annotations

import asyncio

from ._live_dialogue import LiveDelegation, LiveResult


class LiveJudgment:
    """Coalesce the client delegation and the silent fallback on one connection."""

    def __init__(self, live, text):
        self.live = live
        self.text = text
        self.revision = live.dialogue.revision
        self.epoch = live.dialogue.input_epoch
        self.request = None
        self.read_lock = asyncio.Lock()
        self.facts_submitted = False

    def current(self):
        dialogue = self.live.dialogue
        return (
            self.live.current() and self.live.judgment is self
            and dialogue.input_epoch == self.epoch and dialogue.revision == self.revision
            and not dialogue.muted and dialogue.input_ready.is_set()
            and dialogue.committed_input_current()
        )

    async def read(self, request=None):
        """A provider lookup never waits for classification or needs its permission."""
        if not self.current() or self.facts_submitted:
            return
        if request is not None and self.request is None:
            # An explicit ID can still join a speculative read already in flight.
            self.request = request
        async with self.read_lock:
            if self.facts_submitted or not self.current():
                return
            if request is None and self.request is not None:
                return
            callback = self.live.client.on_live_delegation
            if callback is None:
                return
            self.request = request
            lookup = request or LiveDelegation("", self.live.dialogue.committed_end_ms, self.text)
            async with asyncio.timeout(5):
                result = await callback(lookup)
            if not isinstance(result, LiveResult) or not self.current():
                return
            # A local submission deduplicates this fact, not proof of playback.
            # Empty/failed reads leave a later provider request free to retry.
            self.facts_submitted = await self._submit(
                result.content,
                delegation_id=self.request.request_id if self.request else None,
                announce=request is not None and result.announce,
            )

    async def _submit(self, content, **kwargs):
        submitted = await self.live.updates.submit(content, guard=self.current, **kwargs)
        if submitted and self.current():
            self.live.client._note_live_result_sent()
            return True
        return False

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
        elif route == "task":
            # A prediction is never permission or an execution receipt.
            await self._submit('{"task_requested":true,"action_confirmed":false}')
        elif route == "clarify":
            await self._submit('{"needs_clarification":true,"action_confirmed":false}')
