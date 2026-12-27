"""Regression tests for extracting LLM tool registration into ``_llm_tool_registry``."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from plugin.core.context import PluginContext
from plugin.sdk.plugin import _llm_tool_registry as reg_mod
from plugin.sdk.plugin import base as base_mod
from plugin.sdk.plugin._llm_tool_registry import LlmToolRegistry
from plugin.sdk.plugin.base import NekoPluginBase
from plugin.sdk.plugin.llm_tool import (
    LlmToolMeta,
    build_register_result,
    build_unregister_result,
    llm_tool,
)

from tests.support.loop_waits import WaitBudget

llm_tool_mod = importlib.import_module("plugin.sdk.plugin.llm_tool")

pytestmark = pytest.mark.plugin_unit


def _make_ctx(plugin_id: str = "demo_refactor") -> PluginContext:
    return PluginContext(
        plugin_id=plugin_id,
        config_path=Path("plugin.toml"),
        logger=logging.getLogger("test.llm_tool_registry_refactor"),
        status_queue=queue.Queue(),
        message_queue=queue.Queue(),
    )


def _make_plugin(plugin_cls: type[NekoPluginBase] | None = None) -> tuple[NekoPluginBase, PluginContext]:
    cls = plugin_cls or NekoPluginBase
    ctx = _make_ctx()
    return cls(ctx), ctx


async def _noop_handler(**kwargs: Any) -> dict[str, Any]:
    return kwargs


def _tool_kwargs(name: str = "tool_a", **extra: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "name": name,
        "description": "demo tool",
        "parameters": {"type": "object", "properties": {}},
        "handler": _noop_handler,
        "timeout": 10.0,
        "role": "Lanlan",
    }
    kwargs.update(extra)
    return kwargs


class _ScriptedHost:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


# ---------------------------------------------------------------------------
# Facade identity, signatures, and delegation compatibility
# ---------------------------------------------------------------------------


def test_base_facade_reexports_collaborator_symbols_by_identity() -> None:
    reexported = (
        "_CrossLoopLock",
        "_LlmToolLockTimeout",
        "DEFAULT_LLM_TOOL_REQUEST_TIMEOUT",
        "_LLM_TOOL_MAX_REQUEST_TIMEOUT",
        "_LLM_TOOL_MIN_SEND_BUDGET",
        "_LLM_TOOL_MAX_REMOVAL_ATTEMPTS",
        "_LLM_TOOL_CLEANUP_TIMEOUT",
        "_LLM_TOOL_CLEANUP_ERRORS",
        "_LLM_TOOL_MAX_TIMEOUT_SECONDS",
        "_LLM_TOOL_TIMEOUT_CODES",
    )
    for symbol in reexported:
        assert getattr(base_mod, symbol) is getattr(reg_mod, symbol), symbol

    assert base_mod.time is time

    llm_tool_reexported = (
        "build_register_result",
        "build_unregister_result",
        "collect_llm_tool_methods",
        "entry_id_for_tool",
        "validate_tool_name",
    )
    for symbol in llm_tool_reexported:
        assert getattr(base_mod, symbol) is getattr(llm_tool_mod, symbol), symbol


def test_async_public_docstrings_preserve_caller_recovery_guidance() -> None:
    reg_doc = NekoPluginBase.register_llm_tool_async.__doc__ or ""
    assert "up to 15s more than" in reg_doc
    assert "A\n        cancelled call rolls back locally but sends no cleanup." in reg_doc or (
        "cancelled call rolls back locally but sends no cleanup" in reg_doc
    )
    assert "unregister_llm_tool_async" in reg_doc
    assert 'reason="different registration"' in reg_doc

    unreg_doc = NekoPluginBase.unregister_llm_tool_async.__doc__ or ""
    assert 'error="not_registered"' in unreg_doc
    assert "expected_source=plugin:{plugin_id}" in unreg_doc


def test_public_llm_tool_method_signatures_preserved() -> None:
    assert list(inspect.signature(NekoPluginBase.register_llm_tool).parameters) == [
        "self",
        "name",
        "description",
        "parameters",
        "handler",
        "timeout",
        "role",
        "reply_tail",
        "permissions",
    ]
    assert list(inspect.signature(NekoPluginBase.unregister_llm_tool).parameters) == [
        "self",
        "name",
    ]
    reg_async_sig = inspect.signature(NekoPluginBase.register_llm_tool_async)
    assert list(reg_async_sig.parameters) == [
        "self",
        "name",
        "description",
        "parameters",
        "handler",
        "timeout",
        "role",
        "reply_tail",
        "request_timeout",
        "permissions",
    ]
    assert reg_async_sig.parameters["request_timeout"].default == base_mod.DEFAULT_LLM_TOOL_REQUEST_TIMEOUT

    unreg_async_sig = inspect.signature(NekoPluginBase.unregister_llm_tool_async)
    assert list(unreg_async_sig.parameters) == ["self", "name", "request_timeout"]
    assert unreg_async_sig.parameters["request_timeout"].default == base_mod.DEFAULT_LLM_TOOL_REQUEST_TIMEOUT

    assert list(inspect.signature(NekoPluginBase.list_llm_tools).parameters) == ["self"]


def test_plugin_base_property_forwarding_and_object_new_compatibility() -> None:
    plugin, _ = _make_plugin()
    registry = plugin._llm_tool_registry
    assert isinstance(registry, LlmToolRegistry)
    assert plugin._llm_tools is registry._tools
    assert plugin._llm_tools_lock is registry._tools_lock
    assert plugin._llm_tools_auto_registered is registry._auto_registered
    assert plugin._llm_tool_locks is registry._name_locks
    assert plugin._llm_tool_locks_mutex is registry._name_locks_mutex

    # Direct assignment on plugin updates the underlying collaborator storage.
    custom_tools: dict[str, LlmToolMeta] = {}
    plugin._llm_tools = custom_tools
    assert registry._tools is custom_tools

    # Instances created via object.__new__ without calling __init__ still work
    # (mirrors mcp_adapter unit tests that assign plugin._llm_tools = {}).
    bare = object.__new__(NekoPluginBase)
    bare._llm_tools = {}
    assert bare._llm_tools == {}
    assert isinstance(bare._llm_tool_registry, LlmToolRegistry)
    assert bare._holds_llm_tool_locally("missing") is False


def test_sync_notify_hooks_remain_monkeypatchable_on_plugin_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    plugin, _ = _make_plugin()
    events: list[tuple[str, str]] = []
    monkeypatch.setattr(
        plugin,
        "_notify_llm_tool_registered",
        lambda meta: events.append(("register", meta.name)),
    )
    monkeypatch.setattr(
        plugin,
        "_notify_llm_tool_unregistered",
        lambda name, *, role=None: events.append(("unregister", f"{name}:{role}")),
    )

    assert plugin.register_llm_tool(**_tool_kwargs("hooked_tool", role="Lanlan")) is True
    assert plugin._holds_llm_tool_locally("hooked_tool") is True
    assert plugin.unregister_llm_tool("hooked_tool") is True
    assert plugin._holds_llm_tool_locally("hooked_tool") is False
    assert events == [("register", "hooked_tool"), ("unregister", "hooked_tool:Lanlan")]


def test_decorated_auto_registration_delegates_and_is_idempotent() -> None:
    class _DecoratedPlugin(NekoPluginBase):
        @llm_tool(name="auto_one", description="first")
        async def auto_one(self, **kwargs: Any) -> dict[str, Any]:
            return kwargs

    plugin, _ = _make_plugin(_DecoratedPlugin)
    assert [t["name"] for t in plugin.list_llm_tools()] == ["auto_one"]
    assert plugin._llm_tools_auto_registered is True
    assert plugin._register_decorated_llm_tools() == 0


# ---------------------------------------------------------------------------
# Late-bound facade monkeypatch verification (sentinel checks)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_late_bound_facade_patches_take_effect_in_collaborator(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Patching _LLM_TOOL_CLEANUP_TIMEOUT on base.py affects cleanup RPC timeout.
    monkeypatch.setattr(base_mod, "_LLM_TOOL_CLEANUP_TIMEOUT", 2.75)
    plugin, _ = _make_plugin()
    host = _ScriptedHost(
        {"ok": False, "error": "rejected", "affected_roles": [], "failed_roles": []},
        {"ok": True, "removed": True, "affected_roles": ["Lanlan"], "failed_roles": [], "refused_roles": []},
    )
    plugin._host_ctx._send_request_and_wait_async = host

    res = await plugin.register_llm_tool_async(**_tool_kwargs("sentinel_cleanup"))
    assert res["ok"] is False
    assert res["cleanup"] is not None and res["cleanup"]["ok"] is True
    assert host.calls[1]["timeout"] == 2.75

    # 2. Patching base.time affects remaining budget calculation in name_lock.
    ticks = iter([100.0, 100.7])

    class _FakeClock:
        @staticmethod
        def monotonic() -> float:
            return next(ticks)

    monkeypatch.setattr(base_mod, "time", _FakeClock)
    host2 = _ScriptedHost({"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []})
    plugin._host_ctx._send_request_and_wait_async = host2

    busy_res = await plugin.register_llm_tool_async(**_tool_kwargs("clock_tool"), request_timeout=1.0)
    assert busy_res["ok"] is False
    assert busy_res["error"] == "busy"
    assert host2.calls == []


@pytest.mark.asyncio
async def test_late_bound_collaborator_module_patch_also_takes_effect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reg_mod, "_LLM_TOOL_CLEANUP_TIMEOUT", 3.25)
    plugin, _ = _make_plugin()
    host = _ScriptedHost(
        {"ok": False, "error": "rejected", "affected_roles": [], "failed_roles": []},
        {"ok": True, "removed": True, "affected_roles": ["Lanlan"], "failed_roles": [], "refused_roles": []},
    )
    plugin._host_ctx._send_request_and_wait_async = host

    res = await plugin.register_llm_tool_async(**_tool_kwargs("direct_mod_patch"))
    assert res["ok"] is False
    assert host.calls[1]["timeout"] == 3.25


# ---------------------------------------------------------------------------
# Concurrent serialisation (same-loop and cross-loop)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_same_name_async_operations_serialise_and_release_lock_slot() -> None:
    plugin, _ = _make_plugin()
    remote: set[str] = set()
    order: list[str] = []
    active = 0
    max_active = 0

    async def host(*, request_type: str, request_data: dict[str, Any], **_: Any) -> dict[str, Any]:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        order.append(request_type)
        try:
            if request_type == "LLM_TOOL_REGISTER_REQUEST":
                await asyncio.sleep(0.04)
                remote.add(request_data["name"])
                return {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []}
            removed = request_data["name"] in remote
            remote.discard(request_data["name"])
            return {
                "ok": True,
                "removed": removed,
                "affected_roles": ["Lanlan"] if removed else [],
                "failed_roles": [],
                "refused_roles": [],
            }
        finally:
            active -= 1

    plugin._host_ctx._send_request_and_wait_async = host

    reg_res, unreg_res = await asyncio.gather(
        plugin.register_llm_tool_async(**_tool_kwargs("serial_tool")),
        plugin.unregister_llm_tool_async("serial_tool"),
    )
    assert reg_res["ok"] is True
    assert unreg_res["ok"] is True and unreg_res["removed"] is True
    assert max_active == 1
    assert order == ["LLM_TOOL_REGISTER_REQUEST", "LLM_TOOL_UNREGISTER_REQUEST"]
    assert remote == set()
    assert plugin.list_llm_tools() == []
    assert plugin._llm_tool_locks == {}


def test_cross_loop_serialisation_across_threads() -> None:
    plugin, _ = _make_plugin()
    state = {"active": 0, "max_active": 0, "remote": set()}
    state_lock = threading.Lock()
    first_started = threading.Event()
    second_queued = threading.Event()

    async def host(*, request_type: str, request_data: dict[str, Any], **_: Any) -> dict[str, Any]:
        with state_lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        first_started.set()
        await asyncio.to_thread(second_queued.wait, 5.0)
        with state_lock:
            state["active"] -= 1
            name = request_data["name"]
            if request_type == "LLM_TOOL_REGISTER_REQUEST":
                state["remote"].add(name)
                return {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []}
            removed = name in state["remote"]
            state["remote"].discard(name)
        return {
            "ok": True,
            "removed": removed,
            "affected_roles": ["Lanlan"] if removed else [],
            "failed_roles": [],
            "refused_roles": [],
        }

    plugin._host_ctx._send_request_and_wait_async = host
    results: dict[str, Any] = {}

    def run_register() -> None:
        results["register"] = asyncio.run(plugin.register_llm_tool_async(**_tool_kwargs("xloop_tool")))

    def run_unregister() -> None:
        first_started.wait(3.0)
        results["unregister"] = asyncio.run(plugin.unregister_llm_tool_async("xloop_tool"))

    t1 = threading.Thread(target=run_register)
    t2 = threading.Thread(target=run_unregister)
    t1.start()
    t2.start()

    budget = WaitBudget(5.0)
    while not budget.spent():
        entry = plugin._llm_tool_locks.get("xloop_tool")
        if entry is not None and entry[0]._waiters:
            break
        time.sleep(0.005)
    assert plugin._llm_tool_locks["xloop_tool"][0]._waiters, "waiter on second loop never queued"
    second_queued.set()

    t1.join(5.0)
    t2.join(5.0)
    assert not t1.is_alive() and not t2.is_alive()
    assert state["max_active"] == 1
    assert results["register"]["ok"] is True
    assert results["unregister"]["ok"] is True and results["unregister"]["removed"] is True
    assert state["remote"] == set()
    assert plugin.list_llm_tools() == []
    assert plugin._llm_tool_locks == {}


# ---------------------------------------------------------------------------
# Failure rollback, cancellation rollback, cleanup, and stale sweep
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_register_rolls_back_and_runs_targeted_cleanup_before_retry() -> None:
    plugin, _ = _make_plugin()
    seen_ops: list[tuple[str, str | None]] = []
    attempt = {"n": 0}

    async def host(*, request_type: str, request_data: dict[str, Any], **_: Any) -> dict[str, Any]:
        if request_type == "LLM_TOOL_REGISTER_REQUEST":
            attempt["n"] += 1
            seen_ops.append((request_type, request_data.get("registration_id")))
            if attempt["n"] == 1:
                await asyncio.sleep(0.02)
                return {
                    "ok": False,
                    "error": "rejected",
                    "affected_roles": [],
                    "failed_roles": [{"role": "Lanlan", "error": "sync failed"}],
                }
            return {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []}
        seen_ops.append((request_type, request_data.get("expected_registration_id")))
        return {
            "ok": True,
            "removed": True,
            "affected_roles": ["Lanlan"],
            "failed_roles": [],
            "refused_roles": [],
        }

    plugin._host_ctx._send_request_and_wait_async = host

    failed, retried = await asyncio.gather(
        plugin.register_llm_tool_async(**_tool_kwargs("retry_tool")),
        plugin.register_llm_tool_async(**_tool_kwargs("retry_tool")),
    )

    assert failed["ok"] is False
    assert failed["cleanup"] is not None and failed["cleanup"]["ok"] is True
    assert retried["ok"] is True
    assert [op for op, _ in seen_ops] == [
        "LLM_TOOL_REGISTER_REQUEST",
        "LLM_TOOL_UNREGISTER_REQUEST",
        "LLM_TOOL_REGISTER_REQUEST",
    ]
    # Cleanup targeted the exact registration_id of the failed register, not the retry.
    assert seen_ops[0][1] is not None
    assert seen_ops[1][1] == seen_ops[0][1]
    assert seen_ops[2][1] != seen_ops[0][1]
    assert [t["name"] for t in plugin.list_llm_tools()] == ["retry_tool"]
    assert "__llm_tool__retry_tool" in plugin._dynamic_entries


@pytest.mark.asyncio
async def test_cancelled_register_rolls_back_without_sending_cleanup() -> None:
    plugin, _ = _make_plugin()
    in_flight = asyncio.Event()
    calls: list[str] = []

    async def host(*, request_type: str, **_: Any) -> dict[str, Any]:
        calls.append(request_type)
        in_flight.set()
        await asyncio.sleep(10.0)
        return {"ok": True}

    plugin._host_ctx._send_request_and_wait_async = host
    task = asyncio.create_task(plugin.register_llm_tool_async(**_tool_kwargs("cancel_tool")))
    await asyncio.wait_for(in_flight.wait(), timeout=2.0)
    assert plugin._holds_llm_tool_locally("cancel_tool") is True

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert calls == ["LLM_TOOL_REGISTER_REQUEST"]
    assert plugin._holds_llm_tool_locally("cancel_tool") is False
    assert "__llm_tool__cancel_tool" not in plugin._dynamic_entries
    assert plugin._llm_tool_locks == {}


@pytest.mark.asyncio
async def test_unregister_sweeps_reported_stale_registrations_and_keeps_handler_on_failure() -> None:
    plugin, _ = _make_plugin()
    plugin._host_ctx._send_request_and_wait_async = _ScriptedHost(
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
    )
    assert (await plugin.register_llm_tool_async(**_tool_kwargs("stale_tool", role=None)))["ok"] is True

    # Follow-up sweeps stale-1 then stale-2 and drops local handler once all are gone.
    sweep_host = _ScriptedHost(
        {
            "ok": True,
            "removed": False,
            "affected_roles": [],
            "failed_roles": [],
            "refused_roles": [
                {
                    "role": "R1",
                    "owned_by": "plugin:demo_refactor",
                    "reason": "different registration",
                    "registration_id": "stale-1",
                },
                {"role": "R9", "owned_by": "plugin:other"},
            ],
        },
        {
            "ok": True,
            "removed": True,
            "affected_roles": ["R1"],
            "failed_roles": [],
            "refused_roles": [
                {
                    "role": "R2",
                    "owned_by": "plugin:demo_refactor",
                    "reason": "different registration",
                    "registration_id": "stale-2",
                },
            ],
        },
        {
            "ok": True,
            "removed": True,
            "affected_roles": ["R2"],
            "failed_roles": [],
            "refused_roles": [],
        },
    )
    plugin._host_ctx._send_request_and_wait_async = sweep_host

    result = await plugin.unregister_llm_tool_async("stale_tool")
    assert result["ok"] is True
    assert result["removed"] is True
    assert result["affected_roles"] == ["R1", "R2"]
    assert result["refused_roles"] == [{"role": "R9", "owned_by": "plugin:other"}]
    assert [c["request_data"].get("expected_registration_id") for c in sweep_host.calls[1:]] == [
        "stale-1",
        "stale-2",
    ]
    assert plugin._holds_llm_tool_locally("stale_tool") is False

    # Re-register and verify failed follow-up preserves local handler.
    plugin._host_ctx._send_request_and_wait_async = _ScriptedHost(
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
        {
            "ok": True,
            "removed": False,
            "affected_roles": [],
            "failed_roles": [],
            "refused_roles": [
                {
                    "role": "R1",
                    "owned_by": "plugin:demo_refactor",
                    "reason": "different registration",
                    "registration_id": "stale-3",
                },
            ],
        },
        TimeoutError("host slow"),
    )
    assert (await plugin.register_llm_tool_async(**_tool_kwargs("stale_tool", role=None)))["ok"] is True
    failed_unreg = await plugin.unregister_llm_tool_async("stale_tool")
    assert failed_unreg["ok"] is False
    assert failed_unreg["error"] == "timeout"
    assert plugin._holds_llm_tool_locally("stale_tool") is True


@pytest.mark.asyncio
async def test_private_helper_delegates_work_end_to_end() -> None:
    plugin, _ = _make_plugin()
    meta = NekoPluginBase._build_llm_tool_meta(
        name="helper_tool",
        description="desc",
        parameters=None,
        timeout=5.0,
        role=None,
        reply_tail=False,
    )
    claimed = plugin._claim_llm_tool_locally(meta, _noop_handler)
    assert plugin._holds_llm_tool_locally("helper_tool") is True
    assert plugin._release_llm_tool_locally(claimed) is True
    assert plugin._holds_llm_tool_locally("helper_tool") is False

    NekoPluginBase._validate_llm_tool_timeout(10.0)
    assert NekoPluginBase._validate_llm_tool_request_timeout(12) == 12.0
    timeout_res = NekoPluginBase._llm_tool_lock_timeout_result(build_register_result, "x", 5.0)
    assert timeout_res["ok"] is False and timeout_res["error"] == "busy"

    async with plugin._llm_tool_name_lock("helper_tool", 10.0) as remaining:
        assert 0 < remaining <= 10.0
    assert plugin._llm_tool_locks == {}

    plugin._host_ctx._send_request_and_wait_async = _ScriptedHost(
        {"ok": True, "removed": True, "affected_roles": ["Lanlan"], "failed_roles": [], "refused_roles": []},
    )
    reply = await plugin._request_llm_tool_change(
        request_type="LLM_TOOL_UNREGISTER_REQUEST",
        payload={"plugin_id": plugin.plugin_id, "name": "helper_tool", "role": None},
        request_timeout=5.0,
        build_result=build_unregister_result,
    )
    assert reply["ok"] is True and reply["removed"] is True


@pytest.mark.asyncio
async def test_request_llm_tool_change_hook_intercepts_register_unregister_cleanup_and_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin, _ = _make_plugin()
    intercepted: list[tuple[str, dict[str, Any], float]] = []
    replies = iter([
        # 1. Failed register -> triggers cleanup
        {"ok": False, "error": "rejected", "affected_roles": [], "failed_roles": []},
        # 2. Failed-register cleanup
        {"ok": True, "removed": True, "affected_roles": ["Lanlan"], "failed_roles": [], "refused_roles": []},
        # 3. Successful register
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
        # 4. Primary unregister reports stale registration
        {
            "ok": True,
            "removed": False,
            "affected_roles": [],
            "failed_roles": [],
            "refused_roles": [
                {
                    "role": "R1",
                    "owned_by": "plugin:demo_refactor",
                    "reason": "different registration",
                    "registration_id": "stale-hook-1",
                },
            ],
        },
        # 5. Stale follow-up sweep
        {"ok": True, "removed": True, "affected_roles": ["R1"], "failed_roles": [], "refused_roles": []},
    ])

    async def fake_request_change(
        *,
        request_type: str,
        payload: dict[str, Any],
        request_timeout: float,
        build_result: Any,
    ) -> Any:
        intercepted.append((request_type, dict(payload), request_timeout))
        raw = next(replies)
        return build_result(
            raw,
            ok=raw.get("ok") is True,
            error=raw.get("error"),
            message=raw.get("message"),
        )

    monkeypatch.setattr(plugin, "_request_llm_tool_change", fake_request_change)

    failed = await plugin.register_llm_tool_async(**_tool_kwargs("hook_async_tool", role=None))
    assert failed["ok"] is False
    assert failed["cleanup"] is not None and failed["cleanup"]["ok"] is True

    succeeded = await plugin.register_llm_tool_async(**_tool_kwargs("hook_async_tool", role=None))
    assert succeeded["ok"] is True

    unreg = await plugin.unregister_llm_tool_async("hook_async_tool")
    assert unreg["ok"] is True and unreg["removed"] is True

    assert [req_type for req_type, _, _ in intercepted] == [
        "LLM_TOOL_REGISTER_REQUEST",
        "LLM_TOOL_UNREGISTER_REQUEST",
        "LLM_TOOL_REGISTER_REQUEST",
        "LLM_TOOL_UNREGISTER_REQUEST",
        "LLM_TOOL_UNREGISTER_REQUEST",
    ]
    assert intercepted[4][1].get("expected_registration_id") == "stale-hook-1"

    # Subclass overriding _request_llm_tool_change and delegating via super() must not recurse.
    super_calls: list[str] = []

    class _OverridePlugin(NekoPluginBase):
        async def _request_llm_tool_change(
            self,
            *,
            request_type: str,
            payload: dict[str, Any],
            request_timeout: float,
            build_result: Any,
        ) -> Any:
            super_calls.append(request_type)
            return await super()._request_llm_tool_change(
                request_type=request_type,
                payload=payload,
                request_timeout=request_timeout,
                build_result=build_result,
            )

    sub_plugin, _ = _make_plugin(_OverridePlugin)
    sub_plugin._host_ctx._send_request_and_wait_async = _ScriptedHost(
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
    )
    sub_res = await sub_plugin.register_llm_tool_async(**_tool_kwargs("super_hook_tool"))
    assert sub_res["ok"] is True
    assert super_calls == ["LLM_TOOL_REGISTER_REQUEST"]


@pytest.mark.asyncio
async def test_late_bound_llm_tool_helper_patches_on_base_take_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin, _ = _make_plugin()

    # 1. validate_tool_name + entry_id_for_tool
    validated: list[str] = []
    entry_ids: list[str] = []

    def fake_validate(name: str) -> str:
        validated.append(name)
        return llm_tool_mod.validate_tool_name(name)

    def fake_entry_id(name: str) -> str:
        eid = f"__patched_tool__{name}"
        entry_ids.append(eid)
        return eid

    monkeypatch.setattr(base_mod, "validate_tool_name", fake_validate)
    monkeypatch.setattr(base_mod, "entry_id_for_tool", fake_entry_id)

    assert plugin.register_llm_tool(**_tool_kwargs("patched_helpers")) is True
    assert "patched_helpers" in validated
    assert "__patched_tool__patched_helpers" in plugin._dynamic_entries
    assert plugin.unregister_llm_tool("patched_helpers") is True
    assert "__patched_tool__patched_helpers" not in plugin._dynamic_entries
    assert entry_ids == ["__patched_tool__patched_helpers", "__patched_tool__patched_helpers"]

    # 2. build_register_result + build_unregister_result
    builder_calls: list[str] = []

    def fake_build_reg(raw: Any, **kwargs: Any) -> Any:
        builder_calls.append("register")
        return build_register_result(raw, **kwargs)

    def fake_build_unreg(raw: Any, **kwargs: Any) -> Any:
        builder_calls.append("unregister")
        return build_unregister_result(raw, **kwargs)

    monkeypatch.setattr(base_mod, "build_register_result", fake_build_reg)
    monkeypatch.setattr(base_mod, "build_unregister_result", fake_build_unreg)
    plugin._host_ctx._send_request_and_wait_async = _ScriptedHost(
        {"ok": True, "affected_roles": ["Lanlan"], "failed_roles": []},
        {"ok": True, "removed": True, "affected_roles": ["Lanlan"], "failed_roles": [], "refused_roles": []},
    )
    assert (await plugin.register_llm_tool_async(**_tool_kwargs("patched_builders")))["ok"] is True
    assert (await plugin.unregister_llm_tool_async("patched_builders"))["ok"] is True
    assert builder_calls == ["register", "unregister"]

    # 3. collect_llm_tool_methods
    collect_calls: list[Any] = []

    def fake_collect(target: Any) -> list[tuple[LlmToolMeta, Any]]:
        collect_calls.append(target)
        return []

    monkeypatch.setattr(base_mod, "collect_llm_tool_methods", fake_collect)
    plugin2, _ = _make_plugin()
    assert collect_calls == [plugin2]
