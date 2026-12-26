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

"""Main-side client of the public-knowledge subsystem.

Public knowledge lives in the Memory Server (``/internal/knowledge/*``); Main
never imports the ``knowledge`` package. This module holds what Main
needs:

* the ``query_public_knowledge`` tool: an HTTP call with a timeout, written
  like ``recall_memory`` -> ``/query_memory/{name}``. Any failure reads as "no
  result", so a broken knowledge base never stalls a reply;
* a cached "is there anything to query" flag. The default project guide makes
  the tool available in a new library. Disabling knowledge or removing or
  disabling the last enabled pack drops its schema from sessions.
  The flag is refreshed in the background when stale, and pushed
  whenever Main's management proxy sees a fresh value; on a change, every
  session manager re-registers its builtin tools and syncs them;
* revocable permissions for knowledge carried across requests.
"""

from __future__ import annotations

import asyncio
import functools
import math
import time
import weakref
from typing import Any, Callable

from config.prompts.prompts_knowledge import (
    PUBLIC_KNOWLEDGE_MATERIAL_TYPE_DESCRIPTION,
    PUBLIC_KNOWLEDGE_MODE_DESCRIPTION,
    PUBLIC_KNOWLEDGE_NO_RESULT,
    PUBLIC_KNOWLEDGE_QUERY_DESCRIPTION,
    PUBLIC_KNOWLEDGE_TOOL_DESCRIPTION,
)
from config.prompts.prompts_sys import _loc, normalize_sys_prompt_locale
from main_logic.tool_calling import ToolDefinition
from utils.logger_config import get_module_logger


logger = get_module_logger(__name__, "Main")

TOOL_NAME = "query_public_knowledge"
QUERY_TIMEOUT_SECONDS = 3.0
QUERY_BUDGET_MS = 2_000
MAX_QUERY_CHARS = 500
MAX_TOOL_LIMIT = 3
# A GPT-Live update holds 500 tokens; leave room for the JSON envelope.
LIVE_REPLY_MAX_TOKENS = 420
AVAILABILITY_TIMEOUT_SECONDS = 1.0
AVAILABILITY_TTL_SECONDS = 60.0
AVAILABILITY_RETRY_SECONDS = 15.0
AVAILABILITY_EXPIRY_SECONDS = 180.0

_tool_available = False
_confirmed_at = 0.0
_startup_probe_until: float | None = None
_next_check_at = 0.0
_refresh_task: asyncio.Task[None] | None = None
_refresh_timer: asyncio.TimerHandle | None = None
_timer_due = 0.0
_listeners: "weakref.WeakSet[Any]" = weakref.WeakSet()
_resident_blocks: weakref.WeakSet[ResidentKnowledge] = weakref.WeakSet()


class ResidentKnowledge:
    """Revocable permission for one rendered block, including a lookup in flight.

    Main keeps no message text or session references here. The request builder
    owns the permission for as long as it can reuse the block.
    """

    def __init__(self) -> None:
        self.card_ids: tuple[str, ...] | None = None
        self.valid = True
        _resident_blocks.add(self)

    def __call__(self) -> bool:
        return self.valid


def _revoke_resident(*, pack_id: str = "", cards: frozenset[str] = frozenset()) -> None:
    for block in list(_resident_blocks):
        # A rendered block may combine cards. Drop it whole and let a later
        # lookup bring back the still-eligible cards. A pending lookup has
        # no ids yet and may have read its snapshot before the policy change.
        if (block.card_ids is None or not (pack_id or cards)
                or any(card in cards or card.partition("/")[0] == pack_id for card in block.card_ids)):
            block.valid = False


def tool_available() -> bool:
    """Whether ``query_public_knowledge`` should be offered to the model."""
    return _tool_available


def should_request_turn_context() -> bool:
    """Let a first text turn ask Memory while its startup status is still unknown."""
    global _startup_probe_until
    if tool_available() or _confirmed_at:
        return tool_available()
    now = time.monotonic()
    if _startup_probe_until is None:
        _startup_probe_until = now + AVAILABILITY_RETRY_SECONDS
    return now < _startup_probe_until


def add_availability_listener(owner: Any) -> None:
    """Track a session manager; it must provide ``_on_public_knowledge_availability``."""
    _listeners.add(owner)


def note_availability(payload: object) -> None:
    """Apply policy revocations even if other packs keep the tool available."""
    global _confirmed_at
    if not isinstance(payload, dict):
        return
    if payload.get("ok") is True:
        pack_id = payload.get("pack_id")
        revoked = payload.get("revoked_card_ids")
        if isinstance(revoked, list) and revoked and all(isinstance(key, str) for key in revoked):
            _revoke_resident(cards=frozenset(revoked))
        if isinstance(pack_id, str) and pack_id and (
            payload.get("pack_enabled") is False or payload.get("auto_context") is False
            or payload.get("effective_material_type") == "corpus"
            or (payload.get("disabled") is True and not revoked)
            or (isinstance(payload.get("removed_entries"), int) and payload["removed_entries"] > 0)
        ):
            _revoke_resident(pack_id=pack_id)
    if not isinstance(payload.get("tool_available"), bool):
        return
    # A startup reply cannot tell us which packs will be available once ready.
    if payload.get("ready") is not False:
        _confirmed_at = time.monotonic()
    _set_tool_available(payload["tool_available"])


def _set_tool_available(value: bool) -> None:
    global _tool_available, _next_check_at
    _next_check_at = time.monotonic() + AVAILABILITY_TTL_SECONDS
    # Until the first confirmation, neither an unready reply nor a failed
    # refresh can revoke a first-turn lookup that is waiting for startup.
    if not value and _confirmed_at:
        _revoke_resident()
    if value == _tool_available:
        return
    _tool_available = value
    logger.info("[public-knowledge] tool availability -> %s", value)
    for owner in list(_listeners):
        try:
            owner._on_public_knowledge_availability()
        except Exception as exc:
            logger.warning(
                "[public-knowledge] availability listener failed: %s", type(exc).__name__
            )


def schedule_availability_refresh(memory_server_port: int, *, force: bool = False) -> None:
    """Refresh the flag in the background when it is stale; never blocks."""
    global _refresh_task
    now = time.monotonic()
    if not force and now < _next_check_at:
        # Fresh (e.g. noted from a management reply before any session
        # existed): make sure a timer will still refresh it when it expires,
        # since nothing else calls this periodically.
        if _timer_due <= now and math.isfinite(_next_check_at):
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            _arm_refresh_timer(memory_server_port, _next_check_at - now)
        return
    if _refresh_task is not None and not _refresh_task.done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _refresh_task = loop.create_task(
        _refresh_availability(memory_server_port), name="public-knowledge-availability"
    )


async def _refresh_availability(memory_server_port: int) -> None:
    global _next_check_at
    delay = AVAILABILITY_RETRY_SECONDS
    confirmed = False
    try:
        from utils.internal_http_client import get_internal_http_client

        response = await get_internal_http_client().get(
            f"http://127.0.0.1:{memory_server_port}/internal/knowledge/availability",
            timeout=AVAILABILITY_TIMEOUT_SECONDS,
        )
        if response.is_success:
            payload = response.json()
            note_availability(payload)
            if isinstance(payload, dict) and payload.get("ready") is True:
                delay = AVAILABILITY_TTL_SECONDS
                confirmed = True
    except Exception as exc:
        logger.debug("[public-knowledge] availability check failed: %s", type(exc).__name__)
    if not confirmed and time.monotonic() - _confirmed_at > AVAILABILITY_EXPIRY_SECONDS:
        # No confirmation for a long while: stop offering a tool whose every
        # call would only wait for the Memory Server to fail.
        _set_tool_available(False)
    # Keep the flag fresh on our own: an import finishes in the background and
    # may be started by a page that closes before seeing it complete, and a
    # session that is already up does not re-register its tools. Retry soon
    # while the runtime is starting or unreachable, otherwise once per TTL.
    _next_check_at = time.monotonic() + delay
    _arm_refresh_timer(memory_server_port, delay)


def _arm_refresh_timer(memory_server_port: int, delay: float) -> None:
    global _refresh_timer, _timer_due
    if _refresh_timer is not None:
        _refresh_timer.cancel()
    _timer_due = time.monotonic() + delay
    _refresh_timer = asyncio.get_running_loop().call_later(
        delay, functools.partial(schedule_availability_refresh, memory_server_port, force=True)
    )


def reset_for_tests() -> None:
    global _tool_available, _next_check_at, _refresh_task, _refresh_timer, _confirmed_at, _timer_due
    global _startup_probe_until
    _tool_available = False
    _timer_due = 0.0
    _confirmed_at = 0.0
    _startup_probe_until = None
    _next_check_at = 0.0
    _refresh_task = None
    if _refresh_timer is not None:
        _refresh_timer.cancel()
    _refresh_timer = None
    _listeners.clear()
    _resident_blocks.clear()


def _clean_arguments(arguments: object) -> dict[str, Any] | None:
    args = arguments if isinstance(arguments, dict) else {}
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return None
    mode = args.get("mode") if args.get("mode") in ("lookup", "sample") else "lookup"
    material_type = args.get("material_type")
    if material_type not in ("auto", "knowledge", "corpus"):
        material_type = "auto"
    limit = args.get("limit")
    if not isinstance(limit, int) or isinstance(limit, bool):
        limit = MAX_TOOL_LIMIT
    return {
        "query": query.strip()[:MAX_QUERY_CHARS],
        "mode": mode,
        "material_type": material_type,
        "limit": min(max(limit, 1), MAX_TOOL_LIMIT),
    }


async def query_public_knowledge(
    arguments: object, *, memory_server_port: int, language: str | None, max_tokens: int | None = None
) -> str:
    """Run one tool call against the Memory Server; failures read as no result.

    ``max_tokens`` bounds the whole result for a route with a small transport
    limit. Without it the reply keeps every card at its usual length.

    Logging keeps to metadata at INFO (mode, result, hit count, elapsed);
    query text stays out of the persisted log.
    """
    lang = normalize_sys_prompt_locale(language)
    no_result = _loc(PUBLIC_KNOWLEDGE_NO_RESULT, lang)
    body = _clean_arguments(arguments)
    if body is None:
        return no_result
    started = time.monotonic()
    payload: dict[str, Any] = {}
    try:
        from utils.internal_http_client import get_internal_http_client

        response = await get_internal_http_client().post(
            f"http://127.0.0.1:{memory_server_port}/internal/knowledge/query",
            json={
                **body, "budget_ms": QUERY_BUDGET_MS, "language": language,
                **({} if max_tokens is None else {"max_tokens": max_tokens}),
            },
            timeout=QUERY_TIMEOUT_SECONDS,
        )
        if response.is_success:
            decoded = response.json()
            payload = decoded if isinstance(decoded, dict) else {}
            note_availability(payload)
        else:
            logger.warning("[public-knowledge] query returned status=%s", response.status_code)
    except Exception as exc:
        logger.warning("[public-knowledge] query failed (%s); no result", type(exc).__name__)
    result = str(payload.get("result") or "error")
    context = payload.get("context")
    hits = payload.get("hits") if isinstance(payload.get("hits"), list) else []
    logger.info(
        "[public-knowledge] tool mode=%s result=%s hits=%d elapsed=%dms",
        body["mode"], result, len(hits), int((time.monotonic() - started) * 1000),
    )
    if result == "matched" and isinstance(context, str) and context.strip():
        return context
    return no_result


_BUILTIN_METADATA = {"source": "builtin", "domain": "public_knowledge"}


def is_builtin_definition(tool: ToolDefinition) -> bool:
    """Whether ``tool`` is this builtin (and not another source using the name)."""
    metadata = getattr(tool, "metadata", None) or {}
    return all(metadata.get(key) == value for key, value in _BUILTIN_METADATA.items())


def build_tool_definition(
    language: str | None, handler: Callable[[dict], Any]
) -> ToolDefinition:
    lang = normalize_sys_prompt_locale(language)
    return ToolDefinition(
        name=TOOL_NAME,
        description=_loc(PUBLIC_KNOWLEDGE_TOOL_DESCRIPTION, lang),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": _loc(PUBLIC_KNOWLEDGE_QUERY_DESCRIPTION, lang),
                },
                "mode": {
                    "type": "string",
                    "enum": ["lookup", "sample"],
                    "description": _loc(PUBLIC_KNOWLEDGE_MODE_DESCRIPTION, lang),
                },
                "material_type": {
                    "type": "string",
                    "enum": ["auto", "knowledge", "corpus"],
                    "description": _loc(PUBLIC_KNOWLEDGE_MATERIAL_TYPE_DESCRIPTION, lang),
                },
            },
            "required": ["query"],
        },
        handler=handler,
        metadata=dict(_BUILTIN_METADATA),
    )
