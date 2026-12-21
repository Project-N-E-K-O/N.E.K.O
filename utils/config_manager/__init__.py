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
"""Config file management package.

Manages config file storage locations and migration. Formerly the monolithic
``utils/config_manager.py`` (5.3k lines); now split by domain:

- ``_shared``: package logger, ``LocalStateDirectoryError``, ``_as_bool``
- ``tier_resolver``: read-only slot descriptors and model routing for one snapshot
- ``mutation_service``: unified ``ConfigMutationService`` for atomic JSON
  writes, lock ordering, write-fence checks, cache invalidation, and
  cancellation-safe ``save_*`` / ``asave_*`` async duals
- ``reserved_schema``: pure ``_reserved`` field helpers (get/set/delete,
  validate, migrate, flatten)
- ``persona_payload``: persona synthesis + YUI/live2d legacy helpers
- ``storage_roots`` / ``migrations`` / ``characters`` / ``voice_storage`` /
  ``core_config`` / ``quota`` / ``workshop``: one mixin each, assembled into
  the single ``ConfigManager`` class below.

The import path ``utils.config_manager`` and every top-level symbol are
unchanged -- this facade re-exports them all.

Monkeypatch compatibility notes:

- The ``ConfigManager`` class is ASSEMBLED HERE so its identity is unchanged
  and ``patch.object(ConfigManager, ...)`` / ``patch("utils.config_manager.
  ConfigManager.<method>")`` keep working. All class-level shared state
  (quota locks, notifier slot, geo caches, state-file versions) lives on
  this final class as its single owner; mixin methods that name the class
  explicitly resolve it late through this facade.
- The singleton block (``_config_manager`` / ``get_config_manager`` and the
  module-level convenience functions) intentionally stays in this module:
  their function ``__globals__`` must be THIS module dict so that existing
  ``patch("utils.config_manager._config_manager", ...)`` calls in tests keep
  rebinding the very name those functions resolve at call time.
- The stdlib/third-party imports below are re-exported on purpose:
  tests patch e.g. ``utils.config_manager.sys.platform`` and
  ``utils.config_manager.Path.home`` through this module's attributes.
- Cross-module helpers that existing tests patch through this facade
  (``check_custom_tts_voice_allowed`` and the ``utils.api_config_loader``
  getters) are resolved late through this facade inside the mixins, so
  ``patch("utils.config_manager.<helper>")`` keeps intercepting those
  call sites after the split.

Run directly with ``python -m utils.config_manager`` (replaces the former
``python utils/config_manager.py``).
"""
import sys  # noqa: F401
import os  # noqa: F401
import json  # noqa: F401
import re  # noqa: F401
import shutil  # noqa: F401
import threading
import asyncio  # noqa: F401
import time  # noqa: F401
import math  # noqa: F401
import uuid  # noqa: F401
from datetime import date  # noqa: F401
from copy import deepcopy  # noqa: F401
from pathlib import Path  # noqa: F401
from urllib.parse import urlparse, urlunparse  # noqa: F401

from config import (  # noqa: F401
    APP_NAME,
    CONFIG_FILES,
    DEFAULT_CONFIG_DATA,
    GEOIP_FORCE_NON_MAINLAND,
    RESERVED_FIELD_SCHEMA,
)
from config.prompts.prompts_chara import get_character_prompt, is_default_prompt  # noqa: F401
from utils.api_config_loader import (  # noqa: F401
    get_core_api_profiles,
    get_assist_api_profiles,
    get_assist_api_key_fields,
    get_livestream_config,
    is_livestream_active,
)
from utils.custom_tts_adapter import check_custom_tts_voice_allowed  # noqa: F401
from utils.doubao_tts import DOUBAO_VOICE_STORAGE_KEY  # noqa: F401
from utils.file_utils import atomic_write_json  # noqa: F401
from utils.gptsovits_config import normalize_gsv_api_url  # noqa: F401
from utils.voice_config import read_legacy_voice_id  # noqa: F401
from utils.logger_config import get_module_logger  # noqa: F401
from utils.tts.native_voice_registry import (  # noqa: F401
    is_free_lanlan_app_route,
    is_saveable_native_voice,
)
from utils.persona_presets import PERSONA_OVERRIDE_FIELDS  # noqa: F401
from utils.steam_state import get_steamworks  # noqa: F401

from ._shared import (  # noqa: F401
    LocalStateDirectoryError,
    _as_bool,
    logger,
)
from .reserved_schema import (  # noqa: F401
    _legacy_live2d_name_from_model_path,
    _legacy_live2d_to_model_path,
    assign_new_character_uid,
    delete_reserved,
    ensure_catgirl_character_id,
    ensure_character_uids,
    flatten_reserved,
    get_character_uid,
    get_reserved,
    is_valid_character_uid,
    migrate_catgirl_reserved,
    normalize_character_id,
    new_character_uid,
    set_reserved,
    validate_reserved_schema,
)
from .persona_payload import (  # noqa: F401
    DEFAULT_YUI_LIVE2D_MODEL_PATH,
    _AI_CONTEXT_RENAME_EVENT_FIELD,
    _DEPRECATED_FREE_YUI_VOICE_IDS,
    _append_persona_guidance_to_prompt,
    _build_ai_context_fields,
    _build_effective_character_payload,
    _get_default_yui_free_voice_id,
    _get_persona_override,
    _has_generated_persona_selection_prompt,
    _is_default_yui_character,
    _join_profile_rename_old_names,
    _normalize_live2d_model_path,
    _normalize_persona_override_profile,
    _resolve_effective_character_prompt,
    _unique_ai_context_field_name,
    ai_context_field_fingerprints,
    ensure_default_yui_voice_for_free_api,
    is_default_free_voice_id,
    strip_generated_persona_selection_prompt,
)
from .characters import CharactersMixin
from .core_config import CoreConfigMixin
from .migrations import MigrationsMixin
from .mutation_service import (  # noqa: F401
    ConfigMutationService,
    RetryMutationOutcome,
    create_fork_safe_lock,
    create_fork_safe_rlock,
    get_mutation_service,
    run_async_mutation,
)
from .quota import QuotaMixin, extract_billable_tokens  # noqa: F401
from .storage_roots import StorageRootsMixin, reset_announced_app_data_dirs
from .voice_storage import VoiceStorageMixin
from .workshop import WorkshopMixin


class ConfigManager(
    StorageRootsMixin,
    MigrationsMixin,
    CharactersMixin,
    VoiceStorageMixin,
    CoreConfigMixin,
    QuotaMixin,
    WorkshopMixin,
):
    """Config file manager"""
    _agent_quota_lock = threading.Lock()
    _selected_root_unavailable_recovery_override_roots: set[str] = set()
    _free_agent_daily_limit = 500 # Free quotas are not enforced only locally; local calculations reduce invalid requests and network bandwidth.
    _free_agent_daily_input_token_limit = 2_000_000 # Daily non-cached input token limit for free Agent API (cache reads excluded).
    _free_agent_daily_output_token_limit = 1_000_000 # Daily output token limit for free Agent API.
    # Local daily quota counts only actual free Agent models; model names match config/api_providers.json's assist free profile.
    _free_agent_model_name = "free-agent-model"
    # Throttle frontend quota-exhaustion prompts using a separate lock from _agent_quota_lock, avoiding reentry while holding the quota lock.
    # agent_server registers a process-level notifier at startup; exhaustion signals trigger it at most once per _quota_notify_interval_s seconds.
    _quota_notify_lock = threading.Lock()
    _quota_notify_interval_s = 10.0
    _quota_notify_last_monotonic = 0.0
    _quota_exceeded_notifier = None
    ROOT_STATE_VERSION = 1
    CLOUDSAVE_LOCAL_STATE_VERSION = 2
    CHARACTER_TOMBSTONES_STATE_VERSION = 1

    # Three region-detection caches (None=unknown, True=outside mainland, False=mainland):
    #  - _region_cache: final determination, written only by IP results, never by Steam fallback decisions
    #  - _ip_check_cache: background probe output, written only by _ip_probe_loop
    #  - _steam_check_cache: Steam SDK country code
    _region_cache = None
    _ip_check_cache = None
    _steam_check_cache = None
    _geo_indeterminate_logged = False
    _geo_steam_fallback_logged = False
    # Protect idempotent background-probe startup (_ensure_ip_probe_started check-and-set).
    _geo_probe_lock = threading.Lock()
    # Background probe: one daemon loop retries with backoff until success, then exits; the sole writer of _ip_check_cache.
    # A single thread/writer needs no ticketing, stuck-worker replacement, or leak-cap concurrency machinery.
    _ip_probe_thread = None
    # Interruptible backoff: set this to wake the probe from sleep and exit during process shutdown/test
    # cleanup. Production never sets it, so backoff behaves like time.sleep.
    _ip_probe_wake = threading.Event()
    # Whether a probe request is active. False during backoff sleep: the thread remains alive, but no result
    # can arrive then; waiters skip join to avoid wasting a timeout on every session.
    _ip_probe_in_flight = threading.Event()
    # Paired with _ip_probe_wake: when awakened, True exits the loop, otherwise retry immediately.
    _ip_probe_stopping = False
    # Whether free routing was selected on the previous configuration read. Detect newly selecting free routing at runtime,
    # waking probes potentially sleeping in long backoff (up to 600 seconds). Users may start sessions immediately after switching,
    # and frozen session routing is not reconsidered. Wake only on this edge; waking on every configuration read
    # defeats backoff and turns blocked access into a request storm against ip-api.com.
    _free_route_selected = False


# Global configuration-manager instance
_config_manager = None
_config_manager_migrated = False
_config_manager_lock = threading.RLock()
_config_manager_migration_lock = threading.RLock()
_migration_state = threading.local()


def _reset_config_manager_lock_after_fork() -> None:
    """Give a forked child fresh singleton and migration locks.

    ``app/main_server`` uses the "fork" start method on POSIX and the plugin host
    spawns from a worker thread, so a child can inherit these locks while another
    parent thread holds them. The owning thread does not exist in the child, so the
    inherited lock would never be released; the child has no other threads, so new
    locks protect nothing less than the old one did.
    """
    global _config_manager_lock, _config_manager_migration_lock, _migration_state
    _config_manager_lock = threading.RLock()
    _config_manager_migration_lock = threading.RLock()
    _migration_state = threading.local()


if hasattr(os, "register_at_fork"):
    # POSIX only, which is also the only place fork exists.
    os.register_at_fork(after_in_child=_reset_config_manager_lock_after_fork)


def _ensure_config_manager_migrated(app_name=None, *, create_if_missing: bool = False):
    global _config_manager, _config_manager_migrated
    with _config_manager_migration_lock:
        with _config_manager_lock:
            if _config_manager is None:
                if not create_if_missing:
                    return None
                _config_manager = ConfigManager(app_name)
                _config_manager_migrated = False
            target = _config_manager
            if _config_manager_migrated:
                return target
        if getattr(_migration_state, "in_progress", False):
            return target
        if bool(getattr(target, "recovery_committed_root_unavailable", False)):
            return target
        _migration_state.in_progress = True
        try:
            # Defer migration until runtime configuration is actually needed, allowing startup phase-0
            # to decide cloud-snapshot import using the runtime root before default configuration is injected.
            target.migrate_config_files()
            target.migrate_default_card_faces()
            target.migrate_memory_files()
            # Persist openclawUrl migration 8089→8088 here, not in get_core_config: that method
            # now commonly runs through asyncio.to_thread, so writes on its read path race /core_api saves.
            # Log failures without blocking startup; reads still normalize in memory.
            try:
                target.migrate_openclaw_url_port()
            except Exception as exc:
                # 'shouldn't happen': the method already catches/logs all exceptions; this catches its own unexpected
                # failures, such as broken logger configuration. Optional persistence migration must never block startup;
                # reads always normalize in memory, preserving behavior. Log only class names because OSError
                # str(exc) can reveal usernames through filename.
                logger.warning(
                    "[ConfigManager] migrate_openclaw_url_port 抛异常（已忽略）: %s",
                    type(exc).__name__,
                )
            # Same pattern: persist the emotion/summary -> recognition/memory field rename once.
            try:
                target.migrate_renamed_tiers()
            except Exception as exc:
                logger.warning(
                    "[ConfigManager] migrate_renamed_tiers 抛异常（已忽略）: %s",
                    type(exc).__name__,
                )
            # Same pattern: rewrite saved model ids their vendor retired (see retired_models.py).
            try:
                target.migrate_retired_model_ids()
            except Exception as exc:
                logger.warning(
                    "[ConfigManager] migrate_retired_model_ids 抛异常（已忽略）: %s",
                    type(exc).__name__,
                )
            # After basic config/memory migration, perform a one-time soft migration of N.E.K.O/memory under legacy
            # Documents/AppData paths: migrate only entries associated with characters, leaving unassociated entries
            # for manual frontend legacy-cleanup UI rather than deleting them automatically at startup.
            # Log failures without raising or blocking startup.
            try:
                target.migrate_legacy_documents_memory()
            except Exception as exc:
                # 'shouldn't happen' path (the method catches all exceptions), but OSError str(exc)
                # includes filenames revealing Documents usernames; log only class names to preserve redaction.
                try:
                    target._log(
                        f"[ConfigManager] migrate_legacy_documents_memory 抛异常（已忽略）: "
                        f"{type(exc).__name__}"
                    )
                except Exception:
                    # Ignore secondary logging failures in the best-effort migration error path.
                    pass
        finally:
            _migration_state.in_progress = False
        with _config_manager_lock:
            if _config_manager is target:
                _config_manager_migrated = True
        return target


def reset_config_manager_cache() -> None:
    """Clear the process-local ConfigManager singleton cache."""
    global _config_manager, _config_manager_migrated
    with _config_manager_lock:
        _config_manager = None
        _config_manager_migrated = False
        reset_announced_app_data_dirs()


def get_config_manager(app_name=None, *, migrate=True):
    """Get the config manager singleton, defaulting to APP_NAME from config.

    The singleton is only rebuilt by an explicit ``reset_config_manager_cache()``.
    Many modules keep the instance in module-level variables, so silently
    replacing it would split caches and locks across two live instances.
    """
    global _config_manager, _config_manager_migrated
    with _config_manager_lock:
        if _config_manager is None:
            _config_manager = ConfigManager(app_name)
            _config_manager_migrated = False
        manager = _config_manager
        if (
            not migrate
            or _config_manager_migrated
            or bool(getattr(manager, "recovery_committed_root_unavailable", False))
        ):
            return manager
    return _ensure_config_manager_migrated(app_name, create_if_missing=True)


def peek_app_docs_dir():
    """The runtime data root (``app_docs_dir``) without creating the config manager.

    Constructing ConfigManager probes and creates the app-data directories,
    which read-only callers must not do. This answers from the manager when
    this process already has one; otherwise from ``NEKO_STORAGE_SELECTED_ROOT``,
    which the launcher exports to every service it starts and which
    ConfigManager itself takes as ``app_docs_dir`` (see
    StorageRootsMixin.__init__; only when resolving the storage policy raises
    does it fall back to the default root instead). None when neither is
    available.
    """
    if _config_manager is not None:
        return Path(_config_manager.app_docs_dir)
    selected_root = os.environ.get("NEKO_STORAGE_SELECTED_ROOT", "").strip()
    if not selected_root:
        return None
    from utils.storage_policy import normalize_runtime_root

    return normalize_runtime_root(selected_root)


# Convenience functions
def get_config_path(filename):
    """Get the config file path"""
    return get_config_manager().get_config_path(filename)


def get_runtime_config_path(filename):
    """Get the runtime source-of-truth config path."""
    return get_config_manager().get_runtime_config_path(filename)


def _manager_matches_storage_env(manager) -> bool:
    """Whether the manager still matches the active storage roots in the environment.

    When set, the selected root must equal ``app_docs_dir`` and the anchor root must
    equal ``anchor_root``. A child layout can carry a runtime anchor distinct
    from the anchor where its policy is read.
    Paths are compared after normalization, so re-exporting the same roots in
    canonical form (as the plugin host does) does not count as a change.
    """
    from utils.storage_layout import NEKO_STORAGE_SELECTED_ROOT_ENV, get_runtime_anchor_override
    from utils.storage_policy import paths_equal

    selected_root = os.environ.get(NEKO_STORAGE_SELECTED_ROOT_ENV, "").strip()
    for env_value, attr_name in (
        (selected_root, "app_docs_dir"),
        (get_runtime_anchor_override(), "anchor_root"),
    ):
        if not env_value:
            continue
        manager_value = getattr(manager, attr_name, None)
        if not manager_value:
            continue
        try:
            if not paths_equal(env_value, manager_value):
                return False
        except (OSError, RuntimeError, ValueError):
            # Normalization can fail (e.g. RuntimeError on a symlink loop on 3.11). Treat it
            # as a cache miss so ConfigManager.__init__'s own fallback resolution applies.
            return False
    return True


def _manager_runtime_root_usable(manager) -> bool:
    """Whether the cached manager's runtime root may still be reused as resolved.

    Uses the same availability predicate as StorageRootsMixin.__init__
    (``is_runtime_root_available``: exists, is a directory, readable and
    searchable), and never reuses a manager that was built in recovery mode
    (committed root unavailable), since that state is expected to change.
    On False, ``get_plugins_directory()`` builds a throwaway manager, i.e. it
    resolves the root exactly as before the singleton was reused here. That
    does not by itself prevent recreating the old root: when
    ``NEKO_STORAGE_SELECTED_ROOT`` still names it, the fresh resolution returns
    it again and ``ensure_plugins_directory()`` recreates it, as before.
    """
    if bool(getattr(manager, "recovery_committed_root_unavailable", False)):
        return False
    app_docs_dir = getattr(manager, "app_docs_dir", None)
    if not app_docs_dir:
        return True
    from utils.storage_policy import is_runtime_root_available

    try:
        return is_runtime_root_available(app_docs_dir)
    except (OSError, RuntimeError, ValueError):
        return False


def get_plugins_directory(app_name=None):
    """Get the user plugin root directory, defaulting to ``plugins`` under the app documents directory.

    The process-wide singleton (without migrations) is only used when
    ``NEKO_STORAGE_SELECTED_ROOT`` pins the runtime root, as it does for every
    service the launcher starts; it is created on first use if needed. Without
    that pin the root follows the anchor's storage policy, which can change at
    any time, so each call resolves a fresh manager (the pre-existing behavior
    that ``plugin.settings`` documents as staying fresh after policy changes).
    """
    # Reuse the singleton only when the root is pinned by env, it belongs to the requested
    # app, it still matches the storage env and its root is still usable; otherwise build
    # a throwaway manager and leave the singleton alone. Run the filesystem probes outside
    # _config_manager_lock so a slow network/removable root cannot stall get_config_manager()
    # when the singleton already exists (initial singleton construction still runs under
    # _config_manager_lock), then re-confirm singleton identity under the lock before reusing it.
    requested_app_name = app_name if app_name is not None else APP_NAME
    manager = None
    for _ in range(3):
        if not os.environ.get("NEKO_STORAGE_SELECTED_ROOT", "").strip():
            break
        with _config_manager_lock:
            current = _config_manager
            if current is None:
                if requested_app_name == APP_NAME:
                    manager = get_config_manager(app_name, migrate=False)
                break
            if getattr(current, "app_name", None) != requested_app_name:
                break
        if not (
            _manager_matches_storage_env(current)
            and _manager_runtime_root_usable(current)
        ):
            break
        with _config_manager_lock:
            if _config_manager is current:
                manager = get_config_manager(app_name, migrate=False)
                break
    if manager is None:
        # The throwaway instance never touches global state, so build it (directory
        # probes, write test) outside the lock instead of stalling other getters.
        manager = ConfigManager(app_name)
    plugins_dir = manager.plugins_dir
    try:
        plugins_dir_ready = Path(plugins_dir).is_dir()
    except OSError:
        # is_dir() re-raises e.g. EACCES on an untraversable root; let the
        # ensure path below handle and report it as before this fast path existed.
        plugins_dir_ready = False
    if not plugins_dir_ready:
        manager.ensure_plugins_directory()
    return plugins_dir


PLUGIN_DEV_DIRECTORY_NAME = "plugin_dev"


def get_plugin_dev_directory() -> Path:
    """Return ``<data root>/plugin_dev/``, where familiars write plugins.

    Shared by the plugin server and nekopower. A familiar project's plugins go
    below ``plugin_dev/<familiar project>/``. Nothing is created here.

    Always the *current* data root's. A storage-location migration does not
    move it (see ``utils/storage/migration.py``): the old root's
    ``plugin_dev`` stays where it was, its projects keep their workbench
    records (by absolute path) and follow them, and new familiar plugins go
    below the new root. A project at the old root whose record is gone is no
    longer recognised as a ``plugin_dev`` one, so it does not get the
    in-development default a missing record gets below this directory.
    """
    return Path(get_config_manager(migrate=False).app_docs_dir) / PLUGIN_DEV_DIRECTORY_NAME


def load_json_config(filename, default_value=None):
    """Load JSON config"""
    return get_config_manager().load_json_config(filename, default_value)


def save_json_config(filename, data):
    """Save JSON config"""
    return get_config_manager().save_json_config(filename, data)


async def asave_json_config(filename, data):
    """Save JSON config off the event loop (async dual of ``save_json_config``)."""
    manager = await asyncio.to_thread(get_config_manager)
    return await manager.asave_json_config(filename, data)


def update_json_config(filename, mutator):
    """Locked read-modify-write of a JSON config (sync / startup paths)."""
    return get_config_manager().update_json_config(filename, mutator)


async def aupdate_json_config(filename, mutator):
    """Locked read-modify-write of a JSON config (async paths; never blocks the loop)."""
    manager = await asyncio.to_thread(get_config_manager)
    return await manager.aupdate_json_config(filename, mutator)

# Workshop-configuration convenience functions
def load_workshop_config():
    """Load workshop config"""
    return get_config_manager().load_workshop_config()

def save_workshop_config(config_data):
    """Save workshop config"""
    return get_config_manager().save_workshop_config(config_data)


async def asave_workshop_config(config_data):
    """Save workshop config off the event loop (async dual of ``save_workshop_config``)."""
    manager = await asyncio.to_thread(get_config_manager)
    return await manager.asave_workshop_config(config_data)

def save_workshop_path(workshop_path):
    """Set the Steam Workshop root directory path (runtime)"""
    return get_config_manager().save_workshop_path(workshop_path)

def persist_user_workshop_folder(workshop_path):
    """Persist the actual Steam Workshop path into the config file (written only once per startup)"""
    return get_config_manager().persist_user_workshop_folder(workshop_path)

def register_steam_workshop_library_roots(roots):
    """Remember the Workshop content roots of all Steam libraries (runtime)"""
    return get_config_manager().register_steam_workshop_library_roots(roots)

def get_steam_workshop_library_roots():
    """Get the Workshop content roots of all known Steam libraries (runtime)"""
    return get_config_manager().get_steam_workshop_library_roots()

def get_steam_workshop_path():
    """Get the Steam Workshop root directory path (runtime)"""
    return get_config_manager().get_steam_workshop_path()

def get_workshop_path():
    """Get the workshop root directory path"""
    return get_config_manager().get_workshop_path()
