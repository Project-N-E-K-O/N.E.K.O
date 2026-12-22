"""Local-only checks at the ordinary query handler and messenger candidate."""

import asyncio
from itertools import product
from unittest.mock import AsyncMock, Mock

import pytest

from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
from config.prompts.prompts_task_tools import QUERY_TOOL_NAME, TASK_TOOL_QUERY_UNREACHABLE
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.proactive_chat import generation
from main_logic.proactive_chat.messenger import MessengerTurnOutcome
from main_logic.role_runtime.runtime import get_runtime, interrupt
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    mgr = ToolCallingMixin()
    mgr.lanlan_name = "Test"
    mgr.character_basic_config = {"Test": {"_reserved": {"character_uid": "b" * 32}}}
    mgr.session = object()
    mgr.tool_registry = ToolRegistry()
    return mgr


def query(mgr, handler, **details):
    mgr.tool_registry.register(ToolDefinition(
        name=QUERY_TOOL_NAME, description="Local lookup", handler=handler, metadata={"source": "builtin"},
    ))
    return mgr._make_tool_call_handler(mgr.session)(ToolCall(QUERY_TOOL_NAME, {"question": "status", **details}, "q1"))


def draft(mgr, monkeypatch, request, *, preempted=lambda: False, recheck_consent=None):
    monkeypatch.setattr(generation, "request_messenger_proactive_turn", request)
    return generation._messenger_candidate(
        mgr, {"topic": "fixture"}, character_name=mgr.lanlan_name, log=None, preempted=preempted,
        recheck_consent=recheck_consent,
    )


def branches(host):
    return {s.kind for s in host.kernel.list_sessions() if s.parent_id == host.root.session_id}


@pytest.mark.parametrize("slow", [False, True])
@pytest.mark.parametrize("mode", [None, "1"], ids=["default", "explicit"])
async def test_registered_task_lookup_reads_once_without_marking_action(manager, monkeypatch, slow, mode):
    if mode is None:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    else:
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", mode)
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    manager._is_agent_enabled = manager._nekopower_master_on = lambda: True
    manager.user_language = "en"
    manager.input_mode = "text"
    host = get_runtime(manager)
    clock = Mock(return_value=host.kernel._clock())
    monkeypatch.setattr(host.kernel, "_clock", clock)

    async def answer(*_):
        assert branches(host) == {"task_query"}
        if slow:
            # The tool needs a final tick after its timeout to return the localized result.
            clock.return_value += TASK_TOOL_TIMEOUT_SECONDS + 0.01
            await asyncio.sleep(0)
            return None, False
        return {"text": "in progress"}, True

    manager._post_to_task_system = AsyncMock(side_effect=answer)
    manager._register_task_tools()
    call = ToolCall(QUERY_TOOL_NAME, {"question": "status", "id": "abc123"}, "q1")
    result = await manager._make_tool_call_handler(manager.session)(call)
    expected = TASK_TOOL_QUERY_UNREACHABLE["en"] if slow else "in progress"
    assert result.output == expected and not result.is_error
    manager._post_to_task_system.assert_awaited_once_with(
        "/nekopower/query", {"text": "status", "id": "abc123", "language": "en", "lanlan_name": "Test"},
    )
    assert not getattr(manager, "_turn_acted_through_tools", False) and not branches(host)


async def test_same_role_query_and_draft_have_separate_receipts(manager, monkeypatch):
    host = get_runtime(manager)
    running = asyncio.Event()
    projected = []
    publish = host.kernel.publish

    def save(branch, data, **opts):
        projected.append(data)
        return publish(branch, data, **opts)

    monkeypatch.setattr(host.kernel, "publish", save)

    async def lookup(args):
        assert args == {"question": "status"}
        running.set()
        await ready.wait()
        return "10 min"

    ready = asyncio.Event()

    async def prepare(payload, **kwargs):
        edges = branches(host)
        ready.set()
        assert edges == {"task_query", "messenger"}
        return MessengerTurnOutcome(True, text="draft", tools_called=("fixture",))

    manager.finish_proactive_delivery = AsyncMock()
    lookup_task = asyncio.create_task(query(manager, lookup))
    await asyncio.wait_for(running.wait(), 1)
    outcome = await draft(manager, monkeypatch, prepare)
    assert outcome.text == "draft" and outcome.tools_called == ("fixture",)
    manager.finish_proactive_delivery.assert_not_called()
    result = await lookup_task
    assert result.output == "10 min" and not result.is_error
    assert {"text": "draft"} in projected and {"text": "10 min"} in projected
    assert len(projected) == 3 and projected[0] == {"detail": False} and not branches(host)


async def test_long_query_projects_length_only_and_returns_intact(manager, monkeypatch):
    host = get_runtime(manager)
    publish = host.kernel.publish
    contents = []

    def inspect(branch, data, **opts):
        contents.append(data)
        return publish(branch, data, **opts)

    monkeypatch.setattr(host.kernel, "publish", inspect)
    text = "a" * 2048
    result = await query(manager, lambda _: text)
    assert result.output == text and contents == [{"detail": False}, {"length": len(text)}]
    assert not branches(host)


async def test_interruption_during_lookup_suppresses_old_result(manager):
    async def lookup(_):
        interrupt(manager)
        return "obsolete"

    result = await query(manager, lookup)
    assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
    assert not branches(get_runtime(manager))


@pytest.mark.parametrize("when", ["bubble", "lookup"])
async def test_completed_reload_invalidates_same_session_query(manager, monkeypatch, when):
    host = get_runtime(manager)
    publish = Mock(wraps=host.kernel.publish)
    monkeypatch.setattr(host.kernel, "publish", publish)

    async def bubble(_):
        if when == "bubble":
            manager._reload_generation = 1

    async def lookup(_):
        if when == "lookup":
            manager._reload_generation = 1
        return "obsolete"

    manager._push_focus_thinking = bubble
    handler = AsyncMock(side_effect=lookup)
    result = await query(manager, handler)
    assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
    assert handler.await_count == publish.call_count == int(when == "lookup")
    assert not getattr(manager, "_turn_acted_through_tools", False) and not branches(host)


async def test_paused_role_does_not_fall_back_and_resumes_after_reload(manager, monkeypatch):
    host = get_runtime(manager)
    manager._reload_pending = True
    handler = AsyncMock(return_value="current")
    candidate = AsyncMock(return_value=MessengerTurnOutcome(True, text="draft"))
    result = await query(manager, handler)
    assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
    assert await draft(manager, monkeypatch, candidate) is None
    handler.assert_not_awaited()
    candidate.assert_not_awaited()
    manager._reload_pending = False
    assert get_runtime(manager) is host
    assert (await query(manager, handler)).output == "current"
    assert (await draft(manager, monkeypatch, candidate)).text == "draft"
    handler.assert_awaited_once()
    candidate.assert_awaited_once()
    assert not branches(host)


async def test_messenger_keeps_fallback_and_drops_preempted_draft(manager, monkeypatch):
    host = get_runtime(manager)
    fallback = MessengerTurnOutcome(False, fallback=True, reason="empty")
    assert await draft(manager, monkeypatch, AsyncMock(return_value=fallback)) is fallback
    superseded = asyncio.Event()

    async def prepare(payload, **kwargs):
        superseded.set()
        return MessengerTurnOutcome(True, text="obsolete")

    assert await draft(manager, monkeypatch, prepare, preempted=superseded.is_set) is None
    assert not branches(host)


@pytest.mark.parametrize("switch,material", [
    *product(
        ("unchanged", "off", "off_on", "saved_off", "read_error", "takeover"),
        ("image", "screen_text", "plain", "activity"),
    ),
    *product(("unchanged", "saved_off"), ("activity_only", "plain_activity")),
    *product(("off_after_read", "language_after_read", "language_before_read", "writing"), ("plain", "activity_only")),
    ("unchanged", "private"),
    ("expired", "plain"),
])
async def test_messenger_screen_change_before_partition_request(manager, monkeypatch, tmp_path, material, switch):
    from types import SimpleNamespace

    from main_logic.proactive_chat import contracts
    from main_logic.proactive_chat.attention import ProactiveDispatch
    from main_logic.role_runtime import resources
    from utils import preferences

    manager.state = SimpleNamespace(is_proactive_preempted=lambda _: False)
    activity = material in ("activity", "activity_only")
    tier = {"private": "private", "activity_only": "activity", "plain_activity": "activity"}.get(material, "screen")
    manager._proactive_vision_enabled = tier != "activity"
    manager._proactive_vision_revocation_epoch = 0
    host = get_runtime(manager)
    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)
    prepared = False
    saved = []
    between = switch in ("off_after_read", "language_after_read")
    before = switch in ("saved_off", "language_before_read")
    writing = switch == "writing"
    writer = None
    update = {"userLanguage": "ja"} if switch.startswith("language_") else {"proactiveVisionEnabled": False}
    read = preferences.aload_global_conversation_settings
    if tier == "private":
        generation_read = Mock(wraps=preferences.get_preferences_write_generation)
        monkeypatch.setattr(preferences, "get_preferences_write_generation", generation_read)
    if between or before or writing:
        from utils.config_manager import ConfigManager

        config = ConfigManager.__new__(ConfigManager)
        config.docs_dir = tmp_path
        config.app_docs_dir = config.anchor_root = config.committed_selected_root = tmp_path
        config.config_dir = tmp_path / "config"
        config.project_config_dir = tmp_path / "bundle"
        config.config_dir.mkdir()
        config._isolated_runtime = True
        config._verbose = False
        config._readable_docs_dir = None
        config.recovery_committed_root_unavailable = False
        monkeypatch.setattr(preferences, "_config_manager", config)
        monkeypatch.setattr(preferences, "_preferences_write_generation", 0)
        monkeypatch.setattr(preferences, "PREFERENCES_FILE", str(config.config_dir / "user_preferences.json"))
        monkeypatch.setattr("utils.module_warmup.request_config_rewarm", Mock())

    if writing:
        import threading

        loop = asyncio.get_running_loop()
        published = asyncio.Event()
        resume = threading.Event()
        bump = preferences._bump_preferences_write_generation

        def pause_before_bump():
            # The save worker still owns the store lock but the new file is visible.
            loop.call_soon_threadsafe(published.set)
            if not resume.wait(timeout=5):
                raise TimeoutError("the candidate waited for the writer")
            bump()

        monkeypatch.setattr(preferences, "_bump_preferences_write_generation", pause_before_bump)

    async def current_settings(*, strict):
        nonlocal writer
        assert strict
        if between or before or writing:
            snapshot = await read(strict=True)
            if prepared and writing and writer is None:
                assert snapshot == {} and not request.await_count
                writer = asyncio.create_task(preferences.asave_global_conversation_settings_versioned(update))
                await asyncio.wait_for(published.wait(), timeout=5)
            if prepared and between and not saved:
                # A completed read can still hand the waiting partition an
                # older value after another local writer has committed.
                assert snapshot == {} and not request.await_count
                saved.append(await preferences.asave_global_conversation_settings_versioned(update))
            return snapshot
        if prepared and switch == "read_error":
            raise OSError("settings unavailable")
        if prepared and switch == "takeover":
            await asyncio.sleep(0)
            manager.state.is_proactive_preempted = lambda _: True
        if prepared and switch == "expired":
            from main_logic.role_runtime import execution

            await asyncio.sleep(0)
            # Only the scheduled branch expires while settings are being read.
            later = host.kernel._clock() + execution._MESSENGER.ttl + 1
            monkeypatch.setattr(host.kernel, "_clock", lambda: later)
        return {}

    settings = AsyncMock(side_effect=current_settings)
    monkeypatch.setattr(preferences, "aload_global_conversation_settings", settings)
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *a, **kw: True)
    request = AsyncMock(return_value=MessengerTurnOutcome(True, text="local reply"))
    done = generation.Phase2Generation(result=contracts.ProactiveChatResult(body={"done": True}))
    fallback = AsyncMock(return_value=done)
    release = AsyncMock(return_value=False)
    monkeypatch.setattr(generation, "request_messenger_proactive_turn", request)
    monkeypatch.setattr(generation, "_generate_phase2_stream", fallback)
    monkeypatch.setattr(generation, "_finalize_messenger_phase2_output", AsyncMock(return_value=done))
    monkeypatch.setattr(generation, "_release_proactive_turn", release)

    def switch_screen():
        nonlocal prepared
        prepared = True
        if before:
            # The store has committed but the manager has not seen a UI update yet.
            saved.append(preferences.save_global_conversation_settings_versioned(update))
        if switch in ("off", "off_on"):
            manager._proactive_vision_enabled = False
            manager._proactive_vision_revocation_epoch += 1
            if switch == "off_on":
                manager._proactive_vision_enabled = True

    build = generation.build_messenger_turn_payload
    marker = "SYNTHETIC-SCREEN-NOTE"
    activity_marker = "SYNTHETIC-ACTIVITY-NOTE"

    async def activity_privacy():
        return await preferences.ais_privacy_mode_enabled(fail_closed=True)

    def capture(**kwargs):
        payload = build(**kwargs)
        assert bool(payload["images"]) == (material == "image")
        assert (marker in payload["prompt_text"]) == (material == "screen_text")
        assert (activity_marker in payload["prompt_text"]) == activity
        # Even a plain turn can reuse earlier screen or activity history.
        assert payload["context_tier"] == tier
        # Queued after preparation, before the partition's scheduled request.
        asyncio.get_running_loop().call_soon(switch_screen)
        return payload

    monkeypatch.setattr(generation, "build_messenger_turn_payload", capture)
    context = generation.Phase2PromptContext(
        music_playing_hint="", character_prompt="", inner_thoughts="", state_section=activity_marker if activity else "",
        memory_context="", recent_chats_section="", screen_section=marker if material == "screen_text" else "",
        external_section="", music_section="", meme_section="", source_instruction="", output_format_section="",
    )
    reply = Mock()
    try:
        result = await generation._run_phase2_generation(
            dispatch=ProactiveDispatch(host.kernel.role_id, lambda: True), mgr=manager, proactive_sid="s",
            model_config=SimpleNamespace(conversation_model="local", vision_model="local", has_vision_model=True),
            character_name=manager.lanlan_name, proactive_lang="en", master_name="Local", system_prompt="local",
            dynamic_context="", screenshot_b64="data:image/png;base64,VEVTVA==" if material == "image" else None,
            focus_thinking=False, expects_source_tag=True, active_channels=[], selected_music_link=None,
            selected_meme_link=None, music_content=None, meme_content=None, is_playing_music=False,
            music_cooldown=False,
            messenger_privacy_mode_check=activity_privacy if activity else AsyncMock(return_value=tier == "private"),
            vision_consent_required=material == "screen_text", prompt_context=context, on_model_reply=reply,
        )
        stopped = switch not in ("unchanged", "language_before_read") and tier != "private"
        assert prepared
        if writing:
            import json

            assert writer is not None and published.is_set() and not writer.done()
            assert preferences.get_preferences_write_generation() == 0
            rows = json.loads((config.config_dir / "user_preferences.json").read_bytes())
            entry = next(row for row in rows if row.get("model_path") == preferences.GLOBAL_CONVERSATION_KEY)
            assert entry["proactiveVisionEnabled"] is False
        if between or before:
            assert len(saved) == 1 and saved[0].success and saved[0].snapshot.settings == update
        if tier == "private":
            settings.assert_not_awaited()
            generation_read.assert_not_called()
        assert manager._proactive_vision_revocation_epoch == int(switch in ("off", "off_on"))
        assert request.await_count == reply.call_count == int(not stopped)
        if writing:
            # One final read only. The activity tier also checks privacy twice at preparation.
            assert settings.await_count == (3 if tier == "activity" else 2)
        assert pool.snapshot()["proactive"]["attempts"] == int(not stopped)
        assert pool.diagnostics()["active"] == 0
        fallback.assert_not_awaited()
        assert not branches(host)
        if stopped and switch == "takeover":
            assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        elif switch == "expired":
            assert host.current() and not manager.state.is_proactive_preempted("s")
            release.assert_awaited_once_with(manager, "s")
            assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MESSENGER_UNAVAILABLE
        elif stopped:
            release.assert_awaited_once_with(manager, "s")
            assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_PRIVACY
    finally:
        try:
            if writer is not None:
                resume.set()
                committed = await asyncio.wait_for(writer, timeout=5)
                assert committed.success and preferences.get_preferences_write_generation() == 1
        finally:
            await host.aclose()


@pytest.mark.parametrize("mode", ["disabled", "no_profile"])
async def test_legacy_runtime_runs_each_original_once(manager, monkeypatch, mode):
    from utils import preferences

    generation_read = Mock(wraps=preferences.get_preferences_write_generation)
    monkeypatch.setattr(preferences, "get_preferences_write_generation", generation_read)
    if mode == "disabled":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    else:
        manager.character_basic_config = {}
    lookup = AsyncMock(return_value="10 min")
    candidate = AsyncMock(return_value=MessengerTurnOutcome(True, text="draft"))
    assert (await query(manager, lookup)).output == "10 min"
    recheck = AsyncMock()
    assert (await draft(manager, monkeypatch, candidate, recheck_consent=recheck)).text == "draft"
    if mode == "disabled":
        recheck.assert_not_awaited()
        generation_read.assert_not_called()
    else:
        recheck.assert_awaited_once()
    lookup.assert_awaited_once()
    candidate.assert_awaited_once()
    assert getattr(manager, "_role_runtime", None) is None


async def test_progress_and_final_read_follow_the_querying_role(manager, monkeypatch):
    peer = ToolCallingMixin()
    peer.lanlan_name = "Other"
    peer.character_basic_config = {"Other": {"_reserved": {"character_uid": "c" * 32}}}
    peer.session = object()
    peer.tool_registry = ToolRegistry()
    first, second = get_runtime(manager), get_runtime(peer)
    seen = []
    ready = asyncio.Event()
    resume = asyncio.Event()

    def observe(host):
        publish = host.kernel.publish

        def record(branch, data, **kwargs):
            revision = publish(branch, data, **kwargs)
            view = host.kernel.read(host.root, branch, revision=revision)
            seen.append((host.manager.lanlan_name, revision, view))
            return revision

        monkeypatch.setattr(host.kernel, "publish", record)

    async def lookup(args):
        assert args == {"question": "status", "id": "local-task"}
        ready.set()
        await resume.wait()
        return "in progress"

    for host in first, second:
        observe(host)
    pending = asyncio.create_task(query(manager, lookup, id="local-task"))
    try:
        await asyncio.wait_for(ready.wait(), 1)
        assert seen == [("Test", 1, {"detail": True})]
        assert branches(first) == {"task_query"} and not branches(second)
        other = await query(peer, lambda _: "finished")
        assert other.output == "finished" and not other.is_error
    finally:
        resume.set()
        original = await pending
    assert original.output == "in progress" and not original.is_error
    assert seen[1:] == [
        ("Other", 1, {"detail": False}),
        ("Other", 2, {"text": "finished"}),
        ("Test", 2, {"text": "in progress"}),
    ]
    assert not branches(first) and not branches(second)


@pytest.mark.parametrize("kind", ["task_query", "messenger"])
@pytest.mark.parametrize("stop", ["cancel", "close"])
async def test_pending_read_stops_once_without_a_second_attempt(manager, monkeypatch, kind, stop):
    from main_logic.role_runtime.runtime import close_all

    host = get_runtime(manager)
    started = asyncio.Event()
    finished = asyncio.Event()
    calls = []

    async def blocked(*args, **kwargs):
        calls.append(kind)
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if stop == "cancel":
                raise
            # Even a late successful answer cannot revive an expired branch.
            return "obsolete" if kind == "task_query" else MessengerTurnOutcome(True, text="obsolete")
        finally:
            finished.set()

    request = query(manager, blocked) if kind == "task_query" else draft(manager, monkeypatch, blocked)
    pending = asyncio.create_task(request)
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert branches(host) == {kind}
        if stop == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            await close_all([manager])
            await close_all([manager])
            result = await asyncio.wait_for(pending, 1)
            if kind == "task_query":
                assert result.is_error and result.output == {"error": "task_query_unavailable", "retry": False}
            else:
                assert result is None
        assert finished.is_set() and calls == [kind] and not branches(host)
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
