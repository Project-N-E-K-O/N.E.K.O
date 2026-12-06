"""Passive turn context: every pack judged by its own bars, and the
"close to the card's own text" rule.

Small talk scores far higher against a pack of colloquial lines than against
a manual. With one calibration shared by all enabled packs of a type, the
colloquial pack set bars no card of the manual could reach. Here each pack
has its own background, keyword order and vector leader.

A message that shares rare passages with a card (text few cards hold) brings
it in once the vector agrees it is about more than small talk.

``MarkerEmbedder`` puts texts on named axes, so every cosine a test relies
on can be worked out by hand.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from config.turn_context_settings import TURN_CONTEXT_CALIBRATION_PROBES as PROBES
from services.knowledge.models import parse_pack
from services.knowledge.passive import (
    Calibration,
    PackEvidence,
    PackThresholds,
    message_passage_terms,
    select_hits,
    thresholds_for,
)
from services.knowledge.querying import QueryEngine
from services.knowledge.retrieval import PackMaterial, SemanticMatch, pack_semantic_matches
from services.knowledge import passive as passive_module
from services.knowledge import store as store_module
from services.knowledge.store import KnowledgeStore, StoredEntry, VectorSnapshot
from services.knowledge.text import passage_terms
from tests.knowledge_fixtures import _import, _pack, _started, fast_indexer  # noqa: F401
from utils.semantic_calibration import Background

pytestmark = pytest.mark.unit


class MarkerEmbedder:
    """A text's vector is the sum of the axes of the marker words it holds.

    Small talk (the calibration probes) sits on axis 0 next to the last axis:
    most lines weakly, the first eight strongly, so a pack whose cards are on
    axis 0 gets a background with a real spread.
    """

    DIM = 40

    def __init__(self, markers: dict[str, tuple[int, float]]):
        self.markers = markers

    def state(self) -> str:
        return "ready"

    def model_id(self) -> str:
        return "marker-40"

    def vector(self, text: str) -> list[float]:
        vec = np.zeros(self.DIM)
        if text in PROBES:
            vec[0] = 3.0 if PROBES.index(text) < 8 else 0.45
            vec[39] = 1.0
            return vec.tolist()
        for marker, (axis, weight) in self.markers.items():
            if marker in text:
                vec[axis] += weight
        if not vec.any():
            vec[38] = 1.0
        return vec.tolist()

    async def embed(self, text: str):
        return self.vector(text)

    async def embed_batch(self, texts):
        return [self.vector(text) for text in texts]


def _entry(title, content, *, summary=""):
    return {"title": title, "terms": {}, "tags": [], "summary": summary, "content": content}


async def _ready(tmp_path, embedder, packs):
    service = await _started(tmp_path, embedder)
    for pack in packs:
        await _import(service, pack)
        await service.set_pack_auto_context(pack["pack_id"], True)
    for _ in range(300):
        listed = await service.list_packs()
        if service._vectors is not None and all(p["vector_state"] == "complete" for p in listed):
            return service
        await asyncio.sleep(0.02)
    raise AssertionError("vectors never finished")


async def _calibrated(service, text, packs):
    """Ask until every pack's background is in: they are computed off the lookup."""
    for _ in range(100):
        await service.turn_context(text=text)
        tasks = list(service._calibration._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        elif {key[2] for key in service._calibration._backgrounds} >= set(packs):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("calibration never finished")


# ── end to end ──────────────────────────────────────────────────────

async def test_a_colloquial_pack_does_not_raise_the_bars_of_a_manual(tmp_path, fast_indexer):  # noqa: F811
    embedder = MarkerEmbedder({"口头禅": (0, 1.0), "收费": (1, 1.0), "安装": (2, 1.0), "软件": (9, 0.75)})
    chat = _pack("chat", entries=[
        _entry(f"口头禅{i}", f"这是第{i}句口头禅，随便聊聊。") for i in range(3)
    ])
    manual = _pack("manual", entries=[
        _entry("计费说明", "按月收费，模型用量另算。"),
        _entry("安装说明", "双击安装包即可完成安装。"),
    ])
    service = await _ready(tmp_path, embedder, [chat, manual])
    try:
        # Cosine 0.8 with the billing card. Small talk reaches 0.95 against
        # the chat pack and nothing against the manual: only the manual's
        # own bars (the 0.5 floor) let this card in.
        text = "这个软件要怎么收费"
        await _calibrated(service, text, ["chat", "manual"])
        result = await service.turn_context(text=text)
        assert result["retrieval_mode"] == "hybrid"
        assert result["knowledge"]["card_ids"] == ["manual/计费说明"]
    finally:
        await service.stop()


async def test_keyword_heavy_cards_of_one_pack_do_not_push_another_packs_card_out(tmp_path, fast_indexer):  # noqa: F811
    embedder = MarkerEmbedder({"口头禅": (0, 1.0), "另算": (1, 1.0), "安装": (2, 1.0)})
    # Twelve cards that say the message's keywords over and over: they fill
    # the best eight keyword candidates of the two packs taken together.
    notes = _pack("notes", entries=[
        _entry(f"笔记{i}", "口头禅。" + "收费另算。" * (3 + i)) for i in range(12)
    ])
    manual = _pack("manual", entries=[
        _entry("计费说明", "模型用量另算，按月收费。"),
        _entry("结算说明", "流量用量另算，安装时确认。"),
    ])
    service = await _ready(tmp_path, embedder, [notes, manual])
    try:
        text = "收费是不是另算"
        await _calibrated(service, text, ["notes", "manual"])
        result = await service.turn_context(text=text)
        # The second card (cosine 0.71) is no vector leader: it comes in as
        # a keyword candidate of its own pack only.
        assert result["knowledge"]["card_ids"] == ["manual/计费说明", "manual/结算说明"]
    finally:
        await service.stop()


async def test_many_close_cards_of_one_pack_do_not_hide_another_packs_leader(tmp_path, fast_indexer):  # noqa: F811
    embedder = MarkerEmbedder({"水神": (5, 3.0), "神明": (5, 3.0), "歌剧": (6, 1.0)})
    characters = _pack("characters", entries=[
        _entry(f"角色{i}", f"第{i}位角色是一位水神。") for i in range(30)
    ])
    lines = _pack("lines", entries=[_entry("台词", "愿水神保佑你，也愿歌剧永远上演。")])
    service = await _ready(tmp_path, embedder, [characters, lines])
    try:
        text = "我想多了解一点神明"  # no keyword shared with any card
        await _calibrated(service, text, ["characters", "lines"])
        result = await service.turn_context(text=text)
        assert result["retrieval_mode"] == "hybrid"
        # Thirty equal cards have no leader among themselves; the other
        # pack's only card leads its own pack.
        assert result["knowledge"]["card_ids"] == ["lines/台词"]
    finally:
        await service.stop()


_MEME_MARKERS = {
    "形容": (0, 1.0), "还手": (3, 1.0), "偷懒": (4, 1.0), "对面": (31, 0.623), "怎么写": (32, 3.0),
}


def _meme_pack():
    return _pack("memes", entries=[
        _entry("按在地上摩擦", "形容实力差距悬殊，一方毫无还手之力。"),
        _entry("摸鱼", "形容上班时偷懒，做与工作无关的事。"),
        _entry("划水", "形容出工不出力。"),
        # Closer in meaning than the card above (cosine 0.85, still under
        # the pack's dual bar), sharing none of its text: they are the
        # pack's vector leaders, so that card's score must be asked for.
        *[_entry(f"忍让{i}", f"第{i}次他都没有还手。") for i in range(5)],
    ])


async def test_a_message_close_to_a_cards_text_brings_it_in(tmp_path, fast_indexer):  # noqa: F811
    service = await _ready(tmp_path, MarkerEmbedder(_MEME_MARKERS), [_meme_pack()])
    try:
        # Cosine 0.6 with the card: under the pack's dual bar (small talk
        # reaches 0.95 here) but over its typical small-talk score, and the
        # message holds six characters only that card has.
        text = "对面太强了，我们毫无还手之力"
        await _calibrated(service, text, ["memes"])
        result = await service.turn_context(text=text)
        assert result["retrieval_mode"] == "hybrid"
        assert result["knowledge"]["card_ids"] == ["memes/按在地上摩擦"]
    finally:
        await service.stop()


async def test_shared_text_with_another_meaning_brings_nothing(tmp_path, fast_indexer):  # noqa: F811
    service = await _ready(tmp_path, MarkerEmbedder(_MEME_MARKERS), [_meme_pack()])
    try:
        text = "毫无还手之力这几个字怎么写"  # cosine 0.22 with the card
        await _calibrated(service, text, ["memes"])
        result = await service.turn_context(text=text)
        assert result["retrieval_mode"] == "hybrid"
        assert result["result"] == "miss"
    finally:
        await service.stop()


async def test_shared_text_without_a_vector_brings_nothing(tmp_path, monkeypatch):
    class Loading(MarkerEmbedder):
        def state(self) -> str:
            return "loading"

    def not_looked_up(*_args, **_kwargs):
        raise AssertionError("shared passages only count with a vector score")

    monkeypatch.setattr(KnowledgeStore, "rare_passage_counts", not_looked_up)
    service = await _started(tmp_path, Loading(_MEME_MARKERS))
    try:
        await _import(service, _meme_pack())
        await service.set_pack_auto_context("memes", True)
        result = await service.turn_context(text="对面太强了，我们毫无还手之力")
        assert result["retrieval_mode"] == "bm25"
        assert result["result"] == "miss"
    finally:
        await service.stop()


async def test_the_keyword_hop_reads_the_index_over_one_connection(tmp_path, fast_indexer, monkeypatch):  # noqa: F811
    service = await _ready(tmp_path, MarkerEmbedder(_MEME_MARKERS), [_meme_pack()])
    try:
        text = "对面太强了，我们毫无还手之力"
        await _calibrated(service, text, ["memes"])
        opened: list[int] = []
        hops: list[int] = []
        connect, hop = KnowledgeStore._connect, QueryEngine._passive_lexical_search

        def counted(store):
            opened.append(threading.get_ident())
            return connect(store)

        def watched(engine, *args, **kwargs):
            thread = threading.get_ident()
            before = opened.count(thread)
            found = hop(engine, *args, **kwargs)
            hops.append(opened.count(thread) - before)
            return found

        monkeypatch.setattr(KnowledgeStore, "_connect", counted)
        monkeypatch.setattr(QueryEngine, "_passive_lexical_search", watched)
        result = await service.turn_context(text=text)
        assert result["knowledge"]["card_ids"] == ["memes/按在地上摩擦"]
        assert hops == [1]
    finally:
        await service.stop()


async def test_a_type_without_vectors_is_not_looked_up_for_passages(tmp_path, fast_indexer, monkeypatch):  # noqa: F811
    service = await _ready(tmp_path, MarkerEmbedder(_MEME_MARKERS), [_meme_pack()])
    try:
        lines = _pack("lines", material_type="corpus", entries=[_entry("台词", "我们毫无还手之力啊。")])
        await _import(service, lines)
        await service.set_pack_auto_context("lines", True)
        await service.set_pack_local_embedding("lines", False)
        text = "对面太强了，我们毫无还手之力"
        await _calibrated(service, text, ["memes"])
        groups = []
        lookup = KnowledgeStore.rare_passage_counts

        def watched(store, terms, **kwargs):
            groups.append([list(group) for group in kwargs["pack_groups"]])
            return lookup(store, terms, **kwargs)

        monkeypatch.setattr(KnowledgeStore, "rare_passage_counts", watched)
        result = await service.turn_context(text=text)
        assert result["knowledge"]["card_ids"] == ["memes/按在地上摩擦"]
        assert groups == [[["memes"]]]
    finally:
        await service.stop()


# ── keyword candidates and rare passages in the index ────────────────

def _store(tmp_path, *packs, disabled=()):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.initialize()
    for index, payload in enumerate(packs):
        store.replace_pack(parse_pack(payload), pack_sha256=f"{index:064x}", disabled_keys=disabled)
    return store


def _ids(store, pack_id):
    return {entry.title: entry.entry_id for entry in store.list_entries(pack_ids=[pack_id], limit=500, offset=0)}


def test_reads_share_a_connection_only_inside_the_block(tmp_path, monkeypatch):
    store = _store(tmp_path, _pack("manual", entries=[_entry("甲", "内容")]))
    opened = []
    connect = KnowledgeStore._connect

    def counted(self):
        opened.append(connect(self))
        return opened[-1]

    monkeypatch.setattr(KnowledgeStore, "_connect", counted)
    with store.reading():
        store.disabled_entry_ids(["manual"])
        with store.reading():
            store.disabled_entry_ids(["manual"])
        store.disabled_entry_ids(["manual"])  # the inner block left the connection open
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")
    store.disabled_entry_ids(["manual"])
    assert len(opened) == 2


def test_each_pack_keeps_its_own_keyword_order(tmp_path):
    # Every card of "big" says the keyword a different number of times, so no two tie.
    big = _pack("big", entries=[
        _entry(f"第{i}幕", "水神登场。" * (i + 1) + "落幕。") for i in range(60)
    ])
    small = _pack("small", entries=[_entry("设定集", "只在最后提了一句水神。" + "别的事情写了很多。" * 30)])
    store = _store(tmp_path, big, small)
    exact, overall, by_pack = store.lexical_candidates_by_pack(
        "水神", pack_ids=["big", "small"], limit=8,
    )
    assert exact == []
    _exact, expected = store.lexical_candidates("水神", pack_ids=["big", "small"], limit=8)
    assert overall == expected
    big_ids = set(_ids(store, "big").values())
    small_id = _ids(store, "small")["设定集"]
    # The long card of "small" is nowhere near the best eight overall...
    assert set(overall) <= big_ids
    # ...and still leads its own pack, while "big" keeps its own order.
    assert by_pack == {"big": overall, "small": [small_id]}


def test_rare_passages_are_fragments_few_cards_hold(tmp_path):
    pack = _pack("memes", entries=[
        _entry("摩擦", "一方毫无还手之力。这是网络流行语。"),
        _entry("甲", "这是网络流行语。"),
        _entry("乙", "这也是网络流行语。"),
    ])
    store = _store(tmp_path, pack)
    ids = _ids(store, "memes")
    terms = passage_terms("毫无还手之力，网络流行语", cjk_chars=3, latin_chars=4)
    assert terms == ["毫无还", "无还手", "还手之", "手之力", "网络流", "络流行", "流行语"]
    # Three cards hold the second run: not rare, so it marks none of them.
    assert store.rare_passage_counts(terms, pack_groups=[["memes"]], max_entries=2, min_shared=2) == {
        ids["摩擦"]: 4,
    }
    # One shared fragment is below ``min_shared``.
    assert store.rare_passage_counts(terms[:1], pack_groups=[["memes"]], max_entries=2, min_shared=2) == {}


def test_a_carried_card_still_holds_its_passages(tmp_path):
    pack = _pack("memes", entries=[
        _entry("甲", "独一无二的句子在这里。"),
        _entry("乙", "独一无二的句子在这里。"),
        _entry("丙", "独一无二的句子在这里。"),
        _entry("丁", "别处没有的话放这儿。"),
        _entry("戊", "别处没有的话放这儿。"),
    ])
    store = _store(tmp_path, pack)
    ids = _ids(store, "memes")
    common = passage_terms("独一无二的句子", cjk_chars=3, latin_chars=4)
    # Three holders: leaving one out must not make the passage rare for the others.
    assert store.rare_passage_counts(
        common, pack_groups=[["memes"]], max_entries=2, min_shared=2, exclude_ids={ids["甲"]},
    ) == {}
    rare = passage_terms("别处没有的话", cjk_chars=3, latin_chars=4)
    assert store.rare_passage_counts(
        rare, pack_groups=[["memes"]], max_entries=2, min_shared=2, exclude_ids={ids["丁"]},
    ) == {ids["戊"]: 4}


def test_a_disabled_card_does_not_hold_passages(tmp_path):
    pack = _pack("memes", entries=[
        _entry("甲", "独一无二的句子在这里。"),
        _entry("乙", "独一无二的句子在这里。"),
        _entry("丙", "独一无二的句子在这里。"),
    ])
    store = _store(tmp_path, pack, disabled=["丙"])
    ids = _ids(store, "memes")
    terms = passage_terms("独一无二的句子", cjk_chars=3, latin_chars=4)
    assert store.rare_passage_counts(terms, pack_groups=[["memes"]], max_entries=2, min_shared=2) == {
        ids["甲"]: 5, ids["乙"]: 5,
    }


def test_a_passage_is_rare_within_one_material_type(tmp_path):
    knowledge = _pack("lore", entries=[_entry("设定", "这是别处没有的话。")])
    corpus = _pack("lines", material_type="corpus", entries=[
        _entry(f"台词{i}", "这是别处没有的话。") for i in range(5)
    ])
    store = _store(tmp_path, knowledge, corpus)
    terms = passage_terms("别处没有的话", cjk_chars=3, latin_chars=4)
    counts = store.rare_passage_counts(
        terms, pack_groups=[["lore"], ["lines"]], max_entries=2, min_shared=2,
    )
    assert counts == {_ids(store, "lore")["设定"]: 4}
    assert store.rare_passage_counts(
        terms, pack_groups=[["lore", "lines"]], max_entries=2, min_shared=2,
    ) == {}


def test_bigrams_adjacent_across_a_break_are_not_a_passage(tmp_path):
    # The index stores "今天 天气 明天 天下": the phrases match, the text does not.
    pack = _pack("memes", entries=[_entry("闲话", "今天，天气。明天，天下。")])
    store = _store(tmp_path, pack)
    terms = ["今天气", "明天下"]
    assert store.rare_passage_counts(terms, pack_groups=[["memes"]], max_entries=2, min_shared=2) == {}
    real = _pack("real", entries=[_entry("真话", "今天气温高，明天下雨。")])
    store = _store(tmp_path / "second", real)
    assert store.rare_passage_counts(terms, pack_groups=[["real"]], max_entries=2, min_shared=2) == {
        _ids(store, "real")["真话"]: 2,
    }


def test_matches_across_breaks_elsewhere_do_not_hide_the_real_holder(tmp_path):
    # Two cards hold the bigrams of both fragments apart; only one holds the text.
    pack = _pack("memes", entries=[
        _entry("甲", "星河，河图，图谱。"),
        _entry("乙", "星河，河图，图谱。"),
        _entry("丙", "这张星河图谱很美。"),
    ])
    store = _store(tmp_path, pack)
    terms = passage_terms("星河图谱", cjk_chars=3, latin_chars=4)
    assert terms == ["星河图", "河图谱"]
    assert store.rare_passage_counts(terms, pack_groups=[["memes"]], max_entries=2, min_shared=2) == {
        _ids(store, "memes")["丙"]: 2,
    }


def test_a_passage_not_settled_within_the_matches_checked_is_not_rare(tmp_path, monkeypatch):
    monkeypatch.setattr(store_module, "MAX_PASSAGE_MATCHES", 3)
    pack = _pack("memes", entries=[
        _entry("甲", "星河，河图。"),
        _entry("乙", "星河，河图。"),
        _entry("丙", "星河图一。"),
        _entry("丁", "星河图二。"),
        _entry("戊", "星河图三。"),
    ])
    store = _store(tmp_path, pack)
    # The first three matches hold one real holder; the other two lie past them.
    assert store.rare_passage_counts(["星河图"], pack_groups=[["memes"]], max_entries=2, min_shared=1) == {}
    monkeypatch.setattr(store_module, "MAX_PASSAGE_MATCHES", 64)
    assert store.rare_passage_counts(["星河图"], pack_groups=[["memes"]], max_entries=2, min_shared=1) == {}
    few = _store(tmp_path / "few", _pack("memes", entries=[*pack["entries"][:3]]))
    assert few.rare_passage_counts(["星河图"], pack_groups=[["memes"]], max_entries=2, min_shared=1) == {
        _ids(few, "memes")["丙"]: 1,
    }
    # Exactly as many matches as are checked, all of them checked: settled.
    monkeypatch.setattr(store_module, "MAX_PASSAGE_MATCHES", 3)
    assert few.rare_passage_counts(["星河图"], pack_groups=[["memes"]], max_entries=2, min_shared=1) == {
        _ids(few, "memes")["丙"]: 1,
    }


def test_marks_inside_a_cjk_run_split_its_passages():
    assert passage_terms("猫・犬。鳥・魚", cjk_chars=3, latin_chars=4) == []
    assert passage_terms("東京都・大阪府", cjk_chars=3, latin_chars=4) == ["東京都", "大阪府"]
    # The long-vowel mark is part of a word.
    assert passage_terms("コーヒー", cjk_chars=3, latin_chars=4) == ["コーヒ", "ーヒー"]


def test_words_of_four_letters_are_passages(tmp_path):
    pack = _pack("docs", entries=[
        _entry("Migrations", "Use the rollback strategy when a migration fails."),
        _entry("Backups", "Keep one copy off the machine."),
    ])
    store = _store(tmp_path, pack)
    terms = passage_terms("What is the Rollback strategy?", cjk_chars=3, latin_chars=4)
    assert terms == ["what", "rollback", "strategy"]
    assert store.rare_passage_counts(terms, pack_groups=[["docs"]], max_entries=2, min_shared=2) == {
        _ids(store, "docs")["Migrations"]: 2,
    }


def test_small_talk_fragments_never_mark_a_card():
    assert "今天好累啊" in PROBES
    terms = message_passage_terms("今天好累啊，对面毫无还手之力")
    assert not {"今天好", "天好累", "好累啊"} & set(terms)
    assert {"毫无还", "无还手", "还手之", "手之力"} <= set(terms)


# ── vectors, pack by pack ────────────────────────────────────────────

def _unit(*rows):
    matrix = np.asarray(rows, dtype=np.float32)
    return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def _snapshot(pack_of_row, entry_ids, matrix, *, chunk_indexes=None):
    packs = tuple(dict.fromkeys(pack_of_row))
    return VectorSnapshot(
        model_id="m",
        entry_ids=np.asarray(entry_ids, dtype=np.int64),
        pack_ids=packs,
        chunk_pack_index=np.asarray([packs.index(pack) for pack in pack_of_row], dtype=np.int32),
        matrix=matrix,
        chunk_indexes=np.asarray(chunk_indexes or [0] * len(entry_ids), dtype=np.int32),
    )


def test_every_pack_has_its_own_leaders_and_any_candidate_its_score():
    # Six close cards in "a", then "b" with a clear leader that would not make a shared cut of four.
    matrix = _unit(*[[1, 0.02 * i, 0] for i in range(6)], [0.6, 0, 0.8], [0.1, 0, 1.0], [0.3, 1.0, 0])
    snapshot = _snapshot(["a"] * 6 + ["b"] * 3, list(range(1, 10)), matrix)
    query = np.array([1, 0, 0], dtype=np.float32)
    found = pack_semantic_matches(snapshot, query, pack_ids=["a", "b"], leaders=2, entry_ids=[5, 9])
    assert [match.entry_id for match in found.leaders["a"]] == [1, 2]
    assert [match.entry_id for match in found.leaders["b"]] == [7, 9]
    assert found.leaders["b"][0].score == pytest.approx(0.6)
    # Entry 5 is no leader of its pack; it was asked for, so its real score is there.
    assert found.scores[5].score == pytest.approx(float(matrix[4] @ query))
    assert found.scores[9].score == pytest.approx(float(matrix[8] @ query))
    assert 6 not in found.scores


def test_an_entry_scores_by_its_best_chunk():
    matrix = _unit([0.2, 1, 0], [1, 0.1, 0], [0.5, 0.5, 0])
    snapshot = _snapshot(["a"] * 3, [1, 1, 2], matrix, chunk_indexes=[0, 1, 0])
    found = pack_semantic_matches(
        snapshot, np.array([1, 0, 0], dtype=np.float32), pack_ids=["a"], leaders=1, entry_ids=[1],
    )
    assert found.scores[1].chunk_index == 1
    assert found.scores[1].score == pytest.approx(float(matrix[1][0]))


def test_carried_cards_leave_the_candidates_but_not_the_material():
    matrix = _unit([1, 0, 0], [0.9, 0.1, 0], [0.5, 0.5, 0])
    snapshot = _snapshot(["a"] * 3, [1, 2, 3], matrix)
    query = np.array([1, 0, 0], dtype=np.float32)
    plain = pack_semantic_matches(snapshot, query, pack_ids=["a"], leaders=2)
    carried = pack_semantic_matches(
        snapshot, query, pack_ids=["a"], leaders=2, skipped_entry_ids={1}, entry_ids=[1, 2],
    )
    assert [match.entry_id for match in carried.leaders["a"]] == [2, 3]
    assert 1 not in carried.scores
    # What small talk scores against the pack must not change with the session.
    assert carried.materials["a"].key == plain.materials["a"].key
    disabled = pack_semantic_matches(snapshot, query, pack_ids=["a"], leaders=2, disabled_entry_ids={1})
    assert disabled.materials["a"].key != plain.materials["a"].key
    assert disabled.materials["a"].rows.tolist() == [1, 2]


def test_a_packs_material_keeps_its_name_while_another_pack_changes():
    first = _snapshot(["a", "a", "b"], [1, 2, 3], _unit([1, 0], [0, 1], [1, 1]))
    # "b" was replaced (new entry ids, more rows) and loaded first this time.
    second = _snapshot(["b", "b", "a", "a"], [8, 9, 1, 2], _unit([1, 1], [1, 0.5], [1, 0], [0, 1]))
    query = np.array([1, 0], dtype=np.float32)
    before = pack_semantic_matches(first, query, pack_ids=["a", "b"], leaders=1).materials
    after = pack_semantic_matches(second, query, pack_ids=["a", "b"], leaders=1).materials
    assert before["a"].key == after["a"].key
    assert before["b"].key != after["b"].key


# ── the rules ────────────────────────────────────────────────────────

def _stored(entry_id, pack_id, title):
    return StoredEntry(
        entry_id=entry_id, pack_id=pack_id, title=title, terms={}, tags=[],
        summary="", content="", disabled=False,
    )


_CHAT_BARS = PackThresholds(dual=0.74, semantic=0.82, lead=0.04, passage=0.51)
_MANUAL_BARS = PackThresholds(dual=0.55, semantic=0.62, lead=0.035, passage=0.5)


def _pick(*, packs, scores, passages=None, entries=None, text="随便一句话", **more):
    entries = entries or {
        1: _stored(1, "chat", "梗一"), 2: _stored(2, "chat", "梗二"),
        11: _stored(11, "manual", "计费"), 12: _stored(12, "manual", "安装"),
    }
    return select_hits(
        text,
        entries=entries,
        usable=set(entries),
        exact_ids=more.get("exact_ids", []),
        lexical_ids=more.get("lexical_ids", []),
        named_ids=more.get("named_ids", []),
        packs=packs,
        scores={entry_id: SemanticMatch(entry_id, score, 0) for entry_id, score in scores.items()},
        passages=passages,
    )


def test_a_keyword_candidate_is_judged_by_its_own_packs_dual_bar():
    hits = _pick(
        packs={
            "chat": PackEvidence(_CHAT_BARS, lexical=[1]),
            "manual": PackEvidence(_MANUAL_BARS, lexical=[11]),
        },
        # 0.70 is below the chat pack's bar, 0.64 above the manual's.
        scores={1: 0.70, 11: 0.64},
    )
    assert [(hit.entry_id, hit.strength) for hit in hits] == [(11, 2)]


def test_a_keyword_candidate_past_its_packs_top_does_not_count():
    lexical = [*range(100, 108), 11]  # eight others first
    hits = _pick(packs={"manual": PackEvidence(_MANUAL_BARS, lexical=lexical)}, scores={11: 0.6})
    assert hits == []


def test_meaning_alone_leads_within_its_own_pack():
    hits = _pick(
        packs={
            # Two close cards under their pack's bar...
            "chat": PackEvidence(_CHAT_BARS, leaders=[SemanticMatch(1, 0.80, 0), SemanticMatch(2, 0.79, 0)]),
            # ...do not stand between this leader and its own runner-up.
            "manual": PackEvidence(_MANUAL_BARS, leaders=[SemanticMatch(11, 0.70, 3), SemanticMatch(12, 0.40, 0)]),
        },
        scores={},
    )
    assert [(hit.entry_id, hit.strength, hit.semantic_chunk) for hit in hits] == [(11, 1, 3)]


def test_meaning_alone_still_needs_the_lead_over_its_own_runner_up():
    hits = _pick(
        packs={"manual": PackEvidence(
            _MANUAL_BARS, leaders=[SemanticMatch(11, 0.70, 0), SemanticMatch(12, 0.69, 0)],
        )},
        scores={},
    )
    assert hits == []


@pytest.mark.parametrize(
    "shared, score, bars, expected",
    [
        (2, 0.52, _CHAT_BARS, [(1, 2)]),   # two passages, over the pack's passage bar
        (4, 0.52, _CHAT_BARS, [(1, 2)]),
        (1, 0.70, _CHAT_BARS, []),         # one passage is not enough, whatever the score
        (2, 0.50, _CHAT_BARS, []),         # under the passage bar (0.51)
        (2, 0.90, None, []),               # no calibration for the pack yet
    ],
)
def test_shared_passages_need_two_and_the_packs_passage_bar(shared, score, bars, expected):
    hits = _pick(packs={"chat": PackEvidence(bars)}, scores={1: score}, passages={1: shared})
    assert [(hit.entry_id, hit.strength) for hit in hits] == expected


def test_shared_passages_without_a_vector_do_not_count():
    assert _pick(packs={"chat": PackEvidence(_CHAT_BARS)}, scores={}, passages={1: 5}) == []


def test_a_named_card_still_comes_first():
    hits = _pick(
        text="说说梗二吧",
        packs={"chat": PackEvidence(_CHAT_BARS)},
        scores={1: 0.9, 2: 0.1},
        passages={1: 3},
        named_ids=[2],
    )
    assert [(hit.entry_id, hit.strength) for hit in hits] == [(2, 3), (1, 2)]


def test_the_passage_bar_is_the_background_median_never_under_the_floor():
    colloquial = thresholds_for("knowledge", Background(high=0.667, base=0.515, samples=128))
    assert colloquial.passage == pytest.approx(0.515)
    assert colloquial.dual == pytest.approx(0.667 + 0.5 * (0.667 - 0.515))
    manual = thresholds_for("knowledge", Background(high=0.479, base=0.338, samples=128))
    assert manual.passage == 0.5
    # Corpus keeps its extra margin on the two older bars only.
    corpus = thresholds_for("corpus", Background(high=0.667, base=0.515, samples=128))
    assert corpus.dual > colloquial.dual and corpus.passage == colloquial.passage
    assert thresholds_for("knowledge", None) is None


# ── calibration ──────────────────────────────────────────────────────

async def _inline(fn, *args):
    return fn(*args)


def _calibration(probes):
    calibration = Calibration()
    calibration._probes.vectors["m"] = probes
    return calibration


async def _settled(calibration):
    while calibration._tasks:
        await asyncio.gather(*calibration._tasks)


async def test_backgrounds_are_measured_per_pack_off_the_lookup():
    probes = np.tile(np.eye(1, 4, dtype=np.float32), (40, 1))
    snapshot = SimpleNamespace(
        model_id="m", specification=None,
        # Pack "a" matches every probe exactly; pack "b" matches none.
        matrix=np.array([[1, 0, 0, 0], [0, 1, 0, 0]], dtype=np.float32),
    )
    materials = {
        "a": PackMaterial(rows=np.array([0]), key="rows-a"),
        "b": PackMaterial(rows=np.array([1]), key="rows-b"),
    }
    calibration = _calibration(probes)
    assert calibration.backgrounds(snapshot, materials, _inline) == {}
    assert len(calibration._tasks) == 1, "one worker measures them one after another"
    await _settled(calibration)
    known = calibration.backgrounds(snapshot, materials, _inline)
    assert known["a"].high == pytest.approx(1.0)
    assert known["b"].high == pytest.approx(0.0)
    assert not calibration._tasks


async def test_a_background_stays_while_the_packs_rows_stay():
    probes = np.tile(np.eye(1, 4, dtype=np.float32), (40, 1))
    first = SimpleNamespace(model_id="m", specification=None, matrix=np.eye(2, 4, dtype=np.float32))
    material = {"a": PackMaterial(rows=np.array([0]), key="rows-1")}
    calibration = _calibration(probes)
    calibration.backgrounds(first, material, _inline)
    await _settled(calibration)
    # A reloaded snapshot with the same rows of this pack: served at once.
    reloaded = SimpleNamespace(model_id="m", specification=None, matrix=np.eye(2, 4, dtype=np.float32))
    assert calibration.backgrounds(reloaded, material, _inline)["a"].high == pytest.approx(1.0)
    assert not calibration._tasks
    # Other rows, or other encoder resources, are measured anew.
    changed = {"a": PackMaterial(rows=np.array([1]), key="rows-2")}
    assert calibration.backgrounds(reloaded, changed, _inline) == {}
    await _settled(calibration)
    assert calibration.backgrounds(reloaded, changed, _inline)["a"].high == pytest.approx(0.0)
    other_resources = SimpleNamespace(
        model_id="m", specification={"model_sha256": "f" * 64}, matrix=np.eye(2, 4, dtype=np.float32),
    )
    assert calibration.backgrounds(other_resources, changed, _inline) == {}
    await _settled(calibration)
    # One background per pack and model is kept, not one per reload.
    assert len(calibration._backgrounds) == 1


async def test_a_failed_measurement_does_not_stop_the_next_pack(monkeypatch):
    probes = np.tile(np.eye(1, 4, dtype=np.float32), (40, 1))
    snapshot = SimpleNamespace(model_id="m", specification=None, matrix=np.eye(2, 4, dtype=np.float32))
    materials = {
        "a": PackMaterial(rows=np.array([0]), key="rows-a"),
        "b": PackMaterial(rows=np.array([0]), key="rows-b"),
    }
    calls = []

    async def flaky(fn, *args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("thread pool gone")
        return fn(*args)

    calibration = _calibration(probes)
    calibration.backgrounds(snapshot, materials, flaky)
    await _settled(calibration)
    known = calibration.backgrounds(snapshot, materials, flaky)
    assert "a" not in known and known["b"].high == pytest.approx(1.0)
    # Not asked again before the retry delay...
    assert not calibration._pending and not calibration._tasks
    # ...and the failure was not kept: after it, the pack is measured again.
    monkeypatch.setattr(passive_module, "BACKGROUND_RETRY_SECONDS", 0.0)
    calibration.backgrounds(snapshot, materials, flaky)
    await _settled(calibration)
    assert calibration.backgrounds(snapshot, materials, flaky)["a"].high == pytest.approx(1.0)
    assert not calibration._failed_at


async def test_a_replaced_snapshot_is_read_but_never_measured():
    probes = np.tile(np.eye(1, 4, dtype=np.float32), (40, 1))
    old = SimpleNamespace(model_id="m", specification=None, matrix=np.eye(2, 4, dtype=np.float32))
    calibration = _calibration(probes)
    stale = {"a": PackMaterial(rows=np.array([1]), key="rows-old")}
    assert calibration.backgrounds(old, stale, _inline, schedule=False) == {}
    assert not calibration._pending and not calibration._tasks
    current = {"a": PackMaterial(rows=np.array([0]), key="rows-new")}
    calibration.backgrounds(old, current, _inline)
    await _settled(calibration)
    # Known ones are still served to it.
    assert calibration.backgrounds(old, current, _inline, schedule=False)["a"].high == pytest.approx(1.0)


async def test_a_lookup_whose_snapshot_was_replaced_measures_nothing(tmp_path, fast_indexer):  # noqa: F811
    service = await _ready(tmp_path, MarkerEmbedder(_MEME_MARKERS), [_meme_pack()])
    try:
        text = "对面太强了，我们毫无还手之力"
        for _ in range(100):  # the probes first; they are embedded off the lookup
            await service.turn_context(text=text)
            if service._calibration.probes("marker-40") is not None:
                break
            await asyncio.sleep(0.01)
        await _settled(service._calibration)
        service._calibration._backgrounds.clear()
        snapshot, key = service._vector_snapshot()
        calls = []

        def replaced():
            calls.append(1)
            return (snapshot if len(calls) == 1 else SimpleNamespace(), key)

        service._vector_snapshot = replaced
        result = await service.turn_context(text=text)
        # The lookup itself went on with the snapshot it took first.
        assert result["retrieval_mode"] == "hybrid" and result["result"] == "miss"
        assert len(calls) >= 2
        assert not service._calibration._pending and not service._calibration._tasks
        del service._vector_snapshot
        await service.turn_context(text=text)
        assert service._calibration._pending or service._calibration._tasks or service._calibration._backgrounds
    finally:
        await service.stop()
