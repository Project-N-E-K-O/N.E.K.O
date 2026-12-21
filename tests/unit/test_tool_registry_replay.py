"""Remote tool registrations survive a session-manager rebuild.

A character reload with no live session replaces the whole
``LLMSessionManager`` (``app/main_server/character_runtime.py``), and the new
manager's ``ToolRegistry`` only holds builtin tools. Plugins register once, at
plugin start, so before the ledger in ``main_routers.tool_router`` a saved API
config silently removed every plugin tool from every later session.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx2 as httpx
import pytest

from main_logic.tool_calling import ToolDefinition, ToolRegistry
from main_routers import tool_router as tr
from main_routers import tool_host_monitor as host_monitor


class _Mgr:
    """Minimal manager exposing the registry calls the router makes."""

    is_active = False
    is_starting = False
    websocket = None

    def __init__(self, name: str):
        self.lanlan_name = name
        self.tool_registry = ToolRegistry()

    async def register_tool_and_sync(self, tool, *, replace=True, owner_check=None):
        self.tool_registry.register(tool, replace=replace, owner_check=owner_check)

    async def unregister_tool_and_sync(self, name, *, owner_check=None):
        return self.tool_registry.unregister(name, owner_check=owner_check)

    async def clear_tools_and_sync(self, *, source=None):
        return self.tool_registry.clear(source=source)

    async def _sync_tools_to_active_session(self):
        return None

    def _fire_task(self, coro):
        coro.close()


@pytest.fixture(autouse=True)
def _clean_ledger():
    tr._remote_tool_ledger.clear()
    tr._consecutive_connect_failures.clear()
    yield
    tr._remote_tool_ledger.clear()
    tr._consecutive_connect_failures.clear()


def _use_managers(monkeypatch, *managers):
    mapping = {m.lanlan_name: m for m in managers}
    monkeypatch.setattr(tr, "get_session_manager", lambda: mapping)
    return mapping


async def _register(name, *, role=None, source="plugin:mc", description="", port=9001, host_id=None):
    return await tr.register_tool(
        tr.ToolRegisterRequest(
            name=name,
            description=description,
            callback_url=f"http://127.0.0.1:{port}/cb",
            role=role,
            source=source,
            host_instance_id=host_id,
            host_pid=1 if host_id else None,
            host_process_started_at=1 if host_id else None,
        )
    )


def _rebuilt(name):
    return _Mgr(name)


@pytest.mark.asyncio
async def test_host_probe_reclaims_tools_without_dispatch(monkeypatch):
    alpha, beta = _Mgr("Alpha"), _Mgr("Beta")
    _use_managers(monkeypatch, alpha, beta)
    await _register("shared", host_id="old")
    await _register("scoped", role="Beta", host_id="old")
    await _register("legacy")
    running = True
    requests = 0

    def health(request):
        nonlocal requests
        requests += 1
        if not running:
            raise httpx.ConnectError("host exited", request=request)
        return httpx.Response(200, json={"host_instance_id": "old"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as client:
        monkeypatch.setattr(host_monitor, "get_internal_http_client", lambda: client)
        monkeypatch.setattr(host_monitor, "_process_exited", lambda *_: not running)
        monitor = host_monitor.ToolHostMonitor(tr._registered_tool_hosts, tr._evict_tool_host)
        await monitor.probe_once()
        assert requests == 1
        running = False
        for _ in range(host_monitor._FAILURE_THRESHOLD - 1):
            await monitor.probe_once()
            assert beta.tool_registry.get("scoped") is not None
        await monitor.probe_once()

    for mgr in (alpha, beta):
        assert mgr.tool_registry.names() == ["legacy"]
        assert tr.replay_remote_tools(_rebuilt(mgr.lanlan_name), mgr.lanlan_name) == ["legacy"]


@pytest.mark.asyncio
async def test_old_host_probe_and_release_preserve_same_port_replacement(monkeypatch):
    alpha = _Mgr("Alpha")
    _use_managers(monkeypatch, alpha)
    await _register("shared", host_id="old")
    await _register("old_only", host_id="old")
    probing = asyncio.Event()
    replaced = asyncio.Event()

    async def health(request):
        probing.set()
        await replaced.wait()
        return httpx.Response(200, json={"host_instance_id": "new"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as client:
        monkeypatch.setattr(host_monitor, "get_internal_http_client", lambda: client)
        monkeypatch.setattr(host_monitor, "_process_exited", lambda *_: True)
        monitor = host_monitor.ToolHostMonitor(tr._registered_tool_hosts, tr._evict_tool_host)
        pending_probe = asyncio.create_task(monitor.probe_once())
        await asyncio.wait_for(probing.wait(), timeout=1)
        try:
            await _register("shared", host_id="new", description="replacement")
            await _register("new_only", host_id="new")
        finally:
            replaced.set()
            await pending_probe

    assert alpha.tool_registry.names() == ["shared", "new_only"]
    stale_unregistration = await tr.unregister_tool(tr.ToolUnregisterRequest(
        name="shared", expected_source="plugin:mc", expected_host_instance_id="old",
    ))
    assert stale_unregistration["removed"] is False
    # A delayed callback failure from before the restart must also be scoped
    # to the old host, even though it has the same source and callback address.
    tr._evict_dead_callback_origin("plugin:mc", "http://127.0.0.1:9001", "old")
    assert (await tr.release_tool_host(tr.ToolHostReleaseRequest(host_instance_id="old")))["removed"] == 0
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["shared", "new_only"]
    assert alpha.tool_registry.get("shared").description == "replacement"
    assert (await tr.release_tool_host(tr.ToolHostReleaseRequest(host_instance_id="new")))["removed"] == 2


@pytest.mark.asyncio
async def test_host_that_has_not_bound_yet_keeps_startup_registrations(monkeypatch):
    alpha = _Mgr("Alpha")
    _use_managers(monkeypatch, alpha)
    await _register("startup_tool", host_id="starting")

    def health(request):
        raise httpx.ConnectError("socket not bound", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as client:
        monkeypatch.setattr(host_monitor, "get_internal_http_client", lambda: client)
        loop = asyncio.get_running_loop()

        def process_exited(*_):
            with pytest.raises(RuntimeError, match="no running event loop"):
                asyncio.get_running_loop()
            assert loop.is_running()
            return False

        monkeypatch.setattr(host_monitor, "_process_exited", process_exited)
        monitor = host_monitor.ToolHostMonitor(tr._registered_tool_hosts, tr._evict_tool_host)
        for _ in range(host_monitor._FAILURE_THRESHOLD + 1):
            await monitor.probe_once()
    assert alpha.tool_registry.get("startup_tool") is not None


@pytest.mark.asyncio
async def test_never_confirmed_host_is_reclaimed_after_startup_grace(monkeypatch):
    # An embedded host that stopped before its first probe and failed to
    # release leaves an instance that never answered /health while the shared
    # process keeps running; once the grace period ends it must be reclaimed.
    alpha = _Mgr("Alpha")
    _use_managers(monkeypatch, alpha)
    await _register("stale_only", host_id="stale")
    await _register("fresh_only", host_id="fresh", port=9002)

    def health(request):
        if request.url.port == 9002:
            return httpx.Response(200, json={"host_instance_id": "fresh"})
        raise httpx.ConnectError("listener stopped", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as client:
        monkeypatch.setattr(host_monitor, "get_internal_http_client", lambda: client)
        monkeypatch.setattr(host_monitor, "_process_exited", lambda *_: False)
        monitor = host_monitor.ToolHostMonitor(tr._registered_tool_hosts, tr._evict_tool_host)
        for _ in range(host_monitor._FAILURE_THRESHOLD + 1):
            await monitor.probe_once()
        assert alpha.tool_registry.get("stale_only") is not None
        for state in monitor._probes.values():
            state.first_probed_at -= host_monitor._STARTUP_GRACE
        for _ in range(host_monitor._FAILURE_THRESHOLD):
            await monitor.probe_once()

    assert alpha.tool_registry.names() == ["fresh_only"]
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["fresh_only"]


@pytest.mark.asyncio
async def test_rebuilt_manager_gets_global_remote_tool_back(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"), _Mgr("Beta"))
    result = await _register("minecraft_task", description="act in game")
    assert result["ok"] is True

    fresh = _rebuilt("Alpha")
    assert fresh.tool_registry.names() == []
    assert tr.replay_remote_tools(fresh, "Alpha") == ["minecraft_task"]

    tool = fresh.tool_registry.get("minecraft_task")
    assert tool is not None and tool.handler is None
    assert tool.description == "act in game"
    assert tool.metadata["callback_url"] == "http://127.0.0.1:9001/cb"
    assert tool.metadata["source"] == "plugin:mc"
    # Without a bound dispatcher the replayed remote tool would fail at call time.
    assert fresh.tool_registry._remote_dispatcher is tr._remote_dispatch


@pytest.mark.asyncio
async def test_unregistered_tool_is_not_replayed(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"))
    await _register("minecraft_task")
    await tr.unregister_tool(tr.ToolUnregisterRequest(name="minecraft_task", role=None))

    fresh = _rebuilt("Alpha")
    assert tr.replay_remote_tools(fresh, "Alpha") == []
    assert fresh.tool_registry.names() == []


@pytest.mark.asyncio
async def test_role_scoped_registration_replays_only_to_that_role(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"), _Mgr("Beta"))
    await _register("scoped_tool", role="Alpha")

    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["scoped_tool"]
    assert tr.replay_remote_tools(_rebuilt("Beta"), "Beta") == []


@pytest.mark.asyncio
async def test_role_scoped_unregister_of_global_tool_only_skips_that_role(monkeypatch):
    alpha, beta = _Mgr("Alpha"), _Mgr("Beta")
    _use_managers(monkeypatch, alpha, beta)
    await _register("minecraft_task")
    await tr.unregister_tool(tr.ToolUnregisterRequest(name="minecraft_task", role="Alpha"))

    # Mirrors the live registries: Alpha lost it, Beta still has it.
    assert alpha.tool_registry.names() == []
    assert beta.tool_registry.names() == ["minecraft_task"]
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == []
    assert tr.replay_remote_tools(_rebuilt("Beta"), "Beta") == ["minecraft_task"]

    # A new global registration applies to every role again.
    await _register("minecraft_task")
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["minecraft_task"]


@pytest.mark.asyncio
async def test_clear_by_source_is_mirrored_globally_and_per_role(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"), _Mgr("Beta"))
    await _register("mc_a", source="plugin:mc")
    await _register("mc_b", source="plugin:mc")
    await _register("other", source="plugin:other")

    await tr.clear_tools(tr.ToolClearRequest(source="plugin:mc", role="Alpha"))
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["other"]
    assert tr.replay_remote_tools(_rebuilt("Beta"), "Beta") == ["mc_a", "mc_b", "other"]

    await tr.clear_tools(tr.ToolClearRequest(source="plugin:mc", role=None))
    assert tr.replay_remote_tools(_rebuilt("Beta"), "Beta") == ["other"]


@pytest.mark.asyncio
async def test_dead_plugin_eviction_also_drops_ledger_entries(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"))
    await _register("dead_a", source="plugin:dead", port=9999)
    await _register("alive_same_source", source="plugin:dead", port=9998)
    await _register("other_plugin", source="plugin:other", port=9999)

    tr._evict_dead_callback_origin("plugin:dead", tr._callback_origin("http://127.0.0.1:9999/cb"))

    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == [
        "alive_same_source",
        "other_plugin",
    ]


@pytest.mark.asyncio
async def test_registration_with_no_manager_is_not_ledgered(monkeypatch):
    _use_managers(monkeypatch)
    result = await _register("minecraft_task")
    assert result["ok"] is False
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == []


@pytest.mark.asyncio
async def test_registration_that_fails_to_sync_is_still_ledgered(monkeypatch):
    class _SyncFails(_Mgr):
        async def register_tool_and_sync(self, tool, *, replace=True, owner_check=None):
            # The real mixin writes the registry before the wire sync raises.
            self.tool_registry.register(tool, replace=replace, owner_check=owner_check)
            raise RuntimeError("session.update failed")

    broken = _SyncFails("Alpha")
    _use_managers(monkeypatch, broken)
    result = await _register("minecraft_task")

    assert result["ok"] is False
    assert broken.tool_registry.names() == ["minecraft_task"]
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["minecraft_task"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "order, winner",
    [(("Alpha", None), "global"), ((None, "Alpha"), "scoped")],
)
async def test_replay_keeps_last_writer_wins(monkeypatch, order, winner):
    _use_managers(monkeypatch, _Mgr("Alpha"))
    for role in order:
        await _register("t", role=role, description="scoped" if role else "global")

    fresh = _rebuilt("Alpha")
    tr.replay_remote_tools(fresh, "Alpha")
    assert fresh.tool_registry.get("t").description == winner


@pytest.mark.asyncio
async def test_re_registration_moves_entry_to_the_end(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"))
    await _register("first")
    await _register("second")
    await _register("first", description="updated")

    fresh = _rebuilt("Alpha")
    assert tr.replay_remote_tools(fresh, "Alpha") == ["second", "first"]
    assert fresh.tool_registry.get("first").description == "updated"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["unregister", "clear"])
async def test_rejected_request_leaves_ledger_untouched(monkeypatch, kind):
    from fastapi import HTTPException

    _use_managers(monkeypatch, _Mgr("Alpha"))
    await _register("t")
    await _register("scoped", role="Alpha")
    before = {k: set(v.excluded_roles) for k, v in tr._remote_tool_ledger.items()}

    with pytest.raises(HTTPException) as exc_info:
        if kind == "unregister":
            await tr.unregister_tool(tr.ToolUnregisterRequest(name="t", role="Ghost"))
        else:
            await tr.clear_tools(tr.ToolClearRequest(source="plugin:mc", role="Ghost"))

    assert exc_info.value.status_code == 404
    assert {k: set(v.excluded_roles) for k, v in tr._remote_tool_ledger.items()} == before
    # A manager built later for that name still gets the global tool.
    assert tr.replay_remote_tools(_rebuilt("Ghost"), "Ghost") == ["t"]


async def _clear(source, role=None):
    await tr.clear_tools(tr.ToolClearRequest(source=source, role=role))


async def _evict(source, port):
    tr._evict_dead_callback_origin(source, tr._callback_origin(f"http://127.0.0.1:{port}/cb"))


_SHADOW_SCENARIOS = {
    # Global registration overwrites the scoped copy, then the global one is cleared.
    "global_over_scoped_then_clear": (
        [("Alpha", "plugin:a", 9001), (None, "plugin:b", 9002)],
        lambda: _clear("plugin:b"),
    ),
    # Same source, two origins: the overwriting global origin dies.
    "global_over_scoped_then_evict": (
        [("Alpha", "plugin:x", 9001), (None, "plugin:x", 9002)],
        lambda: _evict("plugin:x", 9002),
    ),
    # Scoped registration overwrites Alpha's global copy, then the scoped one is cleared.
    "scoped_over_global_then_clear": (
        [(None, "plugin:b", 9002), ("Alpha", "plugin:a", 9001)],
        lambda: _clear("plugin:a"),
    ),
    # Scoped registration overwrites Alpha's global copy, then its origin dies.
    "scoped_over_global_then_evict": (
        [(None, "plugin:x", 9002), ("Alpha", "plugin:x", 9001)],
        lambda: _evict("plugin:x", 9001),
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", sorted(_SHADOW_SCENARIOS))
async def test_overwritten_registration_is_not_resurrected(monkeypatch, scenario):
    registrations, removal = _SHADOW_SCENARIOS[scenario]
    live = {"Alpha": _Mgr("Alpha"), "Beta": _Mgr("Beta")}
    _use_managers(monkeypatch, *live.values())
    for role, source, port in registrations:
        await _register("t", role=role, source=source, port=port, description=f"{role}/{source}")
    await removal()

    for name, mgr in live.items():
        fresh = _rebuilt(name)
        tr.replay_remote_tools(fresh, name)
        # A rebuild must reproduce exactly what the live registry holds.
        assert [
            (t.name, t.description, t.metadata["callback_url"]) for t in fresh.tool_registry.all()
        ] == [
            (t.name, t.description, t.metadata["callback_url"]) for t in mgr.tool_registry.all()
        ], name


@pytest.mark.asyncio
async def test_forget_role_drops_scoped_entries_and_exclusions(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"), _Mgr("Beta"))
    await _register("global_tool")
    await _register("scoped_tool", role="Alpha")
    await tr.unregister_tool(tr.ToolUnregisterRequest(name="global_tool", role="Alpha"))
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["scoped_tool"]

    tr.forget_role("Alpha")

    # An unrelated character reusing the name starts like any new character.
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["global_tool"]
    assert tr.replay_remote_tools(_rebuilt("Beta"), "Beta") == ["global_tool"]


@pytest.mark.asyncio
async def test_character_slot_removal_forgets_role_in_ledger(monkeypatch):
    from app.main_server import character_runtime

    name = "NekoToolLedgerRemoved"
    _use_managers(monkeypatch, _Mgr(name), _Mgr("Beta"))
    await _register("global_tool")
    await _register("scoped_tool", role=name)
    await tr.unregister_tool(tr.ToolUnregisterRequest(name="global_tool", role=name))

    role = SimpleNamespace(
        websocket_lock=asyncio.Lock(),
        session_manager=None,
        sync_message_queue=SimpleNamespace(empty=lambda: True),
        sync_task=None,
    )
    monkeypatch.setitem(character_runtime.role_state, name, role)

    await character_runtime._unregister_and_cleanup_character_slot(name)

    assert name not in character_runtime.role_state
    assert tr.replay_remote_tools(_rebuilt(name), name) == ["global_tool"]


def test_replay_ignores_manager_without_registry():
    tr._ledger_record(ToolDefinition(name="t", description=""), None)
    assert tr.replay_remote_tools(SimpleNamespace(), "Alpha") == []


@pytest.mark.asyncio
async def test_character_rebuild_replays_remote_tools(monkeypatch):
    """The rebuild branch of ``_init_character_resources`` must replay the ledger."""
    from app.main_server import character_runtime, voice_identity_runtime

    name = "NekoToolReplayRebuild"

    class _OldManager(_Mgr):
        user_language = None

        def shutdown(self):
            return None

    class _NewManager(_Mgr):
        def __init__(self, queue, character_name, prompt):
            super().__init__(character_name)
            self.websocket_lock = None

    old_mgr = _OldManager(name)
    _use_managers(monkeypatch, old_mgr)
    await _register("minecraft_task")
    assert old_mgr.tool_registry.names() == ["minecraft_task"]

    async def _noop(*_args, **_kwargs):
        return True

    async def _run_connector(*_args, **_kwargs):
        await asyncio.Event().wait()

    async def _refresh_globals():
        return None

    role = SimpleNamespace(
        websocket_lock=asyncio.Lock(),
        session_manager=old_mgr,
        sync_task=None,
        sync_message_queue=SimpleNamespace(empty=lambda: True),
    )
    monkeypatch.setitem(character_runtime.role_state, name, role)
    monkeypatch.setattr(character_runtime, "character_prompt", {name: "prompt"})
    monkeypatch.setattr(character_runtime, "master_name", "Master")
    monkeypatch.setattr(character_runtime.core, "LLMSessionManager", _NewManager)
    monkeypatch.setattr(character_runtime.cross_server, "run_sync_connector", _run_connector)
    monkeypatch.setattr(character_runtime, "_refresh_character_globals", _refresh_globals)
    monkeypatch.setattr(voice_identity_runtime, "register_voice_identity_manager", _noop)
    monkeypatch.setattr(voice_identity_runtime, "unregister_voice_identity_manager", _noop)

    try:
        await character_runtime._init_character_resources(name, False)
        new_mgr = role.session_manager
        assert isinstance(new_mgr, _NewManager)
        assert new_mgr is not old_mgr
        assert new_mgr.tool_registry.names() == ["minecraft_task"]
        assert new_mgr.tool_registry._remote_dispatcher is tr._remote_dispatch
    finally:
        task = role.sync_task
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                # The connector stub is cancelled on purpose; how it ends is not
                # under test, only that no task outlives the test.
                pass


@pytest.mark.asyncio
async def test_foreign_registration_and_unregister_preserve_replay_owner(monkeypatch):
    alpha = _Mgr("Alpha")
    _use_managers(monkeypatch, alpha)
    await _register("owned", source="plugin:a")
    result = await _register("owned", source="plugin:b")
    assert result["ok"] is False
    result = await tr.unregister_tool(tr.ToolUnregisterRequest(name="owned", expected_source="plugin:b"))
    assert result["refused_roles"]
    fresh = _rebuilt("Alpha")
    tr.replay_remote_tools(fresh, "Alpha")
    assert fresh.tool_registry.get("owned").metadata["source"] == "plugin:a"
    assert alpha.tool_registry.get("owned").metadata["source"] == "plugin:a"


@pytest.mark.asyncio
async def test_concurrent_foreign_registration_cannot_replace_reserved_owner(monkeypatch):
    entered = asyncio.Event()
    resume = asyncio.Event()

    class _Slow(_Mgr):
        async def register_tool_and_sync(self, tool, *, replace=True, owner_check=None):
            self.tool_registry.register(tool, replace=replace, owner_check=owner_check)
            entered.set()
            await resume.wait()

    alpha = _Slow("Alpha")
    _use_managers(monkeypatch, alpha, _Mgr("Beta"))
    first = asyncio.create_task(_register("owned", source="plugin:a"))
    await entered.wait()
    result = await _register("owned", source="plugin:b")
    resume.set()
    await first
    assert result["ok"] is False
    fresh = _rebuilt("Beta")
    tr.replay_remote_tools(fresh, "Beta")
    assert fresh.tool_registry.get("owned").metadata["source"] == "plugin:a"


@pytest.mark.asyncio
async def test_replayed_tool_keeps_its_registration_id(monkeypatch):
    """A rebuilt manager gets the tool back with the same registration_id,
    so an unregister targeting that registration still matches it."""
    _use_managers(monkeypatch, _Mgr("Alpha"))
    result = await tr.register_tool(tr.ToolRegisterRequest(
        name="minecraft_task", description="", callback_url="http://127.0.0.1:9001/cb",
        source="plugin:mc", registration_id="reg-1",
    ))
    assert result["registration_id"] == "reg-1"

    fresh = _rebuilt("Alpha")
    assert tr.replay_remote_tools(fresh, "Alpha") == ["minecraft_task"]
    assert fresh.tool_registry.get("minecraft_task").metadata["registration_id"] == "reg-1"

    # The rebuilt manager is now the live one.
    _use_managers(monkeypatch, fresh)
    removed = await tr.unregister_tool(tr.ToolUnregisterRequest(
        name="minecraft_task", expected_source="plugin:mc", expected_registration_id="reg-1",
    ))
    assert removed["removed"] is True and removed["refused_roles"] == []
    assert fresh.tool_registry.get("minecraft_task") is None
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == []


@pytest.mark.asyncio
async def test_replay_after_a_newer_registration_keeps_refusing_the_old_id(monkeypatch):
    _use_managers(monkeypatch, _Mgr("Alpha"))
    for rid in ("reg-1", "reg-2"):
        await tr.register_tool(tr.ToolRegisterRequest(
            name="minecraft_task", description="", callback_url="http://127.0.0.1:9001/cb",
            source="plugin:mc", registration_id=rid,
        ))
    fresh = _rebuilt("Alpha")
    tr.replay_remote_tools(fresh, "Alpha")
    assert fresh.tool_registry.get("minecraft_task").metadata["registration_id"] == "reg-2"
    _use_managers(monkeypatch, fresh)

    late = await tr.unregister_tool(tr.ToolUnregisterRequest(
        name="minecraft_task", expected_source="plugin:mc", expected_registration_id="reg-1",
    ))
    assert late["removed"] is False
    assert late["refused_roles"] == [
        {"role": "Alpha", "owned_by": "plugin:mc", "reason": "different registration", "registration_id": "reg-2"},
    ]
    assert fresh.tool_registry.get("minecraft_task").metadata["registration_id"] == "reg-2"
    assert tr.replay_remote_tools(_rebuilt("Alpha"), "Alpha") == ["minecraft_task"]


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_role", [None, "Alpha"])
async def test_live_registration_refused_before_mutating_or_replaying(monkeypatch, initial_role):
    alpha, beta = _Mgr("Alpha"), _Mgr("Beta")
    _use_managers(monkeypatch, alpha, beta)
    accepted = await _register("kept", role=initial_role, description="original")
    assert accepted["ok"]
    alpha.session = SimpleNamespace(_is_openai_live=True)
    denied = await _register("new", role="Alpha")
    assert not denied["ok"] and denied["failed_roles"][0]["role"] == "Alpha"
    assert alpha.tool_registry.get("new") is None
    # A separate role can register. Rebuilding Alpha must not install Beta's tool.
    shared = await _register("kept", description="replacement")
    assert shared["affected_roles"] == ["Beta"]
    assert shared["failed_roles"][0]["role"] == "Alpha"
    rebuilt = _rebuilt("Alpha")
    assert tr.replay_remote_tools(rebuilt, "Alpha") == ["kept"]
    assert rebuilt.tool_registry.get("kept").description == "original"
    assert alpha.tool_registry.get("kept").description == "original"
    assert beta.tool_registry.get("kept").description == "replacement"
    alpha.session = None
    retried = await _register("new", role="Alpha")
    assert retried["ok"]
