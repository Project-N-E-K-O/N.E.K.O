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
  history (a wipe, a discarded turn), the session is replaced or permission
  to use its knowledge is revoked.

A resident block becomes resident only once the provider answered the turn
that carried it; until then it belongs to that turn alone.

An ephemeral message may end with the **task note** (``TurnContext.task_note``):
how to act on what the user just said. It is there with or without material
to look up, and rides this turn's requests only.

A task she agreed to out loud but did not hand over is filed for her by the
post-turn check. ``record_filed_task`` then shows her that reply with the call
in it and its receipt after it, again in the request view only
(``_with_filed_tasks``): the saved history keeps the plain reply. She does in
the next turns what she sees herself do in the earlier ones, so a promise left
without its call is followed by more of them.

A tool result may be evidence for one reply only (``ToolResult.
expires_with_reply``, e.g. the toolkit's ``music.status``). The reply records
such results and replaces them with an expiry receipt when it ends, so the
evidence never becomes later turns' context.
"""

from __future__ import annotations

import contextvars
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional, Sequence
from uuid import uuid4

from config.turn_context_settings import (
    TURN_CONTEXT_MAX_EXCLUDE_MEMORY_IDS,
    TURN_CONTEXT_MEMORY_COOLDOWN_TURNS,
    TURN_CONTEXT_RESIDENT_KNOWLEDGE_MAX_TOKENS,
)

from utils.llm_client.genai_support import composed_tool_call_extra_content

from ._shared import AIMessage, HumanMessage, SystemMessage, logger


# Internal metadata key marking a turn-context message. ``metadata`` never
# reaches a provider; the request view reads the mark to tell these synthetic
# user-role messages from what the user really said.
TURN_CONTEXT_MARK = "turn_context"


# What a reply-scoped tool result reads once its reply has ended.
CONTEXT_TOOL_EXPIRED = '{"status": "context_expired"}'


@dataclass(eq=False)
class _ContextToolTurn:
    client: Any
    generation: int
    results: list = field(default_factory=list)
    closed: bool = False
    # Object identities, never reusable call IDs. Neither field is serialized.
    unconfirmed_screen: tuple[dict, dict] | None = None
    screen_notice_used: bool = False


@dataclass
class ScreenNoticeProjection:
    """One request's notice. Local assembly failures leave it for the fallback."""

    turn: _ContextToolTurn | None = None
    projected: bool = False

    @property
    def receipt(self) -> dict | None:
        if self.turn is not None and self.turn.unconfirmed_screen:
            return self.turn.unconfirmed_screen[1]
        return None

    def commit(self) -> None:
        if self.projected and self.turn is not None:
            self.turn.screen_notice_used = True
            self.turn = None


# The reply (one stream_text / prompt_ephemeral call) the running task serves.
_context_tool_turn: contextvars.ContextVar[Optional[_ContextToolTurn]] = contextvars.ContextVar(
    "neko_context_tool_turn", default=None,
)


def is_turn_context_message(message) -> bool:
    metadata = getattr(message, "metadata", None)
    return isinstance(metadata, dict) and bool(metadata.get(TURN_CONTEXT_MARK))


_ADVICE_BYTES = 1536
_CONTEXT_BYTES = 6144


@dataclass(frozen=True)
class CardProjection:
    """One turn's card. Builders preview it until the first response or uncertain delivery."""

    preview: Callable[[int], str]
    consume: Callable[[], None]
    cache_guard: Callable[[], Callable[[], bool] | None]

    @staticmethod
    def can_retry_refusal(exc: BaseException) -> bool:
        """Only for a classified tool refusal before any chunk, never a timeout or 5xx."""
        status = (getattr(exc, "status_code", None)
                  or getattr(getattr(exc, "response", None), "status_code", None)
                  or getattr(exc, "code", None))
        return status in (400, 422)

    def __call__(self, room: int) -> str:
        text = self.preview(room)
        self.consume()
        return text


@dataclass(frozen=True)
class AdviceProjection:
    """Read the best complete local facts that fit the current request."""

    project: Callable[[int], str | None]

    def __call__(self) -> str | None:
        return self.project(_ADVICE_BYTES)


def _advice_envelope(base: str, locale: str | None, *, card_only: bool = False) -> tuple[str, str]:
    """Return the text around advice, keeping the original recall intact."""
    from config.prompts.prompts_sys import _loc, normalize_sys_prompt_locale
    from config.prompts.prompts_turn_context import (
        TURN_CONTEXT_CARD_NOTE,
        TURN_CONTEXT_ROLE_HEADER,
        TURN_CONTEXT_TURN_BEGIN,
        TURN_CONTEXT_TURN_CLOSING,
        TURN_CONTEXT_TURN_END,
        TURN_CONTEXT_TURN_NOTE,
    )

    for lang, begin in TURN_CONTEXT_TURN_BEGIN.items():
        if not base.startswith(begin + "\n"):
            continue
        opening = f"{begin}\n{_loc(TURN_CONTEXT_TURN_NOTE, lang)}\n"
        closing = f"\n{_loc(TURN_CONTEXT_TURN_END, lang)}\n{_loc(TURN_CONTEXT_TURN_CLOSING, lang)}"
        if base.startswith(opening) and base.endswith(closing):
            return opening + _loc(TURN_CONTEXT_ROLE_HEADER, lang) + "\n", "\n" + base[len(opening):]

    lang = normalize_sys_prompt_locale(locale)
    note = (_loc(TURN_CONTEXT_CARD_NOTE, lang) if card_only else
            _loc(TURN_CONTEXT_TURN_NOTE, lang) + "\n" + _loc(TURN_CONTEXT_ROLE_HEADER, lang))
    before = _loc(TURN_CONTEXT_TURN_BEGIN, lang) + "\n" + note + "\n"
    after = f"\n{_loc(TURN_CONTEXT_TURN_END, lang)}\n{_loc(TURN_CONTEXT_TURN_CLOSING, lang)}"
    return before, after + ("\n" + base if base else "")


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
    resident_valid: Callable[[], bool] | None = None

    # Local projection, revalidated for each request and never committed to history.
    read_advice: Callable[[], str | None] | None = field(default=None, kw_only=True, repr=False)
    advice_locale: str | None = field(default=None, kw_only=True)
    read_card: Callable[[int], str] | None = field(default=None, kw_only=True, repr=False)

    proposal: Any = field(default=None, kw_only=True, repr=False)

    # How to act on this message, last in the ephemeral message. Outside the
    # recall/advice byte budget: it is fixed text of ours, never looked up.
    task_note: str | None = field(default=None, kw_only=True, repr=False)
    # Names this user turn (``utils.turn_check.user_turn_key``), so a task
    # filed for her after it can be put back into it (``record_filed_task``).
    turn_key: str = field(default="", kw_only=True, repr=False)

    @property
    def empty(self) -> bool:
        return (
            self.resident is None and self.ephemeral is None
            and self.read_advice is None and self.read_card is None and not self.task_note
        )

    def _advice_layout(self, *, card_only: bool = False) -> tuple[str, str, int]:
        base = getattr(self.ephemeral, "content", "")
        resident = getattr(self.resident, "content", "")
        if not isinstance(base, str) or not isinstance(resident, str):
            return "", "", 0
        try:
            base_size = len(base.encode("utf-8"))
            used = base_size + len(resident.encode("utf-8"))
            if used >= _CONTEXT_BYTES:
                return "", "", 0
            before, after = _advice_envelope(base, self.advice_locale, card_only=card_only)
            overhead = len((before + after).encode("utf-8")) - base_size
        except UnicodeEncodeError:
            return "", "", 0
        room = min(_ADVICE_BYTES, _CONTEXT_BYTES - used) - overhead
        return before, after, max(0, room)

    def advice_room(self) -> int:
        """Remaining UTF-8 bytes for advice after its reference markers."""
        return self._advice_layout()[2]

    def request_ephemeral(self):
        """This request's ephemeral message: recall, live advice, then the task note."""
        base = self._advised_ephemeral()
        if not self.task_note:
            return base
        content = getattr(base, "content", None)
        if base is not None and not isinstance(content, str):
            return base
        metadata = dict(getattr(base, "metadata", None) or {})
        metadata[TURN_CONTEXT_MARK] = "ephemeral"
        text = f"{content}\n{self.task_note}" if content else self.task_note
        return HumanMessage(content=text, metadata=metadata)

    def _advised_ephemeral(self):
        """Keep recall and its receipts unchanged when advice expires or cannot fit."""
        read = self.read_advice
        if read is None and self.read_card is None:
            return self.ephemeral
        try:
            before, after, room = self._advice_layout(card_only=read is None)
            advice = ""
            if read is not None and room:
                projected = read.project(room) if isinstance(read, AdviceProjection) else read()
                if isinstance(projected, str) and projected.strip() and len(projected.encode("utf-8")) <= room:
                    advice = projected
                    if self.proposal is not None:
                        advice = self.proposal.supplement(advice, available=room)
                        if not isinstance(advice, str) or not advice.strip() or len(advice.encode("utf-8")) > room:
                            return self.ephemeral
            if self.read_card is not None:
                if read is not None and not advice:
                    before, after, room = self._advice_layout(card_only=True)
                # Use only spare space. The reader consumes a delivered card
                # once, even across retries or multiple requests for tools.
                available = room - len(advice.encode("utf-8")) - bool(advice)
                card = self.read_card(available)
                if card and len(card.encode("utf-8")) <= available:
                    advice = (advice + "\n" if advice else "") + card
            if not advice:
                return self.ephemeral
            metadata = dict(getattr(self.ephemeral, "metadata", None) or {})
            metadata[TURN_CONTEXT_MARK] = "ephemeral"
            return HumanMessage(content=before + advice + after, metadata=metadata)
        except Exception:
            return self.ephemeral


@dataclass(eq=False)
class _ResidentEntry:
    anchor: Any
    message: Any
    ids: tuple[str, ...]
    tokens: int
    delivered: bool = False
    valid: Callable[[], bool] | None = None


@dataclass(eq=False)
class _MemoryCooldownEntry:
    anchor: Any
    ids: tuple[str, ...]
    settled_turn: int


@dataclass(eq=False)
class _RecalledMemoryEntry:
    anchor: Any
    ids: tuple[str, ...]


# Plain replies kept nameable for ``record_filed_task``. The check of a turn
# takes a minute at most, so only the last few can still be asked for.
_SPOKEN_TURNS_KEPT = 8


@dataclass(eq=False)
class _SpokenTurn:
    """A user turn she answered in words alone, until (or with) its filed task."""

    key: str
    anchor: Any
    reply: Any
    # The reply with the call in it, and the receipt, once a task was filed for her.
    round: tuple[dict, dict] | None = None


class _TurnContextMixin:
    # ---- a task filed for her after she agreed to it ----
    def _spoken_turns(self) -> list:
        turns = getattr(self, "_spoken_turn_records", None)
        if turns is None:
            turns = []
            self._spoken_turn_records = turns
        return turns

    def _note_spoken_turn(self, anchor, key: str) -> None:
        """Remember the reply to ``anchor`` under ``key``, when it is one plain
        message right after it; anything else is not named at all."""
        if not key or anchor is None:
            return
        history = self._history_snapshot()
        at = next((index for index, message in enumerate(history) if message is anchor), -1)
        reply = history[at + 1] if 0 <= at < len(history) - 1 else None
        if not isinstance(reply, AIMessage):
            return
        present = {id(message) for message in history}
        turns = [
            turn for turn in self._spoken_turns()
            if turn.key != key and id(turn.reply) in present
        ]
        open_turns = [turn for turn in turns if turn.round is None]
        stale = {id(turn) for turn in open_turns[:max(0, len(open_turns) - _SPOKEN_TURNS_KEPT + 1)]}
        self._spoken_turns()[:] = [
            *(turn for turn in turns if id(turn) not in stale),
            _SpokenTurn(key=key, anchor=anchor, reply=reply),
        ]

    def record_filed_task(self, key: str, *, tool: str, arguments: dict, receipt: str) -> bool:
        """Put a task filed for her into the turn named ``key``: True once done.

        False, with nothing changed, when that turn cannot be told for
        certain (not this session's, wiped, answered with more than words),
        when it has another task already, or when ``tool`` is not hers to call
        now. The report of a task may come twice: the second time is True too.
        """
        turn = next((item for item in self._spoken_turns() if key and item.key == key), None)
        if turn is None or not str(receipt or "").strip():
            return False
        function = {"name": tool, "arguments": json.dumps(arguments, ensure_ascii=False)}
        if turn.round is not None:
            said, told = turn.round
            return said["tool_calls"][0]["function"] == function and told["content"] == str(receipt)
        if not self.offers_tool(tool):
            return False
        history = self._history_snapshot()
        if not any(
            message is turn.anchor and index + 1 < len(history) and history[index + 1] is turn.reply
            for index, message in enumerate(history)
        ):
            return False
        call_id = f"call_{uuid4().hex[:24]}"
        call = {"id": call_id, "type": "function", "function": function}
        # Her words and the call in one message: the line first, then the call,
        # as she is to do it. A call put before her words teaches her to call
        # without a word (2026-12-20, 30 of 30 replies).
        turn.round = (
            {"role": "assistant", "content": turn.reply.content, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call_id, "name": tool, "content": str(receipt)},
        )
        return True

    def shows_filed_task(self, key: str) -> bool:
        """Whether this session's requests show the task filed under ``key``."""
        return any(
            turn.key == key and turn.round is not None
            and any(message is turn.reply for message in self._history_snapshot())
            for turn in self._spoken_turns()
        )

    def last_task_was_her_call(self, tool: str) -> bool:
        """Whether the last task in this history went out by her own call to ``tool``.

        She goes on doing what she sees herself do. Not so when there is no
        task yet, or when the last one had to be filed for her.
        """
        filed = {id(turn.reply) for turn in self._spoken_turns() if turn.round is not None}
        for message in reversed(self._history_snapshot()):
            if id(message) in filed:
                return False
            calls = message.get("tool_calls") if isinstance(message, dict) else None
            if any((call.get("function") or {}).get("name") == tool for call in calls or ()):
                return True
        return False

    def _with_filed_tasks(self, messages: Sequence) -> Sequence:
        """``messages`` with each filed task's call and receipt in the reply she
        agreed in; ``messages`` itself when there is none."""
        filed = {id(turn.reply): turn.round for turn in self._spoken_turns() if turn.round is not None}
        if not filed or not any(id(message) in filed for message in messages):
            return messages
        # Asked per request: the session may have moved to another endpoint.
        extra = composed_tool_call_extra_content(
            getattr(self, "model", None), getattr(self, "base_url", None),
            provider_type=getattr(self, "provider_type", None),
            dialect=getattr(self, "api_protocol", None),
        )
        view: list = []
        for message in messages:
            if id(message) not in filed:
                view.append(message)
                continue
            said, receipt = filed[id(message)]
            if extra:
                calls = [{**call, "extra_content": extra} for call in said["tool_calls"]]
                said = {**said, "tool_calls": calls}
            view += [said, receipt]
        return view

    # ---- reply-scoped tool results (one reply each) ----
    def _open_context_tool_turn(self, generation: int) -> _ContextToolTurn:
        """Open this reply's record of reply-scoped results; called once the
        reply's generation began, in the task that runs the reply.

        A reply it supersedes may not have reached its own close yet while its
        results already sit in the history: they expire here, before this
        reply builds a request."""
        open_turns = getattr(self, "_open_context_tool_turns", None)
        if not isinstance(open_turns, list):
            open_turns = []
            self._open_context_tool_turns = open_turns
        for older in list(open_turns):
            if older.generation != generation:
                self._close_context_tool_turn(older)
        turn = _ContextToolTurn(self, generation)
        open_turns.append(turn)
        _context_tool_turn.set(turn)
        return turn

    def _close_context_tool_turn(self, turn: Optional[_ContextToolTurn]) -> None:
        """Expire every reply-scoped result the reply produced."""
        if turn is None or turn.closed:
            return
        turn.closed = True
        turn.unconfirmed_screen = None
        for message in turn.results:
            message["content"] = CONTEXT_TOOL_EXPIRED
        turn.results.clear()
        open_turns = getattr(self, "_open_context_tool_turns", None)
        if isinstance(open_turns, list) and turn in open_turns:
            open_turns.remove(turn)
        if _context_tool_turn.get() is turn:
            _context_tool_turn.set(None)

    def _registered_request_tools(self) -> list:
        """Registered tools a request may carry: only with a handler bound."""
        if getattr(self, "on_tool_call", None) is None:
            return []
        return list(getattr(self, "_tool_definitions", None) or ())

    def offers_tool(self, name: str) -> bool:
        """Whether this session's requests carry the tool ``name``: registered,
        and not left out because the endpoint turned tools down."""
        return not getattr(self, "_openai_tools_unsupported", False) and any(
            getattr(item, "name", None) == name for item in self._registered_request_tools()
        )

    def _request_tool_definitions(self) -> list:
        """Every tool definition the current request carries."""
        return list(self._registered_request_tools())

    def _current_context_tool_turn(self) -> Optional[_ContextToolTurn]:
        turn = _context_tool_turn.get()
        if (turn is not None and turn.client is self and not turn.closed
                and turn.generation == getattr(self, "_active_response_generation", None)):
            return turn
        return None

    def _record_context_tool_result(self, tool_result_message: dict) -> None:
        """Record a reply-scoped result so the reply's end expires it."""
        turn = self._current_context_tool_turn()
        if turn is not None:
            turn.results.append(tool_result_message)
            return
        # No live reply owns it: never leave the evidence behind.
        tool_result_message["content"] = CONTEXT_TOOL_EXPIRED

    def _resident_entries(self) -> list:
        entries = getattr(self, "_resident_turn_context", None)
        if entries is None:
            entries = []
            self._resident_turn_context = entries
        elif entries:
            # This also runs on tool rounds and retries without a new lookup.
            entries[:] = [entry for entry in entries if entry.valid is None or entry.valid()]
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
        if context.resident_valid is not None and not context.resident_valid():
            return None
        _mark(context.resident, "resident")
        entry = _ResidentEntry(
            anchor=anchor,
            message=context.resident,
            ids=tuple(context.resident_ids),
            tokens=max(0, int(context.resident_tokens or 0)),
            valid=context.resident_valid,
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
        if entry.delivered or entry not in entries:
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
        for turn in self._spoken_turns():
            if turn.anchor is old:
                turn.anchor = new

    def _clear_turn_context_memory_state(self) -> None:
        """Drop session memory cooldowns, active recall exclusions and the
        turns kept for ``record_filed_task``: the history they refer to is gone."""
        self._spoken_turns().clear()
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
