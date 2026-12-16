"""Independent, synthetic checkpoints for the single-kernel persistence API."""

import asyncio
import subprocess

import pytest

from main_logic.role_runtime import session_store
from main_logic.role_runtime.sessions import SessionKernel

pytestmark = pytest.mark.unit
ROOT = frozenset({"fork", "read", "publish", "share", "progress"})


@pytest.mark.asyncio
async def test_concurrent_saves_advance_one_generation_per_commit(tmp_path):
    path = tmp_path / "checkpoints.db"
    kernel = SessionKernel("A")
    work = kernel.create("life", permissions=ROOT)
    kernel.record_progress(work, {"stage": 1})
    assert await kernel.save(path) == 1
    kernel.record_progress(work, {"stage": 2})
    assert await kernel.save(path) == 2
    assert await asyncio.gather(kernel.save(path), kernel.save(path)) == [3, 4]
    assert session_store.load(path, "A")[0] == 4
    restored = await SessionKernel.load(path, role_id="A")
    resumed = restored.resume(restored.recovery_handle(work.session_id), permissions=ROOT)
    assert restored.progress(resumed) == {"stage": 2}


@pytest.mark.asyncio
async def test_invalid_child_prevents_partial_restore_and_stale_overwrite(tmp_path):
    path = tmp_path / "checkpoints.db"
    kernel = SessionKernel("A")
    parent = kernel.create("main", permissions=ROOT, priority=50, max_bytes=2048)
    kernel.fork(parent, "child")
    await kernel.save(path)
    generation, snapshot = session_store.load(path, "A")
    root, child = snapshot["sessions"]
    # Keep the checksum valid. The second row must fail logical validation
    # even though the preceding root could have been restored on its own.
    for mutation in (
        {"parent": "missing"}, {"status": "unknown"}, {"max_bytes": 4096},
        {"priority": 99}, {"id": parent.session_id},
    ):
        damaged = {**snapshot, "sessions": [root, child | mutation]}
        generation = session_store.save(path, "A", generation, damaged)
        with pytest.raises(session_store.CheckpointError):
            await SessionKernel.load(path, role_id="A")
        with pytest.raises(session_store.CheckpointError):
            await kernel.save(path)
        assert session_store.load(path, "A") == (generation, damaged)


@pytest.mark.asyncio
async def test_disposable_result_does_not_reactivate_on_recovery(tmp_path):
    path = tmp_path / "checkpoints.db"
    kernel = SessionKernel("A")
    root = kernel.create("expression", permissions=ROOT, priority=100)
    leaf = kernel.fork(root, "caption", permissions=frozenset({"publish", "share"}), preemptible=True)
    kernel.publish(leaf, {"text": "short lived"}, ttl=5)
    await kernel.save(path)
    restored = await SessionKernel.load(path, role_id="A")
    assert [(row.kind, row.status) for row in restored.list_sessions()] == [
        ("expression", "paused"), ("caption", "expired"),
    ]


def test_uncommitted_writer_crash_recovers_the_last_committed_generation(tmp_path):
    path = tmp_path / "state.sqlite"
    state = {"stage": 1}
    session_store.save(path, "A", 0, state)
    # Spill uncommitted pages to this temporary database and exit the writer
    # without SQLite's normal close. Only the child uses the abrupt exit.
    writer = """
import os
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size=2")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE role_sessions SET payload=zeroblob(1000000)")
os._exit(37)
"""
    child = subprocess.run(
        ["uv", "run", "--offline", "--no-sync", "--no-env-file", "python", "-I", "-S",
         "-c", writer, str(path)],
        timeout=15,
        check=False,
    )
    assert child.returncode == 37
    journal = path.with_suffix(".sqlite-journal")
    assert journal.exists()
    assert session_store.load(path, "A") == (1, state)
    assert not journal.exists()
    assert session_store.save(path, "A", 1, {"stage": 2}) == 2
