# -*- coding: utf-8 -*-
"""Unit tests for Memory Browser Phase 1: analytics imprint, 6-axis diagnostics, and manual corrections."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory.analytics.imprint import abuild_memory_overview, build_memory_overview
from memory.analytics.imprint_note import agenerate_imprint_note
from memory.event_log import EventLog
from memory.facts import FactStore
from memory.persona import PersonaManager
from memory.reflection import ReflectionEngine
from memory.user_directives import UserDirectivesManager


class _FakeConfigManager:
    def __init__(self, root: Path):
        self.memory_dir = root / "memory"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self.app_docs_dir = root

    async def aget_model_api_config(self, tier: str) -> dict:
        return {
            "model": f"fake-{tier}-model",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-test",
            "provider_type": "openai",
        }


def _seed_timeindex(db_path: Path, timestamps: list[str]) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            "CREATE TABLE time_indexed_original (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, role TEXT, content TEXT)"
        )
        for ts in timestamps:
            conn.execute(
                "INSERT INTO time_indexed_original (timestamp, role, content) VALUES (?, ?, ?)",
                (ts, "human", "hello"),
            )
        conn.commit()
    finally:
        conn.close()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


@pytest.mark.asyncio
async def test_overview_builds_imprint_and_6axis_diagnostics(tmp_path: Path):
    cm = _FakeConfigManager(tmp_path)
    char_name = "小猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    now = datetime(2026, 6, 20, 12, 0, 0)
    ten_days_ago = (now - timedelta(days=10)).isoformat()
    eight_days_ago = (now - timedelta(days=8)).isoformat()

    _seed_timeindex(
        char_dir / "time_indexed.db",
        [(now - timedelta(days=14)).isoformat(), now.isoformat()],
    )

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "card_001",
                        "text": "出厂角色卡：喜欢和主人聊天",
                        "source": "character_card",
                        "protected": True,
                    },
                    {
                        "id": "prom_001",
                        "text": "主人最近改喝燕麦拿铁，不再喝美式",
                        "source": "reflection",
                        "source_id": "ref_001",
                        "created_at": ten_days_ago,
                        "reinforcement": 2.2,
                        "user_fact_reinforce_count": 2,
                        "version_history": [
                            {
                                "text": "主人每天早上喝冰美式",
                                "replaced_at": ten_days_ago,
                                "reason": "correction",
                            }
                        ],
                    },
                    {
                        "id": "prom_002",
                        "text": "主人最近改喝燕麦拿铁，不再喝美式了",
                        "source": "reflection",
                        "created_at": ten_days_ago,
                        "embedding": "!!!corrupt_base64!!!",
                        "suppress": True,
                    },
                ]
            },
            "relationship": {
                "facts": [
                    {
                        "id": "rel_001",
                        "text": "我们约定每周五晚上一起看一部电影",
                        "source": "manual",
                        "created_at": ten_days_ago,
                    }
                ]
            },
            "neko": {
                "facts": [
                    {
                        "id": "neko_001",
                        "text": "学会了在主人加班后先递一杯热茶安慰",
                        "source": "reflection",
                        "source_id": "ref_002",
                        "created_at": ten_days_ago,
                    }
                ]
            },
        },
    )

    _write_json(
        char_dir / "persona_corrections.json",
        [
            {
                "entity": "master",
                "old_text": "主人住在东京",
                "new_text": "主人搬去了大阪",
                "queued_at": ten_days_ago,
            }
        ],
    )

    _write_json(
        char_dir / "reflections.json",
        [
            {
                "id": "ref_pending_old",
                "entity": "master",
                "text": "主人周末常常睡到中午才起",
                "status": "pending",
                "relation_type": "habit",
                "created_at": eight_days_ago,
                "source_fact_ids": ["missing_fact_999"],
                "disputation": 1.5,
            },
            {
                "id": "ref_milestone",
                "entity": "relationship",
                "text": "一起通宵打通了双人成行",
                "status": "confirmed",
                "relation_type": "milestone",
                "created_at": ten_days_ago,
                "source_fact_ids": ["fact_001"],
            },
        ],
    )

    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "fact_001",
                "entity": "relationship",
                "text": "一起通宵通关了双人成行",
                "importance": 9,
                "created_at": ten_days_ago,
                "absorbed": False,
            }
        ],
    )

    with patch("memory.analytics.imprint.get_config_manager", return_value=cm):
        overview = await abuild_memory_overview(char_name, memory_dir=cm.memory_dir, now=now)

    stats = overview["imprint"]["stats"]
    assert stats["companion_days"] == 15
    assert stats["total_messages"] == 2
    assert stats["imprint_persona_count"] == 4
    assert stats["character_card_count"] == 1
    assert stats["facts_total"] == 1
    assert stats["pending_attention_count"] >= 2

    # Evolution & milestones populated
    assert len(overview["imprint"]["evolution"]) == 1
    assert overview["imprint"]["evolution"][0]["previous_text"] == "主人每天早上喝冰美式"
    assert len(overview["imprint"]["milestones"]) >= 1

    # 6 health dimensions present with expected technical findings
    dims = {d["key"]: d for d in overview["health"]["dimensions"]}
    assert set(dims.keys()) == {
        "consistency",
        "redundancy",
        "embedding",
        "structure",
        "pipeline",
        "freshness",
    }
    cons_codes = {f["code"] for f in dims["consistency"]["findings"]}
    assert "N1" in cons_codes
    assert "B1" in cons_codes

    emb_codes = {f["code"] for f in dims["embedding"]["findings"]}
    assert "E3" in emb_codes

    struct_codes = {f["code"] for f in dims["structure"]["findings"]}
    assert "D4" in struct_codes
    assert "D2" in struct_codes

    pipe_codes = {f["code"] for f in dims["pipeline"]["findings"]}
    assert "F3" in pipe_codes

    red_codes = {f["code"] for f in dims["redundancy"]["findings"]}
    assert "A1" in red_codes
    assert len(overview["memories"]["near_duplicates"]) >= 1


@pytest.mark.asyncio
async def test_manual_persona_reflection_fact_and_directive_mutations(tmp_path: Path):
    cm = _FakeConfigManager(tmp_path)
    char_name = "测试猫娘"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "card_1",
                        "text": "角色卡受保护条目",
                        "source": "character_card",
                        "protected": True,
                    },
                    {
                        "id": "prom_1",
                        "text": "主人喜欢黑咖啡",
                        "source": "reflection",
                        "embedding": "stale_vec",
                        "embedding_text_hash": "oldhash",
                    },
                ]
            }
        },
    )
    _write_json(
        char_dir / "persona_corrections.json",
        [
            {
                "entity": "master",
                "old_text": "主人喜欢喝拿铁",
                "new_text": "主人改喝乌龙茶了",
            }
        ],
    )
    _write_json(
        char_dir / "reflections.json",
        [
            {
                "id": "ref_1",
                "entity": "master",
                "text": "主人晚上喜欢散步",
                "status": "pending",
                "created_at": datetime.now().isoformat(),
            }
        ],
    )
    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "fact_1",
                "entity": "master",
                "text": "今天去了公园",
                "importance": 6,
                "created_at": datetime.now().isoformat(),
            }
        ],
    )

    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.persistence.assert_cloudsave_writable"),
        patch("memory.persona.corrections.assert_cloudsave_writable"),
        patch("memory.reflection.manager.get_config_manager", return_value=cm),
        patch("memory.reflection.evidence_flow.assert_cloudsave_writable"),
        patch("memory.reflection.persistence.assert_cloudsave_writable"),
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
        patch("memory.user_directives.get_config_manager", return_value=cm),
    ):
        ev_log = EventLog()
        pm = PersonaManager(event_log=ev_log)
        pm._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        re_eng = ReflectionEngine(fact_store=fs, persona_manager=pm, event_log=ev_log)
        re_eng._config_manager = cm

        # 1. Protected entry cannot be edited
        with pytest.raises(PermissionError):
            await pm.aedit_persona_entry(char_name, "master", "card_1", "非法修改")

        # 2. Edit persona pushes version_history & clears embedding cache
        edited = await pm.aedit_persona_entry(char_name, "master", "prom_1", "主人喜欢喝拿铁")
        assert edited is not None
        assert edited["text"] == "主人喜欢喝拿铁"
        assert not edited.get("embedding")
        assert len(edited["version_history"]) == 1
        assert edited["version_history"][0]["text"] == "主人喜欢黑咖啡"

        # 3. Toggle user_pinned & suppress flags
        flagged = await pm.aset_persona_flags(
            char_name, "master", "prom_1", user_pinned=True, suppress=True,
        )
        assert flagged["user_pinned"] is True
        assert flagged["suppress"] is True

        # 4. Restore historical version
        restored = await pm.arestore_persona_version(char_name, "master", "prom_1", 0)
        assert restored["text"] == "主人喜欢黑咖啡"
        assert len(restored["version_history"]) == 2

        # 5. Resolve pending correction manually
        res_corr = await pm.aresolve_correction_manual(
            char_name, 0, "merge", merged_text="主人以前喝拿铁，现在改喝乌龙茶",
        )
        assert res_corr["remaining_corrections"] == 0

        # 6. Review reflection: confirm + forget
        rev = await re_eng.amanual_review_reflection(
            char_name, "ref_1", "confirm", edited_text="主人晚饭后常去散步",
        )
        assert rev["status"] == "confirmed"
        assert rev["text"] == "主人晚饭后常去散步"
        forgot = await re_eng.amanual_review_reflection(char_name, "ref_1", "forget")
        assert forgot["archived"] is True

        # 7. Edit & archive fact
        edited_fact = await fs.aedit_fact_manual(char_name, "fact_1", "今天去了植物园")
        assert edited_fact["text"] == "今天去了植物园"
        assert await fs.aarchive_fact_manual(char_name, "fact_1") is True
        assert await fs.aload_facts(char_name) == []

        # 8. User directives add & remove
        dm = UserDirectivesManager()
        created = await dm.arecord(
            char_name, locale="zh", kind="ban_topic", term="加班", source="manual",
        )
        assert created["term"] == "加班"
        assert len(await dm.aget_active(char_name)) == 1
        assert await dm.aremove(char_name, "加班") is True
        assert await dm.aget_active(char_name) == []


@pytest.mark.asyncio
async def test_generate_imprint_note_caches_and_obeys_llm_rules(tmp_path: Path):
    cm = _FakeConfigManager(tmp_path)
    char_name = "小猫"
    (cm.memory_dir / char_name).mkdir(parents=True, exist_ok=True)

    fake_resp = MagicMock()
    fake_resp.content = json.dumps(
        {
            "summary": "这些天里，你们一起留下了温暖的对话足迹。",
            "commentary": "你总是很细腻地分享日常里的微小瞬间。",
            "blessing": "愿往后的日子继续温暖相伴。",
        },
        ensure_ascii=False,
    )
    fake_llm = MagicMock()
    fake_llm.ainvoke = AsyncMock(return_value=fake_resp)
    fake_llm.aclose = AsyncMock()

    create_mock = AsyncMock(return_value=fake_llm)

    with (
        patch("memory.analytics.imprint_note.assert_cloudsave_writable"),
        patch("memory.analytics.imprint_note.create_chat_llm_async", create_mock),
        patch("memory.analytics.imprint.get_config_manager", return_value=cm),
    ):
        note = await agenerate_imprint_note(char_name, language="zh-CN", config_manager=cm)

    # Verify LLM contract: no temperature, explicit timeout + max_completion_tokens
    _, kwargs = create_mock.call_args
    assert "temperature" not in kwargs
    assert kwargs["max_completion_tokens"] > 0
    assert kwargs["timeout"] > 0
    assert note["summary"]
    assert note["blessing"]

    # Subsequent overview reads the cached note without calling LLM
    overview = build_memory_overview(char_name, memory_dir=cm.memory_dir)
    cached = overview["imprint"]["warm_summary"]["cached_note"]
    assert cached is not None
    assert cached["summary"] == note["summary"]


@pytest.mark.asyncio
async def test_star_map_coldstart_ready_weekly_cache_and_related(tmp_path: Path):
    import base64
    import numpy as np

    from memory.analytics.star_map import (
        abuild_star_map,
        afind_related_memories,
        alabel_star_map_clusters,
    )

    cm = _FakeConfigManager(tmp_path)
    char_name = "星图猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    def _encode_vec(vals: list[float]) -> str:
        arr = np.asarray(vals, dtype=np.float16)
        return base64.b64encode(arr.tobytes()).decode("ascii")

    # 1. Cold start (< 15 embedded entries)
    _write_json(
        char_dir / "facts.json",
        [
            {"id": "f0", "entity": "master", "text": "早上喝拿铁", "embedding": _encode_vec([1.0, 0.0, 0.0, 0.0])},
            {"id": "f1", "entity": "master", "text": "晚上喝乌龙茶", "embedding": _encode_vec([0.9, 0.1, 0.0, 0.0])},
        ],
    )
    cold = await abuild_star_map(char_name, memory_dir=cm.memory_dir)
    assert cold["ready"] is False
    assert cold["embedded_count"] == 2
    assert cold["points"] == []

    # 2. Seed 16 embedded memories in 2 clear clusters
    facts = []
    for i in range(8):
        facts.append({
            "id": f"coffee_{i}",
            "entity": "master",
            "text": f"咖啡偏好记录 {i}：喜欢燕麦拿铁和手冲",
            "importance": 7,
            "embedding": _encode_vec([1.0, 0.05 * i, 0.0, 0.0]),
        })
    for i in range(8):
        facts.append({
            "id": f"movie_{i}",
            "entity": "relationship",
            "text": f"电影夜记录 {i}：周五一起看治愈生活电影",
            "importance": 8,
            "embedding": _encode_vec([0.0, 0.0, 1.0, 0.05 * i]),
        })
    _write_json(char_dir / "facts.json", facts)

    ready_map = await abuild_star_map(char_name, memory_dir=cm.memory_dir)
    assert ready_map["ready"] is True
    assert len(ready_map["points"]) == 16
    assert len(ready_map["clusters"]) >= 2

    # 3. Manual theme labeling obeys LLM contract + persists cache
    fake_resp = MagicMock()
    fake_resp.content = json.dumps(
        {
            "0": {"title": "咖啡日常", "motif": "cat-teacup"},
            "1": {"title": "周五电影夜", "motif": "none"},
        },
        ensure_ascii=False,
    )
    fake_llm = MagicMock()
    fake_llm.ainvoke = AsyncMock(return_value=fake_resp)
    fake_llm.aclose = AsyncMock()
    create_mock = AsyncMock(return_value=fake_llm)

    now = datetime(2026, 6, 20, 12, 0, 0)
    with (
        patch("memory.analytics.star_map.assert_cloudsave_writable"),
        patch("memory.analytics.star_map.create_chat_llm_async", create_mock),
    ):
        labeled = await alabel_star_map_clusters(
            char_name, language="zh-CN", config_manager=cm, force=True, now=now,
        )
        assert labeled["skipped"] is False
        assert labeled["labels"] == {"0": "咖啡日常", "1": "周五电影夜"}
        assert [c["motif"] for c in labeled["star_map"]["clusters"]] == ["cat-teacup", None]
        _, kwargs = create_mock.call_args
        assert "temperature" not in kwargs
        assert kwargs["max_completion_tokens"] > 0
        assert kwargs["timeout"] > 0

        # Weekly background call (force=False) skips when corpus unchanged
        skipped = await alabel_star_map_clusters(
            char_name, language="zh-CN", config_manager=cm, force=False, now=now + timedelta(days=1),
        )
        assert skipped["skipped"] is True
        assert skipped["reason"] == "corpus_unchanged"
        assert create_mock.call_count == 1

    # 4. Related memories lookup returns neighbor memories
    related = await afind_related_memories(
        char_name,
        kind="fact",
        entry_id="coffee_0",
        text="咖啡偏好记录 0：喜欢燕麦拿铁和手冲",
        top_k=3,
        memory_dir=cm.memory_dir,
    )
    assert len(related) == 3
    assert all(r["id"].startswith("coffee_") and r["id"] != "coffee_0" for r in related)


@pytest.mark.asyncio
async def test_lineage_story_builds_3_steps_with_persisted_and_fallback_links(tmp_path: Path):
    from memory.analytics.lineage import abuild_memory_lineage_story

    cm = _FakeConfigManager(tmp_path)
    char_name = "溯源猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)
    ts = "2026-06-15T21:30:00"

    # Seed using production time_indexed_original schema: (id, session_id, timestamp, message JSON)
    conn = sqlite3.connect(str(char_dir / "time_indexed.db"))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS time_indexed_original "
            "(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, timestamp TEXT, message TEXT)"
        )
        conn.execute(
            "INSERT INTO time_indexed_original (session_id, timestamp, message) VALUES (?, ?, ?)",
            (
                "sess_1",
                ts,
                json.dumps(
                    {"type": "human", "data": {"content": "我最近早上都改喝燕麦拿铁啦，冰美式有点伤胃"}},
                    ensure_ascii=False,
                ),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "fact_latte",
                "entity": "master",
                "text": "早上改喝燕麦拿铁，不再喝冰美式",
                "importance": 8,
                "created_at": ts,
            }
        ],
    )
    _write_json(
        char_dir / "reflections.json",
        [
            {
                "id": "ref_latte",
                "entity": "master",
                "text": "偏好燕麦拿铁胜过冰美式",
                "status": "promoted",
                "source_fact_ids": ["fact_latte"],
                "created_at": ts,
            }
        ],
    )
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "prom_latte",
                        "text": "早上习惯喝燕麦拿铁",
                        "source": "reflection",
                        "source_id": "ref_latte",
                        "created_at": ts,
                    }
                ]
            }
        },
    )

    story = await abuild_memory_lineage_story(
        char_name,
        kind="persona",
        entry_id="prom_latte",
        memory_dir=cm.memory_dir,
    )
    assert story is not None
    assert story["target"]["id"] == "prom_latte"
    assert len(story["steps"]["facts"]) == 1
    assert story["steps"]["facts"][0]["id"] == "fact_latte"
    assert story["steps"]["facts_inferred"] is False
    assert any("燕麦拿铁" in c["text"] for c in story["steps"]["conversations"])
    assert len(story["steps"]["reflections"]) == 1


@pytest.mark.asyncio
async def test_phase3_snapshots_create_cap_and_restore_with_cache_invalidation(tmp_path: Path):
    from memory.analytics.snapshots import (
        acreate_snapshot,
        alist_snapshots,
        arestore_snapshot,
    )

    cm = _FakeConfigManager(tmp_path)
    char_name = "保险箱猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    _write_json(
        char_dir / "persona.json",
        {"master": {"facts": [{"id": "p1", "text": "初始版本：喜欢冰美式"}]}},
    )
    _write_json(char_dir / "facts.json", [{"id": "f1", "text": "早上喝冰美式"}])

    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        snap1 = await acreate_snapshot(
            char_name,
            label="整理前",
            config_manager=cm,
            max_keep=3,
        )
        assert snap1["snapshot_id"].startswith("snap_")
        assert snap1["stats"]["persona_count"] == 1

        # Mutate live files
        _write_json(
            char_dir / "persona.json",
            {"master": {"facts": [{"id": "p1", "text": "修改后：只喝乌龙茶"}]}},
        )
        await acreate_snapshot(char_name, label="v2", config_manager=cm, max_keep=3)
        await acreate_snapshot(char_name, label="v3", config_manager=cm, max_keep=3)
        # Rolling cap keeps newest 3 (snap1 gets pruned if we add a 4th, so test cap with max_keep=4 first)
        listed = await alist_snapshots(char_name, memory_dir=cm.memory_dir)
        assert len(listed) == 3

        # Fake managers with warm caches & locks
        class _DummyPersona:
            def __init__(self):
                self._personas = {char_name: {"stale": True}}
                self._lock = asyncio.Lock()

            def _get_alock(self, _n):
                return self._lock

        class _DummyFacts:
            def __init__(self):
                self._facts = {char_name: [{"stale": True}]}
                self._alock = asyncio.Lock()
                self._tlock = threading.Lock()

            def _get_persist_alock(self, _n):
                return self._alock

            def _get_lock(self, _n):
                return self._tlock

        import asyncio
        import threading

        pm = _DummyPersona()
        fs = _DummyFacts()
        # Restore the OLDEST snapshot while vault is AT CAPACITY (len == max_keep == 3)
        # to verify pre_restore pruning never deletes the snapshot before reading it.
        res = await arestore_snapshot(
            char_name,
            snap1["snapshot_id"],
            config_manager=cm,
            persona_manager=pm,
            fact_store=fs,
            max_keep=3,
        )
        assert res["restored_snapshot_id"] == snap1["snapshot_id"]
        assert res["pre_restore_snapshot_id"].startswith("snap_")
        assert char_name not in pm._personas
        assert char_name not in fs._facts

        restored_persona = json.loads((char_dir / "persona.json").read_text(encoding="utf-8"))
        assert restored_persona["master"]["facts"][0]["text"] == "初始版本：喜欢冰美式"

        # Verify pre_restore backup exists
        after_list = await alist_snapshots(char_name, memory_dir=cm.memory_dir)
        assert any(s["reason"] == "pre_restore" for s in after_list)


@pytest.mark.asyncio
async def test_phase3_zip_export_keepsake_and_redacted_diagnostics(tmp_path: Path):
    import io
    import zipfile

    from memory.analytics.export import abuild_memory_export_zip

    cm = _FakeConfigManager(tmp_path)
    char_name = "导出猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)
    ts = "2026-07-01T10:00:00"

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p1",
                        "text": (
                            "邮箱 alice@example.com，手机 13812345678，密钥 sk-1234567890abcdef1234，"
                            'password=abc!def123 secret="my p@ss! word"'
                        ),
                        "created_at": ts,
                    }
                ]
            }
        },
    )
    _write_json(
        char_dir / "recent.json",
        [
            {"type": "human", "data": {"content": "绝密原始聊天内容不应出现在脱敏诊断包里"}},
        ],
    )

    # 1. Keepsake ZIP
    ks_bytes, ks_name = await abuild_memory_export_zip(
        char_name,
        mode="keepsake",
        memory_dir=cm.memory_dir,
    )
    assert ks_name.endswith(".zip")
    with zipfile.ZipFile(io.BytesIO(ks_bytes)) as zf:
        names = set(zf.namelist())
        assert "OUR_MEMORIES.md" in names
        assert "raw/persona.json" in names
        md = zf.read("OUR_MEMORIES.md").decode("utf-8")
        assert char_name in md

    # 2. Redacted Diagnostics ZIP
    dg_bytes, dg_name = await abuild_memory_export_zip(
        char_name,
        mode="diagnostics",
        memory_dir=cm.memory_dir,
    )
    assert "diagnostics_redacted" in dg_name
    with zipfile.ZipFile(io.BytesIO(dg_bytes)) as zf:
        names = set(zf.namelist())
        assert {"manifest.json", "overview.json", "star_map.json", "lineage_graph.json"} <= names
        combined = "\n".join(zf.read(n).decode("utf-8") for n in names)
        assert "alice@example.com" not in combined
        assert "13812345678" not in combined
        assert "sk-1234567890abcdef1234" not in combined
        assert "abc!def123" not in combined
        assert "my p@ss! word" not in combined
        assert "绝密原始聊天内容" not in combined
        assert "[REDACTED_EMAIL]" in combined
        assert "[REDACTED_PHONE]" in combined
        assert "[REDACTED_API_KEY]" in combined
        assert "[REDACTED]" in combined


@pytest.mark.asyncio
async def test_phase3_full_lineage_dag_and_deep_conflict_llm_compliance(tmp_path: Path):
    from memory.analytics.deep_conflicts import arun_deep_conflict_check
    from memory.analytics.lineage import abuild_full_lineage_graph

    cm = _FakeConfigManager(tmp_path)
    char_name = "因果猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)
    ts = "2026-08-12T12:00:00"

    _write_json(
        char_dir / "facts.json",
        [{"id": "f1", "entity": "master", "text": "每天早上都会喝一杯燕麦拿铁", "created_at": ts}],
    )
    _write_json(
        char_dir / "reflections.json",
        [
            {
                "id": "r1",
                "entity": "master",
                "text": "早上固定喝燕麦拿铁",
                "status": "promoted",
                "source_fact_ids": ["f1"],
                "created_at": ts,
            }
        ],
    )
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p1",
                        "text": "每天早上固定喝燕麦拿铁提神",
                        "source": "reflection",
                        "source_id": "r1",
                        "created_at": ts,
                    },
                    {
                        "id": "p2",
                        "text": "每天早上完全不喝任何燕麦拿铁或咖啡",
                        "source": "reflection",
                        "created_at": ts,
                    },
                ]
            }
        },
    )

    graph = await abuild_full_lineage_graph(char_name, memory_dir=cm.memory_dir)
    assert graph["lanes"] == ["message", "recent_memo", "fact", "reflection", "persona_entry"]
    assert any(e["source"] == "fact:f1" and e["target"] == "reflection:r1" for e in graph["edges"])
    assert any(e["source"] == "reflection:r1" and e["target"] == "persona:p1" for e in graph["edges"])

    fake_resp = MagicMock()
    fake_resp.content = json.dumps(
        [
            {
                "pair_id": "P1",
                "verdict": "contradiction",
                "reason": "一条记录喝燕麦拿铁，另一条记录完全不喝。",
                "suggestion": "建议确认当前咖啡习惯并归档旧印象。",
            }
        ],
        ensure_ascii=False,
    )
    fake_llm = MagicMock()
    fake_llm.ainvoke = AsyncMock(return_value=fake_resp)
    fake_llm.aclose = AsyncMock()
    create_mock = AsyncMock(return_value=fake_llm)

    with patch("memory.analytics.deep_conflicts.create_chat_llm_async", create_mock):
        audit = await arun_deep_conflict_check(
            char_name,
            language="zh-CN",
            config_manager=cm,
            memory_dir=cm.memory_dir,
        )

    assert audit["checked_pairs"] >= 1
    assert audit["summary"]["contradiction"] == 1
    sent_prompt = fake_llm.ainvoke.call_args[0][0]
    assert "{PAIRS}" not in sent_prompt
    assert "燕麦拿铁" in sent_prompt
    _, kwargs = create_mock.call_args
    assert "temperature" not in kwargs
    assert kwargs["max_completion_tokens"] > 0
    assert kwargs["timeout"] > 0


@pytest.mark.asyncio
async def test_greptile_regression_guards_replay_stale_sha_and_correction_id(tmp_path: Path):
    """Regression tests for EventLog text replay, embedding_text_sha256 staleness,
    correction_id conflict safety, and manual-forget retirement markers."""
    from memory.evidence_handlers import make_persona_entry_handler
    from memory.facts import FactStore
    from memory.persona.manager import PersonaManager

    cm = _FakeConfigManager(tmp_path)
    char_name = "回归猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    # 1. Stale embedding_text_sha256 detection in overview health
    import base64
    import numpy as np

    vec_b64 = base64.b64encode(np.ones(8, dtype=np.float16).tobytes()).decode("ascii")
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_stale",
                        "text": "现在改喝乌龙茶",
                        "embedding": vec_b64,
                        "embedding_text_sha256": "0" * 64,
                        "source": "reflection",
                    }
                ]
            }
        },
    )
    overview = build_memory_overview(char_name, memory_dir=cm.memory_dir)
    emb_dim = next(d for d in overview["health"]["dimensions"] if d["key"] == "embedding")
    assert emb_dim["metrics"]["stale"] == 1

    # 2. EVT_PERSONA_ENTRY_UPDATED from an older journal carries only rewrite_text_sha256:
    #    a drifted view is skipped with a warning instead of pausing replay.
    with patch("memory.persona.manager.get_config_manager", return_value=cm):
        pm = PersonaManager()
        pm._config_manager = cm
        handler = make_persona_entry_handler(pm)
        matching_sha = hashlib.sha256("现在改喝乌龙茶".encode("utf-8")).hexdigest()
        assert handler(
            char_name,
            {
                "entity_key": "master",
                "entry_id": "p_stale",
                "rewrite_text_sha256": matching_sha,
            },
        ) is False
        assert handler(
            char_name,
            {
                "entity_key": "master",
                "entry_id": "p_stale",
                "rewrite_text_sha256": "f" * 64,
                "reinforcement": 9.0,
            },
        ) is False
        skipped_view = json.loads((char_dir / "persona.json").read_text(encoding="utf-8"))
        assert skipped_view["master"]["facts"][0]["text"] == "现在改喝乌龙茶"
        assert "reinforcement" not in skipped_view["master"]["facts"][0]

    # 3. Stale correction_id raises LookupError instead of mutating another queued item
    _write_json(
        char_dir / "persona_corrections.json",
        [{"correction_id": "cid_live", "entity": "master", "old_text": "A", "new_text": "B"}],
    )
    with (
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.corrections.assert_cloudsave_writable"),
    ):
        pm2 = PersonaManager()
        pm2._config_manager = cm
        with pytest.raises(LookupError):
            await pm2.aresolve_correction_manual(
                char_name, 0, "keep_new", correction_id="cid_already_gone",
            )

    # 4. Cold-cache manual fact forget does not deadlock & stamps arbitration_archived_at
    _write_json(char_dir / "facts.json", [{"id": "f_cold", "entity": "master", "text": "旧事实"}])
    with (
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
    ):
        fs = FactStore()
        fs._config_manager = cm
        assert char_name not in fs._facts  # cold cache!
        edited = await fs.aedit_fact_manual(char_name, "f_cold", "新事实")
        assert edited is not None and edited["text"] == "新事实"
        assert await fs.aarchive_fact_manual(char_name, "f_cold") is True
        from memory.archive_shards import read_fact_archive_sync

        archived = read_fact_archive_sync(str(char_dir), strict=True)
        assert archived and archived[0].get("arbitration_archived_at")
        assert archived[0].get("arbitration_reason") == "manual_forget"


@pytest.mark.asyncio
async def test_round2_merges_snapshot_archives_directives_and_redaction(tmp_path: Path):
    """Cover Round-2 fixes: fact/persona/reflection merge atomicity, archive snapshots,
    permanent suppression metadata, keepsake cached_note, diagnostics redaction,
    directive TTL renewal, external_import hash+FTS, correction keep_new, and 400 validation."""
    import io
    import zipfile

    from main_routers.memory_router import _validate_browser_character_or_400
    from memory.analytics.export import build_memory_export_zip, redact_obj
    from memory.analytics.snapshots import acreate_snapshot, arestore_snapshot

    cm = _FakeConfigManager(tmp_path)
    char_name = "小橘"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    # 1. Invalid character name returns HTTP 400 (not AttributeError 500)
    bad_resp = _validate_browser_character_or_400("bad/name")
    assert bad_resp is not None and bad_resp.status_code == 400
    empty_resp = _validate_browser_character_or_400("")
    assert empty_resp is not None and empty_resp.status_code == 400

    # 2. Snapshot create -> forget fact + archive persona -> restore rolls back BOTH live & archive
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {"id": "p_keep", "text": "喜欢听爵士乐", "source": "reflection"},
                    {"id": "p_drop", "text": "很喜欢听爵士音乐", "source": "reflection"},
                    {
                        "id": "p_retired",
                        "text": "内省已退役的旧印象",
                        "source": "reflection",
                        "permanent_suppression": {"at": "2026-01-01T00:00:00", "reason": "redundant"},
                    },
                ]
            }
        },
    )
    _write_json(
        char_dir / "reflections.json",
        [
            {"id": "r_keep", "entity": "master", "text": "爱去海边", "status": "promoted"},
            {"id": "r_drop", "entity": "master", "text": "喜欢去海边散步", "status": "promoted"},
        ],
    )
    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "f_keep",
                "entity": "master",
                "text": "周六买了咖啡豆",
                "external_import": {"section": "daily", "event_date": "2026-05-01"},
            },
            {"id": "f_drop", "entity": "master", "text": "周六买了一包咖啡豆"},
        ],
    )
    _write_json(
        char_dir / "persona_corrections.json",
        [
            {"correction_id": "c_1", "entity": "master", "old_text": "喜欢听爵士乐", "new_text": "现在更喜欢古典乐"},
            {"old_text": "旧无实体条目", "new_text": "新无实体条目"},
        ],
    )

    # Permanent suppression must stay distinct from temporary suppress in overview
    ov = build_memory_overview(char_name, memory_dir=cm.memory_dir)
    retired_cards = [c for c in ov["memories"]["suppressed"] if c["id"] == "p_retired"]
    assert len(retired_cards) == 1
    assert retired_cards[0]["permanent_suppression"] is True
    assert retired_cards[0]["suppress"] is False

    fake_timeindex = MagicMock()
    fake_timeindex.aindex_fact = AsyncMock(return_value=True)
    fake_timeindex.adelete_fact_from_index = AsyncMock()
    fake_timeindex.arebuild_fact_index = AsyncMock(return_value=2)

    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.persistence.assert_cloudsave_writable"),
        patch("memory.persona.facts.assert_cloudsave_writable"),
        patch("memory.persona.corrections.assert_cloudsave_writable"),
        patch("memory.reflection.persistence.assert_cloudsave_writable"),
        patch("memory.reflection.promotion_merge.assert_cloudsave_writable"),
        patch("memory.reflection.evidence_flow.assert_cloudsave_writable"),
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
        patch("memory.analytics.snapshots.assert_cloudsave_writable"),
        patch("memory.user_directives.get_config_manager", return_value=cm),
    ):
        ev_log = EventLog()
        pm = PersonaManager(event_log=ev_log)
        pm._config_manager = cm
        fs = FactStore(time_indexed_memory=fake_timeindex)
        fs._config_manager = cm
        re_eng = ReflectionEngine(fact_store=fs, persona_manager=pm, event_log=ev_log)
        re_eng._config_manager = cm

        # Create safety checkpoint BEFORE mutations (passing managers to exercise lock path)
        snap = await acreate_snapshot(
            char_name,
            label="pre-ops",
            config_manager=cm,
            persona_manager=pm,
            fact_store=fs,
            reflection_engine=re_eng,
        )

        # Oversized merged_text (>1000 chars) fails WITHOUT archiving drop_id for all 3 kinds
        too_long = "长" * 1005
        with pytest.raises(ValueError):
            await pm.amerge_persona_entries(char_name, "master", "p_keep", "p_drop", too_long)
        with pytest.raises(ValueError):
            await re_eng.amerge_reflections(char_name, "r_keep", "r_drop", too_long)
        with pytest.raises(ValueError):
            await fs.amerge_facts_manual(char_name, "f_keep", "f_drop", too_long)
        assert len((await pm.aensure_persona(char_name))["master"]["facts"]) == 3
        assert len(await re_eng._aload_reflections_full(char_name)) == 2
        assert len(await fs.aload_facts(char_name)) == 2

        # Cross-subject fact merge is rejected before any write
        cur_facts = await fs.aload_facts(char_name)
        cur_facts.append({
            "id": "f_other_subj",
            "entity": "master",
            "text": "周六买了咖啡豆",
            "subject_kind": "person",
            "subject_id": "alice",
            "scope": "group:1",
        })
        fs.save_facts(char_name)
        with pytest.raises(ValueError):
            await fs.amerge_facts_manual(char_name, "f_keep", "f_other_subj", "不应跨主体合并")
        cur_facts.pop()
        fs.save_facts(char_name)

        # Shard preparation failure leaves keep_entry untouched in amerge_persona_entries
        with patch("memory.archive_shards.apick_today_shard_path", AsyncMock(side_effect=OSError("disk full"))):
            with pytest.raises(OSError):
                await pm.amerge_persona_entries(char_name, "master", "p_keep", "p_drop", "不应提前改写")
        persona_after_fail = (await pm.aensure_persona(char_name))["master"]["facts"]
        assert next(e for e in persona_after_fail if e["id"] == "p_keep")["text"] == "喜欢听爵士乐"
        assert any(e["id"] == "p_drop" for e in persona_after_fail)

        # Daily external_import fact edit preserves date-salted hash & refreshes FTS with replace=True
        edited_daily = await fs.aedit_fact_manual(char_name, "f_keep", "周六买了埃塞俄比亚豆")
        expected_daily_hash = hashlib.sha256("2026-05-01\n周六买了埃塞俄比亚豆".encode()).hexdigest()[:16]
        assert edited_daily is not None and edited_daily["hash"] == expected_daily_hash
        fake_timeindex.aindex_fact.assert_awaited_with(char_name, "f_keep", "周六买了埃塞俄比亚豆", replace=True)

        # Valid merges across fact, persona, and promoted reflection all succeed with item-level archive assertions
        merged_fact = await fs.amerge_facts_manual(char_name, "f_keep", "f_drop", "周六买了精品咖啡豆")
        assert merged_fact is not None and merged_fact["text"] == "周六买了精品咖啡豆"
        assert [f["id"] for f in await fs.aload_facts(char_name)] == ["f_keep"]
        f_shards = list((char_dir / "fact_archive").glob("*.json"))
        assert f_shards
        f_archived = json.loads(f_shards[0].read_text(encoding="utf-8"))
        assert any(f.get("id") == "f_drop" and f.get("merged_into") == "f_keep" for f in f_archived)

        merged_persona = await pm.amerge_persona_entries(char_name, "master", "p_keep", "p_drop", "很喜欢听爵士乐")
        assert merged_persona["text"] == "很喜欢听爵士乐"
        active_persona_ids = [e["id"] for e in (await pm.aensure_persona(char_name))["master"]["facts"]]
        assert "p_keep" in active_persona_ids and "p_drop" not in active_persona_ids
        p_shards = list((char_dir / "persona_archive").glob("*.json"))
        assert p_shards
        p_archived = json.loads(p_shards[0].read_text(encoding="utf-8"))
        assert any(e.get("id") == "p_drop" and e.get("merged_into") == "p_keep" for e in p_archived)

        merged_refl = await re_eng.amerge_reflections(char_name, "r_keep", "r_drop", "喜欢去海边散步")
        assert merged_refl["text"] == "喜欢去海边散步"
        active_refl_ids = [r["id"] for r in await re_eng._aload_reflections_full(char_name)]
        assert "r_keep" in active_refl_ids and "r_drop" not in active_refl_ids
        r_shards = list((char_dir / "reflection_archive").glob("*.json"))
        assert r_shards
        r_archived = json.loads(r_shards[0].read_text(encoding="utf-8"))
        assert any(r.get("id") == "r_drop" and r.get("merged_into") == "r_keep" for r in r_archived)

        # Automatic archive sweep skips pinned entries under persona lock
        await pm.aset_persona_flags(char_name, "master", "p_keep", user_pinned=True)
        assert await pm.aarchive_persona_entry(char_name, "master", "p_keep", skip_pinned=True) is False
        assert any(e["id"] == "p_keep" for e in (await pm.aensure_persona(char_name))["master"]["facts"])

        # An older reflection merge archive event (no merged text) whose survivor wording
        # does not match is skipped whole, leaving drop_id active, without pausing replay
        from memory.evidence_handlers import make_reflection_archive_handler
        _write_json(
            char_dir / "reflections.json",
            [
                {"id": "r_surv", "entity": "master", "text": "旧文案", "status": "confirmed"},
                {"id": "r_old_drop", "entity": "master", "text": "相似旧文案", "status": "confirmed"},
            ],
        )
        refl_arch_handler = make_reflection_archive_handler(re_eng)
        assert refl_arch_handler(
            char_name,
            {
                "reflection_id": "r_old_drop",
                "to": "archived",
                "archive_shard_path": "2026-05-01_12345678.json",
                "entry_snapshot": {"id": "r_old_drop", "text": "相似旧文案"},
                "merged_keep_id": "r_surv",
                "merged_keep_text_sha256": hashlib.sha256("新合并文案".encode("utf-8")).hexdigest(),
            },
        ) is False
        after_abort_refls = json.loads((char_dir / "reflections.json").read_text(encoding="utf-8"))
        assert {r["id"] for r in after_abort_refls} == {"r_surv", "r_old_drop"}

        # Restore checkpoint: forgotten/merged facts & persona/reflection shards must NOT remain duplicated
        # AND FTS index must be rebuilt from restored facts.json
        await arestore_snapshot(
            char_name,
            snap["snapshot_id"],
            config_manager=cm,
            persona_manager=pm,
            fact_store=fs,
            reflection_engine=re_eng,
        )
        restored_facts = await fs.aload_facts(char_name)
        assert {f["id"] for f in restored_facts} == {"f_keep", "f_drop"}
        assert not (char_dir / "facts_archive.json").exists()
        assert not list((char_dir / "persona_archive").glob("*.json"))
        assert not list((char_dir / "reflection_archive").glob("*.json"))
        fake_timeindex.arebuild_fact_index.assert_awaited_once()

        # Snapshot manifest missing `files` list is rejected without deleting live files
        bad_snap_dir = char_dir / "browser_snapshots" / "snap_bad_manifest"
        bad_snap_dir.mkdir(parents=True, exist_ok=True)
        _write_json(bad_snap_dir / "meta.json", {"snapshot_id": "snap_bad_manifest", "label": "corrupt"})
        with pytest.raises(ValueError):
            await arestore_snapshot(
                char_name, "snap_bad_manifest", config_manager=cm, fact_store=fs,
            )
        assert (char_dir / "facts.json").is_file()

        # Direct manual correction resolve (keep_new) + legacy entry without entity
        r1 = await pm.aresolve_correction_manual(char_name, 0, "keep_new", correction_id="c_1")
        assert r1["remaining_corrections"] == 1
        r2 = await pm.aresolve_correction_manual(char_name, 0, "keep_new")
        assert r2["remaining_corrections"] == 0

        # UserDirectives renewal preserves extended TTL (> base 3-day TTL)
        dm = UserDirectivesManager()
        base_ts = 1_700_000_000.0
        for step in range(4):
            dm.record(char_name, locale="zh", kind="ban_topic", term="考试", now=base_ts + step)
        before_exp = dm.get_active(char_name, now=base_ts + 5)[0]["expire_at"]
        renewed = await dm.arecord(char_name, locale="zh", kind="ban_topic", term="考试", now=base_ts + 10)
        assert renewed["hit_count"] == 5
        assert renewed["expire_at"] >= before_exp

    # 3. Keepsake OUR_MEMORIES.md renders cached Relationship Note & remains unredacted;
    #    Diagnostics ZIP scrubs all credential variants + uses non-PII filename
    phone_char = "13812345678"
    p_dir = cm.memory_dir / phone_char
    p_dir.mkdir(parents=True, exist_ok=True)
    _write_json(
        p_dir / "imprint_notes_cache.json",
        {
            "summary": "你们之间有着默契的陪伴。",
            "commentary": "从咖啡聊到音乐，记忆越来越深。",
            "blessing": "愿你们继续同行。",
            "generated_at": "2026-05-02T10:00:00",
            "language": "zh-CN",
        },
    )
    _write_json(
        p_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_sec",
                        "text": (
                            'Remember "token": "opaque_quoted_tok_111", '
                            'token="opaque_unquoted_tok_222", '
                            'access_token=ghp_access_secret_333, '
                            'refresh_token=rf_secret_444, '
                            'csrf_token=csrf_secret_555, '
                            'openai_api_key=oai_secret_666, '
                            '"access_token": "quoted_compound_777", '
                            'Authorization: Basic dXNlcjpwYXNzODg4'
                        ),
                        "source": "reflection",
                    }
                ]
            }
        },
    )

    ks_bytes, ks_name = build_memory_export_zip(phone_char, mode="keepsake", memory_dir=cm.memory_dir)
    assert phone_char in ks_name
    with zipfile.ZipFile(io.BytesIO(ks_bytes)) as zf:
        md = zf.read("OUR_MEMORIES.md").decode("utf-8")
        assert "## Relationship Note" in md
        assert "你们之间有着默契的陪伴。" in md
        assert "愿你们继续同行。" in md
        assert "opaque_quoted_tok_111" in md  # keepsake intentionally unredacted

    diag_bytes, diag_name = build_memory_export_zip(phone_char, mode="diagnostics", memory_dir=cm.memory_dir)
    assert phone_char not in diag_name
    with zipfile.ZipFile(io.BytesIO(diag_bytes)) as zf:
        all_diag_text = "\n".join(zf.read(n).decode("utf-8", errors="replace") for n in zf.namelist())
        for secret_val in (
            "opaque_quoted_tok_111",
            "opaque_unquoted_tok_222",
            "ghp_access_secret_333",
            "rf_secret_444",
            "csrf_secret_555",
            "oai_secret_666",
            "quoted_compound_777",
            "dXNlcjpwYXNzODg4",
            phone_char,
        ):
            assert secret_val not in all_diag_text

    # Structured credential fields in nested dicts are also redacted while preserving token counts
    redacted_struct = redact_obj({
        "access_token": "nested_secret_999",
        "nested": {"api_key": "nested_key_000", "token_count": 42, "label": "normal text"},
    })
    assert redacted_struct["access_token"] == "[REDACTED]"
    assert redacted_struct["nested"]["api_key"] == "[REDACTED]"
    assert redacted_struct["nested"]["token_count"] == 42
    assert redacted_struct["nested"]["label"] == "normal text"


@pytest.mark.asyncio
async def test_round5_directives_sync_ambiguous_fact_fts_and_stale_dedup(tmp_path: Path):
    """Regression tests for Round 5 review fixes:
    1. UserDirectivesManager detects cross-process disk updates via stat check and invalidate_cache.
    2. FactStore.aedit_fact_manual and aarchive_fact_manual reject ambiguous duplicate fact_ids.
    3. TimeIndexedMemory.rebuild_fact_index skips malformed non-scalar IDs safely.
    4. Facts with stale embeddings still pair via current-text fallback in overview duplicates.
    """
    import base64
    import numpy as np
    from memory.facts import FactStore
    from memory.timeindex import TimeIndexedMemory
    from memory.user_directives import UserDirectivesManager

    cm = _FakeConfigManager(tmp_path)
    char_name = "同步猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    # 1. Cross-process UserDirectivesManager cache coherence
    with patch("memory.user_directives.get_config_manager", return_value=cm):
        dm_main = UserDirectivesManager()
        dm_mem = UserDirectivesManager()
        dm_main._config_manager = cm
        dm_mem._config_manager = cm
        base_ts = 1_700_100_000.0
        assert dm_main.get_active_terms(char_name, now=base_ts) == []
        await dm_mem.arecord(char_name, locale="zh", kind="ban_topic", term="加班", now=base_ts)
        assert "加班" in dm_main.get_active_terms(char_name, now=base_ts + 1)
        assert await dm_mem.aremove(char_name, "加班") is True
        assert dm_main.get_active_terms(char_name, now=base_ts + 2) == []
        dm_main.invalidate_cache(char_name)
        assert dm_main.get_active_terms(char_name, now=base_ts + 3) == []

    # 2. Ambiguous duplicate fact_id rejected in aedit_fact_manual & aarchive_fact_manual
    _write_json(
        char_dir / "facts.json",
        [
            {"id": "dup_f1", "entity": "master", "subject_id": "self", "text": "喜欢乌龙茶"},
            {"id": "dup_f1", "entity": "master", "subject_id": "friend", "text": "朋友喜欢绿茶"},
        ],
    )
    with (
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
    ):
        fs = FactStore()
        fs._config_manager = cm
        with pytest.raises(ValueError, match="Ambiguous"):
            await fs.aedit_fact_manual(char_name, "dup_f1", "改喝美式")
        with pytest.raises(ValueError, match="Ambiguous"):
            await fs.aarchive_fact_manual(char_name, "dup_f1")

    # 3. rebuild_fact_index skips malformed dict/list/bool IDs without raising TypeError
    ti = TimeIndexedMemory.__new__(TimeIndexedMemory)
    ti.engines = {}
    ti._assert_timeindex_writable = lambda _name: None
    ti._ensure_engine_exists = lambda _name: True
    ti._ensure_fts_table = lambda _name: True
    ti.FACTS_FTS_TABLE = "facts_fts"
    inserted: list[tuple[object, str]] = []

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, stmt, params=None):
            if params and "fid" in params:
                inserted.append((params["fid"], params["content"]))

        def commit(self):
            return None

    class _FakeEngine:
        def connect(self):
            return _FakeConn()

    ti.engines[char_name] = _FakeEngine()
    with (
        patch("memory.timeindex.get_config_manager", return_value=cm),
        patch("memory.timeindex.collect_stop_names", return_value=set()),
    ):
        count = ti.rebuild_fact_index(
            char_name,
            [
                {"id": ["bad"], "text": "malformed list id"},
                {"id": {"k": "v"}, "text": "malformed dict id"},
                {"id": True, "text": "malformed bool id"},
                {"id": "ok_str", "text": "valid string fact"},
                {"id": 42, "text": "valid int fact"},
            ],
        )
    assert count == 2
    assert [fid for fid, _ in inserted] == ["ok_str", 42]

    # 4. Facts with stale vectors still pair via current-text fallback
    stale_vec = base64.b64encode(np.ones(8, dtype=np.float16).tobytes()).decode("ascii")
    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "sf1",
                "entity": "master",
                "text": "周末经常去城北那家安静的旧书店看书喝茶",
                "embedding": stale_vec,
                "embedding_text_sha256": "0" * 64,
            },
            {
                "id": "sf2",
                "entity": "master",
                "text": "周末经常去城北那家安静的旧书店看书喝茶发呆",
                "embedding": stale_vec,
                "embedding_text_sha256": "1" * 64,
            },
        ],
    )
    overview = build_memory_overview(char_name, memory_dir=cm.memory_dir)
    dup_pairs = {
        frozenset((d["a_id"], d["b_id"]))
        for d in overview["memories"]["near_duplicates"]
        if d.get("kind") == "fact"
    }
    assert frozenset(("sf1", "sf2")) in dup_pairs

    # 5. Cascade related-memory lookup stays within the original memory's subject/scope
    from memory.analytics.star_map import find_related_memories
    from memory.scopes import MemorySubject

    scoped_fields = MemorySubject.group_participant(
        "discord", "grp_1", "guest_alice",
    ).as_entry_fields()

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_priv",
                        "text": "每天早上都会喝一杯燕麦拿铁",
                        "source": "reflection",
                    }
                ]
            }
        },
    )
    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "f_priv",
                "entity": "master",
                "text": "每天早上都会喝一杯燕麦拿铁提神",
            },
            {
                "id": "f_other_scope",
                "entity": "master",
                **scoped_fields,
                "text": "每天早上都会喝一杯燕麦拿铁",
            },
            {
                "id": "f_other_scope_2",
                "entity": "master",
                **scoped_fields,
                "text": "每天早上都会喝一杯燕麦拿铁加冰",
            },
        ],
    )
    rel_priv = find_related_memories(
        char_name,
        kind="persona",
        entry_id="p_priv",
        text="每天早上都会喝一杯燕麦拿铁",
        memory_dir=cm.memory_dir,
    )
    rel_priv_ids = {r["id"] for r in rel_priv}
    assert "f_priv" in rel_priv_ids
    assert "f_other_scope" not in rel_priv_ids

    # Synthetic legacy_private scope from hybrid_recall matches persisted unscoped private entries
    rel_legacy_priv = find_related_memories(
        char_name,
        kind="persona",
        entry_id="p_priv",
        text="每天早上都会喝一杯燕麦拿铁",
        memory_dir=cm.memory_dir,
        scope="legacy_private",
    )
    assert "f_priv" in {r["id"] for r in rel_legacy_priv}
    assert "f_other_scope" not in {r["id"] for r in rel_legacy_priv}

    # Forgotten scoped entry passes canonical persisted fields and only sees same-scope candidates
    rel_scoped = find_related_memories(
        char_name,
        kind="fact",
        entry_id="f_forgotten",
        text="每天早上都会喝一杯燕麦拿铁",
        memory_dir=cm.memory_dir,
        **scoped_fields,
    )
    rel_scoped_ids = {r["id"] for r in rel_scoped}
    assert "f_other_scope" in rel_scoped_ids
    assert "f_other_scope_2" in rel_scoped_ids
    assert "f_priv" not in rel_scoped_ids
    assert "p_priv" not in rel_scoped_ids

    # 6. Persona version restore rejects stale expected_text / expected_replaced_at
    from memory.event_log import EventLog
    from memory.persona.manager import PersonaManager

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_hist",
                        "text": "当前版本",
                        "source": "reflection",
                        "version_history": [
                            {"text": "版本二", "replaced_at": "2026-05-02T10:00:00", "reason": "manual_edit"},
                            {"text": "版本三", "replaced_at": None, "reason": "cloud_sync"},
                        ],
                    }
                ]
            }
        },
    )
    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.persistence.assert_cloudsave_writable"),
        patch("memory.persona.facts.assert_cloudsave_writable"),
    ):
        ev_log = EventLog()
        pm = PersonaManager(event_log=ev_log)
        pm._config_manager = cm
        with pytest.raises(LookupError):
            await pm.arestore_persona_version(
                char_name,
                "master",
                "p_hist",
                0,
                expected_text="版本一",
                expected_replaced_at="2026-05-01T10:00:00",
            )
        with pytest.raises(IndexError):
            await pm.arestore_persona_version(
                char_name,
                "master",
                "p_hist",
                99,
            )
        # Missing/None replaced_at normalizes to "" to match frontend payload
        restored_no_ts = await pm.arestore_persona_version(
            char_name,
            "master",
            "p_hist",
            1,
            expected_text="版本三",
            expected_replaced_at="",
        )
        assert restored_no_ts is not None and restored_no_ts["text"] == "版本三"
        restored = await pm.arestore_persona_version(
            char_name,
            "master",
            "p_hist",
            0,
            expected_text="版本二",
            expected_replaced_at="2026-05-02T10:00:00",
        )
        assert restored is not None and restored["text"] == "版本二"

    # 7. Lineage story and DAG resolve promoted reflections moved into reflection_archive/ shards
    from memory.analytics.lineage import abuild_full_lineage_graph, build_memory_lineage_story

    _write_json(
        char_dir / "facts.json",
        [
            {
                "id": "f_old_tea",
                "entity": "master",
                "text": "冬天晚上常泡一杯焙茶暖手",
                "created_at": "2026-01-10T20:00:00",
            }
        ],
    )
    _write_json(char_dir / "reflections.json", [])
    _write_json(
        char_dir / "reflection_archive" / "2026-02-01_a1b2c3d4.json",
        [
            {
                "id": "r_archived_tea",
                "entity": "master",
                "text": "冬天喜欢喝焙茶",
                "status": "promoted",
                "source_fact_ids": ["f_old_tea"],
                "created_at": "2026-01-11T10:00:00",
            }
        ],
    )
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_tea",
                        "text": "冬天晚上习惯喝焙茶暖手",
                        "source": "reflection",
                        "source_id": "r_archived_tea",
                        "created_at": "2026-01-12T10:00:00",
                    }
                ]
            }
        },
    )

    story = build_memory_lineage_story(
        char_name,
        kind="persona",
        entry_id="p_tea",
        memory_dir=cm.memory_dir,
    )
    assert story is not None
    assert story["steps"]["facts_inferred"] is False
    assert [f["id"] for f in story["steps"]["facts"]] == ["f_old_tea"]
    assert len(story["steps"]["reflections"]) == 1
    assert story["steps"]["reflections"][0]["id"] == "r_archived_tea"
    assert story["steps"]["reflections"][0]["archived"] is True
    assert story["steps"]["reflections"][0]["text"] == ""  # cold-store stub never leaks archived text

    fact_story = build_memory_lineage_story(
        char_name,
        kind="fact",
        entry_id="f_old_tea",
        memory_dir=cm.memory_dir,
    )
    assert fact_story is not None
    assert any(
        r["id"] == "r_archived_tea" and r["archived"] is True and r["text"] == ""
        for r in fact_story["steps"]["reflections"]
    )

    refl_story = build_memory_lineage_story(
        char_name,
        kind="reflection",
        entry_id="r_archived_tea",
        memory_dir=cm.memory_dir,
    )
    assert refl_story is not None
    assert refl_story["target"]["archived"] is True
    assert refl_story["target"]["text"] == ""
    assert refl_story["steps"]["reflections"] == []
    assert [f["id"] for f in refl_story["steps"]["facts"]] == ["f_old_tea"]

    dag = await abuild_full_lineage_graph(char_name, memory_dir=cm.memory_dir)
    dag_nodes = {n["id"]: n for n in dag["nodes"]}
    assert "reflection:r_archived_tea" in dag_nodes
    assert dag_nodes["reflection:r_archived_tea"]["archived"] is True
    assert dag_nodes["reflection:r_archived_tea"]["label"] == ""
    assert any(
        e["source"] == "fact:f_old_tea" and e["target"] == "reflection:r_archived_tea"
        for e in dag["edges"]
    )
    assert any(
        e["source"] == "reflection:r_archived_tea" and e["target"] == "persona:p_tea"
        for e in dag["edges"]
    )


@pytest.mark.asyncio
async def test_round13_lock_order_scoped_conflicts_keepsake_archives_provenance_and_dedup_guard(tmp_path: Path):
    """Regression tests for Round 13 review fixes:
    1. Snapshot create/restore lock order matches long_term_sync._views_locked (fact -> reflection -> persona).
    2. Deep conflict candidate collection isolates entries by subject/scope, skips permanently suppressed entries,
       and validates cached embedding fingerprints before cosine comparison.
    3. Keepsake ZIP includes archived facts & cold archive shards.
    4. Manual correction resolution transfers/folds speaker provenance on keep_new and merge.
    5. FactDedupResolver._aapply_decisions skips stale verdicts when live fact text drifted since prompt build.
    """
    import io
    import zipfile
    from contextlib import asynccontextmanager
    from memory._embeddings.schema import embedding_text_sha256, encode_vector_fp16
    from memory.analytics.deep_conflicts import _collect_candidate_pairs_sync
    from memory.analytics.export import build_memory_export_zip
    from memory.analytics.snapshots import acreate_snapshot, arestore_snapshot
    from memory.fact_dedup import FactDedupResolver
    from memory.scopes import MemorySubject

    cm = _FakeConfigManager(tmp_path)
    char_name = "安全猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)

    # 1. Lock order: fact_store -> reflection_engine -> persona_manager
    acquired: list[str] = []

    class _RecordingManager:
        def __init__(self, label: str, attr: str):
            self._label = label
            setattr(self, attr, self._lock)

        @asynccontextmanager
        async def _lock(self, _name: str):
            acquired.append(self._label)
            yield

    fake_fs = _RecordingManager("fact", "_get_persist_alock")
    fake_re = _RecordingManager("reflection", "_get_alock")
    fake_pm = _RecordingManager("persona", "_get_alock")
    _write_json(char_dir / "persona.json", {"master": {"facts": []}})
    with patch("memory.analytics.snapshots.assert_cloudsave_writable"):
        snap = await acreate_snapshot(
            char_name,
            label="lock-check",
            config_manager=cm,
            fact_store=fake_fs,
            reflection_engine=fake_re,
            persona_manager=fake_pm,
        )
        assert acquired == ["fact", "reflection", "persona"]
        acquired.clear()
        await arestore_snapshot(
            char_name,
            snap["snapshot_id"],
            config_manager=cm,
            fact_store=fake_fs,
            reflection_engine=fake_re,
            persona_manager=fake_pm,
        )
        assert acquired == ["fact", "reflection", "persona"]

    # 2. Deep conflict candidate pairing: scope isolation, permanent_suppression skip, and embedding cache validation
    alice_fields = MemorySubject.group_participant("discord", "grp_1", "alice").as_entry_fields()
    bob_fields = MemorySubject.group_participant("discord", "grp_1", "bob").as_entry_fields()
    model_id = "test-profile-4d-int8"
    stale_text = "每周五晚上都会去公园慢跑一圈"
    cos_text_a = "清晨习惯来一杯冰美式"
    cos_text_b = "早晨经常摄入咖啡因饮品"
    vec_x = encode_vector_fp16([1.0, 0.0, 0.0, 0.0])
    vec_y = encode_vector_fp16([0.0, 1.0, 0.0, 0.0])
    vec_z = encode_vector_fp16([0.0, 0.0, 1.0, 0.0])
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_perm",
                        "text": "平时非常喜欢喝黑咖啡提神",
                        "source": "reflection",
                        "permanent_suppression": {"reason": "hollow"},
                    },
                    {
                        "id": "p_temp_cool",
                        "text": "平时非常喜欢喝黑咖啡提神",
                        "source": "reflection",
                        "suppress": {"until": "2099-01-01T00:00:00"},
                    },
                    {
                        "id": "p_stale_a",
                        "text": stale_text,
                        "source": "reflection",
                        "embedding": vec_x,
                        "embedding_model_id": model_id,
                        "embedding_text_sha256": "0" * 64,
                    },
                    {
                        "id": "p_stale_b",
                        "text": stale_text,
                        "source": "reflection",
                        "embedding": vec_y,
                        "embedding_model_id": model_id,
                        "embedding_text_sha256": "1" * 64,
                    },
                    {
                        "id": "p_cos_a",
                        "text": cos_text_a,
                        "source": "reflection",
                        "embedding": vec_z,
                        "embedding_model_id": model_id,
                        "embedding_text_sha256": embedding_text_sha256(cos_text_a),
                    },
                    {
                        "id": "p_cos_b",
                        "text": cos_text_b,
                        "source": "reflection",
                        "embedding": vec_z,
                        "embedding_model_id": model_id,
                        "embedding_text_sha256": embedding_text_sha256(cos_text_b),
                    },
                ]
            }
        },
    )
    _write_json(
        char_dir / "reflections.json",
        [
            {"id": "r_a", "entity": "master", **alice_fields, "text": "每天早上都会喝一杯燕麦拿铁", "status": "confirmed"},
            {"id": "r_b", "entity": "master", **bob_fields, "text": "每天早上都会喝一杯燕麦拿铁", "status": "confirmed"},
            {"id": "r_p1", "entity": "master", "text": "平时非常喜欢喝黑咖啡提神", "status": "confirmed"},
            {"id": "r_p2", "entity": "master", "text": "平时非常喜欢喝黑咖啡提神醒脑", "status": "confirmed"},
            {
                "id": "r_perm",
                "entity": "master",
                "text": "平时非常喜欢喝黑咖啡提神",
                "status": "confirmed",
                "permanent_suppression": {"reason": "redundant"},
            },
        ],
    )
    fake_emb_svc = MagicMock()
    fake_emb_svc.is_available.return_value = True
    fake_emb_svc.model_id.return_value = model_id
    with patch("memory.analytics.deep_conflicts.get_embedding_service", return_value=fake_emb_svc):
        pairs = _collect_candidate_pairs_sync(char_name, memory_dir=cm.memory_dir, max_pairs=20)
    pair_ids = {frozenset((p["left"]["id"], p["right"]["id"])) for p in pairs}
    involved_ids = {eid for pair in pair_ids for eid in pair}
    assert frozenset(("r_p1", "r_p2")) in pair_ids
    assert frozenset(("r_a", "r_b")) not in pair_ids
    assert "p_perm" not in involved_ids
    assert "r_perm" not in involved_ids
    assert "p_temp_cool" in involved_ids
    # Stale orthogonal embeddings fall back to current-text Jaccard and still pair
    assert frozenset(("p_stale_a", "p_stale_b")) in pair_ids
    # Valid matching embeddings still pair via cosine despite disjoint text bigrams
    assert frozenset(("p_cos_a", "p_cos_b")) in pair_ids

    # 3. Keepsake ZIP includes facts_archive.json and cold shards
    _write_json(char_dir / "facts_archive.json", [{"id": "fa1", "text": "归档事实"}])
    _write_json(
        char_dir / "reflection_archive" / "2026-05-01_11223344.json",
        [{"id": "ra1", "text": "归档反思"}],
    )
    ks_bytes, _ = build_memory_export_zip(char_name, mode="keepsake", memory_dir=cm.memory_dir)
    with zipfile.ZipFile(io.BytesIO(ks_bytes)) as zf:
        names = set(zf.namelist())
        assert "raw/facts_archive.json" in names
        assert "raw/reflection_archive/2026-05-01_11223344.json" in names

    # 4. Manual correction keep_new replaces speaker provenance & event window;
    #    merge conservatively folds speaker provenance & unions event windows
    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_sp1",
                        "text": "喜欢喝咖啡",
                        "source": "reflection",
                        "speaker_id": "discord:high",
                        "speaker_entity_id": "ent_high",
                        "speaker_trust": 0.9,
                        "event_when_raw": "2026年1月",
                        "event_start_at": "2026-01-01T00:00:00",
                        "event_end_at": "2026-01-31T23:59:59",
                    },
                    {
                        "id": "p_sp2",
                        "text": "喜欢看电影",
                        "source": "reflection",
                        "speaker_id": "discord:high",
                        "speaker_entity_id": "ent_high",
                        "speaker_trust": 0.9,
                        "event_when_raw": "2026年1月",
                        "event_start_at": "2026-01-01T00:00:00",
                        "event_end_at": "2026-01-31T23:59:59",
                    },
                ]
            }
        },
    )
    _write_json(
        char_dir / "persona_corrections.json",
        [
            {
                "correction_id": "cid_sp_new",
                "entity": "master",
                "old_text": "喜欢喝咖啡",
                "new_text": "改喝抹茶拿铁",
                "new_speaker_id": "discord:low",
                "new_speaker_entity_id": "ent_low",
                "new_speaker_trust": 0.2,
                "new_event_when_raw": "2026年6月",
                "new_event_start_at": "2026-06-01T00:00:00",
                "new_event_end_at": "2026-06-30T23:59:59",
            },
            {
                "correction_id": "cid_sp_merge",
                "entity": "master",
                "old_text": "喜欢看电影",
                "new_text": "也喜欢看纪录片",
                "new_speaker_id": "discord:other",
                "new_speaker_entity_id": "ent_other",
                "new_speaker_trust": 0.3,
                "new_event_when_raw": "2026年6月",
                "new_event_start_at": "2026-06-01T00:00:00",
                "new_event_end_at": "2026-06-30T23:59:59",
            },
        ],
    )
    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.persistence.assert_cloudsave_writable"),
        patch("memory.persona.corrections.assert_cloudsave_writable"),
        patch("memory.speaker_trust.same_provenance_source", return_value=False),
    ):
        pm = PersonaManager()
        pm._config_manager = cm
        await pm.aresolve_correction_manual(
            char_name, 0, "keep_new", correction_id="cid_sp_new",
        )
        await pm.aresolve_correction_manual(
            char_name, 0, "merge", merged_text="喜欢看电影和纪录片", correction_id="cid_sp_merge",
        )
        updated_facts = (await pm.aensure_persona(char_name))["master"]["facts"]
        p1 = next(e for e in updated_facts if e["id"] == "p_sp1")
        assert p1["text"] == "改喝抹茶拿铁"
        assert p1.get("speaker_id") == "discord:low"
        assert p1.get("speaker_entity_id") == "ent_low"
        assert p1.get("speaker_trust") == 0.2
        assert p1.get("event_when_raw") == "2026年6月"
        assert p1.get("event_start_at") == "2026-06-01T00:00:00"
        assert p1.get("event_end_at") == "2026-06-30T23:59:59"
        p2 = next(e for e in updated_facts if e["id"] == "p_sp2")
        assert p2["text"] == "喜欢看电影和纪录片"
        assert "speaker_id" not in p2
        assert "speaker_entity_id" not in p2
        assert p2.get("speaker_provenance_mixed") is True
        assert p2.get("event_start_at") == "2026-01-01T00:00:00"
        assert p2.get("event_end_at") == "2026-06-30T23:59:59"

    # 5. FactDedupResolver._aapply_decisions skips stale verdict if live fact text changed since prompt
    _write_json(
        char_dir / "facts.json",
        [
            {"id": "fd_cand", "entity": "master", "text": "用户已手动改写的全新事实"},
            {"id": "fd_exist", "entity": "master", "text": "原始旧事实"},
        ],
    )
    with (
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
    ):
        fs = FactStore()
        fs._config_manager = cm
        resolver = FactDedupResolver(fact_store=fs)
        resolver._config_manager = cm
        batch = [{"candidate_id": "fd_cand", "existing_id": "fd_exist"}]
        results = [{"index": 0, "action": "merge"}]
        applied, processed = await resolver._aapply_decisions(
            char_name,
            batch,
            results,
            prompt_texts=[("推理前的旧文案", "原始旧事实")],
        )
        assert applied == 0
        assert len(processed) == 1
        surviving_ids = {f["id"] for f in await fs.aload_facts(char_name)}
        assert surviving_ids == {"fd_cand", "fd_exist"}


@pytest.mark.asyncio
async def test_round14_promotion_merge_fence_and_retired_reflection_dedup_guard(tmp_path: Path):
    """Regression tests for Round 14 review fixes:
    1. _apromote_with_merge fences merge_into against concurrent manual persona edits.
    2. Permanently suppressed reflections are excluded from overview duplicate suggestions
       and rejected under lock by amerge_reflections.
    """
    cm = _FakeConfigManager(tmp_path)
    cm.aget_character_data = AsyncMock(
        return_value=("", "", "", "", {"human": "主人"}, {}, {}, {}, {}),
    )
    char_name = "防护猫"
    char_dir = cm.memory_dir / char_name
    char_dir.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now().isoformat()

    _write_json(
        char_dir / "persona.json",
        {
            "master": {
                "facts": [
                    {
                        "id": "p_prom",
                        "text": "平时喜欢喝美式咖啡",
                        "source": "reflection",
                        "reinforcement": 4.0,
                        "disputation": 0.0,
                        "created_at": now_iso,
                    },
                    {
                        "id": "p_retired_dup",
                        "text": "周末喜欢去爬山看日出",
                        "source": "reflection",
                        "permanent_suppression": {"reason": "hollow"},
                        "created_at": now_iso,
                    },
                    {
                        "id": "p_active_dup",
                        "text": "周末喜欢去爬山看日出",
                        "source": "reflection",
                        "created_at": now_iso,
                    },
                ]
            }
        },
    )
    r_prom = {
        "id": "r_prom",
        "entity": "master",
        "text": "最近每天早上喝手冲咖啡",
        "status": "confirmed",
        "reinforcement": 8.0,
        "disputation": 0.0,
        "created_at": now_iso,
        "last_reinforced_at": now_iso,
    }
    _write_json(
        char_dir / "reflections.json",
        [
            r_prom,
            {
                "id": "r_retired",
                "entity": "master",
                "text": "每天晚上十点准时去河边散步",
                "status": "confirmed",
                "permanent_suppression": {"reason": "hollow"},
                "created_at": now_iso,
            },
            {
                "id": "r_active",
                "entity": "master",
                "text": "每天晚上十点准时去河边散步",
                "status": "confirmed",
                "created_at": now_iso,
            },
        ],
    )

    # Overview must exclude retired reflections from near-duplicate merge suggestions
    overview = build_memory_overview(char_name, memory_dir=cm.memory_dir)
    near_dup_ids = {
        eid
        for pair in overview["memories"]["near_duplicates"]
        for eid in (pair.get("a_id"), pair.get("b_id"))
    }
    assert "r_retired" not in near_dup_ids

    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.persona.persistence.assert_cloudsave_writable"),
        patch("memory.persona.facts.assert_cloudsave_writable"),
        patch("memory.reflection.manager.get_config_manager", return_value=cm),
        patch("memory.reflection.persistence.assert_cloudsave_writable"),
        patch("memory.reflection.promotion_merge.assert_cloudsave_writable"),
        patch("memory.reflection.evidence_flow.assert_cloudsave_writable"),
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.facts.assert_cloudsave_writable"),
    ):
        ev_log = EventLog()
        pm = PersonaManager(event_log=ev_log)
        pm._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        re_eng = ReflectionEngine(fact_store=fs, persona_manager=pm, event_log=ev_log)
        re_eng._config_manager = cm

        # amerge_reflections & amerge_persona_entries must refuse retired keep_id/drop_id under lock
        with pytest.raises(LookupError):
            await re_eng.amerge_reflections(
                char_name, "r_retired", "r_active", "每天晚上十点准时去河边散步",
            )
        live_refls = await re_eng._aload_reflections_full(char_name)
        assert any(r.get("id") == "r_active" and r.get("status") == "confirmed" for r in live_refls)

        with pytest.raises(LookupError):
            await pm.amerge_persona_entries(
                char_name, "master", "p_retired_dup", "p_active_dup", "周末喜欢去爬山看日出",
            )
        live_persona_facts = (await pm.aensure_persona(char_name))["master"]["facts"]
        assert any(e.get("id") == "p_active_dup" for e in live_persona_facts)

        # Concurrent manual edit during promotion LLM await must fence stale merge_into
        async def _llm_merge_with_concurrent_edit(*_args, **_kwargs):
            await pm.aedit_persona_entry(char_name, "master", "p_prom", "现在已经戒咖啡改喝白开水")
            return {
                "action": "merge_into",
                "target_id": "persona.master.p_prom",
                "merged_text": "平时喜欢喝美式和手冲咖啡",
            }

        with patch.object(re_eng, "_allm_call_promotion_merge", side_effect=_llm_merge_with_concurrent_edit):
            outcome = await re_eng._apromote_with_merge(char_name, dict(r_prom))

        assert outcome == "skip_retry_pending"
        facts = (await pm.aensure_persona(char_name))["master"]["facts"]
        p_after = next(e for e in facts if e["id"] == "p_prom")
        assert p_after["text"] == "现在已经戒咖啡改喝白开水"
        refls_after = await re_eng._aload_reflections_full(char_name)
        r_after = next(r for r in refls_after if r["id"] == "r_prom")
        assert r_after["status"] == "confirmed"


