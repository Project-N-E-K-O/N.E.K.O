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

"""Precomputed compaction sidecar (``precompact.json``) for task agent sessions.

Writing a summary into ``precompact.json`` rather than mutating
``transcript.jsonl`` solves two orthogonal problems:

1. **Idle warm pre-compaction (Decision 1 Option A)**: a session idle near the
   end of its provider's prompt-cache TTL can summarize while cache is still
   warm (0.1x read price) without destroying the live transcript. If the user
   resumes before ``expires_at``, the sidecar is discarded and the resumed
   request still hits the warm cache. If the user returns after ``expires_at``,
   the sidecar is applied immediately in <0.2s with zero extra LLM latency.
2. **Active-run 80% background precompute**: when a running session nears its
   compaction threshold, a background summary is written to ``precompact.json``
   and consumed synchronously when the session later crosses the threshold,
   stitching any newer tail messages after the summarized prefix.
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from nekopower.runtime.context import Compaction, Row, summary_message

logger = logging.getLogger(__name__)

PRECOMPACT_FILE = "precompact.json"
_SIDECAR_VERSION = 1

PrecompactSource = Literal["idle", "active"]


@dataclass(frozen=True, slots=True)
class PrecompactSidecar:
    """One precomputed summary waiting beside ``transcript.jsonl``."""

    created_at: float
    expires_at: float | None
    anchor_entry_id: str
    tail_entry_id: str
    replaced_entry_ids: tuple[str, ...]
    stored_summary: str
    tokens_before: int
    model: str
    source: PrecompactSource = "idle"
    complete: bool = True
    # Sorted normalized paths of space notes already withdrawn when this sidecar
    # was generated; None for legacy sidecars written before this field existed.
    withdrawn_notes: tuple[str, ...] | None = None
    # Exact transcript entry IDs handed to the summarizer when generating this
    # sidecar (used to re-check space-note withdrawal on the exact same scope);
    # None for legacy sidecars written before this field existed.
    summary_entry_ids: tuple[str, ...] | None = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "version": _SIDECAR_VERSION,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "anchor_entry_id": self.anchor_entry_id,
            "tail_entry_id": self.tail_entry_id,
            "replaced_entry_ids": list(self.replaced_entry_ids),
            "stored_summary": self.stored_summary,
            "tokens_before": self.tokens_before,
            "model": self.model,
            "source": self.source,
            "complete": self.complete,
        }
        if self.withdrawn_notes is not None:
            payload["withdrawn_notes"] = list(self.withdrawn_notes)
        if self.summary_entry_ids is not None:
            payload["summary_entry_ids"] = list(self.summary_entry_ids)
        return payload

    @classmethod
    def from_json(cls, raw: Any) -> PrecompactSidecar | None:
        if not isinstance(raw, dict) or raw.get("version") != _SIDECAR_VERSION:
            return None
        try:
            created_at = float(raw["created_at"])
            raw_expires = raw.get("expires_at")
            expires_at = float(raw_expires) if raw_expires is not None else None
            if not math.isfinite(created_at) or (expires_at is not None and not math.isfinite(expires_at)):
                return None
            raw_anchor = raw["anchor_entry_id"]
            raw_tail = raw["tail_entry_id"]
            raw_replaced = raw["replaced_entry_ids"]
            raw_summary = raw["stored_summary"]
            if (
                not isinstance(raw_anchor, str)
                or not isinstance(raw_tail, str)
                or not isinstance(raw_summary, str)
                or not isinstance(raw_replaced, list)
                or not all(isinstance(item, str) and item for item in raw_replaced)
            ):
                return None
            anchor = raw_anchor
            tail = raw_tail
            replaced = tuple(raw_replaced)
            summary = raw_summary
            raw_tokens = raw["tokens_before"]
            if isinstance(raw_tokens, bool) or (
                isinstance(raw_tokens, float) and not math.isfinite(raw_tokens)
            ):
                return None
            tokens_before = int(raw_tokens)
            model = str(raw.get("model") or "")
            source = raw.get("source", "idle")
            if source not in ("idle", "active"):
                return None
            complete = bool(raw.get("complete", True))
            raw_withdrawn = raw.get("withdrawn_notes")
            withdrawn_notes: tuple[str, ...] | None
            if raw_withdrawn is None:
                withdrawn_notes = None
            elif isinstance(raw_withdrawn, list) and all(isinstance(item, str) for item in raw_withdrawn):
                withdrawn_notes = tuple(sorted(raw_withdrawn))
            else:
                return None
            raw_summary_ids = raw.get("summary_entry_ids")
            summary_entry_ids: tuple[str, ...] | None
            if raw_summary_ids is None:
                summary_entry_ids = None
            elif (
                isinstance(raw_summary_ids, list)
                and raw_summary_ids
                and all(isinstance(item, str) and item for item in raw_summary_ids)
            ):
                summary_entry_ids = tuple(raw_summary_ids)
            else:
                return None
        except (KeyError, TypeError, ValueError, OverflowError):
            return None
        if not anchor or not tail or not replaced or not summary.strip():
            return None
        return cls(
            created_at=created_at,
            expires_at=expires_at,
            anchor_entry_id=anchor,
            tail_entry_id=tail,
            replaced_entry_ids=replaced,
            stored_summary=summary,
            tokens_before=tokens_before,
            model=model,
            source=source,
            complete=complete,
            withdrawn_notes=withdrawn_notes,
            summary_entry_ids=summary_entry_ids,
        )


def sidecar_path(session_dir: Path) -> Path:
    return session_dir / PRECOMPACT_FILE


def write_precompact(session_dir: Path, sidecar: PrecompactSidecar) -> None:
    """Atomically persist ``precompact.json``. Blocking (call via ``asyncio.to_thread``)."""
    from utils.file_utils import atomic_write_json

    session_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(sidecar_path(session_dir), sidecar.to_json())


def read_precompact(session_dir: Path) -> PrecompactSidecar | None:
    """Read and validate ``precompact.json``, returning None if absent or corrupt. Blocking."""
    path = sidecar_path(session_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.debug("ignoring unreadable precompact sidecar at %s", path, exc_info=True)
        return None
    return PrecompactSidecar.from_json(raw)


def clear_precompact(session_dir: Path) -> bool:
    """Remove ``precompact.json`` if present. Returns True if a file was removed. Blocking."""
    path = sidecar_path(session_dir)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        logger.debug("removing precompact sidecar at %s failed", path, exc_info=True)
        return False


def sidecar_is_warm_early_return(sidecar: PrecompactSidecar, *, now: float | None = None) -> bool:
    """Return True when an idle sidecar's provider cache is still warm (caller should discard it)."""
    if sidecar.source != "idle" or sidecar.expires_at is None:
        return False
    current = time.time() if now is None else now
    return current < sidecar.expires_at


def sidecar_is_valid_for_rows(
    sidecar: PrecompactSidecar,
    rows: Sequence[Row],
    *,
    current_model: str,
) -> bool:
    """Return True when ``sidecar`` still matches ``current_model`` and every replaced entry in ``rows``."""
    if sidecar.model and current_model and sidecar.model != current_model:
        return False
    if not rows:
        return False
    id_to_index = {row.entry_id: idx for idx, row in enumerate(rows)}
    anchor_idx = id_to_index.get(sidecar.anchor_entry_id)
    if anchor_idx is None:
        return False
    last_idx = -1
    for entry_id in sidecar.replaced_entry_ids:
        idx = id_to_index.get(entry_id)
        if idx is None or idx <= last_idx:
            return False
        last_idx = idx
    return last_idx <= anchor_idx


def apply_precompact_to_rows(
    sidecar: PrecompactSidecar,
    rows: Sequence[Row],
    *,
    current_model: str,
    new_entry_id: Callable[[], str],
    tokens_before: int | None = None,
) -> Compaction | None:
    """Apply ``sidecar`` to ``rows`` if every replaced entry is still intact and model matches.

    Returns a ``Compaction`` ready to replace ``transcript`` and be persisted
    to ``transcript.jsonl``, or ``None`` if the sidecar is stale or mismatched
    (e.g. model switched, transcript shrank/rewrote, or anchor disappeared).
    """
    if sidecar.model and current_model and sidecar.model != current_model:
        return None
    if not rows:
        return None
    row_ids = [row.entry_id for row in rows]
    id_to_index = {entry_id: idx for idx, entry_id in enumerate(row_ids)}
    if sidecar.anchor_entry_id not in id_to_index:
        return None
    # Every replaced entry must still appear in the exact original relative order
    # at or before the anchor.
    last_idx = -1
    for entry_id in sidecar.replaced_entry_ids:
        idx = id_to_index.get(entry_id)
        if idx is None or idx <= last_idx:
            return None
        last_idx = idx
    if last_idx > id_to_index[sidecar.anchor_entry_id]:
        return None
    # Reject if the conversation shrank by more than 50% since precomputation.
    if sidecar.tokens_before > 0 and tokens_before is not None and tokens_before < sidecar.tokens_before * 0.5:
        return None

    replaced_set = set(sidecar.replaced_entry_ids)
    summary_row = Row(new_entry_id(), "summary", summary_message(sidecar.stored_summary))
    new_rows: list[Row] = []
    inserted = False
    for row in rows:
        if row.entry_id in replaced_set:
            if not inserted:
                new_rows.append(summary_row)
                inserted = True
            continue
        new_rows.append(row)
    if not inserted:
        return None
    return Compaction(
        rows=new_rows,
        summary_row=summary_row,
        stored_summary=sidecar.stored_summary,
        replaced_entry_ids=list(sidecar.replaced_entry_ids),
        tokens_before=sidecar.tokens_before if tokens_before is None else tokens_before,
        usage=None,
        complete=sidecar.complete,
    )
