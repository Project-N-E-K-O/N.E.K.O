# -*- coding: utf-8 -*-
"""Regression tests for best-effort background compression after main-path failure.

Main-path update_history compression fails (e.g. repeated RPM limits) -> _on_compress_done(ok=False)
starts one shielded background compression; a successful main-path round -> ok=True retires covered background work. Failure backoff
(reusing review's Gate 6 pattern) avoids futile tasks every round during sustained summary-model failure.
"""
from __future__ import annotations

import asyncio
import json
import threading
from functools import partial
from itertools import chain, repeat
from unittest.mock import DEFAULT, AsyncMock, MagicMock, patch

import pytest

from utils.llm_client import AIMessage, HumanMessage, SystemMessage, messages_from_dict
from tests.fastapi_routes import iter_routes


def _history(n: int):
    out = []
    for i in range(n):
        out.append(HumanMessage(content=f"u{i}") if i % 2 == 0 else AIMessage(content=f"a{i}"))
    return out


async def _cleanup_task(task):
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            # Cleanup only: swallow CancelledError from cancel and any task-internal exceptions.
            pass


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_character_drains_old_identity_review_and_backup_tasks():
    from app import memory_server

    name = "即将改名角色"
    cancel_event = asyncio.Event()
    review_task = asyncio.create_task(asyncio.sleep(30))
    backup_task = asyncio.create_task(asyncio.sleep(30))
    memory_server.review.correction_cancel_flags[name] = cancel_event
    memory_server.review.correction_tasks[name] = review_task
    memory_server.review.compress_backup_tasks[name] = backup_task
    memory_server.review.compress_backup_task_generations[name] = ("old", 0)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = False

    with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
        memory_server.runtime, "_deferred_time_managers", [],
    ):
        result = await memory_server.runtime.release_character_resources(
            name,
            derived_task_claim_token="drain-claim",
            derived_task_claim_generation=0,
        )

    assert result["status"] == "success"
    assert result["cancelled_derived_tasks"] == 2
    assert cancel_event.is_set()
    assert review_task.cancelled()
    assert backup_task.cancelled()
    assert name not in memory_server.review.correction_tasks
    assert name not in memory_server.review.compress_backup_tasks
    assert name not in memory_server.review.compress_backup_task_generations
    fake_time_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_character_disposes_current_and_deferred_time_managers_once():
    """A hot-reload generation must not retain the character's SQLite handle."""
    from app import memory_server

    name = "热重载后删除角色"
    current_manager = MagicMock()
    current_manager.dispose_engine.return_value = False
    old_manager = MagicMock()
    old_manager.dispose_engine.return_value = True
    other_old_manager = MagicMock()
    other_old_manager.dispose_engine.return_value = False
    deferred = [old_manager, current_manager, old_manager, other_old_manager]

    with patch.object(memory_server.runtime, "time_manager", current_manager), patch.object(
        memory_server.runtime, "_deferred_time_managers", deferred,
    ):
        result = await memory_server.runtime.release_character_resources(
            name,
            derived_task_claim_token="cross-generation-claim",
            derived_task_claim_generation=0,
        )

        assert memory_server.runtime._deferred_time_managers == deferred

    assert result["status"] == "success"
    current_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    old_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    other_old_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_drains_inflight_process_and_fences_engine_recreation():
    """A pre-release write must finish, while queued writes cannot reopen SQLite."""
    from app import memory_server

    name = "发布窗口竞态角色"
    claim_token = "foreground-drain-claim"
    write_started = asyncio.Event()
    finish_write = asyncio.Event()
    order: list[str] = []

    async def _astore(*_args, **_kwargs):
        order.append("write_started")
        write_started.set()
        await finish_write.wait()
        order.append("write_finished")

    fake_time_manager = MagicMock()
    fake_time_manager.astore_conversation = AsyncMock(side_effect=_astore)
    fake_time_manager.dispose_engine.side_effect = lambda _name, **_kw: order.append("disposed") or True
    fake_recent = MagicMock()
    fake_recent.update_history = AsyncMock(return_value=None)
    fake_config = MagicMock()
    fake_config.aload_characters = AsyncMock(return_value={"猫娘": {name: {}}})
    request = memory_server.HistoryRequest(input_history="[]")

    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ), patch.object(
            memory_server.runtime, "recent_history_manager", fake_recent,
        ), patch.object(
            memory_server.runtime, "_config_manager", fake_config,
        ), patch.object(
            memory_server.runtime, "embedding_warmup_worker", None,
        ), patch.object(
            memory_server.post_turn, "_spawn_outbox_post_turn_signals", AsyncMock(),
        ), patch.object(
            memory_server.review, "maybe_spawn_review", AsyncMock(),
        ):
            process_task = asyncio.create_task(
                memory_server.process_conversation(request, name)
            )
            await asyncio.wait_for(write_started.wait(), timeout=1)

            release_task = asyncio.create_task(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=True,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                )
            )

            async def _wait_for_hold():
                while not memory_server.review.is_character_publication_held(name):
                    await asyncio.sleep(0)

            await asyncio.wait_for(_wait_for_hold(), timeout=1)
            assert memory_server.runtime._is_character_engine_admitted(name)
            assert "disposed" not in order
            finish_write.set()
            process_result = await process_task
            memory_server.runtime._end_character_request(name, context_token)
            context_token = None
            release_result = await release_task

            assert process_result == {"status": "processed"}
            assert release_result["status"] == "success"
            assert order == ["write_started", "write_finished", "disposed"]

            assert memory_server.runtime._begin_character_request(name) is None
            assert fake_time_manager.astore_conversation.await_count == 1
    finally:
        if context_token is not None:
            memory_server.runtime._end_character_request(name, context_token)
        await memory_server.review.release_character_derived_task_admission_claim(
            name,
            claim_token,
        )
        memory_server.review._retired_derived_task_names.discard(name)
        memory_server.review._publication_held_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("path_template", ["/cache/{name}", "/internal/memory/browser/snapshots/delete/{name}"])
async def test_publication_guard_rejects_new_write_with_non_success_status(path_template):
    from starlette.requests import Request

    from app import memory_server

    name = "已关闭准入角色"
    path = path_template.format(name=name)
    memory_server.review._publication_held_derived_task_names.add(name)
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "server": ("127.0.0.1", 48912),
            "client": ("127.0.0.1", 1),
        }
    )
    call_next = AsyncMock(side_effect=AssertionError("fenced request reached endpoint"))
    try:
        response = await memory_server.runtime.character_publication_guard(
            request,
            call_next,
        )
        assert response.status_code == 409
        assert json.loads(response.body)["status"] == "cancelled"
        call_next.assert_not_awaited()
    finally:
        memory_server.review._publication_held_derived_task_names.discard(name)


def _memory_server_request(path: str, method: str = "POST"):
    """Build the minimal ASGI scope the publication guard reads."""
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [],
            "server": ("127.0.0.1", 48912),
            "client": ("127.0.0.1", 1),
        }
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publication_guard_normalizes_the_path_name_like_the_endpoint():
    """The endpoint strips the name; admission must key on the same value."""
    from app import memory_server

    name = "两端归一角色"
    memory_server.review._publication_held_derived_task_names.add(name)
    call_next = AsyncMock(side_effect=AssertionError("fenced request reached endpoint"))
    try:
        response = await memory_server.runtime.character_publication_guard(
            _memory_server_request(f"/process/  {name} "),
            call_next,
        )
        assert response.status_code == 409
        call_next.assert_not_awaited()
    finally:
        memory_server.review._publication_held_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publication_guard_covers_group_memory_scoped_writes():
    """Scoped writes reach the same SQLite index, so they must be fenced+drained."""
    from starlette.responses import JSONResponse as StarletteJSONResponse

    from app import memory_server

    name = "群记忆写入角色"
    memory_server.review._publication_held_derived_task_names.discard(name)
    observed_active: list[int] = []

    async def _call_next(_request):
        observed_active.append(
            memory_server.runtime._active_character_requests.get(name, 0)
        )
        return StarletteJSONResponse({"status": "ok"})

    admitted = await memory_server.runtime.character_publication_guard(
        _memory_server_request(f"/internal/memory/{name}/scoped_facts"),
        _call_next,
    )
    assert admitted.status_code == 200
    # The drain ledger must see it, or release disposes it mid-write.
    assert observed_active == [1]
    assert memory_server.runtime._active_character_requests.get(name, 0) == 0

    memory_server.review._publication_held_derived_task_names.add(name)
    blocked = AsyncMock(side_effect=AssertionError("fenced request reached endpoint"))
    try:
        response = await memory_server.runtime.character_publication_guard(
            _memory_server_request(f"/internal/memory/{name}/scoped_history"),
            blocked,
        )
        assert response.status_code == 409
        blocked.assert_not_awaited()

        # Read-only scoped_context bypasses the fence (engine admission checks protect reads).
        read_next = AsyncMock(return_value=StarletteJSONResponse({"status": "ok"}))
        read_response = await memory_server.runtime.character_publication_guard(
            _memory_server_request(f"/internal/memory/{name}/scoped_context"),
            read_next,
        )
        assert read_response.status_code == 200
        read_next.assert_awaited_once()
    finally:
        memory_server.review._publication_held_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_admission_lease_survives_a_hold_flip_through_the_real_middleware():
    """The lease is a ContextVar set in middleware — prove it reaches the endpoint.

    Calling the guard directly (as the other tests do) runs it in the caller's
    own task, so it cannot show whether Starlette's middleware task spawn
    carries the lease downstream. Drive a real ASGI stack instead.
    """
    import httpx
    from fastapi import FastAPI

    from app import memory_server

    name = "租约穿透角色"
    observed: dict[str, object] = {}

    probe = FastAPI()
    probe.middleware("http")(memory_server.runtime.character_publication_guard)

    @probe.post("/process/{lanlan_name}")
    async def _probe_endpoint(lanlan_name: str):
        observed["active"] = memory_server.runtime._active_character_requests.get(
            lanlan_name, 0
        )
        observed["admitted"] = memory_server.runtime._is_character_engine_admitted(
            lanlan_name
        )
        # release sets hold only after this request enters: admitted writes must finish.
        memory_server.review._publication_held_derived_task_names.add(lanlan_name)
        observed["admitted_after_hold"] = (
            memory_server.runtime._is_character_engine_admitted(lanlan_name)
        )
        return {"status": "processed"}

    memory_server.review._publication_held_derived_task_names.discard(name)
    try:
        transport = httpx.ASGITransport(app=probe)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://memory-server-probe",
        ) as client:
            response = await client.post(f"/process/{name}")
            assert response.status_code == 200

            # Hold is active: reject the next request.
            blocked = await client.post(f"/process/{name}")
            assert blocked.status_code == 409
            assert blocked.json()["status"] == "cancelled"
    finally:
        memory_server.review._publication_held_derived_task_names.discard(name)

    assert observed["active"] == 1
    assert observed["admitted"] is True
    assert observed["admitted_after_hold"] is True
    # Ledger must return to zero after the request, or release can never drain.
    assert memory_server.runtime._active_character_requests.get(name, 0) == 0


@pytest.mark.unit
def test_every_character_scoped_route_is_classified_for_the_fence():
    """A new character-scoped writer must not silently miss the fence.

    Every ``{lanlan_name}`` route/method pair either enters the publication
    guard or is listed here as a deliberate read/control route. The list is the
    written-down boundary — adding an endpoint forces a decision about it.
    """
    from app import memory_server

    runtime = memory_server.runtime
    unfenced_by_design = {
        # Read-only: engine admission checks protect reads; fencing only interrupts them unnecessarily.
        ("/query_memory/{lanlan_name}", "POST"),
        ("/internal/memory/{lanlan_name}/scoped_context", "POST"),
        # Passively injected memory recall: read-only recall pool + pure computation, no character-file writes.
        ("/internal/memory/{lanlan_name}/turn_context", "POST"),
        # Read-only visit-memory browser enumeration (OD-18): no disk writes, explicitly unfenced by design.
        ("/internal/memory/{lanlan_name}/scoped_subjects", "GET"),
        # Read-only clear-generation query for keyed writes: reads tombstone files without writes.
        ("/internal/memory/{lanlan_name}/forget_epochs", "GET"),
        # User-triggered local repetition analysis: read-only history + pure computation, no character
        # files written. Engine read admission already rejects deleting/renaming characters; fencing only
        # needlessly fails a user click.
        ("/internal/memory/{lanlan_name}/repetition_insights", "POST"),
        ("/followup_topics/{lanlan_name}", "GET"),
        # Read-only derived shared user-profile slices: never writes character files.
        ("/user_profile/{lanlan_name}", "GET"),
        ("/get_recent_history/{lanlan_name}", "GET"),
        # The deleted-story management list projects existing public summaries.
        ("/internal/memory/{lanlan_name}/theater/stories", "GET"),
        ("/search_for_memory/{lanlan_name}/{query}", "GET"),
        ("/get_persona/{lanlan_name}", "GET"),
        ("/api/memory/funnel/{lanlan_name}", "GET"),
        ("/prompt-locale/{lanlan_name}", "GET"),
        ("/last_conversation_gap/{lanlan_name}", "GET"),
        # Rendering read; refreshing suppress cooldown is best-effort and already short-circuits
        # characters absent from config, not worth a 409 during publishing.
        ("/get_settings/{lanlan_name}", "GET"),
        # Session-opening read. All three callers (lifecycle session start, hot switch,
        # proactive chat) turn non-2xx into ConnectionError and fail startup; its minor locale
        # persistence already has durable outbox retries. A deferrable write is not worth a visible
        # hard session-start failure. Include in the JSON-side-write follow-up.
        ("/new_dialog/{lanlan_name}", "GET"),
        # Cold-start control: only marks in-memory summary preemption for the character; writes
        # nothing and must not fail a session start while the character is being published.
        ("/preempt_summary/{lanlan_name}", "POST"),
        # Cancels tasks without writing character files, particularly needed during deletion.
        ("/cancel_correction/{lanlan_name}", "POST"),
        # It establishes the fence itself and cannot be blocked by its own fence.
        ("/release_character/{lanlan_name}", "POST"),
        # Memory Browser read-only analytics & diagnostic endpoints: never write character files.
        ("/internal/memory/browser/overview/{lanlan_name}", "GET"),
        ("/internal/memory/browser/search/{lanlan_name}", "POST"),
        ("/internal/memory/browser/star_map/{lanlan_name}", "GET"),
        ("/internal/memory/browser/lineage/{lanlan_name}", "GET"),
        ("/internal/memory/browser/related/{lanlan_name}", "POST"),
        ("/internal/memory/browser/snapshots/{lanlan_name}", "GET"),
        ("/internal/memory/browser/export/{lanlan_name}", "GET"),
        ("/internal/memory/browser/lineage_graph/{lanlan_name}", "GET"),
        ("/internal/memory/browser/deep_conflicts/{lanlan_name}", "POST"),
    }
    probe_name = "围栏探针角色"
    fenced: set[tuple[str, str]] = set()
    unfenced: set[tuple[str, str]] = set()
    for route in iter_routes(runtime.app.routes):
        path = getattr(route, "path", "")
        if "{lanlan_name}" not in path:
            continue
        probe_path = path.replace("{lanlan_name}", probe_name)
        for method in getattr(route, "methods", None) or set():
            if method in {"HEAD", "OPTIONS"}:
                continue
            name = runtime._character_write_name_from_path(probe_path, method)
            (fenced if name == probe_name else unfenced).add((path, method))

    assert unfenced == unfenced_by_design
    assert ("/internal/memory/{lanlan_name}/persona", "GET") in fenced
    assert ("/cache/{lanlan_name}", "POST") in fenced
    assert ("/record_surfaced/{lanlan_name}", "POST") in fenced
    assert ("/prompt-locale/{lanlan_name}", "PUT") in fenced
    assert ("/internal/memory/{lanlan_name}/theater/forget", "POST") in fenced
    assert ("/internal/memory/{lanlan_name}/theater/retract", "POST") in fenced
    assert ("/internal/memory/browser/imprint_note/{lanlan_name}", "POST") in fenced
    assert ("/internal/memory/browser/star_map/label_clusters/{lanlan_name}", "POST") in fenced
    assert ("/internal/memory/browser/snapshots/create/{lanlan_name}", "POST") in fenced
    assert ("/internal/memory/browser/snapshots/restore/{lanlan_name}", "POST") in fenced


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reflect_auto_promote_task_joins_the_per_character_registry():
    """auto_promote runs 30-90s past the request, so release must drain it."""
    from app import memory_server
    from app.memory_server import routes as routes_module

    name = "反思提升登记角色"
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)
    started = asyncio.Event()

    async def _slow_auto_promote(_name):
        started.set()
        await asyncio.sleep(30)

    with patch.object(routes_module, "_safe_auto_promote", _slow_auto_promote), patch.object(
        routes_module.locale_state,
        "run_with_character_prompt_locale",
        AsyncMock(return_value=None),
    ):
        await routes_module.api_reflect(name)
        await asyncio.wait_for(started.wait(), timeout=1)

        assert len(
            memory_server.post_turn._character_post_turn_tasks.get(name, ())
        ) == 1
        cancelled = await memory_server.post_turn.cancel_character_post_turn_tasks(
            name
        )

    assert cancelled == 1
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_deferred_new_dialog_locale_retry_joins_the_registry():
    """The deferred locale retry outlives the request; release must drain it."""
    import contextlib

    from app import memory_server
    from app.memory_server import routes as routes_module

    name = "延迟locale重试角色"
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)
    started = asyncio.Event()

    async def _slow_retry(*_args, **_kwargs):
        started.set()
        await asyncio.sleep(30)

    async def _defer_locale_write(*_args, **_kwargs):
        raise routes_module.MaintenanceModeError("cloud snapshot in progress")

    fake_outbox = MagicMock()
    fake_outbox.aappend_pending = AsyncMock(return_value="op-1")
    fake_config = MagicMock()
    fake_config.aload_characters = AsyncMock(return_value={"猫娘": {name: {}}})

    cancelled = 0
    try:
        with patch.object(
            routes_module, "_write_new_dialog_locale", _defer_locale_write,
        ), patch.object(
            routes_module, "_run_durable_new_dialog_locale_retry", _slow_retry,
        ), patch.object(
            routes_module, "_promote_new_dialog_locale_generation", MagicMock(),
        ), patch.object(
            routes_module.locale_state,
            "rebase_character_prompt_locale_order",
            MagicMock(return_value=1),
        ), patch.object(
            memory_server.runtime, "outbox", fake_outbox,
        ), patch.object(
            memory_server.runtime, "_config_manager", fake_config,
        ):
            # The endpoint's later half needs all memory components; here only verify delayed-retry registration,
            # which occurs solely in this exception branch, making the registry-size-one assertion substantive.
            with contextlib.suppress(Exception):
                await routes_module._new_dialog(name, "zh-TW", None)
            await asyncio.wait_for(started.wait(), timeout=1)

            assert len(
                memory_server.post_turn._character_post_turn_tasks.get(name, ())
            ) == 1
            cancelled = await memory_server.post_turn.cancel_character_post_turn_tasks(
                name
            )
    finally:
        memory_server.post_turn._character_post_turn_tasks.pop(name, None)

    assert cancelled == 1


@pytest.mark.unit
def test_every_memory_server_background_spawn_is_drainable():
    """Per-character background work must be drainable by a character release.

    Every ``_spawn_background_task(...)`` call either goes through the
    per-character post-turn registry, or is listed here together with the
    registry (or the reason) that already covers it. Adding a new spawn forces
    that decision instead of silently escaping the release drain.
    """
    import ast
    from pathlib import Path

    import app.memory_server as memory_server_package

    covered_elsewhere = {
        # Process-lifetime loops + embedding bootstrap belong to no character;
        # release must not and cannot cancel them.
        ("runtime.py", "ensure_memory_server_runtime_initialized"),
        # Register by character in compress_backup_tasks for cancel_character_derived_tasks to drain.
        ("review.py", "_on_compress_done"),
        # Weekly introspection: registered by character in review.introspection_tasks,
        # drained the same way (test_character_release_cancels_a_running_introspection).
        ("refine_loops.py", "_run_introspection_tick"),
        # Periodic persona/reflection/scoped refine runs: registered by character in
        # their respective refine task registries, drained by cancel_character_derived_tasks.
        ("refine_loops.py", "_run_tracked_refine_character"),
        # Daily pinned-section check: registered by character in
        # review.pinned_review_tasks, drained the same way
        # (test_a_release_cancels_a_check_waiting_on_the_model).
        ("evidence_loops.py", "_review_pinned_facts"),
    }

    def _callee_name(node):
        func = getattr(node, "func", None)
        return getattr(func, "attr", None) or getattr(func, "id", None)

    tracked: set[tuple[str, str]] = set()
    untracked: set[tuple[str, str]] = set()
    durable_callers: set[tuple[str, str]] = set()
    for source_path in sorted(Path(memory_server_package.__file__).parent.glob("*.py")):
        tree = ast.parse(source_path.read_text(encoding="utf-8"))
        parents: dict[ast.AST, ast.AST] = {}
        enclosing: dict[ast.AST, str] = {}

        def _walk(node, function_name):
            for child in ast.iter_child_nodes(node):
                parents[child] = node
                enclosing[child] = function_name
                _walk(
                    child,
                    child.name
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    else function_name,
                )

        _walk(tree, "<module>")
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            key = (source_path.name, enclosing.get(node, "<module>"))
            if _callee_name(node) == "_spawn_outbox_op":
                durable_callers.add(key)
            if _callee_name(node) != "_spawn_background_task":
                continue
            parent = parents.get(node)
            if isinstance(parent, ast.Call) and _callee_name(parent) == (
                "_track_character_post_turn_task"
            ):
                tracked.add(key)
            else:
                untracked.add(key)

    assert untracked == covered_elsewhere
    assert ("routes.py", "api_reflect") in tracked
    assert ("outbox_infra.py", "_spawn_outbox_op") in tracked
    assert ("outbox_infra.py", "_schedule_resumed_outbox_replay") in tracked
    assert durable_callers == {
        ("routes.py", "_defer_new_dialog_locale"),
        ("outbox_infra.py", "_enqueue_outbox_op"),
        ("outbox_infra.py", "_replay_pending_outbox_for"),
    }
    assert ("routes.py", "_start_cache_repair") in tracked


@pytest.mark.unit
@pytest.mark.asyncio
async def test_background_tasks_never_inherit_the_admission_lease():
    """A detached task outlives the request, so release cannot drain it."""
    from app import memory_server

    name = "后台不继承租约角色"
    memory_server.review._publication_held_derived_task_names.discard(name)
    observed: dict[str, object] = {}
    done = asyncio.Event()

    async def _detached():
        observed["lease"] = name in (
            memory_server.runtime._admitted_character_context.get()
        )
        done.set()

    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    task = None
    try:
        assert name in memory_server.runtime._admitted_character_context.get()
        task = memory_server.runtime._spawn_background_task(_detached())
        await asyncio.wait_for(done.wait(), timeout=1)
    finally:
        memory_server.runtime._end_character_request(name, context_token)
        await _cleanup_task(task)

    assert observed["lease"] is False


@pytest.mark.unit
def test_dispose_engine_keeps_bookkeeping_when_disposal_fails(tmp_path):
    """A failed disposal must stay retryable, not vanish from this generation."""
    from memory.timeindex import TimeIndexedMemory

    name = "释放失败可重试角色"
    db_path = tmp_path / "time_indexed.db"
    engine = MagicMock()
    engine.dispose.side_effect = OSError("busy")
    manager = TimeIndexedMemory(recent_history_manager=None)
    manager.engines[name] = engine
    manager.db_paths[name] = str(db_path)
    manager._engine_readonly_flags[name] = False
    manager._writable_bootstrapped.add(name)

    with pytest.raises(OSError):
        manager.dispose_engine(name, retain_on_failure=True)

    assert manager.engines[name] is engine
    assert manager.db_paths[name] == str(db_path)

    engine.dispose.side_effect = None
    assert manager.dispose_engine(name, retain_on_failure=True) is True
    assert name not in manager.engines
    assert name not in manager.db_paths
    assert name not in manager._writable_bootstrapped


def _sqlite_cache_keys(manager, db_path):
    """The two connection strings ``dispose_engine`` cleans up for one character."""
    normalized, readonly_connection_string = manager._build_sqlite_connection_string(
        str(db_path), readonly=True,
    )
    writable_connection_string = f"sqlite:///{normalized.replace(chr(92), '/')}"
    return readonly_connection_string, writable_connection_string


@pytest.mark.unit
def test_dispose_engine_keeps_the_cached_pool_when_its_disposal_fails(tmp_path):
    """The cache entry is the only handle on that pool — never drop it unreleased."""
    from memory.timeindex import SQLChatMessageHistory, TimeIndexedMemory

    name = "缓存池释放失败角色"
    db_path = tmp_path / "time_indexed.db"
    manager = TimeIndexedMemory(recent_history_manager=None)
    manager.db_paths[name] = str(db_path)

    readonly_key, writable_key = _sqlite_cache_keys(manager, db_path)
    cached_engine = MagicMock()
    cached_engine.dispose.side_effect = OSError("cached pool busy")
    cache = SQLChatMessageHistory._engine_cache
    saved = {key: cache[key] for key in (readonly_key, writable_key) if key in cache}
    try:
        # Include only the writable key: release a given pool only once per invocation.
        cache[writable_key] = cached_engine

        with pytest.raises(OSError):
            manager.dispose_engine(name, retain_on_failure=True)

        assert cached_engine.dispose.call_count == 1
        # Cache entries must remain, or retries cannot reach this pool again.
        assert cache.get(writable_key) is cached_engine
        assert manager.db_paths[name] == str(db_path)

        cached_engine.dispose.side_effect = None
        assert manager.dispose_engine(name, retain_on_failure=True) is True
        assert cached_engine.dispose.call_count == 2
        assert writable_key not in cache
        assert name not in manager.db_paths
    finally:
        for key in (readonly_key, writable_key):
            cache.pop(key, None)
        cache.update(saved)


@pytest.mark.unit
def test_dispose_engine_keeps_the_cache_entry_when_the_primary_engine_fails(tmp_path):
    """The cached entry can BE the manager's engine; a failed one must not be dropped."""
    from memory.timeindex import SQLChatMessageHistory, TimeIndexedMemory

    name = "主引擎释放失败角色"
    db_path = tmp_path / "time_indexed.db"
    engine = MagicMock()
    engine.dispose.side_effect = OSError("primary pool busy")
    manager = TimeIndexedMemory(recent_history_manager=None)
    manager.engines[name] = engine
    manager.db_paths[name] = str(db_path)

    readonly_key, writable_key = _sqlite_cache_keys(manager, db_path)
    cache = SQLChatMessageHistory._engine_cache
    saved = {key: cache[key] for key in (readonly_key, writable_key) if key in cache}
    try:
        cache[readonly_key] = engine

        with pytest.raises(OSError):
            manager.dispose_engine(name, retain_on_failure=True)

        # Dispose each object only once per invocation, retaining cache entries after failure.
        assert engine.dispose.call_count == 1
        assert cache.get(readonly_key) is engine
        assert manager.engines[name] is engine

        engine.dispose.side_effect = None
        assert manager.dispose_engine(name, retain_on_failure=True) is True
        assert engine.dispose.call_count == 2
        assert readonly_key not in cache
        assert name not in manager.engines
        assert name not in manager.db_paths
    finally:
        for key in (readonly_key, writable_key):
            cache.pop(key, None)
        cache.update(saved)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_startup_replay_tasks_join_the_per_character_registry(tmp_path):
    """A long outbox replay must be drainable by a rename/delete that lands on it."""
    from app import memory_server
    from app.memory_server import outbox_infra

    name = "补跑登记角色"
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)
    started = asyncio.Event()

    async def _fake_run_outbox_op(_name, _op, _semaphore=None):
        started.set()
        await asyncio.sleep(30)

    fake_config = MagicMock()
    fake_config.aload_characters = AsyncMock(return_value={"猫娘": {name: {}}})
    fake_config.memory_dir = str(tmp_path)
    fake_outbox = MagicMock()
    fake_outbox.apending_ops = AsyncMock(
        return_value=[{"op_id": "op-1", "type": "extract_facts"}]
    )

    spawned = []
    try:
        with patch.object(memory_server.runtime, "_config_manager", fake_config), patch.object(
            memory_server.runtime, "outbox", fake_outbox,
        ), patch.object(
            outbox_infra, "_run_outbox_op", _fake_run_outbox_op,
        ):
            spawned = await outbox_infra._replay_pending_outbox()
            await asyncio.wait_for(started.wait(), timeout=1)

            assert len(spawned) == 1
            assert len(
                memory_server.post_turn._character_post_turn_tasks.get(name, ())
            ) == 1
            cancelled = await memory_server.post_turn.cancel_character_post_turn_tasks(
                name
            )
            assert cancelled == 1
    finally:
        for task in spawned:
            await _cleanup_task(task)
        memory_server.post_turn._character_post_turn_tasks.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publication_guard_releases_the_slot_when_the_endpoint_raises():
    """A leaked slot would make every later release for this character time out."""
    from app import memory_server

    name = "端点抛错角色"
    memory_server.review._publication_held_derived_task_names.discard(name)
    boom = AsyncMock(side_effect=RuntimeError("endpoint exploded"))

    with pytest.raises(RuntimeError):
        await memory_server.runtime.character_publication_guard(
            _memory_server_request(f"/cache/{name}"),
            boom,
        )

    assert memory_server.runtime._active_character_requests.get(name, 0) == 0
    assert name not in memory_server.runtime._admitted_character_context.get()
    # Clean ledger -> subsequent release drains immediately.
    assert await memory_server.runtime._wait_for_character_requests(name, 0.05) is True


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_gives_up_when_the_settle_lock_is_held_too_long():
    """/new_dialog holds the settle lock and is deliberately unfenced.

    Blocking on it without a bound would keep this handler running past the
    caller's timeout, and the caller reports the delete as refused.
    """
    from app import memory_server

    name = "结算锁被占角色"
    claim_token = "settle-lock-timeout-claim"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    settle_lock = memory_server.runtime._get_settle_lock(name)
    await settle_lock.acquire()
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ), patch.object(
            memory_server.runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.05,
        ):
            result = await asyncio.wait_for(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=True,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                ),
                timeout=2,
            )
    finally:
        settle_lock.release()

    assert result.status_code == 503
    fake_time_manager.dispose_engine.assert_not_called()
    # Declare returned; main-process compensation allows new writes to enter again.
    assert memory_server.runtime._is_character_publication_admitted(name)
    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_without_a_hold_keeps_post_turn_work_alive():
    """Cloudsave / unsubscribe leave the character alive and take no hold.

    Cancelling its background work there buys nothing (nothing stops the next
    one from spawning) and can cut an outbox op short before its done marker.
    """
    from app import memory_server

    name = "无围栏保留后台角色"
    claim_token = "no-hold-keeps-tasks-claim"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)
    post_turn_task = asyncio.create_task(asyncio.sleep(30))
    memory_server.post_turn._track_character_post_turn_task(name, post_turn_task)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ):
            result = await asyncio.wait_for(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=False,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                ),
                timeout=2,
            )

        assert result["status"] == "success"
        assert not post_turn_task.done()
    finally:
        await _cleanup_task(post_turn_task)
        memory_server.post_turn._character_post_turn_tasks.pop(name, None)
        await memory_server.review.release_character_derived_task_admission_claim(
            name, claim_token,
        )
        memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
def test_engine_repair_branch_self_heals_after_a_failed_disposal(tmp_path):
    """The db_path-drift branch disposes and falls through to the rebuild.

    Pinning the bookkeeping there would trap the character on the same failing
    branch forever, so only the release path may retain it.
    """
    from memory.timeindex import TimeIndexedMemory

    name = "漂移自愈角色"
    stale_engine = MagicMock()
    stale_engine.dispose.side_effect = OSError("busy")
    manager = TimeIndexedMemory(recent_history_manager=None)
    manager.engines[name] = stale_engine
    manager.db_paths[name] = str(tmp_path / "stale" / "time_indexed.db")
    manager._engine_readonly_flags[name] = False
    expected = str(tmp_path / "fresh" / "time_indexed.db")

    with patch.object(
        manager, "_resolve_expected_db_path", return_value=expected,
    ), patch.object(manager, "_assert_timeindex_writable", MagicMock()):
        with pytest.raises(OSError):
            manager._ensure_engine_exists(name)

        # Clear all bookkeeping so the next call reaches reconstruction rather than the same dispose again.
        assert name not in manager.engines
        assert name not in manager.db_paths
        # This scenario fails the manager's own engine with no corresponding cache entry,
        # so retain no ledger entry (it cannot reach it anyway). For an actual failed cached pool, see
        # test_release_reaches_a_failed_pool_after_a_path_drift_rebuild。
        assert name not in manager._undisposed_pools

        created = MagicMock()
        with patch.object(
            manager, "_create_engine_for", create=True, return_value=created,
        ):
            # Reconstruction details vary by version; assert only that the same dispose error no longer repeats.
            try:
                manager._ensure_engine_exists(name, expected)
            except OSError as exc:  # pragma: no cover - Triggered only on regression.
                pytest.fail(f"repair branch did not self-heal: {exc}")
            except Exception:
                pass
    assert stale_engine.dispose.call_count == 1


@pytest.mark.unit
def test_release_reaches_a_failed_pool_after_a_path_drift_rebuild(tmp_path):
    """A rebuild overwrites db_path, so reachability cannot depend on it.

    Sequence: repair-mode disposal fails on the old path's pool → the drift
    rebuild replaces ``db_paths`` with the new path → a later release must still
    dispose the old pool, or it keeps the file locked until the process exits.
    """
    from memory.timeindex import SQLChatMessageHistory, TimeIndexedMemory

    name = "漂移后仍可达角色"
    old_db_path = tmp_path / "old" / "time_indexed.db"
    new_db_path = tmp_path / "new" / "time_indexed.db"
    manager = TimeIndexedMemory(recent_history_manager=None)
    manager.engines[name] = MagicMock()
    manager.db_paths[name] = str(old_db_path)

    old_readonly, old_writable = _sqlite_cache_keys(manager, old_db_path)
    new_readonly, new_writable = _sqlite_cache_keys(manager, new_db_path)
    stuck_pool = MagicMock()
    stuck_pool.dispose.side_effect = OSError("old pool busy")
    cache = SQLChatMessageHistory._engine_cache
    touched = {old_readonly, old_writable, new_readonly, new_writable}
    saved = {key: cache[key] for key in touched if key in cache}
    try:
        cache[old_writable] = stuck_pool

        with pytest.raises(OSError):
            manager.dispose_engine(name)
        assert old_writable in manager._undisposed_pools[name]

        # Rebuild after path drift: db_path changed, so the old path can no longer be derived.
        manager.db_paths[name] = str(new_db_path)
        manager.engines[name] = MagicMock()
        stuck_pool.dispose.side_effect = None

        assert manager.dispose_engine(name, retain_on_failure=True) is True
        assert stuck_pool.dispose.call_count == 2
        assert old_writable not in cache
        assert name not in manager._undisposed_pools
    finally:
        for key in touched:
            cache.pop(key, None)
        cache.update(saved)


@pytest.mark.unit
def test_release_drain_budget_stays_under_the_tightest_caller_timeout():
    """A caller that gives up first starts deleting files while the drain runs."""
    import inspect

    from app import memory_server
    from main_routers.workshop_router import unsubscribe

    parameters = inspect.signature(
        unsubscribe._release_workshop_character_handles
    ).parameters
    drain_budget = memory_server.runtime._CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS
    assert drain_budget < parameters["per_call_timeout"].default
    assert drain_budget < parameters["overall_timeout"].default


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_cancels_tracked_post_turn_task():
    from app import memory_server

    name = "待取消后台角色"
    task = asyncio.create_task(asyncio.sleep(30))
    memory_server.post_turn._track_character_post_turn_task(name, task)

    cancelled = await memory_server.post_turn.cancel_character_post_turn_tasks(name)

    assert cancelled == 1
    assert task.cancelled()
    assert name not in memory_server.post_turn._character_post_turn_tasks


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_cancels_post_turn_tasks_before_draining_requests():
    """Post-turn work holds no admission lease, so it must die before the drain."""
    from app import memory_server

    name = "排空前取消后台角色"
    claim_token = "cancel-before-drain-claim"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    post_turn_task = asyncio.create_task(asyncio.sleep(30))
    memory_server.post_turn._track_character_post_turn_task(name, post_turn_task)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    release_task = None
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ):
            release_task = asyncio.create_task(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=True,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                )
            )

            async def _wait_for_post_turn_cancel():
                while not post_turn_task.cancelled():
                    await asyncio.sleep(0)

            await asyncio.wait_for(_wait_for_post_turn_cancel(), timeout=1)
            # Background tasks are dead, but foreground writes still run and the engine is unreleased.
            assert memory_server.runtime._active_character_requests.get(name) == 1
            fake_time_manager.dispose_engine.assert_not_called()

            memory_server.runtime._end_character_request(name, context_token)
            context_token = None
            result = await asyncio.wait_for(release_task, timeout=2)
            release_task = None

        assert result["status"] == "success"
        fake_time_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    finally:
        if context_token is not None:
            memory_server.runtime._end_character_request(name, context_token)
        await _cleanup_task(release_task)
        await _cleanup_task(post_turn_task)
        await memory_server.review.release_character_derived_task_admission_claim(
            name, claim_token,
        )
        memory_server.review._retired_derived_task_names.discard(name)
        memory_server.review._publication_held_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_gives_up_instead_of_disposing_after_the_caller_timeout():
    """An undrainable write must fail the release, not dispose behind the caller."""
    from app import memory_server

    name = "排空超时角色"
    claim_token = "drain-timeout-claim"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ), patch.object(
            memory_server.runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.05,
        ):
            result = await asyncio.wait_for(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=True,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                ),
                timeout=2,
            )
    finally:
        memory_server.runtime._end_character_request(name, context_token)

    assert result.status_code == 503
    fake_time_manager.dispose_engine.assert_not_called()
    # Declare returned: after main-process compensation, new writes must enter again.
    assert not memory_server.review.is_character_derived_task_claim_active(
        name, claim_token,
    )
    assert memory_server.runtime._is_character_publication_admitted(name)
    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_without_a_publication_hold_never_waits_for_new_writes():
    """Cloudsave / unsubscribe take no hold, so nothing stops new admissions.

    Draining there would just burn the whole budget and report failure while the
    caller goes on deleting storage — worse than releasing the handles at once.
    """
    from app import memory_server

    name = "无围栏释放角色"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    # An in-flight write that never ends: actual draining must time out.
    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ), patch.object(
            memory_server.runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.05,
        ):
            result = await asyncio.wait_for(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=False,
                    derived_task_claim_token="no-hold-claim",
                    derived_task_claim_generation=0,
                ),
                timeout=2,
            )
    finally:
        memory_server.runtime._end_character_request(name, context_token)

    assert result["status"] == "success"
    fake_time_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    memory_server.review._retired_derived_task_names.discard(name)
    await memory_server.review.release_character_derived_task_admission_claim(
        name, "no-hold-claim",
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_skips_dispose_when_claim_withdrawn_while_draining():
    """The caller's timeout compensation wins; a late dispose must not race it."""
    from app import memory_server

    name = "补偿撤回角色"
    claim_token = "withdrawn-while-draining-claim"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.return_value = True

    context_token = memory_server.runtime._begin_character_request(name)
    assert context_token is not None
    release_task = None
    try:
        with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
            memory_server.runtime, "_deferred_time_managers", [],
        ):
            release_task = asyncio.create_task(
                memory_server.runtime.release_character_resources(
                    name,
                    hold_derived_task_admission=True,
                    derived_task_claim_token=claim_token,
                    derived_task_claim_generation=0,
                )
            )

            async def _wait_for_hold():
                while not memory_server.review.is_character_publication_held(name):
                    await asyncio.sleep(0)

            await asyncio.wait_for(_wait_for_hold(), timeout=1)
            # Compensation after main-process 5s timeout: retract the declaration and reopen admission.
            await memory_server.review.release_character_derived_task_admission_claim(
                name, claim_token,
            )
            memory_server.runtime._end_character_request(name, context_token)
            context_token = None
            result = await asyncio.wait_for(release_task, timeout=2)
            release_task = None

        assert result.status_code == 409
        assert json.loads(result.body)["status"] == "cancelled"
        fake_time_manager.dispose_engine.assert_not_called()
    finally:
        if context_token is not None:
            memory_server.runtime._end_character_request(name, context_token)
        await _cleanup_task(release_task)
        memory_server.review._retired_derived_task_names.discard(name)
        memory_server.review._publication_held_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_negative_keyword_hook_task_is_tracked_as_post_turn_work():
    """The nested hook task must be cancellable through the per-character registry."""
    from app import memory_server
    from app.memory_server import post_turn as post_turn_module

    name = "负面关键词后台角色"
    memory_server.post_turn._character_post_turn_tasks.pop(name, None)
    hook_started = asyncio.Event()

    async def _hook(*_args, **_kwargs):
        hook_started.set()
        await asyncio.sleep(30)

    fake_reflection = MagicMock()
    fake_reflection.arecord_mentions = AsyncMock(return_value=None)
    fake_reflection.aload_surfaced = AsyncMock(return_value=[])
    fake_persona = MagicMock()
    fake_persona.arecord_mentions = AsyncMock(return_value=None)

    with patch.object(
        post_turn_module.gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True),
    ), patch.object(
        post_turn_module.signal_extraction, "_signal_check_record_turn", MagicMock(),
    ), patch.object(
        post_turn_module.signal_extraction,
        "_amaybe_trigger_negative_keyword_hook",
        MagicMock(side_effect=_hook),
    ), patch.object(
        post_turn_module.runtime, "reflection_engine", fake_reflection,
    ), patch.object(
        post_turn_module.runtime, "persona_manager", fake_persona,
    ), patch.object(
        post_turn_module, "_resolve_corrections_with_subject_locale", AsyncMock(return_value=0),
    ):
        await post_turn_module._run_post_turn_signals(
            [HumanMessage(content="你好喵")], name,
        )
        await asyncio.wait_for(hook_started.wait(), timeout=1)

        assert len(memory_server.post_turn._character_post_turn_tasks.get(name, ())) == 1
        cancelled = await memory_server.post_turn.cancel_character_post_turn_tasks(name)

    assert cancelled == 1
    assert name not in memory_server.post_turn._character_post_turn_tasks


@pytest.mark.unit
def test_cross_generation_release_closes_real_sqlite_pool(tmp_path):
    """The deferred generation must stop holding the database file on Windows."""
    from sqlalchemy import create_engine, text

    from app import memory_server
    from memory.timeindex import TimeIndexedMemory

    name = "真实连接池角色"
    db_path = tmp_path / "time_indexed.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE probe (id INTEGER PRIMARY KEY)"))

    current_manager = TimeIndexedMemory(recent_history_manager=None)
    old_manager = TimeIndexedMemory(recent_history_manager=None)
    old_manager.engines[name] = engine
    old_manager.db_paths[name] = str(db_path)
    deferred = [old_manager]

    with patch.object(memory_server.runtime, "time_manager", current_manager), patch.object(
        memory_server.runtime, "_deferred_time_managers", deferred,
    ):
        scanned_count, released_count = (
            memory_server.runtime._dispose_character_engines_across_generations(name)
        )

        assert memory_server.runtime._deferred_time_managers == deferred

    assert scanned_count == 2
    assert released_count == 1
    assert name not in old_manager.engines
    assert name not in old_manager.db_paths
    db_path.unlink()
    assert not db_path.exists()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_failure_restores_derived_task_admission():
    """A failed resource release must not permanently retire an active name."""
    from app import memory_server

    name = "释放失败角色"
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.review._publication_held_derived_task_names.discard(name)
    fake_time_manager = MagicMock()
    fake_time_manager.dispose_engine.side_effect = OSError("busy")
    deferred_manager = MagicMock()
    deferred_manager.dispose_engine.return_value = True

    with patch.object(memory_server.runtime, "time_manager", fake_time_manager), patch.object(
        memory_server.runtime, "_deferred_time_managers", [deferred_manager],
    ):
        result = await memory_server.runtime.release_character_resources(
            name,
            hold_derived_task_admission=True,
            derived_task_claim_token="failure-claim",
            derived_task_claim_generation=0,
        )

    assert result.status_code == 500
    deferred_manager.dispose_engine.assert_called_once_with(name, retain_on_failure=True)
    assert name not in memory_server.review._retired_derived_task_names
    assert name not in memory_server.review._publication_held_derived_task_names


@pytest.mark.unit
@pytest.mark.asyncio
async def test_release_blocks_review_respawn_until_published_identity_reload():
    from app import memory_server

    name = "改名发布窗口角色"
    fake_mgr = MagicMock()
    fake_mgr.aget_recent_history = AsyncMock(return_value=([], ("path", 0)))

    await memory_server.review.cancel_character_derived_tasks(name)
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
        memory_server.gates, "_ais_review_enabled", AsyncMock(return_value=True),
    ):
        await memory_server.review.maybe_spawn_review(name)
        fake_mgr.aget_recent_history.assert_not_awaited()

        await memory_server.review.reconcile_character_derived_task_admission({name})
        await memory_server.review.maybe_spawn_review(name)
        fake_mgr.aget_recent_history.assert_awaited_once_with(
            name, include_admission=True,
        )

    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publication_hold_survives_unrelated_reload_until_explicit_resume():
    """An unrelated reload must not reopen a lifecycle-held identity."""
    from app import memory_server

    name = "改名发布窗口显式提交"
    fake_mgr = MagicMock()
    fake_mgr.aget_recent_history = AsyncMock(return_value=([], ("path", 0)))

    await memory_server.review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
    )
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), patch.object(
        memory_server.gates, "_ais_review_enabled", AsyncMock(return_value=True),
    ):
        await memory_server.review.reconcile_character_derived_task_admission({name})
        await memory_server.review.maybe_spawn_review(name)
        fake_mgr.aget_recent_history.assert_not_awaited()

        await memory_server.review.reconcile_character_derived_task_admission(
            {name},
            resume_names={name},
        )
        await memory_server.review.maybe_spawn_review(name)
        fake_mgr.aget_recent_history.assert_awaited_once_with(
            name, include_admission=True,
        )

    memory_server.review._publication_held_derived_task_names.discard(name)
    memory_server.review._retired_derived_task_names.discard(name)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_releasing_one_admission_claim_preserves_concurrent_publication_hold():
    """An abort may release only its own claim for a shared character name."""
    from app import memory_server

    name = "并发准入持有角色"
    await memory_server.review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
        claim_token="rename-claim",
    )
    await memory_server.review.cancel_character_derived_tasks(
        name,
        claim_token="cloud-claim",
    )

    await memory_server.review.release_character_derived_task_admission_claim(
        name,
        "cloud-claim",
    )

    assert name in memory_server.review._retired_derived_task_names
    assert name in memory_server.review._publication_held_derived_task_names
    assert memory_server.review._derived_task_admission_claims[name] == {
        "rename-claim": (True, 0),
    }

    await memory_server.review.release_character_derived_task_admission_claim(
        name,
        "rename-claim",
    )
    assert name not in memory_server.review._retired_derived_task_names
    assert name not in memory_server.review._publication_held_derived_task_names
    assert name not in memory_server.review._derived_task_admission_claims


@pytest.mark.unit
@pytest.mark.asyncio
async def test_publication_resume_preserves_same_generation_claim():
    """Publishing an identity may clear old claims, never a later new-identity claim."""
    from app import memory_server

    name = "发布后并发准入角色"
    await memory_server.review.cancel_character_derived_tasks(
        name,
        hold_until_publication=True,
        claim_token="old-generation",
        claim_generation=11,
    )
    await memory_server.review.cancel_character_derived_tasks(
        name,
        claim_token="new-generation",
        claim_generation=12,
    )

    await memory_server.review.resume_character_derived_task_admission(
        name,
        published_generation=12,
    )

    assert memory_server.review._derived_task_admission_claims[name] == {
        "new-generation": (False, 12),
    }
    assert name in memory_server.review._retired_derived_task_names
    await memory_server.review.release_character_derived_task_admission_claim(
        name,
        "new-generation",
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_released_token_tombstone_aborts_late_release_registration():
    """A compensation arriving first must make a late release endpoint a no-op."""
    from app import memory_server

    name = "乱序释放角色"
    token = "withdrawn-before-register"
    await memory_server.review.release_character_derived_task_admission_claim(
        name,
        token,
    )
    fake_time_manager = MagicMock()

    with patch.object(memory_server.runtime, "time_manager", fake_time_manager):
        result = await memory_server.runtime.release_character_resources(
            name,
            derived_task_claim_token=token,
            derived_task_claim_generation=0,
        )

    assert result.status_code == 409
    fake_time_manager.dispose_engine.assert_not_called()
    assert name not in memory_server.review._retired_derived_task_names


@pytest.mark.unit
@pytest.mark.asyncio
async def test_released_registered_token_rejects_every_replay():
    """Withdrawing a registered token must make later duplicate releases no-ops."""
    from app import memory_server

    name = "重复晚到释放角色"
    token = "registered-then-withdrawn"
    await memory_server.review.cancel_character_derived_tasks(
        name,
        claim_token=token,
        claim_generation=0,
    )
    await memory_server.review.release_character_derived_task_admission_claim(
        name,
        token,
    )
    fake_time_manager = MagicMock()

    with patch.object(memory_server.runtime, "time_manager", fake_time_manager):
        first = await memory_server.runtime.release_character_resources(
            name,
            derived_task_claim_token=token,
            derived_task_claim_generation=0,
        )
        second = await memory_server.runtime.release_character_resources(
            name,
            derived_task_claim_token=token,
            derived_task_claim_generation=0,
        )

    assert first.status_code == 409
    assert second.status_code == 409
    fake_time_manager.dispose_engine.assert_not_called()
    assert name not in memory_server.review._retired_derived_task_names


@pytest.mark.unit
@pytest.mark.asyncio
async def test_on_compress_done_failure_spawns_backup():
    from app import memory_server
    name = "测试角色C"
    snapshot = _history(6)
    memory_server.gates._maint_state.pop(name, None)
    memory_server.compress_backup_tasks.pop(name, None)

    async def _slow_compress(*a, **k):
        await asyncio.sleep(30)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _slow_compress

    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(name, snapshot, ok=False, detailed=False)
        task = memory_server.compress_backup_tasks.get(name)
        assert task is not None and not task.done()  # Background fallback started.
        await _cleanup_task(task)

    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_on_compress_done_success_cancels_backup():
    from app import memory_server
    name = "测试角色C"
    task = MagicMock()
    task.done.return_value = False
    memory_server.compress_backup_tasks[name] = task

    with patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(name, [], ok=True, detailed=False)

    task.cancel.assert_called_once()  # Main-path success cancels running background work.
    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_on_compress_done_in_flight_guard():
    from app import memory_server
    name = "测试角色C"
    memory_server.gates._maint_state.pop(name, None)

    existing = MagicMock()
    existing.done.return_value = False
    memory_server.compress_backup_tasks[name] = existing

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(return_value=None)
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(name, _history(6), ok=False, detailed=False)

    # Existing same-character background task -> do not duplicate; retain the original task.
    assert memory_server.compress_backup_tasks[name] is existing
    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_on_compress_done_deadletter_skips_spawn():
    from app import memory_server
    from memory.recent import build_review_fingerprint
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    name = "测试角色C"
    snapshot = _history(6)
    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_fail_fp": build_review_fingerprint(snapshot),
    }

    fake_mgr = MagicMock()
    fake_mgr.enforce_hard_cap = AsyncMock()
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(name, snapshot, ok=False, detailed=False)

    # Consecutive failures >=N with unchanged input -> dead-letter, no background restart; trimming still provides fallback.
    assert name not in memory_server.compress_backup_tasks
    fake_mgr.enforce_hard_cap.assert_awaited_once()
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_on_compress_done_deadletter_resets_when_input_changed():
    from app import memory_server
    from memory.recent import build_review_fingerprint
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    name = "测试角色C"
    memory_server.compress_backup_tasks.pop(name, None)
    # Backoff exhausted, but its fingerprint belongs to old input.
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_fail_fp": build_review_fingerprint(_history(4)),
    }
    new_snapshot = _history(8)  # Input changed.

    async def _slow_compress(*a, **k):
        await asyncio.sleep(30)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _slow_compress
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(name, new_snapshot, ok=False, detailed=False)
        # Changed input resets admission and starts background work.
        task = memory_server.compress_backup_tasks.get(name)
        assert task is not None
        await _cleanup_task(task)

    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_compress_callback_cannot_spawn_after_release_drains_registry():
    """Retirement during an awaited gate must win over fallback spawning."""
    from app import memory_server
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS

    name = "压缩回调退休竞态"
    snapshot = _history(6)
    gate_entered = asyncio.Event()
    release_gate = asyncio.Event()
    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_generation": None,
    }

    async def _blocked_gate(*args, **kwargs):
        gate_entered.set()
        await release_gate.wait()
        return "retry"

    spawn = MagicMock()
    with patch.object(
        memory_server.gates,
        "_amutate_maint_state",
        side_effect=_blocked_gate,
    ), patch.object(memory_server.runtime, "_spawn_background_task", spawn):
        callback = asyncio.create_task(
            memory_server._on_compress_done(
                name,
                snapshot,
                ok=False,
                detailed=False,
            )
        )
        await asyncio.wait_for(gate_entered.wait(), timeout=1)
        await memory_server.review.cancel_character_derived_tasks(
            name,
            hold_until_publication=True,
        )
        release_gate.set()
        await asyncio.wait_for(callback, timeout=1)

    spawn.assert_not_called()
    assert name not in memory_server.compress_backup_tasks
    memory_server.review._publication_held_derived_task_names.discard(name)
    memory_server.review._retired_derived_task_names.discard(name)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_backup_compress_failure_bumps_backoff():
    from app import memory_server
    from memory.recent import build_review_fingerprint
    name = "测试角色C"
    snapshot = _history(6)
    memory_server.gates._maint_state.pop(name, None)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(return_value=None)
    fake_mgr.enforce_hard_cap = AsyncMock()
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._run_backup_compress(name, snapshot, False)

    state = memory_server.gates._maint_state[name]
    assert state["compress_backup_fail_attempts"] == 1
    assert state["compress_backup_fail_fp"] == build_review_fingerprint(snapshot)
    fake_mgr.enforce_hard_cap.assert_awaited_once()  # Background compression also fails -> trimming fallback.
    memory_server.gates._maint_state.pop(name, None)


@pytest.fixture
def deferred_history(tmp_path, monkeypatch):
    from app.memory_server import gates, long_term_sync, review, runtime
    from memory import recent

    name = "Deferred"
    data = (None, None, None, None, {}, None, None, None, {name: str(tmp_path / "recent.json")})
    config = MagicMock()
    config.get_character_data.return_value = data
    config.aget_character_data = AsyncMock(return_value=data)
    monkeypatch.setattr(recent, "get_config_manager", lambda: config)
    monkeypatch.setattr(recent, "assert_cloudsave_writable", lambda *a, **kw: None)
    manager = recent.CompressedRecentHistoryManager(max_history_length=3, compress_threshold=4)
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime, "_settle_locks", {})
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(gates, "_maint_state", {})
    monkeypatch.setattr(gates, "_persist_maint_state_locked", MagicMock())
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    settle = partial(
        manager.update_history, lanlan_name=name, defer_summary=True,
        on_compress_done=partial(review._on_compress_done, deferred=True),
    )
    return name, manager, settle


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("backup", [False, True], ids=["foreground", "backup"])
@pytest.mark.parametrize("target", ["retained", "unconfirmed", "summarized"])
async def test_compression_resolves_pending_boundary_before_moving_tail(
    tmp_path, monkeypatch, deferred_history, backup, target,
):
    from memory.recent import RecentHistoryPendingError
    from utils import recent_file
    from utils.llm_client import messages_to_dict

    name, manager, _ = deferred_history
    monkeypatch.setattr(recent_file, "_PENDING", {})
    path = tmp_path / "recent.json"
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    history = _history(4)
    await manager.update_history(history, name, compress=False)
    with patch.object(recent_file, "write_recent_payload_unlocked", side_effect=OSError("busy")):
        with pytest.raises(RecentHistoryPendingError):
            await manager.update_history([], name, defer_summary=True, boundary_id="settled")
        await manager.update_history([HumanMessage("queued")], name, compress=False)

    # An independent append moves into the old row number when two rows become one memo.
    if target == "unconfirmed":
        history[-1] = AIMessage("edited")
    history.append(AIMessage("a3"))
    with recent_file.recent_file_access(path) as locked:
        recent_file.write_recent_payload_unlocked(locked, messages_to_dict(history))

    def merge():
        snapshot = history[:4] if target == "summarized" else history[:2]
        args = (path, name, snapshot, SystemMessage("memo"))
        if backup:
            return manager._merge_backup_memo_locked(*args)[0]
        return manager._splice_compressed_locked(*args)

    before = path.read_bytes()
    with patch.object(recent_file, "write_recent_payload_unlocked", side_effect=OSError("busy")):
        assert merge() == "failed"
    assert path.read_bytes() == before
    pending = recent_file.get_recent_pending(path)
    assert pending.disk_boundary_id == "settled" and pending.disk_boundary_anchor.startswith("row:")
    assert [m.content for m in pending] == ["queued"]

    assert merge() == "merged"
    disk = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
    expected = [("memo", None)]
    if target != "summarized":
        expected.extend([("u2", None), (history[3].content, "settled" if target == "retained" else None)])
    expected.append(("a3", None))
    assert [(m.content, m.metadata.get(key)) for m in disk] == expected
    pending = recent_file.get_recent_pending(path)
    unresolved = "settled" if target == "unconfirmed" else None
    assert pending.disk_boundary_id == unresolved
    assert pending.disk_boundary_anchor is None
    assert [m.content for m in pending] == ["queued"]
    assert [(m.content, m.metadata.get(key)) for m in manager.user_histories[name]] == [*expected, ("queued", None)]
    await manager.update_history([], name, compress=False)
    saved = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
    assert [(m.content, m.metadata.get(key)) for m in saved] == [*expected, ("queued", None)]
    remaining = recent_file.get_recent_pending(path)
    assert not remaining and remaining.disk_boundary_id == unresolved


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("work", ["queued", "active", "covered", "moot"])
async def test_foreground_splice_preserves_uncovered_settlement(
    tmp_path, monkeypatch, deferred_history, work,
):
    from app.memory_server import review, runtime
    from utils.language_utils import get_global_language_full, language_context
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    name, manager, settle = deferred_history
    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1)
    primary_started, finish_primary = asyncio.Event(), asyncio.Event()
    backup_started, finish_backup = asyncio.Event(), asyncio.Event()
    calls = []

    async def compress(messages, _, detailed):
        calls.append(([m.content for m in messages], detailed, get_global_language_full()))
        if len(calls) == 1:
            primary_started.set()
            await finish_primary.wait()
            return SystemMessage("primary"), "primary"
        if len(calls) == 2:
            backup_started.set()
            await finish_backup.wait()
            if work == "active":
                # The obsolete request and its replacement have the same tail fingerprint.
                return None
        return SystemMessage("follow-up"), "follow-up"

    manager.compress_history = compress
    capsule = SystemMessage("episode", metadata={
        "source": "theater_numeric_v2", "memory_tier": "episode_summary",
        "story_id": "story", "session_id": "episode",
    })
    initial = _history(6)
    initial.insert(1, capsule)
    primary = asyncio.create_task(manager.update_history(
        initial, name, on_compress_done=review._on_compress_done,
    ))
    worker = None
    try:
        await asyncio.wait_for(primary_started.wait(), 2)
        if work == "moot":
            assert await manager.merge_backup_memo(
                name, initial[:5], SystemMessage("winner"), preserved_messages=[capsule],
            ) == "merged"
        if work in {"queued", "covered"}:
            await settle([])
            await asyncio.wait_for(backup_started.wait(), 2)
        with language_context("zh-TW"):
            await settle([] if work == "covered" else _history(10)[6:], detailed=True, boundary_id="last")
        worker = review.compress_backup_tasks[name]
        await asyncio.wait_for(backup_started.wait(), 2)
        await manager.update_history([HumanMessage("live")], name, compress=False)
        async with runtime._get_settle_lock(name):
            finish_primary.set()
            await asyncio.wait_for(primary, 2)
        if work == "covered":
            assert worker.cancelling()
        else:
            assert review.compress_backup_tasks.get(name) is worker and not worker.cancelling()
        finish_backup.set()
        await asyncio.wait_for(review.wait_for_background_summary(name), 2)
        assert worker.done()
    finally:
        finish_primary.set()
        finish_backup.set()
        await _cleanup_task(primary)
        await _cleanup_task(worker or review.compress_backup_tasks.get(name))

    history = messages_from_dict(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8")))
    if work == "covered":
        assert len(calls) == 2
        assert [m.content for m in history] == ["primary", "episode", "u4", "a5", "live"]
    else:
        assert len(calls) == (2 if work == "moot" else 3)
        memo = "winner" if work == "moot" else "primary"
        assert calls[-1] == ([memo, "u4", "a5", "u6", "a7"], True, "zh-TW")
        assert [m.content for m in history] == ["follow-up", "episode", "u8", "a9", "live"]
    assert history[-2].metadata[RECENT_SUMMARY_BOUNDARY_META_KEY] == "last"


def _observe_dead_letter(monkeypatch):
    from app.memory_server import review

    decided = asyncio.Event()
    gate = review._compress_backup_gate

    async def signal_decision(*args, **kwargs):
        decision = await gate(*args, **kwargs)
        if decision == "dead_letter":
            decided.set()
        return decision

    monkeypatch.setattr(review, "_compress_backup_gate", signal_decision)
    return decided


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["foreground", "cleared", "replaced", "during-trim", "append"])
async def test_dead_letter_trim_rechecks_backoff_and_disk_prefix(
    deferred_history, tmp_path, monkeypatch, change,
):
    from app.memory_server import review, runtime
    from utils.recent_file import capture_recent_generation

    name, manager, settle = deferred_history
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    await manager.update_history(_history(8), name, compress=False)
    path = tmp_path / "recent.json"
    generation = capture_recent_generation(path)
    assert await review._record_compress_backup_failure(name, _history(6), generation) == 1
    manager.compress_history = AsyncMock(return_value=(SystemMessage("primary"), "primary"))
    manager.enforce_hard_cap = AsyncMock(wraps=manager.enforce_hard_cap)
    decided = _observe_dead_letter(monkeypatch)
    # /settle already holds this lock. The callback cannot take it again.
    async with runtime._get_settle_lock(name):
        async with review._get_review_spawn_lock(name):
            callback = asyncio.create_task(settle([]))
            await asyncio.wait_for(decided.wait(), 2)
            if change == "foreground":
                await manager.update_history([], name, on_compress_done=review._on_compress_done)
            elif change == "cleared":
                await review._clear_compress_backup_failure(name, generation)
            elif change == "replaced":
                assert await manager.merge_backup_memo(name, _history(2), SystemMessage("new")) == "merged"
            elif change == "during-trim":
                commit = manager._commit_hard_cap_locked

                def replace_before_commit(*args):
                    manager._commit_hard_cap_locked = commit
                    manager._splice_compressed_locked(path, name, _history(2), SystemMessage("new"), generation)
                    return commit(*args)

                manager._commit_hard_cap_locked = replace_before_commit
            await manager.update_history(_history(12)[8:], name, compress=False)
        await asyncio.wait_for(callback, 2)

    assert name not in review.compress_backup_tasks
    assert manager.compress_history.await_count == (1 if change == "foreground" else 0)
    history = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
    if change in {"foreground", "cleared"}:
        manager.enforce_hard_cap.assert_not_awaited()
        expected = [SystemMessage("primary"), *_history(12)[6:]] if change == "foreground" else _history(12)
    else:
        manager.enforce_hard_cap.assert_awaited_once()
        expected = _history(12)[-3:] if change == "append" else [SystemMessage("new"), *_history(12)[2:]]
    assert [m.content for m in history] == [m.content for m in expected]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fence", "replace", "direct-replace"])
async def test_failed_trim_after_settle_retries_at_saved_boundary(
    deferred_history, tmp_path, monkeypatch, failure,
):
    from pathlib import Path

    from app.memory_server import review, routes
    from utils import file_utils, recent_file
    from utils.cloudsave_runtime import MaintenanceModeError, ROOT_MODE_MAINTENANCE_READONLY

    name, manager, _ = deferred_history
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    monkeypatch.setattr(review, "maybe_spawn_review", AsyncMock())
    monkeypatch.setattr(routes.gates, "_touch_activity", MagicMock())
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_resolve_foreground_memory_language", AsyncMock(return_value="en"))
    monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="ready"))
    await manager.update_history(_history(8), name, compress=False)
    path = tmp_path / "recent.json"
    generation = recent_file.capture_recent_generation(path)
    if failure == "direct-replace":
        manager.max_history_length = 1  # Empty compressible prefix, no backup worker.
    else:
        assert await review._record_compress_backup_failure(name, _history(6), generation) == 1
    manager.compress_history = AsyncMock()
    request = routes.HistoryRequest(input_history="[]", summary_in_background=True, boundary_id="retry")
    with monkeypatch.context() as fault:
        # Admit the boundary write. Fail only the subsequent trim.
        if failure == "fence":
            fence = MaintenanceModeError(ROOT_MODE_MAINTENANCE_READONLY, operation="save")
            writable = MagicMock(side_effect=[None, fence, None, fence])
            fault.setattr("memory.recent.assert_cloudsave_writable", writable)
        else:
            replace = file_utils._replace_with_busy_retry

            def fail_trim(source, target):
                if target == path:
                    rows = json.loads(Path(source).read_text(encoding="utf-8"))
                    if len(rows) == manager.max_history_length:
                        raise OSError("recent file busy")
                replace(source, target)

            fault.setattr(file_utils, "_replace_with_busy_retry", fail_trim)
        reply = await asyncio.wait_for(routes.settle_conversation(request, name), 2)
        if failure == "fence":
            assert writable.call_count == 2
        saved = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
        assert len(saved) == 8 and saved[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "retry"
        assert reply == {"status": "pending", "pending_steps": ["summary"]}
        blocked = await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="retry"), 2)
        assert blocked.status_code == 503
        routes._new_dialog.assert_not_awaited()
        assert routes._pending_hot_summaries[name].boundary_id == "retry"

    assert await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="retry"), 2) == "ready"
    assert name not in routes._pending_hot_summaries
    assert name not in review.compress_backup_tasks
    manager.compress_history.assert_not_awaited()
    assert messages_from_dict(json.loads(path.read_text(encoding="utf-8"))) == saved[-manager.max_history_length:]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [
    "dead-letter", "direct", "registration", "settle", "read-error", "unreadable", "edited", "reused", "republished",
])
async def test_ordinary_summary_repair_keeps_the_accepted_range(deferred_history, tmp_path, monkeypatch, mode):
    from app.memory_server import outbox_infra, review, routes
    from utils import recent_file
    from utils.language_utils import get_global_language_full, language_context
    from utils.llm_client import messages_to_dict

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    name, manager, _ = deferred_history
    path = tmp_path / "recent.json"
    monkeypatch.setattr(outbox_infra, "_volatile_cache_repairs", {})
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_index_accepted_turn", AsyncMock(return_value=True))
    monkeypatch.setattr(routes, "_queue_accepted_post_turn_signals", AsyncMock(return_value=False))
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 2 if mode == "unreadable" else 1)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    manager.acommit_compression_experiences = AsyncMock()
    if mode == "direct":
        manager.max_history_length = 1
    cached = mode == "settle"
    await manager.update_history(_history(8 if cached else 7), name, compress=False, boundary_id="existing")
    if mode == "dead-letter":
        generation = recent_file.capture_recent_generation(path)
        assert await review._record_compress_backup_failure(name, _history(6), generation) == 1

    calls = []

    async def compress(messages, _, detailed):
        calls.append(([m.content for m in messages], detailed, get_global_language_full()))
        return SystemMessage("memo"), "memo"

    manager.compress_history = compress
    request = routes.HistoryRequest(input_history="[]", summary_in_background=True)
    write = recent_file.write_recent_payload_unlocked

    def fail_trim(target, rows):
        if len(rows) == manager.max_history_length:
            raise OSError("recent file busy")
        write(target, rows)

    resume = asyncio.Event()
    retry = routes._retry_cache_repair

    async def delayed_retry(*args):
        await resume.wait()
        await retry(*args)

    monkeypatch.setattr(routes, "_retry_cache_repair", delayed_retry)
    repair = None
    try:
        # Hold the repair until another turn has arrived. A regular /process
        # appends without a marker and must not displace the active hot one.
        with language_context("en"):
            with monkeypatch.context() as fault, language_context("ja"):
                if mode in {"dead-letter", "direct"}:
                    fault.setattr(recent_file, "write_recent_payload_unlocked", fail_trim)
                else:
                    fault.setattr(review, "_on_compress_done", AsyncMock(side_effect=OSError("busy")))
                result = await routes._record_settlement(
                    request, name, "uid", [] if cached else [AIMessage("a7")],
                    endpoint="settle" if cached else "process", locale_admission_order=None,
                )
            assert result == {"status": "pending", "pending_steps": ["summary"]}
            saved = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
            assert saved[-1 if cached else -2].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "existing"
            assert [m.content for m in saved] == [m.content for m in _history(8)]
            [work] = outbox_infra._volatile_cache_repairs.values()
            repair = work.task
            await manager.update_history([HumanMessage("live")], name, compress=False)
            if mode == "edited":
                saved[0] = HumanMessage("replacement")
                with recent_file.recent_file_access(path) as locked:
                    write(locked, messages_to_dict([*saved, HumanMessage("live")]))
            if mode == "reused":
                recent_file.activate_recent_paths([path])
                manager.aget_recent_history = AsyncMock(side_effect=PermissionError("replacement is locked"))
            if mode == "republished":
                routes._replace_locale_identity(name)
            if mode == "read-error":
                # Transient disk failures can outlast the corruption budget.
                read = MagicMock(
                    wraps=recent_file.read_recent_text_unlocked,
                    side_effect=chain([PermissionError("busy"), OSError("retry")], repeat(DEFAULT)),
                )
                monkeypatch.setattr(recent_file, "read_recent_text_unlocked", read)
            if mode == "unreadable":
                path.write_bytes(b"{broken")
                manager.aget_recent_history = AsyncMock(wraps=manager.aget_recent_history)

        resume.set()
        await asyncio.wait_for(asyncio.wait({repair}), 2)
        if not repair.cancelled():
            repair.result()
        await asyncio.wait_for(review.wait_for_background_summary(name), 2)
        assert not outbox_infra._volatile_cache_repairs
        if mode == "reused":
            manager.aget_recent_history.assert_not_awaited()
        if mode == "read-error":
            assert read.call_count >= 3
            assert work.attempts == 0
        if mode == "unreadable":
            assert manager.aget_recent_history.await_count == work.attempts == 2
            assert not calls
            assert path.read_bytes() == b"{broken"
            return
        saved = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
        expected = [m.content for m in _history(8)]
        if mode in {"dead-letter", "direct"}:
            expected = expected[-manager.max_history_length:]
        elif mode == "edited":
            expected[0] = "replacement"
        elif mode in {"registration", "settle", "read-error"}:
            assert calls == [(expected[:6], cached, "ja")]
            expected = ["memo", "u6", "a7"]
        if mode not in {"registration", "settle", "read-error"}:
            assert not calls
        assert [m.content for m in saved] == [*expected, "live"]
        assert routes._index_accepted_turn.await_count == int(not cached)
        assert routes._queue_accepted_post_turn_signals.await_count == int(not cached)
    finally:
        await _cleanup_task(repair)
        await _cleanup_task(review.compress_backup_tasks.get(name))


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("arrival", ["release", "commit", "newer", "trim-error", "replaced", "foreground"])
async def test_dead_letter_trim_allows_release_and_new_settlements(
    deferred_history, tmp_path, monkeypatch, arrival,
):
    from app.memory_server import review, runtime
    from utils import recent_file

    name, manager, settle = deferred_history
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    await manager.update_history(_history(8), name, compress=False)
    path = tmp_path / "recent.json"
    generation = recent_file.capture_recent_generation(path)
    await review._record_compress_backup_failure(name, _history(6), generation)
    loop = asyncio.get_running_loop()
    entered, resume = asyncio.Event(), threading.Event()
    write = recent_file.write_recent_payload_unlocked

    def pause():
        loop.call_soon_threadsafe(entered.set)
        assert resume.wait(5)

    def count_tokens(_):
        if arrival != "commit" and not resume.is_set():
            pause()
            if arrival in {"trim-error", "replaced"}:
                raise OSError("tokenizer unavailable")
        return 1

    def write_trim(target, rows):
        if arrival == "commit" and len(rows) == 3:
            pause()
        return write(target, rows)

    monkeypatch.setattr("utils.tokenize.count_tokens", count_tokens)
    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write_trim)
    manager.compress_history = AsyncMock(return_value=(SystemMessage("memo"), "memo"))
    if arrival == "foreground":
        manager.compress_history.side_effect = [None, (SystemMessage("memo"), "memo")]
    retiring = None
    async with runtime._get_settle_lock(name):
        callback = asyncio.create_task(settle([]))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert not review._get_review_spawn_lock(name).locked()
            worker = review.compress_backup_tasks[name]
            if arrival == "foreground":
                await asyncio.wait_for(manager.update_history(
                    _history(10)[8:], name, detailed=True, on_compress_done=review._on_compress_done,
                ), 2)
            elif arrival in {"newer", "trim-error", "replaced"}:
                # /process registers its longer prefix before taking this settle lock.
                await asyncio.wait_for(settle(_history(10)[8:], detailed=True), 2)
                if arrival == "replaced":
                    recent_file.activate_recent_paths([path])
            else:
                retiring = asyncio.create_task(review.cancel_character_derived_tasks(
                    name, hold_until_publication=True,
                ))
                if arrival == "commit":
                    await asyncio.sleep(0)
                    assert name in review._retired_derived_task_names
                    assert not retiring.done()  # A write already claimed its gate.
                    resume.set()
                await asyncio.wait_for(retiring, 2)
                assert worker.cancelled()
            if arrival != "release":
                resume.set()
            # Neither the follow-up merge nor a blocked tokenizer can hold up this callback.
            await asyncio.wait_for(callback, 2)
        finally:
            resume.set()
            await _cleanup_task(retiring)
            await _cleanup_task(callback)

    await asyncio.wait_for(review.wait_for_background_summary(name), 2)
    assert name not in review._pending_backup_trims
    assert name not in review.compress_backup_tasks
    history = messages_from_dict(json.loads(path.read_text(encoding="utf-8")))
    if arrival in {"newer", "trim-error", "foreground"}:
        assert manager.compress_history.await_count == (2 if arrival == "foreground" else 1)
        manager.compress_history.assert_awaited_with(_history(8), name, True)
        assert [m.content for m in history] == ["memo", "u8", "a9"]
    else:
        manager.compress_history.assert_not_awaited()
        assert history == {"release": _history(8), "commit": _history(8)[-3:], "replaced": _history(10)}[arrival]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["recovered", "failed", "duplicate"])
async def test_failed_backup_tries_queued_prefix_before_hard_cap(
    tmp_path, monkeypatch, deferred_history, outcome,
):
    from app.memory_server import gates, review
    from memory.recent import build_review_fingerprint

    name, manager, settle = deferred_history
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    manager.enforce_hard_cap = AsyncMock(wraps=manager.enforce_hard_cap)
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def compress(messages, *_):
        calls.append(messages)
        if len(calls) == 1:
            started.set()
            await release.wait()
            return None
        return None if outcome == "failed" else (SystemMessage("memo"), "memo")

    manager.compress_history = compress
    await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    try:
        await asyncio.wait_for(started.wait(), 2)
        await settle([] if outcome == "duplicate" else [HumanMessage("u6")])
        await manager.update_history([AIMessage("live")], name, compress=False)
        release.set()
        await asyncio.wait_for(worker, 2)
    finally:
        release.set()
        await _cleanup_task(worker)

    assert calls == ([_history(4)] if outcome == "duplicate" else [_history(4), _history(5)])
    history = messages_from_dict(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8")))
    state = gates._maint_view(name)
    if outcome == "recovered":
        assert [m.content for m in history] == ["memo", "a5", "u6", "live"]
        manager.enforce_hard_cap.assert_not_awaited()
        assert not state["compress_backup_fail_attempts"]
    else:
        tail = ["u4", "a5", "live"] if outcome == "duplicate" else ["a5", "u6", "live"]
        assert [m.content for m in history] == tail
        manager.enforce_hard_cap.assert_awaited_once()
        assert state["compress_backup_fail_fp"] == build_review_fingerprint(calls[-1])


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("arrival", [
    "settle", "empty-on-retry", "cache", "duplicate", "options", "options-trim-error", "failed-again",
])
async def test_settlement_during_hard_cap_commit_preserves_its_prefix(
    tmp_path, monkeypatch, deferred_history, arrival,
):
    from app.memory_server import review, runtime

    name, manager, settle = deferred_history
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    manager.compress_history = AsyncMock(side_effect=[
        None, None if arrival == "failed-again" else (SystemMessage("memo"), "memo"),
    ])
    loop = asyncio.get_running_loop()
    entered = [asyncio.Event(), asyncio.Event()]
    release = [threading.Event(), threading.Event()]
    commit = manager._commit_hard_cap_locked
    attempts = []

    def pause_commit(*args):
        index = len(attempts)
        if index == 0 or (arrival == "empty-on-retry" and index == 1):
            loop.call_soon_threadsafe(entered[index].set)
            assert release[index].wait(5)
            if arrival == "options-trim-error":
                raise OSError("stale trim failed")
        status = commit(*args)
        attempts.append(status)
        return status

    manager._commit_hard_cap_locked = pause_commit
    changed_options = arrival in {"options", "options-trim-error"}
    await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    try:
        await asyncio.wait_for(entered[0].wait(), 2)
        # /process can append and register its summary before taking the settle lock.
        assert runtime._get_settle_lock(name).locked()
        if arrival in {"cache", "empty-on-retry"}:
            await manager.update_history(_history(8)[6:], name, compress=False)
        else:
            same_prefix = arrival == "duplicate" or changed_options
            await settle([] if same_prefix else _history(8)[6:], detailed=arrival != "duplicate")
        release[0].set()
        if arrival == "empty-on-retry":
            # The first CAS missed. An empty settlement now adopts the cached
            # tail without changing the disk snapshot used by the second CAS.
            await asyncio.wait_for(entered[1].wait(), 2)
            await settle([], detailed=True)
            release[1].set()
        await asyncio.wait_for(worker, 2)
    finally:
        for gate in release:
            gate.set()
        await _cleanup_task(worker)

    assert name not in review._pending_backup_trims
    history = messages_from_dict(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8")))
    if arrival in {"cache", "duplicate"}:
        manager.compress_history.assert_awaited_once()
    else:
        assert manager.compress_history.await_count == 2
        assert manager.compress_history.await_args.args == (_history(4 if changed_options else 6), name, True)
    if changed_options or arrival in {"settle", "empty-on-retry"}:
        assert "committed" not in attempts
        tail = ["u4", "a5"] if changed_options else ["u6", "a7"]
        assert [m.content for m in history] == ["memo", *tail]
    else:
        assert history == _history(6 if arrival == "duplicate" else 8)[-3:]
        assert attempts.count("committed") == 1
        if arrival == "failed-again":
            assert "superseded" in attempts


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("arrival", ["before_failure", "after_failure", "cleared"])
async def test_deferred_gate_checks_queued_prefix_after_failure(
    tmp_path, monkeypatch, deferred_history, arrival,
):
    from app.memory_server import gates, review, runtime
    from memory.recent import build_review_fingerprint

    name, manager, settle = deferred_history
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    manager.enforce_hard_cap = AsyncMock(wraps=manager.enforce_hard_cap)
    release, recorded = asyncio.Event(), asyncio.Event()
    record = review._record_compress_backup_failure
    decided = _observe_dead_letter(monkeypatch)

    async def fail(*_):
        await release.wait()
        return None

    async def record_and_signal(*args):
        attempts = await record(*args)
        recorded.set()
        return attempts

    manager.compress_history = AsyncMock(side_effect=fail)
    monkeypatch.setattr(review, "_record_compress_backup_failure", record_and_signal)
    # The admitted prefix grows from four to six messages with the same tail.
    turn = _history(2)
    assert build_review_fingerprint(turn * 2) == build_review_fingerprint(turn * 3)
    await settle(turn * 3)
    worker = review.compress_backup_tasks[name]
    try:
        async with runtime._get_settle_lock(name):
            if arrival != "before_failure":
                release.set()
                await asyncio.wait_for(recorded.wait(), 2)
            await asyncio.wait_for(settle(turn), 2)
            assert review.compress_backup_tasks[name] is worker
            assert len(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8"))) == 8
            manager.enforce_hard_cap.assert_not_awaited()
        release.set()
        if arrival == "cleared":
            # The worker gets the lock first to skip its original failed
            # snapshot, then waits again to trim the now blocked queued one.
            async with runtime._get_settle_lock(name):
                await asyncio.wait_for(decided.wait(), 2)
                await review._clear_compress_backup_failure(name, review.compress_backup_task_generations[name])
        await asyncio.wait_for(worker, 2)
    finally:
        release.set()
        await _cleanup_task(worker)

    manager.compress_history.assert_awaited_once()
    if arrival == "cleared":
        assert not gates._maint_view(name)["compress_backup_fail_attempts"]
        manager.enforce_hard_cap.assert_not_awaited()
        assert len(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8"))) == 8
        return
    assert gates._maint_view(name)["compress_backup_fail_attempts"] == 1
    manager.enforce_hard_cap.assert_awaited_once()
    assert len(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8"))) == 3


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["cancelled", "generation", "before-start", "resume"])
async def test_replaced_backup_drains_pending_experience_write(deferred_history, tmp_path, monkeypatch, case):
    from app.memory_server import review
    from memory.recent import CompressionResult
    from utils import recent_file

    name, manager, settle = deferred_history
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_review_spawn_locks", {})
    loop = asyncio.get_running_loop()
    writing, finish = asyncio.Event(), threading.Event()

    def apply_compression(*args, **kwargs):
        loop.call_soon_threadsafe(writing.set)
        assert finish.wait(5)
        return {"created": 1, "updated": 0, "skipped": 0}

    manager.experience_store = MagicMock()
    manager.experience_store.apply_compression.side_effect = apply_compression
    manager.compress_history = AsyncMock(side_effect=[
        CompressionResult(SystemMessage("memo"), "memo", [{}]),
        (SystemMessage("next"), "next"),
    ])
    await settle(_history(6))
    original = review.compress_backup_tasks[name]
    replacement = retiring = None
    try:
        # The first memo landed. Its card write is already running in a thread.
        await asyncio.wait_for(writing.wait(), 2)
        if case == "generation":
            recent_file.activate_recent_paths([tmp_path / "recent.json"])
        else:
            original.cancel()
        async with asyncio.timeout(2):
            await settle(_history(8)[6:])
        replacement = review.compress_backup_tasks[name]
        assert replacement is not original and original.cancelling() and not original.done()
        if case == "resume":
            await asyncio.sleep(0)
            manager.compress_history.assert_awaited_once()
            finish.set()
            await asyncio.wait_for(replacement, 2)
            assert [m.content for m in await manager.aget_recent_history(name)] == ["next", "u6", "a7"]
        else:
            if case == "before-start":
                replacement.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await replacement
            retiring = asyncio.create_task(review.cancel_character_derived_tasks(name))
            done, _ = await asyncio.wait({replacement}, timeout=2)
            assert done and name in review._retired_derived_task_names
            await asyncio.sleep(0)
            assert not retiring.done()
            finish.set()
            assert await asyncio.wait_for(retiring, 2) == (1 if case == "before-start" else 2)
            manager.compress_history.assert_awaited_once()
        assert original.done()
        assert name not in review.compress_backup_tasks
        assert name not in review._draining_backups
    finally:
        finish.set()
        await _cleanup_task(retiring)
        await _cleanup_task(replacement)
        await _cleanup_task(original)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_cancelled_backup_cannot_trim_or_retry_when_model_returns_failure(deferred_history):
    from app.memory_server import gates, review

    name, manager, settle = deferred_history
    started, release = asyncio.Event(), asyncio.Event()

    async def compress(*_):
        if started.is_set():
            return None
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            return None

    manager.compress_history = AsyncMock(side_effect=compress)
    manager.enforce_hard_cap = AsyncMock()
    await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    try:
        await asyncio.wait_for(started.wait(), 2)
        await settle([HumanMessage("u6")])
        worker.cancel()
        await asyncio.wait_for(worker, 2)
    finally:
        release.set()
        await _cleanup_task(worker)

    manager.compress_history.assert_awaited_once()
    manager.enforce_hard_cap.assert_not_awaited()
    assert not gates._maint_view(name).get("compress_backup_fail_attempts")
    assert name not in review.compress_backup_tasks


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [False, True], ids=["in-flight", "queued"])
async def test_same_settlement_prefix_refreshes_only_queued_options(deferred_history, monkeypatch, queued):
    from app.memory_server import review
    from utils.language_utils import get_global_language_full, language_context

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    name, manager, settle = deferred_history
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def compress(messages, _, detailed):
        calls.append(([m.content for m in messages], detailed, get_global_language_full()))
        started.set()
        await release.wait()
        return SystemMessage("memo"), "memo"

    manager.compress_history = compress
    with language_context("en"):
        await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    try:
        await asyncio.wait_for(started.wait(), 2)
        if queued:
            # Delay one /process callback until a longer prefix has been queued.
            delayed = AsyncMock()
            await manager.update_history(
                [HumanMessage("u6")], name, defer_summary=True, on_compress_done=delayed,
            )
            with language_context("ja"):
                await settle([AIMessage("a7")], detailed=False)
        # /settle has no new messages but requests a detailed summary in its locale.
        with language_context("zh-TW"):
            await settle([], detailed=True)
        if queued:
            with language_context("en"):
                await review._on_compress_done(*delayed.await_args.args, deferred=True)
        assert review.compress_backup_tasks[name] is worker
        release.set()
        await asyncio.wait_for(worker, 2)
    finally:
        release.set()
        await _cleanup_task(worker)

    assert calls[0] == (["u0", "a1", "u2", "a3"], False, "en")
    assert calls[1:] == ([(["memo", "u4", "a5"], True, "zh-TW")] if queued else [])


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["detail", "locale", "merge-failed", "moot", "exhausted"])
async def test_same_prefix_retries_changed_options_only_after_failure(
    deferred_history, monkeypatch, tmp_path, case,
):
    from app.memory_server import gates, review
    from utils.language_utils import get_global_language_full, language_context

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 1 if case == "exhausted" else 2)
    monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
    monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    name, manager, settle = deferred_history
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def compress(messages, _, detailed):
        calls.append((messages, detailed, get_global_language_full()))
        if len(calls) == 1:
            started.set()
            await release.wait()
            if case not in {"merge-failed", "moot"}:
                return None
        return SystemMessage("memo"), "memo"

    manager.compress_history = compress
    if case == "merge-failed":
        manager.merge_backup_memo = AsyncMock(wraps=manager.merge_backup_memo, side_effect=["failed", DEFAULT])
    with language_context("en"):
        await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    detailed, locale = case != "locale", "zh-TW" if case == "locale" else "en"
    try:
        await asyncio.wait_for(started.wait(), 2)
        with language_context(locale):
            await settle([], detailed=detailed)
        if case == "moot":
            assert await manager.merge_backup_memo(name, _history(4), SystemMessage("winner")) == "merged"
        await manager.update_history([HumanMessage("live")], name, compress=False)
        release.set()
        await asyncio.wait_for(worker, 2)
    finally:
        release.set()
        await _cleanup_task(worker)

    history = messages_from_dict(json.loads((tmp_path / "recent.json").read_text(encoding="utf-8")))
    assert calls[0] == (_history(4), False, "en")
    if case == "moot":
        assert len(calls) == 1
        assert [m.content for m in history] == ["winner", "u4", "a5", "live"]
    elif case == "exhausted":
        assert len(calls) == 1
        assert gates._maint_view(name)["compress_backup_fail_attempts"] == 1
        assert [m.content for m in history] == ["u4", "a5", "live"]
    else:
        assert calls[1:] == [(_history(4), detailed, locale)]
        assert not gates._maint_view(name)["compress_backup_fail_attempts"]
        assert [m.content for m in history] == ["memo", "u4", "a5", "live"]


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "detail", "locale", "refresh", "single", "unchanged", "longer", "blocked", "stalled", "release", "replaced",
])
async def test_fenced_merge_preserves_untried_summary_options(deferred_history, monkeypatch, case):
    from app.memory_server import gates, review, routes, runtime
    from memory.recent import CompressionResult
    from utils import cloudsave_runtime
    from utils.language_utils import get_global_language_full, language_context

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 2)
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    name, manager, settle = deferred_history
    started, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    third_probe = asyncio.Event()
    allow_restore = threading.Event()
    loop = asyncio.get_running_loop()
    settle_lock = runtime._get_settle_lock(name)
    probes = []
    calls = []
    results = []

    async def compress(messages, _, detailed):
        calls.append((messages, detailed, get_global_language_full(), len(probes)))
        started.set()
        await release.wait()
        memo = f"memo-{len(calls)}"
        result = CompressionResult(SystemMessage(memo), memo)
        results.append(result)
        return result

    def fenced(_):
        probes.append(settle_lock.locked())
        loop.call_soon_threadsafe(waiting.set)
        if case == "stalled":
            # No probe completes during the request's entire wait budget.
            assert allow_restore.wait(timeout=5)
            return False
        if case in {"single", "blocked"}:
            if len(probes) < 3:
                return True
            loop.call_soon_threadsafe(third_probe.set)
            assert allow_restore.wait(timeout=5)
            return False
        return len(probes) == 1 or case == "release"

    manager.compress_history = compress
    manager.enforce_hard_cap = AsyncMock()
    manager.acommit_compression_experiences = AsyncMock()
    monkeypatch.setattr(cloudsave_runtime, "is_write_fence_active", fenced)
    with language_context("en"):
        await settle(_history(6))
    worker = review.compress_backup_tasks[name]
    detailed = case not in {"single", "unchanged", "longer", "locale"}
    locale = "zh-TW" if case == "locale" else "en"
    try:
        await asyncio.wait_for(started.wait(), 2)
        if case != "single":
            with language_context(locale):
                await settle(_history(8)[6:] if case == "longer" else [], detailed=detailed)
        await manager.update_history([HumanMessage("live")], name, compress=False)
        refusal = cloudsave_runtime.MaintenanceModeError(
            cloudsave_runtime.ROOT_MODE_MAINTENANCE_READONLY, operation="save",
        )
        writable = MagicMock(side_effect=[refusal, None])
        monkeypatch.setattr("memory.recent.assert_cloudsave_writable", writable)
        if case == "refresh":
            read = manager.aget_recent_history

            async def refresh_options(*args, **kwargs):
                result = await read(*args, **kwargs)
                if kwargs.get("include_admission"):
                    with language_context("ja"):
                        await review._on_compress_done(name, _history(4), False, True, result[1], deferred=True)
                return result

            manager.aget_recent_history = refresh_options
            locale = "ja"
        release.set()
        if case in {"single", "blocked", "stalled"}:
            # A long restore must release readers without retiring the queued options.
            monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="early"))
            if case == "stalled":
                await asyncio.wait_for(waiting.wait(), 2)
                monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 0.05)

            async def read():
                return await routes.new_dialog(name, wait_summary=True, until="old")

            readers = await asyncio.wait_for(asyncio.gather(read(), read()), 2)
            assert all(getattr(response, "status_code", None) == 503 for response in readers), readers
            if case != "stalled":
                # The third probe must stay blocked even if the readers resume late.
                await asyncio.wait_for(third_probe.wait(), 3)
            assert (await asyncio.wait_for(read(), 2)).status_code == 503
            routes._new_dialog.assert_not_awaited()
            assert not worker.done()
            allow_restore.set()
            await asyncio.wait_for(asyncio.shield(worker), 3)
        elif case == "detail":
            monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="ready"))
            assert await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="old"), 3) == "ready"
            assert worker.done()
        if case in {"release", "replaced"}:
            await asyncio.wait_for(waiting.wait(), 2)
            if case == "release":
                assert await review.cancel_character_derived_tasks(name) == 1
            else:
                assert await manager.merge_backup_memo(name, _history(4), SystemMessage("winner")) == "merged"
        await asyncio.wait_for(review.wait_for_background_summary(name), 2)
    finally:
        release.set()
        allow_restore.set()
        await _cleanup_task(worker)

    assert calls[0] == (_history(4), False, "en", 0)
    assert probes == [False] * ({"release": 1, "stalled": 1, "blocked": 3, "single": 3}.get(case, 2))
    history = [m.content for m in await manager.aget_recent_history(name)]
    if case in {"release", "replaced"}:
        assert len(calls) == 1
        manager.acommit_compression_experiences.assert_not_awaited()
        assert history[0] == ("winner" if case == "replaced" else "u0")
    else:
        # Identical input can reuse the first answer for the second merge.
        if case in {"single", "unchanged"}:
            assert len(calls) == 1
        else:
            assert calls[1:] == [(_history(6 if case == "longer" else 4), detailed, locale, len(probes))]
        assert writable.call_count == 2
        manager.acommit_compression_experiences.assert_awaited_once()
        assert manager.acommit_compression_experiences.await_args.args[2] is results[-1]
        tail = ["u6", "a7"] if case == "longer" else ["u4", "a5"]
        assert history == [results[-1][0].content, *tail, "live"]
    assert not gates._maint_view(name).get("compress_backup_fail_attempts")
    manager.enforce_hard_cap.assert_not_awaited()
    assert name not in review.compress_backup_tasks
    assert worker not in review._queued_summaries
    assert worker not in review._paused_summaries


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_backup_compress_merges_and_clears_backoff(tmp_path):
    from app import memory_server
    from utils import recent_file
    name = "测试角色C"
    snapshot = _history(6)
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    admission_generation = recent_file.capture_recent_generation(recent_path)
    memory_server.gates._maint_state[name] = {"compress_backup_fail_attempts": 2}

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(return_value=(SystemMessage(content="memo"), "memo"))
    fake_mgr.merge_backup_memo = AsyncMock(return_value="merged")
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._run_backup_compress(
            name, snapshot, False, admission_generation,
        )

    fake_mgr.merge_backup_memo.assert_awaited_once_with(
        name,
        snapshot,
        SystemMessage(content="memo"),
        expected_generation=admission_generation,
    )
    assert not memory_server.gates._maint_state[name].get("compress_backup_fail_attempts")  # Reset backoff.
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_run_backup_compress_keeps_theater_capsules_out_of_summary_input(tmp_path):
    """The summary renderer has no theater branch, so capsules must never reach it."""
    from app import memory_server
    from utils import recent_file

    name = "测试角色C"
    capsule = SystemMessage(
        content="剧场单集摘要",
        metadata={
            "source": "theater_numeric_v2",
            "memory_tier": "episode_summary",
            "story_id": "story_backup",
            "session_id": "session_backup",
        },
    )
    ordinary = _history(4)
    snapshot = [ordinary[0], capsule, *ordinary[1:]]
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    admission_generation = recent_file.capture_recent_generation(recent_path)
    memory_server.gates._maint_state.pop(name, None)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(return_value=(SystemMessage(content="memo"), "memo"))
    fake_mgr.merge_backup_memo = AsyncMock(return_value="merged")
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._run_backup_compress(
            name, snapshot, False, admission_generation,
        )

    fake_mgr.compress_history.assert_awaited_once_with(ordinary, name, False)
    # The commit still locates the full snapshot, capsule included.
    assert fake_mgr.merge_backup_memo.await_args.args[1] == snapshot
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_backup_failure_does_not_record_or_trim_new_identity(tmp_path):
    from app import memory_server
    from utils import recent_file

    name = "测试角色C"
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    admission_generation = recent_file.capture_recent_generation(recent_path)
    recent_file.activate_recent_paths([recent_path])
    memory_server.gates._maint_state.pop(name, None)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(return_value=None)
    fake_mgr.enforce_hard_cap = AsyncMock()
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._run_backup_compress(
            name, _history(6), False, admission_generation,
        )

    assert name not in memory_server.gates._maint_state
    fake_mgr.enforce_hard_cap.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_backup_success_does_not_clear_new_identity_backoff(tmp_path):
    from app import memory_server
    from utils import recent_file

    name = "测试角色C"
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    old_generation = recent_file.capture_recent_generation(recent_path)
    recent_file.activate_recent_paths([recent_path])
    new_generation = recent_file.capture_recent_generation(recent_path)
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": 2,
        "compress_backup_fail_fp": "new-identity-fingerprint",
        "compress_backup_generation": list(new_generation),
    }

    fake_mgr = MagicMock()
    fake_mgr.compress_history = AsyncMock(
        return_value=(SystemMessage(content="stale-memo"), "stale-memo"),
    )
    fake_mgr.merge_backup_memo = AsyncMock(return_value="moot")
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._run_backup_compress(
            name, _history(6), False, old_generation,
        )

    fake_mgr.merge_backup_memo.assert_not_awaited()
    assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == 2
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_deadletter_callback_does_not_trim_new_identity(tmp_path):
    from app import memory_server
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from memory.recent import build_review_fingerprint
    from utils import recent_file

    name = "测试角色C"
    snapshot = _history(6)
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    admission_generation = recent_file.capture_recent_generation(recent_path)
    memory_server.gates._maint_state[name] = {
        "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
        "compress_backup_fail_fp": build_review_fingerprint(snapshot),
        "compress_backup_generation": list(admission_generation),
    }
    real_amutate = memory_server.gates._amutate_maint_state

    async def _switch_identity_before_locked_mutation(lanlan_name, mutator):
        recent_file.activate_recent_paths([recent_path])
        return await real_amutate(lanlan_name, mutator)

    fake_mgr = MagicMock()
    fake_mgr.enforce_hard_cap = AsyncMock()
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr), \
         patch.object(
             memory_server.gates,
             "_amutate_maint_state",
             side_effect=_switch_identity_before_locked_mutation,
         ), \
         patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        await memory_server._on_compress_done(
            name,
            snapshot,
            ok=False,
            detailed=False,
            admission_generation=admission_generation,
        )

    assert memory_server.gates._maint_state[name]["compress_backup_fail_attempts"] == (
        MEMORY_LIVENESS_MAX_ATTEMPTS
    )
    fake_mgr.enforce_hard_cap.assert_not_awaited()
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_failure_cannot_overwrite_new_generation_backoff(tmp_path):
    from app import memory_server
    from utils import recent_file

    name = "测试角色C"
    recent_path = tmp_path / "recent.json"
    recent_path.write_text("[]", encoding="utf-8")
    old_generation = recent_file.capture_recent_generation(recent_path)
    memory_server.gates._maint_state.pop(name, None)
    old_reached_write = asyncio.Event()
    release_old_write = asyncio.Event()
    real_amutate = memory_server.gates._amutate_maint_state
    calls = 0

    async def _delay_first_write(lanlan_name, mutator):
        nonlocal calls
        calls += 1
        if calls == 1:
            old_reached_write.set()
            await release_old_write.wait()
        return await real_amutate(lanlan_name, mutator)

    with patch.object(
        memory_server.gates, "_amutate_maint_state", side_effect=_delay_first_write,
    ), patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()):
        old_record = asyncio.create_task(memory_server._record_compress_backup_failure(
            name, _history(4), old_generation,
        ))
        await asyncio.wait_for(old_reached_write.wait(), timeout=3)
        recent_file.activate_recent_paths([recent_path])
        new_generation = recent_file.capture_recent_generation(recent_path)
        assert await memory_server._record_compress_backup_failure(
            name, _history(6), new_generation,
        ) == 1
        release_old_write.set()
        assert await old_record is None

    state = memory_server.gates._maint_state[name]
    assert state["compress_backup_fail_attempts"] == 1
    assert state["compress_backup_generation"] == list(new_generation)
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_reused_identity_replaces_stale_in_flight_backup(tmp_path):
    """A stale name-keyed task must not block the reused identity's fallback."""
    from app import memory_server
    from utils import recent_file

    name = "测试角色C-reused"
    path = tmp_path / "recent.json"
    path.write_text("[]", encoding="utf-8")
    old_generation = recent_file.capture_recent_generation(path)
    recent_file.activate_recent_paths([path])
    new_generation = recent_file.capture_recent_generation(path)

    old_task = asyncio.create_task(asyncio.sleep(30))
    memory_server.compress_backup_tasks[name] = old_task
    memory_server.review.compress_backup_task_generations[name] = old_generation

    async def _slow_compress(*args, **kwargs):
        await asyncio.sleep(30)

    fake_mgr = MagicMock()
    fake_mgr.compress_history = _slow_compress
    with patch.object(memory_server.runtime, "recent_history_manager", fake_mgr):
        await memory_server._on_compress_done(
            name,
            _history(6),
            ok=False,
            detailed=False,
            admission_generation=new_generation,
        )
        new_task = memory_server.compress_backup_tasks[name]
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(old_task, timeout=1)

    assert new_task is not old_task
    assert old_task.cancelled()
    assert memory_server.review.compress_backup_task_generations[name] == new_generation
    await _cleanup_task(new_task)
    memory_server.compress_backup_tasks.pop(name, None)
    memory_server.review.compress_backup_task_generations.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_private_persona_snapshot_participates_in_character_fence():
    """Its ensure path can save initialized or synchronized persona data."""
    from app import memory_server
    from starlette.responses import JSONResponse

    name = "私有快照围栏角色"
    runtime = memory_server.runtime
    held = memory_server.review._publication_held_derived_task_names
    held.discard(name)
    observed = []

    async def run(_request):
        observed.append(runtime._active_character_requests.get(name, 0))
        return JSONResponse({"status": "ok"})

    try:
        admitted = await runtime.character_publication_guard(
            _memory_server_request(f"/internal/memory/{name}/persona", "GET"), run
        )
        assert admitted.status_code == 200 and observed == [1]
        assert runtime._active_character_requests.get(name, 0) == 0
        held.add(name)
        blocked = AsyncMock(side_effect=AssertionError("snapshot reached while held"))
        response = await runtime.character_publication_guard(
            _memory_server_request(f"/internal/memory/{name}/persona", "GET"), blocked
        )
        assert response.status_code == 409
        blocked.assert_not_awaited()
    finally:
        held.discard(name)
