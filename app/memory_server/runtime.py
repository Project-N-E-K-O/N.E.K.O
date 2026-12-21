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

"""Runtime state host for the memory_server package.

Owns the FastAPI ``app``, every memory-component singleton (constructed in
``ensure_memory_server_runtime_initialized``, atomically swapped by
``reload_memory_components``), the storage-limited-mode middleware, the
process lifecycle endpoints (/health, /shutdown, /release_character,
/reload, /internal/storage/*, /internal/memory/reset_confirmed_at plus the
startup/shutdown hooks), the background-task registry
(``_spawn_background_task``) and the per-character settle locks.

Mutable state is deliberately co-located with its owners (the
``main_routers/game_router`` runtime pattern). Sibling modules must read it
as ``runtime.<attr>`` module attributes -- never from-import a snapshot:
``ensure_memory_server_runtime_initialized`` / ``reload_memory_components``
rebind the singletons in place. Tests monkeypatch ``runtime.<attr>`` for
the same reason.
"""

import asyncio
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone
import inspect
import sys
import threading

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from memory import (
    CompressedRecentHistoryManager, ImportantSettingsManager, TimeIndexedMemory,
    FactStore, PersonaManager, ReflectionEngine,
)
from memory._store_state import (
    FactStoreSharedState,
    MemoryStoreStateContainer,
    PersonaSharedState,
    ReflectionSharedState,
)
from memory.cursors import CursorStore
from memory.event_log import EventLog, Reconciler, EVT_LONG_TERM_MEMORY_REPLACED
from memory.evidence_handlers import register_evidence_handlers as _register_evidence_handlers
from memory.outbox import Outbox
from config import (
    EVIDENCE_SIGNAL_CHECK_ENABLED,
    MEMORY_RECHECK_ENABLED,
)
from utils.asyncio_executor import configure_default_executor
from utils.cloudsave_runtime import (
    MaintenanceModeError,
    ROOT_MODE_NORMAL,
    bootstrap_local_cloudsave_environment,
    is_cloudsave_disabled,
    maintenance_error_payload,
    set_root_mode,
    should_write_root_mode_normal_after_startup,
)
from utils.config_manager import get_character_uid, get_config_manager, is_valid_character_uid
from utils.file_utils import read_json_tolerating_replace
from utils.root_state_lock import root_state_transaction
from utils.storage_location_bootstrap import get_storage_startup_blocking_reason
from utils.asgi_body_limit import InboundBodySizeLimitMiddleware
from utils.host_origin_guard import HostOriginGuardMiddleware

from . import gates, locale_state
from ._shared import logger, validate_character_name_param
from .lifecycle_gate import (
    CharacterLifecycleGate,
    CharacterWriteMode,
    character_write_policy,
)
from .loop_scheduler import default_loop_scheduler


class ContinueStorageStartupRequest(BaseModel):
    reason: str = ""


app = FastAPI()
# Scoped write route prefix used to derive the backward-compatible
# ``_CHARACTER_SCOPED_WRITE_OPS`` view from declarative route policies.
_CHARACTER_SCOPED_WRITE_PATH_PREFIX = "/internal/memory/"
_admitted_character_context: ContextVar[frozenset[str]] = ContextVar(
    "admitted_character_context",
    default=frozenset(),
)
_active_character_requests: dict[str, int] = {}
_active_character_request_events: dict[str, asyncio.Event] = {}
# Drain budget must be below the **tightest** caller timeout, or callers abandon and delete files
# while this handler still drains/disposes, reproducing the Windows handle failure this PR fixes.
# Tightest is unsubscribe: _release_workshop_character_handles per_call_timeout=2.5s
# (rename/delete use release_memory_server_character(), 5s).
_CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS = 2.0
# Unified per-character lifecycle gate late-bound to this module's containers
# and review.task_registry via SlotBinding.
lifecycle_gate = CharacterLifecycleGate.bind_memory_server(
    runtime_module=sys.modules[__name__],
)
# Process-wide background polling loop scheduler coordinating startup tracking,
# strong task references, observability, and graceful shutdown cancellation.
loop_scheduler = default_loop_scheduler
_SHUTDOWN_LOOP_STOP_TIMEOUT_SECONDS = 2.0
# Shutdown waits for the queued final stats save only until this long after it
# began, below the launcher's 12 s Memory budget (graceful_shutdown_timeout and
# the merged coordinator alike). Past it the wait stops; the save is not
# cancelled and goes on in the save worker.
_SHUTDOWN_SAVE_WAIT_DEADLINE_SECONDS = 10.0
_STORAGE_LIMITED_MODE_ALLOWED_PATHS = {
    "/health",
    "/shutdown",
    "/internal/storage/startup/continue",
    "/internal/storage/startup/block",
}


def _character_write_name_from_path(path: str, method: str) -> str | None:
    """Resolve normalized character name for a path-addressed write route."""
    return lifecycle_gate.match_path_write(path, method)


def __getattr__(name: str):
    if name == "_CHARACTER_SCOPED_WRITE_OPS":
        return lifecycle_gate.derived_scoped_write_ops(
            prefix=_CHARACTER_SCOPED_WRITE_PATH_PREFIX,
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | {"_CHARACTER_SCOPED_WRITE_OPS"})


def _begin_character_request(
    character_name: str,
) -> Token[frozenset[str]] | None:
    """Atomically admit one foreground request before its first await."""
    return lifecycle_gate.begin_foreground_request(character_name)


def _end_character_request(
    character_name: str,
    context_token: Token[frozenset[str]],
) -> None:
    lifecycle_gate.end_foreground_request(character_name, context_token)


def _finish_character_request(character_name: str) -> None:
    lifecycle_gate.finish_foreground_request(character_name)


@contextmanager
def _optional_character_write(name: str):
    """Count a read's optional JSON work without admitting new engine access."""
    with lifecycle_gate.optional_character_write(name) as admitted:
        yield admitted


async def _acquire_within_deadline(lock: asyncio.Lock, deadline: float) -> bool:
    """Take one lock without outliving the release budget.

    ``/new_dialog`` and the background review hold the per-character settle lock
    across whole prompt assemblies, and they are deliberately not fenced. An
    unbounded acquire here would keep this handler running long after the caller
    gave up, so a lock that cannot be taken in time fails the release instead.
    """
    return await lifecycle_gate.acquire_within_deadline(lock, deadline)


async def _wait_for_character_requests(
    character_name: str,
    deadline: float | None = None,
) -> bool:
    """Drain admitted foreground writes; report whether they all finished.

    The caller (``release_memory_server_character``) gives up after 5s and
    compensates by reopening admission. An unbounded wait here would keep this
    handler running past that point and dispose engines behind the caller's
    back, so the drain stays strictly inside the caller's window.
    """
    return await lifecycle_gate.wait_for_foreground_requests(character_name, deadline)


@app.middleware("http")
async def character_publication_guard(request: Request, call_next):
    character_name = _character_write_name_from_path(
        request.url.path, request.method,
    )
    if character_name is None:
        return await call_next(request)
    context_token = _begin_character_request(character_name)
    if context_token is None:
        return JSONResponse(
            {
                "status": "cancelled",
                "error_code": "character_publication_fenced",
                "message": "character release in progress",
            },
            status_code=409,
        )
    try:
        return await call_next(request)
    finally:
        _end_character_request(character_name, context_token)


@app.middleware("http")
async def storage_limited_mode_guard(request: Request, call_next):
    if _memory_runtime_init_completed and not _memory_storage_blocked_after_init:
        return await call_next(request)

    if request.url.path in _STORAGE_LIMITED_MODE_ALLOWED_PATHS:
        return await call_next(request)

    blocking_reason = await asyncio.to_thread(get_storage_startup_blocking_reason, _config_manager)
    if blocking_reason or _memory_storage_blocked_after_init:
        blocking_reason = blocking_reason or "storage_startup_blocked_after_init"
        logger.info(
            "[Memory] limited-mode blocks request path=%r reason=%s",
            request.url.path,
            blocking_reason,
        )
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error_code": "storage_startup_blocked",
                "blocking_reason": blocking_reason,
                "limited_mode": True,
                "error": "Memory server 正处于存储受限启动状态，请等待存储位置选择、迁移或恢复完成。",
            },
        )
    runtime_blocking_reason = "runtime_initializing"
    logger.info(
        "[Memory] limited-mode blocks request path=%r reason=%s",
        request.url.path,
        runtime_blocking_reason,
    )
    return JSONResponse(
        status_code=409,
        content={
            "ok": False,
            "error_code": "storage_startup_blocked",
            "blocking_reason": runtime_blocking_reason,
            "limited_mode": True,
            "error": "Memory server 正处于存储受限启动状态，请等待存储位置选择、迁移或恢复完成。",
        },
    )


# Global inbound-body guard (issue #1586): mirror main_server; memory_server endpoints
# (chat cache / reflections, etc.) use small JSON, so apply the same consistent guard.
# Raw package ZIPs have a larger bounded transport contract; other memory
# endpoints retain the global 16 MiB request guard.
from utils.http.knowledge_proxy import PACK_BODY_MAX_BYTES
app.add_middleware(InboundBodySizeLimitMiddleware, json_path_limits={
    "/internal/knowledge/packs/import": PACK_BODY_MAX_BYTES,
})
from utils.instance_access import InstanceAccessMiddleware
app.add_middleware(InstanceAccessMiddleware)
app.add_middleware(HostOriginGuardMiddleware)


@app.exception_handler(MaintenanceModeError)
async def handle_maintenance_mode_error(_request, exc: MaintenanceModeError):
    return JSONResponse(status_code=409, content=maintenance_error_payload(exc))


# ── Health / fingerprint endpoints ──────────────────────────────────────────
@app.get("/health")
async def health():
    """Return a health response carrying the N.E.K.O signature so the launcher/frontend
    can distinguish this service from a random process squatting on the port."""
    from utils.port_utils import build_health_response
    from config import INSTANCE_ID
    return build_health_response("memory", instance_id=INSTANCE_ID)


# Defer initialization depending on cloud-save directories to startup (see startup_event_handler):
#   1. bootstrap_local_cloudsave_environment may raise OSError on full/read-only disks;
#      unguarded calls fail module import, preventing FastAPI startup entirely.
#   2. Bootstrap's import_legacy_runtime_root_if_needed may bring flat legacy
#      memory/{type}_{name}.ext into the target root; run before migrate_to_character_dirs,
#      or legacy data remains flat and unreachable to per-character components.
#   3. Preserve startup order: bootstrap -> migrate -> component instantiation.
# Declare components None, then assign in startup. FastAPI accepts requests only after
# awaited startup completes, so handlers never observe None.
_config_manager = get_config_manager()

recent_history_manager: CompressedRecentHistoryManager | None = None
settings_manager: ImportantSettingsManager | None = None
time_manager: TimeIndexedMemory | None = None
fact_store: FactStore | None = None
persona_manager: PersonaManager | None = None
reflection_engine: ReflectionEngine | None = None
cursor_store: CursorStore | None = None
outbox: Outbox | None = None
# memory-evidence-rfc §3.3 infrastructure: EventLog + Reconciler singletons.
# Like persona_manager, construct in startup and rebuild on reload.
event_log: EventLog | None = None
reconciler: Reconciler | None = None

# memory-enhancements P2: vector embedding warmup + backfill worker.
# Lazily constructed in startup hook; held at module scope so
# /settle / /process / /renew handlers can call notify_first_process() to
# unblock the warmup wait early. None when vectors are disabled or
# the worker bootstrap raised.
embedding_warmup_worker = None
# memory-enhancements P2: fact vector dedup resolver. Shares the
# FactStore with the embedding worker (worker enqueues candidates,
# the idle-maintenance loop resolves them). None when bootstrap
# fails or the embedding service is permanently disabled.
fact_dedup_resolver = None
# Pinned important facts (memory/pinned_facts.py): fed by the FactStore's
# private-chat Stage-1 results, rendered by /new_dialog. Rebuilt with the
# persona manager on reload; its file locks are module-level, so in-flight
# writes on the old instance still serialize against the new one.
pinned_fact_store = None
# Shared experiences (memory/experiences.py): written by the recent-history
# compression and the structured channels, read by recall. One instance for
# the life of the process: it keeps no data in memory (every write re-reads
# the file under its per-character lock), so a reload or a cloud-save restore
# has nothing of it to drop, and keeping the instance keeps those locks.
experience_store = None
# Shared cross-character user profile (memory/user_profile.py): derived,
# rebuildable cache at memory/_user_profile.json (not cloudsave-managed).
# Holds no long-lived in-process cache; every read inspects disk under a
# module-level lock.
user_profile_store = None

# Lock protecting reloads.
_reload_lock = asyncio.Lock()
_RELOAD_SUMMARY_RECONCILE_TIMEOUT_SECONDS = 1.0
_pending_reload_reconcile_tasks: set[asyncio.Task] = set()
_deferred_time_managers: list[TimeIndexedMemory] = []
# Pure-memory lock synchronizing cross-thread reads/writes of _deferred_time_managers
# between event-loop prune/reload/shutdown paths and worker-thread engine opens.
# Never held across await or SQLite disposal I/O.
# Lock order DAG: TimeIndexedMemory._get_engine_lock -> _deferred_time_managers_lock -> TimeIndexedMemory._state_guard.
_deferred_time_managers_lock = threading.Lock()
_store_state_container = MemoryStoreStateContainer()
_memory_runtime_init_lock = asyncio.Lock()
_memory_runtime_init_completed = False
_memory_storage_blocked_after_init = False
_memory_background_tasks_started = False
_recent_sync_wake_task: asyncio.Task | None = None


def _resolve_shared_state(
    old_component,
    expected_type: type,
    fallback,
):
    """Prefer the active component's own shared state container during reload.

    Tests frequently replace ``runtime.fact_store`` / ``persona_manager`` /
    ``reflection_engine`` with isolated instances constructed without
    ``_store_state_container``.  Checking ``isinstance`` avoids inheriting a
    child ``MagicMock`` attribute while keeping replaced store locks, caches,
    and forget fences intact across reload.
    """
    candidate = getattr(old_component, "_shared_state", None)
    if isinstance(candidate, expected_type):
        return candidate
    return fallback


def _factory_accepts_kwarg(factory, kwarg_name: str) -> bool:
    """Return whether ``factory`` accepts ``kwarg_name`` as a keyword argument."""
    try:
        sig = inspect.signature(factory)
    except (TypeError, ValueError):
        return False
    for name, param in sig.parameters.items():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if name == kwarg_name and param.kind in (
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
        ):
            return True
    return False


def _construct_with_shared_state(factory, *args, shared_state, **kwargs):
    """Construct a store with ``shared_state`` when supported by ``factory``.

    Falls back cleanly when unit tests monkeypatch ``FactStore``,
    ``PersonaManager``, or ``ReflectionEngine`` with custom stubs whose
    signature does not accept ``shared_state``.
    """
    if _factory_accepts_kwarg(factory, "shared_state"):
        return factory(*args, shared_state=shared_state, **kwargs)
    return factory(*args, **kwargs)


def _retrack_deferred_time_manager(manager: TimeIndexedMemory) -> None:
    """Re-register an evicted non-current TimeIndexedMemory via lifecycle_gate."""
    lifecycle_gate.retrack_deferred_time_manager(manager)


def _construct_time_indexed_memory(recent_mgr):
    """Construct ``TimeIndexedMemory`` with admission and late-open tracking hooks."""
    kwargs: dict[str, object] = {
        "engine_admission_check": _is_character_engine_admitted,
    }
    if _factory_accepts_kwarg(TimeIndexedMemory, "on_engine_opened"):
        kwargs["on_engine_opened"] = _retrack_deferred_time_manager
    return TimeIndexedMemory(recent_mgr, **kwargs)


def _prune_empty_deferred_time_managers() -> int:
    """Evict empty deferred ``TimeIndexedMemory`` generations via lifecycle_gate."""
    return lifecycle_gate.prune_empty_deferred_time_managers()


def _defer_time_manager_cleanup(manager: TimeIndexedMemory | None) -> None:
    """Defer cleanup of an old TimeIndexedMemory via lifecycle_gate."""
    lifecycle_gate.defer_time_manager_cleanup(manager)


def _is_character_publication_admitted(character_name: str) -> bool:
    """Keep a released identity from reopening storage before publication."""
    return lifecycle_gate.is_publication_admitted(character_name)


def _is_character_engine_admitted(character_name: str) -> bool:
    """Allow a request admitted before the publication hold to finish."""
    return lifecycle_gate.is_engine_admitted(character_name)


def _dispose_character_engines_across_generations(
    character_name: str,
) -> tuple[int, int]:
    """Release one character from the current and every deferred manager via lifecycle_gate."""
    return lifecycle_gate.dispose_character_engines_across_generations(character_name)


async def _published_uids(names: set[str]) -> dict[str, str | None]:
    """Read the shared runtime file, even if this process cached the old roster."""
    path = _config_manager.get_runtime_config_path("characters.json")
    registry = await asyncio.to_thread(read_json_tolerating_replace, path)
    roles = registry.get("猫娘") if isinstance(registry, dict) else None
    if not isinstance(roles, dict):
        raise ValueError("Invalid character roster")
    uids = {name: get_character_uid(card) for name, card in roles.items() if isinstance(card, dict)}
    counts = Counter(uids.values())
    return {name: uid if (uid := uids.get(name)) and counts[uid] == 1 else None for name in names}


async def _superseded_workshop_holds(
    publications: dict[str, str], resume_names: set[str],
) -> dict[str, tuple[str, set[str]]]:
    """Select exact old-owner tokens before rebuilding, never a future claim."""
    from . import review

    holds = {
        name: tokens
        for name in resume_names | publications.keys()
        if (tokens := review.task_registry.workshop_holds(name))
    }
    if not holds and not publications:
        return {}
    published = await _published_uids(set(holds) | publications.keys())
    for name, uid in publications.items():
        if not is_valid_character_uid(uid) or uid != published[name]:
            raise ValueError("Workshop publication no longer matches the roster")
    superseded = {}
    for name, tokens in holds.items():
        uid = published[name]
        if uid:
            stale = {token for token, owner in tokens.items() if owner != uid}
            if stale:
                superseded[name] = (uid, stale)
    return superseded


async def reload_memory_components(
    *,
    resume_derived_task_names: set[str] | None = None,
    resume_derived_task_generations: dict[str, int] | None = None,
    release_derived_task_claims: dict[str, set[str]] | None = None,
    replay_released_outbox: bool = False,
    workshop_publication_uids: dict[str, str] | None = None,
):
    """Reload memory component config (used after a new character is created)

    The reload is protected by a lock to guarantee an atomic swap and avoid race
    conditions. All new instances are created first, then the references are swapped
    atomically.

    Note: during reload, async tasks already started by the old cursor_store may
    concurrently read/write the same cursors.json as the new instance. The whole
    architecture assumes a single writer per character; reload is an admin operation
    (character creation) and won't conflict at high frequency with the background
    rebuttal_loop; atomic_write_json guarantees each write is atomic, and in the
    extreme last-writer-wins case at most one cursor advance is lost — the next tick
    recovers it.
    """
    global recent_history_manager, settings_manager, time_manager, fact_store, persona_manager, reflection_engine, cursor_store, outbox, event_log, reconciler, fact_dedup_resolver, pinned_fact_store, experience_store, user_profile_store
    requested_resume_names = set(resume_derived_task_names or ())
    capture_characters = None
    requested_resume_generations = dict(resume_derived_task_generations or {})
    requested_claim_releases = {
        name: set(tokens)
        for name, tokens in (release_derived_task_claims or {}).items()
        if name and tokens
    }
    async with _reload_lock:
        try:
            superseded = await _superseded_workshop_holds(
                workshop_publication_uids or {}, requested_resume_names,
            )
        except (OSError, ValueError):
            logger.warning("[MemoryServer] 工坊角色发布身份无法确认，保留原门禁")
            return False
        if workshop_publication_uids and not (superseded or requested_resume_names or requested_claim_releases):
            # Main's first scan after restart found no missed transition.
            return True
        # A UID-confirmed replacement must not revoke other owners by
        # comparing counters from two different Main processes.
        requested_resume_names.difference_update(superseded)
        logger.info("[MemoryServer] 开始重新加载记忆组件配置...")
        old_time_manager = time_manager
        try:
            fact_state = _resolve_shared_state(
                fact_store, FactStoreSharedState, _store_state_container.facts,
            )
            persona_state = _resolve_shared_state(
                persona_manager, PersonaSharedState, _store_state_container.persona,
            )
            if requested_resume_names or superseded:
                from . import routes

                # Main already published the replacement. Keep the shared locks,
                # but drop this name's previous views even if rebuilding fails.
                # Otherwise the next sweep writes old cached rows under the new ID.
                for name in requested_resume_names | superseded.keys():
                    routes._replace_locale_identity(name)
                    fact_state.facts.pop(name, None)
                    persona_state.personas.pop(name, None)

            from utils.config_manager import read_cache

            read_cache.invalidate()
            locale_state.invalidate_prompt_locale_caches()
            # Create all replacement instances first.
            new_recent = CompressedRecentHistoryManager()
            if experience_store is None:
                from memory.experiences import ExperienceStore
                experience_store = ExperienceStore(_config_manager)
            new_recent.experience_store = experience_store
            new_settings = ImportantSettingsManager()
            new_time = _construct_time_indexed_memory(new_recent)
            # Requests may have captured the old managers before entering a
            # long out-of-lock LLM call.  Injecting the typed shared state
            # container at construction keeps per-character write locks,
            # in-memory caches, rate-limit gates, and scoped-forget fences
            # coherent across the swap without post-construction copying.
            new_facts = _construct_with_shared_state(
                FactStore,
                time_indexed_memory=new_time,
                shared_state=fact_state,
            )
            # Reuse EventLog (retain per-character lock dict across reload),
            # but rebuild Reconciler so handlers point to new managers.
            new_event_log = event_log if event_log is not None else EventLog()
            new_persona = _construct_with_shared_state(
                PersonaManager,
                event_log=new_event_log,
                shared_state=persona_state,
            )
            new_reflection = _construct_with_shared_state(
                ReflectionEngine,
                new_facts,
                new_persona,
                event_log=new_event_log,
                shared_state=_resolve_shared_state(
                    reflection_engine,
                    ReflectionSharedState,
                    _store_state_container.reflection,
                ),
            )
            new_cursor_store = CursorStore()
            new_outbox = Outbox()
            new_reconciler = Reconciler(new_event_log)
            _register_evidence_handlers(new_reconciler, new_persona, new_reflection)
            from .long_term_sync import register_replay
            register_replay(new_reconciler, new_persona, new_facts)
            from memory.analytics.snapshots import register_snapshot_restore_replay
            register_snapshot_restore_replay(
                new_reconciler, persona_manager=new_persona, fact_store=new_facts,
                reflection_engine=new_reflection,
            )
            # P2 step 2: rebind the existing fact_dedup_resolver to the
            # NEW FactStore in place rather than constructing a new
            # resolver. Going via rebind_fact_store preserves the
            # per-character ``_alocks`` dict, so a mid-reload
            # ``aresolve`` still in flight on the old instance and a
            # fresh ``aenqueue_candidates`` arriving on the new
            # instance serialise on the same asyncio.Lock (CodeRabbit
            # PR-956 Major; Codex PR-957 P2). Falls back to fresh
            # construction only if there was no prior resolver
            # (extremely cold-path during reload — startup never ran).
            try:
                from memory.fact_dedup import FactDedupResolver
                if fact_dedup_resolver is not None:
                    fact_dedup_resolver.rebind_fact_store(new_facts)
                    new_fact_dedup_resolver = fact_dedup_resolver
                else:
                    new_fact_dedup_resolver = FactDedupResolver(new_facts)
                # Reverse reference: Stage-2 FTS near-duplicates enter the same arbitration queue.
                # Rebind updates only resolver->store; the new FactStore is a fresh object,
                # so missing reverse wiring silently discards near-duplicate candidates after reload.
                new_facts.attach_dedup_resolver(new_fact_dedup_resolver)
            except Exception as e:
                logger.warning(f"[MemoryServer] reload: fact_dedup_resolver 重建失败: {e}")
                new_fact_dedup_resolver = None
            # Optional like the dedup resolver above: a failure here costs the
            # pinned section until the next reload, never the reload itself.
            try:
                from memory.pinned_facts import PinnedFactStore
                new_pinned_fact_store = PinnedFactStore(persona_manager=new_persona)
                new_facts.attach_pinned_fact_store(new_pinned_fact_store)
            except Exception as e:
                logger.warning(f"[MemoryServer] reload: pinned_fact_store 重建失败: {e}")
                new_pinned_fact_store = None
            try:
                from memory.user_profile import UserProfileStore
                new_user_profile_store = (
                    user_profile_store
                    if user_profile_store is not None
                    else UserProfileStore(config_manager=_config_manager)
                )
            except Exception as e:
                logger.warning(f"[MemoryServer] reload: user_profile_store 初始化失败: {e}")
                new_user_profile_store = None

            # Then swap references atomically.
            recent_history_manager = new_recent
            settings_manager = new_settings
            time_manager = new_time
            fact_store = new_facts
            persona_manager = new_persona
            reflection_engine = new_reflection
            cursor_store = new_cursor_store
            outbox = new_outbox
            event_log = new_event_log
            reconciler = new_reconciler
            fact_dedup_resolver = new_fact_dedup_resolver
            pinned_fact_store = new_pinned_fact_store
            user_profile_store = new_user_profile_store

            if old_time_manager is not None and old_time_manager is not new_time:
                _defer_time_manager_cleanup(old_time_manager)
            _prune_empty_deferred_time_managers()

            # /release_character retires old-name derived-task entry points before rename/delete publication.
            # Reopen only when reload actually sees a name in characters.json (rollback or later reuse);
            # /process cannot resurrect successfully renamed old names in this window.
            from . import review

            try:
                characters = await asyncio.to_thread(_config_manager.load_characters)
                active_names = set((characters.get("猫娘") or {}).keys())
                capture_characters = characters
                await review.reconcile_character_derived_task_admission(
                    active_names,
                    resume_names=requested_resume_names,
                    resume_generations=requested_resume_generations,
                )
            except Exception as reconcile_exc:
                # Component references already swapped atomically; coordination failures cannot disguise
                # successful reload as failure, prompting caller rollback and a second divergence from active instances.
                logger.warning(
                    "[MemoryServer] reload: 派生任务准入协调失败（组件替换已生效）: %s",
                    reconcile_exc,
                )
            
            cfg_mgr = _config_manager

            async def _reconcile_summary_alerts_after_reload() -> None:
                try:
                    from utils.memory_summary_alerts import areconcile_memory_config_signature

                    new_sig, changed, _instance_id, _clear_epoch, config_gen = (
                        await areconcile_memory_config_signature(cfg_mgr, clear_if_unknown=True)
                    )
                    if new_sig:
                        review.cancel_pending_backup_trims(
                            new_sig,
                            cancel_unknown=bool(changed),
                            expected_config_generation=config_gen,
                        )
                        await review.reset_compress_backup_backoff_for_config_change(
                            new_sig,
                            expected_config_generation=config_gen,
                        )
                except Exception as alert_exc:
                    logger.debug(
                        "[MemoryServer] reload: summary alert config reconciliation skipped: %s",
                        alert_exc,
                    )

            reconcile_task = asyncio.create_task(_reconcile_summary_alerts_after_reload())
            _pending_reload_reconcile_tasks.add(reconcile_task)
            reconcile_task.add_done_callback(_pending_reload_reconcile_tasks.discard)
            try:
                await asyncio.wait_for(
                    asyncio.shield(reconcile_task),
                    timeout=_RELOAD_SUMMARY_RECONCILE_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.debug(
                    "[MemoryServer] reload: summary alert reconciliation deferred to background after %.1fs",
                    _RELOAD_SUMMARY_RECONCILE_TIMEOUT_SECONDS,
                )

            # Only a successful rebuild may admit the replacement. Explicit
            # rollback withdrawals in finally keep their independent contract.
            if superseded:
                # A caller may have timed out while component construction
                # was running. Do not carry that decision into another roster.
                current = await _published_uids(set(superseded))
                if any(current[name] != uid for name, (uid, _) in superseded.items()):
                    return False
                for name, (_, tokens) in superseded.items():
                    for token in tokens:
                        await review.release_character_derived_task_admission_claim(name, token)
            logger.info("[MemoryServer] ✅ 记忆组件配置重新加载完成")
            return True
        except Exception as e:
            logger.error(f"[MemoryServer] ❌ 重新加载记忆组件配置失败: {e}", exc_info=True)
            return False
        finally:
            if requested_claim_releases or requested_resume_names:
                # Claim release and explicit new-identity resume finalize release transactions and cannot
                # depend on manager reload success. Release by token, preserving same-name concurrent
                # transactions' publication holds.
                from . import outbox_infra, review

                try:
                    for name in sorted(requested_claim_releases):
                        for token in sorted(requested_claim_releases[name]):
                            await review.release_character_derived_task_admission_claim(
                                name,
                                token,
                            )
                        # An abort/rollback may have cancelled durable work.
                        # Queue its replay when admission reopens, even if the
                        # requester timed out or the component rebuild failed.
                        if replay_released_outbox:
                            outbox_infra._schedule_resumed_outbox_replay(name)
                    for name in sorted(requested_resume_names):
                        await review.resume_character_derived_task_admission(
                            name,
                            requested_resume_generations.get(name),
                        )
                except Exception as resume_exc:
                    logger.error(
                        "[MemoryServer] reload 收尾恢复派生任务准入失败: names=%s claims=%s err=%s",
                        sorted(requested_resume_names),
                        sorted(requested_claim_releases),
                        resume_exc,
                        exc_info=True,
                    )
            if capture_characters is not None:
                try:
                    from .long_term_sync import resume_captures
                    resume_captures(capture_characters)
                except Exception as capture_exc:
                    logger.warning("[LongTermSync] publication resume deferred: %s", capture_exc)


@app.post("/release_character/{lanlan_name}")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="establishes the character release fence itself; cannot be fenced by itself",
)
async def release_character_resources(
    lanlan_name: str,
    hold_derived_task_admission: bool = False,
    derived_task_claim_token: str | None = None,
    derived_task_claim_generation: int | None = None,
    flush_recent_pending: bool = False,
    workshop_character_uid: str | None = None,
):
    """Proactively release the corresponding SQLite handles before a character rename/delete."""
    try:
        lanlan_name = validate_character_name_param(lanlan_name)
    except HTTPException as exc:
        logger.warning("[MemoryServer] 拒绝释放非法角色名的 SQLite 引擎: %s", lanlan_name)
        return JSONResponse(
            {"status": "error", "character_name": lanlan_name, "message": str(exc.detail)},
            status_code=exc.status_code,
        )

    # Before rename/delete, drain review / backup-compress generated from old-name snapshots.
    # Manager reload alone does not clear these name-registered tasks; later commits would follow
    # recent redirects and write old-persona memo/corrections to the new character.
    from . import review

    if not derived_task_claim_token or derived_task_claim_generation is None:
        return JSONResponse(
            {
                "status": "error",
                "character_name": lanlan_name,
                "message": "derived task claim token and generation are required",
            },
            status_code=400,
        )

    if flush_recent_pending and not hold_derived_task_admission:
        return JSONResponse(
            {"status": "error", "message": "pending flush requires a publication hold"},
            status_code=400,
        )

    if workshop_character_uid is not None:
        try:
            verified = (
                hold_derived_task_admission and is_valid_character_uid(workshop_character_uid)
                and (await _published_uids({lanlan_name}))[lanlan_name] == workshop_character_uid
            )
        except (OSError, ValueError):
            verified = False
        if not verified:
            return JSONResponse(
                {"status": "cancelled", "message": "Workshop character not confirmed"},
                status_code=409,
            )

    with lifecycle_gate.releasing_character(lanlan_name):
        cancelled_tasks = await review.cancel_character_derived_tasks(
            lanlan_name,
            hold_until_publication=hold_derived_task_admission,
            claim_token=derived_task_claim_token,
            claim_generation=derived_task_claim_generation,
            **({"workshop_character_uid": workshop_character_uid} if workshop_character_uid is not None else {}),
        )
        if cancelled_tasks is None:
            return JSONResponse(
                {
                    "status": "cancelled",
                    "character_name": lanlan_name,
                    "message": "release claim was already withdrawn",
                },
                status_code=409,
            )
        # The publication hold above prevents queued/new work from reopening the
        # engine. Requests admitted before the hold keep their request-local lease;
        # drain them and their spawned post-turn tasks before disposing any manager.
        from . import outbox_infra, post_turn

        # A cloud download can reopen the same name without a publication hold.
        # Its new roster may be visible before an earlier replay scan finishes.
        outbox_infra._invalidate_resumed_outbox_replays(lanlan_name)

        # One budget for the whole release: drain plus both lock waits must fit caller
        # timeouts, or abandoned/compensated calls still dispose in the background.
        deadline = (
            asyncio.get_running_loop().time()
            + _CHARACTER_REQUEST_DRAIN_TIMEOUT_SECONDS
        )
        # Draining and post-turn cancellation both require publication hold blocking new admission.
        # Callers without holds (e.g. cloud downloads) leave characters alive; draining cannot
        # reach zero amid new requests, and cancellation cannot prevent new tasks a millisecond later.
        # Workshop deletion, like ordinary deletion, holds admission through publication.
        holding_publication = review.is_character_publication_held(lanlan_name)
        cancelled_post_turn_tasks = 0
        drained = True
        if holding_publication:
            # Post-turn tasks lack foreground leases and still write fact / mention / reflection for old
            # names during foreground drain. Cancel registered tasks first, drain foreground requests,
            # then cancel again because admitted requests can spawn tasks during draining.
            cancelled_post_turn_tasks = await post_turn.cancel_character_post_turn_tasks(
                lanlan_name
            )
            drained = await _wait_for_character_requests(lanlan_name, deadline)
            cancelled_post_turn_tasks += (
                await post_turn.cancel_character_post_turn_tasks(lanlan_name)
            )

        async def _fail_release(message: str, status_code: int):
            await review.release_character_derived_task_admission_claim(
                lanlan_name,
                derived_task_claim_token,
            )
            if holding_publication:
                outbox_infra._schedule_resumed_outbox_replay(lanlan_name)
            logger.warning("[MemoryServer] 释放角色 %s 中止：%s", lanlan_name, message)
            return JSONResponse(
                {
                    "status": "error",
                    "character_name": lanlan_name,
                    "message": message,
                },
                status_code=status_code,
            )

        if not drained:
            return await _fail_release(
                "timed out draining admitted character writes", 503,
            )
        # Retirement closes periodic admission even for non-holding releases.
        # Never wait for an old worker under the settle or reload lock.
        try:
            periodic_drained = await lifecycle_gate.wait_for_periodic_writes(
                lanlan_name, deadline,
            )
        except asyncio.CancelledError:
            await _fail_release("cancelled draining periodic character writes", 503)
            raise
        if not periodic_drained:
            return await _fail_release("timed out draining periodic character writes", 503)
        # Bind the same object: _get_settle_lock is a function; separate acquire/release calls risk
        # different instances (tests sometimes patch it to return fresh locks).
        settle_lock = _get_settle_lock(lanlan_name)
        if not await _acquire_within_deadline(settle_lock, deadline):
            return await _fail_release("timed out acquiring the settle lock", 503)
        try:
            if not await _acquire_within_deadline(_reload_lock, deadline):
                return await _fail_release("timed out acquiring the reload lock", 503)
            try:
                # Only a rename needs the process-local recent batch on disk. Main takes its
                # snapshot after this response and cannot see Memory Server's pending registry.
                if flush_recent_pending and review.is_character_derived_task_claim_active(
                    lanlan_name, derived_task_claim_token,
                ):
                    if recent_history_manager is None or asyncio.get_running_loop().time() >= deadline:
                        return await _fail_release("cannot flush pending recent history", 503)
                    try:
                        await recent_history_manager.flush_pending_for_rename(
                            lanlan_name, deadline=deadline,
                        )
                    except asyncio.CancelledError:
                        await _fail_release("cancelled flushing pending recent history", 503)
                        raise
                    except TimeoutError:
                        return await _fail_release("timed out flushing pending recent history", 503)
                    except Exception as exc:
                        return await _fail_release(
                            f"failed to persist pending recent history ({type(exc).__name__})", 503,
                        )
                    if asyncio.get_running_loop().time() >= deadline:
                        return await _fail_release("timed out flushing pending recent history", 503)
                # Drain/lock waits may exceed caller timeout, after main-process compensation releases
                # this claim and reopens admission; do not secretly dispose afterward.
                if not review.is_character_derived_task_claim_active(
                    lanlan_name, derived_task_claim_token,
                ):
                    if holding_publication:
                        outbox_infra._schedule_resumed_outbox_replay(lanlan_name)
                    logger.warning(
                        "[MemoryServer] 角色 %s 的释放声明已被撤回，跳过 dispose",
                        lanlan_name,
                    )
                    return JSONResponse(
                        {
                            "status": "cancelled",
                            "character_name": lanlan_name,
                            "message": "release claim was withdrawn while draining",
                        },
                        status_code=409,
                    )
                try:
                    scanned_managers, released_managers = (
                        _dispose_character_engines_across_generations(lanlan_name)
                    )
                    logger.info(
                        "[MemoryServer] 已扫描角色 %s 的 %d 个 TimeIndexedMemory 实例，"
                        "实际释放 %d 个 SQLite 引擎并排空 %d 个派生任务",
                        lanlan_name,
                        scanned_managers,
                        released_managers,
                        cancelled_tasks + cancelled_post_turn_tasks,
                    )
                    return {
                        "status": "success",
                        "character_name": lanlan_name,
                        "cancelled_derived_tasks": cancelled_tasks,
                        "derived_task_claim_token": derived_task_claim_token,
                        **({"workshop_character_uid": workshop_character_uid} if workshop_character_uid else {}),
                        **({"recent_pending_flushed": True} if flush_recent_pending else {}),
                    }
                except Exception as exc:
                    return await _fail_release(str(exc), 500)
            finally:
                _reload_lock.release()
        finally:
            settle_lock.release()


# Global controlling server shutdown.
shutdown_event = asyncio.Event()
# Global controlling responses to exit requests.
enable_shutdown = False


# Per-character settlement locks serialize recent/timeindex writes and /new_dialog reads.
# Summary LLM calls always run in the background worker outside this lock.
_settle_locks: dict[str, asyncio.Lock] = {}


# Strong-reference registry prevents fire-and-forget task garbage collection.
_BACKGROUND_TASKS: set[asyncio.Task] = set()


async def _reset_confirmed_at_for_all_characters() -> int:
    """On→off migration: reset the confirmed_at anchor of every character's confirmed reflections.

    Called by update_powerful_memory_config in main_routers/memory_router/settings.py — only
    runs on the prev=True, new=False transition. Lets the time-driven fallback run
    the full 14-day clock, avoiding the jarring "old confirmed entries get bulk
    promoted immediately after switching off" experience.

    Returns the real number of migrated entries. **Raises on unrecoverable failures
    (reflection_engine not initialized / character list load failure)** so the
    caller endpoint can distinguish "genuinely 0 entries" (characters loaded but
    nothing needed resetting) from "never ran" (early failure). CodeRabbit PR #997
    feedback: previously both early-failure paths returned 0 → the endpoint wrapped
    it as ok=true, count=0 → upstream memory_router misread it as success →
    persisted powerful_memory_enabled=False → old confirmed_at permanently missed
    migration.
    """
    if reflection_engine is None:
        raise RuntimeError(
            "reflection_engine 未初始化（memory_server limited-mode 或 startup 未完成）"
        )
    character_data = await _config_manager.aload_characters()
    catgirl_names = list(character_data.get('猫娘', {}).keys())
    # Empty character lists are valid zero-migration cases; return zero normally.
    total = 0
    for name in catgirl_names:
        try:
            count = await reflection_engine.areset_confirmed_at_to_now(name)
            total += count
        except Exception as e:
            # One character's failure is nonfatal: log and continue; final count reflects successful entries.
            logger.warning(f"[Memory] migration {name} 重置失败（其他角色继续）: {e}")
    return total


def _get_settle_lock(character_name: str) -> asyncio.Lock:
    """Get the settle lock for the given character (lazily created)"""
    if character_name not in _settle_locks:
        _settle_locks[character_name] = asyncio.Lock()
    return _settle_locks[character_name]


# A settle-lock wait longer than this logs a stall report (see utils/stall_report.py) and keeps waiting.
_SETTLE_STALL_REPORT_AFTER_SECONDS = 10.0


@asynccontextmanager
async def _hold_settle_lock_reporting_stalls(character_name: str, where: str):
    """``async with _get_settle_lock(name)`` that logs once when the wait looks stuck.

    The wait itself is unchanged (same queue position, no timeout); a timer on
    the loop only reports, including every task's stack, so the holder shows up.
    """
    lock = _get_settle_lock(character_name)
    loop = asyncio.get_running_loop()
    started = loop.time()

    def _report():
        from utils.stall_report import report_stall
        report_stall(
            f"{where} 等待角色 {character_name} 的 settle 锁已 {loop.time() - started:.1f}s，仍在等待",
            loop=loop,
        )

    timer = loop.call_later(_SETTLE_STALL_REPORT_AFTER_SECONDS, _report)
    # Drive the lock through its context-manager protocol: tests stand in
    # objects that only implement __aenter__/__aexit__.
    try:
        await lock.__aenter__()
    finally:
        timer.cancel()
    try:
        yield
    except BaseException as error:
        if not await lock.__aexit__(type(error), error, error.__traceback__):
            raise
    else:
        await lock.__aexit__(None, None, None)


def _spawn_background_task(coro) -> asyncio.Task:
    """Create a background task with strong reference + exception logging.

    Detached work never inherits the caller's admission lease. That lease means
    "an admitted request is still running and release will wait for it"; a
    fire-and-forget task outlives the request and is not waited for, so keeping
    the lease would let it reopen the engine after disposal.
    """
    return lifecycle_gate.spawn_detached_task(coro)


def _track_background_task(task: asyncio.Task) -> asyncio.Task:
    """Keep detached work alive and report any failure on completion."""
    return lifecycle_gate.track_background_task(task)


@app.post("/shutdown")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="process-wide server shutdown control endpoint",
)
async def shutdown_memory_server():
    """Receive the shutdown signal from main_server"""
    global enable_shutdown
    if not enable_shutdown:
        logger.warning("收到关闭信号，但当前模式不允许响应退出请求")
        return {"status": "shutdown_disabled", "message": "当前模式不允许响应退出请求"}
    
    try:
        logger.info("收到来自main_server的关闭信号")
        shutdown_event.set()
        return {"status": "shutdown_signal_received"}
    except Exception as e:
        logger.error(f"处理关闭信号时出错: {e}")
        return {"status": "error", "message": str(e)}


async def _bootstrap_embedding_worker() -> None:
    """Bootstrap the vector warmup / dedup worker in the background after ready.

    The heavy import (``memory.embedding_worker`` pulls in the embedding stack
    ~0.6s) and service construction (``get_embedding_service()`` may probe/load a
    model) all run inside ``to_thread`` without blocking the event loop;
    ``start()`` is lightweight (just ``create_task``) and is called back on the
    loop. The worker has its own warmup delay and degrades gracefully when vectors
    are unavailable, so moving it off the memory startup critical path has zero
    impact on greeting.

    ⚠️ Deliberately does **not** pass the manager as a parameter: the worker's
    getters (``lambda: persona_manager`` etc.) must resolve to the module globals,
    so that after /reload rebinds the globals the next sweep sees the new
    instances. Passing parameters would let the closure capture the startup-era
    old instances, bypassing the worker's designed reload-staleness protection.
    """
    global embedding_warmup_worker
    try:
        def _build():
            from memory.embedding_worker import EmbeddingWarmupWorker
            from config import VECTORS_WARMUP_DELAY_SECONDS

            def _current_catgirl_names() -> list[str]:
                try:
                    data = _config_manager.load_characters()
                    return list((data or {}).get('猫娘', {}).keys())
                except Exception:
                    return []

            worker = EmbeddingWarmupWorker(
                get_persona_manager=lambda: persona_manager,
                get_reflection_engine=lambda: reflection_engine,
                get_fact_store=lambda: fact_store,
                get_character_names=_current_catgirl_names,
                warmup_delay_seconds=VECTORS_WARMUP_DELAY_SECONDS,
                get_dedup_resolver=lambda: fact_dedup_resolver,
                get_experience_store=lambda: experience_store,
                # The same barrier brackets reload and scoped forget. A sweep
                # that captured old managers must finish saving before either
                # operation can erase through replacement instances.
                get_sweep_barrier=lambda: _reload_lock,
                # Inference runs outside that barrier; a name released for a
                # rename/delete meanwhile must not be written back.
                is_character_writable=_is_character_publication_admitted,
            )
            return worker

        worker = await asyncio.to_thread(_build)
        # Workers/resolvers read globals via getters, inherently reload-safe.
        embedding_warmup_worker = worker
        embedding_warmup_worker.start()
    except Exception as e:
        logger.warning(f"[Memory] embedding worker bootstrap failed: {e}")
        embedding_warmup_worker = None
        # Resolver already published during core initialization; optional-worker failure cannot affect deletion queues.


async def ensure_memory_server_runtime_initialized(*, reason: str = "") -> bool:
    from . import (
        evidence_loops,
        habitual_phrase_loop,
        outbox_infra,
        received_extraction,
        refine_loops,
        routes,
        signal_extraction,
    )

    global recent_history_manager, settings_manager, time_manager, fact_store
    global persona_manager, reflection_engine, cursor_store, outbox, event_log, reconciler
    global embedding_warmup_worker, fact_dedup_resolver, pinned_fact_store, experience_store, user_profile_store
    global _memory_runtime_init_completed, _memory_background_tasks_started, _recent_sync_wake_task

    if _memory_runtime_init_completed:
        return False

    async with _memory_runtime_init_lock:
        if _memory_runtime_init_completed:
            return False

        bootstrap_ok = False
        if is_cloudsave_disabled():
            logger.warning("[Memory] 跳过 cloudsave 环境 bootstrap：cloudsave 已为本次会话禁用")
        else:
            try:
                bootstrap_local_cloudsave_environment(_config_manager)
                bootstrap_ok = True
            except Exception as e:
                logger.warning(f"[Memory] cloudsave 环境 bootstrap 失败，后续 cloudsave 相关操作可能降级: {e}")

        try:
            from memory import migrate_to_character_dirs

            _config_manager.ensure_memory_directory()
            _char_data = await _config_manager.aload_characters()
            _catgirl_names = list(_char_data.get('猫娘', {}).keys())
            await asyncio.to_thread(migrate_to_character_dirs, _config_manager.memory_dir, _catgirl_names)
        except Exception as _e:
            logger.warning(f"[Memory] 目录迁移失败: {_e}")

        recent_history_manager = CompressedRecentHistoryManager()
        from memory.experiences import ExperienceStore
        experience_store = ExperienceStore(_config_manager)
        recent_history_manager.experience_store = experience_store
        settings_manager = ImportantSettingsManager()
        time_manager = _construct_time_indexed_memory(recent_history_manager)
        fact_store = _construct_with_shared_state(
            FactStore,
            time_indexed_memory=time_manager,
            shared_state=_store_state_container.facts,
        )
        # Queue erasure is part of the privacy runtime, not the optional
        # vector worker. Construct the lightweight resolver before ready so
        # scoped_forget remains available while embedding bootstrap is still
        # running or when that best-effort bootstrap fails.
        from memory.fact_dedup import FactDedupResolver
        fact_dedup_resolver = FactDedupResolver(fact_store)
        # Reverse reference: FactStore Stage-2 near-duplicates enter this LLM arbitration queue.
        fact_store.attach_dedup_resolver(fact_dedup_resolver)
        event_log = EventLog()
        persona_manager = _construct_with_shared_state(
            PersonaManager,
            event_log=event_log,
            shared_state=_store_state_container.persona,
        )
        reflection_engine = _construct_with_shared_state(
            ReflectionEngine,
            fact_store,
            persona_manager,
            event_log=event_log,
            shared_state=_store_state_container.reflection,
        )
        from memory.pinned_facts import PinnedFactStore
        pinned_fact_store = PinnedFactStore(persona_manager=persona_manager)
        fact_store.attach_pinned_fact_store(pinned_fact_store)
        try:
            from memory.user_profile import UserProfileStore
            user_profile_store = UserProfileStore(config_manager=_config_manager)
        except Exception as e:
            logger.warning(f"[MemoryServer] user_profile_store 初始化失败（降级跳过）: {e}")
            user_profile_store = None
        cursor_store = CursorStore()
        outbox = Outbox()
        reconciler = Reconciler(event_log)
        _register_evidence_handlers(reconciler, persona_manager, reflection_engine)
        from .long_term_sync import register_replay
        register_replay(reconciler, persona_manager, fact_store)
        from memory.analytics.snapshots import register_snapshot_restore_replay
        register_snapshot_restore_replay(
            reconciler, persona_manager=persona_manager, fact_store=fact_store,
            reflection_engine=reflection_engine,
        )

        try:
            from utils.token_tracker import TokenTracker, install_hooks

            install_hooks()
            TokenTracker.get_instance().start_periodic_save()
            # process dimension distinguishes session_start/session_end diagnostics across processes.
            TokenTracker.get_instance().record_app_start(process="memory_server")
        except Exception as e:
            logger.warning(f"[Memory] Token tracker init failed: {e}")

        # GeoIP warming: memory_server is separate; main-process warming affects only its class cache.
        # Without warming, outbox recovery / first memory-update free-route LLM calls read temporary mainland
        # snapshots while this process's probe just starts. Run after cloud-save bootstrap, matching
        # main_server's configuration-before-warming order. Custom API users wait zero time (no
        # probe; return True directly when snapshots lack region-sensitive URLs).
        try:
            if not await _config_manager.awarmup_region_check():
                logger.info("[GeoIP] memory_server 预热未拿到区域结论，后续调用按退避重试")
        except Exception:
            logger.debug("[GeoIP] memory_server 预热失败，留给后续调用重试", exc_info=True)

        await gates._aload_maint_state()

        # Speaker-trust pool. Must come after the cloudsave bootstrap and
        # ``ensure_memory_directory`` above, because ``pool_path()`` reads
        # ``memory_dir``. It is a MODULE-LEVEL singleton in ``memory.trust_store``
        # and deliberately not hung off the runtime globals, so
        # ``reload_memory_components()`` does not touch it and no
        # ``_share_trust_write_state`` shim is needed (contrast
        # ``_store_state_container`` for reload-rebuilt stores).
        from memory import trust_store
        await trust_store.aload_pool()

        catgirl_names: list[str] = []
        try:
            character_data = await _config_manager.aload_characters()
            catgirl_names = list(character_data.get('猫娘', {}).keys())
            if catgirl_names:
                # A Memory Browser restore interrupted by a crash is finished,
                # where it is still in effect, before the persona check below
                # can rewrite persona.json
                # (card sync, cold-copy drop); its replay handler would then
                # see a third version and leave memories from two points in
                # time. The full reconcile further down replays it again as a
                # no-op and advances the sentinel.
                from memory.event_log import EVT_MEMORY_SNAPSHOT_RESTORED

                async def _finish_pending_restore(n: str) -> bool:
                    try:
                        if await reconciler.arun_pending_ahead(n, EVT_MEMORY_SNAPSHOT_RESTORED):
                            logger.info(f"[Memory] {n}: 已补完上次被打断的快照恢复")
                        return True
                    except Exception as e:
                        logger.warning(
                            f"[Memory] {n}: 补完被打断的快照恢复失败，本次启动不做 persona 检查，"
                            f"留待下次启动续做: {e}"
                        )
                        return False

                finished = await asyncio.gather(
                    *(_finish_pending_restore(n) for n in catgirl_names),
                )
                # Best effort: a character whose restore raised skips this
                # check, so it does not rewrite persona.json now. A False
                # return is not a failure: no record was in effect (for
                # instance a partly applied restore whose snapshot is gone,
                # which is skipped rather than finished), and the check runs.
                # Later steps (reconcile, migrations, card sync on first use)
                # may still write it before the next start retries.
                checked = [n for n, ok in zip(catgirl_names, finished) if ok]
                results = await asyncio.gather(
                    *(persona_manager.aensure_persona(n) for n in checked),
                    return_exceptions=True,
                )
                for name, result in zip(checked, results):
                    if isinstance(result, Exception):
                        logger.warning(
                            f"[Memory] Persona 迁移检查失败: {name}: {result}",
                            exc_info=result,
                        )
            logger.info(f"[Memory] Persona 迁移检查完成，角色数: {len(catgirl_names)}")
        except Exception as e:
            logger.warning(f"[Memory] Persona 迁移检查失败: {e}")

        async def _reconcile_one(n: str):
            try:
                applied = await reconciler.areconcile(n)
                if applied:
                    logger.info(f"[Memory] reconciler {n}: 重放 {applied} 条事件")
            except Exception as e:
                logger.warning(f"[Memory] reconciler {n} replay 失败: {e}")

        # Reconcile must finish completely before outbox recovery starts any operation.
        # Both write the same views but read asymmetrically: reconcile handlers
        # load-modify-save under EventLog locks, while live reflection/persona writers
        # first read entire snapshots **outside** locks before record_and_save writes
        # (memory/reflection/evidence_flow.py). Overlap lets live writers overwrite repaired
        # views with pre-replay snapshots after the sentinel already passed that event;
        # it never replays again, causing silent permanent loss.
        # Recovery operations are fire-and-forget tasks (_replay_pending_outbox awaits only
        # scanning); reconcile is fully awaited, so running it first prevents overlap.
        # No reverse dependency: record_and_save performs append+apply+save together,
        # requiring no reconcile reapplication. RFC explicitly forbids depending on outbox effects
        # being visible first (startup recovery in docs/design/memory-event-log-rfc.md).
        # Bonus: recovered operations read repaired views, not crash leftovers.
        if catgirl_names:
            await asyncio.gather(
                *(_reconcile_one(n) for n in catgirl_names),
                return_exceptions=True,
            )

        try:
            await outbox_infra._replay_pending_outbox()
        except Exception as e:
            logger.warning(f"[Outbox] 启动补跑顶层失败: {e}")

        async def _migrate_one(n: str):
            try:
                await evidence_loops._aone_shot_migration_if_needed(n)
            except Exception as e:
                logger.warning(f"[Memory] {n} evidence 迁移失败: {e}")
            try:
                await evidence_loops._aone_shot_archive_migration_if_needed(n)
            except Exception as e:
                logger.warning(f"[Memory] {n} archive 迁移失败: {e}")

        if catgirl_names:
            await asyncio.gather(
                *(_migrate_one(n) for n in catgirl_names),
                return_exceptions=True,
            )

        if bootstrap_ok:
            # ⚠ Decide and write within one locked transaction. Former implicit atomicity from no await
            # blocks only same-loop coroutines. In merged mode storage routes share this process,
            # but write in worker threads, allowing MAINTENANCE_READONLY commits
            # between decision and write, then unconditional NORMAL overwrite here,
            # leaving pending migration without a write gate.
            with root_state_transaction():
                current_root_state = _config_manager.load_root_state()
                if should_write_root_mode_normal_after_startup(current_root_state):
                    try:
                        set_root_mode(
                            _config_manager,
                            ROOT_MODE_NORMAL,
                            current_root=str(_config_manager.app_docs_dir),
                            last_known_good_root=str(_config_manager.app_docs_dir),
                            last_successful_boot_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                        )
                    except Exception as e:
                        logger.warning(f"[Memory] 写入启动成功标记失败: {e}")
                else:
                    logger.info(
                        "[Memory] 跳过 ROOT_MODE_NORMAL 写入，当前仍处于阻断态: %s",
                        current_root_state.get("mode") or ROOT_MODE_NORMAL,
                    )
        else:
            logger.warning("[Memory] 跳过 ROOT_MODE_NORMAL 写入：cloudsave bootstrap 未成功")

        if not _memory_background_tasks_started:
            from services.chat_sync.recent_wake import forward_recent_memory_changes
            _recent_sync_wake_task = _spawn_background_task(forward_recent_memory_changes())
            loop_scheduler.track_task(
                "rebuttal",
                _spawn_background_task(evidence_loops._periodic_rebuttal_loop()),
            )
            loop_scheduler.track_task(
                "auto_promote",
                _spawn_background_task(evidence_loops._periodic_auto_promote_loop()),
            )
            loop_scheduler.track_task(
                "idle_maintenance",
                _spawn_background_task(evidence_loops._periodic_idle_maintenance_loop()),
            )
            if EVIDENCE_SIGNAL_CHECK_ENABLED:
                loop_scheduler.track_task(
                    "signal_extraction",
                    _spawn_background_task(signal_extraction._periodic_signal_extraction_loop()),
                )
            loop_scheduler.track_task(
                "received_extraction",
                _spawn_background_task(received_extraction._periodic_received_extraction_loop()),
            )
            from memory import organizer
            from . import long_term_sync
            # Organizer-only engine work asks this before it runs.
            organizer.set_gate(long_term_sync.organizes)
            loop_scheduler.track_task(
                "organizer",
                _spawn_background_task(long_term_sync._periodic_organizer_loop()),
            )
            loop_scheduler.track_task(
                "archive_sweep",
                _spawn_background_task(evidence_loops._periodic_archive_sweep_loop()),
            )
            # events.ndjson applied-history pruning; first round 300 s after startup.
            loop_scheduler.track_task(
                "event_log_compact",
                _spawn_background_task(evidence_loops._periodic_event_log_compact_loop()),
            )
            # Habitual-phrase avoid list: local mining only, idle-gated, about daily per character.
            loop_scheduler.track_task(
                "habitual_phrases",
                _spawn_background_task(habitual_phrase_loop._periodic_habitual_phrase_loop()),
            )
            loop_scheduler.track_task(
                "new_dialog_qps_log",
                _spawn_background_task(routes._periodic_new_dialog_qps_log_loop()),
            )
            if MEMORY_RECHECK_ENABLED:
                loop_scheduler.track_task(
                    "slow_memory_recheck",
                    _spawn_background_task(evidence_loops._periodic_slow_memory_recheck_loop()),
                )
            # Phase A-4 / A-5: MemoryRefineEngine cron integration.
            loop_scheduler.track_task(
                "persona_refine",
                _spawn_background_task(refine_loops._periodic_persona_refine_loop()),
            )
            loop_scheduler.track_task(
                "reflection_refine",
                _spawn_background_task(refine_loops._periodic_reflection_refine_loop()),
            )
            loop_scheduler.track_task(
                "reflection_synthesis",
                _spawn_background_task(refine_loops._periodic_reflection_synthesis_loop()),
            )
            # Group-memory series 5/7: lightweight scoped refine cron.
            loop_scheduler.track_task(
                "scoped_refine",
                _spawn_background_task(refine_loops._periodic_scoped_refine_loop()),
            )
            # Weekly introspection over the injected persona block.
            loop_scheduler.track_task(
                "introspection",
                _spawn_background_task(refine_loops._periodic_introspection_loop()),
            )
            # Keyed-write auxiliary data: expired staged leftovers and tombstones (key records retained permanently).
            # Background work does not block startup.
            from . import idempotency
            _spawn_background_task(idempotency.cleanup_expired(list(catgirl_names)))
            _memory_background_tasks_started = True

        # memory-enhancements P2: vector embedding warmup + backfill worker.
        # Imports (embedding stack ~0.6s) and construction formerly ran synchronously in startup;
        # uvicorn waits for handler completion before opening ports, delaying memory readiness
        # ~1.3s (further amplified by merged-process serialization). Worker is optional,
        # already delays warm-up, and greetings need no vectors. Move to background tasks,
        # with heavy work entirely in to_thread, never blocking event loop / port readiness.
        _spawn_background_task(_bootstrap_embedding_worker())

        # Public knowledge: own root, own DB, own tasks; started in the
        # background so a slow or broken knowledge root never delays memory.
        try:
            from . import knowledge_routes
            knowledge_dir = getattr(_config_manager, "knowledge_dir", None)
            if knowledge_dir is not None:
                knowledge_routes.spawn_knowledge_runtime(knowledge_dir)
        except Exception as e:
            logger.warning(f"[Memory] knowledge runtime 启动失败（不影响记忆）: {e}")

        # Warm the default tiktoken encoder off-loop in memory_server's own process
        # so multi-process deployments do not pay cold load inside budgeted queries.
        try:
            from utils.module_warmup import start_memory_server_warmup
            start_memory_server_warmup()
        except Exception as e:
            logger.debug("[Memory] tokenize warmup skipped: %s", e)

        _memory_runtime_init_completed = True
        logger.info("[Memory] 运行态初始化完成 (reason=%s)", reason or "manual")
        return True


def _log_startup_identity(stage: str = "startup") -> None:
    """One info line identifying this build and where it reads memory from.

    Logged at ``startup`` (before the storage gate, so limited mode has it
    too) and again at ``continue`` when a limited-mode boot is released and
    the runtime actually initializes, so the release moment is visible in
    the log. ``_config_manager`` is a process-wide singleton, so both lines
    carry the same paths.

    The install dir (``sys.executable``'s folder) tells apart launches that
    share the same version and data root, e.g. a Steam install versus a
    standalone launcher. Paths only, no conversation content, so logger is ok.
    Never raises: a diagnostics line must not block startup.
    """
    try:
        import os
        import sys

        from config import APP_VERSION

        # Same detection as launcher_core.bootstrap.IS_FROZEN (PyInstaller
        # sets sys.frozen, Nuitka injects __compiled__).
        frozen = bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()
        install_dir = (
            os.path.dirname(os.path.abspath(sys.executable)) if sys.executable else "unknown"
        )
        logger.info(
            "[Memory] N.E.K.O %s stage=%s frozen=%s install_dir=%s data_root=%s memory_dir=%s",
            APP_VERSION,
            stage,
            frozen,
            install_dir,
            getattr(_config_manager, "app_docs_dir", None),
            getattr(_config_manager, "memory_dir", None),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Memory] startup identity log failed (stage=%s): %s", stage, exc)


@app.on_event("startup")
async def startup_event_handler():
    """Initialization at application startup"""
    # Same floor as the main server: Python's default (cpu + 4) leaves low-end machines
    # with a handful of workers shared by every to_thread read and lock wait.
    configure_default_executor(asyncio.get_running_loop(), logger=logger)
    # This process is the directive store's writer; only the writer rewrites
    # old directive files on disk (memory.user_directives schema-2 migration).
    from memory.user_directives import enable_on_disk_migration
    enable_on_disk_migration()
    # Logged before the storage gate so limited-mode boots carry it too.
    _log_startup_identity()
    blocking_reason = await asyncio.to_thread(get_storage_startup_blocking_reason, _config_manager)
    if blocking_reason:
        logger.info(
            "[Memory] 检测到存储启动阻断态，先保持 limited-mode，等待网页端放行: %s",
            blocking_reason,
        )
        return

    await ensure_memory_server_runtime_initialized(reason="startup")


@app.post("/internal/storage/startup/continue")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="process-wide storage startup gate control endpoint",
)
async def continue_storage_startup(payload: ContinueStorageStartupRequest | None = None):
    global _memory_storage_blocked_after_init
    blocking_reason = await asyncio.to_thread(get_storage_startup_blocking_reason, _config_manager)
    if blocking_reason:
        return JSONResponse(
            status_code=409,
            content={
                "ok": False,
                "error_code": "storage_startup_blocked",
                "blocking_reason": blocking_reason,
                "error": "当前存储状态仍需选择、迁移或恢复，暂时不能释放 memory server 启动闸门。",
            },
        )

    try:
        initialized = await ensure_memory_server_runtime_initialized(
            reason=str(getattr(payload, "reason", "") or "storage_selection_continue_current_session"),
        )
        _memory_storage_blocked_after_init = False
        if initialized:
            # Log the identity again when the limited-mode release actually
            # initializes the runtime, to mark the release moment in the log.
            _log_startup_identity(stage="continue")
        return {
            "ok": True,
            "initialized": bool(initialized),
        }
    except Exception as e:
        logger.error(f"[Memory] 释放 limited-mode 启动失败: {e}", exc_info=True)
        return JSONResponse(
            status_code=500,
            content={
                "ok": False,
                "error": str(e),
            },
        )


@app.post("/internal/storage/startup/block")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="process-wide storage startup gate control endpoint",
)
async def block_storage_startup(payload: ContinueStorageStartupRequest | None = None):
    global _memory_storage_blocked_after_init
    reason = str(getattr(payload, "reason", "") or "").strip()
    _memory_storage_blocked_after_init = True
    logger.warning("[Memory] limited-mode restored after main_server startup failure: %s", reason or "-")
    return {
        "ok": True,
        "limited_mode": True,
        "reason": reason,
    }


@app.post("/internal/memory/reset_confirmed_at")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="global all-character config migration when disabling powerful memory",
)
async def internal_reset_confirmed_at():
    """Powerful-memory ON→OFF migration: reset the confirmed_at anchor of every
    character's confirmed reflections to now.

    main_routers/memory_router/settings.py triggers this endpoint over HTTP — the helper
    ``_reset_confirmed_at_for_all_characters`` depends on this process's
    ``reflection_engine`` global, and must run inside the memory_server process to
    get the correct instance (the main_server process can import the
    memory_server module, but that's a fresh copy where ``reflection_engine`` is
    None, making the call a no-op).
    """
    try:
        count = await _reset_confirmed_at_for_all_characters()
        return {"ok": True, "count": count}
    except Exception as e:
        logger.warning(f"[Memory] reset_confirmed_at migration 失败: {e}")
        return {"ok": False, "error": str(e), "count": 0}


@app.on_event("shutdown")
async def shutdown_event_handler():
    """Cleanup at application shutdown"""
    global _memory_background_tasks_started, _recent_sync_wake_task
    logger.info("Memory server正在关闭...")
    save_wait_deadline = asyncio.get_running_loop().time() + _SHUTDOWN_SAVE_WAIT_DEADLINE_SECONDS
    # Queue the final save before the first cleanup wait: it runs on the save
    # worker while cleanup goes on, so a cleanup that stalls (a long-term memory
    # file commit close() has to wait for, SQLite, embedding), is cancelled or
    # is killed by the launcher cannot keep it from being queued.
    token_save = None
    try:
        from utils.token_tracker import TokenTracker
        token_save = TokenTracker.get_instance().submit_save(report_timeout=1.0)
    except Exception:
        pass  # Best-effort final flush; atexit retries any unpersisted deltas.
    from .long_term_sync import close as close_long_term_sync
    await close_long_term_sync()
    await loop_scheduler.stop_all(timeout=_SHUTDOWN_LOOP_STOP_TIMEOUT_SECONDS)
    _memory_background_tasks_started = False
    if _recent_sync_wake_task is not None:
        wake_task = _recent_sync_wake_task
        _recent_sync_wake_task = None
        wake_task.cancel()
        await asyncio.gather(wake_task, return_exceptions=True)
    if _pending_reload_reconcile_tasks:
        pending_reconciles = list(_pending_reload_reconcile_tasks)
        _pending_reload_reconcile_tasks.clear()
        for t in pending_reconciles:
            t.cancel()
        await asyncio.gather(*pending_reconciles, return_exceptions=True)
    # P2 vector worker: kick off stop() as a task before we touch the
    # reload lock so its bounded 2s wait overlaps with manager cleanup
    # below instead of serializing in front of it.
    worker_stop_task: asyncio.Task | None = None
    if embedding_warmup_worker is not None:
        worker_stop_task = asyncio.create_task(embedding_warmup_worker.stop())
    # Knowledge borrows the same EmbeddingService; stop its background work
    # alongside the worker so both are quiet before the service is released.
    from . import knowledge_routes
    knowledge_stop_task = asyncio.create_task(knowledge_routes.stop_knowledge_runtime())

    async with _reload_lock:
        managers_to_cleanup = lifecycle_gate.drain_time_managers_for_shutdown()

    async def _cleanup_one(m: TimeIndexedMemory) -> None:
        try:
            await asyncio.to_thread(m.cleanup)
        except Exception as cleanup_exc:
            logger.warning("[MemoryServer] 延迟释放 SQLite 引擎失败: %s", cleanup_exc)

    async def _await_worker_stop() -> None:
        try:
            await worker_stop_task  # type: ignore[arg-type]
        except Exception as e:
            logger.warning(f"[Memory] embedding worker stop 失败: {e}")

    async def _await_knowledge_stop() -> None:
        try:
            await knowledge_stop_task
        except Exception as e:
            logger.warning("[Memory] knowledge stop 失败: %s", e)

    shutdown_coros: list = [_cleanup_one(m) for m in managers_to_cleanup]
    if worker_stop_task is not None:
        shutdown_coros.append(_await_worker_stop())
    shutdown_coros.append(_await_knowledge_stop())
    if shutdown_coros:
        await asyncio.gather(*shutdown_coros)
    # The worker is stopped before releasing the process-scoped singleton, so
    # no background inference can retain or race the ONNX/tokenizer instances.
    try:
        from memory.embeddings import release_embedding_service

        await release_embedding_service()
    except Exception as e:
        logger.warning("[Memory] embedding service release 失败: %s", e)
    try:
        from utils.http.pool_utils import is_loop_pool_cleanup_deferred

        defer_pool_cleanup = is_loop_pool_cleanup_deferred()
    except Exception:
        defer_pool_cleanup = False
    if not defer_pool_cleanup:
        try:
            from utils.llm_client.warm_pool import close_warm_chat_llms

            async with asyncio.timeout(2.0):
                await close_warm_chat_llms()
        except Exception as e:
            logger.debug("[Memory] llm_warm_pool 清理失败: %s", e)
        try:
            from utils.decision_client.adapters import aclose_decision_http_clients

            async with asyncio.timeout(2.0):
                await aclose_decision_http_clients()
        except Exception as e:
            logger.debug("[Memory] decision_http_client 清理失败: %s", e)
    # Waited for only now, so persistence cannot delay worker stop or
    # embedding/SQLite cleanup; it was queued before them (see above). The wait
    # is bounded (a stuck fsync, or a periodic report queued ahead of it) and
    # shielded: neither its deadline nor a cancellation cancels the save.
    # ``timeout_at`` rather than ``wait_for``: on 3.11 ``wait_for`` can turn a
    # caller's cancellation that races the result into a normal return. Done
    # is read off the thread's own future, which the event loop learns of only
    # a turn later.
    if token_save is not None and not token_save.done():
        try:
            async with asyncio.timeout_at(save_wait_deadline):
                await asyncio.shield(asyncio.wrap_future(token_save))
        except TimeoutError:
            if not token_save.done():
                logger.warning("[Memory] 最终统计保存未在关闭期限内完成，不再等待（保存线程继续执行）")
        except Exception:
            pass  # Best-effort final flush; atexit retries any unpersisted deltas.
    logger.info("Memory server已关闭")


@app.post("/reload")
@character_write_policy(
    CharacterWriteMode.EXEMPT,
    reason="process-wide component reload control endpoint",
)
async def reload_config(request: Request):
    """Reload the memory server config (used after a new character is created)"""
    try:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        raw_resume_names = payload.get("resume_derived_task_names", []) if isinstance(payload, dict) else []
        resume_names = {
            name for name in raw_resume_names
            if isinstance(name, str) and name
        } if isinstance(raw_resume_names, list) else set()
        raw_resume_generations = (
            payload.get("resume_derived_task_generations", {})
            if isinstance(payload, dict)
            else {}
        )
        resume_generations = {
            name: generation
            for name, generation in raw_resume_generations.items()
            if (
                isinstance(name, str)
                and name
                and isinstance(generation, int)
                and generation >= 0
            )
        } if isinstance(raw_resume_generations, dict) else {}
        raw_claim_releases = (
            payload.get("release_derived_task_claims", {})
            if isinstance(payload, dict)
            else {}
        )
        claim_releases = {
            name: {
                token for token in tokens
                if isinstance(token, str) and token
            }
            for name, tokens in raw_claim_releases.items()
            if (
                isinstance(name, str)
                and name
                and isinstance(tokens, list)
            )
        } if isinstance(raw_claim_releases, dict) else {}
        replay_released_outbox = isinstance(payload, dict) and payload.get("replay_released_outbox") is True
        publications = payload.get("workshop_publication_uids", {}) if isinstance(payload, dict) else {}
        if not isinstance(publications, dict):
            raise ValueError("Invalid Workshop publication map")
        success = await reload_memory_components(
            resume_derived_task_names=resume_names,
            resume_derived_task_generations=resume_generations,
            release_derived_task_claims=claim_releases,
            replay_released_outbox=replay_released_outbox,
            **({"workshop_publication_uids": publications} if publications else {}),
        )
        if success:
            return {"status": "success", "message": "配置已重新加载"}
        else:
            return {"status": "error", "message": "配置重新加载失败"}
    except Exception as e:
        logger.error(f"重新加载配置时出错: {e}", exc_info=True)
        return {"status": "error", "message": str(e)}


@app.post("/replay_character_outbox/{lanlan_name}")
@character_write_policy(CharacterWriteMode.PATH)
async def replay_character_outbox(lanlan_name: str):
    """Schedule pending work after the caller commits or rolls back a character change."""
    from . import outbox_infra

    name = validate_character_name_param(lanlan_name)
    outbox_infra._schedule_resumed_outbox_replay(name)
    return {"status": "success"}
