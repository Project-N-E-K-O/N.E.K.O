"""Bookmark hints must provide examples that work in the local parser."""
import json
import re
from pathlib import Path

import pytest

from main_logic.role_runtime.work_note import _hint, parse


@pytest.mark.parametrize("locale", ["en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW"])
@pytest.mark.parametrize("key, expected", [("needNext", ["next"]), ("noClue", ["next", "compare"])])
def test_bookmark_examples_are_actionable(locale, key, expected):
    path = Path(__file__).parents[2] / "static" / "locales" / f"{locale}.json"
    prompt = json.loads(path.read_text(encoding="utf-8"))["workNote"][key]
    examples = re.findall(r"[“「«]([^”」»]+)[”」»]", prompt)
    assert len(examples) == len(expected)
    for example, kind in zip(examples, expected, strict=True):
        command = parse(f"/neko bookmark save {example}", working=True)
        assert command.op == "save"
        assert _hint(command.body)[0] == kind


@pytest.mark.parametrize("locale", ["en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW"])
def test_bookmark_confirmation_uses_localized_instructions(locale):
    from main_logic.role_runtime.work_note import _QUESTIONS

    path = Path(__file__).parents[2] / "static" / "locales" / f"{locale}.json"
    lines = json.loads(path.read_text(encoding="utf-8"))["workNote"]
    for key in (*_QUESTIONS.values(), "confirmReplace", "manual"):
        assert 0 < len(lines[key].strip()) <= 512
    assert "/neko bookmark save" in lines["invalid"]
    assert lines["confirmSave"] != lines["confirmReplace"]
