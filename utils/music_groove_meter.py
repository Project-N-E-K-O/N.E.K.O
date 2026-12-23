# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Windows render-session peaks for avatar music and game reactions.

Only eligible sessions get meters. No audio is captured. The worker samples
at 60 Hz while subscribed, with independent lanes for the built-in player.
Mixed media must demonstrate rhythm. Games bypass tempo tracking entirely.
"""

from __future__ import annotations

import math
import sys
import threading
import time
from collections import deque
from typing import Any, Callable, Iterable

import psutil

from utils.ambient_reactions import MEDIA_APPS, GameReactions, MusicReactions, fresh, is_game
from utils.logger_config import get_module_logger
from utils.music_profile import MusicProbe, RhythmProfile

logger = get_module_logger(__name__, "Music")

MUSIC_APP_PROCESSES: dict[str, str] = {
    "cloudmusic.exe": "NetEase Cloud Music",
    "qqmusic.exe": "QQ Music",
    "kugou.exe": "KuGou",
    "kwmusic.exe": "Kuwo Music",
    "lx-music-desktop.exe": "LX Music",
    "listen1.exe": "Listen1",
    "yesplaymusic.exe": "YesPlayMusic",
    "spotify.exe": "Spotify",
    "applemusic.exe": "Apple Music",
    "itunes.exe": "iTunes",
    "tidal.exe": "TIDAL",
    "deezer.exe": "Deezer",
    "amazon music.exe": "Amazon Music",
    "youtube music desktop app.exe": "YouTube Music Desktop",
    "foobar2000.exe": "foobar2000",
    "aimp.exe": "AIMP",
    "musicbee.exe": "MusicBee",
    "winamp.exe": "Winamp",
    "dopamine.exe": "Dopamine",
    "musicplayer.exe": "Music Player",
    "foobar2000-x64.exe": "foobar2000",
    "musicplayer2.exe": "MusicPlayer2",
    "cider.exe": "Cider",
    "lx-music.exe": "LX Music",
    "youtube music.exe": "YouTube Music",
    "qobuz.exe": "Qobuz",
    "roon.exe": "Roon",
    "roonappliance.exe": "Roon",
    "audirvana.exe": "Audirvana",
    "splayer.exe": "SPlayer",
    "listen 1.exe": "Listen1",
    "kugoumusic.exe": "KuGou",
    "music.ui.exe": "Groove Music",
}

# The desktop shells of this app (packaged builds, the legacy frontend and a
# source checkout run through plain Electron). Their built-in player counts as
# a music app only while the page says the built-in player is audible: the
# same process also plays the character's voice.
SELF_APP_PROCESSES = frozenset({"n.e.k.o.exe", "lanlan_frd.exe", "xiao8.exe", "electron.exe"})

SAMPLE_HZ = 60.0
SCAN_INTERVAL = 1.0
MIN_AUDIBLE_PEAK = 0.004   # about -48 dBFS
HOLD_SECONDS = 1.6         # keep a briefly quiet session before switching away
IDLE_STOP_SECONDS = 5.0    # stop the worker this long after the last subscriber
RETRY_SECONDS = 5.0        # rebuild the meters this long after an audio error

MIN_BPM = 60.0
MAX_BPM = 180.0
PRIOR_BPM = 115.0
TEMPO_WINDOW_SECONDS = 8.0
SWITCH_ESTIMATES = 6       # 1.5 s of a different winning tempo before switching
COMMON_MIN_BPM = 75.0
COMMON_MAX_BPM = 150.0


def normalize_process_name(name: str) -> str:
    return str(name or "").strip().lower()


def music_app_label(name: str, *, include_self: bool = False) -> str | None:
    """Return the display label when ``name`` is a known music player."""
    key = normalize_process_name(name)
    if key in MUSIC_APP_PROCESSES:
        return MUSIC_APP_PROCESSES[key]
    if include_self and key in SELF_APP_PROCESSES:
        return "N.E.K.O"
    return None


def pick_music_session(rows: Iterable[dict[str, Any]], *, include_self: bool = False,
                       min_peak: float = MIN_AUDIBLE_PEAK) -> dict[str, Any] | None:
    """Pick the loudest audible session that belongs to a music player.

    ``rows`` carry ``pid``, ``name`` and ``peak``. Sessions of other processes
    are never returned however loud they are.
    """
    best = None
    for row in rows:
        try:
            peak = float(row.get("peak", 0.0))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(peak) or peak < min_peak:
            continue
        label = music_app_label(row.get("name", ""), include_self=include_self)
        if label is None:
            continue
        if best is None or peak > best["peak"]:
            best = {**row, "peak": peak, "label": label}
    return best


class TempoTracker:
    """Turn a peak-meter envelope into loudness, onset, tempo and beat phase.

    Feed ``push(peak, t)`` at roughly ``SAMPLE_HZ``. The tracker keeps an
    onset-strength history, finds the beat period with an autocorrelation
    weighted toward common tempos, then aligns a comb to find where the beats
    fall. ``features(t)`` returns the state at time ``t``.
    """

    def __init__(self, sample_hz: float = SAMPLE_HZ):
        self.sample_hz = float(sample_hz)
        size = int(TEMPO_WINDOW_SECONDS * self.sample_hz)
        self._onsets: deque[float] = deque(maxlen=size)
        self._levels: deque[float] = deque(maxlen=4)
        self._loud = 0.0
        self._ceiling = 0.05
        self._flux_mean = 0.0
        self._flux_var = 1e-4
        self._last_t: float | None = None
        self._last_estimate = -1e9
        self.onset = 0.0
        self.punch = 0.0
        self.bpm = 0.0
        self.confidence = 0.0
        self._beat_ref_t: float | None = None
        self._period = 0.0
        self._switch_lag = 0
        self._switch_count = 0

    def reset(self) -> None:
        self.__init__(self.sample_hz)

    def push(self, peak: float, t: float) -> None:
        peak = float(peak) if math.isfinite(peak) else 0.0
        peak = min(1.0, max(0.0, peak))
        dt = 1.0 / self.sample_hz if self._last_t is None else max(1e-3, min(0.25, t - self._last_t))
        self._last_t = t
        # Loudness relative to a slowly decaying ceiling, so the player volume
        # and the track mastering do not decide how hard the avatar moves.
        self._ceiling = max(peak, self._ceiling * math.exp(-dt / 6.0), 0.02)
        self._loud += (min(1.0, peak / self._ceiling) - self._loud) * (1.0 - math.exp(-dt / 0.25))
        level = math.log10(peak + 1e-4)
        flux = max(0.0, level - (sum(self._levels) / len(self._levels))) if self._levels else 0.0
        self._levels.append(level)
        a = 1.0 - math.exp(-dt / 3.0)
        self._flux_mean += (flux - self._flux_mean) * a
        self._flux_var += ((flux - self._flux_mean) ** 2 - self._flux_var) * a
        z = (flux - self._flux_mean) / math.sqrt(max(self._flux_var, 1e-6))
        strength = max(0.0, z)
        self._onsets.append(strength)
        self.onset = max(min(1.0, strength / 4.0), self.onset * math.exp(-dt / 0.12))
        self.punch += (min(1.0, strength / 5.0) - self.punch) * (1.0 - math.exp(-dt / (0.05 if strength > 1.5 else 1.5)))
        if t - self._last_estimate >= 0.25:
            self._last_estimate = t
            self._estimate(t)

    def _estimate(self, t: float) -> None:
        values = list(self._onsets)
        n = len(values)
        if n < int(self.sample_hz * 3):
            self.confidence = 0.0
            return
        mean = sum(values) / n
        x = [v - mean for v in values]
        energy = sum(v * v for v in x)
        if energy <= 1e-9:
            self.confidence = 0.0
            return
        lo = max(2, int(math.floor(self.sample_hz * 60.0 / MAX_BPM)))
        hi = min(n // 2, int(math.ceil(self.sample_hz * 60.0 / MIN_BPM)) + 1)

        def acf(lag: int) -> float:
            return sum(x[i] * x[i - lag] for i in range(lag, n)) / energy

        raw = {lag: acf(lag) for lag in range(lo - 1, min(n - 1, 2 * hi + 2))}

        def score(lag: int) -> float:
            bpm = 60.0 * self.sample_hz / lag
            prior = math.exp(-0.5 * (math.log2(bpm / PRIOR_BPM) / 0.7) ** 2)
            # A true beat period also shows up at twice the lag.
            return (raw[lag] + 0.5 * raw.get(2 * lag, 0.0)) * prior

        best_lag = max(range(lo, hi + 1), key=score)
        best_score = score(best_lag)
        best_lag = self._prefer_common(best_lag, best_score, score, lo, hi)
        if self._period > 0:
            # Stay on the current tempo while it is still well supported, and
            # switch only after a different one wins for a while: otherwise a
            # fill or a half-time bar flips the motion between 65/130/175 BPM.
            cur = self._period * self.sample_hz
            near = [lag for lag in range(int(round(cur)) - 1, int(round(cur)) + 2) if lo <= lag <= hi]
            if near:
                cur_lag = max(near, key=score)
                # Related periods (half, double, 2:3, 3:4 ...) are where the
                # tracker gets confused, so they need stronger evidence.
                ratio = best_lag / cur_lag
                related = any(abs(ratio / r - 1) < 0.05 for r in (2.0, 0.5, 1.5, 2 / 3, 4 / 3, 0.75))
                if score(cur_lag) >= (0.45 if related else 0.65) * best_score:
                    self._switch_lag, self._switch_count = 0, 0
                    best_lag = cur_lag
                else:
                    if self._switch_lag and abs(best_lag - self._switch_lag) <= 1:
                        self._switch_count += 1
                    else:
                        self._switch_lag, self._switch_count = best_lag, 1
                    cur_bpm = 60.0 * self.sample_hz / cur
                    needed = SWITCH_ESTIMATES if COMMON_MIN_BPM <= cur_bpm <= COMMON_MAX_BPM else 2
                    if self._switch_count < needed:
                        # Hold the old tempo and grid untouched until then.
                        self.confidence *= 0.9
                        return
                    else:
                        self._switch_lag, self._switch_count = 0, 0
                        self._beat_ref_t = None
        if best_lag <= 0:
            self.confidence = 0.0
            return
        # Parabolic refinement of the peak to a fractional lag.
        left, mid, right = raw[best_lag - 1], raw[best_lag], raw.get(best_lag + 1, raw[best_lag])
        denom = left - 2 * mid + right
        shift = 0.5 * (left - right) / denom if abs(denom) > 1e-9 else 0.0
        lag = best_lag + max(-0.5, min(0.5, shift))
        period = lag / self.sample_hz
        confidence = max(0.0, min(1.0, mid / 0.35))
        # Comb alignment: the offset (in samples back from now) where onsets
        # repeat best every ``lag`` samples.
        steps = max(4, int(round(lag)))
        best_offset, best_comb = 0.0, -1.0
        for k in range(steps):
            offset = k * lag / steps
            total, count, pos = 0.0, 0, offset
            while pos < n - 1:
                i = n - 1 - pos
                j = int(math.floor(i))
                frac = i - j
                total += values[j] * (1 - frac) + values[min(n - 1, j + 1)] * frac
                count += 1
                pos += lag
            score = total / max(1, count)
            if score > best_comb:
                best_offset, best_comb = offset, score
        beat_t = t - best_offset / self.sample_hz
        if self._beat_ref_t is not None and self._period > 0 and abs(period - self._period) / max(period, 1e-6) < 0.08:
            # Same tempo: nudge the old grid toward the new one instead of
            # jumping, which keeps the motion from stuttering.
            predicted = self._beat_ref_t + round((beat_t - self._beat_ref_t) / period) * period
            error = (beat_t - predicted + period / 2) % period - period / 2
            beat_t = predicted + error * 0.35
            period = self._period + (period - self._period) * 0.3
        self._period = period
        self._beat_ref_t = beat_t
        self.bpm = 60.0 / period
        self.confidence += (confidence - self.confidence) * 0.4

    def _prefer_common(self, lag: int, lag_score: float, score, lo: int, hi: int) -> int:
        """Prefer a related slower period when it is nearly as well supported.

        Off-beat hi-hats and triplet fills make 1.5x, 4/3x or 2x the real tempo
        win by a hair; the slower related period in the common range is the
        one people move to.
        """
        bpm = 60.0 * self.sample_hz / lag
        if COMMON_MIN_BPM <= bpm <= COMMON_MAX_BPM:
            return lag
        best = lag
        for ratio in (2.0, 1.5, 4.0 / 3.0, 0.5, 2.0 / 3.0, 0.75):
            other = int(round(lag * ratio))
            if not lo <= other <= hi or other == lag:
                continue
            other_bpm = 60.0 * self.sample_hz / other
            if COMMON_MIN_BPM <= other_bpm <= COMMON_MAX_BPM and score(other) >= 0.75 * lag_score:
                if best == lag or score(other) > score(best):
                    best = other
        return best

    def beat_phase(self, t: float) -> float:
        """Beats elapsed since the reference beat, as a float (0 at a beat)."""
        if self._beat_ref_t is None or self._period <= 0:
            return 0.0
        return (t - self._beat_ref_t) / self._period

    def features(self, t: float) -> dict[str, Any]:
        has_tempo = self.bpm > 0 and self._period > 0
        return {
            "energy": round(self._loud, 4),
            "onset": round(self.onset, 4),
            "punch": round(self.punch, 4),
            "bpm": round(self.bpm, 2) if has_tempo else 0.0,
            "confidence": round(self.confidence, 4) if has_tempo else 0.0,
            # Fractional position inside the current beat, 0..1.
            "phase": round(self.beat_phase(t) % 1.0, 4) if has_tempo else 0.0,
        }


class _WindowsSessionMeters:
    """Core Audio render-session peak meters through ctypes (Windows only).

    All COM calls happen on the thread that created the instance.
    """

    _CLSID_ENUMERATOR = "bcde0395-e52f-467c-8e3d-c4579291692e"
    _IID_ENUMERATOR = "a95664d2-9614-4f35-a746-de8db63617e6"
    _IID_MANAGER2 = "77aa99a0-1bd6-484f-8bc7-2c654c9a9b6f"
    _IID_CONTROL2 = "bfb7ff88-7239-4fc9-8fa2-07c950be9c6d"
    _IID_METER = "c02216f6-8c67-4b5b-9d00-d008e73e0064"

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes
        from uuid import UUID

        self._c = ctypes
        self._w = wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        self._GUID = GUID
        self._guid = lambda value: GUID.from_buffer_copy(UUID(value).bytes_le)
        self._ole = ctypes.OleDLL("ole32")
        self._ole.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        self._ole.CoInitializeEx.restype = ctypes.c_long
        self._ole.CoCreateInstance.argtypes = [ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                               ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
        self._ole.CoCreateInstance.restype = ctypes.c_long
        self._ole.CoUninitialize.argtypes = []
        self._ole.CoUninitialize.restype = None  # void: no HRESULT to check
        hr = self._ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
        if hr < 0 and (hr & 0xFFFFFFFF) != 0x80010106:  # RPC_E_CHANGED_MODE
            raise OSError(f"CoInitializeEx: 0x{hr & 0xFFFFFFFF:08x}")
        self._uninit = hr in (0, 1)
        self._meters: dict[int, Any] = {}

    def _vcall(self, obj, slot, *argtypes):
        c = self._c
        table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
        return c.WINFUNCTYPE(c.c_long, c.c_void_p, *argtypes)(table[slot])

    @staticmethod
    def _check(hr: int, label: str) -> None:
        if hr < 0:
            raise OSError(f"{label}: 0x{hr & 0xFFFFFFFF:08x}")

    def _release(self, ptr) -> None:
        if ptr is not None and ptr.value:
            self._vcall(ptr, 2)(ptr)
            ptr.value = None

    def _query(self, obj, iid: str):
        c = self._c
        out = c.c_void_p()
        ident = self._guid(iid)
        self._check(self._vcall(obj, 0, c.POINTER(self._GUID), c.POINTER(c.c_void_p))(
            obj, c.byref(ident), c.byref(out)), "QueryInterface")
        return out

    def _drop_meters(self) -> None:
        for meter in self._meters.values():
            try:
                self._release(meter)
            except OSError:
                pass
        self._meters = {}

    def scan(self, eligible: Callable[[int], bool] | None = None) -> list[dict[str, Any]]:
        """List active single-process render sessions with their current peak.

        Only sessions whose pid passes ``eligible`` get a meter at all. Keeps
        one meter per pid for ``read_peak`` until the next scan.
        """
        c, w = self._c, self._w
        self._drop_meters()
        rows: list[dict[str, Any]] = []
        clsid, iid = self._guid(self._CLSID_ENUMERATOR), self._guid(self._IID_ENUMERATOR)
        enum = c.c_void_p()
        self._check(self._ole.CoCreateInstance(c.byref(clsid), None, 23, c.byref(iid), c.byref(enum)),
                    "CoCreateInstance")
        coll = c.c_void_p()
        try:
            # eRender = 0, DEVICE_STATE_ACTIVE = 1
            self._check(self._vcall(enum, 3, c.c_int, w.DWORD, c.POINTER(c.c_void_p))(
                enum, 0, 1, c.byref(coll)), "EnumAudioEndpoints")
            total = w.UINT()
            self._check(self._vcall(coll, 3, c.POINTER(w.UINT))(coll, c.byref(total)), "GetCount")
            for di in range(min(total.value, 16)):
                dev, mgr, sessions = c.c_void_p(), c.c_void_p(), c.c_void_p()
                try:
                    self._check(self._vcall(coll, 4, w.UINT, c.POINTER(c.c_void_p))(
                        coll, di, c.byref(dev)), "Item")
                    iid_mgr = self._guid(self._IID_MANAGER2)
                    self._check(self._vcall(dev, 3, c.POINTER(self._GUID), w.DWORD, c.c_void_p,
                                            c.POINTER(c.c_void_p))(
                        dev, c.byref(iid_mgr), 23, None, c.byref(mgr)), "Activate")
                    self._check(self._vcall(mgr, 5, c.POINTER(c.c_void_p))(mgr, c.byref(sessions)),
                                "GetSessionEnumerator")
                    count = c.c_int()
                    self._check(self._vcall(sessions, 3, c.POINTER(c.c_int))(sessions, c.byref(count)),
                                "GetCount")
                    for si in range(min(count.value, 256)):
                        self._scan_session(sessions, si, rows, eligible)
                except OSError:
                    continue
                finally:
                    self._release(sessions)
                    self._release(mgr)
                    self._release(dev)
        finally:
            self._release(coll)
            self._release(enum)
        return rows

    def _scan_session(self, sessions, index: int, rows: list[dict[str, Any]],
                      eligible: Callable[[int], bool] | None) -> None:
        c, w = self._c, self._w
        control, control2, meter = c.c_void_p(), None, None
        try:
            if self._vcall(sessions, 4, c.c_int, c.POINTER(c.c_void_p))(sessions, index, c.byref(control)) < 0:
                return
            state = c.c_int()
            # AudioSessionStateActive = 1
            if self._vcall(control, 3, c.POINTER(c.c_int))(control, c.byref(state)) != 0 or state.value != 1:
                return
            control2 = self._query(control, self._IID_CONTROL2)
            pid = w.DWORD()
            # Non-zero success (AUDCLNT_S_NO_SINGLE_PROCESS) marks a shared session.
            if self._vcall(control2, 14, c.POINTER(w.DWORD))(control2, c.byref(pid)) != 0 or pid.value <= 4:
                return
            if eligible is not None and not eligible(int(pid.value)):
                return
            meter = self._query(control, self._IID_METER)
            peak = self._read(meter)
            if peak is None:
                return
            key = int(pid.value)
            if key in self._meters:
                rows_peak = next((r for r in rows if r["pid"] == key), None)
                if rows_peak is not None and peak > rows_peak["peak"]:
                    rows_peak["peak"] = peak
                    self._release(self._meters[key])
                    self._meters[key] = meter
                    meter = None
                return
            self._meters[key] = meter
            meter = None
            rows.append({"pid": key, "peak": peak})
        except OSError:
            return
        finally:
            self._release(meter)
            self._release(control2)
            self._release(control)

    def _read(self, meter) -> float | None:
        c = self._c
        peak = c.c_float()
        if self._vcall(meter, 3, c.POINTER(c.c_float))(meter, c.byref(peak)) < 0:
            return None
        value = float(peak.value)
        return value if math.isfinite(value) else None

    def read_peak(self, pid: int) -> float | None:
        meter = self._meters.get(pid)
        return None if meter is None else self._read(meter)

    def close(self) -> None:
        self._drop_meters()
        if self._uninit:
            self._ole.CoUninitialize()
            self._uninit = False


def _process_name(pid: int, cache: dict[int, tuple[float, str]]) -> str:
    try:
        proc = psutil.Process(pid)
        created = proc.create_time()
        cached = cache.get(pid)
        if cached and cached[0] == created:
            return cached[1]
        name = proc.name()
        cache[pid] = (created, name)
        return name
    except (psutil.Error, OSError, ValueError):
        cache.pop(pid, None)
        return ""


class _Lane:
    """One source selection, either with or without this app's own shell.

    Pages that count the built-in player and pages that do not are served by
    separate lanes, so neither ever follows a source it did not ask for.
    """

    def __init__(self, include_self: bool):
        self.include_self = include_self
        self._reset_trackers()
        self.current: dict[str, Any] | None = None
        self.best: dict[str, Any] | None = None   # the loudest player at the last scan
        self.last_audible = 0.0

    def reset(self) -> None:
        self.current = None
        self.best = None
        self._reset_trackers()

    def _reset_trackers(self):
        self.tracker = TempoTracker()
        self.reactions = MusicReactions()
        self.profile = RhythmProfile(SAMPLE_HZ)

    def probe(self, now):
        if not self.current or now - self.last_audible > 0.65:
            return None
        return MusicProbe(self.current["pid"], normalize_process_name(self.current["name"]),
                          self.reactions.started, self.profile.style)

    def on_scan(self, rows: list[dict[str, Any]], now: float) -> None:
        found = pick_music_session(rows, include_self=self.include_self)
        # Prefer a dedicated player over an unrelated browser/video session.
        if not found:
            candidates = ({**r, "label": MEDIA_APPS[normalize_process_name(r["name"])]}
                          for r in rows if normalize_process_name(r["name"]) in MEDIA_APPS
                          and r["peak"] >= MIN_AUDIBLE_PEAK)
            found = max(candidates, key=lambda r: r["peak"], default=None)
        self.best = found
        if found is None:
            if self.current is not None and now - self.last_audible > HOLD_SECONDS:
                self.reset()
            return
        if self.current is None or found["pid"] != self.current["pid"]:
            # Stay on the current player while it is still playing: its session
            # is active and it was audible lately. One scan's instant peak is
            # not enough, a quiet bar would hand the beat to another player.
            pid = self.current["pid"] if self.current else None
            active = any(r["pid"] == pid for r in rows)
            prefer_player = (self.current and normalize_process_name(self.current["name"]) in MEDIA_APPS
                             and normalize_process_name(found["name"]) not in MEDIA_APPS)
            if prefer_player or not (active and now - self.last_audible <= HOLD_SECONDS):
                self.current = found
                self._reset_trackers()
                self.last_audible = now
            return
        self.last_audible = now

    def tick(self, meters, now: float) -> dict[str, Any]:
        if self.current is None:
            return MusicGrooveMonitor._idle_snapshot()
        peak = meters.read_peak(self.current["pid"])
        # A paused session, or the gap between two tracks, has no meter until
        # it is active again: count it as silence so HOLD_SECONDS applies.
        if peak is None:
            peak = 0.0
        if peak >= MIN_AUDIBLE_PEAK:
            self.last_audible = now
        self.tracker.push(peak, now)
        if now - self.last_audible > HOLD_SECONDS:
            # Hand over straight to another player that was playing at the last
            # scan, instead of going idle and fading back in a second later.
            nxt = self.best if self.best and self.best["pid"] != self.current["pid"] else None
            # The candidate is from the last scan: make sure it still plays,
            # so a player that stopped meanwhile does not get a fresh hold.
            if nxt is not None and (meters.read_peak(nxt["pid"]) or 0.0) < MIN_AUDIBLE_PEAK:
                nxt = None
            self.reset()
            if nxt is None:
                return MusicGrooveMonitor._idle_snapshot()
            self.current, self.best, self.last_audible = nxt, nxt, now
            peak = 0.0
        features = self.tracker.features(now)
        self.profile.push(now, peak, features)
        mixed = normalize_process_name(self.current["name"]) in MEDIA_APPS
        if not self.reactions.push(peak, now, features, mixed):
            return MusicGrooveMonitor._idle_snapshot()
        return {"mode": "music", "app": self.current["label"],
                "reaction": fresh(self.reactions.event, now),
                "self": normalize_process_name(self.current.get("name", "")) in SELF_APP_PROCESSES,
                **features}


class MusicGrooveMonitor:
    """Shared background monitor; started by subscribers, stopped when idle."""

    def __init__(self, meters_factory: Callable[[], Any] | None = None,
                 name_of: Callable[[int, dict], str] | None = None):
        self._lock = threading.Lock()
        self._subscribers = 0
        self._self_subscribers = 0
        self._thread: threading.Thread | None = None
        self._idle_since: float | None = None
        self._meters_factory = meters_factory or _WindowsSessionMeters
        self._name_of = name_of or _process_name
        self._snapshots: dict[bool, dict[str, Any]] = {False: self._idle_snapshot(), True: self._idle_snapshot()}
        self._probes = {}
        self._seq = 0
        self._published_at = time.monotonic()

    @staticmethod
    def supported() -> bool:
        return sys.platform == "win32"

    @staticmethod
    def _idle_snapshot(mode: str = "idle") -> dict[str, Any]:
        return {"mode": mode, "app": None, "self": False, "energy": 0.0, "onset": 0.0, "punch": 0.0,
                "bpm": 0.0, "confidence": 0.0, "phase": 0.0}

    def subscribe(self, include_self: bool = False) -> None:
        with self._lock:
            self._subscribers += 1
            self._self_subscribers += 1 if include_self else 0
            self._idle_since = None
            if self.supported() and (self._thread is None or not self._thread.is_alive()):
                self._thread = threading.Thread(target=self._worker_main, name="music-groove-meter", daemon=True)
                self._thread.start()

    def unsubscribe(self, include_self: bool = False) -> None:
        with self._lock:
            self._subscribers = max(0, self._subscribers - 1)
            self._self_subscribers = max(0, self._self_subscribers - (1 if include_self else 0))
            if self._subscribers == 0:
                self._idle_since = time.monotonic()

    def snapshot(self, include_self: bool = False) -> tuple[int, dict[str, Any]]:
        """The latest state for pages that do (or do not) count the built-in player.

        The beat phase is advanced to the moment of the call, so a reader that
        polls between two worker ticks still gets the phase of "now".
        """
        with self._lock:
            snap = dict(self._snapshots[bool(include_self)])
            age = max(0.0, time.monotonic() - self._published_at)
            seq = self._seq
        bpm = snap.get("bpm") or 0.0
        if bpm > 0:
            snap["phase"] = round((snap.get("phase", 0.0) + bpm / 60.0 * age) % 1.0, 4)
        return seq, snap

    def listening_probe(self, include_self: bool) -> MusicProbe | None:
        # Internal only. Neither the PID nor the window text belongs in SSE.
        with self._lock:
            if time.monotonic() - self._published_at > 1.5:
                return None
            return self._probes.get(include_self)

    def _publish(self, plain: dict[str, Any], with_self: dict[str, Any], at: float | None = None,
                 *, probes=None) -> None:
        """Store both lanes' state; ``at`` is the moment their beat phase refers to."""
        with self._lock:
            self._probes = probes or {}
            self._snapshots = {False: plain, True: with_self}
            self._seq += 1
            self._published_at = time.monotonic() if at is None else at

    def _should_stop(self) -> bool:
        with self._lock:
            stop = (self._subscribers == 0 and self._idle_since is not None
                    and time.monotonic() - self._idle_since >= IDLE_STOP_SECONDS)
            if stop and self._thread is threading.current_thread():
                # Released under the same lock, so a page that connects right
                # now starts a fresh worker instead of finding this one leaving.
                self._thread = None
            return stop

    def _lanes_wanted(self) -> dict[bool, bool]:
        """Which lanes have pages: keyed by whether they count the built-in player."""
        with self._lock:
            return {False: self._subscribers > self._self_subscribers, True: self._self_subscribers > 0}

    def _worker_main(self) -> None:
        winmm = None
        try:
            import ctypes
            winmm = ctypes.WinDLL("winmm")
            winmm.timeBeginPeriod(1)
        except (OSError, AttributeError):
            winmm = None
        failing = False
        try:
            while True:
                meters = None
                try:
                    meters = self._meters_factory()
                    self._loop(meters)
                    return
                except Exception as exc:  # the thread must never take the server down
                    if not failing:
                        logger.warning("music groove meter failed, retrying: %s", exc)
                    failing = True
                    error = self._idle_snapshot("error")
                    self._publish(error, dict(error))
                finally:
                    if meters is not None:
                        try:
                            meters.close()
                        except Exception:
                            pass
                # Audio endpoints come and go (a headset unplugged, the audio
                # service restarting): rebuild the meters while pages still wait.
                deadline = time.monotonic() + RETRY_SECONDS
                while time.monotonic() < deadline:
                    if self._should_stop():
                        return
                    time.sleep(0.1)
        finally:
            if winmm is not None:
                winmm.timeEndPeriod(1)
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None
                # A worker that started while this one was leaving owns the
                # snapshots now; resetting them would make its pages stutter.
                if self._thread is None:
                    self._probes = {}
                    self._snapshots = {False: self._idle_snapshot(), True: self._idle_snapshot()}
                    self._seq += 1

    def _loop(self, meters) -> None:
        names: dict[int, tuple[float, str]] = {}
        lanes = {False: _Lane(False), True: _Lane(True)}
        games: dict[int, GameReactions] = {}
        next_scan = 0.0
        period = 1.0 / SAMPLE_HZ
        next_tick = time.monotonic()
        while not self._should_stop():
            now = time.monotonic()
            wanted = self._lanes_wanted()
            for key, lane in lanes.items():
                if not wanted[key] and lane.current is not None:
                    lane.reset()
            if now >= next_scan:
                next_scan = now + SCAN_INTERVAL
                with_self = wanted[True]

                def eligible(pid: int) -> bool:
                    name = normalize_process_name(self._name_of(pid, names))
                    return (music_app_label(name, include_self=with_self) is not None
                            or name in MEDIA_APPS or is_game(name))

                rows = [dict(row, name=self._name_of(row["pid"], names)) for row in meters.scan(eligible)]
                # Retain even silent game sessions. A one-frame sound between
                # scans would otherwise never be observed.
                games = {r["pid"]: games.get(r["pid"]) or GameReactions()
                         for r in rows if is_game(normalize_process_name(r["name"]))}
                for key, lane in lanes.items():
                    if wanted[key]:
                        lane.on_scan(rows, now)
            snaps = {key: lane.tick(meters, now) if wanted[key] else self._idle_snapshot()
                     for key, lane in lanes.items()}
            for pid, game in games.items():
                game.push(meters.read_peak(pid) or 0.0, now, MIN_AUDIBLE_PEAK)
            audible = [g for g in games.values() if now - g.audible <= HOLD_SECONDS]
            if audible:
                # Game audio takes precedence over any background playlist.
                hit = max((fresh(g.event, now) for g in audible), key=lambda e: e["level"] if e else 0)
                for key in snaps:
                    if wanted[key]:
                        snaps[key] = {**self._idle_snapshot("game"), "app": "Game", "reaction": hit}
            probes = {k: lanes[k].probe(now) for k in lanes if snaps[k]["mode"] == "music"}
            self._publish(snaps[False], snaps[True], at=now, probes=probes)
            next_tick += period
            delay = next_tick - time.monotonic()
            if delay < -0.5:
                next_tick = time.monotonic()
            elif delay > 0:
                time.sleep(delay)


_monitor: MusicGrooveMonitor | None = None
_monitor_lock = threading.Lock()


def get_music_groove_monitor() -> MusicGrooveMonitor:
    global _monitor
    with _monitor_lock:
        if _monitor is None:
            _monitor = MusicGrooveMonitor()
        return _monitor
