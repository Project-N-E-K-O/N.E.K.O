"""Identify an exact synthesized line across an unreadable archive and a later handoff."""

import hashlib
import json
import re
from collections import defaultdict
from itertools import chain


_FALLBACK = re.compile(r'ref_fallback_[0-9a-f]{32}\Z')
_FULL_BATCH = re.compile(r'local-reflection-[0-9a-f]{1,8}\Z')
_RECEIPT = re.compile(r'synth:v1:[0-9a-f]{64}:[0-2]:([0-9a-f]{64})\Z')


def _digest(value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def synthesis_batch_digest(facts):
    if not all(f.get('entity') in ('master', 'neko', 'relationship') and isinstance(f.get('text'), str) for f in facts):
        return None
    return _digest([[f['id'], f['entity'], f['text']] for f in sorted(facts, key=lambda f: f['id'])])


def synthesis_origin(batch, slot, subject, text, ids):
    return f'synth:v1:{batch}:{slot}:{_digest([subject, text, sorted(ids)])}'


def _eligible(row):
    if row['kind'] != 'reflection':
        return None
    meta = row['metadata']
    receipt = meta.get('sourceSyncId', '')
    match = _RECEIPT.fullmatch(receipt) if isinstance(receipt, str) else None
    if not match or meta.get('status') != 'pending':
        return None
    ids = meta.get('sourceFactIds')
    if not ids or _digest([row['subject'], row['text'], sorted(ids)]) != match[1]:
        return None
    created = meta.get('createdAt')
    if (meta.get('updatedAt', created) != created or meta.get('synthesisBatchId') == 'invalidated'
            or any(meta.get(k) for k in ('archived', 'permanentSuppression', 'disputation', 'signalFactIds', 'signalVotes',
                                         'userConfirmCount', 'userFactReinforceCount', 'versionHistory', 'protected'))
            or any(meta.get(k) is not None for k in ('voidedAt', 'archivedAt', 'confirmedAt', 'promotedAt', 'suppressedAt'))):
        return None
    return receipt


def _meaning(row):
    """Creation-time bookkeeping varies by device. All other portable decisions must agree."""
    meta = dict(row['metadata'])
    created = meta.pop('createdAt', None)
    meta.pop('updatedAt', None)
    for field in ('disputation', 'userConfirmCount', 'userFactReinforceCount', 'subZeroDays'):
        if meta.get(field) == 0:
            meta.pop(field)
    for field in ('eventWhen', 'eventEndAt'):
        if meta.get(field) is None:
            meta.pop(field, None)
    for field, initial in (('evidenceReviewedAt', meta.get('evidenceReview') == 'supported'),
                           ('reinLastSignalAt', bool(meta.get('reinforcement')))):
        if initial and created is not None and field in meta and meta[field] <= created:
            meta.pop(field)
    if meta.get('sourceAttribution') == 'batch':
        meta.pop('sourceAttribution')
    if _FULL_BATCH.fullmatch(meta.get('synthesisBatchId', '')):
        meta.pop('synthesisBatchId')
    for field in ('eventStartAt', 'eventEndAt'):
        if field in meta and meta[field] == created:
            meta[field] = 'creation'
    for field in ('sourceFactIds', 'countedFactIds'):
        if field in meta:
            meta[field] = sorted(meta[field])
    return meta


def _referenced(documents):
    ids = set()
    for doc in documents:
        for row in doc['entries']:
            meta = row['metadata']
            ids.update(meta.get('sourceReflectionIds', ()))
            ids.update(meta.get('mergedFromIds', ()))
            ids.update(meta.get(field) for field in ('supersededById', 'absorbedInto', 'retiredOriginalId'))
            marker = meta.get('permanentSuppression', {})
            ids.update(marker.get(field) for field in ('mergedInto', 'restates'))
        for row in doc.get('cold', ()):
            ids.add(row.get('supersededById'))
    return ids


def merge_fallback_reflections(entries, local, remote, base=None):
    """Return absorbed IDs for native recovery. Never discard an ID still used by another row."""
    documents = (local, remote)
    if not any(row['kind'] == 'reflection' and _FALLBACK.fullmatch(row['id'])
               for doc in documents for row in doc['entries']):
        return {}
    groups, identities = [], []
    for doc in documents:
        by_receipt = defaultdict(list)
        present = set()
        for row in doc['entries']:
            if row['kind'] != 'reflection':
                continue
            present.add((row['subject'], row['id']))
            receipt = row['metadata'].get('sourceSyncId')
            if isinstance(receipt, str) and _RECEIPT.fullmatch(receipt):
                by_receipt[receipt].append(row)
        groups.append(by_receipt)
        identities.append(present)
    if base:
        documents += (base['document'], {'entries': base['nativeEntries']})
    cold = {(r['subject'], r['id']) for doc in documents for r in doc.get('cold', ()) if r['kind'] == 'reflection'}
    refs = _referenced(documents)
    established = defaultdict(list)
    for doc in documents[2:]:
        for row in doc['entries']:
            if row['kind'] == 'reflection':
                established[row['subject'], row['id']].append(row)
    owners = defaultdict(set)
    for doc in documents:
        for row in chain(doc['entries'], doc.get('cold', ())):
            if row['kind'] == 'reflection':
                owners[row['id']].add(row['subject'])
    fact_indexes = {}
    aliases = {}
    for receipt in groups[0].keys() & groups[1].keys():
        left, right = groups[0][receipt], groups[1][receipt]
        if len(left) != 1 or len(right) != 1:
            continue
        left, right = left[0], right[0]
        if left['id'] == right['id'] or left['subject'] != right['subject'] or left['text'] != right['text']:
            continue
        keys = [('reflection', r['subject'], r['id']) for r in (left, right)]
        if not any(_FALLBACK.fullmatch(k[2]) for k in keys):
            continue
        if keys[1][1:] in identities[0] or keys[0][1:] in identities[1]:
            continue
        if any(k[1:] in cold or len(owners[k[2]]) != 1 for k in keys):
            continue
        survivors = [k for k in keys if k in entries]
        candidates = [left, right, *(entries[k] for k in survivors)]
        if len(survivors) != 2:
            # The peer may already have published the selection. Only transfer this
            # installation's known receipt to its surviving counterpart.
            if (survivors != [keys[1]] or keys[0][1:] not in established or keys[1][1:] in established):
                continue
            candidates.extend(established[keys[0][1:]])
        meaning = _meaning(left)
        if not all(_eligible(r) == receipt and _meaning(r) == meaning for r in candidates):
            continue
        markers = {r['metadata']['synthesisBatchId'] for r in candidates if r['metadata'].get('synthesisBatchId')}
        if len(markers) > 1:
            continue
        if len(survivors) == 1:
            aliases[keys[0][1:]] = keys[1][2]
            continue
        # Prefer an already published or referenced ID. Two such IDs have independent histories.
        held = [k for k in keys if k[1:] in established or k[2] in refs or 'reflection.' + k[2] in refs]
        if len(held) > 1:
            continue
        keep = held[0] if held else min(keys, key=lambda k: (bool(_FALLBACK.fullmatch(k[2])), k[2]))
        drop = next(k for k in keys if k != keep)
        meta = entries[keep]['metadata']
        if markers and 'synthesisBatchId' not in meta:
            from memory._reflection.schema import mobile_batch_id
            marker, = markers
            sender = local if left['metadata'].get('synthesisBatchId') == marker else remote
            # A shorter list of cited facts cannot attest to a missing whole-batch marker.
            index = fact_indexes.get(id(sender))
            if index is None:
                index = defaultdict(list)
                for fact in sender['entries']:
                    if fact['kind'] == 'fact':
                        index[fact['id']].append(fact)
                for row in sender.get('cold', ()):
                    if row['kind'] == 'fact':
                        index[row['id']].append(None)
                fact_indexes[id(sender)] = index
            cited = meta['sourceFactIds']
            if any(len(index[fid]) != 1 or not index[fid][0] for fid in cited):
                continue
            sources = sorted(([fid, index[fid][0]['subject'], index[fid][0]['text']] for fid in cited), key=lambda f: f[0])
            if _digest(sources) != receipt.split(':')[2] or mobile_batch_id(cited) != marker:
                continue
            meta['synthesisBatchId'] = marker
        if any(r['metadata'].get('sourceAttribution') == 'batch' for r in candidates):
            meta['sourceAttribution'] = 'batch'
        del entries[drop]
        aliases[drop[1:]] = keep[2]
    return aliases
