"""Synthetic private facts sent through the passive renderer and offline reply."""

from copy import deepcopy
from unittest.mock import MagicMock

import pytest

from config.prompts.prompts_memory import _normalize_memory_prompt_lang
from main_logic.turn_context import build_turn_context
from memory import turn_context as mtc
from tests.unit.test_memory_turn_context import _fact, _no_vectors, _stores
from tests.unit.test_offline_turn_cancellation_e2e import _client, _text
from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit
_LANGS = ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es")
_QUERY = "amberquartz silverlantern"
_LINE = "用户把 amberquartz silverlantern 这张歌单的封面改成蓝色。"
_FACT = _fact("f1", _LINE, created_at="2025-01-02T10:00:00")


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv('NEKO_ROLE_RUNTIME', '1')
    monkeypatch.setattr("memory.embeddings.get_embedding_service", _no_vectors)
    monkeypatch.setattr(
        "main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True
    )
    monkeypatch.setattr("memory.stop_names.collect_stop_names", lambda _: [])
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", MagicMock())


async def _recall(tmp_path, facts, lang="zh-CN", **options):
    store, engine, persona = _stores(tmp_path, facts=facts)
    return await mtc.amemory_turn_context(
        character_name="L",
        text=_QUERY,
        fact_store=store,
        reflection_engine=engine,
        persona_manager=persona,
        config_manager=MagicMock(),
        budget_ms=2000,
        language=_normalize_memory_prompt_lang(lang),
        **options,
    )


def _texts(request, provider):
    if provider == "gemini":
        return [part.text for turn in request for part in turn.parts if part.text]
    return [
        msg.get("content") if isinstance(msg, dict) else msg.content for msg in request
    ]


@pytest.mark.parametrize("lang", _LANGS)
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_passive_duplicate_on_wire(tmp_path, lang, provider):
    facts = [deepcopy(_FACT), deepcopy(_FACT)]
    result = await _recall(tmp_path, facts, lang)
    assert result["result"] == "matched"
    assert result["memory_ids"] == ["f1"]
    assert result["context"].count(_LINE) == 1
    assert facts == [_FACT, _FACT]
    context = build_turn_context({"memory": result}, lang)
    client = _client(provider)
    client.script = (
        [[_GenaiChunk([_GenaiPart(text="OK")])]]
        if provider == "gemini"
        else [[_text("OK"), _text("", "stop")]]
    )
    await client.stream_text(_QUERY, turn_context=context)
    (request,) = client.requests
    texts = _texts(request, provider)
    assert all(isinstance(t, str) for t in texts)
    assert sum(t.count(_LINE) for t in texts) == 1
    assert client.excluded_turn_context_memory_ids() == ["f1"]
    # Different ids force the old two-line rendering. Neither ids nor
    # the measurement are sent to the provider.
    before, tokens, _ = mtc._render(
        [
            {**_FACT, "_tier": "fact"},
            {**_FACT, "_tier": "fact", "id": "control"},
        ],
        lang,
    )
    assert result["context"] == before.splitlines()[0]
    assert result["tokens"] == count_tokens(result["context"]) < tokens
    assert context.ephemeral.content in texts
    assert client._turn_context_settled_turns == 1


@pytest.mark.parametrize(
    "override",
    [
        {"id": "f2"},
        {"text": _LINE + "更正为绿色。"},
        {"source": "ai_disclosure"},
        {"created_at": "2025-01-03T00:00:00"},
        {"event_start_at": "2025-01-02"},
        {"entity": "neko"},
        {"version": 2},
        {"_tier": "fact_archive"},
        {"subject_kind": "group_chat"},
        {"embedding": "different"},
        {"score": 1},
        {"score": True},
        {"tags": ["other"]},
    ],
)
def test_similar_rows_remain_distinct_and_in_order(override):
    first = {
        **_FACT,
        "_tier": "fact",
        "source": "user_observation",
        "version": 1,
        "tags": [],
    }
    second = {**first, **override}
    actual, _, kept = mtc._render([first, second], "zh")
    assert kept[0] is first and kept[1] is second
    assert actual == mtc._render([first, {**second, "id": "control"}], "zh")[0]


@pytest.mark.parametrize(
    "fields",
    [
        {"id": ""},
        {"id": " "},
        {"id": None},
        {"id": 2},
        {"_tier": "experience"},
        {"_tier": "fact_archive"},
        {"_tier": "reflection"},
        {"_tier": "persona"},
        {"_prior": [{"text": "旧称谓", "replaced_at": "2024-12-01"}]},
        {"prior": ["old"]},
        {"external_import": {"event_date": "2024-12-01"}},
        {"tags": ["legacy"]},
        {"score": float("inf")},
    ],
)
def test_non_active_unknown_and_revision_history_are_not_collapsed(fields):
    row = {**_FACT, "_tier": "fact", **fields}
    _, _, kept = mtc._render([row, deepcopy(row)], "zh")
    assert len(kept) == 2


def test_writer_shape_and_selection_preserve_first_without_a_backfill():
    first = {
        **_FACT,
        "_tier": "fact",
        "source": "user_observation",
        "tags": [],
        "signal_processed": False,
        "embedding": "x" * 4096,
        "embedding_model_id": None,
    }
    third = {**first, "id": "other", "text": "must not backfill"}
    picked = mtc._pick([first, deepcopy(first), third])
    assert len(picked) == 2
    result, _, kept = mtc._render(picked, "zh")
    assert kept == [first] and kept[0] is first
    assert result == mtc._render([first], "zh")[0]
    assert picked[1] == first and len(picked) == 2


def test_no_numeric_coercion_or_truncated_text_match():
    for key, first, second in [
        ("score", 0.0, -0.0),
        ("version", 1, True),
        ("text", "word " * 500 + "historical", "word " * 500 + "corrected"),
        ("embedding", "A" * 4096, "A" * 4095 + "B"),
    ]:
        row = {**_FACT, "_tier": "fact", key: first}
        assert len(mtc._render([row, {**row, key: second}], "en")[2]) == 2

@pytest.mark.parametrize("setting, copies", [(None, 1), ("0", 2), ("1", 1)])
async def test_duplicate_render_follows_runtime_switch(tmp_path, monkeypatch, setting, copies):
    if setting is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    result = await _recall(tmp_path, [deepcopy(_FACT), deepcopy(_FACT)])
    assert result["result"] == "matched"
    assert result["memory_ids"] == ["f1"] * copies
    assert result["context"].count(_LINE) == copies
