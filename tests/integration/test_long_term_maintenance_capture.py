"""Real grant changes during legacy cleanup and cancellation during inbox recovery."""

import asyncio
import json
import threading
from unittest.mock import AsyncMock

from filelock import FileLock
import pytest

from memory import cold_store, extraction_progress, organizer
from memory.long_term_sync import export_document, read_views
from services.chat_sync.writer import WriterBusy
from tests.chat_sync_writer_fixture import isolated_chat_sync_writer  # noqa: F401
from tests.integration.test_long_term_capture_handoff import MID, NAME, window  # noqa: F401
from tests.unit import test_chat_sync_runtime as service
from tests.unit.test_long_term_memory_sync import UID, local_state, owner, stage  # noqa: F401
from utils.file_utils import atomic_write_json


def _completed_run(w, kind, monkeypatch, *, published=True):
    from app.memory_server import legacy_dedup, legacy_ingame_cleanup

    w.config.local_state_dir.mkdir(exist_ok=True)
    w.config.ensure_local_state_directory = w.config.local_state_dir.is_dir
    w.config.load_root_state = lambda: {}
    monkeypatch.setattr(legacy_ingame_cleanup, '_CLEAN_SIGNATURES', {})
    monkeypatch.setattr(legacy_ingame_cleanup, '_RESTORE_EPOCHS', {})
    monkeypatch.setattr(organizer, '_gate', w.native.organizes)
    runner = legacy_dedup if kind == 'dedup' else legacy_ingame_cleanup
    ledger = runner.legacy_dedup if kind == 'dedup' else runner.legacy_ingame_cleanup
    atomic_write_json(w.directory / ledger.MARKER, {
        'version': ledger.VERSION, 'stage': 'done', 'finishedAt': '2026-04-20T00:00:00',
        'archived': ['archived'], 'judgedIds': ['shared'],
    })
    atomic_write_json(w.directory / 'facts.json', [
        {'id': 'shared', 'entity': 'master', 'text': 'Synthetic preference.', 'importance': 7,
         'created_at': '2026-04-19T10:00:00'},
    ])
    extraction_progress.record_processed(w.directory, 'a', [MID])
    if published:
        portable = w.directory / 'long_term_portable.json'
        state = json.loads(portable.read_bytes())
        state['maintenance'] = {ledger.MAINTENANCE_KEY: ledger.VERSION}
        atomic_write_json(portable, state)
    return runner, ledger


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['dedup', 'game'])
@pytest.mark.parametrize('change', ['none', 'reenable', 'initially-offline', 'before-publish'])
async def test_maintenance_publishes_only_under_its_original_grant(window, monkeypatch, kind, change):
    """Change grants while an idle pass reads the local or confirmed ledger."""
    w = window
    published = change != 'before-publish'
    runner, ledger = _completed_run(w, kind, monkeypatch, published=published)
    if change == 'initially-offline':
        await w.runtime.pause(UID)
    target, method = (w.native, 'confirmed_maintenance') if published else (ledger, 'published_version')
    original = getattr(target, method)
    loop = asyncio.get_running_loop()
    entered, proceed = asyncio.Event(), threading.Event()

    def read_ledger(arg):
        old = original(arg)
        loop.call_soon_threadsafe(entered.set)
        assert proceed.wait(15)
        # Even a first confirmation obtained after enabling cannot authorize
        # an earlier maintenance run that began without a grant.
        if change == 'initially-offline':
            assert old is None
            return original(arg)
        return old

    monkeypatch.setattr(target, method, read_ledger)
    monkeypatch.setattr(w.native, 'EXTRACTION_CAPTURE_DELAY_SECONDS', 0)
    task = asyncio.create_task(runner.run(NAME))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        if change in ('reenable', 'before-publish'):
            await w.runtime.pause(UID)
        if change != 'none':
            # Keep the server binding ID identical. Its generation alone must
            # separate the two grants to the same account and character.
            await w.runtime.enable(UID, NAME)
    finally:
        proceed.set()
        await asyncio.wait_for(task, 10)

    current = w.native._binding(UID)
    assert current['binding_id'] == w.binding['binding_id']
    assert (current['generation'] != w.binding['generation']) == (change != 'none')
    for tasks in (w.native._extraction_captures, w.native._capture_tasks):
        if NAME in tasks:
            await asyncio.wait_for(tasks[NAME], 10)
    local = w.adapter.read_local(current, w.runtime.writer.epoch())
    if change == 'none':
        outgoing = local['pending']['document']
        assert outgoing['maintenance'][ledger.MAINTENANCE_KEY] == ledger.VERSION
        assert outgoing['progress']['a'] == [MID]
        assert [entry['id'] for entry in outgoing['entries']] == ['shared']
    else:
        assert not w.owed.exists()
        assert not local or local['pending'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['dedup', 'game'])
async def test_restore_does_not_mark_a_grant_enabled_during_local_repair(window, monkeypatch, kind):
    w = window
    runner, ledger = _completed_run(w, kind, monkeypatch)
    monkeypatch.setattr(w.native.runtime, 'experience_store', None)
    monkeypatch.setattr(w.native.runtime, 'reflection_engine', None)

    async def restore_rows(name, predicate):
        await w.runtime.pause(UID)
        monkeypatch.setattr(service, 'BINDING', 'd' * 32)
        await w.runtime.enable(UID, NAME)
        return [{'id': 'revived', 'restored_from': 'archived', 'entity': 'master'}]

    monkeypatch.setattr(w.store, 'arestore_cold_facts', restore_rows)
    result = await runner.restore(NAME)
    assert (result if kind == 'dedup' else result['restored']) == 1
    assert ledger.read_marker(w.directory)['restored'] == ['archived']
    assert w.native._binding(UID)['generation'] != w.binding['generation']
    assert not w.owed.exists()
    assert NAME not in w.native._extraction_captures


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['dedup', 'game'])
@pytest.mark.parametrize('action', ['idle', 'restore'])
@pytest.mark.parametrize('lock', ['thread', 'file'])
async def test_busy_maintenance_defers_before_mutation_and_retries(window, monkeypatch, kind, action, lock):
    """Leave local state untouched during contention so a retry can publish it."""
    w = window
    restoring = action == 'restore'
    runner, ledger = _completed_run(w, kind, monkeypatch, published=restoring)
    writer = w.runtime.writer
    epoch = writer.epoch()
    if restoring:
        monkeypatch.setattr(w.native.runtime, 'experience_store', None)
        monkeypatch.setattr(w.native.runtime.reflection_engine, '_aload_reflections_full', AsyncMock(return_value=[]), raising=False)
        cold_store.append(str(w.directory), [{
            'id': 'archived', 'entity': 'master', 'text': 'Synthetic archived fact.', 'importance': 7,
            'created_at': '2026-04-19T10:00:00', 'arbitration_archived_at': '2026-04-20T00:00:00',
            'arbitration_reason': ledger.ARCHIVE_REASON,
        }])
        # A subsequent version check cannot detect a restore of already-confirmed cleanup.
        document = export_document(read_views(w.directory), 3000)
        base = {'revision': 1, 'document': document, 'nativeEntries': document['entries']}
        w.adapter.write_local(w.binding, epoch, base=base, pending=None, sent=[])
    files = [w.directory / item for item in (ledger.MARKER, 'facts.json', 'long_term_portable.json')]
    before = [path.read_bytes() for path in files]
    loop = asyncio.get_running_loop()
    entered, proceed = asyncio.Event(), threading.Event()

    def contend():
        with writer.locked() if lock == 'thread' else FileLock(str(writer.path) + '.lock', timeout=2):
            loop.call_soon_threadsafe(entered.set)
            assert proceed.wait(15)

    other = asyncio.create_task(asyncio.to_thread(contend))
    try:
        async with asyncio.timeout(5):
            await entered.wait()
            if restoring:
                with pytest.raises(WriterBusy):
                    await runner.restore(NAME)
            else:
                assert await runner.run(NAME) is None
            await w.native.aqueue_capture_after_extraction(NAME)
            assert [path.read_bytes() for path in files] == before
            assert not w.owed.exists() and NAME not in w.native._extraction_captures
    finally:
        proceed.set()
        await other
    assert writer.epoch() == epoch

    if restoring:
        result = await runner.restore(NAME)
        assert (result if kind == 'dedup' else result['restored']) == 1
    else:
        await runner.run(NAME)
    assert w.adapter.capture_owed(w.binding, epoch)
    await w.native.close()
    assert await w.native.resume_owed_capture(NAME)
    await asyncio.wait_for(w.native._capture_tasks[NAME], 10)
    pending = local_state(w)['pending']['document']
    assert pending['maintenance'][ledger.MAINTENANCE_KEY] == ledger.VERSION
    if restoring:
        assert sum(row['text'] == 'Synthetic archived fact.' for row in pending['entries']) == 1
    assert not w.owed.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True], ids=['direct', 'journal-replay'])
async def test_cancelled_inbox_write_holds_views_until_the_actual_save_finishes(window, monkeypatch, replay):
    from app.memory_server import outbox_infra, review

    w = window
    rt = w.native.runtime
    monkeypatch.setattr(rt, '_dispose_character_engines_across_generations', lambda _: (0, 0))
    monkeypatch.setattr(outbox_infra, '_invalidate_resumed_outbox_replays', lambda _: None)
    monkeypatch.setattr(outbox_infra, '_schedule_resumed_outbox_replay', lambda _: None)
    await stage(w)
    if replay:
        text = w.adapter.incoming_path(UID).read_text(encoding='utf-8')
        rt.event_log.append(NAME, w.native._EVENT, {
            'characterSyncId': UID, 'inboxSha256': w.native._inbox_digest(text),
        })

    loop = asyncio.get_running_loop()
    entered, draining = asyncio.Event(), asyncio.Event()
    proceed, finished = threading.Event(), threading.Event()
    original_save = w.native._write_snapshot_locked
    original_drain = rt._wait_for_character_requests

    def save(*args, **kwargs):
        if kwargs.get('check_only'):
            return original_save(*args, **kwargs)
        loop.call_soon_threadsafe(entered.set)
        try:
            assert proceed.wait(15)
            return original_save(*args, **kwargs)
        finally:
            finished.set()

    async def drain(*args, **kwargs):
        draining.set()
        return await original_drain(*args, **kwargs)

    monkeypatch.setattr(w.native, '_write_snapshot_locked', save)
    monkeypatch.setattr(rt, '_wait_for_character_requests', drain)
    consume = asyncio.create_task(w.native.consume(UID))
    release = None
    try:
        await asyncio.wait_for(entered.wait(), 10)
        for _ in range(3):
            consume.cancel()
            await asyncio.sleep(0)
        release = asyncio.create_task(rt.release_character_resources(
            NAME, hold_derived_task_admission=True, derived_task_claim_token='inbox-replay',
            derived_task_claim_generation=0,
        ))
        await asyncio.wait_for(draining.wait(), 5)
        assert not finished.is_set() and not consume.done() and not release.done()
        assert rt._reload_lock.locked() and rt._get_settle_lock(NAME).locked()
        assert w.store._get_persist_alock(NAME).locked()
    finally:
        proceed.set()
        await asyncio.wait_for(asyncio.gather(consume, return_exceptions=True), 10)
        if release is not None:
            assert (await asyncio.wait_for(release, 10))['status'] == 'success'
    assert finished.is_set() and consume.cancelled()
    assert local_state(w)['base']['revision'] == 1
    rows = read_views(w.directory)['facts']
    assert len(rows) == 1

    # Replay can leave the inbox for the next process. Its revision was
    # committed, so retry must clear the inbox without duplicating the fact.
    await review.release_character_derived_task_admission_claim(NAME, 'inbox-replay')
    await w.native.close()
    w.store._facts.clear()
    inbox = w.adapter.incoming_path(UID)
    if inbox.exists():
        assert await w.native.consume(UID)
    assert not inbox.exists() and not await w.native.consume(UID)
    assert read_views(w.directory)['facts'] == rows
