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

"""The activity section of the proactive prompt is written in the user's language."""

from __future__ import annotations

import pytest

from config.prompts import _gender
from config.prompts.prompts_activity import (
    ACTIVITY_PROPENSITY_DIRECTIVES,
    ACTIVITY_REASON_TEMPLATES,
    ACTIVITY_STATE_LABELS,
    ACTIVITY_STATE_SECTION_LABELS,
    ACTIVITY_TONE_HINTS,
    ACTIVITY_TONE_QUALITY_BARS,
    OS_DEGRADED_MARKER,
)
from main_logic.activity.snapshot import ActivitySnapshot, format_activity_state_section

_LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


def _snapshot(**overrides) -> ActivitySnapshot:
    values = dict(
        state="casual_browsing", state_age_seconds=120.0, previous_state=None,
        transitioned_recently=False, stale_returning=False, propensity="open", tone="witty",
        propensity_reasons=[("state_transitioning", {})], os_signals_available=False,
        activity_scores={"idle": 0.4}, activity_guess="…", open_threads=["…"],
    )
    return ActivitySnapshot(**{**values, **overrides})


@pytest.mark.parametrize("lang", _LANGS)
def test_every_part_is_in_the_language_asked_for(lang):
    lines = format_activity_state_section(_snapshot(), lang).split("\n")

    labels = ACTIVITY_STATE_SECTION_LABELS[lang]
    states = ACTIVITY_STATE_LABELS[lang]
    assert lines[0] == f"{labels['header']} {OS_DEGRADED_MARKER[lang]}"
    assert lines[1] == f"{states['casual_browsing']} → {ACTIVITY_PROPENSITY_DIRECTIVES[lang]['open']}"
    assert lines[2] == ACTIVITY_REASON_TEMPLATES[lang]["state_transitioning"]
    assert f"{labels['activity_scores_label']}: {states['idle']} 0.4" in lines
    assert f"{labels['tone_menu_label']}:" in lines
    assert [f"- {hint}" for hint in ACTIVITY_TONE_HINTS[lang]["witty"]] == lines[-5:-2]
    assert lines[-2:] == [ACTIVITY_TONE_QUALITY_BARS[lang]["witty"], labels["footer"]]


@pytest.mark.parametrize(("tag", "lang"), [
    ("", "zh"), ("zh-CN", "zh"), ("zh-Hant", "zh-TW"), ("es-MX", "es"), ("pt-BR", "pt"), ("fr", "en"),
])
def test_a_language_tag_picks_its_table(tag, lang):
    assert format_activity_state_section(_snapshot(), tag) == format_activity_state_section(_snapshot(), lang)


@pytest.mark.parametrize(("lang", "female", "male"), [
    ("es", "perspectiva de compañera de viaje", "perspectiva de compañero de viaje"),
    ("pt", "perspectiva de companheira de viagem", "perspectiva de companheiro de viagem"),
])
def test_tone_hints_follow_the_character_gender(monkeypatch, lang, female, male):
    monkeypatch.setattr(_gender, "_recorded", ({"Rin": "male", "Yuki": "female"}, "Yuki"))
    rendered = {}
    for name in ("Rin", "Yuki"):
        with _gender.prompt_character(name):
            rendered[name] = format_activity_state_section(_snapshot(tone="mellow"), lang)
    assert male in rendered["Rin"] and female not in rendered["Rin"]
    assert female in rendered["Yuki"] and male not in rendered["Yuki"]
