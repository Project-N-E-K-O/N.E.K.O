# -- coding: utf-8 --
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Passive turn context in the offline client's request view.

A typed reply may carry two extra user-role messages that the saved history
never holds (``config.turn_context_settings``):

* the **ephemeral** block (corpus material, memories) is this turn's
  ``_instruction``: every request of the turn carries it, the next turn's
  requests do not;
* the **resident** block (knowledge) is kept beside the history, tied to the
  user message it answered. Every later request of the session splices it
  back in right after that message, so the session's request prefix stays
  the same from one turn to the next. It goes when that message leaves the
  history (a wipe, a discarded turn) or the session is replaced.

A resident block becomes resident only once the provider answered the turn
that carried it; until then it belongs to that turn alone.

A reply may also offer **context tools** (``ContextTool``): read-only tools the
session's ``context_tools_provider`` hands out at the start of each reply, next
to the registered tools. They are fixed for the whole reply, answered in
process, and their results are replaced with an expiry receipt when the reply
ends, so the evidence never becomes later turns' context.
"""

from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence

from config.turn_context_settings import (
    TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS,
    TURN_CONTEXT_MEMORY_COOLDOWN_TURNS,
    TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS,
)

from ._shared import SystemMessage, logger


# Internal metadata key marking a turn-context message. ``metadata`` never
# reaches a provider; the request view reads the mark to tell these synthetic
# user-role messages from what the user really said.
TURN_CONTEXT_MARK = "turn_context"


# What a context tool's result reads once its reply has ended.
CONTEXT_TOOL_EXPIRED = '{"status": "context_expired"}'


@dataclass(frozen=True)
class ContextTool:
    """A read-only tool offered for one reply: its ``ToolDefinition`` and a
    synchronous ``read()`` returning the tool's JSON-able output."""

    definition: Any
    read: Callable[[], Any]


@dataclass(eq=False)
class _ContextToolTurn:
    client: Any
    generation: int
    tools: tuple
    results: list = field(default_factory=list)
    closed: bool = False


# The reply (one stream_text / prompt_ephemeral call) the running task serves.
_context_tool_turn: contextvars.ContextVar[Optional[_ContextToolTurn]] = contextvars.ContextVar(
    "neko_context_tool_turn", default=None,
)


def is_turn_context_message(message) -> bool:
    metadata = getattr(message, "metadata", None)
    return isinstance(metadata, dict) and bool(metadata.get(TURN_CONTEXT_MARK))


@dataclass(frozen=True)
class TurnContext:
    """What one reply carries besides its history.

    ``resident`` stays in the session's requests after this turn (knowledge),
    ``ephemeral`` rides this turn's requests only (corpus, memories). Either
    may be ``None``. ``resident_ids`` name what ``resident`` holds, so later
    turns do not send it again while the model still sees it. ``memory_ids``
    name passively injected memories so settled turns place them on a sliding
    cooldown without affecting explicit ``recall_memory`` calls.
    """

    resident: Any = None
    resident_ids: tuple[str, ...] = ()
    resident_tokens: int = 0
    ephemeral: Any = None
    memory_ids: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return self.resident is None and self.ephemeral is None


@dataclass(eq=False)
class _ResidentEntry:
    anchor: Any
    message: Any
    ids: tuple[str, ...]
    tokens: int
    delivered: bool = False


@dataclass(eq=False)
class _MemoryCooldownEntry:
    anchor: Any
    ids: tuple[str, ...]
    settled_turn: int


@dataclass(eq=False)
class _RecalledMemoryEntry:
    anchor: Any
    ids: tuple[str, ...]


class _TurnContextMixin:
    # ---- context tools (one reply each) ----
    def _open_context_tool_turn(self, generation: int) -> _ContextToolTurn:
        """Take this reply's context tools from the provider; called once the
        reply's generation began, in the task that runs the reply."""
        provider = getattr(self, "context_tools_provider", None)
        tools: tuple = ()
        if callable(provider):
            try:
                tools = tuple(provider() or ())
            except Exception as e:
                logger.warning("context tools provider failed (ignored): %s", e)
        turn = _ContextToolTurn(self, generation, tools)
        _context_tool_turn.set(turn)
        return turn

    def _close_context_tool_turn(self, turn: Optional[_ContextToolTurn]) -> None:
        """Expire every result the reply's context tools produced."""
        if turn is None or turn.closed:
            return
        turn.closed = True
        for message in turn.results:
            message["content"] = CONTEXT_TOOL_EXPIRED
        turn.results.clear()
        if _context_tool_turn.get() is turn:
            _context_tool_turn.set(None)

    def _context_tools(self) -> tuple:
        """The running reply's context tools; () outside a live reply."""
        turn = _context_tool_turn.get()
        if (
            turn is None
            or turn.closed
            or turn.client is not self
            or turn.generation != getattr(self, "_active_response_generation", None)
        ):
            return ()
        registered = {
            getattr(tool, "name", None) for tool in self._registered_request_tools()
        }
        return tuple(tool for tool in turn.tools if tool.definition.name not in registered)

    def _registered_request_tools(self) -> list:
        """Registered tools a request may carry: only with a handler bound."""
        if getattr(self, "on_tool_call", None) is None:
            return []
        return list(getattr(self, "_tool_definitions", None) or ())

    def _request_tool_definitions(self) -> list:
        """Every tool definition the current request carries."""
        return [
            *self._registered_request_tools(),
            *(tool.definition for tool in self._context_tools()),
        ]

    def _context_tool_named(self, name) -> Optional[ContextTool]:
        return next((tool for tool in self._context_tools() if tool.definition.name == name), None)

    def _record_context_tool_result(self, tool_result_message: dict) -> None:
        turn = _context_tool_turn.get()
        if turn is not None and turn.client is self and not turn.closed:
            turn.results.append(tool_result_message)
        else:
            # No reply owns it: never leave the evidence behind.
            tool_result_message["content"] = CONTEXT_TOOL_EXPIRED

    def _resident_entries(self) -> list:
        entries = getattr(self, "_resident_turn_context", None)
        if entries is None:
            entries = []
            self._resident_turn_context = entries
        return entries

    def _memory_cooldown_entries(self) -> list:
        entries = getattr(self, "_memory_turn_context", None)
        if entries is None:
            entries = []
            self._memory_turn_context = entries
        return entries

    def _recalled_memory_entries(self) -> list:
        entries = getattr(self, "_recalled_memory_context", None)
        if entries is None:
            entries = []
            self._recalled_memory_context = entries
        return entries

    def _history_snapshot(self) -> Sequence:
        return getattr(self, "_conversation_history", None) or ()

    def _live_resident_entries(self) -> list:
        """Entries whose anchor is still in the history; the rest are dropped."""
        entries = self._resident_entries()
        if not entries:
            return entries
        present = {id(message) for message in self._history_snapshot()}
        live = [entry for entry in entries if id(entry.anchor) in present]
        if len(live) != len(entries):
            entries[:] = live
        return entries

    def _live_memory_cooldown_entries(self) -> list:
        """Passive memory cooldown entries still anchored in history and active."""
        entries = self._memory_cooldown_entries()
        if not entries:
            return entries
        present = {id(message) for message in self._history_snapshot()}
        settled_turns = int(getattr(self, "_turn_context_settled_turns", 0) or 0)
        cooldown = max(0, int(TURN_CONTEXT_MEMORY_COOLDOWN_TURNS))
        live = [
            entry for entry in entries
            if id(entry.anchor) in present
            and (settled_turns - entry.settled_turn) < cooldown
        ]
        if len(live) != len(entries):
            entries[:] = live
        return entries

    def _live_recalled_memory_entries(self) -> list:
        """Active recall exclusions whose anchor is still in the history."""
        entries = self._recalled_memory_entries()
        if not entries:
            return entries
        history = self._history_snapshot()
        present = {id(message) for message in history}
        live = [
            entry for entry in entries
            if entry.anchor is not None and id(entry.anchor) in present
        ]
        if len(live) != len(entries):
            entries[:] = live
        return entries

    def resident_turn_context_ids(self) -> list[str]:
        """Ids of the resident blocks the session's requests still carry.

        Only delivered blocks count: one still waiting on its turn's provider
        answer may be dropped when a newer message supersedes that turn, and
        the newer turn must then be free to bring the same card in.
        """
        ids: list[str] = []
        for entry in self._live_resident_entries():
            if entry.delivered:
                ids.extend(entry.ids)
        return ids

    def excluded_turn_context_memory_ids(self) -> list[str]:
        """Memory ids excluded from passive turn context for the next turn.

        Prioritizes passively injected memories still within their sliding
        cooldown window (bounded and most immediately relevant to the next
        turn), then fills the remaining budget up to
        ``TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS`` with explicitly recalled
        memories from this session's current history (newest first).
        """
        ordered: list[str] = []
        seen: set[str] = set()
        cap = max(0, int(TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS))
        if cap == 0:
            return ordered
        for entry in reversed(self._live_memory_cooldown_entries()):
            for memory_id in entry.ids:
                if memory_id and memory_id not in seen:
                    seen.add(memory_id)
                    ordered.append(memory_id)
                    if len(ordered) >= cap:
                        return ordered
        for entry in reversed(self._live_recalled_memory_entries()):
            for memory_id in entry.ids:
                if memory_id and memory_id not in seen:
                    seen.add(memory_id)
                    ordered.append(memory_id)
                    if len(ordered) >= cap:
                        return ordered
        return ordered

    def _settle_memory_turn_context(
        self, anchor, memory_ids: Iterable[str], *, delivered: bool,
    ) -> None:
        """Advance the passive cooldown clock once a reply actually reaches the
        provider, and record any passive memories delivered on that turn."""
        if not delivered:
            return
        settled = int(getattr(self, "_turn_context_settled_turns", 0) or 0) + 1
        self._turn_context_settled_turns = settled
        # Prune expired entries first so long sessions keep bounded state.
        self._live_memory_cooldown_entries()
        cleaned = tuple(
            dict.fromkeys(
                mid.strip() for mid in (memory_ids or ())
                if isinstance(mid, str) and mid.strip()
            )
        )
        if not cleaned or anchor is None:
            return
        if int(TURN_CONTEXT_MEMORY_COOLDOWN_TURNS) <= 0:
            return
        self._memory_cooldown_entries().append(
            _MemoryCooldownEntry(anchor=anchor, ids=cleaned, settled_turn=settled)
        )

    def record_recalled_memory_ids(
        self, memory_ids: Iterable[str], *, anchor: Any = None,
    ) -> None:
        """Exclude explicitly recalled memories from passive re-injection for
        the remainder of this session's current history.

        ``anchor``, when supplied, binds the exclusion to the persisted
        tool-result message in ``_conversation_history``; entries without an
        anchor present in current history are ignored so nonpersistent turns
        cannot pollute live session exclusions.
        """
        cleaned = tuple(
            dict.fromkeys(
                mid.strip() for mid in (memory_ids or ())
                if isinstance(mid, str) and mid.strip()
            )
        )
        if not cleaned:
            return
        history = self._history_snapshot()
        if anchor is None:
            anchor = next(
                (msg for msg in reversed(history) if not isinstance(msg, SystemMessage)),
                None,
            )
        if anchor is None or not any(msg is anchor for msg in history):
            return
        self._recalled_memory_entries().append(
            _RecalledMemoryEntry(anchor=anchor, ids=cleaned)
        )

    def _register_resident_context(self, anchor, context: Optional[TurnContext]):
        """Tie ``context.resident`` to ``anchor`` for this turn; None when it
        has none. It is spliced into this turn's requests at once and kept
        for later turns only by ``_settle_resident_context(delivered=True)``.
        """
        if context is None or context.resident is None or anchor is None:
            return None
        _mark(context.resident, "resident")
        entry = _ResidentEntry(
            anchor=anchor,
            message=context.resident,
            ids=tuple(context.resident_ids),
            tokens=max(0, int(context.resident_tokens or 0)),
        )
        self._resident_entries().append(entry)
        return entry

    def _settle_resident_context(self, entry, *, delivered: bool) -> None:
        """Keep ``entry`` for later turns, or drop it when its turn never
        reached the provider."""
        if entry is None:
            return
        entries = self._resident_entries()
        if not delivered:
            entries[:] = [item for item in entries if item is not entry]
            return
        if entry.delivered:
            return
        others = [
            item for item in self._live_resident_entries()
            if item.delivered and item is not entry
        ]
        carried = {card_id for item in others for card_id in item.ids}
        if entry.ids and set(entry.ids) <= carried:
            # Another turn's block with the same cards was delivered while
            # this one's lookup ran: one copy is enough.
            entries[:] = [item for item in entries if item is not entry]
            return
        if entry.ids:
            # An earlier block whose cards this one all carries again goes
            # (its prefix changes once); the newer one holds them all.
            covered = [item for item in others if item.ids and set(item.ids) <= set(entry.ids)]
            if covered:
                entries[:] = [item for item in entries if all(item is not drop for drop in covered)]
        entry.delivered = True
        self._trim_resident_context(keep=entry)

    def _trim_resident_context(self, *, keep=None) -> None:
        """Drop the oldest delivered blocks while the session's resident
        knowledge is over its budget. ``keep`` (the block just delivered) is
        never dropped, even alone over budget."""
        entries = self._live_resident_entries()
        total = sum(entry.tokens for entry in entries if entry.delivered)
        dropped = 0
        while total > TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS:
            victim = next(
                (entry for entry in entries if entry.delivered and entry is not keep),
                None,
            )
            if victim is None:
                break
            entries.remove(victim)
            total -= victim.tokens
            dropped += 1
        if dropped:
            logger.info(
                "OmniOfflineClient: resident turn context over budget, dropped %d oldest block(s)",
                dropped,
            )

    def _turn_context_message_ids(self, instruction=None) -> set[int]:
        """Identities of the synthetic context messages a request view holds."""
        ids = {id(entry.message) for entry in self._resident_entries()}
        if instruction is not None and is_turn_context_message(instruction):
            ids.add(id(instruction))
        return ids

    def _rebind_resident_anchor(self, old, new) -> None:
        """A history message was replaced by a copy: its blocks and memory
        exclusions follow it."""
        if old is new:
            return
        for entry in self._resident_entries():
            if entry.anchor is old:
                entry.anchor = new
        for entry in self._memory_cooldown_entries():
            if entry.anchor is old:
                entry.anchor = new
        for entry in self._recalled_memory_entries():
            if entry.anchor is old:
                entry.anchor = new

    def _clear_turn_context_memory_state(self) -> None:
        """Drop session memory cooldowns and active recall exclusions."""
        self._memory_cooldown_entries().clear()
        self._recalled_memory_entries().clear()
        self._turn_context_settled_turns = 0

    def _with_resident_context(self, messages: Sequence) -> Sequence:
        """``messages`` with each resident block right after its anchor;
        ``messages`` itself when there is none to splice."""
        entries = self._resident_entries()
        if not entries:
            return messages
        by_anchor: dict[int, list] = {}
        for entry in entries:
            by_anchor.setdefault(id(entry.anchor), []).append(entry.message)
        if not any(id(message) in by_anchor for message in messages):
            return messages
        spliced: list = []
        for message in messages:
            spliced.append(message)
            spliced.extend(by_anchor.get(id(message), ()))
        return spliced


def _mark(message, kind: str) -> None:
    metadata = getattr(message, "metadata", None)
    if isinstance(metadata, dict):
        metadata.setdefault(TURN_CONTEXT_MARK, kind)
