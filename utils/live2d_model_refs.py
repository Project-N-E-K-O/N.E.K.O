"""Checks for file references stored in a Live2D model config (``.model3.json``).

Used by the main server's Live2D routes to validate relative file references
before serving or rewriting model assets.
"""

from __future__ import annotations

import os
import pathlib
import posixpath
from urllib.parse import unquote

from utils.frontend_utils import _is_strictly_within, _is_within


def _collapse_url_dots(parts: list[str], *, encoded: bool) -> list[str]:
    result = []
    for part in parts:
        dot = part.lower().replace('%2e', '.') if encoded else part
        if dot == '.':
            continue
        if dot == '..' and result and result[-1] != '..':
            result.pop()
        else:
            result.append('..' if dot == '..' else part)
    return result


def workshop_relative_ref(ref: str, *, pixi: bool = False) -> str:
    """Resolve URL segments before the static mount collapses redundant slashes."""
    path = ref.replace('\\', '/')
    parts = path.split('/')
    if pixi:
        # Moc and texture paths pass through PIXI's legacy resolver before the browser.
        parts = _collapse_url_dots(parts, encoded=False)
    parts = _collapse_url_dots(parts, encoded=True)
    # An empty segment counts as a directory for '..', but not on the filesystem.
    relative = '/'.join(part for part in parts if part)
    return posixpath.normpath(('/' if path.startswith('/') else '') + relative)


def _relative_model_ref_spellings(ref: str) -> set[pathlib.PurePosixPath]:
    """Return the relative spellings to check, or an empty set for invalid URL syntax."""
    decoded = unquote(ref)
    paths = set()
    for candidate in {ref, decoded, ref.strip(' '), decoded.strip(' ')}:
        if any(ch in ':?#' or ord(ch) < 0x20 or ord(ch) == 0x7f for ch in candidate):
            return set()
        path = pathlib.PurePosixPath(candidate.replace('\\', '/'))
        if path.is_absolute() or not path.parts:
            return set()
        paths.add(path)
    return paths


def workshop_resource_key(ref: str) -> str | None:
    """Return the mount lookup path relative to the model config, or None for invalid URL syntax."""
    if not _relative_model_ref_spellings(ref):
        return None
    # An empty segment counts for ".." before the mount decodes the path exactly once.
    try:
        served_path = unquote(workshop_relative_ref(ref), errors='strict').replace('\\', '/')
    except UnicodeDecodeError:
        return None
    return None if posixpath.isabs(served_path) else posixpath.normpath(served_path)


def workshop_ref_is_file(ref: str, config_dir: str, item_root: str) -> bool:
    """Check that the resolved reference names an existing file in this Workshop item."""
    served_path = workshop_resource_key(ref)
    if served_path is None:
        return False
    target = os.path.normpath(os.path.join(config_dir, served_path))
    return _is_strictly_within(item_root, target) and os.path.isfile(target)


def is_unsafe_model_ref(file_path: str, config_dir: str, model_root_real: str) -> bool:
    """
    Whether a file reference, relative to the folder holding the model config
    (*config_dir*), would point outside the model folder: carrying a colon (URL
    scheme or drive), absolute, climbing out with ``..``, or resolving outside
    *model_root_real* through a link. The frontend resolves references as URLs,
    so the percent-decoded form is checked as well. Links resolving inside the
    model folder are fine. URL parsing drops tabs / newlines and strips surrounding
    spaces, so control characters are refused and the space-stripped form is checked too;
    ``?`` / ``#`` would end the path part of the URL, so they are refused as well, and so
    is an empty reference that names no file.
    """
    paths = _relative_model_ref_spellings(file_path)
    if not paths:
        return True
    for posix in paths:
        if ".." in posix.parts:
            return True
        # Same rule as the router's directory-listing check, without its "skipped entry"
        # log: this checks client-submitted values.
        try:
            # URLs collapse dot segments before the static mount resolves filesystem links.
            target = os.path.realpath(os.path.normpath(os.path.join(config_dir, *posix.parts)))
            if not _is_within(model_root_real, target):
                return True
        except (OSError, ValueError):
            return True
    return False


def valid_emotion_ref(ref: str, section: str, config_dir: str, model_root_real: str, *, workshop: bool) -> bool:
    """An exact Workshop entry can also map existing shared motions and expressions in its item."""
    if workshop and workshop_resource_key(ref) is None:
        return False
    if workshop and workshop_relative_ref(ref).startswith('../'):
        suffix = '.motion3.json' if section == 'motions' else '.exp3.json'
        return ref.lower().endswith(suffix) and workshop_ref_is_file(ref, config_dir, model_root_real)
    return not is_unsafe_model_ref(ref, config_dir, model_root_real)


def sanitize_emotion_mapping(mapping, config_dir: str, model_root_real: str, *, workshop: bool = False) -> dict:
    """
    Drop from a stored or derived emotion mapping everything the POST would refuse, so
    that what GET returns can always be posted back unchanged (the model manager edits
    a mapping by GET, modify, POST). A legacy bare-string group value counts as a
    one-path list here; unsafe paths and non-string entries are left out.
    """
    if not isinstance(mapping, dict):
        return {"motions": {}, "expressions": {}}
    result = dict(mapping)
    for section in ('motions', 'expressions'):
        if section not in mapping:
            continue
        groups = mapping[section]
        cleaned = {}
        if isinstance(groups, dict):
            for group, files in groups.items():
                if isinstance(files, str):
                    files = [files]
                if not isinstance(files, list):
                    files = []
                cleaned[group] = [
                    f for f in files
                    if isinstance(f, str) and valid_emotion_ref(f, section, config_dir, model_root_real, workshop=workshop)
                ]
        result[section] = cleaned
    return result
