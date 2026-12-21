# -*- coding: utf-8 -*-
"""Regression tests ensuring default INFO/WARNING logs omit raw conversation/user text."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def _capture_logger(logger: logging.Logger, level: int = logging.INFO):
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        handler = _ListHandler()
        prior_level = logger.level
        prior_propagate = logger.propagate
        logger.addHandler(handler)
        logger.setLevel(level)
        logger.propagate = False
        try:
            yield handler
        finally:
            logger.removeHandler(handler)
            logger.setLevel(prior_level)
            logger.propagate = prior_propagate

    return _ctx()


def test_game_debug_material_logs_metadata_only_and_prints_only_when_opted_in(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from main_routers.game_router import _shared

    # Clear one-time import/config bootstrap stdout before asserting opt-in print behavior.
    capsys.readouterr()
    secret = "SECRET_PRIVATE_DIALOGUE_LINE_98765"
    monkeypatch.delenv("NEKO_PRINT_GAME_DEBUG_MATERIAL", raising=False)

    with _capture_logger(_shared.logger, logging.INFO) as sink:
        _shared._log_game_debug_material(
            "pregame_recent_history",
            f"用户: {secret}",
            game_type="badminton",
            session_id="sess-1",
            character_name="Lan",
            source="memory_server_recent_history",
        )

    messages = [r.getMessage() for r in sink.records]
    assert len(messages) == 1
    assert "pregame_recent_history" in messages[0]
    assert "chars=" in messages[0]
    assert secret not in messages[0]
    assert capsys.readouterr().out == ""

    # Opt-in env var prints bounded body to stdout while keeping logger free of raw text.
    monkeypatch.setenv("NEKO_PRINT_GAME_DEBUG_MATERIAL", "1")
    with _capture_logger(_shared.logger, logging.INFO) as sink_opt:
        _shared._log_game_debug_material(
            "pregame_recent_history",
            f"用户: {secret}",
            game_type="badminton",
            session_id="sess-2",
            character_name="Lan",
            source="memory_server_recent_history",
        )

    opt_messages = [r.getMessage() for r in sink_opt.records]
    assert len(opt_messages) == 1
    assert secret not in opt_messages[0]
    assert secret in capsys.readouterr().out


def test_persona_card_contradiction_log_redacts_private_and_scoped_bodies() -> None:
    from memory.persona import facts as persona_facts
    from memory.persona.manager import PersonaManager

    mgr = PersonaManager.__new__(PersonaManager)
    mgr._texts_may_contradict = lambda _old, _new, stop_names=None: True  # type: ignore[method-assign]

    card_secret = "SECRET_CARD_IDENTITY_ALPHA"
    new_secret = "SECRET_USER_FACT_BETA"
    existing_entries = [{"text": card_secret, "source": "character_card"}]

    with _capture_logger(persona_facts.logger, logging.INFO) as sink:
        code_priv, _ = mgr._evaluate_fact_contradiction(
            "Lan", new_secret, existing_entries, [], redact_text=False
        )
        code_scoped, _ = mgr._evaluate_fact_contradiction(
            "Lan", new_secret, existing_entries, [], redact_text=True
        )

    assert code_priv == PersonaManager.FACT_REJECTED_CARD
    assert code_scoped == PersonaManager.FACT_REJECTED_CARD
    messages = [r.getMessage() for r in sink.records]
    assert messages == [
        (
            f"[Persona] Lan: 新条目与角色卡矛盾，无条件拒绝: "
            f"card_len={len(card_secret)} new_len={len(new_secret)}"
        ),
        (
            f"[Persona] Lan: scoped/常驻区新条目与角色卡矛盾，无条件拒绝: "
            f"card_len={len(card_secret)} new_len={len(new_secret)}"
        ),
    ]


def test_reflection_score_driven_confirmation_log_redacts_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import datetime, timedelta
    from memory.reflection import promotion as refl_promo
    from memory.reflection.manager import ReflectionEngine

    secret = "SECRET_REFLECTION_MEMORY_TEXT_XYZ"
    now = datetime.now()
    entry = {
        "id": "refl_123",
        "status": "pending",
        "text": secret,
        "created_at": (now - timedelta(days=2)).isoformat(),
    }

    monkeypatch.setattr(refl_promo, "evidence_score", lambda _r, _now: 999.0)
    monkeypatch.setattr(refl_promo, "awaits_user_signal", lambda _r, _facts: False)

    mgr = ReflectionEngine.__new__(ReflectionEngine)
    mgr._fact_store = None
    mgr.load_reflections = lambda _name: [entry]  # type: ignore[method-assign]
    mgr.save_reflections = lambda _name, _items: None  # type: ignore[method-assign]
    mgr._batch_mark_surfaced_handled = lambda _name, _ids, _st: None  # type: ignore[method-assign]

    with _capture_logger(refl_promo.logger, logging.INFO) as sink:
        transitions = mgr.auto_promote_stale("Lan")

    assert transitions == 1
    messages = [r.getMessage() for r in sink.records]
    assert any("id=refl_123" in m and "text_len=" in m for m in messages), messages
    assert all(secret not in m for m in messages), messages


def test_memory_outbox_corrupt_line_warning_redacts_raw_payload(tmp_path: Path) -> None:
    from memory import outbox as mem_outbox

    secret = "SECRET_CORRUPT_OUTBOX_DIALOGUE_LINE"
    bad_file = tmp_path / "outbox.jsonl"
    bad_file.write_text(f'{{"broken": "{secret}\n', encoding="utf-8")

    store = mem_outbox.Outbox.__new__(mem_outbox.Outbox)
    with _capture_logger(mem_outbox.logger, logging.WARNING) as sink:
        records = store._read_all_records(str(bad_file))

    assert records == []
    messages = [r.getMessage() for r in sink.records]
    assert len(messages) == 1
    assert "len=" in messages[0]
    assert secret not in messages[0]


def test_topic_pipeline_material_log_preview_and_dedup_veto_redact_interest_text() -> None:
    from main_logic.topic import pipeline as topic_pipeline

    secret_interest = "SECRET_USER_MEDICAL_INTEREST"
    secret_angle = "SECRET_ONLINE_ANGLE_BODY"
    secret_hint = "SECRET_HINT_SUMMARY_BODY"

    material = {
        "relevance": 88,
        "risk": 12,
        "interest": secret_interest,
        "online_used": True,
        "online_angle": secret_angle,
        "material_hint": {"summary": secret_hint},
    }
    preview = topic_pipeline._material_log_preview(material)
    assert "relevance=88" in preview
    assert "risk=12" in preview
    assert "interest_len=" in preview
    assert "online_len=" in preview
    assert "hint_len=" in preview
    assert secret_interest not in preview
    assert secret_angle not in preview
    assert secret_hint not in preview


@pytest.mark.asyncio
async def test_music_search_route_logs_query_length_not_query_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from main_routers import music_router
    from utils import music_crawlers

    secret_query = "SecretTune42"

    class _FakeCrawler:
        _cookie_invalid = False
        _personalization_error_code = ""

        async def search(self, keyword: str, limit: int = 10, **_kwargs: Any) -> list[dict[str, Any]]:
            assert keyword == secret_query
            return [
                {
                    "name": secret_query,
                    "artist": secret_query,
                    "url": "https://example.com/1",
                    "audio_url": "https://example.com/1.mp3",
                    "platform": "netease",
                    "source": "netease",
                }
            ]

    class _FailingCrawler:
        _cookie_invalid = False
        _personalization_error_code = ""

        async def search(self, keyword: str, limit: int = 10, **_kwargs: Any) -> list[dict[str, Any]]:
            raise RuntimeError(f"upstream failed for query={keyword}")

    fake = _FakeCrawler()
    failing = _FailingCrawler()
    monkeypatch.setattr(
        music_crawlers,
        "get_music_crawlers",
        lambda: {
            "netease": fake,
            "qqmusic": fake,
            "musopen": fake,
            "bandcamp": fake,
            "soundcloud": fake,
            "fma": fake,
            "jamendo": fake,
            "internet_archive": fake,
            "itunes": fake,
        },
    )
    monkeypatch.setattr(music_crawlers, "is_china_region", lambda: True)

    with (
        _capture_logger(music_router.logger, logging.INFO) as router_sink,
        _capture_logger(music_crawlers.logger, logging.INFO) as crawler_sink,
    ):
        resp = await music_router.search_music(query=secret_query, limit=10)
        # Also exercise a real crawler search method (Musopen unmatched keyword path).
        musopen_res = await music_crawlers.MusopenCrawler().search(secret_query, limit=1)
        # Also exercise crawler error path whose exception body echoes the search query.
        monkeypatch.setattr(
            music_crawlers,
            "get_music_crawlers",
            lambda: {
                "netease": failing,
                "qqmusic": failing,
                "musopen": failing,
                "bandcamp": failing,
                "soundcloud": failing,
                "fma": failing,
                "jamendo": failing,
                "internet_archive": failing,
                "itunes": failing,
            },
        )
        await music_router.search_music(query=secret_query, limit=10)

    assert resp["success"] is True, resp
    assert musopen_res == []
    router_messages = [r.getMessage() for r in router_sink.records]
    crawler_messages = [r.getMessage() for r in crawler_sink.records]
    assert any(f"query_len={len(secret_query)}" in m for m in router_messages), router_messages
    assert any(f"keyword_len={len(secret_query)}" in m for m in crawler_messages), crawler_messages
    assert all(secret_query not in m for m in router_messages), router_messages
    assert all(secret_query not in m for m in crawler_messages), crawler_messages


def test_runtime_chat_voice_cloning_and_card_assist_logs_avoid_raw_body_interpolation() -> None:
    root = Path(__file__).resolve().parents[2]
    runtime_chat = "\n".join(
        (root / module).read_text(encoding="utf-8")
        for module in ("main_routers/game_router/_runtime_chat.py", "services/game/runtime/chat.py")
    )
    assert "event_text[:80]" not in runtime_chat
    assert "result['line'][:60]" not in runtime_chat

    voice_cloning = (root / "main_routers/characters_router/voice_cloning.py").read_text(encoding="utf-8")
    assert "existing_ref_text!r" not in voice_cloning
    assert "vllm_ref_text!r" not in voice_cloning

    card_assist = (root / "main_routers/card_assist_router.py").read_text(encoding="utf-8")
    assert "raw[:200]" not in card_assist
