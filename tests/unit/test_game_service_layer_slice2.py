# -*- coding: utf-8 -*-
"""Unit and contract tests for Slice 2 ``services/game/`` modules and thin facades."""

from __future__ import annotations

import ast
import asyncio
import inspect
from pathlib import Path
import re
from types import SimpleNamespace
import typing

import pytest

from main_routers.game_router import _drawing_guess_svg as gr_dg_svg
from main_routers.game_router import _drawing_guess_words as gr_dg_words
from main_routers.game_router import drawing_guess as gr_dg
from main_routers.game_router import postgame as gr_postgame
import importlib

svc_game = importlib.import_module("services.game")
from services.game import drawing_guess_svg as svc_dg_svg
from services.game import drawing_guess_words as svc_dg_words
from services.game import postgame as svc_postgame

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_GAME_DIR = REPO_ROOT / "services" / "game"
FORBIDDEN_SERVICE_ROOTS = frozenset(
    {
        "fastapi",
        "starlette",
        "main_routers",
        "main_logic",
        "app",
        "plugin",
        "nekopower",
    }
)
GAME_SPECIFIC_TERM_RE = re.compile(r"足球|比分|射门|乌龙|抢断|进球|防守")


def _iter_imported_modules(tree: ast.AST) -> list[str]:
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                imported.append(node.module)
    return imported


def test_slice2_services_are_layer_pure_and_postgame_is_game_agnostic() -> None:
    """AST & cross-module prompt guards for Slice 2 service modules."""
    for filename in ("postgame.py", "drawing_guess_words.py", "drawing_guess_svg.py"):
        path = SERVICES_GAME_DIR / filename
        assert path.exists(), f"missing Slice 2 service module {filename}"
        tree = ast.parse(path.read_bytes(), filename=str(path))
        for mod_name in _iter_imported_modules(tree):
            root = mod_name.split(".", 1)[0]
            assert root not in FORBIDDEN_SERVICE_ROOTS, (
                f"{filename} imports forbidden module {mod_name!r}"
            )
            assert not mod_name.startswith("services.knowledge"), (
                f"{filename} must not import {mod_name!r}"
            )

    for rel in ("services/game/postgame.py", "main_routers/game_router/postgame.py"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert GAME_SPECIFIC_TERM_RE.search(text) is None, (
            f"cross-module postgame file {rel} contains game-specific terminology"
        )


def test_slice2_facades_preserve_shared_identity_exports_and_type_hints() -> None:
    """Verify shared singletons, public package exports, and runtime type hints."""
    assert gr_postgame._postgame_nudge_tasks is svc_postgame._postgame_nudge_tasks
    assert gr_dg._drawing_guess_sessions is svc_dg_words._drawing_guess_sessions
    assert gr_dg.DrawingGuessWord is svc_dg_words.DrawingGuessWord
    assert gr_dg.WORDS is svc_dg_words.WORDS
    assert gr_dg._WORD_BY_ID is svc_dg_words._WORD_BY_ID
    assert gr_dg._normalize_locale is gr_dg_words._normalize_locale
    assert gr_dg_words._normalize_locale is svc_dg_words._normalize_locale

    for export_name in (
        "normalize_postgame_options",
        "build_game_postgame_context_text",
        "build_game_postgame_realtime_nudge_instruction",
        "build_game_postgame_event",
        "build_postgame_context_snapshot",
        "game_voice_lease_release_needed",
        "DrawingGuessWord",
        "WORDS",
        "normalize_drawing_guess_locale",
        "matches_drawing_guess_word",
        "extract_drawing_guess_word",
        "guard_drawing_guess_hidden_answer",
        "new_drawing_guess_word_cycle",
        "pick_drawing_guess_round_words",
        "sanitize_drawing_guess_svg",
        "sanitize_drawing_guess_plan",
        "render_drawing_guess_plan_to_svg",
        "validated_drawing_guess_from_plan",
        "build_drawing_guess_memory_summary",
    ):
        assert hasattr(svc_game, export_name), (
            f"services.game missing export {export_name}"
        )

    for mod in (
        gr_postgame,
        gr_dg,
        gr_dg_words,
        gr_dg_svg,
        svc_postgame,
        svc_dg_words,
        svc_dg_svg,
    ):
        for name, obj in vars(mod).items():
            if (
                inspect.isfunction(obj)
                and getattr(obj, "__module__", "") == mod.__name__
            ):
                hints = typing.get_type_hints(obj)
                assert isinstance(hints, dict), (
                    f"{mod.__name__}.{name} failed get_type_hints"
                )


@pytest.mark.asyncio
async def test_postgame_facade_late_binding_sentinels(monkeypatch) -> None:
    """Confirm monkeypatches on ``main_routers.game_router.postgame`` reach service execution."""
    archive = {
        "game_type": "demo",
        "session_id": "s-sentinel",
        "lanlan_name": "Lan",
        "summary": "round finished",
        "ended_at": "100",
        "last_full_dialogues": [],
    }
    seen_locales: list[str] = []

    def _sentinel_locale(_archive: dict) -> str:
        seen_locales.append("zh-TW")
        return "zh-TW"

    monkeypatch.setattr(gr_postgame, "_archive_prompt_language", _sentinel_locale)
    ctx_text = gr_postgame._build_game_postgame_context_text(archive)
    nudge_text = gr_postgame._build_game_postgame_realtime_nudge_instruction(
        archive, {"max_chars": 40}
    )
    event = gr_postgame._build_game_postgame_event("demo", archive, {"max_chars": 40})
    assert seen_locales == ["zh-TW", "zh-TW", "zh-TW"]
    assert ctx_text and nudge_text and event["kind"] == "postgame"

    # Speech cancel hook late binding
    pushed: list[str] = []

    async def _sentinel_cancel(_mgr, **kwargs) -> None:
        pushed.append(kwargs["speech_correlation_id"])

    monkeypatch.setattr(gr_postgame, "_push_game_speech_cancel", _sentinel_cancel)
    await gr_postgame._cancel_route_game_speech(
        {
            "lanlan_name": "Lan",
            "game_type": "demo",
            "session_id": "s-1",
            "_sdk_active_speech_correlation_ids": ["c1", "c2"],
        },
        None,
    )
    assert pushed == ["c2", "c1"]

    # Replacement route check reads patched _game_route_states
    source = {"lanlan_name": "Lan", "game_route_active": False}
    peer = {"lanlan_name": "Lan", "game_route_active": True}
    monkeypatch.setattr(gr_postgame, "_game_route_states", {("Lan", "demo"): peer})
    assert gr_postgame._postgame_replacement_route_active(source) is True

    # Lock timeout constant late binding
    held_lock = asyncio.Lock()
    await held_lock.acquire()
    monkeypatch.setattr(gr_postgame, "_get_supersede_lock", lambda _name: held_lock)
    monkeypatch.setattr(gr_postgame, "_POSTGAME_DELIVERY_LOCK_TIMEOUT_SECONDS", 0.01)
    with pytest.raises(TimeoutError):
        async with gr_postgame._postgame_delivery_guard(source):
            pass
    held_lock.release()

    # Finalize inner hook late binding
    inner_calls: list[str] = []

    async def _sentinel_inner(state: dict, *, reason: str) -> dict:
        inner_calls.append(reason)
        return {
            "exit_reason": reason,
            "game_session_closed": False,
            "debug_log_ended": True,
        }

    monkeypatch.setattr(
        gr_postgame, "_finalize_game_route_state_inner", _sentinel_inner
    )
    fin_state: dict = {"game_type": "demo", "session_id": "s-fin", "lanlan_name": "Lan"}
    fin_res = await gr_postgame._finalize_game_route_state(
        fin_state, reason="unit_done"
    )
    assert inner_calls == ["unit_done"]
    assert fin_res["exit_reason"] == "unit_done"


@pytest.mark.asyncio
async def test_drawing_guess_facade_late_binding_sentinels(monkeypatch) -> None:
    """Confirm monkeypatches on ``drawing_guess`` facade reach sunk service helpers."""
    sentinel_session = {
        "lanlan_name": "Lan",
        "session_id": "s-dg",
        "last_activity": 0.0,
    }
    fake_store = {gr_dg._session_key("Lan", "s-dg"): sentinel_session}
    monkeypatch.setattr(gr_dg, "_drawing_guess_sessions", fake_store)

    found, err = gr_dg._require_session({"lanlan_name": "Lan", "session_id": "s-dg"})
    assert err is None
    assert found is sentinel_session

    sentinel_session["last_activity"] = 0.0
    gr_dg._cleanup_sessions(now=gr_dg.SESSION_TTL_SECONDS + 5.0)
    assert fake_store == {}

    monkeypatch.setattr(gr_dg, "VISION_GUESS_MAX_DATA_URL_CHARS", 10)
    assert gr_dg._bounded_vision_image_data_url("12345678901") is None
    assert gr_dg._bounded_vision_image_data_url("1234567890") == "1234567890"

    monkeypatch.setattr(
        gr_dg, "get_drawing_guess_scene_premise", lambda ev: f"premise:{ev}"
    )
    monkeypatch.setattr(
        gr_dg, "get_drawing_guess_event_roles", lambda ev: {"event": ev}
    )
    assert gr_dg._drawing_guess_scene_premise("hint") == "premise:hint"
    assert gr_dg._drawing_guess_event_roles("hint") == {"event": "hint"}

    posted: list[tuple[str, str]] = []

    async def _sentinel_post(name: str, summary: str) -> dict:
        posted.append((name, summary))
        return {"status": "written", "source": "sentinel"}

    monkeypatch.setattr(gr_dg, "_post_drawing_guess_memory_summary", _sentinel_post)
    mem_session = {
        "lanlan_name": "Lan",
        "session_id": "s-mem",
        "memory_consent": "summary",
        "ai_word_id": "apple",
        "user_score": 1,
        "ai_score": 1,
    }
    mem_res = await gr_dg._maybe_write_drawing_guess_memory_summary(
        session=mem_session,
        locale="en",
        character_name="Lan",
        correct=True,
        answer=gr_dg._WORD_BY_ID["cat"],
        guessed_word=gr_dg._WORD_BY_ID["cat"],
        attempts=1,
    )
    assert mem_res["status"] == "written"
    assert len(posted) == 1 and posted[0][0] == "Lan"


def test_postgame_service_options_signals_context_and_voice_lease() -> None:
    """Exercise ``services.game.postgame`` pure domain helpers directly."""
    opts_skip = svc_postgame.normalize_postgame_options(
        {"enabled": True}, reason="heartbeat_timeout"
    )
    assert opts_skip["enabled"] is False
    opts_forced = svc_postgame.normalize_postgame_options(
        {
            "enabled": True,
            "forceOnSkipReason": True,
            "includeLastDialogues": 999,
            "maxChars": 5,
            "minIdleSecs": 99.0,
            "triggerVoice": False,
        },
        reason="heartbeat_timeout",
    )
    assert opts_forced["enabled"] is True
    assert opts_forced["include_last_dialogues"] == 50
    assert opts_forced["max_chars"] == 20
    assert opts_forced["min_idle_secs"] == 30.0
    assert opts_forced["trigger_voice"] is False
    assert (
        svc_postgame.normalize_postgame_options({"mode": "off"}, reason="normal")[
            "enabled"
        ]
        is False
    )
    assert (
        svc_postgame.normalize_postgame_options(False, reason="normal")["enabled"]
        is False
    )

    archive = {
        "game_type": "puzzle",
        "session_id": "s-pg",
        "lanlan_name": "Lan",
        "user_language": "zh-TW",
        "summary": "puzzle finished",
        "created_at": 1_700_000_000,
        "ended_at": 1_700_000_120,
        "finalScore": {"player": 3, "ai": 2},
        "game_context_organizer": {"last_organized_id": "d1", "degraded": False},
        "full_dialogues": [
            {"id": "d1", "type": "user", "text": "old line"},
            {
                "id": "d2",
                "type": "user",
                "text": "nice round",
                "control": {"mood": "happy"},
            },
            {
                "id": "d3",
                "type": "assistant",
                "line": "good game!",
                "control": {"difficulty": "normal"},
            },
        ],
        "last_full_dialogues": [
            {
                "id": "d2",
                "type": "user",
                "text": "nice round",
                "control": {"mood": "happy"},
            },
            {
                "id": "d3",
                "type": "assistant",
                "line": "good game!",
                "control": {"difficulty": "normal"},
            },
        ],
    }
    signals = svc_postgame._postgame_last_signals(archive)
    assert signals == {
        "last_user_text": "nice round",
        "last_assistant_line": "good game!",
        "final_mood": "happy",
        "final_difficulty": "normal",
    }
    unorg = svc_postgame._archive_unorganized_dialogues(archive)
    assert [item["id"] for item in unorg] == ["d2", "d3"]

    token_lines: list[str] = []
    svc_postgame._append_token_limited_lines(
        token_lines, "HEAD", ["short", "word " * 200], max_tokens=12
    )
    assert token_lines[0] == "HEAD" and len(token_lines) == 2

    ctx = svc_postgame.build_game_postgame_context_text(archive)
    assert "puzzle" in ctx and "good game!" in ctx
    nudge = svc_postgame.build_game_postgame_realtime_nudge_instruction(
        archive, {"max_chars": 50}
    )
    assert "50" in nudge and "puzzle finished" in nudge
    event = svc_postgame.build_game_postgame_event("puzzle", archive, {"max_chars": 50})
    assert event["kind"] == "postgame" and event["finalMood"] == "happy"

    assert (
        svc_postgame._postgame_context_request_id(archive) == "puzzle:s-pg:1700000120"
    )
    assert svc_postgame._postgame_context_request_id({"game_type": "puzzle"}) is None

    snapshot = svc_postgame.build_postgame_context_snapshot(
        {
            "preGameContext": {"mood": "cheerful"},
            "mode": "DUEL",
            "game_context_summary": "close match",
        }
    )
    assert snapshot["pre_game_context"] == {"mood": "cheerful"}
    assert snapshot["mode"] == "duel"

    assert svc_postgame.game_voice_lease_release_needed(SimpleNamespace()) is True
    assert (
        svc_postgame.game_voice_lease_release_needed(
            SimpleNamespace(_voice_lease_owner="game")
        )
        is True
    )
    assert (
        svc_postgame.game_voice_lease_release_needed(
            SimpleNamespace(_voice_lease_owner="core")
        )
        is False
    )
    suspended_mgr = SimpleNamespace(
        _voice_lease_owner="core",
        _asr_runtime=SimpleNamespace(
            _asr_lifecycle=SimpleNamespace(
                snapshot=SimpleNamespace(state=SimpleNamespace(value="suspended"))
            )
        ),
    )
    assert svc_postgame.game_voice_lease_release_needed(suspended_mgr) is True


@pytest.mark.asyncio
async def test_postgame_service_delivery_cancellation_and_finalize_or_merge() -> None:
    """Verify postgame delivery cleanup on cancellation and finalize OR-merge semantics."""
    # 1. Text-bubble cancellation still fires PROACTIVE_DONE and closes captured postgame session
    closed_sessions: list[str] = []
    fired_events: list[str] = []
    game_sessions: dict[str, dict] = {}
    create_locks: dict[str, asyncio.Lock] = {}
    started = asyncio.Event()

    class _FakeSession:
        async def close(self) -> None:
            closed_sessions.append("closed")

    async def _cancelling_chat(
        game_type,
        session_id,
        event,
        *,
        allow_postgame,
        postgame_snapshot,
        postgame_meta_out,
        prompt_locale,
    ):
        _ = (game_type, event, allow_postgame, postgame_snapshot, prompt_locale)
        cache_sid = f"{session_id}::postgame::1"
        entry = {"lanlan_name": "Lan", "session": _FakeSession()}
        key = f"Lan:{game_type}:{cache_sid}"
        game_sessions[key] = entry
        create_locks[key] = asyncio.Lock()
        postgame_meta_out["_postgame_entry"] = entry
        postgame_meta_out["_postgame_cache_session_id"] = cache_sid
        started.set()
        await asyncio.sleep(10)

    class _FakeMgr:
        current_speech_id = "sp-1"
        state = object()

        async def prepare_proactive_delivery(self, *, min_idle_secs=0.0):
            return True

        async def finish_proactive_delivery(self, line, *, expected_speech_id=None):
            return True

    archive = {
        "game_type": "demo",
        "session_id": "s1",
        "lanlan_name": "Lan",
        "ended_at": "1",
    }
    task = asyncio.create_task(
        svc_postgame._deliver_postgame_text_bubble(
            "demo",
            "s1",
            _FakeMgr(),
            archive,
            {"max_chars": 40},
            run_game_chat_fn=_cancelling_chat,
            fire_proactive_phase2_fn=lambda _sm: asyncio.sleep(
                0, result=fired_events.append("phase2")
            ),
            fire_proactive_done_fn=lambda _sm: asyncio.sleep(
                0, result=fired_events.append("done")
            ),
            game_session_key_fn=lambda lan, gt, sid: f"{lan}:{gt}:{sid}",
            game_sessions=game_sessions,
            game_session_create_locks=create_locks,
        )
    )
    await asyncio.wait_for(started.wait(), timeout=2.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fired_events == ["phase2", "done"]
    assert closed_sessions == ["closed"]
    assert game_sessions == {}
    assert create_locks == {}

    # 2. Finalize OR-merge closes session if a late caller requests close_game_session=True
    inner_runs = 0
    closed_calls: list[tuple[str, str, str]] = []

    async def _fake_inner(state: dict, *, reason: str) -> dict:
        nonlocal inner_runs
        inner_runs += 1
        return {
            "archive": {},
            "archive_memory": {"ok": True},
            "game_session_closed": False,
            "debug_log_ended": True,
            "exit_reason": reason,
            "realtime_restore": {},
            "postgame_context_snapshot": {},
        }

    async def _fake_close(gt: str, sid: str, lan: str) -> bool:
        closed_calls.append((gt, sid, lan))
        return True

    state: dict = {"game_type": "demo", "session_id": "s2", "lanlan_name": "Lan"}
    first = await svc_postgame._finalize_game_route_state(
        state,
        reason="r1",
        close_game_session=False,
        finalize_inner_fn=_fake_inner,
        close_and_remove_session_fn=_fake_close,
    )
    assert first["game_session_closed"] is False
    second = await svc_postgame._finalize_game_route_state(
        state,
        reason="r2",
        close_game_session=True,
        finalize_inner_fn=_fake_inner,
        close_and_remove_session_fn=_fake_close,
    )
    assert inner_runs == 1
    assert second["game_session_closed"] is True
    assert closed_calls == [("demo", "s2", "Lan")]


def test_drawing_guess_words_service_matching_negation_cycle_and_transitions() -> None:
    """Exercise ``services.game.drawing_guess_words`` directly without router imports."""
    assert svc_dg_words.normalize_drawing_guess_locale("zh-Hant") == "zh-TW"
    assert svc_dg_words.normalize_drawing_guess_locale("zh-HK") == "zh-TW"
    assert svc_dg_words.normalize_drawing_guess_locale("zh") == "zh-CN"
    assert svc_dg_words.normalize_drawing_guess_locale("ja-JP") == "ja"
    assert svc_dg_words.normalize_drawing_guess_locale("unknown") == "en"

    cat = svc_dg_words._WORD_BY_ID["cat"]
    car = svc_dg_words._WORD_BY_ID["car"]
    dog = svc_dg_words._WORD_BY_ID["dog"]

    assert svc_dg_words.matches_drawing_guess_word("小 猫", cat) is True
    assert svc_dg_words.matches_drawing_guess_word("猫吗", cat) is True
    assert svc_dg_words.matches_drawing_guess_word("火车", car) is False
    assert svc_dg_words.matches_drawing_guess_word("热狗", dog) is False
    assert svc_dg_words.matches_drawing_guess_word("not a cat", cat) is False
    assert svc_dg_words.matches_drawing_guess_word("不是猫", cat) is False
    assert svc_dg_words.matches_drawing_guess_word("猫じゃない", cat) is False
    assert svc_dg_words.matches_drawing_guess_word("고양이가 아니야", cat) is False
    assert svc_dg_words.matches_drawing_guess_word("고양이 아닌가요?", cat) is True

    # Output leak guard must still block negated mentions of the hidden answer
    session = {"phase": "user_guessing", "ai_word_id": "cat"}
    guarded_line, leaked = svc_dg_words.guard_drawing_guess_hidden_answer(
        "It is definitely not a cat!",
        session=session,
    )
    assert leaked is True and guarded_line == ""
    allowed_line, leaked_reveal = svc_dg_words.guard_drawing_guess_hidden_answer(
        "The answer is cat!",
        session=session,
        allow_answer_reveal=True,
    )
    assert leaked_reveal is False and allowed_line == "The answer is cat!"

    assert svc_dg_words.extract_drawing_guess_word("I guess cat") == cat
    assert svc_dg_words._is_hint_request("给点提示") is True
    assert svc_dg_words._is_direct_answer_request("tell me the answer") is True
    assert svc_dg_words._is_ai_retry_hint("再猜一次") is True

    # Two-pool anti-repeat cycle and rollover
    cycle = svc_dg_words.new_drawing_guess_word_cycle()
    assert len(cycle["pool1"]) == svc_dg_words.WORD_DEDUP_POOL_SIZE
    assert not (set(cycle["pool1"]) & set(cycle["pool2"]))
    assert set(cycle["pool1"]) | set(cycle["pool2"]) == set(svc_dg_words._WORD_IDS)

    ai_word, user_opts = svc_dg_words.pick_drawing_guess_round_words(cycle)
    assert len(user_opts) == svc_dg_words.USER_DRAW_OPTION_COUNT
    assert ai_word.id not in {w.id for w in user_opts}

    # Choose word and transition recovery
    round_session: dict = {
        "round_id": "r-1",
        "phase": "word_picking",
        "ai_word_id": ai_word.id,
        "user_word_options": [w.id for w in user_opts],
        "word_cycle": cycle,
        "user_score": 1,
    }
    svc_dg_words._store_user_guess_transition_result(
        round_session, "en", {"ok": True, "correct": True, "phase": "word_picking"}
    )
    recovered_zh = svc_dg_words._user_guess_transition_result(
        round_session,
        "zh-CN",
        localized_line_fn=lambda loc, key: f"{loc}:{key}",
    )
    assert recovered_zh is not None
    assert recovered_zh["message"] == "zh-CN:user_correct"
    assert recovered_zh["answer"]["id"] == ai_word.id

    chosen = svc_dg_words._choose_word_for_session(
        {"word_id": user_opts[0].id},
        round_session,
        "en",
    )
    assert chosen["ok"] is True
    assert round_session["phase"] == "user_drawing"
    assert round_session["user_word_id"] == user_opts[0].id


@pytest.mark.asyncio
async def test_drawing_guess_svg_service_sanitize_plan_and_memory_summary() -> None:
    """Exercise ``services.game.drawing_guess_svg`` SVG, plan, and memory summary logic."""
    apple = svc_dg_words._WORD_BY_ID["apple"]

    ok_svg, ok_reason = svc_dg_svg.sanitize_drawing_guess_svg(
        '<svg viewBox="0 0 240 180"><circle cx="120" cy="90" r="40" fill="#e53935"/></svg>',
        apple,
    )
    assert ok_svg is not None and ok_reason == "ok"

    repaired_svg, repaired_reason = svc_dg_svg.sanitize_drawing_guess_svg(
        '<svg viewBox="0 0 240 180"><circle cx="120" cy="90" r="40" fill="#e53935"></svg>',
        apple,
    )
    assert repaired_svg is not None and repaired_reason == "ok_repaired_xml"

    stripped_svg, stripped_reason = svc_dg_svg.sanitize_drawing_guess_svg(
        '<svg viewBox="0 0 240 180"><defs><linearGradient/></defs>'
        '<circle cx="120" cy="90" r="40" fill="#e53935"/></svg>',
        apple,
    )
    assert (
        stripped_svg is not None and stripped_reason == "ok_repaired_external_reference"
    )

    bad_event, bad_event_reason = svc_dg_svg.sanitize_drawing_guess_svg(
        '<svg viewBox="0 0 240 180"><circle cx="120" cy="90" r="40" onclick="alert(1)"/></svg>',
        apple,
    )
    assert bad_event is None and bad_event_reason == "svg_event_attr_disallowed"

    leaked_svg, leak_reason = svc_dg_svg.sanitize_drawing_guess_svg(
        '<svg viewBox="0 0 240 180" data-note="apple"><circle cx="120" cy="90" r="40"/></svg>',
        apple,
    )
    assert leaked_svg is None and leak_reason == "svg_answer_leak"

    raw_plan = {
        "version": 1,
        "width": 800,
        "height": 600,
        "background": "#fffdfa",
        "elements": [
            {
                "type": "circle",
                "cx": 400,
                "cy": 300,
                "r": 120,
                "strokeWidth": 6,
                "fill": "#e53935",
            },
            {
                "type": "path",
                "d": "M 400 180 C 410 140 440 130 460 150",
                "stroke": "#2e7d32",
            },
        ],
    }
    drawing, plan_reason = svc_dg_svg.validated_drawing_guess_from_plan(
        raw_plan, word=apple, source="unit"
    )
    assert plan_reason == "ok" and drawing is not None
    assert drawing["plan"]["elements"][0]["stroke_width"] == 6
    assert drawing["svg"].startswith(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 600"'
    )

    invalid_plan, invalid_reason = svc_dg_svg.sanitize_drawing_guess_plan(
        {
            "version": 1,
            "width": 800,
            "height": 600,
            "background": "#ffffff",
            "elements": [
                {
                    "type": "line",
                    "x1": 10,
                    "y1": 10,
                    "x2": 100,
                    "y2": 100,
                    "fill": "#ff0000",
                }
            ],
        }
    )
    assert (
        invalid_plan is None
        and invalid_reason == "drawing_plan_open_shape_fill_disallowed:0"
    )

    # Memory summary localization and sanitization
    summary_session = {
        "lanlan_name": "Lan",
        "session_id": "s-sum",
        "ai_word_id": "apple",
        "user_score": 1,
        "ai_score": 0,
        "memory_consent": "summary",
    }
    for locale in ("zh-CN", "zh-TW", "en", "ja", "ko", "ru", "pt", "es"):
        text = svc_dg_svg.build_drawing_guess_memory_summary(
            session=summary_session,
            locale=locale,
            character_name="Lan",
            correct=False,
            answer=svc_dg_words._WORD_BY_ID["cat"],
            guessed_word=svc_dg_words._WORD_BY_ID["dog"],
            attempts=2,
        )
        assert text and "Lan" in text

    cleaned = svc_dg_svg._sanitize_memory_summary_text(
        "hello <svg><circle/></svg> data:image/png;base64,AAAA <b>world</b>"
    )
    assert "[drawing omitted]" in cleaned
    assert "[image omitted]" in cleaned
    assert "<b>" not in cleaned

    # Direct async summary post with injected HTTP client
    posted_urls: list[str] = []

    class _FakeResponse:
        content = b'{"count": 1}'
        is_success = True
        status_code = 200

        def json(self) -> dict:
            return {"count": 1}

    class _FakeClient:
        async def post(self, url: str, **_kwargs):
            posted_urls.append(url)
            return _FakeResponse()

    res = await svc_dg_svg._post_drawing_guess_memory_summary(
        "Lan",
        "played a round",
        http_client_getter=lambda: _FakeClient(),
        memory_server_port=48915,
    )
    assert res == {"status": "written", "source": "memory_server_cache", "count": 1}
    assert posted_urls == ["http://127.0.0.1:48915/cache/Lan"]


def test_drawing_guess_svg_sanitize_model_svg_patch_penetration(monkeypatch):
    from main_routers.game_router import drawing_guess

    # 替换嵌套 helper _sanitize_model_svg
    def dummy_sanitize(*args, **kwargs):
        return None, "patched_reason"

    monkeypatch.setattr(drawing_guess, "_sanitize_model_svg", dummy_sanitize)

    plan = {
        "version": 1,
        "width": 800,
        "height": 600,
        "background": "#eef8ff",
        "elements": [
            {
                "type": "circle",
                "cx": 400,
                "cy": 300,
                "r": 100,
                "fill": "#ffff00",
                "stroke": "#000000",
                "stroke_width": 2,
                "opacity": 0.5,
            }
        ],
    }
    from services.game.drawing_guess_words import DrawingGuessWord

    word = DrawingGuessWord("test_word", "test_category", {})

    # 经 drawing_guess 调用父函数 _validated_drawing_from_plan
    result, reason = drawing_guess._validated_drawing_from_plan(
        plan, word=word, source="test"
    )
    assert reason == "drawing_plan_svg_patched_reason"


def test_drawing_guess_words_word_aliases_patch_penetration(monkeypatch):
    from main_routers.game_router import drawing_guess

    # 替换嵌套 helper _word_aliases
    def dummy_aliases(*args, **kwargs):
        return {"patched_alias"}

    monkeypatch.setattr(drawing_guess, "_word_aliases", dummy_aliases)

    from services.game.drawing_guess_words import DrawingGuessWord

    word = DrawingGuessWord("test_word", "test_category", {})

    # 经 drawing_guess 调用父函数 _matches_word
    assert drawing_guess._matches_word("patched_alias", word) is True
    assert drawing_guess._matches_word("test_word", word) is False


def test_drawing_guess_words_guard_hidden_answer_patch_penetration(monkeypatch):
    from main_routers.game_router import drawing_guess

    def dummy_aliases(*args, **kwargs):
        return {"patched_alias"}

    monkeypatch.setattr(drawing_guess, "_word_aliases", dummy_aliases)

    from services.game.drawing_guess_words import DrawingGuessWord

    word = DrawingGuessWord("test_word", "test_category", {})

    line, revealed = drawing_guess._guard_hidden_answer_model_line(
        "this is patched_alias leak", session={}, answer=word
    )
    assert revealed is True

    line2, revealed2 = drawing_guess._guard_hidden_answer_model_line(
        "this is normal leak test_word", session={}, answer=word
    )
    assert revealed2 is False


def test_drawing_guess_svg_is_svg_text_leak_patch_penetration(monkeypatch):
    from main_routers.game_router import drawing_guess

    def dummy_aliases(*args, **kwargs):
        return {"patched_alias"}

    monkeypatch.setattr(drawing_guess, "_word_aliases", dummy_aliases)

    from services.game.drawing_guess_words import DrawingGuessWord

    word = DrawingGuessWord("test_word", "test_category", {})

    assert drawing_guess._is_svg_text_leak("patched_alias", word) is True
    assert drawing_guess._is_svg_text_leak("test_word", word) is False


def test_drawing_guess_models_wrong_word_fallback():
    from main_routers.game_router._drawing_guess_models import _wrong_word
    from services.game.drawing_guess_words import DrawingGuessWord

    # _wrong_word should fallback to random.choice if there are no exact category matches
    word = DrawingGuessWord("mock_word", "mock_category", {})
    fallback = _wrong_word(word)
    assert fallback.id != "mock_word"


def test_drawing_guess_all_wrappers_pass_arguments():
    from main_routers.game_router import drawing_guess
    from services.game.drawing_guess_words import DrawingGuessWord

    word = DrawingGuessWord("apple", "fruit", {})

    # 1. _model_output_mentions_word
    assert drawing_guess._model_output_mentions_word("apple is red", word) is True

    # 2. _mentions_word_alias
    assert drawing_guess._mentions_word_alias("red apple", word) is True

    # 3. _matches_exact_word_alias
    assert drawing_guess._matches_exact_word_alias("red apple", word) is True

    # 4. _extract_user_guess_word
    assert drawing_guess._extract_user_guess_word("red apple").id == "apple"

    # 5. _guard_hidden_answer_model_line
    line, revealed = drawing_guess._guard_hidden_answer_model_line(
        "apple is here", session={}, answer=word
    )
    assert revealed is True

    # 6. _extract_explicit_classifier_guess
    assert (
        drawing_guess._extract_explicit_classifier_guess("red apple", "apple").id
        == "apple"
    )

    # 7. _is_svg_text_leak
    assert drawing_guess._is_svg_text_leak("red apple", word) is True

    # 8. _validated_drawing_from_plan
    plan = {
        "version": 1,
        "width": 800,
        "height": 600,
        "background": "#eef8ff",
        "elements": [
            {
                "type": "circle",
                "cx": 400,
                "cy": 300,
                "r": 100,
                "fill": "#ffff00",
                "stroke": "#000000",
                "stroke_width": 2,
                "opacity": 0.5,
            }
        ],
    }
    result, reason = drawing_guess._validated_drawing_from_plan(
        plan, word=word, source="test"
    )
    assert reason == "ok"


def test_drawing_guess_words_legacy_2_arg_callbacks_patch_penetration(monkeypatch):
    from main_routers.game_router import drawing_guess
    from services.game.drawing_guess_words import DrawingGuessWord

    # 1. 2-arg callback for _matches_exact_word_alias
    monkeypatch.setattr(
        drawing_guess, "_matches_exact_word_alias", lambda text, word: True
    )
    # _extract_user_guess_word will call it with 2 args
    result = drawing_guess._extract_user_guess_word("some_garbage_text")
    assert result is not None

    # 2. 2-arg callback for _model_output_mentions_word
    monkeypatch.setattr(
        drawing_guess, "_model_output_mentions_word", lambda text, word: True
    )
    word = DrawingGuessWord("test_word", "test_category", {})
    line, revealed = drawing_guess._guard_hidden_answer_model_line(
        "safe text", session={}, answer=word
    )
    assert revealed is True


def test_drawing_guess_svg_is_svg_text_leak_legacy_2_arg_callback(monkeypatch):
    from main_routers.game_router import drawing_guess
    from services.game.drawing_guess_words import DrawingGuessWord

    # patch _word_aliases instead to return {"gold"} as requested, but wait, the review said:
    # "patch drawing_guess._word_aliases 返回 {'gold'} 后调用 drawing_guess._sanitize_model_svg(...) 清理含 fill='gold' 的圆"
    monkeypatch.setattr(drawing_guess, "_word_aliases", lambda w: {"gold"})

    word = DrawingGuessWord("test_word", "test_category", {})
    svg_text = '<svg><circle fill="gold"/></svg>'
    svg, reason = drawing_guess._sanitize_model_svg(svg_text, word)
    assert svg is None
    assert reason == "svg_answer_leak"


def test_drawing_guess_svg_text_leak_encoded_attr(monkeypatch):
    from main_routers.game_router import drawing_guess
    from services.game.drawing_guess_words import DrawingGuessWord

    monkeypatch.setattr(drawing_guess, "_word_aliases", lambda w: {"gold"})

    word = DrawingGuessWord("test_word", "test_category", {})

    # Encoded 'gold' -> '&#103;&#111;&#108;&#100;'
    # First, test directly parseable SVG
    svg_text = '<svg><circle fill="&#103;&#111;&#108;&#100;"/></svg>'
    svg, reason = drawing_guess._sanitize_model_svg(svg_text, word)
    assert svg is None
    assert reason == "svg_answer_leak"

    # Second, test SVG needing repair
    svg_text_repair = '<svg><circle fill="&#103;&#111;&#108;&#100;"></svg>'
    svg_repair, reason_repair = drawing_guess._sanitize_model_svg(svg_text_repair, word)
    assert svg_repair is None
    assert reason_repair == "svg_answer_leak"


def test_drawing_guess_svg_normalize_drawing_plan_number_overflow():
    from services.game.drawing_guess_svg import _normalize_drawing_plan_number
    import pytest

    with pytest.raises(ValueError, match="drawing_plan_number_out_of_range"):
        _normalize_drawing_plan_number(10**309, field="cx", minimum=0.0, maximum=800.0)


def test_drawing_guess_svg_normalize_drawing_plan_number_rounding_idempotency():
    from services.game.drawing_guess_svg import _normalize_drawing_plan_number

    # stroke_width=0.563 -> max 32.0, min 0.0 -> valid
    # wait, review said:
    # x1=0.2815, min_value=0.0, max_value=800.0 (or something) -> rounds to 0.282?
    # No, if min is e.g. 0.2815 and we round... wait, let's just test what the review specified:
    # "stroke_width=0.563, x1=0.2815"
    assert (
        _normalize_drawing_plan_number(
            0.563, field="stroke_width", minimum=0.563, maximum=32.0
        )
        == 0.563
    )
    assert (
        _normalize_drawing_plan_number(
            0.2815, field="x1", minimum=0.2815, maximum=800.0
        )
        == 0.282
    )


def test_drawing_guess_words_extract_user_guess_word_explicit_word_aliases():
    from main_routers.game_router import drawing_guess

    # Use standard text "apple" which normally matches "apple"
    # But if word_aliases_fn=lambda _: set(), it should return None
    assert (
        drawing_guess._extract_user_guess_word("apple", word_aliases_fn=lambda _: set())
        is None
    )

    # Normally it should extract apple
    from services.game.drawing_guess_words import _WORD_BY_ID

    assert drawing_guess._extract_user_guess_word("apple").id == "apple"
