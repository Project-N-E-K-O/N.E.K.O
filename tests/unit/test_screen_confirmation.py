# Copyright 2025-2026 Project N.E.K.O. Team
# SPDX-License-Identifier: Apache-2.0
"""Screen capture confirmations are local, bounded, and specific to the operation."""

import json
from pathlib import Path

import pytest

from main_logic.screen_confirmation import question


@pytest.mark.parametrize("language", ["en", "ja", "ko", "zh-CN", "zh-TW", "ru", "pt", "es"])
def test_capture_questions_use_native_copy_and_visible_cancel_button(language):
    path = Path(__file__).resolve().parents[2] / "static" / "locales" / f"{language}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    labels = data["companionSession"]["intentConfirm"]
    questions = [
        question("overview", language, "Neko"),
        question("overview_region", language, "Neko"),
        question("window", language, "Neko", window_number=17),
    ]
    keys = ("screenOverview", "screenOverviewRegion", "screenWindow")
    assert questions == [labels[key].format(role="Neko", window_number=17) for key in keys]
    assert ["17" in text for text in questions] == [False, False, True]
    assert len(set(questions)) == 3
    for text in questions:
        assert text.count("Neko") == 1
        assert data["agent"]["ask"]["no"] in text
        assert 0 < len(text) <= 512
        assert "{" not in text and "}" not in text


@pytest.mark.parametrize("number", [None, True, 0, 81, 1.0, "window:synthetic-title"])
def test_window_requires_an_overview_position(number):
    assert not question("window", "en", "Neko", window_number=number)


def test_window_question_names_the_exact_list_entry():
    first = question("window", "en", "Neko", window_number=1)
    last = question("window", "en", "Neko", window_number=80)
    assert "#1" in first and last == first.replace("#1", "#80")
    assert not question("overview", "en", "Neko", window_number=1)


def test_role_name_is_literal_question_text():
    name = "青<b>溪</b> & {role} {{name}} {window_number}"
    text = question("overview_region", "zh-CN", name)
    assert text == question("overview_region", "zh-CN", "Neko").replace("Neko", name)
    assert text.count(name) == 1
    assert not question("overview_region", "zh-CN", " ")


def test_unrecognized_scope_cannot_fall_back_to_another_capture():
    with pytest.raises(ValueError) as exc:
        question("window:synthetic-title", "en", "Neko")
    assert "synthetic-title" not in str(exc.value)
