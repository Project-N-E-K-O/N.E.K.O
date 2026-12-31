"""Bounded upload admission shared by plugin managers, including different loops."""
import asyncio
import threading
import time
from collections import deque


class UploadGate:
    def __init__(self, active, waiting, per_plugin, total, wait_seconds):
        self.active = active
        self.waiting = waiting
        self.per_plugin = per_plugin
        self.total = total
        self.wait_seconds = wait_seconds
        self._recent = deque()
        self._owners = set()
        self._queue = deque()
        self._lock = threading.Lock()

    def _check_rate_locked(self, owner):
        now = time.monotonic()
        while self._recent and self._recent[0][0] <= now - 60:
            self._recent.popleft()
        if (len(self._recent) >= self.total or
                sum(name == owner for _, name in self._recent) >= self.per_plugin):
            raise RuntimeError("media rate limit exceeded (rolling 60 seconds)")
        return now

    def _admit_locked(self, owner):
        now = self._check_rate_locked(owner)
        self._owners.add(owner)
        self._recent.append((now, owner))

    async def acquire(self, owner):
        with self._lock:
            if owner in self._owners or owner in self._queue:
                raise RuntimeError("media upload already pending")
            if not self._queue and len(self._owners) < self.active:
                self._admit_locked(owner)
                return
            self._check_rate_locked(owner)
            if len(self._queue) >= self.waiting:
                raise RuntimeError("media queue full")
            self._queue.append(owner)
        try:
            async with asyncio.timeout(self.wait_seconds):
                while True:
                    await asyncio.sleep(0.02)
                    with self._lock:
                        if self._queue[0] == owner and len(self._owners) < self.active:
                            self._admit_locked(owner)
                            self._queue.popleft()
                            return
        except BaseException:
            with self._lock:
                self._queue.remove(owner)
            raise

    def release(self, owner):
        with self._lock:
            self._owners.discard(owner)


IMAGES = UploadGate(active=4, waiting=8, per_plugin=120, total=480, wait_seconds=1)
VIDEOS = UploadGate(active=2, waiting=4, per_plugin=4, total=16, wait_seconds=5)
