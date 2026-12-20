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
        self.sequence = getattr(live.client, "_voice_handoff_input_sequence", 0)
        self.request = None
        self.done = False
        self.answered = False

    def current(self):
        dialogue = self.live.dialogue
        return (
            self.live.current() and self.live.judgment is self
            and dialogue.input_epoch == self.epoch and dialogue.revision == self.revision
            and not dialogue.muted and dialogue.input_ready.is_set()
            and self.sequence == getattr(self.live.client, "_voice_handoff_input_sequence", 0)
        )

    def attach(self, request):
        if not self.current() or request.transcript != self.text:
            return False
        if self.request is not None or self.answered:
            return True
        self.request = request
        # Preserve the pre-existing read-only lookup if no decision was available.
        return not self.done

    async def run(self, judge):
        # Let waiting delegation callbacks and role observers attach first.
        await asyncio.sleep(0)
        if not self.current():
            return
        try:
            async with asyncio.timeout(5):
                route = await judge(self.text)
        except Exception:
            # This optional path cannot break microphone input or the receive loop.
            route = None
        self.done = True
        if not self.current():
            return
        if route == "chat":
            self.answered = True
            return
        if route == "task":
            # A request is not permission or a receipt. Execution stays with the
            # host's existing post-turn pipeline and keeps its own lifetime.
            result = LiveResult('{"task_requested":true,"action_confirmed":false}')
        elif route == "clarify":
            result = LiveResult('{"needs_clarification":true,"action_confirmed":false}')
        elif route == "state" or self.request is not None:
            callback = self.live.client.on_live_delegation
            if callback is None:
                return
            self.answered = True
            request = self.request or LiveDelegation("", self.live.dialogue.committed_end_ms, self.text)
            async with asyncio.timeout(5):
                result = await callback(request)
        else:
            return
        if not isinstance(result, LiveResult) or not self.current():
            return
        self.answered = True
        submitted = await self.live.updates.submit(
            result.content,
            delegation_id=self.request.request_id if self.request else None,
            guard=self.current,
        )
        # A silent result can precede the spoken answer even without a delegation ID.
        if submitted and self.current():
            self.live.client._note_live_result_sent()
