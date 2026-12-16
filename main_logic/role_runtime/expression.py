"""Role-local expression sources. All callbacks are synchronous and non-blocking."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial
from inspect import iscoroutine, iscoroutinefunction
from typing import TYPE_CHECKING, Literal
from weakref import ref

if TYPE_CHECKING:
    from .runtime import RoleRuntime


@dataclass(frozen=True, slots=True)
class Turn:
    owner: RoleRuntime = field(repr=False)
    text: str = field(repr=False)
    source: Literal["text", "voice"]
    revision: int
    _session: object = field(init=False, repr=False, compare=False)
    _reload_generation: int = field(init=False, repr=False)

    def __post_init__(self) -> None:
        # A role outlives a chat session. Pending work must not keep a retired
        # client alive or deliver its facts to the next client.
        manager = self.owner.manager
        # A reload can finish between callbacks without replacing the session.
        object.__setattr__(self, "_reload_generation", getattr(manager, "_reload_generation", 0))
        session = getattr(manager, "session", None)
        if session is not None:
            try:
                session = ref(session)
            except TypeError:
                # A minimal local stand-in may not support weak references.
                pass
        object.__setattr__(self, "_session", session)

    def current(self) -> bool:
        if not self.owner.current() or self.owner.input_revision != self.revision:
            return False
        manager = self.owner.manager
        if self._reload_generation != getattr(manager, "_reload_generation", 0):
            return False
        active = getattr(manager, "session", None)
        if isinstance(self._session, ref):
            return active is not None and self._session() is active
        return self._session is active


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
        for name, entry, read in self.readers:
            if entry.background != background or self.sources.get(name) is not entry:
                continue
            if not self.turn.current():
                return
            try:
                line = read()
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
            except (ValueError, RecursionError):
                continue
            if not isinstance(state, dict) or not state:
                continue
            length = state.pop("length", None)
            preference = _LENGTH.get(length) if isinstance(length, str) else None
            if not state and not preference:
                continue
            if topic is None and state:
                observation = json.dumps({"role_observation": state}, ensure_ascii=False, separators=(",", ":"))
                if len(observation.encode("utf-8")) <= available:
                    topic = observation
            if preference:
                style = json.dumps({"reply_length": length, "prefer": preference}, separators=(",", ":"))
                combined = f"{topic}\n{style}" if topic else style
                if len(combined.encode("utf-8")) <= available:
                    topic = combined
            break
        return topic if self.turn.current() else None


class Expression:
    """One registry per runtime. Captured readers expire on unregister or interruption."""

    def __init__(self):
        self.sources: dict[str, _Source] = {}

    def revoke(self) -> None:
        self.sources.clear()

    def prepare(self, turn: Turn) -> Reader | None:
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
        return _Prepared(turn, self.sources, readers)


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


def begin(owner: RoleRuntime | None, text: str, source: Literal["text", "voice"]) -> Reader | None:
    """Capture prepared facts once per accepted input. Re-read on every request."""
    if owner is None or not text.strip() or not owner.current():
        return None
    expression = owner.component("expression")
    if expression is None:
        return None
    return expression.prepare(Turn(owner, text, source, owner.input_revision))


def observe_voice(manager, text: str) -> None:
    """A final transcript invalidates prior advice. Native audio never waits for a reader."""
    from .runtime import interrupt

    owner = manager._role_runtime
    if not owner.current():
        return
    interrupt(manager)
    expression = owner.component("expression")
    if expression is not None and expression.sources:
        turn = Turn(owner, text, "voice", owner.input_revision)
        # Capture the revision now. A newer input before the next loop tick
        # makes this observation stale. No user turn or provider update is sent.
        asyncio.get_running_loop().call_soon(expression.prepare, turn)


def attach(kwargs: dict, read: Reader) -> None:
    """Add this turn's reader without altering recall data or provider arguments."""
    from main_logic.omni_offline_client import TurnContext

    context = kwargs.get("turn_context") or TurnContext()
    if isinstance(read, _Prepared):
        base = getattr(context.ephemeral, "content", "")
        resident = getattr(context.resident, "content", "")
        if not isinstance(base, str) or not isinstance(resident, str):
            return
        try:
            room = 6144 - len(base.encode("utf-8")) - len(resident.encode("utf-8")) - bool(base)
        except UnicodeEncodeError:
            return
        if room <= 0:
            return
        read = partial(read.project, min(_LIVE_BYTES, room))
    kwargs["turn_context"] = replace(context, read_advice=read)
