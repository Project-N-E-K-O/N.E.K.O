"""Bound ordinary dialogue shown to memory workers. No extraction or writes."""

import re

from main_logic.role_runtime import settings as runtime_settings
from memory.experiences import has_keyed_visit_diary
from memory.message_sources import (
    _message_additional_kwargs, _message_role, is_game_archive_tail_message,
    is_theater_memory_message, message_line_context,
)
from utils.llm_client.messages import message_metadata

OMISSION = "…[省略中段]…"
_QUOTED = re.compile(
    r'“[^“”\n]{1,160}”|「[^「」\n]{1,160}」|『[^『』\n]{1,160}』|«[^«»\n]{1,160}»|"[^"\n]{1,160}"'
)
_STOP = re.compile(r"[。！？!?\n]|\.(?=\s|$)")


def _ordinary(message, raw):
    role = _message_role(message)
    if role not in ("human", "user", "ai", "assistant"):
        return False
    stored = getattr(message, "content", None)
    if isinstance(message, dict):
        source = message if "content" in message else message.get("data")
        stored = source.get("content") if isinstance(source, dict) else None
    extra = _message_additional_kwargs(message)
    # The native archive wraps even a plain utterance in one text part.
    # Never manufacture a continuous quote across separate parts.
    if isinstance(stored, list) and len(stored) == 1:
        part = stored[0]
        if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
            stored = part.get("text")
    return isinstance(stored, str) and stored == raw and not (
        has_keyed_visit_diary((message,)) or is_game_archive_tail_message(message)
        or is_theater_memory_message(message) or message_line_context(message, role)
        or extra.get("memory_multipart") or extra.get("memory_line_context") or extra.get("memory_playing_game")
        or message_metadata(message).get("playing_game")
    )


def dialogue_window(message, raw: str, limit: int) -> str:
    """Keep both ends. A single short cluster of quotes can share the same allowance.

    Include nearby sentences so the reader sees attribution and corrections. Never
    select one quote from distant alternatives or stitch fragments into a new line.
    """
    from utils.tokenize import count_tokens, truncate_head_tail_tokens

    half = limit // 2
    usual = truncate_head_tail_tokens(raw, half, limit - half, separator=OMISSION)
    if (raw == usual or not runtime_settings.enabled() or limit < 96 or len(raw) > limit * 16 or OMISSION in raw
            or not _ordinary(message, raw)):
        return usual
    head, mark, tail = usual.partition(OMISSION)
    if not mark or not head or not tail:
        return usual
    quotes = list(_QUOTED.finditer(raw))
    if not quotes or quotes[0].start() < len(head) or quotes[-1].end() > len(raw) - len(tail):
        return usual

    # Keep the quote-bearing sentences, plus the previous and next sentence.
    # If the span would overlap either end, keep the original projection.
    left = [m.end() for m in _STOP.finditer(raw, 0, quotes[0].start())]
    right = _STOP.finditer(raw, quotes[-1].end())
    if len(left) < 2 or next(right, None) is None or (after := next(right, None)) is None:
        return usual
    start, stop = left[-2], after.end()
    if start < len(head) or stop > len(raw) - len(tail):
        return usual
    excerpt = raw[start:stop]
    if "\n" in excerpt or "\r" in excerpt:
        return usual
    middle = OMISSION + excerpt + OMISSION
    cost = count_tokens(middle)
    if cost > limit // 4:
        return usual
    # Pay from the opening only. Never hide a correction from the previous tail.
    result = truncate_head_tail_tokens(raw, half, limit - half, separator=middle)
    # A matching phrase elsewhere may refer to a different subject. Only
    # shorten a repeated passage at the cut. The displaced text must begin
    # a third copy of a run already present twice in succession.
    opening = result.partition(OMISSION)[0]
    previous = opening.rfind(head[len(opening):])
    if previous < 0 or not opening[:previous].endswith(opening[previous:]):
        return usual
    return result if count_tokens(result) <= limit else usual
