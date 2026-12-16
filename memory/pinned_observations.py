"""Local version links for proven replacements of ordinary personal observations."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re
from itertools import chain, islice

_REF = re.compile(r"[0-9a-f]{64}")


def valid_ref(value: object) -> bool:
    return isinstance(value, str) and _REF.fullmatch(value) is not None


class _LinkedCandidate(dict):
    """Keep the local reference out of the extracted mapping and model input."""

    __slots__ = ("ref", "previous_ref")

    def __init__(self, candidate: dict, ref: str, previous_ref: str | None = None):
        super().__init__(candidate)
        self.ref = ref
        self.previous_ref = previous_ref


def merged_observations(extracted) -> dict[tuple[str, str], str]:
    """Resolve each verified version to the one actually persisted by this batch."""
    final = {}
    if not isinstance(extracted, list):
        return final
    # Exact merges arrive in write order. Walking backwards resolves A → B → C
    # for both the old pin (A) and the first candidate retained by dedup (B).
    for item in reversed(extracted):
        if isinstance(item, _LinkedCandidate) and item.previous_ref:
            text = item["text"]
            final[text, item.previous_ref] = final.get((text, item.ref), item.ref)
    return final


def candidate_ref(raw: dict) -> str | None:
    return raw.ref if isinstance(raw, _LinkedCandidate) else None


def _fingerprint(row: dict) -> str | None:
    # The resolver can revise a fact in place. A stable row ID alone would
    # turn that revision into evidence about a different observation.
    fields = [row.get(k) for k in ("id", "text", "created_at", "entity", "source")]
    messages = row.get("source_message_ids")
    if (not all(isinstance(v, str) and v.strip() for v in fields)
            or not isinstance(messages, list) or not messages
            or not all(isinstance(m, str) and m.strip() for m in messages)):
        return None
    # Keep the 279 digest scheme readable across an opt-out round trip.
    try:
        payload = json.dumps(
            ["commitment-v1", *fields, messages, row.get("source_created_at")],
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError):
        return None
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _observation(row: dict) -> bool:
    """Cheap source checks shared by the read gate and the exact comparison."""
    if (row.get("source") != "user_observation" or row.get("entity") != "master"
            or not isinstance(row.get("source_created_at"), str) or not row["source_created_at"].strip()
            or row.get("event_when_raw") or row.get("event_end_at") or row.get("commitment_ref")
            or row.get("event_start_at") not in (None, row.get("created_at"))
            or row.get("external_import") or row.get("messenger_note")
            or row.get("speaker_id") or row.get("speaker_provenance_mixed")):
        return False
    messages = row.get("source_message_ids")
    return isinstance(messages, list) and bool(messages) and all(
        isinstance(key, str) and re.fullmatch(r"sync:[0-9a-f]{32}|desktop:[0-9a-f]{64}", key)
        for key in messages
    )


def observation_candidates(rows):
    """Two comparable observations are necessary to prove a replacement.

    Only inspect up to the second possible match before reading the pin file.
    Resume from that cursor, including both hits and all subsequent rows.
    The caller still checks the exact text and version of each potential match.
    """
    remaining = iter(rows)
    pair = tuple(islice(filter(_observation, remaining), 2))
    return chain(pair, remaining) if len(pair) == 2 else None


def fact_ref(name: str, row: dict) -> str | None:
    """Only a complete, untimed personal observation has a comparable pin version."""
    if not name or not _observation(row):
        return None
    digest = _fingerprint(row)
    if not digest:
        return None
    return hashlib.sha256(f"fact-pin-v1:{name}:{digest}".encode()).hexdigest()


def link_observation(name: str, candidate: dict, row: dict) -> dict:
    """Keep the reference local to the pin. No new fields on ordinary facts."""
    ref = fact_ref(name, row)
    return _LinkedCandidate(candidate, ref) if ref else candidate


def link_reassertion(name: str, candidate: dict, row: dict, previous: dict, proof: dict) -> dict:
    """A user can switch A → B → A. Only the *new* citation links the merged A."""
    if (row.get("text") != candidate.get("text")
            or candidate.get("entity", "master") != "master" or candidate.get("event_when")
            or not previous.get("source_message_ids") or not proof.get("source_message_ids")
            or proof.get("source_created_at") != row.get("source_created_at")):
        return candidate
    try:
        cited = set(proof["source_message_ids"])
        last = datetime.fromisoformat(previous["source_created_at"])
        if (not cited.difference(previous["source_message_ids"])
                or not set(previous["source_message_ids"]).issubset(row["source_message_ids"])
                or not cited.issubset(row["source_message_ids"])
                or datetime.fromisoformat(proof["source_created_at"]) <= last):
            return candidate
    except (KeyError, ValueError, TypeError):
        return candidate
    ref = fact_ref(name, row)
    if not ref:
        return candidate
    before = dict(row, source_message_ids=previous["source_message_ids"],
                  source_created_at=previous["source_created_at"])
    return _LinkedCandidate(candidate, ref, fact_ref(name, before))
