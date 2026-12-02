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

"""Read-only NekoPower candidate collector for proactive chat.

Exposes two bounded, strictly vetted slices to proactive chat over internal HTTP
without crossing the L2/L5 module boundary:

1. ``task_results``: recent completed passive or scheduled (cron) commissions
   whose summaries are eligible for a natural proactive mention.
2. ``space_notes``: recent active, non-tainted, non-conflicting entries from the
   task agent space (active projects plus global scope), serving as a mediated
   bridge between the task agent space and the character's main memory.

This module performs read-only async queries only and makes zero LLM calls.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config.proactive_settings import (
    PROACTIVE_NEKOPOWER_ITEM_MAX_TOKENS,
    PROACTIVE_NEKOPOWER_MAX_SPACE_NOTES,
    PROACTIVE_NEKOPOWER_MAX_TASK_RESULTS,
    PROACTIVE_NEKOPOWER_SPACE_NOTE_MAX_AGE_DAYS,
    PROACTIVE_NEKOPOWER_TASK_TTL_SECONDS,
)
from nekopower.host.ledger import Ledger
from nekopower.host.paths import HostPaths
from nekopower.host.space.models import ENTRY_ACTIVE, Entry
from utils.tokenize import truncate_to_tokens

logger = logging.getLogger(__name__)

_COMPLETED_STATUSES: frozenset[str] = frozenset({"done"})
_MAX_LEDGER_SCAN = 24
_MAX_ACTIVE_PROJECTS_SCAN = 5
_WHITESPACE_RE = re.compile(r"\s+")
_CONFIDENCE_RANK: dict[str, int] = {
    "verified": 3,
    "observed": 2,
    "": 1,
    "inferred": 0,
}
_ENTRY_TYPE_RANK: dict[str, int] = {
    "progress": 3,
    "lesson": 2,
    "reference": 1,
    "reflection": 1,
}


def _clean_line(text: Any, *, max_tokens: int) -> str:
    raw = _WHITESPACE_RE.sub(" ", str(text or "")).strip()
    if not raw:
        return ""
    return truncate_to_tokens(raw, max_tokens).strip()


def _parse_entry_date_epoch(date_text: str) -> float | None:
    raw = (date_text or "").strip()
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(raw[:19], fmt).replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return None


_FUTURE_TIMESTAMP_SLACK_SECONDS = 86400.0


def _resolve_entry_epoch(entry: Entry, *, now: float | None = None) -> float | None:
    """Resolve the authoritative timestamp of ``entry``, falling back to ``created``
    when ``updated`` is absent, unparseable, or implausibly far in the future."""
    max_epoch = (now + _FUTURE_TIMESTAMP_SLACK_SECONDS) if now is not None else None
    updated_epoch = _parse_entry_date_epoch(entry.updated)
    if updated_epoch is not None and (max_epoch is None or updated_epoch <= max_epoch):
        return updated_epoch
    created_epoch = _parse_entry_date_epoch(entry.created)
    if created_epoch is not None and (max_epoch is None or created_epoch <= max_epoch):
        return created_epoch
    return None


def _is_vetted_space_entry(entry: Entry, *, now: float, max_age_seconds: float) -> bool:
    """Return True only for active, trustworthy, recent space entries.

    External-web tainted entries, pending/expired/retired notes, outdated
    entries, entries flagged as contradicting user rules, and entries lacking
    a valid recent timestamp (neither expired nor implausibly in the future)
    are strictly excluded so unverified, stale, or injected material never
    enters proactive chat.
    """
    if entry.status != ENTRY_ACTIVE:
        return False
    if entry.retired or entry.outdated or entry.rule_conflict or entry.tainted:
        return False
    entry_epoch = _resolve_entry_epoch(entry, now=now)
    if entry_epoch is None:
        return False
    if (now - entry_epoch) > max_age_seconds:
        return False
    return True


def _space_entry_sort_key(entry: Entry, *, now: float | None = None) -> tuple[float, int, int, int]:
    updated_epoch = _resolve_entry_epoch(entry, now=now) or 0.0
    return (
        updated_epoch,
        _ENTRY_TYPE_RANK.get(entry.type, 0),
        _CONFIDENCE_RANK.get(entry.confidence, 0),
        int(entry.seen or 0),
    )


def _summarize_space_entry(entry: Entry) -> str:
    desc = _WHITESPACE_RE.sub(" ", str(entry.description or "")).strip()
    body = _WHITESPACE_RE.sub(" ", str(entry.content or "")).strip()
    if desc and body and desc.lower() not in body.lower():
        combined = f"{desc} — {body}"
    else:
        combined = body or desc
    return _clean_line(combined, max_tokens=PROACTIVE_NEKOPOWER_ITEM_MAX_TOKENS)


async def _collect_task_results(
    host: Any,
    *,
    lanlan_name: str,
    now: float,
    max_items: int,
) -> list[dict[str, Any]]:
    ledger = getattr(host, "ledger", None)
    if ledger is None or max_items <= 0:
        return []
    cutoff = now - PROACTIVE_NEKOPOWER_TASK_TTL_SECONDS
    try:
        commissions = await ledger.select(
            lanlan_name=lanlan_name,
            statuses=_COMPLETED_STATUSES,
            updated_since=cutoff,
            limit=_MAX_LEDGER_SCAN,
        )
    except Exception as exc:  # noqa: BLE001 - proactive enrichment must degrade gracefully
        logger.debug("proactive_candidates: ledger query failed (%s)", type(exc).__name__)
        return []

    # Oversample slightly (2x) so client-side cooldown filtering can still fill max_items.
    fetch_cap = max_items * 2
    results: list[dict[str, Any]] = []
    for commission in commissions:
        if commission.parent_id is not None:
            continue
        delivery = (commission.delivery or "").strip().lower()
        if delivery == "silent":
            continue
        is_passive = delivery == "passive"
        is_non_proactive_cron = commission.source == "cron" and delivery != "proactive"
        if not (is_passive or is_non_proactive_cron):
            continue
        taint_checker = getattr(ledger, "commission_is_space_tainted", None)
        if callable(taint_checker):
            try:
                is_tainted = bool(
                    await taint_checker(commission.id, include_descendants=True)
                )
            except Exception as exc:  # noqa: BLE001 - fail closed on taint verification errors
                logger.debug(
                    "proactive_candidates: taint check failed for %s (%s), skipping",
                    commission.id,
                    type(exc).__name__,
                )
                continue
            if is_tainted:
                continue
        summary = _clean_line(
            commission.result_summary,
            max_tokens=PROACTIVE_NEKOPOWER_ITEM_MAX_TOKENS,
        )
        if not summary:
            continue
        title = _clean_line(
            commission.title or commission.dispatch_text,
            max_tokens=24,
        )
        results.append(
            {
                "id": f"task_agent:{commission.id}",
                "commission_id": commission.id,
                "kind": "task_agent",
                "status": commission.status,
                "source": commission.source,
                "delivery": delivery,
                "project": commission.project or "",
                "title": title,
                "summary": summary,
                "updated_at": float(commission.updated_at or 0.0),
            }
        )
        if len(results) >= fetch_cap:
            break
    return results


async def _collect_space_notes(
    host: Any,
    *,
    now: float,
    max_items: int,
) -> list[dict[str, Any]]:
    space = getattr(host, "space", None)
    if space is None or max_items <= 0:
        return []

    max_age_seconds = float(PROACTIVE_NEKOPOWER_SPACE_NOTE_MAX_AGE_DAYS) * 86400.0
    scopes: list[str | None] = [None]
    try:
        projects = await space.list_projects(include_archived=False)
        projects_sorted = sorted(
            projects,
            key=lambda p: float(getattr(p, "last_commission_at", 0.0) or 0.0),
            reverse=True,
        )
        for project in projects_sorted[:_MAX_ACTIVE_PROJECTS_SCAN]:
            if getattr(project, "name", None):
                scopes.append(project.name)
    except Exception as exc:  # noqa: BLE001 - degrade gracefully if space is unavailable
        logger.debug("proactive_candidates: list_projects failed (%s)", type(exc).__name__)

    vetted: list[Entry] = []
    for project_name in scopes:
        try:
            entries = await space.list_entries(project_name)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "proactive_candidates: list_entries(%r) failed (%s)",
                project_name,
                type(exc).__name__,
            )
            continue
        for entry in entries:
            if _is_vetted_space_entry(entry, now=now, max_age_seconds=max_age_seconds):
                vetted.append(entry)

    if not vetted:
        return []

    vetted.sort(key=lambda entry: _space_entry_sort_key(entry, now=now), reverse=True)
    fetch_cap = max_items * 2
    notes: list[dict[str, Any]] = []
    for stub in vetted[:fetch_cap]:
        try:
            full_entry = await space.read_entry(stub.id, project=stub.project)
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "proactive_candidates: read_entry(%r, %r) failed (%s)",
                stub.id,
                stub.project,
                type(exc).__name__,
            )
            continue
        if full_entry is None:
            continue
        if not _is_vetted_space_entry(full_entry, now=now, max_age_seconds=max_age_seconds):
            continue
        summary = _summarize_space_entry(full_entry)
        if not summary:
            continue
        title = _clean_line(full_entry.title or full_entry.id, max_tokens=24)
        project_key = full_entry.project or "_global"
        notes.append(
            {
                "id": f"space:{project_key}:{full_entry.id}",
                "entry_id": full_entry.id,
                "kind": "space_note",
                "entry_type": full_entry.type,
                "project": full_entry.project or "",
                "title": title,
                "summary": summary,
                "updated": full_entry.updated or full_entry.created or "",
                "confidence": full_entry.confidence or "",
            }
        )
    return notes


async def collect_proactive_candidates(
    host: Any,
    *,
    lanlan_name: str,
    now: float | None = None,
    max_task_results: int = PROACTIVE_NEKOPOWER_MAX_TASK_RESULTS,
    max_space_notes: int = PROACTIVE_NEKOPOWER_MAX_SPACE_NOTES,
) -> dict[str, list[dict[str, Any]]]:
    """Collect bounded, read-only NekoPower candidates for proactive chat."""
    current_time = time.time() if now is None else float(now)
    task_results = await _collect_task_results(
        host,
        lanlan_name=lanlan_name,
        now=current_time,
        max_items=max_task_results,
    )
    space_notes = await _collect_space_notes(
        host,
        now=current_time,
        max_items=max_space_notes,
    )
    return {
        "task_results": task_results,
        "space_notes": space_notes,
    }


class _ReadOnlyLedger(Ledger):
    """Non-mutating ``Ledger`` facade for disk inspection without host startup.

    Overrides ``run`` to open SQLite with ``mode=ro`` and ``PRAGMA query_only``
    on demand, avoiding ``Ledger._open()`` schema migrations, reconciliation,
    or background task startup. Note that SQLite in WAL mode may still open
    ``-wal``/``-shm`` sidecar files in a writable data directory; the guarantee
    here is that ledger rows are never modified and the host is never started.
    """

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self._ro_path = Path(path)

    async def run(self, fn: Any) -> Any:
        def _work() -> Any:
            uri = f"{self._ro_path.resolve().as_uri()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA query_only = ON")
                return fn(conn)
            finally:
                conn.close()

        return await asyncio.to_thread(_work)


async def collect_proactive_candidates_from_disk(
    *,
    lanlan_name: str,
    root: Any = None,
    now: float | None = None,
    max_task_results: int = PROACTIVE_NEKOPOWER_MAX_TASK_RESULTS,
    max_space_notes: int = PROACTIVE_NEKOPOWER_MAX_SPACE_NOTES,
) -> dict[str, list[dict[str, Any]]]:
    """Read proactive candidates directly from disk without constructing ``NekoPowerHost``.

    Opens neither background workers nor deferred-task timers; touches only
    existing ledger / space paths in read-only mode.
    """
    from types import SimpleNamespace

    from nekopower.host.space.manager import TaskAgentSpace

    def _resolve_paths() -> tuple[Path, Path, bool, bool]:
        host_paths = HostPaths(root)
        ledger_db = host_paths.ledger_db()
        space_root = host_paths.space().root
        return ledger_db, space_root, ledger_db.exists(), space_root.exists()

    ledger_db, space_root, has_ledger, has_space = await asyncio.to_thread(_resolve_paths)
    if not has_ledger and not has_space:
        return {"task_results": [], "space_notes": []}

    ro_ledger = _ReadOnlyLedger(ledger_db) if has_ledger else None
    ro_space = (
        TaskAgentSpace(lambda: HostPaths(root).space())
        if has_space
        else None
    )
    return await collect_proactive_candidates(
        SimpleNamespace(ledger=ro_ledger, space=ro_space),
        lanlan_name=lanlan_name,
        now=now,
        max_task_results=max_task_results,
        max_space_notes=max_space_notes,
    )
