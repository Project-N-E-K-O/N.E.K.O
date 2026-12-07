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
    """If two queued rows in different sections share an explicit correction_id where only
    one section carries the committed marker, the committed row keeps the original ID for
    zero-LLM replay and the uncommitted sibling gets a fresh unique ID."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Already applied fact",
        applied_correction_id="dup_cid_1",
        applied_correction_ids=["dup_cid_1"],
    )
    await pm.aadd_fact("Xiaotian", "Second old fact", "neko")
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
                "entity": "neko",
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
    master_texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    neko_texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "neko")]
    assert master_texts == ["Already applied fact"]
    assert neko_texts == ["Second new fact"]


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
    """Best-effort pre-applied drain after an LLM failure must swallow non-recovery
    value/IO errors and return 0 rather than leaking exceptions out of the LLM-failure fallback."""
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
        raise ValueError("unexpected drain error")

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
async def test_duplicate_explicit_id_in_same_scope_with_committed_entry_fails_closed(
    tmp_path,
):
    """When two normal rows share an explicit ID in the same scope and persona already
    carries that ID, backfill must fail closed (leaving both rows queued untouched without
    guessing by queue order or fact wording) because wording/history cannot prove ownership."""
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

    llm, calls = _make_counting_llm(
        error=AssertionError("Same-scope duplicate committed explicit ID must fail closed"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert [r["correction_id"] for r in remaining] == ["dup_cid_second", "dup_cid_second"]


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


@pytest.mark.asyncio
@pytest.mark.parametrize("marker_kind", ["distinguishable_entry", "indistinguishable_section"])
async def test_pending_settle_sync_committed_marker_not_transferred_to_normal_sibling(
    tmp_path, monkeypatch, marker_kind,
):
    """A pending_settle_sync row whose sidecar retry is still failing must stay a candidate
    for its committed persona marker so its normal sibling is never wrongly drained as
    already_applied while the pending_settle_sync row continues sidecar retries."""
    from memory.persona import corrections as corrections_mod
    from memory.persona.corrections import _record_section_handled_cid

    pm, _ = _install(str(tmp_path))
    if marker_kind == "distinguishable_entry":
        await _seed_master_fact(
            pm, "Xiaotian", "Pending settle kept fact",
            applied_correction_id="shared_settle_x",
            applied_correction_ids=["shared_settle_x"],
        )
    else:
        persona = await pm.aensure_persona("Xiaotian")
        _record_section_handled_cid(persona, "master", None, "shared_settle_x")
        await pm.asave_persona("Xiaotian", persona)
    await _seed_master_fact(pm, "Xiaotian", "Normal old fact")

    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "shared_settle_x",
                "entity": "master",
                "old_text": "Pending settle kept fact",
                "new_text": "Pending settle rejected fact",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "shared_settle_x",
                "entity": "master",
                "old_text": "Normal old fact",
                "new_text": "Normal new fact",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # Simulate sidecar sync failing during resolve_corrections so pending_settle_sync stays queued.
    monkeypatch.setattr(pm, "_sync_reopened_settled_markers_sync", lambda *a, **kw: False)

    llm, calls = _make_counting_llm(
        error=AssertionError("Same-scope pending_settle_sync + normal duplicate ID must fail closed"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert [r["correction_id"] for r in remaining] == ["shared_settle_x", "shared_settle_x"]
    assert remaining[0]["status"] == "pending_settle_sync"
    assert remaining[1]["old_text"] == "Normal old fact"

    # Once sidecar sync recovers, aprune_settled_clarifications prunes pending_settle_sync cleanly
    # and preserves ambiguous_replay_id=True on the surviving same-scope normal sibling.
    monkeypatch.undo()
    pruned = await pm.aprune_settled_clarifications("Xiaotian")
    assert pruned == 1
    after_prune = await pm.aload_pending_corrections("Xiaotian")
    assert len(after_prune) == 1
    assert after_prune[0]["old_text"] == "Normal old fact"
    assert after_prune[0].get("ambiguous_replay_id") is True


@pytest.mark.asyncio
async def test_duplicate_explicit_id_preserves_receipt_for_reopened_clarification_row(tmp_path):
    """When a reopened clarification row (needs_confirm already cleared, clarification_reopened=True)
    shares an explicit ID with a committed row, reassigning its ID must preserve
    clarification_receipt_id so a late amark_clarification_surfaced receipt still records
    the character-wide cooldown. Normal never-clarified rows must not get an alias."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    persona = await pm.aensure_persona("Xiaotian")
    neko_entry = pm._normalize_entry("Committed A")
    neko_entry["applied_correction_id"] = "reopened_shared_x"
    neko_entry["applied_correction_ids"] = ["reopened_shared_x"]
    pm._get_section_facts(persona, "neko").append(neko_entry)
    await pm.asave_persona("Xiaotian", persona)
    await _seed_master_fact(pm, "Xiaotian", "Reopened old")
    await _seed_master_fact(pm, "Xiaotian", "Plain old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "reopened_shared_x",
                "entity": "neko",
                "old_text": "Old A",
                "new_text": "Committed A",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "reopened_shared_x",
                "entity": "master",
                "old_text": "Reopened old",
                "new_text": "Reopened new",
                "clarification_reopened": True,
                "reopened_at": "2026-01-02T00:00:00",
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "reopened_shared_x",
                "entity": "master",
                "old_text": "Plain old",
                "new_text": "Plain new",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # Row 0 (Committed A) drains via pre-applied even when LLM returns an invalid action,
    # leaving Row 1 (reopened) and Row 2 (plain) in the queue.
    llm, calls = _make_counting_llm([{"index": 1, "action": "invalid_action"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert len(calls) == 1
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    reopened_row = next(r for r in remaining if r["old_text"] == "Reopened old")
    plain_row = next(r for r in remaining if r["old_text"] == "Plain old")
    assert reopened_row["correction_id"] != "reopened_shared_x"
    assert reopened_row.get("clarification_receipt_id") == "reopened_shared_x"
    assert plain_row["correction_id"] != "reopened_shared_x"
    assert "clarification_receipt_id" not in plain_row

    # Late surfaced receipt for the original ID must still match the reopened row
    # and persist the character-wide cooldown.
    receipt_ts = 1_700_000_500.0
    recorded = await pm.amark_clarification_surfaced(
        "Xiaotian", ["reopened_shared_x"], count_ask=True, now=receipt_ts,
    )
    assert recorded == ["reopened_shared_x"]
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=receipt_ts) == receipt_ts


@pytest.mark.asyncio
async def test_unresolvable_ambiguous_group_does_not_starve_later_scope_or_same_scope_rows(
    tmp_path,
):
    """Unresolvably ambiguous duplicate explicit-ID rows must stay queued untouched
    without blocking either later scopes or same-scope rows beyond PERSONA_CORRECTION_BATCH_LIMIT."""
    from config import PERSONA_CORRECTION_BATCH_LIMIT
    from memory.persona import corrections as corrections_mod
    from memory.persona.corrections import _record_section_handled_cid
    from memory.scopes import MemorySubject

    pm, _ = _install(str(tmp_path))
    subj_a = MemorySubject.create("group_chat", "qq:group_a")
    subj_b = MemorySubject.create("group_chat", "qq:group_b")

    # Part 1: Cross-scope head starvation (Scope A has 2 indistinguishable dup rows, Scope B has 1 normal row).
    persona = await pm.aensure_persona("Xiaotian")
    _record_section_handled_cid(persona, subj_a.persona_section_key, subj_a, "dup_scope_a")
    await pm.asave_persona("Xiaotian", persona)
    await pm.aadd_fact("Xiaotian", "Scope B old", subj_b.persona_section_key, subject=subj_b)

    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dup_scope_a",
                "entity": subj_a.persona_section_key,
                **subj_a.as_entry_fields(),
                "old_text": "Scope A old 1",
                "new_text": "Scope A new 1",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "dup_scope_a",
                "entity": subj_a.persona_section_key,
                **subj_a.as_entry_fields(),
                "old_text": "Scope A old 2",
                "new_text": "Scope A new 2",
                "created_at": "2026-01-01T00:00:01",
            },
            {
                "correction_id": "ok_scope_b",
                "entity": subj_b.persona_section_key,
                **subj_b.as_entry_fields(),
                "old_text": "Scope B old",
                "new_text": "Scope B new",
                "created_at": "2026-01-01T00:00:02",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm_b, calls_b = _make_counting_llm([{"index": 2, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm_b):
        resolved_b = await pm.resolve_corrections("Xiaotian")

    assert resolved_b == 1
    assert len(calls_b) == 1
    assert "Scope B old" in calls_b[0]
    assert "Scope A old" not in calls_b[0]
    rem_after_b = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem_after_b) == 2
    assert all(r["correction_id"] == "dup_scope_a" and r.get("resolve_attempts", 0) == 0 for r in rem_after_b)
    b_texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), subj_b.persona_section_key)]
    assert b_texts == ["Scope B new"]

    # Part 2: Same-scope batch-limit starvation (>= BATCH_LIMIT indistinguishable rows before a normal row).
    persona = await pm.aensure_persona("Xiaotian")
    ambig_rows = []
    pairs_needed = (PERSONA_CORRECTION_BATCH_LIMIT + 1) // 2
    for idx in range(pairs_needed):
        cid = f"dup_master_{idx}"
        _record_section_handled_cid(persona, "master", None, cid)
        for sub in (1, 2):
            ambig_rows.append({
                "correction_id": cid,
                "entity": "master",
                "old_text": f"Ambig old {idx}_{sub}",
                "new_text": f"Ambig new {idx}_{sub}",
                "created_at": "2026-01-02T00:00:00",
            })
    await pm.asave_persona("Xiaotian", persona)
    await _seed_master_fact(pm, "Xiaotian", "Tail master old")
    tail_idx = len(ambig_rows)
    ambig_rows.append({
        "correction_id": "tail_master_ok",
        "entity": "master",
        "old_text": "Tail master old",
        "new_text": "Tail master new",
        "created_at": "2026-01-02T00:00:05",
    })
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), ambig_rows, indent=2, ensure_ascii=False,
    )

    llm_m, calls_m = _make_counting_llm([{"index": tail_idx, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm_m):
        resolved_m = await pm.resolve_corrections("Xiaotian")

    assert resolved_m == 1
    assert len(calls_m) == 1
    assert "Tail master old" in calls_m[0]
    assert "Ambig old" not in calls_m[0]
    rem_after_m = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem_after_m) == tail_idx
    assert all(r.get("resolve_attempts", 0) == 0 for r in rem_after_m)
    master_texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert master_texts == ["Tail master new"]


@pytest.mark.asyncio
async def test_manual_resolve_raises_conflict_on_ambiguous_duplicate_id(tmp_path):
    """aresolve_correction_manual must fail closed with LookupError (HTTP 409 Conflict)
    when the targeted row has an ambiguous duplicate explicit ID or legacy identity,
    without modifying persona or removing queue rows."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Original kept fact",
        applied_correction_id="manual_dup_x",
        applied_correction_ids=["manual_dup_x"],
    )
    rows = [
        {
            "correction_id": "manual_dup_x",
            "entity": "master",
            "old_text": "Original kept fact",
            "new_text": "Should not overwrite",
            "created_at": "2026-01-01T00:00:00",
        },
        {
            "correction_id": "manual_dup_x",
            "entity": "master",
            "old_text": "Other old fact",
            "new_text": "Other new fact",
            "created_at": "2026-01-02T00:00:00",
        },
    ]
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), rows, indent=2, ensure_ascii=False,
    )

    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_new", correction_id="manual_dup_x",
        )

    texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts == ["Original kept fact"]
    assert len(await pm.aload_pending_corrections("Xiaotian")) == 2

    # Duplicate legacy rows (without correction_id) must also reject with LookupError.
    legacy_dup = {
        "entity": "master",
        "old_text": "Original kept fact",
        "new_text": "Legacy overwrite attempt",
        "created_at": "2026-01-01T00:00:00",
    }
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), [dict(legacy_dup), dict(legacy_dup)],
        indent=2, ensure_ascii=False,
    )
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_new",
            expected_old_text="Original kept fact",
            expected_new_text="Legacy overwrite attempt",
        )
    texts_after = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts_after == ["Original kept fact"]
    assert len(await pm.aload_pending_corrections("Xiaotian")) == 2


@pytest.mark.asyncio
async def test_duplicate_explicit_id_with_two_needs_confirm_rows_does_not_double_count_receipt(
    tmp_path,
):
    """When a committed normal row and TWO needs_confirm rows share an explicit ID,
    the committed row drains via 0-LLM precheck and both needs_confirm rows get fresh
    distinct IDs; a single late amark_clarification_surfaced receipt for the old ID
    must NOT increment clarification_ask_count on multiple needs_confirm rows, while
    still persisting the character-wide cooldown."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Committed fact X",
        applied_correction_id="triple_shared_x",
        applied_correction_ids=["triple_shared_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Clarify one old")
    await _seed_master_fact(pm, "Xiaotian", "Clarify two old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "triple_shared_x",
                "entity": "master",
                "old_text": "Old fact X",
                "new_text": "Committed fact X",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "triple_shared_x",
                "entity": "master",
                "old_text": "Clarify one old",
                "new_text": "Clarify one new",
                "status": "needs_confirm",
                "clarification_marked_at": 1_700_000_000.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "triple_shared_x",
                "entity": "master",
                "old_text": "Clarify two old",
                "new_text": "Clarify two new",
                "status": "needs_confirm",
                "clarification_marked_at": 1_700_000_010.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm(
        error=AssertionError("Committed normal row must hit zero-LLM precheck"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert len({r["correction_id"] for r in remaining}) == 2
    assert all(r["correction_id"] != "triple_shared_x" for r in remaining)
    assert all("triple_shared_x" in (r.get("ambiguous_clarification_receipt_ids") or []) for r in remaining)

    receipt_ts = 1_700_000_900.0
    recorded = await pm.amark_clarification_surfaced(
        "Xiaotian", ["triple_shared_x"], count_ask=True, now=receipt_ts,
    )
    assert recorded == ["triple_shared_x"]
    after_surface = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in after_surface] == [0, 0]
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=receipt_ts) == receipt_ts


@pytest.mark.asyncio
@pytest.mark.parametrize("marker_kind", ["distinguishable_entry", "indistinguishable_section"])
async def test_pruning_pending_settle_sync_disambiguates_shared_id_before_removing_row(
    tmp_path, marker_kind,
):
    """When aprune_settled_clarifications prunes a pending_settle_sync row whose explicit
    correction_id is shared with an unapplied normal sibling, it must preserve attribution
    BEFORE dropping the pending_settle_sync row so the normal sibling is never deleted as
    already_applied by the pruned row's persona stamp."""
    from memory.persona import corrections as corrections_mod
    from memory.persona.corrections import _record_section_handled_cid

    pm, _ = _install(str(tmp_path))
    if marker_kind == "distinguishable_entry":
        await _seed_master_fact(
            pm, "Xiaotian", "Settled kept fact",
            applied_correction_id="prune_shared_x",
            applied_correction_ids=["prune_shared_x"],
        )
    else:
        persona = await pm.aensure_persona("Xiaotian")
        _record_section_handled_cid(persona, "master", None, "prune_shared_x")
        await pm.asave_persona("Xiaotian", persona)
    await _seed_master_fact(pm, "Xiaotian", "Unapplied sibling old")
    await _seed_master_fact(pm, "Xiaotian", "Trailing normal old")

    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "prune_shared_x",
                "entity": "master",
                "old_text": "Settled kept fact",
                "new_text": "Settled rejected fact",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_prune_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "prune_shared_x",
                "entity": "master",
                "old_text": "Unapplied sibling old",
                "new_text": "Unapplied sibling new",
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "trailing_ok_cid",
                "entity": "master",
                "old_text": "Trailing normal old",
                "new_text": "Trailing normal new",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # Row 0 is pruned cleanly, Row 1 (same scope) is marked ambiguous_replay_id=True and skipped,
    # while Row 2 (trailing normal row) proceeds to the LLM without being starved.
    llm, calls = _make_counting_llm([{"index": 1, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert len(calls) == 1
    assert "Trailing normal old" in calls[0]
    assert "Unapplied sibling old" not in calls[0]
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["old_text"] == "Unapplied sibling old"
    assert remaining[0].get("ambiguous_replay_id") is True
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_new", correction_id="prune_shared_x",
        )


@pytest.mark.asyncio
async def test_duplicate_needs_confirm_rows_rotate_to_unique_ids_so_ask_cap_still_enforces(
    tmp_path,
):
    """When multiple active needs_confirm rows share an explicit ID, both backfill and
    amark_clarification_surfaced must rotate colliding live IDs to fresh unique IDs
    (keeping the shared old ID only in clarification_receipt_id) so future issuances
    from read-only get_due_clarification match a single row and increment ask_count."""
    from config import PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Normal fact")
    await _seed_master_fact(pm, "Xiaotian", "Dup clarify A")
    await _seed_master_fact(pm, "Xiaotian", "Dup clarify B")

    # Part 1: Backfill path (uncommitted normal row + 2 needs_confirm rows sharing "dup_cap_x").
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dup_cap_x",
                "entity": "master",
                "old_text": "Normal fact",
                "new_text": "Normal fact new",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "dup_cap_x",
                "entity": "master",
                "old_text": "Dup clarify A",
                "new_text": "Dup clarify A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "dup_cap_x",
                "entity": "master",
                "old_text": "Dup clarify B",
                "new_text": "Dup clarify B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, _ = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert len({r["correction_id"] for r in remaining}) == 2
    assert all(r["correction_id"] != "dup_cap_x" for r in remaining)
    assert all("dup_cap_x" in (r.get("ambiguous_clarification_receipt_ids") or []) for r in remaining)

    due = pm.get_due_clarification("Xiaotian", now=t0 + 60.0)
    assert due is not None
    assert due["id"] == remaining[0]["correction_id"]
    assert due["id"] != "dup_cap_x"
    recorded = await pm.amark_clarification_surfaced(
        "Xiaotian", [due["id"]], count_ask=True, now=t0 + 65.0,
    )
    assert recorded == [due["id"]]
    after = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in after] == [1, 0]

    # Part 2: Pure needs_confirm queue (no normal rows -> resolve_corrections does not run backfill).
    t1 = t0 + (PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS + 2) * 3600.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dup_only_y",
                "entity": "master",
                "old_text": "Dup clarify A",
                "new_text": "Dup clarify A new",
                "status": "needs_confirm",
                "clarification_marked_at": t1,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "dup_only_y",
                "entity": "master",
                "old_text": "Dup clarify B",
                "new_text": "Dup clarify B new",
                "status": "needs_confirm",
                "clarification_marked_at": t1 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    due_first = pm.get_due_clarification("Xiaotian", now=t1 + 60.0)
    assert due_first is not None and due_first["id"] == "dup_only_y"
    # First surfaced receipt sees colliding live IDs: records char cooldown without double-counting
    # AND rotates both rows' live correction_ids on disk.
    rec1 = await pm.amark_clarification_surfaced(
        "Xiaotian", ["dup_only_y"], count_ask=True, now=t1 + 65.0,
    )
    assert rec1 == ["dup_only_y"]
    rotated_rows = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in rotated_rows] == [0, 0]
    assert len({r["correction_id"] for r in rotated_rows}) == 2
    assert all(r["correction_id"] != "dup_only_y" for r in rotated_rows)
    assert all("dup_only_y" in (r.get("ambiguous_clarification_receipt_ids") or []) for r in rotated_rows)

    # After character cooldown elapses, next issuance uses the fresh unique ID and increments ask_count.
    t2 = t1 + 65.0 + (PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS + 1) * 3600.0
    due_next = pm.get_due_clarification("Xiaotian", now=t2)
    assert due_next is not None
    assert due_next["id"] == rotated_rows[0]["correction_id"]
    rec2 = await pm.amark_clarification_surfaced(
        "Xiaotian", [due_next["id"]], count_ask=True, now=t2 + 5.0,
    )
    assert rec2 == [due_next["id"]]
    final_rows = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in final_rows] == [1, 0]


@pytest.mark.asyncio
async def test_ambiguous_receipt_rotation_preserves_prior_alias_without_transferring_delivery_receipt(
    tmp_path,
):
    """When row A already has clarification_receipt_id='a' and shares live ID 'x' with row B,
    rotating on count_ask=False must keep 'x' in row A's alias list too so the follow-up
    count_ask=True delivery receipt for 'x' stays ambiguous instead of transferring onto row B."""
    from config import PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Alias row A old")
    await _seed_master_fact(pm, "Xiaotian", "Alias row B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "shared_rot_x",
                "clarification_receipt_id": "prior_alias_a",
                "entity": "master",
                "old_text": "Alias row A old",
                "new_text": "Alias row A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "shared_rot_x",
                "entity": "master",
                "old_text": "Alias row B old",
                "new_text": "Alias row B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # First call (count_ask=False) rotates both rows while keeping 'shared_rot_x' on BOTH.
    rec_pass = await pm.amark_clarification_surfaced(
        "Xiaotian", ["shared_rot_x"], count_ask=False, now=t0 + 60.0,
    )
    assert rec_pass == ["shared_rot_x"]
    after_pass = await pm.aload_pending_corrections("Xiaotian")
    assert after_pass[0]["clarification_receipt_id"] == "prior_alias_a"
    assert after_pass[0]["ambiguous_clarification_receipt_ids"] == ["shared_rot_x"]
    assert after_pass[1]["ambiguous_clarification_receipt_ids"] == ["shared_rot_x"]
    assert after_pass[0]["correction_id"] != "shared_rot_x"
    assert after_pass[1]["correction_id"] != "shared_rot_x"

    # Follow-up delivery receipt (count_ask=True) for 'shared_rot_x' must STILL be ambiguous
    # and must NOT increment row B's ask_count.
    rec_ask = await pm.amark_clarification_surfaced(
        "Xiaotian", ["shared_rot_x"], count_ask=True, now=t0 + 65.0,
    )
    assert rec_ask == ["shared_rot_x"]
    after_ask = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in after_ask] == [0, 0]
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t0 + 65.0) == t0 + 65.0

    # New unique ID issued after cooldown increments only row A.
    t1 = t0 + 65.0 + (PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS + 1) * 3600.0
    due = pm.get_due_clarification("Xiaotian", now=t1)
    assert due is not None and due["id"] == after_ask[0]["correction_id"]
    rec_new = await pm.amark_clarification_surfaced(
        "Xiaotian", [due["id"]], count_ask=True, now=t1 + 5.0,
    )
    assert rec_new == [due["id"]]
    final_rows = await pm.aload_pending_corrections("Xiaotian")
    assert [r["clarification_ask_count"] for r in final_rows] == [1, 0]


@pytest.mark.asyncio
async def test_ambiguous_receipt_rotation_awaits_write_retirement_before_releasing_lock(
    tmp_path, monkeypatch,
):
    """Cancelling amark_clarification_surfaced while persisting rotated IDs must hold
    the per-character lock until the write retires so concurrent enqueues are not clobbered."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Cancel rot A")
    await _seed_master_fact(pm, "Xiaotian", "Cancel rot B")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "cancel_rot_x",
                "entity": "master",
                "old_text": "Cancel rot A",
                "new_text": "Cancel rot A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "cancel_rot_x",
                "entity": "master",
                "old_text": "Cancel rot B",
                "new_text": "Cancel rot B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    real_write = corrections_mod.atomic_write_json_async
    write_started = asyncio.Event()
    allow_write_finish = asyncio.Event()
    write_finished = False

    async def _slow_write(path, *args, **kwargs):
        nonlocal write_finished
        if str(path).endswith("persona_corrections.json") and not write_started.is_set():
            write_started.set()
            await allow_write_finish.wait()
            res = await real_write(path, *args, **kwargs)
            write_finished = True
            return res
        return await real_write(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _slow_write)

    surface_task = asyncio.create_task(
        pm.amark_clarification_surfaced("Xiaotian", ["cancel_rot_x"], count_ask=True, now=t0 + 60.0)
    )
    enqueue_task = None
    try:
        await write_started.wait()
        surface_task.cancel()
        await asyncio.sleep(0)

        assert pm._get_alock("Xiaotian").locked() is True
        assert write_finished is False

        enqueue_task = asyncio.create_task(
            pm._aqueue_correction("Xiaotian", "Concurrent rot old", "Concurrent rot new", "master")
        )
        await asyncio.sleep(0)
        assert not enqueue_task.done()
    finally:
        allow_write_finish.set()

    with pytest.raises(asyncio.CancelledError):
        await surface_task
    assert enqueue_task is not None
    await enqueue_task

    assert write_finished is True
    on_disk = await pm.aload_pending_corrections("Xiaotian")
    assert len(on_disk) == 3
    assert any(r.get("old_text") == "Concurrent rot old" for r in on_disk)


@pytest.mark.asyncio
async def test_unresolvable_shared_id_in_master_does_not_block_unmarked_neko_sibling(tmp_path):
    """When master has an indistinguishable textless marker for 'x' shared by a pruned
    pending_settle_sync row and a master normal row, a neko row with the same 'x' (where
    neko has no marker) must receive a fresh unique ID and proceed normally instead of
    being permanently blocked with ambiguous_replay_id=True."""
    from memory.persona import corrections as corrections_mod
    from memory.persona.corrections import _record_section_handled_cid

    pm, _ = _install(str(tmp_path))
    persona = await pm.aensure_persona("Xiaotian")
    _record_section_handled_cid(persona, "master", None, "cross_sec_x")
    await pm.asave_persona("Xiaotian", persona)
    await _seed_master_fact(pm, "Xiaotian", "Master sibling old")
    await pm.aadd_fact("Xiaotian", "Neko sibling old", "neko")

    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "cross_sec_x",
                "entity": "master",
                "old_text": "Master settled old",
                "new_text": "Master settled new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_cross_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "cross_sec_x",
                "entity": "master",
                "old_text": "Master sibling old",
                "new_text": "Master sibling new",
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "cross_sec_x",
                "entity": "neko",
                "old_text": "Neko sibling old",
                "new_text": "Neko sibling new",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # Row 0 (master pending_settle_sync) is pruned; Row 1 (master) gets ambiguous_replay_id=True
    # and stays at index 0; Row 2 (neko) gets a fresh unique ID at index 1 and is resolved by LLM.
    llm, calls = _make_counting_llm([{"index": 1, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert len(calls) == 1
    assert "Neko sibling old" in calls[0]
    assert "Master sibling old" not in calls[0]

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["entity"] == "master"
    assert remaining[0]["old_text"] == "Master sibling old"
    assert remaining[0].get("ambiguous_replay_id") is True

    neko_texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "neko")]
    assert "Neko sibling new" in neko_texts


@pytest.mark.asyncio
@pytest.mark.parametrize("with_history", [True, False])
async def test_pruning_pending_settle_sync_after_inherited_text_edit_preserves_ambiguity(
    tmp_path, with_history,
):
    """When pending_settle_sync row A (old='red', new='blue', id='x') stamped 'blue' with 'x',
    and a later manual edit changed 'blue' -> 'green' (preserving 'x', with 'blue' in
    version_history or even evicted), pruning row A must NOT transfer 'x' to an unapplied
    sibling row B (old='green', new='yellow', id='x') and delete B as already_applied."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    fact_overrides = {
        "applied_correction_id": "inherited_x",
        "applied_correction_ids": ["inherited_x", "manual_later_y"],
    }
    if with_history:
        fact_overrides["version_history"] = [
            {"text": "blue", "replaced_at": "2026-01-02T00:00:00", "reason": "manual_correction_keep_new"},
        ]
    await _seed_master_fact(pm, "Xiaotian", "green", **fact_overrides)

    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "inherited_x",
                "entity": "master",
                "old_text": "red",
                "new_text": "blue",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_inh_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "inherited_x",
                "entity": "master",
                "old_text": "green",
                "new_text": "yellow",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm(
        error=AssertionError("Ambiguous sibling after inherited text edit must not be deleted or sent to LLM"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["old_text"] == "green"
    assert remaining[0]["new_text"] == "yellow"
    assert remaining[0].get("ambiguous_replay_id") is True


@pytest.mark.asyncio
async def test_duplicate_explicit_id_does_not_attribute_via_new_text_in_version_history(tmp_path):
    """When row A ('red'->'orange') merged into 'blue' with ID 'x', then a manual edit changed
    'blue'->'green' (putting 'blue' in version_history while retaining 'x'), an unapplied row B
    ('yellow'->'blue') with the same 'x' must NOT claim 'x' solely because its new_text ('blue')
    appears in version_history."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "green",
        applied_correction_id="hist_new_x",
        applied_correction_ids=["hist_new_x"],
        version_history=[
            {"text": "blue", "replaced_at": "2026-01-02T00:00:00", "reason": "manual_correction_keep_new"},
        ],
    )
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "hist_new_x",
                "entity": "master",
                "old_text": "red",
                "new_text": "orange",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "hist_new_x",
                "entity": "master",
                "old_text": "yellow",
                "new_text": "blue",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm(
        error=AssertionError("Ambiguous pair must not attribute via new_text in version_history"),
    )
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 0
    assert calls == []
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    assert [r["correction_id"] for r in remaining] == ["hist_new_x", "hist_new_x"]


@pytest.mark.asyncio
async def test_pruning_colliding_clarification_row_keeps_shared_receipt_ambiguous_for_survivor(
    tmp_path,
):
    """After rows A and B sharing 'x' rotate on count_ask=False, even if row A becomes settled
    and is pruned before the late count_ask=True receipt for 'x' arrives, surviving row B must
    still treat 'x' as cooldown-only ambiguous and never increment its clarification_ask_count."""
    from config import PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Row A old")
    await _seed_master_fact(pm, "Xiaotian", "Row B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "prune_clr_x",
                "entity": "master",
                "old_text": "Row A old",
                "new_text": "Row A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "prune_clr_x",
                "entity": "master",
                "old_text": "Row B old",
                "new_text": "Row B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["prune_clr_x"], count_ask=False, now=t0 + 60.0,
    ) == ["prune_clr_x"]

    # Resolve row A's underlying fact in persona so row A becomes settled and gets pruned.
    persona = await pm.aensure_persona("Xiaotian")
    facts = pm._get_section_facts(persona, "master")
    facts[:] = [e for e in facts if e.get("text") != "Row A old"]
    await pm.asave_persona("Xiaotian", persona)

    t_prune = t0 + 60.0 + (PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS + 1) * 3600.0
    assert await pm.aprune_settled_clarifications("Xiaotian", now=t_prune) == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["old_text"] == "Row B old"

    # Late count_ask=True receipt for 'prune_clr_x' must NOT increment surviving row B.
    t_late = t_prune + 10.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["prune_clr_x"], count_ask=True, now=t_late,
    ) == ["prune_clr_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    assert after_late[0]["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_amark_clarification_surfaced_acknowledges_all_matching_tokens_for_single_row(
    tmp_path,
):
    """When one needs_confirm row matches multiple requested tokens (e.g. aliases 'a' and 'b'),
    amark_clarification_surfaced must increment clarification_ask_count once and return ALL
    matching tokens both on initial delivery and on in-cooldown retries."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Multi alias fact")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "live_z",
                "clarification_receipt_id": "alias_a",
                "clarification_receipt_ids": ["alias_a", "alias_b"],
                "entity": "master",
                "old_text": "Multi alias fact",
                "new_text": "Multi alias fact new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    first = await pm.amark_clarification_surfaced(
        "Xiaotian", ["alias_a", "alias_b"], count_ask=True, now=t0 + 60.0,
    )
    assert set(first) == {"alias_a", "alias_b"}
    rows_after = await pm.aload_pending_corrections("Xiaotian")
    assert rows_after[0]["clarification_ask_count"] == 1

    # Retry within item cooldown acknowledges all requested tokens without double-counting.
    retry = await pm.amark_clarification_surfaced(
        "Xiaotian", ["alias_a", "alias_b"], count_ask=True, now=t0 + 70.0,
    )
    assert set(retry) == {"alias_a", "alias_b"}
    rows_retry = await pm.aload_pending_corrections("Xiaotian")
    assert rows_retry[0]["clarification_ask_count"] == 1


@pytest.mark.asyncio
async def test_amark_clarification_surfaced_persists_ambiguity_on_alias_matching_row_too(
    tmp_path,
):
    """When receipt token 'x' matches row A's live ID and row B's clarification_receipt_id
    (row B has a distinct live ID 'y'), processing 'x' must persist 'x' into
    ambiguous_clarification_receipt_ids on BOTH A and B so pruning A later does not turn a
    late receipt for 'x' into a unique match that increments B's clarification_ask_count."""
    from config import PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Alias collide A old")
    await _seed_master_fact(pm, "Xiaotian", "Alias collide B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "cross_alias_x",
                "entity": "master",
                "old_text": "Alias collide A old",
                "new_text": "Alias collide A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "distinct_live_y",
                "clarification_receipt_id": "cross_alias_x",
                "entity": "master",
                "old_text": "Alias collide B old",
                "new_text": "Alias collide B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["cross_alias_x"], count_ask=False, now=t0 + 60.0,
    ) == ["cross_alias_x"]
    after_first = await pm.aload_pending_corrections("Xiaotian")
    assert after_first[0]["correction_id"] != "cross_alias_x"
    assert "cross_alias_x" in (after_first[0].get("ambiguous_clarification_receipt_ids") or [])
    assert after_first[1]["correction_id"] == "distinct_live_y"
    assert "cross_alias_x" in (after_first[1].get("ambiguous_clarification_receipt_ids") or [])

    # Prune row A after its underlying fact is removed from persona.
    persona = await pm.aensure_persona("Xiaotian")
    facts = pm._get_section_facts(persona, "master")
    facts[:] = [e for e in facts if e.get("text") != "Alias collide A old"]
    await pm.asave_persona("Xiaotian", persona)
    t_prune = t0 + 60.0 + (PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS + 1) * 3600.0
    assert await pm.aprune_settled_clarifications("Xiaotian", now=t_prune) == 1

    # Late delivery receipt for 'cross_alias_x' must NOT increment surviving row B.
    t_late = t_prune + 10.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["cross_alias_x"], count_ask=True, now=t_late,
    ) == ["cross_alias_x"]
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["old_text"] == "Alias collide B old"
    assert survivors[0]["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_backfill_protects_legacy_id_clarification_row_colliding_with_explicit_id(tmp_path):
    """When needs_confirm row A (correction_id='x'), legacy needs_confirm row B (id='x',
    no correction_id), and normal row N (correction_id='x') coexist, backfill triggered by N
    must also mark B with ambiguous_clarification_receipt_ids=['x'] and rotate B's live ID."""
    from config import PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Normal N old")
    await _seed_master_fact(pm, "Xiaotian", "Clarify A old")
    await _seed_master_fact(pm, "Xiaotian", "Legacy B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "legacy_live_x",
                "entity": "master",
                "old_text": "Normal N old",
                "new_text": "Normal N new",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "legacy_live_x",
                "entity": "master",
                "old_text": "Clarify A old",
                "new_text": "Clarify A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "id": "legacy_live_x",
                "entity": "master",
                "old_text": "Legacy B old",
                "new_text": "Legacy B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, _ = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 2
    row_b = next(r for r in remaining if r["old_text"] == "Legacy B old")
    assert row_b["correction_id"] != "legacy_live_x"
    assert "legacy_live_x" in (row_b.get("ambiguous_clarification_receipt_ids") or [])

    # Even if row A is pruned before the first receipt arrives, late 'legacy_live_x'
    # must stay cooldown-only and NOT increment row B.
    persona = await pm.aensure_persona("Xiaotian")
    facts = pm._get_section_facts(persona, "master")
    facts[:] = [e for e in facts if e.get("text") != "Clarify A old"]
    await pm.asave_persona("Xiaotian", persona)
    t_prune = t0 + (PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS + 1) * 3600.0
    assert await pm.aprune_settled_clarifications("Xiaotian", now=t_prune) == 1

    t_late = t_prune + 10.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["legacy_live_x"], count_ask=True, now=t_late,
    ) == ["legacy_live_x"]
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_amark_clarification_surfaced_write_failure_does_not_confirm_unpersisted_ambiguity(
    tmp_path, monkeypatch,
):
    """When persisting ambiguous receipt rotation/flags fails with OSError, character cooldown
    is still recorded, but the unpersisted token must NOT be confirmed in the return value."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Write fail A")
    await _seed_master_fact(pm, "Xiaotian", "Write fail B")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "oserr_ambig_x",
                "entity": "master",
                "old_text": "Write fail A",
                "new_text": "Write fail A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "oserr_ambig_x",
                "entity": "master",
                "old_text": "Write fail B",
                "new_text": "Write fail B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    async def _fail_write(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _fail_write)
    confirmed = await pm.amark_clarification_surfaced(
        "Xiaotian", ["oserr_ambig_x"], count_ask=False, now=t0 + 60.0,
    )
    assert confirmed == []
    assert pm._read_clarification_cooldown_at("Xiaotian", field="last_pass_at", now=t0 + 60.0) == t0 + 60.0


@pytest.mark.asyncio
async def test_pruning_needs_confirm_row_before_first_receipt_preserves_ambiguity_for_survivor(
    tmp_path,
):
    """If two needs_confirm rows share 'x' and row A is pruned BEFORE any receipt arrives,
    aprune_settled_clarifications must persist 'x' in row B's ambiguous_clarification_receipt_ids
    and rotate row B's live ID so a late delivery receipt for 'x' does not increment B."""
    from config import PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Prune first B old")
    # Row A's old_text is already absent from persona -> row A is settled and prunable.
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "pre_receipt_x",
                "entity": "master",
                "old_text": "Gone A old",
                "new_text": "Gone A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "pre_receipt_x",
                "entity": "master",
                "old_text": "Prune first B old",
                "new_text": "Prune first B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    t_prune = t0 + (PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS + 1) * 3600.0
    assert await pm.aprune_settled_clarifications("Xiaotian", now=t_prune) == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["old_text"] == "Prune first B old"
    assert survivors[0]["correction_id"] != "pre_receipt_x"
    assert "pre_receipt_x" in (survivors[0].get("ambiguous_clarification_receipt_ids") or [])

    # Late delivery receipt for 'pre_receipt_x' must stay cooldown-only.
    t_late = t_prune + 10.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["pre_receipt_x"], count_ask=True, now=t_late,
    ) == ["pre_receipt_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    assert after_late[0]["clarification_ask_count"] == 0


@pytest.mark.asyncio
async def test_reopening_pending_settle_sync_row_protects_same_scope_duplicate_sibling(tmp_path):
    """When fresh positive evidence reopens a pending_settle_sync row and rotates its
    correction_id, any same-scope normal sibling sharing the old ID must be flagged with
    ambiguous_replay_id=True so pre-LLM replay does not drain the unapplied sibling."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Reopen A old",
        applied_correction_id="reopen_settle_x",
        applied_correction_ids=["reopen_settle_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Unapplied B old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "reopen_settle_x",
                "entity": "master",
                "old_text": "Reopen A old",
                "new_text": "Reopen A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_old"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "reopen_settle_x",
                "entity": "master",
                "old_text": "Unapplied B old",
                "new_text": "Unapplied B new",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # Fresh positive confirmation reopens row A and rotates row A's correction_id.
    await pm._aqueue_correction(
        "Xiaotian", "Reopen A old", "Reopen A new", "master",
        new_source="dialogue",
        new_source_id="ev_fresh_2",
    )
    after_reopen = await pm.aload_pending_corrections("Xiaotian")
    row_a = next(r for r in after_reopen if r["old_text"] == "Reopen A old")
    row_b = next(r for r in after_reopen if r["old_text"] == "Unapplied B old")
    assert row_a["correction_id"] != "reopen_settle_x"
    assert row_b["correction_id"] == "reopen_settle_x"
    assert row_b.get("ambiguous_replay_id") is True

    # Running resolve_corrections must arbitrate reopened row A while keeping row B protected.
    llm, calls = _make_counting_llm([{"index": 0, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 1
    assert len(calls) == 1
    assert "Reopen A old" in calls[0]
    assert "Unapplied B old" not in calls[0]
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert rem[0]["old_text"] == "Unapplied B old"
    assert rem[0].get("ambiguous_replay_id") is True


@pytest.mark.asyncio
async def test_manual_resolve_preserves_receipt_ambiguity_for_alias_matching_survivor(tmp_path):
    """When clarification row A (live ID 'x') and clarification row B (live ID 'y',
    clarification_receipt_id='x') coexist and A is manually resolved BEFORE the first receipt
    arrives, aresolve_correction_manual must preserve 'x' in B's ambiguous_clarification_receipt_ids
    so a late delivery receipt for 'x' stays cooldown-only instead of incrementing B."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Manual clr A old")
    await _seed_master_fact(pm, "Xiaotian", "Manual clr B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "manual_clr_x",
                "entity": "master",
                "old_text": "Manual clr A old",
                "new_text": "Manual clr A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "manual_clr_y",
                "clarification_receipt_id": "manual_clr_x",
                "entity": "master",
                "old_text": "Manual clr B old",
                "new_text": "Manual clr B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    res = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old", correction_id="manual_clr_x",
    )
    assert res["remaining_corrections"] == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["correction_id"] == "manual_clr_y"
    assert "manual_clr_x" in (survivors[0].get("ambiguous_clarification_receipt_ids") or [])

    t_late = t0 + 65.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["manual_clr_x"], count_ask=True, now=t_late,
    ) == ["manual_clr_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    assert after_late[0]["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_pruning_pending_settle_sync_preserves_receipt_ambiguity_for_alias_matching_survivor(
    tmp_path,
):
    """Pruning a pending_settle_sync row whose live ID matches a surviving needs_confirm
    row's clarification_receipt_id must mark that token ambiguous on the survivor so a late
    delivery receipt stays cooldown-only instead of incrementing clarification_ask_count."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Settle alias B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "settle_alias_x",
                "entity": "master",
                "old_text": "Settle alias A old",
                "new_text": "Settle alias A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "distinct_b_y",
                "clarification_receipt_id": "settle_alias_x",
                "entity": "master",
                "old_text": "Settle alias B old",
                "new_text": "Settle alias B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    assert await pm.aprune_settled_clarifications("Xiaotian", now=t0 + 120.0) == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["correction_id"] == "distinct_b_y"
    assert "settle_alias_x" in (survivors[0].get("ambiguous_clarification_receipt_ids") or [])

    t_late = t0 + 180.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["settle_alias_x"], count_ask=True, now=t_late,
    ) == ["settle_alias_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    assert after_late[0]["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_pruning_pending_settle_sync_preserves_replay_and_receipt_ambiguity_together(
    tmp_path,
):
    """When a pruned pending_settle_sync row (live ID 'triple_x') coexists with BOTH an
    unapplied same-scope normal sibling ('triple_x') AND a needs_confirm row carrying
    clarification_receipt_id='triple_x', pruning must preserve ambiguous_replay_id on the
    normal sibling AND ambiguous_clarification_receipt_ids on the clarification survivor."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Triple A old",
        applied_correction_id="triple_x",
        applied_correction_ids=["triple_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Triple C unapplied old")
    await _seed_master_fact(pm, "Xiaotian", "Triple B clarify old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "triple_x",
                "entity": "master",
                "old_text": "Triple A old",
                "new_text": "Triple A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "triple_x",
                "entity": "master",
                "old_text": "Triple C unapplied old",
                "new_text": "Triple C unapplied new",
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "triple_b_y",
                "clarification_receipt_id": "triple_x",
                "entity": "master",
                "old_text": "Triple B clarify old",
                "new_text": "Triple B clarify new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    assert await pm.aprune_settled_clarifications("Xiaotian", now=t0 + 120.0) == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 2
    row_c = next(r for r in survivors if r["old_text"] == "Triple C unapplied old")
    row_b = next(r for r in survivors if r["old_text"] == "Triple B clarify old")
    assert row_c.get("ambiguous_replay_id") is True
    assert "triple_x" in (row_b.get("ambiguous_clarification_receipt_ids") or [])

    # Unapplied normal sibling C must NOT be silently drained by pre-LLM replay.
    llm, calls = _make_counting_llm([])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 0
    assert calls == []

    # Late delivery receipt for 'triple_x' must stay cooldown-only and NOT increment B.
    t_late = t0 + 180.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["triple_x"], count_ask=True, now=t_late,
    ) == ["triple_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    row_b_after = next(r for r in after_late if r["old_text"] == "Triple B clarify old")
    assert row_b_after["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_reopening_pending_settle_sync_preserves_receipt_ambiguity_for_alias_sibling(
    tmp_path,
):
    """When fresh evidence reopens a pending_settle_sync row and rotates its live ID, a
    surviving needs_confirm row holding that old ID as clarification_receipt_id must record
    it in ambiguous_clarification_receipt_ids so late receipts stay cooldown-only."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Reopen alias A old")
    await _seed_master_fact(pm, "Xiaotian", "Reopen alias B old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "reopen_alias_x",
                "entity": "master",
                "old_text": "Reopen alias A old",
                "new_text": "Reopen alias A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_old"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "reopen_alias_y",
                "clarification_receipt_id": "reopen_alias_x",
                "entity": "master",
                "old_text": "Reopen alias B old",
                "new_text": "Reopen alias B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    await pm._aqueue_correction(
        "Xiaotian", "Reopen alias A old", "Reopen alias A new", "master",
        new_source="dialogue",
        new_source_id="ev_fresh_2",
    )
    rows = await pm.aload_pending_corrections("Xiaotian")
    row_a = next(r for r in rows if r["old_text"] == "Reopen alias A old")
    row_b = next(r for r in rows if r["old_text"] == "Reopen alias B old")
    assert row_a["correction_id"] != "reopen_alias_x"
    assert "reopen_alias_x" in (row_a.get("ambiguous_clarification_receipt_ids") or [])
    assert "reopen_alias_x" in (row_b.get("ambiguous_clarification_receipt_ids") or [])

    t_late = t0 + 180.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["reopen_alias_x"], count_ask=True, now=t_late,
    ) == ["reopen_alias_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    row_b_after = next(r for r in after_late if r["old_text"] == "Reopen alias B old")
    assert row_b_after["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late


@pytest.mark.asyncio
async def test_pruning_needs_confirm_alias_sibling_preserves_committed_reopened_replay_id(
    tmp_path,
):
    """Pruning a settled needs_confirm row sharing token 'x' (via legacy id or receipt alias)
    with a committed reopened row A must record 'x' in A's ambiguous_clarification_receipt_ids
    WITHOUT rotating A's correction_id, so pre-LLM replay still drains A without calling LLM."""
    from config import PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Reopened committed A new",
        applied_correction_id="keep_replay_x",
        applied_correction_ids=["keep_replay_x"],
    )
    # Row B's old_text is absent from persona so row B is settled and pruned.
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "keep_replay_x",
                "entity": "master",
                "old_text": "Reopened committed A old",
                "new_text": "Reopened committed A new",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "settled_b_y",
                "clarification_receipt_id": "keep_replay_x",
                "entity": "master",
                "old_text": "Settled B gone",
                "new_text": "Settled B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    t_prune = t0 + (PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS + 1) * 3600.0
    assert await pm.aprune_settled_clarifications("Xiaotian", now=t_prune) == 1
    survivors = await pm.aload_pending_corrections("Xiaotian")
    assert len(survivors) == 1
    assert survivors[0]["correction_id"] == "keep_replay_x"
    assert "keep_replay_x" in (survivors[0].get("ambiguous_clarification_receipt_ids") or [])

    # Pre-LLM replay check must match persona's 'keep_replay_x' and drain A without LLM.
    llm, calls = _make_counting_llm([])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1
    assert calls == []
    assert await pm.aload_pending_corrections("Xiaotian") == []


@pytest.mark.asyncio
async def test_backfill_does_not_rotate_committed_reopened_row_when_clarification_sibling_collides(
    tmp_path,
):
    """When committed reopened row A (correction_id='x') coexists with needs_confirm row B
    (legacy id='x') and duplicate queue rows trigger _backfill_ambiguous_correction_ids,
    backfill must rotate B's live ID and mark 'x' ambiguous on both rows WITHOUT rotating
    A's replay correction_id, so pre-LLM replay still drains A without invoking LLM."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Reopened bf A new",
        applied_correction_id="bf_keep_x",
        applied_correction_ids=["bf_keep_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Clarify bf B old")
    await _seed_master_fact(pm, "Xiaotian", "Unrelated dup old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "bf_keep_x",
                "entity": "master",
                "old_text": "Reopened bf A old",
                "new_text": "Reopened bf A new",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "id": "bf_keep_x",
                "entity": "master",
                "old_text": "Clarify bf B old",
                "new_text": "Clarify bf B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "other_dup",
                "entity": "master",
                "old_text": "Unrelated dup old",
                "new_text": "Unrelated dup new 1",
                "created_at": "2026-01-03T00:00:00",
            },
            {
                "correction_id": "other_dup",
                "entity": "master",
                "old_text": "Unrelated dup old",
                "new_text": "Unrelated dup new 2",
                "created_at": "2026-01-04T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, calls = _make_counting_llm([
        {"index": 2, "action": "keep_old"},
        {"index": 3, "action": "keep_old"},
    ])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    # Reopened A drained via pre-LLM replay + 2 unrelated dups resolved via LLM = 3.
    assert resolved == 3
    assert len(calls) == 1
    assert "Reopened bf A old" not in calls[0]

    # Surviving needs_confirm row B rotated away from 'bf_keep_x' and keeps it ambiguous.
    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    row_b = remaining[0]
    assert row_b["old_text"] == "Clarify bf B old"
    assert row_b["correction_id"] != "bf_keep_x"
    assert "bf_keep_x" in (row_b.get("ambiguous_clarification_receipt_ids") or [])

    t_late = t0 + 180.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["bf_keep_x"], count_ask=True, now=t_late,
    ) == ["bf_keep_x"]
    after_late = await pm.aload_pending_corrections("Xiaotian")
    assert after_late[0]["clarification_ask_count"] == 0


@pytest.mark.asyncio
async def test_reopening_second_pending_settle_sync_clears_stale_ambiguous_replay_flag(
    tmp_path,
):
    """When two same-scope pending_settle_sync rows (A and B) and an unapplied normal row C
    share old ID 'x', reopening A flags B and C with ambiguous_replay_id=True; later reopening
    B rotates B to a fresh unique ID and clears B's stale ambiguous_replay_id flag so both A
    and B resolve cleanly while C still holding 'x' stays protected."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Dual settle A old",
        applied_correction_id="dual_settle_x",
        applied_correction_ids=["dual_settle_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Dual settle B old")
    await _seed_master_fact(pm, "Xiaotian", "Dual settle C unapplied")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "dual_settle_x",
                "entity": "master",
                "old_text": "Dual settle A old",
                "new_text": "Dual settle A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_a1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "dual_settle_x",
                "entity": "master",
                "old_text": "Dual settle B old",
                "new_text": "Dual settle B new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_b1"],
                "created_at": "2026-01-02T00:00:00",
            },
            {
                "correction_id": "dual_settle_x",
                "entity": "master",
                "old_text": "Dual settle C unapplied",
                "new_text": "Dual settle C new",
                "created_at": "2026-01-03T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    # First reopen row A -> rotates A and marks B and C ambiguous_replay_id=True.
    await pm._aqueue_correction(
        "Xiaotian", "Dual settle A old", "Dual settle A new", "master",
        new_source="dialogue", new_source_id="ev_a2",
    )
    mid = await pm.aload_pending_corrections("Xiaotian")
    mid_b = next(r for r in mid if r["old_text"] == "Dual settle B old")
    mid_c = next(r for r in mid if r["old_text"] == "Dual settle C unapplied")
    assert mid_b.get("ambiguous_replay_id") is True
    assert mid_c.get("ambiguous_replay_id") is True

    # Next reopen row B -> rotates B to a fresh unique ID and clears B's stale flag;
    # row C still holding 'dual_settle_x' stays protected.
    await pm._aqueue_correction(
        "Xiaotian", "Dual settle B old", "Dual settle B new", "master",
        new_source="dialogue", new_source_id="ev_b2",
    )
    after = await pm.aload_pending_corrections("Xiaotian")
    row_a = next(r for r in after if r["old_text"] == "Dual settle A old")
    row_b = next(r for r in after if r["old_text"] == "Dual settle B old")
    row_c = next(r for r in after if r["old_text"] == "Dual settle C unapplied")
    assert row_a["correction_id"] != "dual_settle_x"
    assert row_b["correction_id"] != "dual_settle_x"
    assert row_b["correction_id"] != row_a["correction_id"]
    assert not row_b.get("ambiguous_replay_id")
    assert row_c["correction_id"] == "dual_settle_x"
    assert row_c.get("ambiguous_replay_id") is True

    # Both A and B arbitrate normally while C remains queued and protected.
    llm, calls = _make_counting_llm([
        {"index": 0, "action": "keep_new"},
        {"index": 1, "action": "keep_new"},
    ])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        resolved = await pm.resolve_corrections("Xiaotian")

    assert resolved == 2
    assert len(calls) == 1
    assert "Dual settle A old" in calls[0]
    assert "Dual settle B old" in calls[0]
    assert "Dual settle C unapplied" not in calls[0]
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert rem[0]["old_text"] == "Dual settle C unapplied"
    assert rem[0].get("ambiguous_replay_id") is True


@pytest.mark.asyncio
async def test_reopening_legacy_id_pending_settle_sync_preserves_receipt_alias_and_sibling_ambiguity(
    tmp_path,
):
    """When a legacy pending_settle_sync row carrying only ``id`` (no ``correction_id``) is
    reopened by fresh evidence and assigned a fresh ``correction_id``, its old ``id`` must be
    preserved as a receipt alias (or ambiguous alias when shared with a legacy ``id`` sibling)
    so late receipts still record character cooldown without incrementing any sibling."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Legacy reopen solo old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "id": "legacy_solo_x",
                "entity": "master",
                "old_text": "Legacy reopen solo old",
                "new_text": "Legacy reopen solo new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    await pm._aqueue_correction(
        "Xiaotian", "Legacy reopen solo old", "Legacy reopen solo new", "master",
        new_source="dialogue", new_source_id="ev_2",
    )
    rows = await pm.aload_pending_corrections("Xiaotian")
    assert len(rows) == 1
    assert rows[0]["correction_id"] != "legacy_solo_x"
    assert rows[0].get("clarification_receipt_id") == "legacy_solo_x"

    t_late = t0 + 180.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["legacy_solo_x"], count_ask=True, now=t_late,
    ) == ["legacy_solo_x"]
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late) == t_late

    # Now test shared legacy ``id`` with a needs_confirm sibling.
    await _seed_master_fact(pm, "Xiaotian", "Legacy reopen shared A old")
    await _seed_master_fact(pm, "Xiaotian", "Legacy reopen shared B old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "id": "legacy_shared_x",
                "entity": "master",
                "old_text": "Legacy reopen shared A old",
                "new_text": "Legacy reopen shared A new",
                "status": "pending_settle_sync",
                "clarification_reopened": True,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "id": "legacy_shared_x",
                "entity": "master",
                "old_text": "Legacy reopen shared B old",
                "new_text": "Legacy reopen shared B new",
                "status": "needs_confirm",
                "clarification_marked_at": t0 + 10.0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    await pm._aqueue_correction(
        "Xiaotian", "Legacy reopen shared A old", "Legacy reopen shared A new", "master",
        new_source="dialogue", new_source_id="ev_2",
    )
    shared_rows = await pm.aload_pending_corrections("Xiaotian")
    row_a = next(r for r in shared_rows if r["old_text"] == "Legacy reopen shared A old")
    row_b = next(r for r in shared_rows if r["old_text"] == "Legacy reopen shared B old")
    assert row_a["correction_id"] != "legacy_shared_x"
    assert row_b["correction_id"] != "legacy_shared_x"
    assert "legacy_shared_x" in (row_a.get("ambiguous_clarification_receipt_ids") or [])
    assert "legacy_shared_x" in (row_b.get("ambiguous_clarification_receipt_ids") or [])

    t_late_shared = t0 + 360.0
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["legacy_shared_x"], count_ask=True, now=t_late_shared,
    ) == ["legacy_shared_x"]
    after_shared = await pm.aload_pending_corrections("Xiaotian")
    row_b_after = next(r for r in after_shared if r["old_text"] == "Legacy reopen shared B old")
    assert row_b_after["clarification_ask_count"] == 0
    assert pm._read_clarification_last_surfaced_at("Xiaotian", now=t_late_shared) == t_late_shared


@pytest.mark.asyncio
async def test_resolve_corrections_skips_backfill_and_precheck_on_persona_read_failure(
    tmp_path, monkeypatch,
):
    """When persona.json is uncached and reading/parsing fails with transient OSError or
    JSONDecodeError, resolve_corrections must NOT treat it as an empty persona, must NOT
    run backfill or rewrite persona_corrections.json, and must leave committed ownership
    intact once persona.json becomes readable again."""
    from memory.persona import corrections as corrections_mod
    from memory.persona import persistence as persistence_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Committed row 1 new",
        applied_correction_id="io_err_dup_x",
        applied_correction_ids=["io_err_dup_x"],
    )
    # Row 0 is in an unrelated section ('neko'), Row 1 is the committed 'master' row.
    # If persona read failure returned an empty persona, backfill would keep 'io_err_dup_x'
    # on Row 0 and mint a new UUID for Row 1 (permanent misattribution).
    initial_rows = [
        {
            "correction_id": "io_err_dup_x",
            "entity": "neko",
            "old_text": "Unapplied neko old",
            "new_text": "Unapplied neko new",
            "created_at": "2026-01-01T00:00:00",
        },
        {
            "correction_id": "io_err_dup_x",
            "entity": "master",
            "old_text": "Committed row 1 old",
            "new_text": "Committed row 1 new",
            "created_at": "2026-01-02T00:00:00",
        },
    ]
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), initial_rows, indent=2, ensure_ascii=False,
    )
    # Evict memory cache so resolve_corrections reads persona.json from disk.
    pm._personas.pop("Xiaotian", None)

    real_read_json = persistence_mod.read_json_async
    real_write_json = corrections_mod.atomic_write_json_async
    queue_write_calls = 0

    async def _spy_write(path, *args, **kwargs):
        nonlocal queue_write_calls
        if str(path).endswith("persona_corrections.json"):
            queue_write_calls += 1
        return await real_write_json(path, *args, **kwargs)

    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", _spy_write)

    async def _fail_oserror(path, *args, **kwargs):
        if str(path).endswith("persona.json"):
            raise OSError("transient sharing violation")
        return await real_read_json(path, *args, **kwargs)

    monkeypatch.setattr(persistence_mod, "read_json_async", _fail_oserror)
    llm, calls = _make_counting_llm([])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 0
    assert calls == []
    assert queue_write_calls == 0
    assert await pm.aload_pending_corrections("Xiaotian") == initial_rows

    # Also verify corrupted/truncated JSON fails closed without rewriting the queue.
    async def _fail_json(path, *args, **kwargs):
        if str(path).endswith("persona.json"):
            raise json.JSONDecodeError("truncated", "{", 1)
        return await real_read_json(path, *args, **kwargs)

    monkeypatch.setattr(persistence_mod, "read_json_async", _fail_json)
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 0
    assert calls == []
    assert queue_write_calls == 0
    assert await pm.aload_pending_corrections("Xiaotian") == initial_rows

    # Also verify invalid UTF-8 bytes (UnicodeDecodeError) return None without rewriting.
    async def _fail_unicode(path, *args, **kwargs):
        if str(path).endswith("persona.json"):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        return await real_read_json(path, *args, **kwargs)

    monkeypatch.setattr(persistence_mod, "read_json_async", _fail_unicode)
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 0
    assert calls == []
    assert queue_write_calls == 0
    assert await pm.aload_pending_corrections("Xiaotian") == initial_rows

    # Once persona.json is readable again, Row 1 keeps 'io_err_dup_x' and drains via
    # pre-LLM replay while Row 0 receives a fresh UUID and goes to the LLM cleanly.
    monkeypatch.setattr(persistence_mod, "read_json_async", real_read_json)
    monkeypatch.setattr(corrections_mod, "atomic_write_json_async", real_write_json)
    llm_ok, calls_ok = _make_counting_llm([{"index": 0, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm_ok):
        assert await pm.resolve_corrections("Xiaotian") == 2
    assert len(calls_ok) == 1
    assert "Unapplied neko old" in calls_ok[0]
    assert "Committed row 1 old" not in calls_ok[0]
    assert await pm.aload_pending_corrections("Xiaotian") == []


@pytest.mark.asyncio
async def test_manual_keep_old_provides_safe_exit_for_ambiguous_rows_while_protecting_siblings(
    tmp_path,
):
    """Mutating manual actions (keep_new/merge/keep_both) must stay 409/LookupError on
    ambiguous rows, while ``keep_old`` (pure dismissal without modifying persona) lets the
    user clear stuck ambiguous rows and marks surviving same-scope siblings with
    ambiguous_replay_id=True so auto-resolve cannot silently drain them."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Committed fact",
        applied_correction_id="stuck_dup_x",
        applied_correction_ids=["stuck_dup_x"],
    )
    rows = [
        {
            "correction_id": "stuck_dup_x",
            "entity": "master",
            "old_text": "Row A old",
            "new_text": "Row A new",
            "created_at": "2026-01-01T00:00:00",
        },
        {
            "correction_id": "stuck_dup_x",
            "entity": "master",
            "old_text": "Row B old",
            "new_text": "Row B new",
            "created_at": "2026-01-02T00:00:00",
        },
    ]
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"), rows, indent=2, ensure_ascii=False,
    )

    # Without content fingerprint, ambiguous cid is still rejected even for keep_old.
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_old", correction_id="stuck_dup_x",
        )
    # With content fingerprint, keep_new is still rejected.
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_new",
            correction_id="stuck_dup_x",
            expected_old_text="Row A old",
            expected_new_text="Row A new",
            expected_entity="master",
        )

    # keep_old with UI fingerprint dismisses Row A without touching persona, and stamps
    # ambiguous_replay_id=True on surviving same-scope sibling Row B.
    res_a = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old",
        correction_id="stuck_dup_x",
        expected_old_text="Row A old",
        expected_new_text="Row A new",
        expected_entity="master",
    )
    assert res_a["remaining_corrections"] == 1
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert rem[0]["old_text"] == "Row B old"
    assert rem[0].get("ambiguous_replay_id") is True
    assert [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")] == [
        "Committed fact",
    ]

    # Auto-resolve must still NOT silently drain surviving Row B.
    llm, calls = _make_counting_llm([])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 0
    assert calls == []

    # Concurrent stale dismissal of already-removed Row A must NOT drop Row B.
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_old",
            correction_id="stuck_dup_x",
            expected_old_text="Row A old",
            expected_new_text="Row A new",
            expected_entity="master",
        )

    # User can then dismiss surviving flagged Row B via keep_old to empty the queue.
    res_b = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old",
        correction_id="stuck_dup_x",
        expected_old_text="Row B old",
        expected_new_text="Row B new",
        expected_entity="master",
    )
    assert res_b["remaining_corrections"] == 0
    assert await pm.aload_pending_corrections("Xiaotian") == []


@pytest.mark.asyncio
async def test_legacy_backfill_reuses_unique_self_owned_id_for_clarification_row(tmp_path):
    """When a legacy needs_confirm row carrying a unique ``id`` collides by legacy tuple
    with a normal legacy sibling (no ``id``), backfill must reuse that row's own ``id``
    as its ``correction_id`` without minting a redundant UUID or receipt alias."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Legacy dup old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "id": "self_owned_legacy_clr_1",
                "entity": "master",
                "old_text": "Legacy dup old",
                "new_text": "Legacy dup new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "entity": "master",
                "old_text": "Legacy dup old",
                "new_text": "Legacy dup new",
                "created_at": "2026-01-01T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, _ = _make_counting_llm([{"index": 1, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["status"] == "needs_confirm"
    assert remaining[0]["correction_id"] == "self_owned_legacy_clr_1"
    assert "clarification_receipt_id" not in remaining[0]


@pytest.mark.asyncio
async def test_llm_failure_pre_applied_drain_propagates_recovery_required_and_warns_on_oserror(
    tmp_path, monkeypatch, caplog,
):
    """After an LLM error on a mixed batch, pre-applied drain must propagate
    LongTermMemoryRecoveryRequired and log non-recovery drain failures at WARNING."""
    import logging
    from memory.long_term_sync import LongTermMemoryRecoveryRequired
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Already applied fact",
        applied_correction_id="pre_done_cid",
        applied_correction_ids=["pre_done_cid"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Pending LLM old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "pre_done_cid",
                "entity": "master",
                "old_text": "Already applied old",
                "new_text": "Already applied fact",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "pending_llm_cid",
                "entity": "master",
                "old_text": "Pending LLM old",
                "new_text": "Pending LLM new",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    failing_llm = MagicMock()
    failing_llm.ainvoke = AsyncMock(side_effect=RuntimeError("llm timeout"))

    # Case 1: LongTermMemoryRecoveryRequired during pre-applied drain must propagate.
    async def _raise_recovery(*_args, **_kwargs):
        raise LongTermMemoryRecoveryRequired()

    monkeypatch.setattr(pm, "_apply_correction_results", _raise_recovery)
    with patch("utils.llm_client.create_chat_llm", return_value=failing_llm):
        with pytest.raises(LongTermMemoryRecoveryRequired):
            await pm.resolve_corrections("Xiaotian")

    # Case 2: OSError during pre-applied drain must log at WARNING level.
    async def _raise_oserror(*_args, **_kwargs):
        raise OSError("disk busy")

    monkeypatch.setattr(pm, "_apply_correction_results", _raise_oserror)
    with caplog.at_level(logging.WARNING, logger="memory.persona"):
        with patch("utils.llm_client.create_chat_llm", return_value=failing_llm):
            assert await pm.resolve_corrections("Xiaotian") == 0
    assert any(
        "pre-applied correction drain skipped after LLM error: OSError" in rec.message
        and rec.levelno == logging.WARNING
        for rec in caplog.records
    )


@pytest.mark.asyncio
async def test_legacy_backfill_does_not_reuse_id_already_stamped_in_persona(tmp_path):
    """If a legacy needs_confirm row carries an ``id`` that is already stamped in persona
    for the same (section, scope), backfill must mint a fresh correction_id and keep the
    old ``id`` only in clarification_receipt_id so reopening later is not falsely drained."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Unrelated stamped fact",
        applied_correction_id="stamped_legacy_clr_1",
        applied_correction_ids=["stamped_legacy_clr_1"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Legacy marked old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "id": "stamped_legacy_clr_1",
                "entity": "master",
                "old_text": "Legacy marked old",
                "new_text": "Legacy marked new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "entity": "master",
                "old_text": "Legacy marked old",
                "new_text": "Legacy marked new",
                "created_at": "2026-01-01T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    llm, _ = _make_counting_llm([{"index": 1, "action": "keep_old"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1

    remaining = await pm.aload_pending_corrections("Xiaotian")
    assert len(remaining) == 1
    assert remaining[0]["correction_id"] != "stamped_legacy_clr_1"
    assert remaining[0].get("clarification_receipt_id") == "stamped_legacy_clr_1"


@pytest.mark.asyncio
async def test_manual_keep_old_rotates_needs_confirm_sibling_sharing_committed_id(tmp_path):
    """Manually dismissing a normal row whose correction_id is already stamped in persona
    must rotate any same-scope needs_confirm sibling sharing that ID to a fresh correction_id
    while preserving the old ID in clarification_receipt_id, so reopening the sibling later
    is arbitrated by the LLM instead of falsely matching the old persona stamp."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Committed normal fact",
        applied_correction_id="manual_shared_clr_x",
        applied_correction_ids=["manual_shared_clr_x"],
    )
    await _seed_master_fact(pm, "Xiaotian", "Clarify sibling old")
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "manual_shared_clr_x",
                "entity": "master",
                "old_text": "Normal A old",
                "new_text": "Normal A new",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "manual_shared_clr_x",
                "entity": "master",
                "old_text": "Clarify sibling old",
                "new_text": "Clarify sibling new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "seen_evidence_tokens": ["ev_1"],
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    res = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old",
        correction_id="manual_shared_clr_x",
        expected_old_text="Normal A old",
        expected_new_text="Normal A new",
        expected_entity="master",
    )
    assert res["remaining_corrections"] == 1
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert rem[0]["status"] == "needs_confirm"
    assert rem[0]["correction_id"] != "manual_shared_clr_x"
    assert rem[0].get("clarification_receipt_id") == "manual_shared_clr_x"

    # In-flight receipt for old ID still increments clarification_ask_count.
    assert await pm.amark_clarification_surfaced(
        "Xiaotian", ["manual_shared_clr_x"], count_ask=True, now=t0 + 60.0,
    ) == ["manual_shared_clr_x"]
    assert (await pm.aload_pending_corrections("Xiaotian"))[0]["clarification_ask_count"] == 1

    # Fresh positive evidence reopens the sibling; next resolve_corrections must call LLM.
    await pm._aqueue_correction(
        "Xiaotian", "Clarify sibling old", "Clarify sibling new", "master",
        new_source="dialogue", new_source_id="ev_2",
    )
    llm, calls = _make_counting_llm([{"index": 0, "action": "keep_new"}])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1
    assert len(calls) == 1
    assert "Clarify sibling old" in calls[0]


@pytest.mark.asyncio
async def test_manual_keep_old_does_not_flag_sibling_when_id_not_committed_in_persona(tmp_path):
    """When two rows share an UNCOMMITTED correction_id (absent from persona) and the user
    dismisses one via keep_old, the surviving sibling must NOT be flagged with
    ambiguous_replay_id=True and must remain resolvable automatically and manually."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Uncommitted sibling old")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "uncommitted_dup_x",
                "entity": "master",
                "old_text": "Row A old",
                "new_text": "Row A new",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "uncommitted_dup_x",
                "entity": "master",
                "old_text": "Uncommitted sibling old",
                "new_text": "Uncommitted sibling new",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    res = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old",
        correction_id="uncommitted_dup_x",
        expected_old_text="Row A old",
        expected_new_text="Row A new",
        expected_entity="master",
    )
    assert res["remaining_corrections"] == 1
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert not rem[0].get("ambiguous_replay_id")

    # Surviving sibling resolves cleanly via manual keep_new without LookupError.
    res_b = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_new", correction_id="uncommitted_dup_x",
    )
    assert res_b["remaining_corrections"] == 0
    texts = [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")]
    assert texts == ["Uncommitted sibling new"]


@pytest.mark.asyncio
async def test_manual_resolve_rejects_stale_fingerprint_on_single_cid_match_after_sibling_removed(
    tmp_path,
):
    """After Row A is dismissed via keep_old from an uncommitted duplicate-ID pair (leaving
    Row B unflagged as the sole holder of that correction_id), a stale request from another
    tab carrying Row A's expected_old_text/expected_new_text must be rejected with LookupError
    instead of modifying Row B."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(pm, "Xiaotian", "Tab B old fact")
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "stale_tab_dup_x",
                "entity": "master",
                "old_text": "Tab A old fact",
                "new_text": "Tab A new fact",
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "stale_tab_dup_x",
                "entity": "master",
                "old_text": "Tab B old fact",
                "new_text": "Tab B new fact",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    assert (
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_old",
            correction_id="stale_tab_dup_x",
            expected_old_text="Tab A old fact",
            expected_new_text="Tab A new fact",
            expected_entity="master",
        )
    )["remaining_corrections"] == 1

    # Stale request from another tab targeting Row A must fail with LookupError (409).
    with pytest.raises(LookupError):
        await pm.aresolve_correction_manual(
            "Xiaotian", 0, "keep_new",
            correction_id="stale_tab_dup_x",
            expected_old_text="Tab A old fact",
            expected_new_text="Tab A new fact",
            expected_entity="master",
        )

    # Row B's fact is untouched and Row B's own valid request still succeeds.
    assert [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")] == [
        "Tab B old fact",
    ]
    res_b = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_new",
        correction_id="stale_tab_dup_x",
        expected_old_text="Tab B old fact",
        expected_new_text="Tab B new fact",
        expected_entity="master",
    )
    assert res_b["remaining_corrections"] == 0
    assert [e["text"] for e in pm._get_section_facts(await pm.aensure_persona("Xiaotian"), "master")] == [
        "Tab B new fact",
    ]


@pytest.mark.asyncio
async def test_manual_keep_old_on_needs_confirm_row_preserves_auto_replay_for_committed_sibling(
    tmp_path,
):
    """Dismissing a ``needs_confirm`` row that shares a committed ID with a normal sibling
    must NOT mark the normal sibling ``ambiguous_replay_id=True`` (the needs_confirm row
    never applied to persona), so the normal sibling still auto-replays with 0 LLM calls."""
    from memory.persona import corrections as corrections_mod

    pm, _ = _install(str(tmp_path))
    await _seed_master_fact(
        pm, "Xiaotian", "Committed normal B new",
        applied_correction_id="clr_keep_normal_x",
        applied_correction_ids=["clr_keep_normal_x"],
    )
    t0 = 1_700_000_000.0
    await corrections_mod.atomic_write_json_async(
        pm._corrections_path("Xiaotian"),
        [
            {
                "correction_id": "clr_keep_normal_x",
                "entity": "master",
                "old_text": "Pending clarify A old",
                "new_text": "Pending clarify A new",
                "status": "needs_confirm",
                "clarification_marked_at": t0,
                "clarification_ask_count": 0,
                "clarification_last_surfaced_at": None,
                "created_at": "2026-01-01T00:00:00",
            },
            {
                "correction_id": "clr_keep_normal_x",
                "entity": "master",
                "old_text": "Committed normal B old",
                "new_text": "Committed normal B new",
                "created_at": "2026-01-02T00:00:00",
            },
        ],
        indent=2,
        ensure_ascii=False,
    )

    res = await pm.aresolve_correction_manual(
        "Xiaotian", 0, "keep_old",
        correction_id="clr_keep_normal_x",
        expected_old_text="Pending clarify A old",
        expected_new_text="Pending clarify A new",
        expected_entity="master",
    )
    assert res["remaining_corrections"] == 1
    rem = await pm.aload_pending_corrections("Xiaotian")
    assert len(rem) == 1
    assert rem[0]["old_text"] == "Committed normal B old"
    assert not rem[0].get("ambiguous_replay_id")

    # Normal sibling B drains cleanly via pre-LLM replay with 0 LLM calls.
    llm, calls = _make_counting_llm([])
    with patch("utils.llm_client.create_chat_llm", return_value=llm):
        assert await pm.resolve_corrections("Xiaotian") == 1
    assert calls == []
    assert await pm.aload_pending_corrections("Xiaotian") == []















