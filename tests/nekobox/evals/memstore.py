"""One day's memory snapshot as a flat list of entries, each with the layer it is in.

The product keeps what it remembers in several files with shapes of their
own. The evaluation needs one question answered for all of them, "which
entries hold this fact, and where are they", so this module reads a
snapshot's memory directory into :class:`MemoryEntry` rows.

Layers, and how the product uses each:

=====================  =========================================================
``facts``              things that happened or were said; looked up, not shown
``reflections``        what the character concluded; pending ones are shown
``persona``            traits of the character and the user; shown
``pinned``             what must be kept in mind until a date; shown
``profile``            the running profile of the user; shown
``shared``             things the two went through together
``recent``             the memo of the earlier conversation; shown
``pinned_history``     pinned entries that ran out
``fact_archive``       facts moved out of the active file
``reflection_archive`` reflections moved out of the active file
``fact_cold``          facts given up on (merged away, or cold storage)
=====================  =========================================================

:data:`ACTIVE_LAYERS` are the ones the product works from day to day; the
archive and cold layers still hold the entry on disk but nothing brings it
back by itself. Which is which decides whether a fact counts as "still
remembered" or "filed away".
"""
from __future__ import annotations

import datetime as dt
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tests.nekobox import snapshots
from tests.nekobox.evals import vectors
from tests.nekobox.evals.cleaning import scrub_text

ACTIVE_LAYERS = ("facts", "reflections", "persona", "pinned", "profile", "shared", "recent")
ARCHIVE_LAYERS = ("fact_archive", "reflection_archive", "pinned_history")
COLD_LAYERS = ("fact_cold",)
ALL_LAYERS = ACTIVE_LAYERS + ARCHIVE_LAYERS + COLD_LAYERS
#: The user's profile lives one level above the character's directory.
USER_PROFILE_FILE = "_user_profile.json"
_PROFILE_SECTIONS = ("identity", "interests", "communication_style", "active_concerns", "activity_rhythm")
#: Fields kept with an entry besides its text: what the reports show or the checks read.
_KEPT_FIELDS = (
    "status", "entity", "importance", "source", "absorbed", "suppress", "superseded_by", "arbitration_reason",
    "relation_type", "temporal_scope", "kind", "protected", "reinforcement", "user_confirm_count",
    "expire_at", "confidence",
)
#: Reflection statuses the product leaves out when it reads its active reflections (its
#: ``REFLECTION_TERMINAL_STATUSES``). Reflections that got one of them stay in the main file
#: for a while: rejected ones and promoted ones until they are old enough to be filed away.
INACTIVE_REFLECTION_STATUSES = frozenset({"promoted", "denied", "archived", "merged", "promote_blocked"})
_SHARED_TEXT_FIELDS = ("title", "progress", "summary", "outcome", "user_reaction", "notes")


@dataclass
class MemoryEntry:
    layer: str
    collection: str
    entry_id: str
    text: str
    created_at: str = ""
    vector: list[float] | None = None
    #: Not shown to the model although its layer is: suppressed by the product itself.
    suppressed: bool = False
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        """Layer and id: the same entry on two days has the same key as long as it stays in its layer."""
        return f"{self.layer}:{self.entry_id}"

    def pointer(self, day: int) -> dict[str, Any]:
        """Where a reader finds this entry: the snapshot day, the collection (a file path without .json) and the id."""
        return {"type": "memory", "day": day, "collection": self.collection, "id": self.entry_id, "layer": self.layer}


def layer_of(collection: str) -> str | None:
    """The layer a collection of the snapshot index belongs to; None for files that are not memory layers."""
    head, _, rest = collection.partition("/")
    if collection in ("facts", "reflections"):
        return collection
    if head == "persona":
        return None if rest.startswith("__") else "persona"
    if collection == "pinned_facts/facts":
        return "pinned"
    if collection == "pinned_facts/history":
        return "pinned_history"
    if collection == "shared_experiences/experiences":
        return "shared"
    if head in ("fact_archive", "reflection_archive", "fact_cold") and rest:
        return head
    return None


def _moment(value: Any) -> str:
    """A creation time as an ISO string, whether the product wrote one or seconds since the epoch."""
    if isinstance(value, str):
        return value[:19]
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return dt.datetime.fromtimestamp(value).isoformat(timespec="seconds")
    return ""


def _text_of(layer: str, raw: dict[str, Any]) -> str:
    if layer == "shared":
        parts = [str(raw.get(name) or "").strip() for name in _SHARED_TEXT_FIELDS]
        return "。".join(part for part in parts if part)
    return str(raw.get("text") or raw.get("title") or "").strip()


def _entry(layer: str, collection: str, entry_id: str, raw: dict[str, Any]) -> MemoryEntry | None:
    # Taken out here, where an entry is read, so that nothing further on (a cut to an excerpt,
    # a list of examples, a judge's task) is made of the text as it stood.
    text = scrub_text(_text_of(layer, raw))
    if not text:
        return None
    suppressed = bool(raw.get("suppress")) or bool(raw.get("permanent_suppression")) or (
        # On disk, and not read by the product as something it holds: a reflection she rejected
        # must not count as an old statement still asserted, nor as a fact actively remembered.
        layer == "reflections" and raw.get("status") in INACTIVE_REFLECTION_STATUSES
    )
    return MemoryEntry(
        layer=layer, collection=collection, entry_id=entry_id, text=text,
        created_at=_moment(raw.get("created_at")), vector=vectors.decode(raw.get("embedding")),
        suppressed=suppressed, meta={name: raw[name] for name in _KEPT_FIELDS if raw.get(name) is not None},
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError):
        return None


def _profile_entries(memory_root: Path) -> list[MemoryEntry]:
    data = _read_json(memory_root / USER_PROFILE_FILE)
    entries: list[MemoryEntry] = []
    if not isinstance(data, dict):
        return entries
    for section in _PROFILE_SECTIONS:
        for raw in data.get(section) or []:
            if isinstance(raw, dict) and raw.get("id") and str(raw.get("text") or "").strip():
                entries.append(MemoryEntry(
                    layer="profile", collection=f"../{USER_PROFILE_FILE[:-5]}/{section}", entry_id=str(raw["id"]),
                    text=scrub_text(str(raw["text"]).strip()), created_at=_moment(raw.get("updated_at")),
                    meta={"confidence": raw.get("confidence")},
                ))
    return entries


def _recent_entries(character_dir: Path) -> list[MemoryEntry]:
    """The memo the product keeps of the earlier conversation: the system messages of ``recent.json``.

    The other messages of that file are the tail of the conversation itself,
    word for word; finding a fact there says that it was said, not that it
    was remembered.
    """
    data = _read_json(character_dir / "recent.json")
    entries: list[MemoryEntry] = []
    if not isinstance(data, list):
        return entries
    for position, message in enumerate(data):
        if not isinstance(message, dict) or message.get("type") != "system":
            continue
        content = (message.get("data") or {}).get("content")
        if isinstance(content, str) and content.strip():
            entries.append(MemoryEntry(layer="recent", collection="recent", entry_id=f"memo-{position}", text=scrub_text(content.strip())))
    return entries


def load_memory(character_dir: Path) -> list[MemoryEntry]:
    """Every entry of a character's memory directory, of every layer."""
    entries: list[MemoryEntry] = []
    for collection, items in sorted(snapshots.memory_entries(character_dir).items()):
        layer = layer_of(collection)
        if layer is None:
            continue
        for entry_id, raw in items.items():
            entry = _entry(layer, collection, entry_id, raw)
            if entry is not None:
                entries.append(entry)
    entries.extend(_profile_entries(character_dir.parent))
    entries.extend(_recent_entries(character_dir))
    return entries


def character_dir(run_dir: Path, day: int, character_name: str) -> Path:
    return snapshots.day_dir(run_dir, day) / "root" / "memory" / character_name


def load_day(run_dir: Path, day: int, character_name: str) -> list[MemoryEntry]:
    """The memory of a run as it was at the end of a simulated day."""
    return load_memory(character_dir(run_dir, day, character_name))


def strip_vectors(value: Any, *, names: tuple[str, ...] = ("embedding",)) -> Any:
    """A JSON-like value without its vector fields; where one was, a note of its size stays."""
    if isinstance(value, list):
        return [strip_vectors(item, names=names) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in names and item not in (None, "", []):
                out[key] = f"<vector left out: {len(item)} {'chars' if isinstance(item, str) else 'numbers'}>"
            else:
                out[key] = strip_vectors(item, names=names)
        return out
    return value


__all__ = [
    "ACTIVE_LAYERS", "ALL_LAYERS", "ARCHIVE_LAYERS", "COLD_LAYERS", "INACTIVE_REFLECTION_STATUSES", "MemoryEntry", "USER_PROFILE_FILE",
    "character_dir", "layer_of", "load_day", "load_memory", "strip_vectors",
]
