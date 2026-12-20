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

"""Memory archive ZIP exporter (user keepsake & redacted developer diagnostics).

Two explicit export modes:
- ``keepsake``: Warm human-readable ``OUR_MEMORIES.md`` plus raw JSON copies of
  long-term memory files for personal backup.
- ``diagnostics``: Redacted technical bundle (``overview.json``, ``star_map.json``,
  ``lineage_graph.json``, ``manifest.json``) with regex PII/secret scrubbing and
  zero raw conversation transcripts (never includes ``recent.json`` or
  ``time_indexed.db``).
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import stat
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from memory.archive_shards import (
    FACT_ARCHIVE_LEGACY_FILENAME,
    LEGACY_ARCHIVE_RECEIPTS,
    archive_read_paths,
    is_fact_archive_relative,
)
from utils.archive_layout import archive_source_stamp, read_flat_archive_for_export, read_flat_archive_receipt
from utils.config_manager import get_config_manager
from utils.file_utils import read_bytes_tolerating_replace

from .imprint import build_memory_overview
from .lineage import build_full_lineage_graph
from .star_map import build_star_map

_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # OpenAI / Anthropic / Google / generic bearer/Basic auth & API keys
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)\b((?:authorization\s*:\s*)?(?:bearer|basic)\s+)[^\s,\"']+"), r"\1[REDACTED_TOKEN]"),
    # Quoted or unquoted simple/compound credential keys (e.g. "token": "...", access_token=..., openai_api_key: ...)
    (
        re.compile(
            r"""(?i)(?<![A-Za-z0-9_])(["']?[A-Za-z0-9_-]*?(?:api[_-]?key|secret|token|password|passwd|pwd)["']?)\s*([:=])\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;\])}'"]+)"""
        ),
        r"\1\2[REDACTED]",
    ),
    # Email addresses
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    # Phone numbers (CN 11-digit mobile & international formats)
    (re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)"), "[REDACTED_PHONE]"),
    (re.compile(r"(?<!\d)\+\d{1,3}[- ]\d{2,4}[- ]\d{3,4}[- ]\d{3,4}(?!\d)"), "[REDACTED_PHONE]"),
    # Windows/POSIX home user paths
    (re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s\"']+"), r"C:\\Users\\[REDACTED_USER]"),
    (re.compile(r"/(?:Users|home)/[^/\s\"']+"), "/home/[REDACTED_USER]"),
)

_SENSITIVE_DICT_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|secret|access[_-]?token|refresh[_-]?token|csrf[_-]?token|auth[_-]?token|token|password|passwd|pwd|authorization|cookie|private[_-]?key)(?:$|[_-])"
)
_NON_SENSITIVE_TOKEN_METRIC_RE = re.compile(
    r"(?i)(?:token[_-]?(?:count|limit|budget|max|min|usage|used|len|length)|(?:max|min|total|input|output|prompt|completion)[_-]?tokens?)$"
)

_KEEPSAKE_RAW_FILES: tuple[str, ...] = (
    "persona.json",
    "reflections.json",
    "facts.json",
    "persona_corrections.json",
    "user_directives.json",
    "imprint_notes_cache.json",
    # Shared-experience cards (memory/experiences.py); their cold shards are added below.
    "shared_experiences.json",
)


_ArchiveRevision = tuple[int, ...] | bytes


@dataclass(frozen=True)
class _ArchiveView:
    legacy: dict[str, tuple[_ArchiveRevision, dict | None]]
    folders: dict[str, tuple[int, int] | None]
    shards: dict[str, _ArchiveRevision]


def _archive_revision(path: Path) -> _ArchiveRevision | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    stamp = archive_source_stamp(path)
    if stamp is not None:
        return tuple(stamp)
    # Some Windows volumes cannot report a reliable file change time.
    return hashlib.sha256(read_bytes_tolerating_replace(path)).digest()


def _archive_view(directory: Path) -> _ArchiveView:
    """Capture both migration directories, even if no flat files remain.

    Use the original receipts for selection. A restore can move a directory
    away and back without changing its marker's file stamp. Ignore incidental
    changes to directory timestamps, such as staging a temporary file.
    """
    legacy, folders, shards = {}, {}, {}
    for name, marker in LEGACY_ARCHIVE_RECEIPTS.items():
        folder = (directory / marker).parent
        source = _archive_revision(directory / name)
        if source is not None:
            legacy[name] = (source, read_flat_archive_receipt(folder))
        try:
            info = folder.stat()
        except FileNotFoundError:
            folders[folder.name] = None
            continue
        folders[folder.name] = (info.st_dev, info.st_ino or info.st_ctime_ns)
        for path in archive_read_paths(str(folder)):
            shard = Path(path)
            revision = _archive_revision(shard)
            if revision is None:
                raise OSError("Archive changed during keepsake export")
            shards[shard.relative_to(directory).as_posix()] = revision
    return _ArchiveView(legacy, folders, shards)


def _read_export_shard(path: Path, revision: _ArchiveRevision) -> bytes:
    """Verify the opened file even if a folder was briefly exchanged."""
    with path.open("rb") as stream:
        if isinstance(revision, tuple):
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != revision[:5]:
                raise OSError("Archive changed during keepsake export")
        data = stream.read()
    if isinstance(revision, bytes) and hashlib.sha256(data).digest() != revision:
        raise OSError("Archive changed during keepsake export")
    return data


def _fact_rows(data: bytes) -> list:
    """Match the overview's best-effort JSON reads while preserving the raw backup."""
    try:
        rows = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):
        return []
    return rows if isinstance(rows, list) else []


def _is_sensitive_dict_key(key: str) -> bool:
    if _NON_SENSITIVE_TOKEN_METRIC_RE.search(key):
        return False
    return bool(_SENSITIVE_DICT_KEY_RE.search(key))


def redact_text(text: str) -> str:
    """Scrub likely secrets, emails, phone numbers, and local user paths."""
    out = str(text)
    for pattern, repl in _REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def redact_obj(obj: Any) -> Any:
    """Recursively apply ``redact_text`` and sensitive-key masking across JSON-serializable structures."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            ks = str(k)
            if _is_sensitive_dict_key(ks) and isinstance(v, str) and v.strip():
                out[ks] = "[REDACTED]"
            else:
                out[ks] = redact_obj(v)
        return out
    return obj


def _render_keepsake_markdown(character_name: str, overview: dict[str, Any]) -> str:
    imprint = overview.get("imprint") or {}
    stats = imprint.get("stats") or {}
    warm = imprint.get("warm_summary") or {}
    cached_note = warm.get("cached_note") if isinstance(warm, dict) else None
    note = cached_note if isinstance(cached_note, dict) else (warm if isinstance(warm, dict) else {})
    milestones = imprint.get("milestones") or []
    evolution = imprint.get("evolution") or []
    groups = (overview.get("memories") or {}).get("groups") or {}

    lines: list[str] = [
        f"# {character_name} — Our Memories",
        "",
        f"- Exported at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- Companion days: {stats.get('companion_days', 0)}",
        f"- Conversations remembered: {stats.get('total_messages', 0)}",
        f"- Shared facts: {stats.get('facts_total', 0)}",
        f"- Deep impressions left by you: {stats.get('imprint_persona_count', 0)}",
        "",
    ]

    if note.get("summary") or note.get("commentary") or note.get("blessing"):
        lines.append("## Relationship Note")
        lines.append("")
        if note.get("summary"):
            lines.append(f"> {note['summary']}")
            lines.append("")
        if note.get("commentary"):
            lines.append(str(note["commentary"]))
            lines.append("")
        if note.get("blessing"):
            lines.append(f"*{note['blessing']}*")
            lines.append("")

    section_titles = (
        ("about_you", "## What They Remember About You"),
        ("relationship", "## Our Bond & Inside Jokes"),
        ("growth", "## Growth Because of You"),
        ("other_people", "## People & Things Around You"),
    )
    for key, heading in section_titles:
        items = groups.get(key) or []
        if not items:
            continue
        lines.append(heading)
        lines.append("")
        for item in items:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            pin = " [Pinned]" if item.get("user_pinned") else ""
            lines.append(f"- {text}{pin}")
        lines.append("")

    if milestones:
        lines.append("## Milestones")
        lines.append("")
        for m in milestones:
            dt = str(m.get("created_at") or "")[:10]
            prefix = f"[{dt}] " if dt else ""
            lines.append(f"- {prefix}{m.get('text', '')}")
        lines.append("")

    if evolution:
        lines.append("## How Understanding Evolved")
        lines.append("")
        for ev in evolution:
            lines.append(f"- Before: {ev.get('previous_text', '')}")
            lines.append(f"  Now: {ev.get('current_text', '')}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def build_memory_export_zip(
    character_name: str,
    *,
    mode: str = "keepsake",
    memory_dir: Path | None = None,
) -> tuple[bytes, str]:
    """Synchronously assemble a keepsake or redacted diagnostics ZIP archive."""
    norm_mode = "diagnostics" if str(mode or "").strip().lower() == "diagnostics" else "keepsake"
    base = Path(memory_dir) if memory_dir is not None else Path(get_config_manager().memory_dir)
    char_dir = base / character_name

    # Compare revisions across the overview, the raw copies and the shard scan.
    # Migration may finish after a flat file has already gone into the ZIP.
    archives = _archive_view(char_dir) if norm_mode == "keepsake" else None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_char = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff-]+", "_", str(character_name)).strip("_") or "memory"

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if archives is not None:
            filename = f"{safe_char}_keepsake_{stamp}.zip"
            active_facts, archived_facts = [], []

            def write_raw(relative: str, data: bytes) -> None:
                # Use the exact bytes in the ZIP for counts and source references.
                # An independent directory scan can see an intermediate restore.
                zf.writestr(f"raw/{relative}", data)
                if relative == "facts.json":
                    active_facts.extend(_fact_rows(data))
                elif relative == FACT_ARCHIVE_LEGACY_FILENAME or is_fact_archive_relative(relative):
                    archived_facts.extend(_fact_rows(data))

            for fname in _KEEPSAKE_RAW_FILES:
                fpath = char_dir / fname
                if fpath.is_file():
                    write_raw(fname, fpath.read_bytes())
            for name, (revision, receipt) in archives.legacy.items():
                data = read_flat_archive_for_export(
                    char_dir / name, receipt=receipt,
                    expected_digest=revision if isinstance(revision, bytes) else None,
                )
                if data is not None:
                    write_raw(name, data)
                    del data  # Do not keep a large flat file alive through the shard scan.
            # Copy the exact manifest. Losing a listed shard is a failed export.
            for rel, revision in archives.shards.items():
                write_raw(rel, _read_export_shard(char_dir / rel, revision))
            overview = build_memory_overview(
                character_name, memory_dir=base, _packed_facts=(active_facts, archived_facts),
            )
            # Release decoded rows before copying the remaining cold storage.
            del active_facts, archived_facts
            md = _render_keepsake_markdown(character_name, overview)
            zf.writestr("OUR_MEMORIES.md", md.encode("utf-8"))
            zf.writestr(
                "overview.json",
                json.dumps(overview, ensure_ascii=False, indent=2).encode("utf-8"),
            )
            # The other kinds of cold storage retain their normal export path.
            from memory import cold_store
            for rel in sorted(cold_store.shard_relatives(str(char_dir))):
                if rel.partition("/")[0] not in archives.folders and cold_store.is_managed_relative(rel):
                    shard_path = char_dir / rel
                    if shard_path.is_file():
                        zf.writestr(f"raw/{rel}", shard_path.read_bytes())
            # Same for the shared-experience cards that aged out of the active file.
            from memory.experiences import cold_shard_relatives
            for rel in sorted(cold_shard_relatives(str(char_dir))):
                shard_path = char_dir / rel
                if shard_path.is_file():
                    zf.writestr(f"raw/{rel}", shard_path.read_bytes())
        else:
            overview = build_memory_overview(character_name, memory_dir=base)
            # Diagnostics filename uses a fixed non-PII prefix so raw character names
            # (which may contain sensitive identifiers) never leak into download headers.
            filename = f"neko_memory_diagnostics_redacted_{stamp}.zip"
            star_map = build_star_map(character_name, memory_dir=base)
            lineage_graph = build_full_lineage_graph(
                character_name,
                memory_dir=base,
                include_conversations=False,
            )
            manifest = {
                "schema_version": 1,
                "mode": "diagnostics_redacted",
                "exported_at": datetime.now().isoformat(),
                "character_name": character_name,
                "includes_raw_conversations": False,
                "redaction_applied": True,
                "files": ["manifest.json", "overview.json", "star_map.json", "lineage_graph.json"],
            }
            zf.writestr(
                "manifest.json",
                json.dumps(redact_obj(manifest), ensure_ascii=False, indent=2).encode("utf-8"),
            )
            zf.writestr(
                "overview.json",
                json.dumps(redact_obj(overview), ensure_ascii=False, indent=2).encode("utf-8"),
            )
            zf.writestr(
                "star_map.json",
                json.dumps(redact_obj(star_map), ensure_ascii=False, indent=2).encode("utf-8"),
            )
            zf.writestr(
                "lineage_graph.json",
                json.dumps(redact_obj(lineage_graph), ensure_ascii=False, indent=2).encode("utf-8"),
            )

    if archives is not None and _archive_view(char_dir) != archives:
        raise OSError("Archive changed during keepsake export")
    return buf.getvalue(), filename


async def abuild_memory_export_zip(
    character_name: str,
    *,
    mode: str = "keepsake",
    memory_dir: Path | None = None,
) -> tuple[bytes, str]:
    """Non-blocking async wrapper around ``build_memory_export_zip``."""
    return await asyncio.to_thread(
        build_memory_export_zip,
        character_name,
        mode=mode,
        memory_dir=memory_dir,
    )
