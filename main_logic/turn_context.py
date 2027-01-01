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

"""Main-side providers of passive turn context, and the blocks they make.

When a text turn arrives, the session manager starts every provider at once
(``start_turn_context``) and collects them right before the reply is sent
(``collect_turn_context``), under one shared budget counted from the start
(``TURN_CONTEXT_BUDGET_SECONDS``). A provider that is not back by then is
dropped; the reply never waits past the budget.

Providers live in the Memory Server and are reached over HTTP:

* knowledge and corpus - ``/internal/knowledge/turn_context`` (only packs
  whose own switch is on, under the global knowledge switch);
* memories - ``/internal/memory/{name}/turn_context`` (the conversation
  setting ``autoMemoryRecallEnabled``, on by default).

What comes back becomes at most two user-role messages for the offline
client (``omni_offline_client.TurnContext``): a resident knowledge block and
an ephemeral turn block. Neither is ever saved anywhere.

While NekoPower is on, a turn also carries the task note (``with_task_note``):
a fixed reminder that a request is only acted on by a tool call made in the
same turn. It is there until she makes such a call, and again after a task had
to be filed for her: once the conversation shows her doing it she goes on, and
the note would only have her act on small talk too (2026-12-20, five chat
models). No provider makes it: it is added when the turn is handed to the
session, so it neither waits for a lookup nor takes any of its budget. Turns
she starts herself (a report, a plugin's message, a greeting) never get it.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Optional

from config.prompts.prompts_sys import _loc, normalize_sys_prompt_locale
from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME
from config.prompts.prompts_turn_context import (
    TURN_CONTEXT_CORPUS_BEGIN,
    TURN_CONTEXT_CORPUS_END,
    TURN_CONTEXT_CORPUS_NOTE,
    TURN_CONTEXT_KNOWLEDGE_BEGIN,
    TURN_CONTEXT_KNOWLEDGE_END,
    TURN_CONTEXT_KNOWLEDGE_NOTE,
    TURN_CONTEXT_MEMORY_BEGIN,
    TURN_CONTEXT_MEMORY_END,
    TURN_CONTEXT_MEMORY_NOTE,
    TURN_CONTEXT_TASK_NOTE,
    TURN_CONTEXT_TURN_BEGIN,
    TURN_CONTEXT_TURN_CLOSING,
    TURN_CONTEXT_TURN_END,
    TURN_CONTEXT_TURN_NOTE,
)
from config.turn_context_settings import (
    TURN_CONTEXT_BUDGET_SECONDS,
    TURN_CONTEXT_MIN_REMAINING_SECONDS,
    TURN_CONTEXT_QUERY_MAX_CHARS,
)
from main_logic.omni_offline_client import OmniOfflineClient, TurnContext
from main_logic.proactive_delivery import DELIVERY_RETRACTED_KEY
from utils.llm_client import HumanMessage
from utils.logger_config import get_module_logger
from utils.prompt_fence import fence_safe
from utils.tokenize import acount_tokens, count_tokens

logger = get_module_logger(__name__, "Main")

MEMORY_SETTING_KEY = "autoMemoryRecallEnabled"
# Slack on top of the remaining budget for the HTTP timeout itself; the
# collector stops waiting at the budget anyway and cancels the call.
_HTTP_SLACK_SECONDS = 0.25
_MIN_PROVIDER_BUDGET_MS = 50


@dataclass
class TurnContextJob:
    """Provider calls of one text turn, all under one deadline."""

    started: float
    deadline: float
    language: str
    tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    # The session the lookup was made for: it excluded that session's
    # resident cards, so its results fit no other session.
    session: Any = None

    def cancel(self) -> None:
        for task in self.tasks.values():
            if not task.done():
                task.cancel()


def _remaining_ms(deadline: float) -> int:
    return max(int((deadline - time.monotonic()) * 1000), 0)


async def _post_json(url: str, payload: dict, *, deadline: float) -> dict | None:
    from utils.internal_http_client import get_internal_http_client

    timeout = max(deadline - time.monotonic(), 0.0) + _HTTP_SLACK_SECONDS
    response = await get_internal_http_client().post(url, json=payload, timeout=timeout)
    if not response.is_success:
        logger.info("[turn-context] %s returned status=%s", url.rsplit("/", 1)[-1], response.status_code)
        return None
    decoded = response.json()
    return decoded if isinstance(decoded, dict) else None


async def _fetch_knowledge(
    port: int, text: str, exclude_card_ids: list[str], language: str, deadline: float
) -> dict | None:
    from main_logic import public_knowledge

    permission = public_knowledge.ResidentKnowledge()
    payload = await _post_json(
        f"http://127.0.0.1:{port}/internal/knowledge/turn_context",
        {
            "text": text,
            "exclude_card_ids": exclude_card_ids,
            "budget_ms": max(_remaining_ms(deadline), _MIN_PROVIDER_BUDGET_MS),
            "language": language,
        },
        deadline=deadline,
    )
    if payload is not None:
        permission.card_ids = tuple(_section(payload, "knowledge")[1])
        public_knowledge.note_availability(payload)
        # This callback stays on Main, outside the message and its metadata.
        return {**payload, "_resident_valid": permission}
    return payload


async def _fetch_memory(
    port: int,
    character_name: str,
    text: str,
    language: str,
    session_started_at: float | None,
    deadline: float,
    settings_loader,
    exclude_memory_ids: list[str] = (),
) -> dict | None:
    try:
        settings = await settings_loader()
    except Exception:  # noqa: BLE001 - a broken settings read keeps the default
        settings = {}
    if not bool((settings or {}).get(MEMORY_SETTING_KEY, True)):
        return None
    return await _post_json(
        f"http://127.0.0.1:{port}/internal/memory/{character_name}/turn_context",
        {
            "text": text,
            "budget_ms": max(_remaining_ms(deadline), _MIN_PROVIDER_BUDGET_MS),
            "language": language,
            "session_started_at": session_started_at,
            "exclude_memory_ids": list(exclude_memory_ids),
        },
        deadline=deadline,
    )


def start_turn_context(
    *,
    port: int,
    character_name: str,
    text: str,
    language: Optional[str],
    exclude_card_ids: Iterable[str] = (),
    exclude_memory_ids: Iterable[str] = (),
    knowledge_available: bool,
    session_started_at: float | None,
    settings_loader,
    started: float | None = None,
) -> TurnContextJob | None:
    """Start every provider for one text turn; None when there is no text.

    The budget counts from ``started`` (a monotonic time, default now: when
    the message reached Main), so time spent starting or handing over the
    session comes out of it; the providers still get at least
    ``TURN_CONTEXT_MIN_REMAINING_SECONDS``.
    """
    query = str(text or "").strip()[:TURN_CONTEXT_QUERY_MAX_CHARS]
    if not query:
        return None
    now = time.monotonic()
    started = now if started is None else min(started, now)
    deadline = max(started + TURN_CONTEXT_BUDGET_SECONDS, now + TURN_CONTEXT_MIN_REMAINING_SECONDS)
    job = TurnContextJob(
        started=started,
        deadline=deadline,
        language=normalize_sys_prompt_locale(language),
    )
    if knowledge_available:
        job.tasks["knowledge"] = asyncio.create_task(
            _fetch_knowledge(port, query, list(exclude_card_ids), language or job.language, job.deadline)
        )
    job.tasks["memory"] = asyncio.create_task(
        _fetch_memory(
            port, character_name, query, language or job.language,
            session_started_at, job.deadline, settings_loader,
            exclude_memory_ids=list(exclude_memory_ids),
        )
    )
    for task in job.tasks.values():
        task.add_done_callback(_consume_result)
    return job


def _consume_result(task: asyncio.Task[Any]) -> None:
    if not task.cancelled():
        task.exception()


async def collect_turn_context(job: TurnContextJob | None) -> dict[str, dict | None]:
    """What each provider returned by the deadline (None for the rest)."""
    if job is None or not job.tasks:
        return {}
    remaining = max(job.deadline - time.monotonic(), 0.0)
    done, pending = await asyncio.wait(set(job.tasks.values()), timeout=remaining)
    results: dict[str, dict | None] = {}
    for name, task in job.tasks.items():
        if task in done and not task.cancelled() and task.exception() is None:
            results[name] = task.result()
        else:
            results[name] = None
            if task in pending:
                task.cancel()
                logger.info("[turn-context] %s provider missed the %.2fs budget", name, TURN_CONTEXT_BUDGET_SECONDS)
            elif not task.cancelled() and task.exception() is not None:
                logger.info(
                    "[turn-context] %s provider failed: %s", name, type(task.exception()).__name__
                )
    return results


def _section(payload: dict | None, key: str) -> tuple[str, list[str]]:
    section = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(section, dict):
        return "", []
    context = section.get("context")
    ids = section.get("card_ids")
    return (
        context.strip() if isinstance(context, str) else "",
        [item for item in ids if isinstance(item, str)] if isinstance(ids, list) else [],
    )


def build_turn_context(results: dict[str, dict | None], language: str) -> TurnContext | None:
    """Synchronous entry point for callers outside the server's event loop."""
    context = _render_turn_context(results, language)
    if context is None or context.resident is None:
        return context
    return replace(context, resident_tokens=count_tokens(context.resident.content))


async def abuild_turn_context(results: dict[str, dict | None], language: str) -> TurnContext | None:
    """Keep permission checks on the event loop and run only tokenization off it."""
    context = _render_turn_context(results, language)
    if context is None or context.resident is None:
        return context
    tokens = await acount_tokens(context.resident.content)
    if context.resident_valid is not None and not context.resident_valid():
        if context.ephemeral is None:
            return None
        return replace(context, resident=None, resident_ids=(), resident_valid=None)
    return replace(context, resident_tokens=tokens)


def _render_turn_context(results: dict[str, dict | None], language: str) -> TurnContext | None:
    """Build the two blocks before counting the resident text."""
    lang = normalize_sys_prompt_locale(language)
    knowledge = results.get("knowledge")
    memory = results.get("memory")
    knowledge_text, knowledge_ids = _section(knowledge, "knowledge")
    resident_valid = knowledge.get("_resident_valid") if isinstance(knowledge, dict) else None
    corpus_text, _corpus_ids = _section(knowledge, "corpus")
    memory_text = ""
    memory_ids: list[str] = []
    if isinstance(memory, dict) and memory.get("result") == "matched":
        raw = memory.get("context")
        memory_text = raw.strip() if isinstance(raw, str) else ""
        raw_ids = memory.get("memory_ids")
        if memory_text and isinstance(raw_ids, list):
            memory_ids = [item for item in raw_ids if isinstance(item, str) and item]

    resident = None
    if knowledge_text and knowledge_ids and (not callable(resident_valid) or resident_valid()):
        text = "\n".join((
            _loc(TURN_CONTEXT_KNOWLEDGE_BEGIN, lang),
            _loc(TURN_CONTEXT_KNOWLEDGE_NOTE, lang),
            fence_safe(knowledge_text),
            _loc(TURN_CONTEXT_KNOWLEDGE_END, lang),
        ))
        resident = HumanMessage(content=text, metadata={"turn_context": "resident"})

    ephemeral = None
    if corpus_text or memory_text:
        lines = [_loc(TURN_CONTEXT_TURN_BEGIN, lang), _loc(TURN_CONTEXT_TURN_NOTE, lang)]
        if corpus_text:
            lines += [
                _loc(TURN_CONTEXT_CORPUS_BEGIN, lang),
                _loc(TURN_CONTEXT_CORPUS_NOTE, lang),
                fence_safe(corpus_text),
                _loc(TURN_CONTEXT_CORPUS_END, lang),
            ]
        if memory_text:
            lines += [
                _loc(TURN_CONTEXT_MEMORY_BEGIN, lang),
                _loc(TURN_CONTEXT_MEMORY_NOTE, lang),
                fence_safe(memory_text),
                _loc(TURN_CONTEXT_MEMORY_END, lang),
            ]
        lines += [_loc(TURN_CONTEXT_TURN_END, lang), _loc(TURN_CONTEXT_TURN_CLOSING, lang)]
        ephemeral = HumanMessage(content="\n".join(lines), metadata={"turn_context": "ephemeral"})

    if resident is None and ephemeral is None:
        return None
    return TurnContext(
        resident=resident,
        resident_ids=tuple(knowledge_ids) if resident is not None else (),
        resident_valid=resident_valid if resident is not None and callable(resident_valid) else None,
        ephemeral=ephemeral,
        memory_ids=tuple(memory_ids),
    )


async def prepare_duplex_cards(manager, session):
    """One optional, bounded text-only projection of cards shown during Duplex."""
    cards = getattr(getattr(manager, "_task_outcome", None), "duplex_cards", None)
    if not isinstance(cards, dict) or not cards or not isinstance(session, OmniOfflineClient):
        return None

    import json
    from main_logic.omni_offline_client._turn_context import CardProjection, _advice_envelope
    from main_logic.proactive_delivery import callback_is_expired
    from utils.tokenize import count_tokens

    snapshot = tuple(reversed(cards.items()))
    turn = getattr(manager, "_user_turn_serial", None)
    reader = object()
    locale = getattr(manager, "user_language", None)

    def render():
        # Include a fresh localized reference envelope even when a shorter
        # one can be shared with existing advice. No cost on empty turns.
        before, after = _advice_envelope("", locale, card_only=True)
        allowance = max(0, 128 - count_tokens(before) - count_tokens(after) - 2)
        rows = []
        for key, card in snapshot:
            row = {"status": fence_safe(card["status"]), "summary": fence_safe(card["summary"])}
            text = json.dumps({"task_card": row}, ensure_ascii=False, separators=(",", ":"))
            cost = count_tokens("\n" + text)
            rows.append((key, card, text if row["summary"].strip() else "", cost))
        return rows, allowance

    try:
        rows, allowance = await asyncio.to_thread(render)
    except Exception:
        # A malformed card cannot block an ordinary chat.
        return None

    def current():
        return (manager.session is session and getattr(manager, "_reload_pending", False) is not True
                and getattr(getattr(manager, "_task_outcome", None), "duplex_cards", None) is cards
                and getattr(manager, "_user_turn_serial", None) == turn
                and getattr(manager, "user_language", None) == locale)

    included = []

    def consume():
        included.clear()
        if current():
            for key, card in snapshot:
                if cards.get(key) is card:
                    cards.pop(key)

    def eligible(card):
        role = (manager.lanlan_name, getattr(manager, "_window_initial_uid", None))
        return card["role"] == role and not callback_is_expired(card)

    def cache_guard():
        # Bind the exact rows sent, not a future preview or cards omitted for
        # lack of room. Rebuilding a request can produce a different subset.
        if not included:
            return None
        sent = tuple(included)
        included.clear()
        return lambda: current() and all(
            cards.get(key) is card and card.get("_reader") is reader and eligible(card)
            for key, card in sent
        )

    def preview(room):
        included.clear()
        if not current():
            return ""
        lines = []
        budget = allowance
        for key, card, text, cost in rows:
            # A cancelled build may never reach its fallback. Only this
            # turn's original reader can use a card once previewed.
            if cards.get(key) is not card or card.setdefault("_reader", reader) is not reader:
                continue
            if not text or not eligible(card):
                continue
            size = len(text.encode("utf-8")) + 1
            if cost <= budget and size <= room:
                included.append((key, card))
                lines.append(text)
                room -= size
                budget -= cost
        return "\n".join(lines)

    return CardProjection(preview, consume, cache_guard)


def with_task_note(manager, turn_context, session, user_text, *, speech_id=None, card_reader=None, ingress_time=None):
    """Prepare an ordinary user turn at dispatch to its actual offline session.

    A just-finished tutorial and Duplex cards are independent of task tools.
    A server-stamped text input that predates the curtain call cannot claim it.

    With task tools the turn is named, so that a task the post-turn check files for her can be
    put back into it (``record_filed_task``), and gets the task note unless
    her last task went out by a call of her own. ``speech_id`` is the id her
    reply speaks under (default: the current one).
    """
    if not isinstance(session, OmniOfflineClient) or not str(user_text or "").strip():
        return turn_context
    if getattr(manager, "_tutorial_theater", None) is not None:
        from main_logic.tutorial_theater import take_reader

        reader = take_reader(manager, session, speech_id, ingress_time)
        if reader is not None:
            turn_context = replace(turn_context or TurnContext(), read_tutorial=reader)
    if card_reader is not None:
        turn_context = replace(
            turn_context or TurnContext(), read_card=card_reader,
            advice_locale=getattr(manager, "user_language", None),
        )
    tool = manager.tool_registry.get(DISPATCH_TOOL_NAME) if session.offers_tool(DISPATCH_TOOL_NAME) else None
    if tool is None or tool.metadata.get("source") != "builtin":
        # No task tools, or a plugin holds the name: not what the note is about.
        return turn_context
    from main_logic.self_settings.turn_check import get_live_conversation_id
    from main_logic.toolkit.turn_check import user_turn_serial_is_noted, user_turn_serial_of
    from utils.turn_check import user_turn_key

    speech_id = speech_id or getattr(manager, "current_speech_id", None)
    serial = user_turn_serial_of(manager, speech_id) if user_turn_serial_is_noted(manager, speech_id) else None
    return replace(
        turn_context if turn_context is not None else TurnContext(),
        task_note=None if session.last_task_was_her_call(DISPATCH_TOOL_NAME) else _loc(
            TURN_CONTEXT_TASK_NOTE, normalize_sys_prompt_locale(getattr(manager, "user_language", None)),
        ),
        turn_key=user_turn_key(get_live_conversation_id(manager), serial, user_text),
    )


def notice_is_on_record(session, callback) -> bool:
    """Whether ``callback`` tells of a filed task that ``session`` shows in the
    reply she agreed in already."""
    key = callback.get("filed_task_key") if isinstance(callback, dict) else None
    return bool(key) and isinstance(session, OmniOfflineClient) and session.shows_filed_task(key)


def retract_notices_on_record(session, callbacks) -> bool:
    """Retract the queued notices ``session`` has no need of; whether there was one.

    Only for the session a text turn is being handed to, at that very moment: a
    turn that takes the queue just leaves them there, as the session may still
    be replaced before it is sent, and the new one shows no record.
    """
    on_record = [callback for callback in callbacks or () if notice_is_on_record(session, callback)]
    for callback in on_record:
        callback[DELIVERY_RETRACTED_KEY] = True
    return bool(on_record)


def describe(results: dict[str, dict | None], context: TurnContext | None) -> str:
    """One metadata line for the log (no content)."""
    parts = []
    for name in ("knowledge", "memory"):
        payload = results.get(name)
        if name not in results:
            continue
        parts.append(f"{name}={payload.get('result') if isinstance(payload, dict) else 'none'}")
    if context is not None:
        parts.append(f"resident_ids={len(context.resident_ids)}")
        parts.append(f"ephemeral={'yes' if context.ephemeral is not None else 'no'}")
    return " ".join(parts)
