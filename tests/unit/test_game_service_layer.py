# -*- coding: utf-8 -*-
"""Unit tests for ``services/game/`` domain logic and thin ``game_router`` facades."""

from __future__ import annotations

import ast
import asyncio
from contextlib import closing
import inspect
import logging
import sqlite3
import sys
import threading
import typing
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

from main_routers.game_router import _shared as gr_shared
from main_routers.game_router import author_prompt as gr_author_prompt
from main_routers.game_router import badminton_scores as gr_scores
from main_routers.game_router import balance as gr_balance
from main_routers.game_router import char_info as gr_char_info
from main_routers.game_router import game_context as gr_context
from main_routers.game_router import memory_policy as gr_memory_policy
from main_routers.game_router import passive_guard_decision as gr_pgd
from main_routers.game_router import visible_events as gr_visible
from main_routers.system_router import _shared as system_shared
from services.game import author_prompt as svc_author_prompt
from services.game import badminton_scores as svc_scores
from services.game import balance as svc_balance
from services.game import character_info as svc_char_info
from services.game import common as svc_common
from services.game import context as svc_context
from services.game import memory_policy as svc_memory_policy
from services.game import passive_guard_decision as svc_pgd
from services.game import visible_events as svc_visible

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_GAME_DIR = REPO_ROOT / "services" / "game"
FORBIDDEN_SERVICE_ROOTS = frozenset({
    "fastapi",
    "starlette",
    "main_routers",
    "main_logic",
    "app",
    "plugin",
    "nekopower",
})


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _FakeAuthorizedRequest:
    method = "POST"
    base_url = "http://testserver/"
    url = SimpleNamespace(path="/api/game/badminton/leaderboard")

    def __init__(self, payload, *, content_type: str = "application/json") -> None:
        self._payload = payload
        self.headers = Headers({
            "content-type": content_type,
            "origin": "http://testserver",
            "x-csrf-token": system_shared.AUTOSTART_CSRF_TOKEN,
        })

    async def json(self):
        return self._payload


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


def test_services_game_modules_are_framework_and_layer_pure() -> None:
    """AST guard: ``services/game/`` must stay free of web/router/upper-layer imports."""
    py_files = sorted(SERVICES_GAME_DIR.rglob("*.py"))
    assert len(py_files) >= 10
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for mod_name in _iter_imported_modules(tree):
            root = mod_name.split(".", 1)[0]
            assert root not in FORBIDDEN_SERVICE_ROOTS, (
                f"{py_file.name} imports forbidden module {mod_name!r}"
            )
            assert not mod_name.startswith("services.knowledge"), (
                f"{py_file.name} must not import {mod_name!r}"
            )


def test_sunk_router_facades_preserve_shared_state_identity_and_type_hints() -> None:
    """Ensure shared containers stay identical and runtime type hints resolve cleanly."""
    assert gr_scores._badminton_recent_score_sessions is svc_scores._badminton_recent_score_sessions
    assert gr_scores._BADMINTON_LEGACY_SCORES_DB_PATH == (
        REPO_ROOT / "main_routers" / "badminton_scores.db"
    )
    assert svc_scores._BADMINTON_LEGACY_SCORES_DB_PATH == (
        REPO_ROOT / "main_routers" / "badminton_scores.db"
    )

    facade_modules = (
        gr_shared,
        gr_scores,
        gr_memory_policy,
        gr_visible,
        gr_balance,
        gr_char_info,
        gr_context,
        gr_author_prompt,
        gr_pgd,
    )
    for mod in facade_modules:
        for name, obj in vars(mod).items():
            if inspect.isfunction(obj) and getattr(obj, "__module__", "") == mod.__name__:
                hints = typing.get_type_hints(obj)
                assert isinstance(hints, dict), f"{mod.__name__}.{name} failed get_type_hints"


def test_common_helpers_and_injected_logger() -> None:
    """Pure common helpers normalize inputs and respect injected logger without raw leaks."""
    assert svc_common._strip_json_fence('prefix ```json\n{"a": 1}\n``` suffix') == '{"a": 1}'
    assert svc_common._normalize_short_text("  hello\n\tworld  ", max_chars=8) == "hello wo"
    assert svc_common._is_repeated_neko_invite("一起踢球吧！", "一起踢球吧") is True
    assert svc_common._is_repeated_neko_invite("换个话题", "一起踢球吧") is False
    assert svc_common._coerce_payload_bool("yes") is True
    assert svc_common._coerce_payload_bool("off") is False
    assert svc_common._coerce_payload_bool("maybe") is None
    assert svc_common._coerce_payload_float("3.5") == 3.5
    assert svc_common._coerce_payload_float("nan") is None

    custom_logger = logging.getLogger("test.services.game.common.isolated")
    handler = _ListHandler()
    custom_logger.addHandler(handler)
    custom_logger.setLevel(logging.INFO)
    custom_logger.propagate = False
    try:
        svc_common._log_game_debug_material(
            "unit_check",
            {"secret": "PRIVATE_TEXT_XYZ"},
            game_type="badminton",
            session_id="s-1",
            character_name="Lan",
            source="unit",
            log=custom_logger,
        )
    finally:
        custom_logger.removeHandler(handler)

    assert len(handler.records) == 1
    msg = handler.records[0].getMessage()
    assert "unit_check" in msg
    assert "PRIVATE_TEXT_XYZ" not in msg


@pytest.mark.asyncio
async def test_badminton_scores_service_persistence_ranking_antitamper_and_thread_offload(tmp_path) -> None:
    """Exercise ``services.game.badminton_scores`` directly including worker-thread offload."""
    db_path = tmp_path / "scores.db"
    # Pre-seed an older table missing mode & shot-count columns to verify schema migration.
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE badminton_scores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                lanlan_name TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL,
                streak INTEGER NOT NULL,
                max_distance_px REAL NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO badminton_scores (session_id, lanlan_name, score, streak, max_distance_px) "
            "VALUES ('old-1', 'OldPlayer', 30, 3, 120.0)"
        )
        conn.commit()

    main_tid = threading.get_ident()
    seen_threads: list[int] = []

    def _open_db(game_type="badminton"):
        seen_threads.append(threading.get_ident())
        return svc_scores._open_badminton_scores_db(
            game_type,
            db_path_override=db_path,
        )

    def _insert(data, *, game_type="badminton"):
        seen_threads.append(threading.get_ident())
        return svc_scores._badminton_insert_score(data, game_type=game_type, open_db_fn=_open_db)

    sessions_backup = dict(svc_scores._badminton_recent_score_sessions)
    svc_scores._badminton_recent_score_sessions.clear()
    try:
        svc_scores._remember_badminton_score_session(
            "Lan",
            "sess-ok",
            "duel",
            {"score": 50, "streak": 4, "max_distance_px": 250.0},
        )

        # Tampered totals must be rejected before insert.
        tampered = await svc_scores.asubmit_badminton_score(
            "badminton",
            {
                "session_id": "sess-ok",
                "lanlan_name": "Lan",
                "mode": "duel",
                "score": 999,
                "streak": 4,
                "max_distance_px": 250.0,
            },
            insert_score_fn=_insert,
        )
        assert tampered == {"ok": False, "reason": "invalid_session"}
        assert seen_threads == []

        # Valid submission runs off the event loop and consumes the session.
        submitted = await svc_scores.asubmit_badminton_score(
            "badminton",
            {
                "session_id": "sess-ok",
                "lanlan_name": "Lan",
                "mode": "duel",
                "score": 50,
                "streak": 4,
                "max_distance_px": 250.0,
            },
            insert_score_fn=_insert,
        )
        assert submitted == {
            "ok": True,
            "rank": 1,
            "total_players": 2,
            "is_personal_best": True,
        }
        assert seen_threads and all(tid != main_tid for tid in seen_threads)

        # Replay of consumed session is rejected.
        replay = await svc_scores.asubmit_badminton_score(
            "badminton",
            {
                "session_id": "sess-ok",
                "lanlan_name": "Lan",
                "mode": "duel",
                "score": 50,
                "streak": 4,
                "max_distance_px": 250.0,
            },
            insert_score_fn=_insert,
        )
        assert replay == {"ok": False, "reason": "invalid_session"}

        seen_threads.clear()
        board = await svc_scores.aget_badminton_leaderboard(
            "badminton",
            character_name="Lan",
            limit=1,
            offset=0,
            open_db_fn=_open_db,
        )
        assert board["ok"] is True
        assert board["total_players"] == 2
        assert board["total_scores"] == 2
        assert board["has_more"] is True
        assert board["top"][0]["name"] == "Lan"
        assert board["top"][0]["score"] == 50
        assert board["your_best"] == {"rank": 1, "score": 50}
        assert seen_threads and all(tid != main_tid for tid in seen_threads)

        # Unsupported game types return structured empty / error responses without DB access.
        seen_threads.clear()
        other_board = await svc_scores.aget_badminton_leaderboard("soccer", open_db_fn=_open_db)
        assert other_board["top"] == [] and other_board["total_scores"] == 0
        other_submit = await svc_scores.asubmit_badminton_score("soccer", {"score": 10}, insert_score_fn=_insert)
        assert other_submit["ok"] is False
        assert seen_threads == []
    finally:
        svc_scores._badminton_recent_score_sessions.clear()
        svc_scores._badminton_recent_score_sessions.update(sessions_backup)


def test_memory_policy_visible_events_and_balance_services() -> None:
    """Verify pure memory-policy, event-sanitizer, and balance-policy services."""
    # Memory policy
    pol = svc_memory_policy._game_memory_policy_from_payload(
        "badminton",
        {"badmintonGameMemoryEnabled": True, "badmintonGameMemoryArchiveEnabled": False},
    )
    assert pol is not None
    assert pol["badminton_game_memory_enabled"] is True
    assert pol["badminton_game_memory_archive_enabled"] is False
    assert pol["game_memory_archive_enabled"] is False
    attached = svc_memory_policy._attach_game_memory_flag_to_event({"kind": "shot_result"}, pol, "badminton")
    assert attached["badmintonGameMemoryEnabled"] is True
    assert attached["gameMemoryArchiveEnabled"] is False

    # Visible event sanitizers
    cleaned_line = svc_visible._sanitize_game_visible_line(
        'glog_7: Nice shot! {"mood":"happy","difficulty":"lv3"}\nreason: internal note\nsystem advice: ease up'
    )
    assert cleaned_line == "Nice shot!"

    dg_visible = svc_visible._build_game_llm_visible_event(
        "drawing_guess",
        {
            "kind": "turn",
            "lanlan_name": "Lan",
            "user_draw_answer": "apple",
            "nested": {"userDrawAnswer": "secret", "hint": "fruit"},
        },
    )
    assert "lanlan_name" not in dg_visible
    assert "user_draw_answer" not in dg_visible
    assert dg_visible["nested"] == {"hint": "fruit"}

    bd_clean, bd_err = svc_visible._sanitize_badminton_event({
        "kind": "shot_result",
        "mode": "duel",
        "result": "scored",
        "shot_type": "line_in",
        "score": 120,
        "duel": {"playerScore": 4, "nekoScore": 8, "activeShooter": "neko"},
    })
    assert bd_err == ""
    assert bd_clean is not None
    assert bd_clean["duel"] == {"player_score": 4, "neko_score": 8, "active_shooter": "neko"}

    # Balance hints & anger pressure cap clamping
    hint = svc_balance._build_soccer_balance_hint({"score": {"ai": 12, "player": 1}})
    assert hint["state"] == "ai_leading"
    assert hint["recommendedDifficulty"] == "lv4"

    cap = svc_balance._build_soccer_anger_pressure_cap(
        {"score": {"ai": 26, "player": 2}},
        {"preGameContext": {"gameStance": "punishing", "nekoEmotion": "angry"}},
        language="en",
    )
    assert cap["applicable"] is True and cap["reached"] is True
    clamped = svc_balance._apply_soccer_anger_pressure_cap(
        {"control": {"difficulty": "max"}},
        {"difficulty": "max", "angerPressureCap": cap},
    )
    assert clamped["control"]["difficulty"] == cap["recommendedDifficulty"]
    assert clamped["anger_pressure_cap"]["adjusted"] is True

    from config.prompts.prompts_soccer import SOCCER_ANGER_CAP_WEAK_KEYWORDS

    weak_keyword = next(iter(SOCCER_ANGER_CAP_WEAK_KEYWORDS))
    duel_state = {"preGameContext": {"gameStance": "punishing", "initialMood": "angry"}}
    duel_cap = {}
    for idx in range(5):
        duel_cap = svc_balance._build_badminton_duel_anger_pressure_cap(
            {
                "kind": "shot_result",
                "label": "neko_shot",
                "shot_type": "line_in",
                "duel": {"neko_score": 6 + idx, "player_score": 0},
            },
            duel_state,
            character_prompt=weak_keyword,
            language="en",
        )
    assert duel_cap.get("cap") == svc_balance._SOCCER_ANGER_PRESSURE_CAP_WEAK
    assert duel_cap.get("reached") is True
    duel_clamped = svc_balance._apply_badminton_anger_pressure_cap(
        {"control": {"difficulty": "max"}},
        {"difficulty": "max", "angerPressureCap": duel_cap},
    )
    assert duel_clamped["control"]["difficulty"] == "lv3"
    assert duel_clamped["anger_pressure_cap"]["adjusted"] is True


def test_character_info_and_context_services_standalone() -> None:
    """Verify ``services.game.character_info`` and ``services.game.context`` directly."""
    profile = svc_char_info._format_game_character_profile_prompt(
        {
            "_field_order": ["bio", "hobby"],
            "档案名": "Lan",
            "hobby": ["soccer", "badminton"],
            "bio": "{LANLAN_NAME} likes playing with {{user}}",
        },
        character_name="Lan",
        master_name="Alex",
    )
    assert profile.splitlines() == [
        "- bio: Lan likes playing with Alex",
        "- hobby: soccer、badminton",
    ]

    # Locale precedence: explicit manager > render_language > non-explicit manager > global
    explicit_mgr = SimpleNamespace(user_language="zh-TW", _user_language_explicit=True)
    implicit_mgr = SimpleNamespace(user_language="ja", _user_language_explicit=False)
    assert svc_char_info._resolve_game_prompt_locale(
        "Lan",
        {"render_language": "ko"},
        session_manager_getter=lambda: {"Lan": explicit_mgr},
        global_language_getter=lambda: "en",
    ) == "zh-TW"
    assert svc_char_info._resolve_game_prompt_locale(
        "Lan",
        {"render_language": "ko"},
        session_manager_getter=lambda: {"Lan": implicit_mgr},
        global_language_getter=lambda: "en",
    ) == "ko"

    # Context signal merging & formatting
    merged = svc_context._merge_game_context_signals(
        {"玩家信号": [{"signalLabel": "aggressive", "summary": "plays fast", "evidence": [{"id": "d1", "quote": "go"}]}]},
        {"player_signals": [{"signalLabel": "aggressive", "summary": "still fast", "evidence": [{"id": "d2", "quote": "now"}], "lastRound": 4}]},
    )
    assert len(merged["player_signals"]) == 1
    assert merged["player_signals"][0]["count"] == 2
    assert merged["player_signals"][0]["lastRound"] == 4
    assert [ev["id"] for ev in merged["player_signals"][0]["evidence"]] == ["d1", "d2"]

    rendered = svc_context._format_game_context_for_prompt(
        {"summary": "Tight match", "signals": merged, "recent_dialogues": [], "degraded": False},
        language="en",
    )
    assert "Tight match" in rendered
    assert "aggressive" in rendered


def test_passive_guard_decision_service_standalone() -> None:
    """Verify ``services.game.passive_guard_decision`` pure question and stage rules."""
    from config.prompts.prompts_soccer import SOCCER_PASSIVE_GUARD_DECISION_TEXT as T

    route = {
        "game_dialog_log": [
            {"id": "d1", "type": "user", "text": "keep trying!"},
            {"id": "d2", "type": "assistant", "line": "Okay I will!"},
        ]
    }
    state, questions = svc_pgd.build_question(
        {"stage": "user_recovery", "promptType": "surrender", "userSpeech": "keep trying!"},
        route,
        T,
    )
    assert "situation" in questions
    assert state.endswith(f"{T['reply']} Okay I will!")
    ans = SimpleNamespace(value="giving_up", probability=0.9, probabilities={"giving_up": 0.9, "neutral": 0.1})
    assert svc_pgd.action_from_answer(ans, {"stage": 8}) == svc_pgd.PREPARE
    assert svc_pgd.action_from_answer(ans, {"stage": 7}) == svc_pgd.RESCUE
    assert svc_pgd.action_from_answer(
        ans,
        {"stage": 8, "preGameContext": {"gameStance": "teaching"}},
    ) == svc_pgd.OBSERVE


@pytest.mark.asyncio
async def test_router_facades_preserve_late_binding_monkeypatch_seams(tmp_path, monkeypatch) -> None:
    """Sentinel tests verifying monkeypatches on ``main_routers.game_router.*`` reach ``services.game.*``."""
    # 1. char_info late-binding seams (legacy RuntimeError fallback + global/session getters)
    monkeypatch.setattr(gr_char_info, "get_session_manager", lambda: {})
    monkeypatch.setattr(gr_char_info, "get_global_language_full", lambda: "zh-TW")
    assert gr_char_info._resolve_game_prompt_locale("SentinelLan") == "zh-TW"

    monkeypatch.setattr(
        gr_char_info,
        "get_config_manager",
        lambda: (_ for _ in ()).throw(RuntimeError("not initialized")),
    )
    monkeypatch.setattr(
        gr_char_info,
        "_get_current_character_info",
        lambda: {"lanlan_name": "SentinelLan", "model": "sentinel-model", "base_url": "http://s", "api_key": "k"},
    )
    monkeypatch.setattr(gr_char_info, "_resolve_game_prompt_locale", lambda *_a, **_k: "ko")
    sentinel_info = gr_char_info._get_character_info("SentinelLan")
    assert sentinel_info["model"] == "sentinel-model"
    assert sentinel_info["user_language"] == "ko"
    assert sentinel_info["user_language_full"] == "ko"

    # 2. badminton_scores late-binding _BADMINTON_SCORES_DB_PATH,
    #    _get_badminton_scores_db_path, _prepare_badminton_scores_db_path & _badminton_insert_score
    sentinel_db = tmp_path / "sentinel_bd.db"
    monkeypatch.setattr(gr_scores, "_BADMINTON_SCORES_DB_PATH", sentinel_db)
    assert gr_scores._get_badminton_scores_db_path() == sentinel_db

    get_path_calls: list[str] = []
    custom_get_db = tmp_path / "custom_get" / "scores.db"
    with monkeypatch.context() as mp:
        def _sentinel_get_db_path(game_type="badminton"):
            get_path_calls.append(str(game_type))
            return custom_get_db

        mp.setattr(gr_scores, "_get_badminton_scores_db_path", _sentinel_get_db_path)
        assert gr_scores._prepare_badminton_scores_db_path("badminton") == custom_get_db
        assert get_path_calls == ["badminton"]
        assert custom_get_db.parent.is_dir()

    prepare_calls: list[str] = []
    custom_prepare_db = tmp_path / "custom_prepare.db"
    with monkeypatch.context() as mp:
        def _sentinel_prepare_db_path(game_type="badminton"):
            prepare_calls.append(str(game_type))
            return custom_prepare_db

        mp.setattr(gr_scores, "_prepare_badminton_scores_db_path", _sentinel_prepare_db_path)
        conn = gr_scores._open_badminton_scores_db("badminton")
        try:
            db_file = conn.execute("PRAGMA database_list").fetchone()[2]
        finally:
            conn.close()
        assert prepare_calls == ["badminton"]
        assert Path(db_file) == custom_prepare_db
        assert not hasattr(_sentinel_prepare_db_path, "_migration_attempted")

    insert_called: list[dict] = []

    def _sentinel_insert(data, *, game_type="badminton"):
        insert_called.append({"data": data, "game_type": game_type})
        return 7, 12, True

    monkeypatch.setattr(gr_scores, "_badminton_insert_score", _sentinel_insert)
    sessions_backup = dict(gr_scores._badminton_recent_score_sessions)
    gr_scores._badminton_recent_score_sessions.clear()
    try:
        gr_scores._remember_badminton_score_session("SentinelLan", "s-facade", "duel")
        resp = await gr_scores.game_badminton_leaderboard_submit(
            "badminton",
            _FakeAuthorizedRequest({
                "session_id": "s-facade",
                "lanlan_name": "SentinelLan",
                "mode": "duel",
                "score": 88,
            }),
        )
        assert resp == {"ok": True, "rank": 7, "total_players": 12, "is_personal_best": True}
        assert len(insert_called) == 1 and insert_called[0]["game_type"] == "badminton"
    finally:
        gr_scores._badminton_recent_score_sessions.clear()
        gr_scores._badminton_recent_score_sessions.update(sessions_backup)

    # 3. game_context late-binding _get_game_route_summary_llm_info
    captured_ctx_model: list[str] = []

    class _FakeLLM:
        def __init__(self, reply: str) -> None:
            self._reply = reply

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def ainvoke(self, _messages):
            return SimpleNamespace(content=self._reply)

    captured_ctx_timeouts: list[float | None] = []

    async def _fake_create_llm(model, *_args, **kwargs):
        captured_ctx_model.append(model)
        captured_ctx_timeouts.append(kwargs.get("timeout"))
        return _FakeLLM('{"rollingSummary": "ok", "signals": {}}')

    monkeypatch.setattr(
        gr_context,
        "_get_game_route_summary_llm_info",
        lambda _name="": {
            "model": "sentinel-organizer-model",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "k",
            "api_type": "local",
            "user_language_full": "en",
        },
    )
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_llm)
    org_out = await gr_context._run_game_context_organizer_ai(
        {"game_type": "soccer", "session_id": "s-org", "lanlan_name": "Lan"},
        [{"id": f"d{i}", "type": "user", "text": f"msg {i}"} for i in range(8)],
    )
    assert captured_ctx_model == ["sentinel-organizer-model"]
    assert org_out["rollingSummary"] == "ok"

    # 4. author_prompt late-binding _get_character_info and _AUTHOR_PROMPT_TIMEOUT_SECONDS
    captured_ctx_model.clear()
    captured_ctx_timeouts.clear()
    monkeypatch.setattr(gr_author_prompt, "_AUTHOR_PROMPT_TIMEOUT_SECONDS", 2.5)
    monkeypatch.setattr(
        gr_author_prompt,
        "_get_character_info",
        lambda _name="": {
            "lanlan_name": "SentinelLan",
            "master_name": "Master",
            "character_prompt": "kind",
            "model": "sentinel-author-model",
            "base_url": "http://127.0.0.1:9999/v1",
            "api_key": "k",
            "api_type": "local",
            "user_language_full": "en",
        },
    )
    author_out = await gr_author_prompt._run_author_managed_game_chat(
        "test-game",
        "SentinelLan",
        svc_author_prompt._normalize_author_managed_prompt({
            "mode": "author-managed",
            "messages": [{"role": "user", "content": "hi"}],
        }),
    )
    assert captured_ctx_model == ["sentinel-author-model"]
    assert captured_ctx_timeouts == [2.5]
    assert author_out["source"]["model"] == "sentinel-author-model"

    # 5. passive_guard_decision late-binding DECISION_TIMEOUT_SECONDS
    from utils import decision_client as dc
    from utils.config_manager import get_config_manager

    cm = get_config_manager()

    async def _decision_cfg(_tier):
        return {
            "model": "d",
            "decision_protocol": "systemone",
            "decision_url": "https://ws.cn-beijing.maas.aliyuncs.com/compatible-mode/v1/systemone",
        }

    captured_timeout: list[float] = []

    async def _fake_ask(_site, *, state, questions, timeout=None, **_kw):
        captured_timeout.append(timeout)
        return {"situation": SimpleNamespace(value="giving_up", probability=0.9, probabilities={"giving_up": 0.9})}

    monkeypatch.setattr(cm, "aget_model_api_config", _decision_cfg)
    monkeypatch.setattr(dc, "ask_site_questions", _fake_ask)
    monkeypatch.setattr(gr_pgd, "DECISION_TIMEOUT_SECONDS", 1.25)
    decided = await gr_pgd.decide_passive_guard(
        {"stage": 8, "promptType": "surrender"},
        {"game_dialog_log": []},
        chat_config={"model": "c", "base_url": "http://localhost", "api_key": "k"},
        language="en",
    )
    assert decided is not None and decided["recommendedAction"] == gr_pgd.PREPARE
    assert captured_timeout == [1.25]


def _seed_legacy_badminton_db(db_path: Path) -> None:
    """Create a pre-migration ``badminton_scores`` DB lacking mode and shot-count columns."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            """
            CREATE TABLE badminton_scores (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                lanlan_name TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL,
                streak INTEGER NOT NULL,
                max_distance_px REAL NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT INTO badminton_scores (session_id, lanlan_name, score, streak, max_distance_px) "
            "VALUES ('legacy-1', 'OldPlayer', 30, 3, 120.0)"
        )
        conn.commit()


@pytest.mark.asyncio
async def test_badminton_scores_concurrent_legacy_schema_and_file_migration(tmp_path) -> None:
    """Concurrent off-loop readers/writers must migrate legacy DB schemas without duplicate-column errors."""
    sessions_backup = dict(svc_scores._badminton_recent_score_sessions)
    svc_scores._badminton_recent_score_sessions.clear()
    try:
        # 1. Direct concurrent reads + write against legacy-schema DB (10 rounds).
        for round_idx in range(10):
            db_path = tmp_path / f"legacy_direct_{round_idx}.db"
            _seed_legacy_badminton_db(db_path)

            def _open_direct(game_type="badminton", *, _p=db_path):
                return svc_scores._open_badminton_scores_db(game_type, db_path_override=_p)

            def _insert_direct(data, *, game_type="badminton", _open=_open_direct):
                return svc_scores._badminton_insert_score(data, game_type=game_type, open_db_fn=_open)

            session_id = f"sess-direct-{round_idx}"
            svc_scores._remember_badminton_score_session(
                "Lan",
                session_id,
                "duel",
                {"score": 77, "streak": 5, "max_distance_px": 210.0},
            )
            results = await asyncio.gather(
                svc_scores.aget_badminton_leaderboard("badminton", open_db_fn=_open_direct),
                svc_scores.aget_badminton_leaderboard("badminton", open_db_fn=_open_direct),
                svc_scores.aget_badminton_leaderboard("badminton", open_db_fn=_open_direct),
                svc_scores.aget_badminton_leaderboard("badminton", open_db_fn=_open_direct),
                svc_scores.asubmit_badminton_score(
                    "badminton",
                    {
                        "session_id": session_id,
                        "lanlan_name": "Lan",
                        "mode": "duel",
                        "score": 77,
                        "streak": 5,
                        "max_distance_px": 210.0,
                    },
                    insert_score_fn=_insert_direct,
                ),
            )
            assert all(r["ok"] is True for r in results)
            assert results[-1]["rank"] == 1
            assert results[-1]["total_players"] == 2

        # 2. Concurrent readers triggering legacy shutil.copy2 file migration + column migration (5 rounds).
        for round_idx in range(5):
            legacy_path = tmp_path / f"legacy_src_{round_idx}.db"
            _seed_legacy_badminton_db(legacy_path)
            docs_dir = tmp_path / f"docs_{round_idx}"
            flag_holder = SimpleNamespace()

            def _open_migrating(
                game_type="badminton",
                *,
                _legacy=legacy_path,
                _docs=docs_dir,
                _holder=flag_holder,
            ):
                return svc_scores._open_badminton_scores_db(
                    game_type,
                    db_path_override=None,
                    legacy_db_path=_legacy,
                    config_manager_getter=lambda: SimpleNamespace(app_docs_dir=_docs),
                    migration_flag_holder=_holder,
                )

            boards = await asyncio.gather(
                *(
                    svc_scores.aget_badminton_leaderboard("badminton", open_db_fn=_open_migrating)
                    for _ in range(4)
                )
            )
            assert all(b["ok"] is True and b["total_scores"] == 1 for b in boards)
            assert boards[0]["top"][0]["score"] == 30
            assert (docs_dir / "state" / "game_scores" / "badminton_scores.db").is_file()
    finally:
        svc_scores._badminton_recent_score_sessions.clear()
        svc_scores._badminton_recent_score_sessions.update(sessions_backup)


def test_sync_submit_badminton_score_concurrent_threads_single_consume() -> None:
    """Concurrent calls to sync ``submit_badminton_score`` must consume a session at most once."""
    sessions_backup = dict(svc_scores._badminton_recent_score_sessions)
    svc_scores._badminton_recent_score_sessions.clear()
    old_interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-7)
    try:
        for round_idx in range(30):
            session_id = f"sync-race-{round_idx}"
            payload = {
                "session_id": session_id,
                "lanlan_name": "Lan",
                "mode": "duel",
                "score": 60,
                "streak": 4,
                "max_distance_px": 180.0,
            }
            svc_scores._remember_badminton_score_session(
                "Lan",
                session_id,
                "duel",
                {"score": 60, "streak": 4, "max_distance_px": 180.0},
            )
            barrier = threading.Barrier(4)
            counter_lock = threading.Lock()
            insert_count = 0
            results: list[dict] = []

            def _counting_insert(_data, *, game_type="badminton"):
                nonlocal insert_count
                assert game_type == "badminton"
                with counter_lock:
                    insert_count += 1
                return 1, 1, True

            def _worker():
                barrier.wait()
                res = svc_scores.submit_badminton_score(
                    "badminton",
                    dict(payload),
                    insert_score_fn=_counting_insert,
                )
                with counter_lock:
                    results.append(res)

            threads = [threading.Thread(target=_worker) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)
                assert not t.is_alive()

            ok_count = sum(1 for r in results if r.get("ok") is True)
            invalid_count = sum(1 for r in results if r == {"ok": False, "reason": "invalid_session"})
            assert ok_count == 1, f"round {round_idx}: expected 1 success, got {results}"
            assert invalid_count == 3, f"round {round_idx}: expected 3 rejects, got {results}"
            assert insert_count == 1, f"round {round_idx}: expected 1 insert, got {insert_count}"
    finally:
        sys.setswitchinterval(old_interval)
        svc_scores._badminton_recent_score_sessions.clear()
        svc_scores._badminton_recent_score_sessions.update(sessions_backup)


@pytest.mark.asyncio
async def test_asubmit_badminton_score_cancellation_releases_on_worker_failure_and_consumes_on_success() -> None:
    """Cancelling ``asubmit_badminton_score`` mid-flight lets the worker finish its release/consume step."""
    sessions_backup = dict(svc_scores._badminton_recent_score_sessions)
    svc_scores._badminton_recent_score_sessions.clear()
    try:
        # Case 1: Caller cancels while worker is running, then worker fails -> reservation must be released.
        started_fail = threading.Event()
        proceed_fail = threading.Event()
        finished_fail = threading.Event()

        def _failing_worker(_data, *, game_type="badminton"):
            assert game_type == "badminton"
            started_fail.set()
            proceed_fail.wait(timeout=5.0)
            try:
                raise RuntimeError("disk_full")
            finally:
                finished_fail.set()

        payload_fail = {
            "session_id": "cancel-fail",
            "lanlan_name": "Lan",
            "mode": "duel",
            "score": 45,
            "streak": 3,
            "max_distance_px": 150.0,
        }
        svc_scores._remember_badminton_score_session(
            "Lan",
            "cancel-fail",
            "duel",
            {"score": 45, "streak": 3, "max_distance_px": 150.0},
        )
        task_fail = asyncio.create_task(
            svc_scores.asubmit_badminton_score("badminton", payload_fail, insert_score_fn=_failing_worker)
        )
        assert await asyncio.to_thread(started_fail.wait, 5.0)
        task_fail.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_fail

        # While the original worker is still running, duplicate submissions must still be rejected.
        dup_midflight = await svc_scores.asubmit_badminton_score(
            "badminton",
            payload_fail,
            insert_score_fn=lambda _d, *, game_type="badminton": (1, 1, True),
        )
        assert dup_midflight == {"ok": False, "reason": "invalid_session"}

        # Let the cancelled worker fail; it must release the reservation so a retry can succeed.
        proceed_fail.set()
        assert await asyncio.to_thread(finished_fail.wait, 5.0)
        for _ in range(50):
            meta = svc_scores._badminton_recent_score_sessions.get(("Lan", "cancel-fail"))
            if meta is not None and not meta.get("reserved"):
                break
            await asyncio.sleep(0.01)

        retry_res = await svc_scores.asubmit_badminton_score(
            "badminton",
            payload_fail,
            insert_score_fn=lambda _d, *, game_type="badminton": (1, 1, True),
        )
        assert retry_res == {"ok": True, "rank": 1, "total_players": 1, "is_personal_best": True}

        # Case 2: Caller cancels while worker is running, then worker succeeds -> session must be consumed.
        started_ok = threading.Event()
        proceed_ok = threading.Event()
        finished_ok = threading.Event()

        def _succeeding_worker(_data, *, game_type="badminton"):
            assert game_type == "badminton"
            started_ok.set()
            proceed_ok.wait(timeout=5.0)
            try:
                return 1, 1, True
            finally:
                finished_ok.set()

        payload_ok = {
            "session_id": "cancel-ok",
            "lanlan_name": "Lan",
            "mode": "duel",
            "score": 88,
            "streak": 6,
            "max_distance_px": 220.0,
        }
        svc_scores._remember_badminton_score_session(
            "Lan",
            "cancel-ok",
            "duel",
            {"score": 88, "streak": 6, "max_distance_px": 220.0},
        )
        task_ok = asyncio.create_task(
            svc_scores.asubmit_badminton_score("badminton", payload_ok, insert_score_fn=_succeeding_worker)
        )
        assert await asyncio.to_thread(started_ok.wait, 5.0)
        task_ok.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_ok

        proceed_ok.set()
        assert await asyncio.to_thread(finished_ok.wait, 5.0)
        for _ in range(50):
            if ("Lan", "cancel-ok") not in svc_scores._badminton_recent_score_sessions:
                break
            await asyncio.sleep(0.01)
        assert ("Lan", "cancel-ok") not in svc_scores._badminton_recent_score_sessions

        # Case 3: Default executor is occupied so the queued submission is cancelled BEFORE
        # the worker ever starts -> reservation must be released immediately and the aborted
        # queued job must never insert if scheduled later.
        from concurrent.futures import ThreadPoolExecutor

        loop = asyncio.get_running_loop()
        orig_executor = getattr(loop, "_default_executor", None)
        blocker_started = threading.Event()
        blocker_release = threading.Event()
        queued_insert_calls: list[dict] = []

        single_executor = ThreadPoolExecutor(max_workers=1)
        loop.set_default_executor(single_executor)
        try:
            blocker_fut = loop.run_in_executor(
                None,
                lambda: (blocker_started.set(), blocker_release.wait(timeout=5.0)),
            )
            assert blocker_started.wait(timeout=5.0)

            payload_queued = {
                "session_id": "cancel-queued",
                "lanlan_name": "Lan",
                "mode": "duel",
                "score": 66,
                "streak": 4,
                "max_distance_px": 170.0,
            }
            svc_scores._remember_badminton_score_session(
                "Lan",
                "cancel-queued",
                "duel",
                {"score": 66, "streak": 4, "max_distance_px": 170.0},
            )
            task_queued = asyncio.create_task(
                svc_scores.asubmit_badminton_score(
                    "badminton",
                    payload_queued,
                    insert_score_fn=lambda d, *, game_type="badminton": (
                        queued_insert_calls.append(dict(d)) or (1, 1, True)
                    ),
                )
            )
            # Let the task reserve and queue onto the busy 1-worker executor.
            await asyncio.sleep(0)
            task_queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task_queued

            # Unblock the executor and ensure the cancelled job never ran the inserter.
            blocker_release.set()
            await blocker_fut
            assert queued_insert_calls == []

            # The reservation must have been released so a retry succeeds cleanly.
            retry_queued = await svc_scores.asubmit_badminton_score(
                "badminton",
                payload_queued,
                insert_score_fn=lambda _d, *, game_type="badminton": (1, 1, True),
            )
            assert retry_queued == {"ok": True, "rank": 1, "total_players": 1, "is_personal_best": True}
        finally:
            blocker_release.set()
            loop.set_default_executor(orig_executor)
            single_executor.shutdown(wait=True)
    finally:
        svc_scores._badminton_recent_score_sessions.clear()
        svc_scores._badminton_recent_score_sessions.update(sessions_backup)


def test_get_badminton_leaderboard_reads_consistent_snapshot_in_transaction(tmp_path) -> None:
    """``get_badminton_leaderboard`` must read rows, counts, ranks, and personal best in one transaction."""
    db_path = tmp_path / "snapshot.db"
    with closing(svc_scores._open_badminton_scores_db("badminton", db_path_override=db_path)) as conn:
        svc_scores._ensure_badminton_scores_schema(conn)
        conn.execute(
            "INSERT INTO badminton_scores (session_id, lanlan_name, score, streak, max_distance_px, mode) "
            "VALUES ('s1', 'Alice', 50, 3, 120.0, 'duel')"
        )

    observed_in_tx: list[bool] = []
    writer_ran = False
    orig_rows_fn = svc_scores._badminton_score_rows

    def _intercept_open(game_type="badminton"):
        return svc_scores._open_badminton_scores_db(game_type, db_path_override=db_path)

    class _TxSpyConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def __getattr__(self, name: str):
            return getattr(self._inner, name)

        def execute(self, sql: str, *args, **kwargs):
            nonlocal writer_ran
            res = self._inner.execute(sql, *args, **kwargs)
            if "FROM badminton_scores" in sql and "ORDER BY" in sql:
                observed_in_tx.append(self._inner.in_transaction)
                if not writer_ran:
                    writer_ran = True
                    # Attempt a concurrent write from another connection while the read snapshot is open.
                    # Under a real read transaction (rollback journal SHARED lock), this write either blocks/fails
                    # with OperationalError or stays invisible to this snapshot (WAL).
                    try:
                        with closing(sqlite3.connect(str(db_path), timeout=0.05, isolation_level=None)) as wconn:
                            wconn.execute("BEGIN IMMEDIATE")
                            wconn.execute(
                                "INSERT INTO badminton_scores (session_id, lanlan_name, score, streak, max_distance_px, mode) "
                                "VALUES ('s2', 'Bob', 99, 9, 300.0, 'duel')"
                            )
                            wconn.commit()
                    except sqlite3.OperationalError:
                        pass
            return res

    _ = orig_rows_fn
    board = svc_scores.get_badminton_leaderboard(
        "badminton",
        character_name="Alice",
        open_db_fn=lambda gt="badminton": _TxSpyConn(_intercept_open(gt)),
    )
    assert observed_in_tx and all(observed_in_tx), "leaderboard queries ran outside a read transaction"
    assert board["total_scores"] == 1
    assert board["total_players"] == 1
    assert len(board["top"]) == 1
    assert board["top"][0]["rank"] == 1
    assert board["your_best"] == {"rank": 1, "score": 50}
