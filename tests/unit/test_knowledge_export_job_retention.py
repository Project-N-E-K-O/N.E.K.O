"""Keep completed exports and failed import recovery independently visible.

These regressions retain the original isolated service, fault injection and
cleanup contracts. Shared factories live outside collected test modules.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import threading

import pytest

from services.knowledge import archive
from services.knowledge.models import KnowledgePackError
from services.knowledge.service import KnowledgeService
from tests.knowledge_archive_fixtures import _prepare_export_vectors
from tests.knowledge_fixtures import _finished, _import, _pack

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("artifact_state", ["published", "missing", "damaged", "unreadable", "retry", "discard"])
async def test_restart_recovers_export_at_publication_boundary(tmp_path, monkeypatch, artifact_state):
    root = tmp_path / "live"
    restart = tmp_path / "restart"
    service = KnowledgeService(root)
    await service.start()
    published, release = threading.Event(), threading.Event()
    replace = archive.os.replace

    def pause_after_replace(source, destination):
        replace(source, destination)
        if Path(destination).parent == root / "artifacts":
            published.set()
            assert release.wait(10)

    try:
        await _import(service, _pack())
        _prepare_export_vectors(service, "demo-memes")
        monkeypatch.setattr(archive.os, "replace", pause_after_replace)
        queued = await service.export_pack("demo-memes")
        job_id = queued["job_id"]
        assert await asyncio.to_thread(published.wait, 5)
        (artifact,) = (root / "artifacts").glob("*.neko-knowledge.zip")
        archive_bytes = artifact.read_bytes()

        # Restart from the files available immediately after the atomic rename,
        # while the export worker is still unable to publish its terminal state.
        record = root / "jobs" / (job_id + ".json")
        persisted = record.read_bytes()
        snapshot = json.loads(persisted)
        assert snapshot["state"] == "building"
        assert snapshot["pending_export_id"] == artifact.name.split(".", 1)[0]
        (restart / "jobs").mkdir(parents=True)
        (restart / "jobs" / record.name).write_bytes(persisted)
        if artifact_state != "missing":
            (restart / "artifacts").mkdir()
            (restart / "artifacts" / artifact.name).write_bytes(
                b"damaged archive" if artifact_state == "damaged" else archive_bytes
            )
        if artifact_state == "retry":
            shutil.copy2(root / "registry.json", restart / "registry.json")
            shutil.copytree(root / "packs", restart / "packs")
    finally:
        release.set()
        await service.stop()

    if artifact_state in {"unreadable", "retry", "discard"}:
        temporarily_unavailable = KnowledgeService(restart)
        unreadable_path = restart / "artifacts" / artifact.name
        open_file = Path.open

        def refuse_archive_read(path, *args, **kwargs):
            if path == unreadable_path:
                raise PermissionError("synthetic archive read failure")
            return open_file(path, *args, **kwargs)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(Path, "open", refuse_archive_read)
                await temporarily_unavailable.start()
                assert temporarily_unavailable.availability()["ready"]
                (job,) = temporarily_unavailable.list_jobs()
                assert (job["job_id"], job["state"], job["reason"], job["result"]) == (
                    job_id, "failed", "process_interrupted", None,
                )
                if artifact_state == "retry":
                    with pytest.raises(KnowledgePackError, match="operation_failed"):
                        await temporarily_unavailable.retry_job(job_id)
                elif artifact_state == "discard":
                    assert not await temporarily_unavailable.discard_job(job_id)
                written = json.loads((restart / "jobs" / record.name).read_bytes())
                assert written["pending_export_id"] == snapshot["pending_export_id"]
            if artifact_state == "retry":
                retried = await temporarily_unavailable.retry_job(job_id)
                assert (retried["job_id"], retried["state"]) == (job_id, "active")
            elif artifact_state == "discard":
                assert not await temporarily_unavailable.discard_job(job_id)
            if artifact_state in {"retry", "discard"}:
                (job,) = temporarily_unavailable.list_jobs()
                assert job["result"]["artifact_id"] == snapshot["pending_export_id"]
                written = json.loads((restart / "jobs" / record.name).read_bytes())
                assert written["state"] == "active"
                assert "pending_export_id" not in written
        finally:
            await temporarily_unavailable.stop()

    reopened = KnowledgeService(restart)
    await reopened.start()
    try:
        (job,) = reopened.list_jobs()
        assert job["job_id"] == job_id
        if artifact_state in {"published", "unreadable", "retry", "discard"}:
            assert job["state"] == "active"
            digest = job["result"]["artifact_id"]
            path, filename = await reopened.artifact_download(digest)
            assert path.read_bytes() == archive_bytes
            assert job["result"]["filename"] == filename
            assert (await reopened.delete_export(job_id))["ok"]
        else:
            assert (job["state"], job["reason"], job["result"]) == ("failed", "process_interrupted", None)
            if artifact_state == "damaged":
                assert (restart / "artifacts" / artifact.name).read_bytes() == b"damaged archive"
    finally:
        await reopened.stop()


@pytest.mark.parametrize("failed_state", ["building", "active"], ids=["before-publication", "terminal"])
async def test_export_record_write_failure_respects_publication_boundary(tmp_path, monkeypatch, failed_state):
    service = KnowledgeService(tmp_path)
    await service.start()
    write_failed = asyncio.Event()
    persist_job = service._persist_job

    async def fail_export_write(job):
        if job.kind == "pack_export" and job.state == failed_state:
            write_failed.set()
            raise OSError("synthetic export record write failure")
        await persist_job(job)

    try:
        await _import(service, _pack())
        _prepare_export_vectors(service, "demo-memes")
        monkeypatch.setattr(service, "_persist_job", fail_export_write)
        exported = await _finished(service, await service.export_pack("demo-memes"))
        await asyncio.wait_for(write_failed.wait(), 5)
    finally:
        await service.stop()

    restarted = KnowledgeService(tmp_path)
    await restarted.start()
    try:
        recovered = next(job for job in restarted.list_jobs() if job["job_id"] == exported["job_id"])
        if failed_state == "active":
            assert recovered["state"] == exported["state"] == "active"
            assert recovered["result"] == exported["result"]
            assert restarted.artifact_path(recovered["result"]["artifact_id"]).is_file()
        else:
            assert recovered["state"] == exported["state"] == "failed"
            assert recovered["result"] is None
            assert not list((tmp_path / "artifacts").iterdir())
    finally:
        await restarted.stop()


@pytest.mark.parametrize("restart", [False, True])
async def test_finished_exports_outlive_the_bounded_task_window(tmp_path, restart):
    from services.knowledge.service import MAX_TRACKED_JOBS, ImportJob

    service = KnowledgeService(tmp_path)
    await service.start()
    try:
        export = ImportJob("e" * 32, "demo-memes", "active", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z",
                           kind="pack_export", result={"artifact_id": "b" * 64, "format_version": 2})
        failed_export = ImportJob("f" * 32, "demo-memes", "failed", "2026-01-01T00:00:01Z",
                                  "2026-01-01T00:00:01Z", kind="pack_export")
        for job in (export, failed_export):
            service._remember_job(job)
            await service._persist_job(job)
        for index in range(MAX_TRACKED_JOBS + 5):
            stamp = f"2026-01-02T00:00:{index:02d}Z"
            job = ImportJob(f"{index:032x}", "demo-memes", "active", stamp, stamp)
            service._remember_job(job)
            await service._persist_job(job)
        if restart:
            await service.stop()
            service = KnowledgeService(tmp_path)
            await service.start()
        ids = [job["job_id"] for job in service.list_jobs()]
        # Imports no longer evict exports: the failed export lives in the
        # export window, and the retained export is never evicted.
        assert export.job_id in ids and failed_export.job_id in ids
        assert len(ids) == MAX_TRACKED_JOBS + 2
        # Discarding is not a way to drop a finished export and orphan its ZIP.
        assert await service.discard_job(export.job_id) is False
        assert export.job_id in [job["job_id"] for job in service.list_jobs()]
    finally:
        await service.stop()


async def test_a_real_export_from_a_full_window_keeps_the_oldest_failed_import_retryable(tmp_path):
    from services.knowledge.service import MAX_TRACKED_JOBS, ImportJob

    service = KnowledgeService(tmp_path)
    await service.start()
    try:
        await _import(service, _pack())
        _prepare_export_vectors(service, "demo-memes")
        service._jobs.clear()
        # A full ordinary window whose oldest task is a retryable failed import.
        failed = ImportJob("f" * 32, "demo-memes", "failed", "2000-01-01T00:00:00Z", "2000-01-01T00:00:00Z")
        service._remember_job(failed)
        for index in range(MAX_TRACKED_JOBS - 1):
            stamp = f"2001-01-01T00:{index // 60:02d}:{index % 60:02d}Z"
            service._remember_job(ImportJob(f"a{index:031x}", "demo-memes", "active", stamp, stamp))
        assert len(service._jobs) == MAX_TRACKED_JOBS
        exported = await _finished(service, await service.export_pack("demo-memes"))
        assert exported["state"] == "active"
        assert failed.job_id in [job["job_id"] for job in service.list_jobs()]
    finally:
        await service.stop()


async def test_retained_exports_do_not_crowd_out_recent_failed_imports(tmp_path):
    from services.knowledge.service import MAX_TRACKED_JOBS, ImportJob

    service = KnowledgeService(tmp_path)
    await service.start()
    try:
        for index in range(MAX_TRACKED_JOBS + 3):
            stamp = f"2026-01-01T00:{index // 60:02d}:{index % 60:02d}Z"
            service._remember_job(ImportJob(f"e{index:031x}", "demo-memes", "active", stamp, stamp, kind="pack_export",
                                            result={"artifact_id": f"{index:064x}", "format_version": 2}))
        failed = ImportJob("f" * 32, "demo-memes", "failed", "2026-01-02T00:00:00Z", "2026-01-02T00:00:00Z")
        service._remember_job(failed)
        service._remember_job(ImportJob("a" * 32, "demo-memes", "active", "2026-01-02T00:00:01Z", "2026-01-02T00:00:01Z"))
        ids = [job["job_id"] for job in service.list_jobs()]
        assert failed.job_id in ids and len(ids) == MAX_TRACKED_JOBS + 5
    finally:
        await service.stop()
