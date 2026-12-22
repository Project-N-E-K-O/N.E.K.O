"""The user's own avatar: which preset is chosen, or an uploaded picture.

One local record next to the per-character chat avatars. It never enters
``characters.json``: every profile field there is rendered as an editable
setting and reaches the model, and saving the profile replaces the whole card.

All functions here are synchronous and belong in a worker thread; callers
serialize commits with the character and cloud-save mutation fences.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import re
import uuid
from pathlib import Path

from utils.chat_avatar_store import (
    MAX_RECORD_BYTES, PNG_DATA_PREFIX, ChatAvatarError, normalize_png,
)
from utils.file_utils import atomic_write_text

logger = logging.getLogger(__name__)

RECORD_NAME = "user.json"
INITIAL_REVISION = "0"
# Photos straight from a phone reach 24 to 50 megapixels. The page decodes at most this many (256 MB of pixels);
# a small file can declare far more and would take the page down.
SOURCE_MAX_PIXELS = 64_000_000
CHOICE_DEFAULT = "default"
CHOICE_CUSTOM = "custom"
# In the order the picker shows them.
PRESETS = {
    "cartoon-girl": "/static/assets/user-avatars/cartoon-girl.webp",
    "cartoon-boy": "/static/assets/user-avatars/cartoon-boy.webp",
}
DEFAULT_PRESET_BY_GENDER = {"female": "cartoon-girl", "male": "cartoon-boy"}
CHOICES = frozenset({CHOICE_DEFAULT, CHOICE_CUSTOM, *PRESETS})
_REVISION_RE = re.compile(r"[0-9a-f]{32}")


def record_path(directory: Path) -> Path:
    # Not a character UID, so the per-character store never treats it as an orphan.
    return Path(directory) / RECORD_NAME


def empty_record() -> dict:
    return {"schema_version": 1, "revision": INITIAL_REVISION, "choice": CHOICE_DEFAULT, "data_url": None,
            "image_id": None}


def _png_bytes(data_url: str) -> bytes:
    return base64.b64decode(data_url[len(PNG_DATA_PREFIX):], validate=True)


def _parse(raw: bytes) -> dict:
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("oversized record")
    record = json.loads(raw)
    if not isinstance(record, dict) or record.get("schema_version") != 1:
        raise ValueError("invalid record schema")
    revision = record.get("revision")
    if not isinstance(revision, str) or not _REVISION_RE.fullmatch(revision):
        raise ValueError("invalid revision")
    data_url = record.get("data_url")
    if data_url is not None:
        if not isinstance(data_url, str) or not data_url.startswith(PNG_DATA_PREFIX):
            raise ValueError("invalid image encoding")
        normalize_png(_png_bytes(data_url))
    image_id = record.get("image_id")
    if data_url is None:
        image_id = None
    elif not isinstance(image_id, str) or not _REVISION_RE.fullmatch(image_id):
        raise ValueError("invalid image id")
    choice = record.get("choice")
    # A preset retired by a later version, or a custom choice without its picture, falls back to the default look.
    if choice not in CHOICES or (choice == CHOICE_CUSTOM and data_url is None):
        choice = CHOICE_DEFAULT
    return {"schema_version": 1, "revision": revision, "choice": choice, "data_url": data_url, "image_id": image_id}


def read_record(directory: Path) -> dict:
    """Read the saved choice. A damaged record reads as unset, so the next choice simply replaces it."""
    path = record_path(directory)
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_RECORD_BYTES + 1)
    except FileNotFoundError:
        return empty_record()
    except OSError as exc:
        raise ChatAvatarError("user_avatar_read_failed", 503) from exc
    try:
        return _parse(raw)
    except (ValueError, TypeError, RecursionError, binascii.Error, ChatAvatarError) as exc:
        logger.warning("User avatar record is damaged and reads as unset: %s", exc)
        return empty_record()


def read_uploaded_png(directory: Path) -> tuple[bytes, str] | None:
    """The uploaded picture and its id, which names this picture and no later one."""
    record = read_record(directory)
    return (_png_bytes(record["data_url"]), record["image_id"]) if record["data_url"] else None


def write_record(directory: Path, *, choice: str | None = None, data_url: str | None = None,
                 drop_image: str | None = None) -> dict:
    """Apply one change. Choosing a preset keeps an uploaded picture so it can be picked again.

    ``drop_image`` is the id of the picture the user agreed to delete; another page may have replaced it since.
    """
    record = read_record(directory)
    if drop_image is not None:
        if record["image_id"] not in (None, drop_image):
            raise ChatAvatarError("user_avatar_image_replaced", 409)
        record["data_url"] = record["image_id"] = None
        if record["choice"] == CHOICE_CUSTOM:
            record["choice"] = CHOICE_DEFAULT
    if data_url is not None:
        record["data_url"], record["image_id"], record["choice"] = data_url, uuid.uuid4().hex, CHOICE_CUSTOM
    if choice is not None:
        if choice not in CHOICES:
            raise ChatAvatarError("user_avatar_invalid_request", 400)
        if choice == CHOICE_CUSTOM and record["data_url"] is None:
            raise ChatAvatarError("user_avatar_image_missing", 409)
        record["choice"] = choice
    record["revision"] = uuid.uuid4().hex
    try:
        Path(directory).mkdir(parents=True, exist_ok=True)
        atomic_write_text(record_path(directory), json.dumps(record, ensure_ascii=True, separators=(",", ":")),
                          encoding="utf-8")
    except OSError as exc:
        raise ChatAvatarError("user_avatar_write_failed", 503) from exc
    return record


def resolve_url(record: dict, gender_kind: str, image_url: str) -> str:
    """The picture to show, or ``""`` when nothing is chosen and the profile does not say which default fits."""
    choice = record["choice"]
    if choice == CHOICE_CUSTOM:
        return image_url
    return PRESETS.get(DEFAULT_PRESET_BY_GENDER.get(gender_kind, "") if choice == CHOICE_DEFAULT else choice, "")
