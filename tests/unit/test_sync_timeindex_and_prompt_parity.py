"""Contract & unit tests for synced recent-time gap resolution and PC prompt parity."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config.prompts.prompts_memory import (
    CHAT_GAP_LONG_HINT,
    CHAT_GAP_NOTICE,
    CROSS_DEVICE_CONTINUITY_NOTE,
    INNER_THOUGHTS_HEADER,
    MEMORY_EVIDENCE_RULE,
    find_static_prefix_end,
)
from main_logic.core._shared import OpeningPromptParts
from main_logic.core.notify import NotifyMixin
from memory.recent_sync import (
    RecentMemoryAdapter,
    effective_last_conversation_time,
    format_recent_message_time_prefix,
    latest_recent_memory_time,
    parse_recent_memory_time,
)
from utils.llm_client import AIMessage, HumanMessage, SystemMessage
from utils.recent_file import RECENT_SYNC_ARRIVAL_META_KEY


def _make_config(tmp_path, name: str = "Yui"):
    mem_dir = tmp_path / "memory"
    char_dir = mem_dir / name
    char_dir.mkdir(parents=True, exist_ok=True)
    recent_path = char_dir / "recent.json"
    if not recent_path.exists():
        recent_path.write_text("[]", encoding="utf-8")
    return SimpleNamespace(
        memory_dir=str(mem_dir),
        project_memory_dir=str(mem_dir),
        load_root_state=lambda: {},
        get_character_data=lambda: (
            "主人", name, "", "", {"human": "主人", "ai": name, "system": "memo"},
            {}, {}, {}, str(recent_path),
        ),
        aget_character_data=AsyncMock(return_value=(
            "主人", name, "", "", {"human": "主人", "ai": name, "system": "memo"},
            {}, {}, {}, str(recent_path),
        )),
        aload_characters=AsyncMock(return_value={"猫娘": {name: {}}}),
    )


def _setup_new_dialog_runtime(monkeypatch, tmp_path, *, name="Yui", ti_last=None, recent=None):
    from app.memory_server import locale_state, routes, runtime

    cm = _make_config(tmp_path, name)
    monkeypatch.setattr(runtime, "_config_manager", cm)
    monkeypatch.setattr(runtime, "_get_settle_lock", lambda _name: asyncio.Lock())
    monkeypatch.setattr(locale_state, "get_character_prompt_locale", lambda _name: None)
    monkeypatch.setattr("app.memory_server.long_term_sync.consume_for_name", AsyncMock())
    monkeypatch.setattr(runtime, "reflection_engine", SimpleNamespace(
        aupdate_suppressions=AsyncMock(),
        aget_pending_reflections=AsyncMock(return_value=[]),
        aget_confirmed_reflections=AsyncMock(return_value=[]),
    ))
    monkeypatch.setattr(runtime, "persona_manager", SimpleNamespace(
        arender_persona_markdown=AsyncMock(return_value="### 关于主人\n- 主人喜欢乌龙茶"),
    ))
    monkeypatch.setattr(runtime, "recent_history_manager", SimpleNamespace(
        aget_recent_history=AsyncMock(return_value=list(recent or [])),
    ))
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(
        aget_last_conversation_time=AsyncMock(return_value=ti_last),
    ))
    monkeypatch.setattr("utils.holiday_cache.get_holiday_context_line", lambda _lang: None)
    monkeypatch.setattr(runtime, "pinned_fact_store", None)
    monkeypatch.setattr(runtime, "user_profile_store", None)
    monkeypatch.setattr(routes, "_arender_behavior_notes", AsyncMock(return_value=""))
    return routes


def test_parse_and_latest_recent_memory_time_filters_invalid_and_non_chat_entries(tmp_path):
    now = datetime.now().replace(microsecond=0)
    now_ms = int(now.timestamp() * 1000)

    assert parse_recent_memory_time(None) is None
    assert parse_recent_memory_time("-1") is None
    assert parse_recent_memory_time("0") is None
    assert parse_recent_memory_time("1000") is None  # tiny synthetic test stub, below year-2000 floor
    assert parse_recent_memory_time("not-a-number") is None
    assert parse_recent_memory_time(str(now_ms)) == now

    messages = [
        SystemMessage(content="memo", metadata={"recent_memory_time": str(now_ms + 60_000)}),
        HumanMessage(content="older", metadata={"recent_memory_time": str(now_ms - 3_600_000)}),
        AIMessage(content="mobile reply", metadata={"recent_memory_time": str(now_ms), RECENT_SYNC_ARRIVAL_META_KEY: True}),
        HumanMessage(content="untimed", metadata={"recent_memory_time": None}),
    ]
    assert latest_recent_memory_time(messages) == now
    assert effective_last_conversation_time(now - timedelta(hours=8), messages) == now
    assert effective_last_conversation_time(now + timedelta(minutes=5), messages) == now + timedelta(minutes=5)

    # Adapter helper reads applied synced recent.json directly.
    cfg = _make_config(tmp_path, "Yui")
    adapter = RecentMemoryAdapter(cfg)
    fp = adapter.read("Yui")["fingerprint"]
    assert adapter.apply("Yui", [{
        "id": "a" * 32,
        "role": "user",
        "text": "手机端刚刚说过的话",
        "originalTime": str(now_ms),
    }], fp)
    assert adapter.latest_synced_time("Yui") == now


@pytest.mark.asyncio
async def test_new_dialog_and_gap_endpoint_eliminate_false_gap_after_mobile_sync(monkeypatch, tmp_path):
    now = datetime.now().replace(microsecond=0)
    stale_pc_time = now - timedelta(hours=6)
    mobile_recent_ms = str(int((now - timedelta(seconds=90)).timestamp() * 1000))
    synced_msg = HumanMessage(
        content="刚在手机上聊过 [tag]",
        metadata={"recent_memory_id": "a" * 32, "recent_memory_time": mobile_recent_ms, RECENT_SYNC_ARRIVAL_META_KEY: True},
    )
    routes = _setup_new_dialog_runtime(monkeypatch, tmp_path, ti_last=stale_pc_time, recent=[synced_msg])

    resp = await routes._new_dialog("Yui", render_language="zh")
    text = resp.body.decode("utf-8")

    # No false 6-hour gap notice or long-absence hint when mobile synced 90s ago.
    assert "距离上次与主人聊天已经过去了" not in text
    assert "很久没有和主人说话了" not in text

    # Synced message preserves [YYYY-MM-DD HH:MM] time semantics while [tag] is still stripped.
    expected_stamp = format_recent_message_time_prefix(synced_msg)
    assert expected_stamp.startswith("[") and expected_stamp.endswith("]")
    assert f"主人 | {expected_stamp} 刚在手机上聊过" in text
    assert "[tag]" not in text

    # /last_conversation_gap also reports ~90s rather than 6 hours.
    gap_payload = await routes.last_conversation_gap("Yui")
    assert 60 <= gap_payload["gap_seconds"] < 180

    # Without synced recent_memory_time, 6-hour gap notice still triggers normally.
    routes_stale = _setup_new_dialog_runtime(
        monkeypatch, tmp_path, ti_last=stale_pc_time,
        recent=[HumanMessage(content="untimed", metadata={"recent_memory_time": None})],
    )
    stale_text = (await routes_stale._new_dialog("Yui", render_language="zh")).body.decode("utf-8")
    assert CHAT_GAP_NOTICE["zh"].format(master="主人", elapsed="6小时") in stale_text or "距离上次与主人聊天已经过去了" in stale_text
    assert CHAT_GAP_LONG_HINT["zh"].format(name="Yui", master="主人") in stale_text


@pytest.mark.asyncio
async def test_new_dialog_prompt_parity_and_wave0_static_prefix_contract(monkeypatch, tmp_path):
    routes = _setup_new_dialog_runtime(monkeypatch, tmp_path)
    text_1 = (await routes._new_dialog("Yui", render_language="zh")).body.decode("utf-8")

    assert MEMORY_EVIDENCE_RULE["zh"].strip() in text_1
    expected_continuity = CROSS_DEVICE_CONTINUITY_NOTE["zh"].format(name="Yui", master="主人").strip()
    assert expected_continuity in text_1

    # Both rules must live BEFORE INNER_THOUGHTS_HEADER so Wave 0 prefix cache keeps them in head.
    split_1 = find_static_prefix_end(text_1)
    assert split_1 is not None
    static_part_1 = text_1[:split_1]
    assert MEMORY_EVIDENCE_RULE["zh"].strip() in static_part_1
    assert expected_continuity in static_part_1
    assert INNER_THOUGHTS_HEADER["zh"].format(name="Yui").strip() not in static_part_1

    # Adding volatile runtime turns/timestamps only changes the suffix after static_prefix_len.
    now_ms = str(int(datetime.now().timestamp() * 1000))
    routes_2 = _setup_new_dialog_runtime(
        monkeypatch, tmp_path,
        recent=[HumanMessage(content="新一轮消息", metadata={"recent_memory_time": now_ms})],
    )
    text_2 = (await routes_2._new_dialog("Yui", render_language="zh")).body.decode("utf-8")

    p1 = NotifyMixin._compose_session_prompt(OpeningPromptParts(head="HEAD|", volatile="|V1|"), text_1)
    p2 = NotifyMixin._compose_session_prompt(OpeningPromptParts(head="HEAD|", volatile="|V2|"), text_2)
    assert p1.static_prefix_len == p2.static_prefix_len
    assert p1[: p1.static_prefix_len] == p2[: p2.static_prefix_len]
