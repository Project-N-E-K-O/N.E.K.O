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

"""Memory work is worded for the character it is about, not for the selected one."""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.memory_server import browser_routes, habitual_phrase_loop, locale_state, post_turn, review, routes
from app.memory_server.task_registry import CharacterTaskKind, CharacterTaskRegistry
from config.prompts import prompts_memory
from config.prompts._gender import gender_variants, prompt_character, record_character_genders
from config.prompts.prompts_memory import CHAT_GAP_LONG_HINT, REFLECTION_PROMPT
from config.prompts.prompts_sys import _loc
from utils.llm_client import SystemMessage

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")

# Functions that pick a language without knowing whose memory it is.
NO_CHARACTER = {
    # The engine gets buckets of entries and no name. Its caller
    # (_run_scoped_refine_for_character) runs inside run_with_character_prompt_locale.
    ("memory/scoped_refine.py", "refine_pass"),
}


# ── every language pin names its character ──────────────────────────────────


def _is_call(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Call) and name in (getattr(node.func, "id", ""), getattr(node.func, "attr", ""))


def _calls(node: ast.AST, name: str) -> list[ast.Call]:
    return [call for call in ast.walk(node) if _is_call(call, name)]


def unpaired_language_pins(tree: ast.AST) -> list[tuple[str, int]]:
    """``(function, line)`` of each ``language_context(...)`` whose ``with`` names no character."""
    paired, found = set(), []
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            items = [item.context_expr for item in node.items]
            names = [call for item in items for call in _calls(item, "prompt_character")]
            if any(call.args and not isinstance(call.args[0], ast.Constant) for call in names):
                paired |= {id(call) for item in items for call in _calls(item, "language_context")}

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if _is_call(node, "language_context") and id(node) not in paired:
            found.append((function, node.lineno))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, "")
    return found


def test_every_language_pin_in_memory_code_names_its_character():
    pins, unpaired = 0, []
    for top in ("app/memory_server", "memory"):
        for path in (ROOT / top).rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            if "language_context" not in source:
                continue
            tree, name = ast.parse(source), path.relative_to(ROOT).as_posix()
            pins += len(_calls(tree, "language_context"))
            unpaired += [(name, *found) for found in unpaired_language_pins(tree)]
    assert pins > 20
    assert [found for found in unpaired if found[:2] not in NO_CHARACTER] == []
    # An exemption that is no longer needed has to go.
    assert {found[:2] for found in unpaired} == NO_CHARACTER


@pytest.mark.parametrize(("source", "ok"), [
    ("with language_context(x), prompt_character(name): pass", True),
    ("with language_context(x) if x else nullcontext(), prompt_character(name): pass", True),
    ("with utils.language_context(x), _gender.prompt_character(name), other(): pass", True),
    ("with language_context(x): pass", False),
    ("with language_context(x), prompt_character(None): pass", False),
    ("with prompt_character(name):\n    with language_context(x): pass", False),
    ("scope = language_context(x)\nwith scope, prompt_character(name): pass", False),
])
def test_unpaired_language_pins_are_reported(source, ok):
    assert (unpaired_language_pins(ast.parse(source)) == []) is ok


# ── a man and a woman worked for at the same time ───────────────────────────


@pytest.fixture(params=["Yui", "Ren", "someone new"])
def _selected(request, monkeypatch):
    """Whoever is selected, the job's own character decides."""
    record_character_genders({"Ren": "male", "Yui": "female"}, request.param)
    monkeypatch.setattr(locale_state, "get_character_prompt_locale", lambda name: "ru")


async def _hint(*_args, **_kwargs) -> str:
    await asyncio.sleep(0)
    text = await asyncio.to_thread(_loc, CHAT_GAP_LONG_HINT, "ru")
    return "male" if "не разговаривал с" in text else "female" if "не разговаривала с" in text else text


BOTH = ["male", "female", "male"]


@pytest.mark.asyncio
async def test_locale_runner_words_each_character(_selected):
    assert await asyncio.gather(*(
        locale_state.run_with_character_prompt_locale(name, _hint) for name in ("Ren", "Yui", "Ren")
    )) == BOTH


@pytest.mark.asyncio
@pytest.mark.parametrize("language", ["ru", None])
async def test_post_turn_work_words_each_character(_selected, monkeypatch, language):
    async def persisted(character_name, **_):
        return "ru"

    monkeypatch.setattr(post_turn, "_wait_for_signal_locale_persistence", persisted)
    job = post_turn._with_language_context(_hint)
    assert await asyncio.gather(*(job([], name, language=language) for name in ("Ren", "Yui", "Ren"))) == BOTH


@pytest.mark.asyncio
async def test_spawned_task_belongs_to_the_character_it_is_spawned_for(_selected):
    registry = CharacterTaskRegistry()
    with prompt_character("Yui"):
        for_ren = registry.spawn_for_character(CharacterTaskKind.CORRECTION, "Ren", _hint())
        for_yui = registry.spawn_for_character(CharacterTaskKind.CORRECTION, "Yui", _hint())
        spawned = [registry.spawn_for_character(
            CharacterTaskKind.POST_TURN, "Ren", _hint(), spawner=asyncio.create_task,
        )]
        assert await asyncio.gather(for_ren, for_yui, *spawned) == BOTH
        assert await _hint() == "female"


@pytest.mark.asyncio
async def test_background_summary_words_its_character(_selected, monkeypatch):
    seen = {}

    async def compress(character_name, *_args, **_kwargs):
        seen[character_name] = await _hint()

    monkeypatch.setattr(review, "_compress_backup_snapshot", compress)
    monkeypatch.setattr(review, "_next_queued_summary", lambda *_, **__: None)
    await asyncio.gather(*(
        asyncio.create_task(review._run_backup_compress(name, [], False)) for name in ("Ren", "Yui")
    ))
    assert seen == {"Ren": "male", "Yui": "female"}


@pytest.mark.asyncio
async def test_phrase_review_words_its_character(_selected, monkeypatch):
    # It takes its language as an argument, so no language pin leads to it.
    monkeypatch.setattr(habitual_phrase_loop, "_arefresh_claimed", _hint)
    assert await asyncio.gather(*(
        habitual_phrase_loop._arefresh_habitual_phrases_one(name, now=0.0) for name in ("Ren", "Yui")
    )) == ["male", "female"]


@pytest.mark.asyncio
@pytest.mark.parametrize("known", [{}, {"Ren": "female", "Yui": "male"}])
async def test_imprint_note_words_its_character_from_the_current_card(monkeypatch, known):
    """Also in a memory process that has read no card yet, or read it before the gender was changed."""
    async def read_cards():
        record_character_genders({"Ren": "male", "Yui": "female"}, "Yui")

    record_character_genders(known, "Yui")
    monkeypatch.setattr(routes.runtime, "_config_manager", SimpleNamespace(aget_character_data=read_cards))
    monkeypatch.setattr("memory.analytics.agenerate_imprint_note", _hint)
    request = browser_routes._BrowserImprintNoteRequest(language="ru")
    notes = await asyncio.gather(*(
        browser_routes.browser_generate_imprint_note(name, request) for name in ("Ren", "Yui")
    ))
    assert [note["note"] for note in notes] == ["male", "female"]


@pytest.mark.asyncio
async def test_session_context_words_the_named_character(_selected, monkeypatch):
    monkeypatch.setattr(routes, "_new_dialog", _hint)
    # The name in the path is normalized before the card is looked up.
    assert await asyncio.gather(*(routes.new_dialog(name) for name in (" Ren ", "Yui", "Ren"))) == BOTH


@pytest.mark.asyncio
async def test_recent_history_words_the_named_character(_selected, monkeypatch):
    """Served to a game before it starts; the theater line in it is worded for the card."""
    played = SystemMessage(content="...", metadata={
        "source": "theater_numeric_v2", "story_id": "s", "session_id": "1", "story_title": "Дождь",
    })
    mapping = {"human": "M", "system": "S"}
    monkeypatch.setattr(routes.runtime, "_config_manager", SimpleNamespace(
        aload_characters=AsyncMock(return_value={"猫娘": {"Ren": {}, "Yui": {}}}),
        aget_character_data=AsyncMock(side_effect=lambda: ("M", "", {}, {}, dict(mapping), {}, {}, {}, {})),
    ))
    monkeypatch.setattr(routes.runtime, "recent_history_manager", SimpleNamespace(
        aget_recent_history=AsyncMock(return_value=[played]),
    ))
    texts = await asyncio.gather(*(routes.get_recent_history(name, language="ru") for name in ("Ren", "Yui")))
    assert "Ren помнит, как разыгрывал с M" in texts[0]
    assert "Yui помнит, как разыгрывала с M" in texts[1]


# ── wording that must not follow the card ───────────────────────────────────


@pytest.mark.parametrize(("lang", "pronouns"), [
    ("zh", "\"我/你/他/她/对方/两人/双方\""), ("zh-TW", "「我/你/他/她/對方/兩人/雙方」"),
    ("en", "\"I / you / he / she / the other one / the two / both\""),
    ("ja", "「私／あなた／彼／彼女／相手／二人／お互い」"), ("ko", "\"나/너/그/그녀/상대/두 사람/서로\""),
    ("ru", "«я / ты / он / она / собеседник / оба / друг друга»"),
    ("es", "\"yo / tú / él / ella / la otra persona / los dos / ambos\""),
    ("pt", "\"eu / você / ele / ela / a outra pessoa / os dois / ambos\""),
])
def test_reflection_bans_both_pronouns_for_every_card(lang, pronouns):
    assert all(pronouns in prompt for prompt in gender_variants(REFLECTION_PROMPT[lang]))


@pytest.mark.parametrize("table", [
    # Rendered for all cards at once and stored on them.
    "PROFILE_RENAME_EVENT_TEXT",
    # About the neighbor's character.
    "FORGE_SCOPE_HINT",
    # Compiled at import into the patterns that find where the static part of a prompt ends.
    "INNER_THOUGHTS_HEADER", "INNER_THOUGHTS_DYNAMIC",
])
def test_table_reads_the_same_for_every_card(table):
    value = getattr(prompts_memory, table)
    assert set(LANGS) <= set(value)
    female, male = gender_variants(value)
    assert female is male is value
