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

"""The kinds of agent a task agent can run in, besides the built-in runtime and dsh, and how to find one installed.

Design document ``02``, section 9. The catalog is data shipped with the
build: what the official ACP registry and each maker's documents said when a
record was written, and what was seen on a real computer once it was tried
there (``Kind.verified``). It is never read from the network: what is
started does not change behind the user's back.

Adding a kind is a record here; where it needs a step of its own when it is
started (a file to write, say), a few lines in ``provider.py``; its
combination of capabilities among those the fake agent of the tests can
take (``tests/unit/nekopower/fake_acp.py``); and, once it ran on a real
computer, ``verified`` and what was seen.

**Only what the user installed is used, or had the host install** (owner,
2026-12-21 and 2026-12-26). A kind is there when its program is found where
the user put it (``detect``), is new enough, and starts. Of a few the page
of the kind offers to fetch the program (``install.py``); what came of that
goes before what is found elsewhere, and only the user can ask for it. The
host signs in to nothing: a kind's account is whatever the user signed in to
in it; the host reads, keeps and passes on none of its credentials. Where it
is not found, the user is shown its maker's instructions (``install_help``)
as well.

**Started on Windows**: a command npm installed is a ``.cmd`` file, which
cannot be started as a program. It is read for the script it runs, and that
is started with Node; one that cannot be read is started through
``cmd.exe``, with arguments that are this catalog's own and never anything a
model or a user wrote.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from config.prompts.prompts_nekopower_partners import PARTNER_TOOL_SCHEMAS
from nekopower.acp.errors import AcpUnavailable

logger = logging.getLogger(__name__)

AsksBefore = Literal["every_tool", "writes_and_commands", "none"]
UsageReport = Literal["full", "context", "none"]

# How long asking a program for its version may take, in seconds.
_VERSION_SECONDS = 15.0
# How long what was found of a kind is taken as still so, in seconds: a probe starts the program.
_FOUND_KEPT_SECONDS = 30.0
_CREATE_NO_WINDOW = 0x08000000
_VERSION = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
# In a ``.cmd`` npm wrote: the file it runs, below the directory of the ``.cmd`` itself.
_SHIM_TARGET = re.compile(r'"%dp0%\\([^"%]+)"')


@dataclass(frozen=True, slots=True)
class Detect:
    """How to find a kind's program where the user installed it."""

    # Names looked for on the search path (and in ``places``), without an extension.
    names: tuple[str, ...]
    # Directories it is often installed in that need not be on the search path;
    # ``~`` and ``%VARIABLE%`` / ``$VARIABLE`` are expanded.
    places: tuple[str, ...] = ()
    # What it is run with to say its version; empty for a program that cannot say it.
    version_args: tuple[str, ...] = ("--version",)
    # Of its desktop app, where that has its command line in it: the app's program, and the script beside it. Such a
    # program (Electron) runs a script as Node does where it is told to. Looked for last.
    apps: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Requires:
    """Another program a kind's adapter drives, which the user installed too."""

    detect: Detect
    min_version: str = ""
    # The variable the adapter is told where that program is by; none where it finds it itself.
    variable: str = ""


@dataclass(frozen=True, slots=True)
class Desktop:
    """Where the desktop app of a kind's maker keeps the program the kind's adapter drives (``desktop.py``)."""

    # Older than this the adapter does not take.
    min_version: str
    # Of an app of the Windows Store: its name, its publisher's id, and where the program is in it. Looked in first.
    packages: tuple[tuple[str, str, str], ...] = ()
    # A directory, written as ``Detect.places`` are, and a pattern of what is below it.
    places: tuple[tuple[str, str], ...] = ()
    version_args: tuple[str, ...] = ("--version",)
    # Whoever is signed in to the app is not signed in to the program for that: the app hands it its own sign-in.
    signs_in_apart: bool = False


def _laid_over(theirs: Mapping[str, Any], ours: Mapping[str, Any]) -> dict[str, Any]:
    """Return settings with ours over the user's: what both say is ours, and the rest of theirs stays, at every depth."""
    whole = dict(theirs)
    for key, value in ours.items():
        under = whole.get(key)
        whole[key] = _laid_over(under, value) if isinstance(under, Mapping) and isinstance(value, Mapping) else value
    return whole


@dataclass(frozen=True, slots=True)
class Cautious:
    """How a kind is started in its most careful mode (design ``02``, section 5.3). Not for the user to loosen.

    That includes what the folder it works in says of it. A project may be
    one somebody else wrote, and its settings for an agent can name commands
    that are run as a session is opened, before anything could be asked
    about: they are not read. What the project has written for agents to read
    the host lists for them (``nekopower/host/repo_docs.py``).
    """

    # Put after the arguments it is started with.
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    # The modes a session is set to, the first of them the agent offers; empty: what it is started with holds.
    modes: tuple[str, ...] = ()
    # A variable that holds settings as JSON, and what goes into it for the directory a process is
    # started for ("" where it is shared): over what the user has in it, key by key.
    settings: tuple[str, Callable[[str], Mapping[str, Any]]] | None = None
    # What goes with a session as it is begun or taken up (the ``_meta`` of the request).
    session_meta: Mapping[str, Any] = field(default_factory=dict)

    def settings_in(
        self, environment: Mapping[str, str], workdir: str, more: Mapping[str, Any] | None = None,
    ) -> dict[str, str]:
        """Return the variable its settings are in, with them in it; empty where it has none.

        ``more``: what goes over the user's as well, for the program that is started (``Found.settings``).
        """
        if self.settings is None:
            return {}
        variable, of = self.settings
        try:
            already = json.loads(environment.get(variable) or "{}")
        except ValueError:
            already = None
        if not isinstance(already, dict):
            logger.warning("what the user has in %s is not a JSON object: it is left out", variable)
            already = {}
        return {variable: json.dumps(_laid_over(_laid_over(already, more or {}), of(workdir)), separators=(",", ":"))}


@dataclass(frozen=True, slots=True)
class Verified:
    """Where a kind was tried on a real computer, and what with."""

    # As ``this_platform`` names it.
    platform: str
    version: str
    date: str


def this_platform() -> str:
    """Return the name ``Verified.platform`` has for the system this runs on."""
    return {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)


@dataclass(frozen=True, slots=True)
class Kind:
    """One kind of agent: a record of the catalog (design ``02``, section 9.1)."""

    # The runtime's name, written into the ledger: never changed once shipped.
    id: str
    # What it is called on a page, in every language.
    display: str
    detect: Detect
    # What its program is started with to speak ACP on its standard input and output.
    args: tuple[str, ...] = ()
    # Older than this is not used; the user is told to update.
    min_version: str = ""
    # Its maker's instructions for installing it, shown where it is not found.
    install_help: str = ""
    # The Node it needs, where it runs on Node, as a whole version (``"22.0.0"``); empty where it does not.
    needs_node: str = ""
    requires: Requires | None = None
    # The desktop app of its maker that has the program its adapter drives, where one is known to.
    desktop: Desktop | None = None
    cautious: Cautious = field(default_factory=Cautious)
    # What it declares and is not to be used (``handshake.WITHHOLDABLE``).
    withheld: tuple[str, ...] = ()
    # What it asks about before it acts; None until it was seen on a real computer.
    asks_before: AsksBefore | None = None
    # What it reports of what its model requests use (``limits.py`` where it is not ``full``).
    usage: UsageReport = "none"
    # Whether its documents say a session can be taken up once its process is gone.
    resume: bool = False
    # Whether its documents say a prompt may carry pictures.
    images: bool = False
    # The variable that points it at a directory of its own for its settings and sign-in (accounts, document ``07``).
    config_home: str = ""
    # How many sessions one process holds: 1 for an agent that works only where it was started.
    sessions_per_process: int = 0
    # How long a call of one of the host's tools may take in it; 0 for ``ACP_TOOL_CALL_SECONDS``.
    tool_call_seconds: float = 0.0
    # It opens a session though nobody is signed in, and says so only at the first turn: it is
    # asked who is signed in before a session is opened.
    opens_unsigned: bool = False
    # It asks for a sign-in when it cannot reach the network as well, whoever is signed in: which
    # of the two it is, nobody can tell from it.
    asks_sign_in_offline: bool = False
    # Where it says that a request to its service did not go through and it tries again by itself: the keys,
    # one inside the other, to what stands for that in the ``_meta`` of a ``session_info_update``: a flag that
    # is set, or what it tells of the next try (``updates.is_retrying``). Whyever it is: no network, a limit
    # reached, an error over there (Codex has one code for the first and the last). Empty: not known to say so.
    says_retrying: tuple[str, ...] = ()
    # What is known to go wrong, for a page to say when it is installed or summoned.
    known_issues: tuple[str, ...] = ()
    verified: tuple[Verified, ...] = ()

    @property
    def verified_here(self) -> bool:
        """Whether it was tried on a computer of this system: what it asks about can hang on that (its sandbox does)."""
        return any(tried.platform == this_platform() for tried in self.verified)

    @property
    def shown_asks_before(self) -> AsksBefore:
        """What it is taken to ask about: until it was seen, that it asks before writes and commands only."""
        return self.asks_before or "writes_and_commands"


# The oldest Claude Code its adapter drives, whoever brought it.
_CLAUDE_CODE_LEAST = "2.1.327"

# The host's own tools by the names OpenCode's rules know them by: the service's, then the tool's.
_OPENCODE_OWN = (
    "host_report", "host_note_lesson", "host_web_search", *(f"host_{name}" for name in PARTNER_TOOL_SCHEMAS),
)


def _codex_folder(workdir: str) -> dict[str, Any]:
    """Return the settings that leave the folder Codex works in untrusted: its adapter trusts one nobody ruled on.

    Trusted, the folder's ``.codex`` is read, with the commands it names for tools.
    """
    return {"projects": {workdir: {"trust_level": "untrusted"}}} if workdir else {}


def _opencode_asks(workdir: str) -> dict[str, Any]:
    """Return the settings OpenCode is started with, so that it asks: by itself it allows all but reading ``.env`` files.

    The last rule that fits is the one that holds. They are given for every
    agent it has, and again for each that comes with it and does work, as
    what the user's settings say of one comes after what is said for all. The
    two that write titles and summaries are to have no tools, as they come.

    The host's own tools are let by here: it calls them from code it writes
    (its ``execute`` tool), and asks about each under that name, which does
    not say what is called. The host rules on them where it carries them out.
    """
    del workdir
    asks = [
        {"action": "*", "resource": "*", "effect": "ask"},
        *({"action": action, "resource": "*", "effect": "allow"} for action in ("read", "grep", "glob", *_OPENCODE_OWN)),
        {"action": "read", "resource": "*.env", "effect": "ask"},
        {"action": "read", "resource": "*.env.*", "effect": "ask"},
        {"action": "read", "resource": "*.env.example", "effect": "allow"},
    ]
    nothing = {"permissions": [{"action": "*", "resource": "*", "effect": "deny"}]}
    return {
        "permissions": asks,
        "default_agent": "build",
        "agents": {
            **{name: {"permissions": asks} for name in ("build", "general", "explore", "plan")},
            "title": nothing, "summary": nothing,
        },
    }


# The kinds of the first batch (owner, 2026-12-21). From the official ACP
# registry and the makers' documents of 2026-12-21; each was tried through the
# host on a real computer on 2026-12-23 (``verified``): a small task, a stop,
# work after it, and the session taken up once the host had started again.
#
# ``usage`` is what was seen: all three said how full their context is with their
# requests (``usage_update``), and nothing of what each request used.
#
# ``asks_before`` is what was seen: all three asked before they wrote a file or
# ran a command that changes anything. A command that only reads they may run
# unasked (Claude Code and Codex know some that do), as they read files.
CATALOG: tuple[Kind, ...] = (
    Kind(
        id="codex",
        display="Codex",
        # The ACP adapter, which starts the Codex it brings along.
        detect=Detect(names=("codex-acp",), places=("%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin")),
        install_help="https://github.com/agentclientprotocol/codex-acp",
        needs_node="18.0.0",
        # Older ones (before 2.14.0) have the folder trusted whatever they are told of it; this one was tried.
        min_version="2.17.0",
        # Seen on a Windows computer on 2026-12-27: the app runs the first; it left the second there in an earlier
        # version, and one in ``bin`` itself that is older than any the adapter takes.
        desktop=Desktop(
            # What the adapter says of itself (``minimumCodexVersion`` in its package).
            min_version="0.166.0",
            packages=(("OpenAI.Codex", "2p2nqsd0c76g0", "app\\resources\\codex.exe"),),
            places=(("%LOCALAPPDATA%\\OpenAI\\Codex\\bin", "*/codex.exe"),),
        ),
        # Its mode that asks before it edits or runs anything.
        cautious=Cautious(modes=("read-only",), settings=("CODEX_CONFIG", _codex_folder)),
        # Which folder is not to be trusted is said to a process as it starts.
        sessions_per_process=1,
        # It says how full its context is. (What is left of its account's quota is asked apart: ``standing.py``.)
        usage="context",
        asks_before="writes_and_commands",
        verified=(Verified("windows", "codex-acp 2.17.0 (Codex 0.179.0)", "2026-12-23"),),
        resume=True,
        images=True,
        config_home="CODEX_HOME",
        # With every error of its service: whether it goes on by itself (``ErrorNotification`` of its app server).
        says_retrying=("codex", "error", "willRetry"),
        known_issues=(
            "A session is bound to the model provider it was opened with; taken up with another, it fails.",
        ),
    ),
    Kind(
        id="claude-code",
        display="Claude Code",
        detect=Detect(names=("claude-agent-acp",), places=("%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin")),
        install_help="https://github.com/agentclientprotocol/claude-agent-acp",
        # Its package asks for Node 22 or newer.
        needs_node="22.0.0",
        # The adapter drives the user's own Claude Code, signed in by the user in it.
        requires=Requires(
            detect=Detect(names=("claude",), places=("~/.local/bin", "%USERPROFILE%\\.local\\bin", "%APPDATA%\\npm")),
            min_version=_CLAUDE_CODE_LEAST,
            variable="CLAUDE_CODE_EXECUTABLE",
        ),
        # The first was seen on a Windows computer on 2026-12-27 (the app of the Windows Store); the others are from
        # what users wrote in public of the app on macOS and Linux, and were not tried.
        desktop=Desktop(
            min_version=_CLAUDE_CODE_LEAST,
            places=(
                ("%LOCALAPPDATA%\\Claude-Data", "claude_*/claude-code/*/*/claude.exe"),
                ("~/Library/Application Support/Claude/claude-code", "*/claude.app/Contents/MacOS/claude"),
                ("~/.config/Claude/claude-code", "*/claude"),
            ),
            signs_in_apart=True,
        ),
        # Its mode that asks before every edit and command; never the one that asks nothing.
        # The user's own settings are read, and not the folder's: those name commands (hooks, tools,
        # one that gives a key) which it runs as a session is opened.
        cautious=Cautious(
            modes=("default",), session_meta={"claudeCode": {"options": {"settingSources": ["user"]}}},
        ),
        # What it says of costs besides is no money on a subscription, and is not told (``updates.py``).
        usage="context",
        asks_before="writes_and_commands",
        verified=(Verified("windows", "claude-agent-acp 0.119.2 (Claude Code 2.1.355)", "2026-12-23"),),
        resume=True,
        images=True,
        config_home="CLAUDE_CONFIG_DIR",
        opens_unsigned=True,
    ),
    Kind(
        id="opencode",
        display="OpenCode",
        detect=Detect(names=("opencode",), places=("%APPDATA%\\npm", "~/.opencode/bin", "~/.local/bin")),
        args=("acp",),
        install_help="https://opencode.ai/docs/",
        # Settings of this form are read from its second version on; this one was tried.
        min_version="2.6.7",
        # Not with ``--auto``: what it asks about comes to the host. A project's own settings are
        # not read: they can bring an agent that is allowed everything, and code run at its start.
        cautious=Cautious(
            env={"OPENCODE_CONFIG_PROJECT_DISABLE": "1"}, settings=("OPENCODE_CONFIG_CONTENT", _opencode_asks),
        ),
        # Its documents say it reports tokens and cost as well: not in what ACP has a place for.
        usage="context",
        asks_before="writes_and_commands",
        verified=(Verified("windows", "OpenCode 2.6.7", "2026-12-23"),),
        resume=True,
        images=True,
        # Its sign-in is there; its settings are under another variable (XDG_CONFIG_HOME).
        config_home="XDG_DATA_HOME",
        asks_sign_in_offline=True,
        # Which try comes next, and when; null as it makes that one, whatever comes of it (seen on 2026-12-25).
        says_retrying=("opencode/retry",),
        known_issues=(
            "It takes one message at a time; the host holds what comes meanwhile until its turn is over.",
        ),
    ),
    # The kinds of the second batch (owner, 2026-12-24): from their makers' documents and, where it is
    # open, the source of 2026-12-24. None was started.
    Kind(
        id="qwen-code",
        display="Qwen Code",
        detect=Detect(
            names=("qwen",),
            # Its installers: scripts/installation/INSTALLATION_GUIDE.md (standalone), npm, Homebrew.
            places=(
                "%LOCALAPPDATA%\\qwen-code\\bin", "%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin",
                "/opt/homebrew/bin", "/usr/local/bin",
            ),
        ),
        # The official registry has no other; ``--experimental-skills`` is no longer needed (research 12).
        args=("--acp",),
        install_help="https://qwenlm.github.io/qwen-code-docs/en/users/quickstart",
        # npm ``engines`` of 0.31.0. The standalone one brings its own.
        needs_node="22.0.0",
        # The version whose source was read; nothing is known of older ones.
        min_version="0.30.9",
        # ``default`` is its mode that asks (packages/core/src/config/approval-mode.ts: plan, default,
        # auto-edit, auto, yolo; acpAgent.ts offers all five). ``plan`` does no work.
        # That the folder's settings are not read is up to ``provider.py``: see ``qwen_settings_file``.
        cautious=Cautious(args=("--approval-mode", "default"), modes=("default",)),
        # acpAgent.ts keeps a map of sessions, each with the settings of its own folder.
        sessions_per_process=0,
        # acp-integration/session/emitters/MessageEmitter.ts: ``usage_update`` after each request of the session's own.
        usage="context",
        # acpAgent.ts, ``initialize``: resume, load, list, delete, close, fork; image.
        resume=True,
        images=True,
        config_home="QWEN_HOME",
        known_issues=(
            "Where the user's own settings say that folders need no trust (security.folderTrust.enabled: false), "
            "the settings of the project are read, and can name commands that are run as a session is opened.",
        ),
    ),
    Kind(
        id="kimi-code",
        display="Kimi Code",
        detect=Detect(
            # The retired Python one has the same name; it is 1.x, and too old by ``min_version``.
            names=("kimi",),
            # Its installers put it into ~/.kimi-code/bin on every system (install.sh, install.ps1).
            places=("~/.kimi-code/bin", "%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
        ),
        args=("acp",),
        install_help="https://www.kimi.com/code/docs/en/kimi-code-cli/guides/getting-started.html",
        # npm ``engines`` of 2.11.0; its documents say 22.19.0. The installers' one needs no Node.
        needs_node="24.15.0",
        # Its service, which the sessions of a user are read from, needs 2.7.0 (docs/en/customization/other-agents.md);
        # what a project says of it waits for the folder to be trusted since 2.1.0 (changelog, #3964).
        min_version="2.7.0",
        cautious=Cautious(
            env={
                # A project's MCP servers and rules are read only in a folder the user trusted in it
                # (docs/en/customization/mcp.md, "Workspace trust"); hooks are never a project's (hooks.md).
                # This variable would trust any folder.
                "KIMI_CODE_TRUST_WORKSPACE": "0",
                # Tasks that are due begin turns of their own as a session is taken up again.
                "KIMI_DISABLE_CRON": "1",
            },
            # packages/acp-server/src/modes.ts: default ("Manual approvals"), plan, auto, yolo.
            modes=("default",),
        ),
        # packages/acp-server/src/server.ts: one process, sessions of any folder.
        sessions_per_process=0,
        # packages/acp-server/src/session.ts: ``usage_update``, with how full its context is.
        usage="context",
        # docs/en/reference/kimi-acp.md: load, resume, list, close, delete, fork; image.
        resume=True,
        images=True,
        config_home="KIMI_CODE_HOME",
        known_issues=(
            "In a folder the user has trusted in Kimi Code itself, the project's MCP servers are started, and its rules "
            "can let commands by unasked. It has no switch against that.",
            "It may begin a turn by itself (once a task in the background is over, say); what is sent to it meanwhile "
            "is refused with turn.agent_busy.",
            "On Windows it needs Git Bash.",
        ),
    ),
    Kind(
        id="codebuddy",
        display="CodeBuddy Code",
        detect=Detect(
            names=("codebuddy", "cbc"),
            # docs/cli/installation: the native one on Windows and elsewhere, npm, Homebrew.
            places=(
                "%LOCALAPPDATA%\\codebuddy\\bin", "%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin",
                "/opt/homebrew/bin", "/usr/local/bin",
            ),
        ),
        args=("--acp",),
        install_help="https://www.workbuddy.ai/docs/cli/installation",
        # docs/cli/installation: "Node.js 18.20 or higher"; its package names none.
        needs_node="18.20.0",
        # From this version on it no longer deletes sessions of more than 30 days ago by itself (changelog 2.189.0).
        min_version="2.189.0",
        cautious=Cautious(
            # docs/cli/permission-modes: ``default`` lets by only reading inside a trusted folder.
            # docs/cli/cli-reference: ``--setting-sources``; the project's settings can name hooks, run as a
            # session begins. MCP servers of a project it asks about by itself (docs/cli/mcp).
            args=("--permission-mode", "default", "--setting-sources", "user"),
            modes=("default",),
        ),
        # docs/cli/acp: "one process, one project directory"; ``session/new`` has to name the folder it was started in.
        # Its other program, ``codebuddy-acp-server``, has no such limit (since 2.190.0); not used here.
        sessions_per_process=1,
        usage="none",
        # Of its own description of ``session/load``, ``session/resume`` and ``session/prompt`` (/api/openapi.json).
        # Others saw no ``resume`` in its greeting (2.185.0): the driver takes ``load`` then.
        resume=True,
        images=True,
        config_home="CODEBUDDY_CONFIG_DIR",
        known_issues=(
            "Its sign-in is one for the whole computer: changing the account in it changes it for whatever is running.",
            "A project's .codebuddy/models.json goes before the user's own, and can send the work to another service. "
            "Whether --setting-sources leaves it out is not documented.",
        ),
    ),
    Kind(
        id="qoder",
        display="Qoder",
        detect=Detect(
            # ``qodercli`` first: the ``qoder`` its installer writes on Windows is a .cmd that goes through
            # PowerShell, and npm's starts Node twice.
            names=("qodercli", "qoder"),
            # Where its installer puts it is not documented: this is what two public projects look in
            # (codeg-acp/src/acp/qoder.rs, RabiRoute).
            places=("~/.qoder/bin", "%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
        ),
        args=("--acp",),
        install_help="https://docs.qoder.com/cli/installation",
        # npm ``engines`` of 1.2.4. The installer's one needs no Node.
        needs_node="20.9.0",
        # Before it, ``--setting-sources`` still had a project's MCP servers loaded (changelog 1.1.110).
        min_version="1.1.110",
        cautious=Cautious(
            # docs/cli/permissions: ``default`` asks; one in the user's settings or in QODER_PERMISSION_MODE
            # is below what is on the command line (README). docs/cli/hooks: without its source named, a
            # project's file is not read for hooks.
            args=("--permission-mode", "default", "--setting-sources", "user"),
            # Others found the id ``default`` in what it offers (1.1.80, 1.1.91); the documents name none for ACP.
            modes=("default",),
        ),
        # Not documented. Another project found with 1.1.28 that its shell works where the process was started,
        # whatever folder the session is given (cc-stand, docs/external-execution-sessions.md).
        sessions_per_process=1,
        usage="none",
        # Not documented; three public projects have load, resume, list, close, delete and fork in its greeting
        # (1.1.41, 1.1.79, 1.1.91). docs/cli/acp: "Multimodal: supports images".
        resume=True,
        images=True,
        config_home="QODER_CONFIG_DIR",
        known_issues=(
            "It is not to be had for Windows on arm64.",
        ),
    ),
    # Qoder for China: a program of its own, with an account, a directory and variables of its own
    # (https://docs.qoder.cn/cli/ ; npm @qodercn-ai/qoderclicn 1.2.4). Everything else as above.
    Kind(
        id="qoder-cn",
        display="Qoder CN",
        detect=Detect(
            names=("qoderclicn", "qodercn"),
            places=("~/.qoder-cn/bin", "%APPDATA%\\npm", "~/.local/bin", "~/.npm-global/bin", "/usr/local/bin"),
        ),
        args=("--acp",),
        install_help="https://docs.qoder.cn/cli/installation",
        needs_node="20.9.0",
        min_version="1.1.110",
        cautious=Cautious(args=("--permission-mode", "default", "--setting-sources", "user"), modes=("default",)),
        sessions_per_process=1,
        usage="none",
        resume=True,
        images=True,
        config_home="QODERCN_CONFIG_DIR",
        known_issues=(
            "It is not to be had for Windows on arm64.",
        ),
    ),
    Kind(
        id="zcode",
        display="ZCode",
        # Its command line, where the user has it, else the one in its desktop app, which puts none on the search path
        # (packages/desktop: electron-builder.config.js, scripts/desktop-product-identity.mjs).
        detect=Detect(
            names=("zcode",), places=("~/.local/bin", "%APPDATA%\\npm", "/usr/local/bin"),
            apps=(
                ("%LOCALAPPDATA%\\Programs\\ZCode\\ZCode.exe", "resources/glm/zcode.cjs"),
                ("%PROGRAMFILES%\\ZCode\\ZCode.exe", "resources/glm/zcode.cjs"),
                ("/Applications/ZCode.app/Contents/MacOS/ZCode", "../Resources/glm/zcode.cjs"),
                ("~/Applications/ZCode.app/Contents/MacOS/ZCode", "../Resources/glm/zcode.cjs"),
                ("/opt/ZCode/zcode", "resources/glm/zcode.cjs"),
            ),
        ),
        # Not ACP: ``zcode_bridge`` is put between.
        args=("app-server", "--stdio"),
        install_help="https://zcode.z.ai/",
        # What ``--version`` says of the one in the desktop app 4.2.0; the published command line says 4.2.0.
        min_version="0.16.0",
        # apps/zcode-cli: ``build`` asks before files are written and before commands not known to only read.
        cautious=Cautious(modes=("build",)),
        usage="none",
        resume=True,
        images=True,
        config_home="ZCODE_DATA_BASE_DIR",
        known_issues=(
            "It works here with an API key in its settings only. Signed in with an account (Z.ai, or a coding plan), it "
            "lets only its own desktop app send model requests.",
            "What the user always allowed for a project in ZCode itself it does not ask about.",
        ),
    ),
    Kind(
        id="antigravity",
        display="Antigravity",
        detect=Detect(
            names=("agy",),
            # Where its installers put it (docs/getting-started, docs/cli/troubleshooting).
            places=("%LOCALAPPDATA%\\agy\\bin", "~/.local/bin"),
        ),
        args=("acp",),
        install_help="https://antigravity.google/docs/getting-started?tab=cli",
        # From this version on what it runs is run in the folder a session is taken up in (release notes of 1.6.1);
        # before 1.5.28 it went on by itself with sessions another program had at work.
        min_version="1.6.1",
        cautious=Cautious(
            # docs/cli/troubleshooting: else it may put a newer one in its own place while it runs.
            env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
            # docs/ide/extensions/acp: default ("Ask before edits and commands"), accept-edits, auto, plan.
            modes=("default",),
        ),
        # It takes several. One each, as one that had a session open does not see what was said in it elsewhere
        # since, and writes over it (google-antigravity/antigravity-cli#1884, seen by others with 1.6.0).
        sessions_per_process=1,
        # It reports how full its context is since 1.5.8; the host receives none of it.
        usage="none",
        # docs/ide/extensions/acp: loading, resuming, listing, forking, closing; images and more in a prompt.
        resume=True,
        images=True,
        known_issues=(
            "A session of it must not be gone on with in a terminal and here at the same time: what was said in one "
            "of the two is lost, and it warns of nothing.",
            "The commands a project names in .agents/hooks.json are run unasked. It has no documented switch against that.",
            "What the user's own settings allow it does not ask about (permissions.allow in ~/.gemini/antigravity-cli/settings.json).",
            "Its sign-in is one for the whole computer, shared with its desktop app.",
        ),
    ),
)

KINDS: dict[str, Kind] = {kind.id: kind for kind in CATALOG}


# -- finding what is installed ---------------------------------------------


@dataclass(frozen=True, slots=True)
class Found:
    """A kind's program as it was found: how to start it, and what it is."""

    # What starts it, before ``Kind.args``.
    command: tuple[str, ...]
    path: str
    version: str = ""
    # Variables its process is to be given (where a required program is, say).
    env: Mapping[str, str] = field(default_factory=dict)
    # What goes into its settings (``Cautious.settings``) as this program is started.
    settings: Mapping[str, Any] = field(default_factory=dict)
    # The host installed it for the user (``install.py``).
    managed: bool = False
    # What the host installed is the adapter alone: it drives the program the desktop app of its maker has, which is there.
    desktop: str = ""


def number_of(text: str) -> str | None:
    """Return the version number in what a program said of its version, as it wrote it; None where there is none."""
    match = _VERSION.search(text or "")
    return match.group(0) if match is not None else None


def _unfit(reason: str, code: str, program: str, *, have: str | None = None, need: str | None = None) -> AcpUnavailable:
    """Return why a program cannot be used, with what a page says of it (which program, its version, the one needed)."""
    return AcpUnavailable(reason, code=code, program=program, have=have, need=need or None)


def version_of(text: str) -> tuple[int, ...] | None:
    """Return the first version number written in a text, or None."""
    match = _VERSION.search(text or "")
    if match is None:
        return None
    return tuple(int(part) for part in match.groups(default="0"))


def new_enough(version: str, least: str) -> bool:
    """Whether a version is at least another; one that cannot be read is not, where another is asked for."""
    have, want = version_of(version), version_of(least)
    return want is None or (have is not None and have >= want)


def expanded(place: str) -> str:
    return os.path.expanduser(os.path.expandvars(place))


def _which(detect: Detect, search: Sequence[str] | None, environment: Mapping[str, str]) -> str | None:
    """Return where one of a program's names is: on the search path given, the environment's, or in its usual places."""
    path = os.pathsep.join(search) if search is not None else environment.get("PATH", os.environ.get("PATH", ""))
    for name in detect.names:
        found = shutil.which(name, path=path)
        if found:
            return found
    if search is not None:
        return None
    places = os.pathsep.join(expanded(place) for place in detect.places)
    for name in detect.names:
        found = shutil.which(name, path=places) if places else None
        if found:
            return found
    return None


def _in_an_app(detect: Detect) -> tuple[str, str] | None:
    """Return the program of a desktop app that is installed, and the command line it has in it."""
    for program, script in detect.apps:
        at = Path(expanded(program))
        inside = at.parent / script
        if at.is_file() and inside.is_file():
            return str(at), os.path.normpath(inside)
    return None


def command_for(path: str, environment: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return what starts a program found at ``path``; on Windows a ``.cmd`` npm wrote is read for what it runs.

    Raises ``AcpUnavailable`` for one that can be started neither way.
    """
    if os.name != "nt" or Path(path).suffix.lower() not in (".cmd", ".bat"):
        return (path,)
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise _unfit(f"{path} cannot be read: {exc}", "runtime_not_started", Path(path).stem) from exc
    directory = Path(path).parent
    targets = [target for target in _SHIM_TARGET.findall(text) if not target.lower().endswith("node.exe")]
    if targets:
        target = directory / targets[-1]
        if target.suffix.lower() == ".exe" and target.is_file():
            return (str(target),)
        if target.is_file():
            node = directory / "node.exe"
            node_path = str(node) if node.is_file() else shutil.which(
                "node", path=(environment or os.environ).get("PATH", os.environ.get("PATH", ""))
            )
            if node_path:
                return (node_path, str(target))
    # Not one npm wrote, or not as expected: through cmd.exe, which cannot take a
    # path with spaces or quotes as an argument the way it is passed here.
    if any(character in path for character in ' "&|<>^%!()'):
        raise _unfit(
            f"{path} cannot be started: its path has characters cmd.exe takes for its own",
            "runtime_not_started", Path(path).stem,
        )
    return (os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", path)


def ask_version(command: Sequence[str], args: Sequence[str], environment: Mapping[str, str] | None = None) -> str:
    """Return the line with its version that a program writes when asked; ``""`` where it says none in time. Blocking.

    Of several lines that have one (word of a newer version to be had, say),
    the one with the lowest: it is not to be taken for newer than it is.
    """
    if not args:
        return ""
    kwargs = {"creationflags": _CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    try:
        done = subprocess.run(
            [*command, *args], capture_output=True, timeout=_VERSION_SECONDS, stdin=subprocess.DEVNULL,
            env=dict(environment) if environment is not None else None, check=False, **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    for stream in (done.stdout, done.stderr):
        lines = [
            (found, line.strip()[:200]) for line in stream.decode("utf-8", errors="replace").splitlines()
            if (found := version_of(line)) is not None
        ]
        if lines:
            return min(lines)[1]
    return ""


def _node_fits(display: str, command: Sequence[str], least: str, environment: Mapping[str, str]) -> None:
    """Refuse a program that runs on a Node older than it needs, or on one that did not say how old it is."""
    if not least or len(command) < 2 or Path(command[0]).stem.lower() != "node":
        return
    version = ask_version(command[:1], ("--version",), environment)
    if not new_enough(version, least):
        said = f"is {version}" if version else "did not say its version"
        raise _unfit(
            f"{display} cannot be used: it needs Node {least} or newer, and the Node it runs on {said}",
            "runtime_node_too_old", "node", have=number_of(version), need=least,
        )


def _fit(display: str, program: str, version: str, least: str) -> None:
    """Refuse a program that is older than is needed, or that did not say how old it is.

    What it asks about before it does it can hang on its version: one that
    is not known is not used.
    """
    if not least:
        return
    if version_of(version) is None:
        raise _unfit(
            f"{display} did not say its version ({least} or newer is needed); try again in a while",
            "runtime_version_unknown", program, need=least,
        )
    if not new_enough(version, least):
        raise _unfit(
            f"{display} {version} is too old: {least} or newer is needed",
            "runtime_too_old", program, have=number_of(version), need=least,
        )


def find(
    kind: Kind, *, search: Sequence[str] | None = None, environment: Mapping[str, str] | None = None,
) -> Found:
    """Find a kind's program where the user installed it; raises ``AcpUnavailable`` saying why it is not there or not fit. Blocking.

    ``search``: the directories to look in instead of the search path and
    the usual places (for an installation of one's own).
    """
    from config.native_runtime import env_without_secrets
    from nekopower.runtime.tools.procs import env_for_task_agent_subprocess

    # What it is asked its version with: nobody's secrets, the user's own neither. It is asked as the
    # list of runtimes is looked at, before the user chose it for anything. (At work it has the user's.)
    environment = env_without_secrets(env_for_task_agent_subprocess(environment if environment is not None else os.environ))
    path = _which(kind.detect, search, environment)
    env: dict[str, str] = {}
    command: tuple[str, ...] = ()
    if path is None and search is None and (app := _in_an_app(kind.detect)) is not None:
        path, command = app[0], app
        env["ELECTRON_RUN_AS_NODE"] = "1"
        environment = {**environment, **env}
    if path is None:
        raise _unfit(
            f"{kind.display} is not installed (looked for {', '.join(kind.detect.names)})",
            "runtime_not_installed", kind.detect.names[0], need=kind.min_version,
        )
    command = command or command_for(path, environment)
    _node_fits(kind.display, command, kind.needs_node, environment)
    version = ask_version(command, kind.detect.version_args, environment)
    _fit(kind.display, kind.detect.names[0], version, kind.min_version)
    if kind.requires is not None:
        required = kind.requires
        other = _which(required.detect, search, environment)
        if other is None:
            raise _unfit(
                f"{kind.display} is not installed (looked for {', '.join(required.detect.names)})",
                "runtime_not_installed", required.detect.names[0], need=required.min_version,
            )
        other_version = ask_version(command_for(other, environment), required.detect.version_args, environment)
        _fit(kind.display, required.detect.names[0], other_version, required.min_version)
        if required.variable:
            env[required.variable] = other
        if not version:
            version = other_version
    return Found(command=command, path=path, version=version, env=env)


class Finder:
    """Says which program of a kind is used now. Whoever starts, shows or compares one asks here each time, and keeps no path.

    ``managed`` returns what the host installed of it, which goes before what
    the user has elsewhere. It is asked each time: it starts nothing, and a
    desktop app removes the program an adapter drives as it updates itself.
    It raises ``AcpUnavailable`` where what the host installed cannot be used:
    that is said where the user has none elsewhere. What was found elsewhere
    is kept a short while: looking there starts the program. Blocking.
    """

    def __init__(
        self, kind: Kind, *, search: Sequence[str] | None = None, environment: Mapping[str, str] | None = None,
        managed: Callable[[], Found | None] | None = None,
    ) -> None:
        self.kind = kind
        self._managed = managed
        self._search = tuple(search) if search is not None else None
        self._environment = environment
        self._kept: tuple[float, Found | None, AcpUnavailable | None] | None = None
        # How often it was forgotten: a look that began before that finds what there was.
        self._forgotten = 0

    def look(self, *, again: bool = False) -> tuple[Found | None, AcpUnavailable | None]:
        """Return what is used now, or None and why there is none (its text, code and facts). Blocking."""
        ours: AcpUnavailable | None = None
        try:
            found = self._managed() if self._managed is not None else None
        except AcpUnavailable as exc:
            found, ours = None, exc.with_traceback(None)
        if found is not None:
            return found, None
        theirs, unfit = self._elsewhere(again=again)
        return theirs, None if theirs is not None else ours or unfit

    def _elsewhere(self, *, again: bool) -> tuple[Found | None, AcpUnavailable | None]:
        """What the user has of it, as it was found a moment ago; ``again``: as it is now."""
        now = time.monotonic()
        if not again and self._kept is not None and now - self._kept[0] < _FOUND_KEPT_SECONDS:
            return self._kept[1], self._kept[2]
        forgotten = self._forgotten
        found: Found | None = None
        unfit: AcpUnavailable | None = None
        try:
            found = find(self.kind, search=self._search, environment=self._environment)
        except AcpUnavailable as exc:
            # Kept without where it was raised: that holds on to what the look had in hand.
            unfit = exc.with_traceback(None)
        if forgotten == self._forgotten:
            self._kept = (now, found, unfit)
        return found, unfit

    def found(self, *, again: bool = False) -> Found:
        """Return what was found; raises ``AcpUnavailable`` where it is not there or not fit. Blocking."""
        found, unfit = self.look(again=again)
        if found is None:
            unfit = unfit or AcpUnavailable(f"{self.kind.display} is not installed", code="runtime_not_installed")
            raise AcpUnavailable(str(unfit), code=unfit.code, **unfit.facts)
        return found

    def forget(self) -> None:
        self._forgotten += 1
        self._kept = None
