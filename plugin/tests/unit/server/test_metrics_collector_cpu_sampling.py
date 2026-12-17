from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from plugin.server.monitoring import metrics as module


class _FakePsProcess:
    instances: list["_FakePsProcess"] = []

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.cpu_calls: list[object] = []
        _FakePsProcess.instances.append(self)

    def cpu_percent(self, interval: object = "unset") -> float:
        self.cpu_calls.append(interval)
        # Mock psutil: the first call establishes a baseline and returns 0.0.
        return 0.0 if len(self.cpu_calls) == 1 else 12.5

    def memory_info(self) -> SimpleNamespace:
        return SimpleNamespace(rss=64 * 1024 * 1024)

    def memory_full_info(self) -> SimpleNamespace:
        # USS is smaller than RSS because shared pages are excluded.
        return SimpleNamespace(rss=64 * 1024 * 1024, uss=32 * 1024 * 1024)

    def memory_percent(self) -> float:
        return 1.5

    def num_threads(self) -> int:
        return 4


class _FakeMpProcess:
    def __init__(self, pid: int, alive: bool = True) -> None:
        self.pid = pid
        self.alive = alive

    def is_alive(self) -> bool:
        return self.alive


def _host(pid: int, alive: bool = True) -> SimpleNamespace:
    return SimpleNamespace(process=_FakeMpProcess(pid, alive), comm_manager=None)


@pytest.fixture
def fake_psutil(monkeypatch: pytest.MonkeyPatch) -> type[_FakePsProcess]:
    _FakePsProcess.instances = []

    class _NoSuchProcess(Exception):
        pass

    class _AccessDenied(Exception):
        pass

    fake = SimpleNamespace(
        Process=_FakePsProcess,
        NoSuchProcess=_NoSuchProcess,
        AccessDenied=_AccessDenied,
    )
    monkeypatch.setattr(module, "psutil", fake)
    monkeypatch.setattr(module, "PSUTIL_AVAILABLE", True)
    return _FakePsProcess


@pytest.mark.plugin_unit
def test_cpu_sampling_is_non_blocking_and_reuses_process(fake_psutil: type[_FakePsProcess]) -> None:
    collector = module.MetricsCollector()
    host = _host(1001)

    first = collector._collect_plugin_metrics_sync("demo", host)
    second = collector._collect_plugin_metrics_sync("demo", host)

    assert first is not None and second is not None
    assert len(fake_psutil.instances) == 1
    assert fake_psutil.instances[0].cpu_calls == [None, None]
    assert first.cpu_percent == 0.0
    assert second.cpu_percent == 12.5
    assert second.memory_mb == 64.0
    assert second.num_threads == 4


@pytest.mark.plugin_unit
def test_cpu_sampling_cache_resets_on_pid_change(fake_psutil: type[_FakePsProcess]) -> None:
    collector = module.MetricsCollector()

    collector._collect_plugin_metrics_sync("demo", _host(1001))
    collector._collect_plugin_metrics_sync("demo", _host(1001))
    restarted = collector._collect_plugin_metrics_sync("demo", _host(2002))

    assert [p.pid for p in fake_psutil.instances] == [1001, 2002]
    assert restarted is not None
    assert restarted.pid == 2002
    assert restarted.cpu_percent == 0.0
    assert collector._ps_processes["demo"][0] == 2002


@pytest.mark.plugin_unit
def test_cpu_sampling_cache_dropped_when_process_dead(fake_psutil: type[_FakePsProcess]) -> None:
    collector = module.MetricsCollector()

    collector._collect_plugin_metrics_sync("demo", _host(1001))
    assert "demo" in collector._ps_processes

    assert collector._collect_plugin_metrics_sync("demo", _host(1001, alive=False)) is None
    assert "demo" not in collector._ps_processes


@pytest.mark.plugin_unit
def test_cpu_sampling_cache_dropped_on_no_such_process(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    collector = module.MetricsCollector()
    collector._collect_plugin_metrics_sync("demo", _host(1001))

    def _gone(self: _FakePsProcess, interval: object = "unset") -> float:
        raise module.psutil.NoSuchProcess()

    monkeypatch.setattr(_FakePsProcess, "cpu_percent", _gone)

    assert collector._collect_plugin_metrics_sync("demo", _host(1001)) is None
    assert "demo" not in collector._ps_processes


@pytest.mark.plugin_unit
def test_prune_drops_plugins_no_longer_in_hosts(fake_psutil: type[_FakePsProcess]) -> None:
    collector = module.MetricsCollector()
    collector._collect_plugin_metrics_sync("keep", _host(1001))
    collector._collect_plugin_metrics_sync("gone", _host(1002))

    collector._prune_ps_processes({"keep": object()})

    assert set(collector._ps_processes) == {"keep"}


@pytest.mark.plugin_unit
def test_uss_is_reported_next_to_rss(fake_psutil: type[_FakePsProcess]) -> None:
    collector = module.MetricsCollector()

    result = collector._collect_plugin_metrics_sync("demo", _host(1001))

    assert result is not None
    assert result.memory_mb == 64.0
    assert result.memory_uss_mb == 32.0
    payload = collector._metrics_to_dict(result)
    assert payload["memory_mb"] == 64.0
    assert payload["memory_uss_mb"] == 32.0


@pytest.mark.plugin_unit
def test_uss_access_denied_degrades_to_none_and_keeps_rss(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _denied(self: _FakePsProcess) -> SimpleNamespace:
        raise module.psutil.AccessDenied()

    monkeypatch.setattr(_FakePsProcess, "memory_full_info", _denied)
    collector = module.MetricsCollector()

    result = collector._collect_plugin_metrics_sync("demo", _host(1001))

    # The extended counters being denied must not void the whole sample.
    assert result is not None
    assert result.memory_uss_mb is None
    assert result.memory_mb == 64.0
    payload = collector._metrics_to_dict(result)
    assert payload["memory_uss_mb"] is None
    assert payload["memory_mb"] == 64.0


@pytest.mark.plugin_unit
def test_uss_missing_from_full_info_is_none(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Platforms without a USS field in the full-info struct (the BSD variants).
    monkeypatch.setattr(
        _FakePsProcess, "memory_full_info", lambda self: SimpleNamespace(rss=64 * 1024 * 1024)
    )
    collector = module.MetricsCollector()

    result = collector._collect_plugin_metrics_sync("demo", _host(1001))

    assert result is not None
    assert result.memory_uss_mb is None
    assert collector._metrics_to_dict(result)["memory_uss_mb"] is None


@pytest.mark.plugin_unit
@pytest.mark.parametrize(
    "error_kind", ["no_such_process", "not_implemented", "missing_attribute", "file_not_found"]
)
def test_uss_read_errors_degrade_to_none(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch, error_kind: str
) -> None:
    def _gone(self: _FakePsProcess) -> SimpleNamespace:
        raise module.psutil.NoSuchProcess()

    def _unsupported(self: _FakePsProcess) -> SimpleNamespace:
        raise NotImplementedError

    def _vanished(self: _FakePsProcess) -> SimpleNamespace:
        # procfs files can disappear between the open and the read.
        raise FileNotFoundError("/proc/1001/smaps")

    if error_kind == "missing_attribute":
        # Older/limited platforms may not expose memory_full_info at all.
        monkeypatch.delattr(_FakePsProcess, "memory_full_info")
    elif error_kind == "not_implemented":
        monkeypatch.setattr(_FakePsProcess, "memory_full_info", _unsupported)
    elif error_kind == "file_not_found":
        monkeypatch.setattr(_FakePsProcess, "memory_full_info", _vanished)
    else:
        monkeypatch.setattr(_FakePsProcess, "memory_full_info", _gone)
    collector = module.MetricsCollector()

    result = collector._collect_plugin_metrics_sync("demo", _host(1001))

    assert result is not None
    assert result.memory_uss_mb is None
    assert result.memory_mb == 64.0


@pytest.mark.plugin_unit
@pytest.mark.parametrize("late_action", ["write", "delete"])
async def test_late_sampling_thread_from_stopped_round_does_not_touch_new_cache(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch, late_action: str
) -> None:
    """Immediate start() after stop(): late samples from the previous running thread may affect only the old cache."""
    old_entered = threading.Event()
    release_old = threading.Event()
    sampled: dict[int, threading.Event] = {1001: threading.Event(), 2002: threading.Event()}

    original_init = _FakePsProcess.__init__
    original_cpu = _FakePsProcess.cpu_percent

    def _gated_init(self: _FakePsProcess, pid: int) -> None:
        if pid == 1001 and late_action == "write":
            old_entered.set()
            assert release_old.wait(5)
        original_init(self, pid)

    def _gated_cpu(self: _FakePsProcess, interval: object = "unset") -> float:
        if self.pid == 1001 and late_action == "delete":
            old_entered.set()
            assert release_old.wait(5)
            raise module.psutil.NoSuchProcess()
        return original_cpu(self, interval)

    monkeypatch.setattr(_FakePsProcess, "__init__", _gated_init)
    monkeypatch.setattr(_FakePsProcess, "cpu_percent", _gated_cpu)

    collector = module.MetricsCollector(interval=3600)
    original_collect = collector._collect_plugin_metrics_sync

    def _tracked_collect(plugin_id, host, *args, **kwargs):
        try:
            return original_collect(plugin_id, host, *args, **kwargs)
        finally:
            sampled[host.process.pid].set()

    monkeypatch.setattr(collector, "_collect_plugin_metrics_sync", _tracked_collect)

    old_host = _host(1001)
    new_host = _host(2002)
    # On any assertion failure, release the old thread and stop collection to prevent background work delaying cleanup.
    try:
        await collector.start(lambda: {"demo": old_host})
        assert await asyncio.to_thread(old_entered.wait, 5)

        await collector.stop()
        await collector.start(lambda: {"demo": new_host})
        assert await asyncio.to_thread(sampled[2002].wait, 5)
        new_entry = collector._ps_processes["demo"]
        assert new_entry[0] == 2002

        release_old.set()
        assert await asyncio.to_thread(sampled[1001].wait, 5)

        assert collector._ps_processes.get("demo") is new_entry
    finally:
        release_old.set()
        await collector.stop()


@pytest.mark.plugin_unit
@pytest.mark.asyncio
async def test_round_pid_samples_isolated_across_stop_start_and_direct_calls(
    fake_psutil: type[_FakePsProcess], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-tick PID sample dedup must stay tick-local and never leak across rounds or direct calls."""
    old_entered = threading.Event()
    release_old = threading.Event()
    old_done = threading.Event()
    new_entered = threading.Event()
    release_new = threading.Event()
    new_round_done = threading.Event()

    cpu_values = iter([99.0, 11.0, 22.0])
    cpu_calls: list[int] = []
    cpu_lock = threading.Lock()
    state = {"old_blocked": False}

    def _sequenced_cpu(self: _FakePsProcess, interval: object = "unset") -> float:
        should_block = False
        with cpu_lock:
            cpu_calls.append(self.pid)
            if not state["old_blocked"]:
                state["old_blocked"] = True
                should_block = True
        if should_block:
            old_entered.set()
            assert release_old.wait(5)
        with cpu_lock:
            return next(cpu_values)

    monkeypatch.setattr(_FakePsProcess, "cpu_percent", _sequenced_cpu)

    collector = module.MetricsCollector(interval=3600)
    assert not hasattr(collector, "_round_pid_samples")

    original_collect = collector._collect_plugin_metrics_sync
    new_round_seen = {"alpha_paused": False}
    new_round_plugins_done: set[str] = set()
    round_lock = threading.Lock()

    def _tracked_collect(plugin_id: str, host: object, *args: object, **kwargs: object):
        if plugin_id == "old_alpha":
            try:
                return original_collect(plugin_id, host, *args, **kwargs)
            finally:
                old_done.set()

        if plugin_id == "new_alpha":
            should_pause = False
            with round_lock:
                if not new_round_seen["alpha_paused"]:
                    new_round_seen["alpha_paused"] = True
                    should_pause = True
            if should_pause:
                new_entered.set()
                assert release_new.wait(5)

        result = original_collect(plugin_id, host, *args, **kwargs)
        with round_lock:
            new_round_plugins_done.add(plugin_id)
            if {"new_alpha", "new_beta"}.issubset(new_round_plugins_done):
                new_round_done.set()
        return result

    monkeypatch.setattr(collector, "_collect_plugin_metrics_sync", _tracked_collect)

    try:
        # Round 1 enters psutil sampling for PID 555 and blocks inside to_thread.
        await collector.start(lambda: {"old_alpha": _host(555)})
        assert await asyncio.to_thread(old_entered.wait, 5)

        # Immediately stop() and start() round 2 for two co-located plugins on the same PID 555.
        await collector.stop()
        await collector.start(lambda: {"new_alpha": _host(555), "new_beta": _host(555)})
        assert await asyncio.to_thread(new_entered.wait, 5)

        # Let round 1 finish while round 2 is already in-flight with its own tick-local dict.
        release_old.set()
        assert await asyncio.to_thread(old_done.wait, 5)

        # A direct synchronous call while round 2 is active must sample independently.
        direct = original_collect("direct_caller", _host(555))
        assert direct is not None
        assert direct.cpu_percent == 11.0

        # Now let round 2 complete: it must sample once (22.0) and share 22.0 across both plugins.
        release_new.set()
        assert await asyncio.to_thread(new_round_done.wait, 5)

        # Wait briefly for the tick commit to publish live plugin IDs.
        deadline = asyncio.get_running_loop().time() + 5.0
        by_id: dict[str, dict[str, object]] = {}
        while asyncio.get_running_loop().time() < deadline:
            by_id = {row["plugin_id"]: row for row in collector.get_current_metrics()}
            if {"new_alpha", "new_beta"}.issubset(by_id):
                break
            await asyncio.sleep(0.01)

        assert not hasattr(collector, "_round_pid_samples")
        assert set(by_id) == {"new_alpha", "new_beta"}
        assert by_id["new_alpha"]["cpu_percent"] == 22.0
        assert by_id["new_beta"]["cpu_percent"] == 22.0
        assert cpu_calls == [555, 555, 555]
    finally:
        release_old.set()
        release_new.set()
        await collector.stop()
