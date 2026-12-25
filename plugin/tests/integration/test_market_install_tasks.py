"""Market HTTP lifecycle with a real queue and worker, without external I/O.

The catalogue and transfer supply a metadata-only archive. Stop at the CLI
and generation transaction so no plugin is installed or started.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from httpx2 import AsyncClient

from plugin.server.application.install_source import LockEntry, SourceDetailMarket
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionError,
    InstallTransactionResult,
    PluginInstallationTransaction,
)
from plugin.server.infrastructure import autostart_approvals
from plugin.server.infrastructure.host_state_store import HostStateStore
from plugin.server.infrastructure.package_sources import DownloadPreferences
from plugin.server.routes import market_bridge as bridge

from tests.support.loop_waits import WaitBudget

pytestmark = pytest.mark.plugin_integration

_PUBLISHED = "2026-04-15T10:30:00.000000Z"
_URL = "https://catalog.invalid/clock.neko-plugin"


@dataclass
class Market:
    client: AsyncClient
    package: Path
    request: dict[str, str]
    catalogue: AsyncMock
    download: AsyncMock
    install: AsyncMock
    replace: AsyncMock
    count: Mock
    report: AsyncMock

    async def enqueue(self, **fields: str) -> str:
        endpoint = "upgrade-preview" if "expected_current_version" in fields else "install"
        response = await self.client.post(f"/market/{endpoint}", json={**self.request, **fields})
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {"task_id", "status", "message"}
        assert body["task_id"] and body["status"] == "pending" and body["message"]
        return body["task_id"]

    async def status(self, task_id: str) -> dict:
        response = await self.client.get(f"/market/tasks/{task_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["task_id"] == task_id
        assert not any(key.startswith("_") for key in body)
        return body

    async def finish(self, task_id: str) -> dict:
        await asyncio.wait_for(bridge._task_workers[task_id], timeout=5)
        body = await self.status(task_id)
        assert body["completed_at"] >= body["created_at"] > 0
        assert body["upgrade_preview"] is None
        assert not self.package.exists()
        return body


@pytest.fixture
async def market(plugin_test_app, plugin_async_client, tmp_path, monkeypatch):
    plugin_test_app.include_router(bridge.router)
    plugin_async_client.headers["Authorization"] = f"Bearer {bridge.get_bridge_token()}"
    monkeypatch.setattr(bridge, "_tasks", {})
    monkeypatch.setattr(bridge, "_task_workers", {})
    monkeypatch.setattr(bridge, "load_preferences", lambda: (DownloadPreferences(), False))
    monkeypatch.setenv("NEKO_PLUGIN_OPERATION_LOCK_PATH", str(tmp_path / "operation.lock"))
    policy = PluginCliPathPolicy(
        builtin_plugins_root=tmp_path / "builtin", user_plugins_root=tmp_path / "plugins",
        package_artifacts_root=tmp_path / "packages", package_profiles_root=tmp_path / "profiles",
        plugin_state_root=tmp_path / "state",
    )
    monkeypatch.setattr(PluginCliPathPolicy, "from_settings", classmethod(lambda cls: policy))
    package = tmp_path / "clock.neko-plugin"
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("manifest.toml", 'id = "clock"\nversion = "2.0.0"\npackage_type = "plugin"\n')
        archive.writestr("payload/plugins/clock/plugin.toml", '[plugin]\nid = "clock"\nversion = "2.0.0"\n')
    contents = stream.getvalue()
    digest = hashlib.sha256(contents).hexdigest()

    async def transfer(_url, _task):
        package.write_bytes(contents)
        return package

    request = {
        "plugin_id": "42", "expected_plugin_toml_id": "clock", "version": "2.0.0",
        "package_url": _URL, "package_sha256": digest,
    }
    catalogue = AsyncMock(return_value={**request, "channel": "beta", "created_at": _PUBLISHED})
    download = AsyncMock(side_effect=transfer)
    install = AsyncMock(return_value={"install": {"plugin_id": "clock", "restarted": True}})
    replace = AsyncMock()
    count, report = Mock(), AsyncMock()
    monkeypatch.setattr(bridge, "_warm_package_routes", AsyncMock())
    monkeypatch.setattr(bridge, "_fetch_market_release", catalogue)
    monkeypatch.setattr(bridge, "_download_package_once", download)
    monkeypatch.setattr(bridge, "get_plugin_cli_service", AsyncMock(
        return_value=SimpleNamespace(upload_and_install=install),
    ))
    monkeypatch.setattr(PluginInstallationTransaction, "install_or_replace", replace)
    monkeypatch.setattr(bridge, "get_install_source_manager", lambda: None)
    monkeypatch.setattr(bridge, "_record_market_download_best_effort", count)
    monkeypatch.setattr(bridge, "_report_market_install_best_effort", report)
    try:
        yield Market(plugin_async_client, package, request, catalogue, download, install, replace, count, report)
    finally:
        workers = list(bridge._task_workers.values())
        for worker in workers:
            if not worker.done():
                worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)


@pytest.fixture
def installed(market, monkeypatch, tmp_path, request):
    version = getattr(request, "param", "1.0.0")
    policy = PluginCliPathPolicy.from_settings()
    plugin_dir = policy.user_plugins_root / "clock"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        f'[plugin]\nid = "clock"\nversion = "{version}"\n', encoding="utf-8",
    )
    entry = LockEntry(
        root_id="user", directory_name="clock", plugin_id="clock", package_id="clock",
        channel="market", reason="user_requested", installed_at=_PUBLISHED,
        updated_at=_PUBLISHED, last_seen_at=_PUBLISHED,
        source_detail=SourceDetailMarket(
            plugin_market_id="42", version=version, previous_version="0.9.0",
            package_url=_URL, package_sha256="a" * 64,
            payload_hash=None, channel="stable", published_at=_PUBLISHED,
        ),
    )
    manager = SimpleNamespace(
        is_degraded=False,
        find_active_user_entry=lambda plugin_id: entry if plugin_id == "clock" else None,
        host_state_store=HostStateStore(path=tmp_path / "state.json"),
    )
    monkeypatch.setattr(bridge, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(bridge, "bind_entry_permission_source", Mock())
    monkeypatch.setattr(bridge, "notify_install_committed_async", AsyncMock())
    monkeypatch.setattr(autostart_approvals, "is_autostart_approved", lambda _: False)
    market.replace.return_value = InstallTransactionResult(
        plugin_id="clock", rel_code_path=".g/12345678/clock",
        plugin_dir=plugin_dir.parent / ".g/12345678/clock",
        old_rel_code_path="clock", vendor_key=None, restarted=True,
        rollback_status="not_needed", payload_result={"install": {"plugin_id": "clock"}},
    )
    return market


async def test_install_progress_reuses_one_worker_and_protects_the_write(market):
    release = asyncio.Event()
    entered = asyncio.Event()

    async def writing(**_kwargs):
        entered.set()
        await release.wait()
        return market.install.return_value

    market.install.side_effect = writing
    task_id = await market.enqueue()
    await asyncio.wait_for(entered.wait(), timeout=5)
    worker = bridge._task_workers[task_id]
    first = await market.status(task_id)
    assert (first["status"], first["stage"], first["progress"]) == ("installing", "install", 0.8)
    assert first["completed_at"] is None
    denied = await market.client.post(f"/market/tasks/{task_id}/cancel")
    assert denied.status_code == 409
    assert await market.status(task_id) == first
    assert bridge._task_workers == {task_id: worker}
    assert market.package.is_file()
    release.set()
    final = await market.finish(task_id)
    assert (final["status"], final["stage"], final["progress"]) == ("completed", "completed", 1.0)
    for result in (final["result"], final["result"]["install"]):
        assert result["operation"] == "install"
        assert result["restarted"] is True
        assert result["rollback_status"] == "not_needed"
    market.install.assert_awaited_once()
    call = market.install.await_args.kwargs
    assert Path(call["package_path"]) == market.package
    assert call["filename"] == "clock.neko-plugin"
    detail = call["install_source_override"]["market_detail"]
    assert (detail["plugin_market_id"], detail["channel"], detail["published_at"]) == ("42", "beta", _PUBLISHED)
    market.count.assert_called_once()
    market.report.assert_awaited_once()
    market.replace.assert_not_called()


async def test_bridge_trims_version_before_lookup_and_recording(market):
    task_id = await market.enqueue(version=" 2.0.0 ")
    assert (await market.finish(task_id))["status"] == "completed"
    assert [call.args[0].version for call in market.catalogue.await_args_list] == ["2.0.0", "2.0.0"]
    detail = market.install.await_args.kwargs["install_source_override"]["market_detail"]
    assert detail["version"] == "2.0.0"


@pytest.mark.parametrize("outcome", ["cancel", "download_failure", "cancel_before_failure"])
async def test_download_resolution_finishes_the_issuing_task_without_installing(market, outcome):
    started, resume = asyncio.Event(), asyncio.Event()
    transfer = market.download.side_effect

    async def download(url, task):
        started.set()
        await resume.wait()
        if outcome != "cancel":
            raise bridge._DownloadAttemptError("transfer interrupted", details={"received": 24}, retryable=True)
        return await transfer(url, task)

    market.download.side_effect = download
    task_id = await market.enqueue()
    await asyncio.wait_for(started.wait(), timeout=5)
    assert (await market.status(task_id))["stage"] == "download"
    if outcome != "download_failure":
        cancelled = await market.client.post(f"/market/tasks/{task_id}/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["cancel_requested"] is True
    resume.set()
    final = await market.finish(task_id)
    if outcome == "download_failure":
        assert (final["status"], final["stage"], final["error_code"]) == ("failed", "download", "download_failed")
        assert final["error"] == "transfer interrupted"
        assert final["error_details"] == {"received": 24}
        assert final["retryable"] is True
    else:
        assert (final["status"], final["stage"], final["error_code"]) == ("canceled", "canceled", "install_cancelled")
        assert final["error"] is None
    assert final["result"] is None
    assert (await market.client.post(f"/market/tasks/{task_id}/cancel")).status_code == 409
    market.install.assert_not_called()
    market.replace.assert_not_called()
    market.count.assert_not_called()
    market.report.assert_not_called()


@pytest.mark.parametrize("decision", ["cancel", "confirm", "rollback_completed", "rollback_incomplete"])
async def test_preview_decision_uses_the_downloaded_archive_and_original_task(installed, decision):
    market = installed
    replacing, resume = asyncio.Event(), asyncio.Event()

    async def replace(_request, *, on_rollback_start, **_kwargs):
        if decision.startswith("rollback"):
            on_rollback_start()
        replacing.set()
        await resume.wait()
        if decision.startswith("rollback"):
            raise InstallTransactionError(
                stage="restart", rollback_status=decision.removeprefix("rollback_"),
                cause=RuntimeError("restart failed"),
            )
        return market.replace.return_value

    market.replace.side_effect = replace
    task_id = await market.enqueue(mode="upgrade", expected_current_version="1.0.0")
    path = f"/market/tasks/{task_id}"
    budget = WaitBudget(5)
    while (state := await market.status(task_id))["status"] != "awaiting_confirmation":
        assert state["completed_at"] is None and not budget.spent(), state
        await asyncio.sleep(0.01)
    preview = state["upgrade_preview"]
    assert (preview["current_version"], preview["target_version"]) == ("1.0.0", "2.0.0")
    assert market.package.is_file()
    market.replace.assert_not_called()
    if decision == "cancel":
        cancelled = await market.client.post(path + "/cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["cancel_requested"] is True
    else:
        approved = await market.client.post(path + "/confirm-upgrade")
        assert approved.status_code == 200
        assert approved.json()["task_id"] == task_id
        assert approved.json()["status"] == "verifying"
        await asyncio.wait_for(replacing.wait(), timeout=5)
        writing = await market.status(task_id)
        assert writing["stage"] == ("replace" if decision == "confirm" else "rollback")
        if decision.startswith("rollback"):
            assert writing["rollback"] == {"prepared": True, "running": True, "restored": False}
        assert (await market.client.post(path + "/confirm-upgrade")).status_code == 409
        assert (await market.client.post(path + "/cancel")).status_code == 409
        resume.set()

    final = await market.finish(task_id)
    assert (await market.client.post(path + "/confirm-upgrade")).status_code == 409
    assert set(bridge._tasks) == {task_id}
    market.download.assert_awaited_once()
    market.install.assert_not_called()
    if decision == "cancel":
        assert (final["status"], final["error_code"]) == ("canceled", "install_cancelled")
        market.catalogue.assert_awaited_once()
        market.replace.assert_not_called()
    else:
        assert market.catalogue.await_count == 2  # the confirmed release was rechecked
        market.replace.assert_awaited_once()
        request = market.replace.await_args.args[0]
        assert request.plugin_id == "clock"
        assert request.source_detail["previous_version"] == "1.0.0"
        assert request.source_detail["version"] == "2.0.0"
    if decision == "confirm":
        assert final["status"] == "completed"
        assert final["result"]["operation"] == "upgrade"
        assert final["result"]["rel_code_path"] == ".g/12345678/clock"
        market.count.assert_called_once()
        market.report.assert_awaited_once()
    else:
        market.count.assert_not_called()
        market.report.assert_not_called()
        if decision.startswith("rollback"):
            assert final["status"] == "failed"
            assert final["error_code"] == "upgrade_" + decision
            assert final["rollback"]["restored"] is (decision == "rollback_completed")
            assert final["rollback"]["running"] is False


@pytest.mark.parametrize(
    ("installed", "mode", "previous"),
    [("1.0.0", "upgrade", "1.0.0"), ("2.0.0", "reinstall", "0.9.0")],
    indirect=["installed"],
)
async def test_direct_replacement_retains_version_history_without_a_preview(installed, mode, previous):
    task_id = await installed.enqueue(mode=mode)
    final = await installed.finish(task_id)
    assert final["status"] == "completed", final
    assert final["result"]["install"]["operation"] == "upgrade"
    installed.install.assert_not_called()
    assert installed.catalogue.await_count == 2
    rebound = installed.catalogue.await_args.args[0]
    assert (rebound.version, rebound.channel, rebound.package_sha256) == (
        "2.0.0", "beta", installed.request["package_sha256"],
    )
    installed.download.assert_awaited_once()
    installed.replace.assert_awaited_once()
    detail = installed.replace.await_args.args[0].source_detail
    assert (detail["version"], detail["previous_version"]) == ("2.0.0", previous)
    assert installed.count.call_args.args[0].mode == mode


@pytest.mark.parametrize("failure", ["market_release_mismatch", "market_catalog_unavailable"])
async def test_direct_upgrade_fails_closed_when_catalogue_changes_after_download(installed, failure):
    installed.catalogue.side_effect = [
        installed.catalogue.return_value, bridge._MarketCatalogError(failure, "cannot verify release"),
    ]
    response = await installed.client.post("/market/install", json={
        **installed.request, "mode": "upgrade", "expected_current_version": "1.0.0",
    })
    assert response.status_code == 200
    final = await installed.finish(response.json()["task_id"])
    assert (final["status"], final["error_code"]) == ("failed", failure)
    installed.download.assert_awaited_once()
    installed.replace.assert_not_called()
    installed.install.assert_not_called()
    installed.count.assert_not_called()
    installed.report.assert_not_called()


async def test_install_write_failure_removes_the_archive_without_reporting_success(market):
    market.install.side_effect = RuntimeError("write unavailable")
    final = await market.finish(await market.enqueue())
    assert (final["status"], final["stage"], final["error_code"]) == ("failed", "install", "install_failed")
    assert final["error"] == "write unavailable"
    assert final["result"] is None
    market.install.assert_awaited_once()
    market.count.assert_not_called()
    market.report.assert_not_called()


async def test_version_change_rejects_preview_before_enqueuing_work(installed):
    response = await installed.client.post("/market/upgrade-preview", json={
        **installed.request, "mode": "upgrade", "expected_current_version": "0.9.0",
    })
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "plugin_upgrade_plan_changed"
    assert not bridge._tasks and not bridge._task_workers
    installed.catalogue.assert_not_called()
    installed.download.assert_not_called()
    assert (await installed.client.get("/market/tasks/missing")).status_code == 404
