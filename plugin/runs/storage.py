from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional

from plugin.logging_config import logger

from plugin.settings import (
    BLOB_UPLOAD_MAX_BYTES,
    BLOB_UPLOAD_SESSION_TTL_SECONDS,
    get_blob_store_dir,
)
from plugin.utils.long_path import replace_long


class UploadNotFoundError(RuntimeError):
    """Raised when a finalize targets a missing or expired upload session."""

    def __init__(self, upload_id: str, *, reason: str = "") -> None:
        self.upload_id = upload_id
        super().__init__(f"upload {upload_id} not found: {reason}" if reason else f"upload {upload_id} not found")


@dataclass(frozen=True)
class UploadSession:
    upload_id: str
    run_id: str
    blob_id: str
    filename: Optional[str]
    mime: Optional[str]
    created_at: float
    max_bytes: int
    tmp_path: Path
    final_path: Path


class BlobStore:
    def __init__(
        self,
        base_dir: Path | str | None = None,
        *,
        upload_ttl_seconds: float | None = None,
        blob_ttl_seconds: float | None = None,
        start_janitor: bool = True,
    ) -> None:
        self._lock = threading.Lock()
        self._base_dir: Path | None = (
            Path(base_dir).expanduser().resolve() if base_dir is not None else None
        )
        self._uploads: Dict[str, UploadSession] = {}
        self._blob_to_run: Dict[str, str] = {}
        self._blob_recorded_at: Dict[str, float] = {}
        raw_ttl = (
            BLOB_UPLOAD_SESSION_TTL_SECONDS
            if upload_ttl_seconds is None
            else upload_ttl_seconds
        )
        self._upload_ttl_seconds = max(1.0, float(raw_ttl))
        raw_blob_ttl = self._upload_ttl_seconds if blob_ttl_seconds is None else blob_ttl_seconds
        self._blob_ttl_seconds = max(0.01, float(raw_blob_ttl))
        self._janitor_stop = threading.Event()
        self._janitor_interval_seconds = min(60.0, max(5.0, self._upload_ttl_seconds / 4.0))
        # Resolve base_dir dynamically (via get_blob_store_dir when base_dir is
        # None) and sweep stale orphan files left behind by previous runs.
        try:
            self.cleanup_orphan_files()
        except Exception:
            logger.debug("startup blob orphan sweep failed", exc_info=True)
        self._janitor_thread: Optional[threading.Thread] = None
        if start_janitor:
            self._janitor_thread = threading.Thread(
                target=self._janitor_loop,
                daemon=True,
                name="blob-upload-janitor",
            )
            self._janitor_thread.start()

    @property
    def base_dir(self) -> Path:
        if self._base_dir is not None:
            return self._base_dir
        return get_blob_store_dir()

    def close(self) -> None:
        self._janitor_stop.set()

    def _janitor_loop(self) -> None:
        while not self._janitor_stop.wait(self._janitor_interval_seconds):
            try:
                self.cleanup_expired_uploads()
                self.cleanup_expired_blobs()
                self.cleanup_orphan_files()
            except Exception:
                logger.debug("blob upload janitor error", exc_info=True)

    @staticmethod
    def _is_run_active(run_id: str) -> bool:
        try:
            from plugin.runs.manager import get_run

            rec = get_run(run_id)
            return rec is not None and rec.status in ("queued", "running", "cancel_requested")
        except Exception:
            return False

    def cleanup_orphan_files(self, *, max_age_seconds: float | None = None) -> int:
        """Sweep stale untracked ``.upload`` and ``.blob`` files from the store dir.

        Only regular files (never directories or symlinks) not referenced by an
        active in-memory session and older than ``max_age_seconds`` (defaulting
        to ``self._upload_ttl_seconds``) are removed. Never creates the
        directory if it does not yet exist.
        """
        base = self.base_dir
        if not base.is_dir():
            return 0
        ttl = (
            self._upload_ttl_seconds
            if max_age_seconds is None
            else max(0.0, float(max_age_seconds))
        )
        cutoff = float(time.time()) - ttl
        with self._lock:
            active_ids = set(self._uploads.keys()) | set(self._blob_to_run.keys())

        removed = 0
        try:
            with os.scandir(base) as entries:
                for entry in entries:
                    name = entry.name
                    if not (name.endswith(".upload") or name.endswith(".blob")):
                        continue
                    stem = name.rsplit(".", 1)[0]
                    if stem in active_ids:
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        if st.st_mtime > cutoff:
                            continue
                        os.unlink(entry.path)
                        removed += 1
                    except FileNotFoundError:
                        continue
                    except OSError:
                        logger.warning(
                            "Failed to remove stale orphan blob file {}",
                            entry.path,
                            exc_info=True,
                        )
        except FileNotFoundError:
            return 0
        except OSError:
            logger.debug("Skipping orphan blob scan for {}", base, exc_info=True)
        return removed

    def cleanup_expired_uploads(self) -> int:
        deadline = float(time.time()) - self._upload_ttl_seconds
        expired: list[UploadSession] = []
        with self._lock:
            for upload_id, sess in list(self._uploads.items()):
                if float(sess.created_at) > deadline:
                    continue
                # Skip sessions whose tmp file was recently written to (still active).
                try:
                    if sess.tmp_path.exists() and sess.tmp_path.stat().st_mtime > deadline:
                        continue
                except OSError:
                    pass
                expired.append(sess)
                self._uploads.pop(upload_id, None)
                if self._blob_to_run.get(sess.blob_id) == sess.run_id:
                    self._blob_to_run.pop(sess.blob_id, None)
                    self._blob_recorded_at.pop(sess.blob_id, None)

        for sess in expired:
            for path in (sess.tmp_path, sess.final_path):
                try:
                    if path.exists():
                        path.unlink()
                except FileNotFoundError:
                    pass
                except Exception:
                    logger.warning("Failed to remove expired blob {}: {}", path, sess.upload_id, exc_info=True)
        return len(expired)

    def cleanup_expired_blobs(self, *, max_age_seconds: float | None = None) -> int:
        """Evict finalized blobs whose idle age exceeds TTL for inactive runs."""
        ttl = (
            self._blob_ttl_seconds
            if max_age_seconds is None
            else max(0.0, float(max_age_seconds))
        )
        deadline = float(time.time()) - ttl
        with self._lock:
            candidates = [
                (bid, rid)
                for bid, rid in self._blob_to_run.items()
                if bid not in self._uploads
                and self._blob_recorded_at.get(bid, 0.0) <= deadline
            ]

        base = self.base_dir
        removed = 0
        for bid, rid in candidates:
            if self._is_run_active(rid):
                continue
            final_path = base / f"{bid}.blob"
            try:
                if final_path.exists() and final_path.stat().st_mtime > deadline:
                    continue
            except OSError:
                pass
            with self._lock:
                if bid in self._uploads or self._blob_to_run.get(bid) != rid:
                    continue
                if self._blob_recorded_at.get(bid, 0.0) > deadline:
                    continue
                self._blob_to_run.pop(bid, None)
                self._blob_recorded_at.pop(bid, None)
            try:
                if final_path.exists():
                    final_path.unlink()
                removed += 1
            except FileNotFoundError:
                removed += 1
            except Exception:
                logger.warning("Failed to remove expired finalized blob {}: {}", final_path, bid, exc_info=True)
        return removed

    def release_run_blobs(self, run_id: str) -> int:
        """Release and delete all upload sessions and finalized blobs owned by ``run_id``."""
        rid = str(run_id)
        paths_to_unlink: list[Path] = []
        released_ids: set[str] = set()
        base = self.base_dir
        with self._lock:
            for upload_id, sess in list(self._uploads.items()):
                if sess.run_id == rid:
                    self._uploads.pop(upload_id, None)
                    released_ids.add(sess.blob_id)
                    paths_to_unlink.extend((sess.tmp_path, sess.final_path))
            for bid, owner in list(self._blob_to_run.items()):
                if owner == rid:
                    self._blob_to_run.pop(bid, None)
                    self._blob_recorded_at.pop(bid, None)
                    released_ids.add(bid)
                    paths_to_unlink.append(base / f"{bid}.blob")

        seen_paths: set[Path] = set()
        for path in paths_to_unlink:
            if path in seen_paths:
                continue
            seen_paths.add(path)
            try:
                path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
            except Exception:
                logger.warning("Failed to remove released run blob {} for run {}", path, rid, exc_info=True)
        return len(released_ids)

    def _ensure_dirs(self) -> Path:
        p = self.base_dir
        p.mkdir(parents=True, exist_ok=True)
        return p

    def create_upload(self, *, run_id: str, filename: Optional[str], mime: Optional[str], max_bytes: Optional[int]) -> UploadSession:
        base = self._ensure_dirs()
        upload_id = str(uuid.uuid4())
        blob_id = upload_id
        created_at = float(time.time())
        limit = int(BLOB_UPLOAD_MAX_BYTES)
        if max_bytes is not None:
            try:
                mb = int(max_bytes)
                if mb > 0:
                    limit = min(limit, mb)
            except (ValueError, TypeError) as e:
                raise ValueError(f"invalid max_bytes: {max_bytes}") from e

        tmp_path = base / f"{blob_id}.upload"
        final_path = base / f"{blob_id}.blob"

        sess = UploadSession(
            upload_id=upload_id,
            run_id=str(run_id),
            blob_id=blob_id,
            filename=str(filename) if isinstance(filename, str) and filename else None,
            mime=str(mime) if isinstance(mime, str) and mime else None,
            created_at=created_at,
            max_bytes=limit,
            tmp_path=tmp_path,
            final_path=final_path,
        )
        with self._lock:
            self._uploads[upload_id] = sess
            self._blob_to_run[blob_id] = str(run_id)
        return sess

    def get_upload(self, upload_id: str) -> Optional[UploadSession]:
        with self._lock:
            return self._uploads.get(str(upload_id))

    def finalize_upload(self, upload_id: str) -> UploadSession:
        upload_id = str(upload_id)
        with self._lock:
            sess = self._uploads.get(upload_id)
            if sess is None:
                raise UploadNotFoundError(upload_id, reason="session not found (expired or never created)")
            if sess.final_path.exists():
                if self._uploads.get(upload_id) == sess:
                    self._uploads.pop(upload_id, None)
                self._blob_recorded_at[sess.blob_id] = float(time.time())
                return sess
            if sess.tmp_path.exists():
                replace_long(sess.tmp_path, sess.final_path)
                if self._uploads.get(upload_id) == sess:
                    self._uploads.pop(upload_id, None)
                self._blob_recorded_at[sess.blob_id] = float(time.time())
                return sess
            logger.warning("finalize_upload: both paths missing for upload_id={}", upload_id)
            if self._uploads.get(upload_id) == sess:
                self._uploads.pop(upload_id, None)
            if self._blob_to_run.get(sess.blob_id) == sess.run_id:
                self._blob_to_run.pop(sess.blob_id, None)
                self._blob_recorded_at.pop(sess.blob_id, None)
            raise UploadNotFoundError(upload_id, reason="both tmp and final paths missing")

    def get_blob_path(self, *, run_id: str, blob_id: str) -> Optional[Path]:
        rid = str(run_id)
        bid = str(blob_id)
        with self._lock:
            owner = self._blob_to_run.get(bid)
            if owner == rid:
                self._blob_recorded_at[bid] = float(time.time())
        if owner != rid:
            return None
        base = self._ensure_dirs()
        p = base / f"{bid}.blob"
        if not p.exists():
            return None
        return p


blob_store = BlobStore()
