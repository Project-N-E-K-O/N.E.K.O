"""Local, versioned settings for built-in transports.

Only the console can write these files. Incoming platform messages never become
configuration.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Callable

from utils.file_utils import atomic_write_json


class SettingsConflict(ValueError):
    pass


class LocalSettings:
    def __init__(self, path: Callable[[], Path], defaults: dict[str, Any]):
        self.path = path
        self.defaults = defaults
        self.lock = asyncio.Lock()

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"revision": 0, **self.defaults}
        if not isinstance(value, dict) or type(value.get("revision")) is not int or value["revision"] < 0:
            raise ValueError("invalid_settings_file")
        if any(key in value and type(value[key]) is not type(default) for key, default in self.defaults.items()):
            raise ValueError("invalid_settings_file")
        return {"revision": value["revision"], **{key: value.get(key, default) for key, default in self.defaults.items()}}

    def _write(self, value: dict[str, Any]) -> None:
        path = self.path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, value)
        if os.name != "nt":
            path.chmod(0o600)

    async def get(self) -> dict[str, Any]:
        async with self.lock:
            return await asyncio.to_thread(self._read)

    async def update(self, changes: dict[str, Any], revision: int) -> dict[str, Any]:
        async with self.lock:
            current = await asyncio.to_thread(self._read)
            if revision != current["revision"]:
                raise SettingsConflict("settings_changed_reload")
            value = {**current, **changes, "revision": revision + 1}
            # Keep the lock until an atomic write finishes, even on request cancellation.
            task = asyncio.create_task(asyncio.to_thread(self._write, value))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            return value
