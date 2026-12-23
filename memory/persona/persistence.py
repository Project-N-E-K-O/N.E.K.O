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
"""Persistence methods for the memory manager."""

from __future__ import annotations

import asyncio

import hashlib

import json

import os









from utils.asyncio_retirement import await_retirement
from utils.cloudsave_runtime import assert_cloudsave_writable


from utils.file_utils import (
    atomic_write_json,
    atomic_write_json_async,
    read_json_async,
)



from ._shared import (
    logger,
)

# Card entries for synthetic ``__ai_context.*`` fields store the fingerprint of
# the events they were rendered from (see ``ai_context_field_fingerprints``).
_CARD_SOURCE_FINGERPRINT_KEY = 'source_fingerprint'


class PersistenceMixin:
    def _persona_path(self, name: str) -> str:
        from memory import ensure_character_dir
        return os.path.join(ensure_character_dir(self._config_manager.memory_dir, name), 'persona.json')

    def _persona_path_readonly(self, name: str) -> str | None:
        from memory import character_dir_is_within_memory_root
        if not name or not character_dir_is_within_memory_root(self._config_manager.memory_dir, name):
            return None
        return os.path.join(str(self._config_manager.memory_dir), name, 'persona.json')

    def _corrections_path(self, name: str) -> str:
        from memory import ensure_character_dir
        return os.path.join(ensure_character_dir(self._config_manager.memory_dir, name), 'persona_corrections.json')

    def _corrections_path_readonly(self, name: str) -> str | None:
        from memory import character_dir_is_within_memory_root
        if not name or not character_dir_is_within_memory_root(self._config_manager.memory_dir, name):
            return None
        return os.path.join(str(self._config_manager.memory_dir), name, 'persona_corrections.json')

    def _clarification_state_path_readonly(self, name: str) -> str | None:
        from memory import character_dir_is_within_memory_root
        if not name or not character_dir_is_within_memory_root(self._config_manager.memory_dir, name):
            return None
        return os.path.join(str(self._config_manager.memory_dir), name, 'clarification_state.json')

    def _persona_archive_dir(self, name: str) -> str:
        """Sharded archive directory for persona entries (RFC §3.5.4).

        New in PR-2 — persona had no archival before this RFC, so there
        is no legacy flat file to migrate (RFC §3.5.5, last paragraph).
        """
        from memory import ensure_character_dir
        from memory.archive_shards import PERSONA_ARCHIVE_DIRNAME
        return os.path.join(
            ensure_character_dir(self._config_manager.memory_dir, name),
            PERSONA_ARCHIVE_DIRNAME,
        )

    def _sync_save_persona_view(self, n: str, view: dict) -> None:
        """`_sync_save` helper for `arecord_and_save` paths on persona.json.

        Context (CodeRabbit PR #936 round-5 Major #1): all event-sourced
        mutation paths in this file follow the record_and_save contract,
        meaning `_sync_mutate_view` mutates `self._personas[n]` IN PLACE
        (the cached dict and the `view` arg are the same object — see
        `_aensure_persona_locked`). If the subsequent `atomic_write_json`
        fails (disk full, cloudsave read-only kicked in mid-call, …), the
        in-memory cache has already taken the mutation while the disk
        still sits at the pre-event state. Subsequent in-process reads
        would serve polluted state.

        Fix: on ANY save-step failure (cloudsave gate raise OR
        atomic_write raise), evict the polluted entry from
        `self._personas`. Next access goes through
        `_aensure_persona_locked` which re-reads from disk — the
        pre-event view. The event is already in the log (append runs
        before mutate, see event_log.record_and_save), so reconciler
        replay on next boot restores the mutation correctly. The
        exception propagates so the caller sees the failure.

        Why both calls share one try (CodeRabbit PR #936 round-6
        Major #1): `_sync_mutate_view` has already mutated the cached
        entry IN PLACE before this helper runs. If
        `assert_cloudsave_writable` raises (cloudsave flipped to
        read-only mid-flight) AFTER mutate but BEFORE atomic_write,
        the polluted cache lingers exactly the same way an
        atomic_write failure would. Wrapping both calls under the
        same evict-on-raise block keeps the "any save-step failure
        ⇒ cache evicted" invariant uniform — no corner where one
        failure mode leaves polluted memory state.

        The cache assignment AFTER atomic_write succeeds is a no-op in
        the common case (view IS self._personas[n]) but kept explicit
        for the rare initialization-race where a concurrent reload may
        have replaced the entry.
        """
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{n}/persona.json",
            )
            atomic_write_json(
                self._persona_path(n), view, indent=2, ensure_ascii=False,
            )
        except Exception:
            # Evict the polluted cache; next _aensure_persona_locked
            # reloads from disk (pre-event state). Reconciler replays
            # the already-appended event on next boot.
            self._personas.pop(n, None)
            raise
        self._personas[n] = view

    def _empty_persona(self) -> dict:
        return {}

    def _is_persona_empty(self, persona: dict) -> bool:
        """Check if all fact/dynamics lists are empty."""
        for section in persona.values():
            if isinstance(section, dict):
                for lst in section.values():
                    if isinstance(lst, list) and lst:
                        return False
        return True

    def ensure_persona(self, name: str) -> dict:
        """Load or create persona. Auto-migrate from legacy settings if needed.

        Every call automatically syncs the character_card entries with characters.json.
        """
        from memory.long_term_sync import require_consistent_views, consistent_view_read
        require_consistent_views(os.path.join(self._config_manager.memory_dir, name))
        if name in self._personas:
            # Synchronize character card on every read.
            if self._sync_character_card(name, self._personas[name]):
                self.save_persona(name, self._personas[name])
            return self._personas[name]

        path = self._persona_path(name)
        if os.path.exists(path):
            try:
                with consistent_view_read(path):
                    with open(path, encoding='utf-8') as f:
                        data = json.load(f)
                if isinstance(data, dict):
                    migrated = self._migrate_v1_entity_keys(data)
                    if self._is_persona_empty(data):
                        self._migrate_from_settings(name, data)
                        migrated = True
                    # After the layout is current and settings are folded in, so
                    # every section is where the archived copies say it is.
                    self._drop_cold_copies(name, data)
                    # Synchronize character card.
                    if self._sync_character_card(name, data):
                        migrated = True
                    if migrated:
                        self.save_persona(name, data)
                    self._personas[name] = data
                    return data
                logger.warning(f"[Persona] {name}: persona 文件不是 dict，忽略")
            except (json.JSONDecodeError, OSError) as e:
                logger.warning(f"[Persona] 加载失败: {e}")

        # Auto-migrate from legacy settings
        persona = self._empty_persona()
        self._migrate_from_settings(name, persona)
        # Settings may still hold an entry archived since; the archived copy wins.
        self._drop_cold_copies(name, persona)
        self._sync_character_card(name, persona)
        self._personas[name] = persona
        self.save_persona(name, persona)
        return persona

    def _drop_cold_copies(self, name: str, persona: dict) -> None:
        """Drop private persona entries also held in the archive shards (cold storage wins)."""
        from memory import cold_store
        directory = os.path.join(self._config_manager.memory_dir, name)
        for subject, section in persona.items():
            if not isinstance(section, dict) or not isinstance(section.get('facts'), list):
                continue
            section['facts'] = cold_store.without_cold_copies(
                directory, 'persona', section['facts'], lambda _row, subject=subject: subject,
            )

    async def aensure_persona(self, name: str) -> dict:
        """Thread-safe wrapper. The two branches that `asave_persona()` to disk —
        first creation and a character-card change — must run under the
        per-character lock; otherwise they race against locked write paths like
        `aadd_fact` / `arecord_mentions` / `aupdate_suppressions` /
        `_resolve_corrections_locked`, and a freshly persisted new fact can be
        clobbered by the lock-free ensure/sync-card branch.

        Call sites already holding `_get_alock(name)` (e.g. inside aadd_fact)
        must use `_aensure_persona_locked` instead, to avoid the deadlock from
        the non-reentrant asyncio.Lock."""
        from memory.long_term_sync import require_consistent_views
        from memory.render_writes import await_render_io, render_write

        require_consistent_views(os.path.join(self._config_manager.memory_dir, name))
        async with self._get_alock(name):
            with render_write(name) as admitted:
                if not admitted:
                    return await self._apeek_persona_locked(name)
                return await await_render_io(self._aensure_persona_locked(name))

    async def apeek_persona(self, name: str) -> dict:
        """Read-only persona lookup; never creates memory/{name}/ or persona.json."""
        from memory.long_term_sync import require_consistent_views
        require_consistent_views(os.path.join(self._config_manager.memory_dir, name))
        async with self._get_alock(name):
            return await self._apeek_persona_locked(name)

    async def _apeek_persona_strict_locked(self, name: str) -> dict | None:
        """Read-only persona lookup that distinguishes missing file from read failure.

        Returns ``_empty_persona()`` when ``persona.json`` does not exist, or
        ``None`` when reading/parsing an existing file fails (e.g. transient
        ``OSError``, truncated JSON, or non-dict root). Snapshot recovery
        fences still propagate ``LongTermMemoryRecoveryRequired``.
        """
        from memory.long_term_sync import require_consistent_views, consistent_view_read
        require_consistent_views(os.path.join(self._config_manager.memory_dir, name))
        if name in self._personas:
            return self._personas[name]
        path = os.path.join(str(self._config_manager.memory_dir), name, 'persona.json')
        try:
            with consistent_view_read(path):
                data = await read_json_async(path)
        except FileNotFoundError:
            return self._empty_persona()
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
            logger.warning(f"[Persona] 只读加载失败: {e}")
            return None
        if isinstance(data, dict):
            self._migrate_v1_entity_keys(data)
            await asyncio.to_thread(self._drop_cold_copies, name, data)
            return data
        logger.warning("[Persona] 只读加载失败: persona.json root is not an object")
        return None

    async def _apeek_persona_locked(self, name: str) -> dict:
        """Read-only persona lookup for callers already holding self._get_alock(name)."""
        data = await self._apeek_persona_strict_locked(name)
        return data if data is not None else self._empty_persona()

    @staticmethod
    def _validate_private_persona_sections(persona: dict) -> None:
        """Refuse malformed private containers before ensure can rewrite them."""
        from memory.scopes import SCOPED_PERSONA_PREFIX
        if not isinstance(persona, dict):
            raise ValueError("persona root is not an object")
        for entity, section in persona.items():
            if not isinstance(entity, str):
                raise ValueError("persona entity is not a string")
            if entity.startswith(SCOPED_PERSONA_PREFIX):
                continue
            if not isinstance(section, dict):
                raise ValueError("persona section is not an object")
            for key in ('facts', 'dynamics'):
                if key in section and not isinstance(section[key], list):
                    raise ValueError("persona facts is not a list")

    async def _aensure_persona_locked(self, name: str, *, strict_read: bool = False) -> dict:
        """Inner body. Caller MUST hold self._get_alock(name)."""
        from memory.long_term_sync import require_consistent_views, consistent_view_read
        require_consistent_views(os.path.join(self._config_manager.memory_dir, name))
        if name in self._personas:
            if strict_read:
                self._validate_private_persona_sections(self._personas[name])
            if await self._async_sync_character_card(name, self._personas[name]):
                await self.asave_persona(name, self._personas[name])
            return self._personas[name]

        path = self._persona_path(name)
        if strict_read:
            # exists() hides permission and other stat failures as False. A
            # strict snapshot must not initialize over inaccessible storage.
            try:
                await asyncio.to_thread(os.stat, path)
                exists = True
            except FileNotFoundError:
                exists = False
        else:
            exists = await asyncio.to_thread(os.path.exists, path)
        if exists:
            try:
                with consistent_view_read(path):
                    data = await read_json_async(path)
                if isinstance(data, dict):
                    if strict_read:
                        self._validate_private_persona_sections(data)
                    migrated = self._migrate_v1_entity_keys(data)
                    if self._is_persona_empty(data):
                        await self._async_migrate_from_settings(name, data)
                        migrated = True
                    # Same order as the sync loader: after layout and settings migration.
                    await asyncio.to_thread(self._drop_cold_copies, name, data)
                    if await self._async_sync_character_card(name, data):
                        migrated = True
                    if migrated:
                        await self.asave_persona(name, data)
                    self._personas[name] = data
                    return data
                if strict_read:
                    raise ValueError("persona root is not an object")
                logger.warning(f"[Persona] {name}: persona 文件不是 dict，忽略")
            except (json.JSONDecodeError, OSError) as e:
                if strict_read:
                    raise
                logger.warning(f"[Persona] 加载失败: {e}")

        persona = self._empty_persona()
        await self._async_migrate_from_settings(name, persona)
        # Settings may still hold an entry archived since; the archived copy wins.
        await asyncio.to_thread(self._drop_cold_copies, name, persona)
        await self._async_sync_character_card(name, persona)
        self._personas[name] = persona
        await self.asave_persona(name, persona)
        return persona

    @staticmethod
    def _migrate_v1_entity_keys(persona: dict) -> bool:
        """One-time migration: rename v1 entity keys and unify inner key to 'facts'.

        - 'user'  → 'master'
        - 'ai'    → 'neko'
        - relationship.dynamics → relationship.facts

        Returns True if any migration was performed.
        """
        changed = False

        # Rename top-level keys
        for old_key, new_key in [('user', 'master'), ('ai', 'neko')]:
            if old_key in persona and new_key not in persona:
                persona[new_key] = persona.pop(old_key)
                changed = True

        # Unify 'dynamics' → 'facts' for any section that still uses it
        for section in persona.values():
            if isinstance(section, dict) and 'dynamics' in section:
                section['facts'] = section.pop('dynamics')
                changed = True

        if changed:
            logger.info("[Persona] v1→v2 entity key 迁移完成 (user→master, ai→neko, dynamics→facts)")
        return changed

    @staticmethod
    def _card_entry_id(entity: str, field_name: str) -> str:
        """Generate a deterministic ID for a character-card entry (hash of entity + field_name)."""
        raw = f"{entity}:{field_name}"
        return f"card_{hashlib.sha256(raw.encode()).hexdigest()[:8]}"

    def _resolve_settings_path(self, name: str) -> str | None:
        from memory import ensure_character_dir
        char_dir = ensure_character_dir(self._config_manager.memory_dir, name)
        settings_path = os.path.join(char_dir, 'settings.json')
        if not os.path.exists(settings_path):
            old_path = os.path.join(str(self._config_manager.memory_dir), f'settings_{name}.json')
            if os.path.exists(old_path):
                return old_path
            return None
        return settings_path

    def _apply_settings_migration(
        self, name: str, persona: dict, master_name: str,
        name_mapping: dict, old_settings: dict,
    ) -> int:
        def _is_migratable(val) -> bool:
            if val is None:
                return False
            if isinstance(val, str):
                return bool(val.strip())
            if isinstance(val, (list, dict, set, tuple)):
                return len(val) > 0
            return True

        def _existing_texts_for(facts_list):
            return {e.get('text', '') for e in facts_list if isinstance(e, dict)}

        explicit_master_keys = {
            k for k in (master_name, (name_mapping or {}).get('human'))
            if isinstance(k, str) and k.strip()
        }
        legacy_master_keys = {"主人", "master"}
        migrated_count = 0
        for section_key, facts_dict in old_settings.items():
            if not isinstance(facts_dict, dict):
                continue
            if section_key in explicit_master_keys:
                target = persona['master']['facts']
            elif section_key == name:
                target = persona['neko']['facts']
            elif section_key in legacy_master_keys:
                target = persona['master']['facts']
            else:
                target = persona['relationship']['facts']

            seen = _existing_texts_for(target)
            for k, v in facts_dict.items():
                if _is_migratable(v):
                    text = f"{k}: {v}"
                    if text not in seen:
                        entry = self._normalize_entry(text)
                        content_hash = hashlib.sha256(text.encode()).hexdigest()[:8]
                        entry['id'] = f"legacy_{content_hash}"
                        entry['source'] = 'settings'
                        target.append(entry)
                        seen.add(text)
                        migrated_count += 1
        return migrated_count

    def _migrate_from_settings(self, name: str, persona: dict) -> None:
        """One-time migration from legacy settings.json to persona format.

        Migrates settings.json only (settings the LLM extracted from
        conversations). Character-card data (characters.json) is synced solely
        by _sync_character_card(); this method no longer touches the card,
        avoiding duplicate entries from two write paths.
        """
        _, _, _, _, name_mapping, _, _, _, _ = (
            self._config_manager.get_character_data()
        )
        master_name = str((name_mapping or {}).get('human') or '').strip()

        for section_key in ('neko', 'master', 'relationship'):
            persona.setdefault(section_key, {}).setdefault('facts', [])

        settings_path = self._resolve_settings_path(name)
        migrated_count = 0
        if settings_path:
            try:
                with open(settings_path, encoding='utf-8') as f:
                    old_settings = json.load(f)
                if isinstance(old_settings, dict):
                    migrated_count = self._apply_settings_migration(
                        name, persona, master_name, name_mapping, old_settings,
                    )
            except Exception as e:
                logger.warning(f"[Persona] {name}: settings.json 读取失败: {e}")

        if migrated_count:
            logger.info(f"[Persona] {name}: 迁移了 {migrated_count} 条 persona 数据（settings）")

    async def _async_migrate_from_settings(self, name: str, persona: dict) -> None:
        _, _, _, _, name_mapping, _, _, _, _ = (
            await self._config_manager.aget_character_data()
        )
        master_name = str((name_mapping or {}).get('human') or '').strip()

        for section_key in ('neko', 'master', 'relationship'):
            persona.setdefault(section_key, {}).setdefault('facts', [])

        settings_path = await asyncio.to_thread(self._resolve_settings_path, name)
        migrated_count = 0
        if settings_path:
            try:
                old_settings = await read_json_async(settings_path)
                if isinstance(old_settings, dict):
                    migrated_count = self._apply_settings_migration(
                        name, persona, master_name, name_mapping, old_settings,
                    )
            except Exception as e:
                logger.warning(f"[Persona] {name}: settings.json 读取失败: {e}")

        if migrated_count:
            logger.info(f"[Persona] {name}: 迁移了 {migrated_count} 条 persona 数据（settings）")

    def _durable_card_sync_locale(self, name: str) -> tuple[bool, str | None]:
        """Language to render this persona's card facts in, read before the card.

        ``get_character_data`` renders rename facts with
        ``get_global_language_full()``. Persona refine and scoped refine
        temporarily set that to the character locale, then the embedding sweep
        and other ensure paths see the process language again. Both paths
        persist the card, so one fact used to flip between the two sentences on
        every 30-minute pass. Rendering in ``prompt_locale.json`` pins it.

        Returns ``(False, None)`` when the locale file exists but could not be
        read this pass; the caller skips the sync, since falling back to the
        process language would rewrite the stored fact. ``(True, None)`` means
        no persisted locale: render in the current language and compare the
        synthetic fields by source fingerprint instead of text.
        """
        reader = getattr(self._config_manager, "_read_durable_prompt_locale", None)
        if not callable(reader):
            return True, None
        try:
            locale = reader(name)
        except Exception:
            return False, None
        if isinstance(locale, str) and locale:
            return True, locale
        return True, None

    def _apply_character_card_sync(
        self, name: str, persona: dict,
        master_basic_config, character_basic_config,
        *, durable_locale: str | None = None,
    ) -> bool:
        """Write the card fields into ``persona``; returns whether anything changed.

        With a ``durable_locale`` the card was rendered in that language and
        every field compares by text. Without one, the synthetic fields were
        rendered in whatever language is current, so they compare by source
        fingerprint instead: the same events in another language are not a
        change, and are not rewritten.
        """
        from config import CHARACTER_RESERVED_FIELDS
        from utils.config_manager import ai_context_field_fingerprints
        excluded_fields = set(CHARACTER_RESERVED_FIELDS)
        changed = False

        def _is_syncable(val) -> bool:
            if val is None:
                return False
            if isinstance(val, str):
                return bool(val.strip())
            if isinstance(val, (list, dict, set, tuple)):
                return len(val) > 0
            return True

        def _build_expected(card_data: dict, entity: str) -> list[tuple[str, str, str | None]]:
            """Build the expected (id, text, source fingerprint) list, preserving card field order."""
            fingerprints = ai_context_field_fingerprints(card_data)
            expected = []
            for k, v in card_data.items():
                if k in excluded_fields or not _is_syncable(v):
                    continue
                if isinstance(v, (dict, set, tuple)):
                    continue
                if isinstance(v, list):
                    v = '、'.join(str(item) for item in v)
                entry_id = self._card_entry_id(entity, k)
                fingerprint = None
                if str(k).startswith("__ai_context."):
                    # Synthesized runtime-context fields (e.g. __ai_context.profile_rename_events):
                    # value already contains a complete sentence with localized labels; never prefix the internal key,
                    # or the bare "__ai_context.xxx: ..." key leaks unchanged into model-facing facts.
                    # Match the dotted prefix precisely to avoid ordinary keys such as __ai_contextual_*.
                    text = str(v)
                    # A user field that merely shares the prefix has no fingerprint.
                    fingerprint = fingerprints.get(str(k))
                else:
                    text = f"{k}: {v}"
                expected.append((entry_id, text, fingerprint))
            return expected

        def _needs_rewrite(entry: dict, text: str, fingerprint: str | None) -> bool:
            if fingerprint is not None and durable_locale is None:
                return entry.get(_CARD_SOURCE_FINGERPRINT_KEY) != fingerprint
            return entry.get('text') != text

        def _stamp_fingerprint(entry: dict, fingerprint: str | None) -> None:
            if fingerprint is None:
                entry.pop(_CARD_SOURCE_FINGERPRINT_KEY, None)
            else:
                entry[_CARD_SOURCE_FINGERPRINT_KEY] = fingerprint

        def _sync_entity(entity: str, card_data: dict) -> bool:
            """Sync a single entity section. Returns whether anything changed."""
            section = persona.setdefault(entity, {})
            facts = section.setdefault('facts', [])
            expected = _build_expected(card_data, entity)
            expected_ids = {eid for eid, _, _ in expected}

            # Separate card and non-card entries.
            existing_card = {}  # id → entry
            other_entries = []
            for entry in facts:
                if isinstance(entry, dict) and entry.get('source') == 'character_card':
                    existing_card[entry.get('id', '')] = entry
                else:
                    other_entries.append(entry)

            # Build the new card-entry list in card order.
            modified = False
            new_card_entries = []
            for eid, text, fingerprint in expected:
                if eid in existing_card:
                    entry = existing_card[eid]
                    if _needs_rewrite(entry, text, fingerprint):
                        old_text = entry.get('text', '')
                        if old_text != text:
                            # Text changed → update.
                            entry['text'] = text
                            # token_count cache derives from text; in-place text mutation here
                            # must invalidate it, or rendering recalculates only after fingerprint
                            # mismatch, wasting an additional sha256
                            # (symmetric with amerge_into's _sync_mutate_entry).
                            self._invalidate_token_count_cache(entry)
                            # Same logic for the embedding cache: a stale
                            # vector under the old text would slip into
                            # cosine-based retrieval matches.
                            self._invalidate_embedding_cache(entry)
                            # Never write persona text to logger.
                            logger.info(f"[Persona] {name}: card 同步更新 [{entity}] (old_len={len(old_text)} new_len={len(text)})")
                            print(f"[Persona] {name}: card 同步更新 [{entity}] \"{old_text[:30]}\" → \"{text[:30]}\"")
                        # An entry written before fingerprints existed gets one here, once.
                        _stamp_fingerprint(entry, fingerprint)
                        modified = True
                    new_card_entries.append(entry)
                else:
                    # New field → create.
                    entry = self._normalize_entry(text)
                    entry['id'] = eid
                    entry['source'] = 'character_card'
                    entry['protected'] = True
                    _stamp_fingerprint(entry, fingerprint)
                    new_card_entries.append(entry)
                    modified = True
                    logger.info(f"[Persona] {name}: card 同步新增 [{entity}] (len={len(text)})")
                    print(f"[Persona] {name}: card 同步新增 [{entity}] \"{text[:40]}\"")

            # Check entries removed from the card.
            removed_ids = set(existing_card.keys()) - expected_ids
            if removed_ids:
                modified = True
                for rid in removed_ids:
                    removed_text = existing_card[rid].get('text', '')
                    logger.info(f"[Persona] {name}: card 同步移除 [{entity}] (len={len(removed_text)})")
                    print(f"[Persona] {name}: card 同步移除 [{entity}] \"{removed_text[:40]}\"")


            if modified:
                # Card entries first, other entries afterward.
                section['facts'] = new_card_entries + other_entries

            return modified

        # Synchronize neko entity.
        if name in (character_basic_config or {}):
            if _sync_entity('neko', character_basic_config[name]):
                changed = True

        # Synchronize master entity.
        if master_basic_config and isinstance(master_basic_config, dict):
            if _sync_entity('master', master_basic_config):
                changed = True

        return changed

    def _sync_character_card(self, name: str, persona: dict) -> bool:
        """Sync character-card entries into the persona head, keeping the order consistent with characters.json.

        Rules:
        1. Read the current characters.json neko/master fields
        2. Generate a deterministic ID for each field (card_{entity}_{hash})
        3. Compare against persona entries with source=='character_card'
        4. Update changed texts, add missing ones, delete those removed from the card
        5. Card entries always sit at the head of the facts list, ordered as in the card

        Returns True if any change was made.
        """
        readable, locale = self._durable_card_sync_locale(name)
        if not readable:
            return False
        try:
            # One read of the character config, rendered in the pinned locale.
            # A second read could fall back to the default characters on a
            # transient error and sync those over the real card.
            _, _, master_basic_config, character_basic_config, _, _, _, _, _ = (
                self._config_manager.get_character_data(lang=locale)
                if locale else self._config_manager.get_character_data()
            )
        except Exception:
            return False
        return self._apply_character_card_sync(
            name, persona, master_basic_config, character_basic_config,
            durable_locale=locale,
        )

    async def _async_sync_character_card(self, name: str, persona: dict) -> bool:
        # Reads prompt_locale.json; keep it off the event loop like the
        # character config read below.
        readable, locale = await asyncio.to_thread(self._durable_card_sync_locale, name)
        if not readable:
            return False
        try:
            _, _, master_basic_config, character_basic_config, _, _, _, _, _ = (
                await self._config_manager.aget_character_data(lang=locale)
                if locale else await self._config_manager.aget_character_data()
            )
        except Exception:
            return False
        return self._apply_character_card_sync(
            name, persona, master_basic_config, character_basic_config,
            durable_locale=locale,
        )

    def save_persona(self, name: str, persona: dict | None = None) -> None:
        """Persist persona to disk; on failure evict the cached entry.

        Round-7 Major (CodeRabbit PR #936): the cache assignment
        happens BEFORE the save step, so any exception from
        `assert_cloudsave_writable` (cloudsave flipped to read-only)
        OR `atomic_write_json` (disk full / IO error) would otherwise
        leave `self._personas[name]` polluted with state that never
        landed on disk. Subsequent in-process reads (incl. sibling
        async writers via the shared cache) would serve the stale
        view until restart.

        Mirrors the eviction-on-save-failure invariant already
        enforced by `_sync_save_persona_view` (round-5/6 fixes) but
        for the non-event-sourced public save paths used by
        `add_fact`, `ensure_persona`'s character-card sync, and
        manual save callers. Same try/except wraps both the
        cloudsave gate and the atomic write so both failure modes
        evict uniformly.
        """
        if persona is None:
            persona = self._personas.get(name, self._empty_persona())
        self._personas[name] = persona
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/persona.json",
            )
            atomic_write_json(
                self._persona_path(name), persona, indent=2, ensure_ascii=False,
            )
        except Exception:
            # Evict the polluted cache entry — next ensure/aensure
            # reload re-reads the (unchanged) on-disk state.
            self._personas.pop(name, None)
            raise

    async def asave_persona(self, name: str, persona: dict | None = None) -> None:
        """Async twin of `save_persona` with the same eviction-on-failure
        contract (round-7 Major, CodeRabbit PR #936)."""
        if persona is None:
            persona = self._personas.get(name, self._empty_persona())
        self._personas[name] = persona
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/persona.json",
            )
            await await_retirement(atomic_write_json_async(
                self._persona_path(name), persona, indent=2, ensure_ascii=False,
            ))
        except (Exception, asyncio.CancelledError):
            self._personas.pop(name, None)
            raise

    async def aget_private_persona_snapshot(self, name: str) -> dict:
        """Detach the retained private fields while holding the character lock.

        This is a knowledge snapshot, not a render: it does not update mentions,
        suppression or evidence. Limits apply during construction, not afterwards.
        """
        from memory.introspection import is_permanently_suppressed
        from memory.scopes import SCOPED_PERSONA_PREFIX, is_legacy_private_entry

        max_bytes = 1024 * 1024
        max_entries = 10_000
        # Compact UTF-8 JSON uses the same encoding as the HTTP response. Count
        # each item as it is detached so no oversized snapshot is accumulated.
        size = len(b'{"sections":[]}')
        count = 0
        sections = []

        def encoded_size(value):
            return len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))

        async with self._get_alock(name):
            persona = await self._aensure_persona_locked(name, strict_read=True)
            if not isinstance(persona, dict):
                raise ValueError("persona root is not an object")
            for entity, section in persona.items():
                if not isinstance(entity, str):
                    raise ValueError("persona entity is not a string")
                if entity.startswith(SCOPED_PERSONA_PREFIX):
                    continue
                if not isinstance(section, dict):
                    raise ValueError("persona section is not an object")
                facts = section.get('facts', [])
                if not isinstance(facts, list):
                    raise ValueError("persona facts is not a list")
                entries = []
                if len(entity) > max_bytes:
                    raise OverflowError("persona snapshot exceeds internal limit")
                section_size = encoded_size({'entity': entity, 'entries': []})
                for entry in facts:
                    if isinstance(entry, str):
                        item = {'id': None, 'text': entry, 'source': 'unknown',
                                'protected': False, 'suppressed': False}
                    elif isinstance(entry, dict):
                        # Introspection retires entries in place (merged or
                        # rejected); they are no longer current knowledge.
                        if not is_legacy_private_entry(entry) or is_permanently_suppressed(entry):
                            continue
                        ident = entry.get('id')
                        text = entry.get('text', '')
                        source = entry.get('source', 'unknown')
                        if source is None or isinstance(source, str) and not source.strip():
                            source = 'unknown'
                        protected = entry.get('protected', False)
                        suppressed = entry.get('suppress', False)
                        if (ident is not None and not isinstance(ident, str)) or not isinstance(text, str) or not isinstance(source, str) or not isinstance(protected, bool) or not isinstance(suppressed, bool):
                            raise ValueError("invalid persona entry fields")
                        item = {'id': (ident or '').strip() or None, 'text': text, 'source': source,
                                'protected': protected, 'suppressed': suppressed}
                    else:
                        raise ValueError("invalid persona entry")
                    if not item['text'].strip():
                        continue
                    if any(len(value) > max_bytes for value in (item['id'] or '', item['text'], item['source'])):
                        raise OverflowError("persona snapshot exceeds internal limit")
                    count += 1
                    section_size += encoded_size(item) + (1 if entries else 0)
                    if count > max_entries or size + section_size + (1 if sections else 0) > max_bytes:
                        raise OverflowError("persona snapshot exceeds internal limit")
                    entries.append(item)
                # Empty sections carry no knowledge and are omitted.
                if entries:
                    size += section_size + (1 if sections else 0)
                    if size > max_bytes:
                        raise OverflowError("persona snapshot exceeds internal limit")
                    sections.append({'entity': entity, 'entries': entries})
        return {'sections': sections}

    def get_persona(self, name: str) -> dict:
        return self.ensure_persona(name)

    async def aget_persona(self, name: str) -> dict:
        return await self.aensure_persona(name)
