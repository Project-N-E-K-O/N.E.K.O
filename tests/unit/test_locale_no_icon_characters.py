"""Locale strings carry words, not icons.

Icons come from the shared registry (static/avatar/avatar-ui-icons.js, rules in
docs/design/ui-overhaul/00-design-language.md 2.11). A pictograph at either end
of a translation is an icon smuggled into text: it ignores the theme, looks
different on every system, and has to be edited in eight files at once. Put the
icon in the markup next to the text instead.

Arrows and signs in the middle of a sentence ("Settings -> Advanced", "angle x
power") are punctuation and are not checked.
"""

import json
import re
from pathlib import Path

import pytest

LOCALES = Path(__file__).resolve().parents[2] / "static" / "locales"
PICTOGRAPH = "[\u2190-\u21ff\u2300-\u23ff\u25a0-\u27bf\u2900-\u297f\u2b00-\u2bff\U0001f000-\U0001faff]"
AT_AN_END = re.compile(rf"^\s*{PICTOGRAPH}|{PICTOGRAPH}\ufe0f?\s*$")

# Not icons: developer console output, "Lv.3 (up arrow)", and the note she hums at the end of a line.
NOT_ICONS = ("console.", "agent.taskOutcome.leveledUp", "badminton.mood.happySuffix", "tutorial.yuiGuide.lines.")


def _strings(node, path=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from _strings(value, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _strings(value, f"{path}[{index}]")
    elif isinstance(node, str):
        yield path, node


@pytest.mark.parametrize("locale", sorted(path.stem for path in LOCALES.glob("*.json")))
def test_translations_do_not_start_or_end_with_an_icon_character(locale):
    data = json.loads((LOCALES / f"{locale}.json").read_text(encoding="utf-8"))
    found = [
        f"{path}: {text!r}"
        for path, text in _strings(data)
        if AT_AN_END.search(text) and not path.startswith(NOT_ICONS)
    ]
    assert not found, "icon characters inside translations:\n" + "\n".join(found)


def test_every_status_code_with_a_notice_mark_has_a_translation():
    # The mark in front of the status toast is picked by code (STATUS_KIND_BY_CODE). A code
    # that was renamed or dropped would silently fall back to the plain paw.
    bootstrap = (LOCALES.parent / "i18n-i18next.js").read_text(encoding="utf-8")
    table = bootstrap.split("const STATUS_KIND_BY_CODE = {", 1)[1].split("\n    };", 1)[0]
    codes = re.findall(r"'([A-Z0-9_]+)'", table)
    errors = json.loads((LOCALES / "en.json").read_text(encoding="utf-8"))["errors"]
    assert codes and len(codes) == len(set(codes))
    assert [code for code in codes if code not in errors] == []
