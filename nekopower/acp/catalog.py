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

**Only what the user installed is used** (owner, 2026-12-21). The host
installs nothing and signs in to nothing: a kind is there when its program
is found where the user put it (``detect``), is new enough, and starts. Its
account is whatever the user signed in to in it; the host reads, keeps and
passes on none of its credentials. Where it is not found, the user is shown
its maker's instructions (``install_help``).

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


@dataclass(frozen=True, slots=True)
class Requires:
    """Another program a kind's adapter drives, which the user installed too."""

    detect: Detect
    min_version: str = ""
    # The variable the adapter is told where that program is by; none where it finds it itself.
    variable: str = ""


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

    def settings_in(self, environment: Mapping[str, str], workdir: str) -> dict[str, str]:
        """Return the variable its settings are in, with them in it; empty where it has none."""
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
        return {variable: json.dumps(_laid_over(already, of(workdir)), separators=(",", ":"))}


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
        # Its mode that asks before it edits or runs anything.
        cautious=Cautious(modes=("read-only",), settings=("CODEX_CONFIG", _codex_folder)),
        # Which folder is not to be trusted is said to a process as it starts.
        sessions_per_process=1,
        # Its documents say it reports how full its context is, and its account's quota; the host
        # receives none of it yet (no event carries it until the usage work adds one).
        usage="none",
        asks_before="writes_and_commands",
        verified=(Verified("windows", "codex-acp 2.17.0 (Codex 0.179.0)", "2026-12-23"),),
        resume=True,
        images=True,
        config_home="CODEX_HOME",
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
            min_version="2.1.327",
            variable="CLAUDE_CODE_EXECUTABLE",
        ),
        # Its mode that asks before every edit and command; never the one that asks nothing.
        # The user's own settings are read, and not the folder's: those name commands (hooks, tools,
        # one that gives a key) which it runs as a session is opened.
        cautious=Cautious(
            modes=("default",), session_meta={"claudeCode": {"options": {"settingSources": ["user"]}}},
        ),
        usage="none",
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
        # Its documents say it reports tokens and cost; the host receives none of it yet.
        usage="none",
        asks_before="writes_and_commands",
        verified=(Verified("windows", "OpenCode 2.6.7", "2026-12-23"),),
        resume=True,
        images=True,
        # Its sign-in is there; its settings are under another variable (XDG_CONFIG_HOME).
        config_home="XDG_DATA_HOME",
        asks_sign_in_offline=True,
        known_issues=(
            "It takes one message at a time; the host holds what comes meanwhile until its turn is over.",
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


def _number_of(text: str) -> str | None:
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


def _expanded(place: str) -> str:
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
    places = os.pathsep.join(_expanded(place) for place in detect.places)
    for name in detect.names:
        found = shutil.which(name, path=places) if places else None
        if found:
            return found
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
            "runtime_node_too_old", "node", have=_number_of(version), need=least,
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
            "runtime_too_old", program, have=_number_of(version), need=least,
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
    if path is None:
        raise _unfit(
            f"{kind.display} is not installed (looked for {', '.join(kind.detect.names)})",
            "runtime_not_installed", kind.detect.names[0], need=kind.min_version,
        )
    command = command_for(path, environment)
    _node_fits(kind.display, command, kind.needs_node, environment)
    version = ask_version(command, kind.detect.version_args, environment)
    _fit(kind.display, kind.detect.names[0], version, kind.min_version)
    env: dict[str, str] = {}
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
    """What was found of one kind, kept a short while: looking starts the program."""

    def __init__(
        self, kind: Kind, *, search: Sequence[str] | None = None, environment: Mapping[str, str] | None = None,
    ) -> None:
        self.kind = kind
        self._search = tuple(search) if search is not None else None
        self._environment = environment
        self._kept: tuple[float, Found | None, AcpUnavailable | None] | None = None

    def look(self, *, again: bool = False) -> tuple[Found | None, AcpUnavailable | None]:
        """Return what was found, or None and why not (its text, code and facts). Blocking."""
        now = time.monotonic()
        if not again and self._kept is not None and now - self._kept[0] < _FOUND_KEPT_SECONDS:
            return self._kept[1], self._kept[2]
        found: Found | None = None
        unfit: AcpUnavailable | None = None
        try:
            found = find(self.kind, search=self._search, environment=self._environment)
        except AcpUnavailable as exc:
            # Kept without where it was raised: that holds on to what the look had in hand.
            unfit = exc.with_traceback(None)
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
        self._kept = None
