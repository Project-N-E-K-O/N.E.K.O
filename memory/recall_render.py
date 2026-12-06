# -*- coding: utf-8 -*-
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

"""The one place ``/query_memory`` results become prompt text.

Every recall consumer in this repo renders through `render_recall_block`.
That is the point of the module: recall hits go straight into a prompt and
a single merged reflection can be thousands of tokens, so the block needs a
ceiling — and a ceiling that lives in two hand-written twins drifts.

It used to live in two. ``QQMemoryBridge.render_relevant_memory`` and the
main app's ``recall_memory`` tool handler each built the same
``1. [fact/user] text  (2026-05-01, 3 months ago)`` line, each applied the
same two budgets, and issue #2588 measured 12 distinct ways for a third
renderer — or an edit to either twin — to reach the prompt un-budgeted
while the structural guards stayed green. Those guards inferred "the budget
runs" from the SHAPE of the source (does this function call
``take_lines_within_token_budget``?), and that inference was defeated five
times running, because "will this call execute, and is its result used" is
not decidable from an AST.

Collapsing the twins does not make the inference sound; it makes the
inference unnecessary. There is one render path, it has behavioural tests
that feed oversized input and measure the tokens that come out, and the
remaining structural check is a much cruder one that does not need to
reason about execution: nobody else may call the recall label table, and
every module that posts to ``/query_memory`` must import this one.

Budget shape (constants in ``config.memory_settings``):

- each entry's TEXT truncated to ``RECALL_RENDER_ENTRY_MAX_TOKENS`` —
  truncated, never dropped: recall is relevance-ranked, so half of the top
  hit still beats none of it;
- each rendered LINE truncated to entry + ``RECALL_RENDER_LINE_OVERHEAD_TOKENS``,
  because the tier/entity tag echoes unknown enum values verbatim and a
  hand-edited ``facts.json`` can hold an arbitrarily long ``entity``;
- what an entry replaced (``prior``, from ``memory.recall_prior``) goes on
  lines of its own under it, out of what the entry's line left of that same
  entry + overhead allowance: the entry is laid out first, and a prior line
  that no longer fits is cut or left out — never the entry;
- the block as a whole through ``take_lines_within_token_budget`` against
  ``RECALL_RENDER_TOTAL_MAX_TOKENS``, minus the header when the caller asks
  for one — the header lands in the same string the model reads, so it
  comes out of the same allowance. An entry and its prior lines are kept or
  dropped together.

Deliberately synchronous. ``truncate_to_tokens`` encodes the text BEFORE
truncation and tiktoken degrades quadratically on a chunk the pretokenizer
cannot split, so every caller hands this to ``asyncio.to_thread`` rather
than running it on the event loop.
"""

from __future__ import annotations

from collections.abc import Mapping as _MappingABC
from dataclasses import dataclass
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class RenderedRecallBlock:
    """What `render_recall_block` produced, plus what it had to cut.

    ``text`` is the block as the model will see it. ``kept`` / ``dropped``
    are entry counts for the caller's diagnostics — callers log the drop on
    their own side, since a missing logger must never cost the user their
    memory block.
    """

    text: str
    kept: int
    dropped: int


def _time_suffix(entry: Mapping[str, Any], lang: str) -> str:
    """Localized ``  (2026-05-01, 3 months ago)`` for one entry.

    The anchor prefers when the event actually happened —
    ``event_end_at`` → ``event_start_at`` → ``created_at``, the same order
    as the persona stale block and temporal ``_past_anchor`` — so the model
    sees when the event happened rather than when the memory was written.

    First anchor that PARSES, not first that is truthy: a manual edit or a
    migration can leave a high-priority field non-empty but unparseable,
    and picking by truthiness would stop there and render a garbage date
    instead of falling through to a usable lower-priority field.
    """
    from memory.temporal import (
        _parse_iso_safe,
        time_since_label as _time_label,
        to_naive_local,
    )

    anchor_dt = None
    for candidate in (
        entry.get("event_end_at"),
        entry.get("event_start_at"),
        entry.get("created_at"),
    ):
        # _parse_iso_safe returns None for None / int / list, so malformed
        # persisted values cannot raise out of a render.
        anchor_dt = to_naive_local(_parse_iso_safe(candidate))
        if anchor_dt is not None:
            break
    if anchor_dt is None:
        return ""
    date_part = anchor_dt.strftime("%Y-%m-%d")
    rel = _time_label(anchor_dt.isoformat(), lang=lang)
    return f"  ({date_part}, {rel})" if rel else f"  ({date_part})"


def _truncate_with_ellipsis(
    text: str,
    max_tokens: int,
    *,
    truncate_fn,
    count_fn,
) -> str:
    """Truncate ``text`` to ``max_tokens`` and append ``…`` when trimmed.

    Leaves text that already fits untouched (zero token overhead). When a cut
    occurs, reserves space for ``…`` inside ``max_tokens`` so the rendered line
    never exceeds the budget even by a single token.
    """
    cut = truncate_fn(text, max_tokens)
    if cut == text:
        return text
    ellipsis = "…"
    ellipsis_cost = count_fn(ellipsis)
    body_cap = max_tokens - ellipsis_cost
    if body_cap <= 0:
        return cut
    while body_cap > 0:
        # Slice from ``cut`` (already bounded to ``max_tokens``) rather than
        # re-tokenizing the full raw ``text`` on each adjustment pass.
        body = truncate_fn(cut, body_cap).rstrip()
        if not body:
            return cut
        candidate = body if body.endswith(ellipsis) else f"{body}{ellipsis}"
        if count_fn(candidate) <= max_tokens:
            return candidate
        body_cap -= 1
    return cut


def _prior_wordings(item: Mapping[str, Any], max_lines: int) -> list[tuple[str, str]]:
    """``(date, wording)`` of what ``item`` replaced, as the caller ordered them.

    Rows arrive over HTTP from the memory server, so nothing about their
    shape is taken on trust: anything that is not a dated, non-blank wording
    is skipped, and the count is capped here as well as where it was picked.
    """
    from memory.temporal import _parse_iso_safe, to_naive_local

    prior = item.get("prior")
    if not isinstance(prior, (list, tuple)):
        return []
    wordings: list[tuple[str, str]] = []
    for row in prior:
        if len(wordings) >= max_lines:
            break
        if not isinstance(row, _MappingABC):
            continue
        raw = row.get("text")
        # One line each: a line break inside an old wording would read as the
        # start of something that is not history.
        wording = " ".join(raw.split()) if isinstance(raw, str) else ""
        replaced = to_naive_local(_parse_iso_safe(row.get("replaced_at")))
        if not wording or replaced is None:
            continue
        wordings.append((replaced.strftime("%Y-%m-%d"), wording))
    return wordings


def _with_prior_lines(
    line: str,
    wordings: Sequence[tuple[str, str]],
    lang: str,
    cap: int,
    *,
    truncate_fn,
    count_fn,
) -> str:
    """``line`` followed by its prior lines, the whole within ``cap`` tokens.

    ``line`` is final and is never shortened here: each prior line gets what
    is left of ``cap`` after everything before it, up to
    ``RECALL_PRIOR_TEXT_MAX_TOKENS`` of wording, and is left out (with every
    older one) once less than ``RECALL_PRIOR_TEXT_MIN_TOKENS`` remains.
    """
    from config import RECALL_PRIOR_TEXT_MAX_TOKENS, RECALL_PRIOR_TEXT_MIN_TOKENS
    from config.prompts.prompts_memory import render_recall_prior_prefix

    unit = line
    used = count_fn(unit)
    gap = count_fn("\n")
    for date, wording in wordings:
        prefix = render_recall_prior_prefix(date, lang)
        room = min(RECALL_PRIOR_TEXT_MAX_TOKENS, cap - used - gap - count_fn(prefix))
        if room < RECALL_PRIOR_TEXT_MIN_TOKENS:
            break
        body = _truncate_with_ellipsis(
            wording, room, truncate_fn=truncate_fn, count_fn=count_fn,
        )
        candidate = f"{unit}\n{prefix}{body}"
        # Measured whole: token counts of the parts do not simply add up.
        total = count_fn(candidate)
        if total > cap:
            break
        unit, used = candidate, total
    return unit


def render_recall_block(
    results: Sequence[Mapping[str, Any]] | None,
    lang: str = "zh",
    *,
    header_template: str | None = None,
    total_max_tokens: int | None = None,
) -> RenderedRecallBlock:
    """Render recall hits as the numbered block the model receives.

    ``total_max_tokens`` replaces ``RECALL_RENDER_TOTAL_MAX_TOKENS`` as the
    block budget (the whole-window listing has its own).

    ``header_template`` is an already-localized string with an ``{n}``
    placeholder (the main app's overview line); pass ``None`` for callers
    that wrap the block in fixed template text of their own. When present
    it is charged to the block budget, and it is formatted with the number
    of entries that SURVIVED the budget — announcing "found 10" above a
    list of 3 makes the model believe it lost seven results and call the
    tool again.

    Entries with no text are skipped before numbering, so the visible
    numbers stay 1..n with no gaps.

    An entry carrying ``prior`` (``[{"text", "replaced_at"}, ...]``, newest
    first) gets up to ``RECALL_PRIOR_MAX_LINES`` labelled lines under it, see
    ``_with_prior_lines``. An entry without it renders exactly as before.
    """
    from config import (
        RECALL_PRIOR_MAX_LINES,
        RECALL_RENDER_ENTRY_MAX_TOKENS,
        RECALL_RENDER_LINE_OVERHEAD_TOKENS,
        RECALL_RENDER_TOTAL_MAX_TOKENS,
    )
    from config.prompts.prompts_memory import render_recall_entry_tag
    from utils.tokenize import (
        count_tokens,
        take_lines_within_token_budget,
        truncate_to_tokens,
    )

    entries = [item for item in (results or []) if isinstance(item, _MappingABC)]
    lines: list[str] = []
    priors: list[list[tuple[str, str]]] = []
    for item in entries:
        # str() coerce: facts/reflections.json round-trips through JSON, so
        # text SHOULD be a str — but manual edits, legacy formats and
        # migration bugs all produce truthy non-strings, and a .strip() on
        # one of those would take down the whole tool call.
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        text = _truncate_with_ellipsis(
            text,
            RECALL_RENDER_ENTRY_MAX_TOKENS,
            truncate_fn=truncate_to_tokens,
            count_fn=count_tokens,
        )
        # tier / entity are internal enums (a scoped entry's entity is
        # always its subject.kind); rendering them raw would push
        # `[fact/group_chat]` into a Chinese prompt.
        tag = render_recall_entry_tag(item.get("tier"), item.get("entity"), lang)
        lines.append(
            f"{len(lines) + 1}. {tag} {text}{_time_suffix(item, lang)}"
        )
        priors.append(_prior_wordings(item, RECALL_PRIOR_MAX_LINES))
    # Keep line-level fallback separate from numbering: numbering must be consecutive in final order, while truncation can only be measured
    # after assembling the entire line. Per-item truncation affects only text; unknown tag enums pass through unchanged, and the overall
    # budget's 'keep at least one' rule always retains the first line. This is how malformed entities enter the prompt.
    line_cap = RECALL_RENDER_ENTRY_MAX_TOKENS + RECALL_RENDER_LINE_OVERHEAD_TOKENS
    lines = [
        _truncate_with_ellipsis(
            line,
            line_cap,
            truncate_fn=truncate_to_tokens,
            count_fn=count_tokens,
        )
        for line in lines
    ]
    # Prior lines go on after the entry's own line is final, into what that
    # line left of the same cap: an entry with history is never longer than
    # one without could already be, and it is the history that gives way.
    lines = [
        _with_prior_lines(
            line, wordings, lang, line_cap,
            truncate_fn=truncate_to_tokens, count_fn=count_tokens,
        ) if wordings else line
        for line, wordings in zip(lines, priors)
    ]

    budget = RECALL_RENDER_TOTAL_MAX_TOKENS if total_max_tokens is None else int(total_max_tokens)
    if header_template is not None:
        # Estimate header overhead using n=total item count: final n can only be smaller with fewer digits, so overestimating
        # is safe.
        budget -= count_tokens(header_template.format(n=len(lines))) + count_tokens("\n")
    kept, dropped = take_lines_within_token_budget(lines, max(0, budget))

    block = list(kept)
    if header_template is not None:
        block.insert(0, header_template.format(n=len(kept)))
    return RenderedRecallBlock(
        text="\n".join(block), kept=len(kept), dropped=dropped,
    )
