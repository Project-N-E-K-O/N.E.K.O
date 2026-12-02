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
    r"(打开|开启|启用|开一下|打開|開啟|啟用|\bturn\s+on\b|\benable\b|\bopen\b|オンにして|켜\s*줘|включи|activa|ativa)",
    re.IGNORECASE,
)
_DISABLE_RE = re.compile(
    r"(关闭|关掉|关一下|停用|禁用|别再|不要再|關閉|關掉|別再|\bturn\s+off\b|\bdisable\b|\bshut\s+off\b|オフにして|꺼\s*줘|выключи|desactiva|desativa)",
    re.IGNORECASE,
)
_UNDO_RE = re.compile(
    r"(改回去|撤销|撤回|恢复刚才|还原刚才|撤銷|還原|\bundo\b|\brevert\b|\broll\s*back\b|元に戻|되돌려|отмени|deshacer|desfazer)",
    re.IGNORECASE,
)
_RENAME_PATTERNS = (
    re.compile(r"(?:以后|以後|今后|今後)?\s*(?:请|請)?(?:叫我|喊我|称呼我为?|稱呼我為?)\s*[「『\"'“‘]?([^\s，。！？,!?\"'」』”’]{1,24})[」』\"'”’]?"),
    re.compile(r"\bcall\s+me\s+[\"']?([A-Za-z0-9_\- ]{1,24})[\"']?(?:[.!?,]|$)", re.IGNORECASE),
)

# Deterministic keyword-to-setting rules (ordered most specific first).
_BOOL_SETTING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("screenshot.local_save_enabled", re.compile(r"(截屏|截图|截圖|screenshot).*(本地保存|本機儲存|save\s+local)", re.IGNORECASE)),
    ("proactiveVisionChatEnabled", re.compile(r"(视觉搭话|視覺搭話|看屏幕搭话|看螢幕搭話|screen[\s-]*based\s+proactive|vision\s+proactive)", re.IGNORECASE)),
    ("proactiveNewsChatEnabled", re.compile(r"(新闻搭话|新聞搭話|news\s+proactive)", re.IGNORECASE)),
    ("proactiveCommunityChatEnabled", re.compile(r"(社区搭话|社群搭話|community\s+proactive)", re.IGNORECASE)),
    ("proactiveVideoChatEnabled", re.compile(r"(视频搭话|影片搭話|video\s+proactive)", re.IGNORECASE)),
    ("proactivePersonalChatEnabled", re.compile(r"(日常关心|日常關心|personal\s+proactive)", re.IGNORECASE)),
    ("proactiveMusicEnabled", re.compile(r"(音乐搭话|音樂搭話|music\s+proactive)", re.IGNORECASE)),
    ("proactiveMemeEnabled", re.compile(r"(梗图搭话|趣图搭话|迷因搭話|meme\s+proactive)", re.IGNORECASE)),
    ("proactiveMiniGameInviteEnabled", re.compile(r"(小游戏邀请|小遊戲邀請|minigame\s+invite)", re.IGNORECASE)),
    ("proactiveTheaterInviteEnabled", re.compile(r"(小剧场邀请|小劇場邀請|theater\s+invite)", re.IGNORECASE)),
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
    ("character.persona_text", re.compile(r"(改.*(口癖|性格|背景|system_prompt|角色设定)|修改.*(口癖|性格|背景|system_prompt|角色设定)|\bsystem_prompt\b)", re.IGNORECASE)),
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
    if re.search(r"(专注|專注|少打扰|少打擾|\bfocus\b)", text, re.IGNORECASE):
        return "focus"
    if re.search(r"(频繁|頻繁|多聊|多找我|\bfrequent\b)", text, re.IGNORECASE):
        return "frequent"
    if re.search(r"(正常|普通|默认|預設|\bnormal\b)", text, re.IGNORECASE):
        return "normal"
    if re.search(r"(关|關|别主动|別主動|先别打扰|先別打擾|安静|安靜|\boff\b|\bquiet\b|\bsilent\b)", text, re.IGNORECASE):
        return "off"
    return None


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

    combined_text = " ".join(part for part in (request.strip(), raw_user_text.strip()) if part).strip()

    if norm_action == "list":
        return ParsedIntent(action="list", raw_request=request)

    if norm_action == "undo":
        spec = resolve_setting_spec(key)
        return ParsedIntent(
            action="undo",
            key=spec.key if spec is not None else None,
            raw_request=request,
        )

    # Structured key provided directly by the model: zero extra LLM calls.
    if key and key.strip():
        spec = resolve_setting_spec(key)
        if spec is not None:
            if norm_action == "get":
                return ParsedIntent(action="get", key=spec.key, raw_request=request)
            if not spec.is_writable:
                return ParsedIntent(action="set", key=spec.key, value=value, raw_request=request)
            if value is not None and value != "":
                return ParsedIntent(action="set", key=spec.key, value=value, raw_request=request)
            if spec.key == "character.persona_preset" and value is None and re.search(
                r"(默认|預設|清除|恢复|恢復|\bdefault\b|\bclear\b|\breset\b)",
                combined_text,
                re.IGNORECASE,
            ):
                return ParsedIntent(action="set", key=spec.key, value=None, raw_request=request)

    if not combined_text:
        return None

    # Check undo intent phrased under action="set".
    if _UNDO_RE.search(request or ""):
        return ParsedIntent(action="undo", raw_request=request)

    # Check protected/guided categories before writable patterns so privacy/visit/api_keys are caught immediately.
    for protected_key, pattern in _PROTECTED_PATTERNS:
        if pattern.search(combined_text):
            return ParsedIntent(action=norm_action, key=protected_key, value=value, raw_request=request)

    # Check proactive mode presets ("主动搭话调成专注模式", "安静点先别主动找我聊").
    inferred_mode = _infer_proactive_mode_from_text(combined_text)
    if inferred_mode is not None:
        return ParsedIntent(
            action="set" if norm_action != "get" else "get",
            key="proactive.mode",
            value=inferred_mode,
            raw_request=request,
        )

    # Check user.rename patterns ("以后叫我阿明", "call me Alice").
    for pat in _RENAME_PATTERNS:
        m = pat.search(combined_text)
        if m:
            candidate = m.group(1).strip()
            if candidate:
                return ParsedIntent(
                    action="set",
                    key="user.rename",
                    value=candidate,
                    raw_request=request,
                )

    # Check clear boolean settings ("把字幕打开", "关掉降噪", "开启专注模式").
    wants_enable = bool(_ENABLE_RE.search(combined_text))
    wants_disable = bool(_DISABLE_RE.search(combined_text))
    for setting_key, pattern in _BOOL_SETTING_PATTERNS:
        if pattern.search(combined_text):
            if norm_action == "get":
                return ParsedIntent(action="get", key=setting_key, raw_request=request)
            if wants_enable and not wants_disable:
                return ParsedIntent(action="set", key=setting_key, value=True, raw_request=request)
            if wants_disable and not wants_enable:
                return ParsedIntent(action="set", key=setting_key, value=False, raw_request=request)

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

    out_action = str(parsed.get("action") or action or "set").strip().lower()
    if out_action not in _VALID_ACTIONS:
        out_action = "set"
    raw_key = parsed.get("key")
    spec = resolve_setting_spec(raw_key if isinstance(raw_key, str) else None)
    out_value = parsed.get("value")
    try:
        conf = float(parsed.get("confidence", 0.8))
    except (TypeError, ValueError):
        conf = 0.5

    if spec is None and out_action not in ("list", "undo"):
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

    return await extract_intent_with_llm(
        action=action,
        request=request,
        key=key,
        value=value,
        raw_user_text=raw_user_text,
        voices_hint=voices_hint,
        presets_hint=presets_hint,
        config_manager=config_manager,
    )
