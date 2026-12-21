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
"""Evidence flow methods for the memory manager."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import json

import os


from datetime import datetime, timedelta




from utils.cloudsave_runtime import assert_cloudsave_writable


from utils.file_utils import (
    atomic_write_json,
    read_json_async,
)









from memory._reflection.transitions import (
    find_reflection,
)
from memory.introspection import is_permanently_suppressed

from ._shared import (
    logger,
)

class EvidenceFlowMixin:
    @staticmethod
    def _find_reflection_in_list(reflections: list[dict], rid: str) -> dict | None:
        return find_reflection(reflections, rid)

    @staticmethod
    def _compute_evidence_after_delta(
        entry: dict, delta: dict, now_iso: str, source: str = 'unknown',
    ) -> dict:
        from memory.evidence import compute_evidence_snapshot
        return compute_evidence_snapshot(entry, delta, now_iso, source)

    async def aapply_signal(
        self, character_name: str, reflection_id: str, delta: dict, source: str,
        *, commit=None,
    ) -> bool:
        """Mutate one reflection's evidence via EVT_REFLECTION_EVIDENCE_UPDATED.

        record_and_save contract (RFC §3.3.3):
          load → append event → mutate view → save view → advance sentinel.

        Returns True if applied; False if reflection not found (LLM may point
        at a stale id; signals are best-effort).
        """
        from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
        from memory.evidence import signal_target_lock
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection.aapply_signal] event_log 未注入；"
                "ReflectionEngine() 构造时须传入 event_log"
            )

        async with signal_target_lock(self._get_alock(character_name), defer_if_busy=commit is not None):
            reflections_full = await self._aload_reflections_full(character_name)
            entry = self._find_reflection_in_list(reflections_full, reflection_id)
            if entry is None:
                logger.warning(
                    f"[Reflection] {character_name}: aapply_signal 找不到 reflection_id={reflection_id}"
                )
                return False

            from memory.evidence import capture_fact_vote_sources, fact_vote_covered, fact_vote_receipt, recorded_fact_votes, remember_fact_vote
            if delta.get('source_fact_id') and 'source_message_ids' not in delta:
                delta = await capture_fact_vote_sources(delta, os.path.join(self._config_manager.memory_dir, character_name))
            if delta.get('source_fact_id') and fact_vote_covered(recorded_fact_votes(entry), delta.get('source_fact_subject'),
                                                                delta['source_fact_id'], delta.get('source_message_ids')):
                return True
            now_iso = datetime.now().isoformat()
            snapshot = self._compute_evidence_after_delta(
                entry, delta, now_iso, source,
            )
            payload = {
                'reflection_id': reflection_id,
                'reinforcement': snapshot['reinforcement'],
                'disputation': snapshot['disputation'],
                'rein_last_signal_at': snapshot['rein_last_signal_at'],
                'disp_last_signal_at': snapshot['disp_last_signal_at'],
                'sub_zero_days': snapshot['sub_zero_days'],
                'user_fact_reinforce_count': snapshot['user_fact_reinforce_count'],
                'user_confirm_count': snapshot['user_confirm_count'],
                'source': source,
            }
            vote = fact_vote_receipt(entry, snapshot, delta, now_iso)
            if vote:
                payload['fact_vote'] = vote

            def _sync_load(_n: str):
                return reflections_full

            def _sync_mutate(_view):
                remember_fact_vote(entry, vote)
                entry['reinforcement'] = snapshot['reinforcement']
                entry['disputation'] = snapshot['disputation']
                entry['rein_last_signal_at'] = snapshot['rein_last_signal_at']
                entry['disp_last_signal_at'] = snapshot['disp_last_signal_at']
                entry['sub_zero_days'] = snapshot['sub_zero_days']
                entry['user_fact_reinforce_count'] = snapshot['user_fact_reinforce_count']
                entry['user_confirm_count'] = snapshot['user_confirm_count']

            def _sync_save(n: str, view):
                # Gate write behind the same cloudsave check as
                # save_reflections/asave_reflections — the evidence mutation
                # path must honour read-only/maintenance mode (CodeRabbit PR #929).
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{n}/reflections.json",
                )
                atomic_write_json(
                    self._reflections_path(n), view, indent=2, ensure_ascii=False,
                )

            await self._event_log.arecord_and_save(
                character_name, EVT_REFLECTION_EVIDENCE_UPDATED, payload,
                sync_load_view=_sync_load,
                sync_mutate_view=_sync_mutate,
                sync_save_view=_sync_save,
                **({'commit': commit} if commit is not None else {}),
            )
            return True

    async def aincrement_sub_zero(
        self, character_name: str, reflection_id: str, now: datetime,
        *, view_current: Callable[[], Awaitable[bool]] | None = None,
    ) -> int | None:
        """Increment one reflection's `sub_zero_days` via EVT_REFLECTION_EVIDENCE_UPDATED.

        Called by the periodic archive sweep (`memory_server._periodic_archive_sweep_loop`).
        Goes through `arecord_and_save` so the increment is audit-logged
        and replayable — derived state but worth recording.

        Returns the new `sub_zero_days` value if incremented, or None if
        no increment happened (entry not found / protected / already
        incremented today / score >= 0).
        """
        from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
        from memory.evidence import maybe_mark_sub_zero
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection.aincrement_sub_zero] event_log 未注入"
            )

        async with self._get_alock(character_name):
            if view_current is not None and not await view_current():
                return None
            reflections_full = await self._aload_reflections_full(character_name)
            entry = self._find_reflection_in_list(reflections_full, reflection_id)
            if entry is None:
                return None
            # Coderabbit PR #934 round-2 Major #2: probe on a staged copy
            # so the in-memory list is NOT mutated until inside the
            # locked record_and_save critical section. If the event
            # append or save raises, the live entry stays clean (no
            # orphan sub_zero_days increment lacking an audit-log row).
            staged_entry = dict(entry)
            if not maybe_mark_sub_zero(staged_entry, now):
                return None

            new_count = int(staged_entry.get('sub_zero_days', 0) or 0)
            new_date = staged_entry.get('sub_zero_last_increment_date')

            payload = {
                'reflection_id': reflection_id,
                'reinforcement': float(entry.get('reinforcement', 0.0) or 0.0),
                'disputation': float(entry.get('disputation', 0.0) or 0.0),
                'rein_last_signal_at': entry.get('rein_last_signal_at'),
                'disp_last_signal_at': entry.get('disp_last_signal_at'),
                'sub_zero_days': new_count,
                'sub_zero_last_increment_date': new_date,
                'user_fact_reinforce_count': int(
                    entry.get('user_fact_reinforce_count', 0) or 0,
                ),
                'source': 'archive_sweep',
            }

            def _sync_load(_n: str):
                return reflections_full

            def _sync_mutate(_view):
                # Apply staged values to the cached entry only after
                # event append succeeded (record_and_save orders
                # append → mutate → save, so a failure earlier never
                # reaches this callback).
                entry['sub_zero_days'] = new_count
                entry['sub_zero_last_increment_date'] = new_date

            def _sync_save(n: str, view):
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{n}/reflections.json",
                )
                atomic_write_json(
                    self._reflections_path(n), view, indent=2, ensure_ascii=False,
                )

            await self._event_log.arecord_and_save(
                character_name, EVT_REFLECTION_EVIDENCE_UPDATED, payload,
                sync_load_view=_sync_load,
                sync_mutate_view=_sync_mutate,
                sync_save_view=_sync_save,
            )
            return new_count

    async def aarchive_reflection(
        self, character_name: str, reflection_id: str, *, view_current: Callable[[], Awaitable[bool]] | None = None,
    ) -> bool:
        """Move one reflection from main view to a sharded archive file.

        RFC §3.5.6: archiving reuses the ``EVT_REFLECTION_STATE_CHANGED`` event
        (no new event types). Payload carries `from`/`to`/`archive_shard_path`
        so the reconciler can replay the full transition.

        Flow (coderabbit PR #934 round-1 + round-2):
          1. Pre-pick the shard path (deterministic basename for the
             event payload).
          2. record_and_save — atomically removes the entry from the
             active view + appends the state_changed event whose
             payload carries `entry_snapshot` so a crash later is
             recoverable.
          3. aappend_to_shard — writes the snapshot into the shard
             file. If this raises, the next reconciler boot's archive
             handler self-heals by recreating the shard from
             `entry_snapshot` (idempotent, see
             `make_reflection_archive_handler`).

        Returns True if archived; False if `reflection_id` not found or
        the entry is `protected` or permanently suppressed.
        """
        from memory.archive_shards import aappend_to_shard
        from memory.event_log import EVT_REFLECTION_STATE_CHANGED
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection.aarchive_reflection] event_log 未注入；"
                "ReflectionEngine() 构造时须传入 event_log"
            )

        async with self._get_alock(character_name):
            if view_current is not None and not await view_current():
                return False
            reflections_full = await self._aload_reflections_full(character_name)
            entry = self._find_reflection_in_list(reflections_full, reflection_id)
            if entry is None:
                logger.warning(
                    f"[Reflection] {character_name}: aarchive_reflection 找不到 "
                    f"reflection_id={reflection_id}"
                )
                return False
            if entry.get('protected') or is_permanently_suppressed(entry):
                logger.debug(
                    f"[Reflection] {character_name}: aarchive_reflection 跳过 "
                    f"protected/permanently_suppressed reflection_id={reflection_id}"
                )
                return False

            prev_status = entry.get('status', 'pending')
            now = datetime.now()
            now_iso = now.isoformat()

            # Predict shard path BEFORE writing so we can stamp the
            # entry's own `archive_shard_path` field to match its on-disk
            # location. We deep-copy the entry so the in-memory original
            # remains untouched until the event log gates the mutation;
            # otherwise a crash between shard-write and event-append
            # would leave `archived_at` on a still-active entry.
            from memory.archive_shards import apick_today_shard_path
            archive_dir = self._reflections_archive_dir(character_name)
            shard_path = await apick_today_shard_path(archive_dir, now=now)
            shard_basename = os.path.basename(shard_path)
            archive_entry = dict(entry)
            archive_entry['archived_at'] = now_iso
            archive_entry['status'] = 'archived'
            archive_entry['archive_shard_path'] = shard_basename

            payload = {
                'reflection_id': reflection_id,
                'from': prev_status,
                'to': 'archived',
                'archive_shard_path': shard_basename,
                'archived_at': now_iso,
                # Symmetry with aarchive_persona_entry — the reflection
                # archive handler in evidence_handlers.py reads this on
                # every replay and idempotently recreates the shard if
                # it's missing (coderabbit PR #934 round-2 Major #3).
                # Crash between record_and_save and the shard append
                # below is healed on the next reconciler boot.
                'entry_snapshot': archive_entry,
            }

            def _sync_load(_n: str):
                return reflections_full

            def _sync_mutate(view):
                # Drop the archived entry from active list (in-place
                # mutate, since `view` IS `reflections_full`).
                view[:] = [r for r in view if r.get('id') != reflection_id]

            def _sync_save(n: str, view):
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{n}/reflections.json",
                )
                atomic_write_json(
                    self._reflections_path(n), view, indent=2, ensure_ascii=False,
                )

            # ORDER (coderabbit review #934 round-1 + round-2):
            # 1. record_and_save first (commits event + active-view
            #    removal atomically). Avoids the "shard duplicate +
            #    still-active entry" race where a crash between shard
            #    write and view save would let the next sweep
            #    re-archive into a second shard slot.
            # 2. aappend_to_shard second. If THIS step crashes (or
            #    raises), the active view has already lost the entry
            #    but the shard never got it. Self-heal: the
            #    state_changed handler in evidence_handlers.py reads
            #    `entry_snapshot` from the payload and re-creates the
            #    shard on the next reconciler boot — the event log is
            #    the source of truth (RFC §3.11) and the snapshot
            #    keeps the data recoverable.
            await self._event_log.arecord_and_save(
                character_name, EVT_REFLECTION_STATE_CHANGED, payload,
                sync_load_view=_sync_load,
                sync_mutate_view=_sync_mutate,
                sync_save_view=_sync_save,
            )
            await aappend_to_shard(archive_dir, [archive_entry], now=now)
            logger.info(
                f"[Reflection] {character_name}: 归档 reflection {reflection_id} "
                f"(score-driven, prev_status={prev_status}) → {shard_basename}"
            )
            return True

    async def aone_shot_archive_migration(self, character_name: str) -> bool:
        """Migrate legacy flat ``reflections_archive.json`` → sharded dir.

        RFC §3.5.5: idempotent one-shot, runs at startup. Returns True if
        a migration actually happened, False if it was a no-op (file
        absent or sentinel already present).

        Failure logs but does NOT raise — boot must not stall on archive
        migration. Worst case: the flat file stays in place and the next
        boot re-tries.
        """
        from memory.archive_shards import migrate_flat_archive_to_shards_sync
        from utils.cloudsave_runtime import cloudsave_writable_transaction

        def _migrate() -> tuple[bool, int, int]:
            target = f"memory/{character_name}/reflections_archive.json"
            # An active maintenance owner can be awaiting this worker. Do
            # not wait for its transaction when the write is already fenced.
            assert_cloudsave_writable(self._config_manager, operation="archive", target=target)
            source = self._reflections_legacy_archive_path(character_name)
            if not os.path.isfile(source):
                return False, 0, 0
            # The cloud guard and all file operations must run on one worker.
            with cloudsave_writable_transaction(
                self._config_manager, operation="archive", target=target,
            ):
                return migrate_flat_archive_to_shards_sync(
                    source, self._reflections_archive_dir(character_name),
                )

        try:
            migrated, n_entries, n_shards = await asyncio.to_thread(_migrate)
        except Exception as e:
            logger.warning(
                f"[Reflection] {character_name}: 旧 reflections_archive 迁移失败 "
                f"(保留原文件 fallback): {e}"
            )
            return False
        if migrated:
            logger.info(
                f"[Reflection] {character_name}: 旧 reflections_archive 迁移完成 "
                f"({n_entries} 条 → {n_shards} 分片)"
            )
        return migrated

    async def _aload_reflections_full(self, name: str) -> list[dict]:
        """Like aload_reflections(include_archived=True) but also keeps
        `merged` entries. Needed for aapply_signal + score-driven promote
        paths — we need to reach any non-active reflection by id as well."""
        from memory.long_term_sync import require_consistent_views, consistent_view_read
        # The sweep can read outside a write lease. Do not recreate a retired
        # character directory merely to check whether the file exists.
        directory = os.path.join(self._config_manager.memory_dir, name)
        require_consistent_views(directory)
        path = os.path.join(directory, "reflections.json")
        if not await asyncio.to_thread(os.path.exists, path):
            return []
        try:
            with consistent_view_read(path):
                data = await read_json_async(path)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"[Reflection] 加载失败: {e}")
            return []
        if not isinstance(data, list):
            return []
        return [
            self._normalize_reflection(item)
            for item in data if isinstance(item, dict) and 'id' in item
        ]

    async def amanual_review_reflection(
        self,
        character_name: str,
        reflection_id: str,
        decision: str,
        *,
        edited_text: str | None = None,
    ) -> dict | None:
        """Manually confirm, edit, or forget (archive) a reflection from the UI."""
        from memory.event_log import (
            EVIDENCE_SOURCE_USER_CONFIRM,
            EVT_REFLECTION_STATE_CHANGED,
        )

        if decision not in ("confirm", "edit", "forget"):
            raise ValueError(f"Unsupported reflection review decision: {decision}")

        if decision == "forget":
            ok = await self.aarchive_reflection(character_name, reflection_id)
            return {"id": reflection_id, "decision": "forget", "archived": ok} if ok else None

        cleaned = str(edited_text).strip() if edited_text is not None else None
        if decision == "edit" and not cleaned:
            raise ValueError("edited_text is required when decision='edit'")
        if cleaned is not None and len(cleaned) > 1000:
            raise ValueError("Reflection text too long")

        async with self._get_alock(character_name):
            reflections_full = await self._aload_reflections_full(character_name)
            entry = self._find_reflection_in_list(reflections_full, reflection_id)
            if entry is None:
                return None
            prev_status = str(entry.get("status") or "pending")
            now = datetime.now()
            now_iso = now.isoformat()
            text_changed = bool(cleaned and cleaned != entry.get("text"))
            if text_changed:
                from memory.temporal import _parse_iso_safe, to_naive_local
                previous = to_naive_local(_parse_iso_safe(entry.get("updated_at") or entry.get("created_at")))
                # Settings backups order edits at millisecond precision, including after a clock rollback.
                if previous is None:
                    rewrite_at = now_iso
                else:
                    latest = datetime.max.replace(microsecond=999000)
                    next_version = latest if previous >= latest else previous + timedelta(milliseconds=1)
                    rewrite_at = max(now, next_version).isoformat()

            def _apply_text_edit(target: dict) -> None:
                if not text_changed or cleaned is None:
                    return
                from memory._reflection.schema import rewrite_reflection_text
                rewrite_reflection_text(target, cleaned)
                target["updated_at"] = rewrite_at

            if decision == "confirm" and prev_status == "pending":
                if self._event_log is not None:
                    payload = {
                        "reflection_id": reflection_id,
                        "from": prev_status,
                        "to": "confirmed",
                        "source": EVIDENCE_SOURCE_USER_CONFIRM,
                        # Same value the save writes to confirmed_at; replay
                        # uses it to tell a lost save from a later edit.
                        "ts": now_iso,
                    }
                    if text_changed and cleaned is not None:
                        import hashlib
                        payload["rewrite_text_sha256"] = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
                        payload["rewrite_text"] = cleaned
                        payload["rewrite_updated_at"] = rewrite_at
                        payload["previous_text_sha256"] = hashlib.sha256(
                            str(entry.get("text") or "").encode("utf-8"),
                        ).hexdigest()

                    def _sync_load(_n: str):
                        return reflections_full

                    def _sync_mutate(_view):
                        _apply_text_edit(entry)
                        entry["status"] = "confirmed"
                        entry["confirmed_at"] = now_iso

                    def _sync_save(n: str, view):
                        assert_cloudsave_writable(
                            self._config_manager,
                            operation="save",
                            target=f"memory/{n}/reflections.json",
                        )
                        atomic_write_json(
                            self._reflections_path(n), view, indent=2, ensure_ascii=False,
                        )

                    await self._event_log.arecord_and_save(
                        character_name, EVT_REFLECTION_STATE_CHANGED, payload,
                        sync_load_view=_sync_load,
                        sync_mutate_view=_sync_mutate,
                        sync_save_view=_sync_save,
                    )
                else:
                    _apply_text_edit(entry)
                    entry["status"] = "confirmed"
                    entry["confirmed_at"] = now_iso
                    await self.asave_reflections(character_name, reflections_full)
            else:
                _apply_text_edit(entry)
                await self.asave_reflections(character_name, reflections_full)

        if decision == "confirm" and self._event_log is not None:
            from memory.evidence import MANUAL_REFLECTION_CONFIRM_POINTS
            await self.aapply_signal(
                character_name,
                reflection_id,
                {"reinforcement": MANUAL_REFLECTION_CONFIRM_POINTS, "disputation": 0.0},
                source=EVIDENCE_SOURCE_USER_CONFIRM,
            )

        return {
            "id": reflection_id,
            "decision": decision,
            "status": "confirmed" if decision == "confirm" and prev_status == "pending" else prev_status,
            "text": cleaned or entry.get("text"),
        }

    async def amerge_reflections(
        self,
        character_name: str,
        keep_id: str,
        drop_id: str,
        merged_text: str,
    ) -> dict:
        """Atomically update ``keep_id`` with ``merged_text`` and archive ``drop_id`` under one lock."""
        from memory._reflection.schema import rewrite_reflection_text
        from memory.archive_shards import aappend_to_shard, apick_today_shard_path
        from memory.event_log import EVT_REFLECTION_STATE_CHANGED
        from memory.introspection import is_permanently_suppressed

        cleaned = str(merged_text or "").strip()
        if not cleaned or len(cleaned) > 1000:
            raise ValueError("Reflection text must be 1..1000 chars")
        if keep_id == drop_id:
            raise ValueError("keep_id and drop_id must differ")
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection.amerge_reflections] event_log 未注入"
            )

        _INELIGIBLE_STATUSES = ("archived", "merged", "denied")

        async with self._get_alock(character_name):
            reflections_full = await self._aload_reflections_full(character_name)
            keep_entry = self._find_reflection_in_list(reflections_full, keep_id)
            drop_entry = self._find_reflection_in_list(reflections_full, drop_id)
            if (
                keep_entry is None
                or str(keep_entry.get("status") or "pending") in _INELIGIBLE_STATUSES
                or is_permanently_suppressed(keep_entry)
            ):
                raise LookupError("keep_id not found")
            if (
                drop_entry is None
                or str(drop_entry.get("status") or "pending") in _INELIGIBLE_STATUSES
                or is_permanently_suppressed(drop_entry)
            ):
                raise LookupError("drop_id not found")
            if keep_entry.get("protected") or drop_entry.get("protected"):
                raise PermissionError("Protected reflection cannot be merged")
            from memory.scopes import subject_from_entry
            if (
                str(keep_entry.get("entity") or "master") != str(drop_entry.get("entity") or "master")
                or subject_from_entry(keep_entry) != subject_from_entry(drop_entry)
                or str(keep_entry.get("scope") or "") != str(drop_entry.get("scope") or "")
            ):
                raise ValueError("Cannot merge reflections from different subjects or scopes")

            now = datetime.now()
            now_iso = now.isoformat()

            # Prepare archive shard BEFORE mutating reflections.json, then commit both
            # the keep_entry rewrite and drop_id removal in a single atomic record_and_save.
            prev_status = str(drop_entry.get("status") or "pending")
            archive_dir = self._reflections_archive_dir(character_name)
            shard_path = await apick_today_shard_path(archive_dir, now=now)
            shard_basename = os.path.basename(shard_path)
            archive_entry = dict(drop_entry)
            archive_entry["archived_at"] = now_iso
            archive_entry["status"] = "archived"
            archive_entry["archive_shard_path"] = shard_basename
            archive_entry["merged_into"] = keep_id

            import hashlib
            payload = {
                "reflection_id": drop_id,
                "from": prev_status,
                "to": "archived",
                "archive_shard_path": shard_basename,
                "archived_at": now_iso,
                "entry_snapshot": archive_entry,
                "merged_keep_id": keep_id,
                "merged_keep_text_sha256": hashlib.sha256(cleaned.encode("utf-8")).hexdigest(),
                "merged_keep_text": cleaned,
                "merged_keep_status": str(keep_entry.get("status") or "pending"),
                "merged_keep_previous_text_sha256": hashlib.sha256(
                    str(keep_entry.get("text") or "").encode("utf-8"),
                ).hexdigest(),
            }

            def _sync_load(_n: str):
                return reflections_full

            def _sync_mutate(view):
                if cleaned != str(keep_entry.get("text") or ""):
                    rewrite_reflection_text(keep_entry, cleaned)
                view[:] = [r for r in view if r.get("id") != drop_id]

            def _sync_save(n: str, view):
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{n}/reflections.json",
                )
                atomic_write_json(
                    self._reflections_path(n), view, indent=2, ensure_ascii=False,
                )

            await self._event_log.arecord_and_save(
                character_name, EVT_REFLECTION_STATE_CHANGED, payload,
                sync_load_view=_sync_load,
                sync_mutate_view=_sync_mutate,
                sync_save_view=_sync_save,
            )
            await aappend_to_shard(archive_dir, [archive_entry], now=now)
            return {
                "id": keep_id,
                "decision": "edit",
                "status": str(keep_entry.get("status") or "pending"),
                "text": keep_entry.get("text"),
            }
