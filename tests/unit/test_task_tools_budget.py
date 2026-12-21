"""What a session pays on every request for having NekoPower switched on.

The opening sentence and the definitions of the three task tools ride on every
request of the main dialogue model. These tests hold their size: the Chinese
total to the limit the design set, the other languages to what they measure
today, and the opening sentence of a session without NekoPower to its own,
with and without the note that she cannot act on the computer.
A longer text has to raise a number here on purpose.
"""

from __future__ import annotations

import json

import pytest

from config.prompts._gender import gender_variants
from config.prompts.prompts_nekopower_enable import ENABLE_NEKOPOWER_TOOL_DESCRIPTION, ENABLE_NEKOPOWER_TOOL_NAME
from config.prompts.prompts_self_settings import (
    SELF_SETTINGS_TOOL_DESCRIPTION,
    SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION,
)
from config.prompts.prompts_sys import SESSION_INIT_NO_NEKOPOWER, SESSION_INIT_PROMPT, SESSION_INIT_PROMPT_AGENT
from config.prompts.prompts_task_tools import (
    ASK_TOOL_DESCRIPTION,
    ASK_TOOL_DISPATCH_HELD,
    ASK_TOOL_NAME,
    ASK_TOOL_NO_ANSWER_IN_TIME,
    ASK_TOOL_QUESTION_DESCRIPTION,
    ASK_TOOL_TARGET_DESCRIPTION,
    ASK_TOOL_UNREACHABLE,
    DISPATCH_TOOL_DESCRIPTION,
    DISPATCH_TOOL_NAME,
    DISPATCH_TOOL_TASK_DESCRIPTION,
    QUERY_TOOL_DESCRIPTION,
    QUERY_TOOL_ID_DESCRIPTION,
    QUERY_TOOL_NAME,
    QUERY_TOOL_QUESTION_DESCRIPTION,
    TASK_TOOL_EMPTY,
    TASK_TOOL_QUERY_UNREACHABLE,
    TASK_TOOL_UNREACHABLE,
)
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.tool_calling import ToolRegistry
from utils.tokenize import count_tokens

pytestmark = pytest.mark.unit

LANGUAGES = ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"]

# Opening sentence of a session with NekoPower on, plus the task tool definitions
# as they go out (compact JSON). For Chinese: the design's 221, raised to
# 236 on 2026-11-14 (dispatch description clause), and raised to 257 on
# 2026-11-30 when ``query_tasks`` gained the optional short ``id`` parameter
# (4-C Option B; measured 255 in Chinese, +19 over 236). Raised to 355 on
# 2026-12-05 when the owner had a third tool added, ``ask_task_agent``
# (#4479; measured 353 in Chinese, the new definition +98). The others are
# today's measure with two tokens to spare.
# The prefill and result-confirmation wording adds its measured delta to each ceiling;
# so does ``ask_task_agent`` on top of that (each language: its measured delta).
ON_LIMIT = {"zh": 390, "zh-TW": 425, "en": 380, "ja": 512, "ko": 437, "ru": 425, "es": 400, "pt": 402}
# Opening of a session without NekoPower, with the same foreground-prefill wording.
OFF_LIMIT = {"zh": 69, "zh-TW": 77, "en": 67, "ja": 106, "ko": 83, "ru": 82, "es": 74, "pt": 72}
# The same opening as it goes out with the master switch off, the default state:
# followed by SESSION_INIT_NO_NEKOPOWER, so she does not promise what no tool can do
# (#4147). Measured on 2026-11-26 after it was cut down (Chinese 120, the note +86;
# the first wording was +124), with two tokens to spare. Remeasured the same day when
# the owner had her suggest switching NekoPower on and name the built-in tool, and
# dropped the clause about task tools appearing later (Chinese still 120, the note +86).
# Since the owner gave her the enable_nekopower tool (2026-11-27) its definition rides
# along and is counted here too: Chinese 122 for the opening and note, 52 for the tool.
OFF_WITH_NOTE_LIMIT = {"zh": 211, "zh-TW": 241, "en": 223, "ja": 332, "ko": 272, "ru": 257, "es": 247, "pt": 241}
# Exact per-language ceilings for the always-on 2-param ``self_settings`` built-in tool
# (compact OpenAI chat JSON; v5.2 measured 91-110 tokens across all 8 languages, <= 115 delta).
SELF_SETTINGS_TOOL_LIMIT = {
    "zh": 106,
    "zh-TW": 112,
    "en": 93,
    "ja": 108,
    "ko": 110,
    "ru": 103,
    "es": 100,
    "pt": 99,
}


def _registered_tools(lang: str) -> list[dict]:
    """The three definitions exactly as the session registers and sends them."""
    manager = object.__new__(ToolCallingMixin)
    manager.user_language = lang
    manager.tool_registry = ToolRegistry()
    manager._is_agent_enabled = lambda: True
    assert manager._register_task_tools() is True
    tools = [manager.tool_registry.get(name) for name in (DISPATCH_TOOL_NAME, QUERY_TOOL_NAME, ASK_TOOL_NAME)]
    assert all(tool is not None for tool in tools)
    return [tool.to_openai_chat() for tool in tools]


def _opening_tokens(text: str) -> int:
    """Tokens of the longer of the two wordings a card's gender picks from."""
    return max(count_tokens(wording) for wording in gender_variants(text))


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@pytest.mark.parametrize("lang", LANGUAGES)
def test_opening_sentence_and_the_tool_definitions_stay_within_the_limit(lang):
    opening = _opening_tokens(SESSION_INIT_PROMPT_AGENT[lang])
    definitions = sum(count_tokens(_compact(tool)) for tool in _registered_tools(lang))

    assert opening + definitions <= ON_LIMIT[lang], (lang, opening, definitions)


def test_the_chinese_limit_is_the_one_the_design_set():
    assert ON_LIMIT["zh"] == 390


@pytest.mark.parametrize("lang", LANGUAGES)
def test_opening_sentence_without_nekopower_stays_within_its_limit(lang):
    assert _opening_tokens(SESSION_INIT_PROMPT[lang]) <= OFF_LIMIT[lang]


def _enable_tool_definition(lang: str) -> dict:
    """enable_nekopower as a session with the master switch off registers and sends it."""
    manager = object.__new__(ToolCallingMixin)
    manager.user_language = lang
    manager.tool_registry = ToolRegistry()
    manager.agent_flags = {"agent_enabled": False}
    manager._is_agent_enabled = lambda: False
    manager._register_task_tools()
    tool = manager.tool_registry.get(ENABLE_NEKOPOWER_TOOL_NAME)
    assert tool is not None
    return tool.to_openai_chat()


@pytest.mark.parametrize("lang", LANGUAGES)
def test_opening_with_the_master_switch_off_stays_within_its_limit(lang):
    opening = _opening_tokens(SESSION_INIT_PROMPT[lang] + SESSION_INIT_NO_NEKOPOWER[lang])
    definition = count_tokens(_compact(_enable_tool_definition(lang)))

    assert opening + definition <= OFF_WITH_NOTE_LIMIT[lang], (lang, opening, definition)


def _self_settings_tool_definition(lang: str) -> dict:
    """self_settings as a session registers and sends it (whether NekoPower is on or off)."""
    manager = object.__new__(ToolCallingMixin)
    manager.user_language = lang
    manager.tool_registry = ToolRegistry()
    manager._is_agent_enabled = lambda: False
    assert manager._register_self_settings_tool() is True
    tool = manager.tool_registry.get(manager._self_settings_tool_name())
    assert tool is not None
    return tool.to_openai_chat()


@pytest.mark.parametrize("lang", LANGUAGES)
def test_self_settings_tool_definition_stays_within_the_limit(lang):
    definition = _self_settings_tool_definition(lang)
    serialized = _compact(definition)
    params = definition["function"]["parameters"]

    assert set(params["properties"]) == {"action", "request"}
    assert params["required"] == ["action"]
    assert "master" not in serialized.lower(), (lang, serialized)
    assert SELF_SETTINGS_TOOL_LIMIT[lang] <= 115
    assert count_tokens(serialized) <= SELF_SETTINGS_TOOL_LIMIT[lang], (lang, count_tokens(serialized))


@pytest.mark.parametrize("lang", LANGUAGES)
def test_both_opening_sentences_end_with_the_same_sentence_about_speaking_first(lang):
    plain, agent = SESSION_INIT_PROMPT[lang], SESSION_INIT_PROMPT_AGENT[lang]
    # Both openings end in the same foreground-prefill wording.
    shared = 0
    while shared < min(len(plain), len(agent)) and plain[-1 - shared] == agent[-1 - shared]:
        shared += 1
    tail = plain[len(plain) - shared :]

    assert count_tokens(tail) >= 6, (lang, tail)
    # Neither names a capability, a plugin or a tool by name.
    for text in (plain, agent):
        assert DISPATCH_TOOL_NAME not in text and QUERY_TOOL_NAME not in text and ASK_TOOL_NAME not in text
        assert text.count("{name}") == 1


@pytest.mark.parametrize(
    "table",
    [
        SESSION_INIT_PROMPT,
        SESSION_INIT_PROMPT_AGENT,
        SESSION_INIT_NO_NEKOPOWER,
        ENABLE_NEKOPOWER_TOOL_DESCRIPTION,
        SELF_SETTINGS_TOOL_DESCRIPTION,
        SELF_SETTINGS_TOOL_REQUEST_DESCRIPTION,
        DISPATCH_TOOL_DESCRIPTION,
        DISPATCH_TOOL_TASK_DESCRIPTION,
        QUERY_TOOL_DESCRIPTION,
        QUERY_TOOL_QUESTION_DESCRIPTION,
        QUERY_TOOL_ID_DESCRIPTION,
        TASK_TOOL_UNREACHABLE,
        TASK_TOOL_QUERY_UNREACHABLE,
        TASK_TOOL_EMPTY,
        ASK_TOOL_DESCRIPTION,
        ASK_TOOL_TARGET_DESCRIPTION,
        ASK_TOOL_QUESTION_DESCRIPTION,
        ASK_TOOL_UNREACHABLE,
        ASK_TOOL_NO_ANSWER_IN_TIME,
        ASK_TOOL_DISPATCH_HELD,
    ],
)
def test_every_text_exists_in_all_eight_languages(table):
    assert set(table) == set(LANGUAGES)
    assert all(isinstance(text, str) and text.strip() for text in table.values())
    # A translation that was never written shows up as a copy of another row.
    assert len(set(table.values())) == len(LANGUAGES)


def test_dispatch_has_no_identifier_and_query_accepts_optional_id():
    dispatch, query, _ask = _registered_tools("en")

    assert dispatch["function"]["parameters"] == {
        "type": "object",
        "properties": {"task": {"type": "string", "description": DISPATCH_TOOL_TASK_DESCRIPTION["en"]}},
        "required": ["task"],
    }
    assert query["function"]["parameters"] == {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": QUERY_TOOL_QUESTION_DESCRIPTION["en"]},
            "id": {"type": "string", "description": QUERY_TOOL_ID_DESCRIPTION["en"]},
        },
    }
