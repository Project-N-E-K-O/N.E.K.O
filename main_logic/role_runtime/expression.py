"""Role-local expression sources. All callbacks are synchronous and non-blocking."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from inspect import iscoroutine, iscoroutinefunction
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .runtime import RoleRuntime


@dataclass(frozen=True, slots=True)
class Turn:
    owner: RoleRuntime = field(repr=False)
    text: str = field(repr=False)
    source: Literal["text", "voice"]
    revision: int

    def current(self) -> bool:
        return self.owner.current() and self.owner.input_revision == self.revision


Reader = Callable[[], str | None]
Prepare = Callable[[Turn], Reader | None]


@dataclass(frozen=True, slots=True)
class _Source:
    priority: int
    prepare: Prepare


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

        def ready() -> str | None:
            for name, entry, read in readers:
                if not turn.current():
                    return None
                if self.sources.get(name) is not entry:
                    continue
                try:
                    line = read()
                    if iscoroutine(line):
                        line.close()
                    elif isinstance(line, str) and line.strip() and len(line.encode("utf-8")) <= 1536:
                        if turn.current() and self.sources.get(name) is entry:
                            return line
                except Exception:
                    continue
            return None

        return ready


def install(owner: RoleRuntime) -> Expression:
    """Called by the runtime composition root before its optional domains."""
    active = owner.component("expression")
    if active is None:
        active = owner.attach("expression", Expression())
    return active


def register(owner: RoleRuntime, name: str, prepare: Prepare, *, priority: int = 0) -> Callable[[], None]:
    """Register once per role. Equal priorities preserve installation order."""
    if not name or not callable(prepare) or iscoroutinefunction(prepare):
        raise ValueError("Expression sources require a name and a synchronous factory")
    sources = install(owner).sources
    if name in sources:
        raise ValueError(f"Duplicate expression source: {name}")
    entry = _Source(priority, prepare)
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
    kwargs["turn_context"] = replace(context, read_advice=read)
