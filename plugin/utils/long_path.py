"""Windows extended-length (``\\\\?\\``) filesystem path helpers.

On Windows, standard Win32 file APIs fail once a path exceeds ``MAX_PATH`` (260
characters) unless long-path support is enabled system-wide or the path carries
the ``\\\\?\\`` extended-length prefix. These helpers normalize and prefix
paths on Windows while acting as clean pass-throughs on POSIX platforms.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import ntpath
import os
from pathlib import Path
import shutil
import stat
import sys
from typing import Any
import zipfile

_EXTENDED_PREFIX = "\\\\?\\"
_DEVICE_PREFIX = "\\\\.\\"
_UNC_EXTENDED_PREFIX = "\\\\?\\UNC\\"
_FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
_IO_REPARSE_TAG_SYMLINK = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
_IO_REPARSE_TAG_LX_SYMLINK = getattr(stat, "IO_REPARSE_TAG_LX_SYMLINK", 0xA000001D)
_LINK_REPARSE_TAGS = (
    _IO_REPARSE_TAG_SYMLINK,
    _IO_REPARSE_TAG_MOUNT_POINT,
    _IO_REPARSE_TAG_LX_SYMLINK,
)


def _is_windows() -> bool:
    return os.name == "nt"


def _stat_is_symlink_or_junction(st: Any, path: Path | str | None = None) -> bool:
    if stat.S_ISLNK(getattr(st, "st_mode", 0)):
        return True
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if not (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
        return False
    reparse_tag = getattr(st, "st_reparse_tag", None)
    if isinstance(reparse_tag, int) and reparse_tag != 0:
        return reparse_tag in _LINK_REPARSE_TAGS
    # When st_reparse_tag is unavailable or 0 (e.g. unit-test SimpleNamespace mocks),
    # treat directory reparse points as link/junction boundaries for safety.
    if isinstance(path, (str, Path, os.PathLike)):
        is_junction = getattr(os.path, "isjunction", None)
        if callable(is_junction):
            try:
                if is_junction(to_long_path(path)):
                    return True
            except OSError:
                pass
    return True


def is_symlink_or_junction(path: Path | str | Any) -> bool:
    """Return True if ``path`` is a symlink or a Windows directory junction.

    On Windows, OneDrive/Cloud Files placeholders carry ``FILE_ATTRIBUTE_REPARSE_POINT``
    with cloud-specific reparse tags; those return ``False`` when ``st_reparse_tag``
    identifies a non-link reparse point.
    """
    if not isinstance(path, (str, os.PathLike)):
        lstat_fn = getattr(path, "lstat", None)
        if not callable(lstat_fn):
            return False
        try:
            st = lstat_fn()
        except OSError:
            return False
        return _stat_is_symlink_or_junction(st)

    try:
        if os.path.islink(path):
            return True
    except OSError:
        pass
    long_target = to_long_path(path)
    try:
        if os.path.islink(long_target):
            return True
    except OSError:
        pass
    is_junction = getattr(os.path, "isjunction", None)
    if callable(is_junction):
        try:
            if is_junction(long_target):
                return True
        except OSError:
            pass
    try:
        if isinstance(path, Path) and (not _is_windows() or len(os.fspath(path)) < 240):
            st = path.lstat()
        else:
            st = os.lstat(long_target)
    except OSError:
        return False
    return _stat_is_symlink_or_junction(st, path)


def to_long_path(path: Path | str) -> Path | str:
    """Return a Windows ``\\\\?\\`` extended-length path string on Windows.

    On non-Windows platforms this is a pass-through returning ``path`` as-is.
    On Windows:
    - Existing ``\\\\?\\`` and ``\\\\.\\`` paths are returned unchanged.
    - Relative paths and ``.``/``..`` segments are resolved and normalized to
      backslashes before applying ``\\\\?\\`` (the Win32 kernel disables
      normalization once the prefix is present).
    - UNC paths (``\\\\server\\share\\...`` or ``//server/share/...``) become
      ``\\\\?\\UNC\\server\\share\\...``.
    """
    if not _is_windows():
        return path

    raw = os.fspath(path)
    if not raw:
        return raw

    if raw.startswith((_EXTENDED_PREFIX, _DEVICE_PREFIX)):
        return raw

    if raw.startswith(("//?/", "//./")):
        return raw.replace("/", "\\")

    if ntpath.isabs(raw) and (
        raw.startswith(("\\\\", "//")) or (len(raw) >= 2 and raw[1] == ":")
    ):
        normalized = ntpath.normpath(raw)
    else:
        normalized = os.path.abspath(raw)

    if normalized.startswith(_EXTENDED_PREFIX):
        return normalized
    if normalized.startswith("\\\\"):
        return _UNC_EXTENDED_PREFIX + normalized[2:]
    return _EXTENDED_PREFIX + normalized


def _normalize_compare_path(path: str | Path) -> str:
    raw = os.fspath(path)
    if _is_windows():
        if raw.startswith(_UNC_EXTENDED_PREFIX):
            raw = "\\\\" + raw[len(_UNC_EXTENDED_PREFIX) :]
        elif raw.startswith(_EXTENDED_PREFIX):
            raw = raw[len(_EXTENDED_PREFIX) :]
        return ntpath.normcase(ntpath.normpath(os.path.abspath(raw)))
    return os.path.normpath(os.path.abspath(raw))


def _is_at_or_under_root(candidate: str, root_target: str | Path | None) -> bool:
    if root_target is None:
        return True
    cand_norm = _normalize_compare_path(candidate)
    root_norm = _normalize_compare_path(root_target)
    if cand_norm == root_norm:
        return True
    try:
        Path(cand_norm).relative_to(Path(root_norm))
        return True
    except ValueError:
        return False


def _clear_readonly_and_retry(
    func: Callable[..., Any],
    failed_path: str,
    exc: BaseException,
    *,
    ignore_errors: bool,
    root_target: str | Path | None = None,
    retried_dirs: set[str] | None = None,
) -> None:
    if is_symlink_or_junction(failed_path):
        if not ignore_errors:
            raise exc
        return
    if (
        isinstance(exc, FileNotFoundError)
        and func is os.rmdir
        and retried_dirs is not None
        and _normalize_compare_path(failed_path) in retried_dirs
    ):
        return
    if isinstance(exc, PermissionError):
        try:
            st = os.lstat(failed_path)
        except OSError:
            st = None
        if st is not None:
            if _stat_is_symlink_or_junction(st, failed_path):
                if not ignore_errors:
                    raise exc
                return
            mode = stat.S_IMODE(st.st_mode)
            target_mode = (
                mode | stat.S_IRWXU
                if stat.S_ISDIR(st.st_mode)
                else mode | stat.S_IRUSR | stat.S_IWUSR
            )
            try:
                os.chmod(failed_path, target_mode)
            except OSError:
                pass
        parent = os.path.dirname(failed_path)
        if (
            parent
            and _is_at_or_under_root(parent, root_target)
            and not is_symlink_or_junction(parent)
        ):
            try:
                p_st = os.lstat(parent)
                if not _stat_is_symlink_or_junction(p_st, parent) and stat.S_ISDIR(
                    p_st.st_mode
                ):
                    os.chmod(parent, stat.S_IMODE(p_st.st_mode) | stat.S_IRWXU)
            except OSError:
                pass
        if func is os.close:
            return
        if func in (os.open, os.scandir):
            is_dir = st is not None and stat.S_ISDIR(st.st_mode)
            if not is_dir or is_symlink_or_junction(failed_path):
                if ignore_errors:
                    return
                raise exc
            norm_failed = _normalize_compare_path(failed_path)
            active_retried = retried_dirs if retried_dirs is not None else set()
            if norm_failed in active_retried:
                if ignore_errors:
                    return
                raise exc
            active_retried.add(norm_failed)
            rmtree_long(
                failed_path,
                ignore_errors=ignore_errors,
                _retried_dirs=active_retried,
                _root_target=root_target,
            )
            return
        try:
            func(failed_path)
            return
        except OSError:
            if ignore_errors:
                return
            raise
    if not ignore_errors:
        raise exc


def rmtree_long(
    path: Path | str,
    *,
    ignore_errors: bool = False,
    _retried_dirs: set[str] | None = None,
    _root_target: str | Path | None = None,
) -> None:
    """Recursively remove a directory tree with Windows long-path & read-only support."""
    target = to_long_path(path)
    if ignore_errors and not os.path.lexists(target):
        return

    retried_dirs = _retried_dirs if _retried_dirs is not None else set()
    root_target = target if _root_target is None else _root_target

    if sys.version_info >= (3, 12):

        def _onexc(func: Callable[..., Any], failed_path: str, exc: BaseException) -> None:
            _clear_readonly_and_retry(
                func,
                failed_path,
                exc,
                ignore_errors=ignore_errors,
                root_target=root_target,
                retried_dirs=retried_dirs,
            )

        shutil.rmtree(target, onexc=_onexc)
    else:

        def _onerror(func: Callable[..., Any], failed_path: str, exc_info: Any) -> None:
            exc = exc_info[1] if isinstance(exc_info, tuple) and len(exc_info) > 1 else exc_info
            if not isinstance(exc, BaseException):
                exc = OSError(str(exc))
            _clear_readonly_and_retry(
                func,
                failed_path,
                exc,
                ignore_errors=ignore_errors,
                root_target=root_target,
                retried_dirs=retried_dirs,
            )

        shutil.rmtree(target, onerror=_onerror)


def replace_long(src: Path | str, dst: Path | str) -> None:
    """Atomically replace ``dst`` with ``src``, supporting Windows long paths."""
    os.replace(to_long_path(src), to_long_path(dst))


def _validated_zip_member_parts(filename: str) -> tuple[str, ...]:
    if "\x00" in filename:
        raise ValueError(f"Unsafe zip member path contains NUL byte: {filename!r}")
    normalized = filename.replace("\\", "/")
    if normalized.startswith("/"):
        raise ValueError(f"Unsafe absolute zip member path: {filename!r}")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if not parts:
        return ()
    first = parts[0]
    if ":" in first:
        raise ValueError(f"Unsafe drive-qualified zip member path: {filename!r}")
    if any(part == ".." for part in parts):
        raise ValueError(f"Unsafe traversal zip member path: {filename!r}")
    return tuple(parts)


def extract_zip_long(
    archive: zipfile.ZipFile | Path | str,
    dest: Path | str,
    *,
    members: Iterable[str | zipfile.ZipInfo] | None = None,
    pwd: bytes | None = None,
) -> Path:
    """Extract a zip archive into ``dest`` safely, supporting Windows long paths.

    Rejects absolute paths, drive-qualified paths, and ``..`` traversal entries.
    Accepts either an already-open ``zipfile.ZipFile`` or a filesystem path.
    """
    dest_root = Path(dest).expanduser().resolve()
    os.makedirs(to_long_path(dest_root), exist_ok=True)

    def _extract_from(zf: zipfile.ZipFile) -> None:
        selected = zf.infolist() if members is None else [
            zf.getinfo(m) if isinstance(m, str) else m for m in members
        ]
        for info in selected:
            parts = _validated_zip_member_parts(info.filename)
            if not parts:
                continue
            target = dest_root.joinpath(*parts)
            try:
                target.resolve(strict=False).relative_to(dest_root)
            except ValueError as exc:
                raise ValueError(
                    f"Zip member escapes destination directory: {info.filename!r}"
                ) from exc

            if info.is_dir():
                os.makedirs(to_long_path(target), exist_ok=True)
                continue

            os.makedirs(to_long_path(target.parent), exist_ok=True)
            with zf.open(info, "r", pwd=pwd) as src_fp, open(
                to_long_path(target), "wb"
            ) as dst_fp:
                shutil.copyfileobj(src_fp, dst_fp)

    if isinstance(archive, zipfile.ZipFile):
        _extract_from(archive)
    else:
        with zipfile.ZipFile(to_long_path(archive), "r") as zf:
            _extract_from(zf)

    return dest_root


__all__ = [
    "extract_zip_long",
    "is_symlink_or_junction",
    "replace_long",
    "rmtree_long",
    "to_long_path",
]
