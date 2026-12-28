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

"""Sync of workshop character cards into the local system and its
API endpoints.

Split out of the former monolithic ``main_routers/workshop_router.py``.
"""

from ._shared import logger, router
from .meta import (
    _build_subscriber_workshop_model_ref,
    _derive_workshop_model_binding,
    _derive_workshop_origin_display_name,
    _load_deleted_character_names,
    _remove_deleted_character_tombstones,
    _resolve_workshop_model_ref,
)
from .preview_cards import (
    _ensure_workshop_card_face_from_preview,
    _ensure_workshop_card_face_meta,
    _is_matching_workshop_character,
    find_preview_image_in_folder,
)
from .ugc import get_subscribed_workshop_items

import asyncio
from collections import Counter
import os
import stat
from pathlib import Path
from typing import NamedTuple
from fastapi.responses import JSONResponse
from ..shared_state import get_config_manager, get_initialize_character_data
from utils.asyncio_executor import to_thread_through_cancellation
from utils.asyncio_retirement import await_retirement
from utils.cloudsave_runtime import MaintenanceModeError, is_write_fence_active
from utils.file_utils import read_json_async, read_json_tolerating_replace
from utils.config_manager import (
    assign_new_character_uid,
    delete_reserved,
    ensure_catgirl_character_id,
    get_character_uid,
    get_reserved,
    set_reserved,
)
from utils.recent_file import capture_recent_generation
from utils.character_name import PROFILE_NAME_MAX_UNITS, validate_character_name
from utils.character_memory import (
    LEGACY_CHARACTER_MEMORY_EXTRA_ENTRIES,
    LEGACY_CHARACTER_MEMORY_FILE_MAP,
    asave_characters_with_recent_activation,
    character_config_mutation_lock,
    iter_character_memory_roots,
)
from config import CHARACTER_RESERVED_FIELDS


# Compatibility alias retained for existing Workshop/import call sites.
_ugc_sync_lock = character_config_mutation_lock


class _WorkshopPublication(NamedTuple):
    uid: str
    recent_generation: tuple[str, int]


_acknowledged_publications: dict[str, _WorkshopPublication] = {}


def _publication_identity(manager, name: str, card: dict | None) -> _WorkshopPublication | None:
    uid = get_character_uid(card) if isinstance(card, dict) else None
    if not uid:
        return None
    return _WorkshopPublication(uid, capture_recent_generation(Path(manager.memory_dir) / name / "recent.json"))


async def _notify_workshop_publication(
    manager, pending: dict[str, _WorkshopPublication], added: list[str],
) -> None:
    """Under the mutation lock, send only unique owners and keep unresolved work."""
    from ..characters_router import notify_memory_server_reload

    try:
        path = manager.get_runtime_config_path("characters.json")
        registry = await asyncio.to_thread(read_json_tolerating_replace, path)
    except (OSError, ValueError):
        return
    roles = registry.get("猫娘") if isinstance(registry, dict) else None
    if not isinstance(roles, dict):
        return

    # Memory rejects a mixed request atomically. Count the entire published
    # roster, including non-Workshop roles that can share a damaged UID.
    counts = Counter(get_character_uid(card) for card in roles.values() if isinstance(card, dict))
    ready = {}
    for name, identity in list(pending.items()):
        if _publication_identity(manager, name, roles.get(name)) != identity:
            del pending[name]
        elif name not in added and _acknowledged_publications.get(name) == identity:
            # A later scan only checks persisted UIDs. Its acknowledgement
            # cannot discharge the original addition's generation resume.
            del pending[name]
        elif counts[identity.uid] == 1:
            ready[name] = identity

    if ready and await notify_memory_server_reload(
        reason="创意工坊角色卡同步",
        resume_derived_task_names=[name for name in added if name in ready],
        workshop_publication_uids={name: identity.uid for name, identity in ready.items()},
    ):
        _acknowledged_publications.update(ready)
        for name in ready:
            del pending[name]


def _retry_workshop_publication(pending: dict[str, _WorkshopPublication], added: list[str]) -> None:
    """Deliver a missed publication once, only to the original, still-live cards."""
    from .unsubscribe import _schedule_memory_retry

    resumes = [name for name in added if name in pending]

    async def recover() -> None:
        async with _ugc_sync_lock:
            await _notify_workshop_publication(get_config_manager(), pending, resumes)
            if pending:
                raise RuntimeError("Workshop publication not acknowledged")

    _schedule_memory_retry(("publish", tuple(sorted(pending.items())), tuple(sorted(resumes))), recover)


# ─── Workshop character-card synchronization ────────────────────────────────────────────────

def _workshop_memory_conflicts(manager, names: tuple[str, ...]) -> set[str]:
    """New Workshop UIDs cannot adopt files left behind by a failed deletion."""
    roots = iter_character_memory_roots(manager)
    patterns = ("{name}", *LEGACY_CHARACTER_MEMORY_FILE_MAP, *LEGACY_CHARACTER_MEMORY_EXTRA_ENTRIES)

    def occupied(path: Path) -> bool:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        # Never follow a link or junction. Plain empty directories can be
        # created by a previous scan and carry no character data.
        if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_reparse_tag", 0):
            return True
        with os.scandir(path) as entries:
            return next(entries, None) is not None

    conflicts = set()
    for name in names:
        try:
            if any(occupied(root / pattern.format(name=name)) for root in roots for pattern in patterns):
                conflicts.add(name)
        except OSError:
            # An unreadable path is not evidence of an empty memory slot.
            conflicts.add(name)
    return conflicts


def _find_casefold_conflict_name(existing_names, candidate_name: str) -> str | None:
    candidate = str(candidate_name or "").strip()
    if not candidate:
        return None
    candidate_casefold = candidate.casefold()
    for existing_name in existing_names:
        normalized_existing = str(existing_name or "").strip()
        if not normalized_existing or normalized_existing == candidate:
            continue
        if normalized_existing.casefold() == candidate_casefold:
            return normalized_existing
    return None


async def _repairable_workshop_model_ref(
    character, item_id, installed_folder, model_type, model_ref, *, card_model_ref,
) -> str | None:
    item_id = str(item_id).strip()
    if (
        not item_id
        or str(get_reserved(character, "character_origin", "source") or "").strip() != "steam_workshop"
        or str(get_reserved(character, "character_origin", "source_id") or "").strip() != item_id
    ):
        return None

    old_ref = get_reserved(character, "character_origin", "model_ref")
    if (
        not isinstance(old_ref, str)
        or old_ref == model_ref
        or not old_ref.startswith(f"/workshop/{item_id}/")
    ):
        return None
    repaired_ref = await asyncio.to_thread(
        _resolve_workshop_model_ref,
        installed_folder, old_ref, model_type, card_model_ref=card_model_ref,
        expected_model_ref=model_ref,
    )
    return old_ref if repaired_ref == model_ref else None


async def _repair_workshop_model_binding(
    character, item_id, installed_folder, model_type, model_ref, *, card_model_ref,
) -> bool:
    old_ref = await _repairable_workshop_model_ref(
        character, item_id, installed_folder, model_type, model_ref, card_model_ref=card_model_ref,
    )
    if old_ref is None:
        return False

    set_reserved(character, "character_origin", "model_ref", model_ref)
    if (
        str(get_reserved(character, "avatar", "asset_source") or "").strip() == "steam_workshop"
        and str(get_reserved(character, "avatar", "asset_source_id") or "").strip() == str(item_id).strip()
        and get_reserved(character, "avatar", model_type, "model_path") == old_ref
    ):
        set_reserved(character, "avatar", model_type, "model_path", model_ref)
    return True


async def sync_workshop_character_cards(
    target_item_id: str | int | None = None,
    restore_deleted: bool = False,
) -> dict:
    """
    Server-side auto-scan of all subscribed and installed Workshop items,
    syncing the .chara.json character cards inside them into the system characters.json.
    
    Equivalent to the frontend's autoScanAndAddWorkshopCharacterCards(), but runs
    in the backend and can be called directly at server startup, without waiting
    for the user to open the Workshop management page.
    
    Returns:
        dict: {"added": int, "backfilled_faces": int, "skipped": int, "errors": int}
    """
    # Reuse characters_router's field-order helper via function-local lazy import, avoiding a top-level router→router dependency,
    # while importing once per synchronization rather than repeating the import path for every .chara.json.
    from main_routers.characters_router import (
        _extract_catgirl_field_order_payload as _extract_field_order,
        _sync_catgirl_field_order as _sync_field_order,
    )

    added_count = 0
    backfilled_face_count = 0
    skipped_count = 0
    error_count = 0
    target_item_id_str = str(target_item_id).strip() if target_item_id is not None else ""
    target_found = not bool(target_item_id_str)
    scanned_item_count = 0
    installed_item_count = 0
    found_character_names: list[str] = []
    added_character_names: list[str] = []
    existing_character_names: list[str] = []
    deleted_character_names_seen: list[str] = []
    restored_deleted_names: list[str] = []
    memory_conflicts: set[str] = set()
    pending_duplicates: set[str] = set()
    ambiguous_visit_names: set[str] = set()
    tombstone_cleanup_deferred = False
    publish_cancelled = False
    pending_publications: dict[str, _WorkshopPublication] = {}
    actually_added_names: list[str] = []

    def _append_unique(bucket: list[str], name: str) -> None:
        normalized_name = str(name or "").strip()
        if normalized_name and normalized_name not in bucket:
            bucket.append(normalized_name)

    def _sync_result(*, blocked_by_write_fence: bool = False, code: str | None = None) -> dict:
        payload = {
            "added": added_count,
            "backfilled_faces": backfilled_face_count,
            "skipped": skipped_count,
            "errors": error_count,
        }
        if blocked_by_write_fence:
            payload["blocked_by_write_fence"] = True
        if tombstone_cleanup_deferred:
            payload["tombstone_cleanup_deferred"] = True
        if target_item_id_str:
            if memory_conflicts:
                payload["memory_conflict_names"] = sorted(memory_conflicts)
            payload.update({
                "target_item_id": target_item_id_str,
                "target_found": target_found,
                "scanned_items": scanned_item_count,
                "installed_items": installed_item_count,
                "found_character_names": found_character_names,
                "added_character_names": added_character_names,
                "existing_character_names": existing_character_names,
                "deleted_character_names": deleted_character_names_seen,
                "restored_deleted_names": restored_deleted_names,
            })
        if code:
            payload["code"] = code
        return payload
    
    try:
        # 1. Retrieve all subscribed Workshop items
        items_result = await get_subscribed_workshop_items()
        
        # Support JSONResponse and ordinary dictionaries
        if isinstance(items_result, JSONResponse):
            # JSONResponse indicates an error; return immediately
            logger.warning("sync_workshop_character_cards: 获取订阅物品失败（返回了 JSONResponse）")
            error_count += 1
            return _sync_result(code="WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE")
        
        if not isinstance(items_result, dict) or not items_result.get('success'):
            logger.warning("sync_workshop_character_cards: 获取订阅物品失败")
            error_count += 1
            return _sync_result(code="WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE")
        
        subscribed_items = items_result.get('items', [])
        if target_item_id_str:
            subscribed_items = [
                item for item in subscribed_items
                if str(item.get('publishedFileId', '')).strip() == target_item_id_str
            ]
            target_found = bool(subscribed_items)
            if not subscribed_items:
                logger.info(
                    "sync_workshop_character_cards: 未找到目标订阅物品 %s",
                    target_item_id_str,
                )
                return _sync_result(code="WORKSHOP_ITEM_NOT_FOUND")
        elif not subscribed_items:
            logger.info("sync_workshop_character_cards: 没有订阅物品，跳过同步")
            return _sync_result()
        
        config_mgr = get_config_manager()

        def _write_fence_blocked_result() -> dict:
            payload = _sync_result(blocked_by_write_fence=True)
            payload["added"] = 0
            return payload

        def _abort_if_write_fence_active(message: str):
            if not is_write_fence_active(config_mgr):
                return None
            logger.info(message)
            return _write_fence_blocked_result()

        async def _clear_restored_existing_tombstones():
            nonlocal error_count
            restored_existing_candidates = [
                tombstone_name
                for character_name, tombstone_name
                in confirmed_recoverable_existing_names.items()
                if character_name not in restored_deleted_names
            ]
            if not restored_existing_candidates:
                return None

            blocked_result = _abort_if_write_fence_active(
                "sync_workshop_character_cards: 移除已存在恢复角色 tombstone 前检测到维护态写围栏，跳过本轮同步并等待后续重试"
            )
            if blocked_result is not None:
                return blocked_result

            try:
                removed_names = await asyncio.to_thread(
                    _remove_deleted_character_tombstones,
                    config_mgr,
                    restored_existing_candidates,
                )
                removed_casefolds = {name.casefold() for name in removed_names}
                for character_name, tombstone_name in (
                    confirmed_recoverable_existing_names.items()
                ):
                    if tombstone_name.casefold() in removed_casefolds:
                        _append_unique(restored_deleted_names, character_name)
                if removed_names:
                    logger.info(
                        "sync_workshop_character_cards: 已移除已存在恢复角色的 tombstone: %s",
                        ", ".join(removed_names),
                    )
            except Exception as tombstone_err:
                error_count += 1
                logger.warning(
                    "sync_workshop_character_cards: 移除已存在恢复角色 tombstone 失败: %s",
                    tombstone_err,
                )
            return None

        blocked_result = _abort_if_write_fence_active(
            "sync_workshop_character_cards: 检测到维护态写围栏，跳过本轮同步并等待后续重试"
        )
        if blocked_result is not None:
            return blocked_result
        
        # Serialize load_characters -> save_characters with the global lock to prevent concurrent overwrites
        async with _ugc_sync_lock:
            characters = await config_mgr.aload_characters()
            if '猫娘' not in characters:
                characters['猫娘'] = {}
            for name in tuple(_acknowledged_publications):
                if name not in characters['猫娘']:
                    _acknowledged_publications.pop(name, None)
            deleted_character_names = _load_deleted_character_names(config_mgr)
            
            pending_added_catgirls = {}
            pending_model_repairs = []
            pending_card_face_writes = {}
            pending_item_ids = {}
            pending_restore_tombstone_names: dict[str, str] = {}
            confirmed_recoverable_existing_names: dict[str, str] = {}
            
            # 2. Iterate over installed items
            for item in subscribed_items:
                scanned_item_count += 1
                installed_folder = item.get('installedFolder')
                if not installed_folder or not os.path.isdir(installed_folder):
                    continue
                installed_item_count += 1
                
                item_id = item.get('publishedFileId', '')
                
                # 3. Scan .chara.json files recursively through subdirectories
                try:
                    chara_files = []
                    for root, _dirs, filenames in os.walk(installed_folder):
                        for filename in filenames:
                            if filename.endswith('.chara.json'):
                                chara_files.append(os.path.join(root, filename))
                    
                    for chara_file_path in chara_files:
                        try:
                            chara_data = await read_json_async(chara_file_path)
                            
                            chara_name_raw = chara_data.get('档案名') or chara_data.get('name')
                            if not chara_name_raw:
                                continue
                            name_validation = validate_character_name(
                                chara_name_raw,
                                # Workshop still contains character cards published before strict naming rules, such as
                                # ``N.E.K.O``. Embedded periods are safe, and existing character paths,
                                # memory, and cloudsave already support them. Relax only periods here; unified validation still
                                # rejects ``..``, trailing periods, path separators, and other unsafe names.
                                allow_dots=True,
                                max_units=PROFILE_NAME_MAX_UNITS,
                            )
                            chara_name = name_validation.normalized
                            if not name_validation.ok:
                                logger.warning(
                                    "sync_workshop_character_cards: 跳过非法角色名 %r (code=%s, 物品 %s)",
                                    chara_name_raw,
                                    name_validation.code,
                                    item_id,
                                )
                                continue
                            _append_unique(found_character_names, chara_name)

                            deleted_name = (
                                chara_name
                                if chara_name in deleted_character_names
                                else _find_casefold_conflict_name(
                                    deleted_character_names,
                                    chara_name,
                                )
                            )
                            if deleted_name is not None:
                                _append_unique(deleted_character_names_seen, chara_name)
                                if restore_deleted:
                                    pending_restore_tombstone_names[chara_name] = deleted_name
                                else:
                                    skipped_count += 1
                                    logger.info(
                                        "sync_workshop_character_cards: 跳过已删除角色 '%s'（tombstone 生效，物品 %s）",
                                        chara_name,
                                        item_id,
                                    )
                                    continue
                            conflict_name = _find_casefold_conflict_name(
                                characters['猫娘'].keys(),
                                chara_name,
                            )
                            # A second copy in the scan is not a published role.
                            # It cannot clear a tombstone or request a UID reload.
                            if chara_name in pending_added_catgirls or conflict_name in pending_added_catgirls:
                                pending_duplicates.add(conflict_name or chara_name)
                                skipped_count += 1
                                continue
                            if conflict_name is not None:
                                _append_unique(existing_character_names, conflict_name)
                                if (
                                    restore_deleted
                                    and chara_name in pending_restore_tombstone_names
                                    and _is_matching_workshop_character(
                                        characters['猫娘'].get(conflict_name) or {},
                                        item_id,
                                    )
                                ):
                                    confirmed_recoverable_existing_names[conflict_name] = (
                                        pending_restore_tombstone_names[chara_name]
                                    )
                                skipped_count += 1
                                logger.warning(
                                    "sync_workshop_character_cards: 跳过大小写折叠冲突角色 '%s'（与 '%s' 共用 casefold，物品 %s）",
                                    chara_name,
                                    conflict_name,
                                    item_id,
                                )
                                continue
                            chara_file_stem = Path(chara_file_path).name[:-11]
                            preview_image_path = find_preview_image_in_folder(
                                installed_folder,
                                chara_name,
                                chara_file_stem,
                            )
                            
                            if chara_name in pending_added_catgirls:
                                skipped_count += 1
                                logger.info(
                                    "sync_workshop_character_cards: 跳过重复待添加角色 '%s'（物品 %s）",
                                    chara_name,
                                    item_id,
                                )
                                continue

                            existing_character = chara_name in characters['猫娘']
                            existing_data = characters['猫娘'].get(chara_name) or {}
                            existing_matches_item = _is_matching_workshop_character(existing_data, item_id)
                            model_binding = _derive_workshop_model_binding(chara_data)
                            binding_model_type = model_binding['binding_model_type']
                            card_model_ref = model_binding['model_ref']
                            subscriber_model_ref = _build_subscriber_workshop_model_ref(item_id, card_model_ref)
                            if (
                                binding_model_type in ('vrm', 'mmd')
                                and (not existing_character or existing_matches_item)
                            ):
                                subscriber_model_ref = await asyncio.to_thread(
                                    _resolve_workshop_model_ref,
                                    installed_folder, subscriber_model_ref, binding_model_type,
                                    card_model_ref=card_model_ref,
                                )

                            # Existing cards are eligible for asset-path repairs and missing covers.
                            if existing_character:
                                _append_unique(existing_character_names, chara_name)
                                if (
                                    get_reserved(existing_data, "character_origin", "source") == "steam_workshop"
                                    and str(get_reserved(existing_data, "character_origin", "source_id")) == str(item_id)
                                ):
                                    identity = _publication_identity(config_mgr, chara_name, existing_data)
                                    if identity and _acknowledged_publications.get(chara_name) != identity:
                                        pending_publications[chara_name] = identity
                                if existing_matches_item and restore_deleted and chara_name in pending_restore_tombstone_names:
                                    confirmed_recoverable_existing_names[chara_name] = (
                                        pending_restore_tombstone_names[chara_name]
                                    )
                                if existing_matches_item:
                                    if (
                                        binding_model_type in ('vrm', 'mmd')
                                        and subscriber_model_ref
                                        and await _repairable_workshop_model_ref(
                                            existing_data, item_id, installed_folder, binding_model_type,
                                            subscriber_model_ref, card_model_ref=card_model_ref,
                                        )
                                    ):
                                        pending_model_repairs.append((
                                            chara_name, item_id, installed_folder, binding_model_type,
                                            subscriber_model_ref, card_model_ref,
                                        ))
                                    try:
                                        blocked_result = _abort_if_write_fence_active(
                                            f"sync_workshop_character_cards: 回填角色卡封面前检测到维护态写围栏，跳过本轮同步并等待后续重试（角色 {chara_name}，物品 {item_id}）"
                                        )
                                        if blocked_result is not None:
                                            return blocked_result
                                        face_created = await to_thread_through_cancellation(
                                            _ensure_workshop_card_face_from_preview,
                                            config_mgr,
                                            chara_name,
                                            preview_image_path,
                                            item,
                                        )
                                        meta_created = False
                                        if not face_created:
                                            blocked_result = _abort_if_write_fence_active(
                                                f"sync_workshop_character_cards: 回填角色卡封面元数据前检测到维护态写围栏，跳过本轮同步并等待后续重试（角色 {chara_name}，物品 {item_id}）"
                                            )
                                            if blocked_result is not None:
                                                return blocked_result
                                            meta_created = await to_thread_through_cancellation(
                                                _ensure_workshop_card_face_meta,
                                                config_mgr,
                                                chara_name,
                                                item,
                                            )
                                        if face_created:
                                            backfilled_face_count += 1
                                            logger.info(
                                                "sync_workshop_character_cards: 已同步角色卡封面 '%s' (来自物品 %s)",
                                                chara_name,
                                                item_id,
                                            )
                                        if meta_created:
                                            logger.info(
                                                "sync_workshop_character_cards: 已补写角色卡封面元数据 '%s' (来自物品 %s)",
                                                chara_name,
                                                item_id,
                                            )
                                    except Exception as face_err:
                                        error_count += 1
                                        logger.warning(
                                            "sync_workshop_character_cards: 回填角色卡封面或元数据失败 %s (物品 %s): %s",
                                            chara_name,
                                            item_id,
                                            face_err,
                                        )
                                skipped_count += 1
                                continue
                            if chara_name in ambiguous_visit_names:
                                skipped_count += 1
                                continue
                            from main_routers.visit_router import character_hooks as visit_hooks

                            visit_block = await visit_hooks.name_block_reason(config_mgr, chara_name)
                            if visit_block is not None:
                                reason, ambiguous_names = visit_block
                                if reason == visit_hooks.NAME_AMBIGUOUS:
                                    # Permanent ambiguity needs the user to delete one of the two characters; log once per name per run
                                    if chara_name not in ambiguous_visit_names:
                                        ambiguous_visit_names.add(chara_name)
                                        logger.warning(
                                            "sync_workshop_character_cards: 同名角色间有无法自动整理的改名（涉及 %s），需先删除其中一个角色才能添加 '%s'，暂跳过 (物品 %s)",
                                            ", ".join(ambiguous_names),
                                            chara_name,
                                            item_id,
                                        )
                                else:
                                    # A deleted same-named character is still retiring visit data: skip creation this round and retry next synchronization
                                    logger.info(
                                        "sync_workshop_character_cards: 同名旧角色的串门数据仍在清理，暂不添加 '%s' (物品 %s)",
                                        chara_name,
                                        item_id,
                                    )
                                skipped_count += 1
                                continue
                            
                            # Build character data, filtering reserved fields
                            catgirl_data = {}
                            skip_keys = ['档案名', *CHARACTER_RESERVED_FIELDS]
                            for k, v in chara_data.items():
                                if k not in skip_keys and v is not None:
                                    catgirl_data[k] = v

                            # Field-creation-order metadata was filtered as reserved; restore it to _reserved.field_order here
                            # using the helper imported once at function entry, or subscription-synced cards lose explicit order,
                            # and numeric-key custom fields reorder by object enumeration after installation.
                            _sync_field_order(catgirl_data, _extract_field_order(chara_data))

                            # Clear voice_id on first import of Workshop characters; Workshop voice_id support is not implemented yet.
                            # Affects new characters only; existing characters skip through the earlier branch.
                            set_reserved(catgirl_data, 'voice_id', '')

                            # Store character origin separately from the currently bound resource's origin:
                            # - character_origin identifies the character's original Workshop item
                            # - avatar.asset_source identifies the currently bound model's source
                            origin_display_name = _derive_workshop_origin_display_name(
                                model_binding.get('display_name_source', ''),
                                chara_name,
                            )

                            if item_id:
                                set_reserved(catgirl_data, 'character_origin', 'source', 'steam_workshop')
                                set_reserved(catgirl_data, 'character_origin', 'source_id', str(item_id))
                                set_reserved(
                                    catgirl_data,
                                    'character_origin',
                                    'display_name',
                                    origin_display_name,
                                )
                                set_reserved(
                                    catgirl_data,
                                    'character_origin',
                                    'model_ref',
                                    subscriber_model_ref,
                                )

                            # If the card contains a recognizable model path, also save current avatar binding information
                            # COMPAT(v1->v2): legacy live2d_item_id is migrated and no longer written as a flat key.
                            if subscriber_model_ref and item_id:
                                set_reserved(catgirl_data, 'avatar', 'asset_source_id', str(item_id))
                                set_reserved(catgirl_data, 'avatar', 'asset_source', 'steam_workshop')
                                set_reserved(
                                    catgirl_data,
                                    'avatar',
                                    'model_type',
                                    model_binding.get('stored_model_type', 'live2d'),
                                )

                                if model_binding.get('binding_model_type') == 'live2d':
                                    set_reserved(catgirl_data, 'avatar', 'live2d', 'model_path', subscriber_model_ref)
                                    set_reserved(catgirl_data, 'avatar', 'vrm', 'model_path', '')
                                    set_reserved(catgirl_data, 'avatar', 'mmd', 'model_path', '')
                                elif model_binding.get('binding_model_type') == 'vrm':
                                    set_reserved(catgirl_data, 'avatar', 'live2d', 'model_path', '')
                                    set_reserved(catgirl_data, 'avatar', 'vrm', 'model_path', subscriber_model_ref)
                                    set_reserved(catgirl_data, 'avatar', 'mmd', 'model_path', '')
                                elif model_binding.get('binding_model_type') == 'mmd':
                                    set_reserved(catgirl_data, 'avatar', 'live2d', 'model_path', '')
                                    set_reserved(catgirl_data, 'avatar', 'vrm', 'model_path', '')
                                    set_reserved(catgirl_data, 'avatar', 'mmd', 'model_path', subscriber_model_ref)
                            
                            # External character cards must not specify local persistent identity.
                            delete_reserved(catgirl_data, "character_id")
                            ensure_catgirl_character_id(catgirl_data)
                            # Workshop synchronization creates a new character with a new stable ID.
                            assign_new_character_uid(catgirl_data)
                            characters['猫娘'][chara_name] = catgirl_data
                            pending_added_catgirls[chara_name] = catgirl_data
                            pending_card_face_writes[chara_name] = {
                                'preview_image_path': preview_image_path,
                                'item': item,
                            }
                            pending_item_ids[chara_name] = item_id
                            added_count += 1
                            logger.info(f"sync_workshop_character_cards: 发现待添加角色卡 '{chara_name}' (来自物品 {item_id})")
                            
                        except Exception as e:
                            logger.warning(f"sync_workshop_character_cards: 处理文件 {chara_file_path} 失败: {e}")
                            error_count += 1
                            
                except Exception as e:
                    logger.warning(f"sync_workshop_character_cards: 扫描文件夹 {installed_folder} 失败: {e}")
                    error_count += 1
            
            # 4. Save and reload character configuration
            saved_characters = False
            if pending_added_catgirls or pending_model_repairs:
                # Startup Workshop synchronization is a background task; scans can be slow while users modify cards
                # or finish initial personality selection. Merge additions and repairs into the latest configuration.
                latest_characters = await config_mgr.aload_characters()
                if not isinstance(latest_characters, dict):
                    logger.warning(
                        "sync_workshop_character_cards: 保存前检测到 characters.json 根对象结构无效（%s），取消本轮同步保存",
                        type(latest_characters).__name__,
                    )
                    added_count = 0
                    error_count += 1
                    return _sync_result()
                latest_catgirls = latest_characters.get('猫娘')
                if not isinstance(latest_catgirls, dict):
                    logger.warning(
                        "sync_workshop_character_cards: 保存前检测到 characters.json 猫娘字段结构无效（%s），取消本轮同步保存",
                        type(latest_catgirls).__name__,
                    )
                    added_count = 0
                    error_count += 1
                    return _sync_result()

                if pending_added_catgirls:
                    latest_deleted_character_names = _load_deleted_character_names(config_mgr)
                    # Manual restore revives a card, not the previous UID's
                    # storage. Check automatic sync too: tombstone writes can fail.
                    occupied_names = await asyncio.to_thread(
                        _workshop_memory_conflicts, config_mgr, tuple(pending_added_catgirls),
                    )
                    actually_added_count = 0
                    skipped_due_to_race_count = 0
                    for pending_name, pending_payload in pending_added_catgirls.items():
                        pending_name_is_deleted = (
                            pending_name in latest_deleted_character_names
                            or _find_casefold_conflict_name(
                                latest_deleted_character_names,
                                pending_name,
                            ) is not None
                        )
                        conflict_name = _find_casefold_conflict_name(
                            latest_catgirls.keys(),
                            pending_name,
                        )
                        if (
                            (pending_name_is_deleted and not restore_deleted)
                            or pending_name in latest_catgirls
                            or conflict_name is not None
                        ):
                            skipped_due_to_race_count += 1
                            if pending_name in latest_catgirls:
                                _append_unique(existing_character_names, pending_name)
                                if (
                                    restore_deleted
                                    and pending_name in pending_restore_tombstone_names
                                    and _is_matching_workshop_character(
                                        latest_catgirls.get(pending_name) or {},
                                        pending_item_ids.get(pending_name, ""),
                                    )
                                ):
                                    confirmed_recoverable_existing_names[pending_name] = (
                                        pending_restore_tombstone_names[pending_name]
                                    )
                            elif conflict_name is not None:
                                _append_unique(existing_character_names, conflict_name)
                                if (
                                    restore_deleted
                                    and pending_name in pending_restore_tombstone_names
                                    and _is_matching_workshop_character(
                                        latest_catgirls.get(conflict_name) or {},
                                        pending_item_ids.get(pending_name, ""),
                                    )
                                ):
                                    confirmed_recoverable_existing_names[conflict_name] = (
                                        pending_restore_tombstone_names[pending_name]
                                    )
                                logger.warning(
                                    "sync_workshop_character_cards: 保存前跳过大小写折叠冲突角色 '%s'（与 '%s' 共用 casefold）",
                                    pending_name,
                                    conflict_name,
                                )
                            continue
                        if pending_name in occupied_names:
                            memory_conflicts.add(pending_name)
                            skipped_count += 1
                            logger.warning("Workshop import skipped: prior character memory may still be present")
                            continue
                        latest_catgirls[pending_name] = pending_payload
                        actually_added_count += 1
                        actually_added_names.append(pending_name)

                    added_count = actually_added_count
                    skipped_count += skipped_due_to_race_count

                repaired_count = 0
                for name, item_id, installed_folder, model_type, model_ref, card_model_ref in pending_model_repairs:
                    if await _repair_workshop_model_binding(
                        latest_catgirls.get(name), item_id, installed_folder, model_type, model_ref,
                        card_model_ref=card_model_ref,
                    ):
                        repaired_count += 1
                if actually_added_names and not latest_characters.get('当前猫娘'):
                    latest_characters['当前猫娘'] = next(iter(latest_catgirls), '')

                if actually_added_names or repaired_count:
                    blocked_result = _abort_if_write_fence_active(
                        "sync_workshop_character_cards: 保存前检测到维护态写围栏，跳过本轮同步并等待后续重试"
                    )
                    if blocked_result is not None:
                        return blocked_result
                    try:
                        if actually_added_names:
                            publish_cancelled = await asave_characters_with_recent_activation(
                                config_mgr,
                                latest_characters,
                                *actually_added_names,
                            )
                            # A later cancellation or missed reload must not
                            # strand the new identity behind a deletion hold.
                            for name in actually_added_names:
                                identity = _publication_identity(config_mgr, name, latest_catgirls[name])
                                if identity is not None:
                                    pending_publications[name] = identity
                        else:
                            await await_retirement(config_mgr.asave_characters(latest_characters))
                    except MaintenanceModeError:
                        logger.info("sync_workshop_character_cards: 保存时进入维护态写围栏，跳过本轮同步并等待后续重试")
                        return _write_fence_blocked_result()

                    saved_characters = True
                    logger.info(f"sync_workshop_character_cards: 已保存，新增 {added_count} 个角色卡，修复 {repaired_count} 个模型路径，回填 {backfilled_face_count} 个封面")

                    for added_name in actually_added_names:
                        _append_unique(added_character_names, added_name)
                        # A second card in the same scan is an existing-name
                        # conflict only once the first card has been published.
                        if added_name in pending_duplicates:
                            _append_unique(existing_character_names, added_name)

                    if restore_deleted and actually_added_names:
                        restored_candidates = {
                            name: pending_restore_tombstone_names[name]
                            for name in actually_added_names
                            if name in pending_restore_tombstone_names
                        }
                        if restored_candidates:
                            try:
                                removed_names = await asyncio.to_thread(
                                    _remove_deleted_character_tombstones,
                                    config_mgr,
                                    list(restored_candidates.values()),
                                )
                                removed_casefolds = {
                                    name.casefold() for name in removed_names
                                }
                                for character_name, tombstone_name in (
                                    restored_candidates.items()
                                ):
                                    if tombstone_name.casefold() in removed_casefolds:
                                        _append_unique(
                                            restored_deleted_names,
                                            character_name,
                                        )
                                if removed_names:
                                    logger.info(
                                        "sync_workshop_character_cards: 已移除手动恢复角色的 tombstone: %s",
                                        ", ".join(removed_names),
                                    )
                            except Exception as tombstone_err:
                                error_count += 1
                                logger.warning(
                                    "sync_workshop_character_cards: 移除手动恢复角色 tombstone 失败: %s",
                                    tombstone_err,
                                )

                    for added_name in actually_added_names:
                        write_info = pending_card_face_writes.get(added_name) or {}
                        write_item = write_info.get('item') if isinstance(write_info, dict) else None
                        write_item_id = write_item.get('publishedFileId', '') if isinstance(write_item, dict) else ''
                        if is_write_fence_active(config_mgr):
                            logger.info(
                                "sync_workshop_character_cards: 角色已保存，但维护态写围栏已开启，跳过角色卡封面生成（角色 %s）",
                                added_name,
                            )
                            continue
                        try:
                            face_created = await to_thread_through_cancellation(
                                _ensure_workshop_card_face_from_preview,
                                config_mgr,
                                added_name,
                                write_info.get('preview_image_path') if isinstance(write_info, dict) else None,
                                write_item,
                            )
                            if face_created:
                                logger.info(
                                    "sync_workshop_character_cards: 已生成角色卡封面 '%s' (来自物品 %s)",
                                    added_name,
                                    write_item_id,
                                )
                            elif write_item:
                                if is_write_fence_active(config_mgr):
                                    logger.info(
                                        "sync_workshop_character_cards: 角色已保存，但维护态写围栏已开启，跳过角色卡封面元数据补写（角色 %s）",
                                        added_name,
                                    )
                                    continue
                                await to_thread_through_cancellation(
                                    _ensure_workshop_card_face_meta,
                                    config_mgr,
                                    added_name,
                                    write_item,
                                )
                        except Exception as face_meta_err:
                            error_count += 1
                            logger.warning(
                                "sync_workshop_character_cards: 补写角色卡封面或元数据失败 %s (物品 %s): %s",
                                added_name,
                                write_item_id,
                                face_meta_err,
                            )

            if saved_characters:
                blocked_result = await _clear_restored_existing_tombstones()
                if blocked_result is not None:
                    tombstone_cleanup_deferred = True
                    logger.warning(
                        "sync_workshop_character_cards: 角色已保存，但 tombstone 清理被维护态写围栏延后"
                    )
                
                try:
                    initialize_character_data = get_initialize_character_data()
                    if initialize_character_data:
                        await initialize_character_data()
                        logger.info("sync_workshop_character_cards: 已重新加载角色配置")
                except Exception as e:
                    logger.warning(f"sync_workshop_character_cards: 重新加载角色配置失败: {e}")
            else:
                blocked_result = await _clear_restored_existing_tombstones()
                if blocked_result is not None:
                    return blocked_result
                if backfilled_face_count > 0:
                    logger.info(f"sync_workshop_character_cards: 无新增角色卡，但已回填 {backfilled_face_count} 个封面")
                else:
                    logger.info("sync_workshop_character_cards: 无需更新，所有角色卡已存在")
            if pending_publications:
                await _notify_workshop_publication(config_mgr, pending_publications, actually_added_names)
        
    except Exception as e:
        # Actual backend exceptions (disk/Steamworks/serialization, etc.) must explicitly indicate synchronization failure,
        # or downstream APIs branching only on business codes misclassify them as
        # WORKSHOP_CHARACTER_NOT_FOUND / NOT_ADDED, making the frontend interpret server failure as
        # 'no character cards in this subscription'. Use a dedicated code, distinct from per-character partial errors.
        logger.error(f"sync_workshop_character_cards: 同步过程出错: {e}", exc_info=True)
        error_count += 1
        if publish_cancelled:
            raise asyncio.CancelledError
        return _sync_result(code="WORKSHOP_SYNC_FAILED")
    finally:
        if pending_publications:
            _retry_workshop_publication(pending_publications, actually_added_names)

    if publish_cancelled:
        raise asyncio.CancelledError
    return _sync_result()


@router.post('/sync-characters')
async def api_sync_workshop_character_cards():
    """
    Manually trigger syncing Workshop character cards into the system.
    Scans the .chara.json in all installed subscribed items and adds the missing character cards.
    """
    try:
        result = await sync_workshop_character_cards()
        if result.get("blocked_by_write_fence"):
            return JSONResponse(
                status_code=503,
                content={
                    "success": False,
                    "code": "WRITE_FENCE_ACTIVE",
                    "error": "当前处于存储维护态，暂时不能同步创意工坊角色卡，请稍后重试。",
                    "added": result.get("added", 0),
                    "backfilled_faces": result.get("backfilled_faces", 0),
                    "skipped": result.get("skipped", 0),
                    "errors": result.get("errors", 0),
                },
            )
        if result.get("code") == "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE":
            return JSONResponse(
                status_code=503,
                content={
                    "success": False,
                    "code": "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE",
                    "error": "获取订阅物品失败，请确认 Steam 客户端已运行并已登录。",
                    **result,
                },
            )
        if result.get("code") == "WORKSHOP_SYNC_FAILED":
            return JSONResponse(
                status_code=500,
                content={
                    "success": False,
                    "code": "WORKSHOP_SYNC_FAILED",
                    "error": "同步创意工坊角色卡时发生内部错误，请稍后重试。",
                    **result,
                },
            )
        return {
            "success": True,
            "added": result["added"],
            "backfilled_faces": result.get("backfilled_faces", 0),
            "skipped": result["skipped"],
            "errors": result["errors"],
            "message": (
                f"同步完成：新增 {result['added']} 个角色卡，"
                f"回填 {result.get('backfilled_faces', 0)} 个封面，"
                f"跳过 {result['skipped']} 个已存在，{result['errors']} 个错误"
            )
        }
    except Exception as e:
        logger.error(f"API sync-characters 失败: {e}")
        return JSONResponse({
            "success": False,
            "error": str(e)
        }, status_code=500)


@router.post('/sync-character/{item_id}')
async def api_sync_single_workshop_character_card(item_id: str):
    """
    Manually add character cards from the specified subscribed item.
    Unlike the startup auto-sync, this entry allows users to restore Workshop
    character cards they previously deleted manually.
    """
    try:
        result = await sync_workshop_character_cards(
            target_item_id=item_id,
            restore_deleted=True,
        )
        if result.get("blocked_by_write_fence"):
            return JSONResponse(
                status_code=503,
                content={
                    "success": False,
                    "code": "WRITE_FENCE_ACTIVE",
                    "error": "当前处于存储维护态，暂时不能同步创意工坊角色卡，请稍后重试。",
                    **result,
                },
            )

        if result.get("code") == "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE":
            return JSONResponse(
                status_code=503,
                content={
                    "success": False,
                    "code": "WORKSHOP_SUBSCRIPTIONS_UNAVAILABLE",
                    "error": "获取订阅物品失败，请确认 Steam 客户端已运行并已登录。",
                    **result,
                },
            )

        if result.get("code") == "WORKSHOP_SYNC_FAILED":
            return JSONResponse(
                status_code=500,
                content={
                    "success": False,
                    "code": "WORKSHOP_SYNC_FAILED",
                    "error": "同步创意工坊角色卡时发生内部错误，请稍后重试。",
                    **result,
                },
            )

        if not result.get("target_found"):
            return JSONResponse(
                status_code=404,
                content={
                    "success": False,
                    "code": result.get("code") or "WORKSHOP_ITEM_NOT_FOUND",
                    "error": "未找到对应的订阅物品，请刷新订阅列表后重试。",
                    **result,
                },
            )

        restored_names = result.get("restored_deleted_names") or []
        if result.get("added", 0) > 0 or restored_names:
            added_names = result.get("added_character_names") or []
            successful_names = []
            for name in [*added_names, *restored_names]:
                if name and name not in successful_names:
                    successful_names.append(name)
            names_text = "、".join(successful_names) if successful_names else "角色卡"
            # Frontend success notices read only added_character_names; restoration that merely clears tombstones
            # previously left it empty, losing the restored name as 'unknown character card'. Write deduplicated successful names
            # back into it while retaining restored_deleted_names from **result.
            return {
                "success": True,
                "message": f"已加入角色卡：{names_text}",
                **result,
                "added_character_names": successful_names,
            }

        existing_names = [
            name for name in (result.get("existing_character_names") or [])
            if name not in restored_names
        ]
        if existing_names:
            return JSONResponse(
                status_code=409,
                content={
                    "success": False,
                    "code": "WORKSHOP_CHARACTER_ALREADY_EXISTS",
                    "error": "角色卡已存在。",
                    **result,
                },
            )

        if not result.get("found_character_names"):
            return JSONResponse(
                status_code=404,
                content={
                    "success": False,
                    "code": "WORKSHOP_CHARACTER_NOT_FOUND",
                    "error": "此订阅内容中未找到可加入的角色卡，请确认内容已下载完成。",
                    **result,
                },
            )

        return JSONResponse(
            status_code=422,
            content={
                "success": False,
                "code": "WORKSHOP_CHARACTER_NOT_ADDED",
                "error": "未加入新的角色卡。",
                **result,
            },
        )
    except Exception as e:
        logger.error(f"API sync-character 失败: {e}")
        return JSONResponse({
            "success": False,
            "error": str(e)
        }, status_code=500)
