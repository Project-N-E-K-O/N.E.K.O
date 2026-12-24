"""Plan an upgrade and hand its exact reviewed archive to the replacement transaction."""

from __future__ import annotations

import asyncio
import zipfile
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plugin.core.plugin_layout import resolve_plugin_layout
from plugin.neko_plugin_cli.core.archive_utils import read_archive_toml
from plugin.server.application.install_source import (
    InstallSourceError,
    InstallSourceManager,
    LockEntry,
    SourceDetailMarket,
)
from plugin.server.application.plugin_cli.paths import PluginCliPathPolicy
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionError,
    InstallTransactionRequest,
    InstallTransactionResult,
    is_manual_takeover_entry,
)
from plugin.server.domain.errors import ServerDomainError
from plugin.server.infrastructure.host_state_store import HostStateStore, get_host_state_store

from .download import MarketArchive, _wait_for_verification_task
from .preview import InstalledUpgradeInputs, MarketUpgradePreview, build_upgrade_preview
from .source import (
    MarketInstallRequest,
    _build_market_override,
    _extract_filename,
    _find_active_user_entry,
    _market_entry_fingerprint,
    _utc_iso_now,
)
from .tasks import _TaskError, _raise_if_task_cancel_requested, _with_market_operation_status


async def wait_for_upgrade_confirmation(
    task: dict[str, Any], preview: MarketUpgradePreview,
    *, timeout_seconds: float, timeout_at: Callable[[float], AbstractAsyncContextManager[Any]],
    set_stage: Callable[..., None],
) -> None:

    _raise_if_task_cancel_requested(task)
    decision = asyncio.Event()
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    task["_upgrade_decision"] = decision
    task["_upgrade_deadline"] = deadline
    task["upgrade_preview"] = preview
    set_stage(
        task, status="awaiting_confirmation", stage="verify", progress=0.7,
        message="Upgrade preview ready for confirmation",
    )
    try:
        async with timeout_at(deadline):
            await decision.wait()
    except TimeoutError as exc:
        _raise_if_task_cancel_requested(task)
        # A valid confirmation may have set the event before the waiter resumed.
        if not decision.is_set():
            raise _TaskError(
                code="plugin_upgrade_preview_expired", message="The upgrade preview expired",
            ) from exc
    finally:
        task.pop("_upgrade_decision", None)
        task.pop("_upgrade_deadline", None)
        task.pop("upgrade_preview", None)
    _raise_if_task_cancel_requested(task)


async def recheck_confirmed_upgrade(
    task: dict[str, Any], payload: MarketInstallRequest, package_path: Path,
    *, bind_release: Callable[[MarketInstallRequest], Awaitable[tuple[MarketInstallRequest, dict[str, Any]]]],
    verify_file: Callable[[Path, str], str],
    wait_for_verification: Callable[[asyncio.Task[Any]], Awaitable[None]] = _wait_for_verification_task,
) -> tuple[MarketInstallRequest, dict[str, Any]]:

    # A release can be withdrawn while the user reviews the downloaded package.
    try:
        payload, release = await bind_release(payload)
    except _TaskError:
        _raise_if_task_cancel_requested(task)
        raise
    _raise_if_task_cancel_requested(task)
    verification = asyncio.create_task(
        asyncio.to_thread(verify_file, package_path, payload.package_sha256)
    )
    try:
        await asyncio.shield(verification)
    except asyncio.CancelledError:
        await wait_for_verification(verification)
        raise
    except (OSError, ValueError) as exc:
        _raise_if_task_cancel_requested(task)
        raise _TaskError(
            code="package_hash_mismatch", message="The verified upgrade archive changed",
        ) from exc
    _raise_if_task_cancel_requested(task)
    return payload, release


def _validate_continues_builtin_override_package(
    package_path: Path,
    inspected: Any,
    *,
    expected_version: str,
) -> str | None:
    """Validate that a builtin-override upgrade matches ``expected_version`` and has no ``previous_ids``.

    Returns the validated package version when available from the archive or
    inspection metadata, or ``None`` when a mocked non-archive test double
    omits both manifest and version metadata.
    """

    normalized_expected = str(expected_version or "").strip()
    plugins = getattr(inspected, "plugins", None) or []
    archive_path = getattr(plugins[0], "archive_path", None) if plugins else None
    manifest_version = ""
    has_manifest = False

    if isinstance(archive_path, str) and archive_path and zipfile.is_zipfile(package_path):
        member_name = f"{archive_path.rstrip('/')}/plugin.toml"
        with zipfile.ZipFile(package_path) as archive:
            manifest = read_archive_toml(archive, member_name, required=True)
        assert manifest is not None
        has_manifest = True
        plugin_table = manifest.get("plugin")
        if isinstance(plugin_table, dict):
            raw_previous_ids = plugin_table.get("previous_ids")
            if isinstance(raw_previous_ids, list) and any(
                isinstance(item, str) and item.strip()
                for item in raw_previous_ids
            ):
                raise _TaskError(
                    code="override_previous_ids_not_supported",
                    message="builtin override packages cannot declare previous_ids",
                    http_status=409,
                )
            raw_version = plugin_table.get("version")
            if isinstance(raw_version, str):
                manifest_version = raw_version.strip()

    inspected_version = getattr(inspected, "version", None)
    target_version = manifest_version or (
        inspected_version.strip() if isinstance(inspected_version, str) else ""
    )
    if has_manifest or target_version:
        if not normalized_expected or normalized_expected != target_version:
            raise _TaskError(
                code="market_release_mismatch",
                message=(
                    f"builtin override version mismatch: expected {normalized_expected!r}, "
                    f"got {target_version!r}"
                ),
                http_status=409,
            )
        return target_version
    return None



@dataclass(frozen=True, slots=True)
class _InstalledTarget:
    """The lock entry and location to revalidate after the download and preview."""

    manager: InstallSourceManager
    expected_plugin_id: str
    entry: LockEntry
    fingerprint: tuple[object, ...]
    plugin_dir: Path
    path_policy: PluginCliPathPolicy
    host_store: HostStateStore
    catalog: PluginCodeCatalog
    manual_snapshot: str
    manual_takeover: bool
    preview_requested: bool
    continues_builtin_override: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketUpgrader:
    archive: MarketArchive
    get_source_manager: Callable[[], InstallSourceManager | None]
    get_cli: Callable[[], Awaitable[Any]]
    read_plugin_id: Callable[[Path], str | None]
    inspect_package: Callable[[Path], Any]
    override_release: Callable[[MarketInstallRequest, dict[str, Any] | None], Awaitable[dict[str, object]]]
    wait_for_confirmation: Callable[[dict[str, Any], MarketUpgradePreview], Awaitable[None]]
    recheck: Callable[
        [dict[str, Any], MarketInstallRequest, Path],
        Awaitable[tuple[MarketInstallRequest, dict[str, Any]]],
    ]
    replace: Callable[..., Awaitable[InstallTransactionResult]]
    build_override: Callable[..., dict[str, Any]] = _build_market_override

    async def _target(self, task: dict[str, Any], payload: MarketInstallRequest) -> _InstalledTarget:
        requested_plugin_id = payload.plugin_id or ""
        expected_plugin_id = payload.expected_plugin_toml_id or requested_plugin_id

        _raise_if_task_cancel_requested(task)

        mgr = self.get_source_manager()
        if mgr is None:
            raise _TaskError(
                code="plugin_not_installed_for_upgrade",
                message="install source manager not initialised",
            )
        if bool(getattr(mgr, "is_degraded", False)):
            raise _TaskError(
                code="install_source_read_only",
                message="Market upgrade requires a writable install-source lock",
                http_status=503,
            )

        entry = _find_active_user_entry(mgr, expected_plugin_id)
        base_fingerprint = task.get("_upgrade_base_fingerprint")
        if base_fingerprint is not None and (entry is None or base_fingerprint != _market_entry_fingerprint(entry)):
            raise _TaskError(
                code="plugin_upgrade_plan_changed", message="The installed plugin changed before replacement",
            )
        if entry is None:
            raise _TaskError(
                code="plugin_not_installed_for_upgrade",
                message=f"plugin {expected_plugin_id!r} has no active market lock entry",
                http_status=400,
            )
        manual_takeover = is_manual_takeover_entry(entry)
        if not manual_takeover and getattr(entry, "channel", "market") != "market":
            raise _TaskError(
                code="plugin_replacement_source_unsupported",
                message="only Market or confirmed manual plugins can be replaced",
                http_status=409,
            )
        manual_snapshot_sha256 = str(
            getattr(payload, "verified_manual_snapshot_sha256", None) or ""
        ).strip()
        if manual_takeover and not manual_snapshot_sha256:
            raise _TaskError(
                code="manual_takeover_confirmation_required",
                message="manual takeover requires bound confirmation",
                http_status=409,
            )
        installed_plugin_id = entry.plugin_id
        entry_fingerprint = _market_entry_fingerprint(entry)

        path_policy = PluginCliPathPolicy.from_settings()
        mgr_store = getattr(mgr, "host_state_store", None)
        host_store = mgr_store if isinstance(mgr_store, HostStateStore) else get_host_state_store()
        catalog = PluginCodeCatalog(
            user_exec_root=path_policy.user_plugins_root,
            builtin_root=path_policy.builtin_plugins_root,
            host_state_store=host_store,
        )
        try:
            plugin_dir = catalog.resolve_rel_code_path(entry.directory_name, root_id="user")
        except ValueError as exc:
            raise _TaskError(
                code="install_failed",
                message=f"plugin directory escapes managed user root: {entry.directory_name!r}",
                http_status=400,
            ) from exc
        builtin_dir = await asyncio.to_thread(catalog.resolve_builtin_dir, installed_plugin_id)
        builtin_manifest = (
            (builtin_dir or (path_policy.builtin_plugins_root / installed_plugin_id)) / "plugin.toml"
        )
        builtin_plugin_id = await asyncio.to_thread(self.read_plugin_id, builtin_manifest)
        continues_builtin_override = builtin_plugin_id == installed_plugin_id
        return _InstalledTarget(
            manager=mgr, expected_plugin_id=expected_plugin_id, entry=entry, fingerprint=entry_fingerprint,
            plugin_dir=plugin_dir, path_policy=path_policy, host_store=host_store, catalog=catalog,
            manual_snapshot=manual_snapshot_sha256, manual_takeover=manual_takeover,
            preview_requested=bool(task.get("_requires_upgrade_preview")), continues_builtin_override=continues_builtin_override,
        )

    async def upgrade(
        self, task: dict[str, Any], payload: MarketInstallRequest, log_ctx: dict[str, Any],
        *, record_as_reinstall: bool = False, market_release: dict[str, Any] | None = None,
    ) -> None:
        target = await self._target(task, payload)
        authoritative_release = None
        if target.continues_builtin_override:
            authoritative_release = await self.override_release(payload, market_release)
        async with self.archive.acquire(task, payload, log_ctx, message="正在下载新版本...") as package_path:
            await self._check_archive_and_replace(
                task, target, package_path, payload, authoritative_release, record_as_reinstall,
            )

    async def _check_archive_and_replace(
        self, task: dict[str, Any], target: _InstalledTarget, package_path: Path,
        payload: MarketInstallRequest, authoritative_release: dict[str, object] | None,
        record_as_reinstall: bool,
    ) -> None:
        entry = target.entry
        installed_plugin_id = entry.plugin_id
        plugin_dir = target.plugin_dir
        try:
            inspected = await asyncio.to_thread(self.inspect_package, package_path)
        except Exception as exc:
            raise _TaskError(code="install_failed", message=str(exc)) from exc
        _raise_if_task_cancel_requested(task)
        plugins = inspected.plugins
        if len(plugins) > 1:
            raise _TaskError(
                code="market_bundle_upgrade_unsupported",
                message="Market replacement requires a package with a single plugin",
                retryable=False,
            )
        package_id = str(inspected.package_id).strip()
        if (
            not package_id
            or package_id in {".", ".."}
            or "/" in package_id
            or "\\" in package_id
        ):
            raise _TaskError(code="install_failed", message=f"invalid package id: {package_id!r}")

        installed_package_id = (
            package_id
            if target.manual_takeover
            else getattr(entry, "package_id", "") or installed_plugin_id
        )
        if not target.manual_takeover and package_id != installed_package_id:
            raise _TaskError(
                code="package_id_change",
                message=(
                    "plugin identity mismatch: package id changes are not supported during replacement: "
                    f"installed={installed_package_id!r} incoming={package_id!r}"
                ),
            )

        override_package_version: str | None = None
        if target.continues_builtin_override:
            override_package_version = await asyncio.to_thread(
                _validate_continues_builtin_override_package,
                package_path,
                inspected,
                expected_version=payload.version or "",
            )

        preview_inputs = None
        if target.preview_requested:
            user_plugins_root = await asyncio.to_thread(target.path_policy.user_plugins_root.resolve)
            resolved_plugin_dir = await asyncio.to_thread(plugin_dir.resolve)
            if (
                not plugins
                or plugins[0].plugin_id != installed_plugin_id
                or not await asyncio.to_thread(target.catalog.is_user_managed_code_path, plugin_dir)
                or resolved_plugin_dir != (user_plugins_root / entry.directory_name).resolve()
            ):
                raise _TaskError(
                    code="plugin_upgrade_preview_unavailable",
                    message="The package or installed directory cannot be previewed as a single plugin",
                )
            try:
                preview_inputs = await asyncio.to_thread(InstalledUpgradeInputs.read, plugin_dir)
                preview = await asyncio.to_thread(
                    build_upgrade_preview,
                    preview_inputs, package_path, plugins[0].archive_path,
                    current_version=getattr(entry.source_detail, "version", ""),
                    target_version=payload.version or inspected.version,
                )
            except (OSError, ValueError) as exc:
                raise _TaskError(
                    code="plugin_upgrade_preview_unavailable", message="Could not read upgrade metadata",
                ) from exc
            await self.wait_for_confirmation(task, preview)
            payload, market_release = await self.recheck(task, payload, package_path)
            if target.continues_builtin_override:
                authoritative_release = await self.override_release(payload, market_release)
                if override_package_version is not None:
                    authoritative_version = str(
                        authoritative_release.get("version") or payload.version or ""
                    ).strip()
                    if authoritative_version != override_package_version:
                        raise _TaskError(
                            code="market_release_mismatch",
                            message=(
                                f"builtin override version mismatch: expected {authoritative_version!r}, "
                                f"got {override_package_version!r}"
                            ),
                            http_status=409,
                        )
        request = await self._transaction_request(
            target, payload, authoritative_release, package_id, getattr(inspected, "payload_hash", None),
            record_as_reinstall=record_as_reinstall,
        )
        await self._commit(
            task, target, payload, request, package_path=package_path,
            installed_package_id=installed_package_id, preview_inputs=preview_inputs,
        )

    async def _transaction_request(
        self, target: _InstalledTarget, payload: MarketInstallRequest,
        authoritative_release: dict[str, object] | None, package_id: str, payload_hash: str | None,
        *, record_as_reinstall: bool,
    ) -> InstallTransactionRequest:
        entry = target.entry
        market_override = self.build_override(
            payload,
            mode="reinstall" if record_as_reinstall else "upgrade",
            directory_name=Path(entry.directory_name).name,
        )
        if authoritative_release is not None:
            market_detail = market_override["market_detail"]
            market_detail.update(authoritative_release)
            market_detail["expected_plugin_toml_id"] = payload.expected_plugin_toml_id

        market_detail_dict = dict(market_override["market_detail"])
        previous_version: str | None = None
        if not target.manual_takeover and isinstance(getattr(entry, "source_detail", None), SourceDetailMarket):
            old_ver = entry.source_detail.version
            incoming_ver = str(market_detail_dict.get("version") or "")
            if not record_as_reinstall and old_ver and incoming_ver and old_ver != incoming_ver:
                previous_version = old_ver
            else:
                previous_version = entry.source_detail.previous_version or None
        source_detail_for_tx: dict[str, Any] = {
            "plugin_market_id": str(market_detail_dict.get("plugin_market_id") or ""),
            "version": str(market_detail_dict.get("version") or ""),
            "channel": str(market_detail_dict.get("channel") or "stable"),
            "package_url": str(market_detail_dict.get("package_url") or ""),
            "package_sha256": str(market_detail_dict.get("package_sha256") or payload.package_sha256 or "").lower(),
            "payload_hash": market_detail_dict.get("payload_hash") or payload_hash,
            "published_at": str(market_detail_dict.get("published_at") or _utc_iso_now()),
            "previous_version": previous_version,
        }
        from plugin.server.infrastructure.autostart_approvals import (
            is_autostart_approved,
        )

        was_autostart_approved = await asyncio.to_thread(
            is_autostart_approved,
            entry.plugin_id,
        )
        return InstallTransactionRequest(
            plugin_id=entry.plugin_id,
            channel="market",
            reason="user_requested",
            source_detail=source_detail_for_tx,
            package_id=package_id,
            profile_installed=False,
            autostart_approved=was_autostart_approved,
            reset_permissions_on_channel_change=target.manual_takeover,
            migrate_profiles=True,
        )

    async def _commit(
        self, task: dict[str, Any], target: _InstalledTarget, payload: MarketInstallRequest,
        tx_request: InstallTransactionRequest, *, package_path: Path, installed_package_id: str,
        preview_inputs: InstalledUpgradeInputs | None,
    ) -> None:
        installed_plugin_id = target.entry.plugin_id
        source_detail_for_tx = tx_request.source_detail
        assert source_detail_for_tx is not None  # Always set by _transaction_request.

        async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
            cli_service = await self.get_cli()
            filename = _extract_filename(payload.package_url)
            expected_toml_id = str(payload.expected_plugin_toml_id or "").strip()
            if expected_toml_id and expected_toml_id != installed_plugin_id:
                raise ValueError(
                    f"plugin identity mismatch: Market declared '{expected_toml_id}' "
                    f"but active plugin is '{installed_plugin_id}'"
                )
            unpack_result = await asyncio.to_thread(
                cli_service._extract_single_plugin_into_dir_sync,
                package=package_path,
                dest_dir=new_plugin_dir,
                plugins_root=target.path_policy.user_plugins_root,
                expected_plugin_id=installed_plugin_id,
                expected_package_id=tx_request.package_id,
                forced_directory_name=Path(target.entry.directory_name).name,
            )
            install_dict: dict[str, Any] = {
                "channel": "market",
                "directory_name": new_plugin_dir.name,
                "plugin_id": installed_plugin_id,
                "version": source_detail_for_tx["version"],
                "package_sha256": source_detail_for_tx["package_sha256"],
                "payload_hash": unpack_result.get("payload_hash") or source_detail_for_tx["payload_hash"],
                "published_at": source_detail_for_tx["published_at"],
                "previous_version": source_detail_for_tx["previous_version"],
            }
            return {
                "upload": {
                    "name": filename,
                    "path": str(package_path),
                    "size_bytes": package_path.stat().st_size if package_path.is_file() else 0,
                },
                "unpack": unpack_result,
                "install": install_dict,
            }

        async def post_commit_validate_channel(new_plugin_dir: Path) -> None:
            if target.continues_builtin_override:
                from plugin.server.application.plugins.lifecycle_service import (
                    plugin_registry_service,
                )

                await plugin_registry_service.validate_plugin_runtime_source(
                    plugin_id=installed_plugin_id,
                    config_path=new_plugin_dir / "plugin.toml",
                )

        def mark_rollback_running() -> None:
            self.archive.set_stage(
                task,
                status="installing",
                stage="rollback",
                progress=0.9,
                message="安装失败，正在回滚...",
            )
            task["rollback"] = {
                "prepared": True,
                "restored": False,
                "running": True,
            }

        # Last cancellable point: everything below hands the plugin directory
        # to the shared installation transaction, which owns stop/backup/deploy/
        # restart. Cancelling mid-transaction would mean tearing down a partly
        # written install, so the cancel endpoint rejects the ``replace`` stage.
        _raise_if_task_cancel_requested(task)
        self.archive.set_stage(
            task,
            status="installing",
            stage="replace",
            progress=0.8,
            message="正在写入新版本...",
        )
        task["rollback"] = {"prepared": True, "restored": False}
        try:
            replacement = await self.replace(
                manager=target.manager,
                expected_plugin_id=target.expected_plugin_id,
                original_entry=target.entry,
                original_entry_fingerprint=target.fingerprint,
                installed_package_id=installed_package_id,
                plugin_dir=target.plugin_dir,
                layout=resolve_plugin_layout(installed_plugin_id, target.plugin_dir),
                prepare_payload=prepare_payload,
                transaction_request=tx_request,
                catalog=target.catalog,
                host_state_store=target.host_store,
                post_commit_validate_channel=post_commit_validate_channel,
                on_rollback_start=mark_rollback_running,
                manual_snapshot_sha256=target.manual_snapshot,
                preview_inputs=preview_inputs,
            )
        except InstallTransactionError as exc:
            rollback_ok = exc.rollback_status == "completed"
            cause_code = (
                exc.cause.code.lower()
                if isinstance(exc.cause, (InstallSourceError, ServerDomainError))
                else None
            )
            cause_message = (
                str(exc.cause.message)
                if isinstance(exc.cause, (InstallSourceError, ServerDomainError))
                else str(exc.cause)
            )
            task["rollback"] = {
                "prepared": True,
                "restored": rollback_ok,
                "running": False,
                "cause_code": cause_code,
            }
            raise _TaskError(
                code=(
                    cause_code
                    if rollback_ok and cause_code is not None
                    else "upgrade_rollback_completed"
                    if rollback_ok
                    else "upgrade_rollback_incomplete"
                ),
                message=(
                    f"升级失败已回滚: {cause_message}"
                    if rollback_ok
                    else f"升级失败且回滚未完整完成: {cause_message}"
                ),
            ) from exc
        except Exception:
            # Anything else is raised before the transaction changes a file
            # (plan changed, grants could not be bound, replacement
            # pre-checks), or by the post-commit notification, which runs no
            # rollback either: there is no rollback to report.
            task["rollback"] = None
            raise

        result = _with_market_operation_status(
            dict(replacement.payload_result),
            operation="upgrade",
            restarted=replacement.restarted,
            rollback_status=replacement.rollback_status,
        )
        rel_code_path = getattr(replacement, "rel_code_path", None)
        if rel_code_path:
            result["rel_code_path"] = rel_code_path
        task["rollback"] = {
            "prepared": True,
            "rel_code_path": rel_code_path,
            "restored": False,
        }

        task["progress"] = 1.0
        task["stage"] = "completed"
        task["message"] = "升级成功"
        task["result"] = result

        if isinstance(result, dict) and "install_source_warning" in result:
            task["install_source_warning"] = result["install_source_warning"]
