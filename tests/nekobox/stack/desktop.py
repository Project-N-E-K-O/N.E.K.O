"""The simulated user's desktop, as the stack under test sees it.

The product asks the operating system what the user is doing: which window is
in front, how long keyboard and mouse have been idle, whether the display is
off or the session locked, and, when the page does not answer in time, what
is on the screen. In a sandbox those answers would describe the developer's
machine, not the simulated user: her activity state would follow whoever sits
at the real keyboard, and real window titles and a real screenshot would go
into prompts.

Here the four places that ask are given the simulated desktop instead. The
orchestrator sets it over the control channel (``POST /nekobox/desktop``)
from the run's picture library: the window title and process of what she is
doing at that simulated moment, when she last touched the machine, and the
picture that is on her screen. No product file is edited; the functions are
replaced in the child process at run time (:func:`install`).

Child process only. Standard library at import.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Any

#: Idle seconds reported while she is at the machine: someone using a computer
#: touches it every few seconds.
ATTENDED_IDLE_SECONDS = 2.0
#: CPU load reported for an ordinary desktop, and while a game is in front.
DEFAULT_CPU_PERCENT = 12.0


class SimDesktop:
    """What is on the simulated user's machine right now."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.window_title: str | None = None
        self.process_name: str | None = None
        self.screenshot_path: str | None = None
        self.gpu_utilization: float | None = None
        self.cpu_percent: float = DEFAULT_CPU_PERCENT
        #: She is at the machine and using it. When False, idle time grows
        #: from :attr:`last_input_epoch`.
        self.attended = False
        #: Simulated wall time of her last key press or click.
        self.last_input_epoch = time.time()
        self.reads = 0

    def update(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Apply the fields the orchestrator sent; unknown ones are refused."""
        allowed = {
            "window_title", "process_name", "screenshot_path", "gpu_utilization", "cpu_percent", "attended",
        }
        unknown = sorted(set(fields) - allowed - {"touch"})
        if unknown:
            raise ValueError(f"unknown desktop fields: {unknown}")
        with self._lock:
            for key in allowed:
                if key in fields:
                    setattr(self, key, fields[key])
            if fields.get("touch"):
                self.last_input_epoch = time.time()
        return self.snapshot()

    def idle_seconds(self) -> float:
        with self._lock:
            since_input = max(0.0, time.time() - self.last_input_epoch)
            return min(since_input, ATTENDED_IDLE_SECONDS) if self.attended else since_input

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "window_title": self.window_title,
                "process_name": self.process_name,
                "screenshot_path": self.screenshot_path,
                "gpu_utilization": self.gpu_utilization,
                "cpu_percent": self.cpu_percent,
                "attended": self.attended,
                "last_input_epoch": self.last_input_epoch,
                "reads": self.reads,
            }

    # ------------------------------------------------- what the product is given

    def read_signals(self) -> tuple[float | None, float | None, str | None, str | None]:
        """Idle seconds, CPU percent, window title, process name: one poll of the activity collector."""
        idle = self.idle_seconds()
        with self._lock:
            self.reads += 1
            return idle, float(self.cpu_percent), self.window_title, self.process_name

    def active_window_title(self, include_raw: bool = False) -> Any:
        """The product's ``get_active_window_title``: same shapes, simulated title."""
        with self._lock:
            title = self.window_title
        if not title:
            return None
        sanitized = title[:30] + "..." if len(title) > 30 else title
        return {"sanitized": sanitized, "raw": title} if include_raw else sanitized

    def capture_screenshot(self, *args: Any, **kwargs: Any) -> Any:
        """The product's backend screen capture: the picture on her screen, or a failure."""
        with self._lock:
            path = self.screenshot_path
        if not path or not Path(path).is_file():
            raise RuntimeError("the simulated desktop shows no picture right now")
        from PIL import Image

        with Image.open(path) as image:
            image.load()
            return image.convert("RGB")


def replace_everywhere(original: Any, replacement: Any) -> list[str]:
    """Rebind every module-level name that is ``original`` to ``replacement``.

    A function imported with ``from module import name`` is a second binding
    in the importing module; replacing it only where it is defined would leave
    those untouched. Returns the bindings that were changed.
    """
    changed: list[str] = []
    for module_name, module in list(sys.modules.items()):
        namespace = getattr(module, "__dict__", None)
        if not isinstance(namespace, dict):
            continue
        for attribute, value in list(namespace.items()):
            if value is original:
                setattr(module, attribute, replacement)
                changed.append(f"{module_name}.{attribute}")
    return changed


def install(desktop: SimDesktop) -> list[str]:
    """Point the product's desktop probes at ``desktop``. Call after the servers are imported.

    Returns what was replaced. Raises when one of the probes is no longer
    where it was: a silent miss would let the real machine's state back in.
    """
    replaced: list[str] = []

    from main_logic.activity import system_signals

    collector_class = system_signals.SystemSignalCollector
    original_init = collector_class.__init__

    def init(self, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        # The simulated desktop is the user's own, on any platform.
        self._os_signals_available = True

    collector_class.__init__ = init
    collector_class._sync_read_all = lambda self: desktop.read_signals()
    collector_class._read_gpu_utilization = lambda self: desktop.gpu_utilization
    existing = getattr(system_signals, "_singleton", None)
    if existing is not None:
        existing._os_signals_available = True
    replaced.append("main_logic.activity.system_signals.SystemSignalCollector (idle, cpu, window, process, gpu)")

    from main_logic.activity import system_presence
    from utils import desktop_capture
    from utils.web_scraper import window_context

    def never_inactive(*, voice_session_active: bool = False) -> None:
        # The stack only runs while her machine is on and unlocked: the hours
        # it is off are the run's app-closed periods, when no stack exists.
        return None

    for label, original, replacement in (
        ("get_system_inactive_reason", system_presence.get_system_inactive_reason, never_inactive),
        ("get_active_window_title", window_context.get_active_window_title, desktop.active_window_title),
        ("capture_desktop_screenshot", desktop_capture.capture_desktop_screenshot, desktop.capture_screenshot),
    ):
        changed = replace_everywhere(original, replacement)
        if not changed:
            raise RuntimeError(f"{label} was not found in any imported module; the simulated desktop is not in place")
        replaced.extend(changed)
    return replaced


__all__ = ["ATTENDED_IDLE_SECONDS", "SimDesktop", "install", "replace_everywhere"]
