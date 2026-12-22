# -*- coding: utf-8 -*-
"""Phase 2's do-not-disturb and stick-to-the-material reminder is the last thing in the user turn.

Measured on four providers (2026-12-06): the same rules in the middle of the
system prompt were largely ignored; placed in the user turn right before the
"begin" marker they were followed. These tests pin the position (text and
screenshot rounds, every language) and that the user's name is filled in.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from config.prompts import prompts_proactive as P
from tests.unit.test_proactive_messenger_switch import (
    _CHARACTER_DATA,
    _build_service_harness,
    _invoke_proactive,
)

LANGUAGES = (
    ("zh-CN", "zh"),
    ("zh-TW", "zh-TW"),
    ("en", "en"),
    ("ja", "ja"),
    ("ko", "ko"),
    ("ru", "ru"),
    ("es", "es"),
    ("pt", "pt"),
)
MASTER = _CHARACTER_DATA[0]


def test_reminder_exists_for_every_begin_marker_language():
    assert set(P.PROACTIVE_PHASE2_BEGIN_REMINDER) == set(P.BEGIN_GENERATE)
    for lang, text in P.PROACTIVE_PHASE2_BEGIN_REMINDER.items():
        assert "[PASS]" in text, lang
        assert "{master}" in text, lang
        # no delimiter inside: the begin marker stays the only one
        assert "======" not in text, lang


def test_no_tools_reminder_exists_for_every_language():
    word = {"zh": "没有工具", "zh-TW": "沒有工具", "en": "No tools", "ja": "ツールを使えない", "ko": "도구를 쓸 수 없음",
            "ru": "инструментов нет", "es": "no hay herramientas", "pt": "não há ferramentas"}
    assert set(word) == set(P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER)
    for lang, text in P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER.items():
        assert word[lang] in text and "======" not in text, lang


def _user_text(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text")


@pytest.mark.asyncio
@pytest.mark.parametrize("screenshot", [False, True], ids=["text_round", "screenshot_round"])
@pytest.mark.parametrize(("user_language", "key"), LANGUAGES)
async def test_phase2_user_turn_ends_with_reminder_then_begin_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, user_language: str, key: str, screenshot: bool
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    kwargs = {}
    modes = None
    if screenshot:
        kwargs = dict(
            conversation_model_supports_vision=True,
            sources_override=(
                ["vision"],
                {"vision": {"window_title": "PhotoApp", "screenshot_b64": jpeg_b64}},
                False,
            ),
            fresh_screenshot_b64=jpeg_b64,
        )
        modes = ["vision"]
    harness = _build_service_harness(monkeypatch, tmp_path, agent_enabled=False, **kwargs)
    harness.mgr.user_language = user_language

    result = await _invoke_proactive(harness, enabled_modes=modes)

    assert result.body["action"] == "chat"
    assert len(harness.seen_legacy_messages) == 1
    system, human = harness.seen_legacy_messages[0]
    expected = (
        P.PROACTIVE_PHASE2_BEGIN_REMINDER[key].replace("{master}", MASTER)
        + "\n"
        + P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER[key]
        + "\n\n"
        + P.BEGIN_GENERATE[key]
    )
    text = _user_text(human)
    assert text.endswith(expected), (key, text[-200:])
    assert "{master}" not in text
    # the reminder lives in the user turn only, not duplicated into the system prompt
    assert P.PROACTIVE_PHASE2_BEGIN_REMINDER[key].replace("{master}", MASTER) not in str(system.content)


@pytest.mark.asyncio
async def test_messenger_round_is_not_told_it_has_no_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _build_service_harness(monkeypatch, tmp_path, agent_enabled=True)

    await _invoke_proactive(harness)

    prompt = next(c["json"]["prompt_text"] for c in harness.post_calls if "/proactive_turn" in str(c["url"]))
    assert prompt.endswith(
        P.PROACTIVE_PHASE2_BEGIN_REMINDER["en"].replace("{master}", MASTER) + "\n\n" + P.BEGIN_GENERATE["en"]
    )
    assert P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER["en"] not in prompt
