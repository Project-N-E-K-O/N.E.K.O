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

"""A plugin in development is served through the gateway to its own task agent project alone."""

from __future__ import annotations

from typing import Any

import pytest

from nekopower.host.gateway import CALL_TOOL, SEARCH_TOOL
from tests.unit.nekopower.plugin_server_fake import entry, finish, plugin
from tests.unit.nekopower.test_host_gateway import _call, _commission, _rpc, _text, host, server  # noqa: F401

pytestmark = pytest.mark.unit

TOOL = "plugin__hello_tool__hello"


def _catalog(server: Any, owners: dict[str, str | None], host: Any) -> None:
    async def hello(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": f"Hello, {args.get('name')}"})

    server.add_plugin(
        plugin("hello_tool", "Says hello to a name", [entry("hello", "Say hello to a name")], in_development=True),
        hello=hello,
    )
    async def switch(args: dict[str, Any]) -> dict[str, Any]:
        return finish({"reply": "off"})

    server.add_plugin(plugin("lamp", "Controls the desk lamp", [entry("switch", "Turn the lamp on or off")]), switch=switch)

    async def read() -> dict[str, str | None]:
        return dict(owners)

    host.registry._development_owners = read
    host.registry.invalidate()


async def _seen(host: Any, grant: Any) -> str:
    return _text(await _call(host, grant, SEARCH_TOOL, {"query": "say hello to a name"}))


async def test_its_own_project_sees_and_calls_it(host, server):
    _catalog(server, {"hello_tool": "Hello project"}, host)
    commission = await _commission(host, project="hello  PROJECT")  # names compared as the space compares them
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    assert TOOL in await _seen(host, grant)
    called = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert not called.get("isError") and "Hello, Lan" in _text(called)


@pytest.mark.parametrize("project", ["Mail", None, "_daily"])
async def test_another_project_and_a_commission_of_none_neither_see_nor_call_it(host, server, project):
    _catalog(server, {"hello_tool": "Hello project"}, host)
    commission = await _commission(host, project=project)
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    assert TOOL not in await _seen(host, grant)
    refused = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert refused.get("isError") and "belongs to another project" in _text(refused)
    # A plugin not in development is served as ever.
    lamp = await _call(host, grant, CALL_TOOL, {"name": "plugin__lamp__switch", "arguments": {}})
    assert not lamp.get("isError")


async def test_one_whose_project_is_not_known_is_served_to_nobody(host, server):
    _catalog(server, {}, host)

    async def unreadable() -> dict[str, str | None]:
        raise RuntimeError("the workbench did not answer")

    host.registry._development_owners = unreadable
    commission = await _commission(host, project="Hello project")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    assert TOOL not in await _seen(host, grant)


async def test_nor_is_it_named_where_the_plugins_are_listed_or_in_the_tools(host, server):
    _catalog(server, {"hello_tool": "Hello project"}, host)
    commission = await _commission(host, project="Mail")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    names = [tool["name"] for tool in (await _rpc(host, grant, "tools/list"))["result"]["tools"]]
    assert TOOL not in names
    served = {item.plugin_id for item in host.gateway._offered(grant, await host.registry.callable_by_task_agents())}
    assert "hello_tool" not in served and "lamp" in served


async def test_one_whose_project_cannot_be_told_is_refused_as_that(host, server):
    _catalog(server, {"hello_tool": None}, host)
    commission = await _commission(host, project="Hello project")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    refused = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {}})
    assert refused.get("isError") and "cannot be told now which project" in _text(refused)


async def test_one_bound_to_another_project_while_the_user_was_asked_is_not_called(host, server):
    owners = {"hello_tool": "Hello project"}
    _catalog(server, owners, host)

    async def read() -> dict[str, str | None]:
        return dict(owners)

    host.registry._development_owners = read
    await host.permission_store.set_mode("plugin_entry", "first_ask")

    async def rebound(_cid: str, _question: Any) -> str:
        owners["hello_tool"] = "Mail"  # bound to another project meanwhile
        return "once"

    host.permissions.set_asker(rebound)
    commission = await _commission(host, project="Hello project")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    result = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert result.get("isError") and "belongs to another project now" in _text(result)
    assert not server.run_requests


async def test_a_read_begun_before_the_owners_were_forgotten_is_not_kept(host, server):
    import asyncio

    _catalog(server, {}, host)
    registry = host.registry
    started, release = asyncio.Event(), asyncio.Event()
    reads = {"count": 0}

    async def read() -> dict[str, str | None]:
        reads["count"] += 1
        if reads["count"] == 1:
            started.set()
            await release.wait()
            return {"hello_tool": "Hello project"}  # the old binding
        return {"hello_tool": "Mail"}

    registry._development_owners = read
    slow = asyncio.ensure_future(registry._owners())
    await started.wait()
    registry.forget_owners()  # rebound meanwhile
    release.set()
    assert await slow == {"hello_tool": "Hello project"}
    # Not kept: the next listing reads anew.
    assert await registry._owners() == {"hello_tool": "Mail"} and reads["count"] == 2


async def test_a_failed_read_of_whose_they_are_is_kept_as_long_as_a_reading_and_said_as_not_known(host, server):
    _catalog(server, {}, host)
    reads = {"count": 0}

    async def unreadable() -> dict[str, str | None]:
        reads["count"] += 1
        raise RuntimeError("the workbench did not answer")

    host.registry._development_owners = unreadable
    for _ in range(3):
        await host.registry.callable_by_task_agents()
    assert reads["count"] == 1


async def test_one_whose_project_cannot_be_told_once_the_user_answered_is_refused_as_that(host, server):
    owners: dict[str, str | None] = {"hello_tool": "Hello project"}
    _catalog(server, owners, host)

    async def read() -> dict[str, str | None]:
        return dict(owners)

    host.registry._development_owners = read
    await host.permission_store.set_mode("plugin_entry", "first_ask")

    async def unbound(_cid: str, _question: Any) -> str:
        owners["hello_tool"] = None  # its binding does not hold any more
        return "once"

    host.permissions.set_asker(unbound)
    commission = await _commission(host, project="Hello project")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    result = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert result.get("isError") and "cannot be told now which project" in _text(result)
    assert not server.run_requests


async def test_one_put_in_development_for_another_project_while_the_user_was_asked_is_not_called(host, server):
    owners: dict[str, str | None] = {"hello_tool": "Hello project"}
    _catalog(server, owners, host)
    listed = next(item for item in server.catalog if item["id"] == "hello_tool")
    listed["in_development"] = False  # not in development when the call is made

    async def read() -> dict[str, str | None]:
        return dict(owners)

    host.registry._development_owners = read
    await host.permission_store.set_mode("plugin_entry", "first_ask")
    commission = await _commission(host, project="Hello project")
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    await host.registry._owners()  # whose it is, read and kept a moment ago

    async def meanwhile(_cid: str, _question: Any) -> str:
        listed["in_development"] = True
        owners["hello_tool"] = "Mail"
        host.catalog.invalidate()  # the plugin list says so by now; whose it is was read before
        return "once"

    host.permissions.set_asker(meanwhile)
    result = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert result.get("isError") and "belongs to another project now" in _text(result)
    assert not server.run_requests


@pytest.mark.parametrize("project", ["Mail", None, "_daily"])
async def test_one_bound_to_no_project_is_served_to_every_commission_as_before(host, server, project):
    from nekopower.host.capabilities import NO_PROJECT

    _catalog(server, {"hello_tool": NO_PROJECT}, host)
    commission = await _commission(host, project=project)
    host.gateway.issue(commission.id, project=commission.project)
    grant = host.gateway._by_commission[commission.id]
    assert TOOL in await _seen(host, grant)
    called = await _call(host, grant, CALL_TOOL, {"name": TOOL, "arguments": {"name": "Lan"}})
    assert not called.get("isError") and "Hello, Lan" in _text(called)
