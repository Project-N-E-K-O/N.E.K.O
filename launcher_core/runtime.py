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

"""Service orchestration and main runtime for the root launcher facade."""

from __future__ import annotations

from .bootstrap import (
    IS_FROZEN,
    bundle_dir,
    os,
    sys,
    _configure_stdio_utf8,
    _get_project_venv_python,
    _maybe_reexec_into_project_venv,
    _pin_project_root_first,
)

# Runtime helpers historically resolved __file__ to the repository launcher.
__file__ = os.path.join(bundle_dir, 'launcher.py')

import subprocess
import socket
import time
import threading
import itertools
import ctypes
import atexit
import signal
import json
import logging
import uuid
import importlib
import multiprocessing
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict
from multiprocessing import Process, freeze_support, Event

# Keep the repository root first before the top-level ``config`` import below,
# otherwise a long-lived test process (or an embedded plugin host) can resolve
# it to ``plugin.config`` instead.
_pin_project_root_first()

import config as config_module
from utils.deployment import uvicorn_proxy_options
from config import APP_NAME, MAIN_SERVER_PORT, MEMORY_SERVER_PORT, TOOL_SERVER_PORT
from utils import parent_guard, single_instance
from utils.port_utils import (
    probe_neko_health,
    get_hyperv_excluded_ranges,
    is_port_in_excluded_range,
    set_port_probe_reuse,
)
from utils.root_state_lock import root_state_transaction
from utils.cloudsave_runtime import (
    CLOUDSAVE_DISABLED_ENV,
    CLOUDSAVE_DISABLED_LOCAL_STATE_UNAVAILABLE,
    ROOT_MODE_BOOTSTRAP_IMPORTING,
    ROOT_MODE_MAINTENANCE_READONLY,
    ROOT_MODE_NORMAL,
    bootstrap_local_cloudsave_environment,
    cloud_apply_fence,
    set_root_mode,
    should_write_root_mode_normal_after_startup,
)
from utils.cloudsave_autocloud import get_cloudsave_manager
from utils.config_manager import get_config_manager, reset_config_manager_cache
from utils.storage_layout import (
    NEKO_STORAGE_ANCHOR_ROOT_ENV,
    NEKO_STORAGE_SELECTED_ROOT_ENV,
    build_storage_layout,
    clear_storage_layout_env,
    export_storage_layout_to_env,
    get_runtime_anchor_override,
    resolve_storage_layout,
)
from utils.storage_migration import (
    character_backup_source_matches,
    load_storage_migration,
    record_character_backup_handover,
    run_pending_storage_migration,
)
from utils.storage_policy import is_runtime_root_available, load_storage_policy, paths_equal
from services.character_operation_journal import (
    carry_pending_character_operations,
    recover_pending_character_operations,
)
from .frontend_bundles import (
    DEV_BUNDLES_ENV as FRONTEND_BUNDLE_DEV_BUNDLES_ENV,
    SKIP_CHECK_ENV as FRONTEND_BUNDLE_SKIP_ENV,
    STRICT_CHECK_ENV as FRONTEND_BUNDLE_STRICT_ENV,
    format_bundle_issues,
    format_launcher_warning_banner,
    has_source_frontend_layout,
    parse_dev_bundles_env,
    validate_frontend_bundles,
)


def _configure_multiprocessing_executable(project_dir: str) -> None:
    """Force macOS/Windows spawn children to reuse the project virtualenv."""
    if IS_FROZEN:
        return

    candidate = _get_project_venv_python(project_dir)
    if not candidate:
        return

    try:
        multiprocessing.set_executable(os.path.abspath(candidate))
    except Exception as exc:
        print(f"[Launcher] Warning: failed to pin multiprocessing executable: {exc}", flush=True)


# Unique identifier for this launcher startup.
LAUNCH_ID = ""
# Instance ID initialized only on explicit startup, without mutating process environment on import.
INSTANCE_ID = ""

JOB_HANDLE = None
_cleanup_lock = threading.Lock()
_cleanup_done = False
# Descendants of the servers, taken by cleanup_servers before its first
# teardown step; read only to decide whether a migration restart is safe.
# None means they could not be determined.
_teardown_descendants: list | None = None
_teardown_snapshot_taken = False
# The latest snapshot taken while every server still ran, refreshed by the
# monitoring loop: in multiprocess mode a migration restart begins with Main
# shutting itself down, before any teardown snapshot can see its children.
_running_descendants: list = []
# False while the latest refresh could not inspect a running server: what
# was seen before may then miss a newer descendant.
_running_descendants_known = True
# Servers that were running when a refresh could not inspect them. The
# uncertainty ends only once each is inspected again while alive; one that
# exits first may have left an orphan no later snapshot can reach.
_uninspected_servers: set = set()
_UNTRACKED_SCAN = "<launcher>"
_expected_launcher_shutdown = False
_existing_neko_services: set[str] = set()  # Port keys occupied by existing N.E.K.O instances.
_partial_or_mixed_existing_backend = False
DEFAULT_PORTS = {
    "MAIN_SERVER_PORT": MAIN_SERVER_PORT,
    "MEMORY_SERVER_PORT": MEMORY_SERVER_PORT,
    "TOOL_SERVER_PORT": TOOL_SERVER_PORT,
}
INTERNAL_DEFAULT_PORTS = {
    "USER_PLUGIN_SERVER_PORT": 48916,
    "ZMQ_SESSION_PUB_PORT": 48961,
    "ZMQ_AGENT_PUSH_PORT": 48962,
    "ZMQ_ANALYZE_PUSH_PORT": 48963,
}
# Reserve known default N.E.K.O ports, preventing fallbacks conflicting with companion services.
# Retain retired 48917/48918: older local versions may still occupy them.
AVOID_FALLBACK_PORTS = set(range(48911, 48919)) | {48961, 48962, 48963}

# Module-to-port-key mapping identifies ports held by existing N.E.K.O instances.
MODULE_TO_PORT_KEY: dict[str, str] = {
    "memory_server": "MEMORY_SERVER_PORT",
    "agent_server": "TOOL_SERVER_PORT",
    "main_server": "MAIN_SERVER_PORT",
}
SHUTDOWN_MODULE_ORDER = (
    "main_server",
    "memory_server",
    "agent_server",
)
MERGED_SERVER_SHUTDOWN_ORDER = ("Main", "Memory", "Agent")
# Desktop-owned HTTP work can outlive its connection while the desktop waits
# for us to exit. Bound transport draining before running application cleanup,
# within (rather than instead of) each service's shutdown budget.
MERGED_CONNECTION_DRAIN_TIMEOUT = 1.0

#: Set by ``run_merged_servers`` while the in-process servers are running, so an
#: owner-death teardown can drive the ordered shutdown instead of hard-exiting
#: past it. ``None`` in multi-process mode, where ``cleanup_servers`` covers it.
_merged_shutdown_request = None
_merged_shutdown_complete = threading.Event()


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('PerProcessUserTimeLimit', ctypes.c_int64),
        ('PerJobUserTimeLimit', ctypes.c_int64),
        ('LimitFlags', ctypes.c_uint32),
        ('MinimumWorkingSetSize', ctypes.c_size_t),
        ('MaximumWorkingSetSize', ctypes.c_size_t),
        ('ActiveProcessLimit', ctypes.c_uint32),
        ('Affinity', ctypes.c_size_t),
        ('PriorityClass', ctypes.c_uint32),
        ('SchedulingClass', ctypes.c_uint32),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ('ReadOperationCount', ctypes.c_uint64),
        ('WriteOperationCount', ctypes.c_uint64),
        ('OtherOperationCount', ctypes.c_uint64),
        ('ReadTransferCount', ctypes.c_uint64),
        ('WriteTransferCount', ctypes.c_uint64),
        ('OtherTransferCount', ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ('BasicLimitInformation', _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ('IoInfo', _IO_COUNTERS),
        ('ProcessMemoryLimit', ctypes.c_size_t),
        ('JobMemoryLimit', ctypes.c_size_t),
        ('PeakProcessMemoryUsed', ctypes.c_size_t),
        ('PeakJobMemoryUsed', ctypes.c_size_t),
    ]


def _get_windows_job_api():
    """Load kernel32 with pointer-sized signatures for Job Object calls."""
    if sys.platform != "win32":
        raise RuntimeError("Windows Job Object API is only available on win32")

    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.IsProcessInJob.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.BOOL),
    ]
    kernel32.IsProcessInJob.restype = wintypes.BOOL
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32

#: Upper bound on how long owner death waits for the merged ordered shutdown.
#: Matches the watchdog inside ``_begin_merged_shutdown``: once that fires the
#: process is going down regardless, so waiting longer buys nothing.
OWNER_DEATH_MERGED_SHUTDOWN_BUDGET = 45.0
MERGED_SERVER_SHUTDOWN_TIMEOUTS = {
    "Main": 20.0,
    "Memory": 12.0,
    "Agent": 8.0,
}


def _sync_runtime_config_globals(
    selected_public: dict[str, int] | None = None,
    selected_internal: dict[str, int] | None = None,
) -> None:
    """Keep the already-imported ``config`` module aligned with launcher choices.

    On Linux, ``multiprocessing`` often defaults to ``fork`` while macOS/Windows
    commonly use ``spawn``. Either way, only writing ``os.environ`` is not enough:
    forked children can inherit the parent's already-imported ``config`` module
    object, and spawned children can still observe stale globals if imports happen
    before launcher-selected overrides are reloaded.

    Syncing the module globals here ensures forked children and modules imported
    after forking observe the negotiated runtime ports and shared instance id.
    """
    updates: dict[str, int | str] = {"INSTANCE_ID": INSTANCE_ID}
    if selected_public:
        updates.update(selected_public)
    if selected_internal:
        updates.update(selected_internal)

    for key, value in updates.items():
        setattr(config_module, key, value)


def _reload_runtime_config_from_env() -> None:
    """Reload ``config`` inside a child process and sync launcher globals.

    Even after the parent has updated ``config`` globals, a forked child can still
    inherit stale module state from any earlier imports. Reloading ``config`` from
    the negotiated ``NEKO_*`` environment variables gives each server process a
    fresh source of truth before importing its heavy application modules.
    """
    global INSTANCE_ID, MAIN_SERVER_PORT, MEMORY_SERVER_PORT, TOOL_SERVER_PORT

    # ``config`` is a compatibility facade that re-exports values from the cached
    # ``config.network`` submodule. Refresh the source module first so reloading
    # the facade cannot restore pre-negotiation ports over launcher fallbacks.
    network_config = importlib.import_module("config.network")
    importlib.reload(network_config)
    reloaded = importlib.reload(config_module)
    INSTANCE_ID = str(reloaded.INSTANCE_ID)
    MAIN_SERVER_PORT = int(reloaded.MAIN_SERVER_PORT)
    MEMORY_SERVER_PORT = int(reloaded.MEMORY_SERVER_PORT)
    TOOL_SERVER_PORT = int(reloaded.TOOL_SERVER_PORT)
    _sync_runtime_config_globals(
        {
            "MAIN_SERVER_PORT": MAIN_SERVER_PORT,
            "MEMORY_SERVER_PORT": MEMORY_SERVER_PORT,
            "TOOL_SERVER_PORT": TOOL_SERVER_PORT,
        },
        {
            "USER_PLUGIN_SERVER_PORT": int(reloaded.USER_PLUGIN_SERVER_PORT),
        },
    )


def _patch_http_user_agents() -> None:
    """Globally patch HTTP clients' default User-Agent to prevent CF blocking custom APIs."""
    try:
        from utils.http_client import patch_requests_default_user_agent
        patch_requests_default_user_agent()
    except Exception as exc:
        print(f"[Launcher] Warning: failed to patch HTTP User-Agent: {exc}", flush=True)


def _initialize_launcher_context() -> None:
    """Populate per-launch ids and env only during explicit launcher startup."""
    global LAUNCH_ID, INSTANCE_ID

    if not LAUNCH_ID:
        LAUNCH_ID = uuid.uuid4().hex

    if not INSTANCE_ID:
        INSTANCE_ID = os.environ.get("NEKO_INSTANCE_ID") or uuid.uuid4().hex
        os.environ.setdefault("NEKO_INSTANCE_ID", INSTANCE_ID)
        _sync_runtime_config_globals()

    # Bypass system proxies for local services, preventing Clash/Surge interception of localhost.
    # httpx prefers lowercase no_proxy; set both cases.
    # Exact token matching prevents substring errors such as "127.0.0.1" in "127.0.0.10".
    for _key in ("NO_PROXY", "no_proxy"):
        _no_proxy_raw = os.environ.get(_key, "")
        _tokens = set(map(str.strip, filter(None, _no_proxy_raw.split(","))))
        for _host in ("127.0.0.1", "localhost"):
            _tokens.add(_host)
        os.environ[_key] = ",".join(_tokens)


def _bootstrap_launcher_runtime(project_dir: str) -> None:
    """Run launcher bootstrap only from the explicit startup path."""
    _configure_stdio_utf8()
    _maybe_reexec_into_project_venv(project_dir)
    if project_dir not in sys.path:
        sys.path.insert(0, project_dir)
    os.chdir(project_dir)
    _configure_multiprocessing_executable(project_dir)
    from utils.logger_config import install_message_formatting
    install_message_formatting()
    _initialize_launcher_context()
    # Globally patch requests' default User-Agent to avoid CF blocking.
    _patch_http_user_agents()


def _show_error_dialog(message: str):
    """Show an error dialog in the Windows packaged scenario."""
    if sys.platform != 'win32':
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, message, f"{APP_NAME} 启动失败", 0x10)
    except Exception:
        pass


def emit_frontend_event(event_type: str, payload: dict | None = None):
    """Emit a machine-readable event to Electron via stdout.

    Every event carries a *launch_id* so the frontend can ignore events from stale
    (zombie) processes.
    """
    envelope = {
        "source": "neko_launcher",
        "event": event_type,
        "ts": datetime.now(timezone.utc).isoformat(),
        "launch_id": LAUNCH_ID,
        "payload": payload or {},
    }
    print(f"NEKO_EVENT {json.dumps(envelope, ensure_ascii=True, separators=(',', ':'))}", flush=True)


def _recover_interrupted_character_operations(config_manager) -> None:
    """Finish or undo a character rename / delete the previous run died in the middle of.

    Runs here, before any server process or thread exists: nothing holds the
    character's memory files open yet, and nothing has read the half-changed
    state. With nothing pending this is one directory listing. It never
    fails the launch: what cannot be recovered is logged and left in place.
    """
    try:
        reports = recover_pending_character_operations(config_manager)
    except Exception as exc:
        print(f"[Launcher] Warning: character operation recovery failed: {exc}", flush=True)
        return
    for report in reports:
        print(f"[Launcher] Character operation recovery: {report}", flush=True)


def _carry_character_operation_journals(config_manager, migration_result: dict, **checkpoint_kwargs) -> None:
    """Move character operation journals a storage migration left in the old root to the new one.

    A journal the recovery could not finish must not stay behind: later
    launches only look in the root they run from, and cleaning the old root
    deletes its scratch directory. The move is also tried on later launches,
    from the checkpoint of the completed migration: the launch that committed
    it may have died before this ran, or the move may have failed.
    """
    try:
        if migration_result.get("completed") is True:
            checkpoint = migration_result.get("payload") or {}
            source_root = migration_result.get("source_root")
            target_root = migration_result.get("target_root")
        else:
            checkpoint = load_storage_migration(config_manager, **checkpoint_kwargs) or {}
            if str(checkpoint.get("status") or "").strip().lower() != "completed":
                return
            source_root = checkpoint.get("retained_source_root") or checkpoint.get("source_root")
            target_root = checkpoint.get("target_root")
            # Only into the root this launch runs from.
            if not target_root or not paths_equal(target_root, config_manager.app_docs_dir):
                return
        # Accepting an existing target did not copy the source's character
        # data. Its rollback journals belong with the original data only.
        if checkpoint.get("accepted_existing_target") is True or not source_root or not target_root:
            return
        if checkpoint.get("retained_source_mode") == "cleaned":
            return
        if checkpoint.get("character_backup_handover_pending") is False and not checkpoint.get(
            "character_backup_source_identity"
        ):
            # After a confirmed handover, late backups are only safe to
            # move if this is still the original source directory.
            return
        if not character_backup_source_matches(checkpoint, source_root):
            return
        copied = checkpoint.get("copied_entries")
        theater = copied.get("theater") if isinstance(copied, dict) else None
        fingerprints = theater.get("story_package_fingerprints") if isinstance(theater, dict) else None
        carried = carry_pending_character_operations(
            source_root, target_root, story_package_fingerprints=fingerprints,
        )
    except Exception as exc:
        print(f"[Launcher] Warning: carrying character operation journals failed: {exc}", flush=True)
        return
    try:
        record_character_backup_handover(config_manager, checkpoint, **checkpoint_kwargs)
    except Exception as exc:
        print(f"[Launcher] Warning: recording character backup handover failed: {exc}", flush=True)
    if carried:
        print(f"[Launcher] Carried {carried} pending character operation journal(s) to the new storage root", flush=True)
        if isinstance(theater, dict) and theater.get("story_package_fingerprints_incomplete"):
            print(
                "[Launcher] Warning: some story package fingerprints could not be recorded during migration. "
                "Unverified theater backups may need manual recovery.",
                flush=True,
            )


def _resolve_storage_layout_for_launch() -> dict:
    # A normal launch must resolve storage from the committed policy, not from
    # layout variables inherited from a parent process.  An intentionally
    # isolated development instance is different: it has its own lifetime lock
    # and must also be able to select its own policy anchor.  Preserve that
    # explicit pairing so two local accounts do not silently share one data
    # root after the launcher clears inherited layout state.
    isolated_runtime_dir = os.environ.get(single_instance.RUNTIME_STATE_DIR_ENV, "").strip()
    isolated_selected_root = os.environ.get(NEKO_STORAGE_SELECTED_ROOT_ENV, "").strip()
    isolated_layout = None
    if isolated_runtime_dir and isolated_selected_root:
        # Resolve the inherited state anchor before clearing the layout used to validate it.
        policy_anchor = os.environ.get(NEKO_STORAGE_ANCHOR_ROOT_ENV, "").strip() or isolated_selected_root
        isolated_layout = build_storage_layout(
            selected_root=isolated_selected_root,
            anchor_root=get_runtime_anchor_override() or policy_anchor,
            policy_anchor_root=policy_anchor,
            source="isolated_runtime",
        )
    clear_storage_layout_env()
    anchor_kwargs = {}
    if isolated_layout is not None:
        export_storage_layout_to_env(isolated_layout)
        anchor_kwargs["anchor_root"] = isolated_layout["anchor_root"]
    reset_config_manager_cache()
    config_manager = get_config_manager(APP_NAME, migrate=False)

    # Before a pending storage migration: the journal and its backups live in
    # the scratch directory of this root, which a migration does not copy.
    _recover_interrupted_character_operations(config_manager)

    try:
        migration_result = run_pending_storage_migration(config_manager, **anchor_kwargs)
    except Exception as exc:
        print(f"[Launcher] Warning: pending storage migration processing failed: {exc}", flush=True)
        migration_result = {
            "attempted": False,
            "completed": False,
            "error_message": str(exc),
        }

    reset_config_manager_cache()
    resolved_config_manager = get_config_manager(APP_NAME, migrate=False)
    _carry_character_operation_journals(
        resolved_config_manager,
        migration_result,
        **anchor_kwargs,
    )
    if isolated_layout is not None:
        # The inherited selected-root override intentionally pins an isolated instance,
        # but a migration completed above has just committed a newer selected root.  The
        # cached manager still reflects the old override, so prefer the authoritative
        # migration target for this launch while retaining both anchors.
        committed_target = (
            str(migration_result.get("target_root") or "").strip()
            if migration_result.get("completed") is True
            else ""
        )
        # Accepting an existing target completes the checkpoint *before* restart.
        # Only follow that exact policy transition, including on later launches
        # that already inherited the target. An unavailable root must go through
        # the normal recovery at the anchor, never get recreated as an override.
        checkpoint = migration_result.get("payload") or {}
        if (
            checkpoint.get("status") == "completed"
            and checkpoint.get("accepted_existing_target") is True
            and checkpoint.get("target_root")
            and checkpoint.get("source_root")
            and any(paths_equal(isolated_selected_root, checkpoint[key]) for key in ("source_root", "target_root"))
        ):
            policy = load_storage_policy(resolved_config_manager, **anchor_kwargs) or {}
            if policy.get("selected_root") and paths_equal(policy["selected_root"], checkpoint["target_root"]):
                target = checkpoint["target_root"]
                committed_target = target if is_runtime_root_available(target) else isolated_layout["anchor_root"]
        selected_root = Path(committed_target or resolved_config_manager.app_docs_dir).resolve(strict=False)
        layout = {**isolated_layout, "selected_root": str(selected_root)}
    else:
        layout = resolve_storage_layout(resolved_config_manager)
    export_storage_layout_to_env(layout)
    reset_config_manager_cache()
    return {
        "layout": layout,
        "migration_result": migration_result,
    }


def _build_launcher_relaunch_command() -> list[str]:
    if IS_FROZEN:
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, os.path.abspath(__file__), *sys.argv[1:]]


#: Set by an owner that will relaunch the runtime itself after a clean exit.
#: When present, a storage restart is a *request*, not a self-spawn.
OWNER_RELAUNCH_ENV = "NEKO_OWNER_RELAUNCH"

#: Marks the replacement launcher of a generation handoff so it can wait out the
#: outgoing launcher's single-instance lock instead of concluding "already running".
RESTART_HANDOFF_ENV = "NEKO_LAUNCHER_RESTART_HANDOFF"

#: How long a losing launcher waits for the winner to publish its record before
#: reporting the duplicate with an empty owner. Bounded: a winner whose record
#: write failed would otherwise hang us indefinitely.
DUPLICATE_RECORD_READ_BUDGET = 0.25

RESTART_HANDOFF_LOCK_RETRIES = 40
RESTART_HANDOFF_LOCK_RETRY_INTERVAL = 0.25


def _owner_will_relaunch() -> bool:
    return os.environ.get(OWNER_RELAUNCH_ENV, "").strip().lower() in ("1", "true", "yes")


def _relax_job_kill_on_close() -> None:
    """Stop our own Job Object from taking the replacement launcher with us.

    ``setup_job_object`` sets ``KILL_ON_JOB_CLOSE`` so our servers cannot outlive
    us. A replacement launcher spawned for a storage restart inherits the job
    (it must — breaking away would be the very detachment we forbid), so the
    flag has to be cleared before we exit. By this point ``cleanup_servers`` has
    already run, so nothing else depends on the flag.
    """
    if sys.platform != "win32" or not JOB_HANDLE:
        return
    try:
        kernel32 = _get_windows_job_api()
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0
        if not kernel32.SetInformationJobObject(
            JOB_HANDLE,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            print(
                f"[Launcher] Warning: failed to relax Job kill-on-close (err={_get_last_error()})",
                flush=True,
            )
    except Exception as exc:
        print(f"[Launcher] Warning: failed to relax Job kill-on-close: {exc}", flush=True)


def _spawn_restarted_launcher() -> None:
    """Start the next launcher generation *attached*, never detached.

    The previous implementation used ``DETACHED_PROCESS`` / ``start_new_session``
    so the replacement would survive this process's exit. That handed the owner a
    runtime it had never spawned and could not prove it owned — the single
    biggest reason downstream needed a process-group anchor and a persistent
    ownership lease at all. The replacement now stays in this process group and
    this Job, inherits the owner's stdio (so its ``NEKO_EVENT`` stream keeps
    flowing over the same pipe), and is told to watch the *owner*, not us.
    """
    command = _build_launcher_relaunch_command()
    relaunch_env = os.environ.copy()
    # ``main_server`` uses this marker only to suppress duplicate module-level
    # init within the *current* Python process tree (mainly Windows spawn).
    # A storage-location relaunch is a brand-new launcher instance and must
    # re-run full startup initialization, so we must not inherit the marker.
    relaunch_env.pop("_NEKO_MAIN_SERVER_INITIALIZED", None)
    # We are about to exit; the replacement's parent-death guard must track the
    # process that owns *both* of us rather than this soon-to-be-dead launcher.
    # The owner is *propagated* across generations rather than recomputed from
    # our direct parent: from the second handoff onwards our own parent is the
    # previous launcher, which has already exited, so os.getppid() would name
    # init (or a stale pid) and the next generation would watch nothing. The
    # guard already resolved the real owner once, at install time.
    guard = _parent_death_guard
    owner_pid = guard.parent_pid if guard is not None else 0
    if owner_pid <= 1:
        owner_pid = os.getppid() if hasattr(os, "getppid") else 0
    if owner_pid and owner_pid > 1:
        relaunch_env[parent_guard.PARENT_PID_ENV] = str(owner_pid)
        # Hand down the owner's start token as well. We could verify it against
        # the kernel while the owner was still our own parent; the replacement
        # cannot, and would otherwise record whatever process holds that pid by
        # the time it starts — matching a stranger forever after.
        token = guard.owner_start_token if guard is not None else ""
        if token:
            relaunch_env[parent_guard.OWNER_TOKEN_ENV] = token
        else:
            relaunch_env.pop(parent_guard.OWNER_TOKEN_ENV, None)
    else:
        relaunch_env.pop(parent_guard.PARENT_PID_ENV, None)
        relaunch_env.pop(parent_guard.OWNER_TOKEN_ENV, None)
    relaunch_env[RESTART_HANDOFF_ENV] = "1"

    # Relax the Job only once the replacement actually exists. Clearing
    # KILL_ON_JOB_CLOSE first means a failed spawn leaves us with a Job that no
    # longer reaps anything, so any server we did not record would survive our
    # exit — losing containment in exchange for a replacement that never
    # started. The replacement inherits the Job at spawn time, so clearing the
    # flag immediately afterwards is still in time to spare it.
    #
    # Known residual, POSIX: if this generation happens to lead its own process
    # group, the replacement inherits that pgid but is not its leader, so
    # _own_process_group_id() returns None for it and a later owner death skips
    # the group sweep. Only reachable where the *first* generation was a group
    # leader — a terminal job, or an owner that spawned us detached — since the
    # normal shape leaves us inside the owner's group, where no generation ever
    # had that anchor. Not fixed by giving the replacement its own group: that
    # means setpgid, which would leave the owner's group and defeat the owner's
    # own sweep, i.e. exactly the escape this branch exists to remove. Setting
    # NEKO_OWNER_RELAUNCH avoids the self-spawn path entirely.
    #
    # Known residual, Windows self-spawn path only: clearing the flag also
    # un-manages anything that outlived cleanup_servers() in the outgoing Job
    # (plugins, MCP servers, Chromium). The replacement's own setup_job_object()
    # creates a *different* Job and cannot recapture them. There is no cheap fix
    # — keeping the flag would kill the replacement along with us, since it is a
    # member. The owner-driven path does not have this gap at all: with
    # NEKO_OWNER_RELAUNCH set we exit cleanly, the Job closes with the flag
    # intact and reaps everything, and the owner spawns the next generation
    # fresh. That is why owner relaunch is the preferred branch and this is the
    # fallback.
    proc = subprocess.Popen(
        command,
        cwd=os.getcwd(),
        env=relaunch_env,
        close_fds=True,
    )
    _relax_job_kill_on_close()
    return proc


def _mark_expected_launcher_shutdown() -> None:
    global _expected_launcher_shutdown
    _expected_launcher_shutdown = True


def _is_expected_launcher_shutdown() -> bool:
    return bool(_expected_launcher_shutdown)


STARTUP_WAIT_RESULT_STORAGE_RESTART = "storage_restart_requested"


def _is_pending_storage_restart_request(*, unreadable_counts: bool = False) -> bool:
    """Whether Main recorded a storage restart before shutting itself down.

    ``unreadable_counts`` is what to answer when root_state cannot be read.
    """
    try:
        config_manager = get_config_manager(APP_NAME, migrate=False)
        load_root_state = getattr(config_manager, "load_root_state", None)
        if not callable(load_root_state):
            return False

        root_state = load_root_state()
        if not isinstance(root_state, dict):
            return False

        root_mode = str(root_state.get("mode") or "").strip()
        last_migration_result = str(root_state.get("last_migration_result") or "").strip()
        if root_mode != ROOT_MODE_MAINTENANCE_READONLY:
            return False

        return last_migration_result.startswith(("restart_pending:", "restart_rebind:"))
    except Exception as exc:
        print(f"[Launcher] Warning: failed to inspect storage restart intent: {exc}", flush=True)
        return unreadable_counts


def _maybe_schedule_storage_restart() -> bool:
    if _owner_death_in_progress:
        # The owner is gone, so this generation must die rather than deliver the
        # next one. On Windows the self-spawn path clears KILL_ON_JOB_CLOSE to
        # spare the replacement, which would strip the only containment anchor we
        # have left just as the teardown is about to exit — and the replacement
        # would immediately exit too, having no owner. The pending restart stays
        # in root_state and is applied by the next launcher the owner starts.
        return False

    pre_restart_root_state: dict[str, object] = {}
    try:
        config_manager = get_config_manager(APP_NAME, migrate=False)
        load_root_state = getattr(config_manager, "load_root_state", None)
        if callable(load_root_state):
            loaded_root_state = load_root_state()
            if isinstance(loaded_root_state, dict):
                pre_restart_root_state = loaded_root_state
    except Exception as exc:
        print(f"[Launcher] Warning: failed to inspect root_state before restart scheduling: {exc}", flush=True)

    storage_bootstrap = _resolve_storage_layout_for_launch()
    migration_result = storage_bootstrap.get("migration_result") or {}
    restart_reason = ""

    if bool(migration_result.get("attempted")):
        restart_reason = "migration"
    else:
        root_mode = str(pre_restart_root_state.get("mode") or "").strip()
        last_migration_result = str(pre_restart_root_state.get("last_migration_result") or "").strip()
        last_migration_source = str(pre_restart_root_state.get("last_migration_source") or "").strip()
        previous_current_root = str(pre_restart_root_state.get("current_root") or "").strip()
        layout = storage_bootstrap.get("layout") if isinstance(storage_bootstrap.get("layout"), dict) else {}
        resolved_selected_root = str(layout.get("selected_root") or "").strip()
        if (
            root_mode == ROOT_MODE_MAINTENANCE_READONLY
            and last_migration_result.startswith("restart_rebind:")
        ):
            restart_reason = "rebind_only"
        elif (
            resolved_selected_root
            and previous_current_root
            and last_migration_source
            and paths_equal(last_migration_source, resolved_selected_root)
            and not paths_equal(previous_current_root, resolved_selected_root)
        ):
            restart_reason = "rebind_only"

    if not restart_reason:
        return False

    owner_relaunch = _owner_will_relaunch()
    emit_frontend_event(
        "storage_migration_restart",
        {
            "completed": bool(migration_result.get("completed")) or restart_reason == "rebind_only",
            "error_code": str(migration_result.get("error_code") or ""),
            "error_message": str(migration_result.get("error_message") or ""),
            "layout": storage_bootstrap.get("layout") or {},
            "restart_reason": restart_reason,
            # Tell the owner who starts the next generation: prefer owner restarts, spinning only without an owner.
            "relaunch": "owner" if owner_relaunch else "self",
        },
    )
    if _owner_death_in_progress:
        # The owner died while we were resolving the storage layout. The entry
        # check above was true when we started; this is the commit point, and
        # past it we would release the lock and spawn a replacement for an owner
        # that no longer exists.
        return False

    release_single_instance_ownership()
    if owner_relaunch:
        # Foreground processes never resurrect themselves. If owners promise restarts, exit cleanly
        # and let them spawn successors, inherently owned and supervised by them.
        print("[Launcher] Storage restart delegated to owner; exiting cleanly", flush=True)
        return True
    _spawn_restarted_launcher()
    return True


def _persist_post_startup_root_state(config_manager) -> None:
    # Decide and write inside one locked transaction, as in app/memory_server/runtime.py:
    # no await protects same-loop coroutines, not storage writes on worker threads.
    with root_state_transaction():
        current_root_state = config_manager.load_root_state()
        if should_write_root_mode_normal_after_startup(current_root_state):
            set_root_mode(
                config_manager,
                ROOT_MODE_NORMAL,
                current_root=str(config_manager.app_docs_dir),
                last_known_good_root=str(config_manager.app_docs_dir),
                last_successful_boot_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            )
            return

    print(
        "[Launcher] Preserving non-normal root_state after startup: "
        f"{current_root_state.get('mode') or ROOT_MODE_NORMAL}",
        flush=True,
    )


def report_startup_failure(message: str, show_dialog: bool = True):
    """Uniformly report startup failure: terminal + (optional) dialog."""
    normalized_message = str(message or "").strip().lower()
    if _is_expected_launcher_shutdown() and normalized_message.startswith(("start failed", "startup failed", "startup timeout", "startup aborted")):
        print(f"[Launcher] Suppressed startup failure during expected shutdown: {message}", flush=True)
        return
    print(message, flush=True)
    emit_frontend_event("startup_failure", {"message": message})
    if show_dialog and IS_FROZEN:
        _show_error_dialog(message)


def _get_last_error() -> int:
    """Get the most recent Win32 error code."""
    if sys.platform != 'win32':
        return 0
    get_last_error = getattr(ctypes, "get_last_error", None)
    if callable(get_last_error):
        return int(get_last_error())
    return int(ctypes.windll.kernel32.GetLastError())


_child_graceful_stop_hooks: list = []

#: Set inside a child server: the launcher pid recorded before the fork, and the
#: event the launcher sets when it starts its own ordered shutdown. Together they
#: let a child tell "the launcher is driving this" from "nobody is".
_spawning_launcher_pid = 0
_launcher_shutdown_event = None

#: How long a child waits for the launcher's ordered shutdown to reach it before
#: stopping on its own. Bounded: if the launcher never gets there, ignoring the
#: signal outright would be the residency violation this branch exists to remove.
CHILD_DEFER_TO_LAUNCHER_SECONDS = 10.0


def register_launcher_shutdown_event(event) -> None:
    """Remember the launcher's ordered-shutdown event inside a child server."""
    global _launcher_shutdown_event
    _launcher_shutdown_event = event


def register_child_graceful_stop_hook(hook) -> None:
    """Register a callable that stops this child server gracefully on SIGTERM."""
    _child_graceful_stop_hooks.append(hook)


def _handle_child_termination_signal(signum, _frame):
    """Stop this child server gracefully instead of dying where it stands.

    Reached when the whole process group is signalled (owner death, forced
    fallback) rather than through the launcher's ordered shutdown. Running the
    server's own shutdown lifecycle here preserves the release/cleanup ordering
    that the launcher would otherwise have driven.
    """
    # Guarded, and it matters here more than anywhere: this line runs *before* the
    # hooks that set uvicorn's should_exit, and every path that reaches this
    # handler — the group TERM after owner death, cleanup's terminate(), Linux
    # pdeathsig — is a path on which the owner has already closed the read end of
    # this pipe. A raise here would skip Main's release/cloudsave lifecycle
    # entirely, and on the pdeathsig path nothing else would come along to finish
    # the job.
    _teardown_print(f"[Launcher] Child server received signal {signum}; stopping gracefully")

    # A group-wide TERM (kill -- -<pgid>, a process-manager stopping the group)
    # reaches us and the launcher at the same instant. Stopping right now would
    # close Memory's listener while Main is still calling it to release the
    # character — the ordering the launcher's cleanup_servers exists to enforce.
    # Before this branch os.setsid() hid children from such a broadcast; removing
    # it is what exposed them, so this is where that ordering is put back.
    #
    # Only defer while the launcher is demonstrably still there and driving:
    # bounded, and if its shutdown never arrives we stop anyway. Ignoring a
    # termination signal outright is the one outcome not on the table.
    event = _launcher_shutdown_event
    if (
        event is not None
        and not event.is_set()
        and _spawning_launcher_pid
        and os.name == "posix"
        and parent_guard._safe_getppid() == int(_spawning_launcher_pid)
    ):
        threading.Thread(
            target=_stop_child_after_launcher,
            args=(event,),
            name="neko-child-defer-stop",
            daemon=True,
        ).start()
        return

    _run_child_graceful_stop()


def _stop_child_after_launcher(event) -> None:
    if not event.wait(CHILD_DEFER_TO_LAUNCHER_SECONDS):
        _teardown_print(
            "[Launcher] Launcher did not start its ordered shutdown within "
            f"{CHILD_DEFER_TO_LAUNCHER_SECONDS}s; stopping on our own"
        )
    _run_child_graceful_stop()


def _run_child_graceful_stop() -> None:
    for hook in list(_child_graceful_stop_hooks):
        try:
            hook()
        except Exception as exc:
            _teardown_print(f"[Launcher] Warning: child graceful stop hook failed: {exc}")
    if not _child_graceful_stop_hooks:
        raise SystemExit(0)


def _apply_child_process_signal_policy() -> None:
    """Shield launcher-managed servers from terminal SIGINT *without detaching*.

    This used to call ``os.setsid()``. That did stop a terminal ``Ctrl+C`` from
    racing ``memory_server`` ahead of ``main_server``'s release sequence, but it
    also put every server in a brand-new session — outside the launcher's
    process group. The group therefore never actually contained the servers, so
    a group-level sweep by an owner (or by the launcher itself) reached only the
    launcher, and the servers were free to outlive everything. That is exactly
    the daemonization escape the foreground-residency invariant forbids.

    The ordering intent is preserved with signal dispositions instead:
    ``SIGINT`` is ignored so only the launcher reacts to ``Ctrl+C`` and drives
    the ordered shutdown, while ``SIGTERM`` runs this server's own graceful
    shutdown. Both keep the child inside the launcher's process group.
    """
    if threading.current_thread() is not threading.main_thread():
        return

    # A ``fork``ed child inherits the launcher's single-instance lock fd and its
    # module state. Drop the reference so the child neither keeps the lock alive
    # past the launcher nor deletes the record on its own exit path.
    single_instance.drop_inherited_reference()

    # register_shutdown_hooks() runs before start_server(), so a forked child
    # inherits the launcher's atexit teardown. Running it here would walk the
    # launcher's SERVERS list with process handles that mean nothing in this
    # process.
    try:
        atexit.unregister(cleanup_servers)
    except Exception:
        pass

    # Every platform, not just POSIX. On Windows a source (non-frozen) run is
    # multi-process and the children share the launcher's console, so Ctrl+C is
    # delivered to all four processes; combined with the uvicorn signal handlers
    # this function disables, each child would raise KeyboardInterrupt on its own
    # instead of letting the launcher drive the one ordered shutdown. The
    # try/except already covers a platform that refuses the disposition.
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except Exception as e:
        print(f"[Launcher] Warning: failed to shield child from SIGINT: {e}", flush=True)

    for name in ("SIGTERM", "SIGBREAK"):
        handler_signal = getattr(signal, name, None)
        if handler_signal is None:
            continue
        try:
            signal.signal(handler_signal, _handle_child_termination_signal)
        except Exception as e:
            print(f"[Launcher] Warning: failed to install child {name} handler: {e}", flush=True)

    # multiprocessing records the launcher's pid before forking us, so this
    # survives the case where the launcher dies before we get here.
    global _spawning_launcher_pid
    _spawning_parent = multiprocessing.parent_process()
    _spawning_launcher_pid = _spawning_parent.pid if _spawning_parent is not None else 0
    parent_guard.install_child_guard(
        _spawning_parent.pid if _spawning_parent is not None else None
    )


def _own_process_group_id() -> int | None:
    """Return this process's group id when it is the group *leader*, else ``None``.

    Only a leader may sweep its own group: if the launcher was started inside
    somebody else's group (a terminal's foreground job), a group signal would
    reach that owner too.
    """
    if os.name != "posix":
        return None
    try:
        pgid = os.getpgid(0)
    except OSError:
        return None
    return pgid if pgid == os.getpid() else None


def _sweep_own_process_group(sig: int) -> bool:
    """Signal every process in our own group. No-op unless we lead the group.

    This is the POSIX counterpart of the Windows Job Object: the containment
    anchor lives *inside* the runtime, so no external holder has to keep one
    alive on its behalf.
    """
    pgid = _own_process_group_id()
    if pgid is None:
        return False
    previous = None
    try:
        # The group signal comes back to us as well, and it must not terminate
        # the process that is running the sweep — that would stop the escalation
        # at its first step and strand exactly the grandchildren it exists to
        # reap.
        #
        # signal.signal() only works on the main thread, and this runs on a
        # daemon thread for every mechanism except Linux pdeathsig. Off the main
        # thread the disposition therefore cannot be changed here at all; what
        # protects us instead is _owner_death_in_progress, which makes
        # _handle_termination_signal return instead of exiting. Setting the
        # disposition is still worth doing when we *are* on the main thread,
        # because it also covers the startup window before that handler exists.
        try:
            if threading.current_thread() is threading.main_thread():
                previous = signal.signal(sig, signal.SIG_IGN)
        except (ValueError, OSError):
            previous = None
        os.killpg(pgid, sig)
        return True
    except (OSError, ProcessLookupError):
        return False
    finally:
        if previous is not None:
            try:
                signal.signal(sig, previous)
            except (ValueError, OSError):
                pass


def _iter_servers_for_shutdown():
    order = {module_name: index for index, module_name in enumerate(SHUTDOWN_MODULE_ORDER)}
    return sorted(
        SERVERS,
        key=lambda server: (order.get(server.get("module", ""), len(order)), server.get("name", "")),
    )


def setup_job_object():
    """
    Create a Windows Job Object and add the current process to it.
    Sets the JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE flag so that when the main
    process is killed, the OS automatically terminates all child processes,
    preventing orphaned processes from lingering.
    """
    global JOB_HANDLE
    if sys.platform != 'win32':
        return None

    try:
        kernel32 = _get_windows_job_api()
        from ctypes import wintypes

        # Job Object constants.
        JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

        # First check whether the process already belongs to a Job, common under Steam.
        is_in_job = wintypes.BOOL(0)
        current_process = kernel32.GetCurrentProcess()
        if not kernel32.IsProcessInJob(current_process, None, ctypes.byref(is_in_job)):
            print(f"[Launcher] Warning: IsProcessInJob failed (err={_get_last_error()})", flush=True)
            is_in_job.value = 0

        # Create Job Object.
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            print(f"[Launcher] Warning: Failed to create Job Object (err={_get_last_error()})", flush=True)
            return None

        # Set Job Object information.
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION structure.
        # Only BasicLimitInformation.LimitFlags needs setting.
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE

        result = kernel32.SetInformationJobObject(
            job,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info)
        )
        if not result:
            print(f"[Launcher] Warning: Failed to set Job Object info (err={_get_last_error()})", flush=True)
            kernel32.CloseHandle(job)
            return None

        # Assign the current process to the Job.
        result = kernel32.AssignProcessToJobObject(job, current_process)
        if not result:
            err = _get_last_error()
            if is_in_job.value:
                print(
                    f"[Launcher] Warning: Process is already inside another Job; "
                    f"nested Job assignment failed (err={err}). "
                    "Will rely on explicit process-tree cleanup fallback.",
                    flush=True
                )
            else:
                print(f"[Launcher] Warning: Failed to assign process to Job Object (err={err})", flush=True)
            kernel32.CloseHandle(job)
            return None

        # Keep the handle alive for process lifetime via module reference.
        # Process exit closes handles, triggering KILL_ON_JOB_CLOSE.
        JOB_HANDLE = job
        print("[Launcher] Job Object created - child processes will auto-terminate on exit", flush=True)
        return job

    except Exception as e:
        print(f"[Launcher] Warning: Job Object setup failed: {e}", flush=True)
        return None

# Server config ordered lightest to heaviest memory use for staged startup with lower peaks.
SERVERS = [
    {
        'name': 'Memory Server',
        'module': 'memory_server',
        'port': MEMORY_SERVER_PORT,
        'process': None,
        'ready_event': None,
        'shutdown_complete_event': None,
        'graceful_shutdown_timeout': 12,
    },
    {
        'name': 'Main Server',
        'module': 'main_server',
        'port': MAIN_SERVER_PORT,
        'process': None,
        'ready_event': None,
        'shutdown_complete_event': None,
        'graceful_shutdown_timeout': 20,
    },
    {
        'name': 'Agent Server',
        'module': 'agent_server',
        'port': TOOL_SERVER_PORT,
        'process': None,
        'ready_event': None,
        'shutdown_complete_event': None,
        'graceful_shutdown_timeout': 8,
    },
]

#: How long cleanup_servers waits for a child to acknowledge its shutdown event
#: before moving on to the bounded waits and escalation that follow. A live
#: child acknowledges within milliseconds; this only runs out when the child can
#: no longer answer, and the request itself has been delivered by then.
SHUTDOWN_REQUEST_ACK_SECONDS = 2.0

_SHUTDOWN_REQUEST_POLL_SECONDS = 0.05

_SHUTDOWN_REQUEST_EXIT_GRACE_SECONDS = 0.2

_parent_death_guard = None

_single_instance_handle = None

#: Set for the duration of _handle_owner_death. The group sweep it performs
#: signals this process too, and on every mechanism except Linux pdeathsig that
#: sweep runs on a daemon thread, where signal.signal() cannot change the
#: disposition. This flag is what keeps the returning signal from cutting the
#: escalation short.
_owner_death_in_progress = False

#: The thread running _finish_owner_death, so main() can wait for it. Making it
#: non-daemon is not enough on its own: merged mode ends at os._exit(), which
#: bypasses interpreter shutdown and therefore joins nothing.
_owner_death_finisher = None

#: Set when cleanup_servers() has run to completion. ``_cleanup_done`` only says
#: it *started*, so an owner death arriving mid-cleanup would otherwise sail past
#: an in-flight ordered shutdown and group-KILL Main during its release sequence.
_cleanup_complete = threading.Event()

#: Bounded grace between the group TERM and the group KILL on owner death.
OWNER_DEATH_GROUP_GRACE_SECONDS = 0.5


# Re-export extracted launcher runtime helpers on the facade module for caller and monkeypatch compatibility.
from ._runtime_servers import (
    MERGED_SERVER_READY_TIMEOUT,
    MERGED_SERVER_READY_POLL_INTERVAL,
    _merged_health_issues,
    _completed_merged_server,
    _wait_for_merged_servers_ready,
    _shutdown_merged_servers_in_order,
    _disable_uvicorn_signal_handlers,
    _serve_merged_server,
    run_merged_servers,
    run_memory_server,
    run_agent_server,
    run_main_server,
)
from ._runtime_ports import (
    check_port,
    get_port_owners,
    _is_port_bindable,
    _pick_fallback_port,
    _classify_port_conflict,
    _validated_existing_backend_instance,
    apply_port_strategy,
    show_spinner,
    start_server,
    wait_for_servers,
)
from ._runtime_lifecycle import (
    _process_exe,
    _snapshot_server_descendants,
    _settle_surviving_descendants,
    _descendants_block_storage_restart,
    _still_running,
    _live_server_names,
    _refresh_running_descendants,
    _merge_descendant_snapshots,
    _take_teardown_snapshot_once,
    _request_server_shutdown,
    cleanup_servers,
    _safe_getppid_for_owner_check,
    _handle_termination_signal,
    _teardown_print,
    _handle_owner_death,
    _finish_owner_death,
    _escalate_own_process_group,
    install_parent_death_guard,
    _single_instance_extra_fields,
    _acquire_single_instance_ownership,
    _publish_ready_runtime_record,
    publish_single_instance_state,
    release_single_instance_ownership,
    register_shutdown_hooks,
    _should_use_merged_mode,
    _select_launcher_mode,
    _prepare_cloudsave_runtime_for_launch,
    _is_local_state_directory_error,
)


def _preflight_frontend_bundles(project_root: Path | None = None) -> bool:
    """Validate source-mode frontend dist bundles before booting servers.

    Always returns True in frozen builds, when explicitly skipped via
    ``NEKO_SKIP_FRONTEND_BUNDLE_CHECK``, or outside a frontend source layout.
    In source checkouts with missing, stale, or template-mismatched dist bundles,
    emits a high-visibility diagnostic banner and fails fast when
    ``NEKO_STRICT_FRONTEND_BUNDLES=1``.
    """
    if IS_FROZEN:
        return True
    if os.environ.get(FRONTEND_BUNDLE_SKIP_ENV, "").strip().lower() in {"1", "true", "yes", "on"}:
        return True
    root = Path(bundle_dir) if project_root is None else Path(project_root)
    if not has_source_frontend_layout(root):
        return True
    dev_bundles = parse_dev_bundles_env(os.environ.get(FRONTEND_BUNDLE_DEV_BUNDLES_ENV))
    report = validate_frontend_bundles(
        root,
        is_frozen=IS_FROZEN,
        exclude_freshness_bundles=dev_bundles,
    )
    if report.ok:
        for warning in report.warnings:
            print(f"[Launcher] WARNING: {warning}", flush=True)
        return True
    strict = os.environ.get(FRONTEND_BUNDLE_STRICT_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    print(format_launcher_warning_banner(report, strict=strict), flush=True)
    if strict:
        summary = "; ".join(format_bundle_issues(report, max_issues=5))
        report_startup_failure(
            f"Startup aborted: frontend dist bundle validation failed: {summary}",
            show_dialog=False,
        )
        return False
    return True


def main():
    """Main entry point"""
    # Support frozen Windows multiprocessing.
    freeze_support()

    # ── Send startup_begin so frontends bind this startup session ──
    emit_frontend_event("startup_begin", {"instance_id": INSTANCE_ID})
    os.environ["NEKO_LAUNCHER_PID"] = str(os.getpid())

    # ── Foreground lifetime: owner death cleans the whole topology ──────────────
    install_parent_death_guard()

    # ── Single-instance proof: lifetime file lock +authoritative runtime record ──
    if not _acquire_single_instance_ownership():
        return 0  # Nonerror: frontend attaches to the existing instance.

    restart_scheduled = False
    allow_storage_restart = False
    exit_code = 0
    try:
        if not _preflight_frontend_bundles():
            exit_code = 1
            return 1
        port_result = apply_port_strategy()
        if port_result == "attach":
            # Existing N.E.K.O backend needs no relaunch. **Do not** write runtime records here:
            # lifetime deliberately follows the lock, released with record deletion in finally imminently;
            # writing would be dead work. apply_port_strategy already sent the existing backend's
            # instance_id and ports through port_plan /attach_existing
            # NEKO_EVENTs, the actual owner-consumed channel.
            return 0
        if not port_result:
            return 1

        publish_single_instance_state(
            ports={
                "MAIN_SERVER_PORT": MAIN_SERVER_PORT,
                "MEMORY_SERVER_PORT": MEMORY_SERVER_PORT,
                "TOOL_SERVER_PORT": TOOL_SERVER_PORT,
            },
            internal_ports={
                key: int(os.environ.get(f"NEKO_{key}", value))
                for key, value in INTERNAL_DEFAULT_PORTS.items()
            },
        )

        register_shutdown_hooks()

        # Create Job Object so killing the main process also terminates children.
        setup_job_object()

        _resolve_storage_layout_for_launch()

        try:
            _prepare_cloudsave_runtime_for_launch()
        except Exception as e:
            if not _is_local_state_directory_error(e):
                try:
                    _config_manager = get_config_manager(APP_NAME)
                    set_root_mode(
                        _config_manager,
                        ROOT_MODE_MAINTENANCE_READONLY,
                        last_migration_result=f"launcher_phase0_bootstrap_failed:{e}",
                    )
                except Exception:
                    pass
                report_startup_failure(f"Startup failed: cloudsave bootstrap error: {e}")
                return 1
            os.environ[CLOUDSAVE_DISABLED_ENV] = CLOUDSAVE_DISABLED_LOCAL_STATE_UNAVAILABLE
            print(
                "[Launcher] Cloudsave disabled for this session because local state is unavailable: "
                f"{e}",
                flush=True,
            )

        print("=" * 60, flush=True)
        print("N.E.K.O. 服务器启动器", flush=True)
        print("=" * 60, flush=True)

        # ── Merged/multiprocess selection ──
        # Packaged defaults merged to save memory; development defaults separate for debugging.
        # NEKO_MERGED=1/0 overrides either.
        selected_mode, mode_reason = _select_launcher_mode()
        if mode_reason == "partial_existing_services":
            print(
                "[Launcher] Partial existing-service reuse requires multi-process mode; "
                "merged mode was not started.",
                flush=True,
            )
            emit_frontend_event(
                "topology_fallback",
                {
                    "selected_mode": "multi",
                    "reason": mode_reason,
                    "reused_port_keys": sorted(_existing_neko_services),
                },
            )
        if selected_mode == "merged":
            os.environ["NEKO_LAUNCH_MODE"] = "merged"
            allow_storage_restart = True
            print("\n[Launcher] 合并进程模式\n", flush=True)
            exit_code = int(run_merged_servers() or 0)
            return exit_code

        os.environ["NEKO_LAUNCH_MODE"] = "multi"

        # 1. Stage server startup to stagger imports and reduce memory peaks.
        #    Windows spawn loads dependencies independently per child;
        #    concurrent imports allocate many temporary objects in all three processes,
        #    risking OOM on <=4GB machines.
        #    Allow the next once import finishes and memory stabilizes;
        #    later lightweight uvicorn initialization may run concurrently.
        print("\n正在启动服务器...\n", flush=True)
        all_started = True
        import_timeout = 90  # Per-service import-stage timeout seconds.
        for i, server in enumerate(SERVERS):
            if not start_server(server):
                all_started = False
                break
            if server.get("module") == "main_server":
                allow_storage_restart = True

            evt = server.get('import_event')
            is_last = (i == len(SERVERS) - 1)
            if evt and not is_last:
                print(f"  等待 {server['name']} 模块加载...", flush=True)
                proc = server.get('process')
                poll_interval = 2  # seconds
                remaining = import_timeout
                import_ok = False
                while remaining > 0:
                    # Servers started earlier already run (Main before Agent)
                    # and may end themselves for a storage restart during
                    # this wait: what they started is seen while they live.
                    _refresh_running_descendants()
                    if evt.wait(timeout=min(poll_interval, remaining)):
                        import_ok = True
                        break
                    remaining -= poll_interval
                    if proc and not proc.is_alive():
                        report_startup_failure(
                            f"Startup failed: {server['name']} exited early "
                            f"(exitcode={proc.exitcode})"
                        )
                        break
                if not import_ok:
                    if not (proc and not proc.is_alive()):
                        report_startup_failure(
                            f"Startup timeout: {server['name']} import not complete "
                            f"within {import_timeout}s"
                        )
                    all_started = False
                    break
                print(f"  ✓ {server['name']} 模块加载完成", flush=True)

        if not all_started:
            print("\n启动失败，正在清理...", flush=True)
            report_startup_failure("Startup aborted: at least one service failed to start", show_dialog=False)
            cleanup_servers()
            return 1

        # 2. Await the final server's readiness.
        wait_result = wait_for_servers()
        if wait_result is not True:
            if wait_result == STARTUP_WAIT_RESULT_STORAGE_RESTART:
                print("\n检测到启动期间触发的存储重启，正在清理当前实例...", flush=True)
                cleanup_servers()
                return 0
            print("\n启动失败，正在清理...", flush=True)
            report_startup_failure("Startup aborted: services did not become ready before timeout", show_dialog=False)
            cleanup_servers()
            return 1

        # 3. Notify frontend that servers started.
        try:
            _config_manager = get_config_manager(APP_NAME)
            _persist_post_startup_root_state(_config_manager)
        except Exception as e:
            print(f"[Launcher] Warning: failed to persist root_state boot success: {e}", flush=True)

        _publish_ready_runtime_record("multi")
        emit_frontend_event("startup_ready", {
            "instance_id": INSTANCE_ID,
            "selected": {
                "MAIN_SERVER_PORT": MAIN_SERVER_PORT,
                "MEMORY_SERVER_PORT": MEMORY_SERVER_PORT,
                "TOOL_SERVER_PORT": TOOL_SERVER_PORT,
            },
        })
        allow_storage_restart = True

        print("", flush=True)
        print("=" * 60, flush=True)
        print("  🎉 所有服务器已启动完成！", flush=True)
        print("\n  现在你可以：", flush=True)
        print("  1. 启动 lanlan_frd.exe 使用系统", flush=True)
        print(f"  2. 在浏览器访问 http://localhost:{MAIN_SERVER_PORT}", flush=True)
        print("\n  按 Ctrl+C 关闭所有服务器", flush=True)
        print("=" * 60, flush=True)
        print("", flush=True)

        # Run continuously, monitoring servers.
        # agent_server crashes only log, without affecting main/memory.
        # Only main_server or memory_server death triggers global shutdown.
        _CRITICAL_MODULES = {"memory_server", "main_server"}
        _reported_exits: set[str] = set()
        while True:
            # Before the sleep, so the first refresh runs as soon as the
            # loop starts rather than five seconds later.
            _refresh_running_descendants()
            time.sleep(5)
            started = [s for s in SERVERS if s.get('process') is not None]
            any_critical_dead = False
            for s in started:
                if not s['process'].is_alive() and s['name'] not in _reported_exits:
                    _reported_exits.add(s['name'])
                    module = s.get('module', '')
                    if module in _CRITICAL_MODULES:
                        print(f"\n检测到关键服务异常退出: {s['name']}！", flush=True)
                        any_critical_dead = True
                    else:
                        print(f"\n[Launcher] {s['name']} 已退出 (exitcode={s['process'].exitcode})，不影响核心服务", flush=True)
            if any_critical_dead:
                break
            # Health-check reused existing-instance services.
            reused = [s for s in SERVERS if s.get('process') is None and s.get('port')]
            for s in reused:
                if probe_neko_health(s['port']) is None:
                    print(f"\n复用的 {s['name']}(port {s['port']}) 已不可达！", flush=True)
                    break
            else:
                continue
            break

    except KeyboardInterrupt:
        _mark_expected_launcher_shutdown()
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except Exception:
            pass
        print("\n\n收到中断信号，准备优雅关闭子进程...", flush=True)

    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else 1
        if exit_code != 0:
            print(f"\nLauncher exited with status {exit_code}", flush=True)
            report_startup_failure(
                f"Launcher/SystemExit propagated with status {exit_code}"
            )

    except Exception as e:
        exit_code = 1
        print(f"\n发生错误: {e}", flush=True)
        report_startup_failure(f"Launcher unhandled exception: {e}")
    finally:
        print("\n正在关闭所有进程...", flush=True)

        # Try graceful shutdown.
        cleanup_servers()

        # Wait to confirm processes really cannot terminate.
        print("\n等待进程清理完成...", flush=True)

        # Check remaining live processes.
        has_alive = any(
            server.get('process') and server['process'].is_alive()
            for server in SERVERS
        )

        if has_alive:
            print("\n检测到进程未能正常退出，尝试强制终止...", flush=True)

            try:
                if hasattr(os, 'killpg'):
                    # POSIX: terminate children individually, avoiding SIGKILL to our own group.
                    for server in SERVERS:
                        proc = server.get('process')
                        if not proc or not proc.is_alive():
                            continue
                        pid = getattr(proc, 'pid', None)
                        if not pid:
                            continue
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass
                    time.sleep(1)

                    for server in SERVERS:
                        proc = server.get('process')
                        if not proc or not proc.is_alive():
                            continue
                        pid = getattr(proc, 'pid', None)
                        if not pid:
                            continue
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    time.sleep(0.5)
                else:
                    # Windows: taskkill force-kills process trees.
                    import subprocess
                    for server in SERVERS:
                        proc = server.get('process')
                        if not proc or not proc.is_alive():
                            continue
                        pid = getattr(proc, 'pid', None)
                        if not pid:
                            continue
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    time.sleep(0.5)
            except Exception as e:
                # Ignore forced-termination failures; processes may already have exited.
                print(f"强制终止进程组时出错（可能进程已退出）: {e}", flush=True)

            # Recheck survivors after forced termination.
            has_alive = any(
                server.get('process') and server['process'].is_alive()
                for server in SERVERS
            )

        # The teardown above only reaches a server's process tree while the
        # server itself is alive. Only a storage restart Main asked for (it
        # records the request before ending itself) needs proof that nothing
        # outlived it; an ordinary exit or Ctrl+C leaves descendants alone and
        # does not wait on them. An unreadable request counts as made: the
        # descendants are then settled, the safe side.
        storage_restart_requested = allow_storage_restart and _is_pending_storage_restart_request(
            unreadable_counts=True
        )
        descendants_alive = _descendants_block_storage_restart(storage_restart_requested)

        print("\n清理完成", flush=True)
        # A migration restart is only safe after every old server process --
        # and every process they started -- is proven dead: a stuck Main or
        # an orphaned plugin host could otherwise keep writing to the source
        # root while the next launch copies it. File locks are defence in
        # depth, not evidence that the old process has stopped.
        if storage_restart_requested and not has_alive and not descendants_alive:
            try:
                restart_scheduled = _maybe_schedule_storage_restart()
            except Exception as e:
                print(f"[Launcher] Warning: failed to schedule storage migration restart: {e}", flush=True)
                restart_scheduled = False

        # Handoff already unlocked and cleared handles in _maybe_schedule_storage_restart;
        # recheck here for scheduling exceptions leaving the lock held.
        # Not while an owner-death teardown is running: its thread is still
        # sweeping the process group, and releasing here would reopen the same
        # window the teardown path just closed.
        if not restart_scheduled and not _owner_death_in_progress:
            release_single_instance_ownership()
        # Use a nonzero exit code if processes remain.
        if has_alive:
            sys.exit(1)

        print("\n所有服务器已关闭", flush=True)
        print("再见！\n", flush=True)
        if os.environ.get("NEKO_LAUNCH_MODE", "").strip().lower() == "merged":
            # os._exit bypasses interpreter shutdown, so a non-daemon finisher
            # thread is not joined by it. Without this wait the main thread gets
            # here in milliseconds while the finisher is still inside its
            # TERM -> grace -> group KILL escalation, and the KILL never lands.
            #
            # Bounded on purpose: an unbounded join would let a stuck finisher
            # keep the runtime alive past its owner, which is the guarantee this
            # branch exists to provide. Worst case we exit a few seconds later.
            finisher = _owner_death_finisher
            if finisher is not None:
                finisher.join(OWNER_DEATH_GROUP_GRACE_SECONDS + 5.0)
            os._exit(exit_code)
    return exit_code


def start_launcher() -> int:
    """Launcher entrypoint with explicit runtime bootstrap."""
    _bootstrap_launcher_runtime(bundle_dir)
    return main()
