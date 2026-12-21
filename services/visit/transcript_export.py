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


"""Select and reconcile an account's authorized visit transcript copies."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from .runtime.history import SIDE_RANK

# An unreadable row has no reliable (lp, side) key, so later merges cannot
# prove that they recovered it. Keep its count beside the surviving document.
PersistedCopy = tuple[dict, int]
PersistedCopies = tuple[PersistedCopy | None, PersistedCopy | None]
LocalResult = tuple[dict | None, dict | None]

_SPEAKER_KIND = {"own_cat": "cat", "peer_cat": "cat", "own_human": "human", "peer_human": "human"}


def _local_line(line_id: Any, record: Mapping[str, Any], frame: Mapping[str, Any] | None = None) -> dict:
    side = record.get("side")
    return {
        "line_id": line_id if isinstance(line_id, str) and line_id else f"{side}:{record.get('lp')}",
        "lp": record.get("lp"), "side": side,
        "speaker_kind": _SPEAKER_KIND.get(str(record.get("from") or "")),
        # Persisted transcripts omit recipients/emitted-chunk counts, available only in still-resident push rows.
        "addressee": (frame or {}).get("addressee"), "i_done": (frame or {}).get("i_done"),
        "ts": record.get("ts"), "text": record.get("text"), "truncated": bool(record.get("truncated")),
    }


async def memory_transcript(rt: Any, *, peer_forgotten: Callable[[], Awaitable[bool]]) -> dict:
    """Capture live frames before awaiting the host's current peer-visibility decision."""
    lines = []
    for record in rt.transcript_records():
        frame = rt.visit_line_payload_from_record(record)
        lines.append(_local_line(frame.get("line_id"), record, frame))
    # Just-ended visits still in memory also hide peer identity after forgetting this person.
    peer = None if rt.peer is None or await peer_forgotten() else rt.peer
    out = {
        "visit_id": rt.visit_id,
        "peer_short_id": peer.short_id if peer else None,
        "peer_uid": peer.uid if peer else None,
        "started_at": rt.started_at_wall,
        "transport": rt.creds.transport if rt.creds else None,
        "lines": lines, "anomalies": rt.anomaly_count(), "source": "memory",
    }
    if rt.ended_at_mono is not None:
        out["ended_at"] = rt.wall() - max(0.0, rt.clock() - rt.ended_at_mono)
    return out


def spool_transcript(
    visit_id: str,
    header: Mapping[str, Any],
    lines: Iterable[Mapping[str, Any]],
    *,
    short_code: Callable[[str], str],
    transport: str | None,
    pending: PersistedCopy | None,
    anomalies: int,
) -> dict:
    """Shape an already owner-checked spool, keeping erased peer fields empty."""
    peer_uid = header.get("peer_uid")
    peer_uid = peer_uid if isinstance(peer_uid, str) and peer_uid else None  # Erased after forgetting this person.
    if transport is None and pending is not None:
        transport = pending[0].get("transport")
    return {
        "visit_id": visit_id,
        "peer_short_id": short_code(peer_uid) if peer_uid else None,
        "peer_uid": peer_uid,
        "started_at": header.get("started_at"),
        "transport": transport,
        "lines": [_local_line(line.get("ln"), line) for line in lines],
        "anomalies": anomalies,
        "source": "spool",
    }


def _line_key(line: Mapping[str, Any]) -> tuple:
    return line["lp"], line["side"]


def _merge_lines(base: list, more: list, *, local_shape: bool) -> list:
    """``base`` plus the rows of ``more`` whose ``(lp, side)`` it lacks, in ``(lp, side_rank)`` order.

    ``more`` rows are compact (``{lp, side, from, ts, text, truncated}``); with
    ``local_shape`` they are converted to the local full line shape first.
    """
    have = {_line_key(line) for line in base}
    extra = []
    for row in more:
        key = _line_key(row)
        if key not in have:
            have.add(key)
            extra.append(_local_line(None, row) if local_shape else dict(row))
    if not extra:
        return list(base)
    return sorted(list(base) + extra, key=lambda line: (line["lp"], SIDE_RANK.get(line["side"], 2)))


async def local_transcript(
    visit_id: str,
    *,
    read_memory: Callable[[], Awaitable[dict | None]],
    read_persisted: Callable[[], Awaitable[PersistedCopies]],
) -> LocalResult:
    """Return (complete, partial). A complete result needs no cloud request."""
    live = await read_memory()
    if live is not None:
        return live, None

    spooled, pending = await read_persisted()
    if spooled is not None:
        doc, dropped = spooled
        if pending is not None:
            # Independently written ledgers can each miss a different row.
            upload, missing = pending
            lines = _merge_lines(doc["lines"], upload["request"]["lines"], local_shape=True)
            doc = {**doc, "lines": lines}
            dropped = max(dropped, missing)
        if dropped:
            return None, {**doc, "dropped_lines": dropped}
        # A settled spool can lack rows even when none were corrupt.
        return (None, doc) if pending is None else (doc, None)

    if pending is None:
        return None, None
    upload, dropped = pending
    request = upload["request"]
    body = {"source": "upload", "visit_id": visit_id, "role": request["role"], "lines": request["lines"]}
    return (None, {**body, "dropped_lines": dropped}) if dropped else (body, None)


def merge_cloud(partial: dict | None, cloud: dict | None) -> dict | None:
    """Fill local gaps without replacing metadata, local rows or unknown drop counts."""
    if cloud is None:
        return partial
    if partial is None:
        return cloud
    merged = _merge_lines(partial["lines"], cloud["lines"], local_shape=partial.get("source") == "spool")
    return {**partial, "lines": merged}
