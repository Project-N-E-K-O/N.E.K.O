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

"""Where the host keeps its files, below ``<data root>/nekopower/``.

::

    <data root>/nekopower/
    ├─ ledger.db                 the commission ledger
    ├─ journal_search.db         what was said, to look for words in: made
    │                            anew from the ledger whenever it is gone
    ├─ permissions.json          permission settings
    ├─ plugin_short_descriptions.json
    │                            short descriptions written for plugins
    │                            whose manifest has none
    ├─ model_capabilities.json   models known not to take pictures
    ├─ task_agent_space/         what task agents keep for later commissions
    │                            (``SpacePaths``): plain text, written by
    │                            the host only
    ├─ wt/<name>/                git worktrees side sessions work in
    └─ task_agents/projects/<project>/sessions/<commission id>/
        ├─ transcript.jsonl      written by the runtime
        ├─ outputs/              large tool output, written by the runtime
        └─ work/                 the task agent's working directory, unless
                                 the commission names another one

The task agent space and the session directories are two trees on purpose.
A session's working directory is full of links (virtual environments,
``node_modules``) and so cannot move with the data root; the space is plain
text and does. Every path is computed when it is asked for; resolving the
data root reads configuration, so callers on the event loop do it in a worker
thread.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
import unicodedata
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PROJECT = "_daily"
DEFAULT_STRAY_TOPIC = "_general"
STRAY_SCOPE_PREFIX = "stray:"
# Virtual consolidation layer sentinel; uses characters rejected by ``safe_segment``
# so it can never collide with a valid named project directory (such as ``_strays``).
STRAY_LAYER_SENTINEL = "<strays>"

# What was said in a session, in its directory. The runtime writes it and
# names it (``nekopower.runtime.session.TRANSCRIPT_FILE``); the host only
# looks whether it is there, and a test keeps the two names the same.
TRANSCRIPT_NAME = "transcript.jsonl"
TRANSCRIPT_ARCHIVE_NAME = "transcript.jsonl.gz"
TRANSCRIPT_NAMES: tuple[str, str] = (TRANSCRIPT_NAME, TRANSCRIPT_ARCHIVE_NAME)

# The system prompt and tool definitions a session was opened with, in its
# directory. The runtime writes it and names it
# (``nekopower.runtime.snapshot.SYSTEM_FILE``); the host removes it with what
# was said, and a test keeps the two names the same.
SYSTEM_SNAPSHOT_NAME = "system.json"

# In the directory of a session that ran in dsh: which of dsh's sessions is
# this one's. dsh keeps what was said itself; the dsh driver writes this note
# and names it (``nekopower.dsh.profile.SESSION_FILE``). The host only looks
# whether it is there, and a test keeps the two names the same.
DSH_SESSION_NAME = "dsh-session.json"

# The same of a session that ran in an agent of another maker
# (``nekopower.acp.provider.NOTE_FILE``). It also keeps the results of tools
# that came too late to be handed over, until they are.
ACP_SESSION_NAME = "acp-session.json"

# Separators, drive and stream colons, characters Windows forbids in a name,
# and control characters.
_UNSAFE_CHARACTERS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_MAX_SEGMENT_LENGTH = 128
# Names Windows reads as devices, with or without an extension ("nul.txt").
# Refused on every platform, so a data root moved between systems stays usable.
_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{prefix}{digit}" for prefix in ("COM", "LPT") for digit in "123456789¹²³"}
)


def same_directory(first: str | None, second: str | None) -> bool:
    """Compare recorded directories using the host's path and case rules."""
    if not first or not second:
        return False
    return os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second))


def _reserved(value: str) -> bool:
    return value.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_NAMES


def _segment(value: str, what: str) -> str:
    """Return ``value`` if it is safe as one directory name, else raise ValueError.

    Project names and commission ids end up in paths; one that climbs out of
    the host's directory, or that Windows would read differently (it drops a
    trailing dot or space, and reads names such as ``CON`` or ``nul.txt`` as
    devices), is refused. Leading dots and spaces are refused too.
    """
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_SEGMENT_LENGTH
        or value in (".", "..")
        or value != value.strip(" .")
        or _UNSAFE_CHARACTERS.search(value)
        or _reserved(value)
    ):
        raise ValueError(f"{what} {value!r} cannot be used as a directory name")
    return value


def safe_segment(value: str, what: str = "name") -> str:
    """Return ``value`` if it is safe as one directory name, else raise ValueError."""
    return _segment(value, what)


_TOPIC_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f\s()\[\]{}#%!,;@$&^~=+`\']+')
_TOPIC_MAX_CHARS = 48
_AD_HOC_SLUG_MAX_CHARS = 36


def normalize_topic_slug(name: str | None) -> str:
    """Return a deterministic filesystem-safe slug for a stray topic, or ``DEFAULT_STRAY_TOPIC``."""
    if not isinstance(name, str) or not name.strip():
        return DEFAULT_STRAY_TOPIC
    normalized = unicodedata.normalize("NFKC", name).strip()
    if normalized in (DEFAULT_PROJECT, DEFAULT_STRAY_TOPIC):
        return DEFAULT_STRAY_TOPIC
    cleaned = _TOPIC_UNSAFE.sub("-", normalized).strip(".-_ ").lower()
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:_TOPIC_MAX_CHARS].strip(".-_ ")
    if not cleaned or _reserved(cleaned):
        return DEFAULT_STRAY_TOPIC
    try:
        return _segment(cleaned, "topic")
    except ValueError:
        return DEFAULT_STRAY_TOPIC


def normalize_topic_match_text(text: str) -> str:
    """Normalize topic-unsafe separators and hyphens to spaces while keeping word letters intact."""
    normalized = unicodedata.normalize("NFKC", str(text or ""))
    return _TOPIC_UNSAFE.sub(" ", normalized).replace("-", " ")


def stray_scope(topic: str | None = None) -> str:
    """Return the canonical space scope string for a stray topic."""
    return f"{STRAY_SCOPE_PREFIX}{normalize_topic_slug(topic)}"


def parse_stray_topic(scope: str | None) -> str | None:
    """Return the stray topic slug if ``scope`` names a stray space scope, else None."""
    if scope == DEFAULT_PROJECT:
        return DEFAULT_STRAY_TOPIC
    if isinstance(scope, str) and scope.startswith(STRAY_SCOPE_PREFIX):
        raw = scope[len(STRAY_SCOPE_PREFIX) :]
        return _segment(raw, "topic")
    return None


def is_stray_scope(scope: str | None) -> bool:
    """Return True when ``scope`` addresses a stray topic (including ``DEFAULT_PROJECT``)."""
    return parse_stray_topic(scope) is not None


def _ad_hoc_title_slug(title: str | None) -> str:
    """Return a deterministic short slug derived from a commission title (0 LLM)."""
    raw = unicodedata.normalize("NFKC", str(title or "")).strip()
    cleaned = _TOPIC_UNSAFE.sub("-", raw).strip(".-_ ").lower()
    cleaned = re.sub(r"-{2,}", "-", cleaned)[:_AD_HOC_SLUG_MAX_CHARS].strip(".-_ ")
    if not cleaned or _reserved(cleaned):
        return "task"
    try:
        return _segment(cleaned, "task slug")
    except ValueError:
        return "task"


_WORKTREE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def worktree_name(value: str) -> str:
    """Return ``value`` if a git worktree of the host can have it as its name, else raise ValueError.

    The name is a directory's and a part of a ref name too: letters, digits,
    ``-`` and ``_`` only, starting with a letter or digit, at most 64
    characters, and not a name Windows reads as a device (``CON``, ``NUL``...).
    """
    if not isinstance(value, str) or not _WORKTREE_NAME.fullmatch(value) or _reserved(value):
        raise ValueError(f"worktree name {value!r} must be letters, digits, '-' and '_' (at most 64)")
    return value


def data_root() -> Path:
    """Return the user's data root, without running any migration."""
    from utils.config_manager import get_config_manager

    return Path(get_config_manager(migrate=False).app_docs_dir)


class SpacePaths:
    """Paths inside the task agent space, ``<data root>/nekopower/task_agent_space/``.

    ::

        task_agent_space/
        ├─ AGENTS.md             rules for every task agent, written by the user
        ├─ MEMORY.md             the index: one line per entry
        ├─ memory/*.md           entries that hold for every project; the ones
        │                        not in effect yet (pending) are files here
        │                        too, in no index
        ├─ notes.json            what the user removed (so it is not kept again)
        ├─ state.json            when the space was last tidied
        ├─ templates/*.md        the user's templates of sessions, for every
        │                        project (``templates.py``)
        ├─ projects/<project>/
        │   ├─ templates/*.md    the project's own templates
        │   ├─ project.json      name, description, working directory, dates
        │   ├─ AGENTS.md         the project's own rules, written by the user
        │   ├─ MEMORY.md         the project's index
        │   ├─ memory/*.md       the project's entries
        │   ├─ notes.json        as above, for the project
        │   └─ reviews/<commission id>.md
        └─ archive/<year>/<project>/
                                 a project nothing was commissioned for in a
                                 while, moved here whole, with a SUMMARY.md

    ``project`` None is the space itself (what holds for every project).
    A project name that cannot be a directory name raises ValueError.
    """

    RULES_NAME = "AGENTS.md"
    INDEX_NAME = "MEMORY.md"
    MEMORY_DIR = "memory"
    REVIEWS_DIR = "reviews"
    PROJECT_FILE = "project.json"
    SUMMARY_NAME = "SUMMARY.md"
    NOTES_FILE = "notes.json"
    TEMPLATES_DIR = "templates"

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def state_file(self) -> Path:
        return self.root / "state.json"

    def usage_file(self) -> Path:
        return self.root / "usage.json"

    def projects_dir(self) -> Path:
        return self.root / "projects"

    def strays_dir(self) -> Path:
        return self.root / "strays"

    def archive_dir(self) -> Path:
        return self.root / "archive"

    def project_dir(self, project: str) -> Path:
        return self.projects_dir() / _segment(project, "project")

    def stray_dir(self, topic: str = DEFAULT_STRAY_TOPIC) -> Path:
        return self.strays_dir() / _segment(topic, "topic")

    def archived_dir(self, year: int | str, project: str) -> Path:
        return self.archive_dir() / _segment(str(year), "year") / _segment(project, "project")

    def scope_dir(self, project: str | None = None) -> Path:
        """Return the directory an index and its entries are kept in."""
        if project is None:
            return self.root
        topic = parse_stray_topic(project)
        if topic is not None:
            return self.stray_dir(topic)
        return self.project_dir(project)

    def rules(self, project: str | None = None) -> Path:
        return self.scope_dir(project) / self.RULES_NAME

    def index(self, project: str | None = None) -> Path:
        return self.scope_dir(project) / self.INDEX_NAME

    def memory_dir(self, project: str | None = None) -> Path:
        return self.scope_dir(project) / self.MEMORY_DIR

    def templates_dir(self, project: str | None = None) -> Path:
        """Return where the user keeps templates of sessions: for every project, or for one (``templates.py``)."""
        return self.scope_dir(project) / self.TEMPLATES_DIR

    def notes_file(self, project: str | None = None) -> Path:
        """Return where it is remembered which entries the user removed. Pending entries are files in ``memory_dir``."""
        return self.scope_dir(project) / self.NOTES_FILE

    def reviews_dir(self, project: str) -> Path:
        return self.scope_dir(project) / self.REVIEWS_DIR

    def review(self, project: str, commission_id: str) -> Path:
        return self.reviews_dir(project) / f"{_segment(commission_id, 'commission id')}.md"

    def project_file(self, project: str) -> Path:
        return self.project_dir(project) / self.PROJECT_FILE


class HostPaths:
    """Paths below the host's directory."""

    def __init__(self, root: Path | Callable[[], Path] | None = None) -> None:
        self._root = root

    def root(self) -> Path:
        source = self._root
        if source is None:
            return data_root() / "nekopower"
        return Path(source() if callable(source) else source)

    def data_roots(self) -> tuple[Path, ...]:
        """Return where N.E.K.O keeps the user's data: settings, characters and what they remember, sign-ins, cloud saves.

        The data root, which ``root`` lies in, and the place it was moved
        away from, where it was: the sign-ins and the cloud saves stay there
        (``familiar_accounts``), and what was not cleaned up after the move.
        """
        if self._root is not None:
            return (self.root().parent,)
        from utils.config_manager import get_config_manager

        manager = get_config_manager(migrate=False)
        return tuple(dict.fromkeys((Path(manager.app_docs_dir), Path(manager.anchor_root))))

    def memory_dir(self) -> Path:
        """Return where what the characters remember is kept, which no task agent is given."""
        if self._root is not None:
            return self.root().parent / "memory"
        from utils.config_manager import get_config_manager

        return Path(get_config_manager(migrate=False).memory_dir)

    def ledger_db(self) -> Path:
        return self.root() / "ledger.db"

    def journal_search(self) -> Path:
        """Return where what was said is kept to look for words in (``nekopower.host.journal.search``).

        Nothing is in it that the ledger does not have: it is in no backup,
        and does not move when the storage location is changed.
        """
        return self.root() / "journal_search.db"

    def permissions_json(self) -> Path:
        return self.root() / "permissions.json"

    def short_descriptions_json(self) -> Path:
        return self.root() / "plugin_short_descriptions.json"

    def model_capabilities_json(self) -> Path:
        return self.root() / "model_capabilities.json"

    def role_models_json(self) -> Path:
        """Return where the model each preset's sessions are sent to is set (``role_models.py``)."""
        return self.root() / "role_models.json"

    def usage_limit_json(self) -> Path:
        """Return where the usage limit the user set is kept (``usage_limit.py``)."""
        return self.root() / "usage_limit.json"

    def work_limit_json(self) -> Path:
        """Return where the limits of time and messages the user set are kept (``work_limit.py``)."""
        return self.root() / "work_limit.json"

    def familiar_accounts(self) -> Path:
        """Return where the accounts registered for the runtimes that are given some are kept, sign-ins among them.

        With what belongs to this computer alone: it is in no cloud save, and
        stays where it is when the storage location is changed (a sign-in
        copied to another place would be refreshed away from under the
        first). A host with a root of its own keeps it there.
        """
        if self._root is not None:
            return self.root() / "familiar_accounts"
        from utils.config_manager import get_config_manager

        return Path(get_config_manager(migrate=False).local_state_dir) / "familiar_accounts"

    def runtimes_json(self) -> Path:
        """Return where the runtime new work goes to is kept, as the user set it (``runtime_settings.py``)."""
        return self.root() / "runtimes.json"

    def landing_json(self) -> Path:
        """Return where what the user set about landing is kept (``landing_settings.py``)."""
        return self.root() / "landing.json"

    def storage_json(self) -> Path:
        """Return where the user's disk cleanup settings are kept (``storage.py``)."""
        return self.root() / "storage.json"

    def colony_layout_json(self) -> Path:
        """Return where the console's familiar colony map positions are kept (``colony_layout.py``)."""
        return self.root() / "colony_layout.json"

    def dsh(self) -> Path:
        """Return where dsh is installed, for a user who downloaded it (``nekopower.dsh.install``).

        Its program, its own home and what the user added to it. Not part
        of what moves when the storage location is changed: the program is
        downloaded again, and what was said in dsh's sessions stays behind.
        """
        return self.root() / "dsh"

    def agents(self) -> Path:
        """Return where the agents of other makers are that the user had the host install (``nekopower.acp.install``).

        Their programs only: accounts are in ``familiar_accounts``. Left out
        of a change of the storage location, as with ``dsh``.
        """
        return self.root() / "agents"

    def worktrees_dir(self) -> Path:
        """Return where the git worktrees side sessions work in are made (``nekopower.host.worktrees``).

        Kept short, and each worktree should be named shortly, because a
        worktree holds the whole repository below it and Windows tools that
        do not handle paths past 260 characters may be run on it.
        """
        return self.root() / "wt"

    def worktree_dir(self, name: str) -> Path:
        """Return the directory of one worktree; raises ValueError for a name no worktree can have (``worktree_name``)."""
        return self.worktrees_dir() / worktree_name(name)

    def space(self) -> SpacePaths:
        """Return the paths of the task agent space."""
        return SpacePaths(self.root() / "task_agent_space")

    def projects_sessions_root(self) -> Path:
        """Return the root directory holding per-project session directories."""
        return self.root() / "task_agents" / "projects"

    def side_ask_temp_dir(self) -> Path:
        """Return the host-owned directory holding transient read-only side-ask forks."""
        return self.root() / "task_agents" / "sideask"

    def session_dir(self, commission_id: str, project: str | None = None) -> Path:
        """Return a commission's session directory; raises ValueError for an unsafe name."""
        project_name = _segment(project or DEFAULT_PROJECT, "project")
        session_name = _segment(commission_id, "commission id")
        return self.projects_sessions_root() / project_name / "sessions" / session_name

    @staticmethod
    def dialogue_channel_slug(
        lanlan_name: str, channel_kind: str = "main", session_key: str = "main"
    ) -> str:
        """Return a deterministic, filesystem-safe slug for a dialogue channel directory."""
        norm_kind = str(channel_kind or "main").strip().lower()
        norm_key = str(session_key or "main").strip().lower()
        if norm_kind == "main" and norm_key in ("", "main", "default"):
            return "main"
        raw = f"{norm_kind}-{norm_key}-{lanlan_name}"
        cleaned = _TOPIC_UNSAFE.sub("-", unicodedata.normalize("NFKC", raw)).strip(".-_ ").lower()
        cleaned = re.sub(r"-{2,}", "-", cleaned)[:40].strip(".-_ ")
        digest = hashlib.sha256(f"{lanlan_name}\0{norm_kind}\0{norm_key}".encode("utf-8")).hexdigest()[:8]
        candidate = f"{cleaned}-{digest}" if cleaned and not _reserved(cleaned) else f"ch-{digest}"
        return _segment(candidate, "channel")

    def dialogue_session_dir(self, session_id: str, channel_slug: str = "main") -> Path:
        """Return a dialogue task agent session directory under ``sessions/``; raises ValueError for an unsafe name."""
        channel_name = _segment(channel_slug, "channel")
        session_name = _segment(session_id, "session id")
        return self.root() / "task_agents" / "dialogue" / channel_name / "sessions" / session_name

    def ad_hoc_tasks_root(self) -> Path:
        """Return the root directory holding isolated working directories for stray commissions."""
        return self.root() / "workspaces" / "_default" / "tasks"

    def shared_artifacts_dir(self) -> Path:
        """Return the content-addressed directory holding zero-copy shared artifacts (``F<hash16>``)."""
        return self.root() / "shared_artifacts"

    def ad_hoc_work_dir(
        self, commission_id: str, title: str = "", *, created_at: float | None = None
    ) -> Path:
        """Return an isolated working directory ``workspaces/_default/tasks/<YYYYMMDD>-<slug>-<id>/``."""
        ts = time.time() if created_at is None else float(created_at)
        day = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y%m%d")
        slug_part = _ad_hoc_title_slug(title)
        raw_id = str(commission_id or "").strip()
        try:
            id_part = _segment(raw_id, "commission id") if raw_id and len(raw_id) <= 40 else ""
        except ValueError:
            id_part = ""
        if not id_part:
            id_part = f"h-{hashlib.sha256(str(commission_id).encode('utf-8')).hexdigest()[:24]}"
        segment = _segment(f"{day}-{slug_part}--{id_part}", "task workdir")
        return self.ad_hoc_tasks_root() / segment

    def work_dir(self, commission_id: str, project: str | None = None) -> Path:
        return self.session_dir(commission_id, project) / "work"

    def project_work_dir(self, project: str) -> Path:
        """Return the directory the host gives a project to work in when the user named none; raises ValueError for an unsafe name."""
        return self.root() / "task_agents" / "projects" / _segment(project, "project") / "work"
