"""The control channel of the stack under test.

A third HTTP app in the child process, on its own loopback port and on the
same event loop as the two servers under test. The orchestrator uses it to
read and move simulated time and to collect what the child observed. It adds
no route to, and reads no state of, the product apps.

Routes (all under ``/nekobox``):

- ``GET  /state``       -- simulated and real time, readiness, what is in flight
- ``POST /advance``     -- fast-forward to a simulated time, wake point by wake point (or in one jump)
- ``POST /wait_quiet``  -- wait in real time until nothing is in flight
- ``GET  /timers``      -- pending timers with who scheduled them (diagnostics)
- ``GET  /calls``       -- outbound calls finished since a cursor
- ``GET  /wakes``       -- wake points fired since a cursor
- ``GET  /net``         -- host names resolved and addresses connected to
- ``GET  /desktop``     -- the simulated user's desktop as the product is shown it
- ``POST /desktop``     -- set it: window title, process, picture on screen, last input
- ``POST /shutdown``    -- stop the servers in order and exit
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from tests.nekobox.clock.sim_clock import SimClock
from tests.nekobox.clock.sim_loop import SimEventLoop
from tests.nekobox.stack.desktop import SimDesktop
from tests.nekobox.stack.instrument import CallTracker, NetAudit


@dataclass
class ChildState:
    """Everything the control routes need; filled in by the child entry."""

    clock: SimClock
    loop: SimEventLoop
    tracker: CallTracker
    audit: NetAudit
    ports: dict[str, int]
    shims: list[str] = field(default_factory=list)
    desktop: SimDesktop = field(default_factory=SimDesktop)
    boot: int = 1
    ready: bool = False
    failure: str = ""
    shutdown_requested: asyncio.Event | None = None
    shutdown_reason: str = ""

    def request_shutdown(self, reason: str) -> None:
        if not self.shutdown_reason:
            self.shutdown_reason = reason
        if self.shutdown_requested is not None:
            self.shutdown_requested.set()


class AdvanceRequest(BaseModel):
    to_epoch: float | None = None
    by_seconds: float | None = None
    max_real_seconds: float | None = None
    #: One jump, waking nobody on the way (the lid of the laptop closed): see SimEventLoop.advance_to.
    at_once: bool = False


class WaitQuietRequest(BaseModel):
    max_real_seconds: float = 30.0


class ShutdownRequest(BaseModel):
    reason: str = "orchestrator"


class DesktopRequest(BaseModel):
    """Only the fields that are sent change. ``touch`` marks a key press or click now."""

    window_title: str | None = None
    process_name: str | None = None
    screenshot_path: str | None = None
    gpu_utilization: float | None = None
    cpu_percent: float | None = None
    attended: bool | None = None
    touch: bool = False


def build_control_app(state: ChildState) -> FastAPI:
    app = FastAPI(title="nekobox control", docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/nekobox/state")
    async def get_state() -> dict[str, Any]:
        return {
            "pid": os.getpid(),
            "boot": state.boot,
            "ready": state.ready,
            "failure": state.failure,
            "ports": state.ports,
            "clock": state.clock.snapshot(),
            "busy": state.loop.nb_busy_reason(),
            "inflight": state.tracker.inflight(),
            "executor_jobs": state.loop.nb_executor_jobs(),
            "totals": dict(state.tracker.totals),
            "shims": state.shims,
            "shutdown_reason": state.shutdown_reason,
        }

    @app.post("/nekobox/advance")
    async def advance(request: AdvanceRequest) -> dict[str, Any]:
        if (request.to_epoch is None) == (request.by_seconds is None):
            raise HTTPException(status_code=422, detail="give exactly one of to_epoch / by_seconds")
        now = time.time()
        target = request.to_epoch if request.to_epoch is not None else now + float(request.by_seconds or 0.0)
        if target < now - 1.0 and request.to_epoch is not None:
            # Simulated time never goes back; say so instead of silently doing nothing.
            return {"stats": {"reached": True, "already_past_seconds": now - target}, "clock": state.clock.snapshot()}
        try:
            stats = await state.loop.advance_to(
                target, max_real_seconds=request.max_real_seconds, at_once=request.at_once
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"stats": stats.to_dict(), "clock": state.clock.snapshot()}

    @app.post("/nekobox/wait_quiet")
    async def wait_quiet(request: WaitQuietRequest) -> dict[str, Any]:
        quiet = await state.loop.wait_quiet(max_real_seconds=request.max_real_seconds)
        return {"quiet": quiet, "busy": state.loop.nb_busy_reason(), "clock": state.clock.snapshot()}

    @app.get("/nekobox/timers")
    async def timers(limit: int = 200, product_only: bool = False) -> dict[str, Any]:
        rows = state.loop.nb_pending_timers()
        if product_only:
            rows = [row for row in rows if row["product"]]
        return {"count": len(rows), "timers": rows[: max(1, limit)]}

    @app.get("/nekobox/calls")
    async def calls(since: int = 0) -> dict[str, Any]:
        return state.tracker.calls_since(max(0, since))

    @app.get("/nekobox/wakes")
    async def wakes(since: int = 0) -> dict[str, Any]:
        return state.loop.nb_wakes_since(max(0, since))

    @app.get("/nekobox/net")
    async def net() -> dict[str, Any]:
        return state.audit.snapshot()

    @app.get("/nekobox/desktop")
    async def get_desktop() -> dict[str, Any]:
        return state.desktop.snapshot()

    @app.post("/nekobox/desktop")
    async def set_desktop(request: DesktopRequest) -> dict[str, Any]:
        fields = request.model_dump(exclude_unset=True)
        if fields.get("cpu_percent") is None:
            fields.pop("cpu_percent", None)
        if fields.get("attended") is None:
            fields.pop("attended", None)
        try:
            return state.desktop.update(fields)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/nekobox/shutdown")
    async def shutdown(request: ShutdownRequest) -> dict[str, Any]:
        state.request_shutdown(request.reason)
        return {"ok": True}

    return app


__all__ = ["ChildState", "build_control_app"]
