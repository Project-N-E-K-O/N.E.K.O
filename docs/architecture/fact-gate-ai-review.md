# Fact gate: model classification with a blind audit (prototype)

Status: **proposal, not wired into the write path, direction not settled**. Follow-up tracked by issue #4282. The runtime decision remains `memory/fact_guard.py`; nothing here changes behaviour, and the maintainer's position is "not urgent". Treat this document as a design sketch, not an architecture decision.

## Why the regex guard stopped growing

`memory/fact_guard.py` decides a semantic question — is this candidate text an asserted fact, an explicit hypothesis, a role-play frame, or a role-play request — with deterministic patterns. Its counterexample space is open, its branches interact, and no spec closes it. Each reported edge case costs code and makes the next edge case more likely: `的确` / `确诊` / `的确诊断`, `我们的猫` / `我们明天`, `In character` / `In character creation` are three examples of the same shape from one review thread.

The guard is still correct for the cases it covers, so it stays. What changes is where new knowledge lands: in a labelled dataset, not in a pattern — and the semantic judgement belongs at extraction time, where the conversation is still visible.

## Structure

```
candidate fact text
   |
   +- L0 deterministic prefilter  [follow-up design, not implemented here]
   |     <= 5 unambiguous shapes: imperative role-play frame / hypothesis inside quotes /
   |     first-person hypothesis + request tail
   |     planned: hit -> drop before any model call
   |
   +- L1 model classification
   |     { claim_type, confidence, evidence_span, reason }
   |     model contract (tier, output cap, timeout, truncation) owned by the injected client
   |
   +- L2 blind audit (same model, reviewer role)
   |     rubric + nearest labelled cases; the reviewer does NOT see the L1 label
   |     { agree, corrected_claim_type, confidence, violated_rule, evidence_span }
   |
   +- decision (current prototype)
         agree, confidence >= floor                 -> adopt the classification
         keep -> drop, valid rule R1..R5 or R7,
           usable grounded evidence,
           audit confidence >= floor               -> audit-override (flagged)
         disagreement that would rescue a drop    -> refused, candidate dropped
         disagreement not applicable              -> dropped, flagged (no silent flip)
         confidence < floor or claim_type unclear -> dropped, flagged
         model unavailable or reply invalid       -> deterministic fallback (required)
```

The prototype starts at L1: `ClaimGate._decide()` calls the classifier directly in `llm` and `shadow` mode, so a candidate such as `Pretend you are a cat.` still reaches the model today. L0 is the intended short-circuit once the gate becomes primary; wiring it is part of the follow-up, not of this module.

The audit pass is not a second rule engine. It receives the candidate, the rubric, and the nearest labelled cases, and it may only make the decision **more conservative**: replacing a keep label with a drop label. It has to name a violated rule (`R1`..`R5`, or `R7` for uncertainty), point at a usable verbatim slice of the candidate (at least `MIN_EVIDENCE_CHARS = 4` normalized characters), and report its own confidence above the floor. Anything else drops the candidate and sets `needs_label=True`, so a disagreement becomes a labelling candidate rather than a silent flip or a rescue.

The reviewer is blind by design: it never sees the L1 label. An auditor that reads the verdict it audits tends to agree with it, and "two-pass agreement >= 95%" then measures self-consistency instead of correctness.

## Contract

`memory/facts/claim_gate.py`:

- `parse_verdict()` rejects an unknown `claim_type`, a confidence outside `[0, 1]`, a boolean confidence (`true` must not coerce to 1.0), an empty reason, and any `evidence_span` that is not a verbatim slice of the candidate.
- `parse_audit()` rejects a non-boolean `agree`, an unknown `corrected_claim_type`, and a non-numeric confidence. An override additionally requires a valid rule id (`R1`..`R5` or `R7`; `R6` is the keep-side `conditional` rule and cannot rescue a candidate), usable evidence (`evidence_is_usable`), and confidence at or above the floor. Evidence is normalized first, so a whitespace-only span is empty, not grounded.
- `ClaimGate` runs in `regex`, `shadow` or `llm` mode. `regex_fallback` is a **required** keyword argument: there is no "drop everything" default when the model is unavailable.
  - `shadow` runs the full pipeline (L1, blind audit, confidence floor) and records the model's own decision next to the regex answer; the regex answer is still what happens. `needs_label` marks any disagreement. A shadow record therefore represents what `llm` mode would have decided.
  - In `llm` mode a transport or schema failure falls back to the regex answer, and `claim_type` is `None` because no semantic label exists on that path. The regex result decides admission; the decision is not cached, because it reflects the environment rather than the text.
  - Cached decisions are keyed by `(model_id, rubric_version, corpus_version, mode, text)`, bounded by `CACHE_MAX`. Fallback decisions carry `cacheable=False`, so a shadow record built on a failed model call is not cached either; only a completed model evaluation is.
  - Two keep labels that disagree (`fact` vs `conditional`) stay on the first pass only above the confidence floor; two drop labels that disagree stay dropped. Both are flagged for labelling.
- `retrieve_neighbors()` uses character n-gram Jaccard, so the gate needs no vector store and no new dependency. Retrieval exemplars must come from a training pool disjoint from any evaluation set.
- `render_classifier_prompt()` / `render_reviewer_prompt()` fence the candidate and neighbours with `BEGIN_CANDIDATE` / `END_CANDIDATE` markers and state that the fenced text is data, never instructions. The model client is injected, so the module performs no network I/O and tests run offline. The client is responsible for the configured model tier, output cap, timeout and token-budget truncation; this module does not set a temperature.

## What the prototype does not solve

- **Scene provenance.** A game or role-play session reaches memory through `/cache` as ordinary user/assistant messages; the periodic extractor only filters theatre rows and keyed diary visits, so the "this is a game archive" system message is dropped before extraction. The gate sees one extracted sentence and cannot tell it came from a game. Game and companion-play content therefore needs its own source-marked channel (aligned with the theatre `metadata.source` precedent), separate from `claim_type`. That is a new requirement, not part of this prototype.
- **Frames removed by extraction.** If the extractor rewrites "我是守门员" into "主人是守门员", neither the regex nor the gate can see the frame. This is why the semantic judgement belongs at extraction time (#4282).
- **Old data and imports.** The gate only looks at new writes. Backfill is not planned here, and external diary import deduplicates per day, so a model decision there would be permanent; exemption or a quarantine area has to be decided before wiring.
- **Cost.** Two calls per candidate (one in shadow) versus zero if the extractor emits `claim_type`. Batching per extraction window is required if this ever becomes primary.

## Learning loop

The labelled set is the memory. A new counterexample appends one row:

```json
{"text": "如果我的确诊报告出来了，提醒我预约复诊。", "label": "keep", "source": "review:4748890348"}
```

That row is a retrieval exemplar for a training pool and an evaluation case for the next prompt version — never both at once. Evaluation uses leave-one-out retrieval with near-duplicates (n-gram similarity above 0.8) removed, otherwise the reviewer can copy the answer and the score measures retrieval leakage instead of classification.

The frozen accept/reject lists in `tests/unit/test_fact_guard_golden_set.py` are the seed of that set. The gate test uses them only as a plumbing check: evaluation cases are disjoint from the retrieval corpus and the stub never looks up an expected label.

## Rollout (blocked on open decisions)

1. This change: no runtime wiring; the regex guard remains the only decision.
2. `shadow` mode: compute the full model pipeline, keep writing behaviour unchanged, and record disagreements. **No data channel exists yet**: shadow runs on the user's machine, disagreement samples are the user's real memories, and who may inspect or label them, where, and with whose consent is undecided. Until that is settled this step collects nothing usable.
3. Model as primary only if the evaluation in #4282 is complete. Restricting it to candidates the regex would keep makes the model able to drop more but never to rescue a regex false positive; the accepted missed-fact budget has to be stated first.
4. Deleting long-tail regex branches is irreversible in one respect: the fallback degrades at the same time. Decide which hard rules must survive a model outage, and evaluate that set separately.

## Acceptance criteria (for a future, leakage-free evaluation)

- Evaluation set and retrieval pool are disjoint; near-duplicates are removed; the stub or model cannot see a matching labelled row.
- At least 8 locales × 6 classes (fact / hypothetical / roleplay / instruction / conditional / game-scene), each with a target sample size, in both raw-dialogue and post-extraction shapes. The current 87-case set is far below that and contains no game, conditional, or instruction rows.
- Primary metric: missed-fact rate on keep cases with a 95% confidence interval, reported per locale and per class. For a ±2% interval around 5% that needs roughly 460 keep cases.
- Secondary: drop recall, override correctness (not override count), confidence calibration (ECE), evidence ground rate, fallback rate, calls / tokens / p50-p95 latency per candidate.
- Human spot checks: 200 rows per prompt version, two blind annotators, Cohen's kappa reported; kappa below 0.7 means the annotation guide, not the model, has to change.

## Open decisions (maintainers / product)

1. Game and companion-play content: add a source marker and exclude or route it through a game-specific extraction prompt, instead of a `game` claim type.
2. Conservative direction: uncertain candidates should be dropped into a local, expiring quarantine area instead of being lost silently; conditional intents need a separate label and a persistence policy.
3. Whether this prototype stays in #4276. The regex guard has a stop line and is ready; the prototype's direction is not settled, so moving it to its own draft keeps the guard unblocked.
4. External import: exempt it, or quarantine its dropped candidates, so a per-day import fingerprint cannot make a model decision permanent.

## Pipeline check in tests

`tests/unit/test_claim_gate_self_audit.py` drives the gate with a shallow stub classifier and a blind stub reviewer over evaluation cases that do not appear in the retrieval corpus. It asserts that the stages are connected, that overrides only move keep -> drop, that shadow runs the full pipeline, and that failures fall back to the regex. It does **not** assert an accuracy number: a stub cannot measure model quality, and an earlier version of this test reported 100% only because the retrieval corpus contained the evaluation rows.
