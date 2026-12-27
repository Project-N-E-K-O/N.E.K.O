"""Own the Market task registry and admission, confirmation and cancellation rules."""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import Any

from plugin.server.application.install_source import InstallSourceManager
from plugin.server.application.plugins.installation_transactions import is_manual_takeover_entry

from .source import (
    MarketInstallRequest,
    MarketManualTakeoverConfirmationResponse,
    MarketOverrideConfirmationResponse,
    _find_active_user_entry,
    _market_entry_fingerprint,
    _market_release_request_error,
)
from .tasks import _set_task_stage


class MarketQueueError(Exception):
    """A rejected task command. The transport serializes the original detail."""

    def __init__(self, status_code: int, detail: str | dict[str, str]) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketInstallQueue:
    """A queue and its workers share one registry on the plugin host event loop."""

    tasks: dict[str, dict[str, Any]]
    workers: dict[str, asyncio.Task[None]]
    execute: Callable[[str, MarketInstallRequest], Coroutine[Any, Any, None]]
    get_source_manager: Callable[[], InstallSourceManager | None]
    confirm_builtin: Callable[[MarketInstallRequest], Awaitable[MarketOverrideConfirmationResponse]]
    confirm_manual: Callable[[MarketInstallRequest], Awaitable[MarketManualTakeoverConfirmationResponse]]
    release_error: Callable[[MarketInstallRequest], str | None] = _market_release_request_error
    set_stage: Callable[..., None] = _set_task_stage
    ttl_seconds: float = 3600
    max_entries: int = 200

    def is_running(self, task_id: str, task: Mapping[str, Any]) -> bool:
        worker = self.workers.get(task_id)
        if worker is not None and callable(getattr(worker, "done", None)):
            return not worker.done()
        return task.get("completed_at") is None

    def cleanup(self) -> None:
        """Keep active workers, even if an older terminal task has a newer timestamp."""
        now = time.time()
        expired = [
            task_id
            for task_id, task in self.tasks.items()
            if not self.is_running(task_id, task)
            and now - float(task.get("completed_at") or task.get("created_at") or 0) > self.ttl_seconds
        ]
        for task_id in expired:
            self.tasks.pop(task_id, None)
            self.workers.pop(task_id, None)

        if len(self.tasks) <= self.max_entries:
            return
        overflow = len(self.tasks) - self.max_entries
        terminal = [
            item for item in self.tasks.items()
            if not self.is_running(item[0], item[1])
        ]
        ordered = sorted(
            terminal,
            key=lambda item: (float(item[1].get("completed_at") or item[1].get("created_at") or 0), item[0]),
        )
        for task_id, _task in ordered[:overflow]:
            self.tasks.pop(task_id, None)
            self.workers.pop(task_id, None)

    async def enqueue(
        self, payload: MarketInstallRequest, *, preview: bool = False,
    ) -> str:
        task_payload, base_fingerprint = await self._check_request(payload, payload.expected_current_version)
        # Confirmations may yield to another submission. Reserve without another await.
        self.cleanup()
        market_plugin_id = str(payload.plugin_id).strip()
        for existing in self.tasks.values():
            if existing.get("_market_plugin_id") != market_plugin_id:
                continue
            if existing["status"] in {"completed", "failed", "canceled"}:
                continue
            # Returning the existing task ID would grant cancellation control.
            raise MarketQueueError(
                status_code=409,
                detail={"code": "market_install_conflict", "message": "Conflicting Market install request"},
            )
        task_id = secrets.token_urlsafe(16)
        self.tasks[task_id] = {
            "_market_plugin_id": market_plugin_id,
            "task_id": task_id,
            "status": "pending",
            "stage": "pending",
            "progress": 0.0,
            "message": "任务已创建",
            "downloaded_bytes": 0,
            "total_bytes": None,
            "result": None,
            "error": None,
            "error_code": None,
            "created_at": time.time(),
            "completed_at": None,
            "rollback": None,
            "cancel_requested": False,
        }
        if base_fingerprint is not None:
            self.tasks[task_id]["_upgrade_base_fingerprint"] = base_fingerprint
            self.tasks[task_id]["_requires_upgrade_preview"] = preview
        worker = None
        try:
            worker = self.execute(task_id, task_payload)
            self.workers[task_id] = asyncio.create_task(worker, name=f"market-install-{task_id}")
        except BaseException:
            self.tasks.pop(task_id, None)
            if worker is not None:
                worker.close()
            raise
        return task_id

    async def _check_request(
        self, payload: MarketInstallRequest, expected_current_version: str | None,
    ) -> tuple[MarketInstallRequest, tuple[object, ...] | None]:
        request_error = self.release_error(payload)
        if request_error is not None:
            raise MarketQueueError(
                status_code=400,
                detail={"code": "market_release_mismatch", "message": request_error},
            )
        # ``exclude=True`` affects serialization only; Pydantic still accepts these
        # fields from request bodies. Strip all caller-provided server evidence and
        # add back only values verified during this request.
        task_payload = payload.model_copy(
            update={
                "verified_builtin_manifest_sha256": None,
                "verified_manual_snapshot_sha256": None,
            }
        )

        if payload.mode == "override_builtin":
            supplied_token = (payload.confirmation_token or "").strip()
            if not supplied_token:
                raise MarketQueueError(
                    status_code=409,
                    detail={
                        "code": "override_confirmation_required",
                        "message": "confirm the current builtin override plan before install",
                    },
                )
            rebuilt = await self.confirm_builtin(payload)
            if not secrets.compare_digest(
                supplied_token,
                rebuilt.confirmation_token,
            ):
                raise MarketQueueError(
                    status_code=409,
                    detail={
                        "code": "override_confirmation_changed",
                        "message": "builtin or Market package changed after confirmation",
                    },
                )
            task_payload = task_payload.model_copy(
                update={
                    "verified_builtin_manifest_sha256": rebuilt.builtin_manifest_sha256,
                }
            )

        # Replacement requires one exact active user candidate. A manual
        # candidate is accepted only with confirmation bound to its current
        # ownership and replaceable content snapshot.
        base_fingerprint = None
        if payload.mode in ("upgrade", "reinstall"):
            mgr = self.get_source_manager()
            expected_plugin_id = payload.expected_plugin_toml_id or payload.plugin_id or ""
            entry = _find_active_user_entry(mgr, expected_plugin_id) if mgr is not None else None
            supplied_token = (payload.confirmation_token or "").strip()
            if supplied_token and (entry is None or not is_manual_takeover_entry(entry)):
                raise MarketQueueError(
                    status_code=409,
                    detail={"code": "manual_takeover_plan_changed", "message": "Plugin ownership changed"},
                )
            if expected_current_version is not None:
                recorded_version = getattr(getattr(entry, "source_detail", None), "version", None)
                if (
                    getattr(entry, "channel", None) != "market"
                    or recorded_version != expected_current_version
                    or not expected_current_version.strip()
                ):
                    raise MarketQueueError(
                        status_code=409,
                        detail={"code": "plugin_upgrade_plan_changed", "message": "The installed version changed"},
                    )
                base_fingerprint = _market_entry_fingerprint(entry)
            if entry is None:
                raise MarketQueueError(
                    status_code=400,
                    detail={
                        "code": "plugin_not_installed_for_upgrade",
                        "message": (
                            f"plugin {expected_plugin_id!r} has no active market lock "
                            "entry; cannot upgrade / reinstall"
                        ),
                    },
                )
            if is_manual_takeover_entry(entry):
                if not supplied_token:
                    raise MarketQueueError(
                        status_code=409,
                        detail={
                            "code": "manual_takeover_confirmation_required",
                            "message": "confirm ownership transfer before replacing the manual plugin",
                        },
                    )
                # Bind the worker to the same ownership snapshot as the confirmation.
                base_fingerprint = _market_entry_fingerprint(entry)
                rebuilt = await self.confirm_manual(payload)
                current = _find_active_user_entry(mgr, expected_plugin_id)
                if (
                    current is None
                    or _market_entry_fingerprint(current) != base_fingerprint
                    or not secrets.compare_digest(supplied_token, rebuilt.confirmation_token)
                ):
                    raise MarketQueueError(
                        status_code=409,
                        detail={
                            "code": "manual_takeover_plan_changed",
                            "message": "manual plugin or Market package changed after confirmation",
                        },
                    )
                task_payload = task_payload.model_copy(
                    update={
                        "verified_manual_snapshot_sha256": rebuilt.manual_snapshot_sha256,
                    }
                )
            elif getattr(entry, "channel", "market") != "market":
                raise MarketQueueError(
                    status_code=409,
                    detail={
                        "code": "plugin_replacement_source_unsupported",
                        "message": "only Market or confirmed manual plugins can be replaced",
                    },
                )
        return task_payload, base_fingerprint

    def status(self, task_id: str) -> dict[str, Any]:
        self.cleanup()
        task = self.tasks.get(task_id)
        if not task:
            raise MarketQueueError(status_code=404, detail="任务不存在")
        return task

    def confirm(self, task_id: str) -> dict[str, Any]:
        self.cleanup()
        task = self.tasks.get(task_id)
        if not task:
            raise MarketQueueError(status_code=404, detail="Upgrade task not found")
        confirmation = task.get("_upgrade_decision")
        if task.get("status") != "awaiting_confirmation" or confirmation is None or task.get("cancel_requested"):
            raise MarketQueueError(
                status_code=409,
                detail={"code": "plugin_upgrade_plan_changed", "message": "The upgrade preview is no longer pending"},
            )
        if asyncio.get_running_loop().time() >= task["_upgrade_deadline"]:
            raise MarketQueueError(
                status_code=409,
                detail={"code": "plugin_upgrade_preview_expired", "message": "The upgrade preview expired"},
            )
        self.set_stage(
            task, status="verifying", stage="verify", progress=0.7, message="Checking the confirmed upgrade",
        )
        confirmation.set()
        return task

    def cancel(self, task_id: str) -> dict[str, Any]:
        task = self.status(task_id)
        if task.get("status") in {"completed", "failed", "canceled"}:
            raise MarketQueueError(status_code=409, detail="安装任务已结束")
        if task.get("stage") in {"install", "replace", "rollback", "completed"}:
            raise MarketQueueError(status_code=409, detail="安装已进入写入阶段，无法安全取消")

        task["cancel_requested"] = True
        task["message"] = "正在取消安装..."
        if confirmation := task.get("_upgrade_decision"):
            confirmation.set()
        return task
