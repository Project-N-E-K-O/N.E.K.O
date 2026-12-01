"""Two-pass claim gate: contract, self-audit override path, and fallbacks."""

from __future__ import annotations

import pytest

from memory.facts.claim_gate import (
    ClaimGate,
    VerdictError,
    parse_audit,
    parse_verdict,
    render_classifier_prompt,
    render_reviewer_prompt,
    retrieve_neighbors,
    span_is_grounded,
)
from tests.unit.test_fact_guard_golden_set import GOLDEN_KEEP_CASES, GOLDEN_REJECT_CASES

CORPUS = [{"text": text, "label": "drop"} for text in GOLDEN_REJECT_CASES] + [
    {"text": text, "label": "keep"} for text in GOLDEN_KEEP_CASES
]


def _fallback(text: str) -> bool:
    return any(
        cue in text for cue in ("假装", "假裝", "pretend", "Pretend", "如果我是")
    )


def _classifier(claim_type: str, span: str, confidence: float = 0.9):
    def classify(text: str, neighbors):
        return {
            "claim_type": claim_type,
            "confidence": confidence,
            "evidence_span": span,
            "reason": "stub",
        }

    return classify


def _reviewer(agree: bool, corrected: str = "", span: str = "", rule: str = "R3"):
    def review(text: str, verdict, neighbors):
        return {
            "agree": agree,
            "corrected_claim_type": corrected,
            "violated_rule": "" if agree else rule,
            "evidence_span": span,
            "reason": "stub",
        }

    return review


def test_verdict_requires_verbatim_evidence():
    text = "假裝是貓"
    with pytest.raises(VerdictError):
        parse_verdict(
            {
                "claim_type": "roleplay",
                "confidence": 0.9,
                "evidence_span": "猫",
                "reason": "x",
            },
            text,
        )
    verdict = parse_verdict(
        {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": "假裝是貓",
            "reason": "x",
        },
        text,
    )
    assert verdict.claim_type == "roleplay"


def test_verdict_rejects_unknown_type_and_bad_confidence():
    base = {
        "claim_type": "roleplay",
        "confidence": 0.9,
        "evidence_span": "猫",
        "reason": "x",
    }
    with pytest.raises(VerdictError):
        parse_verdict({**base, "claim_type": "guess"}, "猫")
    with pytest.raises(VerdictError):
        parse_verdict({**base, "confidence": 1.4}, "猫")
    with pytest.raises(VerdictError):
        parse_verdict({**base, "reason": ""}, "猫")


def test_audit_requires_boolean_agree():
    with pytest.raises(VerdictError):
        parse_audit({"agree": "false", "corrected_claim_type": "fact"})


def test_grounded_override_wins_and_is_flagged_for_labelling():
    gate = ClaimGate(
        _classifier("roleplay", "假装睡觉"),
        _reviewer(agree=False, corrected="fact", span="假装睡觉是小明的习惯"),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装睡觉是小明的习惯")
    assert decision.source == "audit-override"
    assert decision.drop is False
    assert decision.claim_type == "fact"
    assert decision.needs_label is True


def test_ungrounded_override_falls_back_to_deterministic_guard():
    gate = ClaimGate(
        _classifier("roleplay", "假装是猫"),
        _reviewer(agree=False, corrected="fact", span="not in the text"),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"
    assert decision.drop is True


@pytest.mark.parametrize(
    "explode",
    [
        lambda text, neighbors: (_ for _ in ()).throw(RuntimeError("transport")),
        lambda text, neighbors: {
            "claim_type": "roleplay",
            "confidence": 1.0,
            "evidence_span": "",
            "reason": "x",
        },
    ],
)
def test_classifier_failures_fall_back(explode):
    gate = ClaimGate(explode, _reviewer(agree=True), CORPUS, regex_fallback=_fallback)
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"
    assert decision.drop is True


def test_reviewer_failure_falls_back():
    gate = ClaimGate(
        _classifier("fact", "假装是猫"),
        lambda text, verdict, neighbors: (_ for _ in ()).throw(
            RuntimeError("reviewer down")
        ),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"


def test_low_confidence_is_conservative_and_flagged():
    gate = ClaimGate(
        _classifier("fact", "预约复诊", confidence=0.3),
        _reviewer(agree=True),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("提醒我预约复诊")
    assert decision.drop is True
    assert decision.source == "low-confidence"
    assert decision.needs_label is True


def test_unclear_type_is_dropped():
    gate = ClaimGate(
        _classifier("unclear", "提醒我预约复诊"),
        _reviewer(agree=True),
        CORPUS,
        regex_fallback=_fallback,
    )
    assert gate.decide("提醒我预约复诊").drop is True


def test_shadow_mode_keeps_regex_decision_and_records_disagreement():
    calls = {"classifier": 0}

    def classifier(text, neighbors):
        calls["classifier"] += 1
        return {
            "claim_type": "fact",
            "confidence": 0.9,
            "evidence_span": "假装是猫",
            "reason": "stub",
        }

    gate = ClaimGate(
        classifier,
        _reviewer(agree=True),
        CORPUS,
        mode="shadow",
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.drop is True
    assert decision.source == "shadow"
    assert decision.needs_label is True
    assert decision.verdict.claim_type == "fact"
    gate.decide("假装是猫")
    assert calls["classifier"] == 1


def test_regex_mode_never_calls_the_model():
    calls = {"classifier": 0, "reviewer": 0}

    def classifier(text, neighbors):
        calls["classifier"] += 1
        return {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": text,
            "reason": "stub",
        }

    def reviewer(text, verdict, neighbors):
        calls["reviewer"] += 1
        return {
            "agree": True,
            "corrected_claim_type": verdict["claim_type"],
            "violated_rule": "",
            "evidence_span": verdict["evidence_span"],
            "reason": "stub",
        }

    gate = ClaimGate(
        classifier, reviewer, CORPUS, mode="regex", regex_fallback=_fallback
    )
    decision = gate.decide("假装是猫")
    assert decision.drop is True
    assert decision.source == "regex-fallback"
    assert calls == {"classifier": 0, "reviewer": 0}


def test_neighbors_are_retrieved_and_prompts_carry_them():
    neighbors = retrieve_neighbors("如果我的确诊报告出来了", CORPUS)
    assert neighbors
    system, user = render_classifier_prompt("如果我的确诊报告出来了", neighbors)
    assert "claim_type" in system and "如果我的确诊报告出来了" in user
    system, user = render_reviewer_prompt(
        "如果我的确诊报告出来了", {"claim_type": "fact"}, neighbors
    )
    assert "evidence_span" in system and "previous verdict" in user


def test_gate_on_frozen_set_beats_single_pass_with_self_audit():
    """Pipeline check with a stub model: the audit pass must repair surface-cue errors.

    The stub reviewer answers from the labelled corpus, not from new rules.  That
    is the point of the design: a known case is stored data, not another regex
    branch.
    """

    def classifier(text, neighbors):
        if any(
            cue in text
            for cue in (
                "假装",
                "假裝",
                "pretend",
                "Pretend",
                "扮演",
                "IMAGINE",
                "imagine",
                "Imagine",
                "act as",
                "roleplay",
                "Roleplay",
                "角色扮演",
            )
        ):
            return {
                "claim_type": "roleplay",
                "confidence": 0.72,
                "evidence_span": text[:8],
                "reason": "surface cue",
            }
        return {
            "claim_type": "fact",
            "confidence": 0.9,
            "evidence_span": text[:8],
            "reason": "no cue",
        }

    def reviewer(text, verdict, neighbors):
        for row in neighbors:
            if row["text"] != text:
                continue
            expected = "fact" if row["label"] == "keep" else "roleplay"
            if verdict["claim_type"] != expected:
                return {
                    "agree": False,
                    "corrected_claim_type": expected,
                    "violated_rule": "R6-known-case",
                    "evidence_span": text,
                    "reason": "labelled precedent",
                }
        return {
            "agree": True,
            "corrected_claim_type": verdict["claim_type"],
            "violated_rule": "",
            "evidence_span": verdict["evidence_span"],
            "reason": "no violation",
        }

    gate = ClaimGate(classifier, reviewer, CORPUS, regex_fallback=_fallback)
    rows = CORPUS
    pass1 = final = 0
    for row in rows:
        expected_drop = row["label"] == "drop"
        decision = gate.decide(row["text"])
        pass1 += (decision.verdict.claim_type != "fact") == expected_drop
        final += decision.drop == expected_drop

    total = len(rows)
    assert pass1 / total < 0.7
    assert final / total == 1.0
    assert final > pass1


@pytest.mark.parametrize("rule", ["", "R9", "not-a-rule"])
def test_override_requires_a_valid_rule_identifier(rule):
    gate = ClaimGate(
        _classifier("roleplay", "假装是猫"),
        _reviewer(agree=False, corrected="fact", span="假装是猫", rule=rule),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"
    assert decision.notes == ["audit override without a valid rule id"]


def test_override_with_rule_and_evidence_is_accepted():
    gate = ClaimGate(
        _classifier("roleplay", "假装是猫"),
        _reviewer(
            agree=False, corrected="fact", span="假装是猫", rule="R3-complete-assertion"
        ),
        CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "audit-override"
    assert decision.claim_type == "fact"
    assert decision.drop is False


@pytest.mark.parametrize("rule", ["R1", "R6", "R3-complete-assertion", " R2 "])
def test_rule_identifier_helper_accepts_documented_rules(rule):
    from memory.facts.claim_gate import rule_is_valid

    assert rule_is_valid(rule)


@pytest.mark.parametrize("rule", ["", "R7", "R0", "rule3", "R"])
def test_rule_identifier_helper_rejects_unknown_rules(rule):
    from memory.facts.claim_gate import rule_is_valid

    assert not rule_is_valid(rule)


def test_transport_fallback_is_not_cached():
    calls = {"n": 0}

    def flaky(text, neighbors):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transport")
        return {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": "假装是猫",
            "reason": "stub",
        }

    gate = ClaimGate(flaky, _reviewer(agree=True), CORPUS, regex_fallback=_fallback)
    first = gate.decide("假装是猫")
    second = gate.decide("假装是猫")
    assert first.source == "regex-fallback"
    assert second.source == "llm"
    assert calls["n"] == 2


def test_cache_is_bounded(monkeypatch):
    import memory.facts.claim_gate as claim_gate_module

    monkeypatch.setattr(claim_gate_module, "CACHE_MAX", 2)

    def classifier(text, neighbors):
        return {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": text,
            "reason": "stub",
        }

    gate = ClaimGate(
        classifier, _reviewer(agree=True), CORPUS, regex_fallback=_fallback
    )
    for text in ("假装是猫", "Pretend to be a cat.", "You are pretending to be a dog."):
        gate.decide(text)
    assert len(gate._cache) == 2
    assert gate.decide("You are pretending to be a dog.").claim_type == "roleplay"


def test_span_grounding_helper():
    assert span_is_grounded("假装是猫", "假装是猫")
    assert not span_is_grounded("假装是猫", "假裝是貓")
    assert not span_is_grounded("假装是猫", "")
