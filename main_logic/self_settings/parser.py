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

"""Natural-language intent parser for self-settings.

Fast zero-token deterministic rules run first (handling structured ``key/value``
calls and common phrasings with zero LLM calls); ambiguous free-text requests
fall back to one bounded ``recognition``-tier LLM call.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import re
from typing import Any

from config.prompts.prompts_self_settings import (
    SELF_SETTINGS_PARSER_SYSTEM_PROMPT,
    SELF_SETTINGS_PARSER_USER_TEMPLATE,
)
from main_logic.self_settings.registry import (
    resolve_setting_spec,
    validate_and_coerce_value,
)
from utils.logger_config import get_module_logger
from utils.tokenize import truncate_to_tokens

logger = get_module_logger(__name__, "Main")

SELF_SETTINGS_PARSER_INPUT_MAX_TOKENS = 256
SELF_SETTINGS_PARSER_HINTS_MAX_TOKENS = 200
SELF_SETTINGS_PARSER_OUTPUT_MAX_TOKENS = 220
SELF_SETTINGS_PARSER_TIMEOUT_SECONDS = 8.0

_VALID_ACTIONS = frozenset({"list", "get", "set", "undo"})


@dataclass
class ParsedIntent:
    """Normalized intent produced from tool arguments or natural language."""

    action: str
    key: str | None = None
    value: Any = None
    confidence: float = 1.0
    raw_request: str = ""
    used_llm: bool = False


_ENABLE_RE = re.compile(
    r"(打开|开启|启用|开一下|打開|開啟|啟用|\bturn\s+on\b|\benable\b|\bopen\b|オンにして|켜\s*줘|включи|\bactiva\b|\bativa\b)",
    re.IGNORECASE,
)
_DISABLE_RE = re.compile(
    r"(关闭|关掉|关一下|停用|禁用|别再|不要再|關閉|關掉|別再|\bturn\s+off\b|\bdisable\b|\bshut\s+off\b|オフにして|꺼\s*줘|выключи|\bdesactiva\b|\bdesativa\b)",
    re.IGNORECASE,
)
_ENABLE_NEGATION_PREFIX_RE = re.compile(
    r"(?:(?:不|不要|别|別|勿|不用|不必|没必要|沒必要)(?:把[^，,。.;!?]{1,8}|帮我|幫我)?|"
    r"\bdon'?t\b|\bdo\s+not\b|\bnever\b|\bnot\s+to\b|\bno\b|\bnão\b|\bне\b)\s*$",
    re.IGNORECASE,
)
_ENABLE_NEGATION_SUFFIX_RE = re.compile(r"^\s*(?:ないで|しないで|하지\s*마)")


def _has_affirmative_enable(text: str) -> bool:
    """Return True when ``text`` contains at least one un-negated enable verb."""
    for match in _ENABLE_RE.finditer(text):
        prefix = text[max(0, match.start() - 20) : match.start()]
        suffix = text[match.end() : match.end() + 12]
        if _ENABLE_NEGATION_PREFIX_RE.search(prefix) or _ENABLE_NEGATION_SUFFIX_RE.search(suffix):
            continue
        return True
    return False
_UNDO_RE = re.compile(
    r"(改回去|撤销|撤回|恢复刚才|还原刚才|撤銷|還原|\bundo\b|\brevert\b|\broll\s*back\b|元に戻|되돌려|отмени|deshacer|desfazer)",
    re.IGNORECASE,
)
_WH_QUESTION_RE = re.compile(
    r"(什么|什麼|啥|哪个|哪個|哪些|多少|谁|誰|怎么回事|怎麼回事|"
    r"\bwhat\b|\bwhich\b|\bwho\b|\bwhose\b|何|どれ|무엇|뭐|что|qué|o\s+que)",
    re.IGNORECASE,
)
_RENAME_INTERROGATIVE_CANDIDATE_RE = re.compile(
    r"(什么|什麼|啥|哪个|哪個|谁|誰|怎么|怎麼|吗|嗎|呢|吧|\?|？|"
    r"\bwhat\b|\bwho\b|\bwhich\b|\bhow\b|\banything\b|\bsomething\b)",
    re.IGNORECASE,
)
_RENAME_QUERY_RE = re.compile(r"(叫我|喊我|称呼我|稱呼我|\bcall\s+me\b)", re.IGNORECASE)
_RENAME_PATTERNS = (
    re.compile(r"(?:以后|以後|今后|今後)?\s*(?:请|請)?(?:叫我|喊我|称呼我为?|稱呼我為?)\s*[「『\"'“‘]?([^\s，。！？,!?\"'」』”’]{1,24})[」』\"'”’]?"),
    re.compile(r"\bcall\s+me\s+[\"']?([A-Za-z0-9_\- ]{1,24})[\"']?(?:[.!?,]|$)", re.IGNORECASE),
)

# Interval settings must be matched before boolean patterns so phrases like
# "视觉搭话间隔" are never misclassified as proactiveVisionChatEnabled.
_INTERVAL_SETTING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "proactiveVisionInterval",
        re.compile(
            r"(视觉(?:主动)?搭话间隔|視覺(?:主動)?搭話間隔|屏幕(?:主动)?搭话间隔|螢幕(?:主動)?搭話間隔|"
            r"visual?\s+(?:proactive\s+)?(?:chat\s+)?interval|vision\s+(?:proactive\s+)?interval)",
            re.IGNORECASE,
        ),
    ),
    (
        "proactiveChatInterval",
        re.compile(
            r"(主动搭话间隔|主動搭話間隔|搭话间隔|搭話間隔|proactive\s+chat\s+interval)",
            re.IGNORECASE,
        ),
    ),
)
_INTERVAL_VALUE_RE = re.compile(
    r"(?<!\d)(\d+)\s*(?:(?:s|sec|secs|second|seconds)\b|秒|(?![A-Za-z分小時小时]))",
    re.IGNORECASE,
)

# Deterministic keyword-to-setting rules (ordered most specific first).
_BOOL_SETTING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("screenshot.local_save_enabled", re.compile(r"(截屏|截图|截圖|screenshot).*(本地保存|本機儲存|save\s+local)", re.IGNORECASE)),
    ("proactiveVisionChatEnabled", re.compile(r"(视觉(?:主动)?搭话|視覺(?:主動)?搭話|看屏幕(?:主动)?搭话|看螢幕(?:主動)?搭話|screen[\s-]*based\s+proactive|vision\s+proactive)", re.IGNORECASE)),
    ("proactiveNewsChatEnabled", re.compile(r"(新闻(?:主动)?搭话|新聞(?:主動)?搭話|news\s+proactive)", re.IGNORECASE)),
    ("proactiveCommunityChatEnabled", re.compile(r"(社区(?:话题)?(?:主动)?搭话|社群(?:話題)?(?:主動)?搭話|community\s+(?:topic\s+)?proactive)", re.IGNORECASE)),
    ("proactiveVideoChatEnabled", re.compile(r"(视频(?:推荐)?(?:主动)?搭话|影片(?:推薦)?(?:主動)?搭話|video\s+proactive)", re.IGNORECASE)),
    ("proactivePersonalChatEnabled", re.compile(r"(日常关心|日常關心|personal\s+(?:check-in\s+)?proactive)", re.IGNORECASE)),
    ("proactiveMusicEnabled", re.compile(r"(音乐(?:推荐)?(?:主动)?搭话|音樂(?:推薦)?(?:主動)?搭話|music\s+proactive)", re.IGNORECASE)),
    ("proactiveMemeEnabled", re.compile(r"(梗图(?:主动)?搭话|趣图(?:主动)?搭话|迷因(?:主動)?搭話|meme\s+proactive)", re.IGNORECASE)),
    ("proactiveMiniGameInviteEnabled", re.compile(r"(小游戏(?:主动)?邀请|小遊戲(?:主動)?邀請|minigame\s+(?:proactive\s+)?invite)", re.IGNORECASE)),
    ("proactiveTheaterInviteEnabled", re.compile(r"(小剧场(?:主动)?邀请|小劇場(?:主動)?邀請|theater\s+(?:proactive\s+)?invite)", re.IGNORECASE)),
    ("subtitleEnabled", re.compile(r"(字幕|\bsubtitles?\b|자막|субтитр|subt[ií]tulos|legendas)", re.IGNORECASE)),
    ("mergeMessagesEnabled", re.compile(r"(合并消息|合并连续消息|合併連續訊息|merge\s+(?:consecutive\s+)?messages)", re.IGNORECASE)),
    ("avatarReactionBubbleEnabled", re.compile(r"(反应气泡|反應氣泡|reaction\s+bubble)", re.IGNORECASE)),
    ("slopFilterEnabled", re.compile(r"(反套话|反套話|slop\s+filter|anti[\s-]*clich)", re.IGNORECASE)),
    ("focusCognitionEnabled", re.compile(r"(凝神|深度思考|deep\s+focus\s+thinking|focus\s+cognition)", re.IGNORECASE)),
    ("focusModeEnabled", re.compile(r"(专注模式|專注模式|\bfocus\s+mode\b|集中モード|집중\s*모드)", re.IGNORECASE)),
    ("noiseReductionEnabled", re.compile(r"(降噪|噪音消除|noise\s+reduction|ノイズ除去|노이즈\s*감소|шумоподавлен)", re.IGNORECASE)),
    ("voiceInputResourceOptimizationEnabled", re.compile(r"(语音输入资源优化|語音輸入資源最佳化|voice\s+input\s+resource)", re.IGNORECASE)),
    ("autoMemoryRecallEnabled", re.compile(r"(记忆自动召回|記憶自動召回|自动回忆|auto\s+memory\s+recall)", re.IGNORECASE)),
    ("independentAsrEnabled", re.compile(r"(独立语音识别|獨立語音辨識|独立\s*asr|independent\s+asr)", re.IGNORECASE)),
)

_PERSONA_PRESET_PHRASE_RE = re.compile(
    r"(人设预设|人設預設|人格预设|人格預設|性格预设|性格預設|\bpersona\s*preset\b)",
    re.IGNORECASE,
)

_PROACTIVE_SUBITEM_RE = re.compile(
    r"(视觉|視覺|看屏幕|看螢幕|新闻|新聞|社区|社群|视频|影片|日常关心|日常關心|"
    r"音乐|音樂|梗图|趣图|迷因|小游戏|小遊戲|小剧场|小劇場|间隔|間隔|"
    r"\bvision\b|\bscreen\b|\bnews\b|\bcommunity\b|\bvideo\b|\bpersonal\b|"
    r"\bmusic\b|\bmeme\b|\bminigame\b|\btheater\b|\binterval\b)",
    re.IGNORECASE,
)

_PROACTIVE_CONTEXT_RE = re.compile(r"(主动搭话|主動搭話|\bproactive\b)", re.IGNORECASE)

# Non-boolean writable setting patterns used to resolve targeted undo requests (e.g. "把音色改回去").
_NON_BOOL_SETTING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("independentAsrProviderPreference", re.compile(r"(语音识别(?:提供方|引擎|服务)|語音辨識(?:提供方|引擎|服務)|asr\s*provider|faster[\s_-]*whisper)", re.IGNORECASE)),
    ("character.voice_id", re.compile(r"(音色|声音|聲音|配音|\bvoice\b|목소리|голос|\bvoz\b)", re.IGNORECASE)),
    ("ui.language", re.compile(r"(界面语言|介面語言|显示语言|顯示語言|\bui\s+language\b|\binterface\s+language\b)", re.IGNORECASE)),
    ("character.language_preference", re.compile(r"(对话语言|對話語言|聊天语言|聊天語言|角色语言|角色語言|语言偏好|語言偏好|\bcharacter\s+language\b|\blanguage\s+preference\b)", re.IGNORECASE)),
    ("character.persona_preset", _PERSONA_PRESET_PHRASE_RE),
    ("user.rename", re.compile(r"(称呼|稱呼|昵称|暱稱|名字|档案名|檔案名|叫我|喊我|\bname\b|\bnickname\b|\bcall\s+me\b)", re.IGNORECASE)),
    ("user.profile", re.compile(r"(个人档案|個人檔案|我的档案|我的檔案|资料|資料|\bprofile\b)", re.IGNORECASE)),
    ("proactive.mode", re.compile(r"(主动搭话|主動搭話|\bproactive(?:\s+(?:chat|mode))?\b)", re.IGNORECASE)),
)

# Generic words stripped when deciding whether an untargeted undo phrase has no specific setting reference.
_GENERIC_UNDO_STRIP_RE = re.compile(
    r"(?:"
    r"改回去|撤销|撤回|撤銷|恢复|恢復|还原|還原|帮我|幫我|请|請|把|给|給|"
    r"刚才改的|剛才改的|刚改的|剛改的|刚才|剛才|刚刚|剛剛|上一次|上一个|上一個|上一条|上一條|上次|最近|"
    r"那个|那個|这个|這個|那条|那條|这条|這條|设置|設定|修改|改动|改動|变更|變更|操作|一下|吧|了|的|吗|嗎|啊|呀|呢|可以|能|"
    r"\bundo\b|\brevert\b|\broll\s*back\b|\brollback\b|\bplease\b|\bpls\b|\bjust\b|"
    r"\bthe\b|\ba\b|\ban\b|\bmy\b|\bthat\b|\bthis\b|\bit\b|\bone\b|"
    r"\blast\b|\bprevious\b|\brecent\b|\blatest\b|\bprior\b|"
    r"\bchanges?\b|\bsettings?\b|\bedits?\b|\bupdates?\b|\bactions?\b|\bback\b|\bto\b|\bbefore\b|\bfor\b|\bme\b|\bcan\b|\byou\b|\bcould\b|\bwould\b|"
    r"元に戻して|元に戻す|元に戻|さっきの|さっき|設定を|設定|を|"
    r"되돌려줘|되돌려|방금|설정|"
    r"отмени|отменить|последнее|изменение|настройку|"
    r"deshacer|revertir|último|cambio|ajuste|"
    r"desfazer|reverter|última|alteração|ajuste|"
    r"[\s,.;:!?，。！？、~'\"`()（）「」『』\-_]+"
    r")",
    re.IGNORECASE,
)

_PROTECTED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("proactiveVisionEnabled", re.compile(r"(隐私模式|隱私模式|\bprivacy\s+mode\b|プライバシーモード|개인정보\s*보호\s*모드)", re.IGNORECASE)),
    ("captureSelfUiMaskEnabled", re.compile(r"(截图遮住聊天记录|截圖遮住聊天紀錄|capture\s+self\s+ui\s+mask)", re.IGNORECASE)),
    ("visitEnabled", re.compile(r"(串门|串門|\ballow\s+visits?\b)", re.IGNORECASE)),
    ("api_keys", re.compile(r"(api[\s_-]*key|api密钥|api金鑰|密钥|金鑰|\boauth\b|\bcookies?\b|mcp[\s_-]*token)", re.IGNORECASE)),
    ("permissions", re.compile(r"(使魔权限|插件权限|权限设置|權限設定|permissions\.json|\bagent\s+flags?\b)", re.IGNORECASE)),
    ("remote_access", re.compile(r"(远程访问|遠端存取|\bremote\s+access\b)", re.IGNORECASE)),
    ("storage_migration", re.compile(r"(存储迁移|儲存遷移|存储位置|儲存位置|\bstorage\s+migration\b)", re.IGNORECASE)),
    ("destructive.delete_character", re.compile(r"(删除角色|刪除角色|\bdelete\s+character\b)", re.IGNORECASE)),
    ("destructive.clear_memory", re.compile(r"(清空记忆|清空記憶|删除记忆|刪除記憶|\bclear\s+memory\b)", re.IGNORECASE)),
    ("destructive.uninstall_plugin", re.compile(r"(卸载插件|卸載外掛|\buninstall\s+plugin\b)", re.IGNORECASE)),
    ("current_catgirl", re.compile(r"(切换角色|切換角色|换一个角色|switch\s+character)", re.IGNORECASE)),
    ("character.persona_text", re.compile(r"(改.*(口癖|性格(?!预设|預設)|背景|system_prompt|角色设定)|修改.*(口癖|性格(?!预设|預設)|背景|system_prompt|角色设定)|(口癖|性格(?!预设|預設)|背景|角色设定).{0,6}(改|修改|换成|換成)|\bsystem_prompt\b)", re.IGNORECASE)),
    ("memory.directive", re.compile(r"(长期指令|長期指令|记忆指令|記憶指令|\bmemory\s+directive\b)", re.IGNORECASE)),
    ("usage_limit", re.compile(r"(用量上限|\busage\s+limit\b)", re.IGNORECASE)),
    ("landing_settings", re.compile(r"(合回设置|合回設定|\blanding\s+settings?\b)", re.IGNORECASE)),
    ("widget_mode", re.compile(r"(贴边探身|貼邊探頭|挂件模式|\bwidget\s+mode\b|\bedge\s+peek\b)", re.IGNORECASE)),
    ("core_api", re.compile(r"(切换.*模型|切換.*模型|换.*底层模型|\bcore_api\b)", re.IGNORECASE)),
)


def strip_json_fence(raw_text: str) -> str:
    """Remove surrounding markdown code fences returned by Gemini/OpenAI models."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def _infer_proactive_mode_from_text(text: str) -> str | None:
    if not re.search(r"(主动搭话|主動搭話|打扰|打擾|安静点|安靜點|proactive|talk\s+less|be\s+quiet)", text, re.IGNORECASE):
        return None
    if _PROACTIVE_SUBITEM_RE.search(text):
        return None
    if re.search(r"(专注|專注|少打扰|少打擾|\bfocus\b)", text, re.IGNORECASE):
        return "focus"
    if re.search(r"(频繁|頻繁|多聊|多找我|\bfrequent\b)", text, re.IGNORECASE):
        return "frequent"
    if re.search(r"(正常|普通|默认|預設|\bnormal\b)", text, re.IGNORECASE):
        return "normal"
    if re.search(r"(关|關|别主动|別主動|先别打扰|先別打擾|安静|安靜|\boff\b|\bquiet\b|\bsilent\b)", text, re.IGNORECASE):
        return "off"
    return None


def _infer_target_setting_key_from_text(text: str) -> str | None:
    """Resolve a canonical writable setting key referenced inside natural-language text."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    direct = resolve_setting_spec(cleaned)
    if direct is not None and direct.is_writable:
        return direct.key
    for setting_key, pattern in _INTERVAL_SETTING_PATTERNS:
        if pattern.search(cleaned):
            return setting_key
    has_proactive_context = bool(_PROACTIVE_CONTEXT_RE.search(cleaned))
    for setting_key, pattern in _BOOL_SETTING_PATTERNS:
        if setting_key == "focusModeEnabled" and has_proactive_context:
            continue
        if pattern.search(cleaned):
            return setting_key
    has_proactive_subitem = bool(_PROACTIVE_SUBITEM_RE.search(cleaned))
    for setting_key, pattern in _NON_BOOL_SETTING_PATTERNS:
        if setting_key == "proactive.mode" and has_proactive_subitem:
            continue
        if pattern.search(cleaned):
            return setting_key
    return None


def _is_generic_undo_phrase(text: str) -> bool:
    """Return True when an undo phrase does not name any specific setting."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    residual = _GENERIC_UNDO_STRIP_RE.sub("", cleaned).strip()
    return residual == ""


def _resolve_undo_intent(*, request: str, key: str | None, target_text: str) -> ParsedIntent | None:
    """Resolve an undo intent without dropping a named setting target to key=None."""
    if key and key.strip():
        spec = resolve_setting_spec(key)
        if spec is not None:
            return ParsedIntent(action="undo", key=spec.key, raw_request=request)
        return None
    if target_text:
        inferred_key = _infer_target_setting_key_from_text(target_text)
        if inferred_key is not None:
            return ParsedIntent(action="undo", key=inferred_key, raw_request=request)
        if _is_generic_undo_phrase(target_text):
            return ParsedIntent(action="undo", key=None, raw_request=request)
        return None
    return ParsedIntent(action="undo", key=None, raw_request=request)


def parse_deterministic(
    *,
    action: str,
    request: str,
    key: str | None,
    value: Any,
    raw_user_text: str = "",
) -> ParsedIntent | None:
    """Attempt fast zero-LLM resolution from structured args or unambiguous natural language."""
    norm_action = (action or "").strip().lower()
    if norm_action not in _VALID_ACTIONS:
        norm_action = "get" if not request and not key else "set"

    req_text = (request or "").strip()
    target_text = req_text if req_text else (raw_user_text or "").strip()

    if norm_action == "list":
        return ParsedIntent(action="list", raw_request=request)

    if norm_action == "undo":
        return _resolve_undo_intent(request=request, key=key, target_text=target_text)

    # Structured key provided directly by the model: zero extra LLM calls.
    explicit_spec = resolve_setting_spec(key) if (key and key.strip()) else None
    if explicit_spec is not None:
        if norm_action == "get":
            return ParsedIntent(action="get", key=explicit_spec.key, raw_request=request)
        if not explicit_spec.is_writable:
            return ParsedIntent(action="set", key=explicit_spec.key, value=value, raw_request=request)
        if value is not None and value != "":
            return ParsedIntent(action="set", key=explicit_spec.key, value=value, raw_request=request)
        if explicit_spec.key == "character.persona_preset" and value is None and re.search(
            r"(默认|預設|清除|恢复|恢復|\bdefault\b|\bclear\b|\breset\b)",
            target_text,
            re.IGNORECASE,
        ):
            return ParsedIntent(action="set", key=explicit_spec.key, value=None, raw_request=request)
        # Caller named a concrete writable setting without supplying value:
        # restrict deterministic NL extraction strictly to that key so sibling
        # clauses (e.g. "保持字幕不变，把降噪关闭") can never hijack another key.
        if not target_text:
            return None
        if norm_action != "get" and _UNDO_RE.search(target_text) and not _WH_QUESTION_RE.search(target_text):
            return ParsedIntent(action="undo", key=explicit_spec.key, raw_request=request)
        if explicit_spec.value_type == "bool":
            wants_enable = _has_affirmative_enable(target_text)
            wants_disable = bool(_DISABLE_RE.search(target_text))
            if wants_enable and not wants_disable:
                return ParsedIntent(action="set", key=explicit_spec.key, value=True, raw_request=request)
            if wants_disable and not wants_enable:
                return ParsedIntent(action="set", key=explicit_spec.key, value=False, raw_request=request)
        elif explicit_spec.key in ("proactiveChatInterval", "proactiveVisionInterval"):
            num_match = _INTERVAL_VALUE_RE.search(target_text)
            if num_match:
                return ParsedIntent(
                    action="set",
                    key=explicit_spec.key,
                    value=num_match.group(1),
                    raw_request=request,
                )
        elif explicit_spec.key == "proactive.mode":
            inferred_mode = _infer_proactive_mode_from_text(target_text)
            if inferred_mode is not None:
                return ParsedIntent(action="set", key="proactive.mode", value=inferred_mode, raw_request=request)
        return None

    if not target_text:
        return None

    # Check undo intent phrased under action="set" (never hijack action="get" or wh-questions).
    if norm_action != "get" and _UNDO_RE.search(target_text) and not _WH_QUESTION_RE.search(target_text):
        return _resolve_undo_intent(request=request, key=key, target_text=target_text)

    # Check protected/guided categories before writable patterns so privacy/visit/api_keys are caught immediately.
    is_preset_phrase = bool(_PERSONA_PRESET_PHRASE_RE.search(target_text))
    for protected_key, pattern in _PROTECTED_PATTERNS:
        if protected_key == "character.persona_text" and is_preset_phrase:
            continue
        if pattern.search(target_text):
            return ParsedIntent(action=norm_action, key=protected_key, value=value, raw_request=request)

    # Check user.rename patterns ("以后叫我阿明", "call me Alice") without hijacking reads or questions.
    if norm_action == "get":
        if _RENAME_QUERY_RE.search(target_text):
            return ParsedIntent(action="get", key="user.rename", raw_request=request)
    elif not _WH_QUESTION_RE.search(target_text):
        for pat in _RENAME_PATTERNS:
            m = pat.search(target_text)
            if m:
                candidate = m.group(1).strip()
                if candidate and not _RENAME_INTERROGATIVE_CANDIDATE_RE.search(candidate):
                    return ParsedIntent(
                        action="set",
                        key="user.rename",
                        value=candidate,
                        raw_request=request,
                    )

    # Check interval settings before boolean settings so phrases like
    # "视觉搭话间隔" never fall through to proactiveVisionChatEnabled.
    for setting_key, pattern in _INTERVAL_SETTING_PATTERNS:
        if pattern.search(target_text):
            if norm_action == "get":
                return ParsedIntent(action="get", key=setting_key, raw_request=request)
            num_match = _INTERVAL_VALUE_RE.search(target_text)
            if num_match:
                return ParsedIntent(
                    action="set",
                    key=setting_key,
                    value=num_match.group(1),
                    raw_request=request,
                )
            return None

    # Check specific boolean settings before proactive.mode so sub-item toggles
    # ("关掉看屏幕主动搭话", "关闭新闻主动搭话") are never hijacked into proactive.mode="off".
    wants_enable = _has_affirmative_enable(target_text)
    wants_disable = bool(_DISABLE_RE.search(target_text))
    has_proactive_context = bool(_PROACTIVE_CONTEXT_RE.search(target_text))
    for setting_key, pattern in _BOOL_SETTING_PATTERNS:
        if setting_key == "focusModeEnabled" and has_proactive_context:
            continue
        if pattern.search(target_text):
            if norm_action == "get":
                return ParsedIntent(action="get", key=setting_key, raw_request=request)
            if wants_enable and not wants_disable:
                return ParsedIntent(action="set", key=setting_key, value=True, raw_request=request)
            if wants_disable and not wants_enable:
                return ParsedIntent(action="set", key=setting_key, value=False, raw_request=request)

    # Check proactive mode presets ("主动搭话调成专注模式", "安静点先别主动找我聊").
    inferred_mode = _infer_proactive_mode_from_text(target_text)
    if inferred_mode is not None:
        return ParsedIntent(
            action="set" if norm_action != "get" else "get",
            key="proactive.mode",
            value=inferred_mode,
            raw_request=request,
        )

    return None


async def extract_intent_with_llm(
    *,
    action: str,
    request: str,
    key: str | None,
    value: Any,
    raw_user_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    config_manager: Any = None,
) -> ParsedIntent | None:
    """Invoke the ``recognition`` tier small model to extract one structured self-settings intent."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async

    cm = config_manager or get_config_manager()
    try:
        cfg = await cm.aget_model_api_config("recognition")
    except Exception as exc:
        logger.debug("self_settings parser recognition config unavailable: %s", type(exc).__name__)
        return None
    if not isinstance(cfg, dict):
        return None
    model = cfg.get("model")
    api_key = cfg.get("api_key")
    base_url = cfg.get("base_url")
    if not model or (not api_key and cfg.get("provider_type") != "chatgpt"):
        return None

    bounded_request = truncate_to_tokens(request or "", SELF_SETTINGS_PARSER_INPUT_MAX_TOKENS)
    bounded_user = truncate_to_tokens(raw_user_text or "", SELF_SETTINGS_PARSER_INPUT_MAX_TOKENS)
    bounded_voices = truncate_to_tokens(voices_hint or "", SELF_SETTINGS_PARSER_HINTS_MAX_TOKENS)
    bounded_presets = truncate_to_tokens(presets_hint or "", SELF_SETTINGS_PARSER_HINTS_MAX_TOKENS)

    user_prompt = SELF_SETTINGS_PARSER_USER_TEMPLATE.format(
        action=(action or "").strip(),
        key_hint=(key or "").strip(),
        value_hint="" if value is None else str(value)[:120],
        request_text=bounded_request,
        user_text=bounded_user,
        voices_hint=bounded_voices or "(none)",
        presets_hint=bounded_presets or "(none)",
    )

    try:
        llm = await create_chat_llm_async(
            model,
            base_url,
            api_key,
            max_completion_tokens=SELF_SETTINGS_PARSER_OUTPUT_MAX_TOKENS,
            timeout=SELF_SETTINGS_PARSER_TIMEOUT_SECONDS,
            provider_type=cfg.get("provider_type"),
        )
    except Exception as exc:
        logger.debug("self_settings parser LLM init failed: %s", type(exc).__name__)
        return None

    try:
        async with llm:
            resp = await asyncio.wait_for(
                llm.ainvoke([
                    SystemMessage(content=SELF_SETTINGS_PARSER_SYSTEM_PROMPT),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=SELF_SETTINGS_PARSER_TIMEOUT_SECONDS,
            )
        raw_content = getattr(resp, "content", "") or ""
    except Exception as exc:
        logger.debug("self_settings parser LLM call failed: %s", type(exc).__name__)
        return None

    try:
        parsed = json.loads(strip_json_fence(raw_content))
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None

    caller_action = (action or "").strip().lower()
    out_action = str(parsed.get("action") or caller_action or "set").strip().lower()
    if out_action not in _VALID_ACTIONS:
        out_action = "get" if caller_action == "get" else "set"
    raw_key = parsed.get("key")
    spec = resolve_setting_spec(raw_key if isinstance(raw_key, str) else None)
    out_value = parsed.get("value")
    if caller_action == "get":
        out_action = "get"
        out_value = None
    explicit_spec = resolve_setting_spec(key) if (key and key.strip()) else None
    if explicit_spec is not None and explicit_spec.is_writable:
        if spec is not None and spec.key != explicit_spec.key:
            return None
        if spec is None and out_action in ("get", "set"):
            spec = explicit_spec
    try:
        conf = float(parsed.get("confidence", 0.8))
    except (TypeError, ValueError):
        conf = 0.5

    if spec is None and out_action != "list":
        return None

    return ParsedIntent(
        action=out_action,
        key=spec.key if spec is not None else None,
        value=out_value,
        confidence=conf,
        raw_request=request,
        used_llm=True,
    )


async def parse_self_settings_intent(
    *,
    action: str,
    request: str,
    key: str | None = None,
    value: Any = None,
    raw_user_text: str = "",
    voices_hint: str = "",
    presets_hint: str = "",
    hints_provider: Callable[[], Awaitable[tuple[str, str]]] | None = None,
    config_manager: Any = None,
) -> ParsedIntent | None:
    """Resolve tool arguments via fast deterministic parsing, falling back to ``recognition`` LLM."""
    fast = parse_deterministic(
        action=action,
        request=request,
        key=key,
        value=value,
        raw_user_text=raw_user_text,
    )
    if fast is not None:
        if fast.action in ("list", "undo", "get"):
            return fast
        spec = resolve_setting_spec(fast.key)
        if spec is not None:
            if not spec.is_writable:
                return fast
            ok, _coerced, _err = validate_and_coerce_value(spec, fast.value)
            if ok:
                return fast

    resolved_voices_hint = voices_hint
    resolved_presets_hint = presets_hint
    if hints_provider is not None and not resolved_voices_hint and not resolved_presets_hint:
        try:
            resolved_voices_hint, resolved_presets_hint = await hints_provider()
        except Exception as exc:
            logger.debug("self_settings parser hints provider failed: %s", type(exc).__name__)

    return await extract_intent_with_llm(
        action=action,
        request=request,
        key=key,
        value=value,
        raw_user_text=raw_user_text,
        voices_hint=resolved_voices_hint,
        presets_hint=resolved_presets_hint,
        config_manager=config_manager,
    )
