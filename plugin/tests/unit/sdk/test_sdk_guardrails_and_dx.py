from __future__ import annotations

import importlib
import re
import subprocess
import sys
import typing
import warnings
from collections.abc import Awaitable, Mapping
from types import SimpleNamespace
from typing import Any

import pytest

import plugin.sdk.plugin as plugin_api
from plugin.sdk.shared.constants import HOOK_META_ATTR
from plugin.sdk.shared.core import bus_context, decorators as core_decorators
from plugin.sdk.shared.core.base import NekoPluginBase
from plugin.sdk.shared.core.call_chain_view import CallChainView
from plugin.sdk.shared.core.push_message_schema import translate_push_message
from plugin.sdk.shared.core.router import PluginRouter
from plugin.sdk.shared.models import Err, Ok
from plugin.sdk.shared.runtime.call_chain import (
    AsyncCallChain,
    CallChain,
    get_call_chain,
    get_call_depth,
    is_in_call_chain,
)
from plugin.sdk.shared.storage.database import PluginDatabase
from plugin.sdk.shared.transport.message_plane import MessagePlaneTransport

pytestmark = pytest.mark.plugin_unit


class _DummyLogger:
    def info(self, *_args: object, **_kwargs: object) -> None:
        return None

    def warning(self, *_args: object, **_kwargs: object) -> None:
        return None

    def error(self, *_args: object, **_kwargs: object) -> None:
        return None

    def debug(self, *_args: object, **_kwargs: object) -> None:
        return None


class _DummyCtx:
    plugin_id = "dx_test_plugin"
    logger = _DummyLogger()
    config_path = None
    metadata: dict[str, object] = {}


# ---------------------------------------------------------------------------
# Task #1.1: Entry hook decorator guardrails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("decorator_factory", "expected_timing"),
    [
        (lambda **kw: core_decorators.hook(timing="before", **kw), "before"),
        (core_decorators.before_entry, "before"),
        (core_decorators.after_entry, "after"),
        (core_decorators.around_entry, "around"),
        (core_decorators.replace_entry, "replace"),
        (lambda **kw: plugin_api.hook(timing="after", **kw), "after"),
        (plugin_api.before_entry, "before"),
        (plugin_api.after_entry, "after"),
        (plugin_api.around_entry, "around"),
        (plugin_api.replace_entry, "replace"),
    ],
)
def test_entry_hook_decorators_emit_user_warning_and_attach_metadata(
    decorator_factory: Any,
    expected_timing: str,
) -> None:
    with pytest.warns(UserWarning) as caught:
        @decorator_factory(target="demo_entry")
        def sample_hook() -> str:
            return "ok"

    assert len(caught) == 1
    warning = caught[0]
    message = str(warning.message)
    assert "not executed by the current runtime" in message
    assert "permissions=" in message
    assert "narrowing.py" in message
    assert warning.filename == __file__

    meta = getattr(sample_hook, HOOK_META_ATTR)
    assert meta.target == "demo_entry"
    assert meta.timing == expected_timing
    assert meta.permissions is None


def test_entry_hook_with_explicit_permissions_still_warns_and_preserves_permissions() -> None:
    with pytest.warns(UserWarning) as caught:
        @plugin_api.before_entry(target="read_entry", permissions=["system.fs:read"])
        def narrowed_hook() -> None:
            return None

    assert len(caught) == 1
    message = str(caught[0].message)
    assert "not executed by the current runtime" in message
    assert "narrowing.py" in message
    meta = getattr(narrowed_hook, HOOK_META_ATTR)
    assert meta.permissions == ("system.fs:read",)


def test_hook_invalid_timing_raises_without_warning() -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(ValueError, match="timing must be one of"):
            core_decorators.hook(timing="invalid")

    assert caught == []


# ---------------------------------------------------------------------------
# Task #1.2: In-process CallChain / AsyncCallChain deprecation warnings
# ---------------------------------------------------------------------------


def test_call_chain_emits_deprecation_warning_and_preserves_tracking() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        CallChain.clear()

    with pytest.warns(DeprecationWarning) as track_warnings:
        with CallChain.track("plugin_a.entry:run") as info:
            assert info.call_id == "plugin_a.entry:run"

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as depth_warnings:
                assert CallChain.get_depth() == 1
            assert len(depth_warnings) == 1
            assert depth_warnings[0].filename == __file__

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert CallChain.get_current_chain() == ["plugin_a.entry:run"]

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert CallChain.format_chain() == "plugin_a.entry:run"

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert CallChain.is_in_call("plugin_a.entry:run") is True

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert CallChain.get_current_call() is info

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert CallChain.get_root_call() is info

    assert len(track_warnings) == 1
    assert "self.ctx.call_chain" in str(track_warnings[0].message)
    assert track_warnings[0].filename == __file__

    with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
        CallChain()


@pytest.mark.asyncio
async def test_async_call_chain_and_helpers_emit_deprecation_warning() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        CallChain.clear()

    with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as init_warnings:
        chain = AsyncCallChain()
    assert len(init_warnings) == 1
    assert init_warnings[0].filename == __file__

    with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as avail_warnings:
        assert AsyncCallChain.is_available() is True
    assert len(avail_warnings) == 1

    with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as track_warnings:
        async with chain.track("plugin_b", "entry", "step") as frame:
            assert frame.plugin_id == "plugin_b"
            assert frame.event_id == "step"

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as get_warnings:
                frames = await chain.get()
            assert len(get_warnings) == 1
            assert frames.is_ok() and len(frames.unwrap()) == 1

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as depth_warnings:
                depth = await chain.depth()
            assert len(depth_warnings) == 1
            assert depth.unwrap() == 1

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as contains_warnings:
                present = await chain.contains("plugin_b", "step")
            assert len(contains_warnings) == 1
            assert present.unwrap() is True

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain") as fmt_warnings:
                formatted = await chain.format_chain()
            assert len(fmt_warnings) == 1
            assert formatted.unwrap() == "plugin_b.entry:step"

            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert (await get_call_chain()).is_ok()
            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert (await get_call_depth()).unwrap() == 1
            with pytest.warns(DeprecationWarning, match=r"self\.ctx\.call_chain"):
                assert (await is_in_call_chain("plugin_b", "step")).unwrap() is True

    assert len(track_warnings) == 1
    assert track_warnings[0].filename == __file__


# ---------------------------------------------------------------------------
# Task #1.3: PluginRouter.on_mount() / on_unmount() lifecycle wiring
# ---------------------------------------------------------------------------


def test_router_on_mount_and_on_unmount_run_in_bound_lifecycle() -> None:
    events: list[tuple[str, bool, str, object | None]] = []

    class _TrackedRouter(PluginRouter):
        def on_mount(self) -> None:
            events.append(("mount", self.is_bound, self.prefix, self.ctx))

        def on_unmount(self) -> None:
            events.append(("unmount", self.is_bound, self.prefix, self.ctx))

    plugin = NekoPluginBase(_DummyCtx())
    router = _TrackedRouter(name="tracked")

    plugin.include_router(router, prefix="sub.")
    assert router.is_bound is True
    assert len(events) == 1
    assert events[0][0] == "mount"
    assert events[0][1] is True
    assert events[0][2] == "sub."
    assert events[0][3] is plugin.ctx

    assert plugin.exclude_router(router) is True
    assert router.is_bound is False
    assert len(events) == 2
    assert events[1][0] == "unmount"
    assert events[1][1] is True
    assert events[1][2] == "sub."
    assert events[1][3] is plugin.ctx

    # Excluding an already-removed router returns False without firing on_unmount again.
    assert plugin.exclude_router(router) is False
    assert len(events) == 2


def test_router_on_unmount_also_runs_when_excluded_by_name() -> None:
    called: list[str] = []

    class _NamedRouter(PluginRouter):
        def on_unmount(self) -> None:
            assert self.is_bound is True
            called.append(self.name())

    plugin = NekoPluginBase(_DummyCtx())
    router = _NamedRouter(name="by_name")
    plugin.include_router(router)

    assert plugin.exclude_router("by_name") is True
    assert called == ["by_name"]
    assert router.is_bound is False


def test_router_on_mount_error_rolls_back_include_router() -> None:
    class _FailingMountRouter(PluginRouter):
        def on_mount(self) -> None:
            raise RuntimeError("mount boom")

    plugin = NekoPluginBase(_DummyCtx())
    router = _FailingMountRouter(prefix="orig.", name="failing_mount")

    with pytest.raises(RuntimeError, match="mount boom"):
        plugin.include_router(router, prefix="new.")

    assert router not in plugin._routers
    assert router.is_bound is False
    assert router.prefix == "orig."


def test_router_on_unmount_error_still_unbinds_and_removes_router() -> None:
    class _FailingUnmountRouter(PluginRouter):
        def on_unmount(self) -> None:
            raise RuntimeError("unmount boom")

    plugin = NekoPluginBase(_DummyCtx())
    router = _FailingUnmountRouter(name="failing_unmount")
    plugin.include_router(router)
    gen_before = plugin._components_generation

    with pytest.raises(RuntimeError, match="unmount boom"):
        plugin.exclude_router(router)

    assert router not in plugin._routers
    assert router.is_bound is False
    assert plugin._components_generation > gen_before


def test_duck_typed_router_without_lifecycle_hooks_still_works() -> None:
    class _MinimalRouter:
        def __init__(self) -> None:
            self.prefix = ""

        def name(self) -> str:
            return "minimal"

        def set_prefix(self, prefix: str) -> None:
            self.prefix = prefix

        def iter_handlers(self) -> dict[str, object]:
            return {}

    plugin = NekoPluginBase(_DummyCtx())
    router = _MinimalRouter()
    plugin.include_router(router, prefix="m.")
    assert router.prefix == "m."
    assert plugin.exclude_router("minimal") is True


def test_async_on_mount_and_on_unmount_emit_user_warning_without_coroutine_leak() -> None:
    class _AsyncLifecycleRouter(PluginRouter):
        async def on_mount(self) -> None:  # type: ignore[override]
            return None

        async def on_unmount(self) -> None:  # type: ignore[override]
            return None

    plugin = NekoPluginBase(_DummyCtx())
    router = _AsyncLifecycleRouter(name="async_hooks")

    with warnings.catch_warnings(record=True) as mount_caught:
        warnings.simplefilter("always")
        plugin.include_router(router)
    assert any(issubclass(w.category, UserWarning) and "on_mount()" in str(w.message) for w in mount_caught)
    assert not any(issubclass(w.category, RuntimeWarning) for w in mount_caught)

    with warnings.catch_warnings(record=True) as unmount_caught:
        warnings.simplefilter("always")
        assert plugin.exclude_router(router) is True
    assert any(issubclass(w.category, UserWarning) and "on_unmount()" in str(w.message) for w in unmount_caught)
    assert not any(issubclass(w.category, RuntimeWarning) for w in unmount_caught)


def test_async_on_mount_under_error_warning_rolls_back_include_router() -> None:
    class _AsyncMountRouter(PluginRouter):
        async def on_mount(self) -> None:  # type: ignore[override]
            return None

    plugin = NekoPluginBase(_DummyCtx())
    router = _AsyncMountRouter(prefix="orig.", name="async_mount_err")

    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        with pytest.raises(UserWarning, match=r"on_mount\(\)"):
            plugin.include_router(router, prefix="new.")

    assert router not in plugin._routers
    assert router.is_bound is False
    assert router.prefix == "orig."


def test_async_on_unmount_under_error_warning_still_unbinds_router() -> None:
    class _AsyncUnmountRouter(PluginRouter):
        async def on_unmount(self) -> None:  # type: ignore[override]
            return None

    plugin = NekoPluginBase(_DummyCtx())
    router = _AsyncUnmountRouter(name="async_unmount_err")
    plugin.include_router(router)
    gen_before = plugin._components_generation

    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        with pytest.raises(UserWarning, match=r"on_unmount\(\)"):
            plugin.exclude_router(router)

    assert router not in plugin._routers
    assert router.is_bound is False
    assert plugin._components_generation > gen_before


def test_router_on_mount_rollback_still_unbinds_when_set_prefix_raises() -> None:
    class _BrokenPrefixRestoreRouter(PluginRouter):
        def __init__(self) -> None:
            super().__init__(prefix="orig.", name="broken_prefix_restore")
            self.set_prefix_calls = 0

        def set_prefix(self, prefix: str) -> None:
            self.set_prefix_calls += 1
            if self.set_prefix_calls == 2:
                raise ValueError("restore prefix failed")
            super().set_prefix(prefix)

        def on_mount(self) -> None:
            raise RuntimeError("mount boom")

    plugin = NekoPluginBase(_DummyCtx())
    router = _BrokenPrefixRestoreRouter()

    with pytest.raises(ValueError, match="restore prefix failed"):
        plugin.include_router(router, prefix="new.")

    assert router not in plugin._routers
    assert router.is_bound is False


def test_router_components_generation_updates_after_on_mount_and_before_on_unmount() -> None:
    observed: list[tuple[str, int, bool]] = []

    class _GenProbeRouter(PluginRouter):
        def on_mount(self) -> None:
            observed.append(("mount", self.main_plugin._components_generation, self in self.main_plugin._routers))  # type: ignore[attr-defined]

        def on_unmount(self) -> None:
            observed.append(("unmount", self.main_plugin._components_generation, self in self.main_plugin._routers))  # type: ignore[attr-defined]

    plugin = NekoPluginBase(_DummyCtx())
    router = _GenProbeRouter(name="gen_probe")
    gen_initial = plugin._components_generation

    plugin.include_router(router)
    gen_after_mount = plugin._components_generation
    assert observed[0] == ("mount", gen_initial, True)
    assert gen_after_mount > gen_initial

    assert plugin.exclude_router(router) is True
    assert observed[1] == ("unmount", gen_after_mount + 1, False)
    assert plugin._components_generation == gen_after_mount + 1


def test_router_on_unmount_reentrant_include_router_is_not_unbound() -> None:
    remount_count = 0

    class _ReentrantRouter(PluginRouter):
        def on_unmount(self) -> None:
            nonlocal remount_count
            if remount_count == 0:
                remount_count += 1
                self.main_plugin.include_router(self)  # type: ignore[attr-defined]

    plugin = NekoPluginBase(_DummyCtx())
    router = _ReentrantRouter(name="reentrant")
    plugin.include_router(router)

    assert plugin.exclude_router(router) is True
    assert remount_count == 1
    assert router in plugin._routers
    assert router.is_bound is True
    assert router.main_plugin is plugin

    # Second exclude succeeds normally without re-mounting and unbinds cleanly.
    assert plugin.exclude_router(router) is True
    assert router not in plugin._routers
    assert router.is_bound is False


def test_duplicate_include_router_rollback_preserves_initial_mount_and_binding() -> None:
    mount_calls = 0

    class _FailSecondMountRouter(PluginRouter):
        def on_mount(self) -> None:
            nonlocal mount_calls
            mount_calls += 1
            if mount_calls == 2:
                raise RuntimeError("second mount boom")

    plugin = NekoPluginBase(_DummyCtx())
    router = _FailSecondMountRouter(prefix="v1.", name="dup_mount")
    plugin.include_router(router)
    assert plugin._routers == [router]
    assert router.is_bound is True

    with pytest.raises(RuntimeError, match="second mount boom"):
        plugin.include_router(router, prefix="v2.")

    # Rollback only undoes the failed second append and preserves the first mount & binding.
    assert plugin._routers == [router]
    assert router.is_bound is True
    assert router.main_plugin is plugin
    assert router.prefix == "v1."


def test_include_and_exclude_router_use_identity_for_value_equal_routers() -> None:
    class _ValueEqualRouter(PluginRouter):
        def __init__(self, *, name: str, fail_on_prefix: bool = False) -> None:
            super().__init__(name=name)
            self._fail_on_prefix = fail_on_prefix

        def __eq__(self, other: object) -> bool:
            return isinstance(other, _ValueEqualRouter)

        def set_prefix(self, prefix: str) -> None:
            if self._fail_on_prefix:
                raise ValueError("prefix failed")
            super().set_prefix(prefix)

    plugin = NekoPluginBase(_DummyCtx())
    router_a = _ValueEqualRouter(name="equal_a")
    router_b = _ValueEqualRouter(name="equal_b", fail_on_prefix=True)
    assert router_a == router_b
    assert router_a is not router_b

    plugin.include_router(router_a)
    with pytest.raises(ValueError, match="prefix failed"):
        plugin.include_router(router_b, prefix="bad.")

    # Failed pre-append include must unbind router_b without disturbing router_a.
    assert router_b.is_bound is False
    assert router_b._main_plugin is None
    assert len(plugin._routers) == 1
    assert plugin._routers[0] is router_a
    assert router_a.is_bound is True
    assert router_a.main_plugin is plugin

    # Excluding an unmounted value-equal instance must not detach router_a.
    assert plugin.exclude_router(router_b) is False
    assert len(plugin._routers) == 1
    assert plugin._routers[0] is router_a

    # Mounting a second distinct value-equal instance and excluding it by name detaches and unbinds only it.
    router_c = _ValueEqualRouter(name="equal_c")
    plugin.include_router(router_c)
    assert plugin.exclude_router("equal_c") is True
    assert router_c.is_bound is False
    assert router_c._main_plugin is None
    assert len(plugin._routers) == 1
    assert plugin._routers[0] is router_a
    assert router_a.is_bound is True
    assert router_a.main_plugin is plugin


# ---------------------------------------------------------------------------
# Task #1.4: MessagePlaneTransport._publish() v2 push_message migration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_message_plane_publish_uses_non_deprecated_v2_push_message() -> None:
    captured: list[dict[str, Any]] = []
    delivered: list[dict[str, Any]] = []

    class _PushCtx:
        def push_message(self, **kwargs: Any) -> dict[str, Any]:
            captured.append(kwargs)
            return {"submitted": True}

    plane = MessagePlaneTransport(plugin_ctx=_PushCtx())  # type: ignore[arg-type]
    sub_result = await plane.subscribe("demo.topic", lambda payload: delivered.append(dict(payload)))
    assert sub_result.is_ok()

    result = await plane.publish("demo.topic", {"k": "v"})
    assert result.is_ok()
    assert delivered == [{"k": "v"}]
    assert len(captured) == 1

    kwargs = captured[0]
    assert "message_type" not in kwargs
    assert "description" not in kwargs
    assert kwargs["source"] == "message_plane"
    assert kwargs["visibility"] == []
    assert kwargs["ai_behavior"] == "blind"
    assert kwargs["parts"] == []
    assert kwargs["metadata"] == {
        "payload": {"k": "v"},
        "topic": "demo.topic",
        "description": "demo.topic",
    }

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        canonical = translate_push_message(**kwargs)

    assert [w for w in caught if issubclass(w.category, DeprecationWarning)] == []
    assert canonical["_legacy_call"] is False
    assert canonical["visibility"] == []
    assert canonical["ai_behavior"] == "blind"
    assert canonical["parts"] == []
    assert canonical["metadata"]["description"] == "demo.topic"


@pytest.mark.asyncio
async def test_message_plane_publish_still_maps_rejected_submission() -> None:
    class _RejectCtx:
        def push_message(self, **_kwargs: Any) -> dict[str, Any]:
            return {"submitted": False, "reason": "backpressure"}

    plane = MessagePlaneTransport(plugin_ctx=_RejectCtx())  # type: ignore[arg-type]
    result = await plane.notify("demo.rejected", {"n": 1})
    assert result.is_err()
    assert result.error.code == "message_submission_failed"


# ---------------------------------------------------------------------------
# Task #5.1: Bus return annotations & English sort ValueError
# ---------------------------------------------------------------------------


def test_sdk_bus_list_sort_mutual_exclusion_error_is_english_only() -> None:
    bus_list = bus_context.SdkBusList(
        [],
        namespace="messages",
        record_factory=bus_context.SdkBusMessageRecord,
        host_ctx=SimpleNamespace(),
    )

    with pytest.raises(ValueError) as exc_info:
        bus_list.sort(by="timestamp", key=lambda record: record.timestamp)

    message = str(exc_info.value)
    assert message == "Specify only one of 'key' or 'by'."
    assert re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", message) is None


@pytest.mark.parametrize(
    ("bus_cls", "method_name", "record_cls"),
    [
        (bus_context.SdkMessagesBus, "get", bus_context.SdkBusMessageRecord),
        (bus_context.SdkEventsBus, "get", bus_context.SdkBusEventRecord),
        (bus_context.SdkLifecycleBus, "get", bus_context.SdkBusLifecycleRecord),
        (bus_context.SdkConversationsBus, "get", bus_context.SdkBusConversationRecord),
        (bus_context.SdkConversationsBus, "get_by_id", bus_context.SdkBusConversationRecord),
        (bus_context.SdkFramesBus, "get", bus_context.SdkBusFrameRecord),
        (bus_context.SdkMemoryBus, "get", bus_context.SdkBusMemoryRecord),
    ],
)
def test_bus_namespace_get_return_annotations_are_tightened(
    bus_cls: type[Any],
    method_name: str,
    record_cls: type[Any],
) -> None:
    method = getattr(bus_cls, method_name)
    hints = typing.get_type_hints(method)
    return_type = hints["return"]
    assert return_type is not object

    expected_list_type = bus_context.SdkBusList[record_cls]
    expected_value_members = {
        expected_list_type,
        Ok[Any],
        Err[Any],
    }
    args = typing.get_args(return_type)
    assert expected_value_members.issubset(set(args))
    assert any(typing.get_origin(arg) is Mapping for arg in args)

    awaitable_args = [arg for arg in args if typing.get_origin(arg) is Awaitable]
    assert len(awaitable_args) == 1
    inner_args = typing.get_args(typing.get_args(awaitable_args[0])[0])
    assert expected_value_members.issubset(set(inner_args))
    assert any(typing.get_origin(arg) is Mapping for arg in inner_args)

    wrap_hints = typing.get_type_hints(bus_cls._wrap_result)
    assert wrap_hints["return"] is not object


# ---------------------------------------------------------------------------
# Task #5.2: Top-level exports of CallChainView & PluginDatabase
# ---------------------------------------------------------------------------


def test_plugin_sdk_top_level_exports_call_chain_view_and_plugin_database() -> None:
    assert "CallChainView" in plugin_api.__all__
    assert "PluginDatabase" in plugin_api.__all__
    assert "CallChainView" in dir(plugin_api)
    assert "PluginDatabase" in dir(plugin_api)
    assert len(plugin_api.__all__) == len(set(plugin_api.__all__))

    assert plugin_api.CallChainView is CallChainView
    assert plugin_api.PluginDatabase is PluginDatabase

    reloaded = importlib.reload(plugin_api)
    assert "CallChainView" in reloaded.__all__
    assert "PluginDatabase" in reloaded.__all__
    assert len(reloaded.__all__) == len(set(reloaded.__all__))
    assert reloaded.CallChainView is CallChainView
    assert reloaded.PluginDatabase is PluginDatabase

    # Ok / Err Rust-style __bool__ contract must remain untouched.
    assert bool(Ok(0)) is True
    assert bool(Err("failure")) is True


def test_call_chain_view_export_remains_lazy_until_accessed() -> None:
    probe = (
        "import sys; "
        "import plugin.sdk.plugin as mod; "
        "assert 'CallChainView' in mod.__all__; "
        "assert 'PluginDatabase' in mod.__all__; "
        "assert 'CallChainView' in dir(mod); "
        "assert 'plugin.sdk.shared.core.call_chain_view' not in sys.modules; "
        "cls = mod.CallChainView; "
        "assert cls.__name__ == 'CallChainView'; "
        "assert 'plugin.sdk.shared.core.call_chain_view' in sys.modules; "
        "print('ok')"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout.strip().splitlines()[-1]
    assert out == "ok"
