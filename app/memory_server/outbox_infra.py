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

"""Generic outbox handler registry + replay infrastructure (P1.c).

Op-type handlers are registered by their owning modules (see ``post_turn``);
``_run_outbox_op`` executes one op with the dead-letter liveness fallback and
``_replay_pending_outbox`` re-runs unfinished ops at startup.
``_replay_semaphore`` is rebound lazily (it is event-loop bound), so access
it as ``outbox_infra._replay_semaphore`` -- a from-import snapshot goes
stale; tests monkeypatch it on this module.
"""

import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
from typing import Awaitable, Callable
from weakref import WeakValueDictionary

from fastapi import HTTPException

from memory.outbox import OP_PERSIST_PROMPT_LOCALE, OP_POST_TURN_SIGNALS, OP_REPAIR_CACHE_INDEX

from . import runtime
from ._shared import logger, validate_character_name_param


# ── Outbox handler registry + replay (P1.c) ────────────────────────

# op_type -> async handler(name: str, payload: dict) -> None. Handlers must be idempotent.
OutboxHandler = Callable[[str, dict], Awaitable[None]]
_OUTBOX_HANDLERS: dict[str, OutboxHandler] = {}


class OutboxDeferred(Exception):
    """Leave an operation pending without recording a failure or a completion."""


# Current durable outbox op_id bound per asyncio task so idempotent side effects
# can deduplicate replays without altering the OutboxHandler(name, payload) signature.
_CURRENT_OUTBOX_OP_ID: ContextVar[str | None] = ContextVar(
    "_current_outbox_op_id", default=None,
)


def get_current_outbox_op_id() -> str | None:
    """Return the active durable outbox op_id inside an outbox handler, if any."""
    return _CURRENT_OUTBOX_OP_ID.get()

# Startup replay fan-out concurrency limit prevents outbox floods after 24-hour downtime from overwhelming LLM backends.
_REPLAY_CONCURRENCY = 2
_replay_semaphore: asyncio.Semaphore | None = None  # Construct lazily, bound to the event loop.
_outbox_schedule_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_pending_outbox_enqueues: dict[str, set[asyncio.Event]] = {}
_running_outbox_ops: dict[str, set[str]] = {}


@dataclass
class _VolatileCacheRepair:
    """Work survives cancellation of its worker during a reversible publication hold."""

    identity: tuple[object | None, int | None]
    payload: dict
    task: asyncio.Task | None = None
    attempts: int = 0


_volatile_cache_repairs: dict[tuple[str, str, str], _VolatileCacheRepair] = {}
# Only rescan a ledger on a periodic tick after a failed index write or
# recovery scan. The normal path must not reread the whole conversation log.
_index_backlogs: set[str] = set()
_resumed_outbox_fences: WeakValueDictionary[str, asyncio.Event] = WeakValueDictionary()


def _outbox_schedule_lock(name: str) -> asyncio.Lock:
    """Keep new enqueues and other scans out of a replay's ledger snapshot."""
    lock = _outbox_schedule_locks.get(name)
    if lock is None:
        lock = asyncio.Lock()
        _outbox_schedule_locks[name] = lock
    return lock


@asynccontextmanager
async def _outbox_enqueue(name: str) -> AsyncIterator[None]:
    """Register a live append until its task is visible to replay."""
    complete = asyncio.Event()
    async with _outbox_schedule_lock(name):
        enqueues = _pending_outbox_enqueues.setdefault(name, set())
        enqueues.add(complete)
    try:
        # The append goes through the outbox's own file lock. Concurrent live
        # enqueues can finish in either order.
        yield
    finally:
        enqueues.remove(complete)
        if not enqueues:
            _pending_outbox_enqueues.pop(name)
        complete.set()


def _spawn_outbox_op(
    name: str, op_id: str, operation: Coroutine[None, None, None],
) -> asyncio.Task:
    """Spawn a durable operation during a live enqueue or replay scan."""
    from . import post_turn

    task = post_turn._track_character_post_turn_task(
        name, runtime._spawn_background_task(operation),
    )
    running = _running_outbox_ops.setdefault(name, set())
    running.add(op_id)

    def discard(_task: asyncio.Task) -> None:
        running.discard(op_id)
        if not running:
            _running_outbox_ops.pop(name, None)

    task.add_done_callback(discard)
    return task


def register_outbox_handler(op_type: str, handler: OutboxHandler) -> None:
    _OUTBOX_HANDLERS[op_type] = handler


async def _enqueue_outbox_op(name: str, op_type: str, payload: dict) -> asyncio.Task | None:
    """An append failure needs a fallback. A dispatch failure already has a replay record."""
    async with _outbox_enqueue(name):
        try:
            op_id = await runtime.outbox.aappend_pending(name, op_type, payload)
        except Exception:
            if op_type != OP_POST_TURN_SIGNALS or not payload.get("uid"):
                raise
            # A failed flush/close can still leave a complete pending row.
            # Reuse it while replay is fenced, before starting a second copy
            # in memory. Identical messages on different turns have distinct uids.
            for pending in await runtime.outbox.apending_ops(name):
                body = pending.get("payload")
                if pending.get("type") == op_type and isinstance(body, dict) and body.get("uid") == payload["uid"]:
                    op_id = pending["op_id"]
                    break
            else:
                raise
        if op_type == OP_REPAIR_CACHE_INDEX:
            _index_backlogs.add(name)
        op = {"op_id": op_id, "type": op_type, "payload": payload}
        operation = _run_outbox_op(name, op)
        try:
            return _spawn_outbox_op(name, op_id, operation)
        except Exception as exc:
            operation.close()
            logger.warning("[Outbox] %s/%s 派发失败，保留待重放记录: %s", name, op_type, type(exc).__name__)
            return None


async def _run_outbox_op(name: str, op: dict, sem: asyncio.Semaphore | None = None) -> None:
    """Run a single outbox op and append_done on success. On failure it stays pending and is replayed at the next startup.

    `sem`: the startup replay path passes a shared Semaphore to limit LLM fan-out;
    the everyday single-spawn path passes None for no throttling.

    Liveness fallback (Site 7): on handler failure, append_attempt records one
    failure line. If the cumulative attempt count for the same op_id (including
    this one) is >= ``MEMORY_LIVENESS_MAX_ATTEMPTS``, append_done is written as a
    dead-letter, abandoning the op + WARN. Otherwise a poison op (payload makes the
    handler raise permanently, e.g. LLM safety filter / permanent parse failure)
    would re-run on every restart and never leave pending → ``compact`` blocked
    forever → outbox.ndjson grows linearly. ``op.get('_attempt_count', 0)`` comes
    from the accumulation during the ``pending_ops`` scan; on the everyday spawn
    path the op is constructed ad hoc without this field and starts from 0 (first
    failure → attempt=1, far below N, normally stays pending for replay at
    restart).
    """
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    op_id = op.get('op_id')
    op_type = op.get('type')
    payload = op.get('payload') or {}
    from memory.facts import safe_int_field
    prior_attempts = safe_int_field(op, '_attempt_count')
    handler = _OUTBOX_HANDLERS.get(op_type)
    if handler is None:
        logger.warning(f"[Outbox] {name}: 未注册的 op type {op_type}, 跳过 {op_id}")
        return

    # CodeRabbit: for ops already at the dead-letter threshold, append done directly without rerunning the handler.
    # Edge case: a previous ``aappend_attempt`` raised _attempt_count to N successfully, but
    # subsequent ``aappend_done`` failed transiently, leaving the op pending;
    # restart replay sees _attempt_count=N and reruns the handler, fails, then attempts done again.
    # For idempotent handlers this wastes a call; nonidempotent ones violate the required but unenforced outbox contract
    # and duplicate side effects. Short-circuit at entry to guarantee no execution after reaching the threshold.
    if prior_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS:
        logger.warning(
            f"[Outbox] {name}/{op_type}/{op_id}: 进入时已达 dead-letter 阈值 "
            f"({prior_attempts}/{MEMORY_LIVENESS_MAX_ATTEMPTS})，跳过 handler "
            f"直接补写 done。Why: 上一轮 append_done 可能 IO 失败留 pending，"
            f"避免毒 op 重复执行 + 副作用重放。"
        )
        try:
            await runtime.outbox.aappend_done(name, op_id)
        except Exception as de:
            logger.warning(
                f"[Outbox] {name}/{op_type}/{op_id}: dead-letter "
                f"append_done 仍失败（保持 pending 等下次重放再补 done）: {de}"
            )
        return

    acquired = False
    if sem is not None:
        await sem.acquire()
        acquired = True
    try:
        try:
            op_token = _CURRENT_OUTBOX_OP_ID.set(str(op_id) if op_id else None)
            try:
                await handler(name, payload)
            finally:
                _CURRENT_OUTBOX_OP_ID.reset(op_token)
        except OutboxDeferred:
            return
        except Exception as e:
            try:
                await runtime.outbox.aappend_attempt(name, op_id)
                attempt_persisted = True
            except Exception as ae:
                attempt_persisted = False
                logger.warning(
                    f"[Outbox] {name}/{op_type}/{op_id}: append_attempt 失败: {ae}"
                )

            # Codex P1: never trigger dead-letter from an unpersisted increment.
            # If aappend_attempt fails but aappend_done then succeeds,
            # restart sees only prior_attempts attempt rows plus one done row;
            # the op is permanently lost despite disk state showing done after N-1 failures, violating the requirement
            # to give up only after >= N failures. If attempt persistence fails, treat this failure as transient:
            # retain pending so the next retry naturally writes another attempt, without entering dead-letter
            # evaluation.
            if not attempt_persisted:
                logger.warning(
                    f"[Outbox] {name}/{op_type}/{op_id} 执行失败（attempt 持久化"
                    f"失败，按 transient 保留 pending 等下次重放）: {e}"
                )
                return

            total_attempts = prior_attempts + 1
            if total_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                logger.warning(
                    f"[Outbox] {name}/{op_type}/{op_id}: handler 累计失败 "
                    f"{total_attempts} 次 ≥ {MEMORY_LIVENESS_MAX_ATTEMPTS}，"
                    f"dead-letter 放弃该 op（最近一次失败: {e}）。"
                    f"Why: liveness 兜底，避免毒 payload 让重启 replay 永远卡住 + "
                    f"compact 永久阻塞。"
                )
                try:
                    await runtime.outbox.aappend_done(name, op_id)
                except Exception as de:
                    logger.warning(
                        f"[Outbox] {name}/{op_type}/{op_id}: dead-letter "
                        f"append_done 失败: {de}"
                    )
            else:
                logger.warning(
                    f"[Outbox] {name}/{op_type}/{op_id} 执行失败（保持 pending，"
                    f"attempts={total_attempts}/{MEMORY_LIVENESS_MAX_ATTEMPTS}）: {e}"
                )
            return
        try:
            await runtime.outbox.aappend_done(name, op_id)
        except Exception as e:
            # append_done failure is nonfatal: replay next startup, relying on handler idempotence.
            logger.warning(f"[Outbox] {name}/{op_type}/{op_id}: append_done 失败: {e}")
    finally:
        if acquired and sem is not None:
            sem.release()


async def _replay_pending_outbox() -> list[asyncio.Task]:
    """Scan the outbox at startup and replay unfinished ops. Returns the list of spawned Tasks.

    The return value lets the caller (or tests) await all tasks to completion,
    instead of relying on weak guarantees like a `_BACKGROUND_TASKS` snapshot +
    `asyncio.sleep(0)`.

    Scan scope = character names in the current config ∪ subdirectories under
    memory_dir that have an `outbox.ndjson`. Scanning only the config would miss
    "characters that were once in use, later removed from config, but still have
    pending ops", leaving those ops never replayed.
    """
    spawned: list[asyncio.Task] = []
    names: set[str] = set()
    try:
        character_data = await runtime._config_manager.aload_characters()
        names.update(character_data.get('猫娘', {}).keys())
    except Exception as e:
        logger.warning(f"[Outbox] 启动补跑：加载角色列表失败: {e}")
        # Even if config loading fails, allow disk-scan fallback; crash recovery must still work
        # after config changes.

    try:
        memory_dir = runtime._config_manager.memory_dir
        if memory_dir and os.path.isdir(memory_dir):
            for entry in os.listdir(memory_dir):
                candidate = os.path.join(memory_dir, entry, 'outbox.ndjson')
                if os.path.isfile(candidate):
                    names.add(entry)
    except Exception as e:
        logger.warning(f"[Outbox] 启动补跑：扫描 memory_dir 失败: {e}")

    for name in sorted(names):
        spawned.extend(await _replay_pending_outbox_for(name))
    return spawned


def _outbox_release_fence(name: str) -> asyncio.Event:
    fence = _resumed_outbox_fences.get(name)
    if fence is None:
        fence = asyncio.Event()
        _resumed_outbox_fences[name] = fence
    return fence


async def _cache_index_ready(name: str) -> bool:
    """Fence time-based consumers at a missing turn until its original rows exist."""
    from . import review

    # The consumer has already sampled its window end. A cache that started
    # earlier must finish its insert or register its repair before we scan.
    if runtime._get_settle_lock(name).locked():
        return False
    if any(n == name and kind == OP_REPAIR_CACHE_INDEX for n, _, kind in _volatile_cache_repairs):
        return False
    if name in _index_backlogs:
        # Retry just these local writes. Other outbox handlers may run LLMs
        # and must not be triggered by a cursor tick.
        # Keep retries in the character task registry. A slow repair must
        # not make the periodic loop wait on behalf of every other character.
        fence = _outbox_release_fence(name)
        await _replay_pending_outbox_for(name, release_fence=fence, index_only=True)
        if fence.is_set():
            return False
    return name not in _index_backlogs and review.is_character_periodic_write_admitted(name)


async def _replay_pending_outbox_for(
    name: str, *, release_fence: asyncio.Event | None = None, index_only: bool = False,
) -> list[asyncio.Task]:
    """Replay one ledger while honoring active work and character retirement."""
    from . import review

    global _replay_semaphore
    async with _outbox_schedule_lock(name):
        if release_fence is not None and release_fence.is_set():
            return []
        if not review.is_character_periodic_write_admitted(name):
            return []
        generation = review._capture_character_admission_generation(name) if release_fence is not None else None
        for complete in tuple(_pending_outbox_enqueues.get(name, ())):
            await complete.wait()
        # A task may append its done record while the read is in flight. Exclude
        # it from this snapshot even if its done callback has already run.
        running = set(_running_outbox_ops.get(name, ()))
        try:
            pending = await runtime.outbox.apending_ops(name)
        except Exception as e:
            _index_backlogs.add(name)
            logger.warning(f"[Outbox] {name}: 读取 pending ops 失败: {e}")
            return []
        if not review.is_character_periodic_write_admitted(name):
            return []
        repairs = [op for op in pending if op.get("type") == OP_REPAIR_CACHE_INDEX]
        if repairs:
            _index_backlogs.add(name)
        else:
            _index_backlogs.discard(name)
        if index_only:
            if not repairs:
                return []
            pending = repairs
        if not pending:
            # Opportunistic compaction handles accumulated done rows. Failure affects only space reclamation,
            # not the main flow; log at debug for observability.
            if release_fence is None:
                try:
                    dropped = await runtime.outbox.amaybe_compact(name)
                    if dropped:
                        logger.info(f"[Outbox] {name}: compact 丢弃 {dropped} 行")
                except Exception as e:
                    logger.debug(f"[Outbox] {name}: 机会性 compact 失败（可忽略）: {e}")
            return []
        # Unlike startup recovery, a resume must not recreate a retired name
        # after publication has moved or removed its directory.
        if release_fence is not None:
            if not await review.ais_character_periodic_write_admitted(name):
                return []
            if release_fence.is_set() or generation != review._capture_character_admission_generation(name):
                return []
        pending = [op for op in pending if op.get('op_id') not in running]
        if not pending:
            return []
        if _replay_semaphore is None:
            _replay_semaphore = asyncio.Semaphore(_REPLAY_CONCURRENCY)
        logger.info(f"[Outbox] {name}: 补跑 {len(pending)} 条未完成 op")
        spawned = []
        for op in pending:
            # Local index repairs and locale sidecar writes do not use the
            # LLM. Keep their progress independent of the LLM replay slots.
            semaphore = (
                None
                if op.get("type") in (OP_PERSIST_PROMPT_LOCALE, OP_REPAIR_CACHE_INDEX)
                else _replay_semaphore
            )
            # Register by character so release can drain long replays before rename/deletion;
            # otherwise replay keeps writing under the old identity after dispose and recreates directories.
            spawned.append(_spawn_outbox_op(name, op['op_id'], _run_outbox_op(name, op, semaphore)))
        return spawned


def _invalidate_resumed_outbox_replays(name: str) -> None:
    """Fence earlier scans when this service accepts a character release."""
    release_fence = _resumed_outbox_fences.pop(name, None)
    if release_fence is not None:
        release_fence.set()


def _schedule_resumed_outbox_replay(name: str) -> None:
    try:
        name = validate_character_name_param(name)
    except HTTPException:
        return

    from . import post_turn, review, routes

    if not review.is_character_periodic_write_admitted(name):
        return
    # Capture the release boundary before a resumed worker can await a
    # roster read. A repair may exist even when there is no writable ledger.
    release_fence = _outbox_release_fence(name)
    for key, work in tuple(_volatile_cache_repairs.items()):
        if key[0] == name:
            routes._start_cache_repair(key, work, release_fence=release_fence)
    if name in routes._held_new_dialog_locales:
        post_turn._track_character_post_turn_task(
            name, runtime._spawn_background_task(routes._resume_held_new_dialog_locale(name)),
        )
    if runtime.outbox is None:
        return
    post_turn._track_character_post_turn_task(
        name, runtime._spawn_background_task(_replay_pending_outbox_for(name, release_fence=release_fence)),
    )
