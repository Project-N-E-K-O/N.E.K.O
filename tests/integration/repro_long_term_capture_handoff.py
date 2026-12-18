"""Opt-in experiment for docs/design/long-term-capture-handoff-rfc.md.

Run with pytest explicitly. All files and the simulated remote live in a
test fixture. Only the LLM response and the experimental handoff are faked.
"""

import asyncio
import json
import threading

import pytest

from memory import extraction_progress, received_messages
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_evidence_extraction import _install_factstore
from tests.unit.test_long_term_memory_sync import PublishingServer, UID, local_state, owner  # noqa: F401
from utils.file_utils import atomic_write_text
from utils.tokenize import count_tokens, tokenizer_identity


@pytest.mark.asyncio
@pytest.mark.parametrize("found", [False, True], ids=["empty", "fact"])
@pytest.mark.parametrize("policy", ["current", "write_ahead", "replay"])
async def test_cancel_during_progress(owner, monkeypatch, tmp_path, found, policy):  # noqa: F811
    """Reproduce cancellation after durable progress but before capture is queued."""
    from app.memory_server import received_extraction as receiver

    name, mid = "Neko", "7" * 32
    arrivals = owner.adapter.received_directory(UID)
    owed = owner.adapter.owed_path(UID)
    assert all(path.resolve().is_relative_to(tmp_path.resolve())
               for path in (arrivals, owed, owner.directory))
    assert not owed.exists()
    store, config = _install_factstore(str(owner.config.memory_dir))
    config.app_docs_dir = owner.config.app_docs_dir
    config.local_state_dir = owner.config.local_state_dir
    monkeypatch.setattr(receiver.runtime, "fact_store", store)
    monkeypatch.setattr(receiver, "_now_ms", lambda: 10_000_000)
    owner.adapter.mark_checked(UID, 10_000_000)
    assert received_messages.keep_arrivals(arrivals, [
        {"id": mid, "role": "user", "text": "I like green tea.", "originalTime": "1767268800000"},
    ], 1_000_000)
    usage = []

    async def model(prompt, role, **kwargs):
        assert role == name and kwargs["call_type"] == "memory_fact_extraction"
        response = ([{"text": "The user likes green tea.", "importance": 6, "entity": "master",
                      "source_indices": [1]}] if found else [])
        usage.append((count_tokens(prompt), count_tokens(json.dumps(response))))
        return response

    monkeypatch.setattr(store, "_allm_call_with_retries", model)
    loop = asyncio.get_running_loop()
    persisted = asyncio.Event()
    released = threading.Event()
    original = extraction_progress.record_processed

    def pause_worker(directory, passage, ids):
        assert passage == "a" and list(ids) == [mid]
        assert store._get_persist_alock(name).locked()
        if policy == "write_ahead":
            # Only the ordering is under test. Production must also bind the
            # intent to the correct identity and verify lifecycle admission.
            atomic_write_text(owed, "", create_parents=False, strict_dir_sync=True)
        changed = original(directory, passage, ids)
        loop.call_soon_threadsafe(persisted.set)
        if not released.wait(15):
            raise TimeoutError("test did not release progress writer")
        return changed

    with monkeypatch.context() as fault:
        fault.setattr(extraction_progress, "record_processed", pause_worker)
        task = asyncio.create_task(receiver.extract_received(name, UID))
        waiter = asyncio.create_task(persisted.wait())
        try:
            async with asyncio.timeout(15):
                await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
                if task.done():
                    pytest.fail(f"extraction returned before progress write ({task.result()})")
                task.cancel()
                await asyncio.sleep(0)
                assert not task.done()
                assert store._get_persist_alock(name).locked()
                # A slow progress worker does not take the foreground settle lock.
                async with receiver.runtime._get_settle_lock(name):
                    assert not receiver.runtime._reload_lock.locked()
        finally:
            released.set()
            waiter.cancel()
            await asyncio.gather(waiter, task, return_exceptions=True)
        assert task.cancelled()

    assert await store.aextraction_progress(name) == {"a": [mid], "b": []}
    assert len(json.loads((owner.directory / "facts.json").read_text(encoding="utf-8"))) == int(found)
    assert len(received_messages.batches(arrivals)) == 1
    # Simulate loss of in-memory requests. Keep the same disk, binding, and epoch.
    await owner.native.close()
    monkeypatch.setattr(owner.native, "_capture_intents", {})
    store._facts.clear()
    queued = []
    monkeypatch.setattr(owner.native, "queue_capture", queued.append)
    if policy == "replay":
        # Model an upgrade repair at replay, before the already-read batch is
        # discarded. Only one stable binding and no pending download here.
        local = local_state(owner) or {}
        latest = local.get("pending") or local.get("base") or {}
        covered = (latest.get("document") or {}).get("progress", {}).get("a", [])
        if mid not in covered:
            atomic_write_text(owed, "", create_parents=False, strict_dir_sync=True)

    assert await receiver.extract_received(name, UID) == 0
    assert not received_messages.batches(arrivals)
    assert len(usage) == 1
    due = await owner.native.resume_owed_capture(name)
    assert queued == ([name] if due else [])
    if policy != "current":
        assert due
    server = PublishingServer()
    if due:
        async with owner.native._views_locked(name):
            assert await asyncio.to_thread(owner.native._capture, name, False, UID, True)
        assert not owed.exists()
    await server.exchange(owner)
    await server.exchange(owner)
    if due:
        assert server.document["progress"] == {"a": [mid], "b": []}
        assert len([r for r in server.document["entries"] if r["kind"] == "fact"]) == int(found)
        assert not await owner.native.resume_owed_capture(name)
        assert server.calls.count("PUT") == 1 and server.revision == 1
    else:
        assert "PUT" not in server.calls and server.revision == 0
    print("handoff", policy, "fact", int(found), "due", int(due), "published", server.revision,
          "model_calls", len(usage), tokenizer_identity(), "prompt/output", *usage[0])
