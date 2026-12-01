"""Pure constructors used by reflection refinement."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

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

_SCOPE_FIELDS = ("subject_kind", "subject_id", "scope")


def _carry_scope_and_provenance(target: dict, srcs: list[dict]) -> dict:
    """Carry scope descriptor and speaker provenance onto a derived reflection.

    Scoped reflections must retain ``subject_kind``, ``subject_id``, and
    ``scope`` across split/merge so they never silently downgrade into
    ``legacy_private`` and leak into private chat. Corrupt partial scope
    descriptors stay fail-closed rather than losing their present fields, and
    merging across distinct scopes raises :class:`MemoryScopeError`.
    """
    if not srcs:
        return target

    descriptors: list[tuple] = []
    matched_subject = None
    partial_items: tuple[tuple[str, object], ...] = ()
    for src in srcs:
        if not isinstance(src, dict):
            continue
        if is_legacy_private_entry(src):
            descriptors.append(("legacy",))
            continue
        subject = subject_from_entry(src)
        if subject is not None:
            descriptors.append(("subject", subject.key, subject.scope))
            matched_subject = subject
            continue
        partial = tuple(
            (field, src.get(field))
            for field in _SCOPE_FIELDS
            if src.get(field) is not None
        )
        descriptors.append(("partial", partial))
        partial_items = partial

    unique_descriptors = set(descriptors)
    if len(unique_descriptors) > 1:
        raise MemoryScopeError("cannot merge reflections across different scopes")
    if unique_descriptors:
        kind = next(iter(unique_descriptors))[0]
        if kind == "subject" and matched_subject is not None:
            target.update(matched_subject.as_entry_fields())
        elif kind == "partial":
            for field, value in partial_items:
                target[field] = value

    folded_provenance = provenance_of_entries(srcs)
    if folded_provenance:
        target.update(folded_provenance)
    else:
        # Fallback for older/fixture scoped rows carrying label or trust
        # without a stable speaker_id (provenance_of_entries requires speaker_id).
        dict_srcs = [src for src in srcs if isinstance(src, dict)]
        labels = [str(src.get("speaker_label") or "").strip() for src in dict_srcs]
        non_empty_labels = [label for label in labels if label]
        if non_empty_labels:
            if len(non_empty_labels) == len(dict_srcs) and len(set(non_empty_labels)) == 1:
                target["speaker_label"] = non_empty_labels[0][:64]
            else:
                target["speaker_provenance_mixed"] = True
                return target
        trusts = [finite_trust_score(src.get("speaker_trust")) for src in dict_srcs]
        if trusts and all(score is not None for score in trusts):
            target["speaker_trust"] = min(normalize_trust(score) for score in trusts)

    return target


def _carry_user_backing(target: dict, srcs: list[dict], extra_facts=()) -> dict:
    """Carry the evidence-source accounting a produced reflection inherits.

    ``fact_source_counts`` is summed (absent when a source predates it, see
    ``merge_fact_source_counts``) and ``counted_fact_ids`` united with it;
    both backing counters, ``user_confirm_count`` and
    ``user_fact_reinforce_count``, keep the maximum (the rule
    ``memory.evidence.merged_evidence_state`` uses), so a split or merge
    neither invents nor drops the user's backing that
    ``memory.evidence.awaits_user_signal`` checks.
    """
    counts = merge_fact_source_counts(srcs, extra_facts)
    if counts is not None:
        target["fact_source_counts"] = counts
        counted: set[str] = set()
        for src in srcs:
            counted |= counted_fact_ids(src)
        counted |= {f["id"] for f in extra_facts if isinstance(f, dict) and f.get("id")}
        target["counted_fact_ids"] = sorted(counted)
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
        confirmed_times = [
            ts for source in srcs
            if isinstance((ts := source.get("confirmed_at")), str) and ts.strip()
        ]
        built["confirmed_at"] = (
            min(confirmed_times) if confirmed_times else now.isoformat()
        )
        if any(source.get("auto_confirmed") for source in srcs):
            built["auto_confirmed"] = True
    built.update(merged_evidence_state(srcs))
    _carry_scope_and_provenance(built, srcs)
    return normalizer(_carry_user_backing(
        built,
        srcs,
        absorbed_facts,
    ))
