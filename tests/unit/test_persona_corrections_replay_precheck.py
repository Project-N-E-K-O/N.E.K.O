# -*- coding: utf-8 -*-
"""Regression tests for persona correction pre-LLM replay checks, no-landing
handled markers, and ambiguous legacy row ID backfilling."""
from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    cm.aget_character_data = AsyncMock(return_value=(
        "Owner", "Xiaotian", {}, {}, {"human": "Owner", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_character_data = MagicMock(return_value=(
        "Owner", "Xiaotian", {}, {}, {"human": "Owner", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_model_api_config = MagicMock(return_value={
        "model": "fake", "base_url": "http://fake", "api_key": "sk-fake",
    })
    cm.aget_model_api_config = AsyncMock(side_effect=lambda mt, **_: cm.get_model_api_config(mt))
    return cm


def _install(tmpdir: str):
    from memory.event_log import EventLog
    from memory.persona import PersonaManager

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        event_log._config_manager = cm
        pm = PersonaManager(event_log=event_log)
        pm._config_manager = cm
    return pm, cm


def _make_counting_llm(
    payload: list[dict] | None = None,
    *,
    error: Exception | None = None,
    on_invoke=None,
):
    """Build a chat-LLM mock that records call count and received prompts."""
    calls: list[str] = []

    async def _ainvoke(prompt_arg, *_args, **_kwargs):
        calls.append(str(prompt_arg))
        if on_invoke is not None:
            on_invoke()
        if error is not None:
            raise error
        resp = MagicMock()
        resp.content = json.dumps(payload if payload is not None else [])
        return resp

    async def _aclose():
        return None

    llm = MagicMock()
    llm.ainvoke = _ainvoke
    llm.aclose = _aclose
    return llm, calls


async def _seed_master_fact(pm, name: str, text: str, **overrides) -> dict:
    persona = await pm.aensure_persona(name)
    entry = pm._normalize_entry(text)
    entry.update(overrides)
    pm._get_section_facts(persona, "master").append(entry)
    await pm.asave_persona(name, persona)
    persona = await pm.aensure_persona(name)
    return next(
        e for e in pm._get_section_facts(persona, "master")
        if isinstance(e, dict) and e.get("text") == text
    )


def _read_disk_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "with_cid", "extra_result"),
    [
        ("keep_new", True, {}),
        ("keep_new", False, {}),
        ("merge", True, {"text": "Merged preference"}),
        ("keep_both", True, {}),
        ("keep_old", True, {}),
    ],
)
async def test_replay_precheck_skips_llm_after_crash_between_persona_and_queue_save(
    tmp_path, monkeypatch, action, with_cid, extra_result,
):
    """After persona.json commits and queue persistence fails, a fresh manager must
    drain the replayed row without invoking the LLM again."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Old preference")
    await pm._aqueue_correction("Xiaotian", "Old preference", "New preference", "master")
    queued = await pm.aload_pending_corrections("Xiaotian")
    if not with_cid:
        queued[0].pop("correction_id", None)
        await corrections_mod.atomic_write_json_async(
            pm._corrections_path("Xiaotian"), queued, indent=2, ensure_ascii=False,
        )

    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("simulated crash before queue rewrite")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm1, calls1 = _make_counting_llm([{"index": 0, "action": action, **extra_result}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="simulated crash"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls1) == 1

    # Restart with a cold PersonaManager and an exploding LLM mock.
    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm2, calls2 = _make_counting_llm(
        error=AssertionError("LLM must not be invoked when replay token is already committed"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved = await pm_restart.resolve_corrections("Xiaotian")
        resolved_again = await pm_restart.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert resolved_again == 0
    assert calls2 == []
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []
    facts = pm_restart._get_section_facts(await pm_restart.aensure_persona("Xiaotian"), "master")
    texts = [e["text"] for e in facts]
    if action == "keep_new":
        assert texts == ["New preference"]
    elif action == "merge":
        assert texts == ["Merged preference"]
    elif action == "keep_both":
        assert texts == ["Old preference", "New preference"]
    elif action == "keep_old":
        assert texts == ["Old preference"]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_cid", [True, False])
async def test_no_landing_keep_old_unmatched_stamps_section_marker_and_prevents_replay_flip(
    tmp_path, monkeypatch, with_cid,
):
    """Unmatched/unretired keep_old must persist a section handled marker so replay
    skips the LLM and cannot flip the decision to keep_new."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Unrelated fact")
    await pm._aqueue_correction("Xiaotian", "Already vanished old fact", "Candidate new fact", "master")
    queued = await pm.aload_pending_corrections("Xiaotian")
    expected_cid = queued[0]["correction_id"]
    if not with_cid:
        queued[0].pop("correction_id", None)
        await corrections_mod.atomic_write_json_async(
            pm._corrections_path("Xiaotian"), queued, indent=2, ensure_ascii=False,
        )

    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("disk failure after persona save")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm1, calls1 = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="disk failure"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls1) == 1

    # Replay with cold cache; LLM would flip to keep_new if ever invoked.
    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm2, calls2 = _make_counting_llm([{"index": 0, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved = await pm_restart.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert calls2 == []
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []

    persona = await pm_restart.aensure_persona("Xiaotian")
    facts = pm_restart._get_section_facts(persona, "master")
    assert [e["text"] for e in facts] == ["Unrelated fact"]

    handled = persona["master"].get("_handled_correction_ids", {}).get("__legacy__", [])
    if with_cid:
        assert expected_cid in handled
    else:
        assert any(tok.startswith("legacy_cid_") for tok in handled)

    # Section-level dict metadata must not break emptiness check or strict snapshot validation.
    assert pm_restart._is_persona_empty({
        "master": {"facts": [], "_handled_correction_ids": {"__legacy__": ["tok_1"]}},
    }) is True
    snapshot = await pm_restart.aget_private_persona_snapshot("Xiaotian")
    assert snapshot["sections"] == [{
        "entity": "master",
        "entries": [{
            "id": facts[0]["id"] or None,
            "text": "Unrelated fact",
            "source": "unknown",
            "protected": False,
            "suppressed": False,
        }],
    }]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "extra_result", "retire_old"),
    [
        ("keep_both", {}, False),
        ("keep_new", {}, False),
        ("merge", {"text": "Retired merged wording"}, False),
        ("keep_old", {}, True),
    ],
)
async def test_no_landing_retired_branches_stamp_section_marker_without_touching_tombstones(
    tmp_path, monkeypatch, action, extra_result, retire_old,
):
    """Consumed actions blocked by permanent suppression with no live carrier must
    stamp section handled markers while leaving retired tombstones untouched."""
    from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Retired new wording",
        id="tomb_new",
        **{PERMANENT_SUPPRESSION_KEY: build_permanent_suppression("hollow", "2026-11-01T00:00:00", issue="hollow")},
    )
    if action == "merge":
        await _seed_master_fact(
            pm, "Xiaotian", "Retired merged wording",
            id="tomb_merge",
            **{PERMANENT_SUPPRESSION_KEY: build_permanent_suppression("redundant", "2026-11-01T00:00:00", issue="redundant")},
        )
    if retire_old:
        await _seed_master_fact(
            pm, "Xiaotian", "Missing old wording",
            id="tomb_old",
            **{PERMANENT_SUPPRESSION_KEY: build_permanent_suppression("redundant", "2026-11-01T00:00:00", issue="redundant")},
        )

    await pm._aqueue_correction("Xiaotian", "Missing old wording", "Retired new wording", "master")
    cid = (await pm.aload_pending_corrections("Xiaotian"))[0]["correction_id"]

    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("disk failure after persona save")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm1, calls1 = _make_counting_llm([{"index": 0, "action": action, **extra_result}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="disk failure"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls1) == 1

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm2, calls2 = _make_counting_llm(
        error=AssertionError("LLM must not be called on replay of retired no-landing action"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved = await pm_restart.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert calls2 == []
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []

    persona = await pm_restart.aensure_persona("Xiaotian")
    facts = pm_restart._get_section_facts(persona, "master")
    live = [e for e in facts if not e.get(PERMANENT_SUPPRESSION_KEY)]
    retired = [e for e in facts if e.get(PERMANENT_SUPPRESSION_KEY)]
    assert live == []
    assert retired
    for tomb in retired:
        assert "applied_correction_id" not in tomb
        assert "applied_correction_ids" not in tomb
    assert cid in persona["master"]["_handled_correction_ids"]["__legacy__"]


@pytest.mark.asyncio
@pytest.mark.parametrize("no_landing", [False, True])
async def test_ambiguous_duplicate_legacy_rows_backfill_ids_and_replay_without_llm(
    tmp_path, monkeypatch, no_landing,
):
    """Duplicate legacy rows without correction_id must receive persisted unique IDs
    before LLM invocation so they apply cleanly and replay with zero LLM calls."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    if no_landing:
        await _seed_master_fact(pm, "Xiaotian", "Keep me untouched")
    else:
        await _seed_master_fact(pm, "Xiaotian", "Likes green tea")

    duplicate_row = {
        "old_text": "Likes green tea",
        "new_text": "Likes black coffee",
        "entity": "master",
        "created_at": "2026-01-01T00:00:00",
    }
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [dict(duplicate_row), dict(duplicate_row)],
        indent=2,
        ensure_ascii=False,
    )

    real_write = corrections_mod.atomic_write_json_async
    queue_write_count = 0

    async def _fail_second_queue_write(path, *args, **kwargs):
        nonlocal queue_write_count
        if str(path).endswith("persona_corrections.json"):
            queue_write_count += 1
            if queue_write_count >= 2:
                raise OSError("disk failure on final queue consume")
        return await real_write(path, *args, **kwargs)

    persisted_before_llm: list[tuple[str, str]] = []

    def _check_queue_before_llm():
        disk_before_llm = _read_disk_json(pm._corrections_path("Xiaotian"))
        assert len(disk_before_llm) == 2
        c0 = disk_before_llm[0].get("correction_id")
        c1 = disk_before_llm[1].get("correction_id")
        assert isinstance(c0, str) and c0
        assert isinstance(c1, str) and c1
        assert c0 != c1
        persisted_before_llm.append((c0, c1))

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_second_queue_write)
    payload = (
        [{"index": 0, "action": "keep_old"}, {"index": 1, "action": "keep_old"}]
        if no_landing
        else [{"index": 0, "action": "keep_new"}, {"index": 1, "action": "keep_new"}]
    )
    llm1, calls1 = _make_counting_llm(payload, on_invoke=_check_queue_before_llm)
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="disk failure on final queue consume"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls1) == 1
    assert queue_write_count == 2
    assert len(persisted_before_llm) == 1

    # Both duplicate legacy rows keep those same distinct correction_ids on disk.
    on_disk_queue = await pm.aload_pending_corrections("Xiaotian")
    assert len(on_disk_queue) == 2
    cid0 = on_disk_queue[0].get("correction_id")
    cid1 = on_disk_queue[1].get("correction_id")
    assert (cid0, cid1) == persisted_before_llm[0]

    # Replay on a fresh manager skips LLM completely and drains both rows.
    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm2, calls2 = _make_counting_llm(
        error=AssertionError("LLM must not be called on replay of disambiguated legacy rows"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved = await pm_restart.resolve_corrections("Xiaotian")

    assert resolved == 2
    assert calls2 == []
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []
    persona = await pm_restart.aensure_persona("Xiaotian")
    facts = pm_restart._get_section_facts(persona, "master")
    if no_landing:
        assert [e["text"] for e in facts] == ["Keep me untouched"]
        handled = persona["master"]["_handled_correction_ids"]["__legacy__"]
        assert cid0 in handled and cid1 in handled
    else:
        assert [e["text"] for e in facts] == ["Likes black coffee"]
        cids = facts[0].get("applied_correction_ids") or []
        assert cid0 in cids and cid1 in cids


@pytest.mark.asyncio
async def test_duplicate_explicit_correction_id_keeps_first_for_replay_and_mints_second(tmp_path):
    """If two queued rows accidentally share an explicit correction_id, the first keeps
    the original ID (matching already-applied replay state) and the duplicate gets a new ID."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Already applied fact",
        applied_correction_id="dup_cid_1",
        applied_correction_ids=["dup_cid_1"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Second old fact")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dup_cid_1",
                "entity": "master",
                "old_text": "Old first",
                "new_text": "Already applied fact",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "dup_cid_1",
                "entity": "master",
                "old_text": "Second old fact",
                "new_text": "Second new fact",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm([{"index": 1, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 2
    assert len(calls) == 1
    assert "Old first" not in calls[0]
    assert "Second old fact" in calls[0]
    assert await pm.aload_pending_corrections("Xiaotian") == []
    texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts == ["Already applied fact", "Second new fact"]


@pytest.mark.asyncio
async def test_mixed_batch_sends_only_unapplied_rows_and_isolates_liveness_on_llm_errors(tmp_path):
    """In mixed batches, pre-applied rows are omitted from the LLM prompt, drained even
    when the LLM fails, and never mask dead-letter attempt bumps on invalid LLM outputs."""
    # Case 1: Mixed batch normal success — LLM prompt excludes the already-applied row.
    pm1, _ = _install(str(tmp_path / "ok"))
    await _seed_master_fact(
        pm1, "Xiaotian", "Done text",
        applied_correction_id="cid_done",
        applied_correction_ids=["cid_done"],
    )
    await _seed_master_fact(pm1, "Xiaotian", "Fresh old")
    await pm1._aqueue_correction("Xiaotian", "Done old", "Done text", "master")
    await pm1._aqueue_correction("Xiaotian", "Fresh old", "Fresh new", "master")
    q1 = await pm1.aload_pending_corrections("Xiaotian")
    q1[0]["correction_id"] = "cid_done"
    from memory.persona import corrections as corrections_mod
    await corrections_mod.atomic_write_json_async(pm1._corrections_path("Xiaotian"), q1, indent=2, ensure_ascii=False)

    llm1, calls1 = _make_counting_llm([{"index": 1, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        resolved1 = await pm1.resolve_corrections("Xiaotian")
    assert resolved1 == 2
    assert len(calls1) == 1
    assert "Done old" not in calls1[0]
    assert "Fresh old" in calls1[0]
    assert await pm1.aload_pending_corrections("Xiaotian") == []

    # Case 2: LLM raises exception — pre-applied row is drained, fresh row gets +1 attempt.
    pm2, _ = _install(str(tmp_path / "err"))
    await _seed_master_fact(
        pm2, "Xiaotian", "Done text",
        applied_correction_id="cid_done_2",
        applied_correction_ids=["cid_done_2"],
    )
    await _seed_master_fact(pm2, "Xiaotian", "Fresh old")
    await pm2._aqueue_correction("Xiaotian", "Done old", "Done text", "master")
    await pm2._aqueue_correction("Xiaotian", "Fresh old", "Fresh new", "master")
    q2 = await pm2.aload_pending_corrections("Xiaotian")
    q2[0]["correction_id"] = "cid_done_2"
    await corrections_mod.atomic_write_json_async(pm2._corrections_path("Xiaotian"), q2, indent=2, ensure_ascii=False)

    llm2, calls2 = _make_counting_llm(error=RuntimeError("upstream timeout"))
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved2 = await pm2.resolve_corrections("Xiaotian")
    assert resolved2 == 1
    assert len(calls2) == 1
    rem2 = await pm2.aload_pending_corrections("Xiaotian")
    assert len(rem2) == 1
    assert rem2[0]["old_text"] == "Fresh old"
    assert rem2[0].get("resolve_attempts") == 1

    # Case 3: LLM returns invalid action for fresh row — pre-applied row drains AND fresh row bumps attempts.
    pm3, _ = _install(str(tmp_path / "invalid"))
    await _seed_master_fact(
        pm3, "Xiaotian", "Done text",
        applied_correction_id="cid_done_3",
        applied_correction_ids=["cid_done_3"],
    )
    await _seed_master_fact(pm3, "Xiaotian", "Fresh old")
    await pm3._aqueue_correction("Xiaotian", "Done old", "Done text", "master")
    await pm3._aqueue_correction("Xiaotian", "Fresh old", "Fresh new", "master")
    q3 = await pm3.aload_pending_corrections("Xiaotian")
    q3[0]["correction_id"] = "cid_done_3"
    await corrections_mod.atomic_write_json_async(pm3._corrections_path("Xiaotian"), q3, indent=2, ensure_ascii=False)

    llm3, calls3 = _make_counting_llm([{"index": 1, "action": "bogus_invalid_action"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm3):
        resolved3 = await pm3.resolve_corrections("Xiaotian")
    assert resolved3 == 1
    assert len(calls3) == 1
    rem3 = await pm3.aload_pending_corrections("Xiaotian")
    assert len(rem3) == 1
    assert rem3[0]["old_text"] == "Fresh old"
    assert rem3[0].get("resolve_attempts") == 1


@pytest.mark.asyncio
async def test_precheck_replay_syncs_reopened_clarification_settled_markers_without_llm(
    tmp_path, monkeypatch,
):
    """When a clarification_reopened row commits persona.json and crashes before
    sidecar + queue persistence, zero-LLM replay must still sync settled_sources."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Lives in Beijing")
    ref_v1 = {
        "id": "ref_reopen_replay",
        "entity": "master",
        "text": "Lives in Shanghai",
        "user_fact_reinforce_count": 1,
        "user_confirm_count": 1,
        "confirmed_at": "2026-11-01T10:00:00",
    }
    await pm._aqueue_correction(
        "Xiaotian", "Lives in Beijing", "Lives in Shanghai", "master",
        new_source="reflection",
        new_source_id="ref_reopen_replay",
        new_initial_evidence=ref_v1,
    )
    rows = await pm.aload_pending_corrections("Xiaotian")
    assert await pm._apply_correction_results(
        "Xiaotian", rows, {0}, [{"index": 0, "action": "needs_confirm"}],
    ) == 1

    ref_v2 = {**ref_v1, "user_confirm_count": 2}
    await pm._aqueue_correction(
        "Xiaotian", "Lives in Beijing", "Lives in Shanghai", "master",
        new_source="reflection",
        new_source_id="ref_reopen_replay",
        new_initial_evidence=ref_v2,
    )

    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("crash before queue write")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm1, calls1 = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="crash before queue write"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls1) == 1

    # Remove sidecar to simulate crash happening BEFORE sidecar sync too.
    sidecar_path = os.path.join(str(tmp_path), "Xiaotian", "clarification_state.json")
    if os.path.exists(sidecar_path):
        os.remove(sidecar_path)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm2, calls2 = _make_counting_llm(
        error=AssertionError("LLM must not be invoked when reopened row is already stamped"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm2):
        resolved = await pm_restart.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert calls2 == []
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []
    assert os.path.exists(sidecar_path)
    sidecar = _read_disk_json(sidecar_path)
    settled = sidecar.get("settled_sources") or {}
    assert len(settled) == 1
    marker = next(iter(settled.values()))
    assert marker["seen_source_watermarks"]["reflection:ref_reopen_replay"]["uc"] == 2


@pytest.mark.asyncio
async def test_scoped_no_landing_markers_are_scope_isolated_and_cleaned_by_aforget_subject(
    tmp_path, monkeypatch,
):
    """Scoped no-landing handled markers must stay isolated per scope and be erased
    cleanly by aforget_subject without leaking across scopes."""
    from memory.persona import corrections as corrections_mod
    from memory.scopes import MemorySubject

    pm, _ = _install(str(tmp_path))
    subj_a = MemorySubject.create("group_chat", "qq:room_1", scope="group_chat:qq:room_1:a")
    subj_b = MemorySubject.create("group_chat", "qq:room_1", scope="group_chat:qq:room_1:b")
    section_key = subj_a.persona_section_key

    await pm._aqueue_correction(
        "Xiaotian", "Missing A", "New A", section_key, subj_a.as_entry_fields(),
    )
    await pm._aqueue_correction(
        "Xiaotian", "Missing B", "New B", section_key, subj_b.as_entry_fields(),
    )
    queued = await pm.aload_pending_corrections("Xiaotian")
    cid_a, cid_b = queued[0]["correction_id"], queued[1]["correction_id"]

    # Resolve scope A with queue write failing after persona save.
    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("crash after scoped persona save")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm_a, calls_a = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm_a):
        with pytest.raises(OSError, match="crash after scoped persona save"):
            await pm.resolve_corrections("Xiaotian")
    assert len(calls_a) == 1

    # Scope A marker must NOT match scope B.
    persona_after_a = await pm.aensure_persona("Xiaotian")
    assert corrections_mod._is_correction_already_applied(persona_after_a, section_key, subj_a, cid_a) is True
    assert corrections_mod._is_correction_already_applied(persona_after_a, section_key, subj_b, cid_a) is False

    # Replay drains scope A with 0 LLM calls; next call resolves scope B with 1 LLM call.
    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    llm_replay, calls_replay = _make_counting_llm(
        error=AssertionError("Scope A replay must not invoke LLM"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm_replay):
        assert await pm_restart.resolve_corrections("Xiaotian") == 1
    assert calls_replay == []

    llm_b, calls_b = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm_b):
        assert await pm_restart.resolve_corrections("Xiaotian") == 1
    assert len(calls_b) == 1

    persona_both = await pm_restart.aensure_persona("Xiaotian")
    handled_map = persona_both[section_key]["_handled_correction_ids"]
    assert cid_a in handled_map[subj_a.scope]
    assert cid_b in handled_map[subj_b.scope]

    # Forget scope A: only scope A's handled bucket is removed; scope B survives.
    await pm_restart.aforget_subject("Xiaotian", subj_a)
    persona_after_forget_a = _read_disk_json(pm_restart._persona_path("Xiaotian"))
    assert subj_a.scope not in persona_after_forget_a[section_key]["_handled_correction_ids"]
    assert cid_b in persona_after_forget_a[section_key]["_handled_correction_ids"][subj_b.scope]

    # Forget scope B: section is now completely empty and dropped from persona.json.
    res_b = await pm_restart.aforget_subject("Xiaotian", subj_b)
    assert res_b["persona_section_dropped"] is True
    persona_after_forget_b = _read_disk_json(pm_restart._persona_path("Xiaotian"))
    assert section_key not in persona_after_forget_b


@pytest.mark.asyncio
async def test_section_handled_markers_cap_preserves_protected_tokens():
    """Section handled markers must stay bounded without evicting protected pending tokens."""
    from memory.persona.corrections import (
        _MAX_SECTION_HANDLED_CORRECTION_IDS,
        _record_section_handled_cid,
    )

    persona: dict = {"master": {"facts": []}}
    for i in range(_MAX_SECTION_HANDLED_CORRECTION_IDS + 10):
        _record_section_handled_cid(
            persona,
            "master",
            None,
            f"hist_{i:03d}",
            protected_cids={"hist_000"},
        )
    tokens = persona["master"]["_handled_correction_ids"]["__legacy__"]
    assert len(tokens) == _MAX_SECTION_HANDLED_CORRECTION_IDS
    assert "hist_000" in tokens
    assert f"hist_{_MAX_SECTION_HANDLED_CORRECTION_IDS + 9:03d}" in tokens


@pytest.mark.asyncio
async def test_manual_resolve_respects_section_handled_marker_as_already_applied(tmp_path):
    """Manual resolution must treat a section-level handled marker as already applied
    and consume the queue row without writing new_text."""
    from memory.persona.corrections import _record_section_handled_cid

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Existing fact")
    await pm._aqueue_correction("Xiaotian", "Vanished old", "Rejected new", "master")
    cid = (await pm.aload_pending_corrections("Xiaotian"))[0]["correction_id"]

    persona = await pm.aensure_persona("Xiaotian")
    _record_section_handled_cid(persona, "master", None, cid)
    await pm.asave_persona("Xiaotian", persona)

    result = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_new", correction_id=cid,
    )
    assert result["remaining_corrections"] == 0
    assert await pm.aload_pending_corrections("Xiaotian") == []
    texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts == ["Existing fact"]


@pytest.mark.asyncio
async def test_manual_resolve_respects_legacy_replay_token_on_no_landing_row(tmp_path, monkeypatch):
    """Manual resolution on an unambiguous legacy row without correction_id must match
    a previously committed legacy_cid_* section handled marker and skip keep_new."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Unrelated fact")
    await pm._aqueue_correction("Xiaotian", "Vanished old", "Rejected new", "master")
    queued = await pm.aload_pending_corrections("Xiaotian")
    queued[0].pop("correction_id", None)
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), queued, indent=2, ensure_ascii=False,
    )

    real_write = corrections_mod.atomic_write_json_async

    async def _fail_queue_write(path, *args, **kwargs):
        if str(path).endswith("persona_corrections.json"):
            raise OSError("crash before queue rewrite")
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_queue_write)
    llm1, _ = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm1):
        with pytest.raises(OSError, match="crash before queue rewrite"):
            await pm.resolve_corrections("Xiaotian")

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write)
    pm_restart, _ = _install(str(tmp_path))
    result = await pm_restart.aresolve_correction_manual(
        "Xiaotian",
        0,
        "keep_new",
        expected_old_text="Vanished old",
        expected_new_text="Rejected new",
        expected_entity="master",
    )
    assert result["remaining_corrections"] == 0
    assert await pm_restart.aload_pending_corrections("Xiaotian") == []
    texts = [
        e["text"]
        for e in pm_restart._get_section_facts(await pm_restart.aensure_persona("Xiaotian"), "master")
    ]
    assert texts == ["Unrelated fact"]


@pytest.mark.asyncio
async def test_duplicate_explicit_id_preserves_needs_confirm_row_for_clarification_receipt(tmp_path):
    """When a normal row and a needs_confirm row share an explicit correction_id,
    disambiguation must keep the original ID on the needs_confirm row so an in-flight
    amark_clarification_surfaced receipt still increments its ask count."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Normal old")
    await _seed_master_fact(pm, "Xiaotian", "Clarify old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "shared_cid_x",
                "entity": "master",
                "old_text": "Normal old",
                "new_text": "Normal new",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "shared_cid_x",
                "entity": "master",
                "old_text": "Clarify old",
                "new_text": "Clarify new",
                "status": "needs_confirm",
                "clarification_marked_at": 1_700_000_000.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm([{"index": 0, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")
    assert resolved == 1
    assert len(calls) == 1

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["status"] == "needs_confirm"
    assert remaining[0]["correction_id"] == "shared_cid_x"

    recorded = await pm.amark_clarification_surfaced(
        "Xiaotian", ["shared_cid_x"], count_ask=True, now=1_700_000_100.0,
    )
    assert recorded == ["shared_cid_x"]
    after_surface = await pm.aload_pending_corrections("Xiaotian")
    assert after_surface[0]["clarification_ask_count"] == 1


@pytest.mark.asyncio
async def test_backfill_aborts_before_writing_queue_when_snapshot_recovery_is_pending(tmp_path):
    """Unclosed long-term snapshot recovery journal must abort resolve_corrections
    before backfilling ambiguous IDs back onto persona_corrections.json."""
    from memory.long_term_sync import JOURNAL, LongTermMemoryRecoveryRequired
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Old fact")
    dup = {
        "old_text": "Old fact",
        "new_text": "New fact",
        "entity": "master",
        "created_at": "2026-01-01T00:00:00",
    }
    queue_path = pm._corrections_path("Xiaotian")
    await corrections_mod.atomic_write_json_async(
        queue_path, [dict(dup), dict(dup)], indent=2, ensure_ascii=False,
    )
    with open(queue_path, encoding="utf-8") as f:
        before_raw = f.read()

    journal_path = os.path.join(str(tmp_path), "Xiaotian", JOURNAL)
    with open(journal_path, "w", encoding="utf-8") as f:
        json.dump({"phase": "open"}, f)

    llm, calls = _make_counting_llm(
        error=AssertionError("LLM must not run during pending snapshot recovery"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        with pytest.raises(LongTermMemoryRecoveryRequired):
            await pm.resolve_corrections("Xiaotian")

    assert calls == []
    with open(queue_path, encoding="utf-8") as f:
        assert f.read() == before_raw


@pytest.mark.asyncio
async def test_backfill_write_awaits_retirement_before_releasing_data_lock_on_cancel(
    tmp_path, monkeypatch,
):
    """Cancelling resolve_corrections during ambiguous-ID backfill must finish the
    in-flight atomic queue write before releasing the character data lock."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Old fact")
    dup = {
        "old_text": "Old fact",
        "new_text": "New fact",
        "entity": "master",
        "created_at": "2026-01-01T00:00:00",
    }
    queue_path = pm._corrections_path("Xiaotian")
    await corrections_mod.atomic_write_json_async(
        queue_path, [dict(dup), dict(dup)], indent=2, ensure_ascii=False,
    )

    real_write = corrections_mod.atomic_write_json_async
    write_started = asyncio.Event()
    allow_write_finish = asyncio.Event()
    write_finished = False

    async def _slow_backfill_write(path, *args, **kwargs):
        nonlocal write_finished
        if str(path).endswith("persona_corrections.json") and not write_started.is_set():
            write_started.set()
            await allow_write_finish.wait()
            res = await real_write(path, *args, **kwargs)
            write_finished = True
            return res
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _slow_backfill_write)
    llm, _ = _make_counting_llm([{"index": 0, "action": "keep_new"}, {"index": 1, "action": "keep_new"}])

    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolve_task = asyncio.create_task(pm.resolve_corrections("Xiaotian"))
        enqueue_task = None
        try:
            await write_started.wait()
            resolve_task.cancel()
            await asyncio.sleep(0)

            # Data lock must still be held until the in-flight write retires.
            assert pm._get_alock("Xiaotian").locked() is True
            assert write_finished is False

            enqueue_task = asyncio.create_task(
                pm._aqueue_correction("Xiaotian", "Concurrent old", "Concurrent new", "master")
            )
            await asyncio.sleep(0)
            assert not enqueue_task.done()
        finally:
            allow_write_finish.set()

        with pytest.raises(asyncio.CancelledError):
            await resolve_task
        assert enqueue_task is not None
        await enqueue_task

    assert write_finished is True
    on_disk = await pm.aload_pending_corrections("Xiaotian")
    assert len(on_disk) == 3
    assert any(row.get("old_text") == "Concurrent old" for row in on_disk)


@pytest.mark.asyncio
async def test_duplicate_explicit_id_preserves_committed_normal_replay_and_clarification_receipt(
    tmp_path,
):
    """When a committed normal row and a needs_confirm row share an explicit correction_id,
    the normal row keeps its replay ID (0 LLM calls) while the reassigned needs_confirm row
    keeps the old ID in clarification_receipt_id so amark_clarification_surfaced still maps."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Already committed preference",
        applied_correction_id="shared_committed_x",
        applied_correction_ids=["shared_committed_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Clarify old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "shared_committed_x",
                "entity": "master",
                "old_text": "Old preference",
                "new_text": "Already committed preference",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "shared_committed_x",
                "entity": "master",
                "old_text": "Clarify old",
                "new_text": "Clarify new",
                "status": "needs_confirm",
                "clarification_marked_at": 1_700_000_000.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm(
        error=AssertionError("Committed normal row must hit zero-LLM replay precheck"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["status"] == "needs_confirm"
    assert remaining[0]["correction_id"] != "shared_committed_x"
    assert remaining[0]["clarification_receipt_id"] == "shared_committed_x"

    # In-flight receipt carrying the old ID still increments the needs_confirm row.
    recorded = await pm.amark_clarification_surfaced(
        "Xiaotian", ["shared_committed_x"], count_ask=True, now=1_700_000_100.0,
    )
    assert recorded == ["shared_committed_x"]
    after_surface = await pm.aload_pending_corrections("Xiaotian")
    assert after_surface[0]["clarification_ask_count"] == 1


@pytest.mark.asyncio
async def test_empty_queue_returns_zero_without_raising_during_snapshot_recovery(tmp_path):
    """When persona_corrections.json is absent or empty, resolve_corrections must return 0
    without raising LongTermMemoryRecoveryRequired on every post_turn tick."""
    from memory.long_term_sync import JOURNAL
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Existing fact")
    journal_path = os.path.join(str(tmp_path), "Xiaotian", JOURNAL)
    with open(journal_path, "w", encoding="utf-8") as f:
        json.dump({"phase": "open"}, f)

    # Case 1: queue file missing.
    assert await pm.resolve_corrections("Xiaotian") == 0

    # Case 2: queue file exists and is empty [].
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), [], indent=2, ensure_ascii=False,
    )
    assert await pm.resolve_corrections("Xiaotian") == 0


@pytest.mark.asyncio
async def test_mixed_batch_llm_error_swallows_unexpected_drain_exception_and_returns_zero(
    tmp_path, monkeypatch,
):
    """Best-effort pre-applied drain after an LLM failure must swallow recovery/value errors
    and return 0 rather than leaking exceptions out of the LLM-failure fallback."""
    from memory.long_term_sync import LongTermMemoryRecoveryRequired
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Done text",
        applied_correction_id="cid_done_err",
        applied_correction_ids=["cid_done_err"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Fresh old")
    await pm._aqueue_correction("Xiaotian", "Done old", "Done text", "master")
    await pm._aqueue_correction("Xiaotian", "Fresh old", "Fresh new", "master")
    q = await pm.aload_pending_corrections("Xiaotian")
    q[0]["correction_id"] = "cid_done_err"
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), q, indent=2, ensure_ascii=False,
    )

    async def _fail_drain(*_args, **_kwargs):
        raise LongTermMemoryRecoveryRequired()

    monkeypatch.setattr(pm, "_apply_correction_results", _fail_drain)
    llm, calls = _make_counting_llm(error=RuntimeError("upstream failure"))
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert len(calls) == 1
    rem = await pm.aload_pending_corrections("Xiaotian")
    fresh_row = next(r for r in rem if r["old_text"] == "Fresh old")
    assert fresh_row.get("resolve_attempts") == 1


@pytest.mark.asyncio
async def test_duplicate_explicit_id_with_committed_second_row_preserves_second_and_arbitrates_first(
    tmp_path,
):
    """When two normal rows share an explicit ID in the same scope and only the SECOND
    row's resulting fact carries that ID, disambiguation must keep the ID on the second
    row (zero-LLM replay) and arbitrate the first unapplied row via the LLM."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "First old fact")
    await _seed_master_fact(
        pm, "Xiaotian", "Committed second fact",
        applied_correction_id="dup_cid_second",
        applied_correction_ids=["dup_cid_second"],
    )
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dup_cid_second",
                "entity": "master",
                "old_text": "First old fact",
                "new_text": "First new fact",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "dup_cid_second",
                "entity": "master",
                "old_text": "Second old fact",
                "new_text": "Committed second fact",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm([{"index": 0, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 2
    assert len(calls) == 1
    assert "First old fact" in calls[0]
    assert "Second old fact" not in calls[0]
    assert await pm.aload_pending_corrections("Xiaotian") == []
    texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts == ["Committed second fact", "First new fact"]


@pytest.mark.asyncio
@pytest.mark.parametrize("marker_kind", ["rewritten_merge", "section_handled"])
async def test_duplicate_explicit_id_with_indistinguishable_committed_marker_leaves_rows_queued(
    tmp_path, marker_kind,
):
    """When two normal rows share an explicit ID in the same scope and the committed
    marker cannot reliably identify which row owns it, resolve_corrections must leave
    both rows queued without guessing by queue order or invoking the LLM."""
    from memory.persona import corrections as corrections_mod
    from memory.persona.corrections import _record_section_handled_cid

    pm, _ = _install(str(tmp_path))
    if marker_kind == "rewritten_merge":
        await _seed_master_fact(
            pm, "Xiaotian", "Rewritten wording matching neither row",
            applied_correction_id="dup_ambig_x",
            applied_correction_ids=["dup_ambig_x"],
        )
    else:
        persona = await pm.aensure_persona("Xiaotian")
        _record_section_handled_cid(persona, "master", None, "dup_ambig_x")
        await pm.asave_persona("Xiaotian", persona)

    rows = [
        {
            "correction_id": "dup_ambig_x",
            "entity": "master",
            "old_text": "First old fact",
            "new_text": "First new fact",
            "created_at": "2026-01-01T00:00:00",
        },
        {
            "correction_id": "dup_ambig_x",
            "entity": "master",
            "old_text": "Second old fact",
            "new_text": "Second new fact",
            "created_at": "2026-01-02T00:00:00",
        },
    ]
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), rows, indent=2, ensure_ascii=False,
    )

    llm, calls = _make_counting_llm(
        error=AssertionError("Indistinguishable duplicate explicit IDs must not invoke LLM"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert [r["correction_id"] for r in remaining] == ["dup_ambig_x", "dup_ambig_x"]
