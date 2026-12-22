# -*- coding: utf-8 -*-
"""Unit and guard tests for Focus foreground static-catalog game line stamping."""
from __future__ import annotations

import asyncio
import json
import queue as std_queue
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config import GAME_CONTEXT_OWN_APP_GRACE_SECONDS
from config.activity_keywords import (
    STATIC_GAME_TITLE_ALIASES,
    classify_window_title,
    classify_window_title_with_alias,
)
from config.prompts import prompts_memory as prompts
from config.prompts.prompts_visit import find_visit_forbidden_terms
from main_logic.activity import tracker as tracker_module
from main_logic.activity.system_signals import SystemSnapshot
from main_logic.activity.tracker import (
    UserActivityTracker,
    _classify_static_catalog_game,
)
from memory import experiences as experiences_module
from memory import recent as recent_module
from memory.facts import FactStore
from memory.recent import CompressedRecentHistoryManager
from tests.process_isolation import child_process_env
from utils.activity_config import ActivityPreferences, _AppOverride, _GameOverride
from utils.llm_client import (
    AIMessage,
    HumanMessage,
    convert_to_messages,
    messages_from_dict,
    messages_to_dict,
)

LANGS = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")
ROOT = Path(__file__).resolve().parents[2]


def _sys_snap(
    *,
    title: str | None = None,
    process: str | None = None,
    ts: float = 1000.0,
    os_signals_available: bool = True,
) -> SystemSnapshot:
    return SystemSnapshot(
        timestamp=ts,
        idle_seconds=1.0 if os_signals_available else None,
        cpu_avg_30s=5.0,
        cpu_instant=5.0,
        window_title=title,
        process_name=process,
        gpu_utilization=None,
        os_signals_available=os_signals_available,
    )


class _StubCollector:
    def __init__(self, snap: SystemSnapshot | None = None) -> None:
        self.snap = snap or _sys_snap(title="Genshin Impact", process="YuanShen.exe")
        self.calls = 0

    def snapshot(self) -> SystemSnapshot:
        self.calls += 1
        return self.snap

    async def start(self) -> None:
        return None


def _make_tracker(
    monkeypatch,
    *,
    collector: _StubCollector | None = None,
    privacy_on: bool = False,
) -> tuple[UserActivityTracker, _StubCollector]:
    coll = collector or _StubCollector()
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: privacy_on)
    monkeypatch.setattr(
        tracker_module,
        "_catalog_game_capture_allowed",
        lambda: not privacy_on,
    )
    tr = UserActivityTracker("Xiao8", collector=coll)
    return tr, coll


# ── Group 1: classify_window_title_with_alias & STATIC_GAME_TITLE_ALIASES ──


@pytest.mark.unit
def test_classify_window_title_with_alias_and_parity():
    res, alias = classify_window_title_with_alias("原神 5.2")
    assert res.category == "gaming"
    assert res.subcategory == "game"
    assert res.canonical == "Genshin Impact"
    assert alias == "原神"
    assert "原神" in STATIC_GAME_TITLE_ALIASES["Genshin Impact"]

    mc_res, mc_alias = classify_window_title_with_alias("Minecraft 1.21.4")
    assert mc_res.category == "gaming"
    assert mc_res.canonical == "Minecraft"
    assert mc_alias == "Minecraft"
    assert "Minecraft" in STATIC_GAME_TITLE_ALIASES["Minecraft"]

    unk_res, unk_alias = classify_window_title_with_alias("Completely Unknown Window 12345")
    assert unk_res.category == "unknown"
    assert unk_alias is None

    samples = [
        None,
        "",
        "原神",
        "Genshin Impact",
        "Minecraft 1.21",
        "Hollow Knight",
        "Visual Studio Code",
        "#general - Discord",
        "KeePass - vault.kdbx",
        "N.E.K.O - Chat",
        "Unknown ScratchPad",
    ]
    for sample in samples:
        assert classify_window_title(sample) == classify_window_title_with_alias(sample)[0], sample


# ── Group 2: Privacy mode fail-closed ───────────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_privacy_mode_fail_closed_and_error_handling(monkeypatch):
    privacy = {"on": False}
    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: privacy["on"])
    monkeypatch.setattr(
        tracker_module,
        "_catalog_game_capture_allowed",
        lambda: not privacy["on"],
    )

    # Populate cache while privacy is off.
    game, reason = tr.peek_active_catalog_game_with_reason(now=1000.0)
    assert game == {"canonical": "Genshin Impact", "alias": "原神"}
    assert reason == "title_hit"
    calls_before = coll.calls

    # Enabling privacy clears the cache immediately and skips collector reads.
    privacy["on"] = True
    assert tr.peek_active_catalog_game_with_reason(now=1010.0) == (None, "privacy_mode")
    assert tr._last_catalog_game is None
    assert coll.calls == calls_before

    assert await tr.apeek_active_catalog_game(now=1015.0) is None
    assert tr._last_catalog_game is None
    assert coll.calls == calls_before

    # Pushing an external signal while privacy is ON must NOT populate cache.
    tr.push_external_system_signal(window_title="原神", process_name="YuanShen.exe", now=1020.0)
    assert tr._last_catalog_game is None

    # Switching back off while focused on own_app still sees an empty cache.
    privacy["on"] = False
    coll.snap = _sys_snap(title="N.E.K.O", process="N.E.K.O.exe", ts=1025.0)
    tr.push_external_system_signal(window_title="N.E.K.O", process_name="N.E.K.O.exe", now=1025.0)
    assert tr.peek_active_catalog_game_with_reason(now=1025.0) == (None, "own_app_empty")


@pytest.mark.unit
def test_privacy_mode_exception_is_fail_closed(monkeypatch):
    def _boom(*args, **kwargs):
        raise OSError("preferences unavailable")

    monkeypatch.setattr("utils.preferences.is_privacy_mode_enabled", _boom)
    monkeypatch.setattr("utils.preferences.load_global_conversation_settings", _boom)
    assert tracker_module._privacy_mode_active() is True
    assert tracker_module._catalog_game_capture_allowed() is False

    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    tr._last_catalog_game = ("Genshin Impact", "原神", 995.0)
    assert tr.peek_active_catalog_game_with_reason(now=1000.0) == (None, "privacy_mode")
    assert tr._last_catalog_game is None
    assert coll.calls == 0


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings_payload",
    [
        {},
        {"proactiveVisionEnabled": False},
        {"proactiveVisionEnabled": None},
        {"proactiveVisionEnabled": "true"},
        {"proactiveVisionEnabled": 1},
    ],
)
async def test_catalog_game_capture_requires_explicit_proactive_vision_enabled(
    monkeypatch, settings_payload,
):
    observed_strict = []

    def _load_settings(*, strict=False):
        observed_strict.append(strict)
        return dict(settings_payload)

    monkeypatch.setattr("utils.preferences.load_global_conversation_settings", _load_settings)
    assert tracker_module._catalog_game_capture_allowed() is False
    assert all(observed_strict)

    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    monkeypatch.setattr(tr, "_refresh_prefs", lambda: None)
    tr._last_catalog_game = ("Genshin Impact", "原神", 995.0)

    assert tr.peek_active_catalog_game_with_reason(now=1000.0) == (None, "privacy_mode")
    assert tr._last_catalog_game is None
    assert await tr.apeek_active_catalog_game(now=1001.0) is None
    tr.push_external_system_signal(window_title="原神", process_name="YuanShen.exe", now=1002.0)
    assert tr._last_catalog_game is None
    await tr.get_snapshot(now=1003.0)
    assert tr._last_catalog_game is None
    tr.get_snapshot_sync(now=1004.0)
    assert tr._last_catalog_game is None

    # Explicit opt-in enables stamping and returns privacy check to permitted.
    monkeypatch.setattr(
        "utils.preferences.load_global_conversation_settings",
        lambda *, strict=False: {"proactiveVisionEnabled": True},
    )
    assert tracker_module._catalog_game_capture_allowed() is True
    assert await tr.apeek_active_catalog_game(now=1005.0) == {
        "canonical": "Genshin Impact",
        "alias": "原神",
    }


# ── Group 3: Non-game process cross-check, Fable Table B, no .exe fallback ──


@pytest.mark.unit
@pytest.mark.parametrize(
    ("title", "process", "expected_reason"),
    [
        ("genshin_notes.py - Visual Studio Code", "Code.exe", "process_cross_check_rejected"),
        ("#原神交流 - Discord", "Discord.exe", "process_cross_check_rejected"),
        ("原神实况录像.mp4 - PotPlayer", "PotPlayerMini64.exe", "process_cross_check_rejected"),
        ("原神攻略.docx - Word", "WINWORD.EXE", "process_cross_check_rejected"),
        ("原神抽卡记录 - Obsidian", "Obsidian.exe", "process_cross_check_rejected"),
        ("原神 Bilibili 视频 - Google Chrome", "chrome.exe", "browser"),
        ("Genshin Impact - Steam", "steam.exe", "process_cross_check_rejected"),
        ("原神账号密码 - KeePass", "KeePass.exe", "private"),
    ],
)
def test_non_game_process_cross_check_blocks_title_false_positives(
    monkeypatch, title, process, expected_reason,
):
    snap = _sys_snap(title=title, process=process, ts=1000.0)
    tr, _ = _make_tracker(monkeypatch, collector=_StubCollector(snap))
    assert _classify_static_catalog_game(snap) == ("other", None, expected_reason)
    assert tr.peek_active_catalog_game_with_reason(now=1000.0) == (None, expected_reason)


@pytest.mark.unit
def test_static_catalog_ignores_user_overrides_and_bare_exe_without_title(monkeypatch):
    # User overrides in ActivityPreferences must never inject a catalog game stamp.
    coll = _StubCollector(_sys_snap(title="CustomApp", process="customapp.exe", ts=1000.0))
    tr, _ = _make_tracker(monkeypatch, collector=coll)
    tr._sm._prefs = ActivityPreferences(
        user_app_overrides={
            "customapp.exe": _AppOverride(category="gaming", subcategory="game", canonical="My Custom Game"),
        },
        user_title_overrides={
            "customapp": _AppOverride(category="gaming", subcategory="game", canonical="My Custom Game"),
        },
        user_game_overrides={
            "My Custom Game": _GameOverride(intensity="casual", genre="rpg"),
        },
    )
    assert tr.peek_active_catalog_game_with_reason(now=1000.0) == (None, "unknown")

    # Known game process without a matching catalog game title yields process_only (no bare .exe).
    coll.snap = _sys_snap(title="UnityWndClass", process="YuanShen.exe", ts=1010.0)
    assert tr.peek_active_catalog_game_with_reason(now=1010.0) == (None, "process_only")

    # Real game hit via matched title + game process or unknown process.
    coll.snap = _sys_snap(title="原神", process="YuanShen.exe", ts=1020.0)
    assert tr.peek_active_catalog_game_with_reason(now=1020.0) == (
        {"canonical": "Genshin Impact", "alias": "原神"},
        "title_hit",
    )

    coll.snap = _sys_snap(title="Hollow Knight", process="unknown_wrapper.exe", ts=1030.0)
    assert tr.peek_active_catalog_game_with_reason(now=1030.0) == (
        {"canonical": "Hollow Knight", "alias": "Hollow Knight"},
        "title_hit",
    )


# ── Group 4: Heartbeat / external push cache, 180s grace window, zero SM side-effects ──


@pytest.mark.unit
@pytest.mark.asyncio
async def test_own_app_grace_window_external_push_and_no_state_machine_side_effects(monkeypatch):
    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr, _ = _make_tracker(monkeypatch, collector=coll)

    # Seed state-machine sentinel fields so we can verify peek leaves them untouched.
    sm_state_before = tr._sm._current_state
    sm_history_before = list(tr._sm._window_history)
    break_tick_before = tr._break_tick_last_at
    work_acc_before = tr._work_acc_seconds

    # t=1000.0: external signal hits catalog game using unified wall-clock time.time().
    tr.push_external_system_signal(window_title="原神", process_name="YuanShen.exe", now=1000.0)
    assert tr._last_catalog_game == ("Genshin Impact", "原神", 1000.0)

    # t=1100.0: switched to N.E.K.O (own_app) within 180s grace window -> carries cached game.
    tr.push_external_system_signal(window_title="N.E.K.O", process_name="N.E.K.O.exe", now=1100.0)
    assert tr.peek_active_catalog_game_with_reason(now=1100.0) == (
        {"canonical": "Genshin Impact", "alias": "原神"},
        "own_app_grace",
    )
    assert await tr.apeek_active_catalog_game(now=1100.0) == {
        "canonical": "Genshin Impact",
        "alias": "原神",
    }

    # Exact 180.0s boundary still hits; 180.1s expires and clears cache.
    tr.push_external_system_signal(
        window_title="N.E.K.O",
        process_name="N.E.K.O.exe",
        now=1000.0 + GAME_CONTEXT_OWN_APP_GRACE_SECONDS,
    )
    assert tr.peek_active_catalog_game_with_reason(
        now=1000.0 + GAME_CONTEXT_OWN_APP_GRACE_SECONDS,
    )[1] == "own_app_grace"

    expired_at = 1000.0 + GAME_CONTEXT_OWN_APP_GRACE_SECONDS + 0.1
    assert tr.peek_active_catalog_game_with_reason(now=expired_at) == (None, "own_app_expired")
    assert tr._last_catalog_game is None
    assert tr.peek_active_catalog_game_with_reason(now=expired_at + 1.0) == (None, "own_app_empty")

    # Re-seed game, then switch to another non-own_app window -> clears cache immediately.
    tr.push_external_system_signal(window_title="原神", process_name="YuanShen.exe", now=2000.0)
    tr.push_external_system_signal(window_title="Google Chrome", process_name="chrome.exe", now=2010.0)
    assert tr._last_catalog_game is None
    tr.push_external_system_signal(window_title="N.E.K.O", process_name="N.E.K.O.exe", now=2015.0)
    assert tr.peek_active_catalog_game_with_reason(now=2015.0) == (None, "own_app_empty")

    # Verify peek / cache updates did NOT mutate state-machine or break-reminder state.
    assert tr._sm._current_state == sm_state_before
    assert list(tr._sm._window_history) == sm_history_before
    assert tr._break_tick_last_at == break_tick_before
    assert tr._work_acc_seconds == work_acc_before


# ── Group 5: turn.py + cross_server.py + recent_sync.py integration ──────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_turn_handle_input_transcript_stamps_game_and_degrades_on_broken_tracker():
    from main_logic.core.turn import TurnMixin

    class _Harness(TurnMixin):
        def __init__(self, tracker_obj) -> None:
            self.lanlan_name = "Xiao8"
            self.master_name = "Alice"
            self._activity_tracker = tracker_obj
            self.sync_message_queue = std_queue.Queue()
            self._session_turn_count = 0
            self._active_text_request_id = None
            self.session = None
            self.websocket = None
            self.last_user_activity_time = 0.0

    # Real async tracker stamps playing_game onto the queued user message.
    async_tracker = SimpleNamespace(
        apeek_active_catalog_game=AsyncMock(return_value={"canonical": "Genshin Impact", "alias": "原神"}),
    )
    harness = _Harness(async_tracker)
    assert await harness.handle_input_transcript("看看这关", is_voice_source=False) is True
    queued = harness.sync_message_queue.get_nowait()
    assert queued["data"]["playing_game"] == {"canonical": "Genshin Impact", "alias": "原神"}

    # MagicMock stub or raising tracker must degrade gracefully without crashing.
    magic_harness = _Harness(MagicMock())
    assert await magic_harness.handle_input_transcript("普通消息", is_voice_source=False) is True
    assert "playing_game" not in magic_harness.sync_message_queue.get_nowait()["data"]

    async def _boom():
        raise RuntimeError("tracker failure")

    boom_harness = _Harness(SimpleNamespace(apeek_active_catalog_game=_boom))
    assert await boom_harness.handle_input_transcript("另一条消息", is_voice_source=False) is True
    assert "playing_game" not in boom_harness.sync_message_queue.get_nowait()["data"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cross_server_independent_metadata_multi_segment_first_stamp_and_recent_sync(monkeypatch):
    from main_logic import cross_server
    from memory import recent_sync

    # _append_user_input_cache_to_history keeps playing_game independent from line_context.
    history: list = []
    cross_server._append_user_input_cache_to_history(
        history,
        "主角这招真帅",
        set(),
        live_vision=True,
        playing_game={"canonical": "Genshin Impact", "alias": "原神"},
    )
    assert history[0]["metadata"]["line_context"] == "live_vision"
    assert history[0]["metadata"]["playing_game"] == {"canonical": "Genshin Impact", "alias": "原神"}

    # turn_end carry helper keeps stamp only when pending user text remains.
    assert cross_server._playing_game_mark_after_turn_end(
        {"canonical": "Genshin Impact", "alias": "原神"}, "",
    ) is None
    assert cross_server._playing_game_mark_after_turn_end(
        {"canonical": "Genshin Impact", "alias": "原神"}, "half spoken",
    ) == {"canonical": "Genshin Impact", "alias": "原神"}

    # End-to-end run_sync_connector test: multi-segment voice keeps FIRST non-empty stamp.
    posts: list[tuple[str, list]] = []

    async def _fake_post(endpoint, name, payload, *, timeout_s, language=None, render_language=None, recent_context=None):
        assert recent_context
        posts.append((endpoint, list(payload)))
        return True, "", {}

    monkeypatch.setattr(cross_server, "_post_memory_server", _fake_post)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    q: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(
        cross_server.run_sync_connector(q, "Xiao8", config={"bullet": False}),
    )
    try:
        q.put_nowait({
            "type": "user",
            "data": {
                "input_type": "transcript",
                "data": "第一句",
                "live_vision": True,
                "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
            },
        })
        q.put_nowait({
            "type": "user",
            "data": {
                "input_type": "transcript",
                "data": "第二句",
                "playing_game": {"canonical": "Minecraft", "alias": "Minecraft"},
            },
        })
        q.put_nowait({"type": "json", "data": {"type": "assistant_response", "text": "收到！", "isNewMessage": True}})
        q.put_nowait({"type": "system", "data": "turn end"})

        for _ in range(100):
            if any(ep == "cache" for ep, _ in posts):
                break
            await asyncio.sleep(0.01)

        cache_posts = [pl for ep, pl in posts if ep == "cache"]
        assert cache_posts, "expected cache payload from sync_connector"
        first_payload = cache_posts[0]
        user_items = [m for m in first_payload if m.get("role") == "user"]
        assert len(user_items) == 1
        meta = user_items[0]["metadata"]
        assert meta["line_context"] == "live_vision"
        assert meta["playing_game"] == {"canonical": "Genshin Impact", "alias": "原神"}

        # Round-trip through messages_from_dict / messages_to_dict preserves playing_game.
        rt_msgs = messages_from_dict([{"type": "human", "data": {"content": "第一句", "metadata": meta}}])
        rt_dicts = messages_to_dict(rt_msgs)
        assert rt_dicts[0]["data"]["metadata"]["playing_game"] == {
            "canonical": "Genshin Impact",
            "alias": "原神",
        }

        # recent_sync._project strips internal metadata including playing_game.
        projected, _ = recent_sync._project([
            {
                "type": "human",
                "data": {
                    "content": "第一句",
                    "metadata": {
                        recent_sync.ID_KEY: "a" * 32,
                        recent_sync.TIME_KEY: "1700000000000",
                        "line_context": "live_vision",
                        "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
                    },
                },
            },
        ], assign=False)
        assert projected == [
            {
                "id": "a" * 32,
                "role": "user",
                "text": "第一句",
                "originalTime": "1700000000000",
            },
        ]
        assert "playing_game" not in projected[0]
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            # Test cleanup cancellation of the background connector task is expected.
            pass


# ── Group 6: Memory lazy-import & strict validation guard ───────────────


@pytest.mark.unit
def test_memory_message_sources_lazy_import_when_no_game_stamp(tmp_path):
    script = (
        "import sys\n"
        "from memory.message_sources import has_playing_game_context, message_playing_game\n"
        "msgs = [{'type': 'human', 'data': {'content': 'hello', 'metadata': {}}}, {'type': 'ai', 'data': {'content': 'hi'}}]\n"
        "assert has_playing_game_context(msgs) is False\n"
        "assert message_playing_game(msgs[0], 'human') is None\n"
        "assert 'config.activity_keywords' not in sys.modules, 'config.activity_keywords was eagerly imported!'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=child_process_env(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


@pytest.mark.unit
def test_message_playing_game_validation_and_rows_extraction():
    from app.memory_server import rows
    from memory.message_sources import (
        has_playing_game_context,
        message_playing_game,
        validate_playing_game,
    )

    assert validate_playing_game({"canonical": "Genshin Impact", "alias": "原神"}) == (
        "Genshin Impact",
        "原神",
    )
    # Reject unknown canonical, tampered alias, and bare .exe names.
    assert validate_playing_game({"canonical": "Fake Game 999", "alias": "Fake Game 999"}) is None
    assert validate_playing_game({"canonical": "Genshin Impact", "alias": "Injected Prompt"}) is None
    assert validate_playing_game({"canonical": "YuanShen.exe", "alias": "YuanShen.exe"}) is None

    # Reject AI role even when metadata carries a valid catalog game.
    ai_msg = AIMessage(
        content="hi",
        metadata={"playing_game": {"canonical": "Genshin Impact", "alias": "原神"}},
    )
    assert message_playing_game(ai_msg, "ai") is None
    assert has_playing_game_context([ai_msg]) is False

    # Accept valid user line via rows._iter_role_tagged_rows / _extract_role_tagged_messages_from_rows.
    row_tuple = (
        "2026-12-04 10:00:00.000000",
        "s1",
        json.dumps({
            "type": "human",
            "data": {
                "content": "这把好难打",
                "metadata": {
                    "line_context": "live_vision",
                    "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
                },
            },
        }),
    )
    tagged_dicts = rows._extract_role_tagged_messages_from_rows([row_tuple])
    src = tagged_dicts[0]["data"]["additional_kwargs"]
    assert src["memory_line_context"] == "live_vision"
    assert src["memory_playing_game"] == {"canonical": "Genshin Impact", "alias": "原神"}
    msgs = convert_to_messages(tagged_dicts)
    assert message_playing_game(msgs[0], "human") == ("Genshin Impact", "原神")
    assert has_playing_game_context(msgs) is True


# ── Group 7: Fact extraction prompts & dual-tag truncation survival ──────


def _make_fact_store_for_prompt_capture(tmp_path: Path):
    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    char_data = ("主人", "小天", {}, {}, {"human": "小明", "system": "SYS"}, {}, {}, {}, {})
    cm.get_character_data = MagicMock(return_value=char_data)
    cm.aget_character_data = AsyncMock(return_value=char_data)
    store = FactStore(time_indexed_memory=MagicMock())
    store._config_manager = cm
    return store


@pytest.mark.unit
@pytest.mark.asyncio
async def test_fact_extraction_prompts_zero_overhead_without_game_and_dual_tags_with_game(tmp_path, monkeypatch):
    from memory.long_term_sync import retirement_source_prompt

    plain_msgs = [
        HumanMessage(content="我周末打算去爬山，顺便买杯咖啡"),
        AIMessage(content="好呀，记得带水"),
    ]
    game_msgs = [
        HumanMessage(
            content="我周末也常和朋友一起联机，这关深渊好难打",
            metadata={
                "line_context": "live_vision",
                "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
            },
        ),
        AIMessage(content="加油过这层！"),
    ]

    # Dual prefix tags render side-by-side and survive aggressive body truncation.
    rendered_plain, _ = retirement_source_prompt(None, plain_msgs, "", {"human": "小明", "ai": "悠怡"}, lang="zh")
    assert rendered_plain.split("\n")[0] == "[SOURCE 1] human (小明) | 我周末打算去爬山，顺便买杯咖啡"

    long_game_msgs = [
        HumanMessage(
            content="头句标记 " + "游戏台词好有趣 " * 80 + " 结尾标记",
            metadata={
                "line_context": "live_vision",
                "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
            },
        ),
    ]
    rendered_cut, _ = retirement_source_prompt(
        None,
        long_game_msgs,
        "",
        {"human": "小明", "ai": "悠怡"},
        lang="zh",
        per_message_max_tokens=40,
        total_max_tokens=120,
    )
    assert rendered_cut.startswith("[SOURCE 1] human (小明) 〔看屏幕时〕〔在玩《原神》(Genshin Impact) 时〕 | ")

    # FactStore._allm_extract_facts and _allm_extract_facts_with_known_pool
    store = _make_fact_store_for_prompt_capture(tmp_path)
    captured: list[str] = []

    async def _capture(prompt, character_name, **_kwargs):
        captured.append(prompt)
        return []

    monkeypatch.setattr(store, "_allm_call_with_retries", _capture)
    monkeypatch.setattr("memory.facts.get_global_language_full", lambda: "zh-CN")

    await store._allm_extract_facts("悠怡", plain_msgs)
    await store._allm_extract_facts("悠怡", game_msgs)
    plain_prompt, game_prompt = captured[0], captured[1]
    assert "标有〔在玩《……》时〕的发言" not in plain_prompt
    assert "标有〔在玩《……》时〕的发言" in game_prompt
    assert "优先级" not in game_prompt and "{MASTER_NAME}" not in game_prompt
    assert "小明" in game_prompt
    assert "[SOURCE 1] human (小明) 〔看屏幕时〕〔在玩《原神》(Genshin Impact) 时〕 | " in game_prompt

    captured.clear()
    await store._allm_extract_facts_with_known_pool("悠怡", plain_msgs, [])
    await store._allm_extract_facts_with_known_pool("悠怡", game_msgs, [])
    ai_plain, ai_game = captured[0], captured[1]
    assert "标有〔在玩《……》时〕的发言" not in ai_plain
    assert "标有〔在玩《……》时〕的发言" in ai_game
    assert "{MASTER_NAME}" not in ai_game
    assert "[SOURCE 1] human (小明) 〔看屏幕时〕〔在玩《原神》(Genshin Impact) 时〕 | " in ai_game


# ── Group 8: Recent compression single-pass & segmented map-reduce ───────


def _make_recent_manager(tmp_path: Path, answers: list[dict]):
    recent_path = str(tmp_path / "Xiao8" / "recent.json")
    (tmp_path / "Xiao8").mkdir(parents=True, exist_ok=True)
    manager = object.__new__(CompressedRecentHistoryManager)
    manager._config_manager = SimpleNamespace(
        aget_character_data=AsyncMock(
            return_value=(None, None, None, None, {}, None, None, None, {"Xiao8": recent_path}),
        ),
    )
    manager.max_history_length = 4
    manager.compress_threshold = 5
    manager.log_file_path = {"Xiao8": recent_path}
    manager.name_mapping = {"human": "小明", "ai": "Xiao8", "system": "SYSTEM_MESSAGE"}
    manager.user_histories = {"Xiao8": []}
    prompts_seen: list[str] = []
    idx = {"i": 0}

    class _LLM:
        async def ainvoke(self, prompt, **_kwargs):
            prompts_seen.append(prompt)
            i = idx["i"]
            idx["i"] += 1
            payload = answers[i] if i < len(answers) else answers[-1]
            return SimpleNamespace(content=json.dumps(payload, ensure_ascii=False))

        async def aclose(self):
            return None

    manager._get_llm = lambda: _LLM()
    monkeypatch_attrs = {"prompts": prompts_seen}
    return manager, monkeypatch_attrs


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recent_compression_renders_only_playing_game_and_scopes_addendum(tmp_path, monkeypatch):
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    monkeypatch.setattr(experiences_module, "assert_cloudsave_writable", lambda *a, **kw: None)

    plain_msgs = [
        HumanMessage(content="今天好累啊，晚上喝了热牛奶", metadata={"line_context": "live_vision"}),
        AIMessage(content="[20261204 Fri 21:00] 早点休息哦"),
    ]
    game_msgs = [
        HumanMessage(
            content="这只 BOSS 怎么这么难打",
            metadata={
                "line_context": "live_vision",
                "playing_game": {"canonical": "Genshin Impact", "alias": "原神"},
            },
        ),
        AIMessage(content="[20261204 Fri 21:01] 我帮你看着技能冷却"),
    ]

    mgr, state = _make_recent_manager(tmp_path, [{"summary": "眼下：睡前聊天。"}])

    # _render_messages_to_text renders ONLY playing_game, NEVER 〔看屏幕时〕.
    rendered_plain = mgr._render_messages_to_text(plain_msgs, "Xiao8", lang="zh")
    assert rendered_plain.split("\n")[0] == "小明 | 今天好累啊，晚上喝了热牛奶"
    assert "看屏幕时" not in rendered_plain

    rendered_game = mgr._render_messages_to_text(game_msgs, "Xiao8", lang="zh")
    assert rendered_game.split("\n")[0] == "小明 〔在玩《原神》(Genshin Impact) 时〕 | 这只 BOSS 怎么这么难打"
    assert "看屏幕时" not in rendered_game

    # Single-pass compress_history: zero addendum for plain, conditional addendum for game.
    await mgr.compress_history(plain_msgs, "Xiao8")
    await mgr.compress_history(game_msgs, "Xiao8")
    p_plain, p_game = state["prompts"][0], state["prompts"][1]
    assert "标有〔在玩《……》时〕的发言" not in p_plain
    assert "标有〔在玩《……》时〕的发言" in p_game
    assert "原样抄进摘要备忘" in p_game
    assert "{MASTER_NAME}" not in p_game and "小明" in p_game

    # Segmented map-reduce: chunk 1 without game has no addendum; chunk 2 with game gets tag+addendum;
    # final Stage-1 prompt after was_segmented=True has has_playing_game=False.
    monkeypatch.setattr(recent_module, "RECENT_COMPRESS_INPUT_BUDGET_TOKENS", 60)
    mgr2, state2 = _make_recent_manager(
        tmp_path,
        [{"summary": "眼下：第一段。"}, {"summary": "眼下：第二段。"}, {"summary": "眼下：汇总。"}],
    )
    long_plain = [
        HumanMessage(content="普通闲聊 " + "今天天气真不错呀 " * 12),
        AIMessage(content="[20261204 Fri 21:02] " + "是的呢 " * 12),
    ]
    long_game = [
        HumanMessage(
            content="原神聊天 " + "这个副本打起来真刺激 " * 12,
            metadata={"playing_game": {"canonical": "Genshin Impact", "alias": "原神"}},
        ),
        AIMessage(content="[20261204 Fri 21:03] " + "加油打过这一波 " * 12),
    ]
    res = await mgr2.compress_history([*long_plain, *long_game], "Xiao8")
    assert res[1] == "眼下：汇总。"
    assert len(state2["prompts"]) >= 3
    game_prompts = [p for p in state2["prompts"] if "〔在玩《原神》(Genshin Impact) 时〕" in p]
    assert len(game_prompts) == 1
    assert "标有〔在玩《……》时〕的发言" in game_prompts[0]
    non_game_map = [p for p in state2["prompts"][:-1] if "〔在玩《原神》(Genshin Impact) 时〕" not in p]
    assert non_game_map
    assert all("标有〔在玩《……》时〕的发言" not in p for p in non_game_map)
    assert "标有〔在玩《……》时〕的发言" not in state2["prompts"][-1]


# ── Group 9: 8-language prompts, forbidden terms, brace safety ──────────


@pytest.mark.unit
@pytest.mark.parametrize(
    "table_name",
    [
        "PLAYING_GAME_CONTEXT_TAG_SINGLE",
        "PLAYING_GAME_CONTEXT_TAG_DUAL",
        "FACT_EXTRACTION_PLAYING_GAME_ADDENDUM",
        "RECENT_COMPRESS_PLAYING_GAME_ADDENDUM",
    ],
)
def test_all_eight_locales_complete_and_free_of_objectifying_terms(table_name):
    table = getattr(prompts, table_name)
    assert set(table) == set(LANGS), table_name
    for lang, value in table.items():
        assert isinstance(value, str) and value.strip(), f"{table_name}/{lang}"
        cleaned = value.replace("{MASTER_NAME}", "")
        assert find_visit_forbidden_terms(cleaned) == [], f"{table_name}/{lang}: {value}"


@pytest.mark.unit
def test_get_playing_game_context_tag_formatting_and_brace_safety():
    # Identical canonical & alias (case-insensitive) or empty alias -> single format.
    assert prompts.get_playing_game_context_tag("Minecraft", "minecraft", "zh") == "〔在玩《Minecraft》时〕"
    assert prompts.get_playing_game_context_tag("Minecraft", "", "en") == "[while playing Minecraft]"

    # Distinct alias -> dual format.
    assert (
        prompts.get_playing_game_context_tag("Genshin Impact", "原神", "zh")
        == "〔在玩《原神》(Genshin Impact) 时〕"
    )
    assert (
        prompts.get_playing_game_context_tag("Genshin Impact", "原神", "zh-TW")
        == "〔在玩《原神》(Genshin Impact) 時〕"
    )
    assert (
        prompts.get_playing_game_context_tag("Genshin Impact", "原神", "en")
        == "[while playing 原神 (Genshin Impact)]"
    )

    # Curly braces inside inputs never raise KeyError/ValueError.
    assert prompts.get_playing_game_context_tag("{bad}", "{alias}", "en") == "[while playing {alias} ({bad})]"
    assert prompts.get_playing_game_context_tag(None, "原神", "zh") == ""


# ── Group 10: PR #4437 review-finding regressions ────────────────────────


@pytest.mark.unit
def test_older_game_snapshot_preserves_sample_timestamp_for_grace_expiry(monkeypatch):
    # Game sampled at t=1000.0, re-peeked at t=1014.0 while collector snapshot hasn't rotated yet.
    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr, _ = _make_tracker(monkeypatch, collector=coll)

    val, reason = tr.peek_active_catalog_game_with_reason(now=1014.0)
    assert val == {"canonical": "Genshin Impact", "alias": "原神"}
    assert reason == "title_hit"
    assert tr._last_catalog_game == ("Genshin Impact", "原神", 1000.0)

    # Grace period runs 180s from original sample ts=1000.0 (not 1014.0).
    coll.snap = _sys_snap(title="N.E.K.O", process="N.E.K.O.exe", ts=1180.0)
    assert tr.peek_active_catalog_game_with_reason(now=1180.0)[1] == "own_app_grace"

    coll.snap = _sys_snap(title="N.E.K.O", process="N.E.K.O.exe", ts=1181.0)
    assert tr.peek_active_catalog_game_with_reason(now=1181.0) == (None, "own_app_expired")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_get_snapshot_and_sync_update_catalog_game_cache_with_privacy_guard(monkeypatch):
    privacy = {"on": False}
    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: privacy["on"])
    monkeypatch.setattr(
        tracker_module,
        "_catalog_game_capture_allowed",
        lambda: not privacy["on"],
    )
    monkeypatch.setattr(tr, "_refresh_prefs", lambda: None)

    # Async get_snapshot populates on game, clears on Chrome before next heartbeat.
    await tr.get_snapshot(now=1000.0)
    assert tr._last_catalog_game == ("Genshin Impact", "原神", 1000.0)

    coll.snap = _sys_snap(title="N.E.K.O", process="N.E.K.O.exe", ts=1002.0)
    await tr.get_snapshot(now=1002.0)
    assert tr.peek_active_catalog_game_with_reason(now=1002.0)[1] == "own_app_grace"

    coll.snap = _sys_snap(title="Google Chrome", process="chrome.exe", ts=1005.0)
    await tr.get_snapshot(now=1005.0)
    assert tr._last_catalog_game is None
    coll.snap = _sys_snap(title="N.E.K.O", process="N.E.K.O.exe", ts=1006.0)
    assert tr.peek_active_catalog_game_with_reason(now=1006.0) == (None, "own_app_empty")

    # Sync get_snapshot_sync mirrors the exact same update + privacy fail-closed clearing.
    coll.snap = _sys_snap(title="原神", process="YuanShen.exe", ts=2000.0)
    tr.get_snapshot_sync(now=2000.0)
    assert tr._last_catalog_game == ("Genshin Impact", "原神", 2000.0)

    coll.snap = _sys_snap(title="Visual Studio Code", process="Code.exe", ts=2004.0)
    tr.get_snapshot_sync(now=2004.0)
    assert tr._last_catalog_game is None

    coll.snap = _sys_snap(title="原神", process="YuanShen.exe", ts=2010.0)
    tr.get_snapshot_sync(now=2010.0)
    assert tr._last_catalog_game == ("Genshin Impact", "原神", 2010.0)
    privacy["on"] = True
    await tr.get_snapshot(now=2012.0)
    assert tr._last_catalog_game is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_turn_handle_input_transcript_captures_request_id_before_async_game_peek():
    from main_logic.core.turn import TurnMixin

    class _Harness(TurnMixin):
        def __init__(self, req_id: str, new_req_id: str | None) -> None:
            self.lanlan_name = "Xiao8"
            self.master_name = "Alice"
            self.sync_message_queue = std_queue.Queue()
            self._session_turn_count = 0
            self._active_text_request_id = req_id
            self.session = None
            self.websocket = None
            self.last_user_activity_time = 0.0

            async def _apeek():
                await asyncio.sleep(0)
                self._active_text_request_id = new_req_id
                return {"canonical": "Genshin Impact", "alias": "原神"}

            self._activity_tracker = SimpleNamespace(apeek_active_catalog_game=_apeek)

    h1 = _Harness("req-original", "req-overwritten")
    assert await h1.handle_input_transcript("打这关", is_voice_source=False) is True
    item1 = h1.sync_message_queue.get_nowait()["data"]
    assert item1["request_id"] == "req-original"
    assert item1["playing_game"] == {"canonical": "Genshin Impact", "alias": "原神"}

    h2 = _Harness("req-original", None)
    assert await h2.handle_input_transcript("第二句", is_voice_source=False) is True
    item2 = h2.sync_message_queue.get_nowait()["data"]
    assert item2["request_id"] == "req-original"


@pytest.mark.unit
def test_review_history_commit_preserves_original_playing_game_and_strips_untrusted(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    recent_path = str(tmp_path / "recent.json")
    snapshot = [
        HumanMessage(
            content="这关Boss怎么打",
            metadata={"playing_game": {"canonical": "Genshin Impact", "alias": "原神"}},
        ),
        AIMessage(content="试试换个阵容"),
        HumanMessage(content="晚上吃啥"),
    ]
    Path(recent_path).write_text(
        json.dumps(messages_to_dict(snapshot), ensure_ascii=False),
        encoding="utf-8",
    )
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = object()
    mgr.log_file_path = {"Xiao8": recent_path}
    mgr.name_mapping = {"human": "Master", "ai": "Xiao8", "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {"Xiao8": []}

    # Simulated LLM replacements drop metadata (idx 0) or try forging untrusted playing_game (idx 1, 2).
    forged = {"canonical": "Minecraft", "alias": "Minecraft"}
    corrected = [
        HumanMessage(content="这关Boss怎么打。"),
        AIMessage(content="试试换个阵容！", metadata={"playing_game": forged}),
        HumanMessage(content="晚上吃啥？", metadata={"playing_game": forged}),
    ]
    status, _fp, _detail = mgr._commit_review_locked(
        recent_path,
        "Xiao8",
        snapshot,
        corrected,
        source_indexes=[0, 1, 2],
    )
    assert status == "patched"
    persisted = messages_from_dict(json.loads(Path(recent_path).read_text(encoding="utf-8")))
    assert len(persisted) == 3  # capacity bounded by original window
    assert persisted[0].metadata.get("playing_game") == {
        "canonical": "Genshin Impact",
        "alias": "原神",
    }
    assert "playing_game" not in (persisted[1].metadata or {})
    assert "playing_game" not in (persisted[2].metadata or {})

    # Separate unknown-source slot with sufficient capacity still strips forged playing_game.
    snap2 = [HumanMessage(content="hi"), AIMessage(content="hello")]
    p2 = str(tmp_path / "recent2.json")
    Path(p2).write_text(json.dumps(messages_to_dict(snap2), ensure_ascii=False), encoding="utf-8")
    status2, _, _ = mgr._commit_review_locked(
        p2,
        "Xiao8",
        snap2,
        [HumanMessage(content="合成消息", metadata={"playing_game": forged})],
        source_indexes=[None],
    )
    assert status2 == "patched"
    persisted2 = messages_from_dict(json.loads(Path(p2).read_text(encoding="utf-8")))
    assert "playing_game" not in (persisted2[-1].metadata or {})


# ── Group 11: cloud-pr-review Round 1 regressions ────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_browser_hosted_own_app_preserves_grace_while_blocking_browser_games(
    monkeypatch,
):
    tr, coll = _make_tracker(
        monkeypatch,
        collector=_StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1000.0)),
    )
    assert tr.peek_active_catalog_game_with_reason(now=1000.0) == (
        {"canonical": "Genshin Impact", "alias": "原神"},
        "title_hit",
    )

    # Browser-hosted N.E.K.O tabs classify as own_app and keep the 180s grace window.
    for browser_proc, browser_title in (
        ("chrome.exe", "Project N.E.K.O. - Google Chrome"),
        ("msedge.exe", "N.E.K.O. Chat - Microsoft Edge"),
    ):
        coll.snap = _sys_snap(title=browser_title, process=browser_proc, ts=1100.0)
        assert _classify_static_catalog_game(coll.snap) == ("own_app", None, "own_app")
        assert tr.peek_active_catalog_game_with_reason(now=1100.0) == (
            {"canonical": "Genshin Impact", "alias": "原神"},
            "own_app_grace",
        )
        assert await tr.apeek_active_catalog_game(now=1100.0) == {
            "canonical": "Genshin Impact",
            "alias": "原神",
        }

    # Browser tab with a known domain still classifies as browser and clears cache even if titled N.E.K.O.
    github_snap = _sys_snap(
        title="Project N.E.K.O. - github.com - Google Chrome",
        process="chrome.exe",
        ts=1110.0,
    )
    assert _classify_static_catalog_game(github_snap) == ("other", None, "browser")

    # Regular browser tabs mentioning catalog games stay blocked and clear the cache.
    for blocked_title in (
        "原神 Bilibili 视频 - Google Chrome",
        "原神 - Google Chrome",
        "Project N.E.K.O. - github.com - Google Chrome",
    ):
        coll.snap = _sys_snap(title="原神", process="YuanShen.exe", ts=2000.0)
        assert tr.peek_active_catalog_game_with_reason(now=2000.0)[1] == "title_hit"
        coll.snap = _sys_snap(title=blocked_title, process="chrome.exe", ts=2005.0)
        assert tr.peek_active_catalog_game_with_reason(now=2005.0) == (None, "browser")
        assert tr._last_catalog_game is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_activity_signal_concurrent_throttle_and_error_rollback(monkeypatch):
    import threading

    import httpx2 as httpx
    from fastapi import FastAPI
    from main_routers.system_router import _shared as system_router_shared
    from main_routers.system_router import activity_signal as system_router_module

    blocking_started = threading.Event()
    release_first = threading.Event()
    should_fail = {"on": False}
    call_count = {"n": 0}

    def _fake_push(**kwargs):
        call_count["n"] += 1
        if should_fail["on"]:
            raise RuntimeError("boom")
        if call_count["n"] == 1:
            blocking_started.set()
            assert release_first.wait(timeout=3.0)

    tracker = SimpleNamespace(push_external_system_signal=_fake_push)
    mgr = SimpleNamespace(_activity_tracker=tracker)
    monkeypatch.setattr(system_router_module, "get_session_manager", lambda: {"Xiao8": mgr})
    monkeypatch.setattr(system_router_shared, "AUTOSTART_CSRF_TOKEN", "test-csrf-token")
    system_router_module._ACTIVITY_SIGNAL_THROTTLE.clear()

    app = FastAPI()
    app.include_router(system_router_module.router)
    headers = {"Origin": "http://testserver", "X-CSRF-Token": "test-csrf-token"}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            first_task = asyncio.create_task(
                client.post(
                    "/api/activity_signal",
                    json={"lanlan_name": "Xiao8", "idle_seconds": 0},
                    headers=headers,
                )
            )
            assert await asyncio.to_thread(blocking_started.wait, 3.0)
            second_resp = await client.post(
                "/api/activity_signal",
                json={"lanlan_name": "Xiao8", "idle_seconds": 0},
                headers=headers,
            )
            assert second_resp.status_code == 429
            release_first.set()
            first_resp = await first_task
            assert first_resp.status_code == 200
            assert call_count["n"] == 1

            # Failed push rolls back throttle timestamp so immediate retry is not locked out.
            system_router_module._ACTIVITY_SIGNAL_THROTTLE.clear()
            should_fail["on"] = True
            err_resp = await client.post(
                "/api/activity_signal",
                json={"lanlan_name": "Xiao8", "idle_seconds": 0},
                headers=headers,
            )
            assert err_resp.status_code == 500
            should_fail["on"] = False
            retry_resp = await client.post(
                "/api/activity_signal",
                json={"lanlan_name": "Xiao8", "idle_seconds": 0},
                headers=headers,
            )
            assert retry_resp.status_code == 200
    finally:
        release_first.set()
        system_router_module._ACTIVITY_SIGNAL_THROTTLE.clear()


@pytest.mark.unit
def test_review_history_commit_accepts_string_playing_game_and_rejects_invalid_string(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(recent_module, "assert_cloudsave_writable", lambda *a, **kw: None)
    recent_path = str(tmp_path / "recent_str.json")
    snapshot = [
        HumanMessage(
            content="这把不错",
            metadata={"playing_game": "Genshin Impact"},
        ),
        HumanMessage(
            content="胡乱打标",
            metadata={"playing_game": "Fake Game 999"},
        ),
    ]
    Path(recent_path).write_text(
        json.dumps(messages_to_dict(snapshot), ensure_ascii=False),
        encoding="utf-8",
    )
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = object()
    mgr.log_file_path = {"Xiao8": recent_path}
    mgr.name_mapping = {"human": "Master", "ai": "Xiao8", "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {"Xiao8": []}

    status, _fp, _detail = mgr._commit_review_locked(
        recent_path,
        "Xiao8",
        snapshot,
        [HumanMessage(content="这把不错。"), HumanMessage(content="胡乱打标。")],
        source_indexes=[0, 1],
    )
    assert status == "patched"
    persisted = messages_from_dict(json.loads(Path(recent_path).read_text(encoding="utf-8")))
    assert persisted[0].metadata.get("playing_game") == {
        "canonical": "Genshin Impact",
        "alias": "Genshin Impact",
    }
    assert "playing_game" not in (persisted[1].metadata or {})


@pytest.mark.unit
@pytest.mark.asyncio
async def test_activity_guess_loop_checks_permission_before_sampling_timestamp(
    monkeypatch,
):
    from tests.fake_clock import patch_module_clock

    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1005.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: False)
    monkeypatch.setattr(tr, "_refresh_prefs", lambda: None)
    monkeypatch.setattr(tr, "_drain_context_prompt", AsyncMock(return_value=None))
    monkeypatch.setattr(tr, "_process_topic_candidates_if_ready", lambda **kw: None)
    monkeypatch.setattr(tracker_module, "_proactive_chat_enabled", lambda: False)

    events: list[str] = []
    clock = {"now": 1000.0}
    tick_timestamps: list[float] = []

    monkeypatch.setattr(
        "utils.language_utils.get_global_language_full",
        lambda: "zh-CN",
    )

    sleep_calls = {"n": 0}

    async def _fake_sleep(_delay):
        sleep_calls["n"] += 1
        if sleep_calls["n"] > 1:
            raise asyncio.CancelledError()

    async def _fake_to_thread(fn, *args, **kwargs):
        if fn is tracker_module._catalog_game_capture_allowed:
            events.append("perm_await")
            # Simulate an overlapping get_snapshot_sync advancing clock while yielded.
            clock["now"] = 1005.0
            tr.get_snapshot_sync(now=1005.0)
            clock["now"] = 1006.0
        return fn(*args, **kwargs)

    def _fake_time() -> float:
        events.append(f"time:{clock['now']}")
        return clock["now"]

    orig_tick = tr._tick_break_reminders

    def _spy_tick(snap, *, now):
        tick_timestamps.append(now)
        return orig_tick(snap, now=now)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(tracker_module.asyncio, "to_thread", _fake_to_thread)
    patch_module_clock(monkeypatch, tracker_module, time=_fake_time)
    monkeypatch.setattr(tr, "_tick_break_reminders", _spy_tick)
    monkeypatch.setattr(
        tracker_module, "_catalog_game_capture_allowed", lambda: False,
    )
    tr._last_catalog_game = ("Genshin Impact", "原神", 995.0)

    await tr._activity_guess_loop()

    assert events[0] == "perm_await"
    assert events[1] == "time:1006.0"
    assert tick_timestamps[-1] == 1006.0
    assert tr._last_catalog_game is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_activity_guess_loop_bails_if_privacy_enabled_during_permission_await(
    monkeypatch,
):
    from main_logic.activity import llm_enrichment

    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1005.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    privacy = {"on": False}
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: privacy["on"])
    monkeypatch.setattr(tracker_module, "_catalog_game_capture_allowed", lambda: True)
    monkeypatch.setattr(tracker_module, "_proactive_chat_enabled", lambda: True)
    monkeypatch.setattr(tr, "_is_narration_suppressed", lambda: False)
    tr._last_catalog_game = ("Genshin Impact", "原神", 995.0)

    llm_calls: list[dict] = []

    async def _spy_call_activity_guess(**kwargs):
        llm_calls.append(kwargs)
        return None

    monkeypatch.setattr(
        llm_enrichment, "call_activity_guess", _spy_call_activity_guess,
    )

    sleep_calls = {"n": 0}

    async def _fake_sleep(_delay):
        sleep_calls["n"] += 1
        if sleep_calls["n"] > 1:
            raise asyncio.CancelledError()

    async def _fake_to_thread(fn, *args, **kwargs):
        res = fn(*args, **kwargs)
        if fn is tracker_module._catalog_game_capture_allowed:
            privacy["on"] = True
        return res

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(tracker_module.asyncio, "to_thread", _fake_to_thread)

    await tr._activity_guess_loop()

    assert coll.calls == 0
    assert llm_calls == []
    assert tr._last_catalog_game is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_activity_guess_loop_bails_if_privacy_enabled_during_drain_context_prompt(
    monkeypatch,
):
    from main_logic.activity import llm_enrichment

    coll = _StubCollector(_sys_snap(title="原神", process="YuanShen.exe", ts=1005.0))
    tr = UserActivityTracker("Xiao8", collector=coll)
    privacy = {"on": False}
    monkeypatch.setattr(tracker_module, "_privacy_mode_active", lambda: privacy["on"])
    monkeypatch.setattr(tracker_module, "_catalog_game_capture_allowed", lambda: True)
    monkeypatch.setattr(tracker_module, "_proactive_chat_enabled", lambda: True)
    monkeypatch.setattr(tr, "_is_narration_suppressed", lambda: False)
    monkeypatch.setattr(tr, "_refresh_prefs", lambda: None)
    monkeypatch.setattr(
        "utils.language_utils.get_global_language_full", lambda: "zh-CN",
    )

    topic_calls: list[str] = []
    monkeypatch.setattr(
        tr,
        "_process_topic_candidates_if_ready",
        lambda *, lang, now: topic_calls.append(lang),
    )

    llm_calls: list[dict] = []

    async def _spy_call_activity_guess(**kwargs):
        llm_calls.append(kwargs)
        return None

    monkeypatch.setattr(
        llm_enrichment, "call_activity_guess", _spy_call_activity_guess,
    )

    async def _flip_privacy_during_drain():
        privacy["on"] = True

    monkeypatch.setattr(tr, "_drain_context_prompt", _flip_privacy_during_drain)
    monkeypatch.setattr(tr._activity_guess_gate, "should_fire", lambda *a, **k: True)

    sleep_calls = {"n": 0}

    async def _fake_sleep(_delay):
        sleep_calls["n"] += 1
        if sleep_calls["n"] > 1:
            raise asyncio.CancelledError()

    async def _fake_to_thread(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(tracker_module.asyncio, "to_thread", _fake_to_thread)

    await tr._activity_guess_loop()

    assert topic_calls == ["zh-CN"]
    assert llm_calls == []
    assert tr._last_catalog_game is None




