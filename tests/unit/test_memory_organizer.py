"""One device organizes a character's learned memory; the others extract and wait."""

import json
from unittest.mock import AsyncMock, patch

import pytest

from memory import organizer
from memory.organizer import CLAIM, NONE, RELEASE, RENEW, RENEW_INTERVAL_MS, TAKEOVER_AFTER_MS
from tests.unit.test_evidence_promote_merge import _install
from tests.unit.test_long_term_memory_sync import (  # noqa: F401
    UID, PublishingServer, isolated_chat_sync_writer, local_state, native_fact, owner,
)
from utils.file_utils import atomic_write_json

DESKTOP, PHONE = '1' * 32, '2' * 32
NAME = '小天'


@pytest.fixture
def gate():
    """Install an answer to "does this device organize?" and always remove it again."""
    answers = {}
    organizer.set_gate(lambda name: answers.get(name, False))
    try:
        yield answers
    finally:
        organizer.set_gate(None)


def held(device, renewed=1000, rank=1):
    return {'deviceId': device, 'renewedAt': renewed, 'rank': rank}


def test_nobody_holding_is_claimed_and_an_unable_device_never_claims():
    assert organizer.decide(None, DESKTOP, 4, None, 5000) == CLAIM
    assert organizer.decide(None, DESKTOP, 0, None, 5000) == NONE
    assert organizer.decide(held(PHONE), DESKTOP, 0, None, 5000) == NONE
    # A holder that can no longer organize gives the role up instead of sitting on it.
    assert organizer.decide(held(DESKTOP, rank=4), DESKTOP, 0, None, 5000) == RELEASE


def test_a_higher_rank_takes_the_role_back_and_an_equal_one_waits():
    seen = organizer.observe(held(PHONE, rank=1), None, 5000)
    assert organizer.decide(held(PHONE, rank=1), DESKTOP, 2, seen, 5000) == CLAIM
    assert organizer.decide(held(PHONE, rank=3), DESKTOP, 4, seen, 5000) == CLAIM
    assert organizer.decide(held(PHONE, rank=2), DESKTOP, 2, seen, 5000) == NONE
    assert organizer.decide(held(PHONE, rank=3), DESKTOP, 2, seen, 5000) == NONE


@pytest.mark.parametrize('renewed', [1, 5000, 9_007_199_254_740_991])
def test_takeover_waits_on_this_devices_own_clock_whatever_the_holder_wrote(renewed):
    """The holder's renewedAt may be years off in either direction; only its changing matters."""
    holder = held(PHONE, renewed, rank=4)
    seen = organizer.observe(holder, None, 50_000)
    assert seen == {'deviceId': PHONE, 'renewedAt': renewed, 'seenAt': 50_000}
    assert organizer.decide(holder, DESKTOP, 2, seen, 50_000 + TAKEOVER_AFTER_MS - 1) == NONE
    assert organizer.decide(holder, DESKTOP, 2, organizer.observe(holder, seen, 50_000 + TAKEOVER_AFTER_MS),
                            50_000 + TAKEOVER_AFTER_MS) == CLAIM
    # A renewal restarts the wait, however its new value compares with the old one.
    renewal = held(PHONE, renewed - 1 if renewed > 1 else 7, rank=4)
    later = 50_000 + TAKEOVER_AFTER_MS
    refreshed = organizer.observe(renewal, seen, later)
    assert refreshed['seenAt'] == later
    assert organizer.decide(renewal, DESKTOP, 2, refreshed, later + TAKEOVER_AFTER_MS - 1) == NONE


def test_a_clock_moved_backwards_restarts_the_wait():
    holder = held(PHONE)
    seen = organizer.observe(holder, None, 9_000_000)
    again = organizer.observe(holder, seen, 1_000)
    assert again['seenAt'] == 1_000
    assert organizer.decide(holder, DESKTOP, 1, again, 1_000) == NONE
    assert organizer.observe(None, seen, 1_000) is None


def test_the_holder_renews_hourly_and_when_its_rank_changes():
    mine = held(DESKTOP, rank=4)
    seen = organizer.observe(mine, None, 1_000)
    assert organizer.decide(mine, DESKTOP, 4, seen, 1_000 + RENEW_INTERVAL_MS - 1) == NONE
    assert organizer.decide(mine, DESKTOP, 4, seen, 1_000 + RENEW_INTERVAL_MS) == RENEW
    assert organizer.decide(mine, DESKTOP, 2, seen, 1_000) == RENEW


def test_without_a_gate_or_for_a_partition_everything_is_allowed(gate):
    assert organizer.allowed(NAME) is False
    gate[NAME] = True
    assert organizer.allowed(NAME) is True
    assert organizer.allowed('other', subject={'scope': 'group'}) is True
    organizer.set_gate(None)
    assert organizer.allowed('other') is True


@pytest.mark.asyncio
async def test_a_device_that_does_not_organize_leaves_private_promotion_to_the_organizer(tmp_path, gate):
    _, _, _, engine, _ = _install(str(tmp_path))
    with patch.object(engine, '_aauto_promote_stale_locked', new=AsyncMock(return_value=3)) as stale, \
            patch.object(engine, '_aauto_promote_score_driven', new=AsyncMock(return_value=1)) as scored, \
            patch.object(engine, 'aauto_promote_time_driven', new=AsyncMock(return_value=0)) as timed:
        assert await engine.aauto_promote_stale(NAME) == 0
        # Group and member partitions never sync, so their lifecycle still runs here.
        assert not stale.called and not scored.called
        timed.assert_awaited_once_with(NAME, scoped_only=True)
        gate[NAME] = True
        assert await engine.aauto_promote_stale(NAME) == 3
        assert stale.called and scored.called


@pytest.mark.asyncio
async def test_time_driven_promotion_keeps_only_partitions_on_a_device_that_does_not_organize(tmp_path, gate):
    from datetime import datetime, timedelta
    _, _, _, engine, _ = _install(str(tmp_path))
    old = (datetime.now() - timedelta(days=400)).isoformat()
    reflection = {'id': 'ref_private', 'entity': 'master', 'text': '主人喜欢安静的晚上', 'status': 'pending',
                  'created_at': old, 'source_fact_ids': []}
    await engine.asave_reflections(NAME, [dict(reflection)])
    assert await engine.aauto_promote_time_driven(NAME) == 0
    assert (await engine.aload_reflections(NAME))[0]['status'] == 'pending'
    gate[NAME] = True
    await engine.aauto_promote_time_driven(NAME)
    assert (await engine.aload_reflections(NAME))[0]['status'] != 'pending'


@pytest.mark.asyncio
async def test_synthesis_and_legacy_rechecks_never_reach_a_model_on_a_device_that_does_not_organize(tmp_path, gate):
    _, facts, _, engine, _ = _install(str(tmp_path))
    with patch.object(facts, 'aload_facts', new=AsyncMock(side_effect=AssertionError('facts read'))), \
            patch.object(engine, 'aload_reflections', new=AsyncMock(side_effect=AssertionError('reflections read'))):
        assert await engine.synthesize_reflections(NAME) == []
        assert await engine.reflect(NAME) is None
        assert await engine.arecheck_one_legacy_reflection(NAME) is False
        assert await facts.arecheck_one_legacy_fact(NAME) is False
        gate[NAME] = True
        with pytest.raises(AssertionError):
            await facts.arecheck_one_legacy_fact(NAME)
        with pytest.raises(AssertionError):
            await engine.arecheck_one_legacy_reflection(NAME)


@pytest.mark.asyncio
async def test_extraction_leaves_facts_unjudged_unless_this_device_organizes(tmp_path):
    from tests.unit.test_evidence_extraction import _install_factstore
    from tests.unit.test_extraction_progress import message
    fs, _ = _install_factstore(str(tmp_path))
    extracted = [{'text': '主人喜欢绿茶', 'importance': 6, 'entity': 'master', 'source_indices': [1]}]
    with patch.object(fs, '_allm_extract_facts', new=AsyncMock(return_value=extracted)), \
            patch.object(fs, 'adetect_pending_signals', new=AsyncMock(return_value=([{'signal': 1}], ['f']))) as judge:
        persisted, signals, batch = await fs.aextract_facts_and_detect_signals(NAME, [message('我喜欢绿茶', 'a' * 32)], judge=False)
        assert len(persisted) == 1 and signals == [] and batch == [] and not judge.called
        assert (await fs.aload_facts(NAME))[0]['signal_processed'] is False
        _, signals, batch = await fs.aextract_facts_and_detect_signals(NAME, [message('我也喜欢红茶', 'b' * 32)])
        assert signals == [{'signal': 1}] and batch == ['f'] and judge.called


@pytest.mark.asyncio
async def test_the_organizer_judges_waiting_facts_without_a_conversation_of_its_own(monkeypatch, gate):
    """Facts a phone extracted arrive unjudged; the desktop judges them on an idle tick."""
    from types import SimpleNamespace
    from app.memory_server import signal_extraction
    calls = []
    import asyncio
    commit = AsyncMock(side_effect=lambda: calls.append(('stage', NAME)))
    store = SimpleNamespace(
        _get_persist_alock=lambda name: asyncio.Lock(),
        aload_facts=AsyncMock(return_value=[{'id': 'from-phone', 'signal_processed': False}]),
        adetect_pending_signals=AsyncMock(return_value=([{'target': 'r1'}], ['from-phone'])),
        amark_signal_processed=AsyncMock(side_effect=lambda name, ids, **kw: calls.append(('mark', ids))))
    engine = SimpleNamespace(aauto_promote_stale=AsyncMock(return_value=0))
    monkeypatch.setattr(signal_extraction.runtime, 'fact_store', store)
    monkeypatch.setattr(signal_extraction.runtime, 'reflection_engine', engine)
    monkeypatch.setattr(signal_extraction.runtime, 'persona_manager', object())
    dispatched = AsyncMock(side_effect=lambda name, signals, source, **kw: calls.append(('dispatch', signals)) or True)
    monkeypatch.setattr(signal_extraction, '_adispatch_evidence_signals', dispatched)
    async def begin(store, name):
        return SimpleNamespace(name=name, store=store, domain=None, commit_judgment=commit,
                               schedule=AsyncMock(side_effect=lambda: calls.append(('publish', name))))
    monkeypatch.setattr('app.memory_server.extraction_handoff.begin_extraction', begin)

    await signal_extraction._judge_pending(NAME)
    assert calls == [] and not store.adetect_pending_signals.called
    gate[NAME] = True
    await signal_extraction._judge_pending(NAME)
    # Scores are applied before the facts are marked judged, and both leave in one snapshot.
    assert calls == [('stage', NAME), ('dispatch', [{'target': 'r1'}]), ('mark', ['from-phone']), ('publish', NAME)]
    assert dispatched.await_args.kwargs['commit'] is commit
    assert store.amark_signal_processed.await_args.kwargs['commit'] is commit
    calls.clear()
    dispatched.side_effect = lambda name, signals, source, **kw: False
    await signal_extraction._judge_pending(NAME)
    assert calls == [('stage', NAME)]


def _synced(owner_fixture):  # noqa: F811
    """Give the fixture character a device identity and facts, and a confirmed first upload."""
    atomic_write_json(owner_fixture.directory / 'facts.json', [native_fact('mine', 'only on this device')])


@pytest.mark.asyncio
async def test_a_character_that_does_not_sync_is_organized_here_as_before(owner, monkeypatch):  # noqa: F811
    assert owner.native.organizes('Neko') is False
    assert owner.native.organizes('Unknown') is True
    owner.runtime.state.pause(UID)
    assert owner.native.organizes('Neko') is True
    monkeypatch.setattr(owner.native, '_authority', lambda: None)
    assert owner.native.organizes('Neko') is True


@pytest.mark.asyncio
async def test_the_role_is_held_only_once_the_server_confirmed_the_claim(owner):  # noqa: F811
    _synced(owner)
    device = owner.runtime.state.settings()['device_id']
    server = PublishingServer()
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    staged = json.loads((owner.directory / 'long_term_portable.json').read_text(encoding='utf-8'))['organizer']
    assert staged['deviceId'] == device and staged['rank'] == organizer.RANK_DESKTOP
    # Staged but not confirmed: checking again changes nothing and the role is not held yet.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert json.loads((owner.directory / 'long_term_portable.json').read_text(encoding='utf-8'))['organizer'] == staged
    assert owner.native.organizes('Neko') is False
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    assert server.document['organizer'] == staged and owner.native.organizes('Neko') is True
    # Confirmed and fresh: nothing more to publish.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is False
    # Turning the evidence pipeline on changes the rank, which is published as a renewal.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP_EVIDENCE) is True
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    assert server.document['organizer']['rank'] == organizer.RANK_DESKTOP_EVIDENCE
    assert server.document['organizer']['deviceId'] == device


@pytest.mark.asyncio
async def test_a_device_yields_to_a_higher_claim_and_takes_over_a_silent_one(owner, monkeypatch):  # noqa: F811
    _synced(owner)
    server = PublishingServer()
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    phone = {'deviceId': PHONE, 'renewedAt': 9_007_199_254_740_000, 'rank': organizer.RANK_PHONE_EVIDENCE}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': phone})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    assert owner.native.organizes('Neko') is False
    clock = [1_000_000_000_000]
    monkeypatch.setattr(owner.native, '_now_ms', lambda: clock[0])
    # Lower rank and a fresh claim: this device does not organize and does not try to.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is False
    clock[0] += TAKEOVER_AFTER_MS - 1
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is False
    clock[0] += 1
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    staged = json.loads((owner.directory / 'long_term_portable.json').read_text(encoding='utf-8'))['organizer']
    assert staged['deviceId'] == owner.runtime.state.settings()['device_id']


@pytest.mark.asyncio
async def test_only_one_of_two_simultaneous_claims_survives_the_merge(owner):  # noqa: F811
    """Both devices claim from the same base; the one the server took first keeps the role."""
    _synced(owner)
    server = PublishingServer()
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert owner.native._capture('Neko', False)
    phone = {'deviceId': PHONE, 'renewedAt': 5, 'rank': organizer.RANK_DESKTOP}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': phone})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    assert local_state(owner)['base']['document']['organizer'] == phone
    assert json.loads((owner.directory / 'long_term_portable.json').read_text(encoding='utf-8'))['organizer'] == phone
    assert owner.native.organizes('Neko') is False
    # The loser does not try again while the winner's claim is fresh.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is False


@pytest.mark.asyncio
async def test_only_the_organizer_trims_evidence_and_only_what_the_server_already_holds(owner, monkeypatch):  # noqa: F811
    from memory import long_term_merge
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_PRUNE_ABOVE', 2)
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_PRUNE_TO', 1)
    state_path = owner.directory / 'long_term_portable.json'
    retired = [{'id': f'old-{index}', 'subject': 'master', 'sourceMessageIds': [f'source-{index}']} for index in range(3)]
    atomic_write_json(state_path, {'evidence': {'retirements': retired, 'confirmations': []}})
    _synced(owner)
    server = PublishingServer()

    def stored():
        return json.loads(state_path.read_text(encoding='utf-8'))['evidence']['retirements']

    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    # Published, but this device does not organize: nothing is trimmed.
    assert not owner.native._capture('Neko', False) and stored() == retired
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    # A retirement the server has not seen yet keeps everything in place.
    atomic_write_json(state_path, {**json.loads(state_path.read_text(encoding='utf-8')), 'evidence': {
        'retirements': [*retired, {'id': 'fresh', 'subject': 'master', 'sourceMessageIds': ['source-new']}], 'confirmations': []}})
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    assert owner.native.organizes('Neko') and len(server.document['evidence']['retirements']) == 4
    # Nothing was dropped so far, so the sync panel has nothing to say.
    assert owner.adapter.evidence_trimmed_at(UID) is None
    assert (await owner.runtime.status())['bindings'][0]['localMemoryDiagnostics'] == []
    # Now the organizer, with everything published: the oldest records go.
    assert owner.native._capture('Neko', False)
    assert [row['id'] for row in stored()] == ['fresh']
    await server.exchange(owner)
    assert [row['id'] for row in server.document['evidence']['retirements']] == ['fresh']
    assert not owner.native._capture('Neko', False)
    # The panel says so for a week, by this device's clock, and then stops.
    trimmed = owner.adapter.evidence_trimmed_at(UID)
    assert type(trimmed) is int
    week = 7 * 24 * 60 * 60 * 1000
    for at, shown in ((trimmed, True), (trimmed + week - 1, True), (trimmed + week, False), (trimmed - 1, False)):
        monkeypatch.setattr(owner.runtime.scheduler, 'clock', lambda at=at: at)
        notices = (await owner.runtime.status())['bindings'][0]['localMemoryDiagnostics']
        assert notices == (['long_term_memory_evidence_trimmed'] if shown else [])
    owner.adapter.forget(UID)
    assert owner.adapter.evidence_trimmed_at(UID) is None



@pytest.mark.asyncio
@pytest.mark.parametrize('organizes', [False, True])
async def test_weak_memory_never_promotes_group_reflections_whoever_organizes(tmp_path, gate, organizes):
    """Not organizing must not switch the weak-memory caller into the mode that writes group persona."""
    from datetime import datetime, timedelta
    _, _, persona, engine, _ = _install(str(tmp_path))
    gate[NAME] = organizes
    old = (datetime.now() - timedelta(days=400)).isoformat()
    scoped = {'id': 'ref_group', 'entity': 'group_chat', 'text': '群里常聊游戏', 'status': 'confirmed', 'created_at': old,
              'confirmed_at': old, 'source_fact_ids': [], 'subject_kind': 'group_chat', 'subject_id': 'g1', 'scope': 'group:g1',
              'observed_days': [(datetime.now() - timedelta(days=offset)).date().isoformat() for offset in (400, 300, 200, 100)]}
    private = {'id': 'ref_private', 'entity': 'master', 'text': '主人喜欢安静的晚上', 'status': 'pending',
               'created_at': old, 'source_fact_ids': []}
    await engine.asave_reflections(NAME, [dict(scoped), dict(private)])
    await engine.aauto_promote_time_driven(NAME)
    rows = {row['id']: row for row in await engine.aload_reflections(NAME)}
    assert rows['ref_group']['status'] == 'confirmed'
    assert (rows['ref_private']['status'] == 'pending') is (not organizes)


@pytest.mark.asyncio
async def test_a_private_review_this_device_may_not_run_does_not_hide_her_other_reviews(monkeypatch, gate):
    from tests.unit import test_behavior_notes as behavior
    from app.memory_server import refine_loops
    monkeypatch.setattr(refine_loops, '_introspection_due', lambda name, now: True)
    monkeypatch.setattr(refine_loops, '_behavior_review_due', lambda name, now: True)
    monkeypatch.setattr(refine_loops, '_abehavior_review_enabled', AsyncMock(return_value=True))
    runs = behavior._tick_runtime(monkeypatch)
    name = next(iter(refine_loops.runtime._config_manager.aload_characters.return_value['猫娘']))
    await refine_loops._run_introspection_tick()
    assert runs.behavior.await_count == 1 and runs.private.await_count == 0
    gate[name] = True
    await refine_loops._run_introspection_tick()
    assert runs.private.await_count == 1


@pytest.mark.asyncio
async def test_a_snapshot_the_holder_publishes_anyway_renews_its_claim(owner, monkeypatch):  # noqa: F811
    _synced(owner)
    server = PublishingServer()
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    claimed = server.document['organizer']
    # Nothing new to say: no snapshot is made just to renew before the hour is up.
    assert not owner.native._capture('Neko', False)
    atomic_write_json(owner.directory / 'facts.json', [native_fact('mine', 'only on this device'),
                                                      native_fact('more', 'learned a moment later')])
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    renewed = server.document['organizer']
    assert renewed['deviceId'] == claimed['deviceId'] and renewed['rank'] == claimed['rank']
    assert renewed['renewedAt'] > claimed['renewedAt']
    # The renewal is part of this device's memory, so the next capture has nothing left to upload.
    assert json.loads((owner.directory / 'long_term_portable.json').read_text(encoding='utf-8'))['organizer'] == renewed
    assert not owner.native._capture('Neko', False)
    # A device that does not hold the role publishes the holder's claim untouched.
    phone = {'deviceId': PHONE, 'renewedAt': 7, 'rank': organizer.RANK_PHONE_EVIDENCE}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': phone})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    atomic_write_json(owner.directory / 'facts.json', [native_fact('mine', 'only on this device'),
                                                      native_fact('more', 'learned a moment later'),
                                                      native_fact('third', 'and one more')])
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    assert server.document['organizer'] == phone


def _evidence_limits(owner_fixture, monkeypatch):
    """Shrink the limits: trimming starts above 2 records and a snapshot may carry 3."""
    from memory import long_term_merge
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_PRUNE_ABOVE', 2)
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_PRUNE_TO', 1)
    monkeypatch.setattr(owner_fixture.native, 'EVIDENCE_MAX', 3)
    state_path = owner_fixture.directory / 'long_term_portable.json'

    def write(count, first=0):
        state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
        # The fixture character starts with an empty list in this file.
        atomic_write_json(state_path, {**(state if isinstance(state, dict) else {}), 'evidence': {'confirmations': [], 'retirements': [
            {'id': f'r-{index}', 'subject': 'master', 'sourceMessageIds': [f'source-{index}']}
            for index in range(first, first + count)]}})

    def stored():
        return [row['id'] for row in json.loads(state_path.read_text(encoding='utf-8'))['evidence']['retirements']]
    return write, stored


@pytest.mark.asyncio
async def test_evidence_too_long_to_publish_is_trimmed_even_unpublished_when_nobody_else_will(owner, monkeypatch):  # noqa: F811
    write, stored = _evidence_limits(owner, monkeypatch)
    _synced(owner)
    server = PublishingServer()
    # Never published and nobody holds the role: without trimming, no snapshot could
    # ever be made, not even the one that claims the role.
    write(4)
    assert owner.native._capture('Neko', True)
    assert stored() == ['r-3'] and type(owner.adapter.evidence_trimmed_at(UID)) is int
    await server.exchange(owner)
    assert [row['id'] for row in server.document['evidence']['retirements']] == ['r-3']
    # Below that size, records the server has not seen are left alone as before.
    write(3, first=3)
    assert owner.native._capture('Neko', False)
    assert stored() == ['r-3', 'r-4', 'r-5']


@pytest.mark.asyncio
async def test_evidence_too_long_to_publish_is_reported_where_another_device_organizes(owner, monkeypatch):  # noqa: F811
    """With the real limits: the protocol itself refuses such a document, so nothing here is shrunk for the test."""
    from memory.long_term_merge import EVIDENCE_MAX
    from memory.long_term_sync import LongTermEvidenceCapacityExceeded, LongTermMemoryCapacityExceeded
    state_path = owner.directory / 'long_term_portable.json'

    def write(count):
        state = json.loads(state_path.read_text(encoding='utf-8'))
        atomic_write_json(state_path, {**state, 'evidence': {'confirmations': [], 'retirements': [
            {'id': f'r-{index}', 'subject': 'master', 'sourceMessageIds': [f'source-{index}']} for index in range(count)]}})

    def stored():
        return [row['id'] for row in json.loads(state_path.read_text(encoding='utf-8'))['evidence']['retirements']]
    _synced(owner)
    server = PublishingServer()
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    phone = {'deviceId': PHONE, 'renewedAt': 7, 'rank': organizer.RANK_PHONE_EVIDENCE}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': phone})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    waiting = local_state(owner)['pending']
    write(EVIDENCE_MAX + 1)
    # The phone trims; this device only says why it cannot publish, and writes no
    # upload the server could only refuse.
    with pytest.raises(LongTermEvidenceCapacityExceeded) as raised:
        owner.native._capture('Neko', False)
    assert isinstance(raised.value, LongTermMemoryCapacityExceeded)
    assert str(raised.value) == 'long_term_memory_evidence_capacity_exceeded'
    assert len(stored()) == EVIDENCE_MAX + 1 and owner.adapter.evidence_trimmed_at(UID) is None
    assert local_state(owner)['pending'] == waiting
    binding, = (await owner.runtime.status())['bindings']
    assert binding['localMemoryDiagnostics'] == ['long_term_memory_evidence_capacity_exceeded'] and binding['lastSyncError'] is None
    # The next snapshot the phone publishes is merged in although what this device
    # holds could not be exported as it stands; the newest records are the ones kept.
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10,
                    'organizer': {**phone, 'renewedAt': 8}})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    kept = stored()
    assert len(kept) == EVIDENCE_MAX and kept[0] == 'r-1' and kept[-1] == f'r-{EVIDENCE_MAX}'
    # A record this device held, and never published, is gone: the panel says so.
    trimmed = owner.adapter.evidence_trimmed_at(UID)
    assert type(trimmed) is int
    monkeypatch.setattr(owner.runtime.scheduler, 'clock', lambda: trimmed)
    # It fits again, so it is published and the reason goes away; the notice stays its week.
    assert owner.native._capture('Neko', False)
    assert (await owner.runtime.status())['bindings'][0]['localMemoryDiagnostics'] == ['long_term_memory_evidence_trimmed']
    await server.exchange(owner)
    assert len(server.document['evidence']['retirements']) == EVIDENCE_MAX


@pytest.mark.asyncio
async def test_a_snapshot_still_goes_out_when_the_renewal_cannot_be_saved(owner, monkeypatch):  # noqa: F811
    from utils.cloudsave_runtime import MaintenanceModeError
    _synced(owner)
    server = PublishingServer()
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    claimed = server.document['organizer']

    def maintenance(*args, **kwargs):
        raise MaintenanceModeError('synthetic')
    monkeypatch.setattr(owner.native, 'assert_cloudsave_writable', maintenance)
    atomic_write_json(owner.directory / 'facts.json', [native_fact('mine', 'only on this device'),
                                                      native_fact('more', 'learned a moment later')])
    # Renewing along the way is a courtesy: the new fact is published with the claim as it was.
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    assert server.document['organizer'] == claimed
    assert {row['id'] for row in server.document['entries']} == {'mine', 'more'}


@pytest.mark.asyncio
async def test_trimming_waits_for_maintenance_to_end_and_the_snapshot_with_it(owner, monkeypatch):  # noqa: F811
    """Unlike the renewal, trimming is a write the snapshot depends on: both are put off together."""
    from utils.cloudsave_runtime import MaintenanceModeError
    write, stored = _evidence_limits(owner, monkeypatch)
    _synced(owner)
    server = PublishingServer()
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    write(3)
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    assert owner.native.organizes('Neko') and stored() == ['r-0', 'r-1', 'r-2']
    writable = owner.native.assert_cloudsave_writable

    def maintenance(*args, **kwargs):
        raise MaintenanceModeError('synthetic')
    monkeypatch.setattr(owner.native, 'assert_cloudsave_writable', maintenance)
    # The capture loop treats this like any failed capture and tries again later.
    with pytest.raises(MaintenanceModeError):
        owner.native._capture('Neko', False)
    assert stored() == ['r-0', 'r-1', 'r-2'] and local_state(owner)['pending'] is None
    assert owner.adapter.evidence_trimmed_at(UID) is None
    monkeypatch.setattr(owner.native, 'assert_cloudsave_writable', writable)
    assert owner.native._capture('Neko', False)
    assert stored() == ['r-2'] and type(owner.adapter.evidence_trimmed_at(UID)) is int


@pytest.mark.asyncio
async def test_a_device_taking_the_role_over_trims_what_the_silent_organizer_never_will(owner, monkeypatch):  # noqa: F811
    from memory.long_term_sync import LongTermEvidenceCapacityExceeded
    write, stored = _evidence_limits(owner, monkeypatch)
    _synced(owner)
    server = PublishingServer()
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    phone = {'deviceId': PHONE, 'renewedAt': 7, 'rank': organizer.RANK_PHONE}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': phone})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    write(4)
    with pytest.raises(LongTermEvidenceCapacityExceeded):
        owner.native._capture('Neko', False)
    assert len(stored()) == 4
    # The phone never publishes again. Once this device stages its own claim, the claim
    # could not go out either without trimming, so the trimming is its to do.
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert owner.native._capture('Neko', False)
    assert stored() == ['r-3'] and type(owner.adapter.evidence_trimmed_at(UID)) is int
    await server.exchange(owner)
    assert server.document['organizer']['deviceId'] != PHONE
    assert [row['id'] for row in server.document['evidence']['retirements']] == ['r-3']
    assert owner.native.organizes('Neko')


@pytest.mark.asyncio
async def test_unpublished_evidence_is_not_trimmed_while_the_organizer_cannot_be_read(owner, monkeypatch):  # noqa: F811
    from memory.long_term_sync import LongTermEvidenceCapacityExceeded
    write, stored = _evidence_limits(owner, monkeypatch)
    _synced(owner)
    write(4)
    reads = []

    def unreadable(name):
        reads.append(name)
        raise OSError('synthetic')
    monkeypatch.setattr(owner.native, '_published_organizer', unreadable)
    # Not knowing who organizes is no licence to drop records nobody else has. The lists
    # are reported as too long instead, and the sync store is not marked as broken.
    with pytest.raises(LongTermEvidenceCapacityExceeded):
        owner.native._capture('Neko', True)
    assert reads == ['Neko'] and len(stored()) == 4
    assert owner.adapter.evidence_trimmed_at(UID) is None and local_state(owner) is None
    assert owner.runtime.writer.check()['quarantined'] is False


@pytest.mark.asyncio
async def test_a_claim_already_at_the_largest_time_is_published_as_it_is(owner):  # noqa: F811
    from utils.long_term_memory_protocol import MAX_INTEGER, document
    _synced(owner)
    server = PublishingServer()
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP) is True
    assert owner.native._capture('Neko', False)
    await server.exchange(owner)
    largest = {**server.document['organizer'], 'renewedAt': MAX_INTEGER}
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10, 'organizer': largest})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    assert local_state(owner)['base']['document']['organizer'] == largest and owner.native.organizes('Neko')
    atomic_write_json(owner.directory / 'facts.json', [native_fact('mine', 'only on this device'),
                                                      native_fact('more', 'learned a moment later')])
    # One more than that would be refused by the protocol, and with it every later snapshot.
    assert owner.native._capture('Neko', False)
    waiting = local_state(owner)['pending']['document']
    assert waiting['organizer'] == largest and document(waiting)
    await server.exchange(owner)
    assert {row['id'] for row in server.document['entries']} == {'mine', 'more'}


@pytest.mark.asyncio
async def test_a_merge_that_has_to_drop_this_devices_oldest_evidence_says_so(owner, monkeypatch):  # noqa: F811
    from memory import long_term_merge
    write, stored = _evidence_limits(owner, monkeypatch)
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_MAX', 3)
    _synced(owner)
    server = PublishingServer()
    write(2)
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    theirs = {'id': 'theirs', 'subject': 'master', 'sourceMessageIds': ['source-theirs']}
    published = server.document['evidence']
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10,
                    'evidence': {**published, 'retirements': [*published['retirements'], theirs]}})
    # Each side added one record to the two both started from. Neither list is too long
    # on its own, so nothing is cut before the merge; together they are four.
    write(3)
    await server.exchange(owner)
    assert owner.adapter.evidence_trimmed_at(UID) is None
    assert await owner.native.consume(UID)
    assert stored() == ['r-1', 'theirs', 'r-2']
    assert type(owner.adapter.evidence_trimmed_at(UID)) is int


@pytest.mark.asyncio
async def test_a_merge_that_drops_nothing_this_device_held_leaves_no_notice(owner, monkeypatch):  # noqa: F811
    write, stored = _evidence_limits(owner, monkeypatch)
    _synced(owner)
    server = PublishingServer()
    write(2)
    assert owner.native._capture('Neko', True)
    await server.exchange(owner)
    published = server.document['evidence']
    # The other device withdrew a record: a deletion the merge carries out, not a cut.
    server.publish({**server.document, 'completedAt': server.document['completedAt'] + 10,
                    'evidence': {**published, 'retirements': published['retirements'][1:]}})
    await server.exchange(owner)
    assert await owner.native.consume(UID)
    assert stored() == ['r-1'] and owner.adapter.evidence_trimmed_at(UID) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_at', [1, 2], ids=['initial-read', 'locked-recheck'])
async def test_unreadable_organizer_skips_legacy_judgment_without_quarantining_writer(
    owner, monkeypatch, fail_at,  # noqa: F811
):
    """The second read runs under the real writer lock after settlement."""
    from pathlib import Path
    from app.memory_server import signal_extraction

    _synced(owner)
    assert owner.native._tend_organizer_state('Neko', organizer.RANK_DESKTOP_EVIDENCE)
    assert owner.native._capture('Neko', False)
    await PublishingServer().exchange(owner)
    assert owner.native.organizes('Neko')
    monkeypatch.setattr(organizer, '_gate', owner.native.organizes)
    store = owner.native.runtime.fact_store
    store.aload_facts = AsyncMock(return_value=[{'id': 'mine', 'signal_processed': False}])
    store.amark_signal_processed = AsyncMock()
    dispatch = AsyncMock(return_value=True)
    monkeypatch.setattr(signal_extraction, '_adispatch_evidence_signals', dispatch)

    local = owner.adapter.local_path(owner.binding)
    original_stat = Path.stat
    reads = 0

    def deny_once(path, *args, **kwargs):
        nonlocal reads
        if path == local:
            reads += 1
            if reads == fail_at:
                raise PermissionError('synthetic snapshot read failure')
        return original_stat(path, *args, **kwargs)

    args = ('Neko', [{'source_fact_id': 'mine'}], ['mine'])
    with patch.object(Path, 'stat', deny_once):
        assert not await signal_extraction._commit_fact_judgments(*args)
    assert reads == fail_at
    dispatch.assert_not_awaited()
    store.amark_signal_processed.assert_not_awaited()
    assert owner.runtime.writer.check()['quarantined'] is False

    assert await signal_extraction._commit_fact_judgments(*args)
    dispatch.assert_awaited_once()
    store.amark_signal_processed.assert_awaited_once_with('Neko', ['mine'])


@pytest.mark.asyncio
async def test_snapshot_hold_arriving_after_model_reply_cancels_the_desktop_vote(monkeypatch):
    from app.memory_server import signal_extraction, long_term_sync
    from types import SimpleNamespace
    store = SimpleNamespace(aload_facts=AsyncMock(return_value=[
        {'id': 'f', 'signal_processed': False, '_sync_metadata': {'status': 'pending'}}]),
        amark_signal_processed=AsyncMock())
    dispatch = AsyncMock(return_value=True)
    monkeypatch.setattr(long_term_sync, '_published_organizer', lambda name: ('id', 'device', None))
    monkeypatch.setattr(signal_extraction, '_organizes', lambda name: True)
    monkeypatch.setattr(signal_extraction, '_adispatch_evidence_signals', dispatch)
    monkeypatch.setattr(signal_extraction.runtime, 'fact_store', store)
    assert not await signal_extraction._commit_fact_judgments(NAME, [{'source_fact_id': 'f'}], ['f'])
    dispatch.assert_not_awaited()
    store.amark_signal_processed.assert_not_awaited()
