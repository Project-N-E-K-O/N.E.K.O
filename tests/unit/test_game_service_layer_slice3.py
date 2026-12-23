"""Contracts between the Drawing Guess router, model adapters and round services."""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import get_type_hints

import pytest

from config.prompts import prompts_drawing_guess
from main_routers.game_router import _drawing_guess_models as model_adapter
from main_routers.game_router import drawing_guess as dg
from services.game.drawing_guess import persona, plans, review, rounds, turns, vision
from tests.unit.game_route_test_helpers import gr_patch_all

pytestmark = pytest.mark.unit


def test_facade_and_service_type_hints_resolve_without_importing_the_router_from_services():
    for mod in (model_adapter, dg, persona, plans, review, rounds, turns, vision):
        for obj in vars(mod).values():
            if (inspect.isclass(obj) or inspect.isfunction(obj)) and obj.__module__ == mod.__name__:
                get_type_hints(obj)
    assert dg._fallback_svg is plans._fallback_svg
    assert dg._sanitize_persona_line is persona._sanitize_persona_line
    assert dg._adopt_pending_ai_drawing_review is review._adopt_pending_ai_drawing_review
    assert dg._build_vision_guess_messages is vision._build_vision_guess_messages
    assert dg._localized_line is prompts_drawing_guess.get_drawing_guess_fallback_line


def test_plan_and_revision_use_facade_word_aliases_and_system_prompt(monkeypatch):
    monkeypatch.setattr(dg, "_word_aliases", lambda word: {f"sentinel-{word.id}"})
    monkeypatch.setattr(dg, "build_drawing_guess_plan_system_prompt", lambda **kwargs: "sentinel-system")
    word = dg.WORDS[0]
    args = dict(word=word, locale="en", character_name="test", master_name="player", character_prompt="")
    for system, payload in (
        dg._build_drawing_guess_plan_prompts(**args),
        dg._build_drawing_guess_plan_revision_prompts(**args, original_plan={}, review={}),
    ):
        assert system == "sentinel-system"
        assert json.loads(payload)["forbidden_words"] == [f"sentinel-{word.id}"]


@pytest.mark.asyncio
async def test_round_service_drops_stale_work_and_releases_the_captured_lock():
    """A suspended caller may resume after the SDK has replaced the round."""
    lock = asyncio.Lock()
    session = {"phase": "user_guessing"}
    current = True

    async def acquire(captured, locale):
        assert captured is session and locale == "en"
        await lock.acquire()
        return lock, None

    def unexpected(*args, **kwargs):
        pytest.fail("an invalidated round cannot publish a result")

    access = rounds.RoundAccess(
        require_session=lambda _: (session, None),
        resolve_locale=lambda *_: "en",
        acquire_lock=acquire,
        identity_error=lambda *_: None if current else "stale",
        public_state=unexpected,
        sync_state=unexpected,
    )

    async def submit(data, captured, locale, text):
        nonlocal current
        assert lock.locked() and captured is session and text == "test"
        current = False
        return {"ok": True}

    result = await rounds._handle_drawing_guess_input_payload(
        {"text": "test"},
        access=access,
        handle_input_fn=submit,
    )
    assert result == {"ok": False, "reason": "stale"}
    assert not lock.locked()
    assert await rounds.draw({}, access=access, draw_fn=unexpected) == result
    assert not lock.locked()


@pytest.mark.asyncio
async def test_external_transcript_uses_rebound_session_map_and_single_input_admission(monkeypatch):
    key = dg._session_key("Lan", "s1")
    captured = []

    async def submit(data):
        captured.append(data)
        return {"ok": True}

    gr_patch_all(monkeypatch, "_handle_drawing_guess_input_payload", submit)
    for token in (1, 2):
        monkeypatch.setattr(dg, "_drawing_guess_sessions", {key: {"client_round_token": token}})
        await dg.handle_external_drawing_guess_transcript(
            "Lan",
            "s1",
            "guess",
            route_state={"_sdk_route_instance_id": "live", "client_round_token": -1},
        )
    assert [(data["client_round_token"], data["sdk_route_instance_id"]) for data in captured] == [
        (1, "live"),
        (2, "live"),
    ]


@pytest.mark.asyncio
async def test_draw_uses_the_current_facade_callbacks_without_calling_a_model(monkeypatch):
    """Read the host callbacks at invocation, including inside the locked turn."""
    session = {"phase": "ai_drawing", "ai_word_id": "apple", "round_id": "r1", "session_id": "s1"}
    calls = []

    async def generate(word, locale, character_name):
        calls.append(("draw", word.id))
        return {"svg": "<svg/>", "source": "fake"}

    async def reply(**kwargs):
        calls.append(("line", kwargs["event"]))
        return "ready", "fake"

    monkeypatch.setattr(dg, "_drawing_guess_session_identity_error", lambda *_: None)
    monkeypatch.setattr(dg, "_generate_model_drawing", generate)
    monkeypatch.setattr(dg, "_generate_persona_game_line", reply)
    monkeypatch.setattr(dg, "_sync_active_route_state", lambda s, _: calls.append(("sync", s["phase"])))
    monkeypatch.setattr(dg, "_public_round_state", lambda s, _: {"phase": s["phase"]})
    result = await dg._drawing_guess_ai_draw_locked({}, session, "en")
    assert result["state"] == {"phase": "user_guessing"}
    assert result["message"] == "ready"
    assert calls == [("draw", "apple"), ("line", "ai_drawing_ready"), ("sync", "user_guessing")]
