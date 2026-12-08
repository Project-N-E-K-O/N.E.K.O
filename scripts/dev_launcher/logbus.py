"""One log line per step, kept in a ring buffer for the diagnostics report."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable
from datetime import datetime

from .errors import redact_url_credentials


class LogBus:
    """Collects the launcher's own lines and forwards them to the UI.

    The UI only ever receives rendered lines; nothing here knows about tkinter,
    which keeps the pipeline testable without a display.
    """

    def __init__(self, capacity: int = 600) -> None:
        self._lines: deque[str] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._sink: Callable[[str], None] | None = None

    def set_sink(self, sink: Callable[[str], None] | None) -> None:
        self._sink = sink

    def write(self, message: str) -> None:
        line = f"[{datetime.now():%H:%M:%S}] {redact_url_credentials(message)}"
        with self._lock:
            self._lines.append(line)
            sink = self._sink
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            # The terminal may already be gone (SIGHUP on window close); logging must
            # never stop the shutdown path. The line is still kept in the ring buffer.
            pass
        if sink is not None:
            try:
                sink(line)
            except Exception:
                # A dead UI must never break the pipeline.
                pass

    def tail(self, count: int = 80) -> list[str]:
        with self._lock:
            return list(self._lines)[-count:]

    def text(self, count: int = 120) -> str:
        return "\n".join(self.tail(count))
