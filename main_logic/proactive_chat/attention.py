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
    from main_logic.role_runtime.runtime import RoleRuntime, SessionScope


@dataclass(frozen=True, slots=True)
class Opportunity:
    owner: RoleRuntime
    turn: int
    work: object | None
    revision: int | None
    engagement: float | None
    reload_generation: int
    _scope: SessionScope = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        from main_logic.role_runtime.runtime import SessionScope

        object.__setattr__(self, "_scope", SessionScope(self.owner))

    @classmethod
    def capture(cls, manager) -> Opportunity | None:
        if not settings.enabled():
            return None
        from main_logic.role_runtime.runtime import get_runtime, unavailable

        owner = get_runtime(manager)
        if owner is None:
            if unavailable(manager):
                raise DispatchSkipped(PROACTIVE_REASON_DELIVERY_PREEMPTED)
            return None
        work = owner.component("work")
        return cls(
            owner, owner.input_revision, work, work.revision if work is not None else None,
            getattr(manager, "last_user_engagement_time", None),
            owner.reload_generation,
        )

    def current(self) -> bool:
        owner = self.owner
        return (
            self._scope.current(owner, self.turn, self.reload_generation, allow_start=True)
            and getattr(owner.manager, "last_user_engagement_time", None) == self.engagement
            and owner.component("work") is self.work
            and (self.work is None or self.work.revision == self.revision)
        )

    def _initiative(self) -> str | None:
        if not self.current():
            return "quiet"
        if self.work is None:
            return None
        view = self.work.read()
        if view["mode"] not in (None, "leisure") or view["quiet"] or view["initiative"] == "quiet":
            return "quiet"
        return view["initiative"] if view["mode"] == "leisure" else None

    def allowed(self) -> bool:
        return self._initiative() != "quiet"

    def admit_candidate(self, *, followup=False, available=True) -> str | None:
        """Claim one new leisure opening. Rechecks and promised follow-ups never spend it."""
        level = self._initiative()
        if level == "quiet":
            raise DispatchSkipped(PROACTIVE_REASON_PASS_DISABLED)
        if level is None or followup:
            return None
        if not available:
            raise DispatchSkipped(PROACTIVE_REASON_PASS_SOURCE_EMPTY)
        if not self.work.claim_opening(level):
            raise DispatchSkipped(PROACTIVE_REASON_PASS_THROTTLED)
        return level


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
