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

"""Turn-end sidecar fallback for missed self-settings tool calls.

Runs a sub-millisecond zero-token multilingual prefilter first so 98%+ of
ordinary chat and external computer tasks pay zero extra tokens. Only turns
that match self-settings signals invoke one bounded ``recognition``-tier model
call to catch missed promises, false refusals, or false completions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
import re
from typing import Any

from config.prompts.prompts_self_settings import (
    SELF_SETTINGS_SIDECAR_SYSTEM_PROMPT,
    SELF_SETTINGS_SIDECAR_USER_TEMPLATE,
    SIDECAR_NOTICE_FOLLOWUP,
    SIDECAR_REMIND_FALSE_DONE,
    SIDECAR_REMIND_FALSE_REFUSAL,
    SIDECAR_REMIND_GUIDED_OR_DENIED,
    loc_self_settings,
    normalize_self_settings_lang,
    setting_human_label,
    ui_location_label,
)
from main_logic.self_settings import cards
from main_logic.self_settings.parser import parse_deterministic, strip_json_fence
from main_logic.self_settings.registry import resolve_setting_spec
from main_logic.self_settings import service
from main_logic.self_settings.service import (
    capture_sidecar_token,
    is_sidecar_token_stale,
)
from utils.logger_config import get_module_logger
from utils.tokenize import truncate_to_tokens

logger = get_module_logger(__name__, "Main")

SELF_SETTINGS_SIDECAR_INPUT_MAX_TOKENS = 256
SELF_SETTINGS_SIDECAR_OUTPUT_MAX_TOKENS = 220
SELF_SETTINGS_SIDECAR_TIMEOUT_SECONDS = 8.0

# Unmistakable self-settings terms across all 8 languages (single hit suffices).
_STRONG_SETTINGS_RE = re.compile(
    r"("
    r"字幕|主动搭话|主動搭話|专注模式|專注模式|凝神|语音降噪|語音降噪|反套话|反套話|"
    r"反应气泡|反應氣泡|合并连续消息|合併連續訊息|记忆自动召回|記憶自動召回|独立语音识别|獨立語音辨識|"
    r"截屏本地保存|截图本地保存|截圖本機儲存|人设预设|人設預設|人格预设|人格預設|我的档案|我的檔案|"
    r"隐私模式|隱私模式|贴边探身|貼邊探頭|用量上限|合回设置|合回設定|远程访问|遠端存取|"
    r"以后叫我|以後叫我|今后叫我|今後叫我|先别主动找我|先別主動找我|别主动搭话|別主動搭話|"
    r"\bsubtitles?\b|\bproactive\s+chat\b|\bfocus\s+mode\b|\bnoise\s+reduction\b|"
    r"\bpersona\s+preset\b|\bprivacy\s+mode\b|\bindependent\s+asr\b|\bui\s+language\b|"
    r"\bauto\s+memory\s+recall\b|\bfaster[\s_-]*whisper\b|\bcall\s+me\b|"
    r"プライバシーモード|集中モード|ノイズ除去|性格プリセット|マイプロフィール|独立音声認識|"
    r"먼저\s*말\s*걸기|집중\s*모드|노이즈\s*감소|성격\s*프리셋|개인정보\s*보호\s*모드|"
    r"субтитр|проактивн|шумоподавлен|пресет\s+характер|режим\s+фокус|"
    r"subt[ií]tulos|charla\s+proactiva|modo\s+enfoque|modo\s+de\s+privacidad|preajuste\s+de\s+personalidad|"
    r"legendas|conversa\s+proativa|modo\s+foco|modo\s+de\s+privacidade|predefini[cç][aã]o\s+de\s+personalidade"
    r")",
    re.IGNORECASE,
)

# Broader setting nouns that require an accompanying action/intent cue.
_SETTING_TOPIC_RE = re.compile(
    r"("
    r"音色|声音|聲音|语言|語言|人设|人設|人格|口癖|称呼|稱呼|降噪|搭话|搭話|串门|串門|"
    r"预设|預設|设置|設定|开关|開關|密钥|金鑰|权限|權限|安静点|安靜點|少打扰|少打擾|"
    r"\bvoice\b|\blanguage\b|\bpersona\b|\bpreset\b|\bsetting[s]?\b|\bproactive\b|"
    r"\b(?:app|ui)\s+interface\b|\binterface\s+language\b|"
    r"\bquiet\b|\bprofile\b|\bapi\s*key\b|\bpermissions?\b|\bvisits?\b|\basr\b|"
    r"音声|言語|設定|プリセット|呼び名|話しかけ|음성|언어|설정|프리셋|호칭|자막|"
    r"голос|язык|настройк|профил|voz|idioma|ajuste|perfil|configura[cç]"
    r")",
    re.IGNORECASE,
)

_SETTING_ACTION_RE = re.compile(
    r"("
    r"打开|开启|关闭|关掉|调成|换成|换个|换一个|改成|改回|撤销|撤回|恢复|修改|切换|启用|禁用|"
    r"帮[我你][改换开关调]|打開|開啟|關閉|關掉|調成|換成|換個|換一個|改成|改回|撤銷|恢復|切換|啟用|"
    r"幫[我你][改換開關調]|已經幫你|已经帮你|没法改|改不了|不能改|好呀|"
    r"\bturn\s+(?:on|off)\b|\benable\b|\bdisable\b|\bswitch\b|\bchange\b|\bset\b|\bundo\b|\brevert\b|"
    r"\bchanged\b|\bupdated\b|\bcannot\s+change\b|\bcan'?t\s+change\b|"
    r"オン|オフ|変えて|切り替え|戻して|変更|켜|꺼|바꿔|되돌려|변경|"
    r"включи|выключи|переключи|измени|отмени|cambia|activa|desactiva|deshacer|altera|muda|desfazer"
    r")",
    re.IGNORECASE,
)

_UNDO_SETTING_RE = re.compile(
    r"(刚才.*改回去|剛才.*改回去|把刚才.*撤[销回]|改回原来|改回原來|\bundo\s+(?:that|the)\s+(?:setting|change|voice|language)\b)",
    re.IGNORECASE,
)


def looks_like_self_settings_turn(user_text: str, reply_text: str) -> bool:
    """Fast (<1ms, 0-token) multilingual prefilter deciding whether a turn may involve self-settings."""
    u = (user_text or "").strip()
    r = (reply_text or "").strip()
    if not u and not r:
        return False
    combined = f"{u}\n{r}"
    if _STRONG_SETTINGS_RE.search(combined):
        return True
    if _UNDO_SETTING_RE.search(u):
        return True
    return bool(_SETTING_TOPIC_RE.search(combined) and _SETTING_ACTION_RE.search(combined))


async def _evaluate_turn_with_recognition_llm(
    *,
    user_text: str,
    reply_text: str,
    config_manager: Any = None,
) -> dict[str, Any] | None:
    """Invoke the ``recognition`` tier small model to classify a candidate self-settings turn."""
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async

    cm = config_manager or get_config_manager()
    try:
        cfg = await cm.aget_model_api_config("recognition")
    except Exception as exc:
        logger.debug("self_settings sidecar recognition config unavailable: %s", type(exc).__name__)
        return None
    if not isinstance(cfg, dict):
        return None
    model = cfg.get("model")
    api_key = cfg.get("api_key")
    base_url = cfg.get("base_url")
    if not model or (not api_key and cfg.get("provider_type") != "chatgpt"):
        return None

    bounded_user = truncate_to_tokens(user_text or "", SELF_SETTINGS_SIDECAR_INPUT_MAX_TOKENS)
    bounded_reply = truncate_to_tokens(reply_text or "", SELF_SETTINGS_SIDECAR_INPUT_MAX_TOKENS)
    user_prompt = SELF_SETTINGS_SIDECAR_USER_TEMPLATE.format(
        user_text=bounded_user,
        reply_text=bounded_reply,
    )

    try:
        llm = await create_chat_llm_async(
            model,
            base_url,
            api_key,
            max_completion_tokens=SELF_SETTINGS_SIDECAR_OUTPUT_MAX_TOKENS,
            timeout=SELF_SETTINGS_SIDECAR_TIMEOUT_SECONDS,
            provider_type=cfg.get("provider_type"),
        )
    except Exception as exc:
        logger.debug("self_settings sidecar LLM init failed: %s", type(exc).__name__)
        return None

    try:
        async with llm:
            resp = await asyncio.wait_for(
                llm.ainvoke([
                    SystemMessage(content=SELF_SETTINGS_SIDECAR_SYSTEM_PROMPT),
                    HumanMessage(content=user_prompt),
                ]),
                timeout=SELF_SETTINGS_SIDECAR_TIMEOUT_SECONDS,
            )
        raw_content = getattr(resp, "content", "") or ""
    except Exception as exc:
        logger.debug("self_settings sidecar LLM call failed: %s", type(exc).__name__)
        return None

    try:
        parsed = json.loads(strip_json_fence(raw_content))
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _submit_sidecar_callback(
    lanlan_name: str,
    text: str,
    *,
    lang: str,
    session_manager: dict | None,
) -> bool:
    sm = service.resolve_session_manager(session_manager)
    mgr = sm.get(lanlan_name)
    submit = getattr(mgr, "submit_proactive_callback", None) if mgr is not None else None
    if not callable(submit):
        return False
    try:
        submit(
            cards.report(
                lanlan_name,
                text,
                lang=lang,
                task_id=f"{cards.TASK_ID_PREFIX}{lanlan_name}:sidecar",
            )
        )
        return True
    except Exception as exc:
        logger.debug("[%s] self_settings sidecar callback failed: %s", lanlan_name, type(exc).__name__)
        return False


async def check_turn_sidecar(
    *,
    lanlan_name: str,
    lang: str,
    user_text: str,
    reply_text: str,
    session_manager: dict | None = None,
    is_stale: Callable[[], bool] | None = None,
) -> bool:
    """Audit a tool-free turn and supplement missed self-settings actions.

    Returns ``True`` only when the sidecar actually took ownership of the turn
    (applied/rolled back a setting, sent a confirmation card, or delivered a
    follow-up callback), so ``cross_server`` skips duplicate ``TaskBrain.check_turn``.
    Returns ``False`` when the turn is not handled (prefilter miss, ``none``,
    invalid/unavailable/failed/drifted/stale action, or undelivered callback).
    """
    if not looks_like_self_settings_turn(user_text, reply_text):
        return False

    captured_token = capture_sidecar_token(lanlan_name)

    def _stale() -> bool:
        return bool(
            (callable(is_stale) and is_stale())
            or is_sidecar_token_stale(lanlan_name, captured_token)
        )

    if _stale():
        return False

    norm_lang = normalize_self_settings_lang(lang)
    try:
        evaluation = await asyncio.wait_for(
            _evaluate_turn_with_recognition_llm(
                user_text=user_text,
                reply_text=reply_text,
            ),
            timeout=12.0,
        )
    except asyncio.TimeoutError:
        logger.debug("[%s] self_settings sidecar evaluation timed out", lanlan_name)
        return False
    if _stale():
        logger.debug("[%s] self_settings sidecar discarded stale evaluation result", lanlan_name)
        return False
    if not isinstance(evaluation, dict):
        return False

    verdict = str(evaluation.get("verdict") or "none").strip().lower()
    if verdict not in ("promised", "false_refusal", "false_done"):
        return False

    action = str(evaluation.get("action") or "set").strip().lower()
    raw_key = evaluation.get("key")
    key_str = str(raw_key).strip() if isinstance(raw_key, str) and raw_key.strip() else None
    value = evaluation.get("value")
    req_text = str(evaluation.get("request") or user_text or "").strip()

    if verdict == "promised":
        res = await service.handle_self_settings_action(
            lanlan_name=lanlan_name,
            lang=norm_lang,
            action=action if action in ("set", "undo", "get") else "set",
            request=req_text,
            key=key_str,
            value=value,
            raw_user_text=user_text,
            via="sidecar",
            session_manager=session_manager,
            abort_if_stale=_stale,
        )
        status = res.get("status")
        if status == "stale":
            logger.debug("[%s] self_settings sidecar discarded stale promised write", lanlan_name)
            return False
        if status == "applied":
            notes = str(res.get("notes") or "").strip()
            if notes and not _stale():
                label = setting_human_label(str(res.get("setting_key") or key_str or ""), norm_lang)
                msg = loc_self_settings(SIDECAR_NOTICE_FOLLOWUP, norm_lang).format(
                    label=label,
                    notice=notes,
                )
                _submit_sidecar_callback(lanlan_name, msg, lang=norm_lang, session_manager=session_manager)
            return True
        if status in ("rolled_back", "card_sent") or res.get("acted") is True:
            return True
        if _stale():
            return False
        if status == "blocked" or res.get("code") == "remote_backend_unsupported":
            msg = str(res.get("text") or "").strip()
            if msg:
                return _submit_sidecar_callback(lanlan_name, msg, lang=norm_lang, session_manager=session_manager)
            return False
        if status in ("guided", "denied"):
            label = setting_human_label(str(res.get("setting_key") or key_str or ""), norm_lang)
            loc_id = str(res.get("ui_location_id") or "desktop_settings")
            msg = loc_self_settings(SIDECAR_REMIND_GUIDED_OR_DENIED, norm_lang).format(
                label=label,
                location=ui_location_label(loc_id, norm_lang),
            )
            return _submit_sidecar_callback(lanlan_name, msg, lang=norm_lang, session_manager=session_manager)
        return False

    if verdict == "false_refusal":
        spec = resolve_setting_spec(key_str)
        if spec is None:
            for probe_action in ("set", "get"):
                det = parse_deterministic(
                    action=probe_action,
                    request=req_text,
                    key=key_str,
                    value=None,
                    raw_user_text=user_text,
                )
                if det is not None and det.key:
                    spec = resolve_setting_spec(det.key)
                    if spec is not None:
                        break
        if spec is None or _stale():
            return False
        if spec.is_writable:
            label = setting_human_label(spec.key, norm_lang)
            msg = loc_self_settings(SIDECAR_REMIND_FALSE_REFUSAL, norm_lang).format(label=label)
            return _submit_sidecar_callback(lanlan_name, msg, lang=norm_lang, session_manager=session_manager)
        return False

    # verdict == "false_done": assistant claimed completion without executing a write.
    if _stale():
        return False
    spec = resolve_setting_spec(key_str)
    label = setting_human_label(spec.key if spec is not None else (key_str or ""), norm_lang)
    detail = ""
    if spec is not None and not spec.is_writable:
        loc_id = spec.ui_location_id or "desktop_settings"
        msg = loc_self_settings(SIDECAR_REMIND_GUIDED_OR_DENIED, norm_lang).format(
            label=label,
            location=ui_location_label(loc_id, norm_lang),
        )
    else:
        detail = str(req_text or label)
        msg = loc_self_settings(SIDECAR_REMIND_FALSE_DONE, norm_lang).format(
            label=label,
            detail=detail,
        )
    return _submit_sidecar_callback(lanlan_name, msg, lang=norm_lang, session_manager=session_manager)
