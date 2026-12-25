# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Stage-1/Stage-2 signal extraction (RFC §3.4.3 / §3.4.5).

Path A (user messages → facts + evidence signals) and path B (AI-aware
window, Stage-1 only). Owns the in-memory per-character cursor/failure
state (``_signal_check_state``) co-located with the loop that consumes it,
plus the evidence-signal dispatch helper and the negative-keyword hook.
"""

import asyncio
import time
from contextlib import AsyncExitStack, nullcontext
from datetime import datetime, timedelta

from config import (
    EVIDENCE_AI_AWARE_EVERY_N_A_TICKS,
    EVIDENCE_NEGATIVE_TARGET_MODEL_TIER,
    EVIDENCE_SIGNAL_CHECK_EVERY_N_TURNS,
    EVIDENCE_SIGNAL_CHECK_IDLE_MINUTES,
    EVIDENCE_SIGNAL_CHECK_INTERVAL_SECONDS,
    MAX_AI_AWARE_WINDOW_MSGS,
    MAX_KNOWN_POOL_FACTS,
    USER_FACT_NEGATE_DELTA,
    USER_FACT_REINFORCE_DELTA,
    USER_KEYWORD_REBUT_DELTA,
)
from config.prompts.prompts_directives import (
    get_negative_target_check_prompt,
    scan_negative_keywords,
)
from memory.event_log import (
    EVIDENCE_SOURCE_USER_FACT,
    EVIDENCE_SOURCE_USER_KEYWORD_REBUT,
)
from memory.facts import FactExtractionFailed
from memory.long_term_sync import FactEvidenceUnavailable

from . import extraction_backlog, gates, outbox_infra, review, runtime
from ._shared import logger
from .gates import _INITIAL_DELAY_SIGNAL
from .loop_scheduler import PollingLoopSpec, default_loop_scheduler
from .rows import (
    _coerce_db_ts,
    _extract_role_tagged_messages_from_rows,
    _extract_user_messages_from_rows,
    _trim_to_user_msg_bracket,
)


# ── memory-evidence-rfc §3.4.3: background signal extraction loop ───

_signal_check_state: dict[str, dict] = {}
"""Per-character signal extraction state.

Schema:
  {
    'turns_since': int,           # turn counter since last successful check
    'last_check_ts': str | None,  # ISO cursor for path A window start
    'last_a_msg_ts': datetime,    # latest message timestamp actually processed by path A (path B's upstream boundary)
    'last_b_check_ts': datetime,  # ISO cursor for path B window start
    'b_tick_counter': int,        # ticks since last path B trigger
    'b_follows_backlog': bool,    # path B still owes part of a backlog, so it runs with path A's next pass too
    'b_owed': dict,               # an older stretch path B still owes, with its own last_b_check_ts / last_a_msg_ts
    'own_kept': tuple | None,     # path B's stretch on disk as this process last wrote it
    'unread': bool,               # messages from last_check_ts on are known to wait; kept on disk (extraction_backlog)
    'kept_since': datetime | None, # the start on disk as this pass found it; absent when the file could not be read
    'catch_up_failures': tuple,   # strong memory off: (page start, consecutive failures on that page)
    # Liveness counters (in-memory only): cursor key -> consecutive failure count.
    # Successful mark_done clears the corresponding path's counter. Resetting on restart is an intentional soft fallback:
    # retry MEMORY_LIVENESS_MAX_ATTEMPTS times after restart before dead-lettering, preventing memory
    # counters from permanently abandoning transient failures.
    'a_extract_failures': dict[str, int],  # current path A window start → fail count
    'b_extract_failures': dict[str, int],  # path B cursor (last_b_check_ts) → fail count
  }
"""


def _signal_check_should_run(name: str, now: datetime) -> bool:
    state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
    if state['turns_since'] >= EVIDENCE_SIGNAL_CHECK_EVERY_N_TURNS:
        return True
    last = state.get('last_check_ts')
    if last is None:
        # Never checked: use the idle branch, which requires idleness.
        return gates._is_idle() and state['turns_since'] > 0
    try:
        last_dt = datetime.fromisoformat(last)
    except (ValueError, TypeError):
        return True
    if (now - last_dt).total_seconds() >= EVIDENCE_SIGNAL_CHECK_IDLE_MINUTES * 60:
        return state['turns_since'] > 0
    return False


def _signal_check_record_turn(
    name: str,
    *,
    language: str | None = None,
    locale_order: int | None = None,
) -> None:
    state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
    state['turns_since'] = int(state.get('turns_since', 0) or 0) + 1
    _signal_check_persist_locale(
        name,
        language=language,
        locale_order=locale_order,
    )


def _signal_check_persist_locale(
    name: str,
    *,
    language: str | None = None,
    locale_order: int | None = None,
) -> str | None:
    from utils.language_utils import is_supported_language_code

    if not is_supported_language_code(language):
        return None

    from .locale_state import record_character_prompt_locale

    return record_character_prompt_locale(
        name,
        language,
        order=locale_order,
    )


async def _run_signal_check_with_character_locale(name: str, operation):
    from .locale_state import run_with_character_prompt_locale

    return await run_with_character_prompt_locale(name, operation, name)


def _signal_check_mark_done(
    name: str,
    now: datetime,
    *,
    processed_turns: int | None = None,
    more: bool = False,
) -> None:
    """Advance path A's cursor to ``now``. ``more`` says further pages of the window are still unread."""
    state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
    current_turns = int(state.get('turns_since', 0) or 0)
    state['turns_since'] = (
        0
        if processed_turns is None
        else max(0, current_turns - processed_turns)
    )
    state['last_check_ts'] = now.isoformat()
    state['unread'] = more
    # Cursor advanced: path A's old cursor key will never be reused; clear its counter
    # to prevent unbounded dictionary growth. Also reset windows that failed before new data
    # let them advance, so the next toxic window starts with a fresh attempt count.
    state['a_extract_failures'] = {}


def _stage1_path_a_bump_failure(
    name: str,
    state: dict,
    cursor_key: str,
    now: datetime,
    *,
    processed_turns: int | None = None,
    more: bool = False,
) -> bool:
    """Liveness fallback for Path A extraction or unavailable evidence.

    Bumps the failure counter for the (cursor_key) current window; when it reaches
    ``MEMORY_LIVENESS_MAX_ATTEMPTS``, force-pushes the cursor to now (counts as
    abandoning fact extraction for that window) and returns True; below the limit
    it returns False (the caller takes the original "keep the cursor, retry next
    round" path).

    Why: a poison msg (safety filter / content policy / output that can never be
    parsed) permanently exhausts ``_allm_call_with_retries``; the original code
    caught it and returned without moving the cursor → next round re-reads the
    same window → that character's fact pipeline is stuck forever (the liveness
    gap behind the PR #1399 "26 days, 0 facts" incident). Force-pushing the
    cursor means giving up fact extraction for that window, with a cost ceiling
    of N × interval (≈ 3 minutes) — far better than "0 facts forever".
    """
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    # The cold-start window slides even on failure. Retain only the current
    # window's count so stale keys cannot accumulate between successful runs.
    attempts = int(state.get('a_extract_failures', {}).get(cursor_key, 0) or 0) + 1
    state['a_extract_failures'] = {cursor_key: attempts}
    if attempts < MEMORY_LIVENESS_MAX_ATTEMPTS:
        return False
    logger.warning(
        f"[SignalLoop] {name}: Stage-1 path A 在 cursor {cursor_key!r} "
        f"累计失败 {attempts} 次 ≥ {MEMORY_LIVENESS_MAX_ATTEMPTS}，"
        f"强推 cursor 到 {now.isoformat(timespec='seconds')} "
        f"放弃该窗口（dead-letter）。Why: 毒窗口 liveness 兜底。"
    )
    _signal_check_mark_done(
        name,
        now,
        processed_turns=processed_turns,
        more=more,
    )  # Also clears a_extract_failures.
    return True


def _stage1_path_b_bump_failure(
    name: str, state: dict, cursor_key: str, force_to: datetime,
) -> bool:
    """Liveness fallback for Path B extraction or unavailable evidence.

    Bumps the failure counter for the (cursor_key) current B window; when it
    reaches ``MEMORY_LIVENESS_MAX_ATTEMPTS``, force-pushes
    ``state['last_b_check_ts']`` to ``force_to`` (= last_fetched_ts) and returns
    True; below the limit returns False (the caller takes the original "keep the
    cursor, retry at the next trigger" path).

    Why: same root problem as path A — B's ``persisted is None`` branch originally
    returned without moving ``last_b_check_ts`` → the next B trigger re-reads the
    same [last_b_check_ts, last_a_msg_ts] window → still stuck. Force-pushing the
    cursor to last_fetched_ts means giving up that window from the AI-aware
    perspective, with a cost ceiling of N × the B trigger interval.
    """
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    fails = state.setdefault('b_extract_failures', {})
    fails[cursor_key] = int(fails.get(cursor_key, 0) or 0) + 1
    if fails[cursor_key] < MEMORY_LIVENESS_MAX_ATTEMPTS:
        return False
    logger.warning(
        f"[PathB] {name}: Stage-1 path B 在 cursor {cursor_key!r} "
        f"累计失败 {fails[cursor_key]} 次 ≥ {MEMORY_LIVENESS_MAX_ATTEMPTS}，"
        f"强推 last_b_check_ts 到 {force_to.isoformat(timespec='seconds')} "
        f"放弃该窗口（dead-letter）。Why: 毒窗口 liveness 兜底。"
    )
    state['last_b_check_ts'] = force_to
    state['b_extract_failures'] = {}
    return True


def _signal_check_window_start(name: str, now: datetime) -> datetime:
    """Compute the start of the SQL window for the signal-extraction cycle.

    Use the previous successful `last_check_ts` when available so long
    active sessions do not silently drop messages older than the fallback
    window. Cold-start (first run or after corrupt state) falls back to
    `now - EVIDENCE_SIGNAL_CHECK_IDLE_MINUTES * 2` — wider than a single
    idle trigger window but bounded so the initial scan is not unbounded.
    """
    state = _signal_check_state.get(name, {})
    last = state.get('last_check_ts')
    if last:
        try:
            ts = datetime.fromisoformat(last)
            # Clock-skew safety: never let cursor land in the future
            if ts <= now:
                return ts
        except (ValueError, TypeError) as e:
            # Corrupt cursor value in in-memory state (shouldn't happen —
            # we always write ISO-8601 — but stay defensive so one bad
            # character doesn't stall the signal loop). Fall through to
            # the bounded fallback window below.
            logger.debug(
                f"[SignalLoop] {name}: last_check_ts {last!r} 解析失败 ({e}), 用 fallback 窗口"
            )
    return now - timedelta(minutes=EVIDENCE_SIGNAL_CHECK_IDLE_MINUTES * 2)


async def _adispatch_evidence_signals(
    character_name: str, signals: list[dict], source: str, *, commit=None,
) -> bool:
    """Apply each signal through ReflectionEngine / PersonaManager aapply_signal.

    Delta mapping (§3.4.1 v1.2.1 weight scheme):
      source='user_fact' + reinforces → USER_FACT_REINFORCE_DELTA (indirect,
        silver; combo bonus handled inside compute_evidence_snapshot)
      source='user_fact' + negates    → USER_FACT_NEGATE_DELTA
      source='user_keyword_rebut'     → USER_KEYWORD_REBUT_DELTA (always negates)

    Defensive: unknown target_type / missing manager refs are skipped.

    Returns True if ALL signals applied successfully; False if any raised
    (`aapply_signal` raises for critical IO / event-log errors, but returns
    False silently for unknown target_id). Caller can use the return value
    to decide whether to advance its cursor (CodeRabbit PR #929 major).
    """
    all_ok = True
    for s in signals:
        if not isinstance(s, dict):
            continue
        signal_kind = s.get('signal')
        if signal_kind == 'reinforces':
            # Indirect inference (Stage-2) gets half weight; combo logic in
            # `compute_evidence_snapshot` re-inflates it past the threshold.
            delta = {'reinforcement': USER_FACT_REINFORCE_DELTA}
        elif signal_kind == 'negates':
            # keyword_rebut uses a different constant from fact-derived negates
            # only in name — both currently 1.0. Pick by source for clarity.
            if source == EVIDENCE_SOURCE_USER_KEYWORD_REBUT:
                delta = {'disputation': USER_KEYWORD_REBUT_DELTA}
            else:
                delta = {'disputation': USER_FACT_NEGATE_DELTA}
        else:
            continue

        if source == EVIDENCE_SOURCE_USER_FACT and s.get('_track_fact_vote'):
            delta['source_fact_id'] = s['source_fact_id']
            delta['source_fact_subject'] = s.get('source_fact_subject')
            if 'source_message_ids' in s:
                delta['source_message_ids'] = s['source_message_ids']
        target_type = s.get('target_type')
        target_id = s.get('target_id')
        if not target_id:
            continue

        try:
            if target_type == 'reflection':
                await runtime.reflection_engine.aapply_signal(
                    character_name, target_id, delta, source=source,
                    **({'commit': commit} if commit is not None else {}),
                )
            elif target_type == 'persona':
                entity_key = s.get('entity_key')
                if not entity_key:
                    logger.warning(
                        f"[Signal] {character_name}: persona signal 缺 entity_key，丢弃"
                    )
                    continue
                await runtime.persona_manager.aapply_signal(
                    character_name, entity_key, target_id, delta, source=source,
                    **({'commit': commit} if commit is not None else {}),
                )
            else:
                logger.warning(f"[Signal] {character_name}: 未知 target_type={target_type}")
        except Exception as e:
            # Critical failure (event_log fsync / atomic_write_json fail,
            # etc.) — flag so caller can preserve the cursor; subsequent
            # signals in this batch still attempted (best-effort).
            all_ok = False
            logger.warning(
                f"[Signal] {character_name}: aapply_signal 失败 ({target_type}/{target_id}): {e}"
            )
    return all_ok


async def _unread_messages(name: str, passage: str, messages: list) -> list:
    """Drop messages a pass on any device already read; an unreadable record skips nothing."""
    from memory.extraction_progress import unprocessed
    try:
        done = set((await runtime.fact_store.aextraction_progress(name))[passage])
    except Exception as e:
        logger.debug(f"[SignalLoop] {name}: 读取提取进度失败，本窗口不跳过: {e}")
        return messages
    return unprocessed(messages, done) if done else messages


def _organizes(name: str) -> bool:
    from memory import organizer
    return organizer.allowed(name)


async def _commit_fact_judgments(name, signals, batch_ids, *, handoff=None) -> bool | None:
    """Return True on success, None on pre-dispatch contention, False on failure.

    Only contention before the first vote can hand a complete batch back to
    the pending judge without replaying the extraction window.
    """
    from .long_term_sync import _authority, _published_organizer
    from .extraction_handoff import ExtractionDeferred
    from utils.asyncio_retirement import await_retirement
    from services.chat_sync.writer import WriterBusy
    from memory.facts._shared import awaiting_arbitration
    from memory.scopes import is_legacy_private_entry
    if not signals and not batch_ids:
        return True
    try:
        linked = (handoff.domain is not None if handoff is not None
                  else await asyncio.to_thread(_published_organizer, name) is not None)
    except Exception:
        return False  # Unreadable ownership cannot authorize a shared judgment.

    def still_organizes():
        writer = _authority()
        with writer.locked(blocking=False) if writer else nullcontext():
            try:
                return _published_organizer(name) is not None and _organizes(name)
            except OSError:
                # A memory snapshot read failure is not a fault in the chat writer.
                return False

    store = runtime.fact_store

    async def apply():
        if linked or handoff is not None:
            ready = {f['id'] for f in await store.aload_facts(name) if isinstance(f, dict)
                     and f.get('id') and is_legacy_private_entry(f)
                     and not f.get('signal_processed', True) and not awaiting_arbitration(f)}
            if not set(batch_ids) <= ready:
                return False
        if linked and any(s.get('source_fact_id') not in batch_ids for s in signals):
            return False
        # A standalone character can bind later. Its judged messages must survive the first upload too.
        votes = [dict(s, _track_fact_vote=True) if linked or (
            s.get('source_fact_id') in batch_ids and 'source_message_ids' in s) else s for s in signals]
        guard = {'commit': handoff.commit_judgment} if handoff is not None else {}
        if votes and not await _adispatch_evidence_signals(name, votes, source=EVIDENCE_SOURCE_USER_FACT, **guard):
            return False
        if batch_ids:
            await store.amark_signal_processed(name, batch_ids, **guard)
        return True

    # A snapshot can reuse fact IDs while the judge waits for settlement.
    # Recheck the original token *after* acquiring the actual commit locks.
    async with AsyncExitStack() as held:
        if linked or handoff is not None:
            await held.enter_async_context(runtime._get_settle_lock(name))
        try:
            if handoff is None:
                if linked and not await asyncio.to_thread(still_organizes):
                    return False
                return await apply()
            if store is not handoff.store or name != handoff.name:
                return False
            try:
                async with asyncio.timeout(0):
                    await held.enter_async_context(store._get_persist_alock(name))
            except TimeoutError:
                return None  # Do not hold settlement behind another fact writer.
            if not held.enter_context(runtime.lifecycle_gate.periodic_write(name)):
                return False
            try:
                await handoff.commit_judgment()
            except WriterBusy:
                return None
            return await await_retirement(apply())
        except (WriterBusy, ExtractionDeferred):
            # No processed flag on contention or stale identity. Retry from disk.
            return False


# The model answers before anything is saved, and what was not saved is asked for again. A full
# disk can stay full for days and must not cost those calls every round, so asking pauses:
# seconds, doubled each time up to the longest. Nothing but the asking stops. What waits is work
# still owed, with its place on disk like any other.
_UNSAVED_PAUSE = 60
_UNSAVED_LONGEST_PAUSE = 15 * 60
_monotonic = time.monotonic


def _is_paused(state: dict, work: str) -> bool:
    """``work`` is 'user', 'judge', 'own' (path B) or 'owed' (B's stretch from before). None holds up the others."""
    return _monotonic() < state.get('pauses', {}).get(work, (0, 0))[1]


def _pause(state: dict, work: str) -> None:
    """``state`` is the one the work began with: the name can belong to another character by now."""
    now = _monotonic()
    pause, over = state.setdefault('pauses', {}).get(work, (0, 0))
    # Failing again within the longest pause after the last one is still the same trouble.
    pause = min(2 * pause, _UNSAVED_LONGEST_PAUSE) if pause and now - over < _UNSAVED_LONGEST_PAUSE else _UNSAVED_PAUSE
    state['pauses'][work] = (pause, now + pause)


def _could_not_save(error: Exception) -> bool:
    """Whether what the model answered is lost to storage.

    Not a failure of the model, which has limits of its own, nor a synced version that arrived:
    the next round sees that before it asks.
    """
    from sqlalchemy.exc import SQLAlchemyError

    from .extraction_handoff import ExtractionDeferred, ExtractionStorageDeferred

    if isinstance(error, (FactExtractionFailed, FactEvidenceUnavailable)):
        return False
    if isinstance(error, ExtractionDeferred):
        return isinstance(error, ExtractionStorageDeferred)
    # The stores raise a RuntimeError for a file they cannot read or refuse to overwrite, and a
    # ValueError for text that cannot be encoded.
    return isinstance(error, (OSError, SQLAlchemyError, RuntimeError, ValueError))


async def _judge_pending(name: str) -> None:
    """Judge facts still waiting, without needing a conversation on this device.

    A device that does not organize the character extracts facts and leaves
    them unjudged; they reach the organizer in a snapshot and are judged here.
    """
    state = _signal_check_state.get(name, {})
    if _is_paused(state, 'judge') or not await asyncio.to_thread(_organizes, name):
        return
    try:
        from .extraction_handoff import begin_extraction
        store = runtime.fact_store
        handoff = await begin_extraction(store, name)
        signals, batch_fact_ids = await store.adetect_pending_signals(
            name,
            reflection_engine=runtime.reflection_engine,
            persona_manager=runtime.persona_manager,
            **({'handoff': handoff} if handoff else {}),
        )
        if not batch_fact_ids:
            return
        committed = await _commit_fact_judgments(name, signals, batch_fact_ids, handoff=handoff)
        if not committed:
            if committed is False:
                _pause(state, 'judge')
            return
        # The scores and the judged marks leave in one snapshot.
        if handoff is not None:
            await handoff.schedule()
        try:
            await runtime.reflection_engine.aauto_promote_stale(name)
        except Exception as e:
            logger.debug(f"[SignalLoop] {name}: auto_promote_stale 失败: {e}")
    except Exception as e:
        if _could_not_save(e):
            _pause(state, 'judge')
        logger.debug(f"[SignalLoop] {name}: 独立判分本轮跳过: {e}")


def _path_b_cold_lookback() -> timedelta:
    """How far before A's position B starts when it has no cursor yet.

    A ticks need not follow the IDLE gate cadence: the turn-count gate
    (accumulated EVIDENCE_SIGNAL_CHECK_EVERY_N_TURNS) can also trigger them, and
    sparse turns (intermittent user speech, turn intervals >> IDLE_MIN) may
    separate ticks by much more than IDLE_MIN. Estimating only N_TICKS x IDLE_MIN
    could place the start inside A's already-processed range, making B permanently
    skip earlier content, so the larger of the two cadences is used. LIMIT bounds
    prompts and Stage-1 dedup hashes prevent duplicate writes, so overshooting is safe.
    """
    ticks = max(EVIDENCE_AI_AWARE_EVERY_N_A_TICKS, EVIDENCE_SIGNAL_CHECK_EVERY_N_TURNS)
    return timedelta(minutes=ticks * EVIDENCE_SIGNAL_CHECK_IDLE_MINUTES)


class _WindowReadIncomplete(RuntimeError):
    """A window could not be read; its start must stay for the next round."""


def _hold_window(name: str, start: datetime, turns: int) -> None:
    """Keep the turn counter and the window where they are while the window cannot be read.

    Only a cold start needs its cursors set: it would otherwise slide forward with the clock.
    """
    if not review.is_character_periodic_write_admitted(name):
        return
    state = _signal_check_state.setdefault(name, {'turns_since': turns})
    if not state.get('last_check_ts'):
        state['last_check_ts'] = start.isoformat()
    if state.get('last_b_check_ts') is None:
        # Only this device reads the character's own lines, so B
        # must not start from A's last message after the wait either.
        state['last_b_check_ts'] = start - _path_b_cold_lookback()
    # B reads this window together with A. Waiting for its ordinary turn, it would hold its
    # part in memory only, until the user has talked some more.
    state['b_follows_backlog'] = True
    state['unread'] = True


async def _restore_unread_window(name: str) -> None:
    """Resume where an earlier process, or the time with strong memory off, stopped reading."""
    if not review.is_character_periodic_write_admitted(name):
        return
    state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
    state.pop('kept_since', None)
    start, own = await extraction_backlog.positions(name)
    state['kept_since'] = start
    if own is not None and own != state.get('own_kept') and 'b_owed' not in state:
        # Left by an earlier process, or from before strong memory was off. B can have a running
        # position by now, if the file could not be read at first. The two are kept apart: what
        # was said with strong memory off is not a backlog.
        state['b_owed'] = {'last_b_check_ts': own[0], 'last_a_msg_ts': own[1], 'b_follows_backlog': True}
        # Taken over once: it can stay on disk after it was read, while the file cannot be written.
        state['own_kept'] = own
        _keep_awake(state)
    last = state.get('last_check_ts')
    if start is None or last is not None and datetime.fromisoformat(last) <= start:
        return
    state['last_check_ts'] = None
    _hold_window(name, start, 1)
    _keep_awake(state)


def _keep_awake(state: dict) -> None:
    """What is known to wait must not depend on the user talking again."""
    state['turns_since'] = max(1, int(state.get('turns_since', 0) or 0))


def _path_b_is_behind(state: dict) -> bool:
    """Whether path B still has to read messages path A already passed."""
    reached, target = state.get('last_b_check_ts'), state.get('last_a_msg_ts')
    return target is not None and (reached is None or reached < target)


async def _store_unread_window(name: str) -> None:
    """Bring what is kept on disk in line with both paths after a pass."""
    state = _signal_check_state.get(name) or {}
    last = state.get('last_check_ts')
    if not last or 'kept_since' not in state:
        return
    follows, older = state.get('b_follows_backlog'), state.get('b_owed')
    behind = _path_b_is_behind(state) and state.get('last_b_check_ts') and (state.get('unread') or follows)
    own = (state['last_b_check_ts'], state['last_a_msg_ts']) if behind else None
    if older is not None:
        # One stretch is kept: both together when they touch, else the older one.
        touches = own is not None and own[0] <= older['last_a_msg_ts']
        own = (older['last_b_check_ts'], own[1] if touches else older['last_a_msg_ts'])
    if older is not None or behind and follows:
        # A can be done while B is not: it was put off or failed on the last page.
        _keep_awake(state)
    await extraction_backlog.read_up_to(
        name, datetime.fromisoformat(last), more=bool(state.get('unread')), seen=state['kept_since'],
        own=own)
    state['own_kept'] = own


async def _read_path_a_page(name: str, start: datetime, now: datetime) -> tuple[list, datetime, bool]:
    """One page of path A's window: ``(rows, next cursor, whether more rows follow)``.

    Rows stored together share one timestamp, and the window includes its start.
    A full page therefore leaves its last timestamp to the next page, which then
    reads that group whole and nothing twice. A group too large for a page is
    read in one go, or its overflow could never be reached.
    """
    async def read(*window, **limit):
        try:
            return await runtime.time_manager.aretrieve_original_by_timeframe(name, *window, strict=True, **limit)
        except Exception as e:
            # Not an empty window: taking it for one would give up a start that was kept for days.
            raise _WindowReadIncomplete(f"signal_window_unreadable: {e}") from e

    rows = await read(start, now, limit_rows=MAX_AI_AWARE_WINDOW_MSGS)
    if len(rows) < MAX_AI_AWARE_WINDOW_MSGS:
        return rows, now, False
    first, last = _coerce_db_ts(rows[0][0]), _coerce_db_ts(rows[-1][0])
    if last is None:
        return rows, now, False
    if first != last:
        return [row for row in rows if _coerce_db_ts(row[0]) != last], last, True
    # The stored value itself, since the bounds are compared as stored.
    group = await read(rows[0][0], rows[0][0])
    if len(group) < len(rows):
        raise _WindowReadIncomplete("signal_window_read_incomplete")
    return group, last + timedelta(microseconds=1), True


async def _run_path_b(name: str, state: dict) -> None:
    """Path B: AI-aware Stage-1 only (does not enter the Stage-2 evidence loop).

    Piggybacks on the path A loop, triggered once every
    ``EVIDENCE_AI_AWARE_EVERY_N_A_TICKS`` A ticks. The window's downstream boundary
    is the latest msg ts path A actually processed, guaranteeing every message B
    sees was strictly seen by A — avoiding the race where "a msg inserted into
    SQLite right after A's scan SQL finished gets grabbed by B first".

    Design points:
      1. Window = [last_b_check_ts, last_a_msg_ts]. Cold-start last_b is derived =
         last_a_msg_ts - max(N_TICKS, N_TURNS) × IDLE_MINUTES (the more
         conservative of the two A trigger cadences, covering sparse-turn cases)
      2. SQL-level LIMIT MAX_AI_AWARE_WINDOW_MSGS guards against extreme long
         windows blowing up the prompt
      3. Known-fact pool: pull facts with created_at ≥ last_b from facts.json (no
         upper bound — A's idle delay makes the latest batch of A facts'
         created_at slightly later than last_a_msg_ts; an upper bound would drop
         that whole batch), take the top MAX_KNOWN_POOL_FACTS by importance DESC
         into the prompt, so the LLM's output layer actively dedups content path A
         already extracted
      4. Persisted with default_source='ai_disclosure'; an explicit LLM source
         field takes precedence
         Note: messages fed to Stage-1 are first trimmed to the user-msg bracket
         (first user msg through last user msg, inclusive) — product thesis,
         guarding against cheap-layer pollution; leading/trailing AI fragments
         shouldn't settle as facts via path B
      5. Cursor advancement rules:
         - SQL returns 0 rows → push to last_a_msg_ts (window genuinely empty)
         - SQL returns N rows but all system/empty msgs → push to last fetched
           row ts (the unfetched tail may have content)
         - Stage-1 LLM terminal failure (aextract_facts_with_known_pool returns
           None) → cursor stays put; the next trigger retries the same window
           (fact dedup prevents double writes)
         - all other normal paths → push to last fetched row ts (< last_a_msg_ts
           when truncated)

    Differences from path A:
    - does not enter the Stage-2 evidence loop (_apersist_new_facts writes
      signal_processed=True + the source filter inside
      aextract_facts_and_detect_signals as double defense)
    - Stage-1 failures are swallowed, not raised (path A's own
      FactExtractionFailed has an independent retry path; B is supplementary and
      shouldn't block), but the cursor must be preserved — a failed window is
      retried at the next trigger, never collapsed into a silent
      "succeeded with 0 extractions" skip
    """
    last_a_msg_ts = state.get('last_a_msg_ts')
    if last_a_msg_ts is None:
        # A has never successfully processed a batch; B has no source to inspect.
        return
    # Defensive TZ normalization: _coerce_db_ts already stores naive timestamps in state,
    # protecting the main path, but externally injected state / pre-upgrade aware values can leak
    # through. All cursor and known_pool created_at comparisons below expect naive values;
    # strip timezone information again so _run_path_b is a self-contained naive-only domain (Codex P2,
    # round 8 on PR #1408, both-side cases).
    if last_a_msg_ts.tzinfo is not None:
        last_a_msg_ts = last_a_msg_ts.replace(tzinfo=None)
        state['last_a_msg_ts'] = last_a_msg_ts

    last_b = state.get('last_b_check_ts')
    if last_b is not None and last_b.tzinfo is not None:
        last_b = last_b.replace(tzinfo=None)
        state['last_b_check_ts'] = last_b
    if last_b is None:
        # Cold-start lookback: last_b is unset on B's first trigger, so estimate a start
        # (Codex P2 round-6 on PR #1408).
        last_b = last_a_msg_ts - _path_b_cold_lookback()

    if last_b >= last_a_msg_ts:
        # Empty window: B has caught up with A.
        return

    try:
        from .extraction_handoff import begin_extraction
        store = runtime.fact_store
        handoff = await begin_extraction(store, name)
        rows = await runtime.time_manager.aretrieve_original_by_timeframe(
            name, last_b, last_a_msg_ts,
            limit_rows=MAX_AI_AWARE_WINDOW_MSGS, strict=True,
        )
        if handoff is not None:
            await handoff.check_current()
    except Exception as e:
        logger.warning(f"[PathB] {name}: 读取窗口失败: {e}")
        return
    if not rows:
        # A just processed this range, so B should almost never find it empty. Ordinarily the
        # cursor stays: asking again on B's next trigger costs only a short scan (Codex P1,
        # round 5 on PR #1408). B's end of a backlog is asked for again by itself, though, and
        # must not be asked for forever once the messages are gone.
        if state.get('b_follows_backlog'):
            state['last_b_check_ts'] = last_a_msg_ts
        logger.debug(
            f"[PathB] {name}: 窗口 {last_b.isoformat(timespec='seconds')} → "
            f"{last_a_msg_ts.isoformat(timespec='seconds')} 取回 0 rows"
        )
        return

    # Parse the last row timestamp actually fetched by SQL; use it for all later cursor advances,
    # never last_a_msg_ts. The distinction matters when MAX_AI_AWARE_WINDOW_MSGS LIMIT
    # truncates the window: last_fetched_ts < last_a_msg_ts, leaving the unfetched tail
    # for the next B trigger. Advancing to last_a_msg_ts would skip that tail permanently.
    # （Codex P1 round-1 on PR #1408, P2 round-2 covers filtered-empty case）。
    last_fetched_ts = _coerce_db_ts(rows[-1][0])
    if last_fetched_ts is None:
        # Defensive fallback: if _coerce_db_ts fails, use last_a_msg_ts to avoid a stuck-cursor
        # loop. The normal path never needs this: rows[-1][0] is SQLite's timestamp string.
        last_fetched_ts = last_a_msg_ts

    # Guard against LIMIT loops within tied timestamps (Codex P2, round 3 on PR #1408):
    # aretrieve_original_by_timeframe uses inclusive BETWEEN. If more than
    # MAX_AI_AWARE_WINDOW_MSGS rows share a timestamp (e.g. bulk import or
    # store_conversation assigning one timestamp to all rows in a request), LIMIT returns
    # the earliest N rows with that timestamp. Advancing to last_fetched_ts then rereads
    # the same rows forever, permanently skipping rows after the cluster.
    # Detect LIMIT reached AND all fetched timestamps equal; advance cursor by 1 microsecond.
    # Cost: skip the cluster's tail beyond LIMIT (rare: a normal conversation
    # turn writes 2-5 rows, far below MAX_AI_AWARE_WINDOW_MSGS=200). A better fix requires
    # a composite (ts, rowid) cursor and SQL changes, too costly for this case.
    first_fetched_ts = _coerce_db_ts(rows[0][0])
    if (
        len(rows) >= MAX_AI_AWARE_WINDOW_MSGS
        and first_fetched_ts is not None
        and last_fetched_ts == first_fetched_ts
    ):
        logger.warning(
            f"[PathB] {name}: 同 ts 簇 {first_fetched_ts.isoformat(timespec='microseconds')} "
            f"行数 ≥ LIMIT ({MAX_AI_AWARE_WINDOW_MSGS})，cursor +1μs 越过避免死循环；"
            f"该 ts 簇 LIMIT 之后的 tail row 会被 skip"
        )
        last_fetched_ts = last_fetched_ts + timedelta(microseconds=1)

    read_to = last_fetched_ts
    if len(rows) < MAX_AI_AWARE_WINDOW_MSGS and state.get('b_follows_backlog'):
        # The window was read whole. Its last message can be gone by now, and stopping at
        # the last row left would keep B behind, to read that row again and again.
        read_to = last_a_msg_ts

    message_dicts = _extract_role_tagged_messages_from_rows(rows)
    if not message_dicts:
        # Only system messages / empty content: advance to last fetched, not last_a_msg_ts;
        # a truncated tail may still contain valid messages.
        state['last_b_check_ts'] = read_to
        state['b_extract_failures'] = {}
        return

    # Restrict to the user-message bracket, from first through last user message inclusive.
    # Product thesis: avoid low-value-layer pollution. Leading/trailing AI fragments (unconfirmed
    # guesses / monologues the user never answered) must not become facts.
    message_dicts = _trim_to_user_msg_bracket(message_dicts)
    if not message_dicts:
        # No user messages: deliberately skip the AI-only low-value layer. Advance the cursor
        # normally so B's next trigger does not revisit it.
        logger.debug(
            f"[PathB] {name}: 窗口 {last_b.isoformat(timespec='seconds')} → "
            f"{last_fetched_ts.isoformat(timespec='seconds')} 无 user msg bracket "
            f"(纯 AI-only 内容，product thesis 跳过)"
        )
        state['last_b_check_ts'] = read_to
        state['b_extract_failures'] = {}
        return

    from utils.llm_client import convert_to_messages
    messages = await _unread_messages(name, 'b', convert_to_messages(message_dicts))
    if not messages:
        # Another device already read this whole window; nothing is sent to the model.
        state['last_b_check_ts'] = read_to
        state['b_extract_failures'] = {}
        return

    # Known-fact pool: use facts written by path A during / after this B window as do-not-repeat hints.
    # Apply only ``created_at >= last_b``, with no upper bound (CodeRabbit on PR #1408):
    # A's idle/polling delay means facts for the just-scanned B window commonly have created_at
    # slightly later than last_a_msg_ts. An upper bound would exclude the newest entire
    # A batch, making known_pool ineffective for content A just extracted, and B more
    # likely to duplicate it. Including some later A facts is safe: known_pool
    # only guides the LLM; extra entries may suppress a few new facts at worst, while Stage-1
    # dedup hashes remain a safeguard. Take MAX_KNOWN_POOL_FACTS ordered by descending importance.
    try:
        all_facts = await runtime.fact_store.aload_facts(name)
    except Exception as e:
        logger.debug(f"[PathB] {name}: aload_facts 失败，known pool 留空: {e}")
        all_facts = []

    # Use safe_importance: legacy / manually edited facts.json can contain
    # dirty importance values like "high", None, or lists. Raw int(...) would raise
    # ValueError on every B trigger, permanently disabling path B for that
    # character (Codex P2, round 1 on PR #1408).
    from memory.facts import safe_importance
    from memory.scopes import is_legacy_private_entry

    known_pool: list[dict] = []
    for f in all_facts:
        if not isinstance(f, dict):
            continue
        # Path B extracts AI-aware facts for private chats; the known pool must contain only legacy
        # private-chat facts. Scoped group/member facts would render group content in the private Stage-1
        # prompt (cross-boundary leakage), and busy groups could fill top-N slots, suppressing
        # private-chat fact extraction.
        if not is_legacy_private_entry(f):
            continue
        created_at_raw = f.get('created_at') or ''
        try:
            # Parse full ISO timestamps including microseconds: created_at is written with datetime.now().isoformat().
            # Truncating to [:19] loses microseconds and incorrectly excludes facts whose
            # created_at == last_b + 0.x seconds from the >= last_b window (CodeRabbit on PR #1408).
            created_at = datetime.fromisoformat(created_at_raw)
        except (ValueError, TypeError):
            continue
        # Defensive handling: _apersist_new_facts writes naive datetime.now().isoformat(),
        # but import/migration paths may write timezone-aware values
        # (e.g. "...+00:00"). Comparing to naive last_b raises TypeError, causing
        # _run_path_b to fail forever for that character (Codex P1, round 7
        # on PR #1408). Treat aware values as naive for comparison: in most cases
        # they represent the same wall-clock time; timezone differences must not disable fact extraction.
        if created_at.tzinfo is not None:
            created_at = created_at.replace(tzinfo=None)
        if created_at >= last_b:
            known_pool.append(f)
    known_pool.sort(key=lambda f: -safe_importance(f))
    known_pool = known_pool[:MAX_KNOWN_POOL_FACTS]

    try:
        if handoff is not None:
            await handoff.check_current()
        persisted = await store.aextract_facts_with_known_pool(
            name, messages, known_pool,
            conversation_at=last_fetched_ts,
            **({'handoff': handoff} if handoff else {}),
        )
    except FactEvidenceUnavailable:
        persisted = None
    if persisted is None:
        # Terminal extraction failure or unavailable evidence: retain cursor and retry the window on
        # B's next trigger (fact dedup hashes prevent duplicate writes). Distinguishing None from [] is crucial:
        # treating failure as successful zero extraction would permanently skip the window (CodeRabbit / Codex
        # P1 round-2 on PR #1408）。
        #
        # Liveness fallback, symmetric with path A: repeated failures at last_b_check_ts reaching
        # MEMORY_LIVENESS_MAX_ATTEMPTS force cursor to last_fetched_ts,
        # preventing a toxic window from permanently stalling that character's AI-aware extraction.
        cursor_key = (
            last_b.isoformat(timespec='microseconds') if last_b else 'cold'
        )
        if not _stage1_path_b_bump_failure(name, state, cursor_key, read_to):
            logger.warning(
                f"[PathB] {name}: Stage-1 终态失败，保留 cursor 下次 trigger 重试 "
                f"(window={last_b.isoformat(timespec='seconds')} → "
                f"{last_fetched_ts.isoformat(timespec='seconds')})"
            )
        return
    if handoff is not None:
        await handoff.schedule()
    if persisted:
        logger.info(
            f"[PathB] {name}: AI-aware Stage-1 抽出 {len(persisted)} 条新 fact "
            f"(window={last_b.isoformat(timespec='seconds')} → "
            f"{last_fetched_ts.isoformat(timespec='seconds')}, "
            f"known_pool={len(known_pool)})"
        )

    state['last_b_check_ts'] = read_to
    # Cursor advanced: clear the path-B counter, since its old key will never be used again,
    # preventing unbounded history growth (symmetric with _signal_check_mark_done
    # clearing a_extract_failures on path A success).
    state['b_extract_failures'] = {}


async def _read_path_b_to_the_end(
    name: str, stretch: dict, owner: dict, *, one_page: bool = False,
) -> Exception | None:
    """Run path B until it is level with ``last_a_msg_ts`` or stops moving (a failure keeps its cursor).

    ``owner`` is the character's state. Once another character took over the name, the rest of
    the stretch was not said to it. Returns the error that stopped the reading, if one did.
    """
    try:
        while _signal_check_state.get(name) is owner:
            before = stretch.get('last_b_check_ts')
            await _run_path_b(name, stretch)
            if one_page or not _path_b_is_behind(stretch) or stretch.get('last_b_check_ts') in (None, before):
                break
        return None
    except Exception as e:
        # B failures must never affect A, already beyond mark_done;
        # warn only. B retries when b_tick_counter next reaches N;
        # last_b_check_ts advances its cursor only on success,
        # so failures retry the same window next time.
        logger.warning(
            f"[PathB] {name}: AI-aware Stage-1 失败 (skip 本轮，下次 B trigger 重试): {e}"
        )
        return e


async def _read_owed_path_b(name: str, state: dict) -> None:
    """The stretch left from before. It lies behind A already and needs nothing of A's round."""
    owed = state.get('b_owed')
    if owed is None or _is_paused(state, 'owed'):
        return
    await _read_path_b_to_the_end(name, owed, state)
    if _path_b_is_behind(owed):
        # Whatever stopped it: a try every round would use up the attempts of a page in minutes.
        _pause(state, 'owed')
    else:
        state.pop('b_owed', None)


async def _run_path_b_after_a(name: str, rows: list, *, more: bool, extracted: bool) -> None:
    """Run path B behind the page path A just finished, when it is B's turn.

    Ordinarily B runs after every ``EVIDENCE_AI_AWARE_EVERY_N_A_TICKS`` windows A
    extracted from. A backlog read in pages takes B along, its last page and pages
    another device already read for A (``extracted=False``) included: once A is done
    nothing would wake B until the user talks some more. A page without user speech
    never gets here: what the user did not engage with is not B's business either.
    """
    state = _signal_check_state.setdefault(
        name, {'turns_since': 0, 'last_check_ts': None},
    )
    await _read_owed_path_b(name, state)

    follows = more or state.get('b_follows_backlog', False)
    if not (extracted or follows):
        return
    if not rows and not _path_b_is_behind(state):
        state['b_follows_backlog'] = False
        return

    # Record A's latest actually processed message timestamp as path B's downstream boundary.
    # Rows are already ORDER BY ts ASC, making the final row the latest within the window.
    # Use actual message timestamps rather than wall-clock now so B sees only
    # messages A already inspected, avoiding B processing messages inserted into
    # SQLite after A's SQL scan finished.
    last_msg_ts = _coerce_db_ts(rows[-1][0]) if rows else None
    if last_msg_ts is not None:
        state['last_a_msg_ts'] = last_msg_ts
        if follows and state.get('last_b_check_ts') is None:
            state['last_b_check_ts'] = (_coerce_db_ts(rows[0][0]) or last_msg_ts) - _path_b_cold_lookback()

    if extracted:
        state['b_tick_counter'] = state.get('b_tick_counter', 0) + 1
    if not follows and state['b_tick_counter'] < EVIDENCE_AI_AWARE_EVERY_N_A_TICKS:
        return
    if not _is_paused(state, 'own'):
        state['b_tick_counter'] = 0
        error = await _read_path_b_to_the_end(name, state, state, one_page=more or not follows)
        if error is not None and _could_not_save(error):
            _pause(state, 'own')
    if _is_paused(state, 'own'):
        # It was B's turn and nothing is saved. Owed like a backlog, it is kept on disk and read
        # after the pause even if the user says nothing more.
        follows = True
        if state.get('last_b_check_ts') is None and state.get('last_a_msg_ts') is not None:
            state['last_b_check_ts'] = state['last_a_msg_ts'] - _path_b_cold_lookback()
    state['b_follows_backlog'] = more or (follows and _path_b_is_behind(state))


async def _catch_up_with_strong_memory_off(name: str, now: datetime) -> None:
    """Read one page of what a waiting synced version kept from the per-turn extraction.

    Like that extraction this is Stage-1 over the user's own words only. Messages
    any device already read are left out, so turns extracted since are not repeated.
    """
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from utils.llm_client import convert_to_messages

    from .extraction_handoff import begin_extraction

    start, _own = await extraction_backlog.positions(name)
    state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
    if start is None or _is_paused(state, 'user') or not await outbox_infra._cache_index_ready(name):
        return
    store = runtime.fact_store
    handoff = await begin_extraction(store, name)
    rows, read_end, more = await _read_path_a_page(name, start, now)
    if handoff is not None:
        await handoff.check_current()
    said = [row for row in _extract_role_tagged_messages_from_rows(rows) if row['type'] == 'human']
    messages = await _unread_messages(name, 'a', convert_to_messages(said)) if said else []
    try:
        if messages:
            try:
                await store.extract_facts(
                    messages, name, conversation_at=_coerce_db_ts(rows[-1][0]), fail_closed=True,
                    **({'handoff': handoff} if handoff else {}),
                )
            except (FactExtractionFailed, FactEvidenceUnavailable) as e:
                page, failures = state.get('catch_up_failures') or (None, 0)
                failures = failures + 1 if page == start else 1
                state['catch_up_failures'] = (start, failures)
                if failures < MEMORY_LIVENESS_MAX_ATTEMPTS:
                    logger.debug(f"[SignalLoop] {name}: 关态补读失败，保留起点下轮重试: {e}")
                    return
                # Same liveness rule as path A: one page the model cannot read must not block the rest.
                logger.warning(f"[SignalLoop] {name}: 关态补读累计失败 {failures} 次，放弃这一页")
            else:
                if handoff is not None:
                    await handoff.schedule()
        await extraction_backlog.read_up_to(name, read_end, more=more, seen=start)
    except Exception as e:
        # The result or the new start could not be saved. The page is not given up.
        if _could_not_save(e):
            _pause(state, 'user')
        raise
    state.pop('catch_up_failures', None)


async def _sleep(delay: float) -> None:
    await asyncio.sleep(delay)


async def _periodic_signal_extraction_loop(*, single_tick: bool = False):
    """Polls every EVIDENCE_SIGNAL_CHECK_INTERVAL_SECONDS; when the trigger condition is
    met, runs Stage-1 + Stage-2 + signal dispatch for each neko (RFC §3.4.3).

    First run delayed by _INITIAL_DELAY_SIGNAL seconds (staggered against the other background loops).
    """
    async def _tick() -> None:
        # Strong memory disabled: stop Stage-1 + Stage-2 evidence extraction entirely. These are
        # evidence-RFC's largest token costs (polling every 40s, with two LLM calls
        # on trigger and thinking enabled in Stage-2). evidence_score then stops changing;
        # confirmed/promoted transitions use the time-driven fallback.
        #
        # While disabled, advance last_check_ts to now (same rationale as rebuttal), avoiding
        # loading all disabled-period user messages as backlog into Stage-1 + Stage-2 on re-enable.
        if not await gates._ais_powerful_memory_enabled():
            try:
                character_data = await runtime._config_manager.aload_characters()
                catgirl_names = list(character_data.get('猫娘', {}).keys())
                cursor_now = datetime.now()
                # Strong memory can be turned on while the catch-up waits for the model. Turns
                # recorded after this moment then belong to the ordinary rounds, as below.
                turns = {name: int(_signal_check_state.get(name, {}).get('turns_since', 0) or 0)
                         for name in catgirl_names}
                for name in catgirl_names:
                    # A fenced name keeps its cursor. If the rename / delete rolls back
                    # and strong memory is turned on before the next round, the first
                    # round catches up on the whole disabled-period backlog (rare, accepted).
                    if not review.is_character_periodic_write_admitted(name):
                        continue
                    try:
                        await _run_signal_check_with_character_locale(
                            name, lambda n: _catch_up_with_strong_memory_off(n, cursor_now))
                    except Exception as e:
                        # Still waiting, or a storage failure: the start is kept for the next round.
                        logger.debug(f"[SignalLoop] {name}: 关态补读推迟: {e}")
                    try:
                        _signal_check_mark_done(name, cursor_now, processed_turns=turns[name])
                        # Neither may path B take this time for a backlog. What it owed from
                        # before is on disk and comes back with strong memory.
                        for key in ('last_b_check_ts', 'last_a_msg_ts', 'b_follows_backlog', 'b_owed', 'own_kept'):
                            _signal_check_state.get(name, {}).pop(key, None)
                    except Exception as cursor_e:
                        # A single character's last_check_ts update failure is nonfatal: retry next round,
                        # for the same reasons as the rebuttal path.
                        logger.debug(
                            f"[SignalLoop] {name}: 关态 cursor 推进失败: {cursor_e}"
                        )
            except Exception as e:
                logger.debug(f"[SignalLoop] 关态 cursor 推进 batch 失败: {e}")
            return

        try:
            character_data = await runtime._config_manager.aload_characters()
            catgirl_names = list(character_data.get('猫娘', {}).keys())
        except Exception as e:
            logger.debug(f"[SignalLoop] 加载角色列表失败: {e}")
            return

        for name in catgirl_names:
            try:
                await _restore_unread_window(name)
            except Exception as e:
                logger.debug(f"[SignalLoop] {name}: 读取未读起点失败: {e}")

        now = datetime.now()
        # Snapshot counters in the same event-loop turn as the SQL window end.
        # A user turn recorded after this point falls outside ``now`` and must
        # remain pending when the awaited extraction pass eventually completes.
        processed_turns_by_name = {
            name: int(
                _signal_check_state.get(name, {}).get('turns_since', 0) or 0
            )
            for name in catgirl_names
        }

        async def _signal_check_one(name: str):
            if not review.is_character_periodic_write_admitted(name):
                return None
            state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})
            result = await _run_signal_check_with_character_locale(
                name,
                _signal_check_one_with_locale,
            )
            try:
                await _store_unread_window(name)
            except Exception as e:
                if _could_not_save(e) and not _is_paused(state, 'user'):
                    # The next round starts again from what is on disk, with what was read just now.
                    _pause(state, 'user')
                logger.debug(f"[SignalLoop] {name}: 保存未读起点失败，下轮重试: {e}")
            return result

        async def _signal_check_one_with_locale(name: str):
            """Stage-1 + Stage-2 + signal dispatch for a single character. Characters are
            mutually independent (per-char event_log lock / files); the outer gather runs
            them in parallel. A failure doesn't block other characters."""
            from .extraction_handoff import ExtractionDeferred, ExtractionOwnerChanged, begin_extraction
            start_time, processed_turns, asked = None, 0, None
            state = _signal_check_state.setdefault(name, {'turns_since': 0, 'last_check_ts': None})

            def _keep_unsaved_window():
                # Only its votes failed: read once more without judging, the window gets through.
                _pause(state, asked)
                if _signal_check_state.get(name) is state:
                    _hold_window(name, start_time, processed_turns)

            try:
                if not _signal_check_should_run(name, now):
                    # No conversation here to extract from; facts another device
                    # extracted may still be waiting for this device to judge them.
                    await _judge_pending(name)
                    return
                processed_turns = processed_turns_by_name.get(name, 0)
                # Window start: prefer the last successful check timestamp (cursor semantics), avoiding
                # permanent skips of messages older than 10 minutes in long chats (section 3.4.3 cursor advancement).
                # Fall back to IDLE_MINUTES*2 on cold start / missing cursor.
                start_time = _signal_check_window_start(name, now)

                if not await outbox_infra._cache_index_ready(name):
                    _hold_window(name, start_time, processed_turns)
                    return
                store = runtime.fact_store
                handoff = await begin_extraction(store, name)
                # A backlog of days in one prompt would trim every message to a few
                # characters and still mark them all as read. Read it page by page.
                rows, read_end, more = await _read_path_a_page(name, start_time, now)
                if handoff is not None:
                    await handoff.check_current()
                if more:
                    # The turns still pending are what starts the next round.
                    processed_turns = 0
                if not rows:
                    _signal_check_mark_done(
                        name, read_end, processed_turns=processed_turns, more=more,
                    )
                    await _judge_pending(name)
                    # Nothing new, but B can still owe the end of a backlog.
                    await _run_path_b_after_a(name, rows, more=more, extracted=False)
                    return
                user_msgs_text = _extract_user_messages_from_rows(rows)
                if not user_msgs_text:
                    # No user messages: purely proactive / AI monologue / tool
                    # turns. Deliberately exclude these from memory:
                    # 1. Path A needs user speech as the source for user_observation facts.
                    # 2. Path B collects AI self-disclosure only in windows with user engagement
                    #    too (B piggybacks A rather than running independently).
                    # Design principle: user disengagement means low-value content (the "90% carefree"
                    # product thesis), which must not automatically become facts and pollute memory.
                    # Advance cursor and reset counters normally so the next window containing user messages
                    # enters the normal A+B flow directly.
                    _signal_check_mark_done(
                        name, read_end, processed_turns=processed_turns, more=more,
                    )
                    await _judge_pending(name)
                    return

                # Build BaseMessage-like structures for extract_facts.
                from utils.llm_client import convert_to_messages
                message_dicts = [row for row in _extract_role_tagged_messages_from_rows(rows) if row['type'] == 'human']
                # convert_to_messages accepts only lists, no JSON decoding (contract since PR #547).
                # The previous json.dumps hit isinstance(data, list)==False and returned [] directly,
                # giving messages=[] and an empty _format_conversation output. The Stage-1 prompt
                # then had no conversation text, so the LLM correctly
                # returned [], silently skipping all fact extraction and subsequent Stage-2 evidence work.
                messages = await _unread_messages(name, 'a', convert_to_messages(message_dicts))
                if not messages:
                    # Another device already read every message here: advance like a
                    # window without user speech, without a model call.
                    _signal_check_mark_done(
                        name, read_end, processed_turns=processed_turns, more=more,
                    )
                    await _judge_pending(name)
                    await _run_path_b_after_a(name, rows, more=more, extracted=False)
                    return
                if _is_paused(state, 'user'):
                    # Neither of these waits for this window to be read.
                    await _judge_pending(name)
                    await _read_owed_path_b(name, state)
                    return

                try:
                    # Judging takes every fact still waiting, also those whose votes are paused.
                    judge = not _is_paused(state, 'judge') and await asyncio.to_thread(_organizes, name)
                    if handoff is not None:
                        await handoff.check_current()
                    batch_subjects = {}
                    asked = 'user'
                    persisted, signals, batch_fact_ids = await store.aextract_facts_and_detect_signals(
                        name, messages,
                        **({'handoff': handoff, 'batch_subjects': batch_subjects} if handoff else {}),
                        reflection_engine=runtime.reflection_engine,
                        persona_manager=runtime.persona_manager,
                        # The window may be a retry of an old one; pinned
                        # entries are dated by its latest message.
                        conversation_at=_coerce_db_ts(rows[-1][0]),
                        # Extraction is every device's job; judging is the organizer's.
                        judge=judge,
                    )
                except (FactExtractionFailed, FactEvidenceUnavailable) as e:
                    # Stage-1 terminal failure — cursor NOT advanced, next
                    # cycle retries the same message window (§3.4.3)。
                    # Liveness fallback: repeated failures for one window reaching MEMORY_LIVENESS
                    # _MAX_ATTEMPTS force cursor to now, preventing a toxic window from
                    # permanently stalling the fact pipeline.
                    state = _signal_check_state.setdefault(
                        name, {'turns_since': 0, 'last_check_ts': None},
                    )
                    # CodeRabbit: use start_time as the key, not the literal 'cold'.
                    # A literal 'cold' combines failures across all cold-start rounds in one bucket;
                    # its Nth failure advances cursor to the current now, dead-lettering
                    # valid messages arriving during that time too. Use start_time, the current
                    # window's start: with a stable cursor, start_time == cursor
                    # (_signal_check_window_start returns cursor directly); on cold start,
                    # start_time is now - IDLE_MINUTES*2 and changes every round,
                    # so unrelated cold-start failures cannot be incorrectly combined for dead-lettering.
                    cursor_key = start_time.isoformat(timespec='microseconds')
                    if not _stage1_path_a_bump_failure(
                        name,
                        state,
                        cursor_key,
                        read_end,
                        processed_turns=processed_turns,
                        more=more,
                    ):
                        logger.warning(
                            f"[SignalLoop] {name}: Stage-1 失败保留 cursor 重试: {e}"
                        )
                    return

                if handoff is not None:
                    await handoff.check_current()
                if batch_fact_ids:
                    asked = 'judge'
                dispatch_ok = await _commit_fact_judgments(name, signals, batch_fact_ids, handoff=handoff)
                # Share extraction progress even when judging must be retried.
                if handoff is not None:
                    await handoff.schedule()
                if dispatch_ok is None:
                    # Outside settlement, verify the batch can be picked up by
                    # _judge_pending. A concurrent writer can roll back cached
                    # rows. Local messages may have no shared progress IDs.
                    if (handoff is None or any(s.get('source_fact_id') not in batch_subjects for s in signals)
                            or not await store.ajudgments_pending_on_disk(name, batch_fact_ids, batch_subjects)):
                        return
                    await handoff.check_current()
                elif not dispatch_ok:
                    # Stale identity, partial dispatch or storage failure: keep the window.
                    _keep_unsaved_window()
                    logger.warning(
                        f"[SignalLoop] {name}: dispatch 有失败，保留 cursor 下轮重试"
                    )
                    return
                else:
                    # Promote only after dispatch. A deferred batch promotes on its own retry.
                    try:
                        await runtime.reflection_engine.aauto_promote_stale(name)
                    except Exception as e:
                        logger.debug(f"[SignalLoop] {name}: auto_promote_stale 失败: {e}")

                _signal_check_mark_done(
                    name, read_end, processed_turns=processed_turns, more=more,
                )
                asked = None

                await _run_path_b_after_a(name, rows, more=more, extracted=True)
            except Exception as e:
                waits = isinstance(e, (ExtractionDeferred, _WindowReadIncomplete))
                if asked and _could_not_save(e):
                    _keep_unsaved_window()
                elif waits and not isinstance(e, ExtractionOwnerChanged) and start_time is not None:
                    # A synced version arrived, before the read or during the model call, and can
                    # wait days for the user's answer. Nothing was kept, so read again from here.
                    _hold_window(name, start_time, processed_turns)
                logger.debug(f"[SignalLoop] {name}: 处理失败: {e}")

        if catgirl_names:
            await asyncio.gather(
                *(_signal_check_one(name) for name in catgirl_names),
                return_exceptions=True,
            )

    if single_tick:
        await _tick()
        return
    await default_loop_scheduler.run_loop("signal_extraction", tick_override=_tick)


default_loop_scheduler.register(
    PollingLoopSpec(
        name="signal_extraction",
        tick=lambda: _periodic_signal_extraction_loop(single_tick=True),
        initial_delay=lambda: _INITIAL_DELAY_SIGNAL,
        interval=lambda: EVIDENCE_SIGNAL_CHECK_INTERVAL_SECONDS,
        sleep_fn=_sleep,
        log_tag="SignalLoop",
        loop_factory=lambda: _periodic_signal_extraction_loop(),
    ),
    replace=True,
)


# ── memory-evidence-rfc §3.4.5: negative-keyword hook helpers ───────

# Decision reading (D16): every observation whose choice probability reaches
# this is a target, at most NEGATIVE_TARGET_DECISION_MAX_PICKS of them.
NEGATIVE_TARGET_DECISION_THRESHOLD = 0.7
# The probabilities of one choice add up to 1, so at this threshold at most one
# observation passes; the cap is the evaluated reading's (k=3) and only a guard.
NEGATIVE_TARGET_DECISION_MAX_PICKS = 3
NEGATIVE_TARGET_DECISION_TIMEOUT_SECONDS = 8.0
# Tokens of an observation's text shown in its option (the state shows more).
_NEGATIVE_TARGET_OPTION_MAX_TOKENS = 40


def _negative_target_decision_question(user_messages: list[str], observations: list[dict]):
    """The state, the ``target`` question and the observation behind each option key."""
    from config import (
        DECISION_STATE_MAX_TOKENS,
        EVIDENCE_PER_OBSERVATION_MAX_TOKENS,
        NEGATIVE_KEYWORD_CHECK_CONTEXT_ITEMS,
    )
    from config.prompts.prompts_directives import (
        NEGATIVE_TARGET_DECISION_HEADERS,
        NEGATIVE_TARGET_DECISION_INSTRUCTIONS,
        NEGATIVE_TARGET_DECISION_NONE,
    )
    from utils.decision_client import ChoiceQuestion
    from utils.tokenize import count_tokens, truncate_head_tail_tokens, truncate_to_tokens

    msgs = "\n".join(user_messages[-NEGATIVE_KEYWORD_CHECK_CONTEXT_ITEMS:])
    budget = max(256, DECISION_STATE_MAX_TOKENS // 4)
    msgs = truncate_head_tail_tokens(msgs, budget // 3, budget - budget // 3)
    h_user, h_obs = NEGATIVE_TARGET_DECISION_HEADERS
    header = f"{h_user}\n{msgs}\n\n{h_obs}\n"
    avail = max(1, DECISION_STATE_MAX_TOKENS - count_tokens(header) - 64)
    lines: list[str] = []
    picked: list[tuple[dict, str]] = []
    used = 0
    for obs in observations:
        text = truncate_to_tokens(obs.get('text', '') or '', EVIDENCE_PER_OBSERVATION_MAX_TOKENS)
        line = f"[{obs['id']}] {text}"
        cost = count_tokens(line) + 1
        if used + cost > avail:
            if not lines:
                lines.append(truncate_to_tokens(line, avail))
                picked.append((obs, text))
            break
        lines.append(line)
        picked.append((obs, text))
        used += cost
    criteria = {"none": NEGATIVE_TARGET_DECISION_NONE}
    by_key: dict[str, dict] = {}
    for i, (obs, text) in enumerate(picked):
        key = f"o{i + 1}"
        criteria[key] = f"observation [{obs['id']}]: {truncate_to_tokens(text, _NEGATIVE_TARGET_OPTION_MAX_TOKENS)}"
        by_key[key] = obs
    question = ChoiceQuestion(instructions=NEGATIVE_TARGET_DECISION_INSTRUCTIONS, criteria=criteria)
    return header + "\n".join(lines), {"target": question}, by_key


async def _adecide_negative_targets(
    character_name: str, user_messages: list[str], observations: list[dict],
) -> list[dict] | None:
    """The observations the pushback targets, by decision question; ``None`` to use the chat prompt."""
    try:
        from utils.decision_client import ask_site_questions
        from utils.decision_client.routing import SITE_NEGATIVE_KEYWORDS

        state, questions, by_key = _negative_target_decision_question(user_messages, observations)
        answers = await ask_site_questions(
            SITE_NEGATIVE_KEYWORDS,
            state=state,
            questions=questions,
            chat_config=None,
            rehost=False,  # multi-target: the rehost reading did not hold up (D24)
            timeout=NEGATIVE_TARGET_DECISION_TIMEOUT_SECONDS,
            call_type="memory_negative_target_check",
        )
    except Exception as e:
        logger.debug(f"[NegKW] {character_name}: 决策判定跳过: {type(e).__name__}")
        return None
    if not answers:
        return None
    answer = answers.get("target")
    probs = dict(getattr(answer, "probabilities", None) or {})
    if not probs:
        # A choice without probabilities cannot pass a threshold: ask the chat prompt.
        return None
    ranked = sorted(
        ((float(p), key) for key, p in probs.items()
         if key in by_key and p is not None and float(p) >= NEGATIVE_TARGET_DECISION_THRESHOLD),
        reverse=True,
    )
    return [by_key[key] for _, key in ranked[:NEGATIVE_TARGET_DECISION_MAX_PICKS]]


async def _amaybe_trigger_negative_keyword_hook(
    character_name: str, user_messages: list[str], lang: str,
) -> None:
    """If any user message hits NEGATIVE_KEYWORDS_I18N, fire the async LLM
    target-check and dispatch disputation signals. Non-blocking for the
    calling conversation path."""
    if not user_messages:
        return
    hit = any(scan_negative_keywords(m, lang) for m in user_messages)
    if not hit:
        return

    # Assemble observation pool (§3.4.5 prompt inputs)
    try:
        observations = await runtime.fact_store._aload_signal_targets(
            character_name,
            reflection_engine=runtime.reflection_engine,
            persona_manager=runtime.persona_manager,
        )
    except Exception as e:
        logger.debug(f"[NegKW] {character_name}: 观察集加载失败: {e}")
        return
    if not observations:
        return

    # Vendors with a native decision model ask one decision question; every
    # other vendor, and every miss, asks the chat prompt below (D16, D27).
    decided = await _adecide_negative_targets(character_name, user_messages, observations)
    if decided is not None:
        signals = [
            {
                'signal': 'negates',
                'target_type': obs['target_type'],
                'target_id': obs['raw_id'],
                'entity_key': obs.get('entity_key'),
            }
            for obs in decided
        ]
        if signals:
            await _adispatch_evidence_signals(
                character_name, signals, source=EVIDENCE_SOURCE_USER_KEYWORD_REBUT,
            )
            logger.info(
                f"[NegKW] {character_name}: 关键词触发 {len(signals)} 个 disputation 信号（决策）"
            )
        return

    from config import (
        NEGATIVE_KEYWORD_CHECK_CONTEXT_ITEMS,
        EVIDENCE_PER_OBSERVATION_MAX_TOKENS,
        EVIDENCE_OBSERVATIONS_TOTAL_MAX_TOKENS,
    )
    from utils.tokenize import truncate_to_tokens
    user_msg_text = "\n".join(user_messages[-NEGATIVE_KEYWORD_CHECK_CONTEXT_ITEMS:])
    obs_text = "\n".join(
        f"[{o['id']}] {truncate_to_tokens(o.get('text', '') or '', EVIDENCE_PER_OBSERVATION_MAX_TOKENS)}"
        for o in observations
    )
    obs_text = truncate_to_tokens(obs_text, EVIDENCE_OBSERVATIONS_TOTAL_MAX_TOKENS)
    prompt = get_negative_target_check_prompt(lang) \
        .replace('{USER_MESSAGES}', user_msg_text) \
        .replace('{OBSERVATIONS}', obs_text)

    parsed = await runtime.fact_store._allm_call_with_retries(
        prompt, character_name,
        tier=EVIDENCE_NEGATIVE_TARGET_MODEL_TIER,
        call_type="memory_negative_target_check",
        max_retries=2,
    )
    if parsed is None or not isinstance(parsed, dict):
        return
    targets = parsed.get('targets', [])
    if not isinstance(targets, list) or not targets:
        return

    # Validate + deduplicate + dispatch (same defensive filter as Stage-2)
    valid_ids = {o['id']: o for o in observations}
    seen_target_ids: set[str] = set()
    signals: list[dict] = []
    for t in targets:
        if not isinstance(t, dict):
            continue
        tid = t.get('target_id')
        if not tid:
            continue
        # Accept raw or prefixed id
        full_id = tid if tid in valid_ids else next(
            (vid for vid in valid_ids if vid.endswith(f".{tid}")), None,
        )
        if full_id is None:
            logger.warning(f"[NegKW] {character_name}: 未知 target_id={tid}, 丢弃")
            continue
        if full_id in seen_target_ids:
            continue
        seen_target_ids.add(full_id)
        obs = valid_ids[full_id]
        signals.append({
            'signal': 'negates',
            'target_type': obs['target_type'],
            'target_id': obs['raw_id'],
            'entity_key': obs.get('entity_key'),
        })

    if signals:
        # Negative-keyword hook is inline with conversation turn — no cursor
        # to preserve on dispatch failure; best-effort fire-and-forget.
        await _adispatch_evidence_signals(
            character_name, signals, source=EVIDENCE_SOURCE_USER_KEYWORD_REBUT,
        )
        logger.info(
            f"[NegKW] {character_name}: 关键词触发 {len(signals)} 个 disputation 信号"
        )
