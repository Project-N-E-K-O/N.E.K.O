"""Crash and replay at the boundary between extraction progress and snapshot capture."""

import asyncio
import json
import threading
from unittest.mock import AsyncMock

import pytest

from memory import extraction_progress, received_messages
from memory.long_term_sync import DesktopLongTermAdapter, JOURNAL, advance_view_generation, export_document, read_views
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.unit.test_evidence_extraction import _install_factstore
from tests.unit.test_long_term_memory_sync import PublishingServer, UID, local_state, owner  # noqa: F401
from utils.file_utils import atomic_write_json
from utils.llm_client import convert_to_messages

NAME = 'Neko'
MID = '7' * 32
ENTRY = {'id': MID, 'role': 'user', 'text': 'I like green tea.', 'originalTime': '1767268800000'}
FACT = {'text': 'The user likes green tea.', 'importance': 6, 'entity': 'master', 'source_indices': [1]}


@pytest.fixture
def window(owner, monkeypatch, tmp_path):  # noqa: F811
    from app.memory_server import received_extraction as receiver

    arrivals = owner.adapter.received_directory(UID)
    owed = owner.adapter.owed_path(UID)
    assert all(path.resolve().is_relative_to(tmp_path.resolve())
               for path in (arrivals, owed, owner.directory))
    assert not owed.exists()
    store, config = _install_factstore(str(owner.config.memory_dir))
    config.app_docs_dir = owner.config.app_docs_dir
    config.local_state_dir = owner.config.local_state_dir
    monkeypatch.setattr(receiver.runtime, 'fact_store', store)
    monkeypatch.setattr(receiver, '_now_ms', lambda: 10_000_000)
    monkeypatch.setattr(receiver, '_failures', {})
    monkeypatch.setattr(receiver, '_storage_retries', {})
    owner.adapter.mark_checked(UID, 10_000_000)
    assert received_messages.keep_arrivals(arrivals, [ENTRY], 1_000_000)
    model = AsyncMock(return_value=[])
    monkeypatch.setattr(store, '_allm_call_with_retries', model)
    owner.store, owner.receiver, owner.model = store, receiver, model
    owner.arrivals, owner.owed = arrivals, owed
    return owner


@pytest.mark.asyncio
@pytest.mark.parametrize('found', [False, True], ids=['empty', 'fact'])
@pytest.mark.parametrize('repair', [False, True], ids=['write-ahead', 'legacy-repair'])
async def test_cancel_during_progress(window, monkeypatch, found, repair):
    """Progress survives repeated cancellation; replay never repeats a completed model call."""
    w = window
    w.model.return_value = [FACT.copy()] if found else []
    loop = asyncio.get_running_loop()
    persisted = asyncio.Event()
    released = threading.Event()
    original = extraction_progress.record_processed
    marker = w.adapter.capture_domain(w.binding, w.runtime.writer.epoch())

    def pause_worker(directory, passage, ids, **kwargs):
        assert passage == 'a' and list(ids) == [MID]
        assert w.store._get_persist_alock(NAME).locked()
        changed = original(directory, passage, ids, **kwargs)
        loop.call_soon_threadsafe(persisted.set)
        if not released.wait(15):
            raise TimeoutError('test did not release progress writer')
        return changed

    with monkeypatch.context() as fault:
        fault.setattr(extraction_progress, 'record_processed', pause_worker)
        task = asyncio.create_task(w.receiver.extract_received(NAME, UID))
        waiter = asyncio.create_task(persisted.wait())
        try:
            async with asyncio.timeout(30):
                await asyncio.wait([task, waiter], return_when=asyncio.FIRST_COMPLETED)
                if task.done():
                    pytest.fail(f'extraction returned before progress write ({task.result()})')
                assert w.owed.read_text(encoding='utf-8') == marker
                for _ in range(3):
                    task.cancel()
                    await asyncio.sleep(0)
                    assert not task.done()
                assert w.store._get_persist_alock(NAME).locked()
                async with w.receiver.runtime._get_settle_lock(NAME):
                    assert not w.receiver.runtime._reload_lock.locked()
        finally:
            released.set()
            waiter.cancel()
            await asyncio.gather(waiter, task, return_exceptions=True)
        assert task.cancelled()
    assert await w.store.aextraction_progress(NAME) == {'a': [MID], 'b': []}
    assert len(json.loads((w.directory / 'facts.json').read_text(encoding='utf-8'))) == int(found)
    assert len(received_messages.batches(w.arrivals)) == 1
    await w.native.close()
    w.store._facts.clear()
    if repair:
        # A previous client died after saving progress, before creating its sentinel.
        w.owed.unlink()
    assert await w.receiver.extract_received(NAME, UID) == 0
    assert not received_messages.batches(w.arrivals)
    assert w.model.await_count == 1
    assert await w.native.resume_owed_capture(NAME)
    await asyncio.wait_for(w.native._capture_tasks[NAME], timeout=10)
    assert not w.owed.exists()
    server = PublishingServer()
    await server.exchange(w)
    await server.exchange(w)
    assert server.document['progress'] == {'a': [MID], 'b': []}
    assert len([r for r in server.document['entries'] if r['kind'] == 'fact']) == int(found)
    assert not await w.native.resume_owed_capture(NAME)
    assert server.calls.count('PUT') == 1 and server.revision == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('part', ['base', 'pending', 'sent', 'superseded', 'none'])
async def test_read_batch_repairs_only_progress_the_latest_upload_does_not_cover(window, part):
    w = window
    extraction_progress.record_processed(w.directory, 'a', [MID])
    doc = export_document(read_views(w.directory), 3000)
    pending = {'operationId': 'a' * 32, 'baseRevision': 0, 'document': doc}
    base = {'revision': 1, 'document': doc, 'nativeEntries': []}
    newer = dict(pending, document=dict(doc, progress={'a': [], 'b': []}))
    w.adapter.write_local(w.binding, w.runtime.writer.epoch(),
                          base=base if part in ('base', 'superseded') else None,
                          pending=newer if part == 'superseded' else pending if part == 'pending' else None,
                          sent=[pending] if part == 'sent' else [])
    assert await w.receiver.extract_received(NAME, UID) == 0
    assert not received_messages.batches(w.arrivals)
    w.model.assert_not_awaited()
    assert w.owed.exists() == (part in ('sent', 'superseded', 'none'))
    if part == 'pending':
        assert local_state(w)['base'] is None
        assert local_state(w)['pending']['operationId'] == pending['operationId']


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['before_marker', 'after_marker', 'progress'])
async def test_handoff_storage_failure_retries_without_poisoning_the_sync_writer(window, monkeypatch, fault):
    w = window
    w.model.return_value = [FACT.copy()]
    original = DesktopLongTermAdapter.mark_capture_owed

    def fail(adapter, binding, epoch):
        if fault != 'before_marker':
            original(adapter, binding, epoch)
        raise OSError('disk full')

    def fail_progress(*args, **kwargs):
        kwargs['before_write']()
        raise PermissionError('read only')

    with monkeypatch.context() as patch:
        if fault == 'progress':
            patch.setattr(extraction_progress, 'record_processed', fail_progress)
        else:
            patch.setattr(DesktopLongTermAdapter, 'mark_capture_owed', fail)
        assert await w.receiver.extract_received(NAME, UID) == 0
        assert await w.store.aextraction_progress(NAME) == {'a': [], 'b': []}
        assert w.owed.exists() == (fault != 'before_marker')
        assert len(received_messages.batches(w.arrivals)) == 1
        assert not w.receiver._failures
    w.runtime.writer.check()
    assert await w.receiver.extract_received(NAME, UID) == 0
    assert w.model.await_count == 1
    key, delay, until = w.receiver._storage_retries[UID]
    assert delay == 2 * w.receiver.CHECK_INTERVAL_SECONDS
    w.receiver._storage_retries[UID] = (key, delay, until - delay)
    assert await w.receiver.extract_received(NAME, UID) == 1
    assert not w.receiver._storage_retries
    assert await w.store.aextraction_progress(NAME) == {'a': [MID], 'b': []}
    assert len(json.loads((w.directory / 'facts.json').read_text(encoding='utf-8'))) == 1
    assert w.owed.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('transition', [
    'rebind', 'disable', 'epoch', 'replace', 'rename', 'release', 'reload', 'generation', 'incoming', 'pending',
])
async def test_change_while_model_is_running_cannot_commit_to_new_views(window, monkeypatch, transition):
    w = window
    old_facts = (w.directory / 'facts.json').read_bytes()
    from app.memory_server import review

    async def transition_during_model(*args, **kwargs):
        if transition == 'rebind':
            monkeypatch.setattr(w.native, '_binding', lambda uid: dict(w.binding, generation=w.binding['generation'] + 1))
        elif transition == 'disable':
            monkeypatch.setattr(w.native, '_binding', lambda uid: None)
        elif transition == 'epoch':
            monkeypatch.setattr(w.runtime.writer, 'epoch', lambda: ('f' * 32, 'e' * 32))
        elif transition == 'replace':
            w.characters['猫娘'][NAME]['_reserved']['character_uid'] = 'b' * 32
        elif transition == 'rename':
            w.characters['猫娘']['New'] = w.characters['猫娘'].pop(NAME)
            w.directory.rename(w.directory.parent / 'New')
        elif transition == 'release':
            review._retired_derived_task_names.add(NAME)
        elif transition == 'reload':
            monkeypatch.setattr(w.native.runtime, 'fact_store', object())
        elif transition == 'generation':
            advance_view_generation(w.directory)
        elif transition == 'incoming':
            w.adapter.incoming_path(UID).write_text('{}', encoding='utf-8')
        elif transition == 'pending':
            atomic_write_json(w.directory / JOURNAL, {'version': 1, 'phase': 'pending'})
        return [FACT.copy()]

    w.model.side_effect = transition_during_model
    assert await w.receiver.extract_received(NAME, UID) == 0
    w.model.assert_awaited_once()
    assert len(received_messages.batches(w.arrivals)) == 1
    assert not w.owed.exists()
    if transition == 'rename':
        assert not w.directory.exists()
    else:
        assert (w.directory / 'facts.json').read_bytes() == old_facts
        assert await w.store.aextraction_progress(NAME) == {'a': [], 'b': []}


@pytest.mark.asyncio
@pytest.mark.parametrize('passage', ['a', 'b'])
@pytest.mark.parametrize('found', [False, True])
async def test_local_passes_stage_before_progress_and_only_for_a_new_shared_id(window, monkeypatch, passage, found):
    from app.memory_server.extraction_handoff import begin_extraction

    w = window
    messages = convert_to_messages(received_messages.message_dicts([ENTRY]))
    guard = await begin_extraction(w.store, NAME)
    answer = [FACT.copy()] if found else []
    monkeypatch.setattr(w.store, '_allm_extract_facts', AsyncMock(return_value=answer))
    monkeypatch.setattr(w.store, '_allm_extract_facts_with_known_pool', AsyncMock(return_value=answer))

    async def run():
        if passage == 'a':
            await w.store.aextract_facts_and_detect_signals(NAME, messages, judge=False, handoff=guard)
        else:
            await w.store.aextract_facts_with_known_pool(NAME, messages, [], handoff=guard)

    await run()
    assert (await w.store.aextraction_progress(NAME))[passage] == [MID]
    assert w.owed.exists()
    assert w.native._capture(NAME, False)
    assert not w.owed.exists()
    await run()
    assert not w.owed.exists()


@pytest.mark.asyncio
async def test_owed_request_cannot_publish_after_grant_switch(window, monkeypatch):
    w = window
    assert await w.receiver.extract_received(NAME, UID) == 1
    old_mark = w.owed.read_bytes()
    assert await w.native.resume_owed_capture(NAME)
    monkeypatch.setattr(w.native, '_binding', lambda uid: dict(w.binding, owner_id='another-owner'))
    await asyncio.wait_for(w.native._capture_tasks[NAME], timeout=10)
    assert not await w.native.resume_owed_capture(NAME)
    assert w.owed.read_bytes() == old_mark
    assert local_state(w) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('when', ['check', 'facts', 'pin'])
async def test_an_old_batch_never_writes_to_a_new_owner(window, monkeypatch, when):
    import time
    from app.memory_server import routes
    from memory.pinned_facts import PinnedFactStore
    w = window
    monkeypatch.setattr(routes, '_published_locale_identities', {})
    w.model.return_value = [dict(FACT, pin=True)]

    def switch():
        w.directory.rename(w.directory.with_name('old'))
        w.directory.mkdir()
        atomic_write_json(w.directory / 'facts.json', [])
        routes._replace_locale_identity(NAME)

    if when == 'check':
        check = w.receiver._snapshot_checked_at

        def checked(uid):
            result = check(uid)
            w.adapter.forget(uid)
            monkeypatch.setattr(w.native, '_binding', lambda uid: dict(w.binding, owner_id='next'))
            return result

        monkeypatch.setattr(w.receiver, '_snapshot_checked_at', checked)
    elif when == 'facts':
        save = w.store.asave_facts

        async def rebind(*args, **kwargs):
            monkeypatch.setattr(w.native, '_binding', lambda uid: dict(w.binding, generation=w.binding['generation'] + 1))
            return await save(*args, **kwargs)

        monkeypatch.setattr(w.store, 'asave_facts', rebind)
    else:
        pins = PinnedFactStore()
        pins._config_manager = w.store._config_manager
        w.store.attach_pinned_fact_store(pins)
        received_messages.discard([batch['path'] for batch in received_messages.batches(w.arrivals)])
        fresh = dict(ENTRY, originalTime=str(int(time.time() * 1000)))
        assert received_messages.keep_arrivals(w.arrivals, [fresh], 1_000_000)
        get_snapshot = pins.aget_snapshot

        async def replace(*args, **kwargs):
            snapshot = await get_snapshot(*args, **kwargs)
            switch()
            return snapshot

        monkeypatch.setattr(pins, 'aget_snapshot', replace)

    assert await w.receiver.extract_received(NAME, UID) == 0
    if when == 'check':
        w.model.assert_not_awaited()
    if when == 'pin':
        assert w.directory.with_name('old').is_dir()
    else:
        assert not w.owed.exists()
    assert not (w.directory / 'pinned_facts.json').exists()
    assert json.loads((w.directory / 'facts.json').read_bytes()) == []


@pytest.mark.asyncio
@pytest.mark.parametrize('bound', [True, False])
@pytest.mark.parametrize('transition', ['sql', 'model'])
async def test_local_extraction_pins_identity_before_reading_the_window(window, monkeypatch, bound, transition):
    from datetime import datetime
    from types import SimpleNamespace
    from app.memory_server import signal_extraction as signal, routes
    w = window
    monkeypatch.setattr(routes, '_published_locale_identities', {})
    monkeypatch.setattr(signal, '_signal_check_state', {})
    monkeypatch.setattr(signal, '_signal_check_should_run', lambda *args: True)
    monkeypatch.setattr(signal.gates, '_ais_powerful_memory_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(signal.outbox_infra, '_cache_index_ready', AsyncMock(return_value=True))
    monkeypatch.setattr(signal, '_organizes', lambda name: False)
    monkeypatch.setattr(signal, '_extract_user_messages_from_rows', lambda rows: ['synthetic'])
    monkeypatch.setattr(signal, '_extract_role_tagged_messages_from_rows',
                        lambda rows: received_messages.message_dicts([ENTRY]))
    if not bound:
        monkeypatch.setattr(w.native, '_binding', lambda uid: None)

    async def invoke(name, operation):
        return await operation(name)

    async def rows(*args, **kwargs):
        if transition == 'sql':
            routes._replace_locale_identity(NAME)
        return [(datetime.now().isoformat(), 'synthetic')]

    async def model(*args, **kwargs):
        if transition == 'model':
            routes._replace_locale_identity(NAME)
        return [FACT.copy()]

    mock = AsyncMock(side_effect=model)
    monkeypatch.setattr(signal, '_run_signal_check_with_character_locale', invoke)
    monkeypatch.setattr(signal.runtime, 'time_manager', SimpleNamespace(aretrieve_original_by_timeframe=rows))
    monkeypatch.setattr(w.store, '_allm_extract_facts', mock)
    await signal._periodic_signal_extraction_loop(single_tick=True)
    assert routes._published_locale_identities.get(NAME) is not None
    assert mock.await_count == int(transition == 'model')
    assert json.loads((w.directory / 'facts.json').read_bytes()) == []
    assert not w.owed.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('replaced', [False, True])
async def test_a_reload_puts_the_extraction_off_unless_the_character_changed_too(window, monkeypatch, replaced):
    """Creating or renaming any character rebuilds the stores under an extraction that waits for the model."""
    from app.memory_server import routes, runtime as memory_runtime
    from app.memory_server.extraction_handoff import ExtractionDeferred, ExtractionOwnerChanged, begin_extraction

    monkeypatch.setattr(routes, '_published_locale_identities', {})
    handoff = await begin_extraction(window.store, NAME)
    monkeypatch.setattr(memory_runtime, 'fact_store', object())
    if replaced:
        routes._replace_locale_identity(NAME)
    with pytest.raises(ExtractionDeferred) as stopped:
        await handoff.check_current()
    assert isinstance(stopped.value, ExtractionOwnerChanged) == replaced


@pytest.mark.asyncio
async def test_an_unfinished_write_puts_the_extraction_off_without_a_writer_too(window, monkeypatch):
    from unittest.mock import Mock

    from app.memory_server import extraction_handoff

    monkeypatch.setattr(window.native, '_authority', lambda: None)
    monkeypatch.setattr(extraction_handoff, 'require_consistent_views',
                        Mock(side_effect=extraction_handoff.LongTermMemoryRecoveryRequired()))
    with pytest.raises(extraction_handoff.ExtractionDeferred):
        await extraction_handoff.begin_extraction(window.store, NAME)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['locked', 'epoch'])
async def test_a_quarantined_writer_puts_the_extraction_off(window, monkeypatch, fault):
    from unittest.mock import Mock

    from app.memory_server.extraction_handoff import ExtractionDeferred, ExtractionOwnerChanged, begin_extraction
    from services.chat_sync.writer import WriterQuarantined

    monkeypatch.setattr(type(window.runtime.writer), fault, Mock(side_effect=WriterQuarantined()))
    with pytest.raises(ExtractionDeferred) as stopped:
        await begin_extraction(window.store, NAME)
    # It lasts until the user acts, so the start of the unread chat has to be kept.
    assert not isinstance(stopped.value, ExtractionOwnerChanged)


@pytest.mark.asyncio
async def test_index_write_retires_before_periodic_release(window, monkeypatch):
    from memory.timeindex import TimeIndexedMemory
    w = window
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()

    def paused(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        try:
            assert release.wait(15)
        finally:
            finished.set()
        return True

    indexer = TimeIndexedMemory.__new__(TimeIndexedMemory)
    indexer.index_fact = paused
    indexer.adelete_fact_from_index = AsyncMock(return_value=True)
    indexer.asearch_similar_facts = AsyncMock(return_value=[])
    w.store._time_indexed = indexer
    monkeypatch.setattr(w.store, '_aensure_fact_index_backfilled', AsyncMock(return_value=True))
    w.model.return_value = [FACT.copy()]
    gate = w.receiver.runtime.lifecycle_gate
    task = asyncio.create_task(w.receiver.extract_received(NAME, UID))
    try:
        await asyncio.wait_for(entered.wait(), timeout=15)
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        with gate.releasing_character(NAME):
            assert not await gate.wait_for_periodic_writes(NAME, loop.time() + .05)
        assert not finished.is_set() and not task.done()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and finished.is_set()
    assert await gate.wait_for_periodic_writes(NAME, loop.time() + 1)


@pytest.mark.asyncio
@pytest.mark.parametrize('store', ['facts', 'reflections', 'persona'])
async def test_snapshot_does_not_claim_foreground_locks_before_a_queued_writer(window, store):
    """A lock that has just woken a FIFO waiter appears unlocked for one turn."""
    w = window
    rt = w.native.runtime
    lock = {
        'facts': w.store._get_persist_alock(NAME), 'reflections': rt.reflection_engine._get_alock(NAME),
        'persona': rt.persona_manager._get_alock(NAME),
    }[store]
    entered, release = asyncio.Event(), asyncio.Event()

    async def next_writer():
        async with lock:
            entered.set()
            await release.wait()

    async def snapshot():
        async with w.native._views_locked(NAME):
            return True

    await lock.acquire()
    writer = asyncio.create_task(next_writer())
    await asyncio.sleep(0)
    task = asyncio.create_task(snapshot())
    lock.release()
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert not task.done()
        assert not rt._get_settle_lock(NAME).locked()
        assert not rt._reload_lock.locked()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(writer, task), timeout=5)


@pytest.mark.asyncio
@pytest.mark.parametrize('mark', ['absent', 'legacy', 'scoped'])
async def test_pending_maintenance_cannot_relabel_an_old_grant_after_reenable(window, monkeypatch, mark):
    from tests.unit import test_chat_sync_runtime as service
    from app.memory_server.extraction_handoff import begin_extraction, ExtractionDeferred

    w = window
    extraction_progress.record_processed(w.directory, 'a', [MID])
    epoch = w.runtime.writer.epoch()
    if mark == 'scoped':
        w.adapter.mark_capture_owed(w.binding, epoch)
    elif mark == 'legacy':
        w.owed.touch()
    guard = await begin_extraction(w.store, NAME)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    original = w.native._touch_owed_mark

    def paused(*args):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(w.native, '_touch_owed_mark', paused)
    task = asyncio.create_task(w.native.aqueue_capture_after_extraction(NAME))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await w.runtime.pause(UID)
        monkeypatch.setattr(service, 'BINDING', 'd' * 32)
        await w.runtime.enable(UID, NAME)
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=5)
    renewed = w.native._binding(UID)
    assert renewed['binding_id'] != w.binding['binding_id']
    assert renewed['generation'] != w.binding['generation']
    with pytest.raises(ExtractionDeferred):
        await guard.schedule()
    assert NAME not in w.native._extraction_captures
    assert w.adapter.capture_owed(w.binding, epoch) == (mark != 'absent')
    if mark == 'legacy':
        # Old empty hints can still trigger a fresh comparison on the regular poll.
        assert w.owed.read_bytes() == b''
    else:
        assert not w.adapter.capture_owed(renewed, epoch)
        assert not await w.native.resume_owed_capture(NAME)
        assert not w.native._capture(NAME, None, UID, True)
    assert not w.adapter.read_local(renewed, epoch)


@pytest.mark.asyncio
async def test_unreadable_capture_marker_does_not_quarantine_registered_databases(window, monkeypatch):
    from pathlib import Path
    w = window
    w.adapter.mark_capture_owed(w.binding, w.runtime.writer.epoch())
    read_bytes = Path.read_bytes

    def deny(path):
        if path == w.owed:
            raise PermissionError('synthetic')
        return read_bytes(path)

    with monkeypatch.context() as fault:
        fault.setattr(Path, 'read_bytes', deny)
        with pytest.raises(ValueError, match='long_term_memory_save_failed'):
            w.native._capture(NAME, None, UID, True)
    w.runtime.writer.check()
    assert w.owed.exists()


@pytest.mark.asyncio
async def test_settled_proof_survives_marker_failure_until_authorized_progress(window, monkeypatch):
    from app.memory_server.extraction_handoff import begin_extraction, ExtractionDeferred
    from tests.unit.test_retirement_review_cap import _retirements, _reviewer, _queue, _trusted_sync_message
    w = window
    _retirements(w.directory, 25, ['sync:' + letter * 32 for letter in 'abc'])
    monkeypatch.setattr(w.store, '_allm_call_with_retries', _reviewer([]))
    guard = await begin_extraction(w.store, NAME)
    messages = [_trusted_sync_message(letter, 1000) for letter in 'abc']
    facts = [{'entity': 'master', 'text': f'fact {i}', 'source_indices': [i + 1]} for i in range(3)]

    async def persist(rows, inputs):
        return await w.store._apersist_new_facts(NAME, rows, source_messages=inputs, progress_pass='a', handoff=guard)

    await persist(facts, messages)
    assert (await w.store.aextraction_progress(NAME))['a'] == ['a' * 32, 'b' * 32]
    saved = _queue(w.directory)
    assert len(saved) == 1
    w.owed.unlink()

    def fail(*args):
        raise OSError('disk full')

    with monkeypatch.context() as patch:
        patch.setattr(DesktopLongTermAdapter, 'mark_capture_owed', fail)
        with pytest.raises(ExtractionDeferred):
            await persist([], [])
    assert _queue(w.directory) == saved
    assert (await w.store.aextraction_progress(NAME))['a'] == ['a' * 32, 'b' * 32]
    await persist([], [])
    assert not _queue(w.directory)
    assert (await w.store.aextraction_progress(NAME))['a'] == [letter * 32 for letter in 'abc']
    assert w.owed.exists()


@pytest.mark.asyncio
async def test_failed_best_effort_extraction_is_not_a_confirmed_empty_pass(window, monkeypatch):
    from app.memory_server.extraction_handoff import begin_extraction
    w = window
    monkeypatch.setattr(w.store, '_allm_extract_facts', AsyncMock(return_value=None))
    messages = convert_to_messages(received_messages.message_dicts([ENTRY]))
    guard = await begin_extraction(w.store, NAME)
    assert await w.store.extract_facts(messages, NAME, handoff=guard) == []
    assert (await w.store.aextraction_progress(NAME))['a'] == []
    assert not w.owed.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['capture', 'inbox', 'closed', 'organizer'])
async def test_busy_chat_writer_does_not_block_the_foreground_or_lose_pending_work(window, monkeypatch, kind):
    from services.chat_sync.writer import WriterBusy
    from tests.unit.test_long_term_memory_sync import stage

    w = window
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    rt = w.native.runtime
    writer = w.runtime.writer
    journal = w.directory / JOURNAL
    if kind == 'inbox':
        await stage(w)
    elif kind == 'closed':
        atomic_write_json(journal, w.native._archive_cleanup_journal(w.binding, writer.epoch(), 'download:1'))
    elif kind == 'organizer':
        monkeypatch.setattr(w.native, '_organizer_rank', AsyncMock(return_value=0))
        # Contention starts after the unlocked publication preflight.
        monkeypatch.setattr(w.native, '_publishable', lambda uid: True)
    else:
        w.adapter.mark_capture_owed(w.binding, writer.epoch())

    def other_character():
        with writer.locked():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)

    task = asyncio.create_task(asyncio.to_thread(other_character))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            if kind == 'inbox':
                assert not await w.native.consume(UID)
                assert w.adapter.incoming_path(UID).is_file()
            elif kind == 'closed':
                await w.native.recover_pending_snapshot(NAME)
                assert journal.is_file()
            elif kind == 'organizer':
                assert not await w.native.tend_organizer(NAME)
            else:
                with pytest.raises(WriterBusy):
                    async with w.native._views_locked(NAME):
                        await w.native._complete_file_commit(w.native._capture, NAME, None, UID, True)
                assert w.owed.is_file()
            assert not rt._get_settle_lock(NAME).locked() and not rt._reload_lock.locked()
    finally:
        release.set()
        await task
    writer.check()
    if kind == 'inbox':
        assert await w.native.consume(UID)
        assert not w.adapter.incoming_path(UID).exists()
    elif kind == 'closed':
        await w.native.recover_pending_snapshot(NAME)
        assert not journal.exists()
    elif kind == 'capture':
        assert not w.native._capture(NAME, None, UID, True)
        assert not w.owed.exists()


@pytest.mark.asyncio
async def test_nonblocking_file_lock_does_not_fault_the_writer(window):
    from filelock import FileLock
    from services.chat_sync.writer import WriterBusy
    writer = window.runtime.writer
    epoch = writer.epoch()
    with FileLock(str(writer.path) + '.lock', timeout=2):
        with pytest.raises(WriterBusy):
            with writer.locked(blocking=False):
                pytest.fail('writer entered despite another owner holding the file lock')
    assert writer.epoch() == epoch


@pytest.mark.asyncio
async def test_cloud_restore_fence_leaves_received_progress_retryable(window, monkeypatch):
    from utils.cloudsave_runtime import ROOT_MODE_MAINTENANCE_READONLY
    w = window

    async def model(*args, **kwargs):
        monkeypatch.setattr(w.store._config_manager, 'load_root_state', lambda: {'mode': ROOT_MODE_MAINTENANCE_READONLY})
        return []

    w.model.side_effect = model
    assert await w.receiver.extract_received(NAME, UID) == 0
    w.model.assert_awaited_once()
    assert not w.owed.exists()
    assert len(received_messages.batches(w.arrivals)) == 1
    assert (await w.store.aextraction_progress(NAME))['a'] == []
    assert not w.receiver._failures
    w.runtime.writer.check()


@pytest.mark.asyncio
async def test_same_operation_is_retried_across_owed_rechecks(window):
    w = window
    assert await w.receiver.extract_received(NAME, UID) == 1
    assert w.native._capture(NAME, None, UID, True)
    pending = local_state(w)['pending']
    w.adapter.mark_capture_owed(w.binding, w.runtime.writer.epoch())
    assert not w.native._capture(NAME, None, UID, True)
    assert local_state(w)['pending'] == pending
    assert not w.owed.exists()


@pytest.fixture
def judgment(window, monkeypatch):
    """A confirmed organizer, one pending fact and two real event-backed targets."""
    from app.memory_server import routes, signal_extraction as signal
    from memory import organizer
    from tests.unit.test_evidence_apply_signal import _install

    w = window
    log, store, persona, reflections, cm = _install(str(w.config.memory_dir))
    cm.app_docs_dir = w.config.app_docs_dir
    cm.local_state_dir = w.config.local_state_dir
    for role, manager in (('fact_store', store), ('persona_manager', persona), ('reflection_engine', reflections),
                          ('event_log', log)):
        monkeypatch.setattr(signal.runtime, role, manager)
    w.store, w.log, w.signal = store, log, signal
    w.facts = w.directory / 'facts.json'
    created = '2026-04-22T10:00:00'
    w.row = dict(id='shared', entity='master', text='Tea', importance=7,
                 signal_processed=False, created_at=created, source_message_ids=['sync:' + MID])
    atomic_write_json(w.facts, [w.row])
    target = dict(text='Tea', reinforcement=1, created_at=created)
    atomic_write_json(reflections._reflections_path(NAME), [
        dict(target, id='r1', entity='master', status='confirmed', source_fact_ids=[]),
    ])
    atomic_write_json(persona._persona_path(NAME), {'master': {'facts': [dict(target, id='p1')]}})
    document = export_document(read_views(w.directory), 3_000_000)
    device = w.native._device_id(w.runtime.writer)
    document['organizer'] = organizer.claim(device, organizer.RANK_DESKTOP_EVIDENCE, 3_000_000)
    base = {'revision': 1, 'document': document, 'nativeEntries': document['entries']}
    w.adapter.write_local(w.binding, w.runtime.writer.epoch(), base=base, pending=None, sent=[])
    monkeypatch.setattr(organizer, '_gate', w.native.organizes)
    monkeypatch.setattr(routes, '_published_locale_identities', {})
    monkeypatch.setattr(reflections, 'aauto_promote_stale', AsyncMock())
    monkeypatch.setattr(store, '_aload_signal_targets', AsyncMock(return_value=[{'id': 'r1'}, {'id': 'p1'}]))
    votes = [dict(signal='reinforces', source_fact_id='shared', target_type=kind, entity_key='master', target_id=target)
             for kind, target in [('reflection', 'r1'), ('persona', 'p1')]]
    monkeypatch.setattr(store, '_allm_detect_signals', AsyncMock(return_value=votes))
    assert w.native.organizes(NAME)
    return w


def _judge_tick(w, monkeypatch, path, *, legacy=False):
    if path == 'pending':
        monkeypatch.setattr(w.signal, '_signal_check_state', {NAME: {'turns_since': 0, 'last_check_ts': None}})
        return w.signal._judge_pending(NAME)

    from datetime import datetime
    from types import SimpleNamespace

    signal = w.signal
    monkeypatch.setattr(signal, '_signal_check_state', {NAME: {'turns_since': 1, 'last_check_ts': None}})
    monkeypatch.setattr(signal.gates, '_is_idle', lambda: True)
    monkeypatch.setattr(signal.gates, '_ais_powerful_memory_enabled', AsyncMock(return_value=True))
    monkeypatch.setattr(signal.outbox_infra, '_cache_index_ready', AsyncMock(return_value=True))
    monkeypatch.setattr(signal, '_run_signal_check_with_character_locale', lambda name, operation: operation(name))
    # No shared ID on a legacy desktop row. A repeated window would pay for Stage-1 again.
    msg = received_messages.message_dicts([ENTRY])[0]
    if legacy:
        msg['data'].pop('metadata')
    rows = AsyncMock(return_value=[(datetime.now().isoformat(), 'synthetic', msg)])
    monkeypatch.setattr(signal.runtime, 'time_manager', SimpleNamespace(aretrieve_original_by_timeframe=rows))
    monkeypatch.setattr(w.store, '_allm_extract_facts', AsyncMock(return_value=[]))
    return signal._periodic_signal_extraction_loop(single_tick=True)


def _judgment_state(w):
    views = read_views(w.directory)
    return (views['facts'][0]['signal_processed'], views['reflections'][0]['reinforcement'],
            views['persona']['master']['facts'][0]['reinforcement'], len(w.log.read_since(NAME, None)))


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['pending', 'a'])
@pytest.mark.parametrize('when_waiting', ['unchanged', 'snapshot', 'replacement', 'paused', 'marker', 'busy'])
async def test_judgment_rechecks_original_window_under_settlement(judgment, monkeypatch, path, when_waiting):
    from datetime import datetime, timedelta
    from app.memory_server import routes
    w = judgment
    lock = w.native.runtime._get_settle_lock(NAME)
    waiting = asyncio.Event()
    acquire = lock.acquire
    persist = w.store._get_persist_alock(NAME)

    async def observe():
        waiting.set()
        return await acquire()

    def no_space(*args):
        raise OSError('synthetic storage fault')

    with monkeypatch.context() as patch:
        async with lock:
            patch.setattr(lock, 'acquire', observe)
            task = asyncio.create_task(_judge_tick(w, monkeypatch, path))
            await asyncio.wait_for(waiting.wait(), 10)
            assert w.store._allm_detect_signals.await_count == 1
            if when_waiting in ('replacement', 'snapshot'):
                if when_waiting == 'snapshot':
                    advance_view_generation(w.directory)
                else:
                    routes._replace_locale_identity(NAME)
                atomic_write_json(w.facts, [dict(w.row, text='Fresh tea')])
                w.store._facts.clear()
            elif when_waiting == 'paused':
                await w.runtime.pause(UID)
            elif when_waiting == 'marker':
                patch.setattr(DesktopLongTermAdapter, 'mark_capture_owed', no_space)
            elif when_waiting == 'busy':
                await persist.acquire()
        try:
            await asyncio.wait_for(task, 10)
        finally:
            if when_waiting == 'busy':
                persist.release()
    success = when_waiting == 'unchanged'
    assert _judgment_state(w) == ((True, 1.5, 1.5, 2) if success else (False, 1, 1, 0))
    if path == 'a':
        state = w.signal._signal_check_state.get(NAME, {})
        if success or when_waiting == 'busy':
            assert state['last_check_ts'] and not state['unread']
        elif when_waiting == 'replacement':
            # The messages went with the replaced character.
            assert not state
        else:
            # Not read, and a cold start stays where it began instead of following the clock.
            assert datetime.fromisoformat(state['last_check_ts']) < datetime.now() - timedelta(minutes=9)
            assert state['unread'] and state['turns_since'] == 1
    if success:
        assert w.owed.exists()
    if when_waiting in ('marker', 'busy'):
        w.runtime.writer.check()
        await w.native.close()
        w.store._facts.clear()
        # By the time it is asked for again, the pause after the failed save is over.
        paused = w.signal._signal_check_state.get(NAME, {}).pop('pauses', {})
        assert ('judge' in paused) == (when_waiting == 'marker')
        await w.signal._judge_pending(NAME)
        assert _judgment_state(w) == (True, 1.5, 1.5, 2)
        assert w.owed.exists()
        await w.native.close()
        assert await w.native.resume_owed_capture(NAME)
        await asyncio.wait_for(w.native._capture_tasks[NAME], 10)
        pending = local_state(w)['pending']['document']
        fact = next(e for e in pending['entries'] if e['id'] == 'shared')
        assert fact['metadata']['signalJudged']


@pytest.mark.asyncio
@pytest.mark.parametrize('busy', ['persist', 'persist_scoped', 'writer', 'writer_empty'])
@pytest.mark.parametrize('bound', [True, False])
async def test_busy_judgment_leaves_only_stage_two_for_the_next_tick(judgment, monkeypatch, busy, bound):
    from app.memory_server.extraction_handoff import ExtractionHandoff
    from services.chat_sync.writer import WriterBusy

    w = judgment
    if not bound:
        await w.runtime.pause(UID)
    if busy == 'persist_scoped':
        from memory.scopes import MemorySubject

        scoped = dict(w.row, text='Group tea', signal_processed=False,
                      **MemorySubject.group_chat('qq', '1234').as_entry_fields())
        atomic_write_json(w.facts, [w.row, scoped])
    if busy == 'writer_empty':
        w.store._allm_detect_signals.return_value = []
    busy_writer = busy in ('writer', 'writer_empty')
    persist = w.store._get_persist_alock(NAME)
    tick = _judge_tick(w, monkeypatch, 'a', legacy=True)

    async def before_dispatch(*args):
        await persist.acquire()
        return w.store._allm_detect_signals.return_value

    with monkeypatch.context() as patch:
        if not busy_writer:
            patch.setattr(w.store._allm_detect_signals, 'side_effect', before_dispatch)
        else:
            blocked = AsyncMock(side_effect=WriterBusy)
            patch.setattr(ExtractionHandoff, 'commit_judgment', blocked)
        try:
            await asyncio.wait_for(tick, 10)
            if busy == 'persist_scoped':
                # Another writer saves after A advanced. The group's flag must stay local.
                assert [r['signal_processed'] for r in json.loads(w.facts.read_bytes())] == [False, True]
                assert w.signal._signal_check_state[NAME]['last_check_ts']
                await w.store.asave_facts(NAME)
        finally:
            if not busy_writer:
                assert persist.locked()
                persist.release()
    if busy_writer:
        blocked.assert_awaited_once_with()
    assert _judgment_state(w) == (False, 1, 1, 0)
    assert w.owed.exists() == bound
    assert not (await w.store.aextraction_progress(NAME))['a']
    promote = w.signal.runtime.reflection_engine.aauto_promote_stale
    promote.assert_not_awaited()
    state = w.signal._signal_check_state[NAME]
    assert state['last_check_ts'] and state['turns_since'] == 0
    assert state['last_a_msg_ts'] and state['b_tick_counter'] == 1
    w.store._facts.clear()
    await w.signal._periodic_signal_extraction_loop(single_tick=True)
    assert w.store._allm_extract_facts.await_count == 1
    assert w.store._allm_detect_signals.await_count == 2
    assert _judgment_state(w) == ((True, 1, 1, 0) if busy == 'writer_empty' else (True, 1.5, 1.5, 2))
    assert state['b_tick_counter'] == 1
    promote.assert_awaited_once_with(NAME)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [
    'cache_only', 'cache_same_id', 'cache_other_entity', 'cache_other_entity_empty',
    'local_replaced', 'registration', 'after_votes',
])
async def test_busy_judgment_cannot_skip_a_window_without_a_safe_handoff(judgment, monkeypatch, failure):
    from app.memory_server import routes
    from app.memory_server.extraction_handoff import ExtractionHandoff
    from services.chat_sync.writer import WriterBusy

    w = judgment
    if failure.startswith('cache_'):
        # Another writer's hot pool can still roll back. A bare ID cannot identify the entity.
        rows = await w.store.aload_facts(NAME)
        extra = ('volatile', 'master') if failure == 'cache_only' else ('shared', 'neko')
        if failure.startswith('cache_other_entity'):
            rows[0]['entity'] = 'neko'
            if failure == 'cache_other_entity_empty':
                w.store._allm_detect_signals.return_value = []
        else:
            rows.append(dict(w.row, id=extra[0], entity=extra[1], text='Not on disk'))
    if failure == 'local_replaced':
        await w.runtime.pause(UID)

    def blocked():
        if failure == 'local_replaced':
            routes._replace_locale_identity(NAME)
        raise WriterBusy

    if failure == 'after_votes':
        hit = AsyncMock(side_effect=WriterBusy)
        monkeypatch.setattr(w.store, 'amark_signal_processed', hit)
    else:
        hit = AsyncMock(side_effect=blocked)
        monkeypatch.setattr(ExtractionHandoff, 'commit_judgment', hit)
    if failure == 'registration':
        from unittest.mock import Mock
        no_space = Mock(side_effect=OSError('synthetic marker failure'))
        monkeypatch.setattr(DesktopLongTermAdapter, 'mark_capture_owed', no_space)
    await _judge_tick(w, monkeypatch, 'a', legacy=True)
    hit.assert_awaited_once()
    if failure == 'registration':
        no_space.assert_called_once()
    if failure.startswith('cache_'):
        batch = w.store._allm_detect_signals.await_args.args[1]
        expected = [extra] if failure.startswith('cache_other_entity') else [('shared', 'master'), extra]
        assert sorted((r['id'], r['entity']) for r in batch) == sorted(expected)
        assert [(r['id'], r['entity']) for r in json.loads(w.facts.read_bytes())] == [('shared', 'master')]
    state = w.signal._signal_check_state.get(NAME, {})
    if failure == 'local_replaced':
        # Where the old character's extraction stood went with it.
        assert not state
    else:
        # A deferral keeps the start of a cold window, and so do votes that could not be saved;
        # either way nothing counts as read.
        assert bool(state.get('unread')) == bool(state['last_check_ts']) == (failure in ('registration', 'after_votes'))
        assert state['turns_since'] == 1
    assert not state.get('b_tick_counter') and not state.get('last_a_msg_ts')
    w.signal.runtime.reflection_engine.aauto_promote_stale.assert_not_awaited()
    assert _judgment_state(w) == ((False, 1.5, 1.5, 2) if failure == 'after_votes' else (False, 1, 1, 0))
    w.runtime.writer.check()


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['reflection', 'persona'])
async def test_busy_judgment_target_does_not_block_settlement_or_duplicate_other_votes(judgment, target):
    w = judgment
    rt = w.signal.runtime
    engine = rt.reflection_engine if target == 'reflection' else rt.persona_manager
    async with engine._get_alock(NAME):
        task = asyncio.create_task(w.signal._judge_pending(NAME))
        # A blocked writer is not cancellable until it retires. Release its
        # lock before surfacing a timeout so the fixture can still shut down.
        done, _ = await asyncio.wait([task], timeout=5)
        released = not rt._get_settle_lock(NAME).locked()
    await asyncio.wait_for(task, 5)
    assert done and released
    assert _judgment_state(w) == ((False, 1, 1.5, 1) if target == 'reflection' else (False, 1.5, 1, 1))
    await w.signal._judge_pending(NAME)
    assert _judgment_state(w) == (True, 1.5, 1.5, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('target', ['reflection', 'persona', 'fact'])
@pytest.mark.parametrize('fault', ['changed', 'storage'])
async def test_judgment_checks_each_worker_before_mutating(judgment, monkeypatch, target, fault):
    """The journal append, not just the final fact flag, must wait for the fence."""
    w = judgment
    method = 'amark_signal_processed' if target == 'fact' else 'aapply_signal'
    owner = {'fact': w.store, 'reflection': w.signal.runtime.reflection_engine,
             'persona': w.signal.runtime.persona_manager}[target]
    original = getattr(owner, method)

    async def interleave(*args, **kwargs):
        if fault == 'changed':
            advance_view_generation(w.directory)
        else:
            def fail(*args):
                raise OSError('synthetic write failure')
            patch.setattr(DesktopLongTermAdapter, 'mark_capture_owed', fail)
        return await original(*args, **kwargs)

    hit = AsyncMock(side_effect=interleave)
    with monkeypatch.context() as patch:
        patch.setattr(owner, method, hit)
        await w.signal._judge_pending(NAME)
    hit.assert_awaited_once()
    expected = {'reflection': (1, 1, 0), 'persona': (1.5, 1, 1), 'fact': (1.5, 1.5, 2)}
    assert _judgment_state(w) == (False, *expected[target])
    assert w.owed.exists()
    w.runtime.writer.check()
    if fault == 'storage':
        # The next pass must not cast a second vote for a committed target.
        await w.signal._judge_pending(NAME)
        assert _judgment_state(w) == (True, 1.5, 1.5, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['weak', 'nonprivate'])
@pytest.mark.parametrize('replace', [False, True])
async def test_judgment_guard_also_covers_dequeue_without_model(judgment, monkeypatch, kind, replace):
    from memory.scopes import MemorySubject

    w = judgment
    row = dict(w.row, importance=2) if kind == 'weak' else dict(
        w.row, **MemorySubject.group_chat('qq', '1234').as_entry_fields(),
    )
    atomic_write_json(w.facts, [row])
    original = w.store.aload_facts

    async def read(name):
        old = await original(name)
        if replace:
            advance_view_generation(w.directory)
            atomic_write_json(w.facts, [dict(w.row, text='New private fact', importance=row['importance'])])
            w.store._facts.clear()
        return old

    monkeypatch.setattr(w.store, 'aload_facts', read)
    await w.signal._judge_pending(NAME)
    assert _judgment_state(w) == (not replace, 1, 1, 0)
    assert w.owed.exists() == (not replace)
    w.store._allm_detect_signals.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('bound', [True, False])
@pytest.mark.parametrize('worker', ['fact', 'event'])
async def test_cancelling_judgment_keeps_admission_until_the_worker_retires(judgment, monkeypatch, worker, bound):
    w = judgment
    if not bound:
        await w.runtime.pause(UID)
    gate = w.signal.runtime.lifecycle_gate
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    manager, method = (w.store, 'mark_signal_processed') if worker == 'fact' else (w.log, 'record_and_save')
    write = getattr(manager, method)

    def stall(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(15)
        return write(*args, **kwargs)

    monkeypatch.setattr(manager, method, stall)
    task = asyncio.create_task(w.signal._judge_pending(NAME))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        for _ in range(3):
            task.cancel()
            await asyncio.sleep(0)
        with gate.releasing_character(NAME):
            assert not await gate.wait_for_periodic_writes(NAME, loop.time() + .05)
        assert not task.done()
        assert w.signal.runtime._get_settle_lock(NAME).locked()
        assert w.store._get_persist_alock(NAME).locked()
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and w.owed.exists() == bound
    assert await gate.wait_for_periodic_writes(NAME, loop.time() + 1)


@pytest.mark.asyncio
async def test_prestart_cancellation_does_not_discard_the_next_capture(window):
    from app.memory_server.post_turn import cancel_character_post_turn_tasks
    w = window
    w.native._spawn_extraction_capture(NAME, UID)
    old = w.native._extraction_captures[NAME]
    await cancel_character_post_turn_tasks(NAME)
    assert old.cancelled()
    w.native._spawn_extraction_capture(NAME, UID)
    assert w.native._extraction_captures[NAME] is not old
    await cancel_character_post_turn_tasks(NAME)
    assert NAME not in w.native._extraction_captures
