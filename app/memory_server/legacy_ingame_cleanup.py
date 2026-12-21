"""Resumable offline cleanup of legacy in-game gameplay facts.

Runs for a character's organizer during idle maintenance:

1. Scans pre-cutoff private facts (live + searchable archived shards) in
   chronological batches with a two-gate model check (no keyword pre-filter).
2. Unifies variant titles of the same game (Stage 1.5), validates against
   hallucinated titles, and groups gameplay facts per canonical game title.
3. Takes a full character-directory backup once lazily before the first
   on-disk mutation, synthesizes isolated historical shared-experience cards
   (``source='legacy_cleanup'``, ``upsert_key='legacy:<norm>'``), immediately
   warms up card embeddings when enabled, cold-archives the consolidated raw
   facts (``arbitration_reason='legacy_ingame_cleanup'``, no ``superseded_by``),
   and retires newly orphaned ``pending`` reflections under
   ``ingame_or_plot_detail``.
4. Publishes ``maintenance.legacyIngameCleanup = 1`` into
   ``long_term_portable.json`` and uses a lightweight stat-signature check plus
   ``judgedIds`` / ``cutoffAt`` ledger in ``legacy_ingame_cleanup.json`` so
   steady-state idle ticks do zero JSON parsing and zero LLM calls while
   catching up incrementally on newly synced pre-cutoff facts.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4
import weakref

from config import (
    EVIDENCE_EXTRACT_FACTS_MODEL_TIER,
    LEGACY_INGAME_ALIAS_INPUT_MAX_TOKENS,
    LEGACY_INGAME_BACKUP_RETENTION_DAYS,
    LEGACY_INGAME_BATCH_SIZE,
    LEGACY_INGAME_FACT_INPUT_MAX_TOKENS,
    LEGACY_INGAME_JUDGE_PROMPT_MAX_TOKENS,
    LEGACY_INGAME_LLM_TIMEOUT_SECONDS,
    LEGACY_INGAME_MERGE_INPUT_MAX_TOKENS,
)
from memory import cold_store, legacy_ingame_cleanup, organizer
from memory._embeddings.schema import EmbeddingPurpose
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

from . import runtime

logger = get_module_logger(__name__, "Memory")

MAX_FAILURES = 3

# Per-character steady-state entry when `stage == 'done'` and no unjudged
# pre-cutoff candidates remain: {"sig", "local_version", "remote_confirmed", "prune_due_at"}.
_CLEAN_SIGNATURES: dict[str, dict[str, Any]] = {}

# Per-event-loop per-character locks serializing disk/store transitions while
# slow LLM awaits run unlocked behind monotonic restore-epoch checks.
_CLEANUP_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_ACTIVE_RUNS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[str]] = (
    weakref.WeakKeyDictionary()
)
_RESTORE_EPOCHS: dict[str, int] = {}


def _get_cleanup_alock(name: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _CLEANUP_LOCKS.setdefault(loop, {})
    lock = per_loop.get(name)
    if lock is None:
        lock = asyncio.Lock()
        per_loop[name] = lock
    return lock


def _get_active_runs() -> set[str]:
    loop = asyncio.get_running_loop()
    active = _ACTIVE_RUNS.get(loop)
    if active is None:
        active = set()
        _ACTIVE_RUNS[loop] = active
    return active


def _current_restore_epoch(name: str) -> int:
    return _RESTORE_EPOCHS.get(name, 0)


def clear_steady_state_cache(name: str | None = None) -> None:
    """Drop cached clean-state signatures (all characters when ``name`` is None)."""
    if name is None:
        _CLEAN_SIGNATURES.clear()
    else:
        _CLEAN_SIGNATURES.pop(name, None)


def _directory(name: str) -> Path:
    return Path(runtime._config_manager.memory_dir) / name


def _facts_file_path(name: str, directory: Path) -> Path:
    fn = getattr(runtime.fact_store, "_facts_path", None)
    if callable(fn):
        return Path(fn(name))
    return directory / "facts.json"


def _facts_archive_legacy_path(name: str, directory: Path) -> str:
    fn = getattr(runtime.fact_store, "_facts_archive_path", None)
    if callable(fn):
        return str(fn(name))
    return str(directory / "facts_archive.json")


def _read_archive(name: str) -> list[dict]:
    from memory.archive_shards import read_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity

    directory = _directory(name)
    legacy_path = _facts_archive_legacy_path(name, directory)
    return read_fact_archive_sync(
        str(directory),
        strict=True,
        identity_fn=_fact_scoped_identity,
        legacy_path=legacy_path,
    )


def _compute_clean_signature(name: str, directory: Path) -> tuple:
    from memory.archive_shards import fact_archive_file_paths

    paths: list[Path] = [
        _facts_file_path(name, directory),
        *(
            Path(path)
            for path in fact_archive_file_paths(
                str(directory),
                legacy_path=_facts_archive_legacy_path(name, directory),
            )
        ),
        directory / legacy_ingame_cleanup.MARKER,
        directory / "long_term_portable.json",
    ]
    stats: list[tuple[str, int, int, int]] = []
    for path in paths:
        try:
            st = os.stat(path)
            stats.append((str(path), int(st.st_ino), int(st.st_size), int(st.st_mtime_ns)))
        except OSError:
            stats.append((str(path), -1, -1, -1))
    in_mem_len = len(runtime.fact_store._facts.get(name, ())) if hasattr(runtime.fact_store, "_facts") else -1
    return (in_mem_len, tuple(stats))


def _save_marker(directory: Path, marker: dict) -> None:
    from utils.cloudsave_runtime import cloudsave_writable_transaction

    target = directory / legacy_ingame_cleanup.MARKER
    with cloudsave_writable_transaction(runtime._config_manager, operation="save", target=target):
        atomic_write_json(target, marker, ensure_ascii=False, indent=2)


async def _publish_marker(name: str, capture_domain: str | None) -> bool:
    """Publish ``maintenance.legacyIngameCleanup = 1`` into ``long_term_portable.json``."""
    directory = _directory(name)
    state_path = directory / "long_term_portable.json"

    def _has_unpublished() -> bool:
        return (
            legacy_ingame_cleanup.local_version(directory)
            <= legacy_ingame_cleanup.published_version(directory)
            or not state_path.exists()
        )

    if await asyncio.to_thread(_has_unpublished):
        return False

    def _save() -> None:
        from utils.cloudsave_runtime import cloudsave_writable_transaction

        with cloudsave_writable_transaction(runtime._config_manager, operation="save", target=state_path):
            state = json.loads(state_path.read_text(encoding="utf-8"))
            if state == []:
                state = {}
            maintenance = state.setdefault("maintenance", {})
            local = legacy_ingame_cleanup.local_version(directory)
            existing = maintenance.get(legacy_ingame_cleanup.MAINTENANCE_KEY)
            current = existing if type(existing) is int else 0
            maintenance[legacy_ingame_cleanup.MAINTENANCE_KEY] = max(local, current)
            atomic_write_json(state_path, state, ensure_ascii=False, indent=2)

    from memory.recent import _await_recent_mutation_to_completion
    from .long_term_sync import aqueue_capture_after_extraction

    await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
    async with runtime.fact_store._get_persist_alock(name):
        await _await_recent_mutation_to_completion(_save)
    return True


async def _owe_until_confirmed(
    name: str,
    directory: Path,
    *,
    capture_domain: str | None,
    local_ver: int | None = None,
) -> bool:
    """Re-queue sync capture until confirmed remote snapshot reaches local version.

    Returns ``True`` only when the remote confirmed maintenance version already
    covers ``local_ver``.
    """
    from . import long_term_sync

    local = local_ver if local_ver is not None else await asyncio.to_thread(
        legacy_ingame_cleanup.local_version, directory,
    )
    if local <= 0:
        return False
    try:
        confirmed = await asyncio.to_thread(long_term_sync.confirmed_maintenance, name)
    except Exception:  # noqa: BLE001 - idle round will retry safely
        return False
    if confirmed is None:
        return False
    remote_val = confirmed.get(legacy_ingame_cleanup.MAINTENANCE_KEY)
    remote = remote_val if type(remote_val) is int else 0
    if remote < local:
        await long_term_sync.aqueue_capture_after_extraction(name, expected_domain=capture_domain)
        return False
    return True


def _next_backup_prune_due(directory: Path, finished_at: str | None) -> datetime | None:
    """Return earliest timestamp when remaining cleanup backups become eligible for pruning."""
    if not finished_at:
        return None
    finished_dt = legacy_ingame_cleanup._parse_local_datetime(finished_at)
    if finished_dt is None:
        return None
    backup_root = directory / legacy_ingame_cleanup.BACKUP_DIR
    if not backup_root.is_dir():
        return None
    backup_dts: list[datetime] = []
    for entry in backup_root.iterdir():
        if (
            not entry.is_dir()
            or not entry.name.startswith(legacy_ingame_cleanup.BACKUP_PREFIX)
            or entry.name.endswith(".partial")
        ):
            continue
        try:
            backup_dts.append(legacy_ingame_cleanup.backup_entry_timestamp(entry))
        except OSError:
            continue
    if not backup_dts:
        return None
    retention = max(0, int(LEGACY_INGAME_BACKUP_RETENTION_DAYS))
    return max(min(backup_dts), finished_dt) + timedelta(days=retention)


def _detect_prompt_lang(sample_text: str) -> str:
    from memory.fact_dedup import _detect_fact_dedup_prompt_language
    from utils.language_utils import get_global_language_full

    return _detect_fact_dedup_prompt_language(sample_text, ui_language=get_global_language_full())


async def _resolve_master_name(lang: str) -> str:
    from config.prompts.prompts_memory import get_neutral_human_label

    cm = runtime._config_manager
    if cm is not None and hasattr(cm, "aget_character_data"):
        try:
            data = await cm.aget_character_data()
            if isinstance(data, (tuple, list)) and len(data) >= 5 and isinstance(data[4], dict):
                human = str(data[4].get("human") or "").strip()
                if human:
                    return human
        except Exception:  # noqa: BLE001 - fall back to neutral label
            pass
    return get_neutral_human_label(lang)


def _format_judge_prompt_sync(batch: list[dict]) -> tuple[str, str, set[str]]:
    from utils.tokenize import truncate_to_tokens

    lines: list[str] = []
    truncated_ids: set[str] = set()
    for idx, row in enumerate(batch):
        day = legacy_ingame_cleanup.row_local_day(row) or "unknown"
        subject = " ".join(str(row.get("entity") or "user").split()).strip() or "user"
        raw_text = " ".join(str(row.get("text") or "").split()).strip()
        clipped = truncate_to_tokens(raw_text, LEGACY_INGAME_FACT_INPUT_MAX_TOKENS)
        if clipped != raw_text and isinstance(row.get("id"), str) and row.get("id"):
            truncated_ids.add(row["id"])
        lines.append(f"[{idx}] [{day}] ({subject}) {clipped}")
    joined = "\n".join(lines)
    lang = _detect_prompt_lang(joined)
    prompt = legacy_ingame_cleanup.render_legacy_ingame_judge_prompt(
        lang, count=len(batch), facts_text=joined,
    )
    return lang, prompt, truncated_ids


async def _judge_batch(name: str, batch: list[dict]) -> dict[str, dict] | None:
    """Classify a chronological batch through the two-gate check, halving on token overflow."""
    from utils.tokenize import acount_tokens

    if not batch:
        return {}
    _lang, prompt, truncated_ids = await asyncio.to_thread(_format_judge_prompt_sync, batch)
    if await acount_tokens(prompt) > LEGACY_INGAME_JUDGE_PROMPT_MAX_TOKENS and len(batch) > 1:
        mid = len(batch) // 2
        first = await _judge_batch(name, batch[:mid])
        if first is None:
            return None
        second = await _judge_batch(name, batch[mid:])
        return None if second is None else {**first, **second}

    raw = await runtime.fact_store._allm_call_with_retries(
        prompt,
        name,
        tier=EVIDENCE_EXTRACT_FACTS_MODEL_TIER,
        call_type="memory_legacy_ingame_judge",
        timeout=LEGACY_INGAME_LLM_TIMEOUT_SECONDS,
        parse_max_retries=1,
    )
    if isinstance(raw, dict) and len(raw) == 1:
        only_val = next(iter(raw.values()))
        if isinstance(only_val, list):
            raw = only_val
    decisions = legacy_ingame_cleanup.validate_batch_decisions(
        batch, raw, truncated_ids=truncated_ids,
    )
    return decisions


def _format_alias_prompt_sync(unique_titles: list[str]) -> str:
    from utils.tokenize import truncate_to_tokens

    joined = truncate_to_tokens("\n".join(unique_titles), LEGACY_INGAME_ALIAS_INPUT_MAX_TOKENS)
    lang = _detect_prompt_lang(joined)
    return legacy_ingame_cleanup.render_legacy_ingame_alias_unify_prompt(lang, titles_text=joined)


async def _unify_aliases(
    name: str,
    titles: list[str],
    *,
    established_titles: list[str] | tuple[str, ...] = (),
) -> dict[str, str]:
    """Unify variant titles of the same game (Stage 1.5), preserving established canonical titles."""
    cleaned_inputs = [
        t for t in dict.fromkeys(legacy_ingame_cleanup.clean_game_title(x) for x in titles) if t
    ]
    cleaned_established = [
        t
        for t in dict.fromkeys(
            legacy_ingame_cleanup.clean_game_title(x) for x in established_titles
        )
        if t
    ]
    base_map = legacy_ingame_cleanup.pre_merge_compatible_titles(
        cleaned_inputs,
        established_titles=cleaned_established,
    )
    established_canon = list(
        dict.fromkeys(base_map[t] for t in cleaned_established if t in base_map)
    )
    established_set = set(established_canon)
    raw_canon = list(
        dict.fromkeys(base_map[t] for t in cleaned_inputs if t in base_map)
    )
    unresolved_new = [t for t in raw_canon if t not in established_set]
    if not unresolved_new or (len(unresolved_new) < 2 and not established_canon):
        return {t: base_map[t] for t in cleaned_inputs if t in base_map}

    prompt_titles = [*unresolved_new, *sorted(established_set)]
    prompt = await asyncio.to_thread(_format_alias_prompt_sync, prompt_titles)
    raw = await runtime.fact_store._allm_call_with_retries(
        prompt,
        name,
        tier=EVIDENCE_EXTRACT_FACTS_MODEL_TIER,
        call_type="memory_legacy_ingame_alias",
        timeout=LEGACY_INGAME_LLM_TIMEOUT_SECONDS,
        parse_max_retries=1,
    )
    return legacy_ingame_cleanup.apply_alias_map(
        cleaned_inputs,
        raw,
        established_titles=cleaned_established,
    )


def _extract_existing_legacy_index(
    existing_cards: list[dict],
) -> tuple[dict[str, dict], list[str], dict[str, str]]:
    """Index existing cards by ``upsert_key`` and established legacy cleanup titles."""
    by_key: dict[str, dict] = {}
    legacy_cards: list[dict] = []
    for card in existing_cards:
        if not isinstance(card, dict):
            continue
        ukey = card.get("upsert_key")
        if isinstance(ukey, str) and ukey:
            by_key[ukey] = card
        if (
            isinstance(ukey, str)
            and ukey.startswith(legacy_ingame_cleanup.EXPERIENCE_KEY_PREFIX)
            and card.get("source") == legacy_ingame_cleanup.EXPERIENCE_SOURCE
        ):
            title = legacy_ingame_cleanup.clean_game_title(card.get("title"))
            if legacy_ingame_cleanup.is_meaningful_game_title(title):
                legacy_cards.append(card)

    legacy_cards.sort(
        key=lambda card: (
            str(card.get("created_at") or ""),
            str(card.get("id") or ""),
            str(card.get("upsert_key") or ""),
        )
    )
    titles: list[str] = []
    key_by_title: dict[str, str] = {}
    for card in legacy_cards:
        title = legacy_ingame_cleanup.clean_game_title(card.get("title"))
        ukey = str(card.get("upsert_key") or "")
        if title not in key_by_title:
            titles.append(title)
            key_by_title[title] = ukey
    return by_key, titles, key_by_title


def _detect_merge_lang_sync(rows: list[dict], existing_card: dict | None) -> str:
    """Detect primary language of merge inputs before adding participant labels."""
    sample_parts: list[str] = []
    if isinstance(existing_card, dict):
        for field in ("summary", "progress", "outcome", "user_reaction"):
            val = " ".join(str(existing_card.get(field) or "").split()).strip()
            if val:
                sample_parts.append(val)
    for row in legacy_ingame_cleanup.sort_candidates_chronologically(rows):
        raw_text = " ".join(str(row.get("text") or "").split()).strip()
        if raw_text:
            sample_parts.append(raw_text)
    return _detect_prompt_lang("\n".join(sample_parts))


def _resolve_merge_actor(entity: object, *, master_name: str, character_name: str) -> str:
    raw = " ".join(str(entity or "").split()).strip()
    lowered = raw.lower()
    if lowered in ("", "master", "user"):
        return master_name
    if lowered in ("neko", "lanlan", "assistant", character_name.lower()):
        return character_name
    return raw


def _build_merge_lines_sync(
    rows: list[dict],
    existing_card: dict | None,
    *,
    master_name: str,
    character_name: str,
) -> list[str]:
    from utils.tokenize import truncate_to_tokens

    ordered = legacy_ingame_cleanup.sort_candidates_chronologically(rows)
    lines: list[str] = []
    if isinstance(existing_card, dict):
        parts: list[str] = []
        for field in ("summary", "progress", "outcome", "user_reaction"):
            val = " ".join(str(existing_card.get(field) or "").split()).strip()
            if val:
                parts.append(f"{field}: {val}")
        if parts:
            existing_line = truncate_to_tokens(
                "[existing] " + " | ".join(parts),
                LEGACY_INGAME_FACT_INPUT_MAX_TOKENS * 2,
            )
            lines.append(existing_line)

    for row in ordered:
        day = legacy_ingame_cleanup.row_local_day(row) or "unknown"
        actor = _resolve_merge_actor(
            row.get("entity"), master_name=master_name, character_name=character_name,
        )
        raw_text = " ".join(str(row.get("text") or "").split()).strip()
        if not raw_text:
            continue
        clipped = truncate_to_tokens(raw_text, LEGACY_INGAME_FACT_INPUT_MAX_TOKENS)
        lines.append(f"- [{day}] ({actor}) {clipped}")

    return lines


async def _partition_lines_by_tokens(lines: list[str], budget: int) -> list[str]:
    from utils.tokenize import acount_tokens

    chunks: list[str] = []
    current: list[str] = []
    for line in lines:
        candidate = "\n".join([*current, line]) if current else line
        if current and await acount_tokens(candidate) > budget:
            chunks.append("\n".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        chunks.append("\n".join(current))
    return chunks


def _validate_merge_payload(raw: object) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    raw_summary = raw.get("summary")
    if not isinstance(raw_summary, str):
        return None
    summary = " ".join(raw_summary.split()).strip()
    if not summary:
        return None
    raw_progress = raw.get("progress")
    raw_outcome = raw.get("outcome")
    raw_reaction = raw.get("user_reaction")
    progress = " ".join(raw_progress.split()).strip() if isinstance(raw_progress, str) else ""
    outcome = " ".join(raw_outcome.split()).strip() if isinstance(raw_outcome, str) else ""
    reaction = " ".join(raw_reaction.split()).strip() if isinstance(raw_reaction, str) else ""
    summary, reaction = legacy_ingame_cleanup.dedupe_card_fields(summary, reaction)
    return {
        "summary": summary,
        "progress": progress,
        "outcome": outcome,
        "user_reaction": reaction,
    }


async def _call_card_merge_once(
    name: str,
    canon_title: str,
    facts_text: str,
    *,
    lang: str,
    master_name: str,
) -> dict[str, str] | None:
    prompt = legacy_ingame_cleanup.render_legacy_ingame_card_merge_prompt(
        lang,
        title=canon_title,
        facts_text=facts_text,
        master_name=master_name,
        character_name=name,
    )
    raw = await runtime.fact_store._allm_call_with_retries(
        prompt,
        name,
        tier=EVIDENCE_EXTRACT_FACTS_MODEL_TIER,
        call_type="memory_legacy_ingame_card_merge",
        timeout=LEGACY_INGAME_LLM_TIMEOUT_SECONDS,
        parse_max_retries=1,
    )
    return _validate_merge_payload(raw)


async def _synthesize_game_card(
    name: str,
    canon_title: str,
    rows: list[dict],
    *,
    existing_card: dict | None = None,
) -> dict[str, str] | None:
    """Hierarchically summarize one game's raw legacy facts into a shared card."""
    if not rows:
        return None
    lang = await asyncio.to_thread(_detect_merge_lang_sync, rows, existing_card)
    master_name = await _resolve_master_name(lang)
    lines = await asyncio.to_thread(
        _build_merge_lines_sync,
        rows,
        existing_card,
        master_name=master_name,
        character_name=name,
    )
    if not lines:
        return None

    current_lines = lines
    for _round in range(4):
        chunks = await _partition_lines_by_tokens(current_lines, LEGACY_INGAME_MERGE_INPUT_MAX_TOKENS)
        if len(chunks) <= 1:
            return await _call_card_merge_once(
                name, canon_title, chunks[0], lang=lang, master_name=master_name,
            )
        intermediate_lines: list[str] = []
        for idx, chunk in enumerate(chunks, start=1):
            partial = await _call_card_merge_once(
                name, canon_title, chunk, lang=lang, master_name=master_name,
            )
            if partial is None:
                return None
            extras = [partial[k] for k in ("progress", "outcome", "user_reaction") if partial[k]]
            suffix = (" | " + " / ".join(extras)) if extras else ""
            intermediate_lines.append(f"- [part {idx}] {partial['summary']}{suffix}")
        current_lines = intermediate_lines

    from utils.tokenize import truncate_to_tokens

    capped = await asyncio.to_thread(
        truncate_to_tokens, "\n".join(current_lines), LEGACY_INGAME_MERGE_INPUT_MAX_TOKENS,
    )
    return await _call_card_merge_once(name, canon_title, capped, lang=lang, master_name=master_name)


def _game_time_window(rows: list[dict]) -> tuple[str | None, str | None]:
    """Compute earliest and latest timestamps across ``rows`` for card date bounds."""
    best_start: tuple[int, str] | None = None
    best_end: tuple[int, str] | None = None
    for row in rows:
        for field in ("event_start_at", "event_end_at", "created_at", "source_created_at"):
            raw = row.get(field)
            if not isinstance(raw, str) or not raw.strip():
                continue
            ms = legacy_ingame_cleanup._parse_instant_ms(raw)
            if ms is None:
                continue
            if best_start is None or ms < best_start[0]:
                best_start = (ms, raw.strip())
            if best_end is None or ms > best_end[0]:
                best_end = (ms, raw.strip())
    return (best_start[1] if best_start else None), (best_end[1] if best_end else None)


async def _warmup_experience_embeddings(
    name: str,
    *,
    priority_keys: tuple[str, ...] | list[str] = (),
    min_budget: int = 32,
) -> int:
    """Synchronously embed newly written/updated cards so semantic recall works right away."""
    store = runtime.experience_store
    if store is None:
        return 0
    try:
        try:
            from memory.embeddings import get_embedding_service
        except ImportError:
            from memory.embeddings_fallback import get_embedding_service

        service = get_embedding_service()
        if not service.is_available():
            return 0
        model_id = service.model_id()
        if model_id is None:
            return 0
        texts = await store.aembedding_backlog(
            name,
            model_id,
            max(int(min_budget), 32),
            priority_keys=priority_keys,
        )
        if not texts:
            return 0
        vectors: dict[str, Any] = {}
        batch_size = 16
        for i in range(0, len(texts), batch_size):
            chunk = texts[i : i + batch_size]
            vectors.update(zip(chunk, await service.embed_batch(
                chunk, purpose=EmbeddingPurpose.DOCUMENT,
            )))
        if service.model_id() != model_id:
            return 0
        return await store.aapply_embeddings(
            name,
            vectors,
            model_id,
            len(texts),
            priority_keys=priority_keys,
        )
    except Exception as e:  # noqa: BLE001 - best-effort vector warmup; worker catches up later
        logger.warning(f"[LegacyIngameCleanup] {name}: 卡片向量预热失败: {type(e).__name__}")
        return 0


async def _archive_game_facts(
    name: str,
    directory: Path,
    rows: list[dict],
    expected_fps: dict[str, str],
    stamp: str,
    *,
    _persist_lock_held: bool = False,
) -> list[str]:
    """Cold-archive a game's validated legacy facts from live store and archived shards."""
    from memory.archive_shards import rewrite_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity
    from memory.recent import _await_recent_mutation_to_completion
    from memory.scopes import is_legacy_private_entry
    from utils.cloudsave_runtime import cloudsave_writable_transaction

    store = runtime.fact_store
    target_ids = [row["id"] for row in rows if isinstance(row.get("id"), str) and row.get("id")]
    if not target_ids:
        return []

    archived_ids: list[str] = []

    live_facts = await store.aload_facts(name)
    live_by_id = {
        row["id"]: row
        for row in live_facts
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and is_legacy_private_entry(row)
        and not row.get("arbitration_archived_at")
        and not row.get("subject_archived_at")
    }

    live_specs: dict[tuple[str, str, str, str], dict] = {}
    expected_losers: dict[tuple[str, str, str, str], dict] = {}
    live_archived_candidates: list[str] = []
    remaining_ids: set[str] = set()
    for fid in target_ids:
        row = live_by_id.get(fid)
        if row is None:
            remaining_ids.add(fid)
            continue
        if legacy_ingame_cleanup.fingerprint(row) != expected_fps.get(fid):
            continue
        ident = _fact_scoped_identity(row)
        if ident is None:
            continue
        live_specs[ident] = {"reason": legacy_ingame_cleanup.ARCHIVE_REASON}
        expected_losers[ident] = row
        live_archived_candidates.append(fid)

    live_archived_identities: set[tuple[str, str, str, str]] = set()
    if live_specs:
        await store.aarchive_arbitrated_facts(
            name,
            live_specs,
            expected_losers=expected_losers,
            archived_at=stamp,
            _persist_lock_held=_persist_lock_held,
        )
        archived_ids.extend(live_archived_candidates)
        live_archived_identities = set(live_specs.keys())

    if remaining_ids or live_archived_identities:
        archive_path = _facts_archive_legacy_path(name, directory)
        demoted_from_archive: list[str] = []

        def _mark_archive_rows() -> None:
            with store._get_lock(name):
                archive_rows = _read_archive(name)
                demoted = [
                    row
                    for row in archive_rows
                    if remaining_ids
                    and isinstance(row, dict)
                    and row.get("id") in remaining_ids
                    and is_legacy_private_entry(row)
                    and not row.get("arbitration_archived_at")
                    and not row.get("subject_archived_at")
                    and legacy_ingame_cleanup.fingerprint(row) == expected_fps.get(row.get("id"))
                ]
                has_live_archive_dups = bool(
                    live_archived_identities
                    and any(
                        isinstance(row, dict)
                        and _fact_scoped_identity(row) in live_archived_identities
                        for row in archive_rows
                    )
                )
                if not demoted and not has_live_archive_dups:
                    return
                with cloudsave_writable_transaction(runtime._config_manager, operation="archive", target=archive_path):
                    demoted_identities = {
                        ident
                        for row in demoted
                        if (ident := _fact_scoped_identity(row)) is not None
                    }
                    if demoted:
                        # Cold storage first: a crash in between leaves both copies, read as cold.
                        cold_store.append(
                            str(directory),
                            [
                                {
                                    **row,
                                    "arbitration_archived_at": stamp,
                                    "arbitration_reason": legacy_ingame_cleanup.ARCHIVE_REASON,
                                }
                                for row in demoted
                            ],
                            identity=_fact_scoped_identity,
                        )

                    drop_identities = demoted_identities | live_archived_identities

                    def _drop_demoted(shard_rows: list[dict]) -> tuple[list[dict], bool]:
                        kept = [
                            row
                            for row in shard_rows
                            if not (isinstance(row, dict) and _fact_scoped_identity(row) in drop_identities)
                        ]
                        return kept, len(kept) != len(shard_rows)

                    rewrite_fact_archive_sync(
                        str(directory),
                        _drop_demoted,
                        strict=True,
                        legacy_path=archive_path,
                    )
                    demoted_from_archive.extend(
                        row["id"] for row in demoted if isinstance(row.get("id"), str)
                    )

        persist_ctx = contextlib.nullcontext() if _persist_lock_held else store._get_persist_alock(name)
        async with persist_ctx:
            await _await_recent_mutation_to_completion(_mark_archive_rows)
        archived_ids.extend(demoted_from_archive)

    return archived_ids


async def _cleanup_archived_fact_indexes(name: str, archived_ids: list[str]) -> None:
    """Best-effort index cleanup and recall pool cache invalidation outside locks."""
    if not archived_ids:
        return
    time_mgr = getattr(runtime, "time_manager", None)
    if time_mgr is not None:
        for fid in archived_ids:
            try:
                await time_mgr.adelete_fact_from_index(name, fid)
            except Exception as e:  # noqa: BLE001 - best-effort index cleanup
                logger.warning(f"[LegacyIngameCleanup] {name}: 删除时间索引 {fid} 失败: {type(e).__name__}")
    from memory.hybrid_recall import _invalidate_pool_cache

    _invalidate_pool_cache()


async def _retire_orphaned_pending_reflections_locked(
    engine: Any,
    name: str,
    newly_archived_ids: set[str],
    now_iso: str,
) -> list[str]:
    """Retire unconfirmed ``pending`` reflections while caller holds ``engine._get_alock(name)``."""
    if not newly_archived_ids or engine is None:
        return []

    from memory.evidence import counted_fact_ids, is_withdrawn_fact
    from memory.introspection import (
        PERMANENT_SUPPRESSION_KEY,
        build_permanent_suppression,
        is_permanently_suppressed,
    )
    from memory.reflection._shared import REFLECTION_TERMINAL_STATUSES
    from memory.scopes import is_legacy_private_entry

    all_facts = await runtime.fact_store.aload_facts_full(name, include_cold_stubs=True)
    facts_by_id: dict[str, dict] = {}
    for row in all_facts:
        if not isinstance(row, dict) or not is_legacy_private_entry(row):
            continue
        fid = row.get("id")
        if isinstance(fid, str) and fid:
            existing = facts_by_id.get(fid)
            # Withdrawn copy wins only if no un-withdrawn copy exists, matching is_withdrawn_fact lookups.
            if existing is None or is_withdrawn_fact(existing):
                facts_by_id[fid] = row

    retired_ids: list[str] = []
    changed: list[dict] = []
    reflections = await engine._aload_reflections_full(name)
    already_restored_from = {
        r.get("restored_from")
        for r in reflections
        if isinstance(r, dict) and isinstance(r.get("restored_from"), str) and r.get("restored_from")
    }
    for row in reflections:
        if not isinstance(row, dict) or not is_legacy_private_entry(row):
            continue
        if row.get("status") != "pending" or row.get("protected"):
            continue
        src_ids = [fid for fid in counted_fact_ids(row) if fid]
        if not src_ids or not newly_archived_ids.intersection(src_ids):
            continue
        rid = row.get("id")
        if is_permanently_suppressed(row):
            supp = row.get(PERMANENT_SUPPRESSION_KEY)
            if (
                isinstance(rid, str)
                and rid
                and rid not in already_restored_from
                and isinstance(supp, dict)
                and supp.get("source") == legacy_ingame_cleanup.ARCHIVE_REASON
                and supp.get("issue") == "ingame_or_plot_detail"
            ):
                retired_ids.append(rid)
            continue
        if all(fid in facts_by_id and is_withdrawn_fact(facts_by_id[fid]) for fid in src_ids):
            supp = build_permanent_suppression(
                "All supporting in-game gameplay facts were consolidated into historical shared-experience cards.",
                now_iso,
                issue="ingame_or_plot_detail",
            )
            supp["source"] = legacy_ingame_cleanup.ARCHIVE_REASON
            row[PERMANENT_SUPPRESSION_KEY] = supp
            changed.append(row)
            if isinstance(rid, str) and rid:
                retired_ids.append(rid)

    if changed:
        to_save = [
            row
            for row in reflections
            if isinstance(row, dict)
            and (row.get("status") not in REFLECTION_TERMINAL_STATUSES or any(row is item for item in changed))
        ]
        await engine.asave_reflections(name, to_save)

    return retired_ids


async def _retire_orphaned_pending_reflections(
    name: str,
    newly_archived_ids: set[str],
    now_iso: str,
) -> list[str]:
    """Retire unconfirmed ``pending`` reflections whose entire support set is now withdrawn."""
    engine = getattr(runtime, "reflection_engine", None)
    if not newly_archived_ids or engine is None:
        return []
    async with contextlib.AsyncExitStack() as stack:
        settle_lock_fn = getattr(runtime, "_get_settle_lock", None)
        if callable(settle_lock_fn):
            await stack.enter_async_context(settle_lock_fn(name))
        await stack.enter_async_context(runtime.fact_store._get_persist_alock(name))
        await stack.enter_async_context(engine._get_alock(name))
        return await _retire_orphaned_pending_reflections_locked(
            engine, name, newly_archived_ids, now_iso,
        )


async def _revive_retired_reflections(
    name: str,
    retired_ids: set[str],
    orig_to_new_id: dict[str, str],
    *,
    owned_fact_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[str], list[str]]:
    """Revive cleanup-retired ``pending`` reflections under fresh ids mapped to restored facts.

    Returns ``(newly_revived_orig_ids, handled_orig_ids)`` under canonical
    ``settle -> fact_store._get_persist_alock -> reflection_engine._get_alock`` ordering.
    The original retired row retains ``permanent_suppression`` (keeping sync
    monotonically superseded) with ``issue`` cleared so restatements are unblocked,
    while the fresh-id copy becomes active ``pending`` again.
    """
    engine = getattr(runtime, "reflection_engine", None)
    if (not retired_ids and not owned_fact_ids) or engine is None:
        return [], []

    from memory.evidence import counted_fact_ids
    from memory.introspection import PERMANENT_SUPPRESSION_KEY
    from memory.reflection._shared import REFLECTION_TERMINAL_STATUSES
    from memory.scopes import is_legacy_private_entry

    async with contextlib.AsyncExitStack() as stack:
        settle_lock_fn = getattr(runtime, "_get_settle_lock", None)
        if callable(settle_lock_fn):
            await stack.enter_async_context(settle_lock_fn(name))
        if getattr(runtime, "fact_store", None) is not None:
            await stack.enter_async_context(runtime.fact_store._get_persist_alock(name))
        await stack.enter_async_context(engine._get_alock(name))

        reflections = await engine._aload_reflections_full(name)
        already_restored_from = {
            r.get("restored_from")
            for r in reflections
            if isinstance(r, dict) and isinstance(r.get("restored_from"), str) and r.get("restored_from")
        }

        changed: list[dict] = []
        added_copies: list[dict] = []
        revived_orig_ids: list[str] = []
        handled_orig_ids: list[str] = []

        for row in reflections:
            if not isinstance(row, dict) or not is_legacy_private_entry(row):
                continue
            old_rid = row.get("id")
            if not isinstance(old_rid, str) or not old_rid:
                continue
            suppression = row.get(PERMANENT_SUPPRESSION_KEY)
            if (
                row.get("status") != "pending"
                or not isinstance(suppression, dict)
                or suppression.get("issue") != "ingame_or_plot_detail"
            ):
                continue
            matches_retired = old_rid in retired_ids or (
                suppression.get("source") == legacy_ingame_cleanup.ARCHIVE_REASON
                and bool(owned_fact_ids.intersection(counted_fact_ids(row)))
            )
            if not matches_retired:
                continue
            if old_rid in already_restored_from:
                handled_orig_ids.append(old_rid)
                continue

            restored_row = copy.deepcopy(row)
            restored_row["id"] = f"refl_{uuid4().hex[:12]}"
            restored_row["restored_from"] = old_rid
            restored_row.pop(PERMANENT_SUPPRESSION_KEY, None)
            for meta_key in ("_sync_metadata", "source_sync_id", "archived_at"):
                restored_row.pop(meta_key, None)
            for field in ("source_fact_ids", "counted_fact_ids"):
                raw_fids = restored_row.get(field)
                if isinstance(raw_fids, list):
                    restored_row[field] = list(
                        dict.fromkeys(
                            orig_to_new_id.get(fid, fid)
                            for fid in raw_fids
                            if isinstance(fid, str) and fid
                        )
                    )
            added_copies.append(restored_row)
            already_restored_from.add(old_rid)
            revived_orig_ids.append(old_rid)

            # Keep permanent_suppression on the retired id (sync monotonicity) while
            # removing issue/merge/restate fields so restatements are no longer blocked.
            row[PERMANENT_SUPPRESSION_KEY] = {
                "at": suppression.get("at") or datetime.now().isoformat(),
                "reason": "Superseded by legacy cleanup restore",
            }
            changed.append(row)
            handled_orig_ids.append(old_rid)

        if changed or added_copies:
            to_save = [
                row
                for row in reflections
                if isinstance(row, dict)
                and (
                    row.get("status") not in REFLECTION_TERMINAL_STATUSES
                    or any(row is item for item in changed)
                )
            ] + added_copies
            await engine.asave_reflections(name, to_save)

        return revived_orig_ids, handled_orig_ids


async def _archive_and_retire_group(
    name: str,
    directory: Path,
    group_rows: list[dict],
    expected_fps: dict[str, str],
    stamp: str,
) -> tuple[list[str], list[str]]:
    """Atomically hold promotion lock across fact withdrawal and orphan reflection retirement.

    Acquires ``runtime._get_settle_lock(name)`` outermost, followed strictly by
    ``runtime.fact_store._get_persist_alock(name)`` and
    ``reflection_engine._get_alock(name)`` to match ``long_term_sync._views_locked``
    and ``memory.analytics.snapshots`` (preventing both promotion races and ABBA
    deadlocks with sync and snapshot operations).
    """
    engine = getattr(runtime, "reflection_engine", None)
    async with contextlib.AsyncExitStack() as stack:
        settle_lock_fn = getattr(runtime, "_get_settle_lock", None)
        if callable(settle_lock_fn):
            await stack.enter_async_context(settle_lock_fn(name))
        await stack.enter_async_context(runtime.fact_store._get_persist_alock(name))
        if engine is not None:
            await stack.enter_async_context(engine._get_alock(name))
        done_fids = await _archive_game_facts(
            name, directory, group_rows, expected_fps, stamp, _persist_lock_held=True,
        )
        retired: list[str] = []
        if done_fids and engine is not None:
            retired = await _retire_orphaned_pending_reflections_locked(
                engine, name, set(done_fids), stamp,
            )
    if done_fids:
        await _cleanup_archived_fact_indexes(name, done_fids)
    return done_fids, retired


def _append_unique(items: list[str], extra: list[str]) -> list[str]:
    seen = set(items)
    for item in extra:
        if isinstance(item, str) and item and item not in seen:
            items.append(item)
            seen.add(item)
    return items


def _reconcile_restored_copies(
    marker: dict,
    active: list[dict],
    archive: list[dict],
    cold_stubs: list[dict],
) -> bool:
    """Record previously restored copies missing from ledger after a post-restore crash."""
    from memory.scopes import is_legacy_private_entry

    owned_orig_ids = {
        fid for fid in (marker.get("archived") or ()) if isinstance(fid, str) and fid
    } | {
        fid for fid in (marker.get("restored") or ()) if isinstance(fid, str) and fid
    }
    stamps = [s for s in (marker.get("archiveStamps") or ()) if isinstance(s, (str, int))]
    decisions = marker.get("decisions")
    pending_decision_ids = (
        {
            fid
            for fid, dec in decisions.items()
            if isinstance(fid, str) and isinstance(dec, dict) and dec.get("action") == "archive_cold"
        }
        if isinstance(decisions, dict)
        else set()
    )
    for row in cold_stubs:
        if (
            isinstance(row, dict)
            and is_legacy_private_entry(row)
            and legacy_ingame_cleanup.owned(row, owned_orig_ids | pending_decision_ids, stamps)
            and isinstance(row.get("id"), str)
            and row.get("id")
        ):
            owned_orig_ids.add(row["id"])

    if not owned_orig_ids:
        return False

    restored_list: list = marker.setdefault("restored", [])
    judged_list: list = marker.setdefault("judgedIds", [])
    decisions = marker.setdefault("decisions", {})
    candidate_ids = marker.get("candidateIds")
    restored_seen = set(restored_list)
    judged_seen = set(judged_list)
    changed = False

    new_copy_ids: set[str] = set()
    for row in [*archive, *active]:
        if not isinstance(row, dict) or not is_legacy_private_entry(row):
            continue
        orig_id = row.get("restored_from")
        copy_id = row.get("id")
        if not isinstance(orig_id, str) or orig_id not in owned_orig_ids:
            continue
        if orig_id not in restored_seen:
            restored_list.append(orig_id)
            restored_seen.add(orig_id)
            changed = True
        if isinstance(copy_id, str) and copy_id:
            if copy_id not in judged_seen:
                judged_list.append(copy_id)
                judged_seen.add(copy_id)
                changed = True
            if isinstance(decisions, dict) and copy_id in decisions:
                decisions.pop(copy_id, None)
                changed = True
            new_copy_ids.add(copy_id)

    if new_copy_ids and isinstance(candidate_ids, list):
        filtered = [fid for fid in candidate_ids if fid not in new_copy_ids]
        if len(filtered) != len(candidate_ids):
            marker["candidateIds"] = filtered
            changed = True

    return changed


def _build_initial_marker(
    cutoff_at: str,
    candidate_ids: list[str],
    *,
    stage: str,
    finished_at: str | None = None,
) -> dict:
    return {
        "version": legacy_ingame_cleanup.VERSION,
        "stage": stage,
        "cutoffAt": cutoff_at,
        "startedAt": cutoff_at,
        "finishedAt": finished_at,
        "backup": None,
        "candidateIds": candidate_ids,
        "decisions": {},
        "groupFailures": {},
        "judgedIds": [],
        "archived": [],
        "cardsWritten": [],
        "retiredReflections": [],
        "restored": [],
        "archiveStamps": [],
        "restoredOptOut": False,
        "failures": 0,
    }


async def _prepare_marker_locked(
    name: str, directory: Path, *, still_idle, capture_domain: str | None,
) -> dict | None:
    """Prepare or refresh cleanup ledger under ``_get_cleanup_alock(name)``.

    Checks the stat-based steady-state signature before parsing
    ``legacy_ingame_cleanup.json`` so idle steady ticks perform zero JSON
    parsing unless files changed or backup pruning fell due.
    """
    cached = _CLEAN_SIGNATURES.get(name)
    if cached is not None:
        sig_now = await asyncio.to_thread(_compute_clean_signature, name, directory)
        if sig_now == cached.get("sig"):
            if not organizer.allowed(name):
                return None
            if not cached.get("remote_confirmed"):
                cached["remote_confirmed"] = await _owe_until_confirmed(
                    name,
                    directory,
                    capture_domain=capture_domain,
                    local_ver=int(cached.get("local_version") or legacy_ingame_cleanup.VERSION),
                )
            prune_due = cached.get("prune_due_at")
            if prune_due is not None and datetime.now() >= prune_due:
                _CLEAN_SIGNATURES.pop(name, None)
            else:
                return None
        else:
            _CLEAN_SIGNATURES.pop(name, None)

    marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)

    if marker is None:
        if await asyncio.to_thread(legacy_ingame_cleanup.published_version, directory) >= legacy_ingame_cleanup.VERSION:
            return None
        if not organizer.allowed(name):
            return None
        active = await runtime.fact_store.aload_facts(name)
        archive = await asyncio.to_thread(_read_archive, name)
        cutoff_at = datetime.now().isoformat()
        cands = legacy_ingame_cleanup.candidates(active, archive, cutoff_at=cutoff_at)
        if not cands:
            marker = _build_initial_marker(cutoff_at, [], stage="done", finished_at=cutoff_at)
            await asyncio.to_thread(_save_marker, directory, marker)
            await _publish_marker(name, capture_domain)
            await _owe_until_confirmed(name, directory, capture_domain=capture_domain, local_ver=legacy_ingame_cleanup.VERSION)
            _CLEAN_SIGNATURES.pop(name, None)
            logger.info(f"[LegacyIngameCleanup] {name}: 无存量候选事实，直接完成标记")
            return marker

        ordered = legacy_ingame_cleanup.sort_candidates_chronologically(cands)
        marker = _build_initial_marker(cutoff_at, [row["id"] for row in ordered], stage="deciding")
        await asyncio.to_thread(_save_marker, directory, marker)
        logger.info(f"[LegacyIngameCleanup] {name}: 纳入 {len(ordered)} 条存量候选事实待判定")
        return marker

    if marker.get("version") == legacy_ingame_cleanup.VERSION and marker.get("stage") == "done":
        await asyncio.to_thread(
            legacy_ingame_cleanup.prune_expired_backups,
            directory,
            finished_at=marker.get("finishedAt"),
        )
        local_ver = int(marker.get("version") or legacy_ingame_cleanup.VERSION)
        if marker.get("restoredOptOut"):
            if not organizer.allowed(name):
                return None
            sig_before = await asyncio.to_thread(_compute_clean_signature, name, directory)
            active = await runtime.fact_store.aload_facts(name)
            archive = await asyncio.to_thread(_read_archive, name)
            cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
            if _reconcile_restored_copies(marker, active, archive, cold_stubs):
                await asyncio.to_thread(_save_marker, directory, marker)
                _CLEAN_SIGNATURES.pop(name, None)
            sig_after = await asyncio.to_thread(_compute_clean_signature, name, directory)
            if sig_after == sig_before:
                prune_due = await asyncio.to_thread(
                    _next_backup_prune_due,
                    directory,
                    marker.get("finishedAt"),
                )
                _CLEAN_SIGNATURES[name] = {
                    "sig": sig_before,
                    "local_version": local_ver,
                    "remote_confirmed": True,
                    "prune_due_at": prune_due,
                }
            return None

        await _publish_marker(name, capture_domain)
        remote_confirmed = await _owe_until_confirmed(name, directory, capture_domain=capture_domain, local_ver=local_ver)
        if not organizer.allowed(name):
            return None

        sig_before = await asyncio.to_thread(_compute_clean_signature, name, directory)
        active = await runtime.fact_store.aload_facts(name)
        archive = await asyncio.to_thread(_read_archive, name)
        cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
        if _reconcile_restored_copies(marker, active, archive, cold_stubs):
            await asyncio.to_thread(_save_marker, directory, marker)
            _CLEAN_SIGNATURES.pop(name, None)

        new_cands = legacy_ingame_cleanup.candidates(
            active,
            archive,
            cutoff_at=str(marker.get("cutoffAt") or ""),
            judged_ids=marker.get("judgedIds") or (),
        )
        if not new_cands:
            sig_after = await asyncio.to_thread(_compute_clean_signature, name, directory)
            if sig_after == sig_before:
                prune_due = await asyncio.to_thread(
                    _next_backup_prune_due,
                    directory,
                    marker.get("finishedAt"),
                )
                _CLEAN_SIGNATURES[name] = {
                    "sig": sig_before,
                    "local_version": local_ver,
                    "remote_confirmed": remote_confirmed,
                    "prune_due_at": prune_due,
                }
            return None
        if not still_idle():
            return None

        ordered = legacy_ingame_cleanup.sort_candidates_chronologically(new_cands)
        marker["stage"] = "deciding"
        marker["candidateIds"] = [row["id"] for row in ordered]
        marker["decisions"] = {}
        marker["groupFailures"] = {}
        marker["failures"] = 0
        await asyncio.to_thread(_save_marker, directory, marker)
        _CLEAN_SIGNATURES.pop(name, None)
        logger.info(f"[LegacyIngameCleanup] {name}: 检测到 {len(ordered)} 条新同步到的截断前事实，增量判定")

    return marker


async def _run_deciding_stage(
    name: str,
    directory: Path,
    run_epoch: int,
    *,
    still_idle,
) -> bool:
    """Advance ``stage == 'deciding'`` batches; returns False if aborted or paused."""
    while True:
        async with _get_cleanup_alock(name):
            if _current_restore_epoch(name) != run_epoch:
                return False
            marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
            if (
                not marker
                or marker.get("version") != legacy_ingame_cleanup.VERSION
                or marker.get("stage") != "deciding"
            ):
                return True
            if not organizer.allowed(name):
                return False
            if not still_idle():
                return False

            active = await runtime.fact_store.aload_facts(name)
            archive = await asyncio.to_thread(_read_archive, name)
            cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
            if not organizer.allowed(name):
                return False
            if _reconcile_restored_copies(marker, active, archive, cold_stubs):
                await asyncio.to_thread(_save_marker, directory, marker)
                _CLEAN_SIGNATURES.pop(name, None)
            row_by_id = legacy_ingame_cleanup.candidates(
                active,
                archive,
                cutoff_at=str(marker.get("cutoffAt") or ""),
                judged_ids=marker.get("judgedIds") or (),
            )
            decisions: dict = marker.setdefault("decisions", {})
            todo_rows = [
                row_by_id[fid]
                for fid in (marker.get("candidateIds") or ())
                if fid not in decisions and fid in row_by_id
            ]
            if not todo_rows:
                marker["stage"] = "applying"
                marker["failures"] = 0
                await asyncio.to_thread(_save_marker, directory, marker)
                return True
            batch = todo_rows[:LEGACY_INGAME_BATCH_SIZE]

        answer = await _judge_batch(name, batch)

        async with _get_cleanup_alock(name):
            if _current_restore_epoch(name) != run_epoch:
                return False
            marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
            if (
                not marker
                or marker.get("version") != legacy_ingame_cleanup.VERSION
                or marker.get("stage") != "deciding"
                or not organizer.allowed(name)
            ):
                return False
            decisions = marker.setdefault("decisions", {})
            judged_ids = marker.setdefault("judgedIds", [])
            if answer is None:
                marker["failures"] = int(marker.get("failures", 0)) + 1
                if marker["failures"] < MAX_FAILURES:
                    await asyncio.to_thread(_save_marker, directory, marker)
                    return False
                # Terminal batch parse failure degrades conservatively to keep so progress continues.
                answer = {
                    row["id"]: {
                        "action": "keep",
                        "title": "",
                        "title_source": "",
                        "unknown_title": False,
                        "fingerprint": legacy_ingame_cleanup.fingerprint(row),
                    }
                    for row in batch
                }
            marker["failures"] = 0
            decisions.update(answer)
            _append_unique(judged_ids, list(answer.keys()))
            await asyncio.to_thread(_save_marker, directory, marker)
            _CLEAN_SIGNATURES.pop(name, None)


def _index_archivable_private_facts(
    active: list[dict],
    archive: list[dict],
    cold_stubs: list[dict],
) -> dict[str, dict]:
    """Map currently eligible un-demoted private legacy facts by id."""
    from memory.scopes import is_legacy_private_entry

    current_by_id: dict[str, dict] = {}
    for row in [*archive, *cold_stubs, *active]:
        if not isinstance(row, dict) or not is_legacy_private_entry(row):
            continue
        fid = row.get("id")
        if not isinstance(fid, str) or not fid:
            continue
        if row.get("arbitration_archived_at") or row.get("subject_archived_at"):
            current_by_id.pop(fid, None)
            continue
        if isinstance(row.get("text"), str) and row["text"].strip():
            current_by_id[fid] = row
    return current_by_id


async def _revalidate_group_rows_locked(
    name: str,
    directory: Path,
    group_rows: list[dict],
    expected_fps: dict[str, str],
) -> list[dict]:
    """Reload current store state under lock and keep only unchanged, un-retired group rows."""
    active = await runtime.fact_store.aload_facts(name)
    archive = await asyncio.to_thread(_read_archive, name)
    cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
    current_by_id = _index_archivable_private_facts(active, archive, cold_stubs)
    valid_rows: list[dict] = []
    for row in group_rows:
        fid = row.get("id")
        if not isinstance(fid, str) or not fid:
            continue
        live_row = current_by_id.get(fid)
        if live_row is None:
            continue
        if legacy_ingame_cleanup.fingerprint(live_row) != expected_fps.get(fid):
            continue
        valid_rows.append(live_row)
    return valid_rows


async def _finish_reconciled_archive_deletions_locked(
    name: str,
    directory: Path,
    reconciled_stubs: list[dict],
    decisions: dict,
) -> bool:
    """Finish uncommitted ``fact_archive/`` shard deletions for cold-reconciled rows."""
    from memory.archive_shards import rewrite_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity
    from memory.recent import _await_recent_mutation_to_completion
    from memory.scopes import is_legacy_private_entry
    from utils.cloudsave_runtime import cloudsave_writable_transaction

    expected_fp_by_ident: dict[tuple[str, str, str, str], str] = {}
    expected_sha_by_ident: dict[tuple[str, str, str, str], str] = {}
    for stub in reconciled_stubs:
        ident = _fact_scoped_identity(stub)
        if ident is None:
            continue
        fid = stub.get("id")
        dec = decisions.get(fid) if isinstance(fid, str) else None
        if isinstance(dec, dict) and isinstance(dec.get("fingerprint"), str) and dec["fingerprint"]:
            expected_fp_by_ident[ident] = dec["fingerprint"]
        sha = stub.get("text_sha256")
        if isinstance(sha, str) and sha:
            expected_sha_by_ident[ident] = sha

    if not expected_fp_by_ident and not expected_sha_by_ident:
        return False

    store = runtime.fact_store
    archive_path = _facts_archive_legacy_path(name, directory)
    dropped_any = False

    def _drop_reconciled_shards() -> None:
        nonlocal dropped_any
        with store._get_lock(name):
            with cloudsave_writable_transaction(runtime._config_manager, operation="archive", target=archive_path):
                def _drop_matching(shard_rows: list[dict]) -> tuple[list[dict], bool]:
                    kept: list[dict] = []
                    changed = False
                    for row in shard_rows:
                        if (
                            isinstance(row, dict)
                            and is_legacy_private_entry(row)
                            and not row.get("arbitration_archived_at")
                            and not row.get("subject_archived_at")
                        ):
                            ident = _fact_scoped_identity(row)
                            if ident in expected_fp_by_ident:
                                if legacy_ingame_cleanup.fingerprint(row) == expected_fp_by_ident[ident]:
                                    changed = True
                                    continue
                            elif ident in expected_sha_by_ident:
                                if cold_store.text_sha256(row.get("text")) == expected_sha_by_ident[ident]:
                                    changed = True
                                    continue
                        kept.append(row)
                    return kept, changed

                dropped = rewrite_fact_archive_sync(
                    str(directory),
                    _drop_matching,
                    strict=True,
                    legacy_path=archive_path,
                )
                dropped_any = bool(dropped)

    async with store._get_persist_alock(name):
        await _await_recent_mutation_to_completion(_drop_reconciled_shards)
    return dropped_any


async def _prepare_applying_state_locked(
    name: str,
    directory: Path,
    marker: dict,
) -> tuple[bool, list[tuple[str, dict, dict]], list[str], dict[str, dict], list[str], dict[str, str]]:
    """Reconcile cold commits, validate pending archive decisions, and prepare alias inputs."""
    from memory.scopes import is_legacy_private_entry

    active = await runtime.fact_store.aload_facts(name)
    archive = await asyncio.to_thread(_read_archive, name)
    cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
    if not organizer.allowed(name):
        return False, [], [], {}, [], {}

    mutated = False
    archived_list: list = marker.setdefault("archived", [])
    retired_list: list = marker.setdefault("retiredReflections", [])
    stamps_list: list = marker.setdefault("archiveStamps", [])
    decisions = marker.setdefault("decisions", {})

    if _reconcile_restored_copies(marker, active, archive, cold_stubs):
        mutated = True
        _CLEAN_SIGNATURES.pop(name, None)
        await asyncio.to_thread(_save_marker, directory, marker)

    # Reconcile cleanup-owned cold facts whose commit succeeded right before a crash
    # prevented `_save_marker` from persisting their ids into `archived`.
    archived_set = {fid for fid in archived_list if isinstance(fid, str) and fid}
    restored_set = {fid for fid in (marker.get("restored") or ()) if isinstance(fid, str) and fid}
    stamps = [s for s in stamps_list if isinstance(s, (str, int))]
    decision_fids = {
        fid
        for fid, dec in decisions.items()
        if isinstance(fid, str) and isinstance(dec, dict) and dec.get("action") == "archive_cold"
    }
    owned_candidates = archived_set | decision_fids
    reconciled_stubs: list[dict] = []
    reconciled_fids: list[str] = []
    reconciled_stamps: list[str] = []
    for row in cold_stubs:
        if not isinstance(row, dict) or not is_legacy_private_entry(row):
            continue
        if not legacy_ingame_cleanup.owned(row, owned_candidates, stamps):
            continue
        fid = row.get("id")
        if not isinstance(fid, str) or not fid or fid in archived_set or fid in restored_set:
            continue
        reconciled_stubs.append(row)
        reconciled_fids.append(fid)
        archived_set.add(fid)
        arch_at = row.get("arbitration_archived_at")
        if isinstance(arch_at, str) and arch_at:
            reconciled_stamps.append(arch_at)

    if reconciled_fids:
        mutated = True
        dropped_shards = await _finish_reconciled_archive_deletions_locked(
            name, directory, reconciled_stubs, decisions,
        )
        if dropped_shards:
            archive = await asyncio.to_thread(_read_archive, name)
        _append_unique(archived_list, reconciled_fids)
        _append_unique(stamps_list, reconciled_stamps)
        retired_rec = await _retire_orphaned_pending_reflections(
            name, set(reconciled_fids), datetime.now().isoformat(),
        )
        if retired_rec:
            _append_unique(retired_list, retired_rec)
        await _cleanup_archived_fact_indexes(name, reconciled_fids)
        for fid in reconciled_fids:
            decisions.pop(fid, None)
        _CLEAN_SIGNATURES.pop(name, None)
        await asyncio.to_thread(_save_marker, directory, marker)

    # Include searchable archive rows and live rows, excluding rows already retired/demoted.
    current_by_id = _index_archivable_private_facts(active, archive, cold_stubs)

    to_archive: list[tuple[str, dict, dict]] = []
    for fid, dec in list(decisions.items()):
        if not isinstance(dec, dict) or dec.get("action") != "archive_cold":
            decisions.pop(fid, None)
            continue
        row = current_by_id.get(fid)
        if row is None or legacy_ingame_cleanup.fingerprint(row) != dec.get("fingerprint"):
            decisions.pop(fid, None)
            continue
        title = legacy_ingame_cleanup.clean_game_title(dec.get("title"))
        if not legacy_ingame_cleanup.is_meaningful_game_title(title):
            decisions.pop(fid, None)
            continue
        to_archive.append((fid, row, dec))

    if not to_archive:
        return mutated, [], [], {}, [], {}

    # Lazy backup right before the very first mutation on disk (or if an
    # earlier backup expired and was pruned before incremental catch-up).
    backup_rel = marker.get("backup")
    has_backup = bool(backup_rel) and await asyncio.to_thread(
        lambda: (directory / str(backup_rel)).exists()
    )
    if not has_backup:
        stamp_dir = datetime.now().strftime("%Y%m%d-%H%M%S")
        copy = await asyncio.to_thread(legacy_ingame_cleanup.backup, directory, stamp_dir)
        marker["backup"] = copy.relative_to(directory).as_posix()
        await asyncio.to_thread(_save_marker, directory, marker)
        logger.info(f"[LegacyIngameCleanup] {name}: 已在首次变更前备份角色目录")

    raw_titles = [legacy_ingame_cleanup.clean_game_title(dec["title"]) for _fid, _row, dec in to_archive]
    existing_cards = await runtime.experience_store.aload_cards(name)
    existing_by_key, existing_legacy_titles, existing_key_by_title = _extract_existing_legacy_index(
        existing_cards,
    )
    return mutated, to_archive, raw_titles, existing_by_key, existing_legacy_titles, existing_key_by_title


def _group_failure_key(rows: list[dict]) -> str:
    ids = sorted(row["id"] for row in rows if isinstance(row.get("id"), str) and row.get("id"))
    digest = hashlib.sha256("|".join(ids).encode("utf-8")).hexdigest()[:16]
    return f"grp:{digest}"


async def _run_serialized(name: str, *, still_idle=lambda: True) -> dict | None:
    """Execute one resumable cleanup pass using per-character serialization and restore epochs."""
    from services.chat_sync.writer import WriterBusy
    from .long_term_sync import begin_maintenance_capture

    try:
        capture_domain = await begin_maintenance_capture(name)
    except WriterBusy:
        return None  # Retry the whole pass next idle round, before changing its ledger.
    directory = _directory(name)

    async with _get_cleanup_alock(name):
        run_epoch = _current_restore_epoch(name)
        marker = await _prepare_marker_locked(name, directory, still_idle=still_idle, capture_domain=capture_domain)
        if marker is None:
            return None
        if marker.get("version") == legacy_ingame_cleanup.VERSION and marker.get("stage") == "done":
            # Newly created empty-candidate fast-path finished immediately.
            return marker
        if marker.get("version") != legacy_ingame_cleanup.VERSION or marker.get("stage") not in ("deciding", "applying"):
            return None
        if not organizer.allowed(name):
            return None
        need_deciding = marker["stage"] == "deciding"

    if need_deciding:
        progressed = await _run_deciding_stage(name, directory, run_epoch, still_idle=still_idle)
        if not progressed:
            return None

    async with _get_cleanup_alock(name):
        if _current_restore_epoch(name) != run_epoch:
            return None
        marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
        if (
            not marker
            or marker.get("version") != legacy_ingame_cleanup.VERSION
            or marker.get("stage") != "applying"
            or not organizer.allowed(name)
        ):
            return None
        (
            mutated_this_run,
            to_archive,
            raw_titles,
            existing_by_key,
            existing_legacy_titles,
            existing_key_by_title,
        ) = await _prepare_applying_state_locked(name, directory, marker)

    if to_archive:
        alias_map = await _unify_aliases(
            name, raw_titles, established_titles=existing_legacy_titles,
        )

        grouped_rows: dict[str, list[dict]] = {}
        expected_fps: dict[str, str] = {}
        for fid, row, dec in to_archive:
            orig_title = legacy_ingame_cleanup.clean_game_title(dec["title"])
            canon = alias_map.get(orig_title, orig_title)
            if not legacy_ingame_cleanup.is_meaningful_game_title(canon):
                canon = orig_title
            grouped_rows.setdefault(canon, []).append(row)
            expected_fps[fid] = str(dec.get("fingerprint") or "")

        any_retryable_failed = False

        for canon_title, group_rows in sorted(grouped_rows.items()):
            current_rows = list(group_rows)
            retry_revalidate = False
            while current_rows:
                async with _get_cleanup_alock(name):
                    if _current_restore_epoch(name) != run_epoch:
                        return None
                    marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
                    if not marker or marker.get("stage") != "applying" or not organizer.allowed(name):
                        return None
                    if not still_idle():
                        await asyncio.to_thread(_save_marker, directory, marker)
                        if mutated_this_run:
                            from .long_term_sync import aqueue_capture_after_extraction

                            await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
                        return None
                    if retry_revalidate:
                        retry_revalidate = False
                        rechecked = await _revalidate_group_rows_locked(
                            name, directory, current_rows, expected_fps,
                        )
                        if not organizer.allowed(name):
                            return None
                        if len(rechecked) != len(current_rows):
                            decisions = marker.setdefault("decisions", {})
                            kept_ids = {r["id"] for r in rechecked}
                            for row in current_rows:
                                if row["id"] not in kept_ids:
                                    decisions.pop(row["id"], None)
                            _CLEAN_SIGNATURES.pop(name, None)
                            await asyncio.to_thread(_save_marker, directory, marker)
                        current_rows = rechecked
                        if not current_rows:
                            break
                    key = existing_key_by_title.get(canon_title) or legacy_ingame_cleanup.legacy_experience_key(
                        canon_title,
                    )
                    existing_card = existing_by_key.get(key)

                synth = await _synthesize_game_card(
                    name, canon_title, current_rows, existing_card=existing_card,
                )

                card_mutated = False
                resynth = False
                async with _get_cleanup_alock(name):
                    if _current_restore_epoch(name) != run_epoch:
                        return None
                    marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
                    if not marker or marker.get("stage") != "applying" or not organizer.allowed(name):
                        return None
                    if not still_idle():
                        await asyncio.to_thread(_save_marker, directory, marker)
                        if mutated_this_run:
                            from .long_term_sync import aqueue_capture_after_extraction

                            await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
                        return None

                    archived_list: list = marker.setdefault("archived", [])
                    cards_written: list = marker.setdefault("cardsWritten", [])
                    retired_list: list = marker.setdefault("retiredReflections", [])
                    stamps_list: list = marker.setdefault("archiveStamps", [])
                    decisions = marker.setdefault("decisions", {})
                    group_failures: dict = marker.setdefault("groupFailures", {})
                    fail_key = _group_failure_key(current_rows)

                    if synth is None:
                        count = int(group_failures.get(fail_key, 0)) + 1
                        if count >= MAX_FAILURES:
                            for row in current_rows:
                                decisions.pop(row["id"], None)
                            group_failures.pop(fail_key, None)
                            group_failures.pop(key, None)
                            logger.warning(f"[LegacyIngameCleanup] {name}: 游戏记忆卡片汇总连续失败，保留 {len(current_rows)} 条原始事实 ({key})")
                        else:
                            group_failures[fail_key] = count
                            group_failures.pop(key, None)
                            any_retryable_failed = True
                            logger.warning(f"[LegacyIngameCleanup] {name}: 游戏记忆卡片汇总失败 ({count}/{MAX_FAILURES})，暂保留 {len(current_rows)} 条原始事实 ({key})")
                        _CLEAN_SIGNATURES.pop(name, None)
                        await asyncio.to_thread(_save_marker, directory, marker)
                        break

                    # Revalidate inputs inside the cleanup lock before committing any card
                    # so manual edits or forgets landing mid-synthesis never leak stale text.
                    valid_rows = await _revalidate_group_rows_locked(
                        name, directory, current_rows, expected_fps,
                    )
                    if len(valid_rows) != len(current_rows):
                        kept_ids = {r["id"] for r in valid_rows}
                        for row in current_rows:
                            if row["id"] not in kept_ids:
                                decisions.pop(row["id"], None)
                        group_failures.pop(fail_key, None)
                        group_failures.pop(key, None)
                        _CLEAN_SIGNATURES.pop(name, None)
                        await asyncio.to_thread(_save_marker, directory, marker)
                        current_rows = valid_rows
                        resynth = bool(current_rows)
                        if resynth:
                            continue
                        break

                    if not organizer.allowed(name):
                        return None

                    if not still_idle():
                        await asyncio.to_thread(_save_marker, directory, marker)
                        if mutated_this_run:
                            from .long_term_sync import aqueue_capture_after_extraction

                            await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
                        return None

                    group_failures.pop(fail_key, None)
                    group_failures.pop(key, None)
                    marker["failures"] = 0
                    start_at, end_at = _game_time_window(valid_rows)
                    card_status, card_id = await runtime.experience_store.aupsert_keyed(
                        name,
                        key,
                        kind="game",
                        source=legacy_ingame_cleanup.EXPERIENCE_SOURCE,
                        title=canon_title,
                        status="completed",
                        progress=synth["progress"],
                        summary=synth["summary"],
                        outcome=synth["outcome"],
                        user_reaction=synth["user_reaction"],
                        event_start_at=start_at,
                        event_end_at=end_at,
                        event_time_approximate=True,
                        require_existing=existing_card is not None,
                    )
                    if card_status == "missing_existing":
                        # Target legacy card was evicted during synthesis; drop stale
                        # snapshot and revalidate inputs before re-synthesizing.
                        existing_by_key.pop(key, None)
                        retry_revalidate = True
                        resynth = True
                        continue
                    if card_status == "capacity_full":
                        existing_by_key.pop(key, None)
                        for row in valid_rows:
                            decisions.pop(row["id"], None)
                        _CLEAN_SIGNATURES.pop(name, None)
                        await asyncio.to_thread(_save_marker, directory, marker)
                        logger.info(
                            f"[LegacyIngameCleanup] {name}: 活跃经历卡已满且无更早可腾出位置，跳过回补并保留 {len(valid_rows)} 条原始事实 ({key})"
                        )
                        break
                    if card_status in ("created", "updated"):
                        card_mutated = True
                        mutated_this_run = True
                        _append_unique(cards_written, [key])
                        # Persist card write immediately before archiving raw facts.
                        await asyncio.to_thread(_save_marker, directory, marker)
                        existing_by_key[key] = {
                            "id": card_id,
                            "upsert_key": key,
                            "title": canon_title,
                            **synth,
                        }
                        existing_key_by_title.setdefault(canon_title, key)
                    elif card_status == "unchanged":
                        card_mutated = True

                    stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
                    done_fids, retired = await _archive_and_retire_group(
                        name, directory, valid_rows, expected_fps, stamp,
                    )
                    if done_fids:
                        mutated_this_run = True
                        _append_unique(archived_list, done_fids)
                        _append_unique(stamps_list, [stamp])
                    if retired:
                        mutated_this_run = True
                        _append_unique(retired_list, retired)

                    for row in valid_rows:
                        decisions.pop(row["id"], None)
                    _CLEAN_SIGNATURES.pop(name, None)
                    await asyncio.to_thread(_save_marker, directory, marker)

                if card_mutated and _current_restore_epoch(name) == run_epoch:
                    await _warmup_experience_embeddings(name, priority_keys=(key,))
                if not resynth:
                    break

        async with _get_cleanup_alock(name):
            if _current_restore_epoch(name) != run_epoch:
                return None
            marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
            if not marker or marker.get("stage") != "applying" or not organizer.allowed(name):
                return None
            if any_retryable_failed:
                if mutated_this_run:
                    from .long_term_sync import aqueue_capture_after_extraction

                    await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
                return None

    async with _get_cleanup_alock(name):
        if _current_restore_epoch(name) != run_epoch:
            return None
        marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
        if not marker or marker.get("version") != legacy_ingame_cleanup.VERSION or not organizer.allowed(name):
            return None

        # Terminal failure on remaining unmerged groups preserves raw facts intact rather than stalling forever.
        marker["decisions"] = {}
        marker["groupFailures"] = {}
        marker["candidateIds"] = []
        marker["failures"] = 0
        marker["stage"] = "done"
        if not marker.get("finishedAt"):
            marker["finishedAt"] = datetime.now().isoformat()

        await asyncio.to_thread(_save_marker, directory, marker)
        await asyncio.to_thread(
            legacy_ingame_cleanup.prune_expired_backups,
            directory,
            finished_at=marker.get("finishedAt"),
        )
        published = await _publish_marker(name, capture_domain)
        await _owe_until_confirmed(name, directory, capture_domain=capture_domain, local_ver=legacy_ingame_cleanup.VERSION)
        if mutated_this_run and not published:
            from .long_term_sync import aqueue_capture_after_extraction

            await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
        # Leave steady-state cache invalid until the next clean idle scan confirms
        # zero arrivals landed while judge/merge calls were awaited.
        _CLEAN_SIGNATURES.pop(name, None)
        logger.info(
            "[LegacyIngameCleanup] %s: 清理收敛，累计卡片 %d 张、冷存事实 %d 条、退场未确认观察 %d 条",
            name,
            len(marker.get("cardsWritten") or ()),
            len(marker.get("archived") or ()),
            len(marker.get("retiredReflections") or ()),
        )
        return marker


async def run(name: str, *, still_idle=lambda: True) -> dict | None:
    """Advance one-time + incremental pre-cutoff in-game cleanup for ``name``.

    Returns the completed marker dict on completion/confirmation, or ``None``
    when nothing needs work, another cleanup run is already active for
    ``name``, the device is not the organizer, or idle maintenance yielded.
    """
    active_runs = _get_active_runs()
    if name in active_runs:
        return None
    active_runs.add(name)
    try:
        return await _run_serialized(name, still_idle=still_idle)
    finally:
        active_runs.discard(name)


async def restore(name: str) -> dict[str, int]:
    """Undo live cleanup effects for ``name`` without restarting automatic cleanup.

    Deletes generated ``legacy:*`` cards, restores cleanup-archived cold facts
    under fresh sync-safe ids, revives cleanup-retired ``pending`` reflections
    under fresh ids mapped to restored facts, and sets ``restoredOptOut`` so
    subsequent idle ticks do not re-run cleanup on unjudged pre-cutoff rows.
    For byte-for-byte disk recovery, replace the character directory manually
    from ``backups/legacy-ingame-cleanup-<ts>/``.
    """
    from .long_term_sync import begin_maintenance_capture

    capture_domain = await begin_maintenance_capture(name)
    async with _get_cleanup_alock(name):
        _RESTORE_EPOCHS[name] = _RESTORE_EPOCHS.get(name, 0) + 1
        clear_steady_state_cache(name)
        directory = _directory(name)
        marker = await asyncio.to_thread(legacy_ingame_cleanup.read_marker, directory)
        if not marker:
            if not await asyncio.to_thread(directory.is_dir):
                return {"restored": 0, "removed_cards": 0, "revived_reflections": 0}
            now_iso = datetime.now().isoformat()
            marker = _build_initial_marker(now_iso, [], stage="done", finished_at=now_iso)
            marker["restoredOptOut"] = True
            await asyncio.to_thread(_save_marker, directory, marker)

        if marker.get("stage") != "done" or not marker.get("restoredOptOut"):
            # Persist opt-out and done state before reviving cold copies so an
            # interrupted restore cannot resume archival stages on restart.
            marker["restoredOptOut"] = True
            marker["stage"] = "done"
            marker["candidateIds"] = []
            marker["decisions"] = {}
            marker["groupFailures"] = {}
            if not marker.get("finishedAt"):
                marker["finishedAt"] = datetime.now().isoformat()
            await asyncio.to_thread(_save_marker, directory, marker)

        removed_cards = 0
        if runtime.experience_store is not None:
            removed_cards = await runtime.experience_store.aremove(
                name,
                key_prefixes=(legacy_ingame_cleanup.EXPERIENCE_KEY_PREFIX,),
            )

        archived_ids = {fid for fid in (marker.get("archived") or ()) if isinstance(fid, str) and fid}
        done = {fid for fid in (marker.get("restored") or ()) if isinstance(fid, str) and fid}
        stamps = [s for s in (marker.get("archiveStamps") or ()) if isinstance(s, (str, int))]
        from memory.scopes import is_legacy_private_entry

        added = await runtime.fact_store.arestore_cold_facts(
            name,
            lambda row: (
                legacy_ingame_cleanup.owned(row, archived_ids, stamps)
                and row.get("id") not in done
                and bool(row.get("arbitration_archived_at"))
                and is_legacy_private_entry(row)
            ),
        )

        active = await runtime.fact_store.aload_facts(name)
        archive = await asyncio.to_thread(_read_archive, name)
        cold_stubs = await asyncio.to_thread(cold_store.status, str(directory))
        reconciled = _reconcile_restored_copies(marker, active, archive, cold_stubs)

        orig_to_new_id: dict[str, str] = {}
        for row in [*archive, *active, *added]:
            if not isinstance(row, dict) or not is_legacy_private_entry(row):
                continue
            orig_id = row.get("restored_from")
            new_id = row.get("id")
            if isinstance(orig_id, str) and orig_id and isinstance(new_id, str) and new_id:
                orig_to_new_id[orig_id] = new_id

        retired_set = {
            rid for rid in (marker.get("retiredReflections") or ()) if isinstance(rid, str) and rid
        }
        owned_fact_ids = (
            archived_ids
            | set(orig_to_new_id.keys())
            | {fid for fid in (marker.get("restored") or ()) if isinstance(fid, str) and fid}
        )
        revived_orig_ids, handled_orig_ids = await _revive_retired_reflections(
            name,
            retired_set,
            orig_to_new_id,
            owned_fact_ids=owned_fact_ids,
        )
        if handled_orig_ids:
            handled_set = set(handled_orig_ids)
            marker["retiredReflections"] = [
                rid for rid in (marker.get("retiredReflections") or ()) if rid not in handled_set
            ]

        if added or removed_cards or reconciled or handled_orig_ids:
            restored_list = marker.setdefault("restored", [])
            _append_unique(
                restored_list,
                [row.get("restored_from") or row.get("id") for row in added if isinstance(row, dict)],
            )
            # Prevent restored copies (with original pre-cutoff timestamps and fresh ids)
            # from being automatically re-archived if cleanup is later re-enabled.
            judged_ids = marker.setdefault("judgedIds", [])
            _append_unique(
                judged_ids,
                [row.get("id") for row in added if isinstance(row, dict)],
            )
            marker["restoredOptOut"] = True
            marker["stage"] = "done"
            marker["candidateIds"] = []
            marker["decisions"] = {}
            marker["groupFailures"] = {}
            if not marker.get("finishedAt"):
                marker["finishedAt"] = datetime.now().isoformat()

            from memory.hybrid_recall import _invalidate_pool_cache
            from .long_term_sync import aqueue_capture_after_extraction

            _invalidate_pool_cache()
            if added or removed_cards or reconciled or revived_orig_ids:
                await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
            await asyncio.to_thread(_save_marker, directory, marker)

        return {
            "restored": len(added),
            "removed_cards": removed_cards,
            "revived_reflections": len(revived_orig_ids),
        }
