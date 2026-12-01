"""Semantic claim gate: model classifies, then audits its own label.

This is the follow-up path for the write-side hypothetical guard (see
``docs/architecture/fact-gate-ai-review.md``).  It is deliberately *not* wired
into ``facts/write_pipeline.py`` yet: the deterministic guard in
``memory/fact_guard.py`` stays the only runtime decision until shadow-mode data
shows the model agrees with it often enough.

Nothing here performs network I/O.  ``classifier`` and ``reviewer`` are
injected callables, so the gate can be driven by the project's own model client
in production and by a stub in tests.

Invariants that keep the gate honest:

* every verdict must carry an ``evidence_span`` that appears verbatim in the
  candidate text, otherwise the verdict is discarded;
* the reviewer may override the first pass only when its own evidence span is
  also grounded, and the override is recorded as ``audit-override`` so a
  disagreement becomes a labelling candidate instead of a silent flip;
* any transport/schema failure falls back to the deterministic guard, never to
  an LLM guess.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

CLAIM_TYPES = ("fact", "hypothetical", "roleplay", "instruction", "unclear")

# Bounded: facts are written continuously, so an unbounded text->decision map
# would grow without limit in a long-running process.
CACHE_MAX = 4096

# Keep this rubric short and behavioural: a long rubric recreates the
# rule-stacking problem the regex guard already suffers from.
RUBRIC = """\
R1 imperative frame: the sentence opens with 请/請/帮我/幫忙/pretend/act as/imagine/let's and has
   no real consequent -> roleplay or instruction.
R2 first-person hypothesis: 如果/假如/要是 + 我/你/您 + 是/成为/变成 + a role -> hypothetical.
R3 complete assertion: the sentence has a subject and a stating predicate (...是...的日常/特点/优势/
   最喜欢的X, ...is fun, ...helps someone relax); a quoted role-play phrase inside it is content,
   not the claim -> fact.
R4 real consequent: a third-person condition plus a comma and an executable consequent
   (提醒/带/建议/通知/...) is a care instruction -> fact.
R5 noun vs adverb: 确诊/確診 is a noun, 的确/的確 is an adverb; 的+pronoun is possessive,
   的+adverb is not.
R6 uncertainty: mixed frames, unclear antecedent, or no usable evidence -> unclear, and the
   write path treats unclear conservatively.
"""


@dataclass(frozen=True)
class Verdict:
    claim_type: str
    confidence: float
    evidence_span: str
    reason: str

    def as_dict(self) -> dict:
        return {
            "claim_type": self.claim_type,
            "confidence": self.confidence,
            "evidence_span": self.evidence_span,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Audit:
    agree: bool
    corrected_claim_type: str
    violated_rule: str
    evidence_span: str
    reason: str


@dataclass
class Decision:
    drop: bool
    claim_type: str
    source: str
    verdict: Verdict | None = None
    audit: Audit | None = None
    needs_label: bool = False
    notes: list[str] = field(default_factory=list)


class VerdictError(ValueError):
    """Raised when a model reply does not satisfy the gate contract."""


def ngrams(text: str, n: int = 3) -> set[str]:
    text = re.sub(r"\s+", "", text.lower())
    return {text[i : i + n] for i in range(max(1, len(text) - n + 1))}


def retrieve_neighbors(
    text: str, corpus: Iterable[Mapping], k: int = 4
) -> list[Mapping]:
    """Lexical nearest neighbours; the gate must not depend on a vector store."""
    target = ngrams(text)
    scored: list[tuple[float, Mapping]] = []
    for row in corpus:
        other = ngrams(str(row["text"]))
        union = target | other
        if not union:
            continue
        scored.append((len(target & other) / len(union), row))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [row for score, row in scored[:k] if score > 0]


def span_is_grounded(text: str, span: str) -> bool:
    return bool(span) and span in text


_RULE_ID_RE = re.compile(r"^R[1-6](?:\b|$)")


def rule_is_valid(rule: str) -> bool:
    """An override must cite one of the rubric rules, not just a verdict."""
    return bool(_RULE_ID_RE.match(rule.strip()))


def _coerce_claim_type(value: object) -> str:
    if not isinstance(value, str) or value not in CLAIM_TYPES:
        raise VerdictError(f"invalid claim_type {value!r}")
    return value


def parse_verdict(payload: Mapping, text: str) -> Verdict:
    """Validate a classifier reply against the contract, or raise."""
    if not isinstance(payload, Mapping):
        raise VerdictError("classifier reply is not an object")
    claim_type = _coerce_claim_type(payload.get("claim_type"))
    try:
        confidence = float(payload.get("confidence"))
    except (TypeError, ValueError) as exc:
        raise VerdictError("confidence is not a number") from exc
    if not 0.0 <= confidence <= 1.0:
        raise VerdictError("confidence outside [0, 1]")
    span = str(payload.get("evidence_span") or "")
    if not span_is_grounded(text, span):
        raise VerdictError("evidence_span is not a verbatim slice of the candidate")
    reason = str(payload.get("reason") or "").strip()
    if not reason:
        raise VerdictError("reason is empty")
    return Verdict(
        claim_type=claim_type, confidence=confidence, evidence_span=span, reason=reason
    )


def parse_audit(payload: Mapping) -> Audit:
    if not isinstance(payload, Mapping):
        raise VerdictError("reviewer reply is not an object")
    agree = payload.get("agree")
    if not isinstance(agree, bool):
        raise VerdictError("agree is not a boolean")
    corrected = str(payload.get("corrected_claim_type") or "")
    if corrected and corrected not in CLAIM_TYPES:
        raise VerdictError(f"invalid corrected_claim_type {corrected!r}")
    return Audit(
        agree=agree,
        corrected_claim_type=corrected,
        violated_rule=str(payload.get("violated_rule") or ""),
        evidence_span=str(payload.get("evidence_span") or ""),
        reason=str(payload.get("reason") or ""),
    )


def render_classifier_prompt(
    text: str, neighbors: Iterable[Mapping]
) -> tuple[str, str]:
    """Return ``(system, user)`` for the first pass."""
    examples = "\n".join(f"- [{row['label']}] {row['text']}" for row in neighbors)
    system = (
        "Decide whether a candidate memory text asserts a real fact or is an explicit hypothesis,"
        " role-play, or role-play request. Reply with JSON only:\n"
        '{"claim_type": "fact|hypothetical|roleplay|instruction|unclear", "confidence": <0..1>,'
        ' "evidence_span": "<verbatim slice of the candidate>", "reason": "<one sentence>"}\n'
        "Rules:\n" + RUBRIC
    )
    user = f"candidate:\n{text}\n\nlabelled neighbours:\n{examples}"
    return system, user


def render_reviewer_prompt(
    text: str, verdict: Mapping, neighbors: Iterable[Mapping]
) -> tuple[str, str]:
    """Return ``(system, user)`` for the self-audit pass."""
    examples = "\n".join(f"- [{row['label']}] {row['text']}" for row in neighbors)
    system = (
        "You are reviewing a previous classification of a candidate memory text. Check it against"
        " the rubric and the labelled neighbours, and correct it only when you can point at a"
        " verbatim slice of the candidate as evidence. Reply with JSON only:\n"
        '{"agree": true|false, "corrected_claim_type": "...", "violated_rule": "R1|R2|...|",'
        ' "evidence_span": "<verbatim slice of the candidate>", "reason": "<one sentence>"}\n'
        "If you cannot ground your evidence in the candidate, answer agree=true and change nothing.\n"
        "Rules:\n" + RUBRIC
    )
    user = f"candidate:\n{text}\n\nprevious verdict:\n{json.dumps(verdict, ensure_ascii=False)}\n\nlabelled neighbours:\n{examples}"
    return system, user


class ClaimGate:
    """Two-pass gate; the deterministic guard remains the fallback."""

    def __init__(
        self,
        classifier: Callable[[str, list[Mapping]], Mapping],
        reviewer: Callable[[str, Mapping, list[Mapping]], Mapping],
        corpus: list[Mapping],
        *,
        mode: str = "llm",
        confidence_floor: float = 0.6,
        regex_fallback: Callable[[str], bool] | None = None,
    ) -> None:
        if mode not in {"regex", "llm", "shadow"}:
            raise ValueError(f"unknown mode {mode!r}")
        self.classifier = classifier
        self.reviewer = reviewer
        self.corpus = corpus
        self.mode = mode
        self.confidence_floor = confidence_floor
        self.regex_fallback = regex_fallback
        self._cache: dict[str, Decision] = {}

    def decide(self, text: str) -> Decision:
        key = hashlib.sha256(text.encode("utf-8")).hexdigest()
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        decision = self._decide(text)
        # A transport failure is an environment condition, not a property of the
        # text: caching it would pin a text to the fallback for the process
        # lifetime and skew shadow-mode agreement.  Only real verdicts are cached.
        if decision.source != "regex-fallback":
            while len(self._cache) >= CACHE_MAX:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = decision
        return decision

    def _decide(self, text: str) -> Decision:
        if self.mode == "regex":
            return self._fallback(text, "mode=regex")

        neighbors = retrieve_neighbors(text, self.corpus)
        try:
            verdict = parse_verdict(self.classifier(text, neighbors), text)
        except Exception as exc:  # noqa: BLE001 - any failure must fall back
            return self._fallback(text, f"classifier rejected: {type(exc).__name__}")

        if self.mode == "shadow":
            base = self._fallback(text, "mode=shadow")
            return Decision(
                drop=base.drop,
                claim_type=verdict.claim_type,
                source="shadow",
                verdict=verdict,
                needs_label=base.drop != (verdict.claim_type != "fact"),
                notes=[
                    f"regex_drop={base.drop}",
                    f"model_drop={verdict.claim_type != 'fact'}",
                ],
            )

        try:
            audit = parse_audit(self.reviewer(text, verdict.as_dict(), neighbors))
        except Exception as exc:  # noqa: BLE001
            return self._fallback(text, f"reviewer rejected: {type(exc).__name__}")

        if not audit.agree:
            if not rule_is_valid(audit.violated_rule):
                return self._fallback(text, "audit override without a valid rule id")
            if audit.corrected_claim_type and span_is_grounded(
                text, audit.evidence_span
            ):
                claim_type = audit.corrected_claim_type
                return Decision(
                    drop=claim_type != "fact",
                    claim_type=claim_type,
                    source="audit-override",
                    verdict=verdict,
                    audit=audit,
                    needs_label=True,
                )
            return self._fallback(text, "audit disagreement without grounded evidence")

        claim_type = verdict.claim_type
        if claim_type == "unclear" or verdict.confidence < self.confidence_floor:
            return Decision(
                drop=True,
                claim_type=claim_type,
                source="low-confidence",
                verdict=verdict,
                audit=audit,
                needs_label=True,
            )
        return Decision(
            drop=claim_type != "fact",
            claim_type=claim_type,
            source="llm",
            verdict=verdict,
            audit=audit,
        )

    def _fallback(self, text: str, note: str) -> Decision:
        if self.regex_fallback is None:
            return Decision(
                drop=True, claim_type="unclear", source="fallback-missing", notes=[note]
            )
        return Decision(
            drop=bool(self.regex_fallback(text)),
            claim_type="unclear",
            source="regex-fallback",
            notes=[note],
        )
