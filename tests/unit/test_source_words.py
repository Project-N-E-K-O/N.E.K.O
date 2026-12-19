"""The text check that lets whole-repository scans skip files must not hide a hit.

Every scan below reads a syntax tree, where adjacent literals are joined, escapes
decoded and names normalised. The samples spell the word in each of those ways.
"""
from __future__ import annotations

import ast
import re
import unicodedata
from pathlib import Path

import pytest

from scripts import check_core_contracts, check_llm_budget, check_no_temperature, check_no_tkinter
from scripts.source_words import may_name, spelled_out
from tests.unit.nekopower.test_space_package_contracts import _harvest_file_patch_targets
from tests.unit.test_cold_store_guard import _reads_full_cold_rows
from tests.unit.test_core_config_update_lock import _core_config_writes
from tests.unit.test_no_address_provider_inference import find_address_checks
from tests.unit.test_recall_render_token_budget import _files_with_url_literal
from tests.unit.test_shared_experience_guards import _imports_experiences


def _split(word: str) -> str:
    return f"'{word[:4]}' '{word[4:]}'"


def _split_over_lines(word: str) -> str:
    return f"('{word[:4]}'  # don't stop here\n    '' \\\n    r\"{word[4:]}\")"


def _escaped(word: str) -> str:
    return f"'\\x{ord(word[0]):02x}\\u{ord(word[1]):04x}\\{ord(word[2]):03o}{word[3:]}'"


def _broken_line(word: str) -> str:
    return f"'{word[:4]}\\\n{word[4:]}'"


def _in_single_characters(word: str) -> str:
    return " ".join(f'"{c}"' for c in word)


def _in_short_pieces(word: str) -> str:
    # Two letters, r and u among them, so that no piece passes for a prefix of the next.
    return "(" + "\n".join(f"'{word[i:i + 2]}'  # \"" for i in range(0, len(word), 2)) + "\n)"


SPELLINGS = [_split, _split_over_lines, _escaped, _broken_line, _in_single_characters, _in_short_pieces]


def _full_width(name: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in name)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_a_string_is_found_however_it_is_spelled(spell):
    source = f"x = {spell('some_word.json')}\n"
    assert ast.parse(source).body[0].value.value == "some_word.json"
    assert "some_word.json" not in source
    assert may_name(source, "some_word.json")


def test_every_word_of_a_syntax_tree_is_in_the_text():
    """What the scans rely on, against the parser itself and real files."""
    root = Path(__file__).resolve().parents[2]
    files = [*(root / "scripts").glob("check_*.py"), *(root / "tests" / "unit").glob("test_check_*.py"), Path(__file__)]
    assert len(files) > 30
    for path in files:
        source = path.read_text(encoding="utf-8-sig")
        text = spelled_out(source)
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for word in re.findall(r"[\w./-]+", node.value):
                    assert word in text, f"{path.name}:{node.lineno}: {word!r}"


@pytest.mark.parametrize(
    "source",
    [
        "x = 'some_' 'word\u0323'\n",  # NFKC would compose the d and the dot below into one letter
        "x = f\"{g('some_' 'word')}\"\n",
        "x = f\"# {g('some_' 'word')}\"\n",
        "x = f\"it's {a} {{ {g('some_' 'word')}\"\n",
        "x = f\"\"\"# {f'it {g(\"some_\" \"word\")}'}\"\"\"\n",
        "x = \"\"\"some_\"\"\" 'word'\n",
        "x = '' 'some_' '' \"word\" ''\n",
        "x = '#' + 'some_' 'word'\n",
        "# it's\nx = 'some_' 'word'\n",
    ],
)
def test_a_string_is_found_beside_what_could_throw_the_text_off(source):
    ast.parse(source)
    assert may_name(source, "some_word")


def test_a_string_is_not_normalised_before_it_is_searched():
    source = "url = '/query_me' 'mory\u0301'\n"
    value = ast.parse(source).body[0].value.value
    assert "/query_memory" in value
    assert "/query_memory" not in unicodedata.normalize("NFKC", value)
    assert _files_with_url_literal({"client.py": source}, "/query_memory") == {"client.py"}


def test_a_normalised_name_is_found_between_quotes_and_comment_signs():
    source = f"x = '#' + client.{_full_width('ainvoke')}(m) + '\\n'\n"
    ast.parse(source)
    assert may_name(source, "ainvoke")


def test_a_normalised_name_is_found():
    source = f"import {_full_width('tkinter')}\n"
    assert ast.parse(source).body[0].names[0].name == "tkinter"
    assert may_name(source, "tkinter")


def test_a_file_without_the_word_is_ruled_out():
    source = "import os\nx = ['tk', 'inter']\ny = 'tk' + 'inter'\nz = '\\N{BULLET}\\ud800'\n"
    assert not may_name(source, "tkinter")
    assert spelled_out("plain = 1\n") == "plain = 1\n"


@pytest.mark.parametrize("spell", SPELLINGS)
def test_test_tree_scans_see_the_spelled_word(spell, tmp_path):
    assert _core_config_writes(f"cm.save_json_config({spell('core_config.json')}, data)\n") == [1]
    assert find_address_checks(f"ok = host == {spell('anthropic.com')}\n")
    assert find_address_checks(f"HOST = {spell('anthropic.com')}\nok = host == HOST\n")
    assert _files_with_url_literal({"client.py": f"url = {spell('/query_memory')}\n"}, "/query_memory") == {"client.py"}

    target = spell("nekopower.host.space.MISSING")
    path = tmp_path / "test_sample.py"
    path.write_text(f"def test_x(monkeypatch):\n    monkeypatch.setattr({target}, None)\n", encoding="utf-8")
    assert _harvest_file_patch_targets(path)[0] == {"MISSING"}


def test_import_scans_see_a_normalised_module_name():
    assert _reads_full_cold_rows(f"from memory.{_full_width('cold')}_{_full_width('store')} import read_full\n")
    assert _imports_experiences(f"import memory.{_full_width('experiences')}\n")


@pytest.mark.parametrize("spell", SPELLINGS)
def test_check_scripts_see_the_spelled_word(spell, tmp_path, capsys):
    (tmp_path / "test_patch.py").write_text(
        f"def test_x(monkeypatch):\n    monkeypatch.setattr({spell('main_logic.core.MISSING')}, None)\n", encoding="utf-8")
    assert "MISSING" in check_core_contracts.collect_patch_targets(tmp_path)

    sample = tmp_path / "request.py"
    sample.write_text(f"payload = {{{spell(check_no_temperature.FIELD)}: 0.7}}\n", encoding="utf-8")
    assert check_no_temperature.main([str(sample)]) == 1


def test_a_file_in_another_encoding_is_read_as_python_reads_it(tmp_path):
    source = (
        "# coding: gbk\n"
        f"from main_logic import {_full_width('core')} as c\n"
        "def test_x(monkeypatch):\n    monkeypatch.setattr(c, 'MISSING', None)\n"
    )
    (tmp_path / "test_patch.py").write_bytes(source.encode("gbk"))
    (tmp_path / "test_broken.py").write_bytes(b"# coding: no-such-codec\n")
    (tmp_path / "test_no_text.py").write_bytes(b"# coding: base64_codec\nx = 1\n")
    assert "MISSING" in check_core_contracts.collect_patch_targets(tmp_path)


def test_check_scripts_see_normalised_names(tmp_path, capsys):
    gui = tmp_path / "gui.py"
    gui.write_text(f"import {_full_width('tkinter')}\n", encoding="utf-8")
    assert check_no_tkinter.main([str(gui)]) == 1
    call = tmp_path / "call.py"
    call.write_text(f"async def f(client, messages):\n    return await client.{_full_width('ainvoke')}(messages)\n", encoding="utf-8")
    assert check_llm_budget.main([str(call)]) == 1
    field = tmp_path / "field.py"
    field.write_text(f"make({_full_width(check_no_temperature.FIELD)}=0.7)\n", encoding="utf-8")
    assert check_no_temperature.main([str(field)]) == 1
