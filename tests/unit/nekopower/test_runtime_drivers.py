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
    UNKNOWN_CAPABILITIES,
    RuntimeCapabilities,
    dsh_driver,
    recorded_capabilities,
    shipped_drivers,
)


def _driver(name="standin"):
    """Minimal optional provider. No installation, model endpoint or tool process."""
    instance = SimpleNamespace(shutdown=AsyncMock())
    driver = SimpleNamespace(
        name=name,
        capabilities=RuntimeCapabilities(counts_requests=False, owns_transcript=True),
        create=Mock(return_value=instance),
        installed=Mock(return_value=True),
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


class Registry(Runtimes):
    """The registry, with where a session goes and the making ready of it asked for in one call, as a start does."""

    async def go(self, model, *, begun_in=None, asked=None, parent_runtime=None):
        where = await self.destination(begun_in=begun_in, asked=asked, parent_runtime=parent_runtime)
        return await self.choose(model, where)


def _registry(*drivers, default=None):
    """Runtimes with these beside the built-in one; new work goes to the first of them unless ``default`` says otherwise."""
    return Registry(
        on_event=Mock(), callbacks=lambda: "callback", builtin_factory=Mock(), drivers=drivers,
        default=default or (lambda: drivers[0].name),
    )


async def test_optional_provider_can_be_registered_without_constructing_dsh(monkeypatch):
    from nekopower.host import runtimes as module

    monkeypatch.setattr(module, "dsh_driver", lambda *_: pytest.fail("dsh was constructed"))
    driver, runtime = _driver()
    default = Mock(return_value=driver.name)
    registry = _registry(driver, default=default)
    assert not registry.started and registry.capabilities(driver.name) is driver.capabilities
    assert registry.capabilities(RUNTIME_BUILTIN) is BUILTIN_CAPABILITIES
    assert registry.driver_for(RUNTIME_BUILTIN) is None
    assert registry.driver_for(driver.name) is driver
    driver.create.assert_not_called()
    driver.installed.assert_not_called()
    default.assert_not_called()

    assert await registry.go("model") == ("standin", runtime, None)
    assert driver.create.call_args.args[1] == "callback"
    driver.prepare.assert_awaited_once_with(runtime, "model")
    default.return_value = RUNTIME_BUILTIN
    assert (await registry.go("model"))[0] == RUNTIME_BUILTIN
    assert (await registry.go("model", parent_runtime=driver.name))[1] is runtime
    assert (await registry.go("model", begun_in=driver.name, parent_runtime=RUNTIME_BUILTIN))[1] is runtime
    driver.create.assert_called_once()
    assert not await registry.retire(driver.name, lambda: True)
    assert await registry.retire(driver.name, lambda: False)
    runtime.shutdown.assert_awaited_once_with()
    assert registry.get(driver.name) is None and registry.get(RUNTIME_BUILTIN) is not None


async def test_failed_prepare_is_backed_off_only_for_new_sessions():
    driver, runtime = _driver()
    registry = _registry(driver)
    driver.unsupported_reason.return_value = "unsupported"
    assert (await registry.go("bad_model"))[2] == "unsupported"
    driver.create.assert_not_called()
    assert registry.last_error_of("standin") is None

    driver.unsupported_reason.return_value = None
    driver.prepare.side_effect = ValueError("unavailable")
    assert (await registry.go("model"))[2] == "unavailable"
    driver.prepare.side_effect = None
    assert (await registry.go("model"))[0] == RUNTIME_BUILTIN
    driver.prepare.assert_awaited_once()
    assert (await registry.go("model", begun_in=driver.name))[1] is runtime
    assert registry.last_error_of("standin") is None
    driver.prepare.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await registry.go("model")
    assert registry.last_error_of("standin") is None


@pytest.mark.parametrize(
    ("hook", "owner", "calls"),
    [("unsupported_reason", None, 1), ("installed", None, 1), ("installed", None, 2),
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
            await registry.go("model", begun_in=owner)
        assert not registry.started and registry.last_error_of("standin") is None
    else:
        name, fallback, reason = await registry.go("model", begun_in=owner)
        assert name == RUNTIME_BUILTIN and fallback is registry.builtin()
        assert reason == registry.last_error_of("standin") and "PermissionError" in reason
        # A fresh commission must not immediately repeat the broken probe.
        assert "a moment ago" in (await registry.go("model"))[2]
    assert probe.call_count == calls
    driver.create.assert_not_called()

    probe.side_effect = None
    assert (await registry.go("model", begun_in=driver.name))[1] is runtime
    assert registry.last_error_of("standin") is None


async def test_registered_transcript_receipt_controls_resume_and_fork(tmp_path):
    from nekopower.host.task_agents import _begun_in
    from nekopower.host.task_agents.forks_beside import ForkRefused, ForksBesideMixin

    driver, runtime = _driver()
    driver.capabilities = RuntimeCapabilities(
        owns_transcript=True, has_transcript=lambda folder: (folder / "standin.session").is_file(),
    )
    registry = _registry(driver, default=lambda: pytest.fail("the default was asked for a session that has an owner"))
    saved = SimpleNamespace(runtime=driver.name)
    assert registry.session_owner(saved, tmp_path, _begun_in) is None
    (tmp_path / "standin.session").write_text("ready", encoding="utf-8")
    owner = registry.session_owner(saved, tmp_path, _begun_in)
    assert owner == driver.name and (await registry.go("model", begun_in=owner))[1] is runtime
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
    registry = _registry(driver, default=lambda: pytest.fail("the default was asked for a session that has an owner"))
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
        assert (await registry.go("model", begun_in=owner))[1] is runtime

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
    shipped = runtime_drivers.shipped_drivers
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", lambda *args, **kwargs: (*shipped(*args, **kwargs), driver))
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


# Where a file of ``nekopower/host/task_agents`` may name a runtime, by the function it does so in, and why.
# None of these chooses what a session can do by its name. Entries are only ever taken away: a new one is a
# branch on a name, which a third runtime would fall through. Say it with a capability instead
# (``RuntimeCapabilities``).
_MAY_NAME_A_RUNTIME = {
    ("manager.py", "_builtin_runtime"): "the built-in runtime itself, where one is spoken to about no session yet",
    ("manager.py", "runtime_refusal"): "the built-in runtime is always there: nothing about it has to be looked up",
    ("manager.py", "dsh_error"): "the console's page about dsh",
    ("manager.py", "dsh_runtime"): "the console's page about dsh",
    ("manager.py", "stop_dsh"): "the console's page about dsh",
    ("forks_beside.py", "_put_fork_on_record"): "a source with no runtime on record is the built-in one's",
    ("scheduling.py", "_start"): "a session no one asked another runtime for, whose preset that one cannot hold to",
    ("steering.py", "give_to_builtin"): "what the user presses is that runtime",
}
_RUNTIME_NAMES = {RUNTIME_BUILTIN, RUNTIME_DSH}
_RUNTIME_CONSTANTS = {"RUNTIME_BUILTIN", "RUNTIME_DSH"}


def _names_of_runtimes(source):
    """Yield ``(function, line, compared)`` for every place a runtime is named: by a constant, or by a word it is compared with.

    ``compared``: it is an operand of a comparison, a case of a match or the key something is looked up by, which is a
    branch on the name wherever it stands. A plain word elsewhere ("builtin" is also where a template comes from) is not
    told for a runtime's.
    """
    def visit(node, function):
        for child in ast.iter_child_nodes(node):
            inside = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
            compared = []
            if isinstance(child, ast.Compare):
                compared = [child.left, *child.comparators]
            elif isinstance(child, ast.Subscript):
                compared = [child.slice]
            elif isinstance(child, ast.MatchValue):
                compared = [child.value]
            for value in compared:
                for part in value.elts if isinstance(value, (ast.Tuple, ast.List, ast.Set)) else [value]:
                    if isinstance(part, ast.Constant) and part.value in _RUNTIME_NAMES:
                        yield inside, child.lineno, True
                    elif getattr(part, "id", getattr(part, "attr", None)) in _RUNTIME_CONSTANTS:
                        yield inside, child.lineno, True
            if isinstance(child, (ast.Name, ast.Attribute)) and getattr(child, "id", getattr(child, "attr", None)) in (
                _RUNTIME_CONSTANTS
            ):
                yield inside, child.lineno, False
            yield from visit(child, inside)

    yield from visit(ast.parse(source), "")


def test_the_host_goes_by_what_a_runtime_can_do_and_not_by_its_name():
    host = Path(__file__).resolve().parents[3] / "nekopower" / "host"
    seen, violations = set(), []
    for path in sorted((host / "task_agents").glob("*.py")):
        for function, line, compared in _names_of_runtimes(path.read_bytes()):
            seen.add((path.name, function))
            allowed = (path.name, function) in _MAY_NAME_A_RUNTIME
            if not allowed or (compared and (path.name, function) != ("manager.py", "runtime_refusal")):
                violations.append((path.name, line, function))
    assert not violations, "branch on a capability instead of a runtime's name"
    # What no longer names one is no longer excused.
    assert seen == set(_MAY_NAME_A_RUNTIME)
    # The service looks dsh up by its name once, for the console's page about it.
    service = [function for function, _line, compared in _names_of_runtimes((host / "service.py").read_bytes()) if compared]
    assert service == ["__init__"]
    assert "DSH_SESSION_NAME" not in (host / "service.py").read_text(encoding="utf-8")
    # Neither does the main dialogue's way of asking a session.
    assert list(_names_of_runtimes((host / "main_ask.py").read_bytes())) == []


@pytest.mark.parametrize("branch", [
    "session.runtime_name == RUNTIME_BUILTIN",
    "RUNTIME_DSH != session.runtime_name",
    "session.runtime_name in (RUNTIME_BUILTIN, 'other')",
    "session.runtime == 'dsh'",
    "runtimes.RUNTIME_BUILTIN is name",
    "{'dsh': 1}[name] if name else table['dsh']",
])
def test_the_guard_sees_a_branch_on_a_name_however_it_is_written(branch):
    source = f"def decides(session, name, table):\n    return {branch}\n"
    assert [(function, compared) for function, _line, compared in _names_of_runtimes(source) if compared] == [("decides", True)]


def test_every_capability_is_filled_in_for_both_shipped_runtimes_and_none_for_an_unknown_one():
    dsh = recorded_capabilities(RUNTIME_DSH)
    assert recorded_capabilities(None) is recorded_capabilities("") is recorded_capabilities(RUNTIME_BUILTIN) is BUILTIN_CAPABILITIES
    assert BUILTIN_CAPABILITIES.to_json() == RuntimeCapabilities().to_json()
    assert dsh.to_json() == {
        "owns_transcript": True, "counts_requests": False, "per_session_model": False, "compaction_is_activity": True,
        "transcript_reason": "dsh", "preset_in_message": True, "native_tools": True, "redirect": False,
        "ephemeral_ask": False, "steer_mid_turn": False, "host_compacts": False, "images": False, "gateway": True,
        "resume": True,
        "usage": "full", "asks_before": "every_tool", "model_route": "forwarded", "tried": True,
    }
    # (``codex`` is a kind of the catalog: known by its name, registered or not.)
    unknown = recorded_capabilities("no-such-runtime")
    assert unknown is UNKNOWN_CAPABILITIES and unknown.owns_transcript and unknown.native_actions is None
    can = ("counts_requests", "per_session_model", "redirect", "ephemeral_ask", "steer_mid_turn", "host_compacts", "images", "resume")
    assert not any(getattr(unknown, name) for name in can)
    # A session that is open in none can be asked nothing, whatever its runtime could do.
    registry = _registry(_driver()[0])
    assert registry.live_capabilities(None) is UNKNOWN_CAPABILITIES
    assert registry.live_capabilities(RUNTIME_BUILTIN).redirect


async def test_two_optional_runtimes_do_not_hold_each_other_up():
    first, first_runtime = _driver("first")
    second, second_runtime = _driver("second")
    registry = _registry(first, second)
    assert [driver.name for driver in registry.optional_drivers()] == ["first", "second"]
    assert registry.names() == (RUNTIME_BUILTIN, "first", "second")

    # One fails: it is left alone for a while, and the other is not.
    first.prepare.side_effect = ValueError("broken")
    assert (await registry.go("model"))[2] == "broken"
    assert "a moment ago" in (await registry.go("model"))[2]
    assert (await registry.go("model", parent_runtime="second"))[1] is second_runtime
    assert registry.last_error_of("first") == "broken" and registry.last_error_of("second") is None

    # One takes its time to come up: the other is chosen, and ended, meanwhile.
    first.prepare.side_effect = None
    gate, waiting = asyncio.Event(), asyncio.Event()

    async def slow(runtime, model):
        waiting.set()
        await gate.wait()

    first.prepare.side_effect = slow
    choosing = asyncio.ensure_future(registry.go("model", begun_in="first"))
    await asyncio.wait_for(waiting.wait(), 1)
    assert (await asyncio.wait_for(registry.go("model", begun_in="second"), 1))[1] is second_runtime
    assert await asyncio.wait_for(registry.retire("second", lambda: False), 1)
    second_runtime.shutdown.assert_awaited_once()
    assert not choosing.done()
    # Its own end waits until the commission has it.
    ending = asyncio.ensure_future(registry.retire("first", lambda: choosing.done()))
    await asyncio.sleep(0.02)
    assert not ending.done()
    gate.set()
    assert (await choosing)[1] is first_runtime
    assert await ending is False
    first_runtime.shutdown.assert_not_awaited()


@pytest.mark.parametrize("name", ["", RUNTIME_BUILTIN, "first"])
def test_a_runtime_is_registered_once_under_a_name_of_its_own(name):
    with pytest.raises(ValueError):
        _registry(_driver("first")[0], _driver(name)[0])


async def test_dsh_answers_what_it_cannot_do_with_an_error_and_takes_every_argument(tmp_path):
    import inspect

    from nekopower.dsh.driver import DshRuntime
    from nekopower.runtime.core import AgentRuntime

    events = []
    runtime = DshRuntime(events.append, None, launch=lambda: pytest.fail("dsh was started"))
    for name, method in inspect.getmembers(AgentRuntime, inspect.isfunction):
        if name.startswith("_"):
            continue
        asked = inspect.signature(method).parameters
        taken = inspect.signature(getattr(DshRuntime, name)).parameters
        assert [(item.name, item.kind) for item in asked.values()] == [(item.name, item.kind) for item in taken.values()], name
    await runtime.redirect("s", "the other way", serial=7)
    await runtime.ask_ephemeral("s", "ask-1", "how far?")
    await runtime.cancel_ephemeral("s", "ask-1")
    await runtime.fork("s", session_dir="d", source_session_id="o", source_dir="e", pending_tool_call_id="t")
    await runtime.compact("s", sidecar=True, expires_at=1.0)
    assert [(event["type"], event["command"]) for event in events] == [
        ("error", name) for name in ("redirect", "ask_ephemeral", "cancel_ephemeral", "fork", "compact")
    ]
    # Whoever waits for either is woken by it.
    assert events[0]["serial"] == 7 and events[1]["ask_id"] == "ask-1"
    await runtime.shutdown()


async def test_another_driver_never_inherits_a_previous_providers_sessions():
    driver, _ = _driver()
    registry = _registry(driver, default=lambda: pytest.fail("the default was asked for a session that has an owner"))
    for owner in (RUNTIME_DSH, "retired"):
        name, runtime, reason = await registry.go("model", begun_in=owner, parent_runtime=driver.name)
        assert (name, runtime, reason) == (RUNTIME_BUILTIN, registry.builtin(), f"{owner} is no longer installed")
        assert await registry.go("model", parent_runtime=owner) == (RUNTIME_BUILTIN, runtime, None)
    assert registry.last_error_of("standin") is None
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
    driver = dsh_driver(installed)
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
        installation = SimpleNamespace(installed=Mock())
        driver, *_ = shipped_drivers(installation)
        assert _registry(driver).driver_for(RUNTIME_DSH) is driver
        installation.installed.assert_not_called()


async def test_provider_holds_install_changes_under_retirement_and_never_starts_a_runtime():
    plugins = SimpleNamespace(
        bind=Mock(), aclose=AsyncMock(), look=AsyncMock(), overview=Mock(return_value={"plugins": []}),
    )
    installation = SimpleNamespace(
        installed=Mock(return_value=False), install=AsyncMock(), uninstall=AsyncMock(),
        plugin_manager=plugins, status=Mock(return_value={"installed": False}),
        forget_session=Mock(return_value=True),
    )
    factory = Mock()
    provider = dsh_driver(installation, factory)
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
    register = Mock(return_value=(driver,))
    monkeypatch.setattr(runtime_drivers, "shipped_drivers", register)
    host = make_host(tmp_path, decision_llm=FakeDecisionLLM(), plugins_enabled=lambda: False)
    try:
        register.assert_called_once()
        assert host.dsh is driver.installation
        assert host.task_agents._runtimes.driver_for(RUNTIME_DSH) is driver
        assert await host.dsh_status() == {
            "installed": True, "sessions": 0, "fallback_reason": None, "preference": RUNTIME_BUILTIN, "in_use": False,
        }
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
    await registry.go("model")
    owner = SimpleNamespace(_runtimes=registry, sessions_in=Mock(return_value=["busy"]))
    work = AsyncMock()
    assert not await TaskAgentManager.stop_runtime(owner, driver.name, work)
    owner.sessions_in.assert_called_once_with(driver.name)
    work.assert_not_awaited()
    instance.shutdown.assert_not_awaited()
    owner.sessions_in.return_value = []
    assert await TaskAgentManager.stop_runtime(owner, driver.name, work)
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


def test_the_user_reads_the_name_of_dsh_and_not_its_id() -> None:
    """Its full name where that stands alone, and ``DSH`` in a sentence, in every language of the pages, of the HUD and of what she passes on."""
    import json
    import re

    from config.prompts.prompts_nekopower_brain import PERMISSION_CATEGORY_TEXTS
    from nekopower.dsh.provider import DshDriver

    root = Path(__file__).resolve().parents[3]
    sources = root / "frontend" / "plugin-manager" / "src"
    kinds = (sources / "agency" / "kinds.ts").read_text(encoding="utf-8")
    # The agency and the page about the runtimes call it the same.
    assert f"{{ name: 'dsh', full: '{DshDriver.display}', short: 'DSH'," in kinds
    # (Not by word boundaries: a Korean or a Chinese letter right after it is one of a word too.)
    by_id = re.compile(r"(?<![A-Za-z0-9_./@-])dsh(?![A-Za-z0-9_-]|\.[a-z])")
    said: list[str] = []
    pages = sorted((sources / "i18n" / "power").glob("*.ts"))
    assert len(pages) == 8
    for page in pages:
        # The quoted words of each line; the keys are not quoted.
        said += [f"{page.name}: {words}" for words in re.findall(r"'(?:\\.|[^'\\\n])*'", page.read_text(encoding="utf-8"))]
    for locale in sorted((root / "static" / "locales").glob("*.json")):
        waiting = [json.loads(locale.read_text(encoding="utf-8"))]
        while waiting:
            item = waiting.pop()
            if isinstance(item, (dict, list)):
                waiting.extend(item.values() if isinstance(item, dict) else item)
            elif isinstance(item, str):
                said.append(f"{locale.name}: {item}")
    # What a question of whether a plugin may be added is put in for her, who says it to the user.
    asked = [f"{lang}: {texts['dsh_plugin_add']}" for lang, texts in PERMISSION_CATEGORY_TEXTS.items()]
    assert len(asked) == 8 and all("DSH" in words for words in asked)
    said += asked
    assert sum("DSH" in words for words in said) > 100
    assert [words for words in said if by_id.search(words)] == []
