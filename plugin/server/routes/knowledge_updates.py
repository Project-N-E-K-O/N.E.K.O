"""Local knowledge page. Only public work IDs and installed file hashes leave this device."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx2 as httpx
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from plugin.server.routes import knowledge_market as market, market_bridge as account
from plugin.server.routes.knowledge_publish import _json, _safe_market_base

router = APIRouter(prefix="/market/knowledge/updates", tags=["knowledge-market"])


def _authorize(request: Request, token: str):
    account._require_local_bridge_token_access(request)
    account._verify_token(token)


async def _catalog(path: str, **kwargs):
    base = market.MARKET_API_URL.rstrip("/")
    if not _safe_market_base(base):
        raise ValueError("market_not_connected")
    async with httpx.AsyncClient(timeout=8, **market.market_client_options(base)) as client:
        method = "POST" if "json" in kwargs else "GET"
        async with client.stream(method, base + "/api/v1/knowledge/packages/" + path, **kwargs) as response:
            response.raise_for_status()
            data = await _json(response)
            if not isinstance(data.get("items"), list):
                raise ValueError("invalid_response")
            return data


def _installed(state, *, available_only=True):
    busy = {item["pack_id"] for item in state["imports"] if item["state"] in market._UNDERWAY_STATES}
    result = {}
    for pack in state["subscriptions"]:
        sub = pack["subscription"]
        raw = sub["provider_package_id"]
        if not raw.isdecimal() or sub["channel"] != "stable" or sub["remote_id"] != f"knowledge/{raw}":
            continue
        key = int(raw)
        if available_only and (pack["broken"] or pack["pack_id"] in busy
                               or key in market._active_package_tasks or key in market._unsubscribing):
            continue
        result[key] = pack
    return result


def _matches(item: dict[str, Any], pack):
    # Market omits unknown installs entirely. Both numbers refer to approved releases.
    sub = pack["subscription"]
    return (all(item[k] == sub[k] for k in ("pack_id", "material_type", "channel", "remote_id"))
            and item["installed_sha256"] == sub["artifact_sha256"] and item["installed_version"] == sub["version"]
            and item["release_number"] > item["installed_number"] > 0
            and item["version"] != sub["version"] and item["sha256"] != sub["artifact_sha256"]
            and market._SHA256_RE.fullmatch(item["sha256"]))


@router.get("")
async def updates(request: Request, token: str):
    _authorize(request, token)
    # Main waits 30s for this route, including the local subscription read.
    deadline = asyncio.get_running_loop().time() + 25
    state = await market._installed_subscription_snapshot()
    installed = _installed(state)
    ids = list(installed)
    slots = asyncio.Semaphore(4)

    async def check_batch(batch):
        try:
            async with asyncio.timeout_at(deadline), slots:
                data = await _catalog("latest-versions", json=[
                    {"package_id": key, "sha256": installed[key]["subscription"]["artifact_sha256"]} for key in batch])
        except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError):
            return [], [installed[key]["pack_id"] for key in batch]
        results, missed = {}, set()
        for item in data["items"]:
            key = item.get("package_id") if isinstance(item, dict) else None
            if type(key) is not int or key not in batch:
                # A malformed row could belong to any pack without a verified result.
                missed.update(batch)
                continue
            pack = installed[key]
            try:
                if _matches(item, pack):
                    results[key] = {**item, "installed_entries": pack["entries"],
                                    "install_id": pack.get("install_id") or pack["installed_at"],
                                    "unread": item["release_number"] > pack.get("notified_release", 0)}
            except (KeyError, TypeError):
                missed.add(key)
        return list(results.values()), [installed[key]["pack_id"] for key in batch if key in missed and key not in results]

    items = []
    unchecked = []
    # Keep the original subscription order even when later batches finish first.
    batches = (check_batch(ids[offset:offset + 50]) for offset in range(0, len(ids), 50))
    for results, missed in await asyncio.gather(*batches):
        items.extend(results)
        unchecked.extend(missed)
    return {"ok": True, "items": items, "incomplete": bool(unchecked), "unchecked": unchecked,
            "running": _progress(state)["running"]}


class UpdateSelection(BaseModel):
    items: list[market.KnowledgeUpdateRequest] = Field(min_length=1, max_length=200)


@router.post("/install")
async def install(request: Request, token: str, data: UpdateSelection):
    _authorize(request, token)
    state = await market._installed_subscription_snapshot()
    installed = _installed(state)
    queued = []
    for item in data.items:
        pack = installed.pop(item.package_id, None)
        if pack and market.matches_install(item, pack):
            try:
                market._enqueue_subscription(item)
                queued.append(item.pack_id)
            except HTTPException:
                continue
    return {"ok": True, "queued": queued}


def _progress(state):
    # Even a completed plugin task may still have an uncommitted Memory import.
    running, failures = {}, {}
    for job in state["imports"]:
        if job.get("is_update") and job["state"] in market._UNDERWAY_STATES:
            running[job["pack_id"]] = job["subscription"]["artifact_sha256"]
    active = {pack["pack_id"]: pack["subscription"]["artifact_sha256"]
              for pack in state["subscriptions"] if not pack["broken"]}
    broken = [pack["pack_id"] for pack in state["subscriptions"] if pack["broken"]]
    for task in market._tasks.values():
        update = task.get("update")
        if not update:
            continue
        key = update.pack_id
        if task["task_id"] in market._task_workers or task["task_id"] in market._applies:
            running[key] = update.sha256
        if task["status"] == "failed":
            failures[key] = task["error_code"]
        else:
            failures.pop(key, None)
    return {"ok": True, "running": running, "installed": active, "broken": broken, "failures": failures}


@router.get("/progress")
async def progress(request: Request, token: str):
    _authorize(request, token)
    return _progress(await market._installed_subscription_snapshot())


@router.post("/notices")
async def notices(request: Request, token: str, data: dict):
    _authorize(request, token)
    try:
        return await market._main_call("POST", "subscriptions/notices", json_body=data)
    except market._TaskError as exc:
        raise HTTPException(503) from exc


@router.get("/history")
async def history(request: Request, token: str, package_id: int, after: int = Query(gt=0), before: int = Query(gt=0)):
    _authorize(request, token)
    if package_id not in _installed(await market._installed_subscription_snapshot(), available_only=False):
        raise HTTPException(404)
    try:
        data = await _catalog(f"{package_id}/history", params={"after": after, "before": before})
        return {**data, "ok": True}
    except (httpx.HTTPError, ValueError):
        return JSONResponse({"ok": False, "reason": "market_not_connected"}, status_code=503)
