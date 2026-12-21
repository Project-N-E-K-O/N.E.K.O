"""Run the one-time cleanup of old duplicate facts (see ``memory.legacy_dedup``).

The organizer of a character runs it once, during idle maintenance:

1. copy the character directory aside and nominate pairs, from live facts and
   from absorbed facts that age has already moved to the archive (everyday
   dedup reaches neither of the latter);
2. ask the model about each pair with the dedup prompt, 20 at a time, saving
   every answer so an interrupted run resumes where it stopped;
3. move what a merge or replace folds away into cold storage, with
   ``arbitration_archived_at`` and ``superseded_by``; point reflections and persona entries at the facts
   that stand for them; mark a survivor absorbed when what it replaced was;
4. record the run here and in the snapshot's ``maintenance.legacyDedup``.
"""

import asyncio
import json
from datetime import datetime
from pathlib import Path

from memory import cold_store, legacy_dedup, organizer
from utils.file_utils import atomic_write_json

from . import runtime
from ._shared import logger

BATCH = 20
# Consecutive failed model rounds before a batch is given up as "different facts".
MAX_FAILURES = 3
# Same input bound as the retired-assertion review, which uses the same prompt.
PROMPT_TOKEN_BUDGET = 8000


def _directory(name):
    return Path(runtime._config_manager.memory_dir) / name


def _decode(row):
    try:
        from memory.embeddings import decode_valid_cached_embedding
    except ImportError:
        return None
    try:
        vector = decode_valid_cached_embedding(row, row.get('text', ''), row.get('embedding_model_id'))
    except Exception:  # noqa: BLE001 - a broken cache only loses the vector nomination
        return None
    return None if vector is None else [float(value) for value in vector]


def _read_archive(name):
    from memory.archive_shards import read_fact_archive_sync
    from memory.facts._shared import _fact_scoped_identity

    try:
        return read_fact_archive_sync(
            str(_directory(name)),
            strict=True,
            identity_fn=_fact_scoped_identity,
            legacy_path=runtime.fact_store._facts_archive_path(name),
        )
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc


def _read_archive_and_cold(name):
    """facts_archive.json plus stubs of the cold facts (no text): where folded facts end up."""
    return [*_read_archive(name), *cold_store.status(str(_directory(name)))]


def _save_marker(directory, marker):
    from utils.cloudsave_runtime import cloudsave_writable_transaction
    target = directory / legacy_dedup.MARKER
    with cloudsave_writable_transaction(runtime._config_manager, operation='save', target=target):
        atomic_write_json(target, marker, ensure_ascii=False, indent=2)


async def _publish_marker(name, capture_domain):
    """Carry this device's completed run into the snapshot, so no other device repeats it."""
    directory = _directory(name)
    state_path = directory / 'long_term_portable.json'
    if await asyncio.to_thread(
            lambda: legacy_dedup.local_version(directory) <= legacy_dedup.published_version(directory) or not state_path.exists()):
        return False

    def save():
        from utils.cloudsave_runtime import cloudsave_writable_transaction
        with cloudsave_writable_transaction(runtime._config_manager, operation='save', target=state_path):
            state = json.loads(state_path.read_text(encoding='utf-8'))
            if state == []:
                state = {}
            if not isinstance(state, dict):
                raise ValueError('invalid_long_term_memory')
            maintenance = dict(state.get('maintenance') or {})
            maintenance[legacy_dedup.MAINTENANCE_KEY] = max(
                legacy_dedup.local_version(directory), int(maintenance.get(legacy_dedup.MAINTENANCE_KEY) or 0))
            state['maintenance'] = maintenance
            atomic_write_json(state_path, state, ensure_ascii=False, indent=2)

    from memory.recent import _await_recent_mutation_to_completion
    from .long_term_sync import aqueue_capture_after_extraction
    # The capture is owed before the mark lands: a process that exits in between
    # still publishes it after restart, while the mark alone would look done here.
    await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
    # Same lock as facts and extraction progress, which share this file.
    async with runtime.fact_store._get_persist_alock(name):
        await _await_recent_mutation_to_completion(save)
    return True


async def _owe_until_confirmed(name, directory, capture_domain):
    """Owe a capture on every idle round until the server's snapshot carries this device's run.

    The owed mark can be lost (a capture already running clears it before the run
    is recorded, or writing it fails); asking again until the confirmed snapshot
    shows the mark makes either case heal on its own.
    """
    from . import long_term_sync
    local = await asyncio.to_thread(legacy_dedup.local_version, directory)
    if not local:
        return
    try:
        # A file lock, SQLite and the whole snapshot: never on the event loop.
        confirmed = await asyncio.to_thread(long_term_sync.confirmed_maintenance, name)
    except Exception:  # noqa: BLE001 - the next idle round asks again
        return
    if confirmed is not None and int(confirmed.get(legacy_dedup.MAINTENANCE_KEY) or 0) < local:
        await long_term_sync.aqueue_capture_after_extraction(name, expected_domain=capture_domain)


async def _arbitrate(name, batch, rows):
    """The model's action for each pair of the batch, or None when the round failed."""
    from config import EVIDENCE_EXTRACT_FACTS_MODEL_TIER
    from config.prompts.prompts_memory import get_fact_dedup_prompt
    from memory.fact_dedup import _detect_fact_dedup_prompt_language
    from utils.language_utils import get_global_language_full
    from utils.prompt_fence import fenced_json_string, render_prompt_template
    # Quoted, as the retired-assertion review does: a fact with a line break of any
    # kind or a " | existing:" of its own cannot shift where one pair ends.
    lines = '\n'.join(f"[{index}] candidate: {fenced_json_string(rows[pair['candidate']]['text'])}"
                      f" | existing: {fenced_json_string(rows[pair['existing']]['text'])} | {pair['evidence']}"
                      for index, pair in enumerate(batch))
    language = _detect_fact_dedup_prompt_language(lines, ui_language=get_global_language_full())
    # One pass, as memory/fact_dedup.py renders it: a fact quoting "{COUNT}" stays as written.
    prompt = render_prompt_template(get_fact_dedup_prompt(language), {'PAIRS': lines, 'COUNT': str(len(batch))})
    from utils.tokenize import acount_tokens
    if await acount_tokens(prompt) > PROMPT_TOKEN_BUDGET:
        if len(batch) == 1:
            # Too long to show the model whole; left as two facts.
            return {legacy_dedup.pair_key(batch[0]): 'keep_both'}
        middle = len(batch) // 2
        first = await _arbitrate(name, batch[:middle], rows)
        second = await _arbitrate(name, batch[middle:], rows) if first is not None else None
        return None if second is None else {**first, **second}
    decisions = await runtime.fact_store._allm_call_with_retries(
        prompt, name, tier=EVIDENCE_EXTRACT_FACTS_MODEL_TIER, call_type='memory_fact_dedup', parse_max_retries=1)
    if not isinstance(decisions, list) or len(decisions) != len(batch):
        return None
    actions = {}
    for decision in decisions:
        if (not isinstance(decision, dict) or type(decision.get('index')) is not int
                or not 0 <= decision['index'] < len(batch) or decision['index'] in actions
                or decision.get('action') not in ('merge', 'replace', 'keep_both')):
            return None
        actions[decision['index']] = decision['action']
    return {legacy_dedup.pair_key(pair): actions[index] for index, pair in enumerate(batch)}


async def _archive_folded(name, folded, fingerprints, stamp):
    """Archive every folded fact, live or already archived by age. Repeating it changes nothing.

    A fact changed since the model saw it is left alone; the archive transaction
    itself refuses a live fact that changed after this read.
    """
    store = runtime.fact_store
    live = {row.get('id'): dict(row) for row in await store.aload_facts(name) if isinstance(row, dict)}
    def survivor_unchanged(survivor):
        return survivor not in live or legacy_dedup.fingerprint(live[survivor]) == fingerprints.get(survivor)

    live_specs = {loser: {'reason': legacy_dedup.ARCHIVE_REASON, 'superseded_by': survivor}
                  for loser, survivor in folded.items()
                  if loser in live and legacy_dedup.fingerprint(live[loser]) == fingerprints.get(loser)
                  and survivor_unchanged(survivor)}
    if live_specs:
        # Both sides are checked inside the archive transaction: a survivor rewritten
        # after this read makes it refuse the whole fold, which the next round redoes.
        survivors = {spec['superseded_by']: live[spec['superseded_by']] for spec in live_specs.values()
                     if spec['superseded_by'] in live and spec['superseded_by'] not in live_specs}
        # A survivor already in the archive (aged) is checked under the same lock,
        # where an import cannot change it between the check and the commit.
        archived_survivors = {spec['superseded_by'] for spec in live_specs.values() if spec['superseded_by'] not in live}

        def survivors_in_archive_unchanged(archive_rows, _live_rows):
            by_id = {row.get('id'): row for row in archive_rows if isinstance(row, dict)}
            return all(survivor in by_id and not by_id[survivor].get('arbitration_archived_at')
                       and legacy_dedup.fingerprint(by_id[survivor]) == fingerprints.get(survivor)
                       for survivor in archived_survivors)
        await store.aarchive_arbitrated_facts(name, live_specs,
                                              survivor_updates=survivors, expected_survivors=survivors,
                                              expected_losers={loser: live[loser] for loser in live_specs},
                                              archive_check=survivors_in_archive_unchanged if archived_survivors else None,
                                              archived_at=stamp)
    remaining = {loser: survivor for loser, survivor in folded.items() if loser not in live}
    if not remaining:
        return

    def mark():
        from memory.facts import _fact_scoped_identity
        from utils.cloudsave_runtime import cloudsave_writable_transaction
        archive_path = store._facts_archive_path(name)
        with store._get_lock(name):
            with cloudsave_writable_transaction(runtime._config_manager, operation='archive', target=archive_path):
                archive = _read_archive(name)
                # Under the fact lock: the survivors as they stand now, live or archived.
                current = {row.get('id'): row for row in [*archive, *store._facts.get(name, [])] if isinstance(row, dict)}
                demoted = []
                for row in archive:
                    survivor = remaining.get(row.get('id')) if isinstance(row, dict) else None
                    if (survivor is not None and not row.get('arbitration_archived_at')
                            and legacy_dedup.fingerprint(row) == fingerprints.get(row['id'])
                            and survivor in current and legacy_dedup.fingerprint(current[survivor]) == fingerprints.get(survivor)):
                        # Archived by age, never arbitrated: it now also says what replaced it,
                        # and leaves the searchable archive for cold storage.
                        demoted.append(row)
                if demoted:
                    from memory.archive_shards import rewrite_fact_archive_sync

                    # Cold storage first: a crash in between leaves both copies, read as cold.
                    cold_store.append(str(_directory(name)), [
                        {**row, 'arbitration_archived_at': stamp, 'arbitration_reason': legacy_dedup.ARCHIVE_REASON,
                         'superseded_by': remaining[row['id']]} for row in demoted], identity=_fact_scoped_identity)
                    demoted_identities = {_fact_scoped_identity(row) for row in demoted}

                    def _drop_demoted(rows):
                        kept = [
                            row for row in rows
                            if not (isinstance(row, dict) and _fact_scoped_identity(row) in demoted_identities)
                        ]
                        return kept, len(kept) != len(rows)

                    rewrite_fact_archive_sync(
                        str(_directory(name)),
                        _drop_demoted,
                        strict=True,
                        legacy_path=archive_path,
                    )

    from memory.recent import _await_recent_mutation_to_completion
    async with store._get_persist_alock(name):
        await _await_recent_mutation_to_completion(mark)


async def _repoint(name, mapping):
    """Point reflection and persona evidence at the surviving facts."""
    reflections_changed = persona_changed = 0
    from memory.reflection._shared import REFLECTION_TERMINAL_STATUSES
    engine = runtime.reflection_engine
    async with engine._get_alock(name):
        # Every row of reflections.json, promoted and other finished ones included:
        # they still travel in the snapshot with their evidence lists.
        reflections = await engine._aload_reflections_full(name)
        changed = []
        for row in reflections:
            if isinstance(row, dict) and legacy_dedup.repoint(row, mapping):
                changed.append(row)
        reflections_changed = len(changed)
        if changed:
            # The save takes the active set as what survives; a finished row is passed
            # only when it changed, so archiving of the others goes on as usual.
            await engine.asave_reflections(name, [row for row in reflections if isinstance(row, dict) and (
                row.get('status') not in REFLECTION_TERMINAL_STATUSES or any(row is item for item in changed))])
    manager = runtime.persona_manager
    async with manager._get_alock(name):
        persona = await manager._aensure_persona_locked(name)
        for section in persona.values():
            for entry in (section.get('facts') or []) if isinstance(section, dict) else []:
                if isinstance(entry, dict) and legacy_dedup.repoint(entry, mapping):
                    persona_changed += 1
        if persona_changed:
            await manager.asave_persona(name, persona)
    return reflections_changed, persona_changed


async def run(name, *, still_idle=lambda: True):
    """Advance the cleanup for one character.

    Returns the finished marker, or None while there is nothing to do or the
    run waits for a later idle round.
    """
    from services.chat_sync.writer import WriterBusy
    from .long_term_sync import begin_maintenance_capture

    try:
        capture_domain = await begin_maintenance_capture(name)
    except WriterBusy:
        return None  # Retry the whole pass next idle round, before changing its ledger.
    directory = _directory(name)
    # The sync state can run to megabytes: read it off the event loop.
    done = await asyncio.to_thread(
        lambda: max(legacy_dedup.local_version(directory), legacy_dedup.published_version(directory)))
    if done >= legacy_dedup.VERSION:
        await _publish_marker(name, capture_domain)
        await _owe_until_confirmed(name, directory, capture_domain)
        return None
    if not organizer.allowed(name):
        return None
    marker = legacy_dedup.read_marker(directory) or {}
    if marker.get('version') != legacy_dedup.VERSION or marker.get('stage') not in ('deciding', 'decided'):
        rows = legacy_dedup.candidates(await runtime.fact_store.aload_facts(name), await asyncio.to_thread(_read_archive, name))
        pairs = await asyncio.to_thread(legacy_dedup.nominate, rows, decode=_decode)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        copy = await asyncio.to_thread(legacy_dedup.backup, directory, stamp)
        marker = {'version': legacy_dedup.VERSION, 'stage': 'deciding', 'startedAt': datetime.now().isoformat(),
                  'backup': copy.relative_to(directory).as_posix(), 'pairs': pairs, 'decisions': {}, 'failures': 0}
        await asyncio.to_thread(_save_marker, directory, marker)
        logger.info(f"[LegacyDedup] {name}: 已备份，提名 {len(pairs)} 对疑似重复")
    if marker['stage'] == 'deciding':
        rows = legacy_dedup.candidates(await runtime.fact_store.aload_facts(name), await asyncio.to_thread(_read_archive, name))
        decisions = marker['decisions']
        for pair in marker['pairs']:
            if legacy_dedup.pair_key(pair) not in decisions and (pair['candidate'] not in rows or pair['existing'] not in rows):
                # Gone or folded away by everyday dedup since nomination.
                decisions[legacy_dedup.pair_key(pair)] = 'gone'
        waiting = [pair for pair in marker['pairs'] if legacy_dedup.pair_key(pair) not in decisions]
        for start in range(0, len(waiting), BATCH):
            if not still_idle():
                await asyncio.to_thread(_save_marker, directory, marker)
                return None
            batch = waiting[start:start + BATCH]
            answer = await _arbitrate(name, batch, rows)
            if answer is None:
                marker['failures'] = marker.get('failures', 0) + 1
                if marker['failures'] < MAX_FAILURES:
                    await asyncio.to_thread(_save_marker, directory, marker)
                    return None
                # Unanswerable pairs stay as two facts.
                answer = {legacy_dedup.pair_key(pair): 'keep_both' for pair in batch}
            marker['failures'] = 0
            decisions.update(answer)
            await asyncio.to_thread(_save_marker, directory, marker)
        marker['stage'] = 'decided'
        await asyncio.to_thread(_save_marker, directory, marker)
    # The answers may be minutes old: the role may have moved, and sync or the user
    # may have changed a fact since. Only folds whose two facts are unchanged apply.
    if not organizer.allowed(name):
        return None
    archive_now = await asyncio.to_thread(_read_archive_and_cold, name)
    current = legacy_dedup.candidates(await runtime.fact_store.aload_facts(name), archive_now)
    ours = set(marker.get('archiving') or {})
    stamps = list(marker.get('stamps') or ())
    folded = legacy_dedup.still_valid(legacy_dedup.losers(marker['pairs'], marker['decisions'], current),
                                      marker['pairs'], current, archive_now, ours, stamps)
    mapping = legacy_dedup.survivors(folded)
    fingerprints = {}
    for pair in marker['pairs']:
        fingerprints.update(pair.get('fingerprints') or {})
    # Written down before archiving: once archived, a snapshot import may rewrite the
    # rows' reason, and this record is how a rerun still knows them as its own.
    # The archive time is chosen here and recorded with the plan: a row this run
    # archives carries it, an everyday dedup archive of the same fact does not.
    # With its offset, so the archive row names the same instant in any later zone.
    stamp = datetime.now().astimezone().isoformat(timespec='milliseconds')
    # Kept as an instant (epoch milliseconds), not local wall time: a snapshot import
    # renders the archive time in whatever time zone the device has by then.
    from memory.long_term_sync import timestamp
    marker = {**marker, 'archiving': {**(marker.get('archiving') or {}), **mapping},
              'stamps': [*stamps, timestamp(stamp)]}
    await asyncio.to_thread(_save_marker, directory, marker)
    ours, stamps = set(marker['archiving']), marker['stamps']
    # Each folded fact points straight at the one that finally stands for it.
    await _archive_folded(name, mapping, fingerprints, stamp)
    archive = {row.get('id'): row for row in await asyncio.to_thread(_read_archive_and_cold, name) if isinstance(row, dict)}
    # Only what the archive now records as folded is repointed and reported: a fact
    # that changed in the last moment was skipped and stays as it is.
    mapping = {loser: survivor for loser, survivor in mapping.items()
               if archive.get(loser, {}).get('superseded_by') == survivor and legacy_dedup.owned(archive[loser], ours, stamps)}
    reflections_changed, persona_changed = await _repoint(name, mapping) if mapping else (0, 0)
    live = {row.get('id'): row for row in await runtime.fact_store.aload_facts(name) if isinstance(row, dict)}
    # A survivor stands for what it replaced: absorbed then, absorbed now.
    absorbed = sorted({survivor for loser, survivor in mapping.items()
                       if archive.get(loser, {}).get('absorbed') and survivor in live and not live[survivor].get('absorbed')})
    if absorbed:
        await runtime.fact_store.amark_absorbed(name, absorbed)
    marker = {**marker, 'stage': 'done', 'finishedAt': datetime.now().isoformat(), 'archived': mapping,
              'reflectionsRepointed': reflections_changed, 'personaRepointed': persona_changed,
              'survivorsAbsorbed': absorbed}
    await asyncio.to_thread(_save_marker, directory, marker)
    logger.info(f"[LegacyDedup] {name}: 完成，{len(marker['pairs'])} 对中降级 {len(mapping)} 条，"
                f"改指反思 {reflections_changed} 条、画像 {persona_changed} 条")
    await _publish_marker(name, capture_domain)
    return marker


async def restore(name):
    """Bring back the facts the cleanup folded away, each under a new id.

    Goes through cold storage's restore entry: the cold rows stay as they are,
    because reusing their ids would let a peer's snapshot, which lists them as
    cold, fold them away again at the next merge. Returns how many facts came back.
    """
    from .long_term_sync import begin_maintenance_capture
    capture_domain = await begin_maintenance_capture(name)
    directory = _directory(name)
    marker = legacy_dedup.read_marker(directory)
    if not marker or marker.get('stage') != 'done' or not marker.get('archived'):
        return 0
    # The marker remembers every restore too, in case a copy lost its restored_from.
    done = set(marker.get('restored') or ())
    from memory.scopes import is_legacy_private_entry
    # Private-chat facts only, as nominated: a group fact may reuse the same id.
    added = await runtime.fact_store.arestore_cold_facts(
        name, lambda row: (row.get('id') in marker['archived'] and row['id'] not in done
                           and bool(row.get('arbitration_archived_at')) and is_legacy_private_entry(row)))
    if added:
        marker = {**marker, 'restored': sorted(done | {row['restored_from'] for row in added})}
        await asyncio.to_thread(_save_marker, directory, marker)
        from .long_term_sync import aqueue_capture_after_extraction
        await aqueue_capture_after_extraction(name, expected_domain=capture_domain)
    return len(added)
