"""An old diary may finish for its original role, never for a replacement."""

import asyncio
from contextlib import asynccontextmanager, nullcontext
import json
import os
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import uvicorn

import config
from app.memory_server import external_import_routes, review, routes, runtime
from launcher_core._runtime_servers import _disable_uvicorn_signal_handlers
from main_routers import memory_router
from memory.external_import_target import ImportTargetChanged, resolve_import_target
from tests.unit.test_facts_archive_sharding import _make_fact_store
from utils import config_manager
from utils.http.internal_client import aclose_internal_http_client_current_loop
from utils.merged_runtime import bind_merged_runtime

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

NAME = "Synthetic"
OLD = "1" * 32
NEW = "2" * 32
LEGACY = "character_" + "3" * 32


def _request(**overrides):
    payload = {
        "character_name": NAME, "source_format": "openclaw",
        "files": [{"path": "workspace/memory/2026-07-12.md",
                   "content": "A fictional cat likes apricots."}],
        "acknowledge_warnings": True, **overrides,
    }
    return SimpleNamespace(json=AsyncMock(return_value=payload))


@pytest.fixture
def role(monkeypatch, tmp_path):
    store, manager = _make_fact_store(tmp_path)
    manager.get_runtime_config_path = lambda filename: tmp_path / filename
    registry = tmp_path / "characters.json"

    def publish(uid, *, legacy_id=None):
        reserved = {}
        if uid:
            reserved["character_uid"] = uid
        if legacy_id:
            reserved["character_id"] = legacy_id
        roles = {NAME: {"_reserved": reserved}} if reserved else {}
        registry.write_text(json.dumps({"猫娘": roles}), encoding="utf-8")

    publish(OLD)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: manager)
    monkeypatch.setattr(runtime, "_config_manager", manager)
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(external_import_routes, "_IMPORT_PROGRESS", {})
    monkeypatch.setattr(runtime, "fact_store", store)
    monkeypatch.setattr(runtime, "persona_manager", MagicMock())
    monkeypatch.setattr(routes, "_resolve_foreground_memory_language", AsyncMock(return_value="en"))
    extract = AsyncMock(return_value=[
        {"text": "A fictional cat likes apricots.", "entity": "master",
         "importance": 7, "source": "user_observation"}
    ])
    monkeypatch.setattr(store, "_allm_extract_facts", extract)
    return SimpleNamespace(
        publish=publish, registry=registry, manager=manager, extract=extract,
        directory=tmp_path / "memory" / NAME,
    )


@asynccontextmanager
async def _serve_memory(monkeypatch, *, merged):
    """Exercise the real internal client and ASGI middleware with a disposable listener."""
    monkeypatch.delenv("NEKO_MEMORY_TRANSPORT", raising=False)
    monkeypatch.delenv("NEKO_INTERNAL_HTTP_TRANSPORT", raising=False)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        monkeypatch.setattr(config, "MEMORY_SERVER_PORT", port)
        server = uvicorn.Server(uvicorn.Config(runtime.app, lifespan="off", log_config=None, access_log=False))
        _disable_uvicorn_signal_handlers(server)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("Memory listener stopped before readiness")
                    await asyncio.sleep(0.01)
            binding = bind_merged_runtime(
                [(runtime.app, port, "Memory")], {"Memory": server}, stopping=lambda: False,
            ) if merged else nullcontext()
            with binding as owner:
                if merged:
                    owner.mark_ready({"Memory": task})
                yield server
        finally:
            await aclose_internal_http_client_current_loop()
            server.should_exit = True
            await asyncio.wait_for(task, 5)


def _assert_rejected(role, response):
    assert response.status_code == 409
    assert json.loads(response.body)["error_code"] == "external_import_target_changed"
    assert not runtime._active_character_requests.get(NAME)
    assert NAME not in external_import_routes._IMPORT_PROGRESS
    role.extract.assert_not_awaited()
    assert not role.directory.exists()


@pytest.mark.parametrize("replacement", [None, NEW])
async def test_preview_does_not_follow_a_deleted_or_recreated_role(role, replacement):
    preview = await memory_router.preview_external_memory_import(_request(bind_target=True))
    assert preview["target_identity"] == OLD
    role.publish(replacement)
    response = await memory_router.commit_external_memory_import(_request(target_identity=preview["target_identity"]))
    _assert_rejected(role, response)


@pytest.mark.parametrize("merged", [True, False], ids=["direct", "http"])
@pytest.mark.parametrize("replaced", [True, False], ids=["replace_while_parsing", "same_role"])
async def test_legacy_client_binds_before_archive_parsing_on_both_transports(role, monkeypatch, merged, replaced):
    original = memory_router._prepare_external_import

    def parse(payload):
        # The two processes can observe different publications even with a
        # same-size, same-mtime registry and an unchanged display name.
        if replaced:
            stat = role.registry.stat()
            role.publish(NEW)
            os.utime(role.registry, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return original(payload)

    monkeypatch.setattr(memory_router, "_prepare_external_import", parse)
    async with _serve_memory(monkeypatch, merged=merged) as server:
        response = await memory_router.commit_external_memory_import(_request())
        assert server.server_state.total_requests == (0 if merged else 1)
    if replaced:
        _assert_rejected(role, response)
    else:
        assert response["success"] and response["added_facts"] == 1
        assert len(json.loads((role.directory / "facts.json").read_text(encoding="utf-8"))) == 1


@pytest.mark.parametrize("replacement", [None, NEW])
async def test_delayed_wire_request_after_restart_has_no_in_memory_claims(role, replacement):
    request = external_import_routes.ExternalMemoryImportRequest(
        character_name=NAME, target_identity=OLD, source_format="openclaw",
        imported_files=["MEMORY.md"], candidates=[{"target": "facts", "text": "An old note."}],
    )
    role.publish(replacement)
    response = await external_import_routes.import_external_markdown(request)
    _assert_rejected(role, response)


async def test_legacy_card_and_uid_backfill_preserve_the_same_identity(role):
    role.publish(None, legacy_id=LEGACY)
    preview = await memory_router.preview_external_memory_import(_request(bind_target=True))
    assert preview["target_identity"] == LEGACY
    role.publish(NEW, legacy_id=LEGACY)
    assert await resolve_import_target(role.manager, NAME, LEGACY) == NEW
    with pytest.raises(ImportTargetChanged):
        await resolve_import_target(role.manager, NAME, OLD)


async def test_storage_startup_refusal_is_not_a_changed_target(role, monkeypatch):
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", True)
    monkeypatch.setattr(runtime, "get_storage_startup_blocking_reason", lambda _: "synthetic")
    async with _serve_memory(monkeypatch, merged=True):
        response = await memory_router.commit_external_memory_import(_request())
    assert response.status_code == 409
    body = json.loads(response.body)
    assert body["success"] is False and body["error_code"] == "storage_startup_blocked"
    assert body["blocking_reason"] == "synthetic"
    role.extract.assert_not_awaited()
    assert not role.directory.exists()


async def test_bound_commit_cannot_silently_downgrade_to_a_name(role):
    for fields in ({"bind_target": True}, {"target_identity": None}, {"target_identity": ""}):
        _assert_rejected(role, await memory_router.commit_external_memory_import(_request(**fields)))


async def test_molili_sections_are_not_written_to_a_role_recreated_after_selection(role, monkeypatch):
    from main_routers.characters_router import crud

    role.publish(NEW)
    manager = role.manager
    manager.aload_characters = AsyncMock(return_value=json.loads(role.registry.read_text(encoding="utf-8")))
    manager.asave_characters = AsyncMock()
    monkeypatch.setattr(crud, "get_config_manager", lambda: manager)
    request = SimpleNamespace(
        headers={"X-Neko-Import-Target": OLD},
        json=AsyncMock(return_value={"设定": "An old profile."}),
    )
    _assert_rejected(role, await crud.update_catgirl(NAME, request))
    manager.asave_characters.assert_not_awaited()


async def test_legacy_internal_request_requires_a_published_target(role):
    role.publish(None)
    request = external_import_routes.ExternalMemoryImportRequest(
        character_name=NAME, source_format="openclaw", imported_files=["MEMORY.md"],
        candidates=[{"target": "facts", "text": "An old note."}],
    )
    _assert_rejected(role, await external_import_routes.import_external_markdown(request))
