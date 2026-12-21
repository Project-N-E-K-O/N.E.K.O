import os
import sys
from collections import deque

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../../")))

from main_logic.proactive_chat import decisions as sr_sources
from main_logic.proactive_chat import candidate_selection
from main_logic.proactive_chat import generation as sr_parsing
from main_logic.proactive_chat import service as proactive_service
from main_logic.proactive_chat import state as sr
from config.prompts import prompts_proactive as proactive_prompts
from config.prompts.prompts_proactive import get_proactive_format_sections


def test_phase1_aggregate_budget_keeps_complete_source_sections():
    first_header = "--- 第一来源 ---"
    first_candidate = "1. 完整候选标题"
    second_header = "--- 第二来源 ---"
    second_candidate = "1. 不应进入提示词的候选标题"
    first_part = first_header + "\n" + first_candidate
    from utils.tokenize import count_tokens

    merged = proactive_service._merge_phase1_parts_within_token_budget(
        [(first_header, [first_candidate]), (second_header, [second_candidate])],
        max_tokens=count_tokens(first_part),
    )

    assert merged == first_part


def test_phase1_aggregate_budget_keeps_later_sections_after_overflow():
    first_header = "--- 第一来源 ---"
    first_candidate = "1. 第一条完整候选"
    overflowing_candidate = "2. " + "长" * 1000
    second_header = "--- 第二来源 ---"
    second_candidate = "1. 第二来源的较短候选"
    second_part = second_header + "\n" + second_candidate
    expected = "\n\n".join([first_header + "\n" + first_candidate, second_part])
    from utils.tokenize import count_tokens

    merged = proactive_service._merge_phase1_parts_within_token_budget(
        [
            (first_header, [first_candidate, overflowing_candidate]),
            (second_header, [second_candidate]),
        ],
        max_tokens=count_tokens(expected),
    )

    assert merged == expected


def test_phase1_fallback_records_keep_multiline_candidate_together():
    records = proactive_service._phase1_fallback_records(
        "【B站内容雷达】\n1. 过长标题\n作者 | 推荐依据\n简介: 详情\n2. 第二条标题\n作者二"
    )

    assert records == [
        "【B站内容雷达】\n1. 过长标题\n作者 | 推荐依据\n简介: 详情",
        "2. 第二条标题\n作者二",
    ]

def test_parse_unified_phase1_marks_explicit_music_and_meme_pass():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[MUSIC] PASS
[MEME] [PASS]
"""
    )

    assert parsed["music_keyword"] is None
    assert parsed["meme_keyword"] is None
    assert parsed["music_pass"] is True
    assert parsed["meme_pass"] is True


def test_phase1_web_candidates_are_balanced_across_modes(monkeypatch):
    monkeypatch.setattr(candidate_selection, "_should_skip_source", lambda _key: False)
    sources = {
        "personal": {
            "links": [
                {"title": f"following-{index}", "url": f"https://b/{index}"}
                for index in range(5)
            ]
        },
        "video": {
            "links": [
                {"title": f"video-{index}", "url": f"https://v/{index}"}
                for index in range(5)
            ]
        },
    }

    selected = proactive_service._round_robin_phase1_links(
        ["personal", "video"], sources, total=6
    )

    assert len(selected["personal"]) == 3
    assert len(selected["video"]) == 3
    assert all(link["mode"] == "personal" for link in selected["personal"])


def test_parse_web_screening_result_accepts_traditional_chinese_fields():
    parsed = sr_parsing._parse_web_screening_result(
        "來源：喵宇宙社群\n序號：2\n話題：繁體社群卡牌"
    )

    assert parsed == {"source": "喵宇宙社群", "number": "2", "title": "繁體社群卡牌"}


def test_phase1_numbered_selection_accepts_rendered_title_prefix():
    prefix = "相同的截斷標題"
    first = {
        "title": prefix + "甲",
        "phase1_rendered_title": prefix,
        "source": "喵宇宙社区",
    }
    second = {
        "title": prefix + "乙",
        "phase1_rendered_title": prefix,
        "source": "喵宇宙社区",
    }

    selected = sr_parsing._lookup_link_by_phase1_selection(
        {"title": prefix, "source": "喵宇宙社区", "number": "2"},
        [first, second],
    )

    assert selected is second


def test_phase1_selection_uses_source_local_number_for_duplicate_titles():
    first = {
        "title": "同名社区卡",
        "source": "喵宇宙社区",
        "dedupe_key": "neko-community:first",
    }
    second = {
        "title": "同名社区卡",
        "source": "喵宇宙社区",
        "dedupe_key": "neko-community:second",
    }

    selected = sr_parsing._lookup_link_by_phase1_selection(
        {"title": "同名社区卡", "source": "喵宇宙社区", "number": "2"},
        [first, second],
    )

    assert selected is second


def test_phase1_selection_accepts_neko_community_source_alias():
    link = {
        "title": "社区卡牌",
        "source": "喵宇宙社区",
        "mode": "community",
    }
    distractor = {"title": "社区卡牌", "source": "其他来源"}

    for alias in (
        "N.E.K.O Community",
        "N.E.K.O \u30b3\u30df\u30e5\u30cb\u30c6\u30a3",
        "喵宇宙社群",
    ):
        assert sr_parsing._is_neko_community_phase1_source(alias)
        assert proactive_service._is_neko_community_phase1_source(alias)
    assert (
        sr_parsing._lookup_link_by_phase1_selection(
            {"title": "社区卡牌", "source": "N.E.K.O Community", "number": "1"},
            [distractor, link],
        )
        is link
    )


def test_phase1_ambiguous_duplicate_title_does_not_fallback_without_number():
    links = [
        {
            "title": "同名社区卡",
            "source": "喵宇宙社区",
            "dedupe_key": "neko-community:first",
        },
        {
            "title": "同名社区卡",
            "source": "喵宇宙社区",
            "dedupe_key": "neko-community:second",
        },
    ]

    for number in (None, "invalid"):
        assert (
            sr_parsing._lookup_link_by_phase1_selection(
                {"title": "同名社区卡", "source": "喵宇宙社区", "number": number},
                links,
            )
            is None
        )


def test_phase1_candidate_numbers_are_source_local_when_sources_interleave():
    links = [
        {"title": "微博一", "source": "微博"},
        {"title": "社区一", "source": "喵宇宙社区"},
        {"title": "微博二", "source": "微博"},
        {"title": "社区二", "source": "喵宇宙社区"},
    ]

    numbered = candidate_selection._number_phase1_links_by_source(links)

    assert [(number, link["title"]) for number, link in numbered] == [
        (1, "微博一"),
        (1, "社区一"),
        (2, "微博二"),
        (2, "社区二"),
    ]
    assert (
        sr_parsing._lookup_link_by_phase1_selection(
            {"title": "社区二", "source": "喵宇宙社区", "number": "2"}, links
        )
        is links[3]
    )


def test_phase1_candidate_numbers_continue_across_source_sections():
    positions: dict[str, int] = {}
    personal_links = [{"title": "个人动态", "source": "B站"}]
    video_links = [{"title": "视频推荐", "source": "B站"}]

    first_section = candidate_selection._number_phase1_links_by_source(
        personal_links, source_positions=positions
    )
    second_section = candidate_selection._number_phase1_links_by_source(
        video_links, source_positions=positions
    )

    assert [number for number, _ in first_section] == [1]
    assert [number for number, _ in second_section] == [2]
    assert (
        sr_parsing._lookup_link_by_phase1_selection(
            {"title": "视频推荐", "source": "B站", "number": "2"},
            personal_links + video_links,
        )
        is video_links[0]
    )


def test_phase1_title_fallback_wins_when_numbered_candidate_disagrees():
    first = {"title": "第一张卡", "source": "喵宇宙社区"}
    second = {"title": "第二张卡", "source": "喵宇宙社区"}

    selected = sr_parsing._lookup_link_by_phase1_selection(
        {"title": "第二张卡", "source": "喵宇宙社区", "number": "1"},
        [first, second],
    )

    assert selected is second


def test_phase1_numbered_selection_requires_exact_title_match():
    first = {"title": "A", "source": "喵宇宙社区"}
    second = {"title": "A|B", "source": "喵宇宙社区"}

    selected = sr_parsing._lookup_link_by_phase1_selection(
        {"title": "A|B", "source": "喵宇宙社区", "number": "1"},
        [first, second],
    )

    assert selected is second


def test_phase1_lookup_maps_escaped_community_title_to_canonical_card():
    links = candidate_selection._round_robin_phase1_links(
        ["community"],
        {
            "community": {
                "links": [{"title": "A|B", "source": "喵宇宙社区"}]
            }
        },
        total=1,
    )["community"]

    assert links[0]["phase1_title"] == r"A\u007cB"
    assert (
        sr_parsing._lookup_link_by_phase1_selection(
            {"title": r"A\u007cB", "source": "喵宇宙社区", "number": "1"},
            links,
        )
        is links[0]
    )
    assert sr_parsing._lookup_link_by_title(r"A\u007cB", links) is links[0]
    assert links[0]["title"] == "A|B"


def test_phase1_reserves_budget_for_linkless_window_context(monkeypatch):
    monkeypatch.setattr(candidate_selection, "_should_skip_source", lambda _key: False)
    sources = {
        "window": {"formatted_content": "当前窗口：Project N.E.K.O"},
        "news": {
            "links": [
                {"title": f"news-{index}", "url": f"https://news/{index}"}
                for index in range(20)
            ]
        },
    }

    fallback_modes = proactive_service._phase1_linkless_modes(
        ["window", "news"], sources
    )
    selected = proactive_service._round_robin_phase1_links(
        ["window", "news"], sources, total=12 - len(fallback_modes)
    )

    assert fallback_modes == ["window"]
    assert len(selected["news"]) == 11


def test_bilibili_following_wins_duplicate_from_video_radar(monkeypatch):
    monkeypatch.setattr(candidate_selection, "_should_skip_source", lambda _key: False)
    duplicate_url = "https://www.bilibili.com/video/BVduplicate"
    sources = {
        "personal": {
            "links": [
                {
                    "title": "关注UP刚更新",
                    "url": duplicate_url,
                    "lane": "following",
                    "bvid": "BVduplicate",
                }
            ]
        },
        "video": {
            "links": [
                {
                    "title": "首页里的同一视频",
                    "url": duplicate_url,
                    "lane": "home",
                    "bvid": "BVduplicate",
                },
                {
                    "title": "另一个视频",
                    "url": "https://www.bilibili.com/video/BVother",
                    "lane": "hot",
                    "bvid": "BVother",
                },
            ]
        },
    }

    selected = proactive_service._round_robin_phase1_links(
        ["personal", "video"], sources, total=3
    )

    assert [item["bvid"] for item in selected["personal"]] == ["BVduplicate"]
    assert [item["bvid"] for item in selected["video"]] == ["BVother"]


def test_phase1_passes_when_all_source_candidates_are_empty():
    decision = sr_parsing._decide_phase1_channels([], None, has_unfinished_thread=False)

    assert decision.result is not None
    assert decision.result.body["reason_code"] == "PASS_MODEL_PASS"
    assert decision.active_channels == []


def test_bilibili_internal_metadata_is_not_exposed_in_source_links():
    primary, links = sr_sources.build_proactive_response(
        "WEB",
        {
            "selected_web_link": {
                "title": "视频",
                "url": "https://www.bilibili.com/video/BV1",
                "source": "B站",
                "mode": "video",
                "bvid": "BV1",
                "content_summary": "内部摘要",
                "description_hint": "内部简介",
            }
        },
    )

    assert primary == "video"
    assert links == [
        {
            "title": "视频",
            "url": "https://www.bilibili.com/video/BV1",
            "source": "B站",
            "mode": "video",
        }
    ]


def test_parse_unified_phase1_keyword_is_not_pass():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[MUSIC]
关键词：passion fruit
[MEME]
关键词：disaster girl
"""
    )

    assert parsed["music_keyword"] == "passion fruit"
    assert parsed["meme_keyword"] == "disaster girl"
    assert parsed["music_pass"] is False
    assert parsed["meme_pass"] is False


def test_parse_unified_phase1_pass_word_inside_keyword_is_not_pass():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[MUSIC]
keyword: pass the dutchie
[MEME]
keyword: pass template
"""
    )

    assert parsed["music_keyword"] == "pass the dutchie"
    assert parsed["meme_keyword"] == "pass template"
    assert parsed["music_pass"] is False
    assert parsed["meme_pass"] is False


def test_parse_unified_phase1_preserves_music_directives():
    for directive in (
        "source:liked",
        "source:daily",
        "playlist:夜间循环",
        "song:晴天|周杰伦",
        "personalized",
    ):
        parsed = sr_parsing._parse_unified_phase1_result(f"[MUSIC] {directive}")
        assert parsed["music_keyword"] == directive


def test_unified_music_source_conflict_rules_are_localized():
    conflict_markers = {
        "ja": "最後に明示された肯定のソース",
        "ko": "마지막으로 명시한 긍정 소스",
        "ru": "последний явно выбранный положительный источник",
        "es": "última fuente elegida de forma positiva",
        "pt": "última fonte escolhida de forma positiva",
    }

    for language, marker in conflict_markers.items():
        section = proactive_prompts._UNIFIED_P1_MUSIC_SECTION[language]
        assert "source:liked" in section
        assert "source:daily" in section
        assert marker in section


def test_parse_unified_phase1_keyword_plus_pass_template_line_is_not_pass():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[MUSIC]
keyword: pass the dutchie
[PASS]
"""
    )

    assert parsed["music_keyword"] == "pass the dutchie"
    assert parsed["music_pass"] is False


def test_parse_unified_phase1_accepts_chinese_title_alias_for_web():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[WEB]
标题: 只讨论外形，你最喜欢哪个黄金裔？
来源: 贴吧
"""
    )

    assert parsed["web"]["title"] == "只讨论外形，你最喜欢哪个黄金裔？"
    assert parsed["web"]["source"] == "贴吧"


def test_parse_unified_phase1_accepts_english_title_alias_for_web():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[WEB]
Title: Steam Deck community setup thread
Source: Tieba
"""
    )

    assert parsed["web"]["title"] == "Steam Deck community setup thread"
    assert parsed["web"]["source"] == "Tieba"


def test_parse_unified_phase1_accepts_russian_web_labels():
    parsed = sr_parsing._parse_unified_phase1_result(
        """
[WEB]
\u0418\u0441\u0442\u043e\u0447\u043d\u0438\u043a: 喵宇宙社区
\u041d\u043e\u043c\u0435\u0440: 2
\u0422\u0435\u043c\u0430: Russian community topic
"""
    )

    assert parsed["web"] == {
        "source": "喵宇宙社区",
        "number": "2",
        "title": "Russian community topic",
    }


def test_strip_proactive_screen_tag_leak_removes_screen_source_label():
    cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak(
        "[Screen]\n看这满屏的符咒，是在给那画中仙重塑筋骨？"
    )

    assert cleaned == "看这满屏的符咒，是在给那画中仙重塑筋骨？"
    # Normalize known leaked tags to CHAT for ordinary-chat delivery, avoiding mistaken no-tag regeneration/drop.
    assert tag == "CHAT"


def test_strip_proactive_screen_tag_leak_is_case_insensitive():
    for raw in ("[SCREEN]", "[screen]", "[ScReEn]", "[Vision]", "[window]"):
        cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak(f"{raw} 你好呀")
        assert cleaned == "你好呀"
        assert tag == "CHAT"


def test_strip_proactive_screen_tag_leak_recovers_combined_legal_tag():
    # [Screen][CHAT]: remove the leaked tag, then use the immediately following real source tag,
    # preventing literal [CHAT] from reaching TTS as body text.
    cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak(
        "[Screen][WEB]\n看这个链接"
    )

    assert cleaned == "看这个链接"
    assert tag == "WEB"


def test_strip_proactive_screen_tag_leak_preserves_legal_source_tags():
    cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak("[CHAT]\n你好呀")

    assert cleaned == "[CHAT]\n你好呀"
    assert tag == ""


def test_strip_proactive_screen_tag_leak_ignores_unknown_bracket_tags():
    # Conservatively allow unknown / non-screen leaked tags for the caller's existing no-tag handling.
    cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak("[Foo] 这不是来源标签")

    assert cleaned == "[Foo] 这不是来源标签"
    assert tag == ""


def test_strip_localized_proactive_source_labels_and_separators():
    for prefix, expected_tag in (
        ("[屏幕]，", "CHAT"),
        ("[屏幕/插件]， ", "CHAT"),
        ("\ufeff[Screen ／ 外掛]：，", "CHAT"),
        ("[屏幕/插件]，[MUSIC]，", "MUSIC"),
        ("插件：，", "CHAT"),
        ("网络：、 ", "WEB"),
        ("[網路/外掛]：", "WEB"),
    ):
        assert sr_parsing._strip_proactive_screen_tag_leak(
            prefix + "要不要休息一下？"
        ) == ("要不要休息一下？", expected_tag), prefix

    for text in ("[待办/已完成] 还有一条", "[屏幕/设置](https://example.org)", "，先别急"):
        assert sr_parsing._strip_proactive_screen_tag_leak(text) == (text, "")


def test_strip_proactive_screen_tag_leak_removes_known_prefix_leaks():
    cases = [
        ("/chat\n你好", "你好", "CHAT"),
        ("/CHAT\n你好", "你好", "CHAT"),
        ("CHAT/你好", "你好", "CHAT"),
        ("/music\n听这个", "听这个", "MUSIC"),
        ("/MUSIC\n听这个", "听这个", "MUSIC"),
        ("MUSIC/听这个", "听这个", "MUSIC"),
        ("屏幕/\n这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/chat你好", "你好", "CHAT"),
        ("/music听这个", "听这个", "MUSIC"),
        ("/屏幕这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/屏幕观察这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("chat/你好", "你好", "CHAT"),
        ("music/听这个", "听这个", "MUSIC"),
        (
            "聊天中/那咱们找小鱼干星的时候，能顺路去摸猫爪星云吗？",
            "那咱们找小鱼干星的时候，能顺路去摸猫爪星云吗？",
            "CHAT",
        ),
        (
            "聊天中\n那咱们找小鱼干星的时候，能顺路去摸猫爪星云吗？",
            "那咱们找小鱼干星的时候，能顺路去摸猫爪星云吗？",
            "CHAT",
        ),
        ("屏幕/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("屏幕画面/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("屏幕画面／这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/屏幕画面/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("／屏幕画面／这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕内容/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/当前屏幕内容/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕截图/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("／当前屏幕截图／这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("屏幕截图/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前画面/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("画面内容/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前窗口/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/画面很好看", "/画面很好看", ""),
        ("画面/音乐都做得很棒", "画面/音乐都做得很棒", ""),
        (
            "屏幕 / 这个空文件是要写和项目相关的内容吗？",
            "这个空文件是要写和项目相关的内容吗？",
            "CHAT",
        ),
        ("屏幕观察/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/屏幕观察/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕观察\n这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕观察：这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕观察/这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("/当前屏幕观察这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("当前屏幕观察／这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("／当前屏幕观察这个窗口有点怪", "这个窗口有点怪", "CHAT"),
        ("current screen observation/hello", "hello", "CHAT"),
        ("／current screen observation／hello", "hello", "CHAT"),
        ("chat／你好", "你好", "CHAT"),
        ("／chat你好", "你好", "CHAT"),
        ("CHAT／Hello", "Hello", "CHAT"),
        ("\ufeff\u200bchat/你好", "你好", "CHAT"),
        ("\ufeff \u200b chat/你好", "你好", "CHAT"),
        ("chat/ hello", "hello", "CHAT"),
        ("music／ hello", "hello", "MUSIC"),
        ("/chat/ hello", "hello", "CHAT"),
        ("／music／ hello", "hello", "MUSIC"),
        ("/chat /api", "/api", "CHAT"),
        ("/music /track", "/track", "MUSIC"),
        ("/当前界面 /api", "/api", "CHAT"),
        ("／当前界面 ／api", "／api", "CHAT"),
        ("当前界面 ／api", "／api", "CHAT"),
        ("QQ ／help", "／help", "CHAT"),
        ("屏幕 ／api", "／api", "CHAT"),
        ("screen /share", "/share", "CHAT"),
        ("QQ\u00a0/hello", "/hello", "CHAT"),
        ("当前屏幕观察\u3000／你好", "你好", "CHAT"),
        ("chat\u3000/你好", "你好", "CHAT"),
        ("chat\u200b/你好", "你好", "CHAT"),
        ("screen\ufeff: hello", "hello", "CHAT"),
        ("QQ\u200b／你好", "你好", "CHAT"),
        ("/chat\u200b/你好", "你好", "CHAT"),
        ("chat/ : hello", "hello", "CHAT"),
        ("/chat/ ：你好", "你好", "CHAT"),
        ("QQ／ ：hello", "hello", "CHAT"),
        ("chat/[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("/screen/[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("/chat : hello", "hello", "CHAT"),
        ("/chat ：你好", "你好", "CHAT"),
        ("/当前界面 : hello", "hello", "CHAT"),
        ("screen: hello", "hello", "CHAT"),
        ("vision：hello", "hello", "CHAT"),
        ("music: hello", "hello", "MUSIC"),
        ("SCREEN: hello", "hello", "CHAT"),
        ("CHAT: hello", "hello", "CHAT"),
        ("MUSIC: hello", "hello", "MUSIC"),
        ("current screen: hello", "hello", "CHAT"),
        ("CURRENT SCREEN: hello", "hello", "CHAT"),
        ("chat ", "", "CHAT"),
        ("CHAT\t", "", "CHAT"),
        ("聊天中 你好", "你好", "CHAT"),
        ("聊天中\t你好", "你好", "CHAT"),
        ("chat\n/api", "/api", "CHAT"),
        ("chat\n/API", "/API", "CHAT"),
        ("当前屏幕观察\nchat/你好", "你好", "CHAT"),
        ("当前屏幕观察\n[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("\ufeff[CHAT]\n你好", "你好", "CHAT"),
        ("\u200b [WEB]\n看这个链接", "看这个链接", "WEB"),
        ("\ufeff[Screen]\n你好", "你好", "CHAT"),
        ("[Screen]\u200b[WEB]\n看这个链接", "看这个链接", "WEB"),
        ("[Screen]\ufeff[WEB]\n你好", "你好", "WEB"),
        ("当前屏幕观察", "", "CHAT"),
    ]

    for raw, expected_text, expected_tag in cases:
        cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak(raw)
        assert cleaned == expected_text
        assert tag == expected_tag


def test_strip_proactive_screen_tag_leak_preserves_inline_known_prefix_words():
    for raw in (
        "我刚才看了 /chat 路由",
        "music/chat 模块需要重构",
        "chat/hello",
        "chat/123",
        "screen/share",
        "screen/404",
        "window/settings",
        "window/.config",
        "vision/api",
        "/screen/share",
        "/chat/123",
        "／window／settings",
        "/chatbot 路由",
        "／chatbot 路由",
        "chat\u200bhello",
        "chat/[docs]",
        "/screen/[docs]",
        "当前屏幕观察到你正在写代码",
        "current screen observation shows a text editor",
        "Music: I think you'd like this band",
        "Screen: the colors look unusual",
        "Chat: let's keep working on this",
        "Current screen: the colors look unusual",
        "Screen content: I can see a dialog",
        "Active window: Chrome is frozen",
        "\ufeffordinary text",
        "\ufeff[Foo] literal text",
    ):
        cleaned, tag = sr_parsing._strip_proactive_screen_tag_leak(raw)
        assert cleaned == raw
        assert tag == ""


def test_recent_proactive_prompt_has_strong_paired_boundaries():
    character = "测试娘"
    snapshot = sr._proactive_chat_history.get(character)
    sr._proactive_chat_history[character] = deque(
        [(sr.time.time(), "最近忙啥呢，这么久没见。", "chat")],
        maxlen=10,
    )
    try:
        rendered = sr._format_recent_proactive_chats(character, "zh")
    finally:
        if snapshot is None:
            sr._proactive_chat_history.pop(character, None)
        else:
            sr._proactive_chat_history[character] = snapshot

    assert "======以下为近期搭话记录" in rendered
    assert "想不到新切入点就必须 [PASS]" in rendered
    assert "======以上为近期搭话记录" in rendered
    assert "雷同则 [PASS]" in rendered


def test_recent_proactive_prompt_keeps_source_and_text_in_separate_fields(monkeypatch):
    import json

    now = sr.time.time()
    message = '第一行有引号 "你好"\n第二行有 [屏幕/插件]'
    monkeypatch.setitem(sr._proactive_chat_history, "format-test", deque([
        (now, message, "web"),
        (now, "旧格式记录"),
        (now, "过期屏幕画面", "vision"),
    ]))

    rendered = sr._format_recent_proactive_chats("format-test", "zh")
    rows = [json.loads(line) for line in rendered.splitlines() if line.startswith("{")]
    assert rows == [
        {"time": "刚刚", "source": "网络", "text": message},
        {"time": "刚刚", "text": "旧格式记录"},
    ]


def test_recent_proactive_similarity_blocks_at_90_percent():
    character = "测试娘-repeat"
    snapshot = sr._proactive_chat_history.get(character)
    sr._proactive_chat_history[character] = deque(
        [(sr.time.time(), "最近别太累啦，记得喝口水休息一下。", "chat")],
        maxlen=10,
    )
    old_threshold = sr._PROACTIVE_SIMILARITY_THRESHOLD
    sr._PROACTIVE_SIMILARITY_THRESHOLD = 0.90
    try:
        is_duplicate, score = sr._is_similar_to_recent_proactive_chat(
            character,
            "最近别太累啦，记得喝口水休息一下!",
        )
    finally:
        sr._PROACTIVE_SIMILARITY_THRESHOLD = old_threshold
        if snapshot is None:
            sr._proactive_chat_history.pop(character, None)
        else:
            sr._proactive_chat_history[character] = snapshot

    assert is_duplicate is True
    assert score >= 0.90


def test_recent_proactive_similarity_exposes_best_match_evidence():
    character = "测试娘-repeat-evidence"
    snapshot = sr._proactive_chat_history.get(character)
    sr._proactive_chat_history[character] = deque(
        [
            (sr.time.time(), "今晚也要记得喝水呀。", "chat"),
            (sr.time.time(), "最近别太累啦，记得喝口水休息一下。", "chat"),
        ],
        maxlen=10,
    )
    old_threshold = sr._PROACTIVE_SIMILARITY_THRESHOLD
    sr._PROACTIVE_SIMILARITY_THRESHOLD = 0.90
    try:
        match = sr._find_similar_recent_proactive_chat(
            character,
            "最近别太累啦，记得喝口水休息一下!",
        )
        compatibility = sr._is_similar_to_recent_proactive_chat(
            character,
            "最近别太累啦，记得喝口水休息一下!",
        )
    finally:
        sr._PROACTIVE_SIMILARITY_THRESHOLD = old_threshold
        if snapshot is None:
            sr._proactive_chat_history.pop(character, None)
        else:
            sr._proactive_chat_history[character] = snapshot

    assert match.is_duplicate is True
    assert match.best_score >= 0.90
    assert match.matched_text == "最近别太累啦，记得喝口水休息一下。"
    assert "最近别太累啦，记得喝口水休息一下" in match.common_fragment
    assert compatibility == (match.is_duplicate, match.best_score)


def test_format_sections_omit_music_tag_without_playable_track():
    # Without playable tracks (Phase 1 link dedup emptied them / no track), upstream omits music_section,
    # so has_music=False. The output format must hide [MUSIC], as though the user never
    # shared music, preventing model selection when no track can be delivered or translated.
    _src, fmt = get_proactive_format_sections(
        has_screen=False,
        has_web=True,
        has_music=False,
        has_meme=False,
        lang="zh",
    )
    assert "[MUSIC]" not in fmt
    assert "[MEME]" not in fmt
    assert "[WEB]" in fmt  # Other side-effect channels remain listed normally.


def test_format_sections_expose_music_tag_with_playable_track():
    # List [MUSIC] in the output format only when a playable track exists
    # (selected_music_link nonempty -> music_section nonempty -> has_music=True).
    _src, fmt = get_proactive_format_sections(
        has_screen=False,
        has_web=False,
        has_music=True,
        has_meme=False,
        lang="zh",
    )
    assert "[MUSIC]" in fmt
    assert "[WEB]" not in fmt
    assert "[MEME]" not in fmt


def test_format_sections_no_side_effect_tags_is_tagless():
    # With no side-effect materials, use _of_none: untagged plain text without [MUSIC].
    _src, fmt = get_proactive_format_sections(
        has_screen=True,
        has_web=False,
        has_music=False,
        has_meme=False,
        lang="zh",
    )
    assert "[MUSIC]" not in fmt
    assert "[WEB]" not in fmt
    assert "[MEME]" not in fmt
    assert "[CHAT]" not in fmt


def test_recent_proactive_similarity_ignores_expired_history():
    character = "测试娘-expired"
    snapshot = sr._proactive_chat_history.get(character)
    sr._proactive_chat_history[character] = deque(
        [(sr.time.time() - sr._RECENT_CHAT_MAX_AGE_SECONDS - 1, "同一句话", "chat")],
        maxlen=10,
    )
    try:
        is_duplicate, score = sr._is_similar_to_recent_proactive_chat(
            character, "同一句话"
        )
    finally:
        if snapshot is None:
            sr._proactive_chat_history.pop(character, None)
        else:
            sr._proactive_chat_history[character] = snapshot

    assert is_duplicate is False
    assert score == 0.0
