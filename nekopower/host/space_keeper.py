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

"""What is done for the task agent space in the background.

``SpaceKeeper`` listens to the ledger. When a commission a task agent worked
on has ended, it

* writes a **review** of it with one call of the summary model: what was
  asked, what was done, how it ended. The same call names the entries worth
  keeping and the project the commission belongs to, and writes the card of
  the session it was worked on in anew (its title, what it takes, a summary,
  what its project is for): a line the user wrote is left as it is, and a
  commission worked on in a copy of a session writes none. A card that is
  missing or wrong costs the review nothing. At most one review is
  made per commission. One that is done or was stopped is reviewed right
  away; a failed one only when it was left failed for a day, because a failed
  commission is often taken up again and the review would miss how it ended.
  A commission with next to no tool calls is not reviewed at all, nor is one
  a plugin entry did, nor one a task agent started for itself: what that
  one did is told in the review of the commission that started it, its
  steps among the steps of its parent, and what it filed is its parent's.
  Reviews can be switched off in the settings; nothing of this paragraph
  happens then.
* then, at most every few hours, **tidies**: archives projects nothing was
  commissioned for in a month (one model call for the summary), removes what
  was said in sessions that ended a month ago (never a working directory,
  nor a file that was handed over: ``handed_paths``),
  and makes the reviews that are due late. Last, it has a model look over
  the entries of a layer (the space as a whole, or one project) in which an
  entry was added or changed since it was last looked over, one call a
  layer: the model names entries that say the same thing, have gone out of
  date, are easily confused, or say "yesterday", and the space makes each
  change that holds (``TaskAgentSpace.tidy_entries``).

None of it is on the way of anything: it starts after the report to her has
been stored, holds no task agent place, and a failure is recorded and not
tried again. Nothing runs at startup; without a commission ending, nothing
runs at all.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import sqlite3
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from nekopower.host import call_audit
from nekopower.host.decision import TIER_ARCHIVE, TIER_CONSOLIDATE, TIER_REVIEW
from nekopower.host.handed_paths import NOTHING_HANDED, Handed, HandedRecord
from nekopower.host.journal.fulltext import JOURNAL_DIR_NAME
from nekopower.host.ledger import ACTIVE_STATUSES, CARD_FIELDS, ENDED_STATUSES, Commission, Ledger, LedgerEvent, Session
from nekopower.host.paths import (
    DEFAULT_PROJECT,
    DEFAULT_STRAY_TOPIC,
    STRAY_LAYER_SENTINEL,
    SYSTEM_SNAPSHOT_NAME,
    TRANSCRIPT_NAME,
    TRANSCRIPT_NAMES,
    is_stray_scope,
    safe_segment,
    stray_scope,
)
from nekopower.host.space import (
    ENTRY_EXPIRED,
    ENTRY_PENDING,
    ENTRY_TYPES,
    Layer,
    Project,
    SpaceError,
    TaskAgentSpace,
    _RULES_HANDLE,
    _shown,
    redact,
)


logger = logging.getLogger(__name__)

# Statuses in which a commission is over for good, or left as it is.
_REVIEWED_AT_ONCE = frozenset({"done", "cancelled"})
_REVIEWABLE = frozenset({"done", "cancelled", "failed"})
_OUTPUTS_NAME = "outputs"


def _beside_the_transcript() -> tuple[str, ...]:
    """The files that are kept beside a transcript and go with it: the system prompt, and a summary made of all that was said."""
    from nekopower.runtime.precompact import PRECOMPACT_FILE

    return SYSTEM_SNAPSHOT_NAME, PRECOMPACT_FILE


# What became of one session that was looked at. ``_SKIPPED``: left alone
# because a commission that is worked on in it is still under way (to the
# scan the same as nothing to remove; to whoever asked for this one session
# to be cleared, not).
_REMOVED, _NOTHING, _NOT_REMOVED, _SKIPPED = "removed", "nothing", "not_removed", "skipped"
_EVENT_PAGE = 500
_CLEAN_BATCH = 200
# Reviews that had a model write: the ones a round of tidying makes so many of.
_MODEL_WROTE = frozenset({"written", "failed"})
# Sorts after every commission id (ids are hex digits).
_AFTER_EVERY_ID = "~"
_LANGUAGES = {
    "zh": "Simplified Chinese",
    "zh-CN": "Simplified Chinese",
    "zh-TW": "Traditional Chinese",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "ru": "Russian",
    "es": "Spanish",
    "pt": "Portuguese",
}


def reviewable(commission: Commission) -> bool:
    """Whether a commission is one that gets a review: her own, worked on by a task agent."""
    return commission.route == "task_agent" and commission.parent_id is None


def _cut(text: Any, max_tokens: int) -> str:
    from utils.tokenize import truncate_to_tokens

    return truncate_to_tokens(" ".join(str(text or "").split()), max_tokens)


# Where a sentence ends: its mark, and what closes a quotation or a bracket
# after it. A full stop counts when no letter or digit follows it, so not the
# one inside a number or a file name.
_SENTENCE_END = re.compile(r"""(?:[。！？!?…]+|\.+(?![0-9A-Za-z_]))["'”’」』）)\]]*""")
# Put at the end of a text that was cut where no sentence ends, and the
# tokens left free for it.
_CUT_MARK = "…"
_CUT_MARK_ROOM = 2


def _whole_sentences(text: Any, max_tokens: int) -> str:
    """Return a text within a cap on its tokens; one that is cut ends where a sentence ends.

    What is kept of a review stays in the space and is read by later task
    agents. Cut off in the middle of a sentence it would say something its
    writer did not, and nothing would show that it was cut. A text in whose
    second half no sentence ends is cut where the cap falls, and marked.
    """
    from utils.tokenize import count_tokens, truncate_to_tokens

    whole = str(text or "").strip()
    if count_tokens(whole) <= max_tokens:
        return whole
    cut = truncate_to_tokens(whole, max_tokens)
    # As far as the two agree: the last character of what was cut may be half of one.
    limit = next((at for at, (one, other) in enumerate(zip(cut, whole, strict=False)) if one != other), len(cut))
    end = 0
    for match in _SENTENCE_END.finditer(whole):
        if match.end() > limit:
            break
        end = match.end()
    if end * 2 >= limit > 0:
        return whole[:end]
    return truncate_to_tokens(whole, max(max_tokens - _CUT_MARK_ROOM, 0)).rstrip() + _CUT_MARK


def _parse_object(raw: str) -> dict[str, Any] | None:
    """Return the JSON object a model answered with, or None."""
    from utils.file_utils import robust_json_loads

    text = str(raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = robust_json_loads(text[start : end + 1])
    except Exception:  # noqa: BLE001 - whatever the parser raises, there is no object
        return None
    return value if isinstance(value, dict) else None


def _salvage(raw: str, text_key: str, more: tuple[str, ...] = ()) -> dict[str, Any] | None:
    """Return what is whole of an answer that was cut off, or None when its text is not.

    An answer that reaches the cap on what the model may write ends in the
    middle of the object, and is no JSON. Its text (``text_key``) comes
    first and is usually whole; so are the entries before the one that was
    being written. Kept, they are worth more than nothing, and it is the
    commissions with the most to say whose answers are cut off.
    """
    text = str(raw or "")
    decoder = json.JSONDecoder()

    def string_of(key: str) -> str | None:
        found = re.search(rf'"{re.escape(key)}"\s*:\s*(?=")', text)
        if found is None:
            return None
        try:
            value, _end = decoder.raw_decode(text, found.end())
        except ValueError:
            return None
        return value if isinstance(value, str) else None

    main = string_of(text_key)
    if main is None or not main.strip():
        return None
    data: dict[str, Any] = {text_key: main, "entries": _whole_items(text, "entries") or []}
    for key in more:
        value = string_of(key)
        if value is not None:
            data[key] = value
    return data


def _whole_items_status(text: str, key: str) -> tuple[list[dict[str, Any]] | None, bool]:
    """Return ``(items, complete)`` for the JSON array under ``key``.

    ``items`` holds every complete dict element decoded before any truncation,
    or ``None`` when ``key`` is not present. ``complete`` is ``True`` only when
    the array closed cleanly with ``]`` using valid JSON comma separation and
    no element was truncated or non-object.
    """
    listed = re.search(rf'"{re.escape(key)}"\s*:\s*\[', text)
    if listed is None:
        return None, False
    decoder = json.JSONDecoder()
    items: list[dict[str, Any]] = []
    position = listed.end()
    complete = False
    expect_item = True
    seen_comma = False
    while position < len(text):
        while position < len(text) and text[position] in " \t\r\n":
            position += 1
        if position >= len(text):
            break
        ch = text[position]
        if ch == "]":
            if not seen_comma:
                complete = True
            break
        if not expect_item:
            if ch == ",":
                seen_comma = True
                expect_item = True
                position += 1
                continue
            break
        if ch != "{":
            break
        try:
            item, position = decoder.raw_decode(text, position)
        except ValueError:
            break
        if not isinstance(item, dict):
            break
        items.append(item)
        expect_item = False
        seen_comma = False
    return items, complete


def _whole_items(text: str, key: str) -> list[dict[str, Any]] | None:
    """Return the objects of the list ``key`` of an answer that may be cut off, as far as they are whole.

    None when the answer has no such list.
    """
    items, _complete = _whole_items_status(text, key)
    return items


# The changes a model may ask for when it looks over a layer, and the fields
# of each that name entries (``TaskAgentSpace.tidy_entries``).
_CHANGES: dict[str, tuple[str, ...]] = {
    "merge": ("from", "into"),
    "outdated": ("entry", "by"),
    "flag_rule_conflict": ("entry",),
    "drop_section": ("entry",),
    "retitle": ("entry", "apart_from"),
    "date": ("entry",),
}


def _is_transient_review_error(exc: Exception) -> bool:
    """Return whether an exception from a review LLM call is a transient rate-limit or transport glitch."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError)):
        return True
    status = getattr(exc, "status_code", None)
    if status is None:
        resp = getattr(exc, "response", None)
        status = getattr(resp, "status_code", None) if resp is not None else None
    if isinstance(status, int) and status in (429, 502, 503, 504):
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("429", "rate limit", "too many requests", "502", "503", "504", "service unavailable", "temporarily unavailable")
    )


def _changes_of_checked(raw: str) -> tuple[list[dict[str, Any]] | None, bool]:
    """Return ``(changes, complete)`` for a consolidation model reply.

    Valid complete JSON (including ``{"operations": []}``) returns
    ``(list, True)``. Lists containing non-object items and truncated replies
    salvage any whole dict operations with ``complete=False`` so callers never
    mistake a malformed or truncated reply for a completed review.
    """
    data = _parse_object(raw)
    if data is not None:
        listed = data.get("operations")
        if isinstance(listed, list):
            dicts = [item for item in listed if isinstance(item, dict)]
            return dicts, len(dicts) == len(listed)
        return None, False
    items, _array_closed = _whole_items_status(str(raw or ""), "operations")
    return items, False


def _changes_of(raw: str) -> list[dict[str, Any]] | None:
    """Return the changes a model asked for when it looked over a layer; None when it answered with no list of them.

    Of an answer that was cut off at the cap on what the model may
    write, the changes that are whole.
    """
    changes, _complete = _changes_of_checked(raw)
    return changes


def _named(change: dict[str, Any], handles: dict[str, str]) -> dict[str, Any] | None:
    """Return a change with the entries it names by the ids of their files; None when it names one not shown.

    The model is shown the entries as ``n1``, ``n2``, ...: it names no
    file, and cannot name one it was not shown.
    """
    kind = str(change.get("op") or "").strip().lower()
    fields = _CHANGES.get(kind)
    if fields is None:
        return None
    named: dict[str, Any] = {k: v for k, v in change.items() if k != "by_rules"}
    named["op"] = kind
    for field_name in fields:
        raw_handle = str(change.get(field_name) or "").strip()
        if raw_handle == _RULES_HANDLE:
            if not (kind == "outdated" and field_name == "by") or _RULES_HANDLE not in handles:
                return None
            named[field_name] = _RULES_HANDLE
            named["by_rules"] = True
            continue
        entry_id = handles.get(raw_handle)
        if entry_id is None:
            return None
        named[field_name] = entry_id
    return named


def _layer_key(project: str | None) -> str:
    """Return how a layer is kept in what the space remembers about tidying: empty for the space as a whole."""
    return "" if project is None else project


# Cap on one line of the list of entries a model looks over: a title and a
# description at their caps, with what is said of how it stands.
_LIST_LINE_MAX_TOKENS = 100


def _consolidate_messages_with_meta(
    look: Layer, changed: list[str], now: float
) -> tuple[list[dict[str, str]], dict[str, str], set[str], set[str], set[str], bool]:
    """Return consolidation messages, handles, shown ids, whole-body ids, truncated-body ids, and rules_truncated. Blocking."""
    from config.nekopower_settings import (
        SPACE_CONSOLIDATE_INPUT_MAX_TOKENS,
        SPACE_CONSOLIDATE_LIST_MAX_TOKENS,
        SPACE_CONSOLIDATE_MAX_OPERATIONS,
        SPACE_CONSOLIDATE_RULES_MAX_TOKENS,
        SPACE_CONSOLIDATE_TEXT_MAX_TOKENS,
        SPACE_CONSOLIDATE_TEXTS_MAX_TOKENS,
    )
    from config.prompts import prompts_nekopower_space as texts
    from nekopower.host.space import _date
    from utils.tokenize import count_tokens, truncate_to_tokens

    nothing = texts.TASK_AGENT_REVIEW_NOTHING
    fresh = set(changed)
    hosts = [entry for entry in look.entries if entry.id in look.made and entry.status != ENTRY_EXPIRED]
    # Rank by recency, boost actively-read evergreen notes above untouched old entries,
    # then place pending and newly changed entries at the very front.
    hosts.sort(key=lambda entry: (entry.reads > 0, entry.reads, entry.last_read_at, entry.updated, entry.created), reverse=True)
    hosts.sort(key=lambda entry: (entry.id not in fresh, entry.status != ENTRY_PENDING))
    handles: dict[str, str] = {}
    if look.rules_mark:
        handles[_RULES_HANDLE] = _RULES_HANDLE
    lines: dict[str, str] = {}
    used = 0
    for entry in hosts:
        handle = f"n{sum(1 for k in handles if k != _RULES_HANDLE) + 1}"
        about = f" — {entry.description}" if entry.description else ""
        ref_files = [*(entry.evidence or ()), *(entry.noted or ())][:2]
        files_part = (
            f"; files: {', '.join(_shown(path, 20) for path in ref_files)}" if ref_files else ""
        )
        reads_part = f"; reads {entry.reads}" if entry.reads > 0 else ""
        topic_part = f" [topic:{entry.topic}]" if look.project == STRAY_LAYER_SENTINEL and entry.topic else ""
        line = _cut(
            f"- {handle}:{topic_part} {entry.title}{about} ({entry.type}; {entry.confidence or 'not said how it is known'}; "
            f"seen {entry.seen}{reads_part}; {entry.created} to {entry.updated}{files_part})",
            _LIST_LINE_MAX_TOKENS,
        )
        cost = count_tokens(line) + 1
        if used + cost > SPACE_CONSOLIDATE_LIST_MAX_TOKENS:
            break
        used += cost
        handles[handle] = entry.id
        lines[entry.id] = line
    users: list[str] = []
    for entry in look.entries:
        if entry.id in look.made:
            continue
        about = f" — {entry.description}" if entry.description else ""
        line = _cut(f"- {entry.title}{about}", _LIST_LINE_MAX_TOKENS)
        cost = count_tokens(line) + 1
        if used + cost > SPACE_CONSOLIDATE_LIST_MAX_TOKENS:
            break
        used += cost
        users.append(line)
    shown = [entry for entry in hosts if entry.id in lines]
    handle_of = {entry_id: handle for handle, entry_id in handles.items() if handle != _RULES_HANDLE}
    full: list[str] = []
    # What the model is shown of each entry as much as there is to see:
    # its full text, or its line where it is no news.
    seen = {entry.id for entry in shown if entry.id not in fresh}
    whole_bodies: set[str] = set()
    truncated_bodies: set[str] = set()
    used = 0
    for entry in shown:
        if entry.id not in fresh and entry.status != ENTRY_PENDING:
            continue
        header = f"[{handle_of[entry.id]}] {entry.title} (created {entry.created}, updated {entry.updated}):\n"
        raw_content = entry.content
        if look.rules_mark and entry.id in fresh:
            # Rules reconciliation requires the full untruncated body whenever it
            # fits within the texts budget so conflicts past 400 tokens cannot be
            # silently missed and marked checked.
            full_block = f"{header}{raw_content}"
            full_cost = count_tokens(full_block) + 2
            if full_cost <= SPACE_CONSOLIDATE_TEXTS_MAX_TOKENS:
                if used + full_cost > SPACE_CONSOLIDATE_TEXTS_MAX_TOKENS:
                    continue
                used += full_cost
                full.append(full_block)
                seen.add(entry.id)
                whole_bodies.add(entry.id)
                continue
        rendered_body = truncate_to_tokens(raw_content, SPACE_CONSOLIDATE_TEXT_MAX_TOKENS)
        block = f"{header}{rendered_body}"
        cost = count_tokens(block) + 2
        if used + cost > SPACE_CONSOLIDATE_TEXTS_MAX_TOKENS:
            if used == 0:
                truncated_bodies.add(entry.id)
            continue
        used += cost
        full.append(block)
        seen.add(entry.id)
        if rendered_body == raw_content:
            whole_bodies.add(entry.id)
        else:
            truncated_bodies.add(entry.id)
    system = texts.SPACE_CONSOLIDATE_SYSTEM_PROMPT.format(max_operations=SPACE_CONSOLIDATE_MAX_OPERATIONS)
    if look.project is None:
        layer = texts.SPACE_CONSOLIDATE_LAYER_GLOBAL
    elif look.project == STRAY_LAYER_SENTINEL:
        layer = texts.SPACE_CONSOLIDATE_LAYER_STRAYS
    else:
        layer = texts.SPACE_CONSOLIDATE_LAYER_PROJECT.format(project=look.project)
    raw_rules = look.rules.strip()
    rules_block = truncate_to_tokens(raw_rules, SPACE_CONSOLIDATE_RULES_MAX_TOKENS) if raw_rules else nothing
    rules_truncated = bool(raw_rules) and rules_block != raw_rules
    user = texts.SPACE_CONSOLIDATE_USER_TEMPLATE.format(
        today=_date(now),
        layer=layer,
        rules=rules_block,
        active="\n".join(lines[entry.id] for entry in shown if entry.status != ENTRY_PENDING) or nothing,
        pending="\n".join(lines[entry.id] for entry in shown if entry.status == ENTRY_PENDING) or nothing,
        user="\n".join(users) or nothing,
        texts="\n\n".join(full) or nothing,
    )
    # The parts have caps of their own that add up to less; this is what holds whatever they are.
    room = SPACE_CONSOLIDATE_INPUT_MAX_TOKENS - count_tokens(system)
    trimmed_user = truncate_to_tokens(user, max(room, 0))
    if trimmed_user != user:
        if raw_rules:
            rules_truncated = True
        whole_bodies.clear()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": trimmed_user},
    ]
    return messages, handles, seen, whole_bodies, truncated_bodies, rules_truncated


def _consolidate_messages(
    look: Layer, changed: list[str], now: float
) -> tuple[list[dict[str, str]], dict[str, str], set[str]]:
    """Return what the model is sent to look over a layer, the entries it may name, and the ones it was shown whole. Blocking."""
    messages, handles, seen, _whole_bodies, _truncated_bodies, _rules_truncated = _consolidate_messages_with_meta(
        look, changed, now
    )
    return messages, handles, seen


def tool_calls(events: list[LedgerEvent]) -> int:
    """Return how many tool calls of a commission were work (not reports, lessons or the todo list)."""
    from config.nekopower_settings import TASK_AGENT_REVIEW_UNCOUNTED_TOOLS

    return sum(
        1
        for event in events
        if event.type == "tool_start"
        and str(event.payload.get("tool_name") or "") not in TASK_AGENT_REVIEW_UNCOUNTED_TOOLS
    )


def _is_high_signal_step(line: str) -> bool:
    """Return whether a step line carries high-value signal (user correction, error, denial, or report)."""
    stripped = line.lstrip()
    if stripped.startswith("[") and "] " in stripped:
        stripped = stripped.split("] ", 1)[1]
    return (
        stripped.startswith(("user:", "error:", "denied:", "report "))
        or " -> error:" in stripped
    )


def account(
    events: list[LedgerEvent],
    max_tokens: int,
    line_max_tokens: int,
    children: dict[str, list[LedgerEvent]] | None = None,
) -> str:
    """Return what a task agent did, one line per step, within ``max_tokens``.

    When longer than ``max_tokens``, keeps the opening steps, the closing
    steps, and prioritizes high-signal middle steps (user corrections,
    errors, denials, reports) in chronological order so critical pitfalls in
    the middle of long commissions are not silently truncated away.
    """
    from config.prompts.prompts_nekopower_space import TASK_AGENT_REVIEW_PROCESS_GAP
    from utils.tokenize import count_tokens

    lines = _steps(events, line_max_tokens, children or {})
    if not lines:
        return ""
    sizes = [count_tokens(line) + 1 for line in lines]
    if sum(sizes) <= max_tokens:
        return "\n".join(lines)
    # Allocate budget across head (~30%), middle high-signal (~20%), and tail (~45%),
    # reserving space for up to two gap markers.
    gap_reserve = 24
    usable = max(0, max_tokens - gap_reserve)
    head_room = int(usable * 0.30)
    tail_room = int(usable * 0.48)
    head, head_used = 0, 0
    while head < len(lines) and head_used + sizes[head] <= head_room:
        head_used += sizes[head]
        head += 1
    tail, tail_used = len(lines), 0
    while tail > head and tail_used + sizes[tail - 1] <= tail_room:
        tail_used += sizes[tail - 1]
        tail -= 1
    middle_budget = max(0, max_tokens - head_used - tail_used - gap_reserve)
    picked_middle: list[int] = []
    if tail > head and middle_budget > 0:
        # Walk from newest to oldest in the middle span so recent user
        # corrections and errors take precedence, then restore chronological order.
        mid_used = 0
        for idx in range(tail - 1, head - 1, -1):
            if not _is_high_signal_step(lines[idx]):
                continue
            # Account for an extra gap marker per non-contiguous cluster.
            extra = 12 if picked_middle and idx + 1 != picked_middle[-1] else 0
            if mid_used + sizes[idx] + extra <= middle_budget:
                mid_used += sizes[idx] + extra
                picked_middle.append(idx)
        picked_middle.reverse()
    selected = [*range(head), *picked_middle, *range(tail, len(lines))]
    out: list[str] = []
    prev = -1
    for idx in selected:
        if idx > prev + 1:
            out.append(TASK_AGENT_REVIEW_PROCESS_GAP.format(count=idx - prev - 1))
        out.append(lines[idx])
        prev = idx
    if prev < len(lines) - 1:
        out.append(TASK_AGENT_REVIEW_PROCESS_GAP.format(count=len(lines) - 1 - prev))
    return "\n".join(out)


def _steps(events: list[LedgerEvent], line_max_tokens: int, children: dict[str, list[LedgerEvent]]) -> list[str]:
    """Return the steps of one commission, one line each; see ``account``."""
    from config.nekopower_settings import TASK_AGENT_REVIEW_UNCOUNTED_TOOLS

    half = max(8, line_max_tokens // 2)
    arguments: dict[str, str] = {}
    lines: list[str] = []
    said: list[str] = []

    def flush_said() -> None:
        if said:
            lines.append(f"said: {_cut(''.join(said), line_max_tokens)}")
            said.clear()

    for event in events:
        payload = event.payload
        kind = event.type
        if kind == "text":
            said.append(str(payload.get("text") or ""))
            continue
        if kind in ("tool_update", "usage", "status", "created", "queued", "decision", "lesson", "feedback"):
            continue
        flush_said()
        if kind == "tool_start":
            args = payload.get("args")
            if not isinstance(args, str):
                args = json.dumps(args or {}, ensure_ascii=False, default=str)
            arguments[str(payload.get("tool_call_id") or "")] = args
        elif kind == "tool_end":
            name = str(payload.get("tool_name") or "tool")
            if name in TASK_AGENT_REVIEW_UNCOUNTED_TOOLS:
                continue
            args = arguments.pop(str(payload.get("tool_call_id") or ""), "")
            outcome = "error" if payload.get("is_error") else "ok"
            lines.append(f"{name}({_cut(args, half)}) -> {outcome}: {_cut(payload.get('text'), half)}")
        elif kind == "report":
            lines.append(f"report {payload.get('status')}: {_cut(payload.get('summary'), line_max_tokens)}")
        elif kind in ("told", "answered"):
            lines.append(f"user: {_cut(payload.get('text'), line_max_tokens)}")
        elif kind == "error":
            lines.append(f"error: {_cut(payload.get('message'), line_max_tokens)}")
        elif kind == "subagent_started":
            name = payload.get("name")
            lines.append(f"started task agent {name}")
            # What it did, where it was started. One it started in turn is
            # only named: a task agent's task agents are its own business.
            for line in _steps(children.get(str(payload.get("commission_id") or ""), []), line_max_tokens, {}):
                lines.append(f"  [{name}] {line}")
        elif kind == "capability_denied":
            lines.append(f"denied: {_cut(payload.get('capability'), half)}")
    flush_said()
    return lines


class SpaceKeeper:
    """Reviews finished commissions and tidies the space. See the module docstring.

    ``llm`` is a ``DecisionLLM`` that knows ``TIER_REVIEW``,
    ``TIER_ARCHIVE`` and ``TIER_CONSOLIDATE``; without one nothing is
    reviewed, projects are archived without a summary, and no layer is
    looked over. ``session_dir_of`` returns where a
    session is kept (blocking; ``TaskAgentManager.session_dir_of``).
    ``hold_session`` and ``release_session`` are the manager's: while a
    commission is held for its review, it is not taken up again, and one
    that is in use is not held. ``hold_files`` and ``release_files`` are
    the manager's too, and about a session: while its files are held for
    cleaning, no commission is started in it, and a session in use is not
    held. ``forget_runtime_session`` removes what an optional runtime kept
    of the session a session directory belongs to (blocking;
    ``ManagedRuntimeDriver.forget_session``): for a session that ran in
    dsh, say, what was said is there and not in a transcript.
    """

    def __init__(
        self,
        *,
        space: TaskAgentSpace,
        ledger: Ledger,
        llm: Any = None,
        session_dir_of: Callable[[Any], Path] | None = None,
        hold_session: Callable[[str], bool] | None = None,
        release_session: Callable[[str], None] | None = None,
        hold_files: Callable[[str], bool] | None = None,
        release_files: Callable[[str], None] | None = None,
        written_out: Callable[[], Awaitable[None]] | None = None,
        forget_runtime_session: Callable[[Path], bool] | None = None,
        reap_work_dirs: Callable[[float, dict[str, Any]], Any] | None = None,
        reap_worktrees: Callable[[float, dict[str, Any]], Any] | None = None,
        reap_governance: Callable[[], Any] | None = None,
        reap_shared_artifacts: Callable[[], Any] | None = None,
        consolidate_channels: Callable[[], Any] | None = None,
        is_tainted: Callable[[Commission], bool] | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        review_delay: float | None = None,
    ) -> None:
        self._space = space
        self._ledger = ledger
        self._llm = llm
        self._session_dir_of = session_dir_of
        self._hold_session = hold_session
        self._release_session = release_session
        self._hold_files = hold_files
        self._release_files = release_files
        # Waits for what was handed to be written into sessions' directories (the whole of
        # long texts of their journals) to be written: nothing comes after the cleaning.
        self._written_out = written_out
        self._forget_runtime_session = forget_runtime_session
        self._reap_work_dirs = reap_work_dirs
        self._reap_worktrees = reap_worktrees
        self._reap_governance = reap_governance
        self._reap_shared_artifacts = reap_shared_artifacts
        self._consolidate_channels = consolidate_channels
        self._is_tainted = is_tainted
        self._clock = clock
        self._mono = monotonic
        self._review_delay = review_delay
        # From when on commissions are looked after: the first round of
        # tidying ever takes this, not its own time, which is a moment after
        # the end of the commission that started it.
        self._watching_since = clock()
        self._tasks: set[asyncio.Task[Any]] = set()
        # What closing did not wait for to its end; kept referenced until done.
        self._lingering: set[asyncio.Task[Any]] = set()
        # One model call of the space at a time.
        self._working: asyncio.Lock | None = None
        self._tidying = False
        self._last_upkeep: float | None = None
        self._closed = False
        # Projects whose record could not be written when a summary that
        # came to nothing was to be counted. Left alone until the host is
        # started again: asked about in every round otherwise, with nothing
        # to say when to stop.
        self._archive_unasked: set[str] = set()
        # What a model wrote for a project that could not be moved then:
        # (the last_commission_at and the number of commissions it was
        # written at, the summary, the line). The space keeps that in the
        # project's record; this is for when the record cannot be written
        # either, so that the model is still asked once and not once a round.
        self._summaries: dict[str, tuple[float, int, str, str]] = {}
        # Commissions under review whose project could not be read when
        # the model was shown its description: what the model writes of it
        # is not kept. One review is under way at a time.
        self._about_unread: set[str] = set()
        # Transient 429/5xx/timeout cooldown and per-commission attempt count.
        self._review_backoff_until: float = 0.0
        self._review_transient_attempts: dict[str, int] = {}
        self._deferred_review_ids: set[str] = set()

    async def status(self, project: str | None = None) -> dict[str, Any]:
        """Return read-only upkeep status for the console without starting any model work."""
        from config.nekopower_settings import (
            SPACE_CONSOLIDATE_ENABLED,
            SPACE_UPKEEP_INTERVAL_SECONDS,
            TASK_AGENT_REVIEW_ENABLED,
        )

        try:
            state = await self._space.read_state()
        except OSError:
            state = {}
        consolidated_raw = state.get("consolidated")
        norm_project = STRAY_LAYER_SENTINEL if (project is not None and is_stray_scope(project)) else project
        wanted_key = None if norm_project is None else (_layer_key(norm_project) or "_global")
        layers: dict[str, dict[str, Any]] = {}
        if isinstance(consolidated_raw, dict):
            for key, rec in consolidated_raw.items():
                if not isinstance(key, str) or not isinstance(rec, dict):
                    continue
                label = key or "_global"
                if wanted_key is not None and label != wanted_key:
                    continue
                layers[label] = {
                    "at": rec.get("at"),
                    "tried": rec.get("tried"),
                    "parse_failures": int(rec.get("parse_failures") or 0),
                    "has_rules_mark": bool(rec.get("rules_mark")),
                }
        rem_backoff = self._review_backoff_until - self._mono()
        backoff_display = (self._clock() + rem_backoff) if rem_backoff > 0 else None
        return {
            "tidying": self._tidying,
            "review_enabled": bool(TASK_AGENT_REVIEW_ENABLED),
            "consolidate_enabled": bool(SPACE_CONSOLIDATE_ENABLED),
            "upkeep_interval_seconds": SPACE_UPKEEP_INTERVAL_SECONDS,
            "upkeep_at": state.get("upkeep_at", self._last_upkeep),
            "since": state.get("since"),
            "review_backoff_until": backoff_display,
            "layers": layers,
        }

    @staticmethod
    def _preserve_prior_rules(
        record: dict[str, Any],
        after: Layer,
        before: dict[str, str],
        written: dict[str, str | None],
        *,
        exclude_mark: str | None = None,
        remembered: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Preserve version-bound prior rules progress without pairing modified bodies with an old mark."""
        after_live = {
            entry.id
            for entry in after.entries
            if entry.id in after.made and entry.status != ENTRY_EXPIRED
        }

        def _unchanged(eid: str) -> bool:
            if eid not in after_live or eid in written:
                return False
            if after.said.get(eid) != before.get(eid):
                return False
            if remembered is not None and remembered.get(eid) != before.get(eid):
                return False
            return True

        prev_mark = record.get("rules_mark")
        prev_pending = record.get("rules_pending_mark")
        if prev_pending and prev_pending != exclude_mark:
            kept_checked = sorted(
                eid for eid in (record.get("rules_checked") or ()) if isinstance(eid, str) and _unchanged(eid)
            )
            preserved: dict[str, Any] = {
                "rules_pending_mark": prev_pending,
                "rules_checked": kept_checked,
            }
            if prev_mark and prev_mark != prev_pending and prev_mark != exclude_mark:
                preserved["rules_mark"] = prev_mark
            return preserved
        if prev_mark and prev_mark != exclude_mark:
            if prev_pending:
                # Line above already returned for prev_pending != exclude_mark, so
                # rules_checked here belongs to the excluded pending mark, not prev_mark.
                return {"rules_mark": prev_mark, "rules_checked": []}
            if "rules_checked" in record:
                base_ids = {eid for eid in (record.get("rules_checked") or ()) if isinstance(eid, str)}
            else:
                base_ids = set(before.keys())
            kept_checked = sorted(eid for eid in base_ids if _unchanged(eid))
            return {"rules_mark": prev_mark, "rules_checked": kept_checked}
        return {}

    @staticmethod
    def _rules_progress(
        record: dict[str, Any],
        look: Layer,
        after: Layer,
        shown: set[str],
        prior_checked: set[str],
        *,
        before: dict[str, str],
        written: dict[str, str | None],
        remembered: dict[str, str] | None = None,
        rules_truncated: bool = False,
        truncated_bodies: set[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Compute updated rules-reconciliation state without skipping truncated or concurrently edited entries."""
        if not after.rules_mark:
            return {}
        after_live = {
            entry.id
            for entry in after.entries
            if entry.id in after.made and entry.status != ENTRY_EXPIRED
        }
        if after.rules_mark != look.rules_mark:
            # Rules changed again while the model ran; preserve only entries whose
            # content stayed unchanged since they were previously checked against the
            # recorded mark so newly written/modified entries are never paired with an
            # old rules_mark.
            return SpaceKeeper._preserve_prior_rules(
                record, after, before, written, remembered=remembered
            )
        legacy_unchanged: set[str] = set()
        if (
            record.get("rules_mark") == after.rules_mark
            and not record.get("rules_pending_mark")
            and "rules_checked" not in record
        ):
            legacy_unchanged = {
                eid
                for eid in after_live
                if eid not in written
                and eid in before
                and after.said.get(eid) == before.get(eid)
                and (remembered is None or remembered.get(eid) == before.get(eid))
            }
            if after_live <= legacy_unchanged:
                return {"rules_mark": after.rules_mark, "rules_checked": sorted(legacy_unchanged)}
        if rules_truncated:
            # Rules did not fit whole in the prompt: never mark the full rules file as
            # checked, while preserving version-bound prior progress (including empty
            # rules_checked) so reverting to an earlier rules mark re-checks modified entries.
            fields: dict[str, Any] = {"rules_truncated_mark": look.rules_mark}
            fields.update(
                SpaceKeeper._preserve_prior_rules(
                    record,
                    after,
                    before,
                    written,
                    exclude_mark=look.rules_mark,
                    remembered=remembered,
                )
            )
            return fields
        prior_verified = {
            eid
            for eid in (prior_checked | legacy_unchanged)
            if eid in after_live
            and after.said.get(eid) == before.get(eid)
            and (remembered is None or remembered.get(eid) == before.get(eid))
        }
        shown_verified: set[str] = set()
        for eid in shown:
            if eid not in after_live:
                continue
            if eid in written:
                mark = written[eid]
                if mark is not None and after.marks.get(eid) == mark:
                    shown_verified.add(eid)
            elif after.said.get(eid) == look.said.get(eid):
                shown_verified.add(eid)
        checked_now = prior_verified | shown_verified
        if after_live <= checked_now:
            return {"rules_mark": after.rules_mark, "rules_checked": sorted(checked_now)}
        prior_truncated_raw = (
            record.get("rules_truncated_entries")
            if record.get("rules_pending_mark") == look.rules_mark
            else ()
        )
        prior_truncated = {
            eid
            for eid in (prior_truncated_raw or ())
            if isinstance(eid, str)
            and eid in after_live
            and after.said.get(eid) == before.get(eid)
            and (remembered is None or remembered.get(eid) == before.get(eid))
        }
        now_truncated = {
            eid
            for eid in truncated_bodies
            if eid in after_live and eid not in written and after.said.get(eid) == look.said.get(eid)
        }
        all_truncated = (prior_truncated | now_truncated) - checked_now
        fields = {
            "rules_pending_mark": look.rules_mark,
            "rules_checked": sorted(checked_now),
        }
        if all_truncated:
            fields["rules_truncated_entries"] = sorted(all_truncated)
            if after_live <= (checked_now | all_truncated):
                # Every remaining unchecked entry exceeded the single-prompt body
                # budget: pause automatic retries without committing rules_mark.
                fields["rules_truncated_mark"] = look.rules_mark
        if record.get("rules_mark") and record.get("rules_mark") != look.rules_mark:
            fields["rules_mark"] = record["rules_mark"]
        return fields

    async def tidy_now(self, project: str | None = None) -> dict[str, Any]:
        """Run an immediate consolidation pass on demand for one project layer or all layers."""
        from config.nekopower_settings import SPACE_CONSOLIDATE_ENABLED, SPACE_CONSOLIDATE_MIN_ENTRIES

        if self._closed:
            return {"ran": False, "reason": "closed", "layers": []}
        if self._tidying:
            return {"ran": False, "reason": "already_running", "layers": []}
        if self._llm is None or not SPACE_CONSOLIDATE_ENABLED:
            return {"ran": False, "reason": "disabled", "layers": []}

        self._tidying = True
        current_task = asyncio.current_task()
        if current_task is not None:
            self._tasks.add(current_task)
        now = self._clock()
        touched: list[str] = []
        failed: list[str] = []
        try:
            state_loaded = True
            try:
                state = await self._space.read_state()
            except OSError:
                logger.warning("manual tidy could not read saved state; skipping consolidated state write", exc_info=True)
                state = {}
                state_loaded = False
            kept_raw = state.get("consolidated")
            kept: dict[str, Any] = {
                k: dict(v)
                for k, v in (kept_raw.items() if isinstance(kept_raw, dict) else ())
                if isinstance(k, str) and isinstance(v, dict)
            }
            norm_project = STRAY_LAYER_SENTINEL if (project is not None and is_stray_scope(project)) else project
            targets = [norm_project] if norm_project is not None else await self._space.tidy_layers()
            for layer in targets:
                if self._closed:
                    break
                try:
                    await self._space.settle_tidied(layer)
                except (SpaceError, OSError, ValueError) as exc:
                    logger.warning("what earlier tidying left could not be finished (%s)", type(exc).__name__)
                look = await self._layer_or_none(layer)
                if look is None:
                    failed.append(_layer_key(layer) or "_global")
                    continue
                live = sorted(
                    entry.id for entry in look.entries if entry.id in look.made and entry.status != ENTRY_EXPIRED
                )
                if not live:
                    continue
                if len(live) < SPACE_CONSOLIDATE_MIN_ENTRIES and not look.rules_mark:
                    continue
                key = _layer_key(look.project)
                record = kept.get(key, {})
                said = record.get("said")
                before = {k: v for k, v in said.items() if isinstance(v, str)} if isinstance(said, dict) else {}
                has_pending = bool(record.get("rules_pending_mark"))
                rules_mark_matches = bool(look.rules_mark) and record.get("rules_mark") == look.rules_mark
                has_tracked_checked = (
                    (bool(look.rules_mark) and record.get("rules_pending_mark") == look.rules_mark)
                    if has_pending
                    else (rules_mark_matches and "rules_checked" in record)
                )
                prior_checked = (
                    {
                        eid
                        for eid in (record.get("rules_checked") or ())
                        if isinstance(eid, str) and before.get(eid) == look.said.get(eid)
                    }
                    if has_tracked_checked
                    else set()
                )
                rules_pending = bool(look.rules_mark) and (
                    not rules_mark_matches
                    or has_pending
                    or ("rules_checked" in record and any(eid not in prior_checked for eid in live))
                )
                unchecked = [eid for eid in live if eid not in prior_checked] if rules_pending else []
                ordered_targets = unchecked if unchecked else live
                seen = await self._look_over(look, ordered_targets, now)
                if self._closed:
                    break
                after = await self._layer_or_none(look.project) if seen is not None else None
                if seen is None or after is None:
                    kept[key] = {**record, "tried": now}
                    failed.append(key or "_global")
                else:
                    shown, written, parsed_ok, whole_bodies, truncated_bodies, rules_truncated = seen
                    if not parsed_ok:
                        cur_rules_key = look.rules_mark or ""
                        prev_failures = (
                            int(record.get("parse_failures") or 0)
                            if record.get("parse_failures_rules_mark", "") == cur_rules_key
                            else 0
                        )
                        failures = prev_failures + 1
                        kept[key] = {
                            **record,
                            "tried": now,
                            "parse_failures": failures,
                            "parse_failures_rules_mark": cur_rules_key,
                        }
                        failed.append(key or "_global")
                    else:
                        remembered = {**before, **{eid: look.said[eid] for eid in shown if eid in look.said}}
                        remembered.update(
                            {
                                eid: after.said[eid]
                                for eid, mark in written.items()
                                if mark is not None and after.marks.get(eid) == mark
                            }
                        )
                        for eid, mark in written.items():
                            if mark is None:
                                remembered.pop(eid, None)
                        rules_fields = self._rules_progress(
                            record,
                            look,
                            after,
                            whole_bodies,
                            prior_checked,
                            before=before,
                            written=written,
                            remembered=remembered,
                            rules_truncated=rules_truncated,
                            truncated_bodies=truncated_bodies,
                        )
                        kept[key] = {
                            "at": now,
                            "parse_failures": 0,
                            **rules_fields,
                            "said": {eid: val for eid, val in remembered.items() if eid in after.said},
                        }
                        touched.append(key or "_global")
                if state_loaded and not self._closed:
                    try:
                        await self._space.write_state(consolidated=kept)
                    except OSError:
                        logger.warning("manual tidy state could not be saved", exc_info=True)
            result: dict[str, Any] = {"ran": True, "layers": touched}
            if failed:
                result["failed_layers"] = failed
            return result
        finally:
            if current_task is not None:
                self._tasks.discard(current_task)
            self._tidying = False

    # -- listening --------------------------------------------------------

    def watch(self, commission: Commission, previous: str | None) -> None:
        """Note a change of a commission; a ``Ledger.subscribe`` listener.

        Runs on the event loop after the change is stored. It only starts a
        task: nothing here is awaited by whoever changed the commission.
        """
        from config.nekopower_settings import TASK_AGENT_REVIEW_ENABLED

        if self._closed or previous is None or commission.parent_id is not None:
            return
        if commission.status not in ENDED_STATUSES:
            return
        review = TASK_AGENT_REVIEW_ENABLED and reviewable(commission) and commission.status in _REVIEWED_AT_ONCE
        self._spawn(self._after_end(commission.id, review=review))

    def _spawn(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _after_end(self, commission_id: str, *, review: bool) -> None:
        from config.nekopower_settings import TASK_AGENT_REVIEW_DELAY_SECONDS

        try:
            delay = TASK_AGENT_REVIEW_DELAY_SECONDS if self._review_delay is None else self._review_delay
            if delay > 0:
                await asyncio.sleep(delay)
            if self._closed:
                # The host began to shut down meanwhile.
                return
            if review:
                await self.review(commission_id)
            await self.tidy()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background work; the next commission tries again
            logger.exception("work for the task agent space after a commission failed")

    async def stand_down(self) -> None:
        """Start nothing more. The first step of shutting the host down; ``aclose`` is a later one.

        Shutting down ends the commissions that are at work, as failed, and
        every one of those ends would start work here that the rest of the
        shutdown then cuts off: a round of tidying that counts as made and
        did nothing, with a model call sent for it.
        """
        self._closed = True

    async def settle(self) -> None:
        """Wait until everything started so far is done. For tests."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
            # Yield once before looking at the set again. Since Python 3.12, gather() over
            # tasks that are all done completes without yielding, so the done-callbacks those
            # tasks queued (the set's discard, and any that start follow-up work) would never
            # run and this loop would spin forever.
            await asyncio.sleep(0)

    async def aclose(self) -> None:
        """Stop what is under way. A review cut off here is made by a later round of tidying.

        Waits ``SPACE_KEEPER_CLOSE_WAIT_SECONDS`` at most. What is not done
        by then is a thread still removing the files of an old session; it
        goes on by itself, and the session stays claimed until it is done.
        """
        from config.nekopower_settings import SPACE_KEEPER_CLOSE_WAIT_SECONDS

        self._closed = True
        tasks, self._tasks = list(self._tasks), set()
        for task in tasks:
            task.cancel()
        if not tasks:
            return
        _done, pending = await asyncio.wait(tasks, timeout=SPACE_KEEPER_CLOSE_WAIT_SECONDS)
        for task in pending:
            self._lingering.add(task)
            task.add_done_callback(self._lingering.discard)
        if pending:
            logger.warning("closing the task agent space did not wait for %d task(s) still removing files", len(pending))

    def _lock(self) -> asyncio.Lock:
        if self._working is None:
            self._working = asyncio.Lock()
        return self._working

    # -- reviews ----------------------------------------------------------

    async def _events(self, commission_id: str) -> list[LedgerEvent]:
        events: list[LedgerEvent] = []
        while True:
            page = await self._ledger.events(commission_id, after=events[-1].seq if events else 0, limit=_EVENT_PAGE)
            events.extend(page)
            if len(page) < _EVENT_PAGE:
                return events

    def _schedule_deferred_review(self, commission_id: str) -> None:
        """Schedule one managed retry after the active transient review cooldown."""
        if self._closed or commission_id in self._deferred_review_ids:
            return
        self._deferred_review_ids.add(commission_id)
        self._spawn(self._retry_deferred_review(commission_id))

    async def _retry_deferred_review(self, commission_id: str) -> None:
        try:
            while not self._closed:
                remaining = self._review_backoff_until - self._mono()
                if remaining <= 0:
                    break
                await asyncio.sleep(remaining)
        except asyncio.CancelledError:
            self._deferred_review_ids.discard(commission_id)
            raise
        self._deferred_review_ids.discard(commission_id)
        if self._closed:
            return
        try:
            await self.review(commission_id)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - background retry never stops the keeper
            logger.exception("deferred review retry for commission %s failed", commission_id)

    async def review(self, commission_id: str) -> str:
        """Review one commission, unless it was reviewed or is not to be.

        Returns what became of it: ``written``, ``skipped`` (too little was
        done), ``failed`` (the model gave nothing usable), ``deferred`` (hit a
        transient rate-limit/transport error or active cooldown and queued a
        retry once the cooldown elapses), ``already``,
        ``not_due`` (not ended, or not a commission that is reviewed),
        ``no_model`` or ``stale``. The first three are recorded as a
        ``review`` event of the commission, and a commission with such an
        event is never reviewed again.

        ``stale``: a failed commission was taken up again while the model
        was writing. What came back is about an end that is no longer the
        commission's; it is thrown away and nothing is recorded, so the end
        the commission comes to is the one that is reviewed.
        """
        from config.nekopower_settings import TASK_AGENT_REVIEW_ENABLED, TASK_AGENT_REVIEW_MIN_TOOL_CALLS

        if not TASK_AGENT_REVIEW_ENABLED:
            return "not_due"
        async with self._lock():
            commission = await self._ledger.get(commission_id)
            if commission is None or not reviewable(commission) or commission.status not in _REVIEWABLE:
                return "not_due"
            events = await self._events(commission_id)
            if any(event.type == "review" for event in events):
                return "already"
            if await self._ledger.run(lambda conn: conn.execute(
                "SELECT 1 FROM sessions WHERE id = ? AND kind = 'outside'", (commission.session_id,)
            ).fetchone()) is not None:
                # What the user does in a session of another program is theirs: no model is asked about it,
                # and nothing of it is kept for the task agents to go by.

                async def theirs() -> dict[str, Any]:
                    return {"status": "skipped", "reason": "outside"}

                return await self._conclude(commission, theirs)
            # The task agents it started are part of it: what they did
            # counts as its work and is told in its review.
            children = {
                child.id: await self._events(child.id) for child in await self._ledger.select(parent_id=commission_id)
            }
            calls = tool_calls(events) + sum(tool_calls(theirs) for theirs in children.values())
            if calls < TASK_AGENT_REVIEW_MIN_TOOL_CALLS:

                async def skipped() -> dict[str, Any]:
                    return {"status": "skipped", "reason": "short", "tool_calls": calls}

                return await self._conclude(commission, skipped)
            if self._llm is None:
                return "no_model"
            from config.nekopower_settings import (
                SPACE_REVIEW_TRANSIENT_BACKOFF_SECONDS,
                SPACE_REVIEW_TRANSIENT_MAX_ATTEMPTS,
            )

            mono_now = self._mono()
            if self._review_backoff_until > mono_now:
                self._schedule_deferred_review(commission_id)
                return "deferred"
            data: dict[str, Any] | None = None
            problem = ""
            transient_deferred = False
            try:
                raw = await self._llm.complete(TIER_REVIEW, await self._review_messages(commission, events, children))
                self._review_transient_attempts.pop(commission_id, None)
                data = _parse_object(raw)
                if data is None:
                    # Cut off at the cap on what the model may write, or not
                    # the object that was asked for. What is whole of it is
                    # kept: the commission is not reviewed again.
                    data = _salvage(raw, "review")
                    logger.warning(
                        "the review of commission %s could not be read as it came (%d characters); %s",
                        commission_id,
                        len(str(raw)),
                        "what was whole of it is kept" if data is not None else "it is recorded as failed",
                    )
                    if data is None:
                        problem = "unreadable"
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - recorded, or deferred once on transient error
                if _is_transient_review_error(exc):
                    attempts = self._review_transient_attempts.get(commission_id, 0) + 1
                    self._review_transient_attempts[commission_id] = attempts
                    self._review_backoff_until = self._mono() + SPACE_REVIEW_TRANSIENT_BACKOFF_SECONDS
                    if attempts < SPACE_REVIEW_TRANSIENT_MAX_ATTEMPTS:
                        logger.warning(
                            "reviewing commission %s hit transient error (%s); deferring for retry",
                            commission_id,
                            type(exc).__name__,
                        )
                        transient_deferred = True
                    else:
                        self._review_transient_attempts.pop(commission_id, None)
                        logger.warning("reviewing commission %s failed after transient retries (%s)", commission_id, type(exc).__name__)
                        problem = type(exc).__name__
                else:
                    logger.warning("reviewing commission %s failed (%s)", commission_id, type(exc).__name__)
                    problem = type(exc).__name__

            if transient_deferred:
                self._about_unread.discard(commission_id)
                self._schedule_deferred_review(commission_id)
                return "deferred"

            async def reviewed() -> dict[str, Any]:
                if problem or data is None:
                    return {"status": "failed", "reason": problem or "unreadable"}
                try:
                    return await self._keep_review(commission, data, tuple(children))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - recorded, and not tried again
                    logger.warning("keeping the review of %s failed (%s)", commission_id, type(exc).__name__)
                    return {"status": "failed", "reason": type(exc).__name__}

            try:
                return await self._conclude(commission, reviewed)
            finally:
                self._about_unread.discard(commission_id)

    async def _conclude(self, commission: Commission, outcome_of: Callable[[], Any]) -> str:
        """Write down what became of a commission's review, if the commission is still as it was read.

        Whatever the conclusion (written, failed, skipped), it is final: a
        commission with a ``review`` event is not reviewed again. A
        commission that is done or was stopped stays so. A failed one can
        be taken up again at any moment, so it is held against that while
        the conclusion is written, and looked up again once it is held: one
        that was taken up, or ended anew, since it was read gets nothing
        written (``stale``), and the end it comes to is reviewed.
        """
        holding = False
        if commission.status not in _REVIEWED_AT_ONCE and self._hold_session is not None:
            if not self._hold_session(commission.id):
                return "stale"
            holding = True
        try:
            if commission.status not in _REVIEWED_AT_ONCE:
                current = await self._ledger.get(commission.id)
                same = current is not None and (current.status, current.updated_at) == (
                    commission.status,
                    commission.updated_at,
                )
                if not same:
                    return "stale"
            outcome = await outcome_of()
            await self._ledger.append_event(commission.id, "review", outcome)
            return str(outcome["status"])
        finally:
            if holding and self._release_session is not None:
                self._release_session(commission.id)

    @staticmethod
    def _entries_allowed(commission: Commission) -> int:
        """Return how many entries the review of a commission may file."""
        from config.nekopower_settings import TASK_AGENT_REVIEW_ENTRIES_WHEN_STOPPED, TASK_AGENT_REVIEW_MAX_ENTRIES

        if commission.status == "cancelled":
            return min(TASK_AGENT_REVIEW_ENTRIES_WHEN_STOPPED, TASK_AGENT_REVIEW_MAX_ENTRIES)
        return TASK_AGENT_REVIEW_MAX_ENTRIES

    async def _review_messages(
        self,
        commission: Commission,
        events: list[LedgerEvent],
        children: dict[str, list[LedgerEvent]] | None = None,
    ) -> list[dict[str, str]]:
        from config.nekopower_settings import (
            DISPATCH_TEXT_MAX_TOKENS,
            DISPATCH_USER_TEXT_MAX_TOKENS,
            SPACE_ENTRY_TITLE_MAX_TOKENS,
            TASK_AGENT_REVIEW_CARD_MAX_TOKENS,
            TASK_AGENT_REVIEW_FILED_MAX_TOKENS,
            TASK_AGENT_REVIEW_INDEX_MAX_TOKENS,
            TASK_AGENT_REVIEW_INPUT_MAX_TOKENS,
            TASK_AGENT_REVIEW_PROCESS_LINE_MAX_TOKENS,
            TASK_AGENT_REVIEW_PROCESS_MAX_TOKENS,
            TASK_AGENT_REVIEW_PROJECTS_MAX_TOKENS,
            TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower_space as texts
        from utils.tokenize import count_tokens, truncate_to_tokens

        children = children or {}
        nothing = texts.TASK_AGENT_REVIEW_NOTHING
        project = commission.project or DEFAULT_PROJECT
        # What it and its task agents filed and the space kept. A note that
        # was not kept is not on file: the review may still make it one.
        filed = [
            f"- {_cut(event.payload.get('title'), SPACE_ENTRY_TITLE_MAX_TOKENS)}"
            for event in [*events, *(event for theirs in children.values() for event in theirs)]
            if event.type in ("lesson", "feedback") and event.payload.get("title") and event.payload.get("kept", True)
        ]
        # The ones in use only: the name of an archived project is not
        # taken from a review, so it is not offered to one.
        projects = [
            f"- {item.name}: {item.description}" if item.description else f"- {item.name}"
            for item in await self._space.list_projects(include_archived=False)
            if item.name != DEFAULT_PROJECT
        ]
        system = texts.TASK_AGENT_REVIEW_SYSTEM_PROMPT.format(
            language=_LANGUAGES.get(commission.lang or "", "the language of the commission"),
            max_entries=self._entries_allowed(commission),
        )
        # Every step is cut by tokens: off the event loop, which a long
        # commission would otherwise hold while she is waiting to dispatch.
        process = await asyncio.to_thread(
            account, events, TASK_AGENT_REVIEW_PROCESS_MAX_TOKENS, TASK_AGENT_REVIEW_PROCESS_LINE_MAX_TOKENS, children
        )
        user = texts.TASK_AGENT_REVIEW_USER_TEMPLATE.format(
            dispatch_text=truncate_to_tokens(commission.dispatch_text, DISPATCH_TEXT_MAX_TOKENS),
            user_text=truncate_to_tokens(commission.user_text or nothing, DISPATCH_USER_TEXT_MAX_TOKENS),
            status=commission.status,
            result=truncate_to_tokens(commission.result_summary or nothing, TASK_AGENT_RESULT_SUMMARY_MAX_TOKENS),
            project=nothing if project == DEFAULT_PROJECT else project,
            card=truncate_to_tokens(await self._card_shown(commission), TASK_AGENT_REVIEW_CARD_MAX_TOKENS),
            process=process or nothing,
            filed=truncate_to_tokens("\n".join(filed), TASK_AGENT_REVIEW_FILED_MAX_TOKENS) or nothing,
            projects=truncate_to_tokens("\n".join(projects), TASK_AGENT_REVIEW_PROJECTS_MAX_TOKENS) or nothing,
            global_index=truncate_to_tokens(
                (await self._space.read_index(None)).strip(), TASK_AGENT_REVIEW_INDEX_MAX_TOKENS
            )
            or nothing,
            project_index=truncate_to_tokens(
                (await self._space.read_index(project)).strip(), TASK_AGENT_REVIEW_INDEX_MAX_TOKENS
            )
            or nothing,
        )
        # The parts have caps of their own that add up to less; this is what holds whatever they are.
        room = TASK_AGENT_REVIEW_INPUT_MAX_TOKENS - count_tokens(system)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": truncate_to_tokens(user, max(room, 0))},
        ]

    async def _carded(self, commission: Commission) -> Session | None:
        """Return the session whose card the review of a commission writes; None when it writes none.

        The session the commission was worked on in. Not a copy of a
        session: a copy answers and is done with, and what was carried on
        in one says nothing of what the session itself takes.
        """
        session = await self._ledger.get_session(commission.session_id)
        if session is None or session.kind == "fork":
            return None
        return session

    async def _card_shown(self, commission: Commission) -> str:
        """Return the card of a commission's session as the review is shown it, with what its project is for."""
        from config.prompts import prompts_nekopower_space as texts

        try:
            session = await self._carded(commission)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the review is written all the same, without a card
            # What goes wrong before the model is asked would be put down
            # as a review that failed, and a commission is reviewed once.
            logger.warning("the card of a session could not be read for its review (%s)", type(exc).__name__)
            session = None
        if session is None:
            return texts.TASK_AGENT_REVIEW_NO_CARD
        nothing = texts.TASK_AGENT_REVIEW_NOTHING
        about, about_by = "", ""
        project = commission.project or DEFAULT_PROJECT
        if project != DEFAULT_PROJECT:
            try:
                found, read = await self._space.read_project(project)
            except (SpaceError, OSError, ValueError):
                found, read = None, False
            if not read:
                # The model is shown no description, and what it writes of
                # one is then not written (``_keep_card``): it would replace
                # words it never read. A record that cannot be read just now
                # raises nothing: the project shows without a description.
                self._about_unread.add(commission.id)
            elif found is not None:
                about, about_by = found.description, found.description_by
        # A line the user wrote, or the session said of itself, is not a
        # review's to write (``Ledger.write_card``): the model is told so,
        # and spends nothing on a line that would be dropped.

        def shown(text: str, by: str) -> str:
            return (text or nothing) + (texts.TASK_AGENT_REVIEW_CARD_KEPT if by in ("user", "self") else "")

        return texts.TASK_AGENT_REVIEW_CARD.format(
            title=shown(session.title, session.title_by),
            duty=shown(session.duty, session.duty_by),
            summary=shown(session.summary, session.summary_by),
            description=shown(about, about_by),
        )

    async def _keep_card(self, commission: Commission, data: dict[str, Any], project: str) -> list[str]:
        """Write the card a review answered with; returns the lines that were written.

        The title, what the session takes and its summary go to the
        session's card (``Ledger.write_card``), and what the project is
        for to the project's record (``TaskAgentSpace.describe_project``),
        each as written by a review: a line the user wrote stays as it
        is, and so does what the session said it takes. A line the model left empty, or gave as something other than
        a text, is left alone. A card that is missing or is not an object
        writes nothing; the review itself is kept all the same.
        """
        card = data.get("card")
        if not isinstance(card, dict):
            return []
        session = await self._carded(commission)
        if session is None:
            return []
        lines = {
            name: redact(card[name])
            for name in CARD_FIELDS
            if isinstance(card.get(name), str) and card[name].strip()
        }
        written: list[str] = []
        if lines:
            try:
                _kept, done = await self._ledger.write_card(session.id, by="review", **lines)
            except ValueError as exc:
                if str(exc) != "ended":
                    raise
                # Its task agent was given another session since the commission ended: none of this is written.
                done = ()
            written.extend(done)
        about = card.get("description")
        # Only of the project the commission was filed under from the start,
        # which is the one whose description the model was shown. One the
        # review itself files it under (``_target_project``) it saw nothing
        # of: what it wrote would replace words it never read. (A project
        # the review makes gets its description there.)
        if (
            isinstance(about, str)
            and about.strip()
            and commission.project == project
            and commission.id not in self._about_unread
        ):
            try:
                if await self._space.describe_project(project, about, by="review") is not None:
                    written.append("description")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the lines of the card that were written stay on record
                logger.warning("what a project is for could not be written from a review (%s)", type(exc).__name__)
        return written

    async def _target_project(self, commission: Commission, data: dict[str, Any]) -> str:
        """Return the project a review is kept under: one that is there, when the review names it.

        A commission that was filed under a project when it started stays
        there. One of ``_daily`` goes where the review says, if it names a
        project that is there; a name that cannot be a directory name is
        ignored. So is the name of an archived project: what a model
        answered does not bring a project back from the archive, only
        naming it in a commission does.

        A project that is not there is not made of one commission: a
        project comes of the same job coming up again (``families.py``).
        What the review would have called it is put on record with the
        commission (``project_suggested``), and is what the project is
        called should its task agent become one later.
        """
        from config.nekopower_settings import SPACE_PROJECT_NAME_MAX_TOKENS

        current = commission.project or DEFAULT_PROJECT
        if current != DEFAULT_PROJECT:
            return current
        named = data.get("project")
        if not isinstance(named, str):
            return current
        name = _cut(named, SPACE_PROJECT_NAME_MAX_TOKENS).rstrip(" .")
        if not name or name.startswith(("_", ".")):
            # Names that begin so are the host's own (``_daily``) or hidden.
            return current
        try:
            safe_segment(name, "project")
        except ValueError:
            return current
        # Whether the name is an archived project's is looked at by the
        # space, under its lock: a listing read here could be of a moment
        # before the project was archived. A commission the user stopped
        # joins a project that is there and makes none: it was often stopped
        # because it went wrong, and the line a new project gets in the index
        # of all projects would be what a model made of that.
        project = await self._space.open_project(
            name,
            description=str(data.get("project_description") or ""),
            workdir=commission.workdir,
            at=commission.ended_at,
            unless_archived=True,
            unless_new=True,
            description_by="review",
        )
        if project is not None:
            return project.name
        if commission.status != "cancelled":
            # (One the user stopped was often stopped because it went wrong:
            # what a model made of that names nothing.)
            try:
                await self._ledger.append_event(
                    commission.id,
                    "project_suggested",
                    {"name": name, "description": " ".join(str(data.get("project_description") or "").split())},
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - a name for later, no more
                logger.warning("noting what a review would call a project failed", exc_info=True)
        return current

    async def _keep_review(
        self, commission: Commission, data: dict[str, Any], children: tuple[str, ...] = ()
    ) -> dict[str, Any]:
        """Keep what the model answered: the review, its entries, the project. Returns the ``review`` event.

        ``children`` are the commissions of the task agents it started.
        """
        from config.nekopower_settings import (
            TASK_AGENT_REVIEW_ENTRY_CONTENT_MAX_TOKENS,
            TASK_AGENT_REVIEW_TEXT_MAX_TOKENS,
        )
        text = _whole_sentences(data.get("review"), TASK_AGENT_REVIEW_TEXT_MAX_TOKENS)
        if not text:
            return {"status": "failed", "reason": "empty"}
        current = commission.project or DEFAULT_PROJECT
        try:
            project = await self._target_project(commission, data)
        except (SpaceError, OSError, ValueError) as exc:
            # The project it names cannot be opened (its record cannot be
            # read, say). The review is not lost over that: it is kept
            # where the commission is.
            logger.warning("the project a review names could not be opened (%s); it stays where it is", type(exc).__name__)
            project = current
        refiled: list[str] = []
        if project != current:
            # It belongs to a project after all. What it and its task agents
            # filed while it was one of ``_daily`` goes with it: the model
            # was told not to repeat that, so it would be in no index of the
            # project. Isolate failures per source scope so an unwritable topic
            # never aborts refiling of remaining scopes.
            refile_sources: list[str] = [current]
            if current == DEFAULT_PROJECT:
                list_topics = getattr(self._space, "list_stray_topics", None)
                if callable(list_topics):
                    try:
                        for topic_slug, _summary, _mtime in await list_topics():
                            if topic_slug != DEFAULT_STRAY_TOPIC:
                                refile_sources.append(stray_scope(topic_slug))
                    except (SpaceError, OSError) as exc:
                        logger.warning(
                            "listing stray topics while refiling commission %s failed (%s)",
                            commission.id,
                            type(exc).__name__,
                        )
            failed_refile_sources: list[str] = []
            for src_scope in refile_sources:
                try:
                    refiled.extend(
                        await self._space.refile_entries(commission.id, src_scope, project, also=children)
                    )
                except (SpaceError, OSError) as exc:
                    failed_refile_sources.append(src_scope)
                    logger.warning(
                        "what commission %s filed in %s could not be moved to %s (%s)",
                        commission.id,
                        src_scope,
                        project,
                        type(exc).__name__,
                    )
            if failed_refile_sources:
                logger.warning(
                    "commission %s left unmoved entries in %s; retry or inspect manually",
                    commission.id,
                    ", ".join(failed_refile_sources),
                )
        kept: list[str] = []
        # The pending entries what it made went into, by where they are.
        pending: list[tuple[str | None, str]] = []
        entries = data.get("entries")
        bases = await self._space.evidence_bases(commission.workdir, project)
        external_tainted = bool(self._is_tainted is not None and self._is_tainted(commission))
        if not external_tainted:
            external_tainted = await self._ledger.commission_is_space_tainted(
                commission.id,
                include_descendants=True,
                extra_commission_ids=tuple(children),
            )
        for item in (entries if isinstance(entries, list) else [])[: self._entries_allowed(commission)]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "").strip().lower()
            everywhere = str(item.get("scope") or "").strip().lower() == "global" and kind != "progress"
            waits: list[str] = []
            try:
                # Judged like a note of a task agent: the model read an
                # account and checked nothing, so what it made for the
                # project takes effect when a file it gives, or one its
                # words name, exists where the commission worked, and waits
                # to be seen again otherwise. A global one waits whatever
                # files it names, which are kept for reference only
                # (``propose_entry``). When the commission or its lineage
                # ingested external untrusted content, apply the same
                # pending-only / local-evidence taint constraint as direct
                # ``note_lesson`` submissions.
                entry, _created = await self._space.propose_entry(
                    None if everywhere else project,
                    title=str(item.get("title") or ""),
                    content=_whole_sentences(item.get("content"), TASK_AGENT_REVIEW_ENTRY_CONTENT_MAX_TOKENS),
                    kind=kind if kind in ENTRY_TYPES else "lesson",
                    description=str(item.get("description") or ""),
                    source=commission.id,
                    observer=commission.parent_id or commission.id,
                    bases=bases,
                    evidence=item.get("evidence") or (),
                    waits=waits,
                    external_tainted=external_tainted,
                )
            except (SpaceError, OSError) as exc:
                logger.warning("an entry of a review could not be kept (%s)", type(exc).__name__)
                continue
            if entry is None:
                pending.extend((None if everywhere else project, name) for name in waits)
                continue
            kept.append(entry.id if everywhere else f"{project}/{entry.id}")
        # As it stands now: a later entry of the same review may have had
        # an earlier one take effect (the same note, with a file this time).
        in_effect = set(kept)
        maybe = {
            (layer, name) for layer, name in pending if (name if layer is None else f"{layer}/{name}") not in in_effect
        }
        await self._space.write_review(project, commission, text, entries=tuple(kept))
        # Or it went into another entry, and is no file any more: only
        # what still waits is counted. One by one, by its own file: one
        # that is known to wait no longer is left out, and one that
        # cannot be read just now is counted as it was noted. Counted
        # once the review is written: writing it waits its turn, and a
        # guess may take effect while it does.
        still: set[tuple[str | None, str]] = set()
        for layer in {layer for layer, _name in maybe}:
            names = {name for at, name in maybe if at == layer}
            try:
                there = await self._space.still_pending(layer, names)
            except (SpaceError, OSError):
                there = names
            still.update((layer, name) for name in there)
        waiting = len(still)
        outcome: dict[str, Any] = {"status": "written", "project": project, "entries": kept}
        # The card of its session, from the same answer. Whatever goes
        # wrong with it, the review is written and stays.
        try:
            carded = await self._keep_card(commission, data, project)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the review is kept without it
            logger.warning("the card a review wrote could not be kept (%s)", type(exc).__name__)
            carded = []
        if carded:
            outcome["card"] = carded
        if waiting:
            # Made by the review and not in effect yet: pending entries, in no index and not among its entries.
            outcome["waiting"] = waiting
        if refiled:
            outcome["refiled"] = [f"{project}/{entry_id}" for entry_id in refiled]
        return outcome

    def _unreviewed(self, conn: sqlite3.Connection, since: float, before: float, limit: int) -> list[str]:
        """Return the oldest commissions that ended between two times and have no review. Blocking.

        It reads every commission once and, of each one that ended between
        the two times, its events until a review is found. That is as much
        as a round of tidying reads anyway, it is done once a round and not
        on the event loop, and the times are no further apart than sessions
        are kept. So it is left without an index of its own.
        """
        rows = conn.execute(
            "SELECT c.id FROM commissions c WHERE c.route = 'task_agent' AND c.parent_id IS NULL "
            "AND c.status IN ('done', 'failed', 'cancelled') AND c.updated_at >= ? AND c.updated_at <= ? "
            "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.commission_id = c.id AND e.type = 'review') "
            "ORDER BY c.updated_at ASC LIMIT ?",
            (since, before, limit),
        ).fetchall()
        return [str(row["id"]) for row in rows]

    async def _late_reviews(self, now: float, since: float) -> None:
        """Review commissions that ended a day ago and have no review: failed ones, and ones a shutdown cut off."""
        from config.nekopower_settings import (
            SPACE_TRANSCRIPT_KEPT_SECONDS,
            TASK_AGENT_REVIEW_ENABLED,
            TASK_AGENT_REVIEW_FAILED_AFTER_SECONDS,
            TASK_AGENT_REVIEWS_LOOKED_AT_PER_UPKEEP,
            TASK_AGENT_REVIEWS_PER_UPKEEP,
        )

        if self._llm is None or not TASK_AGENT_REVIEW_ENABLED:
            return
        earliest = max(since, now - SPACE_TRANSCRIPT_KEPT_SECONDS)
        before = now - TASK_AGENT_REVIEW_FAILED_AFTER_SECONDS
        if before < earliest:
            return
        # The oldest first: they are the ones that would otherwise be too
        # old for a review by the next round. A round looks at more of them
        # than it has a model write about, because one that is too short to
        # review is done with at no cost; taken with the newest first and
        # counted alike, a day on which many commissions failed at once
        # would keep the ones worth a review waiting until they are too old.
        due = await self._ledger.run(
            lambda conn: self._unreviewed(conn, earliest, before, TASK_AGENT_REVIEWS_LOOKED_AT_PER_UPKEEP)
        )
        written = 0
        for commission_id in due:
            if written >= TASK_AGENT_REVIEWS_PER_UPKEEP:
                break
            if await self.review(commission_id) in _MODEL_WROTE:
                written += 1

    # -- tidying ----------------------------------------------------------

    async def tidy(self, *, force: bool = False) -> bool:
        """Run one round of tidying if one is due. Returns whether it ran."""
        from config.nekopower_settings import SPACE_UPKEEP_INTERVAL_SECONDS

        if self._closed or self._tidying:
            return False
        self._tidying = True
        try:
            now = self._clock()
            try:
                state = await self._space.read_state()
            except OSError:
                # Not begun from nothing: that would forget how far the
                # cleaning got and from when on commissions are reviewed.
                logger.warning("what the task agent space keeps about its upkeep cannot be read; no tidying this time")
                return False
            if self._last_upkeep is None:
                stored = state.get("upkeep_at")
                self._last_upkeep = float(stored) if isinstance(stored, (int, float)) else 0.0
            if self._last_upkeep > now:
                # The clock was ahead when that was written and has been set
                # back since. Waited out, nothing would be tidied until the
                # time catches up with it.
                self._last_upkeep = 0.0
            if not force and now - self._last_upkeep < SPACE_UPKEEP_INTERVAL_SECONDS:
                return False
            since = state.get("since")
            if not isinstance(since, (int, float)):
                # The first round ever: commissions that ended before this
                # host was started are not reviewed after the fact. The ones
                # it saw end are, among them the one this round follows.
                since = self._watching_since
            try:
                await self._space.write_state(upkeep_at=now, since=since)
            except OSError:
                # Read a moment ago, not now. The round is not counted as
                # done: the next commission that ends starts one.
                logger.warning("what the task agent space keeps about its upkeep cannot be written; no tidying this time")
                return False
            self._last_upkeep = now
            steps: list[tuple[str, Callable[[], Any]]] = [
                # First, and with no model: what is archived and reviewed
                # after it reads indexes that no longer list what expired.
                ("call audit", lambda: self._ledger.run(lambda conn: call_audit.reclaim(conn, now))),
                ("evidence", self._check_evidence),
                ("late reviews", lambda: self._late_reviews(now, float(since))),
                ("archiving", lambda: self._archive_idle(now)),
                ("unused entries", self._expire_unused),
                ("cold transcripts", lambda: self._archive_cold_transcripts(now)),
                ("old sessions", lambda: self._clean_sessions(now, state)),
            ]
            if self._reap_work_dirs is not None:
                steps.append(("old work dirs", lambda: self._reap_work_dirs(now, state)))
            if self._reap_worktrees is not None:
                steps.append(("old worktrees", lambda: self._reap_worktrees(now, state)))
            if self._reap_governance is not None:
                steps.append(("expired governance", lambda: self._reap_governance()))
            if self._reap_shared_artifacts is not None:
                steps.append(("expired shared artifacts", lambda: self._reap_shared_artifacts()))
            if self._consolidate_channels is not None:
                steps.append(("channel consolidation", lambda: self._consolidate_channels()))
            # Last: it looks over what the steps before left.
            steps.append(("entries", lambda: self._consolidate(now, state)))
            for name, step in steps:
                try:
                    await step()
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the other steps still run
                    logger.exception("tidying the task agent space failed at: %s", name)
            return True
        finally:
            self._tidying = False

    async def _check_evidence(self) -> None:
        """Have the space look whether the files its entries rest on are still there; see ``TaskAgentSpace.check_evidence``."""
        outcome = await self._space.check_evidence()
        if any(outcome.values()):
            logger.info(
                "task agent space: %d entries expired, %d are in effect again, %d pending ones were removed",
                outcome.get("expired", 0),
                outcome.get("restored", 0),
                outcome.get("dropped", 0),
            )

    async def _expire_unused(self) -> None:
        """Expire long-unused zero-read non-verified host entries in actively read layers (zero LLM calls)."""
        expire_fn = getattr(self._space, "expire_unused_entries", None)
        if not callable(expire_fn):
            return
        outcome = await expire_fn()
        expired = int((outcome or {}).get("expired") or 0)
        if expired > 0:
            logger.info("task agent space: %d unused zero-read entries expired", expired)

    async def _archive_messages(self, project: Project) -> list[dict[str, str]]:
        from config.nekopower_settings import (
            SPACE_ARCHIVE_INDEX_MAX_TOKENS,
            SPACE_ARCHIVE_INPUT_MAX_TOKENS,
            SPACE_ARCHIVE_MAX_ENTRIES,
            SPACE_ARCHIVE_REVIEW_MAX_TOKENS,
            SPACE_ARCHIVE_REVIEWS,
            SPACE_ARCHIVE_REVIEWS_MAX_TOKENS,
            TASK_AGENT_REVIEW_INDEX_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower_space as texts
        from nekopower.host.space import _date
        from utils.tokenize import count_tokens, truncate_to_tokens

        nothing = texts.TASK_AGENT_REVIEW_NOTHING
        reviews = [
            f"- {review.title} ({review.status}): {_cut(review.content, SPACE_ARCHIVE_REVIEW_MAX_TOKENS)}"
            for review in await self._space.list_reviews(project.name, with_content=True, limit=SPACE_ARCHIVE_REVIEWS)
        ]
        system = texts.SPACE_ARCHIVE_SYSTEM_PROMPT.format(
            language="the language its index and reviews are written in",
            max_entries=SPACE_ARCHIVE_MAX_ENTRIES,
        )
        user = texts.SPACE_ARCHIVE_USER_TEMPLATE.format(
            name=project.name,
            description=project.description or nothing,
            workdir=project.workdir or nothing,
            commissions=project.commissions,
            last=_date(project.last_commission_at),
            index=truncate_to_tokens((await self._space.read_index(project.name)).strip(), SPACE_ARCHIVE_INDEX_MAX_TOKENS)
            or nothing,
            reviews=truncate_to_tokens("\n".join(reviews), SPACE_ARCHIVE_REVIEWS_MAX_TOKENS) or nothing,
            global_index=truncate_to_tokens(
                (await self._space.read_index(None)).strip(), TASK_AGENT_REVIEW_INDEX_MAX_TOKENS
            )
            or nothing,
        )
        room = SPACE_ARCHIVE_INPUT_MAX_TOKENS - count_tokens(system)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": truncate_to_tokens(user, max(room, 0))},
        ]

    async def _summarize(self, project: Project) -> dict[str, Any] | None:
        """Return the model's summary of a project, or None when it gave nothing usable."""
        async with self._lock():
            try:
                raw = await self._llm.complete(TIER_ARCHIVE, await self._archive_messages(project))
                # Of an answer that was cut off, what is whole is kept.
                data = _parse_object(raw) or _salvage(raw, "summary", ("line",))
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - counted, and tried again by a later round
                logger.warning("summarising project %s failed (%s)", project.name, type(exc).__name__)
                return None
        if data is None or not str(data.get("summary") or "").strip():
            return None
        return data

    async def _archive_idle(self, now: float) -> None:
        """Archive the projects nothing was commissioned for in a while."""
        from config.nekopower_settings import (
            SPACE_ARCHIVE_MAX_ATTEMPTS,
            SPACE_ARCHIVE_MAX_ENTRIES,
            SPACE_ARCHIVE_SUMMARY_MAX_TOKENS,
            SPACE_ARCHIVES_PER_UPKEEP,
            SPACE_PROJECT_DESCRIPTION_MAX_TOKENS,
            SPACE_PROJECT_IDLE_SECONDS,
            TASK_AGENT_REVIEW_ENTRY_CONTENT_MAX_TOKENS,
        )
        idle = [
            project
            for project in await self._space.list_projects(include_archived=False)
            if project.name != DEFAULT_PROJECT
            and project.last_commission_at > 0
            and now - project.last_commission_at >= SPACE_PROJECT_IDLE_SECONDS
        ]
        if not idle:
            return

        async def busy() -> set[Any]:
            return {item.project for item in await self._ledger.select(statuses=ACTIVE_STATUSES)}

        in_use = await busy()
        # A round asks for so many summaries and moves so many projects. The
        # two are counted apart: a project that is asked about and then
        # cannot be moved has used a summary, not a move, and one whose
        # summary is there already uses neither until it moves, so it does
        # not keep the ones after it from their turn.
        asked = moved = 0
        for project in idle:
            if moved >= SPACE_ARCHIVES_PER_UPKEEP:
                break
            if project.name in in_use or project.name in self._archive_unasked:
                continue
            # A summary written in an earlier round, when the project could
            # not be moved (a file in it was held open): the space kept it
            # and uses it, so the model is asked once, not once a round.
            kept = project.kept_summary() is not None
            held = self._summaries.get(project.name)
            if held is not None and (kept or held[:2] != (project.last_commission_at, project.commissions)):
                # In the record after all, or the project was used since: a
                # commission filed late can leave the time as it was, so the
                # number of commissions is looked at as well.
                del self._summaries[project.name]
                held = None
            ask = (
                not kept
                and held is None
                and self._llm is not None
                and project.archive_attempts < SPACE_ARCHIVE_MAX_ATTEMPTS
            )
            if ask and asked >= SPACE_ARCHIVES_PER_UPKEEP:
                continue
            data = None
            if ask:
                asked += 1
                data = await self._summarize(project)
                if data is None:
                    try:
                        attempts = await self._space.note_archive_attempt(project.name)
                    except (SpaceError, OSError) as exc:
                        # This project's trouble is not the next one's.
                        logger.warning("an attempt to archive a project could not be counted (%s)", type(exc).__name__)
                        self._archive_unasked.add(project.name)
                        continue
                    if attempts < SPACE_ARCHIVE_MAX_ATTEMPTS:
                        # Left where it is; a later round asks again.
                        continue
            summary = _whole_sentences((data or {}).get("summary"), SPACE_ARCHIVE_SUMMARY_MAX_TOKENS)
            line = _cut((data or {}).get("line"), SPACE_PROJECT_DESCRIPTION_MAX_TOKENS)
            if held is not None:
                _written_at, _commissions, summary, line = held
            elif summary:
                self._summaries[project.name] = (project.last_commission_at, project.commissions, summary, line)
            # What the summary says holds beyond the project is filed when
            # the summary is written, whether or not the project then moves:
            # a later try uses the summary that was kept and asks nothing,
            # so nothing is filed twice and nothing the model gave is lost.
            entries = (data or {}).get("entries")
            for item in (entries if isinstance(entries, list) else [])[:SPACE_ARCHIVE_MAX_ENTRIES]:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get("type") or "").strip().lower()
                try:
                    # Judged as what a review makes is; see ``_keep_review``.
                    # Nobody is named as having seen it: the summary is
                    # made from what the project's own commissions did,
                    # so it says again what one of them found and is no
                    # second sighting of it. It is global, so it waits
                    # whatever files it names, which are kept for
                    # reference only (``propose_entry``).
                    await self._space.propose_entry(
                        None,
                        title=str(item.get("title") or ""),
                        content=_whole_sentences(item.get("content"), TASK_AGENT_REVIEW_ENTRY_CONTENT_MAX_TOKENS),
                        kind=kind if kind in ENTRY_TYPES and kind != "progress" else "lesson",
                        description=str(item.get("description") or ""),
                        bases=[project.workdir] if project.workdir else [],
                        evidence=item.get("evidence") or (),
                    )
                except (SpaceError, OSError) as exc:
                    logger.warning("an entry of a project's summary could not be kept (%s)", type(exc).__name__)
            # The summary took a while. A commission taken up again meanwhile
            # shows in the ledger; one filed under the project meanwhile
            # shows in the project's own record, which the space looks at
            # under the same lock it moves the directory under.
            if project.name in await busy():
                continue
            try:
                archived = await self._space.archive_project(
                    project.name,
                    summary=summary,
                    description=line,
                    unless_touched_since=project.last_commission_at,
                    commissions=project.commissions,
                )
            except (SpaceError, OSError) as exc:
                # This project's trouble is not the next one's.
                logger.warning("archiving a project of the task agent space failed (%s)", type(exc).__name__)
                continue
            if archived is None:
                # In use after all, or it could not be moved; the space
                # kept the summary for the next try.
                continue
            moved += 1
            self._summaries.pop(project.name, None)
            logger.info("archived an idle project of the task agent space (summary: %s)", bool(summary) or kept)

    async def _consolidate(self, now: float, state: dict[str, Any]) -> None:
        """Have a model look over the layers in which an entry was added or changed since they were last looked over.

        A layer is looked over when it has ``SPACE_CONSOLIDATE_MIN_ENTRIES``
        entries the host made that have not expired, and one of those says
        something else than when it was last looked over (or was not there
        then): a new one, a pending one, one that was added to. One that
        only expired or came back has not changed what it says, and one
        that expired is not shown to the model at all. At most
        ``SPACE_CONSOLIDATE_LAYERS_PER_UPKEEP`` a round, the ones looked
        over longest ago first; the rest are looked over by a later round.

        What the entries said is remembered once a layer was looked over
        (``consolidated`` among what the space keeps about its upkeep): of
        each entry the model was shown, what it said then; of each one a
        change was made to, what it says after that, so the change is not
        taken for news by the next round. An entry that was not shown (the
        list was full) or that changed while the model looked keeps what
        was remembered of it before, and is news to the next round. So it
        is when the model's answer cannot be read: what it was shown is
        not asked about again. A layer the model cannot be asked about just
        now is asked about by a later round, after the other layers that
        wait had their turn.
        """
        from config.nekopower_settings import (
            SPACE_CONSOLIDATE_ENABLED,
            SPACE_CONSOLIDATE_LAYERS_PER_UPKEEP,
            SPACE_CONSOLIDATE_MAX_PARSE_FAILURES,
            SPACE_CONSOLIDATE_MIN_ENTRIES,
        )

        if self._llm is None or not SPACE_CONSOLIDATE_ENABLED:
            return
        layers = await self._space.tidy_layers()
        kept_before = state.get("consolidated")
        # Of the layers there are: an archived project is looked over no more.
        keys = {_layer_key(layer) for layer in layers}
        kept: dict[str, Any] = {
            key: value
            for key, value in (kept_before.items() if isinstance(kept_before, dict) else ())
            if key in keys and isinstance(value, dict)
        }
        due: list[tuple[float, int, Layer, list[str], dict[str, str], set[str]]] = []
        state_updated = False
        for layer in layers:
            try:
                # With no model: what earlier tidying could not finish.
                await self._space.settle_tidied(layer)
            except (SpaceError, OSError, ValueError) as exc:
                logger.warning("what earlier tidying left could not be finished (%s)", type(exc).__name__)
            look = await self._layer_or_none(layer)
            if look is None:
                continue
            live = sorted(entry.id for entry in look.entries if entry.id in look.made and entry.status != ENTRY_EXPIRED)
            key = _layer_key(layer)
            record = kept.get(key, {})
            said = record.get("said")
            before = {k: value for k, value in said.items() if isinstance(value, str)} if isinstance(said, dict) else {}
            has_pending = bool(record.get("rules_pending_mark"))
            rules_mark_matches = bool(look.rules_mark) and record.get("rules_mark") == look.rules_mark
            has_tracked_checked = (
                (bool(look.rules_mark) and record.get("rules_pending_mark") == look.rules_mark)
                if has_pending
                else (rules_mark_matches and "rules_checked" in record)
            )
            prior_checked = (
                {
                    eid
                    for eid in (record.get("rules_checked") or ())
                    if isinstance(eid, str) and before.get(eid) == look.said.get(eid)
                }
                if has_tracked_checked
                else set()
            )
            restored_unchecked = (
                [eid for eid in live if eid not in prior_checked]
                if rules_mark_matches and ("rules_checked" in record or has_pending)
                else []
            )
            rules_changed = (
                bool(look.rules_mark)
                and (not rules_mark_matches or bool(restored_unchecked))
                and record.get("rules_failed_mark") != look.rules_mark
                and record.get("rules_truncated_mark") != look.rules_mark
            )
            prior_truncated = (
                {
                    eid
                    for eid in (record.get("rules_truncated_entries") or ())
                    if isinstance(eid, str) and before.get(eid) == look.said.get(eid)
                }
                if rules_changed and record.get("rules_pending_mark") == look.rules_mark
                else set()
            )
            if rules_changed and len(live) >= 1:
                unchecked = [eid for eid in live if eid not in prior_checked and eid not in prior_truncated]
                content_changed = [entry_id for entry_id in live if before.get(entry_id) != look.said.get(entry_id)]
                changed = list(dict.fromkeys([*unchecked, *content_changed]))
                if not changed:
                    if set(live) <= prior_checked:
                        kept[key] = {
                            **{
                                k: v
                                for k, v in record.items()
                                if k not in ("rules_pending_mark", "rules_checked", "rules_truncated_entries")
                            },
                            "rules_mark": look.rules_mark,
                            "rules_checked": sorted(eid for eid in prior_checked if eid in live),
                        }
                    else:
                        kept[key] = {
                            **record,
                            "rules_truncated_mark": look.rules_mark,
                        }
                    state_updated = True
                    continue
            else:
                if not look.rules_mark and len(live) < SPACE_CONSOLIDATE_MIN_ENTRIES:
                    continue
                if not live:
                    continue
                changed = [entry_id for entry_id in live if before.get(entry_id) != look.said.get(entry_id)]
                if not changed:
                    continue
            # When it was last looked over, or last tried: a layer the model
            # cannot be asked about does not keep the others from their turn.
            times = [record.get(name) for name in ("at", "tried")]
            at = max((float(value) for value in times if isinstance(value, (int, float))), default=0.0)
            due.append((at, len(due), look, changed, before, prior_checked))
        if state_updated and not due:
            try:
                await self._space.write_state(consolidated=kept)
            except OSError:
                logger.warning("what tidying looked over could not be kept; it is looked over again", exc_info=True)
        for _at, _order, look, changed, before, prior_checked in sorted(due, key=lambda item: item[:2])[:SPACE_CONSOLIDATE_LAYERS_PER_UPKEEP]:
            if self._closed:
                return
            key = _layer_key(look.project)
            record = kept.get(key, {})
            seen = await self._look_over(look, changed, now)
            after = await self._layer_or_none(look.project) if seen is not None else None
            if seen is None or after is None:
                # Asked again by a later round, after the others had their turn.
                kept[key] = {**record, "tried": now}
            else:
                shown, written, parsed_ok, whole_bodies, truncated_bodies, rules_truncated = seen
                if not parsed_ok:
                    cur_rules_key = look.rules_mark or ""
                    prev_failures = (
                        int(record.get("parse_failures") or 0)
                        if record.get("parse_failures_rules_mark", "") == cur_rules_key
                        else 0
                    )
                    failures = prev_failures + 1
                    if failures < SPACE_CONSOLIDATE_MAX_PARSE_FAILURES:
                        # Retry once on the next round instead of silently dropping all fresh entries.
                        kept[key] = {
                            **record,
                            "tried": now,
                            "parse_failures": failures,
                            "parse_failures_rules_mark": cur_rules_key,
                        }
                        try:
                            await self._space.write_state(consolidated=kept)
                        except OSError:
                            logger.warning("what tidying looked over could not be kept; it is looked over again", exc_info=True)
                        continue
                remembered = {**before, **{entry_id: look.said[entry_id] for entry_id in shown if entry_id in look.said}}
                # What a change wrote, while the file still says just that:
                # one saved over since is news to the next round.
                remembered.update(
                    {
                        entry_id: after.said[entry_id]
                        for entry_id, mark in written.items()
                        if mark is not None and after.marks.get(entry_id) == mark
                    }
                )
                for entry_id, mark in written.items():
                    if mark is None:
                        # Merged into another and still there (its file could
                        # not be removed), or named by a change that failed
                        # half way: news to the next round, which makes the
                        # change once more.
                        remembered.pop(entry_id, None)
                if parsed_ok:
                    rules_fields = self._rules_progress(
                        record,
                        look,
                        after,
                        whole_bodies,
                        prior_checked,
                        before=before,
                        written=written,
                        remembered=remembered,
                        rules_truncated=rules_truncated,
                        truncated_bodies=truncated_bodies,
                    )
                else:
                    # Retries exhausted on unreadable/truncated output: stop automatic
                    # retry spin for the shown entries, but NEVER commit ``rules_mark``
                    # as checked — record ``rules_failed_mark`` separately and prune
                    # ``rules_checked`` to IDs still matching their original checked content
                    # so stale IDs are never paired with newly written ``said`` values.
                    rules_fields: dict[str, Any] = {}
                    rec_has_pending = bool(record.get("rules_pending_mark"))
                    had_current_rules = bool(look.rules_mark) and (
                        record.get("rules_pending_mark") == look.rules_mark
                        or (not rec_has_pending and record.get("rules_mark") == look.rules_mark)
                    )
                    if had_current_rules:
                        if record.get("rules_mark") and record.get("rules_mark") != look.rules_mark:
                            rules_fields["rules_mark"] = record["rules_mark"]
                        still_valid_checked = sorted(
                            eid
                            for eid in prior_checked
                            if eid in after.said
                            and after.said.get(eid) == before.get(eid)
                            and remembered.get(eid) == before.get(eid)
                        )
                        if not rec_has_pending and record.get("rules_mark") == look.rules_mark and "rules_checked" not in record:
                            after_live = {
                                entry.id
                                for entry in after.entries
                                if entry.id in after.made and entry.status != ENTRY_EXPIRED
                            }
                            if all(
                                after.said.get(eid) == before.get(eid)
                                and remembered.get(eid) == before.get(eid)
                                for eid in after_live
                            ):
                                rules_fields["rules_mark"] = look.rules_mark
                            else:
                                rules_fields["rules_pending_mark"] = look.rules_mark
                                rules_fields["rules_checked"] = sorted(
                                    eid
                                    for eid in after_live
                                    if after.said.get(eid) == before.get(eid)
                                    and remembered.get(eid) == before.get(eid)
                                )
                        else:
                            # Keep pending state even when still_valid_checked is empty so
                            # modified/new entries stay unchecked for look.rules_mark instead
                            # of degrading into a legacy record without rules_checked.
                            rules_fields["rules_pending_mark"] = look.rules_mark
                            rules_fields["rules_checked"] = still_valid_checked
                    else:
                        # Preserve prior rules_mark/rules_pending_mark together with explicit
                        # pruned rules_checked (even when []) so newly written/modified said
                        # bodies are never paired with an old rules_mark on revert.
                        rules_fields.update(
                            self._preserve_prior_rules(
                                record,
                                after,
                                before,
                                written,
                                exclude_mark=look.rules_mark,
                                remembered=remembered,
                            )
                        )
                    if look.rules_mark and rules_fields.get("rules_mark") != look.rules_mark:
                        rules_fields["rules_failed_mark"] = look.rules_mark
                kept[key] = {
                    "at": now,
                    "parse_failures": 0,
                    **rules_fields,
                    # Of the entries that are there.
                    "said": {entry_id: value for entry_id, value in remembered.items() if entry_id in after.said},
                }
            try:
                await self._space.write_state(consolidated=kept)
            except OSError:
                logger.warning("what tidying looked over could not be kept; it is looked over again", exc_info=True)

    async def _layer_or_none(self, project: str | None) -> Layer | None:
        """Return a layer as tidying reads it (``TaskAgentSpace.read_layer``); None when it cannot be read.

        One layer that cannot be read (a project directory whose name is
        no name the space takes) does not keep the others from being
        looked over.
        """
        try:
            return await self._space.read_layer(project)
        except (SpaceError, OSError, ValueError) as exc:
            logger.warning("a layer of the task agent space could not be read for tidying (%s)", type(exc).__name__)
            return None

    async def _look_over(
        self, look: Layer, changed: list[str], now: float
    ) -> tuple[set[str], dict[str, str | None], bool, set[str], set[str], bool] | None:
        """Have the model look over one layer and make the changes it asks for that hold.

        Returns ``(shown, written, parsed_ok, whole_bodies, truncated_bodies, rules_truncated)``
        where ``parsed_ok`` is False when the model reply could not be parsed as
        an operations JSON list, ``whole_bodies`` contains ids whose full
        untruncated body was shown, ``truncated_bodies`` contains ids that
        exceeded the single-prompt body budget, and ``rules_truncated`` is True
        when ``look.rules`` did not fit whole in the consolidation prompt, or
        None when the model could not be asked.
        """
        from config.nekopower_settings import SPACE_CONSOLIDATE_MAX_OPERATIONS

        async with self._lock():
            messages, handles, shown, whole_bodies, truncated_bodies, rules_truncated = await asyncio.to_thread(
                _consolidate_messages_with_meta, look, changed, now
            )
            try:
                raw = await self._llm.complete(TIER_CONSOLIDATE, messages)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - asked again by a later round
                logger.warning("looking over the entries of the task agent space failed (%s)", type(exc).__name__)
                return None
        written: dict[str, str | None] = {}
        changes, complete = _changes_of_checked(raw)
        if changes is None or (not changes and not complete):
            logger.warning("what the model answered on looking over the entries could not be read (%d characters)", len(str(raw)))
            return shown, written, False, whole_bodies, truncated_bodies, rules_truncated
        marks = dict(look.marks)
        made = 0
        had_rejected = False
        had_unapplied = False
        had_overflow = len(changes) > SPACE_CONSOLIDATE_MAX_OPERATIONS
        for change in changes[:SPACE_CONSOLIDATE_MAX_OPERATIONS]:
            named = _named(change, handles)
            if named is None:
                had_rejected = True
                logger.info("tidying was asked for a change of no kind it makes, or of an entry it did not show")
                continue
            try:
                outcome, now_marks = await self._space.tidy_entries(
                    look.project, named, marks, rules_mark=look.rules_mark
                )
            except (SpaceError, OSError) as exc:
                had_unapplied = True
                logger.warning("a change tidying was asked for could not be made (%s)", type(exc).__name__)
                # It may have been made in part (a file could not be written
                # half way): the entries it names are news to the next round.
                for field_name in _CHANGES[named["op"]]:
                    if field_name == "by" and named.get("by_rules"):
                        continue
                    target_id = named[field_name]
                    written[target_id] = None
                    marks.pop(target_id, None)
                    whole_bodies.discard(target_id)
                continue
            if outcome != "made":
                had_unapplied = True
                logger.info("tidying did not make a change (%s): %s", named["op"], outcome)
                # Nothing was written: keep named entries unchecked for rule
                # reconciliation and bound retries via parse_failures.
                for field_name in _CHANGES[named["op"]]:
                    if field_name == "by" and named.get("by_rules"):
                        continue
                    whole_bodies.discard(named[field_name])
                continue
            made += 1
            if named["op"] == "merge":
                if named["from"] not in whole_bodies or named["into"] not in whole_bodies:
                    # Target body may contain text from an entry whose full body was
                    # not shown whole this pass (including when _tidy_merge normalizes
                    # direction); verify the surviving merged target on a later pass.
                    whole_bodies.discard(named["from"])
                    whole_bodies.discard(named["into"])
                    for merged_id in now_marks:
                        whole_bodies.discard(merged_id)
            written.update(now_marks)
            # The next change is checked against the entries as this one wrote them.
            for entry_id, mark in now_marks.items():
                if mark is None:
                    marks.pop(entry_id, None)
                else:
                    marks[entry_id] = mark
        if had_rejected:
            # Target of a rejected operation (e.g. a malformed handle like n01)
            # cannot be determined, so do not mark bodies or rules as verified.
            whole_bodies.clear()
        logger.info(
            "task agent space: looked over %d entries, %d of %d changes made",
            len(shown),
            made,
            len(changes),
        )
        return (
            shown,
            written,
            complete and not had_rejected and not had_overflow and not had_unapplied,
            whole_bodies,
            truncated_bodies,
            rules_truncated,
        )

    def _closed_long_ago(
        self, conn: sqlite3.Connection, after: float, after_id: str, until: float
    ) -> list[sqlite3.Row]:
        """Return a batch of old sessions nothing is going on in that come after ``(after, after_id)``, in that order.

        A session is as old as the last change of any commission in it
        (``last_active_at``), so one that a commission was worked on in
        lately keeps everything said in it, also by the commissions before
        that one. Nothing is going on in it when none of its commissions is
        under way or blocked (a blocked one is taken up again where it
        stopped): told by the commissions, as it always was, and not by
        what the session's own status says. One that was cleared already
        has nothing left. The id is part of the order and of where the
        scan stands: with the time alone, sessions that share one time and
        do not fit in one batch would be skipped by the next.
        """
        return conn.execute(
            "SELECT * FROM sessions WHERE status != 'cleared' "
            "AND NOT (kind = 'dialogue' AND status = 'running') "
            "AND (last_active_at > ? OR (last_active_at = ? AND id > ?)) AND last_active_at <= ? "
            "AND NOT EXISTS (SELECT 1 FROM commissions WHERE commissions.session_id = sessions.id "
            "AND commissions.status IN ('queued', 'working', 'waiting_user', 'blocked')) "
            "ORDER BY last_active_at ASC, id ASC LIMIT ?",
            (after, after, after_id, until, _CLEAN_BATCH),
        ).fetchall()

    @staticmethod
    def _is_trusted_session_dir(directory: Path, session_id: str) -> bool:
        """Return whether ``directory`` matches a trusted project/dialogue or legacy dialogue session path."""
        if directory.name != session_id:
            return False
        if directory.parent.name == "sessions":
            return True
        return directory.parent.name == "dialogue" and directory.parent.parent.name == "task_agents"

    @staticmethod
    def _clean_session_with_bytes(
        directory: Path, session_id: str, *, measure_fn: Any = None, handed: Handed = NOTHING_HANDED
    ) -> tuple[str, int]:
        """Remove what was said in a session and report ``(outcome, freed_bytes)``. Blocking.

        ``handed`` is what of its ``outputs/`` was handed over, which stays.
        """
        if not SpaceKeeper._is_trusted_session_dir(directory, session_id):
            return _NOTHING, 0
        removed = failed = False
        freed = 0
        for transcript_name in TRANSCRIPT_NAMES:
            transcript = directory / transcript_name
            try:
                if transcript.is_file() and not transcript.is_symlink():
                    size = 0
                    try:
                        size = int(transcript.lstat().st_size)
                    except OSError:
                        size = 0
                    transcript.unlink()
                    freed += size
                    removed = True
            except OSError:
                failed = True
                logger.warning("an old transcript could not be removed", exc_info=True)
        for beside in (directory / name for name in _beside_the_transcript()):
            try:
                # Goes with the transcript, and only once both plain and archived
                # copies are gone: a session that still has what was said goes on
                # with the system prompt it was opened with, and with the summary
                # that was made of it.
                gone = all(
                    not (directory / name).exists() and not (directory / name).is_symlink()
                    for name in TRANSCRIPT_NAMES
                )
                if gone and beside.is_file() and not beside.is_symlink():
                    size = 0
                    try:
                        size = int(beside.lstat().st_size)
                    except OSError:
                        size = 0
                    beside.unlink()
                    freed += size
                    removed = True
            except OSError:
                failed = True
                logger.warning("%s of an old session could not be removed", beside.name, exc_info=True)
        for kept_dir, stays in ((_OUTPUTS_NAME, handed), (JOURNAL_DIR_NAME, NOTHING_HANDED)):
            outputs = directory / kept_dir
            removed, failed, freed = SpaceKeeper._remove_kept_dir(outputs, measure_fn, removed, failed, freed, stays)
        if failed:
            return _NOT_REMOVED, freed
        return (_REMOVED if removed else _NOTHING), freed

    @staticmethod
    def _remove_kept_dir(
        outputs: Path, measure_fn: Any, removed: bool, failed: bool, freed: int, handed: Handed = NOTHING_HANDED
    ) -> tuple[bool, bool, int]:
        """Remove a directory a session's record keeps beside its transcript (tool output, the whole of its journal's texts).

        What of it was ``handed`` over stays where it is.
        """
        from nekopower.host.storage import nothing_but_handed, remove_dir_safely

        if handed:
            try:
                if not outputs.is_dir() or outputs.is_symlink() or nothing_but_handed(outputs, handed):
                    return removed, failed, freed
                gone, item_freed = remove_dir_safely(outputs, outputs.parent, handed=handed)
            except (OSError, ValueError):
                gone, item_freed = False, 0
            if not gone:
                logger.warning("old tool output could not be removed")
            return removed or gone, failed or not gone, freed + item_freed
        try:
            if outputs.is_dir() and not outputs.is_symlink():
                out_before = 0
                if measure_fn is not None:
                    try:
                        out_before = int(measure_fn(outputs, time.monotonic() + 0.25).bytes)
                    except (OSError, ValueError):
                        out_before = 0
                try:
                    shutil.rmtree(outputs)
                    freed += out_before
                    removed = True
                except OSError:
                    failed = True
                    logger.warning("old tool output could not be removed", exc_info=True)
                    if measure_fn is not None and out_before > 0:
                        try:
                            out_after = int(measure_fn(outputs, time.monotonic() + 0.25).bytes)
                        except (OSError, ValueError):
                            out_after = out_before
                        freed += max(0, out_before - out_after)
        except OSError:
            failed = True
            logger.warning("old tool output could not be removed", exc_info=True)
        return removed, failed, freed

    @staticmethod
    def _clean_session(directory: Path, session_id: str, handed: Handed = NOTHING_HANDED) -> str:
        """Remove what was said in a session; its working directory is not touched. Blocking.

        Only in a directory that is a session's by its place and name, and
        only what the runtime writes there: the transcript, the tool
        output it kept, and the system prompt the session was opened with.
        What was ``handed`` over from among that output stays.
        Returns ``removed``, ``nothing`` (there was nothing to remove) or
        ``not_removed`` (something is still there: held open by another
        program, say).
        """
        outcome, _freed = SpaceKeeper._clean_session_with_bytes(directory, session_id, handed=handed)
        return outcome

    def _clean_with_bytes(
        self, directory: Path, session_id: str, *, measure_fn: Any = None, handed: Handed = NOTHING_HANDED
    ) -> tuple[str, int]:
        """Remove what was said in a session, returning ``(outcome, freed_bytes)``."""
        outcome, freed = self._clean_session_with_bytes(directory, session_id, measure_fn=measure_fn, handed=handed)
        forget = self._forget_runtime_session
        if forget is None or not self._is_trusted_session_dir(directory, session_id):
            return outcome, freed
        try:
            if forget(directory) and outcome == _NOTHING:
                return _REMOVED, freed
        except OSError:
            logger.warning("what dsh kept of an old session could not be removed", exc_info=True)
            return _NOT_REMOVED, freed
        return outcome, freed

    def _clean(self, directory: Path, session_id: str, handed: Handed = NOTHING_HANDED) -> str:
        """Remove what was said in a session, wherever it is kept. Blocking; returns what ``_clean_session`` does.

        The built-in runtime keeps it in the session directory
        (``_clean_session``). For a session that ran in dsh it is in the home
        of dsh, which never removes it: the host does, here.
        """
        outcome = self._clean_session(directory, session_id, handed)
        forget = self._forget_runtime_session
        if forget is None or not self._is_trusted_session_dir(directory, session_id):
            return outcome
        try:
            if forget(directory) and outcome == _NOTHING:
                return _REMOVED
        except OSError:
            logger.warning("what dsh kept of an old session could not be removed", exc_info=True)
            return _NOT_REMOVED
        return outcome

    async def _clean_one(self, session_id: str, until: float, handed: HandedRecord | None = None) -> str:
        """Clean one session the query found, if it is still to be cleaned."""
        outcome, _freed = await self._clean_one_result(session_id, until, handed=handed)
        return outcome

    async def _handed_in(self, outputs: Path, record: HandedRecord) -> Handed:
        """Return what of the ``outputs/`` of a session that is held was handed over."""
        if not await asyncio.to_thread(outputs.is_dir):
            # (Read all the same: where it cannot be, nothing is removed in this round, not even of this one.)
            await record.all()
            return NOTHING_HANDED
        return await record.under(outputs)

    async def _clean_one_result(
        self, session_id: str, until: float, *, measure_fn: Any = None, handed: HandedRecord | None = None
    ) -> tuple[str, int]:
        """Clean one session under its file hold, optionally estimating removed bytes once held.

        Held against a commission being started in it for as long as its
        files are removed, and looked up again once it is held: a session
        that a commission was taken up in between the query and now is at
        work on that very transcript. Once what was said is gone the
        session is ``cleared``: it can still be gone on with, from nothing
        but its working directory. The files it handed over stay (``handed``:
        what is on record of them, where that was read for a whole round).
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        handed = handed or HandedRecord(self._ledger)
        if self._hold_files is not None and not self._hold_files(session_id):
            # In use, or on its way to be. Not passed over: a session whose
            # commission fails to be taken up before its status changes is
            # as old as it was, and the scan does not come by it again. It
            # is looked at again next round; one that went on to work and
            # was closed anew is dropped then, being young.
            return _NOT_REMOVED, 0
        copies_freed = 0
        try:
            current = await self._ledger.get_session(session_id)
            if current is None or current.status == "cleared" or current.last_active_at > until:
                return _NOTHING, 0
            if current.kind == "dialogue" and current.status == "running":
                return _SKIPPED, 0
            if await self._ledger.select(session_id=session_id, statuses=ACTIVE_STATUSES, limit=1):
                return _SKIPPED, 0
            # What was copied from it goes with it, and first: a session
            # made from this one (``fork_session``) holds what was said
            # here, is of no use once this one starts over from nothing,
            # and reads what this one kept of long tool output where it
            # is. While a copy is in use this session stays as it is, and
            # is looked at again next round.
            copies_ok, copies_freed = await self._clean_copies_result(current.id, measure_fn=measure_fn, handed=handed)
            if not copies_ok:
                return _NOT_REMOVED, copies_freed
            directory = Path(await asyncio.to_thread(self._session_dir_of, current))
            if self._written_out is not None:
                # Held: nothing more is handed over for it. What was handed over before is
                # written first, and does not bring back what is removed below. After the look at
                # its commissions: one that became another session's before it takes its long texts
                # along on that same thread, and they are not removed here on their way.
                await self._written_out()
            stays = await self._handed_in(directory / _OUTPUTS_NAME, handed)
            use_direct_bytes = (
                measure_fn is not None
                and self._clean_session is SpaceKeeper._clean_session
                and self._record_bytes is SpaceKeeper._record_bytes
                and getattr(self._clean, "__func__", None) is SpaceKeeper._clean
            )
            if use_direct_bytes:
                # A thread cannot be stopped. Cancelled (the host shutting down),
                # this still waits for the removing to finish before the hold
                # below is given back and before shutting down goes on: nothing
                # opens the session while its files are still being removed.
                outcome, item_freed = await to_thread_through_cancellation(
                    self._clean_with_bytes, directory, current.id, measure_fn=measure_fn, handed=stays
                )
                if outcome == _REMOVED:
                    # With the session, and with each commission of it.
                    await asyncio.shield(self._ledger.mark_session_cleared(current.id))
                return outcome, item_freed + copies_freed
            est = 0
            if measure_fn is not None:
                try:
                    est = await asyncio.to_thread(self._record_bytes, directory, measure_fn)
                except (OSError, ValueError):
                    est = 0
            # A thread cannot be stopped. Cancelled (the host shutting down),
            # this still waits for the removing to finish before the hold
            # below is given back and before shutting down goes on: nothing
            # opens the session while its files are still being removed.
            outcome = await to_thread_through_cancellation(self._clean, directory, current.id, stays)
            if outcome == _REMOVED:
                # With the session, and with each commission of it.
                await asyncio.shield(self._ledger.mark_session_cleared(current.id))
                return outcome, est + copies_freed
            if outcome == _NOT_REMOVED and measure_fn is not None and est > 0:
                try:
                    remaining = await asyncio.to_thread(self._record_bytes, directory, measure_fn)
                except (OSError, ValueError):
                    remaining = est
                return outcome, max(0, est - remaining) + copies_freed
            return outcome, copies_freed
        except (OSError, ValueError):
            logger.warning("an old session could not be looked at", exc_info=True)
            return _NOT_REMOVED, copies_freed
        finally:
            if self._release_files is not None:
                self._release_files(session_id)

    async def _clean_copies(self, session_id: str) -> bool:
        """Remove what was said in the sessions copied from a session. False while one of them is in use."""
        ok, _freed = await self._clean_copies_result(session_id)
        return ok

    async def _clean_copies_result(
        self, session_id: str, *, measure_fn: Any = None, handed: HandedRecord | None = None
    ) -> tuple[bool, int]:
        """Remove transcripts of copied sessions, returning ``(all_clean, freed_bytes)``."""
        freed = 0
        for copy in await self._ledger.forks_of(session_id):
            if copy.status == "cleared":
                continue
            # By what became of it just now, not by asking again whether a
            # commission is under way in it: that may have changed since.
            outcome, copy_freed = await self._clean_one_result(
                copy.id, float("inf"), measure_fn=measure_fn, handed=handed
            )
            freed += copy_freed
            if outcome in (_NOT_REMOVED, _SKIPPED):
                return False, freed
        return True, freed

    async def clear_session(self, session_id: str) -> bool:
        """Remove what was said in a session now, however lately it was in use. Returns whether nothing of it is left.

        For a session whose owner is done with it (a copy that was made to
        ask something). As when an old session is cleaned: only what the
        runtime wrote into the session's own directory, never its working
        directory; not while a commission is at work in it or waits for
        it; and the session is ``cleared`` afterwards.
        """
        if self._session_dir_of is None:
            return False
        # Removed, or nothing was there. Not: in use, or left alone for a
        # commission that is still under way in it.
        return await self._clean_one(session_id, float("inf")) in (_REMOVED, _NOTHING)

    @staticmethod
    def _confirmed_line(state: dict[str, Any], now: float, due: float) -> tuple[float | None, bool]:
        """Return up to when sessions may be cleaned in this round (None: nothing yet), and whether to note anew.

        What is removed here cannot be brought back, and whether a session
        is old is read off the clock of the computer. A clock that jumps a
        month ahead (the user sets the date, or the board's battery is
        flat) makes every session look old at once. So one reading is not
        enough: a round only notes what is old by its clock, and a later
        round, one interval of tidying after it at the least, removes what
        is old by both. A clock that was wrong for a moment is right again
        by then, and what it called old is not; one that went back is seen
        by the note being of a time still to come, and the note is not used.

        A note that is too new to be used stays as it is, so that rounds
        in quick succession do not keep putting off the one that uses it.
        """
        from config.nekopower_settings import SPACE_UPKEEP_INTERVAL_SECONDS

        noted, seen_at = state.get("sessions_due_until"), state.get("sessions_due_seen_at")
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in (noted, seen_at)):
            return None, True
        if seen_at > now:
            # By a clock that was ahead of this one.
            return None, True
        if seen_at > now - SPACE_UPKEEP_INTERVAL_SECONDS:
            return None, False
        return min(float(noted), due), True

    async def _clean_sessions(self, now: float, state: dict[str, Any]) -> None:
        """Remove what was said in sessions nothing was worked on in for a long time."""
        from config.nekopower_settings import SPACE_TRANSCRIPT_KEPT_SECONDS

        if self._session_dir_of is None:
            return
        stored = state.get("sessions_cleaned_until")
        after = float(stored) if isinstance(stored, (int, float)) else 0.0
        # Where the scan stands among commissions of that very time; empty
        # when all of them are done with.
        stored_id = state.get("sessions_cleaned_id")
        after_id = stored_id if isinstance(stored_id, str) else ""
        due = now - SPACE_TRANSCRIPT_KEPT_SECONDS
        until, note = self._confirmed_line(state, now, due)
        if note:
            # What is old by the clock of this round, for a later one to confirm.
            await self._space.write_state(sessions_due_until=due, sessions_due_seen_at=now)
        if until is None:
            return
        if after > until:
            # The scan stands beyond what is old by now: it got there by a
            # clock that was ahead (or sessions are kept longer than they
            # were). Sessions that were closed since, by the clock as it is
            # now, lie before where it stands and would never be come by.
            # So it begins anew; what it comes by a second time has nothing
            # left to remove.
            after, after_id = 0.0, ""
        # Looked at is not cleaned. A session whose files could not be
        # removed (held open by another program) is remembered by itself
        # and tried again every round, while the scan moves on: holding the
        # scan back at it would keep every later session waiting behind a
        # file that may never let go.
        remembered = state.get("sessions_to_retry")
        waiting = [str(item) for item in remembered if isinstance(item, str)] if isinstance(remembered, list) else []
        # Every one of them stays remembered until its files are gone; a
        # round tries a batch of them, and those that fail again go to the
        # back, so the others get their turn.
        still: list[str] = waiting[_CLEAN_BATCH:]
        handed = HandedRecord(self._ledger)

        async def clean(session_id: str) -> None:
            if await self._clean_one(session_id, until, handed) == _NOT_REMOVED:
                still.append(session_id)

        for session_id in waiting[:_CLEAN_BATCH]:
            if await self._ledger.get_session(session_id) is not None:
                await clean(session_id)
        reached, reached_id = after, after_id
        if until >= after:
            found = await self._ledger.run(
                lambda conn: [
                    (str(row["id"]), float(row["last_active_at"]))
                    for row in self._closed_long_ago(conn, after, after_id, until)
                ]
            )
            for session_id, _last_active_at in found:
                if session_id not in waiting:
                    await clean(session_id)
            if len(found) >= _CLEAN_BATCH:
                # A full batch leaves the rest to the next round, which goes
                # on right after the last one of this round.
                reached_id, reached = found[-1]
            else:
                # Everything up to ``until`` is done with. The largest id
                # there can be keeps what is of exactly that time, and was
                # looked at, from being found again.
                reached, reached_id = until, _AFTER_EVERY_ID
        if (reached, reached_id) != (after, after_id) or still != waiting:
            await self._space.write_state(
                sessions_cleaned_until=reached, sessions_cleaned_id=reached_id, sessions_to_retry=still
            )

    async def clean_expired_sessions_now(self) -> dict[str, Any]:
        """Immediately clean transcripts and outputs of sessions older than ``SPACE_TRANSCRIPT_KEPT_SECONDS``.

        Invoked when the user explicitly requests cleanup from the storage
        panel, bypassing the two-reading clock-jump delay. Working directories
        and the files that were handed over are untouched.
        """
        from config.nekopower_settings import SPACE_TRANSCRIPT_KEPT_SECONDS
        from nekopower.host.storage import measure_dir

        if self._session_dir_of is None:
            return {"cleaned": 0, "freed_bytes": 0, "skipped": 0}
        until = self._clock() - SPACE_TRANSCRIPT_KEPT_SECONDS
        cleaned = skipped = freed = 0
        handed = HandedRecord(self._ledger)
        after, after_id = 0.0, ""
        while not self._closed:
            found = await self._ledger.run(
                lambda conn, a=after, aid=after_id: [
                    (str(row["id"]), float(row["last_active_at"]))
                    for row in self._closed_long_ago(conn, a, aid, until)
                ]
            )
            if not found:
                break
            for session_id, _last_active_at in found:
                if self._closed:
                    break
                outcome, item_freed = await self._clean_one_result(
                    session_id, until, measure_fn=measure_dir, handed=handed
                )
                freed += item_freed
                if outcome == _REMOVED:
                    cleaned += 1
                elif outcome in (_NOT_REMOVED, _SKIPPED):
                    skipped += 1
            if len(found) < _CLEAN_BATCH:
                break
            after_id, after = found[-1]
        return {"cleaned": cleaned, "freed_bytes": freed, "skipped": skipped}

    async def _archive_cold_transcripts(self, now: float) -> dict[str, Any]:
        """Gzip-compress inactive transcripts aged between 7 and 30 days.

        Runs during periodic upkeep before ``_clean_sessions`` removes >30d
        records. Active, held, or cleared sessions are skipped. Preserves
        original mtime so 30-day expiry is unaffected.
        """
        from config.nekopower_settings import (
            SPACE_TRANSCRIPT_ARCHIVE_AGE_SECONDS,
            SPACE_TRANSCRIPT_KEPT_SECONDS,
        )
        from nekopower.runtime.transcript_io import compress_transcript

        session_dir_of = self._session_dir_of
        if session_dir_of is None:
            return {"archived": 0, "bytes_before": 0, "bytes_after": 0, "saved_bytes": 0, "skipped": 0}
        archive_until = now - SPACE_TRANSCRIPT_ARCHIVE_AGE_SECONDS
        expiry_cutoff = now - SPACE_TRANSCRIPT_KEPT_SECONDS
        if archive_until <= expiry_cutoff:
            return {"archived": 0, "bytes_before": 0, "bytes_after": 0, "saved_bytes": 0, "skipped": 0}

        def archive_directory(session: Session, session_id: str) -> Path | None:
            # Resolve runtime receipts and inspect the plain file on the same worker.
            directory = session_dir_of(session)
            if directory.name != session_id or directory.parent.name != "sessions":
                return None
            plain_path = directory / TRANSCRIPT_NAME
            return directory if plain_path.is_file() and not plain_path.is_symlink() else None

        archived = skipped = bytes_before = bytes_after = 0
        after, after_id = expiry_cutoff, ""
        while not self._closed:
            found = await self._ledger.run(
                lambda conn, a=after, aid=after_id: [
                    (str(row["id"]), float(row["last_active_at"]))
                    for row in self._closed_long_ago(conn, a, aid, archive_until)
                ]
            )
            if not found:
                break
            for session_id, _last_active_at in found:
                if self._closed:
                    break
                session = await self._ledger.get_session(session_id)
                if session is None or session.status == "cleared":
                    continue
                directory = await asyncio.to_thread(archive_directory, session, session_id)
                if directory is None:
                    continue
                if not self._hold_files_keeping_idle_timer(session_id):
                    skipped += 1
                    continue
                try:
                    # Re-check session idle state under file hold before compressing.
                    current = await self._ledger.get_session(session_id)
                    if (
                        current is None
                        or current.status != "closed"
                        or current.last_active_at > archive_until
                    ):
                        skipped += 1
                        continue
                    still_idle = await self._ledger.run(
                        lambda conn, sid=session_id: conn.execute(
                            "SELECT 1 FROM commissions WHERE session_id = ? "
                            "AND status IN ('queued', 'working', 'waiting_user', 'blocked') LIMIT 1",
                            (sid,),
                        ).fetchone()
                        is None
                    )
                    if not still_idle:
                        skipped += 1
                        continue
                    outcome = await asyncio.to_thread(compress_transcript, directory)
                    if outcome is not None:
                        before_b, after_b = outcome
                        archived += 1
                        bytes_before += before_b
                        bytes_after += after_b
                except OSError:
                    skipped += 1
                    logger.warning("compressing cold transcript for session %s failed", session_id, exc_info=True)
                finally:
                    if self._release_files is not None:
                        self._release_files(session_id)
            if len(found) < _CLEAN_BATCH:
                break
            after_id, after = found[-1]
        saved = max(0, bytes_before - bytes_after)
        if archived:
            logger.info(
                "compressed %d cold session transcript(s): %d -> %d bytes (saved %d bytes)",
                archived,
                bytes_before,
                bytes_after,
                saved,
            )
        return {
            "archived": archived,
            "bytes_before": bytes_before,
            "bytes_after": bytes_after,
            "saved_bytes": saved,
            "skipped": skipped,
        }

    async def archive_cold_transcripts_now(self) -> dict[str, Any]:
        """Immediately gzip-compress eligible inactive transcripts aged 7..30 days."""
        return await self._archive_cold_transcripts(self._clock())

    @staticmethod
    def _record_bytes(directory: Path, measure_fn: Any) -> int:
        total = 0
        for name in (*TRANSCRIPT_NAMES, *_beside_the_transcript()):
            path = directory / name
            try:
                if path.is_file() and not path.is_symlink():
                    total += int(path.stat().st_size)
            except OSError:
                # Skip missing or unreadable files during best-effort size estimation.
                pass
        outputs = directory / _OUTPUTS_NAME
        if outputs.is_dir() and not outputs.is_symlink():
            total += measure_fn(outputs, time.monotonic() + 0.25).bytes
        return total

    async def _has_uncleared_descendant_fork(self, session_id: str) -> bool:
        """Return whether any descendant fork of ``session_id`` is not yet cleared."""
        seen: set[str] = {session_id}
        frontier: list[str] = [session_id]
        while frontier:
            parent_id = frontier.pop(0)
            for copy in await self._ledger.forks_of(parent_id):
                if copy.id in seen:
                    continue
                if copy.status != "cleared":
                    return True
                seen.add(copy.id)
                frontier.append(copy.id)
        return False

    def _hold_files_keeping_idle_timer(self, session_id: str) -> bool:
        """Hold ``session_id`` without cancelling idle-compaction timers when supported."""
        if self._hold_files is None:
            return True
        try:
            return bool(self._hold_files(session_id, drop_idle_timer=False))
        except TypeError:
            return bool(self._hold_files(session_id))

    @staticmethod
    def _session_storage_root(directory: Path, session_id: str) -> Path | None:
        """Return the trusted ``task_agents`` root for a session directory, or ``None`` if layout does not match."""
        if directory.name != session_id:
            return None
        if directory.parent.name == "sessions":
            group_dir = directory.parent.parent.parent
            ta_root = group_dir.parent
            if group_dir.name in ("projects", "dialogue") and ta_root.name == "task_agents":
                return ta_root
            return None
        if directory.parent.name == "dialogue" and directory.parent.parent.name == "task_agents":
            return directory.parent.parent
        return None

    async def clean_inactive_outputs_now(
        self, *, handed_files: HandedRecord | None = None, done: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Remove spilled tool output caches (``outputs/``) of inactive sessions, keeping transcripts and ``work/``.

        What of them was handed over stays. With ``handed_files`` (what is on
        record of those) it is those the user was told of that are removed,
        and nothing else; ``cleaned`` and ``skipped`` count them instead of
        the sessions, and ``newer`` the others that there are by now. What is
        returned is ``done``, where one is given: added to as it goes on, so
        that it says what is gone also when this ends with an error.
        """
        from nekopower.host.storage import _classify_path_safety, handed_there, nothing_but_handed, remove_dir_safely, remove_handed
        from utils.asyncio_executor import to_thread_through_cancellation

        if done is None:
            done = {"cleaned": 0, "freed_bytes": 0, "skipped": 0}
        if self._session_dir_of is None:
            return done
        handed = handed_files or HandedRecord(self._ledger)
        after_rowid = 0
        page_size = 500
        while not self._closed:
            batch = await self._ledger.run(
                lambda conn, cursor=after_rowid: [
                    (int(row["rowid"]), str(row["id"]), str(row["status"]))
                    for row in conn.execute(
                        "SELECT rowid, id, status FROM sessions WHERE rowid > ? ORDER BY rowid ASC LIMIT ?",
                        (cursor, page_size),
                    ).fetchall()
                ]
            )
            if not batch:
                break
            after_rowid = batch[-1][0]
            for _rowid, session_id, status in batch:
                if self._closed:
                    break
                if status in ("running", "waiting", "compacting"):
                    continue
                # Cheap read-only pre-check before holding so sessions without outputs/
                # are skipped without touching any in-memory session holds or timers.
                pre_session = await self._ledger.get_session(session_id)
                if pre_session is None or pre_session.status in ("running", "waiting", "compacting"):
                    continue
                try:
                    pre_dir = Path(await asyncio.to_thread(self._session_dir_of, pre_session))
                except (OSError, ValueError):
                    done["skipped"] += 1
                    continue
                pre_root = self._session_storage_root(pre_dir, pre_session.id)
                if pre_root is None:
                    continue
                pre_outputs = pre_dir / _OUTPUTS_NAME
                pre_safety = await asyncio.to_thread(_classify_path_safety, pre_outputs, pre_root)
                if pre_safety == "missing":
                    continue
                if pre_safety != "ok":
                    done["skipped"] += 1
                    continue
                if not await asyncio.to_thread(lambda p=pre_outputs: p.is_dir() and not p.is_symlink()):
                    continue

                if not self._hold_files_keeping_idle_timer(session_id):
                    continue
                try:
                    session = await self._ledger.get_session(session_id)
                    if session is None or session.status in ("running", "waiting", "compacting"):
                        continue
                    if await self._ledger.select(session_id=session.id, statuses=ACTIVE_STATUSES, limit=1):
                        continue
                    if await self._has_uncleared_descendant_fork(session.id):
                        continue
                    try:
                        directory = Path(await asyncio.to_thread(self._session_dir_of, session))
                    except (OSError, ValueError):
                        done["skipped"] += 1
                        continue
                    storage_root = self._session_storage_root(directory, session.id)
                    if storage_root is None:
                        continue
                    outputs = directory / _OUTPUTS_NAME
                    safety = await asyncio.to_thread(_classify_path_safety, outputs, storage_root)
                    if safety == "missing":
                        continue
                    if safety != "ok":
                        done["skipped"] += 1
                        continue
                    if not await asyncio.to_thread(lambda p=outputs: p.is_dir() and not p.is_symlink()):
                        continue
                    if handed_files is not None:
                        goes, others = await handed_files.chosen(outputs)
                        try:
                            gone, left, item_freed = await to_thread_through_cancellation(remove_handed, outputs, storage_root, goes)
                        except ValueError:
                            continue
                        done["cleaned"] += gone
                        done["skipped"] += left
                        done["freed_bytes"] += item_freed
                        done["newer"] += (await asyncio.to_thread(handed_there, outputs, others))[0]
                        continue
                    stays = await self._handed_in(outputs, handed)
                    if stays and await asyncio.to_thread(nothing_but_handed, outputs, stays):
                        continue
                    try:
                        removed, item_freed = await to_thread_through_cancellation(
                            remove_dir_safely, outputs, storage_root, handed=stays
                        )
                    except ValueError:
                        removed, item_freed = False, 0
                    done["freed_bytes"] += item_freed
                    done["cleaned" if removed else "skipped"] += 1
                finally:
                    if self._release_files is not None:
                        self._release_files(session_id)
            if len(batch) < page_size:
                break
        return done
