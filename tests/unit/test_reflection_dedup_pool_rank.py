# -*- coding: utf-8 -*-
"""
Persona-drift stopgap guards.

  - promotion merge pool: ranked by similarity to R (evidence fallback) before
    the whole-line token cut, so recently appended near-duplicates are seen
  - REFLECTION_PROMPT: relationship patterns rather than event accounts, watermark literals kept,
    existing-impressions slot present in every locale
  - synthesis duplicate check: nearest same-subject impressions shown, a valid
    skip absorbs the batch without a new reflection and without evidence,
    an unknown id falls back to a normal add, no vectors means no change
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


CHAR = "小天"

_LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


# ── fixtures ─────────────────────────────────────────────────────────


def _mock_cm(tmpdir: str):
    cm = MagicMock()
    cm.memory_dir = tmpdir
    character_data = (
        "主人", CHAR, {}, {}, {"human": "主人", "system": "SYS"}, {}, {}, {}, {},
    )
    cm.aget_character_data = AsyncMock(return_value=character_data)
    cm.get_character_data = MagicMock(return_value=character_data)
    api = {"model": "fake-model", "base_url": "http://fake", "api_key": "sk-fake"}
    cm.get_model_api_config = MagicMock(return_value=api)
    cm.aget_model_api_config = AsyncMock(return_value=api)
    return cm


def _install(tmpdir: str):
    from memory.event_log import EventLog
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    cm = _mock_cm(tmpdir)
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
        re = ReflectionEngine(fs, pm, event_log=event_log)
        re._config_manager = cm
    return fs, pm, re


_AXES = ("晚安", "咖啡", "猫粮")
_MODEL_ID = "fake-model"


def _vector_for(text: str) -> list[float]:
    """One axis per topic keyword; anything else lands on the spare axis."""
    vec = [0.0] * (len(_AXES) + 1)
    for i, word in enumerate(_AXES):
        if word in text:
            vec[i] = 1.0
    if not any(vec):
        vec[-1] = 1.0
    return vec


def _stamp(entry: dict) -> dict:
    """Give an entry the cache the embedding worker would have written."""
    from memory.embeddings import stamp_embedding_fields

    stamp_embedding_fields(entry, _vector_for(entry["text"]), entry["text"], _MODEL_ID)
    return entry


class _FakeEmbeddingService:
    """Deterministic stand-in for the shared embedding model."""

    def __init__(self, *, available: bool = True):
        self._available = available
        self.embedded: list[str] = []

    def is_disabled(self) -> bool:
        return False

    def is_available(self) -> bool:
        return self._available

    def model_id(self) -> str | None:
        return _MODEL_ID if self._available else None

    async def embed_batch(self, texts, **_kw):
        self.embedded.extend(texts)
        return [_vector_for(t) for t in texts]


def _patch_vectors(service: _FakeEmbeddingService):
    return patch("memory.embeddings.get_embedding_service", return_value=service)


def _persona_entry(eid: str, text: str, *, rein: float = 0.0,
                   protected: bool = False, embedded: bool = True,
                   **extra) -> dict:
    now = datetime.now().isoformat(timespec="seconds")
    entry = {
        "id": eid, "text": text,
        "reinforcement": rein, "disputation": 0.0,
        "rein_last_signal_at": now if rein else None,
        "disp_last_signal_at": None,
        "sub_zero_days": 0, "user_fact_reinforce_count": 0,
        "merged_from_ids": [], "protected": protected,
        "suppress": False, "suppressed_at": None, "recent_mentions": [],
        "source": "character_card" if protected else "reflection",
        "source_id": None,
    }
    entry.update(extra)
    return _stamp(entry) if embedded else entry


def _reflection(rid: str, text: str, *, status: str = "confirmed",
                rein: float = 1.0, entity: str = "relationship",
                embedded: bool = True, **extra) -> dict:
    now = datetime.now().isoformat(timespec="seconds")
    entry = {
        "id": rid, "text": text, "entity": entity, "status": status,
        "source_fact_ids": [], "created_at": now,
        "feedback": None, "next_eligible_at": now,
        "reinforcement": rein, "disputation": 0.0,
        "rein_last_signal_at": now, "disp_last_signal_at": None,
    }
    entry.update(extra)
    return _stamp(entry) if embedded else entry


def _write_json(tmpdir: str, filename: str, data) -> None:
    char_dir = os.path.join(tmpdir, CHAR)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, filename), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _read_json(tmpdir: str, filename: str):
    with open(os.path.join(tmpdir, CHAR, filename), encoding="utf-8") as f:
        return json.load(f)


def _facts(n: int = 5, *, topic: str = "晚安", **extra) -> list[dict]:
    rows = []
    for i in range(n):
        row = {
            "id": f"f{i}", "text": f"主人第{i}次睡前对小天说{topic}",
            "entity": "relationship", "importance": 7, "absorbed": False,
        }
        row.update(extra)
        rows.append(row)
    return rows


def _llm(answer: dict, captured: list[str]):
    async def _fake(api_config, prompt, **_kw):
        captured.append(prompt)
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0
    return patch("memory.thinking_llm.ainvoke_thinking", _fake)


def _pool_lines(prompt: str) -> list[str]:
    return [
        line for line in prompt.splitlines()
        if line.startswith("[persona.") or line.startswith("[reflection.")
    ]


# ── 1. promotion merge pool ranking ──────────────────────────────────


@pytest.mark.asyncio
async def test_promotion_pool_keeps_newest_similar_entry_under_budget(tmp_path):
    """The near-duplicate appended last must survive the token cut."""
    _fs, _pm, re = _install(str(tmp_path))
    filler = [
        ("relationship", _persona_entry(
            f"old_{i:03d}", f"主人提过一件无关的小事，编号 {i:03d}，内容是天气和路况",
            rein=3.0,
        ))
        for i in range(120)
    ]
    newest = ("relationship", _persona_entry(
        "new_dup", "主人每晚睡前都会对小天说晚安", rein=0.1,
    ))
    R = _reflection("ref_R", "主人睡前总会跟小天道晚安", rein=2.5)
    captured: list[str] = []
    service = _FakeEmbeddingService()
    with _patch_vectors(service), \
         patch("config.PERSONA_MERGE_POOL_MAX_TOKENS", 300), \
         _llm({"action": "promote_fresh"}, captured):
        await re._allm_call_promotion_merge(
            R, filler + [newest], [], CHAR, "主人",
        )
    lines = _pool_lines(captured[0])
    assert lines, "pool rendered no rows"
    assert lines[0].startswith("[persona.relationship.new_dup]")
    # Budget is respected and cut on whole lines only.
    assert len(lines) < len(filler)
    assert all(line.endswith(")") for line in lines)


@pytest.mark.asyncio
@pytest.mark.parametrize("giant_rein", [9.0, 0.5], ids=["ranked_first", "ranked_middle"])
async def test_promotion_pool_skips_a_row_larger_than_the_whole_budget(tmp_path, giant_rein):
    """No truncated copy (merge_into would rewrite the target from it), and an
    oversized row ranked mid-pool must not hide the smaller rows behind it."""
    from utils.tokenize import count_tokens

    _fs, _pm, re = _install(str(tmp_path))
    # Same topic vector as `near`; evidence breaks the tie and sets its rank.
    giant = ("relationship", _persona_entry(
        "giant", "主人睡前说晚安。" + "很长的导入备注" * 400, rein=giant_rein,
    ))
    near = ("relationship", _persona_entry("near", "主人每晚对小天说晚安", rein=1.0))
    other = ("relationship", _persona_entry("other", "主人喜欢咖啡", rein=1.0))
    R = _reflection("ref_R", "主人睡前总会跟小天道晚安", rein=2.5)
    captured: list[str] = []
    with _patch_vectors(_FakeEmbeddingService()), \
         patch("config.PERSONA_MERGE_POOL_MAX_TOKENS", 300), \
         _llm({"action": "promote_fresh"}, captured):
        await re._allm_call_promotion_merge(
            R, [giant, near, other], [], CHAR, "主人",
        )
    lines = _pool_lines(captured[0])
    assert [line.split("]")[0] for line in lines] == [
        "[persona.relationship.near", "[persona.relationship.other",
    ]
    assert count_tokens("\n".join(lines)) <= 300


@pytest.mark.asyncio
async def test_promotion_pool_falls_back_to_evidence_order_without_vectors(tmp_path):
    _fs, _pm, re = _install(str(tmp_path))
    persona_pool = [
        ("master", _persona_entry("p_low", "主人喜欢咖啡", rein=0.5)),
        ("master", _persona_entry("p_high", "主人喜欢猫粮广告", rein=3.0)),
    ]
    reflection_pool = [_reflection("ref_mid", "主人常说晚安", rein=1.5)]
    R = _reflection("ref_R", "主人喜欢喝咖啡", rein=2.5)
    captured: list[str] = []
    with _patch_vectors(_FakeEmbeddingService(available=False)), \
         _llm({"action": "promote_fresh"}, captured):
        await re._allm_call_promotion_merge(
            R, persona_pool, reflection_pool, CHAR, "主人",
        )
    order = [line.split("]")[0] for line in _pool_lines(captured[0])]
    assert order == [
        "[persona.master.p_high", "[reflection.ref_mid", "[persona.master.p_low",
    ]


@pytest.mark.asyncio
async def test_promotion_pool_puts_unembeddable_rows_after_ranked_rows(tmp_path):
    _fs, _pm, re = _install(str(tmp_path))
    service = _FakeEmbeddingService()
    rows = [
        ("master", _persona_entry("p_novec", "还没回填向量的条目", rein=9.0,
                                  embedded=False)),
        ("master", _persona_entry("p_far", "主人喜欢猫粮", rein=5.0)),
        ("master", _persona_entry("p_near", "主人喜欢咖啡", rein=0.2)),
    ]
    R = _reflection("ref_R", "主人每天喝咖啡", rein=2.5)
    with _patch_vectors(service):
        ranked = await re._arank_promotion_pool(R, rows, datetime.now())
    assert [e["id"] for _, e in ranked] == ["p_near", "p_far", "p_novec"]


@pytest.mark.asyncio
async def test_similarity_embeds_queries_but_only_reads_cached_candidates():
    """Candidates never go through the shared model; queries may."""
    from memory.reflection.similarity import ascore_against_queries

    service = _FakeEmbeddingService()
    cached = _stamp({"id": "c", "text": "主人喜欢咖啡"})
    stale = {"id": "n", "text": "主人睡前说晚安"}
    cached_query = _stamp({"id": "q1", "text": "咖啡真香"})
    with _patch_vectors(service):
        scores = await ascore_against_queries(
            [cached_query, {"id": "q2", "text": "又是咖啡"}], [cached, stale],
        )
    assert scores is not None
    assert scores[0] == pytest.approx(1.0) and scores[1] is None
    assert service.embedded == ["又是咖啡"]


# ── 2. reflection prompt wording ─────────────────────────────────────


def test_reflection_prompt_locales_keep_watermarks():
    from config.prompts.prompts_memory import (
        REFLECTION_EXISTING_IMPRESSIONS_NOTE,
        REFLECTION_PROMPT,
    )

    assert set(REFLECTION_PROMPT) == set(_LOCALES)
    assert set(REFLECTION_EXISTING_IMPRESSIONS_NOTE) == set(_LOCALES)
    for lang in _LOCALES:
        text = REFLECTION_PROMPT[lang]
        assert "======以下为事实======" in text, lang
        assert "======以上为事实======" in text, lang
        assert "======以上为事实======\n\n{EXISTING_IMPRESSIONS_BLOCK}" in text, lang
        assert "{RELATED_CONTEXT_BLOCK}" in text, lang
        note = REFLECTION_EXISTING_IMPRESSIONS_NOTE[lang]
        assert '"skip": true' in note and '"covered_by"' in note, lang
    # The abstract relationship example that seeded hollow lines is gone.
    assert "两人长期互相依赖" not in REFLECTION_PROMPT["zh"]
    assert "兩人長期互相依賴" not in REFLECTION_PROMPT["zh-TW"]
    assert "long-term mutual reliance" not in REFLECTION_PROMPT["en"]
    assert "高层次的反思洞察" not in REFLECTION_PROMPT["zh"]
    # The pattern tie-break stays.
    assert "拿不准时请倾向选 pattern" in REFLECTION_PROMPT["zh"]
    assert "When unsure, prefer pattern" in REFLECTION_PROMPT["en"]


def test_reflection_prompt_asks_for_patterns_not_event_accounts():
    """A reflection sums up how the two relate; what happened once is a fact.
    The ban on hollow labels and its bad example stay."""
    from config.prompts.prompts_memory import REFLECTION_PROMPT as PROMPT

    for lang, level in {'zh': '某一次事件的经过', 'zh-TW': '某一次事件的經過', 'en': 'the account of a single event', 'ja': 'ある一回の出来事の経緯', 'ko': '어느 한 번의 사건 경위', 'ru': 'рассказ об одном событии', 'es': 'el relato de un solo suceso', 'pt': 'o relato de um único acontecimento'}.items():
        text = PROMPT[lang]
        assert level in text, lang
        for old in {'zh': ['写清发生了什么', '必须落在具体的事和原话上'], 'zh-TW': ['寫清發生了什麼', '必須落在具體的事和原話上'], 'en': ['state what actually happened', 'must rest on a concrete event'], 'ja': ['実際に何があったかを書くこと', '具体的な出来事と実際の言葉に基づくこと'], 'ko': ['실제로 무슨 일이 있었는지를 쓰세요', '구체적인 사건과 실제 한 말에 근거해야'], 'ru': ['что именно произошло, а не абстрактный вывод', 'должны опираться на конкретное событие'], 'es': ['lo que realmente pasó, no una conclusión abstracta', 'deben apoyarse en un suceso concreto'], 'pt': ['o que realmente aconteceu, não uma conclusão abstrata', 'devem se apoiar em um acontecimento concreto']}[lang]:
            assert old not in text, (lang, old)
    assert '"形成了……默契/模式"' in PROMPT['zh'] and '反例：「两人形成了互相关心的默契」' in PROMPT['zh']
    assert 'formed a tacit understanding / pattern of' in PROMPT['en']
    # The output template models the field too.
    for lang, old in {
        'zh': '具体发生了什么（主语写名字）', 'zh-TW': '具體發生了什麼（主語寫名字）',
        'en': 'what concretely happened', 'ja': '具体的に何があったか', 'ko': '구체적으로 무슨 일이 있었는지',
        'ru': 'что конкретно произошло', 'es': 'qué pasó concretamente', 'pt': 'o que aconteceu concretamente',
    }.items():
        assert old not in PROMPT[lang], lang
    # A new instance of a known pattern is covered, not a new reflection.
    from config.prompts.prompts_memory import REFLECTION_EXISTING_IMPRESSIONS_NOTE as NOTE
    for lang, old in {
        'zh': '新的事、新的原话', 'zh-TW': '新的事、新的原話', 'en': 'a new event, new words actually said',
        'ja': '新しい出来事、新しい実際の発言', 'ko': '새로운 사건, 새로 한 말', 'ru': 'новое событие, новые реально сказанные слова',
        'es': 'un suceso nuevo, palabras nuevas', 'pt': 'um acontecimento novo, palavras novas',
    }.items():
        assert old not in NOTE[lang], lang
        assert '"skip": true' in NOTE[lang] and '"covered_by"' in NOTE[lang], lang


# ── 3. synthesis duplicate check ─────────────────────────────────────


async def _seed_backoff(re, facts: list[dict]) -> str:
    from memory.reflection import _reflection_id_from_facts

    key = _reflection_id_from_facts(sorted(f["id"] for f in facts))
    await re._abump_synth_backoff(CHAR, key, "seed")
    return key


@pytest.mark.asyncio
async def test_synthesis_skip_into_reflection_absorbs_without_new_or_evidence(tmp_path):
    tmpdir = str(tmp_path)
    facts = _facts()
    _write_json(tmpdir, "facts.json", facts)
    existing = _reflection("ref_old", "主人每晚睡前都会对小天说晚安", rein=1.25)
    _write_json(tmpdir, "reflections.json", [existing])
    _fs, _pm, re = _install(tmpdir)
    backoff_key = await _seed_backoff(re, facts)
    captured: list[str] = []
    answer = {
        "skip": True, "covered_by": "reflection.ref_old",
        "entity": "relationship", "reflection": "主人又说了晚安",
        "temporal_scope": "pattern", "event_when": None,
    }
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, captured), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert created == []
    prompt = captured[0]
    assert "======以下为已有印象======" in prompt
    assert "======以上为已有印象======" in prompt
    assert "[reflection.ref_old] 主人每晚睡前都会对小天说晚安" in prompt
    assert "{EXISTING_IMPRESSIONS_BLOCK}" not in prompt

    stored = _read_json(tmpdir, "reflections.json")
    assert [r["id"] for r in stored] == ["ref_old"]
    assert stored[0]["covered_fact_ids"] == [f["id"] for f in facts]
    # User decision: restating an impression must not raise its score.
    assert stored[0]["reinforcement"] == 1.25
    assert stored[0]["rein_last_signal_at"] == existing["rein_last_signal_at"]
    assert all(f["absorbed"] for f in _read_json(tmpdir, "facts.json"))
    assert backoff_key not in await re._aload_synth_backoff(CHAR)


@pytest.mark.asyncio
async def test_synthesis_skip_into_persona_records_ids_without_evidence(tmp_path):
    tmpdir = str(tmp_path)
    facts = _facts()
    _write_json(tmpdir, "facts.json", facts)
    _write_json(tmpdir, "persona.json", {
        "relationship": {"facts": [
            _persona_entry("prom_night", "主人睡前会对小天说晚安", rein=0.75),
        ]},
    })
    _fs, pm, re = _install(tmpdir)
    captured: list[str] = []
    answer = {"skip": True, "covered_by": "[persona.relationship.prom_night]"}
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, captured), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert created == []
    assert not os.path.exists(os.path.join(tmpdir, CHAR, "reflections.json")) or \
        _read_json(tmpdir, "reflections.json") == []
    entry = _read_json(tmpdir, "persona.json")["relationship"]["facts"][0]
    assert entry["covered_fact_ids"] == [f["id"] for f in facts]
    assert entry["reinforcement"] == 0.75
    assert all(f["absorbed"] for f in _read_json(tmpdir, "facts.json"))


@pytest.mark.asyncio
async def test_synthesis_skip_with_unknown_id_falls_back_to_new_reflection(tmp_path):
    tmpdir = str(tmp_path)
    facts = _facts()
    _write_json(tmpdir, "facts.json", facts)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "主人每晚睡前都会对小天说晚安"),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = {
        "skip": True, "covered_by": "reflection.ref_not_shown",
        "entity": "relationship", "relation_type": "dynamic",
        "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}
    assert created[0]["id"] in stored
    assert "covered_fact_ids" not in stored["ref_old"]


@pytest.mark.asyncio
async def test_synthesis_without_vectors_keeps_old_prompt_and_ignores_skip(tmp_path):
    tmpdir = str(tmp_path)
    facts = _facts()
    _write_json(tmpdir, "facts.json", facts)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "主人每晚睡前都会对小天说晚安"),
    ])
    _fs, pm, re = _install(tmpdir)
    captured: list[str] = []
    answer = {
        "skip": True, "covered_by": "reflection.ref_old",
        "entity": "relationship", "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }
    persona_reads = AsyncMock(side_effect=pm.aget_persona)
    with _patch_vectors(_FakeEmbeddingService(available=False)), \
         _llm(answer, captured), \
         patch.object(pm, "aget_persona", persona_reads), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    prompt = captured[0]
    assert "已有印象" not in prompt
    assert "{EXISTING_IMPRESSIONS_BLOCK}" not in prompt
    assert "======以上为事实======\n\n请基于这些事实" in prompt
    assert len(created) == 1
    # The existing-impressions block loads nothing when vectors are off; the
    # two persona reads are the retired-restatement check (identical text)
    # and its recheck under the save lock.
    assert persona_reads.await_count == 2


@pytest.mark.asyncio
async def test_synthesis_without_query_vectors_shows_no_impressions(tmp_path):
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "主人每晚睡前都会对小天说晚安"),
    ])
    _fs, _pm, re = _install(tmpdir)
    service = _FakeEmbeddingService()

    async def _no_vectors(texts, **_kw):
        return [None] * len(texts)

    service.embed_batch = _no_vectors
    captured: list[str] = []
    answer = {
        "entity": "relationship", "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }
    with _patch_vectors(service), _llm(answer, captured), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert "已有印象" not in captured[0]
    assert len(created) == 1


@pytest.mark.asyncio
async def test_existing_impressions_stay_inside_subject_and_active(tmp_path):
    from memory.scopes import MemorySubject

    tmpdir = str(tmp_path)
    group = MemorySubject.group_chat("qq", "7788")
    other = MemorySubject.group_chat("qq", "9999")
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_same", "群里大家睡前说晚安", **group.as_entry_fields()),
        _reflection("ref_other", "另一个群睡前说晚安", **other.as_entry_fields()),
        _reflection("ref_legacy", "主人睡前说晚安"),
        _reflection("ref_denied", "群里睡前说晚安被否认", status="denied",
                    **group.as_entry_fields()),
        _reflection("ref_promoted", "群里每晚有人道晚安", status="promoted",
                    **group.as_entry_fields()),
    ])
    _write_json(tmpdir, "persona.json", {
        group.persona_section_key: {"facts": [
            _persona_entry("p_same", "群友睡前总说晚安", **group.as_entry_fields()),
            # The live copy that promoting ref_promoted wrote; it stands in
            # for the historical reflection row.
            _persona_entry("p_promoted_copy", "群里每晚有人道晚安",
                           source_id="ref_promoted", **group.as_entry_fields()),
            _persona_entry("p_card", "设定：睡前说晚安", protected=True,
                           **group.as_entry_fields()),
        ]},
        other.persona_section_key: {"facts": [
            _persona_entry("p_other", "别的群友睡前说晚安", **other.as_entry_fields()),
        ]},
        "relationship": {"facts": [
            _persona_entry("p_legacy", "主人睡前对小天说晚安"),
        ]},
    })
    _fs, _pm, re = _install(tmpdir)
    batch = _facts(**group.as_entry_fields())
    with _patch_vectors(_FakeEmbeddingService()):
        block, candidates = await re._build_existing_impressions_block(
            CHAR, batch, subject=group, prompt_lang="zh",
        )
        _legacy_block, legacy_candidates = await re._build_existing_impressions_block(
            CHAR, _facts(), subject=None, prompt_lang="zh",
        )
    assert set(candidates) == {
        "reflection.ref_same",
        f"persona.{group.persona_section_key}.p_same",
        f"persona.{group.persona_section_key}.p_promoted_copy",
    }
    assert block.startswith("======以下为已有印象======\n")
    assert set(legacy_candidates) == {
        "reflection.ref_legacy", "persona.relationship.p_legacy",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["reflection", "persona"])
async def test_synthesis_skip_falls_back_when_target_rewritten_meanwhile(tmp_path, kind):
    """Refinement may rewrite the target while the LLM judges the old text."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    if kind == "reflection":
        _write_json(tmpdir, "reflections.json", [
            _reflection("ref_old", "主人每晚睡前都会对小天说晚安"),
        ])
        key = "reflection.ref_old"
    else:
        _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
            _persona_entry("prom_night", "主人睡前会对小天说晚安"),
        ]}})
        key = "persona.relationship.prom_night"
    _fs, pm, re = _install(tmpdir)
    answer = {
        "skip": True, "covered_by": key,
        "entity": "relationship", "relation_type": "dynamic",
        "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }

    async def _llm_rewrites_target(api_config, prompt, **_kw):
        if kind == "reflection":
            rows = _read_json(tmpdir, "reflections.json")
            rows[0]["text"] = "主人只在周末对小天说晚安"
            _write_json(tmpdir, "reflections.json", rows)
        else:
            persona = await pm.aget_persona(CHAR)
            persona["relationship"]["facts"][0]["text"] = "主人只在周末对小天说晚安"
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0

    with _patch_vectors(_FakeEmbeddingService()), \
         patch("memory.thinking_llm.ainvoke_thinking", _llm_rewrites_target), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    if kind == "reflection":
        old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_old"]
    else:
        old = (await pm.aget_persona(CHAR))["relationship"]["facts"][0]
    assert "covered_fact_ids" not in old


def _retired(issue: str | None = None) -> dict:
    marker = {"at": datetime.now().isoformat(timespec="seconds"), "reason": "空洞"}
    if issue:
        marker["issue"] = issue
    return {"permanent_suppression": marker}


@pytest.mark.asyncio
async def test_existing_impressions_leave_out_permanently_suppressed_entries(tmp_path):
    """An entry introspection retired no longer reaches the model; offering it
    as "already covered" would swallow a fresh fact into a hollow line."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_live", "主人睡前说晚安"),
        _reflection("ref_retired", "两人睡前道晚安形成了默契", **_retired()),
    ])
    _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
        _persona_entry("p_live", "主人睡前对小天说晚安"),
        _persona_entry("p_retired", "道晚安体现了两人的纽带", **_retired()),
    ]}})
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()):
        _block, candidates = await re._build_existing_impressions_block(
            CHAR, _facts(), subject=None, prompt_lang="zh",
        )
    assert set(candidates) == {"reflection.ref_live", "persona.relationship.p_live"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["reflection", "persona"])
async def test_synthesis_skip_falls_back_when_target_suppressed_meanwhile(tmp_path, kind):
    """Introspection may retire the target while the LLM judges the batch:
    the skip is rechecked under the lock and the batch becomes a normal new
    reflection instead of vanishing into a suppressed line."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    if kind == "reflection":
        _write_json(tmpdir, "reflections.json", [
            _reflection("ref_old", "主人每晚睡前都会对小天说晚安"),
        ])
        key = "reflection.ref_old"
    else:
        _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
            _persona_entry("prom_night", "主人睡前会对小天说晚安"),
        ]}})
        key = "persona.relationship.prom_night"
    _fs, pm, re = _install(tmpdir)
    answer = {
        "skip": True, "covered_by": key,
        "entity": "relationship", "relation_type": "dynamic",
        "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }

    async def _llm_target_retired(api_config, prompt, **_kw):
        assert key in prompt, "夹具失效：目标没有进候选"
        if kind == "reflection":
            rows = _read_json(tmpdir, "reflections.json")
            rows[0].update(_retired())
            _write_json(tmpdir, "reflections.json", rows)
        else:
            persona = await pm.aget_persona(CHAR)
            persona["relationship"]["facts"][0].update(_retired())
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0

    with _patch_vectors(_FakeEmbeddingService()), \
         patch("memory.thinking_llm.ainvoke_thinking", _llm_target_retired), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1, "目标被压制后应退回正常新增"
    if kind == "reflection":
        old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_old"]
    else:
        old = (await pm.aget_persona(CHAR))["relationship"]["facts"][0]
    assert "covered_fact_ids" not in old


def _new_reflection_answer(text: str) -> dict:
    return {
        "entity": "relationship", "relation_type": "dynamic",
        "reflection": text, "temporal_scope": "pattern", "event_when": None,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["reflection", "persona"])
async def test_synthesis_restating_a_retired_line_is_stored_retired(tmp_path, kind):
    """A new reflection that restates a line introspection retired would sit
    in the prompt until next week's run; it is stored already suppressed,
    and its facts are still absorbed (they stay recallable as facts)."""
    tmpdir = str(tmp_path)
    facts = _facts()
    _write_json(tmpdir, "facts.json", facts)
    if kind == "reflection":
        _write_json(tmpdir, "reflections.json", [
            _reflection("ref_hollow", "两人睡前道晚安形成了默契", **_retired("hollow")),
        ])
        key = "reflection.ref_hollow"
    else:
        _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
            _persona_entry("p_hollow", "睡前道晚安体现了两人的纽带", **_retired("hollow")),
        ]}})
        key = "persona.relationship.p_hollow"
    _fs, _pm, re = _install(tmpdir)
    answer = _new_reflection_answer("两人每晚互道晚安形成了深厚默契")
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}[created[0]["id"]]
    assert stored["permanent_suppression"]["restates"] == key
    assert all(f["absorbed"] for f in _read_json(tmpdir, "facts.json"))


@pytest.mark.asyncio
async def test_synthesis_unrelated_to_retired_lines_stays_live(tmp_path):
    """The check is near-paraphrase only: a retired line on another topic
    leaves the new reflection alone."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_hollow", "两人喝咖啡形成了默契", **_retired("hollow")),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = _new_reflection_answer("主人连着几晚睡前对小天说晚安")
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}[created[0]["id"]]
    assert "permanent_suppression" not in stored


@pytest.mark.asyncio
@pytest.mark.parametrize("issue", ["stale", "contradiction", "card_conflict", None])
async def test_restating_a_line_retired_as_stale_is_new_information(tmp_path, issue):
    """A line retired as outdated, contradicted or off-card (or with no issue
    recorded) can become true again: the same words backed by fresh facts
    are kept live."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "主人每晚睡前都会对小天说晚安", **_retired(issue)),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = _new_reflection_answer("主人每晚睡前都会对小天说晚安")
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}[created[0]["id"]]
    assert "permanent_suppression" not in stored


@pytest.mark.asyncio
@pytest.mark.parametrize("times, expected", [
    (["2026-10-01T09:00:00", "2026-09-15T08:00:00+00:00", "2026-10-20T10:00:00",
      "2026-10-02T00:00:00", "2026-10-03T00:00:00"],
     datetime.fromisoformat("2026-09-15T08:00:00+00:00").astimezone().replace(tzinfo=None)),
    (["2026-10-01T09:00:00", None, "2026-10-20T10:00:00",
      "2026-10-02T00:00:00", "2026-10-03T00:00:00"], None),
])
async def test_synthesis_records_when_its_oldest_fact_was_noted(tmp_path, times, expected):
    """The render reopens a line retired as stale only for a reflection whose
    every fact postdates the retirement, so synthesis records the oldest
    fact's time (its own created_at is just when synthesis ran); one fact
    without a time leaves it unknown."""
    tmpdir = str(tmp_path)
    facts = _facts()
    for row, at in zip(facts, times):
        if at:
            row["created_at"] = at
    _write_json(tmpdir, "facts.json", facts)
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()), _llm(_new_reflection_answer("两人每晚互道晚安"), []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}[created[0]["id"]]
    assert stored["source_facts_oldest_at"] == (expected.isoformat() if expected else None)


def _stale_since(days: int, issue: str = "stale") -> dict:
    at = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    return {"permanent_suppression": {"at": at, "reason": "x", "issue": issue}}


def _facts_since(days: int) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


@pytest.mark.asyncio
async def test_existing_impressions_leave_out_reflections_hidden_behind_a_retired_persona_line(tmp_path):
    """A reflection the render hides because it repeats a retired persona
    line is no live impression: offering it as "already covered" would
    swallow the very facts that would bring a stale line back."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "主人住在北京", source_facts_oldest_at=_facts_since(5)),
        _reflection("ref_new", "主人住在北京", source_facts_oldest_at=_facts_since(1)),
        _reflection("ref_hollow", "两人形成了默契", source_facts_oldest_at=_facts_since(1)),
        _reflection("ref_live", "主人睡前说晚安"),
    ])
    _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
        _persona_entry("p_stale", "主人住在北京", **_stale_since(3)),
        # Retired for its wording: hidden even with facts newer than that.
        _persona_entry("p_hollow", "两人形成了默契", **_stale_since(3, "hollow")),
    ]}})
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()):
        _block, candidates = await re._build_existing_impressions_block(
            CHAR, _facts(), subject=None, prompt_lang="zh",
        )
    assert set(candidates) == {"reflection.ref_new", "reflection.ref_live"}


@pytest.mark.asyncio
async def test_synthesis_skip_falls_back_when_its_line_is_retired_in_persona_meanwhile(tmp_path):
    """Introspection may retire the persona line a candidate repeats while
    the LLM judges the batch; the render then hides the candidate, so the
    recheck under the lock turns the skip into a normal new reflection."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    text = "主人每晚睡前都会对小天说晚安"
    _write_json(tmpdir, "reflections.json", [_reflection("ref_old", text)])
    _fs, pm, re = _install(tmpdir)
    answer = {
        "skip": True, "covered_by": "reflection.ref_old",
        "entity": "relationship", "relation_type": "dynamic",
        "reflection": "主人连着几晚睡前对小天说晚安",
        "temporal_scope": "pattern", "event_when": None,
    }

    async def _llm_line_retired(api_config, prompt, **_kw):
        assert "reflection.ref_old" in prompt, "夹具失效：目标没有进候选"
        persona = await pm.aget_persona(CHAR)
        persona.setdefault("relationship", {}).setdefault("facts", []).append(
            _persona_entry("p_line", text, **_stale_since(0)),
        )
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0

    with _patch_vectors(_FakeEmbeddingService()), \
         patch("memory.thinking_llm.ainvoke_thinking", _llm_line_retired), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1, "目标被渲染隐藏后应退回正常新增"
    old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_old"]
    assert "covered_fact_ids" not in old


@pytest.mark.asyncio
async def test_restatement_retired_after_the_check_is_caught_at_save(tmp_path):
    """Introspection can retire a matching line between the unlocked
    restatement check and the save; the save rechecks the entries retired
    since and stores the new reflection retired."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _facts())
    text = "两人睡前道晚安形成了默契"
    _fs, _pm, re = _install(tmpdir)
    original = re._afind_retired_restatement

    async def _check_then_retire(*args, **kwargs):
        outcome = await original(*args, **kwargs)
        _write_json(tmpdir, "reflections.json", [
            _reflection("ref_late", text, **_retired("hollow")),
        ])
        return outcome

    with _patch_vectors(_FakeEmbeddingService()), _llm(_new_reflection_answer(text), []), \
         patch.object(re, "_afind_retired_restatement", _check_then_retire), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}[created[0]["id"]]
    assert stored["permanent_suppression"]["restates"] == "reflection.ref_late"


def test_refine_modify_that_absorbs_facts_forgets_the_evidence_time():
    from memory.reflection import ReflectionEngine

    kept = {"text": "a", "source_facts_oldest_at": "2026-11-01T00:00:00"}
    ReflectionEngine._apply_refine_modify(kept, "b", "r", "2026-11-04T00:00:00")
    absorbed = {"text": "a", "source_facts_oldest_at": "2026-11-01T00:00:00"}
    ReflectionEngine._apply_refine_modify(
        absorbed, "b", "r", "2026-11-04T00:00:00", absorbed_fact_ids=["f9"],
    )

    assert kept["source_facts_oldest_at"] == "2026-11-01T00:00:00"
    assert absorbed["source_facts_oldest_at"] is None, "吸收了年龄不明的事实，不能再当作新证据"


@pytest.mark.asyncio
async def test_retired_restatement_without_vectors_matches_identical_text_only(tmp_path):
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_hollow", "两人睡前道晚安形成了默契", **_retired("hollow")),
        _reflection("ref_live", "主人睡前说晚安"),
    ])
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService(available=False)):
        same, seen = await re._afind_retired_restatement(CHAR, " 两人睡前道晚安形成了默契 ")
        similar, _ = await re._afind_retired_restatement(CHAR, "两人每晚互道晚安形成了深厚默契")
        live, _ = await re._afind_retired_restatement(CHAR, "主人睡前说晚安")

    assert same == "reflection.ref_hollow"
    assert similar is None, "没有向量时只认完全相同的文本"
    assert live is None, "只比对被压制的条目"
    assert seen == {"reflection.ref_hollow"}, "返回本次比对过的候选，供保存时只复查新增的"


@pytest.mark.asyncio
async def test_existing_impressions_keep_top_k_nearest(tmp_path):
    tmpdir = str(tmp_path)
    rows = [_reflection(f"ref_far{i}", f"主人喜欢咖啡第{i}种") for i in range(8)]
    rows.append(_reflection("ref_near", "主人睡前说晚安"))
    _write_json(tmpdir, "reflections.json", rows)
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()), \
         patch("config.REFLECTION_EXISTING_IMPRESSIONS_TOP_K", 3):
        block, candidates = await re._build_existing_impressions_block(
            CHAR, _facts(), subject=None, prompt_lang="zh",
        )
    assert len(candidates) == 3
    assert block.splitlines()[1].startswith("[reflection.ref_near]")


def test_covered_fact_ids_dedup_and_cap():
    from memory._reflection.schema import merge_covered_fact_ids

    entry = {"covered_fact_ids": ["a", "b"]}
    assert merge_covered_fact_ids(entry, ["b", "c"]) is True
    assert entry["covered_fact_ids"] == ["a", "b", "c"]
    assert merge_covered_fact_ids(entry, ["a", "c"]) is False
    with patch("memory._reflection.schema.REFLECTION_COVERED_FACT_IDS_MAX", 2):
        merge_covered_fact_ids(entry, ["d"])
    assert entry["covered_fact_ids"] == ["c", "d"]


# ── supersedes: a new line retires the shown reflection it overturns ──


def _correction_facts() -> list[dict]:
    return [
        {"id": f"f{i}", "text": f"小满第{i}次说晚安改到周五再说",
         "entity": "relationship", "importance": 7, "absorbed": False}
        for i in range(5)
    ]


def _superseding_answer(*ids) -> dict:
    answer = _new_reflection_answer("小满把睡前道晚安改成了周五才说")
    answer["supersedes"] = list(ids)
    return answer


@pytest.mark.asyncio
async def test_superseded_reflection_is_retired_and_can_come_back(tmp_path):
    tmpdir = str(tmp_path)
    facts = _correction_facts()
    _write_json(tmpdir, "facts.json", facts)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="pending"),
        _reflection("ref_other", "小满睡前说晚安时会顺便聊两句", status="pending"),
    ])
    _fs, _pm, re = _install(tmpdir)
    captured: list[str] = []
    with _patch_vectors(_FakeEmbeddingService()), \
         _llm(_superseding_answer("reflection.ref_old"), captured), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert '"supersedes"' in captured[0]
    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}
    old = stored["ref_old"]
    # Retired, not deleted: the row and its text stay on disk.
    assert old["text"] == "小满每晚睡前都会说晚安"
    assert old["permanent_suppression"]["issue"] == "contradiction"
    assert old["permanent_suppression"]["superseded_by"] == created[0]["id"]
    assert stored[created[0]["id"]]["supersedes"] == ["ref_old"]
    # Only the listed one: the other shown reflection stays.
    assert "permanent_suppression" not in stored["ref_other"]

    with _patch_vectors(_FakeEmbeddingService()):
        _block, candidates = await re._build_existing_impressions_block(CHAR, facts)
    assert "reflection.ref_other" in candidates
    assert "reflection.ref_old" not in candidates

    # Dropping the marker brings it back.
    rows = _read_json(tmpdir, "reflections.json")
    for row in rows:
        if row["id"] == "ref_old":
            row.pop("permanent_suppression")
    _write_json(tmpdir, "reflections.json", rows)
    with _patch_vectors(_FakeEmbeddingService()):
        _block, candidates = await re._build_existing_impressions_block(CHAR, facts)
    assert "reflection.ref_old" in candidates


@pytest.mark.asyncio
async def test_without_supersedes_old_reflections_stay_as_before(tmp_path):
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _correction_facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="pending"),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = _new_reflection_answer("小满把睡前道晚安改成了周五才说")
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}
    assert "permanent_suppression" not in stored["ref_old"]
    assert "supersedes" not in stored[created[0]["id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("supersedes", [
    ["reflection.ref_not_shown"],
    ["persona.relationship.p_night"],
    "reflection.ref_missing",
    [None, 7, {"id": "ref_old"}],
    {"reflection.ref_old": True},
])
async def test_supersedes_outside_the_shown_reflections_retires_nothing(tmp_path, supersedes):
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _correction_facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="pending"),
    ])
    _write_json(tmpdir, "persona.json", {"relationship": {"facts": [
        _persona_entry("p_night", "小满睡前会说晚安"),
    ]}})
    _fs, pm, re = _install(tmpdir)
    answer = _new_reflection_answer("小满把睡前道晚安改成了周五才说")
    answer["supersedes"] = supersedes
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}
    assert "permanent_suppression" not in stored["ref_old"]
    assert "supersedes" not in stored[created[0]["id"]]
    persona_entry = (await pm.aget_persona(CHAR))["relationship"]["facts"][0]
    assert "permanent_suppression" not in persona_entry


@pytest.mark.asyncio
async def test_supersedes_skips_a_target_rewritten_meanwhile(tmp_path):
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _correction_facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="pending"),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = _superseding_answer("reflection.ref_old")

    async def _llm_rewrites_target(api_config, prompt, **_kw):
        rows = _read_json(tmpdir, "reflections.json")
        rows[0]["text"] = "小满只在周末说晚安"
        _write_json(tmpdir, "reflections.json", rows)
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0

    with _patch_vectors(_FakeEmbeddingService()), \
         patch("memory.thinking_llm.ainvoke_thinking", _llm_rewrites_target), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_old"]
    assert "permanent_suppression" not in old


@pytest.mark.asyncio
async def test_a_skip_answer_retires_nothing(tmp_path):
    """A restatement cannot overturn a line, even when its own target was
    rewritten meanwhile and it falls back to a new reflection."""
    tmpdir = str(tmp_path)
    _write_json(tmpdir, "facts.json", _correction_facts())
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="pending"),
        _reflection("ref_other", "小满睡前说晚安时会顺便聊两句", status="pending"),
    ])
    _fs, _pm, re = _install(tmpdir)
    answer = _superseding_answer("reflection.ref_old")
    answer.update({"skip": True, "covered_by": "reflection.ref_other"})

    async def _llm_rewrites_skip_target(api_config, prompt, **_kw):
        rows = _read_json(tmpdir, "reflections.json")
        rows[1]["text"] = "小满睡前说晚安时一句话都不多聊"
        _write_json(tmpdir, "reflections.json", rows)
        return SimpleNamespace(content=json.dumps(answer, ensure_ascii=False)), 0

    with _patch_vectors(_FakeEmbeddingService()),          patch("memory.thinking_llm.ainvoke_thinking", _llm_rewrites_skip_target),          patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1  # the failed skip fell back to a new reflection
    old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_old"]
    assert "permanent_suppression" not in old


def test_impressions_note_offers_supersedes_in_every_language():
    from config.prompts.prompts_memory import REFLECTION_EXISTING_IMPRESSIONS_NOTE as NOTE

    assert len(NOTE) == 8
    for lang, note in NOTE.items():
        assert '"supersedes": [' in note, lang


@pytest.mark.asyncio
async def test_supersedes_spares_a_line_shown_only_in_part(tmp_path):
    """The model saw only the head of a long line, so it could not carry the
    rest into the new memory: the line stays."""
    tmpdir = str(tmp_path)
    facts = _correction_facts()
    _write_json(tmpdir, "facts.json", facts)
    long_text = "小满每晚睡前都会说晚安。" + "她还会顺便讲讲今天在公司遇到的大小事情，" * 40
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_long", long_text, status="pending"),
    ])
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()):
        _block, candidates = await re._build_existing_impressions_block(CHAR, facts)
    assert candidates["reflection.ref_long"]["shown_whole"] is False

    with _patch_vectors(_FakeEmbeddingService()), \
         _llm(_superseding_answer("reflection.ref_long"), []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    old = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}["ref_long"]
    assert "permanent_suppression" not in old


@pytest.mark.asyncio
async def test_line_resting_only_on_the_ais_words_retires_nothing(tmp_path):
    """Such a line stays out of the chat prompt until the user backs it; if
    it retired the shown line, the impression would vanish from the chat."""
    tmpdir = str(tmp_path)
    facts = [dict(f, source="ai_disclosure") for f in _correction_facts()]
    _write_json(tmpdir, "facts.json", facts)
    _write_json(tmpdir, "reflections.json", [
        _reflection("ref_old", "小满每晚睡前都会说晚安", status="confirmed"),
    ])
    _fs, _pm, re = _install(tmpdir)
    with _patch_vectors(_FakeEmbeddingService()), \
         _llm(_superseding_answer("reflection.ref_old"), []), \
         patch("utils.language_utils.get_global_language", return_value="zh"):
        created = await re.synthesize_reflections(CHAR)

    assert len(created) == 1
    stored = {r["id"]: r for r in _read_json(tmpdir, "reflections.json")}
    assert stored[created[0]["id"]]["fact_source_counts"] == {"user": 0, "ai": 5}
    assert "permanent_suppression" not in stored["ref_old"]
    assert "supersedes" not in stored[created[0]["id"]]

@pytest.mark.asyncio
@pytest.mark.parametrize("marker, edit, calls", [
    ("local-reflection-3913a43e", None, 0),
    ("local-reflection-3913a43e", "f0", 1),
    ("local-reflection-3913a43e", "🐱", 1),
    ("local-reflection-3913a43e", "merged-edit", 1),
    ("local-reflection-3913a43e", "replacement-id", 1),
    ("local-reflection-3913a43e", "old-local", 1),
    ("local-reflection-3913a43e", "during-read", 1),
    ("local-reflection-3913a43e", "during-inference", 1),
    ("local-reflection-3913a43e", "during-skip", 1),
    ("partial:local-reflection-3913a43e", None, 1),
])
async def test_imported_mobile_batch_receipt_after_interruption(tmp_path, marker, edit, calls):
    from copy import deepcopy
    from memory.long_term_sync import export_document, import_document, read_views

    # Include an uncited fact and IDs whose JavaScript and Python sort orders differ.
    ids = ["f0", "f1", "f2", "🐱", "\ue000"]
    facts = [{"kind": "fact", "subject": "master", "id": fid, "text": f"Original {fid}",
              "metadata": {"importance": 7}} for fid in ids]
    impression = {"kind": "reflection", "subject": "master", "id": "local-reflection-old",
                  "text": "One verified topic", "metadata": {"sourceFactIds": ["f0"],
                  "synthesisBatchId": marker, "evidenceReview": "supported", "status": "pending"}}
    packet = {"schemaVersion": 3, "completedAt": 100, "evidence": {"confirmations": [], "retirements": []},
              "progress": {"a": [], "b": []}, "entries": [*facts, impression]}
    directory = tmp_path / CHAR
    merged = deepcopy(packet)
    if edit == "merged-edit":
        merged["entries"][0]["text"] = "Corrected before desktop synthesis"
    elif edit == "replacement-id":
        merged["entries"][0].update(id="replacement", text="Corrected before desktop synthesis")
    native = import_document(merged, read_views(directory), published=packet)
    if edit == "old-local":
        native["reflections"][0].pop("_mobile_batch_sources", None)
    for key in ("facts", "reflections"):
        _write_json(str(tmp_path), key + ".json", native[key])
    fs, _, engine = _install(str(tmp_path))
    if edit and edit in ids:
        await fs.aedit_fact_manual(CHAR, edit, "Corrected before desktop synthesis")
    if edit in ("during-inference", "during-skip"):
        targets = [_reflection("existing", "Original impression", entity="master")] if edit == "during-skip" else []
        await engine.asave_reflections(CHAR, targets)

        async def receive_and_correct(*args, **kwargs):
            await engine.asave_reflections(CHAR, [*targets, *native["reflections"]])
            await fs.aedit_fact_manual(CHAR, "f0", "Corrected before desktop synthesis")
            answer = {"reflection": "Original impression", "entity": "master"}
            if targets:
                assert "reflection.existing" in args[1]
                answer.update(skip=True, covered_by="reflection.existing")
            return SimpleNamespace(content=json.dumps(answer)), 0

        with _patch_vectors(_FakeEmbeddingService()), patch("memory.thinking_llm.ainvoke_thinking", receive_and_correct):
            assert await engine.synthesize_reflections(CHAR) == []
        assert not any(row.get("absorbed") for row in await fs.aload_facts(CHAR))
        if targets:
            assert not (await engine.aload_reflections(CHAR))[0].get("covered_fact_ids")
    if edit == "during-read":
        read = engine.aload_reflections
        corrected = False
        async def correct_while_reading(*args, **kwargs):
            nonlocal corrected
            result = await read(*args, **kwargs)
            if not corrected:
                corrected = True
                await fs.aedit_fact_manual(CHAR, "f0", "Corrected before desktop synthesis")
            return result
        with patch.object(engine, "aload_reflections", correct_while_reading):
            assert await engine.synthesize_reflections(CHAR) == []
        assert not any(row.get("absorbed") for row in await fs.aload_facts(CHAR))
    if edit:
        outgoing = export_document(read_views(directory), 200)
        assert "synthesisBatchId" not in next(row for row in outgoing["entries"] if row["id"] == impression["id"])["metadata"]
    prompts = []
    answer = {"entity": "master", "reflection": "Corrected before desktop synthesis", "based_on": [1]} if edit == "f0" else {}
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, prompts):
        created = await engine.synthesize_reflections(CHAR)
    if answer:
        assert [(row["text"], row["source_fact_ids"]) for row in created] == [(answer["reflection"], ["f0"])]
    assert len(prompts) == calls
    if edit and edit != "old-local":
        assert "Corrected before desktop synthesis" in prompts[0]
    assert sum(bool(row.get("absorbed")) for row in await fs.aload_facts(CHAR)) == (5 if not calls else 1 if answer else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("selected, corrected", [("a-second", False), ("z-first", False), ("z-first", True)])
async def test_interrupted_mobile_cutoff_tie(tmp_path, selected, corrected):
    from memory._reflection.schema import mobile_batch_id
    from memory.long_term_sync import import_document, read_views

    earlier = [f"f{i}" for i in range(19)]
    facts = [{"kind": "fact", "subject": "master", "id": fid, "text": f"Likes {fid}",
              "metadata": {"importance": 6, "createdAt": min(i + 1, 20)}}
             for i, fid in enumerate([*earlier, "a-second", "z-first"])]
    receipt = {"kind": "reflection", "subject": "master", "id": "topic", "text": "A saved impression",
               "metadata": {"synthesisBatchId": mobile_batch_id([*earlier, selected]),
                            "sourceFactIds": [earlier[0]], "evidenceReview": "supported", "status": "pending"}}
    packet = {"schemaVersion": 3, "completedAt": 100, "entries": [*facts, receipt],
              "progress": {"a": [], "b": []}, "evidence": {"retirements": [], "confirmations": []}}
    native = import_document(packet, read_views(tmp_path / CHAR))
    for key in ("facts", "reflections"):
        _write_json(str(tmp_path), key + ".json", native[key])
    fs, _, engine = _install(str(tmp_path))
    if corrected:
        await fs.aedit_fact_manual(CHAR, selected, "Corrected wording")
    prompts = []
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, prompts):
        await engine.synthesize_reflections(CHAR)
    pending = {r["id"] for r in await fs.aload_facts(CHAR) if not r.get("absorbed")}
    assert len(prompts) == int(corrected)
    assert pending == (set(earlier + ["a-second", "z-first"]) if corrected else {"a-second", "z-first"} - {selected})


@pytest.mark.asyncio
@pytest.mark.parametrize('arrival', ['corrected', 'finished', 'attribution'])
async def test_changed_sources_during_inference_discard_the_late_answer(tmp_path, arrival):
    directory = str(tmp_path)
    facts = _facts()
    facts[0].update(importance=9, source='ai_disclosure')
    _write_json(directory, 'facts.json', facts)
    store, _, engine = _install(directory)

    async def answer(*args, **kwargs):
        if arrival == 'corrected':
            await store.aedit_fact_manual(CHAR, 'f0', 'Changed during inference')
        elif arrival == 'attribution':
            current = await store.aload_facts(CHAR)
            next(row for row in current if row['id'] == 'f0')['source'] = 'user_observation'
            await store.asave_facts(CHAR)
        else:
            await engine.asave_reflections(CHAR, [_reflection('from_phone', 'Completed on phone')])
            await store.amark_absorbed(CHAR, [row['id'] for row in facts])
        return SimpleNamespace(content=json.dumps({'entity': 'relationship', 'reflection': 'Late answer', 'based_on': [1]})), 0

    with _patch_vectors(_FakeEmbeddingService()), patch('memory.thinking_llm.ainvoke_thinking', answer):
        assert await engine.synthesize_reflections(CHAR) == []
    assert [row['id'] for row in await engine.aload_reflections(CHAR)] == (['from_phone'] if arrival == 'finished' else [])
    assert sum(bool(row.get('absorbed')) for row in await store.aload_facts(CHAR)) == (5 if arrival == 'finished' else 0)
    if arrival == 'attribution':
        answer = {'entity': 'relationship', 'reflection': 'Updated attribution', 'based_on': [1]}
        with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []):
            created = await engine.synthesize_reflections(CHAR)
        assert created[0]['fact_source_counts'] == {'user': 1, 'ai': 0}
        assert created[0]['reinforcement'] == 0.6


@pytest.mark.asyncio
async def test_new_fact_does_not_join_already_written_desktop_batch(tmp_path):
    directory = str(tmp_path)
    _write_json(directory, 'facts.json', _facts())
    store, _, engine = _install(directory)
    with _patch_vectors(_FakeEmbeddingService()), _llm({'entity': 'relationship', 'reflection': 'Original impression'}, []):
        assert len(await engine.synthesize_reflections(CHAR)) == 1
    # Restore the persisted state between saving the impression and marking its five inputs.
    _write_json(directory, 'facts.json', _facts(6))
    from memory.long_term_sync import export_document, read_views
    views = read_views(tmp_path / CHAR)
    rows = export_document(views, 100)['entries']
    marker = next(r for r in rows if r['kind'] == 'reflection')['metadata']['synthesisBatchId']
    assert marker.startswith('local-reflection-')
    assert {r['id'] for r in rows if r['kind'] == 'fact'
            and r['metadata'].get('synthesisBatchId', '').startswith(f'member:{marker}:')} == {f'f{i}' for i in range(5)}
    views['facts'][0]['text'] = 'Corrected after the interruption'
    changed = export_document(views, 101)['entries']
    assert next(r for r in changed if r['kind'] == 'reflection')['metadata']['synthesisBatchId'] == 'invalidated'

    store, _, engine = _install(directory)
    prompts = []
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, prompts):
        assert await engine.synthesize_reflections(CHAR) == []
    assert not prompts
    assert [row['id'] for row in await store.aload_facts(CHAR) if not row.get('absorbed')] == ['f5']


@pytest.mark.asyncio
@pytest.mark.parametrize('prior_status', ['confirmed', 'promoted'])
async def test_regenerated_imported_primary_has_a_distinct_editable_id(tmp_path, prior_status):
    from memory._reflection.schema import reflection_id_from_facts
    from memory.long_term_sync import export_document, read_views

    facts = _facts()
    rid = reflection_id_from_facts([f['id'] for f in facts])
    prior = _reflection(rid, 'Before correction', status=prior_status, source_fact_ids=['f0'])
    prior['_sync_metadata'] = {'synthesisBatchId': 'invalidated'}
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [prior])
    _, _, engine = _install(str(tmp_path))
    with _patch_vectors(_FakeEmbeddingService()), _llm({'entity': 'relationship', 'reflection': 'After correction'}, []):
        new, = await engine.synthesize_reflections(CHAR)
    assert new['id'] != rid
    assert await engine.amanual_review_reflection(CHAR, new['id'], 'edit', edited_text='Edited new topic')
    rows = export_document(read_views(tmp_path / CHAR), 100)['entries']
    assert {r['id']: r['text'] for r in rows if r['kind'] == 'reflection'} == {rid: 'Before correction', new['id']: 'Edited new topic'}


@pytest.mark.asyncio
@pytest.mark.parametrize('status, change', [
    ('pending', None), ('pending', 'fact'), ('promoted', None), ('promoted', 'fact'), ('pending', 'retire-during-read'),
    ('pending', 'later-support'), ('pending', 'unjudged-citation'),
])
async def test_mobile_partial_takeover_checks_portable_sources(tmp_path, monkeypatch, change, status):
    from memory.long_term_sync import import_document, read_views
    from memory.reflection import _reflection_id_from_facts

    facts = [{'kind': 'fact', 'subject': 'master', 'id': f'f{i}', 'text': 'Tea 🍵' if not i else f'Fact {i}',
              'metadata': {'importance': 7, 'source': 'user_observation', 'sourceMessageIds': ['💬', 'm'],
                           'eventAt': 1712345678456, 'sourceCreatedAt': 1712345678123}} for i in range(5)]
    primary_id = _reflection_id_from_facts([row['id'] for row in facts])
    receipt = {'kind': 'reflection', 'subject': 'master', 'id': primary_id, 'text': 'A verified tea preference',
               'metadata': {'status': status, 'evidenceReview': 'supported', 'sourceFactIds': ['f0'],
                            'synthesisBatchId': 'partial:v2:1d6705f32c2bd45d39c3690bbba10f8c1787146aee01734dd3f68ffe7584028f'}}
    if change in ('later-support', 'unjudged-citation'):
        receipt['metadata']['sourceFactIds'].append('f4')
        if change == 'later-support':
            receipt['metadata']['signalFactIds'] = ['f4']
    document = {'schemaVersion': 3, 'completedAt': 100, 'entries': [*facts, receipt],
                'evidence': {'confirmations': [], 'retirements': []}, 'progress': {'a': [], 'b': []}}
    native = import_document(document, read_views(tmp_path / CHAR))
    for key in ('facts', 'reflections'):
        _write_json(str(tmp_path), key + '.json', native[key])
    store, _, engine = _install(str(tmp_path))
    if change == 'retire-during-read':
        read = engine.aload_reflections
        async def retire_after_read(*args, **kwargs):
            initial = await read(*args, **kwargs)
            monkeypatch.setattr(engine, 'aload_reflections', read)
            result = await engine.aapply_introspection_actions(CHAR, [{
                'action': 'suppress', 'entity': 'master', 'targets': [(primary_id, receipt['text'])], 'reason': 'contradicted',
            }])
            assert result['applied'] == 1
            return initial
        monkeypatch.setattr(engine, 'aload_reflections', retire_after_read)
    if change == 'fact':
        await store.aedit_fact_manual(CHAR, 'f0', 'Coffee instead')
    prompts = []
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, prompts):
        await engine.synthesize_reflections(CHAR)
    valid = change in (None, 'later-support')
    assert [row['id'] for row in await store.aload_facts(CHAR) if row.get('absorbed')] == (['f0'] if valid else [])
    assert len(prompts) == int(not valid)
    if change == 'fact':
        assert 'Coffee instead' in prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["persona", "reflection"])
@pytest.mark.parametrize("mixed", [False, True])
async def test_retired_coverage_does_not_consume_the_batch(tmp_path, monkeypatch, kind, mixed):
    directory = str(tmp_path)
    _write_json(directory, "facts.json", _facts())
    text = "主人每晚睡前都会对小天说晚安"
    if kind == "persona":
        _write_json(directory, "persona.json", {"relationship": {"facts": [_persona_entry("night", text)]}})
        key = "persona.relationship.night"
    else:
        _write_json(directory, "reflections.json", [_reflection("night", text)])
        key = "reflection.night"
    _, persona, engine = _install(directory)
    owner = persona if kind == "persona" else engine
    # Retire the target after coverage has been attached, before the final write.
    boundary = "_afind_retired_restatement" if mixed else "_aclear_synth_backoff"
    original = getattr(engine, boundary)

    async def retire(*args, **kwargs):
        outcome = await owner.aapply_introspection_actions(CHAR, [{
            "action": "suppress", "targets": [("night", text)], "entity": "relationship",
            "reason": "contradicted", "issue": "contradicted",
        }])
        assert outcome["applied"] == 1
        return await original(*args, **kwargs)

    monkeypatch.setattr(engine, boundary, retire)
    skip = {"skip": True, "covered_by": key, "based_on": [1]}
    fresh = {"reflection": "主人习惯自己烘焙咖啡", "entity": "master", "temporal_scope": "pattern", "based_on": [2]}
    with _patch_vectors(_FakeEmbeddingService()), _llm([skip, fresh] if mixed else skip, []):
        assert await engine.synthesize_reflections(CHAR) == []
    assert not any(row.get("absorbed") for row in _read_json(directory, "facts.json"))


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True])
@pytest.mark.parametrize("existing_topic", [False, True])
async def test_interrupted_synthesis_recovers_only_surviving_topics(tmp_path, monkeypatch, revoked, existing_topic):
    from memory.long_term_sync import export_document, read_views, matches_mobile_partial_synthesis
    directory = str(tmp_path)
    facts = _facts()
    _write_json(directory, "facts.json", facts)
    text = "主人每晚睡前都会对小天说晚安"
    if existing_topic:
        _write_json(directory, "reflections.json", [_reflection("night", text)])
    store, _, engine = _install(directory)
    check = store.acheck_synthesis_sources_locked

    async def interrupt(*args, **kwargs):
        if kwargs.get("mark"):
            raise OSError("interrupted fact save")
        return await check(*args, **kwargs)

    monkeypatch.setattr(store, "acheck_synthesis_sources_locked", interrupt)
    skip = {"skip": True, "covered_by": "reflection.night", "based_on": [1]}
    fresh = {"reflection": "主人习惯自己烘焙咖啡", "entity": "master", "temporal_scope": "pattern", "based_on": [2]}
    first = skip if existing_topic else {"reflection": text, "entity": "relationship", "temporal_scope": "pattern", "based_on": [1]}
    with _patch_vectors(_FakeEmbeddingService()), _llm([first, fresh], []):
        with pytest.raises(OSError, match="interrupted fact save"):
            await engine.synthesize_reflections(CHAR)
    _, _, engine = _install(directory)
    if revoked:
        target = next(row for row in await engine.aload_reflections(CHAR) if row['text'] == text)
        result = await engine.aapply_introspection_actions(CHAR, [{
            "action": "suppress", "targets": [(target['id'], text)], "entity": "relationship",
            "reason": "contradicted", "issue": "contradicted",
        }])
        assert result["applied"] == 1
        assert await store.aedit_fact_manual(CHAR, 'f0', 'A corrected fact about the withdrawn topic')
    if existing_topic or revoked:
        doc = export_document(read_views(tmp_path / CHAR), 100)
        survivor = next(row for row in doc['entries'] if row['kind'] == 'reflection' and row['metadata']['sourceFactIds'] == ['f1'])
        assert matches_mobile_partial_synthesis([facts[1]], survivor['metadata']['synthesisBatchId'])
        views = read_views(tmp_path / CHAR)
        views['facts'].append({**facts[1], 'id': 'later', 'text': '手冲咖啡也很好喝'})
        topic = next(row for row in views['reflections'] if row['id'] == survivor['id'])
        topic['source_fact_ids'].append('later')
        for signals in ([], ['later']):
            topic.setdefault('_sync_metadata', {})['signalFactIds'] = signals
            projected = next(row for row in export_document(views, 101)['entries'] if row['id'] == survivor['id'])
            marker = projected['metadata']['synthesisBatchId']
            if signals:
                assert matches_mobile_partial_synthesis([facts[1]], marker)
            else:
                assert marker == 'invalidated'
    with _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
    assert not calls
    assert [f["id"] for f in _read_json(directory, "facts.json") if f.get("absorbed")] == (
        ["f1"] if revoked else ["f0", "f1"])


@pytest.mark.asyncio
async def test_recovered_siblings_reprice_their_own_sources_once(tmp_path, monkeypatch):
    import hashlib
    from memory.long_term_sync import export_document, import_document, read_views
    directory = str(tmp_path)
    facts = _facts(source="ai_disclosure")
    for fact in facts:
        fact['hash'] = hashlib.sha256(fact['text'].encode()).hexdigest()[:16]
    _write_json(directory, "facts.json", facts)
    store, _, engine = _install(directory)
    check = store.acheck_synthesis_sources_locked

    async def stop(*args, **kwargs):
        if kwargs.get('mark'):
            raise OSError("interrupted fact save")
        return await check(*args, **kwargs)

    monkeypatch.setattr(store, 'acheck_synthesis_sources_locked', stop)
    answer = [{"reflection": text, "entity": "relationship", "temporal_scope": "pattern", "based_on": [i]}
              for i, text in [(1, "主人习惯在睡前道别"), (2, "主人喜欢咖啡")]]
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []):
        with pytest.raises(OSError, match="interrupted fact save"):
            await engine.synthesize_reflections(CHAR)
    store, _, engine = _install(directory)
    await store._apersist_new_facts(CHAR, [{**facts[0], 'source': 'user_observation'}], semantic_dedup=False)
    views = read_views(tmp_path / CHAR)
    projected_seeds = {}
    packet = export_document(views, 100, projected_seeds=projected_seeds)
    assert 'synthesisSeeds' not in packet
    returned = import_document(packet, views)
    assert sorted(row['reinforcement'] for row in returned['reflections']) == [0, 0.2]
    first = next(r for r in returned['reflections'] if r['source_fact_ids'] == ['f0'])
    assert first['_synthesis_seed']['points'] == 0.2
    assert projected_seeds[first['entity']][first['id']] == first['_synthesis_seed']
    unchanged = next(r for r in returned['reflections'] if r['source_fact_ids'] == ['f1'])
    assert projected_seeds[unchanged['entity']][unchanged['id']] == {'ids': ['f1'], 'points': 0}

    # A peer can confirm either before or after receiving the corrected seed.
    from copy import deepcopy
    for remote_points, confirms, supports, expected_seed in [(1.5, 1, 0, 0), (1.7, 1, 0, 0.2),
                                                            (1.2, 1, 0, 0.2), (0.7, 0, 1, 0.2), (0.5, 0, 1, 0)]:
        reply = deepcopy(packet)
        meta = next(row['metadata'] for row in reply['entries'] if row['id'] == first['id'])
        meta.update(status='confirmed', userConfirmCount=confirms, userFactReinforceCount=supports,
                    reinforcement=remote_points, reinLastSignalAt=101)
        received = import_document(reply, views)
        received_row = next(row for row in received['reflections'] if row['id'] == first['id'])
        assert received_row['_synthesis_seed']['points'] == expected_seed

    # The local vote and the peer's engagement both advance the shared, already repriced seed.
    concurrent = deepcopy(views)
    local = next(row for row in concurrent['reflections'] if row['id'] == first['id'])
    local.update(reinforcement=0.5, user_fact_reinforce_count=1, rein_last_signal_at=datetime.now().isoformat())
    reply = deepcopy(packet)
    meta = next(row['metadata'] for row in reply['entries'] if row['id'] == first['id'])
    meta.update(reinforcement=1.0, userFactReinforceCount=1, reinLastSignalAt=101)
    received = import_document(reply, concurrent, base_document=packet)
    row = next(row for row in received['reflections'] if row['id'] == first['id'])
    assert row['_synthesis_seed']['points'] == 0.2
    assert next(item['metadata']['reinforcement'] for item in export_document(received, 102)['entries'] if item['id'] == first['id']) == 1.0

    # An independent signal after publication survives a return and a second recovery.
    first.update(reinforcement=0.7, user_fact_reinforce_count=1, rein_last_signal_at=datetime.now().isoformat())
    await engine.asave_reflections(CHAR, returned['reflections'])
    # A skipped evidence save must leave every fact available to the next recovery pass.
    from memory.reflection import persistence
    from unittest.mock import patch
    save = engine.asave_reflections
    # A second sibling still needs to be repriced when its source changes locally.
    await store._apersist_new_facts(CHAR, [{**facts[1], 'source': 'user_observation'}], semantic_dedup=False)
    async def fail_save_read(*args):
        with patch.object(persistence, 'read_json_async', side_effect=OSError('temporary read failure')):
            return await save(*args)

    with _llm({}, calls := []):
        with patch.object(engine, 'asave_reflections', fail_save_read):
            await engine.synthesize_reflections(CHAR)
        assert not any(f.get('absorbed') for f in _read_json(directory, 'facts.json'))
        await engine.synthesize_reflections(CHAR)
        await engine.synthesize_reflections(CHAR)
    assert calls == []
    siblings = sorted(await engine.aload_reflections(CHAR), key=lambda r: r['source_fact_ids'])
    assert [row['reinforcement'] for row in siblings] == [0.7, 0.2]
    assert [row['fact_source_counts']['user'] for row in siblings] == [1, 1]


@pytest.mark.asyncio
async def test_private_sync_keeps_group_synthesis_seed_through_recovery(tmp_path):
    from memory._reflection.schema import mobile_batch_sources, reflection_id_from_facts
    from memory.long_term_sync import export_document, import_document, read_views
    from memory.scopes import MemorySubject, entry_matches_subject

    group = MemorySubject.group_chat('qq', 'paper')
    facts = []
    topics = []
    for scope, importance, score in [(None, 10, 1.1), (group, 7, 1.7)]:
        fields = scope.as_entry_fields() if scope else {}
        batch = _facts(5, topic='Group story' if scope else 'Private story',
                       source='user_observation', importance=importance, created_at=datetime.now().isoformat(), **fields)
        ids = [f['id'] for f in batch]
        facts.extend(batch)
        topics.append(_reflection(
            reflection_id_from_facts(ids), 'Group impression' if scope else 'Private impression', rein=score,
            source_fact_ids=ids, user_confirm_count=1, _synthesis_seed={'ids': ids, 'points': 0.2},
            _synthesis_sources=mobile_batch_sources((f['entity'], f['id'], f['text']) for f in batch),
            _synthesis_coverage=[], **fields,
        ))
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', topics)
    before = read_views(tmp_path / CHAR)
    packet = export_document(before, 100)
    returned = import_document(packet, before, published=packet)
    for key in ('facts', 'reflections'):
        _write_json(str(tmp_path), key + '.json', returned[key])
    _, _, engine = _install(str(tmp_path))
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR, subject=group)
        await engine.synthesize_reflections(CHAR)
    assert calls == []
    recovered = _read_json(str(tmp_path), 'reflections.json')
    for scope, seed in [(None, 0.8), (group, 0.2)]:
        saved, = [r for r in returned['reflections'] if entry_matches_subject(r, scope)]
        row, = [r for r in recovered if entry_matches_subject(r, scope)]
        assert row['reinforcement'] == pytest.approx(1.7)
        assert saved['_synthesis_seed']['points'] == row['_synthesis_seed']['points'] == seed
    assert all(f.get('absorbed') for f in _read_json(str(tmp_path), 'facts.json'))


@pytest.mark.parametrize('upgrade_on_peer, peer_recovered', [(False, False), (True, False), (True, True)])
def test_returned_merge_includes_seed_change_since_the_acknowledged_snapshot(tmp_path, upgrade_on_peer, peer_recovered):
    from copy import deepcopy
    from memory._reflection.schema import mobile_batch_sources
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import export_document, import_document, read_views

    facts = _facts(2, source='ai_disclosure')
    facts[0]['source'] = 'user_observation'
    facts[1]['importance'] = 9
    ids = [f['id'] for f in facts]
    row = _reflection('topic', '主人习惯在睡前道晚安', status='pending', rein=0, source_fact_ids=ids,
                      _synthesis_sources=mobile_batch_sources((f['entity'], f['id'], f['text']) for f in facts),
                      _synthesis_seed={'ids': ids, 'points': 0}, _synthesis_coverage=[])
    views = {**read_views(tmp_path), 'facts': facts, 'reflections': [row]}
    seeds = {}
    base = export_document(views, 100, projected_seeds=seeds)
    assert seeds['relationship']['topic']['points'] == pytest.approx(0.2)
    peer = deepcopy(base)
    # The peer continued the conversation (+0.3) and confirmed the topic (+1.5).
    peer['entries'][-1]['metadata'].update(status='confirmed', reinforcement=2.4 if peer_recovered else 2.0,
                                          userConfirmCount=1, reinLastSignalAt=102)
    if upgrade_on_peer:
        next(r for r in peer['entries'] if r['id'] == 'f1')['metadata']['source'] = 'user_observation'
    else:
        facts[1]['source'] = 'user_observation'
    current = export_document(views, 103)
    combined = merge_documents({'document': base, 'nativeEntries': base['entries']}, current, peer, 103)
    received = import_document(combined, views, merged=True, published=peer, base_document=base, base_seeds=seeds)
    assert received['reflections'][0]['reinforcement'] == pytest.approx(2.0 if upgrade_on_peer and not peer_recovered else 2.4)
    assert export_document(received, 104)['entries'][-1]['metadata']['reinforcement'] == pytest.approx(2.4)


@pytest.mark.asyncio
@pytest.mark.parametrize("change,fresh", [
    ("support", False), ("different-text", False), ("removed-citation", False), ("unjudged-citation", False),
    ("support", True), ("removed-citation", True), ("unjudged-citation", True),
])
async def test_mobile_support_after_interrupted_desktop_batch(tmp_path, change, fresh):
    from memory._reflection.schema import mobile_batch_sources
    from memory.long_term_sync import export_document, import_document, read_views
    from memory.reflection.synthesis import _reflection_id_from_facts

    facts = _facts(source='user_observation', created_at=datetime.now().isoformat())
    ids = [f['id'] for f in facts]
    rid = _reflection_id_from_facts(ids)
    proof = mobile_batch_sources((f['entity'], f['id'], f['text']) for f in facts)
    topic = _reflection(rid, '主人习惯在睡前道晚安', source_fact_ids=['f0'], synthesis_batch_id=rid,
                        _synthesis_sources=proof, _synthesis_seed={'ids': ['f0'], 'points': 0.2}, _synthesis_coverage=[])
    directory = str(tmp_path)
    _write_json(directory, 'facts.json', facts)
    _write_json(directory, 'reflections.json', [topic])
    before = read_views(tmp_path / CHAR)
    packet = export_document(before, 100)
    returned = next(row for row in packet['entries'] if row['kind'] == 'reflection')
    returned['metadata'].update(sourceFactIds=['f0', 'later'], signalFactIds=['later'],
                                userFactReinforceCount=1, reinforcement=1.5)
    packet['entries'].append({'kind': 'fact', 'subject': 'relationship', 'id': 'later', 'text': '今晚也道了晚安',
                              'metadata': {'source': 'user_observation', 'importance': 7, 'signalJudged': True}})
    if change == 'different-text':
        returned['text'] = 'A rewritten topic'
    elif change == 'removed-citation':
        returned['metadata']['sourceFactIds'] = ['later']
    elif change == 'unjudged-citation':
        returned['metadata']['signalFactIds'] = []

    received = import_document(packet, read_views(tmp_path / 'new-device') if fresh else before, published=packet)
    stored = received['reflections'][0]
    if not fresh and change != 'support':
        assert '_synthesis_sources' not in stored
        return
    if not fresh:
        assert stored['_synthesis_seed'] == topic['_synthesis_seed']
    for kind in ('facts', 'reflections'):
        _write_json(directory, kind + '.json', received[kind])
    _, _, engine = _install(directory)
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
    assert len(calls) == (0 if change == 'support' else 1)
    assert {f['id'] for f in _read_json(directory, 'facts.json') if f.get('absorbed')} == (set(ids) if change == 'support' else set())
    assert _read_json(directory, 'reflections.json')[0]['reinforcement'] == 1.5


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['edit', 'confirm-edit', 'confirm', 'replay', 'introspection', 'introspection-unchanged'])
async def test_rewritten_desktop_topic_releases_its_batch(tmp_path, change):
    import hashlib
    from memory._reflection.schema import mobile_batch_sources, reflection_id_from_facts
    from memory.evidence_handlers import make_reflection_state_changed_handler
    from memory.long_term_sync import export_document, matches_mobile_partial_synthesis, read_views

    facts = _facts()
    batch = reflection_id_from_facts([f['id'] for f in facts])
    proof = mobile_batch_sources((f['entity'], f['id'], f['text']) for f in facts)
    first, second = [_reflection(rid, text, status='pending', source_fact_ids=[fid],
                                 synthesis_batch_id=batch, _synthesis_sources=proof, _synthesis_coverage=[])
                     for rid, text, fid in [(batch, '喜欢茶', 'f0'), ('second', '喜欢咖啡', 'f1')]]
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [first, second])
    store, _, engine = _install(str(tmp_path))
    corrected = '喜欢热牛奶'
    if change.startswith('introspection'):
        result = await engine.aapply_introspection_actions(CHAR, [{
            'action': 'rewrite', 'entity': first['entity'], 'targets': [(batch, first['text'])],
            'text': first['text'] if change == 'introspection-unchanged' else corrected,
        }])
        assert result['applied'] == 1
    elif change == 'replay':
        handler = make_reflection_state_changed_handler(engine)
        assert handler(CHAR, {'reflection_id': batch, 'from': 'pending', 'to': 'confirmed',
                              'rewrite_text': corrected, 'rewrite_text_sha256': hashlib.sha256(corrected.encode()).hexdigest(),
                              'previous_text_sha256': hashlib.sha256(first['text'].encode()).hexdigest()})
    else:
        assert await engine.amanual_review_reflection(
            CHAR, batch, 'edit' if change == 'edit' else 'confirm',
            edited_text=first['text'] if change == 'confirm' else corrected)
    packet = export_document(read_views(tmp_path / CHAR), 100)
    markers = {r['id']: r['metadata']['synthesisBatchId'] for r in packet['entries'] if r['kind'] == 'reflection'}
    unchanged = change in ('confirm', 'introspection-unchanged')
    if unchanged:
        assert markers[batch] == markers['second'] and markers[batch].startswith('local-reflection-')
    else:
        assert markers[batch] == 'invalidated'
        assert matches_mobile_partial_synthesis([facts[1]], markers['second'])
    with _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
    assert not calls
    assert [f['id'] for f in await store.aload_facts(CHAR) if f['absorbed']] == (
        [f['id'] for f in facts] if unchanged else ['f1'])


@pytest.mark.asyncio
@pytest.mark.parametrize('edit', [False, True])
async def test_legacy_desktop_siblings_without_source_proof(tmp_path, edit):
    from memory._reflection.schema import reflection_id_from_facts
    from memory.long_term_sync import export_document, read_views

    facts = _facts()
    batch = reflection_id_from_facts([f['id'] for f in facts])
    first = _reflection(batch, '喜欢茶', source_fact_ids=['f0'], synthesis_batch_id=batch)
    second = _reflection('second', '喜欢咖啡', source_fact_ids=['f1'], synthesis_batch_id=batch)
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [first, second])
    store, _, engine = _install(str(tmp_path))
    if edit:
        assert await engine.amanual_review_reflection(CHAR, second['id'], 'edit', edited_text='改喝牛奶')
        outgoing = export_document(read_views(tmp_path / CHAR), 100)
        primary = next(r for r in outgoing['entries'] if r['id'] == batch)
        assert primary['metadata']['synthesisBatchId'] == 'invalidated'
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
    assert len(calls) == int(edit)
    assert [f['id'] for f in await store.aload_facts(CHAR) if f.get('absorbed')] == (
        [] if edit else ['f0', 'f1'])


@pytest.mark.asyncio
@pytest.mark.parametrize('group_sibling, change', [
    (True, 'denied'), (True, 'rewritten'), (False, 'denied'), (False, 'rewritten'), (True, 'required'),
])
async def test_exported_legacy_synthesis_receipt_only_counts_private_siblings(tmp_path, group_sibling, change):
    from memory._reflection.schema import reflection_id_from_facts
    from memory.long_term_sync import export_document, import_document, read_views
    from memory.scopes import MemorySubject

    facts = _facts()
    batch = reflection_id_from_facts([fact['id'] for fact in facts])
    primary = _reflection(batch, 'Private topic', source_fact_ids=['f0'], synthesis_batch_id=batch)
    sibling = _reflection('second', 'Other topic', source_fact_ids=['f1'], synthesis_batch_id=batch)
    if group_sibling:
        sibling.update(MemorySubject.group_chat('qq', 'paper').as_entry_fields())
    if change == 'denied':
        sibling['status'] = 'denied'
    elif change == 'rewritten':
        sibling['_sync_metadata'] = {'synthesisBatchId': 'invalidated'}
    else:
        primary['_synthesis_siblings'] = [[sibling['entity'], sibling['id']]]
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [primary, sibling])
    packet = export_document(read_views(tmp_path / CHAR), 100)
    entries = [row for row in packet['entries'] if row['kind'] == 'reflection']
    valid = group_sibling and change != 'required'
    projected = next(row for row in entries if row['id'] == batch)
    assert (projected['metadata'].get('synthesisBatchId') != 'invalidated') == valid
    assert (sibling['id'] not in {row['id'] for row in entries}) == group_sibling

    peer = tmp_path / 'peer'
    received = import_document(packet, read_views(peer / CHAR))
    for kind in ('facts', 'reflections'):
        _write_json(str(peer), kind + '.json', received[kind])
    _, _, engine = _install(str(peer))
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
        if valid:
            await engine.synthesize_reflections(CHAR)
    assert len(calls) == int(not valid)


@pytest.mark.asyncio
@pytest.mark.parametrize('upgrade, confirm, score', [
    ('f0', None, 0.6), ('f1', None, 0), ('f0', 'local', 2.1), ('f0', 'historical', 2.0),
    ('f0', 'returned', 2.1),
])
async def test_mobile_recovery_reprices_the_cited_user_source(tmp_path, upgrade, confirm, score):
    from memory._reflection.schema import mobile_batch_id
    from memory.long_term_sync import export_document, import_document, read_views

    facts = [{'kind': 'fact', 'subject': 'relationship', 'id': f'f{i}', 'text': f'Observation {i}',
              'metadata': {'createdAt': 100, 'importance': 9, 'source': 'ai_disclosure'}} for i in range(5)]
    citation = {'status': 'pending', 'sourceAttribution': 'batch', 'sourceFactIds': ['f0'],
                'countedFactIds': ['f0'], 'factSourceCounts': {'user': 0, 'ai': 1}, 'reinforcement': 0,
                'evidenceReview': 'supported', 'synthesisBatchId': mobile_batch_id([f['id'] for f in facts])}
    if confirm == 'historical':
        citation.update(status='confirmed', reinforcement=2.0, userConfirmCount=1, reinLastSignalAt=110)
    topic = {'kind': 'reflection', 'subject': 'relationship', 'id': 'topic', 'text': 'An impression', 'metadata': citation}
    packet = {'schemaVersion': 3, 'completedAt': 120, 'entries': [*facts, topic],
              'evidence': {'confirmations': [], 'retirements': []}, 'progress': {'a': [], 'b': []}}
    directory = tmp_path / CHAR
    native = import_document(packet, read_views(directory))
    for key in ('facts', 'reflections'):
        _write_json(str(tmp_path), key + '.json', native[key])
    store, _, engine = _install(str(tmp_path))
    if confirm == 'local':
        assert await engine.amanual_review_reflection(CHAR, 'topic', 'confirm')
    member = next(f for f in native['facts'] if f['id'] == upgrade)
    await store._apersist_new_facts(CHAR, [{**member, 'source': 'user_observation'}], semantic_dedup=False)
    before = read_views(directory)
    outgoing = export_document(before, 200)
    projected = next(r['metadata'] for r in outgoing['entries'] if r['id'] == 'topic')
    counts = {'user': 1, 'ai': 0} if upgrade == 'f0' else {'user': 0, 'ai': 1}
    assert projected['reinforcement'] == pytest.approx(0.6 if confirm == 'returned' else score)
    assert projected['factSourceCounts'] == counts
    if confirm == 'returned':
        projected.update(status='confirmed', userConfirmCount=1, reinforcement=2.1, reinLastSignalAt=201)
        returned = import_document(outgoing, before, published=outgoing)
        _write_json(str(tmp_path), 'reflections.json', returned['reflections'])
    with _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
        await engine.synthesize_reflections(CHAR)
    assert not calls
    assert all(f['absorbed'] for f in await store.aload_facts(CHAR))
    row, = await engine.aload_reflections(CHAR)
    assert row['reinforcement'] == pytest.approx(score)
    assert row['fact_source_counts'] == counts

@pytest.mark.asyncio
async def test_new_desktop_recovers_seed_from_another_desktop(tmp_path):
    from memory._reflection.schema import mobile_batch_sources, reflection_id_from_facts
    from memory.long_term_sync import export_document, import_document, read_views

    facts = _facts(source='ai_disclosure', importance=9)
    batch = reflection_id_from_facts([f['id'] for f in facts])
    topic = _reflection(batch, '喜欢咖啡', status='pending', rein=0, rein_last_signal_at=None, source_fact_ids=['f0'],
                        synthesis_batch_id=batch, _synthesis_coverage=[], _synthesis_seed={'ids': ['f0'], 'points': 0},
                        _synthesis_sources=mobile_batch_sources((f['entity'], f['id'], f['text']) for f in facts))
    views = {**read_views(tmp_path / CHAR), 'facts': facts, 'reflections': [topic]}
    received = import_document(export_document(views, 100), read_views(tmp_path / CHAR))
    for kind in ('facts', 'reflections'):
        _write_json(str(tmp_path), kind + '.json', received[kind])
    store, _, engine = _install(str(tmp_path))
    await store._apersist_new_facts(CHAR, [{**received['facts'][0], 'source': 'user_observation'}], semantic_dedup=False)
    with _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
    row, = await engine.aload_reflections(CHAR)
    assert not calls and all(f['absorbed'] for f in await store.aload_facts(CHAR))
    assert row['fact_source_counts'] == {'user': 1, 'ai': 0}
    assert row['reinforcement'] == pytest.approx(0.6)


@pytest.mark.parametrize('prior_points', [0, 0.2])
@pytest.mark.parametrize('feedback', ['confirm', 'independent-engagements', 'stale-peer', 'ignored', 'mixed'])
def test_shared_synthesis_seed_change_counts_once(tmp_path, prior_points, feedback):
    from copy import deepcopy
    from memory._reflection.schema import mobile_batch_id
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import import_document, export_document, read_views

    ids = ['f0', 'f1']
    facts = [{'kind': 'fact', 'subject': 'relationship', 'id': fid, 'text': 'Observation ' + fid,
              'metadata': {'source': 'user_observation' if i == 0 and prior_points else 'ai_disclosure',
                           'importance': 7 if i == 0 else 9}} for i, fid in enumerate(ids)]
    marker = mobile_batch_id(ids)
    topic = {'kind': 'reflection', 'subject': 'relationship', 'id': 'topic', 'text': 'An impression',
             'metadata': {'sourceAttribution': 'batch', 'sourceFactIds': ids, 'countedFactIds': ids,
                          'createdAt': 100, 'synthesisBatchId': marker, 'evidenceReview': 'supported', 'status': 'pending',
                          'reinforcement': prior_points, **({'reinLastSignalAt': 100} if prior_points else {})}}
    shared = {'schemaVersion': 3, 'entries': [*facts, topic], 'completedAt': 101,
              'evidence': {'confirmations': [], 'retirements': []}, 'progress': {'a': [], 'b': []}}
    native = import_document(shared, read_views(tmp_path))
    base = {'document': shared, 'nativeEntries': export_document(native, 101)['entries']}
    if prior_points:
        base['synthesisSeeds'] = {'relationship': {'topic': {'ids': ids, 'points': prior_points}}}
    native['facts'][1]['source'] = 'user_observation'
    if feedback == 'independent-engagements':
        native['reflections'][0].update(reinforcement=prior_points + 0.3, rein_last_signal_at=datetime.now().isoformat())
    local = export_document(native, 102)
    remote = deepcopy(local)
    if feedback == 'ignored':
        local['entries'][-1]['metadata'].update(reinforcement=0.4, reinLastSignalAt=103)
    if feedback == 'mixed':
        for at, doc in enumerate((local, remote), start=102):
            doc['entries'][-1]['metadata'].update(reinforcement=0.7, reinLastSignalAt=at)
        expected = 0.8
    elif feedback == 'independent-engagements':
        remote['entries'][-1]['metadata'].update(reinforcement=0.9, reinLastSignalAt=103)
        expected = 1.2
    else:
        peer_seed = prior_points if feedback == 'stale-peer' else 0.6
        remote['entries'][-1]['metadata'].update(reinforcement=1.5 + peer_seed, userConfirmCount=1,
                                               status='confirmed', reinLastSignalAt=103)
        expected = 1.9 if feedback == 'ignored' else 2.1
    report = {}
    combined = merge_documents(base, local, remote, 104, report=report)
    assert combined['entries'][-1]['metadata']['reinforcement'] == pytest.approx(expected)
    received = import_document(combined, native, merged=True, published=remote,
                               base_document=shared, base_seeds=base.get('synthesisSeeds'),
                               merged_seeds=report.get('synthesisSeeds'))
    assert export_document(received, 105)['entries'][-1]['metadata']['reinforcement'] == pytest.approx(expected)


@pytest.mark.parametrize('saved, expected', [
    ({'eventAt': 2002}, {'eventAt': 2002, 'eventStartAt': 2002}),
    ({'eventStartAt': 2002}, {'eventStartAt': 2002}),
    ({'eventAt': 2002, 'eventStartAt': 1001}, {'eventAt': 2002, 'eventStartAt': 2002}),
])
def test_partial_fact_time_uses_the_timestamp_imported_by_the_native_row(tmp_path, saved, expected):
    from memory.long_term_sync import export_document, import_document, read_views
    packet = {'schemaVersion': 3, 'completedAt': 100, 'progress': {'a': [], 'b': []},
              'evidence': {'retirements': [], 'confirmations': []}, 'entries': [
                  {'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'Music', 'metadata': saved}]}
    native = import_document(packet, read_views(tmp_path))
    result = export_document(native, 200)['entries'][0]['metadata']
    assert {key: result[key] for key in ('eventAt', 'eventStartAt') if key in result} == expected


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize("local_has_time", [True, False])
@pytest.mark.asyncio
async def test_partial_handoff_preserves_exact_clocks_and_aliases(tmp_path, legacy, local_has_time):
    import hashlib
    from memory.long_term_sync import (_portable_partial_receipt, export_document, import_document,
                                      iso, matches_mobile_partial_synthesis, read_views)
    from memory.reflection import _reflection_id_from_facts

    old_chat = 'recent:' + 'a' * 32
    alias = 'sync:' + 'a' * 32
    original = [{'kind': 'fact', 'subject': 'master', 'id': f'f{i}', 'text': f'Observation {i}',
                 'metadata': {'source': 'user_observation', 'importance': 7, 'sourceMessageIds': [old_chat],
                              'sourceCreatedAt': 1001, 'eventStartAt': 1001, 'eventAt': 1001}} for i in range(5)]
    def previous_digest(spelling):
        fields = [['f0', 'master', 'Observation 0', 'user_observation', 7, 1001, 1001, [spelling]]]
        raw = json.dumps(fields, ensure_ascii=False, separators=(',', ':')).encode()
        return 'partial:v2:' + hashlib.sha256(raw).hexdigest()
    canonical = previous_digest(alias)
    marker = previous_digest(old_chat) if legacy else _portable_partial_receipt([original[0]])
    if not legacy:
        assert marker == canonical
    reflection = {'kind': 'reflection', 'subject': 'master', 'id': _reflection_id_from_facts([f['id'] for f in original]),
                  'text': 'A verified observation', 'metadata': {'evidenceReview': 'supported', 'status': 'pending',
                      'sourceFactIds': ['f0'], 'synthesisBatchId': marker}}
    packet = {'schemaVersion': 3, 'completedAt': 100, 'entries': [*original, reflection],
              'progress': {'a': [], 'b': []}, 'evidence': {'retirements': [], 'confirmations': []}}
    # A receiver already has its own spelling for the same chat.
    local_meta = {**original[0]['metadata'], 'sourceMessageIds': [alias]}
    if not local_has_time:
        del local_meta['sourceCreatedAt']
    local = import_document({**packet, 'entries': [{**original[0], 'metadata': local_meta}]}, read_views(tmp_path / CHAR))
    installed = import_document(packet, local, merged=True, published=packet)
    cited = next(f for f in installed['facts'] if f['id'] == 'f0')
    assert set(cited['source_message_ids']) == {old_chat, alias}
    assert cited['source_created_at'] == iso(1001)
    sent = export_document(installed, 200)
    out = next(row['metadata'] for row in sent['entries'] if row['id'] == 'f0')
    assert (out['sourceCreatedAt'], out['eventAt'], out['eventStartAt']) == (1001, 1001, 1001)
    proof = next(row['metadata']['synthesisBatchId'] for row in sent['entries'] if row['kind'] == 'reflection')
    assert proof == canonical and matches_mobile_partial_synthesis([cited], proof)
    changed = {**cited, 'source_created_at': iso(1002), 'event_start_at': iso(1002)}
    changed_meta = next(r['metadata'] for r in export_document({**installed, 'facts': [changed]}, 201)['entries'] if r['id'] == 'f0')
    assert (changed_meta['sourceCreatedAt'], changed_meta['eventAt']) == (1002, 1002)
    for change in ({'source_message_ids': [alias, 'another-chat']}, {'source_message_ids': []}, {'text': 'Edited'},
                   {'source_created_at': iso(1002)}, {'event_start_at': iso(1002)}):
        assert not matches_mobile_partial_synthesis([{**cited, **change}], proof)
    native = import_document(sent, read_views(tmp_path / CHAR))
    for partition in ('facts', 'reflections'):
        _write_json(str(tmp_path), partition + '.json', native[partition])
    _, _, engine = _install(str(tmp_path))
    with _patch_vectors(_FakeEmbeddingService()), _llm({}, calls := []):
        await engine.synthesize_reflections(CHAR)
        await engine.synthesize_reflections(CHAR)
    assert not calls
    persisted = read_views(tmp_path / CHAR)
    assert [f['id'] for f in [*persisted['facts'], *persisted['archive']] if f.get('absorbed')] == ['f0']


@pytest.mark.asyncio
async def test_interrupted_partial_batch_carries_the_same_facts_on_a_new_device(tmp_path, monkeypatch):
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY
    from memory.long_term_sync import export_document, import_document, matches_mobile_partial_synthesis, read_views

    directory = str(tmp_path)
    facts = _facts(6, created_at=datetime.now().isoformat(timespec='milliseconds'))
    facts[4][SYNTHESIS_CARRIED_KEY] = 'ref_previous'
    _write_json(directory, 'facts.json', facts)
    store, _, engine = _install(directory)
    check = store.acheck_synthesis_sources_locked

    async def interrupt(*args, **kwargs):
        if kwargs.get('mark'):
            raise OSError('interrupted fact save')
        return await check(*args, **kwargs)

    monkeypatch.setattr(store, 'acheck_synthesis_sources_locked', interrupt)
    answer = {'reflection': '主人每晚练琴', 'entity': 'master', 'based_on': [1]}
    with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []), pytest.raises(OSError):
        await engine.synthesize_reflections(CHAR)
    views = read_views(tmp_path / CHAR)
    topic, = views['reflections']
    cited, = topic['source_fact_ids']
    snapshot = export_document(views, 100)
    portable = next(row for row in snapshot['entries'] if row['kind'] == 'reflection')
    assert matches_mobile_partial_synthesis([next(f for f in facts if f['id'] == cited)], portable['metadata']['synthesisBatchId'])
    peer = tmp_path / 'peer'
    received = import_document(snapshot, read_views(peer / CHAR))
    for kind in ('facts', 'reflections'):
        _write_json(str(peer), kind + '.json', received[kind])
    for place in (directory, str(peer)):
        restored, _, engine = _install(place)
        with _llm({}, calls := []):
            await engine.synthesize_reflections(CHAR)
            await engine.synthesize_reflections(CHAR)
        assert not calls
        saved = await restored.aload_facts(CHAR)
        assert {f['id'] for f in saved if f.get('absorbed')} == {cited, 'f4'}
        assert all(f.get(SYNTHESIS_CARRIED_KEY) == topic['synthesis_batch_id'] for f in saved if not f.get('absorbed'))

@pytest.mark.asyncio
async def test_synthesis_handles_colliding_fact_ids_and_unreadable_cold_shard(tmp_path, monkeypatch):
    from memory import cold_store
    facts = _facts()
    facts.append({**facts[0], 'entity': 'master', 'text': 'Another observation with the same ID'})
    _write_json(str(tmp_path), 'facts.json', facts)
    store, _, engine = _install(str(tmp_path))
    async def broken(*args, **kwargs):
        raise cold_store.ColdStoreUnreadable('unreadable')
    monkeypatch.setattr(cold_store, 'astatus', broken)
    with _llm(_new_reflection_answer('小满每晚喜欢读一本书'), []):
        result = await engine.synthesize_reflections(CHAR)
    assert len(result) == 1 and result[0]['id'] != result[0]['synthesis_batch_id']
    rows = await store.aload_facts(CHAR)
    assert [(f['id'], f['entity']) for f in rows if not f.get('absorbed')] == [('f0', 'master')]
    fresh = [{**row, 'id': 'new-' + row['id'], 'text': 'A new observation ' + row['id']} for row in _facts(4)]
    store._facts[CHAR] = [*rows, *fresh]
    await store.asave_facts(CHAR)
    assert sum(not f.get('absorbed') for f in await store.aload_facts(CHAR)) == 5
    prompts = []
    with _llm(_new_reflection_answer('小满最近喜欢在花园里散步'), prompts):
        second = await engine.synthesize_reflections(CHAR)
    assert prompts and len(second) == 1 and all(f.get('absorbed') for f in await store.aload_facts(CHAR))


@pytest.mark.asyncio
async def test_synthesis_rechecks_skipped_target_retired_by_the_same_answer(tmp_path):
    facts = _correction_facts()
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [_reflection('old', '小满每晚睡前都会说晚安', status='pending')])
    store, _, engine = _install(str(tmp_path))
    skip = {'skip': True, 'covered_by': 'reflection.old', 'based_on': [1]}
    create = {**_superseding_answer('reflection.old'), 'based_on': [2]}
    with _patch_vectors(_FakeEmbeddingService()), _llm([skip, create], []):
        result = await engine.synthesize_reflections(CHAR)
    assert len(result) == 1 and result[0]['_synthesis_coverage'] == []
    assert result[0]['supersedes'] == ['old']
    assert {r['id'] for r in await store.aload_facts(CHAR) if r.get('absorbed')} == set(result[0]['source_fact_ids'])

@pytest.mark.asyncio
@pytest.mark.parametrize('topics', [1, 2])
async def test_matching_synthesis_survives_handoff_before_cold_archive_repair(tmp_path, monkeypatch, topics):
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import export_document, import_document, read_views

    monkeypatch.setattr('memory.reflection.synthesis._detect_synthesis_prompt_language', lambda _: 'zh')
    locations = [tmp_path / name for name in ('old-device', 'new-holder')]
    original = _facts()
    for location in locations:
        _write_json(str(location), 'facts.json', original)
    base = export_document(read_views(locations[0] / CHAR), 100)
    answer = _new_reflection_answer('小满每晚喜欢读一本书')
    answers = [answer, _new_reflection_answer('小满每天傍晚读书。')][:topics]
    snapshots = []
    for index, location in enumerate(locations):
        _, _, engine = _install(str(location))
        broken = location / CHAR / 'reflection_archive' / '2026-12-09_abcdef01.json'
        if index == 0:
            broken.parent.mkdir()
            broken.write_text('incomplete JSON')
        with _patch_vectors(_FakeEmbeddingService()), _llm(answers, []):
            made = await engine.synthesize_reflections(CHAR)
        assert len(made) == topics
        if index == 0:
            with pytest.raises(ValueError, match='invalid_long_term_archive'):
                read_views(location / CHAR)
            broken.write_text('[]')
        snapshots.append(export_document(read_views(location / CHAR), 200 + index))
    healthy = {r['text']: r['id'] for r in snapshots[1]['entries'] if r['kind'] == 'reflection'}
    for index, location in enumerate(locations):
        mine, peer = snapshots[index], snapshots[1-index]
        report = {}
        result = merge_documents({'document': base, 'nativeEntries': base['entries']}, mine, peer, 300, report=report)
        current = read_views(location / CHAR)
        received = import_document(result, current, merged=True, published=peer, base_document=base,
                                   reflection_aliases=report['reflectionAliases'])
        assert {r['text']: r['id'] for r in received['reflections']} == healthy
        for line in received['reflections']:
            assert line['_synthesis_sources'] == current['reflections'][0]['_synthesis_sources']
            if topics > 1:
                assert {ref[1] for ref in line['_synthesis_siblings']} == set(healthy.values())
        returned = export_document(received, 400)
        assert {r['id'] for r in returned['entries'] if r['kind'] == 'reflection'} == set(healthy.values())

    # A already published its fallback rows. B accepts that snapshot, keeps its own
    # matching IDs and publishes them. A must move its native receipts on download.
    fallback, normal = snapshots
    report = {}
    chosen = merge_documents({'document': base, 'nativeEntries': base['entries']}, normal, fallback, 500, report=report)
    applied = import_document(chosen, read_views(locations[1] / CHAR), merged=True, published=fallback, base_document=base,
                              reflection_aliases=report['reflectionAliases'])
    published = export_document(applied, 600)
    report = {}
    accepted = merge_documents({'document': fallback, 'nativeEntries': fallback['entries']}, fallback, published, 700, report=report)
    assert {r['id'] for r in accepted['entries'] if r['kind'] == 'reflection'} == set(healthy.values())
    native = read_views(locations[0] / CHAR)
    transferred = import_document(accepted, native, merged=True, published=published, base_document=fallback,
                                  reflection_aliases=report.get('reflectionAliases'))
    prior = {r['text']: r for r in native['reflections']}
    for row in transferred['reflections']:
        assert row.get('_synthesis_sources') == prior[row['text']]['_synthesis_sources']
        assert row.get('_synthesis_seed') == prior[row['text']]['_synthesis_seed']
        if topics > 1:
            assert {ref[1] for ref in row['_synthesis_siblings']} == set(healthy.values())
    returned = export_document(transferred, 800)
    assert {r['id'] for r in returned['entries'] if r['kind'] == 'reflection'} == set(healthy.values())


@pytest.mark.asyncio
async def test_synthesis_alias_keeps_prior_wording_in_recall(tmp_path, monkeypatch):
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import export_document, import_document, read_views
    from memory.recall_prior import PRIOR_KEY, attach_priors
    from memory.scopes import MemorySubject

    monkeypatch.setattr('memory.reflection.synthesis._detect_synthesis_prompt_language', lambda _: 'zh')
    local, peer = (tmp_path / name for name in ('local', 'peer'))
    old = _reflection('ref_old', '小满每晚睡前都会说晚安', status='pending')
    for location in (local, peer):
        _write_json(str(location), 'facts.json', _correction_facts())
        _write_json(str(location), 'reflections.json', [old])
    base = export_document(read_views(local / CHAR), 100)
    broken = local / CHAR / 'reflection_archive' / '2026-12-09_abcdef01.json'
    broken.parent.mkdir()
    broken.write_text('incomplete JSON')
    for location in (local, peer):
        _, _, engine = _install(str(location))
        # The local device recorded the prior wording; the peer only knows the new line.
        answer = _superseding_answer('reflection.ref_old') if location == local else _superseding_answer()
        with _patch_vectors(_FakeEmbeddingService()), _llm(answer, []):
            made, = await engine.synthesize_reflections(CHAR)
        if location == local:
            fallback = made['id']
            assert made['supersedes'] == ['ref_old']
        else:
            ordinary = made['id']
    broken.write_text('[]')
    native = read_views(local / CHAR)
    local_old = next(r for r in native['reflections'] if r['id'] == 'ref_old')
    # A group may independently use the same ID. Its private history stays in that group.
    group_row = dict(local_old, text='群聊里的旧措辞', permanent_suppression=dict(local_old['permanent_suppression']),
                     **MemorySubject.group_chat('qq', '7788').as_entry_fields())
    native['reflections'].append(group_row)

    def prior_wordings(views, successor):
        hit = dict(next(r for r in views['reflections'] if r['id'] == successor), _tier='reflection')
        attach_priors([hit], views['reflections'], max_lines=1)
        return [p['text'] for p in hit.get(PRIOR_KEY, [])]

    assert prior_wordings(native, fallback) == [old['text']]
    mine = export_document(native, 200)
    remote = export_document(read_views(peer / CHAR), 201)
    report = {}
    merged = merge_documents({'document': base, 'nativeEntries': base['entries']}, mine, remote, 300, report=report)
    assert report['reflectionAliases'] == {('relationship', fallback): ordinary}
    received = import_document(merged, native, merged=True, published=remote, base_document=base,
                               reflection_aliases=report['reflectionAliases'])
    assert all(r['id'] != fallback for r in received['reflections'])
    old_rows = {r.get('scope'): r for r in received['reflections'] if r['id'] == 'ref_old'}
    assert old_rows[group_row['scope']]['permanent_suppression']['superseded_by'] == fallback
    assert old_rows[local_old.get('scope')]['permanent_suppression']['superseded_by'] == ordinary
    assert prior_wordings(received, ordinary) == [old['text']]

    # Rebuilding the retired row must keep this local link only for its original receipt.
    replay = export_document(received, 400)
    portable_old = next(r for r in replay['entries'] if r['id'] == 'ref_old')
    assert 'superseded_by' not in portable_old['metadata']['permanentSuppression']
    portable_old['metadata']['subZeroDays'] = 1
    refreshed = import_document(replay, received, merged=True)
    assert prior_wordings(refreshed, ordinary) == [old['text']]

    portable_old['metadata']['permanentSuppression']['at'] += 1
    portable_old['metadata']['permanentSuppression']['reason'] = 'A separate retirement'
    replaced = import_document(replay, refreshed, merged=True)
    assert prior_wordings(replaced, ordinary) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('receipt_kind', ['full', 'legacy'])
@pytest.mark.parametrize('private_target', [True, False])
async def test_synthesis_recovery_only_uses_receipts_from_the_current_scope(tmp_path, receipt_kind, private_target):
    from memory._reflection.schema import mobile_batch_sources, reflection_id_from_facts
    from memory.scopes import MemorySubject, entry_matches_subject

    group = MemorySubject.group_chat('qq', 'paper')
    target, foreign = (None, group) if private_target else (group, None)
    facts = _facts(6, **(target.as_entry_fields() if target else {}))
    cited = facts[:5] if receipt_kind == 'full' else facts
    old = _reflection(reflection_id_from_facts([f['id'] for f in cited]), 'Foreign receipt',
                      status='pending', source_fact_ids=[f['id'] for f in cited],
                      **(foreign.as_entry_fields() if foreign else {}))
    if receipt_kind == 'full':
        old['_synthesis_sources'] = mobile_batch_sources((f['entity'], f['id'], f['text']) for f in cited)
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [old])
    _, _, engine = _install(str(tmp_path))
    calls = []
    with _patch_vectors(_FakeEmbeddingService()), _llm({'reflection': 'New local impression', 'entity': 'relationship'}, calls):
        created = await engine.synthesize_reflections(CHAR, subject=target)
    assert len(calls) == 1
    assert len(created) == 1 and entry_matches_subject(created[0], target)
    assert created[0]['id'] != old['id']
    retained = next(row for row in await engine.aload_reflections(CHAR) if row['id'] == old['id'])
    assert retained['text'] == old['text'] and entry_matches_subject(retained, foreign)


@pytest.mark.asyncio
@pytest.mark.parametrize('private_target', [True, False])
@pytest.mark.parametrize('same_scope', [False, True])
async def test_only_the_current_scopes_legacy_batch_breaks_a_tie_at_the_synthesis_limit(tmp_path, private_target, same_scope):
    from config import REFLECTION_SYNTHESIS_FACTS_MAX as limit
    from memory._reflection.schema import reflection_id_from_facts
    from memory.scopes import MemorySubject

    group = MemorySubject.group_chat('qq', 'paper')
    target, foreign = (None, group) if private_target else (group, None)
    facts = _facts(limit + 1, **(target.as_entry_fields() if target else {}))
    for index, f in enumerate(facts):
        f['id'] = f'fact-{limit-index:02}'
    legacy = reflection_id_from_facts([f['id'] for f in facts[:limit]])
    receipt_scope = target if same_scope else foreign
    old = _reflection(legacy, 'Previous batch', status='pending', **(receipt_scope.as_entry_fields() if receipt_scope else {}))
    _write_json(str(tmp_path), 'facts.json', facts)
    _write_json(str(tmp_path), 'reflections.json', [old])
    _, _, engine = _install(str(tmp_path))
    with _patch_vectors(_FakeEmbeddingService()), _llm({'reflection': 'New local impression', 'entity': 'relationship'}, []):
        created = await engine.synthesize_reflections(CHAR, subject=target)
    if same_scope:
        assert not created
        rows = _read_json(str(tmp_path), 'facts.json')
        assert sorted(r['id'] for r in rows if r.get('absorbed')) == sorted(f['id'] for f in facts[:limit])
    else:
        assert len(created) == 1 and created[0]['source_fact_ids'] == sorted(f['id'] for f in facts)[:limit]


@pytest.mark.parametrize('already_here', ['alias-only', 'all'])
def test_partial_receipt_keeps_200_distinct_chats_with_an_extra_local_alias(tmp_path, already_here):
    from memory.long_term_sync import _portable_partial_receipt, export_document, import_document, matches_mobile_partial_synthesis, read_views
    from memory.evidence import vote_message_ids
    shared = ['sync:' + f'{i:032x}' for i in range(200)]
    fact = {'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'A known preference', 'metadata': {
        'source': 'user_observation', 'sourceMessageIds': shared, 'sourceCreatedAt': 1001}}
    def packet(row):
        return {'schemaVersion': 3, 'completedAt': 100, 'progress': {'a': [], 'b': []},
                'evidence': {'confirmations': [], 'retirements': []}, 'entries': [row]}
    recent = shared[-1].replace('sync:', 'recent:')
    peer = {**fact, 'metadata': {**fact['metadata'], 'sourceMessageIds': [*shared[:-1], recent]}}
    local_ids = [shared[-1]] if already_here == 'alias-only' else shared
    existing = import_document(packet({**fact, 'metadata': {**fact['metadata'], 'sourceMessageIds': local_ids}}), read_views(tmp_path))
    native = import_document(packet(peer), existing)
    assert len(native['facts'][0]['source_message_ids']) == 201
    projected = export_document(native, 101)['entries'][0]
    assert vote_message_ids(projected['metadata']['sourceMessageIds']) == set(shared)
    assert projected['metadata']['sourceCreatedAt'] == 1001
    assert matches_mobile_partial_synthesis(native['facts'], _portable_partial_receipt([fact]))


@pytest.mark.parametrize('swapped', [True, False])
def test_partial_merge_caps_different_originals_before_native_import(tmp_path, swapped):
    from memory.evidence import vote_message_ids
    from memory.long_term_merge import merge_documents
    from memory.long_term_sync import _portable_partial_receipt, export_document, import_document, matches_mobile_partial_synthesis, read_views
    ids = ['sync:' + f'{i:032x}' for i in range(200)]
    signed = [*reversed(ids[:-1]), ids[-1].replace('sync:', 'recent:')]
    def packet(messages):
        return {'schemaVersion': 3, 'completedAt': 100, 'progress': {'a': [], 'b': []},
                'evidence': {'confirmations': [], 'retirements': []}, 'entries': [{
                    'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'Known fact',
                    'metadata': {'importance': 5, 'source': 'user_observation',
                                 'sourceMessageIds': messages, 'sourceCreatedAt': 1001, 'eventAt': 2002}}]}
    full, single = packet(signed), packet([ids[-1]])
    mine, peer = (full, single) if swapped else (single, full)
    local = import_document(mine, read_views(tmp_path))
    merged = merge_documents(None, export_document(local, 110), peer, 120)
    assert vote_message_ids(merged['entries'][0]['metadata']['sourceMessageIds']) == set(ids)
    native = import_document(merged, local, merged=True, published=peer)
    assert matches_mobile_partial_synthesis(native['facts'], _portable_partial_receipt(full['entries']))
    repeated = export_document(native, 130)
    assert vote_message_ids(repeated['entries'][0]['metadata']['sourceMessageIds']) == set(ids)
