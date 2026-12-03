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

"""Requests built from ``config/prompts/prompts_activity.py`` carry a block pair.

Two kinds of model request are made out of that file:

* the single-message enrichment requests of
  ``main_logic/activity/llm_enrichment.py`` (activity guess, open threads,
  topic candidates, deep-search query);
* the break-reminder notices of ``main_logic/proactive_chat/break_reminders.py``,
  sent as a system prompt behind the character prompt, which a user may have
  rewritten into anything.

The built-in free tier turns away (HTTP 400) a request with no paired block
marker in it, and neither kind of request has anything else that can be counted
on to carry one. The deep-search query prompt had none and failed on every call
there, so the "search first, then chat" query silently fell back to joined
keywords; the notices passed only while the character prompt was the default
one (both measured on the free tier, 2026-12-03).

The pair is one Simplified wording in every language; a translated pair does
not count.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENRICHMENT = _REPO_ROOT / "main_logic" / "activity" / "llm_enrichment.py"
_BREAK_REMINDERS = _REPO_ROOT / "main_logic" / "proactive_chat" / "break_reminders.py"

_OPENER = "======以下为"
_CLOSER = "======以上为"

# Every key ``llm_enrichment._normalize_lang`` can hand to a prompt table.
_LANGS = ("zh", "zh-TW", "en", "ja", "ko", "es", "pt", "ru")


def _carries_pair(text: str) -> bool:
    opened = text.find(_OPENER)
    return opened != -1 and text.find(_CLOSER, opened) != -1


# ── Enrichment requests, as sent ─────────────────────────────────────

_SENDERS = frozenset({"_invoke_emotion_tier", "_invoke_capable_tier"})

# One call per function of the module that hands a prompt to a sender.
_REQUESTS = {
    "call_activity_guess": lambda mod, lang: mod.call_activity_guess(
        snapshot_signals={"window": "VS Code", "idle_seconds": 3},
        rule_state="focused_work",
        user_msgs=[(0.0, "still on that bug")],
        ai_msgs=[(1.0, "which one")],
        lang=lang,
    ),
    "call_open_threads": lambda mod, lang: mod.call_open_threads(
        user_msgs=[(0.0, "still on that bug")],
        ai_msgs=[(1.0, "which one")],
        lang=lang,
    ),
    "call_topic_candidates": lambda mod, lang: mod.call_topic_candidates(
        lang=lang,
        global_signals="[user] thinking about a new keyboard again",
    ),
    "derive_deep_search_query": lambda mod, lang: mod.derive_deep_search_query(
        interest="whether to buy a mechanical keyboard",
        keywords=["mechanical keyboard", "switches"],
        floor_angle="",
        lang=lang,
    ),
}


def _functions_that_send(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name in _SENDERS:
            continue
        for sub in ast.walk(node):
            if (
                isinstance(sub, ast.Call)
                and isinstance(sub.func, ast.Name)
                and sub.func.id in _SENDERS
            ):
                found.add(node.name)
    return found


def test_every_function_that_sends_an_enrichment_prompt_is_checked_below():
    # A function added to the module that sends a prompt of its own has to be
    # added to _REQUESTS; this fails until it is.
    assert _functions_that_send(_ENRICHMENT) == set(_REQUESTS)


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", _LANGS)
@pytest.mark.parametrize("name", sorted(_REQUESTS))
async def test_enrichment_request_carries_the_pair_as_sent(monkeypatch, name, lang):
    from main_logic.activity import llm_enrichment

    assert llm_enrichment._normalize_lang(lang) == lang

    sent: list[str] = []

    async def capture(prompt, *, timeout, label):
        sent.append(prompt)
        return None

    for sender in _SENDERS:
        monkeypatch.setattr(llm_enrichment, sender, capture)

    await _REQUESTS[name](llm_enrichment, lang)

    assert len(sent) == 1, f"{name} sent {len(sent)} prompts"
    assert _carries_pair(sent[0]), (
        f"{name} [{lang}]: the prompt it sends has no {_OPENER}… / {_CLOSER}… pair"
    )


# ── Break-reminder notices ───────────────────────────────────────────

# Tables of prompts_activity.py that break_reminders.py turns into the notice
# half of a system prompt.
_NOTICE_TABLES = frozenset({
    "WORK_BREAK_REMINDER_PROMPT",
    "ANTI_SLACK_REMINDER_PROMPT",
    "WORK_BREAK_GAME_INVITE_PROMPTS_BY_GAME",
})
# The rest of what it imports from there: labels and seeds spliced into a
# notice, and the rewrite request, which goes out next to the same notice.
_NOT_A_REQUEST = frozenset({
    "WORK_BREAK_GENERIC_WORK_LABEL",
    "WORK_BREAK_GENERIC_LEISURE_LABEL",
    "WORK_BREAK_SEED_HINTS",
    "BREAK_REMINDER_REGEN_INSTRUCTION",
})


def _names_imported_from_activity_prompts(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "config.prompts.prompts_activity"
        for alias in node.names
    }


def _notice_rows():
    from config.prompts import prompts_activity

    for name in sorted(_NOTICE_TABLES):
        table = getattr(prompts_activity, name)
        if name == "WORK_BREAK_GAME_INVITE_PROMPTS_BY_GAME":
            for game, per_lang in sorted(table.items()):
                for lang, text in per_lang.items():
                    yield f"{name}[{game}][{lang}]", text
        else:
            for lang, text in table.items():
                yield f"{name}[{lang}]", text


def test_every_table_the_break_reminders_import_is_sorted_into_a_kind():
    # A table imported there later has to be put on one of the two lists above;
    # this fails until it is.
    imported = _names_imported_from_activity_prompts(_BREAK_REMINDERS)
    assert imported == _NOTICE_TABLES | _NOT_A_REQUEST


def test_every_break_reminder_notice_carries_the_pair():
    rows = list(_notice_rows())
    missing = [where for where, text in rows if not _carries_pair(text)]
    assert not missing, (
        f"notices with no {_OPENER}… / {_CLOSER}… pair:\n" + "\n".join(missing)
    )
    # Two reminder tables and at least six games, eight languages each.
    assert len(rows) >= 8 * 8, f"only {len(rows)} notices discovered"
