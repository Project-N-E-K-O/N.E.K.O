"""Locate libsteam_api for the flat Steamworks APIs missing from SteamworksPy."""

import logging
import os
import sys
from ctypes import CDLL

logger = logging.getLogger(__name__)
_lib = None


def _candidate_library_paths():
    """Yield plausible paths for the underlying Steam API library."""
    here = os.path.dirname(os.path.abspath(__file__))
    if sys.platform == "win32":
        names = ("steam_api64.dll", "steam_api.dll")
    elif sys.platform == "darwin":
        names = ("libsteam_api.dylib",)
    else:
        names = ("libsteam_api.so",)

    roots = [here]
    parent = os.path.dirname(here)
    if parent and parent != here:
        roots.append(parent)
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(meipass)
        roots.append(os.path.dirname(sys.executable))

    seen = set()
    for root in roots:
        for name in names:
            path = os.path.join(root, name)
            if path in seen:
                continue
            seen.add(path)
            if os.path.isfile(path):
                yield path


def load_library():
    """Locate and load the underlying Steam API library."""
    global _lib
    if _lib is not None:
        return _lib

    last_error: Exception | None = None
    for path in _candidate_library_paths():
        try:
            _lib = CDLL(path)
            logger.debug("Native Steam API: loaded %s", path)
            return _lib
        except OSError as exc:
            last_error = exc
            logger.debug("Native Steam API: failed to load %s: %s", path, exc)

    # Final fallback: rely on the OS loader (the library is already in-process
    # via the SteamworksPy wrapper, so a name-only lookup usually succeeds).
    fallback_names = (
        ("steam_api64", "steam_api") if sys.platform == "win32"
        else ("libsteam_api.dylib",) if sys.platform == "darwin"
        else ("libsteam_api.so",)
    )
    for name in fallback_names:
        try:
            _lib = CDLL(name)
            logger.debug("Native Steam API: loaded by name %s", name)
            return _lib
        except OSError as exc:
            last_error = exc

    raise OSError(f"could not load libsteam_api for native bridge: {last_error}")
