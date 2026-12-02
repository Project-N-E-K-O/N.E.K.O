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

"""Main-server self-settings engine (built-in tool, ask-user cards, sidecar, and ledger)."""

from main_logic.self_settings import cards, conflicts, ledger, parser, registry, service, sidecar
from main_logic.self_settings.cards import (
    CARD_SECONDS,
    TASK_ID_PREFIX,
    answer_card,
    card_frames_for,
    closed_frame,
    is_task_id,
    lanlan_of,
    parse_task_id,
    waiting_rows,
    withdraw_expired,
)
from main_logic.self_settings.conflicts import ConflictChecker, ConflictItem, ConflictReport, ConflictSeverity
from main_logic.self_settings.ledger import SelfSettingsLedger, get_default_ledger, set_default_ledger
from main_logic.self_settings.registry import (
    PROACTIVE_PRESETS,
    PROACTIVE_WRITABLE_FIELDS,
    RiskTier,
    SETTING_SPECS,
    SettingSpec,
    UI_LOCATIONS,
    USER_OWNED_FIELDS,
    WRITABLE_CONVERSATION_SETTING_KEYS,
    resolve_setting_spec,
)
from main_logic.self_settings.service import (
    TOOL_NAME,
    build_tool_definition,
    configure_host,
    execute_tool_call,
    rollback_change,
)
from main_logic.self_settings.sidecar import check_turn_sidecar, looks_like_self_settings_turn

__all__ = [
    "CARD_SECONDS",
    "ConflictChecker",
    "ConflictItem",
    "ConflictReport",
    "ConflictSeverity",
    "PROACTIVE_PRESETS",
    "PROACTIVE_WRITABLE_FIELDS",
    "RiskTier",
    "SETTING_SPECS",
    "SelfSettingsLedger",
    "SettingSpec",
    "TASK_ID_PREFIX",
    "TOOL_NAME",
    "UI_LOCATIONS",
    "USER_OWNED_FIELDS",
    "WRITABLE_CONVERSATION_SETTING_KEYS",
    "answer_card",
    "build_tool_definition",
    "card_frames_for",
    "cards",
    "check_turn_sidecar",
    "closed_frame",
    "configure_host",
    "conflicts",
    "execute_tool_call",
    "get_default_ledger",
    "is_task_id",
    "lanlan_of",
    "ledger",
    "looks_like_self_settings_turn",
    "parse_task_id",
    "parser",
    "registry",
    "resolve_setting_spec",
    "rollback_change",
    "service",
    "set_default_ledger",
    "sidecar",
    "waiting_rows",
    "withdraw_expired",
]
