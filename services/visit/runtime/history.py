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

"""Isolated visit history, transcript ordering, trimming and turn accounting."""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from config.visit_settings import VISIT_HISTORY_MAX_MESSAGES, VISIT_HISTORY_TRIM_TO_MESSAGES
from utils.tokenize import count_tokens

SIDE_RANK = {"host": 0, "guest": 1}
SortKey = tuple[int, int]
DeltaSink = Callable[[str], Any]

_UNKEYED_FLOOR: SortKey = (-1, -1)


@dataclass(eq=False)
class VisitSession:
    """One side's isolated session: the client, its turn lock and the history keys."""

    client: Any
    side: str
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Generation still running after deadline / cancellation: await it first next round (runtime_talk._await_stray).
    stray: Optional[asyncio.Future] = None
    _sink: Optional[DeltaSink] = None
    # id(message) -> (message, key): retain the object reference too, preventing id recycling/reuse.
    _keys: dict[int, tuple[Any, SortKey]] = field(default_factory=dict)

    @property
    def history(self) -> list:
        return self.client._conversation_history

    def set_sink(self, sink: Optional[DeltaSink]) -> None:
        """Route LLM deltas to ``sink`` (the line being generated); None drops them."""
        self._sink = sink

    async def on_text_delta(self, text: str, is_first: bool = False, **_kwargs: Any) -> None:
        sink = self._sink
        if sink is None or not text:
            return
        result = sink(text)
        if inspect.isawaitable(result):
            await result

    def key_of(self, message: Any) -> Optional[SortKey]:
        entry = self._keys.get(id(message))
        return entry[1] if entry is not None and entry[0] is message else None

    def tag(self, message: Any, key: SortKey) -> None:
        self._keys[id(message)] = (message, (int(key[0]), int(key[1])))

    def forget_untracked(self) -> None:
        live = {id(m) for m in self.history}
        for ident in [i for i in self._keys if i not in live]:
            del self._keys[ident]


def sort_key(lp: int, side: str) -> SortKey:
    """The total-order key of a line: ``(lp, 0 if host else 1)``."""
    return int(lp), SIDE_RANK[side]


def _effective_keys(session: VisitSession, items: list) -> list[SortKey]:
    keys: list[SortKey] = []
    last = _UNKEYED_FLOOR
    for msg in items:
        key = session.key_of(msg)
        if key is not None:
            last = key
        keys.append(last)
    return keys


def _system_prefix_len(history: list) -> int:
    from utils.llm_client import SystemMessage

    n = 0
    while n < len(history) and isinstance(history[n], SystemMessage):
        n += 1
    return n


def sort_visit_history(session: VisitSession) -> None:
    """Stable-sort the history by ``(lp, side_rank)`` (call inside ``turn_lock``, before a turn).

    The leading system message(s) stay first; an unkeyed message keeps the
    key of the keyed message before it, so it moves together with it.
    """
    history = session.history
    head = _system_prefix_len(history)
    body = history[head:]
    if len(body) <= 1:
        return
    keys = _effective_keys(session, body)
    order = sorted(range(len(body)), key=lambda i: keys[i])
    if order != list(range(len(body))):
        history[head:] = [body[i] for i in order]


def append_visit_message(session: VisitSession, message: Any, key: SortKey) -> None:
    """Add a history message with its sort key, straight at its sorted position."""
    history = session.history
    head = _system_prefix_len(history)
    keys = _effective_keys(session, history[head:])
    session.tag(message, key)
    pos = len(history)
    # Insert before the first message with a larger key (preserve arrival order for equal keys).
    for offset, existing in enumerate(keys):
        if existing > (int(key[0]), int(key[1])):
            pos = head + offset
            break
    history.insert(pos, message)


def tag_last_turn(session: VisitSession, *, prompt_key: SortKey | None, reply_key: SortKey | None) -> None:
    """Register the keys of what ``stream_text`` just appended (the prompt, then the AI reply)."""
    from utils.llm_client import AIMessage, HumanMessage

    history = session.history
    idx = len(history) - 1
    # Mark only messages lacking keys: stream_text appends nothing for empty prompts; the last message is the previous round's registered reply.
    if (reply_key is not None and idx >= 0 and isinstance(history[idx], AIMessage)
            and session.key_of(history[idx]) is None):
        session.tag(history[idx], reply_key)
        idx -= 1
    if prompt_key is not None:
        while idx >= 0 and not isinstance(history[idx], HumanMessage):
            idx -= 1
        if idx >= 0 and session.key_of(history[idx]) is None:
            session.tag(history[idx], prompt_key)


def trim_visit_history(
    session: VisitSession,
    max_messages: int = VISIT_HISTORY_MAX_MESSAGES,
    keep_messages: int = VISIT_HISTORY_TRIM_TO_MESSAGES,
) -> None:
    """Keep the system prefix; past ``max_messages`` after it, cut down to the newest ``keep_messages``.

    Cutting in one batch leaves the start of the history unchanged until the
    next cut, so the prefix cache keeps matching past the system prompt
    (see ``VISIT_HISTORY_TRIM_TO_MESSAGES``). ``keep_messages`` is clamped
    to ``max_messages``. As with the old one-by-one trim, the first message
    left may be either role (the Anthropic converter pads a leading
    assistant turn); batching adds no new case.
    """
    history = session.history
    if len(history) <= 1:
        return
    head = _system_prefix_len(history)
    limit = max(0, int(max_messages))
    if len(history) - head <= limit:
        return
    keep = min(limit, max(0, int(keep_messages)))
    del history[head:len(history) - keep]
    session.forget_untracked()


def _content_text(message: Any) -> str:
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else ""


def pop_trailing_ai_message(session: VisitSession, expected: str) -> bool:
    """Pop the last message when it is the AI reply ``expected``; False (nothing popped) otherwise.

    Used when a line is cut off: the whole line leaves the history and the
    caller appends the released prefix plus ``VISIT_MARK_INTERRUPTED``.
    """
    from utils.llm_client import AIMessage

    history = session.history
    if not history or not isinstance(history[-1], AIMessage) or _content_text(history[-1]) != expected:
        return False
    history.pop()
    session.forget_untracked()
    return True


def estimate_turn_usage(session: VisitSession, output_text: str) -> dict:
    """Token estimate of one LLM call, for the usage record when the provider reports none.

    Called right after the call: input = the history it sent (system prompt
    included), i.e. the current history minus the reply ``stream_text``
    appended at its end; output = the streamed text.
    """
    from utils.llm_client import AIMessage

    history = list(session.history)
    if output_text and history and isinstance(history[-1], AIMessage):
        # Only nonempty replies append AI messages; with an empty reply, the last message belongs to the previous round and is input to this one.
        history.pop()
    sent = sum(count_tokens(_content_text(m)) for m in history)
    return {"llm_input_tokens": sent, "llm_output_tokens": count_tokens(output_text or "")}
