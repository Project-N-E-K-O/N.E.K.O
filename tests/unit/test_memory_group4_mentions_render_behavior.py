# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Regression guards for memory group-4 fixes:
1. Persona / reflection mention matching & permanent-suppression skipping.
2. Pinned-facts whole-word mention matching & out-of-order delayed replay clock.
3. Render budget recency tie-breaker, fresh-over-past reflection priority,
   evidence transfer on fresh/time-driven promotion, external-import decay clock,
   reinforcement cap on merge, and disputation clock non-resurrection.
4. Behavior notes script guard (ASCII words in CJK sessions) and bidirectional
   sitting sampling.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config import (
    EVIDENCE_DISP_HALF_LIFE_DAYS,
    EVIDENCE_REINFORCEMENT_CAP,
    WEAK_MEMORY_AUTO_PROMOTE_DAYS,
)
from memory._reflection import selection as reflection_selection
from memory._reflection.transitions import compute_merged_evidence
from memory.behavior_notes import (
    ROLE_REPLY,
    ROLE_USER,
    ReviewMessage,
    _ScriptGuard,
    build_review_sample,
)
from memory.evidence import (
    effective_disputation,
    effective_reinforcement,
    merged_evidence_state,
)
from memory.event_log import EventLog
from memory.facts import FactStore
from memory.introspection import PERMANENT_SUPPRESSION_KEY
from memory.persona import PersonaManager
from memory.persona._shared import SUPPRESS_MENTION_LIMIT, _is_mentioned
from memory.pinned_facts import (
    KIND_FACT,
    PinnedFactStore,
    _mention_keywords,
    _mentions,
)
from memory.reflection import ReflectionEngine


def _mock_cm(base_dir: str, master_name: str = "主人"):
    cm = MagicMock()
    cm.memory_dir = base_dir
    cm.get_character_data.return_value = (
        master_name, "小天", {}, {}, {"human": master_name, "system": "SYS"}, {}, {}, {}, {},
    )
    cm.aget_character_data = AsyncMock(return_value=cm.get_character_data.return_value)
    cm.get_memory_path = lambda name, filename: os.path.join(base_dir, name, filename)
    cm.get_character_memory_dir = lambda name: os.path.join(base_dir, name)
    cm.ensure_memory_directory = lambda name: (
        os.makedirs(os.path.join(base_dir, name), exist_ok=True)
        or os.path.join(base_dir, name)
    )
    cm.get_model_api_config.return_value = {
        "api_key": "fake", "base_url": "http://fake", "model": "qwen-max",
    }
    cm.aget_model_api_config = AsyncMock(return_value=cm.get_model_api_config.return_value)
    cm.get_core_config.return_value = {}
    cm.aget_core_config = AsyncMock(return_value={})
    cm.get_character_config.return_value = {}
    cm.aget_character_config = AsyncMock(return_value={})
    cm.get_name_mapping.return_value = {"human": master_name}
    cm.aget_name_mapping = AsyncMock(return_value={"human": master_name})
    return cm


def _install_stack(tmp_path):
    base_dir = str(tmp_path)
    cm = _mock_cm(base_dir)
    with (
        patch("memory.event_log.get_config_manager", return_value=cm),
        patch("memory.facts.get_config_manager", return_value=cm),
        patch("memory.persona.manager.get_config_manager", return_value=cm),
        patch("memory.reflection.manager.get_config_manager", return_value=cm),
    ):
        ev = EventLog()
        ev._config_manager = cm
        fs = FactStore()
        fs._config_manager = cm
        pm = PersonaManager(event_log=ev)
        pm._config_manager = cm
        re_engine = ReflectionEngine(fs, pm, event_log=ev)
        re_engine._config_manager = cm
    return ev, fs, pm, re_engine, cm


def _make_pinned_store(tmp_path, *, master_name: str = "主人") -> PinnedFactStore:
    cm = _mock_cm(str(tmp_path), master_name=master_name)
    with patch("memory.pinned_facts.get_config_manager", return_value=cm):
        store = PinnedFactStore()
    store._config_manager = cm
    return store


# ── Block 1: Mention matching & permanent suppression ───────────────


def test_is_mentioned_rejects_single_common_cjk_bigram():
    stop_names = ["主人", "小天"]
    fact = "主人喜欢喝手冲咖啡"
    assert not _is_mentioned(fact, "我很喜欢今天的天气", stop_names=stop_names)
    assert _is_mentioned(fact, "今天要不要来一杯手冲咖啡呀", stop_names=stop_names)


def test_is_mentioned_spaced_whole_word_and_mixed_scripts():
    assert not _is_mentioned("exam", "for example")
    assert _is_mentioned("exam", "Good luck on your EXAM today!")
    assert not _is_mentioned(
        "User has a dentist exam tomorrow",
        "See you tomorrow!",
    )
    assert _is_mentioned(
        "User has a dentist exam tomorrow",
        "Good luck with your DENTIST exam!",
    )
    assert _is_mentioned(
        "主人喜欢喝拿铁和Python",
        "写 python 配拿铁最棒了",
        stop_names=["主人"],
    )
    # Short-token-only facts fall back to non-stopword whole tokens (or phrase match).
    assert _is_mentioned("Has a cat", "your cat is adorable")
    assert not _is_mentioned("Has a cat", "she has a dog")
    assert not _is_mentioned("Has a cat", "check the category list")
    assert _is_mentioned("Is a dev", "as a dev you know that well")
    assert not _is_mentioned("Is a dev", "new device arrived")
    assert _is_mentioned("I use an API", "Yeah, I use an API every day")
    assert not _is_mentioned("I use an API", "I used an APIs service")
    assert not _is_mentioned("I use an API", "I use a fork")
    assert _is_mentioned("I am not ok", "she said I am not ok yesterday")
    assert not _is_mentioned("I am not ok", "I am doing great")


def test_persona_mentions_and_suppression_skip_permanently_suppressed(tmp_path):
    _, _, pm, _, _ = _install_stack(tmp_path)
    now = datetime.now()
    old_ts = (now - timedelta(hours=24)).isoformat()
    retired_at = (now - timedelta(hours=20)).isoformat()
    newer_fact_ts = (now - timedelta(hours=1)).isoformat()

    # Retired entry that was NOT in temporary cooldown: neither record_mentions
    # nor update_suppressions should mutate it.
    retired_quiet = {
        "id": "p_retired_quiet",
        "text": "主人喜欢喝手冲咖啡",
        "protected": False,
        "suppress": False,
        "suppressed_at": None,
        "recent_mentions": [old_ts],
        PERMANENT_SUPPRESSION_KEY: {"reason": "stale", "at": retired_at},
    }
    # Retired entry that WAS in temporary 5h cooldown when retired as stale:
    # cooldown must still lift once expired, and a newer same-text reflection
    # must not be permanently blocked by _suppressed_text_set.
    retired_cooling = {
        "id": "p_retired_cooling",
        "text": "主人最近经常熬夜加班",
        "protected": False,
        "suppress": True,
        "suppressed_at": old_ts,
        "recent_mentions": [old_ts],
        PERMANENT_SUPPRESSION_KEY: {"reason": "stale", "at": retired_at},
    }
    active = {
        "id": "p_active",
        "text": "主人喜欢喝手冲咖啡",
        "protected": False,
        "suppress": False,
        "suppressed_at": None,
        "recent_mentions": [],
    }
    pm.save_persona(
        "小天",
        {"master": {"facts": [retired_quiet, retired_cooling, active]}},
    )

    # Single common bigram must not count toward suppression.
    for _ in range(SUPPRESS_MENTION_LIMIT + 2):
        pm.record_mentions("小天", "我也喜欢晴朗的周末")
    saved = pm.ensure_persona("小天")["master"]["facts"]
    active_mid = next(e for e in saved if e["id"] == "p_active")
    assert active_mid["recent_mentions"] == []
    assert not active_mid["suppress"]

    # Genuine mentions suppress the active entry while leaving retired entries
    # out of mention counting; update_suppressions lifts expired temporary
    # cooldown on retired_cooling while leaving retired_quiet untouched.
    for _ in range(SUPPRESS_MENTION_LIMIT + 1):
        pm.record_mentions("小天", "今天一起喝手冲咖啡吧")
    pm.update_suppressions("小天")

    saved = pm.ensure_persona("小天")["master"]["facts"]
    quiet_after = next(e for e in saved if e["id"] == "p_retired_quiet")
    cooling_after = next(e for e in saved if e["id"] == "p_retired_cooling")
    active_after = next(e for e in saved if e["id"] == "p_active")
    assert quiet_after["suppress"] is False
    assert quiet_after["recent_mentions"] == [old_ts]
    assert cooling_after["suppress"] is False
    assert cooling_after["suppressed_at"] is None
    assert cooling_after["recent_mentions"] == []
    assert active_after["suppress"] is True

    # A fresh reflection restating the stale-retired text with newer source
    # facts must render once the 5h cooldown has been lifted by update_suppressions.
    fresh_refl = {
        "id": "r_restated",
        "text": "主人最近经常熬夜加班",
        "status": "confirmed",
        "reinforcement": 1.5,
        "disputation": 0.0,
        "rein_last_signal_at": newer_fact_ts,
        "source_facts_oldest_at": newer_fact_ts,
        "created_at": newer_fact_ts,
    }
    rendered = pm.render_persona_markdown(
        "小天",
        confirmed_reflections=[fresh_refl],
    )
    assert "主人最近经常熬夜加班" in rendered


def test_reflection_selection_skips_permanently_suppressed():
    now = datetime(2026, 12, 2, 12, 0, 0)
    old_ts = (now - timedelta(hours=24)).isoformat()
    retired_quiet = {
        "id": "r_retired_quiet",
        "text": "主人喜欢喝手冲咖啡",
        "status": "confirmed",
        "suppress": False,
        "suppressed_at": None,
        "recent_mentions": [old_ts],
        PERMANENT_SUPPRESSION_KEY: {"reason": "stale", "at": old_ts},
    }
    retired_cooling = {
        "id": "r_retired_cooling",
        "text": "主人最近经常熬夜加班",
        "status": "confirmed",
        "suppress": True,
        "suppressed_at": old_ts,
        "recent_mentions": [old_ts],
        PERMANENT_SUPPRESSION_KEY: {"reason": "stale", "at": old_ts},
    }
    changed_record = reflection_selection.record_mentions(
        [retired_quiet, retired_cooling],
        "今天一起喝手冲咖啡吧，别熬夜加班",
        stop_names=["主人"],
        now=now,
        window_hours=5,
        mention_limit=2,
        is_mentioned=_is_mentioned,
    )
    assert changed_record is False
    assert retired_quiet["recent_mentions"] == [old_ts]
    assert retired_cooling["recent_mentions"] == [old_ts]

    changed_update = reflection_selection.update_suppressions(
        [retired_quiet, retired_cooling],
        now=now,
        window_hours=5,
        cooldown_hours=5,
        on_bad_timestamp=lambda *_args: None,
    )
    assert changed_update is True
    assert retired_quiet["recent_mentions"] == [old_ts]
    assert retired_cooling["suppress"] is False
    assert retired_cooling["suppressed_at"] is None
    assert retired_cooling["recent_mentions"] == []


# ── Block 2: Pinned facts whole-word match & delayed replay clock ───


def test_pinned_mentions_spaced_requires_whole_word(tmp_path):
    assert not _mentions(_mention_keywords("exam", None), "for example")
    assert not _mentions(
        _mention_keywords("dentist exam", None),
        "for example, dental care",
    )
    assert _mentions(
        _mention_keywords("dentist exam", None),
        "good luck at your dentist exam",
    )

    store = _make_pinned_store(tmp_path, master_name="Master")
    t0 = 1_760_000_000.0
    cand = {"text": "Master has an exam tomorrow", "entity": "master", "ttl_days": 7, "kind": KIND_FACT}
    store.apply_decisions("小天", [cand], [("add", None)], now=t0)
    [entry] = store.get_active("小天", now=t0)

    assert store.record_mentions(
        "小天", "for example, see you tomorrow", stop_names=["Master"], now=t0 + 10,
    ) == []
    assert store.record_mentions(
        "小天", "good luck on your exam tomorrow", stop_names=["Master"], now=t0 + 20,
    ) == [entry["id"]]

    # Short-token-only pinned entry ("Master has a cat") shares the same fallback.
    cat_cand = {"text": "Master has a cat", "entity": "master", "ttl_days": 14, "kind": KIND_FACT}
    store.apply_decisions("小天", [cat_cand], [("add", None)], now=t0 + 30)
    cat_entry = next(e for e in store.get_active("小天", now=t0 + 30) if "cat" in e["text"])
    assert store.record_mentions(
        "小天", "she has a dog and a category list", stop_names=["Master"], now=t0 + 40,
    ) == []
    assert store.record_mentions(
        "小天", "your cat sounds super cute", stop_names=["Master"], now=t0 + 50,
    ) == [cat_entry["id"]]


def test_pinned_record_mentions_guards_out_of_order_replay_clock(tmp_path):
    store = _make_pinned_store(tmp_path)
    t0 = 1_760_000_000.0
    cand = {"text": "主人周三有重要考试", "entity": "master", "ttl_days": 14, "kind": KIND_FACT}
    store.apply_decisions("小天", [cand], [("add", None)], now=t0)
    [entry] = store.get_active("小天", now=t0)

    # Reply predating text_at must be ignored.
    assert store.record_mentions(
        "小天", "周三重要考试加油", stop_names=["主人"], now=t0 - 100,
    ) == []
    [after_old] = store.get_active("小天", now=t0)
    assert after_old["mention_count"] == 0
    assert after_old["mentioned_at"] is None

    # Live reply at t0 + 500 records the mention.
    assert store.record_mentions(
        "小天", "周三重要考试加油", stop_names=["主人"], now=t0 + 500,
    ) == [entry["id"]]

    # Delayed replay at t0 + 200 (< mentioned_at) and duplicate replay at t0 + 500
    # must not regress mentioned_at or double-count.
    assert store.record_mentions(
        "小天", "周三重要考试加油", stop_names=["主人"], now=t0 + 200,
    ) == []
    assert store.record_mentions(
        "小天", "周三重要考试加油", stop_names=["主人"], now=t0 + 500,
    ) == []
    [after_replay] = store.get_active("小天", now=t0 + 500)
    assert after_replay["mentioned_at"] == t0 + 500
    assert after_replay["mention_count"] == 1

    # After replacement at t0 + 1000, a delayed reply from t0 + 800 (< new text_at)
    # must not cool down the newly replaced text.
    replacement = {"text": "主人周五有重要考试", "entity": "master", "ttl_days": 14, "kind": KIND_FACT}
    store.apply_decisions("小天", [replacement], [("replace", entry["id"])], now=t0 + 1000)
    assert store.record_mentions(
        "小天", "周五重要考试加油", stop_names=["主人"], now=t0 + 800,
    ) == []
    [after_replace] = store.get_active("小天", now=t0 + 1000)
    assert after_replace["mention_count"] == 0
    assert after_replace["mentioned_at"] is None


@pytest.mark.asyncio
async def test_post_turn_record_pinned_mentions_forwards_clamped_conversation_at():
    from app.memory_server import post_turn, runtime

    fake_store = MagicMock()
    fake_store.arecord_mentions = AsyncMock(return_value=[])
    past_dt = datetime.now() - timedelta(hours=3)
    future_dt = datetime.now() + timedelta(days=2)

    with patch.object(runtime, "pinned_fact_store", fake_store):
        await post_turn._record_pinned_mentions(
            "小天", "周三考试加油", conversation_at=past_dt,
        )
        _, kwargs = fake_store.arecord_mentions.call_args
        assert kwargs["now"] == pytest.approx(past_dt.timestamp(), abs=1e-2)

        before = time.time()
        await post_turn._record_pinned_mentions(
            "小天", "周三考试加油", conversation_at=future_dt,
        )
        after = time.time()
        _, kwargs2 = fake_store.arecord_mentions.call_args
        assert before - 1.0 <= kwargs2["now"] <= after + 1.0


# ── Block 3: Render budget & evidence transfer / decay / merge ──────


@pytest.mark.asyncio
async def test_promote_fresh_preserves_capped_evidence_even_with_mixed_provenance(tmp_path):
    _, _, pm, re_engine, _ = _install_stack(tmp_path)
    rein_ts = (datetime.now() - timedelta(days=2)).isoformat()
    disp_ts = (datetime.now() - timedelta(days=20)).isoformat()
    refl = {
        "id": "ref_fresh_ev",
        "text": "主人周末常去爬山",
        "entity": "master",
        "status": "confirmed",
        "reinforcement": float(EVIDENCE_REINFORCEMENT_CAP) + 4.0,
        "disputation": 0.25,
        "rein_last_signal_at": rein_ts,
        "disp_last_signal_at": disp_ts,
        "user_fact_reinforce_count": 3,
        "speaker_provenance_mixed": True,
        "created_at": rein_ts,
        "confirmed_at": rein_ts,
    }
    await re_engine.asave_reflections("小天", [refl])
    await pm.asave_persona("小天", {"master": {"facts": []}})

    with patch.object(
        re_engine,
        "_allm_call_promotion_merge",
        AsyncMock(return_value={"action": "promote_fresh", "reason": "distinct"}),
    ):
        outcome = await re_engine._apromote_with_merge("小天", refl)

    assert outcome == "promote_fresh"
    entry = (await pm.aget_persona("小天"))["master"]["facts"][0]
    assert entry["reinforcement"] == float(EVIDENCE_REINFORCEMENT_CAP)
    assert entry["rein_last_signal_at"] == rein_ts
    assert entry["disputation"] == 0.25
    assert entry["disp_last_signal_at"] == disp_ts
    assert entry["user_fact_reinforce_count"] == 3
    assert entry["speaker_provenance_mixed"] is True


@pytest.mark.asyncio
async def test_time_driven_promotion_transfers_evidence_and_stamps_decay_clock(tmp_path):
    _, _, pm, re_engine, _ = _install_stack(tmp_path)
    old_confirmed = (
        datetime.now() - timedelta(days=WEAK_MEMORY_AUTO_PROMOTE_DAYS + 2)
    ).isoformat()
    refl = {
        "id": "ref_td_ev",
        "text": "主人晚上习惯散步半小时",
        "entity": "master",
        "status": "confirmed",
        "reinforcement": 1.8,
        "disputation": 0.0,
        "rein_last_signal_at": None,
        "disp_last_signal_at": None,
        "user_fact_reinforce_count": 2,
        "created_at": old_confirmed,
        "confirmed_at": old_confirmed,
    }
    await re_engine.asave_reflections("小天", [refl])
    await pm.asave_persona("小天", {"master": {"facts": []}})

    with patch("memory.organizer.allowed", return_value=True):
        transitions = await re_engine.aauto_promote_time_driven("小天")

    assert transitions == 1
    entry = (await pm.aget_persona("小天"))["master"]["facts"][0]
    assert entry["reinforcement"] == 1.8
    assert entry["rein_last_signal_at"] is not None
    assert entry["user_fact_reinforce_count"] == 2
    assert effective_reinforcement(entry, datetime.now() + timedelta(days=90)) < 1.8


@pytest.mark.asyncio
async def test_external_import_fusion_stamps_rein_last_signal_at(tmp_path):
    _, _, pm, _, _ = _install_stack(tmp_path)
    await pm.asave_persona("小天", {"master": {"facts": []}})

    candidates = [
        {"text": "主人是全栈工程师", "importance": 9},
        {"text": "主人喜欢浅色桌面", "importance": 5},
    ]
    with patch.object(
        pm,
        "_allm_call_fusion",
        AsyncMock(return_value=candidates),
    ):
        result = await pm.afuse_external_facts(
            "小天", "master", candidates, "openclaw",
        )

    assert result["added"] == 2
    facts = (await pm.aget_persona("小天"))["master"]["facts"]
    by_text = {e["text"]: e for e in facts}
    high = by_text["主人是全栈工程师"]
    low = by_text["主人喜欢浅色桌面"]
    assert high["reinforcement"] > 0
    assert high["rein_last_signal_at"] is not None
    assert effective_reinforcement(high, datetime.now() + timedelta(days=90)) < high["reinforcement"]
    assert low["reinforcement"] == 0.0
    assert low["rein_last_signal_at"] is None


@pytest.mark.asyncio
async def test_render_recency_tiebreaker_and_fresh_reflections_beat_past_confirmed(tmp_path):
    _, _, pm, _, _ = _install_stack(tmp_path)
    now = datetime(2026, 12, 2, 12, 0, 0)

    # 1. Equal score & equal importance: newer timestamp wins tie-breaker.
    older = {
        "id": "p_old",
        "text": "older persona fact",
        "reinforcement": 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": None,
        "importance": 5,
        "created_at": (now - timedelta(days=30)).isoformat(),
    }
    newer = {
        "id": "p_new",
        "text": "newer persona fact",
        "reinforcement": 2.0,
        "disputation": 0.0,
        "rein_last_signal_at": None,
        "importance": 5,
        "created_at": (now - timedelta(days=1)).isoformat(),
    }
    ordered = pm._score_trim_sort([older, newer], now)
    assert [e["id"] for e in ordered] == ["p_new", "p_old"]

    # 2. Tight reflection budget: active confirmed & pending reflections must not
    # be starved by higher-scoring past_confirmed reflections, across sync render,
    # async render, and arecall_residency.
    await pm.asave_persona("小天", {"master": {"facts": []}})
    past_refl = {
        "id": "r_past",
        "text": "主人去年春天曾短途去京都旅游一周并拍了很多樱花照片",
        "status": "confirmed",
        "temporal_scope": "past",
        "reinforcement": 3.0,
        "disputation": 0.0,
        "rein_last_signal_at": now.isoformat(),
        "created_at": (now - timedelta(days=180)).isoformat(),
    }
    active_refl = {
        "id": "r_active",
        "text": "主人这周在准备一场很重要的技术分享",
        "status": "confirmed",
        "temporal_scope": "state",
        "reinforcement": 1.0,
        "disputation": 0.0,
        "rein_last_signal_at": now.isoformat(),
        "created_at": (now - timedelta(days=1)).isoformat(),
    }
    pending_refl = {
        "id": "r_pending",
        "text": "主人最近好像迷上了手冲浅烘咖啡豆",
        "status": "pending",
        "temporal_scope": "past",  # pending must never be demoted to past bucket
        "reinforcement": 0.5,
        "disputation": 0.0,
        "rein_last_signal_at": now.isoformat(),
        "created_at": now.isoformat(),
    }

    with patch("memory.persona.rendering.REFLECTION_RENDER_MAX_TOKENS", 35):
        sync_md = pm.render_persona_markdown(
            "小天",
            pending_reflections=[pending_refl],
            confirmed_reflections=[past_refl, active_refl],
        )
        async_md = await pm.arender_persona_markdown(
            "小天",
            pending_reflections=[pending_refl],
            confirmed_reflections=[past_refl, active_refl],
        )
        _, resident_ids = await pm.arecall_residency(
            "小天",
            pending_reflections=[pending_refl],
            confirmed_reflections=[past_refl, active_refl],
        )

    for md in (sync_md, async_md):
        assert active_refl["text"] in md
        assert pending_refl["text"] in md
        assert past_refl["text"] not in md
    assert resident_ids == {"r_active", "r_pending"}


@pytest.mark.asyncio
async def test_merge_caps_reinforcement_and_does_not_resurrect_decayed_disputation(tmp_path):
    from memory.evidence_handlers import make_persona_entry_handler

    # Pure math helpers cap reinforcement.
    cap = float(EVIDENCE_REINFORCEMENT_CAP)
    rein, disp = compute_merged_evidence(
        {"reinforcement": cap + 5.0, "disputation": 0.5},
        {"reinforcement": 1.0, "disputation": 0.0},
    )
    assert rein == cap
    assert disp == 0.5
    merged_state = merged_evidence_state([
        {"reinforcement": cap + 3.0, "disputation": 0.2},
        {"reinforcement": 1.5, "disputation": 0.0},
    ])
    assert merged_state["reinforcement"] == cap

    # amerge_into must never resurrect a deeply decayed disputation when the
    # incoming reflection has disputation == 0.
    _, _, pm, _, _ = _install_stack(tmp_path)
    now = datetime.now()
    old_disp_ts = (now - timedelta(days=EVIDENCE_DISP_HALF_LIFE_DAYS * 3)).isoformat()
    target = {
        "id": "p_disp",
        "text": "主人喜欢喝乌龙茶",
        "source": "reflection",
        "reinforcement": 2.0,
        "disputation": 2.0,
        "rein_last_signal_at": old_disp_ts,
        "disp_last_signal_at": old_disp_ts,
        "sub_zero_days": 0,
        "merged_from_ids": [],
        "version_history": [],
    }
    await pm.asave_persona("小天", {"master": {"facts": [target]}})
    pre_eff_disp = effective_disputation(target, now)
    assert pre_eff_disp < 0.3

    outcome = await pm.amerge_into(
        "小天",
        "p_disp",
        "主人平时很喜欢喝乌龙茶",
        reflection_evidence={
            "reinforcement": cap + 2.0,
            "disputation": 0.0,
            "rein_last_signal_at": now.isoformat(),
            "disp_last_signal_at": None,
        },
        source_reflection_id="ref_merge_clean",
    )
    assert outcome == "merged"

    merged = (await pm.aget_persona("小天"))["master"]["facts"][0]
    assert merged["reinforcement"] == cap
    assert merged["disputation"] == 2.0
    assert merged["disp_last_signal_at"] == old_disp_ts
    assert effective_disputation(merged, datetime.now()) < 0.3

    # Event-log replay reproduces the exact non-resurrected clock.
    events_path = os.path.join(str(tmp_path), "小天", "events.ndjson")
    with open(events_path, encoding="utf-8") as f:
        entry_payload = [
            json.loads(line)["payload"]
            for line in f
            if line.strip() and json.loads(line)["type"] == "persona.entry_updated"
        ][-1]
    assert entry_payload["disp_last_signal_at"] == old_disp_ts
    assert entry_payload["reinforcement"] == cap

    replay_target = dict(target, text="主人平时很喜欢喝乌龙茶", disp_last_signal_at=now.isoformat())
    await pm.asave_persona("小天", {"master": {"facts": [replay_target]}})
    assert make_persona_entry_handler(pm)("小天", entry_payload)
    replayed = (await pm.aget_persona("小天"))["master"]["facts"][0]
    assert replayed["disp_last_signal_at"] == old_disp_ts


@pytest.mark.asyncio
async def test_merge_keeps_fresher_effective_disputation_and_none_when_zero(tmp_path):
    _, _, pm, _, _ = _install_stack(tmp_path)
    now = datetime.now()
    old_disp_ts = (now - timedelta(days=EVIDENCE_DISP_HALF_LIFE_DAYS * 3)).isoformat()
    fresh_disp_ts = (now - timedelta(hours=1)).isoformat()

    zero_target = {
        "id": "p_zero",
        "text": "主人喜欢早起",
        "source": "reflection",
        "reinforcement": 1.0,
        "disputation": 0.0,
        "rein_last_signal_at": None,
        "disp_last_signal_at": None,
        "sub_zero_days": 0,
        "merged_from_ids": [],
        "version_history": [],
    }
    competing_target = {
        "id": "p_compete",
        "text": "主人喜欢吃辣",
        "source": "reflection",
        "reinforcement": 2.0,
        "disputation": 2.0,
        "rein_last_signal_at": old_disp_ts,
        "disp_last_signal_at": old_disp_ts,
        "sub_zero_days": 0,
        "merged_from_ids": [],
        "version_history": [],
    }
    await pm.asave_persona("小天", {"master": {"facts": [zero_target, competing_target]}})

    assert await pm.amerge_into(
        "小天",
        "p_zero",
        "主人习惯每天早起",
        reflection_evidence={"reinforcement": 2.5, "disputation": 0.0},
        source_reflection_id="ref_zero",
    ) == "merged"
    assert await pm.amerge_into(
        "小天",
        "p_compete",
        "主人有时会吃微辣",
        reflection_evidence={
            "reinforcement": 2.5,
            "disputation": 1.0,
            "disp_last_signal_at": fresh_disp_ts,
        },
        source_reflection_id="ref_compete",
    ) == "merged"

    facts = {e["id"]: e for e in (await pm.aget_persona("小天"))["master"]["facts"]}
    assert facts["p_zero"]["disputation"] == 0.0
    assert facts["p_zero"]["disp_last_signal_at"] is None
    assert facts["p_compete"]["disputation"] == 1.0
    assert facts["p_compete"]["disp_last_signal_at"] == fresh_disp_ts

    # Legacy target with positive disputation but missing disp_last_signal_at
    # gets stamped on merge so the disputation can decay rather than stay timeless.
    undated_target = {
        "id": "p_undated_disp",
        "text": "主人喜欢喝绿茶",
        "source": "reflection",
        "reinforcement": 1.0,
        "disputation": 1.5,
        "rein_last_signal_at": None,
        "disp_last_signal_at": None,
        "sub_zero_days": 0,
        "merged_from_ids": [],
        "version_history": [],
    }
    await pm.asave_persona("小天", {"master": {"facts": [undated_target]}})
    assert await pm.amerge_into(
        "小天",
        "p_undated_disp",
        "主人偶尔喝绿茶",
        reflection_evidence={"reinforcement": 2.0, "disputation": 0.0},
        source_reflection_id="ref_undated",
    ) == "merged"
    undated_after = (await pm.aget_persona("小天"))["master"]["facts"][0]
    assert undated_after["disputation"] == 1.5
    assert undated_after["disp_last_signal_at"] is not None
    assert effective_disputation(
        undated_after,
        datetime.now() + timedelta(days=EVIDENCE_DISP_HALF_LIFE_DAYS),
    ) < 1.5


# ── Block 4: Behavior notes script guard & bidirectional sampling ───


def test_behavior_notes_script_guard_handles_mixed_ascii_in_cjk():
    guard = _ScriptGuard(
        replies=[
            "我用 markdown 给你排一下版，今天天气真不错呀，我们去散步吧",
            "Let me help you with that right now",
            "I completely understand you",
            "好了早点睡吧，goodnight sweetie~",
            "markdown",
            "明天早点休息 hello",
            "world 早安",
        ],
        phrases=["哈哈哈哈", "ok"],
        language="zh-CN",
    )
    # Ordinary ASCII technical word in a CJK note must not trigger scripted echo.
    assert not guard.echoes("避免频繁使用 markdown 列表格式")
    assert not guard.echoes("少用markdown格式回复")
    # Whole-word check prevents short English phrase 'ok' from matching 'notebook'.
    assert not guard.echoes("避免把回复写得像 notebook 文档")
    # Multi-word non-wide spans must never bleed across two distinct replies.
    assert not guard.echoes("不要总说 hello world 问候")
    # Non-verbatim paraphrase stays allowed.
    assert not guard.echoes("减少过度附和式的英语客套")
    # Genuine CJK echo, English multi-word echo, short English catchphrases
    # inside CJK replies, habitual phrases, and quotes are caught.
    assert guard.echoes("不要总说今天天气真不错呀")
    assert guard.echoes("不要总说 let me help you with that")
    assert guard.echoes("减少重复 I completely understand you")
    assert guard.echoes("她常说goodnight sweetie")
    assert guard.echoes("减少哈哈哈哈式的敷衍回应")
    assert guard.echoes("不要总说 ok 敷衍")
    assert guard.echoes("不要用「markdown」格式")


def test_behavior_notes_sample_picker_covers_openings_and_endings():
    base = datetime(2026, 11, 1, 9, 0, 0)
    messages: list[ReviewMessage] = []
    for sitting in range(6):
        start = base + timedelta(hours=sitting * 6)
        for idx in range(12):
            role = ROLE_USER if idx % 2 == 0 else ROLE_REPLY
            messages.append(
                ReviewMessage(
                    at=start + timedelta(minutes=idx),
                    role=role,
                    text=f"S{sitting}-L{idx:02d} 短消息内容",
                )
            )

    # Budget allows ~4 lines per sitting across all 6 sittings: each sitting
    # must include both opening head lines and newest tail lines in order.
    sample = build_review_sample(messages, budget=750)
    texts = [line.text for line in sample.lines.values()]
    assert any("S5-L00" in t for t in texts)
    assert any("S5-L11" in t for t in texts)
    assert any("S0-L00" in t for t in texts)
    assert any("S0-L11" in t for t in texts)

    # Under a very tight budget, the newest sitting's newest line still enters first.
    tight = build_review_sample(messages, budget=45)
    tight_texts = [line.text for line in tight.lines.values()]
    assert any("S5-L11" in t for t in tight_texts)
    assert not any("S0-" in t for t in tight_texts)
