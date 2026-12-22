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

"""FastAPI debrief choice endpoint and bindings to the visit host.

State transitions, timers and per-visit locks have a single owner in
services.visit.debrief. Imports of the runtime, display, model and storage
adapters stay lazy to avoid initializing those subsystems at router import.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from config.visit_settings import (  # noqa: F401
    VISIT_CEREMONY_TIMEOUT_S,
    VISIT_DEBRIEF_INPUT_MAX_TOKENS,
    VISIT_DEBRIEF_MAX_TOKENS,
    VISIT_PEER_NGRAM_N,
)
from services.visit import debrief as _svc
from services.visit.debrief import (  # noqa: F401
    _already_chosen,
    _answer_preview,
    _caller_still_current,
    _cancel_timer,
    _CHIP_CHOICES,
    _choose,
    _choose_diary,
    _commit_held,
    _experience_forget_keys,
    _FINAL_CHOICES,
    _LOCAL_FAILURE_RETRY_S,
    _locks,
    _not_committing,
    _offer_chips,
    _owner_signed_in,
    _PENDING_COMMIT,
    _pin_push,
    _push_owed,
    _push_state,
    _render,
    _retry_at,
    _run_commit_locked,
    _running,
    _send,
    _show_owed_locked,
    _state_frame,
    _target,
    _timers,
    _visit_lock,
    apply_transition,
    cancel_commit_timers,
    chip_blocks,
    CHIP_CHOICES,
    chips_request_id,
    CHOICES,
    clean_summary,
    commit_failed_frame,
    committing_frame,
    DEBRIEF_ACTION,
    failed_blocks,
    failed_request_id,
    logger,
    owed_block,
    owed_request_id,
    pending_commit_retries,
    preview_blocks,
    preview_request_id,
    render_chips,
    reread_for_delivery,
    resume_diary_commit,
    run_commit,
    run_debrief,
    schedule_commit_retry,
    settled_after_delivery,
    show_chips,
    show_owed,
    unconfirmed_of,
    written_of,
)

router = APIRouter()

_STATE_WRITE_MAX_S = 5.0
"""Bound of the ``debrief_chip_pending`` state write (a stalled disk must not hold the exit flow)."""
_DIARY_LLM_MAX_TOKENS = 900
"""Output budget of the diary call: the entry (``VISIT_DIARY_MAX_TOKENS``) plus up to three facts and the JSON."""

_now = time.time
"""Wall clock of the retry schedule (``debrief_retry.next_at`` survives restarts); tests replace it."""

_sleep = asyncio.sleep
"""Sleep of the retry timers; tests replace it."""


def t(key: str, lang: Optional[str]) -> str:
    """``visit.debrief.<key>`` from ``static/locales`` in ``lang`` (the page renders it verbatim)."""
    from main_logic.core._shared import get_locale_text

    dotted = f"visit.debrief.{key}"
    return get_locale_text(lang, dotted, dotted)


async def _visit_owner(visit_id: str) -> Optional[str]:
    """``state.json`` ``own_uid`` of ``visit_id`` (None when unreadable: fail closed)."""
    from main_logic.visit.spool import VisitSpool
    from main_routers.visit_router import runtime

    try:
        state = await VisitSpool(runtime.runtime_deps().config_dir(), visit_id).read_state()
    except Exception as exc:  # noqa: BLE001
        logger.debug("visit %s: state unreadable: %s", visit_id[:6], type(exc).__name__)
        return None
    owner = (state or {}).get("own_uid")
    return owner if isinstance(owner, str) and owner else None


async def build_debrief_record(lines: list[dict], lang: Optional[str]) -> str:
    """The record block of the summary turn (newest lines first within the token budget)."""
    from main_logic.visit.memory_commit import record_block_within_budget

    if not lines:
        return ""
    return await asyncio.to_thread(record_block_within_budget, lines, lang, VISIT_DEBRIEF_INPUT_MAX_TOKENS)


def _spool(visit_id: str):
    from main_logic.visit.spool import VisitSpool
    from main_routers.visit_router import runtime

    return VisitSpool(runtime.runtime_deps().config_dir(), visit_id)


def _host(own_char: str):
    from main_routers.visit_router.host_port import ManagerHost

    return ManagerHost.for_character(own_char)


def _lang() -> str:
    from main_routers.visit_router.local_context import prompt_lang

    return prompt_lang()


async def _own_char(state: Mapping[str, Any]) -> Optional[str]:
    from main_logic.visit import local_chars

    # Resolve current names by uid, following renames; deleted characters yield None.
    return await local_chars.resolve_char_name(state["own_char_uid"])


def _hold_lifecycle(character_uids):
    """Rename / delete of these characters answer 400 while held (``runtime.hold_character_lifecycle``)."""
    from main_routers.visit_router import runtime

    return runtime.hold_character_lifecycle(character_uids)


def _diary_llm():
    from config.visit_settings import VISIT_LLM_TIMEOUT_S
    from main_routers.visit_router.llm import one_shot_llm

    return one_shot_llm(max_tokens=_DIARY_LLM_MAX_TOKENS, timeout=VISIT_LLM_TIMEOUT_S)


async def _family_names() -> tuple[str, ...]:
    from main_routers.visit_router.background import _family_names as family_names

    return await family_names()


async def _own_uid() -> Optional[str]:
    from main_routers.visit_router.accounts import own_visit_uid

    return await own_visit_uid()


def _hold_account():
    from main_routers.visit_router import runtime

    return runtime.hold_account_for_push()


def _digestable(state: Mapping[str, Any]) -> bool:
    from main_logic.visit.spool import is_digestable

    return is_digestable(state)


def _writers():
    from main_logic.visit import debrief_writers

    return debrief_writers


async def _forget_in_progress(own_char_uid: str, peer_uid: str, own_uid: str) -> bool:
    from main_logic.visit.memory_bridge import forget_in_progress
    from main_routers.visit_router import runtime

    return await forget_in_progress(
        runtime.runtime_deps().config_dir(), own_char_uid, peer_uid, own_uid=own_uid,
    )


def _subject_key(pair_id: str) -> str:
    from main_logic.visit.forget import subject_key
    from main_logic.visit.subjects import group_chat_subject

    return subject_key(group_chat_subject(pair_id))


def _chat_blocks_frame(blocks: list[dict], **kwargs: Any) -> dict:
    from main_routers.visit_router.display_socket import chat_blocks_frame

    return chat_blocks_frame(blocks, **kwargs)


_svc.ports.install(_svc.DebriefPorts(
    text=lambda key, lang: t(key, lang),
    state_write_timeout=lambda: _STATE_WRITE_MAX_S,
    host=lambda name: _host(name),
    lang=lambda: _lang(),
    own_uid=lambda: _own_uid(),
    visit_owner=lambda visit_id: _visit_owner(visit_id),
    own_char=lambda state: _own_char(state),
    hold_lifecycle=lambda uids: _hold_lifecycle(uids),
    hold_account=lambda: _hold_account(),
    spool=lambda visit_id: _spool(visit_id),
    digestable=lambda state: _digestable(state),
    build_record=lambda lines, lang: build_debrief_record(lines, lang),
    family_names=lambda: _family_names(),
    diary_llm=lambda: _diary_llm(),
    writers=lambda: _writers(),
    forget_in_progress=lambda cid, peer, owner: _forget_in_progress(cid, peer, owner),
    subject_key=lambda pair: _subject_key(pair),
    chat_blocks_frame=lambda blocks, **kw: _chat_blocks_frame(blocks, **kw),
    now=lambda: _now(),
    sleep=lambda delay: _sleep(delay),
    run_commit=lambda visit_id, trigger: run_commit(visit_id, trigger),
    commit_held=lambda *args: _commit_held(*args),
    send=lambda state, frame: _send(state, frame),
    caller_current=lambda state, name: _caller_still_current(state, name),
))


def _parse_choice(payload: Mapping[str, Any]) -> tuple[Optional[str], Optional[str], Optional[int],
                                                        Optional[str], Optional[str]]:
    """``(visit_id, choice, seq, character_name, error code)``; ``character_name`` is the requesting page's character."""
    from main_routers.visit_router.http import _valid_name
    from utils.visit_wire import VISIT_ID_RE

    visit_id = payload.get("visit_id")
    if not isinstance(visit_id, str) or VISIT_ID_RE.fullmatch(visit_id) is None:
        return None, None, None, None, "visit_id_format"
    choice = payload.get("choice")
    if choice not in CHOICES:
        return None, None, None, None, "invalid_choice"
    seq = payload.get("seq")
    if seq is not None and (isinstance(seq, bool) or not isinstance(seq, int) or seq < 1):
        return None, None, None, None, "invalid_seq"
    character_name = payload.get("lanlan_name")
    if not _valid_name(character_name):
        # Match other visit endpoints' character-name validation: nonempty, printable, at most 128 characters.
        return None, None, None, None, "invalid_lanlan_name"
    return visit_id, choice, seq, character_name, None


@router.post("/debrief/choice")
async def debrief_choice(request: Request):
    """The user's answer to the debrief chips / preview / failure block (§4.6; state machine in §3.7.4)."""
    from main_routers.system_router._shared import _read_json_object
    from main_routers.visit_router.local_guard import http_denied

    payload = await _read_json_object(request)
    denied = http_denied(request, payload)
    if denied is not None:
        return denied
    visit_id, choice, seq, character_name, error = _parse_choice(payload)
    if error is not None:
        return JSONResponse({"ok": False, "code": error}, status_code=400)
    try:
        status, body = await _choose(visit_id, choice, seq, character_name)
    except Exception as exc:  # noqa: BLE001 - state.json access failures etc. are retryable.
        logger.warning("visit %s: debrief choice %s failed: %r", visit_id[:6], choice, exc)
        return JSONResponse({"retry": True}, status_code=503)
    return JSONResponse(body, status_code=status)
