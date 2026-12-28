"""The local discovery boundary uses the installed market identity only."""

import httpx2 as httpx
import pytest

from plugin.server.routes import knowledge_updates as updates
from plugin.tests.unit.server.test_knowledge_market import SHA, _import, _installed, _state, env as env

pytestmark = [pytest.mark.plugin_unit, pytest.mark.asyncio]


async def test_only_verified_installs_are_checked_and_network_failure_is_distinct(env, monkeypatch):
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    monkeypatch.setattr(updates.market, "_verify_token", lambda *_: None)
    main = env["main"]
    pack = dict(_installed(), installed_at="t1", entries=7, enabled=False)
    pack["subscription"]["remote_id"] = "knowledge/42"
    other = _installed("busy", package_id="23")
    other["subscription"]["remote_id"] = "knowledge/23"
    main.on("GET", "subscriptions", _state([pack, other], [_import("building", "busy", package_id="23")]))
    item = dict(package_id=42, pack_id=pack["pack_id"], remote_id="knowledge/42", channel="stable",
                material_type="knowledge", version="b", sha256="b" * 64, installed_sha256=SHA,
                installed_version="1.0.0", release_number=2, installed_number=1)

    async def catalog(path, json):
        assert path == "latest-versions"
        assert json == [{"package_id": 42, "sha256": SHA}]
        return {"items": [item, dict(item, material_type="corpus"), dict(item, installed_version="other")]}

    monkeypatch.setattr(updates, "_catalog", catalog)
    assert await updates.updates(None, "t") == {
        "ok": True, "running": {}, "items": [dict(item, installed_entries=7, install_id="t1", unread=True)], "incomplete": False, "unchecked": []}

    # An invalid record from a different market version must not hide its valid neighbour.
    main.on("GET", "subscriptions", _state([pack, other]))

    async def partial(*args, **kwargs):
        return {"items": [dict(item, package_id=23, pack_id="busy", remote_id="knowledge/23",
                               installed_number=None), {}, item]}

    monkeypatch.setattr(updates, "_catalog", partial)
    checked = await updates.updates(None, "t")
    assert [row["package_id"] for row in checked["items"]] == [42]
    assert checked["incomplete"] and checked["unchecked"] == ["busy"]
    main.on("GET", "subscriptions", _state([pack]))

    async def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(updates, "_catalog", offline)
    failed = await updates.updates(None, "t")
    assert failed["incomplete"] and failed["unchecked"] == [pack["pack_id"]]
    main.on("GET", "subscriptions", _state())
    assert await updates.updates(None, "t") == {"ok": True, "items": [], "incomplete": False, "unchecked": [], "running": {}}


@pytest.mark.parametrize("bad", [{}, None, {"package_id": "42"}, {"package_id": 999}])
async def test_unidentified_catalogue_row_keeps_only_unconfirmed_packs_unchecked(env, monkeypatch, bad):
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    pack = dict(_installed(), installed_at="t1", entries=7)
    pack["subscription"]["remote_id"] = "knowledge/42"
    other = _installed("other", package_id="23")
    other["subscription"]["remote_id"] = "knowledge/23"
    env["main"].on("GET", "subscriptions", _state([pack, other]))
    rows = [bad]

    async def catalog(*args, **kwargs):
        return {"items": rows}

    monkeypatch.setattr(updates, "_catalog", catalog)
    result = await updates.updates(None, "t")
    assert result["incomplete"] and result["unchecked"] == [pack["pack_id"], "other"]
    rows.append(dict(package_id=42, pack_id=pack["pack_id"], remote_id="knowledge/42", channel="stable",
                     material_type="knowledge", version="b", sha256="b" * 64, installed_sha256=SHA,
                     installed_version="1.0.0", release_number=2, installed_number=1))
    result = await updates.updates(None, "t")
    assert [item["package_id"] for item in result["items"]] == [42]
    assert result["unchecked"] == ["other"]
    rows.clear()
    assert not (await updates.updates(None, "t"))["incomplete"]


async def test_catalogue_batches_overlap_and_keep_successful_results_in_order(env, monkeypatch):
    import asyncio

    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    packs = []
    for number in range(1, 201):
        pack = dict(_installed(f"pack-{number}", package_id=str(number)), installed_at="t1", entries=1)
        pack["subscription"]["remote_id"] = f"knowledge/{number}"
        packs.append(pack)
    env["main"].on("GET", "subscriptions", _state(packs))
    started = []
    all_started = asyncio.Event()

    async def catalog(path, json):
        assert len(json) == 50
        key = json[0]["package_id"]
        started.append(key)
        if len(started) == 4:
            all_started.set()
        await all_started.wait()
        if key == 51:
            raise httpx.ReadTimeout("one unavailable batch")
        return {"items": [dict(package_id=key, pack_id=f"pack-{key}", remote_id=f"knowledge/{key}",
                               channel="stable", material_type="knowledge", version="2", sha256="b" * 64,
                               installed_sha256=SHA, installed_version="1.0.0", release_number=2, installed_number=1)]}

    monkeypatch.setattr(updates, "_catalog", catalog)
    result = await asyncio.wait_for(updates.updates(None, "t"), timeout=1)
    assert sorted(started) == [1, 51, 101, 151]
    assert [row["package_id"] for row in result["items"]] == [1, 101, 151]
    assert result["incomplete"] and result["unchecked"] == [f"pack-{i}" for i in range(51, 101)]


async def test_update_reserves_capacity_before_checking_installation(env, monkeypatch):
    import asyncio
    from fastapi import HTTPException

    market = updates.market
    monkeypatch.setattr(market, "_MAX_ACTIVE_SUBSCRIPTIONS", 1)
    started, release = asyncio.Event(), asyncio.Event()

    async def snapshot():
        started.set()
        await release.wait()
        return _state()

    env["main"].on("GET", "subscriptions", snapshot)
    update = market.KnowledgeUpdateRequest(package_id=42, pack_id="market-memes", installed_sha256="a" * 64,
                                           install_id="job", sha256=SHA, version="2")
    ordinary = market.KnowledgeSubscribeRequest(package_id=43, pack_id="other-pack", version="1")
    worker = market._task_workers[market._enqueue_subscription(update)["task_id"]]
    try:
        await asyncio.wait_for(started.wait(), timeout=1)
        with pytest.raises(HTTPException) as refused:
            market._enqueue_subscription(ordinary)
        assert refused.value.status_code == 429
    finally:
        release.set()
        await worker
    # A failed installation check must give the slot back.
    env["main"].on("POST", "subscriptions/apply", {"ok": True, "job_id": "j", "state": "queued"})
    task_id = market._enqueue_subscription(ordinary)["task_id"]
    await market._task_workers[task_id]
    assert market._tasks[task_id]["status"] == "completed"


async def test_confirmed_target_cannot_drift_and_staged_is_not_installed(env, monkeypatch):
    import asyncio
    market = updates.market
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    monkeypatch.setattr(market, "_verify_token", lambda *_: None)
    pack = dict(_installed(sha="a" * 64), installed_at="t1", install_id="job", entries=1)
    pack["subscription"]["remote_id"] = "knowledge/42"
    main = env["main"]
    main.on("GET", "subscriptions", _state([pack]))
    main.on("POST", "subscriptions/apply", {"ok": True, "job_id": "i", "state": "queued"})
    payload = dict(package_id=42, pack_id=pack["pack_id"], installed_sha256="a" * 64,
                   install_id="job", sha256=SHA, version="2")

    async def submit(**changes):
        selection = updates.UpdateSelection(items=[dict(payload, **changes)])
        return (await updates.install(None, "token", selection))["queued"]

    assert not await submit(install_id="old")
    fetch = market._fetch_version_descriptor

    async def current(request):
        descriptor = await fetch(request)
        return descriptor.model_copy(update={"remote_id": "knowledge/42"})

    monkeypatch.setattr(market, "_fetch_version_descriptor", current)
    assert await submit(sha256="c" * 64)
    await asyncio.gather(*market._task_workers.values())
    assert "POST subscriptions/apply" not in main.paths()
    assert await submit()
    await asyncio.gather(*market._task_workers.values())
    data = next(kwargs["data"] for _, path, kwargs in main.calls if path == "subscriptions/apply")
    assert data["install_id"] == "job" and data["installed_sha256"] == "a" * 64
    progress = await updates.progress(None, "token")
    assert progress["installed"][pack["pack_id"]] != SHA
    assert not progress["running"]


async def test_multi_selection_is_serial_and_a_failure_does_not_stop_other_packs(env, monkeypatch):
    import asyncio
    from plugin.tests.unit.server.test_knowledge_market import _descriptor

    market = updates.market
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    monkeypatch.setattr(market, "_verify_token", lambda *_: None)
    monkeypatch.setattr(market, "_update_lock", asyncio.Lock())
    installed, selection, seen = [], [], []
    for number in range(1, 7):
        key = f"pack-{number}"
        pack = dict(_installed(key, package_id=str(number), sha="a" * 64), install_id="job")
        pack["subscription"]["remote_id"] = f"knowledge/{number}"
        installed.append(pack)
        selection.append(dict(package_id=number, pack_id=key, install_id="job", installed_sha256="a" * 64,
                              version="2", sha256=SHA))
    main = env["main"]
    main.on("GET", "subscriptions", _state(installed))
    main.on("POST", "subscriptions/apply", {"ok": True, "job_id": "i", "state": "queued"})

    async def fetch(request):
        seen.append(("start", request.package_id))
        await asyncio.sleep(0)
        seen.append(("end", request.package_id))
        if request.package_id == 2:
            raise market._TaskError("market_auth_required", "sign in")
        return _descriptor(request.package_id, request.pack_id, request.version).model_copy(
            update={"remote_id": f"knowledge/{request.package_id}"})

    monkeypatch.setattr(market, "_fetch_version_descriptor", fetch)
    result = await updates.install(None, "token", updates.UpdateSelection(items=selection))
    assert len(result["queued"]) == 6
    await asyncio.wait_for(asyncio.gather(*market._task_workers.values()), timeout=3)
    assert seen == [(step, i) for i in range(1, 7) for step in ("start", "end")]
    assert main.paths().count("POST subscriptions/apply") == 5
    assert not env["reports"]
    assert (await updates.progress(None, "token"))["failures"] == {"pack-2": "market_auth_required"}


async def test_update_keeps_read_failure_distinct_from_a_changed_install(env):
    import asyncio

    market = updates.market
    payload = market.KnowledgeUpdateRequest(package_id=42, pack_id="market-memes", installed_sha256="a" * 64,
                                            install_id="job", sha256=SHA, version="2")
    env["main"].on("GET", "subscriptions", {"ok": False, "reason": "memory_server_unreachable"}, _state())
    for code, retryable in [("memory_server_unreachable", True), ("pack_changed", False)]:
        task_id = market._enqueue_subscription(payload)["task_id"]
        await asyncio.gather(market._task_workers[task_id])
        task = market._tasks[task_id]
        assert (task["error_code"], task["retryable"]) == (code, retryable)
    assert "POST subscriptions/apply" not in env["main"].paths()


async def test_unexpected_snapshot_error_finishes_update(env, monkeypatch):
    market = updates.market

    async def broken(*args):
        raise RuntimeError("unexpected snapshot error")

    monkeypatch.setattr(market, "_main_call", broken)
    payload = market.KnowledgeUpdateRequest(package_id=42, pack_id="market-memes", installed_sha256="a" * 64,
                                            install_id="job", sha256=SHA, version="2")
    task_id = market._enqueue_subscription(payload)["task_id"]
    await market._task_workers[task_id]
    task = market._tasks[task_id]
    assert task["completed_at"] is not None and task["error_code"] == "internal_error"


async def test_progress_distinguishes_broken_and_removed_subscriptions(env, monkeypatch):
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    pack = dict(_installed(), broken=True)
    env["main"].on("GET", "subscriptions", _state([pack]), _state())
    broken = await updates.progress(None, "t")
    assert broken["broken"] == [pack["pack_id"]] and not broken["installed"]
    removed = await updates.progress(None, "t")
    assert not removed["broken"] and not removed["installed"]


async def test_stalled_memory_import_releases_update_queue_without_false_success(env, monkeypatch):
    import asyncio
    market = updates.market
    monkeypatch.setattr(updates, "_authorize", lambda *_: None)
    monkeypatch.setattr(market, "_update_lock", asyncio.Lock())
    monkeypatch.setattr(market, "_UPDATE_WAIT_SECONDS", 0.05)
    pack = dict(_installed(sha="a" * 64), install_id="job")
    pack["subscription"]["remote_id"] = "knowledge/42"
    main = env["main"]
    admission = _state([pack])
    busy = _state([pack], [dict(_import("building"), is_update=True, job_id="i")])
    main.on("GET", "subscriptions", admission, admission,
            {"ok": False, "reason": "memory_server_unreachable"},
            market._TaskError("main_server_unavailable", "offline", retryable=True), busy)
    delays = []

    async def interrupted_reads(delay):
        assert market._update_lock.locked()
        delays.append(delay)
        if len(delays) >= 3:
            await asyncio.Event().wait()  # Never ends by itself: a stall must not let it finish before the limit.

    monkeypatch.setattr(market, "_sleep", interrupted_reads)
    main.on("POST", "subscriptions/apply", {"ok": True, "job_id": "i", "state": "queued"})
    fetch = market._fetch_version_descriptor

    async def current(request):
        return (await fetch(request)).model_copy(update={"remote_id": "knowledge/42"})

    monkeypatch.setattr(market, "_fetch_version_descriptor", current)
    item = dict(package_id=42, pack_id=pack["pack_id"], installed_sha256="a" * 64,
                install_id="job", sha256=SHA, version="2")
    response = await updates.install(None, "t", updates.UpdateSelection(items=[item]))
    assert response["queued"] == [pack["pack_id"]]
    await asyncio.wait_for(asyncio.gather(*market._task_workers.values()), timeout=1)
    assert delays == [1, 2, 4]
    assert not market._update_lock.locked()
    state = await updates.progress(None, "t")
    assert state["running"][pack["pack_id"]] == SHA
    assert state["installed"][pack["pack_id"]] == "a" * 64
    assert "POST subscriptions/remove" not in main.paths()
