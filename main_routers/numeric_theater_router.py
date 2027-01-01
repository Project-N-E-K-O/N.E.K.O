"""Numeric v2 standalone-script HTTP API."""  # noqa: DOCSTRING_CJK

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext
import functools
import json
import logging
import re
from pathlib import Path
from typing import Any, Literal, Mapping
from urllib.parse import quote
from weakref import WeakValueDictionary

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from main_routers.shared_state import get_config_manager
from main_routers.system_router._shared import _validate_local_mutation_request
from services.theater.numeric_v2_usage import numeric_v2_usage_scope, with_numeric_v2_usage
from services.theater.numeric_v2_trace import text_trace_scope, trace_event, trace_state
from services.theater.numeric_v2 import NumericV2CompileError
from services.theater.numeric_v2_actor import (
    NumericV2Actor,
    NumericV2ActorError,
    NumericV2ActorUnavailableError,
)
from services.theater.numeric_v2_budget import (
    NUMERIC_V2_ACTOR_BUDGET_PROFILES,
    NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE,
)
from services.theater.numeric_v2_cast import NumericV2CastProjection
from services.theater.numeric_v2_identity import (
    numeric_v2_cast_binding,
    numeric_v2_cast_choices,
    numeric_v2_cast_enabled,
    numeric_v2_cast_options_path,
    numeric_v2_cast_switch,
    numeric_v2_cast_view,
    numeric_v2_catgirl_binding,
    numeric_v2_character_ids,
)
from services.theater.numeric_v2_maintenance import (
    delete_numeric_v2_story_transactionally,
    install_bundled_numeric_v2_packages,
    maintain_numeric_v2_storage_once,
    numeric_v2_story_recovery_pending,
)
from services.theater.numeric_v2_performance import MAX_CONTENT_BLOCKS, performance_content_blocks
from services.theater.numeric_v2_archive import (
    NumericV2ArchiveError,
    NumericV2ArchiveStore,
    build_numeric_v2_memory_messages,
)
from services.theater.numeric_v2_evaluator import (
    NumericV2EvaluatorUnavailableError,
    NumericV2MetricEvaluator,
)
from services.theater.numeric_v2_registry import (
    MAX_PACKAGE_BYTES,
    NumericV2PackageError,
    NumericV2PackageExistsError,
    NumericV2PackageNotFoundError,
    NumericV2PackageRegistry,
)
from services.theater.numeric_v2_runtime import (
    NumericV2DuplicateTurnError,
    NumericV2RevisionConflictError,
    NumericV2Runtime,
    NumericV2RuntimeError,
    TurnRequestV2,
)
from services.theater.paths import theater_root
from services.theater.numeric_v2_storage_transaction import run_storage_mutation
from services.theater.numeric_v2_store import (
    list_numeric_v2_sessions,
    numeric_v2_story_session_guard,
    NumericV2SessionExistsError,
    NumericV2SessionNotFoundError,
    NumericV2StoreError,
    NumericV2StoreRevisionConflictError,
)
from services.theater.numeric_v2_workflow import (
    execute_numeric_v2_turn,
    generate_validated_opening,
)
from services.theater.tts_bridge import speak_committed_line
from utils.cloudsave_runtime import (
    WRITE_BLOCKING_MODES,
    MaintenanceModeError,
    assert_cloudsave_writable,
    cloudsave_writable_transaction,
    maintenance_error_payload,
)
from utils.character_memory import character_config_mutation_lock
from utils.file_utils import atomic_write_json
from utils.takeover_lease import (
    LeasePhase,
    TakeoverConflictError,
    TakeoverKind,
    TakeoverLease,
    get_takeover_lease_registry,
)


class _NumericTheaterRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request):
            try:
                return await handler(request)
            except ValueError as exc:
                # Only stable domain reason codes are safe client errors.
                return _domain_value_error(exc, 400)

        return handle


router = APIRouter(prefix="/api/theater-numeric", tags=["theater-numeric-v2"], route_class=_NumericTheaterRoute)


def _domain_value_error(exc: ValueError, status_code: int):
    reason = str(exc)
    if reason not in {
        "client_turn_id_invalid", "base_revision_invalid", "revision_invalid",
        "current_node_id_invalid", "node_turn_count_invalid", "lifecycle_revision_invalid",
        "forgotten_through_revision_invalid",
    } and not re.fullmatch(r"(?:numeric_|current_catgirl_|catgirl_|story_|session_)[a-z0-9_]+", reason):
        raise exc
    return _error(reason, status_code)
def _archive_scan_reason(exc: BaseException) -> str:
    """Name an aborted receipt scan by its domain reason, never by an OS message."""

    reason = str(exc)
    return reason if re.fullmatch(r"numeric_[a-z0-9_]+", reason) else "numeric_end_receipt_read_failed"


logger = logging.getLogger(__name__)
# Local variables strongly hold locks during requests; afterward weak maps reclaim distinct request IDs to avoid unbounded long-running growth.
_speak_request_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_speak_request_results: dict[str, dict[str, Any]] = {}
# Archive receipts persist idempotence; in-process locks cover only concurrency windows, not permanent receipt-ID retention.
_archive_request_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# One in-flight submission per (session, client_turn_id): a concurrent retry waits
# for the first request and then takes the idempotent replay path instead of
# calling the model a second time and losing the commit race.
_turn_request_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# Archive and forget await the memory service without the global character lock,
# because that lock also serialises ordinary character switch/save/rename/delete.
# This per-story lock keeps them ordered against the theater lifecycle writes that
# used to rely on the global lock (restart replacement, resume, package deletion).
# Lock order: memory operation lock -> character lock -> story guard.
_memory_operation_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
# Track explicit TakeoverKind.THEATER handles keyed by (catgirl_name, claim_id)
# so requests refresh/release by handle generation and stay isolated from legacy
# theater_activity mutations when carrying a claim_id.
_theater_activity_leases: dict[tuple[str, str], TakeoverLease] = {}
# Preserve retired handles overwritten in _theater_activity_leases when another
# character under the same claim reuses a retired name — covering both handles
# that already fence an external takeover and handles that still own a live
# rename-migrated successor (which may later be released or externally taken over).
_fenced_theater_handles: dict[str, list[TakeoverLease]] = {}


def _archive_fenced_theater_handle(claim_id: str, lease: TakeoverLease) -> None:
    """Retain a retired handle (fenced or owning a live successor) overwritten by name reuse."""
    if not claim_id:
        return
    bucket = _fenced_theater_handles.setdefault(claim_id, [])
    if any(existing.lease_id == lease.lease_id for existing in bucket):
        return
    bucket.append(lease)


def _remove_archived_theater_handle(claim_id: str, lease: TakeoverLease) -> None:
    """Remove a released handle from the per-claim retired handle archive."""
    bucket = _fenced_theater_handles.get(claim_id)
    if not bucket:
        return
    kept = [existing for existing in bucket if existing is not lease]
    if kept:
        _fenced_theater_handles[claim_id] = kept
    else:
        _fenced_theater_handles.pop(claim_id, None)


def _has_archived_theater_fence(registry, claim_id: str) -> bool:
    """Return True if any archived handle for ``claim_id`` still fences an external lease."""
    if not claim_id:
        return False
    return any(
        _is_active_revoked_fence(registry, (handle.lanlan_name, claim_id), handle)
        for handle in _fenced_theater_handles.get(claim_id, ())
    )


def _is_active_revoked_fence(
    registry,
    lease_key: tuple[str, str],
    lease: TakeoverLease,
) -> bool:
    """Return True while a retired tracked handle still fences a live higher-generation lease."""
    _char_name, claim_id = lease_key
    router_live_ids = {
        tracked.lease_id
        for (_, cid), tracked in _theater_activity_leases.items()
        if cid == claim_id and tracked.is_live
    }
    for (_, cid), tracked in _theater_activity_leases.items():
        if cid != claim_id or tracked.is_live or tracked is lease:
            continue
        owned_succ = registry.resolve_owned_theater_lease(tracked)
        if owned_succ is not None:
            router_live_ids.add(owned_succ.lease_id)
    for archived in _fenced_theater_handles.get(claim_id, ()):
        if archived is lease:
            continue
        if archived.is_live:
            router_live_ids.add(archived.lease_id)
            continue
        owned_succ = registry.resolve_owned_theater_lease(archived)
        if owned_succ is not None:
            router_live_ids.add(owned_succ.lease_id)
    return registry.is_theater_handle_fenced(
        lease,
        exclude_lease_ids=router_live_ids,
    )


def _prune_dead_theater_leases() -> None:
    """Drop terminated handles from the router-local theater lease index.

    Preserves retired handles while they either fence a live higher-generation
    lease in the registry or still own a live rename-migrated successor handle
    so repeated, old-name, and claim-only releases resolve accurately without
    leaking entries once the successor finishes.
    """
    registry = get_takeover_lease_registry()
    for lease_key, lease in list(_theater_activity_leases.items()):
        if lease.is_live:
            continue
        if _is_active_revoked_fence(registry, lease_key, lease):
            continue
        if registry.resolve_owned_theater_lease(lease) is not None:
            continue
        _theater_activity_leases.pop(lease_key, None)
    for claim_id, archived in list(_fenced_theater_handles.items()):
        kept = [
            handle
            for handle in archived
            if _is_active_revoked_fence(registry, (handle.lanlan_name, claim_id), handle)
            or registry.resolve_owned_theater_lease(handle) is not None
        ]
        if kept:
            _fenced_theater_handles[claim_id] = kept
        else:
            _fenced_theater_handles.pop(claim_id, None)


def _parse_theater_activity_payload(response: Any) -> tuple[str, str, str, int, Any] | None:
    """Extract (catgirl_name, story_id, session_id, lifecycle, status) from a valid theater response."""
    if not isinstance(response, Mapping) or response.get("ok") is not True:
        return None
    session = response.get("session")
    participants = response.get("participants")
    if not isinstance(session, Mapping) or not isinstance(participants, Mapping):
        return None
    catgirl_name = str(participants.get("catgirl_name") or "").strip()
    if not catgirl_name:
        return None
    story_id = str(session.get("story_package_id") or "").strip()
    session_id = str(session.get("session_id") or "").strip()
    lifecycle = session.get("lifecycle_revision", 0)
    if not isinstance(lifecycle, int) or isinstance(lifecycle, bool):
        lifecycle = 0
    return catgirl_name, story_id, session_id, lifecycle, session.get("status")


def _release_renamed_session_aliases(
    registry,
    *,
    catgirl_name: str,
    activity_claim_id: str,
    story_id: str,
    session_id: str,
) -> None:
    """Release stale old-name handles for the same claim and session after a rename."""
    if not activity_claim_id or not session_id:
        return
    target_identity = (story_id, session_id)
    for other_key in [
        k for k in list(_theater_activity_leases)
        if k[1] == activity_claim_id and k[0] != catgirl_name
    ]:
        other_name, _ = other_key
        other_scope = registry.get_theater_lease_session_scope(
            other_name, owner_id=activity_claim_id
        )
        if other_scope is None or other_scope[:2] != target_identity:
            continue
        other_lease = _theater_activity_leases.get(other_key)
        if other_lease is not None:
            registry.release_theater_claim(
                other_name,
                activity_claim_id=activity_claim_id,
                expected_lease=other_lease,
                scope="character",
                include_isolated=True,
            )
            if (
                _theater_activity_leases.get(other_key) is other_lease
                and not _is_active_revoked_fence(registry, other_key, other_lease)
                and registry.resolve_owned_theater_lease(other_lease) is None
            ):
                _theater_activity_leases.pop(other_key, None)


def _record_theater_session_activity(response: Any, *, activity_claim_id: str = "") -> bool:
    """Acquire, refresh, or end an explicit TakeoverKind.THEATER lease from a session payload."""
    parsed = _parse_theater_activity_payload(response)
    if parsed is None:
        return False
    catgirl_name, story_id, session_id, lifecycle, status = parsed
    registry = get_takeover_lease_registry()
    scope = (story_id, session_id, lifecycle) if session_id else None

    if status == "ended":
        registry.end_theater_session(
            story_id,
            session_id,
            lifecycle,
            character_name=catgirl_name,
            activity_claim_id=activity_claim_id,
            include_isolated=True,
        )
        _prune_dead_theater_leases()
        return True

    lease_key = (catgirl_name, activity_claim_id)
    tracked = _theater_activity_leases.get(lease_key)
    if tracked is not None:
        if registry.refresh_theater_lease(tracked, session_scope=scope):
            _release_renamed_session_aliases(
                registry,
                catgirl_name=catgirl_name,
                activity_claim_id=activity_claim_id,
                story_id=story_id,
                session_id=session_id,
            )
            return True
        if (
            tracked.is_live
            and registry.get_theater_lease(catgirl_name, owner_id=activity_claim_id) is tracked
        ):
            return False
        if (
            _theater_activity_leases.get(lease_key) is tracked
            and not _is_active_revoked_fence(registry, lease_key, tracked)
            and registry.resolve_owned_theater_lease(tracked) is None
        ):
            _theater_activity_leases.pop(lease_key, None)

    try:
        lease = registry.acquire(
            catgirl_name,
            TakeoverKind.THEATER,
            owner_id=activity_claim_id,
            session_scope=scope,
            isolated=bool(activity_claim_id),
        )
    except TakeoverConflictError:
        _prune_dead_theater_leases()
        return False
    prev_tracked = _theater_activity_leases.get(lease_key)
    _theater_activity_leases[lease_key] = lease
    if (
        activity_claim_id
        and prev_tracked is not None
        and prev_tracked is not lease
    ):
        owned_prev = registry.resolve_owned_theater_lease(prev_tracked)
        if (
            _is_active_revoked_fence(registry, lease_key, prev_tracked)
            or (owned_prev is not None and owned_prev is not lease)
        ):
            _archive_fenced_theater_handle(activity_claim_id, prev_tracked)
    _release_renamed_session_aliases(
        registry,
        catgirl_name=catgirl_name,
        activity_claim_id=activity_claim_id,
        story_id=story_id,
        session_id=session_id,
    )
    _prune_dead_theater_leases()
    return True


def _track_theater_activity(handler):
    """Feed successful session payloads to the server-side theater activity signal.

    Defined here (not in ``utils``) so FastAPI resolves the wrapped handler's
    postponed annotations against this module's globals.
    """

    @functools.wraps(handler)
    async def wrapper(*args, **kwargs):
        request = kwargs.get("request")
        claim = str(request.headers.get("X-Neko-Theater-Activity", "")).strip() if request else ""
        if len(claim) > 160:
            return _error("numeric_activity_claim_invalid", 400)
        response = await handler(*args, **kwargs)
        if kwargs.get("claim_activity", True):
            claimed = _record_theater_session_activity(response, activity_claim_id=claim)
            if claim and isinstance(response, dict):
                response["activity_claimed"] = bool(claimed)
        return response

    return wrapper


def _request_lock(
    locks: WeakValueDictionary[str, asyncio.Lock],
    request_id: str,
) -> asyncio.Lock:
    """Return a request-scoped shared lock, retaining a local strong reference before returning."""  # noqa: DOCSTRING_CJK

    lock = locks.get(request_id)
    if lock is None:
        # No cross-thread writes occur within one loop; local strong references bridge weak registration and caller ownership.
        lock = asyncio.Lock()
        locks[request_id] = lock
    return lock


def _memory_operation_lock(config_manager: Any, story_id: str) -> asyncio.Lock:
    """Return the per-story lock held across a memory-service round trip."""

    return _request_lock(
        _memory_operation_locks,
        f"{_numeric_root(config_manager)}::{str(story_id or '').strip()}",
    )


def _performance_block_group(
    performance: Mapping[str, Any],
    block_index: int,
) -> tuple[list[dict[str, str]], int] | None:
    """Locate a block's enactment segment so dialogue before/after transitions never merges into one speech item."""  # noqa: DOCSTRING_CJK

    raw_segments = performance.get("segments")
    containers = raw_segments if isinstance(raw_segments, list) else [performance]
    offset = 0
    for container in containers:
        if not isinstance(container, Mapping):
            continue
        blocks = performance_content_blocks(container)
        if offset <= block_index < offset + len(blocks):
            return blocks, offset
        offset += len(blocks)
    return None


def _current_suggested_inputs(session: Any) -> tuple[str, ...]:
    """Return currently player-visible recommendations to revalidate click sources."""  # noqa: DOCSTRING_CJK

    if session.revision == 0:
        performance = session.opening_performance
    elif session.performance_history:
        performance = session.performance_history[-1]
    else:
        return ()
    return tuple(
        str(item).strip()
        for item in performance.get("suggested_inputs") or []
        if str(item).strip()
    )


def _numeric_root(config_manager: Any) -> Path:
    """v2 shares the theater root but accesses only its private numeric_v2 subdirectory."""  # noqa: DOCSTRING_CJK
    return theater_root(config_manager)


# Upper bound and fixed interval for waiting out a busy cloud-apply lock.
_WRITE_FENCE_RETRY_SECONDS = 8.0
_WRITE_FENCE_RETRY_INTERVAL_SECONDS = 0.15


def _numeric_write_transaction(config_manager: Any, root: Path):
    expected_root = Path(root).resolve()

    @contextmanager
    def transaction():
        with ExitStack() as stack:
            # The cloud-apply lock is also taken briefly by memory writes; a theater
            # save that lands in that window used to fail at once
            # (CLOUDSAVE_WRITE_FENCE_ACTIVE in mode=normal). Retry at a fixed short
            # interval for a bounded time; a write-blocking mode (migration, restore)
            # still fails fast, and the final failure is raised to the caller as before.
            # This runs in a storage worker thread (run_storage_mutation), so the
            # sleep never blocks the event loop.
            deadline = time.monotonic() + _WRITE_FENCE_RETRY_SECONDS
            while True:
                try:
                    stack.enter_context(cloudsave_writable_transaction(
                        config_manager, operation="save", target="theater/numeric_v2"))
                    break
                except MaintenanceModeError as exc:
                    if exc.mode in WRITE_BLOCKING_MODES or time.monotonic() >= deadline:
                        raise
                    time.sleep(_WRITE_FENCE_RETRY_INTERVAL_SECONDS)
            if _numeric_root(config_manager).resolve() != expected_root:
                raise NumericV2StoreRevisionConflictError("numeric_storage_root_changed")
            yield

    return transaction


def _archive_store(config_manager: Any) -> NumericV2ArchiveStore:
    root = _numeric_root(config_manager)
    return NumericV2ArchiveStore(root, write_transaction=_numeric_write_transaction(config_manager, root))


async def _assert_numeric_writable(config_manager: Any, target: str) -> None:
    """Reject maintenance early; final disk operations also hold a write transaction."""

    await asyncio.to_thread(
        assert_cloudsave_writable,
        config_manager,
        operation="save",
        target=f"theater/numeric_v2/{target}",
    )


async def _registry(config_manager: Any) -> NumericV2PackageRegistry:
    numeric_root = _numeric_root(config_manager)
    registry = NumericV2PackageRegistry(numeric_root / "numeric_v2" / "packages")
    await run_storage_mutation(
        nullcontext,
        maintain_numeric_v2_storage_once,
        numeric_root,
        registry,
        character_ids_by_name=lambda: numeric_v2_character_ids(config_manager),
        write_transaction=_numeric_write_transaction(config_manager, numeric_root),
        assert_writable=lambda: assert_cloudsave_writable(
            config_manager,
            operation="repair",
            target="theater/numeric_v2",
        ),
    )
    # Character maintenance may already have run; first-use story installation
    # has its own durable marker and always shares the normal storage fence.
    bundled_root = config_manager.project_root / "assets" / "theater"
    if bundled_root.is_dir() and not (registry.root.parent / "bundled_stories.json").exists():
        await run_storage_mutation(
            _numeric_write_transaction(config_manager, numeric_root),
            install_bundled_numeric_v2_packages,
            registry,
            bundled_root,
        )
    return registry


async def _create_ended_receipt(config_manager: Any, session: Any) -> dict[str, Any] | None:
    """Pass the shared write fence before repairing ending receipts for legacy Sessions."""  # noqa: DOCSTRING_CJK

    if session.ended_reason == "cancelled_start":
        return None
    await _assert_numeric_writable(config_manager, "end_receipts")
    if await asyncio.to_thread(
        _archive_store(config_manager).pending_forget,
        session.story_package_id, str(session.catgirl_binding.get("character_id") or ""),
    ):
        # A pending explicit forget decision must not become a new archival invitation.
        return None
    return await _archive_store(config_manager).acreate_or_get(session)


async def _create_receipt_for_existing_ended_session(
    config_manager: Any,
    runtime: NumericV2Runtime,
    session: Any,
) -> dict[str, Any]:
    """Revalidate ended Sessions under lifecycle locks before creating/repairing receipts."""  # noqa: DOCSTRING_CJK

    # Always acquire character locks before story locks to avoid inversion with rename/deletion transactions.
    async with character_config_mutation_lock, runtime.story_session_guard():
        current = await runtime.restore_session(str(session.session_id))
        if current is None or current.session.status != "ended":
            raise NumericV2SessionNotFoundError("numeric_session_not_found")
        # A terminal turn releases the character lock before its receipt is repaired;
        # the player may switch characters or close casting during that gap. Do not
        # publish a staged cold archive for a character that is no longer admitted.
        _ensure_current_catgirl(current.session, config_manager)
        return await _create_ended_receipt(config_manager, current.session)


def _assert_story_recovered(registry: NumericV2PackageRegistry, story_id: str) -> None:
    """Fail closed for a story whose interrupted delete could not be rolled back."""

    if numeric_v2_story_recovery_pending(registry.root.parent.parent, story_id):
        raise NumericV2PackageError("numeric_story_recovery_pending")


async def _runtime_for_story(config_manager: Any, story_id: str) -> NumericV2Runtime:
    registry = await _registry(config_manager)
    _assert_story_recovered(registry, story_id)
    engine = await asyncio.to_thread(registry.load_engine, story_id)
    root = registry.root.parent.parent
    return NumericV2Runtime(engine, root, write_transaction=_numeric_write_transaction(config_manager, root))


def _resolve_catgirl_binding(
    config_manager: Any,
    character_id: str | None = None,
) -> tuple[dict[str, str], bool]:
    """Resolve the binding and report whether it took the current-character path.

    The current-character path does not depend on the casting switch, so callers can expose it
    even when the switch file is unreadable. Other characters require the casting switch and are
    always reported as non-current.
    """  # noqa: DOCSTRING_CJK

    current_binding = numeric_v2_catgirl_binding(config_manager)
    if character_id is None or character_id == current_binding["character_id"]:
        return current_binding, True
    if not numeric_v2_cast_enabled(config_manager):
        raise ValueError("catgirl_changed_requires_new_session")
    try:
        return numeric_v2_cast_binding(config_manager, character_id), False
    except ValueError as exc:
        raise ValueError("catgirl_changed_requires_new_session") from exc


def _current_catgirl_binding(
    config_manager: Any,
    character_id: str | None = None,
) -> dict[str, str]:
    """Sessions bind only to the server's current neko; clients cannot forge personas.

    ``character_id`` names the character a request or Session is bound to. ``None`` means the
    current character. Any other character is accepted only while the casting switch is on and
    that character is installed; the binding is then built server-side from the installed card.
    """  # noqa: DOCSTRING_CJK

    return _resolve_catgirl_binding(config_manager, character_id)[0]


def _surface_player_name(binding: Mapping[str, str], *, known: bool) -> str:
    """Use real addresses in public projections only after Session confirmation."""  # noqa: DOCSTRING_CJK

    if not known:
        return "你"
    return str(binding.get("player_address") or "你").strip() or "你"


def _participants(binding: Mapping[str, str]) -> dict[str, str]:
    """UI labels use the normal chat nickname, independently of in-story name disclosure."""

    player_name = str(binding.get("player_address") or "你").strip() or "你"
    return {
        # "你" is the projection placeholder / no-nickname default, not a name.
        "player_name": "" if player_name == "你" else player_name,
        "catgirl_name": str(binding.get("catgirl_name") or "").strip(),
    }


def _cast_binding_error(exc: ValueError):
    """Answer 409 for a character that cannot be bound; every other ValueError keeps its handling."""

    if str(exc) != "catgirl_changed_requires_new_session":
        raise exc
    return _domain_value_error(exc, 409)


def _ensure_current_catgirl(session: Any, config_manager: Any) -> dict[str, str]:
    """Validate ownership only through immutable character IDs, allowing renames/card updates.

    A Session cast to another installed character stays reachable only while the casting switch
    is on and that character remains installed; otherwise it requires a new Session, exactly like
    a Session whose character was switched.
    """  # noqa: DOCSTRING_CJK

    return _current_catgirl_binding(
        config_manager,
        str(session.catgirl_binding.get("character_id") or ""),
    )


def _resolved_retraction_binding(
    config_manager: Any,
    receipt: Mapping[str, Any],
) -> dict[str, str] | None:
    """Name the receipt's character answers to right now, so a rename mid-retraction is followed.

    The only question here is what this immutable id is called now, so it is resolved among the
    installed characters instead of through ``_current_catgirl_binding``: that entry point also
    answers "may this character open a Session", and a Session that has already ended must still
    be archived or skipped under the name its character owns after the user switched to another
    character with casting off. Returns ``None`` once the character is really gone: the name the
    retraction used may already belong to someone else, so callers must not keep addressing
    memory with it. Only an unavailable character means gone; an unreadable roster or transient
    card read error propagates so callers can report a retryable storage failure instead of
    telling the player to start a new Session.
    """  # noqa: DOCSTRING_CJK

    try:
        current = numeric_v2_catgirl_binding(config_manager)
    except ValueError:
        current = None
    if current is not None and current["character_id"] == str(receipt.get("character_id") or ""):
        # The current character's own card already proved itself at admission. Asking the whole
        # roster again would let an unrelated broken card block an archive that used to succeed.
        return current
    try:
        return numeric_v2_cast_binding(config_manager, str(receipt.get("character_id") or ""))
    except ValueError as exc:
        if str(exc) in {"theater_cast_character_unavailable", "current_catgirl_unavailable"}:
            return None
        raise


def _refreshed_retraction_binding(
    config_manager: Any,
    binding: Mapping[str, str],
) -> dict[str, str] | None:
    """Resolve a retraction binding's character by id again right before a by-name request.

    Callers resolve their binding before waiting on locks or round trips, so a rename that
    lands while waiting must not reach memory under the old name. A binding without a
    character id has nothing to resolve and is returned unchanged.
    """

    character_id = str(binding.get("character_id") or "")
    if not character_id:
        return dict(binding)
    return _resolved_retraction_binding(config_manager, {"character_id": character_id})


class _CastingRevokedError(Exception):
    """Casting was switched off while a cast character's memory requests were in flight."""


def _admitted_through_casting(config_manager: Any, binding: Mapping[str, str]) -> bool:
    """Tell a cast admission apart from the current character's own, switch-independent access.

    A Session of the character that is current *at admission* keeps its right to be archived or
    skipped after the user switches to another character with casting off; a Session admitted
    only because casting was on loses that admission as soon as the switch goes off.
    """  # noqa: DOCSTRING_CJK

    try:
        return binding["character_id"] != numeric_v2_catgirl_binding(config_manager)["character_id"]
    except (KeyError, ValueError):
        # An unreadable current identity is the safer cast case: it adds a switch check, never
        # removes one.
        return True


def _retraction_cast_authorized(
    config_manager: Any,
    binding: Mapping[str, str],
    cast_authorized: bool,
    *,
    admission_name: str | None = None,
) -> bool:
    """Re-check the identity fields for every by-name retraction request.

    Besides cast admissions, a character admitted on the current-character path
    must carry its id once an unlocked round trip re-resolves it under a new
    name: that name can be handed to a successor before the receiver admits
    the by-name request, and only the id check can refuse it.
    """  # noqa: DOCSTRING_CJK

    if cast_authorized or _admitted_through_casting(config_manager, binding):
        return True
    return (
        admission_name is not None
        and str(binding.get("catgirl_name") or "") != str(admission_name)
    )


def _require_casting_still_on(config_manager: Any, cast_admitted: bool) -> None:
    """Stop issuing by-name memory requests for a cast character once casting is switched off."""

    if cast_admitted and not numeric_v2_cast_enabled(config_manager):
        raise _CastingRevokedError


async def _json_object(request: Request) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


async def _bounded_json_object(request: Request, maximum_bytes: int) -> dict[str, Any] | None:
    """Parse a JSON object body, returning ``None`` once it exceeds ``maximum_bytes``."""

    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > maximum_bytes:
        return None
    buffered = bytearray()
    async for chunk in request.stream():
        if len(chunk) > maximum_bytes - len(buffered):
            return None
        buffered.extend(chunk)
    try:
        payload = json.loads(bytes(buffered))
    except (ValueError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _error(reason: str, status_code: int, **extra: Any) -> JSONResponse:
    payload = {"ok": False, "reason": reason}
    payload.update(extra)
    return JSONResponse(payload, status_code=status_code)


def _package_error(exc: Exception) -> JSONResponse:
    if isinstance(exc, NumericV2PackageNotFoundError):
        return _error("numeric_story_not_found", 404)
    if isinstance(exc, NumericV2PackageError):
        return _error(str(exc), 422)
    return _error("numeric_story_load_failed", 500)


def _scene_projection(
    runtime: NumericV2Runtime,
    stored: Any,
    display_binding: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    node = runtime.engine.nodes[stored.session.current_node_id]
    binding = display_binding or stored.session.catgirl_binding
    cast = NumericV2CastProjection.from_story(
        runtime.engine.story,
        player_name=_surface_player_name(
            binding,
            known=bool(stored.session.player_address_known),
        ),
        catgirl_name=str(binding.get("catgirl_name") or "当前猫娘"),
    )
    ending = None
    if node.get("type") == "ending" or node.get("terminal") is True:
        ending_id = str(node.get("ending_id") or "")
        raw = next((item for item in runtime.engine.story["endings"] if item["id"] == ending_id), None)
        if raw:
            ending = {
                "id": raw["id"],
                "title": cast.text(raw["title"]),
                "summary": cast.text(raw["summary"]),
            }
    return {
        "chapter": node["chapter"],
        "summary": cast.text(node["story_beat"]["summary"]),
        "terminal": bool(ending),
        "ending": ending,
        "node_turn_count": stored.session.node_turn_count,
        "min_turns": int(node.get("min_turns") or 0),
    }


_INTERNAL_PERFORMANCE_FIELDS = frozenset({
    "from_node_id",
    "to_node_id",
    "visible_node_id",
    "suggestion_candidates",
    "player_action_projection",
    # Runtime evidence for replay/prompting: carries hidden metric before/after
    # values and internal node IDs. The page renders neither, so it stays server-side.
    "fact_projection",
    "timeline_projection",
})


def _public_performance(performance: Mapping[str, Any]) -> dict[str, Any]:
    """Remove route identifiers used only for Runtime replay/validation."""  # noqa: DOCSTRING_CJK

    result = {
        str(key): value
        for key, value in performance.items()
        if key not in _INTERNAL_PERFORMANCE_FIELDS
    }
    # Fixed pieces need text/placement on the client, never internal node IDs or
    # saved name bindings. Persist the full records only on the server for replay.
    if "fixed_narrations" in result:
        result["fixed_narrations"] = [
            {"text": item["text"], "position": item["position"]}
            for item in result["fixed_narrations"]
        ]
    if isinstance(result.get("segments"), list):
        result["segments"] = [_public_performance(part) for part in result["segments"]]
    return result


def _public_session(session: Any) -> dict[str, Any]:
    """Hide raw metric values, exposing only fields needed for recovery/replay."""  # noqa: DOCSTRING_CJK

    return {
        "schema": session.to_dict()["schema"],
        "session_id": session.session_id,
        "story_package_id": session.story_package_id,
        "story_package_revision": session.story_package_revision,
        "story_package_hash": session.story_package_hash,
        "node_turn_count": session.node_turn_count,
        "revision": session.revision,
        "lifecycle_revision": session.lifecycle_revision,
        "status": session.status,
        # 这场演绎的登台角色不随当前选角变化；页面按它核对结束回执属于谁。
        "character_id": str(session.catgirl_binding.get("character_id") or ""),
        "player_address_known": session.player_address_known,
        # Candidate purposes/target IDs serve only Runtime/stress selection; openings and history share the same public projection.
        "opening_performance": _public_performance(session.opening_performance),
        "performance_history": [
            _public_performance(record)
            for record in session.performance_history
        ],
        "actor_budget_profile": session.actor_budget_profile,
        "ended_reason": session.ended_reason,
    }


async def _archive_public_pending(
    config_manager: Any,
    end_receipt: Mapping[str, Any] | None,
) -> bool:
    """Report a written summary whose cold archive is still staged for publication."""  # noqa: DOCSTRING_CJK

    if not end_receipt or str(end_receipt.get("status") or "") != "written":
        return False
    store = _archive_store(config_manager)
    try:
        return bool(await asyncio.to_thread(
            store.has_pending_public_archive,
            end_receipt,
        ))
    except (NumericV2ArchiveError, NumericV2StoreError, OSError):
        # The summary is already durable; an unreadable pointer cannot prove the
        # cold archive finished publishing, so keep the page conservative.
        logger.warning("Numeric v2 cannot check the staged public archive", exc_info=True)
        return True


async def _written_archive_error_fields(
    store: NumericV2ArchiveStore,
    receipt: Mapping[str, Any],
) -> dict[str, Any]:
    """Mark any failure after the receipt became written so the page never offers skip again."""  # noqa: DOCSTRING_CJK

    try:
        public_pending = bool(await asyncio.to_thread(
            store.has_pending_public_archive,
            receipt,
        ))
    except Exception:
        public_pending = True
    return {"archive_status": "written", "archive_public_pending": public_pending}


async def _reload_archive_receipt(
    store: NumericV2ArchiveStore,
    receipt: Mapping[str, Any],
) -> Mapping[str, Any] | None:
    """Read the receipt from disk so error handling trusts a durable write over a stale snapshot.

    Returns the old snapshot when the read itself fails, but returns ``None`` when the receipt is
    confirmed absent (for example after another window forgot the character).
    """  # noqa: DOCSTRING_CJK

    receipt_id = str(receipt.get("receipt_id") or "")
    if not receipt_id:
        return receipt
    try:
        return await store.aload(receipt_id)
    except (NumericV2ArchiveError, NumericV2StoreError, OSError):
        return receipt


def _end_receipt_revision(end_receipt: Mapping[str, Any], stored: Any) -> int:
    """The receipt's version for response payloads, fallback to the Session when unreadable.

    A corrupted receipt can keep its version as ``"?"``; the takeover guard returns it instead of
    deleting the only cold copy, so read endpoints still have to answer. The Session's own revision
    is the value that receipt was written for.
    """

    # Same order as the retry validation and publication: the readable range is authoritative and
    # ``revision`` is only its fallback, so the version handed to the page is the one the retry
    # accepts instead of a damaged sibling field answering 409 forever.
    # A negative version names no version: the storage side treats such a field as damaged and
    # falls back to ``revision``, and the retry validation below now skips it too, so echoing it
    # to the page would hand back a number every retry answers 409 for.
    for key in ("archive_through_revision", "revision"):
        revision = end_receipt.get(key)
        if isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0:
            return revision
    session_revision = getattr(getattr(stored, "session", None), "revision", None)
    if isinstance(session_revision, int) and not isinstance(session_revision, bool):
        return session_revision
    return 0


async def _numeric_payload(
    runtime: NumericV2Runtime,
    stored: Any,
    *,
    end_receipt: Mapping[str, Any] | None = None,
    display_binding: Mapping[str, str] | None = None,
    story_projection_compatible: bool = True,
    archive_public_pending: bool = False,
) -> dict[str, Any]:
    binding = display_binding or stored.session.catgirl_binding
    if not story_projection_compatible:
        # Old Sessions may end after script upgrades, but must not project new-script scenes as old story content.
        payload = {
            "session": {**_public_session(stored.session), "continuation_allowed": False},
            "story_title": str(runtime.engine.story["meta"]["title"]),
            "participants": _participants(binding),
            "story_intro": {},
            "scene": None,
            "suggested_inputs": [],
        }
        if end_receipt:
            payload["end_receipt_id"] = str(end_receipt.get("receipt_id") or "")
            payload["end_receipt_revision"] = _end_receipt_revision(end_receipt, stored)
            payload["archive_status"] = str(end_receipt.get("status") or "pending")
            payload["archive_request_id"] = str(end_receipt.get("archive_request_id") or "")
            payload["archive_public_pending"] = bool(archive_public_pending)
        return payload

    latest = stored.session.performance_history[-1] if stored.session.performance_history else stored.session.opening_performance
    cast = NumericV2CastProjection.from_story(
        runtime.engine.story,
        player_name=_surface_player_name(
            binding,
            known=bool(stored.session.player_address_known),
        ),
        catgirl_name=str(binding.get("catgirl_name") or "当前猫娘"),
    )
    payload = {
        "session": _public_session(stored.session),
        "story_title": str(runtime.engine.story["meta"]["title"]),
        # History attribution uses current display bindings; frontends must not infer player/neko names from local prose.
        "participants": _participants(binding),
        "story_intro": cast.intro(runtime.engine.story),
        "scene": _scene_projection(runtime, stored, binding),
        "suggested_inputs": list(latest.get("suggested_inputs") or []),
        # 公开能力来自同一原生回执校验，客户端不接收作者出口表或自行推断目标。
        "invitation_acceptance_available": bool(runtime.engine.invitation_acceptance_route(
            stored.session, ledger_events=stored.ledger_events)),
    }
    if end_receipt:
        payload["end_receipt_id"] = str(end_receipt.get("receipt_id") or "")
        payload["end_receipt_revision"] = _end_receipt_revision(end_receipt, stored)
        payload["archive_status"] = str(end_receipt.get("status") or "pending")
        payload["archive_request_id"] = str(end_receipt.get("archive_request_id") or "")
        payload["archive_public_pending"] = bool(archive_public_pending)
    return payload


_AUTHOR_ONLY_SUMMARY_KEYS = frozenset({"warnings", "metric_count"})


def _list_story_summaries(
    registry: NumericV2PackageRegistry,
    binding: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Read the script list once in a thread and project already-validated introductions directly."""  # noqa: DOCSTRING_CJK

    stories: list[dict[str, Any]] = []
    for summary in registry.list_packages():
        # list_packages already read/compiled packages; use author names from validated introductions rather than rereading files.
        projection_story = {"intro": dict(summary.get("intro") or {})}
        cast = NumericV2CastProjection.from_story(
            projection_story,
            player_name=_surface_player_name(binding, known=False),
            catgirl_name=binding.get("catgirl_name") or "当前角色",
        )
        # Unused-metric warnings and the metric count hint at which hidden metrics
        # gate routes; they belong to import/author responses, not the player list.
        player_summary = {
            key: value
            for key, value in summary.items()
            if key not in _AUTHOR_ONLY_SUMMARY_KEYS
        }
        stories.append({**player_summary, "display_intro": cast.intro(projection_story)})
    return stories


@router.get("/cast/state")
async def get_numeric_cast_state():
    """Expose only the casting switch so an off switch never reads the character roster."""

    try:
        config_manager = get_config_manager()
        switch = await asyncio.to_thread(numeric_v2_cast_switch, config_manager, strict=True)
        return {
            "ok": True,
            "enabled": switch["enabled"],
            "character_id": switch["character_id"],
        }
    except MaintenanceModeError:
        raise
    except Exception:
        return _error("numeric_cast_state_unavailable", 500)


@router.get("/cast/options")
async def get_numeric_cast_options():
    """Expose the casting switch and the installed characters a user may cast."""

    try:
        config_manager = get_config_manager()
        # The switch is read once without touching the roster; only an enabled switch reads one
        # candidate snapshot. The remembered id is validated against the same candidate list the
        # response returns: a character deleted between two reads would otherwise be confirmed
        # beside a dropdown that cannot display it. This is a read-only projection, so it needs
        # one roster snapshot rather than the global character lock. Unreadable or malformed
        # switch files fail instead of being reported as a confirmed off switch, so a failed read
        # after /cast/state cannot replace the already confirmed binding.
        view = await asyncio.to_thread(numeric_v2_cast_view, config_manager, strict=True)
        return {
            "ok": True,
            "enabled": view["enabled"],
            "character_id": view["character_id"],
            "characters": view["characters"],
        }
    except MaintenanceModeError:
        raise
    except Exception:
        return _error("numeric_cast_options_unavailable", 500)


@router.post("/cast/options")
async def update_numeric_cast_options(request: Request):
    """Switch casting on or off and remember the chosen character; the file is replaced atomically so it is never left half-written."""

    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    if not isinstance(payload.get("enabled"), bool):
        return _error("numeric_cast_options_invalid", 400)
    character_id = payload.get("character_id", "")
    if not isinstance(character_id, str):
        return _error("numeric_cast_options_invalid", 400)
    config_manager = get_config_manager()
    enabled = payload["enabled"]
    character_id = character_id.strip() if enabled else ""
    try:
        numeric_root = _numeric_root(config_manager)
        await _assert_numeric_writable(config_manager, "cast_options")
        # The switch shares the character lock with the start route's final binding check and
        # commit, so turning casting off can never slip between that check and the Session write.
        async with character_config_mutation_lock:
            # A remembered character must be one that can actually be cast, so a stale id never
            # becomes a binding. Checking inside the lock keeps a character removal (which holds it)
            # from landing after the check: the page would confirm an id the next read filters out.
            if character_id and character_id not in {
                choice["character_id"]
                for choice in await asyncio.to_thread(numeric_v2_cast_choices, config_manager)
            }:
                return _error("numeric_cast_options_invalid", 400)
            await run_storage_mutation(
                _numeric_write_transaction(config_manager, numeric_root),
                atomic_write_json,
                numeric_v2_cast_options_path(config_manager),
                {"cast_enabled": enabled, "cast_character_id": character_id},
            )
    except MaintenanceModeError:
        raise
    except OSError:
        return _error("numeric_cast_options_save_failed", 500)
    return {"ok": True, "enabled": enabled, "character_id": character_id}


@router.get("/stories")
async def list_numeric_stories(character_id: str = ""):
    try:
        config_manager = get_config_manager()
        registry = await _registry(config_manager)
        binding, current_character = _resolve_catgirl_binding(config_manager, character_id or None)
        stories = await asyncio.to_thread(_list_story_summaries, registry, binding)
        return {
            "ok": True,
            "stories": stories,
            # Bind destructive operations to the character displayed on the selection page, not merely the global character when requests arrive.
            "character_id": binding["character_id"],
            # Confirm that this list was served through the current-character path, independently of reading the cast switch.
            "current_character": current_character,
        }
    except MaintenanceModeError:
        raise
    except ValueError as exc:
        if str(exc) != "catgirl_changed_requires_new_session":
            return _error("numeric_story_list_failed", 500)
        return _domain_value_error(exc, 409)
    except Exception:
        return _error("numeric_story_list_failed", 500)


@router.get("/memory/stories")
async def list_numeric_memory_stories(character_id: str = ""):
    """List deleted packages' public summaries and unfinished forget operations."""
    from config import MEMORY_SERVER_PORT
    from utils.internal_http_client import get_internal_http_client

    config_manager = get_config_manager()
    try:
        # Snapshot identity and local forget intents under the lock only. The memory
        # service can wait on its per-character settle lock during /settle compression;
        # holding the global character lock across that request would stall ordinary
        # character switching and saving for the whole timeout.
        async with character_config_mutation_lock:
            binding = _current_catgirl_binding(config_manager, character_id or None)
            store = _archive_store(config_manager)
            pending_ids = await asyncio.to_thread(store.pending_forget_story_ids, binding["character_id"])
    except MaintenanceModeError:
        raise
    except ValueError as exc:
        return _cast_binding_error(exc)
    available = True
    try:
        response = await get_internal_http_client().get(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/memory/"
            f"{quote(binding['catgirl_name'], safe='')}/theater/stories", timeout=8.0,
        )
        data = response.json()
        if not response.is_success or data.get("ok") is not True or not isinstance(data.get("stories"), list):
            raise ValueError("numeric_memory_story_list_failed")
        stories = {str(row["story_id"]): row for row in data["stories"]}
    except Exception:
        # Installed stories remain usable; local forget retries stay reachable
        # even while the memory service is unavailable.
        available = False
        stories = {}
    # The memory service is addressed by name and this read runs outside the lock, so the
    # character can be renamed meanwhile and a successor can take the old name before the
    # read lands. The answer then carries another character's summaries under this id, and
    # the page only checks the id, so drop it instead of handing them over. The local forget
    # list below reads by character id only, so it stays available while the memory service
    # is down even if the character was renamed or switched in the meantime.
    if available:
        try:
            async with character_config_mutation_lock:
                after = _current_catgirl_binding(config_manager, binding["character_id"])
        except MaintenanceModeError:
            raise
        except ValueError as exc:
            return _cast_binding_error(exc)
        if after["catgirl_name"] != binding["catgirl_name"]:
            return _error("catgirl_changed_requires_new_session", 409)
    for story_id in pending_ids:
        stories.setdefault(story_id, {"story_id": story_id, "title": story_id, "memory_summaries": []})
        stories[story_id]["forget_pending"] = True
    registry = NumericV2PackageRegistry(_numeric_root(config_manager) / "numeric_v2" / "packages")
    result = []
    for story_id, row in stories.items():
        try:
            registry.package_path(story_id)
        except NumericV2PackageError:
            continue
        if not await asyncio.to_thread(registry.package_file_exists, story_id):
            result.append({**row, "memory_only": True})
    return {"ok": True, "stories": result, "character_id": binding["character_id"],
            "memory_available": available}


@router.post("/packages/import")
async def import_numeric_story(request: Request):
    payload = await _bounded_json_object(request, MAX_PACKAGE_BYTES)
    if payload is None:
        return _error("numeric_story_package_too_large", 413)
    validation_error = _validate_local_mutation_request(request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"})
    if validation_error is not None:
        return validation_error
    try:
        config_manager = get_config_manager()
        registry = await _registry(config_manager)
        compiled = await asyncio.to_thread(
            registry.compile_for_import,
            payload,
        )
        # Imports share lifecycle locks with same-story_id deletions, preventing late rollback from overwriting successful imports.
        _assert_story_recovered(registry, compiled.story_id)
        async with numeric_v2_story_session_guard(
            _numeric_root(config_manager),
            compiled.story_id,
        ):
            await _assert_numeric_writable(config_manager, "packages")
            summary = await run_storage_mutation(
                _numeric_write_transaction(config_manager, registry.root.parent.parent),
                registry.import_package,
                compiled.story,
            )
    except NumericV2CompileError:
        return _error("numeric_v2_contract_invalid", 422)
    except NumericV2PackageExistsError:
        return _error("numeric_story_exists", 409)
    except NumericV2PackageError as exc:
        return _package_error(exc)
    except (OSError, UnicodeError):
        return _error("numeric_story_import_failed", 500)
    return {"ok": True, "package": summary}


@router.get("/packages/{story_id}/delete-preview")
async def preview_numeric_story_delete(story_id: str):
    config_manager = get_config_manager()
    normalized_story_id = str(story_id or "").strip()
    try:
        registry = await _registry(config_manager)
        # Preview/deletion share safe-path validation, allowing corrupt or old-contract scripts into deletion confirmation.
        if not await asyncio.to_thread(registry.package_file_exists, normalized_story_id):
            raise NumericV2PackageNotFoundError("numeric_story_not_found")
        sessions = await asyncio.to_thread(
            list_numeric_v2_sessions,
            _numeric_root(config_manager),
            story_id=normalized_story_id,
        )
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    active_catgirl_names = sorted(
        {
            item["catgirl_name"]
            for item in sessions
            if item["status"] != "ended" and item["catgirl_name"]
        }
    )
    return {
        "ok": True,
        "active_catgirl_names": active_catgirl_names,
        "session_count": len(sessions),
    }


@router.delete("/packages/{story_id}")
async def delete_numeric_story(story_id: str, request: Request):
    validation_error = _validate_local_mutation_request(
        request,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    config_manager = get_config_manager()
    normalized_story_id = str(story_id or "").strip()
    try:
        registry = await _registry(config_manager)
        # Deletion recovery checks only safe paths/file existence; permit atomic cleanup of uncompileable corrupt packages.
        registry.package_path(normalized_story_id)
        # A new delete would supersede the only backup of the failed rollback.
        _assert_story_recovered(registry, normalized_story_id)
        # Story deletion and character rename/deletion share Sessions, receipts, and archives; serialize character-lock then story-lock.
        async with _memory_operation_lock(
            config_manager, normalized_story_id,
        ), character_config_mutation_lock, numeric_v2_story_session_guard(
            _numeric_root(config_manager),
            normalized_story_id,
        ):
            # Exact spelling: on a case-insensitive filesystem another casing would
            # delete that story's package but cascade only to this id's sessions.
            if not await asyncio.to_thread(registry.package_file_exists, normalized_story_id):
                raise NumericV2PackageNotFoundError("numeric_story_not_found")
            await _assert_numeric_writable(config_manager, "packages")
            deleted_session_count = await delete_numeric_v2_story_transactionally(
                _numeric_root(config_manager),
                registry,
                normalized_story_id,
                write_transaction=_numeric_write_transaction(config_manager, registry.root.parent.parent),
            )
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2StoreError as exc:
        return _error(str(exc), 500)
    return {"ok": True, "deleted_session_count": deleted_session_count}


@router.post("/session/start")
@_track_theater_activity
async def start_numeric_session(request: Request, claim_activity: bool = True):
    # Request statistics include failed attempts/dispute reviews, without Session persistence or ordinary-chat pollution.
    with numeric_v2_usage_scope() as calls, text_trace_scope("opening"):
        response = await _start_numeric_session(request)
        if isinstance(response, JSONResponse):
            trace_event("opening.response", status_code=response.status_code, result=json.loads(response.body))
        else:
            trace_event("opening.response", status_code=200, ok=response.get("ok"), resumed=response.get("resumed", False))
    return with_numeric_v2_usage(response, calls)


async def _restore_selected_session(runtime, binding):
    """Expose incompatible saves for explicit ending/replacement, never for generation."""

    if await asyncio.to_thread(
        NumericV2ArchiveStore(runtime.store.root.parent.parent).pending_forget,
        runtime.engine.story_id, binding["character_id"],
    ):
        raise NumericV2RuntimeError("numeric_theater_memory_forget_pending")
    try:
        return await runtime.restore_story_session_unlocked(binding), True
    except NumericV2RuntimeError as exc:
        if str(exc) not in {"story_package_revision_mismatch", "story_package_hash_mismatch"}:
            raise
        session_id = await runtime.store.get_story_session_id(
            runtime.engine.story_id, binding["character_id"],
        )
        stored = await runtime.restore_session_for_lifecycle(session_id) if session_id else None
        if stored is not None and stored.session.story_package_id != runtime.engine.story_id:
            raise NumericV2RuntimeError("story_package_id_mismatch")
        return stored, False


async def _start_numeric_session(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"})
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    expected_character_id = str(payload.get("character_id") or "").strip()
    if not story_id or not session_id or not expected_character_id:
        return _error("story_id_session_id_and_character_id_required", 400)
    config_manager = get_config_manager()
    replace_existing = payload.get("replace_existing") is True
    actor_budget_profile = str(
        payload.get(
            "actor_budget_profile",
            NUMERIC_V2_DEFAULT_ACTOR_BUDGET_PROFILE,
        )
        or ""
    )
    if actor_budget_profile not in NUMERIC_V2_ACTOR_BUDGET_PROFILES:
        return _error("numeric_actor_budget_profile_invalid", 400)
    try:
        runtime = await _runtime_for_story(config_manager, story_id)
        # Snapshot character/recovery slots under the standard lock order; restore existing progress without wasting opening generation.
        async with character_config_mutation_lock, runtime.story_session_guard():
            binding = _current_catgirl_binding(config_manager, expected_character_id)
            # Record how this opening was admitted: an ordinary opening follows the current
            # character and must not turn into a cast opening if the current character switches
            # while the model call runs.
            started_through_casting = _admitted_through_casting(config_manager, binding)
            existing, compatible = await _restore_selected_session(runtime, binding)
            if existing is not None:
                _ensure_current_catgirl(existing.session, config_manager)
                # Rename/card updates for the same character_id may refresh enactment context, never replace progress.
                if not replace_existing:
                    return {
                        "ok": True,
                        "resumed": True,
                        **(await _numeric_payload(runtime, existing, display_binding=binding, story_projection_compatible=compatible)),
                    }
                if session_id == existing.session.session_id:
                    return _error("numeric_replacement_session_id_must_differ", 400)
                if existing.session.status != "ended":
                    return _error("numeric_active_session_cannot_restart", 409)
            # This opening creates a new performance. A Session id is client-supplied and may be reused
            # once its file is gone, while the previous performance's cold archive survives: crediting
            # that archived range would skip this performance's turns. Resume paths above keep the id.
            try:
                session_id_claimed = await asyncio.to_thread(
                    _archive_store(config_manager).session_id_is_claimed,
                    session_id,
                    raise_on_io_error=True,
                )
            except (NumericV2ArchiveError, OSError) as exc:
                # Reading an owned id as free would let this opening adopt the receipt or overwrite
                # the staged copy of a performance that still owns the id.
                logger.warning(
                    "Numeric v2 检查会话 id 占用状态失败: %s",
                    session_id,
                    exc_info=True,
                )
                return _error(_archive_scan_reason(exc), 503)
            if session_id_claimed:
                return _error("numeric_session_id_already_archived", 409)

        # Opening model calls hold neither character nor story locks; reread/revalidate all mutable facts before final commit.
        opening = await generate_validated_opening(
            engine=runtime.engine,
            config_manager=config_manager,
            session_id=session_id,
            catgirl_binding=binding,
            actor_budget_profile=actor_budget_profile,
        )
        # Replacement deletes the previous run's receipts; wait for an in-flight archive.
        async with _memory_operation_lock(
            config_manager, story_id,
        ), character_config_mutation_lock, runtime.story_session_guard():
            # During Actor calls, scripts can be deleted or same-ID reinstalled; verify the original package is still current before committing.
            current_registry = NumericV2PackageRegistry(
                _numeric_root(config_manager) / "numeric_v2" / "packages"
            )
            current_engine = await asyncio.to_thread(current_registry.load_engine, story_id)
            if current_engine.compiled.package_hash != runtime.engine.compiled.package_hash:
                raise NumericV2PackageError("numeric_story_changed_during_start")
            # The admission check at entry ran without this lock and the opening call yielded: a delete
            # started meanwhile may have left a partial rollback. The replacement below publishes the
            # previous performance's staged cold archive from the restored Session, so a story that is
            # recovery-blocked is re-checked here before anything becomes visible.
            _assert_story_recovered(current_registry, story_id)
            # Re-resolve the bound character: an ordinary opening still requires its character
            # to be the current one (switching A to B with casting on must not silently submit
            # A's ordinary opening as a cast opening), while an explicit cast opening keeps
            # checking its selected character id and the casting switch.
            if started_through_casting:
                # The switch is re-read here as well: resolving a selected id accepts it once
                # another window has made it the current character, and that path never consults
                # the switch, so a cast opening could otherwise land after casting was turned off.
                if not numeric_v2_cast_enabled(config_manager):
                    return _error("catgirl_changed_requires_new_session", 409)
                current_binding = _current_catgirl_binding(config_manager, binding["character_id"])
            else:
                current_binding = _current_catgirl_binding(config_manager)
            if current_binding != binding:
                raise ValueError("catgirl_changed_requires_new_session")
            existing, compatible = await _restore_selected_session(runtime, binding)
            if existing is not None:
                _ensure_current_catgirl(existing.session, config_manager)
                # Another start request may commit while Actor runs; preserve resume-existing-progress semantics.
                if not replace_existing:
                    return {
                        "ok": True,
                        "resumed": True,
                        **(await _numeric_payload(runtime, existing, display_binding=binding, story_projection_compatible=compatible)),
                    }
                if session_id == existing.session.session_id:
                    return _error("numeric_replacement_session_id_must_differ", 400)
                if existing.session.status != "ended":
                    return _error("numeric_active_session_cannot_restart", 409)
            # The check before the model call ran without the final lock: another window can create a
            # Session with this same id, archive it and replace it while the opening generates, so the
            # storage check here only sees that the old Session file is gone. Recheck under the lock
            # used for the commit, after the resume branches, before this opening may take the id.
            try:
                session_id_claimed = await asyncio.to_thread(
                    _archive_store(config_manager).session_id_is_claimed,
                    session_id,
                    raise_on_io_error=True,
                )
            except (NumericV2ArchiveError, OSError) as exc:
                logger.warning(
                    "Numeric v2 检查会话 id 占用状态失败: %s",
                    session_id,
                    exc_info=True,
                )
                return _error(_archive_scan_reason(exc), 503)
            if session_id_claimed:
                return _error("numeric_session_id_already_archived", 409)

            await _assert_numeric_writable(config_manager, "sessions")
            if existing is not None:
                archive_store = _archive_store(config_manager)
                # A written receipt whose version fields were corrupted can never be ordered, so
                # keeping its staged copy alive would leave the confirmed version unpublished for
                # good. Rebuild the number from that same staged copy first: it is the projection of
                # the same version and is accepted only for this Session's story, character and
                # opening. Receipts whose staged copy cannot prove the boundary stay untouched.
                try:
                    # Rewriting receipts goes through the store mutation guard, exactly like every other
                    # receipt write: a cloud-restore starting right after the writability check must not
                    # see this thread write into files it is replacing, and cancelling the request must
                    # wait for this write instead of releasing the role/story locks under it.
                    repaired, unrepairable = await archive_store.mutate(
                        archive_store.repair_unordered_written_receipts,
                        existing.session.session_id,
                        session=existing.session,
                        raise_on_io_error=True,
                    )
                except (NumericV2ArchiveError, OSError) as exc:
                    logger.warning(
                        "Numeric v2 重新开始前重建回执版本字段失败: %s",
                        existing.session.session_id,
                        exc_info=True,
                    )
                    return _error(_archive_scan_reason(exc), 503)
                if repaired:
                    logger.warning(
                        "Numeric v2 重新开始前按暂存副本重建了 %d 条回执的版本字段: %s",
                        len(repaired),
                        existing.session.session_id,
                    )
                if unrepairable:
                    logger.warning(
                        "Numeric v2 重新开始遇到版本字段无法重建的回执: %s",
                        ", ".join(unrepairable),
                    )
                previous_receipt = await archive_store.aload_for_session(
                    existing.session.session_id
                )
                if not archive_store.receipt_owns_session(previous_receipt, existing.session):
                    # The pointer can predate the owner filter (a reused Session id). Publishing it,
                    # or treating it as this Session's pending archive, would hand another
                    # performance's copy to this restart (see 8d1e9b730 and review 4997326052).
                    previous_receipt = None
                pending_written_archive = (
                    previous_receipt is not None
                    and await asyncio.to_thread(
                        archive_store.has_pending_public_archive,
                        previous_receipt,
                    )
                )
                # An interrupted forget froze its delete list from the visible archives. Publishing
                # a staged copy now would leave a cold archive that the retried forget never targets,
                # so the replacement only drops the old receipts instead of resurrecting them.
                forget_pending = await asyncio.to_thread(
                    archive_store.pending_forget,
                    str(existing.session.story_package_id or ""),
                    str(binding.get("character_id") or ""),
                ) is not None
                pointer_receipt_id = ""
                if pending_written_archive and not forget_pending:
                    try:
                        staged_verdict = await asyncio.to_thread(
                            archive_store.staged_archive_verdict,
                            previous_receipt,
                            session_revision=getattr(existing.session, "revision", None),
                        )
                    except (NumericV2ArchiveError, OSError) as exc:
                        # An unreadable staged copy may be readable on retry; abort instead of
                        # treating it as damaged and replacing the Session without it.
                        logger.warning(
                            "Numeric v2 重新开始前检查暂存冷档失败: %s",
                            existing.session.session_id,
                            exc_info=True,
                        )
                        return _error(_archive_scan_reason(exc), 503)
                    if staged_verdict == "unverifiable":
                        # The staged copy itself can never be published (damaged body, read-contract
                        # failure, or another story/character/performance/version). Blocking here
                        # would leave the player unable to restart at all, so the copy moves aside
                        # with its bytes intact and the restart falls through to the backfill below.
                        quarantined = await archive_store.mutate(
                            archive_store.quarantine_unverifiable_staged_archive,
                            previous_receipt,
                        )
                        if not quarantined:
                            logger.warning(
                                "Numeric v2 重新开始前无法隔离无法核验的暂存冷档: %s",
                                existing.session.session_id,
                            )
                            return _error("numeric_public_archive_pending", 503)
                        logger.warning(
                            "Numeric v2 重新开始前隔离了无法核验的暂存冷档: %s",
                            previous_receipt.get("receipt_id"),
                        )
                        pending_written_archive = False
                if pending_written_archive and not forget_pending:
                    # Publish the written receipt's own staged copy before replacing the Session;
                    # rewriting it from the newer Session snapshot would disagree with the summary
                    # already stored in memory. A failure keeps the old Session, receipt and staged
                    # copy intact and aborts the replacement.
                    publish_result = await archive_store.acommit_staged_public_archive(previous_receipt)
                    if getattr(publish_result, "status", "complete") not in {"complete", "superseded"}:
                        # The visible archive does not hold this confirmed version yet (it may belong
                        # to another performance that reused the id). The replacement deletes this
                        # receipt and its staged copy, which is the only cold copy left; abort so the
                        # retry can publish first.
                        logger.warning(
                            "Numeric v2 重新开始前未能发布已确认的暂存冷档: %s",
                            existing.session.session_id,
                        )
                        return _error("numeric_public_archive_pending", 503)
                    pointer_receipt_id = str(previous_receipt.get("receipt_id") or "")
                if not forget_pending:
                    # Another still-staged confirmed version can outlive the pointer, including one
                    # with a higher revision than the pointer receipt just published above: the
                    # replacement deletes every receipt of this Session with its staged copy, so
                    # scanning only in the pointer-less case would drop that version's only cold
                    # copy. A receipt published above is no longer staged and is filtered out here.
                    try:
                        staged_receipts = await asyncio.to_thread(
                            archive_store.list_unpublished_written_receipts,
                            existing.session.session_id,
                            str(binding.get("character_id") or ""),
                            session=existing.session,
                            raise_on_io_error=True,
                        )
                    except (NumericV2ArchiveError, OSError) as exc:
                        # The replacement deletes this Session's receipts (and their staged copies).
                        # An unreadable receipt may still be the only copy of a confirmed version, so
                        # abort instead of publishing what happens to be readable (review 4992232274).
                        logger.warning(
                            "Numeric v2 重新开始前扫描待发布回执失败: %s",
                            existing.session.session_id,
                            exc_info=True,
                        )
                        return _error(_archive_scan_reason(exc), 503)
                    for staged_receipt in staged_receipts:
                        if str(staged_receipt.get("receipt_id") or "") == pointer_receipt_id:
                            # Already published above; a second attempt would only report the same
                            # pending state and make one guard hide the other.
                            continue
                        try:
                            staged_verdict = await asyncio.to_thread(
                                archive_store.staged_archive_verdict,
                                staged_receipt,
                                session_revision=getattr(existing.session, "revision", None),
                            )
                        except (NumericV2ArchiveError, OSError) as exc:
                            logger.warning(
                                "Numeric v2 重新开始前检查待发布暂存冷档失败: %s",
                                staged_receipt.get("receipt_id"),
                                exc_info=True,
                            )
                            return _error(_archive_scan_reason(exc), 503)
                        if staged_verdict == "unverifiable":
                            # Same rule as the pointer receipt: a copy that can never be published
                            # must not abort the restart, but it stays out of the active scans.
                            quarantined = await archive_store.mutate(
                                archive_store.quarantine_unverifiable_staged_archive,
                                staged_receipt,
                            )
                            if not quarantined:
                                logger.warning(
                                    "Numeric v2 重新开始前无法隔离无法核验的暂存冷档: %s",
                                    staged_receipt.get("receipt_id"),
                                )
                                return _error("numeric_public_archive_pending", 503)
                            logger.warning(
                                "Numeric v2 重新开始前隔离了无法核验的暂存冷档: %s",
                                staged_receipt.get("receipt_id"),
                            )
                            # This copy was the only cold copy of its confirmed version. Its receipt
                            # is already written, so no later scan would publish it; the backfill
                            # below is what covers that version from the Session snapshot.
                            pending_written_archive = False
                            continue
                        publish_result = await archive_store.acommit_staged_public_archive(
                            staged_receipt,
                            allow_non_pointed=True,
                        )
                        if getattr(publish_result, "status", "complete") not in {"complete", "superseded"}:
                            # Same reason as the pointer receipt above: an unpublished staged copy
                            # must not be deleted by the replacement that follows.
                            logger.warning(
                                "Numeric v2 重新开始前未能发布仍未覆盖的暂存冷档: %s",
                                staged_receipt.get("receipt_id"),
                            )
                            return _error("numeric_public_archive_pending", 503)
                if not forget_pending:
                    session_revision = getattr(existing.session, "revision", None)
                    # A receipt with no staged copy cannot publish itself: backfill from the Session
                    # snapshot truncated at the revision that receipt itself confirmed. Publishing the
                    # pointer's staged copy above does not prove the newest confirmation is visible --
                    # the pointer may name an older receipt, and then the visible copy stops at that
                    # revision while the newer one (written, its staged copy consumed before the crash)
                    # has nothing left to publish. Skipping here would delete that receipt with the old
                    # Session and drop the turns it already saved. Treating a confirmed older receipt as
                    # "nothing to archive" would delete the only full copy with the old Session, and
                    # archiving the whole newer snapshot would persist turns the player never recorded
                    # (review 6429177309).
                    try:
                        legacy_receipt = await asyncio.to_thread(
                            archive_store.newest_written_receipt_for_session,
                            existing.session.session_id,
                            character_id=str(binding.get("character_id") or ""),
                            session=existing.session,
                            raise_on_io_error=True,
                        )
                    except (NumericV2ArchiveError, OSError) as exc:
                        # Reading a receipt as "absent" after a transient failure would skip the only
                        # backfill this pre-upgrade version gets, and the replacement deletes it with
                        # the old Session. Abort and keep the old Session, receipt and copy intact.
                        logger.warning(
                            "Numeric v2 重新开始前扫描旧格式回执失败: %s",
                            existing.session.session_id,
                            exc_info=True,
                        )
                        return _error(_archive_scan_reason(exc), 503)
                    legacy_story_id = str(
                        (legacy_receipt or {}).get("story_id")
                        or existing.session.story_package_id
                        or ""
                    )
                    # Order by the version the receipt actually confirmed, under the same
                    # non-negative rule that publication, watermarking and receipt ordering use:
                    # taking a raw ``-1`` range here would truncate this backfill to no turns and,
                    # because the old Session is deleted afterwards, drop dialogue the receipt had
                    # already saved. Falls back to the Session only when both fields are unreadable,
                    # which may hold turns the player never confirmed for archiving.
                    legacy_revision = NumericV2ArchiveStore.orderable_confirmation_revision(
                        legacy_receipt or {}
                    )
                    if legacy_revision is None and isinstance(session_revision, int):
                        legacy_revision = session_revision
                    needs_legacy_archive = legacy_receipt is not None
                    legacy_opening_performed_at = str(
                        getattr(existing.session, "opening_performed_at", "") or ""
                    )
                    if needs_legacy_archive and await asyncio.to_thread(
                        archive_store.has_valid_public_archive,
                        session_id=existing.session.session_id,
                        story_id=legacy_story_id,
                        revision=legacy_revision,
                        character_id=str(binding.get("character_id") or ""),
                        catgirl_name=str(binding.get("catgirl_name") or ""),
                        opening_performed_at=legacy_opening_performed_at,
                    ):
                        # A retry after a failed Session replacement must not rewrite a cold archive
                        # that an earlier restart already published from the receipt's staged copy.
                        needs_legacy_archive = False
                    if (
                        needs_legacy_archive
                        and not await asyncio.to_thread(
                            archive_store.has_valid_public_archive,
                            session_id=existing.session.session_id,
                            story_id=legacy_story_id,
                            character_id=str(binding.get("character_id") or ""),
                            catgirl_name=str(binding.get("catgirl_name") or ""),
                            opening_performed_at=legacy_opening_performed_at,
                        )
                        and await asyncio.to_thread(
                            archive_store.has_valid_public_archive,
                            session_id=existing.session.session_id,
                        )
                    ):
                        # The one archive slot for this id holds a readable copy of another
                        # performance: writing here would overwrite its visible copy, so keep the
                        # old Session, receipts and staged copies. A corrupt copy still gets the
                        # backfill that repairs it.
                        logger.warning(
                            "Numeric v2 重新开始前发现旧会话冷档属于其他演绎: %s",
                            existing.session.session_id,
                        )
                        return _error("numeric_public_archive_conflict", 409)
                    if needs_legacy_archive:
                        legacy_session = existing.session
                        confirmed_revision = legacy_revision
                        if (
                            isinstance(confirmed_revision, int)
                            and isinstance(session_revision, int)
                            and confirmed_revision < session_revision
                        ):
                            legacy_session = dataclasses.replace(
                                existing.session,
                                revision=confirmed_revision,
                                performance_history=tuple(
                                    turn
                                    for turn in existing.session.performance_history
                                    if isinstance(turn.get("revision"), int)
                                    and not isinstance(turn.get("revision"), bool)
                                    and turn["revision"] <= confirmed_revision
                                ),
                                # The later run only exists because this version was resumed, and
                                # resuming requires a player exit; a natural ending is terminal. That
                                # earlier version therefore paused, so it must not inherit the later
                                # run's completion and report an ending it never stored.
                                ended_reason="user_exit",
                            )
                        # Support preupgrade Sessions already written to memory but lacking cold archives;
                        # never delete old recovery slots if cold-archive persistence fails.
                        ending = None
                        if legacy_session is existing.session:
                            previous_public = (await _numeric_payload(
                                runtime,
                                existing,
                                display_binding=binding,
                                story_projection_compatible=compatible,
                            ))
                            ending = (previous_public["scene"] or {}).get("ending")
                        await archive_store.awrite_public_archive(
                            title=str(runtime.engine.story["meta"]["title"]),
                            session=legacy_session,
                            ending=ending,
                        )
                stored = await runtime.replace_active_session(
                    previous_session_id=existing.session.session_id,
                    session_id=session_id,
                    catgirl_binding=binding,
                    opening_performance=opening,
                    actor_budget_profile=actor_budget_profile,
                    cast_admitted=started_through_casting,
                )
                # The new Session atomically owns the recovery slot; old Session receipts have no valid consumers.
                try:
                    await archive_store.mutate(
                        archive_store.delete_session_receipts,
                        existing.session.session_id,
                        session=existing.session,
                    )
                except (NumericV2ArchiveError, OSError, NumericV2StoreRevisionConflictError, MaintenanceModeError):
                    # New Session/slot already committed: defer failed old-receipt cleanup rather than report successful restart as failure.
                    logger.warning(
                        "Numeric v2 重新开始后清理旧回执失败: %s",
                        existing.session.session_id,
                        exc_info=True,
                    )
            else:
                # Create Sessions only after opening Actor succeeds, preventing empty shells from polluting recovery pointers.
                stored = await runtime.start_session(
                    session_id=session_id,
                    catgirl_binding=binding,
                    opening_performance=opening,
                    actor_budget_profile=actor_budget_profile,
                    cast_admitted=started_through_casting,
                )
            trace_event("opening.committed", state=trace_state(stored.session),
                        performance=stored.session.opening_performance)
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2SessionExistsError:
        return _error("numeric_session_exists", 409)
    except NumericV2ActorUnavailableError:
        return _error("numeric_v2_actor_unavailable", 503)
    except NumericV2ActorError:
        return _error("numeric_v2_actor_failed", 502)
    except (NumericV2StoreError, NumericV2RuntimeError) as exc:
        return _domain_value_error(exc, 400)
    except ValueError as exc:
        if str(exc) == "catgirl_changed_requires_new_session":
            return _domain_value_error(exc, 409)
        return _domain_value_error(exc, 400)
    return {"ok": True, **(await _numeric_payload(runtime, stored, display_binding=binding))}


@router.get("/session/active")
async def get_active_numeric_session(story_id: str, character_id: str = ""):
    config_manager = get_config_manager()
    try:
        runtime = await _runtime_for_story(config_manager, str(story_id or "").strip())
        # Recovery, identity revalidation, and receipt repair share character-then-story locks, preventing orphan receipts after deletion.
        async with character_config_mutation_lock, runtime.story_session_guard():
            binding = _current_catgirl_binding(config_manager, character_id or None)
            stored, compatible = await _restore_selected_session(runtime, binding)
            if stored is None:
                return _error("numeric_session_not_found", 404)
            binding = _ensure_current_catgirl(stored.session, config_manager)
            receipt = (
                await _create_ended_receipt(config_manager, stored.session)
                if stored.session.status == "ended"
                else None
            )
            archive_public_pending = await _archive_public_pending(config_manager, receipt)
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2ArchiveError as exc:
        # The ending receipt cannot be read, so the page cannot tell "no pending receipt" from
        # "not known yet": answering without it clears the save/skip prompt until the next story
        # switch. Report a retryable status and let the page keep its pending state.
        return _error(_archive_scan_reason(exc), 503)
    except NumericV2StoreError as exc:
        return _error(str(exc), 422)
    except ValueError as exc:
        return _domain_value_error(exc, 409)
    return {
        "ok": True,
        "resumed": True,
        **(await _numeric_payload(
            runtime,
            stored,
            end_receipt=receipt,
            display_binding=binding,
            story_projection_compatible=compatible,
            archive_public_pending=archive_public_pending,
        )),
    }


@router.get("/session/{session_id}")
@_track_theater_activity
async def get_numeric_session(request: Request, session_id: str, story_id: str, claim_activity: bool = True):
    config_manager = get_config_manager()
    try:
        runtime = await _runtime_for_story(config_manager, str(story_id or "").strip())
        # Specific-Session recovery also locks receipt writes in the same order as character/story deletion.
        async with character_config_mutation_lock, runtime.story_session_guard():
            stored = await runtime.restore_session(session_id)
            if (
                stored is None
                or stored.session.story_package_id != runtime.engine.story_id
            ):
                # Session IDs locate globally, but explicit recovery may project only nodes from the requested script.
                return _error("numeric_session_not_found", 404)
            binding = _ensure_current_catgirl(stored.session, config_manager)
            receipt = (
                await _create_ended_receipt(config_manager, stored.session)
                if stored.session.status == "ended"
                else None
            )
            archive_public_pending = await _archive_public_pending(config_manager, receipt)
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2ArchiveError as exc:
        # Same as the active-session read: an unreadable receipt is unknown, not absent.
        return _error(_archive_scan_reason(exc), 503)
    except NumericV2StoreError as exc:
        return _error(str(exc), 422)
    except ValueError as exc:
        return _domain_value_error(exc, 409)
    return {
        "ok": True,
        **(await _numeric_payload(
            runtime,
            stored,
            end_receipt=receipt,
            display_binding=binding,
            archive_public_pending=archive_public_pending,
        )),
    }


_FORGET_PENDING_REASON = "numeric_theater_memory_forget_pending"


class _NumericV2ForgetPendingError(RuntimeError):
    """An explicit story forget is still pending for this story and character."""


async def _forget_pending(config_manager: Any, story_id: str, character_id: str) -> bool:
    return bool(await asyncio.to_thread(
        _archive_store(config_manager).pending_forget, story_id, character_id,
    ))


async def _assert_commit_allowed(config_manager: Any, story_id: str, character_id: str) -> None:
    """Final pre-commit gate: cloudsave write fence plus no forget prepared meanwhile."""

    await _assert_numeric_writable(config_manager, "sessions")
    # Runs under the character lock and story guard, the same locks forget takes
    # to write its intent, so a forget cannot slip in between check and commit.
    if await _forget_pending(config_manager, story_id, character_id):
        raise _NumericV2ForgetPendingError(_FORGET_PENDING_REASON)


@router.post("/session/input")
@_track_theater_activity
async def submit_numeric_input(request: Request):
    # Request statistics include failed attempts/dispute reviews, without Session persistence or ordinary-chat pollution.
    with numeric_v2_usage_scope() as calls:
        response = await _submit_numeric_input(request)
    return with_numeric_v2_usage(response, calls)


async def _submit_numeric_input(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"})
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    if not story_id or not session_id:
        return _error("story_id_and_session_id_required", 400)
    turn_lock = _request_lock(
        _turn_request_locks,
        "\x1f".join((story_id, session_id, str(payload.get("client_turn_id") or ""))),
    )
    async with turn_lock:
        return await _submit_numeric_input_once(payload, story_id, session_id)


async def _submit_numeric_input_once(
    payload: dict[str, Any],
    story_id: str,
    session_id: str,
):
    """Run one turn submission; the caller holds this client_turn_id's in-flight lock."""

    try:
        turn = TurnRequestV2.from_mapping(payload)
        config_manager = get_config_manager()
        runtime = await _runtime_for_story(config_manager, story_id)
        current = await runtime.restore_session(session_id)
        if current is None:
            return _error("numeric_session_not_found", 404)
        current_binding = _ensure_current_catgirl(current.session, config_manager)
        # Idempotent replay returns committed snapshots without model calls or repeated settlement.
        if turn.client_turn_id in current.session.processed_client_turn_ids:
            replay_receipt = None
            replay_receipt_pending = False
            if current.session.status == "ended":
                try:
                    replay_receipt = await _create_receipt_for_existing_ended_session(
                        config_manager, runtime, current.session,
                    )
                except (ValueError, OSError, MaintenanceModeError):
                    replay_receipt_pending = True
            return {
                "ok": True,
                "idempotent_replay": True,
                "end_receipt_pending": replay_receipt_pending,
                **(await _numeric_payload(
                    runtime,
                    current,
                    end_receipt=replay_receipt,
                    display_binding=current_binding,
                    archive_public_pending=await _archive_public_pending(config_manager, replay_receipt),
                )),
            }
        forget_scope = (
            str(current.session.story_package_id),
            str(current.session.catgirl_binding.get("character_id") or ""),
        )
        # A pending explicit forget must finish (or be retried) before the story
        # gains new turns; checked again under the commit locks below.
        if await _forget_pending(config_manager, *forget_scope):
            return _error(_FORGET_PENDING_REASON, 409)
        if current.session.status == "ended":
            return _error("session_already_ended", 409)
        if turn.base_revision != current.session.revision:
            return _error("numeric_base_revision_mismatch", 409)
        if turn.input_source == "reinvite":
            # Historical receipts remain readable/idempotent; new fallback requests are retired.
            return _error("numeric_reinvitation_not_available", 422)
        if turn.input_source == "accept_invitation" and not runtime.engine.invitation_acceptance_route(
                current.session, ledger_events=current.ledger_events):
            return _error("numeric_invitation_acceptance_not_available", 409)
        if (
            turn.input_source == "suggestion"
            and turn.message not in _current_suggested_inputs(current.session)
        ):
            # Recommendation sources may reference only buttons published in the current revision; stale/forged text cannot change Actor pacing.
            return _error("numeric_suggested_input_not_current", 409)
        # HTTP handles prevalidation/error mapping only; application workflows fix model sequencing and atomic commits.
        workflow = await execute_numeric_v2_turn(
            config_manager=config_manager,
            runtime=runtime,
            current=current,
            turn=turn,
            ensure_current_binding=lambda session: _ensure_current_catgirl(
                session,
                config_manager,
            ),
            before_commit=lambda: _assert_commit_allowed(config_manager, *forget_scope),
        )
        outcome = workflow.outcome
        performance = workflow.performance
        stored = workflow.stored
        current_binding = workflow.display_binding
        end_receipt = None
        end_receipt_pending = False
        if stored.session.status == "ended":
            try:
                end_receipt = await _create_receipt_for_existing_ended_session(
                    config_manager, runtime, stored.session,
                )
            except (ValueError, OSError, MaintenanceModeError):
                # The turn is already committed. Later snapshot reads retry the
                # receipt; report the authoritative ending rather than a failed input.
                end_receipt_pending = True
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except (NumericV2RevisionConflictError, NumericV2StoreRevisionConflictError) as exc:
        if str(exc) == "session_already_ended":
            return _error("session_already_ended", 409)
        return _error("numeric_base_revision_mismatch", 409)
    except NumericV2ArchiveError as exc:
        # Repairing the ending receipt aborts on a transient read failure instead of claiming the
        # archived range is empty; the turn itself is durable, so let the page retry.
        return _error(_archive_scan_reason(exc), 503)
    except NumericV2DuplicateTurnError:
        return _error("numeric_duplicate_client_turn_id", 409)
    except _NumericV2ForgetPendingError:
        return _error(_FORGET_PENDING_REASON, 409)
    except NumericV2SessionNotFoundError:
        return _error("numeric_session_not_found", 404)
    except NumericV2ActorUnavailableError:
        return _error("numeric_v2_actor_unavailable", 503)
    except NumericV2EvaluatorUnavailableError:
        # The frontend restores the input and suggestions for this reason.
        return _error("numeric_v2_evaluator_unavailable", 503)
    except NumericV2ActorError:
        return _error("numeric_v2_actor_failed", 502)
    except (NumericV2RuntimeError, NumericV2StoreError) as exc:
        if str(exc) == "numeric_invitation_acceptance_not_available":
            return _domain_value_error(exc, 409)
        return _domain_value_error(exc, 400)
    except ValueError as exc:
        if str(exc) in {
            "catgirl_changed_requires_new_session",
            "catgirl_profile_changed_requires_retry",
        }:
            return _domain_value_error(exc, 409)
        return _domain_value_error(exc, 400)
    return {
        "ok": True,
        "resolved_turn": {
            # route_status is not returned: "conditions_blocked" and friends
            # would let a player probe hidden route thresholds by repeating input.
            "route_changed": outcome.ledger_event["from_node_id"] != outcome.ledger_event["to_node_id"],
        },
        "performance": _public_performance(performance),
        "end_receipt_pending": end_receipt_pending,
        "evaluator_degraded": workflow.diagnostics.get("evaluator_degraded") is True,
        **(await _numeric_payload(
            runtime,
            stored,
            end_receipt=end_receipt,
            display_binding=current_binding,
            archive_public_pending=await _archive_public_pending(config_manager, end_receipt),
        )),
    }


@router.post("/session/end")
@_track_theater_activity
async def end_numeric_session(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(request, payload=payload, error_defaults={"ok": False, "reason": "csrf_validation_failed"})
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    base_revision = payload.get("base_revision")
    base_lifecycle_revision = payload.get("base_lifecycle_revision")
    if (
        not story_id
        or not session_id
        or isinstance(base_revision, bool)
        or not isinstance(base_revision, int)
        or base_revision < 0
        or isinstance(base_lifecycle_revision, bool)
        or not isinstance(base_lifecycle_revision, int)
        or base_lifecycle_revision < 0
    ):
        return _error("numeric_session_end_request_invalid", 400)
    try:
        config_manager = get_config_manager()
        runtime = await _runtime_for_story(config_manager, story_id)
        # Commit ending state/receipts with current character facts, always locking character before story.
        async with character_config_mutation_lock, runtime.story_session_guard():
            story_projection_compatible = True
            try:
                current = await runtime.restore_session(session_id)
            except NumericV2RuntimeError as exc:
                if str(exc) not in {
                    "story_package_revision_mismatch",
                    "story_package_hash_mismatch",
                }:
                    raise
                # Ending changes lifecycle only. Old Sessions may finalize after script upgrades,
                # without resuming enactment or projecting old nodes through new scripts.
                current = await runtime.restore_session_for_lifecycle(session_id)
                story_projection_compatible = False
            if current is None:
                return _error("numeric_session_not_found", 404)
            current_binding = _ensure_current_catgirl(
                current.session,
                config_manager,
            )
            idempotent_replay = current.session.status == "ended"
            if idempotent_replay:
                # If Session committed but receipt writing failed, repair receipts only; idempotent replay allows adjacent lifecycle states only.
                if (
                    current.session.revision != base_revision
                    or current.session.ended_reason != (
                        "cancelled_start" if payload.get("cancelled_start") is True else "user_exit"
                    )
                    or current.session.lifecycle_revision != base_lifecycle_revision + 1
                ):
                    raise NumericV2StoreRevisionConflictError("numeric_base_revision_mismatch")
                stored = current
            else:
                if payload.get("cancelled_start") is True and not get_takeover_lease_registry().can_retire_cancelled_theater_start(
                    story_id, session_id, current.session.lifecycle_revision,
                    str(request.headers.get("X-Neko-Theater-Activity", "")).strip(),
                ):
                    return _error("numeric_cancelled_start_taken_over", 409)
                await _assert_numeric_writable(config_manager, "sessions")
                stored = await runtime.end_session(
                    session_id,
                    base_revision=base_revision,
                    base_lifecycle_revision=base_lifecycle_revision,
                    reason="cancelled_start" if payload.get("cancelled_start") is True else "user_exit",
                )
            receipt = await _create_ended_receipt(
                config_manager,
                stored.session,
            )
            archive_public_pending = await _archive_public_pending(config_manager, receipt)
        if idempotent_replay:
            return {
                "ok": True,
                "idempotent_replay": True,
                **(await _numeric_payload(
                    runtime,
                    current,
                    end_receipt=receipt,
                    display_binding=current_binding,
                    story_projection_compatible=story_projection_compatible,
                    archive_public_pending=archive_public_pending,
                )),
            }
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2StoreRevisionConflictError:
        return _error("numeric_base_revision_mismatch", 409)
    except NumericV2SessionNotFoundError:
        return _error("numeric_session_not_found", 404)
    except NumericV2ArchiveError as exc:
        # The ending itself is durable; only the receipt (and its watermark recovery) failed to read,
        # so answer 503 and let the page retry instead of reporting an empty archived range.
        return _error(_archive_scan_reason(exc), 503)
    except (NumericV2StoreError, NumericV2RuntimeError) as exc:
        return _domain_value_error(exc, 400)
    except ValueError as exc:
        return _domain_value_error(exc, 409)
    return {
        "ok": True,
        **(await _numeric_payload(
            runtime,
            stored,
            end_receipt=receipt,
            display_binding=current_binding,
            story_projection_compatible=story_projection_compatible,
            archive_public_pending=archive_public_pending,
        )),
    }


@router.post("/session/resume")
@_track_theater_activity
async def resume_numeric_session(request: Request, claim_activity: bool = True):
    """Resume player-exited enactments; naturally concluded stories cannot resume here."""  # noqa: DOCSTRING_CJK

    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    base_revision = payload.get("base_revision")
    base_lifecycle_revision = payload.get("base_lifecycle_revision")
    if (
        not story_id
        or not session_id
        or isinstance(base_revision, bool)
        or not isinstance(base_revision, int)
        or base_revision < 0
        or isinstance(base_lifecycle_revision, bool)
        or not isinstance(base_lifecycle_revision, int)
        or base_lifecycle_revision < 0
    ):
        return _error("numeric_session_resume_request_invalid", 400)
    try:
        config_manager = get_config_manager()
        runtime = await _runtime_for_story(config_manager, story_id)
        # Recovery state/current character are shared mutable facts; read/revalidate under the standard lock order.
        # Resuming reopens the ledger, so it must not overlap an in-flight archive.
        async with _memory_operation_lock(
            config_manager, story_id,
        ), character_config_mutation_lock, runtime.story_session_guard():
            current = await runtime.restore_session(session_id)
            if current is None:
                return _error("numeric_session_not_found", 404)
            current_binding = _ensure_current_catgirl(current.session, config_manager)
            if await _forget_pending(
                config_manager,
                str(current.session.story_package_id),
                str(current.session.catgirl_binding.get("character_id") or ""),
            ):
                # Reopening would add turns past the frozen forget boundary.
                return _error(_FORGET_PENDING_REASON, 409)
            await _assert_numeric_writable(config_manager, "sessions")
            stored = await runtime.resume_session(
                session_id,
                base_revision=base_revision,
                base_lifecycle_revision=base_lifecycle_revision,
            )
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2StoreRevisionConflictError:
        return _error("numeric_base_revision_mismatch", 409)
    except NumericV2SessionNotFoundError:
        return _error("numeric_session_not_found", 404)
    except (NumericV2StoreError, NumericV2RuntimeError) as exc:
        return _domain_value_error(exc, 409)
    except ValueError as exc:
        return _domain_value_error(exc, 409)
    return {
        "ok": True,
        "resumed": True,
        **(await _numeric_payload(runtime, stored, display_binding=current_binding)),
    }


@router.post("/session/release")
async def release_numeric_session_activity(request: Request):
    """Drop one exiting capsule's server-side theater activity signal.

    When ``activity_claim_id`` is present, releases that window's claim across
    any character alias (including migrated leases after a server-side rename
    that the browser has not observed yet) while keeping other open windows'
    claims intact. If the router's tracked handle for that claim was superseded
    (``LeasePhase.REVOKED``) by a still-live higher-generation lease, release
    remains idempotently fenced (across repeated and claim-only requests) until
    the superseding lease finishes. Unnamed legacy callers without a claim
    release the supplied ``catgirl_name`` (or its untouched rename-migrated
    legacy lease) and fail open by TTL anyway.
    """

    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    raw_name = payload.get("catgirl_name")
    catgirl_name = raw_name.strip() if isinstance(raw_name, str) else ""
    claim = str(payload.get("activity_claim_id") or "").strip()
    if len(claim) > 160 or (not catgirl_name and not claim) or len(catgirl_name) > 256:
        return _error("numeric_release_character_required", 400)
    registry = get_takeover_lease_registry()
    if claim:
        # An activity_claim_id uniquely identifies one exiting theater window.
        # When no active fence exists on this claim, scope="claim" retires every
        # character alias (including rename-migrated leases) and tombstones the
        # claim. When any character on the claim is fenced by an externally
        # superseded higher-generation lease, never fall back to claim-wide
        # release: release only router-owned peer characters (following rename
        # lineage) with scope="character" while leaving every fenced handle
        # untouched.
        tracked_keys = [k for k in _theater_activity_leases if k[1] == claim]
        fenced_keys = {
            lease_key
            for lease_key in tracked_keys
            if lease_key in _theater_activity_leases
            and _is_active_revoked_fence(
                registry, lease_key, _theater_activity_leases[lease_key]
            )
        }
        has_archived_fence = _has_archived_theater_fence(registry, claim)
        tracked = _theater_activity_leases.get((catgirl_name, claim)) if catgirl_name else None
        if fenced_keys or has_archived_fence:
            if catgirl_name:
                target_names = {catgirl_name} | set(
                    registry.resolve_theater_rename_targets(catgirl_name, owner_id=claim)
                )
                if tracked is not None and (catgirl_name, claim) not in fenced_keys:
                    released = registry.release_theater_claim(
                        catgirl_name,
                        activity_claim_id=claim,
                        expected_lease=tracked,
                        scope="character",
                        include_isolated=True,
                        follow_rename_lineage=True,
                    )
                    if (
                        released
                        and _theater_activity_leases.get((catgirl_name, claim)) is tracked
                    ):
                        _theater_activity_leases.pop((catgirl_name, claim), None)
                # Target name may also be:
                # - the post-rename name of a non-fenced router peer still indexed
                #   under its pre-rename name, or
                # - a retired pre-rename name whose router peer(s) already moved to
                #   post-rename target(s) (possibly multiple active lineages after
                #   same-claim name reuse).
                for peer_key in tracked_keys:
                    if peer_key in fenced_keys:
                        continue
                    peer_tracked = _theater_activity_leases.get(peer_key)
                    if peer_tracked is None:
                        continue
                    owned = registry.resolve_owned_theater_lease(peer_tracked)
                    if owned is not None and owned.lanlan_name in target_names:
                        released = registry.release_theater_claim(
                            peer_key[0],
                            activity_claim_id=claim,
                            expected_lease=peer_tracked,
                            scope="character",
                            include_isolated=True,
                            follow_rename_lineage=True,
                        )
                        if (
                            released
                            and _theater_activity_leases.get(peer_key) is peer_tracked
                        ):
                            _theater_activity_leases.pop(peer_key, None)
                for archived_handle in list(_fenced_theater_handles.get(claim, ())):
                    if _is_active_revoked_fence(
                        registry, (archived_handle.lanlan_name, claim), archived_handle
                    ):
                        continue
                    owned = registry.resolve_owned_theater_lease(archived_handle)
                    if owned is not None and owned.lanlan_name in target_names:
                        released = registry.release_theater_claim(
                            archived_handle.lanlan_name,
                            activity_claim_id=claim,
                            expected_lease=archived_handle,
                            scope="character",
                            include_isolated=True,
                            follow_rename_lineage=True,
                        )
                        if released:
                            _remove_archived_theater_handle(claim, archived_handle)
            else:
                for peer_key in tracked_keys:
                    if peer_key in fenced_keys:
                        continue
                    peer_tracked = _theater_activity_leases.get(peer_key)
                    if peer_tracked is None:
                        continue
                    released = registry.release_theater_claim(
                        peer_key[0],
                        activity_claim_id=claim,
                        expected_lease=peer_tracked,
                        scope="character",
                        include_isolated=True,
                        follow_rename_lineage=True,
                    )
                    if (
                        released
                        and _theater_activity_leases.get(peer_key) is peer_tracked
                    ):
                        _theater_activity_leases.pop(peer_key, None)
                for archived_handle in list(_fenced_theater_handles.get(claim, ())):
                    if _is_active_revoked_fence(
                        registry, (archived_handle.lanlan_name, claim), archived_handle
                    ):
                        continue
                    released = registry.release_theater_claim(
                        archived_handle.lanlan_name,
                        activity_claim_id=claim,
                        expected_lease=archived_handle,
                        scope="character",
                        include_isolated=True,
                        follow_rename_lineage=True,
                    )
                    if released:
                        _remove_archived_theater_handle(claim, archived_handle)
        elif tracked is not None:
            released = registry.release_theater_claim(
                catgirl_name,
                activity_claim_id=claim,
                expected_lease=tracked,
                scope="claim",
                include_isolated=True,
                follow_rename_lineage=True,
            )
            if released:
                for lease_key in tracked_keys:
                    _theater_activity_leases.pop(lease_key, None)
                _fenced_theater_handles.pop(claim, None)
            elif not any(
                _is_active_revoked_fence(
                    registry, lease_key, _theater_activity_leases[lease_key]
                )
                for lease_key in tracked_keys
                if lease_key in _theater_activity_leases
            ) and not _has_archived_theater_fence(registry, claim):
                for lease_key in tracked_keys:
                    _theater_activity_leases.pop(lease_key, None)
                _fenced_theater_handles.pop(claim, None)
                registry.release_theater_claim(
                    "",
                    activity_claim_id=claim,
                    scope="claim",
                    include_isolated=True,
                )
        else:
            for lease_key in tracked_keys:
                _theater_activity_leases.pop(lease_key, None)
            _fenced_theater_handles.pop(claim, None)
            registry.release_theater_claim(
                "",
                activity_claim_id=claim,
                scope="claim",
                include_isolated=True,
            )
    else:
        lease_key = (catgirl_name, "")
        tracked = _theater_activity_leases.get(lease_key)
        if tracked is not None:
            released = registry.release_theater_claim(
                catgirl_name,
                activity_claim_id="",
                expected_lease=tracked,
                include_isolated=True,
                follow_rename_lineage=True,
            )
            if released:
                if _theater_activity_leases.get(lease_key) is tracked:
                    _theater_activity_leases.pop(lease_key, None)
            elif not _is_active_revoked_fence(registry, lease_key, tracked):
                if _theater_activity_leases.get(lease_key) is tracked:
                    _theater_activity_leases.pop(lease_key, None)
                if registry.get_theater_lease(catgirl_name, owner_id="") is None:
                    registry.release_theater_claim(
                        catgirl_name,
                        activity_claim_id="",
                        include_isolated=True,
                    )
        else:
            registry.release_theater_claim(
                catgirl_name,
                activity_claim_id="",
                include_isolated=True,
            )
    _prune_dead_theater_leases()
    return {"ok": True}


@router.post("/session/speak-block")
async def speak_numeric_block(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    playback_request_id = str(payload.get("playback_request_id") or "").strip()
    revision = payload.get("revision")
    lifecycle_revision = payload.get("lifecycle_revision")
    block_index = payload.get("block_index")
    dialogue_block_indexes = payload.get("dialogue_block_indexes")
    if (
        not story_id
        or not session_id
        or not playback_request_id
        or len(playback_request_id) > 160
        or isinstance(revision, bool)
        or not isinstance(revision, int)
        or revision < 0
        or type(lifecycle_revision) is not int
        or lifecycle_revision < 0
        or isinstance(block_index, bool)
        or not isinstance(block_index, int)
        or block_index < 0
        or (
            dialogue_block_indexes is not None
            and (
                not isinstance(dialogue_block_indexes, list)
                or not 1 <= len(dialogue_block_indexes) <= MAX_CONTENT_BLOCKS
                or any(
                    isinstance(index, bool) or not isinstance(index, int) or index < 0
                    for index in dialogue_block_indexes
                )
                or dialogue_block_indexes != sorted(set(dialogue_block_indexes))
                or dialogue_block_indexes[0] != block_index
            )
        )
    ):
        return _error("numeric_speak_block_request_invalid", 400)
    lock = _request_lock(_speak_request_locks, playback_request_id)
    async with lock:
        previous = _speak_request_results.get(playback_request_id)
        if previous is not None:
            return dict(previous)
        try:
            config_manager = get_config_manager()
            runtime = await _runtime_for_story(config_manager, story_id)
            stored = await runtime.restore_session(session_id)
            if stored is None:
                return _error("numeric_session_not_found", 404)
            current_binding = _ensure_current_catgirl(stored.session, config_manager)
            if stored.session.revision != revision:
                return _error("numeric_base_revision_mismatch", 409)
            if stored.session.lifecycle_revision != lifecycle_revision:
                return _error("numeric_base_lifecycle_revision_mismatch", 409)
            if stored.session.status == "ended" and stored.session.ended_reason not in (None, "natural_ending"):
                return _error("session_already_ended", 409)
            if revision == 0:
                performance = stored.session.opening_performance
            else:
                history_index = revision - 1
                if history_index >= len(stored.session.performance_history):
                    return _error("numeric_speak_block_not_found", 404)
                performance = stored.session.performance_history[history_index]
                if int(performance.get("revision") or -1) != revision:
                    return _error("numeric_speak_block_not_found", 404)
            block_group = _performance_block_group(performance, block_index)
            if block_group is None:
                return _error("numeric_speak_block_not_found", 404)
            blocks, block_offset = block_group
            local_block_index = block_index - block_offset
            block = blocks[local_block_index]
            if block.get("type") != "dialogue" or block.get("speaker_id") != "active_catgirl":
                return _error("numeric_speak_block_not_dialogue", 422)
            requested_indexes = dialogue_block_indexes or [block_index]
            dialogue_parts: list[str] = []
            for requested_index in requested_indexes:
                requested_group = _performance_block_group(performance, requested_index)
                if requested_group is None:
                    return _error("numeric_speak_block_not_found", 404)
                requested_blocks, requested_offset = requested_group
                if requested_offset != block_offset:
                    return _error("numeric_speak_blocks_cross_segment", 422)
                requested_block = requested_blocks[requested_index - requested_offset]
                if (
                    requested_block.get("type") != "dialogue"
                    or requested_block.get("speaker_id") != "active_catgirl"
                ):
                    return _error("numeric_speak_block_not_dialogue", 422)
                dialogue_parts.append(str(requested_block.get("text") or "").strip())
            # The block parser already stripped parenthesized actions; merge only frontend-declared, backend-revalidated dialogue blocks.
            dialogue_text = " ".join(dialogue_parts).strip()
            all_blocks = performance_content_blocks(performance)
            first_dialogue_index = next(
                (index for index, item in enumerate(all_blocks) if item.get("type") == "dialogue"),
                block_index,
            )
            from main_routers.shared_state import get_session_manager

            # Final identity/Session checks and TTS enqueue share lifecycle locks: character switches, script deletion, or
            # Session replacement occur before/after old dialogue queues, never as late writes after cleanup.
            async with character_config_mutation_lock, runtime.story_session_guard():
                latest = await runtime.restore_session(session_id)
                if latest is None:
                    return _error("numeric_session_not_found", 404)
                current_binding = _ensure_current_catgirl(
                    latest.session,
                    config_manager,
                )
                if latest.session.revision != revision:
                    return _error("numeric_base_revision_mismatch", 409)
                # End/resume leaves story revision and prose unchanged. Fence
                # its lifecycle separately, while allowing natural ending audio.
                if latest.session.lifecycle_revision != lifecycle_revision:
                    return _error("numeric_base_lifecycle_revision_mismatch", 409)
                if latest.session.status == "ended" and latest.session.ended_reason not in (None, "natural_ending"):
                    return _error("session_already_ended", 409)
                if revision == 0:
                    latest_performance = latest.session.opening_performance
                else:
                    latest_history_index = revision - 1
                    if latest_history_index >= len(latest.session.performance_history):
                        return _error("numeric_speak_block_not_found", 404)
                    latest_performance = latest.session.performance_history[
                        latest_history_index
                    ]
                if latest_performance != performance:
                    return _error("numeric_speak_block_not_found", 404)
                if latest.session.cast_admitted:
                    # Cast Sessions are read at the player's own pace from the opening admission,
                    # even after another window makes the cast character the current one.
                    result = {"ok": True, "skipped": "character_changed"}
                else:
                    result = await speak_committed_line(
                        dialogue_text,
                        session_id=session_id,
                        state_revision=revision,
                        # TTS uses the current name resolved from character_id; renamed characters have no voice config under old names.
                        character_name=str(current_binding.get("catgirl_name") or ""),
                        # Report the page's current character, not the Session's binding. An ordinary Session
                        # compares that name with character_name above and falls back when the viewed character changed.
                        resolve_current_catgirl=lambda: _current_catgirl_binding(config_manager)["catgirl_name"],
                        get_session_manager=get_session_manager,
                        metadata_kind="theater_numeric_v2_dialogue_block",
                        request_id=playback_request_id,
                        interrupt_audio=block_index == first_dialogue_index,
                    )
            response = {
                "ok": True,
                "block_index": block_index,
                "dialogue_block_count": len(dialogue_parts),
                **result,
            }
            if block_index == first_dialogue_index:
                response["first_dialogue"] = True
            _speak_request_results[playback_request_id] = response
            if len(_speak_request_results) > 512:
                expired_request_id = next(iter(_speak_request_results))
                _speak_request_results.pop(expired_request_id)
                _speak_request_locks.pop(expired_request_id, None)
            return response
        except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
            return _package_error(exc)
        except (NumericV2StoreError, NumericV2RuntimeError, ValueError) as exc:
            return _domain_value_error(exc, 409)


def _end_receipt_id(payload: Mapping[str, Any]) -> str:
    return str(payload.get("end_receipt_id") or "").strip()


async def _validated_receipt(
    store: NumericV2ArchiveStore,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Read asynchronously and verify clients reference only this ended Session's receipt."""  # noqa: DOCSTRING_CJK

    receipt = await store.aload(_end_receipt_id(payload))
    if receipt is None:
        raise NumericV2ArchiveError("numeric_end_receipt_not_found")
    # The client holds the version the receipt was written for. Order it the way publication
    # does: a readable range is authoritative, and ``revision`` is the fallback for receipts that
    # never carried one, so a damaged sibling field does not reject an honest retry.
    expected_revision = None
    for key in ("archive_through_revision", "revision"):
        value = receipt.get(key)
        # A negative version names no version: the baseline compared only ``revision``, so a
        # receipt whose readable range was a ``-1`` sentinel still accepted its honest ``revision``
        # retry, while treating it as expected would answer 409 for a publication that works.
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            expected_revision = value
            break
    for field, value in (
        ("story_id", str(payload.get("story_id") or "").strip()),
        ("session_id", str(payload.get("session_id") or "").strip()),
    ):
        if receipt.get(field) != value:
            raise NumericV2ArchiveError("numeric_end_receipt_mismatch")
    if expected_revision is None:
        # Nothing on the receipt can read the version, so no client value can be compared against
        # it. A written receipt only answers "already written" and reports whether its staged copy
        # is still unpublished; rejecting the honest retry here would leave that copy pending
        # forever. Pending receipts still need a version to publish or skip at, so they keep the
        # mismatch.
        if receipt.get("status") != "written":
            raise NumericV2ArchiveError("numeric_end_receipt_mismatch")
        return receipt
    if payload.get("revision") != expected_revision:
        raise NumericV2ArchiveError("numeric_end_receipt_mismatch")
    return receipt


@router.post("/session/archive")
async def archive_numeric_session(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    archive_request_id = str(payload.get("archive_request_id") or "").strip()
    if not archive_request_id or len(archive_request_id) > 160:
        return _error("numeric_archive_request_invalid", 400)
    lock = _request_lock(
        _archive_request_locks,
        _end_receipt_id(payload),
    )
    async with lock:
        store: NumericV2ArchiveStore | None = None
        receipt: dict[str, Any] | None = None
        try:
            config_manager = get_config_manager()
            store = _archive_store(config_manager)
            receipt = await _validated_receipt(store, payload)
            if await asyncio.to_thread(store.pending_forget, receipt["story_id"], receipt.get("character_id", "")):
                return _error("numeric_theater_memory_forget_pending", 409)
            if receipt.get("status") == "written":
                # Publishing a cold archive discloses the story's performance again, and every other
                # story entry point refuses a story whose interrupted delete could not be rolled back
                # (``_assert_story_recovered``). The retry must not become the one route that writes it
                # back, so answer like those routes and keep the receipt and staged copy for recovery.
                # The barrier also reads a delete transaction still prepared on disk, so the first
                # retry after a restart sees it even before this process ran its recovery pass.
                if numeric_v2_story_recovery_pending(
                    _numeric_root(config_manager), str(receipt.get("story_id") or ""),
                ):
                    raise NumericV2PackageError("numeric_story_recovery_pending")
                receipt_id = str(receipt.get("receipt_id") or "")
                public_pending = False
                try:
                    if await asyncio.to_thread(store.has_pending_public_archive, receipt):
                        # Publishing a cold archive and a story forget share the memory-operation,
                        # character-lifecycle and story locks. Re-read under all three so a forget
                        # or a newer receipt that landed after the first read is observed before any
                        # public archive is written.
                        async with _memory_operation_lock(config_manager, receipt["story_id"]):
                            async with (
                                character_config_mutation_lock,
                                numeric_v2_story_session_guard(
                                    _numeric_root(config_manager), receipt["story_id"],
                                ),
                            ):
                                receipt = await _validated_receipt(store, payload)
                                if await asyncio.to_thread(
                                    store.pending_forget,
                                    receipt["story_id"],
                                    receipt.get("character_id", ""),
                                ):
                                    return _error("numeric_theater_memory_forget_pending", 409)
                                if receipt.get("status") != "written":
                                    return _error("numeric_archive_state_changed", 409)
                                # A delete prepared or failed while this request waited must not
                                # hand the publish through: re-read the barrier under the locks.
                                if numeric_v2_story_recovery_pending(
                                    _numeric_root(config_manager), str(receipt.get("story_id") or ""),
                                ):
                                    raise NumericV2PackageError("numeric_story_recovery_pending")
                                # A written receipt's summary is already durable, but publishing its
                                # staged cold archive is a new disclosure of that character's
                                # performance. Re-check the receipt character's admission just like
                                # the ordinary archive path; a refusal keeps the receipt and staged
                                # copy for when casting is re-enabled or the character is current.
                                try:
                                    _current_catgirl_binding(
                                        config_manager,
                                        str(receipt.get("character_id") or "") or None,
                                    )
                                except ValueError as exc:
                                    if str(exc) != "catgirl_changed_requires_new_session":
                                        raise
                                    return _error(
                                        "catgirl_changed_requires_new_session",
                                        409,
                                        **(await _written_archive_error_fields(store, receipt)),
                                    )
                                await _assert_numeric_writable(config_manager, "archives")
                                if await asyncio.to_thread(
                                    store.has_pending_public_archive,
                                    receipt,
                                ):
                                    # A pointer that moved on must not strand this written version:
                                    # a non-pointed retry publishes its own staged copy under the
                                    # checks already taken here (locks, character admission, forget),
                                    # while the commit keeps the visible archive monotonic and never
                                    # takes the successor's pointer. Without this the retry answers
                                    # "already written" forever and the cold copy is never published.
                                    commit_result = await store.acommit_staged_public_archive(
                                        receipt,
                                        allow_non_pointed=True,
                                    )
                                    public_pending = getattr(commit_result, "status", "complete") in {
                                        "pending",
                                        "not_pointed",
                                    }
                                await store.areconcile_written_receipt(receipt)
                    else:
                        # A prior process may stop between atomic written-receipt and Session-watermark writes;
                        # repair the watermark before returning idempotent success, preventing duplicate old-turn archival after continuation.
                        await _assert_numeric_writable(config_manager, "archives")
                        await store.areconcile_written_receipt(receipt)
                except MaintenanceModeError as exc:
                    payload = maintenance_error_payload(exc)
                    payload.update(await _written_archive_error_fields(store, receipt))
                    return JSONResponse(payload, status_code=409)
                return {
                    "ok": True,
                    "status": "already_written",
                    "archive_status": "written",
                    "archive_public_pending": public_pending,
                }
            if receipt.get("status") == "skipped":
                return _error("numeric_archive_already_skipped", 409)
            expected_request_id = str(receipt.get("archive_request_id") or "")
            if expected_request_id and archive_request_id != expected_request_id:
                return _error("numeric_archive_request_mismatch", 409)
            runtime = await _runtime_for_story(config_manager, receipt["story_id"])
            async with _memory_operation_lock(config_manager, receipt["story_id"]):
                # Character lifecycle locks fix memory-directory names; story locks prevent orphan cold archives reappearing after deletion.
                async with character_config_mutation_lock, runtime.story_session_guard():
                    if await asyncio.to_thread(store.pending_forget, receipt["story_id"], receipt.get("character_id", "")):
                        return _error("numeric_theater_memory_forget_pending", 409)
                    # A skip or forget may have changed the receipt while we waited for the locks.
                    # Writing the stale snapshot back would revive a discarded archive request.
                    receipt = await _validated_receipt(store, payload)
                    if receipt.get("status") == "skipped":
                        return _error("numeric_archive_already_skipped", 409)
                    if receipt.get("status") == "written":
                        return _error(
                            "numeric_archive_state_changed", 409,
                            **(await _written_archive_error_fields(store, receipt)),
                        )
                    expected_request_id = str(receipt.get("archive_request_id") or "")
                    if expected_request_id and archive_request_id != expected_request_id:
                        return _error("numeric_archive_request_mismatch", 409)
                    compatible = True
                    try:
                        stored = await runtime.restore_session(receipt["session_id"])
                    except NumericV2RuntimeError as exc:
                        if str(exc) not in {"story_package_revision_mismatch", "story_package_hash_mismatch"}:
                            raise
                        stored = await runtime.restore_session_for_lifecycle(receipt["session_id"])
                        compatible = False
                    if stored is None:
                        return _error("numeric_session_not_found", 404)
                    try:
                        current_binding = _ensure_current_catgirl(stored.session, config_manager)
                    except ValueError as exc:
                        # A character conflict is not a memory service failure: no request has been
                        # sent yet, so answer 409 like the other routes and let the client re-read.
                        return _cast_binding_error(exc)
                    if receipt.get("character_id") != current_binding.get("character_id"):
                        return _error("numeric_end_receipt_character_mismatch", 409)
                    # Remember how this request was admitted: a cast Session loses that admission
                    # when the switch goes off, while the current character's own Session does not.
                    cast_admitted = _admitted_through_casting(config_manager, current_binding)
                    admitted_catgirl_name = str(current_binding.get("catgirl_name") or "")
                    if stored.session.status != "ended" or stored.session.revision != receipt["revision"]:
                        return _error("numeric_archive_session_not_ended", 409)
                    public = (await _numeric_payload(
                        runtime,
                        stored,
                        display_binding=current_binding,
                        story_projection_compatible=compatible,
                    ))
                    title = str(runtime.engine.story["meta"]["title"])
                    messages = build_numeric_v2_memory_messages(
                        title=title,
                        session=stored.session,
                        ending=(public["scene"] or {}).get("ending"),
                        archive_from_revision=int(receipt.get("archive_from_revision") or 1),
                        archive_through_revision=int(
                            receipt.get("archive_through_revision") or stored.session.revision
                        ),
                        include_opening=bool(receipt.get("include_opening", True)),
                    )
                    if not messages:
                        # Old pending receipts may predate the forget watermark fix.
                        # Empty ranges must never reintroduce the previous performance.
                        await store.aupdate(receipt, status="skipped")
                        return {"ok": True, "status": "skipped"}
                    from config import MEMORY_SERVER_PORT
                    from utils.internal_http_client import get_internal_http_client

                    # Read under this story's memory lock, which forget holds until
                    # it has persisted the marker: only requests issued after a
                    # completed forget carry its marker, so the memory service can
                    # drop earlier writes of the story that land late.
                    forget_marker = await asyncio.to_thread(
                        store.forget_marker,
                        receipt["story_id"],
                        str(receipt.get("character_id") or ""),
                    )
                    await _assert_numeric_writable(config_manager, "archives")
                    archive_attempt = _receipt_archive_attempt(receipt) + 1
                    receipt = await store.aupdate(
                        receipt,
                        status="writing",
                        archive_request_id=archive_request_id,
                        archive_attempt=archive_attempt,
                    )
                    # Persist complete cold archives without hidden state before memory services migrate legacy full text;
                    # public enactments retain recoverable copies when old time indexes fold away.
                    await store.astage_public_archive(
                        receipt=receipt,
                        title=title,
                        session=stored.session,
                        ending=(public["scene"] or {}).get("ending"),
                    )
                # The durable "writing" receipt and staged archive make this request
                # retryable, so the memory round trip runs without the global
                # character lock (it may wait behind /settle compression).
                # A replaced receipt's timed-out write covers a prefix of this range;
                # take it back first so the wider summary is not stored twice. This
                # retraction runs without the character lock, so a rename can land while it
                # is in flight: retract again under the name the character has now rather
                # than treat a zero-delete against the old name as already handled. Queued
                # retractions are addressed by name too and drain under the same name.
                retraction_binding = current_binding
                for _ in range(3):
                    # The drain hands back the name its character answers to right now, so the
                    # carried attempts below are not sent to a name a rename already left. A cast
                    # Session is re-authorized before every round trip: the switch may go off
                    # mid-wait.
                    _require_casting_still_on(config_manager, cast_admitted)
                    drained = await _drain_queued_retractions(
                        config_manager,
                        store,
                        retraction_binding,
                        cast_authorized=cast_admitted,
                        admission_name=admitted_catgirl_name,
                        guard=lambda: _require_casting_still_on(config_manager, cast_admitted),
                    )
                    if drained is None:
                        reset_done = await _reset_writing_archive_receipt(
                            config_manager, store, receipt
                        )
                        receipt = None
                        if not reset_done:
                            return _error("numeric_archive_memory_failed", 502)
                        return _error("catgirl_changed_requires_new_session", 409)
                    retraction_binding = drained
                    _require_casting_still_on(config_manager, cast_admitted)
                    carried = await _retract_carried_episodes(
                        config_manager,
                        retraction_binding,
                        receipt,
                        cast_authorized=cast_admitted,
                        admission_name=admitted_catgirl_name,
                        guard=lambda: _require_casting_still_on(config_manager, cast_admitted),
                    )
                    if carried is False:
                        await _reset_writing_archive_receipt(config_manager, store, receipt)
                        receipt = None
                        return _error("numeric_archive_memory_failed", 502)
                    if carried is None:
                        # The character answers to no name now: its old name may already belong to
                        # someone else, so the remaining attempts and the write stay unsent. Keep
                        # the receipt retryable; if it cannot be returned to pending, report that
                        # instead of a retryable conflict.
                        reset_done = await _reset_writing_archive_receipt(
                            config_manager, store, receipt
                        )
                        receipt = None
                        if not reset_done:
                            return _error("numeric_archive_memory_failed", 502)
                        return _error("catgirl_changed_requires_new_session", 409)
                    retraction_binding = carried
                    renamed = _resolved_retraction_binding(config_manager, receipt)
                    if renamed is None:
                        # The character answers to no name now (removed, or the switch turned off
                        # after a rename): its old name may already belong to someone else, so the
                        # summary must not be written under it. Keep the receipt retryable; if it
                        # cannot be returned to pending, report that instead of a retryable
                        # conflict.
                        reset_done = await _reset_writing_archive_receipt(
                            config_manager, store, receipt
                        )
                        receipt = None
                        if not reset_done:
                            return _error("numeric_archive_memory_failed", 502)
                        return _error("catgirl_changed_requires_new_session", 409)
                    if renamed["catgirl_name"] == retraction_binding["catgirl_name"]:
                        break
                    retraction_binding = renamed
                else:
                    # The name kept changing under the retraction; resetting the receipt makes
                    # the retry start over instead of overwriting a summary it could not take back.
                    await _reset_writing_archive_receipt(config_manager, store, receipt)
                    receipt = None
                    return _error("numeric_archive_memory_failed", 502)
                # Write under the name the character answers to now: a rename detected while the
                # carried attempts were retracted would otherwise store the summary in the old
                # namespace, which a successor may already have taken over. A cast Session may
                # not complete its write after the casting switch went off either.
                _require_casting_still_on(config_manager, cast_admitted)
                memory_url = (
                    f"http://127.0.0.1:{MEMORY_SERVER_PORT}/cache/"
                    f"{quote(retraction_binding['catgirl_name'], safe='')}"
                )
                response = await get_internal_http_client().post(
                    memory_url,
                    # Memory services share the same stable key for unknown responses/cross-process retries; theater-only deduplication is insufficient.
                    json={
                        "input_history": json.dumps(messages, ensure_ascii=False),
                        "idempotency_key": archive_request_id,
                        # A skip retracts every attempt up to the recorded number; an
                        # attempt that times out and lands later is then dropped.
                        "theater_archive_attempt": archive_attempt,
                        # A forget completed later issues a new marker, so this
                        # write is dropped even when it lands after that forget.
                        "theater_forget_marker": forget_marker or None,
                        # The name below is only a route; the receiver verifies it
                        # still belongs to this id before writing into its memory.
                        **_theater_character_identity_fields(
                            retraction_binding,
                            cast_authorized=_retraction_cast_authorized(
                                config_manager,
                                retraction_binding,
                                cast_admitted,
                                admission_name=admitted_catgirl_name,
                            ),
                        ),
                    },
                    timeout=8.0,
                )
                data = response.json() if response.content else {}
                if not isinstance(data, dict):
                    data = {}
                memory_written = response.is_success and data.get("status") not in {"error", "retracted"}
                identity_mismatch = _theater_identity_mismatch_refusal(response, data)
                async with character_config_mutation_lock, runtime.story_session_guard():
                    # Character rename/delete may have run meanwhile: rename rewrites
                    # the receipt's display name, delete removes the receipt. Commit
                    # only from the re-read receipt that still belongs to this request.
                    current = await store.aload(str(receipt.get("receipt_id") or ""))
                    if (
                        current is None
                        or current.get("status") != "writing"
                        or current.get("archive_request_id") != archive_request_id
                    ):
                        receipt = None
                        return _error("numeric_archive_state_changed", 409)
                    receipt = current
                    if identity_mismatch:
                        # The memory service refused before writing because the bound name no
                        # longer belongs to the authorized character id. Return the retryable
                        # role conflict the client contract expects; if the receipt cannot be
                        # reset to pending, answer with the storage failure instead.
                        try:
                            receipt = await store.aupdate(current, status="pending")
                        except (NumericV2ArchiveError, NumericV2StoreError):
                            return _error("numeric_archive_memory_failed", 502)
                        return _error("catgirl_changed_requires_new_session", 409)
                    if not memory_written:
                        receipt = await store.aupdate(current, status="pending")
                        return _error("numeric_archive_memory_failed", 502)
                    # The switch was checked right before this request was sent, and switching it
                    # off only stops *further* requests: a write the memory service has already
                    # confirmed is settled here. Reporting it as a refusal would leave the summary
                    # in memory while the receipt goes back to pending, and with the switch off a
                    # cast character's skip cannot retract it.
                    # Persist the written receipt before publishing and deleting the staged copy:
                    # if this update fails, the staged archive still exists so choosing "skip"
                    # retracts the summary; the cold archive commit remains retryable from the
                    # written-receipt branch on the next archive request.
                    receipt = await store.aupdate(
                        current,
                        status="written",
                        archive_request_id=archive_request_id,
                    )
                    # A confirmed hot-memory write does not depend on the switch staying on,
                    # but publishing the cold archive is a new disclosure of that character's
                    # performance. Apply the same admission rule as the written-receipt retry
                    # branch: re-check under the locks and keep the written receipt plus staged
                    # copy for when casting is re-enabled or the character is current again.
                    try:
                        _current_catgirl_binding(
                            config_manager,
                            str(receipt.get("character_id") or "") or None,
                        )
                    except ValueError as exc:
                        if str(exc) != "catgirl_changed_requires_new_session":
                            raise
                        return _error(
                            "catgirl_changed_requires_new_session",
                            409,
                            **(await _written_archive_error_fields(store, receipt)),
                        )
                    try:
                        commit_result = await store.acommit_staged_public_archive(receipt)
                    except MaintenanceModeError as exc:
                        logger.warning(
                            "Numeric v2 cold archive publish blocked by maintenance mode: %s",
                            receipt.get("receipt_id"),
                            exc_info=True,
                        )
                        payload = maintenance_error_payload(exc)
                        payload.update(await _written_archive_error_fields(store, receipt))
                        return JSONResponse(payload, status_code=409)
                    except (NumericV2ArchiveError, NumericV2StoreError, OSError):
                        # The memory write is already durable and the receipt says written. Report
                        # that explicitly so the page can continue with a cold-archive publish
                        # instead of offering save/skip against a receipt that is no longer pending.
                        logger.warning(
                            "Numeric v2 cold archive publish failed after the memory write: %s",
                            receipt.get("receipt_id"),
                            exc_info=True,
                        )
                        return _error(
                            "numeric_archive_memory_failed",
                            502,
                            **(await _written_archive_error_fields(store, receipt)),
                        )
                    return {
                        "ok": True,
                        "status": "written",
                        "count": data.get("count"),
                        "archive_status": "written",
                        "archive_public_pending": getattr(commit_result, "status", "complete") in {
                            "pending",
                            "not_pointed",
                        },
                    }
        except NumericV2ArchiveError as exc:
            if store is not None and receipt is not None:
                current = await _reload_archive_receipt(store, receipt)
                if current is None:
                    return _error("numeric_end_receipt_not_found", 409)
                if current.get("status") == "written":
                    logger.warning(
                        "Numeric v2 archive retry failed after the memory write: %s",
                        current.get("receipt_id"),
                        exc_info=True,
                    )
                    return _error(
                        "numeric_archive_memory_failed",
                        502,
                        **(await _written_archive_error_fields(store, current)),
                    )
            return _domain_value_error(exc, 409)
        except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
            return _package_error(exc)
        except MaintenanceModeError as exc:
            if store is not None and receipt is not None:
                current = await _reload_archive_receipt(store, receipt)
                if current is None:
                    return _error("numeric_end_receipt_not_found", 409)
                if current.get("status") == "written":
                    payload = maintenance_error_payload(exc)
                    payload.update(await _written_archive_error_fields(store, current))
                    return JSONResponse(payload, status_code=409)
            raise
        except _CastingRevokedError:
            # Casting was switched off mid-flight. Nothing is committed locally, and the receipt
            # stays retryable with the same archive_request_id. A receipt that could not be
            # returned to pending still says "writing", so report the storage failure instead of
            # a retryable conflict.
            if store is not None and receipt is not None:
                receipt = await _reload_archive_receipt(store, receipt)
                if receipt is None:
                    return _error("numeric_end_receipt_not_found", 409)
            if store is not None and receipt is not None and receipt.get("status") == "writing":
                if not await _reset_writing_archive_receipt(config_manager, store, receipt):
                    return _error("numeric_archive_memory_failed", 502)
            if store is not None and receipt is not None and receipt.get("status") == "written":
                return _error(
                    "catgirl_changed_requires_new_session",
                    409,
                    **(await _written_archive_error_fields(store, receipt)),
                )
            return _error("catgirl_changed_requires_new_session", 409)
        except Exception:
            if store is not None and receipt is not None:
                receipt = await _reload_archive_receipt(store, receipt)
                if receipt is None:
                    return _error("numeric_end_receipt_not_found", 409)
            if store is not None and receipt is not None and receipt.get("status") == "writing":
                await _reset_writing_archive_receipt(config_manager, store, receipt)
                return _error("numeric_archive_memory_failed", 502)
            if store is not None and receipt is not None and receipt.get("status") == "written":
                logger.warning(
                    "Unexpected numeric v2 archive failure after the memory write: %s",
                    receipt.get("receipt_id"),
                    exc_info=True,
                )
                return _error(
                    "numeric_archive_memory_failed",
                    502,
                    **(await _written_archive_error_fields(store, receipt)),
                )
            return _error("numeric_archive_memory_failed", 502)


async def _reset_writing_archive_receipt(
    config_manager: Any,
    store: NumericV2ArchiveStore,
    receipt: Mapping[str, Any],
) -> bool:
    """Return a failed archive to pending from a fresh read under the lifecycle locks.

    Returns False when the storage rejects or fails the rewrite and the receipt may still say
    "writing". A maintenance-mode write fence is not caught here: it keeps propagating so the
    app answers with its maintenance response, exactly like every other archive write.
    """

    try:
        async with character_config_mutation_lock, numeric_v2_story_session_guard(
            _numeric_root(config_manager),
            str(receipt.get("story_id") or ""),
        ):
            current = await store.aload(str(receipt.get("receipt_id") or ""))
            if current is not None and current.get("status") == "writing":
                await store.aupdate(current, status="pending")
    except (NumericV2ArchiveError, NumericV2StoreError):
        return False
    return True


@router.post("/session/archive/skip")
async def skip_numeric_session_archive(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    lock = _request_lock(
        _archive_request_locks,
        _end_receipt_id(payload),
    )
    async with lock:
        try:
            config_manager = get_config_manager()
            story_id = str(payload.get("story_id") or "").strip()
            NumericV2PackageRegistry(
                _numeric_root(config_manager) / "numeric_v2" / "packages"
            ).package_path(story_id)
            store = _archive_store(config_manager)

            async def current_receipt() -> tuple[dict[str, Any] | None, JSONResponse | None, dict[str, str]]:
                receipt = await _validated_receipt(store, payload)
                # The receipt belongs to the character its Session was bound to, which may be a cast one.
                try:
                    binding = _current_catgirl_binding(
                        config_manager,
                        str(receipt.get("character_id") or "") or None,
                    )
                except ValueError:
                    # A character that is no longer current or castable keeps the mismatch answer.
                    binding = _current_catgirl_binding(config_manager)
                if receipt.get("character_id") != binding["character_id"]:
                    return None, _error("numeric_end_receipt_character_mismatch", 409), binding
                if receipt.get("status") == "written":
                    return None, _error("numeric_archive_already_written", 409), binding
                return receipt, None, binding

            async def receipt_for_finish() -> tuple[dict[str, Any] | None, JSONResponse | None, dict[str, str] | None]:
                # The retraction already settled the memory side. Finish by character id, not
                # by "is this still current or castable": a current character switched to
                # another one with casting off during the round trip must still be skippable.
                receipt = await _validated_receipt(store, payload)
                binding = _resolved_retraction_binding(config_manager, receipt)
                if binding is None:
                    return None, _error("numeric_end_receipt_character_mismatch", 409), None
                if receipt.get("status") == "written":
                    return None, _error("numeric_archive_already_written", 409), binding
                return receipt, None, binding

            # Lock order: memory operation lock -> character lock -> story guard.
            async with _memory_operation_lock(config_manager, story_id):
                # Skipping archival shares character/story deletion lock order, preventing orphan receipts after deletion.
                async with character_config_mutation_lock, numeric_v2_story_session_guard(
                    _numeric_root(config_manager),
                    story_id,
                ):
                    receipt, rejected, binding = await current_receipt()
                    if rejected is not None:
                        return rejected
                    # Only a Session admitted through casting is revoked by the switch going off;
                    # the current character's own Session keeps its skip/archive rights.
                    cast_admitted = _admitted_through_casting(config_manager, binding)
                    admitted_catgirl_name = str(binding.get("catgirl_name") or "")
                    # A staged copy means an earlier archive attempt already sent (or
                    # was about to send) the summary, and the memory service may have
                    # committed it even though this server timed out. A pending story
                    # forget removes all of the story's memory anyway.
                    forget_pending = await asyncio.to_thread(
                        store.pending_forget,
                        receipt["story_id"],
                        receipt.get("character_id", ""),
                    )
                    retract = not forget_pending and await asyncio.to_thread(
                        store.has_staged_public_archive,
                        str(receipt.get("receipt_id") or ""),
                    )
                    # Receipts replaced by a later end (resume, play, end again)
                    # hand over their possibly committed attempts; skip owns them now.
                    carried = (
                        []
                        if forget_pending
                        else NumericV2ArchiveStore.pending_retractions(receipt)
                    )
                retraction_dispatched = bool(retract or carried)
                if not retraction_dispatched:
                    _require_casting_still_on(config_manager, cast_admitted)
                    # Queue cleanup is independent from this receipt: even a confirmed queued
                    # retraction belongs to another (deleted) story/session and must not relax
                    # the final current_receipt() admission check for this skip.
                    if await _drain_queued_retractions(
                        config_manager,
                        store,
                        binding,
                        cast_authorized=cast_admitted,
                        admission_name=admitted_catgirl_name,
                        guard=lambda: _require_casting_still_on(config_manager, cast_admitted),
                    ) is None:
                        return _error("numeric_end_receipt_character_mismatch", 409)
                else:
                    await _assert_numeric_writable(config_manager, "memory")
                    # The memory service is addressed by character name and this round trip stays
                    # out of the character lock, so a rename can land between resolving the name
                    # and the retraction. Retract again under the name the character has now rather
                    # than report a refused summary as skipped while it is still recallable under
                    # the new name; the retraction is fenced by request id and attempt, so
                    # repeating it is idempotent.
                    retraction_binding = binding
                    for _ in range(3):
                        # Queued retractions left by deleted receipts are addressed by name as well,
                        # so they drain under the same name and are retried after a rename; the name
                        # the queue settled on is the one the receipt's own attempts must use.
                        # Re-authorize before each round trip: switching casting off revokes a cast
                        # Session's admission, and the final conflict cannot undo a sent retraction.
                        _require_casting_still_on(config_manager, cast_admitted)
                        drained = await _drain_queued_retractions(
                            config_manager,
                            store,
                            retraction_binding,
                            cast_authorized=cast_admitted,
                            admission_name=admitted_catgirl_name,
                            guard=lambda: _require_casting_still_on(config_manager, cast_admitted),
                        )
                        if drained is None:
                            # The character answers to no name now: neither the queue nor the
                            # receipt's attempts may be addressed under the old one.
                            return _error("numeric_end_receipt_character_mismatch", 409)
                        retraction_binding = drained
                        _require_casting_still_on(config_manager, cast_admitted)
                        carried = await _retract_carried_episodes(
                            config_manager,
                            retraction_binding,
                            receipt,
                            cast_authorized=cast_admitted,
                            admission_name=admitted_catgirl_name,
                            guard=lambda: _require_casting_still_on(config_manager, cast_admitted),
                        )
                        if carried is False:
                            # Nothing changed locally: the receipt keeps its status and
                            # staged copy, so retrying skip (or choosing to remember) is safe.
                            return _error("numeric_archive_memory_failed", 502)
                        if carried is None:
                            # The character answers to no name now: neither this receipt nor the
                            # remaining attempts may be addressed under a name that may belong to
                            # someone else; the receipt stays pending for a retry.
                            return _error("numeric_end_receipt_character_mismatch", 409)
                        retraction_binding = carried
                        _require_casting_still_on(config_manager, cast_admitted)
                        if retract:
                            # Resolve the name again right before the staged archive's own
                            # retraction: the carried attempts above may have waited while the
                            # character was renamed.
                            refreshed = _refreshed_retraction_binding(config_manager, retraction_binding)
                            if refreshed is None:
                                # Same reason as above: do not address memory under a name that
                                # may already belong to someone else; the receipt stays pending.
                                return _error("numeric_end_receipt_character_mismatch", 409)
                            retraction_binding = refreshed
                            outcome = await _retract_archived_episode(
                                retraction_binding,
                                receipt,
                                cast_authorized=_retraction_cast_authorized(
                                    config_manager,
                                    retraction_binding,
                                    cast_admitted,
                                    admission_name=admitted_catgirl_name,
                                ),
                            )
                            if outcome == "failed":
                                return _error("numeric_archive_memory_failed", 502)
                            if outcome == "identity_mismatch":
                                renamed_after_conflict = _resolved_retraction_binding(
                                    config_manager, receipt
                                )
                                if renamed_after_conflict is None:
                                    return _error("numeric_end_receipt_character_mismatch", 409)
                                if (
                                    renamed_after_conflict["catgirl_name"]
                                    == retraction_binding["catgirl_name"]
                                ):
                                    return _error("numeric_archive_memory_failed", 502)
                        renamed = _resolved_retraction_binding(config_manager, receipt)
                        if renamed is None:
                            # The character answers to no name now, so neither the receipt nor
                            # the retraction can be finished under a name that may be someone
                            # else's: keep the receipt pending and report the conflict.
                            return _error("numeric_end_receipt_character_mismatch", 409)
                        if renamed["catgirl_name"] == retraction_binding["catgirl_name"]:
                            break
                        retraction_binding = renamed
                    else:
                        # The name kept changing under the retraction; the receipt stays pending so
                        # a retry can take it back once the character settles.
                        return _error("numeric_archive_memory_failed", 502)
                async with character_config_mutation_lock, numeric_v2_story_session_guard(
                    _numeric_root(config_manager),
                    story_id,
                ):
                    _require_casting_still_on(config_manager, cast_admitted)
                    if retraction_dispatched:
                        receipt, rejected, _binding = await receipt_for_finish()
                    else:
                        # No remote retraction was issued, so this is still an ordinary skip:
                        # re-check that the receipt's character is current or castable now.
                        receipt, rejected, _binding = await current_receipt()
                    if rejected is not None:
                        return rejected
                    await _assert_numeric_writable(config_manager, "end_receipts")
                    await store.adiscard_staged_public_archive(
                        str(receipt.get("receipt_id") or "")
                    )
                    await store.aupdate(receipt, status="skipped")
                    return {"ok": True, "status": "skipped"}
        except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
            return _package_error(exc)
        except NumericV2ArchiveError as exc:
            return _domain_value_error(exc, 409)
        except _CastingRevokedError:
            # The receipt keeps its status and staged copy, so the skip stays retryable and the
            # summary can still be taken back once casting is on again.
            return _error("numeric_end_receipt_character_mismatch", 409)
        except ValueError:
            # A transient character roster/card read failure is retryable storage trouble, not
            # a role conflict telling the player to start a new Session.
            return _error("numeric_archive_memory_failed", 502)


def _receipt_archive_attempt(receipt: Mapping[str, Any]) -> int:
    """Return the number of memory requests already issued for this receipt."""

    value = receipt.get("archive_attempt")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return 0


def _theater_character_identity_fields(
    binding: Mapping[str, Any],
    *,
    cast_authorized: bool,
) -> dict[str, str]:
    """Carry the character id for cast admissions, renamed rebinding and a switch mid-request.

    The current character's own archive, skip and forget paths already existed before
    casting; an unchanged current-character request must not gain a new
    authoritative-roster read as a completion condition. Cast targets keep the
    receiver-side ownership check, and so does a current-character request that was
    re-resolved under a new name after admission, or whose round trip outlived a switch
    of the current character: that name can be handed to a successor, or now belong to
    the new current character, before the receiver admits the by-name request.
    """

    if not cast_authorized:
        return {}
    character_id = str(binding.get("character_id") or "").strip()
    return {"theater_character_id": character_id} if character_id else {}


def _theater_identity_mismatch_refusal(response: Any, data: Mapping[str, Any]) -> bool:
    """Recognize the memory service's 409 refusal when a name changed owners mid-request."""

    return getattr(response, "status_code", None) == 409 and (
        data.get("error_code") == "theater_character_identity_mismatch"
        or data.get("detail") == "theater_character_identity_mismatch"
        or data.get("message") == "theater_character_identity_mismatch"
    )


async def _retract_archived_episode(
    binding: Mapping[str, str],
    receipt: Mapping[str, Any],
    *,
    cast_authorized: bool,
) -> Literal["ok", "identity_mismatch", "failed"]:
    """Ask the memory service to drop the capsule this receipt's archive may have written.

    Returns ``"identity_mismatch"`` separately from a generic failure: the receiver refused
    the name because it no longer belongs to the carried character id, so callers may follow
    a rename they can still resolve and authorize instead of reporting a service failure.
    """

    from config import MEMORY_SERVER_PORT
    from utils.internal_http_client import get_internal_http_client

    try:
        response = await get_internal_http_client().post(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/memory/"
            f"{quote(str(binding.get('catgirl_name') or ''), safe='')}/theater/retract",
            json={
                "story_id": str(receipt.get("story_id") or ""),
                "session_id": str(receipt.get("session_id") or ""),
                # The through-revision the archive request wrote into the capsule metadata.
                "archive_through_revision": int(
                    receipt.get("archive_through_revision") or receipt.get("revision") or 0
                ),
                # Fence late writes of every attempt issued so far; a later explicit
                # archive of this receipt uses a higher attempt number and still lands.
                "archive_request_id": str(receipt.get("archive_request_id") or ""),
                "archive_attempt": _receipt_archive_attempt(receipt),
                **_theater_character_identity_fields(binding, cast_authorized=cast_authorized),
            },
            timeout=8.0,
        )
        data = response.json() if response.content else {}
    except Exception:
        return "failed"
    if not isinstance(data, dict):
        data = {}
    if response.is_success and data.get("ok") is True:
        return "ok"
    if _theater_identity_mismatch_refusal(response, data):
        return "identity_mismatch"
    return "failed"


async def _retract_carried_episodes(
    config_manager: Any,
    binding: Mapping[str, str],
    receipt: Mapping[str, Any],
    *,
    cast_authorized: bool,
    admission_name: str | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, str] | Literal[False] | None:
    """Retract every attempt a replaced end receipt handed over to this one.

    The memory service keys the tombstone on request id and attempt and removes
    the capsule by through-revision, so repeating this after a partial failure
    is idempotent. ``guard`` re-authorizes a cast Session between attempts, so a
    switch turned off mid-wait stops the remaining requests instead of only
    failing the response afterwards. The character is resolved by id again
    right before every attempt: a rename that lands while an earlier attempt
    waits must not send the next one under the old name.

    After every successful attempt the character is resolved by id again too.
    The memory service is keyed by name, so a capsule renamed away from the
    name this request used can answer with a zero-delete success while the
    capsule itself still exists in the new namespace; retry the same attempt
    (bounded) under the new name before moving on to the next attempt. An
    identity-mismatch refusal follows the same rename check: a name already
    owned by a successor retries under the name the character resolves to now.

    Returns the binding the last attempt used, ``False`` when the memory
    service refused an attempt, or ``None`` once the character no longer
    resolves (or keeps being renamed past the retry bound): its old name may
    belong to someone else, so nothing further may be addressed with it.
    """

    settled: Mapping[str, str] = binding
    for entry in NumericV2ArchiveStore.pending_retractions(receipt):
        payload = {
            "story_id": receipt.get("story_id"),
            "session_id": receipt.get("session_id"),
            **entry,
        }
        for _ in range(3):
            if guard is not None:
                guard()
            refreshed = _refreshed_retraction_binding(config_manager, settled)
            if refreshed is None:
                return None
            settled = refreshed
            outcome = await _retract_archived_episode(
                settled,
                payload,
                cast_authorized=_retraction_cast_authorized(
                    config_manager, settled, cast_authorized, admission_name=admission_name
                ),
            )
            if outcome == "failed":
                return False
            renamed = None
            if str(settled.get("character_id") or ""):
                renamed = _resolved_retraction_binding(
                    config_manager, {"character_id": settled["character_id"]}
                )
                if renamed is None:
                    return None
            if outcome == "identity_mismatch":
                if renamed is None or renamed["catgirl_name"] == settled["catgirl_name"]:
                    return False
                settled = {**settled, "catgirl_name": renamed["catgirl_name"]}
                continue
            if renamed is None or renamed["catgirl_name"] == settled["catgirl_name"]:
                break
            settled = {**settled, "catgirl_name": renamed["catgirl_name"]}
        else:
            logger.warning(
                "Numeric v2 stops retracting carried attempts while the character keeps being renamed: %s",
                entry.get("archive_request_id"),
            )
            return None
    return dict(settled)


async def _drain_queued_retractions(
    config_manager: Any,
    store: NumericV2ArchiveStore,
    binding: Mapping[str, str],
    *,
    cast_authorized: bool,
    admission_name: str | None = None,
    guard: Callable[[], None] | None = None,
) -> dict[str, str] | None:
    """Retract memory writes of end receipts that were deleted without a successor.

    Restart replacement and startup cleanup queue them (``retract_intents``)
    instead of calling the memory service, which may be down then. Every
    archive, skip and forget of the character drains its queue here. Best
    effort: a queued retraction the memory service refuses or times out stays
    queued for the next such request and does not block the unrelated request
    that found it. Returning ``None`` is different and does block the caller:
    the character no longer resolves (or keeps being renamed past the retry
    bound), so neither the queue nor the caller may keep addressing memory
    under a stale name.

    Returns the character's binding as resolved right here, so the caller's own
    by-name retraction follows a rename this drain discovered, or ``None`` once
    the character no longer resolves: its old name may belong to someone else,
    so neither the rest of the queue nor the caller may keep addressing it. The
    binding is resolved by character id again after the queue read (also when
    the queue is empty or unreadable) and before every queued request, so a
    rename that landed while waiting never reaches memory under the old name.
    ``guard`` re-authorizes a cast Session before every queued request,
    including the retry after a rename, so an intent whose authorization was
    revoked mid-wait is left queued instead of being sent.
    """

    try:
        intents = await asyncio.to_thread(
            store.pending_retract_intents,
            character_id=str(binding.get("character_id") or ""),
            legacy_catgirl_name=str(binding.get("catgirl_name") or ""),
        )
        if intents:
            await _assert_numeric_writable(config_manager, "memory")
    except (NumericV2ArchiveError, MaintenanceModeError, OSError):
        logger.warning("Numeric v2 cannot read queued memory retractions", exc_info=True)
        return _refreshed_retraction_binding(config_manager, binding)
    # Reading the queue is a round trip outside the character lock, and the caller's binding
    # may be older still: resolve the character's current name by id before anything is sent,
    # and never hand the stale binding back as if it had been re-verified.
    settled = _refreshed_retraction_binding(config_manager, binding)
    if settled is None:
        logger.warning("Numeric v2 keeps queued retractions while their character has no name")
        return None
    if not intents:
        return settled
    for intent in intents:
        for _ in range(3):
            if guard is not None:
                guard()
            # A rename that landed while the queue was read, or while an earlier intent was
            # being retried, must not reach memory under the old name: resolve again per request.
            refreshed = _refreshed_retraction_binding(config_manager, settled)
            if refreshed is None:
                logger.warning(
                    "Numeric v2 keeps a queued retraction while its character has no name: %s",
                    intent.get("archive_request_id"),
                )
                return None
            settled = refreshed
            outcome = await _retract_archived_episode(
                settled,
                intent,
                cast_authorized=_retraction_cast_authorized(
                    config_manager, settled, cast_authorized, admission_name=admission_name
                ),
            )
            if outcome == "failed":
                logger.warning(
                    "Numeric v2 queued memory retraction failed; kept for retry: %s",
                    intent.get("archive_request_id"),
                )
                break
            # The memory service is keyed by name, so a summary renamed away from this name can
            # answer a fresh retraction with a zero-delete success. Ask where the character is now
            # before the intent is marked done: retract again under the new name, and leave the
            # whole queue alone while the character resolves to no name at all. The answer is
            # re-checked after *every* request, including a retried one and an identity-mismatch
            # refusal from a name already handed to a successor, so an intent is never completed
            # under a name the character has already left again.
            renamed = None
            if str(settled.get("character_id") or ""):
                renamed = _resolved_retraction_binding(
                    config_manager, {"character_id": settled["character_id"]}
                )
                if renamed is None:
                    logger.warning(
                        "Numeric v2 keeps a queued retraction while its character has no name: %s",
                        intent.get("archive_request_id"),
                    )
                    return None
            if renamed is not None and renamed["catgirl_name"] != settled["catgirl_name"]:
                settled = {**settled, "catgirl_name": renamed["catgirl_name"]}
                continue
            if outcome == "identity_mismatch":
                logger.warning(
                    "Numeric v2 queued memory retraction hit an unresolved identity conflict; "
                    "kept for retry: %s",
                    intent.get("archive_request_id"),
                )
                break
            try:
                await store.mutate(store.complete_retract_intent, intent)
            except (
                NumericV2ArchiveError,
                MaintenanceModeError,
                OSError,
                NumericV2StoreRevisionConflictError,
            ):
                # Retracting again later is idempotent.
                logger.warning("Numeric v2 cannot drop a completed retraction", exc_info=True)
            break
        else:
            # The name changed again after every retry. Leave the intent queued and stop the queue
            # rather than confirming a retraction under a name that is already stale.
            logger.warning(
                "Numeric v2 keeps a queued retraction while its character keeps being renamed: %s",
                intent.get("archive_request_id"),
            )
            return None
    # The last attempt may have waited (and failed, or been completed against local storage)
    # after its pre-request resolution: hand back the name the character answers to now, without
    # turning a queued failure into a caller failure.
    return _refreshed_retraction_binding(config_manager, settled)


async def _retract_forgotten_attempts(
    config_manager: Any,
    binding: Mapping[str, str],
    obligations: list[Mapping[str, Any]],
    *,
    cast_authorized: bool,
    admission_name: str | None = None,
) -> None:
    """Best-effort retract of the unresolved archive attempts a forget deletes.

    The story forget itself leaves a story-level tombstone on the memory server;
    this per-request fence is a second line of defence. Failures only log: the
    forget still proceeds, and nothing is lost by retrying the forget later.
    Each attempt is sent under the character's name resolved by id right before
    it; once the character resolves to no name the remaining attempts are left
    to the tombstone and the caller's identity check. After a successful
    attempt the character is resolved by id again, and a rename that landed
    while that request waited retries the same attempt (bounded) under the new
    name so a zero-delete success against the old name cannot leave its capsule
    behind when the attempt itself is already done.
    """

    settled: Mapping[str, str] = binding
    for obligation in obligations:
        for _ in range(3):
            refreshed = _refreshed_retraction_binding(config_manager, settled)
            if refreshed is None:
                logger.warning(
                    "Numeric v2 forget stops retracting attempts while its character has no name"
                )
                return
            settled = refreshed
            outcome = await _retract_archived_episode(
                settled,
                obligation,
                cast_authorized=_retraction_cast_authorized(
                    config_manager, settled, cast_authorized, admission_name=admission_name
                ),
            )
            if outcome == "failed":
                logger.warning(
                    "Numeric v2 forget could not retract an in-flight archive attempt: %s",
                    obligation.get("archive_request_id"),
                )
                break
            renamed = None
            if str(settled.get("character_id") or ""):
                renamed = _resolved_retraction_binding(
                    config_manager, {"character_id": settled["character_id"]}
                )
                if renamed is None:
                    logger.warning(
                        "Numeric v2 forget stops retracting attempts while its character has no name"
                    )
                    return
            if outcome == "identity_mismatch":
                if renamed is None or renamed["catgirl_name"] == settled["catgirl_name"]:
                    logger.warning(
                        "Numeric v2 forget leaves an attempt with an unresolved identity conflict "
                        "to the story tombstone: %s",
                        obligation.get("archive_request_id"),
                    )
                    break
                settled = {**settled, "catgirl_name": renamed["catgirl_name"]}
                continue
            if renamed is None or renamed["catgirl_name"] == settled["catgirl_name"]:
                break
            settled = {**settled, "catgirl_name": renamed["catgirl_name"]}
        else:
            logger.warning(
                "Numeric v2 forget leaves an attempt to the story tombstone while its character keeps being renamed: %s",
                obligation.get("archive_request_id"),
            )


@router.get("/memory/archives")
async def list_numeric_memory_archives(story_id: str, character_id: str = ""):
    """List the bound neko's cold-archive summaries for a script."""  # noqa: DOCSTRING_CJK

    config_manager = get_config_manager()
    normalized_story_id = str(story_id or "").strip()
    try:
        await _runtime_for_story(config_manager, normalized_story_id)
        binding = _current_catgirl_binding(config_manager, character_id or None)
        archives = await asyncio.to_thread(
            _archive_store(config_manager).list_public_archives,
            story_id=normalized_story_id,
            character_id=binding["character_id"],
            legacy_catgirl_name=binding["catgirl_name"],
        )
        public_archives = [
            {
                key: value
                for key, value in archive.items()
                if key not in {"path", "modified_ns"}
            }
            for archive in archives
        ]
        return {"ok": True, "archives": public_archives}
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2ArchiveError as exc:
        return _error(str(exc), 500)
    except ValueError as exc:
        return _cast_binding_error(exc)


@router.get("/memory/archive")
async def get_numeric_memory_archive(story_id: str, session_id: str, character_id: str = ""):
    """Read one complete public enactment the bound neko may access."""  # noqa: DOCSTRING_CJK  # noqa: DOCSTRING_CJK

    normalized_story_id = str(story_id or "").strip()
    normalized_session_id = str(session_id or "").strip()
    if not normalized_story_id or not normalized_session_id:
        return _error("story_id_and_session_id_required", 400)
    config_manager = get_config_manager()
    try:
        runtime = await _runtime_for_story(config_manager, normalized_story_id)
        # Serialize reads with character rename/deletion and script deletion, preventing files moving/disappearing immediately after identity checks.
        async with character_config_mutation_lock, runtime.story_session_guard():
            binding = _current_catgirl_binding(config_manager, character_id or None)
            archive = await asyncio.to_thread(
                _archive_store(config_manager).load_public_archive,
                story_id=normalized_story_id,
                session_id=normalized_session_id,
                character_id=binding["character_id"],
                legacy_catgirl_name=binding["catgirl_name"],
            )
        return {"ok": True, "archive": archive}
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2ArchiveError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _cast_binding_error(exc)


@router.post("/memory/archive/pin")
async def pin_numeric_memory_archive(request: Request):
    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    if not story_id or not session_id or not isinstance(payload.get("pinned"), bool):
        return _error("numeric_public_archive_pin_invalid", 400)
    config_manager = get_config_manager()
    try:
        runtime = await _runtime_for_story(config_manager, story_id)
        # Pinning rewrites character-owned cold archives; match archival/forgetting/character-deletion lock order.
        async with character_config_mutation_lock, runtime.story_session_guard():
            await _assert_numeric_writable(config_manager, "public_archives")
            binding = _current_catgirl_binding(config_manager, str(payload.get("character_id") or "") or None)
            archive_store = _archive_store(config_manager)
            result = await archive_store.mutate(
                archive_store.set_public_archive_pinned,
                story_id=story_id,
                session_id=session_id,
                character_id=binding["character_id"],
                legacy_catgirl_name=binding["catgirl_name"],
                pinned=payload["pinned"],
            )
        return {"ok": True, "archive": result}
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except NumericV2ArchiveError as exc:
        return _error(str(exc), 404)
    except ValueError as exc:
        return _cast_binding_error(exc)


@router.post("/memory/forget")
async def forget_numeric_story_memory(request: Request):
    """Explicitly forget the current neko's script without deleting the package or Session."""  # noqa: DOCSTRING_CJK

    payload = await _json_object(request)
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"ok": False, "reason": "csrf_validation_failed"},
    )
    if validation_error is not None:
        return validation_error
    story_id = str(payload.get("story_id") or "").strip()
    expected_character_id = str(payload.get("character_id") or "").strip()
    if not story_id or not expected_character_id:
        return _error("story_id_and_character_id_required", 400)
    config_manager = get_config_manager()
    try:
        # Revalidate IDs using registry path rules only; script-package deletion must still permit residual-memory cleanup.
        NumericV2PackageRegistry(
            _numeric_root(config_manager) / "numeric_v2" / "packages"
        ).package_path(story_id)
        try:
            runtime = await _runtime_for_story(config_manager, story_id)
        except NumericV2PackageNotFoundError:
            runtime = None
        from config import MEMORY_SERVER_PORT
        from utils.internal_http_client import get_internal_http_client

        # Forgetting writes character memory and serializes with renaming; independent story locks do not require package existence.
        # The memory call below is addressed by name, so a rename that lands while it is in flight can
        # hand the old name to another character. A cast target is exactly the case this route newly
        # allows, so it holds the character lock across the whole flow; the current character keeps
        # the released-lock path (the memory service may wait behind its /settle compression).
        # Choosing that path is only a fast read, so the body re-checks it against the binding it will
        # actually send: a request that turns out to target a non-current character must not run unlocked.
        def _still_the_current_character(binding: Mapping[str, str]) -> bool:
            """Answer whether the character still answers to the name this request resolved.

            A rename keeps the character ID, so an ID-only check would let this by-name forget
            delete another character's memory of the story once a successor took the old name.
            """

            try:
                current = numeric_v2_catgirl_binding(config_manager)
            except Exception:
                return False
            return (
                current["character_id"] == binding["character_id"]
                and current["catgirl_name"] == binding["catgirl_name"]
            )

        async def _forget_story_memory(*, character_lock_held: bool):
            # Admission and every local mutation (reading the Session, writing the forget
            # intent, trimming local history) run under the character lock for both paths,
            # in character-lock -> story-lock order. A character deletion therefore either
            # completes first (and this request is refused before minting an intent) or waits
            # and sees the intent in its collected manifest. Only the current-character path
            # releases the character lock before the potentially slow memory-service calls;
            # a cast target keeps it across the remote round trips.
            character_lock = character_config_mutation_lock
            character_lock_active = False
            await character_lock.__aenter__()
            character_lock_active = True
            try:
                async with numeric_v2_story_session_guard(
                    _numeric_root(config_manager),
                    story_id,
                ):
                    try:
                        binding = _current_catgirl_binding(config_manager, expected_character_id)
                    except ValueError as exc:
                        if str(exc) != "catgirl_changed_requires_new_session":
                            raise
                        return _error("catgirl_changed_requires_refresh", 409)
                    if not character_lock_held and not _still_the_current_character(binding):
                        # The current character switched while this request waited for the story lock;
                        # with casting on the by-id check above accepts the new non-current target, so
                        # refuse here and let the client retry through the held-lock path.
                        return _error("catgirl_changed_requires_refresh", 409)
                    # Decide from the binding actually admitted under the lock, not from the lock
                    # choice made before waiting: a request classified as a cast target while A was
                    # current may acquire the lock after B became current and must then follow the
                    # current-character path without a receiver-side roster requirement.
                    cast_admitted = _admitted_through_casting(config_manager, binding)
                    admitted_catgirl_name = str(binding.get("catgirl_name") or "")
                    await _assert_numeric_writable(config_manager, "memory")
                    archive_store = _archive_store(config_manager)
                    archive_scope = {
                        "story_id": story_id,
                        "character_id": binding["character_id"],
                        "legacy_catgirl_name": binding["catgirl_name"],
                    }
                    session_id = await runtime.store.get_story_session_id(story_id, binding["character_id"]) if runtime else ""
                    stored = await runtime.restore_session_for_lifecycle(session_id) if session_id else None
                    if stored is not None:
                        _ensure_current_catgirl(stored.session, config_manager)
                    pending = await archive_store.mutate(
                        archive_store.prepare_forget, **archive_scope,
                        session=stored.session if stored is not None else None,
                    )
                    # Archive writes of this story that timed out may still land; the
                    # memory server's story tombstone drops them, and retracting each
                    # known attempt as well also fences them by request id.
                    in_flight = await asyncio.to_thread(
                        archive_store.forget_retraction_obligations, pending,
                    )
                    if runtime is not None and pending["session_id"]:
                        target = await runtime.restore_session_for_lifecycle(pending["session_id"])
                        if target is not None:
                            _ensure_current_catgirl(target.session, config_manager)
                            # The frozen boundary survives retries; later turns are not forgotten.
                            stored = await runtime.store.forget_history_through_current_revision(
                                target.session.session_id, through_revision=pending["through_revision"],
                            )
                if character_lock_active and not cast_admitted:
                    # The admitted binding is the current character: release the global
                    # character lock before the network round trips so other tabs can switch
                    # or save while the memory service settles.
                    await character_lock.__aexit__(None, None, None)
                    character_lock_active = False
                    character_lock_held = False
                elif character_lock_active:
                    # A non-current cast target keeps the character lock across the request.
                    character_lock_held = True
                # Retractions carry the name the queue settled on: the drain itself may have found the
                # character renamed, and the old name may already belong to a successor.
                retraction_binding = await _drain_queued_retractions(
                    config_manager,
                    archive_store,
                    binding,
                    cast_authorized=cast_admitted,
                    admission_name=admitted_catgirl_name,
                )
                if retraction_binding is None:
                    # No name to address now; the durable intent keeps the forget retryable.
                    return _error("catgirl_changed_requires_refresh", 409)
                # Resolve the character by id before retractions and again before the forget request:
                # a rename keeps the id, so the bound name can move while this unlocked round trip
                # waits and an old name may then belong to a successor. Switching the current
                # character away does not by itself revoke this already admitted request: while the
                # id still resolves to an installed character, address that character's current name;
                # a removed character returns None and leaves the durable intent retryable with 409.
                if not character_lock_held:
                    refreshed = _refreshed_retraction_binding(config_manager, retraction_binding)
                    if refreshed is None:
                        return _error("catgirl_changed_requires_refresh", 409)
                    retraction_binding = refreshed
                    binding = refreshed
                    if _admitted_through_casting(config_manager, binding):
                        # The unlocked path was chosen while this was the current character. If the
                        # user switched characters during the drain/round trip, address the same
                        # character id through the cast roster check instead of a bare by-name write.
                        cast_admitted = True
                await _retract_forgotten_attempts(
                    config_manager,
                    retraction_binding,
                    in_flight,
                    cast_authorized=cast_admitted,
                    admission_name=admitted_catgirl_name,
                )
                # The durable intent above makes every later step retryable. The current
                # character's round trip runs without the global character lock (the memory
                # service may wait behind /settle compression for it); a cast target holds it.
                if not character_lock_held:
                    refreshed = _refreshed_retraction_binding(config_manager, retraction_binding)
                    if refreshed is None:
                        # Re-checked right before the by-name request; the retractions above may
                        # have waited, so the character can have been renamed or removed. A rename
                        # is followed by id; only an unresolvable character blocks the request.
                        return _error("catgirl_changed_requires_refresh", 409)
                    retraction_binding = refreshed
                    binding = refreshed
                    if _admitted_through_casting(config_manager, binding):
                        cast_admitted = True
                response = await get_internal_http_client().post(
                    f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/memory/"
                    f"{quote(retraction_binding['catgirl_name'], safe='')}/theater/forget",
                    json={
                        "story_id": story_id,
                        **_theater_character_identity_fields(
                            retraction_binding,
                            cast_authorized=_retraction_cast_authorized(
                                config_manager,
                                retraction_binding,
                                cast_admitted,
                                admission_name=admitted_catgirl_name,
                            ),
                        ),
                    },
                    timeout=8.0,
                )
                data = response.json() if response.content else {}
                if not isinstance(data, dict):
                    data = {}
                if _theater_identity_mismatch_refusal(response, data):
                    return _error("catgirl_changed_requires_refresh", 409)
                forget_marker = data.get("forget_marker")
                if (
                    not response.is_success
                    or data.get("ok") is not True
                    or not isinstance(forget_marker, str)
                    or not forget_marker.strip()
                ):
                    return _error("numeric_theater_memory_forget_failed", 502)
                async with (nullcontext() if character_lock_held else character_config_mutation_lock), numeric_v2_story_session_guard(
                    _numeric_root(config_manager),
                    story_id,
                ):
                    # Character deletion removes this intent together with the scoped files;
                    # finish only while the exact intent this request prepared is still live.
                    if await asyncio.to_thread(
                        archive_store.pending_forget, story_id, binding["character_id"],
                    ) != pending:
                        return _error("catgirl_changed_requires_refresh", 409)
                    await _assert_numeric_writable(config_manager, "memory")
                    # From now on the memory service stores this story's archives only
                    # when they carry this forget's marker. Persist it before the intent
                    # is completed (archiving stays blocked until then); if this process
                    # dies first, the retried forget issues and adopts a fresh marker.
                    await archive_store.mutate(
                        archive_store.record_forget_marker,
                        story_id,
                        binding["character_id"],
                        forget_marker,
                    )
                    if stored is not None and runtime is not None:
                        # The session may have ended while the lock was released.
                        stored = await runtime.restore_session_for_lifecycle(stored.session.session_id)
                    await archive_store.mutate(archive_store.delete_forget_files, pending)
                    removed_archives = len(pending["archive_files"])
                    removed_receipts = len(pending["receipt_files"])
                    if (stored is not None and stored.session.status == "ended"
                            and stored.session.ended_reason != "cancelled_start"):
                        # Retain one latest do-not-write receipt to prevent the selection page immediately asking again.
                        skipped = await archive_store.acreate_or_get(stored.session)
                        await archive_store.aupdate(skipped, status="skipped")
                    # Removing the intent is the last step; every preceding operation is retryable.
                    await archive_store.mutate(archive_store.complete_forget, story_id, binding["character_id"])
                return {
                    "ok": True,
                    "removed_recent": int(data.get("removed_recent") or 0),
                    "removed_time_index": int(data.get("removed_time_index") or 0),
                    "removed_archives": removed_archives,
                    "removed_receipts": removed_receipts,
                }
            finally:
                if character_lock_active and character_lock is not None:
                    await character_lock.__aexit__(None, None, None)

        async with _memory_operation_lock(config_manager, story_id):
            try:
                # Classify next to the wait it guards: a read taken seconds earlier could describe a
                # character that is no longer current by the time the lock is granted.
                cast_target = expected_character_id != numeric_v2_catgirl_binding(config_manager)["character_id"]
            except Exception:
                # Unreadable character config: take the safer path and let the by-id check report it.
                cast_target = True
            return await _forget_story_memory(character_lock_held=cast_target)
    except (NumericV2PackageError, NumericV2PackageNotFoundError) as exc:
        return _package_error(exc)
    except MaintenanceModeError:
        raise
    except Exception:
        return _error("numeric_theater_memory_forget_failed", 502)



# Stage media (curtain backgrounds, music, illustrations): /api/theater-numeric/stage/*.
from main_routers.numeric_theater_stage import router as _stage_router  # noqa: E402

router.include_router(_stage_router)

__all__ = ["router"]
