"""The confirmed callback must never fall back to ordinary name-only dispatch."""

import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
import pytest

from main_logic import live_plugin
from main_logic.tool_calling import ToolCall
from main_routers import tool_router
from plugin.core.state import state
from plugin.server.messaging import llm_tool_registry as registry
from plugin.server.routes import llm_tools
from tests.unit.test_tool_observability import _asgi_client, _Session
from utils import tool_registration_credential


@asynccontextmanager
async def _services(monkeypatch, managers, *, old_service=False):
    main, service = FastAPI(), FastAPI()
    main.include_router(tool_router.router)
    if old_service:
        # This service understands only the original name-based callback.
        service.post("/api/llm-tools/callback/{plugin_id}/{tool_name}")(llm_tools.llm_tool_callback)
    else:
        service.include_router(llm_tools.router)
    for manager in managers.values():
        manager.session = SimpleNamespace(_is_openai_live=True, supports_live_plugin_proposals=True)
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: managers)
    monkeypatch.setattr(tool_router, "_remote_tool_ledger", {})
    monkeypatch.setattr(tool_router, "_withdrawn_registrations", tool_router.TTLCache(maxsize=4096, ttl=300))
    monkeypatch.setattr(tool_registration_credential, "_token", "test-token")
    monkeypatch.setattr(registry, "_tool_host_instance", registry._ToolHostInstance("host-A", 123, 1.0))
    monkeypatch.setattr(registry, "_plugin_tools", defaultdict(dict))
    monkeypatch.setattr(registry, "_resolve_tool_permission_summary", lambda *_: ([], "safe"))
    original = SimpleNamespace(trigger=AsyncMock(return_value="ok"))
    monkeypatch.setattr(state, "plugin_hosts", {"demo": original})
    async with _asgi_client(main) as central, _asgi_client(service) as plugin:
        monkeypatch.setattr(registry, "_get_http_client", lambda: central)
        monkeypatch.setattr(tool_router, "_get_http_client", lambda: plugin)
        yield original


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "ok", "host_restart", "registration", "plugin_restart", "old_service", "normal_replay",
    "wrong_card", "legacy_registration",
])
async def test_live_confirmed_dispatch_checks_both_ends(monkeypatch, case):
    manager = _Session()
    replacement = SimpleNamespace(trigger=AsyncMock(return_value="wrong"))
    async with _services(monkeypatch, {"Demo": manager}, old_service=case == "old_service") as original:
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=1, registration_id="original", live_handler_id="handler",
        )
        registered = manager.tool_registry.get("save")
        assert live_plugin._eligible(registered)
        call = ToolCall(name="save", call_id="one", arguments={"title": "blue"})
        if case == "normal_replay":
            rebuilt = _Session()
            assert tool_router.replay_remote_tools(rebuilt, "Demo") == ["save"]
            result = await rebuilt.tool_registry.execute(call)
        else:
            call.provider_meta["live_confirmation"] = ("host-A", "original")
            call.provider_meta["live_role"] = "Demo"
            if case == "registration":
                registry._plugin_tools["demo"]["save"]["registration_id"] = "different"
            elif case == "host_restart":
                registry._tool_host_instance.instance_id = "host-B"
            elif case == "plugin_restart":
                state.plugin_hosts["demo"] = replacement
            elif case == "wrong_card":
                call.provider_meta["live_confirmation"] = ("host-A", "previous")
            elif case == "legacy_registration":
                registered.metadata.pop("live_confirmation", None)
                assert not live_plugin._eligible(registered)
            result = await manager.tool_registry.execute(call)
        if case in ("ok", "normal_replay"):
            assert not result.is_error
            original.trigger.assert_awaited_once()
            expected = {"title": "blue"}
            if case == "ok":
                expected["_ctx"] = {"_live_handler_id": "handler"}
            assert original.trigger.await_args.args[1] == expected
        else:
            assert result.is_error
            original.trigger.assert_not_called()
        replacement.trigger.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("global_first", [False, True])
async def test_live_confirmations_for_two_roles(monkeypatch, global_first):
    managers = {role: _Session(role) for role in ("A", "B")}
    async with _services(monkeypatch, managers) as host:
        async def register(role, registration, timeout):
            await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={},
                timeout_seconds=timeout, registration_id=registration, role=role,
                live_handler_id="handler",
            )

        async def confirm(role, tool, expected_timeout=None):
            registration = tool.metadata["registration_id"]
            call = ToolCall(
                name="save", call_id="test", arguments={"title": role},
                provider_meta={"live_confirmation": ("host-A", registration), "live_role": role},
            )
            host.trigger.reset_mock()
            result = await tool_router._remote_dispatch(call, tool.metadata)
            if expected_timeout is None:
                assert result.is_error
                host.trigger.assert_not_called()
            else:
                assert not result.is_error, result.error_message
                host.trigger.assert_awaited_once()
                assert host.trigger.await_args.args[2] == expected_timeout

        await register(None if global_first else "A", "first", 10)
        first = managers["A"].tool_registry.get("save")
        await register("B", "second", 20)
        second = managers["B"].tool_registry.get("save")
        await confirm("A", first, 10)
        await confirm("B", second, 20)
        await confirm("B", first)  # A global definition may have been shadowed in B.

        await register("B", "replacement", 30)
        replacement = managers["B"].tool_registry.get("save")
        await confirm("B", second)
        await confirm("B", replacement, 30)
        await confirm("A", first, 10)
        await registry.unregister_remote_tool(
            plugin_id="demo", name="save", role="B", expected_registration_id="replacement",
        )
        await confirm("B", replacement)
        await confirm("B", first)  # Removing B must not resurrect the original definition.
        await confirm("A", first, 10)

        await register(None, "global", 40)
        await confirm("A", first)
        current = managers["B"].tool_registry.get("save")
        await confirm("B", current, 40)
        await registry.clear_plugin_tools("demo", role="A")
        await confirm("A", current)
        await confirm("B", current, 40)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same", "replace_in_queue", "replace_entry", "lost_reply", "old_sdk"])
async def test_live_binding_at_plugin_execution(monkeypatch, case):
    import logging

    from plugin.core.entry_executor import EntryExecutor, execute_entry_command
    from plugin.core.host import _collect_entry_tables
    from plugin.sdk.plugin import NekoPluginBase, neko_plugin
    from tests.unit.test_plugin_llm_tool_sdk import _make_plugin_ctx

    calls = []

    @neko_plugin
    class Demo(NekoPluginBase):
        pass

    ctx = _make_plugin_ctx()
    plugin = Demo(ctx)

    def install(label):
        async def save(**kwargs):
            calls.append((label, kwargs))
            return "ok"

        plugin.register_llm_tool(name="save", description="test", handler=save, parameters={})
        while not ctx.message_queue.empty():
            msg = ctx.message_queue.get_nowait()
            if msg.get("type") == "LLM_TOOL_REGISTER":
                return msg
        raise AssertionError("Missing SDK registration")

    message = install("original")
    if case == "old_sdk":
        message.pop("live_handler_id", None)
    fields = registry.parse_register_request(message)
    manager = _Session()
    entries, metadata, events = _collect_entry_tables(plugin)

    def refresh():
        for table, current in zip((entries, metadata, events), _collect_entry_tables(plugin)):
            table.clear()
            table.update(current)

    executor = EntryExecutor(
        plugin_id=plugin.plugin_id, context=ctx, instance=plugin, entries=entries,
        metadata=metadata, events=events, default_timeout=5.0, refresh=refresh,
        should_persist=lambda _: False, persist=None, logger=logging.getLogger(__name__),
    )

    async def trigger(entry_id, arguments, timeout):
        if case == "replace_in_queue":
            # The host accepted the old call, but the child has not selected a handler yet.
            assert plugin.unregister_llm_tool("save")
            install("replacement")
        elif case == "replace_entry":
            async def other(**kwargs):
                calls.append(("replacement", kwargs))

            assert plugin.unregister_dynamic_entry(entry_id)
            plugin.register_dynamic_entry(entry_id, handler=other)
        reply = await execute_entry_command(executor, {
            "type": "TRIGGER", "req_id": "one", "entry_id": entry_id,
            "args": arguments, "timeout": timeout,
        })
        if not reply["success"]:
            raise RuntimeError(reply["error"]["message"])
        return reply["data"]

    async with _services(monkeypatch, {"Demo": manager}) as host:
        host.trigger.side_effect = trigger
        if case == "lost_reply":
            post = registry._post_register

            async def lose_reply(*args, **kwargs):
                await post(*args, **kwargs)
                raise registry.RemoteToolError("reply lost", code="timeout")

            monkeypatch.setattr(registry, "_post_register", lose_reply)
            monkeypatch.setattr(registry, "_remove_registration", AsyncMock(return_value=False))
            with pytest.raises(registry.RemoteToolError, match="reply lost"):
                await registry.register_remote_tool(plugin_id="demo", **fields)
        else:
            await registry.register_remote_tool(plugin_id="demo", **fields)

        tool = manager.tool_registry.get("save")
        call = ToolCall(name="save", call_id="one", arguments={"title": "blue"})
        if case == "old_sdk":
            assert not live_plugin._eligible(tool)
        else:
            call.provider_meta.update(live_role="Demo", live_confirmation=live_plugin._binding(tool))
        result = await manager.tool_registry.execute(call)
        if case in ("replace_in_queue", "replace_entry"):
            assert calls == []
            assert result.is_error
            assert "Tool registration changed" in str(result.output)
        else:
            assert not result.is_error, result.error_message
            assert calls == [("original", {"title": "blue"})]

@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [False, True])
async def test_live_registration_before_host_publication(monkeypatch, replacement):
    class StartupChannel:
        async def send_plugin_response(self, response):
            return None

    manager = _Session()
    async with _services(monkeypatch, {"Demo": manager}) as original:
        channel = StartupChannel()
        original.comm_manager = channel
        monkeypatch.setattr(state, "get_downlink_sender", lambda _: channel.send_plugin_response)
        state.plugin_hosts.pop("demo")
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=10, registration_id="early", live_handler_id="handler",
        )
        tool = manager.tool_registry.get("save")
        assert live_plugin._eligible(tool)
        host = SimpleNamespace(trigger=AsyncMock(), comm_manager=StartupChannel()) if replacement else original
        state.plugin_hosts["demo"] = host
        call = ToolCall(name="save", call_id="one", arguments={},
                        provider_meta={"live_confirmation": ("host-A", "early"), "live_role": "Demo"})
        result = await manager.tool_registry.execute(call)
        assert result.is_error is replacement
        assert host.trigger.await_count == int(not replacement)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["sync_failed", "all_sync_failed", "refused", "lost"])
@pytest.mark.parametrize("handler", [None, "same-handler"])
async def test_live_global_registration_preserves_actual_role_owners(monkeypatch, case, handler):
    managers = {role: _Session(role) for role in ("A", "B")}
    lost = case == "lost"
    async with _services(monkeypatch, managers) as host:
        async def register(number, timeout):
            return await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={},
                timeout_seconds=timeout, registration_id=number, live_handler_id=handler,
            )

        await register("first", 90)
        if case == "refused" or lost:
            managers["B"].session.supports_live_plugin_proposals = False
        else:
            managers["B"]._sync_tools_to_active_session = AsyncMock(side_effect=RuntimeError("sync failed"))
        if case == "all_sync_failed":
            managers["A"]._sync_tools_to_active_session = AsyncMock(side_effect=RuntimeError("sync failed"))
        old = managers["A"].tool_registry.get("save")
        if lost:
            post = registry._post_register

            async def lose(*args, **kwargs):
                await post(*args, **kwargs)
                raise registry.RemoteToolError("reply lost", code="timeout")

            monkeypatch.setattr(registry, "_post_register", lose)
            monkeypatch.setattr(registry, "_remove_registration", AsyncMock(return_value=False))
        if lost or case == "all_sync_failed":
            with pytest.raises(registry.RemoteToolError):
                await register("second", 45)
        else:
            reply = await register("second", 45)
            failed = next(r for r in reply["failed_roles"] if r["role"] == "B")
            assert failed.get("registration_id") == ("second" if case == "sync_failed" else None)

        stale = ToolCall(name="save", call_id="stale", arguments={},
                         provider_meta={"live_confirmation": ("host-A", "first"), "live_role": "A"})
        assert (await tool_router._remote_dispatch(stale, old.metadata)).is_error
        host.trigger.assert_not_called()
        for role in ("A", "B"):
            rebuilt = _Session(role)
            assert tool_router.replay_remote_tools(rebuilt, role) == ["save"]
            registration = "first" if role == "B" and (case == "refused" or lost) else "second"
            expected = 90 if registration == "first" else 45
            assert rebuilt.tool_registry.get("save").metadata["registration_id"] == registration
            call = ToolCall(name="save", call_id=role, arguments={},
                            provider_meta={"live_confirmation": ("host-A", registration), "live_role": role})
            host.trigger.reset_mock()
            result = await rebuilt.tool_registry.execute(call)
            if handler is None:
                assert result.is_error
                host.trigger.assert_not_called()
            else:
                assert not result.is_error, result.error_message
                assert host.trigger.await_args.args[2] == expected
            ordinary = ToolCall(name="save", call_id="ordinary", arguments={})
            result = await rebuilt.tool_registry.execute(ordinary)
            assert not result.is_error, result.error_message
            assert host.trigger.await_args.args[2] == expected


@pytest.mark.asyncio
async def test_live_different_registration_refusal_preserves_only_that_role(monkeypatch):
    managers = {role: _Session(role) for role in ("A", "B")}
    async with _services(monkeypatch, managers) as host:
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=10, registration_id="original", live_handler_id="handler",
        )
        # A late register reached main but its local acknowledgement did not.
        await tool_router.register_tool(tool_router.ToolRegisterRequest(
            name="save", source="plugin:demo", description="second", role="B", parameters={},
            callback_url=registry.build_callback_url("demo", "save"),
            host_instance_id="host-A", host_pid=123, host_process_started_at=1,
            registration_id="other", live_confirmation=True,
        ))
        response = await registry.unregister_remote_tool(
            plugin_id="demo", name="save", expected_registration_id="original",
        )
        assert response["refused_roles"][0]["reason"] == "different registration"
        assert registry.has_plugin_tool("demo", "save")
        assert registry.confirmed_tool_binding("demo", "save", "A", "original", host) is None
        assert registry.confirmed_tool_binding("demo", "save", "B", "original", host) is None
        assert registry.confirmed_tool_binding("demo", "save", "B", "other", host) is None
        result = await managers["B"].tool_registry.execute(ToolCall(name="save", arguments={}, call_id="text"))
        assert not result.is_error
        await registry.unregister_remote_tool(
            plugin_id="demo", name="save", role="B", expected_registration_id="other",
        )
        assert not registry.has_plugin_tool("demo", "save")


@pytest.mark.asyncio
@pytest.mark.parametrize("global_first", [True, False])
@pytest.mark.parametrize("live_sdk", [True, False])
async def test_ordinary_callback_uses_its_own_registration_timeout(monkeypatch, global_first, live_sdk):
    managers = {role: _Session(role) for role in ("A", "B", "C")}
    async with _services(monkeypatch, managers) as host:
        async def register(role, registration, timeout):
            await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={},
                timeout_seconds=timeout, registration_id=registration, role=role,
                live_handler_id="handler" if live_sdk else None,
            )

        await register(None if global_first else "A", "first", 90)
        await register("B", "second", 10)

        async def ordinary_call(role, expected):
            # Rebuilt text sessions share each role's registrations, not Live consent.
            session = _Session(role)
            assert tool_router.replay_remote_tools(session, role) == ["save"]
            host.trigger.reset_mock()
            result = await session.tool_registry.execute(ToolCall(
                name="save", arguments={"title": "draft"}, call_id="ordinary",
            ))
            assert not result.is_error, result.error_message
            host.trigger.assert_awaited_once_with("__llm_tool__save", {"title": "draft"}, expected)

        await ordinary_call("A", 90)
        await ordinary_call("B", 10)
        if global_first:
            await ordinary_call("C", 90)
        else:
            assert tool_router.replay_remote_tools(_Session("C"), "C") == []

        await registry.unregister_remote_tool(
            plugin_id="demo", name="save", role="B", expected_registration_id="second",
        )
        await ordinary_call("A", 90)
        assert tool_router.replay_remote_tools(_Session("B"), "B") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [90, 45])
async def test_ordinary_timeout_during_registration_sync(monkeypatch, seconds):
    manager = _Session("A")
    async with _services(monkeypatch, {"A": manager}) as host:
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=90, registration_id="first",
        )
        observed = []

        async def during_sync(**_):
            # Main has published its definition. The registration HTTP response
            # cannot reach the plugin until this sync returns.
            result = await manager.tool_registry.execute(ToolCall(name="save", arguments={}, call_id="ordinary"))
            observed.append((result.is_error, host.trigger.await_args.args[2]))

        manager._sync_tools_to_active_session = during_sync
        await registry.register_remote_tool(
            plugin_id="demo", name="save", description="test", parameters={},
            timeout_seconds=seconds, registration_id="second",
        )
        assert observed == [(False, seconds)]
        assert registry.get_plugin_tool_timeout("demo", "save", "first") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [None, "same-handler"])
async def test_ordinary_timeout_after_repeated_lost_replies(monkeypatch, handler):
    managers = {role: _Session(role) for role in ("A", "B", "C")}
    async with _services(monkeypatch, managers) as host:
        async def register(number, timeout):
            await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={},
                timeout_seconds=timeout, registration_id=number, live_handler_id=handler,
            )

        await register("first", 90)
        post = registry._post_register

        async def lose(*args, **kwargs):
            await post(*args, **kwargs)
            raise registry.RemoteToolError("reply lost", code="timeout")

        with monkeypatch.context() as patch:
            patch.setattr(registry, "_post_register", lose)
            patch.setattr(registry, "_remove_registration", AsyncMock(return_value=False))
            for role, number, seconds in (("B", "second", 40), ("C", "third", 20)):
                managers[role].session.supports_live_plugin_proposals = False
                with pytest.raises(registry.RemoteToolError):
                    await register(number, seconds)

        # The ordinary timeout history must not extend Live confirmation.
        assert registry.confirmed_tool_binding("demo", "save", "B", "first", host) is None
        for role, expected in (("A", 20), ("C", 40), ("B", 90)):
            rebuilt = _Session(role)
            assert tool_router.replay_remote_tools(rebuilt, role) == ["save"]
            result = await rebuilt.tool_registry.execute(ToolCall(name="save", arguments={}, call_id=role))
            assert not result.is_error
            assert host.trigger.await_args.args[2] == expected

        await registry.unregister_remote_tool(
            plugin_id="demo", name="save", expected_registration_id="third",
        )
        # Only C's prior binding is still known. Recover B's timeout without
        # manufacturing Live consent for the older ID reported by main.
        for role, number, expected in (("B", "first", 90), ("C", "second", 40)):
            rebuilt = _Session(role)
            assert tool_router.replay_remote_tools(rebuilt, role) == ["save"]
            result = await rebuilt.tool_registry.execute(ToolCall(name="save", arguments={}, call_id=role))
            assert not result.is_error
            assert host.trigger.await_args.args[2] == expected
            host.trigger.reset_mock()
            result = await rebuilt.tool_registry.execute(ToolCall(
                name="save", arguments={}, call_id="live",
                provider_meta={"live_confirmation": ("host-A", number), "live_role": role},
            ))
            allowed = role == "C" and handler is not None
            assert result.is_error is not allowed
            assert host.trigger.await_count == int(allowed)
        assert registry.get_plugin_tool_timeout("demo", "save", "third") is None
        for manager in managers.values():
            manager.session.supports_live_plugin_proposals = True
        await register("clean", 15)
        for number in ("first", "second", "third"):
            assert registry.get_plugin_tool_timeout("demo", "save", number) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", [None, "registered-handler"])
async def test_failed_first_notification_does_not_enable_callbacks(monkeypatch, handler):
    from plugin.core.communication import PluginCommunicationResourceManager as Comm

    manager = _Session("A")
    async with _services(monkeypatch, {"A": manager}) as host:
        manager.session = None
        manager._sync_tools_to_active_session = AsyncMock(side_effect=RuntimeError("sync failed"))
        await Comm._handle_llm_tool_register(SimpleNamespace(plugin_id="demo", logger=Mock()), {
            "type": "LLM_TOOL_REGISTER", "plugin_id": "demo", "name": "save", "description": "test",
            "parameters": {}, "registration_id": "first", "timeout_seconds": 45, "live_handler_id": handler,
        })
        manager._sync_tools_to_active_session.assert_awaited()
        assert manager.tool_registry.get("save") is None
        assert tool_router.replay_remote_tools(_Session("A"), "A") == []
        assert not registry.has_plugin_tool("demo", "save")
        assert registry.confirmed_tool_binding("demo", "save", "A", "first", host) is None
        host.trigger.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["global", "new_role", "restored", "newer_live"])
async def test_cancelled_registration_cannot_arrive_after_withdrawal(monkeypatch, case):
    managers = {role: _Session(role) for role in ("A", "B")}
    role = None if case == "global" else "B"
    async with _services(monkeypatch, managers) as host:
        async def register(target, number, seconds):
            return await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={}, role=target,
                timeout_seconds=seconds, registration_id=number, live_handler_id="handler-" + number,
            )

        await register("A" if case == "new_role" else role, "first", 90)
        original = registry._post_register
        if case == "restored":
            async def lost(*args, **kwargs):
                with pytest.raises(registry.RemoteToolError, match="rejected"):
                    await original(*args, **kwargs)
                raise registry.RemoteToolError("lost rejection", code="timeout")

            managers["B"].session.supports_live_plugin_proposals = False
            with monkeypatch.context() as patch:
                patch.setattr(registry, "_post_register", lost)
                patch.setattr(registry, "_remove_registration", AsyncMock(return_value=False))
                with pytest.raises(registry.RemoteToolError, match="lost rejection"):
                    await register(role, "second", 40)
            managers["B"].session.supports_live_plugin_proposals = True

        late = []

        async def delay(*args, **kwargs):
            late.append((args, kwargs))
            raise asyncio.CancelledError

        with monkeypatch.context() as patch:
            patch.setattr(registry, "_post_register", delay)
            with pytest.raises(asyncio.CancelledError):
                await register(role, "late", 45)

        if case == "newer_live":
            await register(role, "final", 60)
        args, kwargs = late.pop()
        with pytest.raises(registry.RemoteToolError, match="rejected"):
            await original(*args, **kwargs)
        assert registry.get_plugin_tool_timeout("demo", "save", "late") is None
        assert registry.confirmed_tool_binding("demo", "save", "B", "late", host) is None
        if case == "new_role":
            assert managers["B"].tool_registry.get("save") is None
            assert tool_router.replay_remote_tools(_Session("B"), "B") == []

        surviving_role = "A" if case == "new_role" else "B"
        active, seconds = ("final", 60) if case == "newer_live" else ("first", 90)
        rebuilt = _Session(surviving_role)
        assert tool_router.replay_remote_tools(rebuilt, surviving_role) == ["save"]
        for manager in (managers[surviving_role], rebuilt):
            assert manager.tool_registry.get("save").metadata["registration_id"] == active
            result = await manager.tool_registry.execute(ToolCall(name="save", arguments={}, call_id="ordinary"))
            assert not result.is_error
            assert host.trigger.await_args.args[2] == seconds
        if case == "newer_live":
            confirmed = ToolCall(
                name="save", call_id="confirmed", arguments={},
                provider_meta={"live_confirmation": ("host-A", "final"), "live_role": "B"},
            )
            result = await rebuilt.tool_registry.execute(confirmed)
            assert not result.is_error
            assert host.trigger.await_args.args[1]["_ctx"]["_live_handler_id"] == "handler-final"
            assert host.trigger.await_args.args[2] == 60


@pytest.mark.asyncio
@pytest.mark.parametrize("global_first", [False, True])
async def test_live_rejected_role_refresh_with_lost_reply(monkeypatch, global_first):
    managers = {role: _Session(role) for role in ("A", "B")}
    async with _services(monkeypatch, managers) as host:
        async def register(role, number, seconds):
            await registry.register_remote_tool(
                plugin_id="demo", name="save", description="test", parameters={}, role=role,
                registration_id=number, live_handler_id="handler-" + number, timeout_seconds=seconds,
            )

        await register(None if global_first else "B", "first", 90)
        await register("A", "peer", 20)
        original = registry._post_register

        async def lose_rejection(*args, **kwargs):
            with pytest.raises(registry.RemoteToolError, match="rejected"):
                await original(*args, **kwargs)
            raise registry.RemoteToolError("lost rejection", code="timeout")

        managers["B"].session.supports_live_plugin_proposals = False
        with monkeypatch.context() as patch:
            patch.setattr(registry, "_post_register", lose_rejection)
            patch.setattr(registry, "_remove_registration", AsyncMock(return_value=False))
            with pytest.raises(registry.RemoteToolError, match="lost rejection"):
                await register("B", "unconfirmed", 40)
        managers["B"].session.supports_live_plugin_proposals = True

        for role, number, seconds in (("A", "peer", 20), ("B", "first", 90)):
            rebuilt = _Session(role)
            assert tool_router.replay_remote_tools(rebuilt, role) == ["save"]
            host.trigger.reset_mock()
            result = await rebuilt.tool_registry.execute(ToolCall(
                name="save", arguments={}, call_id=role,
                provider_meta={"live_confirmation": ("host-A", number), "live_role": role},
            ))
            assert not result.is_error, result.error_message
            host.trigger.assert_awaited_once()
            assert host.trigger.await_args.args[1]["_ctx"]["_live_handler_id"] == "handler-" + number
            assert host.trigger.await_args.args[2] == seconds
        assert registry.confirmed_tool_binding("demo", "save", "B", "peer", host) is None
        assert registry.confirmed_tool_binding("demo", "save", "B", "first", object()) is None
        await register("B", "final", 30)
        assert registry.confirmed_tool_binding("demo", "save", "B", "first", host) is None
