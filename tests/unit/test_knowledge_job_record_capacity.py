"""Durable task records stay readable for the largest supported source selection."""

import asyncio
import json
import logging
import uuid

import pytest

from services.knowledge.models import MAX_ENTRIES_PER_PACK
from services.knowledge.service import MAX_JOB_RECORD_BYTES, ImportJob, KnowledgeService


pytestmark = pytest.mark.unit


def _documents(count: int) -> list[dict]:
    return [{"doc_id": uuid.uuid4().hex, "version": 1, "name": f"n{index}", "content": f"w{index}"}
            for index in range(count)]


async def test_largest_source_selection_survives_restart_and_can_be_discarded(tmp_path):
    service = KnowledgeService(tmp_path)
    await service.start()

    async def hold(job):
        await asyncio.Event().wait()

    service._commit_job = hold
    try:
        result = await service._project_sources("imp." + uuid.uuid4().hex, "many", _documents(MAX_ENTRIES_PER_PACK))
    finally:
        await service.stop()
    record = tmp_path / "jobs" / (result["job_id"] + ".json")
    assert record.stat().st_size <= MAX_JOB_RECORD_BYTES
    # The selection stays frozen in the retry input, not the task record.
    frozen = json.loads((tmp_path / "jobs" / (result["job_id"] + ".pack.json")).read_bytes())
    assert len(frozen["entries"]) == MAX_ENTRIES_PER_PACK

    reopened = KnowledgeService(tmp_path)
    await reopened.start()
    try:
        row = next(item for item in reopened.list_jobs() if item["job_id"] == result["job_id"])
        assert row["state"] == "failed"
        await reopened.discard_job(result["job_id"])
        assert all(item["job_id"] != result["job_id"] for item in reopened.list_jobs())
        assert not (tmp_path / "jobs" / (result["job_id"] + ".pack.json")).exists()
    finally:
        await reopened.stop()


async def test_oversized_job_record_is_skipped_with_identity_only_warning(tmp_path, caplog):
    (tmp_path / "jobs").mkdir(parents=True)
    job_id = uuid.uuid4().hex
    secret = "private-document-title"
    (tmp_path / "jobs" / (job_id + ".json")).write_text(
        json.dumps({"job_id": job_id, "reason": secret * (MAX_JOB_RECORD_BYTES // len(secret) + 1)}))
    service = KnowledgeService(tmp_path)
    with caplog.at_level(logging.WARNING):
        await service.start()
    try:
        assert all(item["job_id"] != job_id for item in service.list_jobs())
        messages = [record.getMessage() for record in caplog.records if "oversized job record" in record.getMessage()]
        assert messages and job_id in messages[0]
        assert secret not in caplog.text
    finally:
        await service.stop()


async def test_oversized_write_leaves_previous_record_readable(tmp_path):
    service = KnowledgeService(tmp_path)
    job = ImportJob(uuid.uuid4().hex, "imp.example", "queued", "now", "now")
    await service._persist_job(job)
    path = tmp_path / "jobs" / (job.job_id + ".json")
    previous = path.read_bytes()
    job.frozen_input = {"name": "猫" * (MAX_JOB_RECORD_BYTES // 3)}
    assert len(json.dumps(service._job_record(job), ensure_ascii=False)) < MAX_JOB_RECORD_BYTES
    with pytest.raises(OSError):
        await service._persist_job(job)
    assert path.read_bytes() == previous


async def test_deep_job_does_not_block_startup_or_archive_lookups(tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    (jobs / ("a" * 32 + ".json")).write_bytes(b"[" * 5000 + b"]" * 5000)
    job = ImportJob("b" * 32, "imp.example", "failed", "now", "now", archive_sha256="c" * 64)
    service = KnowledgeService(tmp_path)
    await service._persist_job(job)
    await service.start()
    try:
        assert service.availability()["ready"]
        assert [item["job_id"] for item in service.list_jobs()] == [job.job_id]
        assert not service._archive_referenced_blocking("e" * 64, [])
        assert service._archive_referenced_blocking(job.archive_sha256, [])
    finally:
        await service.stop()


def test_reconcile_never_expands_a_readable_record_past_the_limit(tmp_path):
    service = KnowledgeService(tmp_path)
    job = ImportJob(uuid.uuid4().hex, "imp.example", "queued", "now", "now")
    job.frozen_input = {"name": ""}

    def encode():
        return json.dumps(service._job_record(job), separators=(",", ":")).encode()

    job.frozen_input["name"] = "x" * (MAX_JOB_RECORD_BYTES - len(encode()))
    path = tmp_path / "jobs" / (job.job_id + ".json")
    path.parent.mkdir()
    previous = encode()
    assert len(previous) == MAX_JOB_RECORD_BYTES
    path.write_bytes(previous)
    service._load_jobs_blocking()
    assert service.list_jobs()[0]["reason"] == "process_interrupted"
    assert path.read_bytes() == previous
