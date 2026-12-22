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
"""Shared-experience cards written by the structured channels.

Four channels know exactly what happened and write a card without a model
call, each under its own key so that writing again updates the same card:

* ``game:<game_type>:<session_id>`` -- a finished mini game (Main posts here);
* ``theater:<story_id>:<session_id>`` -- an episode the player chose to keep,
  written beside its capsule in ``/cache``;
* ``visit:<visit_id>`` -- a visit kept as a diary, written beside the diary;
* ``watch:<job>`` -- a video played in watch-together (Main posts here).

Taking something back takes its card along: a declined theater archive, a
forgotten story, a forgotten visit partner. A game round and a watched video
have no way of being taken back, in the app or here: Main can write their
cards and nothing more.

The HTTP route is for the app's own services only (loopback skips
credentials, so a page in a browser is refused by its headers).
"""

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from config.experience_settings import EXPERIENCE_CHANNEL_TEXT_MAX_CHARS
from config.prompts.prompts_memory import (
    EXPERIENCE_THEATER_ENDING,
    EXPERIENCE_THEATER_UNTITLED,
    EXPERIENCE_VISIT_TITLE,
    get_experience_wording,
)
from config.visit_settings import VISIT_MEMORY_PLATFORM
from memory.experiences import ExperienceStoreUnreadable
from memory.message_sources import is_theater_episode_summary, theater_memory_episode_key
from memory.scopes import SUBJECT_GROUP_CHAT, SUBJECT_PARTICIPANT
from utils.cloudsave_runtime import MaintenanceModeError
from utils.llm_client import message_metadata

from . import runtime
from ._shared import logger, validate_character_name_param
from .lifecycle_gate import CharacterWriteMode, character_write_policy
from .runtime import app

# Kinds Main/Host may write through the route; theater and visit cards are written
# only inside this server, next to the memory they belong to.
_ROUTE_KINDS = ("video", "game", "media", "activity", "channel")
_ROUTE_SOURCES = ("game_archive", "watch_together", "channel_digest")
_KEY_PATTERN = r"^(game|watch|channel):[^\s\x00-\x1f]{1,300}$"


class ExperienceUpsertRequest(BaseModel):
    key: str = Field(pattern=_KEY_PATTERN)
    kind: str = Field(pattern="^(" + "|".join(_ROUTE_KINDS) + ")$")
    source: str = Field(pattern="^(" + "|".join(_ROUTE_SOURCES) + ")$")
    title: str = Field(min_length=1, max_length=EXPERIENCE_CHANNEL_TEXT_MAX_CHARS)
    status: str = Field(default="completed", pattern="^(ongoing|completed)$")
    progress: str = Field(default="", max_length=EXPERIENCE_CHANNEL_TEXT_MAX_CHARS)
    summary: str = Field(default="", max_length=EXPERIENCE_CHANNEL_TEXT_MAX_CHARS)
    outcome: str = Field(default="", max_length=EXPERIENCE_CHANNEL_TEXT_MAX_CHARS)
    event_start_at: str | None = Field(default=None, max_length=64)
    event_end_at: str | None = Field(default=None, max_length=64)
    # Subject keys whose scoped forget must also erase this card (required for kind="channel").
    forget_keys: list[str] = Field(default_factory=list, max_length=8)
    # Who is writing and the how-manieth write of theirs this is (both or neither).
    writer: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_.:-]+$")
    sequence: int | None = Field(default=None, ge=1)


def _store():
    return getattr(runtime, "experience_store", None)


def _refuse_browsers(request: Request) -> None:
    if any(header in request.headers for header in ("origin", "referer", "sec-fetch-site")):
        raise HTTPException(status_code=403, detail={"ok": False, "reason": "untrusted_origin"})


def _iso_or_none(value: object) -> str | None:
    """``value`` when it parses as an ISO time, as naive local time; else None."""
    from datetime import datetime

    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.isoformat()


@app.post("/internal/memory/{lanlan_name}/experiences/upsert")
@character_write_policy(CharacterWriteMode.PATH)
async def upsert_experience(request: Request, lanlan_name: str, req: ExperienceUpsertRequest):
    """Write the card of one game, watch-together, or channel-digest event; the same key updates the same card."""
    _refuse_browsers(request)
    lanlan_name = validate_character_name_param(lanlan_name)
    is_channel_req = req.kind == "channel" or req.source == "channel_digest" or req.key.startswith("channel:")
    if is_channel_req and not (
        req.kind == "channel" and req.source == "channel_digest" and req.key.startswith("channel:")
    ):
        raise HTTPException(
            status_code=422,
            detail="channel experiences require kind='channel', source='channel_digest', and key prefix 'channel:'",
        )
    cleaned_forget_keys = [
        item.strip() for item in (req.forget_keys or ())
        if isinstance(item, str) and 0 < len(item.strip()) <= 300
    ][:8]
    if is_channel_req and not cleaned_forget_keys:
        raise HTTPException(status_code=422, detail="channel experiences require at least one forget_key")
    store = _store()
    if store is None:
        raise HTTPException(status_code=503, detail="memory_server not fully initialized")
    try:
        outcome, card_id = await store.aupsert_keyed(
            lanlan_name, req.key, kind=req.kind, source=req.source, title=req.title,
            status=req.status, progress=req.progress, summary=req.summary, outcome=req.outcome,
            event_start_at=_iso_or_none(req.event_start_at),
            event_end_at=_iso_or_none(req.event_end_at),
            forget_keys=cleaned_forget_keys,
            order=(req.writer, req.sequence) if req.writer and req.sequence else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (ExperienceStoreUnreadable, MaintenanceModeError, OSError) as exc:
        logger.warning(f"[Experiences] {lanlan_name}: upsert not written: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="experience not written; retry later") from exc
    return {"ok": True, "result": outcome, "id": card_id}


# ── theater ────────────────────────────────────────────────────────────


def theater_experience_key(story_id: str, session_id: str) -> str:
    return f"theater:{story_id}:{session_id}"


async def record_theater_experience(character_name: str, capsule, language: str | None) -> None:
    """Write the card of a theater episode whose capsule was just stored.

    Called by ``/cache`` under the settle lock, after the capsule and its
    time index were committed. A write the player took back never gets
    here: ``upsert_theater_episode`` raises before anything is stored. The
    card holds only the public summary the capsule holds. Best effort: a
    failure costs the card, never the capsule.
    """
    try:
        await _write_theater_card(character_name, capsule, language)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[Experiences] {character_name}: theater card not written: {type(exc).__name__}")


async def _write_theater_card(character_name: str, capsule, language: str | None, *, replace_window: bool = False) -> None:
    """Write the card a theater capsule stands for; raises when the write fails."""
    store = _store()
    if store is None or not is_theater_episode_summary(capsule):
        return
    story_id, session_id = theater_memory_episode_key(capsule)
    if not story_id or not session_id:
        return
    metadata = message_metadata(capsule)
    title = str(metadata.get("story_title") or "").strip() or get_experience_wording(
        EXPERIENCE_THEATER_UNTITLED, language,
    )
    summary = str(metadata.get("episode_summary") or metadata.get("ending_summary") or "").strip()
    ending = str(metadata.get("ending_title") or "").strip()
    completed = str(metadata.get("episode_status") or "") == "completed"
    performed_at = _iso_or_none(metadata.get("performed_at"))
    await store.aupsert_keyed(
        character_name, theater_experience_key(story_id, session_id),
        kind="theater", source="theater", title=title,
        status="completed" if completed else "ongoing",
        summary=summary,
        outcome=get_experience_wording(EXPERIENCE_THEATER_ENDING, language).format(ending=ending) if ending else "",
        event_start_at=performed_at, event_end_at=performed_at,
        replace_window=replace_window,
    )


async def sync_theater_experience_after_retract(
    character_name: str, story_id: str, session_id: str, remaining: list, language: str | None,
) -> None:
    """Bring a session's card in line with recent memory after an archive was declined.

    Declining takes back one archived range. When an earlier capsule of the
    same session is still there (it was restored), the card goes back to
    what that capsule says, its date included; when none is left, the card
    goes too. Raises when the card could not be rewritten or removed, so
    the retraction is reported as failed and retried: a card that still
    told the declined episode would outlive the decision.
    """
    store = _store()
    if store is None:
        return
    surviving = [
        message for message in remaining
        if is_theater_episode_summary(message)
        and theater_memory_episode_key(message) == (story_id, session_id)
    ]
    if surviving:
        await _write_theater_card(character_name, surviving[-1], language, replace_window=True)
        return
    await store.aremove(character_name, keys=[theater_experience_key(story_id, session_id)])


async def remove_theater_story_experiences(character_name: str, story_id: str) -> int:
    """Erase every card of a forgotten story; raises when that could not be done."""
    store = _store()
    if store is None:
        return 0
    return await store.aremove(character_name, key_prefixes=[f"theater:{story_id}:"])


# ── visits ─────────────────────────────────────────────────────────────


def visit_experience_key(visit_id: str) -> str:
    return f"visit:{visit_id}"


async def record_visit_experience(
    character_name: str, diary_key: str, diary_text: str, forget_keys, language: str | None,
) -> None:
    """Write the card of a visit whose diary was just stored for the first time.

    ``diary_key`` is the diary's ``visit-debrief:<visit_id>``. The card is
    the diary cut to the summary cap: content the user already read and
    chose to keep. ``forget_keys`` are the visit pair's subject keys, so
    forgetting that person removes the card. A diary that arrives without
    them gets no card: Main leaves them out when the person was forgotten
    since the visit (its record of who the visit was with is wiped, or the
    forget is still running), and an untagged card could never be erased
    with that person. Best effort.
    """
    store = _store()
    visit_id = str(diary_key or "").partition(":")[2]
    text = str(diary_text or "").strip()
    if store is None or not visit_id or not text:
        return
    keys = [key for key in (forget_keys or ()) if isinstance(key, str) and 0 < len(key) <= 300][:8]
    if not keys:
        logger.info(f"[Experiences] {character_name}: visit card skipped, the diary names no one to forget it with")
        return
    try:
        outcome, _ = await store.aupsert_keyed(
            character_name, visit_experience_key(visit_id),
            kind="visit", source="visit",
            title=get_experience_wording(EXPERIENCE_VISIT_TITLE, language),
            status="completed", summary=text, forget_keys=keys,
        )
        if outcome == "fenced":
            logger.info(f"[Experiences] {character_name}: visit card skipped, its partner was just forgotten")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[Experiences] {character_name}: visit card not written: {type(exc).__name__}")


async def forget_subject_experiences(character_name: str, subjects) -> int:
    """Erase the cards tagged with any of the forgotten ``subjects``.

    Called inside the scoped-forget transaction. Both visit cards
    (``group_chat`` under the visit platform) and external channel digest cards
    (``group_chat`` or ``participant`` subjects) carry ``forget_keys`` tags.
    A card has no scope of its own and belongs to the subject's default
    scope (``subject.scope == subject.key``), so forgetting a non-default scope
    leaves the card intact. Raises when the erase could not look, which fails
    the forget for a retry.
    """
    store = _store()
    if store is None:
        return 0
    visit_prefix = f"{VISIT_MEMORY_PLATFORM}:"
    keys_set: set[str] = set()
    for subject in subjects:
        if subject.kind == SUBJECT_PARTICIPANT and str(subject.subject_id or "").startswith(visit_prefix):
            continue
        if subject.kind in (SUBJECT_GROUP_CHAT, SUBJECT_PARTICIPANT) and subject.scope == subject.key:
            keys_set.add(subject.key)
        elif (
            subject.kind == SUBJECT_PARTICIPANT
            and subject.scope != subject.key
            and (str(subject.scope or "") == "dm" or str(subject.scope or "").startswith("dm:"))
        ):
            keys_set.add(f"{subject.key}|scope={subject.scope}")
    keys = sorted(keys_set)
    if not keys:
        return 0
    return await store.aremove(character_name, forget_keys=keys)
