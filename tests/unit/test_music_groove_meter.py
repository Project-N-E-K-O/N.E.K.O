"""Music sway: music-app detection, tempo tracking and the beat stream."""

from __future__ import annotations

import asyncio
import math
import time

import pytest

from utils import music_groove_meter as groove
from utils.music_groove_meter import MusicGrooveMonitor, TempoTracker, music_app_label, pick_music_session

from tests.support.loop_waits import WaitBudget


# ---- which session counts as music -----------------------------------------

def test_only_listed_music_apps_are_picked_even_when_quieter():
    rows = [
        {"pid": 10, "name": "chrome.exe", "peak": 0.9},
        {"pid": 11, "name": "game.exe", "peak": 0.7},
        {"pid": 12, "name": "CloudMusic.exe", "peak": 0.2},
    ]
    picked = pick_music_session(rows)
    assert picked["pid"] == 12
    assert picked["label"] == "NetEase Cloud Music"


def test_no_music_app_means_no_session():
    rows = [{"pid": 10, "name": "chrome.exe", "peak": 0.9}, {"pid": 11, "name": "ffplay.exe", "peak": 0.5}]
    assert pick_music_session(rows) is None


def test_silent_music_app_is_ignored_and_loudest_player_wins():
    rows = [
        {"pid": 1, "name": "spotify.exe", "peak": 0.001},
        {"pid": 2, "name": "qqmusic.exe", "peak": 0.05},
        {"pid": 3, "name": "kugou.exe", "peak": 0.3},
        {"pid": 4, "name": "kwmusic.exe", "peak": float("nan")},
    ]
    assert pick_music_session(rows)["pid"] == 3


def test_own_shell_counts_only_when_the_page_says_its_player_is_audible():
    rows = [{"pid": 5, "name": "N.E.K.O.exe", "peak": 0.4}]
    assert pick_music_session(rows) is None
    assert pick_music_session(rows, include_self=True)["label"] == "N.E.K.O"
    assert music_app_label("electron.exe") is None
    assert music_app_label("electron.exe", include_self=True) == "N.E.K.O"


# ---- tempo -----------------------------------------------------------------

def _envelope(bpm, seconds, *, hz=groove.SAMPLE_HZ, skip=lambda beat: False, start=0.0):
    """Peak-meter samples of a kick on every beat plus a soft bed."""
    period = 60.0 / bpm
    out = []
    n = int(seconds * hz)
    for i in range(n):
        t = start + i / hz
        k = math.floor(t / period)
        since = t - k * period
        kick = 0.0 if skip(k) else 0.85 * math.exp(-since / 0.07)
        out.append((t, 0.08 + kick))
    return out


def _run(tracker, samples):
    for t, peak in samples:
        tracker.push(peak, t)
    return samples[-1][0]


@pytest.mark.parametrize("bpm", [92.0, 110.0, 128.0, 150.0])
def test_tempo_and_beat_phase_follow_a_steady_kick(bpm):
    tracker = TempoTracker()
    end = _run(tracker, _envelope(bpm, 14.0))
    features = tracker.features(end)
    assert abs(features["bpm"] - bpm) / bpm < 0.03, features
    assert features["confidence"] > 0.6
    # The beat grid lands on the kicks: phase is ~0 right at a kick.
    period = 60.0 / bpm
    kick = math.floor(end / period) * period
    phase = tracker.beat_phase(kick) % 1.0
    assert min(phase, 1 - phase) < 0.12, phase


def test_tempo_needs_a_few_seconds_before_reporting():
    tracker = TempoTracker()
    end = _run(tracker, _envelope(120.0, 1.5))
    assert tracker.features(end)["bpm"] == 0.0


def test_a_half_time_bar_does_not_flip_the_tempo():
    tracker = TempoTracker()
    end = _run(tracker, _envelope(128.0, 12.0))
    assert abs(tracker.features(end)["bpm"] - 128.0) < 4
    # Two seconds of kicks on every other beat only.
    half = _envelope(128.0, 2.0, start=end + 1 / groove.SAMPLE_HZ, skip=lambda beat: beat % 2 == 1)
    end = _run(tracker, half)
    assert abs(tracker.features(end)["bpm"] - 128.0) < 4


def _onset_window(bpm, tracker):
    """Replace the tracker's onset history with clean kicks at ``bpm``."""
    hz = tracker.sample_hz
    period = hz * 60.0 / bpm
    size = tracker._onsets.maxlen
    tracker._onsets.clear()
    for i in range(size):
        tracker._onsets.append(4.0 if (i % period) < 1.0 else 0.0)


def test_a_different_tempo_must_win_for_a_while_before_switching():
    tracker = TempoTracker()
    t = 10.0
    _onset_window(128.0, tracker)
    tracker._estimate(t)
    assert abs(tracker.bpm - 128.0) < 3
    _onset_window(92.0, tracker)
    for _ in range(5):  # SWITCH_ESTIMATES - 1
        t += 0.25
        tracker._estimate(t)
        assert abs(tracker.bpm - 128.0) < 3, tracker.bpm
    t += 0.25
    tracker._estimate(t)
    assert abs(tracker.bpm - 92.0) < 3, tracker.bpm


def test_a_real_tempo_change_is_followed():
    tracker = TempoTracker()
    end = _run(tracker, _envelope(128.0, 10.0))
    end = _run(tracker, _envelope(96.0, 12.0, start=end + 1 / groove.SAMPLE_HZ))
    assert abs(tracker.features(end)["bpm"] - 96.0) < 4


def test_loudness_is_relative_to_the_track():
    quiet, loud = TempoTracker(), TempoTracker()
    end = _run(quiet, [(t, p * 0.1) for t, p in _envelope(120.0, 6.0)])
    _run(loud, _envelope(120.0, 6.0))
    assert abs(quiet.features(end)["energy"] - loud.features(end)["energy"]) < 0.15


# ---- monitor lifecycle -------------------------------------------------------

class _FakeMeters:
    def __init__(self, rows):
        self.rows = rows
        self.closed = False
        self.metered = set()
        self.inactive = set()
        self.t0 = time.monotonic()

    def scan(self, eligible=None):
        out = []
        for r in self.rows:
            if r["pid"] in self.inactive or (eligible is not None and not eligible(r["pid"])):
                continue
            self.metered.add(r["pid"])
            out.append({"pid": r["pid"], "peak": r["peak"]})
        return out

    def read_peak(self, pid):
        if pid in self.inactive:
            return None
        t = time.monotonic() - self.t0
        return 0.1 + 0.8 * math.exp(-((t % 0.5) / 0.07))

    def close(self):
        self.closed = True


def _monitor(monkeypatch, rows, factory=None):
    monkeypatch.setattr(MusicGrooveMonitor, "supported", staticmethod(lambda: True))
    monkeypatch.setattr(groove, "IDLE_STOP_SECONDS", 0.1)
    meters = _FakeMeters(rows)
    names = {r["pid"]: r["name"] for r in rows}
    monitor = MusicGrooveMonitor(meters_factory=factory or (lambda: meters), name_of=lambda pid, cache: names[pid])
    return monitor, meters


def _stopped(worker):
    worker.join(timeout=3)
    return not worker.is_alive()


def _wait(predicate, timeout=3.0):
    budget = WaitBudget(timeout)
    while not budget.spent():
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_monitor_reports_music_only_for_a_music_app_and_stops_when_idle(monkeypatch):
    monitor, meters = _monitor(monkeypatch, [{"pid": 7, "name": "spotify.exe", "peak": 0.3}])
    assert monitor.snapshot()[1]["mode"] == "idle"
    monitor.subscribe()
    worker = monitor._thread
    assert _wait(lambda: monitor.snapshot()[1]["mode"] == "music")
    assert monitor.snapshot()[1]["app"] == "Spotify"
    monitor.unsubscribe()
    assert _stopped(worker)
    assert meters.closed
    assert monitor.snapshot()[1]["mode"] == "idle"


def test_a_page_that_connects_after_the_worker_left_gets_a_new_one(monkeypatch):
    monitor, meters = _monitor(monkeypatch, [{"pid": 7, "name": "spotify.exe", "peak": 0.3}])
    monitor.subscribe()
    first = monitor._thread
    assert _wait(lambda: monitor.snapshot()[1]["mode"] == "music")
    monitor.unsubscribe()
    assert _stopped(first)
    assert monitor.snapshot()[1]["mode"] == "idle"
    monitor.subscribe()
    second = monitor._thread
    try:
        assert second is not None and second is not first
        assert _wait(lambda: monitor.snapshot()[1]["mode"] == "music")
    finally:
        monitor.unsubscribe()
    assert _stopped(second)


def test_monitor_stays_idle_for_other_apps(monkeypatch):
    monitor, meters = _monitor(monkeypatch, [{"pid": 8, "name": "discord.exe", "peak": 0.9}])
    monitor.subscribe()
    worker = monitor._thread
    try:
        time.sleep(0.3)
        assert monitor.snapshot()[1]["mode"] == "idle"
    finally:
        monitor.unsubscribe()
    assert _stopped(worker)
    # Other apps never even get a meter.
    assert meters.metered == set()


def test_a_paused_player_keeps_the_beat_through_a_short_gap(monkeypatch):
    monitor, meters = _monitor(monkeypatch, [{"pid": 7, "name": "spotify.exe", "peak": 0.3}])
    monitor.subscribe()
    worker = monitor._thread
    try:
        assert _wait(lambda: monitor.snapshot()[1]["bpm"] > 0, timeout=6.0)
        # Between two tracks the session turns inactive and has no meter.
        meters.inactive.add(7)
        time.sleep(1.0)
        snap = monitor.snapshot()[1]
        assert snap["mode"] == "music" and snap["bpm"] > 0, snap
        assert _wait(lambda: monitor.snapshot()[1]["mode"] == "idle", timeout=3.0)
    finally:
        monitor.unsubscribe()
    assert _stopped(worker)


def test_pages_get_the_source_they_asked_for(monkeypatch):
    rows = [{"pid": 5, "name": "N.E.K.O.exe", "peak": 0.6}, {"pid": 7, "name": "spotify.exe", "peak": 0.2}]
    monitor, meters = _monitor(monkeypatch, rows)
    monitor.subscribe(include_self=True)
    monitor.subscribe()
    worker = monitor._thread
    try:
        assert _wait(lambda: monitor.snapshot(True)[1]["app"] == "N.E.K.O")
        assert _wait(lambda: monitor.snapshot(False)[1]["app"] == "Spotify")
        # The page tells the built-in player by this flag, not by the label.
        assert monitor.snapshot(True)[1]["self"] is True
        assert monitor.snapshot(False)[1]["self"] is False
    finally:
        monitor.unsubscribe(include_self=True)
        monitor.unsubscribe()
    assert _stopped(worker)


def test_the_shell_is_dropped_as_soon_as_no_page_counts_it(monkeypatch):
    # Her own voice keeps the shell audible after the built-in player paused.
    monitor, meters = _monitor(monkeypatch, [{"pid": 5, "name": "N.E.K.O.exe", "peak": 0.6}])
    monitor.subscribe(include_self=True)
    worker = monitor._thread
    try:
        assert _wait(lambda: monitor.snapshot(True)[1]["app"] == "N.E.K.O")
        monitor.subscribe()
        monitor.unsubscribe(include_self=True)
        time.sleep(0.1)
        seen = set()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            seen.add(monitor.snapshot(False)[1]["mode"])
            seen.add(monitor.snapshot(True)[1]["mode"])
            time.sleep(0.02)
        assert seen == {"idle"}
    finally:
        monitor.unsubscribe()
    assert _stopped(worker)


def test_the_meter_recovers_after_an_audio_error(monkeypatch):
    monkeypatch.setattr(groove, "RETRY_SECONDS", 0.2)
    rows = [{"pid": 7, "name": "spotify.exe", "peak": 0.3}]
    meters = _FakeMeters(rows)
    attempts = []

    def factory():
        attempts.append(1)
        if len(attempts) == 1:
            raise OSError("endpoint gone")
        return meters

    monitor, _ = _monitor(monkeypatch, rows, factory=factory)
    monitor.subscribe()
    worker = monitor._thread
    try:
        assert _wait(lambda: monitor.snapshot()[1]["mode"] == "music")
        assert len(attempts) == 2
    finally:
        monitor.unsubscribe()
    assert _stopped(worker)


def test_monitor_never_starts_on_unsupported_platforms(monkeypatch):
    monkeypatch.setattr(MusicGrooveMonitor, "supported", staticmethod(lambda: False))
    monitor = MusicGrooveMonitor(meters_factory=lambda: pytest.fail("meters must not be created"))
    monitor.subscribe()
    assert monitor._thread is None
    monitor.unsubscribe()


# ---- stream endpoint -------------------------------------------------------

class _Request:
    def __init__(self):
        self.disconnected = False

    async def is_disconnected(self):
        return self.disconnected


def test_stream_rejects_requests_from_other_sites(monkeypatch):
    from main_routers import local_access, music_router

    monkeypatch.setattr(local_access, "is_direct_loopback_request", lambda request: True)
    monkeypatch.setattr(local_access, "is_same_origin_browser_request", lambda request: False)
    response = asyncio.run(music_router.music_groove_stream(_Request(), include_self=False))
    assert response.status_code == 403


def test_stream_reports_unsupported_off_windows(monkeypatch):
    from main_routers import local_access, music_router

    monkeypatch.setattr(local_access, "is_direct_loopback_request", lambda request: True)
    monkeypatch.setattr(local_access, "is_same_origin_browser_request", lambda request: True)
    monkeypatch.setattr(MusicGrooveMonitor, "supported", staticmethod(lambda: False))

    async def first_chunk():
        response = await music_router.music_groove_stream(_Request(), include_self=False)
        async for chunk in response.body_iterator:
            return chunk

    chunk = asyncio.run(first_chunk())
    assert '"mode": "unsupported"' in chunk


def test_stream_subscribes_while_connected_and_releases_on_disconnect(monkeypatch):
    from main_routers import local_access, music_router

    monkeypatch.setattr(local_access, "is_direct_loopback_request", lambda request: True)
    monkeypatch.setattr(local_access, "is_same_origin_browser_request", lambda request: True)
    monkeypatch.setattr(MusicGrooveMonitor, "supported", staticmethod(lambda: True))
    calls = []

    class _Monitor:
        def subscribe(self, include_self=False):
            calls.append(("subscribe", include_self))

        def unsubscribe(self, include_self=False):
            calls.append(("unsubscribe", include_self))

        def snapshot(self, include_self=False):
            calls.append(("snapshot", include_self))
            return 1, {"mode": "music", "app": "Spotify", "bpm": 120.0}

    monkeypatch.setattr(groove, "get_music_groove_monitor", lambda: _Monitor())
    request = _Request()

    async def read_two():
        response = await music_router.music_groove_stream(request, include_self=True)
        chunks = []
        async for chunk in response.body_iterator:
            chunks.append(chunk)
            if len(chunks) == 2:
                request.disconnected = True
        return chunks

    chunks = asyncio.run(read_two())
    assert chunks[0].startswith("retry:")
    assert '"app":"Spotify"' in chunks[1]
    assert calls[0] == ("subscribe", True) and calls[-1] == ("unsubscribe", True)
    assert set(calls[1:-1]) == {("snapshot", True)}


def test_a_quiet_bar_does_not_hand_the_beat_to_another_player():
    lane = groove._Lane(False)
    rows = [{"pid": 1, "name": "spotify.exe", "peak": 0.3}, {"pid": 2, "name": "qqmusic.exe", "peak": 0.1}]
    lane.on_scan(rows, 10.0)
    assert lane.current["pid"] == 1
    lane.tracker.bpm = 120.0
    lane.last_audible = 10.9
    # At the scan instant the current player sits in a near-silent bar.
    quiet = [{"pid": 1, "name": "spotify.exe", "peak": 0.0}, {"pid": 2, "name": "qqmusic.exe", "peak": 0.1}]
    lane.on_scan(quiet, 11.0)
    assert lane.current["pid"] == 1 and lane.tracker.bpm == 120.0
    # Once it has been silent past the hold time, the other player takes over.
    lane.on_scan(quiet, 10.9 + groove.HOLD_SECONDS + 0.1)
    assert lane.current["pid"] == 2


def test_the_phase_is_given_as_of_the_moment_it_is_read():
    monitor = MusicGrooveMonitor(meters_factory=lambda: pytest.fail("not started"))
    snap = {"mode": "music", "app": "Spotify", "bpm": 120.0, "phase": 0.1}
    monitor._publish(snap, dict(snap))
    monitor._published_at = time.monotonic() - 0.2   # 0.4 beat ago at 120 BPM
    phase = monitor.snapshot()[1]["phase"]
    assert abs(phase - 0.5) < 0.03, phase


def test_a_player_that_stops_hands_over_to_the_one_still_playing():
    class Meters:
        def read_peak(self, pid):
            return 0.0 if pid == 1 else 0.3

    lane = groove._Lane(False)
    lane.on_scan([{"pid": 1, "name": "spotify.exe", "peak": 0.3}], 10.0)
    lane.tick(Meters(), 10.0)
    # Spotify stops but keeps its session; QQ Music is playing meanwhile.
    lane.on_scan([{"pid": 1, "name": "spotify.exe", "peak": 0.0},
                  {"pid": 2, "name": "qqmusic.exe", "peak": 0.3}], 11.0)
    snap = lane.tick(Meters(), 10.0 + groove.HOLD_SECONDS + 0.1)
    assert snap["mode"] == "music" and snap["app"] == "QQ Music"


def test_a_candidate_that_stopped_since_the_scan_is_not_handed_the_beat():
    class Meters:
        def read_peak(self, pid):
            return 0.0   # both players are silent by now

    lane = groove._Lane(False)
    lane.on_scan([{"pid": 1, "name": "spotify.exe", "peak": 0.3}], 10.0)
    lane.on_scan([{"pid": 1, "name": "spotify.exe", "peak": 0.0},
                  {"pid": 2, "name": "qqmusic.exe", "peak": 0.3}], 11.0)
    snap = lane.tick(Meters(), 10.0 + groove.HOLD_SECONDS + 0.1)
    assert snap["mode"] == "idle"
    assert lane.current is None
