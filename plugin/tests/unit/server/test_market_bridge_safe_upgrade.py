from __future__ import annotations

import plugin.server.application.plugin_cli as plugin_cli_application

from plugin.utils.http_imports import load_httpx

import asyncio
from contextlib import asynccontextmanager
import hashlib
from pathlib import Path
import shutil
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
import zipfile

import pytest
from fastapi import HTTPException

from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.server.application.install_source import InstallSourceManager
from plugin.server.application.install_source.scanner import PluginDirectoryScanner
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionError,
    InstallTransactionRequest,
    InstallTransactionResult,
    PluginInstallationTransaction,
    transaction as replacement_transaction,
)
from plugin.server.infrastructure.host_state_store import HOST_STATE_FILENAME, HostStateStore
from plugin.server.domain.errors import ServerDomainError
from plugin.server.routes import _market_bridge_install, market_bridge
from plugin.server.routes._market_upgrade_preview import InstalledUpgradeInputs, build_upgrade_preview
from plugin.server.application.plugins import operation_lock
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation


pytestmark = pytest.mark.plugin_unit
DEMO_MANIFEST_V2 = '[plugin]\nid = "demo"\nversion = "2.0.0"\n'


@pytest.mark.parametrize("version", ["", " 1.0", "1.0 ", "1..0", "/1.0", "a" * 65])
async def test_invalid_versions_do_not_queue_a_market_install(version):
    payload = market_bridge.MarketInstallRequest(
        plugin_id="41", version=version, package_sha256="a" * 64,
        package_url="https://example.invalid/demo.neko-plugin",
    )
    with pytest.raises(HTTPException) as rejected:
        await market_bridge._queue_market_install(payload)
    assert rejected.value.status_code == 400


@pytest.mark.asyncio
async def test_concurrent_install_keeps_cancel_control_in_the_first_window(monkeypatch: pytest.MonkeyPatch) -> None:
    workers = {}
    tasks = {}
    execute = AsyncMock()
    monkeypatch.setattr(market_bridge, "_tasks", tasks)
    monkeypatch.setattr(market_bridge, "_task_workers", workers)
    monkeypatch.setattr(market_bridge, "_execute_install", execute)
    payload = market_bridge.MarketInstallRequest(
        plugin_id="41", version="1.0", package_sha256="a" * 64,
        package_url="https://example.invalid/demo.neko-plugin",
    )
    first, retry = await asyncio.gather(
        *(market_bridge._queue_market_install(payload) for _ in range(2)), return_exceptions=True,
    )
    await asyncio.gather(*workers.values())
    assert isinstance(first, market_bridge.MarketInstallResponse)
    assert isinstance(retry, HTTPException) and retry.status_code == 409
    assert retry.detail["code"] == "market_install_conflict"
    assert first.task_id not in str(retry.detail)
    assert not tasks[first.task_id]["cancel_requested"]
    execute.assert_awaited_once()
    tasks[first.task_id]["cancel_requested"] = True
    for changes in ({}, {"version": "2.0"}, {"package_sha256": "b" * 64}, {"channel": "stable"}):
        with pytest.raises(HTTPException) as conflict:
            await market_bridge._queue_market_install(payload.model_copy(update=changes))
        assert conflict.value.status_code == 409
    assert len(tasks) == 1
    tasks[first.task_id].update(status="canceled")
    new = await market_bridge._queue_market_install(payload)
    await asyncio.gather(*workers.values())
    assert new.task_id != first.task_id


@pytest.mark.asyncio
async def test_concurrent_upgrade_previews_cannot_share_a_confirmation(tmp_path, monkeypatch):
    entry = _entry(version="1.0.0")
    _configure_paths(monkeypatch, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles", entry=entry)
    monkeypatch.setattr(market_bridge, "_tasks", {})
    monkeypatch.setattr(market_bridge, "_task_workers", {})
    execute = AsyncMock()
    monkeypatch.setattr(market_bridge, "_execute_install", execute)
    payload = market_bridge.MarketUpgradePreviewRequest(
        expected_current_version="1.0.0", expected_plugin_toml_id="demo", plugin_id="41",
        mode="upgrade", version="2.0.0", package_url="https://market.test/demo.neko-plugin",
        package_sha256="a" * 64, channel="stable",
    )
    token = market_bridge.get_bridge_token()
    first = await market_bridge.market_upgrade_preview(payload, token=token)
    await market_bridge._task_workers[first.task_id]
    task = market_bridge._tasks[first.task_id]
    task["status"] = "awaiting_confirmation"
    with pytest.raises(HTTPException) as conflict:
        await market_bridge.market_upgrade_preview(payload, token=token)
    assert conflict.value.status_code == 409
    assert conflict.value.detail["code"] == "market_install_conflict"
    assert task["status"] == "awaiting_confirmation"
    assert not task["cancel_requested"]
    execute.assert_awaited_once()


@pytest.mark.parametrize("mode", ["install", "upgrade", "reinstall", "override_builtin"])
@pytest.mark.parametrize("phase", ["download", "verify"])
async def test_download_size_failure_survives_task_execution_and_status_api(
    tmp_path, monkeypatch, mode, phase,
):
    _configure_paths(monkeypatch, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles")
    payload = market_bridge.MarketInstallRequest(
        plugin_id="demo", version="2.0.0", mode=mode,
        package_url="https://example.com/demo.neko-plugin", package_sha256="a" * 64,
    )
    package = tmp_path / "demo.neko-plugin"
    package.write_bytes(b"package")
    details = {"actual_bytes": 629145600, "maximum_bytes": 524288000, "size_source": "content_length"}

    async def bind(request):
        return request, None

    async def fail(*_args):
        raise market_bridge._DownloadAttemptError(
            "包文件过大", code="package_size_exceeded", details=details, retryable=False,
        )

    async def downloaded(*_args):
        return package

    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", bind)
    monkeypatch.setattr(market_bridge, "_download_package", fail if phase == "download" else downloaded)
    monkeypatch.setattr(market_bridge, "_verify_downloaded_package_with_fallback", fail)
    monkeypatch.setitem(market_bridge._tasks, "size-test", {"task_id": "size-test"})
    await market_bridge._execute_install("size-test", payload)
    status = await market_bridge.market_task_status("size-test", token=market_bridge.get_bridge_token())
    body = status.model_dump()
    assert body["status"] == "failed"
    assert body["stage"] == phase
    assert body["error_code"] == "package_size_exceeded"
    assert body["error_details"] == details
    assert body["retryable"] is False
    assert body["error"] == "包文件过大"  # compatibility with older frontends


def _payload(plugin_id: str = "demo") -> SimpleNamespace:
    return SimpleNamespace(
        plugin_id=plugin_id,
        version="2.0.0",
        expected_plugin_toml_id=plugin_id,
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        payload_hash="",
        channel="stable",
        published_at="",
    )


def _entry(
    plugin_id: str = "demo",
    package_id: str = "",
    *,
    profile_dir: str = "",
    updated_at: str = "",
    version: str = "",
    channel: str = "market",
) -> SimpleNamespace:
    return SimpleNamespace(
        root_id="user",
        channel=channel,
        removed=False,
        plugin_id=plugin_id,
        directory_name=plugin_id,
        source_detail=SimpleNamespace(version=version, package_sha256="") if version else None,
        package_id=package_id,
        profile_dir=profile_dir,
        updated_at=updated_at,
    )


def test_market_install_request_normalizes_legacy_rename_conflict_policy() -> None:
    request = market_bridge.MarketInstallRequest(
        plugin_id="demo",
        version="1.0.0",
        package_url="https://example.com/demo.neko-plugin",
        package_sha256="a" * 64,
        on_conflict="rename",
    )

    assert request.on_conflict == "fail"


def test_market_override_records_canonical_package_url() -> None:
    canonical_url = "https://github.com/example/demo/releases/download/v1.0.0/demo.neko-plugin"
    request = market_bridge.MarketInstallRequest(
        plugin_id="demo",
        version="1.0.0",
        package_url=f"https://cdn.gh-proxy.org/{canonical_url}",
        canonical_package_url=canonical_url,
        package_sha256="a" * 64,
    )

    override = market_bridge._build_market_override(request, mode="install")

    assert override["market_detail"]["package_url"] == canonical_url


def test_market_override_threads_only_server_verified_manual_takeover_evidence() -> None:
    request = market_bridge.MarketInstallRequest(
        plugin_id="demo",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        mode="upgrade",
        verified_manual_snapshot_sha256="b" * 64,
    )

    override = market_bridge._build_market_override(request, mode="upgrade")

    assert override["manual_takeover_snapshot_sha256"] == "b" * 64


@pytest.mark.asyncio
async def test_market_builtin_override_requires_current_preflight_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"
    manifest = builtin_root / "demo" / "plugin.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    user_root.mkdir()

    async def authoritative_release(_payload: object) -> dict[str, object]:
        return {
            "plugin_market_id": "market-demo",
            "version": "2.0.0",
            "channel": "stable",
            "package_url": "https://example.invalid/demo.neko-plugin",
            "package_sha256": "a" * 64,
            "payload_hash": None,
            "published_at": None,
        }

    monkeypatch.setattr(
        market_bridge,
        "_fetch_authoritative_market_override_release",
        authoritative_release,
    )
    monkeypatch.setattr(
        market_bridge.PluginCliPathPolicy,
        "from_settings",
        classmethod(
            lambda cls: SimpleNamespace(
                builtin_plugins_root=builtin_root,
                user_plugins_root=user_root,
            )
        ),
    )
    payload = market_bridge.MarketInstallRequest(
        plugin_id="market-demo",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        mode="override_builtin",
    )
    bridge_token = market_bridge.get_bridge_token()

    with pytest.raises(HTTPException) as missing_info:
        await market_bridge.market_install(payload, token=bridge_token)
    assert missing_info.value.status_code == 409
    assert missing_info.value.detail["code"] == "override_confirmation_required"

    confirmation = await market_bridge.market_override_confirmation(
        payload,
        token=bridge_token,
    )
    assert confirmation.current_version == "1.0.0"
    assert confirmation.target_version == "2.0.0"
    assert len(confirmation.confirmation_token) == 64

    manifest.write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.1"\n',
        encoding="utf-8",
    )
    stale_payload = payload.model_copy(
        update={"confirmation_token": confirmation.confirmation_token},
    )
    with pytest.raises(HTTPException) as stale_info:
        await market_bridge.market_install(stale_payload, token=bridge_token)
    assert stale_info.value.status_code == 409
    assert stale_info.value.detail["code"] == "override_confirmation_changed"

    fresh_confirmation = await market_bridge.market_override_confirmation(
        payload,
        token=bridge_token,
    )

    dispatched_payloads: list[object] = []

    async def finish_task(_task_id: str, dispatched_payload: object) -> None:
        dispatched_payloads.append(dispatched_payload)
        return None

    monkeypatch.setattr(market_bridge, "_execute_install", finish_task)
    accepted = await market_bridge.market_install(
        payload.model_copy(
            update={"confirmation_token": fresh_confirmation.confirmation_token},
        ),
        token=bridge_token,
    )
    await market_bridge._task_workers[accepted.task_id]
    # An anonymous request is not a retry and still needs current confirmation,
    # even while the same plugin has an active task.
    with pytest.raises(HTTPException) as missing_confirmation:
        await market_bridge.market_install(payload, token=bridge_token)
    assert missing_confirmation.value.detail["code"] == "override_confirmation_required"
    market_bridge._task_workers.pop(accepted.task_id, None)
    market_bridge._tasks.pop(accepted.task_id, None)

    assert accepted.status == "pending"
    assert len(dispatched_payloads) == 1
    assert (
        getattr(dispatched_payloads[0], "verified_builtin_manifest_sha256", None)
        == fresh_confirmation.builtin_manifest_sha256
    )


@pytest.mark.asyncio
async def test_market_manual_takeover_requires_current_bound_confirmation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_root = tmp_path / "user"
    plugin_dir = user_root / "demo"
    plugin_dir.mkdir(parents=True)
    manifest = plugin_dir / "plugin.toml"
    manifest.write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    code = plugin_dir / "main.py"
    code.write_text("VALUE = 1\n", encoding="utf-8")
    entry = _entry(
        "demo",
        updated_at="2026-08-29T00:00:00Z",
        channel="manual",
    )
    manager = SimpleNamespace(
        is_degraded=False,
        find_active_user_entry=lambda _plugin_id: entry,
    )

    async def authoritative_release(_payload: object) -> dict[str, object]:
        return {
            "plugin_market_id": "market-demo",
            "version": "2.0.0",
            "channel": "stable",
            "package_url": "https://example.invalid/demo.neko-plugin",
            "package_sha256": "a" * 64,
            "payload_hash": None,
            "published_at": None,
        }

    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        market_bridge,
        "_fetch_authoritative_market_override_release",
        authoritative_release,
    )
    monkeypatch.setattr(
        market_bridge.PluginCliPathPolicy,
        "from_settings",
        classmethod(
            lambda cls: SimpleNamespace(
                builtin_plugins_root=tmp_path / "builtin",
                user_plugins_root=user_root,
            )
        ),
    )
    payload = market_bridge.MarketInstallRequest(
        plugin_id="market-demo",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        mode="upgrade",
    )
    bridge_token = market_bridge.get_bridge_token()

    with pytest.raises(HTTPException) as missing_info:
        await market_bridge.market_install(payload, token=bridge_token)
    assert missing_info.value.detail["code"] == "manual_takeover_confirmation_required"

    manifest.write_text(
        '[plugin]\nid = "other-plugin"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    with pytest.raises(HTTPException) as identity_info:
        await market_bridge.market_manual_takeover_confirmation(
            payload,
            token=bridge_token,
        )
    assert identity_info.value.detail["code"] == "manual_takeover_source_changed"
    manifest.write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )

    confirmation = await market_bridge.market_manual_takeover_confirmation(
        payload,
        token=bridge_token,
    )
    assert confirmation.current_version == "1.0.0"
    assert len(confirmation.confirmation_token) == 64

    code.write_text("VALUE = 2\n", encoding="utf-8")
    with pytest.raises(HTTPException) as stale_info:
        await market_bridge.market_install(
            payload.model_copy(
                update={"confirmation_token": confirmation.confirmation_token},
            ),
            token=bridge_token,
        )
    assert stale_info.value.detail["code"] == "manual_takeover_plan_changed"

    fresh = await market_bridge.market_manual_takeover_confirmation(
        payload,
        token=bridge_token,
    )
    dispatched_payloads: list[object] = []

    async def finish_task(_task_id: str, dispatched_payload: object) -> None:
        dispatched_payloads.append(dispatched_payload)

    monkeypatch.setattr(market_bridge, "_execute_install", finish_task)
    accepted = await market_bridge.market_install(
        payload.model_copy(update={"confirmation_token": fresh.confirmation_token}),
        token=bridge_token,
    )
    await market_bridge._task_workers[accepted.task_id]
    market_bridge._task_workers.pop(accepted.task_id, None)
    task = market_bridge._tasks.pop(accepted.task_id)

    assert len(dispatched_payloads) == 1
    assert (
        getattr(dispatched_payloads[0], "verified_manual_snapshot_sha256", None)
        == fresh.manual_snapshot_sha256
    )

    # Another window finished taking ownership after this window confirmed.
    entry = _entry("demo", version="3.0.0", channel="market")
    with pytest.raises(market_bridge._TaskError) as changed:
        await market_bridge._do_upgrade(task, dispatched_payloads[0], {})
    assert changed.value.code == "plugin_upgrade_plan_changed"
    with pytest.raises(HTTPException) as stale:
        await market_bridge.market_install(
            payload.model_copy(update={"confirmation_token": fresh.confirmation_token}),
            token=bridge_token,
        )
    assert stale.value.status_code == 409
    assert stale.value.detail["code"] == "manual_takeover_plan_changed"
    assert len(dispatched_payloads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["upgrade", "reinstall"])
async def test_legacy_market_upgrade_matches_market_record_id_without_expected_plugin_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"
    builtin_root.mkdir()
    user_root.mkdir()
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root),
    )
    manager.record_market_install(
        root_id="user",
        directory_name="runtime-demo",
        plugin_id="runtime-demo",
        market_detail={
            "plugin_market_id": "market-record-42",
            "version": "1.0.0",
            "package_url": "https://example.invalid/demo-v1.neko-plugin",
            "channel": "stable",
            "package_sha256": "a" * 64,
            "payload_hash": None,
            "published_at": "2026-08-29T00:00:00.000000Z",
        },
    )
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    dispatched_payloads: list[market_bridge.MarketInstallRequest] = []

    async def finish_task(
        _task_id: str,
        dispatched_payload: market_bridge.MarketInstallRequest,
    ) -> None:
        dispatched_payloads.append(dispatched_payload)

    monkeypatch.setattr(market_bridge, "_execute_install", finish_task)
    payload = market_bridge.MarketInstallRequest(
        plugin_id="market-record-42",
        version="2.0.0",
        package_url="https://example.invalid/demo-v2.neko-plugin",
        package_sha256="b" * 64,
        mode=mode,
    )

    accepted = await market_bridge.market_install(
        payload,
        token=market_bridge.get_bridge_token(),
    )
    await market_bridge._task_workers[accepted.task_id]
    market_bridge._task_workers.pop(accepted.task_id, None)
    market_bridge._tasks.pop(accepted.task_id, None)

    assert len(dispatched_payloads) == 1
    assert dispatched_payloads[0].expected_plugin_toml_id is None


@pytest.mark.asyncio
async def test_market_install_discards_caller_verified_fields_before_queueing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MutableManager:
        def __init__(self) -> None:
            self.current = _entry("demo", channel="market")
            self.is_degraded = False

        def find_active_user_entry(self, _plugin_ref: str) -> SimpleNamespace:
            return self.current

    manager = MutableManager()
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    dispatched_payloads: list[market_bridge.MarketInstallRequest] = []

    async def finish_task(
        _task_id: str,
        dispatched_payload: market_bridge.MarketInstallRequest,
    ) -> None:
        dispatched_payloads.append(dispatched_payload)

    monkeypatch.setattr(market_bridge, "_execute_install", finish_task)
    payload = market_bridge.MarketInstallRequest(
        plugin_id="demo",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        mode="upgrade",
        verified_builtin_manifest_sha256="b" * 64,
        verified_manual_snapshot_sha256="c" * 64,
    )
    assert payload.verified_manual_snapshot_sha256 == "c" * 64

    accepted = await market_bridge.market_install(
        payload,
        token=market_bridge.get_bridge_token(),
    )
    await market_bridge._task_workers[accepted.task_id]
    market_bridge._task_workers.pop(accepted.task_id, None)
    market_bridge._tasks.pop(accepted.task_id, None)

    queued_payload = dispatched_payloads[0]
    assert queued_payload.verified_builtin_manifest_sha256 is None
    assert queued_payload.verified_manual_snapshot_sha256 is None

    manager.current = _entry("demo", channel="manual")
    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, queued_payload, {})
    assert exc_info.value.code == "manual_takeover_confirmation_required"


@pytest.mark.asyncio
async def test_market_builtin_override_rejects_caller_hash_not_in_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = market_bridge.MarketInstallRequest(
        plugin_id="42",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://attacker.invalid/demo.neko-plugin",
        canonical_package_url="https://attacker.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        channel="stable",
        mode="override_builtin",
    )

    class FakeAsyncClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def __aenter__(self) -> "FakeAsyncClient":
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def get(self, url: str, **_kwargs: object) -> object:
            request = load_httpx().Request("GET", url)
            return load_httpx().Response(
                200,
                request=request,
                json=[
                    {
                        "version": "2.0.0",
                        "channel": "stable",
                        "package_url": "https://market.invalid/demo.neko-plugin",
                        "package_sha256": "b" * 64,
                        "payload_hash": None,
                        "created_at": "2026-08-26T00:00:00Z",
                    }
                ],
            )

    monkeypatch.setattr(load_httpx(), "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(market_bridge, "MARKET_API_URL", "https://market.invalid")

    with pytest.raises(HTTPException) as exc_info:
        await market_bridge._fetch_authoritative_market_override_release(payload)

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "market_release_mismatch"


@pytest.mark.asyncio
async def test_market_builtin_override_routes_verified_package_to_source_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package_path = tmp_path / "study_companion.neko-plugin"
    package_path.write_bytes(b"verified package")
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", AsyncMock(side_effect=lambda request: (request, {})))
    payload = market_bridge.MarketInstallRequest(
        plugin_id="study_companion",
        expected_plugin_toml_id="study_companion",
        version="0.1.6",
        package_url="https://example.invalid/study_companion.neko-plugin",
        package_sha256=hashlib.sha256(package_path.read_bytes()).hexdigest(),
        mode="override_builtin",
        verified_builtin_manifest_sha256="f" * 64,
    )
    calls: list[dict[str, Any]] = []

    monkeypatch.setattr(
        market_bridge,
        "_download_package",
        lambda _url, _task: _async_value(package_path),
    )
    monkeypatch.setattr(
        market_bridge,
        "_verify_downloaded_package_with_fallback",
        lambda *_args, **_kwargs: _async_value((package_path, "passed")),
    )
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    async def upload_and_install(**kwargs: Any) -> dict[str, object]:
        calls.append(kwargs)
        return {
            "upload": {},
            "unpack": {"operation": "override_builtin", "restarted": True},
            "install": {"channel": "market"},
        }

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(upload_and_install=upload_and_install),
    )

    task: dict[str, Any] = {}
    await market_bridge._do_install(task, payload, {})

    assert calls[0]["install_source_override"]["mode"] == "override_builtin"
    assert calls[0]["install_source_override"]["override_confirmation"] == {
        "builtin_manifest_sha256": "f" * 64,
    }
    assert task["result"]["operation"] == "override_builtin"
    assert task["result"]["restarted"] is True
    assert task["result"]["install"]["operation"] == "override_builtin"


def _configure_paths(
    monkeypatch: pytest.MonkeyPatch,
    *,
    plugins_root: Path,
    profiles_root: Path,
    entry: SimpleNamespace | None = None,
) -> None:
    # Replacement tests use local archives. Catalogue-specific tests supply
    # their own binding after setting up the filesystem.
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", AsyncMock(side_effect=lambda request: (request, {})))
    policy = SimpleNamespace(
        user_plugins_root=plugins_root,
        builtin_plugins_root=plugins_root.parent / "builtin",
        package_profiles_root=profiles_root,
        package_artifacts_root=plugins_root.parent / "packages",
    )
    monkeypatch.setattr(
        market_bridge.PluginCliPathPolicy,
        "from_settings",
        classmethod(lambda cls: policy),
    )
    monkeypatch.setattr(
        market_bridge,
        "get_install_source_manager",
        lambda: SimpleNamespace(
            is_degraded=False,
            find_active_market_entry=lambda plugin_id: entry or _entry(plugin_id),
            find_active_user_entry=lambda plugin_id: entry or _entry(plugin_id),
        ),
    )
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda path: SimpleNamespace(package_id="demo", plugins=[SimpleNamespace(plugin_id="demo")]),
    )


@pytest.mark.parametrize(
    ("decision", "expected_status", "expected_error"),
    [
        ("confirm", "completed", None),
        ("large_locks", "completed", None),
        ("large_lock_header_unknown", "completed", None),
        ("manifest_config_changed", "completed", None),
        ("release_metadata_updated", "completed", None),
        ("cancel", "canceled", "install_cancelled"),
        ("cancel_during_recheck", "canceled", "install_cancelled"),
        ("expire", "failed", "plugin_upgrade_preview_expired"),
        ("late_confirm", "canceled", "install_cancelled"),
        ("entry_changed", "failed", "plugin_upgrade_plan_changed"),
        ("metadata_changed", "failed", "plugin_upgrade_plan_changed"),
        ("large_lock_tail_changed", "failed", "plugin_upgrade_plan_changed"),
        ("permission_changed", "failed", "plugin_upgrade_plan_changed"),
        ("archive_changed", "failed", "package_hash_mismatch"),
        ("release_withdrawn", "failed", "market_release_mismatch"),
    ],
)
async def test_market_upgrade_preview_holds_the_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    decision: str, expected_status: str, expected_error: str | None,
) -> None:
    plugins_root = tmp_path / "plugins"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    installed_manifest = (
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n'
        '[permissions.ask]\n"system.network:connect" = { reason = "fetch", hosts = ["old.example"] }\n'
        '"system.fs:read" = { reason = "read data" }\n'
    )
    (plugin_dir / "plugin.toml").write_text(installed_manifest, encoding="utf-8")
    # Model a valid lock with lots of metadata after its top-level Python requirement.
    padding = b"# lock metadata\n" * 150_000 if decision.startswith("large_lock") else b""
    lock_tail = b""
    if padding:
        lock_tail = b'\n[[package]]\nname = "demo"\nversion = "2.0.0"\n' + padding
    installed_lock = plugin_dir / "uv.lock"
    installed_lock.write_bytes(b'version = 1\nrequires-python = ">=3.11"\n' + lock_tail)
    candidate_lock = b'version = 1\nrequires-python = ">=100"\n' + lock_tail
    if decision == "large_lock_header_unknown":
        candidate_lock = padding + candidate_lock
    package = tmp_path / "demo.neko-plugin"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.toml", 'id = "demo"\nversion = "2.0.0"\npackage_type = "plugin"\n')
        archive.writestr(
            "payload/plugins/demo/plugin.toml",
            DEMO_MANIFEST_V2
            + '[permissions.require]\n"system.network:connect" = { reason = "fetch", hosts = ["new.example"] }\n'
            + '[permissions.ask]\n"plugin_sdk.models:invoke" = { reason = "generate text" }\n',
        )
        archive.writestr("payload/plugins/demo/uv.lock", candidate_lock)

    real_inspect = market_bridge._inspect_package_sync
    entry = _entry(version="1.0.0")
    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=tmp_path / "profiles", entry=entry)
    monkeypatch.setattr(market_bridge, "_inspect_package_sync", real_inspect)
    monkeypatch.setattr(market_bridge, "_tasks", {})
    monkeypatch.setattr(market_bridge, "_task_workers", {})
    monkeypatch.setattr(market_bridge, "_download_package", AsyncMock(return_value=package))
    bind_permission = Mock()
    monkeypatch.setattr(market_bridge, "bind_entry_permission_source", bind_permission)
    monkeypatch.setattr(market_bridge, "notify_install_committed_async", AsyncMock())
    monkeypatch.setattr(market_bridge, "_report_market_install_best_effort", AsyncMock())
    replacement = AsyncMock(return_value=InstallTransactionResult(
        plugin_id="demo",
        rel_code_path=".g/12345678/demo",
        plugin_dir=plugins_root / ".g/12345678/demo",
        old_rel_code_path="demo",
        vendor_key=None,
        restarted=True,
        rollback_status="not_needed",
        payload_result={},
    ))
    monkeypatch.setattr(PluginInstallationTransaction, "install_or_replace", replacement)
    build_override = Mock(wraps=market_bridge._build_market_override)
    monkeypatch.setattr(market_bridge, "_build_market_override", build_override)

    ready = asyncio.Event()
    set_stage = market_bridge._set_task_stage

    def signal_preview(task, **kwargs):
        set_stage(task, **kwargs)
        if kwargs["status"] == "awaiting_confirmation":
            ready.set()

    monkeypatch.setattr(market_bridge, "_set_task_stage", signal_preview)
    if decision == "expire":
        monkeypatch.setattr(_market_bridge_install, "_UPGRADE_CONFIRMATION_TIMEOUT", 0)

    recheck_started = asyncio.Event()
    finish_recheck = asyncio.Event()
    updated_url = "https://market.test/moved-demo.neko-plugin"

    async def bind_release(payload):
        if ready.is_set():
            if decision == "cancel_during_recheck":
                recheck_started.set()
                await finish_recheck.wait()
            if decision in ("release_withdrawn", "cancel_during_recheck"):
                raise market_bridge._TaskError(code="market_release_mismatch", message="Release withdrawn")
            if decision == "release_metadata_updated":
                return payload.model_copy(update={"canonical_package_url": updated_url}), {}
        return payload, {}

    bind = AsyncMock(side_effect=bind_release)
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", bind)
    payload = market_bridge.MarketUpgradePreviewRequest(
        expected_current_version="1.0.0", expected_plugin_toml_id="demo",
        plugin_id="demo", mode="upgrade", version="2.0.0",
        package_url="https://market.test/demo.neko-plugin",
        package_sha256=hashlib.sha256(package.read_bytes()).hexdigest(),
    )
    token = market_bridge.get_bridge_token()
    response = await market_bridge.market_upgrade_preview(payload, token=token)
    task_id = response.task_id
    worker = market_bridge._task_workers[task_id]
    try:
        await asyncio.wait_for(ready.wait(), timeout=5)
        replacement.assert_not_called()
        bind_permission.assert_not_called()
        assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == installed_manifest
        if decision != "expire":
            status = await market_bridge.market_task_status(task_id, token=token)
            assert status.status == "awaiting_confirmation"
            preview = status.model_dump()["upgrade_preview"]
            assert (preview["current_version"], preview["target_version"]) == ("1.0.0", "2.0.0")
            assert preview["permission_changes"] == [
                {"id": "plugin_sdk.models:invoke", "change": "added"},
                {"id": "system.fs:read", "change": "removed"},
                {"id": "system.network:connect", "change": "changed"},
            ]
            assert preview["lock_changed"]
            unknown_header = decision == "large_lock_header_unknown"
            assert preview["lock_python_check_incomplete"] == unknown_header
            assert preview["excluding_python_requirement"] == (None if unknown_header else ">=100")
            with pytest.raises(HTTPException) as rejected:
                await market_bridge.confirm_market_upgrade(task_id, token="wrong-token")
            assert rejected.value.status_code == 403

        if decision == "late_confirm":
            # The deadline has passed, but the worker has yet to handle its timer.
            market_bridge._tasks[task_id]["_upgrade_deadline"] = asyncio.get_running_loop().time() - 1
            with pytest.raises(HTTPException) as expired:
                await market_bridge.confirm_market_upgrade(task_id, token=token)
            assert expired.value.status_code == 409
            assert expired.value.detail["code"] == "plugin_upgrade_preview_expired"
        if decision in ("cancel", "late_confirm"):
            await market_bridge.cancel_market_install_task(task_id, token=token)
        elif decision != "expire":
            if decision == "entry_changed":
                entry.updated_at = "changed in another window"
            elif decision == "metadata_changed":
                installed_lock.write_bytes(b'version = 1\nrequires-python = ">=3.12"\n')
            elif decision == "large_lock_tail_changed":
                with installed_lock.open("ab") as lock:
                    lock.write(b"# edited outside the Python header\n")
            elif decision == "manifest_config_changed":
                (plugin_dir / "plugin.toml").write_text(
                    installed_manifest.replace('reason = "fetch"', 'reason = "network"')
                    + '\n[config]\nshow_banner = true\n',
                    encoding="utf-8",
                )
            elif decision == "permission_changed":
                (plugin_dir / "plugin.toml").write_text(
                    installed_manifest.replace("old.example", "elsewhere.example"), encoding="utf-8",
                )
            elif decision == "archive_changed":
                package.write_bytes(b"changed since preview")
            await market_bridge.confirm_market_upgrade(task_id, token=token)
            if decision == "cancel_during_recheck":
                await asyncio.wait_for(recheck_started.wait(), timeout=5)
                await market_bridge.cancel_market_install_task(task_id, token=token)
                finish_recheck.set()

        await asyncio.wait_for(worker, timeout=5)
        status = await market_bridge.market_task_status(task_id, token=token)
        assert status.status == expected_status
        assert status.error_code == expected_error
        assert status.upgrade_preview is None
        assert not package.exists()
        assert bind.await_count == (1 if decision in ("cancel", "expire", "late_confirm") else 2)
        if expected_status == "completed":
            replacement.assert_awaited_once()
            if decision == "release_metadata_updated":
                assert build_override.call_args.args[0].canonical_package_url == updated_url
        else:
            replacement.assert_not_called()
            bind_permission.assert_not_called()
        with pytest.raises(HTTPException) as stale:
            await market_bridge.confirm_market_upgrade(task_id, token=token)
        assert stale.value.status_code == 409
    finally:
        if not worker.done():
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.parametrize("mode", ["install", "override_builtin", "upgrade", "reinstall"])
async def test_withdrawal_during_direct_download_prevents_writes(tmp_path, monkeypatch, mode):
    root = tmp_path / "plugins"
    plugin = root / "demo"
    plugin.mkdir(parents=True)
    manifest = plugin / "plugin.toml"
    manifest.write_text('[plugin]\nid="demo"\nversion="1.0.0"\n', encoding="utf-8")
    _configure_paths(monkeypatch, plugins_root=root, profiles_root=tmp_path / "profiles", entry=_entry(version="1.0.0"))
    package = tmp_path / "demo.neko-plugin"
    package.write_bytes(b"downloaded package")
    request = market_bridge.MarketInstallRequest(
        plugin_id="41", expected_plugin_toml_id="demo", mode=mode, version="2.0.0", channel="stable",
        package_url="https://market.test/demo.neko-plugin",
        package_sha256=hashlib.sha256(package.read_bytes()).hexdigest(),
    )
    events = []

    async def bind(payload):
        events.append("check")
        if "download" in events:
            raise market_bridge._TaskError(code="market_release_mismatch", message="Release withdrawn")
        return payload, {}

    async def download(*args):
        events.append("download")
        return package

    task = {"task_id": "direct", "cancel_requested": False}
    write = AsyncMock(side_effect=AssertionError("withdrawn package reached a write"))
    monkeypatch.setattr(market_bridge, "_tasks", {"direct": task})
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", bind)
    monkeypatch.setattr(market_bridge, "_download_package", download)
    monkeypatch.setattr(market_bridge, "_replace_market_plugin_transaction", write)
    monkeypatch.setattr(market_bridge, "get_plugin_cli_service", AsyncMock(return_value=SimpleNamespace(upload_and_install=write)))
    await market_bridge._execute_install("direct", request)
    assert events == ["check", "download", "check"]
    assert task["status"] == "failed"
    assert task["error_code"] == "market_release_mismatch"
    write.assert_not_called()
    assert 'version="1.0.0"' in manifest.read_text(encoding="utf-8")
    assert not package.exists()


async def test_confirmed_upgrade_survives_the_waiter_timeout_race(monkeypatch: pytest.MonkeyPatch) -> None:
    task = {"task_id": "preview", "status": "verifying"}
    monkeypatch.setattr(market_bridge, "_tasks", {"preview": task})
    preview = market_bridge.MarketUpgradePreview(
        current_version="1.0.0", target_version="2.0.0", permission_changes=[],
        lock_changed=False, python_version="3.11.11", excluding_python_requirement=None,
    )

    @asynccontextmanager
    async def race_with_timeout(_deadline):
        status = await market_bridge.confirm_market_upgrade("preview", token=market_bridge.get_bridge_token())
        assert status.status == "verifying"
        yield
        # The loop delivered the timeout on the same turn as the accepted decision.
        raise TimeoutError

    monkeypatch.setattr(_market_bridge_install, "asyncio", SimpleNamespace(
        Event=asyncio.Event, get_running_loop=asyncio.get_running_loop, timeout_at=race_with_timeout,
    ))
    await _market_bridge_install._wait_for_upgrade_confirmation(task, preview)
    assert "upgrade_preview" not in task


@pytest.mark.parametrize("preview", [True, False])
async def test_market_bundle_upgrade_stops_before_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preview: bool,
) -> None:
    package = tmp_path / "demo.neko-bundle"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.toml", 'id = "demo"\nversion = "2.0.0"\npackage_type = "bundle"\n')
        for plugin_id in ("demo", "companion"):
            archive.writestr(
                f"payload/plugins/{plugin_id}/plugin.toml",
                f'[plugin]\nid = "{plugin_id}"\nversion = "2.0.0"\n',
            )

    inspect_package = market_bridge._inspect_package_sync
    _configure_paths(
        monkeypatch, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles",
        entry=_entry(package_id="demo", version="1.0.0"),
    )
    monkeypatch.setattr(market_bridge, "_inspect_package_sync", inspect_package)
    monkeypatch.setattr(market_bridge, "_tasks", {})
    monkeypatch.setattr(market_bridge, "_task_workers", {})
    monkeypatch.setattr(market_bridge, "_download_package", AsyncMock(return_value=package))
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", AsyncMock(side_effect=lambda payload: (payload, {})))
    replace = AsyncMock(side_effect=AssertionError("a multi-plugin package must not reach the replacement transaction"))
    monkeypatch.setattr(market_bridge, "_replace_market_plugin_transaction", replace)
    params = {
        "expected_plugin_toml_id": "demo", "plugin_id": "demo", "mode": "upgrade", "version": "2.0.0",
        "package_url": "https://market.test/demo.neko-bundle",
        "package_sha256": hashlib.sha256(package.read_bytes()).hexdigest(),
    }
    token = market_bridge.get_bridge_token()
    if preview:
        response = await market_bridge.market_upgrade_preview(
            market_bridge.MarketUpgradePreviewRequest(expected_current_version="1.0.0", **params), token=token,
        )
    else:
        response = await market_bridge.market_install(market_bridge.MarketInstallRequest(**params), token=token)

    task_id = response.task_id
    await asyncio.wait_for(market_bridge._task_workers[task_id], timeout=5)
    task = await market_bridge.market_task_status(task_id, token=token)
    assert task.status == "failed"
    assert task.error_code == "market_bundle_upgrade_unsupported"
    assert task.upgrade_preview is None
    replace.assert_not_called()
    assert not package.exists()


@pytest.mark.parametrize("mode", ["upgrade", "reinstall"])
async def test_direct_install_binds_the_confirmed_version_without_starting_a_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    entry = _entry(version="3.0.0")
    _configure_paths(monkeypatch, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles", entry=entry)
    monkeypatch.setattr(market_bridge, "_tasks", {})
    monkeypatch.setattr(market_bridge, "_task_workers", {})
    execute = AsyncMock()
    monkeypatch.setattr(market_bridge, "_execute_install", execute)
    payload = market_bridge.MarketInstallRequest(
        expected_current_version="1.0.0", expected_plugin_toml_id="demo", plugin_id="41",
        mode=mode, version="2.0.0", package_url="https://market.test/demo.neko-plugin",
        package_sha256="a" * 64,
    )
    token = market_bridge.get_bridge_token()
    with pytest.raises(HTTPException) as rejected:
        await market_bridge.market_install(payload, token=token)
    assert rejected.value.status_code == 409
    assert rejected.value.detail["code"] == "plugin_upgrade_plan_changed"
    assert not market_bridge._tasks
    execute.assert_not_called()

    # Fresh consent can explicitly authorize a downgrade. A later change must
    # still stop the worker, even if the installed version stays the same.
    confirmed = payload.model_copy(update={"expected_current_version": "3.0.0"})
    queued = await market_bridge.market_install(confirmed, token=token)
    await market_bridge._task_workers[queued.task_id]
    task = market_bridge._tasks[queued.task_id]
    assert not task.get("_requires_upgrade_preview")
    if mode == "upgrade":
        preview = market_bridge.MarketUpgradePreviewRequest(**confirmed.model_dump())
        with pytest.raises(HTTPException) as conflict:
            await market_bridge.market_upgrade_preview(preview, token=token)
        assert conflict.value.detail["code"] == "market_install_conflict"
    entry.updated_at = "later"
    with pytest.raises(market_bridge._TaskError) as changed:
        await _market_bridge_install._do_upgrade(task, confirmed, {})
    assert changed.value.code == "plugin_upgrade_plan_changed"


@pytest.mark.parametrize(
    ("recorded_version", "expected_current_version"),
    [("2.0.0", "1.0.0"), (None, "1.0.0"), ("", "1.0.0"), ("  ", "  ")],
)
async def test_market_upgrade_preview_requires_a_matching_recorded_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    recorded_version: str | None, expected_current_version: str,
) -> None:
    entry = _entry()
    if recorded_version is not None:
        entry.source_detail = SimpleNamespace(version=recorded_version)
    _configure_paths(
        monkeypatch, plugins_root=tmp_path / "plugins", profiles_root=tmp_path / "profiles",
        entry=entry,
    )
    monkeypatch.setattr(market_bridge, "_tasks", {})
    monkeypatch.setattr(market_bridge, "_task_workers", {})
    monkeypatch.setattr(market_bridge, "_execute_install", AsyncMock())
    payload = market_bridge.MarketUpgradePreviewRequest(
        expected_current_version=expected_current_version, expected_plugin_toml_id="demo",
        plugin_id="demo", mode="upgrade", version="2.0.0",
        package_url="https://market.test/demo.neko-plugin", package_sha256="a" * 64,
    )
    with pytest.raises(HTTPException) as rejected:
        await market_bridge.market_upgrade_preview(payload, token=market_bridge.get_bridge_token())
    assert rejected.value.status_code == 409
    assert rejected.value.detail["code"] == "plugin_upgrade_plan_changed"
    assert not market_bridge._tasks


@pytest.mark.parametrize(
    ("before_permissions", "after_permissions", "expected"),
    [
        ("", "[permissions]\n", "while_in_use_only"),
        ("[permissions]\n", "", "anytime_available"),
        ("[permissions]\n", "[permissions]\n", None),
        ("", "", None),
    ],
)
def test_market_upgrade_preview_preserves_the_permission_declaration_mode(
    tmp_path: Path, before_permissions: str, after_permissions: str, expected: str | None,
) -> None:
    installed_manifest = tmp_path / "plugin.toml"
    base_manifest = '[plugin]\nid = "demo"\nversion = "1.0.0"\n'
    installed_manifest.write_text(base_manifest + before_permissions, encoding="utf-8")
    before = InstalledUpgradeInputs.read(tmp_path)
    package = tmp_path / "demo.neko-plugin"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("payload/plugins/demo/plugin.toml", DEMO_MANIFEST_V2 + after_permissions)

    preview = build_upgrade_preview(
        before, package, "payload/plugins/demo", current_version="1.0.0", target_version="2.0.0",
    )

    assert preview.permission_changes == []
    assert preview.model_dump()["undeclared_permission_change"] == expected
    installed_manifest.write_text(base_manifest + after_permissions, encoding="utf-8")
    assert (InstalledUpgradeInputs.read(tmp_path) != before) is (expected is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["install", "upgrade"])
async def test_market_mutation_rejects_degraded_lock_before_download(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    manager = SimpleNamespace(is_degraded=True, degrade_reason="legacy_migration_failed")
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)

    async def unexpected_download(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("download must not start while the lock is degraded")

    monkeypatch.setattr(market_bridge, "_download_package", unexpected_download)
    payload = market_bridge.MarketInstallRequest(
        plugin_id="demo",
        expected_plugin_toml_id="demo",
        version="2.0.0",
        package_url="https://example.invalid/demo.neko-plugin",
        package_sha256="a" * 64,
        mode="install" if operation == "install" else "upgrade",
    )

    with pytest.raises(market_bridge._TaskError) as exc_info:
        if operation == "install":
            await market_bridge._do_install({}, payload, {})
        else:
            await market_bridge._do_upgrade({}, payload, {})

    assert exc_info.value.code == "install_source_read_only"
    assert exc_info.value.http_status == 503


@pytest.mark.asyncio
async def test_market_upgrade_delegates_file_replacement_to_shared_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    calls: list[dict[str, Any]] = []

    async def shared_install_or_replace(
        self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **kwargs: Any,
    ) -> InstallTransactionResult:
        calls.append({"tx": self, "request": request, **kwargs})
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=plugins_root / ".g/12345678/demo",
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    monkeypatch.setattr(
        PluginInstallationTransaction,
        "install_or_replace",
        shared_install_or_replace,
    )

    task: dict[str, Any] = {}
    await market_bridge._do_upgrade(task, _payload(), {})

    assert len(calls) == 1
    assert calls[0]["tx"].catalog.user_exec_root == plugins_root.resolve(strict=False)
    assert calls[0]["request"].plugin_id == "demo"
    assert calls[0]["request"].channel == "market"
    assert calls[0]["request"].migrate_profiles is True
    assert calls[0]["request"].displaced_rel_code_path == "demo"
    assert task["result"] == {
        "operation": "upgrade",
        "restarted": False,
        "rollback_status": "not_needed",
        "rel_code_path": ".g/12345678/demo",
    }


@pytest.mark.asyncio
async def test_market_builtin_manual_slot_uses_confirmed_takeover_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugin_cli.service import PluginCliService
    import plugin.server.application.plugin_cli.service as service_module

    manual_entry = market_bridge.LockEntry(
        root_id="user",
        directory_name="demo",
        plugin_id="demo",
        channel="manual",
        reason="user_requested",
        installed_at="2026-08-29T00:00:00.000000Z",
        updated_at="2026-08-29T00:00:00.000000Z",
        last_seen_at="2026-08-29T00:00:00.000000Z",
    )
    manager = SimpleNamespace(
        is_degraded=False,
        find_active_market_entry=lambda _plugin_id: None,
        find_active_user_entry=lambda _plugin_id: manual_entry,
    )
    monkeypatch.setattr(service_module, "get_install_source_manager", lambda: manager)

    service = PluginCliService()

    async def override_plan(**_kwargs: object) -> dict[str, object]:
        return {
            "action": "override_builtin",
            "package_id": "market-package",
            "plugin_id": "demo",
            "directory_name": "demo",
            "target_version": "2.0.0",
        }

    install_calls: list[dict[str, object]] = []

    def install_sync(**kwargs: object) -> dict[str, object]:
        install_calls.append(kwargs)
        return {"operation": "install", "plugin_id": "demo"}

    monkeypatch.setattr(service, "plan_install", override_plan)
    monkeypatch.setattr(service, "_install_sync", install_sync)

    with pytest.raises(ValueError, match="active install-source lock"):
        await service._install_market_builtin_replacement(
            package=str(tmp_path / "demo.neko-plugin"),
            profiles_root=str(tmp_path / "profiles"),
            _allow_external_profiles_root=True,
            forced_directory_name="demo",
            market_detail={
                "expected_plugin_toml_id": "demo",
                "version": "2.0.0",
                "package_sha256": "a" * 64,
            },
            actual_sha256="a" * 64,
        )

    result = await service._install_market_builtin_replacement(
        package=str(tmp_path / "demo.neko-plugin"),
        profiles_root=str(tmp_path / "profiles"),
        _allow_external_profiles_root=True,
        forced_directory_name="demo",
        market_detail={
            "expected_plugin_toml_id": "demo",
            "version": "2.0.0",
            "package_sha256": "a" * 64,
        },
        actual_sha256="a" * 64,
        manual_takeover_snapshot_sha256="b" * 64,
    )

    assert result["plugin_id"] == "demo"
    assert len(install_calls) == 1
    assert install_calls[0]["forced_directory_name"] == "demo"


@pytest.mark.asyncio
async def test_market_upgrade_holds_operation_lock_for_entire_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    entered = asyncio.Event()
    release = asyncio.Event()
    second_waiting_for_lock = asyncio.Event()
    calls: list[dict[str, Any]] = []
    acquire_attempts = 0
    original_acquire = operation_lock._PROCESS_LOCK.acquire

    async def observed_acquire(deadline: float | None = None) -> None:
        nonlocal acquire_attempts
        acquire_attempts += 1
        if acquire_attempts == 2:
            second_waiting_for_lock.set()
        # Forward the deadline unchanged. Swallowing it in the test double silently disables the lock-wait budget under test on this path.
        await original_acquire(deadline)

    monkeypatch.setattr(operation_lock._PROCESS_LOCK, "acquire", observed_acquire)

    async def blocked_install_or_replace(
        self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **kwargs: Any,
    ) -> InstallTransactionResult:
        calls.append({"tx": self, "request": request, **kwargs})
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=plugins_root / ".g/12345678/demo",
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    monkeypatch.setattr(
        PluginInstallationTransaction,
        "install_or_replace",
        blocked_install_or_replace,
    )
    first = asyncio.create_task(market_bridge._do_upgrade({}, _payload(), {}))
    await entered.wait()
    second = asyncio.create_task(market_bridge._do_upgrade({}, _payload(), {}))
    await asyncio.wait_for(second_waiting_for_lock.wait(), timeout=1)
    assert len(calls) == 1

    release.set()
    await asyncio.gather(first, second)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_market_upgrade_does_not_hold_operation_lock_while_downloading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    download_started = asyncio.Event()
    release_download = asyncio.Event()

    async def slow_download(_url: str, _task: dict[str, Any]) -> Path:
        download_started.set()
        await release_download.wait()
        return package_path

    monkeypatch.setattr(market_bridge, "_download_package", slow_download)
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        PluginInstallationTransaction,
        "install_or_replace",
        lambda _self, request, **_kwargs: _async_value(
            InstallTransactionResult(
                plugin_id=request.plugin_id,
                rel_code_path=".g/12345678/demo",
                plugin_dir=plugins_root / ".g/12345678/demo",
                old_rel_code_path="demo",
                vendor_key=None,
                restarted=False,
                rollback_status="not_needed",
                payload_result={"operation": "upgrade"},
            )
        ),
    )

    observed: list[str] = []

    @serialized_plugin_operation
    async def unrelated_operation() -> None:
        observed.append("ran")

    upgrade_task = asyncio.create_task(market_bridge._do_upgrade({}, _payload(), {}))
    await download_started.wait()
    await unrelated_operation()
    assert observed == ["ran"]

    release_download.set()
    await upgrade_task


@pytest.mark.asyncio
async def test_market_upgrade_ignores_profile_at_recorded_custom_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    custom_profile_dir = tmp_path / "custom_profiles" / "demo"
    plugin_dir.mkdir(parents=True)
    custom_profile_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")
    entry = _entry("demo", "demo", profile_dir=str(custom_profile_dir))

    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
        entry=entry,
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    calls: list[dict[str, Any]] = []
    extract_calls: list[dict[str, Any]] = []

    async def fake_install_or_replace(
        self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **kwargs: Any,
    ) -> InstallTransactionResult:
        calls.append({"tx": self, "request": request, **kwargs})
        gen_dir = plugins_root / ".g/12345678/demo"
        await kwargs["prepare_payload"](gen_dir)
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=gen_dir,
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    def fake_extract(**kwargs: Any) -> dict[str, object]:
        extract_calls.append(kwargs)
        return {"installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(kwargs["dest_dir"])}]}

    monkeypatch.setattr(
        PluginInstallationTransaction,
        "install_or_replace",
        fake_install_or_replace,
    )
    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=fake_extract),
    )
    await market_bridge._do_upgrade({}, _payload(), {})

    assert calls[0]["request"].profile_installed is False
    assert calls[0]["request"].displaced_rel_code_path == "demo"
    assert "profiles_root" not in extract_calls[0]
    assert "_allow_external_profiles_root" not in extract_calls[0]
    assert list(custom_profile_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_market_upgrade_ignores_symlinked_recorded_profile_ancestor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    symlinked_ancestor = tmp_path / "recorded_profiles"
    profile_dir = symlinked_ancestor / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("id = 'demo'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")
    entry = _entry("demo", "demo", profile_dir=str(profile_dir))

    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
        entry=entry,
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    original_is_symlink = Path.is_symlink

    def _is_symlink(path: Path) -> bool:
        return path == symlinked_ancestor or original_is_symlink(path)

    monkeypatch.setattr(Path, "is_symlink", _is_symlink)

    calls = []

    async def replace_code(
        _self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **kwargs: Any,
    ) -> InstallTransactionResult:
        calls.append({"request": request, **kwargs})
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=plugins_root / ".g/12345678/demo",
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    monkeypatch.setattr(PluginInstallationTransaction, "install_or_replace", replace_code)
    await market_bridge._do_upgrade({}, _payload(), {})
    assert calls[0]["request"].profile_installed is False
    assert calls[0]["request"].displaced_rel_code_path == "demo"


@pytest.mark.asyncio
async def test_market_upgrade_rejects_stale_lock_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_entry = _entry("demo", "demo", updated_at="2026-01-01T00:00:00Z", version="1.0.0")
    updated_entry = _entry("demo", "demo", updated_at="2026-01-02T00:00:00Z", version="2.0.0")

    class ReloadingManager:
        def __init__(self) -> None:
            self.current = first_entry
            self.load_calls = 0

        def load(self) -> None:
            self.load_calls += 1
            self.current = updated_entry

        def find_active_user_entry(self, _plugin_id: str) -> SimpleNamespace:
            return self.current

    manager = ReloadingManager()

    async def prepare_payload(_new_dir: Path) -> dict[str, object]:
        return {}

    plugin_dir = tmp_path / "plugins" / "demo"

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._replace_market_plugin_transaction(
            manager=manager,
            expected_plugin_id="demo",
            original_entry=first_entry,
            original_entry_fingerprint=market_bridge._market_entry_fingerprint(first_entry),
            installed_package_id="demo",
            plugin_dir=plugin_dir,
            layout=resolve_plugin_layout("demo", plugin_dir),
            prepare_payload=prepare_payload,
            transaction_request=InstallTransactionRequest(
                plugin_id="demo",
                channel="market",
                profile_installed=False,
            ),
        )

    assert exc_info.value.code == "plugin_upgrade_plan_changed"
    assert manager.load_calls == 1


@pytest.mark.asyncio
async def test_market_manual_takeover_revalidates_backup_after_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_dir = tmp_path / "plugins" / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        "[plugin]\nid='demo'\nversion='1.0.0'\n",
        encoding="utf-8",
    )
    sentinel = plugin_dir / "manual.py"
    sentinel.write_text("confirmed = true\n", encoding="utf-8")
    entry = _entry("demo", "demo", channel="manual", updated_at="2026-01-01T00:00:00Z")
    manager = SimpleNamespace(
        find_active_user_entry=lambda _plugin_id: entry,
        find_active_market_entry=lambda _plugin_id: None,
    )
    expected_snapshot = market_bridge.manual_takeover_snapshot_sha256(
        entry=entry,
        target_dir=plugin_dir,
    )
    async def prepare_payload(new_dir: Path) -> dict[str, object]:
        new_dir.mkdir(parents=True, exist_ok=True)
        (new_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {}

    async def is_running(_plugin_id: str) -> bool:
        return True

    async def stop(_plugin_id: str) -> None:
        sentinel.write_text("edited_during_stop = true\n", encoding="utf-8")

    async def start(_plugin_id: str) -> None:
        return None

    monkeypatch.setattr(replacement_transaction, "plugin_is_running", is_running)
    monkeypatch.setattr(replacement_transaction, "stop_plugin", stop)
    monkeypatch.setattr(replacement_transaction, "start_plugin", start)

    host_store = HostStateStore(path=tmp_path / "runtime_data" / HOST_STATE_FILENAME)
    catalog = PluginCodeCatalog(
        user_exec_root=tmp_path / "plugins",
        builtin_root=tmp_path / "builtin",
        host_state_store=host_store,
    )
    layout = resolve_plugin_layout(
        "demo",
        plugin_dir,
        storage_root=tmp_path / "runtime_data",
    )
    with pytest.raises(InstallTransactionError) as exc_info:
        await market_bridge._replace_market_plugin_transaction(
            manager=manager,
            expected_plugin_id="demo",
            original_entry=entry,
            original_entry_fingerprint=market_bridge._market_entry_fingerprint(entry),
            installed_package_id="demo",
            plugin_dir=plugin_dir,
            layout=layout,
            prepare_payload=prepare_payload,
            transaction_request=InstallTransactionRequest(
                plugin_id="demo",
                channel="market",
                profile_installed=False,
            ),
            catalog=catalog,
            host_state_store=host_store,
            manual_snapshot_sha256=expected_snapshot,
        )

    assert exc_info.value.stage == "post_stop_pre_commit"
    assert exc_info.value.rollback_status == "completed"
    assert isinstance(exc_info.value.cause, market_bridge.ServerDomainError)
    assert exc_info.value.cause.code == "MANUAL_TAKEOVER_PLAN_CHANGED"
    assert not host_store.snapshot().get("installs")
    assert not list((tmp_path / "plugins" / ".g").glob("*/demo"))
    assert sentinel.read_text(encoding="utf-8") == "edited_during_stop = true\n"


@pytest.mark.asyncio
async def test_market_manual_takeover_ignores_unowned_existing_package_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    profile_dir = profiles_root / "demo"
    plugin_dir.mkdir(parents=True)
    profile_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text(
        "[plugin]\nid='demo'\nversion='1.0.0'\n",
        encoding="utf-8",
    )
    sentinel = profile_dir / "custom.toml"
    sentinel.write_text("belongs_to_user = true\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")
    entry = _entry("demo", "demo", channel="manual")
    manager = SimpleNamespace(
        is_degraded=False,
        find_active_user_entry=lambda _plugin_id: entry,
        find_active_market_entry=lambda _plugin_id: None,
    )

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        market_bridge,
        "_download_package",
        lambda _url, _task: _async_value(package_path),
    )
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda _path: SimpleNamespace(
            package_id="demo",
            plugins=[SimpleNamespace(plugin_id="demo")],
            profile_names=["payload/profiles/default.toml"],
        ),
    )
    payload = _payload()
    payload.verified_manual_snapshot_sha256 = (
        market_bridge.manual_takeover_snapshot_sha256(
            entry=entry,
            target_dir=plugin_dir,
        )
    )

    calls = []

    async def replace_code(
        _self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **kwargs: Any,
    ) -> InstallTransactionResult:
        calls.append({"request": request, **kwargs})
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=plugins_root / ".g/12345678/demo",
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    monkeypatch.setattr(PluginInstallationTransaction, "install_or_replace", replace_code)
    await market_bridge._do_upgrade({}, payload, {})
    assert calls[0]["request"].profile_installed is False
    assert calls[0]["request"].displaced_rel_code_path == "demo"
    assert sentinel.read_text(encoding="utf-8") == "belongs_to_user = true\n"
    assert plugin_dir.is_dir()


@pytest.mark.asyncio
async def test_market_upgrade_rolls_back_code_and_leaves_package_profile_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    profile_dir = profiles_root / "demo"
    plugin_dir.mkdir(parents=True)
    profile_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    (profile_dir / "default.toml").write_text("version = 1\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda url, task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda path: None)

    def extract_then_fail(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        raise RuntimeError("install failed after promotion")

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_then_fail),
    )

    with pytest.raises(market_bridge._TaskError, match="install failed after promotion"):
        await market_bridge._do_upgrade({}, _payload(), {})

    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == "version = '1.0.0'\n"
    assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "version = 1\n"


@pytest.mark.asyncio
async def test_market_upgrade_exposes_rollback_while_files_are_being_restored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins.installation_transactions import (
        transaction as tx_module,
    )

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "stop_plugin",
        lambda _plugin_id: _async_none(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    def extract_v2(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {"installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(dest_dir)}]}

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_v2),
    )

    rollback_started = asyncio.Event()
    allow_rollback = asyncio.Event()
    start_calls = 0

    async def fail_then_pause_on_rollback(_plugin_id: str) -> None:
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            raise RuntimeError("install failed")
        rollback_started.set()
        await allow_rollback.wait()

    monkeypatch.setattr(replacement_transaction, "start_plugin", fail_then_pause_on_rollback)
    _ = tx_module

    task: dict[str, Any] = {}
    operation = asyncio.create_task(market_bridge._do_upgrade(task, _payload(), {}))
    await asyncio.wait_for(rollback_started.wait(), timeout=2)

    assert task["stage"] == "rollback"
    assert task["rollback"]["running"] is True
    assert task["rollback"]["restored"] is False

    allow_rollback.set()
    with pytest.raises(market_bridge._TaskError) as exc_info:
        await operation

    assert exc_info.value.code == "upgrade_rollback_completed"
    assert task["rollback"]["running"] is False
    assert task["rollback"]["restored"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        ServerDomainError("PLUGIN_PERMISSIONS_WRITE_FAILED", "store unavailable", 503),
        FileNotFoundError("installed plugin directory is missing"),
    ],
    ids=["task_error", "other_error"],
)
async def test_market_upgrade_refused_before_replacing_reports_no_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
) -> None:
    """The transaction can refuse before it replaces anything (here: grants
    cannot be bound). Nothing changed, so the task must not show a rollback."""
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    installs: list[dict[str, Any]] = []

    async def install(**kwargs: Any) -> dict[str, object]:
        installs.append(kwargs)
        return {}

    monkeypatch.setattr(
        plugin_cli_application, "_service", SimpleNamespace(upload_and_install=install)
    )

    def cannot_bind(_plugin_id: str, _entry: object) -> None:
        raise failure

    monkeypatch.setattr(market_bridge, "bind_entry_permission_source", cannot_bind)

    task: dict[str, Any] = {}
    expected = market_bridge._TaskError if isinstance(failure, ServerDomainError) else type(failure)
    with pytest.raises(expected):
        await market_bridge._do_upgrade(task, _payload(), {})

    assert task["rollback"] is None
    assert installs == []
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == "version = '1.0.0'\n"


@pytest.mark.asyncio
async def test_market_upgrade_preserves_install_source_error_after_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    def fail_lock_write(**_kwargs: Any) -> dict[str, object]:
        raise market_bridge.InstallSourceError("lock_write_failed", "lock is read-only")

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=fail_lock_write),
    )

    task: dict[str, Any] = {}
    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade(task, _payload(), {})

    assert exc_info.value.code == "lock_write_failed"
    assert task["rollback"]["running"] is False
    assert task["rollback"]["restored"] is True
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == "version = '1.0.0'\n"


@pytest.mark.asyncio
async def test_market_upgrade_preserves_existing_profile_files_on_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    profile_dir = profiles_root / "demo"
    plugin_dir.mkdir(parents=True)
    profile_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    (profile_dir / "default.toml").write_text("user_value = true\n", encoding="utf-8")
    (profile_dir / "custom.toml").write_text("custom = true\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda url, task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda path: None)

    def extract_v2(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {
            "installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(dest_dir)}],
        }

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_v2),
    )

    task: dict[str, Any] = {}
    await market_bridge._do_upgrade(task, _payload(), {})

    rel_code_path = task["result"]["rel_code_path"]
    assert rel_code_path.startswith(".g/")
    new_plugin_dir = plugins_root / rel_code_path
    assert (new_plugin_dir / "plugin.toml").read_text(encoding="utf-8") == DEMO_MANIFEST_V2
    assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"
    assert (profile_dir / "custom.toml").read_text(encoding="utf-8") == "custom = true\n"
    assert not (profile_dir / "new.toml").exists()


@pytest.mark.asyncio
async def test_market_upgrade_leaves_differently_named_package_profile_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin_id = "demo"
    package_id = "demo-package"
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / plugin_id
    profile_dir = profiles_root / package_id
    plugin_dir.mkdir(parents=True)
    profile_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    (profile_dir / "default.toml").write_text("user_value = true\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )
    monkeypatch.setattr(
        market_bridge,
        "get_install_source_manager",
        lambda: SimpleNamespace(
            find_active_market_entry=lambda _plugin_id: _entry(plugin_id, package_id)
        ),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda url, task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda path: None)
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda path: SimpleNamespace(package_id=package_id, plugins=[SimpleNamespace(plugin_id="demo")]),
        raising=False,
    )

    def extract_v2(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        assert profile_dir.is_dir()
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {
            "installed_plugins": [{"target_plugin_id": plugin_id, "target_dir": str(dest_dir)}],
        }

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_v2),
    )

    await market_bridge._do_upgrade({}, _payload(plugin_id), {})

    assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"
    assert not (profile_dir / "new.toml").exists()


@pytest.mark.asyncio
async def test_market_upgrade_rejects_legacy_rename_despite_stale_incoming_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    old_profile = profiles_root / "old-package"
    stale_profile = profiles_root / "new-package"
    plugin_dir.mkdir(parents=True)
    old_profile.mkdir(parents=True)
    stale_profile.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    (old_profile / "default.toml").write_text("user_value = true\n", encoding="utf-8")
    (stale_profile / "default.toml").write_text("stale = true\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(
        market_bridge,
        "get_install_source_manager",
        lambda: SimpleNamespace(find_active_market_entry=lambda _plugin_id: _entry("demo", "")),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda _path: SimpleNamespace(package_id="new-package", plugins=[SimpleNamespace(plugin_id="demo")]),
    )

    install_called = False

    async def unexpected_install(**_kwargs: Any) -> dict[str, object]:
        nonlocal install_called
        install_called = True
        return {}

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(upload_and_install=unexpected_install),
    )

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, _payload(), {})

    assert exc_info.value.code == "package_id_change"
    assert "package id changes are not supported" in str(exc_info.value)
    assert install_called is False
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == "version = '1.0.0'\n"
    assert (old_profile / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"
    assert (stale_profile / "default.toml").read_text(encoding="utf-8") == "stale = true\n"


@pytest.mark.asyncio
async def test_market_upgrade_blocks_package_id_change_and_preserves_old_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    old_profile = profiles_root / "old-package"
    plugin_dir.mkdir(parents=True)
    old_profile.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    (old_profile / "default.toml").write_text("user_value = true\n", encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(
        market_bridge,
        "get_install_source_manager",
        lambda: SimpleNamespace(
            find_active_market_entry=lambda _plugin_id: _entry("demo", "old-package")
        ),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda _path: SimpleNamespace(package_id="new-package", plugins=[SimpleNamespace(plugin_id="demo")]),
    )

    install_called = False

    async def unexpected_install(**_kwargs: Any) -> dict[str, object]:
        nonlocal install_called
        install_called = True
        return {}

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(upload_and_install=unexpected_install),
    )

    with pytest.raises(market_bridge._TaskError, match="package id changes are not supported"):
        await market_bridge._do_upgrade({}, _payload(), {})

    assert install_called is False
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == "version = '1.0.0'\n"
    assert (old_profile / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("original_channel", ["market", "manual"])
async def test_market_restart_failure_restores_previous_install_source_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    original_channel: str,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    profile_dir = profiles_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    if original_channel == "market":
        profile_dir.mkdir(parents=True)
        (profile_dir / "default.toml").write_text(
            "user_value = true\n",
            encoding="utf-8",
        )
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
    )

    builtin_root = tmp_path / "builtin"
    builtin_root.mkdir()
    (plugin_dir / "plugin.toml").write_text(
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=plugins_root,
        scanner=PluginDirectoryScanner(builtin_root, plugins_root),
    )
    if original_channel == "market":
        manager.record_market_install(
            root_id="user",
            directory_name="demo",
            plugin_id="demo",
            package_id="demo",
            market_detail={
                "plugin_market_id": "42",
                "version": "1.0.0",
                "channel": "stable",
                "package_url": "https://market.invalid/demo-1.0.0.neko-plugin",
                "package_sha256": "b" * 64,
                "payload_hash": None,
                "published_at": "2026-08-26T00:00:00Z",
            },
        )
    else:
        manager.load()
        manager.reconcile()
    old_entry = manager.find_active_user_entry("demo")
    assert old_entry is not None
    assert old_entry.channel == original_channel

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(
        market_bridge,
        "_inspect_package_sync",
        lambda _path: SimpleNamespace(
            package_id="demo",
            plugins=[SimpleNamespace(plugin_id="demo")],
            profile_names=["payload/profiles/default.toml"],
        ),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "stop_plugin",
        lambda _plugin_id: _async_none(),
    )
    monkeypatch.setattr(
        market_bridge,
        "_download_package",
        lambda _url, _task: _async_value(package_path),
    )
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    def extract_v2(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {"installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(dest_dir)}]}

    start_calls = 0

    async def fail_new_start(_plugin_id: str) -> None:
        nonlocal start_calls
        start_calls += 1
        if start_calls == 1:
            raise RuntimeError("replacement start failed")
        return None

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_v2),
    )
    monkeypatch.setattr(replacement_transaction, "start_plugin", fail_new_start)

    payload = _payload()
    if original_channel == "manual":
        payload.verified_manual_snapshot_sha256 = (
            market_bridge.manual_takeover_snapshot_sha256(
                entry=old_entry,
                target_dir=plugin_dir,
            )
        )

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, payload, {})

    assert exc_info.value.code == "upgrade_rollback_completed"
    restored_entry = manager.find_active_user_entry("demo")
    assert restored_entry is not None
    assert restored_entry.channel == original_channel
    assert restored_entry.directory_name == "demo"
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == (
        '[plugin]\nid = "demo"\nversion = "1.0.0"\n'
    )
    assert not list((plugins_root / ".g").glob("*/demo"))
    if original_channel == "market":
        assert (profile_dir / "default.toml").read_text(encoding="utf-8") == "user_value = true\n"
        assert not (profile_dir / "generated.toml").exists()
    else:
        assert not profile_dir.exists()


@pytest.mark.asyncio
async def test_market_backup_failure_reports_incomplete_when_old_plugin_cannot_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text("version = '1.0.0'\n", encoding="utf-8")
    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda plugin_id: _async_true(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "stop_plugin",
        lambda plugin_id: _async_none(),
    )
    monkeypatch.setattr(
        replacement_transaction,
        "start_plugin",
        lambda plugin_id: _async_raise(RuntimeError("old plugin restart failed")),
    )
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")
    monkeypatch.setattr(
        market_bridge,
        "_download_package",
        lambda _url, _task: _async_value(package_path),
    )
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    def extract_v2(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(DEMO_MANIFEST_V2, encoding="utf-8")
        return {"installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(dest_dir)}]}

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_v2),
    )

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, _payload(), {})

    assert exc_info.value.code == "upgrade_rollback_incomplete"


@pytest.mark.asyncio
async def test_market_builtin_override_upgrade_rejects_non_catalog_release_before_download(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    builtin_manifest = tmp_path / "builtin" / "demo" / "plugin.toml"
    plugin_dir.mkdir(parents=True)
    builtin_manifest.parent.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    builtin_manifest.write_text('[plugin]\nid = "demo"\n', encoding="utf-8")
    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )

    async def reject_release(_payload: object) -> dict[str, object]:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "market_release_mismatch",
                "message": "request does not match catalog",
            },
        )

    async def unexpected_download(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("non-catalog packages must not be downloaded")

    monkeypatch.setattr(
        market_bridge,
        "_fetch_authoritative_market_override_release",
        reject_release,
    )
    monkeypatch.setattr(market_bridge, "_download_package", unexpected_download)

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, _payload("demo"), {})

    assert exc_info.value.code == "market_release_mismatch"
    assert exc_info.value.http_status == 409


@pytest.mark.asyncio
async def test_stopped_builtin_override_upgrade_validates_runtime_and_rolls_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.server.application.plugins import lifecycle_service

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    builtin_manifest = tmp_path / "builtin" / "demo" / "plugin.toml"
    plugin_dir.mkdir(parents=True)
    builtin_manifest.parent.mkdir(parents=True)
    original_manifest = '[plugin]\nid = "demo"\nversion = "1.0.0"\n'
    (plugin_dir / "plugin.toml").write_text(original_manifest, encoding="utf-8")
    builtin_manifest.write_text(original_manifest, encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"catalog package")
    _configure_paths(
        monkeypatch,
        plugins_root=plugins_root,
        profiles_root=profiles_root,
    )
    authoritative_release = {
        "plugin_market_id": "42",
        "version": "2.0.0",
        "channel": "stable",
        "package_url": "https://market.invalid/demo.neko-plugin",
        "package_sha256": "a" * 64,
        "payload_hash": "catalog-payload",
        "published_at": "2026-08-26T00:00:00Z",
    }
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *_: "passed")
    monkeypatch.setattr(market_bridge, "_bind_market_package_hash", AsyncMock(side_effect=lambda request: (request, None)))
    monkeypatch.setattr(
        market_bridge,
        "_fetch_authoritative_market_override_release",
        lambda _payload: _async_value(authoritative_release),
    )
    monkeypatch.setattr(
        market_bridge,
        "_download_package",
        lambda _url, _task: _async_value(package_path),
    )
    monkeypatch.setattr(
        market_bridge,
        "_verify_downloaded_package_with_fallback",
        lambda *_args, **_kwargs: _async_value((package_path, "passed")),
    )
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        replacement_transaction,
        "plugin_is_running",
        lambda _plugin_id: _async_false(),
    )

    extracted_dirs: list[Path] = []

    def extract_invalid_runtime(*, dest_dir: Path, **_kwargs: Any) -> dict[str, object]:
        dest_dir.mkdir(parents=True, exist_ok=True)
        (dest_dir / "plugin.toml").write_text(
            '[plugin]\nid = "demo"\nentry = "plugin.plugins.demo:Plugin"\n',
            encoding="utf-8",
        )
        extracted_dirs.append(dest_dir)
        return {
            "installed_plugins": [{"target_plugin_id": "demo", "target_dir": str(dest_dir)}],
        }

    validation_calls: list[tuple[str, Path]] = []

    async def reject_invalid_runtime(*, plugin_id: str, config_path: Path) -> None:
        validation_calls.append((plugin_id, config_path))
        raise RuntimeError("entry class is missing")

    monkeypatch.setattr(
        plugin_cli_application,
        "_service",
        SimpleNamespace(_extract_single_plugin_into_dir_sync=extract_invalid_runtime),
    )
    monkeypatch.setattr(
        lifecycle_service.plugin_registry_service,
        "validate_plugin_runtime_source",
        reject_invalid_runtime,
    )

    with pytest.raises(market_bridge._TaskError) as exc_info:
        await market_bridge._do_upgrade({}, _payload("demo"), {})

    assert exc_info.value.code == "upgrade_rollback_completed"
    assert len(extracted_dirs) == 1
    assert extracted_dirs[0].parent.parent == plugins_root / ".g"
    assert validation_calls == [("demo", extracted_dirs[0] / "plugin.toml")]
    assert not extracted_dirs[0].exists()
    assert (plugin_dir / "plugin.toml").read_text(encoding="utf-8") == original_manifest


async def _async_none() -> None:
    return None


async def _async_true() -> bool:
    return True


async def _async_false() -> bool:
    return False


async def _async_value(value: Any) -> Any:
    return value


async def _async_raise(error: Exception) -> None:
    raise error


def _raise_permission_error() -> None:
    raise PermissionError("backup denied")


@pytest.mark.asyncio
async def test_market_full_lifecycle_install_upgrade_override_uninstall_preserves_state_and_binds_vendor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end Stage D2 lifecycle: market install -> upgrade -> builtin switch -> uninstall.

    Verifies compact ``.g/<8hex>/<id>/`` generations, external ``.v/<vendor_key>/`` reuse,
    preservation of persistent ``state_dir`` (``config/``, ``data/``, ``cache/``), and that
    profiles are never written into ``installed_dir``.
    """
    import hashlib
    from plugin import settings as plugin_settings
    from plugin.core.plugin_layout import resolve_plugin_layout
    from plugin.core.state import state
    from plugin.neko_plugin_cli.public import build_plugin
    from plugin.server.application.install_source import (
        InstallSourceManager,
        PluginDirectoryScanner,
        set_global_manager,
    )
    from plugin.server.application.plugin_cli.service import PluginCliService
    from plugin.server.application.plugins import lifecycle_service, source_switch
    from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
    from plugin.server.application.plugins.installation_transactions.transaction import (
        PluginInstallationTransaction,
    )
    from plugin.neko_plugin_cli.core.uv_lock_install import (
        lock_sha256,
        write_lock_marker,
    )
    from plugin.server.application.plugin_lock_dependencies import make_vendor_key
    from plugin.server.infrastructure import authoring_project_store

    plugin_id = "lifecycle_demo"
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "plugins"
    packages_root = tmp_path / "packages"
    profiles_root = tmp_path / "profiles"
    state_root = tmp_path / "state"
    for p in (builtin_root, user_root, packages_root, profiles_root, state_root):
        p.mkdir(parents=True, exist_ok=True)

    lock_content = 'version = 1\nrevision = 1\nrequires-python = ">=3.11"\n'

    def _build_pkg(version: str) -> tuple[Path, str]:
        import zipfile

        src = tmp_path / f"src_{version}" / plugin_id
        src.mkdir(parents=True)
        (src / "plugin.toml").write_text(
            f'[plugin]\nid = "{plugin_id}"\nname = "Lifecycle Demo"\n'
            f'version = "{version}"\ntype = "plugin"\n'
            f'entry = "plugin.plugins.{plugin_id}:Plugin"\n',
            encoding="utf-8",
        )
        (src / "__init__.py").write_text("class Plugin: pass\n", encoding="utf-8")
        (src / "pyproject.toml").write_text(
            f'[project]\nname = "{plugin_id}"\nversion = "{version}"\n'
            'dependencies = ["demo-lib==1"]\n',
            encoding="utf-8",
        )
        (src / "uv.lock").write_text(lock_content, encoding="utf-8")
        # Include dummy vendor/ during pack so offline lock check passes, then strip vendor/ + metadata.toml
        # so the resulting package is a lock-only archive relying on external .v/<vendor_key>/.
        dist = src / "vendor" / "demo_lib-1.dist-info"
        dist.mkdir(parents=True)
        (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n", encoding="utf-8")
        (src / "vendor" / "demo_lib.py").write_text("", encoding="utf-8")
        pkg = packages_root / f"{plugin_id}-{version}.neko-plugin"
        build_plugin(src, pkg, include_vendor=True)
        with zipfile.ZipFile(pkg, "r") as zin:
            kept = [
                (info, zin.read(info.filename))
                for info in zin.infolist()
                if f"/{plugin_id}/vendor/" not in info.filename and info.filename != "metadata.toml"
            ]
        with zipfile.ZipFile(pkg, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info, data in kept:
                zout.writestr(info, data)
        return pkg, hashlib.sha256(pkg.read_bytes()).hexdigest()

    v1_pkg, v1_sha = _build_pkg("1.0.0")
    v2_pkg, v2_sha = _build_pkg("2.0.0")

    monkeypatch.setattr(plugin_settings, "BUILTIN_PLUGIN_CONFIG_ROOT", builtin_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_CONFIG_ROOT", user_root)
    monkeypatch.setattr(plugin_settings, "USER_PLUGIN_PACKAGES_ROOT", packages_root)
    monkeypatch.setattr(plugin_settings, "USER_PACKAGE_PROFILES_ROOT", profiles_root)
    monkeypatch.setattr(plugin_settings, "PLUGIN_STATE_ROOT", state_root)
    monkeypatch.setattr(authoring_project_store, "list_records", lambda: [])

    manager = InstallSourceManager(
        lock_path=tmp_path / "plugins.lock.json",
        builtin_root=builtin_root,
        user_root=user_root,
        scanner=PluginDirectoryScanner(builtin_root, user_root),
    )
    set_global_manager(manager)
    monkeypatch.setattr(market_bridge, "get_install_source_manager", lambda: manager)
    monkeypatch.setattr(replacement_transaction, "plugin_is_running", lambda _pid: _async_false())
    monkeypatch.setattr(replacement_transaction, "evict_replaced_plugin_modules", lambda _pid: None)
    monkeypatch.setattr(replacement_transaction, "revoke_hot_reload_recovery", lambda _pid: None)

    service = PluginCliService()
    monkeypatch.setattr(plugin_cli_application, "_service", service)
    catalog = PluginCodeCatalog(
        user_exec_root=user_root,
        builtin_root=builtin_root,
        host_state_store=manager.host_state_store,
    )

    # Pre-seed a ready external .v/<vendor_key>/ matching lock_content so install & upgrade reuse it.
    tmp_lock_probe = tmp_path / "lock_probe"
    tmp_lock_probe.mkdir()
    (tmp_lock_probe / "uv.lock").write_text(lock_content, encoding="utf-8")
    expected_lock_sha = lock_sha256(tmp_lock_probe)
    expected_vendor_key = make_vendor_key(expected_lock_sha)
    v_dir = catalog.resolve_vendor_dir(expected_vendor_key)
    v_dir.mkdir(parents=True, exist_ok=True)
    dist = v_dir / "demo_lib-1.dist-info"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-lib\nVersion: 1\n", encoding="utf-8")
    (v_dir / "demo_lib.py").write_text("READY = True\n", encoding="utf-8")
    write_lock_marker(v_dir, expected_lock_sha)

    try:
        # 1. Fresh Market Install -> .g/<8hex>/<id>/ + binds external .v/<vendor_key>/
        install_res = await service.upload_and_install(
            filename=v1_pkg.name,
            package_path=str(v1_pkg),
            install_source_override={
                "channel": "market",
                "mode": "install",
                "market_detail": {
                    "plugin_market_id": plugin_id,
                    "version": "1.0.0",
                    "package_url": f"https://market.invalid/{v1_pkg.name}",
                    "package_sha256": v1_sha,
                    "expected_plugin_toml_id": plugin_id,
                },
            },
        )
        gen1_dir = Path(install_res["unpack"]["installed_plugins"][0]["target_dir"])
        assert gen1_dir.name == plugin_id
        assert gen1_dir.parent.parent == user_root / ".g"
        assert not (gen1_dir / "profiles").exists()
        from plugin.server.infrastructure.host_state_store import get_install_record_in_doc

        snap1 = manager.host_state_store.snapshot()
        assert get_install_record_in_doc(snap1, plugin_id)["vendor_key"] == expected_vendor_key

        # Populate persistent state_dir (config/, data/, cache/)
        layout1 = resolve_plugin_layout(plugin_id, gen1_dir, storage_root=state_root)
        state_sentinels = {
            layout1.config_path.parent / "user.toml": b"cfg = 1\n",
            layout1.data_dir / "db.bin": b"data-bytes",
            layout1.cache_dir / "cache.bin": b"cache-bytes",
        }
        for path, data in state_sentinels.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        # 2. Market Upgrade v1 -> v2 (new .g/<8hex>/<id>/, preserves state_dir & external .v/)
        monkeypatch.setattr(market_bridge, "_bind_market_package_hash", AsyncMock(side_effect=lambda request: (request, {})))
        monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(v2_pkg))
        monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *a, **k: "passed")
        monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _p: None)
        upgrade_task: dict[str, Any] = {}
        await market_bridge._do_upgrade(
            upgrade_task,
            market_bridge.MarketInstallRequest(
                plugin_id=plugin_id,
                expected_plugin_toml_id=plugin_id,
                package_url=f"https://market.invalid/{v2_pkg.name}",
                package_sha256=v2_sha,
                version="2.0.0",
                mode="upgrade",
            ),
            {},
        )
        gen2_dir = catalog.resolve_active_dir(plugin_id, include_projects=False)
        assert gen2_dir is not None
        assert gen2_dir != gen1_dir
        assert gen2_dir.name == plugin_id
        assert gen2_dir.parent.parent == user_root / ".g"
        assert 'version = "2.0.0"' in (gen2_dir / "plugin.toml").read_text(encoding="utf-8")
        assert not (gen2_dir / "profiles").exists()
        snap2 = manager.host_state_store.snapshot()
        assert get_install_record_in_doc(snap2, plugin_id)["vendor_key"] == expected_vendor_key
        for path, data in state_sentinels.items():
            assert path.read_bytes() == data

        # 3. Uninstall user install -> state_dir preserved
        uninstall_tx = PluginInstallationTransaction(
            catalog=catalog,
            host_state_store=manager.host_state_store,
            is_running=lambda _pid: _async_false(),
            evict_modules=lambda _pid: None,
            revoke_hot_reload_recovery=lambda _pid: None,
        )
        uninstall_res = await uninstall_tx.uninstall(
            plugin_id,
            config_path=gen2_dir / "plugin.toml",
            verify_ownership=True,
        )
        assert uninstall_res.plugin_id == plugin_id
        assert catalog.resolve_active_dir(plugin_id, include_projects=False) is None
        for path, data in state_sentinels.items():
            assert path.read_bytes() == data

        # 4. Builtin -> Market Override Switch -> new .g/<8hex>/<id>/ + state_dir preserved
        builtin_dir = builtin_root / plugin_id
        builtin_dir.mkdir(parents=True)
        (builtin_dir / "plugin.toml").write_text(
            f'[plugin]\nid = "{plugin_id}"\nname = "Builtin"\nversion = "0.5.0"\ntype = "plugin"\n'
            f'entry = "plugin.plugins.{plugin_id}:Plugin"\n',
            encoding="utf-8",
        )
        (builtin_dir / "__init__.py").write_text("class Plugin: pass\n", encoding="utf-8")

        async def refresh_registry() -> dict[str, object]:
            active = catalog.resolve_active_dir(plugin_id, include_projects=False) or builtin_dir
            with state.acquire_plugins_write_lock():
                state.plugins[plugin_id] = {"config_path": str(active / "plugin.toml"), "status": "stopped"}
            return {"ok": True}

        monkeypatch.setattr(lifecycle_service.plugin_registry_service, "refresh_registry", refresh_registry)
        monkeypatch.setattr(replacement_transaction, "plugin_is_running", lambda _pid: _async_false())
        override_res = await service.install_builtin_override(
            package=str(v2_pkg),
            market_override={
                "channel": "market",
                "mode": "override_builtin",
                "override_confirmation": {
                    "builtin_manifest_sha256": hashlib.sha256(
                        (builtin_dir / "plugin.toml").read_bytes()
                    ).hexdigest(),
                },
                "market_detail": {
                    "plugin_market_id": plugin_id,
                    "version": "2.0.0",
                    "package_url": f"https://market.invalid/{v2_pkg.name}",
                    "package_sha256": v2_sha,
                    "expected_plugin_toml_id": plugin_id,
                },
            },
        )
        gen3_dir = Path(override_res["installed_plugins"][0]["target_dir"])
        assert gen3_dir.name == plugin_id
        assert gen3_dir.parent.parent == user_root / ".g"
        assert not (gen3_dir / "profiles").exists()
        for path, data in state_sentinels.items():
            assert path.read_bytes() == data
    finally:
        set_global_manager(None)
        with state.acquire_plugins_write_lock():
            state.plugins.pop(plugin_id, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "incoming_version", "expected_previous"),
    [
        ("reinstall", "2.0.0", "1.0.0"),
        ("upgrade", "2.0.0", "1.0.0"),
        ("upgrade", "3.0.0", "2.0.0"),
    ],
)
async def test_market_reinstall_and_same_version_upgrade_preserve_previous_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    incoming_version: str,
    expected_previous: str,
) -> None:
    from plugin.server.application.install_source.models import LockEntry, SourceDetailMarket

    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\nversion = "2.0.0"\n', encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    entry = LockEntry(
        root_id="user",
        directory_name="demo",
        plugin_id="demo",
        package_id="demo",
        channel="market",
        reason="user_requested",
        installed_at="2026-08-29T00:00:00.000000Z",
        updated_at="2026-08-29T00:00:00.000000Z",
        last_seen_at="2026-08-29T00:00:00.000000Z",
        source_detail=SourceDetailMarket(
            plugin_market_id="demo",
            version="2.0.0",
            package_url="https://example.invalid/demo-2.0.0.neko-plugin",
            package_sha256="a" * 64,
            payload_hash=None,
            channel="stable",
            published_at="2026-08-29T00:00:00.000000Z",
            previous_version="1.0.0",
        ),
    )
    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root, entry=entry)
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    captured_requests: list[InstallTransactionRequest] = []

    async def capture_replace(
        _self: PluginInstallationTransaction,
        request: InstallTransactionRequest,
        **_kwargs: Any,
    ) -> InstallTransactionResult:
        captured_requests.append(request)
        return InstallTransactionResult(
            plugin_id=request.plugin_id,
            rel_code_path=".g/12345678/demo",
            plugin_dir=plugins_root / ".g/12345678/demo",
            old_rel_code_path="demo",
            vendor_key=None,
            restarted=False,
            rollback_status="not_needed",
            payload_result={"operation": "upgrade"},
        )

    monkeypatch.setattr(PluginInstallationTransaction, "install_or_replace", capture_replace)
    payload = _payload()
    payload.version = incoming_version
    payload.mode = mode
    await _market_bridge_install._do_upgrade(
        {},
        payload,
        {},
        record_as_reinstall=(mode == "reinstall"),
    )

    assert len(captured_requests) == 1
    assert captured_requests[0].source_detail["previous_version"] == expected_previous


@pytest.mark.asyncio
async def test_market_upgrade_normalizes_cause_code_to_lowercase_on_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    plugin_dir.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\nversion = "1.0.0"\n', encoding="utf-8")
    package_path = tmp_path / "demo.neko-plugin"
    package_path.write_bytes(b"package")

    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)

    async def fail_with_uppercase_domain_error(**_kwargs: Any) -> InstallTransactionResult:
        raise InstallTransactionError(
            stage="post_stop_pre_commit",
            rollback_status="completed",
            cause=ServerDomainError(
                code="MANUAL_TAKEOVER_PLAN_CHANGED",
                message="manual plugin changed",
                status_code=409,
            ),
        )

    monkeypatch.setattr(
        market_bridge,
        "_replace_market_plugin_transaction",
        fail_with_uppercase_domain_error,
    )

    task: dict[str, Any] = {}
    with pytest.raises(market_bridge._TaskError) as exc_info:
        await _market_bridge_install._do_upgrade(task, _payload(), {})

    assert exc_info.value.code == "manual_takeover_plan_changed"
    assert task["rollback"]["cause_code"] == "manual_takeover_plan_changed"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manifest_extra", "package_version", "payload_version", "expected_code"),
    [
        ('previous_ids = ["legacy_demo"]\n', "2.0.0", "2.0.0", "override_previous_ids_not_supported"),
        ("", "1.9.0", "2.0.0", "market_release_mismatch"),
    ],
)
async def test_continues_builtin_override_rejects_previous_ids_and_version_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest_extra: str,
    package_version: str,
    payload_version: str,
    expected_code: str,
) -> None:
    plugins_root = tmp_path / "plugins"
    profiles_root = tmp_path / "profiles"
    plugin_dir = plugins_root / "demo"
    builtin_manifest = tmp_path / "builtin" / "demo" / "plugin.toml"
    plugin_dir.mkdir(parents=True)
    builtin_manifest.parent.mkdir(parents=True)
    (plugin_dir / "plugin.toml").write_text('[plugin]\nid = "demo"\nversion = "1.0.0"\n', encoding="utf-8")
    builtin_manifest.write_text('[plugin]\nid = "demo"\nversion = "0.5.0"\n', encoding="utf-8")

    package_path = tmp_path / "demo-override.neko-plugin"
    with zipfile.ZipFile(package_path, "w") as archive:
        archive.writestr(
            "manifest.toml",
            f'id = "demo"\nversion = "{package_version}"\npackage_type = "plugin"\nschema_version = "1.0"\n',
        )
        archive.writestr(
            "payload/plugins/demo/plugin.toml",
            f'[plugin]\nid = "demo"\nversion = "{package_version}"\n{manifest_extra}',
        )

    real_inspect = market_bridge._inspect_package_sync
    _configure_paths(monkeypatch, plugins_root=plugins_root, profiles_root=profiles_root)
    monkeypatch.setattr(market_bridge, "_inspect_package_sync", real_inspect)
    monkeypatch.setattr(
        market_bridge,
        "_fetch_authoritative_market_override_release",
        lambda _payload: _async_value(
            {
                "plugin_market_id": "demo",
                "version": payload_version,
                "channel": "stable",
                "package_url": "https://example.invalid/demo.neko-plugin",
                "package_sha256": "a" * 64,
                "payload_hash": None,
                "published_at": "2026-08-26T00:00:00Z",
            }
        ),
    )
    monkeypatch.setattr(market_bridge, "_download_package", lambda _url, _task: _async_value(package_path))
    monkeypatch.setattr(market_bridge, "_verify_sha256_file", lambda *args, **kwargs: "passed")
    monkeypatch.setattr(market_bridge, "_cleanup_download_file", lambda _path: None)
    monkeypatch.setattr(
        market_bridge,
        "_replace_market_plugin_transaction",
        AsyncMock(side_effect=AssertionError("invalid override package must not reach replacement")),
    )

    payload = _payload()
    payload.version = payload_version
    with pytest.raises(market_bridge._TaskError) as exc_info:
        await _market_bridge_install._do_upgrade({}, payload, {})

    assert exc_info.value.code == expected_code
