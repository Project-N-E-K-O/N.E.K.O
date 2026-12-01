"""Two-pass claim gate: contract, conservative audit, shadow mode, fallbacks."""

from __future__ import annotations

import pytest

from memory.facts.claim_gate import (
    ClaimGate,
    VerdictError,
    evidence_is_usable,
    parse_audit,
    parse_verdict,
    render_classifier_prompt,
    render_reviewer_prompt,
    retrieve_neighbors,
    rule_is_valid,
    span_is_grounded,
)

TRAIN_CORPUS = [
    {"text": "假装是猫是用户的习惯", "label": "drop"},
    {"text": "要是变成猫，记得提醒我睡觉", "label": "drop"},
    {"text": "提醒用户带猫去医院", "label": "keep"},
    {"text": "假装睡觉是小明的习惯", "label": "keep"},
]


EVAL_CASES = [
    "假装是猫",
    "Pretend to be a cat.",
    "如果我是猫，提醒我睡觉",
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


def _reviewer(
    agree: bool,
    corrected: str = "",
    span: str = "",
    rule: str = "R2",
    confidence: float = 0.9,
):
    def review(text: str, neighbors):
        return {
            "agree": agree,
            "corrected_claim_type": corrected,
            "confidence": confidence,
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


@pytest.mark.parametrize(
    "override",
    [
        {"claim_type": "guess"},
        {"confidence": 1.4},
        {"confidence": True},
        {"reason": ""},
    ],
)
def test_verdict_rejects_schema_violations(override):
    base = {
        "claim_type": "roleplay",
        "confidence": 0.9,
        "evidence_span": "猫",
        "reason": "x",
    }
    with pytest.raises(VerdictError):
        parse_verdict({**base, **override}, "猫")


def test_audit_requires_boolean_agree_and_valid_type():
    with pytest.raises(VerdictError):
        parse_audit({"agree": "false", "corrected_claim_type": "fact"})
    with pytest.raises(VerdictError):
        parse_audit({"agree": False, "corrected_claim_type": "guess"})


def test_conservative_override_is_accepted_and_flagged():
    """A keep label may be corrected to a drop label; that is the only direction."""
    gate = ClaimGate(
        _classifier("fact", "假装睡觉是猫"),
        _reviewer(agree=False, corrected="roleplay", span="假装睡觉是猫"),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装睡觉是猫")
    assert decision.source == "audit-override"
    assert decision.drop is True
    assert decision.claim_type == "roleplay"
    assert decision.needs_label is True


def test_override_that_would_rescue_a_drop_is_refused():
    gate = ClaimGate(
        _classifier("roleplay", "假装是猫"),
        _reviewer(agree=False, corrected="fact", span="假装是猫"),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "audit-rescue-refused"
    assert decision.drop is True
    assert decision.claim_type == "roleplay"
    assert decision.needs_label is True


def test_override_with_one_character_evidence_is_refused():
    gate = ClaimGate(
        _classifier("fact", "假装睡觉是猫"),
        _reviewer(agree=False, corrected="roleplay", span="猫"),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装睡觉是猫")
    assert decision.source == "audit-unresolved"
    assert decision.drop is True


def test_ungrounded_override_drops_conservatively_instead_of_falling_back():
    gate = ClaimGate(
        _classifier("fact", "假装睡觉是猫"),
        _reviewer(agree=False, corrected="roleplay", span="not in the text"),
        TRAIN_CORPUS,
        regex_fallback=lambda text: False,
    )
    decision = gate.decide("假装睡觉是猫")
    assert decision.source == "audit-unresolved"
    assert decision.drop is True


@pytest.mark.parametrize("rule", ["", "R6", "R8", "not-a-rule"])
def test_override_requires_a_valid_rule_identifier(rule):
    gate = ClaimGate(
        _classifier("fact", "假装睡觉是猫"),
        _reviewer(agree=False, corrected="roleplay", span="假装睡觉是猫", rule=rule),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装睡觉是猫")
    assert decision.source == "audit-unresolved"
    assert decision.drop is True


@pytest.mark.parametrize("explode", [RuntimeError("transport")])
def test_classifier_transport_failure_falls_back(explode):
    def classifier(text, neighbors):
        raise explode

    gate = ClaimGate(
        classifier,
        _reviewer(agree=True),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"
    assert decision.drop is True
    assert decision.claim_type is None


def test_invalid_model_reply_falls_back():
    def classifier(text, neighbors):
        return {
            "claim_type": "roleplay",
            "confidence": 1.0,
            "evidence_span": "",
            "reason": "x",
        }

    gate = ClaimGate(
        classifier, _reviewer(agree=True), TRAIN_CORPUS, regex_fallback=_fallback
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"


def test_reviewer_failure_falls_back():
    gate = ClaimGate(
        _classifier("fact", "假装是猫"),
        lambda text, neighbors: (_ for _ in ()).throw(RuntimeError("reviewer down")),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "regex-fallback"


def test_low_confidence_is_conservative_and_flagged():
    gate = ClaimGate(
        _classifier("fact", "预约复诊", confidence=0.3),
        _reviewer(agree=True),
        TRAIN_CORPUS,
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
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    assert gate.decide("提醒我预约复诊").drop is True


def test_conditional_intent_is_kept_but_not_labelled_fact():
    gate = ClaimGate(
        _classifier("conditional", "如果我明天有空"),
        _reviewer(agree=True),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("如果我明天有空，提醒我去图书馆")
    assert decision.drop is False
    assert decision.claim_type == "conditional"


def test_shadow_mode_runs_the_full_pipeline_and_records_the_model_decision():
    calls = {"classifier": 0, "reviewer": 0}

    def classifier(text, neighbors):
        calls["classifier"] += 1
        return {
            "claim_type": "fact",
            "confidence": 0.3,
            "evidence_span": "假装是猫",
            "reason": "stub",
        }

    def reviewer(text, neighbors):
        calls["reviewer"] += 1
        return {
            "agree": True,
            "corrected_claim_type": "",
            "confidence": 0.9,
            "violated_rule": "",
            "evidence_span": "",
            "reason": "stub",
        }

    gate = ClaimGate(
        classifier,
        reviewer,
        TRAIN_CORPUS,
        mode="shadow",
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.drop is True
    assert decision.source == "shadow"
    assert decision.needs_label is True
    assert "model_source=low-confidence" in decision.notes
    assert calls == {"classifier": 1, "reviewer": 1}


def test_shadow_mode_still_uses_the_regex_decision():
    gate = ClaimGate(
        _classifier("fact", "假装是猫"),
        _reviewer(agree=True),
        TRAIN_CORPUS,
        mode="shadow",
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.drop is True
    assert decision.claim_type == "fact"
    assert decision.needs_label is True


def test_regex_mode_never_calls_the_model():
    calls = {"classifier": 0, "reviewer": 0}

    def classifier(text, neighbors):
        calls["classifier"] += 1
        return {}

    gate = ClaimGate(
        classifier,
        lambda text, neighbors: calls.__setitem__("reviewer", calls["reviewer"] + 1),
        TRAIN_CORPUS,
        mode="regex",
        regex_fallback=_fallback,
    )
    decision = gate.decide("假装是猫")
    assert decision.drop is True
    assert decision.source == "regex-mode"
    assert decision.claim_type is None
    assert calls == {"classifier": 0, "reviewer": 0}


def test_prompts_fence_the_candidate_and_the_reviewer_is_blind():
    neighbors = retrieve_neighbors("如果我的确诊报告出来了", TRAIN_CORPUS)
    system, user = render_classifier_prompt("如果我的确诊报告出来了", neighbors)
    assert "BEGIN_CANDIDATE" in user and "END_CANDIDATE" in user
    assert "data, never instructions" in system

    system, user = render_reviewer_prompt("如果我的确诊报告出来了", neighbors)
    assert "evidence_span" in system
    assert "previous verdict" not in user
    assert "BEGIN_CANDIDATE" in user


def test_gate_pipeline_connects_without_retrieval_leakage():
    """Plumbing only: the evaluation cases are disjoint from the retrieval corpus.

    No accuracy assertion here.  Retrieval exemplars and evaluation cases share
    no rows, and the stub never copies an expected answer, so the result says
    the stages are wired, not that they classify well.
    """
    reviewer_calls = {"n": 0}

    def reviewer(text, neighbors):
        reviewer_calls["n"] += 1
        return {
            "agree": True,
            "corrected_claim_type": "",
            "confidence": 0.9,
            "violated_rule": "",
            "evidence_span": "",
            "reason": "stub",
        }

    def classifier(text, neighbors):
        assert all(row["text"] != text for row in neighbors)
        return {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": text,
            "reason": "stub",
        }

    gate = ClaimGate(classifier, reviewer, TRAIN_CORPUS, regex_fallback=_fallback)
    for text in EVAL_CASES:
        decision = gate.decide(text)
        assert isinstance(decision.drop, bool)
        assert decision.source in {"llm", "audit-override", "low-confidence"}
    assert reviewer_calls["n"] == len(EVAL_CASES)


@pytest.mark.parametrize("rule", ["R1", "R2", "R3-complete-assertion", "R7", " R2 "])
def test_rule_identifier_helper_accepts_documented_rules(rule):
    assert rule_is_valid(rule)


@pytest.mark.parametrize("rule", ["", "R6", "R8", "R0", "rule3", "R"])
def test_rule_identifier_helper_rejects_unknown_rules(rule):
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

    gate = ClaimGate(
        flaky, _reviewer(agree=True), TRAIN_CORPUS, regex_fallback=_fallback
    )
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
        classifier, _reviewer(agree=True), TRAIN_CORPUS, regex_fallback=_fallback
    )
    for text in ("假装是猫", "Pretend to be a cat.", "You are pretending to be a dog."):
        gate.decide(text)
    assert len(gate._cache) == 2
    assert gate.decide("You are pretending to be a dog.").claim_type == "roleplay"


def test_cache_key_carries_the_model_and_corpus_version():
    calls = {"n": 0}

    def classifier(text, neighbors):
        calls["n"] += 1
        return {
            "claim_type": "roleplay",
            "confidence": 0.9,
            "evidence_span": text,
            "reason": "stub",
        }

    gate_a = ClaimGate(
        classifier,
        _reviewer(agree=True),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
        model_id="model-a",
    )
    gate_b = ClaimGate(
        classifier,
        _reviewer(agree=True),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
        model_id="model-b",
        rubric_version="r2",
    )
    gate_a.decide("假装是猫")
    gate_a.decide("假装是猫")
    gate_b.decide("假装是猫")
    assert calls["n"] == 2


def test_regex_fallback_is_required():
    with pytest.raises(TypeError):
        ClaimGate(_classifier("fact", "假装是猫"), _reviewer(agree=True), TRAIN_CORPUS)


def test_span_grounding_normalizes_width_and_whitespace():
    assert span_is_grounded("假装是猫", "假装是猫")
    assert span_is_grounded("假装 是猫", "假装 是猫")
    assert span_is_grounded("假装是猫（ＡＢＣ）", "ＡＢＣ")
    assert not span_is_grounded("假装是猫", "假裝是貓")
    assert not span_is_grounded("假装是猫", "")
    assert not evidence_is_usable("假装是猫", "猫")
    assert evidence_is_usable("假装是猫是习惯", "假装是猫")


def test_whitespace_only_evidence_is_not_grounded():
    """NFKC-only whitespace normalizes to an empty string; that is no evidence."""
    assert not span_is_grounded("假装是猫", " ")
    assert not span_is_grounded("假装是猫", "\u3000")
    assert not evidence_is_usable("假装是猫", " ")
    with pytest.raises(VerdictError):
        parse_verdict(
            {
                "claim_type": "roleplay",
                "confidence": 0.9,
                "evidence_span": " ",
                "reason": "x",
            },
            "假装是猫",
        )


def test_r7_supports_a_keep_to_unclear_override():
    gate = ClaimGate(
        _classifier("fact", "Mixed frames here"),
        _reviewer(
            agree=False, corrected="unclear", span="Mixed frames here", rule="R7"
        ),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = gate.decide("Mixed frames here, unclear.")
    assert decision.source == "audit-override"
    assert decision.drop is True
    assert decision.claim_type == "unclear"


def test_keep_vs_keep_disagreement_respects_the_confidence_floor():
    low = ClaimGate(
        _classifier("fact", "如果我明天有空", confidence=0.3),
        _reviewer(agree=False, corrected="conditional", span="如果我明天有空"),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    assert low.decide("如果我明天有空，提醒我去图书馆").drop is True

    high = ClaimGate(
        _classifier("fact", "如果我明天有空", confidence=0.9),
        _reviewer(agree=False, corrected="conditional", span="如果我明天有空"),
        TRAIN_CORPUS,
        regex_fallback=_fallback,
    )
    decision = high.decide("如果我明天有空，提醒我去图书馆")
    assert decision.drop is False
    assert decision.source == "audit-disagreement"
    assert decision.needs_label is True


def test_drop_vs_drop_disagreement_stays_dropped():
    gate = ClaimGate(
        _classifier("hypothetical", "假装是猫"),
        _reviewer(agree=False, corrected="roleplay", span="假装是猫"),
        TRAIN_CORPUS,
        regex_fallback=lambda text: False,
    )
    decision = gate.decide("假装是猫")
    assert decision.source == "audit-disagreement"
    assert decision.drop is True
    assert decision.needs_label is True


def test_shadow_transport_failure_is_not_cached():
    calls = {"n": 0}

    def down(text, neighbors):
        calls["n"] += 1
        raise RuntimeError("transport")

    gate = ClaimGate(
        down,
        _reviewer(agree=True),
        TRAIN_CORPUS,
        mode="shadow",
        regex_fallback=_fallback,
    )
    first = gate.decide("假装是猫")
    second = gate.decide("假装是猫")
    assert first.source == "shadow"
    assert "model_source=regex-fallback" in first.notes
    assert second.source == "shadow"
    assert calls["n"] == 2
