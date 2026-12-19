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

"""Per-character language preference for internal conversation templates."""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import JSONResponse

from config import MEMORY_SERVER_PORT
from utils.internal_http_client import get_internal_http_client
from utils.character_memory import character_config_mutation_lock
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.config_manager import get_reserved
from utils.config_manager.reserved_schema import is_valid_character_uid
from utils.file_utils import read_json_tolerating_replace
from utils.language_utils import is_supported_language_code, normalize_language_code
from utils.preferences import aload_ui_language_override
from utils.recent_file import (
    RecentBackupCleanupError,
    RecentFileDeletedError,
    capture_recent_generation,
    clear_recovery_backups_unlocked,
    recent_file_access,
)

from ..shared_state import get_config_manager, get_session_manager
from ..system_router._shared import _validate_local_mutation_request
from ._shared import (
    _read_json_object_or_400,
    _validate_existing_character_path_name,
    logger,
    router,
)
from .crud import _clear_character_recent_history


@dataclass(frozen=True)
class _PendingBackupCleanup:
    generation: tuple[str, int]
    character_uid: str | None
    language: str
    scope: dict[str, os.stat_result] | None

    def retry(self) -> None:
        if self.scope is None:
            # An incomplete directory listing cannot authorize a broader future clear.
            raise RecentBackupCleanupError("Recovery backup selection unavailable")
        with recent_file_access(self.generation[0], expected_generation=self.generation) as path:
            if path != self.generation[0]:
                raise RecentFileDeletedError("Character renamed since language change")
            clear_recovery_backups_unlocked(path, retry_scope=self.scope)


# Like recent generations, these identities are valid only in this process.
# Serialize reads and writes with character_config_mutation_lock.
_pending_backup_cleanups: dict[str, _PendingBackupCleanup] = {}
_CleanupRetry = Literal["skipped", "failed", "succeeded"]


@dataclass
class _LocaleReads:
    """Overlapping GETs for one identity share a high-water mark until the last one exits."""

    active: int = 0
    issued: int = 0
    newest_order: int | None = None
    last_unordered: tuple[int, str | None, str | None] | None = None
    legacy_generation: int | None = None

    def legacy_identity_changed(self) -> bool:
        return (
            self.legacy_generation is not None
            and self.legacy_generation != character_config_mutation_lock.roster_generation
        )


# The recent path includes the data root. Its generation advances on identity
# reuse, independently of ordinary messages being appended to recent.json.
_ReadIdentity = tuple[tuple[str, int], str | None]
_locale_reads: dict[_ReadIdentity, _LocaleReads] = {}


def _report_cleanup_warning(result: dict, *, retryable: bool) -> None:
    result.update(
        success=False, partial_success=True, recovery_backup_cleanup_failed=True,
        recovery_backup_cleanup_pending=retryable,
    )
    result.setdefault("error", "语言偏好已保存，但恢复副本未能全部清理")


class LanguagePreferenceConflictError(Exception):
    """A newer language preference was persisted while this request was in flight.

    This is the designed outcome of the memory server's causal-order check, not
    a server fault, so it must reach the client as 409 instead of being folded
    into the generic 5xx branch.
    """


def _is_superseded_conflict(response) -> bool:
    """Tell this endpoint's causal-order conflict from the server's other 409s."""
    try:
        payload = response.json()
    except Exception:
        return False
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if not isinstance(detail, dict):
        return False
    return detail.get("error_code") == "language_preference_superseded"


async def _request_memory_prompt_locale(
    method: str,
    name: str,
    *,
    language: str | None = None,
) -> dict:
    client = get_internal_http_client()
    url = (
        f"http://127.0.0.1:{MEMORY_SERVER_PORT}/prompt-locale/"
        f"{quote(name, safe='')}"
    )
    if method == "GET":
        response = await client.get(url, timeout=5.0)
    else:
        response = await client.put(
            url,
            json={"language": language},
            timeout=5.0,
        )
    if response.status_code == 409 and _is_superseded_conflict(response):
        # Raised before raise_for_status so the conflict keeps its own identity:
        # the loser of a concurrent write must not be reported as a failure.
        # Every other 409 the memory server can answer with (cloudsave
        # maintenance fence, storage-limited startup) is a retryable failure and
        # must keep falling through to the generic error path below -- reporting
        # those as "superseded" would tell the client to re-read state that was
        # never written.
        raise LanguagePreferenceConflictError(
            "a newer language preference superseded this request"
        )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise RuntimeError("Memory server rejected language preference")
    return payload


async def _load_existing_character(name: str) -> tuple[object, dict]:
    validation_error = _validate_existing_character_path_name(name)
    if validation_error:
        raise ValueError(validation_error)
    config_manager = get_config_manager()
    characters = await config_manager.aload_characters()
    if name not in (characters.get("猫娘") or {}):
        raise LookupError("角色不存在")
    return config_manager, characters


_UNSET_EXPECTED_LANGUAGE = object()


def _extract_character_uid(char_entry: object) -> str | None:
    """Return the character's stored ``character_uid`` (reserved or legacy top-level), or None."""
    if not isinstance(char_entry, dict):
        return None
    raw = get_reserved(char_entry, "character_uid", default=None, legacy_keys=("character_uid",))
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


@dataclass(frozen=True)
class _QueuedWriteIdentity:
    identity: _ReadIdentity
    roster_generation: int | None = None


async def _queued_write_identity(name: str) -> _QueuedWriteIdentity | None:
    """Bind an older client's name-only write before waiting for a roster change."""
    manager = get_config_manager()
    lock = character_config_mutation_lock
    preference_generation = lock.blocking_preference_generation
    # Capture the generation before the file read yields. The read itself
    # could complete after a same-name replacement has already committed.
    generation = capture_recent_generation(Path(manager.memory_dir) / name / "recent.json")
    try:
        # load_characters may migrate/write a roster. Outside the lock use
        # only the published file, with no migration, defaults or cached roles.
        registry = await asyncio.to_thread(
            read_json_tolerating_replace, manager.get_runtime_config_path("characters.json"),
        )
    except (OSError, ValueError):
        return None
    roles = registry.get("猫娘") if isinstance(registry, dict) else None
    entry = roles.get(name) if isinstance(roles, dict) else None
    if not isinstance(entry, dict):
        return None
    uid = _extract_character_uid(entry)
    if preference_generation is not None and (
        preference_generation != lock.roster_generation
        or (lock.locked() and lock.blocking_preference_generation is None)
    ):
        # The file read itself may have observed a replacement, even one
        # with a valid UID. Do not bind the earlier request to that new card.
        return None
    if is_valid_character_uid(uid):
        return _QueuedWriteIdentity((generation, uid))
    if preference_generation is None:
        return None
    return _QueuedWriteIdentity((generation, uid), preference_generation)


async def apply_character_language_preference(
    name: str,
    language: str,
    *,
    expected_language: object = _UNSET_EXPECTED_LANGUAGE,
    expected_character_uid: str | None = None,
    retry_cleanup_only: bool = False,
    queued_identity: _QueuedWriteIdentity | None = None,
) -> dict:
    """Persist one template locale and isolate the next turn from old context.

    When ``expected_language`` (including ``None`` for unset durable locale) or
    ``expected_character_uid`` is provided, the current character identity and
    durable locale are verified atomically inside
    ``character_config_mutation_lock`` before writing; on mismatch a conflict
    dict carrying the fresh ``current_value`` and ``character_uid`` is returned
    without mutating durable state or resetting the session.
    """
    if not is_supported_language_code(language):
        raise ValueError("不支持的语言")
    normalized = normalize_language_code(language, format="full")
    check_expected = expected_language is not _UNSET_EXPECTED_LANGUAGE
    normalized_expected: str | None = None
    if check_expected and expected_language is not None:
        if isinstance(expected_language, str) and is_supported_language_code(expected_language):
            normalized_expected = normalize_language_code(expected_language, format="full")
        else:
            normalized_expected = str(expected_language)
    expected_uid = (
        expected_character_uid.strip()
        if isinstance(expected_character_uid, str) and expected_character_uid.strip()
        else None
    )

    # The characters.json transaction only has to cover the existence check, the
    # recent-file identity token, and the durable write.  Everything after it
    # runs unlocked on purpose: the reconciliation below waits on a
    # cross_server round-trip, and the connector may concurrently be running a
    # *late* recent-clear callback that takes this same lock.  Holding it across
    # the barrier would let this request block the connector it is waiting for,
    # stalling until the barrier timeout.  Identity is still protected after the
    # release by re-validating the character and by the recent-file generation
    # token captured here.
    durable_before: str | None = None
    current_uid: str | None = None
    cleanup_retry: _CleanupRetry | None = None
    # The unqueued path normally acquires synchronously. During a lock
    # handoff locked() can already be false while an older waiter has
    # priority. Never bind a name-only write after such an unseen transaction.
    immediate = expected_uid is None and queued_identity is None and not character_config_mutation_lock.locked()
    transaction = character_config_mutation_lock.roster_generation if immediate else None
    async with character_config_mutation_lock.language_preference():
        if transaction is not None and transaction != character_config_mutation_lock.roster_generation:
            raise LanguagePreferenceConflictError("character transaction overtook a name-only write")
        config_manager, _characters = await _load_existing_character(name)
        char_entry = (_characters.get("猫娘") or {}).get(name)
        current_uid = _extract_character_uid(char_entry)
        recent_path = Path(config_manager.memory_dir) / name / "recent.json"
        admission_generation = capture_recent_generation(recent_path)
        if queued_identity is not None and (
            queued_identity.identity != (admission_generation, current_uid)
            or (
                queued_identity.roster_generation is not None
                and queued_identity.roster_generation != character_config_mutation_lock.roster_generation
            )
        ):
            raise LanguagePreferenceConflictError("unconfirmed character identity after waiting for a write")
        if expected_uid is not None and current_uid != expected_uid:
            try:
                durable_before, _order_before = await _read_durable_locale(name)
            except Exception:
                durable_before = None
            return {
                "success": False,
                "conflict": True,
                "drifted": True,
                "current_value": durable_before,
                "previous_language": durable_before,
                "character_uid": current_uid,
            }
        if check_expected:
            durable_before, _order_before = await _read_durable_locale(name)
            if durable_before != normalized_expected:
                return {
                    "success": False,
                    "conflict": True,
                    "drifted": True,
                    "current_value": durable_before,
                    "previous_language": durable_before,
                    "character_uid": current_uid,
                }
        if retry_cleanup_only:
            # Reselecting a warning must not switch a language changed in another
            # window or start a new history clear. Only retry the captured files.
            current, order = await _read_durable_locale(name)
            if current != normalized:
                raise LanguagePreferenceConflictError("cleanup language superseded")
            memory_result = {"changed": False, "previous_language": current, "order": order}
        else:
            # Even a timed-out PUT can land remotely. Retire only this identity's
            # in-flight snapshots, including on a same-value rewrite.
            _locale_reads.pop((admission_generation, current_uid), None)
            memory_result = await _request_memory_prompt_locale(
                "PUT",
                name,
                language=normalized,
            )
        if memory_result.get("previous_language") is None and durable_before is not None:
            memory_result = dict(memory_result)
            memory_result["previous_language"] = durable_before
        key = admission_generation[0]
        pending = _pending_backup_cleanups.get(key)
        if pending is not None:
            if pending.generation != admission_generation or pending.character_uid != current_uid:
                _pending_backup_cleanups.pop(key)
            elif not memory_result.get("changed") and pending.language == normalized:
                # A same-value PUT never resets history or the pending message queue.
                try:
                    if not await _durable_write_still_owned(name, normalized, _write_order(memory_result)):
                        # /new_dialog can advance the order without changing the
                        # preference. Keep the selection for a later, owned retry.
                        cleanup_retry = "skipped"
                    else:
                        assert_cloudsave_writable(
                            config_manager, operation="save", target=f"memory/{name}/recent.json",
                        )
                        await asyncio.to_thread(pending.retry)
                        _pending_backup_cleanups.pop(key)
                        cleanup_retry = "succeeded"
                except RecentFileDeletedError:
                    _pending_backup_cleanups.pop(key, None)
                except LanguagePreferenceConflictError:
                    raise
                except Exception as exc:
                    cleanup_retry = "failed"
                    logger.warning("Recovery backup cleanup retry incomplete: %s", type(exc).__name__)

    return await _reconcile_after_language_change(
        name,
        normalized,
        config_manager,
        memory_result=memory_result,
        admission_generation=admission_generation,
        write_order=_write_order(memory_result),
        character_uid=current_uid,
        cleanup_retry=cleanup_retry,
        retry_cleanup_only=retry_cleanup_only,
    )


async def _reconcile_after_language_change(
    name: str,
    normalized: str,
    config_manager: object,
    *,
    memory_result: dict,
    admission_generation: tuple[str, int],
    write_order: int | None,
    character_uid: str | None = None,
    cleanup_retry: _CleanupRetry | None = None,
    retry_cleanup_only: bool = False,
) -> dict:
    result = {
        "success": True,
        "language": normalized,
        "previous_language": memory_result.get("previous_language"),
        "changed": bool(memory_result.get("changed")),
        "recent_history_cleared": False,
        "session_reset": False,
    }
    if character_uid is not None:
        result["character_uid"] = character_uid

    # A panel retry is scoped to old backups, even if the current session's
    # live locale has drifted since the original request.
    session_manager = None if retry_cleanup_only else get_session_manager()
    manager = session_manager.get(name) if session_manager else None
    live_language = getattr(manager, "user_language", None) if manager is not None else None
    normalized_live_language = (
        normalize_language_code(live_language, format="full")
        if isinstance(live_language, str) and is_supported_language_code(live_language)
        else None
    )
    # An unset manager locale is *absence of evidence*, not evidence that the
    # history was rendered in the process locale.  Startup creates a manager for
    # every character with ``user_language=None``, and such a manager sends
    # neither ``language`` nor ``render_language`` to /new_dialog, which then
    # falls back to the character's own durable preference -- so the existing
    # context was rendered in the durable locale, whatever the global locale is.
    # Whether that durable locale actually changed is exactly what ``changed``
    # already reports, so a manager with no locale of its own must not
    # contribute an isolation signal here.
    live_locale_changed = (
        normalized_live_language is not None
        and normalized_live_language != normalized
    )
    needs_explicit_promotion = manager is not None and not getattr(
        manager,
        "_user_language_explicit",
        False,
    )
    manager_needs_reconciliation = live_locale_changed or needs_explicit_promotion
    if manager_needs_reconciliation:
        try:
            manager.set_user_language(normalized)
        except Exception as exc:
            logger.warning(
                "刷新当前会话语言失败: name=%s err=%s",
                name,
                exc,
                exc_info=True,
            )
            result.update({
                "success": False,
                "partial_success": True,
                "session_sync_failed": True,
                "error": "语言偏好已保存，但当前会话语言刷新失败",
            })

    # Only a real change of the *durable* locale may clear recent history.  A
    # live-locale mismatch alone (the manager drifted from the persisted value,
    # e.g. a same-value UI-language PUT) is repaired by the setter above and
    # must never destroy conversation history: the durable preference did not
    # move, so there is no language switch to isolate from.  This also covers a
    # setter that updated the live locale and then raised -- the live state now
    # matches the unchanged durable locale, and the failure is already surfaced
    # as ``partial_success``. A cleanup retry only touches pre-switch backups.
    if not result["changed"]:
        if cleanup_retry == "failed":
            _report_cleanup_warning(result, retryable=True)
        if live_locale_changed or cleanup_retry is not None:
            # After live realignment or cleanup, the response still has to
            # prove this language is the durable one: a session start can
            # persist a newer locale while this request is in flight, and that
            # must surface as a conflict rather than a stale success.
            await _finalize_freshness(name, normalized, result)
        if retry_cleanup_only and cleanup_retry in (None, "skipped") and result["success"]:
            # A stale panel request cannot claim cleanup on the strength of
            # a same-language read, even when the preference itself is current.
            result.update(success=False, error_code="recovery_backup_cleanup_unavailable")
        return result

    # This is intentionally a partial reset: recent conversation text can steer
    # language choice, while durable facts/persona must survive the preference
    # change.  The callback may run twice after a connector timeout: once as the
    # immediate fallback and once after a late settlement.  Both writes are
    # intentional, so the late old-session write can never become the final state.
    recent_clear_lock = asyncio.Lock()

    async def clear_recent_after_settlement() -> None:
        # One uniform path now that the caller no longer holds the config lock:
        # whoever runs this callback (this request's fallback, or the connector
        # task after a late settlement) takes the transaction itself.
        async with recent_clear_lock, character_config_mutation_lock.language_preference():
            try:
                await _load_existing_character(name)
            except LookupError:
                return
            # Last gate *before* the destructive write.  Two concurrent PUTs can
            # interleave so that the older one is still notifying/ending its
            # captured session while the newer one commits, finishes its own
            # reset and lets a fresh conversation start.  The recent-generation
            # token only moves on identity changes, so it would happily accept
            # this late clear and delete that new conversation.  Checking
            # ownership inside the same transaction that performs the clear is
            # what makes the two mutually exclusive.  A read failure fails
            # closed: skipping isolation is recoverable, deleting a live
            # conversation is not.
            if not await _durable_write_still_owned(name, normalized, write_order):
                logger.info(
                    "语言偏好已被更新的请求取代，跳过迟到的近期上下文清理: name=%s",
                    name,
                )
                return
            try:
                await _clear_character_recent_history(
                    config_manager,
                    name,
                    expected_generation=admission_generation,
                )
            except RecentBackupCleanupError as exc:
                key = admission_generation[0]
                if exc.scope is None:
                    # A later scan could include backups created after this clear.
                    # Warn once and retire any selection from an earlier switch.
                    _pending_backup_cleanups.pop(key, None)
                else:
                    # Even an empty snapshot may need a directory sync retry.
                    _pending_backup_cleanups[key] = _PendingBackupCleanup(
                        admission_generation, character_uid, normalized, exc.scope,
                    )
                _report_cleanup_warning(result, retryable=exc.scope is not None)
            except RecentFileDeletedError:
                # The name was renamed/deleted/reused after this PUT was
                # admitted.  A late old-session callback must not recreate
                # or clear the newer identity's recent history.
                return
            else:
                _pending_backup_cleanups.pop(admission_generation[0], None)
            result["recent_history_cleared"] = True

    # ``is_active`` remains false while start_session owns its in-flight setup.
    # Calling end_session with the resulting unguarded ``None`` snapshot can
    # clear that startup's queued input or tear down the session it just promoted.
    # Let the startup keep its lifecycle ownership; the durable/live language
    # update above and the guarded recent-history clear below still take effect.
    if manager is not None and not getattr(manager, "is_starting", False):
        expected_session = (
            getattr(manager, "session", None)
            if getattr(manager, "is_active", False)
            else None
        )
        if expected_session is not None:
            notify_session_ended = getattr(
                manager,
                "send_session_ended_by_server",
                None,
            )
            if callable(notify_session_ended):
                try:
                    await notify_session_ended()
                except Exception as exc:
                    logger.warning(
                        "语言切换前通知前端结束当前会话失败: name=%s err=%s",
                        name,
                        exc,
                        exc_info=True,
                    )
                    result.update({
                        "success": False,
                        "partial_success": True,
                        "session_sync_failed": True,
                        "error": "语言偏好已保存，但前端会话状态可能未完整重置",
                    })
        try:
            # Even an already-inactive manager may still have old messages queued
            # in cross_server.  Settle that queue without invoking unguarded
            # lifecycle teardown; the manager rechecks idle state under its lock
            # in case a start began after the snapshot above.
            if expected_session is None:
                await manager.settle_session_memory_if_idle(
                    clear_recent_after_settlement,
                )
            else:
                await manager.end_session(
                    by_server=True,
                    expected_session=expected_session,
                    after_memory_settlement=clear_recent_after_settlement,
                )
            if expected_session is not None:
                result["session_reset"] = True
        except Exception as exc:
            logger.warning(
                "语言切换后结算并结束当前会话失败: name=%s err=%s",
                name,
                exc,
                exc_info=True,
            )
            if expected_session is not None and not getattr(manager, "is_active", False):
                result["session_reset"] = True
            result.update({
                "success": False,
                "partial_success": True,
                "session_sync_failed": True,
                "error": "语言偏好已保存，但当前会话未能完整重置",
            })
        reset_circuit = getattr(manager, "reset_session_start_circuit", None)
        if expected_session is not None and callable(reset_circuit):
            try:
                reset_circuit()
            except Exception as exc:
                logger.warning(
                    "重置语言切换后的会话熔断状态失败: name=%s err=%s",
                    name,
                    exc,
                )

    # No manager, a stale-session guard, or an early lifecycle failure can return
    # before the queued callback runs.  Clear immediately in that case; if a
    # barrier was queued, it remains armed and will clear once more after any
    # delayed old-session settlement.
    if not result["recent_history_cleared"]:
        try:
            await clear_recent_after_settlement()
        except Exception as exc:
            logger.warning(
                "清理语言切换前的近期上下文失败: name=%s err=%s",
                name,
                exc,
                exc_info=True,
            )
            result.update({
                "success": False,
                "partial_success": True,
                "error": "语言偏好已保存，但近期上下文清理失败",
            })

    await _finalize_freshness(name, normalized, result)
    return result


def _write_order(payload: dict) -> int | None:
    order = payload.get("order")
    if isinstance(order, int) and not isinstance(order, bool):
        return order
    return None


async def _read_durable_locale(name: str) -> tuple[str | None, int | None]:
    """Return the durable locale and the write order that produced it."""
    current = await _request_memory_prompt_locale("GET", name)
    durable = current.get("language")
    language = (
        normalize_language_code(durable, format="full")
        if is_supported_language_code(durable)
        else None
    )
    return language, _write_order(current)


async def _durable_write_still_owned(
    name: str,
    normalized: str,
    expected_order: int | None,
) -> bool:
    """Report whether *this specific write* is still the newest one.

    Guards the destructive clear, where equal locale strings are NOT enough: a
    second window saving the same language gets ``changed: false`` on a fast
    path and may already have let a new conversation start, so a stale callback
    comparing values would clear that conversation.  The causal write order
    identifies the individual write.

    A newer order also covers the ordinary ``/new_dialog`` locale write: once
    another session has begun, this callback has no business clearing anything.
    """
    language, current_order = await _read_durable_locale(name)
    if language != normalized:
        return False
    if expected_order is None or current_order is None:
        # Ownership cannot be established, and the caller guards a destructive
        # step, so fail closed rather than fall back to the value comparison
        # this check exists to replace.
        logger.warning(
            "语言偏好写序缺失，无法确认归属: name=%s expected=%s current=%s",
            name,
            expected_order,
            current_order,
        )
        return False
    return current_order == expected_order


async def _durable_language_still_ours(name: str, normalized: str) -> bool:
    """Report whether the server still holds the language this request wrote.

    Deliberately compares the *value*, not the write order.  This decides what
    the response tells the client, and the honest answer is "is my language the
    durable one".  Ordinary session activity advances the order without changing
    the language -- ``/new_dialog`` re-persists the same explicit locale on every
    session start, hot swap and proactive turn -- so an order comparison here
    reports a conflict that never happened and pushes the card manager into a
    needless distrust-and-rehydrate cycle.

    An empty value is not benign: a character deleted or renamed during the
    unlocked settlement takes prompt_locale.json with it.
    """
    language, _order = await _read_durable_locale(name)
    return language == normalized


async def _finalize_freshness(name: str, normalized: str, result: dict) -> None:
    """Refuse to report plain success for a preference we cannot vouch for.

    Reconciliation runs outside the transaction, so a second window can commit a
    newer locale while this request is still settling.  Returning 200 with the
    older language would let a late-arriving response overwrite the frontend's
    shared local cache with a value the server no longer holds, and a later
    websocket session could then re-publish that obsolete preference.

    A read failure is neither "current" nor "superseded".  Reporting success
    would publish an unverified language; reporting a conflict would claim
    something we did not observe.  Say so explicitly instead, so the client can
    re-read rather than cache.
    """
    # Both checks belong to ONE transaction.  Reading the locale outside it and
    # only then taking the lock leaves a window where a second PUT commits a
    # newer locale in between -- this request would wait, revalidate only the
    # name, and publish a language the server no longer holds.  Acquiring the
    # lock first also makes the identity check meaningful: a matching locale is
    # not proof the character is still there, since a delete or rename can
    # commit after the memory server read prompt_locale.json.  Nothing may
    # await between these two and the return.
    async with character_config_mutation_lock.language_preference():
        try:
            matches = await _durable_language_still_ours(name, normalized)
        except LanguagePreferenceConflictError:
            raise
        except Exception as exc:
            logger.warning(
                "语言偏好写入后校验失败，无法确认是否仍是最新: name=%s err=%s",
                name,
                exc,
            )
            result.update({
                "success": False,
                "partial_success": True,
                "freshness_unverified": True,
                "error": "语言偏好已保存，但无法确认是否仍是最新",
            })
            return
        if not matches:
            raise LanguagePreferenceConflictError(
                "a newer language preference superseded this request"
            )
        await _load_existing_character(name)


def _language_conflict_response() -> JSONResponse:
    return JSONResponse(
        {
            "success": False,
            "error_code": "language_preference_superseded",
            "error": "已有更新的语言偏好生效",
        },
        status_code=409,
    )


async def _load_read_identity(name: str) -> _ReadIdentity:
    # Both calls run under the transaction: loading a legacy character can
    # migrate and write its reserved fields back to characters.json.
    config_manager, characters = await _load_existing_character(name)
    generation = capture_recent_generation(Path(config_manager.memory_dir) / name / "recent.json")
    return generation, _extract_character_uid(characters["猫娘"][name])


async def _read_language_preference(name: str) -> dict:
    async with character_config_mutation_lock.language_preference():
        identity = await _load_read_identity(name)
        generation, uid = identity
        reads = _locale_reads.get(identity)
        if reads is None or reads.legacy_identity_changed():
            # A legacy name and recent generation are insufficient to distinguish
            # an identical replacement. Only roster-preserving preference work
            # can overlap this snapshot without invalidating it.
            reads = _locale_reads[identity] = _LocaleReads(
                legacy_generation=(
                    None if is_valid_character_uid(uid) else character_config_mutation_lock.roster_generation
                ),
            )
        reads.active += 1
        reads.issued += 1
        ticket = reads.issued
    try:
        # Resolve the fallback first: a delayed UI read must not postpone an
        # already-obsolete response to a new-dialog locale change in memory.
        ui_language = await aload_ui_language_override()
        payload = await _request_memory_prompt_locale("GET", name)
        async with character_config_mutation_lock.language_preference():
            current = await _load_read_identity(name)
            if current != identity or _locale_reads.get(identity) is not reads or reads.legacy_identity_changed():
                raise LanguagePreferenceConflictError("character or preference changed during read")
            if is_valid_character_uid(uid):
                payload["character_uid"] = uid
            pending = _pending_backup_cleanups.get(generation[0])
            if (
                pending is not None and pending.generation == generation
                and pending.language == payload.get("language")
                and pending.character_uid == uid
            ):
                payload["recovery_backup_cleanup_pending"] = True
            payload["effective_language"] = (
                payload.get("language") or ui_language or payload.get("effective_language")
            )
            order = _write_order(payload)
            if reads.newest_order is not None and (order is None or order < reads.newest_order):
                raise LanguagePreferenceConflictError("newer durable preference already observed")
            reads.newest_order = order
            if order is None:
                # Old memory servers omit the write order. Only competing
                # replies with different values need a local request tie-break.
                previous = reads.last_unordered
                if previous is None or ticket > previous[0]:
                    reads.last_unordered = (ticket, payload.get("language"), payload["effective_language"])
                elif previous[1:] != (payload.get("language"), payload["effective_language"]):
                    raise LanguagePreferenceConflictError("newer legacy preference already observed")
        return payload
    finally:
        # No await here: cancellation must also drop the last reader, without
        # removing a new batch admitted after an intervening write.
        reads.active -= 1
        if not reads.active and _locale_reads.get(identity) is reads:
            del _locale_reads[identity]


@router.get("/character/{name}/language-preference")
async def get_character_language_preference(name: str):
    try:
        return await _read_language_preference(name)
    except LanguagePreferenceConflictError:
        return _language_conflict_response()
    except ValueError as exc:
        return JSONResponse(
            {"success": False, "error": str(exc)},
            status_code=400,
        )
    except LookupError as exc:
        return JSONResponse(
            {"success": False, "error": str(exc)},
            status_code=404,
        )
    except Exception as exc:
        logger.warning("读取角色语言偏好失败: name=%s err=%s", name, exc)
        return JSONResponse(
            {"success": False, "error": "读取语言偏好失败"},
            status_code=503,
        )


@router.put("/character/{name}/language-preference")
async def set_character_language_preference(name: str, request: Request):
    payload, error_response = await _read_json_object_or_400(request)
    if error_response is not None:
        return error_response
    validation_error = _validate_local_mutation_request(
        request,
        payload=payload,
        error_defaults={"success": False},
    )
    if validation_error is not None:
        return validation_error
    try:
        retry_only = payload.get("retry_cleanup_only", False)
        if not isinstance(retry_only, bool):
            raise ValueError("重试清理标记必须是布尔值")
        # Omission is the legacy contract. An explicit empty or malformed
        # identity must not fall back to a name-only write.
        identity = {}
        if "character_uid" in payload:
            if not is_valid_character_uid(payload["character_uid"]):
                return _language_conflict_response()
            identity["expected_character_uid"] = payload["character_uid"]
        elif character_config_mutation_lock.locked():
            queued = await _queued_write_identity(name)
            if queued is None:
                return _language_conflict_response()
            identity["queued_identity"] = queued
        result = await apply_character_language_preference(
            name,
            payload.get("language"),
            retry_cleanup_only=retry_only,
            **identity,
        )
        if result.get("conflict"):
            return _language_conflict_response()
        if result.get("error_code") == "recovery_backup_cleanup_unavailable":
            return JSONResponse(result, status_code=409)
        return JSONResponse(
            result,
            status_code=(
                200
                if result.get("success") or result.get("partial_success")
                else 500
            ),
        )
    except LanguagePreferenceConflictError:
        # Expected race, not a fault: another window persisted a newer value.
        # Log at info and let the client re-read instead of rolling its control
        # back to a value that is already stale.
        logger.info("角色语言偏好被更新的请求取代: name=%s", name)
        return _language_conflict_response()
    except ValueError as exc:
        return JSONResponse(
            {"success": False, "error": str(exc)},
            status_code=400,
        )
    except LookupError as exc:
        return JSONResponse(
            {"success": False, "error": str(exc)},
            status_code=404,
        )
    except Exception as exc:
        logger.exception("保存角色语言偏好失败: name=%s", name)
        return JSONResponse(
            {"success": False, "error": "保存语言偏好失败"},
            status_code=503,
        )
