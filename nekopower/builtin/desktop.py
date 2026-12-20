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

"""The keyboard-and-mouse tools: one action on the desktop per call.

A task agent looks at a screenshot, names a point on it and an action, and
gets back a new screenshot taken after the action. There is no loop here and
no model call: the task agent's own loop decides every step.

Coordinates are those the keyboard-and-mouse loop this replaces used: both
axes run from 0 to 999 whatever the size of the screen, (0, 0) being the
top-left corner. ``ScaledInput`` turns them into screen pixels. A value
outside that range is refused rather than read as a pixel, since the picture
the model sees is smaller than the screen.

The screenshot code (the Electron bridge on Linux, then the native grab), the
coordinate projection, the clipboard typing of non-ASCII text and the
bookkeeping of held keys and buttons are taken over from
``brain/computer_use.py``, which this module replaces.

Everything that touches the desktop blocks, so ``Desktop.act`` is called in a
worker thread. One thread at a time: ``EXECUTION_LOCK``.
"""

from __future__ import annotations

import base64
import logging
import platform
import sys
import threading
import time
from dataclasses import dataclass
from io import BytesIO
from typing import Any

logger = logging.getLogger(__name__)

COORDINATE_MAX = 999
# Screenshots are bounded to this height before they are handed to a model,
# as the loop this replaces did: small interface text must stay readable.
SCREENSHOT_HEIGHT = 1080
# Byte ceiling of one screenshot. Three screenshots stay in a task agent's
# context, of all the built-in tools together (``TASK_AGENT_SCREENSHOTS_KEPT``),
# and the request must stay well under what providers take: the loop this
# replaces kept to about half a megabyte.
SCREENSHOT_MAX_BYTES = 200 * 1024
# How long letting go of held keys waits for a call that still has the
# keyboard and the mouse.
RELEASE_WAIT_SECONDS = 5.0
# How long after the paste keys the clipboard is left alone.
PASTE_SETTLE_SECONDS = 0.3
# How long after an action the screenshot of its result is taken.
SETTLE_SECONDS = 0.6
WAIT_DEFAULT_SECONDS = 1.0
WAIT_MAX_SECONDS = 30.0
HOLD_MAX_SECONDS = 10.0
SCROLL_DEFAULT_NOTCHES = 3
SCROLL_MAX_NOTCHES = 50
TYPE_MAX_CHARACTERS = 4000

ACTIONS: tuple[str, ...] = ("screenshot", "ui_tree", "click", "move", "drag", "scroll", "type", "key", "wait")
BUTTONS: tuple[str, ...] = ("left", "right", "middle")
DIRECTIONS: tuple[str, ...] = ("up", "down", "left", "right")

# One thread drives the desktop at a time, whoever asked for it.
EXECUTION_LOCK = threading.Lock()

_KEY_ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "cmd": "command",
    "meta": "win",
    "super": "win",
    "windows": "win",
    "option": "alt",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "spacebar": "space",
}


class DesktopActionError(Exception):
    """An action that cannot be carried out as asked; the text is for the model."""


class DesktopStopped(Exception):
    """The call was stopped while it was working."""


# ---------------------------------------------------------------------------
# pyautogui, loaded on first use
# ---------------------------------------------------------------------------

_pyautogui: Any = None
_import_error: Exception | None = None
_dpi_awareness_set = False


def _set_dpi_awareness() -> None:
    """Make this process see real pixels on Windows, before pyautogui is imported.

    pyautogui only asks for the older, system-wide awareness; with it a
    screenshot and a click disagree on a display scaled differently from the
    main one.
    """
    global _dpi_awareness_set
    if _dpi_awareness_set:
        return
    _dpi_awareness_set = True
    if platform.system().lower() != "windows":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:  # noqa: BLE001 - older Windows, or already set
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001 - coordinates may be off on scaled displays; input still works
        logger.debug("setting the DPI awareness failed", exc_info=True)


def load_pyautogui() -> Any:
    """Return pyautogui, importing it on first use; None when it cannot be imported.

    Importing is tried again on every call until it works, so a Linux display
    that is authorized later is picked up.
    """
    global _pyautogui, _import_error
    if _pyautogui is not None:
        return _pyautogui
    _set_dpi_awareness()
    try:
        import pyautogui as loaded
    except Exception as exc:  # noqa: BLE001 - reported through pyautogui_unavailable_reason
        _import_error = exc
        return None
    _pyautogui = loaded
    _import_error = None
    return _pyautogui


def pyautogui_unavailable_reason() -> str:
    """Return the stable reason code for pyautogui not being importable."""
    from utils.pyautogui_diagnostics import classify_pyautogui_import_error

    return classify_pyautogui_import_error(_import_error, platform_name=platform.system())


# ---------------------------------------------------------------------------
# Screenshots
# ---------------------------------------------------------------------------

_bridge_backoff_until = 0.0
_BRIDGE_BACKOFF_SECONDS = 20.0


def _post_capture_bridge(cancel_event: threading.Event | None) -> Any:
    """Ask the Electron shell for a screenshot, giving up at once when the call is stopped."""
    import httpx2 as httpx

    from config import MAIN_SERVER_PORT

    active_client: list[httpx.Client] = []
    client_lock = threading.Lock()

    def post() -> httpx.Response:
        from utils.internal_http_client import internal_service_event_hooks

        timeout = httpx.Timeout(28.0, connect=1.0)
        with httpx.Client(
            timeout=timeout,
            proxy=None,
            trust_env=False,
            event_hooks=internal_service_event_hooks(sync=True),
        ) as client:
            with client_lock:
                active_client.append(client)
            try:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("stopped")
                return client.post(f"http://127.0.0.1:{MAIN_SERVER_PORT}/api/capture/computer-use")
            finally:
                with client_lock:
                    active_client.clear()

    if cancel_event is None:
        return post()
    if cancel_event.is_set():
        raise InterruptedError("stopped")

    result: dict[str, Any] = {}
    finished = threading.Event()

    def run_post() -> None:
        try:
            result["response"] = post()
        except Exception as exc:  # noqa: BLE001 - handed to the waiting thread
            result["error"] = exc
        finally:
            finished.set()

    # The read timeout of the request is an idle timeout, so a stalled bridge
    # must not keep a stopped call waiting until the request is over.
    threading.Thread(target=run_post, daemon=True).start()
    while not finished.wait(0.05):
        if cancel_event.is_set():
            with client_lock:
                client = active_client[0] if active_client else None
            if client is not None:
                client.close()
            raise InterruptedError("stopped")
    if cancel_event.is_set():
        raise InterruptedError("stopped")
    if "error" in result:
        raise result["error"]
    return result["response"]


def capture_frame(cancel_event: threading.Event | None = None) -> Any:
    """Return the desktop as a PIL image: the Electron bridge where there is one, else the native grab."""
    import httpx2 as httpx
    from PIL import Image

    from utils.desktop_capture import DesktopCaptureError, capture_desktop_screenshot

    global _bridge_backoff_until
    bridge_error = None
    if platform.system().lower() == "linux" and time.monotonic() >= _bridge_backoff_until:
        try:
            response = _post_capture_bridge(cancel_event)
            _bridge_backoff_until = 0.0
            if response.status_code == 504:
                # The bridge gives up (25 s) before this client does (28 s),
                # so a stalled renderer normally shows up here.
                _bridge_backoff_until = time.monotonic() + _BRIDGE_BACKOFF_SECONDS
            payload = response.json()
            if response.status_code != 200:
                reason = payload.get("error") if isinstance(payload, dict) else None
                raise DesktopCaptureError(f"renderer capture unavailable: {reason or response.status_code}")
            data_url = payload.get("image") if isinstance(payload, dict) else None
            if (
                not isinstance(data_url, str)
                or not data_url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,"))
                or len(data_url) > 10 * 1024 * 1024
            ):
                raise DesktopCaptureError("renderer returned an invalid image payload")
            image_bytes = base64.b64decode(data_url.split(",", 1)[1], validate=True)
            with Image.open(BytesIO(image_bytes)) as image:
                image.load()
                if image.width < 1 or image.height < 1:
                    raise DesktopCaptureError("renderer returned an empty image")
                return image.copy()
        except InterruptedError:
            raise
        except (httpx.HTTPError, ValueError, OSError, DesktopCaptureError) as exc:
            bridge_error = exc
            if isinstance(exc, httpx.TimeoutException):
                _bridge_backoff_until = time.monotonic() + _BRIDGE_BACKOFF_SECONDS
            logger.info("desktop capture through the shell unavailable (%s); trying the native grab", type(exc).__name__)

    try:
        return capture_desktop_screenshot()
    except Exception as exc:
        if bridge_error is not None:
            raise DesktopCaptureError(f"the shell's capture and the native screenshot both failed: {bridge_error}; {exc}") from exc
        raise


def fit_jpeg(jpeg_bytes: bytes, target_bytes: int) -> bytes:
    """Return the JPEG re-encoded to at most ``target_bytes`` where that can be done: quality first, then size."""
    from PIL import Image

    if len(jpeg_bytes) <= target_bytes:
        return jpeg_bytes
    try:
        image = Image.open(BytesIO(jpeg_bytes)).convert("RGB")
    except Exception:  # noqa: BLE001 - sent as it is
        return jpeg_bytes
    for quality in (68, 60, 52, 44, 36, 30, 26):
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
        if buffer.tell() <= target_bytes:
            return buffer.getvalue()
    width, height = image.size
    smallest = jpeg_bytes
    for scale in (0.9, 0.8, 0.72, 0.64, 0.56):
        resized = image.resize((max(320, int(width * scale)), max(180, int(height * scale))), Image.Resampling.LANCZOS)
        for quality in (54, 46, 38, 32, 26):
            buffer = BytesIO()
            resized.save(buffer, format="JPEG", quality=quality, optimize=True)
            smallest = buffer.getvalue()
            if len(smallest) <= target_bytes:
                return smallest
    return smallest


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------

_MOUSEEVENTF_HWHEEL = 0x01000


def turn_wheel_sideways_on_windows(amount: int) -> None:
    """Turn the horizontal wheel on Windows; a positive amount is to the right, 120 is one notch.

    pyautogui cannot be asked for it: its ``hscroll`` turns the vertical
    wheel there (``_pyautogui_win._hscroll`` calls ``_scroll``).
    """
    import ctypes

    ctypes.windll.user32.mouse_event(_MOUSEEVENTF_HWHEEL, 0, 0, amount, 0)


class ScaledInput:
    """Sends input through pyautogui at coordinates given on the 0 to 999 scale.

    Keeps track of the keys and buttons it holds down, so they can be let go
    when a call is stopped half way.
    """

    _FAILSAFE_EDGE_PX = 4

    def __init__(
        self,
        backend: Any = None,
        screen_w: int = 1920,
        screen_h: int = 1080,
        cancel_event: threading.Event | None = None,
        held_keys: list[str] | None = None,
        held_buttons: list[str] | None = None,
    ) -> None:
        self._backend = backend if backend is not None else load_pyautogui()
        self._held_keys = held_keys if held_keys is not None else []
        self._held_buttons = held_buttons if held_buttons is not None else []
        self._w = screen_w
        self._h = screen_h
        self._cancel_event = cancel_event
        # What the clipboard held before text was typed through it, and that
        # text: put back by ``restore_clipboard``.
        self._clipboard_before: tuple[str, str] | None = None

    def ensure_not_stopped(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            raise InterruptedError("stopped")

    def settle_for(self, seconds: float) -> None:
        """Wait, or stop waiting and raise as soon as the call is stopped."""
        if self._cancel_event is None:
            time.sleep(seconds)
            return
        if self._cancel_event.wait(timeout=seconds):
            raise InterruptedError("stopped")

    def _clamp_px(self, px: int, py: int) -> tuple[int, int]:
        max_x = max(0, self._w - 1)
        max_y = max(0, self._h - 1)
        px = max(0, min(int(px), max_x))
        py = max(0, min(int(py), max_y))
        if self._w > self._FAILSAFE_EDGE_PX * 2:
            px = max(self._FAILSAFE_EDGE_PX, min(px, max_x - self._FAILSAFE_EDGE_PX))
        if self._h > self._FAILSAFE_EDGE_PX * 2:
            py = max(self._FAILSAFE_EDGE_PX, min(py, max_y - self._FAILSAFE_EDGE_PX))
        return px, py

    def to_pixels(self, x: float, y: float) -> tuple[int, int]:
        """Return the screen pixel of a point on the 0 to 999 scale.

        Kept a few pixels off the edges: pyautogui stops everything when the
        pointer reaches a corner, which is for the user to do, not for us.
        """
        max_x = max(0, self._w - 1)
        max_y = max(0, self._h - 1)
        px = int(round(float(x) * max_x / COORDINATE_MAX))
        py = int(round(float(y) * max_y / COORDINATE_MAX))
        return self._clamp_px(px, py)

    def _glide_to(self, px: int, py: int, duration: float = 0.3, *, strict: bool = False) -> None:
        """Move the pointer there along an eased path, so the user can follow it."""
        try:
            tween = getattr(self._backend, "easeOutQuad", None)
            self._backend.moveTo(px, py, duration=duration, _pause=False, **({"tween": tween} if tween else {}))
        except Exception:  # noqa: BLE001 - the plain move is tried next
            try:
                self._backend.moveTo(px, py, _pause=False)
            except Exception as exc:  # noqa: BLE001 - strict callers refuse acting on wrong target
                if strict:
                    raise DesktopActionError(
                        "Could not move the pointer to the target control before performing the action."
                    ) from exc
                logger.debug("moving the pointer failed", exc_info=True)

    def click_px(self, px: int, py: int, *, button: str = "left", clicks: int = 1) -> tuple[int, int]:
        self.ensure_not_stopped()
        cx, cy = self._clamp_px(px, py)
        self._glide_to(cx, cy)
        self.ensure_not_stopped()
        self._backend.click(cx, cy, clicks=clicks, interval=0.08 if clicks > 1 else 0.0, button=button)
        return cx, cy

    def click(self, x: float, y: float, *, button: str = "left", clicks: int = 1) -> tuple[int, int]:
        px, py = self.to_pixels(x, y)
        return self.click_px(px, py, button=button, clicks=clicks)

    def move_px(self, px: int, py: int) -> tuple[int, int]:
        self.ensure_not_stopped()
        cx, cy = self._clamp_px(px, py)
        self._glide_to(cx, cy)
        return cx, cy

    def move(self, x: float, y: float) -> tuple[int, int]:
        px, py = self.to_pixels(x, y)
        return self.move_px(px, py)

    def drag_px(self, sx: int, sy: int, ex: int, ey: int, *, button: str = "left") -> tuple[int, int, int, int]:
        self.ensure_not_stopped()
        sx, sy = self._clamp_px(sx, sy)
        ex, ey = self._clamp_px(ex, ey)
        self._glide_to(sx, sy)
        self.ensure_not_stopped()
        self._backend.mouseDown(sx, sy, button=button)
        if button not in self._held_buttons:
            self._held_buttons.append(button)
        try:
            self.settle_for(0.1)
            self._backend.moveTo(ex, ey, duration=0.5)
            self.settle_for(0.1)
        except BaseException:
            # Stopped on the way: let go where the pointer is. Let go at the
            # end point, the drag would be carried out after all.
            self._backend.mouseUp(button=button)
            if button in self._held_buttons:
                self._held_buttons.remove(button)
            raise
        self._backend.mouseUp(ex, ey, button=button)
        if button in self._held_buttons:
            self._held_buttons.remove(button)
        return sx, sy, ex, ey

    def drag(self, x: float, y: float, to_x: float, to_y: float, *, button: str = "left") -> tuple[int, int, int, int]:
        sx, sy = self.to_pixels(x, y)
        ex, ey = self.to_pixels(to_x, to_y)
        return self.drag_px(sx, sy, ex, ey, button=button)

    def scroll_px(
        self, direction: str, notches: int, px: int | None = None, py: int | None = None, *, strict: bool = False
    ) -> None:
        self.ensure_not_stopped()
        if px is not None and py is not None:
            cx, cy = self._clamp_px(px, py)
            self._glide_to(cx, cy, duration=0.15, strict=strict)
        # pyautogui hands the number to Windows as it is, and there one notch
        # of the wheel is 120; elsewhere the number is the notches.
        windows = platform.system().lower() == "windows"
        amount = notches * (120 if windows else 1)
        if direction in ("up", "down"):
            self._backend.scroll(amount if direction == "up" else -amount)
        elif windows:
            # pyautogui's ``hscroll`` turns the vertical wheel on Windows.
            turn_wheel_sideways_on_windows(amount if direction == "right" else -amount)
        else:
            self._backend.hscroll(amount if direction == "right" else -amount)

    def scroll(self, direction: str, notches: int, x: float | None = None, y: float | None = None) -> None:
        if x is not None and y is not None:
            px, py = self.to_pixels(x, y)
            self.scroll_px(direction, notches, px, py)
            return
        self.scroll_px(direction, notches)

    def _paste(self, text: str) -> None:
        import pyperclip

        # What the user had on the clipboard is put back at the end of the
        # action (``restore_clipboard``), as far as it was text (a picture or
        # a file there cannot be read this way).
        try:
            before = pyperclip.paste()
        except Exception:  # noqa: BLE001 - then there is nothing to put back
            before = None
        pyperclip.copy(text)
        if isinstance(before, str) and self._clipboard_before is None:
            self._clipboard_before = (before, text)
        self._backend.hotkey("command" if platform.system() == "Darwin" else "ctrl", "v")

    def restore_clipboard(self, waited: float = 0.0) -> None:
        """Put back what the clipboard held before text was typed through it; never raises.

        ``waited`` is how long the action has waited since. An application
        reads the clipboard when it gets round to the keys: put back sooner,
        it would paste what was there before, which may be something of the
        user's that was never meant for that window. So this comes at the end
        of the action, after the wait for its result, and waits itself where
        that wait was cut short. Not when the clipboard holds something else
        by now: the user has copied that since.
        """
        pending, self._clipboard_before = self._clipboard_before, None
        if pending is None:
            return
        before, typed = pending
        try:
            import pyperclip

            if waited < PASTE_SETTLE_SECONDS:
                time.sleep(PASTE_SETTLE_SECONDS - waited)
            if pyperclip.paste() == typed:
                pyperclip.copy(before)
        except Exception:  # noqa: BLE001 - the text was typed; the clipboard keeps it
            logger.debug("putting the clipboard back failed", exc_info=True)

    def write(self, text: str) -> None:
        """Type text where the keyboard focus is; text beyond ASCII goes through the clipboard."""
        self.ensure_not_stopped()
        if any(ord(char) > 127 for char in text):
            try:
                self._paste(text)
                return
            except Exception:  # noqa: BLE001 - typed key by key instead
                logger.debug("typing through the clipboard failed", exc_info=True)
        self._backend.write(text)

    def press(self, keys: list[str], hold_seconds: float = 0.0) -> None:
        """Press a key or a combination; with ``hold_seconds`` keep it down that long."""
        self.ensure_not_stopped()
        if hold_seconds <= 0:
            if len(keys) == 1:
                self._backend.press(keys[0])
            else:
                self._backend.hotkey(*keys)
            return
        down: list[str] = []
        try:
            for key in keys:
                self._backend.keyDown(key)
                self._held_keys.append(key)
                down.append(key)
            self.settle_for(hold_seconds)
        finally:
            for key in reversed(down):
                try:
                    self._backend.keyUp(key)
                except Exception:  # noqa: BLE001 - left in the held list for release_held
                    continue
                while key in self._held_keys:
                    self._held_keys.remove(key)

    def release_held(self) -> bool:
        """Let go of every key and button still held; return whether none is left.

        pyautogui's fail-safe (the pointer in a corner) stops actions, but it
        must not stop held input from being released.
        """
        failsafe = getattr(self._backend, "FAILSAFE", None)
        try:
            if failsafe is not None:
                self._backend.FAILSAFE = False
            for key in list(self._held_keys):
                try:
                    self._backend.keyUp(key, _pause=False)
                except Exception:  # noqa: BLE001 - kept for the next try
                    continue
                while key in self._held_keys:
                    self._held_keys.remove(key)
            for button in list(self._held_buttons):
                try:
                    self._backend.mouseUp(button=button, _pause=False)
                except Exception:  # noqa: BLE001 - kept for the next try
                    continue
                while button in self._held_buttons:
                    self._held_buttons.remove(button)
        finally:
            if failsafe is not None:
                self._backend.FAILSAFE = failsafe
        return not self._held_keys and not self._held_buttons


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DesktopResult:
    """What one action came back with."""

    text: str
    # The screenshot taken after the action, JPEG bytes.
    screenshot: bytes | None = None
    mime_type: str = "image/jpeg"


def _coordinate(arguments: dict[str, Any], name: str, *, required: bool = True) -> int | None:
    value = arguments.get(name)
    if value is None:
        if required:
            raise DesktopActionError(f"{name} is required for this action")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DesktopActionError(f"{name} must be an integer from 0 to {COORDINATE_MAX}")
    if value != int(value) or not 0 <= value <= COORDINATE_MAX:
        raise DesktopActionError(
            f"{name}={value} is not a coordinate: both axes run from 0 to {COORDINATE_MAX} whatever the size "
            "of the screen ((0, 0) top-left, (999, 999) bottom-right). Do not use pixels of the screenshot."
        )
    return int(value)


def _number(arguments: dict[str, Any], name: str, default: float, low: float, high: float) -> float:
    value = arguments.get(name)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DesktopActionError(f"{name} must be a number")
    return max(low, min(float(value), high))


def _parse_region(arguments: dict[str, Any]) -> tuple[int, int, int, int] | None:
    """Validate optional ``region`` [x1, y1, x2, y2] in 0 to 999 full-screen coordinates."""
    raw = arguments.get("region")
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        raise DesktopActionError(
            f"region must be [x1, y1, x2, y2] with integers from 0 to {COORDINATE_MAX}"
        )
    coords: list[int] = []
    for item in raw:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or item != int(item):
            raise DesktopActionError(
                f"region must be [x1, y1, x2, y2] with integers from 0 to {COORDINATE_MAX}"
            )
        val = int(item)
        if not 0 <= val <= COORDINATE_MAX:
            raise DesktopActionError(
                f"region values must be between 0 and {COORDINATE_MAX} on both axes, not pixels"
            )
        coords.append(val)
    x1, y1, x2, y2 = coords
    if x1 >= x2 or y1 >= y2:
        raise DesktopActionError(
            f"region must satisfy 0 <= x1 < x2 <= {COORDINATE_MAX} and 0 <= y1 < y2 <= {COORDINATE_MAX}"
        )
    return (x1, y1, x2, y2)


def _crop_frame_region(frame: Any, region: tuple[int, int, int, int]) -> Any:
    """Crop a native-resolution PIL frame to ``region`` (0..999 full-screen coordinates)."""
    width, height = frame.size
    if width < 1 or height < 1:
        return frame
    x1, y1, x2, y2 = region
    scale = COORDINATE_MAX + 1
    left = max(0, min(width - 1, int(round(x1 * width / scale))))
    top = max(0, min(height - 1, int(round(y1 * height / scale))))
    right = max(left + 1, min(width, int(round((x2 + 1) * width / scale))))
    bottom = max(top + 1, min(height, int(round((y2 + 1) * height / scale))))
    return frame.crop((left, top, right, bottom))


def parse_keys(raw: Any, known: Any = None) -> list[str]:
    """Return the pyautogui names of a key or of a combination joined with ``+``.

    ``known`` is the set of names the backend accepts; a name outside it is
    refused, since pyautogui silently ignores keys it does not know.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise DesktopActionError("keys is required for this action, for example enter or ctrl+c")
    text = raw.strip()
    parts: list[str] = []
    # "+" joins; a "+" that is itself the key comes last ("ctrl++") or stands alone.
    while text:
        if text == "+":
            parts.append("+")
            break
        head, separator, rest = text.partition("+")
        parts.append(head.strip())
        if separator and not rest:
            raise DesktopActionError(f"keys {raw!r} ends with a + that joins nothing")
        text = rest
    names = []
    for part in parts:
        name = part if len(part) == 1 else part.lower()
        name = _KEY_ALIASES.get(name, name)
        if not name:
            raise DesktopActionError(f"keys {raw!r} has an empty part")
        if known is not None and name not in known:
            if name.lower() not in known:
                raise DesktopActionError(
                    f"{part!r} is not a key name. Use names such as enter, tab, esc, space, backspace, delete, "
                    "up, down, left, right, home, end, pageup, pagedown, f1 to f12, ctrl, alt, shift, win, "
                    "or a single character."
                )
            name = name.lower()
        names.append(name)
    return names


def default_ui_tree() -> Any:
    """Return a Windows UI Automation tree manager when supported, or None elsewhere."""
    if platform.system().lower() != "windows":
        return None
    from nekopower.builtin.uia import DesktopUiTree

    tree = DesktopUiTree()
    return tree if tree.is_supported() else None


def _uid_arg(arguments: dict[str, Any], name: str = "uid") -> str | None:
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DesktopActionError(f"{name} must be a non-empty control uid from ui_tree")
    return value.strip()


def _describe_control(control: Any) -> str:
    label = f'{control.role} "{control.name}"' if control.name else control.role
    return f"control uid={control.uid} ({label})"


# Foreground window guard: block desktop input into N.E.K.O.'s own permission
# dialogs, OS credential/UAC/lock prompts, or password managers. Normal apps
# remain unrestricted.
_PROTECTED_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "lockapp.exe",
        "consent.exe",
        "credentialuibroker.exe",
        "logonui.exe",
        "1password.exe",
        "bitwarden.exe",
        "keepass.exe",
        "keepassxc.exe",
        "dashlane.exe",
        "lastpass.exe",
        "enpass.exe",
        "nordpass.exe",
    }
)
_HARD_PROTECTED_DIALOG_TITLE_SUBSTRINGS: tuple[str, ...] = (
    "windows security",
    "user account control",
    "n.e.k.o. permission",
    "nekopower permission",
    "permission approval",
    "权限确认",
    "权限审批",
)
# Actual N.E.K.O. approval-card and credential surfaces (templates/agenthud.html,
# templates/chat.html, templates/index.html across all 8 locales, cookies_login.html,
# and api_key_settings.html). Direct clicks/typing into these surfaces are blocked,
# while switching focus AWAY from a foreground N.E.K.O. window (clicking a verified
# safe target window or pressing Alt+Tab) remains allowed.
_NEKO_SELF_WINDOW_TITLE_SUBSTRINGS: tuple[str, ...] = (
    "n.e.k.o. agent hud",
    "n.e.k.o. chat",
    "project n.e.k.o.",
    "proyecto n.e.k.o.",
    "projeto n.e.k.o.",
    "프로젝트 n.e.k.o.",
    "n.e.k.o credential management",
    "n.e.k.o 凭证管理中心",
    "n.e.k.o 憑證管理中心",
    "n.e.k.o 認証情報管理センター",
    "n.e.k.o 자격 증명 관리 센터",
    "api key settings - project lanlan",
    "api key 设置 - project lanlan",
    "api key 設置 - project lanlan",
)
_PROTECTED_DIALOG_TITLE_SUBSTRINGS: tuple[str, ...] = (
    *_HARD_PROTECTED_DIALOG_TITLE_SUBSTRINGS,
    *_NEKO_SELF_WINDOW_TITLE_SUBSTRINGS,
)
_FOCUS_SWITCH_CHORDS: frozenset[tuple[str, ...]] = frozenset(
    {
        ("alt", "tab"),
        ("alt", "shift", "tab"),
    }
)
_PASSWORD_MANAGER_TITLE_SUBSTRINGS: tuple[str, ...] = (
    "1password",
    "bitwarden",
    "keepass",
    "dashlane",
    "lastpass",
)
# Processes that may host web/extension password-manager popups where title
# markers still identify a vault UI (unlike editors opening a file named keepass.md).
_BROWSER_OR_HOST_PROCESS_NAMES: frozenset[str] = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "arc.exe",
        "applicationframehost.exe",
    }
)


def _window_info_from_hwnd(hwnd: int) -> tuple[str, str] | None:
    """Return ``(process_name, window_title)`` for a Windows HWND, else None."""
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import ctypes
        import ctypes.wintypes

        user32 = ctypes.windll.user32
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        pid = ctypes.wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc_name = ""
        if pid.value:
            try:
                import psutil

                proc_name = psutil.Process(pid.value).name() or ""
            except Exception:  # noqa: BLE001 - best-effort process lookup
                proc_name = ""
        if not proc_name and not title:
            return None
        return proc_name, title
    except Exception:  # noqa: BLE001 - never break desktop input if OS query fails
        return None


def _active_window_info() -> tuple[str, str] | None:
    """Return ``(process_name, window_title)`` of the foreground window on Windows, else None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes

        hwnd = int(ctypes.windll.user32.GetForegroundWindow())
        return _window_info_from_hwnd(hwnd)
    except Exception:  # noqa: BLE001 - never break desktop input if OS query fails
        return None


def _window_at_point_info(x_px: int, y_px: int) -> tuple[str, str] | None:
    """Return ``(process_name, window_title)`` of the top-level window owning ``(x_px, y_px)``."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        import ctypes.wintypes

        user32 = ctypes.windll.user32
        point = ctypes.wintypes.POINT(int(x_px), int(y_px))
        hwnd = int(user32.WindowFromPoint(point))
        if not hwnd:
            return None
        ga_root = 2
        root = int(user32.GetAncestor(hwnd, ga_root)) or hwnd
        return _window_info_from_hwnd(root)
    except Exception:  # noqa: BLE001 - never break desktop input if OS query fails
        return None


def _is_neko_self_window(info: tuple[str, str] | None) -> bool:
    """Whether ``info`` identifies an ordinary N.E.K.O. UI window (not a hard modal/vault)."""
    if info is None:
        return False
    proc_name, title = info
    proc_lower = (proc_name or "").strip().lower()
    if proc_lower in _PROTECTED_PROCESS_NAMES:
        return False
    title_lower = (title or "").strip().lower()
    if not title_lower:
        return False
    if any(marker in title_lower for marker in _HARD_PROTECTED_DIALOG_TITLE_SUBSTRINGS):
        return False
    if (not proc_lower or proc_lower in _BROWSER_OR_HOST_PROCESS_NAMES) and any(
        marker in title_lower for marker in _PASSWORD_MANAGER_TITLE_SUBSTRINGS
    ):
        return False
    return any(marker in title_lower for marker in _NEKO_SELF_WINDOW_TITLE_SUBSTRINGS)


def _protected_window_reason(info: tuple[str, str] | None) -> str | None:
    """Return a human-readable refusal reason if ``info`` identifies a protected window."""
    if info is None:
        return None
    proc_name, title = info
    proc_lower = (proc_name or "").strip().lower()
    if proc_lower in _PROTECTED_PROCESS_NAMES:
        return f"protected window ({proc_name})"
    title_lower = (title or "").strip().lower()
    if title_lower:
        for marker in _PROTECTED_DIALOG_TITLE_SUBSTRINGS:
            if marker in title_lower:
                return f"protected window ({title.strip()})"
        if not proc_lower or proc_lower in _BROWSER_OR_HOST_PROCESS_NAMES:
            for marker in _PASSWORD_MANAGER_TITLE_SUBSTRINGS:
                if marker in title_lower:
                    return f"protected window ({title.strip()})"
    return None


class Desktop:
    """Carries out single actions on the desktop. Blocking: call ``act`` in a worker thread."""

    def __init__(
        self,
        *,
        backend: Any = None,
        capture: Any = None,
        settle_seconds: float = SETTLE_SECONDS,
        uia: Any = None,
        active_window_fn: Any = None,
        window_at_point_fn: Any = None,
    ) -> None:
        self._backend = backend
        self._capture = capture if capture is not None else capture_frame
        self._settle_seconds = settle_seconds
        self._uia = uia
        self._lazy_uia: Any = None
        if active_window_fn is not None:
            self._active_window_fn = active_window_fn
        elif backend is None:
            self._active_window_fn = _active_window_info
        else:
            self._active_window_fn = lambda: None
        if window_at_point_fn is not None:
            self._window_at_point_fn = window_at_point_fn
        elif backend is None:
            self._window_at_point_fn = _window_at_point_info
        else:
            self._window_at_point_fn = lambda _x, _y: None
        # Shared by every call, so what one call left held the next can let go.
        self._held_keys: list[str] = []
        self._held_buttons: list[str] = []

    def _ui_tree(self) -> Any:
        if self._uia is not None:
            return self._uia
        if self._lazy_uia is None:
            self._lazy_uia = default_ui_tree()
        return self._lazy_uia

    def _invalidate_ui_tree(self) -> None:
        tree = self._uia if self._uia is not None else self._lazy_uia
        if tree is not None and hasattr(tree, "invalidate"):
            tree.invalidate()

    def _resolve_uid(self, uid: str, gui: ScaledInput) -> Any:
        from nekopower.builtin.uia import UiaUnavailableError

        tree = self._ui_tree()
        if tree is None or not tree.is_supported():
            raise DesktopActionError(
                "UI Automation control uids are only available on Windows; use 0 to 999 coordinates from a screenshot."
            )
        try:
            return tree.resolve(uid, screen_w=gui._w, screen_h=gui._h)
        except UiaUnavailableError as exc:
            raise DesktopActionError(str(exc)) from exc

    def _resolve_uid_px(self, uid: str, gui: ScaledInput) -> tuple[Any, int, int]:
        """Resolve ``uid``, compute the safe clamped pixel, and verify it stays inside the unoccluded control."""
        ctrl = self._resolve_uid(uid, gui)
        cx, cy = gui._clamp_px(ctrl.center_px[0], ctrl.center_px[1])
        left, top, right, bottom = ctrl.rect
        if not (left <= cx < right and top <= cy < bottom):
            raise DesktopActionError(
                f"Control {_describe_control(ctrl)} is too close to the screen edge for safe pointer targeting. "
                "Move the window or use screenshot coordinates."
            )
        tree = self._ui_tree()
        if tree is not None and hasattr(tree, "verify_point") and not tree.verify_point(ctrl, cx, cy):
            raise DesktopActionError(
                f"Control {_describe_control(ctrl)} is covered by another window or overlay at ({cx}, {cy}). "
                "Bring the target window to the front and refresh ui_tree."
            )
        return ctrl, cx, cy

    def _best_effort_ui_snippet(self, gui: ScaledInput, cancel_event: threading.Event | None) -> str:
        """Capture a compact UI tree snippet when UIA is available; never raises except on stop."""
        tree = self._ui_tree()
        if tree is None or not tree.is_supported():
            return ""
        try:
            from config.nekopower_settings import DESKTOP_SCREENSHOT_UI_TREE_MAX_TOKENS

            _snap, rendered = tree.snapshot(
                gui._w,
                gui._h,
                max_tokens=DESKTOP_SCREENSHOT_UI_TREE_MAX_TOKENS,
                cancel_event=cancel_event,
                explicit=False,
            )
            return rendered
        except InterruptedError:
            raise
        except Exception:  # noqa: BLE001 - UIA failure must never fail screenshots or actions
            logger.debug("capturing best-effort desktop UI tree failed", exc_info=True)
            return ""

    def backend(self) -> Any:
        return self._backend if self._backend is not None else load_pyautogui()

    def available(self) -> tuple[bool, str]:
        """Return whether input can be sent, and if not, the reason code."""
        if self.backend() is None:
            return False, pyautogui_unavailable_reason()
        return True, ""

    def _input(self, cancel_event: threading.Event | None) -> ScaledInput:
        backend = self.backend()
        if backend is None:
            raise DesktopActionError(f"the keyboard and the mouse cannot be used here ({pyautogui_unavailable_reason()})")
        width, height = backend.size()
        return ScaledInput(
            backend,
            int(width),
            int(height),
            cancel_event=cancel_event,
            held_keys=self._held_keys,
            held_buttons=self._held_buttons,
        )

    def release_held(self) -> bool:
        """Let go of what an earlier call left held; True when nothing is left.

        Not while a call has the keyboard and the mouse: it would let go of
        a key that call is holding down, and both would switch pyautogui's
        fail-safe off and on again, which can leave it off for good (the
        pointer in a corner is the one brake the user has). It waits a
        moment for the call; if the call is still at it, False comes back
        and what is held is let go of by that call, or by the next.
        """
        if not EXECUTION_LOCK.acquire(timeout=RELEASE_WAIT_SECONDS):
            return False
        try:
            self._invalidate_ui_tree()
            return self._release_held()
        finally:
            EXECUTION_LOCK.release()

    def _release_held(self) -> bool:
        """As ``release_held``, for the thread that has ``EXECUTION_LOCK``."""
        if not self._held_keys and not self._held_buttons:
            return True
        backend = self.backend()
        if backend is None:
            return False
        return ScaledInput(backend, held_keys=self._held_keys, held_buttons=self._held_buttons).release_held()

    def screenshot(
        self,
        cancel_event: threading.Event | None = None,
        *,
        region: tuple[int, int, int, int] | None = None,
    ) -> tuple[bytes, tuple[int, int]]:
        """Return the screen (or cropped high-res region) as JPEG bytes within size limits, and its size."""
        from PIL import Image

        from utils.screenshot_utils import compress_screenshot

        frame = self._capture(cancel_event)
        if region is not None:
            frame = _crop_frame_region(frame, region)
        encoded = fit_jpeg(compress_screenshot(frame, target_h=SCREENSHOT_HEIGHT), SCREENSHOT_MAX_BYTES)
        with Image.open(BytesIO(encoded)) as image:
            size = image.size
        return encoded, size

    def _act_ui_tree(self, gui: ScaledInput, arguments: dict[str, Any], cancel_event: threading.Event | None) -> DesktopResult:
        from nekopower.builtin.uia import UiaUnavailableError

        tree = self._ui_tree()
        if tree is None or not tree.is_supported():
            raise DesktopActionError(
                "UI Automation control trees are only available on Windows; use action screenshot with 0 to 999 coordinates."
            )
        window = arguments.get("window")
        if window is not None and (not isinstance(window, str) or not window.strip()):
            raise DesktopActionError("window must be a non-empty window title substring")
        offset_raw = arguments.get("offset")
        if offset_raw is None:
            offset = 0
        elif isinstance(offset_raw, bool) or not isinstance(offset_raw, int) or offset_raw < 0:
            raise DesktopActionError("offset must be a non-negative integer")
        else:
            offset = offset_raw
        include_screenshot = arguments.get("include_screenshot") is True
        try:
            _snap, rendered = tree.snapshot(
                gui._w,
                gui._h,
                window=window.strip() if isinstance(window, str) else None,
                offset=offset,
                cancel_event=cancel_event,
            )
        except UiaUnavailableError as exc:
            raise DesktopActionError(str(exc)) from exc
        if not include_screenshot:
            return DesktopResult(text=rendered, screenshot=None)
        encoded, (width, height) = self.screenshot(cancel_event)
        return DesktopResult(
            text=(
                f"{rendered}\nScreenshot: {width}x{height} px. Coordinates are 0 to {COORDINATE_MAX} "
                "on both axes, not pixels."
            ),
            screenshot=encoded,
        )

    def act(self, action: str, arguments: dict[str, Any], cancel_event: threading.Event | None = None) -> DesktopResult:
        """Carry out one action and return what happened with a screenshot taken afterwards.

        Raises ``DesktopActionError`` for an action that cannot be carried
        out as asked and ``DesktopStopped`` when the call was stopped.
        """
        if action not in ACTIONS:
            raise DesktopActionError(f"unknown action {action!r}; the actions are: {', '.join(ACTIONS)}")
        if not EXECUTION_LOCK.acquire(blocking=False):
            raise DesktopActionError("the keyboard and the mouse are busy with an earlier call; try again in a moment")
        gui: ScaledInput | None = None
        waited = 0.0
        ui_snippet = ""
        try:
            try:
                gui = self._input(cancel_event)
                if not gui.release_held():
                    raise DesktopActionError("keys or buttons left held by an earlier call could not be released")
                if action == "ui_tree":
                    return self._act_ui_tree(gui, arguments, cancel_event)
                region = _parse_region(arguments) if action == "screenshot" else None
                done, used_uid = self._perform(gui, action, arguments)
                if action != "screenshot":
                    gui.settle_for(self._settle_seconds)
                    waited = self._settle_seconds
                want_ui_tree = (
                    (action == "screenshot" or used_uid or arguments.get("include_ui_tree") is True)
                    and arguments.get("include_ui_tree") is not False
                )
                try:
                    encoded, (width, height) = self.screenshot(cancel_event, region=region)
                except InterruptedError:
                    raise
                except Exception as exc:  # noqa: BLE001 - told below by its type only
                    if action == "screenshot":
                        raise
                    # The action was carried out; only the look at the screen
                    # after it failed. Told as a failure, it would be done a
                    # second time.
                    logger.error("the screenshot after a keyboard-and-mouse action failed (exc_type=%s)", type(exc).__name__)
                    return DesktopResult(
                        text=(
                            f"{done} The screenshot after it could not be taken ({type(exc).__name__}). The action "
                            "was carried out: do not repeat it. Call computer with action screenshot to see the screen."
                        )
                    )
                if want_ui_tree:
                    ui_snippet = self._best_effort_ui_snippet(gui, cancel_event)
            except InterruptedError as exc:
                raise DesktopStopped("stopped") from exc
            finally:
                if gui is not None:
                    gui.restore_clipboard(waited)
                if self._held_keys or self._held_buttons:
                    self._release_held()
        finally:
            EXECUTION_LOCK.release()
        if region is not None:
            x1, y1, x2, y2 = region
            text = (
                f"{done} Cropped region [{x1}, {y1}, {x2}, {y2}]: {width}x{height} px. "
                f"Click and drag coordinates remain full-screen 0 to {COORDINATE_MAX} on both axes, not crop pixels."
            )
        else:
            text = (
                f"{done} Screenshot after it: {width}x{height} px. Coordinates are 0 to {COORDINATE_MAX} "
                "on both axes, not pixels."
            )
        if ui_snippet:
            text = f"{text}\n{ui_snippet}"
        return DesktopResult(text=text, screenshot=encoded)

    def _guard_active_window(self, *, allow_neko_focus_away: bool = False) -> None:
        # Best-effort check immediately before sending input; OS-level focus
        # switches between query and synthesis cannot be prevented in user-mode.
        info = self._active_window_fn()
        blocked = _protected_window_reason(info)
        if blocked is not None:
            if allow_neko_focus_away and _is_neko_self_window(info):
                return
            raise DesktopActionError(
                f"Refused to send desktop input to {blocked}. Ask the user to handle this dialog directly."
            )

    def _guard_point_window(self, x_px: int, y_px: int) -> tuple[str, str] | None:
        info = self._window_at_point_fn(x_px, y_px)
        blocked = _protected_window_reason(info)
        if blocked is not None:
            raise DesktopActionError(
                f"Refused to send desktop input to {blocked}. Ask the user to handle this dialog directly."
            )
        return info

    def _perform(self, gui: ScaledInput, action: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        if action == "screenshot":
            return "Looked at the screen.", False
        if action == "wait":
            seconds = _number(arguments, "seconds", WAIT_DEFAULT_SECONDS, 0.0, WAIT_MAX_SECONDS)
            gui.settle_for(seconds)
            return f"Waited {seconds:g} s.", False
        if action == "click":
            uid = _uid_arg(arguments, "uid")
            button = arguments.get("button") or "left"
            if button not in BUTTONS:
                raise DesktopActionError(f"button must be one of: {', '.join(BUTTONS)}")
            clicks = arguments.get("clicks") or 1
            if isinstance(clicks, bool) or clicks not in (1, 2, 3):
                raise DesktopActionError("clicks must be 1, 2 or 3")
            kind = {1: "Clicked", 2: "Double-clicked", 3: "Triple-clicked"}[int(clicks)]
            if uid is not None:
                ctrl, cx, cy = self._resolve_uid_px(uid, gui)
                target_info = self._guard_point_window(cx, cy)
                self._guard_active_window(allow_neko_focus_away=target_info is not None)
                gui.click_px(cx, cy, button=button, clicks=int(clicks))
                return f"{kind} the {button} button on {_describe_control(ctrl)}.", True
            x, y = _coordinate(arguments, "x"), _coordinate(arguments, "y")
            tx, ty = gui.to_pixels(x, y)
            target_info = self._guard_point_window(tx, ty)
            self._guard_active_window(allow_neko_focus_away=target_info is not None)
            gui.click(x, y, button=button, clicks=int(clicks))
            return f"{kind} the {button} button at ({x}, {y}).", False
        if action == "move":
            uid = _uid_arg(arguments, "uid")
            if uid is not None:
                ctrl, cx, cy = self._resolve_uid_px(uid, gui)
                gui.move_px(cx, cy)
                return f"Moved the pointer to {_describe_control(ctrl)}.", True
            x, y = _coordinate(arguments, "x"), _coordinate(arguments, "y")
            gui.move(x, y)
            return f"Moved the pointer to ({x}, {y}).", False
        if action == "drag":
            uid = _uid_arg(arguments, "uid")
            to_uid = _uid_arg(arguments, "to_uid")
            if uid is not None:
                start_ctrl, sx, sy = self._resolve_uid_px(uid, gui)
                start_desc = _describe_control(start_ctrl)
            else:
                x, y = _coordinate(arguments, "x"), _coordinate(arguments, "y")
                sx, sy = gui.to_pixels(x, y)
                start_desc = f"({x}, {y})"
            if to_uid is not None:
                end_ctrl, ex, ey = self._resolve_uid_px(to_uid, gui)
                end_desc = _describe_control(end_ctrl)
            else:
                to_x, to_y = _coordinate(arguments, "to_x"), _coordinate(arguments, "to_y")
                ex, ey = gui.to_pixels(to_x, to_y)
                end_desc = f"({to_x}, {to_y})"
            start_info = self._guard_point_window(sx, sy)
            end_info = self._guard_point_window(ex, ey)
            self._guard_active_window(allow_neko_focus_away=(start_info is not None and end_info is not None))
            gui.drag_px(sx, sy, ex, ey)
            return f"Dragged from {start_desc} to {end_desc}.", (uid is not None or to_uid is not None)
        if action == "scroll":
            direction = arguments.get("direction") or "down"
            if direction not in DIRECTIONS:
                raise DesktopActionError(f"direction must be one of: {', '.join(DIRECTIONS)}")
            notches = int(_number(arguments, "amount", SCROLL_DEFAULT_NOTCHES, 1, SCROLL_MAX_NOTCHES))
            uid = _uid_arg(arguments, "uid")
            if uid is not None:
                ctrl, cx, cy = self._resolve_uid_px(uid, gui)
                gui.scroll_px(direction, notches, cx, cy, strict=True)
                return f"Scrolled {direction} {notches} notch(es) on {_describe_control(ctrl)}.", True
            x, y = _coordinate(arguments, "x", required=False), _coordinate(arguments, "y", required=False)
            if (x is None) != (y is None):
                raise DesktopActionError("give both x and y, or neither to scroll where the pointer is")
            gui.scroll(direction, notches, x, y)
            where = f" at ({x}, {y})" if x is not None else ""
            return f"Scrolled {direction} {notches} notch(es){where}.", False
        if action == "type":
            text = arguments.get("text")
            if not isinstance(text, str) or not text:
                raise DesktopActionError("text is required for this action")
            if len(text) > TYPE_MAX_CHARACTERS:
                raise DesktopActionError(f"text is longer than {TYPE_MAX_CHARACTERS} characters; type it in parts")
            uid = _uid_arg(arguments, "uid")
            if uid is not None:
                ctrl, cx, cy = self._resolve_uid_px(uid, gui)
                target_info = self._guard_point_window(cx, cy)
                self._guard_active_window(allow_neko_focus_away=target_info is not None)
                gui.click_px(cx, cy)
                gui.settle_for(0.05)
                self._guard_active_window()
                tree = self._ui_tree()
                if tree is not None and hasattr(tree, "is_focused") and not tree.is_focused(ctrl):
                    raise DesktopActionError(
                        f"Control {_describe_control(ctrl)} did not receive keyboard focus after clicking; nothing was typed."
                    )
                gui.write(text)
                return f"Typed {len(text)} character(s) into {_describe_control(ctrl)}.", True
            self._guard_active_window()
            gui.write(text)
            return f"Typed {len(text)} character(s).", False
        # action == "key"
        known = getattr(gui._backend, "KEYBOARD_KEYS", None)
        keys = parse_keys(arguments.get("keys"), set(known) if known else None)
        hold = _number(arguments, "hold_seconds", 0.0, 0.0, HOLD_MAX_SECONDS)
        allow_focus_switch = hold == 0.0 and tuple(keys) in _FOCUS_SWITCH_CHORDS
        self._guard_active_window(allow_neko_focus_away=allow_focus_switch)
        gui.press(keys, hold)
        held = f" and held it {hold:g} s" if hold > 0 else ""
        return f"Pressed {'+'.join(keys)}{held}.", False
