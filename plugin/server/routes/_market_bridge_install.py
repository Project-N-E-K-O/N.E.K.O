"""Market bridge plugin download, verification, installation, and upgrade workflow helpers."""

from __future__ import annotations

import asyncio
from contextlib import suppress
import dataclasses
import errno
import hashlib
import secrets
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote
from uuid import NAMESPACE_URL, uuid5
import zipfile
from fastapi import HTTPException
from plugin.core.plugin_layout import PluginLayout
from plugin.neko_plugin_cli.core.archive_utils import read_archive_toml
from plugin.server.infrastructure.host_state_store import (
    HostStateStore,
    get_host_state_store,
)
from plugin.server.infrastructure.package_download import (
    PackageDownloadDeadline,
    PackageDownloadWriteError,
    PackageSizeExceeded,
)
from plugin.server.infrastructure.package_sources import DownloadPreferences
from plugin.server.application.install_source import (
    InstallSourceError,
    InstallSourceManager,
    LockEntry,
    SourceDetailMarket,
)
from plugin.server.application.plugins.code_catalog import PluginCodeCatalog
from plugin.server.application.plugins.operation_lock import serialized_plugin_operation
from plugin.server.application.plugins.installation_transactions import (
    InstallTransactionError,
    InstallTransactionRequest,
    InstallTransactionResult,
    PluginInstallationTransaction,
    build_installation_transaction,
)
from plugin.server.application.plugins.source_switch import SourceSwitchError
from plugin.server.domain.errors import ServerDomainError

from ._market_upgrade_preview import InstalledUpgradeInputs, MarketUpgradePreview, build_upgrade_preview

if TYPE_CHECKING:
    from .market_bridge import MarketInstallRequest

_UPGRADE_CONFIRMATION_TIMEOUT = 300.0

def _market_numeric_plugin_id(plugin_id: str | None) -> str | None:
    text = str(plugin_id or "").strip()
    # str.isdigit() accepts superscripts and other non-ASCII digits.
    if not text.isascii() or not text.isdigit():
        return None
    return text


def _client_download_params(
    *,
    operation: str,
    event_id: str,
    version: str | None,
    channel: str | None,
    package_sha256: str | None,
) -> dict[str, str]:
    params = {"source": "client", "operation": operation, "event_id": event_id}
    if version and version.strip():
        params["version"] = version.strip()[:50]
    if channel and channel.strip():
        params["channel"] = channel.strip()[:16]
    digest = str(package_sha256 or "").strip().lower()
    if len(digest) == 64 and all(character in "0123456789abcdef" for character in digest):
        params["package_sha256"] = digest
    return params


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


def _record_market_download_best_effort(
    payload: MarketInstallRequest,
    task_id: str,
) -> None:
    """Report a successful plugin-center download without a Market login.

    An override installs the Market package over a bundled copy and counts
    as an install.

    Send the HTTP request in the background so the local operation completes
    independently of Market's response.
    """
    from . import market_bridge as _mb

    market_id = _mb._market_numeric_plugin_id(payload.plugin_id)
    if market_id is None:
        return
    operation = "install" if payload.mode == "override_builtin" else payload.mode
    # Repeated reports for the same task must reuse the same event ID.
    event_id = str(uuid5(NAMESPACE_URL, f"market-download:{task_id}"))
    request = _mb._post_market_download_count(
        market_id,
        operation=operation,
        event_id=event_id,
        version=payload.version,
        channel=payload.channel,
        package_sha256=payload.package_sha256,
    )
    try:
        task = _mb.asyncio.create_task(request, name="market-download-count")
    except Exception as exc:
        request.close()
        _mb.logger.warning(
            "[market-download-count] scheduling failed plugin_id={} error={} errno={}",
            market_id,
            type(exc).__name__,
            exc.errno if isinstance(exc, OSError) else None,
        )
        return
    _mb._download_count_tasks.add(task)
    task.add_done_callback(_mb._download_count_tasks.discard)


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


async def _bind_market_package_hash(
    payload: MarketInstallRequest,
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    """Bind install bytes to a public, non-yanked Market release.

    Download URLs (including user-selected proxies) remain unchanged. The
    catalogue supplies the hash used to authorize the installed bytes and
    the release metadata recorded for them. This runs before download and
    before taking any plugin operation lock. Returns the bound payload and
    the catalogue row, which later task steps reuse instead of refetching.
    """
    from . import market_bridge as _mb
    try:
        release = await _mb._fetch_market_release(payload)
    except _mb._MarketCatalogError as exc:
        raise _mb._TaskError(code=exc.code, message=exc.message) from exc
    try:
        raw_hash = release.get("package_sha256")
        authoritative_hash = _mb._normalize_required_sha256(raw_hash if isinstance(raw_hash, str) else None)
    except ValueError as exc:
        raise _mb._TaskError(code="market_release_mismatch", message="市场中没有有效的对应发布版本") from exc
    if authoritative_hash != payload.package_sha256:
        raise _mb._TaskError(code="market_release_mismatch", message="插件包 SHA256 与市场发布记录不一致")

    # Provenance written to the lock and reported to /me/installs comes from
    # the catalogue row, never from the caller. A caller payload_hash is
    # bound to the package bytes, so disagreement is rejected. The caller's
    # canonical URL and published_at are only replaced: the catalogue may
    # move a release to a new URL, and some callers pair published_at with
    # a different release row of the same plugin.
    catalog_payload_hash = str(release.get("payload_hash") or "").strip() or None
    requested_payload_hash = str(payload.payload_hash or "").strip()
    if requested_payload_hash and requested_payload_hash.lower() != (catalog_payload_hash or "").lower():
        raise _mb._TaskError(code="market_release_mismatch", message="插件 payload hash 与市场发布记录不一致")
    catalog_package_url = str(release.get("package_url") or "").strip() or None
    if catalog_package_url is None:
        raise _mb._TaskError(code="market_release_mismatch", message="市场发布记录缺少插件包来源地址")
    catalog_published_at = (
        str(release.get("created_at") or release.get("published_at") or "").strip() or None
    )
    bound = payload.model_copy(update={
        "version": str(payload.version or "").strip(),
        # Callers may omit the channel; the matched row decides it.
        "channel": str(release.get("channel") or "stable").strip(),
        "package_sha256": authoritative_hash,
        "payload_hash": catalog_payload_hash,
        "canonical_package_url": catalog_package_url,
        "published_at": catalog_published_at,
    })
    return bound, release


async def _execute_install(task_id: str, payload: MarketInstallRequest) -> None:
    """Asynchronously download, validate, and install/upgrade, design section 3.4.

    payload.mode selects _do_install or _do_upgrade; the latter distinguishes
    upgrades requiring version advancement from reinstall allowing unchanged versions.
    Normalize structured failures into _TaskError, ultimately populating task
    error_code for frontend recognition.
    """
    from . import market_bridge as _mb

    task = _mb._tasks[task_id]
    started_at = _mb.time.monotonic()
    log_ctx: dict[str, Any] = {
        "task_id": task_id,
        "mode": payload.mode,
        "plugin_id": payload.plugin_id or "",
        "version": payload.version or "",
        "package_sha256_check": "skipped",
    }

    try:
        _mb._raise_if_task_cancel_requested(task)
        _mb._set_task_stage(
            task, status="pending", stage="pending", progress=0.0,
            message="正在核对市场发布信息...",
        )
        preferences, _ = await _mb.asyncio.to_thread(_mb.load_preferences)
        warmup = _mb.asyncio.create_task(
            _mb._warm_package_routes(payload.canonical_package_url or payload.package_url, preferences),
            name=f"market-route-warmup-{task_id}",
        )
        try:
            payload, market_release = await _mb._bind_market_package_hash(payload)
        except _mb._TaskError:
            _mb._raise_if_task_cancel_requested(task)
            raise
        finally:
            # Connections opened while the catalogue answered are pooled;
            # one still connecting is not worth delaying the download for.
            await _mb._cancel_and_wait(warmup)
        # A GitHub release is fetched from its catalogue URL over the routes
        # the saved download preferences choose; anything else as requested.
        if _mb.is_github_release(payload.canonical_package_url or ""):
            payload = payload.model_copy(update={"package_url": payload.canonical_package_url})
            task["_download_route"] = _mb._DownloadRoute(
                candidates=tuple(_mb.download_candidates(payload.package_url, preferences)),
                direct_fallback=preferences.mode == "specified",
                deadline=_mb.time.monotonic() + _mb._DOWNLOAD_TOTAL_TIMEOUT,
            )
        _mb._raise_if_task_cancel_requested(task)
        if payload.mode in ("install", "override_builtin"):
            await _mb._do_install(task, payload, log_ctx)
        elif payload.mode == "upgrade":
            await _mb._do_upgrade(task, payload, log_ctx, market_release=market_release)
        elif payload.mode == "reinstall":
            await _mb._do_upgrade(
                task, payload, log_ctx,
                record_as_reinstall=True, market_release=market_release,
            )
        else:  # pragma: no cover — Pydantic Literal already enforces this
            raise _mb._TaskError(
                code="invalid_mode",
                message=f"unknown mode: {payload.mode}",
            )
    except _mb._TaskCancelled as exc:
        _mb._finalize_task_cancelled(task, exc, started_at, log_ctx)
    except _mb._TaskError as exc:
        _mb._finalize_task_failure(task, exc, started_at, log_ctx)
    except Exception as exc:
        _mb.logger.exception(
            "Market install task {} hit unexpected error: {}",
            task_id,
            exc,
        )
        _mb._finalize_task_failure(
            task,
            _mb._TaskError(code="internal_error", message=str(exc)),
            started_at,
            log_ctx,
        )
    else:
        _mb._finalize_task_success(task, started_at, log_ctx)
        _mb._record_market_download_best_effort(payload, task_id)
        await _mb._report_market_install_best_effort(payload, task)


# ─── Task error / finalisers ─────────────────────────────────────────


@dataclasses.dataclass
class _TaskError(Exception):
    """Bridge-internal structured error.

    Carries a stable ``code`` so the front-end can reliably switch on
    error type (R10.1) plus a human-readable ``message`` to surface in
    Chinese UI. ``http_status`` is currently unused but kept for the
    rare case where a synchronous endpoint wants to translate the same
    error to an HTTP response.
    """

    code: str
    message: str
    http_status: int | None = None
    details: dict[str, Any] | None = None
    retryable: bool | None = None

    def __post_init__(self) -> None:
        super().__init__(self.code, self.message)


class _TaskCancelled(_TaskError):
    """Raised at safe checkpoints after a user requests cancellation."""


def _finalize_task_success(
    task: dict[str, Any],
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark task completed and emit one structured info log line."""
    from . import market_bridge as _mb

    duration_ms = int((_mb.time.monotonic() - started_at) * 1000)
    task["status"] = "completed"
    task["stage"] = "completed"
    task["progress"] = 1.0
    task["completed_at"] = _mb.time.time()
    if not task.get("message"):
        task["message"] = "完成"
    _mb.logger.info(
        "market_install_task outcome=success task_id={} mode={} plugin_id={} "
        "version={} duration_ms={} package_sha256_check={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
        log_ctx.get("package_sha256_check", "skipped"),
    )


def _finalize_task_failure(
    task: dict[str, Any],
    err: _TaskError,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark task failed and emit one structured error log line."""
    from . import market_bridge as _mb

    duration_ms = int((_mb.time.monotonic() - started_at) * 1000)
    task["status"] = "failed"
    task["stage"] = task.get("stage") or "failed"
    task["progress"] = task.get("progress", 0.0)
    task["error"] = err.message
    task["error_code"] = err.code
    task["error_details"] = err.details
    task["retryable"] = err.retryable
    task["completed_at"] = _mb.time.time()
    task["message"] = _mb._human_message_for(err.code) or err.message
    _mb.logger.error(
        "market_install_task outcome=failed task_id={} mode={} plugin_id={} "
        "version={} duration_ms={} error_code={} package_sha256_check={} message={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
        err.code,
        log_ctx.get("package_sha256_check", "skipped"),
        err.message,
    )


def _finalize_task_cancelled(
    task: dict[str, Any],
    err: _TaskCancelled,
    started_at: float,
    log_ctx: dict[str, Any],
) -> None:
    """Mark a cooperatively cancelled task as terminal without reporting failure."""
    from . import market_bridge as _mb

    duration_ms = int((_mb.time.monotonic() - started_at) * 1000)
    task["status"] = "canceled"
    task["stage"] = "canceled"
    task["completed_at"] = _mb.time.time()
    task["error"] = None
    task["error_code"] = err.code
    task["message"] = err.message
    _mb.logger.info(
        "market_install_task outcome=cancelled task_id={} mode={} plugin_id={} "
        "version={} duration_ms={}",
        log_ctx.get("task_id", ""),
        log_ctx.get("mode", ""),
        log_ctx.get("plugin_id", ""),
        log_ctx.get("version", ""),
        duration_ms,
    )


_HUMAN_MESSAGES: dict[str, str] = {
    "upgrade_rollback_completed": "升级失败，已回滚到旧版本",
    "upgrade_rollback_incomplete": "升级失败，回滚未完整完成，请检查插件状态",
    "plugin_not_installed_for_upgrade": "该插件未安装，无法升级",
    "version_already_at_target": "当前已是目标版本",
    "lock_write_failed": "安装记录写入失败",
    "market_list_fetch_failed": "无法连接到 Market",
    "download_failed": "下载失败",
    "package_size_exceeded": "插件包超过大小限制",
    "download_timeout": "插件包下载超时",
    "download_network_error": "下载插件包时网络连接失败",
    "download_http_error": "插件下载服务器返回错误",
    "insufficient_disk_space": "磁盘空间不足，无法保存插件包",
    "download_write_failed": "无法将插件包保存到磁盘",
    "package_hash_mismatch": "插件包校验失败",
    "install_failed": "安装失败，已清理临时文件",
    "override_rollback_completed": "内置插件升级失败，已恢复内置版本",
    "override_rollback_incomplete": "内置插件升级失败，回滚未完整完成，请检查插件状态",
    "override_source_changed": "插件来源已变化，请刷新后重试",
    "override_start_failed": "Market 版本启动失败，已尝试恢复内置版本",
    "market_release_mismatch": "安装请求与市场发布记录不一致，请刷新市场页面后重试",
    "market_catalog_unavailable": "暂时无法核对市场发布信息，请稍后重试",
    "market_catalog_not_configured": "未配置插件市场地址",
}


def _human_message_for(code: str) -> str:
    from . import market_bridge as _mb
    return _mb._HUMAN_MESSAGES.get(code, "")


def _set_task_stage(
    task: dict[str, Any],
    *,
    status: str,
    stage: str,
    progress: float,
    message: str,
) -> None:
    task["status"] = status
    task["stage"] = stage
    task["progress"] = max(0.0, min(1.0, progress))
    task["message"] = message


def _raise_if_task_cancel_requested(task: dict[str, Any]) -> None:
    from . import market_bridge as _mb
    if task.get("cancel_requested"):
        raise _mb._TaskCancelled(code="install_cancelled", message="安装已取消")


# ─── install / upgrade flows ─────────────────────────────────────────


def _with_market_operation_status(
    result: dict[str, object],
    *,
    operation: Literal["install", "upgrade", "override_builtin"],
    restarted: bool,
    rollback_status: str,
) -> dict[str, object]:
    normalized = {
        **result,
        "operation": operation,
        "restarted": restarted,
        "rollback_status": rollback_status,
    }
    install_result = normalized.get("install")
    if isinstance(install_result, dict):
        normalized["install"] = {
            **install_result,
            "operation": operation,
            "restarted": restarted,
            "rollback_status": rollback_status,
        }
    return normalized


async def _do_install(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
) -> None:
    """Install a fresh market plugin (mode=install).

    Reuses the original download → verify → ``upload_and_install`` path
    but threads the v2 fields (``channel`` / ``published_at``) through
    to the lock record.
    """
    from . import market_bridge as _mb

    install_source_manager = _mb.get_install_source_manager()
    if install_source_manager is not None and bool(
        getattr(install_source_manager, "is_degraded", False)
    ):
        raise _mb._TaskError(
            code="install_source_read_only",
            message="Market installation requires a writable install-source lock",
            http_status=503,
        )

    _mb._set_task_stage(
        task,
        status="downloading",
        stage="download",
        progress=0.1,
        message="正在下载插件包...",
    )

    package_path: Path | None = None
    try:
        package_path, effective_package_url = _mb._download_package_result(
            await _mb._download_package(payload.package_url, task),
            payload.package_url,
        )
    except _mb._TaskCancelled:
        raise
    except Exception as exc:
        _mb._raise_if_task_cancel_requested(task)
        raise _mb._download_task_error(exc) from exc

    try:
        _mb._raise_if_task_cancel_requested(task)
        try:
            _mb._set_task_stage(
                task,
                status="verifying",
                stage="verify",
                progress=0.7,
                message="正在校验文件完整性...",
            )
            package_path, sha_check = await _mb._verify_downloaded_package_with_fallback(
                effective_package_url,
                package_path,
                payload.package_sha256,
                task,
            )
        except _mb._DownloadAttemptError as exc:
            _mb._raise_if_task_cancel_requested(task)
            raise _mb._download_task_error(exc) from exc
        except ValueError as exc:
            _mb._raise_if_task_cancel_requested(task)
            raise _mb._TaskError(code="package_hash_mismatch", message=str(exc)) from exc
        log_ctx["package_sha256_check"] = sha_check
        _mb._raise_if_task_cancel_requested(task)

        _mb._set_task_stage(
            task,
            status="installing",
            stage="install",
            progress=0.8,
            message="正在安装插件...",
        )

        filename = _mb._extract_filename(payload.package_url)
        operation: Literal["install", "override_builtin"] = (
            "override_builtin" if payload.mode == "override_builtin" else "install"
        )
        market_override = _mb._build_market_override(payload, mode=operation)

        try:
            cli_service = await _mb.get_plugin_cli_service()
            result = await cli_service.upload_and_install(
                filename=filename,
                package_path=str(package_path),
                on_conflict=payload.on_conflict,
                install_source_override=market_override,
            )
        except InstallSourceError as exc:
            if exc.code == "lock_write_failed":
                raise _mb._TaskError(
                    code="lock_write_failed",
                    message=str(exc.message),
                ) from exc
            raise _mb._TaskError(code="internal_error", message=str(exc.message)) from exc
        except SourceSwitchError as exc:
            task["rollback"] = exc.as_payload()
            raise _mb._TaskError(code=exc.code, message=str(exc)) from exc
        except ServerDomainError as exc:
            raise _mb._TaskError(
                code=exc.code.lower(),
                message=exc.message,
                http_status=exc.status_code,
            ) from exc
        except Exception as exc:
            raise _mb._TaskError(code="install_failed", message=str(exc)) from exc
    finally:
        _mb._cleanup_download_file(package_path)

    _mb._post_install_payload_check(payload, result)
    unpack_result = result.get("unpack") if isinstance(result, dict) else None
    install_result = result.get("install") if isinstance(result, dict) else None
    restarted = bool(
        (unpack_result.get("restarted") if isinstance(unpack_result, dict) else False)
        or (install_result.get("restarted") if isinstance(install_result, dict) else False)
    )
    result = _mb._with_market_operation_status(
        result,
        operation=operation,
        restarted=restarted,
        rollback_status="not_needed",
    )

    task["progress"] = 1.0
    task["message"] = "安装成功"
    task["result"] = result

    if isinstance(result, dict) and "install_source_warning" in result:
        task["install_source_warning"] = result["install_source_warning"]


@serialized_plugin_operation
async def _replace_market_plugin_transaction(
    *,
    manager: InstallSourceManager,
    expected_plugin_id: str,
    original_entry: LockEntry,
    original_entry_fingerprint: tuple[object, ...],
    installed_package_id: str,
    plugin_dir: Path,
    layout: PluginLayout,
    prepare_payload: Callable[[Path], Awaitable[dict[str, Any]]],
    transaction_request: InstallTransactionRequest,
    catalog: PluginCodeCatalog | None = None,
    host_state_store: HostStateStore | None = None,
    post_commit_validate_channel: Callable[[Path], Awaitable[None]] | None = None,
    on_rollback_start: Callable[[], None] | None = None,
    manual_snapshot_sha256: str = "",
    preview_inputs: InstalledUpgradeInputs | None = None,
) -> InstallTransactionResult:
    """Revalidate and replace under the shared plugin filesystem lock."""
    from . import market_bridge as _mb

    _ = layout
    reload_install_source = getattr(manager, "load", None)
    if callable(reload_install_source):
        await _mb.asyncio.to_thread(reload_install_source)
    active_entry = _mb._find_active_user_entry(manager, expected_plugin_id)
    original_is_manual = _mb.is_manual_takeover_entry(original_entry)
    if active_entry is None or (
        active_entry.plugin_id != original_entry.plugin_id
        or active_entry.directory_name != original_entry.directory_name
        or (
            not original_is_manual
            and (getattr(active_entry, "package_id", "") or active_entry.plugin_id)
            != installed_package_id
        )
        or _mb._market_entry_fingerprint(active_entry) != original_entry_fingerprint
    ):
        raise _mb._TaskError(
            code="plugin_upgrade_plan_changed",
            message="plugin installation changed while the package was downloading",
            http_status=409,
        )
    if preview_inputs is not None:
        try:
            live_inputs = await _mb.asyncio.to_thread(InstalledUpgradeInputs.read, plugin_dir)
        except (OSError, ValueError):
            live_inputs = None
        if live_inputs != preview_inputs:
            raise _mb._TaskError(
                code="plugin_upgrade_plan_changed",
                message="Installed plugin metadata changed after the upgrade preview",
                http_status=409,
            )
    if original_is_manual:
        live_snapshot = await _mb.asyncio.to_thread(
            _mb.manual_takeover_snapshot_sha256,
            entry=active_entry,
            target_dir=plugin_dir,
        )
        if not manual_snapshot_sha256 or not secrets.compare_digest(
            manual_snapshot_sha256,
            live_snapshot,
        ):
            raise _mb._TaskError(
                code="manual_takeover_plan_changed",
                message="manual plugin changed after takeover confirmation",
                http_status=409,
            )

        async def validate_manual_backup(backup_dir: Path) -> None:
            staged_snapshot = await _mb.asyncio.to_thread(
                _mb.manual_takeover_snapshot_sha256,
                entry=active_entry,
                target_dir=backup_dir,
            )
            if not secrets.compare_digest(
                manual_snapshot_sha256,
                staged_snapshot,
            ):
                raise ServerDomainError(
                    code="MANUAL_TAKEOVER_PLAN_CHANGED",
                    message="manual plugin changed while it was being stopped",
                    status_code=409,
                )

    else:
        validate_manual_backup = None
    # Before anything changes: a grant record without a source yet is bound
    # to the source of the entry validated above (not looked up again), so
    # the Market source recorded for the new package is a source change
    # rather than a first binding. A failed save, or an incomplete entry with
    # a source-less grant, stops the replacement here, unchanged.
    try:
        await _mb.asyncio.to_thread(
            _mb.bind_entry_permission_source, active_entry.plugin_id, active_entry
        )
    except ServerDomainError as exc:
        raise _mb._TaskError(
            code=exc.code.lower(),
            message=exc.message,
            http_status=exc.status_code,
        ) from exc

    resolved_store = host_state_store
    if resolved_store is None:
        mgr_store = getattr(manager, "host_state_store", None)
        resolved_store = (
            mgr_store if isinstance(mgr_store, HostStateStore) else get_host_state_store()
        )
    resolved_catalog = catalog
    if resolved_catalog is None:
        policy = _mb.PluginCliPathPolicy.from_settings()
        resolved_catalog = PluginCodeCatalog(
            user_exec_root=policy.user_plugins_root,
            builtin_root=policy.builtin_plugins_root,
            host_state_store=resolved_store,
        )

    old_rel_code_path: str | None = None
    if plugin_dir.is_dir() and await _mb.asyncio.to_thread(
        resolved_catalog.is_user_managed_code_path,
        plugin_dir,
    ):
        with suppress(ValueError):
            _, old_rel_code_path = await _mb.asyncio.to_thread(
                resolved_catalog.rel_code_path_for,
                plugin_dir,
            )

    async def _post_stop_pre_commit(_new_plugin_dir: Path) -> None:
        if original_is_manual and validate_manual_backup is not None:
            await validate_manual_backup(plugin_dir)

    effective_request = (
        dataclasses.replace(transaction_request, displaced_rel_code_path=old_rel_code_path)
        if old_rel_code_path is not None and transaction_request.displaced_rel_code_path is None
        else transaction_request
    )

    tx = build_installation_transaction(
        catalog=resolved_catalog,
        host_state_store=resolved_store,
    )
    try:
        result = await tx.install_or_replace(
            effective_request,
            prepare_payload=prepare_payload,
            post_stop_pre_commit=_post_stop_pre_commit if original_is_manual else None,
            post_commit_validate=post_commit_validate_channel,
            on_rollback_start=on_rollback_start,
        )
    finally:
        if callable(reload_install_source) and isinstance(
            getattr(manager, "host_state_store", None), HostStateStore
        ):
            with suppress(Exception):
                await _mb.asyncio.to_thread(reload_install_source)

    await _mb.notify_install_committed_async(dict(result.payload_result))
    return result


def _find_active_user_entry(manager: Any, plugin_ref: str) -> LockEntry | None:
    """Use the broad user-candidate lookup while preserving test adapters."""

    finder = getattr(manager, "find_active_user_entry", None)
    if callable(finder):
        return finder(plugin_ref)
    market_finder = getattr(manager, "find_active_market_entry", None)
    return market_finder(plugin_ref) if callable(market_finder) else None


def _market_entry_fingerprint(entry: object) -> tuple[object, ...]:
    """Identify the exact lock snapshot an upgrade was planned against."""
    source_detail = getattr(entry, "source_detail", None)
    return (
        getattr(entry, "root_id", ""),
        getattr(entry, "channel", ""),
        getattr(entry, "directory_name", ""),
        getattr(entry, "plugin_id", ""),
        getattr(entry, "package_id", ""),
        getattr(entry, "installed_at", ""),
        getattr(entry, "updated_at", ""),
        getattr(entry, "removed", False),
        getattr(source_detail, "version", ""),
        getattr(source_detail, "package_sha256", ""),
    )


async def _wait_for_upgrade_confirmation(
    task: dict[str, Any], preview: MarketUpgradePreview,
) -> None:
    from . import market_bridge as _mb

    _mb._raise_if_task_cancel_requested(task)
    decision = asyncio.Event()
    deadline = asyncio.get_running_loop().time() + _UPGRADE_CONFIRMATION_TIMEOUT
    task["_upgrade_decision"] = decision
    task["_upgrade_deadline"] = deadline
    task["upgrade_preview"] = preview
    _mb._set_task_stage(
        task, status="awaiting_confirmation", stage="verify", progress=0.7,
        message="Upgrade preview ready for confirmation",
    )
    try:
        async with asyncio.timeout_at(deadline):
            await decision.wait()
    except TimeoutError as exc:
        _mb._raise_if_task_cancel_requested(task)
        # A valid confirmation may have set the event before the waiter resumed.
        if not decision.is_set():
            raise _mb._TaskError(
                code="plugin_upgrade_preview_expired", message="The upgrade preview expired",
            ) from exc
    finally:
        task.pop("_upgrade_decision", None)
        task.pop("_upgrade_deadline", None)
        task.pop("upgrade_preview", None)
    _mb._raise_if_task_cancel_requested(task)


async def _recheck_confirmed_upgrade(
    task: dict[str, Any], payload: MarketInstallRequest, package_path: Path,
) -> tuple[MarketInstallRequest, dict[str, Any]]:
    from . import market_bridge as _mb

    # A release can be withdrawn while the user reviews the downloaded package.
    try:
        payload, release = await _mb._bind_market_package_hash(payload)
    except _mb._TaskError:
        _mb._raise_if_task_cancel_requested(task)
        raise
    _mb._raise_if_task_cancel_requested(task)
    verification = asyncio.create_task(
        asyncio.to_thread(_mb._verify_sha256_file, package_path, payload.package_sha256)
    )
    try:
        await asyncio.shield(verification)
    except asyncio.CancelledError:
        await _mb._wait_for_verification_task(verification)
        raise
    except (OSError, ValueError) as exc:
        _mb._raise_if_task_cancel_requested(task)
        raise _mb._TaskError(
            code="package_hash_mismatch", message="The verified upgrade archive changed",
        ) from exc
    _mb._raise_if_task_cancel_requested(task)
    return payload, release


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
    from . import market_bridge as _mb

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
                raise _mb._TaskError(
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
            raise _mb._TaskError(
                code="market_release_mismatch",
                message=(
                    f"builtin override version mismatch: expected {normalized_expected!r}, "
                    f"got {target_version!r}"
                ),
                http_status=409,
            )
        return target_version
    return None


async def _do_upgrade(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
    *,
    record_as_reinstall: bool = False,
    market_release: dict[str, Any] | None = None,
) -> None:
    """Replace an installed Market plugin through the shared file transaction.

    Market owns artifact download, hash verification and source provenance.
    The shared replacement module owns stop, backup, deployment, restart and
    directory rollback, exactly as it does for locally imported packages.
    ``market_release`` is the catalogue row already bound by the task; when
    absent the builtin override check fetches it.
    """
    from . import market_bridge as _mb

    requested_plugin_id = payload.plugin_id or ""
    expected_plugin_id = payload.expected_plugin_toml_id or requested_plugin_id

    _mb._raise_if_task_cancel_requested(task)

    mgr = _mb.get_install_source_manager()
    if mgr is None:
        raise _mb._TaskError(
            code="plugin_not_installed_for_upgrade",
            message="install source manager not initialised",
        )
    if bool(getattr(mgr, "is_degraded", False)):
        raise _mb._TaskError(
            code="install_source_read_only",
            message="Market upgrade requires a writable install-source lock",
            http_status=503,
        )

    entry = _mb._find_active_user_entry(mgr, expected_plugin_id)
    if entry is None:
        raise _mb._TaskError(
            code="plugin_not_installed_for_upgrade",
            message=f"plugin {expected_plugin_id!r} has no active market lock entry",
            http_status=400,
        )
    manual_takeover = _mb.is_manual_takeover_entry(entry)
    if not manual_takeover and getattr(entry, "channel", "market") != "market":
        raise _mb._TaskError(
            code="plugin_replacement_source_unsupported",
            message="only Market or confirmed manual plugins can be replaced",
            http_status=409,
        )
    manual_snapshot_sha256 = str(
        getattr(payload, "verified_manual_snapshot_sha256", None) or ""
    ).strip()
    if manual_takeover and not manual_snapshot_sha256:
        raise _mb._TaskError(
            code="manual_takeover_confirmation_required",
            message="manual takeover requires bound confirmation",
            http_status=409,
        )
    installed_plugin_id = entry.plugin_id
    entry_fingerprint = _mb._market_entry_fingerprint(entry)
    preview_fingerprint = task.get("_upgrade_base_fingerprint")
    if preview_fingerprint is not None and preview_fingerprint != entry_fingerprint:
        raise _mb._TaskError(
            code="plugin_upgrade_plan_changed", message="The installed plugin changed before preview",
        )

    path_policy = _mb.PluginCliPathPolicy.from_settings()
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
        raise _mb._TaskError(
            code="install_failed",
            message=f"plugin directory escapes managed user root: {entry.directory_name!r}",
            http_status=400,
        ) from exc
    builtin_dir = await _mb.asyncio.to_thread(catalog.resolve_builtin_dir, installed_plugin_id)
    builtin_manifest = (
        (builtin_dir or (path_policy.builtin_plugins_root / installed_plugin_id)) / "plugin.toml"
    )
    builtin_plugin_id = await _mb.asyncio.to_thread(_mb._read_plugin_toml_id, builtin_manifest)
    continues_builtin_override = builtin_plugin_id == installed_plugin_id
    authoritative_release: dict[str, object] | None = None
    if continues_builtin_override:
        authoritative_release = await _upgrade_override_release(payload, market_release)
    package_path: Path | None = None
    try:
        _mb._set_task_stage(
            task,
            status="downloading",
            stage="download",
            progress=0.1,
            message="正在下载新版本...",
        )
        try:
            package_path, effective_package_url = _mb._download_package_result(
                await _mb._download_package(payload.package_url, task),
                payload.package_url,
            )
        except _mb._TaskCancelled:
            raise
        except Exception as exc:
            _mb._raise_if_task_cancel_requested(task)
            raise _mb._download_task_error(exc) from exc

        _mb._raise_if_task_cancel_requested(task)
        try:
            _mb._set_task_stage(
                task,
                status="verifying",
                stage="verify",
                progress=0.7,
                message="正在校验文件完整性...",
            )
            package_path, sha_check = await _mb._verify_downloaded_package_with_fallback(
                effective_package_url,
                package_path,
                payload.package_sha256,
                task,
            )
        except _mb._DownloadAttemptError as exc:
            _mb._raise_if_task_cancel_requested(task)
            raise _mb._download_task_error(exc) from exc
        except ValueError as exc:
            _mb._raise_if_task_cancel_requested(task)
            raise _mb._TaskError(code="package_hash_mismatch", message=str(exc)) from exc
        log_ctx["package_sha256_check"] = sha_check
        _mb._raise_if_task_cancel_requested(task)

        try:
            inspected = await _mb.asyncio.to_thread(_mb._inspect_package_sync, package_path)
        except Exception as exc:
            raise _mb._TaskError(code="install_failed", message=str(exc)) from exc
        _mb._raise_if_task_cancel_requested(task)
        plugins = inspected.plugins
        if len(plugins) > 1:
            raise _mb._TaskError(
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
            raise _mb._TaskError(code="install_failed", message=f"invalid package id: {package_id!r}")

        installed_package_id = (
            package_id
            if manual_takeover
            else getattr(entry, "package_id", "") or installed_plugin_id
        )
        if not manual_takeover and package_id != installed_package_id:
            raise _mb._TaskError(
                code="package_id_change",
                message=(
                    "plugin identity mismatch: package id changes are not supported during replacement: "
                    f"installed={installed_package_id!r} incoming={package_id!r}"
                ),
            )

        override_package_version: str | None = None
        if continues_builtin_override:
            override_package_version = await asyncio.to_thread(
                _validate_continues_builtin_override_package,
                package_path,
                inspected,
                expected_version=payload.version or "",
            )

        preview_inputs = None
        if preview_fingerprint is not None:
            user_plugins_root = await asyncio.to_thread(path_policy.user_plugins_root.resolve)
            resolved_plugin_dir = await asyncio.to_thread(plugin_dir.resolve)
            if (
                not plugins
                or plugins[0].plugin_id != installed_plugin_id
                or not await asyncio.to_thread(catalog.is_user_managed_code_path, plugin_dir)
                or resolved_plugin_dir != (user_plugins_root / entry.directory_name).resolve()
            ):
                raise _mb._TaskError(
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
                raise _mb._TaskError(
                    code="plugin_upgrade_preview_unavailable", message="Could not read upgrade metadata",
                ) from exc
            await _wait_for_upgrade_confirmation(task, preview)
            payload, market_release = await _recheck_confirmed_upgrade(task, payload, package_path)
            if continues_builtin_override:
                authoritative_release = await _upgrade_override_release(payload, market_release)
                if override_package_version is not None:
                    authoritative_version = str(
                        authoritative_release.get("version") or payload.version or ""
                    ).strip()
                    if authoritative_version != override_package_version:
                        raise _mb._TaskError(
                            code="market_release_mismatch",
                            message=(
                                f"builtin override version mismatch: expected {authoritative_version!r}, "
                                f"got {override_package_version!r}"
                            ),
                            http_status=409,
                        )

        market_override = _mb._build_market_override(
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
        if not manual_takeover and isinstance(getattr(entry, "source_detail", None), SourceDetailMarket):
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
            "payload_hash": market_detail_dict.get("payload_hash") or getattr(inspected, "payload_hash", None),
            "published_at": str(market_detail_dict.get("published_at") or _mb._utc_iso_now()),
            "previous_version": previous_version,
        }
        from plugin.server.infrastructure.autostart_approvals import (
            is_autostart_approved,
        )

        was_autostart_approved = await _mb.asyncio.to_thread(
            is_autostart_approved,
            installed_plugin_id,
        )
        tx_request = InstallTransactionRequest(
            plugin_id=installed_plugin_id,
            channel="market",
            reason="user_requested",
            source_detail=source_detail_for_tx,
            package_id=package_id,
            profile_installed=False,
            autostart_approved=was_autostart_approved,
            reset_permissions_on_channel_change=manual_takeover,
            migrate_profiles=True,
        )

        async def prepare_payload(new_plugin_dir: Path) -> dict[str, Any]:
            cli_service = await _mb.get_plugin_cli_service()
            filename = _mb._extract_filename(payload.package_url)
            expected_toml_id = str(payload.expected_plugin_toml_id or "").strip()
            if expected_toml_id and expected_toml_id != installed_plugin_id:
                raise ValueError(
                    f"plugin identity mismatch: Market declared '{expected_toml_id}' "
                    f"but active plugin is '{installed_plugin_id}'"
                )
            unpack_result = await _mb.asyncio.to_thread(
                cli_service._extract_single_plugin_into_dir_sync,
                package=package_path,
                dest_dir=new_plugin_dir,
                plugins_root=path_policy.user_plugins_root,
                expected_plugin_id=installed_plugin_id,
                expected_package_id=package_id,
                forced_directory_name=Path(entry.directory_name).name,
            )
            install_dict: dict[str, Any] = {
                "channel": "market",
                "directory_name": new_plugin_dir.name,
                "plugin_id": installed_plugin_id,
                "version": source_detail_for_tx["version"],
                "package_sha256": source_detail_for_tx["package_sha256"],
                "payload_hash": unpack_result.get("payload_hash") or source_detail_for_tx["payload_hash"],
                "published_at": source_detail_for_tx["published_at"],
                "previous_version": previous_version,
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
            if continues_builtin_override:
                from plugin.server.application.plugins.lifecycle_service import (
                    plugin_registry_service,
                )

                await plugin_registry_service.validate_plugin_runtime_source(
                    plugin_id=installed_plugin_id,
                    config_path=new_plugin_dir / "plugin.toml",
                )

        def mark_rollback_running() -> None:
            _mb._set_task_stage(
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
        _mb._raise_if_task_cancel_requested(task)
        _mb._set_task_stage(
            task,
            status="installing",
            stage="replace",
            progress=0.8,
            message="正在写入新版本...",
        )
        task["rollback"] = {"prepared": True, "restored": False}
        try:
            replacement = await _mb._replace_market_plugin_transaction(
                manager=mgr,
                expected_plugin_id=expected_plugin_id,
                original_entry=entry,
                original_entry_fingerprint=entry_fingerprint,
                installed_package_id=installed_package_id,
                plugin_dir=plugin_dir,
                layout=_mb.resolve_plugin_layout(installed_plugin_id, plugin_dir),
                prepare_payload=prepare_payload,
                transaction_request=tx_request,
                catalog=catalog,
                host_state_store=host_store,
                post_commit_validate_channel=post_commit_validate_channel,
                on_rollback_start=mark_rollback_running,
                manual_snapshot_sha256=manual_snapshot_sha256,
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
            raise _mb._TaskError(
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

        result = _mb._with_market_operation_status(
            dict(replacement.payload_result),
            operation="upgrade",
            restarted=replacement.restarted,
            rollback_status=replacement.rollback_status,
        )
        rel_code_path = getattr(replacement, "rel_code_path", None)
        backup_dir = None
        if rel_code_path:
            result["rel_code_path"] = rel_code_path
        task["rollback"] = {
            "prepared": True,
            "backup_dir": str(backup_dir) if backup_dir is not None else None,
            "rel_code_path": rel_code_path,
            "restored": False,
        }

        task["progress"] = 1.0
        task["stage"] = "completed"
        task["message"] = "升级成功"
        task["result"] = result

        if isinstance(result, dict) and "install_source_warning" in result:
            task["install_source_warning"] = result["install_source_warning"]
    finally:
        _mb._cleanup_download_file(package_path)


def _build_market_override(
    payload: MarketInstallRequest,
    *,
    mode: str,
    directory_name: str | None = None,
) -> dict[str, Any]:
    """Construct the ``install_source_override`` dict for upload_and_install.

    The CLI service checks the saved package against the Market digest
    before installing a replacement and records the digest it computes.
    """
    from . import market_bridge as _mb

    override = {
        "channel": "market",
        "mode": mode,
        "market_detail": {
            "plugin_market_id": payload.plugin_id or "",
            "version": payload.version or "",
            "package_url": getattr(payload, "canonical_package_url", None) or payload.package_url,
            "channel": payload.channel or "stable",
            "package_sha256": (payload.package_sha256 or "").lower(),
            "payload_hash": payload.payload_hash,
            "published_at": payload.published_at or _mb._utc_iso_now(),
            # v2 (Option C): identity check — passed through to PluginCliService
            # which compares it against the unpacked plugin.toml id.
            "expected_plugin_toml_id": payload.expected_plugin_toml_id,
        },
    }
    if mode == "override_builtin" and payload.verified_builtin_manifest_sha256:
        override["override_confirmation"] = {
            "builtin_manifest_sha256": payload.verified_builtin_manifest_sha256,
        }
    verified_manual_snapshot_sha256 = str(
        getattr(payload, "verified_manual_snapshot_sha256", None) or ""
    ).strip()
    if mode in {"upgrade", "reinstall"} and verified_manual_snapshot_sha256:
        # Internal evidence only: market_install strips caller-provided values
        # and sets this after rebuilding the exact manual takeover plan.
        override["manual_takeover_snapshot_sha256"] = verified_manual_snapshot_sha256
    if directory_name:
        override["directory_name"] = directory_name
    return override


def _verify_sha256_file(
    path: Path,
    expected_hash: str | None,
) -> Literal["passed", "mismatch"]:
    """Verify sha256 from a downloaded file; raise ValueError on mismatch."""
    from . import market_bridge as _mb

    raw = _mb._normalize_required_sha256(expected_hash)

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    actual = digest.hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


def _verify_sha256(
    content: bytes,
    expected_hash: str | None,
    task: dict[str, Any],
) -> Literal["passed", "mismatch"]:
    """Verify sha256; raise ValueError on missing, invalid, or mismatch.

    Returns the structured-log status string for ``log_ctx``.
    """
    from . import market_bridge as _mb

    raw = _mb._normalize_required_sha256(expected_hash)

    _mb._set_task_stage(
        task,
        status="verifying",
        stage="verify",
        progress=0.7,
        message="正在校验文件完整性...",
    )

    actual = hashlib.sha256(content).hexdigest().lower()
    if actual != raw:
        raise ValueError(
            f"SHA256 校验失败\n  期望: {raw}\n  实际: {actual}"
        )
    return "passed"


def _post_install_payload_check(
    payload: MarketInstallRequest,
    result: Any,
) -> None:
    """Best-effort payload_hash double-check after a successful install.

    Mismatch is logged but does not fail the install — Market's
    ``payload_hash`` may legitimately drift from the unpacked
    ``[payload].hash`` under archive normalisation.
    """
    from . import market_bridge as _mb

    if not payload.payload_hash or not isinstance(result, dict):
        return
    install_block = result.get("install") or {}
    installed_payload_hash = install_block.get("payload_hash") or ""
    if (
        installed_payload_hash
        and installed_payload_hash.lower() != payload.payload_hash.lower()
    ):
        _mb.logger.warning(
            "Payload hash mismatch after install: expected={}, got={}",
            payload.payload_hash,
            installed_payload_hash,
        )


def _utc_iso_now() -> str:
    """Current UTC time in ISO 8601 with microsecond precision and ``Z`` suffix."""

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _DownloadAttemptError(ValueError):
    """Download failure with a stable category and explicit retry policy."""

    def __init__(
        self, message: str, *, code: str = "download_failed",
        details: dict[str, Any] | None = None, retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.details = details
        self.retryable = retryable


def _download_task_error(exc: Exception) -> _TaskError:
    from . import market_bridge as _mb
    if isinstance(exc, _mb._DownloadAttemptError):
        return _mb._TaskError(
            code=exc.code, message=str(exc), details=exc.details,
            retryable=exc.retryable,
        )
    return _mb._TaskError(code="download_failed", message=str(exc))


def _retry_from_github_direct(task: dict[str, Any], *, after_hash_mismatch: bool) -> bool:
    """Whether to retry a failed or mismatched download straight from GitHub.

    A routed download is retried once as a plain GitHub download within the
    same deadline: after a hash mismatch always, after a failure only when a
    specified mirror was chosen (auto mode already raced GitHub itself). An
    unrouted download is not a GitHub release and is never retried, nor is
    one whose deadline has passed. A retry switches the task's route to
    GitHub direct.
    """
    from . import market_bridge as _mb
    route: _mb._DownloadRoute | None = task.get("_download_route")
    if route is None or route.deadline <= _mb.time.monotonic():
        return False
    retry = bool(route.candidates) if after_hash_mismatch else route.direct_fallback
    if retry:
        task["_download_route"] = route.direct_only()
    return retry


def _prepare_direct_github_fallback(task: dict[str, Any], message: str) -> None:
    """Reset task progress before retrying a failed proxy via GitHub direct."""

    task["downloaded_bytes"] = 0
    task["total_bytes"] = None
    task["progress"] = 0.1
    task["message"] = message


async def _verify_downloaded_package_with_fallback(
    url: str,
    package_path: Path,
    expected_hash: str,
    task: dict[str, Any],
) -> tuple[Path, Literal["passed", "mismatch"]]:
    """Verify a package and retry one routed mismatch via GitHub direct."""
    from . import market_bridge as _mb

    expected_hash = _mb._normalize_required_sha256(expected_hash)
    verification_task = _mb.asyncio.create_task(
        _mb.asyncio.to_thread(
            _mb._verify_sha256_file,
            package_path,
            expected_hash,
        )
    )
    try:
        return package_path, await _mb.asyncio.shield(verification_task)
    except _mb.asyncio.CancelledError:
        await _mb._wait_for_verification_task(verification_task)
        _mb._cleanup_download_file(package_path)
        raise
    except ValueError:
        if not _mb._retry_from_github_direct(task, after_hash_mismatch=True):
            raise
        _mb._cleanup_download_file(package_path)
        _mb.logger.warning(
            "[market-download] package hash mismatch; retrying direct GitHub origin={}",
            _mb._safe_url_log_origin(url),
        )
        _mb._prepare_direct_github_fallback(
            task,
            "镜像下载内容校验失败，正在通过 GitHub 直连重试...",
        )
        try:
            direct_path = await _mb._download_package_once(url, task)
        except _mb._TaskCancelled:
            raise
        except _mb._DownloadAttemptError:
            raise
        except Exception as exc:
            raise _mb._DownloadAttemptError(str(exc)) from exc
        verification_task = _mb.asyncio.create_task(
            _mb.asyncio.to_thread(
                _mb._verify_sha256_file,
                direct_path,
                expected_hash,
            )
        )
        try:
            sha_check = await _mb.asyncio.shield(verification_task)
        except _mb.asyncio.CancelledError:
            await _mb._wait_for_verification_task(verification_task)
            _mb._cleanup_download_file(direct_path)
            raise
        except Exception:
            _mb._cleanup_download_file(direct_path)
            raise
        return direct_path, sha_check


async def _wait_for_verification_task(verification_task: asyncio.Task[Any]) -> None:
    """Wait for a cancelled verification worker before deleting its file.

    ``asyncio.to_thread`` cancellation leaves the worker thread running.  The
    SHA-256 verifier keeps the package file open, so especially on Windows the
    caller must wait for it to close the handle before unlinking the package.
    """
    from . import market_bridge as _mb

    while not verification_task.done():
        try:
            await _mb.asyncio.shield(verification_task)
        except _mb.asyncio.CancelledError:
            # Preserve the original cancellation after the worker has exited;
            # a repeated cancellation must not let cleanup race the file handle.
            continue
        except Exception:
            # The worker is done. Its result is irrelevant because cancellation
            # takes precedence for the request being cleaned up.
            break


def _download_package_result(
    result: Path | tuple[Path, str],
    requested_url: str,
) -> tuple[Path, str]:
    """Normalize a package result, including the URL that supplied its bytes."""

    if isinstance(result, tuple):
        return result
    return result, requested_url


async def _download_package(url: str, task: dict[str, Any]) -> tuple[Path, str]:
    """Download a package, retrying a failed routed proxy via GitHub direct."""
    from . import market_bridge as _mb

    try:
        return await _mb._download_package_once(url, task), url
    except _mb._DownloadAttemptError as exc:
        if not exc.retryable:
            raise
        if not _mb._retry_from_github_direct(task, after_hash_mismatch=False):
            raise
        _mb.logger.warning(
            "[market-download] proxy failed; retrying direct GitHub origin={}",
            _mb._safe_url_log_origin(url),
        )
        _mb._prepare_direct_github_fallback(
            task,
            "镜像下载失败，正在通过 GitHub 直连重试...",
        )
        return await _mb._download_package_once(url, task), url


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


def _extract_filename(url: str) -> str:
    """Extract filenames from URLs."""
    from . import market_bridge as _mb
    from urllib.parse import urlparse, unquote
    path = urlparse(url).path
    name = unquote(path.rsplit("/", 1)[-1]) if "/" in path else "package.neko-plugin"
    # Ensure a valid suffix.
    if not any(name.endswith(s) for s in _mb._ALLOWED_SUFFIXES):
        name = name + ".neko-plugin"
    return name
