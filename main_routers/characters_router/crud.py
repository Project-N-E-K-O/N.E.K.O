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

"""Character CRUD and lifecycle: list/add/update/rename/delete,
current-catgirl switching, master rename, rollback/snapshot helpers and
reload notifications.

Split out of the former monolithic ``main_routers/characters_router.py``.
"""

from ._card_identity import legacy_card_identity, legacy_card_revision, legacy_delete_receipt
from ._shared import (
    CHARACTER_RESERVED_FIELD_SET,
    _json_no_store_response,
    _profile_name_contains_path_separator,
    _validate_existing_character_path_name,
    _validate_profile_name,
    logger,
    router,
)
from ._temporary_profiles import is_unchanged_placeholder, protect_model_selection, retain_profile, track_placeholder
from .notify import (
    create_derived_task_claim_token,
    notify_memory_server_outbox_replay,
    notify_memory_server_reload,
    release_memory_server_character,
    send_reload_page_notice,
)
from config import get_character_gender_kind
from config.ws_events import WsEventType
from .user_avatar import broadcast_user_avatar_changed
from .voice_registry import _is_current_catgirl_voice_session_starting, _voice_session_starting_response

import functools
import inspect
import json
import os
import shutil
import stat
import asyncio
import copy
import errno
import time
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from fastapi import Request
from fastapi.responses import JSONResponse
from ..shared_state import (
    get_config_manager,
    get_session_manager,
    get_initialize_character_data,
    get_switch_current_catgirl_fast,
    get_init_one_catgirl,
    get_remove_one_catgirl,
)
from ..workshop_router import _ugc_sync_lock
from ..agent_router import force_disable_agent_for_character_switch
from utils.character_memory import (
    LEGACY_CHARACTER_MEMORY_EXTRA_ENTRIES,
    LEGACY_CHARACTER_MEMORY_FILE_MAP,
    asave_characters_with_recent_activation,
    begin_character_recent_transaction,
    character_config_mutation_lock,
    delete_character_memory_storage,
    evict_character_runtime_caches,
    fence_character_runtime_writes,
    retire_character_runtime_caches,
    unfence_character_runtime_writes,
    finalize_character_recent_delete,
    finalize_character_recent_rename,
    find_character_name_collision,
    find_character_shared_memory_owner,
    find_co_owner_for_memory_path,
    iter_authoritative_catgirl_names,
    iter_character_memory_roots,
    list_character_memory_paths,
    paths_refer_to_same_directory_entry,
    paths_refer_to_same_entry,
    rename_character_memory_storage,
    release_character_recent_transaction,
    rollback_character_recent_delete,
    rollback_character_recent_rename,
    symlink_chain_reaches_path,
    two_step_samefile_rename,
)
from main_logic.role_runtime.settings import enabled as role_runtime_enabled
from utils.config_manager import (
    ensure_catgirl_character_id,
    assign_new_character_uid,
    flatten_reserved,
    get_character_uid,
    get_reserved,
    is_valid_character_uid,
    normalize_character_id,
    set_reserved,
)
from utils.api_config_loader import (  # noqa: F401 - re-exported by the characters_router facade
    DEFAULT_NEW_CHARACTER_FREE_VOICE_ID as DEFAULT_NEW_CATGIRL_FREE_VOICE_ID,
)
from utils.asyncio_retirement import await_completion_with_cancel, await_retirement
from utils.chat_avatar_store import ChatAvatarError, remove_record as remove_chat_avatar_record
from utils.config_manager.storage_roots import chat_avatar_directory
from utils.file_utils import read_json_tolerating_replace
from utils.voice_config import read_legacy_voice_id
from utils.external_route_registry import (
    is_character_lifecycle_locked,
)
from utils.takeover_lease import (
    TakeoverConflictError,
    TakeoverKind,
    TakeoverLease,
    get_takeover_lease_registry,
)
from utils.recent_file import RecentBackupCleanupError, capture_recent_generation, write_recent_payload
from utils.new_character_greeting_state import (
    mark_pending as mark_new_character_greeting_pending,
    remove_pending as remove_new_character_greeting_pending,
    rename_pending as rename_new_character_greeting_pending,
)
from utils.cloudsave_runtime import (
    MaintenanceModeError,
    assert_cloudsave_writable,
    cloudsave_writable_transaction,
    is_cloudsave_disabled,
    is_cloudsave_disabled_due_to_local_state_unavailable,
)
from services.theater.numeric_v2_store import (
    NumericV2StoreError,
    delete_numeric_v2_sessions,
    list_numeric_v2_public_archives,
    list_numeric_v2_sessions,
    update_numeric_v2_character_bindings,
)
from services.theater.numeric_v2_archive import NumericV2ArchiveError, NumericV2ArchiveStore
from services.theater.numeric_v2_identity import numeric_v2_catgirl_binding, numeric_v2_character_ids
from services.theater.numeric_v2_maintenance import (
    _caused_by_os_error as _numeric_v2_caused_by_os_error,
    discard_character_purge_intent,
    maintain_numeric_v2_storage_once,
    write_character_purge_intent,
)
from services.theater.numeric_v2_registry import NumericV2PackageRegistry
from services.theater.paths import theater_root
from services.character_operation_journal import (
    OPERATION_DELETE,
    OPERATION_RENAME,
    STEP_ROLLING_BACK,
    CharacterOperationJournal,
    find_additions,
    flush_tree as _flush_backup_to_disk_sync,
    migrate_renamed_card_file as _migrate_renamed_card_file_sync,
    remove_additions,
    restore_from_backup,
    take_back,
)
from services.chat_sync import host as _chat_sync_host
from utils.card_face_files import card_face_path, card_meta_path, resolve_card_asset_path


# Ordered at the same authority boundary as current-character publication.
# Microseconds stay inside JavaScript's safe integer range; max() keeps
# successive successful commits strictly increasing on coarse clocks.
_catgirl_switch_revision = 0
_catgirl_switch_revision_target = ''
_delete_commit_observer = ContextVar('_delete_commit_observer', default=None)
_in_synced_character_delete = ContextVar('_in_synced_character_delete', default=False)


def _observe_character_delete_commit(role):
    # All three irreversible paths signal here, even if cleanup is cancelled
    # before the route can return a success response.
    retain_profile(role)
    observer = _delete_commit_observer.get()
    if observer is not None:
        observer()


def _advance_current_catgirl_switch_revision(current_catgirl: str) -> int:
    """Publish a durable current-character change while holding character_config_mutation_lock."""
    global _catgirl_switch_revision, _catgirl_switch_revision_target
    _catgirl_switch_revision = max(_catgirl_switch_revision + 1, time.time_ns() // 1_000)
    _catgirl_switch_revision_target = current_catgirl
    return _catgirl_switch_revision


def ensure_current_catgirl_switch_revision(current_catgirl: str) -> int:
    current_catgirl = str(current_catgirl or '').strip()
    if not current_catgirl:
        return 0
    if current_catgirl != _catgirl_switch_revision_target or _catgirl_switch_revision <= 0:
        return _advance_current_catgirl_switch_revision(current_catgirl)
    return _catgirl_switch_revision


def current_catgirl_snapshot_generation() -> int:
    return int(getattr(character_config_mutation_lock, 'generation', 0))


def is_current_catgirl_switch(name: str, revision: int) -> bool:
    """Recheck a switch snapshot on the event loop, including a switch away and back."""
    return (not character_config_mutation_lock.locked() and revision > 0
            and revision == _catgirl_switch_revision and name == _catgirl_switch_revision_target)


async def read_current_catgirl_snapshot(read, name_from, *, require_settled_registry=False):
    """Read config paired with committed identity and the mutation generation that produced it."""
    lock = character_config_mutation_lock
    data = None
    saw_newer_publication = False
    last_generation = getattr(lock, 'generation', 0)
    for _ in range(3):
        before = _catgirl_switch_revision
        generation = getattr(lock, 'generation', 0)
        started_locked = lock.locked()
        data = await read()
        after = _catgirl_switch_revision
        generation_after = getattr(lock, 'generation', 0)
        ended_locked = lock.locked()
        crossed_mutation = (
            started_locked
            or ended_locked
            or generation != generation_after
        )
        # If another writer is still active, its current generation is the one
        # page_config must wait on. If it already settled, waiting on the older
        # generation returns immediately by design.
        last_generation = generation_after if ended_locked else generation
        if after and before != after:
            saw_newer_publication = True
            continue
        if data is None:
            return None, _catgirl_switch_revision_target, after, last_generation
        if crossed_mutation:
            if require_settled_registry:
                # The committed current name does not certify the other entries.
                return None, _catgirl_switch_revision_target, after, last_generation
            if after:
                return data, _catgirl_switch_revision_target, after, last_generation
            # A fresh process has no committed revision yet. Never let a read
            # taken through a provisional rename/delete publish that temporary
            # name merely to bootstrap revision 1.
            continue
        name = name_from(data)
        if saw_newer_publication and after and name != _catgirl_switch_revision_target:
            return (
                None if require_settled_registry else data,
                _catgirl_switch_revision_target, after, last_generation,
            )
        return data, name, ensure_current_catgirl_switch_revision(name), last_generation

    return None, _catgirl_switch_revision_target, _catgirl_switch_revision, last_generation


async def try_repair_page_current_catgirl(config_manager) -> bool:
    """Repair only a settled invalid pointer without queueing behind a writer."""
    async def repair():
        lock = character_config_mutation_lock
        if lock.locked():
            return False
        try:
            # An unlocked asyncio lock can still have an earlier queued writer.
            async with asyncio.timeout(0):
                await lock.acquire()
        except TimeoutError:
            return False
        try:
            name = await config_manager.arepair_invalid_page_current()
            if name:
                ensure_current_catgirl_switch_revision(name)
            return True
        finally:
            lock.release()

    # A disconnected page must not unlock the registry during its disk write.
    return await await_retirement(repair())


async def wait_for_current_catgirl_snapshot_settlement(expected_generation: int | None = None):
    try:
        await asyncio.wait_for(
            character_config_mutation_lock.wait_for_release(expected_generation),
            timeout=30,
        )
    except asyncio.TimeoutError:
        pass


def _get_new_catgirl_default_voice_id() -> str:
    """Late-bound alias of ``utils.api_config_loader.get_new_character_default_voice_id``.

    add_catgirl looks this name up here, so patching it still reaches that
    route; resolving the utils attribute at call time keeps patches of the
    utils function effective too, and survives ``importlib.reload`` of crud.
    """
    from utils import api_config_loader

    return api_config_loader.get_new_character_default_voice_id()


EXTERNAL_ROUTE_ACTIVE = "EXTERNAL_ROUTE_ACTIVE"
"""``error_code`` of a rename / delete refused while an external route or its background work holds the character."""

VISIT_DATA_BUSY = "VISIT_DATA_BUSY"
"""``error_code`` (409) while the visit data of an earlier rename / delete is not settled, or is unreadable."""

VISIT_DATA_AMBIGUOUS = "VISIT_DATA_AMBIGUOUS"
"""``error_code`` (409) while a permanently ambiguous rename holds the name (delete one of the two characters)."""


def _acquire_character_mutation_barriers(*names: str, owner_id: str) -> list[TakeoverLease]:
    """Acquire explicit CHARACTER_MUTATION TakeoverLease barriers for each unique non-empty name."""
    registry = get_takeover_lease_registry()
    acquired: list[TakeoverLease] = []
    seen: set[str] = set()
    try:
        for raw in names:
            name = str(raw or "")
            if not name or name in seen:
                continue
            seen.add(name)
            acquired.append(
                registry.acquire(
                    name,
                    TakeoverKind.CHARACTER_MUTATION,
                    owner_id=owner_id,
                    allow_same_kind_supersede=False,
                )
            )
    except BaseException:
        for lease in reversed(acquired):
            lease.release()
        raise
    return acquired


def _release_character_mutation_barriers(leases: list[TakeoverLease]) -> None:
    """Release explicit CHARACTER_MUTATION barriers in reverse acquisition order."""
    for lease in reversed(leases):
        lease.release()


def _character_lifecycle_lock_error_message(
    names: tuple[str, ...],
    action_text: str,
    *,
    blocking_kind: TakeoverKind | None = None,
) -> str:
    """Build a refusal message matching the active lifecycle blocker kind."""
    resolved_kind = blocking_kind
    if resolved_kind is None:
        registry = get_takeover_lease_registry()
        for raw in names:
            name = str(raw or "")
            if not name:
                continue
            if registry.has_barrier(name):
                resolved_kind = TakeoverKind.CHARACTER_MUTATION
                break
            lease = registry.get_exclusive_lease(name)
            if lease is not None and lease.is_locked:
                resolved_kind = lease.kind
                break
    if resolved_kind is TakeoverKind.ICEBREAKER:
        return f"角色正在进行新手引导，请结束后再{action_text}"
    if resolved_kind is TakeoverKind.CHARACTER_MUTATION:
        return f"角色正在执行其他变更操作，请稍后再{action_text}"
    if resolved_kind in (TakeoverKind.GAME, TakeoverKind.VISIT, None):
        return f"角色正在串门或小游戏中，请结束后再{action_text}"
    return f"角色当前正在进行其他活动，请结束后再{action_text}"


async def _mark_new_character_greeting_pending_safe(config_manager, character_name: str, source: str) -> tuple[bool, str]:
    try:
        await mark_new_character_greeting_pending(config_manager, character_name, source=source)
        return True, ""
    except Exception as exc:
        logger.exception("mark new character greeting pending failed: %s", character_name)
        return False, str(exc)


def _build_profile_rename_event(old_name: str, new_name: str) -> dict:
    old_name = str(old_name or "").strip()
    new_name = str(new_name or "").strip()
    return {
        "type": "profile_rename",
        "old_name": old_name,
        "new_name": new_name,
        "renamed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def _append_profile_rename_event(character_payload: dict, old_name: str, new_name: str) -> None:
    """Write the rename event into the hidden AI context; the character manager page does not render `_reserved` as a regular field."""
    if not isinstance(character_payload, dict):
        return

    old_name = str(old_name or "").strip()
    new_name = str(new_name or "").strip()
    if old_name == new_name:
        return

    existing = get_reserved(
        character_payload,
        "ai_context",
        "rename_events",
        default=[],
    )
    events = [event for event in existing if isinstance(event, dict)] if isinstance(existing, list) else []
    new_event = _build_profile_rename_event(old_name, new_name)

    # Prevent identical rename events being written consecutively on replay of the same request.
    if events:
        last = events[-1]
        if (
            last.get("type") == new_event["type"]
            and str(last.get("old_name") or "") == new_event["old_name"]
            and str(last.get("new_name") or "") == new_event["new_name"]
        ):
            return

    events.append(new_event)
    set_reserved(character_payload, "ai_context", "rename_events", events[-20:])


async def _clear_character_recent_history(
    config_manager,
    character_name: str,
    *,
    expected_generation: tuple[str, int] | None = None,
    retire_context: str | None = None,
) -> None:
    recent_path = Path(config_manager.memory_dir) / character_name / "recent.json"
    if expected_generation is None:
        expected_generation = capture_recent_generation(recent_path)
    assert_cloudsave_writable(
        config_manager,
        operation="save",
        target=f"memory/{character_name}/recent.json",
    )
    # Use utils.recent_file's per-path lock: merged single-process mode places memory_server writers
    # in this same process, so bare atomic_write_json_async bypasses exclusion. The underlying atomic writer
    # creates parents after successful generation checks; stale callbacks must not recreate them early.
    await asyncio.to_thread(
        write_recent_payload,
        recent_path,
        [],
        expected_generation=expected_generation,
        retire_context=retire_context,
    )


def _normalize_prompt_synced_field_value(value):
    if value is None:
        return None
    if isinstance(value, str):
        normalized = value.strip()
        return normalized or None
    if isinstance(value, list):
        if not value:
            return None
        return '、'.join(str(item) for item in value)
    if isinstance(value, (dict, set, tuple)):
        return None
    return str(value)


def _prompt_synced_catgirl_fields(catgirl_payload: dict) -> dict:
    if not isinstance(catgirl_payload, dict):
        return {}
    result = {}
    for key, value in catgirl_payload.items():
        if key in CHARACTER_RESERVED_FIELD_SET:
            continue
        normalized = _normalize_prompt_synced_field_value(value)
        if normalized is not None:
            result[key] = normalized
    return result


def _catgirl_prompt_fields_changed(previous_payload: dict, current_payload: dict) -> bool:
    return _prompt_synced_catgirl_fields(previous_payload) != _prompt_synced_catgirl_fields(current_payload)


async def _refresh_catgirl_context_after_profile_change(
    config_manager,
    name: str,
    characters: dict,
    *,
    is_new: bool = False,
    reload_message: str = "角色设定已更新，页面即将刷新",
) -> dict:
    result = {
        "context_refreshed": True,
        "recent_history_cleared": False,
        "reload_notified": False,
        "session_restarted": False,
    }
    # As in _refresh_session_and_track_runtime_sync: the live session counts as behind
    # the saved card (its gender decides the preset wording) until the manager is known
    # to be new, so any failure or cancellation below leaves it that way.
    from . import persona as _persona_module

    _persona_module._mark_persona_runtime_unsynced(name)
    mark = _persona_module._PERSONA_RUNTIME_UNSYNCED_TOKENS.get(name)

    try:
        await _clear_character_recent_history(config_manager, name)
        result["recent_history_cleared"] = True
    except RecentBackupCleanupError as exc:
        # The active history and pending queue were already cleared. Keep the
        # saved profile live even if removing its recovery copies needs a retry.
        logger.warning("角色近期上下文已清空，但恢复副本清理未完成: errno=%s", exc.errno)
        result.update({
            "recent_history_cleared": True,
            "partial_success": True,
            "recovery_backup_cleanup_failed": True,
        })
    except MaintenanceModeError:
        raise
    except Exception as exc:
        logger.warning("清理角色近期上下文失败: name=%s err=%s", name, exc, exc_info=True)
        result.update({
            "success": False,
            "partial_success": True,
            "context_refreshed": False,
            "context_refresh_failed": True,
            "recent_history_clear_failed": True,
            "recent_history_clear_error": str(exc),
            "recent_history_clear_error_type": type(exc).__name__,
            "recent_history_clear_target": f"memory/{name}/recent.json",
            "session_reset_skipped": True,
            "init_skipped": True,
            "error": "角色设定已保存，但近期上下文清理失败，设定未完全刷新",
        })
        return result

    session_manager = get_session_manager()
    is_current_catgirl = name == (characters or {}).get('当前猫娘', '')
    mgr = session_manager.get(name) if is_current_catgirl and session_manager else None
    expected_session = getattr(mgr, "session", None) if mgr and getattr(mgr, "is_active", False) else None

    if expected_session is not None:
        result["reload_notified"] = await send_reload_page_notice(mgr, reload_message)
        try:
            await mgr.end_session(by_server=True, expected_session=expected_session)
            result["session_restarted"] = True
        except Exception as exc:
            logger.error("角色设定更新后结束 session 失败: name=%s err=%s", name, exc)
        reset_circuit = getattr(mgr, "reset_session_start_circuit", None)
        if callable(reset_circuit):
            reset_circuit()

    init_one_catgirl = get_init_one_catgirl()
    manager_before_init = session_manager.get(name) if session_manager else None
    await init_one_catgirl(name, is_new=is_new)
    manager_after_init = session_manager.get(name) if session_manager else None
    if manager_after_init is None or manager_after_init is not manager_before_init:
        # A newer save may have marked the character meanwhile; that mark is not ours to clear.
        _persona_module._clear_persona_runtime_unsynced(name, mark)
    return result


def _filter_mutable_catgirl_fields(data: dict) -> dict:
    """Filter out reserved fields that the generic character edit API must not write."""
    if not isinstance(data, dict):
        logger.warning(
            "_filter_mutable_catgirl_fields expected dict, got %s: %r",
            type(data).__name__,
            data,
        )
        return {}
    return {
        key: value
        for key, value in data.items()
        if key not in CHARACTER_RESERVED_FIELD_SET
    }


def _normalize_catgirl_field_order(order, available_fields: list[str]) -> list[str]:
    """Order regular profile fields by the explicit order, appending omitted fields in their current stored order."""
    available = {str(key) for key in available_fields}
    result: list[str] = []
    seen: set[str] = set()

    if isinstance(order, list):
        for raw_key in order:
            key = str(raw_key or "").strip()
            if not key or key in seen or key not in available:
                continue
            result.append(key)
            seen.add(key)

    for raw_key in available_fields:
        key = str(raw_key or "").strip()
        if key and key not in seen:
            result.append(key)
            seen.add(key)
    return result


def _extract_catgirl_field_order_payload(raw_data: dict) -> list[str] | None:
    """Read the field order submitted by the frontend; returns None when no explicit order is given."""
    if not isinstance(raw_data, dict):
        return None
    raw_order = raw_data.get("_field_order")
    if isinstance(raw_order, list):
        return [str(item or "").strip() for item in raw_order]
    reserved = raw_data.get("_reserved")
    if isinstance(reserved, dict) and isinstance(reserved.get("field_order"), list):
        return [str(item or "").strip() for item in reserved["field_order"]]
    return None


def _sync_catgirl_field_order(catgirl_data: dict, requested_order: list[str] | None = None) -> None:
    """Maintain the creation order of regular profile fields, preventing numeric keys from being reordered first by JS enumeration rules."""
    if not isinstance(catgirl_data, dict):
        return
    available_fields = [
        str(key)
        for key in catgirl_data.keys()
        if key not in CHARACTER_RESERVED_FIELD_SET
    ]
    if requested_order is None:
        # Honor top-level _field_order too: uploaded workshop cards store order there because _reserved is stripped.
        # Reading only _reserved.field_order misses it and falls back to JSON-key order, promoting numeric keys.
        requested_order = _extract_catgirl_field_order_payload(catgirl_data)
    field_order = _normalize_catgirl_field_order(requested_order, available_fields)
    set_reserved(catgirl_data, "field_order", field_order)


def _flatten_catgirl_for_response(catgirl_data: dict) -> dict:
    """Prepend the field order before flattening reserved fields, so the frontend renders in creation order."""
    if not isinstance(catgirl_data, dict):
        return catgirl_data
    data = copy.deepcopy(catgirl_data)
    _sync_catgirl_field_order(data)
    if identity := legacy_card_identity(catgirl_data):
        # Only the response copy carries this version.
        data["_reserved"]["delete_revision"] = identity[1]
    return flatten_reserved(data)


def _snapshot_target_key(path: Path) -> str:
    """Return a normalized key for matching snapshot record targets."""
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _remove_snapshot_record(snapshot_records: list[dict] | None, target_path: Path) -> None:
    """Remove any snapshot record matching ``target_path`` in place."""
    if snapshot_records is None:
        return
    target_key = _snapshot_target_key(target_path)
    snapshot_records[:] = [
        record
        for record in snapshot_records
        if _snapshot_target_key(record["target"]) != target_key
    ]


def _copy_path_to_backup_sync(source_path: Path, backup_path: Path) -> None:
    """Copy a file, symlink, or directory tree into ``backup_path`` without dereferencing symlinks."""
    if os.path.lexists(backup_path):
        if backup_path.is_dir() and not backup_path.is_symlink():
            shutil.rmtree(backup_path)
        else:
            backup_path.unlink()
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    if source_path.is_dir() and not source_path.is_symlink():
        shutil.copytree(source_path, backup_path, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(source_path, backup_path, follow_symlinks=False)


def _snapshot_existing_paths(targets: list[Path], backup_root: Path):
    records = []
    # The caller lists the original name first. Keep that spelling when a
    # case-only rename gives us two paths for the same entry.
    # normcase alone misses case-insensitive macOS volumes. A matching
    # spelling on a case-sensitive volume can also denote two distinct files.
    groups: dict[str, list[Path]] = {}
    for path in targets:
        matches = groups.setdefault(os.path.abspath(path).casefold(), [])
        if any(str(path) == str(first) or paths_refer_to_same_directory_entry(first, path) for first in matches):
            continue
        matches.append(path)

    unique = (path for group in groups.values() for path in group)
    for index, target_path in enumerate(sorted(unique, key=lambda item: (len(item.parts), str(item)))):
        backup_path = None
        if os.path.lexists(target_path):
            backup_path = backup_root / f"{index:02d}" / target_path.name
            _copy_path_to_backup_sync(target_path, backup_path)

        records.append({
            "target": target_path,
            "backup": backup_path,
        })

    return records


def _numeric_v2_preflight_failure_response(
    exc: BaseException,
    numeric_theater_root: Path,
    message: str,
) -> JSONResponse:
    """Build the fail-closed preflight error, naming the theater file that blocked it."""
    failed_path = ""
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen and not failed_path:
        seen.add(id(current))
        failed_path = str(
            getattr(current, "path", "")
            or (getattr(current, "filename", "") if isinstance(current, OSError) else "")
            or ""
        )
        current = current.__cause__ or current.__context__
    payload = {"success": False, "error": f"{message}，请稍后重试"}
    if failed_path:
        # Abort entirely when file ownership is uncertain; return a theater-root-relative path so users can repair or move it.
        try:
            # Storage paths share one theater root, so string comparison suffices without filesystem access.
            relative = Path(failed_path).relative_to(Path(numeric_theater_root)).as_posix()
        except ValueError:
            relative = Path(failed_path).name
        payload["error"] = (
            f"{message}：剧场存档文件 {relative} 无法读取或已损坏，"
            "请修复或移走该文件后重试"
        )
        payload["theater_file"] = relative
    return JSONResponse(payload, status_code=500)


def _create_character_operation_backup_dir(config_manager, prefix: str):
    # Not a TemporaryDirectory: the backups have to outlive a process that dies
    # mid-operation, next to the intent marker that launch recovery reads
    # (services/character_operation_journal.py).
    return CharacterOperationJournal(config_manager, prefix)


async def _await_thread_call_to_completion(func, *args, **kwargs):
    """Return a worker result and whether cancellation arrived while it ran."""
    operation = asyncio.create_task(asyncio.to_thread(func, *args, **kwargs))
    try:
        return await asyncio.shield(operation), False
    except asyncio.CancelledError:
        while not operation.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({operation})
        return operation.result(), True


async def _await_cleanup_to_completion(coro):
    """Finish rollback despite repeated cancellation requests."""
    result, _ = await _await_coroutine_to_completion(coro)
    return result


async def _await_coroutine_outcome_to_completion(coro):
    """Finish a coroutine and retain both its outcome and caller-cancellation state."""
    operation = asyncio.create_task(coro)
    caller_cancelled = False
    try:
        await asyncio.shield(operation)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        caller_cancelled = bool(current is not None and current.cancelling())
        while not operation.done():
            with suppress(asyncio.CancelledError):
                await asyncio.wait({operation})
    try:
        return operation.result(), None, caller_cancelled
    except BaseException as exc:
        return None, exc, caller_cancelled


async def _await_coroutine_to_completion(coro):
    """Return a coroutine result and whether caller cancellation arrived while it ran."""
    result, error, caller_cancelled = await _await_coroutine_outcome_to_completion(coro)
    if error is not None:
        raise error
    return result, caller_cancelled


async def _await_thread_mutation(func, *args, **kwargs):
    """Finish a worker mutation before propagating caller cancellation."""
    result, cancelled = await _await_thread_call_to_completion(func, *args, **kwargs)
    if cancelled:
        raise asyncio.CancelledError
    return result


@dataclass(frozen=True)
class NumericV2CharacterPurge:
    """Theater files owned by one character, collected before a character delete.

    Every path is snapshotted by callers that can roll back, and erased by
    :func:`purge_numeric_v2_character_data` once the delete is committed.
    """

    theater_root: Path
    character_id: str
    legacy_catgirl_name: str
    session_paths: tuple[Path, ...]
    public_archive_paths: tuple[Path, ...]
    receipt_paths: tuple[Path, ...]
    forget_paths: tuple[Path, ...]
    quarantined_archive_paths: tuple[Path, ...]
    quarantined_session_paths: tuple[Path, ...] = ()

    @property
    def index_path(self) -> Path:
        return self.theater_root / "numeric_v2" / "story_sessions.json"

    @property
    def archive_store(self) -> NumericV2ArchiveStore:
        return NumericV2ArchiveStore(self.theater_root)

    def purge_targets(self) -> list[Path]:
        """Files the purge erases (the derived session index is rewritten, not listed)."""
        return [
            *self.session_paths,
            *self.public_archive_paths,
            *self.receipt_paths,
            *self.forget_paths,
            *self.quarantined_archive_paths,
            *self.quarantined_session_paths,
        ]

    def snapshot_targets(self) -> list[Path]:
        return [*self.purge_targets(), self.index_path]


def _scan_numeric_v2_character_scope(
    numeric_theater_root: Path,
    *,
    character_id: str,
    legacy_catgirl_name: str,
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    """Strictly list one character's session, public archive and receipt files (blocking)."""
    session_paths = tuple(
        Path(item["path"])
        for item in list_numeric_v2_sessions(
            numeric_theater_root,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=True,
        )
    )
    public_archive_paths = tuple(
        Path(item["path"])
        for item in list_numeric_v2_public_archives(
            numeric_theater_root,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=True,
        )
    )
    receipt_paths = tuple(
        NumericV2ArchiveStore(numeric_theater_root).receipt_paths_for_scope(
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            raise_on_io_error=True,
        )
    )
    return session_paths, public_archive_paths, receipt_paths


def _repair_numeric_v2_storage(config_manager, numeric_theater_root: Path):
    """Run the theater's once-per-process storage maintenance (blocking).

    It quarantines unparseable sessions and public archives, drops corrupt
    receipts and rebuilds a corrupt session index, exactly as the first theater
    request would. The character list it trusts is the authoritative on-disk
    one, which a rename/delete preflight has not changed yet.
    """
    root = Path(numeric_theater_root)
    return maintain_numeric_v2_storage_once(
        root,
        NumericV2PackageRegistry(root / "numeric_v2" / "packages"),
        character_ids_by_name=numeric_v2_character_ids(config_manager),
        assert_writable=lambda: assert_cloudsave_writable(
            config_manager, operation="repair", target="theater/numeric_v2",
        ),
        write_transaction=lambda: cloudsave_writable_transaction(
            config_manager, operation="repair", target="theater/numeric_v2",
        ),
    )


async def _scan_numeric_v2_character_scope_repairing(
    numeric_theater_root: Path,
    *,
    character_id: str,
    legacy_catgirl_name: str,
    config_manager=None,
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    """Strict scope scan that repairs corrupt theater files once before failing.

    Ownership filtering happens after parsing, so one corrupt session, public
    archive or receipt of any character blocks every rename/delete. When the
    scan fails on file content (never on an OSError, which may be transient)
    and ``config_manager`` is given, the theater storage maintenance runs once
    and the scan is retried. Only a content error reaches the repair, so a user
    without theater files never triggers it. The caller holds the global
    character lock; maintenance only takes its own thread lock and the cloud
    save write fence, neither of which is held while waiting for that lock.
    """
    scan = functools.partial(
        _scan_numeric_v2_character_scope,
        numeric_theater_root,
        character_id=character_id,
        legacy_catgirl_name=legacy_catgirl_name,
    )
    try:
        return await asyncio.to_thread(scan)
    except (NumericV2StoreError, NumericV2ArchiveError) as exc:
        if config_manager is None or _numeric_v2_caused_by_os_error(exc):
            raise
        content_error = exc
    try:
        await _await_thread_mutation(
            _repair_numeric_v2_storage, config_manager, numeric_theater_root,
        )
    except Exception:
        # Unavailable character config, cloud-save maintenance, an I/O error or a
        # failed audit step: report the original file instead (fail closed).
        logger.warning("Numeric v2 storage repair before character preflight failed", exc_info=True)
        raise content_error from None
    return await asyncio.to_thread(scan)


async def collect_numeric_v2_character_purge(
    numeric_theater_root: Path,
    *,
    character_id: str,
    legacy_catgirl_name: str,
    config_manager=None,
) -> NumericV2CharacterPurge:
    """Strictly enumerate the theater data a character delete must cascade to.

    Raises ``OSError``, ``NumericV2StoreError`` or ``NumericV2ArchiveError``
    when ownership cannot be established; callers must then abort the delete
    before any irreversible step (fail closed). With ``config_manager`` a
    content error first gets one storage-maintenance repair and a retry.
    """
    # Parsing every session, archive and receipt runs on a worker: the caller
    # holds the global character lock, but the event loop must stay free.
    session_paths, public_archive_paths, receipt_paths = await _scan_numeric_v2_character_scope_repairing(
        numeric_theater_root,
        character_id=character_id,
        legacy_catgirl_name=legacy_catgirl_name,
        config_manager=config_manager,
    )
    archive_store = NumericV2ArchiveStore(numeric_theater_root)
    # Forget intents outlive deleted packages, but not their owning character.
    # Collect them under the same character mutation lock used by /memory/forget.
    forget_paths = tuple(
        await asyncio.to_thread(archive_store.forget_paths_for_character, character_id)
    ) + tuple(
        # Story-forget markers only match tombstones in her deleted memory.
        await asyncio.to_thread(archive_store.forget_marker_paths_for_character, character_id)
    ) + tuple(
        # Queued memory retractions are moot once her memory is deleted.
        await asyncio.to_thread(
            archive_store.retract_intent_paths_for_character,
            character_id,
            legacy_catgirl_name,
        )
    ) + tuple(
        # Retention retry markers only hold this character's story/character scope.
        await asyncio.to_thread(
            archive_store.retention_pending_paths_for_character,
            character_id,
            legacy_catgirl_name,
        )
    )
    # Startup maintenance moves corrupt public archives out of the strict scan
    # above; their copies may still hold this character's transcript. Erase the
    # ones attributable to her and every one whose owner is unknown, inside
    # the same snapshot so a failed delete restores them.
    quarantined_archive_paths = tuple(
        await asyncio.to_thread(
            archive_store.quarantined_public_archive_paths,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            session_ids=[path.stem for path in session_paths],
            include_unattributable=True,
        )
    )
    # Startup audit moves invalid/duplicate session files (full ledger) into the
    # session quarantine; the same attribution policy applies to them.
    quarantined_session_paths = tuple(
        await asyncio.to_thread(
            archive_store.quarantined_session_paths,
            character_id=character_id,
            legacy_catgirl_name=legacy_catgirl_name,
            session_ids=[path.stem for path in session_paths],
            include_unattributable=True,
        )
    )
    return NumericV2CharacterPurge(
        theater_root=Path(numeric_theater_root),
        character_id=character_id,
        legacy_catgirl_name=legacy_catgirl_name,
        session_paths=session_paths,
        public_archive_paths=public_archive_paths,
        receipt_paths=receipt_paths,
        forget_paths=forget_paths,
        quarantined_archive_paths=quarantined_archive_paths,
        quarantined_session_paths=quarantined_session_paths,
    )


async def purge_numeric_v2_character_data(purge: NumericV2CharacterPurge) -> None:
    """Erase a collected character's theater data (sessions, archives, receipts, intents, quarantines)."""
    archive_store = purge.archive_store
    # Character cards belong to theater Session slots; deleting a character must delete matching slots across all scripts.
    await delete_numeric_v2_sessions(
        purge.theater_root,
        character_id=purge.character_id,
        legacy_catgirl_name=purge.legacy_catgirl_name,
    )
    await _await_thread_mutation(
        archive_store.delete_receipts,
        character_id=purge.character_id,
        legacy_catgirl_name=purge.legacy_catgirl_name,
    )
    # Full public performances are character data; cascade-delete them with Sessions and receipts in one transaction.
    await _await_thread_mutation(
        archive_store.delete_public_archives,
        story_id="",
        character_id=purge.character_id,
        legacy_catgirl_name=purge.legacy_catgirl_name,
    )
    for intent_path in purge.forget_paths:
        await _await_thread_mutation(intent_path.unlink, missing_ok=True)
    # Quarantined cold archives already enter the caller's snapshot; restore them with other targets on deletion failure.
    for quarantined_path in (
        *purge.quarantined_archive_paths,
        *purge.quarantined_session_paths,
    ):
        await _await_thread_mutation(quarantined_path.unlink, missing_ok=True)


async def persist_numeric_v2_character_purge_intent(
    purge: NumericV2CharacterPurge,
) -> Path | None:
    """Durably list a purge's targets before a delete that has no rollback commits.

    For callers (Workshop unsubscribe) that remove the character from
    characters.json first and purge afterwards: if the purge then fails, startup
    maintenance retries exactly the listed files. Raises when the intent cannot
    be written; the caller must then abort before committing (fail closed).
    Returns ``None`` when the character owns no theater files.
    """
    targets = purge.purge_targets()
    if not targets:
        return None
    return await _await_thread_mutation(
        write_character_purge_intent,
        purge.theater_root,
        character_id=purge.character_id,
        legacy_catgirl_name=purge.legacy_catgirl_name,
        targets=targets,
    )


async def discard_numeric_v2_character_purge_intent(intent_path: Path | None) -> None:
    """Drop a purge intent whose purge finished or whose delete never committed."""
    if intent_path is not None:
        await _await_thread_mutation(discard_character_purge_intent, intent_path)


async def complete_numeric_v2_character_purge(
    purge: NumericV2CharacterPurge,
    intent_path: Path | None,
) -> None:
    """Run a committed purge and drop its intent; on failure the intent stays for retry."""
    await purge_numeric_v2_character_data(purge)
    await discard_numeric_v2_character_purge_intent(intent_path)


async def _resume_released_character_admission(
    name: str,
    claim_token: str,
    *,
    reason: str,
) -> str:
    """Resume one released identity and return a diagnostic on failure."""
    try:
        resumed = await notify_memory_server_reload(
            reason=reason,
            release_derived_task_claims={name: (claim_token,)},
            replay_released_outbox=True,
        )
    except Exception as exc:
        return f"notify_memory_server_reload failed: {exc}"
    if not resumed:
        return "notify_memory_server_reload failed: returned False"
    return ""


def _restore_snapshot_paths(records) -> None:
    """Put every backed-up entry back; deletes nothing (see ``_remove_snapshot_additions``)."""
    failures: list[Exception] = []
    for record in records:
        if record.get("backup") is None:
            continue
        try:
            restore_from_backup(record["target"], record["backup"])
        except Exception as exc:  # one busy entry must not keep the others from coming back
            failures.append(exc)
    if failures:
        raise failures[0]


def _take_back_moved_paths(records, moved_paths) -> None:
    """Undo the moves of a rename where that needs no copy. Only once the roster has the old name."""
    backups = {_snapshot_target_key(record["target"]): record.get("backup") for record in records}
    for original, moved in moved_paths:
        # Without a backup there was nothing at the original to move away.
        if backups.get(_snapshot_target_key(original)) is not None:
            take_back(original, moved, backups.get(_snapshot_target_key(moved)))


def _find_leftovers_under_freed_names(records, moved_paths) -> list[Path]:
    """What the operation left at paths that belong to nobody once it is undone."""
    in_use = {_snapshot_target_key(original) for original, _moved in moved_paths}
    freed = {_snapshot_target_key(moved) for _original, moved in moved_paths} - in_use
    leftovers: list[Path] = []
    for record in records:
        if record.get("backup") is None or _snapshot_target_key(record["target"]) in freed:
            try:
                leftovers += find_additions(record["target"], record.get("backup"))
            except OSError as exc:  # keeping the backups must not depend on this
                logger.warning("角色回滚：读不了 %s，里面的残留留在原处: %s", record["target"], exc)
    return leftovers


def _roster_on_disk_has_names_of(config_manager, characters_snapshot: dict) -> bool:
    """Whether characters.json already lists exactly the characters of the snapshot."""
    try:
        path = Path(config_manager.get_runtime_config_path("characters.json"))
        names = json.loads(path.read_text(encoding="utf-8"))["猫娘"]
        return set(names) == set(characters_snapshot["猫娘"])
    except Exception:
        return False


def _remove_snapshot_additions(records) -> None:
    """Remove what the operation created. Only once every backup and the roster are back."""
    failures: list[Exception] = []
    for record in sorted(records, key=lambda item: len(item["target"].parts), reverse=True):
        try:
            remove_additions(record["target"], record.get("backup"))
        except Exception as exc:
            failures.append(exc)
    if failures:
        raise failures[0]


def _build_character_tombstones_state(config_manager, character_name: str) -> dict:
    # Built whether cloudsave is ON or merely off by preference. The
    # tombstone stopped being a cloudsave artifact when the seed migration
    # started reading it: it is the only durable record that a character's
    # memory was deleted ON PURPOSE rather than never migrated, and without it
    # a restart republishes the project seed and the deleted memory comes
    # back. Skipping it for everyone with cloudsave off was a silent hole
    # rather than a smaller feature -- nothing reported that the deletion had
    # gone unrecorded.
    #
    # The ONE reason that still skips it is the local state being unavailable,
    # which is a broken directory rather than a preference: reading or writing
    # the tombstone there fails and takes the delete with it.
    if is_cloudsave_disabled_due_to_local_state_unavailable():
        return config_manager.build_default_character_tombstones_state()

    # The sequence number still comes from cloudsave local state. That file is
    # created on every install regardless (see ensure_local_state_directory),
    # so reading it costs nothing here, and a later enable continues the same
    # sequence instead of restarting it.
    cloud_state = config_manager.load_cloudsave_local_state()
    sequence_number = max(1, int(cloud_state.get("next_sequence_number") or 1))
    tombstone_state = config_manager.load_character_tombstones_state()
    normalized_entries = {}
    for entry in tombstone_state.get("tombstones") or []:
        if not isinstance(entry, dict):
            continue
        existing_name = str(entry.get("character_name") or "").strip()
        if not existing_name:
            continue
        normalized_entries[existing_name] = entry

    normalized_entries[character_name] = {
        "character_name": character_name,
        "deleted_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "sequence_number": sequence_number,
    }
    return {
        "version": config_manager.CHARACTER_TOMBSTONES_STATE_VERSION,
        "tombstones": [
            normalized_entries[existing_name]
            for existing_name in sorted(normalized_entries)
        ],
    }


async def _rollback_character_operation(
    config_manager,
    *,
    characters_snapshot: dict | None = None,
    memory_snapshot_records,
    tombstone_snapshot: dict | None = None,
    recent_delete_result: dict | None = None,
    recent_rename_result: dict | None = None,
    recent_transaction: dict | None = None,
    # (original, moved) pairs of a rename, to undo by moving instead of copying.
    moved_paths: tuple[tuple[Path, Path], ...] = (),
    resume_derived_task_names: tuple[str, ...] = (),
    release_derived_task_claims: dict[str, tuple[str, ...]] | None = None,
    restored_live_character_names: tuple[str, ...] = (),
    reretired_absent_character_names: tuple[str, ...] = (),
    # Every name this rollback might touch, whether or not the operation got
    # far enough to retire it. SEPARATE from the two tuples above on
    # purpose: those say what was actually retired and drive the lifecycle
    # calls, and a caller has to be free to pass them empty -- which it does
    # whenever the storage op raised before retiring anything. Scoping the
    # fence to them made it inert on exactly that path: measured, the stale
    # flush destroyed the restored history with the fence "held".
    fenced_character_names: tuple[str, ...] = (),
    journal: CharacterOperationJournal | None = None,
    reason: str,
) -> str:
    rollback_errors: list[str] = []

    if journal is not None:
        # From here characters.json no longer tells how far the operation got
        # (it is restored below), so a process that dies inside this rollback
        # has to be rolled back at launch as well, not completed.
        await asyncio.to_thread(journal.advance, STEP_ROLLING_BACK)

    # Retirement cannot cover this window, for the same reason a rename's
    # merge needs the fence: it refuses to CREATE a directory but permits a
    # write into one that already exists. The restore below recreates
    # memory/<name>/ while the name is still retired, and the cleanup that
    # follows is a real await -- so a detached flush staged before the
    # delete lands on the freshly restored file and overwrites it with the
    # stale snapshot it was holding. Measured: three decisions restored,
    # one left on disk. The mirror on rename rollback is the orphan the
    # re-retirement below says it prevents, one await too late to do so.
    #
    # In a finally, and around ALL steps. Releasing inside the else instead
    # leaks the fence whenever save_characters raises, and a fence left up
    # silences that character's sidecars for the life of the process --
    # worse than the write it was installed to stop.
    fenced_names = tuple(
        dict.fromkeys(
            (
                *fenced_character_names,
                *restored_live_character_names,
                *reretired_absent_character_names,
            )
        )
    )
    # Before the intent was on disk the operation had not touched any file.
    files_changed = journal is None or journal.started
    restore_error = ""
    fence_character_runtime_writes(*fenced_names)
    try:
        # The roster first: it decides whose files the ones under the new name
        # of a rename are. Back on the old name they are nobody's and can be
        # moved back; still on the new name they are the ones in use.
        config_restored = True
        if characters_snapshot is not None:
            try:
                await asyncio.to_thread(
                    config_manager.save_characters,
                    characters_snapshot,
                    bypass_write_fence=True,
                )
            except Exception as exc:
                # Often the write to be undone failed the same way before, and
                # the file never changed.
                config_restored = await asyncio.to_thread(
                    _roster_on_disk_has_names_of, config_manager, characters_snapshot,
                )
                if config_restored:
                    logger.warning("角色回滚：名册没能重写，但磁盘上本来就是原来的内容: %s", exc)
                else:
                    rollback_errors.append(f"characters restore failed: {exc}")
        if files_changed:
            try:
                if config_restored:
                    await asyncio.to_thread(
                        _take_back_moved_paths, memory_snapshot_records, moved_paths,
                    )
                await asyncio.to_thread(
                    _restore_snapshot_paths, memory_snapshot_records,
                )
            except Exception as exc:
                restore_error = f"memory restore failed: {exc}"
                rollback_errors.append(restore_error)
        if files_changed and not restore_error and config_restored:
            # Last: until every original is back, what the operation created
            # may be the better copy.
            try:
                await asyncio.to_thread(
                    _remove_snapshot_additions, memory_snapshot_records,
                )
            except Exception as exc:
                rollback_errors.append(f"cleanup after memory restore failed: {exc}")
        if config_restored:
            # The name is back in characters.json, so it is a LIVE identity again.
            # The delete path retired it in every sidecar store before removing
            # anything, and this restore goes through save_characters rather than
            # the activation helper, so nothing else lifts that retirement: a
            # character that had no memory directory yet would keep dropping its
            # startup greeting and anti-repeat decisions until a restart, because
            # a retired name never creates its directory.
            #
            # Scoped to names the caller says it actually restored, and only on the
            # branch where the restore SUCCEEDED -- lifting retirement for a name
            # that is genuinely gone would reinstate the orphan-directory
            # resurrection the retirement exists to prevent.
            evict_character_runtime_caches(*restored_live_character_names)
            # The mirror: a name the operation made live, and the rollback un-made.
            # A rename target was evicted (lifting any retirement an earlier delete
            # of that same name installed); once the rename is undone it is not a
            # live identity, so it goes back to retired or a late flush recreates its
            # directory for a character that does not exist.
            retire_character_runtime_caches(*reretired_absent_character_names)
    finally:
        unfence_character_runtime_writes(*fenced_names)

    # Before the journal can be given up below: no launch would undo it then.
    tombstone_errors: list[str] = []
    if tombstone_snapshot is not None:
        try:
            await asyncio.to_thread(
                config_manager.save_character_tombstones_state, tombstone_snapshot
            )
        except Exception as exc:
            tombstone_errors.append(f"tombstones restore failed: {exc}")

    if restore_error and journal is not None:
        # The only whole copy left: leaving the journal would delete it.
        leftovers = await asyncio.to_thread(
            _find_leftovers_under_freed_names, memory_snapshot_records, moved_paths,
        ) if config_restored else []
        kept = await asyncio.to_thread(journal.keep_backups, restore_error, leftovers)
        rollback_errors.append(f"backups kept in {kept}")

    if recent_rename_result is not None:
        try:
            await asyncio.to_thread(
                rollback_character_recent_rename, recent_rename_result,
            )
        except Exception as exc:
            rollback_errors.append(f"recent rename rollback failed: {exc}")
    elif recent_delete_result is not None:
        try:
            await asyncio.to_thread(
                rollback_character_recent_delete, recent_delete_result,
            )
        except Exception as exc:
            rollback_errors.append(f"recent delete rollback failed: {exc}")
    release_character_recent_transaction(recent_transaction)
    # Replay only once the character's files and roster have been restored.
    # Tombstone and runtime initialization errors still belong in the diagnostic.
    memory_restored = not rollback_errors
    rollback_errors.extend(tombstone_errors)

    try:
        initialize_character_data = get_initialize_character_data()
        await initialize_character_data()
    except Exception as exc:
        rollback_errors.append(f"initialize_character_data failed: {exc}")

    try:
        reload_notified = await notify_memory_server_reload(
            reason=reason,
            resume_derived_task_names=resume_derived_task_names,
            release_derived_task_claims=release_derived_task_claims,
            replay_released_outbox=memory_restored and bool(release_derived_task_claims),
        )
        if not reload_notified:
            rollback_errors.append("notify_memory_server_reload failed: returned False")
    except Exception as exc:
        rollback_errors.append(f"notify_memory_server_reload failed: {exc}")

    return "; ".join(rollback_errors)


@router.get('')
async def get_characters():
    """Get character data exactly as stored.

    Edit forms load this and save the whole profile back, so a translated or
    otherwise display-only value here would overwrite what the user wrote.
    """
    _config_manager = get_config_manager()
    # Deep-copy to avoid modifying original configuration data.
    characters_data = copy.deepcopy(await _config_manager.aload_characters())
    if isinstance(characters_data.get('猫娘'), dict):
        # COMPAT(v1->v2): frontend still uses legacy flat fields; expand at the interface layer as needed.
        for cat_name, cat_data in list(characters_data['猫娘'].items()):
            if isinstance(cat_data, dict):
                characters_data['猫娘'][cat_name] = _flatten_catgirl_for_response(cat_data)

    return _json_no_store_response(characters_data)


@router.post('/catgirl/{old_name}/rename')
async def rename_catgirl(old_name: str, request: Request):
    try:
        data = await request.json()
    except Exception as e:
        logger.warning(f"解析猫娘重命名请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    new_name = data.get('new_name') if data else None
    if not new_name:
        return JSONResponse({'success': False, 'error': '新档案名不能为空'}, status_code=400)

    new_name = str(new_name).strip()
    err = _validate_profile_name(new_name)
    if err:
        return JSONResponse({'success': False, 'error': err.replace('档案名', '新档案名')}, status_code=400)

    async with character_config_mutation_lock:
        return await _rename_catgirl_serialized(old_name, new_name)


async def _aload_authoritative_characters(config_manager) -> dict:
    """Load authoritative persisted character config, pinned to runtime characters.json when available."""
    aload_characters = getattr(config_manager, "aload_characters", None)
    if not callable(aload_characters):
        raise ValueError("character_config_not_authoritative: missing aload_characters")
    accepts_authoritative = False
    accepts_path = False
    accepts_allow_missing_default = False
    try:
        params = inspect.signature(aload_characters).parameters.values()
        accepts_authoritative = any(
            param.name == "require_authoritative"
            or param.kind is inspect.Parameter.VAR_KEYWORD
            for param in params
        )
        accepts_path = any(
            param.name == "character_json_path"
            or param.kind is inspect.Parameter.VAR_KEYWORD
            for param in params
        )
        accepts_allow_missing_default = any(
            param.name == "allow_missing_default"
            or param.kind is inspect.Parameter.VAR_KEYWORD
            for param in params
        )
    except (TypeError, ValueError):
        accepts_authoritative = False
        accepts_path = False
        accepts_allow_missing_default = False

    runtime_path: str | None = None
    get_runtime_path = getattr(config_manager, "get_runtime_config_path", None)
    if callable(get_runtime_path):
        candidate = get_runtime_path("characters.json")
        if isinstance(candidate, (str, os.PathLike)):
            runtime_path = os.fspath(candidate)

    kwargs: dict[str, object] = {}
    if accepts_authoritative:
        kwargs["require_authoritative"] = True
    else:
        logger.warning(
            "[CharacterCRUD] %s.aload_characters does not accept require_authoritative; "
            "falling back to plain aload_characters()",
            type(config_manager).__name__,
        )
    if accepts_allow_missing_default:
        kwargs["allow_missing_default"] = False
    if runtime_path is not None and accepts_path:
        kwargs["character_json_path"] = runtime_path

    characters = await aload_characters(**kwargs)
    if not isinstance(characters, dict) or not isinstance(characters.get("猫娘"), dict):
        raise ValueError("character_config_not_authoritative: invalid neko registry")
    return characters


def _find_self_referential_card_symlink(
    config_manager,
    old_name: str,
    new_name: str,
    character_names=None,
) -> Path | None:
    """Return source cover/meta path if it is a symlink resolving to its own rename target."""
    card_faces_dir = getattr(config_manager, "card_faces_dir", None)
    if isinstance(card_faces_dir, (str, os.PathLike)):
        faces_root = Path(card_faces_dir)
        old_face = resolve_card_asset_path(faces_root / f"{old_name}.png", old_name, character_names)
        new_face = faces_root / f"{new_name}.png"
        if symlink_chain_reaches_path(old_face, new_face):
            return old_face
    card_face_meta_path = getattr(config_manager, "card_face_meta_path", None)
    if callable(card_face_meta_path):
        old_meta = card_face_meta_path(old_name)
        new_meta = card_face_meta_path(new_name)
        if isinstance(old_meta, (str, os.PathLike)) and isinstance(
            new_meta, (str, os.PathLike)
        ):
            old_meta_path = resolve_card_asset_path(Path(old_meta), old_name, character_names)
            if symlink_chain_reaches_path(old_meta_path, Path(new_meta)):
                return old_meta_path
    return None


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True when ``path`` is a symbolic link or a Windows directory junction."""
    try:
        if path.is_symlink():
            return True
        isjunction = getattr(os.path, "isjunction", None)
        if callable(isjunction) and isjunction(path):
            return True
        if os.name == "nt":
            lstat_result = os.lstat(path)
            file_attrs = getattr(lstat_result, "st_file_attributes", 0)
            reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            reparse_tag = getattr(lstat_result, "st_reparse_tag", 0)
            mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
            if (file_attrs & reparse_attr) and reparse_tag == mount_tag:
                return True
    except OSError:
        return False
    return False


def _find_symlinked_memory_path(
    config_manager,
    old_name: str,
    new_name: str | None = None,
) -> Path | None:
    """Return any symlinked memory root or child entry for the rename endpoints."""
    names = (old_name, new_name) if new_name and new_name != old_name else (old_name,)
    for char_name in names:
        legacy_patterns = (
            *LEGACY_CHARACTER_MEMORY_FILE_MAP,
            *LEGACY_CHARACTER_MEMORY_EXTRA_ENTRIES,
        )
        for base_dir in iter_character_memory_roots(config_manager):
            direct_root = base_dir / char_name
            if _is_symlink_or_junction(direct_root):
                return direct_root
            for pattern in legacy_patterns:
                legacy_entry = base_dir / pattern.format(name=char_name)
                if _is_symlink_or_junction(legacy_entry):
                    return legacy_entry
        for entry_path in list_character_memory_paths(config_manager, char_name):
            if _is_symlink_or_junction(entry_path):
                return entry_path
            if entry_path.is_dir():
                for root, dirnames, filenames in os.walk(entry_path, followlinks=False):
                    root_path = Path(root)
                    for child_name in (*dirnames, *filenames):
                        child_path = root_path / child_name
                        if _is_symlink_or_junction(child_path):
                            return child_path
    return None


def _find_card_asset_co_owner_sync(
    config_manager,
    character_name: str,
    asset_path: Path,
    *,
    is_meta: bool,
    existing_names=None,
) -> str | None:
    """Return another registered character name whose card asset refers to ``asset_path``."""
    if not (asset_path.exists() or asset_path.is_symlink()):
        return None
    names = (
        [str(name) for name in existing_names if isinstance(name, str) and name]
        if existing_names is not None
        else list(iter_authoritative_catgirl_names(config_manager))
    )
    faces_dir = getattr(config_manager, "card_faces_dir", None)
    meta_fn = getattr(config_manager, "card_face_meta_path", None)
    for other_name in names:
        if other_name == character_name:
            continue
        other_path: Path | None = None
        if is_meta:
            if callable(meta_fn):
                candidate = meta_fn(other_name)
                if isinstance(candidate, (str, os.PathLike)):
                    other_path = Path(candidate)
        elif isinstance(faces_dir, (str, os.PathLike)):
            other_path = Path(faces_dir) / f"{other_name}.png"
        if other_path is None:
            continue
        # Another character's asset may sit under a name differing only in case.
        # A tuple, not a set: Windows paths compare equal ignoring case, and a set
        # would drop the resolved spelling in a case-sensitive directory.
        candidates = (other_path, resolve_card_asset_path(other_path, other_name, names))
        if any(paths_refer_to_same_entry(candidate, asset_path) for candidate in candidates):
            return other_name
    return None


def _unlink_unshared_card_asset_sync(
    config_manager,
    character_name: str,
    asset_path: Path,
    *,
    is_meta: bool,
    backup_root: Path | None = None,
    snapshot_records: list[dict] | None = None,
    on_backup_planned=None,
) -> str | None:
    """Remove ``asset_path`` unless shared with another registered character.

    When ``backup_root`` and ``snapshot_records`` are provided, atomically moves
    the removed entry into ``backup_root`` (falling back to copy + unlink across
    filesystems) so rollback always restores the exact removed file or symlink.
    ``on_backup_planned(asset_path, backup_path)`` runs right before that move,
    so the caller can put the pair on disk before the asset leaves its place.
    """
    if not os.path.lexists(asset_path):
        return None
    co_owner = _find_card_asset_co_owner_sync(
        config_manager,
        character_name,
        asset_path,
        is_meta=is_meta,
    )
    if co_owner is not None:
        _remove_snapshot_record(snapshot_records, asset_path)
        return co_owner
    if asset_path.is_dir() and not asset_path.is_symlink():
        raise IsADirectoryError(
            errno.EISDIR,
            f"Refusing to remove directory at card asset path: {asset_path}",
            os.fspath(asset_path),
        )
    if backup_root is not None and snapshot_records is not None:
        label = "late_meta" if is_meta else "late_face"
        backup_path = backup_root / label / asset_path.name
        if os.path.lexists(backup_path):
            if backup_path.is_dir() and not backup_path.is_symlink():
                shutil.rmtree(backup_path)
            else:
                backup_path.unlink()
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        if on_backup_planned is not None:
            on_backup_planned(asset_path, backup_path)
        try:
            os.replace(asset_path, backup_path)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            # Across filesystems the move is a copy. It is finished and flushed
            # under another name and only then given the backup's name, so a
            # backup that exists is always whole: launch recovery puts back
            # whatever it finds under that name.
            partial_path = backup_path.with_name(f"{backup_path.name}.partial")
            _copy_path_to_backup_sync(asset_path, partial_path)
            _flush_backup_to_disk_sync(partial_path)
            os.replace(partial_path, backup_path)
            # The new name has to be on disk before the original goes: with the
            # rename lost and the removal kept there would be neither.
            _flush_backup_to_disk_sync(backup_path, up_to=backup_root)
            asset_path.unlink()
        target_key = _snapshot_target_key(asset_path)
        existing_record = next(
            (
                record
                for record in snapshot_records
                if _snapshot_target_key(record["target"]) == target_key
            ),
            None,
        )
        if existing_record is None:
            snapshot_records.append({
                "target": asset_path,
                "backup": backup_path,
            })
        else:
            existing_record["backup"] = backup_path
        return None
    asset_path.unlink()
    return None


async def _rename_catgirl_serialized(old_name: str, new_name: str, *, sync_commit=None):
    _config_manager = get_config_manager()
    session_manager = get_session_manager()
    try:
        characters = await _aload_authoritative_characters(_config_manager)
    except MaintenanceModeError:
        raise
    except Exception as exc:
        logger.warning("角色重命名前权威读取 characters.json 失败: %r", exc)
        return JSONResponse(
            {'success': False, 'error': f'无法读取角色配置，已阻止重命名: {exc}'},
            status_code=500,
        )
    if old_name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '原猫娘不存在'}, status_code=404)
    if old_name == new_name or await asyncio.to_thread(
        find_character_name_collision, _config_manager, new_name,
        exclude_names=(old_name,), existing_names=characters['猫娘'],
    ):
        return JSONResponse({'success': False, 'error': '新档案名已存在'}, status_code=400)
    shared_owner = await asyncio.to_thread(
        find_character_shared_memory_owner, _config_manager, old_name,
        existing_names=characters['猫娘'],
    )
    if shared_owner is not None:
        return JSONResponse(
            {'success': False, 'error': f'原档案的记忆存储与现有角色「{shared_owner}」共享，无法直接重命名'},
            status_code=400,
        )
    symlinked_memory_path = await asyncio.to_thread(
        _find_symlinked_memory_path, _config_manager, old_name, new_name,
    )
    if symlinked_memory_path is not None:
        return JSONResponse(
            {
                'success': False,
                'error': f'角色记忆路径「{symlinked_memory_path.name}」包含符号链接，无法安全重命名',
            },
            status_code=400,
        )
    unsafe_card_asset = await asyncio.to_thread(
        _find_self_referential_card_symlink, _config_manager, old_name, new_name,
        list(characters['猫娘'].keys()),
    )
    if unsafe_card_asset is not None:
        return JSONResponse(
            {
                'success': False,
                'error': f'角色卡面资源「{unsafe_card_asset.name}」是指向目标路径的符号链接，无法安全重命名',
            },
            status_code=400,
        )

    # If renaming the active neko, cache its WebSocket first;
    # notify only after all persistence and reload succeeds, preventing frontend switches to uncommitted state.
    is_current_catgirl = characters.get('当前猫娘') == old_name
    if is_current_catgirl:
        ensure_current_catgirl_switch_revision(old_name)  # keep the committed name visible through rollback

    # Check whether the current character has an active voice session.
    if is_current_catgirl and old_name in session_manager:
        mgr = session_manager[old_name]
        if mgr.is_active:
            # Determine voice mode from session type.
            from main_logic.omni_realtime_client import OmniRealtimeClient
            is_voice_mode = mgr.session and isinstance(mgr.session, OmniRealtimeClient)

            if is_voice_mode:
                return JSONResponse({
                    'success': False,
                    'error': '语音状态下无法修改角色名称，请先停止语音对话后再修改'
                }, status_code=400)
    if is_character_lifecycle_locked(old_name):
        # External routing (mini-games / visits / icebreaker) or a concurrent mutation barrier owns this character,
        # or visit background writes still use its name (finalization, summaries, memory erasure): renaming would leave
        # writes under the old name (OD-13).
        return JSONResponse({'success': False, 'error_code': EXTERNAL_ROUTE_ACTIVE,
                             'error': _character_lifecycle_lock_error_message((old_name,), '修改名称')}, status_code=400)
    # No await since the check above: hold explicit CHARACTER_MUTATION lease barriers so no new visit / mini-game
    # may start for either name before the transaction finishes.
    try:
        mutation_barriers = _acquire_character_mutation_barriers(
            old_name, new_name, owner_id="rename_catgirl"
        )
    except TakeoverConflictError as exc:
        return JSONResponse({'success': False, 'error_code': EXTERNAL_ROUTE_ACTIVE,
                             'error': _character_lifecycle_lock_error_message(
                                 (old_name, new_name), '修改名称', blocking_kind=exc.blocking_kind
                             )}, status_code=400)
    try:
        from main_routers.visit_router import character_hooks as visit_hooks

        refusal = await _visit_name_refusal(_config_manager, new_name, "新档案名")
        if refusal is not None:
            return refusal
        # Migrate visit data with rename: record pending_rename first, then migrate or withdraw according to actual committed configuration names.
        try:
            visit_marker = await visit_hooks.begin_rename(
                _config_manager, characters, old_name, new_name, get_character_uid(characters['猫娘'][old_name]),
            )
        except Exception as exc:
            logger.warning("改名前写串门迁移标记失败，已阻止改名: %s -> %s: %r", old_name, new_name, exc)
            ambiguous = getattr(exc, "ambiguous", ())
            if ambiguous:
                return _visit_name_ambiguous_refusal(*ambiguous)
            return _visit_busy_refusal()
        visit_settled = True
        settle_cancelled = False
        try:
            result = await _rename_catgirl_transaction(
                _config_manager, session_manager, characters, old_name, new_name, is_current_catgirl,
                sync_commit=sync_commit,
            )
        finally:
            if visit_marker is not None:
                visit_settled, settle_cancelled = await _await_coroutine_to_completion(
                    visit_hooks.settle_rename(_config_manager, visit_marker),
                )
        if not visit_settled and isinstance(result, dict) and result.get("success"):
            # Rename committed but visit migration incomplete: retain marker for startup reconciliation.
            result["partial_success"] = True
            result["visit_data_migration_pending"] = True
        if settle_cancelled:
            # Cancellation during finalization: marker handling finished; propagate cancellation normally, like other cleanup calls.
            raise asyncio.CancelledError
        return result
    finally:
        _release_character_mutation_barriers(mutation_barriers)


# Chat sync's confirmed remote rename (services layer) reuses this exact
# transaction. The lambda looks the function up on every call, so patches of
# _rename_catgirl_serialized reach chat sync and reload(crud) just reinstalls.
_chat_sync_host.install_rename_transaction(
    rename_character=lambda old_name, new_name, *, sync_commit=None: _rename_catgirl_serialized(
        old_name, new_name, sync_commit=sync_commit,
    ),
)


def _visit_busy_refusal():
    """409 ``VISIT_DATA_BUSY`` while visit data of an earlier rename / delete can still settle."""
    message = (
        "Visit data under this name is still being sorted out (a character with this name was just "
        "deleted or renamed). Please try again later."
    )
    return JSONResponse(
        {
            'success': False,
            'error_code': VISIT_DATA_BUSY,
            'error': message,
            'message': message,
            'message_key': 'character.visitDataBusy',
            'message_params': {},
        },
        status_code=409,
    )


def _visit_name_ambiguous_refusal(first: str, second: str):
    """409 ``VISIT_DATA_AMBIGUOUS`` naming the two characters whose rename cannot be settled."""
    message = (
        f'An unfinished rename between "{first}" and "{second}" left their visit data impossible to '
        "separate automatically. Delete one of the two characters, then try again."
    )
    return JSONResponse(
        {
            'success': False,
            'error_code': VISIT_DATA_AMBIGUOUS,
            'error': message,
            'message': message,
            'message_key': 'character.visitDataAmbiguous',
            'message_params': {'first': first, 'second': second},
        },
        status_code=409,
    )


async def _visit_name_refusal(config_manager, name: str, _label: str = ""):
    """409 while ``name`` is held by a pending retirement or rename of the visit data (design OD-13).

    A rename that can never be settled answers ``VISIT_DATA_AMBIGUOUS`` with
    the two character names so the user knows to delete one of them; a
    pending retirement or reconcilable rename answers ``VISIT_DATA_BUSY``.
    The frontend translates ``message_key`` / ``message_params``; the English
    ``error`` / ``message`` are fallbacks.
    """
    from main_routers.visit_router import character_hooks as visit_hooks

    blocked = await visit_hooks.name_block_reason(config_manager, name)
    if blocked is None:
        return None
    reason, names = blocked
    if reason == visit_hooks.NAME_AMBIGUOUS:
        return _visit_name_ambiguous_refusal(*names)
    return _visit_busy_refusal()


async def _rename_catgirl_transaction(
    _config_manager, session_manager, characters, old_name: str, new_name: str, is_current_catgirl: bool,
    *, sync_commit=None,
):
    rename_notification_sockets = (
        [manager.websocket for manager in session_manager.values() if getattr(manager, "websocket", None)]
        if is_current_catgirl else []
    )
    switch_revision = 0

    async def notify_committed_rename():
        if not (memory_server_reloaded and switch_revision):
            return
        # Keep sockets captured before the rename (the old-role manager can be
        # removed), but also include current manager sockets so pages that
        # reconnect while finalize is in flight receive the same committed
        # revision. Deduplicate by object identity.
        sockets = []
        seen_socket_ids = set()
        current_sockets = [
            manager.websocket for manager in session_manager.values()
            if getattr(manager, "websocket", None)
        ]
        for socket in [*rename_notification_sockets, *current_sockets]:
            socket_id = id(socket)
            if socket_id in seen_socket_ids:
                continue
            seen_socket_ids.add(socket_id)
            sockets.append(socket)
        if not sockets:
            return
        frame = json.dumps(WsEventType.CATGIRL_SWITCHED.frame(
            new_catgirl=new_name, old_catgirl=old_name, switch_revision=switch_revision,
        ))
        await asyncio.gather(
            *(asyncio.wait_for(socket.send_text(frame), timeout=1) for socket in sockets),
            return_exceptions=True,
        )

    assert_cloudsave_writable(
        _config_manager,
        operation="rename",
        target=f"characters/{old_name} -> {new_name}",
    )

    characters_snapshot = copy.deepcopy(characters)
    renamed_character_id = str(
        get_reserved(
            characters["猫娘"][old_name],
            "character_id",
            default="",
        )
        or ""
    ).strip()
    numeric_theater_root = theater_root(_config_manager)
    numeric_session_index_path = (
        numeric_theater_root / "numeric_v2" / "story_sessions.json"
    )
    numeric_archive_store = NumericV2ArchiveStore(numeric_theater_root)
    try:
        # Off the event loop: the global character lock is held here.
        (
            numeric_session_targets,
            numeric_public_archive_targets,
            numeric_receipt_targets,
        ) = await _scan_numeric_v2_character_scope_repairing(
            numeric_theater_root,
            character_id=renamed_character_id,
            legacy_catgirl_name=old_name,
            config_manager=_config_manager,
        )
    except (OSError, NumericV2StoreError, NumericV2ArchiveError) as exc:
        logger.exception("重命名角色 Numeric v2 预检失败: %s -> %s", old_name, new_name)
        return _numeric_v2_preflight_failure_response(
            exc, numeric_theater_root, "重命名角色预检失败",
        )
    # Include cover files in the snapshot so failed migration can roll back.
    # The source may sit under a name differing only in case (YUI.png for Yui).
    _roster_names = list(characters['猫娘'].keys())
    old_face = await asyncio.to_thread(card_face_path, _config_manager, old_name, _roster_names)
    new_face = _config_manager.card_faces_dir / f"{new_name}.png"
    old_meta = await asyncio.to_thread(card_meta_path, _config_manager, old_name, _roster_names)
    new_meta = _config_manager.card_face_meta_path(new_name)
    memory_root = Path(_config_manager.memory_dir)
    moved_paths = (
        (memory_root / old_name, memory_root / new_name),
        (old_face, new_face),
        (old_meta, new_meta),
    )

    def _snapshot_rename_paths_sync(backup_root: Path):
        # Release can flush the first accepted batch and create the source
        # directory or a legacy recent file. Enumerate under the recent locks.
        targets = [
            *list_character_memory_paths(_config_manager, old_name),
            *list_character_memory_paths(_config_manager, new_name),
            Path(_config_manager.memory_dir) / new_name,
            *numeric_session_targets,
            *numeric_public_archive_targets,
            *numeric_receipt_targets,
            numeric_session_index_path,
            old_face, new_face, old_meta, new_meta,
        ]
        return _snapshot_existing_paths(targets, backup_root)

    memory_server_reloaded = False
    memory_rename_result = None
    recent_transaction = None
    memory_snapshot_records = []
    # Empty until the storage op that actually retires them has returned. The
    # rollback block is shared with failures from well before that point, and
    # evicting there is not a harmless no-op: it pops the cache and advances the
    # sequence fence, destroying a concurrently recorded decision instead of
    # delaying it.
    retired_names: tuple[str, ...] = ()
    reretire_names: tuple[str, ...] = ()
    characters_save_attempted = False
    rename_committed = False
    released_memory_handle = False
    release_claim_token = create_derived_task_claim_token()

    journal = _create_character_operation_backup_dir(_config_manager, "neko-rename-character-")
    with journal as temp_dir:
        try:
            released_memory_handle, release_cancelled = (
                await _await_coroutine_to_completion(
                    release_memory_server_character(
                        old_name,
                        reason=f"角色重命名前释放 SQLite 句柄: {old_name} -> {new_name}",
                        hold_derived_task_admission=True,
                        derived_task_claim_token=release_claim_token,
                        flush_recent_pending=True,
                    )
                )
            )
            if release_cancelled:
                raise asyncio.CancelledError
            if not released_memory_handle:
                resume_error, resume_cancelled = (
                    await _await_coroutine_to_completion(
                        _resume_released_character_admission(
                            old_name,
                            release_claim_token,
                            reason=f"角色重命名 release 失败补偿: {old_name} -> {new_name}",
                        )
                    )
                )
                if resume_cancelled:
                    raise asyncio.CancelledError
                logger.warning(
                    "角色重命名前释放记忆服务器句柄失败，已阻止重命名: %s -> %s%s",
                    old_name,
                    new_name,
                    f"；补偿失败: {resume_error}" if resume_error else "",
                )
                error_message = "释放角色记忆句柄失败，已阻止重命名，请稍后重试"
                if resume_error:
                    error_message = f"{error_message}; {resume_error}"
                return JSONResponse(
                    {
                        "success": False,
                        "code": "MEMORY_SERVER_RELEASE_FAILED",
                        "error": error_message,
                        "memory_server_released": False,
                    },
                    status_code=503,
                )

            recent_transaction, acquire_cancelled = await _await_thread_call_to_completion(
                begin_character_recent_transaction,
                _config_manager,
                old_name,
                new_name,
            )
            if acquire_cancelled:
                raise asyncio.CancelledError

            memory_snapshot_records, snapshot_cancelled = await _await_thread_call_to_completion(
                _snapshot_rename_paths_sync, Path(temp_dir),
            )
            if snapshot_cancelled:
                raise asyncio.CancelledError

            # The intent goes to disk before the first destructive step: a
            # process that dies from here on is finished or undone at launch.
            await _await_thread_mutation(
                journal.begin,
                OPERATION_RENAME,
                memory_snapshot_records,
                old_name=old_name,
                new_name=new_name,
                roster=characters_snapshot["猫娘"],
                character_id=renamed_character_id,
                card_sources={"face": old_face.name, "meta": old_meta.name},
            )

            # to_thread: recent.json reads/writes in rename acquire file locks, never on the event-loop
            # thread (symmetric call in main_routers/memory_router/recent_files.py).
            if sync_commit is None:
                memory_rename_result, rename_cancelled = await _await_thread_call_to_completion(
                    rename_character_memory_storage,
                    _config_manager,
                    old_name,
                    new_name,
                    keep_recent_locks=True,
                    recent_transaction=recent_transaction,
                )
            else:
                # A sync rename retains the existing rollback transaction but
                # fences each durable mutation by its captured login/consent.
                memory_rename_result, rename_cancelled = await _await_coroutine_to_completion(
                    sync_commit(rename_character_memory_storage, _config_manager, old_name, new_name,
                                keep_recent_locks=True, recent_transaction=recent_transaction)
                )
            if rename_cancelled:
                raise asyncio.CancelledError
            retired_names = (old_name,)
            # The storage op also EVICTED the target name, lifting any retirement
            # a previous delete of that same name had installed. A rolled-back
            # rename leaves that name not-live again -- the rename never happened
            # and a target must be free to begin with -- so it has to go back to
            # retired, or a late flush recreates memory/<new_name>/ for an
            # identity that does not exist.
            reretire_names = (new_name,)
            await _await_thread_mutation(journal.advance, "memory_renamed")

            # Rename the authoritative character source.
            retain_profile(characters['猫娘'][old_name])
            characters['猫娘'][new_name] = characters['猫娘'].pop(old_name)
            _append_profile_rename_event(characters['猫娘'][new_name], old_name, new_name)
            # Update the current neko too if it is the renamed character.
            if is_current_catgirl:
                characters['当前猫娘'] = new_name
            characters_save_attempted = True
            if sync_commit is None:
                await _await_thread_mutation(_config_manager.save_characters, characters)
            else:
                _, save_cancelled = await _await_coroutine_to_completion(
                    sync_commit(_config_manager.save_characters, characters)
                )
                if save_cancelled:
                    raise asyncio.CancelledError
            await _await_thread_mutation(journal.advance, "config_saved")

            await update_numeric_v2_character_bindings(
                numeric_theater_root,
                character_id=renamed_character_id,
                legacy_catgirl_name=old_name,
                catgirl_binding=numeric_v2_catgirl_binding(
                    _config_manager,
                    new_name,
                ),
            )
            # Legacy cold archives / completion receipts may lack character_id; migrate them with Sessions,
            # or renamed archives become unlistable and outstanding completion receipts unconsumable.
            await asyncio.to_thread(
                numeric_archive_store.update_character_binding,
                character_id=renamed_character_id,
                legacy_catgirl_name=old_name,
                catgirl_name=new_name,
            )
            await _await_thread_mutation(journal.advance, "theater_rebound")

            # Fast path: remove the old name and start one neko slot with the new name.
            # Equivalent to delete old + add new, without traversing the other N-1 characters.
            remove_one_catgirl = get_remove_one_catgirl()
            init_one_catgirl = get_init_one_catgirl()
            await remove_one_catgirl(old_name)
            await init_one_catgirl(new_name, is_new=True)

            # Migrate cover PNG and sidecar JSON within the same transaction.
            from datetime import datetime as _dt
            _ts = _dt.now().strftime('%Y%m%d%H%M%S')
            backup_face = _config_manager.card_faces_dir / f"{new_name}.png.conflict-{_ts}.bak"
            face_outcome = await _await_thread_mutation(
                _migrate_renamed_card_file_sync, old_face, new_face, backup_face,
            )
            if face_outcome == "backup_and_rename":
                logger.info(f"[重命名卡面] 冲突备份: {new_face} -> {backup_face}")
            if face_outcome != "none":
                logger.info(f"[重命名卡面] 已迁移: {old_face} -> {new_face}")

            backup_meta = _config_manager.card_face_meta_path(f"{new_name}.conflict-{_ts}.bak")
            meta_outcome = await _await_thread_mutation(
                _migrate_renamed_card_file_sync, old_meta, new_meta, backup_meta,
            )
            if meta_outcome == "backup_and_rename":
                logger.info(f"[重命名卡面元数据] 冲突备份: {new_meta} -> {backup_meta}")
            if meta_outcome != "none":
                logger.info(f"[重命名卡面元数据] 已迁移: {old_meta} -> {new_meta}")
            await _await_thread_mutation(journal.advance, "cards_migrated")

            memory_server_reloaded = await notify_memory_server_reload(
                reason=f"角色重命名: {old_name} -> {new_name}",
                resume_derived_task_names=(new_name,),
            )
            if not memory_server_reloaded:
                # Rolled back below like every other failure, where a
                # cancellation cannot cut the rollback short and start a
                # second one next to it.
                raise RuntimeError("notify_memory_server_reload returned False")

            if sync_commit is not None:
                # A pause/logout during awaited reload or asset migration must
                # roll back before this existing transaction becomes committed.
                _, guard_cancelled = await _await_coroutine_to_completion(sync_commit(lambda: None))
                if guard_cancelled:
                    raise asyncio.CancelledError
            rename_committed = True
            _, finalize_cancelled = await _await_thread_call_to_completion(
                finalize_character_recent_rename, memory_rename_result,
            )
            if is_current_catgirl:
                switch_revision = _advance_current_catgirl_switch_revision(new_name)
            # The rename can still roll back after the earlier config reload.
            # Resume the moved ledger only after committing and releasing its file locks.
            _, replay_cancelled = await _await_coroutine_to_completion(
                notify_memory_server_outbox_replay(new_name),
            )
            # Placement is load-bearing: AFTER every step that can enter the
            # MaintenanceModeError / Exception rollback handlers above (so any
            # rolled-back rename keeps old_name's theater lease and tombstone
            # state intact), BEFORE propagating deferred cancellation (which
            # does not roll back once rename_committed is True), and still
            # inside the CHARACTER_MUTATION barrier so an open theater window
            # keeps its claim under new_name (including A -> B -> A rename-back).
            get_takeover_lease_registry().release_character_theater_leases(
                old_name, renamed_to=new_name
            )
            if finalize_cancelled or replay_cancelled:
                raise asyncio.CancelledError

        except asyncio.CancelledError:
            if rename_committed:
                if memory_rename_result is not None:
                    release_character_recent_transaction(
                        memory_rename_result.get("_recent_rename_transaction"),
                    )
                if is_current_catgirl and switch_revision:
                    # The rename is already durable and publicly ordered. Finish
                    # delivery of that committed authority before propagating
                    # caller cancellation; never roll a committed rename back.
                    try:
                        await _await_cleanup_to_completion(notify_committed_rename())
                    except (Exception, asyncio.CancelledError):
                        logger.exception(
                            "Failed to notify committed rename before propagating cancellation: %s -> %s",
                            old_name, new_name,
                        )
            else:
                await _await_cleanup_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        recent_rename_result=memory_rename_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            old_name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        reretired_absent_character_names=reretire_names,
                        moved_paths=moved_paths,
                        fenced_character_names=(old_name, new_name),
                        journal=journal,
                        reason=f"任务取消：角色重命名回滚 {old_name} -> {new_name}",
                    )
                )
            raise
        except MaintenanceModeError as exc:
            rollback_error, rollback_cancelled = (
                await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        recent_rename_result=memory_rename_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            old_name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        reretired_absent_character_names=reretire_names,
                        moved_paths=moved_paths,
                        fenced_character_names=(old_name, new_name),
                        journal=journal,
                        reason=f"维护模式：角色重命名回滚 {old_name} -> {new_name}",
                    )
                )
            )
            if rollback_cancelled:
                raise asyncio.CancelledError
            if rollback_error:
                raise exc from RuntimeError(rollback_error)
            raise
        except Exception as exc:
            rollback_error, rollback_cancelled = (
                await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        recent_rename_result=memory_rename_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            old_name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        reretired_absent_character_names=reretire_names,
                        moved_paths=moved_paths,
                        fenced_character_names=(old_name, new_name),
                        journal=journal,
                        reason=f"角色重命名回滚: {old_name} -> {new_name}",
                    )
                )
            )
            if rollback_cancelled:
                raise asyncio.CancelledError
            logger.exception("重命名角色失败，已尝试回滚: %s -> %s", old_name, new_name)
            error_message = f"重命名角色失败: {exc}"
            if rollback_error:
                error_message = f"{error_message}; 回滚失败: {rollback_error}"
            return JSONResponse({"success": False, "error": error_message}, status_code=500)
        finally:
            release_character_recent_transaction(recent_transaction)

        # Still inside the journal: a process that dies here leaves the marker,
        # and the launch that completes the rename moves the greeting state.
        pending_rename_ok = True
        pending_rename_error = ""
        try:
            await rename_new_character_greeting_pending(_config_manager, old_name, new_name)
        except Exception as exc:
            pending_rename_ok = False
            pending_rename_error = str(exc)
            logger.exception("rename new character greeting pending failed: %s -> %s", old_name, new_name)

    # Notify all open character pages only after the rename is durable. This
    # matches ordinary switch/delete delivery so every page advances the same
    # revision high-water instead of waiting for a later poll.
    if memory_server_reloaded and switch_revision:
        try:
            _, notify_cancelled = await _await_coroutine_to_completion(notify_committed_rename())
            logger.info("已广播角色重命名通知: %s -> %s", old_name, new_name)
            if notify_cancelled:
                raise asyncio.CancelledError
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"发送重命名通知 {old_name} -> {new_name} 失败: {e}")

    result = {
        "success": True,
        "memory_renamed": True,
        "memory_server_reloaded": memory_server_reloaded,
    }
    if role_runtime_enabled():
        # A non-default role has no global switch revision, but its pinned window
        # still needs the committed rename of this exact character.
        uid = get_character_uid(characters['猫娘'][new_name])
        if uid:
            result["renamed_role"] = {
                "old_catgirl": old_name, "new_catgirl": new_name,
                "character_uid": uid, "switch_revision": switch_revision,
            }
    if not pending_rename_ok:
        result["partial_success"] = True
        result["pending_rename_ok"] = False
        result["pending_rename_failed"] = True
        result["pending_rename_error"] = pending_rename_error
    return result


async def current_catgirl_switch_snapshot(config_manager):
    """Read the current identity and its ordering evidence as one snapshot."""
    async with character_config_mutation_lock:
        characters = await config_manager.aload_characters()
        current_catgirl = characters.get('当前猫娘', '')
        return current_catgirl, ensure_current_catgirl_switch_revision(current_catgirl)


@router.get('/current_catgirl')
async def get_current_catgirl():
    """Get the name of the currently active neko."""
    current_catgirl, switch_revision = await current_catgirl_switch_snapshot(get_config_manager())
    return _json_no_store_response({
        'current_catgirl': current_catgirl,
        'switch_revision': switch_revision,
    })


@router.post('/current_catgirl')
async def set_current_catgirl(request: Request):
    """Set the currently active neko."""
    data = await request.json()
    catgirl_name = data.get('catgirl_name', '') if data else ''

    if not catgirl_name:
        return JSONResponse({'success': False, 'error': '猫娘名称不能为空'}, status_code=400)
    if _validate_existing_character_path_name(catgirl_name):
        return JSONResponse({'success': False, 'error': '猫娘名称无效'}, status_code=400)

    _config_manager = get_config_manager()
    session_manager = get_session_manager()
    characters = await _config_manager.aload_characters()
    if catgirl_name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '指定的猫娘不存在'}, status_code=404)

    # Numeric v2 recovers independently by immutable character_id; switching publishes current configuration only,
    # without ending or deleting other characters' script progress.
    # Current-character publication shares the lifecycle lock with theater commits, preventing switches bypassing precommit revalidation.
    async with character_config_mutation_lock:
        # Waiting for the lock can queue multiple card switches. Read both the
        # outgoing character and its voice state from the configuration we publish.
        latest_characters = await _config_manager.aload_characters()
        if catgirl_name not in latest_characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '指定的猫娘不存在'}, status_code=404)
        old_catgirl = latest_characters.get('当前猫娘', '')
        if old_catgirl and _is_current_catgirl_voice_session_starting(old_catgirl, latest_characters, session_manager):
            return JSONResponse({
                'success': False,
                'code': 'VOICE_SESSION_STARTING',
                'error': '语音会话正在启动，请稍后再切换角色',
                'retryable': True,
            }, status_code=409)
        if old_catgirl and old_catgirl in session_manager:
            mgr = session_manager[old_catgirl]
            if mgr.is_active:
                from main_logic.omni_realtime_client import OmniRealtimeClient
                if mgr.session and isinstance(mgr.session, OmniRealtimeClient):
                    return JSONResponse({
                        'success': False,
                        'error': '语音状态下无法切换角色，请先停止语音对话后再切换'
                    }, status_code=400)
        ensure_current_catgirl_switch_revision(old_catgirl)
        latest_characters['当前猫娘'] = catgirl_name
        protect_model_selection(latest_characters['猫娘'][catgirl_name])
        await _config_manager.asave_characters(latest_characters)
        switch_revision = _advance_current_catgirl_switch_revision(catgirl_name)
    # Fast path: switching changes only 当前猫娘; per-k prompt / voice_id / thread remain unchanged,
    # requiring only refreshed globals. With 20 nekos this reduces O(N) to O(1).
    # Disk config and switch_revision are already committed above; runtime refresh or cleanup
    # failures must not abort the catgirl_switched broadcast with HTTP 500.
    runtime_refresh_failed = False
    switch_current_catgirl_fast = get_switch_current_catgirl_fast()
    try:
        await switch_current_catgirl_fast()
    except Exception as exc:
        runtime_refresh_failed = True
        logger.warning(
            "Character switch runtime refresh failed after commit: old=%s new=%s err=%s",
            old_catgirl,
            catgirl_name,
            exc,
            exc_info=True,
        )

    # Character-card switches reuse the same frontend paw panel and global tool-service state.
    # Reset old state first so the new card cannot inherit the previous card's toggles on refresh.
    # Agent disable is best-effort (the tool server may not be running), so failures here are
    # logged without setting runtime_refresh_failed or aborting the catgirl_switched broadcast.
    if old_catgirl != catgirl_name:
        try:
            await force_disable_agent_for_character_switch(catgirl_name, old_catgirl)
        except Exception as exc:
            logger.warning(
                "Character switch agent disable failed after commit: old=%s new=%s err=%s",
                old_catgirl,
                catgirl_name,
                exc,
                exc_info=True,
            )

    # B8: if the previous character had an active external route (game),
    # finalize it immediately. Otherwise the heartbeat-based timeout (10-60s)
    # would leave a stale ``OmniOfflineClient`` consuming route events under
    # the outgoing character's name and keep the SessionManager takeover
    # muting the incoming character's ordinary chat output. Each kind only
    # waits for its own state flip, not for its whole exit flow.
    if old_catgirl and old_catgirl != catgirl_name:
        try:
            # Importing game_router registers the ``game`` kind.
            from main_routers import game_router  # noqa: F401
            from utils.external_route_registry import finalize_external_routes_for_character
            finalized = await finalize_external_routes_for_character(old_catgirl)
            if finalized:
                logger.info(
                    "角色切换：已收尾 %d 个旧角色 %s 的外部路由",
                    finalized,
                    old_catgirl,
                )
        except Exception as exc:
            # Swallow — character switch must not fail because of
            # route cleanup; the heartbeat sweep will eventually
            # clean up if this hook misses.
            logger.warning("角色切换外部路由收尾失败: lanlan=%s err=%s", old_catgirl, exc)

    # Notify all connected clients through WebSockets.
    # Use session_manager's websocket, ensuring it has been set.
    notification_count = 0
    logger.info(f"开始通知WebSocket客户端：猫娘从 {old_catgirl} 切换到 {catgirl_name}")

    message = json.dumps(WsEventType.CATGIRL_SWITCHED.frame(
        new_catgirl=catgirl_name,
        old_catgirl=old_catgirl,
        switch_revision=switch_revision,
    ))

    # Notify all session_managers concurrently: send_text calls are independent and failures clear only that manager's ws;
    # sequential delivery lets one slow/stuck websocket delay later notifications.
    snapshot = list(session_manager.items())
    for character_name, mgr in snapshot:
        logger.info(f"检查 {character_name} 的WebSocket: websocket存在={mgr.websocket is not None}")

    async def _notify_one(character_name, mgr):
        ws = mgr.websocket
        if not ws:
            return False
        try:
            await ws.send_text(message)
            logger.info(f"✅ 已通过WebSocket通知 {character_name} 的连接：猫娘已从 {old_catgirl} 切换到 {catgirl_name}")
            return True
        except Exception as e:
            logger.warning(f"❌ 通知 {character_name} 的连接失败: {e}")
            # Failed sends may indicate disconnection; clear the websocket reference.
            if mgr.websocket == ws:
                mgr.websocket = None
            return False

    _notify_results = await asyncio.gather(
        *(_notify_one(n, m) for n, m in snapshot),
        return_exceptions=True,
    )
    notification_count = sum(1 for r in _notify_results if r is True)

    if notification_count > 0:
        logger.info(f"✅ 已通过WebSocket通知 {notification_count} 个连接的客户端：猫娘已从 {old_catgirl} 切换到 {catgirl_name}")
    else:
        logger.warning("⚠️ 没有找到任何活跃的WebSocket连接来通知猫娘切换")
        logger.warning("提示：请确保前端页面已打开并建立了WebSocket连接，且已调用start_session")

    response_payload = {"success": True, "switch_revision": switch_revision}
    if runtime_refresh_failed:
        response_payload["runtime_refresh_failed"] = True
    return response_payload


@router.post('/reload')
async def reload_character_config():
    """Reload the character config (hot reload)."""
    try:
        initialize_character_data = get_initialize_character_data()
        await initialize_character_data()
        return {"success": True, "message": "角色配置已重新加载"}
    except Exception as e:
        logger.error(f"重新加载角色配置失败: {e}")
        return JSONResponse(
            {'success': False, 'error': f'重新加载失败: {str(e)}'},
            status_code=500
        )


@router.post('/master')
async def update_master(request: Request):
    try:
        data = await request.json()
    except Exception as e:
        logger.warning(f"解析主人更新请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({'success': False, 'error': '请求体必须是JSON对象'}, status_code=400)
    _config_manager = get_config_manager()
    initialize_character_data = get_initialize_character_data()
    async with character_config_mutation_lock:
        characters = await _config_manager.aload_characters()
        previous_master = characters.get('主人') if isinstance(characters.get('主人'), dict) else {}
        previous_profile_name = ""
        if isinstance(previous_master, dict):
            previous_profile_name = str(previous_master.get('档案名') or '').strip()
        requested_profile_name = str(data.get('档案名') or '').strip()
        profile_name = previous_profile_name or requested_profile_name
        renamed_via_body_fallback = False
        if (
            previous_profile_name
            and requested_profile_name
            and requested_profile_name != previous_profile_name
            and _profile_name_contains_path_separator(previous_profile_name)
        ):
            profile_name = requested_profile_name
            renamed_via_body_fallback = True
        err = _validate_profile_name(
            profile_name,
            allow_reserved_route=bool(previous_profile_name and not renamed_via_body_fallback),
        )
        if err:
            return JSONResponse({'success': False, 'error': err}, status_code=400)
        next_master = {
            k: v
            for k, v in data.items()
            if v and k not in CHARACTER_RESERVED_FIELD_SET and k != '档案名'
        }
        next_master['档案名'] = profile_name
        if isinstance(previous_master, dict) and isinstance(previous_master.get('_reserved'), dict):
            next_master['_reserved'] = copy.deepcopy(previous_master['_reserved'])
        if renamed_via_body_fallback:
            _append_profile_rename_event(next_master, previous_profile_name, profile_name)
        characters['主人'] = next_master
        _, cancelled = await await_completion_with_cancel(_config_manager.asave_characters(characters))
    # An avatar nobody chose follows the gender field, so chat pages read it again when that changes.
    # Told before the reload: a request cancelled during it would otherwise leave them on the old one.
    if get_character_gender_kind(next_master) != get_character_gender_kind(previous_master):
        _, notify_cancelled = await await_completion_with_cancel(broadcast_user_avatar_changed(""))
        cancelled = cancelled or notify_cancelled
    # Automatically reload configuration.
    try:
        await await_retirement(initialize_character_data())
    except Exception as exc:
        if cancelled:
            logger.warning("取消后重载主人配置失败: %s", exc, exc_info=exc)
            raise asyncio.CancelledError from exc
        raise
    if cancelled:
        raise asyncio.CancelledError
    return {"success": True}


@router.post('/master/{old_name}/rename')
async def rename_master(old_name: str, request: Request):
    """Rename the master profile."""
    _config_manager = get_config_manager()
    try:
        data = await request.json()
    except Exception as e:
        logger.warning(f"解析主人重命名请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    new_name = data.get('new_name') if data else None
    if not new_name:
        return JSONResponse({'success': False, 'error': '新档案名不能为空'}, status_code=400)

    new_name = str(new_name).strip()
    err = _validate_profile_name(new_name)
    if err:
        return JSONResponse({'success': False, 'error': err.replace('档案名', '新档案名')}, status_code=400)

    async with _ugc_sync_lock:
        characters = await _config_manager.aload_characters()
        if '主人' not in characters or not characters['主人']:
            return JSONResponse({'success': False, 'error': '我的档案不存在'}, status_code=404)

        current_master = characters['主人'].get('档案名', '')
        if current_master != old_name:
            return JSONResponse({'success': False, 'error': '原档案名不匹配'}, status_code=400)

        characters['主人']['档案名'] = new_name
        _append_profile_rename_event(characters['主人'], old_name, new_name)
        await _config_manager.asave_characters(characters)

    try:
        initialize_character_data = get_initialize_character_data()
        await initialize_character_data()
    except Exception as e:
        logger.error(f"重命名后重新加载配置失败: {e}")
        return JSONResponse({
            'success': True,
            'partial_success': True,
            'renamed': True,
            'reload_error': str(e)
        }, status_code=200)

    return {"success": True}


@router.post('/catgirl')
async def add_catgirl(request: Request):
    try:
        raw_data = await request.json()
    except Exception as e:
        logger.warning(f"解析添加猫娘请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    if not raw_data:
        return JSONResponse({'success': False, 'error': '档案名为必填项'}, status_code=400)

    profile_name = raw_data.get('档案名')
    err = _validate_profile_name(profile_name)
    if err:
        return JSONResponse({'success': False, 'error': err}, status_code=400)
    data = _filter_mutable_catgirl_fields(raw_data)
    requested_field_order = _extract_catgirl_field_order_payload(raw_data)
    data['档案名'] = str(profile_name).strip()

    requested_name = data['档案名']
    _config_manager = get_config_manager()
    async with character_config_mutation_lock:
        characters = await _config_manager.aload_characters()
        key = await asyncio.to_thread(
            _available_character_name, _config_manager, characters, requested_name,
        )
        if key != requested_name:
            err = _validate_profile_name(key)
            if err:
                return JSONResponse({'success': False, 'error': err}, status_code=400)
        refusal = await _visit_name_refusal(_config_manager, key, "档案名")
        if refusal is not None:
            return refusal

        created_data = dict(data)
        created_data['档案名'] = key
        if key != requested_name:
            logger.info(f'猫娘名称冲突，已重命名为: {key}')
        if '猫娘' not in characters:
            characters['猫娘'] = {}

        # Create neko data, saving nonempty fields only.
        catgirl_data = {}
        for k, v in created_data.items():
            if k != '档案名' and v:
                catgirl_data[k] = v

        characters['猫娘'][key] = catgirl_data
        ensure_catgirl_character_id(catgirl_data)
        _sync_catgirl_field_order(catgirl_data, requested_field_order)
        # Default to free presets: LLMSessionManager's existing gate clears self.voice_id outside free / lanlan.tech, preventing leakage to other TTS providers.
        # Read free_voices['cuteGirl'] to avoid hardcoded drift; fall back to the first nonempty preset, then the legacy default.
        default_free_voice_id = _get_new_catgirl_default_voice_id()
        set_reserved(catgirl_data, 'voice_id', default_free_voice_id)
        # New characters, including copies of existing fields, always get fresh stable IDs; renames retain the same entry and ID.
        assign_new_character_uid(catgirl_data)
        publish_cancelled = await asave_characters_with_recent_activation(
            _config_manager, characters, key,
        )
        pending_mark_ok, pending_mark_error = await _mark_new_character_greeting_pending_safe(_config_manager, key, "create")

        # Fast path: allocate resources and start a thread only for neko key, without affecting others.
        init_one_catgirl = get_init_one_catgirl()
        await init_one_catgirl(key, is_new=True)

        memory_server_reloaded = await notify_memory_server_reload(
            reason=f"新角色: {key}",
            resume_derived_task_names=(key,),
        )

        response: dict = {
            "success": True,
            "character_name": key,
            "character_uid": get_character_uid(catgirl_data),
            "memory_server_reloaded": memory_server_reloaded,
        }
        if not pending_mark_ok:
            response["partial_success"] = True
            response["pending_mark_ok"] = False
            response["pending_mark_failed"] = True
            response["pending_mark_error"] = pending_mark_error
        if publish_cancelled:
            raise asyncio.CancelledError
        # Never enroll a normal creation or a populated profile for automatic disposal.
        if (set(raw_data) == {'档案名'}
                and getattr(request, 'headers', {}).get('X-Neko-Temporary-Profile') == '1'):
            track_placeholder(_config_manager, key, catgirl_data)
        return response


def _available_character_name(config_manager, characters: dict, requested_name: str) -> str:
    """Select the existing Windows-style collision suffix for a new profile."""
    catgirls = characters.get('猫娘', {}) if isinstance(characters, dict) else {}
    catgirls = catgirls if isinstance(catgirls, dict) else {}
    candidate = requested_name
    counter = 0
    while candidate in catgirls or find_character_name_collision(
        config_manager, candidate, existing_names=catgirls,
    ):
        counter += 1
        candidate = f"{requested_name}({counter})"
    return candidate


@router.put('/catgirl/{name}/profile/checked')
async def update_catgirl_checked(name: str, request: Request):
    """Update a placeholder only if this is still the role the editor created."""
    selected = request.query_params.getlist("expected_character_uid")
    if len(selected) != 1 or not is_valid_character_uid(selected[0]):
        return _delete_target_changed()
    return await _update_catgirl(name, request, expected=selected[0])


@router.put('/catgirl/{name}')
async def update_catgirl(name: str, request: Request):
    return await _update_catgirl(name, request)


async def _update_catgirl(name: str, request: Request, *, expected: str | None = None):
    try:
        raw_data = await request.json()
    except Exception as e:
        logger.warning(f"解析更新猫娘请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    if not raw_data:
        return JSONResponse({'success': False, 'error': '无数据'}, status_code=400)

    # COMPAT(v1->v2): legacy clients still submit voice_id through the generic interface.
    # Generic fields still follow reserved-field filtering; voice_id uses separate validation/application.
    voice_id_in_payload = 'voice_id' in raw_data
    requested_voice_id = ''
    if voice_id_in_payload:
        requested_voice_id = str(raw_data.get('voice_id') or '').strip()

    # Frontend auto-repair compatibility: allow generic updates to reserved model_type.
    model_type_in_payload = 'model_type' in raw_data
    requested_model_type = ''
    if model_type_in_payload:
        requested_model_type = str(raw_data.get('model_type') or '').strip().lower()
        if requested_model_type == 'vrm':
            requested_model_type = 'live3d'
        if requested_model_type and requested_model_type not in ('live2d', 'live3d', 'pngtuber'):
            return JSONResponse(
                {'success': False, 'error': f'无效的模型类型: {requested_model_type}，只允许 live2d、live3d 或 pngtuber'},
                status_code=400,
            )

    data = _filter_mutable_catgirl_fields(raw_data)
    requested_field_order = _extract_catgirl_field_order_payload(raw_data)
    _config_manager = get_config_manager()
    # Serialize profile persistence with the theater final binding check.
    async with character_config_mutation_lock:
        if expected is None:
            characters = await _config_manager.aload_characters()
        else:
            characters = await _load_confirmed_characters(_config_manager, name, expected, temporary="update")
            if characters is None:
                return _delete_target_changed()
        if name not in characters.get('猫娘', {}):
            return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)
        # Molili merges profile sections before forwarding the diary. Check
        # the selection inside the same lock as this read/modify/write.
        import_target = getattr(request, "headers", {}).get("X-Neko-Import-Target")
        if isinstance(import_target, str):
            from memory.external_import_target import ImportTargetChanged, import_target_identity

            try:
                import_target_identity(characters['猫娘'][name], import_target)
            except ImportTargetChanged:
                return JSONResponse(
                    {"success": False, "error_code": "external_import_target_changed"}, status_code=409,
                )
        previous_catgirl_data = copy.deepcopy(characters['猫娘'][name])

        old_voice_id = read_legacy_voice_id(get_reserved(characters['猫娘'][name], 'voice_id', default='', legacy_keys=('voice_id',)))
        voice_id_will_change = voice_id_in_payload and old_voice_id != requested_voice_id
        if voice_id_will_change:
            session_manager = get_session_manager()
            if _is_current_catgirl_voice_session_starting(name, characters, session_manager):
                return _voice_session_starting_response()

        if voice_id_in_payload and requested_voice_id:
            # Verify voice_id exists in voice_storage.
            if not _config_manager.validate_voice_id(requested_voice_id):
                voices = _config_manager.get_voices_for_current_api()
                available_voices = list(voices.keys())
                return JSONResponse({
                    'success': False,
                    'error': f'voice_id "{requested_voice_id}" 在当前API的音色库中不存在',
                    'available_voices': available_voices
                }, status_code=400)

        # Update only submitted ordinary fields, deleting omitted ones; dedicated endpoints always manage reserved fields.
        removed_fields = []
        for k in characters['猫娘'][name]:
            if k not in data and k not in CHARACTER_RESERVED_FIELD_SET:
                removed_fields.append(k)
        for k in removed_fields:
            characters['猫娘'][name].pop(k)

        # Update ordinary fields.
        for k, v in data.items():
            if k != '档案名' and v:
                characters['猫娘'][name][k] = v

        # Legacy API compatibility: if supplied, write voice_id into reserved fields too, lazily migrating to a structured object.
        if voice_id_in_payload:
            set_reserved(characters['猫娘'][name], 'voice_id', _config_manager.voice_id_to_storage_value(requested_voice_id))

        # Frontend auto-repair compatibility: if supplied, also write model_type into reserved fields.
        if model_type_in_payload and requested_model_type:
            set_reserved(characters['猫娘'][name], 'avatar', 'model_type', requested_model_type)

        _sync_catgirl_field_order(characters['猫娘'][name], requested_field_order)

        # Another window may own the creation receipt. Even an identical PUT
        # adopts this profile, and runtime refresh can fail after persistence.
        saved_role = characters['猫娘'][name]
        retain_profile(saved_role)
        await _config_manager.asave_characters(characters)

        # The still-open panel can advance only its own selection. A later
        # roster fetch by name might already refer to a different legacy card.
        delete_receipt = legacy_delete_receipt(legacy_card_identity(previous_catgirl_data), saved_role)

        new_voice_id = read_legacy_voice_id(get_reserved(characters['猫娘'][name], 'voice_id', default='', legacy_keys=('voice_id',)))
        voice_id_changed = voice_id_in_payload and old_voice_id != new_voice_id
        prompt_fields_changed = _catgirl_prompt_fields_changed(previous_catgirl_data, characters['猫娘'][name])

    # Explicitly report filtered reserved fields rather than silently swallowing them.
    ignored_reserved_fields = sorted(
        (set(raw_data.keys()) & CHARACTER_RESERVED_FIELD_SET) - {'voice_id', 'model_type'}
    )
    if ignored_reserved_fields:
        logger.info(
            "update_catgirl ignored reserved fields for %s: %s",
            name,
            ", ".join(ignored_reserved_fields),
        )

    session_ended = False
    context_refresh_result = {
        "context_refreshed": False,
        "recent_history_cleared": False,
        "reload_notified": False,
        "session_restarted": False,
    }
    if prompt_fields_changed:
        context_refresh_result = await _refresh_catgirl_context_after_profile_change(
            _config_manager,
            name,
            characters,
            is_new=False,
        )
        session_ended = context_refresh_result["session_restarted"]
    elif voice_id_changed:
        session_manager = get_session_manager()
        is_current_catgirl = (name == characters.get('当前猫娘', ''))

        # For the active neko, end only the current voice session; refresh session_manager voice_id below.
        if is_current_catgirl and name in session_manager and session_manager[name].is_active:
            logger.info(f"检测到 {name} 的voice_id已变更（{old_voice_id} -> {new_voice_id}），准备结束当前语音会话...")
            notify_session_ended = getattr(session_manager[name], "send_session_ended_by_server", None)
            if callable(notify_session_ended):
                await notify_session_ended()
            try:
                await session_manager[name].end_session(by_server=True)
                session_ended = True
                logger.info(f"{name} 的session已结束")
            except Exception as e:
                logger.error(f"结束session时出错: {e}")
            # Symmetric with set_voice_id: clear previous-session failure counts / circuit breakers,
            # or stale breakers silently block the next start_session.
            session_manager[name].reset_session_start_circuit()

        if is_current_catgirl:
            # Fast path: refresh only the edited character's session_manager prompt/voice_id;
            # leave the other N-1 nekos unchanged.
            init_one_catgirl = get_init_one_catgirl()
            await init_one_catgirl(name, is_new=False)
            logger.info("配置已重新加载，新的voice_id已生效")
        else:
            # Noncurrent nekos were previously rescued by full initialization on the next switch. Fast-path switches
            # no longer do that, so explicitly refresh session_manager[name] here.
            # init_one_catgirl updates only that manager's prompt/voice_id, without touching its current session.
            init_one_catgirl = get_init_one_catgirl()
            await init_one_catgirl(name, is_new=False)
            logger.info(f"非当前猫娘 {name} 的音色已更新并同步到 session_manager")
    else:
        # Fast path: ordinary-field edits refresh only the edited character.
        init_one_catgirl = get_init_one_catgirl()
        await init_one_catgirl(name, is_new=False)

    return {
        "success": True,
        **context_refresh_result,
        **delete_receipt,
        "voice_id_changed": voice_id_changed,
        "session_restarted": session_ended,
        "ignored_reserved_fields": ignored_reserved_fields,
    }


@router.post('/catgirl/delete')
async def delete_catgirl_by_body(request: Request):
    """Delete a character by JSON body.

    This is the rescue path for historical unsafe names such as "." that cannot
    be represented safely as a URL path segment.
    """
    return await _delete_by_body(request, checked=False)


@router.post('/catgirl/delete-checked')
async def delete_catgirl_checked(request: Request):
    """A distinct route prevents older backends interpreting this as name-only deletion."""
    return await _delete_by_body(request, checked=True)


async def _delete_by_body(request: Request, *, checked: bool):
    try:
        data = await request.json()
    except Exception as e:
        logger.warning(f"解析删除猫娘请求体失败: {e}")
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({'success': False, 'error': '请求体必须是合法的JSON格式'}, status_code=400)
    # Checked requests identify the exact roster key, including historical padding.
    # Keep the original name-only endpoint's whitespace normalization.
    name = data.get('name') if checked else str(data.get('name') or '').strip()
    if not isinstance(name, str) or not name.strip():
        return JSONResponse({'success': False, 'error': '猫娘名称不能为空'}, status_code=400)
    # A JSON null is an invalid confirmation, never an old name-only request.
    if any(key in data and data[key] is None for key in _DELETE_IDENTITY_FIELDS):
        return _delete_target_changed()
    revision = data.get("expected_character_revision")
    if checked:
        if (data.get("purpose") not in ("confirmed", "rollback")
                or not any(key in data for key in _DELETE_IDENTITY_FIELDS)):
            return _delete_target_changed()
        if "expected_character_id" in data:
            if not isinstance(revision, str) or len(revision) != 64:
                return _delete_target_changed()
        elif "expected_character_revision" in data:
            return _delete_target_changed()
    elif "purpose" in data or "expected_character_revision" in data:
        return _delete_target_changed()
    return await _delete_catgirl_by_name(
        name, data.get("expected_character_uid"), data.get("expected_character_id"),
        rollback=data.get("purpose") == "rollback", revision=revision,
    )


_DELETE_IDENTITY_FIELDS = ("expected_character_uid", "expected_character_id")


@router.delete('/catgirl/{name}')
async def delete_catgirl(
    name: str,
    expected_character_uid: str | None = None,
    expected_character_id: str | None = None,
    request: Request = None,
):
    if request is not None and any(
        len(request.query_params.getlist(key)) > 1 for key in _DELETE_IDENTITY_FIELDS
    ):
        return _delete_target_changed()
    return await _delete_catgirl_by_name(name, expected_character_uid, expected_character_id)


def _delete_target_changed() -> JSONResponse:
    return JSONResponse(
        {"success": False, "error_code": "character_delete_target_changed"}, status_code=409,
    )


def _matches_delete_target(characters: dict, name: str, expected: str) -> bool:
    """Require a unique owner and never fall back from a UID to a local card ID."""
    roles = characters.get("猫娘") if isinstance(characters, dict) else None
    if not isinstance(roles, dict) or not isinstance(roles.get(name), dict):
        return False
    if is_valid_character_uid(expected):
        return [key for key, role in roles.items() if get_character_uid(role) == expected] == [name]
    return get_character_uid(roles[name]) is None and [
        key for key, role in roles.items()
        if normalize_character_id(get_reserved(role, "character_id")) == expected
    ] == [name]


async def _delete_catgirl_by_name(
    name: str, expected_character_uid=None, expected_character_id=None, *, rollback=False, revision=None,
):
    async with character_config_mutation_lock:
        if rollback and expected_character_uid is None:
            return _delete_target_changed()
        if expected_character_uid is None and expected_character_id is None:
            # Historical callers never sent an identity.
            return await _delete_catgirl_by_name_serialized(name)
        if expected_character_uid is not None:
            if expected_character_id is not None or not is_valid_character_uid(expected_character_uid):
                return _delete_target_changed()
            expected = expected_character_uid
        else:
            if not expected_character_id or normalize_character_id(expected_character_id) != expected_character_id:
                return _delete_target_changed()
            expected = expected_character_id
        return await _delete_catgirl_by_name_serialized(name, expected=expected, rollback=rollback, revision=revision)


async def _delete_synced_character(uid: str, before_delete):
    """Apply an authenticated remote deletion by UID under the ordinary lifecycle lock."""
    from utils.config_manager import assign_new_character_uid
    from utils.config_manager.reserved_schema import ensure_catgirl_character_id

    async with character_config_mutation_lock:
        await before_delete()
        cm = get_config_manager()
        characters = await cm.aload_characters()
        name = next((key for key, raw in characters.get('猫娘', {}).items()
                     if isinstance(raw, dict) and get_character_uid(raw) == uid), None)
        if name is None:
            return True
        managers = get_session_manager() or {}
        sockets = [manager.websocket for manager in managers.values() if getattr(manager, 'websocket', None)]
        if _chat_sync_host.conversation_busy(managers.get(name)) or is_character_lifecycle_locked(name):
            return False
        previous_current = characters.get('当前猫娘', '')
        switched = previous_current == name
        if switched:
            ensure_current_catgirl_switch_revision(previous_current)
        fallback = None
        created_fallback = False
        success = False
        committed_switch_revision = 0
        rollback_switch_revision = 0
        surviving_switch_target = None
        restore_cancelled = False
        reconcile_cancelled = False

        def mark_delete_committed():
            nonlocal committed_switch_revision
            if switched and fallback and not committed_switch_revision:
                committed_switch_revision = _advance_current_catgirl_switch_revision(fallback)

        try:
            if switched:
                fallback = next((key for key in characters['猫娘'] if key != name), None)
                if fallback is None:
                    default_name, default_role = next(iter(cm.get_default_characters()['猫娘'].items()))
                    fallback = default_name if default_name != name else f"{default_name} (2)"
                    default_role = copy.deepcopy(default_role)
                    assign_new_character_uid(default_role)
                    ensure_catgirl_character_id(default_role)
                    characters['猫娘'][fallback] = default_role
                    created_fallback = True
                characters['当前猫娘'] = fallback
                await before_delete()
                # Settle the worker-thread write before rollback, preserving
                # caller cancellation even when the provisional save also fails.
                _, save_error, save_cancelled = await _await_coroutine_outcome_to_completion(
                    cm.asave_characters(characters)
                )
                if save_cancelled:
                    raise asyncio.CancelledError from save_error
                if save_error is not None:
                    raise save_error
                if created_fallback:
                    await get_init_one_catgirl()(fallback, is_new=False)
                await get_switch_current_catgirl_fast()()
                await force_disable_agent_for_character_switch(fallback, name)
            await before_delete()
            observer_token = _delete_commit_observer.set(mark_delete_committed if switched else None)
            synced_delete_token = _in_synced_character_delete.set(True)
            try:
                result = await _delete_catgirl_by_name_serialized(name)
            finally:
                _in_synced_character_delete.reset(synced_delete_token)
                _delete_commit_observer.reset(observer_token)
            success = isinstance(result, dict) and result.get('success') is True
            if success and switched and not committed_switch_revision:
                mark_delete_committed()
        finally:
            if switched and not success:
                async def restore_previous_character():
                    nonlocal rollback_switch_revision
                    # Restoration must be based on an authoritative disk read.
                    # If that read is unavailable, writing from an older cached
                    # snapshot could overwrite a newer committed sync update.
                    latest = await _aload_authoritative_characters(cm)
                    registry = latest.get('猫娘', {})
                    restored = registry.get(name)
                    if not isinstance(restored, dict) or get_character_uid(restored) != uid:
                        return False
                    latest['当前猫娘'] = previous_current
                    if created_fallback and get_character_uid(latest['猫娘'].get(fallback, {})) == get_character_uid(default_role):
                        del latest['猫娘'][fallback]
                    await cm.asave_characters(latest)
                    if committed_switch_revision:
                        # B was already published, so restoring A is itself a
                        # committed authority change and needs a newer revision.
                        rollback_switch_revision = _advance_current_catgirl_switch_revision(previous_current)
                    if created_fallback:
                        await get_remove_one_catgirl()(fallback)
                    await get_switch_current_catgirl_fast()()
                    return True
                try:
                    _, restore_error, restore_cancelled = (
                        await _await_coroutine_outcome_to_completion(
                            restore_previous_character()
                        )
                    )
                    if restore_error is not None:
                        if isinstance(restore_error, asyncio.CancelledError):
                            restore_cancelled = True
                        else:
                            raise restore_error
                except Exception:
                    logger.exception("Failed to restore current character after sync deletion")

                if not rollback_switch_revision:
                    # A failed inner rollback or a failed outer restore can leave
                    # the provisional fallback persisted even though no commit
                    # observer fired. Reconcile ordering/delivery to the actual
                    # persisted authority before returning.
                    try:
                        latest, reconcile_error, reconcile_cancelled = (
                            await _await_coroutine_outcome_to_completion(
                                _aload_authoritative_characters(cm)
                            )
                        )
                        if reconcile_error is not None:
                            if isinstance(reconcile_error, asyncio.CancelledError):
                                reconcile_cancelled = True
                            else:
                                raise reconcile_error
                        if latest is not None:
                            registry = latest.get('猫娘', {})
                            surviving = str(latest.get('当前猫娘', '') or '').strip()
                            if surviving and surviving in registry:
                                surviving_switch_target = surviving
                                if _catgirl_switch_revision_target != surviving:
                                    committed_switch_revision = _advance_current_catgirl_switch_revision(surviving)
                    except Exception:
                        logger.exception("Failed to reconcile current character after sync deletion rollback")
            notify_revision = rollback_switch_revision or committed_switch_revision
            notify_cancelled = False
            if switched and notify_revision:
                notify_new_catgirl = (
                    previous_current
                    if rollback_switch_revision
                    else (surviving_switch_target or fallback)
                )
                notify_old_catgirl = fallback if rollback_switch_revision else name
                async def notify_committed_switch():
                    frame = json.dumps(WsEventType.CATGIRL_SWITCHED.frame(
                        old_catgirl=notify_old_catgirl,
                        new_catgirl=notify_new_catgirl,
                        switch_revision=notify_revision,
                    ))
                    await asyncio.gather(
                        *(asyncio.wait_for(socket.send_text(frame), timeout=1) for socket in sockets),
                        return_exceptions=True,
                    )
                try:
                    _, notify_error, notify_cancelled = (
                        await _await_coroutine_outcome_to_completion(notify_committed_switch())
                    )
                    if notify_error is not None:
                        if isinstance(notify_error, asyncio.CancelledError):
                            notify_cancelled = True
                        else:
                            raise notify_error
                except Exception:
                    logger.exception("Failed to notify committed fallback after sync deletion")
            if restore_cancelled or reconcile_cancelled or notify_cancelled:
                raise asyncio.CancelledError
        return success


_chat_sync_host.install_delete_transaction(
    delete_character=lambda uid, before_delete: _delete_synced_character(uid, before_delete),
)


async def _cleanup_deleted_chat_avatar(directory, uid):
    if uid is None:
        return True
    try:
        await await_retirement(asyncio.to_thread(remove_chat_avatar_record, directory, uid))
        return True
    except ChatAvatarError as exc:
        logger.warning("Deleted character chat avatar cleanup failed: %s", exc.code)
        return False


async def _notify_local_character_deleted(_config_manager, uid):
    """Tombstone any existing chat sync binding after a local character delete commits."""
    if not uid or _in_synced_character_delete.get():
        return
    try:
        if not _chat_sync_host.has_local_character_deleted_hook():
            if not (Path(_config_manager.app_docs_dir) / "chat_sync" / "state.sqlite3").exists():
                return
            import services.chat_sync.runtime  # noqa: F401
        await await_retirement(_chat_sync_host.on_character_deleted(_config_manager, uid))
    except Exception as exc:
        logger.warning("Deleted character chat sync tombstone update failed: %s", type(exc).__name__)


async def _run_post_delete_commit_cleanups(_config_manager, avatar_directory, uid) -> bool:
    """Run both avatar cleanup and sync tombstoning even if caller cancellation arrives mid-way."""
    avatar_cleanup_ok = True
    try:
        avatar_cleanup_ok = await _cleanup_deleted_chat_avatar(avatar_directory, uid)
    finally:
        await _notify_local_character_deleted(_config_manager, uid)
    return avatar_cleanup_ok


async def _load_confirmed_characters(
    config_manager, name: str, expected: str, *, temporary: str | None = None, revision: str | None = None,
) -> dict | None:
    """Check the published identity before any migrating load. Called under the mutation lock."""
    try:
        published = await asyncio.to_thread(
            read_json_tolerating_replace, config_manager.get_runtime_config_path("characters.json"),
        )
    except FileNotFoundError:
        return None
    roles = published.get("猫娘") if isinstance(published, dict) else None
    role = roles.get(name) if isinstance(roles, dict) else None
    if not isinstance(role, dict):
        return None
    if revision is not None and legacy_card_revision(role) != revision:
        return None
    if not _matches_delete_target(published, name, expected):
        # A pending legacy migration is the only case in which the editor
        # may legitimately know a local ID that has not reached disk yet.
        retry = getattr(config_manager, "retry_pending_character_id", None)
        if (temporary or is_valid_character_uid(expected) or get_character_uid(role)
                or get_reserved(role, "character_id") or not callable(retry)
                or not await asyncio.to_thread(retry, name, expected)):
            return None
    if temporary and not is_unchanged_placeholder(config_manager, name, role, for_update=temporary == "update"):
        return None
    characters = await _aload_authoritative_characters(config_manager)
    if not _matches_delete_target(characters, name, expected):
        return None
    role = characters["猫娘"][name]
    if revision is not None and legacy_card_revision(role) != revision:
        return None
    if temporary and not is_unchanged_placeholder(config_manager, name, role, for_update=temporary == "update"):
        return None
    return characters


async def _delete_catgirl_by_name_serialized(
    name: str, *, expected: str | None = None, rollback=False, revision: str | None = None,
):
    _config_manager = get_config_manager()
    try:
        if expected is None:
            characters = await _aload_authoritative_characters(_config_manager)
        else:
            characters = await _load_confirmed_characters(
                _config_manager, name, expected, temporary="rollback" if rollback else None, revision=revision,
            )
            if characters is None:
                return _delete_target_changed()
    except MaintenanceModeError:
        raise
    except Exception as exc:
        logger.warning("角色删除前权威读取 characters.json 失败: %r", exc)
        return JSONResponse(
            {'success': False, 'error': f'无法读取角色配置，已阻止删除: {exc}'},
            status_code=500,
        )
    if name not in characters.get('猫娘', {}):
        return JSONResponse({'success': False, 'error': '猫娘不存在'}, status_code=404)

    # Check whether this is the currently used neko.
    current_catgirl = characters.get('当前猫娘', '')
    if name == current_catgirl:
        return JSONResponse({'success': False, 'error': '不能删除当前正在使用的猫娘！请先切换到其他猫娘后再删除。'}, status_code=400)
    if is_character_lifecycle_locked(name):
        # After switching characters, old visit / mini-game finalization or background writes may remain; deleting now would recreate data (OD-13).
        return JSONResponse({'success': False, 'error_code': EXTERNAL_ROUTE_ACTIVE,
                             'error': _character_lifecycle_lock_error_message((name,), '删除')}, status_code=400)
    try:
        mutation_barriers = _acquire_character_mutation_barriers(
            name, owner_id="delete_catgirl"
        )
    except TakeoverConflictError as exc:
        return JSONResponse({'success': False, 'error_code': EXTERNAL_ROUTE_ACTIVE,
                             'error': _character_lifecycle_lock_error_message(
                                 (name,), '删除', blocking_kind=exc.blocking_kind
                             )}, status_code=400)
    try:
        from main_routers.visit_router import character_hooks as visit_hooks

        # Retire visit residue: record pending_retire first, retire after deletion commits, and merely remove markers on rollback.
        try:
            visit_item = await visit_hooks.begin_retire(
                _config_manager, name, get_character_uid(characters["猫娘"][name]),
            )
        except Exception as exc:
            logger.warning("删除前写串门退役标记失败，已阻止删除: %s: %r", name, exc)
            return _visit_busy_refusal()
        visit_settled = True
        settle_cancelled = False
        try:
            result = await _delete_catgirl_transaction(_config_manager, characters, name)
        finally:
            if visit_item is not None:
                visit_settled, settle_cancelled = await _await_coroutine_to_completion(
                    visit_hooks.settle_retire(_config_manager, visit_item),
                )
        if not visit_settled and isinstance(result, dict) and result.get("success"):
            # Character deleted but visit retirement incomplete: retain the marker for next startup without restoring the character.
            result["partial_success"] = True
            result["visit_data_retire_pending"] = True
        if settle_cancelled:
            # Cancellation during finalization: marker handling finished; propagate cancellation normally, like other cleanup calls.
            raise asyncio.CancelledError
        return result
    finally:
        _release_character_mutation_barriers(mutation_barriers)


async def _delete_catgirl_transaction(_config_manager, characters, name: str):
    deleted_role = characters["猫娘"][name]
    deleted_character_uid = get_character_uid(deleted_role)
    deleted_avatar_directory = chat_avatar_directory(_config_manager)
    safe_path_name = _validate_existing_character_path_name(name) is None
    assert_cloudsave_writable(
        _config_manager,
        operation="delete",
        target=f"characters/{name}",
    )
    numeric_theater_root = theater_root(_config_manager)
    deleted_character_id = str(
        get_reserved(
            characters["猫娘"][name],
            "character_id",
            default="",
        )
        or ""
    ).strip()
    try:
        numeric_purge = await collect_numeric_v2_character_purge(
            numeric_theater_root,
            character_id=deleted_character_id,
            legacy_catgirl_name=name,
            config_manager=_config_manager,
        )
    except (OSError, NumericV2StoreError, NumericV2ArchiveError) as exc:
        # Like rename, uncertain theater-file ownership aborts the whole deletion with a structured error rather than bare 500.
        logger.exception("删除角色 Numeric v2 预检失败: %s", name)
        return _numeric_v2_preflight_failure_response(
            exc, numeric_theater_root, "删除角色预检失败",
        )

    if not safe_path_name:
        logger.warning("正在执行历史非法角色名救援删除，仅移除配置，不触碰角色文件路径: %s", name)
        characters_snapshot = copy.deepcopy(characters)
        unsafe_targets = numeric_purge.snapshot_targets()
        journal = _create_character_operation_backup_dir(_config_manager, "neko-delete-character-")
        with journal as temp_dir:
            memory_snapshot_records = await asyncio.to_thread(
                _snapshot_existing_paths,
                unsafe_targets,
                Path(temp_dir),
            )
            unsafe_config_save_attempted = False
            unsafe_config_deleted = False
            try:
                # The intent goes to disk before the first destructive step.
                await _await_thread_mutation(
                    journal.begin,
                    OPERATION_DELETE,
                    memory_snapshot_records,
                    old_name=name,
                    roster=characters_snapshot["猫娘"],
                    character_id=deleted_character_id,
                    character_uid=deleted_character_uid,
                    unsafe_name_rescue=True,
                )
                # Invalid-name recovery must still delete character-owned theater data; those files already enter the transaction snapshot.
                await purge_numeric_v2_character_data(numeric_purge)
                del characters['猫娘'][name]
                unsafe_config_save_attempted = True
                _, save_cancelled = await _await_coroutine_to_completion(
                    _config_manager.asave_characters(characters)
                )
                unsafe_config_deleted = True
                if save_cancelled:
                    raise asyncio.CancelledError

                remove_one_catgirl = get_remove_one_catgirl()
                await remove_one_catgirl(name)

                memory_server_reloaded = await notify_memory_server_reload(reason=f"救援删除非法角色名: {name}")
                if not memory_server_reloaded:
                    raise RuntimeError("notify_memory_server_reload returned False")
            except asyncio.CancelledError:
                # The old rescue path leaves a published config delete committed
                # on cancellation. Complete both UID-scoped cleanups.
                if unsafe_config_deleted:
                    _observe_character_delete_commit(deleted_role)
                    await _run_post_delete_commit_cleanups(_config_manager, deleted_avatar_directory, deleted_character_uid)
                else:
                    # Cancelled before the entry was removed, while her theater
                    # data was being purged. Leaving this block drops the
                    # journal with its backups, so what is gone is put back
                    # first, as on the main paths.
                    await _await_cleanup_to_completion(
                        _rollback_character_operation(
                            _config_manager,
                            characters_snapshot=characters_snapshot if unsafe_config_save_attempted else None,
                            memory_snapshot_records=memory_snapshot_records,
                            journal=journal,
                            reason=f"任务取消：救援删除非法角色名回滚 {name}",
                        )
                    )
                raise
            except MaintenanceModeError as exc:
                # Finished before a cancellation goes up, like the rollbacks of
                # the main paths: leaving this block drops the journal, so a
                # rollback cut short here would have nothing to resume from.
                rollback_error, rollback_cancelled = await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if unsafe_config_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        journal=journal,
                        reason=f"维护模式：救援删除非法角色名回滚 {name}",
                    )
                )
                if rollback_cancelled:
                    raise asyncio.CancelledError
                if rollback_error:
                    raise exc from RuntimeError(rollback_error)
                raise
            except Exception as exc:
                rollback_error, rollback_cancelled = await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if unsafe_config_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        journal=journal,
                        reason=f"救援删除非法角色名回滚: {name}",
                    )
                )
                if rollback_cancelled:
                    raise asyncio.CancelledError
                logger.exception("救援删除非法角色名失败，已尝试回滚: %s", name)
                error_message = f"救援删除非法角色名失败: {exc}"
                if rollback_error:
                    error_message = f"{error_message}; 回滚失败: {rollback_error}"
                return JSONResponse({"success": False, "error": error_message}, status_code=500)

        # From here the rescue delete cannot roll back. A cancellation during
        # avatar/visit cleanup must still publish the persisted selection.
        _observe_character_delete_commit(deleted_role)

        # Every other end-of-identity path retires the sidecar stores; this
        # branch returned without doing so, and a snapshot staged while the
        # removal was in flight then flushed afterwards -- writing
        # anti_repeat_effects.json straight into the memory ROOT for ".",
        # and creating a phantom "a/b/" tree for a name carrying historical
        # separators. facts_sync enumerates any directory under memory/ as a
        # character, so the artifact outlives the deletion.
        #
        # Placement is load-bearing: this has to run AFTER the last point a
        # rollback can fire. Both rollback calls above pass no
        # restored_live_character_names, which is the only thing that lifts
        # retirement, so retiring inside the try would return the name to
        # characters.json retired and silently drop every later write.
        retire_character_runtime_caches(name)

        avatar_cleanup_ok = await _run_post_delete_commit_cleanups(
            _config_manager, deleted_avatar_directory, deleted_character_uid
        )
        return {
            "success": True,
            "unsafe_name_rescue": True,
            "memory_deleted": False,
            "card_face_deleted": False,
            "memory_server_reloaded": memory_server_reloaded,
            **({"partial_success": True, "chat_avatar_cleanup_failed": True} if not avatar_cleanup_ok else {}),
        }

    characters_snapshot = copy.deepcopy(characters)
    _roster_names = list((characters.get("猫娘") or {}).keys())
    face_path = await asyncio.to_thread(card_face_path, _config_manager, name, _roster_names)
    meta_path = await asyncio.to_thread(card_meta_path, _config_manager, name, _roster_names)

    def _collect_delete_snapshot_targets_sync() -> list[Path]:
        existing_names = list((characters.get("猫娘") or {}).keys())
        targets = [
            entry_path
            for entry_path in list_character_memory_paths(_config_manager, name)
            if find_co_owner_for_memory_path(
                _config_manager,
                name,
                entry_path,
                existing_names=existing_names,
            ) is None
        ]
        targets.extend(numeric_purge.snapshot_targets())
        return targets

    memory_targets = await asyncio.to_thread(_collect_delete_snapshot_targets_sync)

    journal = _create_character_operation_backup_dir(_config_manager, "neko-delete-character-")
    with journal as temp_dir:
        memory_snapshot_records = []
        tombstone_snapshot = None
        recent_delete_result = None
        recent_transaction = None
        # Empty until delete_character_memory_storage has actually retired the
        # name. The rollback block is shared with failures from before that
        # point, and evicting there pops the cache and advances the sequence
        # fence, destroying a concurrently recorded decision.
        retired_names: tuple[str, ...] = ()
        memory_server_reloaded = False
        characters_save_attempted = False
        delete_committed = False
        released_memory_handle = False
        release_claim_token = create_derived_task_claim_token()
        try:
            released_memory_handle, release_cancelled = (
                await _await_coroutine_to_completion(
                    release_memory_server_character(
                        name,
                        reason=f"角色删除前释放 SQLite 句柄: {name}",
                        hold_derived_task_admission=True,
                        derived_task_claim_token=release_claim_token,
                    )
                )
            )
            if release_cancelled:
                raise asyncio.CancelledError
            if not released_memory_handle:
                resume_error, resume_cancelled = (
                    await _await_coroutine_to_completion(
                        _resume_released_character_admission(
                            name,
                            release_claim_token,
                            reason=f"角色删除 release 失败补偿: {name}",
                        )
                    )
                )
                if resume_cancelled:
                    raise asyncio.CancelledError
                logger.warning(
                    "角色删除前释放记忆服务器句柄失败，已阻止删除: %s%s",
                    name,
                    f"；补偿失败: {resume_error}" if resume_error else "",
                )
                error_message = "释放角色记忆句柄失败，已阻止删除，请稍后重试"
                if resume_error:
                    error_message = f"{error_message}; {resume_error}"
                return JSONResponse(
                    {
                        "success": False,
                        "code": "MEMORY_SERVER_RELEASE_FAILED",
                        "error": error_message,
                        "memory_server_released": False,
                    },
                    status_code=503,
                )

            recent_transaction, acquire_cancelled = await _await_thread_call_to_completion(
                begin_character_recent_transaction,
                _config_manager,
                name,
            )
            if acquire_cancelled:
                raise asyncio.CancelledError

            memory_snapshot_records, snapshot_cancelled = await _await_thread_call_to_completion(
                _snapshot_existing_paths, memory_targets, Path(temp_dir),
            )
            if snapshot_cancelled:
                raise asyncio.CancelledError

            # Captured wherever the write below happens, and skipped
            # wherever it does not. A record written without a snapshot to
            # restore would survive a failed delete -- leaving a tombstone for
            # a character who still exists, which suppresses her seed and
            # would propagate a deletion that never happened if cloudsave were
            # enabled and uploaded later.
            #
            # The unavailable-local-state case reads nothing here for the same
            # reason it writes nothing: the directory is broken.
            if not is_cloudsave_disabled_due_to_local_state_unavailable():
                tombstone_snapshot = copy.deepcopy(_config_manager.load_character_tombstones_state())

            # The intent goes to disk before the first destructive step: a
            # process that dies from here on is finished or undone at launch.
            await _await_thread_mutation(
                journal.begin,
                OPERATION_DELETE,
                memory_snapshot_records,
                old_name=name,
                roster=characters_snapshot["猫娘"],
                character_id=deleted_character_id,
                character_uid=deleted_character_uid,
                tombstone_state=tombstone_snapshot,
            )

            late_memory_index = 0

            def _backup_late_memory_entry_sync(entry_path: Path) -> None:
                nonlocal late_memory_index
                if not os.path.lexists(entry_path):
                    return
                target_key = _snapshot_target_key(entry_path)
                existing_record = next(
                    (
                        record
                        for record in memory_snapshot_records
                        if _snapshot_target_key(record["target"]) == target_key
                    ),
                    None,
                )
                if existing_record is not None and existing_record.get("backup") is not None:
                    return
                backup_path = (
                    Path(temp_dir) / "late_memory" / f"{late_memory_index:02d}" / entry_path.name
                )
                late_memory_index += 1
                _copy_path_to_backup_sync(entry_path, backup_path)
                if existing_record is None:
                    memory_snapshot_records.append({
                        "target": entry_path,
                        "backup": backup_path,
                    })
                else:
                    existing_record["backup"] = backup_path
                # On disk before the entry is removed, or launch recovery
                # would not know this backup exists.
                journal.sync_records(memory_snapshot_records)

            def _drop_shared_memory_snapshot_sync(entry_path: Path, _co_owner: str) -> None:
                _remove_snapshot_record(memory_snapshot_records, entry_path)
                journal.sync_records(memory_snapshot_records)

            def _plan_card_asset_backup_sync(asset_path: Path, backup_path: Path) -> None:
                journal.sync_records(
                    memory_snapshot_records, planned=((asset_path, backup_path),),
                )

            try:
                delete_result, delete_cancelled = await _await_thread_call_to_completion(
                    delete_character_memory_storage,
                    _config_manager,
                    name,
                    capture_pending=True,
                    keep_recent_locks=True,
                    recent_transaction=recent_transaction,
                    before_remove=_backup_late_memory_entry_sync,
                    on_skip_shared=_drop_shared_memory_snapshot_sync,
                )
            except BaseException:
                # It retires the name as its first act, so a raise partway
                # through still leaves it retired. The rollback below restores
                # the files and the config entry, which makes the name live
                # again -- and a live name that is still retired drops every
                # later sidecar write. Unlike rename this cannot live in the
                # helper: the unsubscribe caller removes the config entry
                # BEFORE calling it and never rolls back, so for that one the
                # name really is gone and must stay retired.
                retired_names = (name,)
                raise
            removed_memory_paths, recent_delete_result = delete_result
            retired_names = (name,)
            if delete_cancelled:
                raise asyncio.CancelledError
            for entry_path in removed_memory_paths:
                logger.info(f"已删除: {entry_path}")
            await _await_thread_mutation(journal.advance, "memory_deleted")

            # Delete cover PNG and sidecar JSON in the same rollback-capable transaction,
            # skipping assets shared with another registered character.
            face_co_owner = await _await_thread_mutation(
                _unlink_unshared_card_asset_sync,
                _config_manager,
                name,
                face_path,
                is_meta=False,
                backup_root=Path(temp_dir),
                snapshot_records=memory_snapshot_records,
                on_backup_planned=_plan_card_asset_backup_sync,
            )
            if face_co_owner is not None:
                logger.warning(
                    "[删除角色] 跳过删除卡面 %s，因与现有角色 %r 共享",
                    face_path,
                    face_co_owner,
                )
            meta_co_owner = await _await_thread_mutation(
                _unlink_unshared_card_asset_sync,
                _config_manager,
                name,
                meta_path,
                is_meta=True,
                backup_root=Path(temp_dir),
                snapshot_records=memory_snapshot_records,
                on_backup_planned=_plan_card_asset_backup_sync,
            )
            if meta_co_owner is not None:
                logger.warning(
                    "[删除角色] 跳过删除卡面元数据 %s，因与现有角色 %r 共享",
                    meta_path,
                    meta_co_owner,
                )

            await _await_thread_mutation(
                journal.advance, "cards_removed", memory_snapshot_records,
            )

            # Theater Sessions, receipts, public cold archives, forget intents, and quarantine are all snapshotted above.
            await purge_numeric_v2_character_data(numeric_purge)
            await _await_thread_mutation(journal.advance, "theater_purged")

            if not is_cloudsave_disabled_due_to_local_state_unavailable():
                await _await_thread_mutation(
                    _config_manager.save_character_tombstones_state,
                    _build_character_tombstones_state(_config_manager, name),
                )
                await _await_thread_mutation(journal.advance, "tombstone_saved")

            # Delete character configuration.
            del characters['猫娘'][name]
            characters_save_attempted = True
            await _await_thread_mutation(
                _config_manager.save_characters, characters,
            )
            await _await_thread_mutation(journal.advance, "config_saved")
            # Fast path: stop only this character's threads, clear dictionaries, refresh globals; skip the other N-1.
            remove_one_catgirl = get_remove_one_catgirl()
            await remove_one_catgirl(name)
            memory_server_reloaded = await notify_memory_server_reload(reason=f"删除角色: {name}")
            if not memory_server_reloaded:
                raise RuntimeError("notify_memory_server_reload returned False")
            if is_cloudsave_disabled():
                try:
                    from main_routers.workshop_router import mark_session_deleted_character_name

                    mark_session_deleted_character_name(name)
                except Exception as exc:
                    logger.warning("记录本会话工坊删除标记失败: %s", exc)
            _, finalize_cancelled = await _await_thread_call_to_completion(
                finalize_character_recent_delete, recent_delete_result,
            )
            # The config delete is only externally committed once recent-delete
            # finalization succeeds. If cancellation arrived while finalization
            # ran, publish first and then propagate it; a finalizer exception
            # still enters rollback without ever exposing provisional B.
            delete_committed = True
            _observe_character_delete_commit(deleted_role)
            if finalize_cancelled:
                raise asyncio.CancelledError
        except asyncio.CancelledError:
            if delete_committed:
                release_character_recent_transaction(recent_delete_result)
            else:
                await _await_cleanup_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        tombstone_snapshot=tombstone_snapshot,
                        recent_delete_result=recent_delete_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        fenced_character_names=(name,),
                        journal=journal,
                        reason=f"任务取消：删除角色回滚 {name}",
                    )
                )
            raise
        except MaintenanceModeError as exc:
            # Finalize failures also roll back a tentatively committed delete.
            # Keep the avatar until the entire delete has a terminal outcome.
            delete_committed = False
            rollback_error, rollback_cancelled = (
                await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        tombstone_snapshot=tombstone_snapshot,
                        recent_delete_result=recent_delete_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        fenced_character_names=(name,),
                        journal=journal,
                        reason=f"维护模式：删除角色回滚 {name}",
                    )
                )
            )
            if rollback_cancelled:
                raise asyncio.CancelledError
            if rollback_error:
                raise exc from RuntimeError(rollback_error)
            raise
        except Exception as exc:
            delete_committed = False
            rollback_error, rollback_cancelled = (
                await _await_coroutine_to_completion(
                    _rollback_character_operation(
                        _config_manager,
                        characters_snapshot=characters_snapshot if characters_save_attempted else None,
                        memory_snapshot_records=memory_snapshot_records,
                        tombstone_snapshot=tombstone_snapshot,
                        recent_delete_result=recent_delete_result,
                        recent_transaction=recent_transaction,
                        release_derived_task_claims={
                            name: (release_claim_token,),
                        },
                        restored_live_character_names=retired_names,
                        fenced_character_names=(name,),
                        journal=journal,
                        reason=f"删除角色回滚: {name}",
                    )
                )
            )
            if rollback_cancelled:
                raise asyncio.CancelledError
            logger.exception("删除角色失败，已尝试回滚: %s", name)
            error_message = f"删除角色失败: {exc}"
            if rollback_error:
                error_message = f"{error_message}; 回滚失败: {rollback_error}"
            return JSONResponse(
                {
                    "success": False,
                    "error": error_message,
                    "memory_server_released": released_memory_handle,
                },
                status_code=500,
            )
        finally:
            release_character_recent_transaction(recent_transaction)
            if delete_committed:
                avatar_cleanup_ok = await _run_post_delete_commit_cleanups(
                    _config_manager, deleted_avatar_directory, deleted_character_uid
                )

        # Still inside the journal: a process that dies here leaves the marker,
        # and the launch that completes the delete drops the greeting state.
        pending_remove_ok = True
        pending_remove_error = ""
        try:
            await remove_new_character_greeting_pending(_config_manager, name)
        except Exception as exc:
            pending_remove_ok = False
            pending_remove_error = str(exc)
            logger.exception("remove new character greeting pending failed: %s", name)

    result = {"success": True, "memory_server_reloaded": memory_server_reloaded}
    if not avatar_cleanup_ok:
        result.update({"partial_success": True, "chat_avatar_cleanup_failed": True})
    if not pending_remove_ok:
        result["partial_success"] = True
        result["pending_remove_ok"] = False
        result["pending_remove_failed"] = True
        result["pending_remove_error"] = pending_remove_error
    return result


@router.post('/set_microphone')
async def set_microphone(request: Request):
    try:
        data = await request.json()
        microphone_id = data.get('microphone_id')

        # Use standard load/save helpers.
        _config_manager = get_config_manager()
        async with character_config_mutation_lock:
            characters_data = await _config_manager.aload_characters()

            # Add or update microphone selection.
            characters_data['当前麦克风'] = microphone_id

            # Save configuration
            await await_retirement(_config_manager.asave_characters(characters_data))
        # Microphone ID is frontend-only (read solely by get_microphone), affecting no neko prompt /
        # voice_id / session_manager, so no initialization is needed.

        return {"success": True}
    except MaintenanceModeError:
        raise
    except Exception as e:
        logger.error(f"保存麦克风选择失败: {e}")
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


@router.get('/get_microphone')
async def get_microphone():
    try:
        _config_manager = get_config_manager()
        # Load character configuration through the config manager.
        characters_data = await _config_manager.aload_characters()

        # Get the saved microphone selection.
        microphone_id = characters_data.get('当前麦克风')

        return {"microphone_id": microphone_id}
    except Exception as e:
        logger.error(f"获取麦克风选择失败: {e}")
        return {"microphone_id": None}
