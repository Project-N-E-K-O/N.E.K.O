"""Unit tests for read-only tool permission summary and execution observation."""
from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry, ToolResult
from main_routers import tool_router
from utils import tool_registration_credential as credential


class _Session(ToolCallingMixin):
    def __init__(self, name: str = "Demo") -> None:
        self.lanlan_name = name
        self.tool_registry = ToolRegistry()

    async def _sync_tools_to_active_session(self, *, raise_on_failure: bool = False) -> None:
        return None

    def _fire_task(self, coro) -> None:
        coro.close()


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


@pytest.fixture
def capture_tool_exec_logs():
    from main_logic import tool_calling

    handler = _ListHandler()
    target_logger = tool_calling.logger
    old_level = target_logger.level
    if old_level == logging.NOTSET or old_level > logging.INFO:
        target_logger.setLevel(logging.INFO)
    target_logger.addHandler(handler)
    try:
        yield handler.messages
    finally:
        target_logger.removeHandler(handler)
        target_logger.setLevel(old_level)


@pytest.fixture
def main_app(monkeypatch: pytest.MonkeyPatch):
    session = _Session("Demo")
    monkeypatch.setattr(tool_router, "get_session_manager", lambda: {"Demo": session})
    monkeypatch.setattr(credential, "_token", "test-tool-token")
    saved_ledger = dict(tool_router._remote_tool_ledger)
    tool_router._remote_tool_ledger.clear()
    app = FastAPI()
    app.include_router(tool_router.router)
    try:
        yield app, session
    finally:
        tool_router._remote_tool_ledger.clear()
        tool_router._remote_tool_ledger.update(saved_ledger)


def _asgi_client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50123)),
        base_url="http://127.0.0.1:48911",
    )


def test_ipc_payload_includes_narrowed_permissions_only_when_set():
    from plugin.sdk.plugin.llm_tool import LlmToolMeta

    inherited = LlmToolMeta(name="t_inherit", description="d")
    assert "permissions" not in inherited.to_ipc_payload(plugin_id="demo")

    narrowed = LlmToolMeta(
        name="t_narrow",
        description="d",
        permissions=("system.network:connect",),
    )
    payload = narrowed.to_ipc_payload(plugin_id="demo")
    assert payload["permissions"] == ["system.network:connect"]

    empty_narrow = LlmToolMeta(name="t_empty", description="d", permissions=())
    assert empty_narrow.to_ipc_payload(plugin_id="demo")["permissions"] == []


def test_parse_register_request_permissions_normalization_and_validation(caplog):
    from plugin.server.messaging.llm_tool_registry import parse_register_request

    base = {"name": "demo_tool", "description": "desc"}
    assert "permissions" not in parse_register_request(base)
    assert "permissions" not in parse_register_request({**base, "permissions": None})

    parsed = parse_register_request({
        **base,
        "permissions": ("system.fs:read", "system.network:connect", "system.fs:read"),
    })
    assert parsed["permissions"] == ["system.fs:read", "system.network:connect"]

    parsed_empty = parse_register_request({**base, "permissions": []})
    assert parsed_empty["permissions"] == []

    for bad_value in ("system.fs:read", 123, ["system.fs:read", 42]):
        invalid = parse_register_request({**base, "permissions": bad_value})
        assert "permissions" not in invalid


@pytest.mark.parametrize(
    ("toml_body", "narrowed", "expected_perms", "expected_tier"),
    [
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.fs:read"]\nreason = "read"\n'
            '[permissions.ask."system.network:connect"]\nreason = "net"\n'
            '[permissions.ask."plugin_sdk.models:invoke"]\nreason = "llm"\n',
            None,
            ["system.network:connect", "system.fs:read", "plugin_sdk.models:invoke"],
            "high",
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.network:connect"]\nreason = "net"\n'
            '[permissions.ask."plugin_sdk.models:invoke"]\nreason = "llm"\n',
            ["plugin_sdk.models:invoke"],
            ["plugin_sdk.models:invoke"],
            "low",
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.network:connect"]\nreason = "net"\n',
            [],
            [],
            "safe",
        ),
        (
            '[plugin]\nid = "demo"\n[permissions]\n',
            None,
            [],
            "safe",
        ),
        (
            '[plugin]\nid = "demo"\n',
            None,
            None,
            None,
        ),
        (
            '[plugin]\nid = "demo"\n[permissions.require."unknown.perm:do"]\nreason = "x"\n',
            None,
            None,
            None,
        ),
        (
            '[plugin]\nid = "demo"\npermissions = "bad"\n',
            None,
            None,
            None,
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.network:connect"]\n'
            '[permissions.ask."plugin_sdk.models:invoke"]\nreason = "llm"\n',
            None,
            None,
            None,
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.network:connect"]\nreason = "net"\n'
            '[permissions.ask."system.network:connect"]\n',
            [],
            None,
            None,
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.fs:read"]\nreason = "read"\nextra = "ignored"\n',
            None,
            ["system.fs:read"],
            "medium",
        ),
        (
            '[plugin]\nid = "demo"\n'
            '[permissions.require."system.network:connect"]\nreason = "net"\n',
            ["system.fs:write"],
            ["system.network:connect"],
            "high",
        ),
    ],
)
def test_resolve_tool_permission_summary_cases(
    tmp_path, monkeypatch, toml_body, narrowed, expected_perms, expected_tier,
):
    from plugin.core.state import state
    from plugin.server.messaging.llm_tool_registry import _resolve_tool_permission_summary

    manifest = tmp_path / "plugin.toml"
    manifest.write_text(toml_body, encoding="utf-8")
    monkeypatch.setattr(state, "plugins", {"demo": {"config_path": str(manifest)}})
    monkeypatch.setattr(state, "plugin_hosts", {})

    perms, tier = _resolve_tool_permission_summary("demo", narrowed)
    assert perms == expected_perms
    assert tier == expected_tier


def test_resolve_tool_permission_summary_falls_back_to_host_and_handles_missing_file(tmp_path, monkeypatch):
    from plugin.core.state import state
    from plugin.server.messaging.llm_tool_registry import _resolve_tool_permission_summary

    manifest = tmp_path / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo_host"\n'
        '[permissions.require."system.fs:read"]\nreason = "r"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(state, "plugins", {})
    monkeypatch.setattr(state, "plugin_hosts", {"demo_host": SimpleNamespace(config_path=manifest)})
    assert _resolve_tool_permission_summary("demo_host", None) == (["system.fs:read"], "medium")

    manifest.unlink()
    assert _resolve_tool_permission_summary("demo_host", None) == (None, None)

    manifest.write_text("[invalid toml", encoding="utf-8")
    assert _resolve_tool_permission_summary("demo_host", None) == (None, None)

    other = tmp_path / "other.toml"
    other.write_text(
        '[plugin]\nid = "demo_host"\n'
        '[permissions.require."system.fs:read"]\nreason = "r"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(state, "plugin_hosts", {"demo_host": SimpleNamespace(config_path=other)})
    assert _resolve_tool_permission_summary("demo_host", None) == (None, None)


@pytest.mark.asyncio
async def test_register_remote_tool_succeeds_when_permission_summary_raises(main_app, monkeypatch):
    from plugin.core.communication import PluginCommunicationResourceManager
    from plugin.server.application.plugins import project_sources
    from plugin.server.messaging import llm_tool_registry
    from plugin.server.messaging.handlers.llm_tools import handle_llm_tool_register

    app, _session = main_app
    monkeypatch.setattr(project_sources, "plugin_in_development", lambda _pid: False)

    errors = iter([TimeoutError("plugins read lock busy"), RuntimeError("unexpected parser crash")])

    def _boom(_plugin_id, _narrowed):
        raise next(errors)

    monkeypatch.setattr(llm_tool_registry, "_resolve_tool_permission_summary", _boom)

    sent_payloads: list[dict] = []
    real_post_register = llm_tool_registry._post_register

    async def _recording_post_register(httpx_mod, client, url, payload, *, plugin_id, name):
        sent_payloads.append(dict(payload))
        return await real_post_register(httpx_mod, client, url, payload, plugin_id=plugin_id, name=name)

    monkeypatch.setattr(llm_tool_registry, "_post_register", _recording_post_register)

    shared_client = _asgi_client(app)
    monkeypatch.setattr(llm_tool_registry, "_get_http_client", lambda: shared_client)
    monkeypatch.setattr(llm_tool_registry, "_main_server_base_url", lambda: "http://127.0.0.1:48911")

    try:
        comm = PluginCommunicationResourceManager.__new__(PluginCommunicationResourceManager)
        comm.plugin_id = "plugin_busy"
        comm.logger = logging.getLogger("test.comm")
        await comm._handle_llm_tool_register({
            "type": "LLM_TOOL_REGISTER",
            "plugin_id": "plugin_busy",
            "name": "tool_notify_ok",
            "description": "notification tool",
            "parameters": {"type": "object", "properties": {}},
        })

        rpc_out = await handle_llm_tool_register(
            SimpleNamespace(from_plugin="plugin_busy"),
            {
                "type": "LLM_TOOL_REGISTER_REQUEST",
                "name": "tool_rpc_ok",
                "description": "rpc tool",
                "parameters": {"type": "object", "properties": {}},
                "registration_id": "reg_busy_1",
            },
        )
        assert rpc_out["ok"] is True

        assert len(sent_payloads) == 2
        for sent in sent_payloads:
            assert "permissions" not in sent
            assert "risk_tier" not in sent

        resp = await shared_client.get("/api/tools")
        assert resp.status_code == 200
        tools = {item["name"]: item for item in resp.json()["tools_by_role"]["Demo"]}
        assert tools["tool_notify_ok"]["permissions"] is None
        assert tools["tool_notify_ok"]["risk_tier"] is None
        assert tools["tool_rpc_ok"]["permissions"] is None
        assert tools["tool_rpc_ok"]["risk_tier"] is None
    finally:
        await llm_tool_registry.clear_plugin_tools("plugin_busy")
        await shared_client.aclose()


@pytest.mark.asyncio
async def test_register_remote_tool_aborts_before_send_if_stopped_during_summary(monkeypatch):
    from plugin.server.messaging import llm_tool_registry

    plugin_id = "plugin_stopping_during_summary"
    posted: list[dict] = []

    def _summary_during_stop(pid, _narrowed):
        llm_tool_registry._stop_generations[pid] = llm_tool_registry._stop_generations.get(pid, 0) + 1
        return ["system.fs:read"], "medium"

    async def _unexpected_post(*args, **kwargs):
        posted.append({"args": args, "kwargs": kwargs})
        return {"ok": True}

    monkeypatch.setattr(llm_tool_registry, "_resolve_tool_permission_summary", _summary_during_stop)
    monkeypatch.setattr(llm_tool_registry, "_post_register", _unexpected_post)

    try:
        with pytest.raises(llm_tool_registry.RemoteToolError) as exc_info:
            await llm_tool_registry.register_remote_tool(
                plugin_id=plugin_id,
                name="late_tool",
                description="stopped mid-summary",
                parameters={"type": "object", "properties": {}},
                timeout_seconds=10.0,
            )
        assert exc_info.value.code == "plugin_stopped"
        assert posted == []
        assert "late_tool" not in llm_tool_registry._plugin_tools.get(plugin_id, {})
    finally:
        llm_tool_registry._stop_generations.pop(plugin_id, None)
        llm_tool_registry._plugin_tools.pop(plugin_id, None)


@pytest.mark.asyncio
async def test_register_remote_tool_end_to_end_surfaces_permissions_and_replay(
    tmp_path, main_app, monkeypatch,
):
    from plugin.core.communication import PluginCommunicationResourceManager
    from plugin.core.state import state
    from plugin.server.messaging import llm_tool_registry
    from plugin.server.messaging.handlers.llm_tools import handle_llm_tool_register
    from plugin.server.application.plugins import project_sources

    app, session = main_app
    session.tool_registry.register(ToolDefinition(
        name="recall_memory",
        description="builtin",
        handler=lambda _args: "ok",
        metadata={"source": "builtin"},
    ))

    manifest_a = tmp_path / "a" / "plugin.toml"
    manifest_a.parent.mkdir()
    manifest_a.write_text(
        '[plugin]\nid = "plugin_a"\n'
        '[permissions.require."system.network:connect"]\nreason = "net"\n'
        '[permissions.ask."plugin_sdk.models:invoke"]\nreason = "llm"\n',
        encoding="utf-8",
    )
    manifest_legacy = tmp_path / "legacy" / "plugin.toml"
    manifest_legacy.parent.mkdir()
    manifest_legacy.write_text('[plugin]\nid = "plugin_legacy"\n', encoding="utf-8")

    monkeypatch.setattr(
        state,
        "plugins",
        {
            "plugin_a": {"config_path": str(manifest_a)},
            "plugin_legacy": {"config_path": str(manifest_legacy)},
        },
    )
    monkeypatch.setattr(state, "plugin_hosts", {})
    monkeypatch.setattr(project_sources, "plugin_in_development", lambda _pid: False)

    shared_client = _asgi_client(app)
    monkeypatch.setattr(llm_tool_registry, "_get_http_client", lambda: shared_client)
    monkeypatch.setattr(llm_tool_registry, "_main_server_base_url", lambda: "http://127.0.0.1:48911")

    try:
        # Path 1: notification IPC handler (PluginCommunicationResourceManager)
        comm = PluginCommunicationResourceManager.__new__(PluginCommunicationResourceManager)
        comm.plugin_id = "plugin_a"
        comm.logger = logging.getLogger("test.comm")
        await comm._handle_llm_tool_register({
            "type": "LLM_TOOL_REGISTER",
            "plugin_id": "plugin_a",
            "name": "tool_narrowed",
            "description": "narrowed tool",
            "parameters": {"type": "object", "properties": {}},
            "permissions": ["plugin_sdk.models:invoke"],
        })

        # Path 2: async request-response RPC handler
        rpc_out = await handle_llm_tool_register(
            SimpleNamespace(from_plugin="plugin_a"),
            {
                "type": "LLM_TOOL_REGISTER_REQUEST",
                "name": "tool_full",
                "description": "full tool",
                "parameters": {"type": "object", "properties": {}},
                "registration_id": "reg_full_1",
            },
        )
        assert rpc_out["ok"] is True

        # Legacy plugin without [permissions] table omits permissions and risk_tier (never "safe").
        legacy_out = await handle_llm_tool_register(
            SimpleNamespace(from_plugin="plugin_legacy"),
            {
                "type": "LLM_TOOL_REGISTER_REQUEST",
                "name": "tool_legacy",
                "description": "legacy tool",
                "parameters": {"type": "object", "properties": {}},
                "registration_id": "reg_legacy_1",
            },
        )
        assert legacy_out["ok"] is True

        resp = await shared_client.get("/api/tools")
        assert resp.status_code == 200
        tools = {item["name"]: item for item in resp.json()["tools_by_role"]["Demo"]}

        assert tools["recall_memory"]["permissions"] is None
        assert tools["recall_memory"]["risk_tier"] is None
        assert tools["tool_narrowed"]["permissions"] == ["plugin_sdk.models:invoke"]
        assert tools["tool_narrowed"]["risk_tier"] == "low"
        assert tools["tool_full"]["permissions"] == [
            "system.network:connect",
            "plugin_sdk.models:invoke",
        ]
        assert tools["tool_full"]["risk_tier"] == "high"
        assert tools["tool_legacy"]["permissions"] is None
        assert tools["tool_legacy"]["risk_tier"] is None

        rebuilt = _Session("Demo")
        replayed = tool_router.replay_remote_tools(rebuilt, "Demo")
        assert set(replayed) == {"tool_narrowed", "tool_full", "tool_legacy"}
        replayed_full = rebuilt.tool_registry.get("tool_full")
        assert replayed_full is not None
        assert replayed_full.metadata["permissions"] == [
            "system.network:connect",
            "plugin_sdk.models:invoke",
        ]
        assert replayed_full.metadata["risk_tier"] == "high"
    finally:
        async with llm_tool_registry._lock:
            llm_tool_registry._plugin_tools.pop("plugin_a", None)
            llm_tool_registry._plugin_tools.pop("plugin_legacy", None)
        await shared_client.aclose()


def test_tool_register_request_rejects_invalid_permissions_and_risk_tier():
    base = {
        "name": "valid_tool",
        "callback_url": "http://127.0.0.1:48916/api/llm-tools/callback/p/t",
    }

    req = tool_router.ToolRegisterRequest(
        **base,
        permissions=["system.fs:read", "system.fs:read"],
        risk_tier="medium",
    )
    assert req.permissions == ["system.fs:read"]
    assert req.risk_tier == "medium"

    with pytest.raises(ValidationError):
        tool_router.ToolRegisterRequest(**base, risk_tier="critical")

    with pytest.raises(ValidationError):
        tool_router.ToolRegisterRequest(**base, permissions=["bad permission!"])

    with pytest.raises(ValidationError):
        tool_router.ToolRegisterRequest(**base, permissions=[f"perm_{i}" for i in range(65)])


@pytest.mark.asyncio
async def test_llm_tool_callback_strips_forged_ctx_keys(monkeypatch):
    from plugin.server.routes import llm_tools as callback

    trigger = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(
        callback,
        "state",
        SimpleNamespace(
            acquire_plugin_hosts_read_lock=nullcontext,
            plugin_hosts={"demo": SimpleNamespace(trigger=trigger)},
        ),
    )
    monkeypatch.setattr(callback, "has_plugin_tool", lambda *_: True)
    monkeypatch.setattr(callback, "get_plugin_tool_timeout", lambda *_: 10.0)

    body = {
        "name": "act",
        "call_id": "call-spoof",
        "arguments": {
            "q": "hi",
            "_ctx": {
                "host_reply": {"token": "spoofed"},
                "lanlan_name": "spoofed-role",
                "run_id": "spoofed-run",
                "entry_timeout": 999.0,
            },
        },
    }
    res = await callback.llm_tool_callback("demo", "act", body)
    assert res["is_error"] is False
    delivered = trigger.call_args.args[1]
    assert delivered["q"] == "hi"
    assert delivered["_ctx"] == {"channel": "chat_tool"}


@pytest.mark.asyncio
async def test_tool_registry_execute_emits_privacy_safe_observation_logs(capture_tool_exec_logs):
    secret_arg = "SECRET_ARG_VALUE_XYZ"
    secret_raw = "SECRET_RAW_JSON_XYZ"
    secret_out = "SECRET_OUTPUT_VALUE_XYZ"
    secret_err = "SECRET_EXCEPTION_DETAIL_XYZ"

    reg = ToolRegistry(
        remote_dispatcher=AsyncMock(
            return_value=ToolResult(
                call_id="c_remote_err",
                name="remote_err",
                output={"detail": secret_out},
                is_error=True,
                error_message=secret_err,
            )
        )
    )

    reg.register(
        ToolDefinition(
            name="local_ok",
            description="ok",
            handler=lambda _args: {"reply": secret_out},
            metadata={"source": "builtin", "risk_tier": "low"},
        )
    )
    reg.register(
        ToolDefinition(
            name="local_err_env",
            description="env error",
            handler=lambda _args: {"output": secret_out, "is_error": True, "error": secret_err},
            metadata={"source": "builtin"},
        )
    )
    reg.register(
        ToolDefinition(
            name="local_boom",
            description="raises",
            handler=lambda _args: (_ for _ in ()).throw(RuntimeError(secret_err)),
            metadata={"source": "plugin:demo", "risk_tier": "high"},
        )
    )
    reg.register(
        ToolDefinition(
            name="local_cancel",
            description="cancels",
            handler=lambda _args: (_ for _ in ()).throw(asyncio.CancelledError()),
            metadata={"source": "builtin"},
        )
    )
    reg.register(
        ToolDefinition(
            name="remote_err",
            description="remote error",
            handler=None,
            metadata={"source": "plugin:demo", "risk_tier": "medium"},
        )
    )

    r_ok = await reg.execute(
        ToolCall(
            name="local_ok",
            arguments={"text": secret_arg},
            raw_arguments=secret_raw,
            call_id="cid\r\ninjected",
        )
    )
    assert r_ok.is_error is False

    r_env_err = await reg.execute(ToolCall(name="local_err_env", arguments={"text": secret_arg}, call_id="c2"))
    assert r_env_err.is_error is True

    r_boom = await reg.execute(ToolCall(name="local_boom", arguments={"text": secret_arg}, call_id="c3"))
    assert r_boom.is_error is True

    with pytest.raises(asyncio.CancelledError):
        await reg.execute(ToolCall(name="local_cancel", arguments={"text": secret_arg}, call_id="c4"))

    r_remote_err = await reg.execute(ToolCall(name="remote_err", arguments={"text": secret_arg}, call_id="c5"))
    assert r_remote_err.is_error is True

    r_missing = await reg.execute(
        ToolCall(name="ghost\x85line\u2028sep\u2029end", arguments={"text": secret_arg}, call_id="c6")
    )
    assert r_missing.is_error is True

    reg_no_disp = ToolRegistry()
    reg_no_disp.register(ToolDefinition(name="r_only", description="remote", handler=None, metadata={"source": "plugin:x"}))
    r_no_disp = await reg_no_disp.execute(ToolCall(name="r_only", arguments={"text": secret_arg}, call_id="c7"))
    assert r_no_disp.is_error is True

    exec_logs = [m for m in capture_tool_exec_logs if m.startswith("[tool_exec] ")]
    assert len(exec_logs) == 7

    assert "tool=local_ok source=builtin kind=local risk_tier=low outcome=ok " in exec_logs[0]
    assert "call_id=cid_injected" in exec_logs[0]
    assert "tool=local_err_env source=builtin kind=local risk_tier=- outcome=error " in exec_logs[1]
    assert "tool=local_boom source=plugin:demo kind=local risk_tier=high outcome=exception " in exec_logs[2]
    assert "error_type=RuntimeError" in exec_logs[2]
    assert "tool=local_cancel source=builtin kind=local risk_tier=- outcome=cancelled " in exec_logs[3]
    assert "tool=remote_err source=plugin:demo kind=remote risk_tier=medium outcome=error " in exec_logs[4]
    assert "tool=ghost_line_sep_end source=- kind=unknown risk_tier=- outcome=not_registered " in exec_logs[5]
    assert "tool=r_only source=plugin:x kind=remote risk_tier=- outcome=no_dispatcher " in exec_logs[6]

    for line in exec_logs:
        for forbidden_sep in ("\n", "\r", "\x85", "\u2028", "\u2029"):
            assert forbidden_sep not in line
        for secret in (secret_arg, secret_raw, secret_out, secret_err):
            assert secret not in line


def _make_observability_plugin_ctx(tmp_path, toml_body: str):
    import queue

    from plugin.core.context import PluginContext

    manifest = tmp_path / "plugin.toml"
    manifest.write_text(toml_body, encoding="utf-8")
    return manifest, PluginContext(
        plugin_id="demo",
        config_path=manifest,
        logger=logging.getLogger("test_tool_observability"),
        status_queue=queue.Queue(),
        message_queue=queue.Queue(),
    )


def _drain_ipc_messages(ctx) -> list[dict]:
    msgs: list[dict] = []
    while not ctx.message_queue.empty():
        msgs.append(ctx.message_queue.get_nowait())
    return msgs


def test_llm_tool_notification_paths_export_entry_hook_permissions(tmp_path, monkeypatch):
    from plugin.core.state import state
    from plugin.sdk.plugin import NekoPluginBase, before_entry, llm_tool, neko_plugin
    from plugin.sdk.plugin.llm_tool import LLM_TOOL_META_ATTR
    from plugin.server.messaging.llm_tool_registry import (
        _resolve_tool_permission_summary,
        parse_register_request,
    )

    toml_body = (
        '[plugin]\nid = "demo"\n'
        '[permissions.require."system.fs:read"]\nreason = "read"\n'
        '[permissions.ask."system.network:connect"]\nreason = "net"\n'
    )
    manifest, ctx = _make_observability_plugin_ctx(tmp_path, toml_body)
    monkeypatch.setattr(state, "plugins", {"demo": {"config_path": str(manifest)}})
    monkeypatch.setattr(state, "plugin_hosts", {})

    @neko_plugin
    class _HookedPlugin(NekoPluginBase):
        @before_entry(target="*", permissions=["system.network:connect"])
        async def guard(self, **_):
            return None

        @llm_tool(name="hooked_tool", description="hooked", permissions=[])
        async def hooked_tool(self, **_):
            return "ok"

    plugin = _HookedPlugin(ctx)
    assert plugin.register_llm_tool(
        name="sync_hooked",
        description="sync hooked",
        parameters=None,
        handler=lambda **_: "ok",
        permissions=[],
    ) is True

    reg_msgs = [
        m for m in _drain_ipc_messages(ctx) if m.get("type") == "LLM_TOOL_REGISTER"
    ]
    by_name = {m["name"]: m for m in reg_msgs}
    assert set(by_name) == {"hooked_tool", "sync_hooked"}
    assert by_name["hooked_tool"]["permissions"] == ["system.network:connect"]
    assert by_name["sync_hooked"]["permissions"] == ["system.network:connect"]

    parsed = parse_register_request(by_name["hooked_tool"])
    assert parsed["permissions"] == ["system.network:connect"]
    perms, risk_tier = _resolve_tool_permission_summary("demo", parsed["permissions"])
    assert perms == ["system.network:connect"]
    assert risk_tier == "high"

    # Shared decorator metadata on the class must not be mutated per instance.
    assert getattr(_HookedPlugin.hooked_tool, LLM_TOOL_META_ATTR).permissions == ()


@pytest.mark.asyncio
async def test_register_llm_tool_async_exports_entry_hook_permissions_and_releases_on_error(
    tmp_path, monkeypatch,
):
    from plugin.core.state import state
    from plugin.sdk.plugin import NekoPluginBase, before_entry, neko_plugin
    from plugin.server.messaging.llm_tool_registry import _resolve_tool_permission_summary

    toml_body = (
        '[plugin]\nid = "demo"\n'
        '[permissions.require."system.fs:read"]\nreason = "read"\n'
        '[permissions.ask."system.network:connect"]\nreason = "net"\n'
    )
    manifest, ctx = _make_observability_plugin_ctx(tmp_path, toml_body)
    monkeypatch.setattr(state, "plugins", {"demo": {"config_path": str(manifest)}})
    monkeypatch.setattr(state, "plugin_hosts", {})

    @neko_plugin
    class _AsyncHookedPlugin(NekoPluginBase):
        @before_entry(target="*", permissions=["system.network:connect"])
        async def guard(self, **_):
            return None

    sent_payloads: list[dict] = []
    replies = iter([
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
        {"ok": False, "error": "rejected", "message": "denied", "affected_roles": [], "failed_roles": []},
    ])

    async def _fake_rpc(**kwargs):
        sent_payloads.append(kwargs["request_data"])
        return next(replies)

    plugin = _AsyncHookedPlugin(ctx)
    plugin._host_ctx._send_request_and_wait_async = _fake_rpc

    ok_res = await plugin.register_llm_tool_async(
        name="async_hooked",
        description="async",
        parameters=None,
        handler=lambda **_: "ok",
        permissions=[],
    )
    assert ok_res["ok"] is True
    assert sent_payloads[0]["permissions"] == ["system.network:connect"]

    fail_res = await plugin.register_llm_tool_async(
        name="async_hooked_fail",
        description="async fail",
        parameters=None,
        handler=lambda **_: "ok",
        permissions=[],
    )
    assert fail_res["ok"] is False
    assert sent_payloads[1]["permissions"] == ["system.network:connect"]
    assert "async_hooked_fail" not in plugin._llm_tools
    assert "__llm_tool__async_hooked_fail" not in plugin._dynamic_entries

    # An un-narrowed hook (permissions=None) inherits all plugin permissions even if tool set [].
    _, ctx2 = _make_observability_plugin_ctx(tmp_path, toml_body)

    @neko_plugin
    class _UnnarrowedHookPlugin(NekoPluginBase):
        @before_entry(target="*")
        async def open_guard(self, **_):
            return None

    widened_payloads: list[dict] = []

    async def _fake_rpc_wide(**kwargs):
        widened_payloads.append(kwargs["request_data"])
        return {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []}

    plugin2 = _UnnarrowedHookPlugin(ctx2)
    plugin2._host_ctx._send_request_and_wait_async = _fake_rpc_wide
    wide_res = await plugin2.register_llm_tool_async(
        name="async_widened",
        description="wide",
        parameters=None,
        handler=lambda **_: "ok",
        permissions=[],
    )
    assert wide_res["ok"] is True
    assert "permissions" not in widened_payloads[0]
    perms, risk_tier = _resolve_tool_permission_summary("demo", widened_payloads[0].get("permissions"))
    assert perms == ["system.network:connect", "system.fs:read"]
    assert risk_tier == "high"

