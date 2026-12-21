"""Progress, cancellation points and terminal results shared by Market workers."""

from __future__ import annotations

import dataclasses
import time
from typing import Any, Literal


@dataclasses.dataclass
class _TaskError(Exception):
    """Market task failure exposed as a stable error code.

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
    *,
    logger: Any,
) -> None:
    """Mark task completed and emit one structured info log line."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "completed"
    task["stage"] = "completed"
    task["progress"] = 1.0
    task["completed_at"] = time.time()
    if not task.get("message"):
        task["message"] = "完成"
    logger.info(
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
    *,
    logger: Any,
) -> None:
    """Mark task failed and emit one structured error log line."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "failed"
    task["stage"] = task.get("stage") or "failed"
    task["progress"] = task.get("progress", 0.0)
    task["error"] = err.message
    task["error_code"] = err.code
    task["error_details"] = err.details
    task["retryable"] = err.retryable
    task["completed_at"] = time.time()
    task["message"] = _human_message_for(err.code) or err.message
    logger.error(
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
    *,
    logger: Any,
) -> None:
    """Mark a cooperatively cancelled task as terminal without reporting failure."""

    duration_ms = int((time.monotonic() - started_at) * 1000)
    task["status"] = "canceled"
    task["stage"] = "canceled"
    task["completed_at"] = time.time()
    task["error"] = None
    task["error_code"] = err.code
    task["message"] = err.message
    logger.info(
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
    return _HUMAN_MESSAGES.get(code, "")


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
    if task.get("cancel_requested"):
        raise _TaskCancelled(code="install_cancelled", message="安装已取消")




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
