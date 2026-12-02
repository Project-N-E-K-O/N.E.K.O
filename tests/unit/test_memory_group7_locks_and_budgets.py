# -*- coding: utf-8 -*-
"""Focused unit tests for Group 7 memory hardening (R-14, R-15, R-16, R-17).

Covers:
- R-14: Lock-free LLM execution in ``ReflectionEngine.check_feedback`` with
  Phase-3 CAS against concurrent ``arecord_surfaced`` / ``aconfirm_promotion``,
  plus lock-protected ``_abatch_mark_surfaced_handled`` in ``_apromote_with_merge``.
- R-15: Rebuttal whitelist & feedback-kind filtering in
  ``check_feedback_for_confirmed``, plus whitelist + protected/suppressed guards
  in ``_periodic_rebuttal_loop`` and ``areject_promotion``.
- R-16: Real token-budget enforcement on inputs to ``check_feedback``,
  ``check_feedback_for_confirmed``, and ``PersonaManager.resolve_corrections``.
- R-17: ``aauto_promote_time_driven`` marks card-rejected reflections in
  ``surfaced.json`` as ``'denied'`` rather than ``'confirmed'``.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import (
    EVIDENCE_PROMOTED_THRESHOLD,
    WEAK_MEMORY_AUTO_CONFIRM_DAYS,
    WEAK_MEMORY_AUTO_PROMOTE_DAYS,
)
from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression
from memory.persona import PersonaManager
from utils.tokenize import count_tokens

NAME = "Group7Neko"


def _character_data(card: dict | None = None):
    return (
        "User", NAME, {}, {NAME: card or {}},
        {"human": "User", "system": "SYS"}, {}, {}, {}, {},
    )


def _mock_cm(tmpdir: str, card: dict | None = None):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    data = _character_data(card)
    cm.aget_character_data = AsyncMock(return_value=data)
    cm.get_character_data = MagicMock(return_value=data)
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    return cm


def _install(tmpdir: str, card: dict | None = None):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir, card)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        event_log._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        pm = PersonaManager(event_log=event_log)
        pm._config_manager = cm
        engine = ReflectionEngine(fs, pm, event_log=event_log)
        engine._config_manager = cm
    return SimpleNamespace(event_log=event_log, fs=fs, pm=pm, engine=engine, cm=cm)


def _retired(issue: str = "hollow") -> dict:
    return {
        PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
            "retired by introspection",
            datetime.now().isoformat(timespec="seconds"),
            issue=issue,
        ),
    }


# ── R-14: Lock-free check_feedback + locked promotion_merge surfaced write ──


@pytest.mark.asyncio
async def test_check_feedback_releases_lock_during_llm_and_preserves_concurrent_updates(tmp_path):
    """check_feedback must NOT hold _get_alock while awaiting llm.ainvoke, and
    Phase-3 CAS must preserve concurrent arecord_surfaced / aconfirm_promotion
    changes instead of clobbering them or returning stale verdicts."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")
    old_surfaced_at = "2026-01-01T10:00:00"

    await env.engine.asave_reflections(NAME, [
        {"id": "r_keep", "text": "Likes green tea", "status": "pending", "created_at": now_iso},
        {"id": "r_resurfaced", "text": "Likes jogging", "status": "pending", "created_at": now_iso},
        {"id": "r_handled", "text": "Likes jazz", "status": "pending", "created_at": now_iso},
        {"id": "r_new", "text": "Likes rain", "status": "pending", "created_at": now_iso},
    ])
    await env.engine.asave_surfaced(NAME, [
        {"reflection_id": "r_keep", "text": "Likes green tea", "surfaced_at": old_surfaced_at, "feedback": None},
        {"reflection_id": "r_resurfaced", "text": "Likes jogging", "surfaced_at": old_surfaced_at, "feedback": None},
        {"reflection_id": "r_handled", "text": "Likes jazz", "surfaced_at": old_surfaced_at, "feedback": None},
    ])

    lock_was_free_during_llm = False

    class _ConcurrentLLM:
        async def ainvoke(self, _prompt):
            nonlocal lock_was_free_during_llm
            lock_was_free_during_llm = not env.engine._get_alock(NAME).locked()
            # Concurrent writes acquiring the character lock MUST succeed without deadlock.
            await asyncio.wait_for(
                env.engine.arecord_surfaced(NAME, ["r_resurfaced", "r_new"]),
                timeout=2.0,
            )
            await asyncio.wait_for(
                env.engine.aconfirm_promotion(NAME, "r_handled"),
                timeout=2.0,
            )
            resp = MagicMock()
            resp.content = json.dumps([
                {"reflection_id": "r_keep", "feedback": "confirmed"},
                {"reflection_id": "r_resurfaced", "feedback": "denied"},
                {"reflection_id": "r_handled", "feedback": "denied"},
                {"reflection_id": "r_unknown", "feedback": "denied"},
            ])
            return resp

        async def aclose(self):
            return None

    async def _create_llm(*_a, **_kw):
        return _ConcurrentLLM()

    with patch("utils.llm_client.create_chat_llm_async", _create_llm):
        applied = await env.engine.check_feedback(NAME, ["Yes, I really enjoy green tea."])

    assert lock_was_free_during_llm is True
    # Only r_keep stayed pending with its snapshotted surfaced_at; stale/unknown verdicts dropped.
    assert applied == [{"reflection_id": "r_keep", "feedback": "confirmed"}]

    surfaced = {s["reflection_id"]: s for s in await env.engine.aload_surfaced(NAME)}
    assert surfaced["r_keep"]["feedback"] == "confirmed"
    # Concurrent arecord_surfaced refreshed surfaced_at -> CAS did not clobber with stale 'denied'.
    assert surfaced["r_resurfaced"]["feedback"] is None
    assert surfaced["r_resurfaced"]["surfaced_at"] != old_surfaced_at
    # Concurrent aconfirm_promotion set 'confirmed' -> CAS did not overwrite with stale 'denied'.
    assert surfaced["r_handled"]["feedback"] == "confirmed"
    # Brand-new entry added during the LLM window survived the reload+save.
    assert "r_new" in surfaced
    assert surfaced["r_new"]["feedback"] is None


@pytest.mark.asyncio
async def test_promotion_merge_holds_character_lock_for_abatch_mark_surfaced_handled(tmp_path):
    """_apromote_with_merge must hold _get_alock(lanlan_name) while calling
    _abatch_mark_surfaced_handled on the merge_into branch."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")

    target_entry = {
        **env.pm._normalize_entry("User enjoys warm drinks"),
        "id": "p_target",
    }
    await env.pm.asave_persona(NAME, {"master": {"facts": [target_entry]}})

    refl = {
        "id": "r_merge_lock",
        "text": "User loves oolong tea in the afternoon",
        "entity": "master",
        "status": "confirmed",
        "source_fact_ids": [],
        "created_at": now_iso,
        "reinforcement": float(EVIDENCE_PROMOTED_THRESHOLD) + 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": now_iso,
        "disp_last_signal_at": None,
    }
    await env.engine.asave_reflections(NAME, [refl])
    await env.engine.asave_surfaced(NAME, [
        {"reflection_id": "r_merge_lock", "text": refl["text"], "surfaced_at": now_iso, "feedback": None},
    ])

    lock_states: list[bool] = []
    real_batch_mark = env.engine._abatch_mark_surfaced_handled

    async def _spied_batch_mark(name, ids, feedback):
        lock_states.append(env.engine._get_alock(name).locked())
        return await real_batch_mark(name, ids, feedback)

    llm_decision = {
        "action": "merge_into",
        "target_id": "persona.master.p_target",
        "merged_text": "User enjoys warm drinks, especially oolong tea in the afternoon",
    }
    with patch.object(env.engine, "_allm_call_promotion_merge", AsyncMock(return_value=llm_decision)), \
         patch.object(env.engine, "_abatch_mark_surfaced_handled", side_effect=_spied_batch_mark):
        outcome = await env.engine._apromote_with_merge(NAME, refl)

    assert outcome == "merge_into"
    assert lock_states == [True]
    surfaced = await env.engine.aload_surfaced(NAME)
    assert surfaced[0]["feedback"] == "confirmed"


# ── R-15: Rebuttal whitelist & protection guards ──────────────────────────


@pytest.mark.asyncio
async def test_check_feedback_for_confirmed_filters_to_whitelist_and_rebuttal_kinds(tmp_path):
    """check_feedback_for_confirmed must keep only dicts whose reflection_id is
    in confirmed and whose feedback is 'denied' or 'ignored', while preserving
    None on LLM error and [] on empty inputs."""
    env = _install(str(tmp_path))
    confirmed = [
        {"id": "r1", "text": "User likes coffee"},
        {"id": "r2", "text": "User wakes up early"},
    ]

    # Empty inputs short-circuit cleanly without calling LLM.
    assert await env.engine.check_feedback_for_confirmed(NAME, [], ["no"]) == []
    assert await env.engine.check_feedback_for_confirmed(NAME, confirmed, []) == []

    fake_resp = MagicMock()
    fake_resp.content = json.dumps([
        {"reflection_id": "r1", "feedback": "denied"},
        {"reflection_id": "r2", "feedback": "ignored"},
        {"reflection_id": "r1", "feedback": "confirmed"},
        {"reflection_id": "r2", "feedback": "engaged"},
        {"reflection_id": "r_hallucinated", "feedback": "denied"},
        "not-a-dict",
    ])
    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(return_value=(fake_resp, None))):
        result = await env.engine.check_feedback_for_confirmed(NAME, confirmed, ["I stopped drinking coffee"])

    assert result == [
        {"reflection_id": "r1", "feedback": "denied"},
        {"reflection_id": "r2", "feedback": "ignored"},
    ]

    # LLM failure still returns None.
    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=RuntimeError("boom"))):
        err_result = await env.engine.check_feedback_for_confirmed(NAME, confirmed, ["I stopped drinking coffee"])
    assert err_result is None


@pytest.mark.asyncio
async def test_rebuttal_loop_enforces_whitelist_and_skips_protected_or_suppressed(tmp_path):
    """_periodic_rebuttal_loop must exclude protected/suppressed rows, enforce
    the confirmed whitelist before calling areject_promotion, and
    areject_promotion itself must refuse protected/suppressed entries under lock."""
    from app.memory_server import evidence_loops

    now = datetime.now()
    r_normal = {"id": "r_normal", "text": "Normal confirmed", "status": "confirmed"}
    r_protected = {"id": "r_prot", "text": "Protected confirmed", "status": "confirmed", "protected": True}
    r_suppressed = {"id": "r_sup", "text": "Suppressed confirmed", "status": "confirmed", **_retired()}

    fake_cm = SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {NAME: {}}}))
    fake_refl = SimpleNamespace(
        aget_confirmed_reflections=AsyncMock(return_value=[r_normal, r_protected, r_suppressed]),
        areject_promotion=AsyncMock(),
    )
    fake_cursor = SimpleNamespace(
        aget_cursor=AsyncMock(return_value=now - timedelta(minutes=5)),
        aset_cursor=AsyncMock(),
    )
    fake_time = SimpleNamespace(
        aretrieve_original_by_timeframe=AsyncMock(return_value=[
            (
                now.isoformat(),
                "sess_1",
                json.dumps({"type": "human", "data": {"content": "Actually I hate that"}}),
            ),
        ]),
    )

    seen_confirmed_ids: list[list[str]] = []

    async def _fake_rebuttal_check(_name, confirmed_arg, _msgs):
        seen_confirmed_ids.append([r["id"] for r in confirmed_arg])
        # Simulate LLM returning denied for protected, suppressed, hallucinated, and normal IDs.
        return [
            {"reflection_id": "r_prot", "feedback": "denied"},
            {"reflection_id": "r_sup", "feedback": "denied"},
            {"reflection_id": "r_hallucinated", "feedback": "denied"},
            {"reflection_id": "r_normal", "feedback": "denied"},
        ]

    class _StopLoop(BaseException):
        pass

    sleep_calls = 0

    async def _fake_sleep(_seconds):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls >= 2:
            raise _StopLoop()

    with patch.object(evidence_loops.runtime, "_config_manager", fake_cm), \
         patch.object(evidence_loops.runtime, "reflection_engine", fake_refl), \
         patch.object(evidence_loops.runtime, "cursor_store", fake_cursor), \
         patch.object(evidence_loops.runtime, "time_manager", fake_time), \
         patch.object(evidence_loops.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True)), \
         patch.object(evidence_loops.review, "is_character_periodic_write_admitted", return_value=True), \
         patch.object(evidence_loops, "_check_feedback_for_confirmed", side_effect=_fake_rebuttal_check), \
         patch.object(evidence_loops.asyncio, "sleep", side_effect=_fake_sleep):
        with pytest.raises(_StopLoop):
            await evidence_loops._periodic_rebuttal_loop()

    # Protected & suppressed entries were never even sent to the rebuttal LLM.
    assert seen_confirmed_ids == [["r_normal"]]
    # Only the whitelisted normal ID reached areject_promotion.
    assert [call.args for call in fake_refl.areject_promotion.await_args_list] == [(NAME, "r_normal")]

    # Direct under-lock check on ReflectionEngine.areject_promotion (TOCTOU defense).
    env = _install(str(tmp_path))
    now_iso = now.isoformat(timespec="seconds")
    await env.engine.asave_reflections(NAME, [
        {"id": "r_ok", "text": "Normal", "status": "confirmed", "created_at": now_iso},
        {"id": "r_prot", "text": "Protected", "status": "confirmed", "created_at": now_iso, "protected": True},
        {"id": "r_sup", "text": "Suppressed", "status": "confirmed", "created_at": now_iso, **_retired()},
    ])
    await env.engine.areject_promotion(NAME, "r_prot")
    await env.engine.areject_promotion(NAME, "r_sup")
    await env.engine.areject_promotion(NAME, "r_ok")
    by_id = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert by_id["r_prot"]["status"] == "confirmed"
    assert by_id["r_sup"]["status"] == "confirmed"
    assert by_id["r_ok"]["status"] == "denied"


# ── R-16: Real input token budgets in surfacing and corrections ───────────


@pytest.mark.asyncio
async def test_surfacing_feedback_and_rebuttal_enforce_real_token_budgets(tmp_path, monkeypatch):
    """Both check_feedback and check_feedback_for_confirmed must truncate
    oversized reflection texts and user messages and cap total section tokens."""
    import config
    from memory.reflection import surfacing as surfacing_mod

    env = _install(str(tmp_path))
    monkeypatch.setattr(config, "REFLECTION_TEXT_MAX_TOKENS", 12)
    monkeypatch.setattr(config, "REFLECTION_RENDER_MAX_TOKENS", 45)
    monkeypatch.setattr(config, "RECENT_PER_MESSAGE_MAX_TOKENS", 15)
    monkeypatch.setattr(surfacing_mod, "_FEEDBACK_MESSAGES_MAX_TOKENS", 40)

    long_tail = " ".join(f"word{i}" for i in range(60))
    surfaced_rows = [
        {"reflection_id": f"r{i}", "text": f"Refl{i} {long_tail}", "surfaced_at": "2026-01-01T00:00:00", "feedback": None}
        for i in range(6)
    ]
    confirmed_rows = [
        {"id": f"c{i}", "text": f"Conf{i} {long_tail}"}
        for i in range(6)
    ]
    messages = [f"Msg{i} {long_tail}" for i in range(6)]
    await env.engine.asave_surfaced(NAME, surfaced_rows)

    captured_fb_prompts: list[str] = []

    class _CaptureLLM:
        async def ainvoke(self, prompt):
            captured_fb_prompts.append(prompt)
            resp = MagicMock()
            # Include both an in-budget ID (r0) and an out-of-budget dropped ID (r5).
            resp.content = json.dumps([
                {"reflection_id": "r0", "feedback": "confirmed"},
                {"reflection_id": "r5", "feedback": "denied"},
            ])
            return resp

        async def aclose(self):
            return None

    async def _create_llm(*_a, **_kw):
        return _CaptureLLM()

    with patch("utils.llm_client.create_chat_llm_async", _create_llm):
        fb_res = await env.engine.check_feedback(NAME, messages)

    assert len(captured_fb_prompts) == 1
    assert "word55" not in captured_fb_prompts[0]
    assert "[r0]" in captured_fb_prompts[0]
    assert "[r5]" not in captured_fb_prompts[0]
    assert "Msg5" not in captured_fb_prompts[0]
    # Verdict on dropped reflection r5 must not be applied.
    assert fb_res == [{"reflection_id": "r0", "feedback": "confirmed"}]

    captured_reb_prompts: list[str] = []

    async def _fake_thinking(_cfg, prompt, **_kw):
        captured_reb_prompts.append(prompt)
        resp = MagicMock()
        # Return verdicts for kept c0 and budget-dropped c5.
        resp.content = json.dumps([
            {"reflection_id": "c0", "feedback": "denied"},
            {"reflection_id": "c5", "feedback": "denied"},
        ])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_fake_thinking):
        reb_res = await env.engine.check_feedback_for_confirmed(NAME, confirmed_rows, messages)

    assert len(captured_reb_prompts) == 1
    assert "word55" not in captured_reb_prompts[0]
    assert "[c0]" in captured_reb_prompts[0]
    assert "[c5]" not in captured_reb_prompts[0]
    assert "Msg5" not in captured_reb_prompts[0]
    # Budget-dropped c5 is excluded from allowed_ids and cannot be denied.
    assert reb_res == [{"reflection_id": "c0", "feedback": "denied"}]


@pytest.mark.asyncio
async def test_resolve_corrections_enforces_token_budget_and_updates_allowed_indices(tmp_path, monkeypatch):
    """resolve_corrections must cap each old/new text and trim batch lines to
    PERSONA_MERGE_POOL_MAX_TOKENS, shrinking allowed_indices and failure bumps
    to only the items actually sent in the prompt."""
    import config
    from memory.persona import corrections as corr_mod

    env = _install(str(tmp_path))
    monkeypatch.setattr(corr_mod, "_CORRECTION_SIDE_MAX_TOKENS", 12)
    monkeypatch.setattr(config, "PERSONA_MERGE_POOL_MAX_TOKENS", 65)

    long_blob = " ".join(f"tok{i}" for i in range(60))
    queue = [
        {
            "correction_id": f"cid_{i}",
            "entity": "master",
            "old_text": f"Old{i} {long_blob}",
            "new_text": f"New{i} {long_blob}",
            "created_at": "2026-01-01T00:00:00",
        }
        for i in range(4)
    ]
    await env.pm.asave_persona(NAME, {
        "master": {"facts": [env.pm._normalize_entry(q["old_text"]) for q in queue]},
    })
    corr_path = env.pm._corrections_path(NAME)
    with open(corr_path, "w", encoding="utf-8") as fh:
        json.dump(queue, fh, ensure_ascii=False)

    # First check: LLM failure only bumps attempts for in-budget pairs, not dropped tail pairs.
    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(side_effect=RuntimeError("net err"))):
        failed_resolved = await env.pm.resolve_corrections(NAME)
    assert failed_resolved == 0
    after_fail = await env.pm.aload_pending_corrections(NAME)
    assert after_fail[0].get("resolve_attempts", 0) == 1
    assert after_fail[-1].get("resolve_attempts", 0) == 0

    # Second check: LLM sees truncated texts + budget-trimmed batch, and hallucinated
    # action on dropped index 3 is ignored by allowed_indices.
    captured_prompts: list[str] = []

    async def _fake_thinking(_cfg, prompt, **_kw):
        captured_prompts.append(prompt)
        resp = MagicMock()
        resp.content = json.dumps([
            {"index": 0, "action": "keep_old"},
            {"index": 3, "action": "keep_old"},
        ])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_fake_thinking):
        resolved = await env.pm.resolve_corrections(NAME)

    assert len(captured_prompts) == 1
    assert "tok55" not in captured_prompts[0]
    assert "[0]" in captured_prompts[0]
    assert "[3]" not in captured_prompts[0]
    # Bounded prompt size stays well below the raw uncapped input.
    assert count_tokens(captured_prompts[0]) < count_tokens(long_blob) * 6
    # Only index 0 was resolved; dropped index 3 remains queued.
    assert resolved == 1
    remaining = await env.pm.aload_pending_corrections(NAME)
    remaining_cids = [c["correction_id"] for c in remaining]
    assert "cid_0" not in remaining_cids
    assert "cid_3" in remaining_cids


# ── R-17: Denied status in aauto_promote_time_driven ──────────────────────


@pytest.mark.asyncio
async def test_time_driven_promotion_marks_denied_surfaced_as_denied_not_confirmed(tmp_path):
    """aauto_promote_time_driven must mark confirmed/promoted IDs as 'confirmed'
    and card-rejected denied IDs as 'denied' in surfaced.json."""
    env = _install(str(tmp_path))
    old_created = (
        datetime.now() - timedelta(days=WEAK_MEMORY_AUTO_CONFIRM_DAYS + 5)
    ).isoformat(timespec="seconds")
    old_confirmed = (
        datetime.now() - timedelta(days=WEAK_MEMORY_AUTO_PROMOTE_DAYS + 5)
    ).isoformat(timespec="seconds")

    reflections = [
        {
            "id": "r_pend",
            "text": "Pending to confirm",
            "entity": "master",
            "status": "pending",
            "source_fact_ids": [],
            "created_at": old_created,
            "reinforcement": 0.0,
            "disputation": 0.0,
        },
        {
            "id": "r_prom",
            "text": "Confirmed to promote",
            "entity": "master",
            "status": "confirmed",
            "source_fact_ids": [],
            "created_at": old_confirmed,
            "confirmed_at": old_confirmed,
            "reinforcement": 1.0,
            "disputation": 0.0,
        },
        {
            "id": "r_deny",
            "text": "Contradicts character card",
            "entity": "master",
            "status": "confirmed",
            "source_fact_ids": [],
            "created_at": old_confirmed,
            "confirmed_at": old_confirmed,
            "reinforcement": 1.0,
            "disputation": 0.0,
        },
    ]
    await env.engine.asave_reflections(NAME, reflections)
    await env.engine.asave_surfaced(NAME, [
        {"reflection_id": r["id"], "text": r["text"], "surfaced_at": old_created, "feedback": None}
        for r in reflections
    ])

    async def _fake_add_fact(_name, text, **_kw):
        if text == "Contradicts character card":
            return PersonaManager.FACT_REJECTED_CARD
        return PersonaManager.FACT_ADDED

    with patch.object(env.pm, "aadd_fact", side_effect=_fake_add_fact):
        transitions = await env.engine.aauto_promote_time_driven(NAME)

    assert transitions == 3
    surfaced = {s["reflection_id"]: s for s in await env.engine.aload_surfaced(NAME)}
    assert surfaced["r_pend"]["feedback"] == "confirmed"
    assert surfaced["r_prom"]["feedback"] == "confirmed"
    assert surfaced["r_deny"]["feedback"] == "denied"
