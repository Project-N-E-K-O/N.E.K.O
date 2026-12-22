"""Run one admitted Market task from release resolution through reporting."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from plugin.server.infrastructure.package_sources import (
    DownloadPreferences,
    download_candidates,
    is_github_release,
)

from .download import _DownloadRoute
from .source import MarketInstallRequest
from .tasks import (
    _TaskCancelled,
    _TaskError,
    _finalize_task_cancelled,
    _finalize_task_failure,
    _finalize_task_success,
    _raise_if_task_cancel_requested,
    _set_task_stage,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketInstallWorker:
    load_preferences: Callable[[], tuple[DownloadPreferences, Any]]
    warm_routes: Callable[[str, DownloadPreferences], Coroutine[Any, Any, None]]
    cancel_warmup: Callable[[asyncio.Task[None]], Awaitable[None]]
    bind_release: Callable[[MarketInstallRequest], Awaitable[tuple[MarketInstallRequest, dict[str, Any]]]]
    download_timeout: float
    install: Callable[[dict[str, Any], MarketInstallRequest, dict[str, Any]], Awaitable[None]]
    upgrade: Callable[..., Awaitable[None]]
    record_download: Callable[[MarketInstallRequest, str], None]
    report_install: Callable[[MarketInstallRequest, dict[str, Any]], Awaitable[None]]
    logger: Any
    set_stage: Callable[..., None] = _set_task_stage

    async def execute(self, task_id: str, task: dict[str, Any], payload: MarketInstallRequest) -> None:
        started_at = time.monotonic()
        log_ctx: dict[str, Any] = {
            "task_id": task_id,
            "mode": payload.mode,
            "plugin_id": payload.plugin_id or "",
            "version": payload.version or "",
            "package_sha256_check": "skipped",
        }

        try:
            _raise_if_task_cancel_requested(task)
            self.set_stage(
                task, status="pending", stage="pending", progress=0.0,
                message="正在核对市场发布信息...",
            )
            preferences, _ = await asyncio.to_thread(self.load_preferences)
            warmup = asyncio.create_task(
                self.warm_routes(payload.canonical_package_url or payload.package_url, preferences),
                name=f"market-route-warmup-{task_id}",
            )
            try:
                payload, market_release = await self.bind_release(payload)
            except _TaskError:
                _raise_if_task_cancel_requested(task)
                raise
            finally:
                # Connections opened while the catalogue answered are pooled;
                # one still connecting is not worth delaying the download for.
                await self.cancel_warmup(warmup)
            # A GitHub release is fetched from its catalogue URL over the routes
            # the saved download preferences choose; anything else as requested.
            if is_github_release(payload.canonical_package_url or ""):
                payload = payload.model_copy(update={"package_url": payload.canonical_package_url})
                task["_download_route"] = _DownloadRoute(
                    candidates=tuple(download_candidates(payload.package_url, preferences)),
                    direct_fallback=preferences.mode == "specified",
                    deadline=time.monotonic() + self.download_timeout,
                )
            _raise_if_task_cancel_requested(task)
            if payload.mode in ("install", "override_builtin"):
                await self.install(task, payload, log_ctx)
            elif payload.mode == "upgrade":
                await self.upgrade(task, payload, log_ctx, market_release=market_release)
            elif payload.mode == "reinstall":
                await self.upgrade(
                    task, payload, log_ctx,
                    record_as_reinstall=True, market_release=market_release,
                )
            else:  # pragma: no cover — Pydantic Literal already enforces this
                raise _TaskError(
                    code="invalid_mode",
                    message=f"unknown mode: {payload.mode}",
                )
        except _TaskCancelled as exc:
            _finalize_task_cancelled(task, exc, started_at, log_ctx, logger=self.logger)
        except _TaskError as exc:
            _finalize_task_failure(task, exc, started_at, log_ctx, logger=self.logger)
        except Exception as exc:
            self.logger.exception(
                "Market install task {} hit unexpected error: {}",
                task_id,
                exc,
            )
            _finalize_task_failure(
                task,
                _TaskError(code="internal_error", message=str(exc)),
                started_at,
                log_ctx,
                logger=self.logger,
            )
        else:
            _finalize_task_success(task, started_at, log_ctx, logger=self.logger)
            self.record_download(payload, task_id)
            await self.report_install(payload, task)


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


def record_market_download_best_effort(
    payload: MarketInstallRequest,
    task_id: str,
    *,
    post_count: Callable[..., Coroutine[Any, Any, None]],
    pending: set[asyncio.Task[None]],
    logger: Any,
) -> None:
    """Report a successful plugin-center download without a Market login.

    An override installs the Market package over a bundled copy and counts
    as an install.

    Send the HTTP request in the background so the local operation completes
    independently of Market's response.
    """

    market_id = _market_numeric_plugin_id(payload.plugin_id)
    if market_id is None:
        return
    operation = "install" if payload.mode == "override_builtin" else payload.mode
    # Repeated reports for the same task must reuse the same event ID.
    event_id = str(uuid5(NAMESPACE_URL, f"market-download:{task_id}"))
    request = post_count(
        market_id,
        operation=operation,
        event_id=event_id,
        version=payload.version,
        channel=payload.channel,
        package_sha256=payload.package_sha256,
    )
    try:
        task = asyncio.create_task(request, name="market-download-count")
    except Exception as exc:
        request.close()
        logger.warning(
            "[market-download-count] scheduling failed plugin_id={} error={} errno={}",
            market_id,
            type(exc).__name__,
            exc.errno if isinstance(exc, OSError) else None,
        )
        return
    pending.add(task)
    task.add_done_callback(pending.discard)
