"""Fresh Market installs and confirmed built-in overrides use the project CLI."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from plugin.server.application.install_source import InstallSourceError, InstallSourceManager
from plugin.server.application.plugins.source_switch import SourceSwitchError
from plugin.server.domain.errors import ServerDomainError

from .download import MarketArchive
from .source import MarketInstallRequest, _build_market_override, _extract_filename
from .tasks import _TaskError, _with_market_operation_status


async def install(
    task: dict[str, Any],
    payload: MarketInstallRequest,
    log_ctx: dict[str, Any],
    *,
    archive: MarketArchive,
    get_source_manager: Callable[[], InstallSourceManager | None],
    get_cli: Callable[[], Awaitable[Any]],
    logger: Any,
    build_override: Callable[..., dict[str, Any]] = _build_market_override,
) -> None:
    """Install a fresh market plugin (mode=install).

    Reuses the original download → verify → ``upload_and_install`` path
    but threads the v2 fields (``channel`` / ``published_at``) through
    to the lock record.
    """
    install_source_manager = get_source_manager()
    if install_source_manager is not None and bool(
        getattr(install_source_manager, "is_degraded", False)
    ):
        raise _TaskError(
            code="install_source_read_only",
            message="Market installation requires a writable install-source lock",
            http_status=503,
        )

    async with archive.acquire(task, payload, log_ctx, message="正在下载插件包...") as package_path:
        payload, _ = await archive.recheck(task, payload, package_path)
        archive.set_stage(
            task,
            status="installing",
            stage="install",
            progress=0.8,
            message="正在安装插件...",
        )

        filename = _extract_filename(payload.package_url)
        operation: Literal["install", "override_builtin"] = (
            "override_builtin" if payload.mode == "override_builtin" else "install"
        )
        market_override = build_override(payload, mode=operation)

        try:
            cli_service = await get_cli()
            result = await cli_service.upload_and_install(
                filename=filename,
                package_path=str(package_path),
                on_conflict=payload.on_conflict,
                install_source_override=market_override,
            )
        except InstallSourceError as exc:
            if exc.code == "lock_write_failed":
                raise _TaskError(
                    code="lock_write_failed",
                    message=str(exc.message),
                ) from exc
            raise _TaskError(code="internal_error", message=str(exc.message)) from exc
        except SourceSwitchError as exc:
            task["rollback"] = exc.as_payload()
            raise _TaskError(code=exc.code, message=str(exc)) from exc
        except ServerDomainError as exc:
            raise _TaskError(
                code=exc.code.lower(),
                message=exc.message,
                http_status=exc.status_code,
            ) from exc
        except Exception as exc:
            raise _TaskError(code="install_failed", message=str(exc)) from exc

    _post_install_payload_check(payload, result, logger=logger)
    unpack_result = result.get("unpack") if isinstance(result, dict) else None
    install_result = result.get("install") if isinstance(result, dict) else None
    restarted = bool(
        (unpack_result.get("restarted") if isinstance(unpack_result, dict) else False)
        or (install_result.get("restarted") if isinstance(install_result, dict) else False)
    )
    result = _with_market_operation_status(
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


def _post_install_payload_check(
    payload: MarketInstallRequest,
    result: Any,
    *,
    logger: Any,
) -> None:
    """Best-effort payload_hash double-check after a successful install.

    Mismatch is logged but does not fail the install — Market's
    ``payload_hash`` may legitimately drift from the unpacked
    ``[payload].hash`` under archive normalisation.
    """

    if not payload.payload_hash or not isinstance(result, dict):
        return
    install_block = result.get("install") or {}
    installed_payload_hash = install_block.get("payload_hash") or ""
    if (
        installed_payload_hash
        and installed_payload_hash.lower() != payload.payload_hash.lower()
    ):
        logger.warning(
            "Payload hash mismatch after install: expected={}, got={}",
            payload.payload_hash,
            installed_payload_hash,
        )
