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

"""Character configuration mixin.

characters.json load/save (with mtime cache and reserved-field migration)
and the aggregated character data snapshot used by the runtime.
"""
import asyncio
import errno
import json
import os
import time
from collections import Counter
from copy import deepcopy

from utils.file_utils import atomic_write_json

from ._shared import logger
from .persona_payload import (
    _append_persona_guidance_to_prompt,
    _build_effective_character_payload,
    _resolve_effective_character_prompt,
)
from .reserved_schema import (
    ensure_catgirl_character_id,
    ensure_character_uids,
    get_reserved,
    migrate_catgirl_reserved,
    normalize_character_id,
    set_reserved,
    validate_reserved_schema,
)


# A migration whose write-back failed (cloud-save maintenance fence, read-only
# disk) leaves the cache dirty. Retrying the write on every read would cost a
# reload lock, a deepcopy and a rejected save per request for the whole outage,
# so retries back off from the base delay up to the cap.
_CHARACTERS_DIRTY_RETRY_BASE_SECONDS = 30.0
_CHARACTERS_DIRTY_RETRY_MAX_SECONDS = 300.0


def _characters_file_signature(path):
    """Return the cache-validation signature of a characters file.

    A float mtime alone misses a rewrite that lands in the same timestamp tick
    (coarse on Windows), so the cache would keep serving the previous content.
    The nanosecond mtime plus the size catches every rewrite that changes the
    length and narrows same-length collisions to the filesystem's real
    resolution. One ``os.stat`` runs on every cached read; its errors
    (``FileNotFoundError`` for a missing source, another ``OSError`` for an
    unreadable one) drive the dirty-identity fallbacks.
    """
    stat_result = os.stat(path)
    return (stat_result.st_mtime_ns, stat_result.st_size)


def _catgirl_character_ids(characters) -> dict[str, str]:
    """Map each neko name to its valid ``character_id`` in a characters payload."""
    catgirl_map = characters.get("猫娘") if isinstance(characters, dict) else None
    if not isinstance(catgirl_map, dict):
        return {}
    character_ids: dict[str, str] = {}
    for name, catgirl_data in catgirl_map.items():
        character_id = normalize_character_id(
            get_reserved(catgirl_data, "character_id", default="")
        )
        if character_id:
            character_ids[name] = character_id
    return character_ids


class InvalidPageCurrentCharacter(ValueError):
    """A persisted page registry has a durable fallback but an invalid current pointer."""


class CharactersMixin:
    """characters.json access and aggregated character data."""

    # Monotonic time before which a dirty cache is served without retrying its
    # write-back, and the delay that produced it (0 when no failure is pending).
    _characters_dirty_retry_at: float | None = None
    _characters_dirty_retry_delay: float = 0.0

    def _characters_dirty_retry_due_locked(self) -> bool:
        """Whether a dirty cache may retry its write now (hold the cache lock)."""
        retry_at = self._characters_dirty_retry_at
        return retry_at is None or time.monotonic() >= retry_at

    def _note_characters_persist_failure_locked(self) -> None:
        """Back off the next dirty-cache write retry (hold the cache lock)."""
        delay = self._characters_dirty_retry_delay
        delay = (
            _CHARACTERS_DIRTY_RETRY_BASE_SECONDS
            if delay <= 0
            else min(delay * 2, _CHARACTERS_DIRTY_RETRY_MAX_SECONDS)
        )
        self._characters_dirty_retry_delay = delay
        self._characters_dirty_retry_at = time.monotonic() + delay

    def _clear_characters_persist_backoff_locked(self) -> None:
        """Forget any pending write-back backoff (hold the cache lock)."""
        self._characters_dirty_retry_at = None
        self._characters_dirty_retry_delay = 0.0

    # --- Character configuration helpers ---

    def get_default_characters(self):
        """Get default character config data (content values localized per Steam language)"""
        from config import get_localized_default_characters
        return get_localized_default_characters()

    def load_character_binding_snapshot(self, catgirl_name=None):
        """Verify only the selected persisted identity, without auditing other cards."""
        snapshot = self.load_characters()
        selected = str(catgirl_name or snapshot.get("当前猫娘") or "").strip()
        with open(self.get_config_path('characters.json'), 'r', encoding='utf-8') as stream:
            persisted = json.load(stream)
        profiles = persisted.get("猫娘") if isinstance(persisted, dict) else None
        profile = profiles.get(selected) if isinstance(profiles, dict) else None
        if not isinstance(profile, dict) or not normalize_character_id(get_reserved(profile, "character_id", default="")):
            # A user retry after permissions recover must bypass dirty-cache backoff.
            # Only retry when this card lacks a durable ID; unrelated old cards
            # cannot block a selected card whose identity is already persisted.
            self.load_characters(require_authoritative=True)
            with open(self.get_config_path('characters.json'), 'r', encoding='utf-8') as stream:
                persisted = json.load(stream)
            profiles = persisted.get("猫娘") if isinstance(persisted, dict) else None
            profile = profiles.get(selected) if isinstance(profiles, dict) else None
        if not isinstance(profile, dict) or not normalize_character_id(get_reserved(profile, "character_id", default="")):
            raise ValueError("current_catgirl_identity_unavailable")
        # Use the persisted card for both its identity and its personality hash.
        snapshot["猫娘"][selected] = profile
        return snapshot

    def load_characters(
        self,
        character_json_path=None,
        *,
        require_authoritative=False,
        allow_missing_default=True,
    ):
        """Load profiles; authoritative callers reject fallbacks and unpersisted IDs."""
        # Migration results are written back to the file they came from, except
        # when the default lookup fell back to a project/seed copy (the runtime
        # copy is missing): those must land in the runtime config path instead,
        # never in the seed, which is source-controlled or read-only when frozen.
        persist_json_path = character_json_path
        if character_json_path is None:
            character_json_path = str(self.get_config_path('characters.json'))
            runtime_json_path = str(self.get_runtime_config_path('characters.json'))
            persist_json_path = (
                character_json_path
                if os.path.normcase(os.path.abspath(character_json_path))
                == os.path.normcase(os.path.abspath(runtime_json_path))
                else runtime_json_path
            )

        with self._characters_cache_lock:
            cache = self._characters_cache
            cache_path = self._characters_cache_path
            cache_mtime = self._characters_cache_mtime
            cache_dirty = self._characters_dirty
            dirty_retry_due = self._characters_dirty_retry_due_locked()
        if cache is not None and cache_path == character_json_path:
            try:
                current_mtime = _characters_file_signature(character_json_path)
            except OSError:
                current_mtime = None
            if current_mtime == cache_mtime and (
                (not cache_dirty and current_mtime is not None)
                # A dirty cache whose write-back just failed is served as is
                # until the backoff expires; a changed file or an authoritative
                # caller still takes the slow path and retries right away.
                or (cache_dirty and not require_authoritative and not dirty_retry_due)
            ):
                return deepcopy(cache)

        # Slow path: exclusive lock prevents concurrent reads and repeated migration/validation warnings.
        with self._characters_reload_lock:
            # Double-check mtime after acquiring the lock; another thread may already have loaded it.
            with self._characters_cache_lock:
                cache = self._characters_cache
                cache_path = self._characters_cache_path
                cache_mtime = self._characters_cache_mtime
                cache_dirty = self._characters_dirty
            if cache is not None and cache_path == character_json_path:
                source_missing = False
                try:
                    current_mtime = _characters_file_signature(character_json_path)
                except FileNotFoundError:
                    current_mtime = None
                    source_missing = True
                except OSError:
                    current_mtime = None
                if cache_dirty and current_mtime is None and not (
                    allow_missing_default and source_missing and cache_mtime is None
                ):
                    # An unreadable source cannot supersede an unpersisted identity.
                    # Only a never-persisted default may retry creating a missing file.
                    if require_authoritative:
                        if source_missing and not allow_missing_default:
                            raise FileNotFoundError(
                                errno.ENOENT,
                                os.strerror(errno.ENOENT),
                                character_json_path,
                            )
                        raise ValueError("character_config_not_authoritative")
                    return deepcopy(cache)
                if current_mtime == cache_mtime and (
                    current_mtime is not None or cache_dirty
                ):
                    if not cache_dirty:
                        return deepcopy(cache)
                    if not require_authoritative:
                        # Another thread may have just failed the same retry.
                        with self._characters_cache_lock:
                            dirty_retry_due = self._characters_dirty_retry_due_locked()
                        if not dirty_retry_due:
                            return deepcopy(cache)
                    # A prior migration generated a stable character ID but maintenance fencing or transient I/O prevented persistence;
                    # whenever writes resume, retry persistence before handing that identity to subsequent persistent operations.
                    dirty_cache = deepcopy(cache)
                    try:
                        self.save_characters(
                            dirty_cache,
                            character_json_path=persist_json_path,
                        )
                        logger.info("已补写此前未持久化的角色保留字段迁移。")
                    except Exception as persist_err:
                        with self._characters_cache_lock:
                            self._note_characters_persist_failure_locked()
                        if require_authoritative:
                            raise
                        try:
                            from utils.cloudsave_runtime import MaintenanceModeError
                        except Exception:
                            MaintenanceModeError = None
                        if MaintenanceModeError is not None and isinstance(
                            persist_err,
                            MaintenanceModeError,
                        ):
                            logger.debug("角色保留字段迁移仍处于只读阶段: %s", persist_err)
                        else:
                            logger.warning("重试写回角色保留字段迁移失败: %s", persist_err)
                    return dirty_cache

            migration_persistence_allowed = True
            try:
                with open(character_json_path, 'r', encoding='utf-8') as f:
                    character_data = json.load(f)
                try:
                    loaded_mtime = _characters_file_signature(character_json_path)
                except OSError:
                    loaded_mtime = None
            except FileNotFoundError:
                if require_authoritative:
                    raise
                if cache_dirty and cache is not None and cache_path == character_json_path:
                    return deepcopy(cache)
                logger.info("未找到猫娘配置文件 %s，使用默认配置。", character_json_path)
                character_data = self.get_default_characters()
                loaded_mtime = None
            except Exception as e:
                if require_authoritative:
                    raise
                if cache_dirty and cache is not None and cache_path == character_json_path:
                    # Preserve the dirty flag and original mtime for a later retry.
                    return deepcopy(cache)
                logger.error("读取猫娘配置文件出错: %s，使用默认人设。", e)
                # Fault fallback is not authoritative disk content; later migrations may use it in memory only, never overwrite the original file.
                character_data = (
                    deepcopy(cache)
                    if cache is not None
                    and cache_path == character_json_path
                    and not cache_dirty
                    else self.get_default_characters()
                )
                loaded_mtime = None
                migration_persistence_allowed = False

            migrated = False
            if not isinstance(character_data, dict):
                if require_authoritative:
                    raise ValueError("character_config_not_authoritative")
                logger.warning("角色配置文件结构异常（非 dict），使用默认配置。")
                character_data = self.get_default_characters()
                loaded_mtime = None
                migration_persistence_allowed = False
            catgirl_map = character_data.get("猫娘")
            if isinstance(catgirl_map, dict):
                # A dirty cache may hold ids that were already handed out but never
                # written back. A re-read of a rewritten file that still lacks them
                # must keep those identities instead of minting new random ones; a
                # card whose file entry carries its own id keeps that id, and no
                # carried id may collide with an id the file already uses.
                carried_character_ids: dict[str, str] = {}
                if cache_dirty and cache_path == character_json_path:
                    carried_character_ids = _catgirl_character_ids(cache)
                    if carried_character_ids:
                        disk_character_ids = set(
                            _catgirl_character_ids(character_data).values()
                        )
                        carried_character_ids = {
                            name: character_id
                            for name, character_id in carried_character_ids.items()
                            if character_id not in disk_character_ids
                        }
                all_schema_errors: list[str] = []
                used_character_ids: set[str] = set()
                for name, catgirl_data in catgirl_map.items():
                    if not isinstance(catgirl_data, dict):
                        logger.warning("角色 '%s' 配置非 dict，跳过迁移。", name)
                        continue
                    if migrate_catgirl_reserved(catgirl_data):
                        migrated = True
                    carried_id = carried_character_ids.get(name)
                    if (
                        carried_id
                        and carried_id not in used_character_ids
                        and not normalize_character_id(
                            get_reserved(catgirl_data, "character_id", default="")
                        )
                    ):
                        set_reserved(catgirl_data, "character_id", carried_id)
                        migrated = True
                    _, character_id_changed = ensure_catgirl_character_id(
                        catgirl_data,
                        used_ids=used_character_ids,
                    )
                    migrated |= character_id_changed
                    reserved_errors = validate_reserved_schema(catgirl_data.get("_reserved"))
                    for err in reserved_errors:
                        all_schema_errors.append(f"{name}: {err}")
                if all_schema_errors:
                    logger.warning("检测到角色 _reserved 字段结构异常: %s", "; ".join(all_schema_errors))
            if migrated and migration_persistence_allowed:
                try:
                    self.save_characters(character_data, character_json_path=persist_json_path)
                    logger.info("检测到旧版角色保留字段，已自动迁移到 _reserved 结构。")
                except Exception as migrate_err:
                    # character_id must remain stable within this process even during temporary read-only operation;
                    # otherwise each load generates a different identity for the same legacy card. Later successful writes
                    # persist it together with other migration results.
                    with self._characters_cache_lock:
                        self._characters_cache = deepcopy(character_data)
                        self._characters_cache_mtime = loaded_mtime
                        self._characters_cache_path = character_json_path
                        self._characters_dirty = True
                        self._note_characters_persist_failure_locked()
                    if require_authoritative:
                        raise
                    # Maintenance (read-only snapshot phase) forbids persistence; downgrade to debug logging.
                    try:
                        from utils.cloudsave_runtime import MaintenanceModeError
                    except Exception:
                        MaintenanceModeError = None
                    if MaintenanceModeError is not None and isinstance(migrate_err, MaintenanceModeError):
                        logger.debug("角色保留字段迁移在只读阶段跳过持久化: %s", migrate_err)
                    else:
                        logger.warning("自动迁移角色保留字段后写回失败: %s", migrate_err)
            else:
                if migrated and not migration_persistence_allowed:
                    logger.warning("角色配置读取失败，保留原文件并仅在内存中应用保留字段迁移。")
                with self._characters_cache_lock:
                    self._characters_cache = deepcopy(character_data)
                    self._characters_cache_mtime = loaded_mtime
                    self._characters_cache_path = character_json_path
                    self._characters_dirty = False
                    self._clear_characters_persist_backoff_locked()
            return character_data

    def save_characters(
        self, data, character_json_path=None, *, bypass_write_fence: bool = False, seed_cache: bool = True,
    ):
        """Save character configs (sync version, blocks the event loop; use asave_characters on async paths)"""
        if character_json_path is None:
            character_json_path = str(self.get_runtime_config_path('characters.json'))

        if not bypass_write_fence:
            from utils.cloudsave_runtime import assert_cloudsave_writable

            assert_cloudsave_writable(self, operation="save", target="characters.json")

        with self._characters_reload_lock:
            # Ensure the config directory exists.
            self.ensure_config_directory()

            atomic_write_json(character_json_path, data, ensure_ascii=False, indent=2)
            try:
                new_mtime = _characters_file_signature(character_json_path)
            except OSError:
                new_mtime = None
            with self._characters_cache_lock:
                if seed_cache:
                    self._characters_cache = deepcopy(data)
                    self._characters_cache_mtime = new_mtime
                    self._characters_cache_path = character_json_path
                    self._characters_dirty = False
                    self._clear_characters_persist_backoff_locked()
                elif self._characters_cache is not None and self._characters_cache_path == character_json_path:
                    # The pointer changed, but other cards still need the normal
                    # full validation. Preserve pending dirty identities on reload.
                    self._characters_cache['当前猫娘'] = data['当前猫娘']
                    self._characters_cache_mtime = None

        # A new voice or a switch of current character may now reach the CosyVoice
        # worker; import dashscope in the background before its first sentence.
        # Never raises or blocks, and is a no-op outside main_server or once
        # every gated SDK is loaded.
        from utils.module_warmup import request_config_rewarm
        request_config_rewarm("characters", only={"cosyvoice_clone"})

    async def asave_characters(self, data, character_json_path=None, *, bypass_write_fence: bool = False):
        """Async wrapper: the sync version must not run directly on the event loop (atomic_write_json blocks)."""
        return await asyncio.to_thread(
            self.save_characters,
            data,
            character_json_path,
            bypass_write_fence=bypass_write_fence,
        )

    def backfill_character_uids(self) -> bool:
        """Give every stored character a stable ``_reserved.character_uid`` once.

        Runs as an explicit startup step after cloudsave bootstrap/import, never
        from ``load_characters``: a load-time write would make a freshly seeded
        characters.json look user-modified and stop the legacy-root import.
        Only an existing runtime characters.json is touched, and it is written
        (atomically) only when some character lacked a valid id. Returns
        whether anything was written. Raises what ``save_characters`` raises
        (e.g. the cloudsave write fence in maintenance mode).
        """
        character_json_path = str(self.get_runtime_config_path('characters.json'))
        if not os.path.isfile(character_json_path):
            return False
        # load_characters falls back to the default profiles when the file is
        # unreadable or not an object; saving those back would overwrite every
        # user-created profile. Only a file that parses as an object is touched.
        try:
            with open(character_json_path, 'r', encoding='utf-8') as f:
                on_disk = json.load(f)
        except (OSError, ValueError) as read_err:
            logger.warning("角色配置文件无法解析，跳过 character_uid 补发: %s", read_err)
            return False
        if not isinstance(on_disk, dict):
            logger.warning("角色配置文件结构异常（非 dict），跳过 character_uid 补发。")
            return False
        # Write back exactly what was parsed: a second read (load_characters)
        # could hit a transient lock / replacement and silently yield defaults.
        # The raw file may still hold legacy top-level reserved fields; migrate
        # them as load_characters does, so the write below (which also seeds
        # the cache) never stores an unmigrated profile.
        catgirls = on_disk.get('猫娘')
        changed = False
        used_character_ids: set[str] = set()
        if isinstance(catgirls, dict):
            for catgirl_data in catgirls.values():
                if isinstance(catgirl_data, dict):
                    changed |= migrate_catgirl_reserved(catgirl_data)
                    _, theater_id_changed = ensure_catgirl_character_id(
                        catgirl_data, used_ids=used_character_ids,
                    )
                    changed |= theater_id_changed
        changed |= ensure_character_uids(catgirls)
        if not changed:
            return False
        self.save_characters(on_disk, character_json_path=character_json_path)
        logger.info("已为缺少稳定 id 的角色补发 character_uid。")
        return True

    async def abackfill_character_uids(self) -> bool:
        """Async wrapper for ``backfill_character_uids`` (file IO off the event loop)."""
        return await asyncio.to_thread(self.backfill_character_uids)

    # --- Character metadata helpers ---

    def _load_page_character_registry(self, target_name, *, repair_current=False):
        # Page reads need the selected persisted card, not a successful
        # rewrite of every legacy card. Other authoritative readers still
        # require the full registry and its generated identities on disk.
        path = self.get_config_path('characters.json')
        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(
            self.get_runtime_config_path('characters.json'),
        )):
            if repair_current:
                return None
            return self.load_characters(require_authoritative=True)
        with self._characters_reload_lock:
            with open(path, 'r', encoding='utf-8') as stream:
                registry = json.load(stream)
            profiles = registry.get('猫娘') if isinstance(registry, dict) else None
            current = registry.get('当前猫娘') if isinstance(registry, dict) else None
            selected = target_name or (current if isinstance(current, str) else '')
            if not isinstance(profiles, dict):
                raise ValueError('character_config_not_authoritative')
            identifiers = _catgirl_character_ids(registry)
            uses = Counter(identifiers.values())
            if not isinstance(profiles.get(selected), dict):
                if target_name:
                    raise ValueError('character_config_not_authoritative')
                fallback = next((
                    name for name in profiles
                    if name.strip() and identifiers.get(name) and uses[identifiers[name]] == 1
                ), None)
                if fallback is None:
                    raise ValueError('character_config_not_authoritative')
                if not repair_current:
                    raise InvalidPageCurrentCharacter('character_current_pointer_repair_required')
                # Rechecked under the reload and lifecycle locks. Save the full
                # persisted registry, before projecting nonauthoritative cards out.
                registry['当前猫娘'] = fallback
                self.save_characters(registry, character_json_path=str(path), seed_cache=False)
                return registry
            if repair_current:
                return None
            identity = identifiers.get(selected)
            if not identity or uses[identity] != 1:
                # A selected identity that is itself legacy or ambiguous
                # still needs the original write-fenced migration.
                return self.load_characters(require_authoritative=True)
            # Translate existing legacy attributes in this private snapshot;
            # do not mint identities, rewrite the current pointer or save it.
            persisted_profiles = {
                name: profiles[name] for name, card_id in identifiers.items() if uses[card_id] == 1
            }
            for card in persisted_profiles.values():
                migrate_catgirl_reserved(card)
            registry['猫娘'] = persisted_profiles
            return registry

    async def arepair_invalid_page_current(self):
        """The caller holds the character lifecycle lock across this write."""
        repaired = await asyncio.to_thread(self._load_page_character_registry, '', repair_current=True)
        return repaired['当前猫娘'] if repaired is not None else ''

    def get_dialogue_character_prompt(self, name: str) -> str:
        """Project only the selected durable card's instructions and persona preset.

        Never return the owner's card, memory paths, recent history or directives.
        Do not silently substitute the current/default character when this card
        is deleted, ambiguous or unreadable. This is the same prompt projection
        used by get_character_data, not an external-platform persona override.
        """
        if not isinstance(name, str) or not name.strip():
            raise ValueError("character_config_not_authoritative")
        registry = self._load_page_character_registry(name)
        profiles = registry.get("猫娘")
        card = profiles.get(name) if isinstance(profiles, dict) else None
        if not isinstance(card, dict):
            raise ValueError("character_config_not_authoritative")
        return _append_persona_guidance_to_prompt(
            _resolve_effective_character_prompt(card), card,
        )

    async def aget_dialogue_character_prompt(self, name: str) -> str:
        return await asyncio.to_thread(self.get_dialogue_character_prompt, name)

    def get_character_data(self, *, lang: str | None = None, require_authoritative=False, page_target_name=None):
        """Get character base data and related paths.

        ``lang`` renders the synthetic rename-fact fields in that language
        instead of the process language (see ``_build_ai_context_fields``).
        """
        if require_authoritative:
            character_data = (
                self._load_page_character_registry(page_target_name)
                if page_target_name is not None else self.load_characters(require_authoritative=True)
            )
            profiles = character_data.get('猫娘')
            current_name = character_data.get('当前猫娘')
            selected = page_target_name or current_name
            if (
                not isinstance(profiles, dict)
                or not isinstance(selected, str)
                or not isinstance(profiles.get(selected), dict)
            ):
                raise ValueError('character_config_not_authoritative')
        else:
            character_data = self.load_characters()
        defaults = self.get_default_characters()

        raw_catgirls = character_data.get('猫娘')
        has_valid_catgirls = isinstance(raw_catgirls, dict) and bool(raw_catgirls)

        character_data.setdefault('主人', deepcopy(defaults['主人']))
        character_data.setdefault('猫娘', deepcopy(defaults['猫娘']))

        master_basic_config = _build_effective_character_payload(
            character_data.get('主人', {}), entity="master", lang=lang,
        )
        master_name = master_basic_config.get('档案名', defaults['主人']['档案名'])

        effective_catgirls = character_data.get('猫娘')
        if not isinstance(effective_catgirls, dict):
            logger.warning("角色配置 '猫娘' 字段非 dict，将回退到默认角色列表。")
            raw_character_data = deepcopy(defaults['猫娘'])
        elif not effective_catgirls:
            raw_character_data = deepcopy(defaults['猫娘'])
        else:
            raw_character_data = effective_catgirls
        catgirl_names = list(raw_character_data.keys())

        current_catgirl = character_data.get('当前猫娘', '')
        if (require_authoritative and page_target_name and (
            not isinstance(current_catgirl, str) or not isinstance(raw_character_data.get(current_catgirl), dict)
        )):
            # A named preview with a durable card is not evidence of any
            # current role. Return an empty authority without repairing it.
            her_name = ''
        elif current_catgirl and current_catgirl in catgirl_names:
            her_name = current_catgirl
        else:
            her_name = catgirl_names[0] if catgirl_names else ''
            if her_name and current_catgirl != her_name:
                logger.info(
                    "当前猫娘配置无效 ('%s')，已自动切换到 '%s'",
                    current_catgirl,
                    her_name,
                )
                character_data['当前猫娘'] = her_name
                # Rare path (corrupt configuration / deleted neko only): persist synchronously so the fix survives restart.
                # save_characters refreshes the cache internally; no manual synchronization is needed here.
                if has_valid_catgirls:
                    try:
                        self.save_characters(character_data)
                    except Exception as persist_err:
                        logger.warning("自动纠正当前猫娘后写回失败，将仅保留内存修正: %s", persist_err)
                        with self._characters_cache_lock:
                            if self._characters_cache is not None:
                                self._characters_cache['当前猫娘'] = her_name
                            self._characters_dirty = True
                            self._note_characters_persist_failure_locked()

        name_mapping = {'human': master_name, 'system': "SYSTEM_MESSAGE"}
        effective_character_data = {
            name: _build_effective_character_payload(raw_character_data.get(name, {}), lang=lang)
            for name in catgirl_names
        }
        lanlan_prompt_map = {}
        for name in catgirl_names:
            prompt_value = _resolve_effective_character_prompt(raw_character_data.get(name, {}))
            lanlan_prompt_map[name] = _append_persona_guidance_to_prompt(
                prompt_value,
                raw_character_data.get(name, {}),
            )

        memory_base = str(self.memory_dir)
        # Character-specific subdirectory: memory_dir/{name}/.
        import os as _os
        time_store = {name: _os.path.join(memory_base, name, 'time_indexed.db') for name in catgirl_names}
        setting_store = {name: _os.path.join(memory_base, name, 'settings.json') for name in catgirl_names}
        recent_log = {name: _os.path.join(memory_base, name, 'recent.json') for name in catgirl_names}

        return (
            master_name,
            her_name,
            master_basic_config,
            effective_character_data,
            name_mapping,
            lanlan_prompt_map,
            time_store,
            setting_store,
            recent_log,
        )

    async def aget_character_data(self, *, lang: str | None = None, require_authoritative=False, page_target_name=None):
        if require_authoritative:
            kwargs = {'lang': lang, 'require_authoritative': True}
            if page_target_name is not None:
                kwargs['page_target_name'] = page_target_name
            return await asyncio.to_thread(self.get_character_data, **kwargs)
        return await asyncio.to_thread(self.get_character_data, lang=lang)

    def _read_durable_prompt_locale(self, name: str) -> str | None:
        """Read ``memory/{name}/prompt_locale.json`` without creating the directory.

        This is the conversation language persisted for long-lived jobs. Card
        sync must use it when writing rename facts; the process-global language
        flips for the duration of those jobs and would rewrite the same fact.

        A missing or malformed file means no persisted language (``None``).
        Any other ``OSError`` propagates, mirroring the canonical reader in
        ``app/memory_server/locale_state.py``: a transient failure must not
        look like "no locale", or the caller would write the fact in the
        process language.
        """
        if not name:
            return None
        path = os.path.join(str(self.memory_dir), str(name), "prompt_locale.json")
        try:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, UnicodeError):
            return None
        if not isinstance(payload, dict):
            return None
        language = payload.get("language")
        from utils.language_utils import is_supported_language_code, normalize_language_code
        if not is_supported_language_code(language):
            return None
        return normalize_language_code(str(language), format="full")

    async def aload_characters(
        self,
        character_json_path=None,
        *,
        require_authoritative=False,
        allow_missing_default=True,
    ):
        """Async wrapper for load_characters: even a cache hit deepcopies the whole dict;
        with N nekos the copy can take several ms — offload to avoid blocking the event loop."""
        return await asyncio.to_thread(
            self.load_characters,
            character_json_path,
            require_authoritative=require_authoritative,
            allow_missing_default=allow_missing_default,
        )
