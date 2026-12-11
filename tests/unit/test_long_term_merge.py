"""The shared three-way merge samples, plus limits too large to keep as samples."""

from copy import deepcopy
import json
from pathlib import Path

import pytest

from memory.long_term_merge import PROGRESS_MAX, merge_documents, merge_retirement, same_content
from utils.long_term_memory_protocol import document

CASES = json.loads((Path(__file__).parents[1] / 'fixtures/long_term_merge_cases.json').read_text(encoding='utf-8'))['cases']


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_shared_merge_case(case):
    inputs = deepcopy([case['base'], case['local'], case['remote']])
    merged = merge_documents(case['base'], case['local'], case['remote'], case['completedAt'])
    assert merged == case['expected']
    # Every merged document must itself be publishable, and merging never edits its inputs.
    assert document(merged) == merged
    assert [case['base'], case['local'], case['remote']] == inputs


@pytest.mark.parametrize('case', CASES, ids=[case['name'] for case in CASES])
def test_merging_the_result_again_changes_nothing(case):
    """Once the merged document is published and becomes the base, there is nothing left to publish."""
    merged = merge_documents(case['base'], case['local'], case['remote'], case['completedAt'])
    base = {'document': merged, 'nativeEntries': merged['entries']}
    assert merge_documents(base, merged, merged, case['completedAt']) == merged


def _document(**parts):
    return {'schemaVersion': 3, 'completedAt': 1000, 'entries': [], 'evidence': {'retirements': [], 'confirmations': []},
            'progress': {'a': [], 'b': []}, **parts}


def test_progress_drops_the_oldest_published_entries_first():
    published = [f'{index:032x}' for index in range(PROGRESS_MAX)]
    added = [f'{index:032x}' for index in range(PROGRESS_MAX, PROGRESS_MAX + 3)]
    base = {'document': _document(progress={'a': published, 'b': []}), 'nativeEntries': []}
    merged = merge_documents(base, _document(progress={'a': published + added, 'b': []}),
                             _document(progress={'a': published, 'b': []}), 9000)
    assert merged['progress']['a'] == published[3:] + added
    assert document(merged) == merged


def test_identifier_lists_keep_the_newest_within_their_limit():
    def entry(ids):
        return {'kind': 'reflection', 'subject': 'master', 'id': 'r1', 'text': 'text', 'metadata': {'sourceFactIds': ids}}
    old = [f'f{index}' for index in range(199)]
    base = {'document': _document(entries=[entry(old)]), 'nativeEntries': [entry(old)]}
    merged = merge_documents(base, _document(entries=[entry([*old, 'here'])]), _document(entries=[entry([*old, 'there'])]), 9000)
    assert merged['entries'][0]['metadata']['sourceFactIds'] == [*old[1:], 'there', 'here']
    assert document(merged) == merged


@pytest.mark.parametrize('old_peer', [False, True])
def test_concurrent_vote_changes_preserve_independent_proofs_and_drop_withdrawn_ids(old_peer):
    def vote(fid):
        subject, _, fid = fid.rpartition('/')
        return {'subject': subject or 'master', 'factId': fid, 'sourceMessageIds': ['chat-' + fid]}

    def snapshot(ids, proofs):
        meta = {'signalFactIds': ids}
        if proofs is not None:
            meta['signalVotes'] = [vote(fid) for fid in proofs]
        return _document(entries=[{'id': 'r', 'kind': 'reflection', 'subject': 'master', 'text': 'Music', 'metadata': meta}])

    shared = snapshot(['gone', 'keep', 'now-unproven'], ['gone', 'keep', 'now-unproven'])
    base = {'document': shared, 'nativeEntries': shared['entries']}
    mine = snapshot(['keep', 'local', 'now-unproven'], ['keep', 'local'])
    peer = snapshot(['gone', 'keep', 'now-unproven', 'peer'], None if old_peer else
                    ['gone', 'keep', 'now-unproven', 'neko/gone', 'peer', 'standalone'])
    merged = merge_documents(base, mine, peer, 2000)
    meta = merged['entries'][0]['metadata']
    assert set(meta['signalFactIds']) == {'keep', 'local', 'peer', 'now-unproven'}
    expected = {('master', 'keep'), ('master', 'local')}
    if not old_peer:
        expected.update({('neko', 'gone'), ('master', 'peer'), ('master', 'standalone')})
    assert {(v['subject'], v['factId']) for v in meta['signalVotes']} == expected
    assert document(merged) == merged


def test_withdrawn_proof_cannot_attach_new_sources_to_a_rewritten_target():
    def entry(text, ids):
        votes = [{'subject': 'master', 'factId': 'f', 'sourceMessageIds': ids}] if ids else []
        return {'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': text,
                'metadata': {'signalFactIds': ['f'] if ids else [], 'signalVotes': votes}}

    original = _document(entries=[entry('Tea', ['a'])])
    base = {'document': original, 'nativeEntries': original['entries']}
    extended = _document(entries=[entry('Tea', ['a', 'b'])])
    rewritten = _document(entries=[entry('Coffee', [])])
    for left, right in ((extended, rewritten), (rewritten, extended)):
        selected = merge_documents(base, left, right, 2000)['entries'][0]
        assert selected['text'] == 'Coffee'
        assert selected['metadata']['signalVotes'] == []


def test_explicit_vote_list_keeps_another_subject_after_the_bare_id_drops():
    votes = [{'subject': subject, 'factId': 'shared', 'sourceMessageIds': [subject + '-chat']}
             for subject in ('master', 'neko')]
    row = {'id': 'r', 'kind': 'reflection', 'subject': 'master', 'text': 'Music',
           'metadata': {'signalVotes': votes, 'signalFactIds': ['shared']}}
    shared = _document(entries=[row])
    changed = _document(entries=[{**row, 'metadata': {'signalVotes': votes[1:], 'signalFactIds': []}}])
    base = {'document': shared, 'nativeEntries': shared['entries']}

    for local, remote in [(shared, changed), (changed, shared)]:
        merged = merge_documents(base, local, remote, 2000)
        assert merged['entries'][0]['metadata']['signalVotes'] == votes[1:]


def test_retirement_join_keeps_an_unproven_cutoff_only_when_neither_side_has_a_correction():
    old = {'id': 'r1', 'subject': 'master', 'sourceMessageIds': ['s1'], 'retiredThroughAt': 1000}
    new = {'id': 'r1', 'subject': 'master', 'sourceMessageIds': ['s2'], 'retiredThroughAt': 2000}
    assert merge_retirement(old, new)['retiredThroughAt'] == 2000
    proven = {**new, 'retiredBySourceMessageIds': ['c1'], 'retiredThroughAtFromCorrection': True}
    joined = merge_retirement(old, proven)
    assert joined['retiredThroughAt'] == 2000 and joined['retiredThroughAtFromCorrection'] is True
    # The unproven processing time never outlasts a correction that carries its own clock.
    assert merge_retirement({**old, 'retiredThroughAt': 5000}, proven)['retiredThroughAt'] == 2000


def test_joined_evidence_never_exceeds_what_a_snapshot_may_carry(monkeypatch):
    from memory import long_term_merge
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_MAX', 3)

    def retired(prefix):
        return [{'id': f'{prefix}{index}', 'subject': 'master', 'sourceMessageIds': ['s']} for index in range(3)]
    mine = _document(evidence={'retirements': retired('here'), 'confirmations': []})
    theirs = _document(evidence={'retirements': retired('there'), 'confirmations': []})
    merged = merge_documents(None, mine, theirs, 9000)
    # The published records come first, so they are the oldest and go first.
    assert [row['id'] for row in merged['evidence']['retirements']] == ['here0', 'here1', 'here2']
    assert document(merged) == merged


def test_same_content_ignores_only_the_completion_time():
    assert same_content(_document(), {**_document(), 'completedAt': 2000})
    assert not same_content(_document(), _document(progress={'a': ['a' * 32], 'b': []}))
    older = {'schemaVersion': 2, 'completedAt': 1, 'entries': [], 'evidence': {'retirements': [], 'confirmations': []}}
    assert same_content(older, _document())
    rows = [{'kind': kind, 'subject': 'master', 'id': 'x', 'text': 'text', 'metadata': {}} for kind in ('persona', 'reflection')]
    assert same_content(_document(entries=rows), _document(entries=rows[::-1]))


def test_evidence_is_trimmed_oldest_first_long_before_the_protocol_limit():
    from memory.long_term_merge import EVIDENCE_PRUNE_ABOVE, EVIDENCE_PRUNE_TO, RETIREMENT_SOURCES_MAX, prune_evidence
    small = {'retirements': [{'id': 'r', 'subject': 'master', 'sourceMessageIds': ['s']}], 'confirmations': []}
    assert prune_evidence(small) is small
    retirements = [{'id': f'r{index}', 'subject': 'master', 'sourceMessageIds': ['s']} for index in range(EVIDENCE_PRUNE_ABOVE + 1)]
    confirmations = [{'fingerprint': f'1:{index}:1', 'factId': 'f'} for index in range(EVIDENCE_PRUNE_ABOVE + 1)]
    pruned = prune_evidence({'retirements': retirements, 'confirmations': confirmations})
    assert pruned['retirements'] == retirements[-EVIDENCE_PRUNE_TO:]
    assert pruned['confirmations'] == confirmations[-EVIDENCE_PRUNE_TO:]
    at_limit = {'retirements': retirements[:EVIDENCE_PRUNE_ABOVE], 'confirmations': []}
    assert prune_evidence(at_limit) is at_limit
    sources = [f's{index}' for index in range(RETIREMENT_SOURCES_MAX + 5)]
    wide = prune_evidence({'retirements': [{'id': 'r', 'subject': 'master', 'sourceMessageIds': sources}], 'confirmations': []})
    assert wide['retirements'][0]['sourceMessageIds'] == sources[5:]
    assert document(_document(evidence=pruned)) and document(_document(evidence=wide))


def test_fitting_merged_evidence_reports_only_records_this_device_held(monkeypatch):
    from memory import long_term_merge

    def retirement(identity):
        return {'id': identity, 'subject': 'master', 'sourceMessageIds': [f'source-{identity}']}

    def held(*identities):
        return _document(evidence={'retirements': [retirement(identity) for identity in identities], 'confirmations': []})
    monkeypatch.setattr(long_term_merge, 'EVIDENCE_MAX', 3)
    base = {'document': held('a', 'b'), 'nativeEntries': []}
    # Each side adds one record to the two both started from: four do not fit, the oldest goes.
    report = {}
    merged = merge_documents(base, held('a', 'b', 'mine'), held('a', 'b', 'theirs'), 9000, report=report)
    assert [row['id'] for row in merged['evidence']['retirements']] == ['b', 'theirs', 'mine']
    assert report == {'localEvidenceDropped': True}
    # The lists fit: nothing is cut, whatever the three-way merge itself removed.
    report = {}
    merged = merge_documents(base, held('a', 'b', 'mine'), held('b'), 9000, report=report)
    assert [row['id'] for row in merged['evidence']['retirements']] == ['b', 'mine']
    assert report == {'localEvidenceDropped': False}
    # A cut that takes only records this device never held is not this device's loss.
    report = {}
    merged = merge_documents(None, held('mine'), held('x', 'y', 'z'), 9000, report=report)
    assert [row['id'] for row in merged['evidence']['retirements']] == ['y', 'z', 'mine']
    assert report == {'localEvidenceDropped': False}
    # Without a report the merge is what it always was.
    assert merge_documents(base, held('a', 'b', 'mine'), held('a', 'b', 'theirs'), 9000) == merge_documents(
        base, held('a', 'b', 'mine'), held('a', 'b', 'theirs'), 9000, report={})


def test_synthesis_origin_matches_the_mobile_unicode_vector():
    from memory.synthesis_identity import synthesis_batch_digest, synthesis_origin
    facts = [('f-α', 'master', 'Reads in the afternoon.'), ('evt🌙', 'relationship', '喜欢散步。'),
             ('f3', 'neko', 'Pi'), ('f4', 'master', 'Quiet'), ('f5', 'master', 'Tea')]
    batch = synthesis_batch_digest([dict(id=fid, entity=owner, text=text) for fid, owner, text in facts])
    assert synthesis_origin(batch, 0, 'master', '偏爱安静。', ['f-α', 'evt🌙']) == (
        'synth:v1:2d5d329b0b4dfff2893a63060b9a018873a0db15959fb3426bc57adfb6392226:0:'
        'd63ad86a729422b0b38146d1d2a76cc3d919d4c1f17a49ec7ad2182cb69a8542')


@pytest.mark.parametrize('case,expected', [
    ('same', 1), ('two-fallbacks', 1), ('ordinary-only', 2), ('legacy-id', 2), ('legacy-source', 2),
    ('different-batch', 2), ('different-slot', 2), ('changed-words', 2), ('changed-citations', 2),
    ('changed-owner', 2), ('timed-event', 2), ('voted', 2), ('confirmed', 2), ('reverted-edit', 2),
    ('already-two', 2), ('has-sibling', 2), ('cold', 1), ('one-link', 1), ('two-links', 2),
    ('previously-published', 1), ('edited-duplicate', 3),
])
def test_only_exact_fallback_synthesis_can_share_an_id(case, expected):
    from memory.synthesis_identity import synthesis_origin

    batch, text, ids = '0' * 64, 'Prefers tea.', ['f0', 'f1']
    fallback, ordinary = 'ref_fallback_' + 'a' * 32, 'ref_' + 'b' * 16
    witness = synthesis_origin(batch, 0, 'master', text, ids)
    def line(rid):
        return {'kind': 'reflection', 'subject': 'master', 'id': rid, 'text': text, 'metadata': {
            'sourceSyncId': witness, 'sourceFactIds': ids[:], 'createdAt': 10, 'updatedAt': 10, 'status': 'pending'}}
    def packet(rows):
        return {'schemaVersion': 3, 'completedAt': 50, 'entries': rows, 'evidence': {'retirements': [], 'confirmations': []},
                'progress': {'a': [], 'b': []}}
    def link(key, rid):
        return {'kind': 'persona', 'subject': 'master', 'id': key, 'text': 'Linked impression',
                'metadata': {'sourceReflectionIds': [rid]}}

    local, remote = packet([line(fallback)]), packet([line(ordinary)])
    peer = remote['entries'][0]
    meta = peer['metadata']
    baseline = packet([])
    if case == 'two-fallbacks':
        peer['id'] = 'ref_fallback_' + 'f' * 32
    elif case in ('ordinary-only', 'legacy-id'):
        local['entries'][0]['id'] = ('local-reflection-123' if case == 'ordinary-only' else 'ref_' + 'a' * 16)
    elif case == 'legacy-source':
        meta.pop('sourceSyncId')
    elif case in ('different-batch', 'different-slot'):
        meta['sourceSyncId'] = synthesis_origin('1' * 64 if case == 'different-batch' else batch,
                                                2 if case == 'different-slot' else 0, 'master', text, ids)
    elif case == 'changed-words':
        peer['text'] += ' Changed.'
    elif case == 'changed-citations':
        meta['sourceFactIds'].append('late')
    elif case == 'changed-owner':
        peer['subject'] = 'neko'
    elif case == 'timed-event':
        meta['eventStartAt'] = 15
    elif case == 'voted':
        meta['signalFactIds'] = ['vote']
    elif case == 'confirmed':
        meta['status'] = 'confirmed'
    elif case == 'reverted-edit':
        meta['synthesisBatchId'] = 'invalidated'
    elif case == 'already-two':
        local['entries'].append(line(ordinary))
    elif case == 'edited-duplicate':
        edited = line('edited-topic')
        edited['text'] = 'User changed the wording.'
        local['entries'].append(edited)
    elif case == 'has-sibling':
        sibling = line('other-topic')
        sibling['metadata']['sourceSyncId'] = synthesis_origin(batch, 1, 'master', text, ids)
        remote['entries'].append(sibling)
    elif case == 'cold':
        remote['cold'] = [{'kind': 'reflection', 'subject': 'master', 'id': fallback, 'status': 'archived', 'archivedAt': 5}]
    elif case in ('one-link', 'two-links'):
        remote['entries'].append(link('one', fallback))
        if case == 'two-links':
            local['entries'].append(link('two', ordinary))
    elif case == 'previously-published':
        # The peer no longer lists the old ID. Ordinary three-way deletion precedes alias matching.
        baseline = packet([line(fallback)])
        baseline['entries'][0]['metadata']['importance'] = 4
    before = deepcopy((local, remote, baseline))
    for mine, theirs in ((local, remote), (remote, local)):
        report = {}
        merged = merge_documents({'document': baseline, 'nativeEntries': baseline['entries']}, mine, theirs, 100, report=report)
        rows = [r for r in merged['entries'] if r['kind'] == 'reflection']
        assert len(rows) == expected
        if expected == 1 and case != 'cold':
            if case != 'previously-published':
                assert rows[0]['id'] == (fallback if case in ('one-link', 'two-fallbacks') else ordinary)
            links = [rid for r in merged['entries'] for rid in r['metadata'].get('sourceReflectionIds', ())]
            assert all(rid == rows[0]['id'] for rid in links)
            repeated = merge_documents({'document': merged, 'nativeEntries': merged['entries']}, merged, merged, 101)
            assert same_content(repeated, merged)
        if case == 'cold':
            assert merged['cold'] == remote['cold'] and 'reflectionAliases' not in report
        assert document(merged) == merged
    assert before == (local, remote, baseline)


@pytest.mark.parametrize('proof', ['both', 'missing-source', 'wrong-fnv', 'partial', 'different-markers', 'later-review'])
def test_preserves_proven_phone_batch_attribution_when_the_fallback_id_is_referenced(proof):
    from memory._reflection.schema import mobile_batch_id
    from memory.synthesis_identity import synthesis_batch_digest, synthesis_origin
    facts = [{'id': f'f{i}', 'entity': 'master', 'text': f'Observation {i}'} for i in range(5)]
    ids = [f['id'] for f in facts]
    stamp = mobile_batch_id(ids)
    cited = ids[:3] if proof == 'partial' else ids[:]
    text = 'Enjoys reading.'
    origin = synthesis_origin(synthesis_batch_digest(facts), 0, 'master', text, cited)
    fallback = 'ref_fallback_' + 'a' * 32
    ordinary = 'local-reflection-abc'
    meta = {'createdAt': 20, 'updatedAt': 20, 'sourceFactIds': cited, 'sourceSyncId': origin, 'status': 'pending',
            'evidenceReview': 'supported', 'reinforcement': 0.2, 'eventStartAt': 20, 'reinLastSignalAt': 20}
    def packet(rid, fields):
        entries = [{'kind': 'fact', 'id': f['id'], 'subject': f['entity'], 'text': f['text'], 'metadata': {}} for f in facts]
        entries.append({'kind': 'reflection', 'subject': 'master', 'id': rid, 'text': text, 'metadata': {**meta, **fields}})
        return {'schemaVersion': 3, 'completedAt': 100, 'entries': entries, 'progress': {'a': [], 'b': []},
                'evidence': {'retirements': [], 'confirmations': []}}
    desktop = packet(fallback, dict(disputation=0, userConfirmCount=0, userFactReinforceCount=0, subZeroDays=0))
    phone = packet(ordinary, dict(createdAt=40, updatedAt=40, eventStartAt=40, reinLastSignalAt=39, evidenceReviewedAt=39,
                                  sourceAttribution='batch', synthesisBatchId=stamp, eventWhen=None, eventEndAt=None))
    if proof == 'missing-source':
        phone['entries'].pop(0)
    elif proof == 'wrong-fnv':
        phone['entries'][-1]['metadata']['synthesisBatchId'] = 'local-reflection-deadbeef'
    elif proof == 'different-markers':
        desktop['entries'][-1]['metadata']['synthesisBatchId'] = 'local-reflection-deadbeef'
    elif proof == 'later-review':
        phone['entries'][-1]['metadata']['evidenceReviewedAt'] = 41
    desktop['entries'].append({'kind': 'persona', 'subject': 'master', 'id': 'linked', 'text': 'A linked memory',
                               'metadata': {'sourceReflectionIds': [fallback]}})
    for a, b in ((desktop, phone), (phone, desktop)):
        merged = merge_documents(None, a, b, 200)
        result = [r for r in merged['entries'] if r['kind'] == 'reflection']
        if proof == 'both':
            line, = result
            assert line['id'] == fallback
            assert line['metadata']['synthesisBatchId'] == stamp and line['metadata']['sourceAttribution'] == 'batch'
        else:
            assert {r['id'] for r in result} == {ordinary, fallback}
        assert document(merged) == merged


@pytest.mark.parametrize('fallback_first', [True, False])
@pytest.mark.parametrize('case', ['equivalent', 'deleted', 'independent', 'new-words', 'old-peer', 'different-base',
                                  'previously-separate', 'local-id-conflict', 'cold'])
def test_transfer_only_a_proven_native_receipt_after_the_peer_removed_the_id(case, fallback_first):
    from memory.synthesis_identity import synthesis_origin

    original, kept = 'ref_fallback_' + 'a' * 32, 'ref_' + 'b' * 16
    if not fallback_first:
        original, kept = kept, original
    text, cited = 'Prefers tea.', ['source']
    receipt = synthesis_origin('f' * 64, 0, 'master', text, cited)
    def row(rid):
        return {'kind': 'reflection', 'subject': 'master', 'id': rid, 'text': text,
                'metadata': {'status': 'pending', 'sourceFactIds': cited, 'sourceSyncId': receipt}}
    def packet(*rows):
        return {'schemaVersion': 3, 'completedAt': 100, 'entries': list(rows), 'evidence': {'retirements': [], 'confirmations': []},
                'progress': {'a': [], 'b': []}}
    mine, peer = packet(row(original)), packet(row(kept))
    shared = deepcopy(mine)
    if case == 'deleted':
        peer['entries'].clear()
    elif case == 'independent':
        peer['entries'][0]['metadata']['sourceSyncId'] = synthesis_origin('1' * 64, 0, 'master', text, cited)
    elif case == 'new-words':
        peer['entries'][0]['text'] = 'The person no longer prefers tea.'
    elif case == 'old-peer':
        peer['entries'][0]['metadata'].pop('sourceSyncId')
    elif case == 'different-base':
        shared['entries'][0]['metadata'].pop('sourceSyncId')
    elif case == 'previously-separate':
        shared['entries'].append(row(kept))
    elif case == 'local-id-conflict':
        independent = row(kept)
        independent['metadata']['sourceSyncId'] = 'local-manual'
        mine['entries'].append(independent)
    elif case == 'cold':
        peer['cold'] = [{'kind': 'reflection', 'subject': 'master', 'id': original, 'status': 'archived', 'archivedAt': 5}]
    report = {}
    result = merge_documents({'document': shared, 'nativeEntries': shared['entries']}, mine, peer, 200, report=report)
    assert original not in {r['id'] for r in result['entries']}
    if case == 'equivalent':
        assert result['entries'] == peer['entries']
        assert report['reflectionAliases'] == {('master', original): kept}
    else:
        assert not report.get('reflectionAliases')
    if case == 'deleted':
        assert not result['entries']

@pytest.mark.parametrize('local,remote,expected', [(3, 3, 3), (3, 2.5, 2.5), (2.5, 2, 1.5),
                                                  (9, 9, 10), (9, 3, 9), (9, 2.5, 8.5)])
def test_concurrent_updates_from_uncapped_reinforcement(local, remote, expected):
    def snapshot(score, votes):
        return _document(entries=[{'kind': 'persona', 'subject': 'master', 'id': 'p', 'text': 'Tea',
                                   'metadata': {'reinforcement': score, 'signalFactIds': votes}}])
    start = snapshot(8, [])
    before = {'document': start, 'nativeEntries': start['entries']}
    for left, right in [(snapshot(local, ['a']), snapshot(remote, ['b'])), (snapshot(remote, ['b']), snapshot(local, ['a']))]:
        result = merge_documents(before, left, right, 101)
        assert result['entries'][0]['metadata']['reinforcement'] == expected
        assert set(result['entries'][0]['metadata']['signalFactIds']) == {'a', 'b'}
        replay = merge_documents({'document': result, 'nativeEntries': result['entries']}, result, result, 102)
        assert replay['entries'] == result['entries']


@pytest.mark.parametrize('prior,ours,theirs,expected', [
    (['P', 'Q'], ['P', 'Q', 'A'], ['P', 'Q', 'B'], ['A', 'B', 'P', 'Q']),
    (['P', 'Q'], ['P', 'A'], ['P', 'Q', 'B'], ['A', 'B', 'P']),
    (['P', 'Q'], ['P', 'Q'], ['Q', 'B'], ['Q', 'B']),
    ([], ['A'], ['B'], ['A', 'B']),
    ([], [f'a{i:03}' for i in range(199)] + ['🌙'], ['\ue000', '\U00010000'], [f'a{i:03}' for i in range(2, 199)] + ['\ue000', '\U00010000', '🌙']),
])
def test_concurrent_receipts_for_one_fact_retain_only_explicit_vote_sources(tmp_path, prior, ours, theirs, expected):
    from memory.long_term_sync import acknowledge_fact_votes, export_document, import_document, read_views, view_files
    from utils.file_utils import atomic_write_json

    def packet(sources):
        vote = {'factId': 'f', 'subject': 'master', 'sourceMessageIds': sources}
        return _document(entries=[
            {'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Tea drinker',
             'metadata': {'signalFactIds': ['f'], 'signalVotes': [vote]}},
            {'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'Tea',
             'metadata': {'signalJudged': True, 'sourceMessageIds': ['not-voted']}},
        ])
    start = packet(prior)
    empty = read_views(tmp_path)
    base = {'document': start, 'nativeEntries': start['entries']}
    for mine, remote in ((packet(ours), packet(theirs)), (packet(theirs), packet(ours))):
        merged = merge_documents(base, mine, remote, 101)
        native = import_document(mine, empty, merged=True)
        received = import_document(merged, native, merged=True, published=remote, base_document=start)
        acknowledge_fact_votes(received, remote, base_document=start)
        for name, value in view_files(received).items():
            atomic_write_json(tmp_path / name, value)
        sent = export_document(read_views(tmp_path), 102)
        for snapshot in (merged, sent):
            meta = next(row['metadata'] for row in snapshot['entries'] if row['kind'] == 'reflection')
            assert meta['signalVotes'] == [{'factId': 'f', 'subject': 'master', 'sourceMessageIds': expected}]


def test_source_cap_keeps_the_latest_spelling_and_treats_a_bare_id_separately():
    suffix = 'a' * 32
    earlier = [f'chat-{i}' for i in range(199)]
    def packet(ids, clock):
        return _document(entries=[{'kind': 'fact', 'subject': 'master', 'id': 'f', 'text': 'Shared',
                                   'metadata': {'sourceMessageIds': ids, 'sourceCreatedAt': clock}}])
    merged = merge_documents(None, packet(['sync:' + suffix, suffix], 1000), packet(['recent:' + suffix, *earlier], 2000), 100)
    assert merged['entries'][0]['metadata']['sourceMessageIds'] == [*earlier[1:], 'sync:' + suffix, suffix]
    assert 'sourceCreatedAt' not in merged['entries'][0]['metadata']


@pytest.mark.parametrize('independent', [198, 199, 200])
def test_concurrent_vote_source_cap_counts_original_chats(tmp_path, independent):
    from memory.evidence import fact_vote_covered, recorded_fact_votes
    from memory.long_term_sync import export_document, import_document, read_views, view_files
    from utils.file_utils import atomic_write_json

    recent, sync = (prefix + 'a' * 32 for prefix in ('recent:', 'sync:'))
    withdrawn = 'b' * 32
    chats = sorted(f'chat-{i}' for i in range(independent))
    def packet(ids):
        vote = {'subject': 'master', 'factId': 'f', 'sourceMessageIds': ids}
        return _document(entries=[{'kind': 'reflection', 'subject': 'master', 'id': 'r', 'text': 'Tea',
                                   'metadata': {'signalFactIds': ['f'], 'signalVotes': [vote]}}])

    start = packet(['sync:' + withdrawn])
    base = {'document': start, 'nativeEntries': start['entries']}
    left, right = packet([recent, *chats[:100]]), packet(['recent:' + withdrawn, sync, *chats[100:]])
    expected = [*chats, recent, sync] if independent == 198 else [*chats, sync][-200:]
    for index, (mine, peer) in enumerate(((left, right), (right, left))):
        directory = tmp_path / str(index)
        directory.mkdir()
        merged = merge_documents(base, mine, peer, 200)
        assert merged['entries'][0]['metadata']['signalVotes'][0]['sourceMessageIds'] == expected
        native = import_document(merged, read_views(directory), merged=True, published=peer, base_document=start)
        for name, value in view_files(native).items():
            atomic_write_json(directory / name, value)
        reopened = read_views(directory)
        assert export_document(reopened, 201)['entries'][0]['metadata']['signalVotes'][0]['sourceMessageIds'] == expected
        recorded = recorded_fact_votes(reopened['reflections'][0])
        assert fact_vote_covered(recorded, 'master', 'different-fact', ['chat-0']) == ('chat-0' in expected)
        assert not fact_vote_covered(recorded, 'master', 'different-fact', ['recent:' + withdrawn])
