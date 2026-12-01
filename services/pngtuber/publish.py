"""Serialize package publication and recover interrupted multi-file updates."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import hashlib
import json
import logging
import os
import re
from pathlib import Path
import shutil
import tempfile
import threading
import time
import uuid


logger = logging.getLogger(__name__)
_HELD_LOCKS: set[tuple[str, int]] = set()


@contextmanager
def publication_lock(root: Path, key: str, *, timeout: float = 10.0, immutable: bool = False):
    identity = os.path.normcase(str(root.resolve())) + ":" + key
    owner = (identity, threading.get_ident())
    if owner in _HELD_LOCKS:
        raise BlockingIOError("PNGTuber publication lock is not reentrant")
    name = hashlib.sha256(identity.encode()).hexdigest()
    # Writable shared resources must not depend on either HOME or TEMP.
    # Install targets move during replacement. Keep their stable locks outside
    # the model output directory, which may be copied wholesale into a release.
    anchor = root.parent.parent if key == "install" else root
    if key == "install" and anchor.name == "static" and root.parent.name == "pngtuber":
        anchor = anchor.parent
    mutating = key in {"install", "optional-download"}
    if mutating:
        anchor.mkdir(parents=True, exist_ok=True)
    using_fallback = immutable and not mutating and not anchor.is_dir()
    lock_root = Path.home() / ".cache" / "neko-pngtuber-locks" if using_fallback else anchor / ".neko-pngtuber-locks"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    def open_lock(directory):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("neko-pngtuber-" + name + ".lock")
        if directory.is_symlink() or path.is_symlink():
            raise ValueError("unsafe PNGTuber lock file")
        return os.open(path, flags, 0o600)
    try:
        descriptor = open_lock(lock_root)
    except OSError as error:
        # Only explicitly immutable distribution packs may use a private read-only lock.
        if not immutable or mutating or using_fallback or error.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}:
            raise
        # A denied lock cache does not prove that the resource itself is read-only.
        probe = anchor / (".neko-lock-probe-" + uuid.uuid4().hex)
        try:
            probe_descriptor = os.open(probe, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as probe_error:
            if probe_error.errno not in {errno.EACCES, errno.EPERM, errno.EROFS}:
                raise
            descriptor = open_lock(Path.home() / ".cache" / "neko-pngtuber-locks")
        else:
            try:
                os.close(probe_descriptor)
            finally:
                probe.unlink()
            raise error
    with os.fdopen(descriptor, "r+b") as stream:
        deadline = time.monotonic() + max(0, timeout)
        while True:
            stream.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Timed out waiting for PNGTuber publication lock") from error
                time.sleep(min(0.05, remaining))
        # Never inspect a byte held by another process on Windows.
        stream.seek(0)
        stream.write(b"0")
        stream.truncate(1)
        stream.flush()
        _HELD_LOCKS.add(owner)
        try:
            yield
        finally:
            _HELD_LOCKS.discard(owner)
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def _target(root: Path, name: str) -> Path:
    path = root / name
    path.resolve().relative_to(root.resolve())
    if path.is_symlink() or not (name == "manifest.json" or re.fullmatch(r"yui-chibi-[0-9]{3}\.zip", name)
        or name in {"yui-chibi-source/model.json", "yui-chibi-source/metadata.actions.json", "yui-chibi-source/reviewed-resource-manifest.json"}):
        raise ValueError("invalid package publication target")
    return path


def _write_recovery_journal(journal: Path, entries):
    fd, name = tempfile.mkstemp(prefix="journal-", dir=journal.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(entries, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, journal)
    finally:
        temporary.unlink(missing_ok=True)


def _file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def recover_publication(root: Path):
    transaction = root / ".yui-chibi-publish"
    if transaction.is_symlink():
        raise ValueError("unsafe publication transaction directory")
    journal = transaction / "journal.json"
    if journal.is_file():
        entries = json.loads(journal.read_text(encoding="utf-8"))
        for row in entries:
            if row.get("restored") is True:
                continue
            target = _target(root, row["path"])
            backup = transaction / "old" / row["path"]
            backup.resolve().relative_to(transaction.resolve())
            if row["existed"]:
                target.parent.mkdir(parents=True, exist_ok=True)
                if backup.is_file():
                    row["restore_sha256"] = _file_hash(backup)
                    _write_recovery_journal(journal, entries)
                    os.replace(backup, target)
                elif not row.get("restore_sha256") or not target.is_file() or _file_hash(target) != row["restore_sha256"]:
                    raise ValueError("missing publication recovery backup")
            elif target.exists():
                target.unlink()
            row["restored"] = True
            _write_recovery_journal(journal, entries)
        # Recovery is complete. A later cleanup interruption must not replay missing backups.
        journal.unlink()
    if transaction.exists():
        try:
            shutil.rmtree(transaction)
        except OSError:
            logger.warning("Completed PNGTuber publication cleanup deferred: %s", transaction, exc_info=True)


def publish_files(root: Path, files: dict[str, Path], obsolete: list[str]):
    """Call under publication_lock. Roll back exceptions and recover a killed publish next time."""
    recover_publication(root)
    transaction = root / ".yui-chibi-publish"
    # A new transaction must not mix with disposable leftovers from a completed one.
    if transaction.exists():
        shutil.rmtree(transaction)
    transaction.mkdir()
    entries = []
    try:
        for name in [*files, *obsolete]:
            target = _target(root, name)
            if target.exists() and not target.is_file():
                raise ValueError(f"publication target is not a regular file: {name}")
            row = {"path": name, "existed": target.is_file()}
            entries.append(row)
            if row["existed"]:
                backup = transaction / "old" / name
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
            if name in files:
                candidate = transaction / "new" / name
                candidate.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(files[name], candidate)
        temporary_journal = transaction / "journal.tmp"
        with temporary_journal.open("w", encoding="utf-8") as stream:
            json.dump(entries, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_journal, transaction / "journal.json")
        # The manifest is inserted last by the caller. Other readers use the same lock.
        for name in files:
            target = _target(root, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(transaction / "new" / name, target)
        for name in obsolete:
            _target(root, name).unlink(missing_ok=True)
        # Remove the journal only after successful publication. Leftover backups are disposable.
        (transaction / "journal.json").unlink()
    except BaseException:
        recover_publication(root)
        raise
    finally:
        if transaction.exists() and not (transaction / "journal.json").exists():
            shutil.rmtree(transaction, ignore_errors=True)
