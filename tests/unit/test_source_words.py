"""The text check that lets whole-repository scans skip files must not hide a hit.

Every scan below reads a syntax tree, where adjacent literals are joined, escapes
decoded and names normalised. The samples spell the word in each of those ways.
"""
from __future__ import annotations

import ast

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


SPELLINGS = [_split, _split_over_lines, _escaped, _broken_line]


def _full_width(name: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in name)


@pytest.mark.parametrize("spell", SPELLINGS)
def test_a_string_is_found_however_it_is_spelled(spell):
    source = f"x = {spell('some_word.json')}\n"
    assert ast.parse(source).body[0].value.value == "some_word.json"
    assert "some_word.json" not in source
    assert may_name(source, "some_word.json")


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
