from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

import plugin.settings as settings
from plugin.runs.storage import BlobStore

pytestmark = pytest.mark.plugin_unit


def test_get_blob_store_dir_honors_env_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    custom = tmp_path / "custom-blobs"
    monkeypatch.setenv("NEKO_BLOB_STORE_DIR", str(custom))

    assert settings.get_blob_store_dir() == custom.resolve()


def test_get_blob_store_dir_defaults_under_plugin_runtime_blobs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime-root"
    monkeypatch.setenv("NEKO_BLOB_STORE_DIR", "   ")
    monkeypatch.setenv("NEKO_STORAGE_SELECTED_ROOT", str(runtime_root))

    resolved = settings.get_blob_store_dir()
    assert resolved == (runtime_root / "plugin-runtime" / "blobs").resolve()

    repo_legacy_dir = (Path(settings.__file__).parent / "store" / "blobs").resolve()
    assert resolved != repo_legacy_dir


def test_blob_store_uses_dynamic_dir_and_does_not_create_on_init(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    target = tmp_path / "lazy-blobs"
    monkeypatch.setenv("NEKO_BLOB_STORE_DIR", str(target))

    store = BlobStore(start_janitor=False)
    try:
        assert store.base_dir == target.resolve()
        assert not target.exists()

        sess = store.create_upload(
            run_id="run-1",
            filename="hello.bin",
            mime="application/octet-stream",
            max_bytes=1024,
        )
        assert target.is_dir()
        assert sess.tmp_path.parent == target.resolve()
        sess.tmp_path.write_bytes(b"payload")

        finalized = store.finalize_upload(sess.upload_id)
        assert finalized.final_path.read_bytes() == b"payload"
        assert store.get_blob_path(run_id="run-1", blob_id=sess.blob_id) == finalized.final_path
    finally:
        store.close()


def test_blob_store_startup_sweeps_stale_orphans_only(
    tmp_path: Path,
) -> None:
    blob_dir = tmp_path / "blobs"
    blob_dir.mkdir(parents=True)

    stale_upload = blob_dir / "old-1.upload"
    stale_blob = blob_dir / "old-2.blob"
    fresh_upload = blob_dir / "fresh-1.upload"
    fresh_blob = blob_dir / "fresh-2.blob"
    unrelated_file = blob_dir / "keep.txt"
    nested_dir = blob_dir / "nested.blob"

    for p in (stale_upload, stale_blob, fresh_upload, fresh_blob, unrelated_file):
        p.write_bytes(b"data")
    nested_dir.mkdir()

    old_ts = time.time() - 7200.0
    os.utime(stale_upload, (old_ts, old_ts))
    os.utime(stale_blob, (old_ts, old_ts))
    os.utime(unrelated_file, (old_ts, old_ts))

    store = BlobStore(
        base_dir=blob_dir,
        upload_ttl_seconds=60.0,
        start_janitor=False,
    )
    try:
        assert not stale_upload.exists()
        assert not stale_blob.exists()
        assert fresh_upload.exists()
        assert fresh_blob.exists()
        assert unrelated_file.exists()
        assert nested_dir.is_dir()
    finally:
        store.close()


def test_cleanup_orphan_files_preserves_active_sessions(tmp_path: Path) -> None:
    store = BlobStore(
        base_dir=tmp_path,
        upload_ttl_seconds=60.0,
        start_janitor=False,
    )
    try:
        sess = store.create_upload(
            run_id="run-active",
            filename="a.txt",
            mime="text/plain",
            max_bytes=128,
        )
        sess.tmp_path.write_bytes(b"in-progress")
        orphan = tmp_path / "orphan.upload"
        orphan.write_bytes(b"stray")

        old_ts = time.time() - 10.0
        os.utime(sess.tmp_path, (old_ts, old_ts))
        os.utime(orphan, (old_ts, old_ts))

        removed = store.cleanup_orphan_files(max_age_seconds=1.0)
        assert removed == 1
        assert not orphan.exists()
        assert sess.tmp_path.exists()
    finally:
        store.close()
