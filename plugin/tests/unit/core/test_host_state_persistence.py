"""Consolidated plugin host state restore and persistence tests."""

from __future__ import annotations


# ---------------------------------------------------------------------------
# Merged from test_host_state_restore_async.py
# ---------------------------------------------------------------------------

import ast
from pathlib import Path


def _is_restore_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    return (isinstance(func, ast.Name) and func.id == "restore_frozen_plugin_state") or (
        isinstance(func, ast.Attribute) and func.attr == "restore_frozen_plugin_state"
    )


def _is_asyncio_run_restore(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    is_asyncio_run = (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "asyncio"
        and func.attr == "run"
    )
    return is_asyncio_run and bool(node.args) and _is_restore_call(node.args[0])


def test_host_uses_async_state_restore_calls() -> None:
    core_dir = Path(__file__).resolve().parent.parent.parent.parent / "core"
    kernel_path = core_dir / "tenant_kernel.py"
    runner_path = core_dir / "child_runner.py"
    worker_path = core_dir / "shared_worker.py"

    kernel_text = kernel_path.read_text(encoding="utf-8")
    runner_tree = ast.parse(runner_path.read_text(encoding="utf-8"), filename=str(runner_path))
    worker_tree = ast.parse(worker_path.read_text(encoding="utf-8"), filename=str(worker_path))

    assert "await state_persistence.has_saved_state()" in kernel_text
    assert "await state_persistence.load(instance)" in kernel_text
    assert "await state_persistence.clear()" in kernel_text

    # child_runner.py must execute restore_frozen_plugin_state via asyncio.run(...),
    # never as an unawaited bare call.
    assert any(_is_asyncio_run_restore(node) for node in ast.walk(runner_tree)), (
        "child_runner.py must execute restore_frozen_plugin_state(...) via asyncio.run(...)"
    )

    # shared_worker.py must await restore_frozen_plugin_state(...).
    assert any(
        isinstance(node, ast.Await) and _is_restore_call(node.value)
        for node in ast.walk(worker_tree)
    ), "shared_worker.py must await restore_frozen_plugin_state(...)"


# ---------------------------------------------------------------------------
# Merged from test_host_state_persist_result.py
# ---------------------------------------------------------------------------

import logging
from types import SimpleNamespace

import pytest

from plugin.core.entry_executor import EntryExecutor
from plugin.core.host import _persist_plugin_state
from plugin.sdk.shared.models import Err, Ok
from plugin.sdk.shared.models.exceptions import TransportError


class _RecordingLog:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: object) -> None:
        self.warnings.append(message.format(*args))


@pytest.mark.asyncio
async def test_persist_plugin_state_raises_on_err_result() -> None:
    class _FailingPersistence:
        async def save(self, instance: object):
            del instance
            return Err(TransportError("disk full"))

    instance = SimpleNamespace(_state_persistence=_FailingPersistence())
    log = _RecordingLog()

    with pytest.raises(RuntimeError, match="state persistence save failed"):
        await _persist_plugin_state(instance, ["counter"], "freeze", log=log)

    assert len(log.warnings) == 1
    assert "freeze" in log.warnings[0]


@pytest.mark.asyncio
async def test_persist_plugin_state_allows_ok_false_for_off_backend() -> None:
    class _DisabledPersistence:
        async def save(self, instance: object):
            del instance
            return Ok(False)

    instance = SimpleNamespace(_state_persistence=_DisabledPersistence())
    log = _RecordingLog()

    await _persist_plugin_state(instance, ["counter"], "freeze", log=log)
    assert log.warnings == []


@pytest.mark.asyncio
async def test_persist_plugin_state_does_not_mask_internal_type_error() -> None:
    calls = 0

    class _InternalTypeErrorPersistence:
        async def save(self, instance: object):
            nonlocal calls
            del instance
            calls += 1
            raise TypeError("cannot serialize object")

    instance = SimpleNamespace(_state_persistence=_InternalTypeErrorPersistence())

    with pytest.raises(TypeError, match="cannot serialize object"):
        await _persist_plugin_state(instance, ["counter"], "auto")

    assert calls == 1


@pytest.mark.asyncio
async def test_persist_plugin_state_supports_legacy_three_arg_save() -> None:
    seen: list[tuple[object, list[str], str]] = []

    class _LegacyPersistence:
        async def save(self, instance: object, keys: list[str], *, reason: str = ""):
            seen.append((instance, list(keys), reason))
            return Ok(True)

    instance = SimpleNamespace(_freeze_checkpoint=_LegacyPersistence())
    await _persist_plugin_state(instance, ["a", "b"], "freeze")

    assert seen == [(instance, ["a", "b"], "freeze")]


@pytest.mark.asyncio
async def test_entry_executor_logs_failure_when_persist_rejects_err_result(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _FailingPersistence:
        async def save(self, instance: object):
            del instance
            return Err(TransportError("io failure"))

    class _Plugin:
        async def ping(self) -> dict[str, str]:
            return {"pong": "ok"}

    import contextlib

    instance = _Plugin()
    instance._state_persistence = _FailingPersistence()  # type: ignore[attr-defined]
    ctx = SimpleNamespace(
        _handler_scope=lambda _name: contextlib.nullcontext(),
        _run_scope=lambda _run_id: contextlib.nullcontext(),
        _character_scope=lambda _character: contextlib.nullcontext(),
    )

    async def _persist(reason: str) -> None:
        await _persist_plugin_state(instance, ["counter"], reason)

    executor = EntryExecutor(
        plugin_id="demo",
        context=ctx,
        instance=instance,
        entries={"ping": instance.ping},
        metadata={},
        events={},
        default_timeout=5.0,
        refresh=lambda: None,
        should_persist=lambda _m: True,
        persist=_persist,
        logger=logging.getLogger("test.entry_executor"),
    )

    with caplog.at_level(logging.WARNING, logger="test.entry_executor"):
        result = await executor.invoke(
            event_type="plugin_entry",
            event_id="ping",
            args={},
        )

    assert result == {"pong": "ok"}
    assert any("Plugin state persistence failed" in rec.message for rec in caplog.records)


# ---------------------------------------------------------------------------
# Merged from test_host_persist_mode.py
# ---------------------------------------------------------------------------

import pytest

from plugin.core.host import _resolve_persist_mode
from plugin.sdk.shared.core.base import NekoPluginBase
from plugin.sdk.shared.storage.state import PluginStatePersistence


class _BasePlugin(NekoPluginBase):
    pass


class _AutoBasePlugin(NekoPluginBase):
    __persist_mode__ = "auto"


class _FreezeModeBasePlugin(NekoPluginBase):
    __freeze_mode__ = "manual"


def _Plugin() -> NekoPluginBase:
    # Real plugins subclass NekoPluginBase; skip __init__, which needs a host context.
    return object.__new__(_BasePlugin)


def _AutoPlugin() -> NekoPluginBase:
    return object.__new__(_AutoBasePlugin)


class _NonBaseFreezePlugin:
    # Objects without __persist_mode__ fall back to __freeze_mode__.
    __freeze_mode__ = "manual"


@pytest.mark.parametrize(
    ("instance", "effective_cfg", "expected"),
    [
        # An explicit [plugin_state] "off" is final; the legacy table must not turn it back on.
        (_Plugin(), {"plugin_state": {"persist_mode": "off"}, "plugin_checkpoint": {"freeze_mode": "auto"}}, "off"),
        # Only the legacy table: still honoured.
        (_Plugin(), {"plugin_checkpoint": {"freeze_mode": "auto"}}, "auto"),
        # [plugin_state] present without persist_mode: falls back to the legacy table.
        (_Plugin(), {"plugin_state": {"backend": "file"}, "plugin_checkpoint": {"freeze_mode": "manual"}}, "manual"),
        # Invalid [plugin_state].persist_mode: falls back to the legacy table.
        (_Plugin(), {"plugin_state": {"persist_mode": "always"}, "plugin_checkpoint": {"freeze_mode": "auto"}}, "auto"),
        # Neither table: the default.
        (_Plugin(), {}, "off"),
        # New table auto.
        (_Plugin(), {"plugin_state": {"persist_mode": "auto"}}, "auto"),
        (_Plugin(), {"plugin_state": {"persist_mode": "auto"}, "plugin_checkpoint": {"freeze_mode": "off"}}, "auto"),
        # Invalid legacy value is ignored.
        (_Plugin(), {"plugin_checkpoint": {"freeze_mode": "always"}}, "off"),
        # Instance defaults still apply when config is silent, and config overrides them.
        (_AutoPlugin(), {}, "auto"),
        (_AutoPlugin(), {"plugin_checkpoint": {"freeze_mode": "off"}}, "auto"),
        (_AutoPlugin(), {"plugin_state": {"persist_mode": "off"}}, "off"),
        (_NonBaseFreezePlugin(), {}, "manual"),
        # NekoPluginBase defines __persist_mode__ = "off", so __freeze_mode__ is not read there.
        (object.__new__(_FreezeModeBasePlugin), {}, "off"),
        # Non-table sections are ignored.
        (_Plugin(), {"plugin_state": "off", "plugin_checkpoint": {"freeze_mode": "auto"}}, "auto"),
        (_Plugin(), {"plugin_checkpoint": "auto"}, "off"),
    ],
)
def test_resolve_persist_mode(instance: object, effective_cfg: dict, expected: str) -> None:
    assert _resolve_persist_mode(instance, effective_cfg) == expected


@pytest.mark.parametrize("mode", PluginStatePersistence.VALID_PERSIST_MODES)
def test_host_applies_the_persist_modes_check_accepts(mode: str) -> None:
    # check validates against the same constant; every value it accepts must take effect.
    assert PluginStatePersistence.VALID_PERSIST_MODES == ("auto", "manual", "off")
    assert _resolve_persist_mode(_Plugin(), {"plugin_state": {"persist_mode": mode}}) == mode
    assert _resolve_persist_mode(_Plugin(), {"plugin_checkpoint": {"freeze_mode": mode}}) == mode


class _PersistModeRecordingLog:
    def __init__(self) -> None:
        self.warnings: list[str] = []

    def warning(self, message: str, *args: object) -> None:
        self.warnings.append(message.format(*args))

    def debug(self, message: str, *args: object) -> None:
        pass


class _InvalidModeBasePlugin(NekoPluginBase):
    __persist_mode__ = "always"


@pytest.mark.parametrize(
    "effective_cfg",
    [{}, {"plugin_checkpoint": {"freeze_mode": "auto"}}],
)
def test_invalid_class_persist_mode_warns_and_keeps_its_value(effective_cfg: dict) -> None:
    log = _PersistModeRecordingLog()

    result = _resolve_persist_mode(object.__new__(_InvalidModeBasePlugin), effective_cfg, "demo_plugin", log)

    # Behaviour unchanged: the invalid value is kept and still blocks the legacy fallback.
    assert result == "always"
    (warning,) = log.warnings
    assert "demo_plugin" in warning and "'always'" in warning


def test_valid_class_persist_mode_does_not_warn() -> None:
    log = _PersistModeRecordingLog()

    assert _resolve_persist_mode(_AutoPlugin(), {}, "demo_plugin", log) == "auto"
    assert log.warnings == []


@pytest.mark.parametrize(
    "effective_cfg",
    [{"plugin_state": {"persist_mode": "manual"}}, {"plugin_state": {"persist_mode": "off"}}],
)
def test_invalid_class_persist_mode_overridden_by_config_does_not_warn(effective_cfg: dict) -> None:
    log = _PersistModeRecordingLog()

    result = _resolve_persist_mode(object.__new__(_InvalidModeBasePlugin), effective_cfg, "demo_plugin", log)

    assert result == effective_cfg["plugin_state"]["persist_mode"]
    assert log.warnings == []
