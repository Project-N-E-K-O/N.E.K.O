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

"""Break reminders carry no tools: the model is told so, and a tool call written as text is never spoken."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config.prompts import prompts_proactive as P
from main_logic.proactive_chat import break_reminders
from memory.anti_repeat import UnansweredProactiveRepeatSignal

LEAK = "Take a break.\nprint(Recall_Memory(query='habits'))"


class _Llm:
    def __init__(self, reply: str, seen: list):
        self.reply, self.seen = reply, seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def astream(self, messages):
        self.seen.append(messages)
        yield SimpleNamespace(content=self.reply)

    async def ainvoke(self, messages):
        self.seen.append(messages)
        return SimpleNamespace(content=self.reply)


async def _deliver(monkeypatch, *replies: str, lang: str = "en"):
    """Run one reminder; a second reply is the rewrite of a first one that repeats itself."""
    seen: list = []
    monkeypatch.setattr(
        break_reminders, "create_chat_llm_async", AsyncMock(side_effect=[_Llm(reply, seen) for reply in replies])
    )
    monkeypatch.setattr(break_reminders, "_record_proactive_chat", MagicMock())
    monkeypatch.setattr(break_reminders, "record_anti_repeat_decision", MagicMock())
    corpus = MagicMock(apreload=AsyncMock())
    corpus.score_unanswered_proactive_draft.side_effect = [
        UnansweredProactiveRepeatSignal(
            triggered=index < len(replies) - 1, match_count=2, considered_count=2, best_similarity=0.9,
            repeated_terms=("break",),
        )
        for index in range(len(replies))
    ]
    monkeypatch.setattr(break_reminders, "get_anti_repeat_corpus", lambda: corpus)
    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True), current_speech_id="sid",
        state=SimpleNamespace(fire=AsyncMock(), is_proactive_preempted=lambda _sid: False),
        feed_tts_chunk=AsyncMock(return_value=True), finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(), proactive_engagement_observation_started_at=100.0,
        last_user_message_time=None, last_user_engagement_time=None,
    )
    api = {"model": "m", "base_url": "http://127.0.0.1:9/v1", "api_key": "k", "provider_type": "openai_compatible"}
    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko", mgr=mgr, config_manager=SimpleNamespace(aget_model_api_config=AsyncMock(return_value=api)),
        system_prompt="Remind them to rest.", channel="work_break", lang=lang,
    )
    return result, mgr, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("lang", sorted(P.BEGIN_GENERATE))
async def test_both_requests_say_there_are_no_tools(monkeypatch, lang):
    result, _mgr, seen = await _deliver(monkeypatch, "Take a break.", "Look out of the window.", lang=lang)

    assert result.delivered_text == "Look out of the window."
    expected = f"{P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER[lang]}\n\n{P.BEGIN_GENERATE[lang]}"
    first, rewrite = (messages[1].content for messages in seen)
    assert first == expected
    assert rewrite.endswith(f"\n\n{expected}")


@pytest.mark.asyncio
@pytest.mark.parametrize("replies", [(LEAK,), ("Take a break.", LEAK)], ids=["first", "rewrite"])
async def test_a_tool_call_written_as_text_is_not_spoken(monkeypatch, replies):
    result, mgr, seen = await _deliver(monkeypatch, *replies)

    # Empty, not repeat_suppressed: the reminder stays pending for a later round.
    assert result == break_reminders.BreakReminderDeliveryResult()
    assert len(seen) == len(replies)
    mgr.feed_tts_chunk.assert_not_awaited()
    mgr.finish_proactive_delivery.assert_not_awaited()
    mgr.handle_new_message.assert_awaited_once()
