"""Role-local expression sources. All callbacks are synchronous and non-blocking."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from inspect import iscoroutine, iscoroutinefunction
from typing import Literal
from weakref import ref

from .runtime import RoleRuntime, SessionScope

# A shared Turn also serves foreground readers. Only its action task and
# continuations must recheck the narrower intent lifetime before committing.
_action_guard = ContextVar("role_action_guard", default=None)


@dataclass(frozen=True, slots=True)
class Turn:
    owner: RoleRuntime = field(repr=False)
    text: str = field(repr=False)
    source: Literal["text", "voice"]
    revision: int
    can_read_advice: bool = field(default=True, kw_only=True)
    speech_rotation: tuple[str | None, str] | None = field(default=None, kw_only=True, repr=False)
    input_speech_id: str | None = field(init=False, repr=False, compare=False)
    _scope: SessionScope = field(init=False, repr=False, compare=False)
    _reload_generation: int = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # Text prepares local readers before rotating speech. Its background
        # decision must bind to the same preceding speech, even after rotation.
        object.__setattr__(self, "input_speech_id", getattr(self.owner.manager, "current_speech_id", None))
        object.__setattr__(self, "_reload_generation", self.owner.reload_generation)
        object.__setattr__(self, "_scope", SessionScope(self.owner))

    @contextmanager
    def guard_action(self, live: Callable[[], bool]):
        # A child task may outlive the action. Do not retain the task, owner or
        # transcript in its context, and fail closed after the guard is gone.
        token = _action_guard.set((self._scope, ref(live)))
        try:
            yield
        finally:
            _action_guard.reset(token)

    def current(self) -> bool:
        return self._current(_action_guard.get())

    def bind_current(self) -> Callable[[], bool]:
        """Keep this action's weak guard when work is queued on an older task."""
        guard = _action_guard.get()
        return lambda: self._current(guard)

    def _current(self, guard) -> bool:
        if guard is not None and guard[0] is self._scope:
            live = guard[1]()
            if live is None or not live():
                return False
        return self._scope.current(self.owner, self.revision, self._reload_generation)

    def immediately_precedes(self, turn: Turn) -> bool:
        """Check adjacency without making the older turn's readers current."""
        return (self.owner is turn.owner and self.revision + 1 == turn.revision
                and self._scope.current(self.owner, turn.revision, self._reload_generation))


Reader = Callable[[], str | None]
Prepare = Callable[[Turn], Reader | None]


@dataclass(frozen=True, slots=True)
class _Source:
    priority: int
    prepare: Prepare
    background: bool


_LIVE_BYTES = 1536
_LENGTH = {
    "brief": "one sentence unless asked for more",
    "natural": "natural unless asked otherwise",
    "expanded": "add detail unless asked otherwise",
}


@dataclass(slots=True)
class _Prepared:
    turn: Turn
    sources: dict[str, _Source]
    readers: list[tuple[str, _Source, Reader]]

    def _lines(self, background: bool, available: int):
        from main_logic.omni_offline_client._turn_context import AdviceProjection

        for name, entry, read in self.readers:
            if entry.background != background or self.sources.get(name) is not entry:
                continue
            if not self.turn.current():
                return
            try:
                line = read.project(available) if isinstance(read, AdviceProjection) else read()
                if iscoroutine(line):
                    line.close()
                elif isinstance(line, str) and line.strip() and len(line.encode("utf-8")) <= available:
                    if self.turn.current() and self.sources.get(name) is entry:
                        yield line
            except Exception:
                continue

    def __call__(self) -> str | None:
        """Domain callers inspect the original, unwrapped fact."""
        return next(self._lines(False, _LIVE_BYTES), None) or next(self._lines(True, _LIVE_BYTES), None)

    def project(self, available: int) -> str | None:
        """A standing preference can accompany a topic, never displace it."""
        if available <= 0:
            return None
        topic = next(self._lines(False, available), None)
        if topic is not None and len(topic.encode("utf-8")) >= available:
            return topic
        for raw in self._lines(True, _LIVE_BYTES):
            try:
                state = json.loads(raw)
                if not isinstance(state, dict) or not state:
                    continue
                length = state.pop("length", None)
                preference = _LENGTH.get(length) if isinstance(length, str) else None
                candidate = topic
                if topic is None and state:
                    observation = json.dumps({"role_observation": state}, ensure_ascii=False, separators=(",", ":"))
                    if len(observation.encode("utf-8")) <= available:
                        candidate = observation
                if preference:
                    style = json.dumps({"reply_length": length, "prefer": preference}, separators=(",", ":"))
                    combined = f"{candidate}\n{style}" if candidate else style
                    if len(combined.encode("utf-8")) <= available:
                        candidate = combined
            except (ValueError, RecursionError):
                # Escaped lone surrogates can parse but fail UTF-8 encoding (also a ValueError).
                continue
            if candidate != topic:
                topic = candidate
                break
        return topic if self.turn.current() else None


class Expression:
    """One registry per runtime. Captured readers expire on unregister or interruption."""

    def __init__(self):
        self.sources: dict[str, _Source] = {}
        self.pending_voice: Turn | None = None
        self.intent_revision = -1
        self.last_receipt = None
        self.intent_task: asyncio.Task | None = None
        self.intent_session = None

    def interrupt(self) -> None:
        if self.intent_task is not None:
            self.intent_task.cancel()
            self.intent_task = self.intent_session = None

    def session_ended(self, session) -> None:
        self.last_receipt = None
        if self.intent_session is session:
            self.interrupt()

    def revoke(self) -> None:
        self.interrupt()
        self.last_receipt = None
        self.pending_voice = None
        self.sources.clear()

    def prepare(self, turn: Turn, pending: _Prepared | None = None) -> Reader | None:
        readers = []
        for name, entry in sorted(self.sources.items(), key=lambda pair: -pair[1].priority):
            if not turn.current():
                return None
            if self.sources.get(name) is not entry:
                continue
            try:
                read = entry.prepare(turn)
                if iscoroutine(read):
                    read.close()
                elif callable(read) and not iscoroutinefunction(read):
                    readers.append((name, entry, read))
            except Exception:
                # A faulty optional source must not interrupt the user's reply.
                continue
        if not readers:
            return None
        if pending is None:
            return _Prepared(turn, self.sources, readers)
        pending.readers = readers
        return pending


def install(owner: RoleRuntime) -> Expression:
    """Called by the runtime composition root before its optional domains."""
    active = owner.component("expression")
    if active is None:
        active = owner.attach("expression", Expression())
    return active


def register(
    owner: RoleRuntime, name: str, prepare: Prepare, *, priority: int = 0, background: bool = False,
) -> Callable[[], None]:
    """Register once per role. Equal priorities preserve installation order."""
    if not name or not callable(prepare) or iscoroutinefunction(prepare):
        raise ValueError("Expression sources require a name and a synchronous factory")
    sources = install(owner).sources
    if name in sources:
        raise ValueError(f"Duplicate expression source: {name}")
    entry = _Source(priority, prepare, background)
    sources[name] = entry

    def unregister() -> None:
        if sources.get(name) is entry:
            del sources[name]

    return unregister


def prepare_input(
    owner: RoleRuntime | None, text: str, source: Literal["text", "voice"],
) -> tuple[Turn | None, Reader | None]:
    """Keep the accepted input even when no local source recognized the words."""
    if owner is None or not text.strip() or not owner.current():
        return None, None
    expression = owner.component("expression")
    if expression is None:
        return None, None
    turn = Turn(owner, text, source, owner.input_revision)
    return turn, expression.prepare(turn)


def begin(owner: RoleRuntime | None, text: str, source: Literal["text", "voice"]) -> Reader | None:
    """Capture prepared facts once per accepted input. Re-read on every request."""
    return prepare_input(owner, text, source)[1]


def capture_voice_input(
    manager, *, on_role_advice: Callable[[Reader], None] | None = None,
    speech_rotation: tuple[str | None, str] | None = None,
) -> Callable[[str], Turn | None] | None:
    """Bind the input before transcript processing can yield to a newer session."""
    owner = getattr(manager, "_role_runtime", None)
    if owner is None or not owner.current():
        return None
    scope = SessionScope(owner)
    revision = owner.input_revision
    generation = owner.reload_generation

    def accept(text: str) -> Turn | None:
        if scope.current(owner, revision, generation):
            return observe_voice(manager, text, on_role_advice=on_role_advice, speech_rotation=speech_rotation)
        return None

    return accept


def observe_voice(
    manager, text: str, *, on_role_advice: Callable[[Reader], None] | None = None,
    speech_rotation: tuple[str | None, str] | None = None,
) -> Turn | None:
    """Notify local observers without delaying the transcript or starting a turn."""
    from .runtime import interrupt

    owner = manager._role_runtime
    if not owner.current():
        return None
    session = getattr(manager, "session", None)
    interrupt(manager, scoped_transcript=getattr(session, "delivering_scoped_transcript", False) is True)
    expression = owner.component("expression")
    if expression is not None and expression.sources:
        turn = Turn(owner, text, "voice", owner.input_revision, can_read_advice=on_role_advice is not None,
                    speech_rotation=speech_rotation)
        # Bind this turn now. The reader remains empty until the next tick.
        pending = _Prepared(turn, expression.sources, []) if on_role_advice is not None else None
        # Keep the current subject alive through deferred preparation for the
        # semantic observer too. This does not give native audio a prompt reader.
        from . import settings

        expression.pending_voice = turn if pending is not None or settings.intent_enabled() else None

        def prepare():
            try:
                expression.prepare(turn, pending)
            finally:
                if expression.pending_voice is turn:
                    expression.pending_voice = None

        asyncio.get_running_loop().call_soon(prepare)
        if pending is not None and on_role_advice is not None:
            on_role_advice(pending)
        return turn
    return None


def with_advice(turn_context, reader: Reader | None):
    """Keep the reader live so each request can budget against its current recall."""
    if reader is None:
        return turn_context
    from main_logic.omni_offline_client import TurnContext
    from main_logic.omni_offline_client._turn_context import AdviceProjection

    context = turn_context if turn_context is not None else TurnContext()
    if not isinstance(reader, _Prepared):
        return replace(context, read_advice=reader)
    updated = replace(
        context,
        advice_locale=getattr(reader.turn.owner.manager, "user_language", None),
        read_advice=AdviceProjection(reader.project),
    )
    return updated if updated.advice_room() > 0 else turn_context


def attach(kwargs: dict, read: Reader) -> None:
    """Add this turn's reader without altering recall data or provider arguments."""
    context = kwargs.get("turn_context")
    updated = with_advice(context, read)
    if updated is context:
        return
    if isinstance(read, _Prepared):
        for name, _, reader in read.readers:
            if name == "reviews" and (signal := getattr(reader, "proposal", None)) is not None:
                updated = replace(updated, proposal=signal)
                break
    kwargs["turn_context"] = updated
