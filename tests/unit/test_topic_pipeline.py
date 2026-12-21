import asyncio
import inspect
import json
import logging
import threading
import time
from datetime import datetime

import pytest

from main_logic.topic.pipeline import (
    TopicHookPool,
    _ANALYZER_RETRY_BASE_SECONDS,
    _ANALYZER_RETRY_CAP_SECONDS,
    _clean_material,
    _UNANSWERED_TOPIC_WEIGHT,
    _record_weight,
)
from main_logic.topic.signals import TopicSignalStore
from tests.atomic_read import read_text_tolerating_replace, read_text_when_readable
from tests.fake_clock import patch_module_clock


@pytest.fixture(autouse=True)
def _neutralize_deep_search(monkeypatch):
    # Keep the pipeline tests hermetic: the delivery-time deep search calls a
    # capable-tier LLM, which most tests here don't exercise. Dedicated
    # deep-search tests below override this stub with their own.
    async def _no_deep(*args, **kwargs):
        return None

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query",
        _no_deep,
        raising=False,
    )


async def _async_identity_enrich(materials, **kwargs):
    return [dict(m) for m in materials]


def test_clean_material_ignores_media_intent_and_normalizes_bad_created_at():
    material = _clean_material(
        {
            "interest": "转职",
            "media_intent": "news",
            "created_at": "not-a-number",
            "relevance": 90,
        }
    )

    assert material is not None
    assert "media_intent" not in material
    assert isinstance(material["created_at"], float)


def test_topic_signal_store_persists_recent_turns_across_instances(tmp_path):
    path = tmp_path / "topic_signals.json"
    now = datetime.now().timestamp()
    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
    )

    store.note_turn("妮可", actor="user", text="我最近一直在纠结换工作", now=now)
    store.flush()

    reloaded = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
    )
    assert reloaded.is_ready("妮可")
    assert "换工作" in reloaded.format_global_signals("妮可", lang="zh-CN")


def test_topic_signal_store_flushes_pruned_entries_after_load(tmp_path):
    path = tmp_path / "topic_signals.json"
    now = time.time()
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "characters": {
                    "妮可": [
                        {
                            "actor": "user",
                            "text": "超出保留窗口的旧证据",
                            "timestamp": now - 20,
                        },
                        {
                            "actor": "user",
                            "text": "仍然有效的新证据",
                            "timestamp": now,
                        },
                    ]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
        retention_seconds=10,
    )
    store.flush()

    persisted = json.loads(path.read_text(encoding="utf-8"))
    entries = persisted["characters"]["妮可"]
    assert len(entries) == 1
    assert entries[0]["text"] == "仍然有效的新证据"


def test_topic_pool_explicit_purge_flushes_only_when_signals_changed(monkeypatch):
    pool = TopicHookPool(
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "这是需要清掉的隐私前证据")
    flushes = []
    monkeypatch.setattr(pool._signal_store, "flush", lambda: flushes.append("flush"))

    pool._purge_accumulated_signals("妮可")
    pool._purge_accumulated_signals("妮可")

    assert flushes == ["flush"]


def test_topic_pool_global_explicit_purge_clears_all_characters():
    pool = TopicHookPool(
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "第一个角色的隐私前证据")
    pool.note_user_message("兰兰", "第二个角色的隐私前证据")

    pool.purge_all_accumulated_signals()

    assert pool._signal_store.names() == []
    assert pool._dirty == set()


def test_topic_signal_store_batches_persistence_off_chat_path(monkeypatch, tmp_path):
    from main_logic.topic import signals as topic_signals

    calls = []

    def fake_atomic_write_json(path, payload, **kwargs):
        calls.append((path, payload, kwargs))

    monkeypatch.setattr(topic_signals, "atomic_write_json", fake_atomic_write_json)
    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=tmp_path / "topic_signals.json",
        persistence_flush_delay_seconds=60,
    )

    store.note_turn("妮可", actor="user", text="我最近一直在纠结换工作")
    store.note_turn("妮可", actor="user", text="这个问题又聊了第二轮")

    assert calls == []

    store.flush()

    assert len(calls) == 1
    assert len(calls[0][1]["characters"]["妮可"]) == 2


def test_topic_signal_store_keeps_dirty_when_flush_write_fails(monkeypatch, tmp_path):
    from main_logic.topic import signals as topic_signals

    attempts = 0

    def flaky_atomic_write_json(path, payload, **kwargs):
        nonlocal attempts
        attempts += 1
        raise OSError("simulated write failure")

    monkeypatch.setattr(topic_signals, "atomic_write_json", flaky_atomic_write_json)
    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=tmp_path / "topic_signals.json",
        persistence_flush_delay_seconds=60,
    )

    store.note_turn("妮可", actor="user", text="待清理的候选证据")
    store.flush()

    assert attempts == 1
    assert store._persist_dirty is True
    assert store._persist_timer is not None
    store._persist_timer.cancel()


def test_topic_signal_store_explicit_flush_wins_over_inflight_write(tmp_path):
    path = tmp_path / "topic_signals.json"
    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
        persistence_flush_delay_seconds=60,
    )
    original_write = store._write_payload
    first_write_entered = threading.Event()
    release_first_write = threading.Event()
    write_count = 0

    def slow_first_write(payload):
        nonlocal write_count
        write_count += 1
        if write_count == 1:
            first_write_entered.set()
            assert release_first_write.wait(timeout=1.0)
        original_write(payload)

    store._write_payload = slow_first_write
    store.note_turn("妮可", actor="user", text="隐私前的候选证据")

    first_flush = threading.Thread(target=store.flush)
    first_flush.start()
    assert first_write_entered.wait(timeout=1.0)

    explicit_flush = threading.Thread(
        target=lambda: (store.clear("妮可"), store.flush())
    )
    explicit_flush.start()
    release_first_write.set()
    first_flush.join(timeout=1.0)
    explicit_flush.join(timeout=1.0)
    assert not first_flush.is_alive()
    assert not explicit_flush.is_alive()

    reloaded = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
    )
    assert not reloaded.is_ready("妮可")


def test_topic_signal_store_drops_entries_older_than_retention(tmp_path):
    path = tmp_path / "topic_signals.json"
    now = datetime.now().timestamp()
    store = TopicSignalStore(
        min_user_turns_for_topic=1,
        retention_seconds=12 * 60 * 60,
        persistence_path=path,
    )

    store.note_turn("妮可", actor="user", text="前一天的旧话题", now=now - 13 * 60 * 60)
    store.note_turn("妮可", actor="user", text="今天的新话题", now=now)
    store.flush()

    signals = store.format_global_signals("妮可", lang="zh-CN")
    assert "前一天的旧话题" not in signals
    assert "今天的新话题" in signals


@pytest.mark.asyncio
async def test_topic_pool_waits_for_slow_global_collection_before_analysis():
    calls = []

    async def fake_analyzer(*, lang, global_signals):
        calls.append(global_signals)
        return [
            {
                "interest": "慢慢形成的长期兴趣",
                "hook": "从多次提到的稳定兴趣切入",
                "readiness": 91,
                "confidence": 86,
                "risk": 12,
                "relevance": 91,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=3,
    )

    pool.note_user_message("妮可", "第一句只是随口聊聊")
    pool.note_user_message("妮可", "第二句还不够稳定，只是零散地提了一下工作")

    await pool.process_now("妮可")

    assert calls == []
    assert pool.get_ready_materials("妮可") == []

    pool.note_user_message("妮可", "第三句认真聊到最近一直在纠结换工作和现实压力")
    await pool.process_now("妮可")

    assert len(calls) == 1
    assert "- [" in calls[0]  # rendered evidence lines, no inner header
    assert "第一句只是随口聊聊" in calls[0]
    assert pool.get_ready_materials("妮可")[0]["interest"] == "慢慢形成的长期兴趣"


@pytest.mark.asyncio
async def test_topic_pool_passes_full_global_signals_to_analyzer():
    captured = {}

    async def fake_analyzer(*, lang, global_signals):
        captured["global"] = global_signals
        return [
            {
                "interest": "长期反复出现的换车兴趣",
                "hook": "从长期反复出现的点轻轻接住",
                "readiness": 95,
                "confidence": 90,
                "risk": 5,
                "relevance": 95,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=4,
    )
    for idx in range(10):
        pool.note_user_message("妮可", f"第{idx}次聊换车和预算")

    await pool.process_now("妮可")

    assert "第0次聊换车和预算" in captured["global"]
    assert "第9次聊换车和预算" in captured["global"]


@pytest.mark.asyncio
async def test_topic_pool_collects_silently_until_background_processing():
    calls = []

    async def fake_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return [
            {
                "interest": "想买凯迪拉克但预算压力很大",
                "hook": "从预算压力轻轻接住，别做理财课",
                "opening_intent": "像朋友随口接一句",
                "deepening_hint": "用户接话后，再聊目标和现实怎么折中",
                "relevance": 91,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message(
        "妮可",
        "我想买凯迪拉克，但我根本买不起，毕业一年才攒了4600",
        lang="zh-CN",
    )

    assert calls == []
    assert pool.get_ready_materials("妮可") == []

    await pool.process_now("妮可")

    assert calls
    materials = pool.get_ready_materials("妮可")
    assert len(materials) == 1
    assert materials[0]["interest"] == "想买凯迪拉克但预算压力很大"
    assert "毕业一年才攒了4600" not in str(materials[0])


@pytest.mark.asyncio
async def test_topic_pool_uses_ai_context_without_blocking_collection():
    async def fake_analyzer(*, lang, global_signals=None, **kwargs):
        # both the user turn and the AI turn reach the analyzer via the
        # rendered slow evidence (no separate recent-conversation input)
        assert "我想换工作" in (global_signals or "")
        assert "换工作这事可以慢慢拆" in (global_signals or "")
        return [
            {
                "interest": "想换工作但担心选错",
                "hook": "接住换工作的犹豫，不催决定",
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message("妮可", "我想换工作，但是怕踩坑，最近每天都在想是不是该换个方向")
    pool.note_ai_message("妮可", "换工作这事可以慢慢拆，别上来就破釜沉舟。")

    assert pool.get_ready_materials("妮可") == []
    await pool.process_now("妮可")

    materials = pool.get_ready_materials("妮可")
    assert materials[0]["interest"] == "想换工作但担心选错"
    # hook is no longer carried on the cleaned material (slimmed contract)
    assert "hook" not in materials[0]
    assert materials[0]["relevance"] == 70


@pytest.mark.asyncio
async def test_topic_pool_passes_chat_language_to_delivery_prepare(monkeypatch):
    langs = []
    delivered = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "看平民代步车的小改件",
                "hook": "聊入门小改怎么少花冤枉钱",
            }
        ]

    async def fake_enrich(materials, *, lang=None, max_materials=2, **kwargs):
        langs.append(lang)
        return list(materials)

    async def fake_derive(**kwargs):
        return "代步车 小改件"

    async def fake_trigger(*, character_name, material, lang):
        delivered.set()
        return True

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(
        "main_logic.topic.pipeline.enrich_topic_materials_online",
        fake_enrich,
    )

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.05,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "你候选几个汽车品牌，我最近在想便宜代步车和预算怎么平衡", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.wait_for(delivered.wait(), timeout=1.0)

    assert langs == ["zh-CN"]


@pytest.mark.asyncio
async def test_topic_pool_heartbeat_language_does_not_override_character_language(monkeypatch):
    analyzer_langs = []
    enrich_langs = []
    delivered = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        analyzer_langs.append(lang)
        return [
            {
                "interest": "看平民代步车的小改件",
                "hook": "聊入门小改怎么少花冤枉钱",
            }
        ]

    async def fake_enrich(materials, *, lang=None, max_materials=2, **kwargs):
        enrich_langs.append(lang)
        return list(materials)

    async def fake_derive(**kwargs):
        return "代步车 小改件"

    async def fake_trigger(*, character_name, material, lang):
        delivered.set()
        return True

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(
        "main_logic.topic.pipeline.enrich_topic_materials_online",
        fake_enrich,
    )

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        topic_trigger=fake_trigger,
        candidate_quiet_seconds=0,
        trigger_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近在看便宜代步车和小改件怎么平衡", lang="zh-CN")

    await pool.process_ready_topics(lang="en", now=time.time() + 60)
    await asyncio.wait_for(delivered.wait(), timeout=1.0)

    assert analyzer_langs == ["zh-CN"]
    assert enrich_langs == ["zh-CN"]


@pytest.mark.asyncio
async def test_topic_pool_discards_stale_analysis_when_new_turn_arrives():
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake_analyzer(*, lang, **kwargs):
        calls.append(lang)
        entered.set()
        await release.wait()
        return [
            {
                "interest": "旧话题",
                "hook": "这不该覆盖新输入",
                "relevance": 90,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "第一句认真说一下我最近一直在纠结要不要换工作")

    task = asyncio.create_task(pool.process_now("妮可"))
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    pool.note_user_message("妮可", "第二句又补充说我主要怕选错以后回不了头")
    release.set()
    assert await task is None

    assert len(calls) == 1  # analyzer ran once; its stale result was discarded
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_discards_analysis_when_explicit_purge_happens_midflight():
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        entered.set()
        await release.wait()
        return [
            {
                "interest": "隐私清理前的旧快照",
                "hook": "这不该在隐私清理后恢复",
                "relevance": 90,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "隐私前聊到的候选证据")

    task = asyncio.create_task(pool.process_now("妮可"))
    await asyncio.wait_for(entered.wait(), timeout=1.0)
    pool._purge_accumulated_signals("妮可")
    release.set()
    assert await task is None

    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_candidate_phase_does_not_enrich_online(monkeypatch):
    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "旧话题",
                "hook": "这不该覆盖新输入",
                "relevance": 90,
            }
        ]

    async def fake_enrich(materials, *, lang=None, max_materials=2, **kwargs):
        raise AssertionError("candidate phase must not enrich online")

    monkeypatch.setattr(
        "main_logic.topic.pipeline.enrich_topic_materials_online",
        fake_enrich,
    )

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "第一句认真说一下我最近一直在纠结要不要换工作")

    await pool.process_now("妮可")

    assert pool.get_ready_materials("妮可")[0]["interest"] == "旧话题"


@pytest.mark.asyncio
async def test_topic_pool_keeps_prepared_material_when_new_turn_arrives_during_prepare(monkeypatch):
    entered_enrich = asyncio.Event()
    release_enrich = asyncio.Event()
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "旧话题",
                "keywords": ["旧话题"],
                "relevance": 90,
            }
        ]

    async def fake_derive(**kwargs):
        return "旧话题 深搜"

    async def fake_enrich(materials, *, lang=None, max_materials=2, **kwargs):
        entered_enrich.set()
        await release_enrich.wait()
        out = []
        for material in materials:
            item = dict(material)
            item["material_hint"] = {"summary": "prepared"}
            item["online_query"] = "旧话题 深搜"
            item["online_angle"] = "prepared angle"
            out.append(item)
        return out

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["material_hint"]["summary"])
        return True

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(
        "main_logic.topic.pipeline.enrich_topic_materials_online",
        fake_enrich,
    )

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "第一句认真说一下我最近一直在纠结要不要换工作")

    await pool.process_now("妮可")
    await entered_enrich.wait()
    pool.note_user_message("妮可", "第二句又补充说我主要怕选错以后回不了头")
    release_enrich.set()
    await asyncio.sleep(0.01)
    assert delivered == ["prepared"]


@pytest.mark.asyncio
async def test_topic_pool_does_not_wait_for_new_turn_before_delivery_prepare(monkeypatch):
    deep_calls = []
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "旧话题",
                "keywords": ["旧话题"],
                "relevance": 90,
            }
        ]

    async def fake_deepen(self, name, material, lang):
        deep_calls.append(material["interest"])

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    monkeypatch.setattr(TopicHookPool, "_deepen_material", fake_deepen)
    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        topic_trigger=fake_trigger,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "旧话题：我最近一直在纠结买车是不是代表生活进入新阶段")

    await pool.process_now("妮可")
    await asyncio.sleep(0.01)
    pool.note_user_message("妮可", "新话题：我后来又开始纠结换工作和现实压力怎么平衡")
    await asyncio.sleep(0.01)
    assert deep_calls == ["旧话题"]
    assert delivered == ["旧话题"]


@pytest.mark.asyncio
async def test_topic_pool_preserves_post_candidate_signals_after_delivery():
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "旧话题",
                "keywords": ["旧话题"],
                "relevance": 90,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.1,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "旧话题：我最近一直在纠结买车是不是代表生活进入新阶段")
    # Candidate signal cutoff is this turn's timestamp; retain new turns only if strictly later.
    # Windows time.time() granularity reaches 15ms; fixed sleeps either undershoot (new turn equals cutoff
    # and is cleared) or waste time. Wait until clock passes cutoff before recording new turn.
    cutoff = pool._signal_store.last_turn_at("妮可")

    await pool.process_now("妮可")
    while time.time() <= cutoff:
        await asyncio.sleep(0.005)
    pool.note_user_message("妮可", "新话题：我后来又开始纠结换工作和现实压力怎么平衡")

    # Postdelivery signal cleanup follows to_thread flush; fixed sleeps only guess completion.
    # Poll chain endpoint, leaving timeout failure to assertions below.
    # In-memory signal removal is intermediate only: _discard_delivered_signals_async removes synchronously
    # then awaits flush, so wait for trigger task itself to finish, avoiding returning while in flight
    # and pytest teardown cancelling it.
    deadline = time.monotonic() + 5.0
    while (
        not delivered
        or "旧话题" in pool._signal_store.format_global_signals("妮可", lang="zh-CN")
        or pool._trigger_tasks.get("妮可")
    ) and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    signals = pool._signal_store.format_global_signals("妮可", lang="zh-CN")
    assert delivered == ["旧话题"]
    assert "新话题" in signals
    assert "旧话题" not in signals


@pytest.mark.asyncio
async def test_topic_pool_waits_for_delivery_gate_before_deep_prepare(monkeypatch):
    deep_calls = []
    delivered = []
    gate = {"open": False}

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "需要等投递窗口的话题",
                "keywords": ["窗口"],
                "relevance": 90,
            }
        ]

    async def fake_deepen(self, name, material, lang):
        deep_calls.append(material["interest"])
        material["material_hint"] = {"summary": "prepared"}

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    monkeypatch.setattr(TopicHookPool, "_deepen_material", fake_deepen)
    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        topic_trigger=fake_trigger,
        delivery_available=lambda name: gate["open"],
        trigger_delay_seconds=0,
        trigger_retry_delay_seconds=0.03,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "投递窗口关闭时也不能提前烧掉深搜准备")

    await pool.process_now("妮可")
    await asyncio.sleep(0.01)

    assert deep_calls == []
    assert delivered == []
    assert "deep_search_done" not in pool._materials["妮可"][0]

    gate["open"] = True
    await asyncio.sleep(0.05)

    assert deep_calls == ["需要等投递窗口的话题"]
    assert delivered == ["需要等投递窗口的话题"]


@pytest.mark.asyncio
async def test_topic_pool_release_predicate_ignores_new_turns_during_delivery():
    release_checks = []

    async def fake_analyzer(*, lang, **kwargs):
        return [{"interest": "排队投递时不再受 quiet gate 影响", "relevance": 90}]

    async def fake_trigger(*, character_name, material, lang):
        release_available = material["_topic_release_available"]
        release_checks.append(release_available())
        pool.note_user_message("妮可", "trigger 已交给投递队列后又来了新 turn", lang="zh-CN")
        release_checks.append(release_available())
        return False

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "一个已经成熟、准备排队投递的话题", lang="zh-CN")
    await pool.process_now("妮可")
    # Both release checks occur inside trigger; fixed sleeps can mean zero wait on Windows;
    # wait for both records before asserting (60s retry delay prevents a third).
    deadline = time.monotonic() + 5.0
    while len(release_checks) < 2 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    assert release_checks == [True, True]


@pytest.mark.asyncio
async def test_topic_pool_release_predicate_skips_manager_release_after_claim():
    calls = []
    release_checks = []

    async def fake_analyzer(*, lang, **kwargs):
        return [{"interest": "提交后不重复检查 manager release", "relevance": 90}]

    def delivery_available(name, *, include_manager_release=True):
        calls.append(include_manager_release)
        return True

    async def fake_trigger(*, character_name, material, lang):
        release_checks.append(material["_topic_release_available"]())
        return False

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        delivery_available=delivery_available,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "这个话题先通过 submit 前检查，claim 后 manager release 会变成关闭", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    assert calls == [True, True, False]
    assert release_checks == [True]


@pytest.mark.asyncio
async def test_topic_pool_release_predicate_reruns_legacy_delivery_gate():
    calls = []
    release_checks = []
    gate = {"open": True}

    async def fake_analyzer(*, lang, **kwargs):
        return [{"interest": "legacy delivery gate 关闭后不能放行", "relevance": 90}]

    def delivery_available(name):
        calls.append(name)
        return gate["open"]

    async def fake_trigger(*, character_name, material, lang):
        gate["open"] = False
        release_checks.append(material["_topic_release_available"]())
        return False

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        delivery_available=delivery_available,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "这个话题先通过 submit 前检查，但 release 前 legacy gate 会关闭", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    assert calls == ["妮可", "妮可", "妮可"]
    assert release_checks == [False]


@pytest.mark.asyncio
async def test_topic_pool_process_ready_waits_for_mature_window():
    calls = []

    async def fake_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return [{"interest": "稳定话题", "relevance": 90}]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    last_turn_at = pool._signal_store.last_turn_at("妮可")
    assert last_turn_at is not None

    await pool.process_ready_topics(now=last_turn_at + 1, lang="zh-CN")
    assert calls == []
    assert pool.get_ready_materials("妮可") == []

    await pool.process_ready_topics(now=last_turn_at + 61, lang="zh-CN")
    assert calls == ["zh-CN"]
    assert pool.get_ready_materials("妮可")[0]["interest"] == "稳定话题"


@pytest.mark.asyncio
async def test_topic_pool_process_ready_rearms_restored_signals_until_delivery(tmp_path):
    calls = []
    path = tmp_path / "topic_signals.json"
    base = time.time() - 120
    store = TopicSignalStore(
        min_user_turns_for_topic=2,
        persistence_path=path,
    )
    store.note_turn("妮可", actor="user", text="我最近一直在认真考虑换城市生活", now=base)
    store.note_turn("妮可", actor="user", text="换城市这件事反复纠结很久", now=base + 1)
    store.flush()

    async def fake_analyzer(*, lang, global_signals):
        calls.append(global_signals)
        return [{"interest": "恢复后的换城市话题", "relevance": 90}]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=60,
        min_user_turns_for_topic=2,
        signal_store_path=path,
    )

    await pool.process_ready_topics(now=base + 121, lang="zh-CN")
    await pool.process_ready_topics(now=base + 141, lang="zh-CN")

    assert len(calls) == 1
    assert "换城市" in calls[0]
    assert pool.get_ready_materials("妮可")[0]["interest"] == "恢复后的换城市话题"

    restarted = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=60,
        min_user_turns_for_topic=2,
        signal_store_path=path,
    )

    await restarted.process_ready_topics(now=base + 161, lang="zh-CN")

    assert len(calls) == 2
    assert "换城市" in calls[1]
    assert restarted.get_ready_materials("妮可")[0]["interest"] == "恢复后的换城市话题"


@pytest.mark.asyncio
async def test_topic_pool_restored_signals_respect_persisted_used_history(tmp_path):
    path = tmp_path / "topic_signals.json"
    delivered = []
    analyzer_calls = 0

    async def fake_analyzer(*, lang, global_signals):
        nonlocal analyzer_calls
        analyzer_calls += 1
        return [
            {
                "interest": "买车",
                "keywords": [],
                "relevance": 90,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        topic_trigger=fake_trigger,
        auto_schedule=False,
        enable_online_enrichment=False,
        candidate_quiet_seconds=0,
        trigger_delay_seconds=0,
        min_user_turns_for_topic=1,
        daily_topic_limit=2,
        signal_store_path=path,
    )
    pool.note_user_message("妮可", "先投递一次，建立今天已经用过 deep topic 的节流历史", lang="zh-CN")
    await pool.process_now("妮可", lang="zh-CN")
    # A readable used-topics file is only an intermediate milestone: the old
    # pool still has to clear and flush its signal snapshot. Finish that task
    # before writing restart evidence, or its late flush can erase the new
    # store's file and the restarted analyzer never runs (CI run 33599962541).
    task = pool._trigger_tasks.get("妮可")
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=5.0)
    assert not pool._trigger_tasks.get("妮可")
    used_path = path.with_name("topic_signals.used_topics.json")
    # Read once so the privacy and history assertions share a disk snapshot.
    used_text = await read_text_when_readable(used_path)

    assert delivered == ["买车"]
    used_payload = json.loads(used_text)
    assert used_payload["characters"]["妮可"][0]["used_at"] > 0
    assert used_payload["characters"]["妮可"][0]["interest_hash"]
    assert used_payload["characters"]["妮可"][0]["keyword_hashes"] == []
    assert "买车" not in used_text

    store = TopicSignalStore(min_user_turns_for_topic=1, persistence_path=path)
    store.note_turn("妮可", actor="user", text="重启后仍然残留的同题候选证据", now=time.time())
    store.flush()

    restarted = TopicHookPool(
        analyzer=fake_analyzer,
        topic_trigger=fake_trigger,
        auto_schedule=False,
        enable_online_enrichment=False,
        candidate_quiet_seconds=0,
        trigger_delay_seconds=0,
        min_user_turns_for_topic=1,
        daily_topic_limit=2,
        signal_store_path=path,
    )
    await restarted.process_ready_topics(now=time.time() + 120, lang="zh-CN")

    assert analyzer_calls == 2
    assert delivered == ["买车"]
    assert restarted.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_clears_durable_signals_when_analysis_has_no_material(tmp_path):
    path = tmp_path / "topic_signals.json"

    async def fake_analyzer(*, lang, **kwargs):
        return []

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        signal_store_path=path,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "这批证据最后没有形成可投递话题", lang="zh-CN")
    await pool.process_now("妮可")

    assert pool.get_ready_materials("妮可") == []
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["characters"] == {}


@pytest.mark.asyncio
async def test_topic_pool_clears_durable_signals_after_successful_delivery(tmp_path):
    path = tmp_path / "topic_signals.json"
    delivered = asyncio.Event()

    async def fake_analyzer(*, lang, global_signals):
        return [{"interest": "投递后应清理的话题", "relevance": 90}]

    async def fake_trigger(*, character_name, material, lang):
        delivered.set()
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
        signal_store_path=path,
    )
    pool.note_user_message("妮可", "这段候选证据投递完成后不该继续留在磁盘", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.wait_for(delivered.wait(), timeout=1.0)

    def _persisted_turns() -> list:
        if not path.exists():
            return []
        # Poll concurrently with running trigger writing same file through to_thread;
        # Windows os.replace and open() exclude one another, loser gets PermissionError.
        payload = json.loads(read_text_tolerating_replace(path))
        return payload.get("characters", {}).get("妮可", [])

    # Former `for _ in range(20): await asyncio.sleep(0.01)` counted iterations without wall-clock
    # deadline. Windows busy-loop sleep(0.01) can return immediately, finishing 20 iterations below 1ms;
    # nominal 200ms wait was none (CI run 30479947756 failure).
    # Empty _trigger_tasks still precedes actual disk cleanup by one write; inspect real artifacts only.
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not pool._trigger_tasks.get("妮可") and not _persisted_turns():
            break
        await asyncio.sleep(0.01)

    reloaded = TopicSignalStore(
        min_user_turns_for_topic=1,
        persistence_path=path,
    )
    assert not reloaded.is_ready("妮可")


@pytest.mark.asyncio
async def test_topic_pool_process_ready_scopes_to_requested_character():
    calls = []

    async def fake_analyzer(*, lang, global_signals):
        calls.append(global_signals)
        return [{"interest": global_signals, "relevance": 90}]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "妮可自己的可分析话题")
    pool.note_user_message("兰兰", "兰兰自己的可分析话题")
    now = time.time() + 120

    await pool.process_ready_topics(character_name="妮可", now=now, lang="zh-CN")
    await pool.process_ready_topics(character_name="妮可", now=now + 20, lang="zh-CN")

    assert len(calls) == 1
    assert "妮可自己的可分析话题" in calls[0]
    assert "兰兰自己的可分析话题" not in calls[0]
    assert pool.get_ready_materials("妮可")
    assert pool.get_ready_materials("兰兰") == []


@pytest.mark.asyncio
async def test_topic_pool_under_ready_signals_do_not_drop_pending_material():
    async def fake_analyzer(*, lang, global_signals):
        return [{"interest": "已经准备好的旧话题", "relevance": 90}]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=0,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结换工作")
    await pool.process_now("妮可", lang="zh-CN")
    assert pool.get_ready_materials("妮可")[0]["interest"] == "已经准备好的旧话题"

    pool.note_ai_message("妮可", "我先帮你把这个问题放在一边")
    await pool.process_ready_topics(character_name="妮可", now=time.time() + 60, lang="zh-CN")

    assert pool.get_ready_materials("妮可")[0]["interest"] == "已经准备好的旧话题"


@pytest.mark.asyncio
async def test_topic_pool_processes_requested_character_while_privacy_is_enabled():
    calls = []

    async def fake_analyzer(*, lang, global_signals):
        calls.append(global_signals)
        return [{"interest": "隐私模式也不影响抽取", "relevance": 90}]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        candidate_quiet_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "隐私开启前的候选证据", lang="zh-CN")
    last_turn_at = pool._signal_store.last_turn_at("妮可")
    assert last_turn_at is not None

    await pool.process_ready_topics(
        character_name="妮可",
        now=last_turn_at + 61,
        lang="zh-CN",
    )

    assert len(calls) == 1
    assert pool.get_ready_materials("妮可")[0]["interest"] == "隐私模式也不影响抽取"


@pytest.mark.asyncio
async def test_activity_tracker_privacy_purge_noops_for_topic_pool(monkeypatch):
    from main_logic.activity.tracker import UserActivityTracker

    calls = []

    class FakePool:
        def purge_all_accumulated_signals(self):
            calls.append("all")

        def purge_accumulated_signals(self, character_name):
            calls.append(character_name)

    monkeypatch.setattr(
        "main_logic.topic.pipeline.get_topic_hook_pool",
        lambda: FakePool(),
    )

    tracker = UserActivityTracker("妮可")
    await tracker._purge_topic_candidates_for_privacy(all_characters=True)

    assert calls == []


@pytest.mark.asyncio
async def test_activity_tracker_private_tick_purge_noops_for_topic_pool(monkeypatch):
    from main_logic.activity.tracker import UserActivityTracker

    calls = []

    class FakePool:
        def purge_all_accumulated_signals(self):
            calls.append("all")

        def purge_accumulated_signals(self, character_name):
            calls.append(character_name)

    monkeypatch.setattr(
        "main_logic.topic.pipeline.get_topic_hook_pool",
        lambda: FakePool(),
    )

    tracker = UserActivityTracker("妮可")
    await tracker._purge_topic_candidates_for_privacy()

    assert calls == []


@pytest.mark.asyncio
async def test_activity_tracker_topic_candidate_kickoff_does_not_block_heartbeat(monkeypatch):
    from main_logic.activity.tracker import UserActivityTracker

    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    class FakePool:
        async def process_ready_topics(self, **kwargs):
            calls.append(kwargs)
            entered.set()
            await release.wait()

    monkeypatch.setattr(
        "main_logic.topic.pipeline.get_topic_hook_pool",
        lambda: FakePool(),
    )

    tracker = UserActivityTracker("妮可")
    tracker._process_topic_candidates_if_ready(lang="zh-CN", now=123.0)
    await asyncio.wait_for(entered.wait(), timeout=1.0)

    tracker._process_topic_candidates_if_ready(lang="zh-CN", now=124.0)
    assert len(calls) == 1

    release.set()
    await asyncio.wait_for(tracker._topic_candidate_task, timeout=1.0)
    assert calls == [{"character_name": "妮可", "lang": "zh-CN", "now": 123.0}]


@pytest.mark.asyncio
async def test_activity_tracker_can_start_topic_heartbeat_without_collector():
    from main_logic.activity.tracker import UserActivityTracker

    tracker = UserActivityTracker("妮可")
    tracker.ensure_activity_guess_loop_started()

    assert tracker._activity_guess_loop_task is not None
    assert tracker._collector_started is False

    tracker._activity_guess_loop_task.cancel()
    result = await asyncio.gather(
        tracker._activity_guess_loop_task,
        return_exceptions=True,
    )
    assert isinstance(result[0], asyncio.CancelledError)


def test_activity_tracker_heartbeat_never_reads_the_short_locale():
    """Neither heartbeat consumer may go back to the short accessor.

    Both the topic pool and (since #2500 step 2) the activity narration take
    the full locale, so the loop's own non-privacy path must not name
    ``get_global_language`` at all — a re-introduced short read would
    silently collapse zh-TW to zh again. The values that actually reach the
    two consumers are pinned behaviourally in
    ``tests/unit/test_zh_tw_locale_call_sites.py``.
    """
    from main_logic.activity.tracker import UserActivityTracker

    source = inspect.getsource(UserActivityTracker._activity_guess_loop)
    # The privacy-mode early-continue above keeps its own short fallback, so
    # look only at the main body below it.
    main_body = source.split("if _privacy_mode_active():", 1)[-1]
    main_body = main_body.split("continue", 1)[-1]

    assert "get_global_language()" not in main_body
    assert "activity_lang = get_global_language_full() or 'en'" in main_body
    assert "topic_lang = activity_lang" in main_body
    assert "self._process_topic_candidates_if_ready(lang=topic_lang, now=ts)" in main_body
    assert "lang=activity_lang" in main_body


@pytest.mark.asyncio
async def test_topic_pool_debounce_retries_after_background_analyzer_failure():
    calls = 0
    retried = asyncio.Event()

    async def flaky_analyzer(*, lang, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("temporary topic analyzer failure")
        retried.set()
        return [
            {
                "interest": "稳定转职话题",
                "hook": "接住用户对转职的犹豫",
                "collection_score": 90,
                "readiness": 88,
                "confidence": 84,
                "risk": 10,
                "relevance": 90,
            }
        ]

    pool = TopicHookPool(
        analyzer=flaky_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        candidate_quiet_seconds=0,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message("妮可", "我最近一直在想转职，不知道下一步怎么选")
    pool.note_user_message("妮可", "转职这件事我已经反复想了几周，主要怕走错方向")
    pool.note_user_message("妮可", "现在的工作也不是不能做，但我总觉得继续拖会更难")
    pool.note_user_message("妮可", "所以我想聊聊转职的现实风险和机会")
    last_turn_at = pool._signal_store.last_turn_at("妮可")
    assert last_turn_at is not None

    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 61)
    assert calls == 1

    # Exceptions and None both mean analyzer failure, requiring identical backoff accounting.
    # Escaping to process_ready_topics logging-only except leaves dirty without backoff,
    # calling LLM every tick, the hot loop backoff prevents. First tier equals heartbeat,
    # so next tick retry is intentional; spacing grows after second failure.
    assert pool._analyzer_failures["妮可"] == 1
    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 62)
    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 80)
    assert calls == 1
    assert "妮可" in pool._dirty

    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 82)
    await asyncio.wait_for(retried.wait(), timeout=1.0)
    materials = pool.get_ready_materials("妮可")

    assert calls == 2
    assert materials[0]["interest"] == "稳定转职话题"
    # Recovery resets count; next transient exception starts backoff anew, not continued doubling.
    assert "妮可" not in pool._analyzer_failures


@pytest.mark.asyncio
async def test_topic_pool_keeps_dirty_when_analyzer_returns_none():
    calls = 0
    retried = asyncio.Event()

    async def flaky_analyzer(*, lang, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        retried.set()
        return [
            {
                "interest": "稳定换城市话题",
                "hook": "接住用户想换城市生活的念头",
                "collection_score": 90,
                "readiness": 88,
                "confidence": 84,
                "risk": 10,
                "relevance": 90,
            }
        ]

    pool = TopicHookPool(
        analyzer=flaky_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        candidate_quiet_seconds=0,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message("妮可", "我最近一直想换个城市生活，但又怕重新开始太难")
    pool.note_user_message("妮可", "换城市这件事反复想了很久，主要是想改变现在的节奏")
    last_turn_at = pool._signal_store.last_turn_at("妮可")
    assert last_turn_at is not None

    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 61)
    assert calls == 1

    # Still dirty after failure; wait for backoff. First tier equals heartbeat (20s), so ticks
    # at +62/+80 remain gated until +82; true spacing starts after second failure.
    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 62)
    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 80)
    assert calls == 1
    assert "妮可" in pool._dirty

    await pool.process_ready_topics(lang="zh-CN", now=last_turn_at + 82)
    await asyncio.wait_for(retried.wait(), timeout=1.0)
    materials = pool.get_ready_materials("妮可")

    assert calls == 2
    assert materials[0]["interest"] == "稳定换城市话题"


@pytest.mark.asyncio
async def test_topic_pool_triggers_ready_hook_without_quiet_window():
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append((character_name, material["interest"], lang))
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    assert delivered == [("妮可", "买车像进入新生活阶段", "zh-CN")]
    assert pool.get_ready_materials("妮可") == []
    assert pool._materials["妮可"] == []


@pytest.mark.asyncio
async def test_topic_pool_delivers_existing_pending_material_when_gate_opens():
    delivered = []
    gate = {"open": False}

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append((character_name, material["interest"], lang))
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        delivery_available=lambda name: gate["open"],
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    assert pool.get_ready_materials("妮可")

    await pool.process_ready_topics(lang="zh-CN")
    gate["open"] = True
    await asyncio.sleep(0.03)

    assert delivered == [("妮可", "买车像进入新生活阶段", "zh-CN")]
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_redacted_turn_timestamp_does_not_quiet_pending_delivery():
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.sleep(0.02)
    pool.note_turn_timestamp("妮可", lang="zh-CN")
    await asyncio.sleep(0.03)

    assert delivered == ["买车像进入新生活阶段"]


@pytest.mark.asyncio
async def test_topic_pool_triggers_highest_relevance_material_first():
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "低优先级话题",
                "hook": "这个话题先不要浪费触发机会",
                "relevance": 80,
            },
            {
                "interest": "高优先级话题",
                "hook": "这个才应该先触发",
                "relevance": 96,
            },
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近认真聊了两个方向，但其中一个明显更适合展开", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    assert delivered == ["高优先级话题"]
    assert pool._materials["妮可"] == []
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_keeps_material_pending_when_delivery_defers():
    first_attempt = asyncio.Event()
    attempts = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        attempts.append((character_name, material["interest"], lang))
        first_attempt.set()
        return False

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await first_attempt.wait()

    assert attempts == [("妮可", "买车像进入新生活阶段", "zh-CN")]
    assert pool.get_ready_materials("妮可")[0]["status"] == "pending"
    pool._cancel_trigger("妮可")


@pytest.mark.asyncio
async def test_topic_pool_retries_pending_material_after_delivery_defers():
    attempts = []
    retried = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        attempts.append((character_name, material["interest"], lang))
        if len(attempts) >= 2:
            retried.set()
            return True
        return False

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.wait_for(retried.wait(), timeout=1.0)

    assert attempts == [
        ("妮可", "买车像进入新生活阶段", "zh-CN"),
        ("妮可", "买车像进入新生活阶段", "zh-CN"),
    ]
    task = pool._trigger_tasks.get("妮可")
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
    assert pool.get_ready_materials("妮可") == []
    assert pool._materials["妮可"] == []
    assert pool._used_topics["妮可"][0]["interest"] == "买车像进入新生活阶段"


@pytest.mark.asyncio
async def test_topic_pool_backoff_when_delivery_defers_with_open_window():
    attempts = []
    first_attempt = asyncio.Event()
    retried = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        attempts.append(time.time())
        if len(attempts) == 1:
            first_attempt.set()
            return False
        retried.set()
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0,
        trigger_retry_delay_seconds=0.05,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.wait_for(first_attempt.wait(), timeout=1.0)
    await asyncio.sleep(0.02)
    assert len(attempts) == 1

    await asyncio.wait_for(retried.wait(), timeout=1.0)

    assert len(attempts) == 2


@pytest.mark.asyncio
async def test_topic_pool_retries_pending_material_after_trigger_exception():
    attempts = []
    retried = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        attempts.append((character_name, material["interest"], lang))
        if len(attempts) == 1:
            raise RuntimeError("delivery temporarily unavailable")
        retried.set()
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_retry_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.wait_for(retried.wait(), timeout=1.0)

    assert attempts == [
        ("妮可", "买车像进入新生活阶段", "zh-CN"),
        ("妮可", "买车像进入新生活阶段", "zh-CN"),
    ]
    task = pool._trigger_tasks.get("妮可")
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
    assert pool.get_ready_materials("妮可") == []
    assert pool._materials["妮可"] == []
    assert pool._used_topics["妮可"][0]["interest"] == "买车像进入新生活阶段"


@pytest.mark.asyncio
async def test_topic_pool_does_not_cancel_current_trigger_when_ai_turn_is_recorded():
    triggered = asyncio.Event()

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "买车像进入新生活阶段",
                "hook": "从买车背后的生活阶段感切入",
                "relevance": 95,
            }
        ]

    pool = None

    async def fake_trigger(*, character_name, material, lang):
        pool.note_ai_message(character_name, "我刚刚把这个话题自然说出来了", lang=lang)
        await asyncio.sleep(0)
        triggered.set()
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我感觉买车算人生大事，最近一直在想它是不是代表生活进入新阶段", lang="zh-CN")

    await pool.process_now("妮可")
    await asyncio.wait_for(triggered.wait(), timeout=1.0)

    task = pool._trigger_tasks.get("妮可")
    if task is not None:
        await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
    assert pool.get_ready_materials("妮可") == []
    assert pool._materials["妮可"] == []
    assert pool._used_topics["妮可"][0]["interest"] == "买车像进入新生活阶段"


@pytest.mark.asyncio
async def test_topic_pool_keeps_pending_delivery_when_chat_continues():
    delivered = []

    async def fake_analyzer(*, lang, global_signals=None, **kwargs):
        last_line = (global_signals or "").strip().splitlines()[-1]
        interest = last_line.split(": ", 1)[-1] if ": " in last_line else last_line
        return [
            {
                "interest": interest,
                "hook": "接住最新话题",
                "relevance": 90,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        delivery_available=lambda name: False,
        trigger_retry_delay_seconds=60,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "旧话题：我最近一直在纠结买车是不是代表生活进入新阶段", lang="zh-CN")
    await pool.process_now("妮可")
    assert pool.get_ready_materials("妮可")[0]["interest"] == "旧话题：我最近一直在纠结买车是不是代表生活进入新阶段"

    pool.note_user_message("妮可", "新话题：我后来又开始纠结换工作和现实压力怎么平衡", lang="zh-CN")
    await pool.process_now("妮可")

    assert delivered == []
    assert pool.get_ready_materials("妮可")[0]["interest"] == "旧话题：我最近一直在纠结买车是不是代表生活进入新阶段"
    assert "妮可" in pool._dirty


@pytest.mark.asyncio
async def test_topic_pool_limits_daily_topic_triggers_to_two():
    delivered = []
    analyzer_calls = 0

    async def fake_analyzer(*, lang, **kwargs):
        nonlocal analyzer_calls
        interests = [
            "凯迪拉克预算压力",
            "周末海边旅行计划",
            "新房装修色差问题",
        ]
        analyzer_calls += 1
        return [
            {
                "interest": interests[analyzer_calls - 1],
                "hook": f"自然接住{interests[analyzer_calls - 1]}",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        min_trigger_gap_seconds=0,
        min_user_turns_for_topic=1,
    )

    for idx in range(3):
        prev_delivered = len(delivered)
        pool.note_user_message("妮可", f"第{idx}轮认真聊一个新方向，信息量足够做深话题", lang="zh-CN")
        await pool.process_now("妮可")
        if idx < 2:
            # Wait until this round's delivery is fully booked: the record is
            # marked AND the response window is armed. Only then will the NEXT
            # round's user turn deterministically upgrade it to full weight —
            # without this the weight-based quota check races the async booking
            # (fake_trigger appends to `delivered` BEFORE _arm runs).
            for _ in range(200):
                if len(delivered) > prev_delivered and pool._awaiting_response.get("妮可"):
                    break
                await asyncio.sleep(0.01)
        else:
            # Round 2 must stay blocked by the daily quota (two full-weight
            # successes). Give the would-be trigger a chance to run and confirm
            # it does not deliver a third time.
            for _ in range(50):
                await asyncio.sleep(0.01)
                if len(delivered) > prev_delivered:
                    break

    assert delivered == ["凯迪拉克预算压力", "周末海边旅行计划"]
    ready = pool.get_ready_materials("妮可")
    assert [item["interest"] for item in ready] == ["新房装修色差问题"]


@pytest.mark.asyncio
async def test_topic_pool_candidate_ignores_daily_quota():
    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "新抽取的话题仍可入池",
                "keywords": ["新抽取"],
                "relevance": 95,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=1,
        min_user_turns_for_topic=1,
    )
    # Weight-based quota: an unanswered delivery only costs 1/3, so it takes
    # roughly three ignored deliveries to fill daily_topic_limit=1.
    for idx in range(3):
        pool._mark_topic_used(
            "妮可",
            {
                "used_at": time.time(),
                "interest": f"今天已经投递过的话题{idx}",
                "keywords": [f"已投递{idx}"],
            },
        )
    assert pool._daily_quota_reached("妮可")

    pool.note_user_message("妮可", "今天 quota 满了，但 candidate 仍然应该能抽取新话题", lang="zh-CN")
    await pool.process_now("妮可")

    assert pool.get_ready_materials("妮可")[0]["interest"] == "新抽取的话题仍可入池"


def test_unanswered_delivery_costs_fractional_quota():
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
    )
    # New deliveries land at the unanswered weight (1/3 each).
    for idx in range(5):
        pool._mark_topic_used(
            "妮可",
            {"used_at": time.time(), "interest": f"话题{idx}", "keywords": [f"k{idx}"]},
        )
        records = pool._used_topics["妮可"]
        assert _record_weight(records[-1]) == pytest.approx(_UNANSWERED_TOPIC_WEIGHT)

    # 5 ignored deliveries = ~1.67 < 2.0 → still under budget; the 6th tips it over.
    assert not pool._daily_quota_reached("妮可")
    pool._mark_topic_used(
        "妮可",
        {"used_at": time.time(), "interest": "话题5", "keywords": ["k5"]},
    )
    assert pool._daily_quota_reached("妮可")


def test_user_reply_within_window_upgrades_quota_weight():
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
    )
    used_at = time.time()
    material = {"used_at": used_at, "interest": "投出的话题", "keywords": ["投出"]}
    pool._mark_topic_used("妮可", material)
    pool._arm_topic_response_window("妮可", material)

    # A real user turn inside the window upgrades the delivery to a full success.
    pool.note_user_message("妮可", "诶我刚好也在想这个，你说说看", lang="zh-CN")
    assert _record_weight(pool._used_topics["妮可"][0]) == pytest.approx(1.0)
    # One-shot: the marker is consumed, a later turn does not re-upgrade anything.
    assert "妮可" not in pool._awaiting_response


def test_user_reply_after_window_keeps_unanswered_weight():
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
    )
    used_at = time.time()
    material = {"used_at": used_at, "interest": "投出的话题", "keywords": ["投出"]}
    pool._mark_topic_used("妮可", material)
    pool._arm_topic_response_window("妮可", material)
    # Force the window to have already elapsed.
    pool._awaiting_response["妮可"]["deadline"] = used_at - 1.0

    pool.note_user_message("妮可", "现在才回，已经超出回应窗口了", lang="zh-CN")
    assert _record_weight(pool._used_topics["妮可"][0]) == pytest.approx(_UNANSWERED_TOPIC_WEIGHT)
    assert "妮可" not in pool._awaiting_response


def test_used_topic_weight_survives_persist_load_roundtrip(tmp_path):
    signal_path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
        signal_store_path=signal_path,
    )
    used_at = time.time()
    material = {"used_at": used_at, "interest": "持久化话题", "keywords": ["持久化"]}
    pool._mark_topic_used("妮可", material)
    pool._used_topics["妮可"][0]["weight"] = 1.0
    pool._persist_used_topics()

    reloaded = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
        signal_store_path=signal_path,
    )
    assert _record_weight(reloaded._used_topics["妮可"][0]) == pytest.approx(1.0)


def test_legacy_used_topic_without_weight_loads_as_full(tmp_path):
    # Backward-compat guarantee: records persisted before the weight field
    # existed must load as a full 1.0 (they were full successes under the old
    # count-based quota), never silently demoted to the unanswered 1/3.
    signal_path = tmp_path / "topic_signals.json"
    used_path = signal_path.with_name(f"{signal_path.stem}.used_topics.json")
    # Pin a single timestamp for both records and the quota checks so the test
    # can't straddle a calendar-day boundary (which would drop the legacy record
    # from "today" and flake the assertions).
    now = time.time()
    used_path.write_text(
        json.dumps(
            {
                "version": 1,
                "characters": {
                    "妮可": [
                        {
                            "used_at": now,
                            "hook_id_hash": "",
                            "interest_hash": "",
                            "keyword_hashes": [],
                            "bigram_hashes": [],
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        daily_topic_limit=2,
        min_user_turns_for_topic=1,
        signal_store_path=signal_path,
    )
    records = pool._used_topics["妮可"]
    assert len(records) == 1
    # The legacy record reads as a full success, not the unanswered 1/3.
    assert _record_weight(records[0]) == pytest.approx(1.0)
    # One full legacy unit is under the limit of 2; a second full delivery fills it.
    assert pool._daily_quota_reached("妮可", now=now) is False
    pool._mark_topic_used(
        "妮可",
        {"used_at": now, "interest": "新", "keywords": ["新"]},
    )
    pool._used_topics["妮可"][-1]["weight"] = 1.0
    assert pool._daily_quota_reached("妮可", now=now) is True


def test_topic_pool_daily_topic_limit_resets_on_calendar_day():
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        min_user_turns_for_topic=1,
    )
    day_one_late = datetime(2026, 6, 14, 23, 50).timestamp()
    day_one_later = datetime(2026, 6, 14, 23, 55).timestamp()
    day_one_end = datetime(2026, 6, 14, 23, 59).timestamp()
    day_two_start = datetime(2026, 6, 15, 0, 1).timestamp()
    pool._used_topics["妮可"] = [
        {"used_at": day_one_late, "hook_id": "a", "interest": "前一天话题 A", "units": []},
        {"used_at": day_one_later, "hook_id": "b", "interest": "前一天话题 B", "units": []},
    ]

    assert pool._daily_quota_reached("妮可", now=day_one_end)
    assert not pool._daily_quota_reached("妮可", now=day_two_start)


def test_topic_pool_min_trigger_gap_survives_calendar_day_reset():
    pool = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
        min_trigger_gap_seconds=4 * 60 * 60,
        min_user_turns_for_topic=1,
    )
    day_one_late = datetime(2026, 6, 14, 23, 50).timestamp()
    day_two_start = datetime(2026, 6, 15, 0, 1).timestamp()
    pool._used_topics["妮可"] = [
        {"used_at": day_one_late, "hook_id": "a", "interest": "前一天话题", "units": []},
    ]

    assert not pool._daily_quota_reached("妮可", now=day_two_start)
    assert pool._seconds_until_next_topic_trigger("妮可", now=day_two_start) > 0


@pytest.mark.asyncio
async def test_topic_pool_does_not_trigger_second_topic_immediately_after_first():
    delivered = []
    analyzer_calls = 0

    async def fake_analyzer(*, lang, **kwargs):
        nonlocal analyzer_calls
        analyzer_calls += 1
        interest = "凯迪拉克预算压力" if analyzer_calls == 1 else "海边旅行计划"
        return [
            {
                "interest": interest,
                "hook": f"自然接住{interest}",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        # 0.2s is only one order above Windows timer tick (~15.6ms; sleep overshoots 20%+).
        # Raise to 1.0s for unexpired-window margin and uncontrolled time between initial delivery
        # and second gap check in the reschedule-delay assertion below.
        min_trigger_gap_seconds=1.0,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message("妮可", "第一轮认真聊一个深话题，里面有足够多的具体背景、现实纠结、近期计划和反复提到的细节", lang="zh-CN")
    await pool.process_now("妮可")
    # Initial delivery runs in background trigger task; fixed sleeps guess. Wait for real delivery.
    # delivered alone insufficient: fake_trigger appends before _run_trigger_when_available
    # to_thread persistence and clearing current pending material. A second process_now then
    # returns early for existing material, never analyzing topic two,
    # so deferred_delays wait times out. Await trigger task completion itself.
    deadline = time.monotonic() + 5.0
    while (
        not delivered or pool._trigger_tasks.get("妮可")
    ) and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert delivered == ["凯迪拉克预算压力"]

    # Negative assertion that min gap blocked topic two cannot guess window with sleep: overshoot
    # falsely fails; shorter sleep may leave trigger unrun and vacuously pass. Observe deterministic
    # trigger-executed-and-rescheduled event, then assert no delivery.
    deferred_delays = []
    original_reschedule = pool._reschedule_trigger_after_delay

    def spy_reschedule(name, material, lang, delay):
        deferred_delays.append(delay)
        original_reschedule(name, material, lang, delay)

    pool._reschedule_trigger_after_delay = spy_reschedule

    pool.note_user_message("妮可", "第二轮又聊出另一个深话题，依然有明确场景、具体选择、近期困扰和可以继续展开的细节", lang="zh-CN")
    await pool.process_now("妮可")
    deadline = time.monotonic() + 5.0
    while not deferred_delays and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert deferred_delays, "第二个话题的 trigger 没有被 min trigger gap 改期"
    # Rescheduling alone insufficient: mistakenly shortened min gap still briefly reschedules, vacuously passing.
    # Nor compare delay with full gap: delay = gap minus elapsed time, with uncontrolled time between
    # first delivery and second check (polling/process_now/to_thread handoff).
    # Use threshold well above incorrectly tenfold-shortened gap's 0.1s maximum,
    # leaving 0.85s wall-clock margin.
    assert deferred_delays[0] > 0.15, f"min trigger gap 没有生效: {deferred_delays}"
    assert delivered == ["凯迪拉克预算压力"]

    deadline = time.monotonic() + 5.0
    while len(delivered) < 2 and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    assert delivered == ["凯迪拉克预算压力", "海边旅行计划"]


@pytest.mark.asyncio
async def test_topic_pool_suppresses_same_topic_after_it_was_used_recently():
    delivered = []

    async def fake_analyzer(*, lang, **kwargs):
        return [
            {
                "interest": "文本世界模型的无撤回机制与幻觉问题",
                "hook": "从模型没有撤回功能切入",
                "search_query": "文本世界模型 无撤回 幻觉",
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )

    pool.note_user_message("妮可", "我在研究文本世界模型，因为没有撤回功能所以会产生幻觉", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    pool.note_user_message("妮可", "继续说文本世界模型，逐字预测和幻觉这个方向真的很关键", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.sleep(0.03)

    assert delivered == ["文本世界模型的无撤回机制与幻觉问题"]
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_suppresses_same_topic_across_calendar_day_within_48h(monkeypatch):
    from main_logic.topic import pipeline as topic_pipeline
    from main_logic.topic import signals as topic_signals

    delivered = []
    analyzer_calls = []
    day_one_late = datetime(2026, 6, 14, 23, 50).timestamp()
    day_two_start = datetime(2026, 6, 15, 0, 1).timestamp()
    # Both modules read their own clocks; align one fake timeline:
    # pipeline's _prune_used_topics / _recent_used_topics calls omit now,
    # checking whether yesterday's topic remains within 48h window;
    # signals timestamps note_turn, compared by process_ready_topics' 60s maturity gate,
    # so place evidence 120s before delivery window, avoiding never-matured vacuous assertions.
    patch_module_clock(monkeypatch, topic_pipeline, time=lambda: day_two_start)
    patch_module_clock(monkeypatch, topic_signals, time=lambda: day_two_start - 120)

    async def fake_analyzer(*, lang, **kwargs):
        analyzer_calls.append(lang)
        return [
            {
                "interest": "跨天但仍在48小时窗口内的话题",
                "keywords": ["跨天去重"],
                "relevance": 95,
            }
        ]

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        min_trigger_gap_seconds=0,
        min_user_turns_for_topic=1,
    )
    pool._used_topics["妮可"] = [
        {
            "used_at": day_one_late,
            "interest": "跨天但仍在48小时窗口内的话题",
            "keywords": ["跨天去重"],
            "keyword_hashes": [],
            "bigram_hashes": [],
        }
    ]

    pool.note_user_message(
        "妮可",
        "我又继续说跨天去重这件事，虽然过了零点但其实还是同一个话题",
        lang="zh-CN",
    )
    await pool.process_ready_topics(now=day_two_start, lang="zh-CN")
    await asyncio.sleep(0.03)

    # Precondition: extraction actually ran, or no-delivery merely means immature candidates (false pass).
    assert analyzer_calls == ["zh-CN"]
    assert delivered == []
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_enrich_pool_keeps_material_when_privacy_toggles_on_mid_analysis():
    privacy = {"on": False}

    async def fake_analyzer(*, lang, global_signals):
        privacy["on"] = True
        return [
            {
                "interest": "隐私切换不影响话题留存",
                "keywords": ["x"],
                "relevance": 95,
                "risk": 10,
            }
        ]

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "在聊一个深话题，有场景有困扰可以展开", lang="zh-CN")
    await pool.process_now("妮可")
    await asyncio.sleep(0.02)

    assert pool.get_ready_materials("妮可")[0]["interest"] == "隐私切换不影响话题留存"


@pytest.mark.asyncio
async def test_trigger_keeps_prepared_material_when_privacy_toggles_on_during_deepen(monkeypatch):
    privacy = {"on": False}
    delivered = []

    async def fake_analyzer(*, lang, global_signals):
        return [
            {
                "interest": "深搜期间隐私切换的话题",
                "keywords": ["privacy"],
                "relevance": 95,
                "risk": 10,
            }
        ]

    async def fake_deepen(self, name, material, lang):
        privacy["on"] = True
        material["material_hint"] = {"summary": "prepared during privacy"}

    async def fake_trigger(*, character_name, material, lang):
        delivered.append(material["interest"])
        return True

    monkeypatch.setattr(TopicHookPool, "_deepen_material", fake_deepen)

    pool = TopicHookPool(
        analyzer=fake_analyzer,
        auto_schedule=False,
        enable_online_enrichment=False,
        topic_trigger=fake_trigger,
        trigger_delay_seconds=0.01,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "一个足够具体、可以深挖的话题", lang="zh-CN")
    await pool.process_now("妮可")
    for _ in range(20):
        if delivered:
            break
        await asyncio.sleep(0.01)

    assert delivered == ["深搜期间隐私切换的话题"]
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_deepen_material_uses_derived_query_and_overrides_floor(monkeypatch):
    from main_logic.topic import pipeline as topic_pipeline

    async def fake_derive(*, interest, keywords, floor_angle, lang, **kwargs):
        assert interest == "文本世界模型"
        return "文本世界模型 幻觉 最新研究"

    async def fake_enrich(materials, **kwargs):
        out = []
        for m in materials:
            m = dict(m)
            m["material_hint"] = {"summary": f"deep:{m.get('deep_query')}"}
            m["online_used"] = True
            m["online_query"] = m.get("deep_query")
            m["online_angle"] = "最新研究综述"
            out.append(m)
        return out

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(topic_pipeline, "enrich_topic_materials_online", fake_enrich)

    pool = TopicHookPool(auto_schedule=False)
    material = {
        "interest": "文本世界模型",
        "keywords": ["文本世界模型", "幻觉"],
        "material_hint": {"summary": "floor"},
        "online_angle": "floor angle",
    }
    await pool._deepen_material("妮可", material, "zh-CN")

    assert material["deep_search_done"] is True
    assert material["deep_query"] == "文本世界模型 幻觉 最新研究"
    assert material["material_hint"] == {"summary": "deep:文本世界模型 幻觉 最新研究"}
    assert material["online_query"] == "文本世界模型 幻觉 最新研究"


@pytest.mark.asyncio
async def test_deepen_material_keeps_floor_when_deep_search_finds_nothing(monkeypatch):
    from main_logic.topic import pipeline as topic_pipeline

    async def fake_derive(**kwargs):
        return "some deep query"

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(
        topic_pipeline, "enrich_topic_materials_online", _async_identity_enrich
    )

    pool = TopicHookPool(auto_schedule=False)
    material = {"interest": "x", "keywords": ["x"], "material_hint": {"summary": "floor"}}
    await pool._deepen_material("妮可", material, "zh-CN")

    assert material["material_hint"] == {"summary": "floor"}  # floor preserved
    assert material["deep_query"] == "some deep query"


@pytest.mark.asyncio
async def test_deepen_material_idempotent_and_respects_disable(monkeypatch):
    from main_logic.topic import pipeline as topic_pipeline
    derive_calls = []
    enrich_calls = []

    async def fake_derive(**kwargs):
        derive_calls.append(1)
        return "q"

    async def fake_enrich(materials, **kwargs):
        enrich_calls.append([dict(m) for m in materials])
        return [dict(m, material_hint={"summary": "floor-online"}) for m in materials]

    monkeypatch.setattr(
        "main_logic.activity.llm_enrichment.derive_deep_search_query", fake_derive
    )
    monkeypatch.setattr(topic_pipeline, "enrich_topic_materials_online", fake_enrich)

    # deep-search disabled → never derives, but still runs floor online enrichment
    pool_off = TopicHookPool(auto_schedule=False, enable_deep_search=False)
    m1 = {"interest": "x", "keywords": ["x"]}
    await pool_off._deepen_material("n", m1, "zh")
    assert derive_calls == []
    assert len(enrich_calls) == 1
    assert m1["deep_search_done"] is True
    assert m1["material_hint"] == {"summary": "floor-online"}

    # online enrichment disabled → stays fully offline, including query derivation
    pool_online_off = TopicHookPool(
        auto_schedule=False,
        enable_online_enrichment=False,
    )
    m_offline = {"interest": "x", "keywords": ["x"]}
    await pool_online_off._deepen_material("n", m_offline, "zh")
    assert derive_calls == []
    assert len(enrich_calls) == 1
    assert "deep_search_done" not in m_offline

    # enabled → derives once; second call is a cached no-op
    pool_on = TopicHookPool(auto_schedule=False)
    m2 = {"interest": "x", "keywords": ["x"]}
    await pool_on._deepen_material("n", m2, "zh")
    await pool_on._deepen_material("n", m2, "zh")
    assert derive_calls == [1]
    assert len(enrich_calls) == 2
    assert m2["deep_search_done"] is True


# ── used-topic persistence failure visibility (issue #2528) ──────────────
#
# `_persist_used_topics` deliberately neither retries nor re-raises: losing
# one restart's worth of used-topic history only risks re-offering the same
# topic once, whereas raising would kill topic delivery outright on a
# read-only disk. But it logged at DEBUG, i.e. invisible at the production
# default of INFO, so a permanently unwritable state dir could not be
# diagnosed at all.


def test_used_topics_persist_failure_is_visible(tmp_path):
    import logging
    from unittest.mock import patch

    class _Sink(logging.Handler):
        def __init__(self):
            super().__init__(level=logging.DEBUG)
            self.records = []

        def emit(self, record):
            self.records.append(record)

    pool = TopicHookPool(
        auto_schedule=False,
        min_user_turns_for_topic=1,
        signal_store_path=tmp_path / "state" / "topic_signals.json",
    )
    assert pool._used_topics_path is not None
    with pool._used_topics_lock:
        pool._used_topics["妮可"].append({
            "used_at": time.time(), "hook_id_hash": "h", "interest_hash": "i",
        })

    log = logging.getLogger("N.E.K.O.Main.topic.pipeline")
    sink = _Sink()
    prior = log.level
    log.addHandler(sink)
    log.setLevel(logging.DEBUG)
    try:
        with patch("main_logic.topic.pipeline.atomic_write_json",
                   side_effect=OSError("simulated read-only state dir")):
            pool._persist_used_topics()  # Must not raise.
    finally:
        log.removeHandler(sink)
        log.setLevel(prior)

    # Assert WARNING level: collecting DEBUG would also pass logger.debug regression.
    warnings = [
        r.getMessage() for r in sink.records if r.levelno >= logging.WARNING
    ]
    assert any("used-history" in m for m in warnings), warnings


def test_analyzer_retry_delay_doubles_from_the_base_and_saturates_at_the_cap():
    # Pin constants too. Derived assertions such as _analyzer_retry_delay(2) == 2 * BASE
    # still pass if BASE becomes one second, effectively disabling backoff.
    # BASE deliberately equals heartbeat: first tier gives immediate retry for transient jitter.
    assert _ANALYZER_RETRY_BASE_SECONDS == 20.0
    assert _ANALYZER_RETRY_CAP_SECONDS == 1800.0

    pool = TopicHookPool(auto_schedule=False)
    assert pool._analyzer_retry_delay(1) == 20.0
    assert pool._analyzer_retry_delay(2) == 40.0
    assert pool._analyzer_retry_delay(3) == 80.0
    assert pool._analyzer_retry_delay(5) == 320.0
    assert pool._analyzer_retry_delay(7) == 1280.0
    # 20 * 2**7 = 2560 > cap.
    assert pool._analyzer_retry_delay(8) == 1800.0
    # Count grows after delay caps; exponent must not grow to overflow.
    assert pool._analyzer_retry_delay(500) == 1800.0
    # Defensive: requests before first failure should still never yield zero delay.
    assert pool._analyzer_retry_delay(0) == 20.0


@pytest.mark.asyncio
async def test_topic_pool_backs_off_instead_of_retrying_failed_analyzer_every_heartbeat():
    """A failing analyzer must not ride the 20s heartbeat forever.

    The analyzer returning None means "the call failed", not "no topic here"
    (that is an empty list, which takes the discard path). The failure keeps the
    character dirty so a transient blip recovers, and before the backoff that
    dirty flag meant one LLM call every 20s until the 12h signal retention
    starved it.
    """
    calls = []

    async def failing_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return None

    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    # First run when maturity window passes. First tier = heartbeat, allowing next tick:
    # free immediate retry for jitter; real backoff begins at second failure.
    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1

    await pool.process_ready_topics(now=base + 82, lang="zh-CN")
    assert len(calls) == 2
    assert "妮可" in pool._dirty  # Still dirty: deferred retry, not abandonment.

    # Second failure doubles to 40s; all intervening ticks must idle.
    for tick in (92, 110, 121):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
    assert len(calls) == 2

    # Third allowed after 82 + 40, then doubles to 80s.
    await pool.process_ready_topics(now=base + 123, lang="zh-CN")
    assert len(calls) == 3
    for tick in (143, 183, 202):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
    assert len(calls) == 3

    # Fourth after 123 + 80.
    await pool.process_ready_topics(now=base + 204, lang="zh-CN")
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_topic_pool_clears_analyzer_backoff_once_the_analyzer_answers():
    outcomes = [None, [{"interest": "恢复后的换工作话题", "relevance": 90}]]
    calls = []

    async def flaky_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return outcomes[min(len(calls) - 1, len(outcomes) - 1)]

    pool = TopicHookPool(
        analyzer=flaky_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1
    assert pool._analyzer_failures["妮可"] == 1
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(base + 81, abs=0.05)

    await pool.process_ready_topics(now=base + 82, lang="zh-CN")
    assert len(calls) == 2
    # Actual analyzer response resets count and gate; otherwise next transient failure
    # continues doubling from previous tier.
    assert "妮可" not in pool._analyzer_failures
    assert "妮可" not in pool._analyzer_retry_not_before
    assert pool.get_ready_materials("妮可")[0]["interest"] == "恢复后的换工作话题"


@pytest.mark.asyncio
async def test_topic_pool_empty_analyzer_result_is_an_answer_not_a_failure():
    """`[]` means "analysed, nothing worth saying" — it must not arm the backoff."""
    calls = []

    async def empty_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return []

    pool = TopicHookPool(
        analyzer=empty_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1
    assert "妮可" not in pool._analyzer_retry_not_before
    assert "妮可" not in pool._analyzer_failures


@pytest.mark.asyncio
async def test_topic_pool_analyzer_exception_arms_the_same_backoff_as_a_none_result():
    """A raising analyzer must back off exactly like one returning None.

    `_analyzer` is a constructor-injected callable whose contract never promised
    not to raise, and the default one reaches a third-party LLM client. Handling
    only the None path would leave a second route back into the 20s hot loop.
    """
    calls = []

    async def exploding_analyzer(*, lang, **kwargs):
        calls.append(lang)
        raise RuntimeError("provider said: 我最近一直在纠结要不要换工作")

    pool = TopicHookPool(
        analyzer=exploding_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(base + 81, abs=0.05)

    for tick in (62, 71, 80):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
    assert len(calls) == 1

    # Backoff still doubles: wait 40s after second failure, never reset to 20s.
    await pool.process_ready_topics(now=base + 82, lang="zh-CN")
    assert len(calls) == 2
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(base + 122, abs=0.05)


@pytest.mark.asyncio
async def test_topic_pool_analyzer_exception_log_omits_the_exception_message():
    """Provider error messages routinely echo the request body — the prompt."""
    class _Sink(logging.Handler):
        def __init__(self):
            super().__init__(level=logging.DEBUG)
            self.records = []

        def emit(self, record):
            self.records.append(record)

    secret = "我最近一直在纠结要不要换工作"

    async def exploding_analyzer(*, lang, **kwargs):
        raise RuntimeError(f"invalid request body: {secret}")

    pool = TopicHookPool(
        analyzer=exploding_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", secret)
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    log = logging.getLogger("N.E.K.O.Main.topic.pipeline")
    sink = _Sink()
    prior = log.level
    log.addHandler(sink)
    log.setLevel(logging.DEBUG)
    try:
        await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    finally:
        log.removeHandler(sink)
        log.setLevel(prior)

    messages = [r.getMessage() for r in sink.records]
    assert any("RuntimeError" in m for m in messages), messages
    assert not any(secret in m for m in messages), messages


@pytest.mark.asyncio
async def test_topic_pool_retry_window_anchors_at_the_tick_first_then_at_completion():
    """The two steps anchor differently, and both matter.

    Step 1 is the free immediate retry, so it anchors at the tick stamp and
    lands on the very next heartbeat — adding the call's runtime there would
    push a normal 8s timeout past that tick and delay recovery by a whole
    period. Step 2 onward is a real backoff, so it anchors at completion:
    otherwise the runtime (config read + client construction + the 8s timeout)
    is subtracted out of every window, and a failure slower than the delay
    would land already expired.
    """
    call_seconds = 0.05

    async def slow_failing_analyzer(*, lang, **kwargs):
        await asyncio.sleep(call_seconds)
        return None

    pool = TopicHookPool(
        analyzer=slow_failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    # First tier: exactly one heartbeat after start, excluding call duration.
    #
    # abs= essential: approx defaults relative tolerance 1e-6; Unix timestamps near 1.7e9
    # allow ±1700s, swallowing all call_seconds differences and passing a regression
    # anchoring first tier at completion again.
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(
        base + 61 + _ANALYZER_RETRY_BASE_SECONDS, abs=1e-3
    )

    await pool.process_ready_topics(now=base + 82, lang="zh-CN")
    # Tier two onward anchors at failure completion; these 50ms must appear.
    naive_deadline = base + 82 + _ANALYZER_RETRY_BASE_SECONDS * 2
    assert pool._analyzer_retry_not_before["妮可"] > naive_deadline
    assert pool._analyzer_retry_not_before["妮可"] >= naive_deadline + call_seconds * 0.8


@pytest.mark.asyncio
async def test_topic_pool_accumulated_purge_clears_the_analyzer_backoff():
    """An explicit purge is a user action; a stale retry window must not survive it.

    Otherwise a character sitting at the 30min cap goes quiet for the rest of
    that window after the user purges and starts talking again, with nothing on
    screen to explain the silence. Mirrors _purge_character_state, which has
    cleared this state from the start.
    """
    calls = []

    async def failing_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return None

    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1
    assert "妮可" in pool._analyzer_retry_not_before

    pool.purge_accumulated_signals("妮可")
    assert "妮可" not in pool._analyzer_retry_not_before
    assert "妮可" not in pool._analyzer_failures

    # Speech after purge analyzes normally once mature, unaffected by old deadlines.
    pool.note_user_message("妮可", "换个话题，我在学做菜")
    fresh = pool._signal_store.last_turn_at("妮可")
    assert fresh is not None
    await pool.process_ready_topics(now=fresh + 61, lang="zh-CN")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_topic_pool_discards_analyzer_failure_when_purge_lands_midflight():
    """A purge during the call wins: the failure must not re-arm the old window.

    Same rule the success path already follows when _purge_generation moved.
    """
    started = asyncio.Event()
    release = asyncio.Event()

    async def hanging_failing_analyzer(*, lang, **kwargs):
        started.set()
        await release.wait()
        return None

    pool = TopicHookPool(
        analyzer=hanging_failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    task = asyncio.create_task(pool.process_ready_topics(now=base + 61, lang="zh-CN"))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    pool.purge_accumulated_signals("妮可")
    release.set()
    await asyncio.wait_for(task, timeout=1.0)

    assert "妮可" not in pool._analyzer_retry_not_before
    assert "妮可" not in pool._analyzer_failures


@pytest.mark.asyncio
async def test_topic_pool_retry_window_absorbs_a_stale_tick_stamp():
    """A `now` that arrived stale must not eat the backoff either.

    The activity heartbeat stamps `ts` (tracker.py) and only reaches the topic
    pool after `await self._drain_context_prompt()`, a WebSocket push. Under
    backpressure that stamp lands seconds — potentially more than a whole
    backoff delay — in the past, which would write an already-expired deadline
    and hand the next heartbeat straight back into the hot loop.
    """
    async def failing_analyzer(*, lang, **kwargs):
        return None

    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")

    # First failure's free-retry tier anchors tick without compensation; stale-time compensation begins
    # at second failure, true backoff, so consume first tier first.
    await pool.process_now("妮可", lang="zh-CN", now=time.time())
    assert pool._analyzer_failures["妮可"] == 1

    staleness = 30.0
    stale_tick = time.time() - staleness
    await pool.process_now("妮可", lang="zh-CN", now=stale_tick)

    deadline = pool._analyzer_retry_not_before["妮可"]
    delay = _ANALYZER_RETRY_BASE_SECONDS * 2
    # Stale anchoring gives deadline=stale_tick+40, only ten seconds from now.
    assert deadline > stale_tick + delay + staleness * 0.8
    assert deadline >= time.time() + delay - 1.0


def test_elapsed_since_tick_floors_at_zero_for_an_injected_future_stamp():
    """Injected future `now` (tests, replayed ticks) must not rewind the window.

    Both terms have to be pinned negative to isolate the floor. Passing a
    freshly sampled `time.monotonic()` as `started_at` does not: the helper
    samples the same clock again, later, so the duration term is positive by
    however much the clock resolves. That is ~0 on Windows (GetTickCount64,
    ~15.6ms granularity, so both samples usually read identical) but strictly
    positive on Linux — the assertion would pass here and fail in CI.
    """
    pool = TopicHookPool(auto_schedule=False)
    future_tick = time.time() + 3600.0
    started_in_the_future = time.monotonic() + 3600.0
    assert pool._elapsed_since_tick(future_tick, started_in_the_future) == 0.0


@pytest.mark.asyncio
async def test_topic_pool_lazy_analyzer_iterable_that_raises_still_backs_off():
    """`Analyzer` returns an Iterable; a lazy one fails when consumed, not awaited.

    Draining it outside the failure handler puts the exception past the point
    where the previous failure state was already cleared, so the character
    would sit dirty with no retry deadline — the hot loop again, reached
    through the result-consumption path instead of the call path.
    """
    calls = []

    async def lazy_exploding_analyzer(*, lang, **kwargs):
        calls.append(lang)

        def _gen():
            yield {"interest": "第一条还正常", "relevance": 90}
            raise RuntimeError("provider stream broke mid-iteration")

        return _gen()

    pool = TopicHookPool(
        analyzer=lazy_exploding_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert len(calls) == 1
    assert pool._analyzer_failures["妮可"] == 1
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(
        base + 61 + _ANALYZER_RETRY_BASE_SECONDS, abs=1e-3
    )
    # Iterator failing midway must leave no partial material.
    assert pool.get_ready_materials("妮可") == []

    # Second failure enters real backoff; in-window ticks idle.
    await pool.process_ready_topics(now=base + 82, lang="zh-CN")
    assert len(calls) == 2
    for tick in (92, 110, 121):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_topic_pool_failure_count_does_not_survive_evidence_aging_out(tmp_path):
    """A count carried across a 12h gap would spend the next blip at the cap.

    When every signal ages out, `last_turn_at` goes None and the character is
    back to its initial state — that branch sits ahead of the backoff gate, so
    it is reachable while a deadline is armed. Keeping the count there means a
    corpus accumulated later starts its first transient failure at whatever
    step the old outage had climbed to, instead of at the free immediate retry.
    """
    calls = []

    async def failing_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return None

    path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
        signal_store_path=path,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    # Accumulate failure history to third tier.
    for tick, expected in ((61, 1), (82, 2), (123, 3)):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
        assert len(calls) == expected
    assert pool._analyzer_failures["妮可"] == 3

    # Entire evidence ages out (12h retention); this tick reaches last_turn_at is None only.
    pool._signal_store.clear("妮可")
    await pool.process_ready_topics(now=base + 3000, lang="zh-CN")
    assert len(calls) == 3
    assert "妮可" not in pool._analyzer_failures
    assert "妮可" not in pool._analyzer_retry_not_before

    # New corpus first failure regains free immediate retry, not old tier.
    pool.note_user_message("妮可", "换个话题，我最近在学做菜")
    fresh = pool._signal_store.last_turn_at("妮可")
    assert fresh is not None
    await pool.process_ready_topics(now=fresh + 61, lang="zh-CN")
    assert len(calls) == 4
    assert pool._analyzer_failures["妮可"] == 1
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(
        fresh + 61 + _ANALYZER_RETRY_BASE_SECONDS, abs=1e-3
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("use_async", [False, True])
async def test_global_purge_reaches_a_character_holding_only_backoff_state(use_async):
    """Backoff state can outlive both the store entry and the dirty flag.

    The readiness path drops the character from `_dirty` while its evidence is
    still short of the threshold; that evidence can then age out of the store.
    Neither set names it any more, so a global purge built from
    `names() | _dirty` would walk straight past an armed retry window.
    """
    async def failing_analyzer(*, lang, **kwargs):
        return None

    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None
    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert "妮可" in pool._analyzer_retry_not_before

    # Backoff state alone remains: neither dirty nor store data.
    pool._dirty.discard("妮可")
    pool._signal_store.clear("妮可")
    assert "妮可" not in pool._signal_store.names()
    assert "妮可" not in pool._dirty

    if use_async:
        await pool.purge_all_accumulated_signals_async()
    else:
        pool.purge_all_accumulated_signals()

    assert "妮可" not in pool._analyzer_retry_not_before
    assert "妮可" not in pool._analyzer_failures


@pytest.mark.asyncio
async def test_topic_pool_failure_count_ends_when_the_character_drops_below_ready():
    """The readiness exit is the other way out of the walk, and it must clear too.

    Sequence the aged-out branch alone does not cover: fail → signals fall
    below the readiness threshold → the rest expire → fresh corpus. The
    readiness exit discards the character from `_dirty`, which is exactly the
    set process_ready_topics walks, so the aged-out branch never revisits it —
    the count would survive to the fresh corpus and spend its first blip at
    the old step instead of on the free immediate retry.
    """
    calls = []

    async def failing_analyzer(*, lang, **kwargs):
        calls.append(lang)
        return None

    pool = TopicHookPool(
        analyzer=failing_analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=2,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    pool.note_user_message("妮可", "换工作这件事我反复想了好几周了")

    # Explicit timestamps let two turns prune separately; note_user_message uses time.time(),
    # adjacent calls hit same local clock tick, otherwise leaving nowhere for cutoff.
    store = pool._signal_store
    store.clear("妮可")
    first_at = time.time()
    store.note_turn("妮可", actor="user", text="我最近一直在纠结要不要换工作", now=first_at)
    store.note_turn("妮可", actor="user", text="换工作这件事我反复想了好几周了", now=first_at + 1.0)
    pool._dirty.add("妮可")
    base = store.last_turn_at("妮可")
    assert base == pytest.approx(first_at + 1.0, abs=1e-6)

    for tick, expected in ((61, 1), (82, 2), (123, 3)):
        await pool.process_ready_topics(now=base + tick, lang="zh-CN")
        assert len(calls) == expected
    assert pool._analyzer_failures["妮可"] == 3

    # Some old signals expire: valid turns fall below threshold, but evidence remains.
    # clear_until retains timestamp > cutoff; first timestamp as cutoff
    # removes first turn, retaining second.
    store.clear_until("妮可", timestamp=first_at)
    assert not store.is_ready("妮可")
    assert store.last_turn_at("妮可") is not None

    await pool.process_ready_topics(now=base + 204, lang="zh-CN")
    assert len(calls) == 3
    assert "妮可" not in pool._dirty
    # Crucial: clear now, or character leaves _dirty and expiry-cleanup branch never reaches it again.
    assert "妮可" not in pool._analyzer_failures
    assert "妮可" not in pool._analyzer_retry_not_before

    # Remaining signals expire, then new corpus arrives.
    store.clear("妮可")
    pool.note_user_message("妮可", "换个话题，我最近在学做菜")
    pool.note_user_message("妮可", "做菜比想象中费时间")
    fresh = pool._signal_store.last_turn_at("妮可")
    assert fresh is not None

    await pool.process_ready_topics(now=fresh + 61, lang="zh-CN")
    assert len(calls) == 4
    assert pool._analyzer_failures["妮可"] == 1
    assert pool._analyzer_retry_not_before["妮可"] == pytest.approx(
        fresh + 61 + _ANALYZER_RETRY_BASE_SECONDS, abs=1e-3
    )


@pytest.mark.asyncio
async def test_topic_pool_pre_purge_success_does_not_clear_post_purge_backoff():
    """A stale success must not wipe a window a replacement call already armed.

    Mirror of the seen_purge_generation guard on the failure path: a purge
    lands while an analysis is in flight, a post-purge call fails and arms a
    window, and only then does the pre-purge call return successfully. Clearing
    unconditionally there would hand the next tick a free extra request against
    the very evidence the purge replaced.
    """
    release_first = asyncio.Event()
    first_started = asyncio.Event()
    calls = []

    async def analyzer(*, lang, **kwargs):
        calls.append(lang)
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
            return [{"interest": "purge 之前那次分析的结果", "relevance": 90}]
        return None

    pool = TopicHookPool(
        analyzer=analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    # First analysis stuck in flight.
    slow = asyncio.create_task(pool.process_ready_topics(now=base + 61, lang="zh-CN"))
    await asyncio.wait_for(first_started.wait(), timeout=1.0)

    # Purge finishes, then second analysis on new evidence fails and arms backoff.
    pool.purge_accumulated_signals("妮可")
    pool.note_user_message("妮可", "换个话题，我最近在学做菜")
    fresh = pool._signal_store.last_turn_at("妮可")
    assert fresh is not None
    await pool.process_ready_topics(now=fresh + 61, lang="zh-CN")
    assert len(calls) == 2
    armed = pool._analyzer_retry_not_before["妮可"]

    # Release stale successful return now.
    release_first.set()
    await asyncio.wait_for(slow, timeout=1.0)

    assert pool._analyzer_retry_not_before.get("妮可") == armed
    assert pool._analyzer_failures.get("妮可") == 1
    # Stale result itself remains discarded.
    assert pool.get_ready_materials("妮可") == []


@pytest.mark.asyncio
async def test_topic_pool_success_still_clears_when_only_a_new_turn_arrived():
    """A new turn mid-flight discards the result but not the health signal.

    Only a purge blocks the clear. A success is proof the analyzer works, so a
    stale-by-sequence result must still end the streak — otherwise a chatty
    user could keep a recovered analyzer stuck behind an old window.
    """
    release = asyncio.Event()
    started = asyncio.Event()
    calls = []

    async def analyzer(*, lang, **kwargs):
        calls.append(lang)
        if len(calls) == 1:
            return None
        started.set()
        await release.wait()
        return [{"interest": "迟到但成功的结果", "relevance": 90}]

    pool = TopicHookPool(
        analyzer=analyzer,
        auto_schedule=False,
        min_user_turns_for_topic=1,
    )
    pool.note_user_message("妮可", "我最近一直在纠结要不要换工作")
    base = pool._signal_store.last_turn_at("妮可")
    assert base is not None

    await pool.process_ready_topics(now=base + 61, lang="zh-CN")
    assert pool._analyzer_failures["妮可"] == 1

    slow = asyncio.create_task(pool.process_ready_topics(now=base + 82, lang="zh-CN"))
    await asyncio.wait_for(started.wait(), timeout=1.0)
    pool.note_user_message("妮可", "顺便说，我今天还去跑步了")  # seq++
    release.set()
    await asyncio.wait_for(slow, timeout=1.0)

    assert len(calls) == 2
    assert "妮可" not in pool._analyzer_failures
    assert "妮可" not in pool._analyzer_retry_not_before
    assert pool.get_ready_materials("妮可") == []


def test_f0176_load_used_topics_ignores_nonfinite_and_out_of_range_used_at(tmp_path):
    import json
    import math
    import time

    signal_path = tmp_path / "topic_signals.json"
    used_path = tmp_path / "topic_signals.used_topics.json"
    now = time.time()
    used_path.write_text(
        '{"version": 1, "characters": {"妮可": ['
        '{"used_at": NaN, "hook_id": "h-nan"}, '
        '{"used_at": Infinity, "hook_id": "h-inf"}, '
        '{"used_at": -Infinity, "hook_id": "h-ninf"}, '
        '{"used_at": true, "hook_id": "h-bool"}, '
        '{"used_at": -1, "hook_id": "h-neg"}, '
        '{"used_at": 0, "hook_id": "h-zero"}, '
        f'{{"used_at": {10**400}, "hook_id": "h-huge"}}, '
        '{"used_at": 1e20, "hook_id": "h-far"}, '
        f'{{"used_at": {now}, "hook_id": "h-valid", "interest": "有效话题"}}'
        ']}}',
        encoding="utf-8",
    )

    pool = TopicHookPool(auto_schedule=False, signal_store_path=signal_path)
    records = pool._used_topics.get("妮可", [])
    assert len(records) == 1
    assert math.isfinite(records[0]["used_at"])
    assert records[0]["used_at"] == pytest.approx(now)


def test_f0176_prune_used_topics_drops_nonfinite_in_memory_record(tmp_path):
    import time

    signal_path = tmp_path / "topic_signals.json"
    pool = TopicHookPool(auto_schedule=False, signal_store_path=signal_path)
    now = time.time()
    with pool._used_topics_lock:
        pool._used_topics["妮可"] = [
            {"used_at": float("nan"), "weight": 1.0},
            {"used_at": float("inf"), "weight": 1.0},
            {"used_at": now, "weight": 1.0},
        ]

    today = pool._prune_used_topics("妮可", now=now)
    assert len(today) == 1
    assert today[0]["used_at"] == pytest.approx(now)
    assert len(pool._used_topics["妮可"]) == 1


def test_future_used_at_timestamps_are_ignored_until_clock_recovers():
    """F0175: future used_at from clock rollback must not stall the 4h trigger gap or daily quota."""
    pool = TopicHookPool(
        auto_schedule=False,
        daily_topic_limit=1,
        min_trigger_gap_seconds=4 * 3600,
    )
    now = 1_776_000_000.0
    with pool._used_topics_lock:
        pool._used_topics["妮可"] = [
            {
                "used_at": now + 3600.0,  # same-day future timestamp
                "weight": 1.0,
                "hook_id": "future-same-day",
                "interest": "同日未来话题",
                "keywords": ["未来"],
            },
            {
                "used_at": now + 8 * 3600.0,  # cross-day future timestamp
                "weight": 1.0,
                "hook_id": "future-next-day",
                "interest": "跨日未来话题",
                "keywords": ["跨日"],
            },
        ]

    assert pool._recent_used_topics("妮可", now=now) == []
    assert pool._seconds_until_next_topic_trigger("妮可", now=now) == 0.0
    assert pool._daily_quota_reached("妮可", now=now) is False
    assert pool._daily_quota_reached("妮可", now=now + 3600.0) is True


def test_load_used_topics_skips_overflow_and_non_finite_timestamps(tmp_path):
    """F0175: huge persisted integer or non-finite used_at must not break pool init."""
    from main_logic.topic.pipeline import _coerce_used_at, _topic_fingerprint

    assert _coerce_used_at({"used_at": 10**310}) is None
    assert _coerce_used_at({"used_at": float("inf")}) is None
    assert _coerce_used_at({"used_at": float("nan")}) is None

    signal_path = tmp_path / "topic_signals.json"
    used_topics_path = tmp_path / "topic_signals.used_topics.json"
    valid_ts = time.time() - 60.0
    payload = {
        "version": 1,
        "characters": {
            "妮可": [
                {"used_at": 10**310, "hook_id_hash": "overflow"},
                {"used_at": "inf", "hook_id_hash": "inf"},
                {"used_at": "nan", "hook_id_hash": "nan"},
                {"used_at": valid_ts, "hook_id_hash": "valid"},
            ]
        },
    }
    used_topics_path.write_text(json.dumps(payload), encoding="utf-8")

    pool = TopicHookPool(auto_schedule=False, signal_store_path=signal_path)
    assert [record["hook_id_hash"] for record in pool._used_topics["妮可"]] == [
        _topic_fingerprint("valid"),
    ]
    assert pool._used_topics["妮可"][0]["used_at"] == pytest.approx(valid_ts)


@pytest.mark.asyncio
@pytest.mark.parametrize("gate_kind", ["quota", "recent", "gap", "clear"])
async def test_run_trigger_rechecks_usage_gates_after_deepen_when_clock_catches_up(
    monkeypatch, gate_kind,
):
    """After _deepen_material awaits, quota/dedup/gap must be rechecked if clock caught up."""
    from main_logic.topic import pipeline as topic_pipeline

    base = datetime(2026, 6, 15, 12, 0).timestamp()
    clock = {"now": base}
    patch_module_clock(monkeypatch, topic_pipeline, time=lambda: clock["now"])

    triggered = []
    retry_calls = []
    delay_calls = []

    async def fake_trigger(*, character_name, material, lang):
        triggered.append(material["interest"])
        return True

    async def fake_deepen(self, name, material, lang):
        if gate_kind != "clear":
            clock["now"] = base + 15.0

    monkeypatch.setattr(TopicHookPool, "_deepen_material", fake_deepen)

    pool = TopicHookPool(
        auto_schedule=False,
        topic_trigger=fake_trigger,
        daily_topic_limit=1 if gate_kind == "quota" else 5,
        min_trigger_gap_seconds=4 * 3600 if gate_kind == "gap" else 0.0,
        min_user_turns_for_topic=1,
    )
    pool._reschedule_trigger_retry = lambda name, mat, lang: retry_calls.append(mat["hook_id"])
    pool._reschedule_trigger_after_delay = (
        lambda name, mat, lang, delay: delay_calls.append(delay)
    )

    with pool._used_topics_lock:
        pool._used_topics["妮可"] = [
            {
                "used_at": base + 10.0,
                "weight": 1.0,
                "hook_id": "same-hook" if gate_kind == "recent" else "other-hook",
                "interest": "同主题" if gate_kind == "recent" else "别的话题",
                "keywords": ["同词"] if gate_kind == "recent" else ["他词"],
            }
        ]

    material = {
        "hook_id": "same-hook",
        "status": "pending",
        "interest": "同主题",
        "keywords": ["同词"],
    }
    pool._materials["妮可"] = [material]

    await pool._run_trigger_when_available("妮可", material, "zh-CN")

    if gate_kind == "quota":
        assert triggered == []
        assert retry_calls == ["same-hook"]
        assert delay_calls == []
        assert material["status"] == "pending"
    elif gate_kind == "recent":
        assert triggered == []
        assert retry_calls == []
        assert delay_calls == []
        assert material["status"] == "skipped"
        assert pool._materials["妮可"] == []
    elif gate_kind == "gap":
        assert triggered == []
        assert retry_calls == []
        assert len(delay_calls) == 1
        assert delay_calls[0] == pytest.approx(4 * 3600 - 5.0)
        assert material["status"] == "pending"
    else:
        assert triggered == ["同主题"]
        assert retry_calls == []
        assert delay_calls == []
        assert material["status"] == "used"
