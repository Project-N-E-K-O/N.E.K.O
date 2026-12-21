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

"""Render retrieved cards as one fenced reference block for the model.

Every piece of pack text that enters the block - title included - goes
through ``strip_chat_markup`` (to a fixed point) and ``neutralize_fence``, so
a card can neither speak as a chat role nor close the fence early. Titles and
source fields are also forced onto one line. Lengths are budgeted in tokens.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from typing import Sequence

from config.prompts.prompts_knowledge import (
    PUBLIC_KNOWLEDGE_BLOCK_BEGIN,
    PUBLIC_KNOWLEDGE_BLOCK_END,
    PUBLIC_KNOWLEDGE_BLOCK_NOTE,
    PUBLIC_KNOWLEDGE_CARD_LABELS,
)
from config.prompts.prompts_sys import _loc, normalize_sys_prompt_locale
from utils.tokenize import count_tokens, truncate_to_tokens

from .text import neutralize_fence, single_line, strip_chat_markup


SUMMARY_TOKENS = 120
CONTENT_TOKENS = 360
MIN_CONTENT_TOKENS = 60
TITLE_CHARS = 120
SOURCE_CHARS = 120


@dataclass(frozen=True, slots=True)
class RenderCard:
    title: str
    material_type: str
    summary: str
    content: str
    source_name: str
    source_license: str


def _safe(value: str) -> str:
    return neutralize_fence(strip_chat_markup(value))


def _safe_line(value: str, max_chars: int) -> str:
    return single_line(_safe(value), max_chars=max_chars)


def _safe_block(value: str, max_tokens: int) -> str:
    text = truncate_to_tokens(_safe(value).strip(), max_tokens)
    # Truncation can split a markup token in half, and joining lines can
    # create a fresh ``===`` run; clean the final form once more.
    return _safe(text).replace("\n", " ").strip()


def render_reference_block(
    cards: Sequence[RenderCard], *, language: str | None, content_tokens: int = CONTENT_TOKENS
) -> str:
    """Return the fenced block, or ``""`` when there is nothing to show."""
    if not cards:
        return ""
    lang = normalize_sys_prompt_locale(language)
    labels = _loc(PUBLIC_KNOWLEDGE_CARD_LABELS, lang)
    lines = [_loc(PUBLIC_KNOWLEDGE_BLOCK_BEGIN, lang), _loc(PUBLIC_KNOWLEDGE_BLOCK_NOTE, lang)]
    for card in cards:
        kind = labels.get(card.material_type, labels["knowledge"])
        lines.append("")
        lines.append(f"- [{_safe_line(card.title, TITLE_CHARS)}] ({kind})")
        summary = _safe_block(card.summary, SUMMARY_TOKENS) if card.summary else ""
        if summary:
            lines.append(f"  {labels['summary']}: {summary}")
        content = _safe_block(card.content, content_tokens)
        if content:
            lines.append(f"  {labels['content']}: {content}")
        source = _safe_line(card.source_name, SOURCE_CHARS)
        license_text = _safe_line(card.source_license, SOURCE_CHARS)
        provenance = f"  {labels['source']}: {source}"
        if license_text:
            provenance += f" | {labels['license']}: {license_text}"
        lines.append(provenance)
    lines.append(_loc(PUBLIC_KNOWLEDGE_BLOCK_END, lang))
    return "\n".join(lines)


def render_bounded_reference_block(
    cards: Sequence[RenderCard], *, language: str | None, max_tokens: int
) -> tuple[str, list[int]]:
    """Fit whole cards, best first, into one total budget.

    Returns the fenced block and the indexes of the cards in it. The budget
    counts the JSON-encoded block, as the caller sends it inside a JSON
    string. Only the best card may have its passage shortened, and only when
    it does not fit alone. A lesser card is shown whole or left out.
    """

    def fits(text: str) -> bool:
        return count_tokens(json.dumps(text, ensure_ascii=False)) <= max_tokens

    block, kept = "", []
    for index in range(len(cards)):
        candidate = render_reference_block([cards[i] for i in (*kept, index)], language=language)
        if fits(candidate):
            block = candidate
            kept.append(index)
        elif not kept:
            block = _shorten_best_card(cards[index], language=language, fits=fits)
            if not block:
                return "", []
            # No room is left for another card.
            return block, [index]
    return block, kept


def _shorten_best_card(card: RenderCard, *, language: str | None, fits) -> str:
    # The summary only gives way when title, source and fence leave no room
    # for a readable part of the passage that matched.
    for shown in (card, replace(card, summary="")):
        low, high = 0, CONTENT_TOKENS + 1
        while high - low > 1:
            middle = (low + high) // 2
            if fits(render_reference_block([shown], language=language, content_tokens=middle)):
                low = middle
            else:
                high = middle
        if low >= MIN_CONTENT_TOKENS or (low and not shown.summary):
            return render_reference_block([shown], language=language, content_tokens=low)
    return ""


def render_turn_cards(
    cards: Sequence[RenderCard], *, language: str | None, max_tokens_per_card: int
) -> tuple[str, int]:
    """Cards for passive turn context, without the reference fence.

    Main wraps them in its own block, one section per material type, so a
    card here is just its title, summary and the matched passage, each card
    within ``max_tokens_per_card``. Returns the text and its token count.
    """
    if not cards:
        return "", 0
    labels = _loc(PUBLIC_KNOWLEDGE_CARD_LABELS, normalize_sys_prompt_locale(language))
    blocks: list[str] = []
    for card in cards:
        lines = [f"- [{_safe_line(card.title, TITLE_CHARS)}]"]
        if card.summary:
            summary = _safe_block(card.summary, min(SUMMARY_TOKENS, max_tokens_per_card // 3))
            if summary:
                lines.append(f"  {labels['summary']}: {summary}")
        remaining = max_tokens_per_card - count_tokens("\n".join(lines)) - 8
        if remaining > 0:
            content = _safe_block(card.content, remaining)
            if content:
                lines.append(f"  {labels['content']}: {content}")
        card = "\n".join(lines)
        if count_tokens(card) > max_tokens_per_card:
            # A token-dense title plus summary can pass the budget alone.
            card = _safe(truncate_to_tokens(card, max_tokens_per_card)).rstrip()
        blocks.append(card)
    text = "\n".join(blocks)
    return text, count_tokens(text)
