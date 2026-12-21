"""A rename must carry accepted recent writes across the Memory/Main process boundary."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from app.memory_server import outbox_infra, review, runtime
from memory import recent as recent_module
from memory.recent import CompressedRecentHistoryManager, RecentHistoryPendingError
from tests.fake_clock import patch_module_clock
from utils import recent_file
from utils.llm_client import HumanMessage, SystemMessage, messages_from_dict, messages_to_dict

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


def _sync_from_main(recent, monkeypatch, *, replace=False):
    from memory.recent_sync import RecentMemoryAdapter

    adapter = RecentMemoryAdapter(runtime.recent_history_manager._config_manager)
    monkeypatch.setattr(adapter, "path", lambda _: recent)
    monkeypatch.setattr("memory.recent_sync.assert_cloudsave_writable", Mock())
    # Main shares the disk lock but cannot see Memory Server's pending ledger.
    with monkeypatch.context() as main:
        main.setattr(recent_file, "_PENDING", {})
        state = adapter.read("Old")
        incoming = [] if replace else state["entries"]
        incoming.append({"id": "b" * 32, "role": "user", "text": "Old说：disk", "originalTime": None})
        assert adapter.apply("Old", incoming, state["fingerprint"])
    return adapter


@pytest.mark.parametrize("writer", ["cache", "rename", "sync"])
@pytest.mark.parametrize("identity", [
    {}, {"recent_memory_id": "a" * 32}, {"chat_original_source": {"recordId": "a" * 32}},
    {"memory_message_id": "memory-1"},
], ids=["legacy", "sync-id", "record-id", "message-id"])
async def test_failed_disk_settlement_stays_on_original_turn_after_phone_sync(
    recent, monkeypatch, writer, identity,
):
    from app.memory_server.routes import _recent_history_until

    manager = runtime.recent_history_manager
    recent_file.write_recent_payload(recent, messages_to_dict([
        HumanMessage("Old说：disk", metadata={**identity, _BOUNDARY: "prior"}),
    ]))
    await _queue_settlement(monkeypatch, [])
    adapter = _sync_from_main(recent, monkeypatch)
    visible = await manager.aget_recent_history("Old")
    if writer == "rename":
        assert (await _release("sync")).status_code == 200
    elif writer == "sync":
        # A cache append waiting for persistence makes the adapter assign another ID.
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("busy")))
            await manager.update_history([HumanMessage("later")], "Old", compress=False)
        adapter.read("Old")
    else:
        await manager.update_history([HumanMessage("later")], "Old", compress=False)
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    for history in (visible, saved):
        assert [m.metadata.get(_BOUNDARY) for m in history[:2]] == ["settled", None]
        assert history[1].metadata["recent_memory_id"] == "b" * 32
        # A downloaded turn stays visible. The new local cache turn is outside the boundary.
        assert _recent_history_until(history, "settled", "Old") == history[:2]
    assert len(saved) == (2 if writer == "rename" else 3)
    assert not recent_file.get_recent_pending(recent).replaces_boundary


async def test_repeated_settlement_id_does_not_recapture_the_synced_tail(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [])
    _sync_from_main(recent, monkeypatch)
    await runtime.recent_history_manager.update_history([], "Old", defer_summary=True, boundary_id="settled")
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [m.metadata.get(_BOUNDARY) for m in saved] == ["settled", None]
    assert not recent_file.get_recent_pending(recent).replaces_boundary


@pytest.mark.parametrize("edit", ["rewrite", "delete", "outside"])
@pytest.mark.parametrize("with_text", [False, True])
async def test_review_preserves_pending_settlement_across_rename(recent, monkeypatch, edit, with_text):
    manager = runtime.recent_history_manager
    snapshot = [HumanMessage("first", metadata={_BOUNDARY: "prior"}), HumanMessage("repeat")]
    recent_file.write_recent_payload(recent, messages_to_dict(snapshot))
    await _queue_settlement(monkeypatch, [])
    queued = ["queued"] if with_text else []
    if with_text:
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("busy")))
            await manager.update_history([HumanMessage("queued")], "Old", compress=False)
    # A separate writer appends the same text while the review is in flight.
    with recent_file.recent_file_access(recent) as path:
        recent_file.write_recent_payload_unlocked(path, messages_to_dict([*snapshot, HumanMessage("repeat")]))

    corrected = [HumanMessage("revised")]
    if edit == "rewrite":
        corrected.append(HumanMessage("reworded"))
    if edit == "outside":
        snapshot = snapshot[:1]

    def commit():
        return manager._commit_review_locked(
            recent, "Old", snapshot, corrected, source_indexes=list(range(len(corrected))),
        )

    before = recent.read_bytes()
    anchor = recent_file.get_recent_pending(recent).disk_boundary_anchor
    assert anchor.startswith("row:")
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("review busy")))
        with pytest.raises(OSError, match="review busy"):
            commit()
    assert recent.read_bytes() == before
    pending = recent_file.get_recent_pending(recent)
    assert (pending.disk_boundary_id, pending.disk_boundary_anchor) == ("settled", anchor)
    assert [m.content for m in pending] == queued

    assert commit()[0] == "patched"
    pending = recent_file.get_recent_pending(recent)
    disk = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    visible = manager.user_histories["Old"]
    assert (await _release("review")).status_code == 200
    assert (pending.disk_boundary_id, pending.disk_boundary_anchor) == (None, None)
    assert [m.content for m in pending] == queued
    expected = {
        "rewrite": [("revised", None), ("reworded", "settled")],
        "delete": [("revised", "settled")],
        "outside": [("revised", None), ("repeat", "settled")],
    }[edit] + [("repeat", None)]
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in disk] == expected
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    expected.extend((text, None) for text in queued)
    for history in (visible, saved):
        assert [(m.content, m.metadata.get(_BOUNDARY)) for m in history] == expected
    assert not recent_file.get_recent_pending(recent)


async def test_review_keeps_the_only_settled_turn_when_rewriting_the_live_tail(recent, monkeypatch):
    from app.memory_server.routes import _recent_history_until

    manager = runtime.recent_history_manager
    settled = HumanMessage("repeat", metadata={"recent_memory_id": "a" * 32})
    recent_file.write_recent_payload(recent, messages_to_dict([settled]))
    await _queue_settlement(monkeypatch, [])
    live = HumanMessage("repeat", metadata={"recent_memory_id": "b" * 32})
    with recent_file.recent_file_access(recent) as path:
        recent_file.write_recent_payload_unlocked(path, messages_to_dict([settled, live, HumanMessage("later")]))

    def commit():
        return manager._commit_review_locked(
            recent, "Old", [settled, live], [HumanMessage("revised", metadata={_BOUNDARY: "forged"})],
            source_indexes=[1],
        )

    before = recent.read_bytes()
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("review busy")))
        with pytest.raises(OSError, match="review busy"):
            commit()
    assert recent.read_bytes() == before
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"
    assert commit()[0] == "patched"
    assert not recent_file.get_recent_pending(recent).replaces_boundary
    assert (await _release("review")).status_code == 200
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [(m.content, m.metadata.get(_BOUNDARY), m.metadata.get("recent_memory_id")) for m in saved] == [
        ("repeat", "settled", "a" * 32), ("revised", None, "b" * 32), ("later", None, None),
    ]
    assert _recent_history_until(saved, "settled", "Old") == saved[:1]


async def test_review_never_moves_unconfirmed_boundary_to_identical_later_row(recent, monkeypatch):
    manager = runtime.recent_history_manager
    recent_file.write_recent_payload(recent, messages_to_dict([HumanMessage("first"), HumanMessage("repeat")]))
    await _queue_settlement(monkeypatch, [])
    snapshot = [HumanMessage("first"), HumanMessage("changed")]
    with recent_file.recent_file_access(recent) as path:
        recent_file.write_recent_payload_unlocked(path, messages_to_dict([*snapshot, HumanMessage("repeat")]))
    status, _, _ = manager._commit_review_locked(
        recent, "Old", snapshot, snapshot[:1], source_indexes=[0],
    )
    assert status == "patched"
    visible = await manager.aget_recent_history("Old")
    assert [m.metadata.get(_BOUNDARY) for m in visible] == [None, None]
    assert (await _release("unconfirmed")).status_code == 200
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in saved] == [("first", None), ("repeat", None)]


async def test_review_rejects_unknown_sources_for_pending_settlement(recent, monkeypatch):
    manager = runtime.recent_history_manager
    snapshot = [HumanMessage("original")]
    recent_file.write_recent_payload(recent, messages_to_dict(snapshot))
    await _queue_settlement(monkeypatch, [])
    before = recent.read_bytes()
    result = manager._commit_review_locked(recent, "Old", snapshot, [HumanMessage("new")], source_indexes=[-1])
    assert result == ("failed", None, "ambiguous_review_boundary")
    assert recent.read_bytes() == before
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"
    assert (await _release("retry")).status_code == 200
    [saved] = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert (saved.content, saved.metadata.get(_BOUNDARY)) == ("original", "settled")


@pytest.mark.parametrize("unreadable", [True, False])
async def test_unconfirmed_boundary_never_moves_to_an_identical_replacement(recent, monkeypatch, unreadable):
    manager = runtime.recent_history_manager
    if unreadable:
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "read_recent_text_unlocked", Mock(side_effect=OSError("busy")))
            with pytest.raises(RecentHistoryPendingError):
                await manager.update_history([], "Old", defer_summary=True, boundary_id="settled")
    else:
        await _queue_settlement(monkeypatch, [])
    _sync_from_main(recent, monkeypatch, replace=not unreadable)
    # An ordinary append still keeps an unconfirmed marker for a later recovery.
    await manager.update_history([HumanMessage("later")], "Old", compress=False)
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert all(m.metadata.get(_BOUNDARY) != "settled" for m in saved)
    assert [m.content for m in saved].count("later") == 1
    pending = recent_file.get_recent_pending(recent)
    assert not pending and pending.disk_boundary_id == "settled"
    if unreadable:
        persisted = recent.read_bytes()
        assert (await _release("unverified")).status_code == 200
        assert recent.read_bytes() == persisted
    else:
        await manager.update_history([], "Old", compress=False, boundary_id="next")
        assert (await _release("superseded")).status_code == 200
    assert not recent_file.get_recent_pending(recent).replaces_boundary


@pytest.mark.parametrize("identity", [
    {}, {"recent_memory_id": "a" * 32}, {"chat_original_source": {"recordId": "a" * 32}},
], ids=["row", "recent", "record"])
async def test_rename_retires_only_the_marker_of_a_turn_deleted_by_sync(recent, monkeypatch, identity):
    recent_file.write_recent_payload(recent, messages_to_dict([HumanMessage("Old说：disk", metadata=identity)]))
    await _queue_settlement(monkeypatch, [])
    _sync_from_main(recent, monkeypatch, replace=True)
    before = recent.read_bytes()

    assert (await _release("replaced")).status_code == 200
    assert recent.read_bytes() == before
    [saved] = messages_from_dict(json.loads(before))
    assert saved.metadata["recent_memory_id"] == "b" * 32 and _BOUNDARY not in saved.metadata
    assert not recent_file.get_recent_pending(recent).replaces_boundary


@pytest.mark.parametrize("duplicate", [True, False], ids=["duplicate-id", "reset"])
async def test_rename_writes_pending_text_even_when_the_turn_is_not_unique(recent, monkeypatch, duplicate):
    original = HumanMessage("original", metadata={"chat_original_source": {"messageId": "same"}})
    recent_file.write_recent_payload(recent, messages_to_dict([original]))
    await _queue_settlement(monkeypatch, [])
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("busy")))
        await runtime.recent_history_manager.update_history([HumanMessage("queued")], "Old", compress=False)
    replacement = [original, original] if duplicate else []
    # A different process shares the disk lock but cannot invalidate this ledger.
    with recent_file.recent_file_access(recent) as path:
        recent_file.write_recent_payload_unlocked(path, messages_to_dict(replacement))
    before = recent.read_bytes()
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("busy")))
        assert (await _release("busy")).status_code == 503
    assert recent.read_bytes() == before
    pending = recent_file.get_recent_pending(recent)
    assert pending.disk_boundary_id == "settled" and [m.content for m in pending] == ["queued"]

    assert (await _release("retry")).status_code == 200
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [m.content for m in saved] == ["original"] * len(replacement) + ["queued"]
    assert all(_BOUNDARY not in m.metadata for m in saved)
    remaining = recent_file.get_recent_pending(recent)
    assert not remaining and not remaining.replaces_boundary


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


@pytest.mark.parametrize("mode", ["deadline", "cancel", "cancel-dispatched"])
async def test_queued_rename_flush_cannot_write_after_release_returns(recent, monkeypatch, mode):
    await _queue_settlement(monkeypatch, [])
    before = recent.read_bytes()
    loop = asyncio.get_running_loop()
    submit = loop.run_in_executor
    queued = asyncio.Event()
    unblock = threading.Event()
    cancel = mode != "deadline"
    monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 5 if cancel else 0.05)
    with ThreadPoolExecutor(max_workers=1) as pool:
        if mode != "cancel-dispatched":
            submit(pool, unblock.wait, 5)

        def enqueue(executor, func, *args):
            if executor is not None:
                return submit(executor, func, *args)
            if mode == "cancel-dispatched":
                # The executor already owns the job. Cancelling its future cannot stop it.
                def dispatched():
                    loop.call_soon_threadsafe(queued.set)
                    assert unblock.wait(5)
                    return func(*args)

                return submit(pool, dispatched)
            future = submit(pool, func, *args)
            queued.set()
            return future

        monkeypatch.setattr(loop, "run_in_executor", enqueue)
        release = asyncio.create_task(_release("queued"))
        try:
            await asyncio.wait_for(queued.wait(), timeout=2)
            assert runtime._reload_lock.locked()
            if cancel:
                release.cancel()
            done, _ = await asyncio.wait({release}, timeout=1)
            assert release in done, "release still waiting for the occupied executor"
            if cancel:
                with pytest.raises(asyncio.CancelledError):
                    await release
            else:
                assert (await release).status_code == 503
            assert runtime._is_character_publication_admitted("Old")
            assert not runtime._reload_lock.locked()
            assert not runtime._get_settle_lock("Old").locked()
        finally:
            unblock.set()
            await submit(pool, lambda: None)  # Run past all queued work before checking disk.
            await asyncio.gather(release, return_exceptions=True)
    assert recent.read_bytes() == before
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"
    runtime._dispose_character_engines_across_generations.assert_not_called()


async def test_rename_flush_checks_worker_deadline_again_before_writing(recent, monkeypatch):
    await _queue_settlement(monkeypatch, [])
    clock = SimpleNamespace(now=1e10)  # A different epoch from the event loop.
    patch_module_clock(monkeypatch, recent_module, monotonic=lambda: clock.now)
    read = recent_file.read_recent_text_unlocked

    def slow_read(*args, **kwargs):
        clock.now += 10
        return read(*args, **kwargs)

    monkeypatch.setattr(recent_file, "read_recent_text_unlocked", slow_read)
    write = Mock()
    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write)
    assert (await _release("slow-read")).status_code == 503
    assert clock.now > 1e10
    write.assert_not_called()
    assert recent_file.get_recent_pending(recent).disk_boundary_id == "settled"


@pytest.mark.parametrize("cancel", [False, True], ids=["deadline", "cancel"])
async def test_rename_release_drains_an_inflight_write_before_reopening(recent, monkeypatch, cancel):
    await _queue_settlement(monkeypatch, [])
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    unblock = threading.Event()
    write = recent_file.write_recent_payload_unlocked

    def blocked_write(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert unblock.wait(5)
        write(*args, **kwargs)

    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", blocked_write)
    monkeypatch.setattr(runtime, "_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS", 5 if cancel else 0.25)
    release = asyncio.create_task(_release("started"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        if cancel:
            release.cancel()
        done, _ = await asyncio.wait({release}, timeout=0.4)
        assert not done
        assert review.is_character_publication_held("Old")
        assert runtime._reload_lock.locked()
        assert runtime._get_settle_lock("Old").locked()
    finally:
        unblock.set()
        await asyncio.gather(release, return_exceptions=True)
    if cancel:
        assert release.cancelled()
    else:
        assert release.result().status_code == 503
    assert runtime._is_character_publication_admitted("Old")
    assert not recent_file.get_recent_pending(recent).replaces_boundary
    assert messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))[0].metadata[_BOUNDARY] == "settled"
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


@pytest.mark.parametrize("with_memo", [False, True])
async def test_rename_does_not_wait_for_a_dialogue_that_never_existed(recent, monkeypatch, with_memo):
    history = [SystemMessage("memo")] if with_memo else []
    recent_file.write_recent_payload(recent, messages_to_dict(history))
    write = Mock(side_effect=OSError("disk busy"))
    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write)
    await runtime.recent_history_manager.update_history([], "Old", defer_summary=True, boundary_id="settled")

    assert (await _release("no-dialogue")).status_code == 200
    write.assert_not_called()
    assert not recent_file.get_recent_pending(recent).replaces_boundary
    assert json.loads(recent.read_text(encoding="utf-8")) == messages_to_dict(history)


@pytest.mark.parametrize("disk", [[], [SystemMessage("memo")], [HumanMessage("dialogue")]])
@pytest.mark.parametrize("tail", [False, True])
async def test_rename_recovers_boundary_queued_during_read_outage(recent, monkeypatch, disk, tail):
    recent_file.write_recent_payload(recent, messages_to_dict(disk))
    manager = runtime.recent_history_manager
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "read_recent_text_unlocked", Mock(side_effect=OSError("busy")))
        with pytest.raises(RecentHistoryPendingError):
            await manager.update_history([], "Old", defer_summary=True, boundary_id="settled")
        if tail:
            await manager.update_history([HumanMessage("later")], "Old", compress=False)
        assert (await _release("unreadable")).status_code == 503
        pending = recent_file.get_recent_pending(recent)
        assert pending.disk_boundary_id == "settled"
        assert [m.content for m in pending] == (["later"] if tail else [])

    # Only the original disk dialogue is eligible. A later cache turn must
    # survive recovery without inheriting a boundary from the empty session.
    write = Mock(wraps=recent_file.write_recent_payload_unlocked)
    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write)
    assert (await _release("recovered")).status_code == 200
    target = bool(disk and isinstance(disk[0], HumanMessage))
    assert write.call_count == int(tail or target)
    pending = recent_file.get_recent_pending(recent)
    assert not pending and not pending.replaces_boundary
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    expected = [(m.content, "settled" if target else None) for m in disk]
    if tail:
        expected.append(("later", None))
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in saved] == expected


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
@pytest.mark.parametrize("dialogue", [False, True])
async def test_rename_after_restoring_read_permission(recent, dialogue):
    manager = runtime.recent_history_manager
    if not dialogue:
        recent_file.write_recent_payload(recent, [])
    try:
        recent.chmod(0)
        if os.access(recent, os.R_OK):
            pytest.skip("test process can read mode 000")
        with pytest.raises(RecentHistoryPendingError):
            await manager.update_history([], "Old", defer_summary=True, boundary_id="settled")
        await manager.update_history([HumanMessage("queued")], "Old", compress=False)
        assert (await _release("denied")).status_code == 503
    finally:
        recent.chmod(0o600)
    assert (await _release("restored")).status_code == 200
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    expected = [("Old说：disk", "settled")] if dialogue else []
    assert [(m.content, m.metadata.get(_BOUNDARY)) for m in saved] == [*expected, ("queued", None)]
    assert not recent_file.get_recent_pending(recent).replaces_boundary


async def test_rename_flushes_text_without_guessing_a_changed_unreadable_file(recent, monkeypatch):
    manager = runtime.recent_history_manager
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "read_recent_text_unlocked", Mock(side_effect=OSError("busy")))
        with pytest.raises(RecentHistoryPendingError):
            await manager.update_history([], "Old", defer_summary=True, boundary_id="settled")
        await manager.update_history([HumanMessage("queued")], "Old", compress=False)
    _sync_from_main(recent, monkeypatch)
    before = recent.read_bytes()
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", Mock(side_effect=OSError("busy")))
        assert (await _release("still-busy")).status_code == 503
    assert recent.read_bytes() == before
    pending = recent_file.get_recent_pending(recent)
    assert pending.disk_boundary_id == "settled" and [m.content for m in pending] == ["queued"]
    assert (await _release("changed")).status_code == 200
    saved = messages_from_dict(json.loads(recent.read_text(encoding="utf-8")))
    assert [m.metadata.get(_BOUNDARY) for m in saved] == ["prior", None, None]
    assert saved[-1].content == "queued"
    remaining = recent_file.get_recent_pending(recent)
    assert not remaining and not remaining.replaces_boundary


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
