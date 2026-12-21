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

"""Ban-topic directives from conversation: prefilter, one small model call, store.

Runs in the memory server's post-turn task over the turn's *ordinary*
messages (theater lines are already removed upstream), after the reply has
been delivered, so it never touches reply latency.

1. ``has_explicit_ban_cue`` over each user message: a model-free substring
   scan for explicit avoidance phrases. Most turns stop here.
2. One call to the ``recognition`` tier with the recent lines as context; when
   that tier is unusable (no model or no key) or its call fails, the same call
   goes to the ``conversation`` tier. The model confirms whether the user
   really asked to stop raising a concrete topic or name, and distills the
   core term.
3. Each term must pass the store's length rule, must not be a bare referent
   (``is_semantically_empty_term``) and must appear in what the model was
   shown, then goes to ``UserDirectivesManager.arecord(source="llm")``.

Failure policy is fail-open and silent: an unusable tier, a timeout, an error
or unparseable output records nothing and raises nothing. A missed directive
costs what it cost before this module existed (the user may have to say it
again); a wrong one would hard-block proactive chat and recall for days.

Not gated by the powerful-memory switch, unlike the evidence-side
negative-keyword hook and the habitual-phrase review: a ban request is a basic
conversation boundary the user stated outright, not a memory-quality feature.

Privacy: user text and terms never go to ``logger``; only counts and states.
"""

from __future__ import annotations

import asyncio
import collections
import re
import threading
import time
import unicodedata
from typing import Any, Iterable, List, Optional, Sequence, Tuple

from config.prompts.prompts_directives import (
    get_directive_extraction_prompt,
    get_directive_extraction_speakers,
    has_explicit_ban_cue,
    is_semantically_empty_term,
)
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")

_CALL_TYPE = "memory_directive_extraction"
_KIND = "ban_topic"

# Recent ordinary lines per character, carried from one post-turn batch to the
# next so "别提这个了" can be resolved against the line before it. Updated
# only by ``snapshot_directive_context``, in the order turns are accepted. The
# ring itself lives in process memory; each batch's snapshot is stored with
# its outbox work item, so a replay after a restart still has its context.
_RECENT_LINES: "collections.OrderedDict[str, collections.deque]" = collections.OrderedDict()
_RECENT_LINES_GUARD = threading.Lock()
_RECENT_LINES_MAX_CHARACTERS = 64
_WHITESPACE_RE = re.compile(r"\s+")


def _message_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text", "")
                if isinstance(text, str) and text.strip():
                    parts.append(text.strip())
        return " ".join(parts)
    return ""


def _turn_lines(messages: Sequence[Any]) -> List[Tuple[str, str]]:
    """``[(role, text)]`` for the human / ai messages of a batch, in order.

    In-game lines replayed after a mini game (``game_archive_tail``) are
    skipped, like theater lines upstream: what is said inside a game is not
    a request about the real conversation (fact extraction skips them too).
    """
    from memory.message_sources import is_game_archive_tail_message

    lines: List[Tuple[str, str]] = []
    for message in messages or ():
        role = getattr(message, "type", "")
        if role not in ("human", "ai") or is_game_archive_tail_message(message):
            continue
        text = _message_text(message)
        if text:
            lines.append((role, text))
    return lines


def _remember_lines(character_name: str, lines: Sequence[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Append ``lines`` to the character's ring; return what was there before."""
    from config import USER_DIRECTIVE_EXTRACTION_CONTEXT_LINES

    with _RECENT_LINES_GUARD:
        ring = _RECENT_LINES.get(character_name)
        previous = list(ring) if ring else []
        if ring is None:
            ring = collections.deque(maxlen=USER_DIRECTIVE_EXTRACTION_CONTEXT_LINES)
            _RECENT_LINES[character_name] = ring
        _RECENT_LINES.move_to_end(character_name)
        ring.extend(lines)
        while len(_RECENT_LINES) > _RECENT_LINES_MAX_CHARACTERS:
            _RECENT_LINES.popitem(last=False)
    return previous


def snapshot_directive_context(character_name: str, messages: Iterable[Any]) -> List[List[str]]:
    """Context for this batch: the lines carried from earlier batches.

    Called synchronously when the memory server accepts a turn, which is the
    one place turns of a character are seen in order. The background work
    that follows runs concurrently and can finish out of order (an earlier
    turn may still be waiting on its fact extraction), so the carried lines
    are captured here, and this batch's ordinary lines are appended for the
    next one, before anything is awaited. The result rides along with the
    work item (outbox payload) as ``[[role, text], ...]``.
    """
    try:
        from memory.message_sources import is_theater_memory_message

        if not character_name:
            return []
        from config import USER_DIRECTIVE_EXTRACTION_CONTEXT_LINE_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        ordinary = [m for m in messages or () if not is_theater_memory_message(m)]
        # Capped when carried: the prompt caps each line to the same budget
        # anyway, and the snapshot rides in every outbox record.
        lines = [
            (role, truncate_to_tokens(text, USER_DIRECTIVE_EXTRACTION_CONTEXT_LINE_MAX_TOKENS))
            for role, text in _turn_lines(ordinary)
        ]
        previous = _remember_lines(character_name, lines)
        return [[role, text] for role, text in previous]
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("[Directives] context snapshot skipped: %s", type(exc).__name__)
        return []


def _coerce_context(raw: Any) -> List[Tuple[str, str]]:
    """Payload ``[[role, text], ...]`` back to tuples; anything malformed is dropped."""
    lines: List[Tuple[str, str]] = []
    for item in raw or ():
        if (
            isinstance(item, (list, tuple)) and len(item) == 2
            and item[0] in ("human", "ai") and isinstance(item[1], str) and item[1].strip()
        ):
            lines.append((item[0], item[1]))
    return lines


def forget_recent_lines(*character_names: str) -> None:
    """Drop the carried context for renamed / deleted characters."""
    with _RECENT_LINES_GUARD:
        for name in character_names:
            _RECENT_LINES.pop(name, None)


def build_extraction_prompt(
    context_lines: Sequence[Tuple[str, str]],
    judged: Sequence[str],
    lang: str,
) -> Tuple[str, str]:
    """``(prompt, shown_text)``: the fenced, token-capped prompt, and exactly
    the conversation text it shows.

    ``shown_text`` is what extracted terms are checked against. It has to be
    the text after fencing, truncation and dropping old lines, not the raw
    input: a term that only occurs in a line the model never saw cannot have
    come from reading it.
    """
    from config import (
        USER_DIRECTIVE_EXTRACTION_CONTEXT_LINE_MAX_TOKENS,
        USER_DIRECTIVE_EXTRACTION_CONTEXT_LINES,
        USER_DIRECTIVE_EXTRACTION_CONTEXT_MAX_TOKENS,
        USER_DIRECTIVE_EXTRACTION_MESSAGE_MAX_TOKENS,
    )
    from utils.prompt_fence import fence_safe, render_prompt_template
    from utils.tokenize import (
        count_tokens,
        take_lines_within_token_budget,
        truncate_head_tail_tokens,
        truncate_to_tokens,
    )

    def _body(text: str, budget: int) -> str:
        return truncate_to_tokens(_WHITESPACE_RE.sub(" ", fence_safe(text)).strip(), budget)

    def _judged_body(text: str, budget: int) -> str:
        # Head and tail: a request often closes a long message ("...anyway,
        # stop bringing up work"), and a head-only cut would drop it.
        flat = _WHITESPACE_RE.sub(" ", fence_safe(text)).strip()
        if count_tokens(flat) <= budget:
            return flat
        half = max(1, budget // 2)
        return truncate_head_tail_tokens(flat, half, budget - half, separator=" … ")

    user_label, character_label = get_directive_extraction_speakers(lang)
    context_bodies = [
        (
            user_label if role == "human" else character_label,
            _body(text, USER_DIRECTIVE_EXTRACTION_CONTEXT_LINE_MAX_TOKENS),
        )
        for role, text in list(context_lines)[-USER_DIRECTIVE_EXTRACTION_CONTEXT_LINES:]
    ]
    rendered_context = [f"{label}: {body}" for label, body in context_bodies]
    # Keep the newest lines: the one right before the request matters most.
    kept_reversed, _dropped = take_lines_within_token_budget(
        list(reversed(rendered_context)),
        USER_DIRECTIVE_EXTRACTION_CONTEXT_MAX_TOKENS,
        separator="\n",
    )
    kept_count = len(kept_reversed)
    kept_bodies = [body for _label, body in context_bodies[len(context_bodies) - kept_count:]]
    context = "\n".join(reversed(kept_reversed)) or "-"
    judged_bodies = [
        _judged_body(text, USER_DIRECTIVE_EXTRACTION_MESSAGE_MAX_TOKENS) for text in judged
    ]
    messages = "\n".join(f"{user_label}: {body}" for body in judged_bodies)
    prompt = render_prompt_template(
        get_directive_extraction_prompt(lang),
        {"CONTEXT": context, "MESSAGES": messages},
    )
    return prompt, "\n".join(kept_bodies + judged_bodies)


def _squeeze(text: str, *, fold_case: bool = True) -> str:
    """NFKC, whitespace-free, script-folded (and casefolded) form for containment checks."""
    folded = unicodedata.normalize("NFKC", text or "")
    try:
        from memory.script_fold import fold_script
        folded = fold_script(folded)
    except Exception:  # pragma: no cover - defensive
        pass
    squeezed = _WHITESPACE_RE.sub("", folded)
    return squeezed.casefold() if fold_case else squeezed


def _join_spaced_cjk(raw: Any) -> Any:
    """Store "工 作" as "工作" (see ``memory.user_directives.close_cjk_gaps``)."""  # noqa: DOCSTRING_CJK
    if not isinstance(raw, str):
        return raw
    from memory.user_directives import close_cjk_gaps
    return close_cjk_gaps(raw)


_SPACED_WORD_RE = re.compile(r"[0-9A-Za-zÀ-ɏͰ-ϿЀ-ӿ]")


def _backed_as_word(term: str, lines: Sequence[str]) -> bool:
    """Whether a line contains ``term`` under the hard gates' matching rule."""
    from memory.user_directives import find_directive_term_hits

    nfkc_term = unicodedata.normalize("NFKC", term)
    return any(
        find_directive_term_hits(unicodedata.normalize("NFKC", line), [nfkc_term])
        for line in lines
    )


def parse_extracted_terms(raw: str, shown_text: str) -> Optional[List[str]]:
    """Model output → clean terms; ``None`` when the output is not the contract.

    A parsed object with no usable term returns ``[]`` (the model answered
    "nothing here"); ``None`` means the answer could not be read at all, which
    the caller treats as a failed tier.

    A term must appear inside one line of ``shown_text`` (whitespace-, case-
    and script-insensitively): the model distills, it does not invent. ASR
    splits Chinese into spaced characters, so "工 作" in a line still backs
    "工作"; but the end of one line and the start of the next never join into
    a term neither line contains.

    An answer whose ``bans`` list has entries but none of the expected shape
    (``[null]``, ``[1]``), or whose every candidate is longer than the store
    accepts (40 characters), is malformed, not a refusal. An entry whose
    ``kind`` is present and is not ``ban_topic`` is not a topic ban and is
    skipped (``null`` included); a missing ``kind`` is accepted.
    """  # noqa: DOCSTRING_CJK
    from config import USER_DIRECTIVE_EXTRACTION_MAX_TERMS
    from memory.user_directives import _TERM_MAX_LEN, _normalize_term
    from utils.file_utils import robust_json_loads

    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text[:4].lower() == "json":
            text = text[4:].strip()
    if not text:
        return None
    try:
        parsed = robust_json_loads(text)
    except Exception:  # noqa: BLE001 — malformed output is a failed answer
        return None
    if not isinstance(parsed, dict):
        return None
    bans = parsed.get("bans")
    if not isinstance(bans, list):
        return None
    shown_lines = [line for line in (shown_text or "").split("\n") if line.strip()]
    haystacks = [_squeeze(line) for line in shown_lines]
    well_formed = [
        item for item in bans
        if isinstance(item, str) or (isinstance(item, dict) and isinstance(item.get("term"), str))
    ]
    if bans and not well_formed:
        return None
    terms: List[str] = []
    seen: set[str] = set()
    too_long = 0
    for item in well_formed:
        if isinstance(item, dict):
            if "kind" in item and item["kind"] != _KIND:
                continue
            raw_term = item.get("term")
        else:
            raw_term = item
        joined = _join_spaced_cjk(raw_term)
        if isinstance(joined, str) and len(joined.strip()) > _TERM_MAX_LEN:
            too_long += 1
            continue
        term = _normalize_term(joined)
        if term is None or is_semantically_empty_term(unicodedata.normalize("NFKC", term)):
            continue
        squeezed = _squeeze(term)
        if not squeezed or squeezed in seen or not any(squeezed in h for h in haystacks):
            continue
        if _SPACED_WORD_RE.search(term) and not _backed_as_word(term, shown_lines):
            # Words of spaced scripts are checked as whole words, with case
            # when the gates use case ("US"), the way the hard gates match
            # them later: "work" is not backed by "homework", "US" not by
            # "AUS" or the pronoun "us".
            continue
        seen.add(squeezed)
        terms.append(term)
        if len(terms) >= USER_DIRECTIVE_EXTRACTION_MAX_TERMS:
            break
    if not terms and too_long:
        # Nothing usable and at least one candidate was over the store's limit
        # (the rest, if any, were dropped as empty or unsupported): the model
        # copied a whole phrase instead of distilling it. That is an unusable
        # answer, not a refusal, so the caller tries the next tier.
        return None
    return terms


def _tier_usable(api_config: Any) -> bool:
    """A model, an endpoint and a credential.

    The credential test matches the other conversation-tier callers (a key,
    or the ChatGPT subscription), plus user-entered custom endpoints, which
    are often local servers that take no key at all.
    """
    if not isinstance(api_config, dict):
        return False
    if not api_config.get("model") or not api_config.get("base_url"):
        return False
    return bool(
        api_config.get("api_key")
        or api_config.get("provider_type") == "chatgpt"
        or api_config.get("is_custom")
    )


async def _acall_tier(config_manager: Any, tier: str, prompt: str) -> Optional[str]:
    """Raw model text from ``tier``; ``None`` when the tier is unusable or the call failed."""
    from config import (
        USER_DIRECTIVE_EXTRACTION_MAX_OUTPUT_TOKENS,
        USER_DIRECTIVE_EXTRACTION_TIMEOUT_SECONDS,
    )
    from utils.llm_client import create_chat_llm_async
    from utils.token_tracker import set_call_type

    try:
        api_config = await config_manager.aget_model_api_config(tier)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[Directives] %s tier config unavailable: %s", tier, type(exc).__name__)
        return None
    if not _tier_usable(api_config):
        logger.debug("[Directives] %s tier not configured", tier)
        return None
    set_call_type(_CALL_TYPE)
    try:
        async with asyncio.timeout(USER_DIRECTIVE_EXTRACTION_TIMEOUT_SECONDS):
            llm = await create_chat_llm_async(
                api_config["model"], api_config["base_url"], api_config.get("api_key"),
                timeout=USER_DIRECTIVE_EXTRACTION_TIMEOUT_SECONDS, max_retries=0,
                max_completion_tokens=USER_DIRECTIVE_EXTRACTION_MAX_OUTPUT_TOKENS,
                provider_type=api_config.get("provider_type"),
                api_protocol=api_config.get("api_protocol"),
            )
            try:
                response = await llm.ainvoke(prompt)  # noqa: LLM_INPUT_BUDGET  # build_extraction_prompt caps every line (USER_DIRECTIVE_EXTRACTION_*_MAX_TOKENS).
            finally:
                await llm.aclose()
    except Exception as exc:  # noqa: BLE001 — fail-open: try the next tier or record nothing
        logger.debug("[Directives] %s tier call failed: %s", tier, type(exc).__name__)
        return None
    content = getattr(response, "content", "")
    return content if isinstance(content, str) else str(content or "")


async def aconfirm_directive_terms(
    context_lines: Sequence[Tuple[str, str]],
    judged: Sequence[str],
    lang: str,
    *,
    config_manager: Any = None,
) -> List[str]:
    """Ask the model which of ``judged`` are real ban requests; return the terms.

    Recognition tier first, conversation tier when recognition is unusable,
    failed, or answered outside the contract. ``[]`` on every failure.
    """
    from config import (
        USER_DIRECTIVE_EXTRACTION_FALLBACK_MODEL_TIER,
        USER_DIRECTIVE_EXTRACTION_MODEL_TIER,
    )

    if not judged:
        return []
    if config_manager is None:
        from utils.config_manager import get_config_manager
        config_manager = get_config_manager()
    prompt, shown_text = build_extraction_prompt(context_lines, judged, lang)
    tiers = list(dict.fromkeys((
        USER_DIRECTIVE_EXTRACTION_MODEL_TIER,
        USER_DIRECTIVE_EXTRACTION_FALLBACK_MODEL_TIER,
    )))
    for tier in tiers:
        raw = await _acall_tier(config_manager, tier, prompt)
        if raw is None:
            continue
        terms = parse_extracted_terms(raw, shown_text)
        if terms is None:
            logger.debug("[Directives] %s tier answered outside the contract", tier)
            continue
        return terms
    return []


def _short_locale(lang: str) -> str:
    try:
        from utils.language_utils import normalize_language_code
        return normalize_language_code(lang, format="short") or "zh"
    except Exception:  # pragma: no cover - defensive
        return (lang or "zh").split("-", 1)[0] or "zh"


async def aextract_and_record_directives(
    character_name: str,
    messages: Iterable[Any],
    lang: str,
    *,
    context: Any = None,
    conversation_at: Any = None,
    turn_id: Optional[str] = None,
    config_manager: Any = None,
    manager: Any = None,
) -> int:
    """Post-turn entry point: returns how many directives were stored. Never raises.

    ``context`` is the snapshot ``snapshot_directive_context`` took when the
    turn was accepted; ``None`` (work items queued before this field existed)
    means no carried context.

    ``turn_id`` identifies the turn (the outbox operation id): a replay of the
    same turn after a restart does not count the request twice.

    ``conversation_at`` is when the turn happened (a ``datetime``; the outbox
    keeps it). Directives are stamped with it rather than "now", so a turn
    replayed after the memory server was down for days does not get a fresh
    lifetime for a request that has long expired.

    Each judged message is asked about with only the lines before it, in
    order. A batch can hold several turns (a failed write is carried into the
    next one), and "别提这个了" after a later question must not be read as
    referring to an earlier one.
    """  # noqa: DOCSTRING_CJK
    from config import USER_DIRECTIVE_EXTRACTION_MAX_MESSAGES, USER_DIRECTIVE_EXTRACTION_MAX_TERMS

    try:
        if not character_name:
            return 0
        lines = _turn_lines(list(messages or ()))
        previous = _coerce_context(context)
        judged_indexes = [
            index for index, (role, text) in enumerate(lines)
            if role == "human" and has_explicit_ban_cue(text)
        ][-USER_DIRECTIVE_EXTRACTION_MAX_MESSAGES:]
        if not judged_indexes:
            return 0
        if manager is None:
            from memory.user_directives import get_user_directives_manager
            manager = get_user_directives_manager()
        # Removals by the user after this point (memory browser) win over
        # whatever the confirmation below returns.
        mark = getattr(manager, "removal_mark", None)
        removal_mark = mark() if callable(mark) else None
        terms: List[str] = []
        seen: set[str] = set()
        for index in judged_indexes:
            # Context: carried lines plus this batch's lines before this
            # message, in their original order. A line said after a request
            # ("ok, let's talk about X then") never looks like what "this"
            # referred to.
            found = await aconfirm_directive_terms(
                previous + lines[:index], [lines[index][1]], lang,
                config_manager=config_manager,
            )
            for term in found:
                key = _squeeze(term)
                if key not in seen and len(terms) < USER_DIRECTIVE_EXTRACTION_MAX_TERMS:
                    seen.add(key)
                    terms.append(term)
        if not terms:
            logger.debug(
                "[Directives] %s: %d cue hit(s), nothing confirmed",
                character_name, len(judged_indexes),
            )
            return 0
        locale = _short_locale(lang)
        stamp = _timestamp(conversation_at)
        stored = 0
        for term in terms:
            try:
                written = await manager.arecord(
                    character_name, locale=locale, kind=_KIND, term=term, source="llm",
                    **({"unless_removed_since": removal_mark} if removal_mark is not None else {}),
                    **({"turn_id": turn_id} if turn_id else {}),
                    **({"said_at": stamp} if stamp is not None else {}),
                )
            except Exception as exc:  # noqa: BLE001 — fenced / retired / disk errors
                logger.debug("[Directives] %s: store skipped: %s", character_name, type(exc).__name__)
                continue
            if written:
                stored += 1
        logger.info(
            "[Directives] %s: %d cue hit(s), %d term(s) confirmed, %d stored",
            character_name, len(judged_indexes), len(terms), stored,
        )
        return stored
    except Exception as exc:  # noqa: BLE001 — background task, fail-open
        logger.debug("[Directives] %s: extraction skipped: %s", character_name, type(exc).__name__)
        return 0


def _timestamp(value: Any) -> Optional[float]:
    """Epoch seconds from a ``datetime`` (or a number), never later than now.

    ``None`` when unusable. Clamped like the other post-turn writers: a clock
    that moved backwards must not stamp a directive in the future.
    """
    try:
        if value is None:
            return None
        if hasattr(value, "timestamp"):
            stamp = float(value.timestamp())
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            stamp = float(value)
        else:
            return None
    except (OverflowError, OSError, ValueError):
        return None
    return min(stamp, time.time())
