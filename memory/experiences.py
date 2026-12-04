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

"""Shared experiences: one card per thing the user and the character did together.

A card says "we watched this show up to episode 3 and the user loved the
score": the title of a work or activity, how far they got, what they made of
it. It is neither a fact about the user nor a trait of the character, so it
lives in its own file (``memory/<character>/shared_experiences.json``) and is
read only by recall. Nothing here is ever rendered into the system prompt,
and reflection, persona and the evidence pipeline never read it.

Who writes cards:

* the recent-history compression, from an optional ``experiences`` key of the
  summary it already produces (:func:`parse_experience_ops`,
  :meth:`ExperienceStore.apply_compression`);
* four structured channels that know exactly what happened: a finished mini
  game, a theater episode the player chose to keep, a visit kept as a diary,
  a video played in watch-together (:meth:`ExperienceStore.aupsert_keyed`).
  Each has a key, and writing the same key again updates the same card.

Private chat only: cards carry no subject fields, which is what the scope
filter reads as the private corpus.

Cards past ``EXPERIENCE_MAX_ACTIVE`` move to ``experience_cold/`` shards on
this disk (the layout of :mod:`memory.archive_shards`). Cold cards are not
recalled and not part of the cloud save; they are read again only to erase
them. The directory is deliberately not registered with
:mod:`memory.cold_store`, whose kinds travel in the long-term sync snapshot.

Every write re-reads the file under a per-character lock; there is no
in-process cache to invalidate after a cloud-save restore or a reload.

Design and the cases in which an experience is lost:
``docs/design/shared-experience-memory.md``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from typing import Any, Iterable

from config.experience_settings import (
    EXPERIENCE_ACTIVE_CATALOG_MAX,
    EXPERIENCE_APPLIED_SPANS_MAX,
    EXPERIENCE_CATALOG_LINE_MAX_TOKENS,
    EXPERIENCE_CATALOG_RECENT_DAYS,
    EXPERIENCE_CHANNEL_MAX_ACTIVE,
    EXPERIENCE_DEDUP_WINDOW_DAYS,
    EXPERIENCE_ENTRY_MAX_TOKENS,
    EXPERIENCE_FORGET_FENCE_SECONDS,
    EXPERIENCE_FORGET_FENCES_MAX,
    EXPERIENCE_MAX_ACTIVE,
    EXPERIENCE_NOTES_MAX_TOKENS,
    EXPERIENCE_ONGOING_STALE_DAYS,
    EXPERIENCE_OPS_PER_COMPRESS_MAX,
    EXPERIENCE_OUTCOME_MAX_TOKENS,
    EXPERIENCE_PROGRESS_MAX_TOKENS,
    EXPERIENCE_REACTION_MAX_TOKENS,
    EXPERIENCE_SUMMARY_MAX_TOKENS,
    EXPERIENCE_TITLE_MAX_TOKENS,
)
from memory.archive_shards import _list_shard_files, append_to_shard_sync
from memory.message_sources import is_theater_memory_message
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.file_utils import atomic_write_json, read_json_tolerating_replace
from utils.llm_client import message_metadata
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")

EXPERIENCES_FILENAME = "shared_experiences.json"
EXPERIENCE_COLD_DIRNAME = "experience_cold"
EXPERIENCE_CORRUPT_FILENAME = "shared_experiences.corrupt.json"
EXPERIENCE_TIER = "experience"
SCHEMA_VERSION = 1

# What a card can be about. The first four are what a conversation may be
# summarized into; the last three are written only by their own channels.
FREE_KINDS = ("video", "game", "media", "activity")
CHANNEL_KINDS = ("theater", "visit", "channel")
KINDS = FREE_KINDS + CHANNEL_KINDS
STATUSES = ("ongoing", "completed")

SOURCE_COMPRESSION = "recent_compress"
SOURCE_LEGACY_CLEANUP = "legacy_cleanup"
SOURCE_CHANNEL_DIGEST = "channel_digest"
LEGACY_CLEANUP_KEY_PREFIX = "legacy:"

# Key of the optional list in the summary model's JSON answer.
SUMMARY_EXPERIENCES_KEY = "experiences"

_ID_RE = re.compile(r"^exp_[0-9a-z_]{6,64}$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}:[^\s\x00-\x1f]{1,400}$")
# The stamp cross_server puts in front of every reply: "[20261202 Wed 20:15] ".
_REPLY_STAMP_RE = re.compile(r"^\s*\[(\d{4})(\d{2})(\d{2}) [^\]\n]{1,16} (\d{2}):(\d{2})\]")
_FIELD_CAPS = {
    "title": EXPERIENCE_TITLE_MAX_TOKENS,
    "progress": EXPERIENCE_PROGRESS_MAX_TOKENS,
    "summary": EXPERIENCE_SUMMARY_MAX_TOKENS,
    "notes": EXPERIENCE_NOTES_MAX_TOKENS,
    "outcome": EXPERIENCE_OUTCOME_MAX_TOKENS,
    "user_reaction": EXPERIENCE_REACTION_MAX_TOKENS,
}
_VECTOR_FIELDS = ("embedding", "embedding_text_sha256", "embedding_model_id")
_SENTENCE_ENDS = "。！？!?.…~～」』）)\"'”’"


class ExperienceStoreUnreadable(RuntimeError):
    """The card file or a cold shard exists but cannot be read right now."""


# ── messages ───────────────────────────────────────────────────────────


def _message_type(message: Any) -> str:
    if isinstance(message, dict):
        return str(message.get("type") or message.get("role") or "")
    return str(getattr(message, "type", "") or "")


def _message_text(message: Any) -> str:
    if isinstance(message, dict):
        content = message.get("content")
        if content is None and isinstance(message.get("data"), dict):
            content = message["data"].get("content")
    else:
        content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


def has_user_participation(messages: Iterable[Any]) -> bool:
    """Whether the user actually said something in ``messages``.

    A stretch of the character talking to itself (proactive lines nobody
    answered) is not something the two of them went through, so it must not
    produce a card. Theater lines are a performance and do not count.
    """
    for message in messages or ():
        if is_theater_memory_message(message):
            continue
        if _message_type(message) in ("human", "user") and _message_text(message).strip():
            return True
    return False


def has_keyed_visit_diary(messages: Iterable[Any]) -> bool:
    """Whether ``messages`` hold a keyed diary/memo (``visit-debrief:*`` or ``owner-dm-memo:*``).

    Each carries its own structured experience card tagged with ``forget_keys`` so
    forgetting that person or channel erases it. A card the summary model wrote
    from its text would carry no such tag, so a span holding one is not asked
    for cards at all (periodic fact extraction skips keyed bodies for the same
    reason).
    """
    from utils.recent_file import KEYED_CACHE_KEY_RE, RECENT_IDEMPOTENCY_META_KEY

    for message in messages or ():
        key = message_metadata(message).get(RECENT_IDEMPOTENCY_META_KEY)
        if isinstance(key, str) and KEYED_CACHE_KEY_RE.fullmatch(key) is not None:
            return True
    return False


def span_fingerprint(messages: Iterable[Any]) -> str:
    """Identity of a compressed span: the same stored messages give the same value.

    Type, text and the times the message itself carries. Two spans that
    happen to read the same word for word on different days are different
    spans; the moment of compression is deliberately not part of it, or a
    replay of one span would look new.
    """
    digest = hashlib.sha256()
    for message in messages or ():
        metadata = message_metadata(message)
        proof = metadata.get("chat_original_source")
        stamps = (
            metadata.get("recent_memory_time"),
            proof.get("originalTime") if isinstance(proof, dict) else None,
        )
        digest.update(_message_type(message).encode("utf-8"))
        digest.update(b"\x1f")
        digest.update(_message_text(message).encode("utf-8"))
        for stamp in stamps:
            digest.update(b"\x1f")
            if isinstance(stamp, (str, int, float)) and not isinstance(stamp, bool):
                digest.update(str(stamp).encode("utf-8"))
        digest.update(b"\x1e")
    return digest.hexdigest()[:32]


def _epoch_to_local(value: Any) -> datetime | None:
    """A message time as naive local time: a millisecond (or second) epoch, or an ISO string with an offset."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value.isdigit():
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
            # A time without an offset says nothing about which clock wrote it.
            return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo is not None else None
        value = int(value)
    if not isinstance(value, (int, float)) or math.isnan(value):
        return None
    seconds = float(value) / 1000.0 if value > 1e11 else float(value)
    # 2001 .. 2100: anything else is not a message time.
    if not 978_307_200 <= seconds <= 4_102_444_800:
        return None
    try:
        return datetime.fromtimestamp(seconds)
    except (OverflowError, OSError, ValueError):
        return None


def message_time(message: Any) -> datetime | None:
    """When a message was said, from what the message itself carries.

    The recent-memory time and the chat-original time are stamped by the
    chat pipeline; a reply also starts with the minute it began. A spoken
    user line carries none of them.
    """
    metadata = message_metadata(message)
    proof = metadata.get("chat_original_source")
    for candidate in (
        metadata.get("recent_memory_time"),
        proof.get("originalTime") if isinstance(proof, dict) else None,
    ):
        parsed = _epoch_to_local(candidate)
        if parsed is not None:
            return parsed
    if _message_type(message) in ("ai", "assistant"):
        match = _REPLY_STAMP_RE.match(_message_text(message))
        if match is not None:
            year, month, day, hour, minute = (int(group) for group in match.groups())
            try:
                return datetime(year, month, day, hour, minute)
            except ValueError:
                return None
    return None


def span_event_window(messages: Iterable[Any], *, now: datetime | None = None) -> tuple[str, str, bool]:
    """``(event_start_at, event_end_at, approximate)`` of a compressed span.

    The earliest and latest message times found. The summary model only sees
    "speaker | text" lines and cannot date anything, so code does. With no
    dated message the moment of compression stands in and ``approximate`` is
    True: the conversation may be days older than that.
    """
    times = []
    for message in messages or ():
        if _message_type(message) not in ("human", "user", "ai", "assistant"):
            continue
        if is_theater_memory_message(message):
            continue
        found = message_time(message)
        if found is not None:
            times.append(found)
    if not times:
        stamp = (now or datetime.now()).isoformat()
        return stamp, stamp, True
    return min(times).isoformat(), max(times).isoformat(), False


# ── fields and text ────────────────────────────────────────────────────


def _whole_characters(text: str) -> str:
    """``text`` without the replacement characters a token-level cut leaves at its edge."""
    return text.replace("\ufffd", "")


def _clean_field(value: Any, name: str) -> str:
    """One line of text within the field's token cap; anything else is empty."""
    from utils.tokenize import truncate_to_tokens

    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    # A run of "=" could pass for a block delimiter once the text sits in a prompt.
    text = re.sub(r"={3,}", "=", text)
    if not text:
        return ""
    return _whole_characters(truncate_to_tokens(text, _FIELD_CAPS[name])).strip()


# A sentence with its closing marks. A full stop ends one only when something
# other than text follows it: "4.5" and "v1.2" are not two sentences.
_SENTENCE_RE = re.compile(r"(?:[^。！？!?.\n]|\.(?=\S))+[。！？!?.\n]*")


def _fold_in(base: str, addition: str) -> str | None:
    """``base`` with the sentences of ``addition`` folded in, or None when that changes nothing.

    A later summary often repeats a reaction word for word; appending it
    again would fill the field with one sentence. So the field holds a
    sentence once, and a sentence that comes in again moves to the end: said
    again after something else, it is the latest word ("liked it", "did not
    like it", "liked it" must end on "liked it"). Sentences that come in
    again in the order the field already ends with leave it as it is.
    Sentences are compared whole and for equality only (case, width and
    punctuation aside): "liked the ending" and "disliked the ending" share
    most of their characters, and a change of mind must not be taken for a
    repeat.
    """
    kept = [sentence.strip() for sentence in _SENTENCE_RE.findall(base) if normalize_title(sentence)]
    folded = [normalize_title(sentence) for sentence in kept]
    before = list(folded)
    for sentence in _SENTENCE_RE.findall(addition):
        key = normalize_title(sentence)
        if not key:
            continue
        if key in folded:
            index = folded.index(key)
            del kept[index], folded[index]
        kept.append(sentence.strip())
        folded.append(key)
    if folded == before:
        return None
    wide = _is_wide("".join(kept))
    return ("" if wide else " ").join(
        _as_sentence(sentence, wide) if position < len(kept) - 1 else sentence
        for position, sentence in enumerate(kept)
    )


def _append_field(existing: Any, addition: str, name: str) -> str:
    """``existing`` with ``addition`` folded in, keeping the start and the newest part within the cap."""
    from utils.tokenize import count_tokens, truncate_head_tail_tokens, truncate_to_tokens

    base = existing.strip() if isinstance(existing, str) else ""
    if not addition:
        return base
    cap = _FIELD_CAPS[name]
    if not base:
        # The addition may come from a field with a larger cap (a summary
        # moved into the notes).
        return _whole_characters(truncate_to_tokens(addition, cap)).strip()
    joined = _fold_in(base, addition)
    if joined is None:
        return base
    if count_tokens(joined) <= cap:
        return joined
    return _whole_characters(truncate_head_tail_tokens(joined, cap // 3, cap - cap // 3, separator="…"))


def _is_wide(text: str) -> bool:
    """Whether the text is written in Han or kana (no spaces between sentences)."""
    return any("぀" <= ch <= "ヿ" or "一" <= ch <= "鿿" for ch in text)


def _as_sentence(text: str, wide: bool) -> str:
    text = text.strip()
    if not text or text[-1] in _SENTENCE_ENDS:
        return text
    return text + ("。" if wide else ".")


def build_card_text(card: dict) -> str:
    """The one string recall searches, embeds and shows for a card.

    Title, progress in brackets, then the summary, notes, outcome and the
    user's reaction as sentences. Only punctuation is added here: what kind
    of experience it was is rendered next to it in the reader's language.
    """
    from utils.tokenize import truncate_to_tokens

    title = str(card.get("title") or "").strip()
    progress = str(card.get("progress") or "").strip()
    parts = [str(card.get(name) or "").strip() for name in ("summary", "notes", "outcome", "user_reaction")]
    parts = [part for part in parts if part]
    wide = _is_wide(title + progress + "".join(parts))
    head = title
    if progress:
        head += f"（{progress}）" if wide else f" ({progress})"
    body = ("" if wide else " ").join(_as_sentence(part, wide) for part in parts)
    if head and body:
        text = f"{head}{'：' if wide else ': '}{body}"
    else:
        text = head or body
    return _whole_characters(truncate_to_tokens(text.strip(), EXPERIENCE_ENTRY_MAX_TOKENS)).strip()


_TITLE_SIGNS = frozenset("+#")


def normalize_title(title: Any) -> str:
    """A title reduced to what makes two spellings the same work."""
    if not isinstance(title, str):
        return ""
    folded = unicodedata.normalize("NFKC", title).casefold()
    # Punctuation, spacing and symbols are how one title gets written several
    # ways. The two kept are part of a name instead: "C" is not "C++" or "C#".
    return "".join(
        ch for ch in folded
        if ch in _TITLE_SIGNS or unicodedata.category(ch)[0] not in ("P", "Z", "S", "C")
    )


def _kind_family(kind: str) -> str:
    return {"video": "screen", "media": "screen", "game": "game"}.get(kind, "any")


def _kinds_compatible(first: str, second: str) -> bool:
    """Whether two kinds may be the same card (a theater story or a visit never merges)."""
    if first in CHANNEL_KINDS or second in CHANNEL_KINDS:
        return False
    one, other = _kind_family(first), _kind_family(second)
    return one == other or "any" in (one, other)


def parse_experience_ops(raw: Any) -> list[dict]:
    """Validate the optional ``experiences`` list of a summary answer.

    Returns the usable changes, at most ``EXPERIENCE_OPS_PER_COMPRESS_MAX``.
    Anything that is not a list gives ``[]``; an item that is not an object,
    has no known ``action``, or names nothing (no usable id and no title) is
    dropped on its own. The caller keeps the summary whatever comes back: a
    malformed list only costs the cards.
    """
    if not isinstance(raw, list):
        return []
    ops: list[dict] = []
    for item in raw:
        if len(ops) >= EXPERIENCE_OPS_PER_COMPRESS_MAX:
            break
        if not isinstance(item, dict):
            continue
        action = item.get("action")
        action = action.strip().lower() if isinstance(action, str) else ""
        if action not in ("create", "update"):
            continue
        card_id = item.get("id")
        card_id = card_id.strip() if isinstance(card_id, str) else ""
        if action != "update" or _ID_RE.fullmatch(card_id) is None:
            # A create never names a card; an update whose id is not even
            # shaped like one is judged by its title like a create. (An id
            # that is well formed but names no active card is dropped when
            # the update is applied, see apply_compression.)
            card_id = ""
        fields = {name: _clean_field(item.get(name), name)
                  for name in ("title", "progress", "summary", "outcome", "user_reaction")}
        if not card_id and not fields["title"]:
            continue
        kind = item.get("kind")
        kind = kind.strip().lower() if isinstance(kind, str) else ""
        status = item.get("status")
        status = status.strip().lower() if isinstance(status, str) else ""
        ops.append({
            "action": action,
            "id": card_id,
            "kind": kind if kind in FREE_KINDS else "activity",
            "status": status if status in STATUSES else "",
            **fields,
        })
    return ops


def render_catalog_line(card: dict) -> str:
    """One catalog line: ``[id] kind/status | title | progress``."""
    from utils.prompt_fence import fence_safe
    from utils.tokenize import truncate_to_tokens

    pieces = [str(card.get("title") or "").strip()]
    progress = str(card.get("progress") or "").strip()
    if progress:
        pieces.append(progress)
    body = fence_safe(" | ".join(piece for piece in pieces if piece))
    line = f"[{card.get('id')}] {card.get('kind')}/{card.get('status')} | {body}"
    return _whole_characters(truncate_to_tokens(" ".join(line.split()), EXPERIENCE_CATALOG_LINE_MAX_TOKENS))


def recall_view(card: dict) -> dict:
    """A card as recall reads it: its own fields plus the entity its tag is rendered from."""
    view = dict(card)
    view["entity"] = f"{EXPERIENCE_TIER}_{card.get('kind') or 'activity'}"
    return view


# ── time ───────────────────────────────────────────────────────────────


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _earlier(first: Any, second: Any) -> str | None:
    one, other = _parse_iso(first), _parse_iso(second)
    if one is None or other is None:
        return first if one is not None else (second if other is not None else None)
    return first if one <= other else second


def _later(first: Any, second: Any) -> str | None:
    one, other = _parse_iso(first), _parse_iso(second)
    if one is None or other is None:
        return first if one is not None else (second if other is not None else None)
    return first if one >= other else second


# ── the store ──────────────────────────────────────────────────────────


def _empty_state() -> dict:
    return {"schema_version": SCHEMA_VERSION, "experiences": [], "applied_spans": [], "forget_fences": {}}


def _normalized_state(data: Any) -> dict | None:
    """The file content as a state, or None when it is not a card file."""
    if not isinstance(data, dict) or not isinstance(data.get("experiences"), list):
        return None
    # Unknown top-level keys are kept: a newer version may have written them.
    state = dict(data)
    state["schema_version"] = data.get("schema_version") or SCHEMA_VERSION
    state["experiences"] = [card for card in data["experiences"] if isinstance(card, dict)]
    spans = data.get("applied_spans")
    state["applied_spans"] = [span for span in spans if isinstance(span, str)] if isinstance(spans, list) else []
    fences = data.get("forget_fences")
    state["forget_fences"] = {
        key: float(stamp) for key, stamp in fences.items()
        if isinstance(key, str) and isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
    } if isinstance(fences, dict) else {}
    return state


def read_cards(path: str) -> list[dict]:
    """The cards in the file at ``path``; ``[]`` when it is missing.

    Raises :class:`ExperienceStoreUnreadable` when the file is there but
    cannot be read as a card file, so a reader can tell "no cards" from
    "could not look".
    """
    try:
        data = read_json_tolerating_replace(path)
    except FileNotFoundError:
        return []
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as exc:
        raise ExperienceStoreUnreadable(f"{EXPERIENCES_FILENAME}: {type(exc).__name__}") from exc
    state = _normalized_state(data)
    if state is None:
        raise ExperienceStoreUnreadable(f"{EXPERIENCES_FILENAME}: not a card file")
    return state["experiences"]


def cold_shard_relatives(character_dir: str) -> list[str]:
    """Paths of the cold card shards, relative to the character directory (names only, nothing read).

    For the user's own file export. Nothing that recalls, syncs or uploads
    memory may list these: cold cards stay on this disk.
    """
    folder = os.path.join(str(character_dir), EXPERIENCE_COLD_DIRNAME)
    try:
        return [f"{EXPERIENCE_COLD_DIRNAME}/{filename}" for filename, _, _ in _list_shard_files(folder)]
    except OSError:
        return []


class ExperienceStore:
    """Reads and writes one character's shared-experience cards.

    Every mutation is one critical section under a per-character lock:
    read the file, change it, write it back atomically. The methods are
    coroutines that run that section in a worker thread, so neither the
    event loop nor a caller holding the settle lock waits on the disk.
    """

    def __init__(self, config_manager=None) -> None:
        if config_manager is None:
            from utils.config_manager import get_config_manager

            config_manager = get_config_manager()
        self._config_manager = config_manager
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        # Cold-storage moves (see _move_overflow_to_cold): the characters
        # this process has moved cards for, and those whose move has not yet
        # been followed by a successful rewrite of the active file.
        self._cold_moved: set[str] = set()
        self._cold_unconfirmed: dict[str, set[str]] = {}

    # ── paths and locks ───────────────────────────────────────────

    def character_dir(self, name: str) -> str:
        return os.path.join(str(self._config_manager.memory_dir), name)

    def path(self, name: str) -> str:
        return os.path.join(self.character_dir(name), EXPERIENCES_FILENAME)

    def cold_dir(self, name: str) -> str:
        return os.path.join(self.character_dir(name), EXPERIENCE_COLD_DIRNAME)

    def _lock(self, name: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(name)
            if lock is None:
                lock = self._locks[name] = threading.Lock()
            return lock

    # ── file IO (caller holds the lock) ───────────────────────────

    def _load_for_write(self, name: str) -> dict:
        """The current state, ready to be changed and written back.

        A file that is there but is not a card file is moved aside and an
        empty state returned: leaving it in place would refuse every later
        write for good. A file that cannot be read at all right now raises,
        and nothing is written over it.
        """
        state, reason = self._read_state(name)
        if state is not None:
            return state
        if reason is None:
            return _empty_state()
        # Moving the file is a write: refused like one while the cloud save is
        # being applied or the name is fenced, so the path and its content
        # stay as they were.
        self._refuse_while_fenced(name)
        assert_cloudsave_writable(
            self._config_manager, operation="save",
            target=f"memory/{name}/{EXPERIENCES_FILENAME}",
        )
        aside = os.path.join(self.character_dir(name), EXPERIENCE_CORRUPT_FILENAME)
        try:
            os.replace(self.path(name), aside)
        except OSError as exc:
            raise ExperienceStoreUnreadable(f"{EXPERIENCES_FILENAME}: {reason}; could not move aside") from exc
        logger.warning(
            "[Experiences] %s: card file unusable (%s), moved to %s and started empty",
            name, reason, EXPERIENCE_CORRUPT_FILENAME,
        )
        return _empty_state()

    def _read_state(self, name: str) -> tuple[dict | None, str | None]:
        """``(state, None)``, ``(None, None)`` for no file, or ``(None, why)`` for a file that is not a card file.

        Raises :class:`ExperienceStoreUnreadable` when the file cannot be
        read at all right now.
        """
        try:
            data = read_json_tolerating_replace(self.path(name))
        except FileNotFoundError:
            return None, None
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
            return None, type(exc).__name__
        except OSError as exc:
            raise ExperienceStoreUnreadable(f"{EXPERIENCES_FILENAME}: {type(exc).__name__}") from exc
        state = _normalized_state(data)
        return (state, None) if state is not None else (None, "not a card file")

    def _load_for_erase(self, name: str) -> dict:
        """The current state for an erase, which must leave nothing of what it erases on disk.

        No file is an empty state. A file that is there but is not a card
        file is deleted, and the erase goes on from an empty state: it
        cannot be searched for the cards being erased, so the whole of it
        goes. Leaving it for the next write to move aside would keep every
        erase failing until then, a forget among them. A file that cannot be
        read at all right now raises: nobody looked, and nothing is deleted.
        """
        state, reason = self._read_state(name)
        if state is not None:
            return state
        if reason is not None:
            self._delete_unsearchable(name, EXPERIENCES_FILENAME)
        return _empty_state()

    def _drop_set_aside(self, name: str) -> None:
        """Delete the unusable card file an earlier write moved aside, if there is one.

        Part of every erase: that file cannot be searched for the cards
        being erased, nothing ever reads it again, and leaving it would keep
        an unerased copy on disk.
        """
        self._delete_unsearchable(name, EXPERIENCE_CORRUPT_FILENAME)

    def _delete_unsearchable(self, name: str, filename: str) -> None:
        """Delete a file of this character that an erase cannot search, if it is there."""
        path = os.path.join(self.character_dir(name), filename)
        if not os.path.lexists(path):
            return
        self._refuse_while_fenced(name)
        assert_cloudsave_writable(
            self._config_manager, operation="delete",
            target=f"memory/{name}/{filename}",
        )
        try:
            os.remove(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise ExperienceStoreUnreadable(f"{filename}: could not delete") from exc
        logger.warning("[Experiences] %s: %s deleted by an erase", name, filename)

    def _refuse_while_fenced(self, name: str) -> None:
        """Raise while a rename or delete fences this name (``utils.character_memory``).

        The same process-wide fence the other per-character stores ask
        before they write. It does not look at the disk, so it also holds
        when a directory of the same name is already there again: a write
        that belongs to the identity that used to own the name must not land
        in the directory of the one that owns it now.
        """
        from utils.character_memory import is_character_write_fenced

        if is_character_write_fenced(name):
            raise ExperienceStoreUnreadable(f"memory/{name}: writes are fenced by a rename or delete")

    def _write(self, name: str, state: dict, *, operation: str = "save", create_dir: bool = True) -> None:
        """Write the state back. ``create_dir=False`` refuses to bring a missing character directory back."""
        self._refuse_while_fenced(name)
        assert_cloudsave_writable(
            self._config_manager, operation=operation,
            target=f"memory/{name}/{EXPERIENCES_FILENAME}",
        )
        if create_dir:
            os.makedirs(self.character_dir(name), exist_ok=True)
        elif not os.path.isdir(self.character_dir(name)):
            raise FileNotFoundError(f"memory/{name}: character directory is gone")
        atomic_write_json(self.path(name), state, indent=2, ensure_ascii=False)

    # ── reads ─────────────────────────────────────────────────────

    def load_cards(self, name: str) -> list[dict]:
        """The active cards. Raises :class:`ExperienceStoreUnreadable` when the file cannot be read."""
        return read_cards(self.path(name))

    async def aload_cards(self, name: str) -> list[dict]:
        return await asyncio.to_thread(self.load_cards, name)

    def active_catalog(self, name: str, *, now: datetime | None = None) -> list[dict]:
        """The cards a compression may update by id: ongoing ones, then recently finished ones.

        An unreadable file gives no catalog rather than failing the summary.
        """
        try:
            cards = self.load_cards(name)
        except ExperienceStoreUnreadable as exc:
            logger.warning("[Experiences] %s: catalog skipped: %s", name, exc)
            return []
        now = now or datetime.now()
        horizon = now - timedelta(days=EXPERIENCE_CATALOG_RECENT_DAYS)

        def updated(card: dict) -> datetime:
            return _parse_iso(card.get("updated_at")) or datetime.min

        eligible = [
            card for card in cards
            if _ID_RE.fullmatch(str(card.get("id") or "")) is not None and str(card.get("title") or "").strip()
            and card.get("source") != SOURCE_LEGACY_CLEANUP
            and card.get("kind") != "channel"
            and card.get("source") != SOURCE_CHANNEL_DIGEST
            and (card.get("status") == "ongoing" or updated(card) >= horizon)
        ]
        # Newest first, then the ongoing ones ahead of the finished (both sorts are stable).
        eligible.sort(key=updated, reverse=True)
        eligible.sort(key=lambda card: card.get("status") != "ongoing")
        return [dict(card) for card in eligible[:EXPERIENCE_ACTIVE_CATALOG_MAX]]

    async def aactive_catalog(self, name: str, *, now: datetime | None = None) -> list[dict]:
        return await asyncio.to_thread(self.active_catalog, name, now=now)

    # ── writes from compression ───────────────────────────────────

    def apply_compression(
        self, name: str, ops: list[dict], *, fingerprint: str,
        event_window: tuple[str, str, bool], now: datetime | None = None,
    ) -> dict:
        """Apply the card changes of one committed compression.

        ``fingerprint`` identifies the compressed span: a span already
        applied changes nothing, so a replayed commit cannot make a second
        card. ``event_window`` is :func:`span_event_window` of that span.
        Returns ``{"created", "updated", "skipped"}`` counts, with
        ``skipped`` set to ``"replayed"`` for a span seen before.

        Synchronous on purpose, with no coroutine twin: the caller runs it
        in a worker thread and, when cancelled, waits for it to finish
        before reporting the cancel (``acommit_compression_experiences``).
        A plain ``to_thread`` wrapper would let the write go on after a
        character's tasks were reported cancelled.
        """
        result = {"created": 0, "updated": 0, "skipped": ""}
        if not ops:
            return result
        now = now or datetime.now()
        with self._lock(name):
            state = self._load_for_write(name)
            if fingerprint and fingerprint in state["applied_spans"]:
                result["skipped"] = "replayed"
                return result
            cards = state["experiences"]
            by_id = {card.get("id"): card for card in cards if isinstance(card.get("id"), str)}
            touched: list[dict] = []
            for op in ops:
                target = by_id.get(op["id"]) if op["id"] else None
                if op["id"] and (target is None or target.get("source") == SOURCE_LEGACY_CLEANUP):
                    # The card this update names was in the catalog the model
                    # read and is gone now: forgotten since (a person, a
                    # story), moved to cold storage, or isolated legacy card.
                    # Judging the update by its title would write the forgotten
                    # card again, without the tag it was erased by.
                    logger.info("[Experiences] %s: update of %s dropped, no such active card", name, op["id"])
                    continue
                if target is None and op["title"]:
                    target = _find_title_match(
                        [card for card in cards if card.get("source") != SOURCE_LEGACY_CLEANUP],
                        op["title"], op["kind"], now,
                    )
                if target is None:
                    if not op["title"]:
                        continue
                    card = _new_card(op, now, event_window)
                    cards.append(card)
                    by_id[card["id"]] = card
                    touched.append(card)
                    result["created"] += 1
                elif _merge_summary_op(target, op, now, event_window):
                    touched.append(target)
                    result["updated"] += 1
            # Remembered even when it changed nothing: replayed after a later
            # span moved a card on, it would put the card back where it was.
            if fingerprint:
                state["applied_spans"] = (state["applied_spans"] + [fingerprint])[-EXPERIENCE_APPLIED_SPANS_MAX:]
            elif not result["created"] and not result["updated"]:
                return result
            moved = self._move_overflow_to_cold(name, state, now, keep=touched)
            # A compression only happens where the recent history lives: a directory
            # that is gone means the character was deleted meanwhile, and the
            # write must not bring it back.
            self._write(name, state, create_dir=False)
            self._confirm_moved(name, moved)
        return result

    # ── writes from the structured channels ───────────────────────

    def upsert_keyed(
        self, name: str, key: str, *, kind: str, source: str, title: str,
        status: str = "completed", progress: str = "", summary: str = "", outcome: str = "",
        user_reaction: str | None = None,
        event_start_at: str | None = None, event_end_at: str | None = None,
        event_time_approximate: bool = False,
        forget_keys: Iterable[str] = (), replace_window: bool = False,
        require_existing: bool = False,
        order: tuple[str, int] | None = None, now: datetime | None = None,
    ) -> tuple[str, str]:
        """Write the card of one structured channel event; the same ``key`` updates the same card.

        Returns ``(outcome, card id)`` with outcome ``"created"``,
        ``"updated"``, ``"unchanged"`` (nothing differs; the file is written
        only to record a later ``order``, which the card has to hold either way),
        ``"fenced"`` (one of ``forget_keys`` was forgotten moments ago),
        ``"stale"`` (the card already holds a later write of the same writer),
        ``"capacity_full"`` (a new ``legacy_cleanup`` card cannot fit into a
        full active roster without displacing a newer user card or an existing
        legacy card), or ``"missing_existing"`` (``require_existing=True`` was
        set, but no active card holds ``key`` under the store lock).
        What a conversation added to the card (its notes and the user's
        reaction) is kept unless ``user_reaction`` is explicitly provided; the
        channel owns the rest. A card the compression made for the same title is
        taken over instead of duplicated (except for ``legacy_cleanup``, which
        never takes over existing compression cards).

        ``order`` is ``(writer, sequence)``: the caller's own numbering of
        its writes. A write whose number is lower than the one the card
        holds from the same writer changes nothing. The caller sends its
        writes one after another, but one that timed out there may still be
        waiting here and would otherwise land on top of the one sent after
        it. Numbers of different writers (the caller restarted) are not
        compared.

        The event window normally grows to cover every write of the key.
        ``replace_window`` sets it to this write's times instead, for a write
        that takes a later one back (a theater card going back to an earlier
        capsule must not stay findable under the retracted date).
        ``event_time_approximate`` keeps the stored window marked approximate
        (used when reconstructing historical cards from fact timestamps). Cold
        copies of the key are erased by such a write, and it fails when they
        cannot be: the card may have gone cold holding what is being taken back.
        """
        if _KEY_RE.fullmatch(str(key or "")) is None:
            raise ValueError("experience_key_invalid")
        if kind not in KINDS:
            raise ValueError("experience_kind_invalid")
        fields = {
            "title": _clean_field(title, "title"),
            "progress": _clean_field(progress, "progress"),
            "summary": _clean_field(summary, "summary"),
            "outcome": _clean_field(outcome, "outcome"),
        }
        if not fields["title"]:
            raise ValueError("experience_title_required")
        status = status if status in STATUSES else "completed"
        forget_keys = sorted({str(item) for item in forget_keys if isinstance(item, str) and item})
        now = now or datetime.now()
        stamp = now.isoformat()
        with self._lock(name):
            state = self._load_for_write(name)
            fenced_since = time.time() - EXPERIENCE_FORGET_FENCE_SECONDS
            if any(state["forget_fences"].get(item, 0.0) > fenced_since for item in forget_keys):
                return "fenced", ""
            if replace_window:
                self._remove_cold(name, lambda row: row.get("upsert_key") == key)
            cards = state["experiences"]
            card = next((item for item in cards if item.get("upsert_key") == key), None)
            if card is None and require_existing:
                return "missing_existing", ""
            if card is not None and order is not None:
                held = card.get("write_order")
                if (isinstance(held, list) and len(held) == 2 and held[0] == order[0]
                        and isinstance(held[1], int) and held[1] > order[1]):
                    return "stale", str(card.get("id") or "")
            if source == SOURCE_LEGACY_CLEANUP:
                start = event_start_at or event_end_at or None
                end = event_end_at or event_start_at or None
            else:
                start = event_start_at or event_end_at or stamp
                end = event_end_at or event_start_at or stamp
            created = False
            if card is None:
                # Only among the cards no channel owns: a card of another key
                # with the same title (an earlier viewing) must neither be
                # taken over nor hide the conversation's card behind it.
                # Legacy historical cleanup stays isolated from ongoing chat
                # compression cards and enforces active-roster admission under
                # the store lock before creating a new card.
                if source == SOURCE_LEGACY_CLEANUP:
                    if not self.can_admit_legacy_card(
                        cards, event_start_at=start, event_end_at=end, now=now,
                    ):
                        return "capacity_full", ""
                    card = None
                else:
                    card = _find_title_match(
                        [item for item in cards if not item.get("upsert_key")], fields["title"], kind, now,
                    )
                if card is not None:
                    # The conversation got there first: its summary becomes
                    # the notes of the card this channel now owns.
                    card["notes"] = _append_field(card.get("notes"), str(card.get("summary") or ""), "notes")
                    card["summary"] = ""
                else:
                    card = {"id": _new_id(now), "created_at": stamp, "notes": "", "user_reaction": ""}
                    cards.append(card)
                    created = True
            before = _comparable(card)
            order_before = card.get("write_order")
            card.update(fields)
            if user_reaction is not None:
                card["user_reaction"] = _clean_field(user_reaction, "user_reaction")
            card.update(kind=kind, source=source, upsert_key=key, status=status)
            if replace_window or (not event_time_approximate and card.get("event_time_approximate")):
                # The channel knows when it happened; a window that was only
                # a compression moment is replaced, not widened.
                card["event_start_at"], card["event_end_at"] = start, end
            else:
                card["event_start_at"] = _earlier(card.get("event_start_at"), start)
                card["event_end_at"] = _later(card.get("event_end_at"), end)
            card["event_time_approximate"] = bool(event_time_approximate)
            if order is not None:
                card["write_order"] = [str(order[0]), int(order[1])]
            merged_keys = sorted({*forget_keys, *(item for item in card.get("forget_keys") or () if isinstance(item, str))})
            if merged_keys:
                card["forget_keys"] = merged_keys
            _refresh_text(card)
            if not created and _comparable(card) == before:
                if card.get("write_order") != order_before:
                    # Nothing to show for it, but it was the later write: one
                    # still on its way from before it must find that out.
                    self._write(name, state)
                return "unchanged", str(card.get("id") or "")
            card["updated_at"] = stamp
            moved = self._move_overflow_to_cold(name, state, now, keep=[card])
            self._write(name, state)
            self._confirm_moved(name, moved)
            return ("created" if created else "updated"), str(card["id"])

    async def aupsert_keyed(self, name: str, key: str, **fields: Any) -> tuple[str, str]:
        return await asyncio.to_thread(lambda: self.upsert_keyed(name, key, **fields))

    def remove(
        self, name: str, *, keys: Iterable[str] = (), key_prefixes: Iterable[str] = (),
        forget_keys: Iterable[str] = (),
    ) -> int:
        """Erase the matching cards, cold copies included; returns how many went.

        ``keys`` are exact channel keys, ``key_prefixes`` match the start of
        one (every episode of a theater story), ``forget_keys`` match the
        subjects a card was tagged with. Forgetting by subject also fences
        that subject for ``EXPERIENCE_FORGET_FENCE_SECONDS``. Raises
        :class:`ExperienceStoreUnreadable` when a file in the way cannot be
        read: an erase that could not look must not report success. That
        includes an active file that is not a card file, which is left in
        place for the next write to set aside. A file an earlier write set
        aside is deleted here: it cannot be searched and is never read again.
        """
        keys = {str(item) for item in keys if item}
        prefixes = tuple(str(item) for item in key_prefixes if item)
        subjects = {str(item) for item in forget_keys if item}
        if not keys and not prefixes and not subjects:
            return 0

        def matches(card: dict) -> bool:
            key = card.get("upsert_key")
            if isinstance(key, str) and key and (key in keys or (prefixes and key.startswith(prefixes))):
                return True
            tagged = card.get("forget_keys")
            return bool(subjects) and isinstance(tagged, list) and bool(subjects.intersection(
                item for item in tagged if isinstance(item, str)))

        with self._lock(name):
            if not os.path.isdir(self.character_dir(name)):
                # Nothing was ever kept for this character (or it is gone);
                # writing a fence would bring its directory back.
                return 0
            state = self._load_for_erase(name)
            self._drop_set_aside(name)
            kept = [card for card in state["experiences"] if not matches(card)]
            removed = len(state["experiences"]) - len(kept)
            changed = bool(removed)
            state["experiences"] = kept
            if subjects:
                fences = dict(state["forget_fences"])
                stamp = time.time()
                for subject in subjects:
                    fences[subject] = stamp
                live = sorted(fences.items(), key=lambda item: item[1])[-EXPERIENCE_FORGET_FENCES_MAX:]
                state["forget_fences"] = {
                    key: value for key, value in live if value > stamp - EXPERIENCE_FORGET_FENCE_SECONDS
                }
                changed = True
            removed += self._remove_cold(name, matches)
            if changed:
                self._write(name, state, operation="delete")
        return removed

    async def aremove(self, name: str, **selectors: Any) -> int:
        return await asyncio.to_thread(lambda: self.remove(name, **selectors))

    # ── cold storage ──────────────────────────────────────────────

    def _confirm_moved(self, name: str, moved: set[str]) -> None:
        """The active file was rewritten without these cards: their move is complete."""
        pending = self._cold_unconfirmed.get(name)
        if pending and moved:
            pending.difference_update(moved)

    @staticmethod
    def _card_overflow_key(card: dict, *, stale_before: datetime) -> tuple[bool, datetime, bool]:
        """Rank active cards for cold eviction without letting backfill displace live cards."""
        updated_dt = _parse_iso(card.get("updated_at")) or datetime.min
        in_use = card.get("status") == "ongoing" and updated_dt >= stale_before
        effective_dt = (
            (
                _parse_iso(card.get("event_end_at"))
                or _parse_iso(card.get("event_start_at"))
                or datetime.min
            )
            if card.get("source") == SOURCE_LEGACY_CLEANUP
            else updated_dt
        )
        return (in_use, effective_dt, card.get("source") != SOURCE_LEGACY_CLEANUP)

    def can_admit_legacy_card(
        self,
        cards: list[dict],
        *,
        event_start_at: str | None = None,
        event_end_at: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Return whether a new historical ``legacy:`` card fits without displacing newer user cards.

        Channel digest cards (``kind == "channel"``) live in their own independent
        ``EXPERIENCE_CHANNEL_MAX_ACTIVE`` bucket and never count against the private roster.
        """
        private_cards = [card for card in cards if card.get("kind") != "channel"]
        overflow = len(private_cards) + 1 - EXPERIENCE_MAX_ACTIVE
        if overflow <= 0:
            return True
        current = now or datetime.now()
        stale_before = current - timedelta(days=EXPERIENCE_ONGOING_STALE_DAYS)
        ranked = sorted(
            private_cards,
            key=lambda card: self._card_overflow_key(card, stale_before=stale_before),
        )
        evicted = ranked[:overflow]
        if any(card.get("source") == SOURCE_LEGACY_CLEANUP for card in evicted):
            return False
        candidate_key = self._card_overflow_key(
            {
                "source": SOURCE_LEGACY_CLEANUP,
                "status": "completed",
                "event_start_at": event_start_at,
                "event_end_at": event_end_at,
            },
            stale_before=stale_before,
        )
        return self._card_overflow_key(evicted[-1], stale_before=stale_before) < candidate_key

    def _move_overflow_to_cold(self, name: str, state: dict, now: datetime, *, keep: Iterable[dict] = ()) -> set[str]:
        """Move the least recently updated cards past their bucket cap into today's cold shard.

        Active cards are partitioned into two independent eviction buckets:

        * ``kind == "channel"`` (external channel digests): capped at ``EXPERIENCE_CHANNEL_MAX_ACTIVE``.
        * All other kinds (private chat / watch / game / theater / visit): capped at ``EXPERIENCE_MAX_ACTIVE``.

        Each bucket evicts only its own overflow so active external channels can never
        displace private shared experiences (and vice versa). Within each bucket, finished
        cards and ongoing cards untouched for ``EXPERIENCE_ONGOING_STALE_DAYS`` go first
        (oldest update first); cards in ``keep`` (created or changed by this write) never go.
        """
        cards = state["experiences"]
        channel_cards = [card for card in cards if card.get("kind") == "channel"]
        other_cards = [card for card in cards if card.get("kind") != "channel"]
        channel_overflow = len(channel_cards) - EXPERIENCE_CHANNEL_MAX_ACTIVE
        other_overflow = len(other_cards) - EXPERIENCE_MAX_ACTIVE
        if channel_overflow <= 0 and other_overflow <= 0:
            return set()
        kept_now = {id(card) for card in keep}
        stale_before = now - timedelta(days=EXPERIENCE_ONGOING_STALE_DAYS)

        leaving: list[dict] = []
        if channel_overflow > 0:
            leaving.extend(
                sorted(
                    (card for card in channel_cards if id(card) not in kept_now),
                    key=lambda card: self._card_overflow_key(card, stale_before=stale_before),
                )[:channel_overflow]
            )
        if other_overflow > 0:
            leaving.extend(
                sorted(
                    (card for card in other_cards if id(card) not in kept_now),
                    key=lambda card: self._card_overflow_key(card, stale_before=stale_before),
                )[:other_overflow]
            )
        if not leaving:
            return set()
        leaving_ids = {id(card) for card in leaving}
        stamp = now.isoformat()
        rows = [
            {**{key: value for key, value in card.items() if key not in _VECTOR_FIELDS}, "archived_at": stamp}
            for card in leaving
        ]
        self._refuse_while_fenced(name)
        assert_cloudsave_writable(
            self._config_manager, operation="save",
            target=f"memory/{name}/{EXPERIENCE_COLD_DIRNAME}",
        )
        moving = {str(row["id"]) for row in rows if row.get("id")}
        pending = self._cold_unconfirmed.setdefault(name, set())
        if name not in self._cold_moved:
            doubled = {str(card["id"]) for card in cards if card.get("id")}
        else:
            doubled = moving & pending
        self._drop_cold_copies(name, doubled)
        self._cold_moved.add(name)
        pending.update(moving)
        append_to_shard_sync(self.cold_dir(name), rows, now=now)
        state["experiences"] = [card for card in cards if id(card) not in leaving_ids]
        logger.info("[Experiences] %s: %d card(s) moved to cold storage", name, len(rows))
        return moving

    def _drop_cold_copies(self, name: str, card_ids: set[str]) -> None:
        """Remove cold rows with these card ids, left by a move whose active rewrite never landed.

        Best effort: a shard that cannot be read is skipped (a second copy
        in cold storage is harmless; failing the card write over it is not).
        """
        if not card_ids:
            return
        folder = self.cold_dir(name)
        try:
            shards = [os.path.join(folder, filename) for filename, _, _ in _list_shard_files(folder)]
        except OSError:
            return
        for shard in shards:
            try:
                rows = read_json_tolerating_replace(shard)
            except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
                continue
            if not isinstance(rows, list):
                continue
            kept = [row for row in rows if not (isinstance(row, dict) and row.get("id") in card_ids)]
            if len(kept) != len(rows):
                try:
                    atomic_write_json(shard, kept, indent=2, ensure_ascii=False)
                except OSError:
                    continue

    def _remove_cold(self, name: str, matches) -> int:
        folder = self.cold_dir(name)
        try:
            shards = [os.path.join(folder, filename) for filename, _, _ in _list_shard_files(folder)]
        except OSError as exc:
            raise ExperienceStoreUnreadable(f"{EXPERIENCE_COLD_DIRNAME}: {type(exc).__name__}") from exc
        plans: list[tuple[str, list]] = []
        removed = 0
        for shard in shards:
            try:
                rows = read_json_tolerating_replace(shard)
            except FileNotFoundError:
                continue
            except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError) as exc:
                raise ExperienceStoreUnreadable(f"{os.path.basename(shard)}: {type(exc).__name__}") from exc
            if not isinstance(rows, list):
                raise ExperienceStoreUnreadable(f"{os.path.basename(shard)}: not a list")
            kept = [row for row in rows if not (isinstance(row, dict) and matches(row))]
            if len(kept) != len(rows):
                plans.append((shard, kept))
                removed += len(rows) - len(kept)
        if plans:
            self._refuse_while_fenced(name)
            assert_cloudsave_writable(
                self._config_manager, operation="delete",
                target=f"memory/{name}/{EXPERIENCE_COLD_DIRNAME}",
            )
        # Every shard was read before any is written: an unreadable one fails
        # the call without a partial erase.
        for shard, kept in plans:
            atomic_write_json(shard, kept, indent=2, ensure_ascii=False)
        return removed

    # ── embeddings (driven by EmbeddingWarmupWorker) ──────────────

    @staticmethod
    def _order_by_priority_keys(cards: list[dict], priority_keys: Iterable[str]) -> list[dict]:
        wanted = {str(item) for item in priority_keys if isinstance(item, str) and item}
        if not wanted:
            return cards
        first = [card for card in cards if card.get("upsert_key") in wanted]
        rest = [card for card in cards if card.get("upsert_key") not in wanted]
        return [*first, *rest]

    def embedding_backlog(
        self,
        name: str,
        model_id: str,
        budget: int,
        *,
        priority_keys: Iterable[str] = (),
    ) -> list[str]:
        """Texts of up to ``budget`` cards whose stored vector does not match their text."""
        from memory.embeddings import is_cached_embedding_valid

        try:
            cards = self._order_by_priority_keys(self.load_cards(name), priority_keys)
        except ExperienceStoreUnreadable:
            return []
        texts: list[str] = []
        for card in cards:
            if len(texts) >= budget:
                break
            text = card.get("text")
            if isinstance(text, str) and text.strip() and not is_cached_embedding_valid(card, text, model_id):
                texts.append(text)
        return texts

    async def aembedding_backlog(
        self,
        name: str,
        model_id: str,
        budget: int,
        *,
        priority_keys: Iterable[str] = (),
    ) -> list[str]:
        return await asyncio.to_thread(
            self.embedding_backlog,
            name,
            model_id,
            budget,
            priority_keys=priority_keys,
        )

    def apply_embeddings(
        self,
        name: str,
        vectors: dict,
        model_id: str,
        limit: int,
        *,
        priority_keys: Iterable[str] = (),
    ) -> int:
        """Stamp the vectors of the cards whose current text was embedded; returns how many."""
        from memory.embeddings import is_cached_embedding_valid, stamp_embedding_fields

        with self._lock(name):
            state = self._load_for_write(name)
            touched = 0
            for card in self._order_by_priority_keys(state["experiences"], priority_keys):
                if touched >= limit:
                    break
                text = card.get("text")
                if not isinstance(text, str) or vectors.get(text) is None:
                    continue
                if is_cached_embedding_valid(card, text, model_id):
                    continue
                stamp_embedding_fields(card, vectors[text], text, model_id)
                touched += 1
            if touched:
                self._write(name, state)
            return touched

    async def aapply_embeddings(
        self,
        name: str,
        vectors: dict,
        model_id: str,
        limit: int,
        *,
        priority_keys: Iterable[str] = (),
    ) -> int:
        return await asyncio.to_thread(
            self.apply_embeddings,
            name,
            vectors,
            model_id,
            limit,
            priority_keys=priority_keys,
        )


# ── card helpers ───────────────────────────────────────────────────────


def _new_id(now: datetime) -> str:
    return f"exp_{now.strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(4)}"


def _comparable(card: dict) -> dict:
    """The card without the fields a no-op write would still change."""
    return {key: value for key, value in card.items() if key not in (*_VECTOR_FIELDS, "updated_at", "write_order")}


def _refresh_text(card: dict) -> None:
    """Rebuild ``text``; a changed text drops the vector that belonged to the old one."""
    text = build_card_text(card)
    if text != card.get("text"):
        card["text"] = text
        for field in _VECTOR_FIELDS:
            card[field] = None


def _find_title_match(cards: list[dict], title: str, kind: str, now: datetime) -> dict | None:
    """The most recently updated card that is the same work under another spelling."""
    wanted = normalize_title(title)
    if not wanted:
        return None
    horizon = now - timedelta(days=EXPERIENCE_DEDUP_WINDOW_DAYS)
    best: dict | None = None
    best_time = datetime.min
    for card in cards:
        if normalize_title(card.get("title")) != wanted:
            continue
        if not _kinds_compatible(str(card.get("kind") or "activity"), kind):
            continue
        updated = _parse_iso(card.get("updated_at")) or datetime.min
        if card.get("status") != "ongoing" and updated < horizon:
            continue
        if best is None or updated > best_time:
            best, best_time = card, updated
    return best


def _new_card(op: dict, now: datetime, event_window: tuple[str, str, bool]) -> dict:
    start, end, approximate = event_window
    stamp = now.isoformat()
    card = {
        "id": _new_id(now),
        "kind": op["kind"],
        "source": SOURCE_COMPRESSION,
        "upsert_key": None,
        "title": op["title"],
        "status": op["status"] or "ongoing",
        "progress": op["progress"],
        "summary": op["summary"],
        "notes": "",
        "outcome": op["outcome"],
        "user_reaction": op["user_reaction"],
        "created_at": stamp,
        "updated_at": stamp,
        "event_start_at": start,
        "event_end_at": end,
        "event_time_approximate": bool(approximate),
    }
    _refresh_text(card)
    return card


def _merge_summary_op(card: dict, op: dict, now: datetime, event_window: tuple[str, str, bool]) -> bool:
    """Fold what a later conversation said into an existing card; False when nothing changed.

    On a card a structured channel owns, the conversation may only add
    notes and the user's reaction: title, state, progress and outcome stay
    the channel's. On its own cards the summary and the reaction grow, and
    state, progress and outcome take the newer value.
    """
    before = _comparable(card)
    start, end, approximate = event_window
    if card.get("upsert_key"):
        card["notes"] = _append_field(card.get("notes"), op["summary"], "notes")
    else:
        card["summary"] = _append_field(card.get("summary"), op["summary"], "summary")
        if op["status"]:
            card["status"] = op["status"]
        if op["progress"]:
            card["progress"] = op["progress"]
        if op["outcome"]:
            card["outcome"] = op["outcome"]
        if card.get("kind") in (None, "", "activity") and op["kind"] != "activity":
            card["kind"] = op["kind"]
    card["user_reaction"] = _append_field(card.get("user_reaction"), op["user_reaction"], "user_reaction")
    _refresh_text(card)
    if not card.get("upsert_key"):
        # Before the comparison: a span that says nothing new can still date
        # the card (real message times replacing a compression moment). Not
        # for a card a channel owns: when the episode was played or the video
        # watched is the channel's to say, and talking about it days later
        # must not make that day part of when it happened.
        _merge_event_window(card, start, end, bool(approximate))
    if _comparable(card) == before:
        return False
    card["updated_at"] = now.isoformat()
    return True


def _merge_event_window(card: dict, start: str, end: str, approximate: bool) -> None:
    """Fold a span's window into the card's, never trading a real time for a guessed one.

    * the card has real times, the span only a compression moment: the
      card keeps its window (the text was updated, the dates are unknown);
    * the card has only a compression moment, the span real times: the
      real times replace it;
    * both real, or both guessed: the window grows to cover both.
    """
    has_window = _parse_iso(card.get("event_start_at")) is not None or _parse_iso(card.get("event_end_at")) is not None
    card_approximate = bool(card.get("event_time_approximate"))
    if not has_window or (card_approximate and not approximate):
        card["event_start_at"], card["event_end_at"] = start, end
        card["event_time_approximate"] = approximate
    elif approximate and not card_approximate:
        return
    else:
        card["event_start_at"] = _earlier(card.get("event_start_at"), start)
        card["event_end_at"] = _later(card.get("event_end_at"), end)
