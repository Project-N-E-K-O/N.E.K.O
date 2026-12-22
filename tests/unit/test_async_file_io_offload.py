"""Unit tests verifying blocking file IO is offloaded off the asyncio event loop.

Covers streaming uploads (MMD, VRM, PNGTuber), ZIP import/export/packing (Jukebox,
MMD ZIP, character cards), Live2D motion lip-sync stripping, Workshop file reads,
changelog reads, Watch Together frame/JSON persistence, and the ASYNC230 ruff gate.
"""

from __future__ import annotations

import asyncio
import builtins
import contextlib
import io
import json
import shutil
import sys
import threading
import tomllib
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import UploadFile


class _ChunkedUploadFile:
    """Async UploadFile stub yielding bounded chunks and tracking peak chunk size."""

    def __init__(
        self,
        filename: str,
        chunks: list[bytes],
        *,
        on_read: callable | None = None,
    ) -> None:
        self.filename = filename
        self._chunks = list(chunks)
        self._on_read = on_read
        self.closed = False
        self.read_sizes: list[int] = []

    async def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        if self._on_read is not None:
            await self._on_read(len(self.read_sizes))
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    async def close(self) -> None:
        self.closed = True


def _record_open_threads(target_substring: str | None = None):
    """Patch builtins.open to record threads opening matching paths."""
    threads: list[tuple[str, threading.Thread]] = []
    real_open = builtins.open

    def tracked_open(file, *args, **kwargs):
        path_str = str(file)
        if target_substring is None or target_substring in path_str:
            threads.append((path_str, threading.current_thread()))
        return real_open(file, *args, **kwargs)

    return threads, patch.object(builtins, "open", tracked_open)


@pytest.mark.asyncio
async def test_mmd_streaming_upload_offloads_disk_io_and_preserves_xb(tmp_path):
    from main_routers import mmd_router

    loop_thread = threading.current_thread()
    target_dir = tmp_path / "mmd"
    target_dir.mkdir()
    write_threads: list[threading.Thread] = []
    open_threads: list[threading.Thread] = []
    close_threads: list[threading.Thread] = []
    real_open = builtins.open

    class _TrackedFile:
        def __init__(self, fh):
            self._fh = fh

        def write(self, data):
            write_threads.append(threading.current_thread())
            return self._fh.write(data)

        def close(self):
            close_threads.append(threading.current_thread())
            return self._fh.close()

    def tracking_open(path, mode="r", *args, **kwargs):
        fh = real_open(path, mode, *args, **kwargs)
        if str(path) == str(target_dir / "model.pmx"):
            open_threads.append(threading.current_thread())
            return _TrackedFile(fh)
        return fh

    upload = _ChunkedUploadFile("model.pmx", [b"abc", b"def", b"ghi"])
    with patch.object(builtins, "open", tracking_open):
        resp = await mmd_router._handle_mmd_file_upload(
            upload, target_dir, mmd_router.ALLOWED_MODEL_EXTENSIONS, "MMD"
        )

    assert resp.status_code == 200
    assert upload.closed is True
    assert all(s == mmd_router.CHUNK_SIZE for s in upload.read_sizes)
    assert (target_dir / "model.pmx").read_bytes() == b"abcdefghi"
    assert len(open_threads) == 1 and open_threads[0] is not loop_thread
    assert len(write_threads) == 3 and all(t is not loop_thread for t in write_threads)
    assert len(close_threads) == 1 and close_threads[0] is not loop_thread

    # Atomic 'xb': conflicting upload must fail with 400 and keep the original file intact.
    conflict = _ChunkedUploadFile("model.pmx", [b"overwrite"])
    resp_conflict = await mmd_router._handle_mmd_file_upload(
        conflict, target_dir, mmd_router.ALLOWED_MODEL_EXTENSIONS, "MMD"
    )
    assert resp_conflict.status_code == 400
    assert conflict.closed is True
    assert (target_dir / "model.pmx").read_bytes() == b"abcdefghi"


@pytest.mark.asyncio
async def test_mmd_streaming_upload_oversize_and_cancel_cleanup(tmp_path, monkeypatch):
    from main_routers import mmd_router

    target_dir = tmp_path / "mmd"
    target_dir.mkdir()
    monkeypatch.setattr(mmd_router, "MAX_FILE_SIZE", 5)

    # Oversized upload must close the handle first and unlink the partial file on disk.
    oversized = _ChunkedUploadFile("big.pmx", [b"1234", b"5678"])
    resp = await mmd_router._handle_mmd_file_upload(
        oversized, target_dir, mmd_router.ALLOWED_MODEL_EXTENSIONS, "MMD"
    )
    assert resp.status_code == 400
    assert oversized.closed is True
    assert not (target_dir / "big.pmx").exists()

    # Mid-write cancellation must wait for the active worker write to finish, close the
    # handle, remove the partial file, and re-raise CancelledError.
    monkeypatch.setattr(mmd_router, "MAX_FILE_SIZE", 1024)
    opened_handles: list = []
    write_started = threading.Event()
    write_release = threading.Event()
    write_finished = threading.Event()
    close_started = threading.Event()
    close_release = threading.Event()
    handle_events: list[str] = []
    real_open = builtins.open

    class _SlowWriteFile:
        def __init__(self, fh):
            self._fh = fh
            opened_handles.append(fh)

        def write(self, data):
            write_started.set()
            assert write_release.wait(5)
            try:
                return self._fh.write(data)
            finally:
                handle_events.append("write_done")
                write_finished.set()

        def close(self):
            close_started.set()
            assert close_release.wait(5)
            result = self._fh.close()
            handle_events.append("close")
            return result

    def slow_open(path, mode="r", *args, **kwargs):
        fh = real_open(path, mode, *args, **kwargs)
        if str(path) == str(target_dir / "cancel.pmx"):
            return _SlowWriteFile(fh)
        return fh

    upload = _ChunkedUploadFile("cancel.pmx", [b"chunk1", b"chunk2"])
    with patch.object(builtins, "open", slow_open):
        task = asyncio.create_task(
            mmd_router._handle_mmd_file_upload(
                upload, target_dir, mmd_router.ALLOWED_MODEL_EXTENSIONS, "MMD"
            )
        )
        try:
            assert await asyncio.to_thread(write_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            write_release.set()
            assert await asyncio.to_thread(close_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            assert "close" not in handle_events
            assert opened_handles[0].closed is False
            close_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            handle_events.append("task_done")
        finally:
            write_release.set()
            close_release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task

    assert write_finished.is_set()
    assert len(opened_handles) == 1 and opened_handles[0].closed is True
    assert handle_events == ["write_done", "close", "task_done"]
    assert handle_events.index("close") < handle_events.index("task_done")
    assert upload.closed is True
    assert not (target_dir / "cancel.pmx").exists()


@pytest.mark.asyncio
async def test_vrm_streaming_upload_offloads_disk_io_and_cleans_up_on_oversize(tmp_path, monkeypatch):
    from main_routers import vrm_router

    loop_thread = threading.current_thread()
    target_dir = tmp_path / "vrm"
    target_dir.mkdir()
    anim_dir = target_dir / "animation"
    anim_dir.mkdir()

    threads, open_patch = _record_open_threads("dance.vrma")
    upload = _ChunkedUploadFile("dance.vrma", [b"vrm1", b"vrm2"])
    with open_patch:
        resp = await vrm_router._handle_vrm_file_upload(
            upload, target_dir, ".vrma", "VRM animation", "animation"
        )

    assert resp.status_code == 200
    assert upload.closed is True
    assert (anim_dir / "dance.vrma").read_bytes() == b"vrm1vrm2"
    assert len(threads) == 1 and threads[0][1] is not loop_thread

    # Atomic 'xb': conflicting upload must return 400 and preserve existing file.
    conflict = _ChunkedUploadFile("dance.vrma", [b"overwrite"])
    resp_conflict = await vrm_router._handle_vrm_file_upload(
        conflict, target_dir, ".vrma", "VRM animation", "animation"
    )
    assert resp_conflict.status_code == 400
    assert conflict.closed is True
    assert (anim_dir / "dance.vrma").read_bytes() == b"vrm1vrm2"

    # Oversize must close and remove partial file.
    monkeypatch.setattr(vrm_router, "MAX_FILE_SIZE", 4)
    oversized = _ChunkedUploadFile("huge.vrma", [b"123", b"456"])
    resp_large = await vrm_router._handle_vrm_file_upload(
        oversized, target_dir, ".vrma", "VRM animation", "animation"
    )
    assert resp_large.status_code == 400
    assert oversized.closed is True
    assert not (anim_dir / "huge.vrma").exists()

    # Mid-write cancellation must retire write, close handle, and delete partial file.
    monkeypatch.setattr(vrm_router, "MAX_FILE_SIZE", 1024)
    opened_handles: list = []
    write_started = threading.Event()
    write_release = threading.Event()
    write_finished = threading.Event()
    close_started = threading.Event()
    close_release = threading.Event()
    handle_events: list[str] = []
    real_open = builtins.open

    class _SlowVrmFile:
        def __init__(self, fh):
            self._fh = fh
            opened_handles.append(fh)

        def write(self, data):
            write_started.set()
            assert write_release.wait(5)
            try:
                return self._fh.write(data)
            finally:
                handle_events.append("write_done")
                write_finished.set()

        def close(self):
            close_started.set()
            assert close_release.wait(5)
            result = self._fh.close()
            handle_events.append("close")
            return result

    def slow_open(path, mode="r", *args, **kwargs):
        fh = real_open(path, mode, *args, **kwargs)
        if str(path) == str(anim_dir / "cancel.vrma"):
            return _SlowVrmFile(fh)
        return fh

    cancelled_upload = _ChunkedUploadFile("cancel.vrma", [b"c1", b"c2"])
    with patch.object(builtins, "open", slow_open):
        task = asyncio.create_task(
            vrm_router._handle_vrm_file_upload(
                cancelled_upload, target_dir, ".vrma", "VRM animation", "animation"
            )
        )
        try:
            assert await asyncio.to_thread(write_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            write_release.set()
            assert await asyncio.to_thread(close_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            assert "close" not in handle_events
            assert opened_handles[0].closed is False
            close_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            handle_events.append("task_done")
        finally:
            write_release.set()
            close_release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task

    assert write_finished.is_set()
    assert len(opened_handles) == 1 and opened_handles[0].closed is True
    assert handle_events == ["write_done", "close", "task_done"]
    assert handle_events.index("close") < handle_events.index("task_done")
    assert cancelled_upload.closed is True
    assert not (anim_dir / "cancel.vrma").exists()


@pytest.mark.asyncio
async def test_mmd_zip_upload_offloads_temp_write_and_zip_extraction(tmp_path, monkeypatch):
    from main_routers import mmd_router

    loop_thread = threading.current_thread()
    mmd_dir = tmp_path / "user_mmd"
    mmd_dir.mkdir()
    cm = SimpleNamespace(mmd_dir=mmd_dir, ensure_mmd_directory=lambda: True)
    monkeypatch.setattr(mmd_router, "get_config_manager", lambda: cm)
    monkeypatch.setattr(mmd_router, "_ensure_mmd_directory", lambda _cm: mmd_dir)

    from services.model_workshop import runtime as workshop_runtime
    monkeypatch.setattr(workshop_runtime, "reject_managed_upload", lambda *_args, **_kwargs: None)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hero/hero.pmx", b"pmx-bytes")
        zf.writestr("hero/tex.png", b"png-bytes")
    raw_zip = buf.getvalue()

    zip_threads: list[threading.Thread] = []
    real_zip_init = zipfile.ZipFile.__init__

    def tracked_zip_init(self, *args, **kwargs):
        zip_threads.append(threading.current_thread())
        return real_zip_init(self, *args, **kwargs)

    upload = _ChunkedUploadFile("hero.zip", [raw_zip[:20], raw_zip[20:]])
    with patch.object(zipfile.ZipFile, "__init__", tracked_zip_init):
        resp = await mmd_router.upload_mmd_zip(upload)

    assert resp.status_code == 200
    assert upload.closed is True
    assert (mmd_dir / "hero" / "hero.pmx").read_bytes() == b"pmx-bytes"
    assert len(zip_threads) >= 2
    assert all(t is not loop_thread for t in zip_threads)


@pytest.mark.asyncio
async def test_pngtuber_upload_offloads_streaming_write_import_and_finalize(tmp_path, monkeypatch):
    from main_routers import pngtuber_router

    loop_thread = threading.current_thread()
    cm = SimpleNamespace(
        pngtuber_dir=tmp_path,
        ensure_pngtuber_directory=lambda: True,
    )
    monkeypatch.setattr(pngtuber_router, "get_config_manager", lambda: cm)

    import_threads: list[threading.Thread] = []

    def fake_import(package_dir, fallback_model_name):
        import_threads.append(threading.current_thread())
        (package_dir / "idle.png").write_bytes(b"png")
        return SimpleNamespace(
            source_format="pngtube_remix_pngremix",
            model_name=fallback_model_name,
            model_json={
                "name": fallback_model_name,
                "model_type": "pngtuber",
                "pngtuber": {
                    "idle_image": "idle.png",
                    "talking_image": "idle.png",
                },
            },
            warnings=[],
            message="ok",
        )

    monkeypatch.setattr(pngtuber_router, "import_pngtuber_package", fake_import)

    open_threads, open_patch = _record_open_threads()
    upload = _ChunkedUploadFile("neko.pngRemix", [b"part1", b"part2"])
    with open_patch:
        resp = await pngtuber_router.upload_pngtuber_model([upload])

    assert resp.status_code == 200
    assert upload.closed is True
    assert (tmp_path / "neko" / "model.json").is_file()
    upload_opens = [t for p, t in open_threads if p.endswith("neko.pngRemix")]
    model_json_opens = [t for p, t in open_threads if p.endswith("model.json")]
    assert len(upload_opens) == 1 and upload_opens[0] is not loop_thread
    assert len(import_threads) == 1 and import_threads[0] is not loop_thread
    assert len(model_json_opens) >= 1 and all(t is not loop_thread for t in model_json_opens)

    # Oversized single file must close handle and remove staging dir cleanly.
    monkeypatch.setattr(pngtuber_router, "MAX_FILE_SIZE", 4)
    big_upload = _ChunkedUploadFile("big.pngRemix", [b"123", b"456"])
    resp_big = await pngtuber_router.upload_pngtuber_model([big_upload])
    assert resp_big.status_code == 400
    assert big_upload.closed is True
    assert list(tmp_path.glob(".*.uploading")) == []

    # Mid-write cancellation must retire write, close handle, and remove .uploading dir.
    monkeypatch.setattr(pngtuber_router, "MAX_FILE_SIZE", 1024)
    opened_handles: list = []
    write_started = threading.Event()
    write_release = threading.Event()
    write_finished = threading.Event()
    close_started = threading.Event()
    close_release = threading.Event()
    handle_events: list[str] = []
    real_open = builtins.open

    class _SlowPngtuberFile:
        def __init__(self, fh):
            self._fh = fh
            opened_handles.append(fh)

        def write(self, data):
            write_started.set()
            assert write_release.wait(5)
            try:
                return self._fh.write(data)
            finally:
                handle_events.append("write_done")
                write_finished.set()

        def close(self):
            close_started.set()
            assert close_release.wait(5)
            result = self._fh.close()
            handle_events.append("close")
            return result

    def slow_open(path, mode="r", *args, **kwargs):
        fh = real_open(path, mode, *args, **kwargs)
        if str(path).endswith("cancel.pngRemix"):
            return _SlowPngtuberFile(fh)
        return fh

    cancel_upload = _ChunkedUploadFile("cancel.pngRemix", [b"c1", b"c2"])
    with patch.object(builtins, "open", slow_open):
        task = asyncio.create_task(pngtuber_router.upload_pngtuber_model([cancel_upload]))
        try:
            assert await asyncio.to_thread(write_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            write_release.set()
            assert await asyncio.to_thread(close_started.wait, 5)
            task.cancel()
            await asyncio.sleep(0.02)
            assert not task.done()
            assert "close" not in handle_events
            assert opened_handles[0].closed is False
            close_release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            handle_events.append("task_done")
        finally:
            write_release.set()
            close_release.set()
            if not task.done():
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task

    assert write_finished.is_set()
    assert len(opened_handles) == 1 and opened_handles[0].closed is True
    assert handle_events == ["write_done", "close", "task_done"]
    assert handle_events.index("close") < handle_events.index("task_done")
    assert cancel_upload.closed is True
    assert list(tmp_path.glob(".*.uploading")) == []


@pytest.mark.asyncio
async def test_pngtuber_overlapping_same_name_uploads_isolate_staging_and_serialize_publish(
    tmp_path, monkeypatch
):
    """Concurrent same-name PNGTuber uploads must not mix staging dirs or overwrite each other."""
    from main_routers import pngtuber_router

    cm = SimpleNamespace(
        pngtuber_dir=tmp_path,
        ensure_pngtuber_directory=lambda: True,
    )
    monkeypatch.setattr(pngtuber_router, "get_config_manager", lambda: cm)

    first_in_import = threading.Event()
    release_first = threading.Event()
    staging_dirs: list[Path] = []
    call_lock = threading.Lock()

    def fake_import(package_dir: Path, fallback_model_name: str):
        with call_lock:
            staging_dirs.append(package_dir)
            is_first = len(staging_dirs) == 1
        raw = (package_dir / "cat.pngRemix").read_bytes()
        tag = raw.decode("utf-8")
        if is_first:
            first_in_import.set()
            assert release_first.wait(5)
        (package_dir / "idle.png").write_bytes(f"img-{tag}".encode("utf-8"))
        return SimpleNamespace(
            source_format="pngtube_remix_pngremix",
            model_name=fallback_model_name,
            model_json={
                "name": f"cat-{tag}",
                "model_type": "pngtuber",
                "pngtuber": {
                    "idle_image": "idle.png",
                    "talking_image": "idle.png",
                },
            },
            warnings=[],
            message="ok",
        )

    monkeypatch.setattr(pngtuber_router, "import_pngtuber_package", fake_import)

    task_a = asyncio.create_task(
        pngtuber_router.upload_pngtuber_model([_ChunkedUploadFile("cat.pngRemix", [b"A"])])
    )
    assert await asyncio.to_thread(first_in_import.wait, 5)

    # While request A is paused in import, request B uploads the exact same name and finishes first.
    resp_b = await pngtuber_router.upload_pngtuber_model([_ChunkedUploadFile("cat.pngRemix", [b"B"])])
    release_first.set()
    resp_a = await task_a

    assert len(staging_dirs) == 2
    assert staging_dirs[0] != staging_dirs[1]
    assert all(len(d.name) <= 32 and d.name.startswith(".") for d in staging_dirs)
    assert resp_b.status_code == 200
    assert resp_a.status_code == 400
    # Published directory must belong solely to winner B with no mixed files from A.
    published_model = json.loads((tmp_path / "cat" / "model.json").read_text(encoding="utf-8"))
    assert published_model["name"] == "cat-B"
    assert (tmp_path / "cat" / "idle.png").read_bytes() == b"img-B"
    assert (tmp_path / "cat" / "cat.pngRemix").read_bytes() == b"B"
    assert list(tmp_path.glob(".*.uploading")) == []


@pytest.mark.asyncio
async def test_pngtuber_overlapping_publish_race_returns_400_without_overwriting(
    tmp_path, monkeypatch
):
    """If two uploads both pass the pre-check, the late publisher must get 400 and clean up."""
    from main_routers import pngtuber_router

    cm = SimpleNamespace(
        pngtuber_dir=tmp_path,
        ensure_pngtuber_directory=lambda: True,
    )
    monkeypatch.setattr(pngtuber_router, "get_config_manager", lambda: cm)

    def fake_import(package_dir: Path, fallback_model_name: str):
        tag = (package_dir / "race.pngRemix").read_bytes().decode("utf-8")
        (package_dir / "idle.png").write_bytes(f"img-{tag}".encode("utf-8"))
        return SimpleNamespace(
            source_format="pngtube_remix_pngremix",
            model_name=fallback_model_name,
            model_json={
                "name": f"race-{tag}",
                "model_type": "pngtuber",
                "pngtuber": {
                    "idle_image": "idle.png",
                    "talking_image": "idle.png",
                },
            },
            warnings=[],
            message="ok",
        )

    monkeypatch.setattr(pngtuber_router, "import_pngtuber_package", fake_import)

    first_dumping = threading.Event()
    release_first_dump = threading.Event()
    real_dump = json.dump

    def staged_dump(obj, fp, *args, **kwargs):
        real_dump(obj, fp, *args, **kwargs)
        if obj.get("name") == "race-A":
            first_dumping.set()
            assert release_first_dump.wait(5)

    monkeypatch.setattr(pngtuber_router.json, "dump", staged_dump)

    task_a = asyncio.create_task(
        pngtuber_router.upload_pngtuber_model([_ChunkedUploadFile("race.pngRemix", [b"A"])])
    )
    assert await asyncio.to_thread(first_dumping.wait, 5)

    # Request B runs through pre-check and publishes while A is already inside _finalize_pngtuber_model.
    resp_b = await pngtuber_router.upload_pngtuber_model([_ChunkedUploadFile("race.pngRemix", [b"B"])])
    release_first_dump.set()
    resp_a = await task_a

    assert resp_b.status_code == 200
    assert resp_a.status_code == 400
    published = json.loads((tmp_path / "race" / "model.json").read_text(encoding="utf-8"))
    assert published["name"] == "race-B"
    assert (tmp_path / "race" / "idle.png").read_bytes() == b"img-B"
    assert list(tmp_path.glob(".*.uploading")) == []


@pytest.mark.asyncio
async def test_pngtuber_stale_staging_sweep_and_cancel_during_file_close(tmp_path, monkeypatch):
    """Stale abandoned staging dirs are swept while active/fresh/other dirs survive; close cancel still cleans staging."""
    import os
    import time
    from main_routers import pngtuber_router

    stale_dir = tmp_path / ".0123456789abcdef.uploading"
    stale_dir.mkdir()
    (stale_dir / "leftover.bin").write_bytes(b"stale")
    old_ts = time.time() - (pngtuber_router._STALE_UPLOAD_STAGING_AGE_SECONDS + 120)
    os.utime(stale_dir, (old_ts, old_ts))

    fresh_dir = tmp_path / ".fedcba9876543210.uploading"
    fresh_dir.mkdir()
    (fresh_dir / "recent.bin").write_bytes(b"fresh")

    active_dir = tmp_path / ".abcdef0123456789.uploading"
    active_dir.mkdir()
    os.utime(active_dir, (old_ts, old_ts))

    other_dot_dir = tmp_path / ".custom_keep"
    other_dot_dir.mkdir()
    os.utime(other_dot_dir, (old_ts, old_ts))

    with pngtuber_router._PNGTUBER_PUBLISH_LOCK:
        pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS.add(active_dir.resolve())
    try:
        pngtuber_router._cleanup_stale_upload_staging_dirs(tmp_path)
    finally:
        with pngtuber_router._PNGTUBER_PUBLISH_LOCK:
            pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS.discard(active_dir.resolve())

    assert not stale_dir.exists()
    assert fresh_dir.exists()
    assert active_dir.exists()
    assert other_dot_dir.exists()

    # Even if file.close() raises CancelledError in finally, staging dir must already be cleaned up,
    # and upload_pngtuber_model itself must trigger stale-staging reclamation on entry.
    clean_root = tmp_path / "close_cancel"
    clean_root.mkdir()
    abandoned = clean_root / ".1122334455667788.uploading"
    abandoned.mkdir()
    (abandoned / "orphan.bin").write_bytes(b"orphan")
    os.utime(abandoned, (old_ts, old_ts))
    legacy_abandoned = clean_root / ".too_big.uploading"
    legacy_abandoned.mkdir()
    (legacy_abandoned / "legacy.bin").write_bytes(b"legacy")
    unrelated_legacy = clean_root / ".other_model.uploading"
    unrelated_legacy.mkdir()
    (unrelated_legacy / "keep.bin").write_bytes(b"keep")
    os.utime(unrelated_legacy, (old_ts, old_ts))
    cm = SimpleNamespace(
        pngtuber_dir=clean_root,
        ensure_pngtuber_directory=lambda: True,
    )
    monkeypatch.setattr(pngtuber_router, "get_config_manager", lambda: cm)
    monkeypatch.setattr(pngtuber_router, "MAX_FILE_SIZE", 4)

    close_entered = False

    class _CancelOnCloseUpload(_ChunkedUploadFile):
        async def close(self) -> None:
            nonlocal close_entered
            close_entered = True
            # Staging dir and active reservation must already be cleared before file.close() runs.
            assert [p.name for p in clean_root.glob(".*.uploading")] == [".other_model.uploading"]
            assert not any(
                p.parent == clean_root.resolve()
                for p in pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS
            )
            raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        await pngtuber_router.upload_pngtuber_model(
            [_CancelOnCloseUpload("too_big.pngRemix", [b"123", b"456"])]
        )

    assert close_entered is True
    assert not abandoned.exists()
    assert not legacy_abandoned.exists()
    assert unrelated_legacy.exists()
    assert [p.name for p in clean_root.glob(".*.uploading")] == [".other_model.uploading"]
    assert not any(p.parent == clean_root.resolve() for p in pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS)


@pytest.mark.asyncio
async def test_pngtuber_cancel_during_model_json_write_skips_publish_and_preserves_collision_reservation(
    tmp_path, monkeypatch
):
    """Cancellation during staging model.json write must not rename/publish, and token collision keeps active set."""
    from main_routers import pngtuber_router

    # 1. Token collision in _create_upload_staging_dir must not discard another request's active reservation.
    colliding = tmp_path / ".aaaaaaaaaaaaaaaa.uploading"
    colliding.mkdir()
    with pngtuber_router._PNGTUBER_PUBLISH_LOCK:
        pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS.add(colliding.resolve())
    tokens = iter(["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"])
    monkeypatch.setattr(pngtuber_router.secrets, "token_hex", lambda _n: next(tokens))
    try:
        allocated = pngtuber_router._create_upload_staging_dir(tmp_path)
        assert allocated.name == ".bbbbbbbbbbbbbbbb.uploading"
        assert colliding.resolve() in pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS
        pngtuber_router._discard_upload_staging_dir(allocated)
        assert colliding.resolve() in pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS
    finally:
        with pngtuber_router._PNGTUBER_PUBLISH_LOCK:
            pngtuber_router._ACTIVE_UPLOAD_STAGING_DIRS.discard(colliding.resolve())
        shutil.rmtree(colliding, ignore_errors=True)

    # 2. Cancelling during model.json write must skip rename so target_dir stays unpublished and retryable.
    monkeypatch.undo()
    pub_root = tmp_path / "cancel_before_publish"
    pub_root.mkdir()
    cm = SimpleNamespace(
        pngtuber_dir=pub_root,
        ensure_pngtuber_directory=lambda: True,
    )
    monkeypatch.setattr(pngtuber_router, "get_config_manager", lambda: cm)

    def fake_import(package_dir: Path, fallback_model_name: str):
        (package_dir / "idle.png").write_bytes(b"img")
        return SimpleNamespace(
            source_format="pngtube_remix_pngremix",
            model_name=fallback_model_name,
            model_json={
                "name": fallback_model_name,
                "model_type": "pngtuber",
                "pngtuber": {"idle_image": "idle.png", "talking_image": "idle.png"},
            },
            warnings=[],
            message="ok",
        )

    monkeypatch.setattr(pngtuber_router, "import_pngtuber_package", fake_import)

    dump_started = threading.Event()
    dump_release = threading.Event()
    real_dump = json.dump

    def slow_dump(obj, fp, *args, **kwargs):
        dump_started.set()
        assert dump_release.wait(5)
        return real_dump(obj, fp, *args, **kwargs)

    monkeypatch.setattr(pngtuber_router.json, "dump", slow_dump)

    task = asyncio.create_task(
        pngtuber_router.upload_pngtuber_model([_ChunkedUploadFile("retryable.pngRemix", [b"ok"])])
    )
    assert await asyncio.to_thread(dump_started.wait, 5)
    task.cancel()
    await asyncio.sleep(0.02)
    assert not task.done()
    dump_release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not (pub_root / "retryable").exists()
    assert list(pub_root.glob(".*.uploading")) == []


@pytest.mark.asyncio
async def test_jukebox_export_import_pack_offload_zip_and_open(tmp_path, monkeypatch):
    from main_routers import jukebox_router

    loop_thread = threading.current_thread()
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir()
    cm = SimpleNamespace(app_docs_dir=docs_dir)
    monkeypatch.setattr(jukebox_router, "get_config_manager", lambda: cm)

    cfg = jukebox_router.JukeboxConfig(cm)
    (cfg.songs_dir / "s1.mp3").write_bytes(b"mp3-bytes")
    cfg.data["songs"]["s1"] = {
        "id": "s1",
        "name": "Song 1",
        "audio": "songs/s1.mp3",
        "audioMd5": "d41d8cd98f00b204e9800998ecf8427e",
        "visible": True,
    }
    cfg.save()

    zip_threads: list[threading.Thread] = []
    real_zip_init = zipfile.ZipFile.__init__

    def tracked_zip_init(self, *args, **kwargs):
        zip_threads.append(threading.current_thread())
        return real_zip_init(self, *args, **kwargs)

    # 1. export_config
    with patch.object(zipfile.ZipFile, "__init__", tracked_zip_init):
        export_resp = await jukebox_router.export_config(
            songIds=None, actionIds=None, includeHidden=True
        )
        exported_bytes = b"".join([chunk async for chunk in export_resp.body_iterator])
        if export_resp.background is not None:
            await export_resp.background()

    assert len(exported_bytes) > 0
    assert len(zip_threads) == 1 and zip_threads[0] is not loop_thread

    # 2. import_config
    zip_threads.clear()
    with patch.object(zipfile.ZipFile, "__init__", tracked_zip_init):
        import_result = await jukebox_router.import_config(
            UploadFile(filename="export.zip", file=io.BytesIO(exported_bytes))
        )
    assert import_result["success"] is True
    assert len(zip_threads) == 1 and zip_threads[0] is not loop_thread

    # 3. pack_folder
    zip_threads.clear()
    with patch.object(zipfile.ZipFile, "__init__", tracked_zip_init):
        pack_resp = await jukebox_router.pack_folder(
            files=[UploadFile(filename="nested/a.txt", file=io.BytesIO(b"hello"))]
        )
        packed_bytes = b"".join([chunk async for chunk in pack_resp.body_iterator])
        if pack_resp.background is not None:
            await pack_resp.background()

    assert len(packed_bytes) > 0
    assert len(zip_threads) == 1 and zip_threads[0] is not loop_thread


@pytest.mark.asyncio
async def test_live2d_upload_strips_motion_lipsync_off_event_loop(tmp_path, monkeypatch):
    from main_routers import live2d_router

    loop_thread = threading.current_thread()
    live2d_dir = tmp_path / "live2d"
    live2d_dir.mkdir()
    cm = SimpleNamespace(live2d_dir=live2d_dir, ensure_live2d_directory=lambda: True)
    monkeypatch.setattr(live2d_router, "get_config_manager", lambda: cm)

    from services.model_workshop import runtime as workshop_runtime
    monkeypatch.setattr(workshop_runtime, "reject_managed_upload", lambda *_args, **_kwargs: None)

    model_json = json.dumps({
        "Groups": [{"Name": "LipSync", "Target": "Parameter", "Ids": ["CustomLip"]}]
    }).encode("utf-8")
    motion_json = json.dumps({
        "Curves": [
            {"Id": "ParamMouthOpenY", "Segments": [0, 1, 2]},
            {"Id": "CustomLip", "Segments": [0, 0.5]},
            {"Id": "ParamAngleX", "Segments": [0, 10]},
        ]
    }).encode("utf-8")

    files = [
        UploadFile(filename="MyCat/mycat.model3.json", file=io.BytesIO(model_json)),
        UploadFile(filename="MyCat/motions/idle.motion3.json", file=io.BytesIO(motion_json)),
    ]

    motion_threads, open_patch = _record_open_threads("idle.motion3.json")
    with open_patch:
        resp = await live2d_router.upload_live2d_model(files)

    assert resp.status_code == 200
    assert len(motion_threads) >= 1
    assert all(t is not loop_thread for _, t in motion_threads)
    saved_motion = json.loads((live2d_dir / "MyCat" / "motions" / "idle.motion3.json").read_text(encoding="utf-8"))
    by_id = {c["Id"]: c["Segments"] for c in saved_motion["Curves"]}
    assert by_id["ParamMouthOpenY"] == []
    assert by_id["CustomLip"] == []
    assert by_id["ParamAngleX"] == [0, 10]


@pytest.mark.asyncio
async def test_workshop_read_file_and_changelog_offload_open(tmp_path, monkeypatch):
    from main_routers.workshop_router import config_files
    from main_routers.system_router import changelog_survey

    loop_thread = threading.current_thread()
    workshop_root = tmp_path / "workshop"
    workshop_root.mkdir()
    sample_txt = workshop_root / "note.txt"
    sample_txt.write_text("hello workshop", encoding="utf-8")
    sample_png = workshop_root / "img.png"
    sample_png.write_bytes(b"\x89PNG\r\n\x1a\n1234")

    monkeypatch.setattr(config_files, "get_workshop_path_async", AsyncMock(return_value=str(workshop_root)))

    txt_threads, txt_patch = _record_open_threads("note.txt")
    with txt_patch:
        resp_txt = await config_files.read_workshop_file(str(sample_txt))
    assert resp_txt.status_code == 200
    assert json.loads(resp_txt.body)["content"] == "hello workshop"
    assert len(txt_threads) == 1 and txt_threads[0][1] is not loop_thread

    png_threads, png_patch = _record_open_threads("img.png")
    with png_patch:
        resp_png = await config_files.read_workshop_file(str(sample_png))
    assert resp_png.status_code == 200
    assert json.loads(resp_png.body)["is_binary"] is True
    assert len(png_threads) == 1 and png_threads[0][1] is not loop_thread

    # Changelog endpoint reads markdown files off the event loop.
    fake_root = tmp_path / "repo"
    cl_dir = fake_root / "config" / "changelog"
    cl_dir.mkdir(parents=True)
    (cl_dir / "9.9.9.md").write_text("# v9.9.9\n- fast async io", encoding="utf-8")
    fake_file = fake_root / "main_routers" / "system_router" / "changelog_survey.py"
    fake_file.parent.mkdir(parents=True)
    monkeypatch.setattr(changelog_survey, "__file__", str(fake_file))

    cl_threads, cl_patch = _record_open_threads("9.9.9.md")
    with cl_patch:
        cl_resp = await changelog_survey.get_changelog(since="0.0.1", lang="zh-CN")
    assert any(e["version"] == "9.9.9" for e in cl_resp["entries"])
    assert len(cl_threads) >= 1 and all(t is not loop_thread for _, t in cl_threads)


@pytest.mark.asyncio
async def test_character_card_import_and_export_offload_zip_and_fallback_png(tmp_path, monkeypatch):
    from PIL import Image
    from main_routers.characters_router import cards
    from tests.unit.test_card_export_mmd_scope import _config, _user_mmd_dir

    loop_thread = threading.current_thread()
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("character.json", json.dumps({"档案名": "TestCat"}, ensure_ascii=False))
        zf.writestr("metadata.json", json.dumps({"model_included": False}))
    raw_zip = zip_buf.getvalue()

    zip_threads: list[threading.Thread] = []
    write_threads: list[threading.Thread] = []
    real_zip_init = zipfile.ZipFile.__init__
    real_write_bytes = Path.write_bytes

    def tracked_zip_init(self, *args, **kwargs):
        zip_threads.append(threading.current_thread())
        return real_zip_init(self, *args, **kwargs)

    def tracked_write_bytes(self, data):
        if self.name == "imported.zip":
            write_threads.append(threading.current_thread())
        return real_write_bytes(self, data)

    # Return early at character-name validation after ZIP extraction to isolate ZIP offload.
    monkeypatch.setattr(cards, "_validate_profile_name", lambda _name: "stop_after_extract")
    upload = UploadFile(filename="card.zip", file=io.BytesIO(raw_zip))
    with patch.object(zipfile.ZipFile, "__init__", tracked_zip_init), \
            patch.object(Path, "write_bytes", tracked_write_bytes):
        resp = await cards.import_character_card(zip_file=upload, card_image=None)

    assert resp.status_code == 400
    assert len(write_threads) == 1 and write_threads[0] is not loop_thread
    assert len(zip_threads) == 1 and zip_threads[0] is not loop_thread

    # Fallback default PNG rendering in export_catgirl_card must also run off the event loop.
    save_threads: list[threading.Thread] = []
    real_image_save = Image.Image.save

    def tracked_image_save(self, *args, **kwargs):
        save_threads.append(threading.current_thread())
        return real_image_save(self, *args, **kwargs)

    config = _config(tmp_path, _user_mmd_dir(tmp_path), "/user_mmd/Folder Model/folder.pmx")
    with patch.object(cards, "get_config_manager", return_value=config), \
            patch.object(Image.Image, "save", tracked_image_save):
        export_resp = await cards.export_catgirl_card("Exported")

    assert export_resp.status_code == 200
    assert len(save_threads) >= 1 and all(t is not loop_thread for t in save_threads)


@pytest.mark.asyncio
async def test_watch_together_prepare_offloads_frame_reads_and_json_writes(tmp_path, monkeypatch):
    from main_logic.watch_together import engine

    loop_thread = threading.current_thread()
    video = SimpleNamespace(
        get_info=AsyncMock(return_value={
            "title": "Video",
            "pic": "",
            "pages": [{"duration": 10, "cid": 1}],
            "stat": {"danmaku": 101},
        }),
        get_subtitle=AsyncMock(return_value={"subtitles": []}),
        get_danmakus=AsyncMock(return_value=[]),
        get_download_url=AsyncMock(return_value={"durl": [{"url": "https://example.com/v"}]}),
    )
    monkeypatch.setitem(
        sys.modules,
        "bilibili_api",
        SimpleNamespace(Credential=lambda: None, video=SimpleNamespace(Video=lambda **kw: video)),
    )
    monkeypatch.setattr("utils.web_scraper.platform_helpers._get_bilibili_credential", lambda: None)
    monkeypatch.setattr(engine.media, "check_available", lambda: None)

    async def fake_download(_client, _stream, path, **_kwargs):
        path.write_bytes(b"video")

    async def fake_run_async(op, *args):
        if op == "frames":
            frames_dir = args[1]
            frame = frames_dir / "0001.jpg"
            frame.write_bytes(b"fake-jpeg-bytes")
            return [(1.0, str(frame))]
        return []

    monkeypatch.setattr(engine, "download_stream", fake_download)
    monkeypatch.setattr(engine.media, "run_async", fake_run_async)
    monkeypatch.setattr(engine, "duration_async", AsyncMock(return_value=10))

    async def fake_synth(_text, path):
        path.write_bytes(b"wav")

    instance = engine.Engine(tmp_path, fake_synth, "cat")
    monkeypatch.setattr(instance, "vision_config", AsyncMock())
    monkeypatch.setattr(instance, "llm", AsyncMock(return_value={"events": []}))
    monkeypatch.setattr(engine, "normalize_events", lambda *_args: [])

    write_threads: list[tuple[str, threading.Thread]] = []
    frame_threads: list[threading.Thread] = []
    real_write_json = engine._write_json_file
    real_encode_frames = engine._encode_window_frame_blocks

    def tracked_write_json(path, payload, *, indent=None):
        write_threads.append((path.name, threading.current_thread()))
        return real_write_json(path, payload, indent=indent)

    def tracked_encode_frames(items):
        frame_threads.append(threading.current_thread())
        return real_encode_frames(items)

    monkeypatch.setattr(engine, "_write_json_file", tracked_write_json)
    monkeypatch.setattr(engine, "_encode_window_frame_blocks", tracked_encode_frames)

    job = {"id": "wt_job"}
    await instance.prepare(job, "BV1GJ411x7h7", "cat")

    assert job["status"] == "ready"
    assert [name for name, _ in write_threads] == ["evidence.json", "planning.json", "timeline.json"]
    assert all(t is not loop_thread for _, t in write_threads)
    assert len(frame_threads) == 1 and frame_threads[0] is not loop_thread


def test_pyproject_enables_async230_ruff_gate():
    """Guardrail: pyproject.toml must keep ASYNC230 enabled for production code."""
    pyproject_path = Path(__file__).resolve().parents[2] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    selected = data["tool"]["ruff"]["lint"]["select"]
    assert "ASYNC230" in selected
