"""Local invite selection, generation and delivery on a single proactive turn."""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, mini_game_invite as invites
from main_logic.proactive_chat.attention import ProactiveDispatch
from main_logic.role_runtime import resources
from tests.unit.test_mini_game_invite import _make_mgr, _make_snapshot

_AUTHOR = "旧车站的灯还亮着，你愿意推门进来吗？"
_LINE = "雾港下雨了，失物招领室的灯还亮着……陪我去看看吗？"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["theater", "legacy", "busy", "building", "generating", "ordinary", "selecting", "prepared"],
)
async def test_invite_turn_owns_its_preparation_and_delivery(monkeypatch, case):
    from utils import config_manager, llm_client, tokenize

    pool = resources.InferenceBudget()
    monkeypatch.setattr(resources, "inference_budget", pool)
    mgr = _make_mgr()
    theater = case not in {"ordinary", "selecting", "prepared"}
    game = "theater" if theater else "soccer"
    current = True
    calls = []

    def observe(phase):
        nonlocal current
        if case == phase:
            current = False

    async def load():
        observe("selecting")
        return False

    async def prepare(**kwargs):
        observe("prepared")
        return True

    def record(phase):
        preparing = pool.diagnostics()["deliberation_setup"]["active"]
        calls.append((phase, preparing, pool.snapshot()["proactive"]["active"]))
        observe(phase)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def ainvoke(self, messages):
            record("generating")
            counts = {"prompt_tokens": 7, "completion_tokens": 2}
            return SimpleNamespace(content=_LINE, response_metadata={"token_usage": counts})

    async def build(*args, **kwargs):
        record("building")
        return Client()

    synthetic = SimpleNamespace(aget_model_api_config=AsyncMock(return_value={
        "model": "synthetic", "base_url": "", "api_key": "",
    }))
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: synthetic)
    monkeypatch.setattr(llm_client, "create_chat_llm_async", build)
    monkeypatch.setattr(tokenize, "truncate_to_tokens", lambda text, limit: text[:limit])
    story = {"title": "月台尽头的猫灯", "background": "旧车站", "invitation": _AUTHOR}
    monkeypatch.setattr(invites, "_select_theater_story", AsyncMock(return_value=story))
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(invites, "_pick_mini_game_type", lambda *args, **kwargs: game)
    monkeypatch.setattr(invites, "_ensure_proactive_chat_totals_loaded", load)
    monkeypatch.setattr(invites, "_mini_game_invite_state", {})
    monkeypatch.setattr(invites, "_record_proactive_chat", Mock())
    monkeypatch.setattr(invites, "_record_invite_delivery_persistent", AsyncMock())
    monkeypatch.setattr(invites, "_release_proactive_turn", AsyncMock())
    mgr.prepare_proactive_delivery = AsyncMock(side_effect=prepare)
    dispatch = None if case == "legacy" else ProactiveDispatch("A", lambda: current)
    with ExitStack() as stack:
        if case == "busy":
            for name in ("B", "C"):
                assert stack.enter_context(pool.attempt(name, "deliberation"))
        result = await invites._run_mini_game_invite_short_circuit(
            lanlan_name="Yui", mgr=mgr, activity_snapshot=_make_snapshot(), invite_lang="zh", master_name="阿八",
            user_toggle_enabled=not theater, theater_toggle_enabled=theater, dispatch=dispatch,
        )

    expected = []
    if case in {"theater", "building", "generating"}:
        expected.append(("building", 1, 0))
        if case != "building":
            expected.append(("generating", 0, 1))
    elif case == "legacy":
        expected = [("building", 0, 0), ("generating", 0, 0)]
    assert calls == expected
    assert pool.diagnostics()["deliberation_setup"]["active"] == pool.diagnostics()["active"] == 0
    row = pool.snapshot()["proactive"]
    spent = case in {"theater", "generating"}
    assert row["attempts"] == row["usage_reports"] == int(spent)
    assert (row["input_tokens"], row["output_tokens"]) == ((7, 2) if spent else (0, 0))
    assert result is not None
    body = result.result.body
    if case in {"building", "generating", "selecting", "prepared"}:
        assert body["action"] == "pass" and body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert result.options_payload is None
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        invites._record_proactive_chat.assert_not_called()
        invites._record_invite_delivery_persistent.assert_not_awaited()
        if case == "prepared":
            invites._release_proactive_turn.assert_awaited_once_with(mgr, mgr.current_speech_id)
        else:
            mgr.prepare_proactive_delivery.assert_not_awaited()
        return
    assert body["action"] == "chat" and body["game_type"] == game and result.options_payload
    mgr.feed_tts_chunk.assert_awaited_once()
    mgr.finish_proactive_delivery.assert_awaited_once()
    invites._record_invite_delivery_persistent.assert_awaited_once()
    line = mgr.feed_tts_chunk.await_args.args[0]
    assert line == mgr.finish_proactive_delivery.await_args.args[0]
    if theater:
        assert line == ("阿八，" + _AUTHOR if case == "busy" else _LINE)
