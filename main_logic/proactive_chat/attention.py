"""An optional opening belongs to one role, user turn and activity."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from main_logic.role_runtime import settings
from .contracts import PROACTIVE_REASON_DELIVERY_PREEMPTED, PROACTIVE_REASON_PASS_BUSY

if TYPE_CHECKING:
    from main_logic.role_runtime.runtime import RoleRuntime


@dataclass(frozen=True, slots=True)
class Opportunity:
    owner: RoleRuntime
    turn: int
    work: object | None
    revision: int | None
    engagement: float | None

    @classmethod
    def capture(cls, manager) -> Opportunity | None:
        if not settings.enabled():
            return None
        from main_logic.role_runtime.runtime import get_runtime

        owner = get_runtime(manager)
        if owner is None:
            return None
        work = owner.component("work")
        return cls(
            owner, owner.input_revision, work, work.revision if work is not None else None,
            getattr(manager, "last_user_engagement_time", None),
        )

    def current(self) -> bool:
        owner = self.owner
        return (
            owner.current()
            and owner.input_revision == self.turn
            and getattr(owner.manager, "last_user_engagement_time", None) == self.engagement
            and owner.component("work") is self.work
            and (self.work is None or self.work.revision == self.revision)
        )

    def allowed(self) -> bool:
        if not self.current():
            return False
        if self.work is None:
            return True
        view = self.work.read()
        return view["mode"] in (None, "leisure") and view["initiative"] != "quiet" and not view["quiet"]


class DispatchSkipped(Exception):
    """A local refusal. Do not treat it as a provider error or retry it."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ProactiveDispatch:
    role_id: str
    current: Callable[[], bool]

    def _check(self):
        if not self.current():
            raise DispatchSkipped(PROACTIVE_REASON_DELIVERY_PREEMPTED)

    def wrap(self, build):
        """Keep the original async client factory contract, including retries."""
        async def prepare(*args, **kwargs):
            return self._request(build, args, kwargs)

        return prepare

    @asynccontextmanager
    async def _request(self, build, args, kwargs):
        from main_logic.role_runtime.resources import inference_budget as pool

        self._check()
        if pool.preflight_external(self.role_id, "proactive") != "available":
            raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
        with pool.prepare_deliberation() as preparing:
            if not preparing:
                raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
            client = await build(*args, **kwargs)
        async with client as llm:
            # A user input can retire this round during client construction.
            self._check()
            with pool.attempt(self.role_id, "proactive") as admitted:
                if not admitted:
                    raise DispatchSkipped(PROACTIVE_REASON_PASS_BUSY)
                yield llm
