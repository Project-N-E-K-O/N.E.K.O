"""Character publication must preserve reads without recreating old JSON files."""
import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def character(monkeypatch, tmp_path):
    from app.memory_server import locale_state, review, runtime

    name = "OldCharacter"
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(runtime._config_manager, "aload_characters", AsyncMock(return_value={"猫娘": {name: {}}}))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    monkeypatch.setattr(locale_state, "_character_locale_admission_orders", {})
    monkeypatch.setattr(locale_state, "_locale_path", lambda key: str(tmp_path / key / "prompt_locale.json"))
    return name


@pytest.mark.unit
@pytest.mark.parametrize("failure", [
    "get_character_prompt_locale_state",
    "reserve_character_prompt_locale_order",
    "record_character_prompt_locale_state",
])
async def test_prompt_locale_storage_failure_is_retryable(monkeypatch, character, failure):
    from fastapi import HTTPException
    from app.memory_server import locale_state, routes

    def unavailable(*args, **kwargs):
        raise locale_state.PromptLocalePersistenceError("private file path")

    with monkeypatch.context() as fault:
        fault.setattr(locale_state, failure, unavailable)
        with pytest.raises(HTTPException) as error:
            if failure == "get_character_prompt_locale_state":
                await routes.get_prompt_locale_preference(character)
            else:
                await routes.set_prompt_locale_preference(
                    character, routes.PromptLocalePreferenceRequest(language="ja"),
                )
    assert error.value.status_code == 503
    assert error.value.headers["Retry-After"] == "1"
    assert "private file path" not in str(error.value.detail)
    assert (await routes.get_prompt_locale_preference(character))["language"] is None
    saved = await routes.set_prompt_locale_preference(
        character, routes.PromptLocalePreferenceRequest(language="ja"),
    )
    assert saved["language"] == "ja"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["held", "retired"])
async def test_locale_does_not_recreate_a_released_character(character, phase, tmp_path):
    from app.memory_server import review, routes

    if phase == "held":
        review._publication_held_derived_task_names.add(character)
    else:
        review._retired_derived_task_names.add(character)
    await routes._write_new_dialog_locale(character, "en", None, locale_admission_order=31)
    assert not (tmp_path / character).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["rollback", "replacement", "republished", "removed", "superseded", "immediate_read"])
async def test_language_chosen_during_release_only_replays_for_original_character(
    monkeypatch, character, tmp_path, outcome,
):
    from app.memory_server import locale_state, review, routes, runtime

    class ContextReadReached(Exception):
        pass

    class StopAtRead:
        async def __aenter__(self):
            raise ContextReadReached

        async def __aexit__(self, *args):
            pass

    monkeypatch.setattr(runtime, "_get_settle_lock", lambda name: StopAtRead())
    monkeypatch.setattr(runtime, "outbox", None)
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(routes, "_new_dialog_locale_generations", {})
    monkeypatch.setattr(routes, "_held_new_dialog_locales", {})
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    identity = 42
    monkeypatch.setattr(review, "_capture_character_admission_generation", lambda name: identity)

    async def time_out(name, deadline):
        nonlocal identity
        for language in ("en", "zh-TW"):
            with pytest.raises(ContextReadReached):
                await routes._new_dialog(name, language)
        assert not (tmp_path / name).exists()
        if outcome == "replacement":
            identity += 1
        if outcome == "republished":
            routes._replace_locale_identity(name)
        if outcome == "removed":
            runtime._config_manager.aload_characters.return_value = {"猫娘": {}}
        return False

    monkeypatch.setattr(runtime, "_wait_for_character_requests", time_out)
    before = set(runtime._BACKGROUND_TASKS)
    response = await runtime.release_character_resources(
        character, hold_derived_task_admission=True,
        derived_task_claim_token=f"release-locale-{outcome}", derived_task_claim_generation=identity,
    )
    assert response.status_code == 503
    if outcome == "superseded":
        with pytest.raises(ContextReadReached):
            await routes._new_dialog(character, "ja")
    if outcome == "immediate_read":
        with pytest.raises(ContextReadReached):
            await routes._new_dialog(character, render_language="en")
        assert locale_state.get_character_prompt_locale(character) == "zh-TW"
    await asyncio.gather(*(set(runtime._BACKGROUND_TASKS) - before))
    if outcome in ("removed", "replacement", "republished"):
        assert not (tmp_path / character).exists()
        return
    saved, order = locale_state.get_character_prompt_locale_state(character)
    assert saved == ("ja" if outcome == "superseded" else "zh-TW")
    assert routes._new_dialog_locale_generations[character] == order
    assert (tmp_path / character / "prompt_locale.json").exists()


@pytest.mark.asyncio
async def test_locale_worker_rechecks_admission_after_reservation(monkeypatch, character, tmp_path):
    from app.memory_server import locale_state, review, routes

    def reserve(name, *, order):
        review._publication_held_derived_task_names.add(name)
        return order

    monkeypatch.setattr(locale_state, "reserve_character_prompt_locale_order", reserve)
    await routes._write_new_dialog_locale(character, "en", None, locale_admission_order=35)
    assert not (tmp_path / character).exists()


@pytest.mark.asyncio
async def test_locale_worker_drains_before_release_on_cancellation(monkeypatch, character):
    from app.memory_server import locale_state, routes, runtime

    started = asyncio.Event()
    finish = threading.Event()
    loop = asyncio.get_running_loop()

    def reserve(name, *, order):
        loop.call_soon_threadsafe(started.set)
        assert finish.wait(30)
        return order

    monkeypatch.setattr(locale_state, "reserve_character_prompt_locale_order", reserve)
    task = asyncio.create_task(routes._write_new_dialog_locale(character, "en", None, locale_admission_order=42))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done and task.cancelled()
        assert not await runtime._wait_for_character_requests(character, loop.time() + 0.02)
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert await runtime._wait_for_character_requests(character, loop.time() + 1)


@pytest.mark.asyncio
async def test_locale_rechecks_inside_worker_when_release_begins_in_executor_queue(monkeypatch, character, tmp_path):
    from app.memory_server import review, routes

    original = asyncio.to_thread

    async def queue_until_held(write, *args, **kwargs):
        review._publication_held_derived_task_names.add(character)
        return await original(write, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", queue_until_held)
    assert await routes._write_new_dialog_locale(character, "en", None, locale_admission_order=42) is False
    assert not (tmp_path / character).exists()


@pytest.mark.asyncio
async def test_deferred_locale_stays_pending_while_held(monkeypatch, character):
    from app.memory_server import review, routes, runtime

    review._publication_held_derived_task_names.add(character)
    outbox = AsyncMock()
    monkeypatch.setattr(runtime, "outbox", outbox)
    await routes._defer_new_dialog_locale(character, "en", 42)
    outbox.aappend_pending.assert_not_awaited()
    await routes._run_durable_new_dialog_locale_retry(
        character, "en", 42, locale_admission_order=42, op_id="deferred-locale",
    )
    outbox.aappend_done.assert_not_awaited()
    outbox.aappend_attempt.assert_not_awaited()


@pytest.fixture
def stores(monkeypatch, character, tmp_path):
    from app.memory_server import runtime
    from memory.facts import FactStore
    from memory.persona import PersonaManager
    from memory.reflection import ReflectionEngine

    config = SimpleNamespace(
        memory_dir=tmp_path,
        load_root_state=lambda: {},
        aget_character_data=AsyncMock(return_value=(
            "Owner", character, {}, {}, {"human": "Owner", "system": "SYS"}, {}, {}, {}, {},
        )),
    )
    persona = PersonaManager()
    facts = FactStore()
    reflection = ReflectionEngine(facts, persona)
    for manager in (persona, facts, reflection):
        manager._config_manager = config
    monkeypatch.setattr(runtime, "persona_manager", persona)
    monkeypatch.setattr(runtime, "reflection_engine", reflection)
    monkeypatch.setattr(runtime, "fact_store", facts)
    monkeypatch.setattr(runtime, "settings_manager", SimpleNamespace(get_settings=lambda name: {"Owner": {"topic": "cats"}}))
    return persona, reflection


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["settings", "group", "expanded"])
async def test_publication_reads_do_not_initialize_old_directories(character, stores, tmp_path, route):
    from app.memory_server import review, routes

    review._publication_held_derived_task_names.add(character)
    if route == "settings":
        rendered = await routes.get_settings(character)
        assert "cats" in rendered
    else:
        response = await routes.get_scoped_context(character, routes.ScopedContextRequest(
            subjects=[{"subject_kind": "group_chat", "subject_id": "qq:7788"}],
            language="en", expand_cross_group_participants=route == "expanded",
        ))
        assert response.status_code == 200
    assert not (tmp_path / character).exists()


@pytest.mark.asyncio
async def test_settings_keep_existing_content_without_saving_during_publication(
    monkeypatch, character, stores, tmp_path,
):
    from app.memory_server import review, routes

    persona, reflection = stores
    monkeypatch.setattr(persona, "_async_sync_character_card", AsyncMock(return_value=False))
    monkeypatch.setattr(reflection, "_apply_update_reflection_suppressions", lambda rows: True)
    monkeypatch.setattr(persona, "_apply_update_suppressions", lambda data: True)
    monkeypatch.setattr(reflection, "asave_reflections", AsyncMock())
    monkeypatch.setattr(persona, "asave_persona", AsyncMock())
    persona._personas[character] = {
        "master": {"facts": [{"text": "plays the cello", "protected": True, "source": "character_card"}]},
    }
    review._retired_derived_task_names.add(character)
    assert "plays the cello" in await routes.get_settings(character)
    persona.asave_persona.assert_not_awaited()
    reflection.asave_reflections.assert_not_awaited()
    review._retired_derived_task_names.clear()
    await routes.get_settings(character)
    persona.asave_persona.assert_awaited()
    reflection.asave_reflections.assert_awaited()


@pytest.mark.asyncio
async def test_scoped_read_preserves_old_facts_and_does_not_cache_missing_data(
    character, stores, tmp_path, monkeypatch,
):
    from app.memory_server import review, runtime
    from memory.render_writes import guard_render_writes

    facts = runtime.fact_store
    monkeypatch.setattr(facts, "_facts_archive_path", lambda name: pytest.fail("would create the archive directory"))
    path = tmp_path / character / "facts.json"
    review._publication_held_derived_task_names.add(character)
    with guard_render_writes(runtime._optional_character_write):
        assert await facts.aload_facts(character) == []
        assert character not in facts._facts
        path.parent.mkdir()
        original = '[{"entity": "user", "text": "cello"}]'
        path.write_text(original, encoding="utf-8")
        assert await facts.aload_facts(character) == [{"entity": "master", "text": "cello"}]
        assert character not in facts._facts
        assert path.read_text(encoding="utf-8") == original


@pytest.mark.asyncio
async def test_hold_while_waiting_for_persona_lock_skips_the_write(
    monkeypatch, character, stores, tmp_path,
):
    from app.memory_server import review, routes, runtime

    persona, _ = stores
    entered = asyncio.Event()
    original = persona.aupdate_suppressions

    async def notify(name):
        entered.set()
        await original(name)

    monkeypatch.setattr(persona, "aupdate_suppressions", notify)
    async with persona._get_alock(character):
        task = asyncio.create_task(routes.get_settings(character))
        await asyncio.wait_for(entered.wait(), timeout=3)
        assert not runtime._active_character_requests.get(character)
        review._publication_held_derived_task_names.add(character)
    assert "cats" in await task
    assert not (tmp_path / character / "persona.json").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [
    "reflection-read", "reflection-archive", "persona-read", "persona-migration", "persona-cold",
])
async def test_cancelled_render_keeps_admission_and_lock_until_worker_finishes(
    monkeypatch, character, stores, tmp_path, stage,
):
    from app.memory_server import runtime
    from memory.archive_shards import REFLECTION_ARCHIVE_DIRNAME
    from memory.render_writes import guard_render_writes
    from utils import file_utils

    persona, reflection = stores
    directory = tmp_path / character
    directory.mkdir()
    owner, method = file_utils, "read_json"
    if stage.startswith("reflection"):
        manager = reflection
        render = reflection.aupdate_suppressions
        (directory / "reflections.json").write_text(json.dumps([
            {"id": "active", "status": "confirmed", "recent_mentions": ["2000-01-01"]},
            {"id": "old", "status": "denied", "denied_at": "2000-01-01"},
        ]), encoding="utf-8")
        if stage == "reflection-archive":
            method = "atomic_write_json"
    else:
        manager = persona
        render = persona.aensure_persona
        (directory / "persona.json").write_text("{}", encoding="utf-8")
        if stage == "persona-migration":
            owner, method = persona, "_resolve_settings_path"
        elif stage == "persona-cold":
            owner, method = persona, "_drop_cold_copies"
            render = persona.aupdate_suppressions

    loop = asyncio.get_running_loop()
    started, stopped = asyncio.Event(), asyncio.Event()
    finish = threading.Event()
    original = getattr(owner, method)

    def block_worker(*args, **kwargs):
        if stage == "reflection-archive" and Path(args[0]).parent.name != REFLECTION_ARCHIVE_DIRNAME:
            return original(*args, **kwargs)
        loop.call_soon_threadsafe(started.set)
        try:
            assert finish.wait(30)
            return original(*args, **kwargs)
        finally:
            loop.call_soon_threadsafe(stopped.set)

    monkeypatch.setattr(owner, method, block_worker)
    with guard_render_writes(runtime._optional_character_write):
        task = asyncio.create_task(render(character))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        assert runtime._active_character_requests[character] == 1
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        assert not await runtime._wait_for_character_requests(character, loop.time() + 0.02)
        assert manager._get_alock(character).locked() and not task.done()
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
        if started.is_set():
            await asyncio.wait_for(stopped.wait(), timeout=3)
    assert task.cancelled()
    assert not manager._get_alock(character).locked()
    assert not runtime._active_character_requests.get(character)
    if stage == "reflection-read":
        assert not (directory / REFLECTION_ARCHIVE_DIRNAME).exists()
        active = json.loads((directory / "reflections.json").read_text(encoding="utf-8"))
        assert active[0]["recent_mentions"] == ["2000-01-01"]
    elif stage == "reflection-archive":
        shard, = (directory / REFLECTION_ARCHIVE_DIRNAME).glob("*.json")
        assert [row["id"] for row in json.loads(shard.read_text(encoding="utf-8"))] == ["old"]
        active = json.loads((directory / "reflections.json").read_text(encoding="utf-8"))
        assert [row["id"] for row in active] == ["active"]


@pytest.mark.asyncio
async def test_persona_load_outside_render_remains_cancellable(monkeypatch, character, stores):
    persona, _ = stores
    started, finish = asyncio.Event(), asyncio.Event()

    async def load(name):
        started.set()
        await finish.wait()

    monkeypatch.setattr(persona, "_aensure_persona_locked", load)
    task = asyncio.create_task(persona.aensure_persona(character))
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        done, _ = await asyncio.wait({task}, timeout=1)
        assert task in done and task.cancelled()
    finally:
        finish.set()
        await asyncio.gather(task, return_exceptions=True)
