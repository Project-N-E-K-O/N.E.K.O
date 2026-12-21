"""Bind the Market application to the host CLI, catalogue and HTTP transport.

Keep the historical import paths and resolve the facade's overridable operations
when the host makes a call. No application service receives the facade itself.
"""

from __future__ import annotations

import asyncio
import errno
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import HTTPException

from plugin.server.application.install_source import LockEntry
from plugin.server.application.plugins.installation_transactions import (
    build_installation_transaction as build_installation_transaction,
)
from plugin.server.application.plugins.market_install import (
    install as installation,
    source,
    tasks,
    upgrade,
    worker,
)
from plugin.server.application.plugins.market_install.download import (
    _DownloadAttemptError as _DownloadAttemptError,
    _download_package_result as _download_package_result,
    _download_task_error as _download_task_error,
    _prepare_direct_github_fallback as _prepare_direct_github_fallback,
    _retry_from_github_direct as _retry_from_github_direct,
    _verify_sha256 as _verify_sha256,
    _verify_sha256_file as _verify_sha256_file,
    _wait_for_verification_task as _wait_for_verification_task,
)
from plugin.server.application.plugins.market_install.download import MarketArchive, MarketDownload
from plugin.server.application.plugins.market_install.preview import MarketUpgradePreview
from plugin.server.application.plugins.market_install.replacement import make_market_replacement
from plugin.server.application.plugins.market_install.source import (
    _build_market_override as _build_market_override,
    _extract_filename as _extract_filename,
    _find_active_user_entry as _find_active_user_entry,
    _market_entry_fingerprint as _market_entry_fingerprint,
    _utc_iso_now as _utc_iso_now,
)
from plugin.server.application.plugins.market_install.source import MarketInstallRequest
from plugin.server.application.plugins.market_install.tasks import (
    _HUMAN_MESSAGES as _HUMAN_MESSAGES,
    _TaskCancelled as _TaskCancelled,
    _human_message_for as _human_message_for,
    _raise_if_task_cancel_requested as _raise_if_task_cancel_requested,
    _set_task_stage as _set_task_stage,
    _with_market_operation_status as _with_market_operation_status,
)
from plugin.server.application.plugins.market_install.tasks import _TaskError
from plugin.server.application.plugins.market_install.upgrade import (
    _validate_continues_builtin_override_package as _validate_continues_builtin_override_package,
)
from plugin.server.application.plugins.market_install.worker import (
    _client_download_params as _client_download_params,
    _market_numeric_plugin_id as _market_numeric_plugin_id,
)
from plugin.server.infrastructure.package_download import (
    PackageDownloadDeadline,
    PackageDownloadWriteError,
    PackageSizeExceeded,
)
from plugin.server.infrastructure.package_sources import DownloadPreferences

_UPGRADE_CONFIRMATION_TIMEOUT = 300.0


async def _bind_market_package_hash(
    payload: MarketInstallRequest,
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    from . import market_bridge as bridge

    return await source.bind_market_package_hash(payload, fetch_release=bridge._fetch_market_release)


async def _execute_install(task_id: str, payload: MarketInstallRequest) -> None:
    from . import market_bridge as bridge

    runner = worker.MarketInstallWorker(
        load_preferences=bridge.load_preferences,
        warm_routes=bridge._warm_package_routes,
        cancel_warmup=bridge._cancel_and_wait,
        bind_release=bridge._bind_market_package_hash,
        download_timeout=bridge._DOWNLOAD_TOTAL_TIMEOUT,
        install=bridge._do_install,
        upgrade=bridge._do_upgrade,
        record_download=bridge._record_market_download_best_effort,
        report_install=bridge._report_market_install_best_effort,
        logger=bridge.logger,
        set_stage=bridge._set_task_stage,
    )
    await runner.execute(task_id, bridge._tasks[task_id], payload)


def _archive() -> MarketArchive:
    from . import market_bridge as bridge

    return MarketArchive(
        download=bridge._download_package,
        verify=bridge._verify_downloaded_package_with_fallback,
        cleanup=bridge._cleanup_download_file,
        set_stage=bridge._set_task_stage,
    )


async def _do_install(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
) -> None:
    from . import market_bridge as bridge

    await installation.install(
        task, payload, log_ctx,
        archive=_archive(),
        get_source_manager=bridge.get_install_source_manager,
        get_cli=bridge.get_plugin_cli_service,
        logger=bridge.logger,
        build_override=bridge._build_market_override,
    )


def _bind_permission(plugin_id: str, entry: LockEntry) -> object:
    from . import market_bridge as bridge

    return bridge.bind_entry_permission_source(plugin_id, entry)


async def _notify_install(result: dict[str, Any]) -> object:
    from . import market_bridge as bridge

    return await bridge.notify_install_committed_async(result)


def _read_manual_snapshot(*, entry: LockEntry, target_dir: Path) -> str:
    from . import market_bridge as bridge

    return bridge.manual_takeover_snapshot_sha256(entry=entry, target_dir=target_dir)


_replace_market_plugin_transaction = make_market_replacement(
    bind_permission=_bind_permission, read_manual_snapshot=_read_manual_snapshot, notify=_notify_install,
)


async def _wait_for_upgrade_confirmation(
    task: dict[str, Any], preview: MarketUpgradePreview,
) -> None:
    from . import market_bridge as bridge

    await upgrade.wait_for_upgrade_confirmation(
        task, preview,
        timeout_seconds=_UPGRADE_CONFIRMATION_TIMEOUT,
        timeout_at=asyncio.timeout_at,
        set_stage=bridge._set_task_stage,
    )


async def _recheck_confirmed_upgrade(
    task: dict[str, Any], payload: MarketInstallRequest, package_path: Path,
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    from . import market_bridge as bridge

    return await upgrade.recheck_confirmed_upgrade(
        task, payload, package_path,
        bind_release=bridge._bind_market_package_hash,
        verify_file=bridge._verify_sha256_file,
        wait_for_verification=bridge._wait_for_verification_task,
    )


async def _upgrade_override_release(
    payload: MarketInstallRequest, market_release: dict[str, Any] | None,
) -> dict[str, object]:
    from . import market_bridge as _mb

    try:
        if market_release is None:
            return await _mb._fetch_authoritative_market_override_release(payload)
        return _mb._market_override_release_evidence(payload, market_release)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        raise _mb._TaskError(
            code=str(detail.get("code") or "market_catalog_unavailable"),
            message=str(detail.get("message") or exc.detail),
            http_status=exc.status_code,
        ) from exc


async def _do_upgrade(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
    *,
    record_as_reinstall: bool = False,
    market_release: dict[str, Any] | None = None,
) -> None:
    from . import market_bridge as bridge

    upgrader = upgrade.MarketUpgrader(
        archive=_archive(),
        get_source_manager=bridge.get_install_source_manager,
        get_cli=bridge.get_plugin_cli_service,
        read_plugin_id=bridge._read_plugin_toml_id,
        inspect_package=bridge._inspect_package_sync,
        override_release=_upgrade_override_release,
        wait_for_confirmation=_wait_for_upgrade_confirmation,
        recheck=_recheck_confirmed_upgrade,
        replace=bridge._replace_market_plugin_transaction,
        build_override=bridge._build_market_override,
    )
    await upgrader.upgrade(
        task, payload, log_ctx,
        record_as_reinstall=record_as_reinstall, market_release=market_release,
    )


def _finalize_task_success(
    task: dict[str, Any],
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    from . import market_bridge as bridge

    tasks._finalize_task_success(task, started_at, log_ctx, logger=bridge.logger)


def _finalize_task_failure(
    task: dict[str, Any],
    err: _TaskError,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    from . import market_bridge as bridge

    tasks._finalize_task_failure(task, err, started_at, log_ctx, logger=bridge.logger)


def _finalize_task_cancelled(
    task: dict[str, Any],
    err: _TaskCancelled,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    from . import market_bridge as bridge

    tasks._finalize_task_cancelled(task, err, started_at, log_ctx, logger=bridge.logger)


def _post_install_payload_check(
    payload: MarketInstallRequest,
    result: Any,
) -> None:
    from . import market_bridge as bridge

    installation._post_install_payload_check(payload, result, logger=bridge.logger)


def _download() -> MarketDownload:
    from . import market_bridge as bridge

    return MarketDownload(
        download_once=bridge._download_package_once,
        verify_file=bridge._verify_sha256_file,
        wait_for_verification=bridge._wait_for_verification_task,
        cleanup=bridge._cleanup_download_file,
        log_origin=bridge._safe_url_log_origin,
        logger=bridge.logger,
    )


async def _verify_downloaded_package_with_fallback(
    url: str,
    package_path: Path,
    expected_hash: str,
    task: dict[str, Any],
) -> tuple[Path, Literal["passed", "mismatch"]]:
    return await _download().verify_with_fallback(url, package_path, expected_hash, task)


async def _download_package(url: str, task: dict[str, Any]) -> tuple[Path, str]:
    return await _download().download(url, task)


def _record_market_download_best_effort(
    payload: MarketInstallRequest,
    task_id: str,
) -> None:
    from . import market_bridge as bridge

    worker.record_market_download_best_effort(
        payload, task_id,
        post_count=bridge._post_market_download_count,
        pending=bridge._download_count_tasks,
        logger=bridge.logger,
    )


async def _post_market_download_count(
    market_id: str,
    *,
    operation: str,
    event_id: str,
    version: str | None,
    channel: str | None,
    package_sha256: str | None,
) -> None:
    from . import market_bridge as _mb
    started_at = _mb.time.monotonic()
    try:
        base_url = _mb._normalized_base_url(_mb.MARKET_API_URL)
        if not base_url:
            return
        url = f"{base_url}/api/v1/plugins/{quote(market_id, safe='')}/download"
        # Phase timeouts do not bound a response that keeps trickling in.
        async with _mb.asyncio.timeout(_mb._MARKET_RELEASE_CHECK_TIMEOUT):
            async with _mb._market_catalog_client() as client:
                response = await client.post(
                    url,
                    params=_mb._client_download_params(
                        operation=operation,
                        event_id=event_id,
                        version=version,
                        channel=channel,
                        package_sha256=package_sha256,
                    ),
                )
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        if response.status_code >= 400:
            _mb.logger.info(
                "[market-download-count] rejected status={} plugin_id={} elapsed_ms={}",
                response.status_code,
                market_id,
                elapsed_ms,
            )
    except Exception as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.info(
            "[market-download-count] request failed plugin_id={} error={} elapsed_ms={}",
            market_id,
            type(exc).__name__,
            elapsed_ms,
        )


async def _report_market_install_best_effort(
    payload: MarketInstallRequest,
    task: dict[str, Any],
) -> None:
    from . import market_bridge as _mb
    try:
        await _mb._report_market_install(payload, task)
    except Exception as exc:
        _mb.logger.warning(
            "[market-install-report] unexpected failure error={} errno={}",
            type(exc).__name__,
            exc.errno if isinstance(exc, OSError) else None,
        )


async def _report_market_install(
    payload: MarketInstallRequest,
    task: dict[str, Any],
) -> None:
    from . import market_bridge as _mb
    token_data = await _mb._ensure_valid_oauth_token()
    if not token_data or not token_data.get("access_token"):
        return

    market_plugin_id_text = _mb._market_numeric_plugin_id(payload.plugin_id)
    if market_plugin_id_text is None:
        _mb.logger.debug(
            "Skip Market install report: plugin_id is not a Market numeric id: {}",
            payload.plugin_id,
        )
        return
    market_plugin_id = int(market_plugin_id_text)

    result = task.get("result") if isinstance(task.get("result"), dict) else {}
    install = result.get("install") if isinstance(result, dict) else {}
    if not isinstance(install, dict):
        install = {}

    httpx = await _mb.ensure_httpx()
    report_payload = {
        "plugin_id": market_plugin_id,
        "version": payload.version,
        "channel": payload.channel or install.get("channel"),
        "package_sha256": payload.package_sha256 or install.get("package_sha256"),
        "payload_hash": payload.payload_hash or install.get("payload_hash"),
        "installed_plugin_id": install.get("plugin_id") or payload.expected_plugin_toml_id,
        "client_id": _mb._OAUTH_CLIENT_ID,
    }
    started_at = _mb.time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            res = await client.post(
                f"{_mb.MARKET_API_URL.rstrip('/')}/api/v1/me/installs",
                headers={
                    "Authorization": f"Bearer {token_data['access_token']}",
                    "Content-Type": "application/json",
                },
                json=report_payload,
            )
            if res.status_code == 401:
                _mb.logger.info(
                    "[market-install-report] request rejected "
                    "category=credential_rejected status=401 request_id={} "
                    "elapsed_ms={} origin={}",
                    _mb._safe_market_request_id(res.headers.get("x-request-id")),
                    max(0, round((_mb.time.monotonic() - started_at) * 1000)),
                    _mb._market_api_log_origin(),
                )
                return
            res.raise_for_status()
            _mb.logger.info(
                "Market install reported plugin_id={} version={} status={}",
                market_plugin_id,
                payload.version or "",
                res.status_code,
            )
    except httpx.HTTPStatusError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-install-report] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _mb._market_auth_http_failure_category(exc.response.status_code),
            exc.response.status_code,
            _mb._safe_market_request_id(exc.response.headers.get("x-request-id")),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )
    except httpx.HTTPError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-install-report] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _mb._market_auth_network_failure_category(exc),
            elapsed_ms,
            _mb._market_api_log_origin(),
        )


async def _download_package_once(url: str, task: dict[str, Any]) -> Path:
    from . import market_bridge as _mb
    _mb._raise_if_task_cancel_requested(task)
    httpx = await _mb.ensure_httpx()
    started_at = _mb.time.monotonic()
    directory = (
        _mb.PluginCliPathPolicy.from_settings().package_artifacts_root / ".downloads"
    )

    def progress(received: int, total: int | None) -> None:
        task["downloaded_bytes"] = received
        task["total_bytes"] = total
        if received == 0:
            return
        if total:
            task["progress"] = 0.1 + received / total * 0.6
            task["message"] = (
                f"正在下载: {_mb._format_bytes(received)} / {_mb._format_bytes(total)}"
            )
        else:
            task["progress"] = min(0.65, task.get("progress", 0.1) + 0.01)
            task["message"] = f"正在下载: {_mb._format_bytes(received)}"

    try:
        route: _mb._DownloadRoute | None = task.get("_download_route")
        # An unrouted download (not a GitHub release) gets its own budget.
        deadline = route.deadline if route is not None else started_at + _mb._DOWNLOAD_TOTAL_TIMEOUT
        remaining = deadline - _mb.time.monotonic()
        if remaining <= 0:
            raise PackageDownloadDeadline("Package download total deadline expired")
        # A direct retry and an unrouted URL are both fetched as requested.
        routes = route.candidates if route and route.candidates else _mb.download_candidates(
            url, DownloadPreferences(mode="direct"),
        )
        return await _mb.download_package(
            routes, directory, maximum_bytes=_mb._DOWNLOAD_MAX_BYTES,
            total_timeout=remaining, report_progress=progress,
            report_route=lambda source_id: task.update(active_sources=[source_id]),
            check_cancelled=lambda: _mb._raise_if_task_cancel_requested(task),
        )
    except httpx.HTTPStatusError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-download] request failed "
            "category={} status={} request_id={} elapsed_ms={} origin={}",
            _mb._market_download_http_failure_category(exc.response.status_code),
            exc.response.status_code,
            _mb._safe_market_request_id(exc.response.headers.get("x-request-id")),
            elapsed_ms,
            _mb._safe_url_log_origin(url),
        )
        raise _mb._DownloadAttemptError(
            f"下载失败: HTTP {exc.response.status_code}", code="download_http_error",
            details={"http_status": exc.response.status_code},
        ) from exc
    except httpx.TimeoutException as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-download] request failed "
            "category=timeout status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            elapsed_ms,
            _mb._safe_url_log_origin(url),
        )
        raise _mb._DownloadAttemptError("下载超时", code="download_timeout") from exc
    except httpx.RequestError as exc:
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-download] request failed "
            "category={} status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            _mb._market_auth_network_failure_category(exc),
            elapsed_ms,
            _mb._safe_url_log_origin(url),
        )
        raise _mb._DownloadAttemptError("下载网络错误", code="download_network_error") from exc
    except PackageDownloadDeadline as exc:
        # asyncio.timeout's total-duration cap differs from per-phase httpx.TimeoutException:
        # every phase may stay timely while the whole trickle download takes too long.
        # Catch separately and convert to _DownloadAttemptError; otherwise final generic handling
        # reraises, losing direct-GitHub retries and the user-facing download-timeout classification.
        elapsed_ms = max(0, round((_mb.time.monotonic() - started_at) * 1000))
        _mb.logger.warning(
            "[market-download] request failed "
            "category=total_timeout status=unavailable request_id=unavailable "
            "elapsed_ms={} origin={}",
            elapsed_ms,
            _mb._safe_url_log_origin(url),
        )
        raise _mb._DownloadAttemptError("下载超时", code="download_timeout") from exc
    except PackageSizeExceeded as exc:
        raise _mb._DownloadAttemptError(
            f"包文件过大: {exc.actual} bytes (最大 {exc.maximum} bytes)",
            code="package_size_exceeded",
            details={
                "actual_bytes": exc.actual, "maximum_bytes": exc.maximum,
                "size_source": exc.source,
            },
            retryable=False,
        ) from exc
    except PackageDownloadWriteError as exc:
        no_space = exc.error.errno == errno.ENOSPC or getattr(exc.error, "winerror", None) == 112
        raise _mb._DownloadAttemptError(
            "磁盘空间不足，无法保存插件包" if no_space else "无法将插件包保存到磁盘",
            code="insufficient_disk_space" if no_space else "download_write_failed",
            retryable=False,
        ) from exc
    except TimeoutError as exc:
        raise _mb._DownloadAttemptError("下载超时", code="download_timeout") from exc
    except OSError as exc:
        raise _mb._DownloadAttemptError("下载网络错误", code="download_network_error") from exc
    except ValueError as exc:
        raise _mb._DownloadAttemptError(str(exc)) from exc


def _format_bytes(value: int) -> str:
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.1f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value} B"
