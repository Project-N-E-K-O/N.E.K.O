"""Per-event-loop, advice-only reasoning. Host owns evidence and delivery rights."""

from __future__ import annotations

import asyncio
import json
import math
import re
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from uuid import uuid4

from .reasoning_schema import INSTRUCTION, STAGE_TIME_INSTRUCTION, Advice as Advice, bounded_text, parse_advice


_STAGE_FACTS = frozenset({
    "project", "needed_s_since_settlement", "phase",
    "max_credit_s_since_settlement", "budget_s_since_settlement",
})


@dataclass(frozen=True, slots=True)
class Evidence:
    ref: str
    version: int
    value: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class DeliberationRequest:
    role_id: str = field(repr=False)
    scope: str = field(repr=False)
    purpose: str
    intent_revision: int
    goal_revision: int
    source: str
    question: str = field(repr=False)
    facts: tuple[Evidence, ...] = field(repr=False)
    ttl: float = 15.0
    # Expression carries both user requests and model proposals.
    explicit: bool = field(kw_only=True)

    def _key(self) -> tuple:
        return (
            self.role_id,
            self.scope,
            self.purpose,
            self.intent_revision,
            self.goal_revision,
            tuple(sorted((f.ref, f.version) for f in self.facts)),
        )

    def serialize_messages(self) -> tuple[str, str]:
        """Freeze both messages before admission. Only original facts are citable."""
        facts = self._facts()
        payload = json.dumps({"question": self.question, "facts": facts}, ensure_ascii=False)
        if self.purpose != "stage_time":
            return INSTRUCTION, payload
        from .stage_time import stage_settlement

        settled = stage_settlement(facts)
        if settled is None or not facts.get("project") or not facts.keys() <= _STAGE_FACTS:
            raise ValueError("incomplete stage settlement")
        # Only locally computed integers and fixed rules may enter the instruction.
        # Keep the original question, titles and raw values in the user message.
        limits = []
        if (gap := settled.get("stage_shortfall_s")) is not None:
            rounding = " (possible rounding)" if settled.get("possible_rounding") else ""
            limits.append(f"Stage budget gap {gap:d}s{rounding}. Waiting adds no budget.")
        if (gap := settled.get("interval_shortfall_s")) is not None:
            limits.append(f"Interval gap {gap:d}s.")
        elif facts.get("phase") == "rest":
            limits.append("No work counts this interval. The stage balance stays unchanged.")
        prefix, _, watermark = STAGE_TIME_INSTRUCTION.rpartition("\n")
        return "\n".join((prefix, " ".join(limits), watermark)), payload

    def _facts(self) -> dict[str, str]:
        return {f.ref: f.value for f in self.facts}


@dataclass(frozen=True, slots=True)
class DeliberationResult:
    status: str
    advice: Advice | None = None


@dataclass(frozen=True, slots=True, repr=False)
class MessageReasoner:
    """Adapter for an explicitly selected stateless chat model."""
    invoke: Callable[[str, str], Awaitable[str]]


Reasoner = Callable[[str, dict[str, str]], Awaitable[str]]
Validator = Callable[[DeliberationRequest], bool]


def _duration(value: float) -> bool:
    return type(value) in (int, float) and 0 < value <= 86400 and math.isfinite(value)


def _revision(value: int) -> bool:
    return type(value) is int and 0 <= value < 2**63


def _valid(req: DeliberationRequest) -> bool:
    return (
        type(req) is DeliberationRequest
        and all(bounded_text(v, 256) for v in (req.role_id, req.scope, req.purpose))
        and type(req.explicit) is bool
        and (not req.explicit or req.source == "expression")
        and type(req.source) is str
        and req.source in ("expression", "specialist", "brainstem")
        and _revision(req.intent_revision)
        and _revision(req.goal_revision)
        and _duration(req.ttl)
        and bounded_text(req.question, 512)
        and type(req.facts) is tuple
        and 1 <= len(req.facts) <= 12
        and all(
            type(f) is Evidence
            and _revision(f.version)
            and type(f.ref) is str
            and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,64}", f.ref)
            and bounded_text(f.value, 512)
            for f in req.facts
        )
        and len(req._facts()) == len(req.facts)
        and sum(len(f.value) for f in req.facts) <= 2048
    )


@dataclass(slots=True)
class _Job:
    request: DeliberationRequest
    expires: float
    deadline: float
    done: asyncio.Event = field(default_factory=asyncio.Event)
    request_id: str = field(default_factory=lambda: uuid4().hex)
    timer: asyncio.TimerHandle | None = None
    task: asyncio.Task | None = None
    result: DeliberationResult | None = None
    messages: tuple[str, str] | None = field(default=None, repr=False)
    reuse_until: float = 0
    withdraw: Callable[[], None] | None = None
    dispatched: bool = False

    def leave_contest(self):
        if self.withdraw is not None:
            self.withdraw()
            self.withdraw = None


@dataclass(frozen=True, slots=True, repr=False)
class DeliberationTicket:
    request_id: str
    merged: bool
    _read: Callable[[], Awaitable[DeliberationResult]]

    async def wait(self) -> DeliberationResult:
        """A cancelled reader never cancels another reader's judgment."""
        return await self._read()


class DeliberationService:
    """Create once per budget domain. All methods run on its owning asyncio loop."""

    def __init__(
        self,
        reasoner: Reasoner | MessageReasoner | None = None,
        *,
        is_current: Validator,
        budget=None,
        max_concurrent: int = 2,
        max_calls: int = 12,
        window: float = 3600.0,
        timeout: float = 10.0,
        dedup_ttl: float = 5.0,
    ):
        if not all(_duration(v) for v in (window, timeout, dedup_ttl)):
            raise ValueError("invalid deliberation interval")
        if type(max_concurrent) is not int or not 1 <= max_concurrent <= 128:
            raise ValueError("invalid concurrency")
        if type(max_calls) is not int or not 0 <= max_calls <= 100000:
            raise ValueError("invalid call budget")
        self._reasoner = reasoner
        self._budget = budget
        self._is_current = is_current
        self._max_concurrent = max_concurrent
        self._max_calls = max_calls
        self._window = window
        self._timeout = timeout
        self._dedup_ttl = dedup_ttl
        self._calls: deque[tuple[float, int | None]] = deque()
        self._jobs: dict[tuple, _Job] = {}
        # Tickets outlive deduplication. Keep cancellation and revocation live to expiry.
        self._live: dict[str, _Job] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    def _current(self, req: DeliberationRequest) -> bool:
        try:
            return self._is_current(req) is True
        except Exception:
            return False

    @staticmethod
    def _reject(status: str) -> DeliberationTicket:
        async def read():
            return DeliberationResult(status)

        return DeliberationTicket(uuid4().hex, False, read)

    def spent_automatic(self, revision: int) -> bool:
        """Only a dispatched automatic request can suppress another local observation."""
        cutoff = asyncio.get_running_loop().time() - self._window
        return any(serial == revision and when > cutoff for when, serial in reversed(self._calls))

    def _available(self, now: float) -> bool:
        while self._calls and self._calls[0][0] <= now - self._window:
            self._calls.popleft()
        return len(self._calls) < self._max_calls

    def submit(self, req: DeliberationRequest) -> DeliberationTicket:
        """Local admission only. The model does not run on the submitting stack."""
        if self._closed:
            return self._reject("closed")
        if not _valid(req):
            return self._reject("invalid")
        if self._reasoner is None:
            return self._reject("disabled")
        if not self._current(req):
            return self._reject("stale")
        loop = asyncio.get_running_loop()
        now = loop.time()
        key = req._key()
        job = self._jobs.get(key)
        if job:
            self._check(job)
            if self._jobs.get(key) is job:
                if req._facts() != job.request._facts():
                    return self._reject("conflict")
                if req.explicit:
                    self.prioritize_pending(job.request_id)
                return self._ticket(job, req, now + req.ttl, True)
        if sum(not task.done() for task in self._tasks) >= self._max_concurrent:
            return self._reject("busy")
        if not self._available(now):
            return self._reject("budget")
        if len(self._live) >= 256:
            return self._reject("busy")
        try:
            messages = req.serialize_messages()
        except ValueError:
            return self._reject("invalid")
        if sum(len(part.encode("utf8")) for part in messages) > 4096:
            return self._reject("budget")
        job = _Job(req, now + req.ttl, now + self._timeout, messages=messages)
        self._live[job.request_id] = job
        if req.explicit:
            self.prioritize_pending(job.request_id)
        self._jobs[key] = job
        self._arm(job, min(job.expires, job.deadline))
        job.task = asyncio.create_task(self._run(job), name="role-deliberation")
        self._tasks.add(job.task)
        job.task.add_done_callback(self._tasks.discard)
        return self._ticket(job, req, job.expires, False)

    def _ticket(
        self, job: _Job, req: DeliberationRequest, expires: float, merged: bool
    ):
        revoked = False

        async def read():
            nonlocal revoked
            if revoked:
                return DeliberationResult("stale")
            try:
                async with asyncio.timeout_at(expires):
                    await job.done.wait()
            except TimeoutError:
                return DeliberationResult("expired")
            if self._closed:
                return DeliberationResult("closed")
            assert job.result is not None
            if job.result.status == "ready":
                if asyncio.get_running_loop().time() >= min(expires, job.expires):
                    return DeliberationResult("expired")
                if not self._current(job.request):
                    self._retire_judgment(job, "stale")
                    return DeliberationResult("stale")
                if not self._current(req):
                    revoked = True
                    return DeliberationResult("stale")
            return job.result

        return DeliberationTicket(job.request_id, merged, read)

    def _arm(self, job: _Job, when: float) -> None:
        loop = asyncio.get_running_loop()

        def wake():
            # Some event loops wake up to one clock tick early.
            if self._live.get(job.request_id) is not job:
                return
            if loop.time() < when:
                self._arm(job, when)
                return
            self._check(job)

        job.timer = loop.call_at(when, wake)

    def _forget(self, job: _Job) -> None:
        if self._jobs.get(job.request._key()) is job:
            del self._jobs[job.request._key()]

    def _retire_judgment(self, job: _Job, status: str) -> None:
        job.leave_contest()
        self._forget(job)
        self._live.pop(job.request_id, None)
        if job.timer:
            job.timer.cancel()
            job.timer = None
        job.messages = None
        job.result = DeliberationResult(status)
        job.done.set()
        if job.task and not job.task.done() and job.task is not asyncio.current_task():
            job.task.cancel()

    def _check(self, job: _Job) -> None:
        now = asyncio.get_running_loop().time()
        if now >= job.expires:
            self._retire_judgment(job, "expired")
        elif not job.done.is_set() and now >= job.deadline:
            self._retire_judgment(job, "timeout")
        elif not self._current(job.request):
            self._retire_judgment(job, "stale")
        elif job.done.is_set() and now >= job.reuse_until:
            self._forget(job)

    def invalidate(self) -> None:
        for job in list(self._live.values()):
            self._check(job)

    def prioritize_pending(self, request_id: str) -> None:
        job = self._live.get(request_id)
        if (self._budget is not None and job and not job.dispatched
                and not job.done.is_set() and job.withdraw is None):
            job.withdraw = self._budget.contend(request_id, job.request.role_id)

    def has_job(self, request_id: str) -> bool:
        """Snapshot for prompt assembly. A pending job may still lose admission."""
        job = self._live.get(request_id)
        return job is not None and (job.result is None or job.result.status == "ready")

    def cancel(self, request_id: str) -> bool:
        job = self._live.get(request_id)
        if job is None:
            return False
        self._retire_judgment(job, "cancelled")
        return True

    async def _run(self, job: _Job) -> None:
        self._check(job)
        if job.done.is_set():
            return
        req = job.request
        try:
            pool = self._budget
            if job.withdraw is not None and pool.yield_to_peer(req.role_id):
                pool.defer(job.request_id)
                await asyncio.sleep(0)
                self._check(job)
                if job.done.is_set():
                    return
            now = asyncio.get_running_loop().time()
            if not self._available(now):
                self._retire_judgment(job, "budget")
                return
            priority = job.withdraw is not None
            slot = (pool.admission(req.role_id, "deliberation",
                                   contender_id=job.request_id if priority else None)
                    if pool is not None else nullcontext("admitted"))
            with slot as decision:
                # The shared pool transferred the explicit claim atomically.
                job.withdraw = None
                if decision != "admitted":
                    self._retire_judgment(job, decision)
                    return
                job.dispatched = True
                self._calls.append((now, None if priority or req.explicit else req.intent_revision))
                if isinstance(self._reasoner, MessageReasoner):
                    raw = await self._reasoner.invoke(*job.messages)
                else:
                    raw = await self._reasoner(req.question, req._facts())
            try:
                advice = parse_advice(raw, set(req._facts()))
                if req.purpose == "stage_time" and len(advice.depends_on) != len(req.facts):
                    raise ValueError("incomplete stage evidence")
                result = DeliberationResult("ready", advice)
            except (ValueError, RecursionError):
                result = DeliberationResult("invalid_advice")
        except asyncio.CancelledError:
            if not job.done.is_set():
                self._retire_judgment(job, "cancelled")
            return
        except Exception:
            result = DeliberationResult("unavailable")
        finally:
            job.leave_contest()
        if job.done.is_set():
            return
        self._check(job)
        if job.done.is_set():
            return
        job.messages = None
        job.result = result
        job.done.set()
        assert job.timer is not None
        job.timer.cancel()
        loop = asyncio.get_running_loop()
        job.reuse_until = min(job.expires, loop.time() + self._dedup_ttl)
        self._arm(job, job.expires)

    async def aclose(self) -> None:
        self._closed = True
        for job in list(self._live.values()):
            self._retire_judgment(job, "closed")
        if pending := set(self._tasks):
            await asyncio.wait(pending, timeout=min(self._timeout, 1.0))
