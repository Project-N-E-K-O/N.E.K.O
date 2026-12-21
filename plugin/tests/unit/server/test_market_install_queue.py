"""Exercise the Market queue and worker directly, without a router or HTTP client."""
from __future__ import annotations

import asyncio
import inspect
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from plugin.server.application.plugins.market_install import queue as queue_module
from plugin.server.application.plugins.market_install.queue import MarketInstallQueue, MarketQueueError
from plugin.server.application.plugins.market_install.source import MarketInstallRequest
from plugin.server.application.plugins.market_install.worker import MarketInstallWorker
from plugin.server.infrastructure.package_sources import DownloadPreferences

pytestmark = pytest.mark.plugin_unit


def _queue(execute):
    return MarketInstallQueue(
        tasks={}, workers={}, execute=execute, get_source_manager=lambda: None,
        confirm_builtin=AsyncMock(), confirm_manual=AsyncMock(),
    )


def _request(**changes):
    return MarketInstallRequest(
        plugin_id="42", version="2.0.0", package_url="https://catalog.invalid/clock.neko-plugin",
        package_sha256="a" * 64, **changes,
    )


@pytest.mark.parametrize("failure", ["worker_factory", "scheduler"])
async def test_worker_start_failure_does_not_leave_an_unpollable_pending_task(monkeypatch, failure):
    error = RuntimeError("worker unavailable")
    if failure == "worker_factory":
        execute = Mock(side_effect=error)
    else:
        execute = Mock(return_value=asyncio.sleep(0))
        scheduler = Mock(side_effect=error)
        monkeypatch.setattr(queue_module, "asyncio", SimpleNamespace(create_task=scheduler))

    queue = _queue(execute)
    with pytest.raises(RuntimeError) as raised:
        await queue.enqueue(_request())
    assert raised.value is error
    execute.assert_called_once()
    assert not queue.tasks and not queue.workers
    if failure == "scheduler":
        assert inspect.getcoroutinestate(execute.return_value) == inspect.CORO_CLOSED


async def test_new_queue_adapter_resumes_the_live_task_and_cancel_reaches_its_worker():
    entered, resume = asyncio.Event(), asyncio.Event()

    async def catalogue(payload):
        entered.set()
        await resume.wait()
        return payload, {}

    async def cancel_warmup(task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    worker = MarketInstallWorker(
        load_preferences=lambda: (DownloadPreferences(), False), warm_routes=AsyncMock(),
        cancel_warmup=cancel_warmup, bind_release=catalogue, download_timeout=5,
        install=AsyncMock(), upgrade=AsyncMock(), record_download=Mock(),
        report_install=AsyncMock(), logger=Mock(),
    )
    queue = _queue(lambda key, payload: worker.execute(key, queue.tasks[key], payload))
    key = await queue.enqueue(_request())
    running = queue.workers[key]
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        # HTTP requests construct fresh adapters over the same host-owned state.
        # An old active task must survive TTL pruning while its worker is alive.
        queue.tasks[key]["created_at"] = 1
        adapter = replace(queue)
        assert adapter.status(key)["status"] == "pending"
        assert adapter.workers[key] is running
        assert adapter.cancel(key)["cancel_requested"] is True
    finally:
        resume.set()
        await asyncio.wait_for(running, timeout=5)

    assert queue.status(key)["status"] == "canceled"
    worker.install.assert_not_called()
    worker.upgrade.assert_not_called()
    worker.record_download.assert_not_called()
    worker.report_install.assert_not_called()
    queue.tasks[key]["completed_at"] = 1
    with pytest.raises(MarketQueueError) as expired:
        adapter.status(key)
    assert expired.value.status_code == 404
    assert not queue.tasks and not queue.workers


@pytest.mark.parametrize("mode", ["upgrade", "reinstall"])
async def test_missing_market_entry_rejects_replacement_before_worker_creation(mode):
    execute = AsyncMock()
    queue = _queue(execute)
    with pytest.raises(MarketQueueError) as rejected:
        await queue.enqueue(_request(mode=mode))
    assert rejected.value.status_code == 400
    assert rejected.value.detail["code"] == "plugin_not_installed_for_upgrade"
    execute.assert_not_called()
    assert not queue.tasks and not queue.workers
