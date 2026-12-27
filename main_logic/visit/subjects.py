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

"""Visit identity derivations, recall subjects and the local peer roster.

Design: ``docs/design/visit-infrastructure.md`` OD-05 v2, section 3.7.1 and
3.7.5, PR-06 ``subjects.py``.

Derivations (both machines compute the same values; every hash below is the
lowercase ``sha256(...).hexdigest()`` of the UTF-8 encoded string, and ``|``
is a literal vertical bar)::

    pair_id      = sha256(min(a, b) + '|' + max(a, b))[:24]
    person_id    = 'p_' + sha256(own_uid + '|' + peer_uid)[:24]
    peer_char_id = 'c_' + sha256(peer_uid + '|' + char_tag)[:24]
    vid          = role[0] + '_' + sha256(visit_uid + '|' + visit_id)[:24]
    short_code   = visit_uid[:VISIT_SHORT_ID_LEN].upper()

The three memory subjects of one visit, in recall budget priority order::

    group_chat('neko_visit', pair_id)
    group_participant('neko_visit', pair_id, peer_char_id)
    participant('neko_visit', person_id)

They are produced through :class:`memory.scopes.MemorySubject` so the
``subject_id`` escaping is byte-identical to what memory_server builds from a
``MemorySubjectRequest``; the wire form is ``{subject_kind, subject_id}``.

The roster ``config_dir/visit_peers.json`` is partitioned by the locally
signed-in community account (``accounts[own_uid]``) and, inside one account,
by local character name (``by_char``). :class:`PeerRoster` is bound to one
``own_uid`` and never reads or writes another account's partition, except for
:meth:`PeerRoster.rename_char`, which follows a machine-local character rename
and therefore moves the entry in every partition.

All file access runs in worker threads (``asyncio.to_thread``); the public
roster methods are coroutines. Read-modify-write cycles are serialized per
file by a process-wide thread lock, and every write is an atomic replace.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import math
import threading
import weakref
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from config.visit_settings import VISIT_MEMORY_PLATFORM, VISIT_PEERS_FILENAME, VISIT_SHORT_ID_LEN
from memory.scopes import MemoryScopeError, MemorySubject
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

_ROLES = ("host", "guest")


class RosterCorruptError(RuntimeError):
    """Raised when ``visit_peers.json`` cannot be parsed and a write is requested.

    Writing over an unreadable roster would silently drop every account's
    peers, so mutations refuse instead; reads degrade to an empty view.
    """


# ── Pure derivation ──────────────────────────────────────────────────────────


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    return value


def derive_pair_id(a: str, b: str) -> str:
    """Return ``sha256(min(a, b) + '|' + max(a, b)).hexdigest()[:24]``.

    Symmetric in its arguments, so host and guest derive the same id.
    """
    a = _require_str(a, "uid")
    b = _require_str(b, "uid")
    lo, hi = (a, b) if a <= b else (b, a)
    return _sha256_hex(f"{lo}|{hi}")[:24]


def derive_person_id(own_uid: str, peer_uid: str) -> str:
    """Return ``'p_' + sha256(own_uid + '|' + peer_uid).hexdigest()[:24]``.

    Directional and bound to the local account, so switching community
    accounts on this machine never reads the previous account's memory of
    the same person. Single segment on purpose: ``participant()`` escapes
    ``:`` and a composite id would not match the literal used elsewhere.
    """
    own_uid = _require_str(own_uid, "own_uid")
    peer_uid = _require_str(peer_uid, "peer_uid")
    return "p_" + _sha256_hex(f"{own_uid}|{peer_uid}")[:24]


def derive_peer_char_id(peer_uid: str, char_tag: str) -> str:
    """Return ``'c_' + sha256(peer_uid + '|' + char_tag).hexdigest()[:24]`` (26 chars).

    ``char_tag`` is self-reported by the peer but namespaced by the verified
    ``peer_uid``, so it only ever affects the peer's own namespace.
    """
    peer_uid = _require_str(peer_uid, "peer_uid")
    char_tag = _require_str(char_tag, "char_tag")
    return "c_" + _sha256_hex(f"{peer_uid}|{char_tag}")[:24]


def derive_vid(role: str, visit_uid: str, visit_id: str) -> str:
    """Return ``role[0] + '_' + sha256(visit_uid + '|' + visit_id).hexdigest()[:24]``.

    26 characters drawn from ``[a-z0-9_]``, inside the TRTC userId charset.
    """
    if role not in _ROLES:
        raise ValueError(f"role must be one of {_ROLES}")
    visit_uid = _require_str(visit_uid, "visit_uid")
    visit_id = _require_str(visit_id, "visit_id")
    return role[0] + "_" + _sha256_hex(f"{visit_uid}|{visit_id}")[:24]


def derive_short_code(visit_uid: str) -> str:
    """Return ``visit_uid[:VISIT_SHORT_ID_LEN].upper()`` (6 characters), the only id form shown in the UI."""
    return _require_str(visit_uid, "visit_uid")[:VISIT_SHORT_ID_LEN].upper()


def subject_wire(subject: MemorySubject) -> dict[str, str]:
    """Return the ``{subject_kind, subject_id}`` wire form of a subject.

    The scope is omitted: memory_server's ``MemorySubjectRequest`` defaults it
    to ``kind:subject_id``, which is exactly what ``MemorySubject.create``
    produced here.
    """
    return {"subject_kind": subject.kind, "subject_id": subject.subject_id}


def group_chat_subject(pair_id: str) -> dict[str, str]:
    """Wire form of ``group_chat('neko_visit', pair_id)``."""
    return subject_wire(MemorySubject.group_chat(VISIT_MEMORY_PLATFORM, pair_id))


def group_participant_subject(pair_id: str, peer_char_id: str) -> dict[str, str]:
    """Wire form of ``group_participant('neko_visit', pair_id, peer_char_id)``."""
    return subject_wire(
        MemorySubject.group_participant(VISIT_MEMORY_PLATFORM, pair_id, peer_char_id)
    )


def participant_subject(person_id: str) -> dict[str, str]:
    """Wire form of ``participant('neko_visit', person_id)``."""
    return subject_wire(MemorySubject.participant(VISIT_MEMORY_PLATFORM, person_id))


def _field(state: Any, name: str) -> Any:
    if isinstance(state, Mapping):
        return state.get(name)
    return getattr(state, name, None)


def resolve_visit_recall_subjects(state: Any) -> list[dict[str, str]]:
    """Return the three visit subjects of one visit in budget priority order.

    ``state`` is a mapping (or an object with attributes) carrying ``own_uid``,
    ``peer_uid`` and either ``peer_char_tag`` or an already derived
    ``peer_char_id``; when the tag is present the id is derived from it and
    a supplied ``peer_char_id`` must equal that (``None`` or an empty string
    count as not supplied; any other value, malformed types included, must
    match). ``pair_id`` and ``person_id``
    are always derived from the two uids, never trusted from the input. Any
    missing, malformed or inconsistent input
    yields ``[]``: visit memory is then off for this visit and the visit
    itself goes on.
    """
    own_uid = _field(state, "own_uid")
    peer_uid = _field(state, "peer_uid")
    char_tag = _field(state, "peer_char_tag")
    peer_char_id = _field(state, "peer_char_id")
    try:
        if isinstance(char_tag, str) and char_tag:
            derived = derive_peer_char_id(peer_uid, char_tag)
            # Both supplied values must agree: a broken header containing another id writes recall/digest into another cat's
            # subject, missing from tag-derived roster entries and orphaned on clearing.
            # Empty string means absent; malformed numeric / boolean values must not be silently skipped, returning [] as inconsistent input does.
            if peer_char_id is not None and peer_char_id != "" and peer_char_id != derived:
                return []
            peer_char_id = derived
        elif not isinstance(peer_char_id, str) or not peer_char_id:
            return []
        pair_id = derive_pair_id(own_uid, peer_uid)
        person_id = derive_person_id(own_uid, peer_uid)
        return [
            group_chat_subject(pair_id),
            group_participant_subject(pair_id, peer_char_id),
            participant_subject(person_id),
        ]
    except (ValueError, MemoryScopeError):
        return []


# ── visit_peers.json roster ───────────────────────────────────────────────

class PathLock:
    """A weakly referenceable wrapper around one ``threading.Lock``."""

    __slots__ = ("_lock", "__weakref__")

    def __init__(self) -> None:
        self._lock = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        return self._lock.acquire(blocking, timeout)

    def release(self) -> None:
        self._lock.release()

    def locked(self) -> bool:
        return self._lock.locked()

    def __enter__(self) -> "PathLock":
        self._lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self._lock.release()


# Weak-reference registration: holders/waiters reference one lock instance, preserving mutual exclusion;
# unreferenced entries disappear automatically, avoiding two permanent locks per visit.
_PATH_LOCKS: "weakref.WeakValueDictionary[str, PathLock]" = weakref.WeakValueDictionary()
_PATH_LOCKS_GUARD = threading.Lock()


def path_lock(path: Path) -> PathLock:
    """Return the process-wide thread lock guarding read-modify-write of ``path``.

    Callers keep the returned object for as long as they hold or wait on it
    (``with path_lock(p):`` does); the registry holds it weakly, so an idle
    path's lock is released once nobody references it.
    """
    key = str(Path(path).resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = PathLock()
            _PATH_LOCKS[key] = lock
        return lock


def _dict_at(parent: dict, key: str) -> dict:
    """Return ``parent[key]`` as a dict, creating it when absent.

    A present value of another type is damage, not "missing": rebuilding it as
    ``{}`` would let the next atomic write erase whatever was recoverable, so
    it raises :class:`RosterCorruptError` instead.
    """
    if key not in parent:
        parent[key] = {}
        return parent[key]
    value = parent[key]
    if not isinstance(value, dict):
        raise RosterCorruptError(f"roster {key!r} is not an object")
    return value


def _check_char_entry(entry: Any, where: str, *, pair: str | None = None,
                      peer: str | None = None) -> dict:
    """Validate one ``by_char`` entry the way strict roster reads do.

    The entry must be an object; ``pairs`` (when present) a list of non-empty
    ids; ``chars`` (when present) an object mapping non-empty ids to objects
    whose ``last_seen`` (when present) is a finite number; ``last_summary``
    (when present) an object or null; an object must carry a finite
    ``ended_at``. With ``pair`` (the id derived from the enclosing account
    and peer), every stored pair must equal it and appear once. With ``peer``
    (the enclosing ``peer_uid``), every ``chars`` key must equal
    ``derive_peer_char_id(peer, info["char_tag"])`` with a non-empty string
    ``char_tag``. Raises :class:`RosterCorruptError`.
    """
    if not isinstance(entry, dict):
        raise RosterCorruptError(f"{where}: by_char entry is not an object")
    pairs = entry.get("pairs", [])
    if not isinstance(pairs, list) or not all(isinstance(p, str) and p for p in pairs):
        raise RosterCorruptError(f"{where}: pairs is not a list of ids")
    # Foreign peer pairs make expanded clear plans fail revocation-log identity binding, preventing this person's clearing.
    if pair is not None and (any(p != pair for p in pairs) or len(set(pairs)) != len(pairs)):
        raise RosterCorruptError(f"{where}: pairs do not belong to this account and peer")
    chars = entry.get("chars", {})
    if not isinstance(chars, dict) or not all(
        isinstance(c, str) and c and isinstance(info, dict) for c, info in chars.items()
    ):
        # Values must also be objects: rename merges on equal ids would silently discard a corrupted side.
        raise RosterCorruptError(f"{where}: chars is not an object of id -> object")
    # Derive keys from this peer and recorded char_tag: corrupted keys produce clear plans erasing unrelated
    # subjects, removing roster entries and closing logs, leaving true group_participant memories unreachable forever.
    if peer is not None and any(
        not isinstance(info.get("char_tag"), str) or not info["char_tag"]
        or cid != derive_peer_char_id(peer, info["char_tag"])
        for cid, info in chars.items()
    ):
        raise RosterCorruptError(f"{where}: chars ids do not derive from this peer and char_tag")
    # Rename merges choose newer last_seen / ended_at; string timestamps compare lexicographically,
    # overwriting newer records.
    if any("last_seen" in info and not is_finite_number(info["last_seen"])
           for info in chars.values()):
        raise RosterCorruptError(f"{where}: chars last_seen is not a number")
    # Upsert always writes both pair and peer neko; only one remaining indicates half-corruption, producing plans
    # missing group_chat / group_participant subjects (or failing revocation-log validation).
    if bool(pairs) != bool(chars):
        raise RosterCorruptError(f"{where}: pairs and chars must both be present")
    summary = entry.get("last_summary")
    if summary is not None and not isinstance(summary, dict):
        raise RosterCorruptError(f"{where}: last_summary is not an object")
    # Missing ended_at is corruption too: writers always add it; without freshness comparisons, delayed callbacks overwrite out of order.
    if summary is not None and not is_finite_number(summary.get("ended_at")):
        raise RosterCorruptError(f"{where}: last_summary ended_at is missing or not a number")
    return entry


def is_finite_number(value: Any) -> bool:
    """Whether ``value`` is a real (non-bool) int or float that is finite; never raises."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # Huge integers outside float range make isfinite raise; treat as nonnumeric (corrupt roster),
        # not uncaught exceptions interrupting clearing/replay.
        return False


def _pair_of(own_uid: Any, peer_uid: Any) -> str:
    """``derive_pair_id`` for roster keys; a malformed key is roster damage."""
    try:
        return derive_pair_id(own_uid, peer_uid)
    except ValueError as exc:
        raise RosterCorruptError("roster account / peer key is not a valid uid") from exc


def _latest_seen(entry: Mapping[str, Any]) -> float:
    chars = entry.get("chars")
    stamps = [
        info.get("last_seen") for info in (chars.values() if isinstance(chars, dict) else [])
        if isinstance(info, dict) and is_finite_number(info.get("last_seen"))
    ]
    return max(stamps, default=0.0)


def _visit_count(entry: Mapping[str, Any]) -> int:
    visits = entry.get("visits")
    return visits if isinstance(visits, int) and not isinstance(visits, bool) and visits > 0 else 0


def _merge_char_entries(target: dict, source: dict) -> dict:
    """Merge two ``by_char`` entries (used when a rename target already exists)."""
    merged = copy.deepcopy(target)
    pairs = list(merged.get("pairs") or [])
    for pair_id in source.get("pairs") or []:
        if pair_id not in pairs:
            pairs.append(pair_id)
    merged["pairs"] = pairs
    chars = dict(merged.get("chars") or {})
    for char_id, info in (source.get("chars") or {}).items():
        mine = chars.get(char_id)
        if not isinstance(mine, dict) or (
            isinstance(info, dict)
            and (info.get("last_seen") or 0) > (mine.get("last_seen") or 0)
        ):
            chars[char_id] = copy.deepcopy(info)
    merged["chars"] = chars
    # Merge visit counts with entries: the same visit (same last_visit_id) counted on both sides counts once.
    src_visits, dst_visits = _visit_count(source), _visit_count(merged)
    if src_visits or dst_visits:
        same_last = (
            isinstance(source.get("last_visit_id"), str)
            and source.get("last_visit_id") == merged.get("last_visit_id")
        )
        merged["visits"] = src_visits + dst_visits - (1 if same_last else 0)
        # Take newer last_visit_id; retaining the old one miscounts a repeated upsert of the newer visit as new.
        if isinstance(source.get("last_visit_id"), str) and (
            not isinstance(merged.get("last_visit_id"), str)
            or _latest_seen(source) > _latest_seen(target)
        ):
            merged["last_visit_id"] = source["last_visit_id"]
    src_summary = source.get("last_summary")
    dst_summary = merged.get("last_summary")
    if isinstance(src_summary, dict) and (
        not isinstance(dst_summary, dict)
        or (src_summary.get("ended_at") or 0) > (dst_summary.get("ended_at") or 0)
    ):
        merged["last_summary"] = copy.deepcopy(src_summary)
    return merged


def _read_top_level_sync_unlocked(path: Path) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise RosterCorruptError(f"cannot read {path.name}: {exc!r}") from exc
    if not isinstance(data, dict):
        raise RosterCorruptError(f"{path.name} is not a JSON object")
    return data


def _read_top_level_sync(path: Path) -> dict:
    with path_lock(path):
        return _read_top_level_sync_unlocked(path)


async def read_roster_marker(config_dir: str | Path, key: str) -> Any:
    """Return a deep copy of the top-level ``key`` of ``visit_peers.json`` (``None`` when absent).

    For the rename / delete transaction markers (``pending_rename``,
    ``pending_retire``) that live outside every account partition. Reads
    strictly: an unreadable roster raises :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(read_roster_marker_sync, config_dir, key)


def read_roster_marker_sync(config_dir: str | Path, key: str) -> Any:
    """Blocking :func:`read_roster_marker`, for callers already off the event loop (a startup import thread)."""
    data = _read_top_level_sync(Path(config_dir) / VISIT_PEERS_FILENAME)
    return copy.deepcopy(data.get(key))


def read_roster_markers_sync(config_dir: str | Path, *keys: str) -> tuple[Any, ...]:
    """Deep copies of several top-level markers from one locked read (``None`` for an absent key)."""
    data = _read_top_level_sync(Path(config_dir) / VISIT_PEERS_FILENAME)
    return tuple(copy.deepcopy(data.get(key)) for key in keys)


async def read_roster_markers(config_dir: str | Path, *keys: str) -> tuple[Any, ...]:
    """:func:`read_roster_marker` for several keys at once, all from the same state of the file.

    Separate reads could pair a slot read before a recovery promoted the
    next queued marker with a queue read after it, a state that never
    existed. An unreadable roster raises :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(read_roster_markers_sync, config_dir, *keys)


def rename_marker_names(marker: Any) -> tuple[str, ...] | None:
    """Every name a pending rename marker holds: ``old``, ``new`` and the ``chained`` ones.

    ``chained``: names a cloudsave import moved the same character on to
    while the marker was pending. ``None`` for a malformed marker.
    """
    if not isinstance(marker, dict):
        return None
    old, new = marker.get("old"), marker.get("new")
    if not isinstance(old, str) or not old or not isinstance(new, str) or not new:
        return None
    chained = marker.get("chained")
    extra = [name for name in chained if isinstance(name, str) and name] if isinstance(chained, list) else []
    return tuple(dict.fromkeys([old, new, *extra]))


def pending_rename_names(slot: Any, queued: Any) -> frozenset[str] | None:
    """The names held by the ``pending_rename`` slot and every queued rename; ``None`` if one is malformed."""
    markers = ([] if slot is None else [slot]) + (queued if isinstance(queued, list) else [])
    if queued is not None and not isinstance(queued, list):
        return None
    names: set[str] = set()
    for marker in markers:
        held = rename_marker_names(marker)
        if held is None:
            return None
        names.update(held)
    return frozenset(names)


def _clear_marker_sync(path: Path, key: str, expected: Any) -> bool:
    with path_lock(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return False
        except (OSError, ValueError, RecursionError) as exc:
            raise RosterCorruptError(f"cannot read {path.name}: {exc!r}") from exc
        if not isinstance(data, dict) or key not in data or data[key] != expected:
            return False
        del data[key]
        atomic_write_json(path, data)
        return True


async def clear_roster_marker(config_dir: str | Path, key: str, expected: Any) -> bool:
    """Delete the top-level ``key`` only while it still equals ``expected``; return whether it did.

    The compare-and-delete keeps a marker rewritten by a newer transaction.
    """
    path = Path(config_dir) / VISIT_PEERS_FILENAME
    return await asyncio.to_thread(_clear_marker_sync, path, key, expected)


def _set_marker_sync(path: Path, key: str, value: Any) -> tuple[bool, Any]:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        # Null-valued markers contain no reconcilable information; treat as empty slots or they occupy slots forever.
        if data.get(key) is not None:
            return False, copy.deepcopy(data[key])
        data[key] = copy.deepcopy(value)
        atomic_write_json(path, data)
        return True, None


def set_roster_marker_sync(config_dir: str | Path, key: str, value: Any) -> tuple[bool, Any]:
    """Blocking :func:`set_roster_marker`, for callers already off the event loop (a startup import thread)."""
    return _set_marker_sync(Path(config_dir) / VISIT_PEERS_FILENAME, key, value)


async def set_roster_marker(config_dir: str | Path, key: str, value: Any) -> tuple[bool, Any]:
    """Atomically store the top-level ``key`` unless it already holds a non-null value.

    Returns ``(True, None)`` once ``value`` is written, else ``(False,
    existing)`` with a copy of the value already there (left untouched: a
    pending transaction must be reconciled before another one can take its
    marker). Account partitions and other keys are preserved; an unreadable
    roster raises :class:`RosterCorruptError`.
    """
    path = Path(config_dir) / VISIT_PEERS_FILENAME
    return await asyncio.to_thread(_set_marker_sync, path, key, value)


def _edit_marker_list_sync(path: Path, key: str, item: Any, add: bool) -> bool:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        if not data and not add:
            return False
        items = data.get(key, [])
        if not isinstance(items, list):
            raise RosterCorruptError(f"{path.name}: {key!r} is not a list")
        if add:
            if item in items:
                return False
            data[key] = [*items, copy.deepcopy(item)]
        else:
            if item not in items:
                return False
            kept = [entry for entry in items if entry != item]
            if kept:
                data[key] = kept
            else:
                del data[key]
        atomic_write_json(path, data)
        return True


async def add_roster_marker_item(config_dir: str | Path, key: str, item: Any) -> bool:
    """Append ``item`` to the top-level list ``key`` (created when absent); False if already there.

    For ``pending_retire``: several deletes may be pending at once, each one
    is added and removed on its own. A ``key`` that is not a list, or an
    unreadable roster, raises :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(add_roster_marker_item_sync, config_dir, key, item)


def add_roster_marker_item_sync(config_dir: str | Path, key: str, item: Any) -> bool:
    """Blocking :func:`add_roster_marker_item`, for callers already off the event loop (a startup import thread)."""
    return _edit_marker_list_sync(Path(config_dir) / VISIT_PEERS_FILENAME, key, item, True)


async def remove_roster_marker_item(config_dir: str | Path, key: str, item: Any) -> bool:
    """Remove ``item`` from the top-level list ``key`` (the key goes once empty); False if absent."""
    path = Path(config_dir) / VISIT_PEERS_FILENAME
    return await asyncio.to_thread(_edit_marker_list_sync, path, key, item, False)


def _replace_marker_sync(path: Path, key: str, expected: Any, value: Any) -> bool:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        current = data.get(key)
        if isinstance(current, list):
            if expected not in current:
                return False
            data[key] = [copy.deepcopy(value) if entry == expected else entry for entry in current]
        elif current == expected and current is not None:
            data[key] = copy.deepcopy(value)
        else:
            return False
        atomic_write_json(path, data)
        return True


def replace_roster_marker_sync(config_dir: str | Path, key: str, expected: Any, value: Any) -> bool:
    """Replace the marker ``key`` (or, for a list, its item equal to ``expected``) with ``value``.

    False, writing nothing, when the marker no longer is ``expected``. Blocking,
    for a startup import thread; an unreadable roster raises
    :class:`RosterCorruptError`.
    """
    return _replace_marker_sync(Path(config_dir) / VISIT_PEERS_FILENAME, key, expected, value)


async def replace_roster_marker(config_dir: str | Path, key: str, expected: Any, value: Any) -> bool:
    """:func:`replace_roster_marker_sync` off the event loop."""
    return await asyncio.to_thread(replace_roster_marker_sync, config_dir, key, expected, value)


def _promote_marker_sync(path: Path, slot_key: str, queue_key: str) -> Any:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        queue = data.get(queue_key)
        if data.get(slot_key) is not None or not queue:
            return None
        if not isinstance(queue, list):
            raise RosterCorruptError(f"{path.name}: {queue_key!r} is not a list")
        item, *rest = queue
        data[slot_key] = copy.deepcopy(item)
        if rest:
            data[queue_key] = rest
        else:
            del data[queue_key]
        atomic_write_json(path, data)
        return copy.deepcopy(item)


def promote_roster_marker_sync(config_dir: str | Path, slot_key: str, queue_key: str) -> Any:
    """Blocking :func:`promote_roster_marker`, for callers already off the event loop (a startup import thread)."""
    return _promote_marker_sync(Path(config_dir) / VISIT_PEERS_FILENAME, slot_key, queue_key)


async def promote_roster_marker(config_dir: str | Path, slot_key: str, queue_key: str) -> Any:
    """Move the first item of the list ``queue_key`` into the empty slot ``slot_key``; return it.

    ``None`` when the slot is still taken or the queue is empty (nothing is
    written). One write, so a crash never loses or duplicates the item. A
    queue that is not a list, or an unreadable roster, raises
    :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(promote_roster_marker_sync, config_dir, slot_key, queue_key)


def _rotate_marker_sync(path: Path, slot_key: str, queue_key: str, expected: Any) -> Any:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        queue = data.get(queue_key)
        if data.get(slot_key) != expected or not isinstance(queue, list) or not queue:
            return None
        item, *rest = queue
        data[slot_key] = copy.deepcopy(item)
        data[queue_key] = [*rest, copy.deepcopy(expected)]
        atomic_write_json(path, data)
        return copy.deepcopy(item)


def rotate_roster_marker_sync(config_dir: str | Path, slot_key: str, queue_key: str, expected: Any) -> Any:
    """Blocking :func:`rotate_roster_marker`, for callers already off the event loop (a startup import thread)."""
    return _rotate_marker_sync(Path(config_dir) / VISIT_PEERS_FILENAME, slot_key, queue_key, expected)


async def rotate_roster_marker(config_dir: str | Path, slot_key: str, queue_key: str, expected: Any) -> Any:
    """Swap the slot ``slot_key`` (while it equals ``expected``) to the end of ``queue_key``; return the new slot.

    The first queued item takes the slot, in one write. ``None`` when the
    slot changed or the queue is empty (nothing is written). An unreadable
    roster raises :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(rotate_roster_marker_sync, config_dir, slot_key, queue_key, expected)


def _park_marker_sync(path: Path, slot_key: str, queue_key: str, expected: Any) -> bool:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        if expected is None or data.get(slot_key) != expected:
            return False
        queue = data.get(queue_key)
        if queue is None:
            queue = []
        elif not isinstance(queue, list):
            raise RosterCorruptError(f"{path.name}: {queue_key!r} is not a list")
        del data[slot_key]
        # Keep the parked marker ahead of any queued renames that depend on its names: appending to the tail
        # would let a dependent marker reconcile first and mix both characters' visit entries
        data[queue_key] = [copy.deepcopy(expected), *queue]
        atomic_write_json(path, data)
        return True


async def park_roster_marker(config_dir: str | Path, slot_key: str, queue_key: str, expected: Any) -> bool:
    """Move the slot ``slot_key`` (while it equals ``expected``) to the front of ``queue_key``; True if moved.

    Keeping it ahead of the existing queue preserves the original order of
    dependent renames. Unlike :func:`rotate_roster_marker`, this leaves the
    slot empty even when the queue is empty, so an unresolved marker can step
    aside for an unrelated transaction. One write; an unreadable roster
    raises :class:`RosterCorruptError`.
    """
    return await asyncio.to_thread(
        _park_marker_sync, Path(config_dir) / VISIT_PEERS_FILENAME, slot_key, queue_key, expected,
    )


def _prune_marker_items_sync(path: Path, key: str, keep: Callable[[Any], bool]) -> list[Any]:
    with path_lock(path):
        data = _read_top_level_sync_unlocked(path)
        value = data.get(key)
        if value is None:
            return []
        kept = [item for item in value if keep(item)] if isinstance(value, list) else []
        dropped = [item for item in value if not keep(item)] if isinstance(value, list) else [value]
        if not dropped:
            return []
        if kept:
            data[key] = kept
        else:
            del data[key]
        atomic_write_json(path, data)
        return dropped


async def prune_roster_marker_items(config_dir: str | Path, key: str, keep: Callable[[Any], bool]) -> list[Any]:
    """Drop the items of the list marker ``key`` that ``keep`` rejects (the whole value if not a list).

    Returns the dropped items. An unreadable roster raises
    :class:`RosterCorruptError`.
    """
    path = Path(config_dir) / VISIT_PEERS_FILENAME
    return await asyncio.to_thread(_prune_marker_items_sync, path, key, keep)


class PeerRoster:
    """The local peer roster of one community account (``accounts[own_uid]``).

    Entry shape under ``accounts[own_uid].peers[peer_uid]``::

        {display_name, short_code, first_seen, last_seen,
         by_char: {<local character name>: {
             pairs: [pair_id],
             chars: {peer_char_id: {char_tag, display_name, last_seen}},
             last_summary?: {visit_id, ended_at, text}}}}

    Unknown top-level keys (for example the rename transaction's
    ``pending_rename``) and every other account's partition are preserved
    byte-for-byte across writes.
    """

    def __init__(self, config_dir: str | Path, *, own_uid: str) -> None:
        self.config_dir = Path(config_dir)
        self.own_uid = _require_str(own_uid, "own_uid")
        self.path = self.config_dir / VISIT_PEERS_FILENAME

    # ── Low-level I/O (worker thread) ──

    def _load(self, *, strict: bool) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, RecursionError) as exc:
            # RecursionError from deeply nested JSON follows the same boundary as other malformed JSON.
            if strict:
                raise RosterCorruptError(f"cannot read {self.path.name}: {exc!r}") from exc
            logger.warning("visit roster unreadable, treating as empty: %s", exc)
            return {}
        if not isinstance(data, dict):
            if strict:
                raise RosterCorruptError(f"{self.path.name} is not a JSON object")
            logger.warning("visit roster is not a JSON object, treating as empty")
            return {}
        return data

    def _peers_view(self, data: dict) -> dict:
        accounts = data.get("accounts")
        if not isinstance(accounts, dict):
            return {}
        account = accounts.get(self.own_uid)
        if not isinstance(account, dict):
            return {}
        peers = account.get("peers")
        return peers if isinstance(peers, dict) else {}

    def _peers_mut(self, data: dict) -> dict:
        accounts = _dict_at(data, "accounts")
        account = _dict_at(accounts, self.own_uid)
        return _dict_at(account, "peers")

    def _char_view(self, data: dict, peer_uid: str, own_char: str) -> dict | None:
        peer = self._peers_view(data).get(peer_uid)
        if not isinstance(peer, dict):
            return None
        by_char = peer.get("by_char")
        if not isinstance(by_char, dict):
            return None
        entry = by_char.get(own_char)
        return entry if isinstance(entry, dict) else None

    def _char_view_strict(self, data: dict, peer_uid: str, own_char: str) -> dict | None:
        """Like :meth:`_char_view`, but a damaged structure raises instead of reading as absent.

        A missing key means "no entry"; a present key of the wrong type
        (``accounts`` / account / ``peers`` / peer / ``by_char`` / entry not
        an object, ``pairs`` not a list, ``chars`` not an object) raises
        :class:`RosterCorruptError`.
        """
        node: Any = data
        for key in ("accounts", self.own_uid, "peers", peer_uid, "by_char", own_char):
            if key not in node:
                return None
            node = node[key]
            if not isinstance(node, dict):
                raise RosterCorruptError(f"{self.path.name}: {key!r} is not an object")
        return _check_char_entry(node, self.path.name, pair=_pair_of(self.own_uid, peer_uid),
                                 peer=peer_uid)

    def _mutate(self, fn) -> Any:
        with path_lock(self.path):
            data = self._load(strict=True)
            result, changed = fn(data)
            if changed:
                atomic_write_json(self.path, data)
            return result

    def _read(self, fn, strict: bool = False) -> Any:
        with path_lock(self.path):
            data = self._load(strict=strict)
        return fn(data)

    # ── Public API ──

    async def upsert(
        self,
        peer_uid: str,
        own_char: str,
        *,
        pair_id: str,
        peer_char_id: str,
        char_tag: str,
        char_display_name: str = "",
        display_name: str | None = None,
        now: float,
        visit_id: str | None = None,
    ) -> None:
        """Record that ``peer_uid`` visited local character ``own_char``.

        ``now`` must be a finite number (``ValueError`` otherwise, before any
        change): it is stored as ``last_seen``, which strict reads require to
        be one.

        Creates the peer and its ``by_char[own_char]`` entry if needed, adds
        ``pair_id`` to ``pairs`` and ``peer_char_id`` to ``chars``, and bumps
        ``last_seen``. ``display_name`` (the person) is only replaced when
        given; ``short_code`` is derived from ``peer_uid``. With ``visit_id``
        the entry's ``visits`` counter is bumped unless ``visit_id`` equals
        ``last_visit_id`` (the latest one): repeated upserts of the visit in
        progress do not inflate it. Callers upsert visits in order and never
        replay an older one, so only the latest id needs remembering.
        """
        if not is_finite_number(now):
            # Writing bool / NaN into last_seen corrupts the entire entry on later strict reads: the roster corrupts itself.
            raise ValueError("now must be a finite number")
        _require_str(peer_uid, "peer_uid")
        _require_str(own_char, "own_char")
        _require_str(pair_id, "pair_id")
        _require_str(peer_char_id, "peer_char_id")
        if pair_id != derive_pair_id(self.own_uid, peer_uid):
            # Roster pairs must derive from this pair: mismatches expand to revocation plans later rejected
            # by identity binding, permanently preventing clearing this person.
            raise ValueError("pair_id does not match own_uid / peer_uid")
        _require_str(char_tag, "char_tag")
        if peer_char_id != derive_peer_char_id(peer_uid, char_tag):
            # Underivable written keys corrupt the whole entry on the next strict read.
            raise ValueError("peer_char_id does not match peer_uid / char_tag")

        def fn(data: dict):
            peers = self._peers_mut(data)
            peer = peers.get(peer_uid)
            if peer_uid in peers and not isinstance(peer, dict):
                # Never overwrite existing mistyped rows as new peers; by_char / digests / pair history would be lost.
                raise RosterCorruptError(f"{self.path.name}: peer entry is not an object")
            if peer is None:
                peer = {
                    "display_name": display_name or "",
                    "short_code": derive_short_code(peer_uid),
                    "first_seen": now,
                    "last_seen": now,
                    "by_char": {},
                }
                peers[peer_uid] = peer
            if display_name is not None:
                peer["display_name"] = display_name
            peer.setdefault("short_code", derive_short_code(peer_uid))
            peer.setdefault("first_seen", now)
            peer["last_seen"] = max(now, peer.get("last_seen") or 0)
            by_char = _dict_at(peer, "by_char")
            entry = _dict_at(by_char, own_char)
            # Validate existing entries by strict-read rules: rebuilding bad pairs as [] or overwriting bad chars
            # permanently loses recoverable data on the next atomic write.
            _check_char_entry(entry, self.path.name, pair=pair_id, peer=peer_uid)
            pairs = entry.setdefault("pairs", [])
            if pair_id not in pairs:
                pairs.append(pair_id)
            chars = _dict_at(entry, "chars")
            chars[peer_char_id] = {
                "char_tag": char_tag,
                "display_name": char_display_name,
                "last_seen": now,
            }
            if visit_id is not None and entry.get("last_visit_id") != visit_id:
                visits = entry.get("visits")
                entry["visits"] = (visits if isinstance(visits, int) and not isinstance(visits, bool)
                                   and visits >= 0 else 0) + 1
                entry["last_visit_id"] = visit_id
            return None, True

        await asyncio.to_thread(self._mutate, fn)

    async def remove_char(self, peer_uid: str, own_char: str) -> bool:
        """Delete ``by_char[own_char]`` of one peer; drop the peer once ``by_char`` is empty.

        Only the named local character is touched: the same person's entries
        under other local characters stay. The ``last_summary`` stored inside
        the entry goes with it. Returns whether anything was removed (False
        when the entry is already absent). A damaged structure on the path
        raises :class:`RosterCorruptError` so a revocation stays pending
        instead of recording the removal as done.
        """

        def fn(data: dict):
            node: Any = data
            for key in ("accounts", self.own_uid, "peers"):
                if key not in node:
                    return False, False
                node = node[key]
                if not isinstance(node, dict):
                    raise RosterCorruptError(f"{self.path.name}: {key!r} is not an object")
            peers = node
            if peer_uid not in peers:
                return False, False
            peer = peers[peer_uid]
            if not isinstance(peer, dict):
                raise RosterCorruptError(f"{self.path.name}: peer entry is not an object")
            # New peers always have by_char; its absence in an existing peer means corruption, not deletion.
            if "by_char" not in peer:
                raise RosterCorruptError(f"{self.path.name}: peer entry has no by_char")
            by_char = peer["by_char"]
            if not isinstance(by_char, dict):
                raise RosterCorruptError(f"{self.path.name}: by_char is not an object")
            if own_char not in by_char:
                return False, False
            del by_char[own_char]
            if not by_char:
                del peers[peer_uid]
            return True, True

        return await asyncio.to_thread(self._mutate, fn)

    async def get_char_entry(self, peer_uid: str, own_char: str, *,
                             strict: bool = False) -> dict | None:
        """Return a deep copy of ``by_char[own_char]`` of one peer, or ``None``.

        ``strict=True`` raises :class:`RosterCorruptError` on an unreadable
        roster instead of reading it as empty (forget planning uses it).
        """

        def fn(data: dict):
            view = self._char_view_strict if strict else self._char_view
            entry = view(data, peer_uid, own_char)
            return copy.deepcopy(entry) if entry is not None else None

        return await asyncio.to_thread(self._read, fn, strict)

    async def get_peer(self, peer_uid: str) -> dict | None:
        """Return a deep copy of one peer entry of this account, or ``None``."""

        def fn(data: dict):
            peer = self._peers_view(data).get(peer_uid)
            return copy.deepcopy(peer) if isinstance(peer, dict) else None

        return await asyncio.to_thread(self._read, fn)

    async def peers_of_char(self, own_char: str) -> list[str]:
        """Return the ``peer_uid`` of every person with a ``by_char[own_char]`` entry (strict).

        For forget-all expansion: an unreadable roster, or a peer / ``by_char``
        / entry of the wrong type, raises :class:`RosterCorruptError` instead
        of being skipped, so a damaged record can never be left out of a clear.
        """
        _require_str(own_char, "own_char")

        def fn(data: dict):
            node: Any = data
            for key in ("accounts", self.own_uid, "peers"):
                if key not in node:
                    if key == "peers":
                        # New accounts always have peers; an existing account without it is corrupt.
                        raise RosterCorruptError(f"{self.path.name}: account entry has no peers")
                    return []
                node = node[key]
                if not isinstance(node, dict):
                    raise RosterCorruptError(f"{self.path.name}: {key!r} is not an object")
            out = []
            for peer_uid, peer in node.items():
                if not isinstance(peer, dict) or not isinstance(peer.get("by_char"), dict):
                    raise RosterCorruptError(f"{self.path.name}: peer entry is malformed")
                if own_char not in peer["by_char"]:
                    continue
                if not isinstance(peer["by_char"][own_char], dict):
                    raise RosterCorruptError(f"{self.path.name}: by_char entry is not an object")
                out.append(peer_uid)
            return out

        return await asyncio.to_thread(self._read, fn, True)

    async def list_peers(self, *, strict: bool = False) -> dict[str, dict]:
        """Return a deep copy of every peer entry of this account.

        ``strict=True`` raises :class:`RosterCorruptError` on an unreadable
        roster instead of reading it as empty (forget expansion uses it).
        """

        def fn(data: dict):
            return {
                uid: copy.deepcopy(peer)
                for uid, peer in self._peers_view(data).items()
                if isinstance(peer, dict)
            }

        return await asyncio.to_thread(self._read, fn, strict)

    async def expand_subjects(
        self,
        peer_uid: str,
        own_char: str,
        current: tuple[str, str] | None = None,
    ) -> list[dict[str, str]]:
        """Expand every visit subject of one person under one local character.

        See :meth:`expand` (this returns only its subjects).
        """
        return (await self.expand(peer_uid, own_char, current))[1]

    async def expand(
        self,
        peer_uid: str,
        own_char: str,
        current: tuple[str, str] | None = None,
    ) -> tuple[list[str], list[dict[str, str]]]:
        """Return ``(pair_ids, subjects)`` of one person from one roster snapshot.

        Both come from the same locked read, so a concurrent ``upsert`` can
        never make them disagree (forget planning relies on that).

        Order: ``group_chat(pair)`` for each pair, then
        ``group_participant(pair, peer_char)`` for each pair times each known
        peer character, then ``participant(person_id)``. ``current`` is the
        in-flight visit's ``(pair_id, peer_char_id)``, merged in even when it
        has not reached the roster yet. Duplicates are removed and other local
        characters' entries never contribute.

        Reads strictly: an unreadable roster raises :class:`RosterCorruptError`
        instead of expanding to the person subject alone (an incomplete
        revocation log would later finish and leave scoped memories behind).
        """
        _require_str(peer_uid, "peer_uid")

        def fn(data: dict):
            entry = self._char_view_strict(data, peer_uid, own_char) or {}
            pairs = [p for p in entry.get("pairs") or [] if isinstance(p, str) and p]
            chars_map = entry.get("chars")
            chars = [
                c for c in (chars_map.keys() if isinstance(chars_map, dict) else [])
                if isinstance(c, str) and c
            ]
            return pairs, chars

        pairs, chars = await asyncio.to_thread(self._read, fn, True)
        if current is not None:
            cur_pair, cur_char = current
            if cur_pair and cur_pair not in pairs:
                pairs.append(cur_pair)
            if cur_char and cur_char not in chars:
                chars.append(cur_char)
        out: list[dict[str, str]] = []
        seen: set[tuple[str, str]] = set()

        def add(subject: dict[str, str]) -> None:
            key = (subject["subject_kind"], subject["subject_id"])
            if key not in seen:
                seen.add(key)
                out.append(subject)

        for pair_id in pairs:
            add(group_chat_subject(pair_id))
        for pair_id in pairs:
            for char_id in chars:
                add(group_participant_subject(pair_id, char_id))
        add(participant_subject(derive_person_id(self.own_uid, peer_uid)))
        return list(pairs), out

    async def rename_char(self, old: str, new: str) -> int:
        """Move ``by_char[old]`` to ``by_char[new]`` for every peer in one atomic write.

        Local character names are machine-wide, so this deliberately walks
        every account partition, not only ``own_uid``: renaming only the active
        account would strand the other accounts' entries under a name that no
        longer exists. ``last_summary`` moves along unchanged. Idempotent: a
        rerun after completion finds no ``old`` entry; if both names exist the
        entries are merged (newer ``last_seen`` / ``ended_at`` wins). Returns
        the number of moved entries. ``rename_char(new, old)`` undoes it.
        """
        _require_str(old, "old")
        _require_str(new, "new")
        if old == new:
            return 0

        def fn(data: dict):
            # Rename is transactional: do not skip any corrupted partition (pending_rename would clear,
            # leaving its entries permanently under old names). Report corruption and retain the transaction marker.
            moved = 0
            if "accounts" not in data:
                return 0, False
            accounts = data["accounts"]
            if not isinstance(accounts, dict):
                raise RosterCorruptError(f"{self.path.name}: accounts is not an object")
            for account_uid, account in accounts.items():
                if not isinstance(account, dict):
                    raise RosterCorruptError(f"{self.path.name}: account entry is not an object")
                if "peers" not in account:
                    continue
                peers = account["peers"]
                if not isinstance(peers, dict):
                    raise RosterCorruptError(f"{self.path.name}: peers is not an object")
                for peer_uid, peer in peers.items():
                    if not isinstance(peer, dict) or not isinstance(peer.get("by_char"), dict):
                        raise RosterCorruptError(f"{self.path.name}: peer entry is malformed")
                    by_char = peer["by_char"]
                    if old not in by_char:
                        continue
                    pair = _pair_of(account_uid, peer_uid)
                    # Corrupt source/target entries (including nested pairs/chars) lose recoverable data on overwrite or merge
                    # (string pairs split into characters); retain the rename transaction marker.
                    entry = _check_char_entry(by_char[old], self.path.name, pair=pair,
                                              peer=peer_uid)
                    target = by_char.get(new)
                    if new in by_char:
                        _check_char_entry(target, self.path.name, pair=pair, peer=peer_uid)
                    del by_char[old]
                    by_char[new] = _merge_char_entries(target, entry) if new in by_char else entry
                    moved += 1
            return moved, moved > 0

        return await asyncio.to_thread(self._mutate, fn)

    async def retire_char(self, own_char: str) -> int:
        """Delete ``by_char[own_char]`` of every peer in every account partition (one atomic write).

        For a deleted local character (``pending_retire``): like
        :meth:`rename_char` it walks every account, local character names
        being machine-wide. A peer left with no ``by_char`` entry is dropped;
        ``last_summary`` goes with its entry. Idempotent; returns the number
        of removed entries. A damaged partition raises
        :class:`RosterCorruptError` so the retirement stays pending.
        """
        _require_str(own_char, "own_char")

        def fn(data: dict):
            # Retirement is part of deletion: never skip bad partitions, which would clear markers and leave their entries forever.
            removed = 0
            if "accounts" not in data:
                return 0, False
            accounts = data["accounts"]
            if not isinstance(accounts, dict):
                raise RosterCorruptError(f"{self.path.name}: accounts is not an object")
            for account in accounts.values():
                if not isinstance(account, dict):
                    raise RosterCorruptError(f"{self.path.name}: account entry is not an object")
                if "peers" not in account:
                    continue
                peers = account["peers"]
                if not isinstance(peers, dict):
                    raise RosterCorruptError(f"{self.path.name}: peers is not an object")
                for peer_uid, peer in list(peers.items()):
                    if not isinstance(peer, dict) or not isinstance(peer.get("by_char"), dict):
                        raise RosterCorruptError(f"{self.path.name}: peer entry is malformed")
                    by_char = peer["by_char"]
                    if own_char not in by_char:
                        continue
                    del by_char[own_char]
                    removed += 1
                    if not by_char:
                        del peers[peer_uid]
            return removed, removed > 0

        return await asyncio.to_thread(self._mutate, fn)

    async def set_last_summary(
        self,
        peer_uid: str,
        own_char: str,
        *,
        visit_id: str,
        ended_at: float,
        text: str,
        pair_id: str,
    ) -> bool:
        """Store the last-visit summary of one person with one local character.

        Writes only when ``by_char[own_char]`` exists and its ``pairs`` holds
        ``pair_id`` (a completed "forget this person" must not be undone by a
        late summary), and only when no stored summary has a later
        ``ended_at``. Never creates entries. Returns whether it wrote. The
        entry is read strictly: a damaged entry (for example a stored summary
        whose ``ended_at`` is not a number) raises :class:`RosterCorruptError`
        instead of being overwritten. ``ended_at`` must be a finite number
        (``ValueError`` otherwise), the same rule strict reads apply.
        """
        if not is_finite_number(ended_at):
            # Persisted bool / NaN makes later strict reads reject the whole entry, even preventing clearing it.
            raise ValueError("ended_at must be a finite number")

        def fn(data: dict):
            # Strict reads: invalid ended_at on an existing digest prevents freshness comparison; overwrite would destroy recoverable records.
            entry = self._char_view_strict(data, peer_uid, own_char)
            if entry is None:
                return False, False
            pairs = entry.get("pairs")
            if not isinstance(pairs, list) or pair_id not in pairs:
                return False, False
            existing = entry.get("last_summary")
            if isinstance(existing, dict):
                prev = existing.get("ended_at")
                if isinstance(prev, (int, float)) and prev > ended_at:
                    return False, False
            entry["last_summary"] = {
                "visit_id": visit_id,
                "ended_at": ended_at,
                "text": text,
            }
            return True, True

        return await asyncio.to_thread(self._mutate, fn)

    async def get_last_summary(self, peer_uid: str, own_char: str) -> dict | None:
        """Return ``by_char[own_char].last_summary`` of one person, or ``None``.

        Looked up by exactly this ``(peer_uid, own_char)`` pair in this
        account; never falls back to another character or another person.
        """

        def fn(data: dict):
            entry = self._char_view(data, peer_uid, own_char)
            if entry is None:
                return None
            summary = entry.get("last_summary")
            return copy.deepcopy(summary) if isinstance(summary, dict) else None

        return await asyncio.to_thread(self._read, fn)

    async def clear_last_summary(self, peer_uid: str, own_char: str) -> bool:
        """Delete ``by_char[own_char].last_summary`` of one person (first forget step).

        Reads strictly: a damaged entry raises :class:`RosterCorruptError` so
        the revocation step stays pending instead of being recorded as done.
        """

        def fn(data: dict):
            entry = self._char_view_strict(data, peer_uid, own_char)
            if entry is None or "last_summary" not in entry:
                return False, False
            del entry["last_summary"]
            return True, True

        return await asyncio.to_thread(self._mutate, fn)
