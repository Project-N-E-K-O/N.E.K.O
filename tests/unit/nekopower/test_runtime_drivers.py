"""The host selects and authorizes a runtime through the provider contract."""

from __future__ import annotations

import ast
import asyncio
from importlib.util import resolve_name
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from nekopower.host.runtimes import RUNTIME_BUILTIN, RUNTIME_DSH, Runtimes
from nekopower.runtime_drivers import (
    BUILTIN_CAPABILITIES,
    RuntimeCapabilities,
    installation_driver,
    recorded_capabilities,
)


def _driver():
    """Minimal optional provider. No installation, model endpoint or tool process."""
    instance = SimpleNamespace(shutdown=AsyncMock())
    driver = SimpleNamespace(
        name="standin",
        capabilities=RuntimeCapabilities(counts_requests=False, owns_transcript=True),
        create=Mock(return_value=instance),
        installed=Mock(return_value=True),
        wanted=Mock(return_value=True),
        unsupported_reason=Mock(return_value=None),
        prepare=AsyncMock(),
        is_unavailable=lambda exc: isinstance(exc, ValueError),
        retry_seconds=lambda: 120.0,
        approve_plugin=Mock(),
        supports_device_schemas=lambda runtime, model: False,
        opened=lambda runtime, session: False,
        resumed=lambda runtime, session: False,
    )
    return driver, instance


def _registry(driver):
    return Runtimes(on_event=Mock(), callbacks=lambda: "callback", builtin_factory=Mock(), driver=driver)


async def test_optional_provider_can_be_substituted_without_constructing_dsh(monkeypatch):
    from nekopower.host import runtimes as module

    monkeypatch.setattr(module, "installation_driver", lambda *_: pytest.fail("dsh was constructed"))
    driver, runtime = _driver()
    registry = _registry(driver)
    assert not registry.started and registry.capabilities(driver.name) is driver.capabilities
    assert registry.capabilities(RUNTIME_BUILTIN) is BUILTIN_CAPABILITIES
    assert registry.driver_for(RUNTIME_BUILTIN) is None
    assert registry.driver_for(driver.name) is driver
    driver.create.assert_not_called()
    driver.installed.assert_not_called()
    driver.wanted.assert_not_called()

    assert await registry.choose("model") == ("standin", runtime, None)
    assert driver.create.call_args.args[1] == "callback"
    driver.prepare.assert_awaited_once_with(runtime, "model")
    driver.wanted.return_value = False
    assert (await registry.choose("model"))[0] == RUNTIME_BUILTIN
    assert (await registry.choose("model", parent_runtime=driver.name))[1] is runtime
    assert (await registry.choose("model", begun_in=driver.name, parent_runtime=RUNTIME_BUILTIN))[1] is runtime
    driver.create.assert_called_once()
    assert not await registry.retire(lambda: True)
    assert await registry.retire(lambda: False)
    runtime.shutdown.assert_awaited_once_with()
    assert registry.get(driver.name) is None and registry.get(RUNTIME_BUILTIN) is not None


async def test_failed_prepare_is_backed_off_only_for_new_sessions():
    driver, runtime = _driver()
    registry = _registry(driver)
    driver.unsupported_reason.return_value = "unsupported"
    assert (await registry.choose("bad_model"))[2] == "unsupported"
    driver.create.assert_not_called()
    assert registry.last_error is None

    driver.unsupported_reason.return_value = None
    driver.prepare.side_effect = ValueError("unavailable")
    assert (await registry.choose("model"))[2] == "unavailable"
    driver.prepare.side_effect = None
    assert (await registry.choose("model"))[0] == RUNTIME_BUILTIN
    driver.prepare.assert_awaited_once()
    assert (await registry.choose("model", begun_in=driver.name))[1] is runtime
    assert registry.last_error is None
    driver.prepare.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await registry.choose("model")
    assert registry.last_error is None


@pytest.mark.parametrize("name", [None, "unrecognized", RUNTIME_BUILTIN, "standin"])
async def test_native_callback_requires_the_session_drivers_own_authority(name):
    from nekopower.host.task_agents.callbacks import CallbacksMixin

    driver, _ = _driver()
    session = SimpleNamespace(session_id="s", runtime_name=name, closing=False, job_sources={"proof": 1})
    manager = SimpleNamespace(_runtimes=_registry(driver), _held_by={"s": "c"}, _sessions={"c": session})
    reply = await CallbacksMixin._cb_execution_action(
        manager, "s", {"phase": "release", "receipt": "proof"}, native=True,
    )
    assert reply == {"allow": False} and session.job_sources == {"proof": 1}


def test_provider_resolves_model_tool_and_plugin_policy_at_call_time(monkeypatch):
    from config import nekopower_settings
    from nekopower.dsh import forward, plugin_command, profile
    from nekopower.host import reports

    installed = SimpleNamespace(plugin_manager=SimpleNamespace(approve=Mock()))
    driver = installation_driver(installed)
    actions = recorded_capabilities(RUNTIME_DSH).native_actions
    assert actions is not None and (actions.audit_kind, actions.grant_scope) == ("dsh_native", "dsh-stock")
    monkeypatch.setattr(nekopower_settings, "DSH_RETRY_SECONDS", 7.5)
    monkeypatch.setattr(forward, "unsupported_reason", lambda model: f"unsupported {model}")
    monkeypatch.setattr(profile, "GATED_TOOLS", ("test-only",))
    monkeypatch.setattr(plugin_command, "adds_plugin", lambda command: command == "sentinel")
    approve = Mock()
    monkeypatch.setattr(installed.plugin_manager, "approve", approve)
    assert driver.retry_seconds() == 7.5
    assert driver.unsupported_reason("sentinel") == "unsupported sentinel"
    assert actions.gated_tools() == ("test-only",)
    assert reports._wording({"category": "run_command", "detail": {"command": "sentinel"}}) == "dsh_plugin_add"
    assert reports._wording({"category": "run_command", "detail": {"command": "nothing"}}) == "run_command"
    driver.approve_plugin("sentinel", "folder")
    approve.assert_called_once_with("sentinel", "folder")


def _provider_imports(source, package):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
        else:
            continue
        if any(name == "nekopower.dsh" or name.startswith("nekopower.dsh.") for name in names):
            yield node.lineno


def test_host_resolves_optional_code_through_runtime_drivers():
    root = Path(__file__).resolve().parents[3]
    host = root / "nekopower" / "host"
    assert list(_provider_imports("from ...dsh import profile", "nekopower.host.task_agents")) == [1]
    assert list(_provider_imports("from nekopower import dsh as alias", "nekopower.host")) == [1]
    assert list(_provider_imports("import nekopower.dsh.forward", "nekopower.host")) == [1]
    targets = [host / "runtimes.py", host / "reports.py", *(host / "task_agents").rglob("*.py")]
    violations = []
    for path in targets:
        package = ".".join(path.parent.relative_to(root).parts)
        violations.extend((str(path.relative_to(root)), line) for line in _provider_imports(path.read_bytes(), package))
    assert not violations


def test_legacy_runtime_factory_keeps_launch_and_plugin_command_hooks(monkeypatch):
    import nekopower.dsh as dsh
    from nekopower.host.runtimes import default_dsh_runtime_factory

    installed = SimpleNamespace(launch=Mock(), plugin_manager=SimpleNamespace(serve_command=Mock()))
    build = Mock()
    monkeypatch.setattr(dsh, "DshRuntime", build)
    assert default_dsh_runtime_factory("sink", "callbacks", installed) is build.return_value
    build.assert_called_once_with(
        "sink", "callbacks", launch=installed.launch, plugin_command=installed.plugin_manager.serve_command,
    )
    installed.launch.assert_not_called()
    installed.plugin_manager.serve_command.assert_not_called()


def test_recorded_provider_policy_is_lightweight_and_does_not_inspect_an_installation(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def inspect_import(name, globals=None, locals=None, fromlist=(), level=0):
        if level:
            name_to_check = resolve_name("." * level + name, globals["__package__"])
        else:
            name_to_check = name
        if name_to_check.startswith("nekopower.dsh.") and name_to_check != "nekopower.dsh.provider":
            pytest.fail(f"inspected a live driver module: {name_to_check}")
        if name_to_check == "nekopower.dsh" and fromlist and "DshRuntime" in fromlist:
            pytest.fail("constructed dsh")
        return real_import(name, globals, locals, fromlist, level)

    with monkeypatch.context() as guard:
        guard.setattr(builtins, "__import__", inspect_import)
        assert recorded_capabilities(RUNTIME_DSH).owns_transcript
        assert not recorded_capabilities(RUNTIME_BUILTIN).owns_transcript
        installation = SimpleNamespace(installed=Mock(), wanted=Mock())
        driver = installation_driver(installation)
        assert _registry(driver).driver_for(RUNTIME_DSH) is driver
        installation.installed.assert_not_called()
        installation.wanted.assert_not_called()
