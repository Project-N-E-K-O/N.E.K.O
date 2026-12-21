"""Reflection IDs, schema defaults, and archive preparation."""

from __future__ import annotations

import hashlib
import math
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta

from config import REFLECTION_COVERED_FACT_IDS_MAX


REFLECTION_ARCHIVE_DAYS = 30


def reflection_id_from_facts(source_fact_ids: list[str]) -> str:
    """Return the deterministic ID for a set of source fact IDs."""
    digest = hashlib.sha256()
    for fact_id in sorted(source_fact_ids):
        digest.update(fact_id.encode("utf-8"))
        digest.update(b"\x00")
    return f"ref_{digest.hexdigest()[:16]}"


def mobile_batch_id(fact_ids: list[str]) -> str:
    """Match the mobile receipt, including JavaScript's UTF-16 ordering and code units."""
    encoded = sorted(fid.encode('utf-16-be') for fid in fact_ids)
    material = b'\x00\x00'.join(encoded)
    value = 2166136261
    for i in range(0, len(material), 2):
        unit = (material[i] << 8) | material[i + 1]
        value = ((value ^ unit) * 16777619) & 0xffffffff
    return f"local-reflection-{value:x}"


def rewrite_reflection_text(entry, text):
    """A confirmed rewrite keeps the impression and its votes, but releases the old synthesis receipt."""
    from memory._embeddings.schema import clear_embedding_fields

    meta = entry.get('_sync_metadata') or {}
    # Older desktop primaries used their deterministic ID as the only receipt.
    if entry.get('synthesis_batch_id') or meta.get('synthesisBatchId') or str(entry.get('id', '')).startswith('ref_'):
        entry['_sync_metadata'] = {**meta, 'synthesisBatchId': 'invalidated'}
    entry['text'] = text
    clear_embedding_fields(entry)
    entry.pop('embedding_model', None)
    entry.pop('embedding_text_hash', None)


def incomplete_synthesis_topics(rows):
    """A surviving topic can certify the whole batch only while its other topics are still valid."""
    from memory.introspection import is_permanently_suppressed

    live = set()
    revoked_batches = set()
    topics = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        marker = row.get('synthesis_batch_id') or (row.get('_sync_metadata') or {}).get('synthesisBatchId')
        if not marker:
            continue
        key = (row.get('entity'), row.get('id'))
        if (row.get('status', 'pending') in ('pending', 'confirmed', 'promoted')
                and (row.get('_sync_metadata') or {}).get('synthesisBatchId') != 'invalidated'
                and not row.get('voided_at') and not is_permanently_suppressed(row)):
            live.add((marker, *key))
        else:
            revoked_batches.add(marker)
        topics.append((row, marker, key))
    incomplete = set()
    for row, marker, key in topics:
        siblings = row.get('_synthesis_siblings')
        if marker in revoked_batches or (siblings and any((marker, *ref) not in live for ref in siblings)):
            incomplete.add(key)
    return incomplete


def synthesis_scoring_inputs(facts):
    """Capture the source classification, importance and observation time used by synthesis."""
    from memory.evidence import is_ai_disclosure
    from memory.facts import safe_importance

    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY
    return {(f.get('entity') or '', f['id']): (is_ai_disclosure(f), safe_importance(f), f.get('created_at'),
                                             f.get(SYNTHESIS_CARRIED_KEY))
            for f in facts}


def synthesis_seed(facts, *, scoped=False):
    from memory.evidence import initial_reinforcement_from_importance, is_ai_disclosure
    from memory.facts import safe_importance

    importance = max((safe_importance(f) for f in facts if not is_ai_disclosure(f)), default=0)
    return max(0.1 if scoped else 0.0, initial_reinforcement_from_importance(importance))


def synthesis_sources(row):
    return row.get('_synthesis_sources') or row.get('_mobile_batch_sources') or []


def unvoted_synthesis_seed(meta):
    """An explicit initial score still carried by an unvoted, batch-attributed impression."""
    ids = meta.get('sourceFactIds') or []
    points = meta.get('reinforcement')
    if (meta.get('status') == 'pending' and meta.get('sourceAttribution') == 'batch'
            and points is not None and meta.get('evidenceReview') == 'supported'
            and not meta.get('userConfirmCount') and not meta.get('userFactReinforceCount') and not meta.get('signalFactIds')
            and meta.get('reinLastSignalAt') == (meta.get('createdAt') if points else None)
            and ids):
        return {'ids': list(ids), 'points': points}


def mobile_synthesis_seed(meta, proof):
    seed = unvoted_synthesis_seed(meta)
    if seed and set(seed['ids']).issubset(source[1] for source in proof):
        return seed


def matches_synthesis_feedback(start, before, after):
    """A score may include both counted votes and engaged conversation turns, whose count is not exported."""
    from config import EVIDENCE_REINFORCEMENT_CAP, USER_ENGAGED_DELTA

    score = after['reinforcement']
    votes = (before.get('userFactReinforceCount', 0), after.get('userFactReinforceCount', 0),
             after.get('userConfirmCount', 0) - before.get('userConfirmCount', 0))
    return any(matches_synthesis_vote_score(start + turns * USER_ENGAGED_DELTA, score, *votes)
               for turns in range(math.ceil(EVIDENCE_REINFORCEMENT_CAP / USER_ENGAGED_DELTA) + 1))


def matches_synthesis_vote_score(start, score, old_supports, supports, confirmations, *, shared=False):
    from config import EVIDENCE_REINFORCEMENT_CAP, USER_CONFIRM_DELTA, USER_ENGAGED_DELTA, USER_FACT_REINFORCE_DELTA
    from memory.evidence import MANUAL_REFLECTION_CONFIRM_POINTS, fact_combo_bonus

    added = supports - old_supports
    if added < 0 or confirmations < 0:
        return False
    low = start + added * USER_FACT_REINFORCE_DELTA + fact_combo_bonus(old_supports, added) + confirmations * USER_CONFIRM_DELTA
    if shared and not confirmations and score < EVIDENCE_REINFORCEMENT_CAP:
        # A pre-receipt shared version may have advanced through ordinary, uncounted conversation.
        engagements = max(0, round((score - low) / USER_ENGAGED_DELTA))
        return math.isclose(low + engagements * USER_ENGAGED_DELTA, score, abs_tol=1e-9)
    step = MANUAL_REFLECTION_CONFIRM_POINTS - USER_CONFIRM_DELTA
    # Button and chat confirmations share one counter. Check the possible mix without iterating over votes.
    if score == EVIDENCE_REINFORCEMENT_CAP:
        return low + confirmations * step >= EVIDENCE_REINFORCEMENT_CAP
    buttons = min(confirmations, max(0, round((score - low) / step)))
    return math.isclose(min(EVIDENCE_REINFORCEMENT_CAP, low + buttons * step), score, abs_tol=1e-9)


def recovered_synthesis_evidence(row, facts, *, projected_seeds=None):
    """Reprice the original seed once; later user signals have their own clocks and counters."""
    from config import EVIDENCE_REINFORCEMENT_CAP
    from memory.evidence import current_fact_source_counts

    if (row.get('_sync_metadata') or {}).get('synthesisBatchId') == 'invalidated':
        return {}
    sources = synthesis_sources(row)
    proof = {fid: (owner, digest) for owner, fid, digest in sources}
    saved_seed = row.get('_synthesis_seed')
    mobile = '_synthesis_sources' not in row
    if not saved_seed and mobile:
        saved_seed = mobile_synthesis_seed(row.get('_sync_metadata') or {}, sources)
    cited = saved_seed['ids'] if saved_seed else row.get('source_fact_ids') or []
    if not cited or any(fid not in facts or fid not in proof or
                        not isinstance(facts[fid].get('text'), str) or
                        proof[fid] != (facts[fid].get('entity') or '', hashlib.sha256(facts[fid]['text'].encode()).hexdigest())
                        for fid in cited):
        return {}
    counts = current_fact_source_counts(row, facts)
    patch = {'fact_source_counts': counts} if counts != row.get('fact_source_counts') else {}
    pristine = (row.get('rein_last_signal_at') in (None, row.get('created_at'))
                and not row.get('user_confirm_count') and not row.get('user_fact_reinforce_count'))
    if not saved_seed and (mobile or not pristine):
        return patch  # Old snapshots have no separate baseline to subtract from later votes.
    points = synthesis_seed([facts[fid] for fid in cited], scoped=bool(row.get('subject_kind')))
    before = saved_seed['points'] if saved_seed else row.get('reinforcement', 0)
    if projected_seeds is not None and row.get('id') and row.get('entity'):
        projected_seeds.setdefault(row['entity'], {})[row['id']] = {'ids': list(cited), 'points': points}
    if before != points:
        patch['_synthesis_seed'] = {'ids': list(cited), 'points': points}
        patch['reinforcement'] = points if pristine else min(EVIDENCE_REINFORCEMENT_CAP, (row.get('reinforcement') or 0) + (points - before))
        if pristine:
            patch['rein_last_signal_at'] = row.get('created_at') if points else None
    return patch


def mobile_batch_sources(rows):
    """Private recovery proof. Ordering and display timestamps do not change the evidence."""
    return sorted([subject, fid, hashlib.sha256(text.encode()).hexdigest()]
                  for subject, fid, text in rows)


def merge_covered_fact_ids(entry: dict, fact_ids: list[str]) -> bool:
    """Append fact ids to ``entry['covered_fact_ids']``; True when it changed.

    Shared by reflections and persona entries. The list is an audit trail of
    batches that synthesis skipped as already covered by this entry, so it
    keeps first-seen order, drops duplicates, and keeps only the newest
    ``REFLECTION_COVERED_FACT_IDS_MAX`` ids. It never touches evidence.
    """
    existing = [
        fid for fid in (entry.get("covered_fact_ids") or [])
        if isinstance(fid, str)
    ]
    seen = set(existing)
    merged = list(existing)
    for fid in fact_ids:
        if isinstance(fid, str) and fid and fid not in seen:
            merged.append(fid)
            seen.add(fid)
    merged = merged[-REFLECTION_COVERED_FACT_IDS_MAX:]
    if merged == (entry.get("covered_fact_ids") or []):
        return False
    entry["covered_fact_ids"] = merged
    return True


def refine_reflection_id(text: str, *, now: datetime | None = None) -> str:
    """Return a collision-resistant salted ID for a newly refined reflection."""
    salt = f"{(now or datetime.now()).isoformat()}|{uuid.uuid4().hex}"
    return f"ref_{hashlib.sha1(f'{text}|{salt}'.encode('utf-8')).hexdigest()[:16]}"


def normalize_reflection(entry: dict) -> dict:
    """Fill current reflection schema defaults in-place."""
    defaults = {
        "reinforcement": 0.0,
        "disputation": 0.0,
        "rein_last_signal_at": None,
        "disp_last_signal_at": None,
        "sub_zero_days": 0,
        "sub_zero_last_increment_date": None,
        "user_fact_reinforce_count": 0,
        "user_confirm_count": 0,
        "absorbed_into": None,
        "last_promote_attempt_at": None,
        "promote_attempt_count": 0,
        "last_promote_failure": None,
        "promote_blocked_reason": None,
        "recent_mentions": [],
        "suppress": False,
        "suppressed_at": None,
        "relation_type": None,
        "subject": None,
        "temporal_scope": None,
        "event_when_raw": None,
        "event_start_at": None,
        "event_end_at": None,
        "schema_version": 1,
        "embedding": None,
        "embedding_text_sha256": None,
        "embedding_model_id": None,
        "last_refine_cluster_hash": None,
        "last_refine_at": None,
    }
    for key, value in defaults.items():
        entry.setdefault(key, value)
    return entry


def prepare_save_reflections(
    reflections: list[dict],
    all_on_disk: list[dict],
    *,
    now: datetime | None = None,
) -> tuple[list[dict], list[dict], list[dict]]:
    """Compute ``(merged_main, to_archive, keep_in_main)`` without I/O."""
    active_ids = {item["id"] for item in reflections if "id" in item}
    cutoff = (now or datetime.now()) - timedelta(days=REFLECTION_ARCHIVE_DAYS)
    keep_in_main: list[dict] = []
    to_archive: list[dict] = []
    for item in all_on_disk:
        if item.get("id") in active_ids:
            continue
        status = item.get("status")
        if status in ("promoted", "denied"):
            timestamp = (
                item.get("promoted_at")
                or item.get("denied_at")
                or item.get("created_at", "")
            )
            try:
                if datetime.fromisoformat(timestamp) < cutoff:
                    to_archive.append(item)
                    continue
            except (ValueError, TypeError):
                # Missing or malformed timestamps stay in the main file so
                # archival never discards an entry whose age is unknown.
                pass
            keep_in_main.append(item)
        elif status in ("merged", "promote_blocked"):
            keep_in_main.append(item)
    return reflections + keep_in_main, to_archive, keep_in_main


def make_archive_stamper(now_iso: str) -> Callable[[list[dict], str], None]:
    """Build the per-shard callback that stamps archived entries."""

    def stamp(chunk: list[dict], shard_basename: str) -> None:
        for entry in chunk:
            entry["archived_at"] = now_iso
            entry["archive_shard_path"] = shard_basename

    return stamp
