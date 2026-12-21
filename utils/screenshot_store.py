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

"""Persist web-UI screenshots to a local Pictures folder.

Captures are written next to the Live2D asset tree when that location is
writable, with a per-user fallback. Every successful save prunes copies older
than the retention window. Only files created by this module are pruned, so a
shared ``Pictures`` directory is never touched beyond our own captures.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_screenshot_write_generation_lock = threading.Lock()
_screenshot_write_generation: int = 0
_SUPPRESS_SCREENSHOT_WRITE_GENERATION_BUMP: ContextVar[bool] = ContextVar(
    "_suppress_screenshot_write_generation_bump",
    default=False,
)


@contextmanager
def suppress_screenshot_write_generation_bump():
    """Suppress automatic screenshot write-generation bumps for callers managing their own commit barrier."""
    token = _SUPPRESS_SCREENSHOT_WRITE_GENERATION_BUMP.set(True)
    try:
        yield
    finally:
        _SUPPRESS_SCREENSHOT_WRITE_GENERATION_BUMP.reset(token)


def _bump_screenshot_write_generation() -> None:
    global _screenshot_write_generation
    if _SUPPRESS_SCREENSHOT_WRITE_GENERATION_BUMP.get():
        return
    with _screenshot_write_generation_lock:
        _screenshot_write_generation += 1


def get_screenshot_write_generation() -> int:
    """Return a monotonic counter incremented after persisted screenshot toggle writes."""
    with _screenshot_write_generation_lock:
        return _screenshot_write_generation

SCREENSHOT_PREFIX = "neko_screenshot_"
PICTURES_DIR_NAME = "Pictures"
SETTINGS_FILENAME = "screenshot_config.json"
DEFAULT_SAVE_ENABLED = False
DEFAULT_RETENTION_DAYS = 7
MAX_IMAGE_BYTES = 20 * 1024 * 1024
# Base64 expands by 4/3; the extra bytes cover the data-URL header, the JSON
# envelope, and whitespace. Keep the route body cap and the Pydantic character
# cap in step with these two values.
MAX_DATA_URL_CHARS = ((MAX_IMAGE_BYTES + 2) // 3) * 4 + 64
MAX_REQUEST_BODY_BYTES = MAX_DATA_URL_CHARS + 1024

_DATA_URL_RE = re.compile(
    r"^data:image/(?P<kind>png|jpe?g|webp);base64,(?P<payload>[A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)
_EXTENSIONS = {"png": ".png", "jpg": ".jpg", "jpeg": ".jpg", "webp": ".webp"}


def _app_name() -> str:
    try:
        from config import APP_NAME

        return str(APP_NAME or "N.E.K.O")
    except Exception:  # pragma: no cover - config is always importable in the app
        return "N.E.K.O"


def _is_writable(directory: Path) -> bool:
    probe = directory / f".write-test-{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
    except OSError:
        return False
    try:
        probe.unlink()
    except OSError:
        pass
    return True


def _normalize_path_key(path: Path) -> str:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    return os.path.normcase(str(resolved))


def _retained_pictures_key(config_manager: Any = None) -> str | None:
    if config_manager is None:
        return None
    try:
        from utils.storage.migration import load_storage_migration

        checkpoint = load_storage_migration(config_manager)
    except Exception:
        return None
    if not isinstance(checkpoint, dict):
        return None
    retained_root = str(checkpoint.get("retained_source_root") or "").strip()
    if not retained_root:
        return None
    return _normalize_path_key(Path(retained_root).expanduser() / PICTURES_DIR_NAME)


def _candidate_dirs(config_manager: Any = None) -> list[Path]:
    candidates: list[Path] = []
    preferred: Path | None = None
    live2d_dir = getattr(config_manager, "live2d_dir", None)
    if live2d_dir:
        preferred = Path(live2d_dir).parent / PICTURES_DIR_NAME
        candidates.append(preferred)
    fallback = Path.home() / _app_name() / PICTURES_DIR_NAME
    retained_key = _retained_pictures_key(config_manager)
    fallback_key = _normalize_path_key(fallback)
    preferred_key = _normalize_path_key(preferred) if preferred is not None else None
    # Skip the home fallback when it aliases a migration's retained source root
    # (e.g. the user migrated away from ~/APP_NAME): writing to or pruning that
    # Pictures folder would mutate source_manifest and cause retained-root
    # cleanup to return 409. Keep it if it is also the active preferred folder.
    if retained_key is None or fallback_key != retained_key or fallback_key == preferred_key:
        candidates.append(fallback)
    return candidates


def resolve_screenshot_dir(config_manager: Any = None) -> Path:
    """Return a writable screenshot folder, creating it when needed.

    The ``Pictures`` folder beside the Live2D directory is preferred; the
    per-user ``<home>/<APP_NAME>/Pictures`` folder is the fallback.
    """
    last_error: OSError | None = None
    for candidate in _candidate_dirs(config_manager):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            last_error = exc
            continue
        if _is_writable(candidate):
            return candidate
    raise OSError(f"no writable screenshot directory: {last_error}")


def existing_screenshot_dirs(config_manager: Any = None) -> list[Path]:
    """Return every existing screenshot folder without creating one.

    A storage root retained after a migration is deliberately excluded (even
    when it coincides with the ``<home>/<APP_NAME>`` fallback): it is a
    temporary full-data backup removed wholesale by the storage page cleanup
    flow, which verifies each entry's ``source_manifest`` snapshot before
    deletion. Pruning expired files inside the retained ``Pictures`` folder
    would mutate its manifest and cause retained-root cleanup to return 409.
    """
    result: list[Path] = []
    seen: set[str] = set()
    for candidate in _candidate_dirs(config_manager):
        if not candidate.is_dir():
            continue
        key = _normalize_path_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        result.append(candidate)
    return result


def purge_expired_screenshots(
    directory: Path | str,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    *,
    now: datetime | None = None,
) -> int:
    """Delete expired screenshots and stale staging files, returning the count."""
    if retention_days <= 0:
        return 0
    folder = Path(directory)
    if not folder.is_dir():
        return 0
    cutoff = (now or datetime.now(timezone.utc)).timestamp() - retention_days * 86400
    removed = 0
    for pattern in (f"{SCREENSHOT_PREFIX}*", f".{SCREENSHOT_PREFIX}*.tmp"):
        for entry in folder.glob(pattern):
            try:
                if entry.is_file() and entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError:
                logger.warning("failed to remove expired screenshot %s", entry, exc_info=True)
    return removed


def is_local_save_enabled(*, strict: bool = False) -> bool:
    """Whether captures should be written to the local Pictures folder.

    When ``strict=True``, unreadable or malformed config files raise instead of
    silently substituting ``DEFAULT_SAVE_ENABLED`` (a missing file still defaults).
    """
    if strict:
        from utils.config_manager import get_config_manager, load_json_config_snapshot

        payload = load_json_config_snapshot(get_config_manager(), SETTINGS_FILENAME)
        return bool(payload.get("enabled", DEFAULT_SAVE_ENABLED))
    try:
        from utils.config_manager import load_json_config

        payload = load_json_config(SETTINGS_FILENAME, {"enabled": DEFAULT_SAVE_ENABLED})
    except Exception:
        return DEFAULT_SAVE_ENABLED
    if not isinstance(payload, dict):
        return DEFAULT_SAVE_ENABLED
    return bool(payload.get("enabled", DEFAULT_SAVE_ENABLED))


def set_local_save_enabled(enabled: bool) -> None:
    """Persist the local-save toggle."""
    from utils.config_manager import save_json_config

    save_json_config(SETTINGS_FILENAME, {"enabled": bool(enabled)})
    _bump_screenshot_write_generation()


def save_data_url_image(
    data_url: str,
    *,
    config_manager: Any = None,
    filename_prefix: str = SCREENSHOT_PREFIX,
    retention_days: int = DEFAULT_RETENTION_DAYS,
) -> Path:
    """Decode an image data URL and write it to the screenshot folder.

    Raises ``ValueError`` for a malformed or oversized payload and ``OSError``
    when the folder or file cannot be written.
    """
    if not isinstance(data_url, str):
        raise ValueError("invalid image payload")
    match = _DATA_URL_RE.match(data_url.strip())
    if match is None:
        raise ValueError("unsupported image data URL")

    payload = re.sub(r"\s+", "", match.group("payload"))
    try:
        image_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid base64 image payload") from exc
    if not image_bytes:
        raise ValueError("empty image payload")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("image payload too large")

    extension = _EXTENSIONS[match.group("kind").lower()]
    folder = resolve_screenshot_dir(config_manager)
    filename = f"{filename_prefix}{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}{extension}"
    destination = folder / filename
    temporary = folder / f".{filename}.tmp"
    try:
        temporary.write_bytes(image_bytes)
        os.replace(temporary, destination)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise

    try:
        purge_expired_screenshots(folder, retention_days)
    except OSError:
        logger.warning("failed to prune expired screenshots", exc_info=True)
    return destination


_JANITOR_INTERVAL_SECONDS = 6 * 60 * 60
_janitor_task: asyncio.Task | None = None


def start_screenshot_janitor(
    config_manager: Any = None,
    interval_seconds: float = _JANITOR_INTERVAL_SECONDS,
) -> bool:
    """Start the process-wide expired-capture cleanup loop once.

    The loop runs immediately and then every *interval_seconds*, so captures
    are removed even when the user never saves another screenshot. Returns
    ``False`` when there is no running event loop to attach the task to.
    """
    global _janitor_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    if _janitor_task is not None and not _janitor_task.done():
        return True

    async def _run() -> None:
        while True:
            try:
                directories = await asyncio.to_thread(existing_screenshot_dirs, config_manager)
                for directory in directories:
                    try:
                        await asyncio.to_thread(purge_expired_screenshots, directory)
                    except Exception:
                        logger.warning("screenshot cleanup failed for %s", directory, exc_info=True)
            except Exception:
                logger.warning("screenshot cleanup failed", exc_info=True)
            await asyncio.sleep(interval_seconds)

    _janitor_task = loop.create_task(_run(), name="screenshot-janitor")
    return True
