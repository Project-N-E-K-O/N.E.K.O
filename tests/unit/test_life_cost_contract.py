"""Compare actual provider requests with and without an active studio, offline."""

import asyncio
import json
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import core, public_knowledge
from main_logic.hobby_ledger import HobbyLedger
from main_logic.omni_offline_client import _genai_support
from main_logic.role_runtime import expression, install_work, life_surface, resources, runtime
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager, _make_offline_session_for_callback_media,
)
from tests.unit.test_dedicated_judgment import dedicated as dedicated
from tests.unit.test_life_text_ingress import _input
from tests.unit.test_proactive_callback_delivery import _queue
from tests.unit.test_proactive_sm_integration import _make_mgr, _make_voice_sess
from tests.unit.test_role_supervisor import collect, say
from tests.unit.test_turn_context_request_view import (
    _client, _context, _handler, _saved, _text_step, _view,
)
from utils import preferences

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _install(manager, tmp_path, monkeypatch, enabled):
    monkeypatch.delenv("NEKO_HOBBIES", raising=False)
    monkeypatch.setattr(preferences, "aload_global_conversation_settings",
                        AsyncMock(return_value={"companionHobbies": enabled}))
    snapshot = preferences.ConversationSettingsSnapshot({"companionHobbies": enabled}, 1, None)
    monkeypatch.setattr(preferences, "aload_global_conversation_settings_snapshot", AsyncMock(return_value=snapshot))
    manager.character_basic_config = {manager.lanlan_name: {"_reserved": {"character_uid": "a" * 32}}}
    manager._config_manager = SimpleNamespace(app_docs_dir=tmp_path / str(enabled))
    manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="controller")
    owner = runtime.get_runtime(manager)
    life = owner.component("life")
    life.today = lambda: date(2026, 12, 17)
    return owner, life


@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("explicit", [False, True])
async def test_work_and_leisure_preserve_requests_and_history(tmp_path, monkeypatch, dedicated, provider, explicit):
    if not explicit:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    monkeypatch.setattr(_genai_support, "_GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda *_: None)
    monkeypatch.setattr("main_logic.core.turn.save_original", AsyncMock())
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(public_knowledge, "tool_available", lambda: False)
    inputs = ("一起工作吧", "今天下雨了", "/neko leisure", "听说你喜欢春天", "/neko work", "我回来啦")
    now = [0]
    desk = install_work.WorkDesk
    monkeypatch.setattr(install_work, "WorkDesk", lambda owner: desk(owner, clock=lambda: now[0]))

    async def capture(enabled):
        client = _client(provider, handler=_handler())
        client.script = [_text_step(provider, reply) for reply in ("好呀", "带把伞", "休息吧", "嗯", "继续", "欢迎")]
        session = _make_offline_session_for_callback_media()
        session.stream_text = AsyncMock(side_effect=client.stream_text)
        manager = _make_callback_media_manager(session)
        manager._start_turn_context = Mock(return_value=SimpleNamespace(session=session))
        manager._collect_turn_context = AsyncMock(return_value=_context())
        manager.handle_response_complete = AsyncMock()
        manager._focus_inline_decision = AsyncMock(return_value=False)
        manager.render_chat_blocks = AsyncMock(return_value=True)
        manager._send_turn_end_to_frontend = AsyncMock()
        owner, life = _install(manager, tmp_path, monkeypatch, enabled)
        try:
            for i, text in enumerate(inputs):
                now[0] = 0 if i < 2 else 900
                await manager._process_stream_input(_input(data=text, request_id=str(i)))
                await life.settle()
                if i == 0:
                    draft = life.work
            if enabled:
                assert life.work.id == draft.id and life.work.stage == 2 and life.desk.mode == "work"
            else:
                assert life.work is None
            assert len(client.requests) == len(inputs)
            assert manager.handle_response_complete.await_count == len(inputs)
            saved = _saved(client)
            assert all(text in saved for text in inputs)
            views = [_view(item, provider) for item in client.requests]
            assert all(any("往事" in body for _, body, _ in request) for request in views)
            # Explicit runtime opt-in already includes desk facts on unrelated
            # turns. Default operation only includes them on mode requests.
            for request in views[1::2]:
                assert any("role_observation" in body for _, body, _ in request) is explicit
            return views, saved
        finally:
            await owner.aclose()

    baseline = await capture(False)
    assert await capture(True) == baseline
    dedicated[0].assert_not_called()
    dedicated[1].ainvoke.assert_not_called()


async def test_reconnecting_native_chat_only_sends_the_requested_callback(tmp_path, monkeypatch, dedicated):
    async def capture(enabled):
        first, replacement = _make_voice_sess(), _make_voice_sess()
        first.prime_context = AsyncMock()
        replacement.prime_context = AsyncMock()
        manager = _make_mgr(first)
        owner, life = _install(manager, tmp_path, monkeypatch, enabled)
        try:
            assert life.desk.select("work")
            await life.settle()
            assert (life.work is not None) is enabled
            await install_work.send_action_state(manager, manager.websocket)
            expression.observe_voice(manager, "我还有五分钟就得走")
            await asyncio.sleep(0)
            runtime.session_ended(manager, first)
            manager.session = replacement
            await install_work.send_action_state(manager, manager.websocket)
            assert life.desk.select("leisure")
            await life.settle()
            assert first.inject_calls == replacement.inject_calls == 0
            _queue(manager, "delivery")
            assert await manager.trigger_agent_callbacks()
            assert replacement.inject_calls == 1
            first.prime_context.assert_not_awaited()
            replacement.prime_context.assert_not_awaited()
            return replacement.injected, replacement.injected_events
        finally:
            await owner.aclose()

    assert await capture(False) == await capture(True)
    dedicated[0].assert_not_called()
    dedicated[1].ainvoke.assert_not_called()


@pytest.mark.parametrize("configured", [False, True])
async def test_only_a_requested_review_can_spend_one_call_on_the_same_plan(tmp_path, monkeypatch, dedicated, configured):
    if not configured:
        monkeypatch.delenv("NEKO_DELIBERATION")
    manager = _make_mgr(_make_voice_sess())
    manager.user_language = "zh-CN"
    owner, life = _install(manager, tmp_path, monkeypatch, True)
    factory, model = dedicated
    revision = None

    async def click(op):
        nonlocal revision
        socket = manager.websocket
        await life_surface.handle(manager, socket, {"action": "life_surface", "op": op, "revision": revision})
        frame = socket.send_json.await_args.args[0]
        assert frame["op"] == op and frame["result"] == "ok"
        revision = frame["revision"]
        return frame["plan"]

    def chat_context():
        reader = say(owner, "刚才的建议呢？")
        return expression.with_advice(_context(), reader).request_ephemeral().content

    try:
        book = HobbyLedger(*life.identity)
        for kind in ("cover", "journal"):
            book.visit(life.today(), choice=kind)
        before = chat_context()
        await click("sync")
        await click("reserve")
        local = await click("compare")
        assert local["status"] == ("available" if configured else "local")
        assert chat_context() == before
        factory.assert_not_called()
        model.ainvoke.assert_not_called()
        initial = await click("review")
        if configured:
            assert initial["status"] == "pending"
            reviews = owner.component("reviews")
            await collect(reviews)
            reads = Mock(wraps=reviews.read)
            monkeypatch.setattr(reviews, "read", reads)
            ready = await click("review")
            assert ready["status"] == "ready"
            reads.assert_called_once()
            reads.reset_mock()
            assert await click("compare") == ready
            reads.assert_called_once()
            model.ainvoke.assert_awaited_once()
            _, data = model.ainvoke.await_args.args[0]
            assert json.loads(data.content)["facts"] == {
                "joint_cover_naming_in_days": "1", "cover_to_next_stage_s": "900", "story_to_next_stage_s": "900",
            }
        else:
            assert initial == local
        assert chat_context() == before
        manager.websocket = SimpleNamespace(send_json=AsyncMock(), _neko_action_scope="reopened")
        await click("sync")
        await click("compare")
        assert manager.session.inject_calls == 0
        assert model.ainvoke.await_count == factory.await_count == int(configured)
        counts = resources.inference_budget.snapshot()["deliberation"]
        assert counts["attempts"] == counts["usage_reports"] == int(configured)
    finally:
        await owner.aclose()
