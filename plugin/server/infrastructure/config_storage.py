from __future__ import annotations

import os
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from plugin.server.infrastructure.error_mapping import http_exception

from plugin.logging_config import get_logger

logger = get_logger("server.infrastructure.config_storage")
_T = TypeVar("_T")


class ConfigCommitCancelled(Exception):
    """Raised when a config write loses the request-deadline commit race."""


class ConfigCommitGuard:
    """Choose exactly one terminal outcome: cancel before commit or commit once."""

    def __init__(self, *, deadline: float) -> None:
        self._deadline = deadline
        self._lock = threading.Lock()
        self._state = "pending"

    def cancel_if_pending(self) -> bool:
        # A held lock means os.replace has already started and cannot be
        # safely interrupted.  Do not queue another worker just to discover
        # that the commit won the race.
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._state == "pending":
                self._state = "cancelled"
            return self._state == "cancelled"
        finally:
            self._lock.release()

    def commit(self, operation: Callable[[], _T]) -> _T:
        with self._lock:
            if self._state != "pending" or time.monotonic() >= self._deadline:
                if self._state == "pending":
                    self._state = "cancelled"
                raise ConfigCommitCancelled
            self._state = "committing"
            try:
                result = operation()
            except BaseException:
                self._state = "failed"
                raise
            self._state = "committed"
            return result


def _fsync_parent_dir(path: Path) -> None:
    try:
        directory_fd = os.open(path.parent, os.O_DIRECTORY)
    except (AttributeError, OSError):
        return
    try:
        os.fsync(directory_fd)
    except OSError:
        return
    finally:
        os.close(directory_fd)


def fsync_parent_dir(path: Path) -> None:
    _fsync_parent_dir(path)


def cleanup_temp_files(*paths: Path) -> None:
    for temp_file_path in paths:
        try:
            if temp_file_path.exists():
                temp_file_path.unlink()
        except OSError as cleanup_exc:
            logger.warning(
                "Failed to cleanup temp config file {}: {}",
                temp_file_path,
                str(cleanup_exc),
            )


def write_temp_bytes(
    *,
    target: Path,
    payload: bytes,
    prefix: str,
    ensure_parent: bool = False,
) -> Path:
    try:
        if ensure_parent:
            target.parent.mkdir(parents=True, exist_ok=True)
        temp_fd, temp_path = tempfile.mkstemp(
            suffix=".toml",
            prefix=prefix,
            dir=str(target.parent),
        )
    except OSError as exc:
        logger.exception(
            "Failed to create temporary config file: target={}, parent={}, prefix={}, err_type={}, err={}",
            target,
            target.parent,
            prefix,
            type(exc).__name__,
            str(exc),
        )
        raise http_exception(
            status_code=500,
            detail=f"Failed to create temporary file for {target}: {type(exc).__name__}: {exc}",
        ) from exc

    temp_file_path = Path(temp_path)
    try:
        with os.fdopen(temp_fd, "wb") as temp_file:
            temp_file.write(payload)
            temp_file.flush()
            os.fsync(temp_file.fileno())
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.exception(
            "Failed to persist config file: target={}, temp_path={}, stage=write_temp, err_type={}, err={}",
            target,
            temp_file_path,
            type(exc).__name__,
            str(exc),
        )
        cleanup_temp_files(temp_file_path)
        raise http_exception(
            status_code=500,
            detail=f"Failed to persist config file {target} while write_temp: {type(exc).__name__}: {exc}",
        ) from exc
    return temp_file_path


def atomic_write_bytes(
    *,
    target: Path,
    payload: bytes,
    prefix: str,
    commit_guard: ConfigCommitGuard | None = None,
    ensure_parent: bool = False,
) -> None:
    temp_file_path = write_temp_bytes(
        target=target,
        payload=payload,
        prefix=prefix,
        ensure_parent=ensure_parent,
    )
    stage = "replace"
    try:
        if commit_guard is None:
            os.replace(temp_file_path, target)
        else:
            commit_guard.commit(lambda: os.replace(temp_file_path, target))
        stage = "fsync_parent"
        _fsync_parent_dir(target)
    except ConfigCommitCancelled:
        cleanup_temp_files(temp_file_path)
        raise
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        logger.exception(
            "Failed to persist config file: target={}, temp_path={}, stage={}, err_type={}, err={}",
            target,
            temp_file_path,
            stage,
            type(exc).__name__,
            str(exc),
        )
        cleanup_temp_files(temp_file_path)
        raise http_exception(
            status_code=500,
            detail=f"Failed to persist config file {target} while {stage}: {type(exc).__name__}: {exc}",
        ) from exc


def atomic_commit_bytes_batch(
    *,
    writes: list[tuple[Path, bytes, str]],
    commit_guard: ConfigCommitGuard | None = None,
    ensure_parent: bool = False,
) -> None:
    """Atomically stage and replace multiple config files with rollback on partial failure."""
    if not writes:
        return
    if len(writes) == 1:
        dst_path, raw_bytes, prefix = writes[0]
        atomic_write_bytes(
            target=dst_path,
            payload=raw_bytes,
            prefix=prefix,
            commit_guard=commit_guard,
            ensure_parent=ensure_parent,
        )
        return

    staged: list[tuple[Path, Path]] = []
    try:
        for dst_path, raw_bytes, prefix in writes:
            temp_path = write_temp_bytes(
                target=dst_path,
                payload=raw_bytes,
                prefix=prefix,
                ensure_parent=ensure_parent,
            )
            staged.append((temp_path, dst_path))
    except BaseException:
        cleanup_temp_files(*(tmp for tmp, _ in staged))
        raise

    snapshots: list[tuple[Path, bool, bytes | None]] = []
    try:
        for _tmp, dst_path in staged:
            had_existing = dst_path.exists()
            old_bytes = dst_path.read_bytes() if had_existing else None
            snapshots.append((dst_path, had_existing, old_bytes))
    except OSError as exc:
        cleanup_temp_files(*(tmp for tmp, _ in staged))
        raise http_exception(
            status_code=500,
            detail=f"Failed to snapshot existing config files: {exc}",
        ) from exc

    def _commit_all() -> None:
        replaced: list[tuple[Path, bool, bytes | None]] = []
        try:
            for (tmp_path, dst_path), snap in zip(staged, snapshots):
                os.replace(tmp_path, dst_path)
                replaced.append(snap)
        except BaseException:
            for dst_path, had_existing, old_bytes in reversed(replaced):
                rollback_temp: Path | None = None
                try:
                    if had_existing and old_bytes is not None:
                        rollback_temp = write_temp_bytes(
                            target=dst_path,
                            payload=old_bytes,
                            prefix=".rollback_",
                            ensure_parent=ensure_parent,
                        )
                        os.replace(rollback_temp, dst_path)
                        rollback_temp = None
                    else:
                        dst_path.unlink(missing_ok=True)
                except BaseException as rollback_exc:
                    logger.warning(
                        "Failed to rollback {} after batch replace error: {}",
                        dst_path,
                        str(rollback_exc),
                    )
                finally:
                    if rollback_temp is not None:
                        cleanup_temp_files(rollback_temp)
            raise

    try:
        if commit_guard is None:
            _commit_all()
        else:
            commit_guard.commit(_commit_all)
        seen_parents: set[Path] = set()
        for _tmp, dst_path in staged:
            if dst_path.parent not in seen_parents:
                seen_parents.add(dst_path.parent)
                _fsync_parent_dir(dst_path)
    except ConfigCommitCancelled:
        cleanup_temp_files(*(tmp for tmp, _ in staged))
        raise
    except (OSError, RuntimeError, ValueError, TypeError) as exc:
        cleanup_temp_files(*(tmp for tmp, _ in staged))
        raise http_exception(
            status_code=500,
            detail="Failed to persist config files",
        ) from exc


def atomic_write_text(*, target: Path, text: str, prefix: str) -> None:
    atomic_write_bytes(target=target, payload=text.encode("utf-8"), prefix=prefix)
