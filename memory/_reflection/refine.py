"""Pure constructors used by reflection refinement."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging

from memory.evidence import (
    counted_fact_ids,
    merge_fact_source_counts,
    merge_observed_days,
    merged_evidence_state,
    observed_days,
)
from memory.scopes import (
    MemoryScopeError,
    is_legacy_private_entry,
    subject_from_entry,
)
from memory.speaker_trust import (
    finite_trust_score,
    normalize_trust,
    provenance_of_entries,
)

logger = logging.getLogger(__name__)

_SCOPE_FIELDS = ("subject_kind", "subject_id", "scope")
_PROVENANCE_KEYS = (
    "speaker_id",
    "speaker_label",
    "speaker_trust",
    "speaker_entity_id",
    "speaker_provenance_mixed",
)


def _parse_oldest_at(value: object) -> tuple[datetime, str] | None:
    """Return ``(naive_local_dt, original_iso)`` when ``value`` is a valid ISO timestamp."""
    if not isinstance(value, str) or not value.strip():
        return None
    from memory.temporal import _parse_iso_safe, to_naive_local

    parsed = to_naive_local(_parse_iso_safe(value))
    if parsed is None:
        return None
    return parsed, value


def _merged_source_facts_oldest_at(
    srcs: list[dict],
    fact_source_ids: list[str],
    absorbed_facts=(),
) -> str | None:
    """Compute earliest ``source_facts_oldest_at`` across merged sources and absorbed facts.

    Returns ``None`` whenever any source reflection or any absorbed fact lacks a
    parseable timestamp (including when a ``fact_source_ids`` entry has no
    corresponding dict in ``absorbed_facts``), preserving conservative hiding by
    ``retired_persona_hides``.
    """
    if not srcs:
        return None
    timestamps: list[tuple[datetime, str]] = []
    for source in srcs:
        if not isinstance(source, dict):
            return None
        parsed = _parse_oldest_at(source.get("source_facts_oldest_at"))
        if parsed is None:
            return None
        timestamps.append(parsed)

    absorbed_list = [f for f in (absorbed_facts or ()) if isinstance(f, dict)]
    absorbed_by_id = {
        f["id"]: f for f in absorbed_list
        if isinstance(f.get("id"), str) and f["id"]
    }
    checked_fact_ids: set[str] = set()
    for fid in fact_source_ids or ():
        fact = absorbed_by_id.get(fid)
        if fact is None:
            return None
        parsed = _parse_oldest_at(fact.get("created_at"))
        if parsed is None:
            return None
        timestamps.append(parsed)
        checked_fact_ids.add(fid)

    for fact in absorbed_list:
        fid = fact.get("id")
        if isinstance(fid, str) and fid in checked_fact_ids:
            continue
        parsed = _parse_oldest_at(fact.get("created_at"))
        if parsed is None:
            return None
        timestamps.append(parsed)

    return min(timestamps, key=lambda item: item[0])[1] if timestamps else None


def _carry_scope_and_provenance(
    target: dict,
    srcs: list[dict],
    extra_facts=(),
) -> dict:
    """Carry scope descriptor and speaker provenance onto a derived reflection.

    Both scope validation and speaker provenance folding run across ``srcs``
    plus any ``extra_facts`` (keeping ``srcs[0]`` first as the representative
    for ``provenance_of_entries``). Scoped reflections retain ``subject_kind``,
    ``subject_id``, and ``scope`` so they never downgrade into
    ``legacy_private``; corrupt partial descriptors stay fail-closed; and
    combining entries across distinct scopes raises :class:`MemoryScopeError`
    before ``target`` is mutated. Stale provenance keys on ``target`` are
    cleared before writing the folded provenance so an in-place modify never
    retains single-speaker trust/id after turning mixed.
    """
    entries = [row for row in (*srcs, *(extra_facts or ())) if isinstance(row, dict)]
    if not entries:
        return target

    descriptors: list[tuple] = []
    matched_subject = None
    partial_items: tuple[tuple[str, object], ...] = ()
    for row in entries:
        if is_legacy_private_entry(row):
            descriptors.append(("legacy",))
            continue
        subject = subject_from_entry(row)
        if subject is not None:
            descriptors.append(("subject", subject.key, subject.scope))
            matched_subject = subject
            continue
        partial = tuple(
            (field, row.get(field))
            for field in _SCOPE_FIELDS
            if row.get(field) is not None
        )
        descriptors.append(("partial", partial))
        partial_items = partial

    first_descriptor = descriptors[0]
    if any(desc != first_descriptor for desc in descriptors[1:]):
        raise MemoryScopeError("cannot merge reflections across different scopes")

    # Compute folded provenance BEFORE mutating ``target`` (``target`` may be
    # ``srcs[0]`` during in-place modify).
    new_provenance = provenance_of_entries(entries)
    if not new_provenance:
        # Fallback for older/fixture scoped rows carrying label or trust
        # without a stable speaker_id (provenance_of_entries requires speaker_id).
        labels = [str(row.get("speaker_label") or "").strip() for row in entries]
        non_empty_labels = [label for label in labels if label]
        if non_empty_labels:
            if len(non_empty_labels) == len(entries) and len(set(non_empty_labels)) == 1:
                new_provenance["speaker_label"] = non_empty_labels[0][:64]
            else:
                new_provenance["speaker_provenance_mixed"] = True
        if not new_provenance.get("speaker_provenance_mixed"):
            trusts = [finite_trust_score(row.get("speaker_trust")) for row in entries]
            if trusts and all(score is not None for score in trusts):
                new_provenance["speaker_trust"] = min(
                    normalize_trust(score) for score in trusts
                )

    kind = first_descriptor[0]
    if kind == "subject" and matched_subject is not None:
        target.update(matched_subject.as_entry_fields())
    elif kind == "partial":
        for field, value in partial_items:
            target[field] = value

    for key in _PROVENANCE_KEYS:
        target.pop(key, None)
    if new_provenance:
        target.update(new_provenance)

    return target


def _carry_user_backing(target: dict, srcs: list[dict], extra_facts=()) -> dict:
    """Carry the evidence-source accounting a produced reflection inherits.

    ``fact_source_counts`` is summed (absent when a source predates it, see
    ``merge_fact_source_counts``) and ``counted_fact_ids`` united with it;
    facts already counted on ``srcs`` are deduplicated out of ``extra_facts``
    so callers may pass all absorbed facts without double-counting.
    Both backing counters, ``user_confirm_count`` and
    ``user_fact_reinforce_count``, keep the maximum (the rule
    ``memory.evidence.merged_evidence_state`` uses), so a split or merge
    neither invents nor drops the user's backing that
    ``memory.evidence.awaits_user_signal`` checks.
    """
    already_counted: set[str] = set()
    for src in srcs:
        already_counted |= counted_fact_ids(src)
    deduped_extra: list[dict] = []
    seen_extra_ids: set[str] = set()
    for fact in extra_facts or ():
        if not isinstance(fact, dict):
            continue
        fid = fact.get("id")
        if isinstance(fid, str) and fid:
            if fid in already_counted or fid in seen_extra_ids:
                continue
            seen_extra_ids.add(fid)
        deduped_extra.append(fact)

    counts = merge_fact_source_counts(srcs, deduped_extra)
    if counts is not None:
        target["fact_source_counts"] = counts
        target["counted_fact_ids"] = sorted(already_counted | seen_extra_ids)
    for key in ("user_confirm_count", "user_fact_reinforce_count"):
        target[key] = max(
            (int(src.get(key, 0) or 0) for src in srcs),
            default=0,
        )
    # Scoped lines: the days they were seen in others' words (the promotion
    # gate, memory.evidence.scoped_promotion_ready) survive a merge or split.
    if any(src.get("subject_kind") or "observed_days" in src for src in srcs):
        target["observed_days"] = merge_observed_days(
            *(observed_days(src) for src in srcs)
        )
    return target


def build_split_reflection(
    src: dict,
    produce_item: dict,
    entity: str,
    now: datetime,
    *,
    split_count: int,
    id_factory: Callable[[str], str],
    normalizer: Callable[[dict], dict],
) -> dict:
    """Build one reflection produced by a split action."""
    text = str(produce_item.get("text", "")).strip()
    relation_type = produce_item.get("relation_type") or src.get("relation_type")
    temporal_scope = produce_item.get("temporal_scope") or src.get("temporal_scope")
    denominator = max(int(split_count), 2)
    status = src.get("status") or "pending"
    built = {
        "id": id_factory(text),
        "text": text,
        "entity": entity,
        "status": status,
        "source_fact_ids": list(src.get("source_fact_ids") or []),
        "created_at": now.isoformat(),
        "reinforcement": float(src.get("reinforcement", 0) or 0) / denominator,
        "disputation": float(src.get("disputation", 0) or 0) / denominator,
        "sub_zero_days": int(src.get("sub_zero_days", 0) or 0),
        "rein_last_signal_at": src.get("rein_last_signal_at"),
        "disp_last_signal_at": src.get("disp_last_signal_at"),
        "sub_zero_last_increment_date": src.get("sub_zero_last_increment_date"),
        "relation_type": relation_type,
        "temporal_scope": temporal_scope,
        "subject": src.get("subject"),
        "event_when_raw": src.get("event_when_raw"),
        "event_start_at": src.get("event_start_at"),
        "event_end_at": src.get("event_end_at"),
        "schema_version": src.get("schema_version", 2),
    }
    if status == "confirmed":
        confirmed_at = src.get("confirmed_at")
        built["confirmed_at"] = (
            confirmed_at
            if isinstance(confirmed_at, str) and confirmed_at.strip()
            else now.isoformat()
        )
        if src.get("auto_confirmed"):
            built["auto_confirmed"] = True
    split_oldest = _parse_oldest_at(src.get("source_facts_oldest_at"))
    if split_oldest is not None:
        built["source_facts_oldest_at"] = split_oldest[1]
    _carry_scope_and_provenance(built, [src])
    return normalizer(_carry_user_backing(built, [src]))


def build_merge_reflection(
    srcs: list[dict],
    fact_source_ids: list[str],
    produce: dict,
    entity: str,
    now: datetime,
    *,
    id_factory: Callable[[str], str],
    normalizer: Callable[[dict], dict],
    absorbed_facts: list[dict] = (),
) -> dict:
    """Build one reflection produced by a merge action.

    ``absorbed_facts`` are the fact dicts behind ``fact_source_ids`` when the
    caller has them; they join the source accounting.
    """
    text = str(produce.get("text", "")).strip()
    relation_type = produce.get("relation_type") or (
        srcs[0].get("relation_type") if srcs else None
    )
    temporal_scope = produce.get("temporal_scope") or (
        srcs[0].get("temporal_scope") if srcs else None
    )
    combined_fact_ids: set[str] = set(fact_source_ids)
    for source in srcs:
        combined_fact_ids.update(source.get("source_fact_ids") or [])
    status_priority = {"promoted": 3, "confirmed": 2, "pending": 1}
    best_status = max(
        (source.get("status", "pending") for source in srcs),
        key=lambda status: status_priority.get(status, 0),
        default="pending",
    )
    max_reinforcement = max(
        (float(source.get("reinforcement", 0) or 0) for source in srcs),
        default=0.0,
    )
    first = srcs[0] if srcs else {}
    built = {
        "id": id_factory(text),
        "text": text,
        "entity": entity,
        "status": best_status,
        "source_fact_ids": sorted(combined_fact_ids),
        "created_at": now.isoformat(),
        "reinforcement": max_reinforcement,
        "relation_type": relation_type,
        "temporal_scope": temporal_scope,
        "subject": first.get("subject"),
        "event_when_raw": first.get("event_when_raw"),
        "event_start_at": first.get("event_start_at"),
        "event_end_at": first.get("event_end_at"),
        "schema_version": first.get("schema_version", 2),
    }
    if best_status == "confirmed":
        confirmed_srcs = [s for s in srcs if s.get("status") == "confirmed"]
        confirmed_times: list[str] = []
        parsed_confirmed: list[tuple[datetime, str]] = []
        for source in confirmed_srcs:
            ts = source.get("confirmed_at")
            if isinstance(ts, str) and ts.strip():
                confirmed_times.append(ts)
                parsed = _parse_oldest_at(ts)
                if parsed is not None:
                    parsed_confirmed.append(parsed)
                else:
                    logger.debug(
                        "[build_merge_reflection] Skipping unparseable confirmed_at "
                        "(source_id=%s, value=%r)",
                        source.get("id"),
                        ts[:64],
                    )
        if parsed_confirmed:
            built["confirmed_at"] = min(parsed_confirmed, key=lambda item: item[0])[1]
        elif confirmed_times:
            built["confirmed_at"] = min(confirmed_times)
        else:
            built["confirmed_at"] = now.isoformat()
        if confirmed_srcs and all(s.get("auto_confirmed") for s in confirmed_srcs):
            built["auto_confirmed"] = True
    merged_oldest = _merged_source_facts_oldest_at(srcs, fact_source_ids, absorbed_facts)
    if merged_oldest is not None:
        built["source_facts_oldest_at"] = merged_oldest
    built.update(merged_evidence_state(srcs))
    _carry_scope_and_provenance(built, srcs, absorbed_facts)
    return normalizer(_carry_user_backing(
        built,
        srcs,
        absorbed_facts,
    ))
