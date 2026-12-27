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

"""The agent process around the host: routes, the task HUD's view, reports, built-in tools.

The host is real, with its files under the test's own directory, a fake
plugin server and a scripted decision model. Nothing here starts the agent
server or opens a socket: the route functions are called as plain functions
and what they would send to the main server is collected. Nothing touches a
desktop or a browser either.
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fake_clock import patch_module_asyncio
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, pick_plugin, wait_until
from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, finish, plugin


@pytest.fixture
def server(monkeypatch: Any) -> FakePluginServer:
    return FakePluginServer.install(monkeypatch)


class Wiring:
    """What a test needs of the agent process, set up without starting it."""

    def __init__(self, monkeypatch: Any, tmp_path: Any, server: FakePluginServer) -> None:
        from app.agent_server import _shared, api_routes, api_runtime, nekopower_mount, plugin_host, results
        from nekopower.host import mount

        self.shared = _shared
        self.runtime = api_runtime
        self.routes = api_routes
        self.mount_module = nekopower_mount
        self.host_mount = mount
        self.llm = FakeDecisionLLM(fine=[pick_plugin("weather", "today", {"city": "Shanghai"})])
        self.events: list[dict[str, Any]] = []
        self.bridge_up = True

        async def send(event: dict[str, Any]) -> bool:
            if not self.bridge_up:
                return False
            self.events.append(event)
            return True

        async def emit(event_type: str, lanlan_name: Any, **payload: Any) -> None:
            await send({"event_type": event_type, "lanlan_name": lanlan_name, **payload})

        async def friendly_name(plugin_id: str) -> str:
            return {"weather": "Weather"}.get(plugin_id, plugin_id)

        monkeypatch.setattr(results, "_send_main_event", send)
        monkeypatch.setattr(nekopower_mount, "_send_main_event", send)
        monkeypatch.setattr(nekopower_mount, "_emit_main_event", emit)
        monkeypatch.setattr(api_runtime, "_emit_main_event", emit)
        monkeypatch.setattr(plugin_host, "_get_plugin_friendly_name", friendly_name)
        monkeypatch.setattr(_shared.Modules, "analyzer_enabled", True)
        monkeypatch.setattr(_shared.Modules, "agent_flags", {"user_plugin_enabled": True})
        monkeypatch.setattr(nekopower_mount, "_filled_from", None)
        monkeypatch.setattr(nekopower_mount, "_restore_failed_at", None)
        monkeypatch.setattr(nekopower_mount, "_updates", None)
        monkeypatch.setattr(nekopower_mount, "_updates_worker", None)
        nekopower_mount.hud.clear()
        nekopower_mount._asked.clear()
        nekopower_mount._familiar_unread.clear()
        api_runtime._turn_checks_seen.clear()
        api_runtime._turn_check_fallbacks_seen.clear()
        mount.reset_for_tests()
        mount.configure(
            root=tmp_path / "nekopower",
            client_factory=server.client,
            decision_llm=self.llm,
            enabled=nekopower_mount.nekopower_on,
            plugins_enabled=nekopower_mount._plugins_enabled,
            send_report=nekopower_mount.send_report,
            on_progress=nekopower_mount._on_progress,
            on_commission=nekopower_mount._on_commission_change,
        )

    def of(self, event_type: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event.get("event_type") == event_type]

    def updates(self, task_id: str | None = None) -> list[dict[str, Any]]:
        tasks = [event["task"] for event in self.of("task_update")]
        return [task for task in tasks if task_id is None or task["id"] == task_id]

    async def close(self) -> None:
        worker = self.mount_module._updates_worker
        await self.host_mount.shutdown_host()
        if worker is not None:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        self.shared.Modules._persistent_tasks.discard(worker)
        self.mount_module.hud.clear()
        self.host_mount.reset_for_tests()


@pytest.fixture
async def wiring(monkeypatch: Any, tmp_path: Any, server: FakePluginServer) -> Any:
    built = Wiring(monkeypatch, tmp_path, server)
    yield built
    await built.close()


def _weather(server: FakePluginServer, handler: Any = None) -> None:
    async def today(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"sunny in {args.get('city', 'town')}"})

    server.add_plugin(
        plugin(
            "weather",
            "Weather lookups for any city",
            [entry("today", "Today's weather", llm_result_fields=[])],
            keywords=["天气", "weather"],
        ),
        today=handler or today,
    )


# ---------------------------------------------------------------------------
# Her two tools, as routes
# ---------------------------------------------------------------------------


async def test_dispatch_route_returns_the_receipt_and_the_task_runs(wiring, server):
    _weather(server)

    answer = await wiring.runtime.nekopower_dispatch(
        {"text": "查一下上海的天气", "lanlan_name": "Lan", "user_text": "上海天气怎么样", "language": "zh-CN"}
    )

    assert (answer["success"], answer["kind"], answer["text"]) == (True, "accepted", "已受理：查一下上海的天气")
    assert answer["model_calls"] == 0
    task_id = answer["commission_id"]
    await wait_until(lambda: any(task["status"] == "completed" for task in wiring.updates(task_id)), what="the result")
    # How it ended reaches the main server as the task_result event it has always received.
    await wait_until(lambda: wiring.of("task_result"), what="the report")
    (report,) = wiring.of("task_result")
    assert (report["task_id"], report["channel"], report["status"]) == (task_id, "user_plugin", "completed")
    assert report["summary"] == "sunny in Shanghai"
    assert report["lanlan_name"] == "Lan"
    assert report["timestamp"].endswith("Z")
    # One fine selection for the whole dispatch.
    assert wiring.llm.tiers() == ["fine"]


async def test_the_hud_follows_a_task_from_filing_to_its_end_in_order(wiring, server):
    _weather(server)

    answer = await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan"})

    task_id = answer["commission_id"]
    await wait_until(lambda: any(task["status"] == "completed" for task in wiring.updates(task_id)), what="the end")
    updates = wiring.updates(task_id)
    assert [(task["status"], task["type"]) for task in updates] == [
        ("queued", "task"),
        ("running", "user_plugin"),
        ("completed", "user_plugin"),
    ]
    running = updates[1]
    assert running["params"] == {
        "description": "查一下上海的天气",
        "instruction": "查一下上海的天气",
        "plugin_id": "weather",
        "entry_id": "today",
        "plugin_name": "Weather",
    }
    assert running["lanlan_name"] == "Lan"
    assert running["start_time"].endswith("Z") and "end_time" not in running
    assert updates[2]["end_time"].endswith("Z")
    # Every update names the character whose HUD it belongs to.
    assert {event["lanlan_name"] for event in wiring.of("task_update")} == {"Lan"}


async def test_dispatch_with_the_master_switch_off_builds_nothing(wiring, monkeypatch):
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)

    answer = await wiring.runtime.nekopower_dispatch({"text": "查天气", "lanlan_name": "Lan", "language": "zh-CN"})

    assert (answer["kind"], answer["reason"], answer["text"]) == ("no_capability", "disabled", "办不了：喵能力没有开")
    assert wiring.host_mount.peek_host() is None


@pytest.mark.parametrize(
    ("flags", "on"),
    [
        ({"user_plugin_enabled": True}, True),
        ({"computer_use_enabled": True}, True),
        ({"browser_use_enabled": True}, True),
        ({}, True),
        ({"user_plugin_enabled": False, "computer_use_enabled": False, "browser_use_enabled": False}, True),
        (None, True),
    ],
)
def test_nekopower_is_on_with_the_master_switch_alone(wiring, monkeypatch, flags, on):
    # The same reading as the main server's: the task agent starts with the master switch
    # alone, whatever capability switch is on.
    monkeypatch.setattr(wiring.shared.Modules, "agent_flags", flags)

    assert wiring.mount_module.nekopower_on() is on
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)
    assert wiring.mount_module.nekopower_on() is False


async def test_with_the_master_switch_off_dispatches_checks_and_tells_nothing(wiring, monkeypatch):
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)
    monkeypatch.setattr(
        wiring.shared.Modules, "agent_flags", {"user_plugin_enabled": True, "computer_use_enabled": True}
    )

    dispatched = await wiring.runtime.nekopower_dispatch({"text": "查天气", "lanlan_name": "Lan", "language": "zh-CN"})
    queried = await wiring.runtime.nekopower_query({"text": "在办什么", "lanlan_name": "Lan", "language": "en"})
    brief = await wiring.runtime.nekopower_brief(lanlan_name="Lan")
    await wiring.runtime._handle_turn_check_request(_turn("alone"))
    await wait_until(lambda: wiring.of("turn_check_ack"), what="the acknowledgement")

    assert (dispatched["kind"], dispatched["reason"]) == ("no_capability", "disabled")
    assert queried == {"success": True, "text": "Cannot be done: NekoPower is switched off", "can_do": False}
    assert brief == {"success": True, "lines": []}
    assert wiring.host_mount.peek_host() is None
    assert wiring.llm.calls == []


async def test_with_the_master_switch_alone_dispatches_checks_and_tells_reach_the_host(wiring, monkeypatch):
    # No plugin, no browser and no keyboard and mouse: the task agent side, the analyzer and the
    # host's support are there all the same, and a task agent may ask for what it finds off.
    monkeypatch.setattr(
        wiring.shared.Modules,
        "agent_flags",
        {"user_plugin_enabled": False, "computer_use_enabled": False, "browser_use_enabled": False},
    )

    dispatched = await wiring.runtime.nekopower_dispatch({"text": "查天气", "lanlan_name": "Lan", "language": "zh-CN"})
    queried = await wiring.runtime.nekopower_query({"text": "在办什么", "lanlan_name": "Lan", "language": "en"})
    brief = await wiring.runtime.nekopower_brief(lanlan_name="Lan")
    await wiring.runtime._handle_turn_check_request(_turn("alone"))
    await wait_until(lambda: wiring.of("turn_check_ack"), what="the acknowledgement")

    assert dispatched.get("reason") != "disabled"
    assert queried["text"] != "Cannot be done: NekoPower is switched off"
    assert brief["success"] is True
    assert wiring.host_mount.peek_host() is not None


class _EnablerWorld:
    """What the agent process's enabler reaches, replaced: the toggle route, the checks, the host."""

    def __init__(self, wiring: Any, monkeypatch: Any) -> None:
        from app.agent_server import capabilities, nekopower_builtins

        self.wiring = wiring
        self.requests: list[dict[str, Any]] = []
        self.refreshed: list[int] = []
        self.ready: dict[str, tuple[bool, str]] = {"browser": (True, ""), "keyboard_mouse": (True, "")}
        # What the toggle route starts for the plugins (a coroutine function to make the task), if anything,
        # and what runs while it awaits after the task is made.
        self.start_plugins: Any = None
        self.after_start: Any = None
        # What each request handed the route to call as it writes the switch (``_on_written``).
        self.on_written: list[Any] = []
        flags = {"user_plugin_enabled": False, "computer_use_enabled": False, "browser_use_enabled": False}
        monkeypatch.setattr(wiring.shared.Modules, "agent_flags", flags)
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", None)
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_switch_offs", 0)

        async def set_agent_flags(payload: dict[str, Any]) -> dict[str, Any]:
            hand_over = payload.get("_on_plugin_task")
            self.requests.append(
                {key: value for key, value in payload.items() if key not in ("_on_plugin_task", "_on_written")}
            )
            self.on_written.append(payload.get("_on_written"))
            for key in ("browser_use_enabled", "computer_use_enabled", "user_plugin_enabled"):
                if key in payload:
                    flags[key] = bool(payload[key])
            if callable(hand_over) and payload.get("user_plugin_enabled") is True:
                # The task the real call starts is handed over before the call awaits anything else.
                starter = self.start_plugins() if self.start_plugins is not None else None
                if starter is not None:
                    monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", starter)
                    hand_over(starter)
                    if self.after_start is not None:
                        await self.after_start()
            return {"success": True}

        monkeypatch.setattr(wiring.routes, "set_agent_flags", set_agent_flags)
        monkeypatch.setattr(capabilities, "_browser_availability", lambda: self.ready["browser"])
        monkeypatch.setattr(
            capabilities,
            "_keyboard_mouse_availability",
            lambda: {"ready": self.ready["keyboard_mouse"][0], "reasons": [self.ready["keyboard_mouse"][1]]},
        )
        monkeypatch.setattr(nekopower_builtins, "_state", lambda name: self.ready[name])
        monkeypatch.setattr(wiring.mount_module, "_screen_capture_needs_the_user", lambda: False)
        monkeypatch.setattr(wiring.host_mount, "notify_plugins_changed", lambda *a, **k: self.refreshed.append(1))
        self.enabler = wiring.mount_module._HostCapabilityEnabler()


async def test_the_enabler_only_works_while_the_master_switch_is_on(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)

    assert await world.enabler.can_enable("plugins") == (False, "NekoPower is switched off")
    assert await world.enabler.enable("browser") == (False, "NekoPower is switched off")
    assert world.requests == []


async def test_the_enabler_looks_before_the_user_is_asked(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    world.ready["browser"] = (False, "no usable browser")
    world.ready["keyboard_mouse"] = (False, "no input")

    assert await world.enabler.can_enable("browser") == (False, "no usable browser")
    assert await world.enabler.can_enable("keyboard_mouse") == (False, "no input")
    assert await world.enabler.can_enable("plugins") == (True, "")
    assert (await world.enabler.can_enable("files"))[0] is False
    world.ready["browser"] = (True, "")
    world.ready["keyboard_mouse"] = (True, "")
    assert await world.enabler.can_enable("browser") == (True, "")
    assert await world.enabler.can_enable("keyboard_mouse") == (True, "")
    monkeypatch.setattr(wiring.mount_module, "_screen_capture_needs_the_user", lambda: True)
    assert (await world.enabler.can_enable("keyboard_mouse"))[0] is False
    assert world.requests == []


@pytest.mark.parametrize(
    "capability, flag", [("browser", "browser_use_enabled"), ("keyboard_mouse", "computer_use_enabled")]
)
async def test_the_enabler_turns_the_switch_on_for_this_run_only(wiring, monkeypatch, capability, flag):
    world = _EnablerWorld(wiring, monkeypatch)

    assert await world.enabler.enable(capability, lanlan_name="Lan") == (True, "")

    assert world.requests == [{flag: True, "lanlan_name": "Lan", "_persist_intent": False}]
    world.ready[capability] = (False, "gone")
    assert await world.enabler.enable(capability, lanlan_name="Lan") == (False, "gone")


async def test_the_enabler_hands_what_the_answer_stands_on_to_the_route_that_writes_the_switch(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)

    def stands() -> bool:
        return True

    assert await world.enabler.enable("browser", lanlan_name="Lan", still_valid=stands) == (True, "")
    assert await world.enabler.enable("keyboard_mouse", lanlan_name="Lan", still_valid=stands) == (True, "")

    assert world.requests == [
        {"browser_use_enabled": True, "lanlan_name": "Lan", "_persist_intent": False, "_still_valid": stands},
        {"computer_use_enabled": True, "lanlan_name": "Lan", "_persist_intent": False, "_still_valid": stands},
    ]


async def test_the_enabler_hands_it_to_the_plugins_route_and_starts_nothing_for_an_answer_that_fell(
    wiring, monkeypatch
):
    world = _EnablerWorld(wiring, monkeypatch)

    async def starting() -> tuple[bool, str]:
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(starting())

    assert await world.enabler.enable("plugins", lanlan_name="Lan", still_valid=lambda: False) == (
        False,
        "switched off",
    )
    assert world.requests == [] and world.refreshed == []

    def stands() -> bool:
        return True

    assert await world.enabler.enable("plugins", lanlan_name="Lan", still_valid=stands) == (True, "")
    assert world.requests == [
        {"user_plugin_enabled": True, "lanlan_name": "Lan", "_persist_intent": False, "_still_valid": stands}
    ]


async def test_a_chain_of_starts_each_ended_by_a_newer_one_is_followed_to_the_last(wiring, monkeypatch):
    # Each start but the last is let go of once it is followed past: the tasks seen are kept, not their
    # ``id`` (an address a task let go of may be given to a new one).
    world = _EnablerWorld(wiring, monkeypatch)
    superseded = wiring.routes.PLUGIN_ENABLE_SUPERSEDED

    async def ended_by_a_newer_one() -> tuple[bool, str]:
        await asyncio.sleep(0.01)
        return False, superseded

    async def second() -> tuple[bool, str]:
        await asyncio.sleep(0.01)
        # Ended by a still newer start, which takes the global's place as this one ends.
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(last()))
        return False, superseded

    async def last() -> tuple[bool, str]:
        await asyncio.sleep(0.03)
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(ended_by_a_newer_one())

    async def newer_starts_take_over() -> None:
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(second()))

    world.after_start = newer_starts_take_over

    assert await world.enabler.enable("plugins") == (True, "")
    assert world.refreshed == [1]


async def test_a_start_that_came_up_is_followed_to_the_newer_one_that_took_over_as_it_finished(wiring, monkeypatch):
    # The start comes up, and while it tells the pages (an await of its own) the user switches the plugins
    # off and on: the newer start is the one that decides, within the same time.
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags

    async def newer() -> tuple[bool, str]:
        await asyncio.sleep(0.02)
        flags["user_plugin_enabled"] = False
        return False, "no plugins are installed or enabled"

    async def came_up() -> tuple[bool, str]:
        await asyncio.sleep(0.01)
        # Off (counted as the real ``_put_switch_off`` counts it) and on again.
        wiring.shared.Modules.user_plugin_switch_offs += 1
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(newer()))
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(came_up())

    assert await world.enabler.enable("plugins") == (False, "no plugins are installed or enabled")
    assert world.refreshed == []


async def test_a_start_that_came_up_is_not_followed_to_a_newer_one_made_with_the_switch_on_all_along(
    wiring, monkeypatch
):
    # The user's switch sent on again while it was on (no off in between): the start that came up stands,
    # not the newer one, which would only have the rest of the time to come up in.
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags
    never = asyncio.Event()
    newer_tasks: list[Any] = []

    async def newer() -> tuple[bool, str]:
        await never.wait()
        return True, ""

    async def came_up() -> tuple[bool, str]:
        await asyncio.sleep(0.01)
        flags["user_plugin_enabled"] = True
        newer_tasks.append(asyncio.ensure_future(newer()))
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", newer_tasks[-1])
        return True, ""

    async def switch_written() -> None:
        flags["user_plugin_enabled"] = True

    world.start_plugins = lambda: asyncio.ensure_future(came_up())
    world.after_start = switch_written
    try:
        assert await world.enabler.enable("plugins") == (True, "")
    finally:
        for task in newer_tasks:
            task.cancel()
        await asyncio.gather(*newer_tasks, return_exceptions=True)

    assert world.refreshed == [1] and newer_tasks


async def test_plugins_switched_off_after_they_came_up_are_told_as_switched_off_meanwhile(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags

    async def came_up_then_off() -> tuple[bool, str]:
        flags["user_plugin_enabled"] = False
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(came_up_then_off())

    assert await world.enabler.enable("plugins") == (False, "the plugins were switched off meanwhile")
    assert world.refreshed == []


async def test_the_enabler_hands_on_written_to_the_route_with_what_the_answer_stands_on(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)

    async def starting() -> tuple[bool, str]:
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(starting())

    def written() -> None:
        pass

    assert await world.enabler.enable("browser", still_valid=lambda: True, on_written=written) == (True, "")
    assert await world.enabler.enable("plugins", still_valid=lambda: True, on_written=written) == (True, "")
    # Without what the answer stands on nothing is conditional, and nothing is handed on.
    assert await world.enabler.enable("keyboard_mouse", on_written=written) == (True, "")

    assert world.on_written == [written, written, None]


async def test_the_enabler_turns_the_plugins_on_and_tells_the_host_once_they_are_up(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)

    async def starting() -> tuple[bool, str]:
        await asyncio.sleep(0.05)
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(starting())

    assert await world.enabler.enable("plugins", lanlan_name="Lan") == (True, "")

    assert world.refreshed == [1]
    assert world.requests == [{"user_plugin_enabled": True, "lanlan_name": "Lan", "_persist_intent": False}]


@pytest.mark.parametrize(
    "outcome, flag_stays_on, reason",
    [
        ((False, "no plugins are installed or enabled"), False, "no plugins are installed or enabled"),
        # The registry did not answer: the switch stays on for recovery, and the task agent is still told no.
        ((False, "the plugin server did not respond in time"), True, "the plugin server did not respond in time"),
    ],
)
async def test_the_enabler_does_not_say_the_plugins_are_on_when_they_did_not_come_up(
    wiring, monkeypatch, outcome, flag_stays_on, reason
):
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags

    async def starting() -> tuple[bool, str]:
        flags["user_plugin_enabled"] = flag_stays_on
        return outcome

    world.start_plugins = lambda: asyncio.ensure_future(starting())

    assert await world.enabler.enable("plugins") == (False, reason)

    assert world.refreshed == []
    assert flags["user_plugin_enabled"] is flag_stays_on


async def test_the_enabler_tells_a_task_agent_the_plugins_are_still_starting_when_they_take_too_long(
    wiring, monkeypatch
):
    world = _EnablerWorld(wiring, monkeypatch)
    monkeypatch.setattr(wiring.mount_module, "_PLUGIN_ENABLE_WAIT_SECONDS", 0.05)
    never = asyncio.Event()
    made: list[Any] = []

    async def starting() -> tuple[bool, str]:
        await never.wait()
        return True, ""

    def start() -> Any:
        made.append(asyncio.ensure_future(starting()))
        return made[-1]

    world.start_plugins = start
    try:
        done, why = await world.enabler.enable("plugins")
    finally:
        for task in made:
            task.cancel()
        await asyncio.gather(*made, return_exceptions=True)

    assert done is False and "still starting" in why and world.refreshed == []


async def test_a_start_ended_by_a_newer_one_is_followed_to_the_newer_one(wiring, monkeypatch):
    # Two requests to turn the plugins on, one after the other (or the user at the panel meanwhile): the
    # first start ends with "state changed", the second comes up. The first to ask is told they are up.
    world = _EnablerWorld(wiring, monkeypatch)

    async def first() -> tuple[bool, str]:
        await asyncio.sleep(0.02)
        return False, wiring.routes.PLUGIN_ENABLE_SUPERSEDED

    async def second() -> tuple[bool, str]:
        await asyncio.sleep(0.05)
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(first())

    async def newer_start_takes_over() -> None:
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(second()))

    world.after_start = newer_start_takes_over

    assert await world.enabler.enable("plugins") == (True, "")

    assert world.refreshed == [1]


async def test_the_enabler_waits_for_the_start_its_own_call_made(wiring, monkeypatch):
    # The toggle route awaits once more after it made the task (it tells the pages); the global may be
    # another task, or none, by the time it returns. What is waited for is the task the call handed over.
    world = _EnablerWorld(wiring, monkeypatch)

    async def mine() -> tuple[bool, str]:
        await asyncio.sleep(0.02)
        return False, "no plugins are installed or enabled"

    world.start_plugins = lambda: asyncio.ensure_future(mine())

    async def global_cleared() -> None:
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", None)

    world.after_start = global_cleared

    assert await world.enabler.enable("plugins") == (False, "no plugins are installed or enabled")

    assert world.refreshed == []


async def test_a_start_ended_by_a_newer_one_is_not_followed_once_the_switch_is_off(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags

    async def first() -> tuple[bool, str]:
        flags["user_plugin_enabled"] = False
        return False, wiring.routes.PLUGIN_ENABLE_SUPERSEDED

    world.start_plugins = lambda: asyncio.ensure_future(first())

    done, why = await world.enabler.enable("plugins")

    assert (done, why) == (False, wiring.routes.PLUGIN_ENABLE_SUPERSEDED) and world.refreshed == []


async def test_a_request_while_the_plugins_are_starting_shares_that_start(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    wiring.shared.Modules.agent_flags["user_plugin_enabled"] = True

    async def starting() -> tuple[bool, str]:
        await asyncio.sleep(0.05)
        return True, ""

    task = asyncio.ensure_future(starting())
    monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", task)

    assert await world.enabler.enable("plugins") == (True, "")

    # Not started over: another toggle would have ended the start that is under way.
    assert world.requests == [] and task.done() and world.refreshed == [1]


async def test_plugins_that_are_up_already_are_not_started_again(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    wiring.shared.Modules.agent_flags["user_plugin_enabled"] = True
    done_task = asyncio.ensure_future(asyncio.sleep(0, result=(True, "")))
    await done_task
    monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", done_task)

    assert await world.enabler.enable("plugins") == (True, "")

    assert world.requests == [] and world.refreshed == [1]


async def test_the_switch_put_off_while_the_plugins_start_is_told_as_failed(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)
    flags = wiring.shared.Modules.agent_flags
    flags["user_plugin_enabled"] = True

    async def starting() -> tuple[bool, str]:
        await asyncio.sleep(0.05)
        return True, ""

    monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(starting()))
    asyncio.get_running_loop().call_later(0.01, lambda: flags.__setitem__("user_plugin_enabled", False))

    done, _why = await world.enabler.enable("plugins")

    assert done is False and world.refreshed == []


async def test_a_start_that_was_cancelled_is_not_taken_for_plugins_that_are_up(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)

    async def cancelled() -> tuple[bool, str]:
        raise asyncio.CancelledError

    def start() -> Any:
        task = asyncio.ensure_future(cancelled())
        return task

    world.start_plugins = start

    done, why = await world.enabler.enable("plugins")

    assert done is False and "cancelled" in why and world.refreshed == []


async def test_a_start_that_was_cancelled_is_followed_to_the_newer_one(wiring, monkeypatch):
    world = _EnablerWorld(wiring, monkeypatch)

    async def cancelled() -> tuple[bool, str]:
        raise asyncio.CancelledError

    async def newer() -> tuple[bool, str]:
        await asyncio.sleep(0.02)
        return True, ""

    world.start_plugins = lambda: asyncio.ensure_future(cancelled())

    async def newer_start_takes_over() -> None:
        monkeypatch.setattr(wiring.shared.Modules, "user_plugin_enable_task", asyncio.ensure_future(newer()))
        await asyncio.sleep(0.01)

    world.after_start = newer_start_takes_over

    assert await world.enabler.enable("plugins") == (True, "")
    assert world.refreshed == [1]


async def test_the_enabler_does_not_offer_the_keyboard_and_mouse_where_the_screen_must_be_shared_first(
    wiring, monkeypatch
):
    world = _EnablerWorld(wiring, monkeypatch)

    assert [world.enabler.may_request(name) for name in ("browser", "keyboard_mouse", "plugins", "files")] == [
        True,
        True,
        True,
        False,
    ]
    monkeypatch.setattr(wiring.mount_module, "_screen_capture_needs_the_user", lambda: True)
    assert [world.enabler.may_request(name) for name in ("browser", "keyboard_mouse", "plugins")] == [True, False, True]


async def test_stopping_everything_drops_a_dispatch_still_in_its_first_round(wiring, server, monkeypatch):
    _weather(server)
    await wiring.runtime.nekopower_query({"text": "", "lanlan_name": "Lan"})
    host = wiring.host_mount.peek_host()
    looking, go_on = asyncio.Event(), asyncio.Event()
    read_request = host.brain._request

    async def slow_request(*args: Any, **kwargs: Any) -> Any:
        request = await read_request(*args, **kwargs)
        looking.set()
        await go_on.wait()
        return request

    monkeypatch.setattr(host.brain, "_request", slow_request)
    first_round = asyncio.ensure_future(host.brain._first_round("查一下上海的天气", "", "Lan", None, "zh", "dispatch"))
    await asyncio.wait_for(looking.wait(), 2.0)

    stopped = await wiring.mount_module.stop_everything()
    go_on.set()
    receipt = await asyncio.wait_for(first_round, 2.0)

    # Nothing was under way to stop, and the dispatch caught in between files nothing.
    assert stopped == 0
    assert (receipt.kind, receipt.reason) == ("no_capability", "stopped")
    assert receipt.text("zh") == "办不了：刚才已经全部叫停了"
    assert await host.ledger.select() == []
    assert server.calls == []


async def test_a_dispatch_does_not_file_once_nekopower_was_switched_off_under_it(wiring, server, monkeypatch):
    _weather(server)
    await wiring.runtime.nekopower_query({"text": "", "lanlan_name": "Lan"})
    host = wiring.host_mount.peek_host()
    read_request = host.brain._request

    async def switched_off_meanwhile(*args: Any, **kwargs: Any) -> Any:
        request = await read_request(*args, **kwargs)
        monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)
        return request

    monkeypatch.setattr(host.brain, "_request", switched_off_meanwhile)

    receipt = await host.brain._first_round("查一下上海的天气", "", "Lan", None, "zh", "dispatch")

    assert (receipt.kind, receipt.reason) == ("no_capability", "disabled")
    assert await host.ledger.select() == []


@pytest.mark.parametrize("payload", [{"lanlan_name": "Lan"}, {"text": "  ", "lanlan_name": "Lan"}, {"text": "查天气"}])
async def test_dispatch_route_refuses_a_request_without_a_sentence_or_a_name(wiring, payload):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as raised:
        await wiring.runtime.nekopower_dispatch(payload)

    assert raised.value.status_code == 400
    assert wiring.host_mount.peek_host() is None


async def test_query_route_answers_from_the_ledger_without_a_model(wiring, server):
    _weather(server)
    gate = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()
        return finish({"reply": "sunny"})

    server.handlers[("weather", "today")] = slow
    await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan", "language": "zh"})
    await wait_until(lambda: any(task["status"] == "running" for task in wiring.updates()), what="the call")
    calls_before = wiring.llm.count()

    progress = await wiring.runtime.nekopower_query({"text": "", "lanlan_name": "Lan", "language": "zh"})
    can_do = await wiring.runtime.nekopower_query({"text": "能不能查天气", "lanlan_name": "Lan", "language": "zh"})
    gate.set()

    assert progress["text"] == "在办的事：\n- 查一下上海的天气 (进行中)"
    assert can_do["can_do"] is True
    assert wiring.llm.count() == calls_before


async def test_query_route_with_the_master_switch_off(wiring, monkeypatch):
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)

    answer = await wiring.runtime.nekopower_query({"text": "在办什么", "lanlan_name": "Lan", "language": "en"})

    assert answer == {"success": True, "text": "Cannot be done: NekoPower is switched off", "can_do": False}
    assert wiring.host_mount.peek_host() is None


# ---------------------------------------------------------------------------
# What a new session is told
# ---------------------------------------------------------------------------


async def test_brief_without_a_ledger_file_builds_and_opens_nothing(wiring, tmp_path, monkeypatch):

    answer = await wiring.runtime.nekopower_brief(lanlan_name="Lan", language="zh")

    assert answer == {"success": True, "lines": []}
    assert wiring.host_mount.peek_host() is None
    assert not (tmp_path / "nekopower").exists()


async def test_brief_with_the_master_switch_off_does_not_even_look_for_the_file(wiring, monkeypatch):
    looked: list[int] = []

    async def look() -> bool:
        looked.append(1)
        return True

    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)
    monkeypatch.setattr(wiring.runtime, "ledger_exists", look)

    assert await wiring.runtime.nekopower_brief(lanlan_name="Lan") == {"success": True, "lines": []}
    assert looked == []


async def test_brief_lists_what_is_under_way(wiring, server, monkeypatch):
    _weather(server)
    gate = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()
        return finish({"reply": "sunny"})

    server.handlers[("weather", "today")] = slow
    await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan", "language": "zh"})
    await wait_until(lambda: any(task["status"] == "running" for task in wiring.updates()), what="the call")

    answer = await wiring.runtime.nekopower_brief(lanlan_name="Lan", language="zh-CN")
    gate.set()

    assert answer == {"success": True, "lines": ["- [进行中] 查一下上海的天气"]}


async def test_what_an_earlier_process_left_under_way_shows_in_the_hud_on_first_use(wiring, tmp_path, monkeypatch):
    # A deferred plugin result survives a restart of the host; the HUD of the
    # new process has to show it without waiting for it to change.
    from nekopower.host.ledger import Ledger

    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    commission, _ = await earlier.create(
        lanlan_name="Lan", title="五点提醒我", dispatch_text="五点提醒我", source="dispatch"
    )
    await earlier.transition(
        commission.id, "working", route="plugin", plugin_id="memo", entry_id="remind", deferred_until=time.time() + 600
    )
    await earlier.close()

    answer = await wiring.runtime.nekopower_brief(lanlan_name="Lan", language="zh")

    assert answer["lines"] == ["- [进行中] 五点提醒我"]
    assert [(task["id"], task["status"]) for task in wiring.mount_module.hud.active()] == [(commission.id, "running")]
    listed = await wiring.routes.list_tasks()
    assert [task["id"] for task in listed["tasks"]] == [commission.id]


async def _left_by_an_earlier_process(tmp_path: Any, *, due_in: float = 600.0) -> Any:
    from nekopower.host.ledger import Ledger

    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    commission, _ = await earlier.create(
        lanlan_name="Lan", title="五点提醒我", dispatch_text="五点提醒我", source="dispatch"
    )
    await earlier.transition(
        commission.id,
        "working",
        route="plugin",
        plugin_id="memo",
        entry_id="remind",
        deferred_until=time.time() + due_in,
    )
    await earlier.close()
    return commission


# Each way a page asks first, from a host nothing has used yet: no session
# started, nothing was dispatched.


async def test_the_task_list_right_after_a_restart_has_what_was_left_under_way(wiring, tmp_path):
    commission = await _left_by_an_earlier_process(tmp_path)

    listed = await wiring.routes.list_tasks()

    assert [task["id"] for task in listed["tasks"]] == [commission.id]


async def test_the_state_snapshot_right_after_a_restart_has_what_was_left_under_way(wiring, tmp_path):
    commission = await _left_by_an_earlier_process(tmp_path)

    state = await wiring.routes.get_agent_state()

    assert [task["id"] for task in state["snapshot"]["active_tasks"]] == [commission.id]


async def test_one_task_can_be_looked_up_right_after_a_restart(wiring, tmp_path):
    commission = await _left_by_an_earlier_process(tmp_path)

    one = await wiring.runtime.get_task(commission.id)

    assert (one["id"], one["status"]) == (commission.id, "running")


async def test_a_task_left_by_an_earlier_process_can_be_stopped_before_anything_else_happens(wiring, tmp_path):
    commission = await _left_by_an_earlier_process(tmp_path)

    stopped = await wiring.runtime.cancel_task(commission.id)

    assert stopped == {"success": True, "task_id": commission.id, "status": "cancelled"}
    assert (await wiring.host_mount.peek_host().ledger.get(commission.id)).status == "cancelled"


async def test_asking_for_the_tasks_builds_nothing_without_a_record_or_with_nekopower_off(wiring, tmp_path, monkeypatch):
    assert (await wiring.routes.list_tasks())["tasks"] == []
    assert wiring.host_mount.peek_host() is None
    assert not (tmp_path / "nekopower").exists()

    await _left_by_an_earlier_process(tmp_path)
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)
    assert (await wiring.routes.list_tasks())["tasks"] == []
    assert wiring.host_mount.peek_host() is None


@pytest.mark.parametrize("remote", [False, True])
async def test_the_tasks_of_a_page_on_another_computer_have_nothing_of_what_the_user_has_in_other_programs(wiring, tmp_path, monkeypatch, remote):
    from nekopower.host.ledger import Ledger

    mine = await _left_by_an_earlier_process(tmp_path)
    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    session = await earlier.create_session(name="Fix the shop", lanlan_name="Lan", kind="outside")
    theirs, _ = await earlier.create(
        lanlan_name="Lan", route="task_agent", source="console", title="plum", dispatch_text="plum", session_id=session.id,
    )
    await earlier.transition(theirs.id, "working")
    # One that is stuck is kept as it is; what was at work is over with the process.
    await earlier.transition(theirs.id, "blocked", reason="which plum?")
    await earlier.close()
    monkeypatch.setattr(wiring.mount_module, "is_remote_backend_deployment", lambda: remote)

    host = await wiring.mount_module.ready_host()
    hud = wiring.mount_module.hud
    assert {task["id"] for task in hud.all()} == ({mine.id} if remote else {mine.id, theirs.id})
    # Nor is it told of as it changes.
    await host.ledger.transition(theirs.id, "cancelled")
    if wiring.mount_module._updates is not None:
        # (Empty, it may still be at the last one.)
        await asyncio.wait_for(wiring.mount_module._updates.join(), 10)
    assert (hud.get(theirs.id) is None) is remote
    assert any(task["id"] == theirs.id for task in wiring.updates()) is not remote
    assert "plum" not in str(wiring.events) or not remote


async def test_a_restore_that_failed_is_tried_again(wiring, tmp_path, monkeypatch):
    commission = await _left_by_an_earlier_process(tmp_path)
    host = wiring.host_mount.get_host()
    select, failing = host.ledger.select, {"on": True}

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        if failing["on"]:
            raise RuntimeError("database is locked")
        return await select(*args, **kwargs)

    monkeypatch.setattr(host.ledger, "select", flaky)
    await wiring.mount_module.ready_host()
    assert wiring.mount_module.hud.active() == []

    failing["on"] = False
    await wiring.mount_module.ready_host()

    assert [task["id"] for task in wiring.mount_module.hud.active()] == [commission.id]


async def test_the_pages_that_read_the_tasks_still_answer_when_the_host_cannot_be_built(wiring, tmp_path, monkeypatch):
    await _left_by_an_earlier_process(tmp_path)

    def broken() -> Any:
        raise RuntimeError("cannot open the ledger")

    monkeypatch.setattr(wiring.host_mount, "get_host", broken)

    # They read what is in memory; before the host they would answer from
    # memory alone, and a host that cannot be built must not make them fail.
    assert (await wiring.routes.list_tasks())["tasks"] == []
    assert (await wiring.routes.get_agent_state())["success"] is True
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as missing:
        await wiring.runtime.get_task("nope")
    assert missing.value.status_code == 404


async def test_a_host_that_cannot_be_built_is_not_tried_again_on_every_poll(wiring, tmp_path, monkeypatch):
    await _left_by_an_earlier_process(tmp_path)
    tries: list[int] = []
    now = [1000.0]

    def broken() -> Any:
        tries.append(1)
        raise RuntimeError("cannot open the ledger")

    monkeypatch.setattr(wiring.host_mount, "get_host", broken)
    monkeypatch.setattr(wiring.mount_module, "_restore_clock", lambda: now[0])

    import logging

    records: list[logging.LogRecord] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Collect(level=logging.WARNING)
    wiring.mount_module.logger.addHandler(handler)
    try:
        # The task window polls every few seconds.
        for _ in range(3):
            await wiring.routes.list_tasks()
            now[0] += 5
    finally:
        wiring.mount_module.logger.removeHandler(handler)
    assert tries == [1]
    # Logged once, with what went wrong and where.
    (logged,) = [record for record in records if "restore the HUD" in record.getMessage()]
    assert logged.exc_info is not None and "cannot open the ledger" in str(logged.exc_info[1])

    now[0] += wiring.mount_module.RESTORE_RETRY_SECONDS
    await wiring.routes.list_tasks()
    assert tries == [1, 1]



async def test_shutting_the_host_down_forgets_a_failed_restore(wiring, monkeypatch):
    # A host built again after a shutdown is not left unfilled for the rest
    # of the pause a failure before the shutdown started.
    monkeypatch.setattr(wiring.mount_module, "_restore_failed_at", 123.0)
    monkeypatch.setattr(wiring.mount_module, "_unsubscribe", None)

    await wiring.mount_module.shutdown_nekopower_host()

    assert wiring.mount_module._restore_failed_at is None

async def test_a_ledger_that_cannot_be_read_is_not_tried_again_on_every_poll(wiring, tmp_path, monkeypatch):
    # The host is built, but reading what was left under way fails: that
    # waits as well, instead of one warning per poll.
    await _left_by_an_earlier_process(tmp_path)
    host = wiring.host_mount.get_host()
    reads: list[int] = []
    now = [1000.0]

    async def locked(*args: Any, **kwargs: Any) -> Any:
        reads.append(1)
        raise RuntimeError("database is locked")

    monkeypatch.setattr(host.ledger, "select", locked)
    monkeypatch.setattr(wiring.mount_module, "_restore_clock", lambda: now[0])

    for _ in range(3):
        await wiring.routes.list_tasks()
        now[0] += 5
    assert reads == [1]

    now[0] += wiring.mount_module.RESTORE_RETRY_SECONDS
    await wiring.routes.list_tasks()
    assert reads == [1, 1]


@pytest.mark.parametrize("nekopower_is_on", [True, False])
async def test_stopping_everything_right_after_a_restart_stops_what_was_left_under_way(
    wiring, tmp_path, monkeypatch, nekopower_is_on
):
    # Nothing read the tasks first: no page was open, nothing was dispatched.
    commission = await _left_by_an_earlier_process(tmp_path)
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", nekopower_is_on)
    assert wiring.host_mount.peek_host() is None

    stopped = await wiring.mount_module.stop_everything()

    assert stopped == 1
    assert (await wiring.host_mount.peek_host().ledger.get(commission.id)).status == "cancelled"


async def test_stopping_everything_right_after_a_restart_hands_nothing_over_while_the_host_is_made_ready(
    wiring, tmp_path, monkeypatch
):
    from nekopower.host.ledger import Ledger, MessageLimits

    # An earlier process left a note for a session with nothing under way, and something to stop.
    commission = await _left_by_an_earlier_process(tmp_path)
    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    made = []
    for title in ("sender", "target"):
        row, _created = await earlier.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent"
        )
        row, _session = await earlier.give_session(row.id, kind="single", name=title)
        await earlier.transition(row.id, "working")
        made.append(row)
    sender, target = made
    await earlier.transition(target.id, "done")
    message, refusal, _wait = await earlier.message_add(
        from_session=sender.session_id,
        from_commission=sender.id,
        to_session=target.session_id,
        body="rebuild it",
        depth=1,
        notify_when_done=False,
        notice_after=3600.0,
        limits=MessageLimits(target_interval=0.0, per_hour=10, queue_max=10, dedup_seconds=0.0),
    )
    assert refusal == ""
    await earlier.transition(sender.id, "done")
    await earlier.close()
    ready = wiring.mount_module.ready_host
    held: list[int] = []

    async def looking() -> Any:
        # Making the host ready starts what waits to be handed to sessions: held before that.
        held.append(wiring.host_mount.get_host().wakes._holds)
        return await ready()

    monkeypatch.setattr(wiring.mount_module, "ready_host", looking)

    assert await wiring.mount_module.stop_everything() == 1

    host = wiring.host_mount.peek_host()
    assert held == [1] and host.wakes._holds == 0
    assert (await host.ledger.get(commission.id)).status == "cancelled"
    assert (await host.ledger.message_get(message.id)).status == "void"
    assert [item for item in await host.ledger.select() if item.source == "session"] == []


async def test_a_stop_that_is_cancelled_while_the_host_is_made_ready_lets_go_of_what_it_held(
    wiring, tmp_path, monkeypatch
):
    await _left_by_an_earlier_process(tmp_path)
    reached = asyncio.Event()

    async def never_ready() -> Any:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(wiring.mount_module, "ready_host", never_ready)
    stopping = asyncio.ensure_future(wiring.mount_module.stop_everything())
    await asyncio.wait_for(reached.wait(), 5.0)
    host = wiring.host_mount.peek_host()
    assert host.wakes._holds == 1

    stopping.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stopping

    # Given up, and not left held: held, nothing would be handed to a session for as long
    # as the process lasts.
    assert host.wakes._holds == 0


async def test_a_host_built_while_a_stop_looks_for_the_record_hands_nothing_over_until_the_stop_is_through(
    wiring, tmp_path, monkeypatch
):
    await _left_by_an_earlier_process(tmp_path)
    exists = wiring.mount_module.ledger_exists
    held: list[int] = []

    async def looking() -> bool:
        # As a page that asks for the tasks while the stop looks for the record: it builds the
        # host and starts it. Started as usual, it would hand over what an earlier process left.
        host = await wiring.mount_module.ready_host()
        held.append(host.wakes._holds)
        return await exists()

    monkeypatch.setattr(wiring.mount_module, "ledger_exists", looking)

    assert await wiring.mount_module.stop_everything() == 1

    host = wiring.host_mount.peek_host()
    assert held == [1] and host.wakes._holds == 0
    assert wiring.mount_module._stops_on_their_way == 0 and wiring.mount_module._held_for_stops == []


async def test_stopping_everything_without_a_record_builds_nothing(wiring, tmp_path):
    assert await wiring.mount_module.stop_everything() == 0

    assert wiring.host_mount.peek_host() is None
    assert not (tmp_path / "nekopower").exists()
    assert wiring.mount_module._stops_on_their_way == 0


async def test_stopping_everything_starts_every_stop_before_it_waits_for_one(wiring, monkeypatch):
    host = wiring.host_mount.get_host()
    ids = []
    for title in ("第一件", "第二件", "第三件"):
        commission, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
        await host.ledger.transition(commission.id, "working")
        ids.append(commission.id)
    started: list[str] = []
    slow_to_answer = asyncio.Event()
    really_abort = host.abort

    async def abort(commission_id: str, *, reason: str = "stopped") -> Any:
        started.append(commission_id)
        if len(started) == 1:
            # The plugin of whichever is stopped first takes its time to
            # acknowledge the cancel.
            await slow_to_answer.wait()
        return await really_abort(commission_id, reason=reason)

    monkeypatch.setattr(host, "abort", abort)

    stopping = asyncio.ensure_future(wiring.mount_module.stop_everything())
    await wait_until(lambda: len(started) == 3, what="every stop being started")
    await wait_until(
        lambda: sorted(task["id"] for task in wiring.mount_module.hud.all() if task["status"] == "cancelled")
        == sorted(started[1:]),
        what="the other two being stopped meanwhile",
    )
    assert not stopping.done()
    slow_to_answer.set()

    assert await asyncio.wait_for(stopping, 5.0) == 3


async def test_a_stop_that_fails_does_not_keep_the_others_from_being_stopped(wiring, monkeypatch):
    host = wiring.host_mount.get_host()
    ids = []
    for title in ("第一件", "第二件"):
        commission, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
        await host.ledger.transition(commission.id, "working")
        ids.append(commission.id)
    really_abort = host.abort

    async def abort(commission_id: str, *, reason: str = "stopped") -> Any:
        if commission_id == ids[0]:
            raise RuntimeError("database is locked")
        return await really_abort(commission_id, reason=reason)

    monkeypatch.setattr(host, "abort", abort)

    assert await wiring.mount_module.stop_everything() == 1
    assert (await host.ledger.get(ids[1])).status == "cancelled"


async def test_a_deferred_result_that_ran_out_while_the_process_was_down_fails_when_the_tasks_are_first_read(
    wiring, tmp_path
):
    # Its timer went with the earlier process. A page that only reads the
    # tasks dispatches nothing, so nothing else would ever look at it.
    commission = await _left_by_an_earlier_process(tmp_path, due_in=-5.0)

    listed = await wiring.routes.list_tasks()

    assert (await wiring.host_mount.peek_host().ledger.get(commission.id)).status == "failed"
    assert [(task["id"], task["status"]) for task in listed["tasks"]] == [(commission.id, "failed")]


async def test_a_deferred_result_still_in_time_is_timed_again_when_the_tasks_are_first_read(wiring, tmp_path):
    commission = await _left_by_an_earlier_process(tmp_path)

    await wiring.routes.list_tasks()

    host = wiring.host_mount.peek_host()
    assert (await host.ledger.get(commission.id)).status == "working"
    assert commission.id in host.brain._deferred_timers


# ---------------------------------------------------------------------------
# The task endpoints the HUD uses
# ---------------------------------------------------------------------------


async def _running_task(wiring: Any, server: FakePluginServer) -> tuple[str, asyncio.Event]:
    _weather(server)
    gate = asyncio.Event()

    async def slow(args: dict[str, Any]) -> dict[str, Any]:
        await gate.wait()
        return finish({"reply": "sunny"})

    server.handlers[("weather", "today")] = slow
    answer = await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan"})
    task_id = answer["commission_id"]
    await wait_until(lambda: any(task["status"] == "running" for task in wiring.updates(task_id)), what="the call")
    return task_id, gate


async def test_tasks_and_the_status_snapshot_read_the_same_view(wiring, server, monkeypatch):
    task_id, gate = await _running_task(wiring, server)
    monkeypatch.setattr("app.agent_server._check_agent_api_gate", lambda: {"ready": True, "reasons": []})

    listed = await wiring.routes.list_tasks()
    one = await wiring.runtime.get_task(task_id)
    snapshot = wiring.routes._collect_agent_status_snapshot()
    gate.set()

    assert [(task["id"], task["status"], task["source"]) for task in listed["tasks"]] == [
        (task_id, "running", "runtime")
    ]
    assert (one["id"], one["status"], one["type"]) == (task_id, "running", "user_plugin")
    assert [task["id"] for task in snapshot["active_tasks"]] == [task_id]
    assert "openclaw" not in snapshot["capabilities"]
    assert set(snapshot["flags"]) == {"user_plugin_enabled"}


async def test_unknown_task_is_not_found(wiring):
    from fastapi import HTTPException

    for route in (wiring.runtime.get_task, wiring.runtime.cancel_task):
        with pytest.raises(HTTPException) as raised:
            await route("no-such-task")
        assert raised.value.status_code == 404


async def test_cancel_stops_the_task_tells_the_plugin_and_reports_it(wiring, server):
    task_id, gate = await _running_task(wiring, server)
    # The HUD can show "running" before the plugin receives this task.
    await wait_until(
        lambda: any(call["task_id"] == task_id for call in server.calls),
        what="the plugin receiving the task",
    )

    answer = await wiring.runtime.cancel_task(task_id)

    assert answer == {"success": True, "task_id": task_id, "status": "cancelled"}
    await wait_until(lambda: server.cancelled, what="the cancel reaching the plugin")
    assert [plugin_id for plugin_id, _run in server.cancelled] == ["weather"]
    await wait_until(lambda: wiring.of("task_result"), what="the report of the stop")
    (report,) = wiring.of("task_result")
    assert (report["task_id"], report["status"], report["success"]) == (task_id, "cancelled", False)
    last = wiring.updates(task_id)[-1]
    assert (last["status"], last["error"]) == ("cancelled", "Cancelled by user")
    # A second cancel finds it ended and says what it is.
    again = await wiring.runtime.cancel_task(task_id)
    assert again == {"success": False, "error": "task is not active", "status": "cancelled"}
    gate.set()


async def test_end_all_stops_every_task_under_way(wiring, server, monkeypatch):
    from app.agent_server import nekopower_builtins

    task_id, gate = await _running_task(wiring, server)
    second = await wiring.runtime.nekopower_dispatch({"text": "查一下北京后天的天气", "lanlan_name": "Mei"})
    closes: list[int] = []

    async def close_browser() -> None:
        closes.append(1)

    # There is no browser and no desktop in a test run; that end_all turns to
    # the browser is recorded.
    monkeypatch.setattr(nekopower_builtins.provider, "close_browser", close_browser)
    monkeypatch.setattr(nekopower_builtins.provider, "_desktop", None)

    answer = await wiring.routes.admin_control({"action": "end_all"})

    assert answer["success"] is True
    host = wiring.host_mount.peek_host()
    assert (await host.ledger.get(task_id)).status == "cancelled"
    assert (await host.ledger.get(second["commission_id"])).status == "cancelled"
    assert wiring.mount_module.hud.active() == []
    # The browser the browser tools started does not outlive the tasks.
    assert closes == [1]
    gate.set()


async def test_deferred_callback_completes_the_commission(wiring, server, monkeypatch):
    async def remind(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"deferred": True, "reminder_id": "r-1", "reply": "will remind"})

    async def bind_task(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"ok": True})

    server.add_plugin(
        plugin(
            "memo",
            "Reminders",
            [entry("remind", "Remind later"), entry("bind_task", "Bind", metadata={"agent_hidden": True})],
            keywords=["提醒"],
        ),
        remind=remind,
        bind_task=bind_task,
    )
    wiring.llm.fine = [pick_plugin("memo", "remind", {"at": "17:00"})]
    answer = await wiring.runtime.nekopower_dispatch({"text": "五点提醒我开会", "lanlan_name": "Lan"})
    task_id = answer["commission_id"]
    host = wiring.host_mount.peek_host()
    await wait_until(lambda: _deferred(host, task_id), what="the deferred result")

    done = await wiring.runtime.complete_deferred_task(task_id)
    again = await wiring.runtime.complete_deferred_task(task_id)

    assert done == {"ok": True}
    assert again == {"ok": True, "skipped": True, "status": "completed"}
    assert (await host.ledger.get(task_id)).status == "done"
    # The plugin was handed the task's id as the agent_task_id to call back with.
    bind = next(call for call in server.calls if call["entry_id"] == "bind_task")
    assert bind["args"]["agent_task_id"] == task_id
    assert bind["args"]["reminder_id"] == "r-1"


async def _deferred(host: Any, task_id: str) -> bool:
    commission = await host.ledger.get(task_id)
    return commission is not None and commission.deferred_until is not None


async def test_deferred_callback_for_something_that_is_not_deferred(wiring, server, monkeypatch):
    from fastapi import HTTPException

    task_id, gate = await _running_task(wiring, server)

    with pytest.raises(HTTPException) as not_deferred:
        await wiring.runtime.complete_deferred_task(task_id)
    with pytest.raises(HTTPException) as unknown:
        await wiring.runtime.complete_deferred_task("no-such-task")
    gate.set()

    assert (not_deferred.value.status_code, unknown.value.status_code) == (400, 404)


# ---------------------------------------------------------------------------
# The HUD's view
# ---------------------------------------------------------------------------


def _commission(**values: Any) -> Any:
    base = {
        "id": "c1",
        "lanlan_name": "Lan",
        "title": "sort the photos",
        "dispatch_text": "sort the photos by month",
        "status": "working",
        "status_reason": "",
        "route": "task_agent",
        "plugin_id": None,
        "entry_id": None,
        "parent_id": None,
        "name": None,
        "created_at": 1_700_000_000.0,
        "started_at": 1_700_000_005.0,
        "ended_at": None,
        "updated_at": 1_700_000_005.0,
        "lang": "en",
    }
    base.update(values)
    # What it asks while it waits for the user (``asked``), as the ledger's row reads it.
    asked = base.pop("asked", None)
    return SimpleNamespace(**base, question=lambda: asked)


@pytest.mark.parametrize(
    "status, shown",
    [
        ("queued", "queued"),
        ("working", "running"),
        ("waiting_user", "waiting_user"),
        ("done", "completed"),
        ("blocked", "blocked"),
        ("failed", "failed"),
        ("cancelled", "cancelled"),
    ],
)
def test_every_ledger_status_has_its_word_for_the_hud(status, shown):
    from app.agent_server.nekopower_mount import HUD_ACTIVE, hud_task
    from nekopower.host.ledger import STATUSES

    task = hud_task(_commission(status=status, ended_at=1_700_000_050.0, status_reason="why"))

    assert status in STATUSES
    assert task["status"] == shown
    # Ended tasks carry when they ended; the ones that went wrong, why.
    assert ("end_time" in task) == (shown not in HUD_ACTIVE)
    assert task.get("error") == ("why" if shown in ("failed", "blocked", "cancelled") else None)


def test_hud_task_of_a_task_agent_and_of_a_task_not_yet_decided():
    from app.agent_server.nekopower_mount import hud_task

    shown = hud_task(_commission())
    undecided = hud_task(_commission(route=None, status="queued", started_at=None))

    assert shown == {
        "id": "c1",
        "status": "running",
        "type": "task_agent",
        "start_time": "2023-11-14T22:13:25Z",
        "params": {"description": "sort the photos", "instruction": "sort the photos by month"},
        "lanlan_name": "Lan",
        "question": None,
        "commission_ref": {"page": "commission", "commission": "c1", "tab": "overview"},
    }
    assert (undecided["type"], undecided["start_time"]) == ("task", "2023-11-14T22:13:20Z")


PERMISSION = {
    "kind": "permission", "id": "q1", "category": "run_command", "detail": {"command": "npm run build"},
    "options": ["always", "session", "once", "deny"],
}


def test_a_task_that_waits_for_the_user_carries_what_it_asks_and_no_other_does():
    from app.agent_server.nekopower_mount import hud_task

    waiting = hud_task(_commission(status="waiting_user", asked=dict(PERMISSION)))

    # As a card shows it: the question, and what is to be allowed in one line.
    assert {key: waiting["question"][key] for key in PERMISSION} == PERMISSION
    assert "npm run build" in waiting["question"]["line"] and waiting["question"]["line_cut"] is False
    # Structured wording + subject for frontend locale packs (no backend 8-locale pre-translation).
    assert waiting["question"]["wording"] == "run_command"
    assert waiting["question"]["subject"] == "npm run build"
    assert waiting["question"]["subject_cut"] is False
    assert "lines" not in waiting["question"]
    # Said as None once it does not wait: the page merges what it is sent into what it has.
    for status in ("queued", "working", "done", "blocked", "failed", "cancelled"):
        task = hud_task(_commission(status=status, asked=dict(PERMISSION), ended_at=1_700_000_050.0))
        assert "question" in task and task["question"] is None, status


async def test_a_commission_that_stops_waiting_has_the_card_of_its_question_closed(wiring):
    change = wiring.mount_module._on_commission_change
    # One the HUD shows, and a task agent's own task agent, which it does not.
    for commission_id, parent in (("c1", None), ("c2", "c1")):
        waiting = _commission(id=commission_id, parent_id=parent, status="waiting_user", asked={**PERMISSION, "id": f"q-{commission_id}"})
        change(waiting, "working")
        change(_commission(id=commission_id, parent_id=parent, status="working"), "waiting_user")
    await wait_until(lambda: len(wiring.of("nekopower_question")) == 2)

    closed = wiring.of("nekopower_question")
    assert [(event["task_id"], event["question_id"], event["question"], event["lanlan_name"]) for event in closed] == [
        ("c1", "q-c1", None, "Lan"), ("c2", "q-c2", None, "Lan"),
    ]
    # In the order things happened: the task is back at work on the HUD before its card closes.
    kinds = [event["event_type"] for event in wiring.events]
    assert kinds.index("nekopower_question") > kinds.index("task_update")
    # The task agent's own one is not shown: what it asks is, with the task shown above it, until it asks no more.
    assert [(task["status"], _asked_below(task)) for task in wiring.updates("c1")] == [
        ("waiting_user", []), ("running", []), ("running", [("c2", "q-c2")]), ("running", []),
    ]
    assert wiring.updates("c2") == []


async def test_nothing_is_closed_for_a_commission_that_did_not_wait_for_the_user(wiring):
    change = wiring.mount_module._on_commission_change
    change(_commission(status="working"), "queued")
    change(_commission(status="done", ended_at=1_700_000_050.0), "working")
    # Still waiting (written again as it waits): its card stays.
    change(_commission(id="c5", status="waiting_user", asked=dict(PERMISSION)), "waiting_user")
    await wait_until(lambda: len(wiring.updates()) == 3)

    assert wiring.of("nekopower_question") == []


def test_a_task_agents_own_task_agent_is_not_shown():
    from app.agent_server.nekopower_mount import HudTasks, hud_task

    child = _commission(id="c2", parent_id="c1")

    assert hud_task(child) is None
    view = HudTasks()
    assert view.update(child) is None
    assert view.all() == []


def _below(commission_id: str, parent: str, question_id: str | None = None, **values: Any) -> Any:
    """A task agent's own task agent: waiting for the user with an approval if ``question_id`` is given."""
    if question_id is not None:
        values.setdefault("status", "waiting_user")
        values.setdefault("asked", {**PERMISSION, "id": question_id})
    return _commission(id=commission_id, parent_id=parent, name=f"agent-{commission_id}", title=f"job {commission_id}", **values)


def _asked_below(task: dict[str, Any]) -> list[tuple[str, str]]:
    return [(item["id"], item["question"]["id"]) for item in task["sub_questions"]]


def test_what_a_task_agents_own_task_agents_ask_is_shown_with_the_task_above_them():
    from app.agent_server.nekopower_mount import HudTasks

    view = HudTasks()
    top = view.update(_commission(id="c1"))
    # Said as none, for the page merges what it is sent into what it has.
    assert top["sub_questions"] == []

    shown = view.update(_below("c2", "c1", "q2"))
    # The task shown above it, with who asks and what, as a card shows it (the line of an approval included).
    assert shown["id"] == "c1" and shown["status"] == "running"
    [item] = shown["sub_questions"]
    assert {key: item[key] for key in ("id", "name", "title")} == {"id": "c2", "name": "agent-c2", "title": "job c2"}
    assert item["question"]["id"] == "q2" and "npm run build" in item["question"]["line"]
    # One that one started asks as well: shown with the same task, after the one that asked first.
    assert _asked_below(view.update(_below("c3", "c2", "q3"))) == [("c2", "q2"), ("c3", "q3")]
    # Written again as it waits: nothing new to tell.
    assert view.update(_below("c2", "c1", "q2")) is None
    # A new question takes the place of the one it asked, where that one stood.
    assert _asked_below(view.update(_below("c2", "c1", "q4"))) == [("c2", "q4"), ("c3", "q3")]
    # The task shown, told of again as it moves on, keeps them.
    assert _asked_below(view.update(_commission(id="c1"))) == [("c2", "q4"), ("c3", "q3")]
    assert _asked_below(view.get("c1")) == [("c2", "q4"), ("c3", "q3")]

    # Answered: back at work, and taken off (whatever its row still reads of the question).
    assert _asked_below(view.update(_below("c2", "c1", "q4", status="working"))) == [("c3", "q3")]
    assert view.update(_below("c3", "c2", status="cancelled"))["sub_questions"] == []
    # One that did not wait goes on without the task being told again.
    assert view.update(_below("c2", "c1", status="done")) is None
    assert view.get("c1")["sub_questions"] == []
    # Never shown as tasks of their own.
    assert [task["id"] for task in view.all()] == ["c1"]


def test_nothing_is_kept_of_what_is_asked_under_a_task_not_in_view():
    from app.agent_server.nekopower_mount import HudTasks

    view = HudTasks()
    # The task it was started for let go of already (or never seen): nothing to show it with, nothing kept.
    assert view.update(_below("c2", "c1", "q2")) is None
    assert view.update(_below("c3", "c2", "q3")) is None
    assert (view._parents, view._asked_below) == ({}, {})
    assert view.update(_commission(id="c1"))["sub_questions"] == []
    # Waiting with nothing on record that a card could show: not one to be answered there, and nothing kept.
    assert view.update(_below("c5", "c1", status="waiting_user")) is None
    assert view._asked_below == {}


def test_who_is_under_a_task_is_let_go_of_with_the_task():
    from app.agent_server.nekopower_mount import HUD_RETENTION_SECONDS, HudTasks

    now = [100.0]
    view = HudTasks(clock=lambda: now[0])
    view.update(_commission(id="c1"))
    view.update(_below("c2", "c1", "q2"))
    view.update(_commission(id="other"))
    view.update(_below("c9", "other", "q9"))
    view.update(_below("c9", "other", status="working"))
    # Ended with one under it still asking (stopped, and the word of that one not in yet).
    view.update(_commission(id="c1", status="cancelled", ended_at=1_700_000_050.0))

    now[0] += HUD_RETENTION_SECONDS + 1
    view.update(_commission(id="other"))
    assert [task["id"] for task in view.all()] == ["other"]
    # Who is under the task still shown is kept, for one it starts may ask; nothing is kept of what is not asked.
    assert view._parents == {"c9": "other"}
    assert view._asked_below == {}
    view.update(_below("c9", "other", "q10"))
    view.clear()
    assert (view._parents, view._asked_below) == ({}, {})


def test_ended_tasks_stay_in_view_for_a_while_and_then_go():
    from app.agent_server.nekopower_mount import HUD_RETENTION_SECONDS, HudTasks

    now = [100.0]
    view = HudTasks(clock=lambda: now[0])
    view.update(_commission(id="a", status="working"))
    view.update(_commission(id="b", status="done", ended_at=1_700_000_050.0))

    assert [task["id"] for task in view.active()] == ["a"]
    assert sorted(task["id"] for task in view.all()) == ["a", "b"]

    now[0] += HUD_RETENTION_SECONDS + 1
    assert [task["id"] for task in view.all()] == ["a"]
    assert view.get("b") is None


def test_a_task_taken_up_again_is_under_way_again():
    from app.agent_server.nekopower_mount import HUD_RETENTION_SECONDS, HudTasks

    now = [100.0]
    view = HudTasks(clock=lambda: now[0])
    view.update(_commission(status="failed", ended_at=1_700_000_050.0))
    view.update(_commission(status="working"))

    now[0] += HUD_RETENTION_SECONDS + 1
    assert [task["status"] for task in view.all()] == ["running"]


def test_progress_moves_only_a_running_task_and_keeps_the_plugins_name():
    from app.agent_server.nekopower_mount import HudTasks

    view = HudTasks()
    view.update(_commission(route="plugin", plugin_id="weather", entry_id="today"))
    view._tasks["c1"]["params"]["plugin_name"] = "Weather"

    moved = view.progress("c1", {"progress": 0.4, "step": 2, "step_total": 5, "stage": None})
    after = view.update(_commission(route="plugin", plugin_id="weather", entry_id="today", status="done"))

    assert (moved["progress"], moved["step"], moved["step_total"]) == (0.4, 2, 5)
    assert "stage" not in moved
    assert after["params"]["plugin_name"] == "Weather"
    assert view.progress("c1", {"progress": 0.9}) is None
    assert view.progress("unknown", {"progress": 0.9}) is None


# ---------------------------------------------------------------------------
# Reports to the main server
# ---------------------------------------------------------------------------


def _item(kind: str, payload: dict[str, Any], item_id: int = 7) -> Any:
    return SimpleNamespace(id=item_id, kind=kind, payload=payload, commission_id=payload.get("task_id"))


async def test_a_task_result_row_goes_out_as_the_task_result_event(wiring):
    payload = {"lanlan_name": "Lan", "task_id": "c1", "channel": "task_agent", "status": "completed", "summary": "done"}

    sent = await wiring.mount_module.send_report(_item("task_result", payload))

    assert sent is True
    (event,) = wiring.events
    assert {key: event[key] for key in payload} == payload
    assert event["event_type"] == "task_result"


@pytest.mark.parametrize(
    "kind, payload, status",
    [
        ("question", {"question": {"kind": "report"}, "delivery_mode": "proactive"}, "completed"),
        ("correction", {"reason": "no_capability", "delivery_mode": "proactive"}, "blocked"),
        ("correction", {"reason": "can_do", "delivery_mode": "proactive"}, "blocked"),
        ("correction", {"reason": "filed", "delivery_mode": "passive"}, "completed"),
        ("receipt", {"receipt": "accepted", "delivery_mode": "passive"}, "completed"),
    ],
)
async def test_a_sentence_for_her_goes_out_as_a_message_from_the_system(wiring, kind, payload, status):
    payload = {"lanlan_name": "Lan", "task_id": "c1", "text": "something she is told", **payload}

    sent = await wiring.mount_module.send_report(_item(kind, payload))

    assert sent is True
    (event,) = wiring.events
    assert event["event_type"] == "proactive_message"
    assert (event["lanlan_name"], event["task_id"]) == ("Lan", "c1")
    assert event["text"] == event["summary"] == event["detail"] == "something she is told"
    assert (event["source_kind"], event["channel"]) == ("system", "nekopower")
    assert event["delivery_mode"] == payload["delivery_mode"]
    assert event["status"] == status
    # For her only: an explicit empty list shows it neither in the chat nor as a HUD toast.
    assert event["visibility"] == []
    assert event["coalesce_key"] == f"nekopower:{kind}:c1"


async def test_a_question_goes_out_with_its_parts_for_a_card_to_answer_it_on(wiring):
    card = {**PERMISSION, "line": "run the command npm run build", "line_cut": False}
    payload = {
        "lanlan_name": "Lan", "task_id": "c1", "title": "build the site", "text": "what she passes on",
        "question": dict(PERMISSION), "card": card, "route": "task_agent", "delivery_mode": "proactive",
    }

    assert await wiring.mount_module.send_report(_item("question", payload)) is True

    (event,) = wiring.events
    # One event: the card is shown when her sentence is delivered, and not without it.
    assert event["event_type"] == "proactive_message" and event["text"] == "what she passes on"
    assert (event["question"], event["title"], event["route"]) == (card, "build the site", "task_agent")


@pytest.mark.parametrize(
    "kind, payload",
    [
        # Only a question brings one along.
        ("correction", {"reason": "no_capability", "question": dict(PERMISSION)}),
        # Not without the commission it is answered for, nor with something that is no question.
        ("question", {"task_id": "", "question": dict(PERMISSION)}),
        ("question", {"question": "allow it?"}),
    ],
)
async def test_no_card_goes_out_with_anything_else(wiring, kind, payload):
    payload = {"lanlan_name": "Lan", "task_id": "c1", "text": "something she is told", "delivery_mode": "proactive", **payload}

    assert await wiring.mount_module.send_report(_item(kind, payload)) is True

    (event,) = wiring.events
    assert "question" not in event and "route" not in event


@pytest.mark.parametrize(
    "said, shown",
    [
        (["hud"], ["hud"]),
        # Only the HUD: nothing NekoPower writes is rendered as a chat bubble of hers.
        (["chat", "hud"], ["hud"]),
        (["chat"], []),
        (None, []),
    ],
)
async def test_what_nekopower_tells_the_user_of_itself_is_shown_on_the_hud_and_said_to_no_model(wiring, said, shown):
    payload = {
        "lanlan_name": "Lan",
        "task_id": None,
        "receipt": "context_window",
        "text": "The model takes less context than was assumed.",
        "delivery_mode": "silent",
        **({"visibility": said} if said is not None else {}),
    }

    sent = await wiring.mount_module.send_report(_item("receipt", payload))

    assert sent is True
    (event,) = wiring.events
    assert event["event_type"] == "proactive_message"
    # Silent: the main server puts it into no model's context, and still fires the HUD.
    assert event["delivery_mode"] == "silent"
    assert event["visibility"] == shown
    assert event["text"] == "The model takes less context than was assumed."


async def test_a_task_filed_for_her_is_sent_on_with_its_turn(wiring):
    filed = {"turn_key": "3:abc", "task": "查天气", "receipt": "已受理：查天气"}
    payload = {"lanlan_name": "Lan", "reason": "filed", "text": "替你派发了。", "delivery_mode": "passive"}

    assert await wiring.mount_module.send_report(_item("correction", {**payload, "filed_task": filed})) is True
    assert await wiring.mount_module.send_report(_item("correction", payload)) is True

    with_turn, without = wiring.events
    assert with_turn["filed_task"] == filed and with_turn["delivery_mode"] == "passive"
    assert "filed_task" not in without


async def test_a_row_with_nothing_to_say_is_done_with_and_not_sent(wiring):
    sent = await wiring.mount_module.send_report(_item("correction", {"lanlan_name": "Lan", "text": "  "}))

    assert sent is True
    assert wiring.events == []


async def test_a_report_the_bridge_does_not_take_is_tried_again(wiring, server):
    _weather(server)
    wiring.bridge_up = False
    answer = await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan"})
    host = wiring.host_mount.peek_host()
    await wait_until(lambda: _attempted(host), what="a failed attempt")
    assert wiring.of("task_result") == []

    wiring.bridge_up = True
    await host.ledger.run(lambda conn: conn.execute("UPDATE outbox SET next_attempt_at = 0"))
    host.outbox.kick()

    await wait_until(lambda: wiring.of("task_result"), what="the report going out after all")
    assert wiring.of("task_result")[0]["task_id"] == answer["commission_id"]


async def _attempted(host: Any) -> bool:
    return any(item.attempts >= 1 for item in await host.ledger.outbox_pending())


# ---------------------------------------------------------------------------
# The check of a turn
# ---------------------------------------------------------------------------


def _turn(event_id: str = "e1", **values: Any) -> dict[str, Any]:
    event = {
        "event_type": "turn_check_request",
        "event_id": event_id,
        "lanlan_name": "Lan",
        "user_text": "帮我查一下上海明天的天气",
        "reply_text": "好的，我这就去查",
        "external_intent": 0.8,
        "language": "zh-CN",
        "conversation_id": "conv-1",
    }
    event.update(values)
    return event


async def test_a_turn_check_request_is_acknowledged_and_her_promise_dispatched(wiring, server):
    _weather(server)
    wiring.llm.turn = [{"verdict": "promised", "task": "查上海明天的天气"}]

    await wiring.runtime._handle_turn_check_request(_turn())

    await wait_until(lambda: wiring.of("turn_check_ack"), what="the acknowledgement")
    assert [(ack["event_id"], ack["lanlan_name"]) for ack in wiring.of("turn_check_ack")] == [("e1", "Lan")]
    host = wiring.host_mount.peek_host()
    (commission,) = await host.ledger.select(lanlan_name="Lan")
    assert (commission.source, commission.dispatch_text) == ("promised", "查上海明天的天气")
    assert commission.conversation_id == "conv-1"
    await wait_until(lambda: wiring.of("proactive_message"), what="her being told")
    notice = wiring.of("proactive_message")[0]
    assert (notice["delivery_mode"], notice["text"]) == ("passive", "你刚才答应的事已经替你派发了。已受理：查上海明天的天气")


async def test_the_same_request_sent_again_is_acknowledged_but_checked_once(wiring, server):
    _weather(server)
    wiring.llm.turn = [{"verdict": "none"}]

    await wiring.runtime._handle_turn_check_request(_turn("same"))
    await wiring.runtime._handle_turn_check_request(_turn("same"))
    await wiring.runtime._handle_turn_check_request(_turn("other"))

    await wait_until(lambda: len(wiring.of("turn_check_ack")) == 3, what="three acknowledgements")
    assert wiring.llm.tiers() == ["turn_check", "turn_check"]


async def test_a_turn_check_with_the_master_switch_off_builds_nothing(wiring, monkeypatch):
    monkeypatch.setattr(wiring.shared.Modules, "analyzer_enabled", False)

    await wiring.runtime._handle_turn_check_request(_turn())

    await wait_until(lambda: wiring.of("turn_check_ack"), what="the acknowledgement")
    assert wiring.host_mount.peek_host() is None
    assert wiring.llm.calls == []


@pytest.mark.parametrize("values", [{"user_text": None}, {"reply_text": 3}, {"lanlan_name": ""}])
async def test_a_malformed_turn_check_request_is_dropped(wiring, values):
    await wiring.runtime._handle_turn_check_request(_turn(**values))

    assert wiring.host_mount.peek_host() is None
    assert wiring.llm.calls == []


async def test_a_score_that_is_not_a_number_is_no_score(wiring, server):
    _weather(server)
    wiring.llm.turn = [{"verdict": "none"}]

    # No usable score never holds a turn back, so the check runs.
    await wiring.runtime._handle_turn_check_request(_turn(external_intent="high", user_text="今天好累啊"))

    assert wiring.llm.tiers() == ["turn_check"]


async def test_session_events_route_a_turn_check_and_ignore_the_old_analyze_request(wiring, server):
    _weather(server)
    wiring.llm.turn = [{"verdict": "none"}]

    await wiring.runtime._on_session_event(_turn("via-event"))
    await wiring.runtime._on_session_event({"event_type": "analyze_request", "lanlan_name": "Lan", "messages": []})

    await wait_until(lambda: wiring.llm.count("turn_check") == 1, what="the check")
    assert [ack["event_id"] for ack in wiring.of("turn_check_ack")] == ["via-event"]


async def test_settings_turn_check_handoff_and_external_fallback_wiring(wiring, server):
    _weather(server)
    wiring.llm.turn = [{"verdict": "promised", "scope": "settings", "task": "查一下上海天气设置"}]

    await wiring.runtime._handle_turn_check_request(_turn("ev-handoff", user_text="帮我查一下上海天气"))
    await wait_until(lambda: wiring.of("self_settings_turn_check"), what="settings handoff event")
    (handoff,) = wiring.of("self_settings_turn_check")
    assert handoff["event_id"] == "ev-handoff"
    assert handoff["allow_external_fallback"] is True

    # Simulate main_server bouncing back turn_check_external_fallback with duplicate retry.
    fb_event = {
        "event_type": "turn_check_external_fallback",
        "event_id": "fb-1",
        "original_event_id": "ev-handoff",
        "lanlan_name": "Lan",
        "verdict": "promised",
        "task": "查上海明天的天气",
        "user_text": "帮我查一下上海明天的天气",
        "reply_text": "好的我去查",
        "conversation_id": "conv-1",
        "language": "zh-CN",
        "dispatch_generation": handoff["dispatch_generation"],
        "looked_up_status": False,
        "created_at": handoff["created_at"],
    }
    await wiring.runtime._on_session_event(fb_event)
    await wiring.runtime._on_session_event(fb_event)  # duplicate retry acked, executed once

    await wait_until(
        lambda: [ack["event_id"] for ack in wiring.of("turn_check_ack")].count("fb-1") == 2,
        what="both fallback acks",
    )
    await wait_until(lambda: wiring.of("task_result"), what="external fallback completion")
    assert len(wiring.of("task_result")) == 1
    assert wiring.llm.tiers() == ["turn_check", "fine"]


@pytest.mark.parametrize(
    "given, expected",
    [("zh-TW", "zh-TW"), ("ja", "ja"), ("zh-CN", "zh-CN")],
)
def test_the_sessions_language_is_passed_on_as_given(given, expected):
    from app.agent_server import api_runtime

    assert api_runtime._resolve_session_language(given) == expected


def test_an_unknown_language_falls_back_to_the_process_default(monkeypatch):
    from app.agent_server import api_runtime
    from utils import result_parser

    monkeypatch.setattr(result_parser, "_get_lang", lambda lang: "ko")

    assert api_runtime._resolve_session_language("klingon") == "ko"
    assert api_runtime._resolve_session_language(None) == "ko"


# ---------------------------------------------------------------------------
# The built-in tools, as this process offers them
# ---------------------------------------------------------------------------
# The tools themselves and how a call is carried out are covered with the
# package (test_builtin_*.py); here it is what only the agent process knows.


class Bridge:
    """Stands in for the event bridge to the main server: keeps what it is handed."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def emit_to_main(self, event: dict[str, Any]) -> bool:
        self.events.append(event)
        return True


@pytest.fixture
def builtins(monkeypatch: Any) -> Any:
    from app.agent_server import _shared, nekopower_builtins, nekopower_mount

    bridge = Bridge()
    monkeypatch.setattr(_shared.Modules, "analyzer_enabled", True)
    monkeypatch.setattr(
        _shared.Modules,
        "agent_flags",
        {
            "computer_use_enabled": True,
            "browser_use_enabled": True,
            "headless_browser_enabled": True,
            "user_plugin_enabled": True,
        },
    )
    monkeypatch.setattr(
        _shared.Modules,
        "capability_cache",
        {
            "computer_use": {"ready": True, "reason": ""},
            "browser_use": {"ready": True, "reason": ""},
            "headless_browser": {"ready": True, "reason": ""},
        },
    )
    monkeypatch.setattr(_shared.Modules, "agent_bridge", bridge)
    monkeypatch.setattr(_shared.Modules, "_background_tasks", set())
    monkeypatch.setattr(nekopower_builtins, "_in_use", {})
    # Neither a desktop nor a browser exists in a test run.
    monkeypatch.setattr(nekopower_builtins.provider, "_desktop", None)
    monkeypatch.setattr(nekopower_builtins.provider, "_browser", None)
    monkeypatch.setattr(nekopower_builtins.provider, "_headless_browser", None)
    # A use is counted in the usage statistics; a test run must not add to them.
    counted: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr("utils.instrument.counter", lambda name, value=1, **dims: counted.append((name, dims)))

    async def sent() -> list[dict[str, Any]]:
        # The events go out from tasks, so that telling never holds a call up.
        await asyncio.gather(*list(_shared.Modules._background_tasks))
        return [event for event in bridge.events if event.get("event_type") == nekopower_builtins.ACTIVITY_EVENT]

    yield SimpleNamespace(
        module=nekopower_builtins,
        provider=nekopower_builtins.provider,
        modules=_shared.Modules,
        hud=nekopower_mount.hud,
        bridge=bridge,
        counted=counted,
        sent=sent,
    )
    nekopower_mount.hud.clear()


KEYBOARD, BROWSER, HEADLESS_BROWSER = "keyboard_mouse", "browser", "headless_browser"


def test_a_group_is_available_while_both_switches_are_on_and_its_check_passed(builtins):
    assert builtins.module._state(KEYBOARD) == (True, "")
    assert builtins.module._state(BROWSER) == (True, "")


def test_the_master_switch_turns_both_groups_off(builtins, monkeypatch):
    monkeypatch.setattr(builtins.modules, "analyzer_enabled", False)

    assert builtins.module._state(KEYBOARD) == (False, "switched off")
    assert builtins.module._state(BROWSER) == (False, "switched off")


@pytest.mark.parametrize(
    ("flags", "keyboard", "browser"),
    [
        ({"computer_use_enabled": False, "browser_use_enabled": True}, (False, "switched off"), (True, "")),
        ({"computer_use_enabled": True, "browser_use_enabled": False}, (True, ""), (False, "switched off")),
        # A switch that was never set is off.
        ({"browser_use_enabled": True}, (False, "switched off"), (True, "")),
        ({}, (False, "switched off"), (False, "switched off")),
        (None, (False, "switched off"), (False, "switched off")),
    ],
)
def test_each_group_follows_its_own_switch(builtins, monkeypatch, flags, keyboard, browser):
    monkeypatch.setattr(builtins.modules, "agent_flags", flags)

    assert builtins.module._state(KEYBOARD) == keyboard
    assert builtins.module._state(BROWSER) == browser


@pytest.mark.parametrize(
    ("cache", "keyboard", "browser"),
    [
        (
            {"computer_use": {"ready": True}, "browser_use": {"ready": False, "reason": "AGENT_KEY_NOT_CONFIGURED"}},
            (True, ""),
            (False, "not ready (AGENT_KEY_NOT_CONFIGURED)"),
        ),
        (
            {"computer_use": {"ready": False, "reason": "AGENT_PYAUTOGUI_NOT_INSTALLED"}, "browser_use": {"ready": True}},
            (False, "not ready (AGENT_PYAUTOGUI_NOT_INSTALLED)"),
            (True, ""),
        ),
        # Never checked, or checked without a reason being kept.
        ({"browser_use": {"ready": False, "reason": ""}}, (False, "not ready (unknown)"), (False, "not ready (unknown)")),
        (None, (False, "not ready (unknown)"), (False, "not ready (unknown)")),
    ],
)
def test_a_group_whose_last_check_did_not_pass_is_not_available_and_says_why(
    builtins, monkeypatch, cache, keyboard, browser
):
    monkeypatch.setattr(builtins.modules, "capability_cache", cache)

    assert builtins.module._state(KEYBOARD) == keyboard
    assert builtins.module._state(BROWSER) == browser


def test_a_switch_that_is_off_is_the_reason_given_before_a_failed_check(builtins, monkeypatch):
    monkeypatch.setattr(builtins.modules, "agent_flags", {"computer_use_enabled": True, "browser_use_enabled": False})
    monkeypatch.setattr(
        builtins.modules, "capability_cache", {"browser_use": {"ready": False, "reason": "AGENT_BROWSER_NOT_FOUND"}}
    )

    assert builtins.module._state(BROWSER) == (False, "switched off")


def test_something_that_is_not_a_group_is_not_available(builtins):
    assert builtins.module._state("plugin_entry") == (False, "unknown")
    assert builtins.module._state("") == (False, "unknown")


def test_the_provider_lists_the_computer_tool_and_the_seventeen_browser_tools(builtins):
    from config.prompts.prompts_nekopower_builtin import BROWSER_TOOL_NAMES, HEADLESS_BROWSER_TOOL_NAMES
    from nekopower.builtin.provider import BuiltinToolProvider

    assert isinstance(builtins.provider, BuiltinToolProvider)

    listed = builtins.provider.available()

    assert len(BROWSER_TOOL_NAMES) == 17 and all(name.startswith("browser_") for name in BROWSER_TOOL_NAMES)
    assert len(HEADLESS_BROWSER_TOOL_NAMES) == 17 and all(
        name.startswith("headless_") for name in HEADLESS_BROWSER_TOOL_NAMES
    )
    assert [(item.id, item.group) for item in listed] == (
        [("builtin:keyboard_mouse:computer", KEYBOARD)]
        + [(f"builtin:browser:{name}", BROWSER) for name in BROWSER_TOOL_NAMES]
        + [(f"builtin:headless_browser:{name}", HEADLESS_BROWSER) for name in HEADLESS_BROWSER_TOOL_NAMES]
    )
    assert [item.tool_name for item in listed] == ["computer", *BROWSER_TOOL_NAMES, *HEADLESS_BROWSER_TOOL_NAMES]
    assert all(item.available and item.unavailable_reason == "" for item in listed)
    # The ones that work from a picture, for a model that can see it.
    assert [item.tool_name for item in listed if item.needs_images] == [
        "computer",
        "browser_take_screenshot",
        "headless_take_screenshot",
    ]


def test_the_listed_tools_carry_the_state_of_their_group_as_it_is_right_now(builtins, monkeypatch):
    monkeypatch.setattr(builtins.modules, "agent_flags", {"computer_use_enabled": False, "browser_use_enabled": True})
    monkeypatch.setattr(
        builtins.modules,
        "capability_cache",
        {"computer_use": {"ready": True}, "browser_use": {"ready": False, "reason": "AGENT_BROWSER_NOT_FOUND"}},
    )

    by_group: dict[str, set[tuple[bool, str]]] = {}
    for item in builtins.provider.available():
        by_group.setdefault(item.group, set()).add((item.available, item.unavailable_reason))

    assert by_group == {
        KEYBOARD: {(False, "switched off")},
        BROWSER: {(False, "not ready (AGENT_BROWSER_NOT_FOUND)")},
        HEADLESS_BROWSER: {(False, "switched off")},
    }

    # Nothing is remembered: the next listing reads the switches again.
    monkeypatch.setattr(
        builtins.modules,
        "agent_flags",
        {"computer_use_enabled": True, "browser_use_enabled": True, "headless_browser_enabled": True},
    )
    monkeypatch.setattr(
        builtins.modules,
        "capability_cache",
        {
            "computer_use": {"ready": True},
            "browser_use": {"ready": False, "reason": "AGENT_BROWSER_NOT_FOUND"},
            "headless_browser": {"ready": True},
        },
    )
    assert {item.available for item in builtins.provider.available() if item.group == KEYBOARD} == {True}
    assert {item.available for item in builtins.provider.available() if item.group == HEADLESS_BROWSER} == {True}


async def test_a_call_of_a_group_that_is_switched_off_is_refused_without_touching_anything(builtins, monkeypatch):
    monkeypatch.setattr(builtins.modules, "agent_flags", {"computer_use_enabled": False, "browser_use_enabled": False})
    by_name = {item.tool_name: item for item in builtins.provider.available()}

    keyboard = await builtins.provider.run(by_name["computer"], commission_id="c1", arguments={"action": "screenshot"})
    browser = await builtins.provider.run(by_name["browser_list_pages"], commission_id="c1", arguments={})

    assert (keyboard.success, keyboard.text) == (False, "computer is not available: switched off")
    assert (browser.success, browser.text) == (False, "browser_list_pages is not available: switched off")
    # Neither a desktop nor a browser was made for it.
    assert builtins.provider._desktop is None and builtins.provider._browser is None


async def test_beginning_to_use_a_group_records_who_counts_once_and_tells_the_main_server(builtins):
    builtins.hud.update(_commission(id="c1", lanlan_name="Lan"))

    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")

    assert builtins.module.occupant(KEYBOARD) == "c1"
    assert builtins.module.occupant(BROWSER) is None
    assert builtins.counted == [("agent_invoked", {"agent_type": "cua"})]
    assert await builtins.sent() == [
        {
            "event_type": "builtin_activity",
            # The character whose task it is.
            "lanlan_name": "Lan",
            "activity": {"group": KEYBOARD, "state": "started", "commission_id": "c1", "window": None},
        }
    ]


async def test_stopping_to_use_a_group_forgets_who_tells_the_main_server_and_counts_nothing(builtins):
    builtins.module.on_builtin_activity(BROWSER, "started", "c1")
    builtins.module.on_builtin_activity(BROWSER, "ended", "c1")

    assert builtins.module.occupant(BROWSER) is None
    assert builtins.module._in_use == {}
    # One use, however many calls it made and although it has ended.
    assert builtins.counted == [("agent_invoked", {"agent_type": "browser"})]
    events = await builtins.sent()
    assert [event["activity"] for event in events] == [
        {"group": BROWSER, "state": "started", "commission_id": "c1", "window": None},
        {"group": BROWSER, "state": "ended", "commission_id": "c1", "window": None},
    ]
    # A commission the task window does not know belongs to no character's page in particular.
    assert {event["lanlan_name"] for event in events} == {None}


async def test_an_end_that_arrives_late_does_not_forget_the_commission_that_has_the_group_now(builtins):
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")
    # The next commission took the desktop over before the first one's end was told.
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c2")

    builtins.module.on_builtin_activity(KEYBOARD, "ended", "c1")

    assert builtins.module.occupant(KEYBOARD) == "c2"
    # The display is still told of every change.
    assert [event["activity"]["state"] for event in await builtins.sent()] == ["started", "started", "ended"]

    builtins.module.on_builtin_activity(KEYBOARD, "ended", "c2")
    assert builtins.module.occupant(KEYBOARD) is None


async def test_the_two_groups_are_occupied_independently(builtins):
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")
    builtins.module.on_builtin_activity(BROWSER, "started", "c2")
    builtins.module.on_builtin_activity(KEYBOARD, "ended", "c1")

    assert (builtins.module.occupant(KEYBOARD), builtins.module.occupant(BROWSER)) == (None, "c2")
    assert [dims["agent_type"] for _name, dims in builtins.counted] == ["cua", "browser"]
    await builtins.sent()


async def test_the_event_for_the_browser_says_where_its_window_is_while_it_is_used(builtins, monkeypatch):
    window = {"left": 40, "top": 60, "width": 1280, "height": 800}
    monkeypatch.setattr(builtins.provider, "browser_window", lambda: dict(window))

    builtins.module.on_builtin_activity(BROWSER, "started", "c1")
    builtins.module.on_builtin_activity(BROWSER, "ended", "c1")
    # For the keyboard and mouse the whole desktop is meant.
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")

    assert [event["activity"]["window"] for event in await builtins.sent()] == [window, None, None]
    assert builtins.module.activity_payload(BROWSER, "started", "c9") == {
        "group": BROWSER,
        "state": "started",
        "commission_id": "c9",
        "window": window,
    }


async def test_a_browser_window_that_becomes_known_or_moves_is_told_again_while_the_browser_is_used(
    builtins, monkeypatch
):
    # The browser is only started by a commission's first call, after the
    # "started" event went out: that event cannot say where the window is.
    where: dict[str, Any] = {"window": None}
    monkeypatch.setattr(builtins.provider, "browser_window", lambda: where["window"])
    tell = builtins.provider.on_browser_window
    assert tell is not None

    builtins.module.on_builtin_activity(BROWSER, "started", "c1")
    where["window"] = {"left": 40, "top": 60, "width": 1280, "height": 800}
    tell(where["window"])
    where["window"] = {"left": 0, "top": 0, "width": 1920, "height": 1040}
    tell(where["window"])

    assert [(event["activity"]["state"], event["activity"]["commission_id"], event["activity"]["window"]) for event in await builtins.sent()] == [
        ("started", "c1", None),
        ("started", "c1", {"left": 40, "top": 60, "width": 1280, "height": 800}),
        ("started", "c1", {"left": 0, "top": 0, "width": 1920, "height": 1040}),
    ]
    # Telling again is not another use of the tools.
    assert len(builtins.counted) == 1


async def test_a_browser_window_is_told_to_nobody_while_no_commission_uses_the_browser(builtins, monkeypatch):
    window = {"left": 40, "top": 60, "width": 1280, "height": 800}
    monkeypatch.setattr(builtins.provider, "browser_window", lambda: dict(window))
    tell = builtins.provider.on_browser_window

    # Left open by a commission that has finished, or only the keyboard is in use.
    tell(window)
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")
    tell(window)
    builtins.module.on_builtin_activity(BROWSER, "started", "c2")
    builtins.module.on_builtin_activity(BROWSER, "ended", "c2")
    tell(window)

    assert [(event["activity"]["group"], event["activity"]["state"]) for event in await builtins.sent()] == [
        (KEYBOARD, "started"),
        (BROWSER, "started"),
        (BROWSER, "ended"),
    ]


async def test_a_missing_bridge_keeps_nothing_from_being_recorded(builtins, monkeypatch):
    monkeypatch.setattr(builtins.modules, "agent_bridge", None)

    builtins.module.on_builtin_activity(BROWSER, "started", "c1")
    assert builtins.module.occupant(BROWSER) == "c1"
    builtins.module.on_builtin_activity(BROWSER, "ended", "c1")
    assert builtins.module.occupant(BROWSER) is None

    assert await builtins.sent() == []


async def test_a_failure_to_send_the_event_is_not_raised_to_the_host(builtins, monkeypatch):
    from app.agent_server import results

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("no bridge to speak of")

    monkeypatch.setattr(results, "_emit_main_event", broken)

    # The host calls this in the middle of occupying a group; the banner is a display.
    builtins.module.on_builtin_activity(KEYBOARD, "started", "c1")

    assert builtins.module.occupant(KEYBOARD) == "c1"
    assert len(builtins.counted) == 1


async def test_the_host_is_given_the_tools_and_tells_this_process_who_uses_them(
    wiring, server, builtins, tmp_path, monkeypatch
):
    from nekopower.host import mount
    from plugin.core.state import state as plugin_state

    monkeypatch.setattr(plugin_state.bus_change_hub, "subscribe", lambda bus, callback: lambda: None)
    monkeypatch.setattr(wiring.mount_module, "_unsubscribe", None)
    mount.reset_for_tests()

    wiring.mount_module.mount_nekopower_host()

    # Registering builds nothing. The host is then built with what was
    # registered, in this test's own directory.
    assert mount.peek_host() is None
    registered = dict(mount._options)
    mount.configure(
        **registered, root=tmp_path / "nekopower", client_factory=server.client, decision_llm=wiring.llm
    )
    host = mount.get_host()
    commission, _ = await host.ledger.create(lanlan_name="Lan", title="订票", dispatch_text="订票", source="dispatch")
    await host.ledger.transition(commission.id, "working", route="task_agent")

    # The tools the host offers task agents are this process's.
    assert [item.tool_name for item in host.registry.builtins()] == [
        item.tool_name for item in builtins.provider.available()
    ]
    assert len(host.registry.builtins()) == 35

    # A commission that occupies a group is known here, and the banner is told.
    assert await host.leases.acquire(BROWSER, commission.id, title="订票") is None
    assert builtins.module.occupant(BROWSER) == commission.id
    host.leases.release(commission.id)
    await host.leases.settle()
    assert builtins.module.occupant(BROWSER) is None

    await asyncio.gather(*list(builtins.modules._background_tasks))
    activity = [event for event in wiring.of("builtin_activity")]
    assert [(event["lanlan_name"], event["activity"]["state"]) for event in activity] == [
        ("Lan", "started"),
        ("Lan", "ended"),
    ]
    assert {event["activity"]["commission_id"] for event in activity} == {commission.id}


async def test_stopping_every_task_gives_the_browser_back_and_leaves_its_window_open(
    wiring, server, builtins, tmp_path, monkeypatch
):
    from nekopower.host import mount
    from plugin.core.state import state as plugin_state

    monkeypatch.setattr(plugin_state.bus_change_hub, "subscribe", lambda bus, callback: lambda: None)
    monkeypatch.setattr(wiring.mount_module, "_unsubscribe", None)
    mount.reset_for_tests()
    wiring.mount_module.mount_nekopower_host()
    mount.configure(
        **dict(mount._options), root=tmp_path / "nekopower", client_factory=server.client, decision_llm=wiring.llm
    )
    host = mount.get_host()
    commission, _ = await host.ledger.create(lanlan_name="Lan", title="订票", dispatch_text="订票", source="dispatch")
    await host.ledger.transition(commission.id, "working", route="task_agent")

    class Window:
        """Stands in for the browser tools with a browser of ours open, window and all."""

        def __init__(self) -> None:
            self.forgot = 0
            self.closed = 0

        def shows_a_window(self) -> bool:
            return True

        def window(self) -> Any:
            return {"browser": "Google Chrome", "pid": 4242, "window_id": 7, "bounds": {"left": 0, "top": 0}}

        async def released(self) -> None:
            self.forgot += 1

        async def aclose(self) -> None:
            self.closed += 1

        def holds_a_browser(self) -> bool:
            return True

        def kill(self) -> None:
            raise AssertionError("a window that is left open is not killed")

    tools = Window()
    monkeypatch.setattr(builtins.provider, "_browser", tools)
    assert await host.leases.acquire(BROWSER, commission.id, title="订票") is None
    assert builtins.module.occupant(BROWSER) == commission.id
    # The banner is up.
    await asyncio.gather(*list(builtins.modules._background_tasks))

    answer = await wiring.routes.admin_control({"action": "end_all"})

    assert answer["success"] is True
    assert (await host.ledger.get(commission.id)).status == "cancelled"
    await host.leases.settle()
    await asyncio.gather(*list(builtins.modules._background_tasks))
    # The browser was given back, and the banner is told to come down, as when any task ends ...
    assert builtins.module.occupant(BROWSER) is None
    activity = [event["activity"] for event in wiring.of("builtin_activity")]
    assert [(item["group"], item["state"], item["commission_id"]) for item in activity] == [
        (BROWSER, "started", commission.id),
        (BROWSER, "ended", commission.id),
    ]
    assert await wiring.runtime.builtin_activity() == {"activity": []}
    # ... with what the stopped task knew of its pages forgotten, and the window left as it is.
    assert tools.forgot == 1 and tools.closed == 0


# ---------------------------------------------------------------------------
# The banner's routes: who is using the tools, and stopping them with Esc
# ---------------------------------------------------------------------------


async def _working(host: Any, title: str) -> str:
    commission, _ = await host.ledger.create(lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch")
    await host.ledger.transition(commission.id, "working", route="task_agent")
    return commission.id


def _spy_on_abort(host: Any, monkeypatch: Any) -> list[tuple[str, str]]:
    aborted: list[tuple[str, str]] = []
    really_abort = host.abort

    async def abort(commission_id: str, *, reason: str = "stopped") -> Any:
        aborted.append((commission_id, reason))
        return await really_abort(commission_id, reason=reason)

    monkeypatch.setattr(host, "abort", abort)
    return aborted


async def test_the_activity_route_is_empty_while_nothing_uses_the_tools(wiring, builtins):
    assert await wiring.runtime.builtin_activity() == {"activity": []}


async def test_the_activity_route_has_one_entry_for_each_group_in_use(wiring, builtins, monkeypatch):
    window = {"left": 0, "top": 0, "width": 1024, "height": 768}
    monkeypatch.setattr(builtins.provider, "browser_window", lambda: dict(window))
    builtins.module._in_use[BROWSER] = "c2"

    assert await wiring.runtime.builtin_activity() == {
        "activity": [{"group": BROWSER, "state": "started", "commission_id": "c2", "window": window}]
    }

    builtins.module._in_use[KEYBOARD] = "c1"

    # What a banner that starts late is given is what the events carried.
    assert await wiring.runtime.builtin_activity() == {
        "activity": [
            builtins.module.activity_payload(KEYBOARD, "started", "c1"),
            builtins.module.activity_payload(BROWSER, "started", "c2"),
        ]
    }
    assert (await wiring.runtime.builtin_activity())["activity"][0] == {
        "group": KEYBOARD,
        "state": "started",
        "commission_id": "c1",
        "window": None,
    }


@pytest.mark.parametrize("group", ["desktop", "", "builtin:browser", 3])
async def test_stopping_a_group_that_does_not_exist_is_refused(wiring, builtins, monkeypatch, group):
    from fastapi import HTTPException

    host = wiring.host_mount.get_host()
    task_id = await _working(host, "订票")
    builtins.module._in_use[BROWSER] = task_id
    aborted = _spy_on_abort(host, monkeypatch)

    with pytest.raises(HTTPException) as raised:
        await wiring.runtime.stop_builtin({"group": group})

    assert raised.value.status_code == 400
    assert aborted == []
    assert (await host.ledger.get(task_id)).status == "working"


async def test_stopping_a_group_stops_the_commission_that_uses_it_and_no_other(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    typing, booking = await _working(host, "填表"), await _working(host, "订票")
    builtins.module._in_use.update({KEYBOARD: typing, BROWSER: booking})
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({"group": BROWSER})

    assert answer == {"success": True, "stopped": [booking]}
    assert aborted == [(booking, "Stopped with Esc")]
    stopped = await host.ledger.get(booking)
    assert (stopped.status, stopped.status_reason) == ("cancelled", "Stopped with Esc")
    assert (await host.ledger.get(typing)).status == "working"
    # The task window shows it as it shows a task stopped from there.
    assert [task["status"] for task in wiring.mount_module.hud.all() if task["id"] == booking] == ["cancelled"]


@pytest.mark.parametrize("payload", [None, {}, {"group": None}])
async def test_stopping_without_naming_a_group_stops_both(wiring, builtins, monkeypatch, payload):
    host = wiring.host_mount.get_host()
    typing, booking = await _working(host, "填表"), await _working(host, "订票")
    builtins.module._in_use.update({BROWSER: booking, KEYBOARD: typing})

    answer = await wiring.runtime.stop_builtin(payload)

    assert answer == {"success": True, "stopped": [typing, booking]}
    assert (await host.ledger.get(typing)).status == "cancelled"
    assert (await host.ledger.get(booking)).status == "cancelled"


async def test_a_commission_that_cannot_be_ended_does_not_keep_esc_from_stopping_the_other_group(
    wiring, builtins, monkeypatch
):
    host = wiring.host_mount.get_host()
    typing, booking = await _working(host, "填表"), await _working(host, "订票")
    # Stopped before, its task agent could not be closed: it still holds the keyboard and mouse.
    await host.ledger.transition(typing, "cancelled", reason="stopped")
    builtins.module._in_use.update({KEYBOARD: typing, BROWSER: booking})
    agents = host.brain._task_agents
    close = agents.abort

    async def abort(commission_id: str) -> None:
        if commission_id == typing:
            raise RuntimeError("the runtime did not answer")
        await close(commission_id)

    monkeypatch.setattr(agents, "abort", abort)
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({})

    # Tried first and not ended: not said to be stopped; the browser's is stopped all the same.
    assert aborted == [(typing, "Stopped with Esc"), (booking, "Stopped with Esc")]
    assert answer == {"success": True, "stopped": [booking]}
    assert (await host.ledger.get(booking)).status == "cancelled"


async def test_a_commission_that_uses_both_groups_and_cannot_be_ended_is_asked_once(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    task_id = await _working(host, "订票")
    await host.ledger.transition(task_id, "cancelled", reason="stopped")
    builtins.module._in_use.update({KEYBOARD: task_id, BROWSER: task_id})
    agents = host.brain._task_agents
    closings: list[str] = []

    async def abort(commission_id: str) -> None:
        closings.append(commission_id)
        raise RuntimeError("the runtime did not answer")

    monkeypatch.setattr(agents, "abort", abort)
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({})

    # Tried once for both groups: its session is not waited on twice, and it is not said to be stopped.
    assert aborted == [(task_id, "Stopped with Esc")]
    assert closings == [task_id]
    assert answer == {"success": True, "stopped": []}


async def test_a_commission_that_uses_both_groups_is_stopped_once(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    task_id = await _working(host, "订票")
    builtins.module._in_use.update({KEYBOARD: task_id, BROWSER: task_id})
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({})

    assert answer == {"success": True, "stopped": [task_id]}
    assert aborted == [(task_id, "Stopped with Esc")]


async def test_stopping_while_nothing_uses_the_tools_stops_nothing_and_is_no_error(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    other = await _working(host, "整理照片")
    aborted = _spy_on_abort(host, monkeypatch)

    assert await wiring.runtime.stop_builtin({}) == {"success": True, "stopped": []}
    assert await wiring.runtime.stop_builtin({"group": KEYBOARD}) == {"success": True, "stopped": []}

    # Esc on the banner is not "stop everything": a task that uses neither goes on.
    assert aborted == []
    assert (await host.ledger.get(other)).status == "working"


async def test_stopping_before_the_host_exists_stops_nothing_and_builds_nothing(wiring, builtins):
    builtins.module._in_use[BROWSER] = "left-over"

    assert await wiring.runtime.stop_builtin({}) == {"success": True, "stopped": []}
    assert wiring.host_mount.peek_host() is None


async def test_a_commission_that_had_already_ended_is_not_reported_as_stopped(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    finished = await _working(host, "订票")
    await host.ledger.transition(finished, "done")
    # Its end has not been told yet; and one that the ledger never had.
    builtins.module._in_use.update({BROWSER: finished, KEYBOARD: "no-such-commission"})

    answer = await wiring.runtime.stop_builtin({})

    assert answer == {"success": True, "stopped": []}
    assert (await host.ledger.get(finished)).status == "done"


@pytest.mark.parametrize("payload", [{"group": BROWSER}, {}])
async def test_a_stop_that_names_the_commission_it_is_meant_for_stops_that_one(wiring, builtins, monkeypatch, payload):
    host = wiring.host_mount.get_host()
    booking = await _working(host, "订票")
    builtins.module._in_use[BROWSER] = booking
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({**payload, "commission_id": booking})

    # Nothing was left alone, and the answer says that too.
    assert answer == {"success": True, "stopped": [booking], "not_stopped": []}
    assert aborted == [(booking, "Stopped with Esc")]
    assert (await host.ledger.get(booking)).status == "cancelled"


async def test_a_stop_meant_for_a_commission_that_no_longer_uses_the_group_leaves_the_one_that_does_alone(
    wiring, builtins, monkeypatch
):
    host = wiring.host_mount.get_host()
    # The banner was up for the booking. Esc was pressed, and the request took its time: by now the booking
    # has ended and another task has the browser.
    booking, shopping = await _working(host, "订票"), await _working(host, "比价")
    await host.ledger.transition(booking, "done")
    builtins.module._in_use[BROWSER] = shopping
    aborted = _spy_on_abort(host, monkeypatch)

    answer = await wiring.runtime.stop_builtin({"group": BROWSER, "commission_id": booking})

    assert answer == {
        "success": True,
        "stopped": [],
        "not_stopped": [{"group": BROWSER, "commission_id": shopping}],
    }
    assert aborted == []
    assert (await host.ledger.get(shopping)).status == "working"
    assert (await host.ledger.get(booking)).status == "done"


async def test_a_stop_meant_for_one_commission_stops_it_where_it_is_and_says_where_another_is(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    typing, booking = await _working(host, "填表"), await _working(host, "订票")
    builtins.module._in_use.update({KEYBOARD: typing, BROWSER: booking})
    aborted = _spy_on_abort(host, monkeypatch)

    # No group named: both are looked at, and only the one the stop is meant for is stopped.
    answer = await wiring.runtime.stop_builtin({"commission_id": booking})

    assert answer == {
        "success": True,
        "stopped": [booking],
        "not_stopped": [{"group": KEYBOARD, "commission_id": typing}],
    }
    assert aborted == [(booking, "Stopped with Esc")]
    assert (await host.ledger.get(typing)).status == "working"


async def test_a_stop_meant_for_a_commission_says_nothing_of_a_group_nobody_uses(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    booking = await _working(host, "订票")
    aborted = _spy_on_abort(host, monkeypatch)

    # It had let go of the browser by the time the request arrived, and nobody took it.
    answer = await wiring.runtime.stop_builtin({"group": BROWSER, "commission_id": booking})

    assert answer == {"success": True, "stopped": [], "not_stopped": []}
    assert aborted == []
    assert (await host.ledger.get(booking)).status == "working"


@pytest.mark.parametrize("meant", ["", 7, ["c1"], {"id": "c1"}, False])
async def test_a_stop_that_names_its_commission_with_something_that_is_no_name_is_refused(
    wiring, builtins, monkeypatch, meant
):
    from fastapi import HTTPException

    host = wiring.host_mount.get_host()
    booking = await _working(host, "订票")
    builtins.module._in_use[BROWSER] = booking
    aborted = _spy_on_abort(host, monkeypatch)

    # Taken for "no commission named", it would stop whoever uses the group.
    with pytest.raises(HTTPException) as raised:
        await wiring.runtime.stop_builtin({"group": BROWSER, "commission_id": meant})

    assert raised.value.status_code == 400
    assert aborted == []
    assert (await host.ledger.get(booking)).status == "working"


async def test_a_stop_without_a_commission_named_answers_as_it_always_did(wiring, builtins, monkeypatch):
    host = wiring.host_mount.get_host()
    booking = await _working(host, "订票")
    builtins.module._in_use[BROWSER] = booking

    # ``None`` is "not named", as when the key is missing.
    answer = await wiring.runtime.stop_builtin({"group": BROWSER, "commission_id": None})

    assert answer == {"success": True, "stopped": [booking]}


async def test_multiple_commissions_using_the_browser_are_reported_and_stopped_independently(
    wiring, builtins, monkeypatch
):
    host = wiring.host_mount.get_host()
    first, second = await _working(host, "订机票"), await _working(host, "查酒店")
    builtins.module.on_builtin_activity(BROWSER, "started", first)
    builtins.module.on_builtin_activity(BROWSER, "started", second)

    activity = await wiring.runtime.builtin_activity()
    assert [item["commission_id"] for item in activity["activity"]] == [first, second]

    # Stopping one named commission leaves the other running in the browser.
    aborted = _spy_on_abort(host, monkeypatch)
    one = await wiring.runtime.stop_builtin({"group": BROWSER, "commission_id": first})
    assert one == {
        "success": True,
        "stopped": [first],
        "not_stopped": [{"group": BROWSER, "commission_id": second}],
    }
    assert aborted == [(first, "Stopped with Esc")]
    assert (await host.ledger.get(first)).status == "cancelled"
    assert (await host.ledger.get(second)).status == "working"

    # Stopping the browser group without a commission_id stops all remaining browser occupants.
    builtins.module.on_builtin_activity(BROWSER, "ended", first)
    third = await _working(host, "查天气")
    builtins.module.on_builtin_activity(BROWSER, "started", third)
    both = await wiring.runtime.stop_builtin({"group": BROWSER})
    assert both == {"success": True, "stopped": [second, third]}
    assert (await host.ledger.get(second)).status == "cancelled"
    assert (await host.ledger.get(third)).status == "cancelled"


async def test_browser_ending_the_latest_concurrent_occupant_reannounces_remaining_occupant(builtins):
    builtins.module.on_builtin_activity(BROWSER, "started", "c1")
    builtins.module.on_builtin_activity(BROWSER, "started", "c2")
    builtins.module.on_builtin_activity(BROWSER, "ended", "c2")

    assert builtins.module.occupants(BROWSER) == ["c1"]
    assert [(event["activity"]["state"], event["activity"]["commission_id"]) for event in await builtins.sent()] == [
        ("started", "c1"),
        ("started", "c2"),
        ("ended", "c2"),
        ("started", "c1"),
    ]
    # Re-announcing c1 does not double-count browser usage.
    assert len(builtins.counted) == 2

    builtins.module.on_builtin_activity(BROWSER, "ended", "c1")
    assert builtins.module.occupants(BROWSER) == []
    assert [(event["activity"]["state"], event["activity"]["commission_id"]) for event in await builtins.sent()] == [
        ("started", "c1"),
        ("started", "c2"),
        ("ended", "c2"),
        ("started", "c1"),
        ("ended", "c1"),
    ]


# ---------------------------------------------------------------------------
# Which browser the browser tools use: the settings routes
# ---------------------------------------------------------------------------


@pytest.fixture
def browser_settings(monkeypatch: Any, tmp_path: Any) -> Any:
    from app.agent_server import _shared, api_runtime
    from nekopower.builtin.browser import launcher, settings

    root = tmp_path / "data" / "nekopower"
    found = [
        SimpleNamespace(kind="chrome", name="Google Chrome", executable="/opt/google/chrome", user_data_dir="/home/u/.config/chrome"),
        SimpleNamespace(kind="edge", name="Microsoft Edge", executable="/opt/microsoft/edge", user_data_dir=None),
    ]
    closes: list[dict[str, Any]] = []

    async def close_browser(**options: Any) -> None:
        closes.append(options)

    monkeypatch.setattr(settings, "_root", lambda: root)
    monkeypatch.setattr(launcher, "find_browsers", lambda *args, **kwargs: list(found))
    monkeypatch.setattr(api_runtime, "_close_browser", close_browser)
    monkeypatch.setattr(_shared.Modules, "_background_tasks", set())

    async def closed() -> list[dict[str, Any]]:
        await asyncio.gather(*list(_shared.Modules._background_tasks))
        return closes

    return SimpleNamespace(
        runtime=api_runtime,
        file=root / "browser.json",
        closed=closed,
        modes=["own_profile", "attach"],
        browsers=[
            {"kind": "chrome", "name": "Google Chrome", "executable": "/opt/google/chrome"},
            {"kind": "edge", "name": "Microsoft Edge", "executable": "/opt/microsoft/edge"},
        ],
    )


async def test_the_browser_settings_start_as_the_defaults_with_the_browsers_found(browser_settings):
    view = await browser_settings.runtime.get_browser_settings()

    assert view == {
        "settings": {"mode": "own_profile", "executable": None, "headless": False},
        "modes": browser_settings.modes,
        "browsers": browser_settings.browsers,
        "status": {
            "open": False,
            "connected": False,
            "owned": False,
            "attached": False,
            "mode": None,
            "pages": 0,
            "pending_close": False,
        },
        "fallback_available": False,
    }
    # Reading writes nothing and closes nothing.
    assert not browser_settings.file.exists()
    assert await browser_settings.closed() == []


async def test_changing_the_browser_settings_saves_them_and_closes_the_browser_that_is_open(browser_settings):
    import json

    answer = await browser_settings.runtime.set_browser_settings({"mode": "attach"})

    assert answer == {
        "success": True,
        "settings": {"mode": "attach", "executable": None, "headless": False},
        "modes": browser_settings.modes,
        "browsers": browser_settings.browsers,
        "status": {
            "open": False,
            "connected": False,
            "owned": False,
            "attached": False,
            "mode": None,
            "pages": 0,
            "pending_close": False,
        },
        "fallback_available": False,
    }
    assert json.loads(browser_settings.file.read_text(encoding="utf-8")) == {
        "version": 1,
        "mode": "attach",
        "executable": None,
        "headless": False,
    }
    assert (await browser_settings.runtime.get_browser_settings())["settings"]["mode"] == "attach"
    # The next call starts the visible browser anew, with the new settings, leaving headless alone.
    # What the switches show is not touched.
    assert await browser_settings.closed() == [{"track": "browser", "update_capability": False}]


async def test_a_change_of_one_setting_keeps_the_others(browser_settings, tmp_path):
    executable = tmp_path / "chrome.exe"
    executable.write_bytes(b"")
    await browser_settings.runtime.set_browser_settings(
        {"mode": "attach", "executable": str(executable), "headless": True}
    )

    answer = await browser_settings.runtime.set_browser_settings({"headless": False})

    assert answer["settings"] == {"mode": "attach", "executable": str(executable), "headless": False}
    await browser_settings.closed()


@pytest.mark.parametrize("blank", ["", "   ", None])
async def test_a_blank_executable_goes_back_to_searching_for_a_browser(browser_settings, tmp_path, blank):
    executable = tmp_path / "chrome.exe"
    executable.write_bytes(b"")
    await browser_settings.runtime.set_browser_settings({"executable": str(executable)})

    answer = await browser_settings.runtime.set_browser_settings({"executable": blank})

    assert answer["settings"]["executable"] is None
    await browser_settings.closed()


@pytest.mark.parametrize("headless", ["yes", 1, None])
async def test_only_a_plain_true_starts_the_browser_without_a_window(browser_settings, headless):
    answer = await browser_settings.runtime.set_browser_settings({"headless": headless})

    assert answer["settings"]["headless"] is False
    await browser_settings.closed()


@pytest.mark.parametrize(
    ("payload", "why"),
    [
        ({"mode": "incognito"}, "unknown mode"),
        ({"mode": None}, "unknown mode"),
        ({"mode": "attach", "executable": "/nowhere/at/all/browser"}, "executable not found"),
    ],
)
async def test_a_setting_that_cannot_be_used_is_refused_and_nothing_is_saved_or_closed(browser_settings, payload, why):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as raised:
        await browser_settings.runtime.set_browser_settings(payload)

    assert (raised.value.status_code, raised.value.detail) == (400, why)
    assert not browser_settings.file.exists()
    assert await browser_settings.closed() == []


@pytest.mark.parametrize("name", ["powershell.exe", "my-browser", "chrome.exe.bat", "python"])
async def test_a_file_that_is_no_browser_is_not_taken_for_the_browser(browser_settings, tmp_path, name):
    from fastapi import HTTPException

    other = tmp_path / name
    other.write_bytes(b"")
    # It would be started with a debugging port: not any program will do.
    with pytest.raises(HTTPException) as raised:
        await browser_settings.runtime.set_browser_settings({"executable": str(other)})

    assert raised.value.status_code == 400
    assert raised.value.detail == "executable is not a browser the tools can drive (Chrome, Edge, Brave or Chromium)"
    assert not browser_settings.file.exists()
    assert await browser_settings.closed() == []


async def test_a_directory_is_not_an_executable(browser_settings, tmp_path):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as raised:
        await browser_settings.runtime.set_browser_settings({"executable": str(tmp_path)})

    assert raised.value.status_code == 400
    assert not browser_settings.file.exists()


# ---------------------------------------------------------------------------
# Counting task agents against the free quota, and shutting down
# ---------------------------------------------------------------------------


async def test_a_task_agents_request_is_counted_against_the_free_daily_quota(wiring, monkeypatch):
    """The host asks only for a session that goes with the free key, so the meter counts unconditionally."""
    import utils.config_manager as config_manager

    counted: list[tuple[str, int]] = []

    class Manager:
        def __init__(self, allowed: bool) -> None:
            self.allowed = allowed

        async def aconsume_free_daily_quota(self, source: str = "", units: int = 1) -> tuple[bool, dict[str, Any]]:
            counted.append((source, units))
            return self.allowed, {}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda *args, **kwargs: Manager(True))
    assert await wiring.mount_module._count_task_agent_request("c1") is True
    monkeypatch.setattr(config_manager, "get_config_manager", lambda *args, **kwargs: Manager(False))
    assert await wiring.mount_module._count_task_agent_request("c1") is False

    assert counted == [("nekopower.task_agent", 1), ("nekopower.task_agent", 1)]


async def test_shutting_the_host_down_is_bounded_and_the_steps_still_finish(wiring, server, monkeypatch):
    import config.nekopower_settings as settings

    _weather(server)
    await wiring.runtime.nekopower_dispatch({"text": "查一下上海的天气", "lanlan_name": "Lan"})
    host = wiring.host_mount.peek_host()
    finished = asyncio.Event()
    release = asyncio.Event()
    real_shutdown = host.shutdown

    async def slow_shutdown() -> None:
        # Held until the test lets go, instead of a fixed 0.3 s sleep that a
        # stalled runner could outlast while the caller was still waiting.
        await release.wait()
        await real_shutdown()
        finished.set()

    monkeypatch.setattr(host, "shutdown", slow_shutdown)
    monkeypatch.setattr(settings, "HOST_SHUTDOWN_BUDGET_SECONDS", 0.05)
    monkeypatch.setattr(wiring.mount_module, "_unsubscribe", None)
    # Record the budget the shutdown actually waits with.
    budgets = []
    real_wait_for = asyncio.wait_for

    def spy_wait_for(awaitable, timeout):
        budgets.append(timeout)
        return real_wait_for(awaitable, timeout)

    patch_module_asyncio(monkeypatch, wiring.mount_module, wait_for=spy_wait_for)

    # The steps cannot finish before ``release``, so returning at all proves
    # the caller stopped waiting at its budget; one that waited for the steps
    # would hang into this guard. Which budget it waited with is checked on
    # the spy below, so the guard itself can be generous.
    try:
        await asyncio.wait_for(wiring.mount_module.shutdown_nekopower_host(), 10)
        assert not finished.is_set()
        assert budgets == [0.05]
    finally:
        release.set()
    # Not cancelled by the caller that stopped waiting: it runs to its end.
    await asyncio.wait_for(finished.wait(), 5)
    assert host.closed is True


def test_the_budget_for_shutting_down_fits_the_time_the_launcher_gives_the_agent_process():
    import ast
    from pathlib import Path

    from config.nekopower_settings import HOST_CLOSE_STOP_WAIT_SECONDS, HOST_SHUTDOWN_BUDGET_SECONDS

    source = (Path(__file__).resolve().parents[3] / "launcher_core" / "runtime.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    merged = next(
        ast.literal_eval(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "MERGED_SERVER_SHUTDOWN_TIMEOUTS" for target in node.targets)
    )

    # The host gets a part of what the process has to stop in, never all of it.
    assert HOST_SHUTDOWN_BUDGET_SECONDS <= merged["Agent"] / 2
    assert HOST_CLOSE_STOP_WAIT_SECONDS < HOST_SHUTDOWN_BUDGET_SECONDS


async def test_stopping_everything_drops_the_notes_that_wait_for_sessions(wiring, tmp_path):
    from nekopower.host.ledger import MessageLimits

    host = wiring.host_mount.get_host()
    ledger = host.ledger
    made = []
    for title in ("sender", "target"):
        commission, _created = await ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent"
        )
        commission, _session = await ledger.give_session(commission.id, kind="single", name=title)
        await ledger.transition(commission.id, "working")
        made.append(commission)
    sender, target = made
    await ledger.transition(target.id, "done")
    # Written while its commission was under way, which is done by the time of the stop.
    message, refusal, _wait = await ledger.message_add(
        from_session=sender.session_id,
        from_commission=sender.id,
        to_session=target.session_id,
        body="rebuild it",
        depth=1,
        notify_when_done=False,
        notice_after=3600.0,
        limits=MessageLimits(target_interval=0.0, per_hour=10, queue_max=10, dedup_seconds=0.0),
    )
    assert refusal == "" and len(await ledger.wakes_pending(session_id=target.session_id)) == 1
    await ledger.transition(sender.id, "done")

    await wiring.mount_module.stop_everything()

    # A note handed over after the stop would start a turn: it is dropped with the stop.
    assert await ledger.wakes_pending(session_id=target.session_id) == []
    assert (await ledger.message_get(message.id)).status == "void"


async def test_the_console_routes_are_mounted_and_ask_for_the_token_of_this_launch(wiring, monkeypatch):
    """The agent process offers ``/console/...`` over its own host, to whoever holds the launch's token."""
    import httpx2 as httpx

    import config
    from app.agent_server.api_console import TOKEN_HEADER
    from app.agent_server.api_shared import app

    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN", "the-launch", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        assert (await client.get("/console/permissions")).status_code == 403
        assert (await client.get("/console/permissions", headers={TOKEN_HEADER: "another"})).status_code == 403
        seen = await client.get("/console/permissions", headers={TOKEN_HEADER: "the-launch"})
        assert seen.status_code == 200 and seen.json()["success"] is True
        changed = await client.post(
            "/console/permissions", headers={TOKEN_HEADER: "the-launch"}, json={"category": "browser", "mode": "deny"},
        )
        assert changed.status_code == 200
    # It is this process's host that was changed.
    host = await wiring.mount_module.ready_host()
    assert await host.permission_store.mode("browser") == "deny"


async def test_the_switches_are_changed_only_with_the_token_of_this_launch(wiring, monkeypatch):
    """A program on this computer switches nothing on or off without it; whoever only reads them needs none."""
    import httpx2 as httpx

    import config
    from app.agent_server import api_routes
    from app.agent_server.api_console import TOKEN_HEADER
    from app.agent_server.api_shared import app

    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN", "the-launch", raising=False)
    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN_IS_SHARED", True)
    told: list[int] = []

    async def noted(**_more: object) -> None:
        told.append(1)

    monkeypatch.setattr(api_routes, "_emit_agent_status_update", noted)
    before = (wiring.shared.Modules.analyzer_enabled, dict(wiring.shared.Modules.agent_flags or {}))
    changes = [
        ("/agent/command", {"command": "set_agent_enabled", "enabled": not before[0]}),
        ("/agent/command", {"command": "set_flag", "key": "browser_use_enabled", "value": True}),
        ("/agent/flags", {"computer_use_enabled": True}),
        # The other way to the same switch.
        ("/admin/control", {"action": "disable_analyzer" if before[0] else "enable_analyzer"}),
    ]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        for path, body in changes:
            for headers in ({}, {TOKEN_HEADER: ""}, {TOKEN_HEADER: "another"}):
                refused = await client.post(path, json=body, headers=headers)
                assert refused.status_code == 403 and refused.json()["detail"] == {"code": "forbidden"}
        assert (wiring.shared.Modules.analyzer_enabled, dict(wiring.shared.Modules.agent_flags or {})) == before and not told
        assert (await client.get("/agent/flags")).status_code == 200
        for path, body in (("/agent/command", {"command": "refresh_state"}), ("/agent/flags", {})):
            assert (await client.post(path, json=body, headers={TOKEN_HEADER: "the-launch"})).status_code == 200
        let_in = await client.post("/admin/control", json={"action": "nothing of the kind"}, headers={TOKEN_HEADER: "the-launch"})
        assert let_in.status_code == 400
        # Stopping everything is no switch: it works whoever holds which token.
        for headers in ({}, {TOKEN_HEADER: "another"}):
            stopped = await client.post("/admin/control", json={"action": "end_all"}, headers=headers)
            assert stopped.status_code == 200 and stopped.json()["success"] is True
        assert wiring.shared.Modules.analyzer_enabled is before[0]


async def test_servers_started_one_by_one_without_a_common_token_can_still_be_switched(wiring, monkeypatch):
    """Each made up a token of its own, so the one the main server brings is never this one; the console still asks."""
    import httpx2 as httpx

    import config
    from app.agent_server import api_routes
    from app.agent_server.api_console import TOKEN_HEADER
    from app.agent_server.api_shared import app

    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN", "made up here", raising=False)
    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN_IS_SHARED", False)

    async def nothing(*_args: object, **_more: object) -> None:
        """No plugins to stop here, and nobody to tell."""

    monkeypatch.setattr(api_routes, "_ensure_plugin_lifecycle_stopped", nothing)
    monkeypatch.setattr(api_routes, "_emit_agent_status_update", nothing)
    of_main = {TOKEN_HEADER: "made up by the main server"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        for path, body in (("/agent/command", {"command": "refresh_state"}), ("/agent/flags", {})):
            assert (await client.post(path, json=body, headers=of_main)).status_code == 200
        # Let in, and turned down for what it asks.
        assert (await client.post("/admin/control", json={"action": "unknown"}, headers=of_main)).status_code == 400
        refused = await client.post("/console/permissions", json={"category": "browser", "mode": "deny"}, headers=of_main)
        assert refused.status_code == 403
        # A web page that asks this process directly is not the main server.
        for mark in ({"Origin": "https://example.com"}, {"Referer": "https://example.com/"}, {"Sec-Fetch-Site": "cross-site"}):
            for path, body in (
                ("/agent/command", {"command": "set_agent_enabled", "enabled": False}),
                ("/agent/flags", {"computer_use_enabled": True}),
                ("/admin/control", {"action": "disable_analyzer"}),
            ):
                assert (await client.post(path, json=body, headers={**of_main, **mark})).status_code == 403
        assert wiring.shared.Modules.analyzer_enabled is True
        # What the main server hands on from the pages takes effect.
        switched = await client.post(
            "/agent/command", headers=of_main,
            json={"command": "set_agent_enabled", "enabled": False, "_persist_intent": False},
        )
        assert switched.status_code == 200 and wiring.shared.Modules.analyzer_enabled is False


async def test_the_console_reads_the_switches_without_using_up_the_notification_for_the_main_page(wiring, monkeypatch):
    import httpx2 as httpx

    import config
    from app.agent_server.api_console import TOKEN_HEADER
    from app.agent_server.api_shared import app

    monkeypatch.setattr(config, "AUTOSTART_CSRF_TOKEN", "the-launch", raising=False)
    monkeypatch.setattr(wiring.shared.Modules, "notification", "AGENT_BU_UNAVAILABLE")
    hud_setting: list[bool | None] = [None]
    monkeypatch.setattr("app.agent_task_hud.get_visible", lambda: hud_setting[0])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        seen = (await client.get("/console/switches", headers={TOKEN_HEADER: "the-launch"})).json()
        hud_setting[0] = False
        hidden = (await client.get("/console/switches", headers={TOKEN_HEADER: "the-launch"})).json()
    switches = seen["switches"]
    assert switches["enabled"] is bool(wiring.shared.Modules.analyzer_enabled)
    assert switches["flags"] == dict(wiring.shared.Modules.agent_flags or {})
    assert set(switches) == {"enabled", "flags", "gate", "capabilities", "model_images", "task_hud_visible"}
    # Never set means shown, as the main page has it by default; a setting is handed on as it is.
    assert switches["task_hud_visible"] is True
    assert hidden["switches"]["task_hud_visible"] is False
    # ``/agent/state`` hands the notification out once; this does not take it from the main page.
    assert wiring.shared.Modules.notification == "AGENT_BU_UNAVAILABLE"


# -- who works on a task, and its level (design section 17.24) ------------------


async def test_the_card_of_a_task_says_which_familiar_works_on_it_and_what_level_it_has(wiring):
    from nekopower.host import mount

    host = mount.get_host()
    errand = await host.ledger.create_session(name="errand", lanlan_name="Lan", kind="single", preset="scout", title="links")
    seen: list[tuple[Any, Any]] = []
    for title in ("one", "two", "three"):
        row, _ = await host.ledger.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", session_id=errand.id
        )
        await host.ledger.transition(row.id, "working")
        await wait_until(lambda: any(task["status"] == "running" for task in wiring.updates(row.id)), what="the start")
        running = [task for task in wiring.updates(row.id) if task["status"] == "running"][-1]
        await host.ledger.transition(row.id, "done")
        await wait_until(lambda: any(task["status"] == "completed" for task in wiring.updates(row.id)), what="the end")
        done = wiring.updates(row.id)[-1]
        seen.append((running["familiar"], done["familiar"]))
        # What a page is given when it asks for the tasks says the same.
        assert wiring.mount_module.hud.get(row.id)["familiar"] == done["familiar"]

    def card(level: int, leveled: bool) -> dict[str, Any]:
        return {
            "session_id": errand.id, "preset": "scout", "title": "links", "level": level, "leveled": leveled,
            "reached": level if leveled else None,
        }

    assert seen == [
        (card(1, False), card(2, True)),
        (card(2, False), card(2, False)),
        (card(2, False), card(3, True)),
    ]

    # One no familiar works on is said so, and a plugin's task says nothing of one.
    alone, _ = await host.ledger.create(lanlan_name="Lan", title="alone", dispatch_text="alone", source="dispatch", route="task_agent")
    await host.ledger.transition(alone.id, "working")
    await wait_until(lambda: any(task["status"] == "running" for task in wiring.updates(alone.id)), what="the start")
    assert wiring.updates(alone.id)[-1]["familiar"] is None
    undecided, _ = await host.ledger.create(lanlan_name="Lan", title="undecided", dispatch_text="undecided", source="dispatch")
    await wait_until(lambda: bool(wiring.updates(undecided.id)), what="the task")
    assert wiring.updates(undecided.id)[-1]["type"] == "task" and "familiar" not in wiring.updates(undecided.id)[-1]


def test_who_works_on_a_task_is_kept_with_it_until_it_is_read_anew():
    from app.agent_server.nekopower_mount import HudTasks

    view = HudTasks()
    view.update(_commission())
    view._tasks["c1"]["familiar"] = {"session_id": "s", "preset": "scout", "title": "", "level": 4, "leveled": False}
    after = view.update(_commission(status="done", ended_at=1_700_000_050.0))
    assert after["familiar"]["level"] == 4
    # A plugin's task has none to keep.
    view.update(_commission(id="c2", route="plugin", plugin_id="weather", entry_id="today"))
    assert "familiar" not in view.get("c2")


async def test_a_task_an_earlier_process_left_is_shown_with_who_works_on_it(wiring, tmp_path):
    from nekopower.host.ledger import Ledger

    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    errand = await earlier.create_session(name="errand", lanlan_name="Lan", kind="single", preset="scout", title="links")
    rows = []
    for title, status in (("found the links", "done"), ("stuck on one", "blocked")):
        row, _ = await earlier.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", session_id=errand.id
        )
        await earlier.transition(row.id, "working")
        await earlier.transition(row.id, status)
        rows.append(row)
    await earlier.close()

    await wiring.mount_module.ready_host()

    # Before anything of it changes: a page that asks for the tasks is told who works on it.
    assert wiring.mount_module.hud.get(rows[1].id)["familiar"] == {
        "session_id": errand.id, "preset": "scout", "title": "links", "level": 2, "leveled": False, "reached": None,
    }
    assert wiring.mount_module.hud.get(rows[0].id) is None


async def test_a_task_an_earlier_process_left_is_shown_with_the_milestone_its_familiar_reported(wiring, tmp_path):
    from nekopower.host.ledger import Ledger

    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    row, _ = await earlier.create(
        lanlan_name="Lan", title="tidy the downloads", dispatch_text="tidy the downloads", source="dispatch", route="task_agent"
    )
    await earlier.transition(row.id, "working")
    await earlier.append_event(row.id, "report", {"status": "progress", "summary": "Scanned 2,314 files."})
    # It rests until a time it set: the one kind of work under way a later process keeps as it was.
    await earlier.run(lambda conn: conn.execute("UPDATE commissions SET resting_since = 1.0 WHERE id = ?", (row.id,)))
    await earlier.close()

    await wiring.mount_module.ready_host()

    # Read anew by this process: the card shows where the work got to, as a query tells it.
    assert (await wiring.host_mount.get_host().ledger.get(row.id)).status == "working"
    assert wiring.mount_module.hud.get(row.id)["milestone"] == "Scanned 2,314 files."


async def test_reading_who_works_on_a_task_fails_and_what_was_left_is_taken_in_all_the_same(wiring, tmp_path, monkeypatch):
    from nekopower.host import mount
    from nekopower.host.ledger import Ledger

    earlier = Ledger(tmp_path / "nekopower" / "ledger.db")
    errand = await earlier.create_session(name="errand", lanlan_name="Lan", kind="single", preset="scout")
    rows = []
    for title in ("stuck on one", "stuck on another"):
        row, _ = await earlier.create(
            lanlan_name="Lan", title=title, dispatch_text=title, source="dispatch", route="task_agent", session_id=errand.id
        )
        await earlier.transition(row.id, "working")
        await earlier.transition(row.id, "blocked")
        rows.append(row)
    await earlier.close()
    host = mount.get_host()
    read = host.familiar_of
    failing = [rows[0].id]

    async def breaks(commission_id: str) -> Any:
        if commission_id in failing:
            raise RuntimeError("the ledger is busy")
        return await read(commission_id)

    monkeypatch.setattr(host, "familiar_of", breaks)
    await wiring.mount_module.ready_host()

    # Both tasks are in view and the host is in use; the one that could not be read says nobody.
    assert wiring.mount_module._filled_from is host
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"] is None
    assert wiring.mount_module.hud.get(rows[1].id)["familiar"]["preset"] == "scout"
    # A page that asks for the tasks while it still fails changes nothing, and builds nothing anew.
    await wiring.mount_module.restore_hud()
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"] is None
    assert wiring.mount_module._familiar_unread == {rows[0].id}
    # Once it can be read, the next page that asks is told, with nothing of the task changing.
    failing.clear()
    await wiring.mount_module.restore_hud()
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"]["preset"] == "scout"
    assert wiring.mount_module._familiar_unread == set() and wiring.updates(rows[0].id) == []
    # A reading that fails as the task changes is tried again the same way; meanwhile the card
    # goes on naming the familiar that was read to work on it, and is not told there is none.
    failing.append(rows[0].id)
    await host.ledger.transition(rows[0].id, "queued")
    await wait_until(lambda: bool(wiring.updates(rows[0].id)), what="the change")
    assert wiring.mount_module._familiar_unread == {rows[0].id}
    assert wiring.updates(rows[0].id)[-1]["familiar"]["preset"] == "scout"
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"]["preset"] == "scout"
    # A task queued before a later reading came in carries who was read then: when its own
    # reading fails, what the view holds now stands, and not what the task carried.
    sent = len(wiring.updates(rows[0].id))
    stale = wiring.mount_module.hud.get(rows[0].id)
    stale["familiar"] = {**stale["familiar"], "title": "an earlier reading"}
    wiring.mount_module._queue_update(stale)
    await wait_until(lambda: len(wiring.updates(rows[0].id)) > sent, what="the queued task")
    assert wiring.updates(rows[0].id)[-1]["familiar"]["title"] == ""
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"]["title"] == ""
    # It is read anew with the next change of the task: a change that comes after this, and a
    # reading that goes through.
    failing.clear()
    sent = len(wiring.updates(rows[0].id))
    await host.ledger.transition(rows[0].id, "working")
    await wait_until(lambda: len(wiring.updates(rows[0].id)) > sent, what="the reading")
    assert wiring.mount_module._familiar_unread == set()
    assert wiring.updates(rows[0].id)[-1]["familiar"]["preset"] == "scout"
    assert wiring.mount_module.hud.get(rows[0].id)["familiar"]["preset"] == "scout"


async def test_the_quota_of_today_is_read_for_the_console_one_at_a_time(monkeypatch):
    from app.agent_server import api_runtime
    from utils import config_manager

    lock, go_on, at_it, most = threading.Lock(), threading.Event(), 0, 0

    def status(*, metered: bool | None) -> dict[str, Any]:
        nonlocal at_it, most
        with lock:
            at_it += 1
            most = max(most, at_it)
        go_on.wait(5)
        with lock:
            at_it -= 1
        return {"limited": False, "metered": metered}

    monkeypatch.setattr(config_manager, "get_config_manager", lambda: SimpleNamespace(get_agent_quota_status=status))
    reading = [asyncio.create_task(api_runtime._console_free_quota(True)) for _ in range(5)]
    await wait_until(lambda: at_it == 1, what="the first being read")
    # Given up on, its thread reads on: nobody takes its place before that is done.
    reading[0].cancel()
    await asyncio.sleep(0.05)
    go_on.set()
    given_up, *told = await asyncio.gather(*reading, return_exceptions=True)
    assert isinstance(given_up, asyncio.CancelledError)
    assert most == 1 and told == [{"limited": False, "metered": True}] * 4
