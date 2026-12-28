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

"""Session API endpoints of the memory server, registered on
``runtime.app`` at import time (process-lifecycle endpoints live in
``runtime``). Also owns the /new_dialog QPS observability counter together
with its flush loop.

Domain-specific route groups (external import, theater/visit, scoped trust &
history, keyed staging/cancellation, scoped forget, trust/identity, and
memory browser) live in sibling modules under ``app/memory_server/`` and are
re-exported here so existing imports and monkeypatches targeting
``app.memory_server.routes`` keep working.
"""

# ruff: noqa: F401
import asyncio
import copy
import hashlib
import json
import os
import re
import time
from datetime import datetime, timedelta
from typing import Annotated, Literal, NamedTuple
from uuid import uuid4
from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field, ValidationError, field_validator
from config.prompts._gender import prompt_character
from config.prompts.prompts_sys import _loc
from config.prompts.prompts_memory import (
    INNER_THOUGHTS_HEADER,
    CHAT_GAP_NOTICE, CHAT_GAP_LONG_HINT, CHAT_GAP_CURRENT_TIME,
    CHAT_HOLIDAY_CONTEXT,
    LEGACY_SETTINGS_EMPTY,
    LEGACY_SETTINGS_HEADER,
    LEGACY_SETTINGS_SECTION_HEADER,
    MEMORY_RECALL_HEADER,
    MEMORY_RESULTS_HEADER,
    MEMORY_UNAVAILABLE_NOTICE,
    PERSONA_HEADER, INNER_THOUGHTS_DYNAMIC,
    RECENT_HISTORY_INTRO, NO_RECENT_HISTORY,
    get_theater_memory_context,
    _normalize_memory_prompt_lang,
)
from utils.frontend_utils import get_timestamp
from utils.recent_file import RecentFileLockTimeout, RecentLockDirectoryError
from utils.llm_tool_leak_filter import (
    strip_tool_call_leaks,
    strip_tool_call_leaks_from_parts,
)
from utils.screen_comment_guard import project_screen_history
from utils.language_utils import (
    get_global_language_full,
    is_supported_language_code,
    language_context,
    normalize_language_code,
)
from memory.message_sources import (
    is_theater_episode_summary,
    is_theater_memory_message,
    theater_memory_episode_key,
)
from utils.llm_client import (
    convert_to_messages,
    message_metadata,
    messages_from_dict,
    messages_to_dict,
)
from utils.time_format import format_elapsed as _format_elapsed
from utils.asyncio_retirement import await_retirement
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable
from utils.config_manager import get_reserved, normalize_character_id
from memory.external_markdown_import import MAX_ENTRIES, MAX_ENTRY_CHARS
from memory.outbox import OP_PERSIST_PROMPT_LOCALE, OP_POST_TURN_SIGNALS, OP_REPAIR_CACHE_INDEX
from memory.render_writes import guard_render_writes
from memory.persona.fusion import ExternalMemoryImportTooLargeError
from memory.pinned_facts import due_date as pinned_due_date
from utils.natural_expression_candidates import (
    CandidateMinerError,
    SourceMessage,
    build_user_review_report,
    normalize_language,
)
from . import extraction_backlog, gates, habitual_phrase_loop, locale_state, outbox_infra, post_turn, review, runtime
from . import signal_extraction
from ._shared import logger, validate_character_name_param
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name
from .rows import _extract_ai_response, _has_human_messages
from memory.recent import (
    CompressionSnapshot,
    RecentHistoryCapacityError,
    RecentHistoryContextUnavailableError,
    RecentHistoryCorruptError,
    RecentHistoryPendingError,
    RecentHistoryWriteFencedError,
    RecentSummaryBoundaryLostError,
    RecentSummaryPendingError,
    TheaterEpisodeRetracted,
    _positive_metadata_int,
    is_avatar_action_note,
    is_retracted_theater_episode,
    is_summary_boundary_dialogue,
    restored_theater_history,
    summary_boundary_index,
)
from .lifecycle_gate import CharacterWriteMode, character_write_policy
from .loop_scheduler import PollingLoopSpec, default_loop_scheduler
from .runtime import app
from utils.recent_file import KEYED_CACHE_KEY_RE as _KEYED_CACHE_KEY_RE  # noqa: E402
from utils.recent_file import RECENT_CONTEXT_PATTERN, RECENT_SYNC_ARRIVAL_META_KEY
from contextlib import AsyncExitStack, contextmanager


class HistoryRequest(BaseModel):
    input_history: str
    # Connector order for recent-history isolation only, never dialogue metadata.
    recent_context: str | None = Field(default=None, pattern=RECENT_CONTEXT_PATTERN)
    language: str | None = None
    render_language: str | None = None
    detailed: bool | None = None
    summary_in_background: bool = True
    boundary_id: str | None = Field(default=None, max_length=128)
    # Theater archive request id; /cache accepts it only on a theater episode write.
    idempotency_key: str | None = None
    # Required for owner-dm-memo keys; checked against live global owner scope.
    owner_dm_account_id: str | None = None
    # Theater archive attempt number; lets a retraction fence late writes of
    # attempts issued before the player declined the archive.
    theater_archive_attempt: int | None = Field(default=None, ge=0)
    # Opaque marker returned by the latest story forget. Once a story is
    # forgotten, only writes carrying its current marker (issued after the
    # forget completed) are stored; late writes issued before it are dropped.
    theater_forget_marker: str | None = Field(default=None, max_length=128)
    # Stable id of the character the theater authorized for this archive.
    # A rename can free the old name for a successor while the request is in
    # flight; when sent, the receiver verifies that the name still owns this id.
    theater_character_id: str | None = Field(default=None, max_length=128)
    # Subject keys of the visit pair a keyed diary write belongs to. The
    # shared-experience card written beside the diary is tagged with them, so
    # forgetting that person takes the card along. Ignored on any other write.
    experience_forget_keys: list[str] | None = Field(default=None, max_length=8)


class PromptLocalePreferenceRequest(BaseModel):
    language: str


class RecordSurfacedRequest(BaseModel):
    commitment_ids: list[str] = Field(default_factory=list)
    clarification_ids: list[str] = Field(default_factory=list)
    clarification_count_ask: bool = True
    reflection_ids: list[str] = Field(default_factory=list)
    # The delivered line. Only the reflections it brings up wait for the
    # user's feedback; omitted, every offered reflection counts as said.
    spoken_text: str | None = None

    @field_validator("commitment_ids", "clarification_ids", "reflection_ids", mode="before")
    @classmethod
    def _none_to_empty_list(cls, value: object) -> object:
        return [] if value is None else value


async def _refuse_browsers(request: Request) -> None:
    """Reject browser-originated requests before handling internal memory routes."""
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=403, detail={"ok": False, "reason": "untrusted_origin"})


async def _require_json_content_type(request: Request) -> None:
    """Reject non-JSON Content-Type payloads such as text/plain CORS simple requests."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise HTTPException(status_code=415, detail={"ok": False, "reason": "unsupported_media_type"})


class RepetitionInsightsRequest(BaseModel):
    language: Literal["en", "es", "pt", "ru", "ja", "ko", "zh-CN", "zh-TW"]
    assistant_message_limit: int = Field(default=100, ge=3, le=100)


@app.post("/internal/memory/{lanlan_name}/repetition_insights")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only local repetition analysis; no character-file writes",
)
async def repetition_insights(lanlan_name: str, req: RepetitionInsightsRequest):
    """Analyze persisted assistant text without models, writes, or egress."""
    name_validation = validate_character_name(
        lanlan_name,
        allow_dots=True,
        max_units=PROFILE_NAME_MAX_UNITS,
    )
    if name_validation.code not in {None, "reserved_route_name"}:
        raise HTTPException(status_code=400, detail="Invalid lanlan_name")
    # Validated on the STRIPPED form, read with the name as given. Every
    # check above -- path separator, "..", trailing dot, reserved name,
    # character class -- runs on the stripped value, and surrounding
    # whitespace cannot reintroduce any of them, so reading the raw name
    # loosens nothing.
    #
    # Re-stripping DOES lose the identity. The public route resolves the
    # request to a characters.json key before calling here, and a key
    # carrying padding was stripped straight back on arrival -- so the
    # analysis read memory/<trimmed>/, which is an unrelated orphan when a
    # delete left one behind. The two ends have to mean the same
    # character.
    if runtime.time_manager is None:
        raise HTTPException(
            status_code=503,
            detail="memory_server not fully initialized",
        )

    # Read-only is not the same as harmless while a cloud apply is running.
    #
    # The overwrite/import releases this character's SQLite handles and then
    # replaces memory/<name>/ wholesale. A read arriving in that window --
    # from a second browser tab or the Electron subtitle window -- opens the
    # database again and CACHES the engine, and on Windows a pooled handle is
    # enough to make the replacement fail. Nothing on this path takes the
    # writability assertion, because nothing on it writes.
    #
    # 503 rather than a stale answer: the fence is short, and the panel
    # already renders "unavailable" for this status.
    from utils.cloudsave_runtime.fence import is_write_fence_active
    from utils.config_manager import get_config_manager

    try:
        fenced = is_write_fence_active(get_config_manager())
    except Exception:
        # A fence we cannot read is not a reason to fail an analysis; the
        # window is narrow and the pre-existing behaviour is to proceed.
        fenced = False
    if fenced:
        raise HTTPException(
            status_code=503,
            detail="memory is being restored; try again shortly",
        )

    try:
        language = normalize_language(req.language)
        history = await runtime.time_manager.aretrieve_latest_assistant_texts(
            lanlan_name,
            req.assistant_message_limit,
        )
        source_messages = [
            SourceMessage(language, content, source_line)
            for source_line, content in enumerate(history.messages, start=1)
        ]
        report = await asyncio.to_thread(
            build_user_review_report,
            source_messages,
        )
    except CandidateMinerError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning(
            "[RepetitionInsights] analysis unavailable for %s: %s",
            lanlan_name,
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="local memory analysis unavailable",
        ) from exc

    parameters = dict(report["parameters"])
    parameters["assistant_message_limit"] = req.assistant_message_limit
    summary = dict(report["summary"])
    summary["source_available"] = history.source_available
    # ``response_ids`` is positionally aligned with ``history.messages``, and
    # the source lines the miner reports are 1-based positions into that same
    # list, so they pick out exactly the replies it analyzed.
    #
    # Taking the last N instead assumed the survivors were a contiguous
    # suffix. They are not: the budget drops the oldest message that is over
    # its fair share, which can be an interior one, so the ids were offset --
    # a reply that was mined went unattributed while one that was dropped got
    # credited. The count-based form stays as the fallback for a report that
    # predates the field.
    aligned_ids = list(getattr(history, "response_ids", []))
    analyzed_count = int(
        summary.get("analyzed_message_count", summary["assistant_message_count"])
    )
    source_lines = summary.get("analyzed_source_lines")
    if isinstance(source_lines, list) and source_lines:
        window_ids = [
            aligned_ids[position - 1]
            for position in source_lines
            if isinstance(position, int) and 1 <= position <= len(aligned_ids)
        ]
        # Partial alignment is not alignment. Anything short of one id per
        # analyzed reply falls back to the day-scoped aggregate below, the
        # same way a missing id already does.
        if len(window_ids) != len(source_lines):
            window_ids = []
    else:
        window_ids = aligned_ids[-analyzed_count:] if analyzed_count > 0 else []
    # Message scope is only honest when EVERY analyzed reply is linkable. A
    # partial set (legacy rows without the key mixed with newer ones, or ids
    # belonging to messages the budget dropped) would let the panel label an
    # out-of-window aggregate as "handling for the latest N replies". Anything
    # short of full coverage falls back to the day-scoped aggregate.
    scoped_ids = (
        [str(response_id) for response_id in window_ids]
        if window_ids and all(window_ids)
        else []
    )
    logger.info(
        "[RepetitionInsights] character=%s language=%s limit=%s messages=%s "
        "analyzed=%s candidates=%s skipped=%s linked_ids=%s",
        lanlan_name,
        language,
        req.assistant_message_limit,
        summary["assistant_message_count"],
        summary.get("analyzed_message_count", summary["assistant_message_count"]),
        summary["candidate_count"],
        history.skipped_row_count,
        len(scoped_ids),
    )
    payload: dict[str, object] = {
        "success": True,
        "schema_version": report["schema_version"],
        "artifact_type": report["artifact_type"],
        "character_name": lanlan_name,
        "language": language,
        "parameters": parameters,
        "summary": summary,
        "candidates": report["candidates"],
    }
    if scoped_ids:
        # Internal-only join keys. The public router removes these before the
        # browser response, so runtime IDs never become UI/export data.
        #
        # Emitted ONLY when every analyzed reply carries one. Sending an empty
        # list still selects the message-scoped branch in
        # ``main_routers.memory_router``, which then reports "no linked records"
        # forever instead of falling back to the day-scoped aggregate that does
        # work. Assistant rows only carry the key when the writer preserved
        # ``additional_kwargs`` end to end; the streamed cross_server path that
        # feeds ``time_indexed_original`` today does not, so the fallback is the
        # normal case rather than an edge case.
        payload["_anti_repeat_response_ids"] = scoped_ids
    return payload


# Register external import routes in their original position (before
# ``/internal/memory/{lanlan_name}/persona`` so ``import_progress/persona``
# matches ``get_import_progress`` rather than ``get_private_persona_snapshot``).
from .external_import_routes import (  # noqa: F401, E402
    ExternalMemoryImportRequest,
    _IMPORT_PROGRESS,
    get_import_progress,
    import_external_markdown,
    _import_external_markdown,
)


def _activate_request_language(language: str | None) -> str:
    """Resolve the locale for this request without changing the process default.

    Falls back to the process-wide language when the request does not carry a
    usable one. That fallback is fine for the in-flight request, but it must not
    be persisted — see the ``language=request.language`` argument at each
    ``_spawn_outbox_post_turn_signals`` call site.
    """
    if is_supported_language_code(language):
        return normalize_language_code(language, format='full')
    return get_global_language_full()


async def _resolve_foreground_memory_language(
    character_name: str,
    language: str | None,
    *,
    render_language: str | None = None,
) -> str:
    """Resolve foreground prompt locale without persisting a render fallback.

    Priority is explicit request > durable character preference > render-only
    fallback > process locale. Only callers decide whether ``language`` is
    durable evidence; this resolver never writes either input.

    Fail-soft on a durable-state read error. ``_load_locale_state_unlocked``
    raises ``PromptLocalePersistenceError`` on a transient ``OSError`` on
    purpose — a *writer* must never cache that as empty state or it would
    discard the real durable causal order. But this is a read for rendering
    only: a temporarily unreadable sidecar must not turn into a 500 that drops
    the caller's whole turn. Degrade to the request/process locale instead.
    """
    if is_supported_language_code(language):
        return _activate_request_language(language)
    try:
        durable_language = await asyncio.to_thread(
            locale_state.get_character_prompt_locale,
            character_name,
        )
    except locale_state.PromptLocalePersistenceError:
        logger.warning(
            "[PromptLocale] %s: durable locale unreadable, rendering with the "
            "request fallback for this request",
            character_name,
        )
        return _activate_request_language(render_language)
    if is_supported_language_code(durable_language):
        return _activate_request_language(durable_language)
    return _activate_request_language(render_language)


#: Upper bound on how many subjects one request may cost in durable-locale
#: lookups. Matches the scoped endpoints' documented ``1..8`` subject contract,
#: but is enforced independently so the resolver stays bounded even when it
#: runs ahead of an endpoint's own validation.
_SCOPED_LOCALE_LOOKUP_LIMIT = 8


def _locale_lookup_subjects(subjects) -> list:
    """Map the caller's subjects onto the canonical primaries to look up.

    Accepts either wire models or domain subjects — this resolver runs on the
    outer wrapper, i.e. before ``to_domain``. Coercion is local and does not
    change the resolver's signature. A malformed descriptor is passed through
    untouched: locale lookup must never be the thing that rejects a request.
    """
    from memory.scopes import MemoryScopeError, coerce_subject
    from memory.subject_identity import canonical_subject
    from memory import trust_store

    if not subjects:
        return []
    snap = trust_store.trust_snapshot()
    resolved: list = []
    seen: set[tuple[str, str]] = set()
    for raw in subjects:
        try:
            domain = coerce_subject(
                raw.model_dump() if hasattr(raw, "model_dump") else raw
            )
        except (MemoryScopeError, ValueError, TypeError):
            resolved.append(raw)
            continue
        if domain is None:
            resolved.append(raw)
            continue
        primary = canonical_subject(domain, snap)
        marker = (primary.key, primary.scope)
        if marker not in seen:
            seen.add(marker)
            resolved.append(primary)
    return resolved


async def _resolve_scoped_memory_language(
    character_name: str,
    subjects,
    language: str | None,
) -> str:
    """Resolve scoped prompt locale: explicit request > subject > character.

    ``subjects`` arrives in the caller's own priority order (see
    ``_get_scoped_context``), so the first one carrying a durable locale wins.
    Without this chain a group request falls straight through to the calling
    process's locale, and the per-subject durable state is never read — which
    is the whole point of storing it.
    """
    if is_supported_language_code(language):
        return _activate_request_language(language)
    # Bounded on purpose: this resolver runs before the endpoint's own
    # ``1..8 subjects`` rejection, so an oversized list would otherwise
    # schedule one thread-pool lookup per supplied item on its way to a 422.
    # Bounding here (rather than requiring every caller to validate first)
    # keeps the work bound a property of the resolver itself.
    # L-1/L-2: resolve through the SAME canonical mapping the write side uses,
    # and feed only one subject per participant. Without the canonical step a
    # routed account reserves under S_canonical and reads under S_A, misses
    # forever and silently falls back to the character locale. Feeding the
    # expansion instead of the primaries would multiply this bounded
    # thread-pool budget by the number of accounts per person.
    # Slice BEFORE canonicalizing, not after: this resolver runs ahead of the
    # endpoint's own 1..8 rejection, and the comment above declares the bound to
    # be a property of the resolver itself. Canonicalizing the full list first
    # would do unbounded per-item work on input that is on its way to a 422.
    # For a valid request (<= 8 subjects) the two orders are identical, since
    # folding can only ever shrink the list.
    for subject in _locale_lookup_subjects(
        list(subjects or [])[:_SCOPED_LOCALE_LOOKUP_LIMIT]
    ):
        descriptor = (
            subject.model_dump()
            if hasattr(subject, "model_dump")
            else subject
        )
        try:
            durable = await locale_state.aget_subject_prompt_locale(
                character_name,
                descriptor,
            )
        except locale_state.PromptLocalePersistenceError:
            # Same fail-soft contract as the character-level resolver: a
            # transient sidecar read error must not bubble out of a rendering
            # lookup and break the caller's fail-soft response contract.
            logger.warning(
                "[PromptLocale] %s: scoped locale unreadable, falling through "
                "to the character locale for this request",
                character_name,
            )
            break
        except ValueError:
            # A malformed descriptor fails closed downstream (coerce_subject);
            # locale lookup must not be the thing that rejects the request.
            continue
        if is_supported_language_code(durable):
            return _activate_request_language(durable)
    return await _resolve_foreground_memory_language(character_name, None)


# /new_dialog QPS observation: per-character cumulative calls; _periodic_new_dialog_qps_log_loop
# logs one INFO line every NEW_DIALOG_QPS_FLUSH_INTERVAL seconds, then resets. After A, observe
# whether proactive_chat truly drives memory_server load; if not, no need for
# main_server-side caching (C+ option).
_new_dialog_qps_counter: dict[str, int] = {}


_new_dialog_locale_generations: dict[str, int] = {}


class _HeldLocale(NamedTuple):
    identity: tuple[object | None, int | None]
    language: str
    generation: int


# During publication even appending an outbox row could recreate a retired
# directory. Keep just the latest selection until this identity reopens.
_held_new_dialog_locales: dict[str, _HeldLocale] = {}


class _PublishedIdentity:
    """Unique publication token, retaining at most the last retired renewal ID."""

    def __init__(self, retired_boundary: str | None):
        self.retired_boundary = retired_boundary


_published_locale_identities: dict[str, _PublishedIdentity] = {}


class _PendingHotSummary(NamedTuple):
    boundary_id: str
    language: str
    detailed: bool
    identity: tuple[object | None, int | None]
    lost: bool = False


# One active renewal per character. Recent history owns the accepted text.
_pending_hot_summaries: dict[str, _PendingHotSummary] = {}


def _locale_identity(name: str) -> tuple[object | None, int | None]:
    return _published_locale_identities.get(name), review._capture_character_admission_generation(name)


def published_character_identity(name: str) -> tuple[object | None, int | None]:
    """Snapshot the publication token and this process's recent-file generation."""
    return _locale_identity(validate_character_name_param(name))


def _replace_locale_identity(name: str) -> None:
    # Explicit publication can reuse a name even if the recent-file generation
    # in this process never changed (the rename happened in Main).
    previous = _published_locale_identities.get(name)
    retired = previous.retired_boundary if previous is not None else None
    pending = _pending_hot_summaries.pop(name, None)
    _published_locale_identities[name] = _PublishedIdentity(pending.boundary_id if pending else retired)
    _held_new_dialog_locales.pop(name, None)
    # Nor where the old character's extraction stood, which would be saved for the new one.
    signal_extraction._signal_check_state.pop(name, None)
    extraction_backlog.forget(name)
    # A new identity cannot inherit the old character's unpersisted turns,
    # even if its name and recent-file generation are unchanged.
    repairs = outbox_infra._volatile_cache_repairs
    for key in tuple(repairs):
        if key[0] == name:
            work = repairs.pop(key)
            if work.task is not None:
                work.task.cancel()


NEW_DIALOG_QPS_FLUSH_INTERVAL = 60


def _promote_new_dialog_locale_generation(
    character_name: str,
    generation: int,
) -> None:
    _new_dialog_locale_generations[character_name] = max(
        _new_dialog_locale_generations.get(character_name, 0),
        generation,
    )
    held = _held_new_dialog_locales.get(character_name)
    if held and held.generation <= generation:
        _held_new_dialog_locales.pop(character_name, None)


def _format_legacy_settings_as_text(
    settings: dict,
    character_name: str,
    language: str | None = None,
) -> str:
    """Convert legacy settings JSON into natural-language form, replacing the raw json.dumps output."""
    lang = _normalize_memory_prompt_lang(language or get_global_language_full())
    header = _loc(LEGACY_SETTINGS_HEADER, lang).format(name=character_name)
    empty = _loc(LEGACY_SETTINGS_EMPTY, lang)
    if not settings:
        return header + empty

    sections = []
    for name, data in settings.items():
        if not isinstance(data, dict) or not data:
            continue
        lines = []
        for key, value in data.items():
            if value is None or value == '' or value == []:
                continue
            if isinstance(value, list):
                value_str = '、'.join(str(v) for v in value)
            elif isinstance(value, dict):
                parts = [f"{k}: {v}" for k, v in value.items() if v is not None and v != '']
                value_str = '、'.join(parts) if parts else str(value)
            else:
                value_str = str(value)
            lines.append(f"- {key}：{value_str}")
        if lines:
            section_header = _loc(
                LEGACY_SETTINGS_SECTION_HEADER,
                lang,
            ).format(subject=name)
            sections.append(section_header + "\n" + "\n".join(lines))

    if not sections:
        return header + empty
    return header + "\n" + "\n".join(sections)


async def _sleep(delay: float) -> None:
    await asyncio.sleep(delay)


async def _flush_new_dialog_qps_once() -> None:
    snapshot = dict(_new_dialog_qps_counter)
    _new_dialog_qps_counter.clear()
    total = sum(snapshot.values())
    logger.debug(
        f"[QPS] /new_dialog last {NEW_DIALOG_QPS_FLUSH_INTERVAL}s: "
        f"total={total} per_char={snapshot}"
    )


async def _periodic_new_dialog_qps_log_loop():
    """Every NEW_DIALOG_QPS_FLUSH_INTERVAL seconds, log the /new_dialog call count and reset it.

    Logs a total=0 heartbeat even with no traffic — otherwise silence can't be
    distinguished between "genuinely zero traffic" and "the loop died".
    """
    await default_loop_scheduler.run_loop("new_dialog_qps_log")


default_loop_scheduler.register(
    PollingLoopSpec(
        name="new_dialog_qps_log",
        tick=lambda: _flush_new_dialog_qps_once(),
        initial_delay=None,
        interval=lambda: NEW_DIALOG_QPS_FLUSH_INTERVAL,
        sleep_first=True,
        sleep_fn=_sleep,
        log_tag="QPS",
        loop_factory=lambda: _periodic_new_dialog_qps_log_loop(),
    ),
    replace=True,
)


@app.post("/reflect/{lanlan_name}", dependencies=[Depends(_refuse_browsers)])
@character_write_policy(CharacterWriteMode.PATH)
async def api_reflect(lanlan_name: str):
    """Synthesize reflections + automatic state migration, returning the result.

    Centralized in the memory_server process, avoiding the absorbed-flag race
    caused by main_server instantiating locally.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    reflection_result = None
    # Make auto_promote_stale fire-and-forget: with thinking enabled, one promote_merge call
    # can take 30–90s; serial confirmed reflections exceed the client's 15s
    # timeout. Periodic auto_promote runs every 180s as fallback, so this endpoint
    # can safely avoid waiting. Caller (system_router) only logs auto_transitions;
    # lost counts have no functional impact.
    # This 30–90s task outlives the request; rename/delete must drain it, or it will keep
    # writing reflection/persona state under the old identity after disposal.
    post_turn._track_character_post_turn_task(
        lanlan_name,
        runtime._spawn_background_task(_safe_auto_promote(lanlan_name)),
    )
    try:
        reflection_result = await locale_state.run_with_character_prompt_locale(
            lanlan_name,
            runtime.reflection_engine.reflect,
            lanlan_name,
        )
    except Exception as e:
        logger.debug(f"[ReflectAPI] {lanlan_name}: reflect 失败: {e}")
    return {
        "reflection": reflection_result,
        "auto_transitions": 0,  # Fire-and-forget: this call does not return actual counts.
    }


async def _safe_auto_promote(character_name: str) -> None:
    """Fire-and-forget wrapper swallowing exceptions from reflection_engine.aauto_promote_*.

    Picks one of two based on the powerful-memory switch: on → score-driven +
    merge LLM; off → time-driven.
    """
    try:
        if await gates._ais_powerful_memory_enabled():
            operation = runtime.reflection_engine.aauto_promote_stale
        else:
            operation = runtime.reflection_engine.aauto_promote_time_driven
        await locale_state.run_with_character_prompt_locale(
            character_name,
            operation,
            character_name,
        )
    except Exception as e:
        logger.debug(f"[ReflectAPI] {character_name}: 后台 auto_promote 失败: {e}")


async def _due_commitment_topic(character_name: str) -> dict | None:
    """The open promise proactive chat may lead with, ``{id, text, due}``; None if none.

    At most one: due soon and not offered lately (see
    PinnedFactStore.get_due_commitment). Like the pinned section itself it
    is private-chat content, and proactive chat speaks in the private chat.
    """
    store = runtime.pinned_fact_store
    if store is None:
        return None
    try:
        entry = await store.aget_due_commitment(character_name)
    except Exception as e:
        logger.debug(f"[ReflectAPI] {character_name}: 承诺读取失败: {type(e).__name__}")
        return None
    if entry is None:
        return None
    return {"id": entry["id"], "text": entry["text"], "due": pinned_due_date(entry)}


async def _record_surfaced_commitments(character_name: str, pinned_ids: list[str]) -> bool:
    """Start the offer cooldown of the promises proactive chat was given; True once written."""
    store = runtime.pinned_fact_store
    if store is None or not pinned_ids:
        return False
    try:
        written = await store.amark_surfaced(character_name, pinned_ids)
    except Exception as e:
        logger.debug(f"[ReflectAPI] {character_name}: 承诺 surfaced 记录失败: {type(e).__name__}")
        return False
    return bool(written)


async def _due_clarification_topic(character_name: str) -> dict | None:
    """At most one private-chat ``needs_confirm`` conflict for proactive chat; None if none."""
    pm = runtime.persona_manager
    if pm is None:
        return None
    getter = getattr(pm, "aget_due_clarification", None)
    if getter is None:
        return None
    try:
        return await getter(character_name)
    except Exception as e:
        logger.debug(f"[ReflectAPI] {character_name}: 冲突澄清读取失败: {type(e).__name__}")
        return None


async def _record_surfaced_clarifications(
    character_name: str,
    clarification_ids: list[str],
    *,
    count_ask: bool = True,
) -> bool:
    """Record offered or delivered conflict clarifications and update cooldown."""
    pm = runtime.persona_manager
    if pm is None or not clarification_ids:
        return False
    requested = {
        str(cid).strip() for cid in clarification_ids
        if isinstance(cid, str) and cid.strip()
    }
    if not requested:
        return False
    marker = getattr(pm, "amark_clarification_surfaced", None)
    if marker is None:
        return False
    try:
        written = await marker(character_name, clarification_ids, count_ask=count_ask)
    except Exception as e:
        logger.debug(f"[ReflectAPI] {character_name}: 冲突澄清 surfaced 记录失败: {type(e).__name__}")
        return False
    if isinstance(written, (list, tuple, set, frozenset)):
        confirmed = {
            str(cid).strip() for cid in written
            if isinstance(cid, str) and cid.strip()
        }
        return requested.issubset(confirmed)
    return bool(written)


@app.get("/followup_topics/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only follow-up topic candidates; no character-file writes",
)
async def api_followup_topics(lanlan_name: str):
    """Get follow-up topic candidates (does not mark them surfaced; the caller must call /record_surfaced afterwards).

    ``commitment`` is the open promise due soonest, offered ahead of the
    reflection topics; ``clarification`` is at most one uncertain private-chat
    persona conflict that may be clarified casually. Both ids come back through
    /record_surfaced like reflection ids.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    try:
        topics = await runtime.reflection_engine.aget_followup_topics(lanlan_name)
    except Exception as e:
        logger.debug(f"[ReflectAPI] {lanlan_name}: get_followup_topics 失败: {e}")
        topics = []
    return {
        "topics": topics,
        "commitment": await _due_commitment_topic(lanlan_name),
        "clarification": await _due_clarification_topic(lanlan_name),
    }


@app.get("/user_profile/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only derived shared user-profile slices; no character-file writes",
)
async def api_user_profile(
    lanlan_name: str,
    lang: str | None = None,
    include_dialog: bool = True,
):
    """Return read-only, token-budgeted shared user-profile slices for this character.

    Respects per-character ``share_user_profile`` opt-out and is never gated by
    screen/OS privacy mode (built solely from private-chat dialogue memory).
    Shares a single validated profile load across all requested slices.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    store = getattr(runtime, "user_profile_store", None)
    if store is None:
        return {
            "enabled": False,
            "dialog": "",
            "proactive_p1": "",
            "proactive_p2": "",
        }
    resolved_lang = _normalize_memory_prompt_lang(_activate_request_language(lang))
    try:
        slices = await store.arender_all_slices(
            resolved_lang,
            character_name=lanlan_name,
            include_dialog=include_dialog,
        )
    except Exception as e:
        logger.debug(f"[UserProfileAPI] {lanlan_name}: 画像切片读取失败: {type(e).__name__}")
        return {
            "enabled": False,
            "dialog": "",
            "proactive_p1": "",
            "proactive_p2": "",
        }
    return {
        "enabled": bool(slices.get("enabled")),
        "dialog": str(slices.get("dialog") or ""),
        "proactive_p1": str(slices.get("proactive_p1") or ""),
        "proactive_p2": str(slices.get("proactive_p2") or ""),
    }


@app.post(
    "/record_surfaced/{lanlan_name}",
    dependencies=[Depends(_refuse_browsers), Depends(_require_json_content_type)],
)
@character_write_policy(CharacterWriteMode.PATH)
async def api_record_surfaced(request: Request, lanlan_name: str):
    """Record the reflections this proactive chat was offered, refreshing the cooldown.

    ``spoken_text`` is the delivered line: only the reflections it brings up
    wait for the user's feedback.

    ``commitment_ids`` (the promise from /followup_topics, when it was
    offered) start that promise's own offer cooldown in the pinned section;
    ``clarification_ids`` record offered conflict clarifications and start the
    character-wide clarification cooldown. ``commitments_recorded`` and
    ``clarifications_recorded`` tell the caller whether each write landed so a
    failed one is retried with the delivery record.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    try:
        raw_body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail={"ok": False, "reason": "invalid_json"}) from exc
    if not isinstance(raw_body, dict):
        raise HTTPException(status_code=422, detail={"ok": False, "reason": "invalid_payload"})
    try:
        payload = RecordSurfacedRequest.model_validate(raw_body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail={"ok": False, "reason": "invalid_payload"}) from exc
    result: dict[str, object] = {"ok": True}
    commitment_ids = payload.commitment_ids
    if commitment_ids:
        result["commitments_recorded"] = await _record_surfaced_commitments(
            lanlan_name, commitment_ids,
        )
    clarification_ids = payload.clarification_ids
    if clarification_ids:
        result["clarifications_recorded"] = await _record_surfaced_clarifications(
            lanlan_name,
            clarification_ids,
            count_ask=payload.clarification_count_ask,
        )
    reflection_ids = payload.reflection_ids
    if not reflection_ids:
        return result
    try:
        await runtime.reflection_engine.arecord_surfaced(
            lanlan_name, reflection_ids, spoken_text=payload.spoken_text,
        )
    except Exception as e:
        logger.debug(f"[ReflectAPI] {lanlan_name}: record_surfaced 失败: {e}")
    return result


async def _restore_legacy_memory(restore, character_name: str):
    from services.chat_sync.writer import WriterBusy

    try:
        return await restore(character_name)
    except WriterBusy as exc:
        raise HTTPException(
            status_code=503,
            detail={"ok": False, "reason": "writer_busy"},
            headers={"Retry-After": "1"},
        ) from exc


@app.post("/internal/memory/{lanlan_name}/legacy_dedup/restore")
@character_write_policy(CharacterWriteMode.PATH)
async def api_restore_legacy_dedup(request: Request, lanlan_name: str):
    """Bring back the facts the one-time duplicate cleanup folded away.

    They come back under new ids, so a peer that still holds the archived rows
    cannot fold them away again; the folded rows stay archived. A device that
    syncs should look at the result after its next sync.
    """
    from . import legacy_dedup
    # Loopback skips credentials, so a page in a browser could post here; only
    # the app's own services may (same rule as the knowledge routes).
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=403, detail={"ok": False, "reason": "untrusted_origin"})
    lanlan_name = validate_character_name_param(lanlan_name)
    restored = await _restore_legacy_memory(legacy_dedup.restore, lanlan_name)
    return {"ok": True, "restored": restored, "restored_as_new_ids": True}


@app.post("/internal/memory/{lanlan_name}/legacy_ingame_cleanup/restore")
@character_write_policy(CharacterWriteMode.PATH)
async def api_restore_legacy_ingame_cleanup(request: Request, lanlan_name: str):
    """Undo legacy in-game fact consolidation for one character.

    Deletes generated ``legacy:*`` historical cards, brings cold-archived facts
    back under fresh ids, revives cleanup-retired ``pending`` reflections under
    fresh ids, and opts the character out of automatic cleanup via
    ``restoredOptOut`` (delete ``legacy_ingame_cleanup.json`` to re-enable).
    """
    from . import legacy_ingame_cleanup
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=403, detail={"ok": False, "reason": "untrusted_origin"})
    lanlan_name = validate_character_name_param(lanlan_name)
    result = await _restore_legacy_memory(legacy_ingame_cleanup.restore, lanlan_name)
    return {
        "ok": True,
        "restored": result["restored"],
        "removed_cards": result["removed_cards"],
        "revived_reflections": result["revived_reflections"],
        "restored_as_new_ids": True,
    }


class OwnerDmMessageProvenance(BaseModel):
    source_id: str = Field(default="", max_length=256)
    created_at: float | None = None


class OwnerDmExtractRequest(BaseModel):
    platform: str = Field(min_length=1, max_length=64)
    sender_id: str = Field(min_length=1, max_length=128)
    messages: list[str] = Field(min_length=1, max_length=40)
    message_provenance: list[OwnerDmMessageProvenance] | None = Field(default=None, max_length=40)
    language: str | None = Field(default=None, max_length=32)


@app.post(
    "/internal/memory/{lanlan_name}/owner_dm_extract",
    dependencies=[Depends(_refuse_browsers), Depends(_require_json_content_type)],
)
@character_write_policy(CharacterWriteMode.PATH)
async def api_owner_dm_extract(req: OwnerDmExtractRequest, lanlan_name: str):
    """Run Stage-1 private fact extraction for verified-owner DM human messages (Decision 1C).

    Verifies live owner status directly against ``memory.trust_store`` (never
    trusts caller-claimed tier), fails closed on unloaded trust pool or
    non-owner senders, and writes extracted facts into the character's main
    private corpus (``subject=None``) using the same Stage-1 path as
    ``received_extraction``.
    """
    from memory import trust_store
    from memory.facts import FactExtractionFailed
    from memory.long_term_sync import FactEvidenceUnavailable
    from .extraction_handoff import ExtractionDeferred
    from .received_extraction import extract_owner_dm_messages

    lanlan_name = validate_character_name_param(lanlan_name)
    platform = req.platform.strip().lower()
    sender_id = req.sender_id.strip()
    if not platform or not sender_id:
        raise HTTPException(status_code=422, detail={"ok": False, "reason": "invalid_sender"})
    snap = trust_store.trust_snapshot()
    if not snap.loaded:
        raise HTTPException(status_code=503, detail={"ok": False, "reason": "trust_pool_unloaded"})
    account_id = f"{platform}:{sender_id}"
    profile = snap.profile(account_id)
    if not isinstance(profile, dict) or not profile.get("is_owner"):
        raise HTTPException(status_code=403, detail={"ok": False, "reason": "not_verified_owner"})

    raw_prov = req.message_provenance if isinstance(req.message_provenance, list) else None
    clean_messages: list[str] = []
    clean_prov: list[dict] = []
    for idx, m in enumerate(req.messages):
        if isinstance(m, str) and m.strip():
            clean_messages.append(m.strip())
            if raw_prov is not None:
                clean_prov.append(raw_prov[idx].model_dump() if idx < len(raw_prov) else {})
    if not clean_messages:
        raise HTTPException(status_code=422, detail={"ok": False, "reason": "empty_messages"})

    memory_language = await _resolve_foreground_memory_language(
        lanlan_name,
        req.language,
        render_language=None,
    )
    try:
        with language_context(memory_language), prompt_character(lanlan_name):
            if raw_prov is not None:
                processed = await extract_owner_dm_messages(
                    lanlan_name,
                    clean_messages,
                    message_provenance=clean_prov,
                )
            else:
                processed = await extract_owner_dm_messages(lanlan_name, clean_messages)
    except (FactExtractionFailed, FactEvidenceUnavailable, ExtractionDeferred, MaintenanceModeError) as exc:
        logger.warning(f"[OwnerDmExtract] {lanlan_name}: 提取失败，fail-closed: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail={"ok": False, "reason": "extraction_failed"}) from exc
    return {"ok": True, "processed": processed}


async def _repair_cache_index(name: str, payload: dict) -> None:
    """Retry just the SQLite transaction, including an ambiguous commit."""
    from sqlalchemy.exc import OperationalError

    from memory.timeindex import CharacterEngineAdmissionError, TimeIndexUnavailableError, is_structural_index_error

    uid = payload["uid"]
    try:
        async with runtime._get_settle_lock(name):
            if not await runtime.time_manager.ahas_conversation(uid, name):
                await runtime.time_manager.astore_conversation_strict(
                    uid, messages_from_dict(payload["messages"]), name,
                    timestamp=datetime.fromtimestamp(payload["turn_at"]),
                )
    except (OSError, OperationalError, TimeIndexUnavailableError, CharacterEngineAdmissionError, MaintenanceModeError) as exc:
        if is_structural_index_error(exc):
            raise
        # Periodic readers may probe this gap repeatedly during one outage.
        # A blocked store must not exhaust the poison-payload retry budget.
        raise outbox_infra.OutboxDeferred from exc


outbox_infra.register_outbox_handler(OP_REPAIR_CACHE_INDEX, _repair_cache_index)


# Like hot-summary recovery, the character identity is local to this process.
# Use the release-aware repair queue, never a durable outbox operation.
_REPAIR_SUMMARY = "repair_summary"


async def _repair_summary(name: str, payload: dict) -> None:
    retry = payload["retry"]
    async with runtime._get_settle_lock(name):
        if not review._generation_is_current(retry.generation):
            return  # A replacement file may itself be temporarily inaccessible.
        manager = runtime.recent_history_manager
        history, generation = await manager.aget_recent_history(
            name, include_admission=True, require_readable=True,
        )
        if generation != retry.generation or not retry.matches(history):
            return  # Replaced, already summarized or removed. Never capture a new prefix.
        if not review.is_character_periodic_write_admitted(name):
            raise outbox_infra.OutboxDeferred
        end = retry.length if retry.cutoff is None else retry.cutoff
        snapshot = CompressionSnapshot(history[:end])
        snapshot.retry_scope = retry
        if retry.cutoff is None:
            if await manager.enforce_hard_cap(name, generation, expected_prefix=snapshot) == "failed":
                raise outbox_infra.OutboxDeferred
        else:
            with language_context(payload["language"]), prompt_character(name):
                await review._on_compress_done(
                    name, snapshot, False, payload["detailed"], generation,
                )


async def _retry_cache_repair(
    key: tuple[str, str, str], work: outbox_infra._VolatileCacheRepair, release_fence: asyncio.Event | None,
) -> None:
    """Retry only for the original identity. Cancelling the worker leaves its work pending."""
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from memory.timeindex import is_structural_index_error

    name, uid, op_type = key
    signal_id = uid if op_type == OP_POST_TURN_SIGNALS else None
    repairs = outbox_infra._volatile_cache_repairs
    delay = 0.25
    handler = _repair_summary if op_type == _REPAIR_SUMMARY else outbox_infra._OUTBOX_HANDLERS[op_type]
    while repairs.get(key) is work:
        if release_fence is None:
            admitted = review.is_character_periodic_write_admitted(name)
        else:
            admitted = await review.ais_character_periodic_write_admitted(name)
            if repairs.get(key) is not work:
                return
            if release_fence.is_set():
                # A non-holding release invalidates the roster read but can
                # end without replay. Keep the worker and recheck admission.
                release_fence = outbox_infra._outbox_release_fence(name)
                continue
        if work.identity != _locale_identity(name):
            repairs.pop(key, None)
            return
        if admitted:
            token = outbox_infra._CURRENT_OUTBOX_OP_ID.set(signal_id)
            try:
                await handler(name, work.payload)
            except outbox_infra.OutboxDeferred:
                pass
            except Exception as exc:
                # A sharing violation can outlast the attempt budget. Back off
                # without abandoning the accepted prefix on transient I/O.
                corrupt_history = op_type == _REPAIR_SUMMARY and isinstance(exc, RecentHistoryCorruptError)
                if signal_id or corrupt_history or is_structural_index_error(exc):
                    work.attempts += 1
                    if work.attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                        logger.warning(
                            "[Outbox] %s/%s 内存补写失败 %d 次，停止重试: %s",
                            name, op_type, work.attempts, type(exc).__name__,
                        )
                        break
                logger.debug("[Outbox] %s/%s 内存补写待重试: %s", name, op_type, type(exc).__name__)
            else:
                break
            finally:
                outbox_infra._CURRENT_OUTBOX_OP_ID.reset(token)
        await asyncio.sleep(delay)
        delay = min(30.0, delay * 2)
    if repairs.get(key) is work:
        repairs.pop(key)


def _start_cache_repair(
    key: tuple[str, str, str], work: outbox_infra._VolatileCacheRepair, *, release_fence: asyncio.Event | None = None,
) -> None:
    if work.task is not None and not work.task.done():
        return
    operation = _retry_cache_repair(key, work, release_fence)
    try:
        work.task = post_turn._track_character_post_turn_task(
            key[0], runtime._spawn_background_task(operation),
        )
    except Exception as exc:
        operation.close()
        logger.warning("[Outbox] %s/%s 内存补写派发失败，保留待恢复任务: %s", key[0], key[2], type(exc).__name__)
        return

    def detach(done: asyncio.Task) -> None:
        if work.task is done:
            work.task = None

    work.task.add_done_callback(detach)


async def _queue_cache_repair(name: str, op_type: str, payload: dict, *, append: bool = True) -> None:
    """Once recent accepted the batch, the server owns any unfinished steps."""
    key = (name, payload["uid"], op_type)
    repairs = outbox_infra._volatile_cache_repairs
    if key in repairs:
        return
    identity = _locale_identity(name)
    if append:
        try:
            await outbox_infra._enqueue_outbox_op(name, op_type, payload)
            return
        except Exception as exc:
            logger.warning("[Outbox] %s/%s 写入失败，降级为内存任务: %s", name, op_type, type(exc).__name__)
    work = repairs.setdefault(key, outbox_infra._VolatileCacheRepair(identity, payload))
    _start_cache_repair(key, work)


async def _queue_accepted_post_turn_signals(
    character_name: str, messages: list, *, uid: str, turn_at: float, language: str | None,
    render_language: str | None, locale_admission_order: int | None,
) -> bool:
    """Return whether an accepted turn needed a signal repair, independently of its index."""
    try:
        await post_turn._spawn_outbox_post_turn_signals(
            character_name, messages, language=language,
            render_language=render_language, locale_admission_order=locale_admission_order,
        )
        return False
    except Exception as exc:
        logger.warning("[MemoryServer] %s 回合信号待补写: %s", character_name, type(exc).__name__)
        if isinstance(exc, post_turn._SignalRegistrationError):
            payload = exc.payload
            append = not exc.append_attempted
        else:
            # Registration failed before even taking the snapshot.
            try:
                payload = post_turn._post_turn_payload(
                    character_name, messages, language=language,
                    render_language=render_language, locale_admission_order=locale_admission_order,
                )
            except Exception as snapshot_error:
                # The accepted turn already supplies its UID and time. Replay
                # without taking context from a later turn or reordering locales.
                logger.warning("[MemoryServer] %s 回合信号使用原始批次补写: %s", character_name, type(snapshot_error).__name__)
                payload = {"messages": messages_to_dict(messages), "directive_context": []}
                if is_supported_language_code(language):
                    payload.update(
                        language=language, locale_order_deferred=True, locale_admission_order=locale_admission_order,
                    )
                elif is_supported_language_code(render_language):
                    payload["render_language"] = normalize_language_code(render_language, format="full")
            append = True
    if append:
        payload.update(uid=uid, turn_at=turn_at)
    await _queue_cache_repair(character_name, OP_POST_TURN_SIGNALS, payload, append=append)
    return True


async def _index_accepted_turn(name, uid, messages, turn_at, *, strict: bool) -> bool:
    """Store the turn or register its gap before releasing the settle lock."""
    try:
        if strict:
            await runtime.time_manager.astore_conversation_strict(uid, messages, name)
            return True
        if await runtime.time_manager.astore_conversation(uid, messages, name) is not False:
            return True
    except Exception as exc:
        logger.warning("[MemoryServer] %s 时间索引待补写: %s", name, type(exc).__name__)
    await _queue_cache_repair(name, OP_REPAIR_CACHE_INDEX, {
        "messages": messages_to_dict(messages), "turn_at": turn_at, "uid": uid,
    })
    return False


def _recent_write_fenced(exc: MaintenanceModeError) -> dict[str, str]:
    return {"status": "error", "error_code": "recent_write_fenced", "message": str(exc)}


def _recent_context_unavailable(exc: RecentHistoryContextUnavailableError) -> dict[str, str]:
    logger.warning("[MemoryServer] recent context unavailable before append (errno=%s)", exc.errno)
    return {
        "status": "error", "error_code": "recent_context_unavailable",
        "message": "Recent history context unavailable",
    }


def _recent_lock_unavailable(exc: RecentLockDirectoryError, *, before_append: bool = False) -> dict[str, str]:
    # Report the cause locally without forwarding a private lock path or OS account.
    logger.warning(
        "[MemoryServer] recent lock unavailable (before_append=%s, errno=%s, cause=%s)",
        before_append, exc.errno, type(exc.__cause__ or exc).__name__,
    )
    result = {"status": "error", "message": "Recent history lock unavailable"}
    if before_append:
        result["error_code"] = "recent_lock_unavailable"
    return result


def _theater_identity_refusal(status_code: int, error_code: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "error",
            "ok": False,
            "error_code": error_code,
            "detail": error_code,
            "message": error_code,
        },
    )


async def _theater_character_identity_failure(
    lanlan_name: str,
    character_id: str | None,
) -> JSONResponse | None:
    """Refuse a by-name theater memory request whose authorized character no longer owns the name.

    ``/cache``, ``/theater/forget`` and ``/theater/retract`` are addressed by character
    name. Casting lets the theater authorize a non-current character, and a rename can
    publish its old name to a successor while the request is in flight. The route's
    foreground admission lease keeps a rename from moving storage until this request
    finishes (a rename drain waits for admitted requests), so re-reading the
    authoritative roster here under the settle lock closes both directions: a request
    admitted before the hold writes before the move, and one arriving after publication
    finds either no card or a different id under the name. Callers that omit the field
    keep the previous by-name behavior.
    """

    if character_id is None:
        return None
    requested = str(character_id).strip()
    if not requested:
        return _theater_identity_refusal(422, "theater_character_identity_invalid")
    wanted = normalize_character_id(requested)
    if not wanted:
        return _theater_identity_refusal(422, "theater_character_identity_invalid")
    try:
        characters = await runtime._config_manager.aload_characters(require_authoritative=True)
    except Exception:
        logger.warning(
            "[MemoryServer] theater identity check could not read authoritative characters",
            exc_info=True,
        )
        return _theater_identity_refusal(503, "theater_character_identity_unavailable")
    catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
    profile = catgirls.get(lanlan_name) if isinstance(catgirls, dict) else None
    current = (
        normalize_character_id(get_reserved(profile, "character_id", default=""))
        if isinstance(profile, dict)
        else ""
    )
    if current != wanted:
        logger.warning(
            "[MemoryServer] theater request refused: %s is no longer the authorized character",
            lanlan_name,
        )
        return _theater_identity_refusal(409, "theater_character_identity_mismatch")
    return None


@app.post("/cache/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def cache_conversation(request: HistoryRequest, lanlan_name: str):
    """The "lightweight persistence" endpoint at every turn end: writes recent.json +
    stores into time_indexed.db + registers the per-turn signals outbox op
    (counter bump + local repetition sniffing + check_feedback). Does **not** run
    the Stage-1 fact_extract LLM — RFC §3.4.3 explicitly says "per-turn
    extract_facts is too expensive; move to background scheduling"; batch
    extraction is done by ``_periodic_signal_extraction_loop``, which pulls a
    window from ``time_indexed.db`` and runs Stage-1+Stage-2 at 10 accumulated
    turns or 5 min idle; nor does it run the review LLM rewriting history (that
    category is still run by /settle at session renew).

    History — commit cba377c5 ("Fix/memory hotswap timing", 2026-03-29)
    introduced /settle and gated "the LLM follow-up work left over from cache"
    entirely behind ``if input_history``, but cross_server's standard rhythm is
    "turn end /cache → renew session /settle(msgs=0)", so settle always received
    msgs=0 and both ``store_conversation`` and the outbox extract were silently
    skipped: ``time_indexed.db`` was never created (time perception broken) +
    ``outbox.ndjson`` / ``events.ndjson`` / ``facts.json`` never created
    (long-term memory + the evidence-RFC chain idling completely), **and the
    batch loop, which depends on the db for history, was paralyzed with it**.

    The fix moves store + post-turn signals back into the cache endpoint; at the
    same time the Stage-1 per-turn fact_extract that PR-1 had temporarily kept
    for "short-term behavior parity" (the ``legacy flow``) is migrated out too —
    the RFC always planned for only ``_periodic_signal_extraction_loop`` to run
    fact extraction. ``astore_conversation`` is a SQLite INSERT (~ms scale), and
    ``_spawn_outbox_post_turn_signals`` now only runs counter bump + local
    repetition sniffing + check_feedback (LLM only when surfaced has pending
    entries) — an ndjson append + spawned background task (non-blocking).
    ``cache`` keeps its "no LLM latency in the foreground" lightweight semantics,
    **and is lighter than the PR-1 implementation** — the per-turn fact_extract
    LLM waste is fully gone.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    denial = _owner_dm_memo_denial(
        str(request.idempotency_key or "").strip(), request.owner_dm_account_id,
    )
    if denial is not None:
        return denial
    locale_admission_order = (
        locale_state.allocate_character_prompt_locale_order(lanlan_name)
        if is_supported_language_code(request.language)
        else None
    )
    # Same resolution as the sibling /process /renew /settle endpoints. Today
    # /cache runs update_history(compress=False), so nothing inside this
    # context reaches a prompt and the asymmetry is invisible — but any future
    # prompt work moved in here would silently render in the caller's process
    # locale instead of the character's durable one.
    memory_language = await _resolve_foreground_memory_language(
        lanlan_name,
        request.language,
        render_language=request.render_language,
    )
    with language_context(memory_language), prompt_character(lanlan_name):
        gates._touch_activity()
        try:
            input_history = convert_to_messages(json.loads(request.input_history))
            theater_episode_batch = (
                len(input_history) == 1
                and is_theater_episode_summary(input_history[0])
            )
            requested_character_id = (
                str(request.theater_character_id).strip()
                if request.theater_character_id is not None
                else None
            )
            if requested_character_id is not None and not theater_episode_batch:
                return JSONResponse(
                    {
                        "status": "error",
                        "message": "theater_character_id_requires_theater_episode",
                    },
                    status_code=422,
                )
            if not input_history:
                if _KEYED_CACHE_KEY_RE.fullmatch(str(request.idempotency_key or "").strip()) is not None:
                    # Keyed writes cannot use the empty-batch-is-cached shortcut: callers would treat diary writing as complete.
                    return JSONResponse(
                        {"status": "error", "message": "keyed cache writes need a non-empty batch"},
                        status_code=422,
                    )
                return {"status": "cached", "count": 0}
            idempotency_key = str(request.idempotency_key or "").strip()
            if len(idempotency_key) > 160:
                return {"status": "error", "message": "idempotency_key_too_long"}
            if (
                not theater_episode_batch
                and _KEYED_CACHE_KEY_RE.fullmatch(idempotency_key) is not None
            ):
                # Visit "save as diary" (OD-16 v4): character-level idempotency; success requires confirmed persistence in both stores,
                # with no post-turn processing registration.
                return await _cache_keyed(
                    lanlan_name, request.input_history, input_history, idempotency_key,
                    language=memory_language,
                    experience_forget_keys=request.experience_forget_keys,
                    owner_dm_account_id=request.owner_dm_account_id,
                )
            # Writes without a visit-diary key strip all caller-provided idempotency_key metadata,
            # otherwise an ordinary message could impersonate an already-written diary.
            from utils.recent_file import strip_idempotency_metadata

            strip_idempotency_metadata(input_history)
            if idempotency_key and not theater_episode_batch:
                # Only a theater episode write is idempotent: it upserts one
                # capsule per Session and the key fences retracted attempts.
                # Ordinary batches have no dedupe, so refuse rather than
                # silently appending a retry twice.
                return {"status": "error", "message": "idempotency_key_requires_theater_episode"}
            if _has_human_messages(input_history):
                await gates._aclear_review_clean(lanlan_name)
            logger.info(f"[MemoryServer] cache: {lanlan_name} +{len(input_history)} 条消息")
            uid = str(uuid4())
            retracted_request = False
            theater_index_events = {}
            pending_steps = []
            async with runtime._get_settle_lock(lanlan_name):
                if requested_character_id is not None:
                    identity_failure = await _theater_character_identity_failure(
                        lanlan_name, request.theater_character_id,
                    )
                    if identity_failure is not None:
                        return identity_failure
                if theater_episode_batch:
                    # Theater cold archives hold full scenario text; recent updates only a summary capsule
                    # per Session, so resuming after pause does not append the entire original again.
                    previous_theater_history = await runtime.recent_history_manager.aget_recent_history(
                        lanlan_name
                    )
                    try:
                        stored_episode = await runtime.recent_history_manager.upsert_theater_episode(
                            input_history[0],
                            lanlan_name,
                            archive_request_id=idempotency_key,
                            archive_attempt=request.theater_archive_attempt,
                            forget_marker=request.theater_forget_marker,
                        )
                    except TheaterEpisodeRetracted:
                        # The player declined this archive (or forgot the story)
                        # while the request was still in flight; the tombstone was
                        # checked under the same settle lock the retraction holds.
                        retracted_request = True
                    else:
                        input_history = [stored_episode]
                        updated_theater_history = await runtime.recent_history_manager.aget_recent_history(
                            lanlan_name
                        )
                        theater_index_events = _theater_index_events(
                            lanlan_name,
                            updated_theater_history,
                        )
                else:
                    try:
                        # Request the same persistence notification as a background
                        # settlement. The lightweight cache never starts a summary.
                        await runtime.recent_history_manager.update_history(
                            input_history, lanlan_name, compress=False, defer_summary=True,
                            recent_context=request.recent_context,
                        )
                    except RecentHistoryContextUnavailableError as exc:
                        return _recent_context_unavailable(exc)
                    except RecentLockDirectoryError as exc:
                        # The append lock precedes both the pending ledger and
                        # the disk write. Later index/signal errors cannot replay.
                        return _recent_lock_unavailable(exc, before_append=True)
                    except MaintenanceModeError as exc:
                        # With compression disabled the fence runs before admission.
                        # The same error from indexing or signals is too late to replay.
                        return _recent_write_fenced(exc)
                    except RecentHistoryPendingError:
                        # Already admitted. Keep indexing and registering signals
                        # for this UID while recent.json awaits its next write.
                        pending_steps.append("recent")
                if retracted_request:
                    pass
                elif theater_episode_batch:
                    # Rebuild theater time index from recent as the sole hot-memory baseline:
                    # evict excess playthroughs and full-text rows left from before the upgrade together.
                    try:
                        await runtime.time_manager.areconcile_theater_conversations(
                            theater_index_events,
                            lanlan_name,
                        )
                    except Exception:
                        try:
                            await runtime.recent_history_manager.restore_theater_cache_snapshot(
                                lanlan_name,
                                previous_theater_history,
                                updated_theater_history,
                            )
                        except Exception:
                            logger.exception("[MemoryServer] 剧场时间索引失败后 recent 回滚失败")
                        raise
                    # The capsule and its index are committed: the player kept
                    # this episode, so it also becomes a shared experience.
                    # Still under the settle lock a retraction or a forget takes.
                    await experience_routes.record_theater_experience(
                        lanlan_name, stored_episode, memory_language,
                    )
                else:
                    # store_conversation must run under lock, serialized with update_history, symmetric
                    # with /process / /renew paths, preserving per-character DB write order.
                    turn_at = time.time()
                    if not await _index_accepted_turn(lanlan_name, uid, input_history, turn_at, strict=False):
                        pending_steps.append("time_index")
            if retracted_request:
                logger.info(f"[MemoryServer] cache: {lanlan_name} dropped a retracted theater archive write")
                return {"status": "retracted", "count": 0}
            if theater_episode_batch:
                # Theater capsules are already committed above. Ordinary
                # reflection/correction signals must not run for this archive.
                return {"status": "cached", "count": len(input_history)}
            # Register outbox outside the lock: it spawns background LLM tasks; holding the lock
            # would block next-turn /cache persistence.
            if await _queue_accepted_post_turn_signals(
                lanlan_name, input_history, uid=uid, turn_at=turn_at, language=request.language,
                render_language=request.render_language, locale_admission_order=locale_admission_order,
            ):
                pending_steps.append("post_turn")
            if pending_steps:
                # A whole-batch retry would append the same messages to recent
                # again. Replay independent steps under their original identities.
                return {"status": "pending", "count": len(input_history), "pending_steps": pending_steps}
            return {"status": "cached", "count": len(input_history)}
        except RecentHistoryCapacityError as exc:
            return {"status": "error", "error_code": "recent_pending_full", "message": str(exc)}
        except RecentLockDirectoryError as exc:
            # Includes the second theater read, after the episode was upserted.
            return _recent_lock_unavailable(exc)
        except Exception as e:
            logger.error(f"[MemoryServer] cache 失败: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}


_RESERVED_KEY_PREFIXES = ("visit-debrief:", "visit-facts:", "owner-dm-memo:")


def _keyed_cache_session_id(key: str) -> str:
    """The ``time_indexed.db`` session id of a keyed write (derived from the key, never random)."""
    from . import idempotency

    return f"idem-{idempotency.key_digest(key)}"


def _canonical_history_hash(raw: str) -> str:
    data = json.loads(raw)
    canonical = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _keyed_unconfirmed(message: str) -> JSONResponse:
    # 503: keep key pending; caller retries this transient failure with the same key.
    return JSONResponse({"status": "error", "message": message}, status_code=503)


def _owner_dm_memo_denial(key: str, account_id: str | None) -> JSONResponse | None:
    """Check live account authorization for owner memo writes, including retries."""
    if not key.startswith("owner-dm-memo:"):
        return None
    from memory import trust_store

    snap = trust_store.trust_snapshot()
    if not snap.loaded:
        return JSONResponse({"status": "error", "reason": "trust_pool_unloaded"}, status_code=503)
    profile = snap.profile(account_id)
    if not isinstance(profile, dict) or profile.get("is_owner") is not True:
        return JSONResponse({"status": "error", "reason": "not_verified_owner"}, status_code=403)
    return None


async def _cache_keyed(
    character_name: str, raw_history: str, input_history: list, key: str, *,
    language: str | None = None, experience_forget_keys=None,
    owner_dm_account_id: str | None = None,
):
    """Keyed ``/cache`` write, idempotent per character (design section 4.6 ``/cache``).

    The key record goes ``pending`` (with the canonical content hash) before
    anything is stored and ``done`` only after both stores confirmed: first
    ``time_indexed.db`` (rows under a session id derived from the key), then
    ``recent.json`` (entries carry the key in their metadata). A retry of a
    key that is not ``done`` decides from the stores themselves: a recent
    entry or retired-key record carrying the key proves it was written (then
    nothing is written); otherwise the time-index row is written unless
    present, then recent. A different payload under the same key is refused
    (422), even once ``done``. Unconfirmed writes answer 503 and leave the key
    ``pending``. Post-turn signals are never registered for keyed writes.
    Errors are returned, never raised: the caller's ``except`` turns anything
    raised into a 200 ``status:'error'``.
    """
    from utils.recent_file import RECENT_IDEMPOTENCY_META_KEY

    from . import idempotency

    denial = _owner_dm_memo_denial(key, owner_dm_account_id)
    if denial is not None:
        return denial
    if any(getattr(message, "type", "") != "ai" for message in input_history):
        # Keyed writes serve only save-as-diary AI monologue batches: no postprocessing; recovery checks both stores only.
        return JSONResponse({"status": "error", "message": "keyed cache writes accept assistant messages only"},
                            status_code=422)
    content_hash = _canonical_history_hash(raw_history)
    for message in input_history:
        message.metadata = {**(message.metadata or {}), RECENT_IDEMPOTENCY_META_KEY: key}
    session_id = _keyed_cache_session_id(key)
    async with idempotency.key_lock(character_name, key):
        try:
            record = await idempotency.read_key(character_name, key)
        except (idempotency.IdempotencyStateError, OSError):
            return _keyed_unconfirmed("idempotency state unreadable; retry later")
        denial = _owner_dm_memo_denial(key, owner_dm_account_id)
        if denial is not None:
            return denial
        if record is not None and record.get("kind") != "cache":
            # Key records are shared with keyed /scoped_history: same-name keys from other endpoints cannot prove this endpoint wrote.
            return JSONResponse({"status": "error", "message": "idempotency_key belongs to another endpoint"},
                                status_code=422)
        stored_hash = record.get("content_hash") if record is not None else None
        if stored_hash is not None and stored_hash != content_hash:
            # One diary per visit (client retries the same persisted body): changed content is caller error, not retryable failure;
            # even when done, newly supplied unpersisted content must not be reported cached.
            return JSONResponse({"status": "error", "message": "idempotency_key reused with different content"},
                                status_code=422)
        if (record is not None and record.get("state") in idempotency.TERMINAL_KEY_STATES
                and isinstance(stored_hash, str) and stored_hash):
            return {"status": "cached", "duplicate": True, "count": 0}
        # Missing content hash is malformed: never trust it as written; check both stores as if no record exists.
        try:
            async with runtime._get_settle_lock(character_name):
                # Check storage evidence first: this key present in recent or removed through retirement proves prior writing;
                # write neither store again (cloud restore rolling back time_indexed.db must not refill restored-away diary index rows).
                # Perform no bookkeeping writes first either: return duplicate truthfully even when cloud-maintenance blocks writes.
                outcome = await runtime.recent_history_manager.keyed_state(character_name, key)
                denial = _owner_dm_memo_denial(key, owner_dm_account_id)
                if denial is not None:
                    return denial
                if outcome == "absent":
                    await idempotency.update_key(
                        character_name, key,
                        idempotency.transition(idempotency.KEY_STATE_PENDING, content_hash=content_hash,
                                               kind="cache"),
                    )
                    had_row = await runtime.time_manager.ahas_conversation(session_id, character_name)
                    if not had_row:
                        denial = _owner_dm_memo_denial(key, owner_dm_account_id)
                        if denial is not None:
                            return denial
                        await runtime.time_manager.astore_conversation_strict(
                            session_id, input_history, character_name,
                        )
                    # The append waits for write preparation and the recent-file
                    # lock, so the owner check runs inside it, right before the write.
                    outcome = await runtime.recent_history_manager.append_keyed(
                        input_history, character_name, key,
                        admit=lambda: _owner_dm_memo_denial(key, owner_dm_account_id) is None,
                    )
                    if outcome == "refused":
                        if not had_row:
                            # Undo only this attempt's index insert, under the
                            # same key/settle locks. Preserve pending for retry;
                            # cleanup failure must return unconfirmed, not 403.
                            await runtime.time_manager.adelete_conversation_strict(
                                session_id, character_name,
                            )
                        # Granted again since the refusal: nothing was written, retry.
                        return _owner_dm_memo_denial(key, owner_dm_account_id) or _keyed_unconfirmed(
                            "owner authorization changed during the write; retry later")
                    if outcome == "written" and key.startswith("visit-debrief:"):
                        # First real write of a visit diary only: a retry that finds
                        # it present must not put back a card a forget removed, and
                        # owner-dm-memo writes own their channel experience card separately.
                        await experience_routes.record_visit_experience(
                            character_name, key, _extract_ai_response(input_history),
                            experience_forget_keys, language,
                        )
        except Exception as exc:  # noqa: BLE001 - Either store unconfirmed: keep key pending, return 503 for caller retry.
            logger.warning(f"[MemoryServer] keyed cache {character_name}: not confirmed: {exc!r}")
            return _keyed_unconfirmed("keyed write not confirmed; retry later")
        # Both stores confirmed (written now or earlier): done only saves future checks. Failure to record it (cloud maintenance /
        # temporarily unwritable key file) does not affect truthful results: storage proves writing; retries return duplicate.
        try:
            # Record this request's hash only if its content was actually written to both stores now: present / retired proves only prior key writing,
            # not body equality; filling a missing hash from this request could incorrectly bind another content's hash to the key.
            await idempotency.update_key(character_name, key, _done_repairing(
                content_hash=content_hash if outcome == "written" else None, kind="cache"))
        except Exception as exc:  # noqa: BLE001
            logger.info(f"[MemoryServer] keyed cache {character_name}: done not recorded: {exc!r}")
    if outcome != "written":
        return {"status": "cached", "duplicate": True, "count": 0}
    logger.info(f"[MemoryServer] cache: {character_name} keyed +{len(input_history)} 条消息")
    return {"status": "cached", "count": len(input_history)}


def _done_repairing(**fields: object):
    """``update_key`` callback: move the record to ``done``, also repairing a malformed terminal one.

    A terminal record that lacks a usable identity (``content_hash``) or
    the counters this endpoint writes (``written`` / ``deduped``) was just
    reconciled against the stores; it gets those fields back so the next
    request compares against them. A well-formed terminal record and a
    cancelled one are left untouched.
    """
    from . import idempotency

    move = idempotency.transition(idempotency.KEY_STATE_DONE, **fields)

    def _fn(old: dict | None) -> dict | None:
        if old is None or old.get("state") not in idempotency.TERMINAL_KEY_STATES:
            return move(old)
        if old.get("state") != idempotency.KEY_STATE_DONE:
            return None
        stored = old.get("content_hash")
        hash_ok = isinstance(stored, str) and bool(stored)
        # Counts must match just-verified storage values, not merely be nonnegative integers; write corrected counts on mismatch.
        counters_ok = all(
            isinstance(old.get(name), int) and not isinstance(old.get(name), bool) and old.get(name) == fields[name]
            for name in ("written", "deduped") if fields.get(name) is not None
        )
        needs_hash = not hash_ok and bool(fields.get("content_hash"))
        if not needs_hash and counters_ok:
            # Intact, or missing hash still lacks a verified value this time: leave unchanged.
            return None
        record = dict(old)
        record.update({name: value for name, value in fields.items() if value is not None})
        record["updated_at"] = time.time()
        return record

    return _fn


from . import experience_routes  # noqa: E402  (registers /internal/memory/{name}/experiences/*)

# Register visit/theater routes in their original slot (after /cache, before /process).
from .theater_visit_routes import (  # noqa: F401, E402
    TheaterMemoryForgetRequest,
    TheaterEpisodeRetractRequest,
    _theater_story_event_id,
    _theater_index_events,
    _theater_memory_render_state,
    _iter_theater_rendered_history_unbounded,
    _iter_theater_rendered_history,
    _VISIT_FACT_IMPORTANCE,
    VisitFactItem,
    VisitFactsRequest,
    write_visit_facts,
    list_theater_memory_stories,
    _drop_theater_memory_reindexed,
    forget_theater_memory,
    retract_theater_episode,
)


async def _write_settlement_history(request, character_name, messages, *, detailed=False):
    await runtime.recent_history_manager.update_history(
        messages, character_name, detailed=detailed,
        on_compress_done=review._on_compress_done,
        defer_summary=True, boundary_id=request.boundary_id,
        recent_context=request.recent_context,
    )


async def _attach_split_process_summary_alert(payload: dict) -> dict:
    """Attach pending/active summary alerts and clear epoch in split-process mode only."""
    from utils.memory_summary_alerts import (
        aread_memory_config_signature_with_observation,
        get_split_process_alert_snapshot,
        has_notice_sink,
        peek_split_process_alert_state,
    )

    has_sink, has_alerts, instance_id, clear_epoch = peek_split_process_alert_state()
    if has_sink:
        return payload
    if not has_alerts:
        if clear_epoch > 0:
            payload["summary_alert_instance_id"] = instance_id
            payload["summary_alert_clear_epoch"] = clear_epoch
        return payload
    config_sig, observed_epoch, observed_gen = (
        await aread_memory_config_signature_with_observation(
            getattr(runtime, "_config_manager", None),
        )
    )
    if has_notice_sink():
        return payload
    alerts, instance_id, clear_epoch = get_split_process_alert_snapshot(
        config_signature=config_sig,
        observed_clear_epoch=observed_epoch,
        observed_config_generation=observed_gen,
    )
    if alerts or clear_epoch > 0:
        payload["summary_alert_instance_id"] = instance_id
        payload["summary_alert_clear_epoch"] = clear_epoch
    if alerts:
        payload["summary_alerts"] = alerts
        payload["summary_alert"] = alerts[-1]
    return payload


@app.post("/internal/memory/notify_config_changed", dependencies=[Depends(_refuse_browsers)])
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="global summary-alert config reconciliation; not character-scoped",
)
async def notify_memory_config_changed():
    """Reconcile summary alerts and reset stale backup backoff after API/subscription saves."""
    from utils.config_manager import read_cache
    from utils.memory_summary_alerts import areconcile_memory_config_signature

    read_cache.invalidate()
    new_sig, changed, instance_id, clear_epoch, config_gen = await areconcile_memory_config_signature(
        getattr(runtime, "_config_manager", None),
        clear_if_unknown=True,
    )
    if new_sig:
        review.cancel_pending_backup_trims(
            new_sig,
            cancel_unknown=bool(changed),
            expected_config_generation=config_gen,
        )
        await review.reset_compress_backup_backoff_for_config_change(
            new_sig,
            expected_config_generation=config_gen,
        )
    return {
        "ok": True,
        "changed": bool(changed),
        "instance_id": instance_id,
        "clear_epoch": clear_epoch,
    }


@app.get("/summary_health")
async def get_summary_health():
    """Return a read-only, secret-free health snapshot for background summary compression."""
    from utils.memory_summary_alerts import (
        aread_memory_config_signature_with_observation,
        get_summary_health as _build_summary_health,
    )

    config_sig, observed_epoch, observed_gen = (
        await aread_memory_config_signature_with_observation(
            getattr(runtime, "_config_manager", None),
        )
    )
    return _build_summary_health(
        config_signature=config_sig,
        observed_clear_epoch=observed_epoch,
        observed_config_generation=observed_gen,
    )


async def _record_settlement(
    request, character_name, uid, messages, *,
    endpoint: Literal["process", "renew", "settle"], locale_admission_order: int | None,
):
    detailed = (endpoint != "process") if request.detailed is None else bool(request.detailed)
    pending_steps = []
    identity = _locale_identity(character_name)
    async with runtime._get_settle_lock(character_name):
        try:
            await _write_settlement_history(
                request, character_name, messages, detailed=detailed,
            )
        except RecentHistoryContextUnavailableError as exc:
            return _recent_context_unavailable(exc)
        except RecentLockDirectoryError as exc:
            # Once persisted, deferred summary errors are wrapped as
            # RecentSummaryPendingError and only the summary is retried.
            return _recent_lock_unavailable(exc, before_append=True)
        except RecentHistoryWriteFencedError as exc:
            # Summary work may raise MaintenanceModeError after the append.
            # Only the initial write fence proves the caller still owns the batch.
            return _recent_write_fenced(exc)
        except RecentHistoryCapacityError as exc:
            return {"status": "error", "error_code": "recent_pending_full", "message": str(exc)}
        except RecentHistoryPendingError:
            # The batch was admitted. The next recent write restores its text
            # but only indexes and enqueues the new turn, so do both here.
            pending_steps.append("recent")
        except RecentSummaryPendingError as exc:
            logger.warning("[MemoryServer] %s 已保存对话，摘要登记失败: %s", character_name, type(exc.__cause__).__name__)
            pending_steps.append("summary")
            if not request.boundary_id and identity == _locale_identity(character_name):
                await _queue_cache_repair(character_name, _REPAIR_SUMMARY, {
                    "uid": uid, "retry": exc.retry, "detailed": detailed,
                    "language": get_global_language_full(),
                }, append=False)
        if request.boundary_id:
            if pending_steps:
                _pending_hot_summaries[character_name] = _PendingHotSummary(
                    request.boundary_id, get_global_language_full(), detailed, _locale_identity(character_name),
                )
            else:
                _pending_hot_summaries.pop(character_name, None)
        if messages:
            turn_at = time.time()
            if not await _index_accepted_turn(character_name, uid, messages, turn_at, strict=True):
                pending_steps.append("time_index")

    # Keep post-turn work outside the settle lock so /new_dialog can proceed.
    if messages:
        if await _queue_accepted_post_turn_signals(
            character_name, messages, uid=uid, turn_at=turn_at, language=request.language,
            render_language=request.render_language, locale_admission_order=locale_admission_order,
        ):
            pending_steps.append("post_turn")
    elif is_supported_language_code(request.language):
        await post_turn._spawn_outbox_post_turn_signals(
            character_name, messages, language=request.language,
            render_language=request.render_language,
            locale_admission_order=locale_admission_order,
        )
    if pending_steps:
        # The batch was accepted. An auxiliary repair alone says nothing
        # about recent.json durability and must not trigger a whole-turn retry.
        return await _attach_split_process_summary_alert(
            {"status": "pending", "pending_steps": pending_steps}
        )

    # Phase C: the gates keep an existing review alive while new turns arrive.
    await review.maybe_spawn_review(character_name)
    return await _attach_split_process_summary_alert(
        {"status": "settled" if endpoint == "settle" else "processed"}
    )


async def _handle_settlement(
    request: HistoryRequest,
    character_name: str,
    *,
    endpoint: Literal["process", "renew", "settle"],
):
    character_name = validate_character_name_param(character_name)
    locale_admission_order = (
        locale_state.allocate_character_prompt_locale_order(character_name)
        if is_supported_language_code(request.language)
        else None
    )
    memory_language = await _resolve_foreground_memory_language(
        character_name,
        request.language,
        render_language=request.render_language,
    )
    with language_context(memory_language), prompt_character(character_name):
        gates._touch_activity()
        # P2 vector warmup: first settlement is a cheap "frontend ready" signal
        # after greeting; notify_first_process is a sync flag set with no latency.
        if runtime.embedding_warmup_worker is not None:
            runtime.embedding_warmup_worker.notify_first_process()
        try:
            uid = str(uuid4())
            input_history = convert_to_messages(json.loads(request.input_history))
            if _has_human_messages(input_history):
                await gates._aclear_review_clean(character_name)
            logger.info(
                f"[MemoryServer] {endpoint}: 收到 {character_name} 的结算请求，消息数: {len(input_history)}"
            )
            return await _record_settlement(
                request,
                character_name,
                uid,
                input_history,
                endpoint=endpoint,
                locale_admission_order=locale_admission_order,
            )
        except RecentLockDirectoryError as exc:
            return _recent_lock_unavailable(exc)
        except Exception as e:
            logger.error(f"[MemoryServer] {endpoint} 失败: {e}", exc_info=True)
            return {"status": "error", "message": str(e)}


@app.post("/process/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def process_conversation(request: HistoryRequest, lanlan_name: str):
    """Backward-compatible settlement alias defaulting ``detailed`` to False."""
    return await _handle_settlement(request, lanlan_name, endpoint="process")


@app.post("/renew/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def process_conversation_for_renew(request: HistoryRequest, lanlan_name: str):
    """Backward-compatible settlement alias defaulting ``detailed`` to True."""
    return await _handle_settlement(request, lanlan_name, endpoint="renew")


@app.post("/settle/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def settle_conversation(request: HistoryRequest, lanlan_name: str):
    """Unified settlement endpoint for recent history, time index, and background summary.

    An empty ``input_history`` settles turns already persisted by ``/cache`` without
    repeating time-index inserts or post-turn signals (an explicit ``language`` still
    persists its locale update). A non-empty ``input_history`` appends to ``recent.json``,
    indexes ``time_indexed.db``, and registers post-turn signals. Summary compression is
    always deferred to the background worker; ``detailed`` defaults to True when omitted.
    """
    return await _handle_settlement(request, lanlan_name, endpoint="settle")


def _recent_history_until(history, boundary_id: str, character_name: str):
    try:
        boundary = summary_boundary_index(history, boundary_id)
    except RecentSummaryBoundaryLostError:
        logger.info("[MemoryServer] %s: recent summary boundary missing or ambiguous", character_name)
        raise
    return history[:boundary + 1] + [
        message for message in history[boundary + 1:]
        if not is_summary_boundary_dialogue(message)
        or message_metadata(message).get(RECENT_SYNC_ARRIVAL_META_KEY) is True
    ]


def _screen_guarded_recent_history(history):
    """Recent history as it may be rendered into a new session's prompt.

    Session renewal and restarts bring this history back as system-prompt
    text, where the offline client's request-view projection never sees it.
    Apply the same screen-chain rewrite here, on the structured messages
    before they are flattened. What follows this history in the new session
    is the user speaking, so the run at its end counts as the one before the
    current turn (``trailing_turn``). The independent-delivery marker does
    not survive this store, so an unmarked run is judged by position alone.
    Known boundary: core renders its own session cache right after this
    history and judges it separately (``NotifyMixin._convert_cache_to_str``),
    so a chain split between the two is not joined.

    Tool-call markup a reply once spoke instead of calling the tool is taken
    out first (``_without_tool_call_leaks``), so a call the model wrote into
    an earlier reply is not shown to the next session as something to copy.
    """
    return project_screen_history(_without_tool_call_leaks(history), trailing_turn=True)


def _without_tool_call_leaks(history) -> list:
    """Recent history with tool-call markup cut from the character's lines.

    Memory keeps no tool registry, so only syntax that is a tool call
    whatever the tool is cut (``strip_tool_call_leaks`` without names). The
    stored messages are not changed; a line left empty is not rendered.
    Already stored replies need no migration: this runs on every render.
    """
    cleaned = []
    for message in history:
        content = getattr(message, "content", None)
        # Older multipart histories also contain plain strings. Let both the
        # call-markup filter and the screen guard see exactly what we render.
        if isinstance(content, list) and any(isinstance(part, str) for part in content):
            message = copy.copy(message)
            content = message.content = [
                {"type": "text", "text": part} if isinstance(part, str) else part
                for part in content
            ]
        if getattr(message, "type", None) != "ai" or is_theater_memory_message(message):
            cleaned.append(message)
            continue
        if isinstance(content, str):
            text = strip_tool_call_leaks(content)
            if text == content:
                cleaned.append(message)
                continue
            if not text.strip():
                continue
            message = copy.copy(message)
            message.content = text
        elif isinstance(content, list):
            text_at = [
                index for index, part in enumerate(content)
                if isinstance(part, dict) and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            ]
            parts = list(content)
            # One stream over every text part: a call may be split across them.
            for index, text in zip(text_at, strip_tool_call_leaks_from_parts(
                [content[index]["text"] for index in text_at],
            )):
                parts[index] = {**content[index], "text": text}
            if parts == content:
                cleaned.append(message)
                continue
            # The renderers show text parts only: a reply left with nothing
            # but other parts would render as an empty line.
            if not any(
                isinstance(part, dict) and part.get("type") == "text"
                and str(part.get("text") or "").strip()
                for part in parts
            ):
                continue
            message = copy.copy(message)
            message.content = parts
        cleaned.append(message)
    return cleaned


# Below the game pregame caller's 5s HTTP timeout.
_RECENT_HISTORY_LOCK_TIMEOUT_SECONDS = 4.0


@app.get("/get_recent_history/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only recent history render; no character-file writes",
)
async def get_recent_history(lanlan_name: str, language: str | None = None):
    lanlan_name = validate_character_name_param(lanlan_name)
    _lang = _normalize_memory_prompt_lang(_activate_request_language(language))
    # The only caller (game pregame) gives up after 5s and falls back to empty history.
    # One deadline covers every step that can queue on the default executor or the recent
    # lock, and the worker thread's own lock wait ends at it too instead of outliving the 503.
    deadline = time.monotonic() + _RECENT_HISTORY_LOCK_TIMEOUT_SECONDS
    try:
        async with asyncio.timeout(_RECENT_HISTORY_LOCK_TIMEOUT_SECONDS):
            with prompt_character(lanlan_name):
                return await _render_recent_history(lanlan_name, _lang, deadline)
    except RecentFileLockTimeout:
        # Already reported by the lock or the manager; one stuck wait counts once.
        return JSONResponse(
            {"status": "error", "message": "recent history is busy"}, status_code=503,
        )
    except TimeoutError:
        from utils.stall_report import report_stall
        report_stall(
            f"/get_recent_history {lanlan_name} {_RECENT_HISTORY_LOCK_TIMEOUT_SECONDS}s 内未完成，返回 503",
            loop=asyncio.get_running_loop(),
        )
        return JSONResponse(
            {"status": "error", "message": "recent history is busy"}, status_code=503,
        )


def _recent_text_parts(content) -> list[str]:
    """Read text blocks after the screen and tool-call filters, ignoring malformed media."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [
        part["text"] for part in content
        if isinstance(part, dict) and part.get("type") == "text"
        and isinstance(part.get("text"), str)
    ]


async def _render_recent_history(character_name: str, _lang: str, deadline: float):
    # Check whether character exists in configuration.
    try:
        character_data = await runtime._config_manager.aload_characters()
        catgirl_names = list(character_data.get('猫娘', {}).keys())
        if character_name not in catgirl_names:
            logger.warning(f"角色 '{character_name}' 不在配置中，返回空历史记录")
            return _loc(NO_RECENT_HISTORY, _lang)
    except Exception as e:
        logger.error(f"检查角色配置失败: {e}")
        return _loc(NO_RECENT_HISTORY, _lang)

    raw_history = await runtime.recent_history_manager.aget_recent_history(
        character_name, lock_timeout=max(0.0, deadline - time.monotonic()),
    )
    history = _screen_guarded_recent_history(raw_history)
    master_name, _, _, _, name_mapping, _, _, _, _ = await runtime._config_manager.aget_character_data()
    name_mapping['ai'] = character_name
    result = _loc(RECENT_HISTORY_INTRO, _lang).format(name=character_name)
    rendered_history = await asyncio.to_thread(lambda: list(_iter_theater_rendered_history(
        history, lang=_lang, name=character_name, master=master_name,
    )))
    for i, capsule_text in rendered_history:
        if capsule_text is not None:
            result += capsule_text + "\n"
            continue
        texts = _recent_text_parts(i.content)
        if not texts:
            continue
        content = "\n".join(texts)
        if i.type == 'system':
            result += content + "\n"
        else:
            speaker = name_mapping.get(i.type, i.type)
            result += f"{speaker} | {content}\n"
    return result


@app.get("/search_for_memory/{lanlan_name}/{query}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="deprecated read-only placeholder endpoint; no character-file writes",
)
async def get_memory(
    query: str,
    lanlan_name: str,
    language: str | None = None,
):
    """**Deprecated** — the old GET endpoint is kept only to avoid breaking old
    callers; new callers use POST ``/query_memory/{lanlan_name}`` for structured
    results. This endpoint keeps returning placeholder text to discourage the old
    path from coming back (semantic recall was taken off this GET long ago).
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    _lang = _normalize_memory_prompt_lang(_activate_request_language(language))
    return (
        _loc(MEMORY_RECALL_HEADER, _lang).format(name=lanlan_name)
        + query
        + "\n\n"
        + _loc(MEMORY_RESULTS_HEADER, _lang).format(name=lanlan_name)
        + "\n"
        + _loc(MEMORY_UNAVAILABLE_NOTICE, _lang)
    )


from .scoped_trust_helpers import (  # noqa: F401
    MemorySubjectRequest,
    ScopedFactInput,
    ScopedFactsWriteRequest,
    _ACTIVITY_EVENT_ID_PATTERN,
    _SPEAKER_CHANNEL_PATTERN,
    _IDEMPOTENCY_KEY_PATTERN,
    ActivityEvent,
    ScopedHistorySegment,
    ScopedHistoryRequest,
    _resolve_trust_source,
    _count_stranded_rows,
    _merge_forget_stats,
    _forget_fanout_targets,
    _fold_request_subjects,
    _trust_snapshot_for_request,
    _apply_canonical_write_routing,
    _stamp_resolved_trust,
    _trust_mutation_for,
    _apply_trust_for_segments,
    _trust_response_block,
    ScopedContextRequest,
    ScopedMentionsRequest,
    _sanitized_display_name,
    _stamp_subject_display_name,
)
# Register scoped history / forget / trust / identity routes in their original
# region (after /search_for_memory, before /query_memory and /{lanlan_name}/persona).
from .scoped_keyed_routes import (  # noqa: F401, E402
    _KEYED_ITEM_LOCALE,
    _KEYED_ITEM_FACTS,
    _KEYED_ITEM_DISPLAY_NAME,
    _KEYED_STAGING_CANCELLED,
    _DISPLAY_NAME_MAX_ATTEMPTS,
    _MALFORMED,
    _SEGMENT_DROPPED_BY_FORGET,
    _reject_owner_signal_on_keyed_request,
    _keyed_null_trust_block,
    _keyed_fact_identity,
    _keyed_duplicate_response,
    _keyed_request_hash,
    _keyed_staging_items_valid,
    _KEYED_DROP_MARKERS,
    _RESTORED_PROVENANCE_FIELDS,
    _restored_provenance_valid,
    _keyed_staging_matches,
    _generate_keyed_facts,
    _reserve_keyed_locale_orders,
    _build_keyed_staging,
    _apply_keyed_item,
    _restore_missing_display_items,
    _capture_forget_generations,
    _persist_fence_marks,
    _record_fence_fallback,
    _segment_fence_keys,
    _fenced_journal_keys,
    _staged_segment_subjects,
    _apply_keyed_staging,
    _keyed_response,
    _process_scoped_history_keyed,
)
from .scoped_keyed_cancel import (  # noqa: F401, E402
    _fenced_segments,
    _without_trust_mutation,
    _mark_items_forgotten_during_generation,
    _fingerprint_of_staging,
    _drop_leftover_staging,
    _staging_identity,
    _forget_fences,
    _wire_after_forget,
    _staged_after_forget,
    _stale_record_marks,
    _staged_subject_keys,
    _segment_subject_keys,
    _items_shape_valid,
    _applied_seqs_valid,
    _drop_forgotten_segments,
    _rewrite_forgotten_segments,
    _drop_segments_for_keys,
    _forgotten_keys_of,
    _mark_segments_dropped,
    _stripped_item,
    _is_cancelled_staging_marker,
    _cancelled_staging_marker,
    _cancel_staged_writes_for_subjects,
)
from .scoped_history_routes import (  # noqa: F401, E402
    append_scoped_facts,
    process_scoped_history,
    _process_scoped_history,
    _process_scoped_history_segments,
    MemoryTurnContextRequest,
    memory_turn_context,
    get_scoped_context,
    _get_scoped_context,
    record_scoped_mentions,
)
from .scoped_forget_routes import (  # noqa: F401, E402
    ScopedForgetRequest,
    _FORGET_TARGET_EPOCHS_MAX,
    forget_scoped_subject,
    _FORGET_FENCE_ATTEMPTS,
    _FanoutChangedUnderFence,
    _forget_fence_keys,
    _forget_scoped_subject,
    _validate_target_epochs,
    _fanout_target_epochs,
    _targets_still_to_erase,
    _erase_subject_keys,
    _retained_target_keys,
    _raise_fanout_fences,
    _recorded_fence,
    _forget_epoch_already_erased,
    _ForgetAlreadyErased,
    _forget_duplicate_after_cancel,
    _run_forget,
    _forget_duplicate_response,
    _read_json_list_for_listing,
    _read_locale_subjects_for_listing,
    _read_staged_subjects_for_listing,
    _read_correction_subjects_for_listing,
    _read_persona_for_listing,
    _FORGET_EPOCHS_MAX_SUBJECTS,
    get_forget_epochs,
    list_scoped_subjects,
)
from .trust_identity_routes import (  # noqa: F401, E402
    TrustLegacyImportRequest,
    TrustWaiveBarrierRequest,
    TrustReconcileRequest,
    IdentityBindRequest,
    IdentityAccountRequest,
    IdentityMergeRequest,
    IdentityScopeDeclareRequest,
    IdentityEntityRequest,
    _identity_error,
    _require_loaded_identity_pool,
    get_trust_profile,
    import_legacy_trust_profiles,
    waive_legacy_trust_barrier,
    reconcile_trust_from_facts,
    declare_identity_scope,
    ensure_identity_account,
    bind_identity_account,
    unbind_identity_account,
    merge_identity_entities,
    forget_identity_entity,
)


class QueryMemoryRequest(BaseModel):
    # query / time are optional; at least one valid value suffices (time-only is newly supported).
    # Empty inputs do not error: hybrid_recall short-circuits empty queries to empty results; callers
    # translate those to "no relevant memory found", matching the endpoint's design never to kill
    # tool calls for recall failure/empty input. Thus no strict 422/400 validation here.
    query: str | None = None
    # Optional temporal recall restricts search to that window. With query, combine semantic +
    # temporal retrieval (query ranking within window); with time only, return facts/reflections
    # nearest by event time. Formats: memory.temporal.parse_time_window
    # (hour / day / month / year / interval). Missing or invalid time uses ordinary full-pool
    # semantic retrieval.
    time: str | None = None
    # Explicit read boundary for group-chat callers. Omitting the field keeps
    # the pre-upgrade legacy-private behaviour. Supplying one or more subjects
    # excludes every unscoped legacy row; there is intentionally no request
    # flag that lets a plugin turn legacy-private into a wildcard corpus.
    # An explicit empty list is a caller contract bug and is rejected 422 at
    # the endpoint (fail-closed) — it must never fall back to legacy private.
    subjects: list[MemorySubjectRequest] | None = None
    language: str | None = None
    # recall_memory's budget: past it the vector half is dropped and the
    # keyword half still answers. Omitted: no limit (legacy callers).
    budget_ms: int | None = None
    # With a parsable time: return a small window whole, oldest first
    # (``hybrid_recall._window_listing``). Only the main chat's recall_memory
    # sets it; callers that keep just a few lines need the ranked results.
    list_window: bool = False
    # Add ``prior`` to entries that replaced an earlier wording: that wording
    # and when it was replaced (``memory.recall_prior``). Only the main chat's
    # recall_memory sets it; every other caller gets the rows as before.
    with_prior: bool = False


@app.post("/query_memory/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only hybrid recall; engine admission protects reads without write fencing",
)
async def query_memory(lanlan_name: str, req: QueryMemoryRequest):
    """Hybrid retrieval entry point — BM25 + cosine embedding parallel recall + RRF fusion.

    POST body: ``{"query": "<natural language query>", "time": "<optional ISO time>"}``

    Returns the structured result of ``hybrid_recall`` (see the
    ``memory.hybrid_recall`` docstring). ``main_server``'s ``recall_memory`` tool
    handler calls this endpoint for results, then formats them for the model.

    Routing (the three query / time combinations):
    - **query + time**: ``hybrid_recall(query, time_window=...)`` — first
      hard-filters the candidate pool by event time window, then runs semantic
      retrieval over the in-window entries ("memories related to query from that
      period").
    - **time only**: ``recall_by_time`` — returns the facts + reflections closest
      to that window by event-time anchor, without semantic scoring ("what
      happened that day/week").
    - **query only**: ``hybrid_recall(query)`` — full semantic retrieval.
    - When time parsing fails, treat it as "no time given" and fall back to pure
      query semantic retrieval (one bad time must not swallow the query's
      semantic recall and return empty, Codex P2).

    ⚠️ Candidate scope, thresholds, and budget are all configured in
    ``config.HYBRID_RECALL_*``; persona never enters the pool as a block (it's
    already rendered into the system prompt routinely), facts + reflections take
    the full path, facts_archive only enters the BM25 pool.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    if runtime.fact_store is None or runtime.reflection_engine is None:
        raise HTTPException(
            status_code=503,
            detail="memory_server not fully initialized (limited mode or startup incomplete)",
        )
    time_spec = (req.time or "").strip()
    query_text = (req.query or "").strip()
    # Fail-closed on an explicit empty subjects list (mirror scoped_context):
    # a group-chat caller that has no authorized subject must get zero rows,
    # never the legacy-private corpus. Omitting the field (None) keeps the
    # pre-upgrade legacy behaviour — downstream filter_entries_for_subjects
    # treats () and None alike, so the distinction must be enforced here.
    if req.subjects is not None and not (1 <= len(req.subjects) <= 8):
        raise HTTPException(
            status_code=422,
            detail="subjects must be omitted (legacy private) or contain 1..8 items",
        )
    _groups, subjects = (
        _fold_request_subjects(req.subjects) if req.subjects else ((), [])
    )
    # Recall renders tier/entity tags and rerank prompts, so it needs the
    # subject's own durable locale when the caller has none — not whichever
    # locale the calling process happens to sit in.
    resolved_language = await _resolve_scoped_memory_language(
        lanlan_name,
        subjects,
        req.language,
    )
    try:
        # Move import into try: if memory.hybrid_recall import itself fails (circular
        # imports / missing dependencies), fallback below still returns empty results, avoiding
        # endpoint 500 killing the tool call.
        time_window = None
        if time_spec:
            from memory.temporal import parse_time_window
            time_window = parse_time_window(time_spec)
            if time_window is None:
                logger.info(
                    "[query_memory] %s: time=%r 无法解析为时间窗口，回落语义检索",
                    lanlan_name, time_spec,
                )
            elif not query_text:
                # time only, no query → return nearest entries by temporal proximity.
                from memory.hybrid_recall import recall_by_time
                with language_context(resolved_language), prompt_character(lanlan_name):
                    return await recall_by_time(
                        character_name=lanlan_name,
                        time_spec=time_spec,
                        fact_store=runtime.fact_store,
                        reflection_engine=runtime.reflection_engine,
                        subjects=subjects,
                        persona_manager=getattr(runtime, "persona_manager", None),
                        experience_store=getattr(runtime, "experience_store", None),
                        list_window=req.list_window,
                        with_prior=req.with_prior,
                    )
        # query (+ optional time_window) → semantic retrieval; nonempty time_window combines semantic +
        # temporal search (query ranking within window).
        from memory.hybrid_recall import hybrid_recall
        with language_context(resolved_language), prompt_character(lanlan_name):
            return await hybrid_recall(
                character_name=lanlan_name,
                query=query_text,
                fact_store=runtime.fact_store,
                reflection_engine=runtime.reflection_engine,
                config_manager=runtime._config_manager,
                time_window=time_window,
                subjects=subjects,
                persona_manager=getattr(runtime, "persona_manager", None),
                budget_ms=req.budget_ms,
                experience_store=getattr(runtime, "experience_store", None),
                list_window=req.list_window,
                with_prior=req.with_prior,
            )
    except Exception as exc:
        # Never let recall failure kill a tool call: return empty results; main_server
        # handler converts them to "no relevant memory found", allowing the model to
        # continue normally. Full traceback goes to logger.exception (type + message);
        # response returns only stable error_code, avoiding leaking internal details (exception messages may include sensitive
        # context) through HTTP bodies.
        logger.exception(
            "[hybrid_recall] %s: 召回失败，返回空结果占位: %s: %s",
            lanlan_name, type(exc).__name__, exc,
        )
        return {
            "results": [], "query": req.query or "",
            "candidates_total": 0, "elapsed_ms": 0.0,
            "error_code": "hybrid_recall_failed",
        }


@app.get("/get_settings/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="rendering read; best-effort cooldown refresh guarded by optional_character_write",
)
async def get_settings(lanlan_name: str):
    lanlan_name = validate_character_name_param(lanlan_name)
    # Check whether character exists in configuration.
    try:
        character_data = await runtime._config_manager.aload_characters()
        catgirl_names = list(character_data.get('猫娘', {}).keys())
        if lanlan_name not in catgirl_names:
            logger.warning(f"角色 '{lanlan_name}' 不在配置中，返回空设置")
            return f"{lanlan_name}记得{{}}"
    except Exception as e:
        logger.error(f"检查角色配置失败: {e}")
        return f"{lanlan_name}记得{{}}"

    async def render_settings():
        # Refresh reflection suppression before rendering (expired cooldown → release), matching
        # persona render's update_suppressions placement.
        try:
            await runtime.reflection_engine.aupdate_suppressions(lanlan_name)
        except Exception as e:
            logger.debug(f"[MemoryServer] reflection suppress 刷新失败: {e}")
        # Prefer persona Markdown rendering (as /new_dialog), falling back to old settings format.
        pending_reflections = await runtime.reflection_engine.aget_pending_reflections(
            lanlan_name,
        )
        confirmed_reflections = await runtime.reflection_engine.aget_confirmed_reflections(
            lanlan_name,
        )
        persona_md = await runtime.persona_manager.arender_persona_markdown(
            lanlan_name,
            pending_reflections,
            confirmed_reflections,
        )
        if persona_md:
            return persona_md
        # Compatibility fallback (natural-language format).
        legacy_settings = await asyncio.to_thread(
            runtime.settings_manager.get_settings,
            lanlan_name,
        )
        return _format_legacy_settings_as_text(legacy_settings, lanlan_name)

    with guard_render_writes(runtime._optional_character_write):
        return await locale_state.run_with_character_prompt_locale(
            lanlan_name,
            render_settings,
        )


@app.get("/internal/memory/{lanlan_name}/persona")
@character_write_policy(CharacterWriteMode.PATH)
async def get_private_persona_snapshot(lanlan_name: str):
    """Return the native retained private persona projection."""
    lanlan_name = validate_character_name_param(lanlan_name)
    manager = runtime.persona_manager
    if manager is None:
        raise HTTPException(status_code=503, detail="Memory components are not ready")
    from memory.long_term_sync import LongTermMemoryRecoveryRequired
    try:
        return await manager.aget_private_persona_snapshot(lanlan_name)
    except LongTermMemoryRecoveryRequired as exc:
        raise HTTPException(status_code=503, detail="long_term_memory_recovery_required") from exc
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail={
            "code": "MEMORY_RESPONSE_TOO_LARGE",
            "message": "Persona snapshot exceeds internal limit",
        }) from exc
    except (ValueError, TypeError, UnicodeError) as exc:
        raise HTTPException(status_code=500, detail={
            "code": "MEMORY_PROTOCOL_ERROR", "message": "Malformed persona data",
        }) from exc
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Persona storage unavailable") from exc


@app.get("/get_persona/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only persona view; long-term sync inbox consumer uses its own active-task guard",
)
async def get_persona(lanlan_name: str):
    """Return the full persona JSON (for the UI / memory_browser)."""
    lanlan_name = validate_character_name_param(lanlan_name)
    from .long_term_sync import consume_for_name
    await consume_for_name(lanlan_name)
    return await runtime.persona_manager.aget_persona(lanlan_name)


@app.post("/internal/chat-sync/long-term-memory/{uid}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="uid-addressed local sync inbox wake; enforces its own active-task and views-lock guards",
)
async def apply_synced_long_term_memory(uid: str, request: Request):
    """Wake the native owner to consume its durable, locally authorized inbox."""
    from ipaddress import ip_address
    from utils.deployment import has_forwarding_metadata
    try:
        local = request.client is not None and ip_address(request.client.host).is_loopback
    except ValueError:
        local = False
    if not local or has_forwarding_metadata(request.headers):
        raise HTTPException(status_code=403, detail='local_request_required')
    if not re.fullmatch(r'[0-9a-f]{32}', uid):
        raise HTTPException(status_code=400, detail='invalid_character_uid')
    from .long_term_sync import consume
    return {'applied': await consume(uid)}


@app.get("/api/memory/funnel/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only evidence-pipeline funnel analytics; no character-file writes",
)
async def api_memory_funnel(lanlan_name: str, since: str | None = None, until: str | None = None):
    """RFC §3.10 funnel analytics — read-only counts of evidence-pipeline
    transitions in a [since, until] window.

    Query params (both ISO8601, optional):
      - since: window lower bound, default = now - 7 days
      - until: window upper bound, default = now

    Timezone handling: `datetime.fromisoformat` happily accepts both naive
    (`2026-04-22T12:00:00`) and aware (`...Z`, `...+08:00`) values, but
    the underlying event log writes naive local-clock timestamps. We
    normalize both bounds via `to_naive_local` immediately after parse
    — *before* the `since_dt > until_dt` validation — so a client
    passing one aware bound and one naive (or default-naive `now()`)
    bound never trips
    `TypeError: can't compare offset-naive and offset-aware datetimes`
    and surfaces as a 500. `funnel_counts` re-normalizes internally
    too; the second pass is a cheap no-op once both are naive.

    Returns the 10-bucket dict from `funnel_counts`. PR-2 (decay+archive)
    populates `*_archived` buckets; PR-3 (merge-on-promote) populates
    `reflections_merged` / `persona_entries_rewritten`. Until those land
    the corresponding buckets stay at 0.
    """
    lanlan_name = validate_character_name_param(lanlan_name)
    now = datetime.now()
    try:
        since_dt = datetime.fromisoformat(since) if since else now - timedelta(days=7)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"invalid `since` ISO8601: {since!r}")
    try:
        until_dt = datetime.fromisoformat(until) if until else now
    except ValueError:
        raise HTTPException(status_code=400, detail=f"invalid `until` ISO8601: {until!r}")
    # Normalize BEFORE the inequality check — `now` above is naive but a
    # client-supplied bound may be aware; comparing them directly would
    # raise TypeError → 500. coderabbitai PR #937 round-2.
    from memory.evidence_analytics import funnel_counts, to_naive_local
    since_dt = to_naive_local(since_dt)
    until_dt = to_naive_local(until_dt)
    if since_dt > until_dt:
        raise HTTPException(status_code=400, detail="`since` must be <= `until`")

    # Run file IO + row parsing in workers to avoid blocking event loop
    # (same pattern as EventLog's async counterparts).
    counts = await asyncio.to_thread(funnel_counts, lanlan_name, since_dt, until_dt)
    return {
        "lanlan_name": lanlan_name,
        "since": since_dt.isoformat(),
        "until": until_dt.isoformat(),
        "counts": counts,
    }


@app.post("/cancel_correction/{lanlan_name}", dependencies=[Depends(_refuse_browsers)])
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="cancels correction tasks without writing character files; needed during deletion",
)
async def cancel_correction(lanlan_name: str):
    lanlan_name = validate_character_name_param(lanlan_name)
    """Interrupt a character's memory-organization tasks so memory edits take effect immediately."""
    
    if lanlan_name in review.correction_tasks and not review.correction_tasks[lanlan_name].done():
        logger.info(f"🛑 收到取消请求，中断 {lanlan_name} 的correction任务")
        
        if lanlan_name in review.correction_cancel_flags:
            review.correction_cancel_flags[lanlan_name].set()
        
        review.correction_tasks[lanlan_name].cancel()
        try:
            await review.correction_tasks[lanlan_name]
        except asyncio.CancelledError:
            logger.info(f"✅ {lanlan_name} 的correction任务已成功中断")
        except Exception as e:
            logger.warning(f"⚠️ 中断 {lanlan_name} 的correction任务时出现异常: {e}")
        
        return {"status": "cancelled"}
    
    return {"status": "no_task"}


async def _prompt_locale_io(operation, *args, **kwargs):
    """Report transient sidecar failures without claiming an empty locale or a successful write."""
    try:
        return await asyncio.to_thread(operation, *args, **kwargs)
    except locale_state.PromptLocalePersistenceError as exc:
        raise HTTPException(
            status_code=503,
            detail="Prompt locale temporarily unavailable",
            headers={"Retry-After": "1"},
        ) from exc


@app.get("/prompt-locale/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only prompt locale preference query; no character-file writes",
)
async def get_prompt_locale_preference(lanlan_name: str):
    """Return the durable internal-template locale for one character."""
    name = validate_character_name_param(lanlan_name)
    identity = _locale_identity(name)

    def require_current_publication():
        # The locale cache is keyed by name. Main may have published a new
        # card while Memory is still waiting for its reload notification.
        # Reads need no writer lease, but must never serve the old owner's
        # cached preference or a result produced across a publication.
        if review.is_character_publication_held(name) or _locale_identity(name) != identity:
            raise HTTPException(
                status_code=409,
                detail={"error_code": "language_preference_superseded"},
            )

    require_current_publication()
    language, order = await _prompt_locale_io(
        locale_state.get_character_prompt_locale_state,
        name,
    )
    require_current_publication()
    return {
        "success": True,
        "language": language,
        # The write order identifies the individual write. Ownership checks must
        # use it: two writes of the same language are equal by value.
        "order": order,
        "effective_language": language or get_global_language_full(),
    }


@app.put("/prompt-locale/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def set_prompt_locale_preference(
    lanlan_name: str,
    request: PromptLocalePreferenceRequest,
):
    """Persist a character's template locale without injecting prompt text."""
    name = validate_character_name_param(lanlan_name)
    if not is_supported_language_code(request.language):
        raise HTTPException(status_code=400, detail="Unsupported language")

    normalized = normalize_language_code(request.language, format="full")
    order = await _prompt_locale_io(
        locale_state.reserve_character_prompt_locale_order,
        name,
    )
    previous, persisted, applied = await _prompt_locale_io(
        locale_state.record_character_prompt_locale_state,
        name,
        normalized,
        order=order,
    )
    if not applied or persisted != normalized:
        # Structured detail on purpose: this server answers 409 for several
        # unrelated reasons (cloudsave maintenance fence, storage-limited
        # startup).  Callers must be able to tell a superseded write -- which
        # means "a newer preference already won" -- from a retryable failure.
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "language_preference_superseded",
                "message": "A newer language preference superseded this request",
            },
        )
    return {
        "success": True,
        "language": persisted,
        "order": order,
        "previous_language": previous,
        "changed": previous != persisted,
    }


class _DialogLocaleAdmission(NamedTuple):
    identity: tuple[object | None, int | None]
    order: int


def _capture_dialog_locale_admission(name: str) -> _DialogLocaleAdmission:
    return _DialogLocaleAdmission(
        _locale_identity(name),
        locale_state.capture_character_prompt_locale_order(name),
    )


async def _resume_hot_summary(name: str, boundary_id: str) -> Literal["ready", "pending", "lost"]:
    """Finish an accepted settlement without replaying its messages, index or signals."""
    pending = _pending_hot_summaries.get(name)
    if pending is None or pending.boundary_id != boundary_id:
        publication = _published_locale_identities.get(name)
        if publication is not None and publication.retired_boundary == boundary_id:
            return "lost"
        return "ready"

    # A dispatched file mutation must drain under the settle lock, even if
    # this reader times out. Cancel only its private retry, never the shared
    # summary. The next reader can recheck the same boundary after the drain.
    task = asyncio.create_task(_resume_pending_hot_summary(name, pending))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.cancel()
        runtime._track_background_task(task)
        raise


async def _resume_pending_hot_summary(name: str, pending: _PendingHotSummary) -> Literal["ready", "pending", "lost"]:
    from utils.recent_file import RecentFileDeletedError

    boundary_id = pending.boundary_id

    def retire_boundary() -> Literal["lost"]:
        # Concurrent readers and a lost HTTP response need the same outcome.
        # Never retire work published for a replacement character.
        if _pending_hot_summaries.get(name) is pending:
            _pending_hot_summaries[name] = pending._replace(lost=True)
        return "lost"

    async with runtime._get_settle_lock(name):
        current = _pending_hot_summaries.get(name)
        if current and current.boundary_id == boundary_id and current.lost:
            return "lost"
        if pending.identity != _locale_identity(name):
            return retire_boundary()
        if current is not pending:
            return "ready" if current is None else "pending"  # A concurrent reader may have registered it.
        try:
            with language_context(pending.language), prompt_character(name):
                await runtime.recent_history_manager.update_history(
                    [], name, detailed=pending.detailed, defer_summary=True,
                    resume_boundary_id=boundary_id,
                    on_compress_done=review._on_compress_done,
                )
        except (RecentSummaryBoundaryLostError, RecentFileDeletedError):
            return retire_boundary()
        except (OSError, MaintenanceModeError) as exc:
            logger.info("[MemoryServer] %s 热切换摘要仍待补写: %s", name, type(exc).__name__)
            return "pending"
        if _pending_hot_summaries.get(name) is not pending:
            return "pending"
        _pending_hot_summaries.pop(name, None)
        return "ready"


def _summary_boundary_lost(boundary_id: str) -> JSONResponse:
    return JSONResponse({"error_code": "summary_boundary_lost", "boundary_id": boundary_id}, status_code=410)


def _summary_pending() -> JSONResponse:
    return JSONResponse({"status": "pending", "pending_steps": ["summary"]}, status_code=503)


@app.get("/new_dialog/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="session-opening read; deferrable locale writes use outbox and optional_character_write",
)
async def new_dialog(
    lanlan_name: str,
    language: str | None = None,
    render_language: str | None = None,
    include_user_profile: bool = True,
    wait_summary: bool = False,
    until: Annotated[str | None, Query(max_length=128)] = None,
):
    """Assemble initial session context for a character.

    ``wait_summary``: hot-swap preparation passes True (with ``until``) so the new
    session waits for the background summary worker to finish within the reader
    timeout. Cold-start callers leave it False and read recent history straight
    from disk without waiting on background summaries.

    ``include_user_profile``: defaults to True for ordinary dialogue starts; proactive
    chat passes False so Phase 2 can fetch and revalidate both the shared dialog slice
    and rhythm slice right before dispatch without stale traits baked into ``inner_thoughts``.
    """
    started = asyncio.get_running_loop().time()
    has_explicit_language = is_supported_language_code(language)
    request_language = language if has_explicit_language else render_language
    read_options = {} if include_user_profile else {"include_user_profile": False}
    if until is not None:
        read_options["until"] = until
    lanlan_name = validate_character_name_param(lanlan_name)
    with language_context(_activate_request_language(request_language)), prompt_character(lanlan_name):
        if wait_summary:
            if has_explicit_language:
                # A later cold start can persist its preference while we wait.
                read_options["locale_admission"] = _capture_dialog_locale_admission(lanlan_name)
            # Lock acquisition, recovery and the shared worker all draw
            # from the same request budget. Join only after releasing the lock.
            budget = asyncio.timeout_at(started + review._SUMMARY_READER_TIMEOUT_S)
            read_options["settle_deadline"] = budget.when()
            try:
                async with budget:
                    if until:
                        outcome = await _resume_hot_summary(lanlan_name, until)
                        if outcome == "lost":
                            return _summary_boundary_lost(until)
                        if outcome == "pending":
                            return _summary_pending()
                    if await review.wait_for_background_summary(lanlan_name) == "pending":
                        return _summary_pending()
            except TimeoutError:
                if not budget.expired():
                    raise
                return _summary_pending()
        return await _new_dialog(
            lanlan_name,
            language,
            render_language,
            **read_options,
        )


async def _run_locale_write(name: str, write, *args, order: int):
    """Let release drain the actual worker even if its caller goes away."""
    if not review.is_character_periodic_write_admitted(name):
        return False, None

    def checked_write():
        if not review.is_character_periodic_write_admitted(name):
            return False, None
        return True, write(name, *args, order=order)

    identity = _locale_identity(name)

    async def run():
        with runtime._optional_character_write(name) as admitted:
            if not admitted or identity != _locale_identity(name):
                return False, None
            return await await_retirement(asyncio.to_thread(checked_write))

    # Post-turn cancellation must return promptly. The bounded request drain
    # owns the remaining wait, not the cancelled outbox task.
    task = asyncio.create_task(run())
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        runtime._track_background_task(task)
        raise


async def _write_new_dialog_locale(
    character_name: str,
    language: str,
    generation: int | None,
    *,
    locale_admission_order: int,
) -> bool:
    """Return False if publication prevents persisting the selection."""
    identity = _locale_identity(character_name)
    admitted, locale_order = await _run_locale_write(
        character_name,
        locale_state.reserve_character_prompt_locale_order,
        order=locale_admission_order,
    )
    if not admitted or identity != _locale_identity(character_name):
        return False
    if (
        generation is not None
        and _new_dialog_locale_generations.get(character_name) != generation
    ):
        return True
    admitted, _ = await _run_locale_write(
        character_name,
        locale_state.record_character_prompt_locale,
        language,
        order=locale_order,
    )
    return admitted


async def _retry_new_dialog_locale(
    character_name: str,
    language: str,
    generation: int | None,
    *,
    locale_admission_order: int,
) -> None:
    """Retry transient fences; let permanent failures reach the outbox."""
    maintenance_retry_delay = 0.25
    while (
        generation is None
        or _new_dialog_locale_generations.get(character_name) == generation
    ):
        try:
            persisted = await _write_new_dialog_locale(
                character_name,
                language,
                generation,
                locale_admission_order=locale_admission_order,
            )
            if persisted is False:
                # A released name must not gain a done/attempt row. Keep the
                # durable intent pending for replay if publication rolls back.
                raise outbox_infra.OutboxDeferred
            return
        except locale_state.PromptLocaleInvalidatedError:
            await asyncio.sleep(0.25)
        except MaintenanceModeError:
            await asyncio.sleep(maintenance_retry_delay)
            maintenance_retry_delay = min(
                maintenance_retry_delay * 2,
                30.0,
            )


async def _outbox_new_dialog_locale_handler(
    character_name: str,
    payload: dict,
) -> None:
    """Replay one durable new-dialog locale intent until it is committed."""
    language = payload.get('language')
    locale_admission_order = payload.get('locale_admission_order')
    if not is_supported_language_code(language):
        raise ValueError("invalid prompt locale in outbox payload")
    if not isinstance(locale_admission_order, int) or isinstance(
        locale_admission_order,
        bool,
    ):
        raise ValueError("invalid prompt locale order in outbox payload")

    await _retry_new_dialog_locale(
        character_name,
        language,
        None,
        locale_admission_order=locale_admission_order,
    )


async def _resume_held_new_dialog_locale(name: str) -> None:
    held = _held_new_dialog_locales.get(name)
    if not held or not review.is_character_periodic_write_admitted(name):
        return
    identity, language, generation = held
    if not await review.ais_character_periodic_write_admitted(name):
        return
    if _held_new_dialog_locales.get(name) is not held:
        return
    if identity != _locale_identity(name) or generation <= _new_dialog_locale_generations.get(name, 0):
        _held_new_dialog_locales.pop(name, None)
        return
    # A second hold may interrupt the retry. Leave the selection in memory
    # until the write or a durable enqueue actually succeeds.
    try:
        persisted = await _write_new_dialog_locale(name, language, None, locale_admission_order=generation)
    except (MaintenanceModeError, locale_state.PromptLocalePersistenceError):
        if identity == _locale_identity(name) and runtime.outbox is not None:
            try:
                await _defer_new_dialog_locale(name, language, generation)
            except HTTPException:
                # A failed background enqueue must not turn a later read into
                # a 503. The in-memory intent remains available for retry.
                return
    else:
        if persisted and identity == _locale_identity(name):
            _promote_new_dialog_locale_generation(name, generation)


async def _defer_new_dialog_locale(character_name: str, language: str, generation: int) -> bool:
    """Enqueue a retry only while the original character may still accept writes."""
    payload = {
        'language': language,
        'locale_admission_order': generation,
        'generation': generation,
    }
    identity = _locale_identity(character_name)
    async with outbox_infra._outbox_enqueue(character_name):
        with runtime._optional_character_write(character_name) as admitted:
            if not admitted or identity != _locale_identity(character_name):
                return False
            try:
                op_id = await await_retirement(
                    runtime.outbox.aappend_pending(character_name, OP_PERSIST_PROMPT_LOCALE, payload)
                )
            except Exception as outbox_exc:
                logger.error(
                    "[PromptLocale] %s: durable locale retry registration failed; "
                    "rejecting new-dialog admission: %s",
                    character_name,
                    outbox_exc,
                )
                raise HTTPException(
                    status_code=503,
                    detail="Prompt locale persistence is unavailable",
                ) from outbox_exc
            _promote_new_dialog_locale_generation(character_name, generation)
            # This retry outlives /new_dialog and must be tracked through release.
            outbox_infra._spawn_outbox_op(
                character_name,
                op_id,
                _run_durable_new_dialog_locale_retry(
                    character_name,
                    language,
                    generation,
                    locale_admission_order=generation,
                    op_id=op_id,
                ),
            )
            return True


async def _run_durable_new_dialog_locale_retry(
    character_name: str,
    language: str,
    generation: int,
    *,
    locale_admission_order: int,
    op_id: str,
) -> None:
    """Run a newly queued locale intent through generic outbox liveness."""
    payload = {
        'language': language,
        'locale_admission_order': locale_admission_order,
        'generation': generation,
    }
    await outbox_infra._run_outbox_op(
        character_name,
        {
            'op_id': op_id,
            'type': OP_PERSIST_PROMPT_LOCALE,
            'payload': payload,
        },
    )


outbox_infra.register_outbox_handler(
    OP_PERSIST_PROMPT_LOCALE,
    _outbox_new_dialog_locale_handler,
)


async def _arender_behavior_notes(name: str, lang: str) -> str:
    """The behavior-note block, under the user's "natural expression" switch.

    A read of one small file; nothing is computed on the session-start path, and
    a failure costs only this block.
    """
    from memory.behavior_notes import get_behavior_note_store
    from utils.slop_filter import is_slop_filter_enabled

    try:
        if not await asyncio.to_thread(is_slop_filter_enabled):
            return ""
        return await get_behavior_note_store().aprompt_block(name, lang)
    except Exception as e:
        logger.warning(f"[BehaviorNotes] {name}: 提醒注入跳过: {type(e).__name__}")
        return ""


async def _new_dialog(
    character_name: str,
    language: str | None = None,
    render_language: str | None = None,
    *,
    include_user_profile: bool = True,
    until: str | None = None,
    locale_admission: _DialogLocaleAdmission | None = None,
    settle_deadline: float | None = None,
):
    character_name = validate_character_name_param(character_name)
    if not is_supported_language_code(language):
        locale_admission = None
    elif locale_admission is None:
        locale_admission = _capture_dialog_locale_admission(character_name)
    elif locale_admission.identity != _locale_identity(character_name):
        return _summary_boundary_lost(until) if until else PlainTextResponse("")

    from .long_term_sync import consume_for_name
    await consume_for_name(character_name)
    gates._touch_activity()

    # Check whether character exists in configuration.
    try:
        config = runtime._config_manager
        if until:
            # Only the runtime roster can invalidate a boundary, never a seed or default.
            character_data = await config.aload_characters(
                character_json_path=str(config.get_runtime_config_path("characters.json")),
                require_authoritative=True,
                allow_missing_default=False,
            )
        else:
            character_data = await config.aload_characters()
        roster = character_data.get("猫娘")
        if not isinstance(roster, dict):
            return _summary_pending() if until else PlainTextResponse("")
        if character_name not in roster:
            logger.warning(f"角色 '{character_name}' 不在配置中，返回空上下文")
            return _summary_boundary_lost(until) if until else PlainTextResponse("")
    except Exception as e:
        logger.error(f"检查角色配置失败: {e}")
        return _summary_pending() if until else PlainTextResponse("")

    if locale_admission is None:
        # A dialog may arrive before the scheduled rollback replay runs.
        await _resume_held_new_dialog_locale(character_name)
        # This session speaks its request (UI) language; the habitual-phrase
        # miner follows it. Noted in memory only, never persisted.
        habitual_phrase_loop.note_session_render_language(character_name, render_language)
        try:
            durable_language = await asyncio.to_thread(
                locale_state.get_character_prompt_locale,
                character_name,
            )
        except locale_state.PromptLocalePersistenceError:
            logger.warning(
                "[PromptLocale] %s: durable locale unreadable for new-dialog; "
                "using the request render locale",
                character_name,
            )
            durable_language = None
        language = (
            durable_language
            if is_supported_language_code(durable_language)
            else render_language
        )

    else:
        identity, captured_order = locale_admission
        locale_admission_order = await asyncio.to_thread(
            locale_state.rebase_character_prompt_locale_order,
            character_name,
            captured_order,
        )
        # The durable retry generation is the admission order itself.  This
        # prevents a slower, older validation from superseding a newer request
        # merely because it reached persistence later.
        generation = locale_admission_order
        if identity != _locale_identity(character_name):
            return _summary_boundary_lost(until) if until else PlainTextResponse("")
        try:
            persisted = await _write_new_dialog_locale(
                character_name,
                language,
                None,
                locale_admission_order=locale_admission_order,
            )
        except (
            MaintenanceModeError,
            locale_state.PromptLocalePersistenceError,
        ) as exc:
            # /new_dialog is a read path. The request-scoped language context is
            # already active, so a cloud snapshot should only defer the durable
            # locale hint instead of preventing a new conversation from opening.
            logger.info(
                "[PromptLocale] %s: new-dialog locale persistence deferred: %s",
                character_name,
                exc,
            )
            if identity != _locale_identity(character_name):
                return _summary_boundary_lost(until) if until else PlainTextResponse("")
            persisted = await _defer_new_dialog_locale(character_name, language, generation)
        else:
            if persisted is not False and identity == _locale_identity(character_name):
                _promote_new_dialog_locale_generation(character_name, generation)
        if persisted is False and identity == _locale_identity(character_name):
            previous = _held_new_dialog_locales.get(character_name)
            if generation > _new_dialog_locale_generations.get(character_name, 0) and (
                previous is None or generation > previous.generation
            ):
                _held_new_dialog_locales[character_name] = _HeldLocale(identity, language, generation)
                # The release may already have rolled back while a worker exited.
                await _resume_held_new_dialog_locale(character_name)

    # Count valid characters only: QPS observation evaluates C+ cache decisions; invalid requests offer
    # no cacheable opportunities and pollute per_char distribution.
    _new_dialog_qps_counter[character_name] = _new_dialog_qps_counter.get(character_name, 0) + 1

    # Retain settle_lock: serialize against in-flight settlement writes/indices
    # and background memo merges, ensuring consistent reads.
    # Review does not hold this lock; persistence atomically replaces whole references plus fingerprint patch,
    # without racing these reads. Phase C makes review a background task concurrent with settlement;
    # /new_dialog no longer cancels running reviews (old cancellation was Phase A
    # residue, making reviews almost never finish in active sessions).
    async with AsyncExitStack() as stack:
        # A writer may have taken the lock after the summary finished.
        # Bound acquisition only. Once admitted, validate and render the same snapshot.
        if settle_deadline is not None and asyncio.get_running_loop().time() >= settle_deadline:
            return _summary_pending()
        budget = asyncio.timeout_at(settle_deadline)
        try:
            async with budget:
                await stack.enter_async_context(runtime._hold_settle_lock_reporting_stalls(character_name, "/new_dialog"))
        except TimeoutError:
            if not budget.expired():
                raise
            return _summary_pending()

        # Regex removes all bracket types and contents (including [], (), {}, <>, 【】, （）, etc.).
        brackets_pattern = re.compile(r'(\[.*?\]|\(.*?\)|（.*?）|【.*?】|\{.*?\}|<.*?>)')
        master_name, _, _, _, name_mapping, _, _, _, _ = await runtime._config_manager.aget_character_data()
        name_mapping['ai'] = character_name
        _lang = _normalize_memory_prompt_lang(_activate_request_language(language))

        # ── [Static prefix] Persona long-term memory (rarely changes → maximize prefix cache) ──
        # Without explicit request language, outer context still uses process fallback. Durable locale
        # is read after entry, so reenter context before nested renderers that may read
        # global language; explicit _lang still serves table-driven strings in this function.
        with language_context(_activate_request_language(language)), prompt_character(character_name):
            # Pinned important facts (their own section, ahead of the persona
            # sections; private chat only, no scoped renderer reads them) and
            # persona + pending/confirmed reflections (labeled sections).
            # Shared with weekly introspection, which must review exactly
            # this block. Read on every call, so a session start or a hot-swap
            # prompt rebuild picks up entries admitted since the previous one.
            from memory.introspection import arender_injected_memory
            result = _loc(PERSONA_HEADER, _lang).format(name=character_name)
            with guard_render_writes(runtime._optional_character_write):
                injected = await arender_injected_memory(
                    runtime.persona_manager, runtime.reflection_engine, character_name,
                    pinned_fact_store=runtime.pinned_fact_store, lang=_lang,
                )
        result += injected.pinned_prefix
        user_profile_store = getattr(runtime, "user_profile_store", None)
        if include_user_profile and user_profile_store is not None:
            try:
                shared_profile_block = await user_profile_store.arender_for_dialog(
                    _lang, character_name=character_name,
                )
                if shared_profile_block:
                    result += shared_profile_block + "\n\n"
            except Exception as e:
                logger.debug(f"[MemoryServer] {character_name}: 共享用户画像渲染跳过: {type(e).__name__}")
        if injected.persona:
            result += injected.persona
        else:
            # Compatibility fallback: old settings (natural-language format).
            # get_settings uses open() + json.load(); offload to avoid blocking (cold fallback, but multi-file IO when triggered).
            legacy_settings = await asyncio.to_thread(runtime.settings_manager.get_settings, character_name)
            result += (
                _format_legacy_settings_as_text(
                    legacy_settings,
                    character_name,
                    _lang,
                )
                + "\n"
            )

        # ── [Dynamic section] Inner thoughts (changes each time) ──
        result += _loc(INNER_THOUGHTS_HEADER, _lang).format(name=character_name)
        result += _loc(INNER_THOUGHTS_DYNAMIC, _lang).format(
            name=character_name,
            time=get_timestamp(),
        )

        if until or settle_deadline is not None:
            # A hot swap waits on the recent file even without a boundary.
            # Account for time already spent waiting for the summary and rendering.
            remaining = None
            if settle_deadline is not None:
                remaining = settle_deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    return _summary_pending()
            try:
                recent_history = await runtime.recent_history_manager.aget_recent_history(
                    character_name, require_readable=bool(until), lock_timeout=remaining,
                )
                if until:
                    # A worker may have trimmed the boundary. Validate the exact view we render.
                    recent_history = _recent_history_until(recent_history, until, character_name)
            except RecentSummaryBoundaryLostError:
                return _summary_boundary_lost(until)
            except (OSError, MaintenanceModeError):
                return _summary_pending()
        else:
            recent_history = await runtime.recent_history_manager.aget_recent_history(character_name)
        recent_history = _screen_guarded_recent_history(recent_history)
        rendered_history = await asyncio.to_thread(lambda: list(_iter_theater_rendered_history(
            recent_history, lang=_lang, name=character_name, master=master_name,
        )))
        for i, capsule_text in rendered_history:
            if capsule_text is not None:
                result += capsule_text + "\n"
                continue
            texts = _recent_text_parts(i.content)
            if not texts or i.type not in name_mapping:
                continue
            if is_avatar_action_note(i):
                # The connector wraps the entire action in brackets. Keep the
                # action while applying the usual filtering to its contents.
                texts = [t[1:-1] if t.startswith("[") and t.endswith("]") else t for t in texts]
            cleaned_content = "\n".join(brackets_pattern.sub('', text).strip() for text in texts)
            result += f"{name_mapping[i.type]} | {cleaned_content}\n"

        # ── Time since last chat hint (last, immediately before CONTEXT_SUMMARY_READY) ──
        try:
            from datetime import datetime as _dt
            last_time = await runtime.time_manager.aget_last_conversation_time(character_name)
            if last_time:
                gap = _dt.now() - last_time
                gap_seconds = gap.total_seconds()
                if gap_seconds >= 1800:  # Show only after ≥ 30 minutes.
                    elapsed = _format_elapsed(_lang, gap_seconds)

                    if gap_seconds >= 18000:  # ≥ 5 hours: current time + interval + long-absence hint.
                        now_str = _dt.now().strftime("%Y-%m-%d %H:%M")
                        result += _loc(CHAT_GAP_CURRENT_TIME, _lang).format(now=now_str)
                        result += _loc(CHAT_GAP_NOTICE, _lang).format(master=master_name, elapsed=elapsed)
                        result += _loc(CHAT_GAP_LONG_HINT, _lang).format(name=character_name, master=master_name) + "\n"
                    else:
                        result += _loc(CHAT_GAP_NOTICE, _lang).format(master=master_name, elapsed=elapsed) + "\n"
        except Exception as e:
            logger.warning(f"计算聊天间隔失败: {e}")

        # ── Festival/holiday context (always injected, independent of consumption) ──
        try:
            from utils.holiday_cache import get_holiday_context_line
            holiday_name = get_holiday_context_line(_lang)
            if holiday_name:
                result += _loc(CHAT_HOLIDAY_CONTEXT, _lang).format(holiday=holiday_name)
        except Exception as e:
            logger.debug(f"Holiday context injection skipped: {e}")

        # Reminders from the weekly behavior review. In this text rather than the
        # session prompt so that every way she starts talking reads them: a session
        # start, a hot swap and voice as well as proactive chat. Last, after the
        # conversation: measured on real reopenings, the same note placed before
        # the history barely changed anything, since the history right after it
        # shows her doing the very thing and she follows that instead.
        result += await _arender_behavior_notes(character_name, _lang)

        return PlainTextResponse(result)


@app.get("/last_conversation_gap/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="read-only time-index gap query; no character-file writes",
)
async def last_conversation_gap(lanlan_name: str):
    """Return the seconds elapsed since the last conversation, for the main server to decide whether to trigger proactive chat."""
    lanlan_name = validate_character_name_param(lanlan_name)
    try:
        last_time = await runtime.time_manager.aget_last_conversation_time(lanlan_name)
        if last_time is None:
            return {"gap_seconds": -1}
        gap = (datetime.now() - last_time).total_seconds()
        return {"gap_seconds": gap}
    except Exception as e:
        logger.exception(f"查询对话间隔失败: {e}")
        return JSONResponse({"gap_seconds": -1, "error": "server_error"}, status_code=500)


from .browser_routes import (  # noqa: F401, E402
    _BrowserPersonaEditRequest,
    _BrowserPersonaFlagsRequest,
    _BrowserPersonaArchiveRequest,
    _BrowserPersonaRestoreRequest,
    _BrowserCorrectionResolveRequest,
    _BrowserReflectionReviewRequest,
    _BrowserFactEditRequest,
    _BrowserFactArchiveRequest,
    _BrowserDuplicateMergeRequest,
    _BrowserDirectiveRequest,
    _BrowserImprintNoteRequest,
    _BrowserSearchRequest,
    browser_memory_overview,
    browser_generate_imprint_note,
    browser_search_memory,
    _queue_long_term_capture,
    browser_edit_persona,
    browser_set_persona_flags,
    browser_archive_persona,
    browser_restore_persona_version,
    browser_resolve_correction,
    browser_review_reflection,
    browser_edit_fact,
    browser_archive_fact,
    browser_merge_duplicate,
    browser_add_directive,
    browser_remove_directive,
    _BrowserStarMapLabelRequest,
    _BrowserRelatedMemoriesRequest,
    browser_memory_star_map,
    browser_label_star_map_clusters,
    browser_memory_lineage,
    browser_related_memories,
    _BrowserSnapshotCreateRequest,
    _BrowserSnapshotIdRequest,
    _BrowserDeepConflictRequest,
    browser_list_snapshots,
    browser_create_snapshot,
    browser_restore_snapshot,
    browser_delete_snapshot,
    browser_export_memory_zip,
    browser_full_lineage_graph,
    browser_deep_conflict_check,
)
