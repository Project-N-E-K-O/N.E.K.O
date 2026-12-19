"""Bookmark hints must provide examples that work in the local parser."""
import json
from pathlib import Path

import pytest

from main_logic.role_runtime.work_note import _hint, parse


@pytest.mark.parametrize("locale", ["en", "es", "ja", "ko", "pt", "ru", "zh-CN", "zh-TW"])
@pytest.mark.parametrize("key", ["needNext", "noClue"])
def test_bookmark_examples_are_actionable(locale, key):
    path = Path(__file__).parents[2] / "static" / "locales" / f"{locale}.json"
    prompt = json.loads(path.read_text(encoding="utf-8"))["workNote"][key]
    examples = prompt.translate(str.maketrans("“”「」«»", '"' * 6)).split('"')[1::2]
    example, = examples
    command = parse(f"/neko bookmark save {example}", working=True)
    assert command.op == "save"
    assert _hint(command.body)[0] == "next"


@pytest.mark.parametrize("body", [
    "Run A passed, run B failed",
    "实验甲通过，乙失败。",
    "接下来继续看资料",
    "Next step by step",
    "下一步：\n这一行是别的内容",
    "下一步：写测试，Next: 大纲",
    "备注：下一步：这是引用",
])
def test_only_a_single_explicit_field_can_supply_a_clue(body):
    assert _hint(body) == ("noClue", "")


@pytest.mark.parametrize("body, value", [
    ("过程略。下一步：重跑 t.py。", "重跑 t.py"),
    ("备注； NEXT STEP : Compare  A, B", "Compare  A, B"),
    ("下一步：核对图表！仅供原文回看", "核对图表！"),
    ("A failed\nnext: Reopen D:/work/Foo.py:8", "Reopen D:/work/Foo.py:8"),
    ("下一步：核对 3.14，备注：另一个字段", "核对 3.14"),
])
def test_explicit_field_preserves_literal_value_only(body, value):
    assert _hint(body) == ("next", value)
