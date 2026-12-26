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
"""Locate a character's card-face files when their on-disk name differs only in case.

Card faces live at ``card_faces/{name}.png`` with a ``{name}.json`` sidecar.
Case-insensitive but case-preserving filesystems (Windows NTFS, default macOS
APFS) keep an existing ``YUI.png`` named ``YUI.png`` when ``Yui.png`` is
written, so a lookup that compares names exactly misses the file. Files synced
from such a machine can show up the same way on Linux.

Matching rules, shared by every reader and writer:

* A file named exactly ``{name}{suffix}`` always belongs to ``name``.
* Otherwise a file whose name differs only in case (and Unicode normalization
  form) belongs to ``name`` only when it is the single such file, no
  registered character carries that exact name, and no other registered
  character without its own exact file competes for it. Two characters that
  differ only in case therefore never share a file on case-sensitive systems.
"""
from __future__ import annotations

import os
import shutil
import unicodedata
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__)

# Either the registered character names, or a zero-argument callable that
# returns them. The callable is only invoked when an exact file is missing.
CharacterNames = Iterable[str] | Callable[[], Iterable[str]] | None


# Prefix of the temporary name used by ``two_step_samefile_rename``.
RENAME_TEMP_PREFIX = ".neko_rename_"


def is_card_rename_leftover(file_name: str) -> bool:
    """Whether ``file_name`` is the temporary file of an interrupted two-step rename."""
    return str(file_name).startswith(RENAME_TEMP_PREFIX)


def _simple_case_key(char: str) -> str:
    # Per-character simple uppercase, like the NTFS upcase table: multi-character
    # mappings (``ß`` -> ``SS``) are not applied, final sigma folds with ``σ``,
    # and no lowercase round-trip merges distinct capitals (``ẞ`` vs ``ß``).
    upper = char.upper()
    return upper if len(upper) == 1 else char


def card_asset_key(file_name: str) -> str:
    """Comparison key for names that a case-insensitive filesystem treats as equal.

    NTFS and APFS compare names by per-character simple case mapping, so
    ``Straße`` and ``STRASSE`` are different files there while ``ς``, ``σ``
    and ``Σ`` are the same; ``casefold()`` and ``lower()`` each get one of
    these wrong.
    """
    return "".join(_simple_case_key(c) for c in unicodedata.normalize("NFC", str(file_name)))


def match_card_asset_files(
    file_names: Iterable[str],
    character_names: Iterable[str],
    suffix: str,
    exact_only: Iterable[str] = (),
) -> dict[str, str]:
    """Map each character name to the on-disk file name that holds its asset.

    ``file_names`` are bare directory entry names; only those ending in
    ``suffix`` (compared case-insensitively) are considered. Characters
    without a matching file are left out of the result.

    ``exact_only`` lists entries that no character may adopt as a variant.
    Callers pass symlinks: following one would read, or on saving overwrite,
    whatever file it points to. A link under the exact name keeps working.
    This only decides adoption: on a case-insensitive filesystem the OS itself
    opens such a link when asked for the character's exact name.
    """
    exact_only = set(exact_only)
    suffix_key = card_asset_key(suffix)
    files = [
        str(file_name)
        for file_name in file_names
        if card_asset_key(file_name).endswith(suffix_key)
    ]
    file_set = set(files)
    names = list(dict.fromkeys(str(name) for name in character_names if name))
    exact_owned = {f"{name}{suffix}" for name in names if f"{name}{suffix}" in file_set}

    result: dict[str, str] = {}
    # key -> unclaimed files / characters still looking for a file
    loose_files: dict[str, list[str]] = {}
    seekers: dict[str, list[str]] = {}
    for file_name in files:
        if file_name not in exact_owned and file_name not in exact_only:
            loose_files.setdefault(card_asset_key(file_name), []).append(file_name)
    for name in names:
        exact = f"{name}{suffix}"
        if exact in exact_owned:
            result[name] = exact
        else:
            seekers.setdefault(card_asset_key(exact), []).append(name)
    for key, waiting in seekers.items():
        candidates = loose_files.get(key, [])
        if len(waiting) == 1 and len(candidates) == 1:
            result[waiting[0]] = candidates[0]
    return result


def _split_suffix(canonical: Path, name: str) -> str | None:
    file_name = canonical.name
    if not name or not file_name.startswith(name):
        return None
    return file_name[len(name):]


def _load_names(character_names: CharacterNames) -> list[str] | None:
    try:
        names = character_names() if callable(character_names) else character_names
        if names is None:
            return []
        return [str(name) for name in names if isinstance(name, str) and name]
    except Exception as exc:  # noqa: BLE001 - an unreadable roster only disables the fallback
        logger.warning("card face lookup could not read the character roster: %s", exc)
        return None


def resolve_card_asset_path(
    canonical: Path,
    name: str,
    character_names: CharacterNames = None,
) -> Path:
    """Return the existing file for ``name``'s asset, else ``canonical`` unchanged.

    ``canonical`` is the path built from the exact name (``dir / f"{name}.png"``
    or ``card_face_meta_path(name)``). When the directory holds that exact
    entry, or nothing matches, ``canonical`` itself is returned.
    """
    canonical = Path(canonical)
    suffix = _split_suffix(canonical, name)
    if suffix is None:
        return canonical
    try:
        entries = os.listdir(canonical.parent)
    except OSError:
        return canonical
    if canonical.name in entries:
        return canonical
    target_key = card_asset_key(canonical.name)
    # Same rule as the listing endpoints: regular files only, links by exact name.
    related = [
        entry for entry in entries
        if card_asset_key(entry) == target_key and (canonical.parent / entry).is_file()
    ]
    if not related:
        return canonical
    names = _load_names(character_names)
    # Only a registered character adopts a case variant: an arbitrary name from
    # a request must not claim an unowned leftover file.
    if names is None or name not in names:
        return canonical
    links = [entry for entry in related if (canonical.parent / entry).is_symlink()]
    matched = match_card_asset_files(related, names, suffix, exact_only=links).get(name)
    return canonical.parent / matched if matched else canonical


def normalize_card_asset_path(
    canonical: Path,
    name: str,
    character_names: CharacterNames = None,
) -> Path:
    """Give ``name``'s existing case-variant file the exact name, then return ``canonical``.

    Called before writing so the saved file ends up named after the character.
    The rename goes through a temporary name, which is required to change only
    the case on case-insensitive filesystems. A failed rename is logged and the
    existing file is returned, so the caller writes into it instead of creating
    a second file under the exact name that would shadow it.
    """
    canonical = Path(canonical)
    current = resolve_card_asset_path(canonical, name, character_names)
    if current.name == canonical.name:
        return canonical
    from utils.character_memory import two_step_samefile_rename

    try:
        two_step_samefile_rename(current, canonical)
        logger.info("card face file renamed to match character name: %s -> %s", current.name, canonical.name)
    except OSError as exc:
        logger.warning("could not rename card face file %s -> %s: %s", current, canonical, exc)
        return current
    return canonical


def write_card_asset_beside_leftover(
    canonical: Path,
    name: str,
    character_names: CharacterNames,
    write: Callable[[Path], object],
) -> Path:
    """Back up ``name``'s case-variant file, ``write`` ``canonical`` and return it.

    For importing a card: the character is new, so the variant is a leftover
    that nobody asked to replace. The backup keeps it, under the suffix the
    character rename uses for conflicts. The leftover stays in place until the
    new file exists, so neither a failure nor a crash leaves the character
    without a readable file. ``write`` must replace the file atomically.
    """
    canonical = Path(canonical)
    current = resolve_card_asset_path(canonical, name, character_names)
    if current.name == canonical.name:
        write(canonical)
        return canonical
    stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    backup = current.with_name(f"{current.name}.conflict-{stamp}.bak")
    try:
        shutil.copy2(current, backup)
        write(canonical)
    except BaseException:
        backup.unlink(missing_ok=True)
        raise
    # On case-insensitive filesystems the write already replaced the leftover,
    # whichever of the two spellings the entry ends up with.
    # The new file is in place and wins every lookup, so a failed cleanup must
    # not be reported as a failed write.
    try:
        entries = os.listdir(canonical.parent)
        if canonical.name in entries and current.name in entries:
            current.unlink()
    except OSError as exc:
        logger.warning("could not remove leftover card face file %s: %s", current.name, exc)
    logger.info("leftover card face file kept as a backup: %s -> %s", current.name, backup.name)
    return canonical


def _canonical_face(config_manager, name: str):
    return config_manager.card_faces_dir / f"{name}.png"


def _canonical_meta(config_manager, name: str):
    return config_manager.card_face_meta_path(name)


def _resolve_or_keep(canonical, name: str, character_names: CharacterNames):
    # Test doubles and exotic managers may hand back non-path objects; leave them alone.
    if not isinstance(canonical, (str, os.PathLike)):
        return canonical
    return resolve_card_asset_path(Path(canonical), name, character_names)


def _normalize_or_keep(canonical, name: str, character_names: CharacterNames):
    if not isinstance(canonical, (str, os.PathLike)):
        return canonical
    return normalize_card_asset_path(Path(canonical), name, character_names)


def card_face_path(config_manager, name: str, character_names: CharacterNames = None) -> Path:
    """Existing card-face PNG for ``name`` (see :func:`resolve_card_asset_path`)."""
    return _resolve_or_keep(_canonical_face(config_manager, name), name, character_names)


def card_meta_path(config_manager, name: str, character_names: CharacterNames = None) -> Path:
    """Existing card-face sidecar JSON for ``name``."""
    return _resolve_or_keep(_canonical_meta(config_manager, name), name, character_names)


def normalize_card_face_files(
    config_manager,
    name: str,
    character_names: CharacterNames = None,
) -> tuple[Path, Path]:
    """Normalize both the PNG and the sidecar of ``name``; return the paths to write to."""
    if callable(character_names):
        # Read the roster lazily, and at most once for both files.
        loader = character_names
        cache: list[list[str]] = []

        def character_names() -> list[str]:
            if not cache:
                cache.append(list(loader()))
            return cache[0]

    face = _normalize_or_keep(_canonical_face(config_manager, name), name, character_names)
    meta = _normalize_or_keep(_canonical_meta(config_manager, name), name, character_names)
    return face, meta


def roster_loader(config_manager) -> Callable[[], list[str]]:
    """Lazily read the registered character names from ``config_manager`` (sync; call off the event loop)."""

    def _load() -> list[str]:
        characters = config_manager.load_characters()
        catgirls = characters.get("猫娘") if isinstance(characters, dict) else None
        return list(catgirls.keys()) if isinstance(catgirls, dict) else []

    return _load
