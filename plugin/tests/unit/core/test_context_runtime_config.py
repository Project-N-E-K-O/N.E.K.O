from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import pytest

from plugin.core import context as context_module
from plugin.core.context import PluginContext


class _Logger:
    def warning(self, *args, **kwargs) -> None:
        self.last_warning = (args, kwargs)

    def debug(self, *args, **kwargs) -> None:
        self.last_debug = (args, kwargs)


class _Instance:
    def __init__(self) -> None:
        self.refreshed: list[dict[str, object]] = []

    def refresh_runtime_config(self, effective_config: dict[str, object]) -> None:
        self.refreshed.append(effective_config)


def _make_ctx(tmp_path: Path) -> PluginContext:
    return PluginContext(
        plugin_id="demo",
        config_path=tmp_path / "demo" / "plugin.toml",
        logger=_Logger(),  # type: ignore[arg-type]
        status_queue=None,
    )


@pytest.mark.plugin_unit
def test_push_message_fast_mode_true_emits_runtime_deprecation_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(context_module, "zmq", None)
    ctx = _make_ctx(tmp_path)

    with pytest.warns(DeprecationWarning, match="fast_mode.*later release"):
        ctx.push_message(parts=[], fast_mode=True)


@pytest.mark.plugin_unit
def test_context_removes_legacy_config_arbitration_state_and_disk_bypass(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)

    assert hasattr(ctx, "_config_lock")
    assert ctx._config_rev == 0
    assert ctx._effective_config is None

    for removed_attr in (
        "_effective_config_uncertain",
        "_effective_config_gen",
        "_effective_config_publish_seq",
        "_last_notified_config_seq",
        "_config_write_lock",
        "_get_local_config_payload",
        "_merge_config_copy",
    ):
        assert not hasattr(ctx, removed_attr), f"legacy attribute should be removed: {removed_attr}"
    assert not hasattr(context_module, "_CrossLoopAsyncLock")


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_context_get_own_config_returns_in_memory_snapshot_without_rpc(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    ctx._apply_config_snapshot(
        {"plugin": {"id": "demo"}, "feature": {"enabled": True}},
        config_rev=1,
        allow_equal_rev=True,
        notify=False,
    )

    async def _fail_rpc(**_kwargs: object) -> dict[str, object]:
        raise AssertionError("cached get_own_config must not issue an RPC")

    ctx._send_request_and_wait_async = _fail_rpc  # type: ignore[method-assign]

    payload = await ctx.get_own_config()
    assert payload["config"] == {"plugin": {"id": "demo"}, "feature": {"enabled": True}}
    assert payload["config_rev"] == 1

    # Returned copy must be isolated from internal cache.
    payload["config"]["feature"]["enabled"] = False
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"enabled": True}}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_context_get_own_config_miss_fetches_via_rpc_and_refreshes_runtime(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance
    rpc_calls: list[dict[str, object]] = []

    async def _rpc(**kwargs: object) -> dict[str, object]:
        rpc_calls.append(dict(kwargs))
        return {
            "plugin_id": "demo",
            "config": {"plugin": {"store": {"enabled": True}}},
            "config_rev": 2,
        }

    ctx._send_request_and_wait_async = _rpc  # type: ignore[method-assign]

    payload = await ctx.get_own_effective_config()

    assert len(rpc_calls) == 1
    assert rpc_calls[0]["request_type"] == "PLUGIN_CONFIG_GET"
    assert payload["config"] == {"plugin": {"store": {"enabled": True}}}
    assert ctx._effective_config == {"plugin": {"store": {"enabled": True}}}
    assert ctx._config_rev == 2
    assert instance.refreshed == [{"plugin": {"store": {"enabled": True}}}]


@pytest.mark.plugin_unit
def test_context_monotonic_config_rev_rejects_stale_snapshots_and_rolls_back_guarded(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance

    applied_1, old_1, cur_1 = ctx._apply_config_snapshot({"v": 1}, config_rev=1)
    assert applied_1 is True
    assert old_1 == {}
    assert cur_1 == {"v": 1}
    assert ctx._config_rev == 1

    # Equal rev rejected (unless allow_equal_rev=True)
    applied_eq, _, _ = ctx._apply_config_snapshot({"v": 999}, config_rev=1)
    assert applied_eq is False
    assert ctx._effective_config == {"v": 1}

    # Newer rev accepted
    applied_3, old_3, cur_3 = ctx._apply_config_snapshot({"v": 3}, config_rev=3)
    assert applied_3 is True
    assert old_3 == {"v": 1}
    assert cur_3 == {"v": 3}
    assert ctx._config_rev == 3

    # Older rev (2 < 3) ignored
    applied_2, _, _ = ctx._apply_config_snapshot({"v": 2}, config_rev=2)
    assert applied_2 is False
    assert ctx._effective_config == {"v": 3}
    assert ctx._config_rev == 3

    # Rollback with stale expected_rev is skipped
    assert ctx._rollback_config_snapshot({"v": 1}, expected_rev=2) is False
    assert ctx._effective_config == {"v": 3}

    # Rollback matching current rev restores snapshot and notifies runtime helpers
    assert ctx._rollback_config_snapshot({"v": 1}, expected_rev=3) is True
    assert ctx._effective_config == {"v": 1}
    assert ctx._config_rev == 3  # rev stays monotonic
    assert instance.refreshed == [{"v": 1}, {"v": 3}, {"v": 1}]


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_context_update_and_replace_apply_host_rev_and_leave_cache_untouched_on_failure(
    tmp_path: Path,
) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance
    ctx._apply_config_snapshot({"feature": {"v": 1}}, config_rev=1, notify=False)

    # 1. Failed update leaves cache untouched and propagates error
    async def _fail(**_kwargs: object) -> dict[str, object]:
        raise RuntimeError("PERSISTENCE_TIMEOUT")

    ctx._send_request_and_wait_async = _fail  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="PERSISTENCE_TIMEOUT"):
        await ctx.update_own_config({"feature": {"v": 2}})
    assert ctx._effective_config == {"feature": {"v": 1}}
    assert ctx._config_rev == 1
    assert instance.refreshed == []

    # 2. Successful update installs full_config + config_rev from host reply
    async def _ok_update(**kwargs: object) -> dict[str, object]:
        assert kwargs["request_type"] == "PLUGIN_CONFIG_UPDATE"
        return {
            "success": True,
            "config": {"feature": {"v": 2}},
            "full_config": {"plugin": {"id": "demo"}, "feature": {"v": 2}},
            "config_rev": 2,
        }

    ctx._send_request_and_wait_async = _ok_update  # type: ignore[method-assign]
    upd = await ctx.update_own_config({"feature": {"v": 2}})
    assert upd["config_rev"] == 2
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"v": 2}}
    assert ctx._config_rev == 2
    assert instance.refreshed[-1] == {"plugin": {"id": "demo"}, "feature": {"v": 2}}

    # 3. Successful replace installs full_config + config_rev from host reply
    async def _ok_replace(**kwargs: object) -> dict[str, object]:
        assert kwargs["request_type"] == "PLUGIN_CONFIG_REPLACE"
        return {
            "success": True,
            "config": {"plugin": {"id": "demo"}, "fresh": True},
            "full_config": {"plugin": {"id": "demo"}, "fresh": True},
            "config_rev": 3,
        }

    ctx._send_request_and_wait_async = _ok_replace  # type: ignore[method-assign]
    rep = await ctx.replace_own_config({"fresh": True})
    assert rep["config_rev"] == 3
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "fresh": True}
    assert ctx._config_rev == 3
    assert instance.refreshed[-1] == {"plugin": {"id": "demo"}, "fresh": True}


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_context_profile_rpcs_install_host_returned_full_config_and_rev(
    tmp_path: Path,
) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance
    ctx._apply_config_snapshot({"feature": {"mode": "base"}}, config_rev=1, notify=False)
    calls: list[str] = []

    async def _rpc(**kwargs: object) -> dict[str, object]:
        req_type = str(kwargs["request_type"])
        calls.append(req_type)
        if req_type == "PLUGIN_CONFIG_PROFILE_UPSERT":
            if kwargs["request_data"]["make_active"]:  # type: ignore[index]
                return {
                    "profile": {"name": "work"},
                    "config": {"feature": {"mode": "work"}},
                    "affected_active": True,
                    "full_config": {"plugin": {"id": "demo"}, "feature": {"mode": "work"}},
                    "config_rev": 2,
                }
            return {
                "profile": {"name": "draft"},
                "config": {"feature": {"mode": "draft"}},
                "affected_active": False,
            }
        if req_type == "PLUGIN_CONFIG_PROFILE_ACTIVATE":
            return {
                "config_profiles": {"active": "draft", "files": {"draft": "profiles/draft.toml"}},
                "full_config": {"plugin": {"id": "demo"}, "feature": {"mode": "draft"}},
                "config_rev": 3,
            }
        if req_type == "PLUGIN_CONFIG_PROFILE_DELETE":
            return {
                "removed": True,
                "affected_active": True,
                "full_config": {"plugin": {"id": "demo"}, "feature": {"mode": "base"}},
                "config_rev": 4,
            }
        raise AssertionError(f"unexpected rpc: {req_type}")

    ctx._send_request_and_wait_async = _rpc  # type: ignore[method-assign]

    # Inactive profile upsert leaves active cache untouched
    await ctx.upsert_own_profile_config("draft", {"feature": {"mode": "draft"}}, make_active=False)
    assert ctx._effective_config == {"feature": {"mode": "base"}}
    assert ctx._config_rev == 1

    # Active profile upsert installs rev=2 immediately without a second GET round-trip
    await ctx.upsert_own_profile_config("work", {"feature": {"mode": "work"}}, make_active=True)
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"mode": "work"}}
    assert ctx._config_rev == 2

    # Activate installs rev=3
    await ctx.set_own_active_profile("draft")
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"mode": "draft"}}
    assert ctx._config_rev == 3

    # Delete active installs rev=4
    await ctx.delete_own_profile_config("draft")
    assert ctx._effective_config == {"plugin": {"id": "demo"}, "feature": {"mode": "base"}}
    assert ctx._config_rev == 4

    assert calls == [
        "PLUGIN_CONFIG_PROFILE_UPSERT",
        "PLUGIN_CONFIG_PROFILE_UPSERT",
        "PLUGIN_CONFIG_PROFILE_ACTIVATE",
        "PLUGIN_CONFIG_PROFILE_DELETE",
    ]
    assert len(instance.refreshed) == 3


@pytest.mark.plugin_unit
@pytest.mark.asyncio
@pytest.mark.parametrize("bad_timeout", [True, float("nan"), float("inf"), "bad"])
@pytest.mark.parametrize("op", ["update", "replace", "upsert", "delete", "activate"])
async def test_context_invalid_timeout_fails_before_rpc(
    tmp_path: Path,
    bad_timeout: object,
    op: str,
) -> None:
    ctx = _make_ctx(tmp_path)
    ctx._apply_config_snapshot({"feature": {"v": 1}}, config_rev=1, notify=False)

    async def _fail_rpc(**_kwargs: object) -> dict[str, object]:
        raise AssertionError("invalid timeout must fail before sending RPC")

    ctx._send_request_and_wait_async = _fail_rpc  # type: ignore[method-assign]

    with pytest.raises((TypeError, ValueError)):
        if op == "update":
            await ctx.update_own_config({"feature": {"v": 2}}, timeout=bad_timeout)  # type: ignore[arg-type]
        elif op == "replace":
            await ctx.replace_own_config({"feature": {"v": 2}}, timeout=bad_timeout)  # type: ignore[arg-type]
        elif op == "upsert":
            await ctx.upsert_own_profile_config("dev", {"feature": {"v": 2}}, timeout=bad_timeout)  # type: ignore[arg-type]
        elif op == "delete":
            await ctx.delete_own_profile_config("dev", timeout=bad_timeout)  # type: ignore[arg-type]
        else:
            await ctx.set_own_active_profile("dev", timeout=bad_timeout)  # type: ignore[arg-type]

    assert ctx._effective_config == {"feature": {"v": 1}}
    assert ctx._config_rev == 1


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_send_request_and_wait_async_waits_for_downlink_ready_and_respects_pump_scope(
    tmp_path: Path,
) -> None:
    ctx = _make_ctx(tmp_path)
    ctx._downlink_ready = threading.Event()
    sent: list[tuple[str, float]] = []

    class _FakePeer:
        async def request(self, request_type: str, payload: dict, *, timeout: float) -> dict[str, object]:
            del payload
            sent.append((request_type, timeout))
            return {"ok": True}

    ctx._rpc_peer = _FakePeer()  # type: ignore[assignment]

    # 1. Outside pump scope with _downlink_ready unset: times out cleanly if never set.
    with pytest.raises(TimeoutError, match="plugin downlink not ready"):
        await ctx._send_request_and_wait_async(
            method_name="get_own_base_config",
            request_type="PLUGIN_CONFIG_BASE_GET",
            request_data={"plugin_id": "demo"},
            timeout=0.05,
        )
    assert sent == []

    # 2. Inside _downlink_pump_scope() (e.g., lifecycle.startup or config_change):
    #    proceeds immediately even while _downlink_ready is cleared.
    with ctx._downlink_pump_scope():
        res = await ctx._send_request_and_wait_async(
            method_name="get_own_base_config",
            request_type="PLUGIN_CONFIG_BASE_GET",
            request_data={"plugin_id": "demo"},
            timeout=1.0,
        )
    assert res == {"ok": True}
    assert len(sent) == 1

    # 3. Outside pump scope, proceeds once _downlink_ready becomes set before timeout.
    timer = threading.Timer(0.05, ctx._downlink_ready.set)
    timer.start()
    try:
        res2 = await ctx._send_request_and_wait_async(
            method_name="get_own_base_config",
            request_type="PLUGIN_CONFIG_BASE_GET",
            request_data={"plugin_id": "demo"},
            timeout=1.0,
        )
    finally:
        timer.cancel()
    assert res2 == {"ok": True}
    assert len(sent) == 2
    assert 0.0 < sent[1][1] < 1.0


@pytest.mark.plugin_unit
def test_context_notify_lock_skips_stale_notification_and_guards_rollback(tmp_path: Path) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance

    assert hasattr(ctx, "_config_notify_lock")
    assert ctx._last_notified_config_rev == 0

    ctx._apply_config_snapshot({"v": 1}, config_rev=1)
    assert ctx._last_notified_config_rev == 1

    # Simulate Thread A applying rev=2 under _config_lock, then pausing before acquiring
    # _config_notify_lock while Thread B applies and notifies rev=3.
    entered_notify_lock = threading.Event()
    release_rev2 = threading.Event()
    rev3_notified = threading.Event()

    class _BlockingNotifyLock:
        def __init__(self, inner: threading.Lock) -> None:
            self._inner = inner
            self._first_wait = True

        def __enter__(self) -> None:
            if threading.current_thread().name == "rev2-thread" and self._first_wait:
                self._first_wait = False
                entered_notify_lock.set()
                assert release_rev2.wait(timeout=5.0)
            self._inner.acquire()

        def __exit__(self, *args: object) -> None:
            self._inner.release()

    ctx._config_notify_lock = _BlockingNotifyLock(threading.Lock())

    def _apply_rev2() -> None:
        ctx._apply_config_snapshot({"v": 2}, config_rev=2)

    t2 = threading.Thread(target=_apply_rev2, name="rev2-thread")
    t2.start()
    assert entered_notify_lock.wait(timeout=5.0)

    # Thread B applies and notifies rev=3 while Thread A hasn't entered _config_notify_lock yet.
    ctx._apply_config_snapshot({"v": 3}, config_rev=3)
    rev3_notified.set()
    release_rev2.set()
    t2.join(timeout=5.0)
    assert not t2.is_alive()

    assert ctx._config_rev == 3
    assert ctx._last_notified_config_rev == 3
    assert instance.refreshed == [{"v": 1}, {"v": 3}]

    # Rollback matching current rev=3 notifies, while stale expected_rev=2 is ignored.
    assert ctx._rollback_config_snapshot({"v": 1}, expected_rev=2) is False
    assert ctx._rollback_config_snapshot({"v": 1}, expected_rev=3) is True
    assert instance.refreshed == [{"v": 1}, {"v": 3}, {"v": 1}]


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_context_unversioned_get_own_config_does_not_overwrite_concurrent_config_update(
    tmp_path: Path,
) -> None:
    ctx = _make_ctx(tmp_path)
    instance = _Instance()
    ctx._instance = instance
    entered_rpc = asyncio.Event()
    release_rpc = asyncio.Event()

    async def _slow_unversioned_get(**_kwargs: object) -> dict[str, object]:
        entered_rpc.set()
        await release_rpc.wait()
        # No config_rev in reply
        return {"plugin_id": "demo", "config": {"source": "stale_unversioned_get"}}

    ctx._send_request_and_wait_async = _slow_unversioned_get  # type: ignore[method-assign]

    get_task = asyncio.create_task(ctx.get_own_config())
    await entered_rpc.wait()

    # While get_own_config is in flight, a versioned CONFIG_UPDATE (rev=1) arrives.
    applied, _, _ = ctx._apply_config_snapshot({"source": "config_update_rev1"}, config_rev=1)
    assert applied is True
    release_rpc.set()
    await get_task

    assert ctx._config_rev == 1
    assert ctx._effective_config == {"source": "config_update_rev1"}
    assert instance.refreshed == [{"source": "config_update_rev1"}]
