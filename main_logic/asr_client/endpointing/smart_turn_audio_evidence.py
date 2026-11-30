"""Explicitly opted-in SmartTurn audio evidence capture."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import queue
import re
import secrets
import stat
import threading
import time
import wave
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeAlias

from .smart_turn_reasons import COMPLETE_REASONS


SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV = "NEKO_SMART_TURN_AUDIO_EVIDENCE"
SMART_TURN_AUDIO_EVIDENCE_DIR_ENV = "NEKO_SMART_TURN_AUDIO_EVIDENCE_DIR"
SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV = (
    "NEKO_SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS"
)
SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV = "NEKO_SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES"

_DEFAULT_RELATIVE_DIR = Path("data/smart_turn/audio-evidence")
_SCHEMA = "neko.smart_turn.audio_evidence.v1"
_ENABLED_VALUES = frozenset({"1", "true", "yes", "on"})
_SAMPLE_RATE_HZ = 16_000
_SAMPLE_WIDTH_BYTES = 2
_WAV_HEADER_BYTES = 44
_RUN_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_WAV_NAME_RE = re.compile(r"^turn-\d{4,}\.wav$")
_MAX_CAPTURE_SECONDS = 30
_MAX_CAPTURE_BYTES = _SAMPLE_RATE_HZ * _SAMPLE_WIDTH_BYTES * _MAX_CAPTURE_SECONDS
_DEFAULT_MAX_AGE_SECONDS = 7 * 24 * 3600
_DEFAULT_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_POSIX_DIR_MODE = 0o700
_POSIX_FILE_MODE = 0o600
_ACK_TIMEOUT_SECONDS = 0.05
_Identity: TypeAlias = tuple[int, int, int]


class SmartTurnAudioEvidenceRecorder(Protocol):
    """Narrow contract for opt-in local audio capture."""

    @property
    def enabled(self) -> bool: ...

    def accepted_audio(self, *, identity: _Identity, pcm16: bytes) -> None: ...

    def complete(
        self,
        *,
        identity: _Identity,
        reason: str,
        probability: float | None,
        threshold: float | None,
    ) -> None: ...

    def discard(self) -> None: ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _WriteTurnCommand:
    wav_path: Path
    index_line: str
    pcm16: bytes


@dataclass(frozen=True, slots=True)
class _CloseCommand:
    completed: threading.Event


_WriterCommand: TypeAlias = _WriteTurnCommand | _CloseCommand


class _DisabledSmartTurnAudioEvidenceRecorder:
    @property
    def enabled(self) -> bool:
        return False

    def accepted_audio(self, *, identity: _Identity, pcm16: bytes) -> None:
        del identity, pcm16

    def complete(
        self,
        *,
        identity: _Identity,
        reason: str,
        probability: float | None,
        threshold: float | None,
    ) -> None:
        del identity, reason, probability, threshold

    def discard(self) -> None:
        return None

    async def close(self) -> None:
        return None


_DISABLED_RECORDER = _DisabledSmartTurnAudioEvidenceRecorder()

_ACTIVE_RUN_DIRS_LOCK = threading.Lock()
_ACTIVE_RUN_DIRS_PID = os.getpid()
_ACTIVE_RUN_DIRS: set[Path] = set()
_PENDING_CLOSED_RUN_COMPACTIONS: set[Path] = set()
_ROOT_BUDGET_LOCKS: dict[Path, threading.RLock] = {}


def _reset_active_run_dirs_in_child() -> None:
    global _ACTIVE_RUN_DIRS_LOCK, _ACTIVE_RUN_DIRS_PID, _ACTIVE_RUN_DIRS
    global _PENDING_CLOSED_RUN_COMPACTIONS, _ROOT_BUDGET_LOCKS
    _ACTIVE_RUN_DIRS_LOCK = threading.Lock()
    _ACTIVE_RUN_DIRS_PID = os.getpid()
    _ACTIVE_RUN_DIRS = set()
    _PENDING_CLOSED_RUN_COMPACTIONS = set()
    _ROOT_BUDGET_LOCKS = {}


def _active_run_dirs_lock() -> threading.Lock:
    global _ACTIVE_RUN_DIRS_LOCK, _ACTIVE_RUN_DIRS_PID, _ACTIVE_RUN_DIRS
    global _PENDING_CLOSED_RUN_COMPACTIONS, _ROOT_BUDGET_LOCKS
    if _ACTIVE_RUN_DIRS_PID != os.getpid():
        _ACTIVE_RUN_DIRS_LOCK = threading.Lock()
        _ACTIVE_RUN_DIRS_PID = os.getpid()
        _ACTIVE_RUN_DIRS = set()
        _PENDING_CLOSED_RUN_COMPACTIONS = set()
        _ROOT_BUDGET_LOCKS = {}
    return _ACTIVE_RUN_DIRS_LOCK


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_active_run_dirs_in_child)


def _normalize_run_dir(run_dir: Path) -> Path:
    try:
        return run_dir.resolve()
    except (OSError, RuntimeError):
        return run_dir


def _root_budget_lock(target_root: Path) -> threading.RLock:
    key = _normalize_run_dir(target_root)
    with _active_run_dirs_lock():
        lock = _ROOT_BUDGET_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ROOT_BUDGET_LOCKS[key] = lock
        return lock


def _register_active_run_dir(run_dir: Path) -> Path:
    key = _normalize_run_dir(run_dir)
    with _active_run_dirs_lock():
        _ACTIVE_RUN_DIRS.add(key)
    return key


def _unregister_active_run_dir(key: Path) -> None:
    with _active_run_dirs_lock():
        _ACTIVE_RUN_DIRS.discard(key)


def _is_active_run_dir(run_dir: Path) -> bool:
    key = _normalize_run_dir(run_dir)
    with _active_run_dirs_lock():
        return key in _ACTIVE_RUN_DIRS


def _mark_closed_run_pending_compact(run_dir: Path) -> None:
    key = _normalize_run_dir(run_dir)
    with _active_run_dirs_lock():
        _PENDING_CLOSED_RUN_COMPACTIONS.add(key)


def _clear_closed_run_pending_compact(run_dir: Path) -> None:
    key = _normalize_run_dir(run_dir)
    with _active_run_dirs_lock():
        _PENDING_CLOSED_RUN_COMPACTIONS.discard(key)


def _is_closed_run_pending_compact(run_dir: Path) -> bool:
    key = _normalize_run_dir(run_dir)
    with _active_run_dirs_lock():
        return key in _PENDING_CLOSED_RUN_COMPACTIONS


def _retry_pending_closed_run_compactions(
    target_root: Path,
    *,
    exclude: Path,
) -> None:
    with _active_run_dirs_lock():
        if not _PENDING_CLOSED_RUN_COMPACTIONS:
            return
    with _root_budget_lock(target_root):
        with _active_run_dirs_lock():
            if not _PENDING_CLOSED_RUN_COMPACTIONS:
                return
            snapshot = list(_PENDING_CLOSED_RUN_COMPACTIONS)
        root_key = _normalize_run_dir(target_root)
        exclude_key = _normalize_run_dir(exclude)
        for run_dir in snapshot:
            if run_dir == exclude_key or run_dir.parent != root_key or _is_active_run_dir(run_dir):
                continue
            if not run_dir.exists() or not _is_managed_run_dir(run_dir):
                _clear_closed_run_pending_compact(run_dir)
                continue
            surviving = {p.name for p in _iter_managed_run_wavs(run_dir)}
            if surviving:
                try:
                    orig_latest_mtime: float | None = _run_dir_latest_mtime(run_dir)
                except OSError:
                    orig_latest_mtime = None
                if _compact_index_file(run_dir, keep_wav_names=surviving):
                    _clear_closed_run_pending_compact(run_dir)
                _restore_mtime_not_newer(run_dir / "index.jsonl", orig_latest_mtime)
                _restore_mtime_not_newer(run_dir, orig_latest_mtime)
            else:
                _remove_evidence_run_dir(run_dir)


def _stream_matches_path(stream, path: Path) -> bool:
    if stream is None:
        return False
    try:
        path_stat = os.stat(path)
    except OSError:
        return False
    if os.name == "nt":
        return True
    try:
        fd_stat = os.fstat(stream.fileno())
    except (OSError, ValueError):
        return False
    return (
        fd_stat.st_nlink > 0
        and fd_stat.st_dev == path_stat.st_dev
        and fd_stat.st_ino == path_stat.st_ino
    )


class _WavSmartTurnAudioEvidenceRecorder:
    def __init__(
        self,
        target_root: Path,
        *,
        max_age_seconds: int = _DEFAULT_MAX_AGE_SECONDS,
        max_total_bytes: int = _DEFAULT_MAX_TOTAL_BYTES,
    ) -> None:
        self._target_root = target_root
        self._max_age_seconds = max_age_seconds
        self._max_total_bytes = max_total_bytes
        self._run_id = secrets.token_hex(16)
        self._run_dir = target_root / self._run_id
        self._started_ns = time.monotonic_ns()
        self._started_wall_time = time.time()
        self._sequence = 0
        self._state_lock = threading.Lock()
        self._closed = False
        self._current_identity: _Identity | None = None
        self._current_pcm = bytearray()
        self._current_truncated_prefix = False
        self._commands: queue.SimpleQueue[_WriterCommand] = queue.SimpleQueue()
        self._writer = threading.Thread(
            target=self._writer_loop,
            name="smart-turn-audio-evidence",
            daemon=True,
        )
        self._active_run_key = _register_active_run_dir(self._run_dir)
        try:
            self._writer.start()
        except Exception:
            _unregister_active_run_dir(self._active_run_key)
            raise

    @property
    def enabled(self) -> bool:
        return True

    def accepted_audio(self, *, identity: _Identity, pcm16: bytes) -> None:
        try:
            if not pcm16 or len(pcm16) % _SAMPLE_WIDTH_BYTES:
                return
            with self._state_lock:
                if self._closed:
                    return
                if self._current_identity != identity:
                    self._current_identity = identity
                    self._current_pcm = bytearray()
                    self._current_truncated_prefix = False
                self._current_pcm.extend(pcm16)
                overflow = len(self._current_pcm) - _MAX_CAPTURE_BYTES
                if overflow > 0:
                    trim = overflow + (overflow % _SAMPLE_WIDTH_BYTES)
                    del self._current_pcm[:trim]
                    self._current_truncated_prefix = True
        except Exception:
            return

    def complete(
        self,
        *,
        identity: _Identity,
        reason: str,
        probability: float | None,
        threshold: float | None,
    ) -> None:
        try:
            with self._state_lock:
                if (
                    self._closed
                    or self._current_identity != identity
                    or not self._current_pcm
                ):
                    return
                self._sequence += 1
                sequence = self._sequence
                pcm16 = bytes(self._current_pcm)
                truncated_prefix = self._current_truncated_prefix
                self._current_identity = None
                self._current_pcm = bytearray()
                self._current_truncated_prefix = False

            filename = f"turn-{sequence:04d}.wav"
            wav_path = self._run_dir / filename
            record = {
                "schema": _SCHEMA,
                "run_id": self._run_id,
                "sequence": sequence,
                "elapsed_ms": max(
                    0,
                    (time.monotonic_ns() - self._started_ns) // 1_000_000,
                ),
                "event": "turn_audio",
                "file": filename,
                "sample_rate_hz": _SAMPLE_RATE_HZ,
                "channels": 1,
                "sample_width_bytes": _SAMPLE_WIDTH_BYTES,
                "duration_ms": len(pcm16)
                // (_SAMPLE_RATE_HZ * _SAMPLE_WIDTH_BYTES // 1_000),
                "pcm_sha256": hashlib.sha256(pcm16).hexdigest(),
                "reason": _allowed_value(reason, COMPLETE_REASONS),
                "truncated_prefix": truncated_prefix,
            }
            bounded_probability = _bounded_probability(probability)
            bounded_threshold = _bounded_probability(threshold)
            if bounded_probability is not None:
                record["probability"] = bounded_probability
            if bounded_threshold is not None:
                record["threshold"] = bounded_threshold
            index_line = json.dumps(
                record,
                ensure_ascii=True,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            self._commands.put(_WriteTurnCommand(wav_path, index_line, pcm16))
        except Exception:
            return

    def discard(self) -> None:
        try:
            with self._state_lock:
                self._current_identity = None
                self._current_pcm = bytearray()
                self._current_truncated_prefix = False
        except Exception:
            return

    async def close(self) -> None:
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            completed = threading.Event()
            try:
                self._commands.put(_CloseCommand(completed))
            except Exception:
                return
        try:
            await asyncio.to_thread(completed.wait, _ACK_TIMEOUT_SECONDS)
        except Exception:
            return

    def _writer_loop(self) -> None:
        index_stream = None
        broken = False
        pending_index_compact = False
        pending_quota_cleanup = False
        pending_rollback_wav: Path | None = None
        pending_failed_turn_wav: Path | None = None
        pending_eviction_runs: set[Path] = set()

        def _close_index_stream() -> None:
            nonlocal index_stream
            _close_stream(index_stream)
            index_stream = None

        def _retry_pending_index_compact() -> None:
            nonlocal pending_index_compact
            if not pending_index_compact:
                return
            if not self._run_dir.exists():
                pending_index_compact = False
                return
            _close_index_stream()
            surviving = {p.name for p in _iter_managed_run_wavs(self._run_dir)}
            if _compact_index_file(self._run_dir, keep_wav_names=surviving):
                pending_index_compact = False

        def _cleanup_failed_turn(wav_path: Path, *, compact_index: bool) -> None:
            nonlocal pending_index_compact, pending_failed_turn_wav
            _close_index_stream()
            wav_removed = True
            if wav_path.exists():
                try:
                    wav_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    wav_removed = False
            if wav_removed:
                if pending_failed_turn_wav == wav_path:
                    pending_failed_turn_wav = None
                if compact_index and self._run_dir.exists():
                    surviving = {p.name for p in _iter_managed_run_wavs(self._run_dir)}
                    pending_index_compact = not _compact_index_file(
                        self._run_dir,
                        keep_wav_names=surviving,
                    )
            else:
                pending_failed_turn_wav = wav_path
                if compact_index:
                    pending_index_compact = True

        def _run_quota_enforcement(*, current_wav_path: Path | None) -> None:
            nonlocal pending_index_compact, pending_quota_cleanup, pending_rollback_wav
            incomplete = False

            def _mark_incomplete() -> None:
                nonlocal incomplete
                incomplete = True

            index_ok = _enforce_total_bytes_budget(
                self._target_root,
                current_run_dir=self._run_dir,
                current_wav_path=current_wav_path,
                max_total_bytes=self._max_total_bytes,
                started_wall_time=self._started_wall_time,
                on_before_index_rewrite=_close_index_stream,
                on_quota_incomplete=_mark_incomplete,
                retry_run_dirs=pending_eviction_runs,
            )
            if not index_ok:
                pending_index_compact = True
            if incomplete:
                pending_quota_cleanup = True
                if current_wav_path is not None and current_wav_path.exists():
                    pending_rollback_wav = current_wav_path
                else:
                    pending_rollback_wav = None
            else:
                pending_quota_cleanup = False
                pending_rollback_wav = None
                pending_eviction_runs.clear()

        def _retry_pending_quota_cleanup() -> None:
            if not pending_quota_cleanup or not self._target_root.exists():
                return
            rollback_target = (
                pending_rollback_wav
                if pending_rollback_wav is not None and pending_rollback_wav.exists()
                else None
            )
            _run_quota_enforcement(current_wav_path=rollback_target)

        try:
            while True:
                command = self._commands.get()
                if isinstance(command, _WriteTurnCommand):
                    if broken:
                        continue
                    wav_started = False
                    index_touched = False
                    index_flushed = False
                    try:
                        with _root_budget_lock(self._target_root):
                            try:
                                if self._target_root.exists():
                                    _prune_expired_runs(
                                        self._target_root,
                                        exclude=self._run_dir,
                                        max_age_seconds=self._max_age_seconds,
                                    )
                                    if _prune_expired_current_run_wavs(
                                        self._run_dir,
                                        exclude_wav=command.wav_path,
                                        max_age_seconds=self._max_age_seconds,
                                    ):
                                        pending_index_compact = True
                                    _retry_pending_index_compact()
                                    _retry_pending_quota_cleanup()
                                else:
                                    pending_index_compact = False
                                    pending_quota_cleanup = False
                                    pending_rollback_wav = None
                                    pending_eviction_runs.clear()
                                if pending_quota_cleanup:
                                    continue
                                turn_bytes = (
                                    _WAV_HEADER_BYTES
                                    + len(command.pcm16)
                                    + len((command.index_line + "\n").encode("utf-8"))
                                )
                                retained_index_bytes = (
                                    _file_size_bytes(self._run_dir / "index.jsonl")
                                    if pending_index_compact and self._run_dir.exists()
                                    else 0
                                )
                                if turn_bytes + retained_index_bytes > self._max_total_bytes:
                                    if self._target_root.exists():
                                        _run_quota_enforcement(current_wav_path=None)
                                    continue
                                _ensure_private_dir(self._target_root)
                                _ensure_private_dir(self._run_dir)
                                wav_started = True
                                _write_pcm16_wav(command.wav_path, command.pcm16)
                                index_path = self._run_dir / "index.jsonl"
                                index_touched = True
                                if index_stream is not None and not _stream_matches_path(
                                    index_stream, index_path
                                ):
                                    _close_index_stream()
                                if index_stream is None:
                                    index_stream = _open_private_append_text(index_path)
                                index_stream.write(command.index_line)
                                index_stream.write("\n")
                                index_stream.flush()
                                index_flushed = True
                                _run_quota_enforcement(current_wav_path=command.wav_path)
                            except Exception:
                                broken = True
                                _close_index_stream()
                                if wav_started and not index_flushed:
                                    try:
                                        with _root_budget_lock(self._target_root):
                                            _cleanup_failed_turn(
                                                command.wav_path,
                                                compact_index=index_touched,
                                            )
                                    except Exception:
                                        if command.wav_path.exists():
                                            pending_failed_turn_wav = command.wav_path
                                        if index_touched:
                                            pending_index_compact = True
                                elif index_flushed:
                                    pending_quota_cleanup = True
                                    if command.wav_path.exists():
                                        pending_rollback_wav = command.wav_path
                    except Exception:
                        broken = True
                        _close_index_stream()
                    continue
                if self._target_root.exists():
                    with _root_budget_lock(self._target_root):
                        if pending_failed_turn_wav is not None:
                            try:
                                _cleanup_failed_turn(
                                    pending_failed_turn_wav,
                                    compact_index=True,
                                )
                            except Exception:
                                pass
                        if pending_index_compact:
                            try:
                                _retry_pending_index_compact()
                            except Exception:
                                pass
                        if pending_quota_cleanup:
                            try:
                                _retry_pending_quota_cleanup()
                            except Exception:
                                pass
                        try:
                            _retry_pending_closed_run_compactions(
                                self._target_root,
                                exclude=self._run_dir,
                            )
                        except Exception:
                            pass
                elif pending_index_compact:
                    try:
                        _retry_pending_index_compact()
                    except Exception:
                        pass
                _close_index_stream()
                _unregister_active_run_dir(self._active_run_key)
                command.completed.set()
                return
        finally:
            _close_index_stream()
            _unregister_active_run_dir(self._active_run_key)


def create_smart_turn_audio_evidence_recorder(
    *,
    environ: Mapping[str, str] | None = None,
    repo_root: Path | None = None,
) -> SmartTurnAudioEvidenceRecorder:
    """Create a local WAV recorder only after explicit opt-in."""

    try:
        environment = os.environ if environ is None else environ
        enabled = environment.get(SMART_TURN_AUDIO_EVIDENCE_ENABLED_ENV, "")
        if enabled.strip().casefold() not in _ENABLED_VALUES:
            return _DISABLED_RECORDER

        root = (
            Path(__file__).resolve().parents[3]
            if repo_root is None
            else repo_root.resolve()
        )
        data_root = (root / "data").resolve()
        configured_dir = environment.get(
            SMART_TURN_AUDIO_EVIDENCE_DIR_ENV,
            str(_DEFAULT_RELATIVE_DIR),
        ).strip()
        if not configured_dir:
            configured_dir = str(_DEFAULT_RELATIVE_DIR)
        target_root = Path(configured_dir)
        if not target_root.is_absolute():
            target_root = root / target_root
        target_root = target_root.resolve()
        if target_root == data_root:
            return _DISABLED_RECORDER
        try:
            target_root.relative_to(data_root)
        except ValueError:
            return _DISABLED_RECORDER
        return _WavSmartTurnAudioEvidenceRecorder(
            target_root,
            max_age_seconds=_parse_positive_int(
                environment.get(SMART_TURN_AUDIO_EVIDENCE_MAX_AGE_SECONDS_ENV),
                _DEFAULT_MAX_AGE_SECONDS,
            ),
            max_total_bytes=_parse_positive_int(
                environment.get(SMART_TURN_AUDIO_EVIDENCE_MAX_BYTES_ENV),
                _DEFAULT_MAX_TOTAL_BYTES,
            ),
        )
    except Exception:
        return _DISABLED_RECORDER


def _parse_positive_int(value: str | None, default: int) -> int:
    if value is None:
        return default
    try:
        parsed = int(value.strip())
    except (ValueError, TypeError):
        return default
    return parsed if parsed > 0 else default


def _ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(path, _POSIX_DIR_MODE)


def _open_private_append_text(path: Path):
    if os.name != "nt":
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        fd = os.open(path, flags, _POSIX_FILE_MODE)
        try:
            os.chmod(path, _POSIX_FILE_MODE)
            return os.fdopen(fd, "a", encoding="utf-8", newline="\n")
        except Exception:
            os.close(fd)
            raise
    return path.open("a", encoding="utf-8", newline="\n")


def _write_pcm16_wav(path: Path, pcm16: bytes) -> None:
    if os.name != "nt":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(path, flags, _POSIX_FILE_MODE)
        try:
            os.chmod(path, _POSIX_FILE_MODE)
            fh = os.fdopen(fd, "wb")
        except Exception:
            os.close(fd)
            raise
        with fh:
            with wave.open(fh, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(_SAMPLE_WIDTH_BYTES)
                wav_file.setframerate(_SAMPLE_RATE_HZ)
                wav_file.writeframes(pcm16)
        return
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(_SAMPLE_WIDTH_BYTES)
        wav_file.setframerate(_SAMPLE_RATE_HZ)
        wav_file.writeframes(pcm16)


def _file_size_bytes(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _is_managed_run_dir(entry: Path) -> bool:
    try:
        return bool(_RUN_ID_RE.fullmatch(entry.name)) and not entry.is_symlink() and entry.is_dir()
    except OSError:
        return False


def _is_managed_wav_file(path: Path) -> bool:
    try:
        return bool(_WAV_NAME_RE.fullmatch(path.name)) and not path.is_symlink() and path.is_file()
    except OSError:
        return False


def _iter_managed_run_wavs(run_dir: Path) -> list[Path]:
    wavs: list[Path] = []
    try:
        for candidate in run_dir.iterdir():
            if _is_managed_wav_file(candidate):
                wavs.append(candidate)
    except OSError:
        return wavs
    return wavs


def _iter_managed_run_files(run_dir: Path) -> list[Path]:
    files = _iter_managed_run_wavs(run_dir)
    try:
        index_path = run_dir / "index.jsonl"
        if not index_path.is_symlink() and index_path.is_file():
            files.append(index_path)
    except OSError:
        return files
    return files


def _run_evidence_size_bytes(run_dir: Path) -> int:
    return sum(_file_size_bytes(p) for p in _iter_managed_run_files(run_dir))


def _evidence_total_bytes(target_root: Path) -> int:
    total = 0
    try:
        children = list(target_root.iterdir())
    except OSError:
        return 0
    for entry in children:
        if _is_managed_run_dir(entry):
            total += _run_evidence_size_bytes(entry)
    return total


def _run_dir_latest_mtime(run_dir: Path) -> float:
    latest = run_dir.stat().st_mtime
    for candidate in _iter_managed_run_files(run_dir):
        try:
            mtime = candidate.stat().st_mtime
        except OSError:
            continue
        if mtime > latest:
            latest = mtime
    return latest


def _restore_mtime_not_newer(path: Path, max_mtime: float | None) -> None:
    if max_mtime is None:
        return
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return
        if st.st_mtime > max_mtime:
            if os.utime in os.supports_follow_symlinks:
                os.utime(path, (max_mtime, max_mtime), follow_symlinks=False)
            else:
                os.utime(path, (max_mtime, max_mtime))
    except OSError:
        return


def _remove_evidence_run_dir(run_dir: Path) -> None:
    if not _is_managed_run_dir(run_dir):
        return
    try:
        orig_latest_mtime: float | None = _run_dir_latest_mtime(run_dir)
    except OSError:
        orig_latest_mtime = None
    for wav_file in _iter_managed_run_wavs(run_dir):
        try:
            wav_file.unlink()
        except OSError:
            continue
    surviving_wavs = {p.name for p in _iter_managed_run_wavs(run_dir)}
    index_path = run_dir / "index.jsonl"
    if surviving_wavs:
        if _compact_index_file(run_dir, keep_wav_names=surviving_wavs):
            _clear_closed_run_pending_compact(run_dir)
        else:
            _mark_closed_run_pending_compact(run_dir)
        _restore_mtime_not_newer(index_path, orig_latest_mtime)
        _restore_mtime_not_newer(run_dir, orig_latest_mtime)
        return
    try:
        if not index_path.is_symlink() and index_path.is_file():
            index_path.unlink()
    except OSError:
        pass
    try:
        for tmp_file in run_dir.glob(".index.jsonl.*.tmp"):
            if not tmp_file.is_symlink() and tmp_file.is_file():
                try:
                    tmp_file.unlink()
                except OSError:
                    continue
    except OSError:
        pass
    try:
        run_dir.rmdir()
    except OSError:
        pass
    if not run_dir.exists() or not index_path.exists():
        _clear_closed_run_pending_compact(run_dir)
    else:
        _mark_closed_run_pending_compact(run_dir)
    if run_dir.exists():
        _restore_mtime_not_newer(index_path, orig_latest_mtime)
        _restore_mtime_not_newer(run_dir, orig_latest_mtime)


def _write_private_text_atomic(path: Path, text: str) -> None:
    tmp_path = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(tmp_path, flags, _POSIX_FILE_MODE)
            try:
                os.chmod(tmp_path, _POSIX_FILE_MODE)
                fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
            except Exception:
                os.close(fd)
                raise
            with fh:
                fh.write(text)
                fh.flush()
        else:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
                fh.flush()
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _decode_index_lines(raw_bytes: bytes) -> list[str]:
    if not raw_bytes:
        return []
    chunks = raw_bytes.split(b"\n")
    if raw_bytes.endswith(b"\n"):
        chunks.pop()
    lines: list[str] = []
    for chunk in chunks:
        try:
            lines.append(chunk.rstrip(b"\r").decode("utf-8"))
        except UnicodeDecodeError:
            continue
    return lines


def _read_index_lines(index_path: Path) -> list[str]:
    return _decode_index_lines(index_path.read_bytes())


def _parse_index_entries(
    raw_lines: list[str],
    *,
    keep_wav_names: set[str],
) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            parsed = json.loads(stripped)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            file_name = parsed.get("file")
            if isinstance(file_name, str) and file_name in keep_wav_names:
                entries.append((file_name, stripped))
    return entries


def _filter_index_lines(raw_lines: list[str], *, keep_wav_names: set[str]) -> list[str]:
    return [
        line
        for _, line in _parse_index_entries(raw_lines, keep_wav_names=keep_wav_names)
    ]


def _compact_index_file(
    run_dir: Path,
    *,
    keep_wav_names: set[str],
) -> bool:
    index_path = run_dir / "index.jsonl"
    try:
        if index_path.is_symlink() or not index_path.is_file():
            return True
    except OSError:
        return False
    try:
        raw_bytes = index_path.read_bytes()
    except OSError:
        return False

    raw_lines = _decode_index_lines(raw_bytes)
    kept = _filter_index_lines(raw_lines, keep_wav_names=keep_wav_names)
    content = ("\n".join(kept) + "\n") if kept else ""
    if content.encode("utf-8") == raw_bytes:
        return True
    try:
        _write_private_text_atomic(index_path, content)
    except OSError:
        return False
    return True


def _prune_expired_current_run_wavs(
    run_dir: Path,
    *,
    exclude_wav: Path | None,
    max_age_seconds: int,
) -> bool:
    if not run_dir.exists():
        return False
    now = time.time()
    removed = False
    for wav_file in _iter_managed_run_wavs(run_dir):
        if exclude_wav is not None and wav_file == exclude_wav:
            continue
        try:
            mtime = wav_file.stat().st_mtime
        except OSError:
            continue
        if (now - mtime) > max_age_seconds:
            try:
                wav_file.unlink()
                removed = True
            except OSError:
                continue
    return removed


def _prune_expired_runs(
    target_root: Path,
    *,
    exclude: Path,
    max_age_seconds: int,
) -> None:
    with _root_budget_lock(target_root):
        now = time.time()
        try:
            children = list(target_root.iterdir())
        except OSError:
            return
        for entry in children:
            if entry == exclude or not _is_managed_run_dir(entry) or _is_active_run_dir(entry):
                continue
            try:
                latest_mtime = _run_dir_latest_mtime(entry)
            except OSError:
                continue
            if (now - latest_mtime) > max_age_seconds:
                _remove_evidence_run_dir(entry)
                if entry.exists() and (entry / "index.jsonl").exists():
                    _mark_closed_run_pending_compact(entry)
                continue
            pruned_wav = _prune_expired_current_run_wavs(
                entry,
                exclude_wav=None,
                max_age_seconds=max_age_seconds,
            )
            if pruned_wav or _is_closed_run_pending_compact(entry):
                surviving = {p.name for p in _iter_managed_run_wavs(entry)}
                if surviving:
                    if _compact_index_file(entry, keep_wav_names=surviving):
                        _clear_closed_run_pending_compact(entry)
                    else:
                        _mark_closed_run_pending_compact(entry)
                    _restore_mtime_not_newer(entry / "index.jsonl", latest_mtime)
                    _restore_mtime_not_newer(entry, latest_mtime)
                else:
                    _remove_evidence_run_dir(entry)
                    if entry.exists() and (entry / "index.jsonl").exists():
                        _mark_closed_run_pending_compact(entry)


def _enforce_total_bytes_budget(
    target_root: Path,
    *,
    current_run_dir: Path,
    current_wav_path: Path | None,
    max_total_bytes: int,
    started_wall_time: float | None = None,
    on_before_index_rewrite: Callable[[], None] | None = None,
    on_quota_incomplete: Callable[[], None] | None = None,
    retry_run_dirs: set[Path] | None = None,
) -> bool:
    with _root_budget_lock(target_root):
        total_bytes = _evidence_total_bytes(target_root)
        if total_bytes <= max_total_bytes:
            if retry_run_dirs is not None:
                retry_run_dirs.clear()
            return True

        try:
            other_runs = [
                entry
                for entry in target_root.iterdir()
                if (
                    entry != current_run_dir
                    and _is_managed_run_dir(entry)
                    and not _is_active_run_dir(entry)
                )
            ]
        except OSError:
            other_runs = []

        run_entries: list[tuple[float, str, Path]] = []
        for run_dir in other_runs:
            try:
                latest_mtime = _run_dir_latest_mtime(run_dir)
            except OSError:
                continue
            run_key = _normalize_run_dir(run_dir)
            in_retry = retry_run_dirs is not None and run_key in retry_run_dirs
            if started_wall_time is not None and latest_mtime >= started_wall_time and not in_retry:
                continue
            run_entries.append((latest_mtime, run_dir.name, run_dir))
        run_entries.sort()

        evicted_any_run = False
        run_eviction_failed = False
        for _, _, run_dir in run_entries:
            if total_bytes <= max_total_bytes:
                if retry_run_dirs is not None:
                    retry_run_dirs.clear()
                return True
            run_key = _normalize_run_dir(run_dir)
            before_run_bytes = _run_evidence_size_bytes(run_dir)
            _remove_evidence_run_dir(run_dir)
            surviving_run_files = _iter_managed_run_files(run_dir) if run_dir.exists() else []
            if surviving_run_files:
                run_eviction_failed = True
                if retry_run_dirs is not None:
                    retry_run_dirs.add(run_key)
                after_run_bytes = sum(_file_size_bytes(p) for p in surviving_run_files)
            else:
                if retry_run_dirs is not None:
                    retry_run_dirs.discard(run_key)
                after_run_bytes = 0
            total_bytes = max(0, total_bytes - max(0, before_run_bytes - after_run_bytes))
            evicted_any_run = True

        if total_bytes <= max_total_bytes:
            if retry_run_dirs is not None:
                retry_run_dirs.clear()
            return True
        if evicted_any_run:
            total_bytes = _evidence_total_bytes(target_root)
            if total_bytes <= max_total_bytes:
                if retry_run_dirs is not None:
                    retry_run_dirs.clear()
                return True

        if not current_run_dir.exists():
            if run_eviction_failed and on_quota_incomplete is not None:
                on_quota_incomplete()
            return True

        index_path = current_run_dir / "index.jsonl"
        try:
            index_exists = not index_path.is_symlink() and index_path.is_file()
        except OSError:
            index_exists = False
        index_file_bytes = _file_size_bytes(index_path) if index_exists else 0
        non_index_bytes = max(0, total_bytes - index_file_bytes)

        current_wavs = _iter_managed_run_wavs(current_run_dir)
        surviving_names = {p.name for p in current_wavs}
        raw_lines: list[str] | None = None
        index_read_failed = False
        if index_exists:
            try:
                raw_lines = _read_index_lines(index_path)
            except OSError:
                index_read_failed = True

        wav_index_bytes: dict[str, int] = {}
        if raw_lines is not None:
            for file_name, stripped_line in _parse_index_entries(
                raw_lines,
                keep_wav_names=surviving_names,
            ):
                wav_index_bytes[file_name] = (
                    wav_index_bytes.get(file_name, 0)
                    + len((stripped_line + "\n").encode("utf-8"))
                )
            projected_index_bytes = sum(wav_index_bytes.values())
        else:
            projected_index_bytes = index_file_bytes

        wav_entries: list[tuple[float, str, int, Path]] = []
        for wav_file in current_wavs:
            if current_wav_path is not None and wav_file == current_wav_path:
                continue
            try:
                stat = wav_file.stat()
                wav_entries.append((stat.st_mtime, wav_file.name, stat.st_size, wav_file))
            except OSError:
                continue
        wav_entries.sort()

        deleted_wav = False
        unlink_failed = False
        for _, wav_name, wav_size, wav_file in wav_entries:
            if non_index_bytes + projected_index_bytes <= max_total_bytes:
                break
            try:
                wav_file.unlink()
            except OSError:
                unlink_failed = True
                continue
            deleted_wav = True
            non_index_bytes = max(0, non_index_bytes - wav_size)
            projected_index_bytes = max(
                0, projected_index_bytes - wav_index_bytes.pop(wav_name, 0)
            )
            surviving_names.discard(wav_name)

        rolled_back = False
        rollback_failed = False
        if non_index_bytes + projected_index_bytes > max_total_bytes:
            if current_wav_path is not None and current_wav_path.exists():
                live_total = _evidence_total_bytes(target_root)
                live_index_bytes = _file_size_bytes(index_path) if index_exists else 0
                live_non_index_bytes = max(0, live_total - live_index_bytes)
                if live_non_index_bytes + projected_index_bytes > max_total_bytes:
                    try:
                        current_wav_path.unlink()
                        rolled_back = True
                    except OSError:
                        rollback_failed = True

        index_ok = True
        if index_exists:
            if index_read_failed or raw_lines is None:
                index_ok = False
            else:
                surviving_names = {p.name for p in _iter_managed_run_wavs(current_run_dir)}
                kept = _filter_index_lines(raw_lines, keep_wav_names=surviving_names)
                content = ("\n".join(kept) + "\n") if kept else ""
                encoded_len = len(content.encode("utf-8"))
                if (
                    not deleted_wav
                    and not rolled_back
                    and len(kept) == len(raw_lines)
                    and encoded_len == index_file_bytes
                ):
                    index_ok = True
                else:
                    if on_before_index_rewrite is not None:
                        on_before_index_rewrite()
                    try:
                        _write_private_text_atomic(index_path, content)
                        index_ok = True
                    except OSError:
                        index_ok = False

        quota_incomplete = rollback_failed
        if not quota_incomplete and (run_eviction_failed or unlink_failed or not index_ok):
            if _evidence_total_bytes(target_root) > max_total_bytes:
                quota_incomplete = True

        if quota_incomplete:
            if on_quota_incomplete is not None:
                on_quota_incomplete()
        elif retry_run_dirs is not None:
            retry_run_dirs.clear()

        return index_ok


def _allowed_value(value: str, allowed: frozenset[str]) -> str:
    return value if value in allowed else "unknown"


def _bounded_probability(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric) or not 0.0 <= numeric <= 1.0:
        return None
    return numeric


def _close_stream(stream) -> None:
    if stream is None:
        return
    try:
        stream.close()
    except Exception:
        return
