# -*- coding: utf-8 -*-
"""Targeted unit tests for P0 memory refine & scope hardening fixes.

Covers:
1. MemoryRefineEngine & ScopedLiteRefineEngine JSON parsing (robust_json_loads,
   case-insensitive markdown fences, prose wrappers, redacted error logging)
   and applied == 0 failure signaling to stop infinite thinking-LLM retry storms.
2. app/memory_server/refine_loops.py returning applied counts, filtering
   private persona candidates via is_legacy_private_entry, and excluding
   protected reflections.
3. ReflectionEngine.apply_refine_actions & aapply_introspection_actions
   guarding protected reflections under lock without falsely stamping.
4. memory/_reflection/refine.py preserving scope descriptors, speaker
   provenance, and confirmed_at across split/merge (blocking cross-scope leaks).
5. memory/cold_store.py & memory/long_term_sync.py enforcing the three-state
   scope invariant (rejecting subject_id-only and empty-string corrupt rows).
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from memory.embeddings import stamp_embedding_fields
from memory.scopes import (
    MemoryScopeError,
    MemorySubject,
    filter_entries_for_subjects,
    is_legacy_private_entry,
    subject_from_entry,
)


GROUP_A = MemorySubject.group_chat("qq", "111")
GROUP_B = MemorySubject.group_chat("qq", "222")
MODEL_ID = "test-p0-embed-model"


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    cm.aget_character_data = AsyncMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_character_data = MagicMock(return_value=(
        "主人", "小天", {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    ))
    cm.get_model_api_config = MagicMock(return_value={
        "model": "fake-memory",
        "base_url": "http://fake",
        "api_key": "sk-fake",
        "provider_type": None,
    })
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "fake-memory",
        "base_url": "http://fake",
        "api_key": "sk-fake",
        "provider_type": None,
    })
    return cm


def _install_stores(tmpdir: str):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
    with patch("memory.event_log.get_config_manager", return_value=cm), \
         patch("memory.persona.manager.get_config_manager", return_value=cm), \
         patch("memory.facts.get_config_manager", return_value=cm), \
         patch("memory.reflection.manager.get_config_manager", return_value=cm):
        event_log = EventLog()
        fact_store = FactStore()
        pm = PersonaManager(event_log=event_log)
        refl_engine = ReflectionEngine(fact_store=fact_store, persona_manager=pm)
        event_log._config_manager = cm
        fact_store._config_manager = cm
        pm._config_manager = cm
        refl_engine._config_manager = cm
    return cm, pm, refl_engine, fact_store


class _EmbedStub:
    def is_disabled(self):
        return False

    def is_available(self):
        return True

    def model_id(self):
        return MODEL_ID


def _stamp_vec(entry: dict, vec: list[float]) -> dict:
    stamp_embedding_fields(
        entry,
        np.asarray(vec, dtype=np.float32),
        entry.get("text", ""),
        MODEL_ID,
    )
    return entry


# ── 1. JSON parsing & applied == 0 failure signaling ─────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            '```JSON\n[{"action": "discard", "source_id": "r1"}]\n```',
            [{"action": "discard", "source_id": "r1"}],
        ),
        (
            "```json\n[{'action': 'discard', 'source_id': 'r1',}]\n```",
            [{"action": "discard", "source_id": "r1"}],
        ),
        (
            'Here is my decision:\n```JSON\n[{"action": "discard", "source_id": "r1"}]\n```\nAll set.',
            [{"action": "discard", "source_id": "r1"}],
        ),
        (
            'Considering [0] and [1], merge them:\n[{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "merged"}}]\nDone.',
            [{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "merged"}}],
        ),
        (
            "After checking [0] and [1], no changes needed: []",
            [],
        ),
        (
            '[{"action": "modify", "source_id": "r1", "produce": {"text": "uses ```py\\nx=1\\n``` blocks"}}]',
            [{"action": "modify", "source_id": "r1", "produce": {"text": "uses ```py\nx=1\n``` blocks"}}],
        ),
        (
            '```JSON\n[{"action": "discard", "source_id": "r1"}]',
            [{"action": "discard", "source_id": "r1"}],
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "ex"}}]\n```\nFinal:\n```json\n[]\n```',
            [],
        ),
        (
            'Considering [0] and [1], merge them:\n[{"action": "merge", "source_ids": ["r1", "r2"], "absorbed_from_fact_ids": [], "produce": {"text": "merged"}}]\nDone.',
            [{"action": "merge", "source_ids": ["r1", "r2"], "absorbed_from_fact_ids": [], "produce": {"text": "merged"}}],
        ),
        (
            'Ref [0] and [1]:\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"}}]\n```',
            [{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"}}],
        ),
        (
            'Ref [0] and [1]:\n```json\n[]\n```',
            [],
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "ex"}}]\n```\nFinal:\n````json\n[]\n````',
            [],
        ),
        (
            "~~~json\n[]\n~~~",
            [],
        ),
        (
            '````json\n[{"action": "modify", "source_id": "r1", "produce": {"text": "uses ```py\\nx=1\\n``` blocks"}}]\n````',
            [{"action": "modify", "source_id": "r1", "produce": {"text": "uses ```py\nx=1\n``` blocks"}}],
        ),
        (
            "Notes "
            + " ".join("[0]" for _ in range(70))
            + '\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "ok"}}]\n```',
            [{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "ok"}}],
        ),
        (
            'Final answer: [결{"action": "modify", "source_id": "p1", "produce": {"text": "保留"}}]',
            [{"action": "modify", "source_id": "p1", "produce": {"text": "保留"}}],
        ),
    ],
)
def test_parse_refine_json_handles_fences_prose_and_quirks(raw, expected):
    from memory.refine import parse_refine_json

    assert parse_refine_json(raw) == expected


@pytest.mark.parametrize(
    ("rejected_raw", "expected_match"),
    [
        (
            'Example: [{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "ex"}}]\nFinal answer: []',
            "ambiguous",
        ),
        (
            '[{"action": "merge", "source_ids": ["r1", "r2"], "produce": {"text": "ex"}}] Note: return [] when nothing to do.',
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"}}]\n```\nFinal answer: []',
            "ambiguous",
        ),
        (
            'Example: [{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"}}]\n```json\n[]\n```',
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "ex"}}]\n```\n```text\nFinal answer: []\n```',
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "discard", "source_id": "p1"}]\n```\n'
            'Final answer: [결{"action": "modify", "source_id": "p1", "produce": {"text": "保留"}}]',
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "discard", "source_id": "p1"}]\n```\nFinal answer: [ , ]',
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "ex"}}]\n```\n'
            + " ".join("[0]" for _ in range(70))
            + "\nFinal answer: []",
            "ambiguous",
        ),
        (
            'Example:\n```json\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "ex"}}]\n```\n'
            + " ".join("[{broken" for _ in range(65))
            + "\nFinal answer: []",
            "scan budget exhausted",
        ),
        (
            "Notes " + " ".join("[{broken" for _ in range(65)) + " Final answer: []",
            "scan budget exhausted",
        ),
    ],
)
@pytest.mark.asyncio
async def test_parse_refine_json_rejects_ambiguous_prose_action_and_empty_array(
    rejected_raw, expected_match, monkeypatch,
):
    from memory import thinking_llm
    from memory.refine import MemoryRefineEngine, annotate_entry, parse_refine_json

    with pytest.raises(json.JSONDecodeError, match=expected_match):
        parse_refine_json(rejected_raw)

    # End-to-end: _resolve_cluster treats ambiguous/unbounded prose as parse failure and never calls apply_fn.
    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "m", "api_key": "k", "base_url": "https://x",
    })
    with patch("memory.refine.get_embedding_service", return_value=_EmbedStub()):
        engine = MemoryRefineEngine(cm)

    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(SimpleNamespace(content=rejected_raw), None)),
    )
    apply_fn = AsyncMock()
    cluster = [
        annotate_entry({"id": "r1", "text": "one"}, type_="reflection", entity="master"),
        annotate_entry({"id": "r2", "text": "two"}, type_="reflection", entity="master"),
    ]
    ok = await engine._resolve_cluster("master", cluster, "h_ambig", apply_fn)
    assert ok is False
    apply_fn.assert_not_awaited()


def test_parse_refine_json_raises_json_decode_error_on_garbage():
    from memory.refine import parse_refine_json

    with pytest.raises(json.JSONDecodeError):
        parse_refine_json("not json at all SECRET_DATA")


@pytest.mark.asyncio
async def test_refine_engine_zero_applied_for_nonempty_actions_triggers_failure_fn(
    monkeypatch, caplog,
):
    from memory import thinking_llm
    from memory.refine import MemoryRefineEngine, annotate_entry

    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "m", "api_key": "k", "base_url": "https://x",
    })
    with patch("memory.refine.get_embedding_service", return_value=_EmbedStub()):
        engine = MemoryRefineEngine(cm)

    c1 = annotate_entry({"id": "r1", "text": "likes tea"}, type_="reflection", entity="master")
    c2 = annotate_entry({"id": "r2", "text": "drinks tea"}, type_="reflection", entity="master")
    cluster = [c1, c2]
    monkeypatch.setattr(engine, "_compute_clusters", lambda _entries: [cluster])
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(
            SimpleNamespace(content='Sure:\n```JSON\n[{"action": "bogus", "source_id": "r1",}]\n```'),
            None,
        )),
    )

    apply_calls = []
    failure_calls = []

    async def _apply(cl, actions, chash):
        apply_calls.append((cl, actions, chash))
        return 0

    async def _failure(cl, chash):
        failure_calls.append((cl, chash))

    with caplog.at_level(logging.WARNING):
        result = await engine.refine_pass(
            {"master": cluster},
            apply_fn=_apply,
            scope_label="reflection/test",
            failure_fn=_failure,
        )

    assert len(apply_calls) == 1
    assert apply_calls[0][1] == [{"action": "bogus", "source_id": "r1"}]
    assert result["clusters_resolved"] == 0
    assert result["clusters_failed"] == 1
    assert len(failure_calls) == 1
    assert "全部无效" in caplog.text


@pytest.mark.asyncio
async def test_refine_engine_empty_actions_noop_succeeds_without_failure_fn(monkeypatch):
    from memory import thinking_llm
    from memory.refine import MemoryRefineEngine, annotate_entry

    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "m", "api_key": "k", "base_url": "https://x",
    })
    with patch("memory.refine.get_embedding_service", return_value=_EmbedStub()):
        engine = MemoryRefineEngine(cm)

    cluster = [
        annotate_entry({"id": "r1", "text": "likes tea"}, type_="reflection", entity="master"),
        annotate_entry({"id": "r2", "text": "drinks tea"}, type_="reflection", entity="master"),
    ]
    monkeypatch.setattr(engine, "_compute_clusters", lambda _entries: [cluster])
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(SimpleNamespace(content="No changes needed: []"), None)),
    )

    failure_fn = AsyncMock()
    apply_fn = AsyncMock(return_value=0)
    result = await engine.refine_pass(
        {"master": cluster},
        apply_fn=apply_fn,
        scope_label="reflection/test",
        failure_fn=failure_fn,
    )

    assert result["clusters_resolved"] == 1
    assert result["clusters_failed"] == 0
    apply_fn.assert_awaited_once()
    failure_fn.assert_not_awaited()


@pytest.mark.asyncio
async def test_refine_engine_legacy_stub_returning_none_remains_compatible(monkeypatch):
    from memory import thinking_llm
    from memory.refine import MemoryRefineEngine, annotate_entry

    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "m", "api_key": "k", "base_url": "https://x",
    })
    with patch("memory.refine.get_embedding_service", return_value=_EmbedStub()):
        engine = MemoryRefineEngine(cm)

    cluster = [
        annotate_entry({"id": "r1", "text": "likes tea"}, type_="reflection", entity="master"),
        annotate_entry({"id": "r2", "text": "drinks tea"}, type_="reflection", entity="master"),
    ]
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(
            SimpleNamespace(content='[{"action": "discard", "source_id": "r1"}]'),
            None,
        )),
    )

    ok = await engine._resolve_cluster(
        "master", cluster, "h_compat", AsyncMock(return_value=None),
    )
    assert ok is True


@pytest.mark.asyncio
async def test_scoped_refine_parses_prose_fences_and_redacts_json_errors(caplog):
    from memory.scoped_refine import STORE_REFLECTION, ScopedLiteRefineEngine, ScopedRefineBucket

    cm = MagicMock()
    cm.aget_model_api_config = AsyncMock(return_value={
        "model": "fake-summary", "base_url": "http://fake",
        "api_key": "sk-fake", "provider_type": None,
    })
    with patch("memory.scoped_refine.get_embedding_service", return_value=_EmbedStub()):
        engine = ScopedLiteRefineEngine(cm)

    bucket = ScopedRefineBucket(subject=GROUP_A, store=STORE_REFLECTION, entries=[])
    cluster = [
        {"id": "a1", "text": "likes coffee"},
        {"id": "a2", "text": "drinks coffee daily"},
    ]

    # 1) Prose + uppercase ```JSON + trailing comma succeeds
    resp_ok = SimpleNamespace(
        content='Decision:\n```JSON\n[{"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"},}]\n```'
    )
    llm_ok = MagicMock(ainvoke=AsyncMock(return_value=resp_ok), aclose=AsyncMock())
    apply_ok = AsyncMock(return_value=1)
    with patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=llm_ok)):
        ok = await engine._resolve_cluster(bucket, cluster, "h_scoped_ok", apply_ok, None)
    assert ok is True
    assert apply_ok.await_args.args[2] == [
        {"action": "merge", "source_ids": ["a1", "a2"], "produce": {"text": "loves coffee"}},
    ]

    # 2) Malformed output is logged with redacted sha1/len only (no raw text leak)
    secret = "not-json SCOPED_SECRET_MEMORY_TEXT"
    llm_bad = MagicMock(
        ainvoke=AsyncMock(return_value=SimpleNamespace(content=secret)),
        aclose=AsyncMock(),
    )
    with caplog.at_level(logging.WARNING), \
         patch("utils.llm_client.create_chat_llm_async", AsyncMock(return_value=llm_bad)):
        bad = await engine._resolve_cluster(bucket, cluster, "h_scoped_bad", AsyncMock(), None)

    assert bad is False
    assert "SCOPED_SECRET_MEMORY_TEXT" not in caplog.text
    assert "cluster_hash=h_scoped_bad" in caplog.text
    assert "JSONDecodeError" in caplog.text
    assert f"len={len(secret)}" in caplog.text
    assert "sha1=" in caplog.text


# ── 2. refine_loops.py return propagation & candidate filtering ──────


@pytest.mark.asyncio
async def test_persona_refine_loop_bumps_attempts_when_all_actions_rejected(
    tmp_path, monkeypatch,
):
    from app.memory_server import refine_loops, runtime
    from memory import thinking_llm

    cm, pm, refl_engine, fs = _install_stores(str(tmp_path))
    persona = await pm.aensure_persona("小天")
    e1 = _stamp_vec(pm._normalize_entry("主人喜欢咖啡"), [1.0, 0.0, 0.0, 0.0])
    e1["id"] = "p1"
    e2 = _stamp_vec(pm._normalize_entry("主人每天早上喝咖啡"), [0.99, 0.14, 0.0, 0.0])
    e2["id"] = "p2"
    pm._get_section_facts(persona, "master").extend([e1, e2])
    await pm.asave_persona("小天", persona)

    monkeypatch.setattr(runtime, "_config_manager", cm, raising=False)
    monkeypatch.setattr(runtime, "persona_manager", pm, raising=False)
    monkeypatch.setattr(runtime, "reflection_engine", refl_engine, raising=False)
    monkeypatch.setattr(runtime, "fact_store", fs, raising=False)
    monkeypatch.setattr("memory.organizer._gate", None)
    monkeypatch.setattr("memory.refine.get_embedding_service", _EmbedStub)
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(
            SimpleNamespace(content='[{"action": "discard", "source_id": "does_not_exist"}]'),
            None,
        )),
    )

    await refine_loops._run_persona_refine_for_character("小天")

    reloaded = await pm.aensure_persona("小天")
    by_id = {e["id"]: e for e in pm._get_section_facts(reloaded, "master") if isinstance(e, dict)}
    assert by_id["p1"]["refine_attempts"] == 1
    assert by_id["p2"]["refine_attempts"] == 1
    assert by_id["p1"].get("last_refine_cluster_hash") is None
    assert by_id["p2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_reflection_refine_loop_bumps_attempts_when_all_actions_rejected(
    tmp_path, monkeypatch,
):
    from app.memory_server import refine_loops, runtime
    from memory import thinking_llm

    cm, pm, refl_engine, fs = _install_stores(str(tmp_path))
    r1 = _stamp_vec(
        refl_engine._normalize_reflection({
            "id": "r1", "text": "主人喜欢喝绿茶", "entity": "master",
            "status": "pending", "source_fact_ids": ["f1"],
            "created_at": datetime.now().isoformat(),
        }),
        [1.0, 0.0, 0.0, 0.0],
    )
    r2 = _stamp_vec(
        refl_engine._normalize_reflection({
            "id": "r2", "text": "主人每天泡绿茶", "entity": "master",
            "status": "pending", "source_fact_ids": ["f2"],
            "created_at": datetime.now().isoformat(),
        }),
        [0.99, 0.14, 0.0, 0.0],
    )
    await refl_engine.asave_reflections("小天", [r1, r2])

    monkeypatch.setattr(runtime, "_config_manager", cm, raising=False)
    monkeypatch.setattr(runtime, "persona_manager", pm, raising=False)
    monkeypatch.setattr(runtime, "reflection_engine", refl_engine, raising=False)
    monkeypatch.setattr(runtime, "fact_store", fs, raising=False)
    monkeypatch.setattr("memory.organizer._gate", None)
    monkeypatch.setattr("memory.refine.get_embedding_service", _EmbedStub)
    monkeypatch.setattr(
        thinking_llm,
        "ainvoke_thinking",
        AsyncMock(return_value=(
            SimpleNamespace(content='[{"action": "discard", "source_id": "nonexistent"}]'),
            None,
        )),
    )

    attempts = await refine_loops._run_reflection_refine_for_character("小天")
    assert attempts == 1

    reloaded = await refl_engine.aload_reflections("小天")
    by_id = {r["id"]: r for r in reloaded}
    assert by_id["r1"]["refine_attempts"] == 1
    assert by_id["r2"]["refine_attempts"] == 1
    assert by_id["r1"].get("last_refine_cluster_hash") is None
    assert by_id["r2"].get("last_refine_cluster_hash") is None


@pytest.mark.asyncio
async def test_persona_refine_loop_excludes_scoped_and_partial_scope_rows(
    tmp_path, monkeypatch,
):
    from app.memory_server import refine_loops, runtime
    from memory.refine import MemoryRefineEngine

    cm, pm, refl_engine, fs = _install_stores(str(tmp_path))
    persona = await pm.aensure_persona("小天")
    pm._get_section_facts(persona, "master").extend([
        {"id": "p_priv", "text": "private entry"},
        {"id": "p_scoped", "text": "scoped entry", **GROUP_A.as_entry_fields()},
        {"id": "p_subid_only", "text": "corrupt entry", "subject_id": "qq:111"},
        {"id": "p_empty_scope", "text": "corrupt empty scope", "scope": ""},
    ])
    await pm.asave_persona("小天", persona)

    monkeypatch.setattr(runtime, "_config_manager", cm, raising=False)
    monkeypatch.setattr(runtime, "persona_manager", pm, raising=False)
    monkeypatch.setattr("memory.organizer._gate", None)

    captured = []

    async def _capture(self, candidates_by_entity, **_kwargs):
        captured.append(candidates_by_entity)
        return {
            "clusters_seen": 0, "clusters_skipped": 0,
            "clusters_resolved": 0, "clusters_failed": 0,
        }

    monkeypatch.setattr(MemoryRefineEngine, "__init__", lambda self, _cm: None)
    monkeypatch.setattr(MemoryRefineEngine, "refine_pass", _capture)

    await refine_loops._run_persona_refine_for_character("小天")

    assert len(captured) == 1
    assert [e["id"] for e in captured[0]["master"]] == ["p_priv"]


@pytest.mark.asyncio
async def test_reflection_refine_loop_skips_protected_reflections(tmp_path, monkeypatch):
    from app.memory_server import refine_loops, runtime
    from memory.refine import MemoryRefineEngine

    cm, pm, refl_engine, fs = _install_stores(str(tmp_path))
    await refl_engine.asave_reflections("小天", [
        refl_engine._normalize_reflection({
            "id": "r_ok", "text": "normal reflection", "entity": "master",
            "status": "pending", "source_fact_ids": ["f1"],
            "created_at": datetime.now().isoformat(),
        }),
        refl_engine._normalize_reflection({
            "id": "r_prot", "text": "protected reflection", "entity": "master",
            "status": "confirmed", "protected": True, "source_fact_ids": ["f2"],
            "created_at": datetime.now().isoformat(),
            "confirmed_at": datetime.now().isoformat(),
        }),
    ])

    monkeypatch.setattr(runtime, "_config_manager", cm, raising=False)
    monkeypatch.setattr(runtime, "reflection_engine", refl_engine, raising=False)
    monkeypatch.setattr(runtime, "fact_store", fs, raising=False)
    monkeypatch.setattr("memory.organizer._gate", None)

    captured = []

    async def _capture(self, candidates_by_entity, **_kwargs):
        captured.append(candidates_by_entity)
        return {
            "clusters_seen": 0, "clusters_skipped": 0,
            "clusters_resolved": 0, "clusters_failed": 0,
        }

    monkeypatch.setattr(MemoryRefineEngine, "__init__", lambda self, _cm: None)
    monkeypatch.setattr(MemoryRefineEngine, "refine_pass", _capture)

    await refine_loops._run_reflection_refine_for_character("小天")

    assert len(captured) == 1
    assert [r["id"] for r in captured[0]["master"]] == ["r_ok"]


# ── 3. ReflectionEngine apply-lock protected guards ──────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "actions",
    [
        [{"action": "split", "source_id": "r_prot", "produce": [{"text": "a"}, {"text": "b"}]}],
        [{"action": "merge", "source_ids": ["r1", "r_prot"], "produce": {"text": "merged"}}],
        [{"action": "merge", "source_ids": ["r1", "r2", "r_prot"], "produce": {"text": "merged 3"}}],
        [{"action": "modify", "source_id": "r_prot", "produce": {"text": "rewritten"}, "reason": "x"}],
        [{"action": "discard", "source_id": "r_prot", "reason": "noise"}],
    ],
)
async def test_reflection_apply_refine_rejects_protected_without_stamping(tmp_path, actions):
    from memory.refine import annotate_entry

    _, _, refl_engine, _ = _install_stores(str(tmp_path))
    now_iso = datetime.now().isoformat()
    r1 = refl_engine._normalize_reflection({
        "id": "r1", "text": "one", "entity": "master",
        "status": "pending", "source_fact_ids": ["f1"], "created_at": now_iso,
    })
    r2 = refl_engine._normalize_reflection({
        "id": "r2", "text": "two", "entity": "master",
        "status": "pending", "source_fact_ids": ["f2"], "created_at": now_iso,
    })
    r_prot = refl_engine._normalize_reflection({
        "id": "r_prot", "text": "do not touch", "entity": "master",
        "status": "confirmed", "protected": True, "source_fact_ids": ["f3"],
        "created_at": now_iso, "confirmed_at": now_iso,
    })
    await refl_engine.asave_reflections("小天", [r1, r2, r_prot])

    cluster = [
        annotate_entry(r, type_="reflection", entity="master")
        for r in (r1, r2, r_prot)
    ]
    applied = await refl_engine.apply_refine_actions(
        "小天", "master", cluster, actions, "h_prot",
    )
    assert applied == 0

    reloaded = {r["id"]: r for r in await refl_engine.aload_reflections("小天")}
    assert set(reloaded) == {"r1", "r2", "r_prot"}
    assert reloaded["r_prot"]["text"] == "do not touch"
    for row in reloaded.values():
        assert row.get("last_refine_cluster_hash") is None
        assert row.get("last_refine_at") is None


@pytest.mark.asyncio
async def test_reflection_introspection_apply_skips_protected_target(tmp_path):
    from memory.introspection import ACTION_SUPPRESS

    _, _, refl_engine, _ = _install_stores(str(tmp_path))
    r_prot = refl_engine._normalize_reflection({
        "id": "r_prot", "text": "protected line", "entity": "master",
        "status": "confirmed", "protected": True, "source_fact_ids": ["f1"],
        "created_at": datetime.now().isoformat(),
        "confirmed_at": datetime.now().isoformat(),
    })
    await refl_engine.asave_reflections("小天", [r_prot])

    res = await refl_engine.aapply_introspection_actions("小天", [{
        "action": ACTION_SUPPRESS,
        "targets": [("r_prot", "protected line")],
        "entity": "master",
        "reason": "test",
    }])
    assert res == {"applied": 0, "stale": 1}


# ── 4. Scoped reflection split/merge preserves scope, provenance, confirmed_at ──


def test_build_split_reflection_preserves_scope_provenance_and_confirmed_at():
    from memory._reflection.refine import build_split_reflection

    now = datetime(2026, 6, 15, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}
    src = {
        "id": "r_scoped",
        "text": "Alice likes coffee and tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-05-01T10:00:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f1"],
        "observed_days": ["2026-05-01"],
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.85,
        "speaker_entity_id": "ent_alice",
        **GROUP_A.as_entry_fields(),
    }

    piece = build_split_reflection(
        src, {"text": "Alice likes coffee"}, "master", now, split_count=2, **kwargs,
    )
    assert subject_from_entry(piece) == GROUP_A
    assert is_legacy_private_entry(piece) is False
    assert filter_entries_for_subjects([piece], None) == []
    assert filter_entries_for_subjects([piece], [GROUP_A]) == [piece]
    assert piece["speaker_id"] == "qq:1001"
    assert piece["speaker_label"] == "Alice"
    assert piece["speaker_trust"] == pytest.approx(0.85)
    assert piece["speaker_entity_id"] == "ent_alice"
    assert piece["confirmed_at"] == "2026-05-01T10:00:00"
    assert piece["auto_confirmed"] is True

    # Missing confirmed_at on a confirmed source falls back to now.isoformat().
    src_no_ts = {k: v for k, v in src.items() if k != "confirmed_at"}
    piece_now = build_split_reflection(
        src_no_ts, {"text": "Alice likes tea"}, "master", now, split_count=2, **kwargs,
    )
    assert piece_now["confirmed_at"] == now.isoformat()

    # Partial corrupt scope stays fail-closed (never becomes legacy_private).
    partial_src = {
        "id": "r_partial", "text": "x and y", "status": "pending",
        "subject_id": "qq:111",
    }
    partial_piece = build_split_reflection(
        partial_src, {"text": "x"}, "master", now, split_count=2, **kwargs,
    )
    assert partial_piece.get("subject_id") == "qq:111"
    assert is_legacy_private_entry(partial_piece) is False

    # Unhashable corrupt scope value (e.g. list) survives split without TypeError.
    unhashable_src = {
        "id": "r_unhashable", "text": "x and y", "status": "pending",
        "subject_id": [],
    }
    unhashable_piece = build_split_reflection(
        unhashable_src, {"text": "x"}, "master", now, split_count=2, **kwargs,
    )
    assert unhashable_piece.get("subject_id") == []
    assert is_legacy_private_entry(unhashable_piece) is False

    # Label/trust-only source without speaker_id still retains label & trust.
    label_only_src = {
        "id": "r_label_only", "text": "x and y", "status": "confirmed",
        "speaker_label": "Bob", "speaker_trust": 0.6,
        **GROUP_A.as_entry_fields(),
    }
    label_piece = build_split_reflection(
        label_only_src, {"text": "x"}, "master", now, split_count=2, **kwargs,
    )
    assert label_piece["speaker_label"] == "Bob"
    assert label_piece["speaker_trust"] == pytest.approx(0.6)


def test_build_merge_reflection_preserves_scope_provenance_confirmed_at_and_blocks_cross_scope():
    from memory._reflection.refine import build_merge_reflection

    now = datetime(2026, 6, 15, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}
    s1 = {
        "id": "r1",
        "text": "Alice likes coffee",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-05-01T10:00:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f1"],
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.9,
        **GROUP_A.as_entry_fields(),
    }
    s2 = {
        "id": "r2",
        "text": "Alice drinks espresso",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-05-10T10:00:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f2"],
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.7,
        **GROUP_A.as_entry_fields(),
    }

    merged = build_merge_reflection(
        [s1, s2], [], {"text": "Alice loves espresso coffee"}, "master", now, **kwargs,
    )
    assert subject_from_entry(merged) == GROUP_A
    assert is_legacy_private_entry(merged) is False
    assert filter_entries_for_subjects([merged], None) == []
    assert merged["speaker_id"] == "qq:1001"
    assert merged["speaker_label"] == "Alice"
    assert merged["speaker_trust"] == pytest.approx(0.7)
    assert merged["confirmed_at"] == "2026-05-01T10:00:00"
    assert merged["auto_confirmed"] is True

    # Different speakers in the same scope fold to speaker_provenance_mixed.
    s_other_speaker = {
        **s2, "speaker_id": "qq:2002", "speaker_label": "Bob", "speaker_trust": 0.5,
    }
    merged_mixed = build_merge_reflection(
        [s1, s_other_speaker], [], {"text": "coffee habit"}, "master", now, **kwargs,
    )
    assert subject_from_entry(merged_mixed) == GROUP_A
    assert merged_mixed.get("speaker_provenance_mixed") is True

    # Cross-scope merge (group A + group B or group A + private) raises MemoryScopeError.
    s_group_b = {**s2, **GROUP_B.as_entry_fields()}
    s_private = {k: v for k, v in s2.items() if k not in ("subject_kind", "subject_id", "scope")}
    with pytest.raises(MemoryScopeError):
        build_merge_reflection([s1, s_group_b], [], {"text": "leak"}, "master", now, **kwargs)
    with pytest.raises(MemoryScopeError):
        build_merge_reflection([s1, s_private], [], {"text": "leak"}, "master", now, **kwargs)
    # Distinct unhashable corrupt descriptors raise MemoryScopeError (not TypeError).
    corrupt_a = {"id": "c1", "text": "a", "status": "pending", "subject_id": []}
    corrupt_b = {"id": "c2", "text": "b", "status": "pending", "subject_id": ["x"]}
    with pytest.raises(MemoryScopeError):
        build_merge_reflection([corrupt_a, corrupt_b], [], {"text": "leak"}, "master", now, **kwargs)


def test_build_merge_reflection_confirmed_at_chronological_and_auto_confirmed_rules():
    from memory._reflection.refine import build_merge_reflection

    now = datetime(2026, 6, 15, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}

    # Mixed timezone confirmed_at: +02:00 at 11:00 is 09:00 UTC (chronologically earlier
    # than 10:00Z despite sorting later lexicographically).
    src_utc = {
        "id": "r_utc",
        "text": "user likes tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-04-01T10:00:00Z",
        "auto_confirmed": True,
        "source_fact_ids": ["f1"],
    }
    src_plus2 = {
        "id": "r_plus2",
        "text": "user drinks green tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-04-01T11:00:00+02:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f2"],
    }
    merged_all_auto = build_merge_reflection(
        [src_utc, src_plus2], [], {"text": "user loves green tea"}, "master", now, **kwargs,
    )
    assert merged_all_auto["confirmed_at"] == "2026-04-01T11:00:00+02:00"
    assert merged_all_auto["auto_confirmed"] is True

    # User-confirmed + auto-confirmed must NOT downgrade the merge to auto_confirmed.
    src_user_confirmed = {
        "id": "r_user",
        "text": "user likes tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-04-01T10:00:00Z",
        "source_fact_ids": ["f1"],
    }
    merged_mixed_confirm = build_merge_reflection(
        [src_user_confirmed, src_plus2], [], {"text": "user loves tea"}, "master", now, **kwargs,
    )
    assert merged_mixed_confirm["confirmed_at"] == "2026-04-01T11:00:00+02:00"
    assert "auto_confirmed" not in merged_mixed_confirm

    # Auto-confirmed + pending: all confirmed sources are auto-confirmed -> keeps auto_confirmed=True.
    src_pending = {
        "id": "r_pending",
        "text": "user drinks oolong",
        "entity": "master",
        "status": "pending",
        "source_fact_ids": ["f3"],
    }
    merged_auto_plus_pending = build_merge_reflection(
        [src_plus2, src_pending], [], {"text": "user drinks tea"}, "master", now, **kwargs,
    )
    assert merged_auto_plus_pending["auto_confirmed"] is True


def test_build_merge_reflection_confirmed_at_ignores_non_confirmed_and_logs_unparseable(caplog):
    from memory._reflection import refine as refine_mod
    from memory._reflection.refine import build_merge_reflection

    assert refine_mod.logger.name.startswith("N.E.K.O.Memory.")

    now = datetime(2026, 6, 15, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}

    # A non-confirmed (e.g. retracted/pending) source carrying an older stale
    # confirmed_at must NOT pull the merged confirmed_at earlier.
    src_confirmed = {
        "id": "r_conf",
        "text": "user likes green tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-04-01T11:00:00+02:00",
        "source_fact_ids": ["f1"],
    }
    src_retracted_stale = {
        "id": "r_retracted",
        "text": "user drank black tea",
        "entity": "master",
        "status": "pending",
        "confirmed_at": "2025-01-01T00:00:00Z",
        "source_fact_ids": ["f2"],
    }
    merged = build_merge_reflection(
        [src_confirmed, src_retracted_stale],
        [],
        {"text": "user likes tea"},
        "master",
        now,
        **kwargs,
    )
    assert merged["confirmed_at"] == "2026-04-01T11:00:00+02:00"

    # Mixed parseable and unparseable confirmed_at across confirmed sources:
    # picks the parseable one and emits a debug log under N.E.K.O.Memory.
    src_bad_ts = {
        "id": "r_bad_ts",
        "text": "user enjoys tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "not-a-timestamp",
        "source_fact_ids": ["f3"],
    }
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=refine_mod.logger.name):
        merged_mixed = build_merge_reflection(
            [src_confirmed, src_bad_ts],
            [],
            {"text": "user loves tea"},
            "master",
            now,
            **kwargs,
        )
    assert merged_mixed["confirmed_at"] == "2026-04-01T11:00:00+02:00"
    assert any(
        "unparseable confirmed_at" in rec.message and "r_bad_ts" in rec.message
        for rec in caplog.records
    )

    # All-unparseable confirmed_at falls back to now.isoformat() so downstream
    # promotion Pass 2 never stalls on a corrupt timestamp, and logs debug.
    src_bad_ts_2 = {
        "id": "r_bad_ts_2",
        "text": "user brews tea",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "aaa-invalid",
        "source_fact_ids": ["f4"],
    }
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=refine_mod.logger.name):
        merged_all_bad = build_merge_reflection(
            [src_bad_ts, src_bad_ts_2],
            [],
            {"text": "user drinks tea"},
            "master",
            now,
            **kwargs,
        )
    assert merged_all_bad["confirmed_at"] == now.isoformat()
    assert sum("unparseable confirmed_at" in rec.message for rec in caplog.records) == 2


@pytest.mark.asyncio
async def test_reflection_apply_refine_scoped_split_and_merge_never_leak_to_private(tmp_path):
    from memory.refine import annotate_entry

    _, _, refl_engine, _ = _install_stores(str(tmp_path))
    r1 = refl_engine._normalize_reflection({
        "id": "r_sc_1", "text": "group coffee and tea", "entity": "master",
        "status": "confirmed", "confirmed_at": "2026-05-01T08:00:00",
        "auto_confirmed": True, "source_fact_ids": ["f1"],
        "created_at": "2026-05-01T08:00:00",
        "speaker_id": "qq:1001", "speaker_label": "Alice", "speaker_trust": 0.8,
        **GROUP_A.as_entry_fields(),
    })
    r2 = refl_engine._normalize_reflection({
        "id": "r_sc_2", "text": "group tea daily", "entity": "master",
        "status": "confirmed", "confirmed_at": "2026-05-02T08:00:00",
        "auto_confirmed": True, "source_fact_ids": ["f2"],
        "created_at": "2026-05-02T08:00:00",
        "speaker_id": "qq:1001", "speaker_label": "Alice", "speaker_trust": 0.8,
        **GROUP_A.as_entry_fields(),
    })
    r_other = refl_engine._normalize_reflection({
        "id": "r_other_group", "text": "other group note", "entity": "master",
        "status": "confirmed", "confirmed_at": "2026-05-03T08:00:00",
        "source_fact_ids": ["f3"], "created_at": "2026-05-03T08:00:00",
        **GROUP_B.as_entry_fields(),
    })
    await refl_engine.asave_reflections("小天", [r1, r2, r_other])

    # Split r1 -> both pieces must stay in GROUP_A and stay invisible to private chat.
    cluster = [annotate_entry(r1, type_="reflection", entity="master")]
    applied = await refl_engine.apply_refine_actions(
        "小天", "master", cluster,
        [{"action": "split", "source_id": "r_sc_1", "produce": [{"text": "pA"}, {"text": "pB"}]}],
        "h_sc_split",
    )
    assert applied == 1
    all_refls = await refl_engine.aload_reflections("小天")
    assert filter_entries_for_subjects(all_refls, None) == []
    split_pieces = [r for r in all_refls if r["text"] in ("pA", "pB")]
    assert len(split_pieces) == 2
    for piece in split_pieces:
        assert subject_from_entry(piece) == GROUP_A
        assert piece["speaker_id"] == "qq:1001"
        assert piece["confirmed_at"] == "2026-05-01T08:00:00"

    # Cross-scope merge attempt inside apply_refine_actions is rejected cleanly (applied == 0).
    cross_cluster = [
        annotate_entry(r2, type_="reflection", entity="master"),
        annotate_entry(r_other, type_="reflection", entity="master"),
    ]
    cross_applied = await refl_engine.apply_refine_actions(
        "小天", "master", cross_cluster,
        [{"action": "merge", "source_ids": ["r_sc_2", "r_other_group"], "produce": {"text": "bad"}}],
        "h_sc_cross",
    )
    assert cross_applied == 0
    after_cross = await refl_engine.aload_reflections("小天")
    after_cross_by_id = {r["id"]: r for r in after_cross}
    assert after_cross_by_id["r_sc_2"]["text"] == "group tea daily"
    assert subject_from_entry(after_cross_by_id["r_sc_2"]) == GROUP_A
    assert after_cross_by_id["r_sc_2"].get("last_refine_cluster_hash") is None
    assert after_cross_by_id["r_other_group"]["text"] == "other group note"
    assert subject_from_entry(after_cross_by_id["r_other_group"]) == GROUP_B
    assert after_cross_by_id["r_other_group"].get("last_refine_cluster_hash") is None
    assert all(r.get("text") != "bad" for r in after_cross)


def test_build_merge_reflection_folds_absorbed_facts_provenance_and_scope():
    from memory._reflection.refine import build_merge_reflection

    now = datetime(2026, 6, 15, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}
    s1 = {
        "id": "r1",
        "text": "Alice likes coffee",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-05-01T10:00:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f1"],
        "counted_fact_ids": ["f1"],
        "fact_source_counts": {"user": 1, "ai": 0},
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.9,
        "speaker_entity_id": "ent_alice",
        **GROUP_A.as_entry_fields(),
    }
    s2 = {
        "id": "r2",
        "text": "Alice drinks espresso",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-05-02T10:00:00",
        "auto_confirmed": True,
        "source_fact_ids": ["f2"],
        "counted_fact_ids": ["f2"],
        "fact_source_counts": {"user": 1, "ai": 0},
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.8,
        "speaker_entity_id": "ent_alice",
        **GROUP_A.as_entry_fields(),
    }

    # 1) Absorbing a same-scope fact from a different speaker marks mixed and omits single-speaker keys.
    bob_fact = {
        "id": "f_bob",
        "text": "Bob said Alice prefers dark roast",
        "speaker_id": "qq:2002",
        "speaker_label": "Bob",
        "speaker_trust": 0.4,
        **GROUP_A.as_entry_fields(),
    }
    merged_mixed = build_merge_reflection(
        [s1, s2], ["f_bob"], {"text": "Alice prefers dark roast espresso"},
        "master", now, absorbed_facts=[bob_fact], **kwargs,
    )
    assert subject_from_entry(merged_mixed) == GROUP_A
    assert merged_mixed.get("speaker_provenance_mixed") is True
    for key in ("speaker_id", "speaker_trust", "speaker_label", "speaker_entity_id"):
        assert key not in merged_mixed
    assert merged_mixed["fact_source_counts"] == {"user": 3, "ai": 0}

    # 2) Absorbing a same-speaker lower-trust fact keeps speaker_id and lowers trust to min.
    alice_low_fact = {
        "id": "f_alice_low",
        "text": "Alice drinks cold brew",
        "speaker_id": "qq:1001",
        "speaker_label": "Alice",
        "speaker_trust": 0.55,
        "speaker_entity_id": "ent_alice",
        **GROUP_A.as_entry_fields(),
    }
    merged_same = build_merge_reflection(
        [s1, s2], ["f_alice_low"], {"text": "Alice drinks cold brew and espresso"},
        "master", now, absorbed_facts=[alice_low_fact], **kwargs,
    )
    assert subject_from_entry(merged_same) == GROUP_A
    assert merged_same.get("speaker_provenance_mixed") is not True
    assert merged_same["speaker_id"] == "qq:1001"
    assert merged_same["speaker_label"] == "Alice"
    assert merged_same["speaker_trust"] == pytest.approx(0.55)
    assert merged_same["speaker_entity_id"] == "ent_alice"

    # 3) Absorbing an already-counted fact does NOT double-count fact_source_counts,
    #    yet still participates in provenance folding.
    already_counted_bob_fact = {
        "id": "f1",
        "text": "already counted fact from another speaker",
        "speaker_id": "qq:2002",
        "speaker_label": "Bob",
        "speaker_trust": 0.3,
        **GROUP_A.as_entry_fields(),
    }
    merged_no_double = build_merge_reflection(
        [s1, s2], ["f1"], {"text": "merged without double count"},
        "master", now, absorbed_facts=[already_counted_bob_fact], **kwargs,
    )
    assert merged_no_double["fact_source_counts"] == {"user": 2, "ai": 0}
    assert merged_no_double.get("speaker_provenance_mixed") is True
    assert "speaker_id" not in merged_no_double
    assert "speaker_trust" not in merged_no_double

    # 4) Absorbing a fact from another scope (or legacy private) raises MemoryScopeError.
    group_b_fact = {
        "id": "f_other_scope",
        "text": "fact from group B",
        "speaker_id": "qq:1001",
        "speaker_trust": 0.8,
        **GROUP_B.as_entry_fields(),
    }
    private_fact = {"id": "f_private", "text": "legacy private fact"}
    with pytest.raises(MemoryScopeError):
        build_merge_reflection(
            [s1, s2], ["f_other_scope"], {"text": "cross scope"},
            "master", now, absorbed_facts=[group_b_fact], **kwargs,
        )
    with pytest.raises(MemoryScopeError):
        build_merge_reflection(
            [s1, s2], ["f_private"], {"text": "cross scope private"},
            "master", now, absorbed_facts=[private_fact], **kwargs,
        )


@pytest.mark.asyncio
async def test_reflection_apply_refine_merge_and_modify_fold_absorbed_fact_provenance_and_scope(
    tmp_path,
):
    from memory.refine import annotate_entry

    _, _, refl_engine, _ = _install_stores(str(tmp_path))

    def _scoped_refl(rid: str, text: str, counted: list[str]) -> dict:
        return refl_engine._normalize_reflection({
            "id": rid,
            "text": text,
            "entity": "master",
            "status": "confirmed",
            "confirmed_at": "2026-05-01T08:00:00",
            "auto_confirmed": True,
            "source_fact_ids": list(counted),
            "counted_fact_ids": list(counted),
            "fact_source_counts": {"user": len(counted), "ai": 0},
            "created_at": "2026-05-01T08:00:00",
            "speaker_id": "qq:1001",
            "speaker_label": "Alice",
            "speaker_trust": 0.9,
            "speaker_entity_id": "ent_alice",
            **GROUP_A.as_entry_fields(),
        })

    r1 = _scoped_refl("r_m1", "Alice likes coffee", ["f_existing"])
    r2 = _scoped_refl("r_m2", "Alice drinks latte", ["f_m2"])
    r3 = _scoped_refl("r_mod_mixed", "Alice enjoys matcha", ["f_mod_existing"])
    r4 = _scoped_refl("r_mod_same", "Alice enjoys oolong", ["f_mod_same"])
    r5 = _scoped_refl("r_cross_guard", "Alice enjoys jazz", ["f_cross"])
    await refl_engine.asave_reflections("小天", [r1, r2, r3, r4, r5])

    # Fact already counted on r1, plus a new different-speaker fact in GROUP_A.
    f_existing_bob = annotate_entry(
        {
            "id": "f_existing",
            "text": "already counted fact",
            "speaker_id": "qq:2002",
            "speaker_label": "Bob",
            "speaker_trust": 0.4,
            **GROUP_A.as_entry_fields(),
        },
        type_="fact",
        entity="master",
    )
    f_bob_new = annotate_entry(
        {
            "id": "f_bob_new",
            "text": "Bob confirmed matcha preference",
            "speaker_id": "qq:2002",
            "speaker_label": "Bob",
            "speaker_trust": 0.35,
            **GROUP_A.as_entry_fields(),
        },
        type_="fact",
        entity="master",
    )
    f_alice_low = annotate_entry(
        {
            "id": "f_alice_low",
            "text": "Alice confirmed oolong",
            "speaker_id": "qq:1001",
            "speaker_label": "Alice",
            "speaker_trust": 0.5,
            "speaker_entity_id": "ent_alice",
            **GROUP_A.as_entry_fields(),
        },
        type_="fact",
        entity="master",
    )
    f_group_b = annotate_entry(
        {
            "id": "f_group_b",
            "text": "Group B secret fact",
            "speaker_id": "qq:1001",
            "speaker_label": "Alice",
            "speaker_trust": 0.9,
            **GROUP_B.as_entry_fields(),
        },
        type_="fact",
        entity="master",
    )

    cluster = [
        annotate_entry(r, type_="reflection", entity="master")
        for r in (r1, r2, r3, r4, r5)
    ] + [f_existing_bob, f_bob_new, f_alice_low, f_group_b]

    # 1) Cross-scope merge and cross-scope modify are rejected cleanly without mutating targets.
    cross_actions = [
        {
            "action": "merge",
            "source_ids": ["r_m1", "r_m2"],
            "absorbed_from_fact_ids": ["f_group_b"],
            "produce": {"text": "should be rejected"},
        },
        {
            "action": "modify",
            "source_id": "r_cross_guard",
            "absorbed_from_fact_ids": ["f_group_b"],
            "produce": {"text": "should not mutate"},
            "reason": "cross_scope",
        },
    ]
    assert await refl_engine.apply_refine_actions(
        "小天", "master", cluster, cross_actions, "h_cross_facts",
    ) == 0
    after_cross = {r["id"]: r for r in await refl_engine.aload_reflections("小天")}
    assert after_cross["r_cross_guard"]["text"] == "Alice enjoys jazz"
    assert after_cross["r_cross_guard"]["speaker_id"] == "qq:1001"
    assert after_cross["r_cross_guard"]["speaker_trust"] == pytest.approx(0.9)
    assert not after_cross["r_cross_guard"].get("modification_history")
    assert after_cross["r_cross_guard"].get("last_refine_cluster_hash") is None

    # 2) Same-scope merge & modify fold absorbed-fact provenance and avoid double-counting.
    valid_actions = [
        {
            "action": "merge",
            "source_ids": ["r_m1", "r_m2"],
            "absorbed_from_fact_ids": ["f_existing", "f_bob_new"],
            "produce": {"text": "merged coffee latte"},
        },
        {
            "action": "modify",
            "source_id": "r_mod_mixed",
            "absorbed_from_fact_ids": ["f_bob_new"],
            "produce": {"text": "Alice enjoys matcha (updated)"},
            "reason": "absorbed bob fact",
        },
        {
            "action": "modify",
            "source_id": "r_mod_same",
            "absorbed_from_fact_ids": ["f_alice_low"],
            "produce": {"text": "Alice enjoys oolong (updated)"},
            "reason": "absorbed alice low trust fact",
        },
    ]
    assert await refl_engine.apply_refine_actions(
        "小天", "master", cluster, valid_actions, "h_fold_facts",
    ) == 3

    reloaded = await refl_engine.aload_reflections("小天")
    by_text = {r["text"]: r for r in reloaded}

    merged = by_text["merged coffee latte"]
    assert subject_from_entry(merged) == GROUP_A
    assert merged.get("speaker_provenance_mixed") is True
    for key in ("speaker_id", "speaker_trust", "speaker_label", "speaker_entity_id"):
        assert key not in merged
    # f_existing was already counted on r1; only f_bob_new adds +1 (1 + 1 + 1 = 3).
    assert merged["fact_source_counts"] == {"user": 3, "ai": 0}
    assert sorted(merged["counted_fact_ids"]) == ["f_bob_new", "f_existing", "f_m2"]

    mod_mixed = by_text["Alice enjoys matcha (updated)"]
    assert subject_from_entry(mod_mixed) == GROUP_A
    assert mod_mixed.get("speaker_provenance_mixed") is True
    for key in ("speaker_id", "speaker_trust", "speaker_label", "speaker_entity_id"):
        assert key not in mod_mixed
    assert mod_mixed["fact_source_counts"] == {"user": 2, "ai": 0}

    mod_same = by_text["Alice enjoys oolong (updated)"]
    assert subject_from_entry(mod_same) == GROUP_A
    assert mod_same.get("speaker_provenance_mixed") is not True
    assert mod_same["speaker_id"] == "qq:1001"
    assert mod_same["speaker_label"] == "Alice"
    assert mod_same["speaker_trust"] == pytest.approx(0.5)
    assert mod_same["speaker_entity_id"] == "ent_alice"
    assert mod_same["fact_source_counts"] == {"user": 2, "ai": 0}


def test_split_and_merge_preserve_source_facts_oldest_at_and_retirement_cutoff(tmp_path):
    from memory._reflection.refine import build_merge_reflection, build_split_reflection
    from memory.introspection import PERMANENT_SUPPRESSION_KEY, build_permanent_suppression

    now = datetime(2026, 11, 10, 12, 0, 0)
    kwargs = {"id_factory": lambda text: f"ref_{text}", "normalizer": lambda e: e}
    s_new_1 = {
        "id": "r1",
        "text": "主人住在北京",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-11-05T10:00:00",
        "source_fact_ids": ["f1"],
        "source_facts_oldest_at": "2026-11-05T09:00:00",
    }
    s_new_2 = {
        "id": "r2",
        "text": "主人最近在北京生活",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-11-06T10:00:00",
        "source_fact_ids": ["f2"],
        "source_facts_oldest_at": "2026-11-03T08:00:00",
    }
    s_unknown = {
        "id": "r3",
        "text": "主人之前去过北京",
        "entity": "master",
        "status": "confirmed",
        "confirmed_at": "2026-11-06T10:00:00",
        "source_fact_ids": ["f3"],
    }

    # 1) Split preserves valid source_facts_oldest_at and omits when absent/malformed.
    split_known = build_split_reflection(
        s_new_1, {"text": "主人住在北京"}, "master", now, split_count=2, **kwargs,
    )
    assert split_known["source_facts_oldest_at"] == "2026-11-05T09:00:00"

    split_unknown = build_split_reflection(
        s_unknown, {"text": "主人去过北京"}, "master", now, split_count=2, **kwargs,
    )
    assert split_unknown.get("source_facts_oldest_at") is None

    # 2) Merge takes earliest timestamp when all sources (and absorbed facts) are known.
    merged_known = build_merge_reflection(
        [s_new_1, s_new_2], [], {"text": "主人住在北京"}, "master", now, **kwargs,
    )
    assert merged_known["source_facts_oldest_at"] == "2026-11-03T08:00:00"

    merged_with_known_fact = build_merge_reflection(
        [s_new_1, s_new_2],
        ["f_abs"],
        {"text": "主人住在北京"},
        "master",
        now,
        absorbed_facts=[{"id": "f_abs", "text": "x", "created_at": "2026-11-02T07:00:00"}],
        **kwargs,
    )
    assert merged_with_known_fact["source_facts_oldest_at"] == "2026-11-02T07:00:00"

    # 3) Merge stays unknown (None/absent) if any source or absorbed fact lacks a parseable timestamp.
    merged_missing_src = build_merge_reflection(
        [s_new_1, s_unknown], [], {"text": "主人住在北京"}, "master", now, **kwargs,
    )
    assert merged_missing_src.get("source_facts_oldest_at") is None

    merged_missing_fact_dict = build_merge_reflection(
        [s_new_1, s_new_2], ["f_unfetched"], {"text": "主人住在北京"}, "master", now, **kwargs,
    )
    assert merged_missing_fact_dict.get("source_facts_oldest_at") is None

    merged_undated_fact = build_merge_reflection(
        [s_new_1, s_new_2],
        ["f_undated"],
        {"text": "主人住在北京"},
        "master",
        now,
        absorbed_facts=[{"id": "f_undated", "text": "no date"}],
        **kwargs,
    )
    assert merged_undated_fact.get("source_facts_oldest_at") is None

    # 4) retired_persona_hides does NOT falsely hide a post-retirement merged reflection,
    #    while an unknown-age merge stays conservatively hidden.
    _, pm, _, _ = _install_stores(str(tmp_path))
    persona = {
        "master": {
            "facts": [
                {
                    "id": "p_stale",
                    "text": "主人住在北京",
                    PERMANENT_SUPPRESSION_KEY: build_permanent_suppression(
                        "moved away", "2026-11-01T00:00:00", issue="stale",
                    ),
                },
            ],
        },
    }
    hides = pm.retired_persona_hides(persona)
    assert hides(merged_known) is False
    assert hides(merged_with_known_fact) is False
    assert hides(split_known) is False
    assert hides(merged_missing_src) is True
    assert hides(merged_missing_fact_dict) is True
    assert hides(merged_undated_fact) is True


@pytest.mark.asyncio
async def test_reflection_introspection_apply_counts_mixed_scope_merge_as_stale_and_saves_others(
    tmp_path,
):
    from memory.introspection import (
        ACTION_MERGE,
        ACTION_REWRITE,
        is_permanently_suppressed,
    )

    _, _, refl_engine, _ = _install_stores(str(tmp_path))
    now_iso = datetime.now().isoformat()
    r_priv = refl_engine._normalize_reflection({
        "id": "r_priv", "text": "private line", "entity": "master",
        "status": "confirmed", "source_fact_ids": ["f1"],
        "created_at": now_iso, "confirmed_at": now_iso,
    })
    # Simulates a mid-flight scope change on a target during a private review.
    r_scoped = refl_engine._normalize_reflection({
        "id": "r_scoped", "text": "scoped line", "entity": "master",
        "status": "confirmed", "source_fact_ids": ["f2"],
        "created_at": now_iso, "confirmed_at": now_iso,
        **GROUP_A.as_entry_fields(),
    })
    r_valid = refl_engine._normalize_reflection({
        "id": "r_valid", "text": "valid rewrite target", "entity": "master",
        "status": "confirmed", "source_fact_ids": ["f3"],
        "created_at": now_iso, "confirmed_at": now_iso,
    })
    await refl_engine.asave_reflections("小天", [r_priv, r_scoped, r_valid])

    res = await refl_engine.aapply_introspection_actions("小天", [
        {
            "action": ACTION_MERGE,
            "targets": [("r_priv", "private line"), ("r_scoped", "scoped line")],
            "entity": "master",
            "text": "should not merge across scopes",
            "reason": "duplicate",
        },
        {
            "action": ACTION_REWRITE,
            "targets": [("r_valid", "valid rewrite target")],
            "entity": "master",
            "text": "rewritten valid line",
            "reason": "tighten wording",
        },
    ])
    assert res == {"applied": 1, "stale": 1}

    reloaded = await refl_engine.aload_reflections("小天")
    by_id = {r["id"]: r for r in reloaded}
    assert set(by_id) == {"r_priv", "r_scoped", "r_valid"}
    assert is_permanently_suppressed(by_id["r_priv"]) is False
    assert is_permanently_suppressed(by_id["r_scoped"]) is False
    assert by_id["r_priv"]["text"] == "private line"
    assert by_id["r_scoped"]["text"] == "scoped line"
    assert by_id["r_valid"]["text"] == "rewritten valid line"


# ── 5. Three-state scope invariant in cold_store & long_term_sync ────


def test_cold_store_rejects_subject_id_only_corrupt_rows(tmp_path):
    from memory import cold_store
    from memory.archive_shards import append_to_shard_sync

    assert cold_store._private({"id": "p_ok", "text": "private"}) is True
    assert cold_store._private({"id": "p_subid", "subject_id": "qq:111"}) is False
    assert cold_store._private({"id": "p_empty_scope", "scope": ""}) is False
    assert cold_store._private({"id": "p_scoped", **GROUP_A.as_entry_fields()}) is False

    char_dir = tmp_path / "小天"
    append_to_shard_sync(
        cold_store.cold_dir(str(char_dir), "persona"),
        [
            {"id": "p_priv", "text": "private archived", "entity_key": "master"},
            # Corrupt subject_id-only row without entity_key must NOT be treated
            # as private (neither returned in private_keys nor breaking sync_stubs).
            {"id": "p_corrupt", "text": "corrupt scoped archived", "subject_id": "qq:111"},
        ],
    )

    assert cold_store.private_keys(str(char_dir), "persona") == {("master", "p_priv")}
    stubs = cold_store.sync_stubs(str(char_dir))
    assert any(s["id"] == "p_priv" for s in stubs["persona"])


def test_long_term_sync_rejects_subject_id_only_corrupt_rows_and_keeps_bare_strings():
    from memory import long_term_sync

    # Legacy bare strings remain private; corrupt subject_id-only / empty-scope rows do not.
    assert long_term_sync.private("legacy bare string") is True
    assert long_term_sync.private({"id": "f_priv", "text": "private"}) is True
    assert long_term_sync.private({"id": "f_subid", "subject_id": "qq:111"}) is False
    assert long_term_sync.private({"id": "f_empty_scope", "scope": ""}) is False
    assert long_term_sync.private({"id": "f_scoped", **GROUP_A.as_entry_fields()}) is False

    now_iso = "2026-06-01T10:00:00"
    completed_at = int(datetime(2026, 6, 2, 10, 0, 0).timestamp() * 1000)
    views = {
        "persona": {
            "master": {
                "facts": [
                    "legacy bare string",
                    {"id": "p_priv", "text": "private persona", "created_at": now_iso},
                    {"id": "p_corrupt", "text": "corrupt persona", "subject_id": "qq:111", "created_at": now_iso},
                ],
            },
        },
        "facts": [
            {"id": "f_priv", "entity": "master", "text": "private fact", "created_at": now_iso},
            {"id": "f_corrupt", "entity": "master", "text": "corrupt fact", "subject_id": "qq:111", "created_at": now_iso},
        ],
        "archive": [],
        "reflections": [
            {
                "id": "r_priv", "entity": "master", "text": "private refl",
                "status": "confirmed", "created_at": now_iso, "confirmed_at": now_iso,
            },
            {
                "id": "r_corrupt", "entity": "master", "text": "corrupt refl",
                "status": "confirmed", "subject_id": "qq:111",
                "created_at": now_iso, "confirmed_at": now_iso,
            },
        ],
        "sync": {},
        "coldStubs": {},
        "coldShardNames": [],
    }

    exported = long_term_sync.export_document(views, completed_at)
    exported_ids = {entry["id"] for entry in exported["entries"]}
    assert "p_priv" in exported_ids
    assert "f_priv" in exported_ids
    assert "r_priv" in exported_ids
    assert "p_corrupt" not in exported_ids
    assert "f_corrupt" not in exported_ids
    assert "r_corrupt" not in exported_ids

    # Importing an empty snapshot keeps local corrupt/scoped rows untouched
    # (never treats them as private rows to wipe).
    empty_doc = long_term_sync.export_document(
        {
            "persona": {}, "facts": [], "archive": [], "reflections": [],
            "sync": {}, "coldStubs": {}, "coldShardNames": [],
        },
        completed_at,
    )
    imported = long_term_sync.import_document(empty_doc, views)
    assert [r["id"] for r in imported["persona"]["master"]["facts"] if isinstance(r, dict)] == ["p_corrupt"]
    assert [r["id"] for r in imported["facts"]] == ["f_corrupt"]
    assert [r["id"] for r in imported["reflections"]] == ["r_corrupt"]
