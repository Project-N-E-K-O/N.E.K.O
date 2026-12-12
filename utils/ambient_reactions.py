"""Envelope-only reactions. No capture, titles or window inspection."""

from __future__ import annotations

from collections import deque
import math


# Mixed media must demonstrate a beat before the avatar starts moving.
MEDIA_APPS = {
    "chrome.exe": "Chrome", "msedge.exe": "Edge", "firefox.exe": "Firefox",
    "brave.exe": "Brave", "opera.exe": "Opera", "vivaldi.exe": "Vivaldi",
    "chromium.exe": "Chromium", "arc.exe": "Arc", "zen.exe": "Zen",
    "qqbrowser.exe": "QQ Browser", "360se.exe": "360 Browser", "360chrome.exe": "360 Chrome",
    "360chromex.exe": "360 Chrome X", "sogouexplorer.exe": "Sogou Browser",
    "browser.exe": "Browser", "waterfox.exe": "Waterfox", "librewolf.exe": "LibreWolf",
    "vlc.exe": "VLC", "mpv.exe": "mpv", "wmplayer.exe": "Windows Media Player",
    "potplayermini64.exe": "PotPlayer", "potplayermini.exe": "PotPlayer",
    "mpc-hc64.exe": "MPC-HC", "mpc-be64.exe": "MPC-BE", "bilibili.exe": "bilibili",
}

GAME_APPS = frozenset("""
    yuanshen.exe genshinimpact.exe starrail.exe zenlesszonezero.exe
    client-win64-shipping.exe honkaiimpact3rd.exe cs2.exe dota2.exe
    valorant-win64-shipping.exe overwatch.exe r5apex.exe r5apex_dx12.exe
    rainbowsix.exe fortniteclient-win64-shipping.exe tslgame.exe
    minecraft.windows.exe robloxplayerbeta.exe eldenring.exe sekiro.exe
    cyberpunk2077.exe gta5.exe gta5_enhanced.exe rdr2.exe bg3.exe bg3_dx11.exe
    monsterhunterwilds.exe monsterhunterworld.exe terraria.exe stardewvalley.exe
    balatro.exe hollow_knight.exe helldivers2.exe factorio.exe warframe.x64.exe
    wow.exe wowclassic.exe ffxiv_dx11.exe destiny2.exe
""".lower().split()) | {"league of legends.exe", "hollow knight silksong.exe"}


def is_game(name: str) -> bool:
    return name in GAME_APPS or name.endswith(("-win64-shipping.exe", "-win32-shipping.exe"))


class MusicReactions:
    """Compare a short section to the preceding mix, independently of volume."""

    def __init__(self):
        self.short = self.bed = 0.0
        self.started = self.last = None
        self.rhythmic_until = self.next_note = self.next_rise = -math.inf
        self.rising_since = None
        self.event = None

    def push(self, peak, now, features, mixed):
        if self.started is None:
            self.started = now
            self.last = now
            self.short = self.bed = peak
        dt = min(0.25, max(0, now - self.last))
        self.last = now
        self.short += (peak - self.short) * (1 - math.exp(-dt / 0.65))
        self.bed += (peak - self.bed) * (1 - math.exp(-dt / (0.5 if now - self.started < 3 else 10)))
        if features["confidence"] >= 0.42 and features["bpm"] > 0:
            self.rhythmic_until = now + 1.8
        if mixed and now > self.rhythmic_until:
            self.rising_since = None
            return False

        ratio = self.short / max(0.006, self.bed)
        if now - self.started >= 6 and ratio >= 1.28 and features["energy"] > 0.15:
            if self.rising_since is None:
                self.rising_since = now
            if now - self.rising_since >= 0.65 and now >= self.next_rise:
                level = 3 if ratio >= 1.65 else 2
                self.event = {"id": now, "kind": "climax", "level": level}
                self.next_rise, self.next_note = now + 16, now + 7
        else:
            self.rising_since = None

        if (now >= self.next_note and now - self.started >= 4 and now <= self.rhythmic_until
                and features["onset"] > 0.55 and features["energy"] > 0.1):
            self.event = {"id": now, "kind": "notes", "level": 1}
            self.next_note = now + 10
        return True


class GameReactions:
    """Notice outlying attacks, ignoring the steady bed and repeating pulses."""

    def __init__(self):
        self.last = self.started = None
        self.audible = self.attack = self.next_hit = -math.inf
        self.bed = self.fast = 0.0
        self.hits = deque(maxlen=10)
        self.event = None

    def push(self, peak, now, threshold):
        if self.started is None:
            self.started = self.last = now
        dt = min(0.25, max(0, now - self.last))
        self.last = now
        if peak >= threshold:
            self.audible = now
        # Compare against both the recent envelope and a slow noise floor.
        scale = max(0.012, self.bed, self.fast)
        ratio = peak / scale
        self.fast = max(peak, self.fast * math.exp(-dt / 0.13))
        self.bed += (peak - self.bed) * (1 - math.exp(-dt / 1.6))
        if ratio < 2.15 or now - self.attack < 0.14:
            return
        self.attack = now
        # Two earlier attacks are needed even for a slow three-second pulse.
        recent = [(t, p) for t, p in self.hits if now - t <= 6.1]
        self.hits.append((now, peak))
        if now < self.next_hit or now - self.started < 1.2:
            return
        if len(recent) >= 2:
            t1, t2 = recent[-2][0], recent[-1][0]
            regular = abs((now - t2) - (t2 - t1)) < 0.075
            # Keep the shorter window for dense, irregular bursts.
            dense = [p for t, p in recent if now - t < 4]
            if regular and peak < max(p for _, p in recent) * 1.35:
                return
            if len(dense) >= 5 and peak < max(dense) * 1.35:
                return
        level = 3 if ratio >= 6 else 2 if ratio >= 3.3 else 1
        self.event = {"id": now, "kind": "impact", "level": level}
        self.next_hit = now + 3.5


def fresh(event, now):
    # The 20 Hz SSE reader may skip several 60 Hz meter frames.
    return event if event and now - event["id"] <= 0.25 else None
