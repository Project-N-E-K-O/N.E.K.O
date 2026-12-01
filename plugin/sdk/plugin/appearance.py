"""Publish an appearance snapshot for host rendering (protocol version 1).

The host binds a provider and its renderer by digest. The provider supplies
validated snapshot data, background files and the renderer resources.
"""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from threading import Event, Thread

from plugin.sdk.shared.core.base_runtime import resolve_plugin_shared_dir

LEASE_SECONDS = 10
_PUBLISH_INTERVAL = 2
MAX_SNAPSHOT_BYTES = 256 * 1024
MAX_REPORT_BYTES = 32 * 1024
APPEARANCE_DIRECTORY = "appearance-v1"
RENDERER_SCRIPT = "neko-theme-studio.js"
RENDERER_STYLE = "neko-theme-studio.css"


def atomic_bytes(path: Path, data: bytes) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def publication_root(plugin_id: str) -> Path:
    return resolve_plugin_shared_dir(plugin_id) / APPEARANCE_DIRECTORY


class AppearancePublisher:
    """Keep one provider's snapshot available while its plugin process is running."""

    def __init__(
        self, plugin_id: str, renderer: Path, snapshot: Callable[[], bytes],
        on_report: Callable[[dict], None] | None = None,
    ) -> None:
        self.root = publication_root(plugin_id)
        self._renderer = renderer
        self._snapshot = snapshot
        self._on_report = on_report
        self._token = uuid.uuid4().hex.encode("ascii")
        self._stop = Event()
        self._thread: Thread | None = None
        self._last_snapshot = b""
        self._last_report = b""

    def start(self) -> None:
        if self._thread is not None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        # Only accept reports that arrive after this publisher becomes active.
        try:
            with (self.root / "last-report.json").open("rb") as stream:
                self._last_report = stream.read(MAX_REPORT_BYTES + 1)
        except OSError:
            pass
        for name in (RENDERER_SCRIPT, RENDERER_STYLE):
            atomic_bytes(self.root / name, (self._renderer / name).read_bytes())
        self._publish()
        self._thread = Thread(target=self._renew, daemon=True, name="appearance-publisher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
        lease = self.root / "lease"
        try:
            if lease.read_bytes() == self._token:
                lease.unlink(missing_ok=True)
        except OSError:
            pass

    def _publish(self) -> None:
        data = self._snapshot()
        if not data or len(data) > MAX_SNAPSHOT_BYTES:
            raise ValueError("Appearance snapshot is outside the size limit")
        if data != self._last_snapshot:
            atomic_bytes(self.root / "snapshot.json", data)
            self._last_snapshot = data
        if not self._stop.is_set():
            atomic_bytes(self.root / "lease", self._token)

    def _renew(self) -> None:
        while not self._stop.wait(_PUBLISH_INTERVAL):
            try:
                self._publish()
                if self._on_report:
                    self._read_report()
            except (OSError, ValueError):
                # Transient failures retry on the next heartbeat. The lease
                # expires if the provider is unable to keep it current.
                continue

    def _read_report(self) -> None:
        try:
            with (self.root / "last-report.json").open("rb") as stream:
                data = stream.read(MAX_REPORT_BYTES + 1)
        except FileNotFoundError:
            return
        if data == self._last_report or len(data) > MAX_REPORT_BYTES:
            return
        self._last_report = data
        report = json.loads(data)
        if self._on_report and isinstance(report, dict):
            self._on_report(report)
