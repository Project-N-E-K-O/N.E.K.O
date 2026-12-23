"""Extract facts from what another device said, once that device has had its turn.

The device a message was said on normally extracts from it first and
publishes which messages it read. This device waits, then reads only what no
snapshot marks as read, so a phone that was closed right after a
conversation still gets its facts extracted.
"""

import asyncio
import time

from memory import received_messages
from memory.extraction_progress import identities, unprocessed
from memory.facts import FactExtractionFailed
from memory.long_term_sync import DesktopLongTermAdapter, FactEvidenceUnavailable
from utils.llm_client import HumanMessage, convert_to_messages
from utils.tokenize import truncate_to_tokens

from . import review, runtime
from .extraction_handoff import ExtractionDeferred, ExtractionStorageDeferred, begin_extraction
from ._shared import logger
from .loop_scheduler import PollingLoopSpec, default_loop_scheduler

# How long the device that said a message keeps the first turn, by this device's clock.
RECEIVED_EXTRACTION_DELAY_MS = 15 * 60 * 1000
CHECK_INTERVAL_SECONDS = 60
MAX_FAILURES = 5
# One model call reads at most this many arrivals; a backlog is worked off over several rounds.
MAX_ENTRIES_PER_RUN = 40
_INITIAL_DELAY_SECONDS = 150
_failures = {}
# Per character, only the oldest batch and current grant participate. This
# process-local cooldown never replaces or consumes the durable input.
_storage_retries = {}


def _storage_delay(uid, domain, oldest):
    key, delay, until = _storage_retries.get(uid, (None, 0, 0))
    if key != (domain, oldest):
        _storage_retries.pop(uid, None)
        return 0, False
    return delay, time.monotonic() < until


def _now_ms():
    return time.time_ns() // 1_000_000


def _snapshot_checked_at(uid):
    """When this device last knew it held the newest published snapshot, or None while it may not."""
    from .long_term_sync import _authority, _binding

    writer = _authority()
    if writer is None or _binding(uid) is None:
        return None
    adapter = DesktopLongTermAdapter(runtime._config_manager)
    if adapter.incoming_path(uid).is_file():
        # A downloaded snapshot not applied yet may mark these messages as read.
        return None
    return adapter.checked_at(uid)


async def extract_received(name, uid):
    """Run the user pass over arrivals that are due. Returns how many messages were sent to the model."""
    directory = DesktopLongTermAdapter(runtime._config_manager).received_directory(uid)
    if not await asyncio.to_thread(directory.is_dir):
        return 0
    store = runtime.fact_store
    try:
        # Pin the grant before reading a single message. A rebind can discard this
        # UID's old arrivals while a worker is looking up the last server check.
        handoff = await begin_extraction(store, name, required_uid=uid)
        return await _extract_batches(store, handoff, name, uid, directory)
    except ExtractionDeferred:
        # Storage and authorization are independent of the model failure budget.
        logger.debug('[ReceivedExtraction] extraction commit deferred')
        return 0


async def _extract_batches(store, handoff, name, uid, directory):
    pending = await asyncio.to_thread(received_messages.batches, directory)
    if not pending:
        return 0
    now = _now_ms()
    # A clock moved backwards makes an arrival look like the future; it then simply waits.
    due = [batch for batch in pending if 0 <= now - batch['receivedAt'] and now - batch['receivedAt'] >= RECEIVED_EXTRACTION_DELAY_MS]
    if not due:
        return 0
    checked = await asyncio.to_thread(_snapshot_checked_at, uid)
    # The check has to come after the wait is over: one made while the other device
    # still had its turn says nothing about progress it published later.
    due = [batch for batch in due if checked is not None and checked >= batch['receivedAt'] + RECEIVED_EXTRACTION_DELAY_MS]
    if not due:
        return 0
    # Oldest first and bounded, so a long offline backlog never becomes one input too
    # large for the model, and a failure costs only the batches of this round.
    taken, count = [], 0
    for batch in due:
        if taken and count + len(batch['entries']) > MAX_ENTRIES_PER_RUN:
            break
        taken.append(batch)
        count += len(batch['entries'])
    due = taken
    entries = list({row['id']: row for batch in due for row in batch['entries']}.values())
    messages = convert_to_messages(received_messages.message_dicts(entries))
    done = set((await store.aextraction_progress(name))['a'])
    unread = [message for message in unprocessed(messages, done) if message.type == 'human']
    paths = [batch['path'] for batch in due]
    await handoff.check_arrivals(paths, checked)
    extracted = False
    if unread:
        delay, paused = _storage_delay(uid, handoff.domain, paths[0].name)
        if paused:
            return 0
        try:
            # Stage-1 only: judging belongs to the organizer, which finds these facts unjudged.
            await store.extract_facts(unread, name, fail_closed=True, handoff=handoff)
        except ExtractionStorageDeferred:
            delay = min(15 * 60, 2 * (delay or CHECK_INTERVAL_SECONDS))
            _storage_retries[uid] = ((handoff.domain, paths[0].name), delay, time.monotonic() + delay)
            raise
        except (FactExtractionFailed, FactEvidenceUnavailable) as error:
            # The oldest batch stays the same until it is given up; a newer arrival
            # joining the round must not restart the count.
            key = (name, paths[0].name)
            _failures[key] = _failures.get(key, 0) + 1
            if _failures[key] < MAX_FAILURES:
                logger.warning(f"[ReceivedExtraction] {name}: 提取失败，保留待下轮重试: {error}")
                return 0
            # A window that keeps failing must not block later arrivals forever.
            logger.warning(f"[ReceivedExtraction] {name}: 连续 {MAX_FAILURES} 次失败，放弃这批收到的消息")
            _failures.pop(key, None)
        else:
            extracted = True
    read_ids = done.intersection(identities([msg for msg in messages if msg.type == 'human']))
    await handoff.finish_received(paths, read_ids, extracted)
    _storage_retries.pop(uid, None)
    _failures.pop((name, paths[0].name), None)
    return len(unread)


OWNER_DM_MESSAGE_MAX_TOKENS = 400


async def extract_owner_dm_messages(
    name: str,
    raw_messages: list[str],
    message_provenance: list[dict] | None = None,
) -> int:
    """Run Stage-1 private fact extraction on verified-owner DM human messages (Decision 1C).

    Only owner-sent ``HumanMessage`` utterances are accepted (capped at
    ``MAX_ENTRIES_PER_RUN`` per call, matching ``extract_received``). Stage-2
    dedup/judging belongs to the normal memory organizer. Raises
    ``FactExtractionFailed`` / ``FactEvidenceUnavailable`` fail-closed so the
    caller keeps its consolidation cursor intact for retry.
    """
    from memory.long_term_sync import iso as _sync_iso

    unread: list[HumanMessage] = []
    prov_list = message_provenance if isinstance(message_provenance, list) else None
    for idx, raw in enumerate((raw_messages or ())[:MAX_ENTRIES_PER_RUN]):
        if not isinstance(raw, str):
            continue
        cleaned = truncate_to_tokens(raw.strip(), OWNER_DM_MESSAGE_MAX_TOKENS)
        if not cleaned:
            continue
        extra: dict = {}
        if prov_list is not None and idx < len(prov_list) and isinstance(prov_list[idx], dict):
            sid = str(prov_list[idx].get("source_id") or "").strip()
            if sid:
                extra["memory_source_id"] = sid
            raw_ts = prov_list[idx].get("created_at")
            if type(raw_ts) in (int, float) and raw_ts > 0:
                # ``memory.long_term_sync.iso`` interprets timestamps as epoch milliseconds;
                # normalize callers passing epoch seconds (< 1e11) to milliseconds.
                ts_ms = int(round(float(raw_ts) * 1000.0)) if float(raw_ts) < 1e11 else int(round(float(raw_ts)))
                if _sync_iso(ts_ms) is not None:
                    extra["memory_source_created_at"] = ts_ms
        unread.append(HumanMessage(content=cleaned, additional_kwargs=extra))
    if not unread:
        return 0
    store = runtime.fact_store
    handoff = await begin_extraction(store, name)
    await store.extract_facts(unread, name, fail_closed=True, **({'handoff': handoff} if handoff else {}))
    if handoff is not None:
        await handoff.schedule()
    return len(unread)


async def _sleep(delay: float) -> None:
    await asyncio.sleep(delay)


async def _run_received_extraction_round() -> None:
    from utils.config_manager.reserved_schema import get_character_uid
    from .signal_extraction import _run_signal_check_with_character_locale

    try:
        if getattr(runtime._config_manager, 'app_docs_dir', None):
            characters = (await runtime._config_manager.aload_characters()).get('猫娘', {})
            for name, profile in characters.items():
                if not await review.ais_character_periodic_write_admitted(name):
                    continue
                uid = get_character_uid(profile) if isinstance(profile, dict) else None
                if not uid:
                    continue
                try:
                    async def run(_name, _uid=uid):
                        return await extract_received(_name, _uid)
                    await _run_signal_check_with_character_locale(name, run)
                except Exception as error:
                    logger.debug(f"[ReceivedExtraction] {name}: 本轮跳过: {error}")
    except Exception as error:
        logger.debug(f"[ReceivedExtraction] 加载角色列表失败: {error}")


async def _periodic_received_extraction_loop():
    await default_loop_scheduler.run_loop("received_extraction")


default_loop_scheduler.register(
    PollingLoopSpec(
        name="received_extraction",
        tick=lambda: _run_received_extraction_round(),
        initial_delay=lambda: _INITIAL_DELAY_SECONDS,
        interval=lambda: CHECK_INTERVAL_SECONDS,
        sleep_fn=_sleep,
        log_tag="ReceivedExtraction",
        loop_factory=lambda: _periodic_received_extraction_loop(),
    ),
    replace=True,
)
