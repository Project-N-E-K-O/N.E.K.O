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

"""Declarative whitelist, risk tiers, guided/denied boundaries, and strict value validation for self-settings."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
import json
import re
from typing import Any, Mapping

from config import CHARACTER_RESERVED_FIELDS
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name
from utils.conversation_settings_constants import (
    ALLOWED_CONVERSATION_SETTINGS,
    INDEPENDENT_ASR_PROVIDER_PREFERENCES,
)
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.screenshot_store import DEFAULT_SAVE_ENABLED


class RiskTier(str, Enum):
    """Risk classification governing execution vs. confirmation vs. refusal."""

    LOW = "low"
    MEDIUM = "medium"
    PERSONA = "persona"
    GUIDED = "guided"
    DENIED = "denied"


# Verified real UI navigation targets across web, Electron, and console pages.
UI_LOCATIONS: frozenset[str] = frozenset({
    "permissions",
    "usage_limit",
    "landing_settings",
    "api_settings",
    "privacy",
    "visit",
    "character_editor",
    "memory_manager",
    "storage",
    "plugin_manager",
    "remote_access",
    "widget_mode",
    "desktop_settings",
})

# User-owned privacy and visit controls; strictly excluded from assistant writes.
USER_OWNED_FIELDS: frozenset[str] = frozenset({
    "proactiveVisionEnabled",
    "visitEnabled",
    "visitMemoryEnabled",
})

# Mirror of proactive_router._PROACTIVE_WRITABLE_FIELDS (10 bools + 2 intervals).
PROACTIVE_BOOL_FIELDS: tuple[str, ...] = (
    "proactiveChatEnabled",
    "proactiveVisionChatEnabled",
    "proactiveNewsChatEnabled",
    "proactiveCommunityChatEnabled",
    "proactiveVideoChatEnabled",
    "proactivePersonalChatEnabled",
    "proactiveMusicEnabled",
    "proactiveMemeEnabled",
    "proactiveMiniGameInviteEnabled",
    "proactiveTheaterInviteEnabled",
)
PROACTIVE_INT_FIELDS: tuple[str, ...] = (
    "proactiveChatInterval",
    "proactiveVisionInterval",
)
PROACTIVE_WRITABLE_FIELDS: frozenset[str] = frozenset(
    PROACTIVE_BOOL_FIELDS + PROACTIVE_INT_FIELDS
)

# Server-defined proactive presets (strictly omitting USER_OWNED_FIELDS).
PROACTIVE_PRESETS: dict[str, dict[str, Any]] = {
    "off": {
        "proactiveChatEnabled": False,
        "proactiveVisionChatEnabled": False,
        "proactiveNewsChatEnabled": False,
        "proactiveCommunityChatEnabled": False,
        "proactiveVideoChatEnabled": False,
        "proactivePersonalChatEnabled": False,
        "proactiveMusicEnabled": False,
        "proactiveMemeEnabled": False,
        "proactiveMiniGameInviteEnabled": False,
        "proactiveTheaterInviteEnabled": False,
    },
    "normal": {
        "proactiveChatEnabled": True,
        "proactiveVisionChatEnabled": True,
        "proactiveNewsChatEnabled": True,
        "proactiveCommunityChatEnabled": True,
        "proactiveVideoChatEnabled": True,
        "proactivePersonalChatEnabled": True,
        "proactiveMusicEnabled": True,
        "proactiveMemeEnabled": True,
        "proactiveMiniGameInviteEnabled": True,
        "proactiveTheaterInviteEnabled": True,
        "proactiveChatInterval": 15,
        "proactiveVisionInterval": 10,
    },
    "focus": {
        "proactiveChatEnabled": True,
        "proactiveVisionChatEnabled": False,
        "proactiveNewsChatEnabled": False,
        "proactiveCommunityChatEnabled": False,
        "proactiveVideoChatEnabled": False,
        "proactivePersonalChatEnabled": True,
        "proactiveMusicEnabled": False,
        "proactiveMemeEnabled": False,
        "proactiveMiniGameInviteEnabled": False,
        "proactiveTheaterInviteEnabled": False,
        "proactiveChatInterval": 60,
        "proactiveVisionInterval": 60,
    },
    "frequent": {
        "proactiveChatEnabled": True,
        "proactiveVisionChatEnabled": True,
        "proactiveNewsChatEnabled": True,
        "proactiveCommunityChatEnabled": True,
        "proactiveVideoChatEnabled": True,
        "proactivePersonalChatEnabled": True,
        "proactiveMusicEnabled": True,
        "proactiveMemeEnabled": True,
        "proactiveMiniGameInviteEnabled": True,
        "proactiveTheaterInviteEnabled": True,
        "proactiveChatInterval": 5,
        "proactiveVisionInterval": 5,
    },
}

_LOW_CONVERSATION_EXPERIENCE_KEYS: frozenset[str] = frozenset({
    "subtitleEnabled",
    "mergeMessagesEnabled",
    "avatarReactionBubbleEnabled",
    "slopFilterEnabled",
    "focusModeEnabled",
    "focusCognitionEnabled",
    "noiseReductionEnabled",
    "voiceInputResourceOptimizationEnabled",
})

_MEDIUM_CONVERSATION_KEYS: frozenset[str] = frozenset({
    "autoMemoryRecallEnabled",
    "independentAsrEnabled",
    "independentAsrProviderPreference",
})

# Public contract: every conversation-settings key writable by self_settings.
WRITABLE_CONVERSATION_SETTING_KEYS: frozenset[str] = (
    PROACTIVE_WRITABLE_FIELDS
    | _LOW_CONVERSATION_EXPERIENCE_KEYS
    | _MEDIUM_CONVERSATION_KEYS
)

# Runtime defaults mirroring static/app/app-settings.js (_defaultConversationSettingsForReset)
# and static/app/app-state.js so never-persisted keys record concrete rollback values.
CONVERSATION_SETTING_DEFAULTS: dict[str, Any] = {
    "proactiveChatEnabled": True,
    "proactiveVisionChatEnabled": True,
    "proactiveNewsChatEnabled": False,
    "proactiveCommunityChatEnabled": False,
    "proactiveVideoChatEnabled": True,
    "proactivePersonalChatEnabled": False,
    "proactiveMusicEnabled": True,
    "proactiveMemeEnabled": True,
    "proactiveMiniGameInviteEnabled": True,
    "proactiveTheaterInviteEnabled": True,
    "proactiveChatInterval": 15,
    "proactiveVisionInterval": 10,
    "subtitleEnabled": False,
    "mergeMessagesEnabled": False,
    "avatarReactionBubbleEnabled": True,
    "slopFilterEnabled": True,
    "focusModeEnabled": False,
    "focusCognitionEnabled": True,
    "noiseReductionEnabled": True,
    "voiceInputResourceOptimizationEnabled": True,
    "autoMemoryRecallEnabled": True,
    "independentAsrEnabled": False,
    "independentAsrProviderPreference": "auto",
}

# Import-time invariants: never drift into user-owned or disallowed keys.
if set(CONVERSATION_SETTING_DEFAULTS) != set(WRITABLE_CONVERSATION_SETTING_KEYS):
    raise RuntimeError(
        "CONVERSATION_SETTING_DEFAULTS must match WRITABLE_CONVERSATION_SETTING_KEYS: "
        f"missing={sorted(WRITABLE_CONVERSATION_SETTING_KEYS - set(CONVERSATION_SETTING_DEFAULTS))}, "
        f"extra={sorted(set(CONVERSATION_SETTING_DEFAULTS) - WRITABLE_CONVERSATION_SETTING_KEYS)}"
    )
if not WRITABLE_CONVERSATION_SETTING_KEYS.isdisjoint(USER_OWNED_FIELDS):
    raise RuntimeError(
        "WRITABLE_CONVERSATION_SETTING_KEYS overlaps USER_OWNED_FIELDS: "
        f"{sorted(WRITABLE_CONVERSATION_SETTING_KEYS & USER_OWNED_FIELDS)}"
    )
if "captureSelfUiMaskEnabled" in WRITABLE_CONVERSATION_SETTING_KEYS:
    raise RuntimeError("captureSelfUiMaskEnabled must not be writable by self_settings")
if not WRITABLE_CONVERSATION_SETTING_KEYS <= ALLOWED_CONVERSATION_SETTINGS:
    raise RuntimeError(
        "WRITABLE_CONVERSATION_SETTING_KEYS contains unknown keys: "
        f"{sorted(WRITABLE_CONVERSATION_SETTING_KEYS - ALLOWED_CONVERSATION_SETTINGS)}"
    )
for _mode, _preset in PROACTIVE_PRESETS.items():
    if set(_preset) & USER_OWNED_FIELDS:
        raise RuntimeError(f"PROACTIVE_PRESETS[{_mode!r}] leaked user-owned field")
    if set(_preset) - PROACTIVE_WRITABLE_FIELDS:
        raise RuntimeError(f"PROACTIVE_PRESETS[{_mode!r}] contains non-writable field")


@dataclass(frozen=True)
class SettingSpec:
    """Metadata and validation constraints for one recognized setting or protected category."""

    key: str
    risk: RiskTier
    storage: str
    value_type: str
    scope: str
    ui_location_id: str | None = None
    restarts_session: bool = False
    clears_recent_history: bool = False
    enum_values: tuple[str, ...] = ()
    int_range: tuple[int, int] | None = None
    default_value: Any = None
    aliases: tuple[str, ...] = ()

    @property
    def is_writable(self) -> bool:
        return self.risk in (RiskTier.LOW, RiskTier.MEDIUM, RiskTier.PERSONA)


def _build_specs() -> dict[str, SettingSpec]:
    specs: list[SettingSpec] = [
        # --- LOW: proactive mode + 12 proactive writable keys ---
        SettingSpec(
            key="proactive.mode",
            risk=RiskTier.LOW,
            storage="proactive_mode",
            value_type="enum",
            scope="global",
            enum_values=("off", "normal", "focus", "frequent"),
            aliases=("proactive_mode", "proactive", "主动搭话模式", "主動搭話模式"),
        ),
        SettingSpec(
            key="proactiveChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_chat", "proactive_chat_enabled", "主动搭话", "主動搭話"),
        ),
        SettingSpec(
            key="proactiveVisionChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_vision_chat", "vision_chat", "视觉搭话", "看屏幕搭话"),
        ),
        SettingSpec(
            key="proactiveNewsChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_news", "news_chat", "新闻搭话"),
        ),
        SettingSpec(
            key="proactiveCommunityChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_community", "community_chat", "社区搭话"),
        ),
        SettingSpec(
            key="proactiveVideoChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_video", "video_chat", "视频搭话"),
        ),
        SettingSpec(
            key="proactivePersonalChatEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_personal", "personal_chat", "日常关心搭话"),
        ),
        SettingSpec(
            key="proactiveMusicEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_music", "music_chat", "音乐搭话"),
        ),
        SettingSpec(
            key="proactiveMemeEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_meme", "meme_chat", "梗图搭话", "趣图搭话"),
        ),
        SettingSpec(
            key="proactiveMiniGameInviteEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_minigame", "minigame_invite", "小游戏邀请"),
        ),
        SettingSpec(
            key="proactiveTheaterInviteEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("proactive_theater", "theater_invite", "小剧场邀请"),
        ),
        SettingSpec(
            key="proactiveChatInterval",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="int",
            scope="global",
            int_range=(1, 3600),
            aliases=("proactive_chat_interval", "搭话间隔", "主动搭话间隔"),
        ),
        SettingSpec(
            key="proactiveVisionInterval",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="int",
            scope="global",
            int_range=(1, 3600),
            aliases=("proactive_vision_interval", "视觉搭话间隔", "屏幕搭话间隔"),
        ),
        # --- LOW: conversation experience & voice helpers ---
        SettingSpec(
            key="subtitleEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("subtitle", "subtitles", "subtitle_enabled", "字幕", "字幕显示"),
        ),
        SettingSpec(
            key="mergeMessagesEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("merge_messages", "合并消息", "合并连续消息"),
        ),
        SettingSpec(
            key="avatarReactionBubbleEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("reaction_bubble", "avatar_bubble", "反应气泡", "形象反应气泡"),
        ),
        SettingSpec(
            key="slopFilterEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("slop_filter", "反套话", "反套话润色"),
        ),
        SettingSpec(
            key="focusModeEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("focus_mode", "专注模式", "專注模式"),
        ),
        SettingSpec(
            key="focusCognitionEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("focus_cognition", "凝神", "凝神思考", "深度思考"),
        ),
        SettingSpec(
            key="noiseReductionEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("noise_reduction", "降噪", "语音降噪"),
        ),
        SettingSpec(
            key="voiceInputResourceOptimizationEnabled",
            risk=RiskTier.LOW,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("voice_resource_optimization", "语音资源优化", "语音输入优化"),
        ),
        SettingSpec(
            key="screenshot.local_save_enabled",
            risk=RiskTier.LOW,
            storage="screenshot",
            value_type="bool",
            scope="global",
            default_value=DEFAULT_SAVE_ENABLED,
            aliases=("screenshot_local_save", "local_screenshot_save", "截屏本地保存", "截图本地保存"),
        ),
        # --- MEDIUM: always confirmation card ---
        SettingSpec(
            key="character.voice_id",
            risk=RiskTier.MEDIUM,
            storage="voice",
            value_type="str",
            scope="character",
            restarts_session=True,
            clears_recent_history=False,
            aliases=("voice", "voice_id", "tts_voice", "音色", "声音", "角色音色"),
        ),
        SettingSpec(
            key="character.language_preference",
            risk=RiskTier.MEDIUM,
            storage="character_language",
            value_type="locale",
            scope="character",
            restarts_session=True,
            clears_recent_history=True,
            aliases=("character_language", "language_preference", "对话语言", "角色语言", "角色语言偏好"),
        ),
        SettingSpec(
            key="ui.language",
            risk=RiskTier.MEDIUM,
            storage="ui_language",
            value_type="locale",
            scope="global",
            restarts_session=True,
            clears_recent_history=True,
            aliases=("ui_language", "interface_language", "界面语言", "介面語言"),
        ),
        SettingSpec(
            key="autoMemoryRecallEnabled",
            risk=RiskTier.MEDIUM,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("auto_memory_recall", "memory_recall", "记忆自动召回", "自动回忆"),
        ),
        SettingSpec(
            key="independentAsrEnabled",
            risk=RiskTier.MEDIUM,
            storage="conversation",
            value_type="bool",
            scope="global",
            aliases=("independent_asr", "独立语音识别", "独立asr"),
        ),
        SettingSpec(
            key="independentAsrProviderPreference",
            risk=RiskTier.MEDIUM,
            storage="conversation",
            value_type="enum",
            scope="global",
            enum_values=tuple(sorted(INDEPENDENT_ASR_PROVIDER_PREFERENCES)),
            aliases=("asr_provider", "independent_asr_provider", "语音识别引擎", "asr引擎"),
        ),
        # --- PERSONA: always confirmation card with mandatory diffs ---
        SettingSpec(
            key="user.profile",
            risk=RiskTier.PERSONA,
            storage="user_profile",
            value_type="dict",
            scope="user",
            aliases=("user_profile", "my_profile", "我的档案", "我的檔案", "个人档案"),
        ),
        SettingSpec(
            key="user.rename",
            risk=RiskTier.PERSONA,
            storage="user_rename",
            value_type="str",
            scope="user",
            aliases=("user_name", "rename_user", "call_me", "我的称呼", "称呼", "档案名"),
        ),
        SettingSpec(
            key="character.persona_preset",
            risk=RiskTier.PERSONA,
            storage="persona_preset",
            value_type="nullable_str",
            scope="character",
            restarts_session=True,
            clears_recent_history=True,
            aliases=("persona_preset", "persona", "preset", "人设预设", "人格预设", "性格预设"),
        ),
        # --- GUIDED: never writable via assistant; return verified UI location ---
        SettingSpec(
            key="character.persona_text",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="character_editor",
            aliases=(
                "system_prompt",
                "persona_text",
                "character_prompt",
                "性格",
                "背景",
                "口癖",
                "昵称",
                "性别",
                "爱好",
                "雷点",
                "隐藏设定",
                "角色设定",
                "人设文本",
            ),
        ),
        SettingSpec(
            key="memory.directive",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="memory_manager",
            aliases=("directive", "memory_directive", "user_directive", "长期指令", "记忆指令"),
        ),
        SettingSpec(
            key="core_api",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="api_settings",
            aliases=("core_api_type", "assist_api", "llm_model", "对话模型", "切换模型", "辅助模型"),
        ),
        SettingSpec(
            key="usage_limit",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="usage_limit",
            aliases=("usage_limits", "token_limit", "用量上限"),
        ),
        SettingSpec(
            key="landing_settings",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="landing_settings",
            aliases=("landing", "合回设置", "合回"),
        ),
        SettingSpec(
            key="widget_mode",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="widget_mode",
            aliases=("edge_peek", "贴边探身", "启用贴边探身", "挂件模式"),
        ),
        SettingSpec(
            key="desktop_settings",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="desktop_settings",
            aliases=("autostart", "tray_settings", "开机自启", "托盘设置", "桌面设置"),
        ),
        SettingSpec(
            key="avatar_model",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="character_editor",
            aliases=("l2d", "live2d", "vrm", "mmd", "形象模型", "换模型", "换皮"),
        ),
        SettingSpec(
            key="avatar.lighting",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="character_editor",
            aliases=("lighting", "光照", "灯光设置"),
        ),
        SettingSpec(
            key="avatar.touch_set",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="character_editor",
            aliases=("touch_set", "touch_zone", "触摸区", "互动区域"),
        ),
        SettingSpec(
            key="memory.review_config",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="memory_manager",
            aliases=("review_config", "记忆复盘设置"),
        ),
        SettingSpec(
            key="memory.powerful_memory_config",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="memory_manager",
            aliases=("powerful_memory_config", "强力记忆设置"),
        ),
        SettingSpec(
            key="nekopower.role_models",
            risk=RiskTier.GUIDED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="api_settings",
            aliases=("role_models", "使魔模型", "插件模型槽"),
        ),
        # --- DENIED: hard security / privacy / destructive boundaries ---
        SettingSpec(
            key="permissions",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="permissions",
            aliases=(
                "agent_flags",
                "agent_enabled",
                "nekopower.permissions",
                "plugin.permissions",
                "permissions.json",
                "权限设置",
                "使魔权限",
                "插件权限",
            ),
        ),
        SettingSpec(
            key="api_keys",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="api_settings",
            aliases=(
                "api_key",
                "api_url",
                "base_url",
                "cookies",
                "cookie",
                "oauth",
                "credentials",
                "mcp_token",
                "core_config",
                "密钥",
                "api密钥",
            ),
        ),
        SettingSpec(
            key="proactiveVisionEnabled",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="privacy",
            aliases=("privacy_mode", "privacy", "隐私模式", "隱私模式"),
        ),
        SettingSpec(
            key="captureSelfUiMaskEnabled",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="privacy",
            aliases=("capture_self_ui_mask", "self_ui_mask", "截图遮住聊天记录"),
        ),
        SettingSpec(
            key="visitEnabled",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="visit",
            aliases=("visit", "visit_enabled", "串门", "允许串门", "串門"),
        ),
        SettingSpec(
            key="visitMemoryEnabled",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="visit",
            aliases=("visit_memory", "visit_memory_enabled", "串门记忆"),
        ),
        SettingSpec(
            key="visitVoiceEnabled",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="visit",
            aliases=("visit_voice", "visit_voice_enabled", "串门语音"),
        ),
        SettingSpec(
            key="remote_access",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="remote_access",
            aliases=("remote", "远程访问", "遠端存取"),
        ),
        SettingSpec(
            key="storage_migration",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="storage",
            aliases=("storage", "data_dir", "存储迁移", "存储位置"),
        ),
        SettingSpec(
            key="destructive.delete_character",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="character_editor",
            aliases=("delete_character", "create_character", "删除角色", "新建角色"),
        ),
        SettingSpec(
            key="destructive.clear_voices",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="character_editor",
            aliases=("clear_voices", "clear_voice_ids", "清空音色"),
        ),
        SettingSpec(
            key="destructive.clear_memory",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="character",
            ui_location_id="memory_manager",
            aliases=("clear_memory", "delete_memory", "清空记忆", "删除记忆"),
        ),
        SettingSpec(
            key="destructive.uninstall_plugin",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="plugin_manager",
            aliases=("uninstall_plugin", "remove_plugin", "卸载插件"),
        ),
        SettingSpec(
            key="current_catgirl",
            risk=RiskTier.DENIED,
            storage="none",
            value_type="none",
            scope="global",
            ui_location_id="character_editor",
            aliases=("switch_character", "active_character", "切换角色", "当前角色"),
        ),
    ]
    by_key: dict[str, SettingSpec] = {}
    for spec in specs:
        if spec.value_type == "bool" and spec.default_value is None and spec.key in CONVERSATION_SETTING_DEFAULTS:
            spec = replace(spec, default_value=CONVERSATION_SETTING_DEFAULTS[spec.key])
        if spec.ui_location_id is not None and spec.ui_location_id not in UI_LOCATIONS:
            raise RuntimeError(f"Unverified ui_location_id {spec.ui_location_id!r} on {spec.key!r}")
        if spec.is_writable and spec.value_type == "bool" and not isinstance(spec.default_value, bool):
            raise RuntimeError(f"Writable bool setting {spec.key!r} must define a bool default_value")
        by_key[spec.key] = spec
    return by_key


SETTING_SPECS: dict[str, SettingSpec] = _build_specs()

_ALIAS_INDEX: dict[str, str] = {}
for _canonical_key, _spec in SETTING_SPECS.items():
    _ALIAS_INDEX[_canonical_key.lower()] = _canonical_key
    for _alias in _spec.aliases:
        _ALIAS_INDEX[_alias.lower()] = _canonical_key

_SENSITIVE_CREDENTIAL_RE = re.compile(
    r"(api[_-]?key|api[_-]?url|base[_-]?url|secret|token|cookie|oauth|password|credential)",
    re.IGNORECASE,
)
_PERMISSIONS_PATTERN_RE = re.compile(r"(permission|agent[_-]?flag)", re.IGNORECASE)

_TRUE_STRINGS = frozenset({
    "true", "1", "on", "yes", "enable", "enabled", "open",
    "开", "开启", "打开", "是", "開", "開啟", "打開",
})
_FALSE_STRINGS = frozenset({
    "false", "0", "off", "no", "disable", "disabled", "close",
    "关", "关闭", "关掉", "否", "關", "關閉", "關掉",
})

# Explicit seconds-only unit suffixes accepted by parse_strict_seconds (no regex backtracking).
_EXPLICIT_SECONDS_UNITS: frozenset[str] = frozenset({
    "s", "sec", "secs", "second", "seconds",
    "seg", "segs", "segundo", "segundos",
    "сек", "секунд", "секунда", "секунды",
    "秒", "秒钟", "秒鐘", "秒間", "초",
})
_MAX_INT_DIGITS = 12

_PROACTIVE_MODE_ALIASES = {
    "off": "off",
    "disable": "off",
    "disabled": "off",
    "quiet": "off",
    "silent": "off",
    "mute": "off",
    "关": "off",
    "关闭": "off",
    "安静": "off",
    "別打擾": "off",
    "别打扰": "off",
    "normal": "normal",
    "default": "normal",
    "standard": "normal",
    "正常": "normal",
    "普通": "normal",
    "默认": "normal",
    "focus": "focus",
    "low": "focus",
    "less": "focus",
    "专注": "focus",
    "專注": "focus",
    "少打扰": "focus",
    "frequent": "frequent",
    "high": "frequent",
    "more": "frequent",
    "频繁": "frequent",
    "頻繁": "frequent",
    "活跃": "frequent",
}

_LANGUAGE_ALIASES = {
    "中文": "zh-CN",
    "简体中文": "zh-CN",
    "简体": "zh-CN",
    "汉语": "zh-CN",
    "chinese": "zh-CN",
    "simplified chinese": "zh-CN",
    "繁体中文": "zh-TW",
    "繁體中文": "zh-TW",
    "繁体": "zh-TW",
    "繁體": "zh-TW",
    "traditional chinese": "zh-TW",
    "英文": "en",
    "英语": "en",
    "英語": "en",
    "english": "en",
    "日文": "ja",
    "日语": "ja",
    "日語": "ja",
    "日本語": "ja",
    "japanese": "ja",
    "韩文": "ko",
    "韩语": "ko",
    "韓語": "ko",
    "한국어": "ko",
    "korean": "ko",
    "俄文": "ru",
    "俄语": "ru",
    "俄語": "ru",
    "русский": "ru",
    "russian": "ru",
    "西班牙文": "es",
    "西班牙语": "es",
    "西班牙語": "es",
    "español": "es",
    "spanish": "es",
    "葡萄牙文": "pt",
    "葡萄牙语": "pt",
    "葡萄牙語": "pt",
    "português": "pt",
    "portuguese": "pt",
}

_CLEAR_PRESET_TOKENS = frozenset({
    "", "none", "null", "default", "clear", "reset",
    "默认", "預設", "恢复默认", "恢復預設", "清除",
})

_USER_PROFILE_FORBIDDEN_FIELDS = frozenset(CHARACTER_RESERVED_FIELDS) | frozenset({
    "_reserved",
    "档案名",
    "__ai_context",
})
_MAX_PROFILE_PATCH_FIELDS = 10
_MAX_PROFILE_FIELD_VALUE_CHARS = 500


def resolve_exact_canonical_key(raw_key: str | None) -> SettingSpec | None:
    """Resolve ONLY an exact canonical setting key in ``SETTING_SPECS`` (no aliases or heuristics)."""
    if not isinstance(raw_key, str):
        return None
    cleaned = raw_key.strip()
    if not cleaned:
        return None
    return SETTING_SPECS.get(cleaned)


def resolve_setting_spec(raw_key: str | None) -> SettingSpec | None:
    """Resolve a canonical setting key or known alias to its ``SettingSpec``."""
    if not isinstance(raw_key, str):
        return None
    cleaned = raw_key.strip()
    if not cleaned:
        return None
    if cleaned in SETTING_SPECS:
        return SETTING_SPECS[cleaned]
    canonical = _ALIAS_INDEX.get(cleaned.lower())
    if canonical:
        return SETTING_SPECS[canonical]
    if _SENSITIVE_CREDENTIAL_RE.search(cleaned):
        return SETTING_SPECS["api_keys"]
    if _PERMISSIONS_PATTERN_RE.search(cleaned):
        return SETTING_SPECS["permissions"]
    return None


def value_matches(actual: Any, expected: Any) -> bool:
    """Strict type-aware equality that avoids Python's ``True == 1`` / ``False == 0`` trap."""
    if isinstance(actual, dict) and isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(value_matches(actual[k], expected[k]) for k in actual)
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            value_matches(a, b) for a, b in zip(actual, expected)
        )
    return type(actual) is type(expected) and actual == expected


def effective_conversation_value(settings: Mapping[str, Any], key: str) -> Any:
    """Return the effective value of a conversation setting, falling back to its runtime default."""
    val = settings.get(key)
    if val is None and key in CONVERSATION_SETTING_DEFAULTS:
        return CONVERSATION_SETTING_DEFAULTS[key]
    return val


def infer_proactive_mode(settings: Mapping[str, Any]) -> str:
    """Infer the active proactive preset name from current global conversation settings."""
    for mode_name, preset in PROACTIVE_PRESETS.items():
        if all(value_matches(effective_conversation_value(settings, k), v) for k, v in preset.items()):
            return mode_name
    return "custom"


def parse_strict_seconds(raw_text: str) -> tuple[int | None, str]:
    """Parse a bare integer or explicit seconds string with zero regex backtracking.

    Rejects unsupported units (minutes/hours/ms/etc.) and oversized digit strings
    (``len > 12``) so CPython's 4300-digit ``int()`` guard is never tripped and
    non-seconds inputs like ``5 minutes`` or ``10 min`` never silently parse as seconds.
    """
    text = raw_text.strip()
    if not text:
        return None, "invalid_int"

    digit_end = 0
    text_len = len(text)
    while digit_end < text_len and "0" <= text[digit_end] <= "9":
        digit_end += 1

    if digit_end == 0:
        return None, "invalid_int"

    raw_digits = text[:digit_end]
    tail = text[digit_end:].lstrip(" \t")
    if tail and tail.lower() not in _EXPLICIT_SECONDS_UNITS:
        return None, "unsupported_unit"

    stripped_digits = raw_digits.lstrip("0") or "0"
    if len(raw_digits) > _MAX_INT_DIGITS or len(stripped_digits) > _MAX_INT_DIGITS:
        return None, "int_out_of_range"

    try:
        return int(stripped_digits), ""
    except ValueError:
        return None, "int_out_of_range"


def validate_and_coerce_value(spec: SettingSpec, raw_value: Any) -> tuple[bool, Any, str]:
    """Validate and coerce ``raw_value`` for ``spec``. Returns ``(ok, value, error_code)``."""
    if not spec.is_writable:
        return False, None, "not_writable"

    vtype = spec.value_type
    if vtype == "bool":
        if isinstance(raw_value, bool):
            return True, raw_value, ""
        if isinstance(raw_value, str):
            norm = raw_value.strip().lower()
            if norm in _TRUE_STRINGS:
                return True, True, ""
            if norm in _FALSE_STRINGS:
                return True, False, ""
        return False, None, "invalid_bool"

    if vtype == "int":
        if isinstance(raw_value, bool):
            return False, None, "invalid_int"
        parsed: int | None = None
        if isinstance(raw_value, int):
            parsed = raw_value
        elif isinstance(raw_value, str):
            parsed, err = parse_strict_seconds(raw_value)
            if parsed is None:
                return False, None, err
        else:
            return False, None, "invalid_int"
        if spec.int_range is not None:
            lo, hi = spec.int_range
            if not (lo <= parsed <= hi):
                return False, None, "int_out_of_range"
        return True, parsed, ""

    if vtype == "enum":
        if not isinstance(raw_value, str):
            return False, None, "invalid_enum"
        norm = raw_value.strip().lower()
        if spec.key == "proactive.mode":
            mapped = _PROACTIVE_MODE_ALIASES.get(norm)
            if mapped in spec.enum_values:
                return True, mapped, ""
            return False, None, "invalid_enum"
        if norm in spec.enum_values:
            return True, norm, ""
        if spec.key == "independentAsrProviderPreference" and norm in ("whisper", "faster-whisper", "local"):
            return True, "faster_whisper", ""
        return False, None, "invalid_enum"

    if vtype == "locale":
        if not isinstance(raw_value, str):
            return False, None, "invalid_locale"
        cleaned = raw_value.strip()
        if not cleaned:
            return False, None, "invalid_locale"
        aliased = _LANGUAGE_ALIASES.get(cleaned.lower(), cleaned)
        if not is_supported_language_code(aliased):
            return False, None, "invalid_locale"
        return True, normalize_language_code(aliased, format="full"), ""

    if vtype == "str":
        if not isinstance(raw_value, str):
            return False, None, "invalid_string"
        cleaned = raw_value.strip()
        if not cleaned:
            return False, None, "empty_string"
        if spec.key == "user.rename":
            result = validate_character_name(cleaned, max_units=PROFILE_NAME_MAX_UNITS)
            if result.code:
                return False, None, f"invalid_profile_name:{result.code}"
        return True, cleaned, ""

    if vtype == "nullable_str":
        if raw_value is None:
            return True, None, ""
        if not isinstance(raw_value, str):
            return False, None, "invalid_string"
        cleaned = raw_value.strip()
        if cleaned.lower() in _CLEAR_PRESET_TOKENS:
            return True, None, ""
        return True, cleaned, ""

    if vtype == "dict":
        data = raw_value
        if isinstance(raw_value, str):
            text = raw_value.strip()
            if not text:
                return False, None, "invalid_profile_patch"
            try:
                data = json.loads(text)
            except (TypeError, ValueError):
                return False, None, "invalid_profile_patch"
        if not isinstance(data, dict) or not data:
            return False, None, "invalid_profile_patch"
        cleaned_patch: dict[str, str] = {}
        for k, v in data.items():
            if not isinstance(k, str):
                return False, None, "invalid_profile_field"
            field_name = k.strip()
            if not field_name or field_name in _USER_PROFILE_FORBIDDEN_FIELDS or field_name.startswith("_"):
                return False, None, "forbidden_profile_field"
            if v is None:
                cleaned_patch[field_name] = ""
                continue
            if not isinstance(v, (str, int, float)) or isinstance(v, bool):
                return False, None, "invalid_profile_value"
            val_str = str(v).strip()
            if len(val_str) > _MAX_PROFILE_FIELD_VALUE_CHARS:
                val_str = val_str[:_MAX_PROFILE_FIELD_VALUE_CHARS]
            cleaned_patch[field_name] = val_str
        if not cleaned_patch or len(cleaned_patch) > _MAX_PROFILE_PATCH_FIELDS:
            return False, None, "invalid_profile_patch"
        return True, cleaned_patch, ""

    return False, None, "unsupported_value_type"
