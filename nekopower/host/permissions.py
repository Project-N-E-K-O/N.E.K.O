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

"""What task agents are permitted to do (design section 10.1).

The settings live in ``<data root>/nekopower/permissions.json``. Each category
has one of five modes:

* ``auto``       - apply the host policy for the verified operation and delivery scope.
* ``first_ask``  - ask the user; "always" turns the category into ``allow``,
  "session" allows it until the asking commission is done, has failed or
  is stopped (being stuck and taken up again does not end it).
* ``always_ask`` - ask the user every time; only "once" and "deny" are offered.
* ``allow``      - go ahead without asking.
* ``deny``       - refuse without asking.

``DEFAULT_MODES`` gives the mode of a category the file does not mention. Each
MCP server is a category of its own (``mcp_server`` plus the server's name).
An omitted setting in an existing file also uses auto. A file that exists but cannot
be read or parsed makes every category ``deny`` until it is repaired: the
user's own settings are unknown then, and ``deny`` is the one mode every
caller honours.
The file is read again on each use until it can be read, and nothing is
written over it meanwhile.

``PermissionGate.check`` is the single decision and is called from the two
places the design names: the runtime's ``decide_permission`` callback for the
built-in tools, and the gateway's entry for the capabilities it serves.
Asking means the commission waits for the user, who answers one of:

* "always"  - allow from now on; written to the settings file.
* "session" - allow for the rest of this commission's task agent session. Kept
  in memory only: it ends with the commission and with the host process.
  Task agents the commission starts are covered by it as well.
* "once"    - allow the one request that asked. For the keyboard and mouse
  (``RUN_SCOPED_CATEGORIES``) it lasts until the task agent's current run is
  over: its tools are single clicks and keys, and an approval that covered one
  click would be asked for again at the next. For the browser
  (``COMMISSION_SCOPED_CATEGORIES``) it lasts until the commission ends
  (including follow-up runs and child task agents), so one commission asks at
  most once even under ``always_ask``; under ``auto`` an already-open visible
  browser window is reused without asking again.
* "deny"    - refuse this request; the settings stay as they are.

Task preferences are never read here: guidance for a model cannot open a
permission.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MODES: tuple[str, ...] = ("auto", "first_ask", "always_ask", "allow", "deny")
CHOICES: tuple[str, ...] = ("always", "session", "once", "deny")
# A lower rank withdraws approval previously issued under a wider setting.
_MODE_RANK = {"deny": 0, "always_ask": 1, "first_ask": 2, "allow": 3}
# What a category that asks every time offers.
CHOICES_ALWAYS_ASK: tuple[str, ...] = ("once", "deny")
# What a commission-scoped category offers in first_ask: "once" already covers
# the whole commission, so "session" is not shown beside it.
CHOICES_COMMISSION_SCOPED: tuple[str, ...] = ("always", "once", "deny")

MCP_SERVER_CATEGORY = "mcp_server"

AUTO_POLICY: dict[str, str] = {
    # Built-in tools of the runtime (nekopower.runtime.permissions.CATEGORIES).
    "workdir_files": "allow",
    "outside_read": "first_ask",
    "outside_write": "first_ask",
    "run_command": "first_ask",
    "other": "allow",
    # Capabilities behind the gateway.
    "keyboard_mouse": "first_ask",
    "browser": "first_ask",
    "headless_browser": "first_ask",
    "plugin_entry": "allow",
    "managed_delivery": "first_ask",
    "github_pr": "first_ask",
    MCP_SERVER_CATEGORY: "first_ask",
    # Another task agent that can change files, opened beside the ones a
    # project has (``OPEN_SESSION``).
    "open_session": "first_ask",
    # Another member opened in a project without a leader, for work that waits
    # for a busy one and is about something else (``OPEN_BESIDE``).
    "open_beside": "first_ask",
    # Starting or reloading a plugin a task agent writes in the plugin workbench (``PLUGIN_RUN``).
    "plugin_run": "first_ask",
}
DEFAULT_MODES = dict.fromkeys(AUTO_POLICY, "auto")


def has_github_pr_keyword(user_text: str) -> bool:
    """Read the user's original words for eligibility, leaving the choice to the task agent."""
    import re
    from unicodedata import normalize

    return re.search(
        r"(?<![a-z0-9_])(?:prs?|github)(?![a-z0-9_])|\bpull[\s-]+requests?\b|"
        r"拉取请求|拉取請求|合并请求|合併請求|プルリク(?:エスト)?|풀\s*리퀘스트|пулл?[- ]?реквест",
        normalize("NFKC", user_text), flags=re.IGNORECASE,
    ) is not None


def _effective_mode(category: str, mode: str, *, category_mode: str = "auto") -> str:
    if mode != "auto":
        return mode
    # An auto MCP server still observes stricter user settings on its category.
    if category == MCP_SERVER_CATEGORY and category_mode in ("always_ask", "deny"):
        return category_mode
    return AUTO_POLICY.get(category, "always_ask")


def _options_for(
    category: str, mode: str, *, allow_always: bool = True, delivery: bool = False
) -> tuple[str, ...]:
    if mode == "always_ask":
        return CHOICES_ALWAYS_ASK
    if category in COMMISSION_SCOPED_CATEGORIES:
        return CHOICES_COMMISSION_SCOPED if allow_always else CHOICES_ALWAYS_ASK
    if delivery or not allow_always:
        return ("session", "once", "deny")
    return CHOICES


# Native categories that follow ``AUTO_POLICY`` when left on ``auto``; see
# ``PermissionStore.native_mode``.
NATIVE_AUTO_CATEGORIES: frozenset[str] = frozenset({"workdir_files", "other"})

# Categories whose tools are single small steps. "once" covers the rest of
# the run that asked instead of one call, in both asking modes.
RUN_SCOPED_CATEGORIES: frozenset[str] = frozenset({"keyboard_mouse"})

# Categories where one approval covers the rest of the commission (and its
# sharing team), in both first_ask and always_ask modes. Under ``auto`` an
# already-open visible window is reused without asking again for ``browser``.
COMMISSION_SCOPED_CATEGORIES: frozenset[str] = frozenset({"browser", "headless_browser"})

DENIED_BY_SETTINGS = "permission denied: the permission settings forbid this"
DENIED_BY_USER = "permission denied: the user declined"
DENIED_NO_ANSWER = "permission denied: the request for approval could not be answered"

# The leader of a project hands a commission to a new task agent that can
# change files. Asked first by default; "always" allows it from then on, and
# with ``deny`` none is opened. One that reads only is not asked about.
OPEN_SESSION = "open_session"

# In a project without a leader, work that waits for a busy member and is about
# something else is done by another member opened beside it, in a git worktree
# of its own (``TaskAgentManager._beside``). A category of its own (the owner,
# 2026-11-25): allowed for good, it allows that alone, and not what a leader opens.
OPEN_BESIDE = "open_beside"

# Starting or reloading a plugin of the plugin workbench that a task agent
# writes, from the group ``plugins`` of ``more_tools``. Only a plugin bound to
# the task agent's own project is started (``nekopower.host.plugin_dev``).
# Asked first by default, as a new member is.
PLUGIN_RUN = "plugin_run"

# Not a category of the settings, and no answer is kept as a rule: the
# Python packages a plugin of the workbench locks (``uv.lock``) are listed to
# the user before they are installed for a start, and the packages it
# declares before a check installs them into ``vendor/``
# (``nekopower.host.plugin_dev``). A start asks each time it installs; a
# check does not ask again, within one commission, about a list of one plugin
# the user already agreed to, until the commission's session leaves the
# runtime (``PluginDesk.forget``: then asked again). The plugin server
# installs them as for any plugin it is asked to start.
PLUGIN_DEPENDENCIES = "plugin_dependencies"

# Not a category of the settings: asked each time it comes up, whatever the
# settings say of the browser (``PermissionGate.ask_each_time``).
BROWSER_REOPEN = "browser_reopen"

# Nor is this one: a change to who works on a project that the user did not make
# themselves. A rule of the host that would give a project a leader, and what a task
# agent proposes (a leader for its project, merging or retiring a member, another
# preset for one, a project of its own work). Asked each time, with nothing to allow
# it for good (the owner, 2026-11-29): the user confirms every one.
STAFFING = "staffing"

# Creating, updating, or deleting a persisted cron job on behalf of a task
# agent is confirmed by the user each time, as staffing changes are.
CRON_SCHEDULE = "cron_schedule"

# Not a category of the settings either: a shell command that points at the
# task agent space, the files task agents keep for good, is asked about each
# time, whatever was allowed for commands (``PermissionGate.ask_each_time``).
# Commands the settings forbid stay forbidden.
SPACE_COMMAND = "space_command"

# Nor is this one: the work on a commission has used as many tokens as one
# commission may, and the user is asked whether it is to go on with as many
# again (``TaskAgentManager``). Asked each time that much is used; what is
# allowed is allowed once.
USAGE_LIMIT = "usage_limit"

# Nor are these two: a commission in a runtime that does not say what its
# model requests use (an agent of another maker, on the user's own account)
# was at work as long, or was sent as many messages, as one commission may
# (``nekopower/acp/limits.py``), and the user is asked whether it is to go on
# with as much again. Asked each time; what is allowed is allowed once.
WORK_TIME_LIMIT = "work_time_limit"
WORK_MESSAGE_LIMIT = "work_message_limit"

# Nor are these three: a task agent that finds the browser, the keyboard and
# mouse or the user plugins switched off asks the user to turn them on
# (``CapabilityGateway`` and its ``enable_capability``), asked each time
# whatever the settings say. A category the settings forbid is never asked
# about: ``deny`` stays ``deny``.
ENABLE_BROWSER = "enable_browser"
ENABLE_HEADLESS_BROWSER = "enable_headless_browser"
ENABLE_KEYBOARD_MOUSE = "enable_keyboard_mouse"
ENABLE_PLUGINS = "enable_plugins"

_FILE_VERSION = 1
# The mode of every category while an existing file cannot be read.
_UNREADABLE_MODE = "deny"


class PermissionFileError(RuntimeError):
    """The permissions file exists but cannot be read, so it is not written over."""


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    allow: bool
    reason: str | None = None
    # Whether the user was asked for this very decision and approved.
    asked: bool = False
    # Host-only audit reference. Never returned to the model as a credential.
    grant_id: str | None = None
    # Whether ``auto`` allowed this call only because a reusable visible window was already open.
    reused: bool = False
    # Which of the answers offered the user gave (``ask_each_time``), where they allowed it.
    choice: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"allow": self.allow, "reason": self.reason}


@dataclass(frozen=True, slots=True)
class PermissionAsk:
    """One request for the user's approval."""

    category: str
    # The MCP server's name for ``mcp_server``; otherwise None.
    key: str | None
    # What exactly is asked for: tool, path, command and so on.
    detail: dict[str, Any] = field(default_factory=dict)
    # The answers offered. "always" and "session" are missing when the
    # category asks every time.
    options: tuple[str, ...] = CHOICES
    # Done by whoever puts the question to the user the moment the
    # answer to it is in, before whoever asked gets to go on. Not
    # part of what the user is asked.
    at_answer: Callable[[], None] | None = field(default=None, compare=False, repr=False)

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": "permission",
            "category": self.category,
            "key": self.key,
            "detail": self.detail,
            "options": list(self.options),
        }


# Puts the question to the user on behalf of a commission; returns a choice.
Asker = Callable[[str, PermissionAsk], Awaitable[str]]
# Returns the commission that started the given one, or None.
ParentLookup = Callable[[str], Awaitable["str | None | tuple[str | None, bool]"]]


def _log_unsaved_always(category: str, exc: OSError) -> None:
    logger.warning(
        "an 'always' answer for %s could not be saved (the permissions file cannot be written: %s); "
        "it holds for this request only and is asked again later",
        category,
        type(exc).__name__,
    )


def _slot(category: str, key: str | None) -> tuple[str, str | None]:
    if category == MCP_SERVER_CATEGORY:
        return category, (key or "").strip() or "*"
    return category, None


class PermissionStore:
    """``permissions.json``: read on first use, rewritten on every change."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        self._path_source = path
        self._categories: dict[str, str] = {}
        self._mcp_servers: dict[str, str] = {}
        self._loaded = False
        # True while an existing file cannot be read.
        self._unreadable = False
        # Grows with every change, so a decision can tell that the settings
        # it was based on changed meanwhile.
        self._version = 0
        self._revisions: dict[tuple[str, str | None], int] = {}
        # Generation bumped whenever an ``auto`` setting is replaced by a stricter
        # explicit rule (including ``auto`` -> ``first_ask``), so grants issued
        # solely on ``auto`` open-window reuse are revoked without revoking
        # explicit user approvals that already satisfy ``first_ask``.
        self._auto_revisions: dict[tuple[str, str | None], int] = {}
        self._session_read_denied_at = 0
        self._lock = asyncio.Lock()

    def _path(self) -> Path:
        source = self._path_source
        return Path(source() if callable(source) else source)

    def _read(self) -> tuple[dict[str, str], dict[str, str]] | None:
        """Return the stored settings; ``({}, {})`` without a file, None if it cannot be read."""
        path = self._path()
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}, {}
        except (OSError, ValueError) as exc:
            if not self._unreadable:
                logger.warning(
                    "permissions file %s cannot be read (%s); everything is denied until it is repaired",
                    path,
                    type(exc).__name__,
                )
            return None
        sections = (raw.get("categories"), raw.get("mcp_servers")) if isinstance(raw, dict) else None
        if sections is None or any(section is not None and not isinstance(section, dict) for section in sections):
            if not self._unreadable:
                logger.warning(
                    "permissions file %s has an unknown layout; everything is denied until it is repaired", path
                )
            return None

        def parse_modes(section: Any) -> dict[str, str] | None:
            if section is None:
                return {}
            if not isinstance(section, dict):
                return None
            parsed: dict[str, str] = {}
            for name, raw_mode in section.items():
                if not isinstance(raw_mode, str):
                    return None
                normalized = raw_mode.strip().lower()
                if normalized not in MODES:
                    return None
                parsed[str(name)] = normalized
            return parsed

        categories = parse_modes(sections[0])
        raw_servers = parse_modes(sections[1])
        if categories is None or raw_servers is None:
            if not self._unreadable:
                logger.warning(
                    "permissions file %s has an invalid mode; everything is denied until it is repaired",
                    path,
                )
            return None

        # Server names are looked up as ``mode`` writes them: stripped, and
        # "*" for none. A key edited by hand is read the same way.
        servers = {(name.strip() or "*"): mode for name, mode in raw_servers.items()}
        return categories, servers

    def _write(self, categories: dict[str, str], mcp_servers: dict[str, str]) -> None:
        from utils.file_utils import atomic_write_json

        path = self._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(
            path,
            {"version": _FILE_VERSION, "categories": categories, "mcp_servers": mcp_servers},
        )

    async def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        async with self._lock:
            if not self._loaded:
                stored = await asyncio.to_thread(self._read)
                if stored is None:
                    # Read again next time; the user may repair the file.
                    self._unreadable = True
                    return
                self._categories, self._mcp_servers = stored
                self._unreadable = False
                self._loaded = True
                self._version += 1

    @property
    def version(self) -> int:
        """A number that changes whenever the settings change."""
        return self._version

    @property
    def unreadable(self) -> bool:
        """True while an existing permissions file cannot be read."""
        return self._unreadable

    async def configured_mode(self, category: str, key: str | None = None) -> str:
        """Return the stored mode before ``auto`` expansion, or ``deny`` while unreadable."""
        await self._ensure_loaded()
        if self._unreadable:
            return _UNREADABLE_MODE
        name, slot = _slot(category, key)
        category_mode = self._categories.get(name, "auto")
        return self._mcp_servers.get(slot, category_mode) if name == MCP_SERVER_CATEGORY else category_mode

    async def mode(self, category: str, key: str | None = None) -> str:
        """Return the mode of a category; an unknown category is asked about every time."""
        await self._ensure_loaded()
        if self._unreadable:
            return _UNREADABLE_MODE
        name, slot = _slot(category, key)
        category_mode = self._categories.get(name, "auto")
        configured = self._mcp_servers.get(slot, category_mode) if name == MCP_SERVER_CATEGORY else category_mode
        return _effective_mode(name, configured, category_mode=category_mode)

    async def native_mode(self, category: str) -> str:
        """Return the rule for a native call whose owner the host cannot verify.

        Left on ``auto``, files inside the working directory and the tools
        of dsh plugins (``other``) follow ``AUTO_POLICY``, which allows
        both: a plugin is confirmed by the user when it is installed, as
        code that runs inside dsh with all dsh may do, so asking at each of
        its calls adds no boundary. Every other category on ``auto`` stays
        ``auto``, which the gate answers by asking each time. A setting the
        user made is returned as it is.
        """
        await self._ensure_loaded()
        if self._unreadable:
            return _UNREADABLE_MODE
        configured = self._categories.get(category, "auto")
        if configured == "auto" and category in NATIVE_AUTO_CATEGORIES:
            return AUTO_POLICY[category]
        return configured

    def revision(self, category: str, key: str | None = None) -> int:
        """Generation of the last tightening of the effective rule for this scope."""
        name, slot = _slot(category, key)
        if name == MCP_SERVER_CATEGORY and slot in self._mcp_servers:
            return self._revisions.get((name, slot), 0)
        return self._revisions.get((name, None), 0)

    def loan_revision(self, slot: tuple[str, str | None], scope: GrantScope, *, auto_only: bool = False) -> int:
        if slot[0] == "outside_read" and isinstance(scope, SessionActionScope):
            return self._session_read_denied_at
        rev = self.revision(*slot)
        if not auto_only:
            return rev
        name, key = _slot(*slot)
        auto_rev = (
            self._auto_revisions.get((name, key), 0)
            if name == MCP_SERVER_CATEGORY and key in self._mcp_servers
            else self._auto_revisions.get((name, None), 0)
        )
        return max(rev, auto_rev)

    async def set_mode(
        self, category: str, mode: str, key: str | None = None, *, expected_version: int | None = None,
        expected_revision: int | None = None,
    ) -> bool:
        """Set the mode of a category and write the file.

        With ``expected_version``, nothing is changed and False is returned
        when the settings changed since that version was read. Raises
        ``PermissionFileError`` while an existing file cannot be read, so the
        user's settings in it are not lost.

        The file is written first, and the setting changes here only once
        it is: a write that fails (the error is raised) leaves the setting
        as it was in both places, to be set again.
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        if mode not in MODES:
            raise ValueError(f"unknown permission mode {mode!r}")
        await self._ensure_loaded()
        name, slot = _slot(category, key)
        async with self._lock:
            if not self._loaded:
                raise PermissionFileError("the permissions file cannot be read; repair or remove it first")
            if expected_version is not None and expected_version != self._version:
                return False
            if expected_revision is not None and self.revision(category, key) != expected_revision:
                return False
            categories = dict(self._categories)
            mcp_servers = dict(self._mcp_servers)
            fallback = categories.get(name, "auto")
            setting = (name, None)
            previous = fallback
            generation = self._revisions.get(setting, 0)
            if name == MCP_SERVER_CATEGORY and key is not None:
                previous = mcp_servers.get(slot, fallback)
                generation = self.revision(name, key)
                setting = (name, slot)
                mcp_servers[slot] = mode
            else:
                categories[name] = mode
            written = False

            def write() -> None:
                nonlocal written
                self._write(categories, mcp_servers)
                written = True

            try:
                # A cancelled caller still waits for the write, so the lock is not
                # released while an older setting can land on disk after a newer one.
                await to_thread_through_cancellation(write)
            finally:
                # What is on the disk holds here too, the caller cancelled or not.
                # Not written: nothing is changed, and setting it again writes again.
                if written:
                    self._commit_mode(name, mode, categories, mcp_servers, setting, previous, fallback, generation)
        return True

    def _commit_mode(
        self, name: str, mode: str, categories: dict[str, str], mcp_servers: dict[str, str],
        setting: tuple[str, str | None], previous: str, fallback: str, generation: int,
    ) -> None:
        """Make a setting ``set_mode`` has written hold here, and move the generations it tightens."""
        self._categories, self._mcp_servers = categories, mcp_servers
        self._version += 1
        if name == "outside_read" and mode == "deny" and previous != "deny":
            self._session_read_denied_at = self._version
        # Managed transfers still ask per recipient under an "allow" setting.
        ceiling = _MODE_RANK["first_ask"] if name == "managed_delivery" else _MODE_RANK["allow"]
        old_rule = _effective_mode(name, previous, category_mode=fallback)
        new_rule = _effective_mode(name, mode, category_mode=categories.get(name, "auto"))
        tighter = min(_MODE_RANK[new_rule], ceiling) < min(_MODE_RANK[old_rule], ceiling)
        self._revisions[setting] = self._version if tighter else generation
        if previous == "auto" and mode in ("first_ask", "always_ask", "deny"):
            self._auto_revisions[setting] = self._version
        if name == MCP_SERVER_CATEGORY and setting[1] is None:
            old_auto = _effective_mode(name, "auto", category_mode=fallback)
            new_auto = _effective_mode(name, "auto", category_mode=mode)
            if _MODE_RANK[new_auto] < _MODE_RANK[old_auto]:
                for server, configured in mcp_servers.items():
                    if configured == "auto":
                        self._revisions[(name, server)] = self._version

    async def clear_mcp_server(self, key: str, *, expected_version: int | None = None) -> bool:
        """Take away the setting one MCP server has of its own, and write the file.

        The server goes by the setting all servers share from then on, as
        one that was never set does. (A server set to ``auto`` is not
        that: it is held to the automatic rule whatever the shared setting
        allows.) One that has none of its own is left as it is. Refused as
        ``set_mode`` refuses: False when the settings changed since
        ``expected_version`` was read, ``PermissionFileError`` while an
        existing file cannot be read.

        What was approved for the servers that go by the shared setting
        counts no more afterwards, for this one and for the others: they
        are asked once more.

        The file is written first, and the setting is taken away here
        only once it is: a write that fails (the error is raised) leaves
        the setting as it was in both places, to be taken away again.
        """
        from utils.asyncio_executor import to_thread_through_cancellation

        await self._ensure_loaded()
        name, slot = _slot(MCP_SERVER_CATEGORY, key)
        async with self._lock:
            if not self._loaded:
                raise PermissionFileError("the permissions file cannot be read; repair or remove it first")
            if expected_version is not None and expected_version != self._version:
                return False
            if slot not in self._mcp_servers:
                return True
            categories = dict(self._categories)
            remaining = {server: mode for server, mode in self._mcp_servers.items() if server != slot}
            written = False

            def write() -> None:
                nonlocal written
                self._write(categories, remaining)
                written = True

            try:
                # A cancelled caller still waits for the write, under the lock.
                await to_thread_through_cancellation(write)
            finally:
                # What is on the disk holds here too, the caller cancelled or not. Not written:
                # nothing is changed, and asking again writes again.
                if written:
                    del self._mcp_servers[slot]
                    self._version += 1
                    # From here on it has the generation the servers share, and nothing tells
                    # what was approved for it from what was approved for them. That generation
                    # moves on, whatever the two rules are: an approval given before the server
                    # had a setting of its own carries the generation they shared then, and
                    # would count again though the user took it back since by forbidding the
                    # server. It ends the approvals of the others that go by the shared
                    # setting as well.
                    self._revisions[(name, None)] = self._version
        return True

    async def snapshot(self) -> dict[str, Any]:
        """Return every category with its current mode, for the console."""
        await self._ensure_loaded()
        if self._unreadable:
            categories = {name: _UNREADABLE_MODE for name in DEFAULT_MODES}
            return {"categories": categories, "mcp_servers": {}, "unreadable": True}
        categories = {name: self._categories.get(name, default) for name, default in DEFAULT_MODES.items()}
        return {"categories": categories, "mcp_servers": dict(self._mcp_servers), "unreadable": False}


@dataclass(eq=False, slots=True)
class GrantBinding:
    """One host registration lifetime, compared by identity."""

    active: bool = True


@dataclass(frozen=True, slots=True)
class GrantScope:
    """Verified provider, resource/purpose and recipient for one operation."""

    provider: str
    resource: str = ""
    recipient: str = ""
    bindings: tuple[GrantBinding, ...] = ()

    def registered(self) -> bool:
        return all(binding.active for binding in self.bindings)


class SessionActionScope(GrantScope):
    """Host-constructed scope for intrinsic session operations, never constructed from tool JSON."""


@dataclass(frozen=True, slots=True)
class _Loan:
    id: str
    owner: str
    root: str
    slot: tuple[str, str | None]
    scope: GrantScope
    revision: int
    lifetime: str
    parent_id: str | None = None
    branch: tuple[str, ...] = ()
    auto_only: bool = False


class PermissionGate:
    """Decides one request: by the settings, or by asking the user."""

    def __init__(
        self, store: PermissionStore, asker: Asker | None = None, parent_of: ParentLookup | None = None
    ) -> None:
        self._store = store
        self._asker = asker
        self._parent_of = parent_of
        # commission id -> what the user allowed for that commission's session.
        self._session_grants: dict[str, set[tuple[str, str | None]]] = {}
        # (owner, slot) -> store tightening revision when an unscoped session grant was recorded.
        self._session_grant_revisions: dict[tuple[str, tuple[str, str | None]], int] = {}
        # commission id -> what the user allowed "once" for the run under way
        # (``RUN_SCOPED_CATEGORIES`` only).
        self._run_grants: dict[str, set[tuple[str, str | None]]] = {}
        self._loans: dict[str, _Loan] = {}
        self._shared: dict[tuple[str, tuple[str, str | None], GrantScope], _Loan] = {}
        self._pending: dict[tuple[str, tuple[str, str | None], GrantScope], asyncio.Future[PermissionDecision]] = {}
        # Lifetimes captured before an await; end_run/session invalidates late answers.
        self._work: dict[str, object] = {}
        self._lives: dict[str, object] = {}
        self._lineage_lookups: dict[object, set[str]] = {}
        self._external_input_roots: set[str] = set()

    def set_asker(self, asker: Asker | None) -> None:
        self._asker = asker

    def set_parent_lookup(self, parent_of: ParentLookup | None) -> None:
        self._parent_of = parent_of

    def end_session(self, commission_id: str) -> None:
        """Forget what was allowed for a commission's session; call it when the commission is done, has failed or is stopped."""
        for ended in self._lineage_lookups.values():
            ended.add(commission_id)
        self._external_input_roots.discard(commission_id)
        self._lives.pop(commission_id, None)
        self._session_grants.pop(commission_id, None)
        for grant_key in [grant_key for grant_key in self._session_grant_revisions if grant_key[0] == commission_id]:
            del self._session_grant_revisions[grant_key]
        self._run_grants.pop(commission_id, None)
        self._work.pop(commission_id, None)
        for loan in tuple(self._loans.values()):
            if loan.owner == commission_id or loan.root == commission_id or commission_id in loan.branch:
                self._discard_loan(loan.id)

    def received_external_input(self, commission_id: str) -> None:
        """Isolate this branch from old team approvals when another session adds text."""
        self.end_session(commission_id)
        self._external_input_roots.add(commission_id)

    def _sharing_lineage(self, lineage: list[str], received: set[str]) -> list[str]:
        for i, actor in enumerate(lineage):
            if actor in received or actor in self._external_input_roots:
                return lineage[: i + 1]
        return lineage

    def _has_external_input(self, lineage: list[str], received: set[str]) -> bool:
        """Whether this commission or any ancestor in its lineage received external input."""
        return any(actor in received or actor in self._external_input_roots for actor in lineage)

    def current_rules(self, commission_id: str, *categories: str) -> Callable[[], bool]:
        """Check the same rules again at handoff, including a tightening later undone."""
        revisions = [(category, self._store.revision(category)) for category in categories]
        lifetime = self._lives.setdefault(commission_id, object())
        return lambda: (self._lives.get(commission_id) is lifetime and all(
            self._store.revision(category) == revision for category, revision in revisions))

    def current_run(self, commission_id: str) -> Callable[[], bool]:
        """Bind in-flight host work to this run, including while awaiting a ledger write."""
        work = self._work.setdefault(commission_id, object())
        return lambda: self._work.get(commission_id) is work

    def end_run(self, commission_id: str) -> None:
        """Forget what was allowed "once" for a commission's run; call it when that run is over."""
        self._run_grants.pop(commission_id, None)
        self._work.pop(commission_id, None)
        for loan in tuple(self._loans.values()):
            if loan.owner == commission_id and loan.lifetime != "session":
                self._discard_loan(loan.id)

    def run_grants(self, commission_id: str) -> frozenset[tuple[str, str | None]]:
        """Return what the user allowed "once" for this commission's run under way."""
        return frozenset(self._run_grants.get(commission_id, ())) | frozenset(
            loan.slot
            for loan in self._loans.values()
            if loan.owner == commission_id and loan.lifetime == "run" and self.grant_active(loan.id)
        )

    def session_grants(self, commission_id: str) -> frozenset[tuple[str, str | None]]:
        """Return what the user allowed for this commission's own session."""
        unscoped = frozenset(
            slot
            for slot in self._session_grants.get(commission_id, ())
            if (saved := self._session_grant_revisions.get((commission_id, slot))) is None
            or saved == self._store.revision(*slot)
        )
        scoped = frozenset(
            loan.slot
            for loan in self._loans.values()
            if loan.owner == commission_id and loan.lifetime == "session" and self.grant_active(loan.id)
        )
        return unscoped | scoped

    async def _lineage(self, commission_id: str, received: set[str], *, verified: bool = False) -> list[str]:
        """Return the commission and the commissions it descends from, nearest first."""
        chain = [commission_id]
        if self._parent_of is None:
            return chain
        current = commission_id
        while True:
            try:
                link = await self._parent_of(current)
                if isinstance(link, tuple):
                    parent, external = link
                    if external:
                        received.add(current)
                else:
                    parent = link
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - without a known parent only its own grants count
                logger.debug("looking up the parent of a commission failed", exc_info=True)
                return [] if verified else chain
            if not parent:
                return chain
            if parent in chain:
                return [] if verified else chain
            chain.append(parent)
            current = parent

    async def check(
        self,
        commission_id: str,
        category: str,
        *,
        key: str | None = None,
        detail: dict[str, Any] | None = None,
        scope: GrantScope | None = None,
        hold_once: bool = False,
        allow_on_auto: Callable[[], bool] | None = None,
        also: tuple[str, ...] = (),
    ) -> PermissionDecision:
        """Check host-verified scope when available; older callers retain their category contract.

        ``also`` is for a scope alone (``_under_rules``).
        """
        if scope is not None:
            if also:
                scope = replace(scope, resource=self._under_rules(scope.resource, also))
            return await self._check_scoped(
                commission_id, category, key, scope, detail, hold_once,
                allow_always=not also and scope.provider != "dsh-stock", allow_on_auto=allow_on_auto,
            )
        if category == "managed_delivery":
            return PermissionDecision(False, DENIED_NO_ANSWER)
        mode = await self._store.mode(category, key)
        if mode == "allow":
            return PermissionDecision(True)
        if mode == "deny":
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        # Only a mode that asks can use what was allowed for a session, so the
        # lineage (one ledger read per level) is looked up only now. The mode
        # is then read again together with its version, with nothing awaited
        # between the two.
        commission_scoped = category in COMMISSION_SCOPED_CATEGORIES
        verify_lineage = allow_on_auto is not None
        received: set[str] = set()
        lookup = object()
        ended = self._lineage_lookups[lookup] = set()
        try:
            lineage = (
                await self._lineage(commission_id, received, verified=verify_lineage)
                if (mode == "first_ask" or commission_scoped or verify_lineage)
                else [commission_id]
            )
            if (verify_lineage and not lineage) or not ended.isdisjoint(lineage):
                return PermissionDecision(False, DENIED_NO_ANSWER)
            configured = await self._store.configured_mode(category, key)
            mode = await self._store.mode(category, key)
            version = self._store.version
            if mode == "allow":
                return PermissionDecision(True)
            if mode == "deny":
                return PermissionDecision(False, DENIED_BY_SETTINGS)
            slot = _slot(category, key)
            sharing = self._sharing_lineage(lineage, received)
            sharing_root = sharing[-1]
            if mode == "first_ask" or commission_scoped:
                current_revision = self._store.revision(*slot)
                for item in sharing:
                    grants = self._session_grants.get(item)
                    if not grants or slot not in grants:
                        continue
                    saved_revision = self._session_grant_revisions.get((item, slot))
                    if saved_revision is not None and saved_revision != current_revision:
                        grants.discard(slot)
                        self._session_grant_revisions.pop((item, slot), None)
                        continue
                    # Allowed for this commission, or for the commission that started
                    # this one. Commission-scoped categories honour this in always_ask too.
                    return PermissionDecision(True)
            if (
                configured == "auto"
                and allow_on_auto is not None
                and lineage
                and not self._has_external_input(lineage, received)
                and allow_on_auto()
            ):
                return PermissionDecision(True, reused=True)
            run_scoped = category in RUN_SCOPED_CATEGORIES
            if run_scoped and slot in self._run_grants.get(commission_id, ()):
                # Allowed "once" earlier in this run. Only the commission that
                # asked is covered: a task agent it started has runs of its own.
                return PermissionDecision(True)
            if self._asker is None:
                return PermissionDecision(False, DENIED_NO_ANSWER)
            options = _options_for(category, mode)
            ask = PermissionAsk(category=category, key=key, detail=dict(detail or {}), options=options)
            # The session this question is asked in. A "session" answer goes
            # into this very branch's owner. ``end_session`` drops it (and
            # records the actor in ``ended`` while asking), so a late answer is
            # kept for nobody without recreating entries in ``self._lives`` for
            # ended or unrelated ancestors.
            owner = sharing_root if commission_scoped else commission_id
            live_actors = sharing if commission_scoped else (commission_id,)
            lives = [(actor, self._lives.get(actor)) for actor in live_actors]
            run = self._run_grants.setdefault(commission_id, set()) if run_scoped else None
            try:
                choice = await self._asker(commission_id, ask)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - no answer is a refusal
                logger.warning("asking for permission failed: %s", type(exc).__name__)
                return PermissionDecision(False, DENIED_NO_ANSWER)
            if choice in ("always", "session") and choice not in options:
                # Approved, though more widely than this category offers: the
                # approval covers what "once" covers for this category.
                choice = "once"
            if choice not in options or choice == "deny":
                return PermissionDecision(False, DENIED_BY_USER)
            if self._store.version != version:
                return await self._decide_again(category, key)
            if choice == "always":
                try:
                    saved = await self._store.set_mode(category, "allow", key, expected_version=version)
                except OSError as exc:
                    # Approved, but not remembered: it holds as "once", and is asked again later.
                    _log_unsaved_always(category, exc)
                    choice = "once"
                else:
                    if not saved:
                        return await self._decide_again(category, key)
            if choice == "session" or (choice == "once" and commission_scoped):
                if ended.isdisjoint(live_actors) and all(self._lives.get(actor) is life for actor, life in lives):
                    self._session_grants.setdefault(owner, set()).add(slot)
                    self._session_grant_revisions[(owner, slot)] = self._store.revision(*slot)
            elif choice == "once" and run is not None:
                if commission_id not in ended:
                    run.add(slot)
            return PermissionDecision(True, asked=True)
        finally:
            self._lineage_lookups.pop(lookup, None)

    async def check_builtin(
        self, commission_id: str, category: str, *, detail: dict[str, Any],
        writes: bool, recipient: str = "", dsh: bool = False, also: tuple[str, ...] = (),
    ) -> PermissionDecision:
        """Scope built-in commands by shell and directory, files by access and resolved path (and by ``also``: ``_under_rules``)."""
        work = self._work.setdefault(commission_id, object())
        mode = await self._store.mode(category)
        if self._work.get(commission_id) is not work:
            return PermissionDecision(False, DENIED_NO_ANSWER)
        if mode == "deny":
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        high_risk = detail.get("high_risk_reason")
        if isinstance(high_risk, str) and high_risk.strip():
            # High-impact destructive commands and sensitive credential/hook writes
            # cannot be silently bypassed by a broad "allow" setting: ask each time.
            decision = await self.ask_each_time(commission_id, category, detail=detail)
            if self._work.get(commission_id) is not work:
                return PermissionDecision(False, DENIED_NO_ANSWER)
            if await self._store.mode(category) == "deny":
                return PermissionDecision(False, DENIED_BY_SETTINGS)
            if self._work.get(commission_id) is not work:
                return PermissionDecision(False, DENIED_NO_ANSWER)
            return decision
        if mode == "allow":
            return PermissionDecision(True, None)
        tool = str(detail.get("tool") or "")
        resource = tool
        if category == "run_command":
            cwd = detail.get("cwd")
            if not tool or not isinstance(cwd, str) or not os.path.isabs(cwd):
                return await self.check_native(commission_id, category, detail=detail)
            directory = os.path.normcase(await asyncio.to_thread(os.path.realpath, cwd))
            resource = json.dumps([tool, directory])
        elif category in {"workdir_files", "outside_read", "outside_write"}:
            path = detail.get("path")
            if not isinstance(path, str) or not os.path.isabs(path):
                return await self.check_native(commission_id, category, detail=detail)
            actual_path = os.path.normcase(await asyncio.to_thread(os.path.realpath, path))
            resource = json.dumps(["write" if writes else "read", actual_path])
        if self._work.get(commission_id) is not work:
            return PermissionDecision(False, DENIED_NO_ANSWER)
        scope = GrantScope("dsh-stock" if dsh else "builtin-runtime", self._under_rules(resource, also), recipient)
        return await self._check_scoped(commission_id, category, None, scope, detail, False, allow_always=not also and not dsh)

    async def check_native(
        self, commission_id: str, category: str, *, detail: dict[str, Any],
        stock_tool: bool = False, recipient: str = "", also: tuple[str, ...] = (),
    ) -> PermissionDecision:
        """The stock dsh recipe identifies its standard tools; other ACP names have no verified owner."""
        if category not in {"workdir_files", "outside_read", "outside_write", "run_command", "other"}:
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        if stock_tool and category != "other":
            from nekopower.runtime.permissions import WRITE_TOOL_NAMES

            return await self.check_builtin(
                commission_id, category, detail=detail, writes=detail.get("tool") in WRITE_TOOL_NAMES,
                dsh=True, recipient=recipient, also=also,
            )
        live = self.current_run(commission_id)
        mode = await self._store.native_mode(category)
        if not live():
            return PermissionDecision(False, DENIED_NO_ANSWER)
        if mode == "deny":
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        high_risk = detail.get("high_risk_reason")
        if mode == "allow" and not (isinstance(high_risk, str) and high_risk.strip()):
            return PermissionDecision(True, None)
        decision = await self.ask_each_time(commission_id, category, detail=detail)
        if not live():
            return PermissionDecision(False, DENIED_NO_ANSWER)
        if await self._store.mode(category) == "deny":
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        if not live():
            return PermissionDecision(False, DENIED_NO_ANSWER)
        return decision

    def authorization_ref(self, grant_id: str | None) -> str | None:
        """Stable audit ID shared by operations using the same approval."""
        loan = self._loans.get(grant_id) if grant_id else None
        return (loan.parent_id or loan.id) if loan else None

    def grant_active(self, grant_id: str | None) -> bool:
        """Last synchronous check before crossing a host-owned boundary."""
        loan = self._loans.get(grant_id) if grant_id else None
        return bool(
            loan and loan.scope.registered()
            and self._store.loan_revision(loan.slot, loan.scope, auto_only=loan.auto_only) == loan.revision
            and (loan.parent_id is None or loan.parent_id in self._loans)
        )

    def revoke_grant(self, grant_id: str | None) -> None:
        """Withdraw this loan, including any queued operations relying on it."""
        loan = self._loans.get(grant_id) if grant_id else None
        if loan and loan.parent_id:
            self._discard_loan(loan.parent_id)
        self._discard_loan(grant_id)

    def _discard_loan(self, grant_id: str | None) -> None:
        loan = self._loans.pop(grant_id, None) if grant_id else None
        if loan is not None:
            shared = (loan.owner, loan.slot, loan.scope)
            if self._shared.get(shared) is loan:
                del self._shared[shared]

    def release_grant(self, grant_id: str | None) -> None:
        """Release the temporary receipt used across awaits for one operation."""
        loan = self._loans.get(grant_id) if grant_id else None
        if loan is not None and loan.lifetime == "once":
            self._discard_loan(loan.id)

    async def valid_grant(
        self, commission_id: str, grant_id: str | None, category: str, *, key: str | None = None, scope: GrantScope
    ) -> bool:
        if not self.grant_active(grant_id):
            return False
        received: set[str] = set()
        lineage = await self._lineage(commission_id, received, verified=True)
        loan = self._loans.get(grant_id)
        return bool(
            loan and lineage and loan.scope == scope and loan.slot == _slot(category, key)
            and loan.root == lineage[-1] and loan.owner in self._sharing_lineage(lineage, received) and self.grant_active(grant_id)
        )

    def _record_loan(
        self, owner: str, root: str, slot: tuple[str, str | None], scope: GrantScope, lifetime: str,
        parent_id: str | None = None, branch: tuple[str, ...] = (), *, auto_only: bool = False,
    ) -> str:
        loan = _Loan(
            uuid.uuid4().hex, owner, root, slot, scope,
            self._store.loan_revision(slot, scope, auto_only=auto_only), lifetime, parent_id, branch, auto_only,
        )
        self._loans[loan.id] = loan
        if lifetime != "once":
            self._shared[(owner, slot, scope)] = loan
        return loan.id

    async def _check_scoped(
        self, commission_id: str, category: str, key: str | None, scope: GrantScope,
        detail: dict[str, Any] | None, hold_once: bool, *, allow_always: bool = True,
        allow_on_auto: Callable[[], bool] | None = None,
    ) -> PermissionDecision:
        if not scope.registered() or not scope.provider or (category == "managed_delivery" and not scope.recipient):
            return PermissionDecision(False, DENIED_NO_ANSWER)
        async def effective_mode() -> str:
            if isinstance(scope, SessionActionScope):
                # These actions have always been available without prompting. Reading a peer
                # additionally respects the explicit ban on reads outside the work directory.
                if category == "session_action":
                    return "allow"
                if category == "outside_read":
                    return "deny" if await self.forbidden(category) else "allow"
                return "deny"
            return await self._store.mode(category, key)

        # Capture before any asynchronous settings or parent lookup. A late
        # request from an ended run cannot attach itself to the next run.
        work = self._work.setdefault(commission_id, object())
        # Ancestors are not known until the ledger answers. Record which sessions
        # ended during this lookup, including an ancestor that has since resumed.
        lookup = object()
        ended = self._lineage_lookups[lookup] = set()
        try:
            mode = await effective_mode()
            if not scope.registered() or self._work.get(commission_id) is not work:
                return PermissionDecision(False, DENIED_NO_ANSWER)
            if mode == "deny":
                return PermissionDecision(False, DENIED_BY_SETTINGS)
            delivery = category == "managed_delivery"
            if mode == "allow" and not delivery and not hold_once:
                return PermissionDecision(True)
            received: set[str] = set()
            lineage = await self._lineage(commission_id, received, verified=True)
        finally:
            del self._lineage_lookups[lookup]
        if not lineage or not ended.isdisjoint(lineage) or self._work.get(commission_id) is not work:
            return PermissionDecision(False, DENIED_NO_ANSWER)
        branch = tuple(lineage)
        root = branch[-1]
        sharing_root = self._sharing_lineage(lineage, received)[-1]
        slot = _slot(category, key)
        lives = [(actor, self._lives.setdefault(actor, object())) for actor in branch]

        def live() -> bool:
            return scope.registered() and self._work.get(commission_id) is work and all(
                self._lives.get(actor) is life for actor, life in lives
            )

        def receipt(loan_id: str) -> str:
            if hold_once or delivery:
                return self._record_loan(commission_id, root, slot, scope, "once", parent_id=loan_id, branch=branch)
            return loan_id

        commission_scoped = category in COMMISSION_SCOPED_CATEGORIES
        while live():
            configured = "allow" if isinstance(scope, SessionActionScope) else await self._store.configured_mode(category, key)
            mode = await effective_mode()
            if mode == "deny" or not live():
                return PermissionDecision(False, DENIED_BY_SETTINGS)
            if delivery and mode == "allow":
                # A blanket setting is not approval to disclose data to every recipient.
                mode = "first_ask"
            if mode == "allow":
                grant_id = self._record_loan(commission_id, root, slot, scope, "once", branch=branch) if hold_once else None
                return PermissionDecision(True, grant_id=grant_id)
            for owner in (sharing_root, commission_id):
                loan = self._shared.get((owner, slot, scope))
                if loan is None:
                    continue
                if not self.grant_active(loan.id):
                    self.revoke_grant(loan.id)
                elif (loan.lifetime == "session" and (mode == "first_ask" or commission_scoped)) or (
                    loan.lifetime == "run" and loan.owner == commission_id
                ):
                    return PermissionDecision(True, grant_id=receipt(loan.id))
            if (
                configured == "auto"
                and not delivery
                and allow_on_auto is not None
                and not self._has_external_input(lineage, received)
                and allow_on_auto()
            ):
                grant_id = (
                    self._record_loan(commission_id, root, slot, scope, "once", branch=branch, auto_only=True)
                    if hold_once
                    else None
                )
                return PermissionDecision(True, grant_id=grant_id, reused=True)
            if self._asker is None:
                return PermissionDecision(False, DENIED_NO_ANSWER)
            pending_key = (sharing_root, slot, scope)
            pending = self._pending.get(pending_key)
            if pending is not None:
                # One answer can cover the whole team. A one-time answer only
                # covers the operation that asked, so other callers check again.
                result = await asyncio.shield(pending)
                # A failed question in a different commission is not the user's answer to this one.
                if not result.allow and result.reason != DENIED_NO_ANSWER:
                    return result
                continue
            pending = asyncio.get_running_loop().create_future()
            self._pending[pending_key] = pending
            result = PermissionDecision(False, DENIED_NO_ANSWER)
            try:
                revision = self._store.revision(*slot)
                options = _options_for(category, mode, allow_always=allow_always, delivery=delivery)
                ask = PermissionAsk(category, key, dict(detail or {}), options)
                choice = await self._asker(commission_id, ask)
                if not live():
                    pending.set_result(PermissionDecision(True))
                    return result
                if choice in ("always", "session") and choice not in options:
                    choice = "once"
                if choice not in options or choice == "deny":
                    result = PermissionDecision(False, DENIED_BY_USER)
                    return result
                if choice == "always":
                    # Only this rule can invalidate an approval, not a simultaneous edit elsewhere.
                    try:
                        await self._store.set_mode(category, "allow", key, expected_revision=revision)
                    except OSError as exc:
                        # Approved, but not remembered: it holds as "once", and is asked again later.
                        _log_unsaved_always(category, exc)
                        choice = "once"
                current = await self._store.mode(category, key)
                if current == "deny":
                    result = PermissionDecision(False, DENIED_BY_SETTINGS)
                    return result
                if not live():
                    pending.set_result(PermissionDecision(True))
                    return result
                tightened = self._store.revision(*slot) != revision
                if (choice == "session" or (choice == "once" and commission_scoped)) and not tightened:
                    ancestors = branch[branch.index(sharing_root):]
                    grant_id = receipt(self._record_loan(sharing_root, root, slot, scope, "session", branch=ancestors))
                elif choice == "once" and category in RUN_SCOPED_CATEGORIES and not tightened:
                    grant_id = receipt(self._record_loan(commission_id, root, slot, scope, "run", branch=branch))
                elif delivery or hold_once:
                    grant_id = self._record_loan(commission_id, root, slot, scope, "once", branch=branch)
                else:
                    grant_id = None
                result = PermissionDecision(True, asked=True, grant_id=grant_id)
                return result
            except asyncio.CancelledError:
                # Peers with a live commission can still ask under their own identity.
                pending.set_result(PermissionDecision(True))
                raise
            except Exception as exc:  # noqa: BLE001 - no answer is a refusal
                logger.warning("asking for scoped permission failed: %s", type(exc).__name__)
                return result
            finally:
                self._pending.pop(pending_key, None)
                if not pending.done():
                    pending.set_result(result)
        return PermissionDecision(False, DENIED_NO_ANSWER)

    async def mode(self, category: str, key: str | None = None) -> str:
        """Return how the settings have this asked about as of now: ``allow``, ``first_ask``, ``always_ask`` or ``deny``."""
        return await self._store.mode(category, key)

    async def forbidden(self, category: str, key: str | None = None) -> bool:
        """Whether the settings forbid this as of now; nobody is asked.

        For after a question of another kind that the user may have taken
        long to answer: the settings may have been changed meanwhile, and a
        ``deny`` set since wins, as it does over the answer to a permission
        question.
        """
        return await self._store.mode(category, key) == "deny"

    def _under_rules(self, resource: str, also: tuple[str, ...]) -> str:
        """Return what an approval is of, for something that goes by the rules of other categories as well.

        It is asked about under one of them. To allow that one for good would
        allow all it covers, so that is not offered; and what was allowed for
        the session is over once any of them was tightened, also when that
        was undone since, as it is for the one it was asked under.
        """
        return json.dumps([resource, *(self._store.revision(category) for category in also)]) if also else resource

    async def strictest(self, *categories: str) -> str:
        """Return which of these the settings are strictest about as of now, the first of those that are alike."""
        ranks = [_MODE_RANK[await self._store.mode(category)] for category in categories]
        return categories[ranks.index(min(ranks))]

    async def ask_each_time(
        self,
        commission_id: str,
        category: str,
        *,
        detail: dict[str, Any] | None = None,
        at_answer: Callable[[], None] | None = None,
        options: tuple[str, ...] = CHOICES_ALWAYS_ASK,
    ) -> PermissionDecision:
        """Ask the user about something no setting answers, and that no earlier answer covers.

        For what is asked about as an event rather than as a kind of action
        (``BROWSER_REOPEN``: the user closed the browser, and a task wants
        it again). The answers on offer are to allow it this once or to
        refuse; nothing is kept of either. ``at_answer`` is done the
        moment the answer to this question is in (``PermissionAsk``).
        With wider ``options`` which one was given is in the decision
        (``choice``), for whoever asks to keep to; it is kept nowhere here.
        """
        if self._asker is None:
            return PermissionDecision(False, DENIED_NO_ANSWER)
        ask = PermissionAsk(
            category=category, key=None, detail=dict(detail or {}), options=options, at_answer=at_answer
        )
        try:
            choice = await self._asker(commission_id, ask)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - no answer is a refusal
            logger.warning("asking the user failed: %s", type(exc).__name__)
            return PermissionDecision(False, DENIED_NO_ANSWER)
        if choice in ("always", "session") and choice not in options:
            # Approved, though more widely than was offered: it covers this once.
            choice = "once"
        if choice not in ("always", "session", "once"):
            return PermissionDecision(False, DENIED_BY_USER)
        return PermissionDecision(True, asked=True, choice=choice)

    async def grant_run(
        self,
        commission_id: str,
        category: str,
        *,
        scope: GrantScope,
        still_valid: Callable[[], bool] | None = None,
    ) -> bool:
        """Cover follow-up calls for a category the user just turned on, if it asks once.

        For the keyboard and mouse (``RUN_SCOPED_CATEGORIES``) this grants a
        ``"run"`` loan for ``commission_id``; for the browser
        (``COMMISSION_SCOPED_CATEGORIES``) this grants a ``"session"`` loan on
        ``sharing_root`` with the same commission-wide lifetime and branch
        isolation rules as any other browser approval. Only a category on
        ``first_ask`` is covered; ``deny`` and ``always_ask`` stay as the
        settings say, and a setting tightened afterwards withdraws what is
        granted here like any loan.

        ``still_valid`` is what the caller took before it asked the user
        (``PermissionGate.current_run`` and ``current_rules``): nothing is
        granted on an answer that no longer stands, neither when this is
        called nor after the waits in it. The settings are looked at again
        after the lineage is read, a tightening put back included.
        Returns whether a grant was made.
        """
        if category not in (RUN_SCOPED_CATEGORIES | COMMISSION_SCOPED_CATEGORIES) or not scope.registered() or not scope.provider:
            return False
        if still_valid is not None and not still_valid():
            return False
        work = self._work.setdefault(commission_id, object())
        lookup = object()
        ended = self._lineage_lookups[lookup] = set()
        slot = _slot(category, None)
        received: set[str] = set()
        try:
            if await self._store.mode(category) != "first_ask":
                return False
            revision = self._store.revision(*slot)
            lineage = await self._lineage(commission_id, received, verified=True)
            if await self._store.mode(category) != "first_ask" or self._store.revision(*slot) != revision:
                return False
        finally:
            del self._lineage_lookups[lookup]
        if (
            not lineage
            or not ended.isdisjoint(lineage)
            or self._work.get(commission_id) is not work
            or not scope.registered()
            or (still_valid is not None and not still_valid())
        ):
            return False
        branch = tuple(lineage)
        if category in COMMISSION_SCOPED_CATEGORIES:
            sharing_root = self._sharing_lineage(lineage, received)[-1]
            ancestors = branch[branch.index(sharing_root):]
            self._record_loan(sharing_root, branch[-1], slot, scope, "session", branch=ancestors)
        else:
            self._record_loan(commission_id, branch[-1], slot, scope, "run", branch=branch)
        return True

    async def _decide_again(self, category: str, key: str | None) -> PermissionDecision:
        """Decide a request the user approved after the settings changed under the question.

        The new settings win: ``deny`` refuses, and the approval covers this one
        request only, so it never turns the category into ``allow``.
        """
        if await self._store.mode(category, key) == "deny":
            return PermissionDecision(False, DENIED_BY_SETTINGS)
        return PermissionDecision(True, asked=True)
