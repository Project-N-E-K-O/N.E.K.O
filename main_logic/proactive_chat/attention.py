"""An optional opening belongs to one role, user turn and activity."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import aclosing, asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from main_logic.role_runtime import settings
from .contracts import (
    PROACTIVE_REASON_DELIVERY_PREEMPTED,
    PROACTIVE_REASON_PASS_BUSY,
    PROACTIVE_REASON_PASS_DISABLED,
    PROACTIVE_REASON_PASS_SOURCE_EMPTY,
    PROACTIVE_REASON_PASS_THROTTLED,
)

if TYPE_CHECKING:
    from main_logic.role_runtime.actions import Ticket
    from main_logic.role_runtime.runtime import RoleRuntime


@dataclass(slots=True)
class Opportunity:
    """One original turn. The chosen effect inherits its work and engagement boundary."""

    owner: RoleRuntime
    turn: int
    engagement: float | None
    _ticket: Ticket = field(repr=False)
    _claimed: bool = field(default=False, init=False, repr=False)

    @classmethod
    def capture(cls, manager) -> Opportunity | None:
        if not settings.enabled():
            return None
        from main_logic.role_runtime import actions

        ticket = actions.capture(manager, "proactive.chat", source="ambient")
        owner = ticket.owner
        if owner is None:
            if not ticket.current():
                raise DispatchSkipped(PROACTIVE_REASON_DELIVERY_PREEMPTED)
            return None
        return cls(owner, owner.input_revision, getattr(manager, "last_user_engagement_time", None), ticket)

    def _engagement_unchanged(self) -> bool:
        return getattr(self.owner.manager, "last_user_engagement_time", None) == self.engagement

    def current(self) -> bool:
        return self._ticket.current() and self._engagement_unchanged()

    def allowed(self) -> bool:
        return self._ticket.can_speak() and self._engagement_unchanged()

    def admit_candidate(
        self, capability="proactive.chat", *, followup=False, available=True, source="ambient",
    ) -> str | None:
        """Claim the selected action once. Retries and first-output checks do not spend cadence."""
        from main_logic.role_runtime import actions

        if self._claimed or not self._engagement_unchanged():
            raise DispatchSkipped(PROACTIVE_REASON_PASS_DISABLED)
        if capability != self._ticket.capability or source != self._ticket.source:
            # Selection can await a tracker or story. Never recapture a stale
            # turn as a new action, even for a scheduled reminder.
            if not self._ticket.current():
                raise DispatchSkipped(PROACTIVE_REASON_PASS_DISABLED)
            ticket = actions.capture(self.owner.manager, capability, source=source)
            if ticket.owner is not self.owner:
                raise DispatchSkipped(PROACTIVE_REASON_DELIVERY_PREEMPTED)
            self._ticket = ticket
        level = self._ticket.initiative()
        if level == "quiet" or not actions.user_input_idle(self.owner.manager):
            raise DispatchSkipped(PROACTIVE_REASON_PASS_DISABLED)
        if level is not None and not followup:
            if not available:
                raise DispatchSkipped(PROACTIVE_REASON_PASS_SOURCE_EMPTY)
            if not self._ticket.work.claim_opening(level):
                raise DispatchSkipped(PROACTIVE_REASON_PASS_THROTTLED)
        if not self._ticket.claim():
            raise DispatchSkipped(PROACTIVE_REASON_PASS_DISABLED)
        self._claimed = True
        return None if followup else level

    def finish(self, outcome: str) -> None:
        if self._claimed:
            self._ticket.finish(outcome)
            self._claimed = False


@dataclass(slots=True)
class FirstOutputGuard:
    """Keep the original opportunity and any veto at its first delivery point."""

    current: Callable[[], bool]
    rejected: bool | None = field(default=None, init=False)

    @classmethod
    def for_turn(cls, dispatch: ProactiveDispatch | None) -> FirstOutputGuard | None:
        return cls(dispatch.current) if dispatch is not None else None

    def before_text(self, accepted: bool) -> dict:
        # A disabled feed can return True without ever checking the first output.
        # A checked feed can still explicitly decline it. Text is first in both cases.
        if self.rejected is None or accepted is False:
            return {"text_still_allowed": self}
        return {}

    def __call__(self) -> bool:
        self.rejected = not self.current()
        return not self.rejected


class DispatchSkipped(Exception):
    """A local refusal. Do not treat it as a provider error or retry it."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# A cancelled caller cannot own the lifetime of a constructor already running
# in a worker. Keep the disposal task alive until it has consumed the result.
_discarding: set[asyncio.Task] = set()


async def _discard_client(preparation):
    try:
        client = await preparation
    except DispatchSkipped:
        return
    except Exception:
        logging.getLogger(__name__).debug("Cancelled proactive preparation ended in error")
        return
    try:
        await client.aclose()
    except Exception:
        logging.getLogger(__name__).warning("Could not close unused proactive client")


class _ProactiveCall:
    """Keep at most one numeric snapshot per attempt, including streamed replies."""

    def __init__(self, client):
        self._client = client
        self.counts = None

    def _observe(self, response):
        metadata = getattr(response, "response_metadata", None)
        primary = metadata.get("token_usage") if isinstance(metadata, dict) else None
        for usage in (primary, getattr(response, "usage_metadata", None)):
            if not isinstance(usage, dict) or not usage:
                continue
            from utils.token_tracker.receipts import reported_token_counts

            counts = reported_token_counts(usage)
            if counts is None:
                continue
            inputs, outputs, cached, written = counts
            # Some later snapshots only update completion counts. Carry over
            # cache data for the same input only if the new value is missing.
            if self.counts is not None and self.counts[0] == inputs:
                if cached is None:
                    cached = self.counts[2]
                if written is None:
                    written = self.counts[3]
            self.counts = inputs, outputs, cached, written
            return

    async def ainvoke(self, *args, **kwargs):
        # Forward only. service._merge_phase1_parts_within_token_budget limits candidates,
        # and Phase 2 repairs reuse the assembled system message.
        response = await self._client.ainvoke(*args, **kwargs)  # noqa: LLM_INPUT_BUDGET
        self._observe(response)
        return response

    async def astream(self, *args, **kwargs):
        # Forward only. Phase2PromptContext gets one Phase 1 pick and the profile slice
        # capped by USER_PROFILE_PROACTIVE_P2_RENDER_MAX_TOKENS.
        async with aclosing(self._client.astream(*args, **kwargs)) as stream:  # noqa: LLM_INPUT_BUDGET
            async for chunk in stream:
                self._observe(chunk)
                yield chunk


@dataclass(frozen=True, slots=True)
class ProactiveDispatch:
    role_id: str
    current: Callable[[], bool]
    opening: Opportunity | None = None

    def delivered(self) -> None:
        if self.opening is not None:
            self.opening.finish("done")

    def _check(self):
        if not self.current():
            raise DispatchSkipped(PROACTIVE_REASON_DELIVERY_PREEMPTED)

    @contextmanager
    def attempt(self):
        """Recheck the round after preparation and reserve one actual generation."""
        from main_logic.role_runtime.resources import inference_budget as pool

        self._check()
        with pool.attempt(self.role_id, "proactive") as admitted:
            if not admitted:
                raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
            yield

    def wrap(self, build):
        """Keep the original async client factory contract, including retries."""
        async def prepare(*args, **kwargs):
            return self._request(build, args, kwargs)

        return prepare

    @asynccontextmanager
    async def _request(self, build, args, kwargs):
        from main_logic.role_runtime.resources import inference_budget as pool

        caller = asyncio.current_task()

        async def prepare():
            # Cancellation or a new user turn may precede this task's first tick.
            if caller is not None and caller.cancelling():
                raise asyncio.CancelledError
            self._check()
            if pool.preflight_external(self.role_id, "proactive") != "available":
                raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
            with pool.prepare_deliberation() as preparing:
                if not preparing:
                    raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
                return await build(*args, **kwargs)

        preparation = asyncio.create_task(prepare())
        try:
            client = await asyncio.shield(preparation)
        except asyncio.CancelledError:
            # Even an already completed build may not have handed its result to us.
            if not preparation.cancelled():
                disposal = asyncio.create_task(_discard_client(preparation))
                _discarding.add(disposal)
                disposal.add_done_callback(_discarding.discard)
            raise
        async with client as llm:
            # A user input can retire this round during client construction.
            with self.attempt():
                call = _ProactiveCall(llm)
                try:
                    yield call
                finally:
                    if call.counts is not None:
                        inputs, outputs, cached, written = call.counts
                        pool.record_usage(
                            self.role_id, "proactive", input_tokens=inputs, output_tokens=outputs,
                            cached_tokens=cached, cache_write_tokens=written,
                        )
