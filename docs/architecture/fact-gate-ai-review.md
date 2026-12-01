# Fact gate: model classification with self-audit

Status: prototype, not wired into the write path. Follow-up tracked by issue #4282. The runtime decision remains `memory/fact_guard.py` until shadow mode shows agreement.

## Why the regex guard stopped growing

`memory/fact_guard.py` decides a semantic question — is this candidate text an asserted fact, an explicit hypothesis, a role-play frame, or a role-play request — with deterministic patterns. Its counterexample space is open, its branches interact, and no spec closes it. Each reported edge case costs code and makes the next edge case more likely: `的确` / `确诊` / `的确诊断`, `我们的猫` / `我们明天`, `In character` / `In character creation` are three examples of the same shape from one review thread.

The guard is still correct for the cases it covers, so it stays as the offline fallback. What changes is where new knowledge lands: in a labelled dataset, not in a pattern.

## Structure

```
candidate fact text
   |
   +- L0 deterministic prefilter  [follow-up design, not implemented here]
   |     <= 5 unambiguous shapes: imperative role-play frame / hypothesis inside quotes /
   |     first-person hypothesis + request tail
   |     planned: hit -> drop before any model call
   |
   +- L1 model classification (temperature 0, JSON only)
   |     { claim_type, confidence, evidence_span, reason }
   |
   +- L2 self-audit (same model, reviewer role)
   |     rubric + nearest labelled cases + L1 output
   |     { agree, corrected_claim_type, violated_rule, evidence_span }
   |
   +- decision (current prototype)
         agree, confidence >= floor               -> adopt the classification
         disagreement with a valid rule id and
           a grounded evidence span              -> adopt corrected_claim_type (may keep or drop)
         disagreement without grounded evidence  -> deterministic fallback
         confidence < floor or claim_type unclear -> conservative drop, flagged for labelling
         model unavailable or reply invalid       -> deterministic fallback
```

The prototype starts at L1: `ClaimGate._decide()` calls the classifier directly in `llm` and `shadow` mode, so a candidate such as `Pretend you are a cat.` still reaches the model today. L0 is the intended short-circuit once the gate becomes primary; wiring it is part of the follow-up, not of this module.

The audit pass is not a second rule engine. It receives the same candidate, a six-line rubric, and the nearest labelled cases, and it may override only when it names a violated rule (`R1`..`R6`) and points at a verbatim slice of the candidate. An override is recorded as `audit-override` with `needs_label=True`, so a disagreement becomes a labelling candidate rather than a silent flip.

## Contract

`memory/facts/claim_gate.py`:

- `parse_verdict()` rejects an unknown `claim_type`, a confidence outside `[0, 1]`, an empty reason, and any `evidence_span` that is not a verbatim slice of the candidate.
- `parse_audit()` rejects a non-boolean `agree` and an unknown `corrected_claim_type`; an override is additionally refused unless it cites a valid rubric rule id (`R1`..`R6`) and grounds its evidence in the candidate. A missing or invalid rule id is treated as an invalid reply and falls back.
- `ClaimGate` runs in `regex`, `shadow` or `llm` mode, caches successfully classified results by SHA-256 of the text up to a fixed bound, and falls back on any exception. A fallback decision caused by a transport or schema failure is deliberately **not** cached: it reflects the environment, not the text, and caching it would pin a candidate to the fallback for the process lifetime and skew shadow agreement. In `shadow` mode the deterministic answer is still the decision; the model verdict is recorded next to it, and `needs_label` marks a disagreement.
- `retrieve_neighbors()` uses character n-gram Jaccard, so the gate needs no vector store and no new dependency.
- Prompts are produced by `render_classifier_prompt()` / `render_reviewer_prompt()`; the model client is injected, so the module performs no network I/O and tests run offline.

## Learning loop

The labelled set is the memory. A new counterexample appends one row:

```json
{"text": "如果我的确诊报告出来了，提醒我预约复诊。", "label": "keep", "source": "review:4748890348"}
```

That row is simultaneously a retrieval exemplar for the audit pass and an evaluation case for the next prompt version. Prompt changes are gated on the set: accuracy and per-class recall are reported, and a version that drops below the baseline does not ship. A known case is therefore stored data, not another branch — which is what makes the failure mode bounded.

The frozen accept/reject lists in `tests/unit/test_fact_guard_golden_set.py` are the seed of that set; the gate test reuses them directly instead of duplicating a second source of truth.

## Rollout

1. This change: no runtime wiring. The regex guard remains the only decision; the gate module and its contract tests exist to make the next step reviewable.
2. `shadow` mode: compute both, log disagreement, keep writing behaviour unchanged. Collect one to two weeks of real distribution.
3. Model as primary only for candidates the regex would keep, falling back per candidate on any failure.
4. Once shadow agreement is stable, delete the long-tail branches and keep the handful of hard rules.

## Acceptance criteria

- 100% on the seed set before the model becomes primary, with per-class recall reported separately (fact / hypothetical / roleplay / instruction).
- Grounded-evidence rate >= 99%; an ungrounded verdict is discarded, never used.
- Two-pass agreement >= 95%; disagreements enter the labelled set instead of changing code.
- Fixing a new counterexample costs one dataset row and zero pattern lines.

## Pipeline check in tests

`tests/unit/test_claim_gate_self_audit.py` drives the gate with a deliberately shallow stub classifier (surface cues only) and a stub reviewer that answers from the labelled corpus. On the 87 frozen cases the single pass scores below 70% and the audited pass reaches 100%, with every override grounded. The numbers measure the plumbing, not a model's accuracy; a real model is plugged in by passing its client to the injected callables.
