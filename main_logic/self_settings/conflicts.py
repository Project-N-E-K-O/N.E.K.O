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

"""Zero-LLM pre-write conflict checker (C1-C8) for self-settings mutations."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Mapping

from config.prompts.prompts_chara import is_default_prompt
from config.prompts.prompts_self_settings import (
    CONFLICT_CUSTOM_PROMPT_WITH_PRESET,
    CONFLICT_DRIFT,
    CONFLICT_INDEPENDENT_ASR_OFF,
    CONFLICT_PRIVACY_BLOCKS_VISION,
    CONFLICT_PROACTIVE_MAIN_SWITCH_OFF,
    CONFLICT_VOICE_INCOMPATIBLE,
    CONFLICT_VOICE_STARTING,
    RESULT_DENIED,
    RESULT_GUIDED,
    loc_self_settings,
    ui_location_label,
)
from main_logic.self_settings.registry import (
    PROACTIVE_PRESETS,
    PROACTIVE_WRITABLE_FIELDS,
    RiskTier,
    SettingSpec,
    value_matches,
)
from utils.config_manager import (
    get_reserved,
    strip_generated_persona_selection_prompt,
)
from utils.persona_presets import PERSONA_OVERRIDE_FIELDS


class ConflictSeverity(str, Enum):
    """How a detected conflict affects execution."""

    NOTICE = "notice"
    CONFIRM_CARD = "confirm_card"
    BLOCK = "block"


# Conflict codes shared with web and console frontends.
CONFLICT_PRIVACY_MODE_BLOCKS_VISION = "privacy_mode_blocks_vision"
CONFLICT_PROACTIVE_SWITCH_OFF = "proactive_master_switch_off"
CONFLICT_CUSTOM_PROMPT_PRESET = "custom_prompt_conflicts_with_preset"
CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING = "voice_incompatible_or_starting"
CONFLICT_INDEPENDENT_ASR_DISABLED = "independent_asr_disabled"
CONFLICT_GUIDED = "guided"
CONFLICT_DENIED = "denied"
CONFLICT_CONCURRENT_DRIFT = "concurrent_drift"


@dataclass(frozen=True)
class ConflictItem:
    """One conflict finding produced by ``ConflictChecker``."""

    code: str
    severity: ConflictSeverity
    ui_location_id: str | None
    summary_for_character: str

    def to_card_warning(self) -> dict[str, Any]:
        """Serialize into the compact card warning structure consumed by UIs."""
        return {
            "code": self.code,
            "ui_location_id": self.ui_location_id,
        }


@dataclass
class ConflictReport:
    """Aggregated conflict-check outcome for one proposed mutation."""

    items: list[ConflictItem] = field(default_factory=list)

    @property
    def blocks(self) -> list[ConflictItem]:
        return [item for item in self.items if item.severity == ConflictSeverity.BLOCK]

    @property
    def notices(self) -> list[ConflictItem]:
        return [item for item in self.items if item.severity == ConflictSeverity.NOTICE]

    @property
    def confirm_warnings(self) -> list[ConflictItem]:
        return [
            item
            for item in self.items
            if item.severity in (ConflictSeverity.NOTICE, ConflictSeverity.CONFIRM_CARD)
        ]

    @property
    def has_block(self) -> bool:
        return bool(self.blocks)

    @property
    def requires_confirm_card(self) -> bool:
        return any(item.severity == ConflictSeverity.CONFIRM_CARD for item in self.items)

    def card_warnings(self) -> list[dict[str, Any]]:
        """Warnings attached to ``question.detail.setting_change.conflict_warnings``."""
        return [item.to_card_warning() for item in self.confirm_warnings]

    def summary_notes(self) -> str:
        """Join character-facing notices for tool output or callback follow-up."""
        return " ".join(item.summary_for_character for item in self.items if item.summary_for_character)


def _has_custom_persona_conflict(character_payload: Mapping[str, Any] | None) -> bool:
    """Return True when applying a persona preset collides with custom prompt or profile fields."""
    if not isinstance(character_payload, Mapping):
        return False
    stored_prompt = get_reserved(
        dict(character_payload),
        "system_prompt",
        default=None,
        legacy_keys=("system_prompt",),
    )
    if isinstance(stored_prompt, str):
        cleaned = strip_generated_persona_selection_prompt(stored_prompt).strip()
        if cleaned and not is_default_prompt(cleaned):
            return True

    for field_name in PERSONA_OVERRIDE_FIELDS:
        raw_val = character_payload.get(field_name)
        if isinstance(raw_val, str) and raw_val.strip():
            return True
    return False


class ConflictChecker:
    """Evaluate C1-C8 configuration conflicts before writing or emitting a card."""

    def check(
        self,
        spec: SettingSpec,
        target_value: Any,
        *,
        lang: str = "zh",
        conversation_settings: Mapping[str, Any] | None = None,
        character_payload: Mapping[str, Any] | None = None,
        voice_valid: bool | None = None,
        voice_session_starting: bool = False,
    ) -> ConflictReport:
        """Run all applicable conflict rules and return a ``ConflictReport``."""
        items: list[ConflictItem] = []
        conv = dict(conversation_settings or {})

        # C6 / C7: Guided or denied boundaries always block.
        if spec.risk == RiskTier.DENIED:
            loc_id = spec.ui_location_id or "desktop_settings"
            items.append(
                ConflictItem(
                    code=CONFLICT_DENIED,
                    severity=ConflictSeverity.BLOCK,
                    ui_location_id=loc_id,
                    summary_for_character=loc_self_settings(RESULT_DENIED, lang).format(
                        location=ui_location_label(loc_id, lang),
                    ),
                )
            )
            return ConflictReport(items=items)

        if spec.risk == RiskTier.GUIDED:
            loc_id = spec.ui_location_id or "desktop_settings"
            items.append(
                ConflictItem(
                    code=CONFLICT_GUIDED,
                    severity=ConflictSeverity.BLOCK,
                    ui_location_id=loc_id,
                    summary_for_character=loc_self_settings(RESULT_GUIDED, lang).format(
                        location=ui_location_label(loc_id, lang),
                    ),
                )
            )
            return ConflictReport(items=items)

        # C1: Privacy mode blocks screen-based proactive chat (notice only; never flip privacy mode).
        privacy_mode_on = conv.get("proactiveVisionEnabled", True) is False
        enables_vision_chat = False
        if spec.key == "proactiveVisionChatEnabled" and target_value is True:
            enables_vision_chat = True
        elif spec.key == "proactive.mode" and isinstance(target_value, str):
            preset = PROACTIVE_PRESETS.get(target_value) or {}
            enables_vision_chat = preset.get("proactiveVisionChatEnabled") is True
        if privacy_mode_on and enables_vision_chat:
            items.append(
                ConflictItem(
                    code=CONFLICT_PRIVACY_MODE_BLOCKS_VISION,
                    severity=ConflictSeverity.NOTICE,
                    ui_location_id="privacy",
                    summary_for_character=loc_self_settings(
                        CONFLICT_PRIVACY_BLOCKS_VISION, lang
                    ).format(location=ui_location_label("privacy", lang)),
                )
            )

        # C2: Proactive main switch is off while user enables/tunes a proactive sub-item.
        # Notice only — never auto-enable proactiveChatEnabled.
        proactive_main_off = conv.get("proactiveChatEnabled", True) is False
        if (
            proactive_main_off
            and spec.key in PROACTIVE_WRITABLE_FIELDS
            and spec.key != "proactiveChatEnabled"
            and (target_value is True or (isinstance(target_value, int) and not isinstance(target_value, bool)))
        ):
            items.append(
                ConflictItem(
                    code=CONFLICT_PROACTIVE_SWITCH_OFF,
                    severity=ConflictSeverity.NOTICE,
                    ui_location_id=None,
                    summary_for_character=loc_self_settings(
                        CONFLICT_PROACTIVE_MAIN_SWITCH_OFF, lang
                    ),
                )
            )

        # C3: Custom system prompt or handwritten profile fields conflict with persona preset.
        if (
            spec.key == "character.persona_preset"
            and isinstance(target_value, str)
            and target_value.strip()
            and _has_custom_persona_conflict(character_payload)
        ):
            items.append(
                ConflictItem(
                    code=CONFLICT_CUSTOM_PROMPT_PRESET,
                    severity=ConflictSeverity.CONFIRM_CARD,
                    ui_location_id="character_editor",
                    summary_for_character=loc_self_settings(
                        CONFLICT_CUSTOM_PROMPT_WITH_PRESET, lang
                    ).format(location=ui_location_label("character_editor", lang)),
                )
            )

        # C4: Voice unavailable on current API route or voice session currently starting.
        if spec.key == "character.voice_id":
            if voice_session_starting:
                items.append(
                    ConflictItem(
                        code=CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING,
                        severity=ConflictSeverity.BLOCK,
                        ui_location_id=None,
                        summary_for_character=loc_self_settings(CONFLICT_VOICE_STARTING, lang),
                    )
                )
            elif voice_valid is False:
                items.append(
                    ConflictItem(
                        code=CONFLICT_VOICE_INCOMPATIBLE_OR_STARTING,
                        severity=ConflictSeverity.BLOCK,
                        ui_location_id="api_settings",
                        summary_for_character=loc_self_settings(
                            CONFLICT_VOICE_INCOMPATIBLE, lang
                        ).format(location=ui_location_label("api_settings", lang)),
                    )
                )

        # C5: Changing independent ASR engine preference while independent ASR is disabled.
        if (
            spec.key == "independentAsrProviderPreference"
            and conv.get("independentAsrEnabled", False) is False
        ):
            items.append(
                ConflictItem(
                    code=CONFLICT_INDEPENDENT_ASR_DISABLED,
                    severity=ConflictSeverity.NOTICE,
                    ui_location_id=None,
                    summary_for_character=loc_self_settings(
                        CONFLICT_INDEPENDENT_ASR_OFF, lang
                    ),
                )
            )

        return ConflictReport(items=items)

    def check_drift(
        self,
        *,
        expected_value: Any = None,
        current_value: Any = None,
        check_value: bool = False,
        expected_revision: int | None = None,
        current_revision: int | None = None,
        expected_hash: str | None = None,
        current_hash: str | None = None,
        lang: str = "zh",
    ) -> ConflictItem | None:
        """C8: Detect concurrent modification between proposal/commit and apply/rollback."""
        drifted = False
        if expected_revision is not None and current_revision is not None and expected_revision != current_revision:
            drifted = True
        if expected_hash is not None and current_hash is not None and expected_hash != current_hash:
            drifted = True
        if check_value and not value_matches(current_value, expected_value):
            drifted = True
        if not drifted:
            return None
        return ConflictItem(
            code=CONFLICT_CONCURRENT_DRIFT,
            severity=ConflictSeverity.BLOCK,
            ui_location_id=None,
            summary_for_character=loc_self_settings(CONFLICT_DRIFT, lang),
        )
