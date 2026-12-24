"""Translate private learned memory, without opening original chat databases."""

from contextlib import contextmanager
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from pathlib import Path
import sys
from uuid import uuid4

from memory._reflection.schema import incomplete_synthesis_topics, matches_synthesis_feedback, matches_synthesis_vote_score, mobile_batch_id, mobile_batch_sources, mobile_synthesis_seed, recovered_synthesis_evidence, synthesis_sources
from memory import cold_store
from memory.evidence import count_fact_sources, reinforcement_change, vote_message_identity, vote_message_ids
from memory.introspection import PERMANENT_SUPPRESSION_KEY, is_permanently_suppressed
from memory.long_term_merge import COLD_MAX, coldened, complete_fact_source_time, crossing_fact_vote_settlement, empty_evidence, merge_retirement, reconcile_wording_retirements, withdrawn_signal_votes
from memory.scopes import is_legacy_private_entry
from utils.archive_layout import plan_fact_archive_shards
from utils.long_term_memory_protocol import MAX_ENTRIES, SCHEMA_VERSION, document, head, retired_wording_id, validate_permanent_suppression
from utils.recent_memory_protocol import canonical


SUBJECTS = ('master', 'neko', 'relationship')
FILES = {'persona': 'persona.json', 'facts': 'facts.json', 'archive': 'facts_archive.json', 'reflections': 'reflections.json', 'sync': 'long_term_portable.json'}
JOURNAL = '.long_term_apply.json'
# Views holding cold rows an import moves into cold storage, each as new shards
# (relative path -> rows). A cold row's text never enters a snapshot: the views
# read from disk carry only stubs of what is already cold (``coldStubs``).
COLD_VIEWS = {'factCold': 'fact', 'reflectionArchives': 'reflection', 'personaArchives': 'persona'}


class LongTermMemoryRecoveryRequired(RuntimeError):
    def __init__(self):
        super().__init__('long_term_memory_recovery_required')


class LongTermMemoryCapacityExceeded(ValueError):
    """The full snapshot cannot fit without discarding learned-memory records."""

    def __init__(self):
        super().__init__('long_term_memory_capacity_exceeded')


class LongTermEvidenceCapacityExceeded(LongTermMemoryCapacityExceeded):
    """The retirement or confirmation records alone are more than a snapshot may carry."""

    def __init__(self):
        ValueError.__init__(self, 'long_term_memory_evidence_capacity_exceeded')


# A legacy persona archive row has no unambiguous subject evidence left locally.
LongTermArchiveSubjectUnavailable = cold_store.ColdArchiveSubjectUnavailable


# Thresholds for the sync wipe / sudden-drop circuit breaker. Every count covers
# only entries the confirmed base already holds: the publisher cannot know what
# this device has not uploaded, so such entries must not dilute a loss.
# An empty snapshot over a non-empty base (with at least one unexplained
# removal) is blocked whatever the size. Partial drops need both an absolute
# floor and a high unexplained share, so normal small deletions keep working.
SYNC_WIPE_MASS_DROP_MIN_BEFORE = 5
SYNC_WIPE_MASS_DROP_MIN_REMOVED = 5
SYNC_WIPE_MASS_DROP_PERCENT = 70
SYNC_WIPE_CATEGORY_MIN_BEFORE = 5
_ACTIVE_GUARD_KINDS = ('fact', 'persona', 'reflection')
_TERMINAL_REFLECTION_STATUSES = frozenset(('archived', 'denied', 'merged', 'superseded', 'retracted'))
_TERMINAL_FACT_STATUSES = frozenset(('retracted', 'superseded'))


class LongTermMemoryWipeBlocked(ValueError):
    """A sync merge would wipe or massively drop local long-term memory without explicit clear authorization."""

    def __init__(self, summary=None):
        super().__init__('long_term_memory_wipe_blocked')
        self.summary = summary or {}


class RetirementSubjectConflict(ValueError):
    """A snapshot assigns an existing retirement identifier to another subject."""

    def __init__(self):
        super().__init__('invalid_long_term_memory')


def require_consistent_views(directory):
    path = Path(directory) / JOURNAL
    if path.exists():
        try:
            if json.loads(path.read_text(encoding='utf-8')).get('phase') == 'closed':
                return
        except (ValueError, OSError, AttributeError):
            pass
        raise LongTermMemoryRecoveryRequired()


def _view_generation(directory):
    try:
        return (Path(directory) / '.long_term_generation').read_text(encoding='utf-8')
    except FileNotFoundError:
        return None


def advance_view_generation(directory):
    """Only snapshot commit and recovery advance this durable read fence."""
    from utils.file_utils import atomic_write_text
    atomic_write_text(Path(directory) / '.long_term_generation', uuid4().hex)


@contextmanager
def consistent_view_read(path):
    """Reject reads spanning a snapshot commit or rollback, even after journal removal."""
    directory = Path(path).parent
    before = _view_generation(directory)
    require_consistent_views(directory)
    def validate():
        require_consistent_views(directory)
        if before != _view_generation(directory):
            raise LongTermMemoryRecoveryRequired()
    try:
        yield
    except Exception:
        validate()
        raise
    else:
        validate()


_FACT_ARCHIVE_SHARD_RELATIVE_RE = re.compile(
    r"^fact_archive/[0-9]{4}-[0-9]{2}-[0-9]{2}_[0-9a-f]{8}\.json$"
)


def managed_path(relative):
    return (
        relative in FILES.values()
        or relative == 'reflections_archive.json'
        or relative == 'fact_archive/.migrated_from_flat'
        or cold_store.is_managed_relative(relative)
        or bool(_FACT_ARCHIVE_SHARD_RELATIVE_RE.match(relative))
    )


def view_files(views, *, occupied=()):
    """Prepare native files; FILES['archive'] remains a legacy journal key."""
    from memory.facts._shared import _fact_scoped_identity

    files = {filename: views[key] for key, filename in FILES.items() if key != 'archive'}
    if views['archive']:
        files.update(plan_fact_archive_shards(
            views['archive'], identity_fn=_fact_scoped_identity, occupied=occupied,
        ))
    files.update({relative: rows for key in COLD_VIEWS for relative, rows in views.get(key, {}).items()})
    return files


EVIDENCE_FIELDS = {'reinforcement': 'reinforcement', 'disputation': 'disputation', 'importance': 'importance',
    'user_fact_reinforce_count': 'userFactReinforceCount', 'protected': 'protected',
    'rein_last_signal_at': 'reinLastSignalAt', 'disp_last_signal_at': 'dispLastSignalAt'}


ARCHIVE_PROGRESS_FIELDS = {'sub_zero_days': 'subZeroDays', 'sub_zero_last_increment_date': 'subZeroLastIncrementDate'}


# arbitration_reason an import gives a listed row it moves into cold storage; the
# row's own reason (who archived it on its device) does not travel.
IMPORTED_ARCHIVE_REASON = 'dedup_arbitration'


def timestamp(value):
    if type(value) in (int, float):
        return int(value)
    if isinstance(value, str) and value:
        parsed = datetime.fromisoformat(value)
        try:
            seconds = parsed.timestamp()
        except OSError:
            if sys.platform != 'win32' or parsed.tzinfo is not None:
                raise
            from win32timezone import TimeZoneInfo

            # Use the OS local timezone and datetime arithmetic, bypassing
            # Windows CRT limits without interpreting local dates as UTC.
            seconds = parsed.replace(tzinfo=TimeZoneInfo.local()).timestamp()
        return int(seconds * 1000)
    return 0


def iso(value):
    if value is None:
        return None
    try:
        instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=value)
        try:
            local = instant.astimezone()
        except OSError:
            if sys.platform != 'win32':
                raise
            from win32timezone import TimeZoneInfo
            local = instant.astimezone(TimeZoneInfo.local())
        return local.replace(tzinfo=None).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _fact_clock(fact, native, portable):
    value = fact.get(native)
    if value is None:
        return None
    meta = fact.get('_sync_metadata') or {}
    # Both event fields set one native clock; the importer applies eventAt last.
    keys = ('eventAt', 'eventStartAt') if native == 'event_start_at' else (portable,)
    for key in keys:
        saved = meta.get(key)
        if saved is not None and iso(saved) == value:
            return saved
    return timestamp(value)


def merge_fact_source_evidence(previous, incoming, *, sync_metadata=None):
    """Keep complete local proof; a bounded snapshot is not an evidence deletion."""
    old_ids = previous.get('source_message_ids', [])
    new_ids = incoming.get('source_message_ids', [])
    times = []
    for fact in (previous if old_ids else {}, incoming):
        value = fact.get('source_created_at')
        try:
            times.append(_fact_clock(fact, 'source_created_at', 'sourceCreatedAt') if type(value) in (int, float)
                         or isinstance(value, str) and value.strip() else None)
        except (ValueError, OverflowError, OSError):
            times.append(None)
    old_time, new_time = times
    ids = list(dict.fromkeys([*old_ids, *new_ids]))
    latest = complete_fact_source_time(ids, old_ids, old_time, new_ids, new_time,
                                       old_time if old_time is not None else new_time)
    if sync_metadata is not None:
        if latest is None:
            sync_metadata.pop('sourceCreatedAt', None)
        else:
            sync_metadata['sourceCreatedAt'] = latest
    return {'source_message_ids': ids, **({'source_created_at': iso(latest)} if latest is not None else {})}


def private(entry):
    return not isinstance(entry, dict) or is_legacy_private_entry(entry)


def _entry_id(subject, native):
    return native.get('id') or 'legacy_' + hashlib.sha256(f'{subject}:{native.get("text")}'.encode()).hexdigest()[:24]


def read_views(directory, *, recovering=False, repair_archive=None):
    if not recovering:
        require_consistent_views(directory)
    from memory.archive_shards import read_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity

    result = {}
    for key, filename in FILES.items():
        if key == 'archive':
            try:
                value = read_fact_archive_sync(
                    str(directory),
                    strict=True,
                    identity_fn=_fact_scoped_identity,
                )
            except RuntimeError as error:
                raise ValueError('invalid_long_term_memory') from error
            result[key] = value
            continue
        path = Path(directory) / filename
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            value = {} if key in ('persona', 'sync') else []
        if key == 'sync' and value == []: value = {}
        if not isinstance(value, dict if key in ('persona', 'sync') else list):
            raise ValueError('invalid_long_term_memory')
        result[key] = value
    try:
        result['coldStubs'] = cold_store.sync_stubs(directory, repair=repair_archive)
        # Names only, so a new shard an import writes never lands on an existing file.
        result['coldShardNames'] = cold_store.shard_relatives(directory)
    except cold_store.ColdStoreUnreadable as error:
        raise ValueError('invalid_long_term_archive') from error
    for key in COLD_VIEWS:
        result[key] = {}
    return result


_shared_cold_cache = {}


def shared_cold_facts(directory):
    """The fact items of the shared ``cold`` list this device last merged, by (subject, id).

    Read from the local sync state and cached on its size and mtime. Empty
    when the character is not synced or the state cannot be read.
    """
    path = Path(directory) / FILES['sync']
    try:
        stat = path.stat()
    except OSError:
        return {}
    stamp = (stat.st_size, stat.st_mtime_ns)
    cached = _shared_cold_cache.get(str(path))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    items = state.get('cold') if isinstance(state, dict) else None
    result = {(item.get('subject'), item.get('id')): item for item in items or []
              if isinstance(item, dict) and item.get('kind') == 'fact'}
    _shared_cold_cache[str(path)] = (stamp, result)
    return result


def _cold_key(kind, subject, row):
    return kind, subject, row.get('id') or row.get('legacy_id') or _entry_id(subject, row)


def _portable_id(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200 and value == value.strip()


def _cold_listing(kind, row):
    """The cold-list item for a cold row (a stub or a whole demoted row), or None when it is not shared."""
    subject = row.get('entity_key' if kind == 'persona' else 'entity')
    if not private(row) or subject not in SUBJECTS or (kind == 'persona' and row.get('source') == 'character_card'):
        return None
    key = _cold_key(kind, subject, row)
    if not _portable_id(key[2]):
        return None

    def instant(*fields):
        for field in fields:
            try:
                value = timestamp(row.get(field))
            except (TypeError, ValueError, OverflowError, OSError):
                continue
            if value and iso(value) is not None:
                return value
        return 0
    if kind == 'fact':
        if not row.get('arbitration_archived_at'):
            return None
        item = {'kind': kind, 'subject': subject, 'id': key[2],
                'status': 'superseded' if row.get('superseded_by') else 'retracted',
                'archivedAt': instant('arbitration_archived_at', 'updated_at', 'created_at')}
        if row.get('superseded_by') and _portable_id(str(row['superseded_by'])):
            item['supersededById'] = str(row['superseded_by'])
        return item
    return {'kind': kind, 'subject': subject, 'id': key[2], 'status': 'archived',
            'archivedAt': instant('archived_at', 'updated_at', 'created_at')}


def local_cold_items(views):
    """Cold-list items for every cold row this device holds, including demoted rows not yet moved."""
    stubs = views.get('coldStubs') or {}
    items = [_cold_listing(kind, row) for kind in ('fact', 'reflection', 'persona') for row in stubs.get(kind, [])]
    from memory.facts import _is_cold_row
    items += [_cold_listing('fact', row) for row in views.get('archive', []) if isinstance(row, dict) and _is_cold_row(row)]
    return [item for item in items if item is not None]


def _stored_cold_keys(views):
    """Keys of the rows already in cold shards here (not the demoted rows still waiting in the archive)."""
    stubs = views.get('coldStubs') or {}
    items = (_cold_listing(kind, row) for kind in ('fact', 'reflection', 'persona') for row in stubs.get(kind, []))
    return {(item['kind'], item['subject'], item['id']) for item in items if item is not None}


def _cold_list(views, state):
    """The ``cold`` list to publish: the shared list, then what went cold here since."""
    def key(item):
        return item['kind'], item['subject'], item['id']
    listed = [deepcopy(item) for item in state.get('cold') or []]
    known = {key(item) for item in listed} | {tuple(item) for item in state.get('coldPruned') or []}
    for item in local_cold_items(views):
        if key(item) not in known:
            known.add(key(item))
            listed.append(item)
    return listed[-COLD_MAX:]


def _project_fact_chats(native, metadata, source_evidence):
    sources = list(dict.fromkeys(native.get('source_message_ids') or []))
    if sources:
        metadata['sourceMessageIds'] = sources
    if len(sources) > 200:
        role = 'ai' if native.get('source') == 'ai_disclosure' else 'human'
        def source_time(key):
            original = (source_evidence or {}).get(key)
            return original[1] if original and original[0] == role and type(original[1]) in (int, float) else None
        def rank(key):
            at = source_time(key)
            return at if at is not None else float('-inf')
        # Equivalent spellings share one slot; keep the one with the best original evidence.
        distinct = {}
        for source in sources:
            identity = vote_message_identity(source)
            if identity not in distinct or rank(source) > rank(distinct[identity]):
                distinct[identity] = source
        selected = sorted(distinct.values(), key=rank)[-200:]
        metadata['sourceMessageIds'] = selected
        times = [source_time(key) for key in selected]
        if all(value is not None for value in times): metadata['sourceCreatedAt'] = max(times)
        elif len(distinct) > len(selected): metadata.pop('sourceCreatedAt', None)


def _scoped_vote_key(binding_key, target, vote):
    return hashlib.sha256(canonical([binding_key, target['kind'], target['subject'], target['id'], target['text'],
                                     vote['subject'], vote['factId']])).hexdigest()


def _filter_scoped_vote_sources(views, rows, visible, grants, *, binding_key=None, published=None, base=None, verified_peer=False, withdrawals=None):
    scoped = {}
    for group in (views['facts'], views['archive'], (views.get('coldStubs') or {}).get('fact', [])):
        for fact in group:
            if not isinstance(fact, dict) or private(fact):
                continue
            key = 'fact', fact.get('entity'), fact.get('id')
            if key not in visible:
                scoped.setdefault(key, set()).update(vote_message_ids([*(fact.get('source_message_ids') or ()),
                    *((fact.get('_sync_metadata') or {}).get('sourceMessageIds') or ())]))
    if not scoped:
        return {}

    def sources(packet):
        return {_scoped_vote_key(binding_key, target, vote): vote['sourceMessageIds']
                for target in (packet or {}).get('entries', ()) for vote in target['metadata'].get('signalVotes', ())
                if ('fact', vote['subject'], vote['factId']) in scoped}

    # An unacknowledged native vote on this target can also identify a private original.
    private_votes = {(kind, subject, rid, row.get('text'), vote.get('subject') or subject, vote['id']):
                     vote_message_ids(vote.get('sourceMessageIds', ()))
                     for (kind, subject, rid), row in _vote_targets(views)
                     for vote in row['_local_fact_votes'].values() if vote.get('id')}
    previous, peer = sources(base), sources(published)
    legacy = {(row['kind'], row['subject'], row['id'], row['text']): set(row['metadata'].get('signalFactIds', ()))
              for row in (published or {}).get('entries', ()) if 'signalVotes' not in row['metadata']}
    retained = {}
    for target in rows:
        meta = target['metadata']
        if 'signalVotes' not in meta:
            continue
        filtered = []
        for vote in meta['signalVotes']:
            key = 'fact', vote['subject'], vote['factId']
            if key not in scoped:
                filtered.append(vote)
                continue
            token = _scoped_vote_key(binding_key, target, vote)
            prior_grant = grants.get(token, ())
            allowed = vote_message_ids(prior_grant)
            # A legacy peer retaining the bare fact can preserve a previously verified public spelling.
            legacy_ids = legacy.get((target['kind'], target['subject'], target['id'], target['text']), ())
            own = scoped[key] | private_votes.get((target['kind'], target['subject'], target['id'], target['text'],
                                                   vote['subject'], vote['factId']), set())
            spellings = peer.get(token, ())
            if published is None or vote['factId'] in legacy_ids:
                spellings = prior_grant or (previous.get(token, ()) if own else ())
            public_sources = vote_message_ids(spellings)
            if not prior_grant and verified_peer and not own.isdisjoint(public_sources):
                allowed.update(public_sources)
            before = vote_message_ids(previous.get(token, ()))
            current = vote_message_ids(vote['sourceMessageIds'])
            # A new independent chat must be attested by the peer after this target withdrew its scoped originals.
            if before and (allowed or before - current):
                allowed.update(vote_message_ids(spellings) - before)
            allowed = (allowed & current) - own
            kept = [mid for mid in spellings if not allowed.isdisjoint(vote_message_ids([mid]))]
            if kept:
                filtered.append({**vote, 'sourceMessageIds': kept})
                retained[token] = kept
        if withdrawals is not None and filtered != meta['signalVotes']:
            withdrawals[target['kind'], target['subject'], target['id'], target['text']] = (meta['signalVotes'], filtered)
        meta['signalVotes'] = filtered
    return retained


def export_document(views, completed_at, *, source_evidence=None, projected_seeds=None, base_document=None, binding_key=None):
    if any(isinstance(row, dict) and private(row) and row.get('entity') in SUBJECTS
           and row.get('_near_dup_pending') for row in views.get('facts', [])):
        raise ValueError('long_term_memory_arbitration_pending')
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    rows = {}
    state = views.get('sync') or {}
    published_wordings = {
        (r['kind'], r['subject'], r['id'], r['text']): r['metadata']
        for r in (base_document or {}).get('entries', ()) if 'retiredOriginalId' in r['metadata']
    } if base_document and base_document.get('lineage', 0) == state.get('lineage', 0) else {}
    cold = _cold_list(views, state)
    # Never an entry: anything listed, anything cold here (a list trim does not
    # make it shareable again), and anything trimmed while still cold here.
    cold_keys = ({(item['kind'], item['subject'], item['id']) for item in cold}
                 | {(item['kind'], item['subject'], item['id']) for item in local_cold_items(views)}
                 | {tuple(item) for item in state.get('coldPruned') or []})

    def add(kind, subject, value, *, archived=False):
        if not private(value) or subject not in SUBJECTS:
            return
        native = value if isinstance(value, dict) else {'text': str(value)}
        text = native.get('text')
        if not isinstance(text, str) or not text.strip():
            return
        if kind == 'reflection' and any(fid in waiting_fact_ids for _, fid, _ in synthesis_sources(native)):
            # A peer may take over before local recovery runs. Project the same seed and evidence counts.
            patch = recovered_synthesis_evidence(native, private_facts, projected_seeds=projected_seeds)
            native = {**native, **patch}
        key = _entry_id(subject, native)
        metadata = {**deepcopy(native.get('_sync_metadata') or {}), 'sourceSyncId': native.get('source_sync_id') or f'desktop:{key}'[:200],
                    'createdAt': timestamp(native.get('created_at')), 'updatedAt': timestamp(native.get('updated_at') or native.get('created_at'))}
        if kind == 'fact':
            # The native row owns its proof: a copy kept from an earlier import
            # must not republish citations this device has since dropped.
            metadata.pop('sourceCreatedAt', None)
            metadata.pop('sourceMessageIds', None)
            if native.get(SYNTHESIS_CARRIED_KEY) and not native.get('absorbed'):
                metadata['synthesisBatchId'] = _member_stamp(native[SYNTHESIS_CARRIED_KEY],
                    {'subject': subject, 'id': key, 'text': text}, kind='carry')
            elif str(metadata.get('synthesisBatchId', '')).startswith('carry:'):
                metadata.pop('synthesisBatchId', None)
        for original, portable in EVIDENCE_FIELDS.items():
            if native.get(original) is not None:
                metadata[portable] = timestamp(native[original]) if portable.endswith('At') else native[original]
        for original, portable in [('source_message_ids', 'sourceMessageIds'), ('source_fact_ids', 'sourceFactIds')]:
            if native.get(original):
                metadata[portable] = list(native[original])
        if kind == 'persona':
            if native.get('source') == 'character_card':
                return
            if type(native.get('user_pinned')) is bool:
                metadata['userPinned'] = native['user_pinned']
            sources = list(native.get('merged_from_ids') or [])
            if native.get('source') == 'reflection' and native.get('source_id'):
                sources.append(native['source_id'])
            if sources:
                metadata['sourceReflectionIds'] = list(dict.fromkeys(sources))
        for original, portable in [('event_start_at', 'eventStartAt'), ('event_end_at', 'eventEndAt'),
                                  ('source_created_at', 'sourceCreatedAt'), ('archived_at', 'archivedAt'),
                                  ('voided_at', 'voidedAt'), ('confirmed_at', 'confirmedAt')]:
            if native.get(original) is not None:
                metadata[portable] = (_fact_clock(native, original, portable) if kind == 'fact' and portable in ('sourceCreatedAt', 'eventStartAt')
                                      else timestamp(native[original]))
        for original, portable in [('event_when_raw', 'eventWhen'), ('status', 'status'), ('relation_type', 'relationType'),
                                  ('temporal_scope', 'temporalScope')]:
            if native.get(original) is not None: metadata[portable] = deepcopy(native[original])
        if kind != 'persona' and _schema_current(native):
            # An explicit null tells the receiver this row was already examined for
            # event time, so it does not ask a model to examine it again.
            metadata.setdefault('temporalScope' if kind == 'reflection' else 'eventWhen', None)
        if native.get('version_history') is not None:
            history = []
            for item in native['version_history'][-5:]:
                reason = item.get('reason', 'refine_modify')
                known = reason in ('correction', 'refine_merge', 'refine_split', 'refine_modify', 'refine_discard')
                history.append({'text': item['text'], 'replacedAt': timestamp(item.get('replaced_at', item.get('replacedAt'))),
                                'reason': reason if known else 'refine_modify',
                                **({'detail': item['detail']} if 'detail' in item else
                                   {'detail': reason[:300]} if not known else {})})
            metadata['versionHistory'] = history
        if archived:
            metadata['archived'] = True
        if kind == 'fact':
            _project_fact_chats(native, metadata, source_evidence)
            metadata['source'] = (
                native['source']
                if native.get('source') in ('user_observation', 'ai_disclosure', 'chat')
                else 'user_observation'
            )
            # Rows written before the marker existed were never queued for judging.
            metadata.update(importance=native.get('importance', 5), absorbed=bool(native.get('absorbed')), archived=archived,
                            signalJudged=bool(native.get('signal_processed', True)))
            if native.get('arbitration_archived_at'):
                metadata.update(status='superseded' if native.get('superseded_by') else 'retracted',
                                archivedAt=timestamp(native['arbitration_archived_at']))
                if native.get('superseded_by'):
                    metadata['supersededById'] = str(native['superseded_by'])
            elif native.get('arbitration_restored_at'):
                for field in ('status', 'archivedAt', 'supersededById', 'arbitrationAction'):
                    metadata.pop(field, None)
            if archived and native.get('weak_archived_at'):
                # Carry weak-clue archival using existing v2/v3 protocol fields so
                # synced devices restore weak_archived_at and allow restatements.
                metadata['archivedAt'] = timestamp(native['weak_archived_at'])
                metadata['archiveReason'] = 'age'
            elif not archived:
                metadata.pop('archiveReason', None)
            if native.get('event_start_at') and ('eventAt' in metadata or not native.get('_sync_metadata')):
                metadata['eventAt'] = _fact_clock(native, 'event_start_at', 'eventAt')
            else:
                metadata.pop('eventAt', None)
        if kind == 'reflection':
            if native.get('status') not in ('pending', 'confirmed', 'promoted', 'promote_blocked', 'merged', 'denied', 'archived', 'superseded', 'retracted'):
                return
            proof = native.get('_synthesis_sources') or native.get('_mobile_batch_sources')
            if (subject, key) in incomplete_topics and not proof and not str(metadata.get('synthesisBatchId', '')).startswith('partial:v2:'):
                # A pre-proof desktop primary can otherwise be mistaken for a full receipt on the receiver.
                metadata['synthesisBatchId'] = 'invalidated'
            if metadata.get('synthesisBatchId') == 'invalidated':
                proof = None
            cited = set(native.get('source_fact_ids') or [])
            partial = (subject, key) in incomplete_topics or (
                '_synthesis_sources' in native and native.get('_synthesis_coverage') != [])
            used = native.get('_synthesis_used_ids')
            if (proof and used is not None and not partial and not native.get('voided_at')
                    and not is_permanently_suppressed(native) and native['status'] in ('pending', 'confirmed', 'promoted')):
                # Project the same accounting if sync wins the race with the local fact save.
                batch = native['synthesis_batch_id']
                if all((fact := rows.get(('fact', owner, fid))) and hashlib.sha256(fact['text'].encode()).hexdigest() == digest
                       for owner, fid, digest in proof):
                    for owner, fid, _ in proof:
                        fact = rows['fact', owner, fid]
                        if fact['metadata'].get('absorbed'):
                            continue
                        prior = private_facts.get(fid, {}).get(SYNTHESIS_CARRIED_KEY)
                        if fid not in used and not prior:
                            fact['metadata']['synthesisBatchId'] = _member_stamp(batch, fact, kind='carry')
                        elif fid in used and prior and prior != batch:
                            fact['metadata']['absorbed'] = True
                            fact['metadata'].pop('synthesisBatchId', None)
                partial = True
            # A revoked sibling's sources no longer attest to this surviving impression.
            required = [source for source in proof if source[1] in cited] if proof and partial else proof
            if proof and (not required or any((fact := rows.get(('fact', owner, fid))) is None
                          or hashlib.sha256(fact['text'].encode()).hexdigest() != digest
                          for owner, fid, digest in required)):
                # A desktop primary's ID is a legacy receipt even without an explicit marker.
                if key.startswith('ref_') or key == mobile_batch_id([fid for _, fid, _ in proof]):
                    metadata['synthesisBatchId'] = 'invalidated'
                else:
                    metadata.pop('synthesisBatchId', None)
            elif (not proof and str(metadata.get('synthesisBatchId', '')).startswith('local-reflection-')
                  and waiting_fact_ids.intersection(native.get('source_fact_ids') or [])):
                # A pre-upgrade local row has no record of the wording at handoff.
                metadata.pop('synthesisBatchId', None)
            elif proof and any(fid in waiting_fact_ids for _, fid, _ in proof):
                if native.get('voided_at') or is_permanently_suppressed(native) or native['status'] not in ('pending', 'confirmed', 'promoted'):
                    metadata['synthesisBatchId'] = 'invalidated'
                elif partial and cited != {fid for _, fid, _ in proof}:
                    # Later supports may extend the citations. Only original sources belong in the receipt.
                    members = [rows['fact', owner, fid] for owner, fid, _ in required]
                    later = cited.difference(fid for _, fid, _ in required)
                    metadata['synthesisBatchId'] = (_portable_partial_receipt(members)
                                                    if members and later.issubset(metadata.get('signalFactIds', []))
                                                    else 'invalidated')
                else:
                    marker = mobile_batch_id([fid for _, fid, _ in proof])
                    metadata['synthesisBatchId'] = marker
                    # A new receiver can reprice a native desktop's verified initial score after a source upgrade.
                    seed = native.get('_synthesis_seed')
                    if ('_synthesis_sources' in native and seed and set(seed['ids']) == cited
                            and seed['points'] == native.get('reinforcement')):
                        metadata['sourceAttribution'] = 'batch'
                    for owner, fid, _ in proof:
                        source = rows['fact', owner, fid]
                        source['metadata']['synthesisBatchId'] = _member_stamp(marker, source)
            metadata['sourceFactIds'] = list(native.get('source_fact_ids') or [])
            metadata['evidenceReview'] = native.get('_sync_metadata', {}).get('evidenceReview', 'supported')
            if native.get('confirmed_at'):
                metadata['evidenceReviewedAt'] = timestamp(native['confirmed_at'])
            if native.get('promoted_at'):
                metadata['promotedAt'] = timestamp(native['promoted_at'])
        if kind in ('persona', 'reflection'):
            for field, portable in ARCHIVE_PROGRESS_FIELDS.items():
                value = native.get(field)
                # An explicit zero resets the receiving device's count. A missing field preserves it.
                if value is not None and (field == 'sub_zero_days' or value or portable in metadata):
                    metadata[portable] = value
                elif field in native:
                    metadata.pop(portable, None)
            # What a receiver needs to keep the "backed by the user" gate: explicit
            # confirmations, which facts were counted, and the counts themselves for
            # when those facts are not in the snapshot.
            confirms = native.get('user_confirm_count')
            if type(confirms) is int and confirms >= 0:
                metadata['userConfirmCount'] = confirms
            counted = native.get('counted_fact_ids')
            if isinstance(counted, list):
                metadata['countedFactIds'] = [fid for fid in dict.fromkeys(counted) if isinstance(fid, str) and fid.strip()][:200]
            counts = native.get('fact_source_counts')
            if isinstance(counts, dict) and all(type(counts.get(key)) is int and counts[key] >= 0 for key in ('user', 'ai')):
                metadata['factSourceCounts'] = {'user': counts['user'], 'ai': counts['ai']}
        original_id = metadata.pop('retiredOriginalId', None)
        metadata.pop('permanentSuppression', None)
        if kind in ('persona', 'reflection') and is_permanently_suppressed(native):
            # Retired by introspection on this device: peers drop it instead
            # of injecting it, and this device keeps its own row (see import).
            metadata['status'] = 'superseded'
            marker = native[PERMANENT_SUPPRESSION_KEY]
            if isinstance(marker, dict) and (type(marker.get('at')) is int or isinstance(marker.get('at'), str) and marker['at']):
                try:
                    proof = {key: marker[key] for key in ('reason', 'issue', 'restates') if key in marker}
                    previous = (native.get('_sync_metadata') or {}).get('permanentSuppression')
                    if isinstance(previous, dict) and type(previous.get('at')) is int and iso(previous['at']) == marker['at']:
                        proof['at'] = previous['at']
                    else:
                        proof['at'] = timestamp(marker['at'])
                    if 'merged_into' in marker:
                        proof['mergedInto'] = marker['merged_into']
                    validate_permanent_suppression(proof)
                except (ValueError, TypeError, OSError, OverflowError):
                    pass  # Older local flags can lack a portable date or reason.
                else:
                    metadata['permanentSuppression'] = proof
                    if isinstance(original_id, str) and key == retired_wording_id(kind, subject, original_id, text):
                        metadata['retiredOriginalId'] = original_id
            if isinstance(marker, dict) and marker.get('merged_into'):
                metadata['supersededById'] = str(marker['merged_into'])[:200]
        if 'retiredOriginalId' not in metadata and key.startswith('retired:'):
            # An intact receipt for these exact words can survive local marker damage.
            # A deleted, rewritten or scoped row cannot inherit its published wording.
            confirmed = published_wordings.get((kind, subject, key, text))
            if confirmed:
                metadata = deepcopy(confirmed)
            elif original_id is not None:
                return
        if 'retiredOriginalId' in metadata:
            metadata = {field: metadata[field] for field in ('status', 'permanentSuppression', 'retiredOriginalId')}
        identity = (kind, subject, key)
        if identity in cold_keys or (kind == 'fact' and _is_cold_row(native)):
            # A cold row travels as its cold-list item only, whatever copy is left elsewhere.
            return
        if identity not in rows or not archived:
            rows[identity] = {'kind': kind, 'subject': subject, 'id': key, 'text': text, 'metadata': metadata}

    from memory.facts import _is_cold_row
    for subject in SUBJECTS:
        section = views['persona'].get(subject) or {}
        for value in section.get('facts', []):
            add('persona', subject, value)
    for field, archived in [('archive', True), ('facts', False)]:
        for value in views[field]:
            if isinstance(value, dict):
                add('fact', value.get('entity'), value, archived=archived)
    waiting_fact_ids = {fid for (kind, _, fid), row in rows.items() if kind == 'fact'
                        and not row['metadata'].get('absorbed') and not row['metadata'].get('archived')}
    private_facts = {row['id']: row for row in views['facts'] if isinstance(row, dict) and row.get('id') and private(row)}
    private_reflections = [row for row in views['reflections'] if isinstance(row, dict) and private(row)]
    incomplete_topics = incomplete_synthesis_topics(private_reflections)
    for value in private_reflections:
        add('reflection', value.get('entity'), value)
    for entry in state.get('dormantEntries', []):
        if (entry['kind'], entry['subject'], entry['id']) not in cold_keys:
            rows.setdefault((entry['kind'], entry['subject'], entry['id']), deepcopy(entry))
    from memory.evidence import legacy_single_chat_votes
    legacy = legacy_single_chat_votes(
        ((f['id'], f.get('entity'), f.get('_sync_metadata') or {})
         for group in ('archive', 'facts') for f in views[group] if isinstance(f, dict) and f.get('id') and private(f)),
        (fid for kind, _, fid in cold_keys if kind == 'fact'))
    for row in rows.values():
        meta = row['metadata']
        if row['kind'] != 'fact' and 'signalVotes' not in meta:
            proofs = [legacy[fid] for fid in dict.fromkeys(meta.get('signalFactIds', ())) if fid in legacy]
            if proofs:
                meta['signalVotes'] = proofs
    # The portable target records which facts it processed, including disputes with no support citation.
    for key, target in _vote_targets(views):
        if key not in rows:
            continue
        meta = rows[key]['metadata']
        from memory.long_term_merge import _bounded_chat_sources, merge_signal_votes
        judged, proofs = [], []
        for vote in target['_local_fact_votes'].values():
            fact = rows.get(('fact', vote.get('subject') or key[1], vote['id']))
            if fact and fact['metadata'].get('source') != 'ai_disclosure':
                judged.append(vote['id'])
                # Older native journals can attest the vote without identifying its original chat.
                sources = list(dict.fromkeys(vote.get('sourceMessageIds', ())))
                proofs.append({'subject': fact['subject'], 'factId': vote['id'],
                               'sourceMessageIds': _bounded_chat_sources(sources)})
        if proofs:
            meta['signalVotes'] = merge_signal_votes(proofs, meta.get('signalVotes', []))
        if judged:
            meta['signalFactIds'] = list(dict.fromkeys([*meta.get('signalFactIds', []), *judged]))[-1000:]
    old_partials = _upgraded_partial_receipts(rows.values(), views['facts'])
    for (subject, rid, _text, _old), marker in old_partials.items():
        rows['reflection', subject, rid]['metadata']['synthesisBatchId'] = marker
    binding_base = base_document if base_document and base_document.get('lineage', 0) == state.get('lineage', 0) else {}
    _filter_scoped_vote_sources(views, rows.values(), rows.keys() | cold_keys, state.get('scopedVoteSources', {}),
                                binding_key=binding_key, published=binding_base,
                                verified_peer=binding_key is None or binding_key == state.get('scopedVoteBinding'))
    if len(rows) > MAX_ENTRIES:
        raise LongTermMemoryCapacityExceeded()
    progress = state.get('progress') or {}
    exported = {'schemaVersion': SCHEMA_VERSION, 'completedAt': completed_at, 'entries': [rows[key] for key in sorted(rows)],
                'evidence': deepcopy(state.get('evidence') or empty_evidence()),
                'progress': {name: list(progress.get(name) or []) for name in ('a', 'b')}}
    for field in ('organizer', 'maintenance', 'lineage'):
        if state.get(field):
            exported[field] = deepcopy(state[field])
    if cold:
        exported['cold'] = cold
    return document(exported)


def _schema_current(native):
    from config import MEMORY_SCHEMA_VERSION_CURRENT
    return (native.get('schema_version') or 1) >= MEMORY_SCHEMA_VERSION_CURRENT


def _private_active_entries(views, *, reflection_aliases=None):
    """Map active private learned entry keys ``(kind, subject, id)`` of native views to their text."""
    from memory.facts import _is_cold_row

    entries = {}
    persona = views.get('persona') if isinstance(views, dict) else None
    if isinstance(persona, dict):
        for subject in SUBJECTS:
            section = persona.get(subject)
            if not isinstance(section, dict):
                continue
            for row in section.get('facts') or ():
                if not private(row):
                    continue
                native = row if isinstance(row, dict) else {'text': str(row)}
                if native.get('source') == 'character_card' or is_permanently_suppressed(native):
                    continue
                text = native.get('text')
                if not isinstance(text, str) or not text.strip():
                    continue
                eid = _entry_id(subject, native)
                if eid.startswith('retired:'):
                    continue
                entries['persona', subject, eid] = text

    # An interrupted archive commit can leave one fact in both files; as in the
    # export, the active copy is read last and wins.
    for field in ('archive', 'facts'):
        for row in (views.get(field) or ()) if isinstance(views, dict) else ():
            if not isinstance(row, dict) or not private(row):
                continue
            subject = row.get('entity')
            if subject not in SUBJECTS or _is_cold_row(row):
                continue
            if row.get('status') in _TERMINAL_FACT_STATUSES:
                continue
            text = row.get('text')
            if not isinstance(text, str) or not text.strip():
                continue
            entries['fact', subject, _entry_id(subject, row)] = text

    for row in (views.get('reflections') or ()) if isinstance(views, dict) else ():
        if not isinstance(row, dict) or not private(row):
            continue
        subject = row.get('entity')
        if subject not in SUBJECTS or is_permanently_suppressed(row):
            continue
        if row.get('status') in _TERMINAL_REFLECTION_STATUSES:
            continue
        text = row.get('text')
        if not isinstance(text, str) or not text.strip():
            continue
        eid = _entry_id(subject, row)
        if eid.startswith('retired:'):
            continue
        if reflection_aliases and (subject, eid) in reflection_aliases:
            eid = reflection_aliases[(subject, eid)]
        entries['reflection', subject, eid] = text

    return entries


def _permanently_suppressed_keys(views):
    """Collect private persona/reflection keys that remain on disk as permanently suppressed."""
    keys = set()
    persona = views.get('persona') if isinstance(views, dict) else None
    if isinstance(persona, dict):
        for subject in SUBJECTS:
            section = persona.get(subject)
            if not isinstance(section, dict):
                continue
            for row in section.get('facts') or ():
                if not isinstance(row, dict) or not private(row) or row.get('source') == 'character_card':
                    continue
                if is_permanently_suppressed(row):
                    keys.add(('persona', subject, _entry_id(subject, row)))
    for row in (views.get('reflections') or ()) if isinstance(views, dict) else ():
        if not isinstance(row, dict) or not private(row):
            continue
        subject = row.get('entity')
        if subject in SUBJECTS and is_permanently_suppressed(row):
            keys.add(('reflection', subject, _entry_id(subject, row)))
    return keys


def _retained_inactive_texts(views):
    """``(key, text)`` of private rows an import keeps outside the active views, on disk."""
    texts = {((row['kind'], row['subject'], row['id']), row.get('text'))
             for row in ((views.get('sync') or {}).get('dormantEntries') or ())
             if isinstance(row, dict) and {'kind', 'subject', 'id'} <= row.keys()}
    persona = views.get('persona') if isinstance(views.get('persona'), dict) else {}
    rows = [('persona', subject, row) for subject in SUBJECTS
            for row in (persona.get(subject) or {}).get('facts') or ()
            if isinstance(row, dict) and is_permanently_suppressed(row)]
    rows += [('reflection', row.get('entity'), row) for row in views.get('reflections') or ()
             if isinstance(row, dict) and is_permanently_suppressed(row)]
    # Shards this import adds; what was cold before is known only by its stub.
    for view, kind in COLD_VIEWS.items():
        for shard in (views.get(view) or {}).values():
            rows += [(kind, row.get('entity_key' if kind == 'persona' else 'entity'), row)
                     for row in shard if isinstance(row, dict)]
    texts.update(((kind, subject, _entry_id(subject, row)), row.get('text')) for kind, subject, row in rows)
    return texts


def _count_by_kind(keys):
    counts = {kind: 0 for kind in _ACTIVE_GUARD_KINDS}
    for kind, _subject, _eid in keys:
        if kind in counts:
            counts[kind] += 1
    return counts


def summarize_sync_removals(
    existing,
    views,
    *,
    merged=None,
    remote_document=None,
    base_document=None,
    reflection_aliases=None,
):
    """Summarize which local active private learned entries a sync merge would remove.

    Separates explained transitions (moved to cold storage, permanently
    suppressed on disk, moved to dormant terminal history, or backed by
    explicit fact retirement evidence) from silent omissions. ``lost`` are the
    removed entries whose text is kept nowhere else on this device. The
    ``baseline_*`` counts cover only entries of ``base_document``; without a
    base both sides share, they cover every local entry. ``lost_entries``
    carries private memory text and must never be logged.
    """
    before = _private_active_entries(existing, reflection_aliases=reflection_aliases)
    before_keys = set(before)
    after_keys = set(_private_active_entries(views))
    removed_keys = before_keys - after_keys
    baseline_keys = before_keys
    if base_document is not None and (
            remote_document is None or base_document.get('lineage', 0) == remote_document.get('lineage', 0)):
        aliases = reflection_aliases or {}
        baseline_keys = before_keys & {
            (row['kind'], row['subject'], aliases.get((row['subject'], row['id']), row['id'])
             if row['kind'] == 'reflection' else row['id'])
            for row in base_document['entries']
        }

    cold_listed_keys = {
        (item['kind'], item['subject'], item['id'])
        for source in ((merged or {}).get('cold') or (), ((views.get('sync') or {}).get('cold') or ()))
        for item in source
        if isinstance(item, dict) and {'kind', 'subject', 'id'} <= item.keys()
    }
    cold_moved_keys = removed_keys & cold_listed_keys
    remaining = removed_keys - cold_moved_keys

    suppressed_keys = remaining & _permanently_suppressed_keys(views)
    remaining -= suppressed_keys

    dormant_after_keys = {
        (row['kind'], row['subject'], row['id'])
        for row in ((views.get('sync') or {}).get('dormantEntries') or ())
        if isinstance(row, dict) and {'kind', 'subject', 'id'} <= row.keys()
    }
    dormant_keys = remaining & dormant_after_keys
    remaining -= dormant_keys

    evidence_doc = remote_document if remote_document is not None else merged
    retirements = ((evidence_doc or {}).get('evidence') or {}).get('retirements') or ()
    remote_retirements = {
        (row['subject'], row['id'])
        for row in retirements
        if isinstance(row, dict) and 'subject' in row and 'id' in row
    }
    retired_keys = {
        key for key in remaining
        if key[0] == 'fact' and (key[1], key[2]) in remote_retirements
    }
    unexplained_removed_keys = remaining - retired_keys
    baseline_unexplained = unexplained_removed_keys & baseline_keys
    # An explained move may still replace the wording, so the text decides, not the key.
    retained = _retained_inactive_texts(views)
    lost_keys = {key for key in removed_keys if (key, before[key]) not in retained}

    return {
        'baseline_total': len(baseline_keys),
        'baseline_unexplained_total': len(baseline_unexplained),
        'baseline_by_kind': _count_by_kind(baseline_keys),
        'baseline_kept_by_kind': _count_by_kind(baseline_keys & after_keys),
        'baseline_unexplained_by_kind': _count_by_kind(baseline_unexplained),
        'lost_total': len(lost_keys),
        'lost_entries': sorted((*key, before[key]) for key in lost_keys),
        'before_total': len(before_keys),
        'after_total': len(after_keys),
        'removed_total': len(removed_keys),
        'unexplained_removed_total': len(unexplained_removed_keys),
        'before_by_kind': _count_by_kind(before_keys),
        'after_by_kind': _count_by_kind(after_keys),
        'removed_by_kind': _count_by_kind(removed_keys),
        'unexplained_removed_by_kind': _count_by_kind(unexplained_removed_keys),
        'cold_moved_total': len(cold_moved_keys),
        'suppressed_total': len(suppressed_keys),
        'dormant_total': len(dormant_keys),
        'retired_total': len(retired_keys),
        'removed_keys': sorted(removed_keys),
        'unexplained_removed_keys': sorted(unexplained_removed_keys),
        'reflection_aliases': reflection_aliases,
        'guard_reason': None,
        'explicit_clear': False,
    }


def check_sync_wipe_guard(
    existing,
    views,
    *,
    merged=None,
    remote_document=None,
    base_document=None,
    reflection_aliases=None,
    explicit_clear=False,
):
    """Block silent full wipes or massive unexplained drops unless explicitly authorized.

    Returns the removal summary when the merge is permitted to proceed; raises
    ``LongTermMemoryWipeBlocked`` with the summary when the circuit breaker trips.
    """
    summary = summarize_sync_removals(
        existing,
        views,
        merged=merged,
        remote_document=remote_document,
        base_document=base_document,
        reflection_aliases=reflection_aliases,
    )
    held_total = summary['baseline_total']
    unexplained_total = summary['baseline_unexplained_total']

    guard_reason = None
    if unexplained_total > 0 and remote_document is not None and not remote_document['entries']:
        guard_reason = 'total_wipe'
    elif (
        held_total >= SYNC_WIPE_MASS_DROP_MIN_BEFORE
        and unexplained_total >= SYNC_WIPE_MASS_DROP_MIN_REMOVED
        and unexplained_total * 100 >= held_total * SYNC_WIPE_MASS_DROP_PERCENT
    ):
        guard_reason = 'mass_drop'
    else:
        for kind in _ACTIVE_GUARD_KINDS:
            held = summary['baseline_by_kind'][kind]
            if (
                held >= SYNC_WIPE_CATEGORY_MIN_BEFORE
                and summary['baseline_kept_by_kind'][kind] == 0
                and summary['baseline_unexplained_by_kind'][kind] == held
            ):
                guard_reason = f'category_wipe:{kind}'
                break

    summary['guard_reason'] = guard_reason
    summary['explicit_clear'] = bool(explicit_clear)
    if guard_reason is not None and not explicit_clear:
        raise LongTermMemoryWipeBlocked(summary)
    return summary


def validate_retirement_subjects(previous, incoming):
    """Reject incompatible owners of a globally unique retirement identifier."""
    subjects = {}
    for row in [*previous, *incoming]:
        if row['id'] in subjects and subjects[row['id']] != row['subject']:
            raise RetirementSubjectConflict()
        subjects[row['id']] = row['subject']


def _vote_targets(views):
    for subject in SUBJECTS:
        for entry in views['persona'].get(subject, {}).get('facts', []):
            if isinstance(entry, dict) and entry.get('_local_fact_votes') and private(entry) and entry.get('source') != 'character_card':
                yield ('persona', subject, entry.get('id')), entry
    for entry in views['reflections']:
        if isinstance(entry, dict) and entry.get('_local_fact_votes') and private(entry):
            yield ('reflection', entry.get('entity'), entry.get('id')), entry


def _judged_ids(document):
    # Disclosures skip scoring. Their done flag cannot acknowledge a later user confirmation.
    return {(row['subject'], row['id']) for row in document['entries']
            if row['kind'] == 'fact' and row['metadata'].get('source') != 'ai_disclosure'
            and row['metadata'].get('signalJudged', True)}


def _target_vote_receipts(document, judged, previous=None):
    targets = {(r['kind'], r['subject'], r['id']): r['metadata'] for r in document['entries'] if r['kind'] != 'fact'}
    legacy = not any('signalVotes' in meta or 'signalFactIds' in meta for meta in targets.values())
    by_id = {}
    for row in [*document['entries'], *document.get('cold', [])]:
        if row['kind'] == 'fact':
            by_id[row['id']] = None if row['id'] in by_id else (row['subject'], row['id'])
    previous = previous or {}
    result = {}
    for key, meta in targets.items():
        if legacy:
            # A button confirmation also changes reinforcement and its clock. Legacy fact
            # supports increment their own counter; disputes have a separate score and clock.
            old = previous.get(key, {})
            if any(meta.get(field, 0) != old.get(field, 0) for field in
                   ('userFactReinforceCount', 'disputation', 'dispLastSignalAt')):
                result[key] = judged
            continue
        proofs = {(v['subject'], v['factId']) for v in meta.get('signalVotes', [])}
        if 'signalVotes' not in meta:
            proofs.update(by_id[fid] for fid in meta.get('signalFactIds', []) if by_id.get(fid) in judged)
        result[key] = proofs
    return result


def _freeze_legacy_votes(incoming, sender, local_persona, local_reflections, base_document=None):
    """A legacy vote can be recovered only from its one unambiguous original chat."""
    from memory.evidence import legacy_single_chat_votes
    from memory.long_term_merge import merge_signal_votes

    singles = legacy_single_chat_votes(
        ((r['id'], r['subject'], r['metadata']) for r in sender['entries'] if r['kind'] == 'fact'),
        (r['id'] for r in sender.get('cold', []) if r['kind'] == 'fact'))
    reported = {(r['kind'], r['subject'], r['id']): set(r['metadata'].get('signalFactIds', ()))
                for r in sender['entries'] if r['kind'] != 'fact' and 'signalVotes' not in r['metadata']}
    previous_ids = {(r['kind'], r['subject'], r['id']): r['metadata'].get('signalFactIds', ())
                    for r in (base_document or {}).get('entries', ()) if r['kind'] != 'fact'}
    entries = list(incoming['entries'])
    for index, row in enumerate(entries):
        meta = row['metadata']
        key = row['kind'], row['subject'], row['id']
        if key not in reported or not meta.get('signalFactIds'):
            continue
        previous = (local_persona if row['kind'] == 'persona' else local_reflections).get(key[1:], {})
        old_meta = previous.get('_sync_metadata') or {}
        ids = set(meta['signalFactIds'])
        if 'signalVotes' in meta:
            # The merge has already decided existing receipts; only a new ID from the old sender can add one.
            frozen = meta['signalVotes']
            known = set(previous_ids.get(key, ())) | set(old_meta.get('signalFactIds', ()))
        else:
            frozen = [v for v in old_meta.get('signalVotes', ()) if v['factId'] in ids]
            known = set(old_meta.get('signalFactIds', ())) if 'signalVotes' in old_meta else set()
        known.update(v['factId'] for v in frozen)
        new = [singles[fid] for fid in meta['signalFactIds'] if fid in reported[key] and fid not in known and fid in singles]
        if frozen or new or 'signalVotes' in old_meta:
            entries[index] = {**row, 'metadata': {**meta, 'signalVotes': merge_signal_votes(new, frozen)}}
    return {**incoming, 'entries': entries}


def _project_settled_vote_scores(current, base, remote):
    """Project only an old writer whose score this device already settled at the cap."""
    from config import EVIDENCE_REINFORCEMENT_CAP as cap, USER_FACT_REINFORCE_DELTA
    from memory.evidence import fact_combo_bonus

    if not base or not base.get('document') or base['document'].get('lineage', 0) != remote.get('lineage', 0):
        return base, remote, []
    def targets(rows):
        return {(r['kind'], r['subject'], r['id']): r for r in rows if r['kind'] != 'fact'}

    native, published, mine, theirs = (targets(rows) for rows in
        (base['nativeEntries'], base['document']['entries'], current['entries'], remote['entries']))
    previous = {tuple(marker[:3]): marker[3] for marker in base.get('settledVoteScores', ())
                if isinstance(marker, list) and len(marker) == 4 and all(isinstance(k, str) for k in marker[:3])
                and type(marker[3]) in (int, float) and math.isfinite(marker[3]) and marker[3] <= cap}
    old_scores, next_scores, markers = {}, {}, []
    for key in native.keys() & published.keys() & mine.keys() & theirs.keys():
        rows = (native[key], mine[key], published[key], theirs[key])
        if len({r['text'] for r in rows}) != 1 or any(r['metadata'].get('permanentSuppression') for r in rows):
            continue
        old, local, prior, incoming = (r['metadata'] for r in rows)
        prior_score, score = prior.get('reinforcement', 0), incoming.get('reinforcement', 0)
        count = prior.get('userFactReinforceCount', 0)
        added = incoming.get('userFactReinforceCount', 0) - count
        if key in previous and prior_score > cap and added >= 0:
            old_scores[key] = previous[key]
            if score <= cap:
                continue  # A capped peer already published a score we can use directly.
            gain = added * USER_FACT_REINFORCE_DELTA + fact_combo_bonus(count, added)
            delta = score - prior_score
            projected = min(cap, previous[key] + max(delta, gain)) + min(0, delta - gain)
            next_scores[key] = projected
        elif score > cap and crossing_fact_vote_settlement(old, local, prior, incoming) is not None:
            gain = added * USER_FACT_REINFORCE_DELTA + fact_combo_bonus(count, added)
            projected = cap + min(0, score - (prior_score + gain))
        else:
            continue
        markers.append([*key, projected])

    def project(rows, scores):
        result = []
        for row in rows:
            key = row['kind'], row['subject'], row['id']
            if key in scores:
                row = {**row, 'metadata': {**row['metadata'], 'reinforcement': scores[key]}}
            result.append(row)
        return result

    if old_scores:
        base = {**base, 'nativeEntries': project(base['nativeEntries'], old_scores),
                'document': {**base['document'], 'entries': project(base['document']['entries'], old_scores)}}
    if next_scores:
        remote = {**remote, 'entries': project(remote['entries'], next_scores)}
    return base, remote, sorted(markers)


def merge_reconciled_fact_votes(current, views, base, remote, completed_at, *, repriced=None, report=None):
    from memory.long_term_merge import merge_documents

    base, remote, markers = _project_settled_vote_scores(current, base, remote)
    crossing_scores = {}
    adjusted = reconcile_fact_votes(current, views, base, remote, repriced=repriced, crossing_scores=crossing_scores)
    merged = merge_documents(base if base and base.get('document') is not None else None,
                             adjusted, remote, completed_at, report=report, crossing_scores=crossing_scores)
    if markers and report is not None:
        kept = {(r['kind'], r['subject'], r['id']) for r in merged['entries']}
        report['settledVoteScores'] = [marker for marker in markers if tuple(marker[:3]) in kept]
    return merged


def _retired_vote_wordings(*packets):
    return {(r['kind'], r['subject'], r['metadata'].get('retiredOriginalId', r['id']), r['text'])
            for packet in packets if packet for r in packet['entries'] if r['metadata'].get('permanentSuppression')}


def reconcile_fact_votes(current, views, base, remote, *, repriced=None, crossing_scores=None):
    """Remove duplicate votes and price independent supports at their merged ordinal."""
    if not base or not base.get('document') or base['document'].get('lineage', 0) != remote.get('lineage', 0):
        return current
    from config import EVIDENCE_REINFORCEMENT_CAP, USER_FACT_REINFORCE_DELTA
    from memory.evidence import fact_combo_bonus
    previously_judged = _judged_ids(base['document'])
    done = _judged_ids(remote)
    def keyed(rows):
        return {(r['kind'], r['subject'], r['id']): r['metadata'] for r in rows}
    result = deepcopy(current)
    before, mine, peer = keyed(base['nativeEntries']), keyed(result['entries']), keyed(remote['entries'])
    shared = keyed(base['document']['entries'])
    published_votes = _target_vote_receipts(base['document'], previously_judged)
    completed_votes = _target_vote_receipts(remote, done, shared)
    # Targets carry bare fact IDs. An ambiguous ID cannot establish which message was processed.
    peer_proof = {row['id']: None for row in remote.get('cold', []) if row['kind'] == 'fact'}
    for key, meta in peer.items():
        kind, subject, fid = key
        if kind == 'fact':
            peer_proof[fid] = (meta.get('sourceMessageIds', []), shared.get(key, {}).get('sourceMessageIds', [])) if (
                fid not in peer_proof and (subject, fid) in done) else None
    # Use native sources before the 200-message wire limit so a missing fresh message never loses a vote.
    local_proof = {(row.get('entity'), row.get('id')): row.get('source_message_ids') or []
                   for group in ('archive', 'facts') for row in views.get(group, []) if isinstance(row, dict) and private(row)}
    retired_words = _retired_vote_wordings(current, remote)
    separate = set()
    if retired_words:
        local_words = {(r['kind'], r['subject'], r['id']): r['text'] for r in current['entries']}
        for row in remote['entries']:
            key = row['kind'], row['subject'], row['id']
            if key in local_words and local_words[key] != row['text'] and (
                    (*key, local_words[key]) in retired_words or (*key, row['text']) in retired_words):
                separate.add(key)
    for key, target in _vote_targets(views):
        if key not in mine or key in separate:
            continue
        votes = dict(target['_local_fact_votes'])
        for fid, vote in votes.items():
            # A positive fact vote used to include the decrease from a legacy score to the cap.
            # Actual objections have their own disputation field.
            if vote['field'] == 'reinforcement' and vote['amount'] < 0:
                votes[fid] = {**vote, 'amount': 0}
                if repriced is not None:
                    repriced[key, fid] = 0
        old, meta = before.get(key, {}), mine[key]
        prior_target, peer_target = shared.get(key, {}), peer.get(key, {})
        # A partially processed fact can have an already published target vote. Its
        # later completion must not subtract that vote from the accepted baseline.
        published = published_votes.get(key, set())
        completed = completed_votes.get(key, set())
        overlaps = completed - published
        discarded = {fid for fid, vote in votes.items() if (vote.get('subject') or key[1], vote['id']) in overlaps}

        seen = vote_message_ids(peer_target.get('sourceMessageIds', []))
        fresh = seen.difference(vote_message_ids(prior_target.get('sourceMessageIds', [])))
        prior_signals = set(prior_target.get('signalFactIds', []))
        prior_votes = {(v['subject'], v['factId']): vote_message_ids(v['sourceMessageIds']) for v in prior_target.get('signalVotes', [])}
        for vote in peer_target.get('signalVotes', []):
            messages = vote_message_ids(vote['sourceMessageIds'])
            seen.update(messages)
            prior_sources = prior_votes.get((vote['subject'], vote['factId']))
            if prior_sources is not None:
                fresh.update(messages - prior_sources)
            elif 'signalVotes' in prior_target or vote['factId'] not in prior_signals:
                fresh.update(messages)
        for fid in (() if 'signalVotes' in peer_target else peer_target.get('signalFactIds', [])):
            proof = peer_proof.get(fid)
            if proof:
                current_sources, previous_sources = proof
                # A fact may acquire new sources after the target has already judged it.
                if fid in prior_signals:
                    seen.update(vote_message_ids(previous_sources))
                else:
                    seen.update(vote_message_ids(current_sources))
                    fresh.update(vote_message_ids(current_sources))
        # The journal preserves acceptance order when multiple votes share a clock tick.
        ordered = sorted(votes.items(), key=lambda item: (1, item[1]['order']) if 'order' in item[1]
                         else (0, item[1]['at']))
        frozen_sources = {(v['subject'], v['factId']): v['sourceMessageIds'] for v in meta.get('signalVotes', [])}
        for fid, vote in ordered:
            source = (vote.get('subject') or key[1], vote['id'])
            if source in published:
                continue
            # A later reconfirmation extends the fact, but cannot retroactively change this decision's evidence.
            sources = vote.get('sourceMessageIds', frozen_sources.get(source))
            messages = vote_message_ids((local_proof.get(source) or []) if sources is None else sources)
            if fid not in discarded:
                if not fresh.isdisjoint(messages) and seen.issuperset(messages):
                    discarded.add(fid)
                    if repriced is not None:
                        repriced[key, fid] = None
                else:
                    seen.update(messages)
            if fid in discarded and 'signalVotes' in meta:
                meta['signalVotes'] = [v for v in meta['signalVotes'] if (v['subject'], v['factId']) != source]
            if fid in discarded and vote['id'] not in old.get('signalFactIds', []) and 'signalFactIds' in meta:
                meta['signalFactIds'] = [item for item in meta['signalFactIds'] if item != vote['id']]
        for field, clock in [('reinforcement', 'reinLastSignalAt'), ('disputation', 'dispLastSignalAt')]:
            removed = [v for fid, v in votes.items() if fid in discarded and v['field'] == field]
            if field == 'reinforcement':
                peer_meta = peer.get(key, old)
                changed = any(peer_meta.get(name, 0) != shared.get(key, {}).get(name, 0)
                              for name in (field, 'userFactReinforceCount'))
                if removed or (key in peer and changed):
                    pending = [(fid, v) for fid, v in ordered if v['field'] == field
                               and (v.get('subject') or key[1], v['id']) not in published]
                    # The original ordinal includes discarded votes that the writer counted before this merge.
                    prior_count = max(0, meta.get('userFactReinforceCount', 0) - len(pending))
                    surviving = [(prior_count + offset, fid, v) for offset, (fid, v) in enumerate(pending) if fid not in discarded]
                    # Reserve the local change from manual confirmations and other non-fact signals.
                    prior_points = sum(v['amount'] for _, _, v in surviving)
                    previous, current_score = old.get(field, 0), meta.get(field, 0)
                    other_delta = reinforcement_change(previous, current_score) - prior_points - sum(v['amount'] for v in removed)
                    # Price capped local votes on their own scale even when the peer still writes uncapped scores.
                    peer_score = min(EVIDENCE_REINFORCEMENT_CAP, peer_meta.get(field, 0))
                    room = (math.inf if min(previous, current_score) > EVIDENCE_REINFORCEMENT_CAP
                            else max(0, EVIDENCE_REINFORCEMENT_CAP - peer_score - other_delta))
                    crossing = (crossing_fact_vote_settlement(old, meta, prior_target, peer_meta)
                                if key in before and key in shared else None)
                    if crossing is not None:
                        room = crossing[1]
                        if removed and crossing_scores is not None:
                            crossing_scores[key] = crossing[0]
                    count = peer_meta.get('userFactReinforceCount', 0)
                    has_debit = other_delta < 0 or reinforcement_change(prior_target.get(field, 0), peer_meta.get(field, 0)) < 0
                    total = 0
                    for offset, (original_count, fid, vote) in enumerate(surviving):
                        price = USER_FACT_REINFORCE_DELTA + fact_combo_bonus(count + offset, 1)
                        # A vote clipped at the cap keeps its earned margin when either writer took a debit.
                        original_price = USER_FACT_REINFORCE_DELTA + fact_combo_bonus(original_count, 1)
                        # Receipts record a difference of scores, which can round just below a full vote.
                        if has_debit and original_price - vote['amount'] > 1e-9:
                            price = min(price, vote['amount'])
                        amount = min(room - total, price)
                        total += amount
                        if repriced is not None:
                            repriced[key, fid] = amount
                    delta = total - prior_points
                    # The merge settles a crossing from both original end scores, including any later debits.
                    if delta and crossing is None:
                        meta[field] = meta.get(field, 0) + delta
            if not removed:
                continue
            for name, amount in [(field, sum(v['amount'] for v in removed)),
                                 ('userFactReinforceCount', len(removed) if field == 'reinforcement' else 0)]:
                if amount and name in meta:
                    meta[name] -= amount
                    if meta[name] == 0 and name not in old:
                        del meta[name]
            if meta.get(clock) in {timestamp(v['at']) for v in removed}:
                times = [timestamp(v['at']) for fid, v in votes.items() if fid not in discarded and v['field'] == field]
                if clock in old:
                    times.append(old[clock])
                if times:
                    meta[clock] = max(times)
                else:
                    meta.pop(clock, None)
    return result


def acknowledge_fact_votes(views, remote, repriced=None, base_document=None, retained_document=None, scoped_withdrawals=None):
    from memory.long_term_merge import merge_signal_votes
    previous = {(r['kind'], r['subject'], r['id']): r['metadata'] for r in (base_document or {}).get('entries', [])}
    completed_votes = _target_vote_receipts(remote, _judged_ids(remote), previous)
    # The sender acknowledges the decision, but only the reconciled target knows which originals survived.
    retained = retained_document or remote
    proofs = {(row['kind'], row['subject'], row['id']): row['metadata']['signalVotes']
              for row in retained['entries'] if row['metadata'].get('signalVotes')}
    reported = {(row['kind'], row['subject'], row['id']): row['metadata']['signalFactIds']
                for row in retained['entries'] if row['kind'] != 'fact' and row['metadata'].get('signalFactIds')}
    retired_words = _retired_vote_wordings(remote, retained_document)
    retiring = {(r['kind'], r['subject'], r['id']): r['text'] for r in remote['entries']
                if (r['kind'], r['subject'], r['id'], r.get('text')) in retired_words} if retired_words else {}
    for target_key, target in _vote_targets(views):
        if target_key in retiring and target.get('text') != retiring[target_key]:
            continue
        receipts = target['_local_fact_votes']
        completed = completed_votes.get(target_key, ())
        finished = {fid for fid, v in receipts.items() if (v.get('subject') or target_key[1], v['id']) in completed}
        # An unchanged native row bypasses reconstruction during import. Preserve its acknowledged
        # target references before removing the private receipts that used to project them.
        finished_scopes = {(receipts[fid].get('subject') or target_key[1], receipts[fid]['id']) for fid in finished}
        finished_ids = {fid for _, fid in finished_scopes}
        accepted = [fid for fid in reported.get(target_key, []) if fid in finished_ids]
        retained_proofs = proofs.get(target_key, [])
        changed = (scoped_withdrawals or {}).get((*target_key, target.get('text')))
        if changed is not None:
            retained_proofs = changed[1]
        accepted_proofs = [v for v in retained_proofs if (v['subject'], v['factId']) in finished_scopes]
        if accepted or accepted_proofs:
            meta = target.setdefault('_sync_metadata', {})
            if accepted:
                meta['signalFactIds'] = list(dict.fromkeys([*meta.get('signalFactIds', []), *accepted]))[-1000:]
            if accepted_proofs:
                meta['signalVotes'] = merge_signal_votes(meta.get('signalVotes', []), accepted_proofs)
        votes = {fid: v for fid, v in receipts.items() if fid not in finished
                 and (repriced is None or repriced.get((target_key, fid), 0) is not None)}
        if votes:
            # Commit the new marginal prices together with the new baseline for subsequent deliveries.
            for fid, vote in votes.items():
                if repriced is not None and (target_key, fid) in repriced:
                    vote['amount'] = repriced[target_key, fid]
            target['_local_fact_votes'] = votes
        else:
            del target['_local_fact_votes']


def _partial_parts(members):
    parts = []
    for row in sorted(members, key=lambda item: item['id']):
        meta = row['metadata']
        importance = meta.get('importance', 5)
        if isinstance(importance, float) and importance.is_integer():
            importance = int(importance)
        parts.append([row['id'], row['subject'], row['text'], meta.get('source', 'user_observation'), importance,
                      meta.get('sourceCreatedAt'), meta.get('eventAt'), sorted(meta.get('sourceMessageIds') or [])])
    return parts


def _partial_receipt_digest(parts, *, raw=False):
    if not raw:
        parts = [[*part[:-1], sorted(vote_message_ids(part[-1]))] for part in parts]
    data = json.dumps(parts, ensure_ascii=False, separators=(',', ':')).encode()
    return 'partial:v2:' + hashlib.sha256(data).hexdigest()


def _portable_partial_receipt(members):
    return _partial_receipt_digest(_partial_parts(members))


def _legacy_partial_digest(parts, saved_facts):
    # A former writer hashed the exact source spellings. Its snapshot can authenticate
    # those spellings only while all of the same distinct chats are still represented.
    legacy = []
    for part in parts:
        saved = saved_facts.get((part[1], part[0]), {}).get('_sync_metadata') or {}
        sources = saved.get('sourceMessageIds', [])
        legacy.append([*part[:-1], sorted(sources)] if vote_message_ids(sources) == vote_message_ids(part[-1]) else part)
    return _partial_receipt_digest(legacy, raw=True)


def _upgraded_partial_receipts(entries, saved_facts=None):
    receipts = [r for r in entries if r['kind'] == 'reflection'
                and str(r['metadata'].get('synthesisBatchId', '')).startswith('partial:v2:')]
    if not receipts:
        return {}
    saved_by_key = {(f.get('entity'), f['id']): f for f in saved_facts or () if isinstance(f, dict) and f.get('id') and private(f)}
    facts = {}
    for r in entries:
        if r['kind'] == 'fact':
            # A bare citation is ambiguous when multiple subjects use the same fact ID.
            facts[r['id']] = None if r['id'] in facts else r
    upgraded = {}
    for row in receipts:
        meta = row['metadata']
        marker = meta['synthesisBatchId']
        cited = meta.get('sourceFactIds', [])
        voted = set(meta.get('signalFactIds', ()))
        original = [fid for fid in cited if fid not in voted]
        for ids in ([cited, original] if original != cited else [cited]):
            if not 0 < len(ids) <= 20 or len(set(ids)) != len(ids) or not all(facts.get(fid) for fid in ids):
                continue
            parts = _partial_parts(facts[fid] for fid in ids)
            canonical = _partial_receipt_digest(parts)
            if marker == canonical:
                break
            if (marker == _partial_receipt_digest(parts, raw=True)
                    or saved_by_key and marker == _legacy_partial_digest(parts, saved_by_key)):
                upgraded[row['subject'], row['id'], row['text'], marker] = canonical
                break
    return upgraded


def matches_mobile_partial_synthesis(facts, marker, source_evidence=None):
    """Verify the cited subset against native facts as they stand at commit."""
    members = []
    for fact in facts:
        meta = fact.get('_sync_metadata') or {}
        projected = {'importance': fact.get('importance', 5), 'source': fact.get('source', 'user_observation'),
                     'sourceCreatedAt': _fact_clock(fact, 'source_created_at', 'sourceCreatedAt')}
        if 'eventAt' in meta or not meta:
            projected['eventAt'] = _fact_clock(fact, 'event_start_at', 'eventAt')
        _project_fact_chats(fact, projected, source_evidence)
        members.append({'id': fact['id'], 'subject': fact.get('entity'), 'text': fact['text'], 'metadata': projected})
    parts = _partial_parts(members)
    return (marker in (_partial_receipt_digest(parts), _partial_receipt_digest(parts, raw=True))
            or marker == _legacy_partial_digest(parts, {(f.get('entity'), f['id']): f for f in facts}))


def _member_stamp(marker, row, *, kind='member'):
    material = json.dumps([row['subject'], row['id'], row['text']], ensure_ascii=False, separators=(',', ':'))
    return f"{kind}:{marker}:{hashlib.sha256(material.encode()).hexdigest()}"


def _mobile_recovery_proofs(published):
    receipts = [row for row in published['entries'] if row['kind'] == 'reflection'
                and str(row['metadata'].get('synthesisBatchId', '')).startswith('local-reflection-')
                and row['metadata'].get('evidenceReview') == 'supported']
    if not receipts:
        return {}
    from config import REFLECTION_SYNTHESIS_FACTS_MAX
    facts = [row for row in published['entries'] if row['kind'] == 'fact'
             and not any(row['metadata'].get(key) for key in ('absorbed', 'archived', 'status'))
             and row['metadata'].get('importance', 5) >= 5]
    if not facts:
        return {}
    from itertools import combinations
    from math import comb

    def priority(row):
        return -row['metadata'].get('importance', 5), row['metadata'].get('createdAt', 0)

    limit = REFLECTION_SYNTHESIS_FACTS_MAX
    facts.sort(key=lambda row: (*priority(row), row['id']))
    wanted = {r['metadata']['synthesisBatchId'] for r in receipts}
    matches = {}

    def consider(batch):
        ids = [r['id'] for r in batch]
        marker = mobile_batch_id(ids)
        if marker in wanted and len(set(ids)) == len(ids):
            proof = mobile_batch_sources((r['subject'], r['id'], r['text']) for r in batch)
            if marker in matches and matches[marker] != proof:
                matches[marker] = None  # A colliding legacy receipt cannot prove either set.
            else:
                matches[marker] = proof

    consider(facts[:limit])
    if len(facts) > limit and priority(facts[limit - 1]) == priority(facts[limit]):
        cutoff = priority(facts[limit])
        fixed = [r for r in facts[:limit] if priority(r) < cutoff]
        tied = [r for r in facts if priority(r) == cutoff]
        slots = limit - len(fixed)
        # The wire sorted legacy rows by identity, losing SQLite's insertion order at the cutoff.
        if comb(len(tied), slots) <= 256:
            for extra in combinations(tied, slots):
                consider([*fixed, *extra])
        else:
            # A large tie is still provable if the impression cites every remaining slot.
            by_id = {r['id']: r for r in tied}
            if len(by_id) == len(tied):
                for receipt in receipts:
                    cited = set(receipt['metadata'].get('sourceFactIds', ()))
                    extra = [by_id[fid] for fid in cited if fid in by_id]
                    if len(extra) == slots:
                        consider([*fixed, *extra])
    # Stamped rows carry the original membership independently of the current ranking.
    stamped = {}
    for row in published['entries']:
        stamp = row['metadata'].get('synthesisBatchId', '')
        if row['kind'] == 'fact' and stamp.startswith('member:'):
            marker = stamp.split(':', 2)[1]
            if marker in wanted:
                stamped.setdefault(marker, []).append(row)
    for marker, batch in stamped.items():
        ids = [row['id'] for row in batch]
        valid = (len(ids) <= limit and len(set(ids)) == len(ids) and marker == mobile_batch_id(ids)
                 and all(row['metadata']['synthesisBatchId'] == _member_stamp(marker, row)
                         and not row['metadata'].get('archived') and not row['metadata'].get('status')
                         and row['metadata'].get('importance', 5) >= 5 for row in batch))
        matches[marker] = mobile_batch_sources((row['subject'], row['id'], row['text']) for row in batch) if valid else None
    return {(r['subject'], r['id'], r['text'], marker): matches[marker] for r in receipts
            if matches.get(marker := r['metadata']['synthesisBatchId'])}


def import_document(incoming, existing, *, merged=False, source_evidence=None, keep_unpublished_retirements=True, published=None, base_document=None, base_seeds=None, merged_seeds=None, reflection_aliases=None, binding_key=None, scoped_withdrawals=None):
    """Write a portable document into native views.

    merged says the document already contains what this device holds (the
    result of a three-way merge): rows it leaves exactly as this device exports
    them are kept untouched, and its evidence replaces the local evidence
    instead of being joined with it.
    """
    from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY

    incoming = document(incoming)
    if reflection_aliases:
        # Move private synthesis receipts and their local references to the ID chosen by the merge.
        existing = deepcopy(existing)
        by_id = {rid: kept for (_, rid), kept in reflection_aliases.items()}
        for row in existing['reflections']:
            if not isinstance(row, dict) or not private(row):
                continue
            owner, rid = row.get('entity'), row.get('id')
            if (owner, rid) in reflection_aliases:
                row['id'] = reflection_aliases[owner, rid]
            marker = row.get(PERMANENT_SUPPRESSION_KEY)
            if isinstance(marker, dict) and isinstance(marker.get('superseded_by'), str):
                marker['superseded_by'] = by_id.get(marker['superseded_by'], marker['superseded_by'])
            siblings = row.get('_synthesis_siblings')
            for ref in siblings if isinstance(siblings, list) else ():
                if isinstance(ref, list) and len(ref) == 2 and all(isinstance(v, str) for v in ref):
                    ref[1] = reflection_aliases.get(tuple(ref), ref[1])
            coverage = row.get('_synthesis_coverage')
            for item in coverage if isinstance(coverage, list) else ():
                target = item[0] if isinstance(item, (list, tuple)) and item else None
                if isinstance(target, dict) and target.get('kind') == 'reflection' and isinstance(target.get('id'), str):
                    target['id'] = by_id.get(target['id'], target['id'])
    # Capture the sender's entire batch before terminal siblings move to cold storage.
    receipt_document = published if published is not None else incoming
    incoming = coldened(incoming)
    upgraded = _upgraded_partial_receipts(receipt_document['entries'])
    if upgraded:
        for row in incoming['entries']:
            old = row['metadata'].get('synthesisBatchId')
            key = row['subject'], row['id'], row['text'], old
            if row['kind'] == 'reflection' and key in upgraded:
                row['metadata']['synthesisBatchId'] = upgraded[key]
    recovery_proofs = _mobile_recovery_proofs(receipt_document)
    topic_groups = {}
    for entry in receipt_document['entries']:
        marker = entry['metadata'].get('synthesisBatchId')
        if entry['kind'] == 'reflection' and isinstance(marker, str) and marker.startswith('local-reflection-'):
            topic_groups.setdefault(marker, []).append([entry['subject'], entry['id']])
    previous_state = existing.get('sync') or {}
    validate_retirement_subjects(previous_state.get('evidence', {}).get('retirements', []),
                                 incoming.get('evidence', {}).get('retirements', []))
    result = deepcopy(existing)
    result['sync'] = {'evidence': deepcopy(incoming.get('evidence') or previous_state.get('evidence') or empty_evidence()), 'dormantEntries': []}
    current_schema = incoming['schemaVersion'] == SCHEMA_VERSION
    for field in ('progress', 'organizer', 'maintenance', 'lineage'):
        # Older documents know nothing of these, so they cannot clear them.
        value = incoming.get(field) if current_schema else previous_state.get(field)
        if value:
            result['sync'][field] = deepcopy(value)
    cold = _incoming_cold(incoming, previous_state, current_schema)
    cold_keys = {(item['kind'], item['subject'], item['id']) for item in cold}
    if cold:
        result['sync']['cold'] = cold
    held_cold = {(item['kind'], item['subject'], item['id']) for item in local_cold_items(existing)}
    # A listed row this device holds and the list has since dropped was pruned by
    # the organizer: it must not be listed again from here.
    pruned = ({tuple(item) for item in previous_state.get('coldPruned') or []}
              | {(item['kind'], item['subject'], item['id']) for item in previous_state.get('cold') or []}) & held_cold
    pruned -= cold_keys
    if pruned:
        result['sync']['coldPruned'] = [list(item) for item in sorted(pruned)]
    for key in COLD_VIEWS:
        result[key] = {}
    # Only a row already in a cold shard may simply leave the views; a demoted row
    # still in facts_archive.json is the only copy of its text and moves to a shard.
    moved_fact_sources = _move_listed_rows_to_cold(result, cold, _stored_cold_keys(existing), incoming['completedAt'],
                                                   existing.get('coldShardNames', ()))
    if not merged:
        for field, key in [('retirements', 'id'), ('confirmations', 'fingerprint')]:
            retained = {row[key]: deepcopy(row) for row in previous_state.get('evidence', {}).get(field, [])}
            for incoming_row in result['sync']['evidence'][field]:
                row = deepcopy(incoming_row)
                previous = retained.get(row[key])
                if field == 'retirements' and previous:
                    row = merge_retirement(previous, row)
                retained[row[key]] = row
            result['sync']['evidence'][field] = list(retained.values())
    local_persona = {(subject, _entry_id(subject, row)): row for subject in SUBJECTS
                     for row in existing['persona'].get(subject, {}).get('facts', [])
                     if isinstance(row, dict) and private(row) and row.get('source') != 'character_card'}
    local_facts = {(row.get('entity'), _entry_id(row.get('entity'), row)): row
                   for row in existing['archive'] + existing['facts'] if isinstance(row, dict) and private(row)}
    local_reflections = {(row.get('entity'), _entry_id(row.get('entity'), row)): row
                         for row in existing['reflections'] if isinstance(row, dict) and private(row)}
    incoming = _freeze_legacy_votes(incoming, receipt_document, local_persona, local_reflections, base_document)
    same_lineage = incoming.get('lineage', 0) == previous_state.get('lineage', 0)
    grants = previous_state.get('scopedVoteSources', {}) if same_lineage else {}
    if merged and published is not None and binding_key is not None:
        result['sync']['scopedVoteBinding'] = binding_key
    if merged and (published is not None or grants):
        visible = {(row['kind'], row['subject'], row['id']) for row in incoming['entries']} | cold_keys
        lineage = incoming.get('lineage', 0)
        peer = {} if published is not None and published.get('lineage', 0) != lineage else published
        prior = base_document if base_document and base_document.get('lineage', 0) == lineage else None
        verified_base = binding_key is None or binding_key == previous_state.get('scopedVoteBinding')
        updated = _filter_scoped_vote_sources(result, incoming['entries'], visible, grants, binding_key=binding_key,
                                              published=peer, base=prior if verified_base else None,
                                              verified_peer=peer is not None, withdrawals=scoped_withdrawals)
        if updated:
            result['sync']['scopedVoteSources'] = updated
    pending = set()
    current = {}
    has_retirement = any(is_permanently_suppressed(row) for group in (local_persona, local_reflections) for row in group.values())
    if merged or keep_unpublished_retirements and (has_retirement or any('permanentSuppression' in row['metadata'] for row in incoming['entries'])):
        # A row the document leaves as this device already exports it stays as it is:
        # rebuilding it would drop what the protocol does not carry.
        current = {(row['kind'], row['subject'], row['id']): row
                   for row in export_document(existing, incoming['completedAt'], source_evidence=source_evidence,
                                              base_document=base_document if same_lineage else None, binding_key=binding_key)['entries']}
        if keep_unpublished_retirements:
            selected = {(r['kind'], r['subject'], r['id']): r for r in incoming['entries']}
            reconcile_wording_retirements(selected, [*current.values(), *incoming['entries']])
            incoming['entries'] = [r for key, r in selected.items() if key not in cold_keys]
    if merged:
        pending = {(row['kind'], row['subject'], row['id']) for row in incoming['entries']
                   if current.get((row['kind'], row['subject'], row['id'])) == row}
    result['sync']['dormantEntries'] = [deepcopy(row) for row in previous_state.get('dormantEntries', [])
                                      if (row['kind'], row['subject'], row['id']) in pending]

    retired_words = _retired_vote_wordings(incoming) if merged else set()

    def carry_target_votes(native, previous, meta, subject):
        withdrawn = withdrawn_signal_votes(previous.get('_sync_metadata') or {}, meta)
        if native is previous:
            if not withdrawn:
                return
            # The projection can already match the merge while the retained native row still has a scoped proof.
            saved = native['_sync_metadata']
            saved['signalVotes'] = [v for v in saved['signalVotes'] if (v['subject'], v['factId']) not in withdrawn]
        if previous.get('_local_fact_votes'):
            remaining = {key: deepcopy(v) for key, v in previous['_local_fact_votes'].items()
                         if (v.get('subject') or subject, v['id']) not in withdrawn}
            if remaining:
                native['_local_fact_votes'] = remaining
            else:
                native.pop('_local_fact_votes', None)

    def retained(kind, subject, value):
        native = value if isinstance(value, dict) else {'text': str(value)}
        key = kind, subject, _entry_id(subject, native)
        if key not in pending:
            return False
        if kind != 'fact' and private(native) and native.get('source') != 'character_card':
            if allowed := result['sync'].get('scopedVoteSources'):
                # The projection already omits private originals. Retire those spellings from the saved
                # receipt too, even when another chat on the same vote survives in this binding.
                for vote in (native.get('_sync_metadata') or {}).get('signalVotes', ()):
                    messages = allowed.get(_scoped_vote_key(binding_key, current[key], vote))
                    if messages:
                        vote['sourceMessageIds'] = list(messages)
            carry_target_votes(native, native, current[key]['metadata'], subject)
        return True

    # Preserve native-only legacy flags; portable retirements follow their original wording.
    locally_retired = (
        {('persona', subject, key) for (subject, key), row in local_persona.items()
         if is_permanently_suppressed(row)}
        | {('reflection', subject, key) for (subject, key), row in local_reflections.items()
           if is_permanently_suppressed(row)}
    )
    if not keep_unpublished_retirements:
        # A receipt baseline holds only what the remote already carries: a
        # retirement it does not carry as superseded is unpublished and has
        # to stay a difference, or the next capture never publishes it.
        locally_retired &= {(row['kind'], row['subject'], row['id']) for row in incoming['entries']
                            if 'permanentSuppression' in row['metadata']}

    for row in incoming['entries']:
        key = (row['kind'], row['subject'], row['id'])
        if key in locally_retired and key not in pending:
            if 'permanentSuppression' in row['metadata']:
                locally_retired.discard(key)
            elif key in current and 'permanentSuppression' in current[key]['metadata'] and (
                    current[key]['text'] != row['text'] or not keep_unpublished_retirements):
                locally_retired.discard(key)

    def retired(kind, subject, value):
        return isinstance(value, dict) and (kind, subject, _entry_id(subject, value)) in locally_retired

    # Keep static character-card entries and scoped/group partitions on this device.
    for subject in SUBJECTS:
        section = result['persona'].setdefault(subject, {})
        section['facts'] = [row for row in section.get('facts', []) if retained('persona', subject, row)
                            or retired('persona', subject, row)
                            or (isinstance(row, dict) and (not private(row) or row.get('source') == 'character_card'))]
    for field in ('facts', 'archive'):
        result[field] = [row for row in result[field] if isinstance(row, dict)
                         and (not private(row) or row.get('entity') not in SUBJECTS
                              or retained('fact', row.get('entity'), row))]
    incoming_reflections = {(row['subject'], row['id']) for row in incoming['entries'] if row['kind'] == 'reflection'}
    result['reflections'] = [row for row in result['reflections'] if isinstance(row, dict)
        and (not private(row) or row.get('entity') not in SUBJECTS or retained('reflection', row.get('entity'), row)
             or retired('reflection', row.get('entity'), row)
             or (incoming['schemaVersion'] == 1 and row.get('status') not in ('confirmed', 'promoted')
                 and (not isinstance(row.get('id'), str)
                      or (row.get('entity'), row.get('id')) not in incoming_reflections)))]
    incoming_fact_sources = {
        row['id']: _incoming_fact_source(row, local_facts)
        for row in incoming['entries']
        if row['kind'] == 'fact'
    }
    withdrawn_facts = ({row['id'] for row in incoming['entries']
                        if row['kind'] == 'fact' and row['metadata'].get('status') == 'retracted'}
                       | {item['id'] for item in cold if item['kind'] == 'fact' and item['status'] == 'retracted'})
    # A cold fact still counts by its status; its source is known when this device holds it.
    incoming_fact_sources.update(moved_fact_sources)
    incoming_fact_sources.update({row['id']: row.get('source')
                                  for row in (existing.get('coldStubs') or {}).get('fact', [])
                                  if row.get('id') and private(row)
                                  and ('fact', row.get('entity'), row['id']) in cold_keys})
    # Rows kept untouched stay after this import, so their source is the one that holds.
    incoming_fact_sources.update({row['id']: row.get('source') for row in result['archive'] + result['facts']
                                  if isinstance(row, dict) and row.get('id') and private(row)})
    # Counted facts are named by id alone; an id two subjects share cannot say which
    # one a reflection rests on. Such a reflection keeps the counts it came with;
    # without any, the id counts the cautious way: as the character's own words
    # if any copy is, and as withdrawn if any copy is (see _carried_fact_accounting).
    fact_subjects, fact_copy_sources = {}, {}
    for row in incoming['entries']:
        if row['kind'] == 'fact':
            fact_subjects.setdefault(row['id'], set()).add(row['subject'])
            fact_copy_sources.setdefault(row['id'], set()).add(_incoming_fact_source(row, local_facts))
    for item in cold:
        if item['kind'] == 'fact':
            fact_subjects.setdefault(item['id'], set()).add(item['subject'])
    for row in result['archive'] + result['facts']:
        if isinstance(row, dict) and isinstance(row.get('id'), str) and private(row):
            fact_subjects.setdefault(row['id'], set()).add(row.get('entity'))
            fact_copy_sources.setdefault(row['id'], set()).add(row.get('source'))
    shared_ids = frozenset(fact_id for fact_id, subjects in fact_subjects.items() if len(subjects) > 1)
    for fact_id in shared_ids:
        if 'ai_disclosure' in fact_copy_sources.get(fact_id, ()) or fact_id not in incoming_fact_sources:
            incoming_fact_sources[fact_id] = 'ai_disclosure'
            # A copy withdrawn under another subject must not erase the character's
            # own words: counted as the character's, the line keeps waiting for the user.
            withdrawn_facts.discard(fact_id)
    for row in incoming['entries']:
        kind, subject, meta = row['kind'], row['subject'], row['metadata']
        if (kind, subject, row['id']) in pending or (kind, subject, row['id']) in locally_retired:
            continue
        # Whole demoted rows were turned into cold-list items on the way in.
        if 'permanentSuppression' not in meta and (meta.get('voidedAt') is not None or meta.get('status') in ('denied', 'retracted', 'superseded', 'merged')):
            result['sync']['dormantEntries'].append(deepcopy(row))
            continue
        native = {'_sync_metadata': deepcopy(meta), 'id': row['id'], 'text': row['text'], 'source_sync_id': meta.get('sourceSyncId') or f'snapshot:{row["id"]}'[:200]}
        if 'permanentSuppression' in meta:
            proof = meta['permanentSuppression']
            native[PERMANENT_SUPPRESSION_KEY] = {key: proof[key] for key in ('reason', 'issue', 'restates') if key in proof}
            native[PERMANENT_SUPPRESSION_KEY]['at'] = iso(proof['at']) or (
                datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=proof['at'])).isoformat()
            if 'mergedInto' in proof:
                native[PERMANENT_SUPPRESSION_KEY]['merged_into'] = proof['mergedInto']
        if ('temporalScope' if kind == 'reflection' else 'eventWhen') in meta and kind != 'persona':
            # The sender already examined this row for event time.
            from config import MEMORY_SCHEMA_VERSION_CURRENT
            native['schema_version'] = MEMORY_SCHEMA_VERSION_CURRENT
        for original, portable in [('created_at', 'createdAt'), ('updated_at', 'updatedAt'),
                                   ('rein_last_signal_at', 'reinLastSignalAt'), ('disp_last_signal_at', 'dispLastSignalAt')]:
            if meta.get(portable) is not None:
                native[original] = iso(meta[portable])
        for original, portable in EVIDENCE_FIELDS.items():
            if portable in meta and not portable.endswith('At'):
                native[original] = meta[portable]
        for original, portable in [('source_message_ids', 'sourceMessageIds'), ('source_fact_ids', 'sourceFactIds')]:
            if meta.get(portable):
                native[original] = list(meta[portable])
        for original, portable in [('event_start_at', 'eventStartAt'), ('event_end_at', 'eventEndAt'), ('source_created_at', 'sourceCreatedAt'),
                                  ('confirmed_at', 'confirmedAt'), ('archived_at', 'archivedAt'), ('voided_at', 'voidedAt')]:
            if portable in meta: native[original] = iso(meta[portable])
        for original, portable in [('event_when_raw', 'eventWhen'), ('relation_type', 'relationType'), ('temporal_scope', 'temporalScope')]:
            if portable in meta: native[original] = deepcopy(meta[portable])
        if kind in ('persona', 'reflection'):
            previous = (local_persona if kind == 'persona' else local_reflections).get((subject, row['id']), {})
            # New peers send the day and count together. Older snapshots keep local progress.
            for field, portable in ARCHIVE_PROGRESS_FIELDS.items():
                if portable in meta or field in previous:
                    native[field] = meta.get(portable, previous.get(field))
        if kind == 'persona':
            if 'versionHistory' in meta:
                native['version_history'] = [
                    {'text': item['text'], 'replaced_at': iso(item['replacedAt']), 'reason': item['reason'],
                     **({'detail': item['detail']} if 'detail' in item else {})}
                    for item in meta['versionHistory']]
            sources = meta.get('sourceReflectionIds') or []
            native.update(source='reflection' if sources else 'manual', source_id=sources[0] if sources else native['source_sync_id'],
                          merged_from_ids=list(sources[1:]))
            previous = local_persona.get((subject, row['id']), {})
            if previous.get('text') == native['text']:
                for field in ('covered_fact_ids', 'fact_source_counts'):
                    if field in previous:
                        native[field] = deepcopy(previous[field])
            _carried_fact_accounting(native, meta, incoming_fact_sources, withdrawn_facts, previous, shared_ids)
            # Older writers omit the pin. Only an explicit false releases it.
            if 'userPinned' in meta or 'user_pinned' in previous:
                native['user_pinned'] = meta.get('userPinned', previous.get('user_pinned'))
            if 'protected' in previous:
                native.setdefault('protected', previous['protected'])
            # The protocol omits receiver-only state and external-import ledgers.
            # Keep these locally; reflection links still come from the snapshot.
            for field in ('suppress', 'suppressed_at', 'recent_mentions'):
                if field in previous:
                    native[field] = deepcopy(previous[field])
            if previous.get('source') and previous['source'] != 'reflection':
                native['merged_from_ids'] = list(sources)
                for field in ('source', 'source_id', 'external_import'):
                    if field in previous:
                        native[field] = deepcopy(previous[field])
            result['persona'][subject]['facts'].append(native)
        elif kind == 'fact':
            native.update(entity=subject, source=_incoming_fact_source(row, local_facts),
                          importance=meta.get('importance', 5), absorbed=bool(meta.get('absorbed')),
                          # Only a schema 3 writer can say a fact still waits for judging.
                          signal_processed=bool(meta.get('signalJudged', True)),
                          hash=hashlib.sha256(row['text'].encode()).hexdigest()[:16])
            previous = local_facts.get((subject, row['id']), {})
            if previous.get('text') == native['text']:
                # Derived from the wording alone, so still valid for the same wording.
                for field in ('embedding', 'embedding_text_sha256', 'embedding_model_id', 'tags'):
                    if field in previous:
                        native[field] = deepcopy(previous[field])
                if 'schema_version' in previous:
                    native.setdefault('schema_version', previous['schema_version'])
            if previous.get('text') == native['text'] and previous.get('extraction_path'):
                native['extraction_path'] = previous['extraction_path']
            stamp = str(meta.get('synthesisBatchId', '')).split(':')
            if (len(stamp) == 3 and stamp[0] == 'carry' and stamp[1] and not native['absorbed']
                    and meta['synthesisBatchId'] == _member_stamp(stamp[1], row, kind='carry')):
                native[SYNTHESIS_CARRIED_KEY] = stamp[1]
            elif previous.get('text') == native['text'] and previous.get(SYNTHESIS_CARRIED_KEY):
                # This device already showed the same wording to one synthesis
                # batch; a rebuilt row must not count as unseen and start another.
                native[SYNTHESIS_CARRIED_KEY] = previous[SYNTHESIS_CARRIED_KEY]
            if previous.get('text') == native['text'] and previous.get('external_import'):
                native['external_import'] = deepcopy(previous['external_import'])
                if previous.get('hash'):
                    native['hash'] = previous['hash']
            if (previous.get('text') == native['text'] and previous.get('source_message_ids')
                    and (previous.get('source', 'user_observation') == 'ai_disclosure') == (native['source'] == 'ai_disclosure')):
                proof = merge_fact_source_evidence(previous, native, sync_metadata=native['_sync_metadata'])
                native.pop('source_created_at', None)
                native.update(proof)
            if meta.get('eventAt') is not None:
                native['event_start_at'] = iso(meta['eventAt'])
            if meta.get('archived') and meta.get('archiveReason') == 'age' and not meta.get('absorbed'):
                native['weak_archived_at'] = (
                    iso(meta['archivedAt'])
                    if meta.get('archivedAt') is not None
                    else iso(incoming['completedAt'])
                )
                native.pop('archived_at', None)
            result['archive' if meta.get('archived') else 'facts'].append(native)
        else:
            previous = local_reflections.get((subject, row['id']), {})
            marker = meta.get('synthesisBatchId')
            if marker and marker == (previous.get('_sync_metadata') or {}).get('synthesisBatchId'):
                # Replaying the same receipt must never certify a later wording.
                proof = previous.get('_mobile_batch_sources')
            else:
                proof = recovery_proofs.get((subject, row['id'], row['text'], marker))
            if proof:
                native['_mobile_batch_sources'] = proof
                seen = topic_groups.get(marker, [])
                if previous.get('_mobile_batch_sources') == proof:
                    seen = seen + previous.get('_synthesis_siblings', [])
                if len(seen) > 1:
                    native['_synthesis_siblings'] = [list(ref) for ref in sorted(set(map(tuple, seen)))]
            if previous.get('text') == native['text'] and 'covered_fact_ids' in previous:
                native['covered_fact_ids'] = deepcopy(previous['covered_fact_ids'])
            if previous.get('text') == native['text'] and 'schema_version' in previous:
                native.setdefault('schema_version', previous['schema_version'])
            native.update(entity=subject, source_fact_ids=list(meta.get('sourceFactIds') or []),
                          status=meta.get('status', 'promoted' if meta.get('promotedAt') else 'confirmed'))
            if native['status'] in ('confirmed', 'promoted') and not native.get('confirmed_at'):
                native['confirmed_at'] = iso(meta.get('evidenceReviewedAt', incoming['completedAt']))
            if meta.get('promotedAt'):
                native['promoted_at'] = iso(meta['promotedAt'])
            same_text = previous.get('text') == native['text']
            old_marker = previous.get(PERMANENT_SUPPRESSION_KEY)
            if same_text and isinstance(old_marker, dict) and isinstance(old_marker.get('superseded_by'), str):
                # Only the identical retirement receipt can retain its local successor.
                projected = current.get((kind, subject, row['id']))
                if ('permanentSuppression' in meta and projected
                        and projected['metadata'].get('permanentSuppression') == meta['permanentSuppression']):
                    native[PERMANENT_SUPPRESSION_KEY]['superseded_by'] = old_marker['superseded_by']
            prior_ids = set(previous.get('source_fact_ids') or [])
            cited = set(native['source_fact_ids'])
            same_sources = same_text and prior_ids == cited
            # A later support extends the citations without changing which facts the desktop synthesized.
            prior_proof = synthesis_sources(previous)
            added_support = (prior_proof and proof == prior_proof and prior_ids and prior_ids < cited
                             and (cited - prior_ids).issubset(meta.get('signalFactIds', [])))
            same_topic = same_text and (same_sources or added_support)
            if previous.get('_synthesis_sources') and same_topic:
                for field in ('_synthesis_sources', '_synthesis_coverage', '_synthesis_used_ids', '_synthesis_seed',
                              '_synthesis_siblings', 'synthesis_batch_id', 'supersedes'):
                    if field in previous:
                        native[field] = deepcopy(previous[field])
            elif proof:
                seed = previous.get('_synthesis_seed') if same_topic and prior_proof == proof else None
                seed = seed or mobile_synthesis_seed(meta, proof)
                if seed:
                    native['_synthesis_seed'] = deepcopy(seed)
            # Age and counts describe the current citations and can only be carried over unchanged.
            if same_sources:
                confirmed_remotely = previous.get('status') == 'pending' and native['status'] != 'pending'
                for field in ('source_facts_oldest_at',) if confirmed_remotely else ('source_facts_oldest_at', 'fact_source_counts', 'counted_fact_ids'):
                    if field in previous:
                        native[field] = deepcopy(previous[field])
            elif (native['status'] == 'pending' and native['source_fact_ids']
                  and all(fid in incoming_fact_sources for fid in native['source_fact_ids'])):
                # New to this device and still pending: count the facts the snapshot
                # carries, or an AI-only line would count as backed and promote without
                # the user. A confirmed line already passed this gate on its sender,
                # and the confirmation that let it through is not in the protocol.
                native['fact_source_counts'] = count_fact_sources(
                    [{'source': incoming_fact_sources[fid]} for fid in native['source_fact_ids']])
                native['counted_fact_ids'] = sorted(native['source_fact_ids'])
            _carried_fact_accounting(native, meta, incoming_fact_sources, withdrawn_facts, previous, shared_ids)
            result['reflections'].append(native)
        if (merged and kind != 'fact' and previous.get('_local_fact_votes')
                and (previous.get('text') == native['text'] or not (
                    (kind, subject, row['id'], previous.get('text')) in retired_words
                    or (kind, subject, row['id'], native['text']) in retired_words))):
            carry_target_votes(native, previous, meta, subject)
    # A row left untouched may still rest on facts this document changed: one upgraded
    # to the user's own words, or withdrawn. Its counts follow the facts as they now stand.
    kept = [*result['reflections'], *(row for subject in SUBJECTS for row in result['persona'].get(subject, {}).get('facts', []))]
    for row in kept:
        if not isinstance(row, dict) or not private(row) or not isinstance(row.get('fact_source_counts'), dict):
            continue
        counted = row.get('counted_fact_ids')
        if isinstance(counted, list) and set(counted) & shared_ids:
            # Its stored counts say more than an id two subjects share can.
            continue
        if isinstance(counted, list) and counted and all(fid in incoming_fact_sources for fid in counted):
            row['fact_source_counts'] = count_fact_sources(
                [{'source': incoming_fact_sources[fid]} for fid in counted if fid not in withdrawn_facts])
    # A returned snapshot can already include the corrected seed projected before local recovery.
    # Advance the private baseline with that score so a later vote is not charged for it twice.
    pending_facts = {f['id']: f for f in result['facts'] if isinstance(f, dict) and f.get('id') and private(f) and f['id'] not in shared_ids}
    waiting = {fid for fid, f in pending_facts.items() if not f.get('absorbed')}
    base_rows, peer_rows = {}, {}
    if waiting and base_document and base_document.get('lineage', 0) == incoming.get('lineage', 0):
        base_rows = {(r['subject'], r['id']): r for r in base_document['entries'] if r['kind'] == 'reflection'}
        if merged and published and base_seeds:
            peer_rows = {(r['subject'], r['id']): r for r in published['entries'] if r['kind'] == 'reflection'}
    for row in result['reflections']:
        if (not isinstance(row, dict) or not private(row) or not row.get('_synthesis_seed')
                or not any(fid in waiting for _, fid, _ in synthesis_sources(row))):
            continue
        previous = local_reflections.get((row.get('entity'), row['id']))
        if not previous:
            continue
        patch = recovered_synthesis_evidence(previous, pending_facts)
        if '_synthesis_seed' not in patch or row.get('reinforcement') is None:
            continue
        key = (row.get('entity'), row['id'])
        recorded = (base_seeds or {}).get(row.get('entity'), {}).get(row['id'])
        # The merger priced this exact seed before combining independent feedback. Its decision also survives recovery.
        settled = (merged_seeds or {}).get(key[0], {}).get(key[1])
        returned = (settled if settled == patch['_synthesis_seed'] else
                    _returned_synthesis_seed(previous, row, patch, base_rows.get(key), recorded, peer_rows.get(key)))
        if returned:
            row['_synthesis_seed'] = returned
    return result



def _returned_synthesis_seed(previous, row, patch, base_row, recorded, peer):
    from config import EVIDENCE_REINFORCEMENT_CAP

    projected = patch['reinforcement']
    seed = patch['_synthesis_seed']
    if base_row and base_row['text'] == row['text']:
        meta = base_row['metadata']
        if recorded == seed:
            return seed
        if (isinstance(recorded, dict) and recorded.get('ids') == seed['ids']
                and peer and peer['text'] == row['text'] and 'reinforcement' in peer['metadata']
                and 'reinforcement' in meta):
            peer_meta = peer['metadata']
            # The merge already added the local change since the acknowledged snapshot to the peer's score.
            combined = peer_meta['reinforcement'] + (projected - meta['reinforcement'])
            if math.isclose(min(EVIDENCE_REINFORCEMENT_CAP, combined), row['reinforcement'], abs_tol=1e-9):
                return seed
            # The peer can upgrade a fact before recovering the topic. Its uncounted engaged turns
            # and counted votes describe the returned score with the new or the previously recorded seed.
            score = peer_meta['reinforcement']
            if score == row['reinforcement'] and 0 <= score < EVIDENCE_REINFORCEMENT_CAP:
                current_start = meta['reinforcement'] + seed['points'] - recorded['points']
                current_fits = matches_synthesis_feedback(current_start, meta, peer_meta)
                prior_fits = matches_synthesis_feedback(meta['reinforcement'], meta, peer_meta)
                if current_fits and (not prior_fits or peer_meta.get('sourceAttribution') == 'batch'):
                    return seed
                if prior_fits and not current_fits:
                    return recorded
        # The acknowledged initial score belongs to its own source version. Later local or
        # remote feedback changes the running total but cannot make that seed unpublished.
        if (set(meta.get('sourceFactIds', [])) == set(patch['_synthesis_seed']['ids'])
                and meta.get('reinforcement') == patch['_synthesis_seed']['points']
                and meta.get('reinLastSignalAt') in (None, meta.get('createdAt'))
                and not meta.get('userFactReinforceCount') and not meta.get('userConfirmCount')):
            return seed
        # A baseline published after feedback can also be matched against the local projection.
        if (set(meta.get('sourceFactIds', [])) == set(previous.get('source_fact_ids', []))
                and meta.get('factSourceCounts') == row.get('fact_source_counts') and meta.get('reinforcement') is not None):
            votes = (meta.get('userFactReinforceCount', 0), previous.get('user_fact_reinforce_count') or 0,
                     (previous.get('user_confirm_count') or 0) - meta.get('userConfirmCount', 0))
            if (matches_synthesis_vote_score(meta['reinforcement'], projected, *votes, shared=True)
                    and (projected == EVIDENCE_REINFORCEMENT_CAP or projected == previous.get('reinforcement')
                         or not matches_synthesis_vote_score(meta['reinforcement'], previous.get('reinforcement') or 0, *votes, shared=True))):
                return seed
    # With no matching baseline, verify the score against the documented vote amounts.
    old_supports = previous.get('user_fact_reinforce_count') or 0
    supports = row.get('user_fact_reinforce_count') or 0
    confirmations = (row.get('user_confirm_count') or 0) - (previous.get('user_confirm_count') or 0)
    votes = (row['reinforcement'], old_supports, supports, confirmations)
    if matches_synthesis_vote_score(projected, *votes) and (
            row['reinforcement'] == EVIDENCE_REINFORCEMENT_CAP
            or not matches_synthesis_vote_score(previous.get('reinforcement') or 0, *votes)):
        return seed


def _carried_fact_accounting(native, meta, fact_sources, withdrawn, previous, shared_ids=frozenset()):
    """Apply the sender's record of confirmations and counted facts to a rebuilt row.

    With every counted fact in the snapshot the counts are worked out here, so
    a fact withdrawn or upgraded to the user's own words since then counts as
    it stands now. Otherwise the sender's counts are used: a row without
    counts would pass the gate ungated.
    """
    if 'userConfirmCount' in meta:
        native['user_confirm_count'] = meta['userConfirmCount']
    elif 'user_confirm_count' in previous:
        # An older writer does not carry it; the count belongs to the row whatever its wording.
        native['user_confirm_count'] = previous['user_confirm_count']
    counted, carried = meta.get('countedFactIds'), meta.get('factSourceCounts')
    if counted is None and carried is None:
        return
    ids = list(counted) if counted is not None else list(native.get('source_fact_ids') or [])
    if counted is not None:
        native['counted_fact_ids'] = ids
    if carried is not None and set(ids) & shared_ids:
        # An id two subjects share cannot be recounted reliably; the sender's counts hold.
        native['fact_source_counts'] = dict(carried)
    elif ids and all(fid in fact_sources for fid in ids):
        native['fact_source_counts'] = count_fact_sources(
            [{'source': fact_sources[fid]} for fid in ids if fid not in withdrawn])
    elif carried is not None:
        native['fact_source_counts'] = dict(carried)


def _incoming_fact_source(row, local_facts=None):
    source = row['metadata'].get('source')
    if source in ('user_observation', 'ai_disclosure', 'chat'):
        return source
    if local_facts is not None:
        previous = local_facts.get((row['subject'], row['id']), {})
        prev_source = previous.get('source')
        if prev_source in ('user_observation', 'ai_disclosure', 'chat'):
            return prev_source
    return 'user_observation'


def _incoming_cold(incoming, previous_state, current_schema):
    """The cold list after this import. An older document knows nothing of it, so it only adds."""
    if current_schema:
        return deepcopy(incoming.get('cold') or [])
    listed = deepcopy(previous_state.get('cold') or [])
    known = {(item['kind'], item['subject'], item['id']) for item in listed}
    for item in incoming.get('cold') or []:
        if (item['kind'], item['subject'], item['id']) not in known:
            listed.append(deepcopy(item))
    return listed[-COLD_MAX:]


def _move_listed_rows_to_cold(views, cold, held_cold, completed, taken):
    """Move this device's copies of listed rows into cold storage; returns the moved facts' sources.

    A copy already cold here only leaves the active views. The rest go to new
    cold shards, stamped as the list says: a fact as an arbitration loser
    (``superseded_by`` when the list names a survivor), a reflection or
    persona entry as archived.
    """
    listed = {(item['kind'], item['subject'], item['id']): item for item in cold}
    if not listed:
        return {}
    sources = {}
    # An interrupted archive commit can leave one fact in both files. Active rows
    # are visited first, so the newer copy is the one that goes cold; the other
    # only leaves the views.
    moved = set(held_cold)

    def take(kind, subject, row):
        if not isinstance(row, dict) or not private(row) or subject not in SUBJECTS:
            return False
        key = (kind, subject, _entry_id(subject, row))
        item = listed.get(key)
        if item is None:
            return False
        if kind == 'fact':
            sources.setdefault(key[2], row.get('source'))
        if key in moved:
            return True
        moved.add(key)
        copy = deepcopy(row)
        archived_at = iso(item['archivedAt']) or iso(completed)
        if kind == 'fact':
            if not copy.get('arbitration_archived_at'):
                copy.update(arbitration_archived_at=archived_at, arbitration_reason=IMPORTED_ARCHIVE_REASON)
            if item.get('supersededById'):
                copy['superseded_by'] = item['supersededById']
            _append_cold(views, 'factCold', copy, completed, taken)
        else:
            if kind == 'persona':
                copy['entity_key'] = subject
            copy.setdefault('archived_at', archived_at)
            _append_cold(views, 'personaArchives' if kind == 'persona' else 'reflectionArchives', copy, completed, taken)
        return True

    for field in ('facts', 'archive'):
        views[field] = [row for row in views[field] if not take('fact', row.get('entity') if isinstance(row, dict) else None, row)]
    views['reflections'] = [row for row in views['reflections']
                            if not take('reflection', row.get('entity') if isinstance(row, dict) else None, row)]
    for subject in SUBJECTS:
        section = views['persona'].get(subject)
        if isinstance(section, dict) and isinstance(section.get('facts'), list):
            section['facts'] = [row for row in section['facts'] if not take('persona', subject, row)]
    return sources


def _append_cold(views, key, entry, completed, taken):
    """Put a row into a new cold shard of the views; existing shard files are never rewritten here."""
    from config import ARCHIVE_FILE_MAX_ENTRIES
    kind = COLD_VIEWS[key]
    stamp = entry.get('archived_at') or entry.get('arbitration_archived_at') or iso(completed)
    try:
        date = datetime.fromisoformat(stamp)
    except (TypeError, ValueError):
        date = datetime.fromisoformat(iso(completed))
    shards = views.setdefault(key, {})
    relative = next((path for path, rows in shards.items() if len(rows) < ARCHIVE_FILE_MAX_ENTRIES), None)
    if relative is None:
        relative = cold_store.new_shard_relative(kind, date, [*taken, *shards])
    if kind != 'fact':
        entry['archive_shard_path'] = relative.rsplit('/', 1)[-1]
    shards.setdefault(relative, []).append(entry)


def retirement_evidence(directory):
    require_consistent_views(directory)
    try:
        state = json.loads((Path(directory) / FILES['sync']).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    if state == []:
        return []
    if not isinstance(state, dict):
        raise ValueError('invalid_long_term_memory')
    dormant = {(row['subject'], row['id']): row['text'] for row in state.get('dormantEntries', []) if row['kind'] == 'fact'}
    return [{**row, **({'text': dormant[(row['subject'], row['id'])]}
                      if not row.get('text') and (row['subject'], row['id']) in dormant else {})}
            for row in state.get('evidence', {}).get('retirements', [])]


def message_said_at(message) -> datetime | None:
    """When a chat message was said (naive local time), or None when unknown."""
    _identity, at = trusted_message_source(message)
    stamp = iso(at) if at is not None else None
    return datetime.fromisoformat(stamp) if stamp is not None else None


def conversation_present(messages, wall_clock: datetime | None = None) -> datetime | None:
    """When the latest of ``messages`` was said, never after the wall clock; None when none is timed.

    The one clock a fact prompt states as "now" and the pinned section resolves
    the same ``event_when`` offsets against.
    """
    said = [at for at in map(message_said_at, messages or ()) if at is not None]
    if not said:
        return None
    return min(max(said), wall_clock or datetime.now())


def retirement_source_prompt(
    directory,
    messages,
    formatted,
    names,
    *,
    lang=None,
    per_message_max_tokens: int | None = None,
    total_max_tokens: int | None = None,
    now: datetime | None = None,
    private_dialogue: bool = False,
):
    """The numbered conversation for a fact prompt and its source instruction.

    ``now``: the clock the prompt states; each line whose time is known then
    carries when it was said (``[MM-DD HH:MM]``, the year too when it is not
    ``now``'s), so a line said before midnight is not read as today's. Without
    it no line is timed.
    """
    if not messages:
        return formatted, ''
    from config.prompts.prompts_memory import (
        get_fact_source_context_tag,
        get_playing_game_context_tag,
    )
    from memory.facts import FactStore
    from memory.message_sources import message_line_context, message_playing_game
    from memory.temporal import prompt_clock

    def said_at(message):
        at = message_said_at(message) if now is not None else None
        return f"[{prompt_clock(at, today=now.date())}]" if at is not None else ''

    def mark(message):
        # A line said while the screen was shared, or a reply relaying a system
        # push, carries its mark after the speaker (see FACT_SOURCE_CONTEXT_TAG).
        # Messages read back from the stored rows hold it in additional_kwargs.
        # Per-turn extraction (strong memory off) hands over the turn's own
        # messages, which still hold it where Main stamped it.
        kwargs = getattr(message, 'additional_kwargs', None)
        msg_type = getattr(message, 'type', '')
        context = kwargs.get('memory_line_context') if isinstance(kwargs, dict) else None
        if not context:
            context = message_line_context(message, msg_type)
        context_tag = get_fact_source_context_tag(context, lang)
        playing_game = message_playing_game(message, msg_type)
        game_tag = (
            get_playing_game_context_tag(playing_game[0], playing_game[1], lang)
            if playing_game is not None
            else ''
        )
        combined = ' '.join(part for part in (said_at(message), f'{context_tag}{game_tag}') if part)
        return f' {combined}' if combined else ''

    # Exactly one source position per stored message, including multiline bodies;
    # long bodies or oversized windows use fair-share token capping (or stay uncapped
    # when a caller such as aimport_external_daily passes 0/0 after its own lossless chunking).
    # The mark sits in the line's prefix, so capping a body never cuts it.
    numbered = FactStore._format_budgeted_conversation(
        messages,
        names,
        numbered=True,
        per_message_max_tokens=per_message_max_tokens,
        total_max_tokens=total_max_tokens,
        speaker_mark=mark,
        private_dialogue=private_dialogue,
    )
    return numbered, ('\nFor each extracted fact include source_indices: a nonempty array of 1-based SOURCE message indices '
                      'that directly support this assertion. Return [] when there are no new facts. '
                      'Resolve first-person statements using the SOURCE speaker, not names mentioned in the text. '
                      'A character acknowledging or repeating a user fact does not make it a fact about the character. '
                      'Do not infer sources from prior memory or invent source identities or timestamps.')


class FactEvidenceUnavailable(RuntimeError):
    """Trusted originals are incomplete; callers retain evidence and bound retries."""


def original_source_time(value):
    """Parse supported original times; unknown or malformed values stay unknown."""
    if not isinstance(value, str):
        return None
    if value.isascii() and value.isdecimal() and len(value) <= 16:
        at = int(value)
        if at > 9_007_199_254_740_991:
            return None
    elif re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,3})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])', value):
        try:
            at = timestamp(value)
        except (ValueError, OverflowError, OSError):
            return None
    else:
        return None
    return at if iso(at) is not None else None


def trusted_message_source(message, fallback_timestamp=None):
    from utils.llm_client import message_metadata
    metadata = getattr(message, 'additional_kwargs', {})
    identity, at = metadata.get('memory_source_id'), metadata.get('memory_source_created_at')
    original = message_metadata(message)
    source_proof = original.get('chat_original_source')
    source_proof = source_proof if isinstance(source_proof, dict) else {}
    if not identity:
        raw_id = (original.get('recent_memory_id') or source_proof.get('recordId') or source_proof.get('messageId')
                  or original.get('memory_message_id'))
        if isinstance(raw_id, str) and re.fullmatch(r'[0-9a-f]{32}', raw_id):
            identity = f'sync:{raw_id}'
        raw_time = original.get('recent_memory_time', source_proof.get('originalTime'))
        at = original_source_time(raw_time)
        if ('recent_memory_time' not in original and 'originalTime' not in source_proof
                and (type(fallback_timestamp) in (int, float) or isinstance(fallback_timestamp, datetime)
                     or isinstance(fallback_timestamp, str) and bool(fallback_timestamp))):
            try:
                at = timestamp(fallback_timestamp.isoformat() if isinstance(fallback_timestamp, datetime) else fallback_timestamp)
            except (ValueError, OverflowError, OSError):
                at = None
    return (identity if isinstance(identity, str) and identity else None,
            at if type(at) in (int, float) and iso(at) is not None else None)


def original_message_source(stored, session_id, stored_at):
    """Use persisted metadata only; legacy identities match the extraction projection."""
    identity, at = trusted_message_source(stored, stored_at)
    if identity is None:
        identity = 'desktop:' + hashlib.sha256(json.dumps(
            [str(session_id), str(stored_at), stored], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return identity, at


async def resolve_retirement_cutoffs(retirements, messages, lookup=None):
    """Resolve correction clocks without writing; the caller rechecks under its persist lock."""
    unresolved = [row for row in retirements if row.get('retiredThroughAt') is None and row.get('retiredBySourceMessageIds')]
    if not unresolved:
        return retirements
    from memory.message_sources import is_theater_memory_message
    known = {}
    for message in messages or []:
        if getattr(message, 'type', '') not in ('human', 'ai') or is_theater_memory_message(message):
            continue
        identity, at = trusted_message_source(message)
        if identity and at is not None:
            known.setdefault(identity, set()).add((message.type, at))
    wanted = {identity for row in unresolved for identity in row['retiredBySourceMessageIds']}
    missing = wanted - known.keys()
    if missing and lookup is not None:
        for identity, (role, at) in (await lookup(sorted(missing))).items():
            if identity in wanted and role in ('human', 'ai') and type(at) in (int, float) and iso(at) is not None:
                known.setdefault(identity, set()).add((role, at))
    updates = {}
    for row in unresolved:
        ids = row['retiredBySourceMessageIds']
        if all(len(known.get(identity, ())) == 1 for identity in ids):
            # The user may correct what the character said about itself; only the
            # user can correct a fact about the user or the relationship.
            roles = ('ai', 'human') if row['subject'] == 'neko' else ('human',)
            times = [at for identity in ids for role, at in known[identity] if role in roles]
            if times:
                # Ids are unique per subject only.
                updates[(row['subject'], row['id'])] = max(times)
    if not updates:
        return retirements

    return [{**row, **({'retiredThroughAt': updates[(row.get('subject'), row['id'])], 'retiredThroughAtFromCorrection': True}
                     if row.get('retiredThroughAt') is None and (row.get('subject'), row['id']) in updates else {})}
            for row in retirements]


# At most this many candidate/retired-assertion pairs go to the model in one
# extraction (three arbitration batches). A long evidence list with unknown
# correction times would otherwise pair every new fact with every record.
RETIRED_ASSERTION_REVIEW_MAX_PAIRS = 60
# A candidate held back for a later review keeps the provenance its messages
# proved, because those messages may be gone by then.
STORED_PROOF = '_retirement_review_proof'


def _assertion_text(text):
    # Meaningful punctuation and case differences require semantic arbitration.
    return text.strip()


def retirement_review_pairs(retirements, extracted, messages, *, default_source, cites_correction=None):
    """Each candidate's (candidate, retired assertion) pairs that need the model, with its review order."""
    now = timestamp(datetime.now().isoformat())
    candidates = []
    for order, fact in enumerate(extracted):
        if not isinstance(fact, dict) or not isinstance(fact.get('text'), str):
            continue
        source = fact.get('source', default_source)
        proof = fact_source_evidence([], fact, fact.get('entity', 'master'), messages, source=source)
        if proof is None:
            continue
        ids = set(proof.get('source_message_ids', []))
        latest = timestamp(proof['source_created_at']) if proof.get('source_created_at') is not None else None
        if not ids:
            continue
        pairs, known = [], True
        for row in retirements:
            if (row.get('subject') != fact.get('entity', 'master') or not isinstance(row.get('text'), str)
                    or _assertion_text(row['text']) == _assertion_text(fact['text'])):
                continue
            if cites_correction is not None and ids & set(row.get('retiredBySourceMessageIds') or []):
                cites_correction.add((id(fact), row['id']))
            cutoff = row.get('retiredThroughAt')
            if (latest is not None and not ids.issubset(row.get('sourceMessageIds', []))
                    and not (cutoff is not None and cutoff <= now and latest <= cutoff)
                    and not (cutoff is None and row.get('retiredBySourceMessageIds'))):
                continue
            pairs.append((fact, row))
            known = known and cutoff is not None
        if pairs:
            # Brought-back candidates keep the queue's order (one that waited again is
            # already at its end); "known cutoffs first" only orders new candidates.
            stored = STORED_PROOF in fact
            candidates.append(((not stored, False if stored else not known, order), pairs))
    return candidates


async def verify_retired_assertions(retirements, extracted, messages, request, *, default_source,
                                    deferred=None, limit=RETIRED_ASSERTION_REVIEW_MAX_PAIRS):
    """Use existing arbitration semantics before writes; never discard a candidate tail.

    With ``deferred`` given, one call reviews about ``limit`` pairs: candidates past
    that budget are appended to it unreviewed, for the caller to keep and bring back.
    Candidates already carrying a stored proof (brought back) go first, then the
    ones whose every pair has a known cutoff. The first candidate is always reviewed
    whole, so a candidate with more pairs than the budget still gets through.
    """
    from config import EVIDENCE_EXTRACT_FACTS_MODEL_TIER
    from config.prompts.prompts_memory import get_fact_dedup_prompt
    from memory.fact_dedup import FACT_DEDUP_BATCH_LIMIT, _detect_fact_dedup_prompt_language
    from memory.facts import FactExtractionFailed
    from utils.language_utils import get_global_language_full
    from utils.tokenize import acount_tokens
    matched, batch = {}, []
    cites_correction = set()

    async def review(pairs):
        from utils.prompt_fence import fenced_json_string, render_prompt_template
        lines = '\n'.join(f'[{index}] candidate: {fenced_json_string(fact["text"])} | existing: {fenced_json_string(row["text"])}'
                          for index, (fact, row) in enumerate(pairs))
        # One pass, as memory/fact_dedup.py and the legacy dedup render the same prompt.
        prompt = render_prompt_template(
            get_fact_dedup_prompt(_detect_fact_dedup_prompt_language(lines, ui_language=get_global_language_full())),
            {'PAIRS': lines, 'COUNT': str(len(pairs))},
        )
        if await acount_tokens(prompt) > 8000:
            if len(pairs) == 1:
                raise FactExtractionFailed('retired_assertion_context_exceeds_budget')
            middle = len(pairs) // 2
            await review(pairs[:middle])
            await review(pairs[middle:])
            return
        decisions = await request(prompt, tier=EVIDENCE_EXTRACT_FACTS_MODEL_TIER, call_type='memory_fact_dedup', parse_max_retries=1)
        if not isinstance(decisions, list) or len(decisions) != len(pairs):
            raise FactExtractionFailed('retired_assertion_review_failed')
        seen = set()
        for decision in decisions:
            if (not isinstance(decision, dict) or type(decision.get('index')) is not int
                    or not 0 <= decision['index'] < len(pairs) or decision['index'] in seen
                    or decision.get('action') not in ('merge', 'replace', 'keep_both')):
                raise FactExtractionFailed('retired_assertion_review_failed')
            seen.add(decision['index'])
            if decision['action'] != 'keep_both':
                fact, row = pairs[decision['index']]
                # A fact from the correction that replaces the old one is the new
                # value; only one that means the same restates what was retired.
                if decision['action'] == 'replace' and (id(fact), row['id']) in cites_correction:
                    continue
                matched.setdefault(id(fact), set()).add(row['id'])

    candidates = retirement_review_pairs(retirements, extracted, messages, default_source=default_source,
                                         cites_correction=cites_correction)
    if deferred is not None:
        candidates.sort(key=lambda item: item[0])
    spent = 0
    for _, pairs in candidates:
        if deferred is not None and spent and spent + len(pairs) > limit:
            deferred.append(pairs[0][0])
            continue
        spent += len(pairs)
        for pair in pairs:
            batch.append(pair)
            if len(batch) == FACT_DEDUP_BATCH_LIMIT:
                await review(batch)
                batch = []
    if batch:
        await review(batch)
    return matched


def fact_source_evidence(retirements, fact, entity, source_messages, *, source='user_observation', matched_ids=()):
    """Return trusted provenance, {} when sources cannot be proven, None to reject, or fail for unresolved evidence.

    Only a user observation cited to a non-user message is rejected outright; a missing or
    unusable citation keeps the fact without provenance, as before source evidence existed.
    """
    from memory.facts import FactExtractionFailed
    matching = [row for row in retirements if row.get('subject') == entity and isinstance(row.get('text'), str)
                and (row['id'] in matched_ids or _assertion_text(row['text']) == _assertion_text(fact.get('text', '')))]
    stored = fact.get(STORED_PROOF)
    if isinstance(stored, dict):
        # Proven when the candidate was held back; its messages may be gone now.
        ids = list(stored.get('source_message_ids') or [])
        latest = timestamp(stored['source_created_at']) if stored.get('source_created_at') is not None else None
        if not ids:
            return None if matching else {}
        return _retirement_verdict(matching, fact, ids, latest)
    indices = fact.get('source_indices')
    in_range = [index for index in indices if type(index) is int and 1 <= index <= len(source_messages)] if (
        isinstance(indices, list) and source_messages) else []
    cited = [source_messages[index - 1] for index in dict.fromkeys(in_range)]
    selected = cited if in_range and len(in_range) == len(indices) else []
    proofs = []
    # A misattributed user observation is rejected whatever it matches; retrying the
    # whole batch cannot make a character line prove a user fact.
    if source == 'user_observation' and any(getattr(message, 'type', '') not in ('human', 'user') for message in cited):
        return None
    for message in selected:
        identity, at = trusted_message_source(message)
        if not identity:
            proofs = []
            break
        proofs.append((identity, at))
    if matching and not proofs:
        if any(trusted_message_source(message)[0] for message in source_messages or []):
            raise FactExtractionFailed('retired_assertion_source_unavailable')
        return None
    if not proofs:
        return {}
    ids = [identity for identity, _ in proofs]
    latest = max(at for _, at in proofs) if all(at is not None for _, at in proofs) else None
    return _retirement_verdict(matching, fact, ids, latest)


def _retirement_verdict(matching, fact, ids, latest):
    """The provenance to keep, or None when a matching retirement covers these sources."""
    for row in matching:
        # Explicit disjoint event ranges describe independent occurrences.
        from memory.temporal import compute_event_timestamps, normalize_event_when
        start, end = compute_event_timestamps(normalize_event_when(fact.get('event_when')), iso(latest), fallback_start=False, fallback_end=False) if latest is not None else (None, None)
        if start is not None and row.get('eventEndAt') is not None and timestamp(start) > row['eventEndAt']:
            continue
        if end is not None and row.get('eventStartAt') is not None and timestamp(end) < row['eventStartAt']:
            continue
        if set(ids).issubset(row.get('sourceMessageIds', [])):
            return None
        cutoff = row.get('retiredThroughAt')
        if cutoff is None and row.get('retiredBySourceMessageIds'):
            # A missing correction timestamp is a retryable failure, never processing time.
            raise FactEvidenceUnavailable('retired_correction_time_unavailable')
        if cutoff is not None and latest is None:
            raise FactEvidenceUnavailable('retired_assertion_source_time_unavailable')
        if cutoff is not None and cutoff <= timestamp(datetime.now().isoformat()) and latest <= cutoff:
            return None
    return {'source_message_ids': ids, **({'source_created_at': iso(latest)} if latest is not None else {})}

# How many replaced snapshots are remembered: enough for one upload in flight plus
# a capture or two landing during it.
SENT_SNAPSHOTS_KEPT = 3


def accepted_upload_base(operation, revision, published=None):
    return {'revision': revision, 'document': operation['document'] if published is None else published,
            'nativeEntries': operation['document']['entries'],
            **({'synthesisSeeds': operation['synthesisSeeds']} if operation.get('synthesisSeeds') else {})}


def _current_state(value):
    """Read a state file written before uploads carried a base revision.

    A downloaded snapshot was the document the server held, so it is a sound
    base. Anything else was an upload from this device, recorded as acknowledged
    whether or not the server took it: it proves nothing, so the device starts
    without a base and merges as a union with whatever the server holds.
    """
    if 'operationId' not in value:
        return value
    operation = value['operationId']
    base = None
    if isinstance(operation, str) and re.fullmatch(r'download:[0-9]{1,16}', operation):
        base = {'revision': int(operation[9:]), 'document': value['document'],
                'nativeEntries': value.get('nativeEntries', value['document']['entries'])}
    return {**{key: value.get(key) for key in ('ownerId', 'characterSyncId', 'serviceUrl', 'epoch')},
            'base': base, 'pending': None, 'unseenRevision': False}


def domain_filename(owner, uid, service_url):
    return f'{uid}-{hashlib.sha256(canonical([owner, service_url])).hexdigest()[:16]}'


WIPE_CHOICES = ('apply', 'keep')


def wipe_decision(payload):
    """The user's answer to a blocked deletion, only when it names exactly this inbox."""
    decision, binding, incoming = (payload.get(key) for key in ('wipeDecision', 'binding', 'head'))
    if not all(isinstance(value, dict) for value in (decision, binding, incoming)):
        return None
    expected = {'ownerId': binding.get('owner_id'), 'characterSyncId': binding.get('character_uid'),
                'bindingId': binding.get('binding_id'), 'generation': binding.get('generation'),
                'revision': incoming.get('revision'), 'completedAt': incoming.get('completedAt')}
    if decision.get('choice') not in WIPE_CHOICES or any(decision.get(key) != value for key, value in expected.items()):
        return None
    return decision['choice']


class DesktopLongTermAdapter:
    """Main-process staging; only memory_server applies native learned views."""

    def __init__(self, config_manager):
        self.config = config_manager
        self.directory = Path(config_manager.app_docs_dir) / 'chat_sync' / 'long_term'
        self._cache = {}

    def local_path(self, binding):
        return self.directory / (domain_filename(binding['owner_id'], binding['character_uid'], binding['service_url']) + '.json')

    def incoming_path(self, uid):
        return self.directory / f'{uid}.incoming.json'

    def _checked_path(self, uid):
        return self.directory / f'{uid}.checked.json'

    def owed_path(self, uid):
        """Present while saved memory changes still wait for a snapshot to be captured."""
        return self.directory / f'{uid}.capture-owed'

    @staticmethod
    def capture_domain(binding, epoch):
        """A capture intent is local to one installation and one grant generation."""
        fields = ('service_url', 'owner_id', 'character_uid', 'binding_id', 'generation')
        return 'v1:' + hashlib.sha256(canonical([*(binding[key] for key in fields), *epoch])).hexdigest()

    def capture_owed(self, binding, epoch):
        """Call under the writer lock, after verifying the current UID, grant and epoch."""
        path = self.owed_path(binding['character_uid'])
        if not path.is_file():
            return False
        # Existing clients left an empty sentinel. It allows a non-forced comparison
        # of the current views only, never reuse of an older snapshot or operation.
        return path.read_bytes() in (b'', self.capture_domain(binding, epoch).encode('ascii'))

    def mark_capture_owed(self, binding, epoch):
        """Durably stage a local comparison before advancing extraction progress."""
        from utils.file_utils import atomic_write_text
        path = self.owed_path(binding['character_uid'])
        marker = self.capture_domain(binding, epoch)
        if path.is_file() and path.read_bytes() == marker.encode('ascii'):
            return
        atomic_write_text(path, marker, strict_dir_sync=True)

    def settle_capture(self, binding, epoch):
        """The writer lock serializes the covered snapshot and subsequent registrations."""
        if self.capture_owed(binding, epoch):
            self.owed_path(binding['character_uid']).unlink(missing_ok=True)

    def _evidence_trimmed_path(self, uid):
        return self.directory / f'{uid}.evidence-trimmed.json'

    def mark_evidence_trimmed(self, uid, at):
        """Record that this device dropped its oldest evidence records at this moment of its own clock."""
        from utils.file_utils import atomic_write_json
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._evidence_trimmed_path(uid), {'at': int(at)})

    def evidence_trimmed_at(self, uid):
        try:
            at = json.loads(self._evidence_trimmed_path(uid).read_text(encoding='utf-8')).get('at')
        except (OSError, ValueError, AttributeError):
            return None
        return at if type(at) is int else None

    def mark_checked(self, uid, at):
        """Record that this device held the newest published snapshot at this moment of its own clock."""
        from utils.file_utils import atomic_write_json
        self.directory.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._checked_path(uid), {'at': int(at)})

    def clear_checked(self, uid):
        """A newer revision is known to exist, so the last check no longer vouches for anything."""
        self._checked_path(uid).unlink(missing_ok=True)

    def checked_at(self, uid):
        try:
            at = json.loads(self._checked_path(uid).read_text(encoding='utf-8')).get('at')
        except (OSError, ValueError, AttributeError):
            return None
        return at if type(at) is int else None

    def received_directory(self, uid):
        """Where lines another device said wait for this device to extract facts from them."""
        return self.directory.parent / 'received' / uid

    def expire_incoming(self, binding, epoch, expired, *, require_epoch):
        """Retain obsolete inbox bytes outside the live slot after an authorized expiry."""
        from uuid import uuid4
        require_epoch(epoch)
        path = self.incoming_path(binding['character_uid'])
        try:
            pending = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        saved = pending['binding']
        incoming = head(pending['head'], saved['owner_id'], binding['character_uid'])
        if (saved['owner_id'] == binding['owner_id'] and saved['service_url'] == binding['service_url']
                and incoming['revision'] > expired['revision']):
            return
        path.rename(path.with_name(f'{binding["character_uid"]}.expired-{uuid4().hex}.json'))

    def read_local(self, binding, epoch):
        """Return the confirmed base and the snapshot waiting for upload, or None without local state.

        base is what the server confirmed: an accepted upload from this device
        or a remote revision it applied. pending is never a base, because an
        upload the server has not accepted proves nothing about other devices.
        """
        path = self.local_path(binding)
        try:
            stat = path.stat()
        except FileNotFoundError:
            return None
        stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        cached = self._cache.get(path)
        if cached is None or cached[0] != stamp:
            value = _current_state(json.loads(path.read_text(encoding='utf-8')))
            for part in (value['base'], value['pending']):
                if part is not None and part['document'] is not None:
                    document(part['document'])
            self._cache[path] = (stamp, value)
        value = self._cache[path][1]
        if (value.get('epoch') != list(epoch) or value.get('ownerId') != binding['owner_id']
                or value.get('characterSyncId') != binding['character_uid'] or value.get('serviceUrl') != binding['service_url']):
            return None
        return {'base': value['base'], 'pending': value['pending'], 'unseenRevision': bool(value.get('unseenRevision')),
                'sent': list(value.get('sent') or []), 'republish': bool(value.get('republish'))}

    def write_local(self, binding, epoch, *, base, pending, unseen_revision=False, sent=(), republish=False):
        """sent keeps snapshots a newer capture replaced while their upload may still be in flight.

        republish says this device holds content the base lacks and no snapshot
        of it waits yet. It is stored with the base, so a process that exits
        before capturing still captures after it starts again.
        """
        from utils.file_utils import atomic_write_json
        atomic_write_json(self.local_path(binding), {
            'ownerId': binding['owner_id'], 'characterSyncId': binding['character_uid'], 'serviceUrl': binding['service_url'],
            'epoch': list(epoch), 'base': base, 'pending': pending, 'unseenRevision': bool(unseen_revision),
            'sent': list(sent)[:SENT_SNAPSHOTS_KEPT], 'republish': bool(republish),
        }, ensure_ascii=False)

    def base_revision(self, binding, epoch):
        local = self.read_local(binding, epoch)
        return local['base']['revision'] if local and local['base'] else 0

    def acknowledge(self, binding, epoch, operation, revision):
        """The accepted upload becomes the base every later merge starts from."""
        local = self.read_local(binding, epoch)
        if not local:
            return False
        if local['pending'] and local['pending']['operationId'] == operation:
            uploaded, waiting = local['pending'], None
        else:
            # A capture replaced the snapshot while this upload was in flight. What the
            # server took is still the base; the newer snapshot now rests on it, so only
            # what it adds counts as unpublished and nothing is counted twice.
            uploaded = next((item for item in local['sent'] if item['operationId'] == operation), None)
            if uploaded is None:
                return False
            waiting = {**local['pending'], 'baseRevision': revision} if local['pending'] else None
        self.write_local(binding, epoch, pending=waiting, base=accepted_upload_base(uploaded, revision))
        return True

    def refresh_pending(self, binding, epoch, operation, now):
        """Give a refused upload a new completion time; one refused as expired would otherwise stay expired."""
        local = self.read_local(binding, epoch)
        if not local or not local['pending'] or local['pending']['operationId'] != operation:
            return False
        renewed = {**local['pending']['document'], 'completedAt': max(now, local['pending']['document']['completedAt'] + 1)}
        self.write_local(binding, epoch, base=local['base'], unseen_revision=local['unseenRevision'], sent=local['sent'],
                         republish=local['republish'],
                         pending={**local['pending'], 'operationId': uuid4().hex, 'document': renewed})
        return True

    def adopt_revision(self, binding, epoch, revision):
        """Follow a revision whose body is gone, or a server that restarted its numbering.

        An expired body cannot be read, so the base keeps its content under the
        new number and the next upload declares that it never saw that revision.
        A number below the base means the server lost its history: every local
        entry then counts as new.
        """
        local = self.read_local(binding, epoch) or {'base': None, 'pending': None, 'unseenRevision': False, 'sent': [], 'republish': False}
        current = local['base']['revision'] if local['base'] else 0
        if revision == current:
            return False
        if revision < current:
            base, unseen = None, False
        else:
            base = {**(local['base'] or {'document': None, 'nativeEntries': []}), 'revision': revision}
            unseen = True
        # A snapshot captured against the old number would only be refused again;
        # what it held has to be captured anew against the adopted one.
        self.write_local(binding, epoch, base=base, pending=None, unseen_revision=unseen, republish=True)
        return True

    def stage_remote(self, binding, remote, epoch, expected_revision, session_fingerprint):
        """Stage a newer revision for the memory owner; the base it merges onto must not have moved."""
        from utils.file_utils import atomic_write_json
        if self.base_revision(binding, epoch) != expected_revision or remote['revision'] <= expected_revision:
            return False
        staged = {'binding': binding, 'epoch': list(epoch), 'head': remote, 'sessionFingerprint': session_fingerprint}
        waiting = self._read_incoming(binding['character_uid'])
        if waiting and waiting.get('binding') == binding and waiting.get('head') == remote:
            # The same revision fetched again for a renewed login keeps the user's answer.
            if wipe_decision(waiting):
                staged['wipeDecision'] = waiting['wipeDecision']
        atomic_write_json(self.incoming_path(binding['character_uid']), staged, ensure_ascii=False)
        return True

    def _read_incoming(self, uid):
        try:
            value = json.loads(self.incoming_path(uid).read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def wipe_prompt(self, binding):
        """What the user is asked about: the waiting version and the answer already given, or None.

        ``binding`` may carry display fields of the status report, so only the
        fields that identify the grant are compared.
        """
        waiting = self._read_incoming(binding['character_uid'])
        incoming, saved = ((waiting or {}).get(key) or {} for key in ('head', 'binding'))
        if (type(incoming.get('revision')) is not int
                or any(saved.get(key) != binding[key] for key in ('owner_id', 'character_uid', 'binding_id', 'generation'))):
            return None
        return {'bindingId': binding['binding_id'], 'generation': binding['generation'],
                'revision': incoming['revision'], 'completedAt': incoming.get('completedAt'),
                'choice': wipe_decision(waiting)}

    def wipe_answer_changed(self, payload, choice):
        """Whether ``choice`` is no longer the user's answer. Call under the writer lock.

        An answer counts only while the inbox still carries it: once a newer
        version replaced the inbox, nobody can tell whether the user had
        changed their mind before that.
        """
        try:
            waiting = self._read_incoming(payload['binding']['character_uid'])
        except OSError as error:
            raise ValueError('long_term_memory_save_failed') from error
        if waiting and waiting.get('binding') == payload['binding'] and waiting.get('head') == payload['head']:
            return wipe_decision(waiting) != choice
        return choice is not None

    def decide_wipe(self, binding, revision, completed_at, choice):
        """Store the user's answer inside the exact inbox it is about, so a replay after a crash reads it too.

        Call under the writer lock. A newer version replaces the inbox and with
        it the answer, so an answer never reaches a version the user did not see.
        """
        from utils.file_utils import atomic_write_json
        if choice not in WIPE_CHOICES:
            raise ValueError('invalid_long_term_wipe_choice')
        waiting = self._read_incoming(binding['character_uid'])
        if not waiting or waiting.get('binding') != binding:
            return False
        incoming = waiting.get('head') or {}
        if (incoming.get('revision'), incoming.get('completedAt')) != (revision, completed_at):
            return False
        if self.base_revision(binding, tuple(waiting.get('epoch') or ())) >= revision:
            # Already applied and only waiting to be cleared: too late to answer.
            return False
        waiting['wipeDecision'] = {
            'choice': choice, 'ownerId': binding['owner_id'], 'characterSyncId': binding['character_uid'],
            'bindingId': binding['binding_id'], 'generation': binding['generation'],
            'revision': revision, 'completedAt': completed_at,
        }
        atomic_write_json(self.incoming_path(binding['character_uid']), waiting, ensure_ascii=False)
        return True

    def staged_revision(self, binding, epoch):
        """The revision already waiting in the inbox for this grant, if any."""
        try:
            pending = json.loads(self.incoming_path(binding['character_uid']).read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            return None
        if pending.get('binding') != binding or pending.get('epoch') != list(epoch):
            return None
        revision = (pending.get('head') or {}).get('revision')
        return revision if type(revision) is int else None

    def upload_superseded(self, binding, epoch):
        """Whether the snapshot waiting for upload rests on a revision older than the inbox.

        The server would only refuse it. Applying the inbox drops it, and what it
        held is captured again on top of the newer revision.
        """
        local = self.read_local(binding, epoch)
        if not local or not local['pending']:
            return False
        try:
            staged = self.staged_revision(binding, epoch)
        except OSError:
            return False  # Unknown: the upload is tried as usual.
        return staged is not None and staged > local['pending']['baseRevision']

    def forget(self, uid):
        """Drop the confirmed base and inbox of a role whose cloud copy was retired."""
        for path in [self.incoming_path(uid), self.directory / f'{uid}.organizer.json', self._checked_path(uid),
                     self.owed_path(uid), self._evidence_trimmed_path(uid),
                     *self.directory.glob(f'{uid}-*.json'), *self.directory.glob(f'{uid}.expired-*.json')]:
            path.unlink(missing_ok=True)
            self._cache.pop(path, None)
        received = self.received_directory(uid)
        if received.is_dir():
            for path in received.iterdir():
                path.unlink(missing_ok=True)
            received.rmdir()

    def needs_reauthentication(self, binding, epoch, session_fingerprint):
        try:
            pending = json.loads(self.incoming_path(binding['character_uid']).read_text(encoding='utf-8'))
        except FileNotFoundError:
            return False
        return (pending.get('sessionFingerprint') != session_fingerprint or pending.get('binding') != binding
                or pending.get('epoch') != list(epoch))

    async def flush(self, uid):
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client
        import httpx2 as httpx
        if not self.incoming_path(uid).is_file():
            return False
        try:
            response = await get_internal_http_client().post(
                f'http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/chat-sync/long-term-memory/{uid}', timeout=3)
            return response.status_code == 200 and response.json().get('applied') is True
        except (httpx.HTTPError, ValueError):
            # The committed inbox is retried by a later wake or a context read.
            return False
