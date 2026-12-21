"""Resumable offline cleanup of legacy in-game gameplay facts.

Classifies historical private-chat facts predating ``first_run_cutoff_at``
with a two-gate model check, consolidates each cleaned game's facts into an
isolated historical shared-experience card (keyed under ``legacy:<title>``),
cold-archives the raw gameplay facts with ``arbitration_reason =
'legacy_ingame_cleanup'`` and no ``superseded_by``, and backs up the whole
character directory before the first mutation.

Reads no shared-experience store directly here; callers in ``app.memory_server``
own card persistence and vector warmup so layer guards stay intact.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import unicodedata

VERSION = 1
MAINTENANCE_KEY = "legacyIngameCleanup"
MARKER = "legacy_ingame_cleanup.json"
ARCHIVE_REASON = "legacy_ingame_cleanup"
EXPERIENCE_SOURCE = "legacy_cleanup"
EXPERIENCE_KEY_PREFIX = "legacy:"
BACKUP_DIR = "backups"
BACKUP_PREFIX = "legacy-ingame-cleanup-"

_TITLE_SIGNS = frozenset("+#")
_ASYMMETRIC_OUTER_PAIRS = {
    "(": ")",
    "（": "）",
    "[": "]",
    "【": "】",
    "《": "》",
    "〈": "〉",
    "「": "」",
    "『": "』",
    "“": "”",
    "‘": "’",
    "«": "»",
}
_DOUBLE_QUOTE_CHARS = frozenset({'"', "“", "”"})
_SINGLE_QUOTE_CHARS = frozenset({"'", "‘", "’"})
_UNPAIRED_OPEN_QUOTES = {
    "《": "》",
    "〈": "〉",
    "「": "」",
    "『": "』",
    "«": "»",
}
_UNPAIRED_CLOSE_QUOTES = {close_ch: open_ch for open_ch, close_ch in _UNPAIRED_OPEN_QUOTES.items()}
_PAREN_SPLIT_RE = re.compile(r"^(.+?)\s*[（(]([^()（）]{1,80})[）)]\s*$")
_DISAMBIGUATING_QUALIFIER_RE = re.compile(
    r"(?:\b(?:19\d{2}|20\d{2}|[ivx]{1,4}|remake|remastered?|hd|goty|"
    r"edition|deluxe|complete|definitive|director'?s\s+cut|special|anniversary|"
    r"classic|original|part\s*\d+|vol\.?\s*\d+|season\s*\d+|ep(?:isode)?\.?\s*\d+|"
    r"dlc|demo|beta|alpha|pc|ps\d|xbox|switch|ios|android|steam|mobile|online|"
    r"asia|global|jp|cn|en|zh|kr)\b|"
    r"(?:重[制製]版?|復刻版?|复刻版?|完整版|年度版|加[强強]版|[终終][极極]版|"
    r"[豪奢]華版|豪华版|典藏版|測試版|测试版|手[游遊]版?|端[游遊]版?|"
    r"國服|国服|國際服|国际服|日服|美服|亞服|亚服|第[一二三四五六七八九十\d]+[部季章幕期]))",
    re.I,
)


def _has_non_latin_script(text: str) -> bool:
    for ch in text:
        code = ord(ch)
        if (
            0x4E00 <= code <= 0x9FFF
            or 0x3040 <= code <= 0x30FF
            or 0xAC00 <= code <= 0xD7AF
            or 0x0400 <= code <= 0x04FF
        ):
            return True
    return False


def _has_latin_letters(text: str) -> bool:
    return any(("a" <= ch.lower() <= "z") for ch in text)


def _number_tokens(text: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\d+", text))


_QUOTED_TITLE_RE = re.compile(
    r"(?:《([^《》]{1,60})》|「([^「」]{1,60})」|『([^『』]{1,60})』|\"([^\"]{2,60})\")"
)
_CLAUSE_SPLIT_RE = re.compile(
    r"[。！？!?；;，,\n]+|\b(?:after|before|while|then|but)\b",
    re.I,
)
_GAME_CONTEXT_CUE_RE = re.compile(
    r"(?:游戏|遊戲|在玩|玩[了到过過着著起]|玩(?=\s*\x1a)|好玩|爱玩|愛玩|想玩|通关|通關|开黑|開黑|联机|聯機|"
    r"打[了过過]?[一两兩几幾]?[把局盘盤场場]|打[怪本团團]|打\s*boss|boss\s*[战戰]|刷[本图圖怪]|"
    r"(?:击败|擊敗)[^，,。！？!?;；]{0,6}(?:boss|关底|關底|副本)|"
    r"抓[了过過]?(?:蝴蝶|虫|蟲|鱼|魚|宠|寵|宝可梦|寶可夢)|捕[虫蟲]|钓[了过過]?[鱼魚]|"
    r"种[了过過]?(?:菜|田)|浇水|澆水|建[了造]?[房塔屋城桥橋]|盖[了过過]?房|蓋[了过過]?房|"
    r"抽[了过過到]?[^，,。！？!?;；]{0,4}(?:卡|池|ssr|ur|角色|皮肤|皮膚|装[备備])|稀有卡|卡组|卡組|卡牌|氪金|課金|(?:游戏|遊戲)充[值値]|"
    r"排位|段位|天梯|上分|打匹配|(?:排位|双排|雙排|组队|組隊)匹配|匹配(?:对局|對局|队友|隊友)|掉[线線]|重[登连連]|"
    r"全成就|(?:解[锁鎖]|刷|达成|達成|游戏|遊戲)[^，,。！？!?;；]{0,8}成就|成就(?:系统|系統|[奖獎]?杯)|速通|全收集|(?:打|装|裝|游戏|遊戲)模[组組]|(?:游戏|遊戲|排位)[赛賽]季|"
    r"开荒|開荒|挖[矿礦]|采[矿礦]|合成(?:[了过過]?(?:装[备備]|武器|道具|物品|法杖|工作台)|表|配方)|"
    r"(?:刷|爆|换|換|升[级級]|强化|強化|掉[落]?|游戏|遊戲)装[备備]|装[备備](?:栏|欄|词条|詞條|数值|數值)|关卡|關卡|"
    r"手游|手遊|端游|端遊|网游|網遊|副本|存档|存檔|开档|開檔|Steam|Switch|PS[45]|Xbox|"
    r"\b(?:play(?:ing|ed)?|beat(?:en)?|finish(?:ed|ing)?|grind(?:ing)?|stream(?:ing)?|game|gaming|minigame|"
    r"gacha|ranked\s+(?:match|game|mode|queue)|solo\s+queue|raid(?:ed|ing)?|dungeon|quest|loot|craft(?:ed|ing)?|"
    r"boss\s*(?:fight|battle|rush|raid)|(?:final|mini|raid|world|dungeon)\s+boss|beat(?:en)?\s+(?:the\s+)?boss|"
    r"speedrun|(?:unlock(?:ed|ing)?\s+(?:(?:[a-z0-9'-]+|\x1a)\s+){0,3}|100%\s+)achievements?|dlc|co-?op|multiplayer|singleplayer|rpg|mmo|fps|moba)\b|"
    r"ゲーム|遊ん|プレイ|ガチャ|クリア|게임|플레이|가챠|과금|클리어|игр|juego|jugando|jogo|jogando)",
    re.I,
)
_NON_GAME_MEDIA_CUE_RE = re.compile(
    r"(?:(?:看|追|读|讀|听|聽)[了过過着著完]?[^，,。！？!?;；]{0,6}"
    r"(?:电影|電影|电视剧|電視劇|剧|劇|番|动漫|動漫|动画|動畫|小说|小說|书|書|漫画|漫畫|纪录片|紀錄片|综艺|綜藝|专辑|專輯|歌|曲|播客)|"
    r"(?:电影|電影|电视剧|電視劇|番剧|番劇|动漫|動漫|小说|小說|漫画|漫畫|纪录片|紀錄片|专辑|專輯|原著)|"
    r"(?:读[到了过過着著完]|讀[到了过過着著完])|"
    r"\b(?:watch(?:ed|ing)?|read(?:ing)?)\s+(?:(?:a|an|the)\s+)?(?:(?:movie|film|show|series|episode|anime|documentary|book|novel|manga|comic)\b|\x1a)|"
    r"\b(?:movie|film|cinema|tv\s+show|series|episode|anime|manga|novel|book|comic|documentary|album|song|podcast)\b)",
    re.I,
)
_EN_UNQUOTED_TITLE_HEAD = r"(?:[A-Z](?=\s+[A-Z0-9])|[A-Z][A-Za-z0-9:+'&-]{1,40})"
_EN_UNQUOTED_TITLE_TAIL = r"(?:\s+(?:(?:of|the)\s+){0,2}[A-Z0-9][A-Za-z0-9:+'&-]{0,30}){0,4}"
_EN_UNQUOTED_PLAY_TITLE_RE = re.compile(
    r"\b(?:play(?:ing|ed)?|beat(?:en)?|finish(?:ed|ing)?|grind(?:ing)?|stream(?:ing)?|into)\s+"
    r"(?:the\s+game\s+)?"
    r"(" + _EN_UNQUOTED_TITLE_HEAD + _EN_UNQUOTED_TITLE_TAIL + r")"
)
_EN_UNQUOTED_ACHIEVEMENT_GAME_RE = re.compile(
    r"\b(?i:(?:unlock(?:ed|ing)?\s+(?:(?:[a-z0-9'-]+|\x1a)\s+){0,3}|100%\s+)achievements?\s+in\s+"
    r"(?:the\s+game\s+)?)"
    r"(" + _EN_UNQUOTED_TITLE_HEAD + _EN_UNQUOTED_TITLE_TAIL + r")"
)
_ACHIEVEMENT_QUOTE_SUFFIX_RE = re.compile(
    r"^\s*(?:achievement|trophy)\b",
    re.I,
)
_CJK_ACHIEVEMENT_QUOTE_SUFFIX_RE = re.compile(
    r"^\s*(?:成就|[奖獎]杯)"
)
_CJK_UNQUOTED_LATIN_TITLE_RE = re.compile(
    r"(?:在玩|玩[过過着著]?|爱玩|愛玩|想玩|沉迷[于於]?|通[关關]|入坑)\s*"
    r"(" + _EN_UNQUOTED_TITLE_HEAD + r"(?:\s+[A-Z0-9][A-Za-z0-9:+'&-]{0,30}){0,4})"
)
_CJK_UNQUOTED_TITLE_RE = re.compile(
    r"(?:在玩|爱玩|愛玩|想玩|沉迷[于於]?|入坑|通[关關])"
    r"([^\s，,。！？!?;；的了着过過吗嗎呢吧啊呀、和与與跟后後前时時《》「」『』\"'()（）]{2,16})"
)
_UNQUOTED_NON_TITLE_STOP = frozenset({
    "电脑",
    "電腦",
    "手机",
    "手機",
    "工作",
    "学习",
    "學習",
    "睡觉",
    "睡覺",
    "刷视频",
    "刷視頻",
    "看剧",
    "看劇",
    "直播",
    "模型",
    "代码",
    "代碼",
    "程序",
    "程式",
    "新游戏",
    "新遊戲",
    "老游戏",
    "老遊戲",
    "旧游戏",
    "舊遊戲",
    "好游戏",
    "好遊戲",
    "手机游戏",
    "手機遊戲",
    "电脑游戏",
    "電腦遊戲",
    "小游戏",
    "小遊戲",
    "别的游戏",
    "別的遊戲",
    "其他游戏",
    "其他遊戲",
    "别的",
    "別的",
})
_CJK_PLATFORM_LOCATIVE_RE = re.compile(
    r"^(?:steam|switch|ps[45]|xbox|pc|playstation|epic|gog|电脑|電腦|手机|手機)"
    r"(?:上|里|裡|中|端|版|平台|小?游戏|小?遊戲)?$",
    re.I,
)
_CJK_GENERIC_GAME_PHRASE_RE = re.compile(
    r"^(?:新|老|旧|舊|好|别的|別的|其他|其它|手机|手機|电脑|電腦|主机|主機|掌机|掌機|"
    r"网页|網頁|独立|獨立|免费|免費|付费|付費|国产|國產|多人|双人|雙人|在线|在線|"
    r"离线|離線|电子|電子|视频|視頻|文字|动作|動作|射击|射擊|策略|解谜|解謎|恐怖|"
    r"模拟|模擬|经营|經營|养成|養成|角色扮演|开放世界|開放世界|肉鸽|肉鴿|棋牌|卡牌|"
    r"益智|冒险|冒險|竞速|競速|格斗|格鬥|体育|體育|生存|建造)(?:小)?(?:游戏|遊戲)$"
)
_EN_TRAILING_CONNECTORS = frozenset({
    "a",
    "an",
    "the",
    "of",
    "to",
    "in",
    "on",
    "for",
    "and",
    "with",
    "at",
    "from",
    "by",
    "or",
    "but",
    "as",
    "into",
    "after",
    "before",
    "while",
    "when",
    "then",
    "because",
    "since",
    "until",
    "so",
    "via",
})
_EN_TRAILING_SUFFIX_STOP = frozenset({
    "steam",
    "switch",
    "ps4",
    "ps5",
    "xbox",
    "pc",
    "playstation",
    "epic",
    "gog",
    "january",
    "february",
    "april",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
    "today",
    "yesterday",
    "tonight",
    "tomorrow",
})
_EN_TRAILING_AFTER_CONNECTOR_STOP = frozenset({
    "i",
    "we",
    "he",
    "she",
    "they",
    "march",
    "may",
})
_EN_UNQUOTED_NON_GAME_STOP = (
    _EN_TRAILING_CONNECTORS
    | _EN_TRAILING_SUFFIX_STOP
    | _EN_TRAILING_AFTER_CONNECTOR_STOP
    | frozenset({"you", "it"})
)

# Generic placeholders or vague labels that must never become a card title.
_GENERIC_NORMALIZED_TITLES = frozenset({
    "未知",
    "未知游戏",
    "未知遊戲",
    "某个游戏",
    "某游戏",
    "某遊戲",
    "某款游戏",
    "某款遊戲",
    "未具名游戏",
    "未具名遊戲",
    "游戏",
    "遊戲",
    "小游戏",
    "小遊戲",
    "单机游戏",
    "單機遊戲",
    "网络游戏",
    "網路遊戲",
    "网游",
    "手游",
    "端游",
    "联机游戏",
    "連線遊戲",
    "休闲游戏",
    "休閒遊戲",
    "休闲小游戏",
    "休閒小遊戲",
    "沙盒游戏",
    "沙盒遊戲",
    "沙盒生存游戏",
    "沙盒生存遊戲",
    "高难度游戏",
    "高難度遊戲",
    "这款游戏",
    "這款遊戲",
    "那款游戏",
    "那款遊戲",
    "这个游戏",
    "這個遊戲",
    "测试游戏",
    "測試遊戲",
    "game",
    "agame",
    "thegame",
    "somegame",
    "thisgame",
    "thatgame",
    "videogame",
    "minigame",
    "unknown",
    "unknowngame",
    "unnamed",
    "unnamedgame",
    "untitled",
    "untitledgame",
    "sandboxgame",
    "sandboxsurvivalgame",
    "hardgame",
    "casualgame",
    "test",
    "testgame",
    "ゲーム",
    "ミニゲーム",
    "あるゲーム",
    "不明なゲーム",
    "게임",
    "미니게임",
    "어떤게임",
    "알수없는게임",
    "игра",
    "миниигра",
    "неизвестнаяигра",
    "juego",
    "minijuego",
    "juegodesconocido",
    "jogo",
    "minijogo",
    "jogodesconhecido",
})

_GENERIC_TITLE_PATTERNS = (
    re.compile(
        r"^(?:未知|某|某个|某款|未具名|不明)(?:[的\s]*(?:独立|獨立|单机|單機|网络|網路|休闲|休閒|沙盒)?(?:小)?(?:游戏|遊戲|作品|标题|標題|项目|項目|game|title))?(?:\s*\d+)?$",
        re.I,
    ),
    re.compile(r"(?:测试|測試|互动|互動)$"),
    re.compile(
        r"^(?:测试|測試|unknown|unnamed|untitled|test)"
        r"(?:[\s_-]*(?:(?:indie|video|casual|sandbox|online|mobile|mini[\s-]?)\s*){0,2}"
        r"(?:games?|titles?|projects?|游戏|遊戲|作品|标题|標題|项目|項目)){0,2}"
        r"(?:[\s_-]*#?\d+)?$",
        re.I,
    ),
    re.compile(
        r"^(?:a|an|the|some|this|that)\s+(?:(?:indie|video|casual|sandbox|online|mobile|mini[\s-]?)\s*){0,2}"
        r"(?:games?|titles?|projects?)$",
        re.I,
    ),
)


def _has_balanced_outer_pair(text: str) -> bool:
    """Whether ``text[0]`` and ``text[-1]`` form one balanced outer wrapper."""
    if len(text) < 2:
        return False
    first = text[0]
    last = text[-1]
    if first in _DOUBLE_QUOTE_CHARS and last in _DOUBLE_QUOTE_CHARS:
        return not any(ch in _DOUBLE_QUOTE_CHARS for ch in text[1:-1])
    if first in _SINGLE_QUOTE_CHARS and last in _SINGLE_QUOTE_CHARS:
        return not any(ch in _SINGLE_QUOTE_CHARS for ch in text[1:-1])
    if first in _ASYMMETRIC_OUTER_PAIRS:
        if last != _ASYMMETRIC_OUTER_PAIRS[first]:
            return False
        depth = 0
        last_idx = len(text) - 1
        for idx, ch in enumerate(text):
            if ch == first:
                depth += 1
            elif ch == last:
                depth -= 1
                if depth == 0 and idx < last_idx:
                    return False
                if depth < 0:
                    return False
        return depth == 0
    return False


def _strip_single_unpaired_edge_quote(text: str) -> str:
    if len(text) < 2:
        return text
    first = text[0]
    if first in _UNPAIRED_OPEN_QUOTES and _UNPAIRED_OPEN_QUOTES[first] not in text[1:]:
        return text[1:].strip()
    if first in _DOUBLE_QUOTE_CHARS and not any(ch in _DOUBLE_QUOTE_CHARS for ch in text[1:]):
        return text[1:].strip()
    if first in _SINGLE_QUOTE_CHARS and not any(ch in _SINGLE_QUOTE_CHARS for ch in text[1:]):
        return text[1:].strip()
    last = text[-1]
    if last in _UNPAIRED_CLOSE_QUOTES and _UNPAIRED_CLOSE_QUOTES[last] not in text[:-1]:
        return text[:-1].strip()
    if last in _DOUBLE_QUOTE_CHARS and not any(ch in _DOUBLE_QUOTE_CHARS for ch in text[:-1]):
        return text[:-1].strip()
    if (
        last in _SINGLE_QUOTE_CHARS
        and not any(ch in _SINGLE_QUOTE_CHARS for ch in text[:-1])
        and text[-2].lower() != "s"
    ):
        return text[:-1].strip()
    return text


def clean_game_title(raw: object) -> str:
    """Normalize surrounding quotes/brackets and collapse whitespace on a title."""
    if not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", " ".join(raw.split())).strip()
    while True:
        prev = text
        while _has_balanced_outer_pair(text):
            trimmed = text[1:-1].strip()
            if not trimmed:
                text = ""
                break
            text = trimmed
        stripped = _strip_single_unpaired_edge_quote(text)
        if stripped != text:
            text = stripped
            continue
        if text == prev:
            break
    return " ".join(text.split())


def normalize_game_title(title: object) -> str:
    """Casefolded punctuation-stripped title token aligned with shared experiences."""
    if not isinstance(title, str):
        return ""
    folded = unicodedata.normalize("NFKC", title).casefold()
    return "".join(
        ch for ch in folded
        if ch in _TITLE_SIGNS or unicodedata.category(ch)[0] not in ("P", "Z", "S", "C")
    )


def legacy_experience_key(title: str) -> str:
    """Build deterministic ``legacy:<token>`` upsert key fitting card validation."""
    token = normalize_game_title(clean_game_title(title))
    if not token:
        raise ValueError("empty_legacy_game_title")
    if len(token) > 180:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]
        token = f"{token[:160]}_{digest}"
    return f"{EXPERIENCE_KEY_PREFIX}{token}"


def is_meaningful_game_title(title: object) -> bool:
    """Whether ``title`` names a concrete game or specific minigame."""
    cleaned = clean_game_title(title)
    if not cleaned or len(cleaned) > 100:
        return False
    norm = normalize_game_title(cleaned)
    if not norm or norm.isdigit():
        return False
    if norm in _GENERIC_NORMALIZED_TITLES:
        return False
    for pattern in _GENERIC_TITLE_PATTERNS:
        if pattern.search(cleaned):
            return False
    return True


def _title_variants(title: str) -> set[str]:
    """Return normalized forms including unambiguous cross-script bilingual glosses."""
    cleaned = clean_game_title(title)
    if not cleaned:
        return set()
    variants: set[str] = set()
    norm = normalize_game_title(cleaned)
    if norm:
        variants.add(norm)
    match = _PAREN_SPLIT_RE.match(cleaned)
    if match:
        left, right = clean_game_title(match.group(1)), clean_game_title(match.group(2))
        if (
            is_meaningful_game_title(left)
            and is_meaningful_game_title(right)
            and _DISAMBIGUATING_QUALIFIER_RE.search(right) is None
            and _number_tokens(left) == _number_tokens(right)
            and (_has_non_latin_script(left) != _has_non_latin_script(right))
            and (_has_latin_letters(left) or _has_latin_letters(right))
        ):
            for part in (left, right):
                part_norm = normalize_game_title(part)
                if part_norm:
                    variants.add(part_norm)
    return variants


def _parse_instant_ms(value: object) -> int | None:
    """Convert ISO string or numeric timestamp into epoch milliseconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        return int(value * 1000) if value < 1e11 else int(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        from memory.long_term_sync import timestamp

        parsed = timestamp(value.strip())
        return parsed if parsed else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _parse_local_datetime(value: object) -> datetime | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        secs = float(value) / 1000.0 if value > 1e11 else float(value)
        try:
            return datetime.fromtimestamp(secs)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        try:
            return parsed.astimezone().replace(tzinfo=None)
        except OSError:
            return parsed.replace(tzinfo=None)
    return parsed


def row_local_day(row: dict) -> str:
    """Best-effort YYYY-MM-DD local calendar day for ``row``."""
    if not isinstance(row, dict):
        return ""
    for key in ("event_start_at", "created_at", "source_created_at"):
        parsed = _parse_local_datetime(row.get(key))
        if parsed is not None:
            return parsed.date().isoformat()
    return ""


def is_before_cutoff(row: dict, cutoff_at: str) -> bool:
    """True only when ``row`` is strictly older than ``cutoff_at``.

    Rows without a parseable ``created_at`` are treated as pre-cutoff legacy
    records; an unreadable ``cutoff_at`` fails closed and admits nothing.
    """
    cutoff_ms = _parse_instant_ms(cutoff_at)
    if cutoff_ms is None:
        return False
    created = row.get("created_at")
    if created is None or (isinstance(created, str) and not created.strip()):
        return True
    row_ms = _parse_instant_ms(created)
    if row_ms is None:
        return True
    return row_ms < cutoff_ms


def candidates(
    active: list[dict],
    archive: list[dict],
    *,
    cutoff_at: str,
    judged_ids: set[str] | frozenset[str] | tuple[str, ...] | list[str] = (),
) -> dict[str, dict]:
    """Private legacy facts eligible for in-game cleanup, keyed by id.

    Covers live facts plus searchable archived rows (including ``weak_archived_at``
    and ``absorbed`` rows), excluding rows already retired by arbitration or
    subject expiry, rows at/after ``cutoff_at``, and rows already recorded in
    ``judged_ids``.
    """
    from memory.scopes import is_legacy_private_entry

    seen_judged = {fid for fid in judged_ids if isinstance(fid, str) and fid}
    rows: dict[str, dict] = {}
    for row in [*archive, *active]:
        if not isinstance(row, dict):
            continue
        fid = row.get("id")
        text = row.get("text")
        if not isinstance(fid, str) or not fid or not isinstance(text, str) or not text.strip():
            continue
        if not is_legacy_private_entry(row):
            continue
        if row.get("arbitration_archived_at") or row.get("subject_archived_at"):
            # Active copy shadowing an older archived copy must never resurrect
            # a row already marked demoted, while an active un-demoted copy wins
            # when iterating active after archive.
            rows.pop(fid, None)
            continue
        if fid in seen_judged:
            continue
        if not is_before_cutoff(row, cutoff_at):
            continue
        rows[fid] = row
    return rows


def sort_candidates_chronologically(rows: dict[str, dict] | list[dict]) -> list[dict]:
    """Order candidate facts stably by date/creation timestamp for batch context."""
    items = list(rows.values()) if isinstance(rows, dict) else list(rows)
    return sorted(
        items,
        key=lambda row: (
            _parse_instant_ms(row.get("created_at")) or 0,
            str(row.get("created_at") or ""),
            str(row.get("id") or ""),
        ),
    )


def fingerprint(row: dict) -> str:
    """Delegate row fingerprinting to ``memory.legacy_dedup.fingerprint``."""
    from memory.legacy_dedup import fingerprint as _dedup_fingerprint

    return _dedup_fingerprint(row)


def _prefer_formal_title(titles: list[str]) -> str:
    """Pick the best canonical display title from a set of compatible titles."""
    unique = [t for t in dict.fromkeys(clean_game_title(x) for x in titles) if t]
    if not unique:
        return ""
    # Prefer titles without parenthetical glosses, then longer explicit names.
    return max(
        unique,
        key=lambda t: (
            not bool(_PAREN_SPLIT_RE.match(t)),
            any("\u4e00" <= ch <= "\u9fff" for ch in t),
            len(t),
            t,
        ),
    )


def _split_clauses_outside_quotes(text: str) -> list[str]:
    """Split ``text`` into clauses without breaking inside quoted titles."""
    saved: list[str] = []

    def _mask(match: re.Match[str]) -> str:
        idx = len(saved)
        saved.append(match.group(0))
        return f"\x00Q{idx}\x00"

    masked = _QUOTED_TITLE_RE.sub(_mask, text.replace("\x00", " "))
    clauses: list[str] = []
    for part in _CLAUSE_SPLIT_RE.split(masked):
        restored = re.sub(
            r"\x00Q(\d+)\x00",
            lambda m: saved[int(m.group(1))] if int(m.group(1)) < len(saved) else m.group(0),
            part,
        ).strip()
        if restored:
            clauses.append(restored)
    return clauses


def _trim_unquoted_en_title(candidate: str) -> str:
    """Trim trailing non-title suffixes and dangling connectors from an unquoted Latin candidate."""
    cleaned = clean_game_title(candidate)
    if not cleaned:
        return ""
    kept = cleaned.split()
    while len(kept) > 1:
        tail = kept[-1].casefold()
        if tail in _EN_TRAILING_CONNECTORS or tail in _EN_TRAILING_SUFFIX_STOP:
            kept.pop()
            continue
        if tail in _EN_TRAILING_AFTER_CONNECTOR_STOP and kept[-2].casefold() in _EN_TRAILING_CONNECTORS:
            kept.pop()
            continue
        break
    trimmed = " ".join(kept)
    if not trimmed or trimmed.casefold() in _EN_UNQUOTED_NON_GAME_STOP:
        return ""
    return trimmed


def _extract_keep_row_game_titles(row: dict, item: dict) -> list[str]:
    """Collect explicit game titles mentioned in ``keep`` rows within game-context clauses."""
    found: list[str] = []
    declared = clean_game_title(item.get("title"))
    if is_meaningful_game_title(declared):
        found.append(declared)
    text = str(row.get("text") or "")
    if text:
        for clause in _split_clauses_outside_quotes(text):
            unquoted_clause = _QUOTED_TITLE_RE.sub(" \x1a ", clause.replace("\x1a", " "))
            if _NON_GAME_MEDIA_CUE_RE.search(unquoted_clause):
                continue
            if not _GAME_CONTEXT_CUE_RE.search(unquoted_clause):
                continue
            clause_quotes: list[str] = []
            ach_quotes: list[str] = []
            clause_titles: list[str] = []
            latin_titles: list[str] = []
            for match in _QUOTED_TITLE_RE.finditer(clause):
                trailing = clause[match.end():]
                raw_quote = next((part for part in match.groups() if part), "")
                cleaned = clean_game_title(raw_quote)
                if not is_meaningful_game_title(cleaned):
                    continue
                if _ACHIEVEMENT_QUOTE_SUFFIX_RE.match(trailing) or (
                    match.group(1) is None and _CJK_ACHIEVEMENT_QUOTE_SUFFIX_RE.match(trailing)
                ):
                    ach_quotes.append(cleaned)
                    continue
                clause_quotes.append(cleaned)
                clause_titles.append(cleaned)
            for candidate in (
                *_EN_UNQUOTED_PLAY_TITLE_RE.findall(clause),
                *_CJK_UNQUOTED_LATIN_TITLE_RE.findall(clause),
                *_EN_UNQUOTED_ACHIEVEMENT_GAME_RE.findall(unquoted_clause),
            ):
                cleaned = _trim_unquoted_en_title(candidate)
                if cleaned and is_meaningful_game_title(cleaned):
                    latin_titles.append(cleaned)
                    clause_titles.append(cleaned)
            if not clause_quotes:
                for candidate in _CJK_UNQUOTED_TITLE_RE.findall(clause):
                    cleaned = clean_game_title(candidate)
                    folded = cleaned.casefold()
                    if (
                        cleaned
                        and cleaned not in _UNQUOTED_NON_TITLE_STOP
                        and folded not in _EN_UNQUOTED_NON_GAME_STOP
                        and not _CJK_PLATFORM_LOCATIVE_RE.match(cleaned)
                        and not _CJK_GENERIC_GAME_PHRASE_RE.match(cleaned)
                        and not any(t.casefold().startswith(folded + " ") for t in latin_titles)
                        and is_meaningful_game_title(cleaned)
                    ):
                        clause_titles.append(cleaned)
            if clause_titles:
                found.extend(clause_titles)
            else:
                found.extend(ach_quotes)
    return list(dict.fromkeys(found))


def validate_batch_decisions(
    batch: list[dict],
    raw_decisions: object,
    *,
    truncated_ids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, dict] | None:
    """Validate judge output and enforce Gate 2 + same-day unique-game guardrails.

    Returns ``{fact_id: {action, title, unknown_title, title_source, fingerprint}}``
    or ``None`` when the model payload is structurally invalid.
    """
    if not isinstance(raw_decisions, list) or len(raw_decisions) != len(batch):
        return None
    indexed: dict[int, dict] = {}
    for item in raw_decisions:
        if not isinstance(item, dict):
            return None
        idx = item.get("index")
        action = item.get("action")
        if type(idx) is not int or not 0 <= idx < len(batch) or idx in indexed:
            return None
        if action not in ("keep", "archive_cold"):
            return None
        indexed[idx] = item

    # Pass 1: collect explicit per-day game clusters across the batch (including
    # explicit games named inside game-related `keep` rows, but never truncated
    # facts) so B1 same_day_context only fires for one unambiguous game per day.
    day_explicit_entries: dict[str, list[tuple[str, set[str]]]] = {}
    for idx, row in enumerate(batch):
        if truncated_ids and row.get("id") in truncated_ids:
            continue
        item = indexed[idx]
        day = row_local_day(row)
        if not day:
            continue
        if item.get("action") == "keep":
            for title in _extract_keep_row_game_titles(row, item):
                day_explicit_entries.setdefault(day, []).append((title, _title_variants(title)))
            continue
        if item.get("action") != "archive_cold":
            continue
        source = str(item.get("title_source") or "explicit").strip()
        if source == "same_day_context":
            continue
        title = clean_game_title(item.get("title"))
        if not is_meaningful_game_title(title):
            continue
        day_explicit_entries.setdefault(day, []).append((title, _title_variants(title)))

    unique_day_canonical: dict[str, str] = {}
    unique_day_variants: dict[str, set[str]] = {}
    for day, entries in day_explicit_entries.items():
        # Merge overlapping variant sets (e.g. "Game A" and "Game A (游戏甲)")
        clusters: list[tuple[list[str], set[str]]] = []
        for title, variants in entries:
            matched_indices = [
                i for i, (_titles, cluster_vars) in enumerate(clusters)
                if cluster_vars & variants
            ]
            if not matched_indices:
                clusters.append(([title], set(variants)))
            else:
                first_i = matched_indices[0]
                clusters[first_i][0].append(title)
                clusters[first_i][1].update(variants)
                for other_i in reversed(matched_indices[1:]):
                    clusters[first_i][0].extend(clusters[other_i][0])
                    clusters[first_i][1].update(clusters[other_i][1])
                    del clusters[other_i]
        if len(clusters) == 1:
            cluster_titles, cluster_vars = clusters[0]
            unique_day_canonical[day] = _prefer_formal_title(cluster_titles)
            unique_day_variants[day] = cluster_vars

    # Pass 2: validate and finalize every row's decision deterministically.
    out: dict[str, dict] = {}
    for idx, row in enumerate(batch):
        item = indexed[idx]
        fid = row["id"]
        fp = fingerprint(row)
        if (truncated_ids and fid in truncated_ids) or item.get("action") == "keep":
            keep_unknown = False if (truncated_ids and fid in truncated_ids) else bool(item.get("unknown_title"))
            out[fid] = {
                "action": "keep",
                "title": "",
                "title_source": "",
                "unknown_title": keep_unknown,
                "fingerprint": fp,
            }
            continue

        title = clean_game_title(item.get("title"))
        source = str(item.get("title_source") or "explicit").strip()
        if source not in ("explicit", "same_day_context"):
            source = "explicit"

        if not is_meaningful_game_title(title):
            out[fid] = {
                "action": "keep",
                "title": "",
                "title_source": "",
                "unknown_title": True,
                "fingerprint": fp,
            }
            continue

        if source == "same_day_context":
            day = row_local_day(row)
            allowed_variants = unique_day_variants.get(day)
            proposed_variants = _title_variants(title)
            if not day or not allowed_variants or not (proposed_variants & allowed_variants):
                # Same day has 0 or >=2 distinct games, or proposed title
                # disagrees with the day's sole explicit game -> refuse safely.
                out[fid] = {
                    "action": "keep",
                    "title": "",
                    "title_source": "",
                    "unknown_title": True,
                    "fingerprint": fp,
                }
                continue
            title = unique_day_canonical[day]

        out[fid] = {
            "action": "archive_cold",
            "title": title,
            "title_source": source,
            "unknown_title": False,
            "fingerprint": fp,
        }
    return out


def pre_merge_compatible_titles(
    titles: list[str],
    *,
    established_titles: list[str] | tuple[str, ...] = (),
) -> dict[str, str]:
    """Deterministically map normalization-equivalent and parenthetical alias titles."""
    established = [
        t for t in dict.fromkeys(clean_game_title(x) for x in established_titles) if t
    ]
    ordered = [
        t
        for t in dict.fromkeys([*established, *(clean_game_title(x) for x in titles)])
        if t
    ]
    clusters: list[tuple[list[str], set[str]]] = []
    for title in ordered:
        variants = _title_variants(title)
        matched = [i for i, (_ts, vs) in enumerate(clusters) if vs & variants]
        if not matched:
            clusters.append(([title], set(variants)))
        else:
            head = matched[0]
            clusters[head][0].append(title)
            clusters[head][1].update(variants)
            for idx in reversed(matched[1:]):
                clusters[head][0].extend(clusters[idx][0])
                clusters[head][1].update(clusters[idx][1])
                del clusters[idx]
    mapping: dict[str, str] = {}
    for cluster_titles, _ in clusters:
        established_matches = [t for t in established if t in cluster_titles]
        canon = established_matches[0] if established_matches else _prefer_formal_title(cluster_titles)
        for t in cluster_titles:
            mapping[t] = canon
    return mapping


def _resolve_alias_target(
    title: str,
    direct_map: dict[str, str],
) -> str:
    cur = title
    seen = {cur}
    while cur in direct_map and direct_map[cur] != cur and direct_map[cur] not in seen:
        cur = direct_map[cur]
        seen.add(cur)
    return cur


def _anchor_cluster_to_established(
    direct_map: dict[str, str],
    members: list[str],
    target: str,
    established_canon_set: set[str],
) -> None:
    """Redirect non-established members and their prior aliases to an established title."""
    redirect_sources = set()
    for member in members:
        if member in established_canon_set:
            continue
        redirect_sources.add(member)
        root = _resolve_alias_target(member, direct_map)
        if root not in established_canon_set:
            redirect_sources.add(root)
    if not redirect_sources:
        return
    to_redirect = [
        key
        for key, val in direct_map.items()
        if key not in established_canon_set
        and (
            key in redirect_sources
            or val in redirect_sources
            or _resolve_alias_target(key, direct_map) in redirect_sources
        )
    ]
    for key in to_redirect:
        direct_map[key] = target


def apply_alias_map(
    titles: list[str],
    raw_alias_response: object,
    *,
    established_titles: list[str] | tuple[str, ...] = (),
) -> dict[str, str]:
    """Merge compatible aliases using validated Stage 1.5 LLM groups without fabrication.

    Every ``canonical`` and ``alias`` must exist in the combined title set;
    unknown names or cyclic mappings are discarded, and any merged group
    containing an already-established title preserves that title as canonical.
    """
    established = [
        t for t in dict.fromkeys(clean_game_title(x) for x in established_titles) if t
    ]
    base_map = pre_merge_compatible_titles(titles, established_titles=established)
    established_canon_order = list(
        dict.fromkeys(base_map[t] for t in established if t in base_map)
    )
    established_canon_set = set(established_canon_order)

    unique_titles = sorted(set(base_map.values()))
    direct_map = {t: t for t in unique_titles}
    valid_set = set(unique_titles)

    groups = raw_alias_response.get("groups") if isinstance(raw_alias_response, dict) else None
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            raw_canon = clean_game_title(group.get("canonical"))
            canonical = base_map.get(raw_canon, raw_canon)
            if canonical not in valid_set:
                continue
            aliases = group.get("aliases")
            if not isinstance(aliases, list):
                continue
            resolved_aliases: list[str] = []
            for raw_alias in aliases:
                cleaned_alias = clean_game_title(raw_alias)
                mapped_alias = base_map.get(cleaned_alias, cleaned_alias)
                if mapped_alias in valid_set:
                    resolved_aliases.append(mapped_alias)

            members = list(dict.fromkeys([canonical, *resolved_aliases]))
            member_roots = [_resolve_alias_target(m, direct_map) for m in members]
            group_established = [
                t for t in established_canon_order if t in members or t in member_roots
            ]
            if group_established:
                _anchor_cluster_to_established(
                    direct_map,
                    members,
                    group_established[0],
                    established_canon_set,
                )
            else:
                target = _resolve_alias_target(canonical, direct_map)
                for alias in resolved_aliases:
                    alias_root = _resolve_alias_target(alias, direct_map)
                    if alias_root == target or alias_root in established_canon_set:
                        continue
                    direct_map[alias_root] = target
                    direct_map[alias] = target

    # Resolve transitive chains safely with cycle guard, keeping canonical fixed points.
    final_map: dict[str, str] = {}
    for orig in [clean_game_title(x) for x in titles if clean_game_title(x)]:
        cur = base_map.get(orig, orig)
        final_map[orig] = _resolve_alias_target(cur, direct_map)
    return final_map


def dedupe_card_fields(summary: str, user_reaction: str) -> tuple[str, str]:
    """Drop ``user_reaction`` only when ``summary`` already contains its exact normalized wording."""
    clean_summary = " ".join(str(summary or "").split()).strip()
    clean_reaction = " ".join(str(user_reaction or "").split()).strip()
    if not clean_summary or not clean_reaction:
        return clean_summary, clean_reaction
    norm_sum = normalize_game_title(clean_summary)
    norm_react = normalize_game_title(clean_reaction)
    if not norm_react:
        return clean_summary, ""
    if norm_react == norm_sum:
        return clean_summary, ""
    for chunk in re.split(r"[。！？!?.\n]+", clean_summary):
        norm_chunk = normalize_game_title(chunk)
        if norm_chunk and norm_react == norm_chunk:
            return clean_summary, ""
    return clean_summary, clean_reaction


def owned(
    row: object,
    ours: set[str] | frozenset[str],
    stamps: list[str | int] | tuple[str | int, ...],
) -> bool:
    """Whether an archived row was cold-archived by this cleanup."""
    if not isinstance(row, dict) or not row.get("arbitration_archived_at"):
        return False
    if row.get("arbitration_reason") == ARCHIVE_REASON:
        return True
    from memory.long_term_sync import IMPORTED_ARCHIVE_REASON, timestamp

    if row.get("id") not in ours or row.get("arbitration_reason") != IMPORTED_ARCHIVE_REASON:
        return False
    valid_stamps: set[int] = set()
    for stamp in stamps:
        if not stamp:
            continue
        try:
            ts = timestamp(stamp)
        except (TypeError, ValueError, OverflowError, OSError):
            continue
        if ts:
            valid_stamps.add(ts)
    if not valid_stamps:
        return False
    try:
        row_ts = timestamp(row["arbitration_archived_at"])
        return bool(row_ts and row_ts in valid_stamps)
    except (TypeError, ValueError, OverflowError, OSError):
        return False


def read_marker(directory: str | os.PathLike[str]) -> dict | None:
    """Read local per-character cleanup ledger ``legacy_ingame_cleanup.json``."""
    try:
        value = json.loads((Path(directory) / MARKER).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None
    return value if isinstance(value, dict) else None


def published_version(directory: str | os.PathLike[str]) -> int:
    """The cleanup integer version recorded in ``long_term_portable.json``."""
    try:
        state = json.loads((Path(directory) / "long_term_portable.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return 0
    maintenance = state.get("maintenance") if isinstance(state, dict) else None
    value = maintenance.get(MAINTENANCE_KEY) if isinstance(maintenance, dict) else None
    return value if type(value) is int else 0


def local_version(directory: str | os.PathLike[str]) -> int:
    """Completed non-opted-out local version from ``legacy_ingame_cleanup.json``."""
    marker = read_marker(directory)
    if not marker or marker.get("stage") != "done" or marker.get("restoredOptOut"):
        return 0
    value = marker.get("version")
    return value if type(value) is int else 0


def backup(directory: str | os.PathLike[str], stamp: str) -> Path:
    """Copy the whole character directory aside, earlier backups excepted. Returns the copy path."""
    source = Path(directory)
    target = source / BACKUP_DIR / f"{BACKUP_PREFIX}{stamp}"
    if target.exists():
        return target
    partial = target.with_name(target.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    databases: list[Path] = []

    def ignore(folder: str, names: list[str]) -> set[str]:
        skipped = {name for name in names if Path(folder) == source and name == BACKUP_DIR}
        for name in names:
            if name.endswith((".db-wal", ".db-shm", "-journal")):
                skipped.add(name)
            elif name.endswith(".db") and os.path.isfile(os.path.join(folder, name)):
                skipped.add(name)
                databases.append(Path(folder) / name)
        return skipped

    shutil.copytree(source, partial, ignore=ignore)
    for database in databases:
        copy = partial / database.relative_to(source)
        copy.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as reader, sqlite3.connect(copy) as writer:
            reader.backup(writer)
        writer.close()
        reader.close()
    os.replace(partial, target)
    return target


def backup_entry_timestamp(entry: Path) -> datetime:
    """Resolve a cleanup backup directory's local timestamp matching prune semantics."""
    stamp_part = entry.name[len(BACKUP_PREFIX):]
    try:
        return datetime.strptime(stamp_part, "%Y%m%d-%H%M%S")
    except ValueError:
        return datetime.fromtimestamp(entry.stat().st_mtime)


def prune_expired_backups(
    directory: str | os.PathLike[str],
    *,
    finished_at: str | None,
    now: datetime | None = None,
    retention_days: int | None = None,
) -> int:
    """Remove expired cleanup backup directories past the retention window."""
    if not finished_at:
        return 0
    finished_dt = _parse_local_datetime(finished_at)
    if finished_dt is None:
        return 0
    if retention_days is None:
        from config import LEGACY_INGAME_BACKUP_RETENTION_DAYS

        retention_days = int(LEGACY_INGAME_BACKUP_RETENTION_DAYS)
    current = now or datetime.now()
    if current - finished_dt < timedelta(days=max(0, retention_days)):
        return 0
    backup_root = Path(directory) / BACKUP_DIR
    if not backup_root.is_dir():
        return 0
    cutoff = current - timedelta(days=max(0, retention_days))
    removed = 0
    for entry in list(backup_root.iterdir()):
        if not entry.is_dir() or not entry.name.startswith(BACKUP_PREFIX):
            continue
        if entry.name.endswith(".partial"):
            continue
        try:
            dir_dt = backup_entry_timestamp(entry)
        except OSError:
            continue
        if dir_dt <= cutoff:
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                removed += 1
    return removed


def render_legacy_ingame_judge_prompt(lang: str, *, count: int, facts_text: str) -> str:
    """Render the two-gate legacy judge prompt in a single pass with fencing."""
    from config.prompts.prompts_memory import get_legacy_ingame_judge_prompt
    from utils.prompt_fence import fence_safe, render_prompt_template

    return render_prompt_template(
        get_legacy_ingame_judge_prompt(lang),
        {"COUNT": str(int(count)), "FACTS": fence_safe(facts_text)},
    )


def render_legacy_ingame_alias_unify_prompt(lang: str, *, titles_text: str) -> str:
    """Render the Stage 1.5 alias-unification prompt with single-pass fencing."""
    from config.prompts.prompts_memory import get_legacy_ingame_alias_unify_prompt
    from utils.prompt_fence import fence_safe, render_prompt_template

    return render_prompt_template(
        get_legacy_ingame_alias_unify_prompt(lang),
        {"TITLES": fence_safe(titles_text)},
    )


def render_legacy_ingame_card_merge_prompt(
    lang: str,
    *,
    title: str,
    facts_text: str,
    master_name: str,
    character_name: str,
) -> str:
    """Render the legacy card-merge prompt in a single pass with safe fencing."""
    from config.prompts.prompts_memory import (
        get_legacy_ingame_card_merge_prompt,
        get_neutral_human_label,
    )
    from utils.prompt_fence import fence_safe, render_prompt_template

    human_label = (master_name or "").strip() or get_neutral_human_label(lang)
    return render_prompt_template(
        get_legacy_ingame_card_merge_prompt(lang),
        {
            "TITLE": fence_safe(title),
            "MASTER_NAME": fence_safe(human_label),
            "LANLAN_NAME": fence_safe(character_name),
            "FACTS": fence_safe(facts_text),
        },
    )
