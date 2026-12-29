"""Optional per-role review branches. Each domain has one readout surface."""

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
from .sessions import Leaf, SessionBusy, SessionError, SessionHandle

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
    allow_drift: Callable[[str, str, object, dict], bool] | None = None
    # A dedicated view owns its selection independently of the current chat turn.
    # The callback receives no payload. Its reader must revalidate the evidence.
    view_changed: Callable[[], None] | None = None

    @property
    def for_chat(self) -> bool:
        return self.view_changed is None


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

    # Preserve a failed view's local response and deduplication until expiry
    # without holding any kernel seats or an inference ticket.
    local_fallback: bool = False


def _current(issue: Issue) -> bool:
    try:
        return issue.remaining() > 0 and issue.current() is True
    except Exception:
        return False


@dataclass(slots=True, eq=False, repr=False)
class _Handoff:
    """One local resolution shared by an early validity check and the reader."""

    turn: expression.Turn | None = None
    match: Issue | Question | None = None
    binding: _Binding | None = None


@dataclass(slots=True, eq=False, repr=False)
class _Subject:
    """A conversation's selection has a shorter lifetime than shared work."""

    issue: Issue
    binding: _Binding | None
    scope: expression.SessionScope
    revision: int
    generation: int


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
        self._subject: _Subject | None = None
        self._closed = False
        self._interrupt_marker = None

    def _follow_up(self, turn):
        from .review_input import follow_up

        item = self.last
        if (item is not None and follow_up(turn.text) and self._selected(turn.revision)
                and self.valid(item)):
            return item
        return None

    def _bridge_transcript(self, turn):
        """A matching transcript can carry the selection across one deferred prepare."""
        subject = self._subject
        if subject is None or turn.revision != subject.revision + 2:
            return
        adapter = self.owner.component("expression")
        pending = adapter.pending_voice if adapter is not None else None
        if (pending is None or not pending.immediately_precedes(turn)
                or not self._selected(pending.revision) or not _current(subject.issue)
                or self.last is None or not self.valid(self.last)):
            return
        # Resolve the superseded input once, without preparing its reader or
        # submitting work. An earlier validity check may already have matched it.
        match, binding = self._resolve(pending)
        issue = match.issue if isinstance(match, Question) else match
        if (issue is not None and (binding is None or binding is subject.binding)
                and subject.issue.matches(issue) and _current(issue)):
            subject.revision = pending.revision

    def _resolve(self, turn):
        handoff = self._interrupt_marker
        if handoff is None:
            return self._match(turn)
        if handoff.turn is turn:
            if handoff.binding is not None and handoff.binding not in self.resolvers.values():
                return None, None
            cached = handoff.match
            issue = cached.issue if isinstance(cached, Question) else cached
            if issue is not None and handoff.binding is None:
                # A generic follow-up borrows the original review, never a new job.
                last = self.last
                if last is None or last.issue is not issue or not self.valid(last):
                    return None, None
            if issue is None or _current(issue):
                return cached, handoff.binding
        # The clock may tick between a queued job's check and voice preparation.
        handoff.turn = turn
        handoff.match, handoff.binding = self._match(turn)
        return handoff.match, handoff.binding

    def _match(self, turn):
        previous = self._follow_up(turn)
        if previous is not None:
            return previous.issue, None
        for binding in tuple(self.resolvers.values()):
            if not binding.policy.for_chat:
                continue
            with suppress(Exception):
                match = binding.resolve(turn)
                if isinstance(match, (Issue, Question)):
                    return match, binding
        return None, None

    def _pending_voice(self):
        adapter = self.owner.component("expression")
        turn = adapter.pending_voice if adapter is not None else None
        return turn if turn is not None and turn.current() and settings.deliberation_enabled() else None

    def _valid_request(self, request: DeliberationRequest) -> bool:
        item = self._reviews.get(request.purpose)
        if item is None or item.serial != request.intent_revision or not self.valid(item):
            return False
        if not item.policy.for_chat or self._interrupt_marker is None:
            return True
        # A queued job may run before the transcript's deferred prepare. Match
        # locally without offering a job or running any expression readers.
        turn = self._pending_voice()
        if turn is None:
            return False
        match, _ = self._resolve(turn)
        # Facts-only questions can keep this job, but never promote it.
        issue = match.issue if isinstance(match, Question) else match
        return isinstance(issue, Issue) and item.issue.matches(issue) and _current(issue) and turn.current()

    def valid(self, item: Review) -> bool:
        return (
            not self._closed and self.owner.current() and settings.deliberation_enabled()
            and item.reload_generation == self.owner.reload_generation
            and (not item.proposed or settings.proposals_enabled())
            and self._reviews.get(item.issue.purpose) is item and _current(item.issue)
            and (item.local_fallback or self.kernel.can_read(self.owner.root, item.domain, revision=1))
            and all(not signal.done() for signal, _ in item.watchers)
        )

    def _watch(self, item, handle, revision):
        signal = self.kernel.watch_revision(handle, revision)

        def changed(_):
            if any(f is signal for f, _ in item.watchers):
                self._drop(item)

        signal.add_done_callback(changed)
        item.watchers.append((signal, changed))

    def _notify_view(self, item):
        if item.policy.view_changed is not None and not self._closed and self.owner.current():
            with suppress(Exception):
                item.policy.view_changed()

    def _drop(self, item, *, withdraw=True):
        if self._reviews.get(item.issue.purpose) is not item:
            return
        del self._reviews[item.issue.purpose]
        if item is self.last:
            self.last = None
        # This cache limits automatic retries. It does not record user preferences.
        if withdraw and item.reload_generation == self.owner.reload_generation:
            self._withdrawn.append((item.issue.purpose, item.issue.key))
        if item.timer is not None:
            item.timer.cancel()
        if not item.local_fallback:
            self._release(item)
        item.status = "stale"
        self._notify_view(item)

    def _release(self, item):
        for signal, callback in item.watchers:
            signal.remove_done_callback(callback)
        item.watchers.clear()
        self._service.cancel(item.request_id)
        for handle in (item.domain, item.reasoning):
            with suppress(SessionError):
                self.kernel.destroy(handle)

    def _expire(self, item):
        if self._reviews.get(item.issue.purpose) is not item:
            return
        delay = item.issue.remaining()
        if delay <= 0:
            # Match expiry discovered by read/offer. A long work interval must not
            # trigger another judgment every TTL. An explicit question may retry.
            self._drop(item)
        else:
            item.timer = asyncio.get_running_loop().call_later(delay, self._expire, item)

    def active(self, purpose: str) -> Review | None:
        """Read or retire a prior review without ever admitting a new one."""
        item = self._reviews.get(purpose)
        if item is not None and not self.valid(item):
            self._drop(item)
            return None
        return item

    def offer(
        self, issue: Issue, *, source: str, proposed: bool = False, raise_on_busy: bool = False,
    ) -> Review | None:
        if (self._closed or not self.owner.current() or not settings.deliberation_enabled()
                or source not in _SOURCES or not isinstance(issue, Issue) or not issue.well_formed()
                or not _current(issue) or (proposed and (
                    source != "expression" or not settings.proposals_enabled()))):
            return None
        explicit = source == "expression" and not proposed
        binding = self.resolvers.get(issue.purpose)
        policy = binding.policy if binding else _DEFAULT
        existing = self.active(issue.purpose)
        if existing is not None and issue.key == existing.issue.key:
            if not existing.issue.matches(issue):
                return None
            # Busy means no inference started. Only a direct request may replace
            # it via the ordinary submission path below, with fresh admission.
            if not (explicit and existing.status == "busy"):
                existing.sources.add(source)
                if explicit:
                    existing.proposed = False
                    self._service.prioritize_pending(existing.request_id)
                if source == "expression" and existing.policy.for_chat:
                    self._select(existing, issue)
                return existing
        # Desk and clock observations can join the user's exact evidence.
        # They cannot start or replace a review for a dedicated view.
        if not explicit and not policy.for_chat:
            return None
        if not explicit and (issue.purpose, issue.key) in self._withdrawn:
            return None
        if existing is not None:
            if proposed:
                return None
            self._drop(existing)
        # A manual shelf request is explicit for inference admission, but
        # its optional display must yield both seats to foreground tools.
        preemptible = proposed or not policy.for_chat
        try:
            domain, reasoning = self.kernel.fork_group(
                self.owner.root, (
                    Leaf(issue.kind, 0 if preemptible else 60, 4096,
                         {"facts": [list(fact) for fact in issue.facts]}),
                    Leaf("deliberation", 0 if preemptible else 40, 8192),
                ),
                permissions=_SHARE, ttl=issue.remaining(), preemptible=preemptible,
            )
        except SessionBusy:
            # Only a refusal before registration proves there was no dispatch.
            if explicit and raise_on_busy:
                raise
            return None
        except SessionError:
            return None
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
            if source == "expression" and policy.for_chat:
                self._select(item, issue)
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
            if not item.policy.for_chat:
                self._release(item)
                item.local_fallback = True
            self._notify_view(item)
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
            self._notify_view(item)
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
            self._select(existing, issue)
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

    def _select(self, item: Review | None, issue: Issue, binding: _Binding | None = None):
        """Keep the subject of one follow-up separate from the shared advice."""
        self.last = item
        binding = binding or self.resolvers.get(issue.purpose)
        self._subject = _Subject(issue, binding, expression.SessionScope(self.owner),
                                 self.owner.input_revision, self.owner.reload_generation)

    def _selected(self, revision: int) -> Issue | None:
        subject = self._subject
        if (subject is not None and revision in (subject.revision, subject.revision + 1)
                and subject.scope.current(self.owner, self.owner.input_revision, subject.generation)
                and (subject.binding is None or subject.binding in self.resolvers.values())
                and settings.deliberation_enabled()):
            return subject.issue
        return None

    def follows(self, fresh: Issue) -> bool:
        """Only freshly resolved evidence can resume a topic after expiry."""
        prior = self._selected(self.owner.input_revision)
        return prior is not None and prior.matches(fresh) and _current(fresh)

    def last_question(self, purpose: str) -> Issue | None:
        """A domain can resolve a short follow-up even if only facts were requested."""
        issue = self._selected(self.owner.input_revision)
        return issue if issue is not None and issue.purpose == purpose and _current(issue) else None

    def _facts_reader(self, turn, issue, binding):
        from .review_input import render

        if (binding is None or binding not in self.resolvers.values()
                or not issue.well_formed() or not _current(issue)):
            self._clear()
            return None
        existing = self._reviews.get(issue.purpose)
        if existing is not None and not (self.valid(existing) and existing.issue.matches(issue)):
            existing = None
        self._clear(keep=existing)
        if existing is not None:
            existing.bindings.add(binding)
        self._select(existing, issue, binding)

        def read():
            if not turn.current() or binding not in self.resolvers.values() or not _current(issue):
                return None
            current = self.last_question(issue.purpose)
            if current is None or not current.matches(issue):
                return None
            return render(issue, None, binding.policy.project)

        return read

    def prepare(self, turn: expression.Turn):
        """Resolve the new input synchronously. Never await a ticket here."""
        from .review_input import render

        # A native observation has no reader. The ordinary input interrupt
        # still retires unclaimed work, without opening a fresh judgment here.
        if not turn.can_read_advice or not turn.current() or not settings.deliberation_enabled():
            return None
        if self._subject and not self._subject.scope.current(self.owner, turn.revision, self._subject.generation):
            from .review_input import follow_up

            self._subject = self.last = None
            if follow_up(turn.text):
                # No selection here. Same-role background work can still be
                # claimed later by a new, explicit question with matching facts.
                self._interrupt_marker = None
                return None
        if turn.source == "text":
            self._bridge_transcript(turn)
            for binding in tuple(self.resolvers.values()):
                if binding.policy.prepare:
                    reader = binding.policy.prepare(self, turn)
                    if reader is not None:
                        return reader
        match, resolved_by = self._resolve(turn)
        if not turn.current():
            return None
        issue = match.issue if isinstance(match, Question) else match
        if not isinstance(issue, Issue):
            self._clear()
            return None
        if isinstance(match, Question) and not match.advice:
            return self._facts_reader(turn, issue, resolved_by)
        self._interrupt_marker = None
        item = self.offer(issue, source="expression")
        self._clear(keep=item)
        if item is None:
            return None
        if resolved_by is not None:
            item.bindings.add(resolved_by)
            if self._subject is not None:
                self._subject.binding = resolved_by

        from main_logic.omni_offline_client._turn_context import AdviceProjection

        def read(available: int):
            if not turn.current() or not self.valid(item):
                return None
            return render(item.issue, self.read(item), item.policy.project,
                          allow_drift=item.policy.allow_drift, available=available)

        return AdviceProjection(read)

    def _clear(self, keep=None):
        if keep is None:
            self._subject = None
        self._interrupt_marker = None
        for item in tuple(self._reviews.values()):
            if item is not keep and (self._closed or item.policy.for_chat):
                self._drop(item)

    def interrupt(self):
        # A readable transcript claims its subject in the deferred prepare.
        # A bare interrupt or a native observation has no such opportunity.
        if not self._reviews and self._subject is None:
            return
        # Keep a possible early match, but retire the previous callback token.
        previous = self._interrupt_marker
        token = self._interrupt_marker = replace(previous) if previous is not None else _Handoff()

        def retire_unclaimed():
            if self._interrupt_marker is token and self._pending_voice() is None:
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
