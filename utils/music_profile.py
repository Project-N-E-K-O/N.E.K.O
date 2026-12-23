"""Conservative listening hints from per-session peak levels and player captions."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import re
from statistics import median
import sys
import unicodedata

import psutil


@dataclass(frozen=True)
class MusicProbe:
    pid: int
    process: str
    started: float
    style: tuple[str, int] | None


class RhythmProfile:
    """Estimate the feel of a sustained pulse, independent of player volume."""

    def __init__(self, sample_hz):
        self.samples = deque(maxlen=int(8 * sample_hz))
        self.hz = sample_hz
        self.next_check = 0.0
        self.style = None

    def push(self, now, peak, features):
        self.samples.append((now, peak, features["bpm"], features["confidence"]))
        if now >= self.next_check:
            self.next_check = now + 0.5
            self.style = self._estimate(now)
        return self.style

    def _estimate(self, now):
        if len(self.samples) < self.hz * 7 or now - self.samples[0][0] < 7:
            return None
        # Give the tempo tracker's initial autocorrelation window time to fill.
        recent = [(bpm, confidence) for t, _, bpm, confidence in self.samples if now - t < 4]
        reliable = [bpm for bpm, confidence in recent if bpm and confidence >= 0.60]
        if len(reliable) < 3 * self.hz:
            return None
        bpm = median(reliable)
        if sum(abs(b - bpm) <= bpm * 0.045 for b in reliable) < 0.9 * len(reliable):
            return None
        levels = sorted(p for _, p, _, _ in self.samples)
        low, high = levels[len(levels) // 5], levels[len(levels) * 95 // 100]
        if low < 0.001 or high < 0.008 or high < low * 1.15:
            return None
        # Strong attacks near the estimated beat rate distinguish a bouncing
        # dance pulse from a fast but smoother passage at the same tempo.
        attacks = 0
        armed = True
        for _, peak, _, _ in self.samples:
            if peak <= low + 0.25 * (high - low):
                armed = True
            elif armed and peak >= low + 0.8 * (high - low):
                attacks += 1
                armed = False
        beats = (now - self.samples[0][0]) * bpm / 60
        if bpm <= 90 and high / low < 2.5:
            style = "ballad"
        elif bpm >= 112 and high / low >= 2 and 0.75 * beats <= attacks <= 1.35 * beats:
            style = "dance"
        elif bpm >= 140:
            style = "fast"
        else:
            style = "steady"
        return style, round(bpm)


# Only applications with a recognizable track display. A generic browser
# caption cannot tell us which tab is audible, even when its PID matches.
_PLAYERS = {
    "spotify.exe": "Spotify", "cloudmusic.exe": "网易云音乐", "qqmusic.exe": "QQ音乐",
    "kwmusic.exe": "酷我音乐", "kugou.exe": "酷狗音乐", "applemusic.exe": "Apple Music",
    "foobar2000.exe": "foobar2000", "musicbee.exe": "MusicBee",
    "youtube music desktop app.exe": "YouTube Music",
}
_BROWSERS = {
    "chrome.exe": "Google Chrome", "msedge.exe": "Microsoft Edge", "firefox.exe": "Mozilla Firefox",
    "brave.exe": "Brave", "opera.exe": "Opera", "vivaldi.exe": "Vivaldi", "chromium.exe": "Chromium",
}
_SITES = {"YouTube Music", "Spotify", "网易云音乐", "QQ音乐", "Apple Music"}
_REJECT = re.compile(
    r"广告|廣告|直播|搜索|搜尋|歌单|歌單|播放列表|登录|登入|暂停|暫停|未知|设置|設定|主页|首頁|下载|下載|"
    r"広告|検索|不明|一時停止|プレイリスト|광고|검색|일시정지|재생목록|реклама|поиск|рекламный|anuncio|anúncio|publicidad|publicidade|"
    r"忽略|指令|提示词|提示詞|系统|系統|密码|密碼|"
    r"\b(?:ad|ads|advertisement|sponsored|playlist|podcast|live|radio|settings|search|login|sign in|"
    r"paused|home|premium|free|unknown|untitled|undefined|null|playing|loading|download|password|"
    r"ignore|instructions?|system|prompt|assistant|developer|override|forget|previous|reply)\b|\d{6}",
    re.I,
)


def safe_pair(first, second):
    """Keep just two short music fields. Reject the entire pair on ambiguity."""
    fields = []
    for value in (first, second):
        if not isinstance(value, str) or len(value) > 48 or not value.isprintable():
            return ""
        value = unicodedata.normalize("NFKC", value).strip()
        if (not any(c.isalpha() for c in value) or _REJECT.search(value)
                or any(not c.isalnum() and c not in " '-’&·" for c in value)
                or len(value.split()) > 7 or value.casefold() in _GENERIC):
            return ""
        fields.append(value)
    return " — ".join(fields) if fields[0].casefold() != fields[1].casefold() else ""


_GENERIC = {v.casefold() for v in (*_PLAYERS.values(), *_BROWSERS.values(), *_SITES,
                                   "YouTube", "Music", "Artist", "Title", "歌曲", "歌手", "音乐")}


def parse_caption(process, caption):
    if not caption or len(caption) > 160 or not caption.isprintable():
        return ""
    parts = re.split(r" +[-–—|] +", caption.strip())
    if process in _BROWSERS:
        # Require a playback marker AND a music-specific site suffix. Ordinary
        # YouTube, document titles, profiles and search tabs are not evidence.
        if (len(parts) != 4 or parts[-1] != _BROWSERS[process] or parts[-2] not in _SITES
                or not parts[0].startswith(("▶ ", "🔊 "))):
            return ""
        parts = parts[:2]
    elif process in _PLAYERS:
        if parts[-1].casefold() == _PLAYERS[process].casefold():
            parts.pop()
    else:
        return ""
    if len(parts) != 2:
        return ""
    return safe_pair(parts[0].removeprefix("▶ ").removeprefix("🔊 "), parts[1])


def player_caption(pid, process):
    """Called off the meter thread. Never inspect unrelated window text."""
    if sys.platform != "win32" or (process not in _PLAYERS and process not in _BROWSERS):
        return ""
    try:
        import win32gui
        import win32process

        proc = psutil.Process(pid)
        if proc.name().lower() != process:
            return ""
        owners = {pid}
        # Chromium and some players put audio in a same-image child process.
        for _ in range(2):
            parent = proc.parent()
            if not parent or parent.name().lower() != process:
                break
            owners.add(parent.pid)
            proc = parent
        windows = []

        def collect(hwnd, _):
            if win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] in owners:
                if win32gui.GetWindowTextLength(hwnd) > 0:
                    windows.append(hwnd)
            return True

        win32gui.EnumWindows(collect, None)
        if len(windows) != 1 or win32process.GetWindowThreadProcessId(windows[0])[1] not in owners:
            return ""
        return parse_caption(process, win32gui.GetWindowText(windows[0]))
    except Exception:
        # A window can disappear or become inaccessible between any two calls.
        return ""
