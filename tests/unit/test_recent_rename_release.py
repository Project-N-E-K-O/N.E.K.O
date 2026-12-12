"""A rename must carry accepted recent writes across the Memory/Main process boundary."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from collections import OrderedDict
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from app.memory_server import outbox_infra, review, runtime
from memory.recent import CompressedRecentHistoryManager, RecentHistoryPendingError
from utils import recent_file
from utils.llm_client import HumanMessage, messages_from_dict, messages_to_dict

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]
_BOUNDARY = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY


@pytest.fixture
def recent(tmp_path, monkeypatch):
    path = tmp_path / "Old" / "recent.json"
    path.parent.mkdir()
    recent_file.write_recent_payload(path, messages_to_dict([
        HumanMessage("Old说：disk", metadata={_BOUNDARY: "prior"}),
    ]))
    data = (None, None, None, None, {}, None, None, None, {"Old": str(path)})
    config = SimpleNamespace(
        get_character_data=lambda: data, aget_character_data=AsyncMock(return_value=data),
    )
    monkeypatch.setattr("memory.recent.get_config_manager", lambda: config)
    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", Mock())
    manager = CompressedRecentHistoryManager()
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime, "_active_character_requests", {})
    monkeypatch.setattr(runtime, "_active_character_request_events", {})
    monkeypatch.setattr(runtime, "_dispose_character_engines_across_generations", Mock(return_value=(0, 0)))
    monkeypatch.setattr(outbox_infra, "_schedule_resumed_outbox_replay", Mock())
    monkeypatch.setattr(recent_file, "_PENDING", {})
    monkeypatch.setattr(review, "_derived_task_admission_claims", {})
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(review, "_released_derived_task_claim_tokens", OrderedDict())
    return path


async def _queue_settlement(monkeypatch, messages):
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("disk busy")))
        with pytest.raises(RecentHistoryPendingError):
            await runtime.recent_history_manager.update_history(
                messages, "Old", defer_summary=True, boundary_id="settled",
            )


async def _release(token, *, rename=True, hold=True):
    app = FastAPI()
    app.add_api_route("/release_character/{lanlan_name}", runtime.release_character_resources, methods=["POST"])
    params = {
        "hold_derived_task_admission": hold,
        "derived_task_claim_token": token,
        "derived_task_claim_generation": 0,
    }
    if rename:
        params["flush_recent_pending"] = True
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as client:
        return await client.post("http://localhost/release_character/Old", params=params)


@pytest.mark.parametrize("with_message", [False, True])
async def test_release_hands_pending_settlement_to_separate_renaming_process(recent, monkeypatch, with_message):
    await _queue_settlement(monkeypatch, [HumanMessage("Old说：tail")] if with_message else [])
    pending = recent_file.get_recent_pending(recent)
    assert len(pending) == int(with_message)
    assert pending.disk_boundary_id == (None if with_message else "settled")

    update = AsyncMock()
    monkeypatch.setattr(runtime.recent_history_manager, "update_history", update)
    response = await _release("rename")
    assert response.status_code == 200
    assert response.json()["recent_pending_flushed"] is True
    update.assert_not_awaited()
    # Main sees the same files, but never Memory Server's process-local pending batches.
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", """
import sys
from pathlib import Path
from types import SimpleNamespace
from utils.character_memory import rename_character_memory_storage
root = Path(sys.argv[1])
rename_character_memory_storage(SimpleNamespace(memory_dir=root, project_memory_dir=root), "Old", "New")
""", str(recent.parents[1])], check=True, timeout=30,
    )
    target = recent.parents[1] / "New" / "recent.json"
    history = messages_from_dict(json.loads(target.read_text(encoding="utf-8")))
    expected = [("New说：disk", None), ("New说：tail", "settled")] if with_message else [("New说：disk", "settled")]
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in history] == expected
    assert not recent_file.get_recent_pending(recent).replaces_boundary


async def test_rename_release_keeps_pending_and_reopens_admission_on_write_failure(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [])
    before = recent.read_bytes()
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("disk busy")))
        failed = await _release("failed")
    assert failed.status_code == 503
    runtime._dispose_character_engines_across_generations.assert_not_called()
    assert runtime._is_character_publication_admitted("Old")
    assert recent.read_bytes() == before
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"
    retry = await _release("retry")
    assert retry.status_code == 200
    assert messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))[0].metadata[_BOUNDARY] == "settled"


async def test_rename_release_respects_recent_write_lock_and_drain_deadline(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [HumanMessage("tail")])
    monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 0.1)
    with recent_file.recent_file_lock(recent):
        response = await _release("busy")
        assert response.status_code == 503
        assert [m.content for m in recent_file.get_recent_pending_unlocked(recent)] == ["tail"]
    assert runtime._is_character_publication_admitted("Old")
    runtime._dispose_character_engines_across_generations.assert_not_called()


async def test_rename_flushes_a_batch_queued_while_draining_admitted_writes(recent, monkeypatch):
    lease = runtime._begin_character_request("Old")
    assert lease is not None
    release = asyncio.create_task(_release("drain"))
    try:
        async with asyncio.timeout(2):
            while not review.is_character_publication_held("Old"):
                await asyncio.sleep(0)
        assert not release.done()
        await _queue_settlement(monkeypatch, [HumanMessage("last")])
    finally:
        runtime._end_character_request("Old", lease)
        response = await release
    assert response.status_code == 200
    history = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in history] == [
        ("Old说：disk", None), ("last", "settled"),
    ]


async def test_rename_release_preserves_unreadable_history_and_batch(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [HumanMessage("tail")])
    recent.write_bytes(b"[broken")
    assert (await _release("broken")).status_code == 503
    assert recent.read_bytes() == b"[broken"
    assert [m.content for m in recent_file.get_recent_pending(recent)] == ["tail"]


async def test_rename_release_cannot_acknowledge_a_boundary_without_its_disk_dialogue(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [])
    recent.unlink()
    assert (await _release("missing")).status_code == 503
    assert not recent.exists()
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"


async def test_rename_release_without_pending_does_not_rewrite_history(recent, monkeypatch):
    write = Mock()
    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write)
    assert (await _release("empty")).status_code == 200
    write.assert_not_called()


@pytest.mark.parametrize("hold", [True, False])
async def test_other_releases_do_not_flush_pending(recent, monkeypatch, hold):
    await _queue_settlement(monkeypatch, [])
    before = recent.read_bytes()
    response = await _release("other", rename=False, hold=hold)
    assert response.status_code == 200
    assert recent.read_bytes() == before
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"
