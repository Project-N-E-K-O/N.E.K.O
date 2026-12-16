"""Optional per-role review branches. Only expression can deliver their advice."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from itertools import count

from . import expression, resources, settings
from .deliberation import DeliberationRequest, DeliberationService, Evidence
from .issues import Issue
from .reasoning_schema import INSTRUCTION
from .sessions import Leaf, SessionError, SessionHandle

_SHARE = frozenset({"publish", "share"})
_SOURCES = ("expression", "specialist", "brainstem")


@dataclass(frozen=True, slots=True)
class Policy:
    """Only a trusted local domain can supply prompt rules and fact projections."""
    instruction: Callable[[dict[str, str]], str] | None = None
    require_all: bool = False
    project: Callable[[Issue, dict[str, str]], dict | None] | None = None
    prepare: Callable | None = None
    observe: Callable | None = None


_DEFAULT = Policy()


@dataclass(frozen=True, slots=True)
class Question:
    """A facts-only query must not be mistaken for a request for advice."""
    issue: Issue
    advice: bool = True


@dataclass(frozen=True, slots=True, eq=False)
class _Binding:
    """Identity belongs to this registration, even if the callbacks are reused."""
    resolve: Callable[[expression.Turn], Issue | Question | None]
    policy: Policy


@dataclass(slots=True, eq=False, repr=False)
class Review:
    issue: Issue
    serial: int
    domain: SessionHandle
    reasoning: SessionHandle
    sources: set[str]
    reload_generation: int = field(kw_only=True)
    policy: Policy = field(kw_only=True)
    bindings: set[_Binding] = field(default_factory=set, kw_only=True)
    proposed: bool = False
    status: str = "pending"
    request_id: str = ""
    answer: int | None = None
    timer: asyncio.TimerHandle | None = None
    watchers: list = field(default_factory=list)


def _current(issue: Issue) -> bool:
    try:
        return issue.remaining() > 0 and issue.current() is True
    except Exception:
        return False


class Reviews:
    """The host owns deadlines and branches. The model sees no handles or role ID."""

    def __init__(self, owner, reasoner, limit):
        self.owner = owner
        self.kernel = owner.kernel
        self._reviews: dict[str, Review] = {}
        self._withdrawn = deque(maxlen=64)
        self._serial = count(1)
        self._tasks: set[asyncio.Task] = set()
        self._service = DeliberationService(
            reasoner, is_current=self._valid_request, max_calls=limit,
            budget=resources.inference_budget,
        )
        self.resolvers: dict[str, _Binding] = {}
        self.last: Review | None = None
        self._closed = False
        self._interrupt_marker = None

    def _follow_up(self, turn):
        from .review_input import follow_up

        item = self.last
        if item is not None and follow_up(turn.text) and self.valid(item):
            return item
        return None

    def _pending_follow_up(self):
        adapter = self.owner.component("expression")
        turn = adapter.pending_voice if adapter is not None else None
        if turn is not None and turn.current():
            return self._follow_up(turn)
        return None

    def _valid_request(self, request: DeliberationRequest) -> bool:
        item = self._reviews.get(request.purpose)
        if item is None or item.serial != request.intent_revision:
            return False
        if self._interrupt_marker is not None:
            return self._pending_follow_up() is item
        return self.valid(item)

    def valid(self, item: Review) -> bool:
        return (
            not self._closed and self.owner.current() and settings.deliberation_enabled()
            and item.reload_generation == self.owner.reload_generation
            and (not item.proposed or settings.proposals_enabled())
            and self._reviews.get(item.issue.purpose) is item and _current(item.issue)
            and self.kernel.can_read(self.owner.root, item.domain, revision=1)
            and all(not signal.done() for signal, _ in item.watchers)
        )

    def _watch(self, item, handle, revision):
        signal = self.kernel.watch_revision(handle, revision)

        def changed(_):
            if any(f is signal for f, _ in item.watchers):
                self._drop(item)

        signal.add_done_callback(changed)
        item.watchers.append((signal, changed))

    def _drop(self, item, *, withdraw=True):
        if self._reviews.get(item.issue.purpose) is not item:
            return
        del self._reviews[item.issue.purpose]
        if item is self.last:
            self.last = None
        # Removing a binding or reloading a role is not a refusal of the issue.
        if withdraw and item.reload_generation == self.owner.reload_generation:
            self._withdrawn.append((item.issue.purpose, item.issue.key))
        if item.timer is not None:
            item.timer.cancel()
        for signal, callback in item.watchers:
            signal.remove_done_callback(callback)
        item.watchers.clear()
        self._service.cancel(item.request_id)
        item.status = "stale"
        for handle in (item.domain, item.reasoning):
            with suppress(SessionError):
                self.kernel.destroy(handle)

    def _expire(self, item):
        if self._reviews.get(item.issue.purpose) is not item:
            return
        delay = item.issue.remaining()
        if delay <= 0:
            self._drop(item)
        else:
            item.timer = asyncio.get_running_loop().call_later(delay, self._expire, item)

    def offer(self, issue: Issue, *, source: str, proposed: bool = False) -> Review | None:
        if (self._closed or not self.owner.current() or not settings.deliberation_enabled()
                or source not in _SOURCES or not isinstance(issue, Issue) or not issue.well_formed()
                or not _current(issue) or (proposed and (
                    source != "expression" or not settings.proposals_enabled()))):
            return None
        explicit = source == "expression" and not proposed
        existing = self._reviews.get(issue.purpose)
        if existing is not None and not self.valid(existing):
            self._drop(existing)
            existing = None
        if existing is not None and issue.key == existing.issue.key:
            if not existing.issue.matches(issue):
                return None
            existing.sources.add(source)
            if explicit:
                existing.proposed = False
                self._service.prioritize_pending(existing.request_id)
            if source == "expression":
                self.last = existing
            return existing
        if not explicit and (issue.purpose, issue.key) in self._withdrawn:
            return None
        if existing is not None:
            if proposed:
                return None
            self._drop(existing)
        try:
            domain, reasoning = self.kernel.fork_group(
                self.owner.root, (
                    Leaf(issue.kind, 0 if proposed else 60, 4096,
                         {"facts": [list(fact) for fact in issue.facts]}),
                    Leaf("deliberation", 0 if proposed else 40, 8192),
                ),
                permissions=_SHARE, ttl=issue.remaining(), preemptible=proposed,
            )
        except SessionError:
            return None
        binding = self.resolvers.get(issue.purpose)
        policy = binding.policy if binding else _DEFAULT
        item = Review(
            issue, next(self._serial), domain, reasoning, {source}, proposed,
            reload_generation=self.owner.reload_generation, policy=policy,
        )
        if binding and policy is not _DEFAULT:
            item.bindings.add(binding)
        self._reviews[issue.purpose] = item
        try:
            self._watch(item, domain, 1)
            self._watch(item, reasoning, 0)
            data = self.kernel.read(self.owner.root, domain, revision=1)
            if data is None or not self.valid(item):
                self._drop(item)
                return None
            evidence = tuple(Evidence(*fact) for fact in data["facts"])
            instruction = (policy.instruction({fact.ref: fact.value for fact in evidence})
                           if policy.instruction else INSTRUCTION)
            request = DeliberationRequest(
                self.kernel.role_id, self.owner.root.session_id, issue.purpose,
                item.serial, item.serial, source, issue.question,
                evidence, ttl=issue.remaining(), explicit=explicit,
                instruction=instruction, require_all=policy.require_all,
            )
            ticket = self._service.submit(request)
            item.request_id = ticket.request_id
            self._expire(item)
            task = asyncio.create_task(self._collect(item, ticket), name="role-review")
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            if source == "expression":
                self.last = item
            return item
        except Exception:
            # A domain refusing malformed evidence must release both branches too.
            self._drop(item)
            return None

    async def _collect(self, item, ticket):
        result = await ticket.wait()
        if not self.valid(item):
            self._drop(item)
            return
        item.status = result.status
        if result.advice is None:
            return
        data = asdict(result.advice)
        data["depends_on"] = list(result.advice.depends_on)
        signal, callback = item.watchers.pop()
        signal.remove_done_callback(callback)
        try:
            item.answer = self.kernel.publish(
                item.reasoning, data, expected_revision=0, ttl=item.issue.remaining(),
            )
            self._watch(item, item.reasoning, item.answer)
        except SessionError:
            self._drop(item)

    def read(self, item) -> dict | None:
        if not self.valid(item):
            self._drop(item)
            return None
        if item.answer is None:
            return None
        return self.kernel.read(self.owner.root, item.reasoning, revision=item.answer)

    def observe(self, purpose: str, *, source: str) -> Review | None:
        """Forward a local observation to the registered domain for this role."""
        binding = self.resolvers.get(purpose)
        observe = binding.policy.observe if binding else None
        return observe(source) if observe else None

    def consider(self, issue: Issue | None, *, declined: bool) -> Issue | None:
        """Reuse a review or bind a new expression candidate to its registration."""
        existing = self._reviews.get(issue.purpose) if issue else None
        if (not declined and existing and self.valid(existing) and existing.issue.matches(issue)):
            self._clear(keep=existing)
            self.last = existing
            return None
        self._clear()
        if not issue:
            return None
        key = (issue.purpose, issue.key)
        if key in self._withdrawn:
            return None
        if declined:
            # A refusal also applies if the clock or work desk reports this version later.
            self._withdrawn.append(key)
            return None
        binding = self.resolvers.get(issue.purpose)
        if binding is None or not settings.proposals_enabled():
            return None

        # The stream may submit after unregister, before there is a Review to drop.
        def current():
            return self.resolvers.get(issue.purpose) is binding and issue.current()

        return replace(issue, current=current)

    def prepare(self, turn: expression.Turn):
        """Resolve the new input synchronously. Never await a ticket here."""
        from .review_input import render

        # A native observation has no reader. The ordinary input interrupt
        # still retires unclaimed work, without opening a fresh judgment here.
        if not turn.can_read_advice or not turn.current() or not settings.deliberation_enabled():
            return None
        bindings = tuple(self.resolvers.values())
        if turn.source == "text":
            for binding in bindings:
                if binding.policy.prepare:
                    reader = binding.policy.prepare(self, turn)
                    if reader is not None:
                        return reader
        previous = self._follow_up(turn)
        match = None
        resolved_by = None
        if previous is not None:
            match = previous.issue
        else:
            for binding in bindings:
                with suppress(Exception):
                    match = binding.resolve(turn)
                if isinstance(match, (Issue, Question)):
                    resolved_by = binding
                    break
        if not turn.current():
            return None
        issue = match.issue if isinstance(match, Question) else match
        if not isinstance(issue, Issue):
            self._clear()
            return None
        self._interrupt_marker = None
        item = self.offer(issue, source="expression")
        self._clear(keep=item)
        if item is None:
            return None
        if resolved_by is not None:
            item.bindings.add(resolved_by)

        def read():
            if not turn.current() or not self.valid(item):
                return None
            advice = None if isinstance(match, Question) and not match.advice else self.read(item)
            return render(item.issue, advice, item.policy.project)

        return read

    def _clear(self, keep=None):
        self._interrupt_marker = None
        for item in tuple(self._reviews.values()):
            if item is not keep:
                self._drop(item)

    def interrupt(self):
        # Typed input claims its subject synchronously. An independent transcript
        # identifies its live follow-up now, but prepares its reader on the loop.
        if not self._reviews:
            return
        token = self._interrupt_marker = object()

        def retire_unclaimed():
            if self._interrupt_marker is token and self._pending_follow_up() is None:
                self._clear()

        asyncio.get_running_loop().call_soon(retire_unclaimed)

    def revoke(self):
        self._closed = True
        self.resolvers.clear()
        self._clear()

    async def aclose(self):
        self.revoke()
        await self._service.aclose()
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)


def install(owner, *, domains=()) -> Reviews | None:
    """Called by composition.install. No model startup or background work at import."""
    existing = owner.component("reviews")
    if existing is not None:
        return existing
    limit = resources.deliberation_limit()
    if not settings.deliberation_enabled() or not limit:
        return None
    from .review_input import configured_reasoner

    callback = configured_reasoner(owner)
    if callback is None:
        return None
    host = owner.attach("reviews", Reviews(owner, callback, limit))
    for installer in domains:
        installer(host)
    expression.register(owner, "reviews", host.prepare, priority=100)
    return host


def register(owner, name: str, resolver: Callable[[expression.Turn], Issue | Question | None],
             *, policy: Policy = _DEFAULT):
    """Bind a domain's own explicit question recognizer to this role only."""
    host = owner.component("reviews")
    if host is None:
        return lambda: None
    if not name or not callable(resolver) or name in host.resolvers or not isinstance(policy, Policy):
        raise ValueError("expected unique domain and synchronous resolver")
    binding = _Binding(resolver, policy)
    host.resolvers[name] = binding

    def unregister():
        if host.resolvers.get(name) is binding:
            del host.resolvers[name]
            for item in tuple(host._reviews.values()):
                if binding in item.bindings:
                    host._drop(item, withdraw=False)

    return unregister


def offer(owner, issue, *, source) -> Review | None:
    host = owner.component("reviews") if owner is not None else None
    return host.offer(issue, source=source) if host is not None else None


def propose(owner, issue) -> Review | None:
    host = owner.component("reviews") if owner is not None else None
    return host.offer(issue, source="expression", proposed=True) if host is not None else None
