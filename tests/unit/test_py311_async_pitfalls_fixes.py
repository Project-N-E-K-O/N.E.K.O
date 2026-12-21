"""Regression tests for Python 3.11 async pitfall fixes across backend modules."""

from __future__ import annotations

import ast
import asyncio
import gc
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]


# ── Part I: strong-ref retention & done cleanup for fire-and-forget tasks ────


async def test_proactive_delivery_retains_and_cleans_up_delivery_task():
    from main_logic.proactive_delivery import ProactiveDeliveryManager

    started = asyncio.Event()
    release = asyncio.Event()

    async def deliver(_callbacks):
        started.set()
        await release.wait()

    mgr = ProactiveDeliveryManager(deliver=deliver, min_gap_s=0.0, inflight_timeout_s=5.0)
    try:
        mgr.submit({"text": "hello"})
        await asyncio.wait_for(started.wait(), 1.0)
        assert len(mgr._delivery_tasks) == 1
        gc.collect()
        assert len(mgr._delivery_tasks) == 1
        release.set()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(mgr._delivery_tasks) == 0
    finally:
        release.set()
        mgr.reset_gate()


async def test_onebot_client_retains_and_cleans_up_login_info_task():
    from utils.connection.onebot.onebot_client import OneBotClient

    started = asyncio.Event()
    release = asyncio.Event()

    client = OneBotClient(onebot_url="ws://127.0.0.1:1", token="secret")

    async def fake_fetch_login_info():
        started.set()
        await release.wait()

    client._fetch_login_info_async = fake_fetch_login_info

    class FakeSocket:
        close_code = None
        remote_address = ("127.0.0.1", 1)
        request = SimpleNamespace(path="/?access_token=secret", headers={})

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    await client._handle_client(FakeSocket())
    await asyncio.wait_for(started.wait(), 1.0)
    assert len(client._background_tasks) == 1
    gc.collect()
    assert len(client._background_tasks) == 1
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert len(client._background_tasks) == 0


async def test_onebot_client_dial_forward_retains_and_cleans_up_login_info_task(monkeypatch):
    from utils.connection.onebot import onebot_client

    started = asyncio.Event()
    release = asyncio.Event()

    client = onebot_client.OneBotClient(
        onebot_url="ws://127.0.0.1:1", token="secret", direction="forward",
    )

    async def fake_fetch_login_info():
        started.set()
        await release.wait()

    class FakeForwardSocket:
        close_code = None

    async def fake_connect(*_args, **_kwargs):
        return FakeForwardSocket()

    client._fetch_login_info_async = fake_fetch_login_info
    monkeypatch.setattr(onebot_client.websockets, "connect", fake_connect)

    try:
        ok = await client._dial_forward()
        assert ok is True
        await asyncio.wait_for(started.wait(), 1.0)
        assert len(client._background_tasks) == 1
        gc.collect()
        assert len(client._background_tasks) == 1
        release.set()
        await asyncio.gather(*tuple(client._background_tasks))
        await asyncio.sleep(0)
        assert len(client._background_tasks) == 0
    finally:
        release.set()


async def test_visit_host_port_retains_and_cleans_up_owed_wrap_up_task():
    from main_routers.visit_router import host_port

    started = asyncio.Event()
    release = asyncio.Event()

    async def settle():
        started.set()
        await release.wait()

    mgr = SimpleNamespace(
        _reply_setup_depth=0,
        _turn_wrap_up_owed=True,
        _settle_owed_turn_wrap_up=settle,
    )
    host = host_port.ManagerHost("cat", mgr)
    host._hold_turn_wrap_up()
    before = set(host_port._owed_wrap_up_tasks)
    host.release_turn_wrap_up()
    await asyncio.wait_for(started.wait(), 1.0)
    added = host_port._owed_wrap_up_tasks - before
    assert len(added) == 1
    release.set()
    await asyncio.gather(*added)
    await asyncio.sleep(0)
    assert not (added & host_port._owed_wrap_up_tasks)


async def test_chatgpt_orphan_close_task_retained_and_cleaned_up(monkeypatch):
    from utils.llm_client import chatgpt_client

    ctor_entered = threading.Event()
    ctor_release = threading.Event()
    close_started = asyncio.Event()
    close_release = asyncio.Event()

    class FakeClient:
        def __init__(self, **_kwargs):
            ctor_entered.set()
            ctor_release.wait(2.0)

        async def aclose(self):
            close_started.set()
            await close_release.wait()

    monkeypatch.setattr(chatgpt_client, "ChatChatGPT", FakeClient)
    before = set(chatgpt_client._orphan_close_tasks)
    caller = asyncio.create_task(chatgpt_client.acreate_chatgpt_client())
    try:
        assert await asyncio.to_thread(ctor_entered.wait, 2.0)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(caller, 1.0)
        ctor_release.set()
        await asyncio.wait_for(close_started.wait(), 2.0)
        added = chatgpt_client._orphan_close_tasks - before
        assert len(added) == 1
        close_release.set()
        await asyncio.gather(*added)
        await asyncio.sleep(0)
        assert not (added & chatgpt_client._orphan_close_tasks)
    finally:
        ctor_release.set()
        close_release.set()


async def test_dsh_driver_close_session_retains_and_cleans_up_close_task():
    from nekopower.dsh.driver import DshRuntime

    started = asyncio.Event()
    release = asyncio.Event()

    driver = DshRuntime.__new__(DshRuntime)
    driver._closing_tasks = set()

    async def fake_do_close(_session, closed):
        started.set()
        await release.wait()
        if not closed.done():
            closed.set_result(None)

    driver._do_close = fake_do_close
    session = SimpleNamespace(closing=None)
    fut = driver._close_session(session)
    await asyncio.wait_for(started.wait(), 1.0)
    assert len(driver._closing_tasks) == 1
    release.set()
    await asyncio.wait_for(fut, 1.0)
    await asyncio.sleep(0)
    assert len(driver._closing_tasks) == 0


async def test_web_app_shutdown_tasks_retained_and_cleaned_up(monkeypatch):
    from app.main_server import web_app

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_shutdown(*_args, **_kwargs):
        started.set()
        await release.wait()

    monkeypatch.setattr(
        web_app.runtime,
        "get_start_config",
        lambda: {"browser_mode_enabled": True, "request_runtime_shutdown": lambda **_kw: None},
    )
    monkeypatch.setattr(web_app.runtime, "shutdown_server_async", fake_shutdown)
    before = set(web_app._shutdown_tasks)
    resp = await web_app.beacon_shutdown()
    assert resp["success"] is True
    await asyncio.wait_for(started.wait(), 1.0)
    added = web_app._shutdown_tasks - before
    assert len(added) == 1
    release.set()
    await asyncio.gather(*added)
    await asyncio.sleep(0)
    assert not (added & web_app._shutdown_tasks)

    started.clear()
    release.clear()
    monkeypatch.setenv("NEKO_RUNTIME_SHUTDOWN_TOKEN", "tok-123")
    monkeypatch.setattr(web_app.runtime, "request_application_shutdown_async", fake_shutdown)
    fake_request = SimpleNamespace(headers={"x-neko-runtime-shutdown-token": "tok-123"})
    before2 = set(web_app._shutdown_tasks)
    rt_resp = await web_app.runtime_shutdown(fake_request)
    assert rt_resp.status_code == 202
    await asyncio.wait_for(started.wait(), 1.0)
    added2 = web_app._shutdown_tasks - before2
    assert len(added2) == 1
    release.set()
    await asyncio.gather(*added2)
    await asyncio.sleep(0)
    assert not (added2 & web_app._shutdown_tasks)


async def test_cross_server_and_postgame_and_main_server_task_sets_exist():
    import app.main_server as main_server_pkg
    from main_logic import cross_server
    from main_routers.game_router import postgame

    assert isinstance(main_server_pkg._heartbeat_tasks, set)
    assert isinstance(cross_server._session_close_tasks, set)
    assert isinstance(postgame._postgame_nudge_tasks, set)

    # Verify _slot_maintainer retains and discards _safe_close tasks for both old and failed new sessions.
    both_entered = asyncio.Event()
    release = asyncio.Event()
    close_tasks_by_session: dict[object, asyncio.Task] = {}
    created_sessions: list[object] = []

    async def fake_safe_close(session):
        current = asyncio.current_task()
        assert current is not None
        close_tasks_by_session[session] = current
        if len(close_tasks_by_session) >= 2:
            both_entered.set()
        await release.wait()

    class FailingSession:
        def __init__(self):
            created_sessions.append(self)

        async def ws_connect(self, *_args, **_kwargs):
            raise OSError("refused")

    slot = cross_server._WSSlot("test", "ws://127.0.0.1:1", "cat")
    old_session = object()
    slot.session = old_session
    orig_safe_close = cross_server._safe_close
    orig_client_session = cross_server.aiohttp.ClientSession
    cross_server._safe_close = fake_safe_close
    cross_server.aiohttp.ClientSession = FailingSession
    maintainer = asyncio.create_task(cross_server._slot_maintainer(slot, backoff_min=10.0, backoff_max=10.0))
    try:
        await asyncio.wait_for(both_entered.wait(), 1.0)
        assert len(created_sessions) >= 1
        new_session = created_sessions[0]
        assert old_session in close_tasks_by_session
        assert new_session in close_tasks_by_session
        old_close_task = close_tasks_by_session[old_session]
        new_close_task = close_tasks_by_session[new_session]
        assert old_close_task in cross_server._session_close_tasks
        assert new_close_task in cross_server._session_close_tasks
        release.set()
        await asyncio.gather(old_close_task, new_close_task)
        await asyncio.sleep(0)
        assert old_close_task not in cross_server._session_close_tasks
        assert new_close_task not in cross_server._session_close_tasks
    finally:
        release.set()
        maintainer.cancel()
        await asyncio.gather(maintainer, return_exceptions=True)
        cross_server._safe_close = orig_safe_close
        cross_server.aiohttp.ClientSession = orig_client_session


async def test_postgame_realtime_nudge_task_retained_and_cleaned_up(monkeypatch):
    from main_routers.game_router import postgame

    started = asyncio.Event()
    release = asyncio.Event()
    nudge_task_holder: list[asyncio.Task] = []

    async def fake_nudge(*_args, **_kwargs):
        current = asyncio.current_task()
        assert current is not None
        nudge_task_holder.append(current)
        started.set()
        await release.wait()

    fake_session = object()

    async def fake_append_context(**_kwargs):
        return SimpleNamespace(appended=True, deduped=False)

    fake_mgr = SimpleNamespace(
        append_context=fake_append_context,
        trigger_voice_proactive_nudge=lambda *_args, **_kwargs: None,
    )

    monkeypatch.setattr(postgame, "_active_realtime_session", lambda _mgr: fake_session)
    monkeypatch.setattr(postgame, "_is_gemini_realtime_session", lambda _s: False)
    monkeypatch.setattr(postgame, "_build_game_postgame_context_text", lambda _a: "postgame summary")
    monkeypatch.setattr(postgame, "_run_postgame_realtime_nudge_task", fake_nudge)

    archive = {"game_type": "test", "session_id": "s1", "lanlan_name": "cat", "ended_at": "1"}
    try:
        res = await postgame._deliver_postgame_to_realtime(fake_mgr, archive, {"trigger_voice": True})
        assert res["ok"] is True
        assert res["nudge_scheduled"] is True
        await asyncio.wait_for(started.wait(), 1.0)
        assert len(nudge_task_holder) == 1
        nudge_task = nudge_task_holder[0]
        assert nudge_task in postgame._postgame_nudge_tasks
        gc.collect()
        assert nudge_task in postgame._postgame_nudge_tasks
        release.set()
        await nudge_task
        await asyncio.sleep(0)
        assert nudge_task not in postgame._postgame_nudge_tasks
    finally:
        release.set()


# ── Part II: asyncio.timeout preserves cancellation on simultaneous wake+cancel ─


@pytest.mark.parametrize("cancel_timing", ["same_tick", "after_wake_step"])
async def test_line_speaker_drive_simultaneous_wake_and_cancel(cancel_timing):
    from main_routers.visit_router.line_speaker import drive

    wake_holder: list = []

    class FakeSpeaker:
        done = False
        result = None

        def set_wake(self, cb):
            wake_holder.append(cb)

        def next_deadline(self):
            return 100.0

        def tick(self):
            return None

    task = asyncio.create_task(drive(FakeSpeaker(), clock=lambda: 0.0))
    try:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert len(wake_holder) == 1
        loop = asyncio.get_running_loop()
        wake_holder[0]()
        if cancel_timing == "same_tick":
            task.cancel()
        else:
            loop.call_soon(task.cancel)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1.0)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("cancel_timing", ["same_tick", "after_wake_step"])
async def test_nekopower_runtime_process_serve_simultaneous_item_and_cancel(monkeypatch, cancel_timing):
    from nekopower.runtime import core as runtime_core
    from nekopower.runtime import process as runtime_process

    put_holder: list = []

    def fake_read_pipe(_connection, _loop, put_nowait):
        put_holder.append(put_nowait)

    class FakeCore:
        idle = True

        def __init__(self, _bridge, _send):
            pass

        async def shutdown(self, timeout=5.0):
            return None

    class FakeConn:
        def send_bytes(self, _data):
            pass

    monkeypatch.setattr(runtime_process, "_read_pipe", fake_read_pipe)
    monkeypatch.setattr(runtime_core, "RuntimeCore", FakeCore)

    task = asyncio.create_task(runtime_process._serve(FakeConn(), {}))
    try:
        for _ in range(50):
            if put_holder:
                break
            await asyncio.sleep(0.01)
        assert len(put_holder) == 1
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        loop = asyncio.get_running_loop()
        # Deliver an invalid command payload right as _serve is cancelled; it must cancel cleanly.
        put_holder[0](b"{}")
        if cancel_timing == "same_tick":
            task.cancel()
        else:
            loop.call_soon(task.cancel)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 1.0)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("tail", ["shutdown", "eof"])
async def test_nekopower_runtime_process_serve_handles_buffered_command_before_shutdown(monkeypatch, tail):
    import json

    from nekopower.runtime import core as runtime_core
    from nekopower.runtime import process as runtime_process
    from nekopower.runtime import protocol

    put_holder: list = []
    core_holder: list = []

    def fake_read_pipe(_connection, _loop, put_nowait):
        put_holder.append(put_nowait)

    class FakeCore:
        idle = True

        def __init__(self, _bridge, _send):
            self.handled: list = []
            self.shutdown_saw_handled = False
            core_holder.append(self)

        async def handle(self, command):
            self.handled.append(command)

        async def shutdown(self, timeout=5.0):
            # Mirror RuntimeCore.shutdown(): returns without suspending when nothing is registered yet.
            self.shutdown_saw_handled = bool(self.handled)

    class FakeConn:
        def send_bytes(self, _data):
            pass

    monkeypatch.setattr(runtime_process, "_read_pipe", fake_read_pipe)
    monkeypatch.setattr(runtime_core, "RuntimeCore", FakeCore)

    task = asyncio.create_task(runtime_process._serve(FakeConn(), {}))
    try:
        for _ in range(50):
            if put_holder:
                break
            await asyncio.sleep(0.01)
        assert len(put_holder) == 1
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        cmd_bytes = json.dumps(protocol.dump(protocol.AbortCommand(session_id="alpha"))).encode("utf-8")
        put_holder[0](cmd_bytes)
        if tail == "shutdown":
            tail_item = json.dumps(protocol.dump(protocol.ShutdownCommand(reason="shutdown"))).encode("utf-8")
        else:
            tail_item = None
        put_holder[0](tail_item)

        await asyncio.wait_for(task, 2.0)
        assert len(core_holder) == 1
        assert len(core_holder[0].handled) == 1
        assert core_holder[0].shutdown_saw_handled is True
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


# ── Part III: bare excepts narrowed, weakref lock + fork reset, stop race ────


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/main_server/preload.py",
        "main_routers/websocket_router.py",
        "main_routers/workshop_router/ugc.py",
    ],
)
def test_no_bare_except_clauses_remain_in_fixed_files(rel_path):
    tree = ast.parse((REPO_ROOT / rel_path).read_bytes())
    bare_lines = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler) and node.type is None
    ]
    assert bare_lines == [], f"Bare except found in {rel_path} at lines {bare_lines}"


def test_master_emotion_tracker_registry_thread_safety_and_fork_lock_reset(monkeypatch):
    from main_logic.activity import master_emotion

    # Deterministic lock-usage check: both registration and lookup must acquire
    # _TRACKERS_BY_CHARACTER_LOCK, and dropping the last reference must evict the
    # tracker immediately without relying on full-heap gc.collect().
    real_lock = master_emotion._TRACKERS_BY_CHARACTER_LOCK
    lock_entries = 0

    class _TrackingLock:
        def __enter__(self):
            nonlocal lock_entries
            real_lock.acquire()
            lock_entries += 1
            return self

        def __exit__(self, exc_type, exc, tb):
            real_lock.release()
            return False

    monkeypatch.setattr(master_emotion, "_TRACKERS_BY_CHARACTER_LOCK", _TrackingLock())
    try:
        audit_key = "cat-lock-audit"
        audit_tracker = master_emotion.MasterEmotionTracker(audit_key)
        assert lock_entries == 1
        assert audit_key in master_emotion._TRACKERS_BY_CHARACTER
        assert master_emotion.gate_signal_for(audit_key, "hello") is None
        assert lock_entries == 2
        del audit_tracker
        assert audit_key not in master_emotion._TRACKERS_BY_CHARACTER
    finally:
        monkeypatch.undo()

    errors: list[Exception] = []
    stop = threading.Event()
    writer_keys = [f"cat-0-{idx}" for idx in range(10)] + [f"cat-1-{idx}" for idx in range(10)]
    shared_keys = [f"cat-shared-{idx}" for idx in range(5)]
    reader_keys = [f"cat-0-{idx}" for idx in range(10)] + shared_keys

    def writer(worker_id: int) -> None:
        try:
            for idx in range(150):
                # No gc.collect() in the loop on purpose: in a long-lived xdist
                # worker holding tens of thousands of collected tests, each full
                # gen-2 collection can take ~0.5-1.5s, so 16 calls across two
                # threads easily blow past the thread join timeout.
                # MasterEmotionTracker has no reference cycles, so `del tracker`
                # drops its refcount to 0 immediately and fires WeakValueDictionary
                # removal on every iteration.
                key = shared_keys[idx % len(shared_keys)] if idx % 3 == 0 else f"cat-{worker_id}-{idx % 10}"
                tracker = master_emotion.MasterEmotionTracker(key)
                _ = tracker.lanlan_name
                del tracker
        except Exception as exc:  # noqa: BLE001 - capture worker errors for assertion
            errors.append(exc)

    def reader() -> None:
        try:
            while not stop.is_set():
                for key in reader_keys:
                    master_emotion.gate_signal_for(key, "hello")
                # Yield once per sweep so a tight reader loop cannot starve
                # writer threads under GIL contention on loaded Windows CI runners.
                time.sleep(0)
        except Exception as exc:  # noqa: BLE001 - capture worker errors for assertion
            errors.append(exc)

    threads = [
        threading.Thread(target=writer, args=(0,), daemon=True),
        threading.Thread(target=writer, args=(1,), daemon=True),
        threading.Thread(target=reader, daemon=True),
    ]
    try:
        for t in threads:
            t.start()
        threads[0].join(timeout=10.0)
        threads[1].join(timeout=10.0)
    finally:
        stop.set()
        for t in threads:
            if t.is_alive():
                t.join(timeout=10.0)
    for t in threads:
        assert not t.is_alive(), f"Thread {t.name} did not exit within timeout"
    assert errors == []
    for key in (*writer_keys, *shared_keys):
        assert key not in master_emotion._TRACKERS_BY_CHARACTER

    # Fork-safety: even if a parent thread held the old lock, _reset_trackers_lock_after_fork
    # installs a fresh unlocked lock without acquiring the old one.
    old_lock = master_emotion._TRACKERS_BY_CHARACTER_LOCK
    held = threading.Event()
    release_old = threading.Event()

    def hold_old_lock() -> None:
        old_lock.acquire()
        try:
            held.set()
            release_old.wait()
        finally:
            old_lock.release()

    hook_errors: list[Exception] = []

    def run_fork_reset() -> None:
        try:
            master_emotion._reset_trackers_lock_after_fork()
        except Exception as exc:  # noqa: BLE001 - capture hook errors for assertion
            hook_errors.append(exc)

    holder = threading.Thread(target=hold_old_lock, daemon=True)
    hook_thread = threading.Thread(target=run_fork_reset, daemon=True)
    holder.start()
    try:
        assert held.wait(5.0)
        hook_thread.start()
        hook_thread.join(timeout=5.0)
        assert not hook_thread.is_alive(), "Fork reset deadlocked on parent lock"
        assert holder.is_alive(), "Holder unexpectedly released lock before fork reset finished"
        assert hook_errors == []
        new_lock = master_emotion._TRACKERS_BY_CHARACTER_LOCK
        assert new_lock is not old_lock
        assert new_lock.acquire(blocking=False)
        new_lock.release()
    finally:
        release_old.set()
        holder.join(timeout=5.0)
        if hook_thread.is_alive():
            hook_thread.join(timeout=5.0)
    assert not holder.is_alive(), "Lock holder thread did not exit cleanly"


@pytest.mark.parametrize("race_mode", ["wake_clear", "wait_timeout"])
def test_core_config_ip_probe_loop_exits_when_stop_races_wake_clear(monkeypatch, race_mode):
    from utils.config_manager import ConfigManager

    probe_calls = 0
    clear_entered = threading.Event()

    class RacingWake:
        def __init__(self) -> None:
            self._ev = threading.Event()

        def is_set(self) -> bool:
            return self._ev.is_set()

        def set(self) -> None:
            self._ev.set()

        def wait(self, timeout=None) -> bool:
            if race_mode == "wait_timeout":
                # Simulate stop flag being set right as backoff wait times out and returns False.
                ConfigManager._ip_probe_stopping = True
                return False
            return self._ev.wait(timeout)

        def clear(self) -> None:
            # Simulate shutdown arriving after the pre-clear check and right before clear().
            ConfigManager._ip_probe_stopping = True
            self._ev.clear()
            clear_entered.set()

    wake = RacingWake()

    def fake_probe_once():
        nonlocal probe_calls
        probe_calls += 1
        if race_mode == "wake_clear" and probe_calls == 1:
            # Wake immediately so _ip_probe_wake.wait(wait) returns True and calls clear().
            wake.set()
        return None

    monkeypatch.setattr(ConfigManager, "_ip_check_cache", None)
    monkeypatch.setattr(ConfigManager, "_ip_probe_stopping", False)
    monkeypatch.setattr(ConfigManager, "_ip_probe_wake", wake)
    monkeypatch.setattr(ConfigManager, "_ip_probe_in_flight", threading.Event())
    monkeypatch.setattr(ConfigManager, "_ip_probe_once", staticmethod(fake_probe_once))
    monkeypatch.setattr(ConfigManager, "_ip_check_backoff_s", staticmethod(lambda _n: 60.0))
    monkeypatch.setattr(ConfigManager, "_free_route_still_needs_region", staticmethod(lambda: True))

    thread = threading.Thread(target=ConfigManager._ip_probe_loop, daemon=True)
    thread.start()
    thread.join(timeout=2.0)

    assert not thread.is_alive(), "Probe loop ignored _ip_probe_stopping during backoff race"
    if race_mode == "wake_clear":
        assert clear_entered.is_set()
    assert probe_calls == 1
