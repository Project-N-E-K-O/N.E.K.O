"""Three-way merge of portable learned-memory documents.

Pure functions over plain JSON values, so every client can apply the same
rules and run the same samples (tests/fixtures/long_term_merge_cases.json).
Nothing here reads a clock, a file or a native memory row.
"""

import math
from copy import deepcopy

from utils.long_term_memory_protocol import retired_wording_id
from memory.synthesis_identity import merge_fallback_reflections

SCHEMA_VERSION = 3
PROGRESS_MAX = 2000
EVIDENCE_MAX = 20000
COLD_MAX = 20000
MAX_INTEGER = 9_007_199_254_740_991

# A later lifecycle stage wins a contested wording; an equal one goes to the
# side the server already holds.
STATUS_RANK = {'pending': 0, 'active': 1, 'confirmed': 2, 'promote_blocked': 3, 'promoted': 4, 'archived': 5,
               'denied': 6, 'merged': 6, 'superseded': 6, 'retracted': 6}
ONLY_TURNS_TRUE = frozenset(('absorbed', 'archived', 'signalJudged'))
COUNTERS = frozenset(('reinforcement', 'disputation', 'userConfirmCount', 'userFactReinforceCount', 'importance'))
# A day both devices counted is still one day, so these never add up.
LATEST = frozenset(('subZeroDays', 'subZeroLastIncrementDate', 'reinLastSignalAt', 'dispLastSignalAt', 'updatedAt',
                    'promotedAt', 'confirmedAt', 'evidenceReviewedAt', 'evidenceReviewAttemptAt', 'sourceUpgradedAt',
                    'archivedAt', 'voidedAt', 'suppressedAt'))
ID_LISTS = {'sourceMessageIds': 200, 'sourceFactIds': 200, 'sourceReflectionIds': 200, 'mergedFromIds': 200,
            'countedFactIds': 200, 'signalFactIds': 1000}
_ABSENT = object()


def empty_evidence():
    return {'retirements': [], 'confirmations': []}


def upgraded(document):
    """Read an older document as schema 3: its facts were all judged by their writer."""
    if document is None:
        return None
    if document['schemaVersion'] == SCHEMA_VERSION:
        return document
    result = {'schemaVersion': SCHEMA_VERSION, 'completedAt': document['completedAt'],
              'entries': upgraded_entries(document['entries']),
              'evidence': deepcopy(document.get('evidence') or empty_evidence()), 'progress': {'a': [], 'b': []}}
    return result


def cold_item(row):
    """The cold-list item a whole entry stands for, or None for an ordinary entry.

    Snapshots written before the ``cold`` list existed carried demoted rows in
    full: a fact archived by arbitration (``archived`` with ``archivedAt`` and a
    superseded or retracted status) and any archived reflection or persona
    entry. Every reader turns such a row into its cold-list item.
    """
    meta = row['metadata']
    if row['kind'] == 'fact':
        if not (meta.get('archived') and meta.get('archivedAt') is not None
                and meta.get('status') in ('superseded', 'retracted')):
            return None
        item = {'kind': 'fact', 'subject': row['subject'], 'id': row['id'], 'status': meta['status'],
                'archivedAt': meta['archivedAt']}
        superseded_by = meta.get('supersededById')
        if meta['status'] == 'superseded' and isinstance(superseded_by, str) and superseded_by.strip():
            item['supersededById'] = superseded_by
        return item
    if meta.get('archivedAt') is None and not meta.get('archived'):
        return None
    archived_at = meta.get('archivedAt')
    if not _number(archived_at):
        archived_at = meta.get('updatedAt') if _number(meta.get('updatedAt')) else 0
    return {'kind': row['kind'], 'subject': row['subject'], 'id': row['id'], 'status': 'archived',
            'archivedAt': archived_at}


def coldened(document):
    """The document with every whole demoted entry moved into its ``cold`` list.

    A row both listed and carried in full is a cold row: the list wins over
    any copy, wherever the copy came from.
    """
    if document is None:
        return None
    entries, cold = [], list(document.get('cold') or [])
    listed = {_key(item) for item in cold}
    moved = False
    for row in document['entries']:
        item = cold_item(row)
        if item is None and _key(row) not in listed:
            entries.append(row)
            continue
        moved = True
        if item is not None and _key(item) not in listed:
            listed.add(_key(item))
            cold.append(item)
    if not moved:
        return document
    result = {**document, 'entries': entries}
    if cold:
        result['cold'] = cold
    return result


def coldened_entries(entries, cold=()):
    """Entries that stay entries once whole demoted rows and listed ones are taken out."""
    listed = {_key(item) for item in cold}
    return [row for row in entries if cold_item(row) is None and _key(row) not in listed]


def upgraded_entries(entries):
    return [{**row, 'metadata': {**row['metadata'], 'signalJudged': True}}
            if row['kind'] == 'fact' and 'signalJudged' not in row['metadata'] else row for row in entries]


def _key(row):
    return row['kind'], row['subject'], row['id']


def _corrections(row):
    """Corrections by what they replaced and when: the history keeps only its last few, so a count cannot tell a new one."""
    return {(item.get('text'), item.get('replacedAt')) for item in (row['metadata'].get('versionHistory') or [] if row else [])
            if item.get('reason') == 'correction'}


def _user_decided(local, base):
    """A confirmation or correction made here outlives a deletion made elsewhere."""
    before = base['metadata'] if base else {}
    return (local['metadata'].get('userConfirmCount', 0) > before.get('userConfirmCount', 0)
            or bool(_corrections(local) - _corrections(base)))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _bounded_chat_sources(sources):
    limit = ID_LISTS['sourceMessageIds']
    if len(sources) <= limit:
        return sources
    from memory.evidence import vote_message_identity
    # Keep the last spelling and position in the caller's order when aliases compete for space.
    distinct = {}
    for source in reversed(sources):
        distinct.setdefault(vote_message_identity(source), source)
    return list(reversed(distinct.values()))[-limit:]


def _merge_ids(name, base_local, local, base_remote, remote):
    removed = (set(base_local or ()) - set(local or ())) | (set(base_remote or ()) - set(remote or ()))
    merged = [item for item in dict.fromkeys([*(remote or ()), *(local or ())]) if item not in removed]
    return _bounded_chat_sources(merged) if name == 'sourceMessageIds' else merged[-ID_LISTS[name]:]


def merge_signal_votes(local, remote):
    # The server has accepted the remote decision for a shared fact. Later facts add independent receipts.
    votes = {(vote['subject'], vote['factId']): vote for vote in remote}
    for vote in local:
        votes.setdefault((vote['subject'], vote['factId']), vote)
    return list(votes.values())[-1000:]


def _merge_changed_signal_votes(base_local, local, base_remote, remote):
    from memory.evidence import vote_message_identity, vote_message_ids

    def sources(votes):
        return {(v['subject'], v['factId']): v['sourceMessageIds'] for v in votes} if votes is not _ABSENT else {}

    before_local, before_remote = sources(base_local), sources(base_remote)
    mine = sources(local)
    merged = []
    for vote in merge_signal_votes(local, remote):
        key = vote['subject'], vote['factId']
        ours, theirs = mine.get(key), vote['sourceMessageIds']
        if ours is not None and ours != theirs and ours != before_local.get(key):
            if theirs == before_remote.get(key):
                kept = ours
            else:
                removed = ((vote_message_ids(before_local.get(key, ())) - vote_message_ids(ours))
                           | (vote_message_ids(before_remote.get(key, ())) - vote_message_ids(theirs)))
                # Only explicitly voted sources participate. Both writers keep the same bounded set.
                kept = _bounded_chat_sources(sorted(mid for mid in set(ours) | set(theirs)
                                                    if vote_message_identity(mid) not in removed))
                if removed and not kept:
                    continue
            vote = {**vote, 'sourceMessageIds': kept}
        merged.append(vote)
    return merged


def withdrawn_signal_votes(prior, now):
    known = {(v['subject'], v['factId']) for v in prior.get('signalVotes', ())}
    if 'signalVotes' in now:
        return known - {(v['subject'], v['factId']) for v in now['signalVotes']}
    if 'signalFactIds' in now:
        missing_ids = set(prior.get('signalFactIds', ())) - set(now['signalFactIds'])
        return {key for key in known if key[1] in missing_ids}
    return set()


def _apply_vote_withdrawals(selected, left_base, left, right_base, right):
    from memory.evidence import vote_message_ids

    sides = [(row['metadata'], (old or {}).get('metadata', {}), row['text']) for old, row in ((left_base, left), (right_base, right))]
    if not any('signalVotes' in now for now, _, _ in sides):
        return
    removed = {}
    for now, prior, _ in sides:
        missing = withdrawn_signal_votes(prior, now)
        for vote in prior.get('signalVotes', ()):
            key = vote['subject'], vote['factId']
            if key in missing:
                removed.setdefault(key, set()).update(vote_message_ids(vote['sourceMessageIds']))
    if not removed:
        return
    # A withdrawn proof can still have a separately voted chat for the surviving wording.
    meta = selected['metadata']
    proofs = {(v['subject'], v['factId']): v for v in meta.get('signalVotes', ())
              if (v['subject'], v['factId']) not in removed}
    shared_ids = set.intersection(*(set(prior.get('signalFactIds', ())) for _, prior, _ in sides))
    for now, _, text in sides:
        if text != selected['text']:
            continue
        reported = set(now.get('signalFactIds', ()))
        for vote in now.get('signalVotes', ()):
            key = vote['subject'], vote['factId']
            if key not in removed:
                continue
            sources = [mid for mid in vote['sourceMessageIds'] if removed[key].isdisjoint(vote_message_ids([mid]))]
            if sources:
                proofs[key] = {**vote, 'sourceMessageIds': sources}
                if key[1] in shared_ids and key[1] in reported and key[1] not in meta.get('signalFactIds', ()):
                    meta['signalFactIds'] = [*meta.get('signalFactIds', ()), key[1]][-1000:]
    meta['signalVotes'] = list(proofs.values())[-1000:]


def _merge_field(name, base_local, local, base_remote, remote, local_wins, has_base):
    if local is _ABSENT or remote is _ABSENT:
        held_by_local = remote is _ABSENT
        if (base_remote if held_by_local else base_local) is _ABSENT:
            # The other side never had the field, so nothing contests it.
            return local if held_by_local else remote
        # One side dropped the field while the other rewrote it: the contested-wording rule decides.
        return local if local_wins else remote
    if name == 'signalVotes':
        return _merge_changed_signal_votes(base_local, local, base_remote, remote)
    if name in ONLY_TURNS_TRUE:
        return bool(local) or bool(remote)
    if name in ID_LISTS and isinstance(local, list) and isinstance(remote, list):
        return _merge_ids(name, None if base_local is _ABSENT else base_local, local,
                          None if base_remote is _ABSENT else base_remote, remote)
    if name in COUNTERS and _number(local) and _number(remote):
        if not has_base or (name == 'importance' and base_local is _ABSENT):
            value = max(local, remote)
        else:
            value = remote + (local - (0 if base_local is _ABSENT else base_local))
        if name == 'importance':
            value = min(10, max(1, value))
        elif name == 'reinforcement' and has_base:
            from config import EVIDENCE_REINFORCEMENT_CAP
            from memory.evidence import reinforcement_change
            capped = max(local, remote) <= EVIDENCE_REINFORCEMENT_CAP
            change = reinforcement_change(base_local if _number(base_local) else 0, local)
            # An uncapped peer keeps the original scale, regardless of delivery order.
            peer = (base_remote + reinforcement_change(base_remote, remote)
                    if not capped and remote <= EVIDENCE_REINFORCEMENT_CAP and _number(base_remote) else remote)
            value = min(EVIDENCE_REINFORCEMENT_CAP, peer + change) if capped else peer + change
        elif name in ('userConfirmCount', 'userFactReinforceCount'):
            value = max(0, value)
        return value if abs(value) <= MAX_INTEGER else remote
    if name in LATEST and ((_number(local) and _number(remote)) or (isinstance(local, str) and isinstance(remote, str))):
        return max(local, remote)
    if name == 'status':
        return local if STATUS_RANK.get(local, 1) > STATUS_RANK.get(remote, 1) else remote
    return local if local_wins else remote


def _shared_seed_adjustment(key, base, versions):
    """The initial score is the highest cited user importance. Both writers may have priced the same increase."""
    from config import EVIDENCE_REINFORCEMENT_CAP, IGNORED_REINFORCEMENT_DELTA
    from memory._reflection.schema import matches_synthesis_feedback, synthesis_seed, unvoted_synthesis_seed
    from utils.long_term_memory_protocol import SUBJECTS

    old = versions[0]
    rows = [version[key] for version in versions]
    meta = rows[0]['metadata']
    marker = meta.get('synthesisBatchId', '')
    if not marker.startswith('local-reflection-') or any(
        row['text'] != rows[0]['text'] or row['metadata'].get('synthesisBatchId') != marker for row in rows[1:]
    ):
        return None

    seed = (base.get('synthesisSeeds') or {}).get(key[1], {}).get(key[2])
    if not seed:
        seed = unvoted_synthesis_seed(meta)
    if not seed:
        return None
    cited = set(seed['ids'])
    if any(not cited.issubset(row['metadata'].get('sourceFactIds', ())) for row in rows):
        return None
    # A bare citation can be shared by different entities. Its wording and owner must survive on each side.
    facts = [[], [], []]
    for fid in seed['ids']:
        keys = [('fact', subject, fid) for subject in SUBJECTS if any(('fact', subject, fid) in v for v in versions)]
        if len(keys) != 1 or keys[0] not in old:
            return None
        source = keys[0]
        for members, version in zip(facts, versions):
            fact = version.get(source)
            if not fact or fact['text'] != old[source]['text'] or fact['metadata'].get('status'):
                return None
            members.append(fact['metadata'])
    before = seed['points']
    if synthesis_seed(facts[0]) != before:
        return None
    increases = []
    final_seed = before
    for members, row in zip(facts[1:], rows[1:]):
        current = row['metadata']
        points = synthesis_seed(members)
        increase = points - before
        if increase <= 0 or not _number(current.get('reinforcement')):
            return None
        base_score = meta.get('reinforcement', 0)
        start = min(EVIDENCE_REINFORCEMENT_CAP, base_score + increase)
        if not matches_synthesis_feedback(start, meta, current):
            # A stale peer can carry the upgraded facts before pricing the seed.
            # Preserve that explanation when the old score already explains its feedback.
            if matches_synthesis_feedback(base_score, meta, current):
                return None
            if not any(matches_synthesis_feedback(start + ignored * IGNORED_REINFORCEMENT_DELTA, meta, current)
                       for ignored in range(1, 1 + math.ceil(EVIDENCE_REINFORCEMENT_CAP / -IGNORED_REINFORCEMENT_DELTA))):
                return None
        increases.append(start - base_score)
        final_seed = max(final_seed, points)
    return min(increases), {'ids': seed['ids'], 'points': final_seed}


def crossing_fact_vote_settlement(base_local, local, base_remote, remote):
    """Settle a legacy writer crossing the cap against a concurrent change on the capped scale."""
    from config import EVIDENCE_REINFORCEMENT_CAP as cap, USER_FACT_REINFORCE_DELTA
    from memory.evidence import fact_combo_bonus

    scores = [row.get('reinforcement', 0) for row in (base_local, local, base_remote, remote)]
    start, mine, published, theirs = scores
    if start != published or start > cap or (mine > cap) == (theirs > cap):
        return None
    count = base_local.get('userFactReinforceCount', 0)
    if count != base_remote.get('userFactReinforceCount', 0):
        return None
    expected = []
    for row, score in ((local, mine), (remote, theirs)):
        added = row.get('userFactReinforceCount', 0) - count
        if added < 0 or (not added and (score == start or score > cap)):
            return None
        before_debits = start + added * USER_FACT_REINFORCE_DELTA + fact_combo_bonus(count, added)
        expected.append(before_debits if score > cap else min(cap, before_debits))

    # Only points still missing from each writer's own no-debit result survive as a debit.
    score = cap + min(0, mine - expected[0]) + min(0, theirs - expected[1])
    return score, max(0, cap - expected[1])


def complete_fact_source_time(selected, left, left_time, right, right_time, preferred):
    """An aggregate time is valid only for the original chats it actually covers."""
    from memory.evidence import vote_message_ids
    kept, mine, theirs = vote_message_ids(selected), vote_message_ids(left), vote_message_ids(right)
    if not (mine or theirs):
        return preferred
    if not kept:
        return None
    if mine == kept == theirs and left_time is not None and right_time is not None:
        return preferred
    if mine == kept and left_time is not None:
        return left_time
    if theirs == kept and right_time is not None:
        return right_time
    if mine and theirs and kept == mine | theirs and left_time is not None and right_time is not None:
        return max(left_time, right_time)
    # After trimming, the newest timestamp may belong to a chat that was left out.
    return None


def _reconcile_fact_source_time(chosen, local, remote):
    """Keep only clocks attested for the surviving wording, origin and original chats."""
    from memory.evidence import vote_message_ids

    selected = chosen['metadata']
    if not any('sourceCreatedAt' in row['metadata'] for row in (local, remote)):
        return
    ai_source = selected.get('source') == 'ai_disclosure'
    compatible = [row['metadata'] for row in (local, remote) if row['text'] == chosen['text']
                  and (row['metadata'].get('source') == 'ai_disclosure') == ai_source]
    selected_ids = selected.get('sourceMessageIds', ())
    clock = None
    if len(compatible) == 2:
        left, right = compatible
        clock = complete_fact_source_time(selected_ids, left.get('sourceMessageIds', ()), left.get('sourceCreatedAt'),
                                          right.get('sourceMessageIds', ()), right.get('sourceCreatedAt'),
                                          selected.get('sourceCreatedAt'))
    elif compatible and vote_message_ids(compatible[0].get('sourceMessageIds', ())) == vote_message_ids(selected_ids):
        clock = compatible[0].get('sourceCreatedAt')
    if clock is None:
        selected.pop('sourceCreatedAt', None)
    else:
        selected['sourceCreatedAt'] = clock


def _merge_entry(base_local, local, base_remote, remote, shared_seed=0):
    """Both sides hold the entry and at least one field differs on each."""
    has_base = base_local is not None or base_remote is not None
    old_local = {**(base_local['metadata'] if base_local else {}), **({'text': base_local['text']} if base_local else {})}
    old_remote = {**(base_remote['metadata'] if base_remote else {}), **({'text': base_remote['text']} if base_remote else {})}
    mine, theirs = {**local['metadata'], 'text': local['text']}, {**remote['metadata'], 'text': remote['text']}

    def resolve(name, local_wins):
        ours, yours = mine.get(name, _ABSENT), theirs.get(name, _ABSENT)
        before_ours, before_yours = old_local.get(name, _ABSENT), old_remote.get(name, _ABSENT)
        if name == 'reinforcement' and base_local and base_remote:
            crossing = crossing_fact_vote_settlement(old_local, mine, old_remote, theirs)
            if crossing is not None:
                return crossing[0]
        if has_base and ours == before_ours:
            return yours
        if has_base and yours == before_yours:
            return ours
        if ours == yours and (name not in COUNTERS or not has_base):
            # Two equal counters reached from one base are still two separate increments.
            return yours
        if shared_seed and name == 'reinforcement':
            ours -= shared_seed
        return _merge_field(name, before_ours, ours, before_yours, yours, local_wins, has_base)

    # The lifecycle stage is settled first; a wording both sides rewrote then
    # follows the side that reached that stage, or the published side when both did.
    stage = {name: resolve(name, False) for name in ('status', 'archived')}
    reached = stage
    local_wins = (all(mine.get(name, _ABSENT) == reached[name] for name in reached)
                  and any(theirs.get(name, _ABSENT) != reached[name] for name in reached))
    merged = {}
    for name in dict.fromkeys([*theirs, *mine]):
        value = stage[name] if name in stage else resolve(name, local_wins)
        if value is not _ABSENT:
            merged[name] = deepcopy(value)
    text = merged.pop('text')
    return {'kind': remote['kind'], 'subject': remote['subject'], 'id': remote['id'], 'text': text,
            'metadata': {name: merged[name] for name in sorted(merged)}}


def reconcile_wording_retirements(entries, versions):
    """Keep an offline rewrite and its original wording's independent retirement receipt."""
    proofs, originals, rewrites = {}, {}, {}
    def rank(item):
        return (item['at'], *(item.get(field, '') for field in ('reason', 'issue', 'mergedInto', 'restates')))

    for row in versions:
        meta = row['metadata']
        marker = meta.get('permanentSuppression')
        if not marker or meta.get('archived') or meta.get('archivedAt') is not None:
            continue
        key = (row['kind'], row['subject'], meta.get('retiredOriginalId', row['id']))
        words = proofs.setdefault(key, {})
        prior = words.get(row['text'])
        if not prior or rank(marker) > rank(prior):
            words[row['text']] = marker
        if key not in originals or 'retiredOriginalId' not in meta:
            originals[key] = row
    if not proofs:
        return
    stale_originals = set()
    for row in versions:
        key = _key(row)
        meta = row['metadata']
        if row['text'] in proofs.get(key, {}):
            stale_originals.add(key)
        if (key in proofs and row['text'] not in proofs[key] and not meta.get('permanentSuppression')
                and meta.get('voidedAt') is None and not meta.get('archived') and meta.get('archivedAt') is None
                and meta.get('status') not in ('denied', 'retracted', 'merged', 'superseded')):
            rewrites.setdefault(key, []).append(row)
    for key, words in proofs.items():
        kind, subject, original_id = key
        current = entries.get(key)
        alternatives = rewrites.get(key)
        if current and alternatives and (current['text'] in words or current['metadata'].get('permanentSuppression')
                or key in stale_originals and any(r['text'] == current['text'] for r in alternatives)):
            current = next((row for row in alternatives if row['text'] == current['text']), alternatives[-1])
            entries[key] = deepcopy(current)
        for text, marker in words.items():
            detached = (kind, subject, retired_wording_id(kind, subject, original_id, text))
            if detached in entries and entries[detached]['metadata'].get('retiredOriginalId') != original_id:
                raise ValueError('conflicting_retired_wording_id')
            if ((current and current['text'] == text) or
                    (not current and not originals[key]['metadata'].get('retiredOriginalId') and len(words) == 1)):
                base = deepcopy(current or originals[key])
                base['metadata'].update(status='superseded', permanentSuppression=deepcopy(marker))
                base['metadata'].pop('retiredOriginalId', None)
                entries[key] = base
                entries.pop(detached, None)
            else:
                entries[detached] = {'kind': kind, 'subject': subject, 'id': detached[2], 'text': text,
                                     'metadata': {'status': 'superseded', 'permanentSuppression': deepcopy(marker),
                                                  'retiredOriginalId': original_id}}


def merge_retirement(previous, incoming):
    """Join two records of one retired fact; a correction neither clock covers reopens the cutoff."""
    old_proof = bool(previous.get('retiredBySourceMessageIds') or previous.get('retiredThroughAtFromCorrection'))
    new_proof = bool(incoming.get('retiredBySourceMessageIds') or incoming.get('retiredThroughAtFromCorrection'))
    times = [item['retiredThroughAt'] for item, proof in [(previous, old_proof), (incoming, new_proof)]
             if 'retiredThroughAt' in item and (proof or not (old_proof or new_proof))]
    row = {**previous, **incoming,
           'sourceMessageIds': list(dict.fromkeys(previous['sourceMessageIds'] + incoming['sourceMessageIds']))}
    corrections = list(dict.fromkeys(previous.get('retiredBySourceMessageIds', []) + incoming.get('retiredBySourceMessageIds', [])))
    if corrections:
        row['retiredBySourceMessageIds'] = corrections
    covered = {identity for item in (previous, incoming) if 'retiredThroughAt' in item
               for identity in item.get('retiredBySourceMessageIds', [])}
    if times and not set(corrections) - covered:
        row['retiredThroughAt'] = max(times)
        if old_proof or new_proof:
            row['retiredThroughAtFromCorrection'] = True
    else:
        # A correction whose time is still unknown may be later than the known ones.
        row.pop('retiredThroughAt', None)
        row.pop('retiredThroughAtFromCorrection', None)
    return row


def _merge_records(base, local, remote, key, combine):
    """Keyed three-way merge keeping the published order, then what only this device adds."""
    before = {row[key]: row for row in base}
    mine = {row[key]: row for row in local}
    result, seen = [], set()
    for row in remote:
        identity = row[key]
        seen.add(identity)
        ours, old = mine.get(identity), before.get(identity)
        if ours is None:
            if old is None or row != old:
                result.append(deepcopy(row))
            # Removed here and untouched there stays removed.
        elif ours == old or ours == row:
            result.append(deepcopy(row))
        elif row == old:
            result.append(deepcopy(ours))
        else:
            result.append(combine(ours, row))
    for row in local:
        identity = row[key]
        if identity not in seen and (identity not in before or row != before[identity]):
            result.append(deepcopy(row))
    return result


def merge_progress(base, local, remote):
    """The published order is the order every device shares, so the oldest entries drop alike everywhere."""
    result = {}
    for name in ('a', 'b'):
        published = list(remote.get(name, []))
        known = set(published) | set(base.get(name, []))
        merged = published + [item for item in local.get(name, []) if item not in known]
        result[name] = merged[-PROGRESS_MAX:]
    return result


def merge_organizer(base, local, remote):
    """Whoever the server already names stays unless this device outranks it."""
    if local == base:
        return deepcopy(remote)
    if remote == base:
        return deepcopy(local)
    if local is not None and local['rank'] > (remote['rank'] if remote else 0):
        return deepcopy(local)
    return deepcopy(remote)


def merge_evidence(old, local, remote):
    """The merged evidence lists, and whether fitting them dropped a record this device held.

    Two lists that each fit the protocol can join into one that does not; the
    oldest records go, or the merged snapshot could never be applied or
    uploaded. A record removed by the three-way merge itself is not counted.
    """
    merged = {
        'retirements': _merge_records(old['retirements'], local['retirements'], remote['retirements'], 'id', merge_retirement),
        'confirmations': _merge_records(old['confirmations'], local['confirmations'], remote['confirmations'], 'fingerprint',
                                        lambda ours, yours: deepcopy(yours)),
    }
    dropped_here = False
    for field, key in (('retirements', 'id'), ('confirmations', 'fingerprint')):
        rows = merged[field]
        if len(rows) > EVIDENCE_MAX:
            held = {row[key] for row in local[field]}
            dropped_here = dropped_here or any(row[key] in held for row in rows[:-EVIDENCE_MAX])
            merged[field] = rows[-EVIDENCE_MAX:]
    return merged, dropped_here


def merge_documents(base, local, remote, completed_at, *, report=None, crossing_scores=None):
    """Merge this device's document with a newer published one.

    base is None, or {'document': the published document both started from,
    'nativeEntries': those entries as this device exports them}. A base on
    another lineage was never read by the remote writer, so it proves nothing
    about deletions and is ignored.

    report, when given, receives ``localEvidenceDropped``: whether fitting the
    evidence lists dropped a record this device held. The report also carries the initial
    scores already included by both writers so a subsequent recovery can use them.
    """
    narrow = remote['schemaVersion'] == 1
    remote = coldened(upgraded(remote))
    local = coldened(local)
    if base is not None and (base['document'].get('lineage', 0) != remote.get('lineage', 0)):
        base = None
    published = coldened(upgraded(base['document'])) if base else None
    before_remote = {_key(row): row for row in published['entries']} if base else {}
    before_local = ({_key(row): row for row in coldened_entries(upgraded_entries(base['nativeEntries']),
                                                                 published.get('cold') or [])}
                    if base else {})
    mine = {_key(row): row for row in local['entries']}
    theirs = {_key(row): row for row in remote['entries']}
    retired = {(row['subject'], row['id']) for row in remote['evidence']['retirements']}
    entries = {}
    for key in mine.keys() | theirs.keys() | before_local.keys() | before_remote.keys():
        ours, yours = mine.get(key), theirs.get(key)
        old_ours, old_yours = before_local.get(key), before_remote.get(key)
        if (narrow and yours is None and ours is not None and key[0] == 'reflection'
                and ours['metadata'].get('status') not in ('confirmed', 'promoted')):
            # Schema 1 never carried these, so their absence is not a deletion.
            chosen = ours
        elif ours == old_ours or ours == yours:
            chosen = yours
        elif yours == old_yours:
            chosen = ours
            if yours is None and old_ours is None and key[0] == 'fact' and key[1:] in retired:
                # Deleted elsewhere before this device ever shared a base with the deleter.
                chosen = None
        elif ours is None:
            chosen = yours
        elif yours is None:
            chosen = ours if _user_decided(ours, old_ours) else None
        else:
            shared_seed = 0
            if key[0] == 'reflection' and old_ours and old_yours:
                adjustment = _shared_seed_adjustment(key, base, (before_remote, mine, theirs))
                if adjustment:
                    shared_seed, seed = adjustment
                    if report is not None:
                        report.setdefault('synthesisSeeds', {}).setdefault(key[1], {})[key[2]] = seed
            chosen = _merge_entry(old_ours, ours, old_yours, yours, shared_seed)
        if chosen is not None:
            entries[key] = deepcopy(chosen)
            if crossing_scores and key in crossing_scores and ours and yours and ours['text'] == yours['text']:
                # Removing a duplicate can make one writer appear unchanged. Restore the
                # score settled from both original writes before any whole-row replacement.
                entries[key]['metadata']['reinforcement'] = crossing_scores[key]
            # An older peer may omit receipts while retaining the target's judged fact IDs.
            if ours and yours and 'signalVotes' not in chosen['metadata']:
                retained = set(chosen['metadata'].get('signalFactIds', []))
                known = merge_signal_votes(ours['metadata'].get('signalVotes', []), yours['metadata'].get('signalVotes', []))
                proofs = [vote for vote in known if vote['factId'] in retained]
                if 'signalVotes' in ours['metadata'] or 'signalVotes' in yours['metadata']:
                    entries[key]['metadata']['signalVotes'] = deepcopy(proofs)
            if ours and yours:
                if key[0] == 'fact':
                    _reconcile_fact_source_time(entries[key], ours, yours)
                _apply_vote_withdrawals(entries[key], old_ours, ours, old_yours, yours)
            # An older peer can change the wording without knowing the pin field.
            if key[0] == 'persona' and 'userPinned' not in chosen['metadata'] and ours and yours:
                for row in (ours, yours):
                    if 'userPinned' in row['metadata']:
                        entries[key]['metadata']['userPinned'] = row['metadata']['userPinned']
                        break
    reconcile_wording_retirements(entries, [*mine.values(), *theirs.values()])
    old = published or {'evidence': empty_evidence(), 'progress': {'a': [], 'b': []}}
    cold = merge_cold(old.get('cold') or [], local.get('cold') or [], remote.get('cold') or [])
    # A listed row is cold whatever either side did to its copy, and a device
    # without a base cannot bring a listed row back as new.
    for item in cold:
        entries.pop(_key(item), None)
    aliases = merge_fallback_reflections(entries, local, remote, base)
    if report is not None and aliases:
        report['reflectionAliases'] = aliases
    evidence, dropped_here = merge_evidence(old['evidence'], local['evidence'], remote['evidence'])
    if report is not None:
        report['localEvidenceDropped'] = dropped_here
    result = {
        'schemaVersion': SCHEMA_VERSION, 'completedAt': completed_at,
        'entries': [entries[key] for key in sorted(entries)],
        'evidence': evidence,
        'progress': merge_progress(old['progress'], local['progress'], remote['progress']),
    }
    organizer = merge_organizer(old.get('organizer'), local.get('organizer'), remote.get('organizer'))
    if organizer is not None:
        result['organizer'] = organizer
    maintenance = {name: max(local.get('maintenance', {}).get(name, 0), remote.get('maintenance', {}).get(name, 0))
                   for name in sorted({*local.get('maintenance', {}), *remote.get('maintenance', {})})}
    if maintenance:
        result['maintenance'] = maintenance
    lineage = max(local.get('lineage', 0), remote.get('lineage', 0))
    if lineage:
        result['lineage'] = lineage
    if cold:
        result['cold'] = cold
    return result


def rejecting_deletions(base_document, remote, *, aliases=()):
    """The remote document as it would read had it not dropped rows of the base silently.

    Used when the user keeps this device's memory: merged against the same
    base, a reinstated row counts as untouched by the remote, so this device's
    copy (or its own deletion) stands while every other remote change still
    applies. Rows the remote explains stay gone: listed cold, a retired fact,
    or a fallback reflection (``aliases``) that lives on under another id. The
    result keeps the remote's own schema version, on which the merge decides
    whether a missing unconfirmed reflection is a deletion.
    """
    original, remote = remote, coldened(upgraded(remote))
    if base_document is None or base_document.get('lineage', 0) != remote.get('lineage', 0):
        return original
    published = coldened(upgraded(base_document))
    gone = {_key(row) for row in remote['entries']} | {_key(item) for item in remote.get('cold') or []}
    gone |= {('fact', row['subject'], row['id']) for row in remote['evidence']['retirements']}
    gone |= {('reflection', *alias) for alias in aliases}
    kept = [deepcopy(row) for row in published['entries'] if _key(row) not in gone]
    return {**original, 'entries': [*original['entries'], *kept]} if kept else original


def _merge_cold_item(ours, yours):
    """One row both lists name: the later status (the published one on a tie) and the later time."""
    chosen = ours if STATUS_RANK.get(ours['status'], 0) > STATUS_RANK.get(yours['status'], 0) else yours
    item = {'kind': yours['kind'], 'subject': yours['subject'], 'id': yours['id'], 'status': chosen['status'],
            'archivedAt': max(ours['archivedAt'], yours['archivedAt'])}
    if 'supersededById' in chosen:
        item['supersededById'] = chosen['supersededById']
    return item


def merge_cold(base, local, remote):
    """Join two cold lists: the published order first, then what only this device adds.

    A row the base listed and the remote no longer does was pruned by the
    organizer and stays pruned, whatever this device holds. A row this device
    pruned stays pruned unless the remote changed it. At most COLD_MAX rows are
    kept, the oldest dropped first.
    """
    before = {_key(item): item for item in base}
    mine = {_key(item): item for item in local}
    result, seen = [], set()
    for item in remote:
        key = _key(item)
        if key in seen:
            continue
        seen.add(key)
        ours, old = mine.get(key), before.get(key)
        if ours is None:
            if old is None or item != old:
                result.append(deepcopy(item))
        elif ours == item or ours == old:
            result.append(deepcopy(item))
        else:
            result.append(_merge_cold_item(ours, item))
    for item in local:
        key = _key(item)
        if key not in seen and key not in before:
            seen.add(key)
            result.append(deepcopy(item))
    return result[-COLD_MAX:]


def same_content(left, right):
    """Whether two documents differ only in when they were completed."""
    def body(document):
        current = coldened(upgraded(document))
        return {**{name: value for name, value in current.items() if name not in ('completedAt', 'entries')},
                'entries': sorted(current['entries'], key=_key)}
    return body(left) == body(right)


# The cold list follows the evidence records: the organizer trims it well before
# the protocol limit, oldest (first published) first.
COLD_PRUNE_ABOVE = 16000
COLD_PRUNE_TO = 12000


def prune_cold(cold):
    """Drop the oldest cold-list rows once the list grows too long; the same list when nothing goes."""
    if len(cold) <= COLD_PRUNE_ABOVE:
        return cold
    return list(cold[-COLD_PRUNE_TO:])


# The protocol refuses a snapshot above 20000 evidence records, which would stop
# sync for the character. The organizer trims well before that, oldest first.
EVIDENCE_PRUNE_ABOVE = 16000
EVIDENCE_PRUNE_TO = 12000
RETIREMENT_SOURCES_MAX = 2000


def prune_evidence(evidence):
    """Drop the oldest retirement and confirmation records once the lists grow too long.

    Order is the order the published list already has, never a clock. A
    retirement keeps its newest sources. Returns the same object when nothing
    needs trimming.
    """
    retirements = [
        {**row, 'sourceMessageIds': row['sourceMessageIds'][-RETIREMENT_SOURCES_MAX:]}
        if len(row['sourceMessageIds']) > RETIREMENT_SOURCES_MAX else row
        for row in evidence['retirements']]
    if len(retirements) > EVIDENCE_PRUNE_ABOVE:
        retirements = retirements[-EVIDENCE_PRUNE_TO:]
    confirmations = evidence['confirmations']
    if len(confirmations) > EVIDENCE_PRUNE_ABOVE:
        confirmations = confirmations[-EVIDENCE_PRUNE_TO:]
    if retirements == evidence['retirements'] and confirmations is evidence['confirmations']:
        return evidence
    return {'retirements': retirements, 'confirmations': list(confirmations)}
