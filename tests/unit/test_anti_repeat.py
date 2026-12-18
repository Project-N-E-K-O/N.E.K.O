# -*- coding: utf-8 -*-
"""Unit tests for memory.anti_repeat: proactive-repeat BM25 corpus,
scorer, and soft-hint prompt injection.

Five contracts:

1. AntiRepeatCorpus.record_output ngramizes/stores AI output; discard text below minimum
   length without polluting DF, and evict oldest entries beyond ANTI_REPEAT_BG_WINDOW.
2. bm25_score rewards high-IDF unique topic words, barely scoring high-DF common words
   to avoid false positives for connective wording such as today/feel.
3. End-to-end score_draft: empty corpus/short drafts score 0; repeated same-topic
   drafts increase scores linearly.
4. top_recent_topics returns the K highest-ranking ngrams from the last 5 entries,
   reminding the model these were already discussed.
5. Persistence round trips and clear.
"""  # noqa: DOCSTRING_CJK
from __future__ import annotations

import asyncio
import json
import os
import threading
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from config import ANTI_REPEAT_BG_WINDOW, ANTI_REPEAT_FG_TTL_SECONDS
from config.prompts.prompts_directives import (
    RECENT_TOPIC_HINT_PROMPT_BLOCK,
    PROACTIVE_REGEN_AVOID_INSTRUCTION,
    render_recent_topics_block,
    render_regen_avoid_instruction,
)
from memory.anti_repeat import (
    AntiRepeatCorpus,
    _ngrams,
    bm25_score,
)


# ── helpers ──────────────────────────────────────────────────


def _build_store(tmp_path) -> AntiRepeatCorpus:
    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    s = AntiRepeatCorpus()
    s._config_manager = cm
    return s


# Chinese text long enough to exceed ANTI_REPEAT_MIN_DRAFT_TOKENS, mainly for record_output's normal-text tests.
LONG_TIGER = (
    "今天我又想到那只老虎了，那只在森林深处缓慢踱步的橙黄色生物，"
    "眼里的猎手与孤独都让我难忘，老虎、老虎、老虎、森林。"
)
LONG_FRUIT = (
    "我决定下午去买一些水果，葡萄、芒果、桃子和荔枝，"
    "再带一点奶油挞，最好顺路把书店那本《人类群星闪耀时》也买回家慢慢看。"
)


# -- 1. record_output basics and rolling window --


def test_record_output_records_normal_text(tmp_path):
    s = _build_store(tmp_path)
    name = "Neko"
    s.record_output(name, LONG_TIGER, is_proactive=True, now=1000.0)
    # Verify storage through score_draft at the same now, inside FG TTL.
    total, _ = s.score_draft(name, LONG_TIGER, now=1000.0)
    assert total > 0


def test_record_output_skips_short_text(tmp_path):
    """Do not store AI output below MIN_DRAFT_TOKENS ngrams, preventing short acknowledgments from inflating DF."""
    s = _build_store(tmp_path)
    name = "Neko"
    s.record_output(name, "嗯。", is_proactive=False, now=1000.0)
    s.record_output(name, "好的", is_proactive=False, now=1001.0)
    s.record_output(name, "嗯。", is_proactive=True, now=1002.0)
    # Corpus stays empty before and after persistence.
    with s._get_lock(name):
        assert s._load_unlocked(name) == []


def test_record_output_rolling_window(tmp_path):
    s = _build_store(tmp_path)
    name = "Neko"
    for i in range(ANTI_REPEAT_BG_WINDOW + 30):
        # Generate slightly different long text each time to avoid identical-ngram deduplication.
        text = f"第{i}天的随想，今天发生了一些有趣的事情，让我想了很久，编号{i}"
        # Extend beyond MIN_DRAFT_TOKENS.
        text = text * 3
        s.record_output(name, text, is_proactive=False, now=float(i))
    with s._get_lock(name):
        window = s._load_unlocked(name)
    assert len(window) == ANTI_REPEAT_BG_WINDOW
    # Evict oldest entries; earliest retained ts should be 30 after removing the first 30.
    timestamps = [e["ts"] for e in window]
    assert min(timestamps) >= 30.0


# ── 2. bm25_score ────────────────────────────────────────────


def test_bm25_empty_inputs_return_zero():
    assert bm25_score([], [["a", "b"]]) == (0.0, {})
    assert bm25_score(["a"], []) == (0.0, {})


def test_bm25_high_idf_topic_word_dominates():
    """Rare-topic words with DF=1/3 must strictly outscore common words with DF=3/3.

    BG=FG=3 synchronized documents, so interdocument distribution determines IDF; TF saturation
    reduces ratios around this scale to about 2.4x. Assert strictly greater only.
    """
    docs = [
        ["今天", "天气", "好", "老虎"],          # Unique tiger topic.
        ["今天", "想", "吃", "苹果"],            # Unique apple topic.
        ["今天", "学", "了", "数学"],            # Unique mathematics topic.
    ]
    draft = ["今天", "老虎"]
    total, per_term = bm25_score(draft, docs)
    assert total > 0
    assert "老虎" in per_term
    if "今天" in per_term:
        assert per_term["老虎"] > per_term["今天"]


def test_bm25_with_large_bg_separates_rare_term():
    """Unique terms in large BG windows should have clearly separated IDF."""
    # 20 BG entries lack "老虎" (tiger); all 5 FG entries contain it.
    bg_filler = [["今天", "天气", "好", f"话题{i}"] for i in range(15)]
    fg_tiger = [["今天", "看见", "老虎", "森林"] for _ in range(5)]
    bg_docs = bg_filler + fg_tiger
    fg_docs = fg_tiger
    draft = ["今天", "老虎"]
    _total, per_term = bm25_score(draft, fg_docs, bg_docs)
    assert "老虎" in per_term
    # Tiger BG DF=5/20 has high IDF; today DF=20/20 gives IDF=0 and no score.
    assert "今天" not in per_term or per_term["老虎"] > per_term["今天"] * 5


def test_bm25_unseen_term_zero():
    docs = [["a", "b", "c"]]
    total, per_term = bm25_score(["z"], docs)
    assert total == 0.0
    assert per_term == {}


# ── 3. score_draft end-to-end ─────────────────────────────────


def test_score_draft_empty_corpus_zero(tmp_path):
    s = _build_store(tmp_path)
    total, _ = s.score_draft("Neko", LONG_TIGER)
    assert total == 0.0


def test_score_draft_short_draft_zero(tmp_path):
    s = _build_store(tmp_path)
    s.record_output("Neko", LONG_TIGER, now=1.0)
    total, _ = s.score_draft("Neko", "嗯。")
    assert total == 0.0


def test_score_draft_repeating_topic_scores_high(tmp_path):
    """Five consecutive tiger-topic entries plus a tiger draft produce high BM25."""
    s = _build_store(tmp_path)
    name = "Neko"
    for i in range(5):
        s.record_output(name, LONG_TIGER + f"（第{i}次）", now=float(i))
    # New same-topic draft; now=5 is within FG TTL, so all 5 are foreground.
    total_same, terms_same = s.score_draft(name, LONG_TIGER + "（新一次）", now=5.0)
    # Entirely different-topic draft.
    total_diff, _ = s.score_draft(name, LONG_FRUIT, now=5.0)
    assert total_same > total_diff
    assert "老虎" in terms_same or any("虎" in t for t in terms_same)


def test_score_draft_topic_words_ranked_first(tmp_path):
    """With mostly unrelated large-window BG and same-topic FG, every top-K per_term comes from
    FG tiger text, without BG filler ngrams.

    Assert all top-K come from FG rather than contain '虎': many frequent LONG_TIGER
    bigrams/trigrams share DF=5/25 and IDF, tying tiger terms with forest/that/unforgettable
    terms. Dict insertion order breaks ranking ties, and process hash randomization changes it,
    so specifically requiring '虎' cannot be stable."""  # noqa: DOCSTRING_CJK
    s = _build_store(tmp_path)
    name = "Neko"
    # 20 BG filler entries without tiger/forest topics.
    bg_marker = "今天去了号地方看到新奇的东西编号事物让印象深刻感觉时间过得很快"
    for i in range(20):
        s.record_output(name, bg_marker + f"片段{i}{i}{i}", now=float(i))
    # 5 FG entries all discuss tigers.
    for i in range(20, 25):
        s.record_output(name, LONG_TIGER + f"（第{i}次想到）", now=float(i))
    _total, terms = s.score_draft(
        name, "我又想起了老虎，那只森林里的老虎依然让我难忘", now=25.0
    )
    assert terms
    # All top 5 ngrams should come from LONG_TIGER, never BG filler combinations.
    top5 = list(terms.keys())[:5]
    for t in top5:
        assert t in LONG_TIGER, (
            f"top-ranked ngram {t!r} not from FG text, leaked from BG? top5={top5}"
        )


# -- 3b. FG TTL / idle deadlock fix --
#
# Production incident: proactive chat triggers during user inactivity, but drops never write corpus; only
# successful delivery or actual user replies do. Recent same-topic screen commentary freezes the idle FG window,
# repeatedly producing high BM25, still above DROP after regeneration, causing permanent drops and silence
# ("proactive BM25 regen still over drop"). Fix: include only FG entries within TTL
# because repetition/TF is recent evidence, while leaving BG unbounded to preserve IDF context.


def test_split_fg_bg_bg_full_fg_ttl_filtered():
    """_split_fg_bg: BG = whole window, unfiltered (full IDF context preserved);
    FG = only the trailing entries that are within the TTL."""
    now = 1_000_000.0
    window = [
        {"ts": now - 5000.0, "ngrams": ["old1", "x"], "is_proactive": False},   # Far beyond TTL.
        {"ts": now - 4000.0, "ngrams": ["old2", "x"], "is_proactive": False},   # Far beyond TTL.
        {"ts": now - 100.0, "ngrams": ["fresh1", "x"], "is_proactive": True},   # Within TTL.
        {"ts": now - 10.0, "ngrams": ["fresh2", "x"], "is_proactive": True},    # Within TTL.
    ]
    fg_docs, bg_docs = AntiRepeatCorpus._split_fg_bg(window, fg_window=5, now=now)
    assert len(bg_docs) == 4                                   # BG has no time-based trimming.
    assert fg_docs == [["fresh1", "x"], ["fresh2", "x"]]       # FG retains only TTL-valid entries.


def test_split_fg_bg_all_stale_yields_empty_fg():
    """All entries stale -> FG empty (bm25_score hits `not fg_docs` -> 0); BG still present."""
    now = 1_000_000.0
    window = [
        {"ts": now - 5000.0, "ngrams": ["old1"], "is_proactive": False},
        {"ts": now - 4000.0, "ngrams": ["old2"], "is_proactive": False},
    ]
    fg_docs, bg_docs = AntiRepeatCorpus._split_fg_bg(window, fg_window=5, now=now)
    assert bg_docs == [["old1"], ["old2"]]
    assert fg_docs == []


def test_score_draft_idle_frozen_window_ages_out(tmp_path):
    """Five same-topic entries freeze the FG: scores high within the TTL (would
    trigger regen/drop); after idling past the TTL the score drops to 0 and the
    draft passes -- the exact release point of the idle deadlock."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 1_000_000.0
    for i in range(5):
        s.record_output(name, LONG_TIGER + f"（第{i}次）", now=base + i)
    draft = LONG_TIGER + "（又想到了）"
    total_fresh, _ = s.score_draft(name, draft, now=base + 5)
    assert total_fresh > 0
    total_stale, terms_stale = s.score_draft(
        name, draft, now=base + ANTI_REPEAT_FG_TTL_SECONDS + 60
    )
    assert total_stale == 0.0
    assert terms_stale == {}


def test_score_draft_bg_idf_survives_after_fg_ttl(tmp_path):
    """FG aging past the TTL only affects TF, not BG: one within-TTL entry plus a
    batch of long-expired ones -- a rare topic word still scores via the full-BG
    IDF (if BG were TTL-trimmed too, that context would be lost)."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 1_000_000.0
    bg_marker = "今天去了号地方看到新奇的东西编号事物让印象深刻感觉时间过得很快"
    for i in range(20):  # 20 expired nontiger entries contribute only IDF background.
        s.record_output(name, bg_marker + f"片段{i}{i}{i}", now=base - 100_000.0 + i)
    s.record_output(name, LONG_TIGER, now=base)  # The only TTL-valid entry discusses tigers.
    draft = LONG_TIGER + "（再想）"
    total, terms = s.score_draft(name, draft, now=base + 1)
    assert total > 0
    assert "老虎" in terms or any("虎" in t for t in terms)
    # Discriminating assertion (Greptile P2): total>0 is insufficient; one BG tiger document still gives positive IDF around 0.29.
    # Real scores with all 21 BG documents must strictly exceed hypothetical scores after TTL also trims BG
    # to the sole fresh document, raising topic DF to 1/1 and collapsing IDF from about 2.69 to 0.29. This actually
    # pins complete BG context without TTL, preventing future accidental BG filtering.
    draft_ngrams = _ngrams(draft)
    fg_only = [_ngrams(LONG_TIGER)]  # TTL-trimmed BG would retain only this fresh document.
    total_if_bg_trimmed, _ = bm25_score(draft_ngrams, fg_only, fg_only)
    assert total > total_if_bg_trimmed


# -- 3c. No user interaction plus long-window repeated content --


def test_unanswered_proactive_repeat_detects_non_consecutive_exact_repeat(tmp_path):
    """A third exact draft triggers even when unrelated outputs separate it."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 1_000_000.0
    draft = "屏幕上这个新的小猫按钮好好看啊，快点点一下看看吧。"
    fillers = [
        "窗外好像开始下雨了，玻璃上的水珠慢慢连成了几条细线。",
        "刚才那段音乐的节奏变轻了，像是从很远的地方飘过来。",
        "桌面右边多了一个新文件，名字看起来像是今天刚保存的。",
        "现在的光线有点暖，整个房间看起来比刚才安静了不少。",
        "任务栏上的时间已经不早了，今天好像一下子就过去了。",
        "这个页面的配色换成了深色，和前一个窗口的感觉完全不同。",
    ]
    timeline = [
        draft,
        *fillers[:3],
        draft,
        *fillers[3:],
    ]
    for index, text in enumerate(timeline):
        s.record_output(
            name,
            text,
            is_proactive=True,
            now=base + index * 900.0,
        )

    now = base + len(timeline) * 900.0
    signal = s.score_unanswered_proactive_draft(
        name,
        draft,
        silence_since=base - 1.0,
        now=now,
    )

    assert signal.triggered is True
    assert signal.match_count == 2
    assert signal.considered_count == len(timeline)
    assert signal.best_similarity >= 0.85
    assert signal.repeated_terms
    # The first two template instances exceed the short BM25's 10-minute TTL; this test pins the long window.
    bm25_total, _ = s.score_draft(name, draft, now=now)
    assert bm25_total == 0.0


def test_unanswered_proactive_repeat_needs_multiple_matches(tmp_path):
    """One similar prior draft is weak evidence and must not trigger intervention."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 2_000_000.0
    text = "屏幕上这个新的小猫按钮好好看啊，快点点一下看看吧。"
    s.record_output(name, text, is_proactive=True, now=base)

    signal = s.score_unanswered_proactive_draft(
        name,
        text,
        silence_since=base - 1.0,
        now=base + 60.0,
    )

    assert signal.triggered is False
    assert signal.match_count == 1
    assert signal.considered_count == 1


def test_unanswered_proactive_repeat_scores_short_latin_reminders(tmp_path):
    """Concise proactive reminders bypass only the stricter generic BM25 floor."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 2_500_000.0
    text = "Recuerda levantarte, estirarte y beber agua."
    assert len(_ngrams(text)) < 12

    s.record_output(name, text, is_proactive=True, now=base)
    s.record_output(name, text, is_proactive=True, now=base + 60.0)

    signal = s.score_unanswered_proactive_draft(
        name,
        text,
        silence_since=base - 1.0,
        now=base + 120.0,
    )

    assert signal.triggered is True
    assert signal.match_count == 2
    assert signal.considered_count == 2


def test_unanswered_proactive_repeat_resets_after_real_user_message(tmp_path):
    """A genuine user message invalidates older unanswered-repeat evidence."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 3_000_000.0
    text = "屏幕上这个新的小猫按钮好好看啊，快点点一下看看吧。"
    s.record_output(name, text, is_proactive=True, now=base)
    s.record_output(name, text + "真的很可爱。", is_proactive=True, now=base + 60.0)

    signal = s.score_unanswered_proactive_draft(
        name,
        text,
        silence_since=base + 120.0,
        now=base + 180.0,
    )

    assert signal.triggered is False
    assert signal.match_count == 0
    assert signal.considered_count == 0


def test_unanswered_proactive_repeat_drops_entries_beyond_max_age(tmp_path):
    """Proactive outputs older than the configured window are not evidence."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 5_000_000.0
    text = "屏幕上这个新的小猫按钮好好看啊，快点点一下看看吧。"
    s.record_output(name, text, is_proactive=True, now=base)
    s.record_output(name, text + "真的很可爱。", is_proactive=True, now=base + 60.0)

    signal = s.score_unanswered_proactive_draft(
        name,
        text,
        silence_since=base - 1_000_000.0,
        max_age_seconds=86_400.0,
        now=base + 90_000.0,
    )

    assert signal.triggered is False
    assert signal.considered_count == 0


def test_unanswered_proactive_repeat_ignores_regular_ai_outputs(tmp_path):
    """Regular AI replies cannot fabricate an ignored-proactive signal."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 4_000_000.0
    text = "屏幕上这个新的小猫按钮好好看啊，快点点一下看看吧。"
    s.record_output(name, text, is_proactive=False, now=base)
    s.record_output(name, text, is_proactive=False, now=base + 60.0)

    signal = s.score_unanswered_proactive_draft(
        name,
        text,
        silence_since=base - 1.0,
        now=base + 120.0,
    )

    assert signal.triggered is False
    assert signal.considered_count == 0


# ── 4. top_recent_topics ──────────────────────────────────────


def test_top_recent_topics_returns_topic_words(tmp_path):
    """Large BG window + a few FG entries focused on one topic → every ngram
    top_recent_topics returns comes from the FG (not the BG filler). Same assertion
    strategy as ``test_score_draft_topic_words_ranked_first`` — avoids the
    hash-randomization tie-break flakiness."""
    s = _build_store(tmp_path)
    name = "Neko"
    bg_marker = "今天去了号地方看到新奇的东西编号事物让印象深刻时间过得很快"
    for i in range(20):
        s.record_output(name, bg_marker + f"片段{i}{i}{i}", now=float(i))
    for i in range(20, 25):
        s.record_output(name, LONG_TIGER + f"（第{i}次）", now=float(i))
    topics = s.top_recent_topics(name, k=6, now=25.0)
    assert topics
    for t in topics:
        assert t in LONG_TIGER, (
            f"top topic {t!r} leaked from BG filler; topics={topics}"
        )


def test_top_recent_topics_stale_fg_returns_empty(tmp_path):
    """FG fully past the TTL -> no "recently discussed" topics to hint -> returns
    empty (dual to score_draft)."""
    s = _build_store(tmp_path)
    name = "Neko"
    base = 1_000_000.0
    for i in range(5):
        s.record_output(name, LONG_TIGER + f"（第{i}次）", now=base + i)
    assert s.top_recent_topics(name, now=base + 5)  # Topic exists while fresh.
    assert s.top_recent_topics(
        name, now=base + ANTI_REPEAT_FG_TTL_SECONDS + 60
    ) == []


def test_top_recent_topics_empty_corpus(tmp_path):
    s = _build_store(tmp_path)
    assert s.top_recent_topics("Neko") == []


def test_top_recent_topics_k_zero(tmp_path):
    s = _build_store(tmp_path)
    s.record_output("Neko", LONG_TIGER, now=1.0)
    assert s.top_recent_topics("Neko", k=0) == []


# -- 5. Persistence round trip and clear --


def test_round_trip_from_disk(tmp_path):
    name = "Neko"
    s1 = _build_store(tmp_path)
    s1.record_output(name, LONG_TIGER, now=1.0)
    s2 = _build_store(tmp_path)
    total, _ = s2.score_draft(name, LONG_TIGER, now=1.0)
    assert total > 0


def test_corrupt_file_starts_empty(tmp_path):
    name = "Neko"
    char_dir = os.path.join(str(tmp_path), name)
    os.makedirs(char_dir, exist_ok=True)
    with open(os.path.join(char_dir, "anti_repeat_corpus.json"), "w") as f:
        f.write("{not json")
    s = _build_store(tmp_path)
    assert s.score_draft(name, LONG_TIGER) == (0.0, {})


def test_clear_removes_all(tmp_path):
    s = _build_store(tmp_path)
    name = "Neko"
    s.record_output(name, LONG_TIGER, now=1.0)
    s.clear(name)
    assert s.score_draft(name, LONG_TIGER) == (0.0, {})


# ── 6. ngram extraction ───────────────────────────────────────


def test_ngrams_basic_cjk():
    ng = _ngrams("今天天气好")
    # Detect at least some bigrams including "天气" (weather) or "今天" (today).
    assert any("天" in n for n in ng)


def test_ngrams_empty_returns_empty():
    assert _ngrams("") == []
    # None follows ``text or ""`` fallback, equivalent to empty; pass None explicitly to verify tolerance.
    assert _ngrams(None) == []  # type: ignore[arg-type]


# -- 7. Render recent-topic and regeneration-avoidance prompts --


@pytest.mark.parametrize("lang", list(RECENT_TOPIC_HINT_PROMPT_BLOCK.keys()))
def test_render_recent_topics_block_per_lang(lang):
    out = render_recent_topics_block(["老虎", "葡萄", "数学"], lang)
    assert "老虎" in out
    assert "葡萄" in out
    assert out.startswith("\n")


def test_render_recent_topics_empty():
    assert render_recent_topics_block([], "zh") == ""


@pytest.mark.parametrize("lang", list(PROACTIVE_REGEN_AVOID_INSTRUCTION.keys()))
def test_render_regen_avoid_instruction_per_lang(lang):
    out = render_regen_avoid_instruction(["老虎", "葡萄"], lang)
    assert "老虎" in out and "葡萄" in out


def test_render_regen_avoid_empty():
    assert render_regen_avoid_instruction([], "zh") == ""


def test_recent_topics_block_falls_back_to_en():
    """Unsupported languages fall back to English; require a nonempty string."""
    out = render_recent_topics_block(["foo"], "und")
    assert "foo" in out


# -- 8. arecord_output persists outside the event loop --


@pytest.mark.asyncio
async def test_arecord_output_persists_off_the_event_loop(tmp_path, monkeypatch):
    """The corpus write must not run on the caller's event loop thread.

    record_output ends in atomic_write_json, whose tail is an unbounded
    os.fsync. This corpus is written on EVERY committed assistant reply, so
    on the realtime session's loop that physical flush lands between audio
    chunks. Asserting on the writing thread pins the property itself, not
    the mere presence of an asyncio.to_thread call.
    """
    from memory import anti_repeat as anti_repeat_module

    store = _build_store(tmp_path)
    loop_thread = threading.get_ident()
    write_threads: list[int] = []
    real_write = anti_repeat_module.atomic_write_json

    def _spy(*args, **kwargs):
        write_threads.append(threading.get_ident())
        return real_write(*args, **kwargs)

    monkeypatch.setattr(anti_repeat_module, "atomic_write_json", _spy)

    await store.arecord_output("妮可", LONG_TIGER, is_proactive=False)

    assert write_threads, "arecord_output 必须真的落盘"
    assert loop_thread not in write_threads, (
        "落盘跑在了事件循环线程上——fsync 会掐住音频"
    )
    assert store._load_unlocked("妮可"), "内容必须真的进了 corpus"


@pytest.mark.asyncio
async def test_arecord_output_stamps_time_at_the_call_site(tmp_path, monkeypatch):
    """The timestamp is read when the coroutine is called, not whenever the
    worker thread happens to get scheduled.

    Two back-to-back records can reach the pool in either order, and the
    window is trimmed by ts — so the clock has to be read on the caller's
    side. Asserting on the *thread* that reads it is what distinguishes the
    two designs; asserting on the value alone cannot.
    """
    from memory import anti_repeat as anti_repeat_module

    store = _build_store(tmp_path)
    loop_thread = threading.get_ident()
    clock_threads: list[int] = []

    def _clock() -> float:
        clock_threads.append(threading.get_ident())
        return 1234.5

    monkeypatch.setattr(anti_repeat_module, "_now", _clock)

    await store.arecord_output("妮可", LONG_TIGER, is_proactive=True)

    assert clock_threads, "时间戳必须真的取过"
    assert clock_threads[0] == loop_thread, (
        "时间戳在 worker 线程里取的——两次投递的先后顺序就不再可信"
    )
    window = store._load_unlocked("妮可")
    assert [entry["ts"] for entry in window] == [1234.5]
    assert window[0]["is_proactive"] is True


@pytest.mark.asyncio
async def test_apreload_reads_without_holding_the_data_lock(tmp_path, monkeypatch):
    """A slow first read must not make loop-side scorers wait on a worker lock."""
    store = _build_store(tmp_path)
    started = threading.Event()
    release = threading.Event()

    def _slow_read(_name):
        started.set()
        assert release.wait(timeout=5)
        return []

    monkeypatch.setattr(store, "_read_window_from_disk", _slow_read)
    preload = asyncio.create_task(store.apreload("妮可"))
    assert await asyncio.to_thread(started.wait, 5)

    lock = store._get_lock("妮可")
    acquired = lock.acquire(blocking=False)
    if acquired:
        lock.release()
    release.set()
    assert await preload is None

    assert acquired, "the worker held the data lock while performing disk I/O"
    assert store._cache["妮可"] == []


@pytest.mark.asyncio
async def test_apreload_caches_empty_window_after_disk_lookup_failure(
    tmp_path, monkeypatch
):
    """A failed warmup must not make the event loop retry the same disk read."""
    store = _build_store(tmp_path)
    calls = 0

    def _failed_read(_name):
        nonlocal calls
        calls += 1
        raise OSError("memory root unavailable")

    monkeypatch.setattr(store, "_read_window_from_disk", _failed_read)

    await store.apreload("妮可")
    staged = store.stage_output("妮可", LONG_TIGER, now=1.0)

    assert store._cache["妮可"]
    assert staged is not None
    assert calls == 1, "stage_output retried disk I/O synchronously after warmup failed"


def test_the_per_turn_callers_use_the_async_twin():
    """The two per-turn call sites must not fall back to the sync writer.

    Both run inside a coroutine on the realtime session's loop; a plain
    record_output there puts an unbounded fsync on that loop. The guard in
    scripts/check_async_blocking.py cannot see this pair (its documented
    depth-1 limit stops one hop short), so it is pinned here instead.
    """
    import pathlib

    repo_root = pathlib.Path(__file__).resolve().parents[2]
    for rel in _PER_TURN_CALL_SITES:
        source = (repo_root / rel).read_text(encoding="utf-8")
        assert "stage_output(" in source and "flush_staged_detached(" in source, (
            f"{rel} 必须走两段式：内存更新在收尾信号之前，落盘摘出去"
        )
        assert ".record_output(" not in source, (
            f"{rel} 回退到了同步 record_output —— 那会把 fsync 压在会话循环上"
        )


_PER_TURN_CALL_SITES = (
    "main_logic/omni_offline_client/_lifecycle.py",
    "main_logic/core/proactive_stream.py",
)


def test_the_per_turn_callers_never_await_the_flush():
    """Nothing cancellable may sit between "delivered" and "report delivered".

    Both call sites flush after the turn's terminal signals are already out,
    and both then return the value their caller uses as the record that the
    turn committed. An ``await`` in that stretch reintroduces a cancellation
    point past the point of no return: ``CancelledError`` is a
    ``BaseException``, so it skips the surrounding ``except Exception`` and the
    ``return``, and the caller books an already-visible turn as undelivered.
    """
    import ast
    import pathlib

    repo_root = pathlib.Path(__file__).resolve().parents[2]
    offenders = []
    for rel in _PER_TURN_CALL_SITES:
        tree = ast.parse((repo_root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Await):
                continue
            call = node.value
            if not isinstance(call, ast.Call):
                continue
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in {"aflush_staged", "arecord_output"}:
                offenders.append(f"{rel}:{node.lineno} await {name}(...)")

    assert not offenders, (
        "这些 per-turn 调用点又把落盘 await 回了提交路径上：\n  "
        + "\n  ".join(offenders)
        + "\n用 flush_staged_detached() —— 到这一步这轮对用户已经发生完了，"
        "取消不该把「已投递」倒回成「没投递」"
    )


def test_the_data_lock_is_never_held_across_the_disk_write(tmp_path):
    """Scoring runs on the event loop and takes the same per-name lock.

    ``arecord_output`` hands the whole record to a worker; if that worker held
    the data lock across ``atomic_write_json`` (tail: an unbounded fsync), a
    concurrent ``score_draft`` on the loop would block on the worker — exactly
    the stall the off-loading exists to remove. So the write must happen with
    the data lock released.
    """
    from memory import anti_repeat as anti_repeat_module

    store = _build_store(tmp_path)
    store.record_output("妮可", LONG_TIGER, now=1.0)  # Initialize locks/cache.
    held_during_write: list[bool] = []
    real_write = anti_repeat_module.atomic_write_json

    def _spy(*args, **kwargs):
        lock = store._get_lock("妮可")
        acquired = lock.acquire(blocking=False)
        held_during_write.append(not acquired)
        if acquired:
            lock.release()
        return real_write(*args, **kwargs)

    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(anti_repeat_module, "atomic_write_json", _spy)
        store.record_output("妮可", LONG_FRUIT, now=2.0)
    finally:
        monkeypatch.undo()

    assert held_during_write == [False], (
        "落盘时数据锁还握着——事件循环上的 score_draft 会卡在这次 fsync 上"
    )


def test_a_stale_snapshot_never_overwrites_a_newer_one(tmp_path):
    """Workers can reach the disk out of order; the older window must lose.

    Writes no longer happen under the data lock, so two records can be staged
    in caller order yet reach ``atomic_write_json`` in the opposite order. The
    staged sequence number, not the winner of the write lock, decides.
    """
    store = _build_store(tmp_path)
    store.record_output("妮可", LONG_TIGER, now=1.0)
    store.record_output("妮可", LONG_FRUIT, now=2.0)

    fresh = json.loads(
        (tmp_path / "妮可" / "anti_repeat_corpus.json").read_text(encoding="utf-8")
    )
    newest_seq = store._staged_seq["妮可"]

    # Late stale snapshot with seq below the persisted one must be discarded.
    store._flush_snapshot("妮可", {"version": 1, "window": []}, newest_seq - 1)

    after = json.loads(
        (tmp_path / "妮可" / "anti_repeat_corpus.json").read_text(encoding="utf-8")
    )
    assert after == fresh, "陈旧快照把新窗口盖回去了"
    assert len(after["window"]) == 2


def test_entries_stay_ordered_by_timestamp(tmp_path):
    """Out-of-order arrivals must not make an older reply look like the newest.

    Scoring takes the trailing slice of the window as "the most recent
    entries", so ordering has to hold even when workers land out of order.
    """
    store = _build_store(tmp_path)
    store.record_output("妮可", LONG_FRUIT, now=200.0)
    store.record_output("妮可", LONG_TIGER, now=100.0)  # The older late entry.

    window = store._load_unlocked("妮可")
    assert [entry["ts"] for entry in window] == [100.0, 200.0]


class _GatedAsyncio:
    """Stands in for ``anti_repeat.asyncio``: parks at the to_thread boundary."""

    def __init__(self, reached: "asyncio.Event", release: "asyncio.Event") -> None:
        self._reached = reached
        self._release = release

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def to_thread(self, fn, *args, **kwargs):
        self._reached.set()
        await self._release.wait()
        return await asyncio.to_thread(fn, *args, **kwargs)


@pytest.mark.asyncio
async def test_the_corpus_is_updated_before_arecord_output_yields(tmp_path, monkeypatch):
    """Scoring must never miss the reply that was just committed.

    Only the disk write is off-loaded; the in-memory update runs on the
    caller's thread, before the coroutine yields at all. Deferring the whole
    record to a worker leaves a window in which the loop runs the next turn's
    score_draft / top_recent_topics against a corpus that is still missing
    this reply — and repeats it.

    Observed exactly at the to_thread boundary: that is the first instant the
    loop can run anything else, and it is where the two designs differ.
    """
    from memory import anti_repeat as anti_repeat_module

    store = _build_store(tmp_path)
    reached = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(
        anti_repeat_module, "asyncio", _GatedAsyncio(reached, release),
    )

    task = asyncio.create_task(store.arecord_output("妮可", LONG_TIGER, now=1.0))
    await asyncio.wait_for(reached.wait(), timeout=5)

    # Coroutine just yielded before persistence starts, but corpus must already contain the entry.
    total, _terms = store.score_draft("妮可", LONG_TIGER, now=1.0)
    assert total > 0, "协程让出时 corpus 还没更新，下一轮打分会漏掉刚说过的这句"

    release.set()
    await asyncio.wait_for(task, timeout=5)


# -- 9. flush_staged_detached has no cancellation points on commit paths --


@pytest.mark.asyncio
async def test_detached_flush_still_reaches_disk(tmp_path):
    """Detaching must not turn the write into a no-op."""
    store = _build_store(tmp_path)
    staged = store.stage_output("妮可", LONG_TIGER, now=1.0)
    assert staged is not None

    store.flush_staged_detached(staged)
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not store._detached_flushes:
            break
    assert not store._detached_flushes, "摘下来的落盘 task 没跑完"

    reloaded = _build_store(tmp_path)
    total, _terms = reloaded.score_draft("妮可", LONG_TIGER, now=1.0)
    assert total > 0, "落盘没到盘上，重启后这条就丢了"


@pytest.mark.asyncio
async def test_cancelling_the_caller_cannot_rewind_a_delivered_turn(tmp_path):
    """The caller must reach its `return` even when cancelled at the flush.

    This is the whole reason the flush is detached. The turn's terminal
    signals are already out by this point, so the delivery has happened; if
    cancellation could still unwind past the return, the caller would book it
    as undelivered and the same proactive line could be sent again.
    """
    from memory import anti_repeat as anti_repeat_module

    store = _build_store(tmp_path)
    terminal_signals = asyncio.Event()
    reached_return = asyncio.Event()

    # Block persistence inside to_thread, deterministically distinguishing cancellation points without gambling on
    # whether thread round trips finish during sleep(0).
    reached_disk = asyncio.Event()
    release_disk = asyncio.Event()
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        anti_repeat_module, "asyncio", _GatedAsyncio(reached_disk, release_disk),
    )
    try:
        async def _deliver() -> bool:
            staged = store.stage_output("妮可", LONG_TIGER, now=1.0)
            await terminal_signals.wait()   # Simulate TTS finalization and both turn-end sites.
            store.flush_staged_detached(staged)
            reached_return.set()
            return True

        task = asyncio.create_task(_deliver())
        await asyncio.sleep(0)
        terminal_signals.set()
        await asyncio.sleep(0)

        # After finalization signals, the coroutine must already have returned; detached persistence leaves no
        # suspension points. Awaiting aflush_staged again would still block it on disk writes.
        assert reached_return.is_set(), (
            "收尾信号之后仍有挂起点 —— 落盘被 await 回了提交路径上"
        )

        # Cancellation arrives only now, with no remaining suspension point to receive it; credentials still return normally.
        task.cancel()
        assert await task is True
    finally:
        release_disk.set()
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not store._detached_flushes:
                break
        monkeypatch.undo()

    assert not store._detached_flushes, "摘出去的落盘 task 没跑完就泄漏了"


def test_detached_flush_without_a_running_loop_is_a_no_op(tmp_path):
    """No loop to attach to must degrade quietly, never fsync inline."""
    # Falling back to synchronous in-place persistence for synchronous callers/closed loops would reintroduce
    # the fsync removed here. Prefer losing best-effort work.
    store = _build_store(tmp_path)
    staged = store.stage_output("妮可", LONG_TIGER, now=1.0)

    store.flush_staged_detached(staged)

    assert not store._detached_flushes
    assert not os.path.exists(store._file_path("妮可")), (
        "没有事件循环时不该就地落盘"
    )


def test_detached_flush_ignores_a_none_handle(tmp_path):
    """stage_output returns None for skipped text; that must stay harmless."""
    store = _build_store(tmp_path)
    store.flush_staged_detached(None)
    assert not store._detached_flushes


def test_stale_flush_is_refused_while_the_cloud_import_fence_is_closed(monkeypatch, tmp_path):
    """A snapshot staged before a cloud import must not land on top of it.

    Eviction alone cannot stop it: the snapshot's sequence is still above
    `_written_seq`, so it takes the write lock, passes the check and writes the
    old payload over the file the import just restored — which no later fence
    can undo. The write barrier therefore has to live inside the flush, the way
    `memory/anti_repeat_effects.py` already does it.
    """
    import memory.anti_repeat as anti_repeat_module
    from utils.cloudsave_runtime import MaintenanceModeError

    corpus = anti_repeat_module.AntiRepeatCorpus()
    config_manager = SimpleNamespace(memory_dir=str(tmp_path))
    corpus._config_manager = config_manager
    (tmp_path / "Neko").mkdir()

    calls: list[str] = []

    @contextmanager
    def _closed_fence(_config_manager, *, operation="write", target=""):
        calls.append(target)
        raise MaintenanceModeError("importing", operation=operation, target=target)
        yield  # pragma: no cover - unreachable, keeps this a generator

    monkeypatch.setattr(
        "utils.cloudsave_runtime.cloudsave_writable_transaction", _closed_fence
    )

    corpus._flush_snapshot("Neko", {"version": 1, "window": [{"stale": True}]}, 5)

    # Both names must be the file this store actually writes. They read
    # "anti_repeat.json" -- a separate literal from the write path, which had
    # drifted -- so the first assertion pinned the drift and the second was
    # vacuous, checking the absence of a file that could never appear.
    assert calls == ["memory/Neko/anti_repeat_corpus.json"]
    assert not (tmp_path / "Neko" / "anti_repeat_corpus.json").exists()
    # The sequence must NOT advance: the write never happened.
    assert corpus._written_seq.get("Neko", 0) == 0


def test_a_retired_corpus_write_does_not_recreate_a_removed_directory(tmp_path):
    """The corpus lazily creates memory/<name>/ on every write.

    Fencing alone only covers snapshots staged BEFORE the eviction, so an
    output committed while a delete or rename-away was still in flight ran once
    the lifecycle operation released its fence and made the directory the
    caller had just removed reappear -- with a sidecar in it, so the deleted
    identity looked like it still had memory.
    """
    import shutil

    corpus = _build_store(tmp_path)
    (tmp_path / "Neko").mkdir()
    corpus.record_output("Neko", LONG_TIGER, now=1_700_000_000.0)
    assert (tmp_path / "Neko" / "anti_repeat_corpus.json").exists()

    corpus.retire_character("Neko")
    shutil.rmtree(tmp_path / "Neko")

    corpus.record_output("Neko", LONG_TIGER, now=1_700_000_001.0)

    assert not (tmp_path / "Neko").exists()


def test_evicting_a_live_corpus_identity_does_not_retire_it(tmp_path):
    """A cloud-save import replaces the files of a LIVE character.

    Retiring it would deny it the lazy directory creation every sibling memory
    writer gets, so a profile that ships no managed memory files would never
    persist while the character is in active use. Eviction is also what lifts
    an earlier retirement -- directory existence never does.
    """
    import shutil

    corpus = _build_store(tmp_path)
    (tmp_path / "Neko").mkdir()
    corpus.retire_character("Neko")
    shutil.rmtree(tmp_path / "Neko")
    corpus.record_output("Neko", LONG_TIGER, now=1_700_000_000.0)
    assert not (tmp_path / "Neko").exists()

    corpus.evict_character("Neko")

    assert "Neko" not in corpus._retired
    corpus.record_output("Neko", LONG_TIGER, now=1_700_000_001.0)
    assert (tmp_path / "Neko" / "anti_repeat_corpus.json").exists()


# ── code-bearing drafts are outside anti-repeat entirely ──────
#
# A product decision, not a leak fix: code is rare enough in a character's
# speech to be worth skipping the GATE for, not merely the report. Measured
# before it was taken -- 0 of 9597 strings in the shipped corpora and 0 of 2470
# stored assistant replies carry any code shape.


def _tiger_with(marker: str) -> str:
    """The corpus's own long draft, carrying one code opener.

    On its OWN line: a reference definition is a leading construct, so
    "[cfg]: /srv/token" appended mid-line is not one and must not fire.
    """
    return LONG_TIGER + chr(10) + marker


CODE_MARKERS = (
    "`x`",
    "```",
    "<div>",
    "<!--",
    "{{ a }}",
    "${ a }",
    "https://example.com/a",
    "[cfg]: /srv/token",
)


@pytest.mark.parametrize("marker", CODE_MARKERS)
def test_a_code_bearing_draft_is_never_ingested(tmp_path, marker):
    s = _build_store(tmp_path)
    s.record_output("Neko", _tiger_with(marker), is_proactive=True, now=1000.0)
    with s._get_lock("Neko"):
        assert s._load_unlocked("Neko") == []


@pytest.mark.parametrize("marker", CODE_MARKERS)
def test_a_code_bearing_draft_is_never_scored(tmp_path, marker):
    """Scored against a corpus that HAS the same text, so a 0 means the skip.

    Ingesting the clean spelling first is what stops this passing merely
    because the corpus is empty.
    """
    s = _build_store(tmp_path)
    s.record_output("Neko", LONG_TIGER, is_proactive=True, now=1000.0)
    assert s.score_draft("Neko", LONG_TIGER, now=1000.0)[0] > 0
    assert s.score_draft("Neko", _tiger_with(marker), now=1000.0) == (0.0, {})


def test_the_unanswered_proactive_signal_skips_code_too(tmp_path):
    """The third entry point. All three agree or the corpus contradicts itself."""
    s = _build_store(tmp_path)
    for i in range(4):
        s.record_output("Neko", LONG_TIGER, is_proactive=True, now=1000.0 + i)

    clean = s.score_unanswered_proactive_draft(
        "Neko", LONG_TIGER, silence_since=900.0, now=1010.0
    )
    assert clean.triggered, "the control must fire, or the skip proves nothing"

    fenced = s.score_unanswered_proactive_draft(
        "Neko", _tiger_with("`x`"), silence_since=900.0, now=1010.0
    )
    assert not fenced.triggered
    assert fenced.match_count == 0


def test_ordinary_speech_still_reaches_all_three_entry_points(tmp_path):
    """The dual: the skip must not swallow a character's normal punctuation.

    All three, because the skip is one shared predicate: a kaomoji that only
    the two cheap-to-write entry points were checked against would leave the
    third free to disagree with them.
    """
    s = _build_store(tmp_path)
    speech = LONG_TIGER + "（｀・ω・´）～～～ >_< 1/2"
    for i in range(4):
        s.record_output("Neko", speech, is_proactive=True, now=1000.0 + i)
    with s._get_lock("Neko"):
        assert s._load_unlocked("Neko") != []
    assert s.score_draft("Neko", speech, now=1000.0)[0] > 0
    assert s.score_unanswered_proactive_draft(
        "Neko", speech, silence_since=900.0, now=1010.0
    ).triggered
