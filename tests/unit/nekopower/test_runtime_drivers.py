# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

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


@pytest.mark.parametrize(
    ("hook", "owner", "calls"),
    [("wanted", None, 1), ("unsupported_reason", None, 1), ("installed", None, 1),
     ("installed", "standin", 1), ("installed", "standin", 2)],
)
@pytest.mark.parametrize("cancelled", [False, True])
async def test_selection_probes_fail_over_but_never_swallow_cancellation(hook, owner, calls, cancelled):
    driver, runtime = _driver()
    probe = getattr(driver, hook)
    failure = asyncio.CancelledError() if cancelled else PermissionError("probe denied")
    probe.side_effect = [True] * (calls - 1) + [failure]
    registry = _registry(driver)

    if cancelled:
        with pytest.raises(asyncio.CancelledError):
            await registry.choose("model", begun_in=owner)
        assert not registry.started and registry.last_error is None
    else:
        name, fallback, reason = await registry.choose("model", begun_in=owner)
        assert name == RUNTIME_BUILTIN and fallback is registry.builtin()
        assert reason == registry.last_error and "PermissionError" in reason
        # A fresh commission must not immediately repeat the broken probe.
        assert "a moment ago" in (await registry.choose("model"))[2]
    assert probe.call_count == calls
    driver.create.assert_not_called()

    probe.side_effect = None
    assert (await registry.choose("model", begun_in=driver.name))[1] is runtime
    assert registry.last_error is None


async def test_registered_transcript_receipt_controls_resume_and_fork(tmp_path):
    from nekopower.host.task_agents import _begun_in
    from nekopower.host.task_agents.forks_beside import ForkRefused, ForksBesideMixin

    driver, runtime = _driver()
    driver.capabilities = RuntimeCapabilities(
        owns_transcript=True, has_transcript=lambda folder: (folder / "standin.session").is_file(),
    )
    driver.wanted.return_value = False
    registry = _registry(driver)
    saved = SimpleNamespace(runtime=driver.name)
    assert registry.session_owner(saved, tmp_path, _begun_in) is None
    (tmp_path / "standin.session").write_text("ready", encoding="utf-8")
    owner = registry.session_owner(saved, tmp_path, _begun_in)
    assert owner == driver.name and (await registry.choose("model", begun_in=owner))[1] is runtime
    driver.wanted.assert_not_called()
    manager = SimpleNamespace(_runtimes=registry, _ledger=SimpleNamespace(get_session=AsyncMock(return_value=saved)))
    with pytest.raises(ForkRefused, match="standin"):
        await ForksBesideMixin._fork(manager, "s", name=None, upto=None)
    assert registry.get(RUNTIME_BUILTIN) is None


@pytest.mark.parametrize("owner", [RUNTIME_BUILTIN, RUNTIME_DSH, "standin"])
async def test_relocated_session_uses_its_owners_receipt_even_with_a_stale_other_record(tmp_path, owner):
    from nekopower.host.paths import DSH_SESSION_NAME, TRANSCRIPT_NAME
    from nekopower.host.task_agents import _begun_in
    from nekopower.host.task_agents.delegation import DelegationMixin

    driver, runtime = _driver()
    driver.capabilities = RuntimeCapabilities(
        owns_transcript=True, has_transcript=lambda folder: (folder / "standin.session").is_file(),
    )
    driver.wanted.return_value = False
    registry = _registry(driver)
    manager = DelegationMixin()
    manager._runtimes = registry
    recorded, current = tmp_path / "old", tmp_path / "current"
    recorded.mkdir()
    current.mkdir()
    manager._paths = SimpleNamespace(session_dir=lambda *_: current)
    saved = SimpleNamespace(id="s", project="p", session_dir=str(recorded), runtime=owner)
    receipt = {RUNTIME_BUILTIN: TRANSCRIPT_NAME, RUNTIME_DSH: DSH_SESSION_NAME, driver.name: "standin.session"}[owner]
    other = TRANSCRIPT_NAME if owner != RUNTIME_BUILTIN else DSH_SESSION_NAME

    assert manager._session_dir_of(saved) == recorded
    (current / receipt).write_text("ready", encoding="utf-8")
    assert manager._session_dir_of(saved) == current
    (recorded / other).write_text("stale", encoding="utf-8")
    directory = manager._session_dir_of(saved)
    assert directory == current
    assert registry.session_owner(saved, directory, _begun_in) == owner
    if owner == driver.name:
        assert (await registry.choose("model", begun_in=owner))[1] is runtime
        driver.wanted.assert_not_called()

    (recorded / receipt).write_text("also ready", encoding="utf-8")
    assert manager._session_dir_of(saved) == recorded


@pytest.mark.parametrize("owner", [RUNTIME_DSH, "standin"])
@pytest.mark.parametrize("allow_tools", [False, True])
async def test_side_ask_refuses_private_transcripts_before_selecting_a_model(tmp_path, owner, allow_tools):
    from nekopower.host.paths import DSH_SESSION_NAME, TRANSCRIPT_NAME
    from nekopower.host.task_agents.steering import SteeringMixin

    driver, _ = _driver()
    receipt = DSH_SESSION_NAME if owner == RUNTIME_DSH else "standin.session"
    (tmp_path / receipt).write_text("ready", encoding="utf-8")
    (tmp_path / TRANSCRIPT_NAME).write_text("stale", encoding="utf-8")
    saved = SimpleNamespace(id="s", runtime=owner)
    manager = SimpleNamespace(
        _runtimes=_registry(driver), _closed=False, _held_by={},
        _ledger=SimpleNamespace(get_session=AsyncMock(return_value=saved)),
        _session_dir_of=lambda _: tmp_path,
        session_model=AsyncMock(side_effect=AssertionError("a private transcript cannot be forked")),
    )
    with pytest.raises(RuntimeError, match="only supported in the built-in runtime"):
        await SteeringMixin.side_ask(manager, "s", "test", allow_tools=allow_tools)
    manager.session_model.assert_not_awaited()
    driver.create.assert_not_called()


async def test_transcript_receipt_controls_console_and_task_feedback(monkeypatch, tmp_path):
    import threading

    import httpx2 as httpx
    from fastapi import FastAPI

    from app.agent_server.api_console import TOKEN_HEADER, build_console_router
    from config.prompts import prompts_nekopower_sessions as words
    from nekopower import runtime_drivers
    from nekopower.host.paths import DSH_SESSION_NAME, TRANSCRIPT_NAME
    from nekopower.host.task_agents import _begun_in
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    loop_thread = threading.get_ident()
    probes = []
    unavailable = False

    def has_receipt(folder):
        probes.append(threading.get_ident())
        if unavailable:
            raise OSError("receipt temporarily unreadable")
        return (folder / "standin.session").is_file()

    driver, _ = _driver()
    driver.capabilities = RuntimeCapabilities(owns_transcript=True, has_transcript=has_receipt)
    driver.installation = object()
    driver.bind_plugin_restart = Mock()
    driver.forget_session = Mock()
    driver.close_plugins = AsyncMock()
    monkeypatch.setattr(runtime_drivers, "installation_driver", Mock(return_value=driver))
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False)
    try:
        manager = host.task_agents
        session = await host.ledger.create_session(kind="single", name="Garden", lanlan_name="Lan", runtime=driver.name)
        folder = manager.session_dir_of(session)
        folder.mkdir(parents=True, exist_ok=True)
        app = FastAPI()
        app.include_router(build_console_router(AsyncMock(return_value=host), lambda: "test"))
        path = f"/console/familiars/{session.id}/transcript"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://agent.test", headers={TOKEN_HEADER: "test"},
        ) as client:
            async def assert_reason(expected):
                for suffix in ("", "/search?q=beans"):
                    response = await client.get(path + suffix)
                    assert response.status_code == 200
                    page = response.json()
                    assert (page["readable"], page.get("reason")) == (expected is None, expected)

            await assert_reason("empty")
            # A leftover receipt from another driver does not establish ownership.
            (folder / DSH_SESSION_NAME).write_text("{}", encoding="utf-8")
            await assert_reason("empty")
            (folder / "standin.session").write_text("ready", encoding="utf-8")
            assert await asyncio.to_thread(manager._runtimes.session_owner, session, folder, _begun_in) == driver.name
            await assert_reason("other_runtime")
            # An empty local file is not a conversation, and a failed probe isn't evidence of absence.
            (folder / TRANSCRIPT_NAME).touch()
            await assert_reason("other_runtime")
            unavailable = True
            for suffix in ("", "/search?q=beans"):
                response = await client.get(path + suffix)
                assert response.status_code == 409 and response.json()["detail"]["code"] == "record_unreadable"
            unavailable = False

            caller = SimpleNamespace(session_id="sender", parent_id=None, lanlan_name="Lan")
            monkeypatch.setattr(manager, "_caller", AsyncMock(return_value=caller))
            monkeypatch.setattr(manager, "available", AsyncMock(return_value=(True, "")))
            for runtime, reason in ((driver.name, "other_runtime"), (RUNTIME_DSH, "dsh")):
                await host.ledger.update_session(session.id, runtime=runtime)
                await assert_reason(reason)
                for what in ("read", "search"):
                    note = await manager._cb_session_read(
                        "sender", {"session": session.id, "what": what, "query": "beans"},
                    )
                    assert note == {"text": words.RECORD_UNAVAILABLE[reason]}
                with pytest.raises(RuntimeError) as refused:
                    await manager._cb_session_ask("sender", {"session": session.id, "question": "When?"})
                assert str(refused.value) == words.ASK_REFUSALS[reason].format(name=session.name)

            # Existing built-in history remains readable even if either receipt survives.
            (folder / TRANSCRIPT_NAME).write_text(
                '{"type":"message","message":{"role":"user","content":"hello"}}\n', encoding="utf-8",
            )
            unavailable = True  # Reading available local history must not require another driver's probe.
            for runtime in (RUNTIME_DSH, driver.name, RUNTIME_BUILTIN):
                await host.ledger.update_session(session.id, runtime=runtime)
                await assert_reason(None)
        assert probes and loop_thread not in probes
        driver.create.assert_not_called()
    finally:
        await host.shutdown()


def test_transcript_and_preset_policy_are_independent_of_runtime_names():
    from nekopower.runtime_drivers import NativeActions

    # Access to native actions does not imply a shared process-wide role prompt.
    other = RuntimeCapabilities(owns_transcript=True, native_actions=NativeActions("audit", "scope", tuple))
    assert not other.preset_in_message and other.transcript_reason == "other_runtime"
    shipped = recorded_capabilities(RUNTIME_DSH)
    assert shipped.preset_in_message and shipped.transcript_reason == "dsh"


def test_task_and_console_transcript_readers_do_not_branch_on_driver_names():
    root = Path(__file__).resolve().parents[3] / "nekopower" / "host"
    violations = []
    for path in (root / "service.py", *(root / "task_agents").glob("*.py")):
        tree = ast.parse(path.read_bytes())
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "DSH_SESSION_NAME" and path.name == "service.py":
                violations.append((path.name, node.lineno))
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
            elif isinstance(node, ast.Subscript):
                operands = [node.slice]
            else:
                continue
            if any(
                (isinstance(value, ast.Constant) and value.value == RUNTIME_DSH)
                or (isinstance(value, ast.Name) and value.id == "RUNTIME_DSH")
                for value in operands
            ):
                violations.append((path.name, node.lineno))
    assert not violations


async def test_a_replacement_driver_never_inherits_a_previous_providers_sessions():
    driver, _ = _driver()
    registry = _registry(driver)
    for owner in (RUNTIME_DSH, "retired"):
        name, runtime, reason = await registry.choose("model", begun_in=owner, parent_runtime=driver.name)
        assert (name, runtime, reason) == (RUNTIME_BUILTIN, registry.builtin(), f"{owner} is no longer installed")
        assert await registry.choose("model", parent_runtime=owner) == (RUNTIME_BUILTIN, runtime, None)
    assert registry.last_error is None
    driver.wanted.assert_not_called()
    driver.installed.assert_not_called()
    driver.create.assert_not_called()


@pytest.mark.parametrize("name", [None, "unrecognized", RUNTIME_BUILTIN, RUNTIME_DSH, "standin"])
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
    targets = host.rglob("*.py")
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


async def test_provider_holds_install_changes_under_retirement_and_never_starts_a_runtime():
    plugins = SimpleNamespace(
        bind=Mock(), aclose=AsyncMock(), look=AsyncMock(), overview=Mock(return_value={"plugins": []}),
    )
    installation = SimpleNamespace(
        installed=Mock(return_value=False), install=AsyncMock(), uninstall=AsyncMock(),
        plugin_manager=plugins, status=Mock(return_value={"installed": False}),
        set_preference=Mock(), forget_session=Mock(return_value=True),
    )
    factory = Mock()
    provider = installation_driver(installation, factory)
    events = []

    async def retire(work=None, *, clear=None):
        events.append("lock")
        if clear is not None:
            await clear()
        if work is not None:
            await work()
        events.append("release")
        return True

    async def install(progress):
        events.append(("install", progress))

    async def uninstall(*, purge):
        events.append(("uninstall", purge))

    installation.install.side_effect = install
    installation.uninstall.side_effect = uninstall
    assert await provider.status() == {"installed": False}
    assert await provider.plugins(None) == {"plugins": []}
    plugins.look.assert_not_awaited()
    await provider.install(retire, "callback")
    installation.installed.return_value = True
    await provider.install(retire, "ignored")
    await provider.uninstall(retire, purge=True)
    assert events == ["lock", ("install", "callback"), "release", "lock", ("uninstall", True), "release"]
    await provider.set_preference("auto")
    installation.set_preference.assert_called_once_with("auto")
    assert await provider.plugins(SimpleNamespace(running_plugins=["local"])) == {"plugins": []}
    plugins.look.assert_awaited_once()
    plugins.overview.assert_called_with(["local"])
    await provider.close_plugins()
    plugins.aclose.assert_awaited_once()
    factory.assert_not_called()


async def test_service_uses_one_provider_for_the_console_and_commissions(monkeypatch, tmp_path):
    from nekopower import runtime_drivers
    from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host

    driver, _ = _driver()
    driver.name = RUNTIME_DSH
    driver.installation = object()
    driver.bind_plugin_restart = Mock()
    driver.forget_session = Mock()
    driver.status = AsyncMock(return_value={"installed": True})
    driver.plugins = AsyncMock(return_value={"plugins": []})
    driver.close_plugins = AsyncMock()
    register = Mock(return_value=driver)
    monkeypatch.setattr(runtime_drivers, "installation_driver", register)
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False)
    try:
        register.assert_called_once()
        assert host.dsh is driver.installation
        assert host.task_agents._runtimes.installed_driver is driver
        assert await host.dsh_status() == {"installed": True, "sessions": 0, "fallback_reason": None}
        assert await host.dsh_plugins() == {"plugins": []}
        driver.bind_plugin_restart.assert_called_once()
        driver.plugins.assert_awaited_once_with(None)
        driver.create.assert_not_called()
    finally:
        await host.shutdown()
    driver.close_plugins.assert_awaited_once()


async def test_retirement_uses_the_registered_owner_and_cannot_replace_a_busy_runtime():
    from nekopower.host.task_agents import TaskAgentManager

    driver, instance = _driver()
    registry = _registry(driver)
    await registry.choose("model")
    owner = SimpleNamespace(_runtimes=registry, sessions_in=Mock(return_value=["busy"]))
    work = AsyncMock()
    assert not await TaskAgentManager.stop_dsh(owner, work)
    owner.sessions_in.assert_called_once_with(driver.name)
    work.assert_not_awaited()
    instance.shutdown.assert_not_awaited()
    owner.sessions_in.return_value = []
    assert await TaskAgentManager.stop_dsh(owner, work)
    instance.shutdown.assert_awaited_once()
    work.assert_awaited_once()


async def test_native_callback_uses_the_registered_profile_and_releases_only_its_session_receipt():
    from nekopower.host.task_agents.callbacks import CallbacksMixin

    driver, _ = _driver()
    driver.capabilities = recorded_capabilities(RUNTIME_DSH)
    session = SimpleNamespace(session_id="s", runtime_name=driver.name, closing=False, job_sources={"ours": 1, "other": 2})
    manager = SimpleNamespace(_runtimes=_registry(driver), _held_by={"s": "c"}, _sessions={"c": session})
    reply = await CallbacksMixin._cb_execution_action(
        manager, "s", {"phase": "release", "receipt": "ours"}, native=True,
    )
    assert reply == {"allow": False} and session.job_sources == {"other": 2}
