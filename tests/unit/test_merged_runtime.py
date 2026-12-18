"""The real merged launcher owns topology. Flags and imports are insufficient."""

import asyncio
from types import SimpleNamespace

import pytest

from utils.merged_runtime import (
    bind_merged_runtime,
    current_merged_runtime,
    get_merged_app,
    register_merged_request,
)


pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _server():
    return SimpleNamespace(
        started=True, should_exit=False, server_state=SimpleNamespace(tasks=set())
    )


async def test_merged_binding_checks_identity_readiness_and_shutdown(monkeypatch):
    monkeypatch.setenv("NEKO_AGENT_EVENT_TRANSPORT", "inprocess")
    assert current_merged_runtime() is None
    app, server = object(), _server()
    accepting = True
    apps = [(app, 12345, "Memory")]
    with bind_merged_runtime(apps, {"Memory": server}, stopping=lambda: not accepting) as binding:
        assert current_merged_runtime() is binding
        assert get_merged_app("memory") is None
        with pytest.raises(RuntimeError):
            with bind_merged_runtime(apps, {"Memory": server}, stopping=lambda: False):
                pytest.fail("a second launcher took ownership of this loop")
        with pytest.raises(ValueError):
            binding.mark_ready({"Agent": asyncio.current_task()})
        binding.mark_ready({"Memory": asyncio.current_task()})
        assert get_merged_app("memory", port=12345) is app
        assert get_merged_app("memory", port=9999) is None
        assert get_merged_app("agent") is None
        assert await asyncio.to_thread(current_merged_runtime) is None

        async def other_loop():
            return get_merged_app("memory")

        assert await asyncio.to_thread(lambda: asyncio.run(other_loop())) is None
        server.started = False
        assert get_merged_app("memory") is None
        server.started = True
        server.should_exit = True
        assert get_merged_app("memory") is None
        server.should_exit = False
        binding.pid += 1
        assert current_merged_runtime() is None
        binding.pid -= 1
        accepting = False
        assert current_merged_runtime() is None
    assert current_merged_runtime() is None


async def test_direct_request_rechecks_ownership_and_joins_server_drain():
    app, server = object(), _server()
    tasks = server.server_state.tasks
    with bind_merged_runtime([(app, 12345, "Memory")], {"Memory": server}, stopping=lambda: False) as binding:
        binding.mark_ready({"Memory": asyncio.current_task()})
        waiter = asyncio.Event()
        request = asyncio.create_task(waiter.wait())
        try:
            assert not register_merged_request("memory", app=object(), port=12345, task=request)
            assert not register_merged_request("memory", app=app, port=9999, task=request)
            assert not tasks
            assert register_merged_request("memory", app=app, port=12345, task=request)
            assert tasks == {request}
        finally:
            waiter.set()
            await request
        assert not tasks
        assert not register_merged_request("memory", app=app, port=12345, task=request)


async def test_failed_service_or_exception_invalidates_entire_binding():
    task = asyncio.create_task(asyncio.sleep(0))
    services = {"Memory": _server(), "Agent": _server()}
    apps = [(object(), 12345, "Memory"), (object(), 12346, "Agent")]
    with pytest.raises(ValueError, match="launcher stopped"):
        with bind_merged_runtime(apps, services, stopping=lambda: False) as binding:
            binding.mark_ready({"Memory": asyncio.current_task(), "Agent": task})
            assert get_merged_app("memory") is apps[0][0]
            await task
            assert get_merged_app("memory") is None
            raise ValueError("launcher stopped")
    assert current_merged_runtime() is None
