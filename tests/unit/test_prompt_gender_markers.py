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

"""Gender spans in prompt sources are well formed, always resolved, and never in data.

A span is ``⟦female wording|male wording⟧``; ``config/prompts/_gender.py`` says
when to write one. These checks read the sources, so a new span is covered
without touching this file. A table read by a new helper is accepted as long as
the helper hands it to ``_loc`` / ``gendered`` / ``gender_variants``.
"""

from __future__ import annotations

import ast
import json
import re
from functools import lru_cache
from pathlib import Path

import pytest

from config.prompts import prompts_sys
from config.prompts._gender import gender_variants, gendered
from config.prompts.prompts_chara import detect_default_prompt_info, get_character_prompt, is_default_prompt

ROOT = Path(__file__).resolve().parents[2]
LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
SOURCES = [
    *sorted((ROOT / "config" / "prompts").glob("prompts_*.py")),
    ROOT / "utils" / "persona_presets.py",
    ROOT / "utils" / "legacy_persona_presets.py",
]
SPAN = re.compile("⟦([^⟦⟧|\n]*)\\|([^⟦⟧|\n]*)⟧")
SLOT = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}|%[sd]")

RESOLVERS = {"_loc", "gendered", "gender_variants"}
# Functions that put a prompt together from several marked pieces and resolve the
# whole of it before returning.
WHOLE_PROMPT_BUILDERS = {
    ("prompts_chara.py", "_build_character_prompt"),
    ("prompts_persona_v2.py", "_assemble_v2_prompt"),
    ("prompts_persona_v2.py", "build_default_base_prompt_v2"),
    ("prompts_persona_v2.py", "build_persona_prompt_v2"),
    ("persona_presets.py", "_build_persona_prompt"),
    ("persona_presets.py", "list_persona_presets"),
    ("persona_presets.py", "get_persona_preset"),
    ("persona_presets.py", "persona_override_for_gender"),
    ("legacy_persona_presets.py", "_build_persona_prompt"),
}
# Tables that are matched against text instead of being shown to a model.
DATA_TABLES = {
    "prompts_directives.py": ("_SEMANTICALLY_EMPTY_TERMS_BY_LOCALE", "_ZH_CUE_FIXED", "_ZH_TW_CUE_FIXED"),
    "prompts_emotion.py": ("EMOTION_KEYWORDS_BY_LANG",),
    "prompts_habitual.py": ("HABITUAL_PHRASE_FUNCTION_WORDS", "HABITUAL_PHRASE_FUNCTION_CHARACTERS"),
    "prompts_proactive.py": ("MINI_GAME_INVITE_KEYWORDS",),
    "prompts_self_settings.py": (
        "SELF_SETTINGS_TURN_CHECK_CUES",
        "SELF_SETTINGS_TURN_CHECK_STRICT_CUES",
        "SELF_SETTINGS_EXTERNAL_SUBJECT_CUES",
    ),
    "prompts_soccer.py": (
        "SOCCER_ANGER_CONTEXT_KEYWORDS", "SOCCER_ANGER_CAP_WEAK_KEYWORDS", "SOCCER_ANGER_CAP_STRONG_KEYWORDS",
    ),
    "prompts_toolkit.py": ("TOOLKIT_TURN_CHECK_CUES",),
    "prompts_visit.py": ("VISIT_FORBIDDEN_TERMS",),
}
# Lines and openings that read the same for every card.
FIXED_TEXT = (
    "- System Info: The system periodically sends",
    "automation assessment agent",
    "你是一个情感分析专家。",
    "你是一个图像描述助手, ",
)


def _marked(text: str) -> bool:
    return "⟦" in text or "⟧" in text


@lru_cache(maxsize=None)
def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _strings(tree: ast.AST) -> list[tuple[int, str]]:
    return [
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _calls(node: ast.AST) -> set[str]:
    return {
        call.func.id if isinstance(call.func, ast.Name) else getattr(call.func, "attr", "")
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
    }


def span_problems(text: str) -> list[str]:
    """Everything wrong with the spans of one string."""
    if not _marked(text):
        return []
    problems = []
    if _marked(SPAN.sub("", text)):
        problems.append("unpaired, nested, multi-line, or not exactly one bar")
    for female, male in SPAN.findall(text):
        if female == male:
            problems.append(f"both sides are {female!r}")
        if sorted(SLOT.findall(female)) != sorted(SLOT.findall(male)):
            problems.append(f"different slots: {female!r} / {male!r}")
    for line in text.splitlines():
        if _marked(line) and ("======" in line or any(fixed in line for fixed in FIXED_TEXT)):
            problems.append(f"span in a fixed line: {line[:60]!r}")
    return problems


def test_spans_are_well_formed_and_stay_out_of_fixed_lines():
    found, problems = 0, []
    for path in SOURCES:
        for line, text in _strings(_tree(path)):
            found += len(SPAN.findall(text))
            problems += [f"{path.name}:{line}: {problem}" for problem in span_problems(text)]
    assert not problems, "\n".join(problems)
    assert found > 300


@pytest.mark.parametrize("text", [
    "⟦she|he is here", "she|he⟧", "⟦she⟧", "⟦a|b|c⟧", "⟦a|⟦b|c⟧⟧", "⟦a\n|b⟧", "⟦he|he⟧",
    "⟦{name}|he⟧", "⟦%s|he⟧", "======⟦她|他⟧的资料======",
    "- System Info: The system periodically sends ⟦her|him⟧ notes.",
])
def test_span_problems_are_reported(text):
    assert span_problems(text)


def test_fixed_text_is_still_there():
    everything = "\n".join(text for path in SOURCES for _, text in _strings(_tree(path)))
    assert [fixed for fixed in FIXED_TEXT if fixed not in everything] == []


def _assigned_names(node: ast.AST) -> set[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _marked_names(tree: ast.Module) -> set[str]:
    """Module-level names that hold a span, directly or by being built from another such name."""
    assignments = [
        node for node in tree.body
        # A value built through a resolver is plain text already.
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and not _calls(node.value) & RESOLVERS
    ]
    names: set[str] = set()
    while True:
        more = {
            target.id for node in assignments
            if any(_marked(text) for _, text in _strings(node.value))
            or any(isinstance(item, ast.Name) and item.id in names for item in ast.walk(node.value))
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        if more <= names:
            return names
        names |= more


@pytest.mark.parametrize(("source", "names"), [
    ("A = '⟦she|he⟧'\nB = {'en': A}\nC = 'x' + A\nD = B", {"A", "B", "C", "D"}),
    ("A = '⟦she|he⟧'\nB = gendered(A)\nC = 'x'", {"A"}),
])
def test_a_table_built_from_marked_text_counts_as_marked(source, names):
    assert _marked_names(ast.parse(source)) == names


def _resolving_functions() -> set[str]:
    """Names of the helpers that pass their own first argument on to a resolver."""
    known = set(RESOLVERS)
    functions = [
        node for path in SOURCES for node in _tree(path).body
        if isinstance(node, ast.FunctionDef) and node.args.args
    ]
    while True:
        more = {
            function.name for function in functions
            for call in ast.walk(function)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id in known | {"_base_loc"}
            and call.args and isinstance(call.args[0], ast.Name) and call.args[0].id == function.args.args[0].arg
        }
        if more <= known:
            return known
        known |= more


def _picks_table(node: ast.AST, tables: set[str]) -> bool:
    """``TABLE``, ``TABLE[key]`` or ``TABLE if x else OTHER``."""
    if isinstance(node, ast.IfExp):
        return _picks_table(node.body, tables) or _picks_table(node.orelse, tables)
    if isinstance(node, ast.Subscript):
        return _picks_table(node.value, tables)
    return isinstance(node, ast.Name) and node.id in tables


def _key_containers(node: ast.AST) -> list[ast.AST]:
    """``TABLE`` where only its keys are read: ``key in TABLE``, ``TABLE.keys()``."""
    if isinstance(node, ast.Compare):
        pairs = zip(node.ops, node.comparators)
        return [item for op, item in pairs if isinstance(op, (ast.In, ast.NotIn)) and isinstance(item, ast.Name)]
    if isinstance(node, ast.Attribute) and node.attr == "keys" and isinstance(node.value, ast.Name):
        return [node.value]
    return []


def _local_tables(function: ast.AST, tables: set[str]) -> set[str]:
    """Names in ``function`` that stand for one of ``tables``, or for a name that does."""
    names = set(tables)
    while True:
        more = {
            name for node in ast.walk(function)
            if isinstance(node, ast.Assign) and _picks_table(node.value, names) for name in _assigned_names(node)
        }
        if more <= names:
            return names
        names |= more


def unresolved_reads(
    tree: ast.Module, filename: str, names: set[str], resolvers: set[str], own: set[str] = frozenset(),
) -> list[str]:
    """Reads of a marked table that no resolver call encloses, and cached functions that read one.

    ``own`` are the marked tables this file defines; other files reach ``names`` by importing them.
    A cached function may keep both wordings, never the one of whoever called first.
    """
    problems = []
    local = own | {
        alias.asname or alias.name
        for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        for alias in node.names if alias.name in names
    }

    def visit(node: ast.AST, function: str, resolved: bool, cached: bool, local: set[str]) -> None:
        if not function and _assigned_names(node) & own:
            return  # one marked table put together from others; reads of it are checked
        if isinstance(node, ast.Assign) and function and not cached and _picks_table(node.value, local):
            return  # likewise: from here on the local name is checked in its place
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = function or node.name
            local = _local_tables(node, local)
            cached = cached or any("cache" in ast.unparse(item).lower() for item in node.decorator_list)
        if isinstance(node, ast.Call):
            callee = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            resolved = resolved or callee in resolvers
            cached = cached and callee != "gender_variants"
        name = getattr(node, "id", None) or getattr(node, "attr", None)
        if name in (local if isinstance(node, ast.Name) else names) and not isinstance(node.ctx, ast.Store):
            if cached:
                problems.append(f"{filename}:{node.lineno}: cached function reads {name}")
            elif not resolved and (filename, function) not in WHOLE_PROMPT_BUILDERS:
                problems.append(f"{filename}:{node.lineno}: {name} read without a resolver")
        keys = _key_containers(node)
        for child in ast.iter_child_nodes(node):
            if child not in keys:
                visit(child, function, resolved, cached, local)

    visit(tree, "", False, False, local)
    return problems


def test_marked_text_is_read_through_a_resolver():
    resolvers = _resolving_functions()
    own = {path: _marked_names(_tree(path)) for path in SOURCES}
    names = set().union(*own.values())
    mentions = re.compile("|".join(map(re.escape, sorted(names))))
    assert {"BLOCK_A_V2", "PERSONA_V2_BODIES", "_PRESETS", "_PERSONA_L10N"} <= names
    problems = []
    for top in ("app", "config", "main_logic", "main_routers", "memory", "nekopower", "services", "utils"):
        for path in (ROOT / top).rglob("*.py"):
            if mentions.search(path.read_text(encoding="utf-8")):
                problems += unresolved_reads(_tree(path), path.name, names, resolvers, own.get(path, set()))
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(("source", "ok"), [
    ("def f(lang): return _loc(TABLE, lang)", True),
    ("def f(lang): return _loc(TABLE['x'], lang).format(name=1)", True),
    ("def f(lang): return prompts.TABLE[lang]", False),
    ("def f(lang): return TABLE.get(lang)", False),
    ("from config.prompts.prompts_x import TABLE\ndef f(lang): return TABLE[lang]", False),
    ("@lru_cache\ndef f(lang): return _loc(TABLE, lang)", False),
    ("@functools.cache\ndef f(): return gendered(TABLE)", False),
    ("@cache\ndef f(): return max(map(len, gender_variants(TABLE)))", True),
    ("ALL = {'x': TABLE}\ndef f(lang): return _loc(ALL['x'], lang)", True),
    ("ALL = {'x': TABLE}\ndef f(lang): return ALL['x'][lang]", False),
    ("def f(side, lang):\n    table = TABLE if side else OTHER\n    return _loc(table, lang)", True),
    ("def f(side, lang):\n    table = TABLE if side else OTHER\n    return table[lang]", False),
    ("def f(lang):\n    text = TABLE[lang]\n    return text.format(name=1)", False),
    ("@cache\ndef f(lang):\n    table = TABLE['x']\n    return _loc(table, lang)", False),
    ("def f(lang):\n    table = TABLE\n    text = table[lang]\n    return text", False),
    ("def f(key): return key in TABLE or list(TABLE.keys())", True),
    ("def f(lang, allowed): return TABLE[lang] in allowed", False),
    ("def f(lang): return TABLE.get(lang) in TABLE", False),
    ("def f(lang): return 'she' in TABLE[lang]", False),
])
def test_unresolved_reads_are_reported(source, ok):
    tree = ast.parse('TABLE = {"en": "⟦she|he⟧"}\n' + source)
    own = _marked_names(tree)
    assert (unresolved_reads(tree, "x.py", own, RESOLVERS, own) == []) is ok


def test_matching_data_carries_no_span():
    problems = []
    for path in SOURCES:
        tables = DATA_TABLES.get(path.name, ())
        assigned = {
            target.id: node.value
            for node in _tree(path).body if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        assert set(tables) <= set(assigned), path.name
        data = [assigned[name] for name in tables]
        for node in ast.walk(_tree(path)):
            if isinstance(node, ast.Set):
                data.append(node)
            elif isinstance(node, ast.Call) and not _calls(node) & RESOLVERS:
                if ast.unparse(node.func) in ("set", "frozenset", "re.compile"):
                    data.append(node)
        if path.name == "prompts_nekopower_brain.py":
            data.append(_tree(path))
        problems += [
            f"{path.name}:{line}: {text[:60]!r}"
            for node in data for line, text in _strings(node) if _marked(text)
        ]
    assert not problems, "\n".join(problems)


def test_gendered_picks_one_side_and_leaves_plain_values_alone():
    table = {"en": ["⟦She|He⟧ waits for {MASTER_NAME}.", "plain"], "n": 3}
    assert gendered(table, "male") == {"en": ["He waits for {MASTER_NAME}.", "plain"], "n": 3}
    assert gendered(table, "female") == gendered(table, "") == {"en": ["She waits for {MASTER_NAME}.", "plain"], "n": 3}
    assert gender_variants(("⟦a|o⟧ personagem",)) == (("a personagem",), ("o personagem",))
    plain = {"zh": "你好"}
    assert gendered(plain, "male") is plain


def test_loc_returns_the_stored_object_when_nothing_is_marked():
    for name, table in vars(prompts_sys).items():
        if isinstance(table, dict) and set(LANGS) <= set(table):
            for lang in LANGS:
                if gendered(table[lang], "male") == table[lang]:
                    assert prompts_sys._loc(table, lang) is table[lang], f"{name}[{lang}]"


# The defaults users have stored today. Never regenerate this file: an old card is
# recognized as uncustomized only while every one of them still is.
STORED_DEFAULTS = json.loads(
    (Path(__file__).parent / "fixtures" / "default_character_prompts.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("version", ["v1", "v2"])
@pytest.mark.parametrize("lang", LANGS)
def test_default_prompts_of_both_genders_are_recognized(lang, version):
    male = get_character_prompt(lang, version, "male")
    assert male != get_character_prompt(lang, version) == get_character_prompt(lang, version, "")
    for prompt in (STORED_DEFAULTS[version][lang], get_character_prompt(lang, version), male):
        assert is_default_prompt(prompt)
        assert detect_default_prompt_info(prompt) == (version, lang)


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_english_default_differs_only_in_pronouns(version):
    female, male = (re.findall(r"\w+|\W", get_character_prompt("en", version, kind)) for kind in ("female", "male"))
    assert len(female) == len(male)
    changed = {pair for pair in zip(female, male) if pair[0] != pair[1]}
    allowed = {("she", "he"), ("her", "his"), ("Her", "His"), ("herself", "himself"), ("catgirl", "neko")}
    assert changed <= allowed
    assert ("she", "he") in changed
