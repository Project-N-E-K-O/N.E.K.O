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

"""Thin FastAPI router and compatibility facade for the public visit persona.

Domain logic (deterministic privacy rules, UID-keyed JSON store, bounded LLM
generation & scanning, background regeneration, admission gate, and edit/confirm
workflows) lives in ``services/visit/persona.py``.

This module owns:

* FastAPI route handlers (``GET /persona``, ``PUT /persona``,
  ``POST /persona/regenerate``) and local-origin / JSON body guards;
* registering ``main_logic.visit.sanitize``, ``main_logic.visit.subjects.path_lock``,
  and ``main_logic.visit.local_chars`` into ``services.visit.host`` via
  late-binding wrappers;
* forwarding module-level monkeypatch surfaces (``PERSONA_CARD_MAX_TOKENS``,
  ``_PRIVATE_SECTIONS_MAX``, ``persona_privacy_check``, ``persona_gate``,
  and identity-shared ``_hooks`` / ``_jobs`` / ``VisitPersonaStore``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Sequence
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from config.visit_settings import VISIT_LLM_TIMEOUT_S, VISIT_PERSONA_MAX_TOKENS  # noqa: F401
from main_logic.visit import local_chars
from main_logic.visit.sanitize import find_peer_ngram, fold_text, redact_outbound, strip_control_chars
from main_logic.visit.subjects import path_lock
from main_routers.system_router._shared import _read_json_object
from main_routers.visit_router import llm as visit_llm  # noqa: F401
from main_routers.visit_router.local_context import (  # noqa: F401
    CharacterContext,
    load_character_context,
    prompt_lang,
)
from main_routers.visit_router.local_guard import http_denied
from services.visit import host as _host
from services.visit import persona as _svc
from services.visit.persona import (  # noqa: F401
    CHARACTER_UID_RE,
    PERSONA_FIELDS,
    PERSONA_SCAN_MAX_TOKENS,
    PERSONA_STATES,
    PersonaActionResult,
    PersonaGate,
    PersonaHooks,
    PersonaLLM,
    PersonaResult,
    PersonaUnavailable,
    PrivacyHit,
    VisitPersonaStore,
    _GATE_ATTEMPTS,
    _PERSONA_LOCKS,
    _SECTION_CHUNK_OVERLAP,
    _SECTION_MAX_CHARS,
    _TOKEN_MIN_CHARS,
    _VERSIONED_FIELDS,
    _clean_persona_text,
    _default_config_dir,
    _errors,
    _hooks,
    _jobs,
    _note_write,
    _parse_scan,
    _reset_for_tests,
    _scanned_sections,
    _section_chunks,
    _squash,
    _valid_doc,
    _view,
    _write_versions,
    card_hash,
    configure_persona,
    extract_sensitive_tokens,
    is_generating,
    logger,
    persona_lock,
    persona_state,
    persona_version,
    phone_digits,
    retire_persona,
    rule_private_sections,
    sensitive_token_hits,
    split_card_sections,
    store,
)
from utils.tokenize import count_tokens, truncate_to_tokens  # noqa: F401

router = APIRouter()

# Module-level monkeypatch targets forwarded late into ``services.visit.persona``.
PERSONA_CARD_MAX_TOKENS = _svc.PERSONA_CARD_MAX_TOKENS
_PRIVATE_SECTIONS_MAX = _svc._PRIVATE_SECTIONS_MAX


def persona_privacy_check(
    card: str | None, text: str, family_names: Iterable[str], scanned_sections: Iterable[str],
) -> list[PrivacyHit]:
    """Both automatic checks of a (redacted) persona against its card; empty = clean."""
    return _svc.persona_privacy_check(card, text, family_names, scanned_sections)


def _merge_sections(*groups: Iterable[str]) -> tuple[list[str], bool]:
    """Deduplicated sections, capped at this module's late-bound ``_PRIVATE_SECTIONS_MAX``."""
    return _svc._merge_sections(*groups, max_sections=_PRIVATE_SECTIONS_MAX)


def _private_section_list(
    card: str | None, family_names: Sequence[str], scanned: Iterable[str] = (),
) -> tuple[list[str], bool]:
    """The persisted private-section list: rule sections plus scanned ones (CPU-bound)."""
    return _svc._private_section_list(card, family_names, scanned, max_sections=_PRIVATE_SECTIONS_MAX)


async def generate_visit_persona(
    card: str | None,
    lang: str | None,
    *,
    family_names: Sequence[str],
    llm: PersonaLLM,
    scan_llm: PersonaLLM,
    now: float | None = None,
) -> PersonaResult:
    """Generate, clean and check a public persona from ``card`` (not saved here)."""
    return await _svc.generate_visit_persona(
        card,
        lang,
        family_names=family_names,
        llm=llm,
        scan_llm=scan_llm,
        now=now,
        card_max_tokens=PERSONA_CARD_MAX_TOKENS,
        private_sections_max=_PRIVATE_SECTIONS_MAX,
        privacy_check_fn=persona_privacy_check,
    )


def start_regeneration(name: str, character_uid: str) -> asyncio.Task | None:
    """Start a background regeneration; None when one is already running for this character."""
    return _svc.start_regeneration(
        name,
        character_uid,
        card_max_tokens_fn=lambda: PERSONA_CARD_MAX_TOKENS,
        private_sections_max_fn=lambda: _PRIVATE_SECTIONS_MAX,
        privacy_check_fn_getter=lambda: persona_privacy_check,
    )


async def persona_gate(name: str) -> PersonaGate:
    """Whether ``name`` may start or join a visit with its persona (call before reserving a room)."""
    return await _svc.persona_gate(name, start_regeneration_fn=start_regeneration)


def _error(status: int, code: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"ok": False, "code": code, **extra}, status_code=status)


@router.get("/persona")
async def get_persona(request: Request, catgirl: str = ""):
    """The visit persona of ``catgirl`` and its review state (read-only, no scan)."""
    denied = http_denied(request)
    if denied is not None:
        return denied
    result = await _svc.get_persona_view(catgirl)
    return JSONResponse(result.body, status_code=result.status)


@router.put("/persona")
async def put_persona(request: Request, catgirl: str = ""):
    """Confirm the persona (``reviewed:true``), optionally replacing its text by hand."""
    payload = await _read_json_object(request)
    denied = http_denied(request, payload)
    if denied is not None:
        return denied
    result = await _svc.confirm_or_edit_persona(
        catgirl,
        payload,
        privacy_check_fn=persona_privacy_check,
        private_sections_max=_PRIVATE_SECTIONS_MAX,
    )
    return JSONResponse(result.body, status_code=result.status)


@router.post("/persona/regenerate")
async def regenerate_persona(request: Request, catgirl: str = ""):
    """Regenerate the persona in the background (202); the result needs a new review."""
    payload = await _read_json_object(request)
    denied = http_denied(request, payload)
    if denied is not None:
        return denied
    result = await _svc.trigger_persona_regeneration(
        catgirl,
        start_regeneration_fn=start_regeneration,
    )
    return JSONResponse(result.body, status_code=result.status)


# Push host-layer capabilities down into ``services.visit.host`` via late-binding lambdas.
_host.install_visit_sanitize(
    fold_text=lambda text: fold_text(text),
    strip_control_chars=lambda text: strip_control_chars(text),
    redact_outbound=lambda text, **kw: redact_outbound(text, **kw),
    find_peer_ngram=lambda text, sections, n: find_peer_ngram(text, sections, n),
)
_host.install_visit_storage(
    path_lock=lambda path: path_lock(path),
    resolve_char_uid=lambda name: local_chars.resolve_char_uid(name),
    resolve_char_name=lambda uid: local_chars.resolve_char_name(uid),
)
if _hooks.llm is _svc._DEFAULT_LLM:
    _hooks.llm = visit_llm.one_shot_llm(max_tokens=VISIT_PERSONA_MAX_TOKENS + 200, timeout=VISIT_LLM_TIMEOUT_S)
if _hooks.scan_llm is _svc._DEFAULT_SCAN_LLM:
    _hooks.scan_llm = visit_llm.one_shot_llm(max_tokens=PERSONA_SCAN_MAX_TOKENS, timeout=VISIT_LLM_TIMEOUT_S)
