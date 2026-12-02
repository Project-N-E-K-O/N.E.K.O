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

import config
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
        "reinforcement": float(config.EVIDENCE_PROMOTED_THRESHOLD) + 2.0,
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

    # Direct under-lock check on ReflectionEngine.areject_promotion (TOCTOU defense + bool return).
    env = _install(str(tmp_path))
    now_iso = now.isoformat(timespec="seconds")
    await env.engine.asave_reflections(NAME, [
        {"id": "r_ok", "text": "Normal", "status": "confirmed", "created_at": now_iso},
        {"id": "r_prot", "text": "Protected", "status": "confirmed", "created_at": now_iso, "protected": True},
        {"id": "r_sup", "text": "Suppressed", "status": "confirmed", "created_at": now_iso, **_retired()},
    ])
    assert await env.engine.areject_promotion(NAME, "r_missing") is False
    assert await env.engine.areject_promotion(NAME, "r_prot") is False
    assert await env.engine.areject_promotion(NAME, "r_sup") is False
    assert await env.engine.areject_promotion(NAME, "r_ok") is True
    by_id = {r["id"]: r for r in await env.engine._aload_reflections_full(NAME)}
    assert by_id["r_prot"]["status"] == "confirmed"
    assert by_id["r_sup"]["status"] == "confirmed"
    assert by_id["r_ok"]["status"] == "denied"

    # Rebuttal loop must NOT log "confirmed 反思被反驳" when areject_promotion returns False (e.g. TOCTOU skip).
    fake_refl_skip = SimpleNamespace(
        aget_confirmed_reflections=AsyncMock(return_value=[r_normal]),
        areject_promotion=AsyncMock(return_value=False),
    )
    sleep_calls_2 = 0

    async def _fake_sleep_2(_seconds):
        nonlocal sleep_calls_2
        sleep_calls_2 += 1
        if sleep_calls_2 >= 2:
            raise _StopLoop()

    with patch.object(evidence_loops.runtime, "_config_manager", fake_cm), \
         patch.object(evidence_loops.runtime, "reflection_engine", fake_refl_skip), \
         patch.object(evidence_loops.runtime, "cursor_store", fake_cursor), \
         patch.object(evidence_loops.runtime, "time_manager", fake_time), \
         patch.object(evidence_loops.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True)), \
         patch.object(evidence_loops.review, "is_character_periodic_write_admitted", return_value=True), \
         patch.object(
             evidence_loops,
             "_check_feedback_for_confirmed",
             AsyncMock(return_value=[{"reflection_id": "r_normal", "feedback": "denied"}]),
         ), \
         patch.object(evidence_loops.logger, "info") as mock_info, \
         patch.object(evidence_loops.asyncio, "sleep", side_effect=_fake_sleep_2):
        with pytest.raises(_StopLoop):
            await evidence_loops._periodic_rebuttal_loop()

    fake_refl_skip.areject_promotion.assert_awaited_once_with(NAME, "r_normal")
    assert not any(
        "confirmed 反思被反驳" in str(call.args[0])
        for call in mock_info.call_args_list
        if call.args
    )


@pytest.mark.asyncio
async def test_surfacing_skips_unhashable_llm_verdicts_without_aborting_valid_siblings(tmp_path):
    """Malformed LLM dicts with unhashable reflection_id/feedback (e.g. lists/dicts)
    must be skipped cleanly in both check_feedback and check_feedback_for_confirmed
    without raising TypeError or dropping valid sibling verdicts."""
    env = _install(str(tmp_path))
    now_iso = datetime.now().isoformat(timespec="seconds")
    await env.engine.asave_surfaced(NAME, [
        {"reflection_id": "r1", "text": "Likes tea", "surfaced_at": now_iso, "feedback": None},
        {"reflection_id": "r2", "text": "Likes books", "surfaced_at": now_iso, "feedback": None},
    ])

    class _MixedMalformedLLM:
        async def ainvoke(self, _prompt):
            resp = MagicMock()
            resp.content = json.dumps([
                {"reflection_id": "r1", "feedback": []},
                {"reflection_id": ["r2"], "feedback": "denied"},
                {"reflection_id": {"nested": "r1"}, "feedback": "confirmed"},
                {"reflection_id": "r2", "feedback": "confirmed"},
            ])
            return resp

        async def aclose(self):
            return None

    async def _create_llm(*_a, **_kw):
        return _MixedMalformedLLM()

    with patch("utils.llm_client.create_chat_llm_async", _create_llm):
        applied = await env.engine.check_feedback(NAME, ["Yes, I love books"])

    assert applied == [{"reflection_id": "r2", "feedback": "confirmed"}]

    confirmed = [
        {"id": "c1", "text": "Likes coffee"},
        {"id": "c2", "text": "Likes running"},
    ]
    fake_resp = MagicMock()
    fake_resp.content = json.dumps([
        {"reflection_id": "c1", "feedback": []},
        {"reflection_id": ["c2"], "feedback": "denied"},
        {"reflection_id": "c1", "feedback": {"bad": True}},
        {"reflection_id": "c2", "feedback": "denied"},
    ])
    with patch("memory.thinking_llm.ainvoke_thinking", AsyncMock(return_value=(fake_resp, None))):
        rebutted = await env.engine.check_feedback_for_confirmed(
            NAME, confirmed, ["I stopped running"],
        )

    assert rebutted == [{"reflection_id": "c2", "feedback": "denied"}]


# ── R-16: Real input token budgets in surfacing and corrections ───────────


@pytest.mark.asyncio
async def test_surfacing_feedback_and_rebuttal_enforce_real_token_budgets(tmp_path, monkeypatch):
    """Both check_feedback and check_feedback_for_confirmed must enforce real
    token limits on rendered reflections and messages (verified directly via
    count_tokens), keep the latest user messages in chronological order for
    check_feedback, chunk oversized pending_surfaced without starving tail
    items, and reject out-of-chunk reflection IDs."""
    from config.prompts import prompts_memory
    from memory.reflection import surfacing as surfacing_mod

    env = _install(str(tmp_path))
    monkeypatch.setattr(config, "REFLECTION_TEXT_MAX_TOKENS", 12)
    monkeypatch.setattr(config, "REFLECTION_RENDER_MAX_TOKENS", 45)
    monkeypatch.setattr(config, "RECENT_PER_MESSAGE_MAX_TOKENS", 15)
    monkeypatch.setattr(surfacing_mod, "_FEEDBACK_MESSAGES_MAX_TOKENS", 40)

    template = "<<<REFL>>>\n{reflections}\n<<<MSG>>>\n{messages}\n<<<END>>>"
    monkeypatch.setattr(prompts_memory, "get_reflection_feedback_prompt", lambda _lang: template)

    def _extract_sections(prompt: str) -> tuple[str, str]:
        refl = prompt.split("<<<REFL>>>\n", 1)[1].split("\n<<<MSG>>>\n", 1)[0]
        msg = prompt.split("\n<<<MSG>>>\n", 1)[1].split("\n<<<END>>>", 1)[0]
        return refl, msg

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
            out = []
            # On chunk containing r0, return r0 + hallucinated out-of-chunk r5 -> r5 must be ignored here.
            if "[r0]" in prompt:
                out.append({"reflection_id": "r0", "feedback": "confirmed"})
                out.append({"reflection_id": "r5", "feedback": "denied"})
            # On tail chunk containing r5, return r5 as engaged -> tail record must NOT be starved.
            if "[r5]" in prompt:
                out.append({"reflection_id": "r5", "feedback": "engaged"})
            resp.content = json.dumps(out)
            return resp

        async def aclose(self):
            return None

    async def _create_llm(*_a, **_kw):
        return _CaptureLLM()

    with patch("utils.llm_client.create_chat_llm_async", _create_llm):
        fb_res = await env.engine.check_feedback(NAME, messages)

    assert len(captured_fb_prompts) > 1
    for p in captured_fb_prompts:
        refl_sec, msg_sec = _extract_sections(p)
        assert count_tokens(refl_sec) <= 45
        assert count_tokens(msg_sec) <= 40
        for line in msg_sec.splitlines():
            assert count_tokens(line) <= 15
        assert "word55" not in p
        # Latest messages are retained in chronological order; oldest Msg0 is dropped.
        assert "Msg5" in msg_sec
        assert "Msg0" not in msg_sec
        if "Msg4" in msg_sec:
            assert msg_sec.index("Msg4") < msg_sec.index("Msg5")
        assert not ("[r0]" in refl_sec and "[r5]" in refl_sec)
    # Chunk 0's out-of-chunk 'denied' for r5 was rejected; r5's own tail chunk applied 'engaged'.
    assert {r["reflection_id"]: r["feedback"] for r in fb_res} == {
        "r0": "confirmed",
        "r5": "engaged",
    }

    # Partial chunk failure in check_feedback returns None without mutating surfaced.json.
    await env.engine.asave_surfaced(NAME, surfaced_rows)
    fb_fail_calls = 0

    class _FailSecondChunkLLM:
        async def ainvoke(self, _prompt):
            nonlocal fb_fail_calls
            fb_fail_calls += 1
            if fb_fail_calls >= 2:
                raise RuntimeError("transient chunk error")
            resp = MagicMock()
            resp.content = json.dumps([{"reflection_id": "r0", "feedback": "confirmed"}])
            return resp

        async def aclose(self):
            return None

    async def _create_fail_llm(*_a, **_kw):
        return _FailSecondChunkLLM()

    with patch("utils.llm_client.create_chat_llm_async", _create_fail_llm):
        failed_fb = await env.engine.check_feedback(NAME, messages)
    assert failed_fb is None
    assert all(row["feedback"] is None for row in await env.engine.aload_surfaced(NAME))

    captured_reb_prompts: list[str] = []

    async def _fake_thinking(_cfg, prompt, **_kw):
        captured_reb_prompts.append(prompt)
        resp = MagicMock()
        # Return verdicts only when the reflection actually appears in the prompt;
        # also inject an out-of-chunk ID on the first chunk to confirm per-chunk whitelisting.
        out = []
        if "[c0]" in prompt and "Msg0" in prompt:
            out.append({"reflection_id": "c0", "feedback": "denied"})
            out.append({"reflection_id": "c5", "feedback": "denied"})  # not in chunk 0 -> ignored
        if "[c5]" in prompt and "Msg5" in prompt:
            out.append({"reflection_id": "c5", "feedback": "ignored"})
        resp.content = json.dumps(out)
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_fake_thinking):
        reb_res = await env.engine.check_feedback_for_confirmed(NAME, confirmed_rows, messages)

    # Every individual chunk stays within per-line and per-chunk token bounds,
    # while chunking covers both early (c0/Msg0) and tail (c5/Msg5) items.
    assert len(captured_reb_prompts) > 1
    for p in captured_reb_prompts:
        refl_sec, msg_sec = _extract_sections(p)
        assert count_tokens(refl_sec) <= 45
        assert count_tokens(msg_sec) <= 40
        for line in msg_sec.splitlines():
            assert count_tokens(line) <= 15
        assert "word55" not in p
        assert not ("[c0]" in refl_sec and "[c5]" in refl_sec)
        assert not ("Msg0" in msg_sec and "Msg5" in msg_sec)
    # Chunk 0's out-of-chunk denial for c5 was ignored; c5's own chunk returned 'ignored'.
    assert {r["reflection_id"]: r["feedback"] for r in reb_res} == {
        "c0": "denied",
        "c5": "ignored",
    }


@pytest.mark.asyncio
async def test_check_feedback_for_confirmed_chunks_oversized_messages_and_aborts_on_partial_failure(
    tmp_path, monkeypatch,
):
    """Oversized user_messages (> _FEEDBACK_MESSAGES_MAX_TOKENS) must be
    partitioned into bounded chunks so late messages are checked, 'denied'
    overrides 'ignored', and a failure in a later chunk returns None."""
    from memory.reflection import surfacing as surfacing_mod

    env = _install(str(tmp_path))
    monkeypatch.setattr(config, "RECENT_PER_MESSAGE_MAX_TOKENS", 20)
    monkeypatch.setattr(surfacing_mod, "_FEEDBACK_MESSAGES_MAX_TOKENS", 35)

    confirmed = [{"id": "r_tea", "text": "User loves green tea"}]
    pad = " ".join(f"filler{i}" for i in range(15))
    messages = [
        f"EarlyMsg0 {pad}",
        f"MidMsg1 {pad}",
        f"LateRebuttal2 Actually I stopped drinking tea {pad}",
    ]

    # Case 1: early chunk returns 'ignored', late chunk catches 'denied' -> 'denied' wins.
    prompts: list[str] = []

    async def _thinking_catch_late(_cfg, prompt, **_kw):
        prompts.append(prompt)
        resp = MagicMock()
        if "LateRebuttal2" in prompt:
            resp.content = json.dumps([{"reflection_id": "r_tea", "feedback": "denied"}])
        else:
            resp.content = json.dumps([{"reflection_id": "r_tea", "feedback": "ignored"}])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_thinking_catch_late):
        verdicts = await env.engine.check_feedback_for_confirmed(NAME, confirmed, messages)

    assert len(prompts) >= 2
    assert any("LateRebuttal2" in p for p in prompts)
    assert verdicts == [{"reflection_id": "r_tea", "feedback": "denied"}]

    # Case 2: chunk 2 raises -> entire call returns None so cursor does not advance.
    call_idx = 0

    async def _thinking_fail_second(_cfg, _prompt, **_kw):
        nonlocal call_idx
        call_idx += 1
        if call_idx >= 2:
            raise RuntimeError("transient error on chunk 2")
        resp = MagicMock()
        resp.content = json.dumps([])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_thinking_fail_second):
        failed = await env.engine.check_feedback_for_confirmed(NAME, confirmed, messages)
    assert failed is None
    assert call_idx == 2


@pytest.mark.asyncio
async def test_check_feedback_for_confirmed_chunks_oversized_reflections_and_uses_single_call_for_small_batch(
    tmp_path, monkeypatch,
):
    """Oversized confirmed pools (> REFLECTION_RENDER_MAX_TOKENS) must check
    tail reflections in subsequent bounded chunks, while normal small batches
    make exactly 1 LLM call."""

    env = _install(str(tmp_path))

    # Normal small batch -> exactly 1 LLM call.
    small_calls = 0

    async def _thinking_small(_cfg, _prompt, **_kw):
        nonlocal small_calls
        small_calls += 1
        resp = MagicMock()
        resp.content = json.dumps([{"reflection_id": "r_small", "feedback": "denied"}])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_thinking_small):
        small_res = await env.engine.check_feedback_for_confirmed(
            NAME, [{"id": "r_small", "text": "Likes coffee"}], ["No coffee for me"],
        )
    assert small_calls == 1
    assert small_res == [{"reflection_id": "r_small", "feedback": "denied"}]

    # Oversized confirmed pool -> multiple bounded chunks, catches denial on tail reflection.
    monkeypatch.setattr(config, "REFLECTION_TEXT_MAX_TOKENS", 20)
    monkeypatch.setattr(config, "REFLECTION_RENDER_MAX_TOKENS", 45)
    pad = " ".join(f"trait{i}" for i in range(15))
    confirmed_many = [
        {"id": f"r_{i}", "text": f"Habit{i} {pad}"}
        for i in range(5)
    ]

    tail_prompts: list[str] = []

    async def _thinking_tail(_cfg, prompt, **_kw):
        tail_prompts.append(prompt)
        resp = MagicMock()
        if "[r_4]" in prompt:
            resp.content = json.dumps([{"reflection_id": "r_4", "feedback": "denied"}])
        else:
            resp.content = json.dumps([])
        return resp, None

    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=_thinking_tail):
        tail_res = await env.engine.check_feedback_for_confirmed(
            NAME, confirmed_many, ["I never do Habit4 anymore"],
        )

    assert len(tail_prompts) >= 2
    assert any("[r_4]" in p for p in tail_prompts)
    assert tail_res == [{"reflection_id": "r_4", "feedback": "denied"}]


@pytest.mark.asyncio
async def test_resolve_corrections_enforces_token_budget_and_updates_allowed_indices(tmp_path, monkeypatch):
    """resolve_corrections must keep normal pairs completely untruncated (even
    above 250 tokens per side) while packing into PERSONA_MERGE_POOL_MAX_TOKENS,
    leaving overflow tail pairs queued and shrinking allowed_indices + failure
    bumps to only the pairs actually sent."""

    env = _install(str(tmp_path))
    # Each pair is ~620 tokens (> 250 tokens per side), pool fits 1 full pair cleanly
    # and pushes pairs 1..3 out of budget for subsequent batches.
    monkeypatch.setattr(config, "PERSONA_MERGE_POOL_MAX_TOKENS", 900)

    shared_prefix = " ".join(f"tok{i}" for i in range(140))
    queue = [
        {
            "correction_id": f"cid_{i}",
            "entity": "master",
            "old_text": f"Old{i} {shared_prefix} OLD_TAIL_MARKER_{i}",
            "new_text": f"New{i} {shared_prefix} NEW_TAIL_MARKER_{i}",
            "created_at": "2026-01-01T00:00:00",
        }
        for i in range(4)
    ]
    # Sanity check: each side exceeds the old 250-token cap so we truly verify full-text delivery.
    assert count_tokens(queue[0]["old_text"]) > 250
    assert count_tokens(queue[0]["new_text"]) > 250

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

    # Second check: pair 0 is sent with BOTH full tails untruncated; tail pair 3 stays queued
    # and a hallucinated verdict on index 3 is ignored by allowed_indices.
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
    assert "[0]" in captured_prompts[0]
    assert "OLD_TAIL_MARKER_0" in captured_prompts[0]
    assert "NEW_TAIL_MARKER_0" in captured_prompts[0]
    assert "[3]" not in captured_prompts[0]
    assert resolved == 1
    remaining = await env.pm.aload_pending_corrections(NAME)
    remaining_cids = [c["correction_id"] for c in remaining]
    assert "cid_0" not in remaining_cids
    assert "cid_3" in remaining_cids


@pytest.mark.asyncio
async def test_resolve_corrections_truncated_single_pair_fallback_refuses_lossy_verdicts(tmp_path, monkeypatch):
    """When the very first single correction pair alone exceeds
    PERSONA_MERGE_POOL_MAX_TOKENS, resolve_corrections truncates it to fit the
    token budget AND refuses lossy keep_old / merge verdicts while still
    allowing lossless keep_both (preserving full untruncated old and new texts)."""
    from config.prompts import prompts_memory

    env = _install(str(tmp_path))
    pool_limit = 70
    monkeypatch.setattr(config, "PERSONA_MERGE_POOL_MAX_TOKENS", pool_limit)

    shared_prefix = " ".join(f"word{i}" for i in range(80))
    full_old = f"{shared_prefix} UNIQUE_OLD_TAIL"
    full_new = f"{shared_prefix} UNIQUE_NEW_TAIL"
    queue = [{
        "correction_id": "cid_huge",
        "entity": "master",
        "old_text": full_old,
        "new_text": full_new,
        "created_at": "2026-01-01T00:00:00",
    }]
    await env.pm.asave_persona(NAME, {
        "master": {"facts": [env.pm._normalize_entry(full_old)]},
    })
    corr_path = env.pm._corrections_path(NAME)
    with open(corr_path, "w", encoding="utf-8") as fh:
        json.dump(queue, fh, ensure_ascii=False)

    # Capture the formatted batch via template markers to verify the packed line fits pool_limit.
    monkeypatch.setattr(
        prompts_memory,
        "get_persona_correction_prompt",
        lambda _lang: "<<<PAIRS>>>\n{pairs}\n<<<END>>> count={count}",
    )

    def _run_with_action(action_payload: dict):
        captured: list[str] = []

        async def _fake(_cfg, prompt, **_kw):
            captured.append(prompt)
            resp = MagicMock()
            resp.content = json.dumps([action_payload])
            return resp, None

        return captured, _fake

    # 1. keep_old on truncated input must be refused: old stays intact, item remains queued.
    cap_old, fake_old = _run_with_action({"index": 0, "action": "keep_old"})
    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=fake_old):
        res_old = await env.pm.resolve_corrections(NAME)
    assert res_old == 0
    assert len(cap_old) == 1
    pairs_section = cap_old[0].split("<<<PAIRS>>>\n", 1)[1].split("\n<<<END>>>", 1)[0]
    assert count_tokens(pairs_section) <= pool_limit
    assert "UNIQUE_OLD_TAIL" not in pairs_section
    assert "UNIQUE_NEW_TAIL" not in pairs_section
    persona_after_old = await env.pm.aensure_persona(NAME)
    assert [f["text"] for f in persona_after_old["master"]["facts"]] == [full_old]
    pending_after_old = await env.pm.aload_pending_corrections(NAME)
    assert len(pending_after_old) == 1
    assert pending_after_old[0]["correction_id"] == "cid_huge"

    # 2. merge on truncated input must also be refused: full_old is NOT overwritten by truncated summary.
    _, fake_merge = _run_with_action({
        "index": 0, "action": "merge", "text": "Truncated lossy summary",
    })
    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=fake_merge):
        res_merge = await env.pm.resolve_corrections(NAME)
    assert res_merge == 0
    persona_after_merge = await env.pm.aensure_persona(NAME)
    assert [f["text"] for f in persona_after_merge["master"]["facts"]] == [full_old]

    # 3. keep_both on truncated input is lossless and succeeds with both FULL texts stored.
    _, fake_both = _run_with_action({"index": 0, "action": "keep_both"})
    with patch("memory.thinking_llm.ainvoke_thinking", side_effect=fake_both):
        res_both = await env.pm.resolve_corrections(NAME)
    assert res_both == 1
    persona_after_both = await env.pm.aensure_persona(NAME)
    assert [f["text"] for f in persona_after_both["master"]["facts"]] == [full_old, full_new]
    assert await env.pm.aload_pending_corrections(NAME) == []


# ── R-17: Denied status in aauto_promote_time_driven ──────────────────────


@pytest.mark.asyncio
async def test_time_driven_promotion_marks_denied_surfaced_as_denied_not_confirmed(tmp_path):
    """aauto_promote_time_driven must mark confirmed/promoted IDs as 'confirmed'
    and card-rejected denied IDs as 'denied' in surfaced.json in a single
    atomic aload_surfaced + asave_surfaced round-trip."""
    env = _install(str(tmp_path))
    old_created = (
        datetime.now() - timedelta(days=config.WEAK_MEMORY_AUTO_CONFIRM_DAYS + 5)
    ).isoformat(timespec="seconds")
    old_confirmed = (
        datetime.now() - timedelta(days=config.WEAK_MEMORY_AUTO_PROMOTE_DAYS + 5)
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

    load_count = 0
    save_count = 0
    real_aload = env.engine.aload_surfaced
    real_asave = env.engine.asave_surfaced

    async def _spied_load(name):
        nonlocal load_count
        load_count += 1
        return await real_aload(name)

    async def _spied_save(name, rows):
        nonlocal save_count
        save_count += 1
        return await real_asave(name, rows)

    with patch.object(env.pm, "aadd_fact", side_effect=_fake_add_fact), \
         patch.object(env.engine, "aload_surfaced", side_effect=_spied_load), \
         patch.object(env.engine, "asave_surfaced", side_effect=_spied_save):
        transitions = await env.engine.aauto_promote_time_driven(NAME)

    assert transitions == 3
    assert load_count == 1
    assert save_count == 1
    surfaced = {s["reflection_id"]: s for s in await env.engine.aload_surfaced(NAME)}
    assert surfaced["r_pend"]["feedback"] == "confirmed"
    assert surfaced["r_prom"]["feedback"] == "confirmed"
    assert surfaced["r_deny"]["feedback"] == "denied"
